"""The forge account a client's token authenticates as (epic vergil-project/.github#2172).

The login is read from ``GET /user`` on the client's own token, never assumed. A caller
that must act as a named human (a forge post the human makes) checks it before writing.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from vergil_tooling.lib.forgejo.client import ForgejoError

if TYPE_CHECKING:
    from vergil_tooling.lib.forgejo.client import ForgejoClient


def authenticated_login(c: ForgejoClient) -> str:
    """The login of the forge user *c*'s token authenticates as.

    Raises:
        ForgejoError: the user read did not return an object with a login.
    """
    value = c.request("GET", "/user")
    login = cast("dict[str, object]", value).get("login") if isinstance(value, dict) else None
    if not isinstance(login, str) or not login:
        raise ForgejoError(200, "GET", "/user", "the user read did not name a login")
    return login
