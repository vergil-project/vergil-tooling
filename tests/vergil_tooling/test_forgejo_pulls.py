from __future__ import annotations

import re
from typing import TYPE_CHECKING

import pytest

from tests.vergil_tooling.forgejo_fake import OWNER, REPO, ForgeFake
from vergil_tooling.lib.forgejo import pulls
from vergil_tooling.lib.forgejo.client import ForgejoClient, ForgejoError

if TYPE_CHECKING:
    from collections.abc import Iterator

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
