"""Keep reviewer findings, coder replies and verification tied to stable IDs."""

import json

from .publication import PublicationBlocked


def number_findings(findings, start=1):
    """Assign IDs once, at intake from the reviewer."""
    return [dict(finding, id=f"R{number}") for number, finding in enumerate(findings, start)]


def coder_replies(message, pending):
    """Require a substantive, unique reply for every finding being repaired."""
    try:
        parsed = json.loads(message)
    except (TypeError, ValueError) as exc:
        raise PublicationBlocked("Codex repair must end with a JSON reply for each finding") from exc
    if not isinstance(parsed, dict) or set(parsed) != {"replies"} or not isinstance(parsed["replies"], list):
        raise PublicationBlocked("Codex repair must end with a JSON replies array")
    replies = parsed["replies"]
    allowed = {finding["id"] for finding in pending}
    seen = set()
    for reply in replies:
        if (not isinstance(reply, dict) or set(reply) != {"id", "status", "evidence"}
                or any(not isinstance(value, str) for value in reply.values())
                or reply["id"] not in allowed or reply["id"] in seen
                or reply["status"] not in ("fixed", "disputed", "blocked")
                or not reply["evidence"].strip()):
            raise PublicationBlocked("Codex returned an invalid or duplicate repair reply")
        seen.add(reply["id"])
    if seen != allowed:
        raise PublicationBlocked("Codex omitted a reply for " + ", ".join(sorted(allowed - seen)))
    return replies


def reconcile_review(review, pending, next_number):
    """Keep previous findings open until Claude explicitly verifies them."""
    known = {finding["id"] for finding in pending}
    resolutions = {}
    for resolution in review["resolutions"]:
        finding_id = resolution["id"]
        if finding_id not in known or finding_id in resolutions:
            raise PublicationBlocked(f"Claude gave an unknown or duplicate finding ID: {finding_id}")
        resolutions[finding_id] = resolution

    def scenario(finding):
        return tuple(finding.get(key) for key in ("path", "scenario", "expected", "observed"))

    previous = {scenario(finding): finding["id"] for finding in pending}
    repeated = set()
    new = []
    for finding in review["findings"]:
        if scenario(finding) in previous:
            repeated.add(previous[scenario(finding)])
        else:
            new.append(finding)

    open_findings = []
    for finding in pending:
        resolution = resolutions.get(finding["id"])
        if finding["id"] in repeated:
            open_findings.append(dict(finding, verification="Claude reported the same failure again"))
        elif resolution is None:
            open_findings.append(dict(finding, verification="Claude omitted verification"))
        elif resolution["status"] != "resolved":
            open_findings.append(dict(finding, verification=resolution["evidence"]))

    new_findings = number_findings(new, next_number)
    return dict(review, new_findings=new_findings, findings=open_findings + new_findings)
