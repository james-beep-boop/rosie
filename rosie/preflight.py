"""Verify the configured host without starting or publishing a pilot task."""

from pathlib import Path
from tempfile import TemporaryDirectory

from .pilot import git, green_base, worktree
from .publication import PublicationBlocked


def preflight(config, remote, vendors, check_runner, report=print):
    """Probe the selected repo, vendor logins, and actual local check sandbox."""
    sha = remote.head(config.base)
    green_base(config, remote, sha)
    git(config.checkout, "var", "GIT_AUTHOR_IDENT")
    git(config.checkout, "var", "GIT_COMMITTER_IDENT")
    git(config.checkout, "merge-tree", "--write-tree", sha, sha)
    git(config.checkout, "-c", "push.followTags=false", "push", "--dry-run",
        f"https://github.com/{config.repo}.git", f"{sha}:refs/heads/rosie-preflight")
    report(f"GitHub and base CI passed for {config.repo}@{sha[:12]}")

    config.state.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(dir=config.state, prefix="preflight-") as directory:
        checkout = Path(directory) / "checkout"
        worktree(config.checkout, checkout, sha)
        try:
            vendors.check_auth(checkout)
            report("Codex and Claude subscription logins passed inside their sandboxes")
            for check in config.checks:
                result = check_runner(checkout, sha, check)
                if not result.result.passed:
                    log = config.state / f"preflight-{check.name}.log"
                    log.write_text(result.output, encoding="utf-8")
                    raise PublicationBlocked(
                        f"Preflight check {check.name} failed: {result.reason}\n"
                        f"Check log: {log}\n{result.output[-4000:]}"
                    )
                report(f"Isolated local check passed: {check.name}")
        finally:
            git(config.checkout, "worktree", "remove", "--force", str(checkout))
