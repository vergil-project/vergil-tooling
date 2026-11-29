"""Tests for vergil_tooling.lib.identity_mode."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest

if TYPE_CHECKING:
    from pathlib import Path

from vergil_tooling.lib import retry
from vergil_tooling.lib.automation_identity import AutomationIdentityError
from vergil_tooling.lib.identity_mode import (
    ContradictoryIdentityError,
    IdentityMode,
    Resolution,
    Signal,
    SignalReading,
    agent_indicated,
    any_agent_signal,
    current_mode,
    is_agent,
    is_automation,
    is_human,
    resolve,
)


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Isolate HOME so real ~/.config/vergil files can't leak into tests."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("VRG_IDENTITY_MODE", raising=False)
    monkeypatch.delenv("VRG_APP_ID", raising=False)


def _vergil_dir(tmp_path: Path) -> Path:
    d = tmp_path / ".config" / "vergil"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _write_mode_file(tmp_path: Path, value: str) -> None:
    (_vergil_dir(tmp_path) / "identity-mode").write_text(value)


def _write_app_key(tmp_path: Path) -> None:
    (_vergil_dir(tmp_path) / "app.pem").write_text("fake-key\n")


class TestCurrentMode:
    def test_user_from_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("VRG_IDENTITY_MODE", "user")
        assert current_mode() == IdentityMode.USER

    def test_audit_from_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("VRG_IDENTITY_MODE", "audit")
        assert current_mode() == IdentityMode.AUDIT

    def test_human_when_no_env_and_no_app(self) -> None:
        assert current_mode() == IdentityMode.HUMAN

    def test_fallback_to_user_with_app_credentials(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("VRG_APP_ID", "12345")
        assert current_mode() == IdentityMode.USER

    def test_case_insensitive(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("VRG_IDENTITY_MODE", "USER")
        assert current_mode() == IdentityMode.USER

    def test_whitespace_stripped(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("VRG_IDENTITY_MODE", "  audit  ")
        assert current_mode() == IdentityMode.AUDIT

    def test_invalid_mode_with_app_creds_falls_back_to_user(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("VRG_IDENTITY_MODE", "invalid")
        monkeypatch.setenv("VRG_APP_ID", "12345")
        assert current_mode() == IdentityMode.USER

    def test_invalid_mode_without_app_creds_falls_back_to_human(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("VRG_IDENTITY_MODE", "invalid")
        assert current_mode() == IdentityMode.HUMAN


class TestCurrentModeFileFallback:
    def test_user_from_mode_file(self, tmp_path: Path) -> None:
        _write_mode_file(tmp_path, "user\n")
        assert current_mode() == IdentityMode.USER

    def test_audit_from_mode_file(self, tmp_path: Path) -> None:
        _write_mode_file(tmp_path, "audit\n")
        assert current_mode() == IdentityMode.AUDIT

    def test_env_wins_over_mode_file(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        _write_mode_file(tmp_path, "user\n")
        monkeypatch.setenv("VRG_IDENTITY_MODE", "audit")
        assert current_mode() == IdentityMode.AUDIT

    def test_invalid_mode_file_without_app_key_is_human(self, tmp_path: Path) -> None:
        _write_mode_file(tmp_path, "garbage\n")
        assert current_mode() == IdentityMode.HUMAN

    def test_invalid_mode_file_with_app_key_is_user(self, tmp_path: Path) -> None:
        _write_mode_file(tmp_path, "garbage\n")
        _write_app_key(tmp_path)
        assert current_mode() == IdentityMode.USER

    def test_app_key_presence_means_user(self, tmp_path: Path) -> None:
        _write_app_key(tmp_path)
        assert current_mode() == IdentityMode.USER

    def test_mode_file_wins_over_app_key(self, tmp_path: Path) -> None:
        _write_mode_file(tmp_path, "audit\n")
        _write_app_key(tmp_path)
        assert current_mode() == IdentityMode.AUDIT


class TestIsAgent:
    def test_user_is_agent(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("VRG_IDENTITY_MODE", "user")
        assert is_agent() is True

    def test_audit_is_agent(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("VRG_IDENTITY_MODE", "audit")
        assert is_agent() is True

    def test_human_is_not_agent(self) -> None:
        assert is_agent() is False

    def test_provisioned_vm_is_agent(self, tmp_path: Path) -> None:
        _write_app_key(tmp_path)
        assert is_agent() is True


class TestIsHuman:
    def test_human_when_no_env(self) -> None:
        assert is_human() is True

    def test_agent_is_not_human(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("VRG_IDENTITY_MODE", "user")
        assert is_human() is False


def _signal(resolution: Resolution, signal: Signal) -> SignalReading:
    """Return the reading for ``signal`` from a Resolution."""
    return next(r for r in resolution.readings if r.signal is signal)


class TestResolve:
    def test_resolved_by_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("VRG_IDENTITY_MODE", "audit")
        resolution = resolve()
        assert resolution.mode == IdentityMode.AUDIT
        assert resolution.resolved_by is Signal.ENV_VAR

    def test_resolved_by_mode_file(self, tmp_path: Path) -> None:
        _write_mode_file(tmp_path, "user\n")
        resolution = resolve()
        assert resolution.mode == IdentityMode.USER
        assert resolution.resolved_by is Signal.MODE_FILE

    def test_resolved_by_app_key(self, tmp_path: Path) -> None:
        _write_app_key(tmp_path)
        resolution = resolve()
        assert resolution.mode == IdentityMode.USER
        assert resolution.resolved_by is Signal.APP_KEY

    def test_resolved_by_app_id(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("VRG_APP_ID", "12345")
        resolution = resolve()
        assert resolution.mode == IdentityMode.USER
        assert resolution.resolved_by is Signal.APP_ID

    def test_resolved_by_default(self) -> None:
        resolution = resolve()
        assert resolution.mode == IdentityMode.HUMAN
        assert resolution.resolved_by is Signal.DEFAULT

    def test_unparseable_env_falls_through_to_default(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("VRG_IDENTITY_MODE", "garbage")
        resolution = resolve()
        assert resolution.mode == IdentityMode.HUMAN
        assert resolution.resolved_by is Signal.DEFAULT
        env_reading = _signal(resolution, Signal.ENV_VAR)
        assert env_reading.present is True
        assert env_reading.implied is None

    def test_readings_record_every_signal(self) -> None:
        resolution = resolve()
        seen = {r.signal for r in resolution.readings}
        assert seen == {Signal.ENV_VAR, Signal.MODE_FILE, Signal.APP_KEY, Signal.APP_ID}


class TestResolveDisagreement:
    def test_agreeing_signals_do_not_disagree(self, tmp_path: Path) -> None:
        # mode file and app.pem both imply USER — consistent.
        _write_mode_file(tmp_path, "user\n")
        _write_app_key(tmp_path)
        assert resolve().disagreement is False

    def test_env_human_vs_app_key_user_disagrees(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("VRG_IDENTITY_MODE", "human")
        _write_app_key(tmp_path)
        resolution = resolve()
        assert resolution.mode == IdentityMode.HUMAN  # env still wins
        assert resolution.resolved_by is Signal.ENV_VAR
        assert resolution.disagreement is True

    def test_env_user_vs_mode_file_audit_disagrees(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("VRG_IDENTITY_MODE", "user")
        _write_mode_file(tmp_path, "audit\n")
        assert resolve().disagreement is True

    def test_single_signal_does_not_disagree(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("VRG_IDENTITY_MODE", "user")
        assert resolve().disagreement is False


class TestAnyAgentSignal:
    """Any one agent signal makes the session an agent (epic vergil-project/.github#558)."""

    def test_any_agent_signal_none(self) -> None:
        assert any_agent_signal() is False

    @pytest.mark.parametrize("mode", ["user", "audit"])
    def test_any_agent_signal_env_var(self, monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
        monkeypatch.setenv("VRG_IDENTITY_MODE", mode)
        assert any_agent_signal() is True

    def test_any_agent_signal_env_human_alone(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("VRG_IDENTITY_MODE", "human")
        assert any_agent_signal() is False

    @pytest.mark.parametrize("mode", ["user", "audit"])
    def test_any_agent_signal_mode_file(self, tmp_path: Path, mode: str) -> None:
        _write_mode_file(tmp_path, f"{mode}\n")
        assert any_agent_signal() is True

    def test_any_agent_signal_mode_file_human(self, tmp_path: Path) -> None:
        _write_mode_file(tmp_path, "human\n")
        assert any_agent_signal() is False

    def test_any_agent_signal_app_key(self, tmp_path: Path) -> None:
        _write_app_key(tmp_path)
        assert any_agent_signal() is True

    def test_any_agent_signal_app_id(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("VRG_APP_ID", "12345")
        assert any_agent_signal() is True

    def test_any_agent_signal_env_human_cannot_override(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _write_mode_file(tmp_path, "user\n")
        monkeypatch.setenv("VRG_IDENTITY_MODE", "human")
        assert resolve().mode == IdentityMode.HUMAN  # resolve() itself is unchanged
        assert any_agent_signal() is True


# --- The automation identity mode (epic vergil-project/.github#1064, Task 1) ---

_SLUG = "vergil-project-automation"
_GRAPHQL = "vergil_tooling.lib.github.graphql"


def _viewer(login: str) -> dict[str, object]:
    return {"viewer": {"login": login}}


class TestAutomationMode:
    def test_env_and_matching_token_resolves_automation(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("VRG_AUTOMATION_APP", _SLUG)
        with patch(_GRAPHQL, return_value=_viewer(f"{_SLUG}[bot]")) as gql:
            resolution = resolve()
            assert is_automation() is True
            assert is_agent() is False
            assert is_human() is False
        assert resolution.mode is IdentityMode.AUTOMATION
        assert resolution.resolved_by is Signal.AUTOMATION_APP
        assert resolution.readings[0].implied is IdentityMode.AUTOMATION
        assert gql.call_args.args == ("query { viewer { login } }",)

    @pytest.mark.parametrize(
        ("setup", "mode", "signal"),
        [
            ("env:user", IdentityMode.USER, Signal.ENV_VAR),
            ("env:audit", IdentityMode.AUDIT, Signal.ENV_VAR),
            ("env:human", IdentityMode.HUMAN, Signal.ENV_VAR),
            ("file:user", IdentityMode.USER, Signal.MODE_FILE),
            ("file:audit", IdentityMode.AUDIT, Signal.MODE_FILE),
            ("app-key", IdentityMode.USER, Signal.APP_KEY),
            ("app-id", IdentityMode.USER, Signal.APP_ID),
            ("none", IdentityMode.HUMAN, Signal.DEFAULT),
        ],
    )
    def test_no_env_resolves_as_today(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        setup: str,
        mode: IdentityMode,
        signal: Signal,
    ) -> None:
        kind, _, value = setup.partition(":")
        if kind == "env":
            monkeypatch.setenv("VRG_IDENTITY_MODE", value)
        elif kind == "file":
            _write_mode_file(tmp_path, f"{value}\n")
        elif kind == "app-key":
            _write_app_key(tmp_path)
        elif kind == "app-id":
            monkeypatch.setenv("VRG_APP_ID", "12345")
        resolution = resolve()
        assert resolution.mode is mode
        assert resolution.resolved_by is signal
        assert [r.signal for r in resolution.readings] == [
            Signal.ENV_VAR,
            Signal.MODE_FILE,
            Signal.APP_KEY,
            Signal.APP_ID,
        ]
        assert is_automation() is False

    def test_env_with_other_app_token_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("VRG_AUTOMATION_APP", _SLUG)
        with (
            patch(_GRAPHQL, return_value=_viewer("vergil-project-user[bot]")),
            pytest.raises(AutomationIdentityError) as excinfo,
        ):
            resolve()
        assert "'vergil-project-user[bot]'" in str(excinfo.value)
        assert f"'{_SLUG}[bot]'" in str(excinfo.value)

    def test_env_with_github_token_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("VRG_AUTOMATION_APP", _SLUG)
        with (
            patch(_GRAPHQL, return_value=_viewer("github-actions[bot]")),
            pytest.raises(AutomationIdentityError, match=r"github-actions\[bot\]"),
        ):
            resolve()

    @pytest.mark.parametrize("agent", ["env:user", "env:audit", "file:user", "app-key", "app-id"])
    def test_env_with_agent_env_mode_raises(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, agent: str
    ) -> None:
        kind, _, value = agent.partition(":")
        if kind == "env":
            monkeypatch.setenv("VRG_IDENTITY_MODE", value)
        elif kind == "file":
            _write_mode_file(tmp_path, f"{value}\n")
        elif kind == "app-key":
            _write_app_key(tmp_path)
        else:
            monkeypatch.setenv("VRG_APP_ID", "12345")
        monkeypatch.setenv("VRG_AUTOMATION_APP", _SLUG)
        with (
            patch(_GRAPHQL, return_value=_viewer(f"{_SLUG}[bot]")),
            pytest.raises(ContradictoryIdentityError, match="signals contradict"),
        ):
            resolve()

    def test_env_with_human_mode_resolves_automation(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # A human mode signal is not an agent signal: the verified token decides.
        monkeypatch.setenv("VRG_IDENTITY_MODE", "human")
        monkeypatch.setenv("VRG_AUTOMATION_APP", _SLUG)
        with patch(_GRAPHQL, return_value=_viewer(f"{_SLUG}[bot]")):
            assert current_mode() is IdentityMode.AUTOMATION

    def test_lookup_failure_raises_after_retry(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("VRG_AUTOMATION_APP", _SLUG)
        blip = subprocess.CalledProcessError(1, ["gh"], "", "HTTP 502 Bad Gateway")
        with (
            # Ambient auth: no App-token minting (which would run git) in the count.
            patch("vergil_tooling.lib.github._gh_env", return_value=None),
            patch("vergil_tooling.lib.retry.subprocess.run", side_effect=blip) as run,
            patch("vergil_tooling.lib.retry.time.sleep") as sleep,
            patch("vergil_tooling.lib.retry.random.random", return_value=0.5),
            pytest.raises(AutomationIdentityError, match="could not be read") as excinfo,
        ):
            resolve()
        assert run.call_count == retry.MAX_RETRIES + 1
        assert sleep.call_count == retry.MAX_RETRIES
        assert "502 Bad Gateway" in str(excinfo.value)
        assert f"'{_SLUG}[bot]'" in str(excinfo.value)

    def test_lookup_non_transient_failure_raises_at_once(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("VRG_AUTOMATION_APP", _SLUG)
        refused = subprocess.CalledProcessError(1, ["gh"], "", "HTTP 403: Resource not accessible")
        with (
            patch("vergil_tooling.lib.github._gh_env", return_value=None),
            patch("vergil_tooling.lib.retry.subprocess.run", side_effect=refused) as run,
            pytest.raises(AutomationIdentityError, match="HTTP 403"),
        ):
            resolve()
        assert run.call_count == 1

    @pytest.mark.parametrize(
        "setup", ["env:user", "env:human", "file:audit", "app-key", "app-id", "none"]
    )
    def test_no_env_makes_no_api_call(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, setup: str
    ) -> None:
        kind, _, value = setup.partition(":")
        if kind == "env":
            monkeypatch.setenv("VRG_IDENTITY_MODE", value)
        elif kind == "file":
            _write_mode_file(tmp_path, f"{value}\n")
        elif kind == "app-key":
            _write_app_key(tmp_path)
        elif kind == "app-id":
            monkeypatch.setenv("VRG_APP_ID", "12345")
        with (
            patch(_GRAPHQL) as gql,
            patch("vergil_tooling.lib.retry.subprocess.run") as run,
        ):
            resolve()
            current_mode()
            is_agent()
            is_human()
            is_automation()
            any_agent_signal()
        gql.assert_not_called()
        run.assert_not_called()

    @pytest.mark.parametrize("value", ["", "   "])
    def test_empty_env_raises_without_api_call(
        self, monkeypatch: pytest.MonkeyPatch, value: str
    ) -> None:
        monkeypatch.setenv("VRG_AUTOMATION_APP", value)
        with (
            patch(_GRAPHQL) as gql,
            pytest.raises(AutomationIdentityError, match="set but empty"),
        ):
            resolve()
        gql.assert_not_called()

    @pytest.mark.parametrize("where", ["env", "file"])
    def test_mode_signal_cannot_select_automation(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
    ) -> None:
        # "automation" comes only from a verified credential, never a mode signal.
        if where == "env":
            monkeypatch.setenv("VRG_IDENTITY_MODE", "automation")
        else:
            _write_mode_file(tmp_path, "automation\n")
        with patch(_GRAPHQL) as gql:
            resolution = resolve()
        assert resolution.mode is IdentityMode.HUMAN
        assert resolution.resolved_by is Signal.DEFAULT
        gql.assert_not_called()


class TestAgentIndicated:
    """The shared fail-closed agent check: ``is_agent() or any_agent_signal()``."""

    def test_no_signal_is_false(self) -> None:
        assert agent_indicated() is False

    @pytest.mark.parametrize("mode", ["user", "audit"])
    def test_agent_env_mode_is_true(self, monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
        monkeypatch.setenv("VRG_IDENTITY_MODE", mode)
        assert agent_indicated() is True

    @pytest.mark.parametrize("with_human", [False, True], ids=["alone", "with-human-mode"])
    def test_mode_file_agent_is_true(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, with_human: bool
    ) -> None:
        _write_mode_file(tmp_path, "user\n")
        if with_human:
            monkeypatch.setenv("VRG_IDENTITY_MODE", "human")
        assert agent_indicated() is True

    @pytest.mark.parametrize("with_human", [False, True], ids=["alone", "with-human-mode"])
    def test_app_pem_is_true(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, with_human: bool
    ) -> None:
        _write_app_key(tmp_path)
        if with_human:
            monkeypatch.setenv("VRG_IDENTITY_MODE", "human")
        assert agent_indicated() is True

    @pytest.mark.parametrize("with_human", [False, True], ids=["alone", "with-human-mode"])
    def test_app_id_is_true(self, monkeypatch: pytest.MonkeyPatch, with_human: bool) -> None:
        monkeypatch.setenv("VRG_APP_ID", "12345")
        if with_human:
            monkeypatch.setenv("VRG_IDENTITY_MODE", "human")
        assert agent_indicated() is True

    def test_verified_automation_without_agent_signal_is_false(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("VRG_AUTOMATION_APP", _SLUG)
        with patch(_GRAPHQL, return_value=_viewer(f"{_SLUG}[bot]")):
            assert agent_indicated() is False

    def test_automation_failed_verification_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("VRG_AUTOMATION_APP", _SLUG)
        with (
            patch(_GRAPHQL, return_value=_viewer("vergil-project-user[bot]")),
            pytest.raises(AutomationIdentityError, match="vergil-project-user"),
        ):
            agent_indicated()

    def test_automation_with_agent_signal_raises(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _write_app_key(tmp_path)
        monkeypatch.setenv("VRG_AUTOMATION_APP", _SLUG)
        with (
            patch(_GRAPHQL, return_value=_viewer(f"{_SLUG}[bot]")),
            pytest.raises(ContradictoryIdentityError, match="signals contradict"),
        ):
            agent_indicated()
