"""``tooling_install`` against the forge: URL, ref resolution and credential (task 7)."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from tests.vergil_tooling.forge_machine import GUEST_HEADER as _HEADER
from tests.vergil_tooling.forge_machine import HUMAN_TOKEN, ORIGIN, Machine
from vergil_tooling.lib.forgejo.client import ForgeCredentialError
from vergil_tooling.lib.tooling_install import (
    GIT_URL,
    GITHUB,
    Installed,
    ToolingInstallError,
    forge_source,
    install_ref,
    resolve,
)

FORGE_URL = f"{ORIGIN}vergil-project/vergil-tooling.git"
SHA = "c" * 40


class _Run:
    """A ``subprocess.run`` stand-in that answers each install step and records argv and env."""

    def __init__(self, listing: str = "") -> None:
        self.listing = listing
        self.calls: list[tuple[tuple[str, ...], dict[str, str] | None]] = []

    def __call__(self, argv: tuple[str, ...], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        args = tuple(argv)
        self.calls.append((args, kwargs.get("env")))
        out = ""
        if "ls-remote" in args:
            out = self.listing
        elif "rev-parse" in args or "rev-list" in args:
            out = f"{SHA}\n"
        elif "-o" in args:
            Path(args[args.index("-o") + 1]).write_text("rich==15.0.0\n")
        return subprocess.CompletedProcess(args, 0, stdout=out, stderr="")

    def of(self, word: str) -> list[tuple[tuple[str, ...], dict[str, str] | None]]:
        return [c for c in self.calls if word in c[0]]


def _install(run: _Run, ref: str, **kwargs: Any) -> Installed:
    with patch("vergil_tooling.lib.tooling_install.subprocess.run", side_effect=run):
        return install_ref(ref, environ={"PATH": "/usr/bin"}, **kwargs)


def test_forge_source_is_the_forge_origin_plus_the_repo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    Machine(tmp_path, monkeypatch, guest=False)

    source = forge_source()

    assert source.url == FORGE_URL
    assert source.origin == ORIGIN


def test_forge_source_without_an_origin_file_exits_naming_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    machine = Machine(tmp_path, monkeypatch, guest=False, origin=None)

    with pytest.raises(SystemExit):
        forge_source()

    assert str(machine.config_dir / "services-forge-origin") in capsys.readouterr().err


def test_github_is_still_the_default_source() -> None:
    assert GITHUB.url == GIT_URL
    assert GITHUB.origin is None
    assert GITHUB.env({"A": "b"}) == {"A": "b"}


def test_resolve_lists_the_tags_of_the_url_it_is_given() -> None:
    calls: list[tuple[str, str]] = []

    def ls_remote(url: str, pattern: str) -> str:
        calls.append((url, pattern))
        return f"{SHA}\trefs/tags/v2.1.10\n"

    got = resolve("v2.1.10", ls_remote=ls_remote, url=FORGE_URL)

    assert calls == [(FORGE_URL, "refs/tags/v2.1.10*")]
    assert got.sha == SHA


def test_a_missing_tag_names_the_forge_url() -> None:
    with pytest.raises(ToolingInstallError, match="forge.home.arpa"):
        resolve("v2.1.10", ls_remote=lambda _u, _p: "", url=FORGE_URL)


def test_forge_release_fetches_and_installs_from_the_forge_on_the_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine = Machine(tmp_path, monkeypatch, guest=False)
    run = _Run(listing=f"{SHA}\trefs/tags/v2.1.10\n")

    got = _install(run, "v2.1.10", source=forge_source())

    assert got == Installed(ref="v2.1.10", sha=SHA)
    (fetch,) = run.of("fetch")
    assert FORGE_URL in fetch[0]
    assert GIT_URL not in " ".join(fetch[0])
    (uv_install,) = [c for c in run.calls if c[0][:3] == ("uv", "tool", "install")]
    assert f"vergil-tooling @ git+{FORGE_URL}@{SHA}" in uv_install[0]
    for _, env in run.calls:
        assert env is not None
        assert env["GIT_TERMINAL_PROMPT"] == "0"
        assert "GIT_CONFIG_VALUE_0" not in env
        assert HUMAN_TOKEN not in str(env)
    assert not machine.read_agent_token()
    assert machine.guest_token_path not in machine.read


def test_forge_line_resolves_through_the_forge_listing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    Machine(tmp_path, monkeypatch, guest=False)
    listing = f"{SHA}\trefs/tags/v2.1\n{SHA}\trefs/tags/v2.1.10\n"
    run = _Run(listing=listing)

    got = _install(run, "v2.1", source=forge_source())

    assert got.ref == "v2.1.10"
    (ls,) = run.of("ls-remote")
    assert FORGE_URL in ls[0]


def test_forge_branch_resolves_by_one_listing_of_the_forge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    Machine(tmp_path, monkeypatch, guest=False)
    run = _Run(listing=f"{SHA}\trefs/heads/develop\n")

    got = _install(run, "develop", source=forge_source())

    assert got == Installed(ref="develop", sha=SHA)
    (ls,) = run.of("ls-remote")
    assert ls[0][:3] == ("git", "ls-remote", FORGE_URL)


def test_forge_install_in_a_guest_sends_the_guest_token_in_every_git_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine = Machine(tmp_path, monkeypatch, guest=True)
    run = _Run(listing=f"{SHA}\trefs/heads/develop\n")

    _install(run, "develop", source=forge_source())

    assert run.calls
    for _, env in run.calls:
        assert env is not None
        assert env["GIT_CONFIG_KEY_0"] == f"http.{ORIGIN}.extraHeader"
        assert env["GIT_CONFIG_VALUE_0"] == _HEADER
    assert not machine.read_agent_token()
    assert machine.human_token_path not in machine.read


def test_forge_install_in_a_guest_without_a_token_fails_naming_the_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine = Machine(tmp_path, monkeypatch, guest=True, token=False)
    run = _Run(listing=f"{SHA}\trefs/heads/develop\n")

    with pytest.raises(ForgeCredentialError) as exc:
        _install(run, "develop", source=forge_source())

    assert str(machine.guest_token_path) in str(exc.value)
    assert run.calls == []


@pytest.mark.parametrize("ref", ["-x", "--upload-pack=evil", "a b", "x:y"])
def test_a_ref_that_is_not_a_ref_name_is_refused_on_the_forge(
    ref: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    Machine(tmp_path, monkeypatch, guest=False)
    run = _Run()

    with pytest.raises(ToolingInstallError, match="not a git ref name|never an option"):
        _install(run, ref, source=forge_source())

    assert run.calls == []


def test_without_a_source_nothing_changes_and_github_is_used() -> None:
    run = _Run(listing=f"{SHA}\trefs/tags/v2.1.10\n")

    _install(run, "v2.1.10")

    (fetch,) = run.of("fetch")
    assert GIT_URL in fetch[0]
    (uv_install,) = [c for c in run.calls if c[0][:3] == ("uv", "tool", "install")]
    assert f"vergil-tooling @ git+{GIT_URL}@{SHA}" in uv_install[0]
    for _, env in run.calls:
        assert env is not None
        assert "GIT_CONFIG_VALUE_0" not in env
        assert "GIT_TERMINAL_PROMPT" not in env
