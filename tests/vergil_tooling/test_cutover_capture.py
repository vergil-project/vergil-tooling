"""Tests for ``lib/cutover/capture``: an org's link graph and outside content from GitHub."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.vergil_tooling.cutover_fake import FLEET, OUTSIDER, Actor, FakeOrg, stable_id
from vergil_tooling.lib import github
from vergil_tooling.lib.cutover.accounts import Accounts
from vergil_tooling.lib.cutover.capture import CaptureError, CaptureResult, capture
from vergil_tooling.lib.cutover.capture import _rest_releases as capture_releases
from vergil_tooling.lib.cutover.checkpoint import Checkpoint, CheckpointError
from vergil_tooling.lib.cutover.graph import FleetItem, OutsideItem, write_graph

ACCOUNTS = Accounts(
    types={
        "wphillipmoore": "User",
        "wphillipmoore-vergil-user": "Bot",
        "vergil-project-automation": "Bot",
        "dependabot": "Bot",
        "github-actions": "Bot",
    }
)
EPIC = ("epic",)
FIXTURES = Path(__file__).parent / "fixtures"


def run(fake: Any, rest: Any = None) -> CaptureResult:
    """Capture *fake*'s org; its REST release listing is *rest*, or the fake's own."""
    source = fake.rest_releases if rest is None else rest
    return capture(
        "org", ACCOUNTS, graphql=fake, rest_releases=source, captured_at="2026-12-15T00:00:00Z"
    )


def edges(result: CaptureResult) -> list[tuple[str, str, str, str, bool, bool]]:
    return [
        (e.kind, e.dependent, e.blocker, e.source, e.replay, e.outside) for e in result.graph.edges
    ]


def kinds(result: CaptureResult) -> list[tuple[str, tuple[str, ...]]]:
    return [(p.kind, p.refs) for p in result.problems]


def epic_with_tasks() -> FakeOrg:
    fake = FakeOrg()
    fake.issue("repo", 1, labels=EPIC, subs=("repo#2", "repo#3"))
    fake.issue("repo", 2, parent="repo#1")
    fake.issue("repo", 3, parent="repo#1", state="CLOSED")
    return fake


# --- links ---------------------------------------------------------------------


def test_sub_issue_is_membership_from_epic() -> None:
    result = run(epic_with_tasks())
    assert edges(result) == [
        ("membership", "repo#1", "repo#2", "sub-issue", True, False),
        ("membership", "repo#1", "repo#3", "sub-issue", True, False),
    ]
    assert result.problems == []
    assert result.graph.org == "org"
    assert result.graph.captured_at == "2026-12-15T00:00:00Z"
    assert {r: (f.state, f.labels) for r, f in result.graph.issues.items()} == {
        "repo#1": ("OPEN", ("epic",)),
        "repo#2": ("OPEN", ()),
        "repo#3": ("CLOSED", ()),
    }


def test_blocked_by_line_and_native_both_recorded_with_source() -> None:
    fake = FakeOrg()
    fake.issue(
        "repo", 2, body="Blocked-by: org/repo#3\nBlocked-by: org/other#4", blockers=("repo#3",)
    )
    fake.issue("repo", 3)
    fake.issue("other", 4)
    assert edges(run(fake)) == [
        ("ordering", "repo#2", "other#4", "blocked-by-line", True, False),
        ("ordering", "repo#2", "repo#3", "blocked-by-line", True, False),
        ("ordering", "repo#2", "repo#3", "native-blocked-by", True, False),
    ]


def test_continuation_tasks_map_to_head() -> None:
    fake = FakeOrg()
    fake.issue("repo", 1, labels=EPIC, subs=("repo#2", "repo#9"))
    fake.issue("repo", 2, parent="repo#1")
    fake.issue(
        "repo",
        9,
        labels=("epic", "continuation"),
        parent="repo#1",
        body="Continues: org/repo#1",
        subs=("repo#3", "repo#10"),
    )
    fake.issue(
        "repo",
        10,
        labels=("epic", "continuation"),
        parent="repo#9",
        body="Continues: org/repo#1",
        subs=("repo#4",),
    )
    fake.issue("repo", 3, parent="repo#9")
    fake.issue("repo", 4, parent="repo#10")
    result = run(fake)
    assert [(e.dependent, e.blocker) for e in result.graph.edges] == [
        ("repo#1", "repo#2"),
        ("repo#1", "repo#3"),
        ("repo#1", "repo#4"),
    ]
    assert result.graph.continuations == {"repo#10": "repo#1", "repo#9": "repo#1"}
    assert result.problems == []


def test_orphaned_continuation_resolves_through_its_continues_line() -> None:
    fake = FakeOrg()
    fake.issue("repo", 1, labels=EPIC)
    fake.issue("repo", 9, labels=("epic", "continuation"), body="Continues: org/repo#1")
    assert run(fake).graph.continuations == {"repo#9": "repo#1"}


@pytest.mark.parametrize(
    ("body", "parent", "message"),
    [
        ("no line", None, "no native parent and no Continues"),
        ("Continues: org/repo#9", None, "loops through"),
        ("Continues: org/repo#99", None, "not an issue"),
    ],
)
def test_unresolvable_continuation_is_an_error(body: str, parent: str | None, message: str) -> None:
    fake = FakeOrg()
    fake.issue("repo", 1, labels=EPIC)
    fake.issue("repo", 9, labels=("epic", "continuation"), body=body, parent=parent)
    with pytest.raises(CaptureError, match=message):
        run(fake)


def test_cross_org_closed_not_replayed() -> None:
    fake = FakeOrg()
    fake.issue("repo", 2, state="CLOSED", blockers=("other-org/x#5",))
    fake.issue("repo", 3, state="CLOSED", parent="other-org/proxy#3")
    result = run(fake)
    assert edges(result) == [
        ("membership", "other-org/proxy#3", "repo#3", "sub-issue", False, False),
        ("ordering", "repo#2", "other-org/x#5", "native-blocked-by", False, False),
    ]
    assert result.problems == []


def test_cross_org_open_is_problem() -> None:
    fake = FakeOrg()
    fake.issue("repo", 1, labels=EPIC, subs=("other-org/x#5",))
    fake.issue("repo", 2, blockers=("other-org/x#6",))
    fake.issue("repo", 3, parent="other-org/proxy#3")
    result = run(fake)
    assert kinds(result) == [
        ("cross-org-open", ("other-org/proxy#3", "repo#3")),
        ("cross-org-open", ("other-org/x#5", "repo#1")),
        ("cross-org-open", ("other-org/x#6", "repo#2")),
    ]
    assert not any(e.replay for e in result.graph.edges)


def test_body_only_parent_is_problem() -> None:
    fake = FakeOrg()
    fake.issue("repo", 1, labels=EPIC, subs=("repo#4",))
    fake.issue("repo", 2, body="Parent: org/repo#1")
    fake.issue("repo", 3, body="Parent: org/repo#1", parent="repo#7")
    fake.issue("repo", 4, body="Parent: org/repo#1", parent="repo#1")
    fake.issue("repo", 7, labels=EPIC, subs=("repo#3",))
    result = run(fake)
    assert kinds(result) == [
        ("body-only-parent", ("repo#1", "repo#2")),
        ("body-only-parent", ("repo#1", "repo#3")),
    ]


def test_parent_line_naming_the_head_of_a_continuation_is_not_a_problem() -> None:
    fake = FakeOrg()
    fake.issue("repo", 1, labels=EPIC, subs=("repo#9",))
    fake.issue(
        "repo",
        9,
        labels=("epic", "continuation"),
        parent="repo#1",
        body="Continues: org/repo#1",
        subs=("repo#3",),
    )
    fake.issue("repo", 3, body="Parent: org/repo#1", parent="repo#9")
    assert run(fake).problems == []


def test_blocked_by_on_epic_is_problem() -> None:
    fake = FakeOrg()
    fake.issue("repo", 1, labels=("archive",), body="Blocked-by: org/repo#2", blockers=("repo#3",))
    fake.issue("repo", 2)
    fake.issue("repo", 3)
    assert kinds(run(fake)) == [
        ("blocked-by-on-epic", ("repo#1", "repo#2")),
        ("blocked-by-on-epic", ("repo#1", "repo#3")),
    ]


def test_blocked_by_names_pr_is_problem() -> None:
    fake = FakeOrg()
    fake.issue("repo", 2, body="Blocked-by: org/repo#7")
    fake.pull("repo", 7)
    assert kinds(run(fake)) == [("blocked-by-names-pr", ("repo#2", "repo#7"))]


def test_sub_issue_under_non_epic_is_problem() -> None:
    fake = FakeOrg()
    fake.issue("repo", 1, subs=("repo#2",))
    fake.issue("repo", 2, parent="repo#1")
    fake.issue("repo", 3, labels=("archive",), subs=("repo#4",))
    fake.issue("repo", 4, parent="repo#3")
    assert kinds(run(fake)) == [("sub-issue-under-non-epic", ("repo#1", "repo#2"))]


def test_reverse_edge_is_problem() -> None:
    fake = FakeOrg()
    fake.issue("repo", 2, blockers=("repo#3",))
    fake.issue("repo", 3, body="Blocked-by: org/repo#2")
    fake.issue("repo", 1, labels=EPIC, subs=("repo#4",))
    fake.issue("repo", 4, parent="repo#1", blockers=("repo#1",))
    fake.issue("repo", 5, blockers=("repo#5",))
    assert kinds(run(fake)) == [
        ("reverse-edge", ("repo#1", "repo#4")),
        ("reverse-edge", ("repo#2", "repo#3")),
        ("reverse-edge", ("repo#5",)),
    ]


# --- outside content -----------------------------------------------------------


def test_outside_comment_listed_and_edge_marked_outside() -> None:
    fake = FakeOrg()
    fake.issue(
        "repo",
        2,
        by=OUTSIDER,
        body="Blocked-by: org/repo#3",
        comments=[(OUTSIDER, "hello"), (FLEET, "mine"), (None, "from a deleted account")],
    )
    fake.issue("repo", 3, by=FLEET, body="Blocked-by: org/repo#4")
    fake.issue("repo", 4)
    result = run(fake)
    assert edges(result) == [
        ("ordering", "repo#2", "repo#3", "blocked-by-line", True, True),
        ("ordering", "repo#3", "repo#4", "blocked-by-line", True, False),
    ]
    assert [(i.kind, i.ref, i.author) for i in result.graph.outside_items] == [
        ("comment", "repo#2", "mallory"),
        ("comment", "repo#2", "ghost"),
        ("issue-body", "repo#2", "mallory"),
    ]


def test_every_kind_of_authored_text_is_listed() -> None:
    fake = FakeOrg()
    fake.issue("repo", 1, by=OUTSIDER, body="issue")
    fake.pull(
        "repo",
        2,
        by=OUTSIDER,
        body="pr",
        comments=[(OUTSIDER, "pr comment")],
        reviews=[(OUTSIDER, "review", [(OUTSIDER, "inline"), (FLEET, "mine")])],
    )
    fake.release("repo", "v1.0", by=OUTSIDER, note="notes")
    items = run(fake).graph.outside_items
    assert sorted((i.kind, i.ref) for i in items) == [
        ("comment", "repo#2"),
        ("issue-body", "repo#1"),
        ("pr-body", "repo#2"),
        ("release-note", "repo@v1.0"),
        ("review", "repo#2"),
        ("review-comment", "repo#2"),
    ]
    assert all(isinstance(i.item_id, int) and i.author == "mallory" for i in items)


def test_login_case_differs_is_fleet() -> None:
    fake = FakeOrg()
    fake.issue("repo", 1, by=("WPhillipMoore", "User"), body="body")
    assert run(fake).graph.outside_items == []


def test_app_login_forms_are_fleet() -> None:
    page = json.loads((FIXTURES / "cutover_login_forms.json").read_text())

    def answer(query: str, **variables: Any) -> dict[str, object]:
        name = query.split("(")[0].split()[-1]
        if name == "CutoverRepos":
            return {"organization": {"repositories": _plain([{"name": "repo"}])}}
        if name == "CutoverIssues":
            return {"repository": {"issues": _plain([page])}}
        return {"repository": {"pullRequests": _plain([]), "releases": _plain([])}}

    result = capture("org", ACCOUNTS, graphql=answer, rest_releases=_no_releases, captured_at="t")
    assert result.graph.outside_items == [
        OutsideItem("comment", "repo#1", 5006, "wphillipmoore-vergil-user"),
        OutsideItem("comment", "repo#1", 5007, "wphillipmoore"),
    ]


def _plain(nodes: list[Any]) -> dict[str, Any]:
    return {"nodes": nodes, "pageInfo": {"hasNextPage": False, "endCursor": None}}


def _no_releases(org: str, repo: str) -> list[dict[str, Any]]:
    return []


def test_name_match_wrong_type_is_outside() -> None:
    fake = FakeOrg()
    fake.issue(
        "repo", 1, by=("wphillipmoore-vergil-user", "User"), body="a user with an App's name"
    )
    fake.issue("repo", 2, by=("wphillipmoore", "Bot"), body="a bot with the human's name")
    fake.issue("repo", 3, by=("vergil-project-automation", "Organization"), body="wrong")
    fake.issue("repo", 4, by=("vergil-project-automation", "Bot"), body="right")
    assert [(i.ref, i.author) for i in run(fake).graph.outside_items] == [
        ("repo#1", "wphillipmoore-vergil-user"),
        ("repo#2", "wphillipmoore"),
        ("repo#3", "vergil-project-automation"),
    ]


def test_outside_item_with_empty_text_not_listed() -> None:
    fake = FakeOrg()
    fake.issue("repo", 1, by=OUTSIDER, body="", comments=[(OUTSIDER, "  \n\t")])
    fake.pull(
        "repo",
        2,
        by=OUTSIDER,
        body=" ",
        reviews=[(OUTSIDER, "", [(OUTSIDER, "still text")])],
    )
    fake.release("repo", "v1", by=OUTSIDER, note="")
    result = run(fake)
    assert [(i.kind, i.ref) for i in result.graph.outside_items] == [("review-comment", "repo#2")]


# --- fleet items ---------------------------------------------------------------


def run_with(fake: FakeOrg, accounts: Accounts) -> CaptureResult:
    """Capture *fake*'s org under *accounts*, which may give fleet accounts their GitHub ids."""
    return capture(
        "org", accounts, graphql=fake, rest_releases=fake.rest_releases, captured_at=STAMP
    )


def test_fleet_items_are_listed_with_login_and_id() -> None:
    fake = FakeOrg()
    fake.issue(
        "repo",
        1,
        by=FLEET,
        body="mine",
        comments=[(("wphillipmoore-vergil-user", "Bot", 290013077), "bot"), (OUTSIDER, "theirs")],
    )
    result = run(fake)
    assert result.graph.fleet_items == [
        FleetItem("comment", "repo#1", 1001, "wphillipmoore-vergil-user", 290013077),
        FleetItem("issue-body", "repo#1", 1000, "wphillipmoore", stable_id("wphillipmoore")),
    ]
    assert [(i.kind, i.author) for i in result.graph.outside_items] == [("comment", "mallory")]


def test_every_kind_of_fleet_text_is_listed() -> None:
    fake = FakeOrg()
    fake.issue("repo", 1, body="issue", comments=[(FLEET, "c")])
    fake.pull(
        "repo",
        2,
        body="pr",
        comments=[(FLEET, "pc")],
        reviews=[(FLEET, "review", [(FLEET, "inline")])],
    )
    fake.release("repo", "v1", note="notes")
    result = run(fake)
    assert sorted((i.kind, i.ref) for i in result.graph.fleet_items) == [
        ("comment", "repo#1"),
        ("comment", "repo#2"),
        ("issue-body", "repo#1"),
        ("pr-body", "repo#2"),
        ("release-note", "repo@v1"),
        ("review", "repo#2"),
        ("review-comment", "repo#2"),
    ]
    assert {i.author for i in result.graph.fleet_items} == {"wphillipmoore"}
    assert result.graph.outside_items == []


def test_outside_and_ghost_authors_are_not_fleet_items() -> None:
    fake = FakeOrg()
    fake.issue("repo", 1, by=OUTSIDER, body="x", comments=[(None, "ghost text")])
    assert run(fake).graph.fleet_items == []


def test_fleet_text_that_is_empty_is_not_listed() -> None:
    fake = FakeOrg()
    fake.issue("repo", 1, by=FLEET, body=" ", comments=[(FLEET, "\n\t")])
    fake.pull("repo", 2, by=FLEET, body="", reviews=[(FLEET, "", [(FLEET, "kept")])])
    fake.release("repo", "v1", note="")
    assert [(i.kind, i.ref) for i in run(fake).graph.fleet_items] == [("review-comment", "repo#2")]


def test_a_fleet_author_with_no_id_is_refused() -> None:
    fake = FakeOrg()
    fake.issue("repo", 1, comments=[(("wphillipmoore", "User", None), "text")])
    with pytest.raises(CaptureError, match="repo#1's comment 1001 is by the fleet account"):
        run(fake)


def test_a_fleet_item_with_no_text_needs_no_id() -> None:
    fake = FakeOrg()
    fake.issue("repo", 1, by=("wphillipmoore", "User", None), body="  ")
    assert run(fake).graph.fleet_items == []


def test_a_github_id_that_differs_from_the_accounts_file_is_refused() -> None:
    accounts = Accounts(types=ACCOUNTS.types, github_ids={"wphillipmoore": 3788880})
    fake = FakeOrg()
    fake.issue("repo", 1, by=("wphillipmoore", "User", 42), body="text")
    with pytest.raises(
        CaptureError, match="GitHub id 3788880, but repo#1's issue-body 1000 is by id 42"
    ):
        run_with(fake, accounts)


def test_a_github_id_that_matches_the_accounts_file_is_accepted() -> None:
    accounts = Accounts(types=ACCOUNTS.types, github_ids={"wphillipmoore": 3788880})
    fake = FakeOrg()
    fake.issue("repo", 1, by=("wphillipmoore", "User", 3788880), body="text")
    fleet = run_with(fake, accounts).graph.fleet_items
    assert fleet == [FleetItem("issue-body", "repo#1", 1000, "wphillipmoore", 3788880)]


def test_capture_is_byte_stable(tmp_path: Path) -> None:
    def build(order: list[int]) -> FakeOrg:
        fake = FakeOrg(page_size=1 + order[0] % 2)
        for number in order:
            fake.issue(
                "repo",
                number,
                labels=EPIC if number == 1 else (),
                by=OUTSIDER,
                body=f"b{number}",
                subs=("repo#2", "repo#3") if number == 1 else (),
                blockers=("repo#2",) if number == 3 else (),
            )
        return fake

    first, second = tmp_path / "a.json", tmp_path / "b.json"
    write_graph(first, run(build([1, 2, 3])).graph)
    write_graph(second, run(build([3, 1, 2])).graph)
    assert first.read_bytes() == second.read_bytes()


# --- reading GitHub ------------------------------------------------------------


def test_every_connection_is_read_to_its_end() -> None:
    fake = FakeOrg()
    for repo in ("a", "b", "c"):
        for number in range(1, 6):
            fake.issue(repo, number, comments=[(OUTSIDER, f"c{i}") for i in range(5)])
            fake.pull(repo, number, comments=[(OUTSIDER, f"c{i}") for i in range(5)])
        fake.release(repo, "v1", by=OUTSIDER, note="x")
        fake.release(repo, "v2", by=OUTSIDER, note="x")
        fake.release(repo, "v3", by=OUTSIDER, note="x")
    items = run(fake).graph.outside_items
    assert len([i for i in items if i.kind == "comment"]) == 3 * 5 * 5 * 2
    assert len([i for i in items if i.kind == "release-note"]) == 9
    assert "CutoverMoreComments" in fake.calls


@pytest.mark.parametrize("name", ["labels", "subIssues", "blockedBy"])
def test_a_list_too_long_for_one_read_is_refused(name: str) -> None:
    fake = FakeOrg()
    fake.issue("repo", 1)
    fake.pull("repo", 2, reviews=[(FLEET, "r", [])])
    fake.overflow.add(name)
    with pytest.raises(CaptureError, match="more .* than one read takes"):
        run(fake)


def test_many_reviews_and_review_comments_are_read_whole() -> None:
    fake = FakeOrg()
    fake.pull(
        "repo",
        2,
        reviews=[(OUTSIDER, f"r{i}", [(OUTSIDER, f"c{i}{j}") for j in range(5)]) for i in range(5)],
    )
    items = run(fake).graph.outside_items
    assert len([i for i in items if i.kind == "review"]) == 5
    assert len([i for i in items if i.kind == "review-comment"]) == 25
    assert "CutoverMoreReviews" in fake.calls
    assert "CutoverMoreReviewComments" in fake.calls


def test_a_pull_with_one_page_of_reviews_asks_for_no_more() -> None:
    fake = FakeOrg(page_size=10)
    fake.pull("repo", 2, reviews=[(OUTSIDER, "r", [(OUTSIDER, "c")])])
    run(fake)
    assert "CutoverMoreReviews" not in fake.calls
    assert "CutoverMoreReviewComments" not in fake.calls


def corrupted(fake: FakeOrg, operation: str, mutate: Any) -> Any:
    def answer(query: str, **variables: Any) -> dict[str, object]:
        data = fake(query, **variables)
        if query.split("(")[0].split()[-1] == operation:
            mutate(data)
        return data

    return answer


def one_of_each() -> FakeOrg:
    fake = FakeOrg()
    fake.issue("repo", 1, parent="repo#9", subs=("repo#2",), blockers=("repo#3",))
    fake.pull("repo", 2, reviews=[(FLEET, "r", [(FLEET, "c")])])
    fake.release("repo", "v1")
    return fake


def _issue(data: Any) -> dict[str, Any]:
    return data["repository"]["issues"]["nodes"][0]


def _pull(data: Any) -> dict[str, Any]:
    return data["repository"]["pullRequests"]["nodes"][0]


def _drop(path: Any, key: str) -> Any:
    def mutate(data: Any) -> None:
        del path(data)[key]

    return mutate


def _set(path: Any, key: str, value: object) -> Any:
    def mutate(data: Any) -> None:
        path(data)[key] = value

    return mutate


@pytest.mark.parametrize(
    ("operation", "mutate", "message"),
    [
        ("CutoverRepos", lambda d: d.update(organization=None), "organization"),
        ("CutoverRepos", lambda d: d["organization"]["repositories"].update(nodes=1), "connection"),
        (
            "CutoverRepos",
            lambda d: d["organization"]["repositories"].update(pageInfo=None),
            "pageInfo",
        ),
        (
            "CutoverRepos",
            lambda d: d["organization"]["repositories"]["pageInfo"].update(hasNextPage="yes"),
            "hasNextPage",
        ),
        ("CutoverRepos", lambda d: d["organization"]["repositories"].update(nodes=[5]), "a node"),
        (
            "CutoverRepos",
            lambda d: d["organization"]["repositories"]["nodes"][0].pop("name"),
            "name",
        ),
        ("CutoverIssues", _drop(_issue, "number"), "number"),
        ("CutoverIssues", _set(_issue, "number", True), "number"),
        ("CutoverIssues", _drop(_issue, "state"), "state"),
        ("CutoverIssues", _drop(_issue, "author"), "no author"),
        ("CutoverIssues", _set(_issue, "author", "bob"), "author"),
        ("CutoverIssues", _set(_issue, "author", {"login": "bob"}), "__typename"),
        (
            "CutoverIssues",
            _set(_issue, "author", {"login": "bob", "__typename": "User", "databaseId": True}),
            "databaseId",
        ),
        (
            "CutoverIssues",
            _set(_issue, "author", {"login": "bob", "__typename": "Bot", "databaseId": None}),
            "databaseId",
        ),
        ("CutoverIssues", _set(_issue, "body", 5), "body"),
        ("CutoverIssues", _set(_issue, "parent", 5), "parent"),
        ("CutoverIssues", _drop(_issue, "labels"), "labels"),
        (
            "CutoverIssues",
            _set(
                _issue, "subIssues", {"nodes": [{"number": 2}], "pageInfo": {"hasNextPage": False}}
            ),
            "repository",
        ),
        (
            "CutoverIssues",
            _set(
                _issue,
                "blockedBy",
                {
                    "nodes": [{"number": 2, "repository": {"name": "r", "owner": None}}],
                    "pageInfo": {"hasNextPage": False},
                },
            ),
            "owner",
        ),
        ("CutoverPulls", _drop(_pull, "number"), "number"),
        (
            "CutoverPulls",
            _set(
                _pull, "reviews", {"nodes": [{"databaseId": 1}], "pageInfo": {"hasNextPage": False}}
            ),
            "comments",
        ),
        (
            "CutoverReleases",
            lambda d: d["repository"]["releases"]["nodes"][0].pop("tagName"),
            "tagName",
        ),
    ],
)
def test_a_response_not_shaped_as_expected_is_refused(
    operation: str, mutate: Any, message: str
) -> None:
    fake = one_of_each()
    with pytest.raises(CaptureError, match=message):
        run(corrupted(fake, operation, mutate), fake.rest_releases)


def test_more_comments_of_a_missing_node_is_refused() -> None:
    fake = FakeOrg()
    fake.issue("repo", 1, comments=[(FLEET, "a"), (FLEET, "b"), (FLEET, "c")])

    def answer(query: str, **variables: Any) -> dict[str, object]:
        if "CutoverMoreComments" in query:
            return {"node": None}
        return fake(query, **variables)

    with pytest.raises(CaptureError, match="node"):
        run(answer, fake.rest_releases)


def test_a_release_with_a_null_note_holds_no_text() -> None:
    fake = FakeOrg()
    fake.release("repo", "v1", by=OUTSIDER, note="x")
    answer = corrupted(
        fake,
        "CutoverReleases",
        lambda d: d["repository"]["releases"]["nodes"][0].update(description=None),
    )
    assert run(answer, fake.rest_releases).graph.outside_items == []


# --- release authors -----------------------------------------------------------


def _release_items(result: CaptureResult) -> list[tuple[str, str, str]]:
    return [(i.kind, i.ref, i.author) for i in result.graph.outside_items]


def test_bot_release_is_fleet_when_rest_names_a_bot() -> None:
    fake = FakeOrg()
    # GraphQL types a bot's release author as User; REST gives the real type, Bot.
    fake.release("repo", "v1", by=("github-actions", "User"), rest_type="Bot", note="notes")
    assert run(fake).graph.outside_items == []


def test_bot_release_rest_login_with_bot_suffix_is_fleet() -> None:
    fake = FakeOrg()
    fake.release("repo", "v1", by=("github-actions", "User"), rest_type="Bot", note="notes")
    rest = fake.rest_releases("org", "repo")
    rest[0]["author"]["login"] = "github-actions[bot]"
    assert run(fake, lambda org, repo: rest).graph.outside_items == []


def test_bot_release_is_a_fleet_item_with_the_rest_author_id() -> None:
    fake = FakeOrg()
    fake.release("repo", "v1", by=("github-actions", "User"), rest_type="Bot", note="notes")
    rest = fake.rest_releases("org", "repo")
    rest[0]["author"]["id"] = 4242
    result = run(fake, lambda org, repo: rest)
    assert result.graph.fleet_items == [
        FleetItem("release-note", "repo@v1", rest[0]["id"], "github-actions", 4242)
    ]


def test_bot_release_is_a_fleet_item_with_the_stable_id_of_its_login() -> None:
    fake = FakeOrg()
    fake.release("repo", "v1", by=("github-actions", "User"), rest_type="Bot", note="notes")
    result = run(fake)
    assert result.graph.fleet_items == [
        FleetItem(
            "release-note",
            "repo@v1",
            fake.repos["repo"]["releases"][0]["databaseId"],
            "github-actions",
            stable_id("github-actions"),
        )
    ]


@pytest.mark.parametrize(
    "mutate",
    [
        lambda rest: rest[0]["author"].pop("id"),
        lambda rest: rest[0]["author"].update(id=None),
        lambda rest: rest[0]["author"].update(id="7"),
        lambda rest: rest[0]["author"].update(id=7.0),
        lambda rest: rest[0]["author"].update(id=True),
    ],
)
def test_a_release_rest_author_with_no_usable_id_is_refused(mutate: Any) -> None:
    fake = _bot_release()
    with pytest.raises(CaptureError, match="REST author 'github-actions' has no usable id"):
        run(fake, _with_rest(fake, mutate))


def test_release_by_unlisted_user_is_outside() -> None:
    fake = FakeOrg()
    fake.release("repo", "v1", by=OUTSIDER, note="notes")
    assert _release_items(run(fake)) == [("release-note", "repo@v1", "mallory")]


def test_release_by_listed_name_with_wrong_rest_type_is_outside() -> None:
    fake = FakeOrg()
    fake.release("repo", "v1", by=("github-actions", "User"), note="notes")
    assert _release_items(run(fake)) == [("release-note", "repo@v1", "github-actions")]


def test_release_by_listed_name_with_explicit_user_rest_type_is_outside() -> None:
    fake = FakeOrg()
    fake.release("repo", "v1", by=("github-actions", "User"), rest_type="User", note="notes")
    assert _release_items(run(fake)) == [("release-note", "repo@v1", "github-actions")]


def test_non_release_by_listed_name_with_user_typename_stays_outside() -> None:
    fake = FakeOrg()
    fake.issue("repo", 1, by=("github-actions", "User"), body="an issue body")
    fake.release("repo", "v1", by=("github-actions", "User"), rest_type="Bot", note="notes")
    assert [(i.kind, i.ref, i.author) for i in run(fake).graph.outside_items] == [
        ("issue-body", "repo#1", "github-actions")
    ]


def test_release_by_null_author_stays_ghost_outside() -> None:
    fake = FakeOrg()
    fake.release("repo", "v1", by=None, note="notes")
    assert _release_items(run(fake)) == [("release-note", "repo@v1", "ghost")]


def _with_rest(fake: FakeOrg, mutate: Any) -> Any:
    def rest(org: str, repo: str) -> list[dict[str, Any]]:
        listing = fake.rest_releases(org, repo)
        mutate(listing)
        return listing

    return rest


def _bot_release() -> FakeOrg:
    fake = FakeOrg()
    fake.release("repo", "v1", by=("github-actions", "User"), rest_type="Bot", note="notes")
    return fake


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda rest: rest.clear(), "has no REST release with id"),
        (lambda rest: rest[0].update(id="9"), "a REST release of repo has no usable id"),
        (lambda rest: rest[0].update(author=None), "has no author"),
        (lambda rest: rest[0].pop("author"), "has no author"),
        (lambda rest: rest[0]["author"].update(login="dependabot"), "names 'dependabot'"),
        (lambda rest: rest[0]["author"].update(login=None), "names None as the author"),
        (lambda rest: rest[0]["author"].update(type=None), "no usable type"),
        (lambda rest: rest[0]["author"].update(type=5), "no usable type"),
    ],
)
def test_release_whose_two_reads_disagree_is_refused(mutate: Any, message: str) -> None:
    fake = _bot_release()
    with pytest.raises(CaptureError, match=message):
        run(fake, _with_rest(fake, mutate))


def test_default_rest_reader_reads_the_release_listing(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str | None, str | None]] = []
    listed = {"id": 1, "author": {"login": "github-actions", "type": "Bot", "id": 9}}

    def paginated(endpoint: str, key: str | None = None, *, jq: str | None = None) -> list[object]:
        calls.append((endpoint, key, jq))
        return [listed]

    monkeypatch.setattr(github, "read_json_paginated", paginated)
    assert capture_releases("org", "repo") == [listed]
    assert calls == [
        (
            "repos/org/repo/releases",
            None,
            "[.[] | {id, author: (if .author == null then null"
            " else {login: .author.login, type: .author.type, id: .author.id} end)}]",
        )
    ]


def test_default_rest_reader_refuses_a_non_object_release(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(github, "read_json_paginated", lambda *args, **kwargs: ["bad"])
    with pytest.raises(ValueError, match="non-object"):
        capture_releases("org", "repo")


def test_capture_defaults_to_the_github_client_and_now(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = epic_with_tasks()
    monkeypatch.setattr(github, "graphql", fake)
    monkeypatch.setattr(github, "read_json_paginated", lambda *args, **kwargs: [])
    result = capture("org", ACCOUNTS)
    assert result.graph.captured_at.endswith("Z")
    assert len(result.graph.edges) == 2


# --- resuming ------------------------------------------------------------------

IDENTITY = {"org": "org", "accounts": "digest", "tool": "2.1.0"}
STAMP = "2026-12-15T00:00:00Z"


class Cut:
    """Answers as *fake* does, but fails call number *at* (1-based) as a rate limit would."""

    def __init__(self, fake: FakeOrg, at: int | None = None) -> None:
        self.fake = fake
        self.at = at
        self.count = 0
        self.done: list[tuple[str, dict[str, Any]]] = []
        self.failed: tuple[str, dict[str, Any]] | None = None

    def __call__(self, query: str, **variables: Any) -> dict[str, object]:
        self.count += 1
        name = query.split("(")[0].split()[-1]
        if self.count == self.at:
            self.failed = (name, dict(variables))
            raise RuntimeError("rate limited")
        data = self.fake(query, **variables)
        self.done.append((name, dict(variables)))
        return data


def capture_with(graphql: Any, rest: Any, checkpoint: Checkpoint | None = None) -> CaptureResult:
    return capture(
        "org",
        ACCOUNTS,
        graphql=graphql,
        rest_releases=rest,
        captured_at=STAMP,
        checkpoint=checkpoint,
    )


def graph_bytes(result: CaptureResult, path: Path) -> bytes:
    write_graph(path, result.graph)
    return path.read_bytes()


def many_org() -> FakeOrg:
    """Several repos, pages of issues, PRs, reviews, review comments and releases."""
    fake = FakeOrg()
    comments: list[tuple[Actor, str]] = [(OUTSIDER, f"c{i}") for i in range(3)]
    fake.issue("alpha", 1, labels=EPIC, subs=("alpha#2", "alpha#3"), comments=comments)
    fake.issue("alpha", 2, parent="alpha#1", by=OUTSIDER, body="two")
    fake.issue("alpha", 3, parent="alpha#1", blockers=("alpha#2",), comments=[(FLEET, "m")])
    fake.issue("alpha", 4, by=OUTSIDER, body="four")
    reviews: list[tuple[Actor, str, list[tuple[Actor, str]]]] = [
        (OUTSIDER, f"r{i}", [(OUTSIDER, f"rc{i}{j}") for j in range(3)]) for i in range(3)
    ]
    fake.issue("alpha", 7, by=OUTSIDER, body="seven", comments=comments)
    fake.pull("alpha", 5, by=OUTSIDER, body="pr", comments=comments, reviews=reviews)
    fake.pull("alpha", 6, reviews=[(FLEET, "fine", [])])
    fake.pull("alpha", 8, by=OUTSIDER, body="eight", reviews=reviews)
    fake.release("alpha", "v1", by=OUTSIDER, note="n1")
    fake.release("alpha", "v2", by=("github-actions", "User"), rest_type="Bot", note="n2")
    fake.release("alpha", "v3", by=OUTSIDER, note="n3")
    fake.issue("beta", 1, labels=EPIC, subs=("beta#2",))
    fake.issue("beta", 2, parent="beta#1", by=OUTSIDER, body="b", comments=[(OUTSIDER, "x")])
    fake.release("beta", "v1", by=OUTSIDER, note="b1")
    fake.issue("gamma", 1, by=OUTSIDER, body="g")
    return fake


def page_section(name: str, variables: dict[str, Any]) -> str | None:
    """The checkpoint section a page request reads, or None for a follow-up request."""
    sections = {
        "CutoverRepos": "repos",
        "CutoverIssues": f"{variables.get('repo')}/issues",
        "CutoverPulls": f"{variables.get('repo')}/pulls",
        "CutoverReleases": f"{variables.get('repo')}/releases",
    }
    return sections.get(name)


def test_a_finished_read_leaves_no_checkpoint(tmp_path: Path) -> None:
    fake = many_org()
    state = tmp_path / "state.json"
    cp = Checkpoint(state, IDENTITY)
    result = capture_with(Cut(fake), fake.rest_releases, cp)
    assert not cp.resumed
    assert not state.exists()
    assert result.graph == run(many_org()).graph


def test_a_cut_short_read_resumes_to_the_same_graph_at_every_cut_point(tmp_path: Path) -> None:
    fake = many_org()
    reference = Cut(fake)
    expected = capture_with(reference, fake.rest_releases)
    expected_bytes = graph_bytes(expected, tmp_path / "expected.json")
    total = reference.count
    assert total > 20
    assert {"CutoverMoreComments", "CutoverMoreReviews", "CutoverMoreReviewComments"} <= set(
        fake.calls
    )
    for cut in range(1, total):
        state = tmp_path / f"state-{cut}.json"
        first = Cut(fake, at=cut)
        with pytest.raises(RuntimeError, match="rate limited"):
            capture_with(first, fake.rest_releases, Checkpoint(state, IDENTITY))
        assert state.exists() == (cut > 1), f"cut {cut}"
        saved = json.loads(state.read_text())["sections"] if state.exists() else {}

        second = Cut(fake)
        cp = Checkpoint(state, IDENTITY)
        resumed = capture_with(second, fake.rest_releases, cp)

        assert cp.resumed == (cut > 1), f"cut {cut}"
        assert resumed.problems == expected.problems, f"cut {cut}"
        assert graph_bytes(resumed, tmp_path / "resumed.json") == expected_bytes, f"cut {cut}"
        assert not state.exists(), f"cut {cut}"
        assert first.failed in second.done, f"cut {cut}: the failed request is retried"
        started: set[str] = set()
        for name, variables in second.done:
            section = page_section(name, variables)
            if section is None:
                continue  # a follow-up of a page being read again
            saved_section = saved.get(section)
            assert saved_section is None or not saved_section["done"], f"cut {cut}: {section}"
            if section not in started:
                # A section read again starts at the cursor it saved; its later pages follow on.
                started.add(section)
                after = None if saved_section is None else saved_section["after"]
                assert variables.get("after") == after, (
                    f"cut {cut}: {section} resumes at its cursor"
                )


def test_a_resumed_read_logs_that_it_resumed(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    fake = many_org()
    state = tmp_path / "state.json"
    with pytest.raises(RuntimeError, match="rate limited"):
        capture_with(Cut(fake, at=3), fake.rest_releases, Checkpoint(state, IDENTITY))
    caplog.set_level("INFO", logger="vergil_tooling.lib.cutover.capture")
    capture_with(Cut(fake), fake.rest_releases, Checkpoint(state, IDENTITY))
    assert [r.getMessage() for r in caplog.records] == [f"resuming from {state}"]


def test_the_rest_listing_is_read_once_and_only_for_a_release_with_an_author() -> None:
    reads: list[str] = []

    def counting(fake: FakeOrg) -> Any:
        def rest(org: str, repo: str) -> list[dict[str, Any]]:
            reads.append(repo)
            return fake.rest_releases(org, repo)

        return rest

    ghost = FakeOrg()
    ghost.release("repo", "v1", by=None, note="x")
    run(ghost, counting(ghost))
    assert reads == []

    two = FakeOrg()
    two.release("repo", "v1", by=OUTSIDER, note="x")
    two.release("repo", "v2", by=OUTSIDER, note="y")
    run(two, counting(two))
    assert reads == ["repo"]


_PULL = {
    "repo": "repo",
    "number": 1,
    "body": {
        "item_id": 1,
        "author": {"login": None, "typename": None, "author_id": None},
        "text": "",
    },
    "comments": [],
    "reviews": [],
    "review_comments": [],
}


@pytest.mark.parametrize(
    ("key", "items"),
    [
        ("repos", [5]),
        ("repo/issues", [{"number": 1}]),
        ("repo/pulls", ["x"]),
        ("repo/pulls", [{**_PULL, "reviews": "x"}]),
    ],
)
def test_a_saved_item_that_cannot_be_read_is_refused(
    tmp_path: Path, key: str, items: list[Any]
) -> None:
    state = tmp_path / "state.json"
    cp = Checkpoint(state, IDENTITY)
    cp.record("repos", ["repo"], None, done=True)
    cp.record(key, items, None, done=True)
    fake = FakeOrg()
    fake.issue("repo", 1)
    with pytest.raises(CheckpointError, match=f"holds an unreadable {key}; delete it"):
        capture_with(fake, fake.rest_releases, Checkpoint(state, IDENTITY))
    assert state.exists()


def test_a_saved_author_with_no_author_id_is_refused(tmp_path: Path) -> None:
    state = tmp_path / "state.json"
    cp = Checkpoint(state, IDENTITY)
    cp.record("repos", ["repo"], None, done=True)
    no_author_id = {
        **_PULL,
        "body": {"item_id": 1, "author": {"login": None, "typename": None}, "text": ""},
    }
    cp.record("repo/pulls", [no_author_id], None, done=True)
    fake = FakeOrg()
    fake.issue("repo", 1)
    with pytest.raises(CheckpointError, match="no author_id; delete the checkpoint"):
        capture_with(fake, fake.rest_releases, Checkpoint(state, IDENTITY))


def test_an_old_format_checkpoint_is_refused(tmp_path: Path) -> None:
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"format": 1, "identity": IDENTITY, "sections": {}}))
    with pytest.raises(CheckpointError, match="not format 2"):
        Checkpoint(state, IDENTITY)


def test_a_checkpoint_keeps_each_authors_numeric_id(tmp_path: Path) -> None:
    fake = FakeOrg()
    fake.issue("repo", 1, by=FLEET, body="mine")
    fake.issue("repo", 2, by=OUTSIDER, body="theirs")
    state = tmp_path / "state.json"
    with pytest.raises(RuntimeError, match="rate limited"):
        capture_with(Cut(fake, at=3), fake.rest_releases, Checkpoint(state, IDENTITY))
    saved = json.loads(state.read_text())["sections"]["repo/issues"]["items"]
    assert [i["body"]["author"]["author_id"] for i in saved] == [
        stable_id("wphillipmoore"),
        stable_id("mallory"),
    ]
    resumed = capture_with(Cut(fake), fake.rest_releases, Checkpoint(state, IDENTITY))
    assert resumed.graph == run(fake).graph


def test_a_saved_section_is_returned_without_a_read_once_done(tmp_path: Path) -> None:
    state = tmp_path / "state.json"
    cp = Checkpoint(state, IDENTITY)
    cp.record("repos", ["repo"], None, done=True)
    cp.record("repo/issues", [], None, done=True)
    cp.record("repo/pulls", [], None, done=True)
    cp.record("repo/releases", [], None, done=True)
    fake = FakeOrg()
    fake.issue("repo", 1)
    answered = Cut(fake)
    result = capture_with(answered, fake.rest_releases, Checkpoint(state, IDENTITY))
    assert answered.done == []
    assert result.graph.issues == {}
