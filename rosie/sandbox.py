"""Run local checks in a disposable candidate worktree."""

import os
import re
import signal
import stat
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
class Formatter:
    check: LocalCheck
    paths: re.Pattern[str]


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
                     dependencies: tuple[tuple[Path, str], ...] = (), *,
                     writable_files: tuple[str, ...] | None = None) -> list[str]:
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
        "--ro-bind", str(scratch / "nsswitch.conf"), "/etc/nsswitch.conf",
    ))
    for source, target in dependencies:
        command.extend(("--ro-bind", str(source), f"/work/{target}"))
    if writable_files is not None:
        # Set up the dependency mount points before locking down the worktree.
        command.extend(("--remount-ro", "/work"))
    for path in writable_files or ():
        command.extend(("--bind", str(worktree / path), f"/work/{path}"))
    command.extend((
        "--setenv", "PATH", "/usr/local/bin:/usr/bin:/bin",
        "--setenv", "HOME", "/scratch",
        "--setenv", "TMPDIR", "/tmp",
        "--setenv", "LANG", "C.UTF-8",
        "--chdir", "/work", "--", *check.argv,
    ))
    return command


def _run_sandbox(worktree, check, dependencies, writable_files=None):
    """Run a configured command in the shared local-check sandbox."""
    reason = None
    with tempfile.TemporaryDirectory(prefix="rosie-check-") as directory:
        scratch = Path(directory)
        (scratch / "home").mkdir()
        (scratch / ".git-mask").touch()
        # Vite binds a local server even for unit tests. Resolve loopback names
        # from these files without exposing the host's DNS configuration.
        (scratch / "hosts").write_text("127.0.0.1 localhost\n::1 localhost\n", encoding="ascii")
        (scratch / "nsswitch.conf").write_text("hosts: files\n", encoding="ascii")
        with tempfile.TemporaryFile() as output:
            try:
                command = _sandbox_command(worktree, scratch, check, dependencies,
                                           writable_files=writable_files)
                with subprocess.Popen(
                    command, cwd=worktree,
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
    return tail, reason


def run_formatter(worktree, formatter, files, *, dependencies=()):
    """Allow writes to the selected regular files only, leaving Git metadata hidden."""
    worktree = worktree.resolve(strict=True)
    for name in files:
        path = worktree / name
        if not path.is_relative_to(worktree) or path.resolve() != path:
            raise CheckBoundaryError(f"Formatter target leaves its worktree or uses a symlink: {name}")
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise CheckBoundaryError(f"Formatter requires a regular file with one link: {name}")
    check = formatter.check
    command = LocalCheck(check.name, (*check.argv, *(f"/work/{name}" for name in files)), check.timeout)
    return _run_sandbox(worktree, command, dependencies, writable_files=files)


def run_local_check(worktree: Path, candidate_sha: str, check: LocalCheck, *,
                    dependencies: tuple[tuple[Path, str], ...] = ()) -> LocalCheckRun:
    """Return evidence only after verifying the candidate before and after the check."""
    worktree = worktree.resolve(strict=True)
    _verify_worktree(worktree, candidate_sha)
    tail, reason = _run_sandbox(worktree, check, dependencies)
    try:
        _verify_worktree(worktree, candidate_sha)
    except CheckBoundaryError as exc:
        reason = str(exc)
    return LocalCheckRun(
        CheckResult(check.name, candidate_sha, passed=reason is None), tail, reason,
    )
