"""Run the pilot's subscription CLIs and validate their final responses."""

import json
import os
import re
import signal
import subprocess
import tempfile
import threading
from pathlib import Path

CODEX_HELPERS = ("codex-code-mode-host", "codex-exec-server")

REVIEW_SCHEMA = {
    "type": "object", "required": ["findings", "resolutions", "test_changes_approved"],
    "additionalProperties": False,
    "properties": {
        "test_changes_approved": {"type": "boolean"},
        "findings": {"type": "array", "items": {
            "type": "object",
            "required": ["severity", "path", "scenario", "expected", "observed", "evidence_kind"],
            "additionalProperties": False, "properties": {
                "severity": {"enum": ["P0", "P1"]},
                "path": {"type": "string", "minLength": 1},
                "scenario": {"type": "string", "minLength": 1},
                "expected": {"type": "string", "minLength": 1},
                "observed": {"type": "string", "minLength": 1},
                "evidence_kind": {"enum": ["observed", "inferred"]},
                "command": {"type": "string"},
            },
        }},
        "resolutions": {"type": "array", "items": {
            "type": "object", "required": ["id", "status", "evidence"],
            "additionalProperties": False, "properties": {
                "id": {"type": "string", "minLength": 1},
                "status": {"enum": ["resolved", "open", "unverified"]},
                "evidence": {"type": "string", "minLength": 1},
            },
        }},
    },
}


def _claude_error(event: dict) -> str:
    """Read only explicitly reported Claude errors, never ordinary review output."""
    kind = event.get("type")
    if kind == "assistant" and isinstance(event.get("error"), str) and event["error"]:
        return str(event["error"])[:1000]
    subtype = event.get("subtype")
    if kind != "result" or not (event.get("is_error") is True
                                or isinstance(subtype, str) and subtype.startswith("error_")):
        return ""
    errors = event.get("errors")
    if isinstance(errors, list):
        for item in errors:
            if isinstance(item, str) and item.strip():
                return item.strip()[:1000]
    result = event.get("result")
    if isinstance(result, str) and result.strip():
        return result.strip()[:1000]
    return subtype[:1000] if isinstance(subtype, str) and subtype.startswith("error_") else ""


def _codex_error(event: dict) -> str:
    """Read Codex's error events without treating agent output as a CLI failure."""
    kind = event.get("type")
    if kind == "error":
        message = event.get("message")
    elif kind == "turn.failed":
        error = event.get("error")
        message = error.get("message") if isinstance(error, dict) else None
    else:
        return ""
    return message.strip()[:1000] if isinstance(message, str) else ""


def parse_review(result: dict) -> dict:
    """Reject a failed, ambiguous, or malformed Claude review."""
    review = result.get("structured_output")
    if result.get("is_error") is not False or result.get("subtype") != "success":
        detail = _claude_error(result)
        raise RuntimeError("Claude did not complete the review successfully"
                           + (f": {detail}" if detail else ""))
    if not isinstance(review, dict) or set(review) != set(REVIEW_SCHEMA["required"]):
        raise RuntimeError("Claude review did not match the required schema")
    if not isinstance(review["test_changes_approved"], bool):
        raise RuntimeError("Claude review did not match the required schema")
    for name in ("findings", "resolutions"):
        if not isinstance(review[name], list):
            raise RuntimeError(f"Claude review {name} must be an array")
        fields = REVIEW_SCHEMA["properties"][name]["items"]
        required, properties = set(fields["required"]), fields["properties"]
        for record in review[name]:
            if (not isinstance(record, dict)
                    or not required <= record.keys() <= properties.keys()
                    or any(not isinstance(value, str)
                           or (key in required and not value.strip())
                           or ("enum" in properties[key] and value not in properties[key]["enum"])
                           for key, value in record.items())):
                raise RuntimeError(f"Claude review contains malformed {name}")
    return review


class Vendors:
    """Mount only the worktree, relevant CLI profile, and installed runtime."""

    def __init__(self, codex: Path, claude: Path, codex_home: Path,
                 claude_home: Path, timeout: float):
        self.codex = codex.resolve(strict=True)
        self.claude = claude.resolve(strict=True)
        self.codex_home = codex_home.resolve(strict=True)
        self.claude_home = claude_home.resolve(strict=True)
        self.timeout = timeout
        if (not self.codex_home.is_dir() or not self.claude_home.is_dir()
                or self.codex_home.is_relative_to(self.claude_home)
                or self.claude_home.is_relative_to(self.codex_home)
                or Path.home().resolve() in (self.codex_home, self.claude_home)):
            raise ValueError("Use separate, dedicated profile directories for Codex and Claude")

    def _command(self, binary, profile, variable, worktree, scratch, args):
        """Build the same isolation boundary for auth probes and model turns."""
        is_codex = variable == "CODEX_HOME"
        tmp = scratch / "tmp"
        tmp.mkdir(exist_ok=True)
        mask = scratch / "git-mask"
        mask.write_text("gitdir: /rosie-git\n" if is_codex else "")
        argv = [
            "bwrap", "--unshare-all", "--unshare-user", "--share-net",
            "--die-with-parent", "--cap-drop", "ALL", "--clearenv",
            "--proc", "/proc", "--dev", "/dev",
        ]
        for path in ("/usr", "/bin", "/lib", "/lib64",
                     "/etc/hosts", "/etc/resolv.conf", "/etc/ssl/certs"):
            if Path(path).exists():
                argv.extend(("--ro-bind", path, path))
        executable = "/model-bin/codex" if is_codex else "/model-cli"
        argv.extend(("--ro-bind", str(binary), executable))
        if is_codex:
            # Codex parses linked-worktree pointers while protecting Git paths.
            # Give it an empty read-only target with no host repository metadata.
            git_dir = scratch / "git-dir"
            git_dir.mkdir(exist_ok=True)
            argv.extend(("--ro-bind", str(git_dir), "/rosie-git"))
            # Codex resolves these executables next to its own executable path.
            for name in CODEX_HELPERS:
                helper = binary.with_name(name)
                if helper.is_file():
                    argv.extend(("--ro-bind", str(helper), f"/model-bin/{name}"))
        argv.extend((
            "--bind", str(tmp), "/tmp",
            "--bind", str(profile), "/profile",
            "--bind", str(worktree), "/workspace",
            "--ro-bind", str(mask), "/workspace/.git",
            "--setenv", variable, "/profile", "--setenv", "HOME", "/tmp",
            "--setenv", "PATH", "/usr/local/bin:/usr/bin:/bin",
            "--setenv", "LANG", "C.UTF-8", "--chdir", "/workspace",
            "--", executable, *args,
        ))
        return argv

    def check_auth(self, worktree):
        """Verify both configured subscription profiles inside their sandboxes."""
        probes = (
            ("Codex", self.codex, self.codex_home, "CODEX_HOME",
             ("-c", 'forced_login_method="chatgpt"', "login", "status")),
            ("Claude", self.claude, self.claude_home, "CLAUDE_CONFIG_DIR",
             ("auth", "status", "--json")),
        )
        for name, binary, profile, variable, args in probes:
            with tempfile.TemporaryDirectory(prefix="rosie-auth-") as temp:
                result = subprocess.run(
                    self._command(binary, profile, variable, worktree, Path(temp), args),
                    cwd=worktree, stdin=subprocess.DEVNULL, capture_output=True,
                    text=True, errors="replace", timeout=30, env={"PATH": "/usr/bin:/bin"},
                )
            if result.returncode:
                sandbox_error = next((line for line in result.stderr.splitlines()
                                      if line.startswith("bwrap:")), "")
                raise RuntimeError(
                    f"{name} login probe failed" + (f" ({sandbox_error})" if sandbox_error else "")
                )
            if name == "Codex":
                signed_in = "logged in using chatgpt" in (result.stdout + result.stderr).casefold()
            else:
                try:
                    status = json.loads(result.stdout)
                except ValueError:
                    status = None
                signed_in = (isinstance(status, dict) and status.get("loggedIn") is True
                             and status.get("authMethod") == "claude.ai")
            if not signed_in:
                raise RuntimeError(f"{name} is not signed in with its subscription profile")

    def _events(self, binary, profile, variable, worktree, args, prompt, on_event=None):
        with tempfile.TemporaryDirectory(prefix="rosie-model-") as temp:
            scratch = Path(temp)
            argv = self._command(binary, profile, variable, worktree, scratch, args)
            with tempfile.TemporaryFile() as err, tempfile.TemporaryFile() as stdin:
                stdin.write(prompt.encode())
                stdin.seek(0)
                # Persist the session ID while the turn is still running.
                events, reader_errors = [], []
                is_claude = variable == "CLAUDE_CONFIG_DIR"
                read_error = _claude_error if is_claude else _codex_error
                reported_error = ""

                def read_events(stream):
                    nonlocal reported_error
                    try:
                        for line in stream:
                            try:
                                event = json.loads(line)
                            except ValueError:
                                continue
                            if isinstance(event, dict):
                                events[:] = [event]
                                reported_error = read_error(event) or reported_error
                                if on_event:
                                    on_event(event)
                    except Exception as exc:
                        reader_errors.append(exc)

                with subprocess.Popen(
                    argv, cwd=worktree, stdin=stdin, stdout=subprocess.PIPE,
                    stderr=err, text=True, errors="replace", start_new_session=True,
                    env={"PATH": "/usr/bin:/bin"},
                ) as process:
                    reader = threading.Thread(target=read_events, args=(process.stdout,))
                    reader.start()
                    try:
                        process.wait(timeout=self.timeout)
                    except (subprocess.TimeoutExpired, KeyboardInterrupt):
                        try:
                            os.killpg(process.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        process.wait()
                        raise
                    finally:
                        reader.join()
                    if reader_errors:
                        raise RuntimeError("Could not record model session") from reader_errors[0]
                    if process.returncode or (not is_claude and events
                                              and events[-1].get("type") == "turn.failed"):
                        err.seek(max(0, err.tell() - 4096))
                        stderr = err.read(4096).decode(errors="replace").strip()
                        name = "Claude" if is_claude else "Codex"
                        detail = reported_error or stderr or "the CLI returned no error details"
                        failure = (f"exited with status {process.returncode}" if process.returncode
                                   else "reported a failed turn")
                        raise RuntimeError(f"{name} CLI {failure}: {detail}")
            return events

    def code(self, worktree, prompt, session, save_session):
        """Start or resume a Codex turn and return its final message."""
        args = [
            "-a", "never", "-c", 'forced_login_method="chatgpt"',
            "-c", "sandbox_workspace_write.network_access=false",
            "exec", "--json", "--skip-git-repo-check", "-s", "workspace-write",
        ]
        if session:
            args.extend(("resume", session))

        message = ""

        def capture(event):
            nonlocal message
            if event.get("type") == "thread.started":
                sid = event.get("thread_id")
                if not isinstance(sid, str) or not re.fullmatch(r"[0-9a-fA-F-]{36}", sid):
                    raise RuntimeError("Codex returned an invalid thread ID")
                save_session(sid)
            if event.get("type") == "item.completed":
                item = event.get("item", {})
                if item.get("type") == "agent_message" and isinstance(item.get("text"), str):
                    message = item["text"].strip()

        events = self._events(self.codex, self.codex_home, "CODEX_HOME",
                              worktree, [*args, "-"], prompt, capture)
        if not events or events[-1].get("type") != "turn.completed":
            raise RuntimeError("Codex did not complete the coding turn")
        return message

    def review(self, worktree, prompt):
        """Run Claude with read-only tools and require a schema-validated result."""
        args = [
            "-p", "--verbose", "--output-format", "stream-json",
            "--tools", "Read,Glob,Grep", "--setting-sources", "user",
            "--json-schema", json.dumps(REVIEW_SCHEMA),
        ]
        events = self._events(self.claude, self.claude_home, "CLAUDE_CONFIG_DIR",
                              worktree, args, prompt)
        if not events or events[-1].get("type") != "result":
            raise RuntimeError("Claude did not return a final review")
        return parse_review(events[-1])
