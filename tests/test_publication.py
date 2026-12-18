import sqlite3
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from rosie.publication import (
    Candidate,
    PublicationBlocked,
    PublicationJournal,
    PullRequest,
    publish,
)


class FakeGitHub:
    def __init__(self):
        self.branch_head = None
        self.pr = None
        self.pushes = 0
        self.creates = 0
        self.interrupt_after = None

    def head(self, branch):
        return self.branch_head

    def push(self, candidate):
        self.pushes += 1
        self.branch_head = candidate.sha
        if self.pr:
            self.pr = replace(self.pr, head_sha=candidate.sha)
        if self.interrupt_after == "push":
            raise ConnectionError("Lost push response")

    def pull_request(self, branch):
        return self.pr

    def create_draft(self, candidate):
        self.creates += 1
        self.pr = PullRequest(23, candidate.base, self.branch_head, "open", True)
        if self.interrupt_after == "pr":
            raise ConnectionError("Lost PR response")


class PublicationTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.db_path = Path(tmp) / "rosie.sqlite3"
        self.candidate = Candidate("owner/repo", 7, "main", "a" * 40, "Title", "Spec")
        self.remote = FakeGitHub()

    def publish(self, candidate=None):
        db = sqlite3.connect(self.db_path)
        try:
            return publish(candidate or self.candidate, self.remote, PublicationJournal(db))
        finally:
            db.close()

    def test_reconciles_after_each_lost_response(self):
        self.remote.interrupt_after = "push"
        with self.assertRaisesRegex(ConnectionError, "Lost push"):
            self.publish()
        self.assertEqual((self.remote.pushes, self.remote.creates), (1, 0))

        self.remote.interrupt_after = "pr"
        with self.assertRaisesRegex(ConnectionError, "Lost PR"):
            self.publish()
        self.assertEqual((self.remote.pushes, self.remote.creates), (1, 1))

        self.remote.interrupt_after = None
        self.assertEqual(self.publish().number, 23)
        self.assertEqual(self.publish().number, 23)
        self.assertEqual((self.remote.pushes, self.remote.creates), (1, 1))
        db = sqlite3.connect(self.db_path)
        try:
            events = db.execute(
                "SELECT operation, kind FROM publication_events ORDER BY id"
            ).fetchall()
        finally:
            db.close()
        self.assertEqual(events, [
            ("push", "intent"), ("push", "confirmed"),
            ("pr", "intent"), ("pr", "confirmed"),
        ])

    def test_reuses_pr_for_next_candidate(self):
        pr = self.publish()
        next_candidate = replace(self.candidate, sha="b" * 40,
                                 previous_sha=self.candidate.sha)
        self.assertEqual(self.publish(next_candidate).number, pr.number)
        self.assertEqual(self.remote.branch_head, next_candidate.sha)
        self.assertEqual(self.remote.creates, 1)

    def test_preserves_unexpected_remote_commits(self):
        self.publish()
        self.remote.branch_head = "b" * 40
        with self.assertRaisesRegex(PublicationBlocked, "branch moved"):
            self.publish()
        self.assertEqual(self.remote.branch_head, "b" * 40)
        self.assertEqual(self.remote.pushes, 1)

    def test_closed_pr_blocks_republication(self):
        self.publish()
        self.remote.pr = replace(self.remote.pr, state="closed")
        with self.assertRaisesRegex(PublicationBlocked, "closed"):
            self.publish()
        self.assertEqual(self.remote.creates, 1)

    def test_does_not_publish_new_candidate_to_ready_pr(self):
        self.publish()
        self.remote.pr = replace(self.remote.pr, draft=False)
        next_candidate = replace(self.candidate, sha="b" * 40,
                                 previous_sha=self.candidate.sha)
        with self.assertRaisesRegex(PublicationBlocked, "back to draft"):
            self.publish(next_candidate)
        self.assertEqual(self.remote.pushes, 1)
