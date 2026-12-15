"""The fleet's accounts: who counts as fleet content in the cutover (spec 7.3).

The list is read from a TOML file passed on the command line, never written
into the code. Each ``[[account]]`` table holds a bare ``login`` and the
GitHub account ``type`` (``User`` or ``Bot``)::

    [[account]]
    login = "wphillipmoore"
    type = "User"

A login is matched as the trust layer (:mod:`vergil_tooling.lib.trust`) matches
one: a leading ``app/`` and a trailing ``[bot]`` are stripped and the comparison
ignores case. The author's account type must also match the entry's, so a
GitHub User named like a fleet App is outside content (plan finding P1.2).
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from vergil_tooling.lib import trust

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

#: The GitHub account types an entry may name.
ACCOUNT_TYPES = frozenset({"User", "Bot"})


class AccountsError(ValueError):
    """The accounts file is unreadable, malformed or names an account wrongly."""


@dataclass(frozen=True)
class Accounts:
    """The fleet's accounts: each bare, lower-cased login with its account type."""

    types: Mapping[str, str]


def bare_login(login: str) -> str:
    """*login* as the trust layer compares it: ``app/`` and ``[bot]`` stripped, lower-cased."""
    return trust.normalise_login(login).lower()


def load_accounts(path: Path) -> Accounts:
    """The accounts in the TOML file at *path*.

    Raises:
        AccountsError: the file cannot be read or parsed, holds no account, or an
            entry has no login or type, carries ``app/`` or ``[bot]``, has a type
            other than ``User`` or ``Bot``, or repeats a login.
    """
    try:
        document = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise AccountsError(f"cannot read the accounts file {path}: {exc}") from None
    entries = document.get("account")
    if not isinstance(entries, list) or not entries:
        raise AccountsError(f"{path} holds no [[account]] table")
    types: dict[str, str] = {}
    for entry in entries:
        login, account_type = _entry(entry, path)
        if login in types:
            raise AccountsError(f"{path} lists the login {login!r} twice")
        types[login] = account_type
    return Accounts(types=types)


def _entry(entry: object, path: Path) -> tuple[str, str]:
    if not isinstance(entry, dict):
        raise AccountsError(f"{path} has an [[account]] entry that is not a table")
    fields = cast("dict[str, object]", entry)
    login = fields.get("login")
    account_type = fields.get("type")
    if not isinstance(login, str) or not login.strip():
        raise AccountsError(f"{path} has an [[account]] entry with no login")
    if bare_login(login) != login.lower():
        raise AccountsError(
            f"{path}: the login {login!r} must be bare, without app/ or [bot]; "
            "the account's type says what it is"
        )
    if not isinstance(account_type, str) or account_type not in ACCOUNT_TYPES:
        raise AccountsError(
            f"{path}: the login {login!r} needs a type of User or Bot, not {account_type!r}"
        )
    return login.lower(), account_type


def is_fleet(login: str, account_type: str | None, accounts: Accounts) -> bool:
    """Whether the author *login* of GitHub type *account_type* is a fleet account.

    True only when the bare login (``app/`` and ``[bot]`` stripped, case ignored)
    is listed and *account_type* equals the type the file records for it. A name
    match with the wrong type, or with no type, is not fleet.
    """
    expected = accounts.types.get(bare_login(login))
    return expected is not None and account_type == expected
