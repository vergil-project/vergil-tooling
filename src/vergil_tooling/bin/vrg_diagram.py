"""Render D2 diagram sources to SVG with the fleet's pinned D2 and layout.

``vrg-diagram render [PATH ...]`` writes each source's SVG beside it, as
``<name>.svg`` next to ``<name>.d2``. With no PATH it renders every ``*.d2``
the repository has, tracked or not yet committed, that git does not ignore.
The command is a thin wrapper: it runs D2 and checks nothing in the source.

It runs only inside the dev container, where the pinned D2 binary is
installed, so it refuses on the host with a pointer to
``vrg-container-run``. It exits 0 when every source rendered, and 1 on any
problem: a source that does not exist, a source D2 cannot parse, a failed
discovery, or no source at all to render. Each problem is printed on its own
line, naming the file.

Exit codes: ``0`` every source rendered, ``1`` a problem (listed on stderr),
``2`` a usage error.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from vergil_tooling.lib import diagram, git
from vergil_tooling.lib.cli import cli_main
from vergil_tooling.lib.container import in_dev_container

EXIT_OK = 0
EXIT_PROBLEM = 1


@cli_main
def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if not in_dev_container():
        print(
            "ERROR: vrg-diagram must run inside a dev container.\n"
            "       Run: vrg-container-run -- vrg-diagram render",
            file=sys.stderr,
        )
        return EXIT_PROBLEM
    return _render(args.paths)


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="vrg-diagram",
        description="Render D2 diagram sources to SVG with the pinned D2 and layout.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    render_parser = subparsers.add_parser(
        "render",
        help="render .d2 sources to .svg beside them",
        description=(
            "Render each PATH, or every .d2 source the repository has (tracked or "
            "not yet committed, not ignored), to a .svg beside it."
        ),
    )
    render_parser.add_argument("paths", nargs="*", metavar="PATH", help="a .d2 source to render")
    return parser.parse_args(argv)


def _render(paths: list[str]) -> int:
    try:
        sources = (
            [Path(path) for path in paths] if paths else diagram.find_sources(git.repo_root())
        )
    except subprocess.CalledProcessError as exc:
        print(f"ERROR: git failed (exit {exc.returncode}): {' '.join(exc.cmd)}", file=sys.stderr)
        return EXIT_PROBLEM
    if not sources:
        print("ERROR: no .d2 source found to render", file=sys.stderr)
        return EXIT_PROBLEM
    failed = False
    for source in sources:
        try:
            svg = diagram.render(source)
        except diagram.DiagramError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            failed = True
        else:
            print(svg)
    return EXIT_PROBLEM if failed else EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
