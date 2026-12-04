"""Print a repository's own steering: its CLAUDE.md outside the template region.

Two modes, mutually exclusive.

``vrg-repo-steering --rev <rev> [--repo-root <path>]`` reads CLAUDE.md as
``<rev>`` commits it (``git show <rev>:CLAUDE.md``, never the working tree's
copy), cuts out the managed template region and the standard header above it,
and prints what is left on stdout. A repo with nothing outside the template
prints nothing. ``--repo-root`` names the repository and defaults to the
current directory.

``vrg-repo-steering --task-repo <owner>/<repo> --project-dir <path>
[--deadline-seconds <n>]`` is the dispatch mode. ``--project-dir`` is the
session's launch directory. The projects root is the grandparent of that
repo's main clone, as a physical path with symlinks resolved, so it holds on
the host, local VMs and cloud VMs. The task repo's main clone is found there
by its origin (the conventional ``<root>/<owner>/<repo>`` first), the repo
must be a fleet repo (``vergil.toml`` at its ``origin/develop`` and its org's
``.github`` clone under the root, checked with no network call), and the
command prints the repo's own steering at ``origin/develop``, framed for
appending to a dispatch prompt: reviewed, merged text only, never a
worktree's copy. A task repo that is the session's own repo prints nothing, as
does a repo with nothing outside the template. The whole run is bounded by
``--deadline-seconds`` (default 20), enforced by ``signal.alarm``.

It reads the repository and writes nothing. It is the shared reader that the
dispatch hook and the merge-review request build on. See
``docs/specs/merge-review-protocol.md``.

Exit codes: ``0`` the steering was printed (possibly nothing), ``1`` a read
failure (a git failure, or an unknown revision), ``2`` a usage error (argparse,
or an empty or option-like ``--rev``), ``3`` no CLAUDE.md at the revision,
``4`` a missing or broken template region, ``5`` unresolved (the dispatch mode
only: the projects root, the task repo's clone or the fleet check could not be
resolved, or the deadline passed). Each failure prints one line,
``vrg-repo-steering: <repo or path>: <cause>``, on stderr.
"""

from __future__ import annotations

import argparse
import signal
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from vergil_tooling.lib import repo_steering
from vergil_tooling.lib.cli import cli_main
from vergil_tooling.lib.repo_config import ClaudeMdMarkerError

if TYPE_CHECKING:
    from types import FrameType

EXIT_OK = 0
EXIT_READ = 1
EXIT_USAGE = 2
EXIT_NO_CLAUDE_MD = 3
EXIT_MARKERS = 4
EXIT_UNRESOLVED = 5

DEFAULT_DEADLINE_SECONDS = 20

#: What a broken template region needs, for the dispatch mode's exit-4 message.
_MARKERS_FIX = (
    "bring its CLAUDE.md in line with the managed template (the template sync, "
    "or the config audit's fix), then fetch the repo's main clone on each box "
    "that dispatches its tasks"
)


@cli_main
def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.task_repo is not None:
        return _dispatch(args)
    repo = Path() if args.repo_root is None else args.repo_root
    steering, code = _read_steering(str(repo), repo, args.rev, markers_fix="")
    if steering is None:
        return code
    print(steering, end="")
    return EXIT_OK


def _dispatch(args: argparse.Namespace) -> int:
    """Run the dispatch mode, bounded by ``--deadline-seconds``."""
    label = args.task_repo
    seconds: int = args.deadline_seconds

    def on_alarm(_signum: int, _frame: FrameType | None) -> None:
        raise repo_steering.SteeringDeadlineError

    previous = signal.signal(signal.SIGALRM, on_alarm)
    signal.alarm(seconds)
    try:
        return _resolve_and_print(args)
    except repo_steering.SteeringDeadlineError:
        return _fail(label, f"timed out after {seconds}s", EXIT_UNRESOLVED)
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


def _resolve_and_print(args: argparse.Namespace) -> int:
    """Resolve the task repo's clone and print its framed steering at ``origin/develop``."""
    label = args.task_repo
    try:
        owner, repo = repo_steering.parse_task_repo(label)
        label = f"{owner}/{repo}"
        session = repo_steering.session_clone(args.project_dir)
        if repo_steering.is_origin(session, label):
            return EXIT_OK
        root = session.parent.parent
        clone = repo_steering.task_clone(owner, repo, root)
        repo_steering.check_fleet_repo(owner, repo, clone, root)
    except repo_steering.SteeringResolveError as exc:
        return _fail(label, str(exc), EXIT_UNRESOLVED)
    steering, code = _read_steering(
        label, clone, repo_steering.DISPATCH_REV, markers_fix=_MARKERS_FIX
    )
    if steering is None:
        return code
    if steering:
        print(repo_steering.framed(label, steering), end="")
    return EXIT_OK


def _read_steering(label: str, repo: Path, rev: str, *, markers_fix: str) -> tuple[str | None, int]:
    """Read *repo*'s own steering at *rev*: the text, or ``None`` and the exit code.

    The one refusal path both modes share. *label* names the repo in the failure
    line, and *markers_fix* (when not empty) is appended to the exit-4 cause.
    """
    try:
        return repo_steering.own_steering_at(repo, rev), EXIT_OK
    except repo_steering.MissingClaudeMdError as exc:
        return None, _fail(label, str(exc), EXIT_NO_CLAUDE_MD)
    except ClaudeMdMarkerError as exc:
        cause = f"CLAUDE.md at {rev}: {exc}"
        if markers_fix:
            cause = f"{cause}; {markers_fix}"
        return None, _fail(label, cause, EXIT_MARKERS)
    except ValueError as exc:
        return None, _fail(label, str(exc), EXIT_USAGE)
    except subprocess.CalledProcessError as exc:
        cause = f"git failed (exit {exc.returncode}): {' '.join(exc.cmd)}"
        return None, _fail(label, cause, EXIT_READ)
    except OSError as exc:
        return None, _fail(label, f"could not run git: {exc}", EXIT_READ)


def _fail(label: str, cause: str, code: int) -> int:
    """Print the one failure line on stderr and return its exit code."""
    print(f"vrg-repo-steering: {label}: {cause}", file=sys.stderr)
    return code


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="vrg-repo-steering",
        description="Print a repository's own steering: CLAUDE.md outside the template region.",
    )
    revision = parser.add_argument_group("revision mode")
    revision.add_argument(
        "--rev", help="the revision whose CLAUDE.md to read, such as origin/develop"
    )
    revision.add_argument(
        "--repo-root",
        type=Path,
        default=None,
        help="the repository (default: the current directory)",
    )
    dispatch = parser.add_argument_group("dispatch mode")
    dispatch.add_argument(
        "--task-repo",
        help="the task's <owner>/<repo>; prints its framed steering at origin/develop",
    )
    dispatch.add_argument(
        "--project-dir", type=Path, help="the session's launch directory (with --task-repo)"
    )
    dispatch.add_argument(
        "--deadline-seconds",
        type=int,
        default=None,
        help=f"bound the whole run, exiting 5 past it (default: {DEFAULT_DEADLINE_SECONDS})",
    )
    args = parser.parse_args(argv)
    _check_modes(parser, args)
    return args


def _check_modes(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """Refuse a mix of the two modes, or a mode missing what it needs, as a usage error."""
    if args.task_repo is None:
        if args.project_dir is not None or args.deadline_seconds is not None:
            parser.error("--project-dir and --deadline-seconds need --task-repo")
        if args.rev is None:
            parser.error("one of --rev or --task-repo is required")
        return
    if args.rev is not None or args.repo_root is not None:
        parser.error("--task-repo cannot be used with --rev or --repo-root")
    if args.project_dir is None:
        parser.error("--task-repo needs --project-dir")
    if args.deadline_seconds is None:
        args.deadline_seconds = DEFAULT_DEADLINE_SECONDS
    elif args.deadline_seconds < 1:
        parser.error("--deadline-seconds must be at least 1")


if __name__ == "__main__":
    sys.exit(main())
