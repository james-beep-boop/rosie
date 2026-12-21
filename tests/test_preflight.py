import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from rosie.cli import Config
from rosie.pilot import git
from rosie.preflight import preflight
from rosie.publication import PublicationBlocked
from rosie.readiness import CheckResult
from rosie.sandbox import LocalCheck, LocalCheckRun


class PreflightTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        checkout = root / "repo"
        checkout.mkdir()
        git(checkout, "init", "-q")
        git(checkout, "config", "user.email", "test@example.test")
        git(checkout, "config", "user.name", "Test")
        git(checkout, "commit", "--allow-empty", "-m", "fixture")
        self.sha = git(checkout, "rev-parse", "HEAD").strip()
        self.config = Config("owner/repo", "main", "owner", checkout, root / "state",
                             (LocalCheck("unit", ("true",), 3),), ("gate",), ("app/tests/",))
        self.remote = Mock()
        self.remote.head.return_value = self.sha
        self.remote.check_results.return_value = (CheckResult("gate", self.sha, True),)
        self.models = Mock()
        self.check = Mock(return_value=LocalCheckRun(CheckResult("unit", self.sha, True), ""))

    def run_preflight(self):
        def git_without_remote(path, *args):
            if "push" in args:
                self.assertIn("--dry-run", args)
                return ""
            return git(path, *args)

        with patch("rosie.preflight.git", side_effect=git_without_remote):
            preflight(self.config, self.remote, self.models, self.check, report=lambda _: None)

    def test_preflight_checks_a_disposable_worktree_without_starting_a_task(self):
        self.run_preflight()
        worktree = self.check.call_args.args[0]
        self.models.check_auth.assert_called_once_with(worktree)
        self.assertFalse(worktree.exists())
        self.assertEqual(git(self.config.checkout, "worktree", "list").count("\n"), 1)
        self.assertFalse((self.config.state / "pilot.sqlite3").exists())
        self.remote.issue.assert_not_called()
        self.models.code.assert_not_called()
        self.models.review.assert_not_called()

    def test_check_failure_also_cleans_up_the_preflight_worktree(self):
        self.check.return_value = LocalCheckRun(
            CheckResult("unit", self.sha, False), "missing test dependency", "exit 1",
        )
        with self.assertRaisesRegex(PublicationBlocked, "missing test dependency"):
            self.run_preflight()
        self.assertEqual((self.config.state / "preflight-unit.log").read_text(),
                         "missing test dependency")
        self.assertFalse(self.check.call_args.args[0].exists())
        self.assertEqual(git(self.config.checkout, "worktree", "list").count("\n"), 1)
