"""Collect commit-specific GitHub Actions evidence for one CI repair."""

import io
import json
import re
import stat
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

from .publication import PublicationBlocked


_ANSI = re.compile(
    r"(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]|"
    r"(?:\x1b\]|\x9d)[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c)"
)
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_TIMESTAMP = re.compile(r"^\d{4}-\d\d-\d\dT\S+Z ")
_VITEST = re.compile(r"^\s*FAIL\s+(?P<path>[\w./-]+)\s+>\s+(?P<test>.+)$")
_PLAYWRIGHT = re.compile(
    r"^\s*(?:(?P<detail>\d+\))\s+|(?P<progress>\[\d+/\d+\])\s+)?\[(?P<browser>[^]]+)\]\s+›\s+"
    r"(?P<path>[\w./-]+):\d+:\d+\s+›\s+(?P<test>.+)$"
)
_PLAYWRIGHT_SUMMARY = re.compile(r"^\s*\d+\s+(failed|flaky|passed|skipped|interrupted|did not run)\b")
_PLAYWRIGHT_FILL = re.compile(r"\s+─+$")
_RETRY = re.compile(r"\s+\(retry #\d+\)$")
_TEST_STEP = re.compile(r"^test:(?:unit|int|http|e2e)\b", re.IGNORECASE)
_ASSERTION = re.compile(
    r"^\s*(?:[\w.]*Error:|Locator:|Expected(?:\s+(?:pattern|string|value))?:|"
    r"Received(?:\s+(?:string|value))?:|[+-](?:\s|$)|❯\s)"
)
_MAX_FAILURES = 6
_ARTIFACT_BYTES = 100 * 1024 * 1024


class ActionsPending(PublicationBlocked):
    """Job results arrived before Actions finalized the workflow attempt."""


def strip_terminal_controls(output):
    return _CONTROL.sub("", _ANSI.sub("", output))


def parse_test_failures(log, *, include_flaky=False):
    """Extract terminal failures, with optional retry evidence for the base comparison."""
    results = {}
    terminal = set()
    summary = None
    current = None
    for index, raw in enumerate(log.splitlines()):
        line = _TIMESTAMP.sub("", strip_terminal_controls(raw)).rstrip()
        section = _PLAYWRIGHT_SUMMARY.match(line)
        if section:
            summary = section[1]
            current = None
            continue
        match = _VITEST.match(line) or _PLAYWRIGHT.match(line)
        if match:
            fields = match.groupdict()
            title = _PLAYWRIGHT_FILL.sub("", fields["test"])
            retry = _RETRY.search(title) is not None
            identity = (fields["path"], _RETRY.sub("", title), fields.get("browser") or "")
            current = None
            if fields.get("progress"):
                if retry:
                    results.setdefault(identity, [])
            elif fields.get("browser") and not fields.get("detail"):
                if summary == "failed":
                    terminal.add(identity)
                if summary in ("failed", "flaky"):
                    results.setdefault(identity, [])
            else:
                current = (results.setdefault(identity, []), index)
            continue
        if line.strip():
            summary = None
        if (current is not None and index - current[1] <= 30 and len(current[0]) < 12
                and _ASSERTION.match(line)):
            detail = line.strip()[:300]
            if detail not in current[0]:
                current[0].append(detail)
    return {identity: lines for identity, lines in results.items()
            if include_flaky or not identity[2] or identity in terminal}


def _jobs(remote, run):
    if run is None or run["status"] != "completed":
        return {}
    return {job["name"]: job for job in remote.workflow_jobs(run)}


def _job_evidence(run, job):
    return {"run_url": run["html_url"], "attempt": run["run_attempt"], "job": job["name"],
            "job_url": job["html_url"], "conclusion": job["conclusion"]}


def _passed_steps(job, required):
    steps = {step["name"] for step in job["steps"] if step["conclusion"] == "success"}
    return bool(required) and steps.issuperset(required)


def failed_attempt(remote, candidate, checks):
    """Find the completed Actions attempt containing all failed required checks."""
    matches = []
    runs = remote.workflow_runs(candidate.sha, candidate.branch, "pull_request").values()
    for run in runs:
        jobs = _jobs(remote, run)
        if all(name in jobs and jobs[name]["conclusion"] == "failure" for name in checks):
            matches.append((run, jobs))
    if len(matches) != 1:
        if not matches and any(run["status"] != "completed" for run in runs):
            raise ActionsPending("Waiting for GitHub Actions to finalize the failed attempt")
        raise PublicationBlocked("Could not identify one completed Actions attempt for the failed draft checks")
    return matches[0]


def diagnose_failure(remote, candidate, base_sha, checks):
    """Return original and baseline evidence, or explain why a repair would be speculation."""
    run, jobs = failed_attempt(remote, candidate, checks)
    if run.get("conclusion") in ("cancelled", "timed_out") or any(
        job["conclusion"] in ("cancelled", "timed_out") for job in jobs.values()
    ):
        raise PublicationBlocked(f"CI was cancelled or timed out: {run['html_url']}")
    # A required aggregate gate has no test output of its own.
    failed = [j for j in jobs.values() if j["conclusion"] == "failure" and j["name"] != "gate"]
    if not failed:
        failed = [jobs[name] for name in checks]
    baseline = remote.workflow_runs(base_sha, candidate.base, "push").get(run["workflow_id"])
    base_jobs = _jobs(remote, baseline)
    findings, comparisons = [], []
    for job in failed:
        failed_steps = [step["name"] for step in job["steps"] if step["conclusion"] == "failure"]
        if len(failed_steps) != 1 or not _TEST_STEP.match(failed_steps[0]):
            raise PublicationBlocked(f"Could not isolate a supported test step in {job['html_url']}")
        failures = parse_test_failures(remote.job_log(job["id"]))
        if not failures or any(not lines for lines in failures):
            raise PublicationBlocked(f"{job['name']} has no complete supported test failure in {job['html_url']}")
        if len(findings) + len(failures) > _MAX_FAILURES:
            raise PublicationBlocked(f"Too many CI test failures for one repair: {run['html_url']}")
        base_job = base_jobs.get(job["name"])
        if not base_job or base_job["conclusion"] not in ("success", "failure"):
            raise PublicationBlocked(f"No completed matching base job {job['name']} at {base_sha[:12]}")
        base_failures = parse_test_failures(remote.job_log(base_job["id"]), include_flaky=True)
        shared = failures.keys() & base_failures.keys()
        if shared:
            identity = min(shared)
            path, title, _ = identity
            verdict = ("Same failure" if failures[identity] == base_failures[identity]
                       else "Same test also failed")
            raise PublicationBlocked(f"{verdict} on base {base_sha[:12]}: {path} › {title}. "
                                     f"See {base_job['html_url']}")
        if base_job["conclusion"] != "success":
            raise PublicationBlocked(f"Matching CI job {job['name']} failed on base {base_sha[:12]}. "
                                     f"See {base_job['html_url']}")
        if not _passed_steps(base_job, failed_steps):
            raise PublicationBlocked(f"Matching test steps did not pass in {base_job['html_url']}")
        comparisons.append({"draft": _job_evidence(run, job),
                            "base": _job_evidence(baseline, base_job), "steps": failed_steps})
        for (path, title, browser), lines in failures.items():
            platform = f" [{browser}]" if browser else ""
            findings.append({"severity": "P1", "path": path,
                             "scenario": f"{job['name']}{platform}: {title}",
                             "expected": "The named test passes in the original CI job.",
                             "observed": "\n".join(lines)[:1800], "evidence_kind": "observed"})
    return {"failed_sha": candidate.sha, "base_sha": base_sha, "workflow_id": run["workflow_id"],
            "run_id": run["id"], "attempt": run["run_attempt"],
            "logs": [{"id": job["id"], "name": job["name"], "revision": "draft"}
                     for job in jobs.values()] + [
                         {"id": base_jobs[job["name"]]["id"], "name": job["name"], "revision": "base"}
                         for job in failed
                     ],
            "jobs": comparisons, "findings": findings}


def save_ci_evidence(remote, folder: Path, diagnostic: dict) -> Path:
    """Save full logs and available run artifacts outside the coder's writable tree."""
    run_id, attempt = diagnostic["run_id"], diagnostic["attempt"]
    destination = folder / f"ci-{run_id}-{attempt}"
    if destination.is_dir():
        return destination
    with tempfile.TemporaryDirectory(prefix="ci-", dir=folder) as directory:
        staged = Path(directory) / "evidence"
        staged.mkdir()
        logs = []
        for log in diagnostic["logs"]:
            path = f"{log['revision']}-{log['id']}.log"
            (staged / path).write_text(strip_terminal_controls(remote.job_log(log["id"])),
                                       encoding="utf-8")
            logs.append(dict(log, file=path))
        artifacts = []
        remaining = _ARTIFACT_BYTES
        for artifact in remote.workflow_artifacts(run_id):
            entry = {key: artifact[key] for key in ("id", "name", "expired", "created_at")}
            if not artifact["expired"] and artifact["size_in_bytes"] <= remaining:
                subdir = f"artifact-{int(artifact['id'])}"
                try:
                    with zipfile.ZipFile(io.BytesIO(remote.artifact_archive(artifact["id"]))) as archive:
                        members = archive.infolist()
                        size = sum(member.file_size for member in members)
                        if size <= remaining:
                            for member in members:
                                path = PurePosixPath(member.filename)
                                if (path.is_absolute() or ".." in path.parts or "\\" in member.filename
                                        or stat.S_ISLNK(member.external_attr >> 16)):
                                    raise PublicationBlocked("Unsafe path in a CI artifact")
                            archive.extractall(staged / subdir)
                            remaining -= size
                            entry["directory"] = subdir
                except zipfile.BadZipFile:
                    raise PublicationBlocked("GitHub returned an unreadable CI artifact") from None
            if "directory" not in entry:
                entry["unavailable"] = "expired" if artifact["expired"] else "size limit"
            artifacts.append(entry)
        (staged / "INDEX.json").write_text(json.dumps({
            "run": run_id, "attempt": attempt, "draft": diagnostic["failed_sha"],
            "base": diagnostic["base_sha"], "logs": logs, "run_artifacts": artifacts,
        }, indent=2) + "\n", encoding="utf-8")
        staged.rename(destination)
    return destination


def verify_jobs(remote, candidate, diagnostic):
    """Read corresponding successful jobs on the repaired head, never an earlier head."""
    run = remote.workflow_runs(candidate.sha, candidate.branch, "pull_request").get(
        diagnostic["workflow_id"])
    jobs = _jobs(remote, run)
    verified = []
    for comparison in diagnostic["jobs"]:
        name = comparison["draft"]["job"]
        job = jobs.get(name)
        if (not job or job["conclusion"] != "success"
                or not _passed_steps(job, comparison["steps"])):
            raise PublicationBlocked(f"No passing CI verification for {name} on {candidate.sha[:12]}")
        verified.append(dict(_job_evidence(run, job), passed_steps=comparison["steps"]))
    return {"sha": candidate.sha, "jobs": verified}
