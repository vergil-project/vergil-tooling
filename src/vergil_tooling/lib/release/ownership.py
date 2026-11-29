"""The repo-ownership check a release runs before it takes the release lock.

Spec §5.3 of epic vergil-project/.github#1818. ``vrg-release`` checks the
ownership refs (:mod:`vergil_tooling.lib.repo_owner.refs`) and never takes or
gives them up. With ``--epic`` and ``--task`` the release runs only when the
record names that epic and task; without them, only when the repo is unowned.
An ownership ref that cannot be read refuses either way.
"""

from __future__ import annotations

from vergil_tooling.lib.release.context import ReleaseError
from vergil_tooling.lib.repo_owner.model import OwnerReadError
from vergil_tooling.lib.repo_owner.refs import OWNER_REF, OwnerState, read_owner

_RECONCILE = (
    "Reconcile with the owner first: run `vrg-repo-owner status` to see the owner, then "
    "contact the owner or wait until it gives the repo up."
)


class OwnershipRefusedError(ReleaseError):
    """The release is refused because of the repo's ownership ref."""


def _refuse(repo: str, message: str) -> OwnershipRefusedError:
    return OwnershipRefusedError(
        phase="preflight",
        command=f"check {OWNER_REF} on {repo}",
        message=f"{message} {_RECONCILE}",
    )


def check(repo: str, *, epic: str | None, task: str | None) -> None:
    """Refuse the release unless *repo*'s ownership lets it run for *epic* and *task*.

    *epic* and *task* are given together or not at all; a release given only one
    is a programming error. Nothing is written: only the ownership ref is read.
    """
    if (epic is None) != (task is None):
        msg = "check needs epic and task together, or neither"
        raise ValueError(msg)
    try:
        state = read_owner(repo)
    except OwnerReadError as exc:
        raise _refuse(
            repo,
            f"Could not tell whether {repo} is owned, so nothing was released: {exc}.",
        ) from exc
    if state.held and state.record is None:
        raise _refuse(
            repo,
            f"{repo} is held, but its ownership record is unreadable, so nothing was "
            f"released: {state.error}.",
        )
    if epic is None or task is None:
        _check_unowned(repo, state)
        return
    _check_epic_task(repo, state, epic=epic, task=task)


def _check_unowned(repo: str, state: OwnerState) -> None:
    if state.record is None:
        return
    rec = state.record
    raise _refuse(
        repo,
        f"{repo} is owned by epic {rec.epic} task {rec.task}, so a release with neither "
        "--epic nor --task is refused.",
    )


def _check_epic_task(repo: str, state: OwnerState, *, epic: str, task: str) -> None:
    if state.record is None:
        raise _refuse(
            repo,
            f"{repo} is not owned, so no coordinated release task holds it: the release "
            f"for epic {epic} task {task} is refused.",
        )
    rec = state.record
    if rec.epic == epic and rec.task == task:
        return
    raise _refuse(
        repo,
        f"{repo} is owned by epic {rec.epic} task {rec.task}, not by the epic {epic} task "
        f"{task} this release was given, so it is refused.",
    )
