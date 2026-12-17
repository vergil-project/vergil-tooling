"""Tests for ``lib/cutover/capture``: an org's link graph and outside content from GitHub."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.vergil_tooling.cutover_fake import FLEET, OUTSIDER, FakeOrg
from vergil_tooling.lib import github
from vergil_tooling.lib.cutover.accounts import Accounts
from vergil_tooling.lib.cutover.capture import CaptureError, CaptureResult, capture
from vergil_tooling.lib.cutover.capture import _rest_releases as capture_releases
from vergil_tooling.lib.cutover.graph import OutsideItem, write_graph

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


@pytest.mark.parametrize("name", ["labels", "subIssues", "blockedBy", "reviews", "reviewComments"])
def test_a_list_too_long_for_one_read_is_refused(name: str) -> None:
    fake = FakeOrg()
    fake.issue("repo", 1)
    fake.pull("repo", 2, reviews=[(FLEET, "r", [])])
    fake.overflow.add(name)
    with pytest.raises(CaptureError, match="more .* than one read takes"):
        run(fake)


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

    def paginated(endpoint: str, key: str | None = None, *, jq: str | None = None) -> list[object]:
        calls.append((endpoint, key, jq))
        return [{"id": 1, "author": {"login": "github-actions", "type": "Bot"}}]

    monkeypatch.setattr(github, "read_json_paginated", paginated)
    assert capture_releases("org", "repo") == [
        {"id": 1, "author": {"login": "github-actions", "type": "Bot"}}
    ]
    assert calls == [
        (
            "repos/org/repo/releases",
            None,
            "[.[] | {id, author: (if .author == null then null"
            " else {login: .author.login, type: .author.type} end)}]",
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
