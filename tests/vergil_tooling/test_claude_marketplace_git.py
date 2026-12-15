"""The vergil marketplace as a ``git`` source at the forge (epic #2172, task 7).

Step 0's probe on Claude Code 2.1.341 (a ``git`` source added with
``claude plugin marketplace add <url>#<ref>``): ``marketplace list --json``
reports ``{"name", "source": "git", "url", "ref", "installLocation"}``, with no
``repo`` key. Verify therefore checks a ``git`` source's ``url`` and ``ref``.
"""

from __future__ import annotations

import json
import subprocess
from typing import TYPE_CHECKING, Any

import pytest

from tests.vergil_tooling.forge_machine import GUEST_HEADER as _HEADER
from tests.vergil_tooling.forge_machine import GUEST_TOKEN, HUMAN_TOKEN, ORIGIN, Machine
from vergil_tooling.lib.claude_marketplace import (
    Declared,
    DeclaredGit,
    MarketplaceError,
    declared_git_marketplaces,
    declared_marketplaces,
    refresh,
    registered_marketplaces,
    verify,
)

if TYPE_CHECKING:
    from pathlib import Path

URL = f"{ORIGIN}vergil-project/vergil-claude-plugin.git"

# What ``claude plugin marketplace list --json`` printed for a git source (the probe).
_LISTED = {
    "name": "vergil-marketplace",
    "source": "git",
    "url": URL,
    "ref": "v2.1",
    "installLocation": "/home/u/.claude/plugins/marketplaces/vergil-marketplace",
}
_PLUGINS = json.dumps(
    [{"id": "vergil@vergil-marketplace", "scope": "user", "enabled": True, "version": "2.1.1"}]
)


def _git_settings(url: str = URL, ref: str | None = "v2.1") -> dict[str, Any]:
    source: dict[str, Any] = {"source": "git", "url": url}
    if ref is not None:
        source["ref"] = ref
    return {
        "extraKnownMarketplaces": {"vergil-marketplace": {"source": source}},
        "enabledPlugins": {"vergil@vergil-marketplace": True},
    }


class FakeRun:
    """A ``Run`` recording each argv and answering the two ``--json`` listings."""

    def __init__(self, listed: list[dict[str, Any]] | None = None) -> None:
        self.listed = [_LISTED] if listed is None else listed
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, *argv: str) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        cmd = argv[-1]
        out = ""
        if "marketplace list --json" in cmd:
            out = json.dumps(self.listed)
        elif "plugin list --json" in cmd:
            out = _PLUGINS
        return subprocess.CompletedProcess(list(argv), 0, stdout=out, stderr="")

    @property
    def cmds(self) -> list[str]:
        return [c[-1] for c in self.calls]


# -- declaring --------------------------------------------------------------------------------


def test_a_git_source_is_declared_with_its_url_and_ref() -> None:
    assert declared_git_marketplaces(_git_settings()) == [
        DeclaredGit("vergil-marketplace", URL, "v2.1")
    ]


def test_a_git_source_without_a_ref_reads_as_none() -> None:
    assert declared_git_marketplaces(_git_settings(ref=None))[0].ref is None


def test_github_sources_are_not_git_sources_and_the_reverse() -> None:
    github = {
        "extraKnownMarketplaces": {
            "m": {"source": {"source": "github", "repo": "o/r", "ref": "v1"}}
        }
    }
    assert declared_git_marketplaces(github) == []
    assert declared_marketplaces(github) == [Declared("m", "o/r", "v1")]
    assert declared_marketplaces(_git_settings()) == []


# -- the host: nothing is added to the environment --------------------------------------------


def test_host_refresh_adds_and_updates_the_forge_source_with_no_auth(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine = Machine(tmp_path, monkeypatch, guest=False)
    run = FakeRun()

    assert refresh(run, _git_settings(), "") == []

    assert run.cmds == [
        f"claude plugin marketplace add {URL}#v2.1",
        "claude plugin marketplace update vergil-marketplace",
        "claude plugin list --json",
        "claude plugin update vergil@vergil-marketplace --scope user",
        "claude plugin marketplace list --json",
    ]
    assert all("GIT_CONFIG" not in c and "forge-token" not in c for c in run.cmds)
    assert not machine.read_agent_token()
    assert machine.human_token_path not in machine.read
    assert HUMAN_TOKEN not in " ".join(run.cmds)


def test_a_second_refresh_keeps_the_forge_source_and_its_ref() -> None:
    run = FakeRun()

    assert refresh(run, _git_settings(), "") == []
    assert refresh(run, _git_settings(), "") == []

    adds = [c for c in run.cmds if "marketplace add" in c]
    assert adds == [f"claude plugin marketplace add {URL}#v2.1"] * 2


# -- a guest: the guest token's header for these calls alone -----------------------------------


def test_guest_refresh_prefixes_each_claude_call_with_the_guest_auth() -> None:
    run = FakeRun()

    assert refresh(run, _git_settings(), "export PATH=x", guest=True) == []

    for cmd in run.cmds:
        assert cmd.startswith("export PATH=x && ")
        assert 'GIT_CONFIG_KEY_0="http.' + ORIGIN + '.extraHeader"' in cmd
        assert "$HOME/.config/vergil/forge-token" in cmd
        assert GUEST_TOKEN not in cmd
        assert "forge-human-token" not in cmd
    assert any(c.endswith(f"claude plugin marketplace add {URL}#v2.1") for c in run.cmds)


def test_guest_auth_hands_the_header_to_the_command_it_prefixes(tmp_path: Path) -> None:
    run = FakeRun()
    refresh(run, _git_settings(), "", guest=True)
    add = next(c for c in run.cmds if "marketplace add" in c)
    config = tmp_path / "home" / ".config" / "vergil"
    config.mkdir(parents=True)
    (config / "forge-token").write_text(GUEST_TOKEN + "\n")
    script = (
        'claude() { printf "%s|%s|%s|%s\\n" "$GIT_CONFIG_COUNT" "$GIT_CONFIG_KEY_0" '
        f'"$GIT_CONFIG_VALUE_0" "$GIT_TERMINAL_PROMPT"; }}; {add}'
    )

    result = subprocess.run(  # noqa: S603
        ("bash", "-c", script),  # noqa: S607
        capture_output=True,
        text=True,
        env={"HOME": str(tmp_path / "home"), "PATH": "/usr/bin:/bin"},
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"1|http.{ORIGIN}.extraHeader|{_HEADER}|0"


def test_guest_auth_without_a_token_fails_naming_the_path_and_runs_nothing(
    tmp_path: Path,
) -> None:
    run = FakeRun()
    refresh(run, _git_settings(), "", guest=True)
    add = next(c for c in run.cmds if "marketplace add" in c)
    (tmp_path / "home").mkdir()
    script = f"claude() {{ echo RAN; }}; {add}"

    result = subprocess.run(  # noqa: S603
        ("bash", "-c", script),  # noqa: S607
        capture_output=True,
        text=True,
        env={"HOME": str(tmp_path / "home"), "PATH": "/usr/bin:/bin"},
        check=False,
    )

    assert result.returncode == 1
    assert f"{tmp_path}/home/.config/vergil/forge-token" in result.stderr
    assert "RAN" not in result.stdout


def test_guest_refresh_of_a_github_declaration_is_unchanged() -> None:
    settings = {
        "extraKnownMarketplaces": {
            "vergil-marketplace": {
                "source": {
                    "source": "github",
                    "repo": "vergil-project/vergil-claude-plugin",
                    "ref": "v2.1",
                }
            }
        },
        "enabledPlugins": {"vergil@vergil-marketplace": True},
    }
    listed = [
        {
            "name": "vergil-marketplace",
            "source": "github",
            "repo": "vergil-project/vergil-claude-plugin",
            "ref": "v2.1",
        }
    ]
    run = FakeRun(listed)

    assert refresh(run, settings, "", guest=True) == []

    assert all("GIT_CONFIG" not in c for c in run.cmds)
    assert run.cmds[0] == "claude plugin marketplace add vergil-project/vergil-claude-plugin@v2.1"


def test_guest_refresh_of_a_git_source_elsewhere_adds_no_auth() -> None:
    other = "https://example.com/o/r.git"
    run = FakeRun([{**_LISTED, "url": other}])

    assert refresh(run, _git_settings(other), "", guest=True) == []

    assert all("GIT_CONFIG" not in c and "forge-token" not in c for c in run.cmds)


# -- verify -----------------------------------------------------------------------------------


def test_verify_passes_a_git_source_registered_at_its_url_and_ref() -> None:
    assert verify(FakeRun(), _git_settings(), "") == []


def test_verify_reports_a_git_source_registered_at_another_url(
    capsys: pytest.CaptureFixture[str],
) -> None:
    run = FakeRun([{**_LISTED, "url": "https://example.com/o/r.git"}])

    assert verify(run, _git_settings(), "") == ["marketplace:vergil-marketplace"]

    err = capsys.readouterr().err
    assert "https://example.com/o/r.git" in err
    assert URL in err


def test_verify_reports_a_git_source_registered_at_another_ref() -> None:
    run = FakeRun([{**_LISTED, "ref": "main"}])

    assert verify(run, _git_settings(), "") == ["marketplace:vergil-marketplace"]


def test_verify_reports_a_git_source_that_is_not_registered() -> None:
    assert verify(FakeRun([]), _git_settings(), "") == ["marketplace:vergil-marketplace"]


def test_verify_reports_a_name_registered_as_a_github_source() -> None:
    listed = [{"name": "vergil-marketplace", "source": "github", "repo": "o/r", "ref": "v2.1"}]

    assert verify(FakeRun(listed), _git_settings(), "") == ["marketplace:vergil-marketplace"]


def test_registered_marketplaces_still_reports_repo_and_ref() -> None:
    run = FakeRun([{"name": "a", "source": "github", "repo": "o/r", "ref": "v1"}, _LISTED])

    assert registered_marketplaces(run, "") == {
        "a": ("o/r", "v1"),
        "vergil-marketplace": (None, "v2.1"),
    }


def test_a_malformed_url_in_the_listing_is_an_error() -> None:
    run = FakeRun([{**_LISTED, "url": 3}])

    with pytest.raises(MarketplaceError, match="url"):
        verify(run, _git_settings(), "")


def test_a_git_source_without_a_url_is_an_error() -> None:
    settings = {"extraKnownMarketplaces": {"m": {"source": {"source": "git", "path": "/some/dir"}}}}

    with pytest.raises(MarketplaceError, match=r"m\.source is a git source with no url"):
        declared_git_marketplaces(settings)


def test_git_sources_on_two_forge_origins_are_refused_before_any_claude_call() -> None:
    other = "http://forge.home.arpa:3301/vergil-project/vergil-claude-plugin.git"
    settings = {
        "extraKnownMarketplaces": {
            "a": {"source": {"source": "git", "url": URL, "ref": "v2.1"}},
            "b": {"source": {"source": "git", "url": other, "ref": "v2.1"}},
        }
    }
    run = FakeRun()

    with pytest.raises(MarketplaceError, match="more than one forge origin"):
        refresh(run, settings, "", guest=True)

    assert run.calls == []
