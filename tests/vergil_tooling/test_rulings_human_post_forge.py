"""Tests for ``human_post.require_forge_login``: the forge credential posts as the human."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.vergil_tooling.forgejo_fake import ForgeFake
from vergil_tooling.lib.forgejo.client import ForgeCredentialError, ForgejoClient, ForgejoError
from vergil_tooling.lib.rulings import RulingError, human_post

if TYPE_CHECKING:
    from collections.abc import Iterator

HUMAN = "human"
PROG = "vrg-test-command"


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[ForgeFake]:
    with ForgeFake() as forge:
        monkeypatch.setattr(human_post, "forge_client", lambda: ForgejoClient(forge.origin, "t"))
        yield forge


def test_passes_when_the_forge_credential_posts_as_the_human(fake: ForgeFake) -> None:
    fake.login = HUMAN
    human_post.require_forge_login(HUMAN, PROG)
    assert fake.calls("GET")[-1][1] == "/api/v1/user"


def test_refuses_a_credential_that_posts_as_another_login_and_names_no_login(
    fake: ForgeFake,
) -> None:
    fake.login = "zz-agent-login"
    with pytest.raises(RulingError) as exc:
        human_post.require_forge_login(HUMAN, PROG)
    assert "other than the human login human" in str(exc.value)
    assert f"run {PROG} in the human's own shell" in str(exc.value)
    assert "zz-agent-login" not in str(exc.value)


def test_refuses_when_the_user_read_fails(fake: ForgeFake) -> None:
    fake.force("GET", "/api/v1/user", 500, {"message": "boom"})
    with pytest.raises(RulingError, match="GET /user on the forge failed") as exc:
        human_post.require_forge_login(HUMAN, PROG)
    assert isinstance(exc.value.__cause__, ForgejoError)


def test_refuses_when_the_forge_credential_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_token() -> ForgejoClient:
        raise ForgeCredentialError("the human forge token /home/x/forge-human-token is unreadable")

    monkeypatch.setattr(human_post, "forge_client", no_token)
    with pytest.raises(RulingError, match="cannot read the login these credentials post as"):
        human_post.require_forge_login(HUMAN, PROG)
