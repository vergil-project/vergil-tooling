"""Tests for vergil_tooling.lib.coordinated_release: a coordinated group, found and checked.

Epic vergil-project/.github#1818, spec §5.4. The task bodies, the primary epic's
children and the release-group reader are stubbed; the library's own reads and
checks are real.
"""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING

import pytest

from vergil_tooling.lib import coordinated_release as cr
from vergil_tooling.lib import epic_audit, epics, trust
from vergil_tooling.lib.release_groups import record

if TYPE_CHECKING:
    from collections.abc import Mapping

    from vergil_tooling.lib.epics import IssueRef

EPIC = "org/.github#1000"
COORD = "org/.github#900"  # the coordinated release task, filed in the primary epic's home
OTHER = "org/.github#901"  # another coordinated release task
A = "org/tooling#10"  # the primary epic's task, in this org
B = "org/tooling#11"
C = "org/other#20"  # a proxy's task, in another org
D = "org/other#21"


@pytest.fixture(autouse=True)
def _no_token_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cr.github, "target_org", lambda _org: contextlib.nullcontext())


@pytest.fixture
def bodies(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Each task's body, keyed by its ref; a task with no entry has an empty body."""
    table: dict[str, str] = {}

    def read_body(owner: str, repo: str, number: int, *, authors: object = None) -> str:
        return table.get(f"{owner}/{repo}#{number}", "")

    monkeypatch.setattr(cr.issue_body, "read_body", read_body)
    return table


def _children(monkeypatch: pytest.MonkeyPatch, *refs: str) -> None:
    """The primary epic's children and its proxies' children: *refs*, as ChildStates."""
    children = [epics.ChildState(ref=_ref(slug), state="OPEN") for slug in refs]
    monkeypatch.setattr(epic_audit, "epic_children", lambda _epic: children)


def _ref(slug: str) -> IssueRef:
    return epics.parse_issue_ref(slug, default_repo="")


def _skipped(slug: str) -> trust.Skipped:
    repo, number = slug.rsplit("#", 1)
    return trust.Skipped(
        repo=repo,
        number=int(number),
        kind="issue",
        login="someone",
        at="",
        field="body",
        cause=trust.UNTRUSTED,
    )


def _group_of(*slugs: str) -> cr.Group:
    """The group *slugs* make up for COORD, as :func:`cr.find_group` builds it."""
    by_repo: dict[str, list[str]] = {}
    for slug in slugs:
        by_repo.setdefault(slug.rsplit("#", 1)[0], []).append(slug)
    return cr.Group(
        task=COORD,
        members=tuple(sorted(slugs)),
        repos=tuple(sorted(by_repo)),
        by_repo={repo: tuple(sorted(found)) for repo, found in by_repo.items()},
    )


def _release_group(group: str, *slugs: str) -> record.Group:
    """A live release group of #1672 on EPIC, holding *slugs*."""
    return record.Group(
        epic=_ref(EPIC),
        group=group,
        rev=1,
        members=tuple(_ref(slug) for slug in slugs),
        dissolved=False,
        comment_id="1",
    )


def _groups_of(
    monkeypatch: pytest.MonkeyPatch,
    table: Mapping[str, list[record.Group] | Exception],
) -> list[str]:
    """Stub the release-group reader: *table* answers per task ref; an exception is raised.

    Returns the list the stub appends each read task's ref to.
    """
    read: list[str] = []

    def groups_of(task: IssueRef, *, authors: object = None) -> list[record.Group]:
        read.append(task.slug)
        answer = table.get(task.slug, [])
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(cr.record, "groups_of", groups_of)
    return read


def test_line_of_reads_the_trusted_line(bodies: dict[str, str]) -> None:
    bodies[A] = f"Intro\n\nCoordinated release: {COORD}\n"
    assert cr.line_of(A) == f"Coordinated release: {COORD}"
    bodies[B] = "No line in this one.\n"
    assert cr.line_of(B) is None


def test_line_of_refuses_a_repeated_or_malformed_line(bodies: dict[str, str]) -> None:
    bodies[A] = f"Coordinated release: {COORD}\nCoordinated release: {OTHER}\n"
    with pytest.raises(cr.GroupError, match="2 'Coordinated release:' lines"):
        cr.line_of(A)
    bodies[B] = "Coordinated release: not-a-ref\n"
    with pytest.raises(cr.GroupError, match="malformed"):
        cr.line_of(B)


def test_line_of_refuses_a_ref_it_cannot_parse() -> None:
    with pytest.raises(cr.GroupError, match="not-a-ref"):
        cr.line_of("not-a-ref")


def test_untrusted_line_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    def untrusted(owner: str, repo: str, number: int, *, authors: object = None) -> str:
        raise trust.UntrustedContentError(
            _skipped(f"{owner}/{repo}#{number}"), "the body's author holds no role"
        )

    monkeypatch.setattr(cr.issue_body, "read_body", untrusted)
    _children(monkeypatch, A)
    with pytest.raises(trust.UntrustedContentError):
        cr.line_of(A)
    with pytest.raises(trust.UntrustedContentError):
        cr.find_group(EPIC, COORD)


def test_find_group_reads_primary_and_proxy_tasks(
    monkeypatch: pytest.MonkeyPatch, bodies: dict[str, str]
) -> None:
    # A is the primary epic's task and C a proxy's task, both naming COORD; B
    # names another coordinated release task and D names none.
    _children(monkeypatch, A, B, C, D)
    bodies[A] = f"Coordinated release: {COORD}\n"
    bodies[B] = f"Coordinated release: {OTHER}\n"
    bodies[C] = f"Coordinated release: {COORD}\n"
    group = cr.find_group(EPIC, COORD)
    assert group.task == COORD
    assert group.members == tuple(sorted([A, C]))
    assert group.repos == ("org/other", "org/tooling")
    assert group.by_repo == {"org/other": (C,), "org/tooling": (A,)}


def _api_error() -> cr.github.GitHubAPIError:
    return cr.github.GitHubAPIError(1, ["gh", "api", "graphql"], "", "HTTP 502: Bad Gateway")


def test_find_group_api_error_on_primary_epic_is_a_named_group_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api_error = _api_error()

    def failing(_epic: IssueRef) -> list[epics.ChildState]:
        raise api_error

    monkeypatch.setattr(epic_audit, "epic_children", failing)
    with pytest.raises(cr.GroupError, match=EPIC) as caught:
        cr.find_group(EPIC, COORD)
    assert "HTTP 502" in str(caught.value)
    assert caught.value.__cause__ is api_error


def test_find_group_api_error_on_a_proxy_read_is_a_named_group_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The primary's own children read, then its proxy's read fails inside epic_children.
    api_error = _api_error()
    proxy = _ref("org/other#50")

    def child_states(epic: IssueRef) -> list[epics.ChildState]:
        if epic.slug == proxy.slug:
            raise api_error
        return [epics.ChildState(ref=_ref(A), state="OPEN")]

    monkeypatch.setattr(epic_audit.proxies, "proxies_of", lambda _primary: (proxy,))
    monkeypatch.setattr(epic_audit.proxies, "primary_of", lambda _proxy: _ref(EPIC))
    monkeypatch.setattr(epics, "child_states", child_states)
    with pytest.raises(cr.GroupError, match=EPIC) as caught:
        cr.find_group(EPIC, COORD)
    assert "HTTP 502" in str(caught.value)
    assert caught.value.__cause__ is api_error


def test_find_group_broken_proxy_link_is_a_named_group_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The proxy's Primary: line names another epic, so epic_children raises ProxyLinkError.
    proxy = _ref("org/other#50")
    monkeypatch.setattr(epic_audit.proxies, "proxies_of", lambda _primary: (proxy,))
    monkeypatch.setattr(epic_audit.proxies, "primary_of", lambda _proxy: _ref("org/.github#999"))
    monkeypatch.setattr(epics, "child_states", lambda _epic: [])
    with pytest.raises(cr.GroupError, match=EPIC) as caught:
        cr.find_group(EPIC, COORD)
    assert "lists the proxy org/other#50" in str(caught.value)
    assert isinstance(caught.value.__cause__, epic_audit.proxies.ProxyLinkError)


def test_find_group_unreadable_native_blockers_is_a_named_group_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A native blocked-by list that cannot be read in full, raised while listing the tasks.
    read_error = epics.NativeBlockersReadError(f"no blockedBy list for {EPIC}: None")

    def failing(_epic: IssueRef) -> list[epics.ChildState]:
        raise read_error

    monkeypatch.setattr(epic_audit, "epic_children", failing)
    with pytest.raises(cr.GroupError, match=EPIC) as caught:
        cr.find_group(EPIC, COORD)
    assert "no blockedBy list" in str(caught.value)
    assert caught.value.__cause__ is read_error


def test_find_group_api_error_reading_a_member_line_is_a_named_group_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api_error = _api_error()
    _children(monkeypatch, A)

    def read_body(owner: str, repo: str, number: int, *, authors: object = None) -> str:
        raise api_error

    monkeypatch.setattr(cr.issue_body, "read_body", read_body)
    with pytest.raises(cr.GroupError, match=EPIC) as caught:
        cr.find_group(EPIC, COORD)
    assert "HTTP 502" in str(caught.value)
    assert caught.value.__cause__ is api_error


def test_check_group_standalone_task_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    _groups_of(monkeypatch, {})
    cr.check_group(_group_of(A))


def test_check_group_one_member_group_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    _groups_of(monkeypatch, {A: [_release_group("G1", A)]})
    cr.check_group(_group_of(A))


def test_check_group_several_standalone_tasks_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    _groups_of(monkeypatch, {})
    with pytest.raises(cr.GroupError, match=r"org/tooling: 2 tasks .* not one release group"):
        cr.check_group(_group_of(A, B))


def test_check_group_two_prs_in_one_repo_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    # A and B share a repo, but A is in a release group that does not hold B.
    _groups_of(monkeypatch, {A: [_release_group("G1", A)]})
    with pytest.raises(cr.GroupError, match="org/tooling: its share"):
        cr.check_group(_group_of(A, B))


def test_check_group_partial_release_group_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    # The release group holds B as well, and B is outside A's share.
    _groups_of(monkeypatch, {A: [_release_group("G1", A, B)]})
    with pytest.raises(cr.GroupError, match="is not release group G1") as caught:
        cr.check_group(_group_of(A))
    assert "org/tooling" in str(caught.value)


def test_check_group_proxy_share_reads_group_on_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    # C and D are a share in another org, one release group on the proxy epic.
    read = _groups_of(monkeypatch, {C: [_release_group("G2", C, D)]})
    cr.check_group(_group_of(C, D))
    assert read == [C]


def test_check_group_proxy_standalone_task_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    _groups_of(monkeypatch, {})
    cr.check_group(_group_of(C))


def test_check_group_unreadable_group_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    _groups_of(monkeypatch, {A: record.GroupRecordError("broken group G3")})
    with pytest.raises(cr.GroupError, match="org/tooling: its share cannot be read"):
        cr.check_group(_group_of(A))


def test_check_group_without_members_refused() -> None:
    with pytest.raises(cr.GroupError, match="no task names"):
        cr.check_group(cr.Group(task=COORD, members=(), repos=(), by_repo={}))


def test_check_group_repo_without_a_share_refused() -> None:
    group = cr.Group(task=COORD, members=(A,), repos=("org/tooling",), by_repo={})
    with pytest.raises(cr.GroupError, match="org/tooling: no task of the group"):
        cr.check_group(group)
