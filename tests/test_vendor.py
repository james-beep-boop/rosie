import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from rosie.vendor import Vendors, parse_review


class VendorTests(unittest.TestCase):
    def test_claude_failure_with_empty_stderr_reports_the_structured_error(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        for directory in ("codex-home", "claude-home"):
            (root / directory).mkdir()
        runner = Vendors(Path("/bin/true"), Path("/bin/true"), root / "codex-home",
                         root / "claude-home", 5)
        event = json.dumps({"type": "result", "subtype": "error_during_execution",
                            "is_error": True, "errors": ["Subscription limit reached"]})
        program = f"print({event!r}); raise SystemExit(1)"
        with patch.object(runner, "_command", return_value=[sys.executable, "-c", program]):
            with self.assertRaisesRegex(RuntimeError,
                                        "Claude CLI exited with status 1: Subscription limit reached"):
                runner.review(root, "Review the candidate.")

    def test_codex_helpers_remain_next_to_the_sandboxed_binary(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            for name in ("bin", "codex-home", "claude-home", "scratch"):
                (root / name).mkdir()
            for name in ("codex", "claude", "codex-code-mode-host", "codex-exec-server", "private"):
                (root / "bin" / name).touch()
            runner = Vendors(root / "bin/codex", root / "bin/claude",
                             root / "codex-home", root / "claude-home", 1)
            args = runner._command(runner.codex, runner.codex_home, "CODEX_HOME",
                                   root, root / "scratch", ("--help",))
            for name in ("codex", "codex-code-mode-host", "codex-exec-server"):
                mount = args.index(f"/model-bin/{name}")
                self.assertEqual(args[mount - 2:mount], ["--ro-bind", str(root / "bin" / name)])
            self.assertEqual(args[-3:], ["--", "/model-bin/codex", "--help"])
            self.assertNotIn(str(root / "bin"), args)
            self.assertNotIn(str(root / "bin/private"), args)
            claude = runner._command(runner.claude, runner.claude_home, "CLAUDE_CONFIG_DIR",
                                     root, root / "scratch", ("--help",))
            self.assertNotIn("/model-bin/codex-code-mode-host", claude)

    def test_malformed_review_is_distinct_from_no_findings(self):
        good = {"type": "result", "subtype": "success", "is_error": False,
                "structured_output": {"findings": [], "resolutions": [],
                                      "test_changes_approved": False}}
        self.assertEqual(parse_review(good)["findings"], [])
        for bad in (good | {"is_error": True}, good | {"structured_output": {}},
                    good | {"structured_output": {"findings": [{"severity": "P2"}],
                                                  "resolutions": [],
                                                  "test_changes_approved": True}}):
            with self.subTest(bad=bad), self.assertRaises(RuntimeError):
                parse_review(bad)

    def test_codex_resume_keeps_sandbox_and_session(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            for directory in ("codex-home", "claude-home"):
                (root / directory).mkdir()
            runner = Vendors(Path("/bin/true"), Path("/bin/true"), root / "codex-home",
                             root / "claude-home", 1)
            session = "01234567-89ab-cdef-0123-456789abcdef"
            saved = []

            def fake_events(binary, profile, variable, worktree, args, prompt, on_event, *, evidence):
                self.assertIn("sandbox_workspace_write.network_access=false", args)
                self.assertIn("workspace-write", args)
                self.assertEqual(args[-3:], ["resume", session, "-"])
                self.assertEqual(prompt, "Task")
                self.assertEqual(evidence, root / "evidence")
                on_event({"type": "thread.started", "thread_id": session})
                on_event({"type": "item.completed",
                          "item": {"type": "agent_message", "text": "Could not edit the file."}})
                return [{"type": "turn.completed"}]

            with patch.object(runner, "_events", side_effect=fake_events):
                message = runner.code(root, "Task", session, saved.append, evidence=root / "evidence")
            self.assertEqual(saved, [session])
            self.assertEqual(message, "Could not edit the file.")
