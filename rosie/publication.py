"""Publish a candidate and reconcile GitHub writes after an interrupted run."""

import json
import sqlite3
from dataclasses import dataclass
from time import sleep
from typing import Protocol


class PublicationBlocked(RuntimeError):
    """The remote state needs an operator's attention."""


@dataclass(frozen=True)
class Candidate:
    repo: str
    issue: int
    base: str
    sha: str
    title: str
    spec: str
    previous_sha: str | None = None

    @property
    def branch(self) -> str:
        return f"rosie/{self.issue}"


@dataclass(frozen=True)
class PullRequest:
    number: int
    base: str
    head_sha: str
    state: str
    draft: bool


class Remote(Protocol):
    def head(self, branch: str) -> str | None: ...
    def push(self, candidate: Candidate) -> None: ...
    def pull_request(self, branch: str) -> PullRequest | None: ...
    def create_draft(self, candidate: Candidate) -> None: ...


class PublicationJournal:
    def __init__(self, db: sqlite3.Connection):
        self.db = db
        with db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS publication_events (
                    id INTEGER PRIMARY KEY,
                    repo TEXT NOT NULL,
                    issue INTEGER NOT NULL,
                    operation TEXT NOT NULL,
                    target TEXT NOT NULL,
                    kind TEXT NOT NULL CHECK (kind IN ('intent', 'confirmed')),
                    detail TEXT NOT NULL,
                    at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
            """)

    def last(self, task: Candidate, operation: str, target: str) -> str | None:
        row = self.db.execute(
            """SELECT kind FROM publication_events
               WHERE repo = ? AND issue = ? AND operation = ? AND target = ?
               ORDER BY id DESC LIMIT 1""",
            (task.repo, task.issue, operation, target),
        ).fetchone()
        return row[0] if row else None

    def record(
        self, task: Candidate, operation: str, target: str, kind: str, **detail
    ) -> None:
        with self.db:
            self.db.execute(
                """INSERT INTO publication_events
                   (repo, issue, operation, target, kind, detail)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (task.repo, task.issue, operation, target, kind, json.dumps(detail)),
            )


def _confirm_pr_head(
    candidate: Candidate, remote: Remote, existing: PullRequest | None
) -> PullRequest:
    """Allow the PR view to catch up after GitHub has accepted the branch update."""
    for delay in (0, 0.25, 0.5, 1, 2, 4):
        if delay:
            sleep(delay)
        pr = remote.pull_request(candidate.branch)
        if remote.head(candidate.branch) != candidate.sha:
            raise PublicationBlocked("Task branch moved while confirming the PR head")
        if pr is None:
            if existing is not None:
                raise PublicationBlocked("Previously observed PR is missing")
            continue
        if pr.state != "open" or pr.base != candidate.base or (
            existing is not None and pr.number != existing.number
        ):
            raise PublicationBlocked("GitHub does not show the expected open PR")
        if pr.head_sha == candidate.sha:
            return pr
        if pr.head_sha != candidate.previous_sha:
            raise PublicationBlocked("PR head changed while publishing the candidate")
    raise PublicationBlocked("GitHub has the candidate branch but has not updated the PR head yet; rerun to confirm")


def publish(
    candidate: Candidate, remote: Remote, journal: PublicationJournal
) -> PullRequest:
    """Read back each side effect before moving on to the next one."""
    pr_event = journal.last(candidate, "pr", candidate.branch)
    pr = remote.pull_request(candidate.branch)
    if pr and (pr.state != "open" or pr.base != candidate.base):
        raise PublicationBlocked("Existing PR is closed or targets a different base")
    if pr is None and pr_event == "confirmed":
        raise PublicationBlocked("Previously confirmed PR is missing")

    push_event = journal.last(candidate, "push", candidate.sha)
    head = remote.head(candidate.branch)
    if head != candidate.sha:
        if pr is not None and not pr.draft:
            raise PublicationBlocked("Move the PR back to draft before publishing another candidate")
        if head != candidate.previous_sha or push_event == "confirmed":
            raise PublicationBlocked("Task branch moved since the candidate was prepared")
        if push_event is None:
            journal.record(
                candidate, "push", candidate.sha, "intent", previous=head
            )
        remote.push(candidate)
        if remote.head(candidate.branch) != candidate.sha:
            raise PublicationBlocked("GitHub does not show the pushed candidate")
    elif push_event is None:
        journal.record(candidate, "push", candidate.sha, "intent", adopted=True)
    if push_event != "confirmed":
        journal.record(candidate, "push", candidate.sha, "confirmed")

    if pr_event is None:
        journal.record(candidate, "pr", candidate.branch, "intent", adopted=pr is not None)
    if pr is None:
        remote.create_draft(candidate)
    pr = _confirm_pr_head(candidate, remote, pr)
    if pr_event != "confirmed":
        journal.record(candidate, "pr", candidate.branch, "confirmed", number=pr.number)
    return pr
