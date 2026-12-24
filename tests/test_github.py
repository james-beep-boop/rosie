import json
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from rosie.github import GitHubRemote
from rosie.publication import Candidate
from rosie.readiness import CheckResult, incomplete_ci


class GitHubRemoteTests(unittest.TestCase):
    def setUp(self):
        self.remote = GitHubRemote("owner/repo", Path("."))
        self.candidate = Candidate("owner/repo", 7, "main", "b" * 40, "Title", "Spec",
                                   previous_sha="a" * 40)

    @patch("rosie.github.subprocess.run")
    def test_push_requires_ancestor_and_uses_exact_lease(self, run):
        self.remote.push(self.candidate)
        ancestry, push = [call.args[0] for call in run.call_args_list]
        self.assertEqual(ancestry, (
            "git", "merge-base", "--is-ancestor", "a" * 40, "b" * 40,
        ))
        self.assertIn("--force-with-lease=refs/heads/rosie/7:" + "a" * 40, push)
        self.assertIn("b" * 40 + ":refs/heads/rosie/7", push)

    @patch("rosie.github.subprocess.run")
    def test_non_fast_forward_candidate_never_pushes(self, run):
        run.side_effect = subprocess.CalledProcessError(1, "git merge-base")
        with self.assertRaises(subprocess.CalledProcessError):
            self.remote.push(self.candidate)
        self.assertEqual(run.call_count, 1)

    @patch("rosie.github.subprocess.run")
    def test_branch_lookup_ignores_prefix_matches(self, run):
        run.return_value.stdout = json.dumps([
            {"ref": "refs/heads/rosie/70", "object": {"sha": "a" * 40}},
        ])
        self.assertIsNone(self.remote.head("rosie/7"))

    @patch.object(GitHubRemote, "_api")
    def test_checks_distinguish_pending_failed_and_missing_on_exact_commit(self, api):
        sha = self.candidate.sha
        api.side_effect = [
            [[{"id": 1, "context": "external", "state": "pending"}]],
            [{"check_runs": [
                {"id": 1, "name": "gate", "head_sha": sha,
                 "status": "completed", "conclusion": "failure"},
                {"id": 2, "name": "gate", "head_sha": sha,
                 "status": "in_progress", "conclusion": None},
                {"id": 3, "name": "gate", "head_sha": "a" * 40,
                 "status": "completed", "conclusion": "success"},
                {"id": 4, "name": "lint", "head_sha": sha,
                 "status": "completed", "conclusion": "failure"},
                {"id": 5, "name": "unit", "head_sha": sha,
                 "status": "completed", "conclusion": "success"},
            ]}],
        ]
        results = self.remote.check_results(sha)
        self.assertIn(CheckResult("unit", sha, True), results)
        self.assertEqual(incomplete_ci(("gate", "external", "lint", "unit", "browser"), sha, results),
                         (("gate", "external", "browser"), ("lint",)))
