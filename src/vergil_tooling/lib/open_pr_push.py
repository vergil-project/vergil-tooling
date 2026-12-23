"""The checks around a push to an open PR's branch, shared by vrg-submit-pr --push and vrg-reword.

vrg-submit-pr --push and vrg-reword both push a branch's head to the branch of its open PR
into ``develop``, through the one PR path (:func:`vergil_tooling.lib.pr_path.push_to_open_pr`).
The two checks made around that push are here, so that the two tools cannot drift apart:

- the release lock on GitHub (:func:`check_release_lock`, vergil-tooling#5427): while a
  release holds the lock, nothing is pushed. A forge clone has no release lock, so a caller
  there does not make the check (releases are the human's on a forge);
- the PR's state read after the push (:func:`post_push_state`), which says whether the PR
  now waits for auto-merge, the human's merge, or a release holding its lock.

The rest of vrg-submit-pr --push is its own: its mode-flag refusals, and the rebase onto a
develop that moved while a held lock was waited for (both in ``bin/vrg_submit_pr.py``).
vrg-reword does not make those, for the reasons its ``_push_through_path`` gives.
"""

from __future__ import annotations

import subprocess
import sys
from typing import TYPE_CHECKING

from vergil_tooling.lib import forge_pr_flow, pr_path
from vergil_tooling.lib.forgejo.client import ForgejoError
from vergil_tooling.lib.process_errors import error_text
from vergil_tooling.lib.release_lock import refs as lock_refs
from vergil_tooling.lib.release_lock import status as lock_status
from vergil_tooling.lib.release_lock import submit_guard
from vergil_tooling.lib.release_lock.model import ReleaseLockError

if TYPE_CHECKING:
    from vergil_tooling.lib.release_lock.submit_guard import Wording

__all__ = [
    "check_release_lock",
    "describe_pr",
    "forge_read_failure",
    "post_push_state",
]


def check_release_lock(*, wait: bool, wording: Wording = submit_guard.SUBMIT_WORDING) -> bool:
    """Clear the release lock of origin's GitHub repository before a push to an open PR.

    Returns ``True`` when it waited for a held lock to clear, ``False`` when the lock was
    clear. Raises :class:`submit_guard.LockedByReleaseError` for a held lock the caller
    does not wait for, :class:`submit_guard.LockWaitTimedOutError` when a wait reaches its
    deadline, and :class:`submit_guard.LockGuardError` when origin cannot be read or does
    not name a GitHub repository, or the lock cannot be read or judged. Each message is
    complete, names the tool from *wording*, and says nothing was pushed.

    The caller skips this on a forge clone, which has no release lock.
    """
    try:
        repo = lock_status.origin_repo()
    except (subprocess.CalledProcessError, OSError) as exc:
        msg = (
            f"{wording.tool}: cannot read origin's URL, so the repository's release lock "
            f"cannot be checked: {error_text(exc)}; {wording.outcome}."
        )
        raise submit_guard.LockGuardError(msg) from exc
    if repo is None:
        msg = (
            f"{wording.tool}: origin does not name a GitHub repository, so the repository's "
            f"release lock cannot be checked; {wording.outcome}."
        )
        raise submit_guard.LockGuardError(msg)
    return submit_guard.clear(repo, wait=wait, wording=wording)


def describe_pr(pr_url: str) -> str:
    """The PR's state as read now: its forge status on a forge, else :func:`pr_path.describe_state`.

    A failed forge read raises, naming what failed, as the forge read does.
    """
    if not forge_pr_flow.on_forge():
        return pr_path.describe_state(pr_url)
    _repo, pull = forge_pr_flow.read_pull(pr_url)
    return pull.status


def forge_read_failure(exc: BaseException) -> str:
    """What a failed forge read says, without the forge's own message.

    A :class:`ForgejoError`'s message is the forge's error text, or the raw response body
    when that body is not JSON, so it can carry issue or comment text. Only its type, method,
    API path and HTTP status are shown; status 0 means no HTTP response came back. A
    :class:`ForgeCredentialError` names a token file's path, never the token, and a
    :class:`ForgeFlowError` names the PR it was given, so both are shown whole.
    """
    if isinstance(exc, ForgejoError):
        where = "no HTTP response" if exc.status == 0 else f"HTTP {exc.status}"
        return (
            f"{type(exc).__name__}: {exc.method} {exc.path} ({where}); "
            "the forge's message is not shown, as it can carry response content"
        )
    return f"{type(exc).__name__}: {exc}"


def post_push_state(pr_url: str, *, prefix: str) -> str:
    """The PR's state as read now; with auto-merge off, the release holding its lock.

    On a forge the state is read from the forge and the PR waits for the human's merge: a
    forge has no auto-merge and no release lock. The push has happened by now, so a failed
    forge read is not raised: it is named on stderr, behind *prefix* (the calling tool's
    name), and the state line says the state was not read. Every GitHub state is read
    through :func:`pr_path.describe_state`, never assumed.
    """
    if forge_pr_flow.on_forge():
        try:
            state = describe_pr(pr_url)
        except forge_pr_flow.FORGE_READ_ERRORS as exc:
            print(
                f"{prefix}: the state of {pr_url} could not be read from the forge "
                f"after the push: {forge_read_failure(exc)}",
                file=sys.stderr,
            )
            return (
                "not read (see the error above); there is no auto-merge on the forge, so it "
                "waits for the human's merge"
            )
        return f"{state}; there is no auto-merge on the forge, so it waits for the human's merge"
    text = pr_path.describe_state(pr_url)
    if text.endswith("auto-merge off"):
        return text + _hold_note()
    return text


def _hold_note() -> str:
    """What the release lock says about a PR open with auto-merge off (vergil-tooling#5446).

    Names the release holding the lock. When the lock cannot be read, or no
    release holds it, says so: the failure is named, never dropped.
    """
    try:
        repo = lock_status.origin_repo()
    except (subprocess.CalledProcessError, OSError) as exc:
        return f" (the release lock could not be read: {error_text(exc)})"
    if repo is None:
        return " (the release lock could not be read: origin names no GitHub repository)"
    try:
        state = lock_refs.read_lock(repo)
    except ReleaseLockError as exc:
        return f" (the release lock could not be read: {error_text(exc)})"
    if not state.held:
        return " (no release holds the lock)"
    if state.record is None:
        return f" (the release lock is held but its record is unreadable: {state.error})"
    return f" (held for release {state.record.version})"
