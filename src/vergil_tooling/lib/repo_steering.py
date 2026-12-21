"""A repository's own steering: its CLAUDE.md outside the managed template region.

``own_steering(claude_md)`` cuts the template region out of a CLAUDE.md's
text and returns what the repo wrote itself. The standard header the template
puts above the region (the ``# CLAUDE.md`` line and the paragraph after it)
is not the repo's own text, so it is dropped too. ``own_steering_at(repo_root,
rev)`` reads the file as ``rev`` commits it, never from the working tree.

The marker parser is :func:`repo_config.claude_md_marker_lines`, the one used
by the audit and its fixer.

The dispatch mode's lookups (``session_clone``, ``projects_root``,
``task_clone``, ``check_fleet_repo``) find a task repo's main clone from the
session's launch directory and check it is a fleet repo, all locally, and
``framed`` wraps its steering for a dispatch prompt. Every lookup failure is a
:class:`SteeringResolveError`; the one thing none of them catches is
:class:`SteeringDeadlineError`, raised by the command's alarm.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from vergil_tooling.lib import git, in_flight, live_branches
from vergil_tooling.lib.process_errors import error_text
from vergil_tooling.lib.repo_config import CLAUDE_MD_PATH, claude_md_marker_lines
from vergil_tooling.lib.repo_owner import clones
from vergil_tooling.lib.repo_owner.model import RepoOwnerError

#: One plain path component of an ``<owner>/<repo>`` ref.
_COMPONENT_RE = re.compile(r"[A-Za-z0-9_.-]+")

#: The revision the dispatch mode reads: reviewed, merged text only.
DISPATCH_REV = "origin/develop"

#: The lookup errors converted to :class:`SteeringResolveError`.
_LOOKUP_ERRORS = (
    in_flight.InFlightError,
    RepoOwnerError,
    live_branches.RepoSetError,
    subprocess.CalledProcessError,
    OSError,
)

#: The heading the template's standard header opens with.
STANDARD_HEADING = "# CLAUDE.md"

#: The opening words of the paragraph the standard header carries after the heading.
STANDARD_PARAGRAPH = "This file provides guidance to Claude Code"


class SteeringResolveError(Exception):
    """The task repo's clone, the projects root or the fleet check could not be resolved.

    The message names the repo or path and the cause.
    """


class SteeringDeadlineError(Exception):
    """The command's deadline passed.

    Raised by the alarm handler inside whatever lookup was running. The lookup
    wrappers never catch it, so it reaches the command's top level.
    """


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


def parse_task_repo(ref: str) -> tuple[str, str]:
    """Split ``<owner>/<repo>`` into its two components, each a single plain path component.

    A component matches ``[A-Za-z0-9_.-]+`` and is not ``.`` or ``..``, so
    neither can steer a path out of the projects root. Raises
    :class:`SteeringResolveError` for anything else.
    """
    parts = ref.split("/")
    if len(parts) != 2 or not all(_plain_component(part) for part in parts):  # noqa: PLR2004
        msg = f"{ref!r} is not <owner>/<repo>, each a single plain path component"
        raise SteeringResolveError(msg)
    return parts[0], parts[1]


def _plain_component(part: str) -> bool:
    """Return True when *part* is one plain path component."""
    return _COMPONENT_RE.fullmatch(part) is not None and part not in {".", ".."}


def session_clone(project_dir: Path) -> Path:
    """Return the main clone holding *project_dir*, resolved physically.

    It is the parent of the checkout's git common directory, with symlinks
    resolved, so a launch directory that is a symlink (the cloud layout) and a
    linked worktree both give their clone's real path. Raises
    :class:`SteeringResolveError` when *project_dir* is not in a git checkout.
    """
    common = _git_out(project_dir, "rev-parse", "--path-format=absolute", "--git-common-dir")
    return Path(common).parent.resolve()


def projects_root(project_dir: Path) -> Path:
    """Return the projects root: the grandparent of the session repo's main clone."""
    return session_clone(project_dir).parent.parent


def is_origin(clone: Path, slug: str) -> bool:
    """Return True when *clone*'s origin is ``slug`` (``owner/repo``), case-insensitively.

    A clone whose origin names no GitHub or forge repo is not. Raises
    :class:`SteeringResolveError` when its remotes cannot be read.
    """
    try:
        found = clones.origin_slug(clone)
    except _LOOKUP_ERRORS as exc:
        msg = f"cannot read the origin of {clone}: {_cause(exc)}"
        raise SteeringResolveError(msg) from exc
    return found is not None and found.casefold() == slug.casefold()


def task_clone(owner: str, repo: str, root: Path) -> Path:
    """Return the main clone of ``owner/repo`` under *root*, found by its origin.

    The conventional ``<root>/<owner>/<repo>`` is tried first and accepted only
    when it is a git checkout whose origin slug is ``owner/repo``
    (case-insensitively); otherwise the clone is found the way
    :func:`repo_owner.clones.main_clone` finds it. Raises
    :class:`SteeringResolveError` when neither finds it, when two clones match,
    and when a lookup fails.
    """
    slug = f"{owner}/{repo}"
    try:
        conventional = root / owner / repo
        if (conventional / ".git").is_dir():
            found = clones.origin_slug(conventional)
            if found is not None and found.casefold() == slug.casefold():
                return conventional.resolve()
        return clones.main_clone(slug, [root])
    except _LOOKUP_ERRORS as exc:
        msg = f"cannot find the main clone of {slug} under {root}: {_cause(exc)}"
        raise SteeringResolveError(msg) from exc


def check_fleet_repo(owner: str, repo: str, clone: Path, root: Path) -> None:
    """Check ``owner/repo`` is a fleet repo, locally: no network call.

    Its ``vergil.toml`` must be present at ``origin/develop`` in *clone*, and
    the org's ``.github`` main clone must be under *root*. Raises
    :class:`SteeringResolveError` otherwise.
    """
    slug = f"{owner}/{repo}"
    try:
        result = subprocess.run(  # noqa: S603
            ("git", "-C", str(clone), "cat-file", "-e", f"{DISPATCH_REV}:vergil.toml"),  # noqa: S607
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError as exc:
        msg = f"{slug} cannot be checked as a fleet repo: could not run git: {exc}"
        raise SteeringResolveError(msg) from exc
    if result.returncode != 0:
        msg = (
            f"{slug} is not a fleet repo: no vergil.toml at {DISPATCH_REV} in {clone} "
            "(or its main clone has not fetched it)"
        )
        raise SteeringResolveError(msg)
    try:
        task_clone(owner, ".github", root)
    except SteeringResolveError as exc:
        msg = f"{slug} is not a fleet repo: its org's .github is not under {root}: {exc}"
        raise SteeringResolveError(msg) from exc


def framed(repo: str, text: str) -> str:
    """Return the block appended to a dispatch prompt: *text* framed as *repo*'s steering."""
    return (
        f"## Steering for {repo} (its CLAUDE.md, outside the managed template)\n\n"
        f"These rules apply to work in {repo}, in addition to the session's\n"
        "CLAUDE.md. Where the two differ, these govern that repo's work: the more\n"
        "specific rule wins.\n\n"
        f"{text}"
    )


def _git_out(repo: Path, *args: str) -> str:
    """Run ``git -C <repo> <args>``, returning stripped stdout; failures are resolve errors."""
    try:
        result = subprocess.run(  # noqa: S603
            ("git", "-C", str(repo), *args),  # noqa: S607
            check=True,
            capture_output=True,
            text=True,
        )
    except (subprocess.CalledProcessError, OSError) as exc:
        msg = f"{repo} is not in a readable git checkout: {_cause(exc)}"
        raise SteeringResolveError(msg) from exc
    return result.stdout.strip()


def _cause(exc: BaseException) -> str:
    """Return the original message of a lookup error, as one line."""
    return " ".join(error_text(exc).split())
