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
        ref = issues.create_issue(_c(fake), f"{OWNER}/{REPO}", "T", "B", ["bug", "x"])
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
        issues.add_labels(_c(fake), _ref(1), ["gone"])
        issues.remove_label(_c(fake), _ref(1), "gone")
        assert issues.get_issue(_c(fake), _ref(1)).labels == frozenset({"keep"})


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
