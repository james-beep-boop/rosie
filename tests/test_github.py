import json
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from rosie.github import ApprovalRequired, GitHubRemote
from rosie.publication import Candidate, PublicationBlocked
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

    @patch.object(GitHubRemote, "_api")
    def test_queue_pages_oldest_first_without_pull_requests(self, api):
        api.return_value = [[{"number": 6}, {"number": 8, "pull_request": {}}],
                            [{"number": 6}, {"number": 9}]]
        self.assertEqual(self.remote.queued_issues(), [6, 9])
        endpoint, *args = api.call_args.args
        self.assertIn("labels=rosie%2Capproved", endpoint)
        self.assertIn("sort=created&direction=asc", endpoint)
        self.assertEqual(args, ["--paginate", "--slurp"])

    @patch.object(GitHubRemote, "_api")
    def test_owner_approval_through_an_app_does_not_admit_issue(self, api):
        issue = {"state": "open", "labels": [{"name": "rosie"}, {"name": "approved"}]}
        owner_label = {"id": 1, "event": "labeled", "label": {"name": "approved"},
                       "actor": {"login": "owner"}}
        app_label = {**owner_label, "id": 2, "performed_via_github_app": {"slug": "claude"}}
        api.side_effect = [issue, [[owner_label, app_label]], issue, [[owner_label]]]
        with self.assertRaises(ApprovalRequired):
            self.remote.issue(7, "owner")
        self.assertEqual(self.remote.issue(7, "owner")["_approval"]["id"], 1)

    @patch.object(GitHubRemote, "_run")
    def test_reruns_only_failed_actions_jobs(self, run):
        self.remote.rerun_failed_jobs(123)
        run.assert_called_once_with("gh", "api", "--hostname", "github.com",
                                    "repos/owner/repo/actions/runs/123/rerun-failed-jobs",
                                    "--method", "POST")

    @patch("rosie.github.subprocess.run")
    def test_branch_lookup_ignores_prefix_matches(self, run):
        run.return_value.stdout = json.dumps([
            {"ref": "refs/heads/rosie/70", "object": {"sha": "a" * 40}},
        ])
        self.assertIsNone(self.remote.head("rosie/7"))

    @patch("rosie.github.sleep")
    @patch.object(GitHubRemote, "_run")
    def test_branch_read_retries_transient_error(self, run, sleep):
        run.side_effect = [subprocess.CalledProcessError(1, "gh", stderr="gh: Bad Gateway (HTTP 502)"),
                           json.dumps([{"ref": "refs/heads/rosie/7", "object": {"sha": self.candidate.sha}}])]
        self.assertEqual(self.remote.head("rosie/7"), self.candidate.sha)
        self.assertEqual(run.call_count, 2)
        sleep.assert_called_once_with(2)

    @patch("rosie.github.sleep")
    @patch.object(GitHubRemote, "_run")
    def test_permission_error_is_reported_without_retry_or_signed_url(self, run, sleep):
        run.side_effect = subprocess.CalledProcessError(
            1, "gh", stderr="gh: Forbidden (HTTP 403) downloading https://example.test/?signature=secret",
        )
        with self.assertRaisesRegex(PublicationBlocked, r"actions/jobs/123/logs: gh: Forbidden \(HTTP 403\).+\[URL\]") as error:
            self.remote.job_log(123)
        self.assertNotIn("signature=secret", str(error.exception))
        run.assert_called_once()
        self.assertIn("--allow-escape-sequences", run.call_args.args)
        sleep.assert_not_called()

    @patch.object(GitHubRemote, "_run")
    def test_job_log_reader_supports_older_gh_without_the_escape_flag(self, run):
        run.side_effect = [subprocess.CalledProcessError(
            1, "gh", stderr="unknown flag: --allow-escape-sequences\n"), "\x1b[31mFAIL\x1b[0m"]
        self.assertEqual(self.remote.job_log(123), "\x1b[31mFAIL\x1b[0m")
        first, second = [call.args for call in run.call_args_list]
        self.assertEqual(first[:-1], second)
        self.assertEqual(first[-1], "--allow-escape-sequences")

    @patch("rosie.github.sleep")
    @patch.object(GitHubRemote, "_run")
    def test_draft_creation_does_not_retry_an_ambiguous_post(self, run, sleep):
        run.side_effect = subprocess.CalledProcessError(1, "gh", stderr="gh: Bad Gateway (HTTP 502)")
        with self.assertRaises(subprocess.CalledProcessError):
            self.remote.create_draft(self.candidate)
        run.assert_called_once()
        self.assertIn("POST", run.call_args.args)
        sleep.assert_not_called()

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

    @patch.object(GitHubRemote, "_api")
    def test_ci_lookup_filters_run_head_branch_and_event_then_pins_attempt(self, api):
        sha = self.candidate.sha
        run = {"id": 12, "workflow_id": 7, "head_sha": sha, "head_branch": "rosie/7",
               "event": "pull_request", "run_attempt": 2}
        api.side_effect = [
            [{"workflow_runs": [run, run | {"id": 9}, run | {"id": 13, "head_sha": "a" * 40},
                                 run | {"id": 14, "head_branch": "other"},
                                 run | {"id": 15, "event": "push"}]}],
            [{"jobs": [{"id": 100, "status": "completed"}]}],
        ]
        self.assertEqual(self.remote.workflow_runs(sha, "rosie/7", "pull_request"), {7: run})
        self.assertEqual(self.remote.workflow_jobs(run), [{"id": 100, "status": "completed"}])
        api.assert_called_with("actions/runs/12/attempts/2/jobs?per_page=100", "--paginate", "--slurp")
