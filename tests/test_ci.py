import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock

from rosie.ci import diagnose_failure, parse_test_failures, save_ci_evidence, verify_jobs
from rosie.publication import Candidate, PublicationBlocked


class CIEvidenceTests(unittest.TestCase):
    def test_saves_complete_logs_and_artifacts_in_one_reusable_directory(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        remote = Mock()
        remote.job_log.return_value = "First line\n" + ("Detail\n" * 5000) + "Last line\n"
        remote.workflow_artifacts.return_value = [
            {"id": 41, "name": "test-results", "expired": False,
             "created_at": "2026-12-30T00:01:00Z", "size_in_bytes": 100},
        ]
        bundle = io.BytesIO()
        with zipfile.ZipFile(bundle, "w") as archive:
            archive.writestr("test-results/report.txt", "screenshot metadata")
        remote.artifact_archive.return_value = bundle.getvalue()
        diagnostic = {"run_id": 7, "attempt": 2, "failed_sha": "a", "base_sha": "b",
                      "logs": [{"id": 93, "name": "test:e2e", "revision": "draft"}]}
        result = save_ci_evidence(remote, folder, diagnostic)
        self.assertEqual((result / "draft-93.log").read_text(), remote.job_log.return_value)
        self.assertEqual((result / "artifact-41/test-results/report.txt").read_text(),
                         "screenshot metadata")
        self.assertEqual(json.loads((result / "INDEX.json").read_text())["attempt"], 2)
        self.assertEqual(save_ci_evidence(remote, folder, diagnostic), result)
        remote.artifact_archive.assert_called_once_with(41)

    def test_parser_distinguishes_progress_retries_and_failure_assertions(self):
        log = (
            "2026-12-22T04:38:00.000Z [2/3] [chromium] › tests/e2e/poll.spec.ts:4:1 › passes\n"
            "2026-12-22T04:38:01.000Z [3/3] [chromium] › tests/e2e/poll.spec.ts:6:1 › flakes (retry #1)\n"
            "\x1b[31m FAIL  tests/unit/poll.spec.ts > timer > issues one request\x1b[0m\n"
            " AssertionError: expected 2 to be 1\n"
            " \x1b[32mExpected: 1\x1b[0m\n"
            " Received: \x1b]8;;https://hidden.invalid\x07\x1b[31m2\x1b[0m\x1b]8;;\x07\n"
        )
        self.assertEqual(parse_test_failures(log, include_flaky=True), {
            ("tests/e2e/poll.spec.ts", "flakes", "chromium"): [],
            ("tests/unit/poll.spec.ts", "timer > issues one request", ""): [
                "AssertionError: expected 2 to be 1", "Expected: 1", "Received: 2",
            ],
        })

    def test_playwright_handoff_uses_terminal_failures_and_preserves_base_flakes(self):
        log = """
  1) [chromium] › tests/e2e/poll.spec.ts:2:1 › fails ─────────
     Error: expected 1 got 2
     Locator: locator('#poll')
  2) [chromium] › tests/e2e/poll.spec.ts:4:1 › recovers ───────
     Error: expected title to be visible
  1 failed
     [chromium] › tests/e2e/poll.spec.ts:2:1 › fails ───
  1 flaky
     [chromium] › tests/e2e/poll.spec.ts:4:1 › recovers
  25 passed (1m)
"""
        self.assertEqual(parse_test_failures(log), {
            ("tests/e2e/poll.spec.ts", "fails", "chromium"): [
                "Error: expected 1 got 2", "Locator: locator('#poll')",
            ],
        })
        self.assertIn(("tests/e2e/poll.spec.ts", "recovers", "chromium"),
                      parse_test_failures(log, include_flaky=True))

    def test_gate_evidence_uses_the_failed_shard_and_verifies_its_test_step(self):
        remote = Mock()
        before = Candidate("owner/repo", 4, "main", "a" * 40, "Title", "Spec")
        after = Candidate("owner/repo", 4, "main", "b" * 40, "Title", "Spec")
        base = "c" * 40
        runs = [dict(id=n, workflow_id=7, run_attempt=2, status="completed",
                     html_url=f"https://github.com/owner/repo/actions/runs/{n}") for n in (1, 2, 3)]
        by_sha = {before.sha: runs[0], base: runs[1], after.sha: runs[2]}
        remote.workflow_runs.side_effect = lambda sha, branch, event: {7: by_sha[sha]}
        gate = {"id": 100, "name": "gate", "conclusion": "failure"}

        def shard(run_id, conclusion, step_result):
            return {"id": run_id * 100 + 1, "name": "suite (e2e 1/2)", "conclusion": conclusion,
                    "html_url": f"https://github.com/owner/repo/actions/runs/{run_id}/job/{run_id * 100 + 1}",
                    "steps": [{"name": "test:e2e", "conclusion": step_result}]}

        failed = shard(1, "failure", "failure")
        jobs = {1: [gate, failed], 2: [shard(2, "success", "success")],
                3: [shard(3, "success", "skipped")]}
        remote.workflow_jobs.side_effect = lambda run: jobs[run["id"]]
        remote.job_log.side_effect = lambda job_id: {
            101: ("1) [chromium] › tests/e2e/poll.spec.ts:2:1 › keeps polling\n Error: expected 1 got 2\n"
                  " 1 failed\n [chromium] › tests/e2e/poll.spec.ts:2:1 › keeps polling"),
            201: "[1/1] [chromium] › tests/e2e/poll.spec.ts:2:1 › keeps polling\n 1 passed",
        }[job_id]

        diagnostic = diagnose_failure(remote, before, base, ("gate",))
        self.assertEqual(diagnostic["findings"][0]["observed"], "Error: expected 1 got 2")
        self.assertEqual(diagnostic["jobs"][0]["draft"]["job"], "suite (e2e 1/2)")
        with self.assertRaisesRegex(PublicationBlocked, "No passing CI verification"):
            verify_jobs(remote, after, diagnostic)
        jobs[3] = [shard(3, "success", "success")]
        self.assertEqual(verify_jobs(remote, after, diagnostic)["jobs"][0]["passed_steps"], ["test:e2e"])
        remote.workflow_runs.assert_any_call(base, "main", "push")
        remote.workflow_runs.assert_any_call(after.sha, "rosie/4", "pull_request")
