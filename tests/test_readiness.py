import unittest

from rosie.readiness import CheckResult, ReviewResult, readiness_blockers


class ReadinessTests(unittest.TestCase):
    def blockers(self, **changes):
        args = {
            "head": "current",
            "candidate_sha": "current",
            "required_local": ("test",),
            "required_ci": ("build",),
            "local_results": (CheckResult("test", "current", True),),
            "ci_results": (CheckResult("build", "current", True),),
            "review": ReviewResult("current", True),
        }
        return readiness_blockers(**(args | changes))

    def test_ready_requires_evidence_on_current_head(self):
        self.assertEqual(self.blockers(), ())
        self.assertTrue(self.blockers(head="human-push"))
        self.assertTrue(self.blockers(review=ReviewResult("old-head", True)))
        self.assertTrue(self.blockers(
            ci_results=(CheckResult("build", "old-head", True),)
        ))

    def test_invalid_or_blocking_review_cannot_be_ready(self):
        self.assertTrue(self.blockers(review=ReviewResult("current", False)))
        self.assertTrue(self.blockers(review=ReviewResult("current", True, ("P1-1",))))

    def test_latest_failure_overrides_prior_pass(self):
        self.assertTrue(self.blockers(ci_results=(
            CheckResult("build", "current", True),
            CheckResult("build", "current", False),
        )))
