"""Tests for vergil_tooling.lib.epics (umbrella relationship)."""

from __future__ import annotations

import contextlib
import subprocess
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest

from tests.vergil_tooling import trust_stubs
from tests.vergil_tooling.subissue_fake import FakeSubIssueGraph
from vergil_tooling.lib import epic_chain, epic_docs, epics, github, trust
from vergil_tooling.lib.epics import _SUBISSUES_QUERY, ChildState, IssueRef
from vergil_tooling.lib.labels import load_labels

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

    from tests.vergil_tooling.trust_stubs import FakeItems

EPIC = IssueRef("org", ".github", 40)
TASK = IssueRef("org", "repo-a", 101)


def _repo_node(login: str, name: str) -> dict[str, object]:
    return {"name": name, "owner": {"login": login}}


def _parent_answer(number: int, labels: tuple[str, ...] = ("epic",)) -> dict[str, object]:
    """The parent read's answer: org/.github#*number*, with its *labels*."""
    return {
        "node": {
            "parent": {
                "number": number,
                "repository": _repo_node("org", ".github"),
                "labels": {"totalCount": len(labels), "nodes": [{"name": n} for n in labels]},
                "parent": None,
            }
        }
    }


@pytest.fixture(autouse=True)
def layer(monkeypatch: pytest.MonkeyPatch) -> FakeItems:
    """The trust layer's reads: trusted bodies and closes unless a test says otherwise.

    A test that patches ``github.graphql`` itself routes the layer's queries
    here with :func:`_with_layer`.
    """
    monkeypatch.setattr(trust, "load_trusted_authors", lambda: trust_stubs.AUTHORS)
    fake = trust_stubs.FakeItems()
    monkeypatch.setattr(github, "graphql", fake)
    return fake


@pytest.fixture(autouse=True)
def archived_repos(monkeypatch: pytest.MonkeyPatch) -> set[tuple[str, str]]:
    """The repos ``github.repo_is_archived`` reports archived: none unless a test adds one."""
    archived: set[tuple[str, str]] = set()
    monkeypatch.setattr(github, "repo_is_archived", lambda owner, name: (owner, name) in archived)
    return archived


def _with_layer(layer: FakeItems, answer: object) -> Callable[..., object]:
    """A ``github.graphql`` that gives the layer's queries to *layer* and *answer* to the rest."""

    def graphql(query: str, **variables: Any) -> object:
        if query in (trust._ITEM_QUERY, trust._EVENTS_QUERY):
            return layer(query, **variables)
        return answer

    return graphql


def _mirror(layer: FakeItems, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Give *layer* each search row's body as a trusted body, and return *rows*."""
    for row in rows:
        name_with_owner = (row.get("repository") or {}).get("nameWithOwner")
        if name_with_owner:
            body = str(row.get("body") or "")
            layer.items[(name_with_owner, int(row["number"]))] = trust_stubs.item(body=body)
    return rows


# -- single_target_org (issue #2070) -----------------------------------------


def test_single_target_org_returns_common_owner() -> None:
    owner = epics.single_target_org(
        IssueRef("org", ".github", 40),
        IssueRef("org", "repo-a", 101),
    )
    assert owner == "org"


def test_single_target_org_single_ref() -> None:
    assert epics.single_target_org(IssueRef("org", "repo-a", 101)) == "org"


def test_single_target_org_rejects_cross_org() -> None:
    with pytest.raises(ValueError, match="cross-org"):
        epics.single_target_org(
            IssueRef("org-a", ".github", 40),
            IssueRef("org-b", "repo", 101),
        )


# -- child_states ------------------------------------------------------------


def test_child_states_native() -> None:
    data = {
        "node": {
            "subIssues": {
                "nodes": [
                    {"number": 101, "state": "CLOSED", "repository": _repo_node("org", "repo-a")},
                    {"number": 102, "state": "OPEN", "repository": _repo_node("org", "repo-b")},
                ]
            }
        }
    }
    with (
        patch("vergil_tooling.lib.epics._node_id", return_value="NODE"),
        patch("vergil_tooling.lib.github.graphql", return_value=data),
    ):
        result = epics.child_states(EPIC)
    assert result == [
        ChildState(IssueRef("org", "repo-a", 101), "CLOSED"),
        ChildState(IssueRef("org", "repo-b", 102), "OPEN"),
    ]


def test_native_children_reads_only_the_sub_issue_list() -> None:
    data = {
        "node": {
            "subIssues": {
                "nodes": [
                    {"number": 101, "state": "CLOSED", "repository": _repo_node("org", "repo-a")},
                    {"number": 102, "state": "OPEN", "repository": _repo_node("org", "repo-b")},
                ]
            }
        }
    }
    with (
        patch("vergil_tooling.lib.epics._node_id", return_value="NODE"),
        patch("vergil_tooling.lib.github.graphql", return_value=data),
    ):
        result = epics.native_children(EPIC)
    assert result == [IssueRef("org", "repo-a", 101), IssueRef("org", "repo-b", 102)]


def test_native_children_has_no_reflink_fallback() -> None:
    empty = {"node": {"subIssues": {"nodes": []}}}
    with (
        patch("vergil_tooling.lib.epics._node_id", return_value="NODE"),
        patch("vergil_tooling.lib.github.graphql", return_value=empty),
        patch("vergil_tooling.lib.github.read_json") as mock_search,
    ):
        assert epics.native_children(EPIC) == []
    mock_search.assert_not_called()


def test_child_states_reflink_fallback_when_native_empty(layer: FakeItems) -> None:
    empty = {"node": {"subIssues": {"nodes": []}}}
    search = [
        {
            "number": 41,
            "state": "OPEN",
            "repository": {"nameWithOwner": "org/.github"},
            "body": "Parent: org/.github#40",
        }
    ]
    with (
        patch("vergil_tooling.lib.epics._node_id", return_value="NODE"),
        patch("vergil_tooling.lib.github.graphql", side_effect=_with_layer(layer, empty)),
        patch(
            "vergil_tooling.lib.github.read_json", return_value=_mirror(layer, search)
        ) as mock_search,
    ):
        result = epics.child_states(EPIC)
    assert result == [ChildState(IssueRef("org", ".github", 41), "OPEN")]
    # the fallback searches for the epic's Parent: marker, scoped to the org
    assert "Parent: org/.github#40" in mock_search.call_args.args
    assert "--owner" in mock_search.call_args.args
    assert "org" in mock_search.call_args.args


def test_child_states_native_carries_title() -> None:
    # The native traversal requests and propagates each child's title (issue #2538).
    data = {
        "node": {
            "subIssues": {
                "nodes": [
                    {
                        "number": 101,
                        "state": "CLOSED",
                        "title": "First task",
                        "repository": _repo_node("org", "repo-a"),
                    },
                    {
                        "number": 102,
                        "state": "OPEN",
                        "title": "Second task",
                        "repository": _repo_node("org", "repo-b"),
                    },
                ]
            }
        }
    }
    with (
        patch("vergil_tooling.lib.epics._node_id", return_value="NODE"),
        patch("vergil_tooling.lib.github.graphql", return_value=data),
    ):
        result = epics.child_states(EPIC)
    assert result == [
        ChildState(IssueRef("org", "repo-a", 101), "CLOSED", "First task"),
        ChildState(IssueRef("org", "repo-b", 102), "OPEN", "Second task"),
    ]
    # The GraphQL query asks GitHub for the title field.
    assert "title" in _SUBISSUES_QUERY


def test_child_states_reflink_carries_title(layer: FakeItems) -> None:
    # The portable Parent: reflink fallback also requests and propagates title.
    empty = {"node": {"subIssues": {"nodes": []}}}
    search = [
        {
            "number": 41,
            "state": "OPEN",
            "title": "Fallback task",
            "repository": {"nameWithOwner": "org/.github"},
            "body": "Parent: org/.github#40",
        }
    ]
    with (
        patch("vergil_tooling.lib.epics._node_id", return_value="NODE"),
        patch("vergil_tooling.lib.github.graphql", side_effect=_with_layer(layer, empty)),
        patch(
            "vergil_tooling.lib.github.read_json", return_value=_mirror(layer, search)
        ) as mock_search,
    ):
        result = epics.child_states(EPIC)
    assert result == [ChildState(IssueRef("org", ".github", 41), "OPEN", "Fallback task")]
    # The search requests the title and closedAt fields so the listing is complete.
    assert "number,state,title,closedAt,repository,body" in mock_search.call_args.args


def test_child_states_native_includes_closed_at() -> None:
    # The native traversal propagates each child's closedAt (issue #2678); an open
    # child (closedAt null) yields "".
    data = {
        "node": {
            "subIssues": {
                "nodes": [
                    {
                        "number": 101,
                        "state": "CLOSED",
                        "title": "t",
                        "closedAt": "2026-08-01T10:00:00Z",
                        "repository": _repo_node("org", "repo-a"),
                    },
                    {
                        "number": 102,
                        "state": "OPEN",
                        "title": "u",
                        "closedAt": None,
                        "repository": _repo_node("org", "repo-b"),
                    },
                ]
            }
        }
    }
    with (
        patch("vergil_tooling.lib.epics._node_id", return_value="NODE"),
        patch("vergil_tooling.lib.github.graphql", return_value=data),
    ):
        result = epics.child_states(EPIC)
    assert result[0].closed_at == "2026-08-01T10:00:00Z"
    assert result[1].closed_at == ""
    # The GraphQL query asks GitHub for the closedAt field.
    assert "closedAt" in _SUBISSUES_QUERY


def test_child_states_reflink_includes_closed_at(layer: FakeItems) -> None:
    # The portable Parent: reflink fallback also propagates closedAt.
    empty = {"node": {"subIssues": {"nodes": []}}}
    search = [
        {
            "number": 41,
            "state": "CLOSED",
            "title": "t",
            "closedAt": "2026-05-10T00:00:00Z",
            "repository": {"nameWithOwner": "org/.github"},
            "body": "Parent: org/.github#40",
        }
    ]
    with (
        patch("vergil_tooling.lib.epics._node_id", return_value="NODE"),
        patch("vergil_tooling.lib.github.graphql", side_effect=_with_layer(layer, empty)),
        patch("vergil_tooling.lib.github.read_json", return_value=_mirror(layer, search)),
    ):
        result = epics.child_states(EPIC)
    assert result[0].closed_at == "2026-05-10T00:00:00Z"


# -- native blocked-by relationships (#5094) ----------------------------------


def _blocker_node(login: str, name: str, number: int, state: str) -> dict[str, object]:
    return {"number": number, "state": state, "repository": _repo_node(login, name)}


def _blocked_by(*nodes: object, total: int | None = None) -> dict[str, object]:
    return {"totalCount": len(nodes) if total is None else total, "nodes": list(nodes)}


def _child_node(number: int, blocked_by: object) -> dict[str, object]:
    return {
        "number": number,
        "state": "OPEN",
        "title": f"t{number}",
        "repository": _repo_node("org", "repo-a"),
        "blockedBy": blocked_by,
    }


def _listing(*children: object) -> dict[str, object]:
    return {"node": {"subIssues": {"nodes": list(children)}}}


def test_child_states_with_blockers_reads_them_in_the_listing_query() -> None:
    data = _listing(
        _child_node(
            101,
            _blocked_by(
                _blocker_node("other-org", "lib", 131, "OPEN"),
                _blocker_node("org", "repo-b", 7, "closed"),
            ),
        ),
        _child_node(102, _blocked_by()),
    )
    with (
        patch("vergil_tooling.lib.epics._node_id", return_value="NODE"),
        patch("vergil_tooling.lib.github.graphql", return_value=data) as graphql,
    ):
        result = epics.child_states_with_blockers(EPIC)
    # The chain is read (one container here), then one query per container
    # lists its children and their blockers.
    assert [(c.args, c.kwargs) for c in graphql.call_args_list] == [
        ((epics._CONTAINER_QUERY,), {"id": "NODE"}),
        ((epics._SUBISSUES_WITH_BLOCKERS_QUERY,), {"id": "NODE"}),
    ]
    assert "blockedBy(first: 100)" in epics._SUBISSUES_WITH_BLOCKERS_QUERY
    assert "totalCount" in epics._SUBISSUES_WITH_BLOCKERS_QUERY
    assert result == [
        ChildState(
            IssueRef("org", "repo-a", 101),
            "OPEN",
            "t101",
            native_blockers=(
                epics.BlockerState(IssueRef("other-org", "lib", 131), "OPEN"),
                epics.BlockerState(IssueRef("org", "repo-b", 7), "CLOSED"),
            ),
        ),
        ChildState(IssueRef("org", "repo-a", 102), "OPEN", "t102", native_blockers=()),
    ]


def _is_open(child: ChildState) -> bool:
    return child.state == "OPEN"


def test_child_states_with_blockers_skips_an_unwanted_childs_incomplete_list() -> None:
    # R1: a closed child whose list is incomplete (a blocker the token cannot
    # see) is not wanted, so it is left out and never fails the listing.
    closed = {**_child_node(101, _blocked_by(total=2)), "state": "CLOSED"}
    data = _listing(closed, _child_node(102, _blocked_by()))
    with (
        patch("vergil_tooling.lib.epics._node_id", return_value="NODE"),
        patch("vergil_tooling.lib.github.graphql", return_value=data),
    ):
        result = epics.child_states_with_blockers(EPIC, wanted=_is_open)
    assert result == [
        ChildState(IssueRef("org", "repo-a", 102), "OPEN", "t102", native_blockers=())
    ]


def test_child_states_with_blockers_keeps_an_unchecked_child_without_its_list() -> None:
    # #5124: with checked, a closed child is still listed, but its incomplete
    # list is neither taken nor checked, so it never fails the listing.
    closed = {**_child_node(101, _blocked_by(total=2)), "state": "CLOSED"}
    data = _listing(closed, _child_node(102, _blocked_by()))
    with (
        patch("vergil_tooling.lib.epics._node_id", return_value="NODE"),
        patch("vergil_tooling.lib.github.graphql", return_value=data),
    ):
        result = epics.child_states_with_blockers(EPIC, checked=_is_open)
    assert result == [
        ChildState(IssueRef("org", "repo-a", 101), "CLOSED", "t101"),
        ChildState(IssueRef("org", "repo-a", 102), "OPEN", "t102", native_blockers=()),
    ]


def test_child_states_with_blockers_still_refuses_a_checked_childs_incomplete_list() -> None:
    data = _listing(_child_node(101, _blocked_by(total=2)))
    with (
        patch("vergil_tooling.lib.epics._node_id", return_value="NODE"),
        patch("vergil_tooling.lib.github.graphql", return_value=data),
        pytest.raises(epics.NativeBlockersReadError, match="only 0 could be read"),
    ):
        epics.child_states_with_blockers(EPIC, checked=_is_open)


def test_child_states_with_blockers_still_refuses_a_wanted_childs_incomplete_list() -> None:
    data = _listing(_child_node(101, _blocked_by(total=2)))
    with (
        patch("vergil_tooling.lib.epics._node_id", return_value="NODE"),
        patch("vergil_tooling.lib.github.graphql", return_value=data),
        pytest.raises(epics.NativeBlockersReadError, match="only 0 could be read"),
    ):
        epics.child_states_with_blockers(EPIC, wanted=_is_open)


def test_child_states_with_blockers_filters_reflink_children(layer: FakeItems) -> None:
    search = [
        {
            "number": number,
            "state": state,
            "repository": {"nameWithOwner": "org/.github"},
            "body": "Parent: org/.github#40",
        }
        for number, state in ((41, "OPEN"), (42, "CLOSED"))
    ]
    with (
        patch("vergil_tooling.lib.epics._node_id", return_value="NODE"),
        patch("vergil_tooling.lib.github.graphql", side_effect=_with_layer(layer, _listing())),
        patch("vergil_tooling.lib.github.read_json", return_value=_mirror(layer, search)),
    ):
        result = epics.child_states_with_blockers(EPIC, wanted=_is_open)
    assert result == [ChildState(IssueRef("org", ".github", 41), "OPEN")]


def test_child_states_with_blockers_reflink_fallback_reads_none(layer: FakeItems) -> None:
    # A reflink child's blockers were not read: None, never an empty tuple.
    search = [
        {
            "number": 41,
            "state": "OPEN",
            "repository": {"nameWithOwner": "org/.github"},
            "body": "Parent: org/.github#40",
        }
    ]
    with (
        patch("vergil_tooling.lib.epics._node_id", return_value="NODE"),
        patch("vergil_tooling.lib.github.graphql", side_effect=_with_layer(layer, _listing())),
        patch("vergil_tooling.lib.github.read_json", return_value=_mirror(layer, search)),
    ):
        result = epics.child_states_with_blockers(EPIC)
    assert result == [ChildState(IssueRef("org", ".github", 41), "OPEN")]
    assert result[0].native_blockers is None


@pytest.mark.parametrize(
    ("blocked_by", "match"),
    [
        # A blocker the token cannot see is left out of the nodes but counted.
        (_blocked_by(_blocker_node("org", "repo-b", 7, "OPEN"), total=2), "only 1 could be read"),
        (_blocked_by(None), "unreadable native blocker"),
        (_blocked_by({"number": 7, "state": "OPEN"}), "unreadable native blocker"),
        (_blocked_by(total=epics.NATIVE_BLOCKERS_LIMIT + 1), "more than the 100"),
        (None, "no blockedBy list"),
        ({"nodes": []}, "malformed blockedBy list"),
        ({"totalCount": 0, "nodes": None}, "malformed blockedBy list"),
    ],
)
def test_child_states_with_blockers_refuses_an_incomplete_list(
    blocked_by: object, match: str
) -> None:
    with (
        patch("vergil_tooling.lib.epics._node_id", return_value="NODE"),
        patch(
            "vergil_tooling.lib.github.graphql", return_value=_listing(_child_node(101, blocked_by))
        ),
        pytest.raises(epics.NativeBlockersReadError, match=match),
    ):
        epics.child_states_with_blockers(EPIC)


def test_native_blockers_of_reads_one_task() -> None:
    data = {
        "repository": {
            "issue": {"blockedBy": _blocked_by(_blocker_node("other-org", "lib", 131, "OPEN"))}
        }
    }
    with patch("vergil_tooling.lib.github.graphql", return_value=data) as graphql:
        result = epics.native_blockers_of(TASK)
    graphql.assert_called_once_with(
        epics._NATIVE_BLOCKERS_QUERY, owner="org", repo="repo-a", number=101
    )
    assert result == (epics.BlockerState(IssueRef("other-org", "lib", 131), "OPEN"),)


@pytest.mark.parametrize(
    "data",
    [{"repository": None}, {"repository": {"issue": None}}, {}],
)
def test_native_blockers_of_refuses_a_missing_issue(data: object) -> None:
    with (
        patch("vergil_tooling.lib.github.graphql", return_value=data),
        pytest.raises(epics.NativeBlockersReadError, match="no issue org/repo-a#101"),
    ):
        epics.native_blockers_of(TASK)


def test_native_blockers_of_refuses_an_incomplete_list() -> None:
    data = {"repository": {"issue": {"blockedBy": _blocked_by(total=3)}}}
    with (
        patch("vergil_tooling.lib.github.graphql", return_value=data),
        pytest.raises(epics.NativeBlockersReadError, match="3 native blockers but only 0"),
    ):
        epics.native_blockers_of(TASK)


def test_native_blockers_of_read_failure_raises() -> None:
    failure = github.GitHubAPIError(1, ["gh", "api", "graphql"], "", "HTTP 502")
    with (
        patch("vergil_tooling.lib.github.graphql", side_effect=failure),
        pytest.raises(github.GitHubAPIError, match="502"),
    ):
        epics.native_blockers_of(TASK)


# -- quarter helpers (issue #2678) -------------------------------------------


@pytest.mark.parametrize(
    "iso,expected",
    [
        ("2026-01-31T00:00:00Z", "2026-Q1"),
        ("2026-03-31T23:59:59Z", "2026-Q1"),
        ("2026-04-01T00:00:00Z", "2026-Q2"),
        ("2026-07-15T12:00:00Z", "2026-Q3"),
        ("2026-12-31T23:59:59Z", "2026-Q4"),
        ("2026-08-01T10:00:00+00:00", "2026-Q3"),
    ],
)
def test_quarter_of(iso: str, expected: str) -> None:
    assert epics.quarter_of(iso) == expected


def test_quarter_of_rejects_empty() -> None:
    with pytest.raises(ValueError, match="empty timestamp"):
        epics.quarter_of("")


def test_current_quarter() -> None:
    assert epics.current_quarter(datetime(2026, 8, 8, tzinfo=UTC)) == "2026-Q3"


# -- parent_of ---------------------------------------------------------------


def test_parent_of_native() -> None:
    data = _parent_answer(40)
    with (
        patch("vergil_tooling.lib.epics._node_id", return_value="NODE"),
        patch("vergil_tooling.lib.github.graphql", return_value=data),
    ):
        assert epics.parent_of(TASK) == IssueRef("org", ".github", 40)


def _unlinked_parent_of(layer: FakeItems, task: IssueRef = TASK) -> IssueRef | None:
    """:func:`epics.parent_of` for a *task* with no native parent."""
    no_parent = {"node": {"parent": None}}
    with (
        patch("vergil_tooling.lib.epics._node_id", return_value="NODE"),
        patch("vergil_tooling.lib.github.graphql", side_effect=_with_layer(layer, no_parent)),
        # The Parent: line's epic is a head: its labels mark no continuation.
        patch("vergil_tooling.lib.epics._container_parent", return_value=None),
        patch("vergil_tooling.lib.epics._labels", return_value={"epic"}),
    ):
        return epics.parent_of(task)


def test_parent_of_reflink_fallback_parses_body(layer: FakeItems) -> None:
    layer.items[("org/repo-a", 101)] = trust_stubs.item(
        body="Some description.\n\nParent: org/.github#40\n"
    )
    assert _unlinked_parent_of(layer) == IssueRef("org", ".github", 40)
    assert layer.reads == [("org/repo-a", 101)]


def test_parent_of_none_when_unlinked(layer: FakeItems) -> None:
    layer.items[("org/repo-a", 101)] = trust_stubs.item(body="no marker here")
    assert _unlinked_parent_of(layer) is None


@pytest.mark.parametrize(
    ("author", "editor", "login", "cause"),
    [
        (trust_stubs.OUTSIDER, None, "drive-by", "untrusted"),
        (trust_stubs.HUMAN, trust_stubs.OUTSIDER, "drive-by", "untrusted"),
        (trust_stubs.IMPOSTOR, None, "vergil-user", "wrong-type"),
    ],
)
def test_parent_of_ignores_untrusted_body_line(
    layer: FakeItems,
    capsys: pytest.CaptureFixture[str],
    author: dict[str, str],
    editor: dict[str, str] | None,
    login: str,
    cause: str,
) -> None:
    # A forged Parent: line in a body an outsider wrote or edited names no parent.
    layer.items[("org/repo-a", 101)] = trust_stubs.item(
        body=f"{trust_stubs.SPAM_TEXT}\nParent: org/.github#40\n",
        author=author,
        editor=editor,
        nodes=[trust_stubs.comment(9, trust_stubs.SPAM_TEXT, trust_stubs.OUTSIDER)],
    )
    assert _unlinked_parent_of(layer) is None
    err = capsys.readouterr().err
    kind = "edit" if editor is not None else "issue"
    at = trust_stubs.EDITED if editor is not None else trust_stubs.CREATED
    # Only the body is reported, metadata only: the comment is not this reader's.
    assert err == (
        f"skipped untrusted content: org/repo-a#101 {kind} {login} at {at} on body ({cause})\n"
    )
    assert "SPAM-MARKER-TEXT" not in err


# -- _add_child (closed is closed, .github#1609) -------------------------------


def test_add_child_refuses_closed_epic() -> None:
    # A closed epic is refused by name: no reopen, and no addSubIssue call.
    with (
        patch("vergil_tooling.lib.epics._issue_state", return_value="CLOSED"),
        patch("vergil_tooling.lib.epics._node_id", return_value="NODE"),
        patch("vergil_tooling.lib.github.run") as mock_run,
        patch("vergil_tooling.lib.github.graphql") as mock_graphql,
        pytest.raises(epics.ClosedEpicError) as excinfo,
    ):
        epics._add_child(EPIC, TASK)
    assert excinfo.value.epic == EPIC
    assert str(excinfo.value) == (
        "epic org/.github#40 is closed; closed epics are not reopened by the tooling"
    )
    assert isinstance(excinfo.value, epics.EpicRefusalError)
    assert isinstance(excinfo.value, ValueError)
    mock_run.assert_not_called()
    mock_graphql.assert_not_called()


def test_add_child_open_epic_is_not_reopened() -> None:
    with (
        patch("vergil_tooling.lib.epics._issue_state", return_value="OPEN"),
        patch("vergil_tooling.lib.epics._node_id", return_value="NODE"),
        patch("vergil_tooling.lib.github.run") as mock_run,
        patch("vergil_tooling.lib.github.graphql") as mock_graphql,
    ):
        epics._add_child(EPIC, TASK)
    mock_run.assert_not_called()
    mock_graphql.assert_called_once()


# -- all_children_closed -----------------------------------------------------


def test_all_children_closed_true_when_all_closed() -> None:
    children = [
        ChildState(IssueRef("o", "r", 1), "CLOSED"),
        ChildState(IssueRef("o", "r", 2), "CLOSED"),
    ]
    with patch("vergil_tooling.lib.epics.child_states", return_value=children):
        assert epics.all_children_closed(EPIC) is True


def test_all_children_closed_false_with_an_open_child() -> None:
    children = [
        ChildState(IssueRef("o", "r", 1), "CLOSED"),
        ChildState(IssueRef("o", "r", 2), "OPEN"),
    ]
    with patch("vergil_tooling.lib.epics.child_states", return_value=children):
        assert epics.all_children_closed(EPIC) is False


def test_all_children_closed_false_when_no_children() -> None:
    with patch("vergil_tooling.lib.epics.child_states", return_value=[]):
        assert epics.all_children_closed(EPIC) is False


# -- helpers (node id / state / malformed reflink) ---------------------------


def test_node_id_resolves_via_rest() -> None:
    with patch("vergil_tooling.lib.github.read_output", return_value="I_node123") as mock_read:
        assert epics._node_id(TASK) == "I_node123"
    assert mock_read.call_args.args == ("api", "repos/org/repo-a/issues/101", "--jq", ".node_id")


def test_issue_state_uppercases() -> None:
    with patch("vergil_tooling.lib.github.read_output", return_value="closed"):
        assert epics._issue_state(EPIC) == "CLOSED"


def test_issue_title_reads_via_rest() -> None:
    with patch("vergil_tooling.lib.github.read_output", return_value="Epic (ad hoc): repo") as m:
        assert epics._issue_title(EPIC) == "Epic (ad hoc): repo"
    assert m.call_args.args == ("api", "repos/org/.github/issues/40", "--jq", ".title")


def test_issue_closed_at_reads_via_rest() -> None:
    with patch("vergil_tooling.lib.github.read_output", return_value="2026-05-01T00:00:00Z") as m:
        assert epics._issue_closed_at(TASK) == "2026-05-01T00:00:00Z"
    assert m.call_args.args == ("api", "repos/org/repo-a/issues/101", "--jq", '.closed_at // ""')


def test_issue_closed_at_public_reader_gives_the_close_time() -> None:
    with patch("vergil_tooling.lib.github.read_output", return_value=""):
        assert epics.issue_closed_at(TASK) == ""


def test_reflink_skips_results_without_repo(layer: FakeItems) -> None:
    search = [
        {
            "number": 41,
            "state": "OPEN",
            "repository": {"nameWithOwner": "org/.github"},
            "body": "Parent: org/.github#40",
        },
        {"number": 99, "state": "OPEN", "repository": {}, "body": "Parent: org/.github#40"},
    ]
    with (
        patch("vergil_tooling.lib.epics._node_id", return_value="NODE"),
        patch(
            "vergil_tooling.lib.github.graphql",
            side_effect=_with_layer(layer, {"node": {"subIssues": {"nodes": []}}}),
        ),
        patch("vergil_tooling.lib.github.read_json", return_value=_mirror(layer, search)),
    ):
        result = epics.child_states(EPIC)
    assert result == [ChildState(IssueRef("org", ".github", 41), "OPEN")]


def test_reflink_rejects_full_text_false_positive(layer: FakeItems) -> None:
    # gh search issues is punctuation-blind full-text search: a foreign issue can
    # match on words alone. Without a real ``Parent: <epic slug>`` line in its
    # body it must not be treated as a child (issue #2259, Fix D).
    search = [
        {
            "number": 41,
            "state": "OPEN",
            "repository": {"nameWithOwner": "org/.github"},
            "body": "Parent: org/.github#40",  # genuine child
        },
        {
            "number": 3465,
            "state": "OPEN",
            "repository": {"nameWithOwner": "org/unrelated"},
            "body": "mentions Parent and org/.github#40 in prose but no real reflink line",
        },
        {
            "number": 77,
            "state": "CLOSED",
            "repository": {"nameWithOwner": "org/other"},
            "body": "Parent: org/.github#41",  # references a DIFFERENT epic
        },
    ]
    with (
        patch("vergil_tooling.lib.epics._node_id", return_value="NODE"),
        patch(
            "vergil_tooling.lib.github.graphql",
            side_effect=_with_layer(layer, {"node": {"subIssues": {"nodes": []}}}),
        ),
        patch("vergil_tooling.lib.github.read_json", return_value=_mirror(layer, search)),
    ):
        result = epics.child_states(EPIC)
    assert result == [ChildState(IssueRef("org", ".github", 41), "OPEN")]


def test_child_states_search_ignores_untrusted_bodies(
    layer: FakeItems, capsys: pytest.CaptureFixture[str]
) -> None:
    # A forged Parent: line in an outsider's body makes no reflink child, even
    # when the search row's body carries it; the trusted child stays.
    forged = f"{trust_stubs.SPAM_TEXT}\nParent: org/.github#40"
    search = [
        {
            "number": 41,
            "state": "OPEN",
            "repository": {"nameWithOwner": "org/.github"},
            "body": "Parent: org/.github#40",
        },
        {
            "number": 66,
            "state": "OPEN",
            "repository": {"nameWithOwner": "org/repo-a"},
            "body": forged,
        },
    ]
    _mirror(layer, search)
    layer.items[("org/repo-a", 66)] = trust_stubs.item(body=forged, author=trust_stubs.OUTSIDER)
    with (
        patch("vergil_tooling.lib.epics._node_id", return_value="NODE"),
        patch(
            "vergil_tooling.lib.github.graphql",
            side_effect=_with_layer(layer, {"node": {"subIssues": {"nodes": []}}}),
        ),
        patch("vergil_tooling.lib.github.read_json", return_value=search),
    ):
        result = epics.child_states(EPIC)
    assert result == [ChildState(IssueRef("org", ".github", 41), "OPEN")]
    err = capsys.readouterr().err
    assert err == (
        f"skipped untrusted content: org/repo-a#66 issue drive-by at {trust_stubs.CREATED}"
        " on body (untrusted)\n"
    )
    assert "SPAM-MARKER-TEXT" not in err


def test_child_states_search_uses_the_trusted_body_not_the_search_row(layer: FakeItems) -> None:
    # The search row's body is only a candidate filter: the Parent: line must be
    # on the body the layer read and trusts.
    search = [
        {
            "number": 41,
            "state": "OPEN",
            "repository": {"nameWithOwner": "org/.github"},
            "body": "Parent: org/.github#40",
        },
    ]
    layer.items[("org/.github", 41)] = trust_stubs.item(body="Parent: org/.github#99")
    with (
        patch("vergil_tooling.lib.epics._node_id", return_value="NODE"),
        patch(
            "vergil_tooling.lib.github.graphql",
            side_effect=_with_layer(layer, {"node": {"subIssues": {"nodes": []}}}),
        ),
        patch("vergil_tooling.lib.github.read_json", return_value=search),
    ):
        assert epics.child_states(EPIC) == []


# -- is_epic / rollup --------------------------------------------------------


def test_is_epic_true_when_labeled() -> None:
    labels = {"labels": [{"name": "epic"}, {"name": "enhancement"}]}
    with patch("vergil_tooling.lib.github.read_json", return_value=labels):
        assert epics.is_epic(EPIC) is True


def test_is_epic_false_without_label() -> None:
    with patch("vergil_tooling.lib.github.read_json", return_value={"labels": [{"name": "bug"}]}):
        assert epics.is_epic(TASK) is False


@pytest.mark.parametrize(
    ("labels", "expected"),
    [
        (["epic", "enhancement"], "epic"),
        (["epic", "adhoc"], "epic"),  # a live standing epic is still an epic
        (["archive", "adhoc"], "archive"),  # a per-quarter standing-epic archive
        (["archive", "epic"], "epic"),  # both: the epic it still is
        (["bug"], None),
        ([], None),
    ],
)
def test_non_task_kind(labels: list[str], expected: str | None) -> None:
    raw = {"labels": [{"name": name} for name in labels]}
    with patch("vergil_tooling.lib.github.read_json", return_value=raw):
        assert epics.non_task_kind(TASK) == expected
    # The lookup-free form gives the same answer from the labels alone (#3592).
    assert epics.non_task_kind_of_labels(set(labels)) == expected


def test_non_task_ref_kind_resolves_ref() -> None:
    with patch("vergil_tooling.lib.epics.non_task_kind", return_value="archive") as mock:
        assert epics.non_task_ref_kind("org/.github#40", default_repo="org/repo") == "archive"
    mock.assert_called_once_with(IssueRef("org", ".github", 40))


def test_non_task_ref_kind_bare_ref_uses_default_repo() -> None:
    with patch("vergil_tooling.lib.epics.non_task_kind", return_value=None) as mock:
        assert epics.non_task_ref_kind("#42", default_repo="org/repo") is None
    mock.assert_called_once_with(IssueRef("org", "repo", 42))


def test_non_task_ref_kind_none_for_unparseable_ref() -> None:
    # No resolvable default repo -> parse fails -> never a non-task (no lookup).
    with patch("vergil_tooling.lib.epics.non_task_kind") as mock:
        assert epics.non_task_ref_kind("#42", default_repo="") is None
    mock.assert_not_called()


def test_non_task_ref_kind_propagates_lookup_failure() -> None:
    # Fail closed: a failed label read is never taken as "a task".
    with (
        patch(
            "vergil_tooling.lib.github.read_json",
            side_effect=subprocess.CalledProcessError(1, ["gh"]),
        ),
        pytest.raises(subprocess.CalledProcessError),
    ):
        epics.non_task_ref_kind("#42", default_repo="org/repo")


def test_non_task_refusal_message_epic() -> None:
    msg = epics.non_task_refusal_message("--task", "org/.github#40", "epic")
    assert msg.startswith("--task (org/.github#40) is an epic, not a task; ")
    assert "Create the task under the epic first" in msg


def test_non_task_refusal_message_archive() -> None:
    msg = epics.non_task_refusal_message("--issue", "#7", "archive")
    assert msg.startswith("--issue (#7) is an archive, not a task; ")
    assert "closed tasks" in msg


def test_non_task_refusal_message_rejects_unknown_kind() -> None:
    with pytest.raises(ValueError, match="not a non-task kind"):
        epics.non_task_refusal_message("--issue", "#7", "intake")


def test_is_operational_true_when_labeled() -> None:
    labels = {"labels": [{"name": "validation"}, {"name": "task"}]}
    with patch("vergil_tooling.lib.github.read_json", return_value=labels):
        assert epics.is_operational(TASK) is True


def test_is_operational_false_without_label() -> None:
    with patch("vergil_tooling.lib.github.read_json", return_value={"labels": [{"name": "task"}]}):
        assert epics.is_operational(TASK) is False


def test_operational_kind_returns_the_label() -> None:
    labels = {"labels": [{"name": "validation"}, {"name": "task"}]}
    with patch("vergil_tooling.lib.github.read_json", return_value=labels):
        assert epics.operational_kind(TASK) == "validation"


def test_operational_kind_none_without_label() -> None:
    with patch("vergil_tooling.lib.github.read_json", return_value={"labels": [{"name": "task"}]}):
        assert epics.operational_kind(TASK) is None


def test_operational_run_skills_names_one_skill_per_operational_label() -> None:
    # Every operational label has a run skill, and the refusal text lists them all.
    assert epics.operational_run_skills() == (
        "issue-coordinated-release / issue-deploy / issue-validate"
    )
    assert epics.operational_labels() == {"validation", "deployment", "coordinated-release"}


def test_is_operational_task_true_for_operational() -> None:
    with patch("vergil_tooling.lib.epics.is_operational", return_value=True) as mock:
        assert epics.is_operational_task("org/repo#7", default_repo="org/repo") is True
    mock.assert_called_once_with(IssueRef("org", "repo", 7))


def test_is_operational_task_false_for_plain_task() -> None:
    with patch("vergil_tooling.lib.epics.is_operational", return_value=False):
        assert epics.is_operational_task("#42", default_repo="org/repo") is False


def test_is_operational_task_false_for_unparseable_ref() -> None:
    # No resolvable default repo -> parse fails -> never an operational task.
    with patch("vergil_tooling.lib.epics.is_operational") as mock:
        assert epics.is_operational_task("#42", default_repo="") is False
    mock.assert_not_called()


def test_is_operational_true_for_deployment() -> None:
    # The deployment label joins the operational set (epic #124).
    labels = {"labels": [{"name": "deployment"}]}
    with patch("vergil_tooling.lib.github.read_json", return_value=labels):
        assert epics.is_operational(TASK) is True
        assert epics.operational_kind(TASK) == "deployment"


def test_render_blocked_by_emits_one_line_per_dep() -> None:
    out = epics.render_blocked_by([IssueRef("o", "r", 5), IssueRef("o", "r", 8)])
    assert "Blocked-by: o/r#5" in out
    assert "Blocked-by: o/r#8" in out


def test_render_blocked_by_empty_is_empty_string() -> None:
    assert epics.render_blocked_by([]) == ""


def test_blockers_of_parses_reflink_body(layer: FakeItems) -> None:
    body = "Do the thing.\nBlocked-by: o/r#5\nBlocked-by: o/r#8\n"
    layer.items[("o/r", 42)] = trust_stubs.item(body=body, author=trust_stubs.AGENT)
    refs = epics.blockers_of(IssueRef("o", "r", 42))
    assert refs == [IssueRef("o", "r", 5), IssueRef("o", "r", 8)]
    assert layer.reads == [("o/r", 42)]


@pytest.mark.parametrize(
    ("author", "editor"),
    [(trust_stubs.OUTSIDER, None), (trust_stubs.AGENT, trust_stubs.OUTSIDER)],
)
def test_blockers_of_untrusted_body_raises(
    layer: FakeItems, author: dict[str, str], editor: dict[str, str] | None
) -> None:
    # Load-bearing: a forged (or forged-away) Blocked-by: line is a stop, never
    # "no blockers".
    layer.items[("o/r", 42)] = trust_stubs.item(
        body=f"{trust_stubs.SPAM_TEXT}\nBlocked-by: o/r#5\n", author=author, editor=editor
    )
    with pytest.raises(trust.UntrustedContentError) as excinfo:
        epics.blockers_of(IssueRef("o", "r", 42))
    assert excinfo.value.item.repo == "o/r"
    assert excinfo.value.item.number == 42
    assert excinfo.value.item.field == "body"
    assert excinfo.value.item.login == "drive-by"
    assert "SPAM-MARKER-TEXT" not in str(excinfo.value)


def test_issue_state_reads_the_rest_state_upper_cased() -> None:
    with patch("vergil_tooling.lib.github.read_output", return_value="open") as mock:
        assert epics.issue_state(IssueRef("o", "r", 42)) == "OPEN"
    mock.assert_called_once_with("api", "repos/o/r/issues/42", "--jq", ".state")


def test_blockers_of_empty_when_no_reflinks(layer: FakeItems) -> None:
    layer.items[("o/r", 42)] = trust_stubs.item(body="no dependencies here")
    assert epics.blockers_of(IssueRef("o", "r", 42)) == []


SIBLING = IssueRef("org", "repo-b", 102)


def _finite_graph(monkeypatch: pytest.MonkeyPatch, *, sibling: str = "CLOSED") -> FakeSubIssueGraph:
    """A finite EPIC holding TASK (closed) and SIBLING (in the *sibling* state)."""
    graph = FakeSubIssueGraph().install(monkeypatch)
    graph.add_issue(EPIC, title="Epic: finite", labels=["epic", "epic-development"])
    graph.add_issue(TASK, title="the task", state="CLOSED")
    graph.add_issue(SIBLING, title="its sibling", state=sibling)
    graph.link(EPIC, TASK)
    graph.link(EPIC, SIBLING)
    graph.clear_log()
    return graph


def test_rollup_closes_finite_epic_when_all_children_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    graph = _finite_graph(monkeypatch)
    epics.rollup(TASK)
    assert graph.events == [("close", EPIC, "completed")]
    # Every child's close was judged: the task's and its sibling's, once each.
    assert sorted(graph.layer.event_reads) == [("org/repo-a", 101), ("org/repo-b", 102)]


@pytest.mark.parametrize("closed", [TASK, SIBLING])
@pytest.mark.parametrize(
    ("actor", "login", "cause"),
    [
        (trust_stubs.OUTSIDER, "drive-by", "untrusted"),
        (None, None, "deleted"),
        (trust_stubs.IMPOSTOR, "vergil-user", "wrong-type"),
    ],
)
def test_rollup_stops_on_outsider_close(
    monkeypatch: pytest.MonkeyPatch, closed: IssueRef, actor: Any, login: str | None, cause: str
) -> None:
    # A close by an untrusted actor is not a close: the rollup stops before any
    # write, whether it is the task's own close or a sibling's.
    graph = _finite_graph(monkeypatch)
    graph.layer.closers[(f"{closed.owner}/{closed.repo}", closed.number)] = actor
    with pytest.raises(trust.UntrustedContentError) as excinfo:
        epics.rollup(TASK)
    assert graph.events == []
    item = excinfo.value.item
    assert (item.repo, item.number) == (f"{closed.owner}/{closed.repo}", closed.number)
    assert (item.kind, item.field, item.login, item.cause) == ("event", "close", login, cause)
    assert item.at == trust_stubs.EDITED


def test_rollup_stops_on_outsider_close_before_the_drain(layer: FakeItems) -> None:
    # A standing epic's drain acts on the task's close too: an untrusted close
    # moves nothing.
    layer.closers[("org/.github", 101)] = trust_stubs.OUTSIDER
    task = IssueRef("org", ".github", 101)
    with (
        patch("vergil_tooling.lib.epics.parent_of", return_value=IssueRef("org", ".github", 40)),
        patch("vergil_tooling.lib.epics.is_epic", return_value=True),
        patch("vergil_tooling.lib.epics._container_parent", return_value=None),
        patch("vergil_tooling.lib.epics._labels", return_value={"epic", "intake"}),
        patch("vergil_tooling.lib.epics.drain_standing_child") as mock_drain,
        pytest.raises(trust.UntrustedContentError),
    ):
        epics.rollup(task)
    mock_drain.assert_not_called()


def test_rollup_proxy_reads_no_close(layer: FakeItems) -> None:
    # A proxy is never rolled up, so its child's close is not read.
    with (
        patch("vergil_tooling.lib.epics.parent_of", return_value=EPIC),
        patch("vergil_tooling.lib.epics.is_epic", return_value=True),
        patch("vergil_tooling.lib.epics._container_parent", return_value=None),
        patch("vergil_tooling.lib.epics._labels", return_value={"epic", "proxy"}),
        patch("vergil_tooling.lib.github.run") as mock_run,
    ):
        epics.rollup(TASK)
    mock_run.assert_not_called()
    assert layer.event_reads == []


def test_rollup_holds_epic_open_while_validation_child_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A validation task is a normal open child; the rollup must not close the epic
    # while it is open. This locks in the "validation gates epic closure" guarantee
    # that the whole post-merge-validation framework depends on.
    graph = _finite_graph(monkeypatch, sibling="OPEN")
    graph.issues[SIBLING].labels = ["validation"]
    epics.rollup(TASK)
    assert graph.events == []  # epic stays open — a validation child is still open


def test_rollup_repo_epic_archives_into_own_bucket() -> None:
    # A repo's ad-hoc epic lives in <org>/.github (so parent.repo is
    # ".github"), but the archive target must come from the epic TITLE's bare
    # name — the child is filed into <org>/some-repo, NOT the ".github" bucket
    # (#2709). ``some-repo`` is a real repo, so the drain proceeds.
    task = IssueRef("org", ".github", 101)
    live = IssueRef("org", ".github", 40)
    arch = IssueRef("org", "some-repo", 88)
    with (
        patch("vergil_tooling.lib.epics.parent_of", return_value=live),
        patch("vergil_tooling.lib.epics._container_parent", return_value=None),
        patch("vergil_tooling.lib.epics._labels", return_value={"epic", "ad-hoc"}),
        patch("vergil_tooling.lib.epics._issue_title", return_value="Epic (ad hoc): some-repo"),
        patch("vergil_tooling.lib.github.repo_exists", return_value=True) as mock_exists,
        patch("vergil_tooling.lib.epics._issue_closed_at", return_value="2026-05-01T00:00:00Z"),
        patch("vergil_tooling.lib.epics.resolve_epic_home", return_value="org/.github"),
        patch(
            "vergil_tooling.lib.epics.ensure_writable_standing_archive", return_value=arch
        ) as mock_ens,
        patch("vergil_tooling.lib.epics._reparent_child") as mock_reparent,
    ):
        epics.rollup(task)
    mock_exists.assert_called_once_with("org", "some-repo")
    mock_ens.assert_called_once_with(epics.ADHOC, "org/.github", "some-repo", "2026-Q2")
    mock_reparent.assert_called_once_with(arch, task)


def test_rollup_dotgithub_own_epic_unchanged() -> None:
    # Regression guard: the .github repo's OWN ad-hoc epic has bare ".github",
    # so the target resolves to "org/.github" exactly as before — the one case
    # the old parent.repo-based path got right.
    task = IssueRef("org", ".github", 101)
    live = IssueRef("org", ".github", 40)
    arch = IssueRef("org", ".github", 88)
    with (
        patch("vergil_tooling.lib.epics.parent_of", return_value=live),
        patch("vergil_tooling.lib.epics._container_parent", return_value=None),
        patch("vergil_tooling.lib.epics._labels", return_value={"epic", "ad-hoc"}),
        patch("vergil_tooling.lib.epics._issue_title", return_value="Epic (ad hoc): .github"),
        patch("vergil_tooling.lib.github.repo_exists", return_value=True) as mock_exists,
        patch("vergil_tooling.lib.epics._issue_closed_at", return_value="2026-05-01T00:00:00Z"),
        patch("vergil_tooling.lib.epics.resolve_epic_home", return_value="org/.github"),
        patch(
            "vergil_tooling.lib.epics.ensure_writable_standing_archive", return_value=arch
        ) as mock_ens,
        patch("vergil_tooling.lib.epics._reparent_child") as mock_reparent,
        patch("vergil_tooling.lib.epics._add_child") as mock_add,
        patch("vergil_tooling.lib.epics._remove_child") as mock_rm,
    ):
        epics.rollup(task)
    mock_exists.assert_called_once_with("org", ".github")
    mock_ens.assert_called_once_with(epics.ADHOC, "org/.github", ".github", "2026-Q2")
    # Atomic single-parent-safe re-parent — no separate add/remove (#2691).
    mock_reparent.assert_called_once_with(arch, task)
    mock_add.assert_not_called()
    mock_rm.assert_not_called()


def test_rollup_skips_non_repo_adhoc_epic() -> None:
    # A non-repo special epic (its bare name is a prose description, not a repo)
    # is skipped: the space in the bare name fast-rejects before any API call,
    # so nothing is archived or re-parented (#2709).
    task = IssueRef("org", ".github", 101)
    live = IssueRef("org", ".github", 40)
    title = "Epic (ad hoc): Lab lifecycle reliability — cold rebuild / boot / repoint / deploy"
    with (
        patch("vergil_tooling.lib.epics.parent_of", return_value=live),
        patch("vergil_tooling.lib.epics._container_parent", return_value=None),
        patch("vergil_tooling.lib.epics._labels", return_value={"epic", "ad-hoc"}),
        patch("vergil_tooling.lib.epics._issue_title", return_value=title),
        patch("vergil_tooling.lib.github.repo_exists") as mock_exists,
        patch("vergil_tooling.lib.epics.ensure_writable_standing_archive") as mock_ens,
        patch("vergil_tooling.lib.epics._reparent_child") as mock_reparent,
    ):
        epics.rollup(task)
    mock_exists.assert_not_called()  # fast-rejected on the space, no API probe
    mock_ens.assert_not_called()
    mock_reparent.assert_not_called()


def test_rollup_noop_when_parent_is_adhoc_archive() -> None:
    # A stamped archive (new-form title) is terminal: the archive_re(ADHOC) guard
    # short-circuits the drain even if the archive still carries the epic label.
    task = IssueRef("org", ".github", 101)
    with (
        patch("vergil_tooling.lib.epics.parent_of", return_value=IssueRef("org", ".github", 88)),
        patch("vergil_tooling.lib.epics._container_parent", return_value=None),
        patch("vergil_tooling.lib.epics._labels", return_value={"epic", "ad-hoc"}),
        patch(
            "vergil_tooling.lib.epics._issue_title",
            return_value="Archive (ad hoc): .github — 2026-Q2",
        ),
        patch("vergil_tooling.lib.epics._reparent_child") as mock_reparent,
    ):
        epics.rollup(task)
    mock_reparent.assert_not_called()


def test_rollup_noop_when_closed_child_lacks_closed_at() -> None:
    # Defensive: a rollup event with no resolvable closed_at drains nothing.
    live = IssueRef("org", ".github", 40)
    with (
        patch("vergil_tooling.lib.epics.parent_of", return_value=live),
        patch("vergil_tooling.lib.epics._container_parent", return_value=None),
        patch("vergil_tooling.lib.epics._labels", return_value={"epic", "ad-hoc"}),
        patch("vergil_tooling.lib.epics._issue_title", return_value="Epic (ad hoc): .github"),
        patch("vergil_tooling.lib.github.repo_exists", return_value=True),
        patch("vergil_tooling.lib.epics._issue_closed_at", return_value=""),
        patch("vergil_tooling.lib.epics.ensure_writable_standing_archive") as mock_ens,
        patch("vergil_tooling.lib.epics._reparent_child") as mock_reparent,
    ):
        epics.rollup(TASK)
    mock_ens.assert_not_called()
    mock_reparent.assert_not_called()


def test_rollup_skips_reparent_when_archive_is_the_live_epic() -> None:
    # Defensive guard: if the resolved archive is the live epic itself, never
    # re-parent the child into its own parent (_reparent_child skipped).
    live = IssueRef("org", ".github", 40)
    with (
        patch("vergil_tooling.lib.epics.parent_of", return_value=live),
        patch("vergil_tooling.lib.epics._container_parent", return_value=None),
        patch("vergil_tooling.lib.epics._labels", return_value={"epic", "ad-hoc"}),
        patch("vergil_tooling.lib.epics._issue_title", return_value="Epic (ad hoc): .github"),
        patch("vergil_tooling.lib.github.repo_exists", return_value=True),
        patch("vergil_tooling.lib.epics._issue_closed_at", return_value="2026-05-01T00:00:00Z"),
        patch("vergil_tooling.lib.epics.resolve_epic_home", return_value="org/.github"),
        patch("vergil_tooling.lib.epics.ensure_writable_standing_archive", return_value=live),
        patch("vergil_tooling.lib.epics._reparent_child") as mock_reparent,
    ):
        epics.rollup(TASK)
    mock_reparent.assert_not_called()


@contextlib.contextmanager
def _adhoc_drain() -> Generator[None]:
    """Patch the reads of an ad-hoc drain of TASK, whose live epic is org/.github#40."""
    with (
        patch("vergil_tooling.lib.epics.parent_of", return_value=EPIC),
        patch("vergil_tooling.lib.epics._container_parent", return_value=None),
        patch("vergil_tooling.lib.epics._labels", return_value={"epic", "ad-hoc"}),
        patch("vergil_tooling.lib.epics._issue_title", return_value="Epic (ad hoc): repo-a"),
        patch("vergil_tooling.lib.github.repo_exists", return_value=True),
        patch("vergil_tooling.lib.epics._issue_closed_at", return_value="2026-11-22T17:01:58Z"),
        patch("vergil_tooling.lib.epics.resolve_epic_home", return_value="org/.github"),
    ):
        yield


_ARCHIVED_REFUSAL = github.GitHubAPIError(
    1,
    ["gh", "api", "graphql"],
    output='{"data":{"addSubIssue":null},"errors":[{"type":"UNPROCESSABLE",'
    '"message":"Repository was archived so is read-only"}]}',
    stderr="gh: Repository was archived so is read-only",
)


def test_rollup_leaves_a_child_in_an_archived_repo_in_place(
    archived_repos: set[tuple[str, str]], capsys: pytest.CaptureFixture[str]
) -> None:
    # A retire archives the repo while its closes' rollup runs are queued; the
    # child is read-only, so the run reports it and succeeds, creating no
    # archive for it (#5212).
    archived_repos.add(("org", "repo-a"))
    with (
        _adhoc_drain(),
        patch("vergil_tooling.lib.epics.ensure_writable_standing_archive") as mock_ens,
        patch("vergil_tooling.lib.epics._reparent_child") as mock_reparent,
    ):
        epics.rollup(TASK)
    mock_ens.assert_not_called()
    mock_reparent.assert_not_called()
    out = capsys.readouterr().out
    assert "left org/repo-a#101 in place: its repo org/repo-a is archived" in out


def test_rollup_leaves_a_child_whose_repo_is_archived_during_the_move(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # The repo is archived between the check and the move: GitHub's read-only
    # refusal of the move is reported, and the run succeeds.
    arch = IssueRef("org", ".github", 88)
    with (
        _adhoc_drain(),
        patch("vergil_tooling.lib.epics.ensure_writable_standing_archive", return_value=arch),
        patch(
            "vergil_tooling.lib.epics._reparent_child", side_effect=_ARCHIVED_REFUSAL
        ) as mock_reparent,
    ):
        epics.rollup(TASK)
    mock_reparent.assert_called_once_with(arch, TASK)
    assert "left org/repo-a#101 in place" in capsys.readouterr().out


def test_rollup_fails_on_any_other_failure_to_move_a_child() -> None:
    arch = IssueRef("org", ".github", 88)
    other = github.GitHubAPIError(
        1, ["gh", "api", "graphql"], stderr="gh: Sub issue may only have one parent"
    )
    with (
        _adhoc_drain(),
        patch("vergil_tooling.lib.epics.ensure_writable_standing_archive", return_value=arch),
        patch("vergil_tooling.lib.epics._reparent_child", side_effect=other),
        pytest.raises(github.GitHubAPIError, match="Sub issue may only have one parent"),
    ):
        epics.rollup(TASK)


def test_rollup_fails_when_the_archived_check_fails() -> None:
    # The archived-state read is fail-loud: its error is never taken as "not archived".
    failure = github.GitHubAPIError(1, ["gh", "repo", "view"], stderr="HTTP 502: Bad Gateway")
    with (
        _adhoc_drain(),
        patch("vergil_tooling.lib.github.repo_is_archived", side_effect=failure),
        patch("vergil_tooling.lib.epics._reparent_child") as mock_reparent,
        pytest.raises(github.GitHubAPIError, match="Bad Gateway"),
    ):
        epics.rollup(TASK)
    mock_reparent.assert_not_called()


def test_rollup_skips_when_children_remain_open(monkeypatch: pytest.MonkeyPatch) -> None:
    graph = _finite_graph(monkeypatch, sibling="OPEN")
    epics.rollup(TASK)
    assert graph.events == []
    assert graph.issues[EPIC].state == "OPEN"


def test_rollup_noop_for_unmanaged_task() -> None:
    with (
        patch("vergil_tooling.lib.epics.parent_of", return_value=None),
        patch("vergil_tooling.lib.github.run") as mock_run,
    ):
        epics.rollup(TASK)
    mock_run.assert_not_called()


def test_rollup_noop_when_parent_not_epic() -> None:
    with (
        patch("vergil_tooling.lib.epics.parent_of", return_value=EPIC),
        patch("vergil_tooling.lib.epics.is_epic", return_value=False),
        patch("vergil_tooling.lib.github.run") as mock_run,
    ):
        epics.rollup(TASK)
    mock_run.assert_not_called()


# -- parse_issue_ref ---------------------------------------------------------


def test_parse_issue_ref_bare_uses_default_repo() -> None:
    assert epics.parse_issue_ref("#42", default_repo="org/repo") == IssueRef("org", "repo", 42)


def test_parse_issue_ref_cross_repo() -> None:
    ref = epics.parse_issue_ref("org/.github#40", default_repo="x/y")
    assert ref == IssueRef("org", ".github", 40)


def test_parse_issue_ref_malformed_raises() -> None:
    with pytest.raises(ValueError, match="not an issue ref"):
        epics.parse_issue_ref("not-a-ref", default_repo="org/repo")


def test_parse_issue_ref_no_repo_raises() -> None:
    with pytest.raises(ValueError, match="cannot resolve repo"):
        epics.parse_issue_ref("#42", default_repo="")


# -- _remove_child ------------------------------------------------------------


def test_remove_child_issues_removesubissue_mutation() -> None:
    with (
        patch("vergil_tooling.lib.epics._node_id", side_effect=["EPIC_ID", "TASK_ID"]),
        patch("vergil_tooling.lib.github.graphql") as mock_graphql,
    ):
        epics._remove_child(EPIC, TASK)
    mock_graphql.assert_called_once()
    assert "removeSubIssue" in mock_graphql.call_args.args[0]
    assert mock_graphql.call_args.kwargs == {"parent": "EPIC_ID", "child": "TASK_ID"}


# -- _reparent_child (atomic single-parent-safe move, #2691) ------------------


def test_reparent_mutation_uses_replace_parent() -> None:
    # GitHub's single-parent rule makes add-before-remove impossible; the atomic
    # move rides addSubIssue with replaceParent: true (issue #2691, proven live).
    assert "replaceParent: true" in epics._REPARENT_SUBISSUE


def test_reparent_child_issues_replace_parent_mutation() -> None:
    with (
        patch("vergil_tooling.lib.epics._node_id", side_effect=["ARCHIVE_ID", "TASK_ID"]),
        patch("vergil_tooling.lib.github.graphql") as mock_graphql,
    ):
        epics._reparent_child(EPIC, TASK)
    mock_graphql.assert_called_once()
    assert "replaceParent: true" in mock_graphql.call_args.args[0]
    assert mock_graphql.call_args.kwargs == {"parent": "ARCHIVE_ID", "child": "TASK_ID"}


# -- resolve_epic_ref / ensure_adhoc_epic ------------------------------------


def _adhoc_row(number: int, repo_bare: str = "tooling") -> dict[str, Any]:
    """A .github issue-list row for an ad-hoc epic titled for *repo_bare*."""
    return {"number": number, "title": f"Epic (ad hoc): {repo_bare}", "state": "OPEN"}


def test_resolve_epic_ref_adhoc_discovers_single_epic() -> None:
    with (
        patch("vergil_tooling.lib.epics.resolve_epic_home", return_value="org/.github"),
        patch("vergil_tooling.lib.github.read_json", return_value=[_adhoc_row(1972)]) as mock_list,
    ):
        assert epics.resolve_epic_ref("adhoc", repo="org/tooling") == IssueRef(
            "org", ".github", 1972
        )
    # discovery targets <org>/.github, filtering issues carrying epic + ad-hoc
    args = mock_list.call_args.args
    assert "org/.github" in args and "epic" in args and "ad-hoc" in args


def test_ensure_adhoc_epic_zero_creates_in_dotgithub() -> None:
    # When no ad-hoc epic exists, ensure creates it in <org>/.github, by title.
    created = "https://github.com/org/.github/issues/77"
    with (
        patch("vergil_tooling.lib.epics.resolve_epic_home", return_value="org/.github"),
        patch("vergil_tooling.lib.github.read_json", side_effect=[[], [_adhoc_row(77)]]),
        patch("vergil_tooling.lib.epics.ensure_labels"),
        patch("vergil_tooling.lib.github.create_issue", return_value=created) as mock_create,
    ):
        result = epics.ensure_adhoc_epic("org/tooling")
    assert result == IssueRef("org", ".github", 77)
    assert mock_create.call_args.kwargs["repo"] == "org/.github"
    assert mock_create.call_args.kwargs["labels"] == ["epic", "ad-hoc"]
    assert mock_create.call_args.kwargs["title"] == "Epic (ad hoc): tooling"


def test_ensure_adhoc_epic_for_dotgithub_itself() -> None:
    created = "https://github.com/org/.github/issues/5"
    with (
        patch("vergil_tooling.lib.github.read_json", side_effect=[[], [_adhoc_row(5, ".github")]]),
        patch("vergil_tooling.lib.epics.ensure_labels"),
        patch("vergil_tooling.lib.github.create_issue", return_value=created) as mock_create,
    ):
        assert epics.ensure_adhoc_epic("org/.github") == IssueRef("org", ".github", 5)
    assert mock_create.call_args.kwargs["title"] == "Epic (ad hoc): .github"


def test_ensure_adhoc_epic_reuses_existing_by_title() -> None:
    # Idempotent and title-disambiguated: the same-title epic is reused; a
    # different repo's ad-hoc epic in the same .github list is ignored.
    rows = [_adhoc_row(1972), {"number": 40, "title": "Epic (ad hoc): actions"}]
    with (
        patch("vergil_tooling.lib.epics.resolve_epic_home", return_value="org/.github"),
        patch("vergil_tooling.lib.github.read_json", return_value=rows),
        patch("vergil_tooling.lib.github.create_issue") as mock_create,
    ):
        assert epics.ensure_adhoc_epic("org/tooling") == IssueRef("org", ".github", 1972)
    mock_create.assert_not_called()


def test_ensure_adhoc_epic_multiple_same_title_raises() -> None:
    with (
        patch("vergil_tooling.lib.epics.resolve_epic_home", return_value="org/.github"),
        patch(
            "vergil_tooling.lib.github.read_json",
            return_value=[_adhoc_row(1), _adhoc_row(2)],
        ),
        pytest.raises(ValueError, match="multiple ad-hoc epics"),
    ):
        epics.ensure_adhoc_epic("org/tooling")


def test_find_epic_by_title_ambiguity_names_every_match_lowest_first() -> None:
    # The ambiguity error is still a ValueError, and carries the matching refs.
    with (
        patch(
            "vergil_tooling.lib.github.read_json",
            return_value=[_adhoc_row(7), _adhoc_row(3)],
        ),
        pytest.raises(epics.EpicTitleAmbiguousError, match=r"\(#7, #3\)") as excinfo,
    ):
        epics._find_epic_by_title("org/.github", "Epic (ad hoc): tooling")
    assert isinstance(excinfo.value, ValueError)
    assert excinfo.value.refs == (IssueRef("org", ".github", 3), IssueRef("org", ".github", 7))


def test_resolve_epic_ref_explicit_validates_epic() -> None:
    with (
        patch("vergil_tooling.lib.epics._container_parent", return_value=None),
        patch("vergil_tooling.lib.epics._labels", return_value={"epic"}),
    ):
        assert epics.resolve_epic_ref("org/.github#40", repo="org/repo") == IssueRef(
            "org", ".github", 40
        )


def test_resolve_epic_ref_explicit_non_epic_raises() -> None:
    with (
        patch("vergil_tooling.lib.epics._container_parent", return_value=None),
        patch("vergil_tooling.lib.epics._labels", return_value=set()),
        pytest.raises(ValueError, match="not an epic"),
    ):
        epics.resolve_epic_ref("org/.github#123", repo="org/repo")


def test_resolve_epic_ref_bare_ref_homes_in_dotgithub() -> None:
    # A bare '#N' is read against the *task repo's* epic home, never the repo
    # itself: every task's epics live in <org>/.github (#3411).
    with (
        patch("vergil_tooling.lib.github.repo_exists", return_value=True),
        patch("vergil_tooling.lib.epics._container_parent", return_value=None),
        patch("vergil_tooling.lib.epics._labels", return_value={"epic"}) as mock_labels,
    ):
        epic = epics.resolve_epic_ref("#407", repo="org/tooling")
    assert epic == IssueRef("org", ".github", 407)
    mock_labels.assert_called_once_with(IssueRef("org", ".github", 407))


def test_resolve_epic_ref_qualified_ref_skips_home_resolution() -> None:
    # A fully qualified ref is taken as written: no home check at all.
    with (
        patch("vergil_tooling.lib.github.repo_exists") as mock_exists,
        patch("vergil_tooling.lib.epics._container_parent", return_value=None),
        patch("vergil_tooling.lib.epics._labels", return_value={"epic"}),
    ):
        assert epics.resolve_epic_ref("org/tooling#9", repo="org/lab") == IssueRef(
            "org", "tooling", 9
        )
    mock_exists.assert_not_called()


def test_qualify_epic_ref_home_check_error_propagates() -> None:
    # Fail loud: a failed home check never falls back to a guessed home.
    err = github.GitHubAPIError(1, "gh repo view", "boom")
    with (
        patch("vergil_tooling.lib.github._repo_probe", side_effect=err),
        pytest.raises(epics.EpicHomeError) as excinfo,
    ):
        epics.qualify_epic_ref("#12", repo="org/lab")
    assert excinfo.value.__cause__ is err


def test_qualify_epic_ref_rejects_malformed_ref() -> None:
    with pytest.raises(ValueError, match="not an issue ref"):
        epics.qualify_epic_ref("not-a-ref", repo="org/lab")


def test_ensure_adhoc_epic_repo_without_owner_raises() -> None:
    with pytest.raises(ValueError, match="cannot resolve repo for ad-hoc epic"):
        epics.ensure_adhoc_epic("tooling")


# -- ad-hoc archive finders (issue #2678) ------------------------------------


def test_find_standing_epic_adhoc_returns_none_when_absent() -> None:
    with (
        patch("vergil_tooling.lib.epics.resolve_epic_home", return_value="org/.github"),
        patch("vergil_tooling.lib.github.read_json", return_value=[]),
    ):
        assert epics.find_standing_epic(epics.ADHOC, "org/.github", "tooling") is None


def test_find_standing_epic_adhoc_reuses_existing_by_title() -> None:
    with (
        patch("vergil_tooling.lib.epics.resolve_epic_home", return_value="org/.github"),
        patch("vergil_tooling.lib.github.read_json", return_value=[_adhoc_row(1972)]),
        patch("vergil_tooling.lib.github.create_issue") as mock_create,
    ):
        assert epics.find_standing_epic(epics.ADHOC, "org/.github", "tooling") == IssueRef(
            "org", ".github", 1972
        )
    mock_create.assert_not_called()  # find never creates


def test_adhoc_home_repo_without_owner_raises() -> None:
    with pytest.raises(ValueError, match="cannot resolve repo for ad-hoc epic"):
        epics._adhoc_home("tooling")


def test_find_epic_by_title_prefer_oldest_returns_lowest() -> None:
    # Two open rows share the archive title (the list-consistency race that
    # produced duplicate archives). With prefer_oldest the lowest-numbered wins;
    # without it the ambiguity still raises (live-epic finders keep that guard).
    title = "Epic (ad hoc): tooling — 2026-Q3"
    rows = [{"number": 91, "title": title}, {"number": 88, "title": title}]
    with patch("vergil_tooling.lib.github.read_json", return_value=rows):
        assert epics._find_epic_by_title("org/.github", title, prefer_oldest=True) == IssueRef(
            "org", ".github", 88
        )
    with (
        patch("vergil_tooling.lib.github.read_json", return_value=rows),
        pytest.raises(ValueError, match="multiple ad-hoc epics"),
    ):
        epics._find_epic_by_title("org/.github", title)


def test_ensure_adhoc_archive_reuses_oldest_duplicate() -> None:
    # Duplicate archives already exist; ensure_adhoc_archive reuses the oldest
    # (lowest-numbered) and never creates another.
    title = "Archive (ad hoc): tooling — 2026-Q3"
    rows = [{"number": 91, "title": title}, {"number": 88, "title": title}]
    with (
        patch("vergil_tooling.lib.epics.resolve_epic_home", return_value="org/.github"),
        patch("vergil_tooling.lib.github.read_json", return_value=rows),
        patch("vergil_tooling.lib.github.create_issue") as mock_create,
    ):
        assert epics.ensure_standing_archive(
            epics.ADHOC, "org/.github", "tooling", "2026-Q3"
        ) == IssueRef("org", ".github", 88)
    mock_create.assert_not_called()


def test_ensure_adhoc_archive_creates_stamped_title() -> None:
    created = "https://github.com/org/.github/issues/88"
    with (
        patch("vergil_tooling.lib.epics.resolve_epic_home", return_value="org/.github"),
        patch("vergil_tooling.lib.github.read_json", return_value=[]),
        patch("vergil_tooling.lib.epics.ensure_labels"),
        patch("vergil_tooling.lib.github.create_issue", return_value=created) as mock_create,
    ):
        ref = epics.ensure_standing_archive(epics.ADHOC, "org/.github", "tooling", "2026-Q3")
    assert ref == IssueRef("org", ".github", 88)
    assert mock_create.call_args.kwargs["title"] == "Archive (ad hoc): tooling — 2026-Q3"
    assert mock_create.call_args.kwargs["labels"] == ["archive", "ad-hoc"]


def test_ensure_adhoc_archive_reuses_existing_stamped() -> None:
    rows = [{"number": 88, "title": "Archive (ad hoc): tooling — 2026-Q3"}]
    with (
        patch("vergil_tooling.lib.epics.resolve_epic_home", return_value="org/.github"),
        patch("vergil_tooling.lib.github.read_json", return_value=rows),
        patch("vergil_tooling.lib.github.create_issue") as mock_create,
    ):
        assert epics.ensure_standing_archive(
            epics.ADHOC, "org/.github", "tooling", "2026-Q3"
        ) == IssueRef("org", ".github", 88)
    mock_create.assert_not_called()


def test_list_open_adhoc_archives_parses_quarter() -> None:
    rows = [
        {"number": 88, "title": "Archive (ad hoc): tooling — 2026-Q2"},
        {"number": 90, "title": "Epic (ad hoc): tooling"},  # live, not an archive
        {"number": 91, "title": "Archive (ad hoc): tooling — 2026-Q3"},
    ]
    with patch("vergil_tooling.lib.github.read_json", return_value=rows):
        got = epics.list_open_standing_archives(epics.ADHOC, "org/.github")
    assert (IssueRef("org", ".github", 88), "2026-Q2") in got
    assert (IssueRef("org", ".github", 91), "2026-Q3") in got
    assert all(q for _, q in got) and len(got) == 2


# -- archive rename: recognizers and parameterized title search (Task 2) ------


def test_archive_regex_matches_new_form_only() -> None:
    assert epics.archive_re(epics.ADHOC).match("Archive (ad hoc): tooling — 2026-Q3")
    # Live epic and legacy archive titles must NOT match the new-form regex.
    assert epics.archive_re(epics.ADHOC).match("Epic (ad hoc): tooling") is None
    assert epics.archive_re(epics.ADHOC).match("Epic (ad hoc): tooling — 2026-Q3") is None


def test_legacy_archive_regex_matches_old_form_only() -> None:
    m = epics._LEGACY_ADHOC_ARCHIVE_RE.match("Epic (ad hoc): tooling — 2026-Q3")
    assert m and m.group("bare") == "tooling" and m.group("quarter") == "2026-Q3"
    assert epics._LEGACY_ADHOC_ARCHIVE_RE.match("Archive (ad hoc): tooling — 2026-Q3") is None
    assert epics._LEGACY_ADHOC_ARCHIVE_RE.match("Epic (ad hoc): tooling") is None


def test_find_epic_by_title_uses_supplied_labels() -> None:
    title = "Archive (ad hoc): tooling — 2026-Q3"
    rows = [{"number": 42, "title": title}]
    with patch("vergil_tooling.lib.github.read_json", return_value=rows) as mock_list:
        got = epics._find_epic_by_title("org/.github", title, labels=("archive", "ad-hoc"))
    assert got == IssueRef("org", ".github", 42)
    # The label filters passed to gh reflect the supplied labels, not epic+ad-hoc.
    args = list(mock_list.call_args.args)
    assert "archive" in args and "ad-hoc" in args and "epic" not in args


def _fake_issue_list(rows: list[dict[str, Any]]) -> Callable[..., list[dict[str, Any]]]:
    """A ``gh issue list`` stand-in that pages like gh: newest first, ``--limit`` rows.

    gh returns at most 30 rows when no ``--limit`` is passed (#3822).
    """

    def fake(*args: str) -> list[dict[str, Any]]:
        limit = int(args[args.index("--limit") + 1]) if "--limit" in args else 30
        newest_first = sorted(rows, key=lambda r: int(r["number"]), reverse=True)
        return newest_first[:limit]

    return fake


def test_find_epic_by_title_sees_an_epic_past_row_30() -> None:
    # 31 open ad-hoc epics; the one we want is the oldest, so it sits at row 31
    # of gh's newest-first list and a default-30 page never shows it.
    target = {"number": 100, "title": "Epic (ad hoc): tooling"}
    newer = [{"number": 200 + i, "title": f"Epic (ad hoc): repo-{i}"} for i in range(30)]
    fake_list = _fake_issue_list([target, *newer])
    with patch("vergil_tooling.lib.github.read_json", side_effect=fake_list):
        got = epics._find_epic_by_title("org/.github", "Epic (ad hoc): tooling")
    assert got == IssueRef("org", ".github", 100)


def test_ensure_standing_epic_reuses_an_epic_past_row_30() -> None:
    # The duplicate the paging bug causes: an existing epic past row 30 must be
    # reused, never shadowed by a freshly created one.
    target = {"number": 100, "title": "Epic (ad hoc): tooling", "state": "OPEN"}
    newer = [{"number": 200 + i, "title": f"Epic (ad hoc): repo-{i}"} for i in range(30)]
    fake_list = _fake_issue_list([target, *newer])
    with (
        patch("vergil_tooling.lib.github.read_json", side_effect=fake_list),
        patch("vergil_tooling.lib.github.create_issue") as mock_create,
    ):
        got = epics.ensure_standing_epic(epics.ADHOC, "org/.github", "tooling")
    assert got == IssueRef("org", ".github", 100)
    mock_create.assert_not_called()


def test_find_epic_by_title_refuses_a_list_that_may_be_truncated() -> None:
    # A result as long as the limit may hide further rows, so "not found" cannot
    # be trusted: the lookup fails loudly instead of returning None.
    limit = epics.EPIC_TITLE_LIST_LIMIT
    rows = [{"number": i, "title": f"Epic (ad hoc): repo-{i}"} for i in range(1, limit + 1)]
    with (
        patch("vergil_tooling.lib.github.read_json", side_effect=_fake_issue_list(rows)),
        pytest.raises(epics.EpicListTruncatedError, match=rf"{limit}\+ open"),
    ):
        epics._find_epic_by_title("org/.github", "Epic (ad hoc): tooling")


def test_find_epic_by_title_refuses_truncation_even_when_the_title_is_listed() -> None:
    # A match in a full page does not rule out a same-titled duplicate beyond it.
    limit = epics.EPIC_TITLE_LIST_LIMIT
    rows = [{"number": i, "title": f"Epic (ad hoc): repo-{i}"} for i in range(1, limit)]
    rows.append({"number": limit, "title": "Epic (ad hoc): tooling"})
    with (
        patch("vergil_tooling.lib.github.read_json", side_effect=_fake_issue_list(rows)),
        pytest.raises(epics.EpicListTruncatedError),
    ):
        epics._find_epic_by_title("org/.github", "Epic (ad hoc): tooling")


def test_find_epic_by_title_accepts_a_list_one_short_of_the_limit() -> None:
    limit = epics.EPIC_TITLE_LIST_LIMIT
    rows = [{"number": i, "title": f"Epic (ad hoc): repo-{i}"} for i in range(1, limit)]
    with patch("vergil_tooling.lib.github.read_json", side_effect=_fake_issue_list(rows)):
        assert epics._find_epic_by_title("org/.github", "Epic (ad hoc): tooling") is None


# -- the other bounded lookups (#4038) -----------------------------------------


def test_refuse_truncated_passes_a_list_one_short_of_the_limit() -> None:
    epics.refuse_truncated([{}] * 4, 5, "the listing")


def test_refuse_truncated_raises_at_the_limit() -> None:
    with pytest.raises(epics.EpicListTruncatedError, match="the listing reached its 5-row limit"):
        epics.refuse_truncated([{}] * 5, 5, "the listing")


def _archive_rows(count: int) -> list[dict[str, Any]]:
    return [
        {"number": i, "title": f"Archive (ad hoc): repo-{i} — 2026-Q3"} for i in range(1, count + 1)
    ]


def test_open_standing_archive_rows_sees_an_archive_past_row_30() -> None:
    fake_list = _fake_issue_list(_archive_rows(31))
    with patch("vergil_tooling.lib.github.read_json", side_effect=fake_list):
        rows = epics._open_standing_archive_rows(epics.ADHOC, "org/.github")
    assert sorted(number for number, _ in rows) == list(range(1, 32))


def test_open_standing_archive_rows_refuses_a_list_that_may_be_truncated() -> None:
    fake_list = _fake_issue_list(_archive_rows(epics.LISTING_LIMIT))
    with (
        patch("vergil_tooling.lib.github.read_json", side_effect=fake_list),
        pytest.raises(epics.EpicListTruncatedError, match="archives of org/.github"),
    ):
        epics._open_standing_archive_rows(epics.ADHOC, "org/.github")


def _reflink_hits(count: int) -> list[dict[str, Any]]:
    return [
        {
            "number": i,
            "state": "OPEN",
            "repository": {"nameWithOwner": "org/repo-a"},
            "body": f"Parent: {EPIC.slug}",
        }
        for i in range(1, count + 1)
    ]


def test_reflink_child_states_sees_a_child_past_hit_30(layer: FakeItems) -> None:
    fake_search = _fake_issue_list(_mirror(layer, _reflink_hits(31)))
    with patch("vergil_tooling.lib.github.read_json", side_effect=fake_search):
        states = epics._reflink_child_states(EPIC)
    assert sorted(s.ref.number for s in states) == list(range(1, 32))


def test_reflink_child_states_refuses_a_search_that_may_be_truncated() -> None:
    hits = _reflink_hits(epics.LISTING_LIMIT)
    with (
        patch("vergil_tooling.lib.github.read_json", side_effect=_fake_issue_list(hits)),
        pytest.raises(epics.EpicListTruncatedError, match="reflink search"),
    ):
        epics._reflink_child_states(EPIC)


def _legacy_archives(count: int) -> list[dict[str, Any]]:
    return [
        {"number": i, "title": f"Epic (ad hoc): repo-{i} — 2026-Q1"} for i in range(1, count + 1)
    ]


def test_plan_normalize_adhoc_sees_an_archive_past_row_500() -> None:
    with (
        patch("vergil_tooling.lib.github.list_org_repos", return_value=[]),
        patch(
            "vergil_tooling.lib.github.read_json",
            side_effect=_fake_issue_list(_legacy_archives(501)),
        ),
    ):
        plan = epics.plan_normalize_adhoc("org")
    assert sorted(c.ref.number for c in plan) == list(range(1, 502))


def test_plan_normalize_adhoc_refuses_a_list_that_may_be_truncated() -> None:
    rows = _legacy_archives(epics.LISTING_LIMIT)
    with (
        patch("vergil_tooling.lib.github.list_org_repos", return_value=[]),
        patch("vergil_tooling.lib.github.read_json", side_effect=_fake_issue_list(rows)),
        pytest.raises(epics.EpicListTruncatedError, match="ad-hoc issues of org/.github"),
    ):
        epics.plan_normalize_adhoc("org")


# -- archive rename: rollup no-ops under a converted archive parent (Task 3) ---


def test_rollup_noop_for_child_under_archive_parent() -> None:
    # A converted archive is not epic-labelled, so rollup returns without draining.
    task = IssueRef("org", ".github", 200)
    archive = IssueRef("org", ".github", 88)
    with (
        patch("vergil_tooling.lib.epics.parent_of", return_value=archive),
        patch("vergil_tooling.lib.epics._container_parent", return_value=None),
        patch("vergil_tooling.lib.epics._labels", return_value={"archive", "ad-hoc"}),
        patch("vergil_tooling.lib.epics.ensure_standing_archive") as mock_ensure,
        patch("vergil_tooling.lib.epics._reparent_child") as mock_reparent,
    ):
        epics.rollup(task)
    mock_ensure.assert_not_called()
    mock_reparent.assert_not_called()


# -- archive rename: self-healing creation (Task 4) ---------------------------


def test_normalize_archive_in_place_edits_title_and_labels() -> None:
    ref = IssueRef("org", ".github", 88)
    with (
        patch("vergil_tooling.lib.epics.ensure_labels") as mock_ensure,
        patch("vergil_tooling.lib.github.run") as mock_run,
    ):
        epics._normalize_archive_in_place(ref, "Archive (ad hoc): tooling — 2026-Q3")
    # Two edits, 'archive' added on its own first (#3817): a failure after it
    # leaves the issue labelled archive (top-level) and still legacy-matched.
    assert [list(c.args) for c in mock_run.call_args_list] == [
        ["issue", "edit", "88", "--repo", "org/.github", "--add-label", "archive"],
        [
            "issue",
            "edit",
            "88",
            "--repo",
            "org/.github",
            "--title",
            "Archive (ad hoc): tooling — 2026-Q3",
            "--remove-label",
            "epic",
        ],
    ]
    # The 'archive' label is self-healed in the target repo before it is applied,
    # so a not-yet-migrated org's .github does not fail with 'archive' not found.
    mock_ensure.assert_called_once_with("org/.github", ("archive",))


def test_normalize_archive_in_place_stops_before_retitle_when_label_add_fails() -> None:
    ref = IssueRef("org", ".github", 88)
    with (
        patch("vergil_tooling.lib.epics.ensure_labels"),
        patch(
            "vergil_tooling.lib.github.run",
            side_effect=github.GitHubAPIError(1, "gh issue edit", "", "boom"),
        ) as mock_run,
        pytest.raises(github.GitHubAPIError),
    ):
        epics._normalize_archive_in_place(ref, "Archive (ad hoc): tooling — 2026-Q3")
    # The issue keeps its legacy title and 'epic' label, so it is never orphaned.
    mock_run.assert_called_once()
    assert "--title" not in mock_run.call_args.args


def test_ensure_adhoc_archive_create_self_heals_labels() -> None:
    # The create branch ensures 'archive'+'ad-hoc' exist before creating the
    # archive issue, so the org's .github self-heals rather than failing.
    created = "https://github.com/org/.github/issues/88"
    with (
        patch("vergil_tooling.lib.epics.resolve_epic_home", return_value="org/.github"),
        patch("vergil_tooling.lib.github.read_json", return_value=[]),
        patch("vergil_tooling.lib.epics.ensure_labels") as mock_ensure,
        patch("vergil_tooling.lib.github.create_issue", return_value=created),
    ):
        epics.ensure_standing_archive(epics.ADHOC, "org/.github", "tooling", "2026-Q3")
    mock_ensure.assert_called_once_with("org/.github", ("archive", "ad-hoc"))


def test_ensure_adhoc_epic_create_self_heals_labels() -> None:
    # The create branch ensures 'epic'+'ad-hoc' exist before creating the epic.
    created = "https://github.com/org/.github/issues/77"
    with (
        patch("vergil_tooling.lib.epics.resolve_epic_home", return_value="org/.github"),
        patch("vergil_tooling.lib.github.read_json", side_effect=[[], [_adhoc_row(77)]]),
        patch("vergil_tooling.lib.epics.ensure_labels") as mock_ensure,
        patch("vergil_tooling.lib.github.create_issue", return_value=created),
    ):
        epics.ensure_adhoc_epic("org/tooling")
    mock_ensure.assert_called_once_with("org/.github", ["epic", "ad-hoc"])


def test_ensure_adhoc_archive_heals_legacy_in_place() -> None:
    # No new-form archive exists, but a legacy one does: heal it, don't create.
    def fake_find(
        home: str,
        title: str,
        *,
        prefer_oldest: bool = False,
        labels: tuple[str, ...] = ("epic", "ad-hoc"),
    ) -> IssueRef | None:
        if tuple(labels) == ("archive", "ad-hoc"):
            return None  # no new-form archive yet
        if title == "Epic (ad hoc): tooling — 2026-Q3":
            return IssueRef("org", ".github", 88)  # legacy archive found
        return None

    with (
        patch("vergil_tooling.lib.epics.resolve_epic_home", return_value="org/.github"),
        patch("vergil_tooling.lib.epics._find_epic_by_title", side_effect=fake_find),
        patch("vergil_tooling.lib.epics._normalize_archive_in_place") as mock_heal,
        patch("vergil_tooling.lib.github.create_issue") as mock_create,
    ):
        got = epics.ensure_standing_archive(epics.ADHOC, "org/.github", "tooling", "2026-Q3")
    assert got == IssueRef("org", ".github", 88)
    mock_heal.assert_called_once_with(
        IssueRef("org", ".github", 88), "Archive (ad hoc): tooling — 2026-Q3"
    )
    mock_create.assert_not_called()


# -- archive rename: org-wide normalize sweep (Task 5) ------------------------


def test_plan_normalize_scans_dotgithub_and_finds_legacy_all_states() -> None:
    # Every repo's ad-hoc archives live in <org>/.github: one listing, all states.
    rows = [
        # legacy archive (closed) -> converts
        {"number": 88, "title": "Epic (ad hoc): tooling — 2026-Q2", "state": "CLOSED"},
        # live epic (unstamped) -> never matches
        {"number": 90, "title": "Epic (ad hoc): tooling", "state": "OPEN"},
        # already migrated (new form) -> skipped
        {"number": 91, "title": "Archive (ad hoc): actions — 2026-Q3", "state": "OPEN"},
    ]
    with patch("vergil_tooling.lib.github.read_json", return_value=rows) as mock_list:
        plan = epics.plan_normalize_adhoc("org")
    args = mock_list.call_args.args
    assert args[args.index("--repo") + 1] == "org/.github"
    assert args[args.index("--state") + 1] == "all"
    mock_list.assert_called_once()
    assert [(c.ref, c.new_title) for c in plan] == [
        (IssueRef("org", ".github", 88), "Archive (ad hoc): tooling — 2026-Q2")
    ]


def test_apply_normalize_calls_in_place_for_each() -> None:
    ref = IssueRef("org", ".github", 88)
    new_title = "Archive (ad hoc): tooling — 2026-Q2"
    conv = [epics.ArchiveConversion(ref, "old", new_title)]
    with patch("vergil_tooling.lib.epics._normalize_archive_in_place") as mock_heal:
        epics.apply_normalize(conv)
    mock_heal.assert_called_once_with(ref, new_title)


def test_normalize_adhoc_archives_dry_run_does_not_mutate() -> None:
    with (
        patch("vergil_tooling.lib.epics.plan_normalize_adhoc", return_value=[]) as mock_plan,
        patch("vergil_tooling.lib.epics.apply_normalize") as mock_apply,
    ):
        out = epics.normalize_adhoc_archives("org", apply=False)
    assert out == []
    mock_plan.assert_called_once_with("org")
    mock_apply.assert_not_called()


def test_normalize_adhoc_archives_apply_executes_conversions() -> None:
    conv = [
        epics.ArchiveConversion(
            IssueRef("org", ".github", 88), "old", "Archive (ad hoc): tooling — 2026-Q2"
        )
    ]
    with (
        patch("vergil_tooling.lib.epics.plan_normalize_adhoc", return_value=conv),
        patch("vergil_tooling.lib.epics.apply_normalize") as mock_apply,
    ):
        out = epics.normalize_adhoc_archives("org", apply=True)
    assert out == conv
    mock_apply.assert_called_once_with(conv)


def test_plan_normalize_skips_non_dict_rows() -> None:
    # A non-dict row is skipped.
    rows = [None, {"number": 88, "title": "Epic (ad hoc): tooling — 2026-Q2"}]
    with patch("vergil_tooling.lib.github.read_json", return_value=rows):
        plan = epics.plan_normalize_adhoc("org")
    assert [(c.ref.repo, c.ref.number) for c in plan] == [(".github", 88)]


def test_plan_normalize_non_list_listing_yields_nothing() -> None:
    # A listing that is not a list yields nothing.
    with patch("vergil_tooling.lib.github.read_json", return_value={}):
        assert epics.plan_normalize_adhoc("org") == []


# -- resolve_epic_home (epic #130; every home is <org>/.github, epic .github#1476) --
def test_resolve_epic_home_dotgithub_short_circuits() -> None:
    # A ".github" target is its own home: nothing is probed.
    with patch("vergil_tooling.lib.epics.github.repo_exists") as exists:
        assert epics.resolve_epic_home("org", ".github") == "org/.github"
        exists.assert_not_called()


def test_resolve_epic_home_probes_only_org_dotgithub() -> None:
    # The home never depends on the repo itself: only <org>/.github is probed.
    with patch("vergil_tooling.lib.epics.github.repo_exists", return_value=True) as exists:
        assert epics.resolve_epic_home("o", "r") == "o/.github"
    exists.assert_called_once_with("o", ".github")


_NO_REPO = "GraphQL: Could not resolve to a Repository with the name 'owner/.github'."


def test_resolve_epic_home_missing_dotgithub_keeps_3643_message() -> None:
    # An owner with no .github is refused up front, naming the repo to create,
    # never with a visibility error or a silent self-home (#3643).
    with (
        patch(
            "vergil_tooling.lib.github._repo_probe",
            side_effect=github.GitHubAPIError(1, "cmd", "", _NO_REPO),
        ),
        pytest.raises(epics.EpicHomeError) as excinfo,
    ):
        epics.resolve_epic_home("o", "r")
    assert str(excinfo.value) == (
        "the epics and queues of o/r live in o/.github, which does not exist; "
        "create the o/.github repository and try again"
    )


def test_resolve_epic_home_fails_loud() -> None:
    # Any other failed check is a clear EpicHomeError, never a traceback.
    err = github.GitHubAPIError(1, "cmd", "", "HTTP 502: boom")
    with (
        patch("vergil_tooling.lib.github._repo_probe", side_effect=err),
        pytest.raises(epics.EpicHomeError, match=r"(?s)org/tooling:.*HTTP 502: boom") as excinfo,
    ):
        epics.resolve_epic_home("org", "tooling")
    assert excinfo.value.__cause__ is err


def test_resolve_epic_home_missing_token_is_not_rewrapped() -> None:
    # A missing token keeps its own error so cli_main prints the token fix.
    missing = github.MissingGitHubTokenError(4, "cmd", "", "set GH_TOKEN")
    with (
        patch("vergil_tooling.lib.github._repo_probe", side_effect=missing),
        pytest.raises(github.MissingGitHubTokenError),
    ):
        epics.resolve_epic_home("owner", "notes")


def test_queue_home_is_org_dotgithub() -> None:
    # Every repo shares its org's queues, in <org>/.github, named for the org.
    with patch("vergil_tooling.lib.epics.github.repo_exists", return_value=True):
        assert epics.queue_home("org/lab") == ("org/.github", "org")
        assert epics.queue_home("org/.github") == ("org/.github", "org")


def test_require_org_home_returns_existing_dotgithub() -> None:
    with patch("vergil_tooling.lib.epics.github.repo_exists", return_value=True) as exists:
        assert epics.require_org_home("org") == "org/.github"
    exists.assert_called_once_with("org", ".github")


def test_require_org_home_missing_dotgithub_is_clear() -> None:
    # An owner with no .github has no queue or epic home; the message says so
    # and names the repo to create (#3613).
    with (
        patch(
            "vergil_tooling.lib.epics.github._repo_probe",
            side_effect=github.GitHubAPIError(1, "cmd", "", _NO_REPO),
        ),
        pytest.raises(epics.EpicHomeError) as excinfo,
    ):
        epics.require_org_home("owner")
    assert str(excinfo.value) == (
        "owner has no .github repository, so there is no org-wide queue or epic "
        "home; create the owner/.github repository to give it one"
    )


def test_require_org_home_other_probe_error_fails_loud() -> None:
    # Only "does not exist" is the no-.github message; any other failure is a
    # clear EpicHomeError carrying the API error.
    with (
        patch(
            "vergil_tooling.lib.epics.github._repo_probe",
            side_effect=github.GitHubAPIError(1, "cmd", "", "HTTP 502: boom"),
        ),
        pytest.raises(epics.EpicHomeError, match=r"(?s)cannot check for org/\.github,.*HTTP 502"),
    ):
        epics.require_org_home("org")


def test_require_org_home_missing_token_is_not_rewrapped() -> None:
    missing = github.MissingGitHubTokenError(4, "cmd", "", "set GH_TOKEN")
    with (
        patch("vergil_tooling.lib.epics.github._repo_probe", side_effect=missing),
        pytest.raises(github.MissingGitHubTokenError),
    ):
        epics.require_org_home("org")


# --- Task 4: per-repo drain (plan + apply) ---

NOW = datetime(2026, 8, 8, tzinfo=UTC)  # 2026-Q3


def _child(n: int, state: str, closed_at: str = "") -> ChildState:
    return ChildState(IssueRef("org", ".github", n), state, "t", closed_at)


def test_plan_drain_moves_closed_buckets_by_quarter_and_closes_past() -> None:
    live = IssueRef("org", ".github", 40)
    kids = [
        _child(101, "CLOSED", "2026-05-10T00:00:00Z"),  # Q2
        _child(102, "CLOSED", "2026-07-02T00:00:00Z"),  # Q3
        _child(103, "OPEN"),  # stays
    ]
    with (
        patch("vergil_tooling.lib.epics.find_standing_epic", return_value=live),
        patch("vergil_tooling.lib.epics.child_states", return_value=kids),
        patch("vergil_tooling.lib.epics.resolve_epic_home", return_value="org/.github"),
        patch(
            "vergil_tooling.lib.epics.list_open_standing_archives",
            return_value=[
                (IssueRef("org", ".github", 88), "2026-Q2"),
                (IssueRef("org", ".github", 91), "2026-Q3"),
            ],
        ),
    ):
        plan = epics.plan_adhoc_drain("org/tooling", now=NOW)
    assert plan is not None
    assert (IssueRef("org", ".github", 101), "2026-Q2") in plan.moves
    assert (IssueRef("org", ".github", 102), "2026-Q3") in plan.moves
    assert all(ref.number != 103 for ref, _ in plan.moves)  # open child not moved
    assert plan.close == [IssueRef("org", ".github", 88)]  # Q2 < Q3 -> close; Q3 stays open


def test_plan_drain_none_when_no_live_epic() -> None:
    with (
        patch("vergil_tooling.lib.epics.resolve_epic_home", return_value="org/.github"),
        patch("vergil_tooling.lib.epics.find_standing_epic", return_value=None) as mock_find,
    ):
        assert epics.plan_adhoc_drain("org/tooling", now=NOW) is None
    mock_find.assert_called_once_with(epics.ADHOC, "org/.github", "tooling")


def test_apply_drain_ensures_archive_moves_then_closes() -> None:
    live = IssueRef("org", ".github", 40)
    plan = epics.DrainPlan(
        live=live,
        moves=[(IssueRef("org", ".github", 101), "2026-Q2")],
        close=[IssueRef("org", ".github", 88)],
    )
    arch = IssueRef("org", ".github", 88)
    with (
        patch("vergil_tooling.lib.epics.resolve_epic_home", return_value="org/.github"),
        patch("vergil_tooling.lib.epics._standing_archive_segments", return_value=[]),
        patch("vergil_tooling.lib.epics._archive_child_count", return_value=0),
        patch("vergil_tooling.lib.epics.ensure_standing_archive", return_value=arch) as mock_ens,
        patch("vergil_tooling.lib.epics._reparent_child") as mock_reparent,
        patch("vergil_tooling.lib.epics._add_child") as mock_add,
        patch("vergil_tooling.lib.epics._remove_child") as mock_rm,
        patch("vergil_tooling.lib.github.run") as mock_run,
    ):
        epics.apply_adhoc_drain("org/tooling", plan)
    mock_ens.assert_called_once_with(epics.ADHOC, "org/.github", "tooling", "2026-Q2", segment=1)
    # Single atomic re-parent — no add-before-remove (single-parent safe, #2691).
    mock_reparent.assert_called_once_with(arch, IssueRef("org", ".github", 101))
    mock_add.assert_not_called()
    mock_rm.assert_not_called()
    assert mock_run.call_args.args[:2] == ("issue", "close")
    assert "88" in mock_run.call_args.args


def test_apply_drain_skips_archive_equal_to_live() -> None:
    live = IssueRef("org", ".github", 40)
    plan = epics.DrainPlan(
        live=live,
        moves=[(IssueRef("org", ".github", 101), "2026-Q2")],
        close=[],
    )
    with (
        patch("vergil_tooling.lib.epics.resolve_epic_home", return_value="org/.github"),
        patch("vergil_tooling.lib.epics._standing_archive_segments", return_value=[]),
        patch("vergil_tooling.lib.epics._archive_child_count", return_value=0),
        patch("vergil_tooling.lib.epics.ensure_standing_archive", return_value=live),
        patch("vergil_tooling.lib.epics._reparent_child") as mock_reparent,
        patch("vergil_tooling.lib.github.run") as mock_run,
    ):
        epics.apply_adhoc_drain("org/tooling", plan)
    mock_reparent.assert_not_called()  # defensive: never re-parent into the live epic
    mock_run.assert_not_called()


def test_apply_drain_ensures_archive_once_per_quarter() -> None:
    # Many closed children in the SAME quarter, all fitting under the cap, ensure
    # that quarter's segment 1 exactly ONCE, then re-parent each child.
    live = IssueRef("org", ".github", 40)
    arch = IssueRef("org", ".github", 88)
    kids = [IssueRef("org", ".github", n) for n in (101, 102, 103)]
    plan = epics.DrainPlan(
        live=live,
        moves=[(k, "2026-Q2") for k in kids],
        close=[],
    )
    with (
        patch("vergil_tooling.lib.epics.resolve_epic_home", return_value="org/.github"),
        patch("vergil_tooling.lib.epics._standing_archive_segments", return_value=[]),
        patch("vergil_tooling.lib.epics._archive_child_count", return_value=0),
        patch("vergil_tooling.lib.epics.ensure_standing_archive", return_value=arch) as mock_ens,
        patch("vergil_tooling.lib.epics._reparent_child") as mock_reparent,
    ):
        epics.apply_adhoc_drain("org/tooling", plan)
    mock_ens.assert_called_once_with(epics.ADHOC, "org/.github", "tooling", "2026-Q2", segment=1)
    assert mock_reparent.call_count == len(kids)
    assert [c.args for c in mock_reparent.call_args_list] == [(arch, k) for k in kids]


def test_apply_drain_two_quarters_ensures_twice() -> None:
    # Moves spanning two distinct quarters ensure once PER quarter (2 total).
    live = IssueRef("org", ".github", 40)
    archives = {
        "2026-Q2": IssueRef("org", ".github", 88),
        "2026-Q3": IssueRef("org", ".github", 91),
    }
    plan = epics.DrainPlan(
        live=live,
        moves=[
            (IssueRef("org", ".github", 101), "2026-Q2"),
            (IssueRef("org", ".github", 102), "2026-Q2"),
            (IssueRef("org", ".github", 103), "2026-Q3"),
        ],
        close=[],
    )
    with (
        patch("vergil_tooling.lib.epics.resolve_epic_home", return_value="org/.github"),
        patch("vergil_tooling.lib.epics._standing_archive_segments", return_value=[]),
        patch("vergil_tooling.lib.epics._archive_child_count", return_value=0),
        patch(
            "vergil_tooling.lib.epics.ensure_standing_archive",
            side_effect=lambda _kind, _home, _name, q, segment=1: archives[q],
        ) as mock_ens,
        patch("vergil_tooling.lib.epics._reparent_child") as mock_reparent,
    ):
        epics.apply_adhoc_drain("org/tooling", plan)
    assert mock_ens.call_count == 2
    assert {c.args[3] for c in mock_ens.call_args_list} == {"2026-Q2", "2026-Q3"}
    assert mock_reparent.call_count == 3


def test_archive_child_count_returns_native_child_count() -> None:
    arch = IssueRef("org", ".github", 88)
    kids = [ChildState(IssueRef("org", ".github", n), "CLOSED", "t", "") for n in (1, 2, 3)]
    with patch("vergil_tooling.lib.epics._native_child_states", return_value=kids):
        assert epics._archive_child_count(arch) == 3


def test_apply_drain_rolls_to_new_segment_when_head_full() -> None:
    # The bug case: the quarter's segment 1 already holds 100 children (GitHub's
    # cap), so the next child must roll into a freshly created segment 2 — never
    # re-parented into the full segment 1.
    live = IssueRef("org", ".github", 40)
    seg1 = IssueRef("org", ".github", 249)  # full
    seg2 = IssueRef("org", ".github", 250)  # created on roll
    child = IssueRef("org", ".github", 2860)
    plan = epics.DrainPlan(live=live, moves=[(child, "2026-Q2")], close=[])
    with (
        patch("vergil_tooling.lib.epics.resolve_epic_home", return_value="org/.github"),
        patch("vergil_tooling.lib.epics._standing_archive_segments", return_value=[(1, seg1)]),
        patch("vergil_tooling.lib.epics._archive_child_count", return_value=100),
        patch("vergil_tooling.lib.epics.ensure_standing_archive", return_value=seg2) as mock_ens,
        patch("vergil_tooling.lib.epics._reparent_child") as mock_reparent,
    ):
        epics.apply_adhoc_drain("org/tooling", plan)
    mock_ens.assert_called_once_with(epics.ADHOC, "org/.github", "tooling", "2026-Q2", segment=2)
    mock_reparent.assert_called_once_with(seg2, child)


def test_apply_drain_fills_head_then_rolls() -> None:
    # Segment 1 has room for one more (occupancy 94, cap 95); the batch fills it,
    # then rolls the remainder into a newly ensured segment 2.
    live = IssueRef("org", ".github", 40)
    seg1 = IssueRef("org", ".github", 249)
    seg2 = IssueRef("org", ".github", 250)
    kids = [IssueRef("org", ".github", n) for n in (301, 302, 303)]
    plan = epics.DrainPlan(live=live, moves=[(k, "2026-Q2") for k in kids], close=[])
    with (
        patch("vergil_tooling.lib.epics.resolve_epic_home", return_value="org/.github"),
        patch("vergil_tooling.lib.epics._standing_archive_segments", return_value=[(1, seg1)]),
        patch("vergil_tooling.lib.epics._archive_child_count", return_value=94),
        patch("vergil_tooling.lib.epics.ensure_standing_archive", return_value=seg2) as mock_ens,
        patch("vergil_tooling.lib.epics._reparent_child") as mock_reparent,
    ):
        epics.apply_adhoc_drain("org/tooling", plan)
    # seg1 came from discovery (never ensured); only the rolled segment 2 is ensured, once.
    mock_ens.assert_called_once_with(epics.ADHOC, "org/.github", "tooling", "2026-Q2", segment=2)
    assert [c.args for c in mock_reparent.call_args_list] == [
        (seg1, kids[0]),
        (seg2, kids[1]),
        (seg2, kids[2]),
    ]


def test_apply_drain_writes_to_highest_existing_segment_without_rolling() -> None:
    # Two segments already exist; the head is the highest with room, and no new
    # segment is created when the batch fits.
    live = IssueRef("org", ".github", 40)
    seg1 = IssueRef("org", ".github", 249)
    seg2 = IssueRef("org", ".github", 250)
    child = IssueRef("org", ".github", 400)
    plan = epics.DrainPlan(live=live, moves=[(child, "2026-Q2")], close=[])
    with (
        patch("vergil_tooling.lib.epics.resolve_epic_home", return_value="org/.github"),
        patch(
            "vergil_tooling.lib.epics._standing_archive_segments",
            return_value=[(1, seg1), (2, seg2)],
        ),
        patch("vergil_tooling.lib.epics._archive_child_count", return_value=10),
        patch("vergil_tooling.lib.epics.ensure_standing_archive") as mock_ens,
        patch("vergil_tooling.lib.epics._reparent_child") as mock_reparent,
    ):
        epics.apply_adhoc_drain("org/tooling", plan)
    mock_ens.assert_not_called()  # head resolved from discovery; batch fits, no roll
    mock_reparent.assert_called_once_with(seg2, child)


def test_adhoc_archive_head_returns_highest_existing_segment() -> None:
    seg1 = IssueRef("org", ".github", 249)
    seg2 = IssueRef("org", ".github", 250)
    with (
        patch("vergil_tooling.lib.epics.resolve_epic_home", return_value="org/.github"),
        patch(
            "vergil_tooling.lib.epics._standing_archive_segments",
            return_value=[(1, seg1), (2, seg2)],
        ),
        patch("vergil_tooling.lib.epics.ensure_standing_archive") as mock_ens,
    ):
        assert epics._standing_archive_head(epics.ADHOC, "org/.github", "tooling", "2026-Q3") == (
            2,
            seg2,
        )
    mock_ens.assert_not_called()  # existing segment reused, never created


def test_adhoc_archive_head_ensures_segment_one_when_none() -> None:
    seg1 = IssueRef("org", ".github", 88)
    with (
        patch("vergil_tooling.lib.epics.resolve_epic_home", return_value="org/.github"),
        patch("vergil_tooling.lib.epics._standing_archive_segments", return_value=[]),
        patch("vergil_tooling.lib.epics.ensure_standing_archive", return_value=seg1) as mock_ens,
    ):
        assert epics._standing_archive_head(epics.ADHOC, "org/.github", "tooling", "2026-Q3") == (
            1,
            seg1,
        )
    mock_ens.assert_called_once_with(epics.ADHOC, "org/.github", "tooling", "2026-Q3", segment=1)


def test_ensure_writable_adhoc_archive_returns_head_when_room() -> None:
    seg2 = IssueRef("org", ".github", 250)
    with (
        patch("vergil_tooling.lib.epics._standing_archive_head", return_value=(2, seg2)),
        patch("vergil_tooling.lib.epics._archive_child_count", return_value=10),
        patch("vergil_tooling.lib.epics.ensure_standing_archive") as mock_ens,
    ):
        assert (
            epics.ensure_writable_standing_archive(epics.ADHOC, "org/.github", "tooling", "2026-Q3")
            == seg2
        )
    mock_ens.assert_not_called()  # head has room; no roll


def test_ensure_writable_adhoc_archive_rolls_when_head_full() -> None:
    seg2 = IssueRef("org", ".github", 250)
    seg3 = IssueRef("org", ".github", 251)
    with (
        patch("vergil_tooling.lib.epics._standing_archive_head", return_value=(2, seg2)),
        patch("vergil_tooling.lib.epics._archive_child_count", return_value=95),
        patch("vergil_tooling.lib.epics.ensure_standing_archive", return_value=seg3) as mock_ens,
    ):
        assert (
            epics.ensure_writable_standing_archive(epics.ADHOC, "org/.github", "tooling", "2026-Q3")
            == seg3
        )
    mock_ens.assert_called_once_with(epics.ADHOC, "org/.github", "tooling", "2026-Q3", segment=3)


def test_rollup_rolls_into_new_segment_when_head_full() -> None:
    # The steady-state on:issues.closed path must also spill past the 100-cap: a
    # single closed child whose quarter's head segment is full re-parents into a
    # freshly rolled segment, not the full one (issue #2872).
    task = IssueRef("org", ".github", 2860)
    live = IssueRef("org", ".github", 40)
    seg2 = IssueRef("org", ".github", 250)
    with (
        patch("vergil_tooling.lib.epics.parent_of", return_value=live),
        patch("vergil_tooling.lib.epics._container_parent", return_value=None),
        patch("vergil_tooling.lib.epics._labels", return_value={"epic", "ad-hoc"}),
        patch("vergil_tooling.lib.epics._issue_title", return_value="Epic (ad hoc): tooling"),
        patch("vergil_tooling.lib.github.repo_exists", return_value=True),
        patch("vergil_tooling.lib.epics._issue_closed_at", return_value="2026-05-01T00:00:00Z"),
        patch("vergil_tooling.lib.epics.resolve_epic_home", return_value="org/.github"),
        patch(
            "vergil_tooling.lib.epics.ensure_writable_standing_archive", return_value=seg2
        ) as mock_ens,
        patch("vergil_tooling.lib.epics._reparent_child") as mock_reparent,
    ):
        epics.rollup(task)
    mock_ens.assert_called_once_with(epics.ADHOC, "org/.github", "tooling", "2026-Q2")
    mock_reparent.assert_called_once_with(seg2, task)


def test_drain_adhoc_repo_applies_when_apply_true() -> None:
    plan = epics.DrainPlan(IssueRef("org", ".github", 40), moves=[], close=[])
    with (
        patch("vergil_tooling.lib.epics.plan_adhoc_drain", return_value=plan) as mock_plan,
        patch("vergil_tooling.lib.epics.apply_adhoc_drain") as mock_apply,
    ):
        result = epics.drain_adhoc_repo("org/tooling", apply=True, now=NOW)
    assert result is plan
    mock_apply.assert_called_once_with("org/tooling", plan)
    assert mock_plan.call_args.kwargs["now"] == NOW


def test_drain_adhoc_repo_dry_run_does_not_apply() -> None:
    plan = epics.DrainPlan(IssueRef("org", ".github", 40), moves=[], close=[])
    with (
        patch("vergil_tooling.lib.epics.plan_adhoc_drain", return_value=plan),
        patch("vergil_tooling.lib.epics.apply_adhoc_drain") as mock_apply,
    ):
        result = epics.drain_adhoc_repo("org/tooling", apply=False, now=NOW)
    assert result is plan
    mock_apply.assert_not_called()


def test_drain_adhoc_repo_none_plan_never_applies() -> None:
    with (
        patch("vergil_tooling.lib.epics.plan_adhoc_drain", return_value=None),
        patch("vergil_tooling.lib.epics.apply_adhoc_drain") as mock_apply,
    ):
        result = epics.drain_adhoc_repo("org/tooling", apply=True, now=NOW)
    assert result is None
    mock_apply.assert_not_called()


# --- Task 5: org-wide drain ---


def test_drain_adhoc_org_iterates_every_repo() -> None:
    seen: list[tuple[str, bool]] = []

    def fake_repo(target_repo: str, *, apply: bool, now: datetime) -> None:
        seen.append((target_repo, apply))
        return None

    with (
        patch("vergil_tooling.lib.github.list_org_repos", return_value=["tooling", "docs"]),
        patch("vergil_tooling.lib.epics.drain_adhoc_repo", side_effect=fake_repo),
    ):
        epics.drain_adhoc_org("org", apply=True, now=NOW)
    assert ("org/tooling", True) in seen and ("org/docs", True) in seen


def test_drain_adhoc_org_skips_repo_that_raises() -> None:
    good = epics.DrainPlan(IssueRef("org", ".github", 40), moves=[], close=[])
    seen: list[str] = []

    def fake(target_repo: str, *, apply: bool, now: datetime) -> epics.DrainPlan:
        seen.append(target_repo)
        if target_repo == "org/bad":
            raise ValueError("multiple ad-hoc epics — corruption")
        return good

    with (
        patch("vergil_tooling.lib.github.list_org_repos", return_value=["bad", "good"]),
        patch("vergil_tooling.lib.epics.drain_adhoc_repo", side_effect=fake),
    ):
        plans = epics.drain_adhoc_org("org", apply=True, now=NOW)  # must NOT raise
    assert seen == ["org/bad", "org/good"]  # continued past the failure
    assert plans == [good]  # the healthy repo still drained


# -- in-quarter archive segments (issue #2872): overflow past 100 sub-issues --


def test_segment_placements_stays_in_segment_below_cap() -> None:
    # Room in the head segment: every child lands there, none roll.
    assert epics._segment_placements(1, 0, 3, 95) == [1, 1, 1]


def test_segment_placements_rolls_when_head_reaches_cap() -> None:
    # Head at occupancy 94, cap 95: one more fills it, the rest roll to segment 2.
    assert epics._segment_placements(1, 94, 3, 95) == [1, 2, 2]


def test_segment_placements_rolls_immediately_when_head_already_full() -> None:
    # The bug case: head is a full (100/100) segment 1; every child rolls forward.
    assert epics._segment_placements(1, 100, 2, 95) == [2, 2]


def test_segment_placements_spans_multiple_new_segments() -> None:
    # A large batch cascades across several fresh segments, each capped.
    assert epics._segment_placements(2, 0, 5, 2) == [2, 2, 3, 3, 4]


def test_segment_placements_empty_batch_places_nothing() -> None:
    assert epics._segment_placements(1, 0, 0, 95) == []


def test_archive_regex_parses_segment_suffix() -> None:
    m = epics.archive_re(epics.ADHOC).match("Archive (ad hoc): tooling — 2026-Q3 (2)")
    assert m and m.group("name") == "tooling"
    assert m.group("quarter") == "2026-Q3" and m.group("segment") == "2"


def test_archive_regex_segment_absent_on_unsuffixed_title() -> None:
    m = epics.archive_re(epics.ADHOC).match("Archive (ad hoc): tooling — 2026-Q3")
    assert m and m.group("segment") is None


def test_archive_title_segment_one_is_unsuffixed() -> None:
    assert (
        epics.archive_title(epics.ADHOC, "tooling", "2026-Q3", 1)
        == "Archive (ad hoc): tooling — 2026-Q3"
    )


def test_archive_title_later_segments_carry_suffix() -> None:
    assert (
        epics.archive_title(epics.ADHOC, "tooling", "2026-Q3", 2)
        == "Archive (ad hoc): tooling — 2026-Q3 (2)"
    )


def test_ensure_adhoc_archive_creates_segment_two_with_suffix() -> None:
    created = "https://github.com/org/.github/issues/92"
    with (
        patch("vergil_tooling.lib.epics.resolve_epic_home", return_value="org/.github"),
        patch("vergil_tooling.lib.github.read_json", return_value=[]),
        patch("vergil_tooling.lib.epics.ensure_labels"),
        patch("vergil_tooling.lib.github.create_issue", return_value=created) as mock_create,
    ):
        ref = epics.ensure_standing_archive(
            epics.ADHOC, "org/.github", "tooling", "2026-Q3", segment=2
        )
    assert ref == IssueRef("org", ".github", 92)
    assert mock_create.call_args.kwargs["title"] == "Archive (ad hoc): tooling — 2026-Q3 (2)"


def test_ensure_adhoc_archive_segment_two_skips_legacy_normalize() -> None:
    # Only segment 1 has a legacy pre-rename form; a >1 segment must never adopt
    # a legacy issue — it creates its own suffixed archive.
    with (
        patch("vergil_tooling.lib.epics.resolve_epic_home", return_value="org/.github"),
        patch("vergil_tooling.lib.github.read_json", return_value=[]),
        patch("vergil_tooling.lib.epics.ensure_labels"),
        patch("vergil_tooling.lib.epics._normalize_archive_in_place") as mock_norm,
        patch(
            "vergil_tooling.lib.github.create_issue",
            return_value="https://github.com/org/.github/issues/92",
        ),
    ):
        epics.ensure_standing_archive(epics.ADHOC, "org/.github", "tooling", "2026-Q3", segment=2)
    mock_norm.assert_not_called()


def test_adhoc_archive_segments_lists_sorted_for_quarter() -> None:
    rows = [
        {"number": 91, "title": "Archive (ad hoc): tooling — 2026-Q3 (2)"},
        {"number": 88, "title": "Archive (ad hoc): tooling — 2026-Q3"},
        {"number": 70, "title": "Archive (ad hoc): tooling — 2026-Q2"},  # other quarter
        {"number": 71, "title": "Archive (ad hoc): other — 2026-Q3"},  # other repo
    ]
    with patch("vergil_tooling.lib.github.read_json", return_value=rows):
        got = epics._standing_archive_segments(epics.ADHOC, "org/.github", "tooling", "2026-Q3")
    assert got == [(1, IssueRef("org", ".github", 88)), (2, IssueRef("org", ".github", 91))]


def test_adhoc_archive_segments_empty_when_none_for_quarter() -> None:
    rows = [{"number": 70, "title": "Archive (ad hoc): tooling — 2026-Q2"}]
    with patch("vergil_tooling.lib.github.read_json", return_value=rows):
        assert (
            epics._standing_archive_segments(epics.ADHOC, "org/.github", "tooling", "2026-Q3") == []
        )


def test_list_open_adhoc_archives_includes_segmented_titles() -> None:
    rows = [
        {"number": 88, "title": "Archive (ad hoc): tooling — 2026-Q3"},
        {"number": 91, "title": "Archive (ad hoc): tooling — 2026-Q3 (2)"},
    ]
    with patch("vergil_tooling.lib.github.read_json", return_value=rows):
        got = epics.list_open_standing_archives(epics.ADHOC, "org/.github")
    assert (IssueRef("org", ".github", 88), "2026-Q3") in got
    assert (IssueRef("org", ".github", 91), "2026-Q3") in got


# -- standing kinds: intake / planning / deferred queues (epic .github#176, #508) --


def test_standing_kinds_table() -> None:
    assert epics.STANDING_KINDS == (
        epics.ADHOC,
        epics.INTAKE,
        epics.PLANNING,
        epics.DEFERRED,
        epics.HOSHIN,
        epics.OPERATIONS,
    )
    assert epics.ADHOC.title_prefix == "Epic (ad hoc): "
    assert epics.ADHOC.labels == ("epic", "ad-hoc")
    assert epics.ADHOC.archive_prefix == "Archive (ad hoc): "
    assert epics.ADHOC.archive_labels == ("archive", "ad-hoc")
    assert epics.INTAKE.title_prefix == "Epic (intake): "
    assert epics.INTAKE.labels == ("epic", "intake")
    assert epics.INTAKE.archive_prefix == "Archive (intake): "
    assert epics.INTAKE.archive_labels == ("archive", "intake")
    assert epics.PLANNING.title_prefix == "Epic (planning): "
    assert epics.PLANNING.labels == ("epic", "planning")
    assert epics.PLANNING.archive_prefix == "Archive (planning): "
    assert epics.PLANNING.archive_labels == ("archive", "planning")
    assert [k.key for k in epics.STANDING_KINDS] == [
        "ad-hoc",
        "intake",
        "planning",
        "deferred",
        "hoshin",
        "operations",
    ]


def test_standing_kind_labels_are_in_registry() -> None:
    # ensure_standing_epic self-heals its labels from the canonical registry, so
    # every standing and archive label (and the planning in-progress label) must
    # be registered, or ensure_labels raises UnknownLabelError.
    names = {label["name"] for label in load_labels()["labels"]}
    for kind in epics.STANDING_KINDS:
        assert set(kind.labels) <= names
        assert set(kind.archive_labels) <= names
    assert "in-progress" in names


def test_queue_home_public_repo_uses_org_dotgithub(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(epics, "resolve_epic_home", lambda org, bare: "org/.github")
    assert epics.queue_home("org/tool") == ("org/.github", "org")


def test_queue_home_dotgithub_itself_names_org(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(epics, "resolve_epic_home", lambda org, bare: "org/.github")
    assert epics.queue_home("org/.github") == ("org/.github", "org")


def test_queue_home_repo_without_owner_raises() -> None:
    with pytest.raises(ValueError, match="cannot resolve repo"):
        epics.queue_home("tool")


def test_ensure_intake_epic_reuses_by_title_and_labels(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}

    def fake_find(
        home: str,
        title: str,
        *,
        prefer_oldest: bool = False,
        labels: tuple[str, ...] = ("epic", "ad-hoc"),
        states: str = "open",
    ) -> IssueRef:
        seen.update(home=home, title=title, labels=labels, states=states)
        return IssueRef("org", ".github", 7)

    monkeypatch.setattr(epics, "queue_home", lambda r: ("org/.github", "org"))
    monkeypatch.setattr(epics, "_find_epic_by_title", fake_find)
    with patch("vergil_tooling.lib.github.create_issue") as mock_create:
        assert epics.ensure_intake_epic("org/tool") == IssueRef("org", ".github", 7)
    mock_create.assert_not_called()
    assert seen == {
        "home": "org/.github",
        "title": "Epic (intake): org",
        "labels": ("epic", "intake"),
        "states": "all",
    }


def test_ensure_planning_epic_creates_when_absent() -> None:
    created = "https://github.com/org/.github/issues/90"
    with (
        patch("vergil_tooling.lib.epics.resolve_epic_home", return_value="org/.github"),
        patch(
            "vergil_tooling.lib.github.read_json",
            side_effect=[[], [{"number": 90, "title": "Epic (planning): org"}]],
        ),
        patch("vergil_tooling.lib.epics.ensure_labels") as mock_ensure,
        patch("vergil_tooling.lib.github.create_issue", return_value=created) as mock_create,
    ):
        assert epics.ensure_planning_epic("org/tool") == IssueRef("org", ".github", 90)
    kwargs = mock_create.call_args.kwargs
    assert kwargs["repo"] == "org/.github"
    assert kwargs["title"] == "Epic (planning): org"
    assert kwargs["labels"] == ["epic", "planning", "epic-management"]
    assert kwargs["body"].startswith("Perpetual planning queue for org:")
    ensured = [c.args for c in mock_ensure.call_args_list]
    assert ("org/.github", ["epic", "planning", "epic-management"]) in ensured
    assert ("org/.github", ("in-progress",)) in ensured


def test_ensure_planning_epic_ensures_in_progress_label() -> None:
    # The per-item planning label is ensured in the planning home even when the
    # planning epic already exists, so epic-create can always apply it.
    rows = [{"number": 90, "title": "Epic (planning): org", "state": "OPEN"}]
    with (
        patch("vergil_tooling.lib.epics.resolve_epic_home", return_value="org/.github"),
        patch("vergil_tooling.lib.github.read_json", return_value=rows),
        patch("vergil_tooling.lib.epics.ensure_labels") as mock_ensure,
        patch("vergil_tooling.lib.github.create_issue") as mock_create,
    ):
        assert epics.ensure_planning_epic("org/tool") == IssueRef("org", ".github", 90)
    mock_create.assert_not_called()
    assert [c.args for c in mock_ensure.call_args_list] == [
        ("org/.github", ("in-progress",)),
        ("org/tool", ("in-progress",)),
    ]


def test_ensure_planning_epic_ensures_in_progress_label_in_item_repo() -> None:
    # A planning item can live in a member repo while the queue homes in
    # <org>/.github; epic-create labels the item itself, so the member repo
    # needs the label too, not just the home (#3520).
    created = "https://github.com/org/.github/issues/90"
    with (
        patch("vergil_tooling.lib.epics.resolve_epic_home", return_value="org/.github"),
        patch(
            "vergil_tooling.lib.github.read_json",
            side_effect=[[], [{"number": 90, "title": "Epic (planning): org"}]],
        ),
        patch("vergil_tooling.lib.epics.ensure_labels") as mock_ensure,
        patch("vergil_tooling.lib.github.create_issue", return_value=created),
    ):
        epics.ensure_planning_epic("org/tool")
    ensured = [c.args for c in mock_ensure.call_args_list]
    assert ("org/tool", ("in-progress",)) in ensured


def test_ensure_planning_epic_dotgithub_item_ensures_label_once() -> None:
    # An item in .github is in the home itself: one ensure, not two.
    rows = [{"number": 3, "title": "Epic (planning): org", "state": "OPEN"}]
    with (
        patch("vergil_tooling.lib.github.read_json", return_value=rows),
        patch("vergil_tooling.lib.epics.ensure_labels") as mock_ensure,
    ):
        assert epics.ensure_planning_epic("org/.github") == IssueRef("org", ".github", 3)
    mock_ensure.assert_called_once_with("org/.github", ("in-progress",))


def test_ensure_standing_epic_duplicate_title_raises_naming_kind() -> None:
    rows = [
        {"number": 1, "title": "Epic (intake): org", "state": "OPEN"},
        {"number": 2, "title": "Epic (intake): org", "state": "OPEN"},
    ]
    with (
        patch("vergil_tooling.lib.github.read_json", return_value=rows),
        pytest.raises(ValueError, match="multiple intake epics"),
    ):
        epics.ensure_standing_epic(epics.INTAKE, "org/.github", "org")


# -- ensure_standing_epic never reopens a closed epic (.github#1609) -----------


def test_ensure_standing_epic_reuses_open_beside_closed() -> None:
    # An open and a closed epic share the canonical title: the open one is
    # reused, whatever the closed one is, and nothing is created or reopened.
    rows = [
        {"number": 5, "title": "Epic (intake): org", "state": "CLOSED"},
        {"number": 9, "title": "Epic (intake): org", "state": "OPEN"},
    ]
    with (
        patch("vergil_tooling.lib.github.read_json", return_value=rows) as mock_list,
        patch("vergil_tooling.lib.github.create_issue") as mock_create,
        patch("vergil_tooling.lib.github.run") as mock_run,
    ):
        got = epics.ensure_standing_epic(epics.INTAKE, "org/.github", "org")
    assert got == IssueRef("org", ".github", 9)
    mock_create.assert_not_called()
    mock_run.assert_not_called()
    args = mock_list.call_args.args
    assert args[args.index("--state") + 1] == "all"
    assert args[args.index("--json") + 1] == "number,title,state,labels"


def test_ensure_standing_epic_refuses_when_only_closed() -> None:
    rows = [
        {"number": 7, "title": "Epic (intake): org", "state": "CLOSED"},
        {"number": 5, "title": "Epic (intake): org", "state": "CLOSED"},
        {"number": 8, "title": "Epic (intake): other", "state": "OPEN"},
    ]
    with (
        patch("vergil_tooling.lib.github.read_json", return_value=rows),
        patch("vergil_tooling.lib.epics.ensure_labels") as mock_ensure,
        patch("vergil_tooling.lib.github.create_issue") as mock_create,
        patch("vergil_tooling.lib.github.run") as mock_run,
        pytest.raises(epics.ClosedStandingEpicError) as excinfo,
    ):
        epics.ensure_standing_epic(epics.INTAKE, "org/.github", "org")
    assert excinfo.value.epic == IssueRef("org", ".github", 5)
    assert excinfo.value.others == (IssueRef("org", ".github", 7),)
    assert str(excinfo.value) == (
        "epic org/.github#5 is closed; closed epics are not reopened by the tooling; "
        "a person may reopen it by hand (also closed with that title: org/.github#7)"
    )
    assert isinstance(excinfo.value, epics.ClosedEpicError)
    mock_ensure.assert_not_called()
    mock_create.assert_not_called()
    mock_run.assert_not_called()


def test_ensure_standing_epic_creates_when_none() -> None:
    created = "https://github.com/org/.github/issues/12"
    lists = [[], [{"number": 12, "title": "Epic (intake): org"}]]
    with (
        patch("vergil_tooling.lib.github.read_json", side_effect=lists),
        patch("vergil_tooling.lib.epics.ensure_labels"),
        patch("vergil_tooling.lib.github.create_issue", return_value=created) as mock_create,
    ):
        got = epics.ensure_standing_epic(epics.INTAKE, "org/.github", "org")
    assert got == IssueRef("org", ".github", 12)
    mock_create.assert_called_once()


def test_find_epic_by_title_non_list_listing_finds_nothing() -> None:
    # A listing that is not a list holds no rows, as before the closed check.
    with patch("vergil_tooling.lib.github.read_json", return_value={}):
        assert epics._find_epic_by_title("org/.github", "Epic (intake): org", states="all") is None


def test_ensure_standing_epic_row_without_state_raises() -> None:
    # A row the "all" listing gives no readable state for is never guessed open.
    rows = [{"number": 5, "title": "Epic (intake): org"}]
    with (
        patch("vergil_tooling.lib.github.read_json", return_value=rows),
        patch("vergil_tooling.lib.github.create_issue") as mock_create,
        pytest.raises(ValueError, match=r"#5 no readable state"),
    ):
        epics.ensure_standing_epic(epics.INTAKE, "org/.github", "org")
    mock_create.assert_not_called()


# -- ensure_standing_epic waits for its new epic to be listable (#3695) --------


class _FakeClock:
    """A monotonic clock that only advances when the code under test sleeps."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, secs: float) -> None:
        self.sleeps.append(secs)
        self.now += secs


_DEFERRED_URL = "https://github.com/org/.github/issues/10"
_DEFERRED_ROW = {"number": 10, "title": "Epic (deferred): org", "state": "OPEN"}


def test_ensure_standing_epic_created_and_visible_at_once() -> None:
    # The first post-create list already shows the new epic: return without sleeping.
    fake = _FakeClock()
    with (
        patch("vergil_tooling.lib.github.read_json", side_effect=[[], [_DEFERRED_ROW]]),
        patch("vergil_tooling.lib.epics.ensure_labels"),
        patch("vergil_tooling.lib.github.create_issue", return_value=_DEFERRED_URL),
    ):
        got = epics.ensure_standing_epic(
            epics.DEFERRED, "org/.github", "org", sleep=fake.sleep, clock=fake.clock
        )
    assert got == IssueRef("org", ".github", 10)
    assert fake.sleeps == []


def test_ensure_standing_epic_visible_after_polls() -> None:
    # The list lags the create: poll with backoff until the new epic shows up.
    fake = _FakeClock()
    lists = [[], [], [], [_DEFERRED_ROW]]
    with (
        patch("vergil_tooling.lib.github.read_json", side_effect=lists) as mock_list,
        patch("vergil_tooling.lib.epics.ensure_labels"),
        patch("vergil_tooling.lib.github.create_issue", return_value=_DEFERRED_URL),
    ):
        got = epics.ensure_standing_epic(
            epics.DEFERRED, "org/.github", "org", sleep=fake.sleep, clock=fake.clock
        )
    assert got == IssueRef("org", ".github", 10)
    assert mock_list.call_count == 4
    assert len(fake.sleeps) == 2


def test_ensure_standing_epic_never_visible_raises_naming_created_ref() -> None:
    # Fail loud: an epic the next caller cannot see is never returned.
    fake = _FakeClock()
    with (
        patch("vergil_tooling.lib.github.read_json", return_value=[]),
        patch("vergil_tooling.lib.epics.ensure_labels"),
        patch("vergil_tooling.lib.github.create_issue", return_value=_DEFERRED_URL),
        pytest.raises(epics.StandingEpicNotVisibleError) as excinfo,
    ):
        epics.ensure_standing_epic(
            epics.DEFERRED, "org/.github", "org", sleep=fake.sleep, clock=fake.clock
        )
    message = str(excinfo.value)
    assert "org/.github#10" in message
    assert "'Epic (deferred): org'" in message
    assert "saw no matching open epic" in message
    assert fake.now == pytest.approx(epics.STANDING_EPIC_VISIBILITY_BUDGET_SECS)


def test_ensure_standing_epic_never_visible_names_other_epic_seen() -> None:
    # A different same-titled epic is listed but ours is not: keep waiting, and
    # if ours never appears, name both in the error.
    fake = _FakeClock()
    other = [{"number": 9, "title": "Epic (deferred): org"}]
    with (
        patch("vergil_tooling.lib.github.read_json", side_effect=[[], *[other] * 50]),
        patch("vergil_tooling.lib.epics.ensure_labels"),
        patch("vergil_tooling.lib.github.create_issue", return_value=_DEFERRED_URL),
        pytest.raises(
            epics.StandingEpicNotVisibleError, match=r"org/\.github#10.*saw org/\.github#9"
        ),
    ):
        epics.ensure_standing_epic(
            epics.DEFERRED, "org/.github", "org", sleep=fake.sleep, clock=fake.clock
        )


def test_ensure_standing_epic_duplicate_after_create_names_created_ref() -> None:
    # A concurrent creator (or a create the first lookup missed) leaves two
    # same-titled epics: stop at once, naming the one this run created (#3819).
    fake = _FakeClock()
    both = [{"number": 9, "title": "Epic (deferred): org"}, _DEFERRED_ROW]
    with (
        patch("vergil_tooling.lib.github.read_json", side_effect=[[], both]),
        patch("vergil_tooling.lib.epics.ensure_labels"),
        patch("vergil_tooling.lib.github.create_issue", return_value=_DEFERRED_URL),
        pytest.raises(epics.StandingEpicDuplicateError) as excinfo,
    ):
        epics.ensure_standing_epic(
            epics.DEFERRED, "org/.github", "org", sleep=fake.sleep, clock=fake.clock
        )
    exc = excinfo.value
    assert isinstance(exc, epics.StandingEpicNotVisibleError)
    assert isinstance(exc.__cause__, epics.EpicTitleAmbiguousError)
    assert exc.created == IssueRef("org", ".github", 10)
    assert exc.others == (IssueRef("org", ".github", 9),)
    assert str(exc) == (
        "created deferred epic org/.github#10 ('Epic (deferred): org') but org/.github also "
        "has open epics with that title: org/.github#9; keep one and close the rest before "
        "retrying"
    )
    assert fake.sleeps == []


def test_ensure_standing_epic_duplicates_without_created_ref_say_it_is_unlisted() -> None:
    # Two other same-titled epics are listed and ours is not yet: name them all.
    fake = _FakeClock()
    others = [
        {"number": 8, "title": "Epic (deferred): org"},
        {"number": 9, "title": "Epic (deferred): org"},
    ]
    with (
        patch("vergil_tooling.lib.github.read_json", side_effect=[[], others]),
        patch("vergil_tooling.lib.epics.ensure_labels"),
        patch("vergil_tooling.lib.github.create_issue", return_value=_DEFERRED_URL),
        pytest.raises(
            epics.StandingEpicDuplicateError,
            match=(
                r"epic org/\.github#10 .* org/\.github#8, org/\.github#9; "
                r"org/\.github#10 is not listed yet;"
            ),
        ) as excinfo,
    ):
        epics.ensure_standing_epic(
            epics.DEFERRED, "org/.github", "org", sleep=fake.sleep, clock=fake.clock
        )
    assert excinfo.value.others == (IssueRef("org", ".github", 8), IssueRef("org", ".github", 9))


@pytest.mark.parametrize(
    ("failure", "detail"),
    [
        (
            github.GitHubAPIError(1, ["gh", "issue", "list"], "", "HTTP 502: Bad Gateway"),
            "HTTP 502: Bad Gateway",
        ),
        (
            subprocess.CalledProcessError(1, ["gh", "issue", "list"], "", "connection reset"),
            "connection reset",
        ),
        (ValueError("Expecting value: line 1 column 1 (char 0)"), "Expecting value"),
    ],
    ids=["api-error", "process-error", "bad-json"],
)
def test_ensure_standing_epic_read_failure_after_create_names_created_ref(
    failure: Exception, detail: str
) -> None:
    # A poll read that fails after the create must not drop the new epic's ref:
    # a re-run in the list-lag window would create a duplicate (#3820).
    fake = _FakeClock()
    with (
        patch("vergil_tooling.lib.github.read_json", side_effect=[[], [], failure]),
        patch("vergil_tooling.lib.epics.ensure_labels"),
        patch("vergil_tooling.lib.github.create_issue", return_value=_DEFERRED_URL),
        pytest.raises(epics.StandingEpicNotVisibleError) as excinfo,
    ):
        epics.ensure_standing_epic(
            epics.DEFERRED, "org/.github", "org", sleep=fake.sleep, clock=fake.clock
        )
    exc = excinfo.value
    assert type(exc) is epics.StandingEpicNotVisibleError
    assert exc.__cause__ is failure
    message = str(exc)
    assert message.startswith(
        "created deferred epic org/.github#10 ('Epic (deferred): org') but checking that "
        "it is listed in org/.github failed: "
    )
    assert detail in message
    assert message.endswith("check org/.github#10 before retrying")
    # The failure stops the wait at once rather than polling on.
    assert len(fake.sleeps) == 1


def test_ensure_standing_epic_truncated_list_after_create_names_created_ref() -> None:
    # A post-create listing at its row limit cannot confirm the new epic either.
    fake = _FakeClock()
    full = [{"number": n, "title": f"t{n}"} for n in range(epics.EPIC_TITLE_LIST_LIMIT)]
    with (
        patch("vergil_tooling.lib.github.read_json", side_effect=[[], full]),
        patch("vergil_tooling.lib.epics.ensure_labels"),
        patch("vergil_tooling.lib.github.create_issue", return_value=_DEFERRED_URL),
        pytest.raises(
            epics.StandingEpicNotVisibleError,
            match=r"epic org/\.github#10 .* failed: org/\.github has 1000\+ open issues",
        ) as excinfo,
    ):
        epics.ensure_standing_epic(
            epics.DEFERRED, "org/.github", "org", sleep=fake.sleep, clock=fake.clock
        )
    assert isinstance(excinfo.value.__cause__, epics.EpicListTruncatedError)
    assert "check org/.github#10 before retrying" in str(excinfo.value)


def test_ensure_standing_epic_back_to_back_creates_exactly_one() -> None:
    # Regression for vergil-project/.github#531/#532: an eventually consistent
    # list hides a new issue for a few reads. Two back-to-back ensures must
    # create one epic, not two.
    fake = _FakeClock()
    created: list[dict[str, object]] = []
    hidden_reads = {"left": 0}

    def fake_list(*_args: object) -> list[dict[str, object]]:
        if hidden_reads["left"] > 0:
            hidden_reads["left"] -= 1
            return []
        return list(created)

    def fake_create(**kwargs: object) -> str:
        number = 531 + len(created)
        created.append({"number": number, "title": kwargs["title"], "state": "OPEN"})
        hidden_reads["left"] = 3  # the new issue is unlisted for the next 3 reads
        return f"https://github.com/org/.github/issues/{number}"

    with (
        patch("vergil_tooling.lib.github.read_json", side_effect=fake_list),
        patch("vergil_tooling.lib.epics.ensure_labels"),
        patch("vergil_tooling.lib.github.create_issue", side_effect=fake_create) as mock_create,
    ):
        first = epics.ensure_standing_epic(
            epics.DEFERRED, "org/.github", "org", sleep=fake.sleep, clock=fake.clock
        )
        second = epics.ensure_standing_epic(
            epics.DEFERRED, "org/.github", "org", sleep=fake.sleep, clock=fake.clock
        )
    assert first == second == IssueRef("org", ".github", 531)
    assert mock_create.call_count == 1


def test_ensure_standing_epic_defaults_to_real_sleep_and_clock() -> None:
    # Without injection the wait uses time.sleep / time.monotonic, resolved at
    # call time so they stay patchable.
    with (
        patch("vergil_tooling.lib.github.read_json", side_effect=[[], [], [_DEFERRED_ROW]]),
        patch("vergil_tooling.lib.epics.ensure_labels"),
        patch("vergil_tooling.lib.github.create_issue", return_value=_DEFERRED_URL),
        patch("vergil_tooling.lib.epics.time.sleep") as mock_sleep,
    ):
        got = epics.ensure_standing_epic(epics.DEFERRED, "org/.github", "org")
    assert got == IssueRef("org", ".github", 10)
    mock_sleep.assert_called_once()


def test_is_standing() -> None:
    assert epics.is_standing({"epic", "intake"})
    assert epics.is_standing({"epic", "planning"})
    assert epics.is_standing({"epic", "ad-hoc"})
    assert not epics.is_standing({"epic"})
    assert not epics.is_standing({"archive", "intake"})
    assert not epics.is_standing(set())


def test_standing_kind_of() -> None:
    assert epics.standing_kind_of({"epic", "intake"}) is epics.INTAKE
    assert epics.standing_kind_of({"epic", "planning", "bug"}) is epics.PLANNING
    assert epics.standing_kind_of({"epic", "ad-hoc"}) is epics.ADHOC
    assert epics.standing_kind_of({"epic"}) is None
    assert epics.standing_kind_of({"archive", "planning"}) is None


def test_is_legitimate_top_level(layer: FakeItems) -> None:
    marker = "<!-- vrg-release:progress -->"
    layer.items[("org/repo-a", 101)] = trust_stubs.item(body=marker)
    assert epics.is_legitimate_top_level(TASK, {"epic"}, "x", "")
    archive_title = "Archive (ad hoc): t — 2026-Q4"
    assert epics.is_legitimate_top_level(TASK, {"archive", "ad-hoc"}, archive_title, "")
    assert epics.is_legitimate_top_level(TASK, set(), "release: 2.1.258", "")
    assert epics.is_legitimate_top_level(TASK, set(), "anything", marker)
    assert not epics.is_legitimate_top_level(TASK, {"bug"}, "fix: thing", "")
    assert not epics.is_legitimate_top_level(TASK, set(), "fix: thing", "plain body")
    # An archive that lost its label is still an archive, never an orphan (#3817).
    assert epics.is_legitimate_top_level(TASK, {"ad-hoc"}, archive_title, "")


def test_untrusted_release_issue_is_not_legitimate_top_level(
    layer: FakeItems, capsys: pytest.CaptureFixture[str]
) -> None:
    # A forged release title or marker in an outsider's body does not let it stand alone.
    body = f"{trust_stubs.SPAM_TEXT}\n<!-- vrg-release:progress -->\n"
    layer.items[("org/repo-a", 101)] = trust_stubs.item(body=body, author=trust_stubs.OUTSIDER)
    assert not epics.is_legitimate_top_level(TASK, set(), "release: 2.1.258", body)
    err = capsys.readouterr().err
    assert err == (
        f"skipped untrusted content: org/repo-a#101 issue drive-by at {trust_stubs.CREATED} "
        "on body (untrusted)\n"
    )
    assert "SPAM-MARKER-TEXT" not in err


@pytest.mark.parametrize(
    ("labels", "title", "expected"),
    [
        ({"archive", "intake"}, "anything", True),  # by label
        ({"ad-hoc"}, "Archive (ad hoc): t — 2026-Q3", True),  # by title, label lost
        (set(), "Archive (intake): org — 2026-Q4 (2)", True),
        (set(), "Archive (planning): org — 2026-Q4", True),
        (set(), "Archive (deferred): org — 2026-Q4", True),
        ({"epic", "ad-hoc"}, "Epic (ad hoc): t", False),  # the live epic
        (set(), "Archive mq-protocol-gateway (read-only)", False),  # a task about archiving
    ],
)
def test_is_archive(labels: set[str], title: str, expected: bool) -> None:
    assert epics.is_archive(labels, title) is expected


@pytest.mark.parametrize(
    ("labels", "expected"),
    [
        ({"epic", "intake"}, "intake"),
        ({"epic", "planning"}, "planning"),
        ({"epic", "ad-hoc"}, None),
        ({"archive", "intake"}, None),  # archives are not queues
        ({"epic"}, None),
    ],
)
def test_queue_kind_reads_epic_labels(labels: set[str], expected: str | None) -> None:
    with (
        patch("vergil_tooling.lib.epics._container_parent", return_value=None),
        patch("vergil_tooling.lib.epics._labels", return_value=labels) as mock_labels,
    ):
        assert epics.queue_kind(EPIC) == expected
    mock_labels.assert_called_once_with(EPIC)


@pytest.mark.parametrize(
    ("labels", "title", "expected"),
    [
        ({"epic", "planning"}, "Epic (planning): org", "planning"),  # live queue epic
        ({"epic", "intake"}, "Epic (intake): org", "intake"),
        ({"epic", "deferred"}, "Epic (deferred): org", "deferred"),
        ({"archive", "planning"}, "Archive (planning): org — 2026-Q3", "planning"),
        ({"archive", "intake"}, "Archive (intake): org — 2026-Q3 (2)", "intake"),
        # A planning archive that lost its archive label: its stamped title alone.
        (set(), "Archive (planning): org — 2026-Q3", "planning"),
        ({"planning"}, "Archive (planning): org — 2026-Q3", "planning"),
        # The archive label with its kind label only: kind from the label.
        ({"archive", "deferred"}, "something renamed", "deferred"),
        ({"archive", "ad-hoc"}, "Archive (ad hoc): tool — 2026-Q3", None),
        ({"epic", "ad-hoc"}, "Epic (ad hoc): tool", None),
        ({"epic"}, "Epic: build a thing", None),  # a development epic
        ({"bug"}, "fix: a thing", None),  # a non-epic
        (set(), "Archive mq-protocol-gateway (read-only)", None),
    ],
)
def test_queue_or_archive_kind(labels: set[str], title: str, expected: str | None) -> None:
    row = {"labels": [{"name": name} for name in sorted(labels)], "title": title}
    with (
        patch("vergil_tooling.lib.epics._container_parent", return_value=None),
        patch("vergil_tooling.lib.epics.github.read_json", return_value=row) as read,
    ):
        assert epics.queue_or_archive_kind(EPIC) == expected
    read.assert_called_once_with(
        "issue", "view", "40", "--repo", "org/.github", "--json", "labels,title"
    )


def test_queue_or_archive_kind_read_failure_raises() -> None:
    error = github.GitHubAPIError(1, ["gh"], None, "HTTP 502")
    with (
        patch("vergil_tooling.lib.epics.github.read_json", side_effect=error),
        pytest.raises(github.GitHubAPIError),
    ):
        epics.queue_or_archive_kind(EPIC)


@pytest.mark.parametrize(
    ("labels", "expected"),
    [
        ({"epic", "intake"}, "intake"),
        ({"epic", "planning"}, "planning"),
        ({"epic", "ad-hoc"}, None),  # a routed task under ad-hoc is buildable
        ({"epic"}, None),  # a task under a finite epic is buildable
        ({"archive", "intake"}, None),  # a drained, closed item is not queued
        ({"epic", "hoshin"}, None),  # a hoshin logbook task is PR-workable
    ],
)
def test_unbuildable_parent_kind_queue_unchanged(labels: set[str], expected: str | None) -> None:
    with (
        patch("vergil_tooling.lib.epics.native_parent_of", return_value=EPIC) as mock_parent,
        patch("vergil_tooling.lib.epics._container_parent", return_value=None),
        patch("vergil_tooling.lib.epics._labels", return_value=labels) as mock_labels,
    ):
        assert epics.unbuildable_parent_kind("org/repo-a#101", default_repo="org/x") == expected
    mock_parent.assert_called_once_with(IssueRef("org", "repo-a", 101))
    mock_labels.assert_called_once_with(EPIC)


def test_unbuildable_parent_kind_operations() -> None:
    # An ops issue, under the operations epic, is never the task a PR closes.
    with (
        patch("vergil_tooling.lib.epics.native_parent_of", return_value=EPIC) as mock_parent,
        patch("vergil_tooling.lib.epics._container_parent", return_value=None),
        patch("vergil_tooling.lib.epics._labels", return_value={"epic", "operations"}),
    ):
        assert epics.unbuildable_parent_kind("org/repo-a#101", default_repo="org/x") == (
            "operations"
        )
    mock_parent.assert_called_once_with(IssueRef("org", "repo-a", 101))


@pytest.mark.parametrize(
    ("labels", "expected"),
    [
        ({"epic", "intake"}, "intake"),
        ({"epic", "operations"}, "operations"),
        ({"archive", "operations"}, None),  # an archive is not the live epic
        ({"epic", "hoshin"}, None),
        ({"epic"}, None),
        (set(), None),
    ],
)
def test_unbuildable_kind(labels: set[str], expected: str | None) -> None:
    with (
        patch("vergil_tooling.lib.epics._container_parent", return_value=None),
        patch("vergil_tooling.lib.epics._labels", return_value=labels) as mock_labels,
    ):
        assert epics.unbuildable_kind(EPIC) == expected
    mock_labels.assert_called_once_with(EPIC)


def test_queue_refusal_message_operations() -> None:
    assert epics.queue_refusal_message("org/tool#7", "operations") == (
        "--issue (org/tool#7) is under the operations epic; it is an ops issue, which no PR "
        "closes: file the fix as a follow-up task in its own repo, and close the ops issue "
        "by hand once the problem is dealt with."
    )


def test_unbuildable_parent_kind_bare_ref_uses_default_repo() -> None:
    with (
        patch("vergil_tooling.lib.epics.native_parent_of", return_value=EPIC) as mock_parent,
        patch("vergil_tooling.lib.epics._container_parent", return_value=None),
        patch("vergil_tooling.lib.epics._labels", return_value={"epic", "intake"}),
    ):
        assert epics.unbuildable_parent_kind("#101", default_repo="org/repo-a") == "intake"
    mock_parent.assert_called_once_with(TASK)


def test_unbuildable_parent_kind_unparented_is_none() -> None:
    with (
        patch("vergil_tooling.lib.epics.native_parent_of", return_value=None),
        patch("vergil_tooling.lib.epics._container_parent", return_value=None),
        patch("vergil_tooling.lib.epics._labels") as mock_labels,
    ):
        assert epics.unbuildable_parent_kind("#101", default_repo="org/repo-a") is None
    mock_labels.assert_not_called()


def test_unbuildable_parent_kind_unparseable_ref_is_none() -> None:
    with patch("vergil_tooling.lib.epics.native_parent_of") as mock_parent:
        assert epics.unbuildable_parent_kind("#101", default_repo="") is None
        assert epics.unbuildable_parent_kind("not-a-ref", default_repo="org/repo") is None
    mock_parent.assert_not_called()


def test_unbuildable_parent_kind_propagates_lookup_failure() -> None:
    # A failed lookup is never read as a buildable parent: it raises, and the caller
    # decides (report-ready defers loudly; vrg-submit-pr fails).
    with (
        patch("vergil_tooling.lib.epics.native_parent_of", side_effect=OSError("gh")),
        pytest.raises(OSError, match="gh"),
    ):
        epics.unbuildable_parent_kind("#101", default_repo="org/repo-a")


def test_queue_refusal_message_intake() -> None:
    assert epics.queue_refusal_message("#7", "intake") == (
        "--issue (#7) is in the intake queue; it is not buildable until it is routed. "
        "Route it with epic-review intake first."
    )


def test_queue_refusal_message_planning() -> None:
    assert epics.queue_refusal_message("org/repo#7", "planning") == (
        "--issue (org/repo#7) is in the planning queue; it is not buildable until its "
        "epic is expanded. Expand it with epic-create first."
    )


def test_queue_refusal_message_rejects_unknown_kind() -> None:
    with pytest.raises(ValueError, match="not a queue kind: 'ad-hoc'"):
        epics.queue_refusal_message("#7", "ad-hoc")


def test_is_managed_repo_true_when_vergil_toml_present() -> None:
    with patch(
        "vergil_tooling.lib.github.read_json", return_value={"name": "vergil.toml"}
    ) as mock_read:
        assert epics.is_managed_repo("org/tool") is True
    assert mock_read.call_args.args == ("api", "repos/org/tool/contents/vergil.toml")


def test_is_managed_repo_false_on_404() -> None:
    err = github.GitHubAPIError(1, ["gh", "api"], "", "gh: Not Found (HTTP 404)")
    with patch("vergil_tooling.lib.github.read_json", side_effect=err):
        assert epics.is_managed_repo("org/tool") is False


def test_is_managed_repo_propagates_other_api_errors() -> None:
    err = github.GitHubAPIError(1, ["gh", "api"], "", "HTTP 502: bad gateway")
    with (
        patch("vergil_tooling.lib.github.read_json", side_effect=err),
        pytest.raises(github.GitHubAPIError),
    ):
        epics.is_managed_repo("org/tool")


def test_native_parent_of_returns_native_parent() -> None:
    data = _parent_answer(40)
    with (
        patch("vergil_tooling.lib.epics._node_id", return_value="NODE"),
        patch("vergil_tooling.lib.github.graphql", return_value=data),
    ):
        assert epics.native_parent_of(TASK) == IssueRef("org", ".github", 40)


def test_native_parent_of_ignores_body_parent_line() -> None:
    no_parent = {"node": {"parent": None}}
    with (
        patch("vergil_tooling.lib.epics._node_id", return_value="NODE"),
        patch("vergil_tooling.lib.github.graphql", return_value=no_parent),
        patch(
            "vergil_tooling.lib.github.read_output", return_value="Parent: org/.github#5\n"
        ) as mock_body,
    ):
        assert epics.native_parent_of(TASK) is None
    mock_body.assert_not_called()


def test_native_parent_of_none_when_graphql_returns_nothing() -> None:
    with (
        patch("vergil_tooling.lib.epics._node_id", return_value="NODE"),
        patch("vergil_tooling.lib.github.graphql", return_value=None),
    ):
        assert epics.native_parent_of(TASK) is None


def test_resolve_orphan_epic_is_the_intake_epic() -> None:
    intake = IssueRef("org", ".github", 7)
    with patch("vergil_tooling.lib.epics.ensure_intake_epic", return_value=intake) as mock_in:
        assert epics.resolve_orphan_epic("org/tool") == intake
    mock_in.assert_called_once_with("org/tool")


def test_resolve_epic_ref_intake_and_planning_sentinels() -> None:
    intake = IssueRef("org", ".github", 7)
    planning = IssueRef("org", ".github", 8)
    with (
        patch("vergil_tooling.lib.epics.ensure_intake_epic", return_value=intake) as mock_in,
        patch("vergil_tooling.lib.epics.ensure_planning_epic", return_value=planning) as mock_pl,
        patch("vergil_tooling.lib.epics.is_epic") as mock_is_epic,
    ):
        assert epics.resolve_epic_ref("intake", repo="org/tool") == intake
        assert epics.resolve_epic_ref("planning", repo="org/tool") == planning
    mock_in.assert_called_once_with("org/tool")
    mock_pl.assert_called_once_with("org/tool")
    mock_is_epic.assert_not_called()


@pytest.mark.parametrize("kind_label", ["intake", "planning"])
def test_rollup_never_closes_intake_or_planning_epic(kind_label: str) -> None:
    live = IssueRef("org", ".github", 7)
    with (
        patch("vergil_tooling.lib.epics.parent_of", return_value=live),
        patch("vergil_tooling.lib.epics._container_parent", return_value=None),
        patch("vergil_tooling.lib.epics._labels", return_value={"epic", kind_label}),
        patch("vergil_tooling.lib.epics.all_children_closed", return_value=True) as mock_all,
        patch("vergil_tooling.lib.epics.drain_standing_child") as mock_drain,
        patch("vergil_tooling.lib.github.run") as mock_run,
    ):
        epics.rollup(TASK)
    mock_run.assert_not_called()
    mock_all.assert_not_called()
    # Perpetual: never closed — the closed child drains into an archive instead.
    kind = epics.INTAKE if kind_label == "intake" else epics.PLANNING
    mock_drain.assert_called_once_with(kind, live, TASK)


# -- generalized archive drain: intake / planning (epic vergil-project/.github#176, Task 2) --

Q4_NOW = datetime(2026, 10, 23, tzinfo=UTC)  # 2026-Q4


def test_archive_title_intake() -> None:
    assert epics.archive_title(epics.INTAKE, "org", "2026-Q4") == "Archive (intake): org — 2026-Q4"
    assert (
        epics.archive_title(epics.INTAKE, "org", "2026-Q4", segment=2)
        == "Archive (intake): org — 2026-Q4 (2)"
    )


def test_archive_title_planning() -> None:
    assert (
        epics.archive_title(epics.PLANNING, "secret", "2026-Q4")
        == "Archive (planning): secret — 2026-Q4"
    )


def test_archive_title_adhoc_unchanged() -> None:
    # The ad-hoc output is byte-identical to the pre-generalization form.
    assert epics.archive_title(epics.ADHOC, "tool", "2026-Q4") == "Archive (ad hoc): tool — 2026-Q4"
    assert (
        epics.archive_title(epics.ADHOC, "tool", "2026-Q4", 3)
        == "Archive (ad hoc): tool — 2026-Q4 (3)"
    )


def test_archive_re_is_per_kind() -> None:
    m = epics.archive_re(epics.INTAKE).match("Archive (intake): org — 2026-Q4 (2)")
    assert m and m.group("name") == "org"
    assert m.group("quarter") == "2026-Q4" and m.group("segment") == "2"
    # Each kind recognizes only its own archives, never another kind's or a live epic.
    assert epics.archive_re(epics.INTAKE).match("Archive (planning): org — 2026-Q4") is None
    assert epics.archive_re(epics.PLANNING).match("Archive (intake): org — 2026-Q4") is None
    assert epics.archive_re(epics.ADHOC).match("Archive (intake): org — 2026-Q4") is None
    assert epics.archive_re(epics.INTAKE).match("Epic (intake): org") is None


def test_ensure_standing_archive_intake_creates_with_kind_labels_and_body() -> None:
    created = "https://github.com/org/.github/issues/501"
    with (
        patch("vergil_tooling.lib.github.read_json", return_value=[]) as mock_list,
        patch("vergil_tooling.lib.epics.ensure_labels") as mock_labels,
        patch("vergil_tooling.lib.github.create_issue", return_value=created) as mock_create,
    ):
        ref = epics.ensure_standing_archive(epics.INTAKE, "org/.github", "org", "2026-Q4")
    assert ref == IssueRef("org", ".github", 501)
    kwargs = mock_create.call_args.kwargs
    assert kwargs["repo"] == "org/.github"
    assert kwargs["title"] == "Archive (intake): org — 2026-Q4"
    assert kwargs["labels"] == ["archive", "intake"]
    assert kwargs["body"] == "Intake items for org closed in 2026-Q4. Managed automatically.\n"
    mock_labels.assert_called_once_with("org/.github", ("archive", "intake"))
    # Only the new-form lookup ran: intake has no legacy archive form to heal.
    assert mock_list.call_count == 1
    args = list(mock_list.call_args.args)
    assert "intake" in args and "ad-hoc" not in args


def test_ensure_standing_archive_adhoc_body_unchanged() -> None:
    created = "https://github.com/org/.github/issues/88"
    with (
        patch("vergil_tooling.lib.github.read_json", return_value=[]),
        patch("vergil_tooling.lib.epics.ensure_labels"),
        patch("vergil_tooling.lib.github.create_issue", return_value=created) as mock_create,
    ):
        epics.ensure_standing_archive(epics.ADHOC, "org/.github", "tooling", "2026-Q3")
    assert (
        mock_create.call_args.kwargs["body"]
        == "Ad-hoc work in org/tooling finished in 2026-Q3. Managed automatically.\n"
    )


def test_standing_archive_segments_intake_filters_by_name_and_quarter() -> None:
    rows = [
        {"number": 12, "title": "Archive (intake): org — 2026-Q4 (2)"},
        {"number": 11, "title": "Archive (intake): org — 2026-Q4"},
        {"number": 10, "title": "Archive (intake): org — 2026-Q3"},  # other quarter
        {"number": 9, "title": "Epic (intake): org"},  # live epic, not an archive
    ]
    with patch("vergil_tooling.lib.github.read_json", return_value=rows) as mock_list:
        got = epics._standing_archive_segments(epics.INTAKE, "org/.github", "org", "2026-Q4")
    assert got == [(1, IssueRef("org", ".github", 11)), (2, IssueRef("org", ".github", 12))]
    args = list(mock_list.call_args.args)
    assert "archive" in args and "intake" in args


def test_list_open_standing_archives_planning() -> None:
    rows = [
        {"number": 20, "title": "Archive (planning): org — 2026-Q3"},
        {"number": 21, "title": "Epic (planning): org"},
    ]
    with patch("vergil_tooling.lib.github.read_json", return_value=rows):
        got = epics.list_open_standing_archives(epics.PLANNING, "org/.github")
    assert got == [(IssueRef("org", ".github", 20), "2026-Q3")]


def test_plan_standing_drain_intake() -> None:
    live = IssueRef("org", ".github", 9)
    kids = [
        ChildState(IssueRef("org", "tool", 1), "CLOSED", "t", "2026-10-23T00:00:00Z"),
        ChildState(IssueRef("org", "tool", 2), "OPEN", "t", ""),
    ]
    with (
        patch("vergil_tooling.lib.epics.find_standing_epic", return_value=live) as mock_find,
        patch("vergil_tooling.lib.epics.child_states", return_value=kids),
        patch(
            "vergil_tooling.lib.epics.list_open_standing_archives",
            return_value=[
                (IssueRef("org", ".github", 30), "2026-Q3"),
                (IssueRef("org", ".github", 31), "2026-Q4"),
            ],
        ) as mock_archives,
    ):
        plan = epics.plan_standing_drain(epics.INTAKE, "org/.github", "org", now=Q4_NOW)
    assert plan == epics.DrainPlan(
        live=live,
        moves=[(IssueRef("org", "tool", 1), "2026-Q4")],
        close=[IssueRef("org", ".github", 30)],
    )
    mock_find.assert_called_once_with(epics.INTAKE, "org/.github", "org")
    mock_archives.assert_called_once_with(epics.INTAKE, "org/.github")


def test_find_standing_epic_uses_kind_title_and_labels() -> None:
    rows = [{"number": 9, "title": "Epic (planning): org"}]
    with patch("vergil_tooling.lib.github.read_json", return_value=rows) as mock_list:
        got = epics.find_standing_epic(epics.PLANNING, "org/.github", "org")
    assert got == IssueRef("org", ".github", 9)
    args = list(mock_list.call_args.args)
    assert "epic" in args and "planning" in args


_INTAKE_PARENT = IssueRef("org", ".github", 9)


def test_rollup_drains_closed_intake_child_into_quarter_archive() -> None:
    task = IssueRef("org", "tool", 1)
    arch = IssueRef("org", ".github", 501)
    with (
        patch("vergil_tooling.lib.epics.parent_of", return_value=_INTAKE_PARENT),
        patch("vergil_tooling.lib.epics._container_parent", return_value=None),
        patch("vergil_tooling.lib.epics._labels", return_value={"epic", "intake"}),
        patch("vergil_tooling.lib.epics._issue_title", return_value="Epic (intake): org"),
        patch("vergil_tooling.lib.epics._issue_closed_at", return_value="2026-10-23T00:00:00Z"),
        patch("vergil_tooling.lib.epics.resolve_epic_home") as mock_home,
        patch(
            "vergil_tooling.lib.epics.ensure_writable_standing_archive", return_value=arch
        ) as mock_ens,
        patch("vergil_tooling.lib.epics._reparent_child") as mock_reparent,
        patch("vergil_tooling.lib.github.run") as mock_run,
    ):
        epics.rollup(task)
    mock_ens.assert_called_once_with(epics.INTAKE, "org/.github", "org", "2026-Q4")
    mock_reparent.assert_called_once_with(arch, task)
    mock_run.assert_not_called()  # the parent queue epic is never closed
    mock_home.assert_not_called()  # a queue archive is the sibling of its queue epic


def test_rollup_skips_noncanonical_intake_epic_loudly(capsys: pytest.CaptureFixture[str]) -> None:
    with (
        patch("vergil_tooling.lib.epics.parent_of", return_value=_INTAKE_PARENT),
        patch("vergil_tooling.lib.epics._container_parent", return_value=None),
        patch("vergil_tooling.lib.epics._labels", return_value={"epic", "intake"}),
        patch("vergil_tooling.lib.epics._issue_title", return_value="Epic (intake): elsewhere"),
        patch("vergil_tooling.lib.epics._issue_closed_at") as mock_closed,
        patch("vergil_tooling.lib.epics.ensure_writable_standing_archive") as mock_ens,
        patch("vergil_tooling.lib.epics._reparent_child") as mock_reparent,
    ):
        epics.rollup(TASK)
    mock_ens.assert_not_called()
    mock_reparent.assert_not_called()
    mock_closed.assert_not_called()
    err = capsys.readouterr().err
    assert "skipped intake drain" in err and "'Epic (intake): org'" in err


def test_rollup_intake_child_without_closed_at_is_noop() -> None:
    with (
        patch("vergil_tooling.lib.epics.parent_of", return_value=_INTAKE_PARENT),
        patch("vergil_tooling.lib.epics._container_parent", return_value=None),
        patch("vergil_tooling.lib.epics._labels", return_value={"epic", "intake"}),
        patch("vergil_tooling.lib.epics._issue_title", return_value="Epic (intake): org"),
        patch("vergil_tooling.lib.epics._issue_closed_at", return_value=""),
        patch("vergil_tooling.lib.epics.ensure_writable_standing_archive") as mock_ens,
        patch("vergil_tooling.lib.epics._reparent_child") as mock_reparent,
    ):
        epics.rollup(TASK)
    mock_ens.assert_not_called()
    mock_reparent.assert_not_called()


@pytest.mark.parametrize("kind_label", ["intake", "planning"])
def test_rollup_leaves_intake_archive_terminal(kind_label: str) -> None:
    # An archive carries 'archive' + the kind key and no 'epic', so it is terminal:
    # no drain, no close.
    archive = IssueRef("org", ".github", 501)
    with (
        patch("vergil_tooling.lib.epics.parent_of", return_value=archive),
        patch("vergil_tooling.lib.epics._container_parent", return_value=None),
        patch("vergil_tooling.lib.epics._labels", return_value={"archive", kind_label}),
        patch("vergil_tooling.lib.epics.drain_standing_child") as mock_drain,
        patch("vergil_tooling.lib.epics._reparent_child") as mock_reparent,
        patch("vergil_tooling.lib.github.run") as mock_run,
    ):
        epics.rollup(TASK)
    mock_drain.assert_not_called()
    mock_reparent.assert_not_called()
    mock_run.assert_not_called()


def test_drain_respects_segment_cap() -> None:
    # Single-child path: the intake head archive is at the 95-child cap, so the
    # next child goes to segment 2 of the same quarter.
    seg1 = IssueRef("org", ".github", 501)
    seg2 = IssueRef("org", ".github", 502)
    with (
        patch(
            "vergil_tooling.lib.epics._standing_archive_segments", return_value=[(1, seg1)]
        ) as mock_segments,
        patch("vergil_tooling.lib.epics._archive_child_count", return_value=95),
        patch("vergil_tooling.lib.epics.ensure_standing_archive", return_value=seg2) as mock_ens,
    ):
        got = epics.ensure_writable_standing_archive(epics.INTAKE, "org/.github", "org", "2026-Q4")
    assert got == seg2
    mock_segments.assert_called_once_with(epics.INTAKE, "org/.github", "org", "2026-Q4")
    mock_ens.assert_called_once_with(epics.INTAKE, "org/.github", "org", "2026-Q4", segment=2)


def test_apply_standing_drain_intake_fills_then_rolls() -> None:
    # Batch path: head at 94 takes one child, the rest roll into segment 2; the
    # past archive is closed.
    live = IssueRef("org", ".github", 9)
    seg1 = IssueRef("org", ".github", 501)
    seg2 = IssueRef("org", ".github", 502)
    past = IssueRef("org", ".github", 400)
    kids = [IssueRef("org", "tool", n) for n in (1, 2)]
    plan = epics.DrainPlan(live=live, moves=[(k, "2026-Q4") for k in kids], close=[past])
    with (
        patch("vergil_tooling.lib.epics._standing_archive_segments", return_value=[(1, seg1)]),
        patch("vergil_tooling.lib.epics._archive_child_count", return_value=94),
        patch("vergil_tooling.lib.epics.ensure_standing_archive", return_value=seg2) as mock_ens,
        patch("vergil_tooling.lib.epics._reparent_child") as mock_reparent,
        patch("vergil_tooling.lib.github.run") as mock_run,
    ):
        epics.apply_standing_drain(epics.INTAKE, "org/.github", "org", plan)
    mock_ens.assert_called_once_with(epics.INTAKE, "org/.github", "org", "2026-Q4", segment=2)
    assert [c.args for c in mock_reparent.call_args_list] == [(seg1, kids[0]), (seg2, kids[1])]
    assert mock_run.call_args.args == ("issue", "close", "400", "--repo", "org/.github")


def test_apply_standing_drain_leaves_an_archived_repo_child_in_place(
    archived_repos: set[tuple[str, str]], capsys: pytest.CaptureFixture[str]
) -> None:
    # A closed child in an archived repo is reported and left under the live
    # epic; the other child moves and the past archive still closes (#5309).
    archived_repos.add(("org", "old"))
    live = IssueRef("org", ".github", 9)
    arch = IssueRef("org", ".github", 501)
    stuck = IssueRef("org", "old", 1)
    moved = IssueRef("org", "tool", 2)
    plan = epics.DrainPlan(live=live, moves=[(stuck, "2026-Q4"), (moved, "2026-Q4")], close=[])
    with (
        patch("vergil_tooling.lib.epics._standing_archive_head", return_value=(1, arch)),
        patch("vergil_tooling.lib.epics._archive_child_count", return_value=0),
        patch("vergil_tooling.lib.epics._reparent_child") as mock_reparent,
    ):
        epics.apply_standing_drain(epics.INTAKE, "org/.github", "org", plan)
    mock_reparent.assert_called_once_with(arch, moved)
    assert "left org/old#1 in place: its repo org/old is archived" in capsys.readouterr().out


def test_apply_standing_drain_reports_a_child_archived_during_the_move(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # The repo is archived between the check and the move: GitHub's read-only
    # refusal is reported, and the drain goes on with the other child.
    live = IssueRef("org", ".github", 9)
    arch = IssueRef("org", ".github", 501)
    first = IssueRef("org", "tool", 1)
    second = IssueRef("org", "tool", 2)
    plan = epics.DrainPlan(live=live, moves=[(first, "2026-Q4"), (second, "2026-Q4")], close=[])
    with (
        patch("vergil_tooling.lib.epics._standing_archive_head", return_value=(1, arch)),
        patch("vergil_tooling.lib.epics._archive_child_count", return_value=0),
        patch(
            "vergil_tooling.lib.epics._reparent_child",
            side_effect=[_ARCHIVED_REFUSAL, None],
        ) as mock_reparent,
    ):
        epics.apply_standing_drain(epics.INTAKE, "org/.github", "org", plan)
    assert [c.args for c in mock_reparent.call_args_list] == [(arch, first), (arch, second)]
    assert "left org/tool#1 in place" in capsys.readouterr().out


def test_apply_standing_drain_fails_on_any_other_failure_to_move_a_child() -> None:
    live = IssueRef("org", ".github", 9)
    arch = IssueRef("org", ".github", 501)
    plan = epics.DrainPlan(live=live, moves=[(IssueRef("org", "tool", 1), "2026-Q4")], close=[])
    other = github.GitHubAPIError(
        1, ["gh", "api", "graphql"], stderr="gh: Sub issue may only have one parent"
    )
    with (
        patch("vergil_tooling.lib.epics._standing_archive_head", return_value=(1, arch)),
        patch("vergil_tooling.lib.epics._archive_child_count", return_value=0),
        patch("vergil_tooling.lib.epics._reparent_child", side_effect=other),
        pytest.raises(github.GitHubAPIError, match="Sub issue may only have one parent"),
    ):
        epics.apply_standing_drain(epics.INTAKE, "org/.github", "org", plan)


def test_drain_standing_org_sweep_goes_on_past_an_archived_repo_child(
    archived_repos: set[tuple[str, str]], capsys: pytest.CaptureFixture[str]
) -> None:
    # The scheduled sweep: an archived-repo child in the intake epic is left in
    # place and reported, and the planning kind still drains (#5309).
    archived_repos.add(("org", "old"))
    live_intake = IssueRef("org", ".github", 9)
    live_planning = IssueRef("org", ".github", 10)
    arch = IssueRef("org", ".github", 501)
    intake_plan = epics.DrainPlan(
        live=live_intake, moves=[(IssueRef("org", "old", 1), "2026-Q3")], close=[]
    )
    planning_child = IssueRef("org", "tool", 2)
    planning_plan = epics.DrainPlan(
        live=live_planning, moves=[(planning_child, "2026-Q3")], close=[]
    )
    plans = {epics.INTAKE: intake_plan, epics.PLANNING: planning_plan}
    with (
        patch(
            "vergil_tooling.lib.epics.plan_standing_drain",
            side_effect=lambda kind, *_a, **_k: plans.get(kind),
        ),
        patch("vergil_tooling.lib.epics._standing_archive_head", return_value=(1, arch)),
        patch("vergil_tooling.lib.epics._archive_child_count", return_value=0),
        patch("vergil_tooling.lib.epics._reparent_child") as mock_reparent,
    ):
        epics.drain_standing_org("org", apply=True, now=Q4_NOW)
    mock_reparent.assert_called_once_with(arch, planning_child)
    assert "left org/old#1 in place" in capsys.readouterr().out


def test_drain_standing_org_covers_only_dotgithub() -> None:
    # Every queue and the hoshin epic live in <org>/.github: no repo is listed.
    seen: list[tuple[str, str, str]] = []

    def fake_plan(
        kind: epics.StandingKind, home: str, name: str, *, now: datetime
    ) -> epics.DrainPlan:
        seen.append((kind.key, home, name))
        owner, repo = home.split("/", 1)
        return epics.DrainPlan(IssueRef(owner, repo, 1), moves=[], close=[])

    with (
        patch("vergil_tooling.lib.github.list_org_repos") as mock_repos,
        patch("vergil_tooling.lib.epics.plan_standing_drain", side_effect=fake_plan),
        patch("vergil_tooling.lib.epics.apply_standing_drain") as mock_apply,
    ):
        plans = epics.drain_standing_org("org", apply=True, now=Q4_NOW)
    mock_repos.assert_not_called()
    assert seen == [
        ("intake", "org/.github", "org"),
        ("planning", "org/.github", "org"),
        ("deferred", "org/.github", "org"),
        ("hoshin", "org/.github", "org"),
        ("operations", "org/.github", "org"),
    ]
    assert len(plans) == 5
    assert [c.args[:3] for c in mock_apply.call_args_list] == [
        (epics.INTAKE, "org/.github", "org"),
        (epics.PLANNING, "org/.github", "org"),
        (epics.DEFERRED, "org/.github", "org"),
        (epics.HOSHIN, "org/.github", "org"),
        (epics.OPERATIONS, "org/.github", "org"),
    ]


def test_drain_standing_org_dry_run_never_applies_and_drops_absent_epics() -> None:
    live = IssueRef("org", ".github", 9)
    plan = epics.DrainPlan(live, moves=[], close=[])
    with (
        patch(
            "vergil_tooling.lib.epics.plan_standing_drain",
            side_effect=lambda kind, *_a, **_k: plan if kind is epics.INTAKE else None,
        ),
        patch("vergil_tooling.lib.epics.apply_standing_drain") as mock_apply,
    ):
        plans = epics.drain_standing_org("org", apply=False, now=Q4_NOW)
    assert plans == [plan]  # no planning epic yet -> no plan for it
    mock_apply.assert_not_called()


def test_drain_standing_org_skips_home_that_raises(capsys: pytest.CaptureFixture[str]) -> None:
    good = epics.DrainPlan(IssueRef("org", ".github", 10), moves=[], close=[])

    def fake_plan(
        kind: epics.StandingKind, home: str, name: str, *, now: datetime
    ) -> epics.DrainPlan:
        if kind is epics.INTAKE:
            raise ValueError("multiple intake epics — corruption")
        return good

    with (
        patch("vergil_tooling.lib.epics.plan_standing_drain", side_effect=fake_plan),
        patch("vergil_tooling.lib.epics.apply_standing_drain") as mock_apply,
    ):
        plans = epics.drain_standing_org("org", apply=True, now=Q4_NOW)  # must NOT raise
    assert plans == [good, good, good, good]
    assert [c.args for c in mock_apply.call_args_list] == [
        (epics.PLANNING, "org/.github", "org", good),
        (epics.DEFERRED, "org/.github", "org", good),
        (epics.HOSHIN, "org/.github", "org", good),
        (epics.OPERATIONS, "org/.github", "org", good),
    ]
    assert "skipped intake drain in org/.github: multiple intake epics" in capsys.readouterr().err


# -- EPIC_SENTINELS (#3514) ---------------------------------------------------


def test_epic_sentinels_are_the_standing_kinds_sentinels() -> None:
    assert epics.EPIC_SENTINELS == (
        "adhoc",
        "intake",
        "planning",
        "deferred",
        "hoshin",
        "operations",
    )
    assert tuple(k.sentinel for k in epics.STANDING_KINDS) == epics.EPIC_SENTINELS


@pytest.mark.parametrize(
    ("epic_sentinel", "ensure"),
    [
        ("adhoc", "ensure_adhoc_epic"),
        ("intake", "ensure_intake_epic"),
        ("planning", "ensure_planning_epic"),
        ("deferred", "ensure_deferred_epic"),
        ("hoshin", "ensure_hoshin_epic"),
        ("operations", "ensure_operations_epic"),
    ],
)
def test_resolve_epic_ref_handles_every_sentinel(epic_sentinel: str, ensure: str) -> None:
    """Every EPIC_SENTINELS entry is resolved by its ensure_* helper, never parsed."""
    epic = IssueRef("org", ".github", 9)
    with (
        patch(f"vergil_tooling.lib.epics.{ensure}", return_value=epic) as mock_ensure,
        patch("vergil_tooling.lib.epics.qualify_epic_ref") as mock_qualify,
    ):
        assert epics.resolve_epic_ref(epic_sentinel, repo="org/tool") == epic
    mock_ensure.assert_called_once_with("org/tool")
    mock_qualify.assert_not_called()
    assert epic_sentinel in epics.EPIC_SENTINELS


# -- DEFERRED standing queue kind (epic .github#508) ---------------------------


def test_deferred_is_a_standing_queue_kind() -> None:
    assert epics.DEFERRED in epics.STANDING_KINDS
    assert epics.QUEUE_KINDS == (epics.INTAKE, epics.PLANNING, epics.DEFERRED)
    assert "deferred" in epics.EPIC_SENTINELS
    assert epics.standing_kind_of({"epic", "deferred"}) is epics.DEFERRED
    assert epics.standing_kind_of({"archive", "deferred"}) is None


def test_deferred_kind_fields() -> None:
    kind = epics.DEFERRED
    assert kind.key == "deferred"
    assert kind.sentinel == "deferred"
    assert kind.title_prefix == "Epic (deferred): "
    assert kind.labels == ("epic", "deferred")
    assert kind.archive_prefix == "Archive (deferred): "
    assert kind.archive_labels == ("archive", "deferred")
    assert kind.body.format(owner="org", name="org") == (
        "Perpetual deferred queue for org: evaluated items parked until their revival "
        "conditions are met.\n"
    )


def test_deferred_label_is_defined() -> None:
    names = {label["name"] for label in load_labels()["labels"]}
    assert "deferred" in names


def test_queue_kind_by_key() -> None:
    assert epics.QUEUE_KIND_BY_KEY == {
        "intake": epics.INTAKE,
        "planning": epics.PLANNING,
        "deferred": epics.DEFERRED,
    }


def test_archive_re_matches_deferred_archive() -> None:
    m = epics.archive_re(epics.DEFERRED).match("Archive (deferred): org — 2026-Q4")
    assert m and m["name"] == "org" and m["quarter"] == "2026-Q4"
    assert epics.archive_re(epics.DEFERRED).match("Archive (planning): org — 2026-Q4") is None
    assert epics.archive_re(epics.DEFERRED).match("Epic (deferred): org") is None


@pytest.mark.parametrize(
    ("labels", "queue", "container"),
    [
        ({"epic", "deferred"}, "deferred", "deferred"),
        ({"epic", "intake"}, "intake", "intake"),
        ({"epic", "planning"}, "planning", "planning"),
        ({"epic", "ad-hoc"}, None, "ad-hoc"),
        ({"epic"}, None, None),  # a development epic is not a container
        ({"archive", "deferred"}, None, None),  # archives are not live containers
    ],
)
def test_queue_kind_and_container_kind_deferred_and_adhoc(
    labels: set[str], queue: str | None, container: str | None
) -> None:
    with (
        patch("vergil_tooling.lib.epics._container_parent", return_value=None),
        patch("vergil_tooling.lib.epics._labels", return_value=labels),
    ):
        assert epics.queue_kind(EPIC) == queue
        assert epics.container_kind(EPIC) == container


def test_unbuildable_parent_kind_deferred() -> None:
    with (
        patch("vergil_tooling.lib.epics.native_parent_of", return_value=EPIC),
        patch("vergil_tooling.lib.epics._container_parent", return_value=None),
        patch("vergil_tooling.lib.epics._labels", return_value={"epic", "deferred"}),
    ):
        assert epics.unbuildable_parent_kind("#101", default_repo="org/repo-a") == "deferred"


def test_ensure_deferred_epic_uses_queue_home() -> None:
    epic = IssueRef("org", ".github", 10)
    with (
        patch("vergil_tooling.lib.epics.resolve_epic_home", return_value="org/.github"),
        patch("vergil_tooling.lib.epics.ensure_standing_epic", return_value=epic) as mock_ens,
    ):
        assert epics.ensure_deferred_epic("org/tool") == epic
    mock_ens.assert_called_once_with(epics.DEFERRED, "org/.github", "org")


def test_ensure_deferred_epic_creates_with_kind_labels() -> None:
    # ensure_standing_epic ensures the kind's labels at the point of use (#3378).
    created = "https://github.com/org/.github/issues/10"
    with (
        patch("vergil_tooling.lib.epics.resolve_epic_home", return_value="org/.github"),
        patch(
            "vergil_tooling.lib.github.read_json",
            side_effect=[[], [{"number": 10, "title": "Epic (deferred): org"}]],
        ),
        patch("vergil_tooling.lib.epics.ensure_labels") as mock_ensure,
        patch("vergil_tooling.lib.github.create_issue", return_value=created) as mock_create,
    ):
        assert epics.ensure_deferred_epic("org/tool") == IssueRef("org", ".github", 10)
    mock_ensure.assert_called_once_with("org/.github", ["epic", "deferred", "epic-management"])
    kwargs = mock_create.call_args.kwargs
    assert kwargs["title"] == "Epic (deferred): org"
    assert kwargs["labels"] == ["epic", "deferred", "epic-management"]
    assert kwargs["body"].startswith("Perpetual deferred queue for org:")


def test_queue_refusal_message_deferred() -> None:
    msg = epics.queue_refusal_message("org/tool#5", "deferred")
    assert msg == (
        "--issue (org/tool#5) is in the deferred queue; it is deferred until its "
        "revival conditions are met. Revive it with epic-review deferred first."
    )


def test_queue_epic_bodies_name_no_skill() -> None:
    # A queue epic's body names no skill: skill names change, and a body stamped
    # on an epic is not rewritten when they do.
    skills = ("intake-review", "planning-review", "deferred-review", "epic-review", "epic-create")
    for kind in epics.QUEUE_KINDS:
        for skill in skills:
            assert skill not in kind.body, (kind.key, skill)


def test_queue_refusal_tails_name_epic_review() -> None:
    tails = epics._QUEUE_REFUSAL_TAILS
    assert tails["intake"].endswith("Route it with epic-review intake first.")
    assert tails["deferred"].endswith("Revive it with epic-review deferred first.")
    assert tails["planning"] == (
        "it is not buildable until its epic is expanded. Expand it with epic-create first."
    )


def test_deferred_route_only_points_at_intake_route() -> None:
    assert "vrg-intake-route" in epics.DEFERRED_ROUTE_ONLY


def test_drain_standing_org_covers_deferred() -> None:
    seen: list[epics.StandingKind] = []

    def fake_plan(
        kind: epics.StandingKind, home: str, name: str, *, now: datetime
    ) -> epics.DrainPlan | None:
        seen.append(kind)
        return None

    with patch("vergil_tooling.lib.epics.plan_standing_drain", side_effect=fake_plan):
        epics.drain_standing_org("org", apply=False, now=Q4_NOW)
    assert seen == [epics.INTAKE, epics.PLANNING, epics.DEFERRED, epics.HOSHIN, epics.OPERATIONS]


# -- HOSHIN standing kind (epic vergil-project/.github#1417) -------------------


def test_hoshin_is_standing_not_queue() -> None:
    kind = epics.HOSHIN
    assert kind in epics.STANDING_KINDS
    assert kind not in epics.QUEUE_KINDS
    assert "hoshin" not in epics.QUEUE_KIND_BY_KEY
    assert epics.DRAINED_STANDING_KINDS == (
        epics.INTAKE,
        epics.PLANNING,
        epics.DEFERRED,
        epics.HOSHIN,
        epics.OPERATIONS,
    )
    assert (kind.key, kind.sentinel) == ("hoshin", "hoshin")
    assert kind.title_prefix == "Epic (hoshin): "
    assert kind.labels == ("epic", "hoshin")
    assert kind.archive_prefix == "Archive (hoshin): "
    assert kind.archive_labels == ("archive", "hoshin")
    assert "hoshin" in epics.EPIC_SENTINELS
    assert epics.standing_kind_of({"epic", "hoshin"}) is kind
    assert epics.standing_kind_of({"archive", "hoshin"}) is None
    assert epics.is_standing({"epic", "hoshin"})
    with (
        patch("vergil_tooling.lib.epics._container_parent", return_value=None),
        patch("vergil_tooling.lib.epics._labels", return_value={"epic", "hoshin"}),
    ):
        assert epics.queue_kind(EPIC) is None
        assert epics.container_kind(EPIC) == "hoshin"


def test_hoshin_label_is_defined() -> None:
    names = {label["name"] for label in load_labels()["labels"]}
    assert "hoshin" in names


def test_adhoc_body_states_the_standalone_rule() -> None:
    body = epics.ADHOC.body.format(owner="org", name="tool")
    assert "standalone, single-issue work only" in body
    assert "A task owned by any epic or skill never goes here." in body


def test_resolve_epic_ref_hoshin() -> None:
    # --epic hoshin for vergil-project/docs: Epic (hoshin): vergil-project in its .github.
    created = "https://github.com/vergil-project/.github/issues/77"
    with (
        patch("vergil_tooling.lib.github.repo_exists", return_value=True) as mock_exists,
        patch(
            "vergil_tooling.lib.github.read_json",
            side_effect=[[], [{"number": 77, "title": "Epic (hoshin): vergil-project"}]],
        ),
        patch("vergil_tooling.lib.epics.ensure_labels") as mock_ensure,
        patch("vergil_tooling.lib.github.create_issue", return_value=created) as mock_create,
        patch("vergil_tooling.lib.epics.is_epic") as mock_is_epic,
    ):
        got = epics.resolve_epic_ref("hoshin", repo="vergil-project/docs")
    assert got == IssueRef("vergil-project", ".github", 77)
    mock_exists.assert_called_once_with("vergil-project", ".github")
    mock_is_epic.assert_not_called()
    mock_ensure.assert_called_once_with(
        "vergil-project/.github", ["epic", "hoshin", "epic-management"]
    )
    kwargs = mock_create.call_args.kwargs
    assert kwargs["repo"] == "vergil-project/.github"
    assert kwargs["title"] == "Epic (hoshin): vergil-project"
    assert kwargs["labels"] == ["epic", "hoshin", "epic-management"]
    assert kwargs["body"].startswith("Perpetual hoshin epic for vergil-project:")


def test_ensure_hoshin_epic_reuses_existing() -> None:
    existing = IssueRef("org", ".github", 12)
    with (
        patch("vergil_tooling.lib.github.repo_exists", return_value=True),
        patch("vergil_tooling.lib.epics._find_epic_by_title", return_value=existing) as mock_find,
        patch("vergil_tooling.lib.github.create_issue") as mock_create,
    ):
        assert epics.ensure_hoshin_epic("org/docs") == existing
    mock_find.assert_called_once_with(
        "org/.github", "Epic (hoshin): org", labels=("epic", "hoshin"), states="all"
    )
    mock_create.assert_not_called()


def test_hoshin_home_is_org_dotgithub() -> None:
    with (
        patch("vergil_tooling.lib.github.repo_exists", return_value=True),
        patch("vergil_tooling.lib.epics.ensure_standing_epic") as mock_ens,
    ):
        epics.ensure_hoshin_epic("org/docs")
        assert epics.hoshin_home("org/docs") == ("org/.github", "org")
    mock_ens.assert_called_once_with(epics.HOSHIN, "org/.github", "org")


def test_hoshin_home_without_dotgithub_raises() -> None:
    with (
        patch("vergil_tooling.lib.github.repo_exists", return_value=False),
        patch("vergil_tooling.lib.epics.ensure_standing_epic") as mock_ens,
        pytest.raises(epics.EpicHomeError, match=r"has no \.github repository"),
    ):
        epics.ensure_hoshin_epic("someone/docs")
    mock_ens.assert_not_called()


def test_hoshin_home_repo_without_owner_raises() -> None:
    with pytest.raises(ValueError, match="cannot resolve repo for hoshin epic"):
        epics.hoshin_home("docs")


def test_drain_standing_child_hoshin() -> None:
    # A closed task under the hoshin epic moves to its close-quarter hoshin archive.
    parent = IssueRef("vergil-project", ".github", 77)
    task = IssueRef("vergil-project", "docs", 5)
    arch = IssueRef("vergil-project", ".github", 600)
    with (
        patch("vergil_tooling.lib.epics.parent_of", return_value=parent),
        patch("vergil_tooling.lib.epics._container_parent", return_value=None),
        patch("vergil_tooling.lib.epics._labels", return_value={"epic", "hoshin"}),
        patch(
            "vergil_tooling.lib.epics._issue_title", return_value="Epic (hoshin): vergil-project"
        ),
        patch("vergil_tooling.lib.epics._issue_closed_at", return_value="2026-11-19T00:00:00Z"),
        patch(
            "vergil_tooling.lib.epics.ensure_writable_standing_archive", return_value=arch
        ) as mock_ens,
        patch("vergil_tooling.lib.epics._reparent_child") as mock_reparent,
        patch("vergil_tooling.lib.github.run") as mock_run,
    ):
        epics.rollup(task)
    mock_ens.assert_called_once_with(
        epics.HOSHIN, "vergil-project/.github", "vergil-project", "2026-Q4"
    )
    mock_reparent.assert_called_once_with(arch, task)
    mock_run.assert_not_called()  # the hoshin epic is never closed


def test_archive_title_hoshin() -> None:
    title = epics.archive_title(epics.HOSHIN, "vergil-project", "2026-Q4")
    assert title == "Archive (hoshin): vergil-project — 2026-Q4"
    assert epics.archive_re(epics.HOSHIN).match(title)
    assert epics.is_stamped_archive_title(title)


def test_drain_standing_org_covers_hoshin() -> None:
    # The sweep's plan includes the hoshin epic's closed children, read in
    # <org>/.github.
    seen: list[tuple[str, str, str]] = []
    hoshin_plan = epics.DrainPlan(
        IssueRef("org", ".github", 77),
        moves=[(IssueRef("org", "docs", 5), "2026-Q4")],
        close=[],
    )

    def fake_plan(
        kind: epics.StandingKind, home: str, name: str, *, now: datetime
    ) -> epics.DrainPlan | None:
        seen.append((kind.key, home, name))
        return hoshin_plan if kind is epics.HOSHIN else None

    with (
        patch("vergil_tooling.lib.epics.plan_standing_drain", side_effect=fake_plan),
        patch("vergil_tooling.lib.epics.apply_standing_drain") as mock_apply,
    ):
        plans = epics.drain_standing_org("org", apply=True, now=Q4_NOW)
    assert ("hoshin", "org/.github", "org") in seen
    assert [entry for entry in seen if entry[0] == "hoshin"] == [("hoshin", "org/.github", "org")]
    assert plans == [hoshin_plan]
    mock_apply.assert_called_once_with(epics.HOSHIN, "org/.github", "org", hoshin_plan)


def test_hoshin_epic_docs_skipped() -> None:
    assert epic_docs.is_skipped("Epic (hoshin): vergil-project", {"epic", "hoshin"})


# -- OPERATIONS standing kind (epic vergil-project/.github#1494) ---------------


def test_operations_kind_is_standing_not_queue() -> None:
    kind = epics.OPERATIONS
    assert kind in epics.STANDING_KINDS
    assert epics.STANDING_KINDS.index(kind) == epics.STANDING_KINDS.index(epics.HOSHIN) + 1
    assert kind not in epics.QUEUE_KINDS
    assert "operations" not in epics.QUEUE_KIND_BY_KEY
    assert (kind.key, kind.sentinel) == ("operations", "operations")
    assert kind.title_prefix == "Epic (operations): "
    assert kind.labels == ("epic", "operations")
    assert kind.archive_prefix == "Archive (operations): "
    assert kind.archive_labels == ("archive", "operations")
    assert "operations" in epics.EPIC_SENTINELS
    assert epics.standing_kind_of({"epic", "operations"}) is kind
    assert epics.standing_kind_of({"archive", "operations"}) is None
    with (
        patch("vergil_tooling.lib.epics._container_parent", return_value=None),
        patch("vergil_tooling.lib.epics._labels", return_value={"epic", "operations"}),
    ):
        assert epics.queue_kind(EPIC) is None
        assert epics.container_kind(EPIC) == "operations"


def test_operations_home_is_org_github() -> None:
    with patch("vergil_tooling.lib.github.repo_exists", return_value=True) as mock_exists:
        assert epics.operations_home("acme/widget") == ("acme/.github", "acme")
    mock_exists.assert_called_once_with("acme", ".github")


def test_operations_home_without_dotgithub_raises() -> None:
    with (
        patch("vergil_tooling.lib.github.repo_exists", return_value=False),
        patch("vergil_tooling.lib.epics.ensure_standing_epic") as mock_ens,
        pytest.raises(epics.EpicHomeError, match=r"has no \.github repository"),
    ):
        epics.ensure_operations_epic("someone/widget")
    mock_ens.assert_not_called()


def test_operations_home_repo_without_owner_raises() -> None:
    with pytest.raises(ValueError, match="cannot resolve repo for operations epic"):
        epics.operations_home("widget")


def test_resolve_operations_sentinel_calls_ensure() -> None:
    epic = IssueRef("acme", ".github", 31)
    with (
        patch("vergil_tooling.lib.epics.ensure_operations_epic", return_value=epic) as mock_ensure,
        patch("vergil_tooling.lib.epics.qualify_epic_ref") as mock_qualify,
    ):
        assert epics.resolve_epic_ref("operations", repo="acme/widget") == epic
    mock_ensure.assert_called_once_with("acme/widget")
    mock_qualify.assert_not_called()


def test_ensure_operations_epic_creates_in_org_github() -> None:
    created = "https://github.com/acme/.github/issues/31"
    with (
        patch("vergil_tooling.lib.github.repo_exists", return_value=True),
        patch(
            "vergil_tooling.lib.github.read_json",
            side_effect=[[], [{"number": 31, "title": "Epic (operations): acme"}]],
        ),
        patch("vergil_tooling.lib.epics.ensure_labels") as mock_labels,
        patch("vergil_tooling.lib.github.create_issue", return_value=created) as mock_create,
    ):
        got = epics.ensure_operations_epic("acme/widget")
    assert got == IssueRef("acme", ".github", 31)
    mock_labels.assert_called_once_with("acme/.github", ["epic", "operations", "epic-management"])
    kwargs = mock_create.call_args.kwargs
    assert kwargs["repo"] == "acme/.github"
    assert kwargs["title"] == "Epic (operations): acme"
    assert kwargs["labels"] == ["epic", "operations", "epic-management"]
    assert kwargs["body"].startswith("Perpetual operations epic for acme:")


def test_ensure_operations_epic_reuses_existing() -> None:
    existing = IssueRef("acme", ".github", 12)
    with (
        patch("vergil_tooling.lib.github.repo_exists", return_value=True),
        patch("vergil_tooling.lib.epics._find_epic_by_title", return_value=existing) as mock_find,
        patch("vergil_tooling.lib.github.create_issue") as mock_create,
    ):
        assert epics.ensure_operations_epic("acme/widget") == existing
    mock_find.assert_called_once_with(
        "acme/.github", "Epic (operations): acme", labels=("epic", "operations"), states="all"
    )
    mock_create.assert_not_called()


def test_operations_epic_gets_epic_management() -> None:
    title = "Epic (operations): acme"
    labels = epics.category_labels(epics.OPERATIONS.labels, title)
    assert labels == ["epic", "operations", "epic-management"]


def test_drain_standing_org_includes_operations() -> None:
    assert epics.OPERATIONS in epics.DRAINED_STANDING_KINDS
    seen: list[epics.StandingKind] = []

    def fake_plan(
        kind: epics.StandingKind, home: str, name: str, *, now: datetime
    ) -> epics.DrainPlan | None:
        seen.append(kind)
        return None

    with patch("vergil_tooling.lib.epics.plan_standing_drain", side_effect=fake_plan):
        epics.drain_standing_org("acme", apply=False, now=Q4_NOW)
    assert epics.OPERATIONS in seen


def test_archive_title_operations() -> None:
    title = epics.archive_title(epics.OPERATIONS, "acme", "2026-Q4")
    assert title == "Archive (operations): acme — 2026-Q4"
    assert epics.archive_re(epics.OPERATIONS).match(title)
    assert epics.is_stamped_archive_title(title)


def test_operations_epic_docs_skipped() -> None:
    assert epic_docs.is_skipped("Epic (operations): acme", {"epic", "operations"})


def test_rollup_skips_proxy() -> None:
    # A proxy epic lives as long as its primary (vergil-project/.github#1417):
    # with every task closed it stays open, and nothing drains or archives.
    with (
        patch("vergil_tooling.lib.epics.parent_of", return_value=EPIC),
        patch("vergil_tooling.lib.epics.is_epic", return_value=True),
        patch("vergil_tooling.lib.epics._container_parent", return_value=None),
        patch("vergil_tooling.lib.epics._labels", return_value={"epic", "proxy"}),
        patch("vergil_tooling.lib.epics.all_children_closed", return_value=True),
        patch("vergil_tooling.lib.epics.drain_standing_child") as mock_drain,
        patch("vergil_tooling.lib.github.run") as mock_run,
    ):
        epics.rollup(TASK)
    mock_run.assert_not_called()
    mock_drain.assert_not_called()


@pytest.mark.parametrize(
    ("labels", "expected"),
    [
        ({"epic", "proxy"}, True),
        ({"epic", "proxy", "ad-hoc"}, True),
        ({"epic"}, False),
        ({"proxy"}, False),
        (set(), False),
    ],
)
def test_is_proxy(labels: set[str], expected: bool) -> None:
    assert epics.is_proxy(labels) is expected
    assert epics.PROXY_LABEL == "proxy"


# -- epic_category: the category label of an epic (vergil-project/.github#1450) --


def test_epic_category_plain_epic_is_development() -> None:
    assert epics.epic_category({"epic"}, "Epic: X") == "development"


@pytest.mark.parametrize("kind", ["intake", "planning", "deferred", "hoshin", "operations"])
def test_epic_category_each_management_kind(kind: str) -> None:
    assert epics.epic_category({"epic", kind}, f"Epic ({kind}): org") == "management"


def test_epic_category_adhoc_and_proxy() -> None:
    assert epics.epic_category({"epic", "ad-hoc"}, "Epic (ad hoc): t") == "ad-hoc"
    assert epics.epic_category({"epic", "proxy"}, "Epic (proxy): x") == "proxy"


def test_epic_category_not_an_epic_is_none() -> None:
    assert epics.epic_category({"intake"}, "anything") is None
    assert epics.epic_category({"archive", "intake"}, "anything") is None


def test_epic_category_stamped_archive_title_is_none() -> None:
    # A legacy archive that kept `epic` but lost `archive`: its stamped title is
    # the only marker, and it is still an archive, never an epic.
    title = "Archive (intake): org — 2026-Q4 (2)"
    assert epics.is_stamped_archive_title(title)
    assert epics.epic_category({"epic", "intake"}, title) is None


@pytest.mark.parametrize(
    ("labels", "markers"),
    [
        ({"epic", "ad-hoc", "proxy"}, ("ad-hoc", "proxy")),
        ({"epic", "intake", "proxy"}, ("intake", "proxy")),
    ],
)
def test_epic_category_ambiguous_raises(labels: set[str], markers: tuple[str, str]) -> None:
    with pytest.raises(epics.AmbiguousEpicCategoryError) as excinfo:
        epics.epic_category(labels, "Epic: X")
    for marker in markers:
        assert marker in str(excinfo.value)


def test_epic_category_two_management_kinds_is_management() -> None:
    assert epics.epic_category({"epic", "intake", "planning"}, "Epic: X") == "management"


def test_epic_category_ignores_new_category_labels() -> None:
    # Display only (spec §2.3): the derived labels are never read.
    assert epics.epic_category({"epic", "epic-management"}, "Epic: X") == "development"
    assert epics.epic_category({"epic", "intake", "epic-development"}, "Epic: X") == "management"


def test_category_labels_are_in_registry() -> None:
    specs = {label["name"]: label for label in load_labels()["labels"]}
    assert dict(epics.CATEGORY_LABELS) == {
        "management": "epic-management",
        "ad-hoc": "ad-hoc",
        "proxy": "proxy",
        "development": "epic-development",
    }
    for label in epics.CATEGORY_LABELS.values():
        assert label in specs
    assert set(epics.DERIVED_CATEGORY_LABELS) == {"epic-development", "epic-management"}
    assert specs["epic-development"]["description"] == (
        "Development epic: planned with epic-create, closes when its tasks close"
    )
    assert specs["epic-management"]["description"] == (
        "Management epic: the intake, planning, deferred, hoshin or operations epic;"
        " never auto-closes"
    )
    colours = {specs[name]["color"] for name in ("epic-development", "epic-management")}
    assert len(colours | {specs["ad-hoc"]["color"], specs["proxy"]["color"]}) == 4


_MANAGEMENT_KINDS = {
    epics.INTAKE,
    epics.PLANNING,
    epics.DEFERRED,
    epics.HOSHIN,
    epics.OPERATIONS,
}


@pytest.mark.parametrize("kind", epics.STANDING_KINDS, ids=lambda kind: kind.key)
def test_ensure_standing_epic_category_label_at_creation(kind: epics.StandingKind) -> None:
    title = f"{kind.title_prefix}org"
    calls: list[str] = []

    def fake_ensure(*_args: object) -> None:
        calls.append("ensure")

    def fake_create(**_kwargs: object) -> str:
        calls.append("create")
        return _DEFERRED_URL

    with (
        patch(
            "vergil_tooling.lib.github.read_json",
            side_effect=[[], [{"number": 10, "title": title}]],
        ),
        patch("vergil_tooling.lib.epics.ensure_labels", side_effect=fake_ensure) as mock_ensure,
        patch("vergil_tooling.lib.github.create_issue", side_effect=fake_create) as mock_create,
    ):
        epics.ensure_standing_epic(kind, "org/.github", "org")
    management = kind in _MANAGEMENT_KINDS
    expected = [*kind.labels, "epic-management"] if management else list(kind.labels)
    assert mock_create.call_args.kwargs["labels"] == expected
    mock_ensure.assert_called_once_with("org/.github", expected)
    assert calls == ["ensure", "create"]


def test_ensure_standing_epic_category_label_kinds_are_the_management_kinds() -> None:
    # Pins the parametrization above: every standing kind is covered, and the
    # kinds given epic-management are exactly the four management kinds.
    given = set()
    for kind in epics.STANDING_KINDS:
        title = f"{kind.title_prefix}org"
        with (
            patch(
                "vergil_tooling.lib.github.read_json",
                side_effect=[[], [{"number": 10, "title": title}]],
            ),
            patch("vergil_tooling.lib.epics.ensure_labels"),
            patch(
                "vergil_tooling.lib.github.create_issue", return_value=_DEFERRED_URL
            ) as mock_create,
        ):
            epics.ensure_standing_epic(kind, "org/.github", "org")
        if "epic-management" in mock_create.call_args.kwargs["labels"]:
            given.add(kind)
    assert given == _MANAGEMENT_KINDS
    assert set(epics.STANDING_KINDS) == {*_MANAGEMENT_KINDS, epics.ADHOC}


def test_ensure_standing_epic_reuses_epic_without_category_label() -> None:
    # Every existing standing epic lacks epic-management until the one-off runs:
    # the lookup filters on the kind's labels only, so it is found and reused.
    seen: list[tuple[str, ...]] = []

    def fake_list(*args: str) -> list[dict[str, int | str]]:
        seen.append(args)
        return [_DEFERRED_ROW]

    with (
        patch("vergil_tooling.lib.github.read_json", side_effect=fake_list),
        patch("vergil_tooling.lib.epics.ensure_labels") as mock_ensure,
        patch("vergil_tooling.lib.github.create_issue") as mock_create,
    ):
        got = epics.ensure_standing_epic(epics.DEFERRED, "org/.github", "org")
    assert got == IssueRef("org", ".github", 10)
    mock_create.assert_not_called()
    mock_ensure.assert_not_called()
    assert seen
    for args in seen:
        passed = [args[i + 1] for i, arg in enumerate(args) if arg == "--label"]
        assert passed
        assert set(passed) <= set(epics.DEFERRED.labels)


# -- chain-aware readers (epic vergil-project/.github#1609, Task 6) -------------

HEAD = IssueRef("org", ".github", 10)
C2 = IssueRef("org", ".github", 20)
C3 = IssueRef("org", ".github", 30)
INTAKE_HEAD = IssueRef("org", ".github", 50)
INTAKE_C2 = IssueRef("org", ".github", 60)
ARCHIVE = IssueRef("org", ".github", 70)

_chain_item = iter(range(5000, 100000))


def _add_continuation(
    graph: FakeSubIssueGraph,
    ref: IssueRef,
    under: IssueRef | None,
    *,
    head: IssueRef = HEAD,
    k: int = 2,
    author: object = trust_stubs.HUMAN,
) -> IssueRef:
    """Add continuation *ref* of *head*, linked under *under* (an orphan when None)."""
    return graph.add_continuation(ref, head, under, k=k, author=author)


def _add_items(
    graph: FakeSubIssueGraph, under: IssueRef, count: int, *, state: str = "OPEN"
) -> list[IssueRef]:
    refs = []
    for _ in range(count):
        ref = graph.add_issue(
            IssueRef("org", "repo-a", next(_chain_item)), title="a task", state=state
        )
        graph.link(under, ref)
        refs.append(ref)
    return refs


@pytest.fixture
def graph(monkeypatch: pytest.MonkeyPatch) -> FakeSubIssueGraph:
    """A development head and an intake queue head, each with no items yet."""
    fake = FakeSubIssueGraph().install(monkeypatch)
    fake.add_issue(HEAD, title="Epic: big", labels=["epic", "epic-development"])
    fake.add_issue(
        INTAKE_HEAD, title="Epic (intake): org", labels=["epic", "intake", "epic-management"]
    )
    return fake


def _chained(graph: FakeSubIssueGraph) -> tuple[list[IssueRef], list[IssueRef]]:
    """HEAD with 99 items and C2 in its last slot, C2 with 3 items: (head's, C2's)."""
    head_items = _add_items(graph, HEAD, epic_chain.ITEM_CAP)
    _add_continuation(graph, C2, HEAD)
    c2_items = _add_items(graph, C2, 3)
    graph.clear_log()
    return head_items, c2_items


def test_resolve_epic_ref_maps_continuation_to_head(
    graph: FakeSubIssueGraph, capsys: pytest.CaptureFixture[str]
) -> None:
    _add_continuation(graph, INTAKE_C2, INTAKE_HEAD, head=INTAKE_HEAD)
    resolved = epics.resolve_epic_ref(INTAKE_C2.slug, repo="org/tool")
    assert resolved == INTAKE_HEAD
    err = capsys.readouterr().err
    assert (
        "org/.github#60 is a continuation of org/.github#50; using org/.github#50"
        in err.splitlines()
    )
    # Every kind check then runs against the head, so it sees the head's labels.
    assert epics.queue_kind(resolved) == epics.INTAKE.key
    assert epics.unbuildable_kind(resolved) == epics.INTAKE.key


def test_resolve_epic_ref_head_prints_nothing(
    graph: FakeSubIssueGraph, capsys: pytest.CaptureFixture[str]
) -> None:
    assert epics.resolve_epic_ref(HEAD.slug, repo="org/tool") == HEAD
    assert capsys.readouterr().err == ""


def test_resolve_epic_ref_without_sentinels_refuses_one(graph: FakeSubIssueGraph) -> None:
    # No sentinel resolves, so nothing is created: it is parsed as a ref and refused.
    with pytest.raises(ValueError, match="not an issue ref"):
        epics.resolve_epic_ref("adhoc", repo="org/tool", sentinels=False)
    assert graph.events == []


def test_kind_checks_of_a_continuation_are_its_heads(graph: FakeSubIssueGraph) -> None:
    _add_continuation(graph, INTAKE_C2, INTAKE_HEAD, head=INTAKE_HEAD)
    assert epics.queue_kind(INTAKE_C2) == epics.INTAKE.key
    assert epics.queue_or_archive_kind(INTAKE_C2) == epics.INTAKE.key
    assert epics.container_kind(INTAKE_C2) == epics.INTAKE.key
    assert epics.unbuildable_kind(INTAKE_C2) == epics.INTAKE.key
    _add_continuation(graph, C2, HEAD)
    assert epics.queue_kind(C2) is None
    assert epics.container_kind(C2) is None


def test_parent_of_item_in_continuation_is_head(graph: FakeSubIssueGraph) -> None:
    head_items, c2_items = _chained(graph)
    assert epics.parent_of(c2_items[0]) == HEAD
    assert epics.native_parent_of(c2_items[0]) == HEAD
    assert epics.parent_of(head_items[0]) == HEAD
    # C2 itself sits under the head, which is its parent too.
    assert epics.native_parent_of(C2) == HEAD


def test_parent_of_item_in_third_container_is_head(graph: FakeSubIssueGraph) -> None:
    _add_items(graph, HEAD, epic_chain.ITEM_CAP)
    _add_continuation(graph, C2, HEAD)
    _add_items(graph, C2, epic_chain.ITEM_CAP)
    _add_continuation(graph, C3, C2, k=3)
    (item,) = _add_items(graph, C3, 1)
    assert epics.parent_of(item) == HEAD


def test_parent_of_item_in_orphan_resolves_without_writing(
    graph: FakeSubIssueGraph, capsys: pytest.CaptureFixture[str]
) -> None:
    _add_continuation(graph, C2, None)
    (item,) = _add_items(graph, C2, 1)
    graph.clear_log()
    assert epics.parent_of(item) == HEAD
    assert "chain drift: org/.github#20 is an orphaned continuation of org/.github#10" in (
        capsys.readouterr().err
    )
    assert graph.events == []


def test_parent_of_continuation_with_broken_rule_is_drift(graph: FakeSubIssueGraph) -> None:
    # A continuation whose native parent is not the head its body names is never
    # followed past.
    _add_continuation(graph, C2, INTAKE_HEAD)
    (item,) = _add_items(graph, C2, 1)
    with pytest.raises(epic_chain.ChainDriftError) as excinfo:
        epics.parent_of(item)
    assert excinfo.value.rule == "not-native-child"


def test_parent_of_reflink_naming_continuation_is_head(graph: FakeSubIssueGraph) -> None:
    _add_continuation(graph, C2, HEAD)
    task = graph.add_issue(
        IssueRef("org", "repo-a", 4242), title="reflinked", body="Parent: org/.github#20\n"
    )
    assert epics.parent_of(task) == HEAD


def test_native_parent_of_refuses_a_missing_label_list() -> None:
    data = {"node": {"parent": {"number": 40, "repository": _repo_node("org", ".github")}}}
    with (
        patch("vergil_tooling.lib.epics._node_id", return_value="NODE"),
        patch("vergil_tooling.lib.github.graphql", return_value=data),
        pytest.raises(RuntimeError, match="returned no label list"),
    ):
        epics.native_parent_of(TASK)


def test_native_parent_of_refuses_a_truncated_label_list() -> None:
    data: Any = _parent_answer(40)
    data["node"]["parent"]["labels"]["totalCount"] = 101
    with (
        patch("vergil_tooling.lib.epics._node_id", return_value="NODE"),
        patch("vergil_tooling.lib.github.graphql", return_value=data),
        pytest.raises(RuntimeError, match="was truncated"),
    ):
        epics.native_parent_of(TASK)


def test_child_states_spans_chain(graph: FakeSubIssueGraph) -> None:
    head_items, c2_items = _chained(graph)
    states = epics.child_states(HEAD)
    assert [c.ref for c in states] == head_items + c2_items
    assert graph.events == []


def test_child_states_with_blockers_spans_chain(graph: FakeSubIssueGraph) -> None:
    head_items, c2_items = _chained(graph)
    states = epics.child_states_with_blockers(HEAD)
    assert [c.ref for c in states] == head_items + c2_items
    assert all(c.native_blockers == () for c in states)


def test_child_states_with_blockers_wanted_spans_chain(graph: FakeSubIssueGraph) -> None:
    head_items, c2_items = _chained(graph)
    graph.close(head_items[0])
    graph.close(c2_items[0])
    states = epics.child_states_with_blockers(HEAD, wanted=lambda c: c.state == "CLOSED")
    assert [c.ref for c in states] == [head_items[0], c2_items[0]]


def test_native_children_spans_chain(graph: FakeSubIssueGraph) -> None:
    head_items, c2_items = _chained(graph)
    assert epics.native_children(HEAD) == head_items + c2_items


def test_all_children_closed_spans_chain(graph: FakeSubIssueGraph) -> None:
    head_items, c2_items = _chained(graph)
    for ref in head_items:
        graph.close(ref)
    assert not epics.all_children_closed(HEAD)  # C2's items are still open
    for ref in c2_items:
        graph.close(ref)
    assert epics.all_children_closed(HEAD)


def test_child_states_chain_drift_raises(graph: FakeSubIssueGraph) -> None:
    _add_continuation(graph, C2, HEAD, author=trust_stubs.OUTSIDER)
    with pytest.raises(epic_chain.ChainDriftError) as excinfo:
        epics.child_states(HEAD)
    assert excinfo.value.rule == "untrusted-body"


def test_rollup_waits_for_open_item_in_continuation(graph: FakeSubIssueGraph) -> None:
    head_items, c2_items = _chained(graph)
    for ref in head_items:
        graph.close(ref)
    for ref in c2_items[1:]:
        graph.close(ref)
    epics.rollup(head_items[0])
    assert graph.events == []  # C2 still holds an open item
    graph.close(c2_items[0])
    epics.rollup(c2_items[0])
    assert graph.events == [("close", HEAD, "completed"), ("close", C2, "completed")]


def test_rollup_prints_a_line_per_closed_epic_head_first(
    graph: FakeSubIssueGraph, capsys: pytest.CaptureFixture[str]
) -> None:
    head_items, c2_items = _chained(graph)
    for ref in head_items:
        graph.close(ref)
    for ref in c2_items[1:]:
        graph.close(ref)
    graph.close(c2_items[0])
    capsys.readouterr()
    epics.rollup(c2_items[0])
    out = capsys.readouterr().out
    assert out == (
        f"Rolling up epic {HEAD.slug} — all child tasks closed.\n"
        f"closed epic {HEAD.slug}\n"
        f"closed continuation {C2.slug} of epic {HEAD.slug}\n"
    )


def test_rollup_continuation_close_is_noop(graph: FakeSubIssueGraph) -> None:
    head_items, c2_items = _chained(graph)
    for ref in head_items + c2_items:
        graph.close(ref)
    graph.close(C2)
    epics.rollup(C2)
    assert graph.events == []
    assert graph.issues[HEAD].state == "OPEN"


def test_rollup_adopts_orphan_before_judging(
    graph: FakeSubIssueGraph,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (task,) = _add_items(graph, HEAD, 1, state="CLOSED")
    _add_continuation(graph, C2, None)
    _add_items(graph, C2, 1)  # open, in the orphan
    graph.clear_log()
    epics.rollup(task)
    assert graph.parent_of(C2) == HEAD
    assert graph.issues[HEAD].state == "OPEN"
    assert not any(event[0] == "close" for event in graph.events)
    assert "adopted orphaned continuation org/.github#20 into epic org/.github#10" in (
        capsys.readouterr().out
    )


def test_rollup_judges_adopted_orphan_items(
    graph: FakeSubIssueGraph, monkeypatch: pytest.MonkeyPatch
) -> None:
    # An orphan whose items are all closed is adopted, and the whole chain closes.
    (task,) = _add_items(graph, HEAD, 1, state="CLOSED")
    _add_continuation(graph, C2, None)
    _add_items(graph, C2, 1, state="CLOSED")
    epics.rollup(task)
    assert graph.parent_of(C2) == HEAD
    assert graph.issues[HEAD].state == "CLOSED"
    assert graph.issues[C2].state == "CLOSED"


def test_rollup_refuses_with_unadoptable_orphan(graph: FakeSubIssueGraph) -> None:
    (task,) = _add_items(graph, HEAD, 1, state="CLOSED")
    _add_continuation(graph, C2, None, author=trust_stubs.OUTSIDER)
    graph.clear_log()
    with pytest.raises(epic_chain.ChainDriftError) as excinfo:
        epics.rollup(task)
    assert excinfo.value.container == C2
    assert excinfo.value.rule == "untrusted-body"
    assert graph.events == []
    assert graph.issues[HEAD].state == "OPEN"


def test_rollup_closed_head_orphan_is_reported_not_adopted(
    graph: FakeSubIssueGraph,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (task,) = _add_items(graph, HEAD, 1, state="CLOSED")
    _add_continuation(graph, C2, None)
    graph.close(HEAD)
    graph.clear_log()
    epics.rollup(task)
    assert graph.parent_of(C2) is None
    assert graph.events == []
    assert (
        "chain drift: org/.github#20 is an orphaned continuation of the closed epic "
        "org/.github#10; it is not adopted" in capsys.readouterr().err
    )


def _intake_chain(graph: FakeSubIssueGraph) -> tuple[IssueRef, IssueRef]:
    """INTAKE_HEAD with one closed item, and INTAKE_C2 under it with one closed item."""
    (in_head,) = _add_items(graph, INTAKE_HEAD, 1, state="CLOSED")
    _add_continuation(graph, INTAKE_C2, INTAKE_HEAD, head=INTAKE_HEAD)
    (in_c2,) = _add_items(graph, INTAKE_C2, 1, state="CLOSED")
    # The fake closes every issue at 2026-11-02, so the quarter is 2026-Q4.
    graph.add_issue(
        ARCHIVE,
        title=epics.archive_title(epics.INTAKE, "org", "2026-Q4"),
        labels=list(epics.INTAKE.archive_labels),
    )
    graph.clear_log()
    return in_head, in_c2


def test_drain_from_continuation_uses_head_kind(graph: FakeSubIssueGraph) -> None:
    _, in_c2 = _intake_chain(graph)
    epics.rollup(in_c2)
    assert graph.mutations == [("reparent", ARCHIVE, in_c2)]
    assert graph.issues[INTAKE_HEAD].state == "OPEN"


def test_batch_drain_spans_chain(graph: FakeSubIssueGraph) -> None:
    in_head, in_c2 = _intake_chain(graph)
    plan = epics.plan_standing_drain(
        epics.INTAKE, "org/.github", "org", now=datetime(2026, 11, 20, tzinfo=UTC)
    )
    assert plan is not None
    assert plan.live == INTAKE_HEAD
    assert plan.moves == [(in_head, "2026-Q4"), (in_c2, "2026-Q4")]
    epics.apply_standing_drain(epics.INTAKE, "org/.github", "org", plan)
    assert graph.mutations == [("reparent", ARCHIVE, in_head), ("reparent", ARCHIVE, in_c2)]
    assert graph.parent_of(INTAKE_C2) == INTAKE_HEAD  # the continuation stays linked


def test_standing_lookup_never_finds_continuation(graph: FakeSubIssueGraph) -> None:
    _add_continuation(graph, INTAKE_C2, INTAKE_HEAD, head=INTAKE_HEAD)
    graph.clear_log()
    assert epics.ensure_standing_epic(epics.INTAKE, "org/.github", "org") == INTAKE_HEAD
    assert epics.find_standing_epic(epics.INTAKE, "org/.github", "org") == INTAKE_HEAD
    assert epics.standing_kind_of(set(graph.issues[INTAKE_C2].labels)) is None
    assert graph.events == []


def test_standing_lookup_skips_a_mislabelled_continuation(graph: FakeSubIssueGraph) -> None:
    # Even a continuation carrying the kind's label and the head's exact title is
    # never the canonical epic: the lookup is not made ambiguous by it.
    _add_continuation(graph, INTAKE_C2, INTAKE_HEAD, head=INTAKE_HEAD)
    graph.issues[INTAKE_C2].labels.append("intake")
    graph.issues[INTAKE_C2].title = "Epic (intake): org"
    assert epics.find_standing_epic(epics.INTAKE, "org/.github", "org") == INTAKE_HEAD
    assert epics.standing_kind_of({"epic", "intake", epics.CONTINUATION_LABEL}) is None


def test_unbuildable_parent_kind_in_continuation(graph: FakeSubIssueGraph) -> None:
    _add_continuation(graph, INTAKE_C2, INTAKE_HEAD, head=INTAKE_HEAD)
    (item,) = _add_items(graph, INTAKE_C2, 1)
    assert epics.unbuildable_parent_kind(item.slug, default_repo="org/repo-a") == "intake"


def test_epic_category_of_continuation_is_head_category(graph: FakeSubIssueGraph) -> None:
    _add_continuation(graph, INTAKE_C2, INTAKE_HEAD, head=INTAKE_HEAD)
    issue = graph.issues[INTAKE_C2]
    assert epics.epic_category(issue.labels, issue.title, ref=INTAKE_C2) == "management"
    _add_continuation(graph, C2, HEAD)
    issue = graph.issues[C2]
    assert epics.epic_category(issue.labels, issue.title, ref=C2) == "development"


def test_epic_category_of_continuation_needs_its_ref() -> None:
    with pytest.raises(ValueError, match="pass the continuation's ref"):
        epics.epic_category({"epic", epics.CONTINUATION_LABEL}, "Epic: big (continuation 2)")


def test_rollup_adopts_every_orphan_in_turn(
    graph: FakeSubIssueGraph, monkeypatch: pytest.MonkeyPatch
) -> None:
    (task,) = _add_items(graph, HEAD, 1, state="CLOSED")
    _add_continuation(graph, C2, None)
    _add_continuation(graph, C3, None, k=3)
    epics.rollup(task)
    assert epic_chain.chain_of(HEAD) == [HEAD, C2, C3]
    assert graph.issues[HEAD].state == "CLOSED"  # every item, adopted ones included, closed


def test_rollup_refuses_when_orphans_stay_outside_the_chain(
    graph: FakeSubIssueGraph, monkeypatch: pytest.MonkeyPatch
) -> None:
    # An adoption that leaves the orphan outside the chain is never judged past.
    monkeypatch.setattr(epic_chain, "find_or_create_continuation", lambda head, tail: C2)
    (task,) = _add_items(graph, HEAD, 1, state="CLOSED")
    _add_continuation(graph, C2, None)
    graph.clear_log()
    with pytest.raises(epics.OrphanedContinuationError, match="after 1 adoption$"):
        epics.rollup(task)
    assert graph.events == []


def test_epic_category_refuses_a_head_that_is_a_continuation(graph: FakeSubIssueGraph) -> None:
    # An orphan resolves through its Continues: line; a line naming another
    # continuation is never taken for a head's category.
    _add_continuation(graph, C3, HEAD, k=3)
    graph.add_continuation(C2, C3, None)
    issue = graph.issues[C2]
    with pytest.raises(RuntimeError, match=r"the head org/\.github#30 of org/\.github#20"):
        epics.epic_category(issue.labels, issue.title, ref=C2)


@pytest.mark.parametrize("lost", ["epic", epics.CONTINUATION_LABEL])
def test_continuation_missing_a_label_is_drift_for_every_reader(
    graph: FakeSubIssueGraph, lost: str
) -> None:
    # A linked continuation that lost either label is drift, never a head: the
    # parent lookups, the ref resolution and the kind checks all raise it, as
    # the chain walk does.
    _add_continuation(graph, INTAKE_C2, INTAKE_HEAD, head=INTAKE_HEAD)
    (item,) = _add_items(graph, INTAKE_C2, 1)
    graph.issues[INTAKE_C2].labels.remove(lost)
    readers = [
        lambda: epics.parent_of(item),
        lambda: epics.native_parent_of(item),
        lambda: epics.unbuildable_parent_kind(item.slug, default_repo="org/repo-a"),
        lambda: epics.queue_kind(INTAKE_C2),
        lambda: epics.queue_or_archive_kind(INTAKE_C2),
        lambda: epics.child_states(INTAKE_HEAD),
    ]
    if lost == epics.CONTINUATION_LABEL:
        readers.append(lambda: epics.resolve_epic_ref(INTAKE_C2.slug, repo="org/tool"))
    for read in readers:
        with pytest.raises(epic_chain.ChainDriftError) as excinfo:
            read()
        assert excinfo.value.rule == "label"


def test_nested_epic_that_is_no_continuation_is_its_own_head(graph: FakeSubIssueGraph) -> None:
    # A sub-epic linked under an epic is asked about, and is itself.
    sub = graph.add_issue(IssueRef("org", ".github", 80), title="Epic: sub", labels=["epic"])
    graph.link(HEAD, sub)
    (item,) = _add_items(graph, sub, 1)
    assert epics.parent_of(item) == sub
    assert epics.resolve_epic_ref(sub.slug, repo="org/tool") == sub


def test_native_parent_of_refuses_a_read_without_the_grandparent() -> None:
    data: Any = _parent_answer(40)
    del data["node"]["parent"]["parent"]
    with (
        patch("vergil_tooling.lib.epics._node_id", return_value="NODE"),
        patch("vergil_tooling.lib.github.graphql", return_value=data),
        pytest.raises(RuntimeError, match="did not say whether"),
    ):
        epics.native_parent_of(TASK)


# -- list_open_issues (epic vergil-project/.github#1609, Task 9a) ----------------

_LIST_HEAD = IssueRef("org", ".github", 40)
_LIST_C2 = IssueRef("org", ".github", 50)


def _listing_graph(
    monkeypatch: pytest.MonkeyPatch, *, in_head: int, in_c2: int
) -> FakeSubIssueGraph:
    """A head with *in_head* items of ``org/tool`` and a continuation with *in_c2*."""
    graph = FakeSubIssueGraph().install(monkeypatch)
    graph.add_issue(_LIST_HEAD, title="Epic: big", labels=["epic"])
    graph.add_continuation(_LIST_C2, _LIST_HEAD, _LIST_HEAD)
    for n in range(1, in_head + in_c2 + 1):
        item = graph.add_issue(IssueRef("org", "tool", n), title=f"t{n}")
        graph.link(_LIST_HEAD if n <= in_head else _LIST_C2, item)
    return graph


def test_open_issue_in_continuation_maps_to_head(monkeypatch: pytest.MonkeyPatch) -> None:
    graph = _listing_graph(monkeypatch, in_head=1, in_c2=1)
    graph.add_issue(IssueRef("org", "tool", 9), title="unlinked")
    records = {r.ref.number: r for r in epics.list_open_issues("org/tool")}
    assert (records[2].epic, records[2].container) == (_LIST_HEAD, _LIST_C2)
    assert (records[1].epic, records[1].container) == (_LIST_HEAD, _LIST_HEAD)
    assert (records[9].epic, records[9].container) == (None, None)
    assert records[2].title == "t2"


def test_list_open_issues_is_one_batched_read(monkeypatch: pytest.MonkeyPatch) -> None:
    # 150 issues: two listing pages, one head_of for the one continuation
    # however many issues it holds, and no per-issue parent read.
    graph = _listing_graph(monkeypatch, in_head=90, in_c2=60)
    queries: list[str] = []
    answer = graph.graphql

    def counting(query: str, **variables: Any) -> dict[str, Any]:
        queries.append(query)
        return answer(query, **variables)

    monkeypatch.setattr(github, "graphql", counting)
    heads: list[IssueRef] = []
    real_head_of = epic_chain.head_of

    def spy(container: IssueRef) -> IssueRef:
        heads.append(container)
        return real_head_of(container)

    monkeypatch.setattr(epic_chain, "head_of", spy)
    records = epics.list_open_issues("org/tool")
    assert len(records) == 150
    assert queries.count(epics._OPEN_ISSUES_QUERY) == 2
    assert heads == [_LIST_C2]
    # The one parent read is head_of's own, of the continuation: none per issue.
    assert queries.count(epics._PARENT_QUERY) == 1
    assert epics._PARENT_WITH_LABELS_QUERY not in queries
    assert {r.epic for r in records} == {_LIST_HEAD}


def test_list_open_issues_drifted_container_keeps_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # A continuation that breaks a chain rule is never guessed past: its
    # issues keep it as their epic, so none reads as unparented, and the
    # drift is printed once.
    graph = FakeSubIssueGraph().install(monkeypatch)
    graph.add_issue(_LIST_HEAD, title="Epic: big", labels=["epic"])
    graph.add_continuation(_LIST_C2, _LIST_HEAD, _LIST_HEAD, author=trust_stubs.OUTSIDER)
    for n in (1, 2):
        graph.link(_LIST_C2, graph.add_issue(IssueRef("org", "tool", n), title=f"t{n}"))
    records = epics.list_open_issues("org/tool")
    assert [r.epic for r in records] == [_LIST_C2, _LIST_C2]
    err = capsys.readouterr().err
    assert err.count("chain drift: org/.github#50 breaks the untrusted-body rule") == 1
    assert "its issues are read as under org/.github#50" in err


def test_list_open_issues_refuses_an_unreadable_repo(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(github, "graphql", lambda _query, **_variables: {"repository": None})
    with pytest.raises(RuntimeError, match="org/tool is listed but its issues cannot be read"):
        epics.list_open_issues("org/tool")


def test_list_open_issues_refuses_a_parent_read_cut_short(monkeypatch: pytest.MonkeyPatch) -> None:
    # A listed parent that does not say whether it has a parent of its own
    # cannot be told from a continuation: it fails loud, never read as a head.
    node = {
        "number": 1,
        "title": "t1",
        "body": "",
        "labels": {"totalCount": 0, "nodes": []},
        "parent": {
            "number": 40,
            "repository": {"name": ".github", "owner": {"login": "org"}},
            "labels": {"totalCount": 1, "nodes": [{"name": "epic"}]},
        },
    }
    page = {"repository": {"issues": {"pageInfo": {"hasNextPage": False}, "nodes": [node]}}}
    monkeypatch.setattr(github, "graphql", lambda _query, **_variables: page)
    with pytest.raises(RuntimeError, match="did not say whether it has a parent"):
        epics.list_open_issues("org/tool")


def _labels_by_ref(labels: dict[IssueRef, set[str]]) -> Callable[[IssueRef], set[str]]:
    def fake(ref: IssueRef) -> set[str]:
        return labels[ref]

    return fake


def _labels_and_state_by_ref(
    labels: dict[IssueRef, set[str]], states: dict[IssueRef, str] | None = None
) -> Callable[[IssueRef], tuple[set[str], str]]:
    """The one labels-and-state read :func:`epics.epic_kind` makes, from a fixed map."""

    def fake(ref: IssueRef) -> tuple[set[str], str]:
        return labels[ref], (states or {}).get(ref, "OPEN")

    return fake


def _kind_reads(
    labels: dict[IssueRef, set[str]], states: dict[IssueRef, str] | None = None
) -> tuple[Any, Any]:
    """Patch the labels read and the labels-and-state read :func:`epics.epic_kind` makes."""
    return (
        patch("vergil_tooling.lib.epics._labels", side_effect=_labels_by_ref(labels)),
        patch(
            "vergil_tooling.lib.epics._labels_and_state",
            side_effect=_labels_and_state_by_ref(labels, states),
        ),
    )


def test_epic_kind_of_a_development_epic_is_itself() -> None:
    labels = {EPIC: {"epic"}}
    labels_read, kind_read = _kind_reads(labels)
    with (
        labels_read,
        kind_read,
        patch("vergil_tooling.lib.epics._container_parent", return_value=None),
    ):
        assert epics.epic_kind(EPIC) == epics.EpicKind(EPIC, epics.DEVELOPMENT_KIND, "OPEN")


def test_epic_kind_reads_a_proxy_and_a_standing_kind() -> None:
    labels = {EPIC: {"epic", "proxy"}, TASK: {"epic", "ad-hoc"}}
    labels_read, kind_read = _kind_reads(labels)
    with (
        labels_read,
        kind_read,
        patch("vergil_tooling.lib.epics._container_parent", return_value=None),
    ):
        assert epics.epic_kind(EPIC) == epics.EpicKind(EPIC, "proxy", "OPEN")
        assert epics.epic_kind(TASK) == epics.EpicKind(TASK, "ad-hoc", "OPEN")


def test_epic_kind_of_an_issue_without_the_epic_label_is_not_epic() -> None:
    labels = {TASK: {"bug"}}
    labels_read, kind_read = _kind_reads(labels)
    with labels_read, kind_read:
        assert epics.epic_kind(TASK) == epics.EpicKind(TASK, epics.NOT_EPIC_KIND, "OPEN")


def test_epic_kind_of_an_archive_is_archive() -> None:
    labels = {EPIC: {"archive", "epic", "ad-hoc"}}
    labels_read, kind_read = _kind_reads(labels)
    with labels_read, kind_read:
        assert epics.epic_kind(EPIC) == epics.EpicKind(EPIC, epics.ARCHIVE_KIND, "OPEN")


def test_epic_kind_of_a_continuation_is_its_heads() -> None:
    labels = {TASK: {"epic", "continuation"}, EPIC: {"epic", "proxy"}}
    labels_read, kind_read = _kind_reads(labels)
    with (
        labels_read,
        kind_read,
        patch("vergil_tooling.lib.epic_chain.head_of", return_value=EPIC),
    ):
        assert epics.epic_kind(TASK) == epics.EpicKind(EPIC, "proxy", "OPEN")


def test_epic_kind_carries_state() -> None:
    # The state is the read issue's own, from the one labels-and-state read: a closed
    # continuation reports its head's kind with its own CLOSED state, not the head's.
    labels = {TASK: {"epic", "continuation"}, EPIC: {"epic", "proxy"}}
    states = {TASK: "CLOSED", EPIC: "OPEN"}
    labels_read, kind_read = _kind_reads(labels, states)
    with (
        labels_read,
        kind_read,
        patch("vergil_tooling.lib.epic_chain.head_of", return_value=EPIC),
        patch("vergil_tooling.lib.epics._container_parent", return_value=None),
    ):
        assert epics.epic_kind(TASK) == epics.EpicKind(EPIC, "proxy", "CLOSED")
        assert epics.epic_kind(EPIC) == epics.EpicKind(EPIC, "proxy", "OPEN")


def test_epic_kind_of_a_closed_development_epic_is_closed() -> None:
    labels = {EPIC: {"epic"}}
    labels_read, kind_read = _kind_reads(labels, {EPIC: "CLOSED"})
    with (
        labels_read,
        kind_read,
        patch("vergil_tooling.lib.epics._container_parent", return_value=None),
    ):
        assert epics.epic_kind(EPIC) == epics.EpicKind(EPIC, epics.DEVELOPMENT_KIND, "CLOSED")


def test_labels_and_state_is_one_read_of_both_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    # epic_kind's labels read also gives the state, in the same gh call (no extra read).
    calls: list[tuple[str, ...]] = []

    def read_json(*args: str) -> dict[str, object]:
        calls.append(args)
        return {"labels": [{"name": "epic"}, {"name": "proxy"}], "state": "CLOSED"}

    monkeypatch.setattr(github, "read_json", read_json)
    assert epics._labels_and_state(EPIC) == ({"epic", "proxy"}, "CLOSED")
    assert calls == [
        (
            "issue",
            "view",
            str(EPIC.number),
            "--repo",
            f"{EPIC.owner}/{EPIC.repo}",
            "--json",
            "labels,state",
        )
    ]


def test_labels_and_state_without_a_state_fails_loud(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(github, "read_json", lambda *_a: {"labels": []})
    with pytest.raises(RuntimeError, match="state"):
        epics._labels_and_state(EPIC)


def _task_node(state: object, parent: object) -> dict[str, object]:
    return {"node": {"state": state, "parent": parent}}


_PARENT_NODE: dict[str, object] = {
    "number": 40,
    "repository": {"name": ".github", "owner": {"login": "org"}},
    "labels": {"totalCount": 1, "nodes": [{"name": "epic"}]},
    "parent": None,
}


@pytest.mark.parametrize("state", ["OPEN", "CLOSED"])
def test_task_epic_carries_state(monkeypatch: pytest.MonkeyPatch, state: str) -> None:
    # The task's own state comes from the same parent read as its epic and kind.
    monkeypatch.setattr(epics, "_node_id", lambda _ref: "NODE")
    monkeypatch.setattr(
        github, "graphql", lambda _query, **_variables: _task_node(state, _PARENT_NODE)
    )
    found = epics.task_epic(TASK)
    assert found.state == state
    assert found.kind == epics.DEVELOPMENT_KIND
    assert found.epic == found.container == IssueRef("org", ".github", 40)


def test_task_epic_without_a_state_fails_loud(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(epics, "_node_id", lambda _ref: "NODE")
    monkeypatch.setattr(
        github, "graphql", lambda _query, **_variables: _task_node(None, _PARENT_NODE)
    )
    with pytest.raises(RuntimeError, match="state"):
        epics.task_epic(TASK)


def test_task_epic_constructor_requires_state() -> None:
    # The field has no default: a constructor that omits it fails, never reads as None.
    fields: dict[str, Any] = {
        "task": TASK,
        "epic": None,
        "kind": epics.NO_PARENT_KIND,
        "container": None,
    }
    with pytest.raises(TypeError, match="state"):
        epics.TaskEpic(**fields)
