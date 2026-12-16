"""The git credential of the forge installs: the guest's token, or the human's own."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.vergil_tooling.forge_machine import (
    GUEST_HEADER as _HEADER,
)
from tests.vergil_tooling.forge_machine import (
    GUEST_TOKEN,
    HUMAN_TOKEN,
    ORIGIN,
    Machine,
)
from vergil_tooling.lib import forge_git
from vergil_tooling.lib.forgejo.client import ForgeCredentialError

if TYPE_CHECKING:
    from pathlib import Path


def test_guest_gets_the_guest_token_as_an_extra_header(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine = Machine(tmp_path, monkeypatch, guest=True)

    env = forge_git.auth_env({"PATH": "/bin"}, ORIGIN)

    assert env["GIT_CONFIG_COUNT"] == "1"
    assert env["GIT_CONFIG_KEY_0"] == f"http.{ORIGIN}.extraHeader"
    assert env["GIT_CONFIG_VALUE_0"] == _HEADER
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["PATH"] == "/bin"
    assert not machine.read_agent_token()
    assert machine.human_token_path not in machine.read


def test_host_adds_no_header_and_reads_no_agent_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine = Machine(tmp_path, monkeypatch, guest=False)

    env = forge_git.auth_env({"PATH": "/bin"}, ORIGIN)

    assert env == {"PATH": "/bin", "GIT_TERMINAL_PROMPT": "0"}
    assert HUMAN_TOKEN not in str(env)
    assert not machine.read_agent_token()
    assert machine.human_token_path not in machine.read
    assert machine.guest_token_path not in machine.read


def test_guest_without_a_token_fails_naming_the_path_and_never_uses_the_host_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine = Machine(tmp_path, monkeypatch, guest=True, token=False)
    machine.config("forge-human-token", HUMAN_TOKEN + "\n")

    with pytest.raises(ForgeCredentialError) as exc:
        forge_git.auth_env({}, ORIGIN)

    assert str(machine.guest_token_path) in str(exc.value)
    assert machine.human_token_path not in machine.read


def test_existing_git_config_entries_are_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    Machine(tmp_path, monkeypatch, guest=True)
    base = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "a.b", "GIT_CONFIG_VALUE_0": "c"}

    env = forge_git.auth_env(base, ORIGIN)

    assert env["GIT_CONFIG_COUNT"] == "2"
    assert (env["GIT_CONFIG_KEY_0"], env["GIT_CONFIG_VALUE_0"]) == ("a.b", "c")
    assert env["GIT_CONFIG_KEY_1"] == f"http.{ORIGIN}.extraHeader"
    assert env["GIT_CONFIG_VALUE_1"] == _HEADER


@pytest.mark.parametrize("count", ["x", "-1", "1.5"])
def test_a_malformed_git_config_count_is_refused(
    count: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    Machine(tmp_path, monkeypatch, guest=True)

    with pytest.raises(ValueError, match="GIT_CONFIG_COUNT"):
        forge_git.auth_env({"GIT_CONFIG_COUNT": count}, ORIGIN)


def test_the_shell_lines_read_the_token_at_run_time_and_never_hold_it() -> None:
    lines = "\n".join(forge_git.guest_auth_lines(ORIGIN))

    assert "$HOME/.config/vergil/forge-token" in lines
    assert f"http.{ORIGIN}.extraHeader" in lines
    assert "GIT_TERMINAL_PROMPT=0" in lines
    assert GUEST_TOKEN not in lines
