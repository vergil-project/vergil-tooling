"""A repository's own steering: its CLAUDE.md outside the managed template region.

``own_steering(claude_md)`` cuts the template region out of a CLAUDE.md's
text and returns what the repo wrote itself. The standard header the template
puts above the region (the ``# CLAUDE.md`` line and the paragraph after it)
is not the repo's own text, so it is dropped too. ``own_steering_at(repo_root,
rev)`` reads the file as ``rev`` commits it, never from the working tree.

The marker parser is :func:`repo_config.claude_md_marker_lines`, the one used
by the audit and its fixer.
"""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

from vergil_tooling.lib import git
from vergil_tooling.lib.repo_config import CLAUDE_MD_PATH, claude_md_marker_lines

if TYPE_CHECKING:
    from pathlib import Path

#: The heading the template's standard header opens with.
STANDARD_HEADING = "# CLAUDE.md"

#: The opening words of the paragraph the standard header carries after the heading.
STANDARD_PARAGRAPH = "This file provides guidance to Claude Code"


class MissingClaudeMdError(Exception):
    """No CLAUDE.md at the revision read.

    The message names the file and the revision, so a caller can print it as the cause.
    """


def own_steering(claude_md: str) -> str:
    """Return the text of CLAUDE.md outside the template region.

    The standard header above the region is dropped, and the text above and
    below the region is joined with one blank line. Leading and trailing blank
    lines are stripped, and the text ends with one newline. Returns ``""`` when
    nothing is left. Raises :class:`repo_config.ClaudeMdMarkerError` for missing
    or broken markers.
    """
    lines = claude_md.splitlines()
    begin, end = claude_md_marker_lines(lines)
    above = _trim_blank(_drop_standard_header(lines[:begin]))
    below = _trim_blank(lines[end + 1 :])
    kept = [*above, "", *below] if above and below else [*above, *below]
    return "".join(f"{line}\n" for line in kept)


def own_steering_at(repo_root: Path, rev: str) -> str:
    """Return the repo's own steering as CLAUDE.md is committed at *rev*.

    The text is read from the object database, never from the working tree.
    Raises :class:`ValueError` for an empty revision or one git would read as
    an option, :class:`subprocess.CalledProcessError` when git cannot resolve
    the revision, :class:`MissingClaudeMdError` when CLAUDE.md is absent at
    it, and the errors of :func:`own_steering`.
    """
    if not rev or rev.startswith("-"):
        msg = f"not a git revision: {rev!r}"
        raise ValueError(msg)
    git.read_output("-C", str(repo_root), "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}")
    if not _has_claude_md(repo_root, rev):
        msg = f"no {CLAUDE_MD_PATH} at {rev}"
        raise MissingClaudeMdError(msg)
    text = git.read_output("-C", str(repo_root), "show", f"{rev}:{CLAUDE_MD_PATH}")
    return own_steering(text)


def _has_claude_md(repo_root: Path, rev: str) -> bool:
    """Return True when CLAUDE.md exists at *rev*, by the exit status of ``git cat-file -e``.

    Both streams are discarded: for a missing file git prints its own
    ``fatal: path ...`` line, and the caller's one line is the report.
    """
    result = subprocess.run(  # noqa: S603
        ("git", "-C", str(repo_root), "cat-file", "-e", f"{rev}:{CLAUDE_MD_PATH}"),  # noqa: S607
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return result.returncode == 0


def _drop_standard_header(lines: list[str]) -> list[str]:
    """Return *lines* without the standard header that opens them, if present."""
    index = _skip_blank(lines, 0)
    if index < len(lines) and lines[index].strip() == STANDARD_HEADING:
        index = _skip_blank(lines, index + 1)
    if index < len(lines) and lines[index].startswith(STANDARD_PARAGRAPH):
        while index < len(lines) and lines[index].strip():
            index += 1
    return lines[index:]


def _skip_blank(lines: list[str], index: int) -> int:
    """Return the index of the first line at or after *index* that is not blank."""
    while index < len(lines) and not lines[index].strip():
        index += 1
    return index


def _trim_blank(lines: list[str]) -> list[str]:
    """Return *lines* without its leading and trailing blank lines."""
    start = _skip_blank(lines, 0)
    stop = len(lines)
    while stop > start and not lines[stop - 1].strip():
        stop -= 1
    return lines[start:stop]
