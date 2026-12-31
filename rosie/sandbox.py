"""Run local checks in a disposable candidate worktree."""

import os
import signal
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .readiness import CheckResult


class CheckBoundaryError(RuntimeError):
    """The worktree cannot safely be used for verification."""


@dataclass(frozen=True)
class LocalCheck:
    name: str
    argv: tuple[str, ...]
    timeout: float

    def __post_init__(self) -> None:
        if not self.name or not self.argv or not self.argv[0] or self.timeout <= 0:
            raise ValueError("Local check needs a name, command, and positive timeout")


@dataclass(frozen=True)
class LocalCheckRun:
    result: CheckResult
    output: str
    reason: str | None = None


def _verify_worktree(worktree: Path, candidate_sha: str) -> None:
    # A linked worktree has a regular .git marker. Keep Git's underlying
    # metadata outside the sandbox, and never run checks in the primary checkout.
    marker = worktree / ".git"
    if marker.is_symlink() or not marker.is_file():
        raise CheckBoundaryError("Local checks require a disposable linked Git worktree")

    def git(*args: str) -> str:
        return subprocess.run(
            ("git", "--no-optional-locks", *args), cwd=worktree,
            capture_output=True, check=True, text=True, timeout=30,
        ).stdout

    if git("rev-parse", "--verify", "HEAD").strip() != candidate_sha:
        raise CheckBoundaryError("Worktree HEAD differs from the candidate")
    if git("status", "--porcelain", "--untracked-files=no"):
        raise CheckBoundaryError("Worktree contains tracked changes")


def _sandbox_command(worktree: Path, scratch: Path, check: LocalCheck,
                     dependencies: tuple[tuple[Path, str], ...] = ()) -> list[str]:
    command = [
        "bwrap", "--unshare-all", "--unshare-user", "--die-with-parent",
        "--cap-drop", "ALL", "--clearenv", "--proc", "/proc", "--dev", "/dev",
        "--tmpfs", "/tmp",
    ]
    for path in ("/usr", "/bin", "/sbin", "/lib", "/lib64"):
        if Path(path).exists():
            command.extend(("--ro-bind", path, path))
    command.extend((
        "--bind", str(scratch / "home"), "/scratch",
        "--bind", str(worktree), "/work",
        "--ro-bind", str(scratch / ".git-mask"), "/work/.git",
        "--ro-bind", str(scratch / "hosts"), "/etc/hosts",
        "--ro-bind", str(scratch / "passwd"), "/etc/passwd",
        "--ro-bind", str(scratch / "nsswitch.conf"), "/etc/nsswitch.conf",
    ))
    for source, target in dependencies:
        command.extend(("--ro-bind", str(source), f"/work/{target}"))
    command.extend((
        "--setenv", "PATH", "/usr/local/bin:/usr/bin:/bin",
        "--setenv", "HOME", "/scratch",
        "--setenv", "TMPDIR", "/tmp",
        "--setenv", "LANG", "C.UTF-8",
        "--chdir", "/work", "--", *check.argv,
    ))
    return command


def run_local_check(worktree: Path, candidate_sha: str, check: LocalCheck, *,
                    dependencies: tuple[tuple[Path, str], ...] = ()) -> LocalCheckRun:
    """Return evidence only after verifying the candidate before and after the check."""
    worktree = worktree.resolve(strict=True)
    _verify_worktree(worktree, candidate_sha)
    reason = None
    with tempfile.TemporaryDirectory(prefix="rosie-check-") as directory:
        scratch = Path(directory)
        (scratch / "home").mkdir()
        (scratch / ".git-mask").touch()
        # Vite binds a local server even for unit tests. Resolve loopback names
        # from these files without exposing the host's DNS configuration.
        (scratch / "hosts").write_text("127.0.0.1 localhost\n::1 localhost\n", encoding="ascii")
        # Child processes can deliberately drop HOME. Give libc a sandbox-only
        # home entry for the UID and GID inherited by bubblewrap.
        (scratch / "passwd").write_text(
            f"rosie:x:{os.geteuid()}:{os.getegid()}::/scratch:/bin/sh\n", encoding="ascii",
        )
        (scratch / "nsswitch.conf").write_text("hosts: files\npasswd: files\n", encoding="ascii")
        with tempfile.TemporaryFile() as output:
            try:
                with subprocess.Popen(
                    _sandbox_command(worktree, scratch, check, dependencies), cwd=worktree,
                    stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                    start_new_session=True, env={"PATH": "/usr/bin:/bin"},
                ) as process:
                    try:
                        if process.wait(timeout=check.timeout):
                            reason = f"Isolated check exited with status {process.returncode}"
                    except subprocess.TimeoutExpired:
                        try:
                            os.killpg(process.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        process.wait()
                        reason = "Isolated check timed out"
            except OSError as exc:
                reason = f"Could not start isolated check: {exc.strerror}"
            output.seek(max(0, output.tell() - 65536))
            tail = output.read(65536).decode(errors="replace")
    try:
        _verify_worktree(worktree, candidate_sha)
    except CheckBoundaryError as exc:
        reason = str(exc)
    return LocalCheckRun(
        CheckResult(check.name, candidate_sha, passed=reason is None), tail, reason,
    )
