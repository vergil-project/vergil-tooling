"""Tests for ``vergil_tooling.lib.forgejo.account``: the login a forge token authenticates as."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.vergil_tooling.forgejo_fake import ForgeFake
from vergil_tooling.lib.forgejo.account import authenticated_login
from vergil_tooling.lib.forgejo.client import ForgejoClient, ForgejoError

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture
def fake() -> Iterator[ForgeFake]:
    with ForgeFake() as forge:
        yield forge


def _client(forge: ForgeFake) -> ForgejoClient:
    return ForgejoClient(forge.origin, "token-value")


def test_returns_the_login_the_token_authenticates_as(fake: ForgeFake) -> None:
    fake.login = "human"
    assert authenticated_login(_client(fake)) == "human"
    assert fake.calls("GET")[-1][1] == "/api/v1/user"
    assert fake.calls("GET")[-1][2] == "token token-value"


@pytest.mark.parametrize(
    "body",
    [[], {}, {"login": None}, {"login": ""}, {"login": 7}],
    ids=["a-list", "no-login", "null-login", "empty-login", "number-login"],
)
def test_a_user_read_that_names_no_login_is_a_forge_error(fake: ForgeFake, body: object) -> None:
    fake.force("GET", "/api/v1/user", 200, body)
    with pytest.raises(ForgejoError, match="the user read did not name a login"):
        authenticated_login(_client(fake))


def test_a_failed_user_read_is_a_forge_error(fake: ForgeFake) -> None:
    fake.force("GET", "/api/v1/user", 401, {"message": "unauthorized"})
    with pytest.raises(ForgejoError, match="401"):
        authenticated_login(_client(fake))
