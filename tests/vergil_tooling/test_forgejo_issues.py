from __future__ import annotations

import re
from typing import Any

import pytest

from tests.vergil_tooling.forgejo_fake import OWNER, REPO, ForgeFake
from vergil_tooling.lib.epics import IssueRef
from vergil_tooling.lib.forgejo import issues
from vergil_tooling.lib.forgejo.client import BlockedCloseError, ForgejoClient, ForgejoError


def _ref(n: int) -> IssueRef:
    return IssueRef(OWNER, REPO, n)


def _c(fake: ForgeFake) -> ForgejoClient:
    return ForgejoClient(fake.origin, "tok")


def test_get_issue_reads_the_fields() -> None:
    with ForgeFake() as fake:
        fake.add_issue(
            1,
            title="T",
            body="B",
            labels=("epic", "x"),
            author="migrator",
            original_author="outsider",
            pull=True,
        )
        got = issues.get_issue(_c(fake), _ref(1))
    assert got == issues.ForgeIssue(
        ref=_ref(1),
        title="T",
        body="B",
        state="open",
        labels=frozenset({"epic", "x"}),
        author="migrator",
        original_author="outsider",
        is_pull=True,
    )


def test_get_issue_with_no_body_or_original_author() -> None:
    with ForgeFake() as fake:
        fake.add_issue(1, original_author="")
        fake.issues[1]["body"] = None
        got = issues.get_issue(_c(fake), _ref(1))
    assert got.body == ""
    assert got.original_author is None
    assert got.is_pull is False


def test_the_forge_returning_the_wrong_shape_is_an_error() -> None:
    with ForgeFake() as fake:
        fake.force("GET", f"/api/v1/repos/{OWNER}/{REPO}/issues/1", 200, [1])
        with pytest.raises(ForgejoError, match="not an object") as exc:
            issues.get_issue(_c(fake), _ref(1))
        assert exc.value.path == _ref(1).slug


# A key of a row, a path into it; _MISSING deletes the last key, else it is set to the value.
_MISSING = object()


def _put(row: dict[str, Any], path: tuple[str | int, ...], value: object) -> None:
    holder: Any = row
    for key in path[:-1]:
        holder = holder[key]
    if value is _MISSING:
        del holder[path[-1]]
    else:
        holder[path[-1]] = value


_ISSUE_ROW_DAMAGE = [
    (("title",), _MISSING, "'title'"),
    (("title",), None, "null 'title'"),
    (("body",), _MISSING, "'body'"),
    (("body",), 5, "non-text 'body'"),
    (("state",), None, "null 'state'"),
    (("state",), 3, "non-text 'state'"),
    (("user",), _MISSING, "'user'"),
    (("user",), "agent", "not an object"),
    (("user", "login"), None, "null 'login'"),
    (("labels",), None, "null 'labels'"),
    (("labels",), "epic", "non-list 'labels'"),
    (("labels", 0, "name"), None, "null 'name'"),
    (("labels", 0, "id"), _MISSING, "'id'"),
    (("labels", 0, "id"), "7", "non-integer 'id'"),
    (("labels", 0), "epic", "not an object"),
]


@pytest.mark.parametrize(("path", "value", "needle"), _ISSUE_ROW_DAMAGE)
def test_get_issue_with_a_damaged_row_is_an_error_naming_the_ref_and_key(
    path: tuple[str | int, ...], value: object, needle: str
) -> None:
    with ForgeFake() as fake:
        fake.add_issue(1, labels=("epic",))
        _put(fake.issues[1], path, value)
        with pytest.raises(ForgejoError) as exc:
            issues.get_issue(_c(fake), _ref(1))
    assert needle in exc.value.message
    assert _ref(1).slug in exc.value.message


@pytest.mark.parametrize(("path", "value", "needle"), _ISSUE_ROW_DAMAGE)
def test_list_issues_with_a_damaged_row_is_an_error_naming_the_repo(
    path: tuple[str | int, ...], value: object, needle: str
) -> None:
    with ForgeFake() as fake:
        fake.add_issue(1, labels=("epic",))
        fake.add_issue(2)
        _put(fake.issues[1], path, value)
        with pytest.raises(ForgejoError) as exc:
            issues.list_issues(_c(fake), f"{OWNER}/{REPO}")
    assert needle in exc.value.message
    assert f"{OWNER}/{REPO}" in exc.value.message


def test_list_issues_with_a_null_number_is_an_error_naming_the_repo() -> None:
    with ForgeFake() as fake:
        fake.add_issue(1)
        fake.issues[1]["number"] = None
        with pytest.raises(ForgejoError, match="null 'number'") as exc:
            issues.list_issues(_c(fake), f"{OWNER}/{REPO}")
    assert f"{OWNER}/{REPO}" in exc.value.message


@pytest.mark.parametrize(
    ("path", "value", "needle"),
    [
        (("repository",), _MISSING, "'repository'"),
        (("repository",), "x", "not an object"),
        (("repository", "full_name"), _MISSING, "'full_name'"),
        (("repository", "full_name"), "norepo", "malformed 'full_name'"),
        (("number",), None, "null 'number'"),
        (("number",), "3", "non-integer 'number'"),
    ],
)
def test_dependencies_with_a_damaged_row_is_an_error_naming_the_ref(
    path: tuple[str | int, ...], value: object, needle: str
) -> None:
    with ForgeFake() as fake:
        fake.add_issue(1)
        fake.add_issue(2)
        issues.add_dependency(_c(fake), _ref(1), _ref(2))
        _put(fake.issues[2], path, value)
        with pytest.raises(ForgejoError, match=re.escape(needle)) as exc:
            issues.dependencies(_c(fake), _ref(1))
    assert _ref(1).slug in exc.value.message


def test_close_whose_blocker_row_has_no_state_is_an_error_naming_the_ref() -> None:
    with ForgeFake() as fake:
        fake.add_issue(1)
        fake.add_issue(2)
        issues.add_dependency(_c(fake), _ref(1), _ref(2))
        del fake.issues[2]["state"]
        fake.force("PATCH", f"/api/v1/repos/{OWNER}/{REPO}/issues/1", 412, {"message": "blocked"})
        with pytest.raises(ForgejoError, match="'state'") as exc:
            issues.close(_c(fake), _ref(1))
    assert not isinstance(exc.value, BlockedCloseError)
    assert _ref(1).slug in exc.value.message


@pytest.mark.parametrize(
    ("path", "value", "needle"),
    [
        (("id",), _MISSING, "'id'"),
        (("id",), None, "null 'id'"),
        (("user",), _MISSING, "'user'"),
        (("user", "login"), None, "null 'login'"),
    ],
)
def test_list_comments_with_a_damaged_row_is_an_error_naming_the_ref(
    path: tuple[str | int, ...], value: object, needle: str
) -> None:
    with ForgeFake() as fake:
        fake.add_issue(1)
        fake.add_comment(1, "mine", author="agent")
        _put(fake.comments[1][0], path, value)
        with pytest.raises(ForgejoError, match=re.escape(needle)) as exc:
            issues.list_comments(_c(fake), _ref(1))
    assert _ref(1).slug in exc.value.message


def test_list_comments_whose_count_differs_from_the_issue_is_an_error() -> None:
    with ForgeFake() as fake:
        fake.add_issue(1)
        fake.add_comment(1, "one", author="agent")
        fake.add_comment(1, "two", author="agent")
        fake.issues[1]["comments"] = 3
        message = "returned 2 comments, but the issue says it has 3"
        with pytest.raises(ForgejoError, match=message) as exc:
            issues.list_comments(_c(fake), _ref(1))
    assert exc.value.path == f"/repos/{OWNER}/{REPO}/issues/1/comments"
    assert _ref(1).slug in exc.value.message


def _reviews_path(n: int) -> str:
    return f"/api/v1/repos/{OWNER}/{REPO}/pulls/{n}/reviews"


def test_list_comments_of_a_pr_counts_its_published_reviews_in_the_count() -> None:
    with ForgeFake() as fake:
        fake.add_issue(1, pull=True)
        fake.add_comment(1, "one", author="agent")
        fake.add_comment(1, "two", author="agent")
        fake.add_review(1, state="COMMENT", body="")
        fake.add_review(1, state="APPROVED")
        assert fake.issues[1]["comments"] == 4  # two comments and two published reviews
        got = issues.list_comments(_c(fake), _ref(1))
        paths = [r[1].split("?")[0] for r in fake.calls("GET")]
    assert [c.body for c in got] == ["one", "two"]
    assert paths == [
        f"/api/v1{_path(1)}",
        _reviews_path(1),
        f"/api/v1{_path(1)}/comments",
    ]


def test_list_comments_of_a_pr_does_not_subtract_pending_or_requested_reviews() -> None:
    with ForgeFake() as fake:
        fake.add_issue(1, pull=True)
        fake.add_comment(1, "one", author="agent")
        fake.add_review(1, state="PENDING")
        fake.add_review(1, state="REQUEST_REVIEW")
        assert fake.issues[1]["comments"] == 1  # neither state has a comment row
        got = issues.list_comments(_c(fake), _ref(1))
    assert [c.body for c in got] == ["one"]


def test_list_comments_of_a_pr_reads_every_review_page() -> None:
    with ForgeFake() as fake:
        fake.add_issue(1, pull=True)
        fake.add_comment(1, "one", author="agent")
        for _ in range(51):  # past one page of the server's cap
            fake.add_review(1, state="COMMENT")
        got = issues.list_comments(_c(fake), _ref(1))
        review_reads = [r for r in fake.calls("GET") if r[1].startswith(_reviews_path(1))]
    assert [c.body for c in got] == ["one"]
    assert len(review_reads) == 2


def test_list_comments_of_a_pr_with_a_short_read_is_still_refused() -> None:
    with ForgeFake() as fake:
        fake.add_issue(1, pull=True)
        fake.add_comment(1, "one", author="agent")
        fake.add_review(1, state="APPROVED")
        fake.force("GET", f"/api/v1{_path(1)}/comments", 200, [])
        message = "returned 0 comments, but the issue says it has 2 (1 reviews of the PR subtracted"
        with pytest.raises(ForgejoError, match=re.escape(message)) as exc:
            issues.list_comments(_c(fake), _ref(1))
    assert exc.value.path == f"/repos/{OWNER}/{REPO}/issues/1/comments"
    assert _ref(1).slug in exc.value.message


def test_list_comments_of_a_pr_whose_reviews_outnumber_its_count_is_an_error() -> None:
    with ForgeFake() as fake:
        fake.add_issue(1, pull=True)
        fake.add_review(1, state="COMMENT")
        fake.issues[1]["comments"] = 0
        with pytest.raises(ForgejoError, match="fewer than the 1 reviews") as exc:
            issues.list_comments(_c(fake), _ref(1))
    assert exc.value.path == f"/repos/{OWNER}/{REPO}/issues/1"
    assert _ref(1).slug in exc.value.message


@pytest.mark.parametrize(
    ("value", "needle"),
    [
        (_MISSING, "'state'"),
        (None, "null 'state'"),
        (3, "non-text 'state'"),
    ],
)
def test_list_comments_of_a_pr_with_a_damaged_review_is_an_error(
    value: object, needle: str
) -> None:
    with ForgeFake() as fake:
        fake.add_issue(1, pull=True)
        fake.add_review(1, state="COMMENT")
        _put(fake.reviews[1][0], ("state",), value)
        with pytest.raises(ForgejoError, match=re.escape(needle)) as exc:
            issues.list_comments(_c(fake), _ref(1))
    assert _ref(1).slug in exc.value.message


def test_list_comments_of_a_pr_whose_reviews_read_is_not_a_list_is_an_error() -> None:
    with ForgeFake() as fake:
        fake.add_issue(1, pull=True)
        fake.force("GET", _reviews_path(1), 200, {"x": 1})
        with pytest.raises(ForgejoError, match="did not return a list") as exc:
            issues.list_comments(_c(fake), _ref(1))
    assert exc.value.path == f"/repos/{OWNER}/{REPO}/pulls/1/reviews"


def test_list_comments_of_an_issue_reads_no_reviews_and_keeps_its_check() -> None:
    with ForgeFake() as fake:
        fake.add_issue(1)
        fake.add_comment(1, "one", author="agent")
        fake.issues[1]["comments"] = 3
        message = "returned 1 comments, but the issue says it has 3"
        with pytest.raises(ForgejoError, match=message) as exc:
            issues.list_comments(_c(fake), _ref(1))
        paths = [r[1].split("?")[0] for r in fake.calls("GET")]
    assert "subtracted" not in exc.value.message
    assert not any("/pulls/" in p for p in paths)


def test_list_comments_whose_issue_has_no_count_is_an_error() -> None:
    with ForgeFake() as fake:
        fake.add_issue(1)
        del fake.issues[1]["comments"]
        with pytest.raises(ForgejoError, match="'comments'"):
            issues.list_comments(_c(fake), _ref(1))


def test_list_comments_reads_the_issue_then_its_comments_once() -> None:
    with ForgeFake() as fake:
        fake.add_issue(1)
        for n in range(72):
            fake.add_comment(1, f"c{n}", author="agent")
        issues.list_comments(_c(fake), _ref(1))
        paths = [r[1] for r in fake.calls("GET")]
    assert paths == [f"/api/v1{_path(1)}", f"/api/v1{_path(1)}/comments"]


def _path(n: int) -> str:
    return f"/repos/{OWNER}/{REPO}/issues/{n}"


def test_list_comments_shows_both_authors() -> None:
    with ForgeFake() as fake:
        fake.add_issue(1)
        fake.add_comment(1, "mine", author="agent")
        fake.add_comment(1, "theirs", author="migrator", original_author="outsider")
        got = issues.list_comments(_c(fake), _ref(1))
    assert [(c.body, c.author, c.original_author) for c in got] == [
        ("mine", "agent", None),
        ("theirs", "migrator", "outsider"),
    ]


def test_list_comments_reads_every_comment_in_one_unpaged_read() -> None:
    with ForgeFake() as fake:
        fake.add_issue(1)
        for n in range(72):
            fake.add_comment(1, f"c{n}", author="agent")
        got = issues.list_comments(_c(fake), _ref(1))
        queries = [r[1].partition("?")[2] for r in fake.calls("GET")]
        comment_reads = [r for r in fake.calls("GET") if r[1].endswith("/comments")]
    assert [c.body for c in got] == [f"c{n}" for n in range(72)]
    assert queries == ["", ""]  # the issue, then the comments: neither is paged
    assert len(comment_reads) == 1


def test_list_comments_that_is_not_a_list_is_an_error() -> None:
    with ForgeFake() as fake:
        fake.add_issue(1)
        fake.force("GET", f"/api/v1/repos/{OWNER}/{REPO}/issues/1/comments", 200, {"x": 1})
        with pytest.raises(ForgejoError, match="did not return a list") as exc:
            issues.list_comments(_c(fake), _ref(1))
    assert exc.value.path == f"/repos/{OWNER}/{REPO}/issues/1/comments"


def test_list_issues_reads_every_issue_and_pull_of_a_repo_open_or_closed() -> None:
    with ForgeFake() as fake:
        fake.add_issue(1, original_author="outsider")
        fake.add_issue(2, state="closed", labels=("epic",))
        fake.add_issue(3, pull=True, body="B", created_at="2026-12-10T08:00:00Z")
        fake.add_issue(4, repo="other")
        got = issues.list_issues(_c(fake), f"{OWNER}/{REPO}")
        paths = [r[1].split("?")[0] for r in fake.calls("GET")]
        assert paths == [f"/api/v1/repos/{OWNER}/{REPO}/issues"]
    assert [(i.ref, i.state, i.is_pull) for i in got] == [
        (_ref(1), "open", False),
        (_ref(2), "closed", False),
        (_ref(3), "open", True),
    ]
    assert got[0].original_author == "outsider"
    assert got[1].labels == frozenset({"epic"})
    assert (got[2].body, got[2].created_at) == ("B", "2026-12-10T08:00:00Z")


def test_list_issues_reads_every_page() -> None:
    with ForgeFake() as fake:
        for n in range(1, 52):
            fake.add_issue(n)
        got = issues.list_issues(_c(fake), f"{OWNER}/{REPO}")
    assert [i.ref.number for i in got] == list(range(1, 52))


def test_list_issues_raises_a_failed_page_naming_the_repo() -> None:
    with ForgeFake() as fake:
        fake.add_issue(1)
        fake.force("GET", f"/api/v1/repos/{OWNER}/{REPO}/issues", 500, {"message": "down"})
        with pytest.raises(ForgejoError, match=f"{OWNER}/{REPO}/issues"):
            issues.list_issues(_c(fake), f"{OWNER}/{REPO}")


def test_create_issue_with_labels_by_name() -> None:
    with ForgeFake() as fake:
        fake.add_label("bug")
        fake.add_label("x")
        ref =issues.create_issue(_c(fake), f"{OWNER}/{REPO}", "T", "B", ["bug", "x"])
        got = issues.get_issue(_c(fake), ref)
    assert ref == _ref(100)
    assert (got.title, got.body, got.labels) == ("T", "B", frozenset({"bug", "x"}))


def test_create_issue_without_labels_makes_no_label_call() -> None:
    with ForgeFake() as fake:
        issues.create_issue(_c(fake), f"{OWNER}/{REPO}", "T", "B", [])
        assert len(fake.calls()) == 1


@pytest.mark.parametrize("repo", ["", "org", "org/", "/repo", "a/b/c"])
def test_create_issue_needs_owner_slash_repo(repo: str) -> None:
    with ForgeFake() as fake, pytest.raises(ValueError, match="owner"):
        issues.create_issue(_c(fake), repo, "T", "B", [])


def test_comment_returns_its_id() -> None:
    with ForgeFake() as fake:
        fake.add_issue(1)
        comment_id = issues.comment(_c(fake), _ref(1), "hello")
        assert issues.list_comments(_c(fake), _ref(1))[0].id == comment_id


def test_comment_whose_response_has_a_null_id_is_an_error_naming_the_ref() -> None:
    with ForgeFake() as fake:
        fake.add_issue(1)
        fake.force("POST", f"/api/v1/repos/{OWNER}/{REPO}/issues/1/comments", 201, {"id": None})
        with pytest.raises(ForgejoError, match="null 'id'") as exc:
            issues.comment(_c(fake), _ref(1), "hello")
    assert _ref(1).slug in exc.value.message


def test_create_issue_whose_response_has_no_number_is_an_error_naming_the_repo() -> None:
    with ForgeFake() as fake:
        fake.force("POST", f"/api/v1/repos/{OWNER}/{REPO}/issues", 201, {"title": "T"})
        with pytest.raises(ForgejoError, match="'number'") as exc:
            issues.create_issue(_c(fake), f"{OWNER}/{REPO}", "T", "B", [])
    assert f"{OWNER}/{REPO}" in exc.value.message


def test_create_issue_whose_labelling_fails_names_the_created_issue() -> None:
    with ForgeFake() as fake:
        labels_path = f"/api/v1/repos/{OWNER}/{REPO}/issues/100/labels"
        fake.force("POST", labels_path, 422, {"message": "no such label"})
        with pytest.raises(ForgejoError) as exc:
            issues.create_issue(_c(fake), f"{OWNER}/{REPO}", "T", "B", ["nope"])
        assert len(fake.calls("POST")) == 2  # the issue, then the one label call
    assert exc.value.status == 422
    assert exc.value.method == "POST"
    assert exc.value.path == f"/repos/{OWNER}/{REPO}/issues/100/labels"
    assert exc.value.message == (
        "no such label (issue org/repo#100 was created, but labelling it failed)"
    )
    assert isinstance(exc.value.__cause__, ForgejoError)


def test_remove_label_from_a_row_whose_label_has_a_null_id_is_an_error() -> None:
    with ForgeFake() as fake:
        fake.add_issue(1, labels=("epic",))
        fake.issues[1]["labels"][0]["id"] = None
        with pytest.raises(ForgejoError, match="null 'id'") as exc:
            issues.remove_label(_c(fake), _ref(1), "epic")
    assert _ref(1).slug in exc.value.message


def test_add_and_remove_label() -> None:
    with ForgeFake() as fake:
        fake.add_issue(1, labels=("keep",))
        fake.add_label("gone")
        issues.add_labels(_c(fake), _ref(1), ["gone"])
        issues.remove_label(_c(fake), _ref(1), "gone")
        assert issues.get_issue(_c(fake), _ref(1)).labels == frozenset({"keep"})


def test_add_a_label_the_repo_lacks_is_a_422_naming_it_and_adds_nothing() -> None:
    with ForgeFake() as fake:
        fake.add_issue(1, labels=("keep",))
        with pytest.raises(ForgejoError) as exc:
            issues.add_labels(_c(fake), _ref(1), ["nope"])
        assert issues.get_issue(_c(fake), _ref(1)).labels == frozenset({"keep"})
    assert exc.value.status == 422
    assert exc.value.method == "POST"
    assert exc.value.path == f"/repos/{OWNER}/{REPO}/issues/1/labels"
    assert "'nope'" in exc.value.message
    assert "so it was not added to org/repo#1" in exc.value.message


def test_add_a_mix_names_only_the_label_the_repo_lacks() -> None:
    with ForgeFake() as fake:
        fake.add_label("known")
        fake.add_issue(1)
        with pytest.raises(ForgejoError) as exc:
            issues.add_labels(_c(fake), _ref(1), ["known", "nope"])
        assert issues.get_issue(_c(fake), _ref(1)).labels == frozenset({"known"})
    assert "'nope'" in exc.value.message
    assert "'known'" not in exc.value.message


def test_add_labels_whose_reply_is_not_a_list_is_an_error() -> None:
    with ForgeFake() as fake:
        fake.add_label("bug")
        fake.add_issue(1)
        fake.force("POST", f"/api/v1/repos/{OWNER}/{REPO}/issues/1/labels", 200, {"name": "bug"})
        with pytest.raises(ForgejoError, match="did not return a list") as exc:
            issues.add_labels(_c(fake), _ref(1), ["bug"])
    assert exc.value.status == 200


def test_create_issue_with_a_label_the_repo_lacks_names_the_created_issue() -> None:
    with ForgeFake() as fake:
        with pytest.raises(ForgejoError) as exc:
            issues.create_issue(_c(fake), f"{OWNER}/{REPO}", "T", "B", ["nope"])
    assert exc.value.status == 422
    assert "'nope'" in exc.value.message
    assert "issue org/repo#100 was created, but labelling it failed" in exc.value.message


def test_remove_label_the_issue_lacks_is_an_error() -> None:
    with ForgeFake() as fake:
        fake.add_issue(1)
        with pytest.raises(ForgejoError, match="no such label") as exc:
            issues.remove_label(_c(fake), _ref(1), "nope")
    assert exc.value.status == 404


def test_close_without_blockers() -> None:
    with ForgeFake() as fake:
        fake.add_issue(1)
        issues.close(_c(fake), _ref(1))
        assert issues.get_issue(_c(fake), _ref(1)).state == "closed"


def test_close_with_open_blocker_raises_blocked_close() -> None:
    with ForgeFake() as fake:
        fake.add_issue(1)
        fake.add_issue(2, state="open")
        fake.add_issue(3, state="closed")
        issues.add_dependency(_c(fake), _ref(1), _ref(2))
        issues.add_dependency(_c(fake), _ref(1), _ref(3))
        with pytest.raises(BlockedCloseError) as exc:
            issues.close(_c(fake), _ref(1))
        assert issues.get_issue(_c(fake), _ref(1)).state == "open"
    assert exc.value.status == 412
    assert exc.value.blockers == [_ref(2)]


def test_close_failing_for_another_reason_is_the_plain_error() -> None:
    with ForgeFake() as fake, pytest.raises(ForgejoError) as exc:
        issues.close(_c(fake), _ref(9))
    assert not isinstance(exc.value, BlockedCloseError)
    assert exc.value.status == 404


def test_add_dependency_twice_is_noop() -> None:
    with ForgeFake() as fake:
        fake.add_issue(1)
        fake.add_issue(2)
        issues.add_dependency(_c(fake), _ref(1), _ref(2))
        issues.add_dependency(_c(fake), _ref(1), _ref(2))
        assert len(fake.calls("POST")) == 1
        assert issues.dependencies(_c(fake), _ref(1)) == [_ref(2)]
        assert issues.blocks(_c(fake), _ref(2)) == [_ref(1)]
        assert fake.calls("POST")[0][3] == {"index": 2, "owner": OWNER, "repo": REPO}


def test_remove_dependency() -> None:
    with ForgeFake() as fake:
        fake.add_issue(1)
        fake.add_issue(2)
        issues.add_dependency(_c(fake), _ref(1), _ref(2))
        issues.remove_dependency(_c(fake), _ref(1), _ref(2))
        assert issues.dependencies(_c(fake), _ref(1)) == []


def _list_query(fake: ForgeFake) -> str:
    """The query of the first list read, without the paging the client adds."""
    first = fake.calls("GET")[0][1]
    return first.partition("?")[2].replace("&page=1&limit=50", "")


def _list_query_all(fake: ForgeFake) -> str:
    return "&".join(r[1].partition("?")[2] for r in fake.calls("GET"))


def test_list_issues_with_no_filters_asks_for_every_state_and_kind() -> None:
    with ForgeFake() as fake:
        fake.add_issue(1)
        fake.add_issue(2, state="closed")
        fake.add_issue(3, pull=True)
        got = issues.list_issues(_c(fake), f"{OWNER}/{REPO}")
    assert _list_query(fake) == "state=all"
    assert [i.ref.number for i in got] == [1, 2, 3]


@pytest.mark.parametrize(
    ("state", "numbers"),
    [("open", [1, 3]), ("closed", [2]), ("all", [1, 2, 3])],
)
def test_list_issues_filters_by_state(state: str, numbers: list[int]) -> None:
    with ForgeFake() as fake:
        fake.add_issue(1)
        fake.add_issue(2, state="closed")
        fake.add_issue(3, pull=True)
        got = issues.list_issues(_c(fake), f"{OWNER}/{REPO}", state=state)
    assert [i.ref.number for i in got] == numbers


@pytest.mark.parametrize(("kind", "numbers"), [("issues", [1, 2]), ("pulls", [3])])
def test_list_issues_filters_by_kind(kind: str, numbers: list[int]) -> None:
    with ForgeFake() as fake:
        fake.add_issue(1)
        fake.add_issue(2, state="closed")
        fake.add_issue(3, pull=True)
        got = issues.list_issues(_c(fake), f"{OWNER}/{REPO}", kind=kind)
    assert [i.ref.number for i in got] == numbers
    assert _list_query(fake) == f"state=all&type={kind}"


def test_list_issues_filters_by_every_label_named() -> None:
    with ForgeFake() as fake:
        fake.add_issue(1, labels=("epic", "x"))
        fake.add_issue(2, labels=("epic",))
        fake.add_issue(3, labels=("x",))
        both = issues.list_issues(_c(fake), f"{OWNER}/{REPO}", labels=("epic", "x"))
        one = issues.list_issues(_c(fake), f"{OWNER}/{REPO}", labels=("epic",))
    assert [i.ref.number for i in both] == [1]
    assert [i.ref.number for i in one] == [1, 2]
    assert "labels=epic%2Cx" in _list_query_all(fake)


def test_list_issues_searches_title_and_body_case_insensitively() -> None:
    with ForgeFake() as fake:
        fake.add_issue(1, title="Fix the Foo parser")
        fake.add_issue(2, title="Other", body="mentions FOO bar")
        fake.add_issue(3, title="Unrelated", body="nothing")
        by_title = issues.list_issues(_c(fake), f"{OWNER}/{REPO}", query="foo PARSER")
        by_body = issues.list_issues(_c(fake), f"{OWNER}/{REPO}", query="bar")
        none = issues.list_issues(_c(fake), f"{OWNER}/{REPO}", query="absent")
    assert [i.ref.number for i in by_title] == [1]
    assert [i.ref.number for i in by_body] == [2]
    assert none == []


def test_list_issues_url_encodes_the_search_text() -> None:
    with ForgeFake() as fake:
        fake.add_issue(1, title="two words here")
        fake.add_issue(2, title="twowords")
        none = issues.list_issues(_c(fake), f"{OWNER}/{REPO}", query="two words & more=x")
        got = issues.list_issues(_c(fake), f"{OWNER}/{REPO}", query="two words")
    assert none == []
    assert [i.ref.number for i in got] == [1]
    assert "q=two+words" in _list_query_all(fake)


def test_list_issues_combines_the_filters() -> None:
    with ForgeFake() as fake:
        fake.add_issue(1, title="target", labels=("epic",), state="closed")
        fake.add_issue(2, title="target", labels=("epic",))
        fake.add_issue(3, title="target", pull=True, labels=("epic",))
        got = issues.list_issues(
            _c(fake),
            f"{OWNER}/{REPO}",
            state="open",
            labels=("epic",),
            query="target",
            kind="issues",
        )
    assert [i.ref.number for i in got] == [2]


@pytest.mark.parametrize("state", ["", "OPEN", "merged", "all "])
def test_list_issues_with_an_unknown_state_is_a_value_error(state: str) -> None:
    with ForgeFake() as fake, pytest.raises(ValueError, match="state"):
        issues.list_issues(_c(fake), f"{OWNER}/{REPO}", state=state)
    assert fake.calls() == []


@pytest.mark.parametrize("kind", ["", "pull", "Pulls", "issue"])
def test_list_issues_with_an_unknown_kind_is_a_value_error(kind: str) -> None:
    with ForgeFake() as fake, pytest.raises(ValueError, match="kind"):
        issues.list_issues(_c(fake), f"{OWNER}/{REPO}", kind=kind)
    assert fake.calls() == []


def test_list_issues_with_a_comma_in_a_label_is_a_value_error() -> None:
    with ForgeFake() as fake, pytest.raises(ValueError, match="comma"):
        issues.list_issues(_c(fake), f"{OWNER}/{REPO}", labels=("a,b",))
    assert fake.calls() == []


def test_list_issues_with_an_empty_query_sends_no_search() -> None:
    with ForgeFake() as fake:
        fake.add_issue(1)
        got = issues.list_issues(_c(fake), f"{OWNER}/{REPO}", query="")
    assert [i.ref.number for i in got] == [1]
    assert _list_query(fake) == "state=all"


def test_edit_body_replaces_the_body_with_one_patch() -> None:
    with ForgeFake() as fake:
        fake.add_issue(1, body="old", labels=("keep",))
        issues.edit_body(_c(fake), _ref(1), "new\r\nbody\n")
        assert fake.issues[1]["body"] == "new\r\nbody\n"
        assert issues.get_issue(_c(fake), _ref(1)).labels == frozenset({"keep"})
        patches = fake.calls("PATCH")
    assert patches == [("PATCH", f"/api/v1{_path(1)}", "token tok", {"body": "new\r\nbody\n"})]


def test_edit_body_of_a_missing_issue_is_an_error_naming_the_path() -> None:
    with ForgeFake() as fake, pytest.raises(ForgejoError) as exc:
        issues.edit_body(_c(fake), _ref(9), "x")
    assert exc.value.status == 404
    assert exc.value.path == _path(9)


def test_reopen_sets_the_state_open() -> None:
    with ForgeFake() as fake:
        fake.add_issue(1, state="closed")
        issues.reopen(_c(fake), _ref(1))
        assert issues.get_issue(_c(fake), _ref(1)).state == "open"
    assert [r[3] for r in fake.calls("PATCH")] == [{"state": "open"}]


def test_ensure_label_creates_a_missing_label_once() -> None:
    with ForgeFake() as fake:
        created = issues.ensure_label(
            _c(fake), f"{OWNER}/{REPO}", "epic", color="#00ff00", description="an epic"
        )
        again = issues.ensure_label(_c(fake), f"{OWNER}/{REPO}", "epic")
        posts = fake.calls("POST")
    assert (created, again) == (True, False)
    assert len(posts) == 1
    assert posts[0][1] == f"/api/v1/repos/{OWNER}/{REPO}/labels"
    assert posts[0][3] == {"name": "epic", "color": "#00ff00", "description": "an epic"}


def test_ensure_label_default_colour_and_description() -> None:
    with ForgeFake() as fake:
        assert issues.ensure_label(_c(fake), f"{OWNER}/{REPO}", "bug") is True
    assert fake.calls("POST")[0][3] == {"name": "bug", "color": "#ededed", "description": ""}


def test_ensure_label_that_exists_makes_no_create_request() -> None:
    with ForgeFake() as fake:
        fake.add_issue(1, labels=("epic",))
        assert issues.ensure_label(_c(fake), f"{OWNER}/{REPO}", "epic") is False
    assert fake.calls("POST") == []


def test_ensure_label_matches_the_name_exactly() -> None:
    with ForgeFake() as fake:
        fake.add_issue(1, labels=("epic",))
        assert issues.ensure_label(_c(fake), f"{OWNER}/{REPO}", "Epic") is True
        assert issues.ensure_label(_c(fake), f"{OWNER}/{REPO}", "epi") is True
    assert len(fake.calls("POST")) == 2


def test_ensure_label_reads_every_page_of_labels() -> None:
    with ForgeFake() as fake:
        for n in range(1, 61):
            fake.add_issue(n, labels=(f"label-{n}",))
        assert issues.ensure_label(_c(fake), f"{OWNER}/{REPO}", "label-60") is False
    label_reads = [r for r in fake.calls("GET") if r[1].partition("?")[0].endswith("/labels")]
    assert len(label_reads) == 2  # 60 labels in two pages of 50 and 10, the count reached
