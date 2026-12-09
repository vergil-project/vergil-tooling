"""A coordinated release task's group: found from its members' lines, and checked.

Epic vergil-project/.github#1818, spec §5.4. The ``Coordinated release:`` lines
are the only record of a group: each member task names its coordinated release
task in one line of its body. :func:`find_group` collects the members from the
primary epic's tasks and its proxies' tasks, reading every line through the trust
layer, and :func:`check_group` accepts a group only when each repo of it has one
share: exactly one standalone task (in no release group), or exactly one release
group of #1672, read through :func:`~vergil_tooling.lib.release_groups.record.groups_of`
(the share's own epic, so a proxy's share is read on its proxy). Every other
share is refused with a :class:`GroupError` naming the repo, so a repo never has
two PRs in one group.

Nothing here writes. The one writer of a line is ``vrg-repo-owner member``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from vergil_tooling.lib import epic_audit, epics, github, issue_body, proxies
from vergil_tooling.lib.release_groups import record

if TYPE_CHECKING:
    from collections.abc import Mapping

#: A task's ``Coordinated release:`` line, its whole content: the coordinated release task's ref.
LINE = re.compile(r"^Coordinated release: ([\w.-]+/[\w.-]+#[1-9][0-9]*)$")
PREFIX = "Coordinated release:"


class GroupError(Exception):
    """A coordinated group that cannot be read or taken: a refused share, or a bad line.

    Its message names the repo or the task, and what differs.
    """


@dataclass(frozen=True)
class Group:
    """A coordinated release task's group, as :func:`find_group` found it.

    *members* holds every task naming *task* in its line, sorted; *repos* the
    repos of those members, sorted, one PR each; *by_repo* each repo's members.
    """

    task: str  # the coordinated release task, "<owner>/<repo>#<n>"
    members: tuple[str, ...]  # every task naming it, sorted
    repos: tuple[str, ...]  # sorted, one per PR
    by_repo: Mapping[str, tuple[str, ...]]


def _ref(ref: str) -> epics.IssueRef:
    try:
        return epics.parse_issue_ref(ref, default_repo="")
    except ValueError as exc:
        raise GroupError(str(exc)) from exc


def line_in(body: str, ref: str) -> str | None:
    """The one ``Coordinated release:`` line in *body* (of task *ref*), or ``None``.

    A repeated line, or one that is not ``Coordinated release: <owner>/<repo>#<n>``,
    raises :class:`GroupError`: the group cannot be read, so it is never taken as
    absent.
    """
    lines = [issue_body.line_content(line) for line in issue_body.split_lines(body)]
    found = [line for line in lines if line.startswith(PREFIX)]
    if not found:
        return None
    if len(found) > 1:
        msg = f"{ref} has {len(found)} '{PREFIX}' lines; exactly one is allowed"
        raise GroupError(msg)
    if LINE.match(found[0]) is None:
        msg = f"{ref} has a malformed '{PREFIX}' line: {found[0]!r}"
        raise GroupError(msg)
    return found[0]


def line_of(ref: str) -> str | None:
    """The ``Coordinated release:`` line of task *ref*, or ``None`` when it has none.

    The body is read through the trust layer, so an untrusted body raises
    :class:`~vergil_tooling.lib.trust.UntrustedContentError` and a read the layer
    cannot complete raises :class:`~vergil_tooling.lib.trust.TrustReadError`. A
    malformed or repeated line raises :class:`GroupError`: a failed read of the
    line fails closed, it is never read as no line.
    """
    task = _ref(ref)
    with github.target_org(task.owner):
        body = issue_body.read_body(task.owner, task.repo, task.number)
    return line_in(body, task.slug)


def target_of(line: str) -> str:
    match = LINE.match(line)
    if match is None:  # pragma: no cover - line_in only returns a matching line
        msg = f"not a Coordinated release line: {line!r}"
        raise GroupError(msg)
    checked: str = match.group(1)
    return checked


def _group(task: str, slugs: list[str]) -> Group:
    by_repo: dict[str, list[str]] = {}
    for slug in slugs:
        by_repo.setdefault(slug.rsplit("#", 1)[0], []).append(slug)
    return Group(
        task=task,
        members=tuple(slugs),
        repos=tuple(sorted(by_repo)),
        by_repo={repo: tuple(sorted(found)) for repo, found in by_repo.items()},
    )


def find_group(epic: str, task: str) -> Group:
    """The group of coordinated release task *task*: every task naming it, under *epic*.

    The members are the tasks of *epic* and of its proxies (as
    :func:`~vergil_tooling.lib.epic_audit.epic_children` lists them), each read
    for its line. An untrusted or unreadable line raises, so a group is never
    found short of a member. A GitHub API error, a broken proxy link
    (:class:`~vergil_tooling.lib.proxies.ProxyLinkError`) or a native blocked-by
    read that cannot be completed (:class:`~vergil_tooling.lib.epics.NativeBlockersReadError`)
    while listing the tasks or reading a line is a :class:`GroupError` naming the
    epic and chained from that error: the group cannot be read, so it is never
    taken as having fewer members (no silent failures). The auth and trust errors
    (no installation, app auth, untrusted content, trust read) are not caught
    here: they reach the command's :func:`~vergil_tooling.lib.cli.cli_main`
    boundary as a named exit 1.
    """
    primary = _ref(epic)
    coordinated = _ref(task)
    members: dict[str, str] = {}
    try:
        for child in epic_audit.epic_children(primary):
            line = line_of(child.ref.slug)
            if line is not None and target_of(line).casefold() == coordinated.slug.casefold():
                members[child.ref.slug.casefold()] = child.ref.slug
    except (
        github.GitHubAPIError,
        proxies.ProxyLinkError,
        epics.NativeBlockersReadError,
    ) as exc:
        msg = (
            f"{primary.slug}: its tasks and their lines cannot be read, so the group of"
            f" {coordinated.slug} cannot be found: {exc}"
        )
        raise GroupError(msg) from exc
    return _group(coordinated.slug, sorted(members.values()))


def check_group(group: Group) -> None:
    """Refuse *group* unless each repo's share is one standalone task or one release group.

    A share of one task is accepted when that task is in no release group, or
    when its release group holds exactly the share. A share of several tasks is
    accepted only when one release group holds exactly those tasks. Anything
    else, and any release group that cannot be read, raises :class:`GroupError`
    naming the repo and the difference.
    """
    if not group.members:
        msg = f"no task names {group.task} in its 'Coordinated release:' line"
        raise GroupError(msg)
    for repo in group.repos:
        try:
            _check_share(repo, group.by_repo.get(repo, ()))
        except record.GroupRecordError as exc:
            msg = f"{repo}: its share cannot be read: {exc}"
            raise GroupError(msg) from exc


def _check_share(repo: str, share: tuple[str, ...]) -> None:
    shown = ", ".join(share)
    if not share:
        msg = f"{repo}: no task of the group is in this repo"
        raise GroupError(msg)
    # The reader answers from the share's own epic: the primary's for its own
    # org, a proxy's for another org's share.
    live = record.groups_of(_ref(share[0]))
    if not live:
        if len(share) == 1:
            return
        msg = (
            f"{repo}: {len(share)} tasks ({shown}) are not one release group;"
            " a repo's share is one standalone task or one release group"
        )
        raise GroupError(msg)
    release = live[0]
    held = ", ".join(sorted(ref.slug for ref in release.members))
    if {slug.casefold() for slug in share} != {ref.slug.casefold() for ref in release.members}:
        msg = (
            f"{repo}: its share ({shown}) is not release group {release.group} of"
            f" {release.epic.slug}, which holds {held}"
        )
        raise GroupError(msg)
