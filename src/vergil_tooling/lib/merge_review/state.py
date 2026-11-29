"""merge-review's private directory, checked level by level before any write.

Every file of a run lives in
``build/.vergil-state/issue-implement/<N>/merge-review/`` in the task
repository's main clone (``docs/specs/merge-review-protocol.md``, "Files").
Its privacy rests on the ``build/.vergil-state`` root being mode 700: the
human and the agents share one Unix user, so a private root makes everything
below it private. Each level from ``.vergil-state`` down to ``merge-review``
must also be a real directory, not a symlink, and mode 700, so no link can
redirect a write out of the private root. :func:`ensure_private_dir` makes
these checks, creating any absent level mode 700, and the caller runs it
before every write it makes there.

The task's own level, ``issue-implement/<N>/``, also holds the batch marker
(epic vergil-project/.github#1019): :func:`ensure_issue_dir` makes the same
checks down to ``<N>`` only, and :func:`existing_issue_dir` makes them
without creating anything, for a reader or a remover.

Doctrine §1.5 names other kinds of task state directory beside
``issue-implement``, each ``build/.vergil-state/<kind>/<N>/`` under the same
rules: :func:`ensure_task_dir` makes the same checks down to any such kind's
``<N>``, and ``vrg-state-dir`` runs it for the skills.

Two kinds are shaped otherwise, and each has its own function that makes the
same level checks (through :func:`_ensure_levels`): :func:`ensure_design_review_dir`
checks ``design-review/<M>/``, or ``design-review/<M>/<round>/`` when given a
round, where ``<M>`` is the planning issue and ``<round>`` a review round, and
:func:`ensure_hoshin_dir` checks ``hoshin/<date>-<mode>/``. Their inputs are validated here too, before anything
is created, by :func:`check_round_id`, :func:`check_hoshin_date` and
:func:`check_hoshin_mode`.
"""

from __future__ import annotations

import contextlib
import datetime
import re
import stat
from typing import TYPE_CHECKING

from vergil_tooling.lib.build_dir import BUILD_DIR, ensure_build_dir

if TYPE_CHECKING:
    from pathlib import Path

#: The levels below ``build``, the issue's number taking the place of ``{issue}``.
LEVELS = (".vergil-state", "issue-implement", "{issue}", "merge-review")

#: The levels down to the issue's own directory, ``issue-implement/<N>``.
ISSUE_LEVELS = LEVELS[:-1]

#: The kinds of task state directory shaped ``build/.vergil-state/<kind>/<N>/``
#: (doctrine §1.5). ``design-review`` and ``hoshin`` are not: see their functions.
TASK_KINDS = ("issue-implement", "operational", "upstream-report")

#: A ``design-review`` round: ``S``, ``P`` or ``A`` then digits, e.g. ``S1``.
ROUND_PATTERN = re.compile(r"[SPA][0-9]+")

#: The shape of a ``hoshin`` date, ``YYYY-MM-DD``; :func:`check_hoshin_date`
#: also requires a real calendar date.
DATE_PATTERN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")

#: The modes of a ``hoshin`` directory: its start or its end.
HOSHIN_MODES = ("start", "end")

#: The only permission bits a level may have.
PRIVATE_MODE = 0o700


class StateDirError(Exception):
    """A level of the private directory is not a private, real directory, or an input is invalid."""


def ensure_private_dir(main_clone: Path, issue: int) -> Path:
    """Check (creating where absent) every level of *issue*'s private directory.

    Calls :func:`ensure_build_dir` first, then takes each level below
    ``build`` in turn. An existing level must be a real directory, not a
    symlink, with permission bits exactly 700; an absent one is created mode
    700. Raises :class:`StateDirError` naming the level otherwise, before
    anything is created below it. Returns the ``merge-review`` directory.
    """
    path = ensure_issue_dir(main_clone, issue) / LEVELS[-1]
    _ensure_level(path)
    return path


def ensure_issue_dir(main_clone: Path, issue: int) -> Path:
    """Check (creating where absent) every level down to ``issue-implement/<N>``.

    The checks of :func:`ensure_private_dir`, stopping at the issue's own
    directory, which it returns.
    """
    return ensure_task_dir(main_clone, ISSUE_LEVELS[1], issue)


def ensure_task_dir(main_clone: Path, kind: str, issue: int) -> Path:
    """Check (creating where absent) every level down to ``<kind>/<N>``.

    The checks of :func:`ensure_private_dir`, on ``.vergil-state``, then
    *kind* (one of :data:`TASK_KINDS`), then the issue's own directory,
    which it returns. Raises :class:`StateDirError` for any other kind, or
    a non-positive issue, before anything is created.
    """
    if kind not in TASK_KINDS:
        msg = f"unknown state directory kind {kind!r}: expected one of {', '.join(TASK_KINDS)}"
        raise StateDirError(msg)
    _check_issue(issue)
    return _ensure_levels(main_clone, (kind, str(issue)))


def ensure_design_review_dir(main_clone: Path, issue: int, round_id: str | None = None) -> Path:
    """Check (creating where absent) every level down to ``design-review/<M>/[<round>]``.

    The checks of :func:`ensure_private_dir`, on ``.vergil-state``, then
    ``design-review`` and the planning issue's directory ``<M>``. When
    *round_id* is ``None`` the walk stops at ``<M>``, which it returns; no
    round is validated or created, as the caller seals ``<M>`` before any
    round exists. Otherwise the walk goes on to the round's directory, after
    :func:`check_round_id` accepts *round_id*, and returns that directory. An
    existing directory is accepted and its contents are left untouched;
    whether a round may pre-exist is the caller's decision. Raises
    :class:`StateDirError` for a non-positive *issue* or a *round_id* that
    fails :func:`check_round_id`, before anything is created.
    """
    _check_issue(issue)
    if round_id is None:
        return _ensure_levels(main_clone, ("design-review", str(issue)))
    check_round_id(round_id)
    return _ensure_levels(main_clone, ("design-review", str(issue), round_id))


def ensure_hoshin_dir(main_clone: Path, date: str, mode: str) -> Path:
    """Check (creating where absent) every level down to ``hoshin/<date>-<mode>``.

    The checks of :func:`ensure_private_dir`, on ``.vergil-state``, then
    ``hoshin`` and the ``<date>-<mode>`` directory, which it returns. Raises
    :class:`StateDirError` for a *date* or *mode* that fails
    :func:`check_hoshin_date` or :func:`check_hoshin_mode`, before anything
    is created.
    """
    check_hoshin_date(date)
    check_hoshin_mode(mode)
    return _ensure_levels(main_clone, ("hoshin", f"{date}-{mode}"))


def check_round_id(round_id: str) -> None:
    """Raise :class:`StateDirError` unless *round_id* is a full match of :data:`ROUND_PATTERN`."""
    if ROUND_PATTERN.fullmatch(round_id) is None:
        msg = f"round must be S, P or A then digits (e.g. S1), not {round_id!r}"
        raise StateDirError(msg)


def check_hoshin_date(date: str) -> None:
    """Raise :class:`StateDirError` unless *date* is ``YYYY-MM-DD`` and a real calendar date."""
    if DATE_PATTERN.fullmatch(date) is None:
        msg = f"date must be YYYY-MM-DD, not {date!r}"
        raise StateDirError(msg)
    try:
        datetime.date.fromisoformat(date)
    except ValueError as exc:
        msg = f"date must be a real calendar date, not {date!r}"
        raise StateDirError(msg) from exc


def check_hoshin_mode(mode: str) -> None:
    """Raise :class:`StateDirError` unless *mode* is one of :data:`HOSHIN_MODES`."""
    if mode not in HOSHIN_MODES:
        msg = f"mode must be one of {', '.join(HOSHIN_MODES)}, not {mode!r}"
        raise StateDirError(msg)


def _ensure_levels(main_clone: Path, levels: tuple[str, ...]) -> Path:
    """Check (creating where absent) ``build/.vergil-state``, then each of *levels* in turn.

    Returns the path of the last level. A level that fails stops the walk
    before anything is created below it.
    """
    path = ensure_state_root(main_clone)
    for level in levels:
        path /= level
        _ensure_level(path)
    return path


def ensure_state_root(main_clone: Path) -> Path:
    """Check (creating where absent) the ``build/.vergil-state`` root alone.

    Calls :func:`ensure_build_dir`, then makes the checks of
    :func:`ensure_private_dir` on ``.vergil-state``, which it returns. The
    checkout lock (``lib/checkout_lock.py``) keeps its file there.
    """
    path = ensure_build_dir(main_clone) / LEVELS[0]
    _ensure_level(path)
    return path


def existing_issue_dir(main_clone: Path, issue: int) -> Path | None:
    """Check the levels down to ``issue-implement/<N>`` without creating any.

    Returns the issue's directory, or ``None`` when ``build`` or any level
    below it is absent. A level that exists must pass the checks of
    :func:`ensure_private_dir` (``build`` must be a real directory), or
    :class:`StateDirError` names it.
    """
    _check_issue(issue)
    path = main_clone / BUILD_DIR
    if not _exists(path):
        return None
    if path.is_symlink() or not path.is_dir():
        msg = f"{path} is not a real directory"
        raise StateDirError(msg)
    for level in ISSUE_LEVELS:
        path /= level.format(issue=issue)
        if not _exists(path):
            return None
        _check_level(path)
    return path


def existing_merge_review_dir(main_clone: Path, issue: int) -> Path | None:
    """Check the levels down to ``merge-review`` without creating any.

    Returns the ``merge-review`` directory, or ``None`` when ``build`` or any
    level below it is absent. A level that exists must pass the checks of
    :func:`ensure_private_dir`, or :class:`StateDirError` names it.
    """
    issue_dir = existing_issue_dir(main_clone, issue)
    if issue_dir is None:
        return None
    path = issue_dir / LEVELS[-1]
    if not _exists(path):
        return None
    _check_level(path)
    return path


def _check_issue(issue: int) -> None:
    if issue < 1:
        msg = f"issue number must be positive, not {issue}"
        raise StateDirError(msg)


def _exists(path: Path) -> bool:
    """True when anything, a dangling symlink included, holds *path*'s name."""
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def _ensure_level(path: Path) -> None:
    created = False
    with contextlib.suppress(FileExistsError):
        path.mkdir(mode=PRIVATE_MODE)
        created = True
    info = path.lstat()
    if created and stat.S_ISDIR(info.st_mode) and stat.S_IMODE(info.st_mode) != PRIVATE_MODE:
        # The umask narrowed the mode mkdir was given; set exactly 700.
        path.chmod(PRIVATE_MODE)
    _check_level(path)


def _check_level(path: Path) -> None:
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode):
        msg = f"{path} is a symlink, not a directory"
        raise StateDirError(msg)
    if not stat.S_ISDIR(info.st_mode):
        msg = f"{path} is not a directory"
        raise StateDirError(msg)
    mode = stat.S_IMODE(info.st_mode)
    if mode != PRIVATE_MODE:
        msg = f"{path} has mode {mode:o}, not {PRIVATE_MODE:o}: it must be private"
        raise StateDirError(msg)
