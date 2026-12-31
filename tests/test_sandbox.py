import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from rosie.sandbox import (
    CheckBoundaryError,
    Formatter,
    LocalCheck,
    _sandbox_command,
    run_formatter,
    run_local_check,
)


class IsolatedCheckTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = root / "repo"
        self.repo.mkdir()
        self.git("init", "--quiet")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.test")
        (self.repo / "tracked").write_text("candidate\n")
        self.git("add", "tracked")
        self.git("commit", "--quiet", "-m", "candidate")
        self.sha = self.git("rev-parse", "HEAD")
        self.worktree = root / "candidate"
        self.git("worktree", "add", "--quiet", "--detach", str(self.worktree))

    def git(self, *args):
        return subprocess.check_output(("git", *args), cwd=self.repo, text=True).strip()

    def run_fake_check(self, script, timeout=2):
        check = LocalCheck("verify", ("test-command",), timeout)
        # Exercise the real process and Git checks with a stand-in for bubblewrap.
        with patch("rosie.sandbox._sandbox_command", return_value=[sys.executable, "-c", script]):
            return run_local_check(self.worktree, self.sha, check)

    def test_mount_plan_keeps_only_the_worktree_and_scratch_writable(self):
        scratch = self.worktree.parent / "scratch"
        argv = _sandbox_command(self.worktree, scratch, LocalCheck("verify", ("ls", "-a"), 5))
        writable = [argv[index + 2] for index, arg in enumerate(argv) if arg == "--bind"]
        self.assertEqual(writable, ["/scratch", "/work"])
        self.assertIn("--unshare-all", argv)
        self.assertIn("--clearenv", argv)
        self.assertEqual(argv[-3:], ["--", "ls", "-a"])
        self.assertIn("/work/.git", argv)

    def test_formatter_mounts_only_selected_files_writable(self):
        formatter = Formatter(LocalCheck("format", ("prettier", "--write", "--"), 5),
                              re.compile("tracked"))
        with patch("rosie.sandbox._sandbox_command", wraps=_sandbox_command) as build, patch(
                "rosie.sandbox.subprocess.Popen", side_effect=FileNotFoundError("test")):
            _, reason = run_formatter(self.worktree, formatter, ("tracked",))
        self.assertIn("Could not start isolated check", reason)
        check = build.call_args.args[2]
        self.assertEqual(check.argv[-2:], ("--", "/work/tracked"))
        argv = _sandbox_command(*build.call_args.args, **build.call_args.kwargs)
        writable = [argv[i + 2] for i, arg in enumerate(argv) if arg == "--bind"]
        self.assertEqual(writable, ["/scratch", "/work", "/work/tracked"])
        remount = argv.index("--remount-ro")
        self.assertEqual(argv[remount + 1], "/work")
        self.assertLess(remount, argv.index("/work/tracked"))

    def test_formatter_refuses_symlinks_and_hardlinks(self):
        formatter = Formatter(LocalCheck("format", ("prettier",), 5), re.compile("alias"))
        alias = self.worktree / "alias"
        alias.symlink_to(self.worktree / "tracked")
        with self.assertRaisesRegex(CheckBoundaryError, "symlink"):
            run_formatter(self.worktree, formatter, ("alias",))
        alias.unlink()
        alias.hardlink_to(self.worktree / "tracked")
        with self.assertRaisesRegex(CheckBoundaryError, "regular file"):
            run_formatter(self.worktree, formatter, ("alias",))

    def test_localhost_uses_only_read_only_loopback_records(self):
        check = LocalCheck("verify", ("test-command",), 5)

        def inspect(worktree, scratch, check, dependencies, *, writable_files):
            argv = _sandbox_command(worktree, scratch, check, dependencies)
            readonly = {argv[i + 2]: Path(argv[i + 1])
                        for i, arg in enumerate(argv) if arg == "--ro-bind"}
            self.assertEqual(readonly["/etc/hosts"].read_text(),
                             "127.0.0.1 localhost\n::1 localhost\n")
            self.assertEqual(readonly["/etc/nsswitch.conf"].read_text(), "hosts: files\n")
            self.assertNotIn("/etc/resolv.conf", argv)
            scratch_mount = argv.index("/scratch")
            self.assertEqual(Path(argv[scratch_mount - 1]), scratch / "home")
            self.assertNotIn("--share-net", argv)
            return [sys.executable, "-c", "pass"]

        with patch("rosie.sandbox._sandbox_command", side_effect=inspect):
            self.assertTrue(run_local_check(self.worktree, self.sha, check).result.passed)

    def test_clean_check_produces_commit_specific_evidence(self):
        run = self.run_fake_check("print('pass')")
        self.assertTrue(run.result.passed)
        self.assertEqual(run.result.sha, self.sha)
        self.assertEqual(run.output, "pass\n")

    def test_successful_process_that_modifies_tracked_content_fails_verification(self):
        run = self.run_fake_check("from pathlib import Path; Path('tracked').write_text('dirty')")
        self.assertFalse(run.result.passed)
        self.assertIn("tracked changes", run.reason)

    def test_timeout_does_not_produce_passing_evidence(self):
        run = self.run_fake_check("import time; time.sleep(30)", timeout=0.1)
        self.assertFalse(run.result.passed)
        self.assertIn("timed out", run.reason)

    def test_sandbox_launch_failure_does_not_fall_back_to_host_execution(self):
        check = LocalCheck("verify", ("test-command",), 2)
        with patch("rosie.sandbox._sandbox_command", return_value=["/missing/bwrap"]):
            run = run_local_check(self.worktree, self.sha, check)
        self.assertFalse(run.result.passed)
        self.assertIn("Could not start isolated check", run.reason)

    def test_requires_a_linked_worktree_at_the_candidate(self):
        check = LocalCheck("verify", ("test-command",), 2)
        with self.assertRaisesRegex(CheckBoundaryError, "linked Git worktree"):
            run_local_check(self.repo, self.sha, check)
        with self.assertRaisesRegex(CheckBoundaryError, "differs from the candidate"):
            run_local_check(self.worktree, "0" * 40, check)
