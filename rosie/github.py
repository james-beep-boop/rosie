"""GitHub publication adapter. Only Rosie's supervisor uses this adapter."""

import json
import os
import re
import subprocess
from pathlib import Path
from time import sleep
from urllib.parse import quote, urlencode

from .publication import Candidate, PublicationBlocked, PullRequest

SHA = re.compile(r"[0-9a-f]{40}")
_TRANSIENT_READ = re.compile(
    r"\bHTTP 5\d\d\b|connection reset|connection refused|TLS handshake timeout|"
    r"temporary failure in name resolution|i/o timeout|unexpected EOF|context deadline exceeded",
    re.IGNORECASE,
)


class ApprovalRequired(PublicationBlocked):
    """The issue no longer qualifies for Rosie to work on it."""


class GitHubUnavailable(PublicationBlocked):
    """A transient read error persisted through the immediate retries."""


class GitHubRemote:
    def __init__(self, repo: str, checkout: Path, timeout: float = 60):
        if not re.fullmatch(r"[-\w.]+/[-\w.]+", repo):
            raise ValueError("Expected GitHub repository in owner/name form")
        self.repo = repo
        self.checkout = checkout
        self.timeout = timeout

    def _run(self, *args: str, text=True):
        result = subprocess.run(
            args, cwd=self.checkout, check=True, capture_output=True,
            text=text, timeout=self.timeout, stdin=subprocess.DEVNULL,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GH_PROMPT_DISABLED": "1"},
        )
        return result.stdout

    def _api(self, endpoint: str, *args: str, method="GET"):
        if method == "GET":
            return json.loads(self._read_api(endpoint, *args))
        return json.loads(self._run("gh", "api", "--hostname", "github.com",
                                    f"repos/{self.repo}/{endpoint}", "--method", method, *args))

    def _read_api(self, endpoint, *args):
        command = ("gh", "api", "--hostname", "github.com",
                   f"repos/{self.repo}/{endpoint}", "--method", "GET", *args)
        # Reads are safe to repeat. Pushes and PR mutations use the publication journal instead.
        for delay in (2, 5, None):
            try:
                return self._run(*command)
            except subprocess.TimeoutExpired:
                detail = "request timed out"
                transient = True
            except subprocess.CalledProcessError as exc:
                stderr = exc.stderr or ""
                transient = bool(_TRANSIENT_READ.search(stderr))
                # Redirect errors can contain signed Actions log URLs.
                detail = re.sub(r"https?://\S+", "[URL]", stderr).strip()
                detail = " ".join(detail.split())[:300] or f"gh exited with status {exc.returncode}"
            if not transient or delay is None:
                path = endpoint.split("?", 1)[0]
                error = GitHubUnavailable if transient else PublicationBlocked
                raise error(f"GitHub read failed for {path}: {detail}")
            sleep(delay)

    def head(self, branch: str) -> str | None:
        ref = f"refs/heads/{branch}"
        matches = self._api(f"git/matching-refs/heads/{quote(branch, safe='/')}")
        return next((item["object"]["sha"] for item in matches if item["ref"] == ref), None)

    def push(self, candidate: Candidate) -> None:
        if candidate.repo != self.repo or not SHA.fullmatch(candidate.sha):
            raise ValueError("Candidate must belong to this repo and name a full commit SHA")
        previous = candidate.previous_sha
        if previous is not None:
            if not SHA.fullmatch(previous):
                raise ValueError("Expected previous head to be a full commit SHA")
            self._run("git", "merge-base", "--is-ancestor", previous, candidate.sha)
        ref = f"refs/heads/{candidate.branch}"
        self._run(
            "git", "-c", "push.followTags=false", "push",
            f"--force-with-lease={ref}:{previous or ''}",
            f"https://github.com/{self.repo}.git", f"{candidate.sha}:{ref}",
        )

    def pull_request(self, branch: str) -> PullRequest | None:
        query = urlencode({"state": "all", "head": f"{self.repo.split('/')[0]}:{branch}"})
        matches = self._api(f"pulls?{query}")
        same_repo = [
            item for item in matches
            if item["head"]["ref"] == branch and item["head"]["repo"]
            and item["head"]["repo"]["full_name"].lower() == self.repo.lower()
        ]
        if len(same_repo) > 1:
            raise PublicationBlocked("More than one PR exists for the task branch")
        if not same_repo:
            return None
        item = same_repo[0]
        return PullRequest(
            item["number"], item["base"]["ref"], item["head"]["sha"],
            item["state"], item["draft"],
        )

    def create_draft(self, candidate: Candidate) -> None:
        if candidate.repo != self.repo:
            raise ValueError("Candidate belongs to a different repository")
        self._api(
            "pulls",
            "-f", f"title={candidate.title}", "-f", f"head={candidate.branch}",
            "-f", f"base={candidate.base}", "-F", "draft=true",
            "-f", f"body={candidate.spec}\n\nCloses #{candidate.issue}", method="POST",
        )

    def queued_issues(self) -> list[int]:
        """List potentially eligible issues, oldest first. Admission rechecks approval."""
        query = urlencode({"state": "open", "labels": "rosie,approved", "sort": "created",
                           "direction": "asc", "per_page": 100})
        pages = self._api(f"issues?{query}", "--paginate", "--slurp")
        return list(dict.fromkeys(issue["number"] for page in pages for issue in page
                                  if "pull_request" not in issue))

    def issue(self, number: int, approver: str) -> dict:
        """Read an open issue approved by the configured owner."""
        issue = self._api(f"issues/{number}")
        names = {label["name"] for label in issue["labels"]}
        if issue["state"] != "open" or "pull_request" in issue or not {"rosie", "approved"} <= names:
            raise ApprovalRequired("Issue must be open and have both rosie and approved labels")
        pages = self._api(f"issues/{number}/events?per_page=100", "--paginate", "--slurp")
        events = [event for page in pages for event in page
                  if event.get("label", {}).get("name") == "approved"
                  and event["event"] in ("labeled", "unlabeled")]
        last = max(events, key=lambda event: event["id"], default={})
        if (last.get("event") != "labeled"
                or (last.get("actor") or {}).get("login", "").casefold() != approver.casefold()
                or last.get("performed_via_github_app")):
            raise ApprovalRequired("The current approved label must come from the configured owner")
        issue["_approval"] = {"id": last["id"], "at": last.get("created_at")}
        return issue

    def rerun_failed_jobs(self, run_id: int) -> None:
        """Ask Actions to rerun failed jobs and their dependents once."""
        try:
            self._run("gh", "api", "--hostname", "github.com",
                      f"repos/{self.repo}/actions/runs/{int(run_id)}/rerun-failed-jobs",
                      "--method", "POST")
        except subprocess.TimeoutExpired as exc:
            raise GitHubUnavailable("GitHub did not acknowledge the CI rerun yet") from exc
        except subprocess.CalledProcessError as exc:
            if _TRANSIENT_READ.search(exc.stderr or ""):
                raise GitHubUnavailable("GitHub did not acknowledge the CI rerun yet") from exc
            detail = re.sub(r"https?://\S+", "[URL]", exc.stderr or "").strip()[:300]
            raise PublicationBlocked(f"Could not request a CI rerun: {detail}") from exc

    def incomplete_dependencies(self, number: int) -> list[int]:
        """Find GitHub dependencies that have not been closed as completed."""
        pages = self._api(
            f"issues/{number}/dependencies/blocked_by?per_page=100", "--paginate", "--slurp",
        )
        return [issue["number"] for page in pages for issue in page
                if issue["state"] != "closed" or issue.get("state_reason") != "completed"]

    def issue_comments(self, number):
        """Read comments including their GitHub App attribution."""
        pages = self._api(f"issues/{number}/comments?per_page=100", "--paginate", "--slurp")
        return [comment for page in pages for comment in page]

    def check_results(self, sha: str):
        """Read status contexts and check runs for precisely this commit."""
        from .readiness import CheckResult

        pages = self._api(f"commits/{sha}/statuses?per_page=100", "--paginate", "--slurp")
        statuses = [status for page in pages for status in page]
        runs = self._api(
            f"commits/{sha}/check-runs?per_page=100&filter=latest", "--paginate", "--slurp",
        )
        checks = [run for page in runs for run in page["check_runs"]]
        results = {}
        for status in sorted(statuses, key=lambda status: status["id"]):
            name, state = status["context"], status["state"]
            results[name] = CheckResult(name, sha, state == "success",
                                        pending=state in ("expected", "pending"))
        for run in sorted(checks, key=lambda run: run["id"]):
            if run["head_sha"] == sha:
                name = run["name"]
                completed = run["status"] == "completed"
                results[name] = CheckResult(name, sha, completed and run["conclusion"] == "success",
                                            pending=not completed)
        return tuple(results.values())

    def workflow_runs(self, sha, branch, event):
        """Find the latest Actions run per workflow for exactly this commit and ref."""
        query = urlencode({"head_sha": sha, "branch": branch, "event": event, "per_page": 100})
        pages = self._api(f"actions/runs?{query}", "--paginate", "--slurp")
        runs = [run for page in pages for run in page["workflow_runs"]
                if run["head_sha"] == sha and run["head_branch"] == branch and run["event"] == event]
        return {run["workflow_id"]: run for run in sorted(runs, key=lambda run: run["id"])}

    def workflow_jobs(self, run):
        pages = self._api(f"actions/runs/{run['id']}/attempts/{run['run_attempt']}/jobs?per_page=100",
                          "--paginate", "--slurp")
        return [job for page in pages for job in page["jobs"] if job["status"] == "completed"]

    def job_log(self, job_id):
        endpoint = f"actions/jobs/{job_id}/logs"
        # stdout is captured and the CI parser strips terminal controls before using it.
        try:
            return self._read_api(endpoint, "--allow-escape-sequences")
        except PublicationBlocked as exc:
            # Older gh releases already return colored logs and do not recognize this flag.
            if "unknown flag: --allow-escape-sequences" not in str(exc):
                raise
            return self._read_api(endpoint)

    def workflow_artifacts(self, run_id):
        """List all artifacts attached to one Actions run."""
        pages = self._api(f"actions/runs/{int(run_id)}/artifacts?per_page=100",
                          "--paginate", "--slurp")
        return [artifact for page in pages for artifact in page["artifacts"]]

    def artifact_archive(self, artifact_id):
        """Read the ZIP for an artifact ID returned by GitHub."""
        return self._run("gh", "api", "--hostname", "github.com",
                         f"repos/{self.repo}/actions/artifacts/{int(artifact_id)}/zip", text=False)

    def mark_ready(self, candidate: Candidate, number: int) -> None:
        """Verify the head immediately around the GitHub readiness transition."""
        pr = self.pull_request(candidate.branch)
        if not pr or pr.number != number or pr.state != "open" or pr.head_sha != candidate.sha:
            raise PublicationBlocked("PR changed before readiness could be recorded")
        if not pr.draft:
            return
        self._run(
            "gh", "pr", "ready", str(number), "--repo", self.repo,
        )
        current = self.pull_request(candidate.branch)
        if not current or current.number != number or current.state != "open":
            raise PublicationBlocked("PR changed while marking it ready")
        if current.head_sha != candidate.sha:
            if not current.draft:
                self._run("gh", "pr", "ready", str(number), "--undo", "--repo", self.repo)
            raise PublicationBlocked("PR head changed while marking it ready")
        if current.draft:
            raise PublicationBlocked("GitHub still shows the PR as a draft")
