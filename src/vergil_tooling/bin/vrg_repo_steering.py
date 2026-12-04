"""Print a repository's own steering: its CLAUDE.md outside the template region, at a revision.

``vrg-repo-steering --rev <rev> [--repo-root <path>]`` reads CLAUDE.md as
``<rev>`` commits it (``git show <rev>:CLAUDE.md``, never the working tree's
copy), cuts out the managed template region and the standard header above it,
and prints what is left on stdout. A repo with nothing outside the template
prints nothing. ``--repo-root`` names the repository and defaults to the
current directory.

It reads the repository and writes nothing. It is the shared reader that the
dispatch hook and the merge-review request build on. See
``docs/specs/merge-review-protocol.md``.

Exit codes: ``0`` the steering was printed (possibly nothing), ``1`` a read
failure (a git failure, or an unknown revision), ``2`` a usage error (argparse,
or an empty or option-like ``--rev``), ``3`` no CLAUDE.md at the revision,
``4`` a missing or broken template region, ``5`` unresolved (reserved for the
dispatch mode, which this command does not use). Each failure prints one line,
``vrg-repo-steering: <repo or path>: <cause>``, on stderr.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from vergil_tooling.lib import repo_steering
from vergil_tooling.lib.cli import cli_main
from vergil_tooling.lib.repo_config import ClaudeMdMarkerError

EXIT_OK = 0
EXIT_READ = 1
EXIT_USAGE = 2
EXIT_NO_CLAUDE_MD = 3
EXIT_MARKERS = 4
EXIT_UNRESOLVED = 5


@cli_main
def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    repo = args.repo_root
    try:
        steering = repo_steering.own_steering_at(repo, args.rev)
    except repo_steering.MissingClaudeMdError as exc:
        return _fail(repo, str(exc), EXIT_NO_CLAUDE_MD)
    except ClaudeMdMarkerError as exc:
        return _fail(repo, f"CLAUDE.md at {args.rev}: {exc}", EXIT_MARKERS)
    except ValueError as exc:
        return _fail(repo, str(exc), EXIT_USAGE)
    except subprocess.CalledProcessError as exc:
        return _fail(
            repo, f"git failed (exit {exc.returncode}): {' '.join(exc.cmd)}", EXIT_READ
        )
    except OSError as exc:
        return _fail(repo, f"could not run git: {exc}", EXIT_READ)
    print(steering, end="")
    return EXIT_OK


def _fail(repo: Path, cause: str, code: int) -> int:
    """Print the one failure line on stderr and return its exit code."""
    print(f"vrg-repo-steering: {repo}: {cause}", file=sys.stderr)
    return code


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="vrg-repo-steering",
        description="Print a repository's own steering: CLAUDE.md outside the template region.",
    )
    parser.add_argument(
        "--rev", required=True, help="the revision whose CLAUDE.md to read, such as origin/develop"
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path(),
        help="the repository (default: the current directory)",
    )
    return parser.parse_args(argv)


if __name__ == "__main__":
    sys.exit(main())
