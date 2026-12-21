import sqlite3
import tempfile
import unittest
from pathlib import Path

from rosie.cli import Config
from rosie.pilot import Pilot, git
from rosie.publication import PublicationBlocked
from rosie.readiness import CheckResult
from rosie.sandbox import LocalCheck, LocalCheckRun
from test_publication import FakeGitHub


class GitHub(FakeGitHub):
    def __init__(self, base):
        super().__init__()
        self.base = base
        self.green = set()
        self.ready = []
        self.blocked = []

    def issue(self, number, approver):
        return {"title": "Adjust polling", "body": "Add timer coverage.\nAllowed paths: app/"}

    def incomplete_dependencies(self, number):
        return self.blocked

    def head(self, branch):
        return self.base if branch == "main" else super().head(branch)

    def check_results(self, sha):
        return (CheckResult("unit", sha, sha == self.base or sha in self.green),)

    def mark_ready(self, candidate, number):
        self.ready.append((candidate.sha, number))


class Models:
    def __init__(self):
        self.sessions = []
        self.reviews = 0
        self.findings = []
        self.target = "app/poll.txt"

    def code(self, path, prompt, session, save_session):
        self.sessions.append(session)
        save_session("session-1")
        (path / self.target).write_text(f"turn {len(self.sessions)}\n")

    def review(self, path, prompt):
        self.reviews += 1
        return {"findings": self.findings if self.reviews == 1 else [],
                "test_changes_approved": True}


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

    def run_pilot(self):
        def local(checkout, sha, check):
            self.assertEqual(git(checkout, "rev-parse", "HEAD").strip(), sha)
            self.checked.append(sha)
            return LocalCheckRun(CheckResult(check.name, sha, self.passed), "test output",
                                 None if self.passed else "failed")
        return Pilot(self.config, self.remote, self.models, local).run(960)

    def advance_main(self, path="upstream.txt"):
        (self.checkout / path).write_text("another change on main\n")
        git(self.checkout, "add", "--", path)
        git(self.checkout, "commit", "-m", "Upstream change")
        self.remote.base = git(self.checkout, "rev-parse", "HEAD").strip()
        return self.remote.base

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
        base = self.advance_main()
        self.models.reviews = 0
        self.models.findings = [{"severity": "P1", "path": "app/poll.txt", "scenario": "Regression"}]
        self.run_pilot()
        self.assertEqual(self.models.sessions, [None, "session-1"])
        head = self.remote.branch_head
        self.assertEqual(git(self.checkout, "show", f"{head}:upstream.txt"), "another change on main\n")
        git(self.checkout, "merge-base", "--is-ancestor", base, head)
        self.assertEqual(self.remote.creates, 1)

    def test_base_recovery_reconciles_an_interrupted_push(self):
        self.run_pilot()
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

    def test_repair_resumes_same_session_and_publishes_same_pr(self):
        self.models.findings = [{"severity": "P1", "path": "app/poll.txt", "scenario": "A repeat"}]
        _, blockers = self.run_pilot()
        self.assertEqual(blockers, ("Required CI check needs a pass: unit",))
        self.assertEqual(self.models.sessions, [None, "session-1"])
        self.assertEqual((self.remote.pushes, self.remote.creates, self.models.reviews), (2, 1, 2))
        self.assertFalse(self.remote.ready)

    def test_failed_check_keeps_candidate_local(self):
        self.passed = False
        with self.assertRaisesRegex(PublicationBlocked, "Local check unit failed"):
            self.run_pilot()
        self.assertEqual(self.remote.pushes, 0)
        self.passed = True
        self.run_pilot()
        self.assertEqual(len(self.models.sessions), 1)

    def test_empty_turn_reports_coder_message_and_allows_an_explicit_retry(self):
        original = self.models.code

        def empty_turn(path, prompt, session, save_session):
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
        def empty_turn(path, prompt, session, save_session):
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
