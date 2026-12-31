"""Use the repo's Claude project for one bounded recovery attempt."""

import json
import os
import re
import urllib.error
import urllib.request
from datetime import datetime

from .publication import PublicationBlocked


WAIT_SECONDS = 30 * 60
_FIRE_URL = re.compile(r"https://api\.anthropic\.com/v1/claude_code/routines/[A-Za-z0-9_-]+/fire")


class ClaudeProject:
    def __init__(self, url):
        if not _FIRE_URL.fullmatch(url):
            raise ValueError("Use the HTTPS fire URL from the Claude project's scheduled task")
        self.url = url
        self.token = os.environ.get("ROSIE_CLAUDE_TOKEN")
        if not self.token:
            raise ValueError("Set ROSIE_CLAUDE_TOKEN for Claude recovery")

    @staticmethod
    def _post(url, body, headers=()):
        request = urllib.request.Request(
            url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}, method="POST",
        )
        for name, value in headers:
            request.add_unredirected_header(name, value)
        try:
            with urllib.request.urlopen(request, timeout=15):
                pass
        except urllib.error.HTTPError as exc:
            raise PublicationBlocked(f"Recovery service returned HTTP {exc.code}") from None
        except (OSError, ValueError):
            raise PublicationBlocked("Could not confirm delivery to the recovery service") from None

    def ask(self, repo, number, request, reason):
        """Send task identifiers and a classified blocker, with no raw log text."""
        details = {"repo": repo, "issue": number, "id": request["id"], "pr": request["pr"],
                   "head": request["head"], "candidate": request["candidate"],
                   "base": request["base"], "blocker": reason, "findings": request["findings"],
                   "required_ci": request["checks"]}
        self._post(self.url, {"text": "Rosie recovery\n" + json.dumps(details)}, (
            ("Authorization", f"Bearer {self.token}"),
            ("anthropic-version", "2023-06-01"),
            ("anthropic-beta", "experimental-cc-routine-2026-04-01"),
        ))

    def notify(self, repo, number, note):
        """Send a decision question when a Telegram destination is configured."""
        token, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
        if not token or not chat:
            return
        if not re.fullmatch(r"\d+:[A-Za-z0-9_-]+", token):
            raise PublicationBlocked("Invalid Telegram bot token format")
        self._post(f"https://api.telegram.org/bot{token}/sendMessage", {
            "chat_id": chat, "text": f"Rosie needs a decision on {repo}#{number}\n{note}\n"
                                     "Reply on the issue with Rosie decision: followed by your answer.\n"
                                     f"https://github.com/{repo}/issues/{number}",
        })


def project_answer(comments, owner, request):
    """Accept a reply from the owner's Claude app for this live request."""
    marker = f"<!-- rosie-answer:{request['id']} -->"
    for comment in comments:
        app = (comment.get("performed_via_github_app") or {}).get("slug")
        login = (comment.get("user") or {}).get("login", "")
        if app != "claude" or login.casefold() != owner.casefold():
            continue
        header, _, body = (comment.get("body") or "").strip().partition("\n")
        if header != marker:
            continue
        try:
            posted = datetime.fromisoformat(comment["created_at"]).timestamp()
            answer = json.loads(body)
        except (KeyError, TypeError, ValueError):
            continue
        if (int(request["at"]) <= posted < request["at"] + WAIT_SECONDS
                and isinstance(answer, dict) and answer.get("action") in ("retry", "decision")
                and isinstance(answer.get("note"), str) and 0 < len(answer["note"].strip()) <= 3500):
            return answer
    return None


def owner_decision(comments, owner, requested_at):
    """Read a direct owner's decision given after the bot asked for it."""
    for comment in comments:
        user = (comment.get("user") or {}).get("login", "")
        body = (comment.get("body") or "").strip()
        if (user.casefold() != owner.casefold() or comment.get("performed_via_github_app")
                or not body.startswith("Rosie decision:")):
            continue
        note = body.removeprefix("Rosie decision:").strip()
        try:
            posted = datetime.fromisoformat(comment["created_at"]).timestamp()
        except (KeyError, TypeError, ValueError):
            continue
        if int(requested_at) <= posted and 0 < len(note) <= 3500:
            return {"action": "retry", "note": f"Owner decision on the issue: {note}"}
    return None
