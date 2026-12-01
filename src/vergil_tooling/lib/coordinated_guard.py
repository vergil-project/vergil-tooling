"""The submit guard for coordinated release members: a PR is opened only while its repo is owned.

Epic vergil-project/.github#1818, spec §5.5 ("Submission is guarded in the tooling"). A task
that carries a ``Coordinated release:`` line is a member of a coordinated release task's group,
and its PR may ship only while that task holds the repo's ownership record
(:mod:`vergil_tooling.lib.repo_owner`). :func:`check` reads every issue a PR closes through the
trust layer (:func:`coordinated_release.line_of`). An issue with no line is not a member and is
not read against ownership at all. Two members naming different coordinated release tasks are
refused, and so is a member whose repo is unowned, owned by another task, or whose ownership
cannot be read. Every read that fails raises and is never taken as a pass: a failed read of a
line fails closed, as :mod:`coordinated_release` does.

:class:`OutsideWindowError` is the one refusal this module raises. The read failures
(:class:`~vergil_tooling.lib.trust.TrustReadError`,
:class:`~vergil_tooling.lib.trust.UntrustedContentError`,
:class:`~vergil_tooling.lib.coordinated_release.GroupError` and
:class:`~vergil_tooling.lib.github.GitHubAPIError`) propagate unchanged for the caller to
translate.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from vergil_tooling.lib import coordinated_release
from vergil_tooling.lib.repo_owner import refs as owner_refs
from vergil_tooling.lib.repo_owner.model import OwnerReadError

if TYPE_CHECKING:
    from collections.abc import Sequence


class OutsideWindowError(Exception):
    """A coordinated release member the PR may not ship: its repo is not owned by its task.

    Its message names the repo, every member with its coordinated release task, and why the
    refusal stands (the repo's current owner, or that it is unowned or unreadable).
    """


def _members(issues: Sequence[str]) -> dict[str, str]:
    """Each distinct issue in *issues* that carries a line, mapped to the task that line names."""
    members: dict[str, str] = {}
    for issue in dict.fromkeys(issues):
        line = coordinated_release.line_of(issue)
        if line is not None:
            members[issue] = coordinated_release.target_of(line)
    return members


def _refusal(repo: str, members: dict[str, str], reason: str) -> OutsideWindowError:
    named = ", ".join(
        f"{issue} (coordinated release task {task})" for issue, task in members.items()
    )
    msg = (
        f"{repo}: {named} cannot be submitted, because {reason}. A coordinated release member"
        " is submitted only while its coordinated release task owns the repo"
    )
    return OutsideWindowError(msg)


def _owner_reason(repo: str, task: str) -> str | None:
    """Why *repo*'s owner is not *task*, ``None`` when *task* owns *repo*.

    An ownership that cannot be read raises :class:`OwnerReadError` to the caller, which
    translates it; a ref that is present but unreadable is refused here with its error.
    """
    state = owner_refs.read_owner(repo)
    if not state.held:
        return "it is unowned"
    if state.record is None:
        return f"its ownership is unreadable ({state.error})"
    if state.record.task.casefold() != task.casefold():
        return f"it is owned by {state.record.task}"
    return None


def check(repo: str, issues: Sequence[str]) -> None:
    """Refuse a PR into *repo* that closes *issues* when a coordinated member may not ship.

    *issues* are the ``owner/repo#N`` refs the PR closes. Each is read for its
    ``Coordinated release:`` line. With no member, this returns without reading ownership. A
    member names its task, and two members naming different tasks (compared casefolded) are
    refused. Otherwise *repo*'s ownership must name that task, else
    :class:`OutsideWindowError` names why. A read that fails raises through unchanged.
    """
    members = _members(issues)
    if not members:
        return
    tasks = {task.casefold() for task in members.values()}
    if len(tasks) > 1:
        named = ", ".join(
            f"{issue} (coordinated release task {task})" for issue, task in members.items()
        )
        msg = (
            f"{repo}: the coordinated release members name different tasks ({named}); a PR"
            " may close members of one coordinated release task only"
        )
        raise OutsideWindowError(msg)
    task = next(iter(members.values()))
    try:
        reason = _owner_reason(repo, task)
    except OwnerReadError as exc:
        raise _refusal(repo, members, f"its ownership cannot be read ({exc})") from exc
    if reason is not None:
        raise _refusal(repo, members, reason)
