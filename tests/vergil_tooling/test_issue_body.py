"""Tests for vergil_tooling.lib.issue_body's write and comment, forge clone and GitHub clone."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest

from tests.vergil_tooling.forgejo_fake import OWNER, REPO, ForgeFake
from vergil_tooling.lib import forge_access, github, issue_body
from vergil_tooling.lib.forgejo.client import ForgeCredentialError, ForgejoClient, ForgejoError

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture()
def fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[ForgeFake]:
    """The fake forge, with this clone made a forge clone and the client pointed at the fake."""
    with ForgeFake() as f:
        monkeypatch.setattr(forge_access, "forge_remote", lambda _root, **_kw: True)
        monkeypatch.setattr(issue_body, "forge_client", lambda: ForgejoClient(f.origin, "t"))
        yield f


@pytest.fixture()
def github_write(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """This clone is a GitHub clone: the write goes to GitHub, and the forge is never asked."""
    monkeypatch.setattr(forge_access, "forge_remote", lambda _root, **_kw: False)
    monkeypatch.setattr(
        issue_body,
        "forge_client",
        MagicMock(side_effect=AssertionError("a GitHub clone must not build a forge client")),
    )
    write = MagicMock()
    monkeypatch.setattr(github, "write_json", write)
    return write


def test_write_body_in_a_forge_clone_edits_the_forge_issue(fake: ForgeFake) -> None:
    fake.add_issue(7, body="old")
    issue_body.write_body(OWNER, REPO, 7, "new\r\nbody\n")
    assert fake.issues[7]["body"] == "new\r\nbody\n"
    assert len(fake.calls("PATCH")) == 1


def test_write_body_in_a_forge_clone_is_never_retried(fake: ForgeFake) -> None:
    fake.add_issue(7, body="old")
    fake.force("PATCH", f"/api/v1/repos/{OWNER}/{REPO}/issues/7", 500, {"message": "down"})
    with pytest.raises(ForgejoError, match="500"):
        issue_body.write_body(OWNER, REPO, 7, "new")
    assert len(fake.calls("PATCH")) == 1


def test_write_errors_name_the_github_error_and_the_forge_errors() -> None:
    assert (ForgejoError, ForgeCredentialError) == issue_body.FORGE_WRITE_ERRORS
    assert (github.GitHubAPIError, ForgejoError, ForgeCredentialError) == issue_body.WRITE_ERRORS
    # A missing GitHub token is a GitHubAPIError, so a caller re-raises it before the catch.
    assert issubclass(github.MissingGitHubTokenError, issue_body.WRITE_ERRORS)


def test_post_comment_in_a_forge_clone_posts_on_the_forge(fake: ForgeFake) -> None:
    fake.add_issue(7)
    issue_body.post_comment(OWNER, REPO, 7, "recorded")
    assert [cm["body"] for cm in fake.comments[7]] == ["recorded"]


def test_post_comment_in_a_forge_clone_is_never_retried(fake: ForgeFake) -> None:
    fake.add_issue(7)
    fake.force("POST", f"/api/v1/repos/{OWNER}/{REPO}/issues/7/comments", 500, {"message": "x"})
    with pytest.raises(ForgejoError, match="500"):
        issue_body.post_comment(OWNER, REPO, 7, "recorded")
    assert len(fake.calls("POST")) == 1


def test_the_forge_test_runs_in_the_current_directory(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Path] = []

    def remote(root: Path, **_kw: object) -> bool:
        seen.append(root)
        return False

    monkeypatch.setattr(forge_access, "forge_remote", remote)
    write = MagicMock()
    monkeypatch.setattr(github, "write_json", write)
    issue_body.write_body(OWNER, REPO, 7, "x")
    assert seen == [Path.cwd()]


def test_write_body_in_a_github_clone_patches_github(github_write: MagicMock) -> None:
    issue_body.write_body("o", ".github", 7, "body")
    github_write.assert_called_once_with("PATCH", "repos/o/.github/issues/7", {"body": "body"})


def test_post_comment_in_a_github_clone_posts_once_to_github(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(forge_access, "forge_remote", lambda _root, **_kw: False)
    monkeypatch.setattr(
        issue_body,
        "forge_client",
        MagicMock(side_effect=AssertionError("a GitHub clone must not build a forge client")),
    )
    post = MagicMock(return_value={"id": 1})
    monkeypatch.setattr(github, "post_json_once", post)
    issue_body.post_comment("o", ".github", 7, "text")
    post.assert_called_once_with("repos/o/.github/issues/7/comments", {"body": "text"})
