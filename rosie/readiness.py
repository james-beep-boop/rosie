"""Evaluate whether recorded evidence supports readiness for a PR head."""

from dataclasses import dataclass


@dataclass(frozen=True)
class CheckResult:
    name: str
    sha: str
    passed: bool
    pending: bool = False


@dataclass(frozen=True)
class ReviewResult:
    sha: str
    valid: bool
    blocking_findings: tuple[str, ...] = ()


def incomplete_ci(required, sha, results):
    """Separate required CI that can still pass from completed failures."""
    latest = {result.name: result for result in results if result.sha == sha}
    pending, failed = [], []
    for name in required:
        result = latest.get(name)
        if result is None or result.pending:
            pending.append(name)
        elif not result.passed:
            failed.append(name)
    return tuple(pending), tuple(failed)


def readiness_blockers(
    head: str,
    *,
    candidate_sha: str,
    required_local: tuple[str, ...],
    required_ci: tuple[str, ...],
    local_results: tuple[CheckResult, ...],
    ci_results: tuple[CheckResult, ...],
    review: ReviewResult | None,
) -> tuple[str, ...]:
    """Results for each source arrive oldest first, so the latest check wins."""
    if head != candidate_sha:
        return ("PR head differs from the candidate",)

    blockers = []
    for source, required, results in (
        ("local", required_local, local_results), ("CI", required_ci, ci_results)
    ):
        latest = {result.name: result.passed for result in results if result.sha == head}
        blockers.extend(f"Required {source} check needs a pass: {name}"
                        for name in required if not latest.get(name))
    if review is None or review.sha != head or not review.valid:
        blockers.append("A valid review of the PR head is required")
    else:
        blockers.extend(f"Unresolved review finding: {finding}"
                        for finding in review.blocking_findings)
    return tuple(blockers)
