"""Tests for ``post_forge_comment_once``: a forge comment is posted once, and a failed post settles.

The fake forge is served over local HTTP and the trust layer reads its comments by login, as on
a forge clone. A POST that lands but whose reply is lost, or that is refused, is settled by the
same re-reads GitHub's post uses.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.vergil_tooling import forge_epic_world
from tests.vergil_tooling.forgejo_fake import OWNER, REPO, ForgeFake
from vergil_tooling.lib.forgejo import issues as forge_issues
from vergil_tooling.lib.forgejo.client import ForgeCredentialError, ForgejoClient, ForgejoError
from vergil_tooling.lib.rulings import comments, post
from vergil_tooling.lib.rulings.post import (
    REREAD_DELAY,
    REREADS,
    PostNotLanded,
    PostOutcomeUnknown,
    post_forge_comment_once,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from vergil_tooling.lib.issue_ref import IssueRef

AUTHORS = forge_epic_world.AUTHORS
REPO_SLUG = forge_epic_world.REPO_SLUG
AT = forge_epic_world.AT
HUMAN = "human"
PATH = f"/api/v1/repos/{OWNER}/{REPO}/issues/12/comments"


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The re-read delays a test takes, recorded instead of waited."""
    taken: list[float] = []
    monkeypatch.setattr("vergil_tooling.lib.rulings.post.time.sleep", taken.append)
    return taken


@pytest.fixture
def _world(monkeypatch: pytest.MonkeyPatch) -> Iterator[ForgeFake]:
    yield from forge_epic_world.wired_forge(monkeypatch)


@pytest.fixture
def forge(_world: ForgeFake, monkeypatch: pytest.MonkeyPatch) -> ForgeFake:
    """The fake forge, with issue 12 open, and the forge reads and the POST pointed at it."""
    _world.add_issue(12, created_at=AT)
    _world.login = HUMAN  # the forge credential posts as the human, so the landed comment is theirs
    monkeypatch.setattr(post, "forge_client", lambda: ForgejoClient(_world.origin, "token-value"))
    return _world


def _post(body: str = "B") -> int:
    return post_forge_comment_once(REPO_SLUG, 12, body, author=HUMAN, authors=AUTHORS)


def test_posts_once_and_returns_the_new_id(forge: ForgeFake, sleeps: list[float]) -> None:
    assert _post() == 1
    posts = forge.calls("POST")
    assert [(path, auth, body) for _, path, auth, body in posts] == [
        (PATH, "token token-value", {"body": "B"})
    ]
    assert sleeps == []


def test_a_refused_post_is_never_retried_and_a_comment_that_did_not_land_is_refused(
    forge: ForgeFake, sleeps: list[float]
) -> None:
    forge.force("POST", PATH, 500, {"message": "boom"})
    with pytest.raises(PostNotLanded, match=r"did not land on org/repo#12; nothing more"):
        _post()
    assert len(forge.calls("POST")) == 1
    assert sleeps == [REREAD_DELAY] * REREADS


def test_a_post_that_landed_but_whose_reply_was_lost_returns_the_landed_comment(
    forge: ForgeFake, sleeps: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    real_comment = forge_issues.comment

    def lands_but_the_reply_is_lost(client: ForgejoClient, ref: IssueRef, body: str) -> int:
        real_comment(client, ref, body)
        raise ForgejoError(0, "POST", PATH, "request failed: timed out")

    monkeypatch.setattr(forge_issues, "comment", lands_but_the_reply_is_lost)
    assert _post() == 1
    assert len(forge.calls("POST")) == 1
    assert sleeps == [REREAD_DELAY]


def test_a_reply_with_no_comment_id_is_not_taken_as_landed(
    forge: ForgeFake, sleeps: list[float]
) -> None:
    forge.force("POST", PATH, 201, {})
    with pytest.raises(PostNotLanded):
        _post()
    assert len(forge.calls("POST")) == 1


def test_a_post_whose_outcome_cannot_be_read_back_is_outcome_unknown(
    forge: ForgeFake, sleeps: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    real_comment = forge_issues.comment

    def lands_and_the_stream_is_unreadable(client: ForgejoClient, ref: IssueRef, body: str) -> int:
        real_comment(client, ref, body)
        forge.force("GET", PATH, 500, {"message": "boom"})
        raise ForgejoError(0, "POST", PATH, "request failed: timed out")

    monkeypatch.setattr(forge_issues, "comment", lands_and_the_stream_is_unreadable)
    with pytest.raises(PostOutcomeUnknown, match="every re-read failed") as exc:
        _post()
    assert len(exc.value.errors) == REREADS
    assert len(forge.calls("POST")) == 1
    assert sleeps == [REREAD_DELAY] * REREADS


def test_a_missing_forge_credential_sends_nothing(
    forge: ForgeFake, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_token() -> ForgejoClient:
        raise ForgeCredentialError("the human forge token is unreadable")

    monkeypatch.setattr(post, "forge_client", no_token)
    with pytest.raises(ForgeCredentialError):
        _post()
    assert forge.calls("POST") == []


@pytest.mark.parametrize("repo", ["nope", "/repo", "org/", "org/a/b"])
def test_a_repo_that_is_not_owner_slash_repo_is_refused_before_any_read(
    repo: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_read(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("a bad repo must be refused before the stream is read")

    monkeypatch.setattr(comments, "read_stream", no_read)
    with pytest.raises(ValueError, match="must be <owner>/<repo>"):
        post_forge_comment_once(repo, 12, "B", author=HUMAN)
