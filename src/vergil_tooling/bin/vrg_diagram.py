"""Render D2 diagram sources to SVG, and write a plan's task graph.

``vrg-diagram render [PATH ...]`` writes each source's SVG beside it, as
``<name>.svg`` next to ``<name>.d2``. With no PATH it renders every ``*.d2``
the repository has, tracked or not yet committed, that git does not ignore.
The command is a thin wrapper: it runs D2 and checks nothing in the source.

Rendering runs only inside the dev container, where the pinned D2 binary is
installed, so it refuses on the host with a pointer to
``vrg-container-run``. It exits 0 when every source rendered, and 1 on any
problem: a source that does not exist, a source D2 cannot parse, a failed
discovery, or no source at all to render. Each problem is printed on its own
line, naming the file.

``vrg-diagram task-graph PLAN`` reads the plan's ``## Delivery`` table and
writes its Mermaid task graph into the plan, in place, between the
``vrg-diagram:task-graph`` markers. It is text work only, so it runs anywhere.
A table that breaks the format is refused: the error names the rule and the
line, and the plan is left unchanged. A plan that cannot be read or written
is reported the same way.

Exit codes: ``0`` success, ``1`` a problem (listed on stderr), ``2`` a usage
error.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from vergil_tooling.lib import delivery_table, diagram, git
from vergil_tooling.lib.cli import cli_main
from vergil_tooling.lib.container import in_dev_container

EXIT_OK = 0
EXIT_PROBLEM = 1


@cli_main
def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.command == "task-graph":
        return _task_graph(args.plan)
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
    graph_parser = subparsers.add_parser(
        "task-graph",
        help="write a plan's task graph from its delivery table",
        description=(
            "Read the ## Delivery table of PLAN and write its Mermaid task graph into "
            "PLAN, in place, between the task-graph markers. A table that breaks the "
            "format is refused with the rule and the line; PLAN is then left unchanged."
        ),
    )
    graph_parser.add_argument("plan", metavar="PLAN", help="the plan (markdown) to update in place")
    return parser.parse_args(argv)


def _task_graph(plan: str) -> int:
    path = Path(plan)
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        print(f"ERROR: {plan}: cannot read the plan: {exc}", file=sys.stderr)
        return EXIT_PROBLEM
    try:
        updated = delivery_table.apply_graph(text)
    except delivery_table.DeliveryTableError as exc:
        print(f"ERROR: {plan}:{exc.line}: {exc.rule}", file=sys.stderr)
        return EXIT_PROBLEM
    if updated == text:
        return EXIT_OK
    try:
        _write_atomically(path, updated)
    except OSError as exc:
        print(f"ERROR: {plan}: cannot write the plan: {exc}", file=sys.stderr)
        return EXIT_PROBLEM
    return EXIT_OK


def _write_atomically(path: Path, text: str) -> None:
    """Replace *path* with *text* through a temporary file beside it.

    The temporary file sits in the plan's own directory, so the replace is a
    rename on one filesystem: an interrupted write leaves the old plan intact
    rather than a truncated one. The plan's file mode is carried over, and the
    temporary file is removed if the write or the replace fails.
    """
    descriptor, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    os.close(descriptor)
    temp = Path(name)
    try:
        temp.write_text(text, encoding="utf-8")
        shutil.copymode(path, temp)
        temp.replace(path)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise


def _render(paths: list[str]) -> int:
    try:
        sources = [Path(path) for path in paths] if paths else diagram.find_sources(git.repo_root())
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
