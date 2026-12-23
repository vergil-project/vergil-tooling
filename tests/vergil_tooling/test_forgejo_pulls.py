from __future__ import annotations

import re
from typing import TYPE_CHECKING

import pytest

from tests.vergil_tooling.forgejo_fake import OWNER, REPO, ForgeFake
from vergil_tooling.lib.forgejo import pulls
from vergil_tooling.lib.forgejo.client import ForgejoClient, ForgejoError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from typing import Any

_SLUG = f"{OWNER}/{REPO}"


@pytest.fixture
def fake() -> Iterator[ForgeFake]:
    with ForgeFake() as f:
        yield f


def test_create_pull_posts_head_base_title_body_and_returns_number(fake: ForgeFake) -> None:
    c = ForgejoClient(fake.origin, "tok")
    number = pulls.create_pull(c, _SLUG, "feature/1-a", "develop", "T", "B")
    assert number == 100
    assert fake.calls("POST") == [
        (
            "POST",
            f"/api/v1/repos/{_SLUG}/pulls",
            "token tok",
            {"head": "feature/1-a", "base": "develop", "title": "T", "body": "B"},
        )
    ]


def test_create_pull_error_is_raised(fake: ForgeFake) -> None:
    fake.force("POST", f"/api/v1/repos/{_SLUG}/pulls", 409, {"message": "pull request exists"})
    with pytest.raises(ForgejoError, match="pull request exists"):
        pulls.create_pull(ForgejoClient(fake.origin, "t"), _SLUG, "h", "develop", "T", "B")


def test_create_pull_rejects_a_response_without_a_number(fake: ForgeFake) -> None:
    fake.force("POST", f"/api/v1/repos/{_SLUG}/pulls", 201, {"title": "x"})
    with pytest.raises(ForgejoError, match="'number'") as exc:
        pulls.create_pull(ForgejoClient(fake.origin, "t"), _SLUG, "h", "develop", "T", "B")
    assert _SLUG in exc.value.message


def test_create_pull_rejects_a_response_that_is_not_an_object(fake: ForgeFake) -> None:
    fake.force("POST", f"/api/v1/repos/{_SLUG}/pulls", 201, [1])
    with pytest.raises(ForgejoError, match="not an object"):
        pulls.create_pull(ForgejoClient(fake.origin, "t"), _SLUG, "h", "develop", "T", "B")


def test_pull_url_is_under_the_forge_origin(fake: ForgeFake) -> None:
    c = ForgejoClient(fake.origin, "t")
    assert pulls.pull_url(c, _SLUG, 7) == f"{fake.origin}{_SLUG}/pulls/7"


def test_open_pulls_returns_only_open_pulls_into_the_base(fake: ForgeFake) -> None:
    fake.add_pull(1, head="feature/1-a")
    fake.add_pull(2, head="feature/2-b", base="main")
    fake.add_pull(3, head="feature/3-c", state="closed")
    found = pulls.open_pulls(ForgejoClient(fake.origin, "t"), _SLUG, base="develop")
    assert found == [
        pulls.OpenPull(
            number=1, url=f"{fake.origin}{_SLUG}/pulls/1", head="feature/1-a", base="develop"
        )
    ]


def test_open_pulls_reads_every_page(fake: ForgeFake) -> None:
    for n in range(1, 61):
        fake.add_pull(n, head=f"feature/{n}-x")
    found = pulls.open_pulls(ForgejoClient(fake.origin, "t"), _SLUG, base="develop")
    assert len(found) == 60  # noqa: PLR2004


def test_open_pulls_rejects_a_row_without_a_head(fake: ForgeFake) -> None:
    fake.add_pull(1, head="feature/1-a")
    del fake.pulls[1]["head"]
    with pytest.raises(ForgejoError, match="'head'") as exc:
        pulls.open_pulls(ForgejoClient(fake.origin, "t"), _SLUG, base="develop")
    assert _SLUG in exc.value.message


@pytest.mark.parametrize(
    ("row_key", "value", "needle"),
    [
        ("base", None, "null 'base'"),
        ("number", None, "null 'number'"),
        ("head", "feature/1-a", "not an object"),
    ],
)
def test_open_pulls_rejects_a_damaged_row_naming_the_repo(
    fake: ForgeFake, row_key: str, value: object, needle: str
) -> None:
    fake.add_pull(1, head="feature/1-a")
    fake.pulls[1][row_key] = value
    with pytest.raises(ForgejoError, match=re.escape(needle)) as exc:
        pulls.open_pulls(ForgejoClient(fake.origin, "t"), _SLUG, base="develop")
    assert _SLUG in exc.value.message


def test_open_pulls_falls_back_to_a_url_under_the_origin(fake: ForgeFake) -> None:
    fake.add_pull(1, head="feature/1-a")
    del fake.pulls[1]["html_url"]
    found = pulls.open_pulls(ForgejoClient(fake.origin, "t"), _SLUG, base="develop")
    assert found[0].url == f"{fake.origin}{_SLUG}/pulls/1"


# -- get_pull -----------------------------------------------------------------

_SHA = "a" * 40
_MERGE = "b" * 40


def test_get_pull_reads_state_merge_and_head_commit(fake: ForgeFake) -> None:
    fake.add_pull(7, head="feature/7-a", head_sha=_SHA, author="human", title="T")
    got = pulls.get_pull(ForgejoClient(fake.origin, "tok"), _SLUG, 7)
    assert got == pulls.Pull(
        number=7,
        url=f"{fake.origin}{OWNER}/{REPO}/pulls/7",
        title="T",
        head="feature/7-a",
        head_sha=_SHA,
        base="develop",
        state="open",
        merged=False,
        merge_sha=None,
        author="human",
        created_at="2026-01-01T00:00:00Z",
        same_repo=True,
    )
    assert got.status == "open"
    assert fake.calls("GET")[0][1] == f"/api/v1/repos/{_SLUG}/pulls/7"
    assert fake.calls("GET")[0][2] == "token tok"


def test_get_pull_of_a_merged_pr_is_merged_with_its_merge_commit(fake: ForgeFake) -> None:
    fake.add_pull(8, head="feature/8-a")
    fake.merge_pull(8, merge_sha=_MERGE)
    got = pulls.get_pull(ForgejoClient(fake.origin, "t"), _SLUG, 8)
    assert (got.state, got.merged, got.merge_sha, got.status) == (
        "closed",
        True,
        _MERGE,
        "merged",
    )


def test_get_pull_of_a_closed_pr_is_closed_without_a_merge(fake: ForgeFake) -> None:
    fake.add_pull(9, head="feature/9-a")
    fake.close_pull(9)
    got = pulls.get_pull(ForgejoClient(fake.origin, "t"), _SLUG, 9)
    assert (got.merged, got.merge_sha, got.status) == (False, None, "closed")


def test_get_pull_of_a_fork_is_not_same_repo(fake: ForgeFake) -> None:
    fake.add_pull(10, head="feature/10-a", same_repo=False)
    assert pulls.get_pull(ForgejoClient(fake.origin, "t"), _SLUG, 10).same_repo is False


def test_get_pull_with_a_null_head_repo_is_not_same_repo(fake: ForgeFake) -> None:
    fake.add_pull(11, head="feature/11-a")
    fake.pulls[11]["head"]["repo"] = None
    assert pulls.get_pull(ForgejoClient(fake.origin, "t"), _SLUG, 11).same_repo is False


def test_get_pull_serves_its_body(fake: ForgeFake) -> None:
    fake.add_pull(12, head="feature/12-a", body="Closes #12\n")
    assert pulls.get_pull(ForgejoClient(fake.origin, "t"), _SLUG, 12).body == "Closes #12\n"


def test_get_pull_with_a_null_body_has_an_empty_body(fake: ForgeFake) -> None:
    fake.add_pull(13, head="feature/13-a")
    fake.pulls[13]["body"] = None
    assert pulls.get_pull(ForgejoClient(fake.origin, "t"), _SLUG, 13).body == ""


def test_get_pull_of_an_unknown_number_is_the_forge_404(fake: ForgeFake) -> None:
    with pytest.raises(ForgejoError) as exc:
        pulls.get_pull(ForgejoClient(fake.origin, "t"), _SLUG, 99)
    assert exc.value.status == 404  # noqa: PLR2004


_RESHAPED: list[tuple[Callable[[dict[str, Any]], None], str]] = [
    (lambda r: r.__setitem__("merged", "yes"), "non-boolean 'merged'"),
    (lambda r: r.__setitem__("state", "weird"), "unknown state 'weird'"),
    (lambda r: r.__setitem__("merge_commit_sha", 5), "non-text merge sha"),
    (lambda r: r.__setitem__("user", None), "null 'user'"),
    (lambda r: r.__setitem__("created_at", 3), "non-text 'created_at'"),
    (lambda r: r.__setitem__("head", "feature/1-a"), "not an object"),
    (lambda r: r["head"].__setitem__("repo", "x"), "not an object"),
    (lambda r: r["head"].__setitem__("repo", {}), "'full_name'"),
    (lambda r: r["head"].__setitem__("sha", None), "null 'sha'"),
    (lambda r: r["base"].__setitem__("repo", None), "null 'repo'"),
    (lambda r: r.__delitem__("html_url"), "'html_url'"),
    (lambda r: r.__setitem__("body", 4), "non-text 'body'"),
    (lambda r: r.__delitem__("body"), "'body'"),
]


@pytest.mark.parametrize(("mutate", "needle"), _RESHAPED)
def test_get_pull_rejects_a_reshaped_row_naming_the_repo(
    fake: ForgeFake, mutate: Callable[[dict[str, Any]], None], needle: str
) -> None:
    fake.add_pull(1, head="feature/1-a")
    mutate(fake.pulls[1])
    with pytest.raises(ForgejoError, match=re.escape(needle)) as exc:
        pulls.get_pull(ForgejoClient(fake.origin, "t"), _SLUG, 1)
    assert _SLUG in exc.value.message


def test_pull_status_rejects_a_state_the_forge_never_reports() -> None:
    pull = pulls.Pull(
        number=3,
        url="u",
        title="t",
        head="h",
        head_sha=_SHA,
        base="develop",
        state="weird",
        merged=False,
        merge_sha=None,
        author="a",
        created_at="c",
        same_repo=True,
    )
    with pytest.raises(ForgejoError, match="unknown state 'weird'"):
        _ = pull.status


# -- pulls_for_branch ---------------------------------------------------------


def test_pulls_for_branch_keeps_the_prs_whose_head_is_the_branch(fake: ForgeFake) -> None:
    fake.add_pull(1, head="feature/1-a")
    fake.add_pull(2, head="feature/1-a")
    fake.merge_pull(2)
    fake.add_pull(3, head="feature/1-a")
    fake.close_pull(3)
    fake.add_pull(4, head="feature/4-b")
    c = ForgejoClient(fake.origin, "t")
    assert [p.number for p in pulls.pulls_for_branch(c, _SLUG, "feature/1-a", state="open")] == [1]
    listed = pulls.pulls_for_branch(c, _SLUG, "feature/1-a", state="all")
    assert [(p.number, p.status) for p in listed] == [(1, "open"), (2, "merged"), (3, "closed")]
    assert fake.calls("GET")[0][1] == f"/api/v1/repos/{_SLUG}/pulls?state=open&page=1&limit=50"


def test_pulls_for_branch_misses_a_pr_whose_head_branch_is_gone(fake: ForgeFake) -> None:
    # Once the head branch is gone the forge reports refs/pull/<N>/head: a branch lookup misses it.
    fake.add_pull(5, head="refs/pull/5/head", state="closed")
    c = ForgejoClient(fake.origin, "t")
    assert pulls.pulls_for_branch(c, _SLUG, "feature/5-a", state="all") == []


# -- wait_for_merge -----------------------------------------------------------


class _Clock:
    """A fake clock: :meth:`sleep` advances :meth:`monotonic` and records each sleep."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def _await(
    fake: ForgeFake, clock: _Clock, *, timeout: float = 3600.0, interval: float = 30.0
) -> pulls.Pull:
    return pulls.wait_for_merge(
        ForgejoClient(fake.origin, "t"),
        _SLUG,
        1,
        timeout=timeout,
        interval=interval,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    )


def test_wait_for_merge_returns_at_once_when_the_pr_is_not_open(fake: ForgeFake) -> None:
    fake.add_pull(1, head="feature/1-a")
    fake.merge_pull(1)
    clock = _Clock()
    got = _await(fake, clock)
    assert got.status == "merged"
    assert clock.sleeps == []


def test_wait_for_merge_polls_until_the_human_merges(fake: ForgeFake) -> None:
    fake.add_pull(1, head="feature/1-a")
    clock = _Clock()

    def sleep(seconds: float) -> None:
        clock.sleep(seconds)
        if len(clock.sleeps) == 2:  # noqa: PLR2004 - the human merges on the second wait
            fake.merge_pull(1)

    got = pulls.wait_for_merge(
        ForgejoClient(fake.origin, "t"),
        _SLUG,
        1,
        timeout=3600.0,
        interval=30.0,
        sleep=sleep,
        monotonic=clock.monotonic,
    )
    assert got.status == "merged"
    assert clock.sleeps == [30.0, 30.0]
    assert len(fake.calls("GET")) == 3  # noqa: PLR2004 - one read, two waits, one read per wait


def test_wait_for_merge_returns_a_pr_closed_without_a_merge(fake: ForgeFake) -> None:
    fake.add_pull(1, head="feature/1-a")
    fake.close_pull(1)
    assert _await(fake, _Clock()).status == "closed"


def test_wait_for_merge_times_out_with_the_last_read_still_open(fake: ForgeFake) -> None:
    fake.add_pull(1, head="feature/1-a")
    clock = _Clock()
    with pytest.raises(pulls.PullAwaitTimeout) as exc:
        _await(fake, clock, timeout=70.0, interval=30.0)
    assert exc.value.pull.number == 1
    assert exc.value.pull.status == "open"
    assert str(exc.value) == "pull request 1 is still open"
    # Each wait is capped at the deadline, so the last read is at the 70 seconds.
    assert clock.sleeps == [30.0, 30.0, 10.0]
    assert clock.now == 70.0  # noqa: PLR2004


def test_wait_for_merge_propagates_a_forge_error_without_retrying(fake: ForgeFake) -> None:
    fake.force("GET", f"/api/v1/repos/{_SLUG}/pulls/1", 500, {"message": "boom"})
    clock = _Clock()
    with pytest.raises(ForgejoError, match="boom"):
        _await(fake, clock)
    assert clock.sleeps == []
    assert len(fake.calls("GET")) == 1
