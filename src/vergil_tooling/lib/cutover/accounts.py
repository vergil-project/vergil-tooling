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

An entry may also carry the account's forge login and GitHub numeric ID, which
the author remap needs and Verify checks. Both keys are given together or not
at all::

    [[account]]
    login = "wphillipmoore"
    type = "User"
    forge_login = "wphillipmoore"
    github_id = 3788880

``forge_login`` is the login the account has on the forge once it is remapped, and
``github_id`` is GitHub's numeric ID for it. An entry with neither key is an
unmapped account (a bot, say): its items stay with the ghost author on the forge.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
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
    """The fleet's accounts.

    ``types`` maps each bare, lower-cased login to its account type. ``forge_logins``
    maps a mapped account's bare login to its forge login, kept as written, and
    ``github_ids`` maps the same login to its GitHub numeric ID. An account with
    neither is absent from both.
    """

    types: Mapping[str, str]
    forge_logins: Mapping[str, str] = field(default_factory=dict)
    github_ids: Mapping[str, int] = field(default_factory=dict)


def bare_login(login: str) -> str:
    """*login* as the trust layer compares it: ``app/`` and ``[bot]`` stripped, lower-cased."""
    return trust.normalise_login(login).lower()


def load_accounts(path: Path) -> Accounts:
    """The accounts in the TOML file at *path*.

    Raises:
        AccountsError: the file cannot be read or parsed, holds no account, or an
            entry has no login or type, carries ``app/`` or ``[bot]``, has a type
            other than ``User`` or ``Bot``, repeats a login, gives only one of
            ``forge_login`` and ``github_id``, or gives a forge login or GitHub ID
            that another account already has.
    """
    try:
        document = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise AccountsError(f"cannot read the accounts file {path}: {exc}") from None
    entries = document.get("account")
    if not isinstance(entries, list) or not entries:
        raise AccountsError(f"{path} holds no [[account]] table")
    types: dict[str, str] = {}
    forge_logins: dict[str, str] = {}
    github_ids: dict[str, int] = {}
    claimed_forge: dict[str, str] = {}
    claimed_ids: dict[int, str] = {}
    for entry in entries:
        login, account_type, mapping = _entry(entry, path)
        if login in types:
            raise AccountsError(f"{path} lists the login {login!r} twice")
        types[login] = account_type
        if mapping is None:
            continue
        forge_login, github_id = mapping
        taken = claimed_forge.get(forge_login.lower())
        if taken is not None:
            raise AccountsError(
                f"{path}: the forge login {forge_login!r} is given to both {taken!r} and {login!r}"
            )
        taken_id = claimed_ids.get(github_id)
        if taken_id is not None:
            raise AccountsError(
                f"{path}: the GitHub id {github_id} is given to both {taken_id!r} and {login!r}"
            )
        claimed_forge[forge_login.lower()] = login
        claimed_ids[github_id] = login
        forge_logins[login] = forge_login
        github_ids[login] = github_id
    return Accounts(types=types, forge_logins=forge_logins, github_ids=github_ids)


def _entry(entry: object, path: Path) -> tuple[str, str, tuple[str, int] | None]:
    """The bare login, the account type and the forge login and GitHub ID, if the entry maps one."""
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
    has_forge, has_id = "forge_login" in fields, "github_id" in fields
    if has_forge != has_id:
        raise AccountsError(
            f"{path}: the login {login!r} gives forge_login and github_id together, or neither"
        )
    if not has_forge:
        return login.lower(), account_type, None
    forge_login = fields["forge_login"]
    if not isinstance(forge_login, str) or not forge_login.strip():
        raise AccountsError(
            f"{path}: the login {login!r} needs a forge_login that is a non-blank string"
        )
    github_id = fields["github_id"]
    if isinstance(github_id, bool) or not isinstance(github_id, int) or github_id <= 0:
        raise AccountsError(
            f"{path}: the login {login!r} needs a github_id that is a positive integer"
        )
    return login.lower(), account_type, (forge_login, github_id)


def is_fleet(login: str, account_type: str | None, accounts: Accounts) -> bool:
    """Whether the author *login* of GitHub type *account_type* is a fleet account.

    True only when the bare login (``app/`` and ``[bot]`` stripped, case ignored)
    is listed and *account_type* equals the type the file records for it. A name
    match with the wrong type, or with no type, is not fleet.
    """
    expected = accounts.types.get(bare_login(login))
    return expected is not None and account_type == expected
