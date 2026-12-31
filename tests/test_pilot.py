import json
import sqlite3
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from rosie.cli import Config, main
from rosie.github import GitHubUnavailable
from rosie.pilot import Pilot, git, worktree
from rosie.publication import PublicationBlocked
from rosie.readiness import CheckResult
from rosie.sandbox import LocalCheck, LocalCheckRun
from rosie.vendor import parse_review
from test_publication import FakeGitHub


class GitHub(FakeGitHub):
    def __init__(self, base):
        super().__init__()
        self.base = base
        self.green = set()
        self.pending = set()
        self.failed = set()
        self.ready = []
        self.blocked = []
        self.approved = True
        self.spec = "Add timer coverage.\nAllowed paths: app/"
        self.edited_at = "2026-12-30T00:00:00Z"
        self.approval = {"id": 1, "at": self.edited_at}
        self.queued = [960]
        self.runs = {}
        self.jobs = {}
        self.logs = {}
        self.reruns = []
        self.comments = []

    def workflow_artifacts(self, run_id):
        return []

    def issue(self, number, approver):
        if not self.approved:
            raise PublicationBlocked("Approval withdrawn")
        return {"title": "Adjust polling", "body": self.spec,
                "updated_at": self.edited_at, "_approval": self.approval}

    def queued_issues(self):
        return self.queued

    def issue_comments(self, number):
        return self.comments

    def incomplete_dependencies(self, number):
        return self.blocked

    def head(self, branch):
        return self.base if branch == "main" else super().head(branch)

    def check_results(self, sha):
        if sha in self.failed:
            return (CheckResult("unit", sha, False),)
        passed = sha not in self.pending and (sha == self.base or sha in self.green)
        return (CheckResult("unit", sha, passed, pending=not passed),)

    def mark_ready(self, candidate, number):
        self.ready.append((candidate.sha, number))

    def workflow_runs(self, sha, branch, event):
        return self.runs.get((sha, branch, event), {})

    def workflow_jobs(self, run):
        return self.jobs[run["id"]]

    def job_log(self, job_id):
        return self.logs[job_id]

    def rerun_failed_jobs(self, run_id):
        self.reruns.append(run_id)

    def record_ci(self, sha, *, event="pull_request", conclusion="success", log="", attempt=2):
        run_id = len(self.runs) + 1
        branch = "main" if event == "push" else "rosie/960"
        url = f"https://github.com/owner/repo/actions/runs/{run_id}"
        self.runs[sha, branch, event] = {17: {
            "id": run_id, "workflow_id": 17, "status": "completed", "run_attempt": attempt,
            "html_url": url,
        }}
        self.jobs[run_id] = [{"id": run_id * 10, "name": "unit", "conclusion": conclusion,
                              "html_url": f"{url}/job/{run_id * 10}",
                              "steps": [{"name": "test:e2e", "conclusion": conclusion}]}]
        self.logs[run_id * 10] = log
        (self.green if conclusion == "success" else self.failed).add(sha)


class Models:
    def __init__(self):
        self.sessions = []
        self.reviews = 0
        self.findings = []
        self.followup_findings = []
        self.resolutions = [{"id": "R1", "status": "resolved", "evidence": "The regression assertion passes."}]
        self.code_prompts = []
        self.review_prompts = []
        self.evidence = []
        self.target = "app/poll.txt"

    def code(self, path, prompt, session, save_session, *, evidence=None):
        self.sessions.append(session)
        self.evidence.append(evidence)
        self.code_prompts.append(prompt)
        save_session("session-1")
        (path / self.target).write_text(f"turn {len(self.sessions)}\n")
        if "Findings on " in prompt:
            pending = json.loads(prompt.rsplit("Findings on ", 1)[1].split("\n", 1)[1])
            return json.dumps({"replies": [
                {"id": finding["id"], "status": "fixed", "evidence": "Added the polling assertion."}
                for finding in pending
            ]})
        return "Adjusted polling. The UI is covered by a unit check."

    def review(self, path, prompt):
        self.reviews += 1
        self.review_prompts.append(prompt)
        followup = "Previous findings:" in prompt
        findings = self.followup_findings if followup else self.findings if self.reviews == 1 else []
        return parse_review({
            "subtype": "success", "is_error": False, "structured_output": {
                "findings": findings, "resolutions": self.resolutions if followup else [],
                "test_changes_approved": True,
            },
        })


POLL_FINDING = {
    "severity": "P1", "path": "app/poll.txt", "scenario": "Two panels are visible",
    "expected": "One request per tick", "observed": "Two timers each issue a request",
    "evidence_kind": "inferred", "command": "test shared polling",
}

CI_LOG = """
  1) [chromium] › tests/e2e/poll.spec.ts:23:3 › Polling › issues one request per tick

    Error: expect(received).toBe(expected) // Object.is equality
    Expected: 1
    Received: 2
  1 failed
    [chromium] › tests/e2e/poll.spec.ts:23:3 › Polling › issues one request per tick
"""


class PilotTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.checkout = folder / "source"
        self.checkout.mkdir()
        git(self.checkout, "init", "-q")
        git(self.checkout, "config", "user.email", "test@example.test")
        git(self.checkout, "config", "user.name", "Test")
        (self.checkout / "app").mkdir()
        (self.checkout / "app/poll.txt").write_text("before\n")
        git(self.checkout, "add", ".")
        git(self.checkout, "commit", "-m", "fixture")
        self.base = git(self.checkout, "rev-parse", "HEAD").strip()
        self.config = Config("owner/repo", "main", "owner", self.checkout,
                             folder / "state", (LocalCheck("unit", ("true",), 3),),
                             ("unit",), ("app/tests/",))
        self.remote = GitHub(self.base)
        self.models = Models()
        self.passed = True
        self.checked = []

    def pilot(self, *, recovery=None):
        def local(checkout, sha, check):
            self.assertEqual(git(checkout, "rev-parse", "HEAD").strip(), sha)
            self.checked.append(sha)
            return LocalCheckRun(CheckResult(check.name, sha, self.passed), "test output",
                                 None if self.passed else "failed")
        return Pilot(self.config, self.remote, self.models, local, recovery=recovery)

    def run_pilot(self, **options):
        return self.pilot().run(960, **options)

    def test_ticks_resume_one_candidate_across_invocations(self):
        notices = []
        self.pilot().run_next(report=notices.append)
        head = self.remote.branch_head
        self.assertIn(f"Waiting for CI on draft PR #23 at {head[:12]}",
                      notices[-1])
        self.remote.queued.insert(0, 959)
        self.remote.green.add(head)
        self.pilot().run_next(report=notices.append)
        self.assertEqual(self.remote.ready, [(head, 23)])
        self.remote.queued = [960]
        self.pilot().run_next(report=notices.append)
        self.assertEqual(notices[-1], "No eligible Rosie issues to advance.")
        self.assertEqual((self.remote.pushes, self.remote.creates, self.models.reviews), (1, 1, 1))
        self.assertEqual(self.models.sessions, [None])

    def test_tick_skips_dependency_wait_and_advances_next_issue(self):
        self.remote.queued.insert(0, 959)
        notices = []
        with patch.object(self.remote, "incomplete_dependencies",
                          side_effect=lambda number: [42] if number == 959 else []):
            self.pilot().run_next(report=notices.append)
        self.assertEqual(notices[0], "#959: Issue is blocked by 42")
        self.assertEqual(notices[1], "#960: Codex starting initial coding")

    def test_tick_parks_failed_model_until_manual_retry(self):
        notices = []
        with patch.object(self.models, "code", side_effect=RuntimeError("worker failed")) as code:
            self.pilot().run_next(report=notices.append)
            self.pilot().run_next(report=notices.append)
            code.assert_called_once()
        self.assertIn("worker failed", notices[-2])
        self.assertEqual(notices[-1], "No eligible Rosie issues to advance.")
        with patch("rosie.pilot.sleep", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.run_pilot(watch=True, report=notices.append)
        self.remote.green.add(self.remote.branch_head)
        self.pilot().run_next(report=notices.append)
        self.assertEqual(self.remote.ready, [(self.remote.branch_head, 23)])
        self.assertEqual(self.models.sessions, [None])

    def test_transient_github_error_leaves_issue_eligible(self):
        notices = []
        with patch.object(self.remote, "issue", side_effect=GitHubUnavailable("retry later")):
            self.pilot().run_next(report=notices.append)
        self.assertEqual(notices, ["#960: retry later"])
        self.pilot().run_next(report=notices.append)
        self.assertEqual(self.models.sessions, [None])

    def test_tick_rechecks_a_failed_base_without_parking_the_issue(self):
        notices = []
        self.remote.failed.add(self.base)
        self.pilot().run_next(report=notices.append)
        self.assertIn("CI failed on base main", notices[-1])
        self.assertFalse(self.models.sessions)
        self.remote.failed.clear()
        self.pilot().run_next(report=notices.append)
        self.assertEqual(self.models.sessions, [None])

    def stopped_recovery(self):
        recovery, notices = Mock(), []
        with patch.object(self.models, "code", side_effect=RuntimeError("Worker stalled with private details")):
            self.pilot(recovery=recovery).run_next(report=notices.append)
        self.pilot(recovery=recovery).run_next(report=notices.append)
        request = recovery.ask.call_args.args[2]
        self.assertNotIn("private details", str(recovery.ask.call_args))
        return recovery, notices, request

    def project_reply(self, request, action, *, app="claude"):
        timestamp = datetime.fromtimestamp(request["at"], timezone.utc).isoformat()
        return {"user": {"login": "owner"}, "performed_via_github_app": {"slug": app},
                "created_at": timestamp,
                "body": f"<!-- rosie-answer:{request['id']} -->\n"
                        + json.dumps({"action": action, "note": "Check the poll handler."})}

    def test_claude_project_resumes_a_stopped_task_without_operator_input(self):
        recovery, notices, request = self.stopped_recovery()
        self.remote.comments = [self.project_reply(request, "retry", app="other")]
        self.pilot(recovery=recovery).run_next(report=notices.append)
        self.assertEqual(self.models.sessions, [])
        self.remote.comments.append(self.project_reply(request, "retry"))
        self.pilot(recovery=recovery).run_next(report=notices.append)
        self.assertIn("Check the poll handler.", self.models.code_prompts[-1])
        self.remote.green.add(self.remote.branch_head)
        self.pilot(recovery=recovery).run_next(report=notices.append)
        self.assertEqual(self.remote.ready, [(self.remote.branch_head, 23)])
        recovery.ask.assert_called_once()
        recovery.notify.assert_not_called()

    def test_claude_project_decision_is_notified_once_and_leaves_task_parked(self):
        recovery, notices, request = self.stopped_recovery()
        self.remote.comments = [self.project_reply(request, "decision")]
        for _ in range(2):
            self.pilot(recovery=recovery).run_next(report=notices.append)
        recovery.notify.assert_called_once_with("owner/repo", 960, "Check the poll handler.")
        self.assertEqual(self.models.sessions, [])
        self.remote.comments.append({"user": {"login": "owner"},
                                     "created_at": datetime.now(timezone.utc).isoformat(),
                                     "body": "Rosie decision: Keep the current polling cadence."})
        self.pilot(recovery=recovery).run_next(report=notices.append)
        self.assertIn("Owner decision on the issue: Keep the current polling cadence.",
                      self.models.code_prompts[-1])
        recovery.notify.assert_called_once()

    def test_claude_project_reply_cannot_act_on_a_changed_branch(self):
        recovery, notices, request = self.stopped_recovery()
        self.remote.branch_head = "f" * 40
        self.remote.comments = [self.project_reply(request, "retry")]
        self.pilot(recovery=recovery).run_next(report=notices.append)
        self.assertIn("#960: recovery request is stale", notices)
        self.assertEqual(self.models.sessions, [])

    def test_project_recovery_fixes_a_reviewed_draft_without_opening_another_pr(self):
        recovery, notices = Mock(), []
        self.config = replace(self.config, test_paths=("app/",))
        model_review = self.models.review
        with patch.object(self.models, "review", side_effect=lambda path, prompt: dict(
            model_review(path, prompt), test_changes_approved=False,
        )):
            self.pilot(recovery=recovery).run_next(report=notices.append)
        original = self.remote.branch_head
        self.pilot(recovery=recovery).run_next(report=notices.append)
        request = recovery.ask.call_args.args[2]
        self.remote.comments = [self.project_reply(request, "retry")]
        self.pilot(recovery=recovery).run_next(report=notices.append)
        repaired = self.remote.branch_head
        self.assertNotEqual(repaired, original)
        self.assertEqual(git(self.checkout, "rev-parse", f"{repaired}^").strip(), original)
        self.remote.green.add(repaired)
        self.pilot(recovery=recovery).run_next(report=notices.append)
        self.assertEqual((self.remote.creates, self.remote.ready), (1, [(repaired, 23)]))

    def test_reapproved_scope_widening_resumes_the_parked_candidate(self):
        self.models.target = "outside.txt"
        notices = []
        self.pilot().run_next(report=notices.append)
        self.assertIn("outside Allowed paths: outside.txt", notices[-1])
        self.assertEqual(self.remote.pushes, 0)
        self.remote.spec += ", outside.txt"
        self.remote.edited_at = "2026-12-30T00:01:00Z"
        self.pilot().run_next(report=notices.append)
        self.assertEqual(self.remote.pushes, 0)
        self.remote.approval = {"id": 2, "at": self.remote.edited_at}
        self.pilot().run_next(report=notices.append)
        self.assertEqual(self.remote.pushes, 1)
        self.assertEqual(self.models.sessions, [None])
        head = self.remote.branch_head
        self.assertEqual(git(self.checkout, "show", f"{head}:outside.txt"), "turn 1\n")
        self.remote.green.add(head)
        self.pilot().run_next(report=notices.append)
        self.assertEqual(self.remote.ready, [(head, 23)])

    def test_reapproval_does_not_turn_a_scope_widening_into_a_different_task(self):
        self.models.target = "outside.txt"
        self.pilot().run_next(report=lambda _: None)
        self.remote.spec = "Change the goal.\nAllowed paths: app/, outside.txt"
        self.remote.edited_at = "2026-12-30T00:01:00Z"
        self.remote.approval = {"id": 2, "at": self.remote.edited_at}
        self.pilot().run_next(report=lambda _: None)
        self.assertEqual(self.remote.pushes, 0)

    def test_tick_does_not_admit_an_issue_while_a_manual_run_has_the_lock(self):
        with (self.pilot()._locked_db(), patch.object(self.remote, "queued_issues") as queue,
              patch("rosie.cli.load_config", return_value=(self.config, self.models)),
              patch("rosie.cli.GitHubRemote", return_value=self.remote),
              patch("builtins.print") as report):
            self.assertEqual(main(["tick"]), 0)
            queue.assert_not_called()
            self.assertIn("Another Rosie pilot command", str(report.call_args.args[0]))

    def advance_main(self, path="upstream.txt"):
        (self.checkout / path).write_text("another change on main\n")
        git(self.checkout, "add", "--", path)
        git(self.checkout, "commit", "-m", "Upstream change")
        self.remote.base = git(self.checkout, "rev-parse", "HEAD").strip()
        return self.remote.base

    @patch("rosie.pilot.sleep")
    def test_watch_resumes_on_green_draft_without_running_models_again(self, sleep):
        notices = []
        sleep.side_effect = lambda _: self.remote.green.add(self.remote.branch_head)
        self.assertEqual(self.run_pilot(watch=True, report=notices.append), (23, ()))
        head = self.remote.branch_head
        self.assertEqual(notices, [
            "#960: Codex starting initial coding",
            f"#960: running local check unit on {head[:12]}",
            f"#960: Claude reviewing {head[:12]}",
            f"Waiting for CI on draft PR #23 at {head[:12]} (unit)",
        ])
        self.assertEqual(self.remote.ready, [(head, 23)])
        self.assertEqual(self.checked, [head])
        self.assertEqual((self.remote.pushes, self.remote.creates, self.models.reviews), (1, 1, 1))
        self.assertEqual(self.models.sessions, [None])

    @patch("rosie.pilot.sleep")
    def test_watch_leaves_unverified_r1_as_the_only_blocker_after_green_ci(self, sleep):
        self.models.findings = [POLL_FINDING]
        self.models.resolutions = [
            {"id": "R1", "status": "unverified", "evidence": "No check covers both panels."}
        ]
        sleep.side_effect = lambda _: self.remote.green.add(self.remote.branch_head)
        self.assertEqual(self.run_pilot(watch=True, report=lambda _: None), (23, (
            "Unresolved review finding: R1 P1 app/poll.txt: Two panels are visible "
            "(No check covers both panels.)",
        )))
        sleep.assert_called_once()
        self.assertTrue(self.remote.pr.draft)
        self.assertEqual(self.remote.ready, [])
        self.assertEqual((self.remote.pushes, self.remote.creates, self.models.reviews), (2, 1, 2))
        self.assertEqual(self.models.sessions, [None, "session-1"])

    @patch("rosie.pilot.sleep")
    def test_watch_keeps_draft_ci_running_through_multiple_base_updates(self, sleep):
        self.run_pilot()
        original = self.remote.branch_head
        notices = []
        bases = []

        def advance(_):
            if len(bases) < 4:
                self.assertEqual(self.remote.branch_head, original)
                self.assertEqual((self.remote.pushes, self.models.reviews), (1, 1))
                self.assertEqual(self.checked, [original])
                bases.append(self.advance_main(f"upstream-{len(bases)}.txt"))
                if len(bases) == 4:
                    self.remote.pending.add(bases[-1])
            elif original not in self.remote.green:
                self.assertEqual(self.remote.branch_head, original)
                self.assertEqual((self.remote.pushes, self.models.reviews), (1, 1))
                self.remote.green.add(original)
            elif self.remote.pending:
                self.assertEqual(self.remote.branch_head, original)
                self.remote.pending.clear()
            else:
                self.remote.green.add(self.remote.branch_head)

        sleep.side_effect = advance
        self.assertEqual(self.run_pilot(watch=True, report=notices.append), (23, ()))
        head = self.remote.branch_head
        self.assertEqual([notice for notice in notices if notice.startswith("Waiting for CI")], [
            f"Waiting for CI on draft PR #23 at {original[:12]} (unit)",
            f"Waiting for CI on base main@{bases[-1][:12]} (unit)",
            f"Waiting for CI on draft PR #23 at {head[:12]} (unit)",
        ])
        self.assertEqual(git(self.checkout, "show", "-s", "--format=%P", head).split(),
                         [original, bases[-1]])
        self.assertEqual(self.remote.ready, [(head, 23)])
        self.assertEqual(self.remote.pushes, 2)
        self.assertEqual(self.checked, [original, head])
        self.assertEqual(self.models.sessions, [None])
        self.assertEqual(self.models.reviews, 2)
        self.assertIn("Focus this review on whether the upstream changes",
                      self.models.review_prompts[-1])

    @patch("rosie.pilot.sleep")
    def test_watch_stops_when_draft_ci_finishes_red(self, sleep):
        sleep.side_effect = lambda _: self.remote.failed.add(self.remote.branch_head)
        self.assertEqual(self.run_pilot(watch=True, report=lambda _: None), (23, (
            "Required CI check needs a pass: unit",
            "Could not identify one completed Actions attempt for the failed draft checks",
        )))
        sleep.assert_called_once()
        self.assertEqual(self.remote.ready, [])
        self.assertEqual(self.models.sessions, [None])

    def prepare_ci_failure(self, base_log=""):
        self.run_pilot()
        original = self.remote.branch_head
        self.remote.record_ci(original, conclusion="failure", log=CI_LOG)
        self.remote.record_ci(self.base, event="push", log=base_log)
        return original

    def test_tick_reruns_failed_ci_once_without_spending_a_repair_when_it_passes(self):
        self.run_pilot()
        original = self.remote.branch_head
        self.remote.record_ci(original, conclusion="failure", log=CI_LOG, attempt=1)
        notices = []
        self.pilot().run_next(report=notices.append)
        self.pilot().run_next(report=notices.append)
        self.assertEqual(self.remote.reruns, [1])
        self.assertIn("Waiting for GitHub to start the CI rerun", notices[-1])
        self.remote.failed.remove(original)
        self.remote.record_ci(original)
        self.pilot().run_next(report=notices.append)
        self.assertEqual(self.remote.ready, [(original, 23)])
        self.assertEqual(self.models.sessions, [None])
        self.assertEqual(self.models.reviews, 1)

    def test_ci_handoff_waits_for_fresh_ci_and_then_gives_claude_all_evidence(self):
        original = self.prepare_ci_failure()
        self.assertEqual(self.run_pilot(), (23, ("Required CI check needs a pass: unit",)))
        repaired = self.remote.branch_head
        self.assertNotEqual(repaired, original)
        self.assertEqual(self.models.reviews, 1)
        self.assertEqual(self.models.sessions, [None, "session-1"])
        handoff = self.models.code_prompts[1]
        evidence = self.models.evidence[1]
        self.assertIn("/ci/INDEX.json", handoff)
        self.assertEqual((evidence / "draft-10.log").read_text(), CI_LOG)
        for item in ("tests/e2e/poll.spec.ts", "Expected: 1", "Received: 2", original, self.base):
            self.assertIn(item, handoff)

        # The aggregate check alone is insufficient if the original workflow did not run.
        self.remote.green.add(repaired)
        with self.assertRaisesRegex(PublicationBlocked, "No passing CI verification"):
            self.run_pilot()
        self.assertEqual(self.models.reviews, 1)
        self.remote.record_ci(repaired)
        self.assertEqual(self.run_pilot(), (23, ()))
        verify_prompt = self.models.review_prompts[1]
        for item in (original, self.base, repaired, "Expected: 1", "Received: 2", "Repair diff:",
                     "Fresh CI verification:", "Added the polling assertion.", "/runs/3/job/30"):
            self.assertIn(item, verify_prompt)
        self.assertEqual(self.remote.ready, [(repaired, 23)])
        self.assertEqual((self.remote.pushes, self.remote.creates), (2, 1))

    def test_ci_failure_also_seen_on_base_does_not_use_a_coder_turn(self):
        original = self.prepare_ci_failure(base_log=CI_LOG)
        number, blockers = self.run_pilot()
        self.assertEqual(number, 23)
        self.assertIn(f"Same failure on base {self.base[:12]}", blockers[-1])
        self.assertEqual(self.models.sessions, [None])
        self.assertEqual(self.remote.branch_head, original)
        self.assertTrue(self.remote.pr.draft)

    def test_unverified_ci_repair_stays_a_draft_once_fresh_ci_is_green(self):
        self.prepare_ci_failure()
        self.run_pilot()
        self.remote.record_ci(self.remote.branch_head)
        self.models.resolutions = [
            {"id": "R1", "status": "unverified", "evidence": "The scenario was not checked."},
        ]
        number, blockers = self.run_pilot()
        self.assertEqual(number, 23)
        self.assertEqual(len(blockers), 1)
        self.assertIn("Unresolved review finding: R1", blockers[0])
        self.assertIn("The scenario was not checked.", blockers[0])
        self.assertEqual(self.remote.ready, [])
        self.assertTrue(self.remote.pr.draft)

    def prepare_ci_failure_after_claude_repair(self):
        self.models.findings = [POLL_FINDING]
        self.assertEqual(self.run_pilot(), (23, ("Required CI check needs a pass: unit",)))
        self.assertEqual(self.models.sessions, [None, "session-1"])
        reviewed = self.remote.branch_head
        self.remote.record_ci(reviewed, conclusion="failure", log=CI_LOG)
        self.remote.record_ci(self.base, event="push")
        return reviewed

    def test_resume_a_claude_repaired_draft_with_one_ci_repair(self):
        reviewed = self.prepare_ci_failure_after_claude_repair()
        self.assertEqual(self.run_pilot(), (23, ("Required CI check needs a pass: unit",)))
        repaired = self.remote.branch_head
        self.assertNotEqual(repaired, reviewed)
        self.assertEqual(self.models.sessions, [None, "session-1", "session-1"])
        self.assertEqual(self.models.reviews, 2)
        self.assertIn('"id": "R2"', self.models.code_prompts[-1])
        self.assertNotIn('"id": "R1"', self.models.code_prompts[-1])

        self.remote.record_ci(repaired, conclusion="failure", log=CI_LOG)
        self.assertEqual(self.run_pilot(), (23, ("Required CI check needs a pass: unit",)))
        self.assertEqual(len(self.models.sessions), 3)
        self.assertEqual(self.models.reviews, 2)
        self.assertEqual(self.remote.ready, [])

        self.remote.failed.remove(repaired)
        self.remote.record_ci(repaired)
        self.models.resolutions.append(
            {"id": "R2", "status": "resolved", "evidence": "Fresh browser assertion passed."}
        )
        self.assertEqual(self.run_pilot(), (23, ()))
        prompt = self.models.review_prompts[-1]
        for text in ('"id": "R1"', '"id": "R2"', "Earlier Claude-verified commit:", reviewed,
                     "Fresh CI verification:", repaired):
            self.assertIn(text, prompt)
        self.assertEqual(self.remote.ready, [(repaired, 23)])
        self.assertEqual((self.remote.pushes, self.remote.creates), (3, 1))

    def test_earlier_claude_finding_must_be_reverified_after_ci_repair(self):
        self.prepare_ci_failure_after_claude_repair()
        self.run_pilot()
        self.remote.record_ci(self.remote.branch_head)
        self.models.resolutions = [
            {"id": "R2", "status": "resolved", "evidence": "Fresh browser assertion passed."},
        ]
        _, blockers = self.run_pilot()
        self.assertEqual(len(blockers), 1)
        self.assertIn("Unresolved review finding: R1", blockers[0])
        self.assertIn("Claude omitted verification", blockers[0])
        self.assertEqual(self.remote.ready, [])
        self.assertTrue(self.remote.pr.draft)

    def publish_operator_edit(self, path):
        checkout = self.checkout.parent / "operator"
        worktree(self.checkout, checkout, self.remote.branch_head)
        (checkout / path).write_text("operator repair\n")
        git(checkout, "add", "--", path)
        git(checkout, "commit", "-m", "Correct the issue after CI repair")
        head = git(checkout, "rev-parse", "HEAD").strip()
        self.remote.branch_head = head
        self.remote.pr = replace(self.remote.pr, head_sha=head)
        return head

    def test_adoption_checks_the_exact_head_and_reverifies_both_repairs(self):
        self.prepare_ci_failure_after_claude_repair()
        self.run_pilot()
        head = self.publish_operator_edit("app/poll.txt")
        with self.assertRaisesRegex(PublicationBlocked, "expected commit"):
            self.pilot().adopt(960, "e" * 40)
        self.pilot().adopt(960, head)
        self.pilot().adopt(960, head)
        self.assertEqual(self.run_pilot(), (23, ("Required CI check needs a pass: unit",)))
        self.assertEqual(self.checked[-1], head)
        self.assertEqual(self.models.reviews, 2)

        self.remote.record_ci(head)
        self.models.resolutions.append(
            {"id": "R2", "status": "resolved", "evidence": "Fresh browser assertion passed."}
        )
        self.assertEqual(self.run_pilot(), (23, ()))
        prompt = self.models.review_prompts[-1]
        for proof in (f"Operator commit: {head}", '"id": "R1"', '"id": "R2"'):
            self.assertIn(proof, prompt)
        self.assertEqual(self.remote.ready, [(head, 23)])
        self.assertEqual(len(self.models.sessions), 3)
        self.assertEqual(self.remote.pushes, 3)

    def test_adoption_refuses_an_out_of_scope_edit(self):
        self.prepare_ci_failure_after_claude_repair()
        self.run_pilot()
        head = self.publish_operator_edit("outside.txt")
        with self.assertRaisesRegex(PublicationBlocked, "outside Allowed paths"):
            self.pilot().adopt(960, head)
        self.assertEqual(self.remote.ready, [])

    def test_unverified_claude_repair_blocks_before_ci_repair(self):
        self.models.findings = [POLL_FINDING]
        self.models.resolutions = [
            {"id": "R1", "status": "unverified", "evidence": "No supporting assertion."},
        ]
        self.run_pilot()
        self.remote.record_ci(self.remote.branch_head, conclusion="failure", log=CI_LOG)
        self.remote.record_ci(self.base, event="push")
        _, blockers = self.run_pilot()
        self.assertIn("Required CI check needs a pass: unit", blockers)
        self.assertIn("Unresolved review finding: R1", blockers[-1])
        self.assertEqual(self.models.sessions, [None, "session-1"])
        self.assertEqual(self.remote.ready, [])

    @patch("rosie.pilot.sleep")
    @patch("rosie.pilot.monotonic", side_effect=[0, 30, 300])
    def test_watch_repeats_the_wait_notice_and_checks_approval_on_resume(self, clock, sleep):
        notices = []

        def withdraw_after_three_polls(_):
            if sleep.call_count == 3:
                self.remote.approved = False
                self.remote.green.add(self.remote.branch_head)

        sleep.side_effect = withdraw_after_three_polls
        with self.assertRaisesRegex(PublicationBlocked, "Approval withdrawn"):
            self.run_pilot(watch=True, report=notices.append)
        head = self.remote.branch_head
        self.assertEqual(notices.count(f"Waiting for CI on draft PR #23 at {head[:12]} (unit)"), 2)
        self.assertTrue(self.remote.pr.draft)
        self.assertEqual(self.remote.ready, [])

    @patch("rosie.pilot.CI_WATCH_SECONDS", 5)
    @patch("rosie.pilot.sleep")
    @patch("rosie.pilot.monotonic", side_effect=[100, 105])
    def test_watch_has_a_bounded_wait_when_base_has_no_green_ci(self, clock, sleep):
        self.remote.pending.add(self.base)
        with self.assertRaisesRegex(PublicationBlocked, "CI watch timed out.*base main"):
            self.run_pilot(watch=True, report=lambda _: None)
        sleep.assert_called_once_with(5)
        self.assertEqual(self.models.sessions, [])

    def test_moving_main_refreshes_draft_and_requires_new_checks_and_review(self):
        self.run_pilot()
        original = self.remote.branch_head
        self.remote.green.add(original)
        base = self.advance_main()
        self.assertEqual(self.run_pilot(), (23, ("Required CI check needs a pass: unit",)))
        head = self.remote.branch_head
        self.assertEqual(git(self.checkout, "show", "-s", "--format=%P", head).split(),
                         [original, base])
        self.assertEqual(self.checked, [original, head])
        self.assertEqual(self.models.sessions, [None])
        self.assertEqual(self.models.reviews, 2)
        self.assertEqual(self.remote.creates, 1)
        self.assertEqual(self.remote.ready, [])
        self.remote.green.add(head)
        self.assertEqual(self.run_pilot(), (23, ()))
        self.assertEqual(self.remote.ready, [(head, 23)])

    def test_conflicting_base_does_not_update_the_draft(self):
        self.run_pilot()
        original = self.remote.branch_head
        self.advance_main("app/poll.txt")
        self.assertEqual(self.run_pilot(), (23, ("Required CI check needs a pass: unit",)))
        self.remote.green.add(original)
        with self.assertRaisesRegex(PublicationBlocked, "new base conflicts"):
            self.run_pilot()
        self.assertEqual(self.remote.branch_head, original)
        self.assertEqual(self.remote.pushes, 1)
        self.assertEqual(self.models.reviews, 1)

    def test_base_recovery_does_not_overwrite_an_independent_push(self):
        self.run_pilot()
        self.advance_main()
        self.remote.branch_head = "f" * 40
        with self.assertRaisesRegex(PublicationBlocked, "moved independently"):
            self.run_pilot()
        self.assertEqual(self.remote.branch_head, "f" * 40)
        self.assertEqual(self.remote.pushes, 1)

    def test_repair_after_base_refresh_resumes_coder_session(self):
        self.run_pilot()
        self.remote.green.add(self.remote.branch_head)
        base = self.advance_main()
        self.models.reviews = 0
        self.models.findings = [POLL_FINDING]
        self.run_pilot()
        self.assertEqual(self.models.sessions, [None, "session-1"])
        head = self.remote.branch_head
        self.assertEqual(git(self.checkout, "show", f"{head}:upstream.txt"), "another change on main\n")
        git(self.checkout, "merge-base", "--is-ancestor", base, head)
        self.assertEqual(self.remote.creates, 1)

    def test_main_advancing_after_review_preserves_the_finding(self):
        self.models.findings = [POLL_FINDING]
        review = self.models.review

        def advance_after_first_review(path, prompt):
            report = review(path, prompt)
            if self.models.reviews == 1:
                self.advance_main()
            return report

        self.models.review = advance_after_first_review
        self.run_pilot()
        self.assertEqual(self.models.sessions, [None, "session-1"])
        self.assertEqual(self.models.reviews, 2)
        self.assertIn('"id": "R1"', self.models.review_prompts[1])
        self.assertIn("Two timers each issue a request", self.models.review_prompts[1])
        self.assertEqual(self.remote.creates, 1)

    def test_base_refresh_excludes_unrelated_main_changes_from_repair_review(self):
        self.models.findings = [POLL_FINDING]
        self.models.resolutions = [
            {"id": "R1", "status": "unverified", "evidence": "No check covers both panels."}
        ]
        self.run_pilot()
        self.remote.green.add(self.remote.branch_head)
        self.advance_main("app/unrelated-main-change.txt")
        self.run_pilot()

        head = self.remote.branch_head
        self.remote.green.add(head)
        self.assertEqual(self.run_pilot(), (23, (
            "Unresolved review finding: R1 P1 app/poll.txt: Two panels are visible "
            "(No check covers both panels.)",
        )))
        prompt = self.models.review_prompts[-1]
        self.assertNotIn("unrelated-main-change.txt", prompt)
        self.assertIn("-turn 1\n+turn 2", prompt.split("Repair diff:\n", 1)[1])
        self.assertIn('"id": "R1"', prompt)
        self.assertEqual(self.models.sessions, [None, "session-1"])
        self.assertTrue(self.remote.pr.draft)
        self.assertEqual(self.remote.ready, [])

    def test_base_refresh_can_compare_task_patches_if_original_candidate_conflicts(self):
        self.models.findings = [POLL_FINDING]
        code = self.models.code

        def add_repair_file(path, prompt, session, save_session, *, evidence=None):
            message = code(path, prompt, session, save_session)
            if session:
                (path / "app/repair.txt").write_text("repair evidence\n")
            return message

        self.models.code = add_repair_file
        self.run_pilot()
        self.remote.green.add(self.remote.branch_head)
        (self.checkout / "app/poll.txt").write_text("turn 2\n")
        git(self.checkout, "add", "app/poll.txt")
        self.advance_main()
        self.run_pilot()

        prompt = self.models.review_prompts[-1]
        self.assertIn("The previous candidate conflicts with the current base", prompt)
        self.assertIn("app/repair.txt", prompt)
        self.assertIn("-before\n+turn 1", prompt.split("Previous task patch:\n", 1)[1])
        self.assertNotIn("upstream.txt", prompt)

    def test_base_recovery_reconciles_an_interrupted_push(self):
        self.run_pilot()
        self.remote.green.add(self.remote.branch_head)
        self.advance_main()
        self.remote.interrupt_after = "push"
        with self.assertRaisesRegex(ConnectionError, "Lost push"):
            self.run_pilot()
        recovered = self.remote.branch_head
        self.remote.interrupt_after = None
        self.run_pilot()
        self.assertEqual(self.remote.branch_head, recovered)
        self.assertEqual((self.remote.pushes, self.remote.creates), (2, 1))
        self.assertEqual(self.models.sessions, [None])

    def test_recovers_from_lost_writes_and_waits_for_current_head_ci(self):
        self.remote.interrupt_after = "push"
        with self.assertRaisesRegex(ConnectionError, "Lost push"):
            self.run_pilot()
        self.remote.interrupt_after = "pr"
        with self.assertRaisesRegex(ConnectionError, "Lost PR"):
            self.run_pilot()
        self.remote.interrupt_after = None
        result = self.run_pilot()
        self.assertEqual(result, (23, ("Required CI check needs a pass: unit",)))
        self.assertEqual((self.remote.pushes, self.remote.creates, self.models.reviews), (1, 1, 1))
        self.assertEqual(self.models.sessions, [None])
        sha = self.remote.branch_head
        self.remote.green.add(sha)
        self.assertEqual(self.run_pilot(), (23, ()))
        self.assertEqual(self.remote.ready, [(sha, 23)])
        with sqlite3.connect(self.config.state / "pilot.sqlite3") as db:
            self.assertIn(sha, db.execute("SELECT data FROM pilot").fetchone()[0])

    def test_repair_passes_evidence_both_ways_and_marks_same_pr_ready(self):
        self.models.findings = [POLL_FINDING]
        _, blockers = self.run_pilot()
        self.assertEqual(blockers, ("Required CI check needs a pass: unit",))
        self.assertEqual(self.models.sessions, [None, "session-1"])
        self.assertEqual((self.remote.pushes, self.remote.creates, self.models.reviews), (2, 1, 2))
        self.assertFalse(self.remote.ready)
        self.assertIn("Adjusted polling", self.models.review_prompts[0])
        self.assertIn("Two timers each issue a request", self.models.code_prompts[1])
        self.assertIn('"id": "R1"', self.models.code_prompts[1])
        handoff = self.models.review_prompts[1]
        original, repaired = self.checked
        self.assertIn(original, handoff)
        self.assertIn(repaired, handoff)
        self.assertIn("Two timers each issue a request", handoff)
        self.assertIn("Added the polling assertion.", handoff)
        self.assertIn("Repair diff:", handoff)
        self.assertIn("-turn 1\n+turn 2", handoff)
        self.assertIn("test output", handoff)
        self.remote.green.add(repaired)
        self.assertEqual(self.run_pilot(), (23, ()))
        self.assertEqual(self.remote.ready, [(repaired, 23)])
        self.assertEqual(self.models.reviews, 2)
        with sqlite3.connect(self.config.state / "pilot.sqlite3") as db:
            row = db.execute("SELECT data FROM pilot").fetchone()
        ledger = json.loads(row[0])["ledger"]
        self.assertEqual(ledger[1]["repair_of"], original)
        self.assertEqual(ledger[1]["sha"], repaired)
        self.assertEqual(ledger[1]["coder_replies"][0]["id"], "R1")
        self.assertEqual(ledger[1]["resolutions"], self.models.resolutions)

    def test_unverified_repair_stays_a_draft_even_with_green_ci(self):
        self.models.findings = [POLL_FINDING]
        self.models.resolutions = [
            {"id": "R1", "status": "unverified", "evidence": "No check covers both panels."}
        ]
        self.run_pilot()
        self.remote.green.add(self.remote.branch_head)
        self.assertEqual(self.run_pilot(), (23, (
            "Unresolved review finding: R1 P1 app/poll.txt: Two panels are visible "
            "(No check covers both panels.)",
        )))
        self.assertTrue(self.remote.pr.draft)
        self.assertEqual(self.remote.ready, [])
        self.assertEqual((len(self.models.sessions), self.models.reviews), (2, 2))

    def test_new_finding_gets_one_more_repair_and_preserves_the_original(self):
        self.models.findings = [POLL_FINDING]
        self.models.followup_findings = [dict(POLL_FINDING, scenario="Polling never restarts")]
        model_review = self.models.review

        def review(path, prompt):
            if '"id": "R2"' in prompt:
                self.models.followup_findings = []
                self.models.resolutions.append(
                    {"id": "R2", "status": "resolved", "evidence": "It restarts."}
                )
            return model_review(path, prompt)

        with patch.object(self.models, "review", side_effect=review):
            self.run_pilot()
        self.assertEqual(self.models.sessions, [None, "session-1", "session-1"])
        self.assertIn('"id": "R1"', self.models.review_prompts[-1])
        self.assertIn('"id": "R2"', self.models.review_prompts[-1])
        self.remote.green.add(self.remote.branch_head)
        self.assertEqual(self.run_pilot(), (23, ()))

    def test_refusal_of_an_existing_test_edit_is_saved_on_the_reviewed_sha(self):
        self.config = replace(self.config, test_paths=("app/",))
        model_review = self.models.review

        def review(path, prompt):
            return dict(model_review(path, prompt), test_changes_approved=False)

        with patch.object(self.models, "review", side_effect=review):
            for _ in range(2):
                self.assertEqual(self.run_pilot(), (23, (
                    "Claude did not approve changes to existing tests",
                )))
        self.assertEqual(self.models.reviews, 1)
        self.assertEqual(self.remote.ready, [])

    def test_omitted_resolution_does_not_close_the_original_finding(self):
        self.models.findings = [POLL_FINDING]
        self.models.resolutions = []
        self.run_pilot()
        self.remote.green.add(self.remote.branch_head)
        _, blockers = self.run_pilot()
        self.assertIn("Claude omitted verification", blockers[0])
        self.assertEqual(self.remote.ready, [])

    def test_repeated_failure_keeps_original_id_and_blocks_readiness(self):
        self.models.findings = [POLL_FINDING]
        self.models.followup_findings = [POLL_FINDING]
        self.run_pilot()
        self.remote.green.add(self.remote.branch_head)
        _, blockers = self.run_pilot()
        self.assertEqual(len(blockers), 1)
        self.assertIn("R1 P1 app/poll.txt", blockers[0])
        self.assertIn("same failure again", blockers[0])
        self.assertEqual(self.remote.ready, [])

    def test_invalid_coder_reply_does_not_publish_unreviewed_edits(self):
        self.models.findings = [POLL_FINDING]
        code = self.models.code

        def invalid_reply(path, prompt, session, save_session, *, evidence=None):
            message = code(path, prompt, session, save_session)
            return '{"replies":[]}' if session else message

        self.models.code = invalid_reply
        with self.assertRaisesRegex(PublicationBlocked, "Codex omitted a reply for R1"):
            self.run_pilot()
        self.assertEqual((self.remote.pushes, self.models.reviews), (1, 1))
        self.assertTrue(self.remote.pr.draft)

    def test_coder_can_dispute_a_finding_without_manufacturing_a_patch(self):
        self.models.findings = [POLL_FINDING]
        code = self.models.code

        def dispute(path, prompt, session, save_session, *, evidence=None):
            if not session:
                return code(path, prompt, session, save_session)
            return json.dumps({"replies": [
                {"id": "R1", "status": "disputed", "evidence": "Both panels share the timer."}
            ]})

        self.models.code = dispute
        self.run_pilot()
        self.assertEqual(self.remote.pushes, 1)
        self.assertIn("Both panels share the timer.", self.models.review_prompts[1])
        self.remote.green.add(self.remote.branch_head)
        self.assertEqual(self.run_pilot(), (23, ()))

    def test_failed_check_keeps_candidate_local(self):
        self.passed = False
        with self.assertRaisesRegex(PublicationBlocked, "Local check unit failed"):
            self.run_pilot()
        self.assertEqual(self.remote.pushes, 0)
        self.passed = True
        self.run_pilot()
        self.assertEqual(len(self.models.sessions), 1)

    def test_resumes_saved_candidate_with_one_local_check_repair(self):
        self.passed = False
        with self.assertRaises(PublicationBlocked):
            self.run_pilot()
        initial = self.checked[0]

        def local(checkout, sha, check):
            self.checked.append(sha)
            passed = sha != initial
            return LocalCheckRun(CheckResult(check.name, sha, passed),
                                 "FAIL app/tests/poll.spec.ts > checks timer\nExpected: one timer",
                                 None if passed else "Isolated check exited with status 1")

        pilot = Pilot(self.config, self.remote, self.models, local)
        notices = []
        with patch("rosie.pilot.sleep", side_effect=lambda _: self.remote.green.add(self.remote.branch_head)):
            self.assertEqual(pilot.run(960, watch=True, report=notices.append), (23, ()))
        head = self.remote.branch_head
        self.assertEqual(self.checked, [initial, initial, self.base, head])
        self.assertEqual(git(self.checkout, "rev-parse", f"{head}^").strip(), initial)
        self.assertEqual(self.models.sessions, [None, "session-1"])
        self.assertIn("#960: Codex starting local-check repair", notices)
        self.assertIn("Expected: one timer", self.models.code_prompts[-1])
        self.assertIn("Expected: one timer", self.models.review_prompts[-1])
        self.assertEqual(self.remote.pushes, 1)
        self.assertEqual(self.remote.ready, [(head, 23)])

    def test_local_failure_on_base_stops_before_repair_or_publication(self):
        def local(checkout, sha, check):
            self.checked.append(sha)
            return LocalCheckRun(CheckResult(check.name, sha, False),
                                 "FAIL app/tests/poll.spec.ts > checks timer",
                                 "Isolated check exited with status 1")

        pilot = Pilot(self.config, self.remote, self.models, local)
        with self.assertRaisesRegex(PublicationBlocked, "same check also failed on base"):
            pilot.run(960)
        self.assertEqual(self.checked[1:], [self.base])
        self.assertEqual(len(self.models.sessions), 1)
        self.assertEqual(self.remote.pushes, 0)

    def test_failed_local_repair_remains_bounded_after_restart(self):
        def local(checkout, sha, check):
            passed = sha == self.base
            return LocalCheckRun(CheckResult(check.name, sha, passed),
                                 "FAIL app/tests/poll.spec.ts > checks timer",
                                 None if passed else "Isolated check exited with status 1")

        for _ in range(2):
            pilot = Pilot(self.config, self.remote, self.models, local)
            with self.assertRaisesRegex(PublicationBlocked, "Local-check repair already used"):
                pilot.run(960)
        self.assertEqual(len(self.models.sessions), 2)
        self.assertEqual(self.models.reviews, 0)
        self.assertEqual(self.remote.pushes, 0)

    def test_local_repair_cannot_change_a_test_added_in_initial_candidate(self):
        original_code = self.models.code

        def code(path, prompt, session, save_session, *, evidence=None):
            result = original_code(path, prompt, session, save_session)
            test = path / "app/tests/poll.spec.ts"
            test.parent.mkdir(exist_ok=True)
            test.write_text("weakened\n" if session else "original assertion\n")
            return result

        def local(checkout, sha, check):
            passed = sha == self.base
            return LocalCheckRun(CheckResult(check.name, sha, passed),
                                 "FAIL app/tests/poll.spec.ts > checks timer",
                                 None if passed else "Isolated check exited with status 1")

        self.models.code = code
        pilot = Pilot(self.config, self.remote, self.models, local)
        with self.assertRaisesRegex(PublicationBlocked, "changed a test file: app/tests/poll.spec.ts"):
            pilot.run(960)
        self.assertEqual(self.remote.pushes, 0)

    def test_empty_turn_reports_coder_message_and_allows_an_explicit_retry(self):
        original = self.models.code

        def empty_turn(path, prompt, session, save_session, *, evidence=None):
            self.models.sessions.append(session)
            save_session("session-1")
            return "Could not edit the file."

        self.models.code = empty_turn
        with self.assertRaisesRegex(PublicationBlocked, "Could not edit the file"):
            self.run_pilot()
        self.assertEqual(self.remote.pushes, 0)
        self.assertEqual(self.models.sessions, [None])

        self.models.code = original
        self.run_pilot()
        self.assertEqual(self.models.sessions, [None, "session-1"])
        self.assertEqual(self.remote.pushes, 1)

    def test_retry_recovers_old_empty_turn_without_losing_the_session(self):
        def empty_turn(path, prompt, session, save_session, *, evidence=None):
            save_session("session-1")
            return ""

        original = self.models.code
        self.models.code = empty_turn
        with self.assertRaisesRegex(PublicationBlocked, "no new tracked changes"):
            self.run_pilot()

        with sqlite3.connect(self.config.state / "pilot.sqlite3") as db:
            db.execute("""UPDATE pilot SET data = json_remove(
                json_set(data, '$.turn_completed', json('true')), '$.coder_message'
            )""")
        self.models.code = original
        self.run_pilot()
        self.assertEqual(self.models.sessions, ["session-1"])
        self.assertEqual(self.remote.pushes, 1)

    def test_declines_blocked_issue_before_coding(self):
        self.remote.blocked = [959]
        with self.assertRaisesRegex(PublicationBlocked, "blocked by 959"):
            self.run_pilot()
        self.assertEqual(self.models.sessions, [])

    def test_declines_changes_outside_issue_scope(self):
        self.models.target = "unrelated.txt"
        with self.assertRaisesRegex(PublicationBlocked, "outside Allowed paths"):
            self.run_pilot()
        self.assertEqual(self.remote.pushes, 0)
