"""The release lock's disarm and re-arm sweeps.

Spec §5.1, §5.3 (steps 1.3, 1.4 and 2.2) and §5.4 of epic
vergil-project/.github#1664. A release that has written the lock quiesces
``develop`` with :func:`quiesce`, and in its ``rearm`` stage, while it still
holds the lock and before its ``unlock`` stage, re-arms it with
:func:`rearm_all`, passing the lock's token as the holder's pass:

- :func:`wait_for_arming_refs` waits until every arming ref is gone,
  deleting one that has expired (the rule below).
- :func:`disarm_all` turns auto-merge off on every open PR into ``develop``
  and confirms each is off. It is the only code that turns auto-merge off
  (spec §5.1); ``tests/vergil_tooling/test_one_pr_path_guard.py`` holds every
  other module to that.
- :func:`quiesce` is the full sequence: the wait, the disarm sweep, a second
  disarm sweep if the wait deleted any arming ref, then a final check that
  lists the arming refs and every open PR's auto-merge state once more and
  disarms any PR found armed.
- :func:`rearm_all` offers every open, non-draft PR into ``develop`` with
  auto-merge off to the one PR path (:func:`pr_path.arm`), which works out
  each PR's merge method itself, so the sweep needs no record of what a
  disarm turned off. It is idempotent: a re-run offers only the PRs still
  unarmed. A ``refused`` or ``held`` arm is reported, never raised; so is a
  collision with another caller arming the same PR (an agent's watch
  re-arming its own PR the moment the lock is gone): the sweep reads the
  PR's auto-merge state and counts it as armed or merged, or reports it
  refused with the collision as its reason. A PR whose base branch moved
  through every retry of the path is not retried by the path again, but the
  sweep gives it a bounded second pass (:data:`REARM_SECOND_PASS_ATTEMPTS`
  rounds, :data:`REARM_SECOND_PASS_DELAY_SECS` apart); one still moved after
  that is reported refused with the exact ``vrg-finalize-pr`` command that
  re-arms it, and no unattended job arms it.

Drafts cannot be auto-merged, so the re-arm sweep skips them; the disarm
sweep lists them too and finds nothing to turn off. Every failed GitHub
call, ref read or ref write raises :class:`SweepError`, naming what failed
(spec §6): a failure is never read as "nothing armed" or "nothing to wait
for". Every read is ``gh``'s JSON (``--json``, GraphQL), and a write is
judged by reading the PR's state back, never by the text of an error.

The release-side arming-ref expiry rule
---------------------------------------

The arming side of the gate (:func:`pr_path.arm`) writes a PR's arming ref
by a create-only push, *then* reads the lock; the release writes the lock,
*then* runs :func:`wait_for_arming_refs`. A crashed arming side would block
every release, so an arming ref expires. The rule, and all of it, is here:

1. **Who.** Only a release that has written the lock runs the wait, and it
   waits on every arming ref, whoever wrote it, with no trusted-author
   check (§5.10).
2. **The clock.** Expiry is measured from the wait's own first sighting of
   a ref's current value, never from a time the ref carries. Any change of
   the value (the arming side's renewal; each write carries a fresh nonce)
   restarts it, as does a ref that goes and comes back. A value is expired
   only once this call has seen it unchanged for :data:`ARMING_EXPIRY_SECS`.
   Each call starts its own clock: nothing is carried over from an earlier
   wait.
3. **The delete.** An expired value is deleted only by compare-and-swap
   against that value (:func:`arming.delete`). A mismatch (it changed
   between the listing and the delete) deletes nothing, and the new value
   is measured afresh.
4. **The bound.** The whole wait is bounded by
   :data:`ARMING_WAIT_BOUND_SECS`; past it the wait raises
   :class:`SweepError`, naming the refs still there.
5. **After a delete.** :func:`quiesce` runs the disarm sweep again, then the
   final check, before it returns.

Why this keeps the race closed (the **quiesce guarantee**: when
:func:`quiesce` returns, no PR into ``develop`` is armed, and none can be
armed by a call that started before the lock was written). The arming side
renews its ref by compare-and-swap immediately before the arm call, aborts
if the ref is gone, and bounds the arm call, retries included, by
:data:`ARM_CALL_BOUND_SECS`, well below the expiry. So the value the release
deletes is either one written before the renewal, whose renewal then fails
and arms nothing, or the renewed value, seen unchanged for the full expiry
from a sighting no earlier than the renewal: the arm call has ended by the
time it is deleted, and the second disarm sweep, which runs after the
delete, turns off whatever it armed. An arming ref that appears after the
wait has seen none was written after the lock, so its caller reads the lock
as held and arms nothing; the final check reports any it sees
(:attr:`QuiesceResult.arming_at_check`) and disarms any PR armed all the
same.

Anything else that deletes an arming ref must keep that guarantee: it must
never delete, while a lock is held, a ref whose value this rule has not
expired, and never delete a value whose arm call could still land unseen by
the quiesce's disarm sweeps.

The arming side's take-over of a stale ref
------------------------------------------

Outside a release nothing runs the wait, so a ref left by a crashed arming
side, or by an arm call stopped at its bound, would make every later arm of
that PR collide. :func:`pr_path.arm` therefore takes such a ref over itself,
under the same rule measured on its own clock: after a create collision it
reads the PR and the ref on each poll, and only a value it has seen
unchanged for :data:`ARMING_EXPIRY_SECS`, with the PR open and unarmed at
every poll, is stale. It then reads the lock, and only with the lock free
replaces the value by compare-and-swap against it (:func:`arming.renew`),
then goes on through the handshake (read the lock, renew, arm) as if it had
created the ref. With the lock held it replaces nothing and reports the PR
``held``: the ref is this wait's to expire. This keeps the guarantee:

- The value it replaces is either one written before its writer's renewal,
  whose renewal then fails and arms nothing, or a renewed value unchanged
  for the full expiry, whose arm call (bounded by
  :data:`ARM_CALL_BOUND_SECS`) ended before the replacement.
- A release that takes the lock between that lock read and the replacement
  sees the replacing value as a new one and measures it afresh, and the
  replacing caller's handshake runs as for a ref it created: it reads the
  lock after its write, so at least one side sees the other. The release's
  disarm sweeps run after its wait, so after the replacement, and see
  whatever the replaced value's ended call armed.
"""

from __future__ import annotations

import subprocess
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from vergil_tooling.lib import github, pr_path
from vergil_tooling.lib.process_errors import error_text
from vergil_tooling.lib.release_lock import arming, status
from vergil_tooling.lib.release_lock.model import (
    ARMING_EXPIRY_SECS,
    ARMING_POLL_SECS,
    ARMING_WAIT_BOUND_SECS,
    REARM_SECOND_PASS_ATTEMPTS,
    REARM_SECOND_PASS_DELAY_SECS,
    ReleaseLockError,
    rearm_command,
)

if TYPE_CHECKING:
    from collections.abc import Callable

__all__ = [
    "QuiesceResult",
    "RearmResult",
    "RearmSweepError",
    "SweepError",
    "disarm_all",
    "quiesce",
    "rearm_all",
    "wait_for_arming_refs",
]

_OPEN = "OPEN"
_ENDED = ("MERGED", "CLOSED")

_DISABLE_AUTO_MERGE_MUTATION = """
mutation($id: ID!) {
  disablePullRequestAutoMerge(input: {pullRequestId: $id}) {
    pullRequest { number }
  }
}
"""

# Every way a gh read or GraphQL call can fail: a gh failure, a response
# that does not parse (or a GraphQL error), no App installation or token,
# and gh not runnable.
_GH_ERRORS = (
    subprocess.CalledProcessError,
    ValueError,
    OSError,
    RuntimeError,
    github.AppAuthError,
    github.NoInstallationError,
)


class SweepError(ReleaseLockError):
    """A step of a sweep could not be completed; the message names what failed."""


@dataclass(frozen=True)
class RearmResult:
    """What :func:`rearm_all` did with each PR it offered to the one PR path.

    *refused* pairs each refused PR with the reason; a collision with
    another caller that left the PR unarmed is one.
    """

    armed: list[str]
    merged: list[str]
    held: list[str]
    refused: list[tuple[str, str]]


class RearmSweepError(SweepError):
    """The re-arm sweep could not offer some PRs; it offered every other one first.

    *result* is what the sweep did with the rest, and *failed* pairs each PR
    it could not offer with the error.
    """

    def __init__(self, result: RearmResult, failed: list[tuple[str, str]]) -> None:
        self.result = result
        self.failed = failed
        lines = "; ".join(f"{url}: {error}" for url, error in failed)
        super().__init__(f"the re-arm sweep could not offer {len(failed)} PR(s): {lines}")


@dataclass(frozen=True)
class QuiesceResult:
    """What :func:`quiesce` did.

    *expired*: the PRs whose arming refs the wait deleted as expired.
    *disarmed*: the PRs the disarm sweeps turned off (the second sweep's
    included). *late*: the PRs the final check found armed and turned off.
    *arming_at_check*: the arming refs the final check listed, each written
    after the lock, whose caller reads the lock as held.
    """

    expired: tuple[int, ...]
    disarmed: tuple[str, ...]
    late: tuple[str, ...]
    arming_at_check: tuple[int, ...]


def _list_arming(repo: str) -> dict[int, str]:
    try:
        return arming.list_arming(repo)
    except ReleaseLockError as exc:
        msg = f"listing the arming refs of {repo} failed: {exc}"
        raise SweepError(msg) from exc


def _ref_names(refs: dict[int, str]) -> str:
    return ", ".join(f"{arming.arming_ref(pr)} ({sha[:12]})" for pr, sha in sorted(refs.items()))


def wait_for_arming_refs(
    repo: str,
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> list[int]:
    """Wait until every arming ref of *repo* is gone, deleting each that expires.

    The release-side expiry rule is in the module docstring: a value seen
    unchanged by this call for :data:`ARMING_EXPIRY_SECS` is deleted by
    compare-and-swap. Returns the PRs whose arming refs it deleted, in the
    order deleted. Past :data:`ARMING_WAIT_BOUND_SECS` it raises
    :class:`SweepError` naming the refs still there; a failed listing or
    delete raises it too.
    """
    start = clock()
    first_seen: dict[int, tuple[str, float]] = {}
    deleted: list[int] = []
    while True:
        listed = _list_arming(repo)
        if not listed:
            return deleted
        now = clock()
        seen: dict[int, tuple[str, float]] = {}
        for pr, sha in listed.items():
            earlier = first_seen.get(pr)
            if earlier is not None and earlier[0] == sha:
                seen[pr] = earlier
            else:
                seen[pr] = (sha, now)
                print(f"waiting on {arming.arming_ref(pr)} ({sha[:12]}) to clear")
        first_seen = seen
        remaining: dict[int, str] = {}
        for pr, (sha, since) in sorted(first_seen.items()):
            if now - since >= ARMING_EXPIRY_SECS and _delete_expired(repo, pr, sha):
                deleted.append(pr)
                continue
            remaining[pr] = sha
        for pr in deleted:
            first_seen.pop(pr, None)
        if not remaining:
            continue
        elapsed = now - start
        if elapsed >= ARMING_WAIT_BOUND_SECS:
            msg = (
                f"the arming refs of {repo} did not clear within {ARMING_WAIT_BOUND_SECS}s: "
                f"{_ref_names(remaining)}"
            )
            raise SweepError(msg)
        sleep(min(ARMING_POLL_SECS, ARMING_WAIT_BOUND_SECS - elapsed))


def _delete_expired(repo: str, pr: int, sha: str) -> bool:
    """Delete PR *pr*'s expired arming ref at *sha*: False when it changed meanwhile."""
    try:
        done = arming.delete(repo, pr, expected=sha)
    except ReleaseLockError as exc:
        msg = f"deleting the expired arming ref of #{pr} ({arming.arming_ref(pr)}) failed: {exc}"
        raise SweepError(msg) from exc
    if done:
        print(f"deleted {arming.arming_ref(pr)} ({sha[:12]}): unchanged for {ARMING_EXPIRY_SECS}s")
    return done


def _develop_prs(repo: str) -> list[dict[str, object]]:
    try:
        return status.develop_prs(repo)
    except ReleaseLockError as exc:
        raise SweepError(str(exc)) from exc


def _pr_view(url: str, fields: str, step: str) -> dict[str, object]:
    try:
        data = github.read_json("pr", "view", url, "--json", fields)
    except _GH_ERRORS as exc:
        msg = f"{url}: {step} failed: {error_text(exc)}"
        raise SweepError(msg) from exc
    if not isinstance(data, dict):
        msg = f"{url}: {step}: gh pr view returned {data!r}"
        raise SweepError(msg)
    return data


def _disarm(url: str) -> bool:
    """Turn auto-merge off on *url* and confirm it: False when the PR ended meanwhile."""
    node_id = _pr_view(url, "id", "reading the PR's node ID").get("id")
    if not isinstance(node_id, str) or not node_id:
        msg = f"{url}: turning auto-merge off: the PR has no node ID"
        raise SweepError(msg)
    failure = ""
    try:
        github.graphql(_DISABLE_AUTO_MERGE_MUTATION, id=node_id)
    except _GH_ERRORS as exc:
        failure = error_text(exc)
    # The mutation is retried on a transient error, so an attempt that landed
    # with its response lost can be followed by one that fails: the PR read
    # back is the judge, never the error's text.
    data = _pr_view(url, "state,autoMergeRequest", "reading auto-merge back")
    state, request = data.get("state"), data.get("autoMergeRequest")
    if state == _OPEN and request is None:
        if failure:
            print(f"{url}: turning auto-merge off returned an error, but it is off: {failure}")
        return True
    if state in _ENDED:
        print(f"{url}: it was {str(state).lower()} before auto-merge was turned off")
        return False
    if state != _OPEN:
        msg = f"{url}: turning auto-merge off: its state reads {state!r}"
        raise SweepError(msg)
    if failure:
        msg = f"{url}: turning auto-merge off failed: {failure}"
        raise SweepError(msg)
    msg = f"{url}: auto-merge is still on after turning it off (autoMergeRequest {request!r})"
    raise SweepError(msg)


def disarm_all(repo: str) -> list[str]:
    """Turn auto-merge off on every open PR into ``develop`` of *repo*, confirming each.

    Drafts are listed too: they cannot be armed, so there is nothing to turn
    off. Returns the PRs turned off; a PR that merged or closed before its
    disarm is not one. Any failure raises :class:`SweepError`.
    """
    disarmed: list[str] = []
    for item in _develop_prs(repo):
        if item["autoMergeRequest"] is None:
            continue
        url = str(item["url"])
        if _disarm(url):
            disarmed.append(url)
    return disarmed


def quiesce(
    repo: str,
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    on_disarm: Callable[[], None] | None = None,
) -> QuiesceResult:
    """Quiesce ``develop`` of *repo* for a release that has written the lock.

    :func:`wait_for_arming_refs`, then :func:`disarm_all`, then
    :func:`disarm_all` again if the wait deleted any arming ref, then the
    final check: the arming refs are listed once more, and every open PR's
    auto-merge state, any PR found armed being turned off. *clock* and
    *sleep* are the wait's. *on_disarm*, when given, is called once the wait
    is over and before the first disarm sweep, so the caller knows from then
    on that PRs may have been disarmed: the release's early-exit unlock path
    re-arms only then. Any failure raises :class:`SweepError`.
    """
    expired = wait_for_arming_refs(repo, clock=clock, sleep=sleep)
    if on_disarm is not None:
        on_disarm()
    disarmed = disarm_all(repo)
    if expired:
        disarmed += disarm_all(repo)
    at_check = _list_arming(repo)
    late = disarm_all(repo)
    return QuiesceResult(
        expired=tuple(expired),
        disarmed=tuple(disarmed),
        late=tuple(late),
        arming_at_check=tuple(sorted(at_check)),
    )


def _after_collision(url: str, collision: pr_path.ArmingCollisionError) -> tuple[str, str]:
    """Count a PR another caller was arming: ``(outcome, detail)`` from its auto-merge state."""
    data = _pr_view(url, "state,autoMergeRequest", "reading auto-merge after a collision")
    state, request = data.get("state"), data.get("autoMergeRequest")
    if state == "MERGED":
        return "merged", ""
    if state == _OPEN and request is not None:
        return "armed", ""
    return "refused", str(collision)


@dataclass
class _Offers:
    """The re-arm sweep's running tally, each PR's place kept in first-pass order.

    *refused* holds a PR refused for a moved base from the first pass on, with
    that reason, until a later pass settles it; *moved* holds the moved-base
    error text of each PR still pending.
    """

    armed: list[str] = field(default_factory=list)
    merged: list[str] = field(default_factory=list)
    held: list[str] = field(default_factory=list)
    refused: dict[str, str] = field(default_factory=dict)
    failed: list[tuple[str, str]] = field(default_factory=list)
    moved: dict[str, str] = field(default_factory=dict)


def _moved_reason(moved: str) -> str:
    return (
        "the base branch moved and GitHub refused the arm after its retries "
        f"({moved}); the PR is left open and unarmed"
    )


def _offer(url: str, holder_pass: str | None) -> tuple[str, str]:
    """Offer *url* to the one PR path: its ``(outcome, detail)``.

    The path's own errors propagate as it raises them, and a collision whose
    state read fails too raises :class:`SweepError` naming both.
    """
    try:
        offered = pr_path.arm(url, holder_pass=holder_pass)
    except pr_path.ArmingCollisionError as exc:
        try:
            return _after_collision(url, exc)
        except SweepError as read_exc:
            msg = f"{exc}; then {read_exc}"
            raise SweepError(msg) from read_exc
    return offered.outcome, offered.detail


def _settle(tally: _Offers, url: str, holder_pass: str | None) -> None:
    """Offer *url* once, and record what came of it in *tally*."""
    try:
        outcome, detail = _offer(url, holder_pass)
    except pr_path.BaseMovedError as exc:
        # Still moved: the PR stays pending, and keeps its first-pass place.
        tally.moved[url] = str(exc)
        tally.refused[url] = _moved_reason(str(exc))
        return
    except (pr_path.PRPathError, SweepError) as exc:
        tally.moved.pop(url, None)
        tally.refused.pop(url, None)
        tally.failed.append((url, str(exc)))
        return
    tally.moved.pop(url, None)
    lists = {"armed": tally.armed, "merged": tally.merged, "held": tally.held}
    if outcome in lists:
        tally.refused.pop(url, None)
        lists[outcome].append(url)
    else:
        # Assigning to an existing key keeps its first-pass place.
        tally.refused[url] = detail


def _second_pass(tally: _Offers, holder_pass: str | None, sleep: Callable[[float], None]) -> None:
    """Offer each PR still moved again, up to the bound, pausing before each round."""
    for _round in range(REARM_SECOND_PASS_ATTEMPTS):
        if not tally.moved:
            return
        sleep(REARM_SECOND_PASS_DELAY_SECS)
        for url in list(tally.moved):
            _settle(tally, url, holder_pass)


def rearm_all(
    repo: str,
    *,
    holder_pass: str | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> RearmResult:
    """Offer every open, non-draft PR into ``develop`` with auto-merge off to the one PR path.

    *holder_pass* is passed to :func:`pr_path.arm`. A ``refused`` or ``held``
    arm is reported, and so is a collision with another caller (see the
    module docstring). A PR that cannot be offered (a :class:`PRPathError`
    or a failed read) does not stop the sweep: every other PR is offered
    first, then :class:`RearmSweepError` names each failure and carries the
    result. A base branch that moved through every retry of the path
    (:class:`pr_path.BaseMovedError`) is not a failure: the sweep offers
    that PR again in a bounded second pass, :data:`REARM_SECOND_PASS_ATTEMPTS`
    rounds each preceded by a pause of :data:`REARM_SECOND_PASS_DELAY_SECS`
    through *sleep*. A PR still moved after the last round is reported as
    refused, with the moved base as its reason and :func:`rearm_command` as
    the command that re-arms it by hand. A failed listing raises
    :class:`SweepError`.
    """
    tally = _Offers()
    for item in _develop_prs(repo):
        if item["isDraft"] or item["autoMergeRequest"] is not None:
            continue
        _settle(tally, str(item["url"]), holder_pass)
    _second_pass(tally, holder_pass, sleep)
    for url, moved in tally.moved.items():
        tally.refused[url] = f"{_moved_reason(moved)}; the second pass did not arm it; " + (
            f"re-arm it with: {rearm_command(url)}"
        )
    result = RearmResult(
        armed=tally.armed,
        merged=tally.merged,
        held=tally.held,
        refused=list(tally.refused.items()),
    )
    if tally.failed:
        raise RearmSweepError(result, tally.failed)
    return result
