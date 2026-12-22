"""The design-source guard: a change to an open epic's design needs the human's approval first.

An epic's design is its ``spec.md`` and ``plan.md`` in its one directory in the
epics' home repository (``owner/.github``). Once published, a change to either
file of an open epic, and a new directory for an epic that already has one,
is a change to the design. :func:`changes` lists them for a branch, from the
merge base to its head. :func:`check` then requires a matching
``design-source-approval`` (see :mod:`vergil_tooling.lib.design_approval`) on the
epic issue for each one, and refuses a branch that has none.

Two exceptions keep the rule narrow. A change to a plan that only appends to
its Evolution log is passed (:func:`changes` marks it ``evolution_only``). A
retrospective is never guarded.

Any failure to read the state this needs (the epic's state, the approvals, git)
raises :class:`DesignGuardError`. It is never a pass. On a clone whose ``origin``
is on the local forge the epic's state is read from the forge
(:func:`forge_epics.issue_state`); the forge keeps no close time, so a judgement
of an epic as it stood at a merge time is refused there.
"""

from __future__ import annotations

import re
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

from vergil_tooling.lib import design_approval, design_sources, epics, forge_epics, git, trust
from vergil_tooling.lib.design_approval import ApprovedChange, Op

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path

    from vergil_tooling.lib.trusted_authors import TrustedAuthors

#: The directory of an epic, ``epics/<N>-<slug>/``, at the start of a path.
_DIR_RE = re.compile(r"epics/([1-9][0-9]*)-([a-z0-9]+(?:-[a-z0-9]+)*)/")


#: The ``git diff --name-status`` letters :func:`_changes` classifies: add, modify,
#: delete, rename and type change. Any other letter raises instead of passing.
_KNOWN_STATUSES = frozenset("AMDRT")


class DesignGuardError(RuntimeError):
    """The design-source check could not be completed, so no change may pass on it."""


@dataclass(frozen=True)
class Change:
    """One change to an epic's design, between the merge base and the head.

    ``path`` is the path at the head (the new path for a rename). ``old_path``
    is set for a rename only. ``base_blob`` is None for an add and ``head_blob``
    for a delete. ``evolution_only`` marks a plan change that only appends to
    its Evolution log, which needs no approval.
    """

    op: Op
    path: str
    old_path: str | None
    base_blob: str | None
    head_blob: str | None
    evolution_only: bool

    def as_approved(self) -> ApprovedChange:
        """This change as an approval names it: the same five fields, no ``evolution_only``."""
        return ApprovedChange(self.op, self.path, self.old_path, self.base_blob, self.head_blob)


@dataclass(frozen=True)
class GuardResult:
    """The changes that need an approval, and the command for the human to give it (or None)."""

    violations: list[Change]
    command: str | None


@contextmanager
def _read_failures(what: str) -> Generator[None]:
    """Turn any failure inside the block into a :class:`DesignGuardError` that names *what*."""
    try:
        yield
    except Exception as exc:
        msg = f"{what}: {exc}"
        raise DesignGuardError(msg) from exc


def _blob(repo_root: Path, rev: str, path: str) -> str:
    """The blob SHA of *path* at *rev* in the repository at *repo_root*."""
    return git.read_output("-C", str(repo_root), "rev-parse", f"{rev}:{path}")


def _is_source(path: str) -> bool:
    """Whether *path* is a spec or a plan at the fixed place."""
    doc = design_sources.parse_doc_path(path)
    return doc is not None and doc.kind in design_sources.SOURCE_KINDS


def _is_plan(path: str) -> bool:
    """Whether *path* is a plan at the fixed place."""
    doc = design_sources.parse_doc_path(path)
    return doc is not None and doc.kind == "plan"


def _children(repo_root: Path, merge_base: str) -> list[str]:
    """The entries directly under ``epics/`` at the merge base, as ``epics/<name>``.

    Only the names are listed, never the contents of any directory, so
    ``epics/archive`` is named and not read.
    """
    listing = git.read_output(
        "-C", str(repo_root), "ls-tree", "-z", "--name-only", merge_base, "epics/"
    )
    return [name for name in listing.split("\0") if name]


def _line_counts(repo_root: Path, merge_base: str, head: str, path: str) -> tuple[int, int]:
    """The lines *head* adds and removes in *path* since the merge base."""
    output = git.read_output(
        "-C",
        str(repo_root),
        "diff",
        "--no-ext-diff",
        "--no-color",
        "--numstat",
        merge_base,
        head,
        "--",
        path,
    )
    added, removed, _path = output.split("\t", 2)
    return int(added), int(removed)


def _created_section_only(head_lines: list[str], span: tuple[int, int], base_text: str) -> bool:
    """Whether a head that creates its Evolution section differs from the base by that alone.

    The blank lines directly before the new heading are padding (markdownlint
    needs a blank line before a heading), so any number of them, from none up to
    all of them, may be dropped with the section. Every other line before the
    section must already be in the base, byte for byte.
    """
    start, end = span
    before = head_lines[:start]
    after = "".join(head_lines[end:])
    padding = 0
    while padding < len(before) and before[len(before) - 1 - padding].strip() == "":
        padding += 1
    for dropped in range(padding + 1):
        if "".join(before[: len(before) - dropped]) + after == base_text:
            return True
    return False


def _evolution_only(
    repo_root: Path, merge_base: str, head: str, path: str, base_blob: str, head_blob: str
) -> bool:
    """Whether a plan change only appends to its Evolution log, leaving the rest byte for byte.

    The diff must add lines and remove none. The head must have exactly one
    Evolution section (the base at most one). When the base has no section, the
    head's section and the blank lines directly before its heading are dropped
    and the rest must equal the base byte for byte. When the base has one, the
    two texts with their sections dropped must be equal. A non-UTF-8 plan is
    never Evolution-only.
    """
    added, removed = _line_counts(repo_root, merge_base, head, path)
    if removed != 0 or added == 0:
        return False
    try:
        base_text = git.blob_bytes(base_blob, repo=repo_root).decode("utf-8")
        head_text = git.blob_bytes(head_blob, repo=repo_root).decode("utf-8")
    except UnicodeDecodeError:
        return False
    head_lines = head_text.splitlines(keepends=True)
    try:
        head_span = design_sources.evolution_span(head_lines)
        base_span = design_sources.evolution_span(base_text.splitlines(keepends=True))
    except design_sources.EvolutionLogError:
        return False
    if head_span is None:
        return False
    if base_span is None:
        return _created_section_only(head_lines, head_span, base_text)
    return design_sources.strip_evolution(head_text) == design_sources.strip_evolution(base_text)


def _deleted(repo_root: Path, merge_base: str, path: str) -> Change:
    """The delete of *path*, a design source that is gone from the head at *path*."""
    base_blob = _blob(repo_root, merge_base, path)
    return Change("delete", path, None, base_blob, None, False)


def _new_directories(repo_root: Path, merge_base: str, head: str, added: list[str]) -> list[Change]:
    """The added files of an epic's new directory, where the epic already has another one."""
    existing = _children(repo_root, merge_base)
    found: list[Change] = []
    for path in added:
        match = _DIR_RE.match(path)
        if match is None:
            continue
        if f"epics/{match.group(1)}-{match.group(2)}" in existing:
            continue
        # epic_dirs reads the directory names; the trailing slash makes each one a
        # path of three parts, as its tree-path contract expects.
        if not design_sources.epic_dirs([f"{name}/" for name in existing], int(match.group(1))):
            continue
        found.append(Change("add", path, None, None, _blob(repo_root, head, path), False))
    return found


def _changes(repo_root: Path, base: str, head: str) -> list[Change]:
    merge_base = git.merge_base(base, head, repo=repo_root)
    found: list[Change] = []
    added: list[str] = []
    for status, path, new_path in git.diff_name_status(base, head, repo=repo_root):
        kind = status[:1]
        if kind not in _KNOWN_STATUSES:
            # Fail closed: a status this guard does not classify is never a pass.
            msg = f"unclassified git diff status {status!r} for {path}"
            raise ValueError(msg)
        if kind == "A":
            added.append(path)
        elif kind == "R" and new_path is not None and _is_source(path):
            if _is_source(new_path):
                base_blob = _blob(repo_root, merge_base, path)
                head_blob = _blob(repo_root, head, new_path)
                found.append(Change("rename", new_path, path, base_blob, head_blob, False))
            else:
                # Renamed out of the design-source paths: the design is gone from
                # the old path, so the change is a delete of it.
                found.append(_deleted(repo_root, merge_base, path))
        elif kind == "D" and _is_source(path):
            found.append(_deleted(repo_root, merge_base, path))
        elif kind in ("M", "T") and _is_source(path):
            # A type change (T: a file becomes a symlink, or the reverse) at a
            # design-source path is a modify, and never Evolution-only.
            base_blob = _blob(repo_root, merge_base, path)
            head_blob = _blob(repo_root, head, path)
            evolution = (
                kind == "M"
                and _is_plan(path)
                and _evolution_only(repo_root, merge_base, head, path, base_blob, head_blob)
            )
            found.append(Change("modify", path, None, base_blob, head_blob, evolution))
    found.extend(_new_directories(repo_root, merge_base, head, added))
    return found


def changes(repo_root: Path, base: str, head: str) -> list[Change]:
    """The design-source changes from the merge base of *base* and *head* to *head*.

    Each modify (a type change included), rename or delete of a spec or plan that
    exists at the merge base, and each file added to a new directory of an epic that already has one
    at the merge base. Renames are detected: a rename between design-source
    paths is a rename, and a rename to any other path is a delete of the old
    path. Raises :class:`DesignGuardError` when git cannot give the diff.
    """
    with _read_failures("cannot list the design-source changes"):
        return _changes(repo_root, base, head)


def epic_number(change: Change) -> int:
    """The number of the epic a change belongs to: its old path's for a rename."""
    match = _DIR_RE.match(change.old_path or change.path)
    if match is None:
        msg = f"{change.path} is not under an epics/<N>-<slug>/ directory"
        raise ValueError(msg)
    return int(match.group(1))


def _open_at(ref: epics.IssueRef, when: datetime | None) -> bool:
    """Whether the epic *ref* is open now (*when* None) or was open at *when*.

    An epic closed after *when* was open then. One that has been reopened reads
    as open, since GitHub keeps no close time for it. On a forge clone the state
    is read from the forge, which keeps no close time: a judgement at *when* is
    refused, never guessed.
    """
    if trust.on_forge():
        if when is not None:
            msg = (
                f"{ref.slug}: the forge keeps no close time the audit can judge by, so the "
                "epic cannot be judged open at the merge time"
            )
            raise DesignGuardError(msg)
        return forge_epics.issue_state(ref) == "OPEN"
    if when is None:
        return epics.issue_state(ref) == "OPEN"
    closed = epics.issue_closed_at(ref)
    return not closed or datetime.fromisoformat(closed.replace("Z", "+00:00")) > when


def _unapproved(
    repo: str, found: list[Change], authors: TrustedAuthors, open_at: datetime | None
) -> list[Change]:
    owner, name = repo.split("/", 1)
    open_epics: dict[int, bool] = {}
    approved: dict[int, list[ApprovedChange]] = {}
    pending: list[Change] = []
    for change in found:
        if change.evolution_only:
            continue
        number = epic_number(change)
        if number not in open_epics:
            open_epics[number] = _open_at(epics.IssueRef(owner, name, number), open_at)
        if not open_epics[number]:
            continue
        if number not in approved:
            approved[number] = design_approval.approvals(f"{repo}#{number}", authors=authors)
        if change.as_approved() not in approved[number]:
            pending.append(change)
    return pending


def unapproved(
    repo: str,
    found: list[Change],
    *,
    authors: TrustedAuthors,
    open_at: datetime | None = None,
) -> list[Change]:
    """The changes of *found* that need an approval first.

    A change needs one when it is not Evolution-only, its epic is open and no
    approval on the epic (in *repo*, the epics' home ``owner/repo``) matches it
    exactly. The epic is judged open as it stands now, or, with open_at, as it
    stood at that time (the audit judges a merge at its merge time). Raises
    :class:`DesignGuardError` when the epic's state or approvals cannot be read,
    a change is outside an epic, or, on a forge clone, open_at is given.
    """
    with _read_failures("cannot check the design-source approvals"):
        return _unapproved(repo, found, authors, open_at)


def check(
    repo: str, repo_root: Path, base: str, head: str, *, authors: TrustedAuthors
) -> GuardResult:
    """Check the design-source changes from *base* to *head* against their approvals.

    *repo* is the epics' home, ``owner/.github``. The result lists each change
    that needs an approval, and the ``vrg-design-approval`` line to hand the
    human when there is one. Raises :class:`DesignGuardError` on any read failure.
    """
    violations = unapproved(repo, changes(repo_root, base, head), authors=authors)
    command = f"vrg-design-approval --base {base} --head {head}" if violations else None
    return GuardResult(violations=violations, command=command)
