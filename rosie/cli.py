"""Configure and invoke the one-shot Rosie pilot."""

import argparse
import re
import subprocess
import sys
import tomllib
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from .github import GitHubRemote
from .pilot import Pilot
from .preflight import preflight
from .publication import PublicationBlocked
from .sandbox import CheckBoundaryError, Formatter, LocalCheck, run_local_check
from .vendor import Vendors


@dataclass(frozen=True)
class Config:
    repo: str
    base: str
    approver: str
    checkout: Path
    state: Path
    checks: tuple[LocalCheck, ...]
    ci: tuple[str, ...]
    test_paths: tuple[str, ...]
    dependencies: tuple[tuple[Path, str], ...] = ()
    formatter: Formatter | None = None


def load_config(path):
    """Load the trusted pilot configuration and its vendored CLI profiles."""
    with path.open("rb") as file:
        raw = tomllib.load(file)

    def local(value):
        return (path.parent / Path(value).expanduser()).resolve()

    checks = tuple(
        LocalCheck(check["name"], tuple(check["argv"]), check.get("timeout", 600))
        for check in raw["checks"]
        if isinstance(check["argv"], list)
        and all(isinstance(arg, str) for arg in check["argv"])
    )
    if (len(checks) != len(raw["checks"]) or not checks
            or len({check.name for check in checks}) != len(checks)
            or any(not re.fullmatch(r"[A-Za-z0-9_-]+", check.name) for check in checks)):
        raise ValueError("Configure at least one local check with a unique filename-safe name and argv")
    ci = raw["ci"]
    if not isinstance(ci, list) or not ci or not all(isinstance(name, str) and name.strip() for name in ci):
        raise ValueError("Configure at least one required GitHub CI check name")
    raw_test_paths = raw["test_paths"]
    if (not isinstance(raw_test_paths, list) or not raw_test_paths
            or not all(isinstance(path, str) and path.endswith("/") for path in raw_test_paths)):
        raise ValueError("Configure existing test directory prefixes with trailing slashes")
    dependencies = tuple((local(mount["source"]), mount["target"])
                         for mount in raw.get("dependencies", ()))
    for source, target in dependencies:
        if (not source.is_dir() or not re.fullmatch(r"(?:[\w-]+/)*node_modules", target)
                or source.name != "node_modules"):
            raise ValueError("Dependency mounts must map an installed node_modules directory")
    formatter = None
    if "formatter" in raw:
        settings = raw["formatter"]
        argv = settings["argv"]
        if not isinstance(argv, list) or not argv or not all(isinstance(arg, str) for arg in argv):
            raise ValueError("Configure formatter.argv as a nonempty array of strings")
        try:
            pattern = re.compile(settings["paths"])
        except (re.error, TypeError) as exc:
            raise ValueError(f"Invalid formatter.paths pattern: {exc}") from exc
        formatter = Formatter(LocalCheck("format", tuple(argv), settings.get("timeout", 120)), pattern)
    config = Config(
        raw["repo"], raw.get("base", "main"), raw["approver"], local(raw["checkout"]),
        local(raw.get("state", "~/.local/state/rosie")), checks, tuple(ci),
        tuple(raw_test_paths), dependencies, formatter,
    )
    vendor = raw["vendor"]
    runner = Vendors(
        local(vendor["codex"]), local(vendor["claude"]), local(vendor["codex_home"]),
        local(vendor["claude_home"]), vendor.get("timeout", 1800),
    )
    return config, runner


def main(argv=None):
    """Run one issue, returning 2 when an operator action or CI is needed."""
    parser = argparse.ArgumentParser(prog="rosie")
    parser.add_argument("--config", type=Path, default=Path("~/.config/rosie/pilot.toml").expanduser())
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("preflight", help="verify the host, login profiles, and local checks")
    run = sub.add_parser("run", help="run or resume one approved pilot issue")
    run.add_argument("issue", type=int)
    run.add_argument("--watch", action="store_true", help="wait up to 90 minutes for pending CI")
    adopt = sub.add_parser("adopt", help="record one operator commit after a local or CI repair")
    adopt.add_argument("issue", type=int)
    adopt.add_argument("sha")
    args = parser.parse_args(argv)
    if args.command in ("run", "adopt") and args.issue < 1:
        parser.error("issue must be positive")
    try:
        config, vendors = load_config(args.config.expanduser().resolve())
        remote = GitHubRemote(config.repo, config.checkout)
        check = partial(run_local_check, dependencies=config.dependencies)
        if args.command == "preflight":
            preflight(config, remote, vendors, check)
            print("Preflight passed. Check both accounts' quota before approving the pilot issue.")
            return 0
        pilot = Pilot(config, remote, vendors, check)
        if args.command == "adopt":
            pilot.adopt(args.issue, args.sha)
            print(f"Adopted {args.sha[:12]}. Run Rosie to verify the draft.")
            return 0
        number, blockers = pilot.run(
            args.issue, watch=args.watch, report=partial(print, flush=True),
        )
    except KeyboardInterrupt:
        print("Rosie interrupted. Run the same command to resume.", file=sys.stderr)
        return 130
    except (PublicationBlocked, CheckBoundaryError, OSError, KeyError, ValueError, RuntimeError,
            subprocess.SubprocessError) as exc:
        print(f"Rosie stopped: {exc}", file=sys.stderr)
        return 2
    link = f"https://github.com/{config.repo}/pull/{number}"
    if blockers:
        print(f"{link}\n" + "\n".join(blockers))
        return 2
    print(f"Ready for human review: {link}")
    return 0
