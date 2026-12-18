"""GitHub publication adapter. Only Rosie's supervisor uses this adapter."""

import json
import os
import re
import subprocess
from pathlib import Path
from urllib.parse import quote, urlencode

from .publication import Candidate, PublicationBlocked, PullRequest

SHA = re.compile(r"[0-9a-f]{40}")


class GitHubRemote:
    def __init__(self, repo: str, checkout: Path, timeout: float = 60):
        if not re.fullmatch(r"[-\w.]+/[-\w.]+", repo):
            raise ValueError("Expected GitHub repository in owner/name form")
        self.repo = repo
        self.checkout = checkout
        self.timeout = timeout

    def _run(self, *args: str) -> str:
        result = subprocess.run(
            args, cwd=self.checkout, check=True, capture_output=True,
            text=True, timeout=self.timeout, stdin=subprocess.DEVNULL,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GH_PROMPT_DISABLED": "1"},
        )
        return result.stdout

    def _api(self, endpoint: str, *args: str):
        return json.loads(self._run(
            "gh", "api", "--hostname", "github.com",
            f"repos/{self.repo}/{endpoint}", *args
        ))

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
            "pulls", "--method", "POST",
            "-f", f"title={candidate.title}", "-f", f"head={candidate.branch}",
            "-f", f"base={candidate.base}", "-F", "draft=true",
            "-f", f"body={candidate.spec}\n\nCloses #{candidate.issue}",
        )
