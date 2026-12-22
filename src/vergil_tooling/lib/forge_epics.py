"""Epic membership and parentage on the local forge (epic vergil-project/.github#2172, spec §7.11).

On GitHub an epic's children are its sub-issues. On the forge, membership is an
issue dependency (spec §7.2): the epic *depends on* each of its tasks, and a
blocked task depends on its blocker. The two are told apart by the dependent
issue's labels: an issue that carries ``epic`` or ``archive`` holds members, and
any other issue's dependencies are its blockers.

This module is the least that lets ``vrg-epic-audit --epic``, ``vrg-epic-parent``
and :func:`epics.task_epic` run in a clone whose ``origin`` is on the forge
(:func:`trust.on_forge`). It reads the forge's dependency links and nothing else.
There are no continuation epics and no proxy epics on the forge: an epic that
carries either label is refused, never read as if it were plain. The epic
rollup and the daily sweep are not rebuilt.

Every failed read raises :class:`ForgeEpicError`, which names the issue; a
partial answer is never given.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

from vergil_tooling.lib import coordinated_release, epic_audit, epics, forge_access, git, trust
from vergil_tooling.lib.forgejo import issues as forge_issues
from vergil_tooling.lib.forgejo.client import ForgeCredentialError, ForgejoError, forge_client

if TYPE_CHECKING:
    from collections.abc import Callable

    from vergil_tooling.lib.forgejo.client import ForgejoClient
    from vergil_tooling.lib.issue_ref import IssueRef

#: What a forge read raises: the client's own errors, and a row the forge reshaped.
_READ_ERRORS = (ForgejoError, ForgeCredentialError, TypeError, ValueError, KeyError, OSError)

_EPIC = "epic"
_HOLDS_MEMBERS = frozenset({_EPIC, epics.ARCHIVE_KIND})


class ForgeEpicError(RuntimeError):
    """A forge epic read failed, or met a shape the forge path does not support."""


def _read[T](what: str, read: Callable[[ForgejoClient], T]) -> T:
    """``read(client)``; a failed forge read raises :class:`ForgeEpicError` naming *what*."""
    try:
        return read(forge_client())
    except _READ_ERRORS as exc:
        detail = str(exc).strip() or type(exc).__name__
        raise ForgeEpicError(f"the forge read of {what} failed: {detail[:200]}") from None


def current_repo() -> str:
    """The ``owner/repo`` the current directory's forge ``origin`` names.

    The origin URL is never echoed: it can carry credentials.
    """
    forge = forge_access.configured_forge_origin()
    try:
        url = git.remote_url("origin", Path.cwd())
    except subprocess.CalledProcessError:
        url = ""
    repo = None if forge is None else forge_access.forge_repo(url, forge)
    if repo is None:
        raise ForgeEpicError("this clone's origin names no single repository on the forge")
    return repo


def _state(issue: forge_issues.ForgeIssue) -> str:
    """The issue's ``OPEN`` or ``CLOSED`` state, as GitHub spells it; anything else raises."""
    states = {"open": "OPEN", "closed": "CLOSED"}
    if issue.state not in states:
        raise ForgeEpicError(f"the forge gave {issue.ref.slug} the state {issue.state!r}")
    return states[issue.state]


def _refuse_unsupported(ref: IssueRef, labels: frozenset[str]) -> None:
    """Raise for a continuation or proxy epic: neither exists on the forge."""
    for label in (epics.CONTINUATION_LABEL, epics.PROXY_LABEL):
        if label in labels:
            raise ForgeEpicError(
                f"{ref.slug} carries the {label!r} label; the forge has no continuation or "
                "proxy epics, so its members cannot be read"
            )


def resolve_epic_ref(ref: str, *, repo: str) -> IssueRef:
    """The epic *ref* names (a bare ``#N`` is in *repo*), which must carry the ``epic`` label.

    No sentinel is accepted: nothing is created. A continuation or proxy epic
    is refused (:func:`_refuse_unsupported`).
    """
    epic = epics.parse_issue_ref(ref, default_repo=repo)
    issue = _read(epic.slug, lambda c: forge_issues.get_issue(c, epic))
    if _EPIC not in issue.labels:
        raise ValueError(f"{epic.slug} is not an epic (missing the 'epic' label)")
    _refuse_unsupported(epic, issue.labels)
    return epic


def issue_state(ref: IssueRef) -> str:
    """*ref*'s ``OPEN`` or ``CLOSED`` state on the forge, as GitHub spells it.

    A failed read, or a state the forge does not give, raises :class:`ForgeEpicError`.
    """
    return _read(ref.slug, lambda c: _state(forge_issues.get_issue(c, ref)))


def _is_open(c: ForgejoClient, ref: IssueRef) -> bool:
    return _state(forge_issues.get_issue(c, ref)) == "OPEN"


def _open_blockers(c: ForgejoClient, child: IssueRef) -> tuple[IssueRef, ...]:
    """The issues *child* depends on that are still open, sorted by ref."""
    blockers = [b for b in forge_issues.dependencies(c, child) if _is_open(c, b)]
    return tuple(sorted(blockers, key=lambda r: (r.owner, r.repo, r.number)))


def _no_coordinated_release(ref: IssueRef) -> None:
    """Raise when open task *ref* holds a ``Coordinated release:`` line.

    The body is read through the trust layer, so an untrusted body raises
    there. Coordinated releases (spec §5.4) are not built on the forge, so a
    line is refused rather than read as no line.
    """
    if coordinated_release.line_of(ref.slug) is not None:
        raise ForgeEpicError(
            f"{ref.slug} holds a 'Coordinated release:' line, which the forge path does not support"
        )


def children(epic: IssueRef) -> list[epic_audit.ListedChild]:
    """*epic*'s member tasks (the issues it depends on), each open one with its open blockers.

    A member that holds members itself (``epic`` or ``archive``) lists no
    blockers: its dependencies are its own members, not an ordering. A closed
    member's blockers are not read, as on GitHub. ``Blocked-by:`` body lines
    are not read: ordering on the forge is a dependency (spec §7.2).
    """

    def read(c: ForgejoClient) -> list[epic_audit.ListedChild]:
        listed: list[epic_audit.ListedChild] = []
        for ref in forge_issues.dependencies(c, epic):
            issue = forge_issues.get_issue(c, ref)
            state = _state(issue)
            blockers: tuple[IssueRef, ...] = ()
            if state == "OPEN" and not issue.labels & _HOLDS_MEMBERS:
                blockers = _open_blockers(c, ref)
            listed.append(
                epic_audit.ListedChild(
                    epics.ChildState(ref=ref, state=state, title=issue.title),
                    open_blockers=blockers,
                )
            )
        return listed

    listed = _read(epic.slug, read)
    for entry in listed:
        if entry.child.state == "OPEN":
            _no_coordinated_release(entry.child.ref)
    return listed


def task_epic(task: IssueRef) -> epics.TaskEpic:
    """*task*'s epic on the forge: the one ``epic`` or ``archive`` issue that depends on it.

    The forge answers ``blocks`` with every issue that depends on *task*: its
    epic, and the tasks it blocks. Only a dependent that carries ``epic`` or
    ``archive`` is a parent. None is :data:`epics.NO_PARENT_KIND`. Two are
    ambiguous, a continuation or a proxy epic has no forge form, and each
    raises :class:`ForgeEpicError`, as does a head with no single kind.
    """

    def read(c: ForgejoClient) -> tuple[str, list[forge_issues.ForgeIssue]]:
        state = _state(forge_issues.get_issue(c, task))
        dependents = [forge_issues.get_issue(c, ref) for ref in forge_issues.blocks(c, task)]
        return state, [d for d in dependents if d.labels & _HOLDS_MEMBERS]

    state, parents = _read(task.slug, read)
    if not parents:
        return epics.TaskEpic(
            task=task, epic=None, kind=epics.NO_PARENT_KIND, container=None, state=state
        )
    if len(parents) > 1:
        names = ", ".join(sorted(p.ref.slug for p in parents))
        raise ForgeEpicError(f"{task.slug} is a member of more than one epic or archive: {names}")
    parent = parents[0]
    if epics.ARCHIVE_KIND in parent.labels:
        return epics.TaskEpic(
            task=task,
            epic=parent.ref,
            kind=epics.ARCHIVE_KIND,
            container=parent.ref,
            state=state,
        )
    _refuse_unsupported(parent.ref, parent.labels)
    try:
        kind = epics.head_kind(parent.ref, set(parent.labels))
    except (RuntimeError, ValueError) as exc:
        raise ForgeEpicError(str(exc)) from None
    return epics.TaskEpic(task=task, epic=parent.ref, kind=kind, container=parent.ref, state=state)


def on_forge() -> bool:
    """Whether the current directory's ``origin`` is on the local forge (:func:`trust.on_forge`).

    The one seam the forge branches of the CLIs ask; tests patch :func:`trust.on_forge`.
    """
    return trust.on_forge()
