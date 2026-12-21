import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from rosie.vendor import Vendors, parse_review


class VendorTests(unittest.TestCase):
    def test_malformed_review_is_distinct_from_no_findings(self):
        good = {"type": "result", "subtype": "success", "is_error": False,
                "structured_output": {"findings": [], "test_changes_approved": False}}
        self.assertEqual(parse_review(good)["findings"], [])
        for bad in (good | {"is_error": True}, good | {"structured_output": {}},
                    good | {"structured_output": {"findings": [{"severity": "P2"}],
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

            def fake_events(binary, profile, variable, worktree, args, prompt, on_event):
                self.assertIn("sandbox_workspace_write.network_access=false", args)
                self.assertIn("workspace-write", args)
                self.assertEqual(args[-3:], ["resume", session, "-"])
                self.assertEqual(prompt, "Task")
                on_event({"type": "thread.started", "thread_id": session})
                on_event({"type": "item.completed",
                          "item": {"type": "agent_message", "text": "Could not edit the file."}})
                return [{"type": "turn.completed"}]

            with patch.object(runner, "_events", side_effect=fake_events):
                message = runner.code(root, "Task", session, saved.append)
            self.assertEqual(saved, [session])
            self.assertEqual(message, "Could not edit the file.")
