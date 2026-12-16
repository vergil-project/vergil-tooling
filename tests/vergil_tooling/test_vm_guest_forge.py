"""The guest install and plugin refresh from the forge (epic #2172, task 7)."""

from __future__ import annotations

import json
import subprocess
from typing import Any
from unittest.mock import MagicMock

import pytest

from tests.vergil_tooling.forge_machine import GUEST_TOKEN, ORIGIN
from vergil_tooling.lib import vm_guest, vm_packages
from vergil_tooling.lib.vm_guest import (
    _READ_GUEST_SETTINGS,
    install_tooling,
    update_plugins,
    update_tooling,
)

URL = f"{ORIGIN}vergil-project/vergil-claude-plugin.git"


def _ok(stdout: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], 0, stdout=stdout, stderr="")


def _transport(stdout: str = "") -> MagicMock:
    t = MagicMock()
    t.run.return_value = _ok(stdout)
    return t


@pytest.fixture
def steps(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    """Record the install steps (with their keyword arguments), in order."""
    calls: list[tuple[Any, ...]] = []
    monkeypatch.setattr(
        vm_packages, "released_install", lambda _t, ref: calls.append(("released", ref))
    )
    monkeypatch.setattr(
        vm_packages,
        "dev_install",
        lambda _t, ref, **kw: calls.append(("dev", ref, kw)),
    )
    monkeypatch.setattr(
        vm_packages, "cleanup_packages", lambda _t: calls.append(("cleanup",)) or []
    )
    monkeypatch.setattr(vm_guest, "ensure_login_path", lambda _t: False)
    monkeypatch.setattr(vm_guest, "check_tooling", lambda _t: None)
    return calls


def test_install_from_the_forge_installs_the_forge_ref_then_cleans_up(
    steps: list[tuple[Any, ...]],
) -> None:
    install_tooling(_transport(), "v2.1", from_forge="develop")

    assert steps == [("dev", "develop", {"from_forge": True}), ("cleanup",)]


def test_install_from_the_forge_records_the_release_tag_not_the_forge_ref(
    steps: list[tuple[Any, ...]],
) -> None:
    transport = _transport()

    install_tooling(transport, "v2.1", from_forge="develop")

    assert transport.pipe.call_args[0][1] == "v2.1\n"
    assert steps


def test_install_without_from_forge_is_unchanged(steps: list[tuple[Any, ...]]) -> None:
    install_tooling(_transport(), "develop")
    install_tooling(_transport(), "v2.1")

    assert steps == [("dev", "develop", {}), ("cleanup",), ("released", "v2.1"), ("cleanup",)]


def test_update_from_the_forge_installs_the_ref_and_persists_nothing(
    steps: list[tuple[Any, ...]],
) -> None:
    transport = _transport()

    update_tooling(transport, from_forge="develop")

    assert steps == [("dev", "develop", {"from_forge": True}), ("cleanup",)]
    transport.pipe.assert_not_called()
    transport.run.assert_not_called()  # the marker is never even read


def test_update_from_the_forge_with_a_tag_is_refused(steps: list[tuple[Any, ...]]) -> None:
    with pytest.raises(ValueError, match="tag"):
        update_tooling(_transport(), "v2.1", from_forge="develop")

    assert steps == []


# -- plugins ----------------------------------------------------------------------------------

_GIT_SETTINGS = json.dumps(
    {
        "extraKnownMarketplaces": {
            "vergil-marketplace": {"source": {"source": "git", "url": URL, "ref": "v2.1"}}
        },
        "enabledPlugins": {"vergil@vergil-marketplace": True},
    }
)


def _plugin_transport() -> MagicMock:
    def side_effect(*args: str, **_kw: object) -> MagicMock:
        cmd = args[-1]
        if cmd == _READ_GUEST_SETTINGS:
            return MagicMock(stdout=f"ok\n{_GIT_SETTINGS}", returncode=0)
        if "marketplace list --json" in cmd:
            listed = [{"name": "vergil-marketplace", "source": "git", "url": URL, "ref": "v2.1"}]
            return MagicMock(stdout=json.dumps(listed), returncode=0)
        if "plugin list --json" in cmd:
            return MagicMock(
                stdout=json.dumps([{"id": "vergil@vergil-marketplace", "scope": "user"}]),
                returncode=0,
            )
        return MagicMock(stdout="", returncode=0)

    transport = MagicMock()
    transport.run.side_effect = side_effect
    return transport


def test_the_guest_plugin_refresh_authenticates_the_forge_clone_with_the_guest_token() -> None:
    transport = _plugin_transport()

    update_plugins(transport)

    claude = [c.args[-1] for c in transport.run.call_args_list if "claude " in c.args[-1]]
    assert claude
    adds = [c for c in claude if "marketplace add" in c]
    assert len(adds) == 1
    assert f'GIT_CONFIG_KEY_0="http.{ORIGIN}.extraHeader"' in adds[0]
    assert "$HOME/.config/vergil/forge-token" in adds[0]
    assert adds[0].endswith(f"claude plugin marketplace add {URL}#v2.1")
    assert all(GUEST_TOKEN not in c for c in claude)
