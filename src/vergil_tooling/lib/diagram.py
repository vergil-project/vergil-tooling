"""Render D2 sources to SVG with the fleet's pinned layout, and find them.

:func:`render` is a thin wrapper around the ``d2`` binary that the dev
container ships at a pinned version (``vergil-containers`` ``docker/pins``).
It passes the fleet's layout engine and nothing else, and checks nothing in
the source: D2's own output is trusted. The SVG is written beside the source,
under the source's name with a ``.svg`` suffix, through a temporary file so a
failed render never leaves a partial picture behind.
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

# The layout engine every fleet picture is rendered with (spec 3.3, 7.3).
D2_LAYOUT = "elk"


class DiagramError(Exception):
    """A source could not be rendered. The message names the file and D2's stderr."""


def render(d2: Path) -> Path:
    """Render the D2 source *d2* to ``<name>.svg`` beside it, and return that path."""
    if not d2.is_file():
        msg = f"{d2}: no such source file"
        raise DiagramError(msg)
    target = d2.with_suffix(".svg")
    with tempfile.TemporaryDirectory() as scratch:
        staged = Path(scratch) / target.name
        command = ["d2", "--layout", D2_LAYOUT, str(d2), str(staged)]  # noqa: S607
        try:
            result = subprocess.run(command, check=False, capture_output=True, text=True)  # noqa: S603
        except FileNotFoundError as exc:
            msg = f"{d2}: d2 is not on PATH (render inside the dev container)"
            raise DiagramError(msg) from exc
        if result.returncode != 0:
            msg = f"{d2}: d2 failed (exit {result.returncode}): {result.stderr.strip()}"
            raise DiagramError(msg)
        shutil.move(str(staged), target)
    return target


def find_sources(root: Path) -> list[Path]:
    """Return every ``*.d2`` under *root* that git does not ignore, sorted.

    Tracked and untracked files both count (``git ls-files --cached --others
    --exclude-standard``), so a new source is found before its first commit.
    """
    command = [
        "git",
        "-C",
        str(root),
        "ls-files",
        "-z",
        "--cached",
        "--others",
        "--exclude-standard",
    ]
    listing = subprocess.run(command, check=True, capture_output=True, text=True).stdout  # noqa: S603
    return sorted(root / name for name in listing.split("\0") if name.endswith(".d2"))
