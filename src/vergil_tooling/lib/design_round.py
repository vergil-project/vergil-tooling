"""The design-review round record: clear a round's scratch copy, and find the round commits no comment names.

``epic-create``'s design review runs in rounds. A round's findings are
written to a scratch copy, ``build/.vergil-state/design-review/<M>/<ID>/`` in
the docs repository's main clone, where ``<M>`` is the planning issue's number
and ``<ID>`` the round: ``S`` (spec pushback), ``P`` (plan pushback) or ``A``
(alignment), then digits. The round is committed to the docs branch and its
comment is posted on the planning issue. The scratch copy is the only copy of
the round's finding-level record until that comment is posted and confirmed,
so it is removed only when a trusted round comment for the round is on the
planning issue.

A round comment is a trusted comment whose first line starts
``Design review: <stage> round <n>`` and then ``:``, so round 1 never matches
round 10. Two operations use that:

- :func:`judge_round` says whether a round may be cleared: a matching comment
  must exist, and none of them may say the scratch copy is kept. The caller
  then removes the directory with :func:`remove_round_dir`, after
  :func:`existing_round_dir` has checked every level is a real directory.
- :func:`orphan_commits` lists the docs-branch commits of an epic (subject
  ``docs(epic-<N>)``) that no round comment names and that were committed after
  the latest round comment. A round comment names a commit by a hex token of
  7 to 40 characters that is a prefix of the commit's full SHA. A commit before
  the latest round comment is not an orphan: spec and plan commits come before
  the first round. With no round comment there are no orphans.
"""

from __future__ import annotations

import datetime
import enum
import re
import shutil
import stat
from typing import TYPE_CHECKING, NamedTuple

from vergil_tooling.lib.build_dir import BUILD_DIR
from vergil_tooling.lib.merge_review.state import StateDirError, check_round_id

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence
    from pathlib import Path

    from vergil_tooling.lib.rulings.comments import IssueComment

#: The stage each round letter stands for, as a round comment's heading names it.
STAGES: dict[str, str] = {"S": "spec pushback", "P": "plan pushback", "A": "alignment"}

#: The phrase a round comment carries when its scratch copy is kept until the human rules.
KEPT_PHRASE = "scratch copy kept"

#: The design-review kind's directory under ``build/.vergil-state``.
DESIGN_REVIEW_KIND = "design-review"

#: The first line of a round comment, up to its ``:``.
_HEADING = re.compile(r"Design review: (spec pushback|plan pushback|alignment) round ([0-9]+):")

#: A hex token that may name a commit: 7 to 40 hex characters, on its own.
_HEX_TOKEN = re.compile(r"(?<![0-9A-Za-z])[0-9A-Fa-f]{7,40}(?![0-9A-Za-z])")


class DesignRoundError(Exception):
    """A refusal or error the tool cannot continue past: the reason is the message."""


class Verdict(enum.Enum):
    """Whether a round's scratch copy may be cleared."""

    #: A matching trusted round comment exists and none keeps the copy.
    CLEAR = "clear"
    #: No trusted round comment for the round is on the planning issue.
    NO_COMMENT = "no-comment"
    #: A matching round comment says the scratch copy is kept until the human rules.
    KEPT = "kept"


class Commit(NamedTuple):
    """A docs-branch commit: its full SHA, its committer date as ISO 8601, and its subject."""

    sha: str
    committed_at: str
    subject: str


def heading_round(body: str) -> tuple[str, int] | None:
    """The ``(stage, number)`` a round comment's first line names, or ``None`` when it names none.

    The first line must start ``Design review: <stage> round <n>:``, with the
    stage's name from :data:`STAGES` and ``<n>`` read as an integer.
    """
    first = body.split("\n", 1)[0].removesuffix("\r")
    match = _HEADING.match(first)
    if match is None:
        return None
    return match.group(1), int(match.group(2))


def round_key(round_id: str) -> tuple[str, int]:
    """The ``(stage, number)`` a round ID names, as :func:`heading_round` returns it.

    Raises :class:`~vergil_tooling.lib.merge_review.state.StateDirError` for an
    ID that is not ``S``, ``P`` or ``A`` then digits.
    """
    check_round_id(round_id)
    return STAGES[round_id[0]], int(round_id[1:])


def round_comments(comments: Iterable[IssueComment], round_id: str) -> list[IssueComment]:
    """The comments of *comments* whose heading names round *round_id*, in their order."""
    key = round_key(round_id)
    return [comment for comment in comments if heading_round(comment.body) == key]


def judge_round(comments: Iterable[IssueComment], round_id: str) -> Verdict:
    """Whether round *round_id* may be cleared, given the planning issue's trusted comments.

    A matching comment that says :data:`KEPT_PHRASE` keeps the copy, whichever
    other matching comments there are.
    """
    matching = round_comments(comments, round_id)
    if not matching:
        return Verdict.NO_COMMENT
    if any(KEPT_PHRASE in comment.body for comment in matching):
        return Verdict.KEPT
    return Verdict.CLEAR


def existing_round_dir(main_clone: Path, issue: int, round_id: str) -> Path | None:
    """The round's scratch directory, after checking each level down to it, or ``None`` when absent.

    Checks ``build``, ``.vergil-state``, ``design-review``, ``<issue>`` and the
    round in turn, without creating any. A level that exists must be a real
    directory, not a symlink and not a file; :class:`StateDirError` names the
    first that is not. A level that is absent ends the walk with ``None``.
    """
    check_round_id(round_id)
    path = main_clone / BUILD_DIR
    if not _exists(path):
        return None
    _require_real_dir(path)
    for level in (".vergil-state", DESIGN_REVIEW_KIND, str(issue), round_id):
        path = path / level
        if not _exists(path):
            return None
        _require_real_dir(path)
    return path


def remove_round_dir(path: Path) -> None:
    """Remove the scratch directory *path* and everything in it.

    *path* is checked to be a real directory again before the removal, so a
    link put in its place since :func:`existing_round_dir` is refused.
    """
    _require_real_dir(path)
    shutil.rmtree(path)


def orphan_commits(
    commits: Sequence[Commit], comments: Sequence[IssueComment], epic: int
) -> list[Commit]:
    """The commits of epic *epic* that no round comment names and that came after the latest round comment.

    *commits* are the docs-branch commits, oldest first. Only a commit whose
    subject starts ``docs(epic-<N>)`` is considered. With no round comment in
    *comments* there are no orphans. A round comment's time, and a commit's,
    must be an ISO 8601 time with a zone, or :class:`DesignRoundError` names it.
    """
    prefix = f"docs(epic-{epic})"
    rounds = [comment for comment in comments if heading_round(comment.body) is not None]
    if not rounds:
        return []
    latest = max(_parse_time(comment.created_at, f"round comment {comment.id}") for comment in rounds)
    named = {token.lower() for comment in rounds for token in _HEX_TOKEN.findall(comment.body)}
    orphans: list[Commit] = []
    for commit in commits:
        if not commit.subject.startswith(prefix):
            continue
        if any(commit.sha.startswith(token) for token in named):
            continue
        if _parse_time(commit.committed_at, f"commit {commit.sha}") > latest:
            orphans.append(commit)
    return orphans


def _parse_time(raw: str, what: str) -> datetime.datetime:
    """The ISO 8601 time *raw* with a zone; :class:`DesignRoundError` names *what* when it is not one."""
    try:
        when = datetime.datetime.fromisoformat(raw)
    except ValueError as exc:
        msg = f"{what} has no readable time: {raw!r}"
        raise DesignRoundError(msg) from exc
    if when.tzinfo is None:
        msg = f"{what} has a time with no zone: {raw!r}"
        raise DesignRoundError(msg)
    return when


def _exists(path: Path) -> bool:
    """True when anything, a dangling symlink included, holds *path*'s name."""
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def _require_real_dir(path: Path) -> None:
    """Raise :class:`StateDirError` unless *path* is a real directory, not a symlink."""
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode):
        msg = f"{path} is a symlink, not a directory"
        raise StateDirError(msg)
    if not stat.S_ISDIR(info.st_mode):
        msg = f"{path} is not a directory"
        raise StateDirError(msg)
