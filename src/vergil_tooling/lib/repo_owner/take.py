"""Taking, giving back and giving up a coordinated group's repo ownership (spec §5.2, §5.5).

Epic vergil-project/.github#1818. :func:`take` takes every repo of a group, in sorted
order of full name, as one all-or-nothing step:

- A repo whose record names this task, this group and this run is adopted (a re-run).
- A repo whose record names this task with another group, or another run of it, is
  held by kind ``run``; a repo whose record names another task is held by kind
  ``task``; an unreadable ref is held by kind ``unreadable``.
- On the first hold, the take gives back by compare-and-swap every repo whose record
  is bound to this run, then reads (writing nothing) the repos it has not reached,
  so the holds it returns name every holder at once.

:func:`take_exit_code` maps a result to the command's exit code: 3 only when every
hold is by another task, otherwise the code of the first hold of another kind.
:func:`take_waiting` retries the whole take while the only holds are by other tasks.
:func:`give_up` gives up a record bound to the calling run (and the repos the run's
``taken.json`` lists, when no repo is named).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from vergil_tooling.lib.repo_owner import history, model, refs
from vergil_tooling.lib.repo_owner.model import (
    OwnerReadError,
    OwnerRecord,
    OwnerWriteError,
    RepoOwnerError,
    RunIdentity,
    to_json,
)
from vergil_tooling.lib.repo_owner.run import RunDirError, utc_now

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

HeldBy = Literal["task", "run", "unreadable"]

#: The file in a run directory that lists the repos the run took.
TAKEN_FILE = "taken.json"


class GiveBackError(RepoOwnerError):
    """A give-back or give-up failed; the message names each repo still held."""


class NotBoundError(RepoOwnerError):
    """A record is bound to another run: only that run gives it up (``vrg-repo-owner break``)."""


class GiveUpError(RepoOwnerError):
    """A give-up could not read, refuse or delete a repo; the message names what is still held."""


class ForeignOwnerError(RepoOwnerError):
    """A record names another task: give-up refuses it, never deletes it."""


@dataclass(frozen=True)
class Held:
    """One repo a take found held: by another task, by another run of this task, or unreadable."""

    repo: str
    kind: HeldBy
    epic: str  # "" when unreadable
    task: str  # "" when unreadable
    run: RunIdentity | None  # None when unreadable
    detail: str = ""  # why an unreadable ref cannot be read; "" otherwise


@dataclass(frozen=True)
class TakeResult:
    """A take's outcome: repos owned by this run, every hold in repo order, repos given back."""

    taken: tuple[str, ...]
    held: tuple[Held, ...]
    given_back: tuple[str, ...]


@dataclass(frozen=True)
class _Look:
    """What one repo's ref says of this take.

    *held* is the hold, when there is one. *bound* is the repo's sha and record
    when its record is bound to this run (any group), so a give-back deletes it.
    *new* is True for a repo this call created with a create-only push.
    """

    held: Held | None
    bound: tuple[str, OwnerRecord] | None
    new: bool


_FREE = _Look(held=None, bound=None, new=False)


def _read(repo: str) -> refs.OwnerState | Held:
    """The repo's ownership state, or an unreadable hold when the ref listing fails."""
    try:
        return refs.read_owner(repo)
    except OwnerReadError as exc:
        return Held(repo=repo, kind="unreadable", epic="", task="", run=None, detail=str(exc))


def _judge(repo: str, state: refs.OwnerState, sha: str, rec: OwnerRecord) -> _Look:
    """Classify a repo whose ref is present, against the record this take would write."""
    record = state.record
    if record is None:
        return _Look(
            held=Held(repo, "unreadable", "", "", None, detail=state.error),
            bound=None,
            new=False,
        )
    bound = (sha, record) if record.run == rec.run else None
    if record.task != rec.task:
        kind: HeldBy = "task"
    elif (record.epic, record.group, record.run) == (rec.epic, rec.group, rec.run):
        return _Look(held=None, bound=(sha, record), new=False)
    else:
        kind = "run"
    return _Look(
        held=Held(repo, kind, record.epic, record.task, record.run),
        bound=bound,
        new=False,
    )


def _look(repo: str, rec: OwnerRecord, *, claim: bool) -> _Look:
    """Read *repo*; when it is free and *claim* is set, take it with a create-only push."""
    state = _read(repo)
    if isinstance(state, Held):
        return _Look(held=state, bound=None, new=False)
    if state.sha is not None:
        return _judge(repo, state, state.sha, rec)
    if not claim:
        return _FREE
    sha = refs.take_owner(repo, rec)
    if sha is not None:
        return _Look(held=None, bound=(sha, rec), new=True)
    # The create-only push lost a race: classify whatever the other writer left.
    again = _read(repo)
    if isinstance(again, Held):
        return _Look(held=again, bound=None, new=False)
    if again.sha is None:
        msg = f"{repo}: the create-only push was refused, yet the ref is absent"
        raise OwnerWriteError(msg)
    return _judge(repo, again, again.sha, rec)


def _append(repo: str, action: history.Action, rec: OwnerRecord, actor: str, at: str) -> None:
    history.append(repo, action=action, record=to_json(rec), actor=actor, at=at, reason="")


def _give_back(bound: dict[str, tuple[str, OwnerRecord]], run: RunIdentity) -> tuple[str, ...]:
    """Delete each repo of *bound* by compare-and-swap; GiveBackError names any still held."""
    given: list[str] = []
    failed: list[str] = []
    for repo, (sha, rec) in sorted(bound.items()):
        try:
            outcome = refs.delete_owner(repo, expected=sha)
        except OwnerWriteError as exc:
            failed.append(f"{repo} ({exc})")
            continue
        if outcome is refs.DeleteOutcome.NOT_APPLIED:
            failed.append(f"{repo} (its ref moved before the give-back)")
            continue
        given.append(repo)
        try:
            _append(repo, "give-up", rec, run.identity, utc_now())
        except OwnerWriteError as exc:
            failed.append(f"{repo}: released, but its history entry failed ({exc})")
    if failed:
        msg = (
            "could not give back: "
            + "; ".join(failed)
            + "; these are still held by this run, give them up with give-up or break them"
        )
        raise GiveBackError(msg)
    return tuple(given)


def _write_taken(run: RunIdentity, repos: Sequence[str]) -> None:
    path = Path(run.run_dir) / TAKEN_FILE
    path.write_text(json.dumps({"repos": list(repos)}, indent=2) + "\n", encoding="utf-8")


def take(
    *,
    epic: str,
    task: str,
    repos: Sequence[str],
    run: RunIdentity,
) -> TakeResult:
    """Take every repo of the group for *task*, all or nothing (see the module docstring).

    A successful take writes ``taken.json`` in the run directory; a take with holds
    writes an empty one, so no earlier copy is left naming repos the run gave back.
    Raises :class:`GiveBackError` when a give-back fails.
    """
    group = tuple(sorted(set(repos)))
    rec = OwnerRecord(epic=epic, task=task, group=group, run=run, taken_at=utc_now())
    bound: dict[str, tuple[str, OwnerRecord]] = {}
    fresh: list[str] = []
    holds: list[Held] = []
    try:
        for repo in group:
            look = _look(repo, rec, claim=not holds)
            if look.bound is not None:
                bound[repo] = look.bound
            if look.new:
                fresh.append(repo)
            if look.held is not None:
                holds.append(look.held)
        if holds:
            given = _give_back(bound, run)
            bound.clear()
            _write_taken(run, ())
            return TakeResult(taken=(), held=tuple(holds), given_back=given)
        for repo in fresh:
            _append(repo, "take", rec, run.identity, rec.taken_at)
        _write_taken(run, group)
    except OwnerWriteError, OSError:
        if bound:
            _give_back(bound, run)
        raise
    return TakeResult(taken=group, held=(), given_back=())


def take_exit_code(result: TakeResult) -> int:
    """The ``vrg-repo-owner take`` exit code for *result*: 0 taken; 3, 4 or 5 for holds.

    3 when every hold is by another task; otherwise the code of the first hold of
    another kind, in repo order (4 for a run, 5 for an unreadable ref).
    """
    if not result.held:
        return 0
    other = [hold for hold in result.held if hold.kind != "task"]
    if not other:
        return 3
    return {"run": 4, "unreadable": 5}[other[0].kind]


def take_waiting(
    *,
    epic: str,
    task: str,
    repos: Sequence[str],
    run: RunIdentity,
    sleep: Callable[[float], object],
    on_hold: Callable[[TakeResult], object],
) -> TakeResult:
    """Retry :func:`take` every ``OWNERSHIP_RETRY_SECS`` while every hold is by another task.

    Holds nothing between attempts (each attempt gives back what it took). *on_hold*
    is called with the result whenever the set of holders changes. Returns the first
    result that is not a hold by another task alone.
    """
    last: tuple[tuple[str, str, str, str], ...] | None = None
    while True:
        result = take(epic=epic, task=task, repos=repos, run=run)
        if not result.held or any(hold.kind != "task" for hold in result.held):
            return result
        holders = tuple((hold.repo, hold.epic, hold.task, hold.kind) for hold in result.held)
        if holders != last:
            on_hold(result)
            last = holders
        sleep(model.OWNERSHIP_RETRY_SECS)


def _taken_repos(run: RunIdentity) -> tuple[str, ...]:
    path = Path(run.run_dir) / TAKEN_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        msg = f"{path} is absent: this run took no repos; name the repos with --repo"
        raise RunDirError(msg) from None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        msg = f"{path} cannot be read: {exc}"
        raise RunDirError(msg) from exc
    repos = data.get("repos") if isinstance(data, dict) else None
    if not isinstance(repos, list) or not all(isinstance(repo, str) for repo in repos):
        msg = f"{path} does not list repos"
        raise RunDirError(msg)
    checked: tuple[str, ...] = tuple(repos)
    return checked


def give_up(
    *,
    task: str,
    repos: Sequence[str] | None,
    run: RunIdentity,
) -> tuple[str, ...]:
    """Give up *run*'s ownership for *task* of *repos* (default: the ``taken.json`` repos).

    Every named repo is checked before any is deleted: a repo held by another task
    raises :class:`ForeignOwnerError`, one bound to another run :class:`NotBoundError`,
    and an unreadable one :class:`GiveUpError`. A repo already unowned counts as given
    up. Each deletion is recorded in the history with the run as actor. Returns the
    repos given up.
    """
    names = _taken_repos(run) if repos is None else tuple(sorted(set(repos)))
    to_delete: list[tuple[str, str, OwnerRecord]] = []
    for repo in names:
        try:
            state = refs.read_owner(repo)
        except OwnerReadError as exc:
            msg = f"could not read {repo}'s ownership, so nothing was given up: {exc}"
            raise GiveUpError(msg) from exc
        if state.sha is None:
            continue
        record = state.record
        if record is None:
            msg = (
                f"{repo} is held but unreadable, so it cannot be shown to name {task}; "
                f"nothing was given up ({state.error})"
            )
            raise GiveUpError(msg)
        if record.task != task:
            msg = f"{repo} is held by {record.task}, not {task}; refusing to give it up"
            raise ForeignOwnerError(msg)
        if record.run != run:
            msg = (
                f"{repo} is bound to run {record.run.identity} on {record.run.host} "
                f"(token {record.run.token}), not this run; only that run gives it up, "
                "and vrg-repo-owner break is the human's escape hatch"
            )
            raise NotBoundError(msg)
        to_delete.append((repo, state.sha, record))
    failed: list[str] = []
    for repo, sha, record in to_delete:
        try:
            outcome = refs.delete_owner(repo, expected=sha)
        except OwnerWriteError as exc:
            failed.append(f"{repo} ({exc})")
            continue
        if outcome is refs.DeleteOutcome.NOT_APPLIED:
            failed.append(f"{repo} (its ref moved before the give-up)")
            continue
        try:
            _append(repo, "give-up", record, run.identity, utc_now())
        except OwnerWriteError as exc:
            failed.append(f"{repo}: given up, but its history entry failed ({exc})")
    if failed:
        msg = "could not give up: " + "; ".join(failed)
        raise GiveUpError(msg)
    return names
