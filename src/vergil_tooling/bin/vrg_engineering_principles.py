"""Print CLAUDE.md's engineering principles as a revision commits them.

``vrg-engineering-principles --rev <rev> [--repo-root <path>]`` reads the
``## Engineering principles`` section inside the template region of CLAUDE.md
as ``<rev>`` commits it (``git show <rev>:CLAUDE.md``, never the working
tree's copy) and prints the section on stdout. The section runs from its
heading to the next level-2 heading or the region's end marker. ``--repo-root``
names the repository and defaults to the current directory.

It is for humans and debugging: the merge-review request builder reads the
same section at the review's base. It reads the repository and writes
nothing. See ``docs/specs/merge-review-protocol.md``.

Exit codes: ``0`` the section was printed, ``1`` an error, named on stderr
(a missing or broken template region, a missing or repeated section, a
section with no text, an unknown revision, or no CLAUDE.md at it), ``2`` a
usage error.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from vergil_tooling.lib import repo_config
from vergil_tooling.lib.cli import cli_main
from vergil_tooling.lib.repo_config import ClaudeMdMarkerError, EngineeringPrinciplesError

EXIT_OK = 0
EXIT_ERROR = 1


@cli_main
def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        section = repo_config.engineering_principles_at(args.repo_root, args.rev)
    except subprocess.CalledProcessError as exc:
        print(f"ERROR: git failed (exit {exc.returncode}): {' '.join(exc.cmd)}", file=sys.stderr)
        return EXIT_ERROR
    except (ClaudeMdMarkerError, EngineeringPrinciplesError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return EXIT_ERROR
    print(section, end="")
    return EXIT_OK


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="vrg-engineering-principles",
        description="Print CLAUDE.md's engineering principles as a revision commits them.",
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
