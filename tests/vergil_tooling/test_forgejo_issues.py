from __future__ import annotations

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
        fake.force("GET", f"/api/v1/repos/{OWNER}/{REPO}/issues/1/dependencies", 200, [1])
        with pytest.raises(TypeError, match="not an object"):
            issues.get_issue(_c(fake), _ref(1))
        with pytest.raises(TypeError, match="not an object"):
            issues.dependencies(_c(fake), _ref(1))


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
    assert [c.body for c in got] == [f"c{n}" for n in range(72)]
    assert queries == [""]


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
