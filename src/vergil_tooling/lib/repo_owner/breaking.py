"""Breaking a repo's ownership, the human's escape hatch (spec §5.2, epic .github#1818).

:func:`break_owner` is behind ``vrg-repo-owner break``, which refuses every agent identity and agent
signal before anything is read. It reads the ownership ref, records a ``break`` history entry with
the old record's file text (parsed or not) and the reason, comments on the owning task when the
record parses, then deletes the ref by compare-and-swap. It records first, so a break never lands
unrecorded.

A delete that does not apply, by a compare-and-swap mismatch, a ref already absent or any other
failure (a transport error included), deletes nothing: the ref is re-read, a ``break-not-applied``
entry records what is there now, a follow-up comment on the task says the break did not apply, and
:class:`BreakNotAppliedError` is raised. If that entry or that comment cannot be written,
:class:`BreakError` names the ref as still held. An unreadable ref is broken like any other, with no
comment.
"""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING, NoReturn

from vergil_tooling.lib import github
from vergil_tooling.lib.process_errors import error_text
from vergil_tooling.lib.repo_owner import history, refs
from vergil_tooling.lib.repo_owner.model import RepoOwnerError
from vergil_tooling.lib.repo_owner.run import utc_now

if TYPE_CHECKING:
    from vergil_tooling.lib.repo_owner.refs import OwnerState

__all__ = ["BreakError", "BreakNotAppliedError", "break_owner"]

# Every way posting a comment can fail: a gh failure, no App installation or
# token, and gh not runnable.
_GH_ERRORS = (
    subprocess.CalledProcessError,
    OSError,
    RuntimeError,
    github.AppAuthError,
    github.NoInstallationError,
)


class BreakError(RepoOwnerError):
    """A break could not be done or recorded; the message names what failed."""


class BreakNotAppliedError(BreakError):
    """A break deleted nothing: its delete did not apply, and that is recorded."""


def _comment(task: str, body: str) -> None:
    """Post *body* on *task*, ``<owner>/<repo>#<n>``; :class:`BreakError` on any failure."""
    repo, _hash, number = task.rpartition("#")
    try:
        with github.target_org(repo.split("/", 1)[0]):
            github.run(
                "issue",
                "comment",
                number,
                "--repo",
                repo,
                "--body",
                body,
                echo=False,
            )
    except _GH_ERRORS as exc:
        msg = f"commenting on the task {task} failed: {error_text(exc)}"
        raise BreakError(msg) from exc


def _append(repo: str, action: history.Action, *, record: str, actor: str, reason: str) -> None:
    try:
        history.append(
            repo,
            action=action,
            record=record,
            actor=actor,
            at=utc_now(),
            reason=reason,
        )
    except RepoOwnerError as exc:
        msg = f"recording the {action} in {refs.HISTORY_REF} failed: {exc}"
        raise BreakError(msg) from exc


def _now(repo: str) -> tuple[str, str]:
    """What is held on *repo* now: the text to record, and how to say it in words."""
    try:
        state = refs.read_owner(repo)
    except RepoOwnerError as exc:
        failure = f"the re-read of {refs.OWNER_REF} failed: {exc}"
        return failure, failure
    if state.sha is None:
        absent = f"{refs.OWNER_REF} is absent"
        return absent, absent
    if state.record is None:
        return state.error, state.error
    rec = state.record
    held = (
        f"held by epic {rec.epic}, task {rec.task}, run {rec.run.identity} on {rec.run.host}"
        f" (token {rec.run.token})"
    )
    return state.text, held


def _still_held(repo: str, *, written: str, detail: str, cause: BaseException) -> NoReturn:
    """Raise :class:`BreakError` naming the ownership ref of *repo* as still held."""
    msg = f"{refs.OWNER_REF} on {repo} is still held: {detail}; {written}"
    raise BreakError(msg) from cause


def _written(task: str, *, commented: bool) -> str:
    """What the break has already written, for an error that leaves the ref held."""
    if not commented:
        return "the `break` history entry is already written"
    return f"the `break` history entry and its comment on {task} are already written"


def _not_applied(
    repo: str,
    state: OwnerState,
    *,
    actor: str,
    reason: str,
    why: str,
    commented: bool,
    cause: BaseException | None,
) -> NoReturn:
    """Record that the delete of *repo*'s ownership did not apply, then raise BreakNotAppliedError.

    *state* is the ownership as the break read it; its task, when it parsed, gets the follow-up
    comment. *commented* says whether the break's own comment was posted.
    """
    record, now = _now(repo)
    task = state.record.task if state.record is not None else ""
    try:
        _append(
            repo,
            "break-not-applied",
            record=record,
            actor=actor,
            reason=f"{reason}; the break did not apply: {why}",
        )
    except BreakError as exc:
        _still_held(
            repo,
            written=_written(task, commented=commented),
            detail=f"recording the break-not-applied entry failed: {exc}",
            cause=exc,
        )
    if task:
        try:
            _comment(
                task,
                f"vergil: the break of the ownership of {repo} by {actor} did not apply: {why}."
                f" Nothing was deleted. What is there now: {now}. The attempt is recorded in"
                f" `{refs.HISTORY_REF}`.",
            )
        except BreakError as exc:
            _still_held(
                repo,
                written=(
                    f"{_written(task, commented=commented)}, and the break-not-applied entry is"
                    f" written; the follow-up comment on {task} was not posted"
                ),
                detail=f"the follow-up comment on {task} failed: {exc}",
                cause=exc,
            )
    msg = f"the break of {repo} did not apply: {why}. Nothing was deleted; {now}"
    raise BreakNotAppliedError(msg) from cause


def break_owner(repo: str, *, reason: str, actor: str) -> None:
    """Break *repo*'s ownership as *actor*, for *reason*: record it, comment, delete it.

    Human only: the caller (``vrg-repo-owner break``) refuses every agent identity and agent signal.
    Raises :class:`BreakError` for an empty *reason*, for no ownership being held (nothing is
    written), and when recording the break fails (nothing is deleted). A failed first read of the
    ref raises :class:`~vergil_tooling.lib.repo_owner.model.OwnerReadError` with nothing written.
    A delete that does not apply raises :class:`BreakNotAppliedError`, see the module docstring.
    """
    reason = reason.strip()
    if not reason:
        msg = "a break needs a non-empty reason"
        raise BreakError(msg)
    state = refs.read_owner(repo)
    if state.sha is None:
        msg = f"no ownership of {repo} is held: there is nothing to break"
        raise BreakError(msg)
    entry_reason = reason
    if state.record is None:
        entry_reason = f"{reason} (the record was unreadable: {state.error})"
    _append(repo, "break", record=state.text, actor=actor, reason=entry_reason)
    # From here on the history says the ownership is being broken, so every way the delete can
    # fail to land is recorded as a break-not-applied entry before it raises.
    commented = False
    if state.record is not None:
        task = state.record.task
        try:
            _comment(task, f"Ownership of {repo} broken by {actor}: {reason}")
        except BreakError as exc:
            _not_applied(
                repo,
                state,
                actor=actor,
                reason=reason,
                why=str(exc),
                commented=False,
                cause=exc,
            )
        commented = True
    try:
        outcome = refs.delete_owner(repo, expected=state.sha)
    except RepoOwnerError as exc:
        _not_applied(
            repo,
            state,
            actor=actor,
            reason=reason,
            why=f"the delete failed: {exc}",
            commented=commented,
            cause=exc,
        )
    if outcome is refs.DeleteOutcome.DELETED:
        return
    # An absent ref is not a break that landed: the break deleted nothing, so it is recorded too.
    if outcome is refs.DeleteOutcome.ABSENT:
        why = "the ref was already absent at the delete"
    else:
        why = "the ref moved before the delete (a compare-and-swap mismatch)"
    _not_applied(
        repo,
        state,
        actor=actor,
        reason=reason,
        why=why,
        commented=commented,
        cause=None,
    )
