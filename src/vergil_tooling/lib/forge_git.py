"""The git credential for the forge: the guest's token, or the human's own (epic #2172, task 7).

Two forms of one rule. In an agent VM (:func:`vergil_tooling.lib.forge_access.in_guest`)
git is given the agent's guest token as an ``http.<forge origin>.extraHeader`` (HTTP
basic auth with the token, the pattern the GitHub path already uses), through
``GIT_CONFIG_*`` environment variables, so no token is written to any git config or
settings file. On the host nothing is added: git authenticates with the human's own
credential helper for the forge origin, as it uses the human's ``gh`` login for GitHub.
Nothing here resolves an identity or reads an identity's ``forge_token_path``, and in
a guest a missing token is an error naming its path, never a fallback to the host's.

:func:`auth_env` is the environment for a git (or uv) process run here;
:func:`guest_auth_lines` is the same header as shell lines, for a command a transport
runs inside a guest, where the token is read at run time from its file.
"""

from __future__ import annotations

import base64
import shlex
from typing import TYPE_CHECKING

from vergil_tooling.lib import forge_access
from vergil_tooling.lib.forgejo import client

if TYPE_CHECKING:
    from collections.abc import Mapping

GUEST_TOKEN_SHELL_PATH = "$HOME/.config/vergil/forge-token"  # noqa: S105 - a path, not a secret
_USER = "x-access-token"


def _git_config_count(base: Mapping[str, str]) -> int:
    raw = base.get("GIT_CONFIG_COUNT", "0") or "0"
    try:
        count = int(raw)
    except ValueError as exc:
        msg = f"GIT_CONFIG_COUNT={raw!r} is not a number"
        raise ValueError(msg) from exc
    if count < 0:
        msg = f"GIT_CONFIG_COUNT={raw!r} is negative"
        raise ValueError(msg)
    return count


def auth_env(base: Mapping[str, str], origin: str) -> dict[str, str]:
    """Return *base* with the environment git needs to reach the forge at *origin*.

    ``GIT_TERMINAL_PROMPT=0`` is always set, so a missing credential fails at once
    instead of prompting. In a guest the guest token is added as the extra header
    for *origin*, after any ``GIT_CONFIG_*`` entries *base* already holds; a
    missing, unreadable or empty token raises
    :class:`vergil_tooling.lib.forgejo.client.ForgeCredentialError` naming its
    path. On the host no header is added and no token is read.
    """
    env = {**base, "GIT_TERMINAL_PROMPT": "0"}
    if not forge_access.in_guest():
        return env
    token = client.machine_token()
    credentials = base64.b64encode(f"{_USER}:{token}".encode()).decode()
    index = _git_config_count(base)
    env["GIT_CONFIG_COUNT"] = str(index + 1)
    env[f"GIT_CONFIG_KEY_{index}"] = f"http.{origin}.extraHeader"
    env[f"GIT_CONFIG_VALUE_{index}"] = f"Authorization: Basic {credentials}"
    return env


def guest_auth_lines(origin: str) -> list[str]:
    """Shell lines exporting the guest token's extra header for the forge at *origin*.

    For a command that runs inside a guest: they read ``~/.config/vergil/forge-token``
    when they run, exit 1 naming the file when it is missing or empty, and export
    ``GIT_TERMINAL_PROMPT=0`` and one ``GIT_CONFIG_*`` entry, so the token is held in
    no script text, argument list, git config or settings file. *origin* is a validated
    forge origin or a reference to a shell variable holding one (``${vt_origin}``);
    it is put inside double quotes.
    """
    path = GUEST_TOKEN_SHELL_PATH
    message = "ERROR: the guest forge token %s is missing or empty\n"
    return [
        f'[ -s "{path}" ] || {{ printf {shlex.quote(message)} "{path}" >&2; exit 1; }}',
        f'vt_basic="$(printf \'%s\' "{_USER}:$(cat "{path}")" | base64 | tr -d \'\\n\')"',
        "export GIT_TERMINAL_PROMPT=0 GIT_CONFIG_COUNT=1",
        f'export GIT_CONFIG_KEY_0="http.{origin}.extraHeader"',
        'export GIT_CONFIG_VALUE_0="Authorization: Basic ${vt_basic}"',
    ]
