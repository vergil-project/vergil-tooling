from __future__ import annotations

import argparse
import contextlib
import json
import os
import shlex
import shutil
import subprocess
import tempfile
import textwrap
import time
import types
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import ANY, AsyncMock, MagicMock, call, patch

import pytest

from vergil_tooling.bin import vrg_vm
from vergil_tooling.bin.vrg_vm import (
    BorrowError,
    CopyPlanError,
    DedicatedRow,
    OffPlatformVm,
    Target,
    _base_footprint,
    _candidate_zones,
    _cloud_backend,
    _CloudState,
    _cmd_update_off_platform,
    _create_from_target,
    _cs_credentials,
    _cs_link_claude,
    _cs_tofu_volume,
    _list_rows,
    _log_root,
    _off_host_reason,
    _preflight_target,
    _probe_running,
    _read_repo_vm,
    _require_host_settings,
    _resolve,
    _resolve_target,
    _resolve_vm_verbose,
    _target_ref,
    _teardown_ssh_master,
    _volume_rows,
    _warn_under,
    discover_dedicated,
    main,
    plan_copy,
    recover_handle,
    resolve_borrow,
    warn_if_off_host,
)
from vergil_tooling.lib import identity_mode, progress, vm_cloud, vm_memory
from vergil_tooling.lib.identity import Identity, IdentityConfig
from vergil_tooling.lib.trusted_authors import OrgConfig, TrustedAuthors
from vergil_tooling.lib.vm_backend import select_backend
from vergil_tooling.lib.vm_guest import ProbeError
from vergil_tooling.lib.vm_spec import ComposedSpec, SpecError
from vergil_tooling.lib.vm_transport import LimaTransport


def _assert_transport(mock: MagicMock, instance: str) -> None:
    """Assert the mock's first positional arg was a LimaTransport for ``instance``.

    The guest helpers (inject_credentials, update_tooling, vm_probe, …) now take a
    Transport first instead of an instance string; this verifies the routed
    transport addresses the expected VM without coupling to its identity.
    """
    transport = mock.call_args.args[0]
    assert isinstance(transport, LimaTransport)
    assert transport.instance == instance


if TYPE_CHECKING:
    from collections.abc import Iterator
    from typing import Any

# Bound at import time, before the autouse _vm_log_root fixture patches the
# module attribute — TestLogRoot exercises the real implementation.
_REAL_LOG_ROOT = _log_root


@pytest.fixture(autouse=True)
def _vm_log_root(tmp_path: Path) -> Iterator[None]:
    """Keep pipeline run logs out of the real repo's .vergil directory."""
    with patch("vergil_tooling.bin.vrg_vm._log_root", return_value=tmp_path):
        yield


@pytest.fixture(autouse=True)
def _stub_guest_transport() -> Iterator[None]:
    """Stub the guest helpers that drive a VM over the (Lima) transport so unit
    tests never exec the real ``limactl`` binary (absent off a Lima host). A test
    that asserts on a specific helper overrides it with its own ``patch``.
    """
    mod = "vergil_tooling.bin.vrg_vm."
    with (
        patch(mod + "link_claude_dirs"),
        patch(mod + "copy_claude_config"),
        patch(mod + "inject_credentials"),
        patch(mod + "inject_forge_access"),
        patch(mod + "inject_trusted_authors"),
        patch(mod + "inject_shared_paths"),
        patch(mod + "install_tooling"),
        patch(mod + "check_tooling"),
        patch(mod + "update_tooling"),
        patch(mod + "update_plugins"),
        patch(mod + "prune_cache_images"),
        patch(mod + "_require_host_settings", return_value=True),
        patch("vergil_tooling.lib.vm_packages.dev_ref", return_value=None),
    ):
        yield


@pytest.fixture()
def config_file(tmp_path: Path) -> Path:
    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent("""\
        default_identity = "vergil"
        vergil = "v2.0"

        projects_dir = "/home/user/projects"
        [identities.vergil]
        vm_instance = "vergil-agent"
        auth_type = "app"
        app_id = 12345
        private_key_path = "~/.config/vergil/keys/vergil-agent.pem"
    """)
    )
    return p


@pytest.fixture()
def config_file_model(tmp_path: Path) -> Path:
    p = tmp_path / "identities-model.toml"
    p.write_text(
        textwrap.dedent("""\
        default_identity = "vergil"
        vergil = "v2.0"

        projects_dir = "/home/user/projects"
        [identities.vergil]
        vm_instance = "vergil-agent"
        model = "sonnet"
    """)
    )
    return p


@pytest.fixture()
def config_file_two(tmp_path: Path) -> Path:
    """Two identities so identity-selection tests can assert a non-default choice."""
    p = tmp_path / "identities-two.toml"
    p.write_text(
        textwrap.dedent("""\
        default_identity = "vergil"
        vergil = "v2.0"

        projects_dir = "/home/user/projects"
        [identities.vergil]
        vm_instance = "vergil-agent"

        [identities.audit]
        vm_instance = "audit-agent"
    """)
    )
    return p


@pytest.fixture()
def config_file_top_model(tmp_path: Path) -> Path:
    p = tmp_path / "identities-top-model.toml"
    p.write_text(
        textwrap.dedent("""\
        default_identity = "vergil"
        vergil = "v2.0"
        model = "opus"

        projects_dir = "/home/user/projects"
        [identities.vergil]
        vm_instance = "vergil-agent"
    """)
    )
    return p


def test_recover_handle_prefers_sidecar(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "vergil_tooling.bin.vrg_vm.read_instance_meta",
        lambda inst: {"schema": 1, "identity": "vergil-user", "org": "o", "repo": "r", "name": ""},
    )
    assert recover_handle("mangled-abc123") == ("vergil-user", "o", "r", None)


def test_recover_handle_falls_back_to_parse_for_legacy_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("vergil_tooling.bin.vrg_vm.read_instance_meta", lambda inst: None)
    assert recover_handle("vergil-user.acme.widgets") == ("vergil-user", "acme", "widgets", None)


def test_recover_handle_falls_back_to_parse_for_base_box(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("vergil_tooling.bin.vrg_vm.read_instance_meta", lambda inst: None)
    assert recover_handle("vergil-user") == ("vergil-user", None, None, None)


def test_recover_handle_roundtrips_named_instance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    from vergil_tooling.bin.vrg_vm import recover_handle
    from vergil_tooling.lib.lima import write_instance_meta

    inst = "vergil-user.lmf.mq.cloud-x86"
    (tmp_path / ".lima" / inst).mkdir(parents=True)  # limactl create made this
    write_instance_meta(inst, "vergil-user", "lmf", "mq", "cloud-x86")
    assert recover_handle(inst) == ("vergil-user", "lmf", "mq", "cloud-x86")


def test_recover_handle_default_instance_name_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    from vergil_tooling.bin.vrg_vm import recover_handle
    from vergil_tooling.lib.lima import write_instance_meta

    inst = "vergil-user.lmf.mq"
    (tmp_path / ".lima" / inst).mkdir(parents=True)  # limactl create made this
    write_instance_meta(inst, "vergil-user", "lmf", "mq")
    assert recover_handle(inst) == ("vergil-user", "lmf", "mq", None)


def test_recover_handle_parse_fallback_no_sidecar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    from vergil_tooling.bin.vrg_vm import recover_handle

    assert recover_handle("vergil-user.lmf.mq") == ("vergil-user", "lmf", "mq", None)


def _stub_target(
    *, dedicated: bool, identity_name: str, org: str | None, repo: str | None, instance: str
) -> Target:
    spec = types.SimpleNamespace(
        dedicated=dedicated,
        cpus=4,
        memory="8GiB",
        disk="100GiB",
        packages=[],
        apt_repos=[],
        vagrant_plugins=[],
        port_forwards=[],
        nested=False,
    )
    identity = types.SimpleNamespace(cpus=4, memory="8GiB", disk="100GiB", forge_token_path="")
    return cast(
        "Target",
        types.SimpleNamespace(
            spec=spec,
            identity=identity,
            config=types.SimpleNamespace(projects_dir="/home/user/projects"),
            identity_name=identity_name,
            org=org,
            repo=repo,
            instance=instance,
            fingerprint="fp",
            instance_name_arg=None,
        ),
    )


def test_create_from_target_writes_sidecar_for_dedicated(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[tuple[object, ...]] = []
    monkeypatch.setattr("vergil_tooling.bin.vrg_vm.create_vm", lambda *a, **k: None)
    monkeypatch.setattr("vergil_tooling.bin.vrg_vm.write_instance_meta", lambda *a: calls.append(a))
    target = _stub_target(
        dedicated=True,
        identity_name="vergil-user",
        org="acme",
        repo="widgets",
        instance="vergil-user.acme.widgets",
    )
    _create_from_target(target, tmp_path / "t.yaml")
    assert calls == [("vergil-user.acme.widgets", "vergil-user", "acme", "widgets", None)]


def test_create_from_target_skips_sidecar_for_base(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[tuple[str, ...]] = []
    monkeypatch.setattr("vergil_tooling.bin.vrg_vm.create_vm", lambda *a, **k: None)
    monkeypatch.setattr("vergil_tooling.bin.vrg_vm.write_instance_meta", lambda *a: calls.append(a))
    target = _stub_target(
        dedicated=False,
        identity_name="vergil-user",
        org=None,
        repo=None,
        instance="vergil-agent",
    )
    _create_from_target(target, tmp_path / "t.yaml")
    assert calls == []


class TestNoSubcommand:
    def test_prints_help_and_returns_1(self) -> None:
        assert main([]) == 1


class TestCreate:
    @patch("vergil_tooling.bin.vrg_vm.stop_vm")
    @patch("vergil_tooling.bin.vrg_vm.install_tooling")
    @patch("vergil_tooling.bin.vrg_vm.inject_credentials")
    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.create_vm")
    @patch("vergil_tooling.bin.vrg_vm.fetch_template")
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="")
    def test_create_full_flow(
        self,
        _status: MagicMock,
        mock_fetch: MagicMock,
        mock_create: MagicMock,
        mock_start: MagicMock,
        mock_inject: MagicMock,
        mock_install: MagicMock,
        mock_stop: MagicMock,
        config_file: Path,
        tmp_path: Path,
    ) -> None:
        template = tmp_path / "template.yaml"
        template.write_text("cpus: 4")
        mock_fetch.return_value = template

        result = main(["create", "--config", str(config_file)])
        assert result == 0

        mock_fetch.assert_called_once_with("v2.0")
        mock_create.assert_called_once()
        mock_inject.assert_called_once()
        mock_install.assert_called_once()
        # The provisioning start plus the post-provision SSH cycle (#1463).
        assert mock_start.call_count == 2
        mock_stop.assert_called_once_with("vergil-agent")

    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_create_fails_if_exists(self, _status: MagicMock, config_file: Path) -> None:
        result = main(["create", "--config", str(config_file)])
        assert result == 1

    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="")
    def test_create_fails_without_projects_dir(self, _status: MagicMock, tmp_path: Path) -> None:
        p = tmp_path / "identities.toml"
        p.write_text(
            textwrap.dedent("""\
            vergil = "v2.0"

            [identities.vergil]
            vm_instance = "vergil-agent"
        """)
        )
        result = main(["create", "--config", str(p)])
        assert result == 1

    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="")
    def test_missing_projects_dir_refused(
        self, _status: MagicMock, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        p = tmp_path / "identities.toml"
        p.write_text('vergil = "v2.0"\n\n[identities.vergil]\nvm_instance = "vergil-agent"\n')
        assert main(["create", "--config", str(p)]) == 1
        assert "top-level projects_dir" in capsys.readouterr().err

    @patch("vergil_tooling.bin.vrg_vm.stop_vm")
    @patch("vergil_tooling.bin.vrg_vm.install_tooling")
    @patch("vergil_tooling.bin.vrg_vm.inject_credentials")
    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.create_vm")
    @patch("vergil_tooling.bin.vrg_vm.fetch_template")
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="")
    def test_create_custom_tag(
        self,
        _status: MagicMock,
        mock_fetch: MagicMock,
        _create: MagicMock,
        _start: MagicMock,
        _inject: MagicMock,
        mock_install: MagicMock,
        _stop: MagicMock,
        config_file: Path,
        tmp_path: Path,
    ) -> None:
        template = tmp_path / "template.yaml"
        template.write_text("cpus: 4")
        mock_fetch.return_value = template

        main(["create", "--config", str(config_file), "--tag", "v3.0"])
        mock_fetch.assert_called_once_with("v3.0")
        mock_install.assert_called_once_with(ANY, "v2.0")
        _assert_transport(mock_install, "vergil-agent")

    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="")
    def test_create_fails_without_vergil_version(self, _status: MagicMock, tmp_path: Path) -> None:
        p = tmp_path / "identities.toml"
        p.write_text(
            textwrap.dedent("""\
            projects_dir = "/home/user/projects"
            [identities.vergil]
            vm_instance = "vergil-agent"
        """)
        )
        with pytest.raises(SystemExit):
            main(["create", "--config", str(p)])

    @patch("vergil_tooling.bin.vrg_vm.stop_vm")
    @patch("vergil_tooling.bin.vrg_vm.install_tooling")
    @patch("vergil_tooling.bin.vrg_vm.inject_credentials")
    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.create_vm")
    @patch("vergil_tooling.bin.vrg_vm.fetch_template")
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="")
    def test_create_uses_identity_vergil_override(
        self,
        _status: MagicMock,
        mock_fetch: MagicMock,
        _create: MagicMock,
        _start: MagicMock,
        _inject: MagicMock,
        mock_install: MagicMock,
        _stop: MagicMock,
        tmp_path: Path,
    ) -> None:
        p = tmp_path / "identities.toml"
        p.write_text(
            textwrap.dedent("""\
            vergil = "v2.0"

            projects_dir = "/home/user/projects"
            [identities.vergil]
            vm_instance = "vergil-agent"
            vergil = "v2.2"
        """)
        )
        template = tmp_path / "template.yaml"
        template.write_text("cpus: 4")
        mock_fetch.return_value = template

        main(["create", "--config", str(p)])
        mock_fetch.assert_called_once_with("v2.2")
        mock_install.assert_called_once_with(ANY, "v2.2")
        _assert_transport(mock_install, "vergil-agent")

    @patch("vergil_tooling.bin.vrg_vm.stop_vm")
    @patch("vergil_tooling.bin.vrg_vm.install_tooling")
    @patch("vergil_tooling.bin.vrg_vm.inject_credentials")
    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.create_vm")
    @patch("vergil_tooling.bin.vrg_vm.fetch_template")
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="")
    def test_create_uses_vergil_vm_for_tag(
        self,
        _status: MagicMock,
        mock_fetch: MagicMock,
        _create: MagicMock,
        _start: MagicMock,
        _inject: MagicMock,
        mock_install: MagicMock,
        _stop: MagicMock,
        tmp_path: Path,
    ) -> None:
        p = tmp_path / "identities.toml"
        p.write_text(
            textwrap.dedent("""\
            vergil = "v2.0"
            vergil-vm = "v2.1"

            projects_dir = "/home/user/projects"
            [identities.vergil]
            vm_instance = "vergil-agent"
        """)
        )
        template = tmp_path / "template.yaml"
        template.write_text("cpus: 4")
        mock_fetch.return_value = template

        main(["create", "--config", str(p)])
        mock_fetch.assert_called_once_with("v2.1")
        mock_install.assert_called_once_with(ANY, "v2.0")
        _assert_transport(mock_install, "vergil-agent")

    @patch("vergil_tooling.bin.vrg_vm.stop_vm")
    @patch("vergil_tooling.bin.vrg_vm.install_tooling")
    @patch("vergil_tooling.bin.vrg_vm.inject_credentials")
    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.create_vm")
    @patch("vergil_tooling.bin.vrg_vm.fetch_template")
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="")
    def test_create_passes_resource_overrides(
        self,
        _status: MagicMock,
        mock_fetch: MagicMock,
        mock_create: MagicMock,
        _start: MagicMock,
        _inject: MagicMock,
        _install: MagicMock,
        _stop: MagicMock,
        tmp_path: Path,
    ) -> None:
        p = tmp_path / "identities.toml"
        p.write_text(
            textwrap.dedent("""\
            vergil = "v2.0"

            projects_dir = "/home/user/projects"
            [identities.vergil]
            vm_instance = "vergil-agent"
            cpus = 12
            memory = "32GiB"
            disk = "100GiB"
        """)
        )
        template = tmp_path / "template.yaml"
        template.write_text("cpus: 4")
        mock_fetch.return_value = template

        result = main(["create", "--config", str(p)])
        assert result == 0
        mock_create.assert_called_once_with(
            "vergil-agent",
            template,
            "/home/user/projects",
            cpus=12,
            memory="32GiB",
            disk="100GiB",
            forge_network=False,
        )


class TestStart:
    # The start pipeline includes a fail_fast update-plugins stage; mock it so
    # the pipeline tests don't reach the real claude/limactl call.
    @pytest.fixture(autouse=True)
    def _mock_update_plugins(self) -> Iterator[MagicMock | AsyncMock]:
        with patch("vergil_tooling.bin.vrg_vm.update_plugins") as m:
            yield m

    @patch("vergil_tooling.bin.vrg_vm.copy_claude_config")
    @patch("vergil_tooling.bin.vrg_vm.update_tooling")
    @patch("vergil_tooling.bin.vrg_vm.inject_credentials")
    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.vm_age_days", return_value=1.0)
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Stopped")
    def test_start_and_inject(
        self,
        _status: MagicMock,
        _age: MagicMock,
        mock_start: MagicMock,
        mock_inject: MagicMock,
        mock_update: MagicMock,
        mock_copy: MagicMock,
        config_file: Path,
    ) -> None:
        result = main(["start", "--config", str(config_file)])
        assert result == 0
        mock_start.assert_called_once_with("vergil-agent", timeout="30m")
        mock_inject.assert_called_once()
        mock_update.assert_called_once()
        mock_copy.assert_called_once()

    @patch("vergil_tooling.bin.vrg_vm.copy_claude_config")
    @patch("vergil_tooling.bin.vrg_vm.update_tooling")
    @patch("vergil_tooling.bin.vrg_vm.inject_credentials")
    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.vm_age_days", return_value=1.0)
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Stopped")
    def test_start_custom_timeout(
        self,
        _status: MagicMock,
        _age: MagicMock,
        mock_start: MagicMock,
        _inject: MagicMock,
        _update: MagicMock,
        _copy: MagicMock,
        config_file: Path,
    ) -> None:
        result = main(["start", "--config", str(config_file), "--timeout", "1h"])
        assert result == 0
        mock_start.assert_called_once_with("vergil-agent", timeout="1h")

    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="")
    def test_start_fails_if_not_created(self, _status: MagicMock, config_file: Path) -> None:
        result = main(["start", "--config", str(config_file)])
        assert result == 1


class TestStartStaleness:
    @pytest.fixture(autouse=True)
    def _mock_update_plugins(self) -> Iterator[MagicMock | AsyncMock]:
        with patch("vergil_tooling.bin.vrg_vm.update_plugins") as m:
            yield m

    @patch("vergil_tooling.bin.vrg_vm.copy_claude_config")
    @patch("vergil_tooling.bin.vrg_vm.update_tooling")
    @patch("vergil_tooling.bin.vrg_vm.inject_credentials")
    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.vm_age_days", return_value=9.0)
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Stopped")
    def test_start_rejects_stale_vm(
        self,
        _status: MagicMock,
        _age: MagicMock,
        _start: MagicMock,
        _inject: MagicMock,
        _update: MagicMock,
        _copy: MagicMock,
        config_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        result = main(["start", "--config", str(config_file)])
        assert result == 1
        captured = capsys.readouterr()
        assert "9 days old" in captured.err
        assert "--allow-stale-vm" in captured.err

    @patch("vergil_tooling.bin.vrg_vm.copy_claude_config")
    @patch("vergil_tooling.bin.vrg_vm.update_tooling")
    @patch("vergil_tooling.bin.vrg_vm.inject_credentials")
    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.vm_age_days", return_value=9.0)
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Stopped")
    def test_start_allows_stale_with_override(
        self,
        _status: MagicMock,
        _age: MagicMock,
        mock_start: MagicMock,
        mock_inject: MagicMock,
        _update: MagicMock,
        _copy: MagicMock,
        config_file: Path,
    ) -> None:
        result = main(["start", "--config", str(config_file), "--allow-stale-vm"])
        assert result == 0
        mock_start.assert_called_once()

    @patch("vergil_tooling.bin.vrg_vm.copy_claude_config")
    @patch("vergil_tooling.bin.vrg_vm.update_tooling")
    @patch("vergil_tooling.bin.vrg_vm.inject_credentials")
    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.vm_age_days", return_value=1.0)
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Stopped")
    def test_start_passes_fresh_vm(
        self,
        _status: MagicMock,
        _age: MagicMock,
        mock_start: MagicMock,
        _inject: MagicMock,
        _update: MagicMock,
        _copy: MagicMock,
        config_file: Path,
    ) -> None:
        result = main(["start", "--config", str(config_file)])
        assert result == 0
        mock_start.assert_called_once()

    @patch("vergil_tooling.bin.vrg_vm.copy_claude_config")
    @patch("vergil_tooling.bin.vrg_vm.update_tooling")
    @patch("vergil_tooling.bin.vrg_vm.inject_credentials")
    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.vm_age_days", return_value=1.0)
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Stopped")
    def test_start_calls_auto_update(
        self,
        _status: MagicMock,
        _age: MagicMock,
        _start: MagicMock,
        _inject: MagicMock,
        mock_update: MagicMock,
        _copy: MagicMock,
        config_file: Path,
    ) -> None:
        main(["start", "--config", str(config_file)])
        mock_update.assert_called_once()

    @patch("vergil_tooling.bin.vrg_vm.copy_claude_config")
    @patch("vergil_tooling.bin.vrg_vm.update_tooling")
    @patch("vergil_tooling.bin.vrg_vm.inject_credentials")
    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.vm_age_days", return_value=1.0)
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Stopped")
    def test_start_copies_claude_config(
        self,
        _status: MagicMock,
        _age: MagicMock,
        _start: MagicMock,
        _inject: MagicMock,
        _update: MagicMock,
        mock_copy: MagicMock,
        config_file: Path,
    ) -> None:
        main(["start", "--config", str(config_file)])
        mock_copy.assert_called_once()


class TestStop:
    @patch("vergil_tooling.bin.vrg_vm.stop_vm")
    def test_stop(self, mock_stop: MagicMock, config_file: Path) -> None:
        result = main(["stop", "--config", str(config_file)])
        assert result == 0
        mock_stop.assert_called_once_with("vergil-agent")

    @patch("vergil_tooling.bin.vrg_vm.stop_vm")
    def test_global_identity_and_config_before_subcommand(
        self, mock_stop: MagicMock, config_file_two: Path
    ) -> None:
        # --identity/--config are accepted globally (before the subcommand) for
        # every verb, not just session — and the global value is honored, not
        # clobbered by the subparser's default.
        result = main(["--identity", "audit", "--config", str(config_file_two), "stop"])
        assert result == 0
        mock_stop.assert_called_once_with("audit-agent")


def _pipeline_spy(calls: list[list[str]], order: list[str] | None = None) -> Any:
    """Wrap ``progress.run_pipeline``: record each run's stage names, then run for real.

    ``order``, when given, also gets a ``"pipeline"`` entry per run, so a test can
    place the pipeline relative to other calls.
    """
    real = progress.run_pipeline

    def spy(ctx: Any, stages: Any, **kwargs: Any) -> int:
        calls.append([s.name for s in stages])
        if order is not None:
            order.append("pipeline")
        return real(ctx, stages, **kwargs)

    return spy


_RESTART_FAILURES = [
    ("vergil_tooling.bin.vrg_vm.update_tooling", 0),  # warn-mode stage
    ("vergil_tooling.bin.vrg_vm.update_plugins", 1),  # fail-fast stage
]
# The instant the run-log clock reads (progress.RunLog stamps the log name with it).
_PINNED_INSTANT = datetime(2026, 12, 21, 13, 29, 52)  # noqa: DTZ001


def _clock_at(instant: datetime) -> contextlib.ExitStack:
    """Pin the clocks a run reads so its output is reproducible.

    The run-log clock is patched to read *instant* (RunLog stamps the log name
    with it), and the stage timers are patched so every elapsed reads 0.0s.
    Only ``monotonic`` is pinned; the rest of ``time`` (sleep and so on) still
    runs for real.
    """
    clock = MagicMock()
    clock.now.return_value = instant
    timer = MagicMock(wraps=time)
    timer.monotonic.return_value = 0.0
    with contextlib.ExitStack() as stack:
        stack.enter_context(patch("vergil_tooling.lib.progress.datetime", clock))
        stack.enter_context(patch("vergil_tooling.lib.progress.time", timer))
        return stack.pop_all()


class TestRestart:
    @patch("vergil_tooling.bin.vrg_vm.inject_credentials")
    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.stop_vm")
    @patch("vergil_tooling.bin.vrg_vm.vm_age_days", return_value=1.0)
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_restart(
        self,
        _status: MagicMock,
        _age: MagicMock,
        mock_stop: MagicMock,
        mock_start: MagicMock,
        mock_inject: MagicMock,
        config_file: Path,
    ) -> None:
        result = main(["restart", "--config", str(config_file)])
        assert result == 0
        mock_stop.assert_called_once_with("vergil-agent")
        mock_start.assert_called_once()
        mock_inject.assert_called_once()

    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.stop_vm")
    @patch("vergil_tooling.bin.vrg_vm.vm_age_days", return_value=1.0)
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_restart_runs_the_start_stages_after_stop(
        self,
        _status: MagicMock,
        _age: MagicMock,
        mock_stop: MagicMock,
        mock_start: MagicMock,
        config_file: Path,
    ) -> None:
        order: list[str] = []
        mock_stop.side_effect = lambda _i: order.append("stop")
        calls: list[list[str]] = []
        with patch(
            "vergil_tooling.lib.progress.run_pipeline", side_effect=_pipeline_spy(calls, order)
        ):
            assert main(["restart", "--config", str(config_file)]) == 0
        assert order == ["stop", "pipeline"]
        assert calls == [[s.name for s in vrg_vm._start_stages()]]
        mock_start.assert_called_once()

    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.stop_vm")
    @patch("vergil_tooling.bin.vrg_vm.vm_age_days", return_value=1.0)
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_restart_prints_restarting_line_not_starting(
        self,
        _status: MagicMock,
        _age: MagicMock,
        _stop: MagicMock,
        _start: MagicMock,
        config_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        assert main(["restart", "--config", str(config_file)]) == 0
        out = capsys.readouterr().out
        assert "Restarting VM 'vergil-agent' (identity: vergil)..." in out
        assert "Starting VM" not in out

    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.stop_vm")
    @patch("vergil_tooling.bin.vrg_vm.vm_age_days", return_value=1.0)
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_restart_and_start_run_the_same_stages(
        self,
        _status: MagicMock,
        _age: MagicMock,
        _stop: MagicMock,
        _start: MagicMock,
        config_file: Path,
    ) -> None:
        # Guards against drift: restart must run exactly the stages start runs.
        start_calls: list[list[str]] = []
        restart_calls: list[list[str]] = []
        with patch(
            "vergil_tooling.lib.progress.run_pipeline", side_effect=_pipeline_spy(start_calls)
        ):
            assert main(["start", "--config", str(config_file)]) == 0
        with patch(
            "vergil_tooling.lib.progress.run_pipeline", side_effect=_pipeline_spy(restart_calls)
        ):
            assert main(["restart", "--config", str(config_file)]) == 0
        expected = [s.name for s in vrg_vm._start_stages()]
        assert start_calls == [expected]
        assert restart_calls == [expected]

    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.stop_vm")
    @patch("vergil_tooling.bin.vrg_vm.vm_age_days", return_value=9999.0)
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_restart_refuses_stale_vm_before_stopping(
        self,
        _status: MagicMock,
        _age: MagicMock,
        mock_stop: MagicMock,
        mock_start: MagicMock,
        config_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        assert main(["restart", "--config", str(config_file)]) == 1
        mock_stop.assert_not_called()
        mock_start.assert_not_called()
        err = capsys.readouterr().err
        assert "vrg-vm restart --allow-stale-vm" in err
        assert "vrg-vm start" not in err

    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.stop_vm")
    @patch("vergil_tooling.bin.vrg_vm.vm_age_days", return_value=9999.0)
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_restart_honours_allow_stale_vm(
        self,
        _status: MagicMock,
        _age: MagicMock,
        mock_stop: MagicMock,
        mock_start: MagicMock,
        config_file: Path,
    ) -> None:
        result = main(["restart", "--config", str(config_file), "--allow-stale-vm"])
        assert result == 0
        mock_stop.assert_called_once_with("vergil-agent")
        mock_start.assert_called_once()

    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.stop_vm")
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="")
    def test_restart_missing_vm_does_not_stop(
        self,
        _status: MagicMock,
        mock_stop: MagicMock,
        mock_start: MagicMock,
        config_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        assert main(["restart", "--config", str(config_file)]) == 1
        mock_stop.assert_not_called()
        mock_start.assert_not_called()
        assert "does not exist" in capsys.readouterr().err

    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.stop_vm")
    @patch("vergil_tooling.bin.vrg_vm.vm_age_days", return_value=1.0)
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_restart_host_settings_refusal_does_not_stop(
        self,
        _status: MagicMock,
        _age: MagicMock,
        mock_stop: MagicMock,
        mock_start: MagicMock,
        config_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        with patch("vergil_tooling.bin.vrg_vm._require_host_settings", return_value=False):
            assert main(["restart", "--config", str(config_file)]) == 1
        mock_stop.assert_not_called()
        mock_start.assert_not_called()

    @pytest.mark.parametrize(("failing", "exit_code"), _RESTART_FAILURES)
    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.stop_vm")
    @patch("vergil_tooling.bin.vrg_vm.vm_age_days", return_value=1.0)
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_restart_exit_and_summary_match_start(
        self,
        _status: MagicMock,
        _age: MagicMock,
        _stop: MagicMock,
        _start: MagicMock,
        failing: str,
        exit_code: int,
        config_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        def run(verb: str) -> tuple[int, str]:
            # Both runs read the same pinned clocks: the log stamp (vrg-vm-<stamp>.log)
            # and the stage timers (every elapsed reads 0.0s), so the comparison is exact.
            with _clock_at(_PINNED_INSTANT), patch(failing, side_effect=RuntimeError("boom")):
                rc = main([verb, "--config", str(config_file)])
            captured = capsys.readouterr()
            return rc, captured.out + captured.err

        start_rc, start_out = run("start")
        restart_rc, restart_out = run("restart")
        assert start_rc == restart_rc == exit_code
        # Only the verb may differ: the opening "Restarting VM" line and the
        # "vrg-vm restart" pipeline label. Everything else, the summary included,
        # must read the same as start's.
        normalised = restart_out.replace("Restarting VM", "Starting VM").replace(
            "vrg-vm restart", "vrg-vm start"
        )
        assert normalised == start_out

    @pytest.mark.parametrize(("failing", "exit_code"), _RESTART_FAILURES)
    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.stop_vm")
    @patch("vergil_tooling.bin.vrg_vm.vm_age_days", return_value=1.0)
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_restart_summary_matches_start_across_a_second_boundary(
        self,
        _status: MagicMock,
        _age: MagicMock,
        _stop: MagicMock,
        _start: MagicMock,
        failing: str,
        exit_code: int,
        config_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        # Start reads :52 and restart reads :53, so their log names differ by
        # the stamp alone (#5920). Only that stamp is normalised; the rest is exact.
        def run(verb: str, instant: datetime) -> tuple[int, str]:
            with _clock_at(instant), patch(failing, side_effect=RuntimeError("boom")):
                rc = main([verb, "--config", str(config_file)])
            captured = capsys.readouterr()
            return rc, captured.out + captured.err

        start_at = _PINNED_INSTANT
        restart_at = _PINNED_INSTANT + timedelta(seconds=1)
        start_rc, start_out = run("start", start_at)
        restart_rc, restart_out = run("restart", restart_at)
        assert start_rc == restart_rc == exit_code
        start_stamp = start_at.strftime("%Y%m%d-%H%M%S")
        restart_stamp = restart_at.strftime("%Y%m%d-%H%M%S")
        assert start_stamp != restart_stamp
        assert f"vrg-vm-{start_stamp}.log" in start_out
        assert f"vrg-vm-{restart_stamp}.log" in restart_out
        normalised = (
            restart_out.replace("Restarting VM", "Starting VM")
            .replace("vrg-vm restart", "vrg-vm start")
            .replace(restart_stamp, start_stamp)
        )
        assert normalised == start_out


_GIB = 1024**3

_UPDATE_CONFIG = IdentityConfig(identities={}, projects_dir="/projects", shared_root="/shared")


class TestGrowDisk:
    """`vrg-vm grow-disk` (#5030): stop, `limactl edit --disk`, start; never shrink."""

    @pytest.fixture()
    def lima(self) -> Iterator[dict[str, MagicMock | AsyncMock]]:
        mod = "vergil_tooling.bin.vrg_vm."
        names = (
            "vm_status",
            "vm_disk_bytes",
            "stop_vm",
            "edit_disk",
            "start_vm",
            "inject_credentials",
            "inject_forge_access",
            "inject_trusted_authors",
            "inject_shared_paths",
            "root_fs_bytes",
            "read_fingerprint",
            "stamp_fingerprint",
        )
        patches = {n: patch(mod + n) for n in names}
        mocks = {n: p.start() for n, p in patches.items()}
        mocks["vm_status"].return_value = "Running"
        mocks["root_fs_bytes"].return_value = 99 * _GIB
        yield mocks
        for p in patches.values():
            p.stop()

    def test_grows_the_base_vm_to_its_configured_size(
        self, lima: dict[str, MagicMock], config_file: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # The base VM is configured at the 100GiB default and has a 50GiB disk.
        lima["vm_disk_bytes"].side_effect = [50 * _GIB, 100 * _GIB]
        order = MagicMock()
        for n in ("stop_vm", "edit_disk", "start_vm", "inject_credentials"):
            order.attach_mock(lima[n], n)
        assert main(["grow-disk", "--config", str(config_file)]) == 0
        assert [c[0] for c in order.mock_calls] == [
            "stop_vm",
            "edit_disk",
            "start_vm",
            "inject_credentials",
        ]
        lima["stop_vm"].assert_called_once_with("vergil-agent")
        lima["edit_disk"].assert_called_once_with("vergil-agent", 100)
        lima["start_vm"].assert_called_once_with("vergil-agent", timeout="30m")
        out = capsys.readouterr().out
        assert "from 50GiB to 100GiB" in out
        assert "disk grown to 100GiB; root filesystem is 99GiB" in out
        # The base VM carries no fingerprint: nothing is read or stamped.
        lima["read_fingerprint"].assert_not_called()
        lima["stamp_fingerprint"].assert_not_called()

    def test_grow_delivers_forge_access_again(
        self, lima: dict[str, MagicMock], forge_config_file: Path
    ) -> None:
        lima["vm_disk_bytes"].side_effect = [50 * _GIB, 100 * _GIB]
        assert main(["grow-disk", "--config", str(forge_config_file)]) == 0
        lima["inject_forge_access"].assert_called_once()
        _assert_transport(lima["inject_forge_access"], "vergil-agent")

    def test_refuses_a_shrink(
        self, lima: dict[str, MagicMock], config_file: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        lima["vm_disk_bytes"].return_value = 200 * _GIB
        assert main(["grow-disk", "--config", str(config_file)]) == 1
        err = capsys.readouterr().err
        assert "has a 200GiB disk, larger than its configured 100GiB" in err
        assert "never shrink" in err
        assert "vrg-vm rebuild --identity vergil" in err
        lima["stop_vm"].assert_not_called()
        lima["edit_disk"].assert_not_called()
        lima["start_vm"].assert_not_called()

    def test_nothing_to_do_at_the_configured_size(
        self, lima: dict[str, MagicMock], config_file: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        lima["vm_disk_bytes"].return_value = 100 * _GIB
        assert main(["grow-disk", "--config", str(config_file)]) == 0
        assert "nothing to grow" in capsys.readouterr().out
        lima["stop_vm"].assert_not_called()
        lima["edit_disk"].assert_not_called()
        # The base VM carries no fingerprint: nothing is read or stamped.
        lima["read_fingerprint"].assert_not_called()
        lima["stamp_fingerprint"].assert_not_called()

    def test_refuses_a_vm_that_does_not_exist(
        self, lima: dict[str, MagicMock], config_file: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        lima["vm_status"].return_value = ""
        assert main(["grow-disk", "--config", str(config_file)]) == 1
        assert "does not exist" in capsys.readouterr().err
        lima["vm_disk_bytes"].assert_not_called()

    def test_refuses_when_lima_reports_no_size(
        self, lima: dict[str, MagicMock], config_file: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        lima["vm_disk_bytes"].return_value = None
        assert main(["grow-disk", "--config", str(config_file)]) == 1
        assert "reports no disk size" in capsys.readouterr().err
        lima["stop_vm"].assert_not_called()

    def test_a_failed_edit_says_the_vm_is_stopped(
        self, lima: dict[str, MagicMock], config_file: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        lima["vm_disk_bytes"].return_value = 50 * _GIB
        lima["edit_disk"].side_effect = subprocess.CalledProcessError(1, "limactl")
        assert main(["grow-disk", "--config", str(config_file)]) == 1
        err = capsys.readouterr().err
        assert "the VM is stopped" in err
        assert "vrg-vm start --identity vergil" in err
        lima["start_vm"].assert_not_called()

    def test_a_failed_start_is_reported(
        self, lima: dict[str, MagicMock], config_file: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        lima["vm_disk_bytes"].return_value = 50 * _GIB
        lima["start_vm"].side_effect = subprocess.CalledProcessError(1, "limactl")
        assert main(["grow-disk", "--config", str(config_file)]) == 1
        assert "starting it failed" in capsys.readouterr().err

    def test_fails_when_lima_does_not_report_the_new_size(
        self, lima: dict[str, MagicMock], config_file: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        lima["vm_disk_bytes"].side_effect = [50 * _GIB, 50 * _GIB]
        assert main(["grow-disk", "--config", str(config_file)]) == 1
        assert "reports 50GiB after the grow, not 100GiB" in capsys.readouterr().err

    def test_refuses_an_agent(
        self,
        lima: dict[str, MagicMock],
        config_file: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        monkeypatch.setattr(identity_mode, "any_agent_signal", lambda: True)
        assert main(["grow-disk", "--config", str(config_file)]) == 1
        assert "vrg-vm grow-disk is a human action" in capsys.readouterr().err
        lima["vm_status"].assert_not_called()

    def test_refuses_an_off_platform_box(
        self,
        lima: dict[str, MagicMock],
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        projects = tmp_path / "projects"
        _make_repo(projects, "lmf", "cloud", _OFF_PLATFORM_VM)
        cfg = _identities(tmp_path, projects)
        assert main(["grow-disk", "lmf/cloud", "--config", str(cfg)]) == 1
        assert "grows a Lima VM's disk" in capsys.readouterr().err
        lima["vm_status"].assert_not_called()

    def _dedicated(self, tmp_path: Path) -> tuple[Path, Target]:
        projects = tmp_path / "projects"
        _make_repo(projects, "lmf", "mq", _MQ_VM_SECTION)  # declares a 300GiB disk
        cfg = _identities(tmp_path, projects)
        return cfg, _resolve_target(_args(cfg, "lmf/mq"))

    def test_dedicated_disk_only_drift_is_restamped(
        self,
        lima: dict[str, MagicMock],
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        from dataclasses import replace

        from vergil_tooling.lib.vm_spec import spec_fingerprint

        cfg, target = self._dedicated(tmp_path)
        assert target.spec.disk == "300GiB"
        # Stamped when the VM was built at 200GiB: the disk is the only drift.
        lima["read_fingerprint"].return_value = spec_fingerprint(
            replace(target.spec, disk="200GiB")
        )
        lima["vm_disk_bytes"].side_effect = [200 * _GIB, 300 * _GIB]
        assert main(["grow-disk", "lmf/mq", "--config", str(cfg)]) == 0
        lima["edit_disk"].assert_called_once_with(target.instance, 300)
        stamped = lima["stamp_fingerprint"].call_args.args
        assert stamped[1] == target.fingerprint
        assert "fingerprint is re-stamped" in capsys.readouterr().out

    def test_dedicated_other_drift_is_left_for_a_rebuild(
        self,
        lima: dict[str, MagicMock],
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        cfg, _target = self._dedicated(tmp_path)
        lima["read_fingerprint"].return_value = "f" * 64  # some other spec
        lima["vm_disk_bytes"].side_effect = [200 * _GIB, 300 * _GIB]
        assert main(["grow-disk", "lmf/mq", "--config", str(cfg)]) == 0
        lima["stamp_fingerprint"].assert_not_called()
        err = capsys.readouterr().err
        assert "still differs from its spec in more than its disk" in err
        assert "vrg-vm rebuild lmf/mq" in err

    def test_dedicated_already_matching_is_left_alone(
        self,
        lima: dict[str, MagicMock],
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        cfg, target = self._dedicated(tmp_path)
        lima["read_fingerprint"].return_value = target.fingerprint
        lima["vm_disk_bytes"].side_effect = [200 * _GIB, 300 * _GIB]
        assert main(["grow-disk", "lmf/mq", "--config", str(cfg)]) == 0
        lima["stamp_fingerprint"].assert_not_called()
        assert "meets its spec." in capsys.readouterr().out

    def test_dedicated_unreachable_after_the_grow_fails(
        self,
        lima: dict[str, MagicMock],
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        from vergil_tooling.lib.vm_guest import VmUnreachableError

        cfg, _target = self._dedicated(tmp_path)
        lima["read_fingerprint"].side_effect = VmUnreachableError
        lima["vm_disk_bytes"].side_effect = [200 * _GIB, 300 * _GIB]
        assert main(["grow-disk", "lmf/mq", "--config", str(cfg)]) == 1
        assert "not reachable over SSH" in capsys.readouterr().err
        lima["stamp_fingerprint"].assert_not_called()

    # A dedicated VM already at its configured size (#5104): grown by hand, or
    # its re-stamp failed after a grow. Its disk is never touched.

    def _assert_disk_untouched(self, lima: dict[str, MagicMock]) -> None:
        lima["stop_vm"].assert_not_called()
        lima["edit_disk"].assert_not_called()
        lima["start_vm"].assert_not_called()

    def test_at_size_disk_only_drift_is_restamped(
        self,
        lima: dict[str, MagicMock],
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        from dataclasses import replace

        from vergil_tooling.lib.vm_spec import spec_fingerprint

        cfg, target = self._dedicated(tmp_path)
        # Built at 200GiB, then grown by hand to the configured 300GiB.
        lima["read_fingerprint"].return_value = spec_fingerprint(
            replace(target.spec, disk="200GiB")
        )
        lima["vm_disk_bytes"].return_value = 300 * _GIB
        assert main(["grow-disk", "lmf/mq", "--config", str(cfg)]) == 0
        self._assert_disk_untouched(lima)
        stamped = lima["stamp_fingerprint"].call_args.args
        assert stamped[1] == target.fingerprint
        out = capsys.readouterr().out
        assert "nothing to grow" in out
        assert "fingerprint is re-stamped" in out

    def test_at_size_drift_beyond_the_disk_is_left_for_a_rebuild(
        self,
        lima: dict[str, MagicMock],
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        from dataclasses import replace

        from vergil_tooling.lib.vm_spec import spec_fingerprint

        cfg, target = self._dedicated(tmp_path)
        # Built at 200GiB with another cpus count: the disk is not the only drift.
        lima["read_fingerprint"].return_value = spec_fingerprint(
            replace(target.spec, disk="200GiB", cpus=target.spec.cpus + 1)
        )
        lima["vm_disk_bytes"].return_value = 300 * _GIB
        assert main(["grow-disk", "lmf/mq", "--config", str(cfg)]) == 0
        self._assert_disk_untouched(lima)
        lima["stamp_fingerprint"].assert_not_called()
        err = capsys.readouterr().err
        assert "still differs from its spec in more than its disk" in err
        assert "vrg-vm rebuild lmf/mq" in err

    def test_at_size_a_stamp_at_a_larger_disk_is_not_restamped(
        self,
        lima: dict[str, MagicMock],
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        from dataclasses import replace

        from vergil_tooling.lib.vm_spec import spec_fingerprint

        cfg, target = self._dedicated(tmp_path)
        # Lima never shrinks a disk, so a stamp from a larger one is not disk-only drift.
        lima["read_fingerprint"].return_value = spec_fingerprint(
            replace(target.spec, disk="400GiB")
        )
        lima["vm_disk_bytes"].return_value = 300 * _GIB
        assert main(["grow-disk", "lmf/mq", "--config", str(cfg)]) == 0
        lima["stamp_fingerprint"].assert_not_called()
        assert "more than its disk" in capsys.readouterr().err

    def test_at_size_already_matching_is_left_alone(
        self,
        lima: dict[str, MagicMock],
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        cfg, target = self._dedicated(tmp_path)
        lima["read_fingerprint"].return_value = target.fingerprint
        lima["vm_disk_bytes"].return_value = 300 * _GIB
        assert main(["grow-disk", "lmf/mq", "--config", str(cfg)]) == 0
        lima["stamp_fingerprint"].assert_not_called()
        assert "meets its spec." in capsys.readouterr().out

    def test_at_size_a_missing_stamp_is_left_for_a_rebuild(
        self,
        lima: dict[str, MagicMock],
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        cfg, _target = self._dedicated(tmp_path)
        lima["read_fingerprint"].return_value = None
        lima["vm_disk_bytes"].return_value = 300 * _GIB
        assert main(["grow-disk", "lmf/mq", "--config", str(cfg)]) == 0
        lima["stamp_fingerprint"].assert_not_called()
        assert "more than its disk" in capsys.readouterr().err

    def test_at_size_a_stopped_vm_is_refused(
        self,
        lima: dict[str, MagicMock],
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        cfg, _target = self._dedicated(tmp_path)
        lima["vm_status"].return_value = "Stopped"
        lima["vm_disk_bytes"].return_value = 300 * _GIB
        assert main(["grow-disk", "lmf/mq", "--config", str(cfg)]) == 1
        self._assert_disk_untouched(lima)
        lima["read_fingerprint"].assert_not_called()
        lima["stamp_fingerprint"].assert_not_called()
        err = capsys.readouterr().err
        assert "is stopped, so its spec fingerprint cannot be checked" in err
        assert "vrg-vm start lmf/mq" in err

    def test_at_size_unreachable_fails(
        self,
        lima: dict[str, MagicMock],
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        from vergil_tooling.lib.vm_guest import VmUnreachableError

        cfg, _target = self._dedicated(tmp_path)
        lima["read_fingerprint"].side_effect = VmUnreachableError
        lima["vm_disk_bytes"].return_value = 300 * _GIB
        assert main(["grow-disk", "lmf/mq", "--config", str(cfg)]) == 1
        assert "not reachable over SSH" in capsys.readouterr().err
        lima["stamp_fingerprint"].assert_not_called()


# Invented logins only — never a real one in a fixture (spec 4.4).
_TRUSTED = TrustedAuthors(
    human=("example-human",),
    agents=("example-agent",),
    orgs={"example-org": OrgConfig(automation_app="example-org-automation")},
)


@pytest.fixture()
def trusted_config_file(tmp_path: Path) -> Path:
    p = tmp_path / "identities-trusted.toml"
    p.write_text(
        textwrap.dedent("""\
        default_identity = "vergil"
        vergil = "v2.0"
        projects_dir = "/home/user/projects"

        [trusted_authors]
        human = ["example-human"]
        agents = ["example-agent"]

        [orgs.example-org]
        automation_app = "example-org-automation"

        [identities.vergil]
        vm_instance = "vergil-agent"
        auth_type = "app"
        app_id = 12345
        private_key_path = "~/.config/vergil/keys/vergil-agent.pem"
    """)
    )
    return p


class TestTrustedAuthorsDelivery:
    """Every vrg-vm path that writes vergil config delivers the trusted authors (spec 4.4)."""

    @pytest.fixture(autouse=True)
    def mock_trusted(self) -> Iterator[MagicMock | AsyncMock]:
        with patch("vergil_tooling.bin.vrg_vm.inject_trusted_authors") as m:
            yield m

    @pytest.fixture()
    def mock_shared(self) -> Iterator[MagicMock | AsyncMock]:
        with patch("vergil_tooling.bin.vrg_vm.inject_shared_paths") as m:
            yield m

    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.vm_age_days", return_value=1.0)
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Stopped")
    def test_shared_paths_injected_with_trusted_authors_on_start(
        self,
        _status: MagicMock,
        _age: MagicMock,
        _start: MagicMock,
        mock_shared: MagicMock,
        trusted_config_file: Path,
    ) -> None:
        assert main(["start", "--config", str(trusted_config_file)]) == 0
        mock_shared.assert_called_once()
        _assert_transport(mock_shared, "vergil-agent")
        assert mock_shared.call_args.args[1:] == (None, "/home/user/projects")

    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.stop_vm")
    @patch("vergil_tooling.bin.vrg_vm.vm_age_days", return_value=1.0)
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_shared_paths_injected_with_trusted_authors_on_restart(
        self,
        _status: MagicMock,
        _age: MagicMock,
        _stop: MagicMock,
        _start: MagicMock,
        mock_shared: MagicMock,
        trusted_config_file: Path,
    ) -> None:
        assert main(["restart", "--config", str(trusted_config_file)]) == 0
        mock_shared.assert_called_once()

    @patch("vergil_tooling.bin.vrg_vm.get_tooling_version", return_value=None)
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_shared_paths_injected_with_trusted_authors_on_update(
        self,
        _status: MagicMock,
        _ver: MagicMock,
        mock_shared: MagicMock,
        trusted_config_file: Path,
    ) -> None:
        assert main(["update", "--config", str(trusted_config_file)]) == 0
        mock_shared.assert_called_once()

    @patch("vergil_tooling.bin.vrg_vm.stop_vm")
    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.create_vm")
    @patch("vergil_tooling.bin.vrg_vm.fetch_template")
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="")
    def test_shared_paths_injected_with_trusted_authors_on_create(
        self,
        _status: MagicMock,
        mock_fetch: MagicMock,
        _create: MagicMock,
        _start: MagicMock,
        _stop: MagicMock,
        mock_shared: MagicMock,
        trusted_config_file: Path,
        tmp_path: Path,
    ) -> None:
        template = tmp_path / "template.yaml"
        template.write_text("cpus: 4")
        mock_fetch.return_value = template
        assert main(["create", "--config", str(trusted_config_file)]) == 0
        mock_shared.assert_called_once()

    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.stop_vm")
    @patch("vergil_tooling.bin.vrg_vm.vm_age_days", return_value=1.0)
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_missing_shared_root_warns_naming_the_setting(
        self,
        _status: MagicMock,
        _age: MagicMock,
        _stop: MagicMock,
        _start: MagicMock,
        mock_shared: MagicMock,
        trusted_config_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        assert main(["restart", "--config", str(trusted_config_file)]) == 0
        # The credentials stage runs inside the pipeline, which routes its prints
        # through the progress renderer rather than the raw stderr.
        captured = capsys.readouterr()
        assert "no top-level shared_root" in captured.out + captured.err
        mock_shared.assert_called_once()

    @staticmethod
    def _assert_delivered(mock: MagicMock, instance: str, authors: TrustedAuthors | None) -> None:
        mock.assert_called_once()
        _assert_transport(mock, instance)
        assert mock.call_args.args[1] == authors

    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.vm_age_days", return_value=1.0)
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Stopped")
    def test_start_delivers_trusted_authors(
        self,
        _status: MagicMock,
        _age: MagicMock,
        _start: MagicMock,
        mock_trusted: MagicMock,
        trusted_config_file: Path,
    ) -> None:
        assert main(["start", "--config", str(trusted_config_file)]) == 0
        self._assert_delivered(mock_trusted, "vergil-agent", _TRUSTED)

    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.vm_age_days", return_value=1.0)
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Stopped")
    def test_start_removes_trusted_authors_when_host_has_none(
        self,
        _status: MagicMock,
        _age: MagicMock,
        _start: MagicMock,
        mock_trusted: MagicMock,
        config_file: Path,
    ) -> None:
        assert main(["start", "--config", str(config_file)]) == 0
        self._assert_delivered(mock_trusted, "vergil-agent", None)

    @patch("vergil_tooling.bin.vrg_vm.stop_vm")
    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.create_vm")
    @patch("vergil_tooling.bin.vrg_vm.fetch_template")
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="")
    def test_create_delivers_trusted_authors(
        self,
        _status: MagicMock,
        mock_fetch: MagicMock,
        _create: MagicMock,
        _start: MagicMock,
        _stop: MagicMock,
        mock_trusted: MagicMock,
        trusted_config_file: Path,
        tmp_path: Path,
    ) -> None:
        template = tmp_path / "template.yaml"
        template.write_text("cpus: 4")
        mock_fetch.return_value = template
        assert main(["create", "--config", str(trusted_config_file)]) == 0
        self._assert_delivered(mock_trusted, "vergil-agent", _TRUSTED)

    @patch("vergil_tooling.bin.vrg_vm.stop_vm")
    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.create_vm")
    @patch("vergil_tooling.bin.vrg_vm.fetch_template")
    @patch("vergil_tooling.bin.vrg_vm.delete_vm")
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_rebuild_delivers_trusted_authors(
        self,
        _status: MagicMock,
        _delete: MagicMock,
        mock_fetch: MagicMock,
        _create: MagicMock,
        _start: MagicMock,
        _stop: MagicMock,
        mock_trusted: MagicMock,
        trusted_config_file: Path,
        tmp_path: Path,
    ) -> None:
        template = tmp_path / "template.yaml"
        template.write_text("cpus: 4")
        mock_fetch.return_value = template
        assert main(["rebuild", "--config", str(trusted_config_file)]) == 0
        self._assert_delivered(mock_trusted, "vergil-agent", _TRUSTED)

    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.stop_vm")
    @patch("vergil_tooling.bin.vrg_vm.vm_age_days", return_value=1.0)
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_restart_delivers_trusted_authors(
        self,
        _status: MagicMock,
        _age: MagicMock,
        _stop: MagicMock,
        _start: MagicMock,
        mock_trusted: MagicMock,
        trusted_config_file: Path,
    ) -> None:
        assert main(["restart", "--config", str(trusted_config_file)]) == 0
        self._assert_delivered(mock_trusted, "vergil-agent", _TRUSTED)

    @patch("vergil_tooling.bin.vrg_vm.get_tooling_version", return_value=None)
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_update_delivers_trusted_authors(
        self,
        _status: MagicMock,
        _ver: MagicMock,
        mock_trusted: MagicMock,
        trusted_config_file: Path,
    ) -> None:
        assert main(["update", "--config", str(trusted_config_file)]) == 0
        self._assert_delivered(mock_trusted, "vergil-agent", _TRUSTED)

    @patch("vergil_tooling.bin.vrg_vm.get_tooling_version", return_value=None)
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_update_removes_trusted_authors_when_host_has_none(
        self,
        _status: MagicMock,
        _ver: MagicMock,
        mock_trusted: MagicMock,
        config_file: Path,
    ) -> None:
        assert main(["update", "--config", str(config_file)]) == 0
        self._assert_delivered(mock_trusted, "vergil-agent", None)

    @patch("vergil_tooling.bin.vrg_vm._off_platform_vms", return_value=[])
    @patch("vergil_tooling.bin.vrg_vm.get_tooling_version", return_value=None)
    @patch("vergil_tooling.bin.vrg_vm.list_vms")
    def test_update_all_delivers_trusted_authors(
        self,
        mock_list: MagicMock,
        _ver: MagicMock,
        _off: MagicMock,
        mock_trusted: MagicMock,
        trusted_config_file: Path,
    ) -> None:
        mock_list.return_value = [
            {"name": "vergil-agent", "status": "Running"},
            {"name": "vergil.acme.widgets", "status": "Running"},
        ]
        assert main(["update", "--all", "--config", str(trusted_config_file)]) == 0
        assert [c.args[1] for c in mock_trusted.call_args_list] == [_TRUSTED, _TRUSTED]
        assert [c.args[0].instance for c in mock_trusted.call_args_list] == [
            "vergil-agent",
            "vergil.acme.widgets",
        ]


@pytest.fixture()
def forge_config_file(tmp_path: Path) -> Path:
    """An identities.toml whose only identity is a forge identity (epic .github#1996)."""
    p = tmp_path / "identities-forge.toml"
    p.write_text(
        textwrap.dedent("""\
        default_identity = "vergil"
        vergil = "v2.0"
        projects_dir = "/home/user/projects"

        [identities.vergil]
        vm_instance = "vergil-agent"
        auth_type = "app"
        app_id = 12345
        private_key_path = "~/.config/vergil/keys/vergil-agent.pem"
        forge_token_path = "/home/user/.config/vergil/agent-user.token"
        forge_username = "agent-user"
    """)
    )
    return p


class TestForgeAccessDelivery:
    """Every Lima path that delivers the shared paths delivers the forge access too."""

    @pytest.fixture()
    def forge(self) -> Iterator[MagicMock | AsyncMock]:
        with patch("vergil_tooling.bin.vrg_vm.inject_forge_access") as m:
            yield m

    @staticmethod
    def _assert_delivered(mock: MagicMock, instance: str, *, forge_identity: bool) -> None:
        mock.assert_called_once()
        _assert_transport(mock, instance)
        identity, hosts, origin = mock.call_args.args[1:]
        assert bool(identity.forge_token_path) is forge_identity
        assert hosts == Path.home() / ".config" / "vergil" / "services-hosts"
        assert origin == Path.home() / ".config" / "vergil" / "services-forge-origin"
        assert mock.call_args.kwargs == {"identity_name": "vergil"}

    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.vm_age_days", return_value=1.0)
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Stopped")
    def test_start_delivers_forge_access(
        self,
        _status: MagicMock,
        _age: MagicMock,
        _start: MagicMock,
        forge: MagicMock,
        forge_config_file: Path,
    ) -> None:
        assert main(["start", "--config", str(forge_config_file)]) == 0
        self._assert_delivered(forge, "vergil-agent", forge_identity=True)

    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.vm_age_days", return_value=1.0)
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Stopped")
    def test_start_runs_it_for_an_identity_with_no_forge_account_too(
        self,
        _status: MagicMock,
        _age: MagicMock,
        _start: MagicMock,
        forge: MagicMock,
        config_file: Path,
    ) -> None:
        # It prints the one line and removes any leftover access, inside the call.
        assert main(["start", "--config", str(config_file)]) == 0
        self._assert_delivered(forge, "vergil-agent", forge_identity=False)

    @patch("vergil_tooling.bin.vrg_vm.stop_vm")
    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.create_vm")
    @patch("vergil_tooling.bin.vrg_vm.fetch_template")
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="")
    def test_create_attaches_the_network_and_delivers_forge_access(
        self,
        _status: MagicMock,
        mock_fetch: MagicMock,
        mock_create: MagicMock,
        _start: MagicMock,
        _stop: MagicMock,
        forge: MagicMock,
        forge_config_file: Path,
        tmp_path: Path,
    ) -> None:
        template = tmp_path / "template.yaml"
        template.write_text("cpus: 4")
        mock_fetch.return_value = template
        assert main(["create", "--config", str(forge_config_file)]) == 0
        assert mock_create.call_args.kwargs["forge_network"] is True
        self._assert_delivered(forge, "vergil-agent", forge_identity=True)

    @patch("vergil_tooling.bin.vrg_vm.stop_vm")
    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.create_vm")
    @patch("vergil_tooling.bin.vrg_vm.fetch_template")
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="")
    def test_create_for_an_identity_with_no_forge_account_attaches_no_network(
        self,
        _status: MagicMock,
        mock_fetch: MagicMock,
        mock_create: MagicMock,
        _start: MagicMock,
        _stop: MagicMock,
        forge: MagicMock,
        config_file: Path,
        tmp_path: Path,
    ) -> None:
        template = tmp_path / "template.yaml"
        template.write_text("cpus: 4")
        mock_fetch.return_value = template
        assert main(["create", "--config", str(config_file)]) == 0
        assert mock_create.call_args.kwargs["forge_network"] is False
        self._assert_delivered(forge, "vergil-agent", forge_identity=False)

    @patch("vergil_tooling.bin.vrg_vm.stop_vm")
    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.create_vm")
    @patch("vergil_tooling.bin.vrg_vm.fetch_template")
    @patch("vergil_tooling.bin.vrg_vm.delete_vm")
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_rebuild_delivers_forge_access_again(
        self,
        _status: MagicMock,
        _delete: MagicMock,
        mock_fetch: MagicMock,
        mock_create: MagicMock,
        _start: MagicMock,
        _stop: MagicMock,
        forge: MagicMock,
        forge_config_file: Path,
        tmp_path: Path,
    ) -> None:
        template = tmp_path / "template.yaml"
        template.write_text("cpus: 4")
        mock_fetch.return_value = template
        assert main(["rebuild", "--config", str(forge_config_file)]) == 0
        assert mock_create.call_args.kwargs["forge_network"] is True
        self._assert_delivered(forge, "vergil-agent", forge_identity=True)

    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.stop_vm")
    @patch("vergil_tooling.bin.vrg_vm.vm_age_days", return_value=1.0)
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_restart_delivers_forge_access(
        self,
        _status: MagicMock,
        _age: MagicMock,
        _stop: MagicMock,
        _start: MagicMock,
        forge: MagicMock,
        forge_config_file: Path,
    ) -> None:
        assert main(["restart", "--config", str(forge_config_file)]) == 0
        self._assert_delivered(forge, "vergil-agent", forge_identity=True)

    @patch("vergil_tooling.bin.vrg_vm.get_tooling_version", return_value=None)
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_update_delivers_forge_access(
        self,
        _status: MagicMock,
        _ver: MagicMock,
        forge: MagicMock,
        forge_config_file: Path,
    ) -> None:
        assert main(["update", "--config", str(forge_config_file)]) == 0
        self._assert_delivered(forge, "vergil-agent", forge_identity=True)

    @patch("vergil_tooling.bin.vrg_vm._off_platform_vms", return_value=[])
    @patch("vergil_tooling.bin.vrg_vm.get_tooling_version", return_value=None)
    @patch("vergil_tooling.bin.vrg_vm.list_vms")
    def test_update_all_delivers_forge_access_to_each_lima_vm(
        self,
        mock_list: MagicMock,
        _ver: MagicMock,
        _off: MagicMock,
        forge: MagicMock,
        forge_config_file: Path,
    ) -> None:
        mock_list.return_value = [{"name": "vergil-agent", "status": "Running"}]
        assert main(["update", "--all", "--config", str(forge_config_file)]) == 0
        self._assert_delivered(forge, "vergil-agent", forge_identity=True)

    @patch("vergil_tooling.bin.vrg_vm.os.execvp")
    @patch("vergil_tooling.bin.vrg_vm.vm_age_days", return_value=1.0)
    def test_session_launch_injects_forge_access(
        self,
        _age: MagicMock,
        mock_exec: MagicMock,
        forge: MagicMock,
        forge_config_file: Path,
    ) -> None:
        manager = MagicMock()
        manager.attach_mock(forge, "forge")
        manager.attach_mock(mock_exec, "exec")

        main(["session", "--config", str(forge_config_file), "."])

        self._assert_delivered(forge, "vergil-agent", forge_identity=True)
        order = [name for name, _, _ in manager.mock_calls]
        assert order.index("forge") < order.index("exec")

    def test_cloud_helper_gives_a_non_lima_transport_nothing(self, forge: MagicMock) -> None:
        from vergil_tooling.bin import vrg_vm  # noqa: PLC0415

        vrg_vm._inject_forge_access(MagicMock(), Identity(vm_instance="x"), "vergil")
        forge.assert_not_called()


@pytest.fixture()
def _cloud_forge_repo(tmp_path: Path) -> Path:
    """The cloud repo's identities.toml, with a forge identity."""
    projects = tmp_path / "projects"
    _make_repo(projects, "lmf", "cloud", _OFF_PLATFORM_VM)
    cfg = _identities(tmp_path, projects)
    cfg.write_text(
        cfg.read_text()
        + 'forge_token_path = "/home/user/.config/vergil/agent-user.token"\n'
        + 'forge_username = "agent-user"\n'
    )
    return cfg


class TestCloudTargetGetsNoForgeAccess:
    """A cloud box can never reach the forge, so it never holds the token (GHSA-jq67-2hcm-mqwq)."""

    def test_cloud_target_gets_no_forge_access(
        self, _cloud_forge_repo: Path, tmp_path: Path
    ) -> None:
        transport = MagicMock()
        with (
            _CloudPatches(tmp_path / "state") as m,
            patch("vergil_tooling.bin.vrg_vm.inject_forge_access") as forge,
        ):
            m["transport"].return_value = transport
            assert (
                main(
                    [
                        "create",
                        "lmf/cloud",
                        "--config",
                        str(_cloud_forge_repo),
                        "--output-format",
                        "plain",
                    ]
                )
                == 0
            )
        forge.assert_not_called()
        transport.pipe.assert_not_called()

    def test_cloud_session_gets_no_forge_access(
        self, _cloud_forge_repo: Path, tmp_path: Path
    ) -> None:
        transport = MagicMock()
        with (
            _CloudPatches(tmp_path / "state") as m,
            patch("vergil_tooling.bin.vrg_vm.inject_forge_access") as forge,
        ):
            m["transport"].return_value = transport
            main(["session", "lmf/cloud", "--config", str(_cloud_forge_repo)])
        forge.assert_not_called()

    def test_cloud_update_gets_no_forge_access(
        self, _cloud_forge_repo: Path, tmp_path: Path
    ) -> None:
        transport = MagicMock()
        with (
            _CloudPatches(tmp_path / "state", status="Running") as m,
            patch("vergil_tooling.bin.vrg_vm.inject_forge_access") as forge,
            patch("vergil_tooling.bin.vrg_vm.get_tooling_version", return_value=None),
        ):
            m["transport"].return_value = transport
            assert main(["update", "lmf/cloud", "--config", str(_cloud_forge_repo)]) == 0
        forge.assert_not_called()

    def test_even_a_cloud_transport_handed_to_the_helper_gets_nothing(
        self, _cloud_forge_repo: Path
    ) -> None:
        from vergil_tooling.bin import vrg_vm  # noqa: PLC0415
        from vergil_tooling.lib.identity import load_config  # noqa: PLC0415

        identity = load_config(_cloud_forge_repo).identities["vergil-user"]
        assert identity.forge_token_path
        transport = MagicMock()
        vrg_vm._inject_forge_access(transport, identity, "vergil-user")
        assert transport.method_calls == []


class TestDestroy:
    @patch("vergil_tooling.bin.vrg_vm.delete_vm")
    @patch(
        "vergil_tooling.bin.vrg_vm.list_vms",
        return_value=[{"name": "vergil-agent", "status": "Running"}],
    )
    def test_destroy(self, _list: MagicMock, mock_delete: MagicMock, config_file: Path) -> None:
        result = main(["destroy", "--yes", "--config", str(config_file)])
        assert result == 0
        mock_delete.assert_called_once_with("vergil-agent")

    @patch("vergil_tooling.bin.vrg_vm.list_vms", return_value=[])
    def test_destroy_nonexistent(self, _list: MagicMock, config_file: Path) -> None:
        result = main(["destroy", "--yes", "--config", str(config_file)])
        assert result == 1


class TestRebuild:
    # The rebuild pipeline includes a fail_fast update-plugins stage; mock it.
    @pytest.fixture(autouse=True)
    def _mock_update_plugins(self) -> Iterator[MagicMock | AsyncMock]:
        with patch("vergil_tooling.bin.vrg_vm.update_plugins") as m:
            yield m

    @patch("vergil_tooling.bin.vrg_vm.stop_vm")
    @patch("vergil_tooling.bin.vrg_vm.copy_claude_config")
    @patch("vergil_tooling.bin.vrg_vm.install_tooling")
    @patch("vergil_tooling.bin.vrg_vm.inject_credentials")
    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.create_vm")
    @patch("vergil_tooling.bin.vrg_vm.fetch_template")
    @patch("vergil_tooling.bin.vrg_vm.delete_vm")
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_rebuild_destroys_and_creates(
        self,
        _status: MagicMock,
        mock_delete: MagicMock,
        mock_fetch: MagicMock,
        mock_create: MagicMock,
        mock_start: MagicMock,
        mock_inject: MagicMock,
        mock_install: MagicMock,
        _copy: MagicMock,
        mock_stop: MagicMock,
        config_file: Path,
        tmp_path: Path,
    ) -> None:
        template = tmp_path / "template.yaml"
        template.write_text("cpus: 4")
        mock_fetch.return_value = template

        result = main(["rebuild", "--config", str(config_file)])
        assert result == 0
        mock_delete.assert_called_once_with("vergil-agent")
        mock_create.assert_called_once()
        mock_inject.assert_called_once()
        mock_install.assert_called_once()
        # The provisioning start plus the post-provision SSH cycle (#1463).
        assert mock_start.call_args_list == [
            call("vergil-agent", timeout="30m"),
            call("vergil-agent", timeout="30m"),
        ]
        mock_stop.assert_called_once_with("vergil-agent")

    @patch("vergil_tooling.bin.vrg_vm.stop_vm")
    @patch("vergil_tooling.bin.vrg_vm.copy_claude_config")
    @patch("vergil_tooling.bin.vrg_vm.install_tooling")
    @patch("vergil_tooling.bin.vrg_vm.inject_credentials")
    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.create_vm")
    @patch("vergil_tooling.bin.vrg_vm.fetch_template")
    @patch("vergil_tooling.bin.vrg_vm.delete_vm")
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_rebuild_custom_timeout(
        self,
        _status: MagicMock,
        _delete: MagicMock,
        mock_fetch: MagicMock,
        _create: MagicMock,
        mock_start: MagicMock,
        _inject: MagicMock,
        _install: MagicMock,
        _copy: MagicMock,
        _stop: MagicMock,
        config_file: Path,
        tmp_path: Path,
    ) -> None:
        template = tmp_path / "template.yaml"
        template.write_text("cpus: 4")
        mock_fetch.return_value = template

        result = main(["rebuild", "--config", str(config_file), "--timeout", "45m"])
        assert result == 0
        assert mock_start.call_args_list == [
            call("vergil-agent", timeout="45m"),
            call("vergil-agent", timeout="45m"),
        ]

    @patch("vergil_tooling.bin.vrg_vm.stop_vm")
    @patch("vergil_tooling.bin.vrg_vm.install_tooling")
    @patch("vergil_tooling.bin.vrg_vm.inject_credentials")
    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.create_vm")
    @patch("vergil_tooling.bin.vrg_vm.fetch_template")
    @patch("vergil_tooling.bin.vrg_vm.delete_vm")
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="")
    def test_rebuild_creates_if_not_created(
        self,
        _status: MagicMock,
        mock_delete: MagicMock,
        mock_fetch: MagicMock,
        mock_create: MagicMock,
        _start: MagicMock,
        mock_inject: MagicMock,
        mock_install: MagicMock,
        _stop: MagicMock,
        config_file: Path,
        tmp_path: Path,
    ) -> None:
        """Rebuild is idempotent: with no VM present it creates one instead of
        aborting, and never runs the destroy stage (#1631)."""
        template = tmp_path / "template.yaml"
        template.write_text("cpus: 4")
        mock_fetch.return_value = template

        result = main(["rebuild", "--config", str(config_file)])
        assert result == 0
        mock_create.assert_called_once()
        mock_delete.assert_not_called()
        mock_inject.assert_called_once()
        mock_install.assert_called_once()

    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_rebuild_fails_without_projects_dir(self, _status: MagicMock, tmp_path: Path) -> None:
        p = tmp_path / "identities.toml"
        p.write_text(
            textwrap.dedent("""\
            vergil = "v2.0"

            [identities.vergil]
            vm_instance = "vergil-agent"
        """)
        )
        result = main(["rebuild", "--config", str(p)])
        assert result == 1

    @patch("vergil_tooling.bin.vrg_vm.stop_vm")
    @patch("vergil_tooling.bin.vrg_vm.copy_claude_config")
    @patch("vergil_tooling.bin.vrg_vm.install_tooling")
    @patch("vergil_tooling.bin.vrg_vm.inject_credentials")
    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.create_vm")
    @patch("vergil_tooling.bin.vrg_vm.fetch_template")
    @patch("vergil_tooling.bin.vrg_vm.delete_vm")
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_rebuild_passes_resource_overrides(
        self,
        _status: MagicMock,
        _delete: MagicMock,
        mock_fetch: MagicMock,
        mock_create: MagicMock,
        _start: MagicMock,
        _inject: MagicMock,
        _install: MagicMock,
        _copy: MagicMock,
        _stop: MagicMock,
        tmp_path: Path,
    ) -> None:
        p = tmp_path / "identities.toml"
        p.write_text(
            textwrap.dedent("""\
            vergil = "v2.0"

            projects_dir = "/home/user/projects"
            [identities.vergil]
            vm_instance = "vergil-agent"
            cpus = 8
            memory = "24GiB"
        """)
        )
        template = tmp_path / "template.yaml"
        template.write_text("cpus: 4")
        mock_fetch.return_value = template

        result = main(["rebuild", "--config", str(p)])
        assert result == 0
        mock_create.assert_called_once_with(
            "vergil-agent",
            template,
            "/home/user/projects",
            cpus=8,
            memory="24GiB",
            disk="100GiB",  # the identity sets no disk: the base footprint's (#4810)
            forge_network=False,
        )

    @pytest.mark.parametrize(("command", "status"), [("create", ""), ("rebuild", "Running")])
    def test_shared_base_gets_the_base_footprint(
        self, command: str, status: str, config_file: Path, tmp_path: Path
    ) -> None:
        """With no identity cpus/memory/disk, create and rebuild ask Lima for the
        base footprint, not the template's defaults, and list reports it (#4810)."""
        template = tmp_path / "template.yaml"
        template.write_text("cpus: 4")
        with (
            patch("vergil_tooling.bin.vrg_vm.vm_status", return_value=status),
            patch("vergil_tooling.bin.vrg_vm.delete_vm"),
            patch("vergil_tooling.bin.vrg_vm.fetch_template", return_value=template),
            patch("vergil_tooling.bin.vrg_vm.create_vm") as mock_create,
            patch("vergil_tooling.bin.vrg_vm.start_vm"),
            patch("vergil_tooling.bin.vrg_vm.inject_credentials"),
            patch("vergil_tooling.bin.vrg_vm.install_tooling"),
            patch("vergil_tooling.bin.vrg_vm.copy_claude_config"),
            patch("vergil_tooling.bin.vrg_vm.stop_vm"),
        ):
            assert main([command, "--config", str(config_file)]) == 0
        mock_create.assert_called_once_with(
            "vergil-agent",
            template,
            "/home/user/projects",
            cpus=4,
            memory="4GiB",
            disk="100GiB",
            forge_network=False,
        )
        ident = Identity(vm_instance="vergil-agent")
        base = next(r for r in _list_rows("vergil", ident, [], {}, {}) if r["scope"] == "base")
        created = mock_create.call_args.kwargs
        assert (base["cpus"], base["memory"], base["disk"]) == (
            created["cpus"],
            created["memory"],
            created["disk"],
        )


class TestList:
    # Default: no off-platform boxes, so Lima-focused list/session tests stay
    # hermetic regardless of the host's real ~/.config/vergil/tofu (and never try
    # to SSH a real box). Off-platform tests override this with their own patch.
    @pytest.fixture(autouse=True)
    def _no_off_platform(self) -> Iterator[MagicMock | AsyncMock]:
        with patch("vergil_tooling.bin.vrg_vm._off_platform_vms", return_value=[]) as m:
            yield m

    @patch("vergil_tooling.bin.vrg_vm.vm_probe", return_value=(0, 0, None))
    @patch("vergil_tooling.bin.vrg_vm.list_vms")
    def test_list_shows_identities(
        self,
        mock_list: MagicMock,
        _probe: MagicMock,
        config_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        mock_list.return_value = [
            {"name": "vergil-agent", "status": "Running"},
        ]
        result = main(["list", "--config", str(config_file)])
        assert result == 0
        output = capsys.readouterr().out
        assert "vergil" in output  # IDENTITY column
        assert "base" in output  # SCOPE column
        assert "Running" in output  # STATUS column
        assert "AGENTS" in output  # new observability header

    @patch("vergil_tooling.bin.vrg_vm.list_vms")
    def test_list_shows_the_actual_disk_and_marks_a_mismatch(
        self, mock_list: MagicMock, config_file: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # The base box was created at 50GiB; its configured size is the 100GiB base
        # default. DISK reads Lima's size, marked, and the column widens to fit it.
        mock_list.return_value = [
            {"name": "vergil-agent", "status": "Stopped", "disk": str(50 * 1024**3)}
        ]
        assert main(["list", "--config", str(config_file)]) == 0
        lines = capsys.readouterr().out.splitlines()
        row = next(line for line in lines if line.startswith("vergil "))
        assert "50GiB≠100GiB" in row
        assert lines[0].index("AGENTS") == row.index("50GiB≠100GiB") + len("50GiB≠100GiB") + 1

    @patch("vergil_tooling.bin.vrg_vm.list_vms")
    def test_list_shows_not_created(
        self, mock_list: MagicMock, config_file: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        mock_list.return_value = []
        result = main(["list", "--config", str(config_file)])
        assert result == 0
        output = capsys.readouterr().out
        assert "Not Created" in output

    @patch("vergil_tooling.bin.vrg_vm._last_activity", return_value=1700000000.0)
    @patch("vergil_tooling.bin.vrg_vm.name_by_session")
    @patch("vergil_tooling.bin.vrg_vm.shell_run")
    @patch("vergil_tooling.bin.vrg_vm.list_vms")
    def test_list_sessions_merges_liveness(
        self,
        mock_list: MagicMock,
        mock_shell: MagicMock,
        mock_names: MagicMock,
        _age: MagicMock,
        config_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        mock_list.return_value = [{"name": "vergil-agent", "status": "Running"}]
        # The VM's --list-json now emits SessionInfo rows; only the live one is
        # kept by _vm_active_sessions. The idle session comes from the host
        # transcript scan (name_by_session). --all so the old idle row is shown.
        mock_shell.return_value = MagicMock(
            stdout=json.dumps(
                [
                    {
                        "sessionId": "s1",
                        "name": "vergil:01:vergil-project/vm",
                        "cwd": "",
                        "active": True,
                        "lastActive": 1748000000.0,
                    },
                ]
            )
        )
        mock_names.return_value = {
            "s1": "vergil:01:vergil-project/vm",
            "s2": "vergil:02:tooling",
        }
        result = main(["list", "--sessions", "--all", "--config", str(config_file)])
        assert result == 0
        out = capsys.readouterr().out
        assert "NAME" in out
        assert "LAST ACTIVE" in out
        assert "vergil-project/vm" in out
        assert "active" in out
        assert "idle" in out

    @patch("vergil_tooling.bin.vrg_vm._last_activity", return_value=None)
    @patch("vergil_tooling.bin.vrg_vm.name_by_session", return_value={})
    @patch("vergil_tooling.bin.vrg_vm.shell_run")
    @patch("vergil_tooling.bin.vrg_vm.list_vms")
    def test_list_sessions_names_vm_session_without_host_transcript(
        self,
        mock_list: MagicMock,
        mock_shell: MagicMock,
        _names: MagicMock,
        _age: MagicMock,
        config_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        # A session a running VM reports (named from its roster) but for which
        # the host has no transcript must still be listed. The host learns the
        # name only from the VM's report, never from the (absent) transcript.
        mock_list.return_value = [{"name": "vergil-agent", "status": "Running"}]
        mock_shell.return_value = MagicMock(
            stdout=json.dumps(
                [
                    {
                        "sessionId": "s2",
                        "name": "vergil:02:vergil-project/tooling",
                        "cwd": "",
                        "active": True,
                        "lastActive": 1748000000.0,
                    }
                ]
            )
        )
        result = main(["list", "--sessions", "--config", str(config_file)])
        assert result == 0
        out = capsys.readouterr().out
        assert "vergil-project/tooling" in out
        assert "active" in out

    @patch("vergil_tooling.bin.vrg_vm._last_activity", return_value=None)
    @patch("vergil_tooling.bin.vrg_vm.name_by_session")
    @patch("vergil_tooling.bin.vrg_vm.shell_run")
    @patch("vergil_tooling.bin.vrg_vm.list_vms")
    def test_list_sessions_legacy_archived_name_is_opaque(
        self,
        mock_list: MagicMock,
        mock_shell: MagicMock,
        mock_names: MagicMock,
        _age: MagicMock,
        config_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        # The archive behavior is gone (#2608). A legacy archived@ name is no
        # longer special-cased into an "archived" state — it renders verbatim as
        # an opaque session name, listed like any other (unknown age ⇒ shown).
        mock_list.return_value = [{"name": "vergil-agent", "status": "Running"}]
        mock_shell.return_value = MagicMock(stdout=json.dumps([]))
        mock_names.return_value = {
            "s1": "vergil:01:vergil-project/vm",
            "a1": "archived@2026-05-01T00:00:00Z@vergil:03:tooling",
        }
        assert main(["list", "--sessions", "--config", str(config_file)]) == 0
        out = capsys.readouterr().out
        assert "vergil:01:vergil-project/vm" in out
        assert "archived@2026-05-01T00:00:00Z@vergil:03:tooling" in out

    @patch("vergil_tooling.bin.vrg_vm.name_by_session", return_value={})
    @patch("vergil_tooling.bin.vrg_vm.shell_run")
    @patch("vergil_tooling.bin.vrg_vm.list_vms")
    def test_list_sessions_unnamed_live_session_renders(
        self,
        mock_list: MagicMock,
        mock_shell: MagicMock,
        _names: MagicMock,
        config_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        # A live-but-unnamed session (name=None) is still listed, as "(unnamed)".
        mock_list.return_value = [{"name": "vergil-agent", "status": "Running"}]
        mock_shell.return_value = MagicMock(
            stdout=json.dumps(
                [{"sessionId": "s1", "name": None, "cwd": "", "active": True, "lastActive": None}]
            )
        )
        assert main(["list", "--sessions", "--config", str(config_file)]) == 0
        assert "(unnamed)" in capsys.readouterr().out

    def test_list_sessions_archived_flag_removed(self, config_file: Path) -> None:
        # --archived is gone; argparse rejects the unknown flag.
        with pytest.raises(SystemExit):
            main(["list", "--sessions", "--archived", "--config", str(config_file)])

    @patch("vergil_tooling.bin.vrg_vm.name_by_session")
    @patch("vergil_tooling.bin.vrg_vm.shell_run")
    @patch("vergil_tooling.bin.vrg_vm.list_vms")
    def test_list_one_row_per_name_with_id_and_count(
        self,
        mock_list: MagicMock,
        mock_shell: MagicMock,
        mock_names: MagicMock,
        config_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        # Three sessions of one name give one row: the newest session's first 8
        # id characters and "(+2 earlier)". The other name keeps its own row.
        now = time.time()
        mock_list.return_value = [{"name": "vergil-agent", "status": "Running"}]
        mock_shell.return_value = MagicMock(stdout=json.dumps([]))
        mock_names.return_value = {
            "aaaaaaaa-0001": "epic-1:vm",
            "bbbbbbbb-0002": "epic-1:vm",
            "cccccccc-0003": "epic-1:vm",
            "dddddddd-0004": "epic-2:vm",
        }
        ages = {
            "aaaaaaaa-0001": now - 3 * 86400.0,
            "bbbbbbbb-0002": now - 1 * 86400.0,
            "cccccccc-0003": now - 5 * 86400.0,
            "dddddddd-0004": now - 2 * 86400.0,
        }
        with patch(
            "vergil_tooling.bin.vrg_vm._last_activity",
            side_effect=lambda path: ages[Path(path).stem],
        ):
            assert main(["list", "--sessions", "--config", str(config_file)]) == 0
        out = capsys.readouterr().out
        rows = [line for line in out.splitlines() if "epic-1:vm" in line]
        assert len(rows) == 1
        assert "bbbbbbbb" in rows[0]
        assert "(+2 earlier)" in rows[0]
        assert "aaaaaaaa" not in out
        assert "cccccccc" not in out
        other = [line for line in out.splitlines() if "epic-2:vm" in line]
        assert len(other) == 1
        assert "dddddddd" in other[0]
        assert "earlier" not in other[0]

    @patch("vergil_tooling.bin.vrg_vm.name_by_session")
    @patch("vergil_tooling.bin.vrg_vm.shell_run")
    @patch("vergil_tooling.bin.vrg_vm.list_vms")
    def test_list_all_is_ungrouped(
        self,
        mock_list: MagicMock,
        mock_shell: MagicMock,
        mock_names: MagicMock,
        config_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        # --all lists every session on its own row, with no "(+k earlier)" count.
        now = time.time()
        mock_list.return_value = [{"name": "vergil-agent", "status": "Running"}]
        mock_shell.return_value = MagicMock(stdout=json.dumps([]))
        mock_names.return_value = {
            "aaaaaaaa-0001": "epic-1:vm",
            "bbbbbbbb-0002": "epic-1:vm",
            "cccccccc-0003": "epic-1:vm",
        }
        ages = {sid: now - (i + 1) * 86400.0 for i, sid in enumerate(mock_names.return_value)}
        with patch(
            "vergil_tooling.bin.vrg_vm._last_activity",
            side_effect=lambda path: ages[Path(path).stem],
        ):
            assert main(["list", "--sessions", "--all", "--config", str(config_file)]) == 0
        out = capsys.readouterr().out
        rows = [line for line in out.splitlines() if "epic-1:vm" in line]
        assert len(rows) == 3
        for sid in ("aaaaaaaa", "bbbbbbbb", "cccccccc"):
            assert sum(sid in line for line in rows) == 1
        assert "earlier" not in out

    @patch("vergil_tooling.bin.vrg_vm.name_by_session")
    @patch("vergil_tooling.bin.vrg_vm.shell_run")
    @patch("vergil_tooling.bin.vrg_vm.list_vms")
    def test_list_shows_old_idle_names(
        self,
        mock_list: MagicMock,
        mock_shell: MagicMock,
        mock_names: MagicMock,
        config_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        # No recency window: a name idle for 60 days is listed by default.
        now = time.time()
        mock_list.return_value = [{"name": "vergil-agent", "status": "Running"}]
        mock_shell.return_value = MagicMock(stdout=json.dumps([]))
        mock_names.return_value = {"old": "epic-old:vm"}
        with patch(
            "vergil_tooling.bin.vrg_vm._last_activity",
            side_effect=lambda path: now - 60 * 86400.0,
        ):
            assert main(["list", "--sessions", "--config", str(config_file)]) == 0
        out = capsys.readouterr().out
        assert "epic-old:vm" in out
        assert "60d" in out

    @patch("vergil_tooling.bin.vrg_vm.name_by_session", return_value={})
    @patch("vergil_tooling.bin.vrg_vm.shell_run")
    @patch("vergil_tooling.bin.vrg_vm.list_vms")
    def test_list_sessions_skips_stopped_vms(
        self,
        mock_list: MagicMock,
        mock_shell: MagicMock,
        _names: MagicMock,
        config_file: Path,
    ) -> None:
        mock_list.return_value = [{"name": "vergil-agent", "status": "Stopped"}]
        result = main(["list", "--sessions", "--config", str(config_file)])
        assert result == 0
        mock_shell.assert_not_called()

    @patch("vergil_tooling.bin.vrg_vm._last_activity", return_value=1700000000.0)
    @patch("vergil_tooling.bin.vrg_vm.name_by_session")
    @patch("vergil_tooling.bin.vrg_vm.shell_run")
    @patch("vergil_tooling.bin.vrg_vm.list_vms")
    def test_list_sessions_name_column_fits_long_names(
        self,
        mock_list: MagicMock,
        mock_shell: MagicMock,
        mock_names: MagicMock,
        _age: MagicMock,
        config_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        # A name longer than the historical 36-char column must render in full and
        # must not shove STATE / LAST ACTIVE out of alignment.
        long_name = "epic-213-explicit-sessions:logical-minds-foundry/mq-cluster-tooling"
        assert len(long_name) > 36
        mock_list.return_value = [{"name": "vergil-agent", "status": "Running"}]
        mock_shell.return_value = MagicMock(
            stdout=json.dumps(
                [
                    {
                        "sessionId": "s1",
                        "name": "epic-1:vergil-project/vm",
                        "cwd": "",
                        "active": True,
                        "lastActive": 1748000000.0,
                    },
                    {
                        "sessionId": "s2",
                        "name": long_name,
                        "cwd": "",
                        "active": True,
                        "lastActive": 1748000000.0,
                    },
                ]
            )
        )
        mock_names.return_value = {}
        assert main(["list", "--sessions", "--config", str(config_file)]) == 0
        out = capsys.readouterr().out
        # The table ends at the blank line before the legend.
        table = out.split("\n\n")[0].splitlines()
        header = table[0]
        state_col = header.index("STATE")
        # The full long name is rendered, never truncated.
        assert long_name in out
        # STATE begins at the same offset on every data row (header + divider
        # are table[0] and table[1]; data rows follow).
        for row in table[2:]:
            assert row[state_col:].startswith(("active", "idle"))

    @patch("vergil_tooling.bin.vrg_vm._last_activity", return_value=1700000000.0)
    @patch("vergil_tooling.bin.vrg_vm.name_by_session")
    @patch("vergil_tooling.bin.vrg_vm.shell_run")
    @patch("vergil_tooling.bin.vrg_vm.list_vms")
    def test_list_sessions_column_order_and_sort(
        self,
        mock_list: MagicMock,
        mock_shell: MagicMock,
        mock_names: MagicMock,
        _age: MagicMock,
        config_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        # Columns render NAME -> STATE -> LAST ACTIVE, and rows sort by name.
        mock_list.return_value = [{"name": "vergil-agent", "status": "Running"}]
        mock_shell.return_value = MagicMock(stdout=json.dumps([]))
        mock_names.return_value = {
            "s1": "epic-b:alpha/repo",
            "s2": "epic-c:beta/repo",
            "s3": "epic-a:alpha/repo",
        }
        assert main(["list", "--sessions", "--all", "--config", str(config_file)]) == 0
        out = capsys.readouterr().out
        lines = [line for line in out.splitlines() if line.strip()]
        header = lines[0]
        # Column order: NAME, then STATE, then LAST ACTIVE.
        assert header.index("NAME") < header.index("STATE") < header.index("LAST ACTIVE")
        # Data rows (after header + divider) sort by name: epic-a, epic-b, epic-c.
        data = lines[2:]
        assert "epic-a:alpha/repo" in data[0]
        assert "epic-b:alpha/repo" in data[1]
        assert "epic-c:beta/repo" in data[2]

    @patch("vergil_tooling.bin.vrg_vm._last_activity", return_value=None)
    @patch("vergil_tooling.bin.vrg_vm.name_by_session", return_value={})
    @patch("vergil_tooling.bin.vrg_vm._off_platform_active_sessions")
    @patch("vergil_tooling.bin.vrg_vm.shell_run")
    @patch("vergil_tooling.bin.vrg_vm.list_vms", return_value=[])
    def test_list_sessions_includes_off_platform_roster(
        self,
        _list: MagicMock,
        _shell: MagicMock,
        mock_cloud_sessions: MagicMock,
        _names: MagicMock,
        _age: MagicMock,
        _no_off_platform: MagicMock,
        config_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        # A running off-platform box's live sessions were invisible (list_vms()
        # never sees the box). Now they are queried over IAP and merged in.
        from vergil_tooling.bin.vrg_vm import OffPlatformVm

        _no_off_platform.return_value = [
            OffPlatformVm(
                name="vergil-lmf-cloud",
                provider="gcp",
                state_dir=Path("/x/gcp"),
                identity="vergil",
                org="lmf",
                repo="cloud",
                status="RUNNING",
            )
        ]
        mock_cloud_sessions.return_value = {
            "c1": {
                "sessionId": "c1",
                "name": "epic-1:lmf/cloud",
                "cwd": "",
                "active": True,
                "lastActive": 1748000000.0,
            }
        }
        assert main(["list", "--sessions", "--config", str(config_file)]) == 0
        mock_cloud_sessions.assert_called_once()
        out = capsys.readouterr().out
        assert "lmf/cloud" in out
        assert "active" in out

    @patch("vergil_tooling.bin.vrg_vm._last_activity", return_value=None)
    @patch("vergil_tooling.bin.vrg_vm.name_by_session", return_value={})
    @patch("vergil_tooling.bin.vrg_vm._off_platform_active_sessions")
    @patch("vergil_tooling.bin.vrg_vm.shell_run")
    @patch("vergil_tooling.bin.vrg_vm.list_vms", return_value=[])
    def test_list_sessions_off_platform_query_failure_warns(
        self,
        _list: MagicMock,
        _shell: MagicMock,
        mock_cloud_sessions: MagicMock,
        _names: MagicMock,
        _age: MagicMock,
        _no_off_platform: MagicMock,
        config_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        # A failed roster query (no creds, unreachable, malformed) must degrade to
        # a warning, never erroring the whole listing.
        from vergil_tooling.bin.vrg_vm import OffPlatformVm

        _no_off_platform.return_value = [
            OffPlatformVm(
                name="vergil-lmf-cloud",
                provider="gcp",
                state_dir=Path("/x/gcp"),
                identity="vergil",
                org="lmf",
                repo="cloud",
                status="RUNNING",
            )
        ]
        mock_cloud_sessions.side_effect = subprocess.CalledProcessError(255, "gcloud ssh")
        assert main(["list", "--sessions", "--config", str(config_file)]) == 0
        err = capsys.readouterr().err
        assert (
            "could not query sessions on off-platform box 'lmf/cloud': "
            "Command 'gcloud ssh' returned non-zero exit status 255."
        ) in err

    @patch("vergil_tooling.bin.vrg_vm._off_platform_active_sessions")
    @patch("vergil_tooling.bin.vrg_vm.shell_run")
    @patch("vergil_tooling.bin.vrg_vm.name_by_session", return_value={})
    @patch("vergil_tooling.bin.vrg_vm.list_vms", return_value=[])
    def test_list_sessions_skips_non_running_off_platform(
        self,
        _list: MagicMock,
        _names: MagicMock,
        _shell: MagicMock,
        mock_cloud_sessions: MagicMock,
        _no_off_platform: MagicMock,
        config_file: Path,
    ) -> None:
        # A non-running off-platform box is never queried (no live roster to read).
        from vergil_tooling.bin.vrg_vm import OffPlatformVm

        _no_off_platform.return_value = [
            OffPlatformVm(
                name="vergil-lmf-cloud",
                provider="gcp",
                state_dir=Path("/x/gcp"),
                identity="vergil",
                org="lmf",
                repo="cloud",
                status="TERMINATED",
            )
        ]
        assert main(["list", "--sessions", "--config", str(config_file)]) == 0
        mock_cloud_sessions.assert_not_called()


class TestUpdate:
    # vrg-vm update refreshes plugins too (via _update_instance); mock it so the
    # command tests don't reach the real claude/limactl call.
    @pytest.fixture(autouse=True)
    def _mock_update_plugins(self) -> Iterator[MagicMock | AsyncMock]:
        with patch("vergil_tooling.bin.vrg_vm.update_plugins") as m:
            yield m

    @patch("vergil_tooling.bin.vrg_vm.get_tooling_version", return_value=None)
    @patch("vergil_tooling.bin.vrg_vm.update_tooling")
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_update_default_tag(
        self, _status: MagicMock, mock_update: MagicMock, _ver: MagicMock, config_file: Path
    ) -> None:
        result = main(["update", "--config", str(config_file)])
        assert result == 0
        mock_update.assert_called_once_with(ANY, None, fallback_tag="v2.0")
        _assert_transport(mock_update, "vergil-agent")

    @patch("vergil_tooling.bin.vrg_vm.get_tooling_version", return_value=None)
    @patch("vergil_tooling.bin.vrg_vm.update_tooling")
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_update_refreshes_plugins(
        self,
        _status: MagicMock,
        _update: MagicMock,
        _ver: MagicMock,
        _mock_update_plugins: MagicMock,
        config_file: Path,
    ) -> None:
        result = main(["update", "--config", str(config_file)])
        assert result == 0
        # update_plugins is now transport-generic; it receives the box's transport.
        _mock_update_plugins.assert_called_once()
        _assert_transport(_mock_update_plugins, "vergil-agent")

    @patch("vergil_tooling.bin.vrg_vm.get_tooling_version", return_value=None)
    @patch("vergil_tooling.bin.vrg_vm.update_tooling")
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_update_explicit_tag(
        self, _status: MagicMock, mock_update: MagicMock, _ver: MagicMock, config_file: Path
    ) -> None:
        result = main(["update", "--config", str(config_file), "--tag", "v2.1"])
        assert result == 0
        mock_update.assert_called_once_with(ANY, "v2.1", fallback_tag="v2.0")
        _assert_transport(mock_update, "vergil-agent")

    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Stopped")
    def test_update_fails_if_not_running(self, _status: MagicMock, config_file: Path) -> None:
        result = main(["update", "--config", str(config_file)])
        assert result == 1

    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="")
    def test_update_fails_if_not_created(self, _status: MagicMock, config_file: Path) -> None:
        result = main(["update", "--config", str(config_file)])
        assert result == 1

    @patch("vergil_tooling.bin.vrg_vm.get_tooling_version", side_effect=["v2.0.60", "v2.0.63"])
    @patch("vergil_tooling.bin.vrg_vm.update_tooling")
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_shows_version_change(
        self,
        _status: MagicMock,
        _update: MagicMock,
        _ver: MagicMock,
        config_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        main(["update", "--config", str(config_file)])
        out = capsys.readouterr().out
        assert "v2.0.60 → v2.0.63" in out

    @patch("vergil_tooling.bin.vrg_vm.get_tooling_version", side_effect=["v2.0.63", "v2.0.63"])
    @patch("vergil_tooling.bin.vrg_vm.update_tooling")
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_shows_already_up_to_date(
        self,
        _status: MagicMock,
        _update: MagicMock,
        _ver: MagicMock,
        config_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        main(["update", "--config", str(config_file)])
        out = capsys.readouterr().out
        assert "v2.0.63 (already up to date)" in out

    @patch("vergil_tooling.bin.vrg_vm.get_tooling_version", side_effect=[None, "v2.0.63"])
    @patch("vergil_tooling.bin.vrg_vm.update_tooling")
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_shows_version_when_before_unknown(
        self,
        _status: MagicMock,
        _update: MagicMock,
        _ver: MagicMock,
        config_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        main(["update", "--config", str(config_file)])
        out = capsys.readouterr().out
        assert "vergil-tooling: v2.0.63" in out
        assert "→" not in out

    @patch("vergil_tooling.bin.vrg_vm.get_tooling_version", return_value=None)
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_prunes_after_reinstall_before_plugins(
        self, _status: MagicMock, _ver: MagicMock, config_file: Path
    ) -> None:
        # #3604: the box's freshly installed tooling prunes, rooted at the
        # path-preserved projects mount (a Lima guest has no cwd-free default).
        manager = MagicMock()
        with (
            patch("vergil_tooling.bin.vrg_vm.update_tooling", manager.update),
            patch("vergil_tooling.bin.vrg_vm.prune_cache_images", manager.prune),
            patch("vergil_tooling.bin.vrg_vm.update_plugins", manager.plugins),
        ):
            assert main(["update", "--config", str(config_file)]) == 0
        assert [name for name, _, _ in manager.mock_calls] == ["update", "prune", "plugins"]
        manager.prune.assert_called_once_with(ANY, ["/home/user/projects"])
        _assert_transport(manager.prune, "vergil-agent")

    @patch("vergil_tooling.bin.vrg_vm.get_tooling_version", return_value=None)
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_update_over_transport_copies_config_before_plugins(
        self, _status: MagicMock, _ver: MagicMock, config_file: Path
    ) -> None:
        # Epic vergil-project/.github#760, spec §6: an update delivers the host's
        # current settings.json to the running VM before the plugin refresh reads it.
        manager = MagicMock()
        with (
            patch("vergil_tooling.bin.vrg_vm.copy_claude_config", manager.copy),
            patch("vergil_tooling.bin.vrg_vm.update_plugins", manager.plugins),
        ):
            assert main(["update", "--config", str(config_file)]) == 0
        assert [name for name, _, _ in manager.mock_calls] == ["copy", "plugins"]
        manager.copy.assert_called_once_with(ANY, Path.home() / ".claude")
        assert manager.copy.call_args.args[0] is manager.plugins.call_args.args[0]
        _assert_transport(manager.copy, "vergil-agent")

    @patch("vergil_tooling.bin.vrg_vm.get_tooling_version", return_value=None)
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_update_says_it_copies_config_before_plugins(
        self,
        _status: MagicMock,
        _ver: MagicMock,
        config_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        # #3835: the output tells the human the update syncs the user config,
        # announced before the copy runs and before the plugin refresh.
        order: list[str] = []
        with (
            patch(
                "vergil_tooling.bin.vrg_vm.copy_claude_config",
                side_effect=lambda *_a: order.append(capsys.readouterr().out),
            ),
            patch("vergil_tooling.bin.vrg_vm.update_plugins"),
        ):
            assert main(["update", "--config", str(config_file)]) == 0
        assert len(order) == 1
        assert order[0].endswith(
            "  Copying host Claude config (CLAUDE.md, statusline.sh, settings.json)...\n"
        )

    @pytest.mark.parametrize("flags", [[], ["--all"]])
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    @patch("vergil_tooling.bin.vrg_vm.list_vms")
    def test_update_refuses_agent(
        self,
        mock_list: MagicMock,
        _status: MagicMock,
        flags: list[str],
        monkeypatch: pytest.MonkeyPatch,
        config_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        monkeypatch.setenv("VRG_IDENTITY_MODE", "user")
        with patch("vergil_tooling.bin.vrg_vm.update_tooling") as mock_update:
            assert main(["update", *flags, "--config", str(config_file)]) == 1
        mock_update.assert_not_called()
        mock_list.assert_not_called()
        assert "Agents cannot run vrg-vm update" in capsys.readouterr().err

    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_update_refuses_mixed_signals(
        self, _status: MagicMock, monkeypatch: pytest.MonkeyPatch, config_file: Path
    ) -> None:
        monkeypatch.setenv("VRG_IDENTITY_MODE", "human")
        monkeypatch.setattr(identity_mode, "any_agent_signal", lambda: True)
        with patch("vergil_tooling.bin.vrg_vm.update_tooling") as mock_update:
            assert main(["update", "--config", str(config_file)]) == 1
        mock_update.assert_not_called()

    @pytest.mark.parametrize("flags", [[], ["--all"]])
    @patch("vergil_tooling.bin.vrg_vm.list_vms")
    def test_update_without_host_settings_touches_no_vm(
        self, mock_list: MagicMock, flags: list[str], config_file: Path
    ) -> None:
        with (
            patch("vergil_tooling.bin.vrg_vm._require_host_settings", return_value=False),
            patch("vergil_tooling.bin.vrg_vm.update_tooling") as mock_update,
        ):
            assert main(["update", *flags, "--config", str(config_file)]) == 1
        mock_update.assert_not_called()
        mock_list.assert_not_called()

    def test_require_host_settings(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        monkeypatch.setenv("HOME", str(tmp_path))
        assert _require_host_settings("update") is False
        err = capsys.readouterr().err
        assert "the host settings are unusable" in err
        assert ".claude/settings.json" in err
        (tmp_path / ".claude").mkdir()
        (tmp_path / ".claude" / "settings.json").write_text("{}")
        assert _require_host_settings("update") is True

    @pytest.mark.parametrize(
        "content",
        [
            b"{not json",
            b"[]",
            b"\xff\xfe",
            # Valid JSON objects the refresh would reject: the shape is checked too.
            b'{"enabledPlugins": {"x@y": "true"}}',
            b'{"extraKnownMarketplaces": {"m": {"source": "github"}}}',
            # #3995: a plugin enabled from a marketplace the file does not declare.
            b'{"enabledPlugins": {"x@y": true}}',
        ],
    )
    def test_require_host_settings_rejects_an_invalid_host_file(
        self,
        content: bytes,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        # An invalid host file must stop the update before it is copied over
        # any VM's working settings.json; the error names the host file.
        monkeypatch.setenv("HOME", str(tmp_path))
        (tmp_path / ".claude").mkdir()
        (tmp_path / ".claude" / "settings.json").write_bytes(content)
        assert _require_host_settings("update") is False
        err = capsys.readouterr().err
        assert str(tmp_path / ".claude" / "settings.json") in err

    @patch("vergil_tooling.bin.vrg_vm.list_vms")
    def test_update_all_usage_error_comes_before_the_host_settings_check(
        self, mock_list: MagicMock, config_file: Path
    ) -> None:
        with patch(
            "vergil_tooling.bin.vrg_vm._require_host_settings", return_value=False
        ) as mock_check:
            assert (
                main(["update", "--all", "--identity", "vergil", "--config", str(config_file)]) == 2
            )
        mock_check.assert_not_called()
        mock_list.assert_not_called()

    @pytest.mark.parametrize(
        ("error", "shown"),
        [
            (
                RuntimeError("plugin refresh failed: marketplace:vergil-marketplace"),
                "marketplace:vergil-marketplace",
            ),
            (subprocess.CalledProcessError(3, "claude"), "exit status 3"),
        ],
    )
    @patch("vergil_tooling.bin.vrg_vm.get_tooling_version", return_value=None)
    @patch("vergil_tooling.bin.vrg_vm.update_tooling")
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_update_reports_a_plugin_failure_without_a_traceback(
        self,
        _status: MagicMock,
        _update: MagicMock,
        _ver: MagicMock,
        error: Exception,
        shown: str,
        config_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        with patch("vergil_tooling.bin.vrg_vm.update_plugins", side_effect=error):
            assert main(["update", "--config", str(config_file)]) == 1
        err = capsys.readouterr().err
        assert "ERROR: failed to update VM 'vergil-agent'" in err
        assert shown in err

    @pytest.mark.parametrize(
        ("error", "shown"),
        [
            (
                RuntimeError("plugin refresh failed: marketplace:vergil-marketplace"),
                "marketplace:vergil-marketplace",
            ),
            (subprocess.CalledProcessError(3, "claude"), "exit status 3"),
        ],
    )
    def test_off_platform_update_reports_a_plugin_failure_without_a_traceback(
        self, error: Exception, shown: str, capsys: pytest.CaptureFixture[str]
    ) -> None:
        backend = MagicMock()
        backend.name = "box-1"
        backend.status.return_value = "Running"
        target = MagicMock(identity_name="vergil")
        args = argparse.Namespace(tag=None, prune=False)
        mod = "vergil_tooling.bin.vrg_vm."
        with (
            patch(mod + "_cloud_backend", return_value=backend),
            patch(mod + "resolve_vergil_version", return_value="v2.0"),
            patch(mod + "_update_over_transport", side_effect=error),
        ):
            assert _cmd_update_off_platform(target, args) == 1
        err = capsys.readouterr().err
        assert "ERROR: failed to update off-platform box 'box-1'" in err
        assert shown in err

    @patch("vergil_tooling.bin.vrg_vm.get_tooling_version", return_value=None)
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_failed_prune_does_not_fail_update(
        self, _status: MagicMock, _ver: MagicMock, config_file: Path
    ) -> None:
        # prune_cache_images reports its own failure and returns False; the
        # update still succeeds and still refreshes plugins.
        with (
            patch("vergil_tooling.bin.vrg_vm.prune_cache_images", return_value=False),
            patch("vergil_tooling.bin.vrg_vm.update_plugins") as plugins,
        ):
            assert main(["update", "--config", str(config_file)]) == 0
        plugins.assert_called_once()

    @patch("vergil_tooling.bin.vrg_vm.get_tooling_version", return_value=None)
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_no_prune_skips_the_prune(
        self, _status: MagicMock, _ver: MagicMock, config_file: Path
    ) -> None:
        with patch("vergil_tooling.bin.vrg_vm.prune_cache_images") as prune:
            assert main(["update", "--no-prune", "--config", str(config_file)]) == 0
        prune.assert_not_called()

    def test_lima_update_without_projects_dir_refuses_naming_the_setting(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from vergil_tooling.bin import vrg_vm  # noqa: PLC0415

        with (
            patch("vergil_tooling.bin.vrg_vm.get_tooling_version", return_value=None),
            patch("vergil_tooling.bin.vrg_vm.prune_cache_images") as prune,
            pytest.raises(SystemExit),
        ):
            vrg_vm._update_instance(
                "vergil-agent",
                "vergil",
                None,
                "v2.0",
                config=IdentityConfig(identities={}),
                identity=Identity(vm_instance="vergil-agent"),
                prune=True,
            )
        prune.assert_not_called()
        assert "projects_dir" in capsys.readouterr().err


@pytest.fixture()
def config_file_multi(tmp_path: Path) -> Path:
    p = tmp_path / "identities-multi.toml"
    p.write_text(
        textwrap.dedent("""\
        default_identity = "vergil"
        vergil = "v2.0"

        projects_dir = "/home/user/projects"
        [identities.vergil]
        vm_instance = "vergil-agent"

        [identities.audit]
        vm_instance = "audit-agent"
        vergil = "v2.5"
    """)
    )
    return p


class TestUpdateAll:
    # vrg-vm update --all refreshes plugins per VM (via _update_instance); mock it.
    @pytest.fixture(autouse=True)
    def _mock_update_plugins(self) -> Iterator[MagicMock | AsyncMock]:
        with patch("vergil_tooling.bin.vrg_vm.update_plugins") as m:
            yield m

    # Default: no off-platform boxes, so the Lima-focused tests stay hermetic
    # regardless of the host's real ~/.config/vergil/tofu. Tests that exercise the
    # off-platform report override this with their own patch.
    @pytest.fixture(autouse=True)
    def _no_off_platform(self) -> Iterator[MagicMock | AsyncMock]:
        with patch("vergil_tooling.bin.vrg_vm._off_platform_vms", return_value=[]) as m:
            yield m

    @patch("vergil_tooling.bin.vrg_vm.get_tooling_version", return_value=None)
    @patch("vergil_tooling.bin.vrg_vm.update_tooling")
    @patch("vergil_tooling.bin.vrg_vm.list_vms")
    def test_updates_every_running_vm(
        self,
        mock_list: MagicMock,
        mock_update: MagicMock,
        _ver: MagicMock,
        config_file: Path,
    ) -> None:
        mock_list.return_value = [
            {"name": "vergil-agent", "status": "Running"},
            {"name": "vergil.acme.widgets", "status": "Running"},
        ]
        result = main(["update", "--all", "--config", str(config_file)])
        assert result == 0
        assert mock_update.call_args_list == [
            call(ANY, None, fallback_tag="v2.0"),
            call(ANY, None, fallback_tag="v2.0"),
        ]
        instances = [c.args[0].instance for c in mock_update.call_args_list]
        assert instances == ["vergil-agent", "vergil.acme.widgets"]
        assert all(isinstance(c.args[0], LimaTransport) for c in mock_update.call_args_list)

    @pytest.mark.parametrize(("flags", "pruned"), [([], 2), (["--no-prune"], 0)])
    @patch("vergil_tooling.bin.vrg_vm.get_tooling_version", return_value=None)
    @patch("vergil_tooling.bin.vrg_vm.list_vms")
    def test_prunes_every_updated_vm_unless_no_prune(
        self,
        mock_list: MagicMock,
        _ver: MagicMock,
        flags: list[str],
        pruned: int,
        config_file: Path,
    ) -> None:
        # #3604: each Lima box prunes against its identity's projects mount.
        mock_list.return_value = [
            {"name": "vergil-agent", "status": "Running"},
            {"name": "vergil.acme.widgets", "status": "Running"},
        ]
        with patch("vergil_tooling.bin.vrg_vm.prune_cache_images") as prune:
            assert main(["update", "--all", *flags, "--config", str(config_file)]) == 0
        assert prune.call_count == pruned
        assert all(c.args[1] == ["/home/user/projects"] for c in prune.call_args_list)

    @patch("vergil_tooling.bin.vrg_vm.get_tooling_version", return_value=None)
    @patch("vergil_tooling.bin.vrg_vm.update_tooling")
    @patch("vergil_tooling.bin.vrg_vm.list_vms")
    def test_continues_after_failure_and_exits_nonzero(
        self,
        mock_list: MagicMock,
        mock_update: MagicMock,
        _ver: MagicMock,
        config_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        mock_list.return_value = [
            {"name": "vergil-agent", "status": "Running"},
            {"name": "vergil.acme.widgets", "status": "Running"},
            {"name": "vergil.acme.gadgets", "status": "Running"},
        ]
        mock_update.side_effect = [
            subprocess.CalledProcessError(1, "uv tool install"),
            None,
            None,
        ]
        result = main(["update", "--all", "--config", str(config_file)])
        assert result == 1
        assert mock_update.call_count == 3
        err = capsys.readouterr().err
        assert "failed to update 1 of 3" in err
        assert "vergil-agent" in err

    @patch("vergil_tooling.bin.vrg_vm.get_tooling_version", return_value=None)
    @patch("vergil_tooling.bin.vrg_vm.update_tooling")
    @patch("vergil_tooling.bin.vrg_vm.list_vms")
    def test_fail_deferred_catches_system_exit(
        self,
        mock_list: MagicMock,
        mock_update: MagicMock,
        _ver: MagicMock,
        config_file: Path,
    ) -> None:
        mock_list.return_value = [
            {"name": "vergil-agent", "status": "Running"},
            {"name": "vergil.acme.widgets", "status": "Running"},
        ]
        mock_update.side_effect = [SystemExit(1), None]
        result = main(["update", "--all", "--config", str(config_file)])
        assert result == 1
        assert mock_update.call_count == 2

    @patch("vergil_tooling.bin.vrg_vm.get_tooling_version", return_value=None)
    @patch("vergil_tooling.bin.vrg_vm.list_vms")
    def test_update_all_continues_after_lima_plugin_failure(
        self,
        mock_list: MagicMock,
        _ver: MagicMock,
        _mock_update_plugins: MagicMock,
        config_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        # One Lima VM's plugin failure never stops the rest from updating; the
        # run still exits non-zero and names the failed VM.
        mock_list.return_value = [
            {"name": "vergil-agent", "status": "Running"},
            {"name": "vergil.acme.widgets", "status": "Running"},
        ]
        _mock_update_plugins.side_effect = [
            RuntimeError("plugin refresh failed: marketplace:vergil-marketplace"),
            None,
        ]
        result = main(["update", "--all", "--config", str(config_file)])
        assert result == 1
        assert _mock_update_plugins.call_count == 2
        instances = [c.args[0].instance for c in _mock_update_plugins.call_args_list]
        assert instances == ["vergil-agent", "vergil.acme.widgets"]
        captured = capsys.readouterr()
        assert "failed to update 1 of 2" in captured.err
        assert "'vergil-agent' (plugin refresh failed: marketplace:vergil-marketplace)" in (
            captured.err
        )
        assert "1 updated" in captured.out

    @patch("vergil_tooling.bin.vrg_vm.get_tooling_version", return_value=None)
    @patch("vergil_tooling.bin.vrg_vm.update_tooling")
    @patch("vergil_tooling.bin.vrg_vm.list_vms")
    def test_skips_non_running_vms(
        self,
        mock_list: MagicMock,
        mock_update: MagicMock,
        _ver: MagicMock,
        config_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        mock_list.return_value = [
            {"name": "vergil-agent", "status": "Running"},
            {"name": "vergil.acme.widgets", "status": "Stopped"},
        ]
        result = main(["update", "--all", "--config", str(config_file)])
        assert result == 0
        mock_update.assert_called_once_with(ANY, None, fallback_tag="v2.0")
        _assert_transport(mock_update, "vergil-agent")
        out = capsys.readouterr().out
        assert "Skipping VM 'vergil.acme.widgets' (status: Stopped)" in out
        assert "1 skipped" in out

    @patch("vergil_tooling.bin.vrg_vm.get_tooling_version", return_value=None)
    @patch("vergil_tooling.bin.vrg_vm.update_tooling")
    @patch("vergil_tooling.bin.vrg_vm.list_vms")
    def test_ignores_vms_of_unconfigured_identities(
        self,
        mock_list: MagicMock,
        mock_update: MagicMock,
        _ver: MagicMock,
        config_file: Path,
    ) -> None:
        mock_list.return_value = [
            {"name": "vergil-agent", "status": "Running"},
            {"name": "random-box", "status": "Running"},
            {"name": "other.acme.widgets", "status": "Running"},
            {"name": "two.tiers", "status": "Running"},  # unparseable instance name
        ]
        result = main(["update", "--all", "--config", str(config_file)])
        assert result == 0
        mock_update.assert_called_once_with(ANY, None, fallback_tag="v2.0")
        _assert_transport(mock_update, "vergil-agent")

    @patch("vergil_tooling.bin.vrg_vm.get_tooling_version", return_value=None)
    @patch("vergil_tooling.bin.vrg_vm.update_tooling")
    @patch("vergil_tooling.bin.vrg_vm.list_vms")
    def test_resolves_fallback_tag_per_identity(
        self,
        mock_list: MagicMock,
        mock_update: MagicMock,
        _ver: MagicMock,
        config_file_multi: Path,
    ) -> None:
        mock_list.return_value = [
            {"name": "vergil-agent", "status": "Running"},
            {"name": "audit-agent", "status": "Running"},
        ]
        result = main(["update", "--all", "--config", str(config_file_multi)])
        assert result == 0
        assert mock_update.call_args_list == [
            call(ANY, None, fallback_tag="v2.0"),
            call(ANY, None, fallback_tag="v2.5"),
        ]
        instances = [c.args[0].instance for c in mock_update.call_args_list]
        assert instances == ["vergil-agent", "audit-agent"]
        assert all(isinstance(c.args[0], LimaTransport) for c in mock_update.call_args_list)

    @patch("vergil_tooling.bin.vrg_vm.get_tooling_version", return_value=None)
    @patch("vergil_tooling.bin.vrg_vm.update_tooling")
    @patch("vergil_tooling.bin.vrg_vm.list_vms")
    def test_explicit_tag_applies_to_every_vm(
        self,
        mock_list: MagicMock,
        mock_update: MagicMock,
        _ver: MagicMock,
        config_file: Path,
    ) -> None:
        mock_list.return_value = [
            {"name": "vergil-agent", "status": "Running"},
            {"name": "vergil.acme.widgets", "status": "Running"},
        ]
        result = main(["update", "--all", "--tag", "v2.1", "--config", str(config_file)])
        assert result == 0
        assert mock_update.call_args_list == [
            call(ANY, "v2.1", fallback_tag="v2.0"),
            call(ANY, "v2.1", fallback_tag="v2.0"),
        ]
        instances = [c.args[0].instance for c in mock_update.call_args_list]
        assert instances == ["vergil-agent", "vergil.acme.widgets"]
        assert all(isinstance(c.args[0], LimaTransport) for c in mock_update.call_args_list)

    @patch("vergil_tooling.bin.vrg_vm.update_tooling")
    @patch("vergil_tooling.bin.vrg_vm.list_vms")
    def test_rejects_workspace_argument(
        self,
        _list: MagicMock,
        mock_update: MagicMock,
        config_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        result = main(["update", "--all", "acme/widgets", "--config", str(config_file)])
        assert result == 2
        mock_update.assert_not_called()
        assert "--all" in capsys.readouterr().err

    @patch("vergil_tooling.bin.vrg_vm.update_tooling")
    @patch("vergil_tooling.bin.vrg_vm.list_vms")
    def test_rejects_identity_flag(
        self,
        _list: MagicMock,
        mock_update: MagicMock,
        config_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        result = main(["update", "--all", "--identity", "vergil", "--config", str(config_file)])
        assert result == 2
        mock_update.assert_not_called()
        assert "--all" in capsys.readouterr().err

    @patch("vergil_tooling.bin.vrg_vm.update_tooling")
    @patch("vergil_tooling.bin.vrg_vm.list_vms")
    def test_no_vms_found(
        self,
        mock_list: MagicMock,
        mock_update: MagicMock,
        config_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        mock_list.return_value = []
        result = main(["update", "--all", "--config", str(config_file)])
        assert result == 0
        mock_update.assert_not_called()
        assert "No VMs found" in capsys.readouterr().out

    @patch("vergil_tooling.bin.vrg_vm.vm_cloud.off_platform_transport")
    @patch("vergil_tooling.bin.vrg_vm.get_tooling_version", return_value=None)
    @patch("vergil_tooling.bin.vrg_vm.update_tooling")
    @patch("vergil_tooling.bin.vrg_vm.list_vms")
    def test_updates_off_platform_boxes_in_place(
        self,
        mock_list: MagicMock,
        mock_update: MagicMock,
        _ver: MagicMock,
        mock_transport: MagicMock,
        _no_off_platform: MagicMock,
        config_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        # #1812: --all updates a running off-platform box IN PLACE over IAP, exactly
        # like a Lima box — no rebuild, no skip-and-report (the #1803 behavior this
        # corrects). The box's identity qualifies its label.
        from vergil_tooling.bin.vrg_vm import OffPlatformVm

        fake_transport = MagicMock()
        mock_transport.return_value = fake_transport
        mock_list.return_value = [{"name": "vergil-agent", "status": "Running"}]
        _no_off_platform.return_value = [
            OffPlatformVm(
                name="vergil-lmf-cloud",
                provider="gcp",
                state_dir=Path("/x/gcp"),
                identity="lmf",
                org="lmf",
                repo="cloud",
                status="RUNNING",
            )
        ]
        with patch("vergil_tooling.bin.vrg_vm.prune_cache_images") as prune:
            result = main(["update", "--all", "--config", str(config_file)])
        assert result == 0
        # #3604: the off-platform box prunes against its own default repo set.
        assert call(fake_transport, None) in prune.call_args_list
        # Both boxes updated in place: Lima over limactl, off-platform over IAP.
        assert mock_update.call_count == 2
        # The IAP transport must address the box by its gcloud instance name
        # (vrg-<hash>), not the readable state key, or the tunnel 404s (#1866).
        # The provider is passed so GCP → IapTransport, Azure → SshTransport.
        mock_transport.assert_called_once_with(
            vm_cloud.cloud_resource_name("vergil-lmf-cloud"), Path("/x/gcp"), "gcp"
        )
        assert fake_transport in [c.args[0] for c in mock_update.call_args_list]
        out = capsys.readouterr().out
        assert "off-platform box 'lmf/cloud [lmf]'" in out
        assert "2 updated" in out
        assert "NOT updated" not in out

    @patch("vergil_tooling.bin.vrg_vm.vm_cloud.off_platform_transport")
    @patch("vergil_tooling.bin.vrg_vm.get_tooling_version", return_value=None)
    @patch("vergil_tooling.bin.vrg_vm.update_tooling")
    @patch("vergil_tooling.bin.vrg_vm.list_vms")
    def test_update_all_azure_box_uses_ssh_transport_not_rebuild(
        self,
        mock_list: MagicMock,
        mock_update: MagicMock,
        _ver: MagicMock,
        mock_transport: MagicMock,
        _no_off_platform: MagicMock,
        config_file: Path,
    ) -> None:
        # #1815: --all updates an Azure box IN PLACE over SshTransport — not a
        # rebuild.  The key assertion is that off_platform_transport is called with
        # provider='azure', so the factory returns SshTransport (not IapTransport).
        from vergil_tooling.bin.vrg_vm import OffPlatformVm

        fake_transport = MagicMock()
        mock_transport.return_value = fake_transport
        mock_list.return_value = []
        _no_off_platform.return_value = [
            OffPlatformVm(
                name="vergil-azure-cloud",
                provider="azure",
                state_dir=Path("/x/azure"),
                identity="lmf",
                org="lmf",
                repo="cloud",
                status="RUNNING",
            )
        ]
        result = main(["update", "--all", "--config", str(config_file)])
        assert result == 0
        # off_platform_transport called with provider='azure' → SshTransport path
        mock_transport.assert_called_once_with(
            vm_cloud.cloud_resource_name("vergil-azure-cloud"), Path("/x/azure"), "azure"
        )
        # update was called with the returned transport — in-place, not rebuild
        assert fake_transport in [c.args[0] for c in mock_update.call_args_list]

    @patch("vergil_tooling.bin.vrg_vm.vm_cloud.off_platform_transport")
    @patch("vergil_tooling.bin.vrg_vm.update_tooling")
    @patch("vergil_tooling.bin.vrg_vm.list_vms")
    def test_skips_non_running_off_platform_box(
        self,
        mock_list: MagicMock,
        mock_update: MagicMock,
        mock_transport: MagicMock,
        _no_off_platform: MagicMock,
        config_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        # A non-running off-platform box can't be reached over IAP, so it is skipped
        # and reported (not silently dropped, not bulk-rebuilt) — and it surfaces even
        # with no Lima VMs, so the old "No VMs found." early return must not hide it.
        from vergil_tooling.bin.vrg_vm import OffPlatformVm

        mock_list.return_value = []
        _no_off_platform.return_value = [
            OffPlatformVm(
                name="vergil-lmf-cloud",
                provider="gcp",
                state_dir=Path("/x/gcp"),
                identity="lmf",
                org="lmf",
                repo="cloud",
                status="",
            )
        ]
        result = main(["update", "--all", "--config", str(config_file)])
        assert result == 0
        mock_update.assert_not_called()
        mock_transport.assert_not_called()
        out = capsys.readouterr().out
        assert "No VMs found" not in out
        assert "Skipping off-platform box 'lmf/cloud [lmf]' (status: Not Created)" in out
        assert "1 skipped" in out

    @patch("vergil_tooling.bin.vrg_vm.update_tooling")
    @patch("vergil_tooling.bin.vrg_vm.list_vms")
    def test_off_platform_boxes_distinguished_by_identity(
        self,
        mock_list: MagicMock,
        _mock_update: MagicMock,
        _no_off_platform: MagicMock,
        config_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        # The reporter bug: two off-platform boxes for the SAME org/repo (one per
        # identity) collapsed into identical, identity-less lines. Each must now be
        # distinguishable by its identity (#1812).
        from vergil_tooling.bin.vrg_vm import OffPlatformVm

        mock_list.return_value = []
        _no_off_platform.return_value = [
            OffPlatformVm(
                name="vergil-vergil-user-lmf-cloud",
                provider="gcp",
                state_dir=Path("/user/gcp"),
                identity="vergil-user",
                org="lmf",
                repo="cloud",
                status="",
            ),
            OffPlatformVm(
                name="vergil-vergil-audit-lmf-cloud",
                provider="gcp",
                state_dir=Path("/audit/gcp"),
                identity="vergil-audit",
                org="lmf",
                repo="cloud",
                status="",
            ),
        ]
        result = main(["update", "--all", "--config", str(config_file)])
        assert result == 0
        out = capsys.readouterr().out
        assert "lmf/cloud [vergil-user]" in out
        assert "lmf/cloud [vergil-audit]" in out
        assert "2 skipped" in out

    @pytest.mark.parametrize(
        "exc",
        [subprocess.CalledProcessError(1, "uv tool install"), SystemExit(1)],
    )
    @patch("vergil_tooling.bin.vrg_vm.vm_cloud.off_platform_transport")
    @patch("vergil_tooling.bin.vrg_vm.get_tooling_version", return_value=None)
    @patch("vergil_tooling.bin.vrg_vm.update_tooling")
    @patch("vergil_tooling.bin.vrg_vm.list_vms")
    def test_off_platform_update_failure_is_deferred(
        self,
        mock_list: MagicMock,
        mock_update: MagicMock,
        _ver: MagicMock,
        mock_transport: MagicMock,
        _no_off_platform: MagicMock,
        exc: Exception,
        config_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        # Fail-deferred: a failing off-platform box is reported and makes the exit
        # code non-zero, but never aborts the run (parity with the Lima path).
        from vergil_tooling.bin.vrg_vm import OffPlatformVm

        mock_transport.return_value = MagicMock()
        mock_update.side_effect = exc
        mock_list.return_value = []
        _no_off_platform.return_value = [
            OffPlatformVm(
                name="vergil-lmf-cloud",
                provider="gcp",
                state_dir=Path("/x/gcp"),
                identity="lmf",
                org="lmf",
                repo="cloud",
                status="RUNNING",
            )
        ]
        result = main(["update", "--all", "--config", str(config_file)])
        assert result == 1
        err = capsys.readouterr().err
        assert "failed to update off-platform box 'lmf/cloud [lmf]'" in err
        assert "1 of 1" in err

    @patch("vergil_tooling.bin.vrg_vm.vm_cloud.off_platform_transport")
    @patch("vergil_tooling.bin.vrg_vm.list_vms")
    def test_off_platform_unreachable_transport_is_deferred(
        self,
        mock_list: MagicMock,
        mock_transport: MagicMock,
        _no_off_platform: MagicMock,
        config_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        # off_platform_transport raises RuntimeError when no zone is persisted (the
        # volume was never applied); that is deferred like any other box failure.
        from vergil_tooling.bin.vrg_vm import OffPlatformVm

        mock_transport.side_effect = RuntimeError("no persisted zone")
        mock_list.return_value = []
        _no_off_platform.return_value = [
            OffPlatformVm(
                name="vergil-lmf-cloud",
                provider="gcp",
                state_dir=Path("/x/gcp"),
                identity="lmf",
                org="lmf",
                repo="cloud",
                status="RUNNING",
            )
        ]
        result = main(["update", "--all", "--config", str(config_file)])
        assert result == 1
        err = capsys.readouterr().err
        assert "failed to update off-platform box 'lmf/cloud [lmf]': no persisted zone" in err


class TestOffPlatformFallback:
    def _config(self) -> IdentityConfig:
        return IdentityConfig(
            identities={
                "lmf": Identity(vm_instance="lmf-agent", vergil="v3.0"),
            },
            default_identity="lmf",
            vergil="v2.0",
            projects_dir="/p",
        )

    def _vm(self, identity: str | None) -> OffPlatformVm:
        return OffPlatformVm(
            name="vergil-lmf-cloud",
            provider="gcp",
            state_dir=Path("/x/gcp"),
            identity=identity,
            org="lmf",
            repo="cloud",
            status="RUNNING",
        )

    def test_resolves_from_configured_identity(self) -> None:
        from vergil_tooling.bin.vrg_vm import _off_platform_fallback

        # The box's labeled identity is still configured -> use its vergil version.
        assert _off_platform_fallback(self._config(), self._vm("lmf")) == "v3.0"

    def test_falls_back_to_config_default_for_unconfigured_identity(self) -> None:
        from vergil_tooling.bin.vrg_vm import _off_platform_fallback

        # The labeled identity is gone from config -> config-level vergil version.
        assert _off_platform_fallback(self._config(), self._vm("ghost")) == "v2.0"

    def test_raises_when_no_vergil_version_configured(self) -> None:
        from vergil_tooling.bin.vrg_vm import _off_platform_fallback

        config = IdentityConfig(identities={}, default_identity=None, vergil="")
        with pytest.raises(SystemExit):
            _off_platform_fallback(config, self._vm("ghost"))


class TestSessionStaleness:
    @patch("vergil_tooling.bin.vrg_vm.os.execvp")
    @patch("vergil_tooling.bin.vrg_vm.vm_age_days", return_value=1.0)
    def test_session_prints_dev_banner_before_exec(
        self,
        _age: MagicMock,
        mock_exec: MagicMock,
        config_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        mock_exec.side_effect = lambda *_a: print("EXEC")
        with patch("vergil_tooling.lib.vm_packages.dev_ref", return_value="develop"):
            main(["session", "--config", str(config_file), "."])
        out = capsys.readouterr().out
        assert "DEV tooling (ref develop) — dev ref, not a release\nEXEC" in out

    @patch("vergil_tooling.bin.vrg_vm.os.execvp")
    @patch("vergil_tooling.bin.vrg_vm.link_claude_dirs")
    @patch("vergil_tooling.bin.vrg_vm.copy_claude_config")
    @patch("vergil_tooling.bin.vrg_vm.vm_age_days", return_value=9.0)
    def test_session_rejects_stale_vm(
        self,
        _age: MagicMock,
        _copy: MagicMock,
        _link: MagicMock,
        _exec: MagicMock,
        config_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        result = main(["session", "--config", str(config_file), "."])
        assert result == 1
        captured = capsys.readouterr()
        assert "--allow-stale-vm" in captured.err

    @patch("vergil_tooling.bin.vrg_vm.os.execvp")
    @patch("vergil_tooling.bin.vrg_vm.link_claude_dirs")
    @patch("vergil_tooling.bin.vrg_vm.copy_claude_config")
    @patch("vergil_tooling.bin.vrg_vm.vm_age_days", return_value=9.0)
    def test_session_allows_stale_with_override(
        self,
        _age: MagicMock,
        _copy: MagicMock,
        _link: MagicMock,
        mock_exec: MagicMock,
        config_file: Path,
    ) -> None:
        main(["session", "--config", str(config_file), "--allow-stale-vm", "."])
        mock_exec.assert_called_once()

    @patch("vergil_tooling.bin.vrg_vm.os.execvp")
    @patch("vergil_tooling.bin.vrg_vm.link_claude_dirs")
    @patch("vergil_tooling.bin.vrg_vm.copy_claude_config")
    @patch("vergil_tooling.bin.vrg_vm.vm_age_days", return_value=1.0)
    def test_session_passes_fresh_vm(
        self,
        _age: MagicMock,
        _copy: MagicMock,
        _link: MagicMock,
        mock_exec: MagicMock,
        config_file: Path,
    ) -> None:
        main(["session", "--config", str(config_file), "."])
        mock_exec.assert_called_once()


@patch("vergil_tooling.bin.vrg_vm.os.execvp")
@patch("vergil_tooling.bin.vrg_vm.link_claude_dirs")
@patch("vergil_tooling.bin.vrg_vm.copy_claude_config")
@patch("vergil_tooling.bin.vrg_vm.vm_age_days", return_value=1.0)
class TestSession:
    def _inner(self, mock_exec: MagicMock) -> str:
        cmd: list[str] = mock_exec.call_args[0][1]
        return cmd[cmd.index("-c") + 1]

    @patch("vergil_tooling.bin.vrg_vm.update_tooling")
    def test_session_basic(
        self,
        mock_update: MagicMock,
        _age: MagicMock,
        _copy: MagicMock,
        _link: MagicMock,
        mock_exec: MagicMock,
        config_file: Path,
    ) -> None:
        main(["session", "--config", str(config_file), "."])
        # Session must not reinstall tooling — create/rebuild/start/update
        # already keep it current (issue #1901).
        mock_update.assert_not_called()
        mock_exec.assert_called_once()
        args = mock_exec.call_args[0]
        assert args[0] == "limactl"
        assert "vergil-agent" in args[1]
        assert "--start" in args[1]
        assert "--preserve-env" in args[1]
        assert "--workdir=/home/user/projects" in args[1]

    @patch("vergil_tooling.bin.vrg_vm.inject_shared_paths")
    def test_session_launch_injects_shared_paths(
        self,
        mock_shared: MagicMock,
        _age: MagicMock,
        _copy: MagicMock,
        _link: MagicMock,
        mock_exec: MagicMock,
        config_file: Path,
    ) -> None:
        manager = MagicMock()
        manager.attach_mock(_copy, "copy")
        manager.attach_mock(mock_shared, "shared")
        manager.attach_mock(mock_exec, "exec")

        main(["session", "--config", str(config_file), "."])

        mock_shared.assert_called_once()
        _assert_transport(mock_shared, "vergil-agent")
        assert mock_shared.call_args.args[1:] == (None, "/home/user/projects")
        order = [name for name, _, _ in manager.mock_calls]
        assert order.index("copy") < order.index("shared") < order.index("exec")

    def test_session_sets_terminal_env_forwarding(
        self,
        _age: MagicMock,
        _copy: MagicMock,
        _link: MagicMock,
        _exec: MagicMock,
        config_file: Path,
    ) -> None:
        main(["session", "--config", str(config_file), "."])
        allow = os.environ.get("LIMA_SHELLENV_ALLOW", "")
        for var in ("COLORTERM", "TERM_PROGRAM", "TERM_PROGRAM_VERSION"):
            assert var in allow

    def test_session_default_launches_resolver(
        self,
        _age: MagicMock,
        _copy: MagicMock,
        _link: MagicMock,
        mock_exec: MagicMock,
        config_file: Path,
    ) -> None:
        main(["session", "--config", str(config_file), "vergil-tooling"])
        cmd = mock_exec.call_args[0][1]
        assert "--workdir=/home/user/projects/vergil-tooling" in cmd
        inner = self._inner(mock_exec)
        assert "claude.env" in inner
        assert "vrg-vm-resolve-session --path vergil-tooling" in inner
        assert "bash --login" not in inner

    def test_session_explicit_claude_uses_resolver(
        self,
        _age: MagicMock,
        _copy: MagicMock,
        _link: MagicMock,
        mock_exec: MagicMock,
        config_file: Path,
    ) -> None:
        main(["session", "--config", str(config_file), "vergil-tooling", "claude"])
        inner = self._inner(mock_exec)
        assert "vrg-vm-resolve-session" in inner

    def test_session_claude_with_flags_passes_extra(
        self,
        _age: MagicMock,
        _copy: MagicMock,
        _link: MagicMock,
        mock_exec: MagicMock,
        config_file: Path,
    ) -> None:
        main(
            [
                "session",
                "--config",
                str(config_file),
                "vergil-tooling",
                "claude",
                "--model",
                "opus",
            ]
        )
        inner = self._inner(mock_exec)
        assert "vrg-vm-resolve-session" in inner
        assert "-- --model opus" in inner

    def test_session_raw_command_override(
        self,
        _age: MagicMock,
        _copy: MagicMock,
        _link: MagicMock,
        mock_exec: MagicMock,
        config_file: Path,
    ) -> None:
        main(["session", "--config", str(config_file), "vergil-tooling", "--", "bash"])
        inner = self._inner(mock_exec)
        assert "exec bash" in inner
        assert "vrg-vm-resolve-session" not in inner

    def test_session_identity_after_workspace(
        self,
        _age: MagicMock,
        _copy: MagicMock,
        _link: MagicMock,
        mock_exec: MagicMock,
        config_file_two: Path,
    ) -> None:
        # Regression: --identity placed AFTER the workspace positional used to be
        # swallowed by the REMAINDER `cmd` and handed to the guest shell as a raw
        # `exec --identity ...`. It must now parse as the option.
        main(["session", "--config", str(config_file_two), "vergil-tooling", "--identity", "audit"])
        cmd = mock_exec.call_args[0][1]
        assert "audit-agent" in cmd
        inner = self._inner(mock_exec)
        assert "vrg-vm-resolve-session --path vergil-tooling" in inner
        assert "exec --identity" not in inner

    def test_session_identity_before_subcommand(
        self,
        _age: MagicMock,
        _copy: MagicMock,
        _link: MagicMock,
        mock_exec: MagicMock,
        config_file_two: Path,
    ) -> None:
        # --identity placed BEFORE the subcommand (global) is honored.
        main(["--identity", "audit", "session", "--config", str(config_file_two), "vergil-tooling"])
        assert "audit-agent" in mock_exec.call_args[0][1]

    def test_session_identity_between_subcommand_and_workspace(
        self,
        _age: MagicMock,
        _copy: MagicMock,
        _link: MagicMock,
        mock_exec: MagicMock,
        config_file_two: Path,
    ) -> None:
        # The historically-only-accepted slot must keep working.
        main(["session", "--identity", "audit", "--config", str(config_file_two), "vergil-tooling"])
        assert "audit-agent" in mock_exec.call_args[0][1]

    def test_session_passthrough_unknown_flag_after_dashdash(
        self,
        _age: MagicMock,
        _copy: MagicMock,
        _link: MagicMock,
        mock_exec: MagicMock,
        config_file: Path,
    ) -> None:
        # Arbitrary claude flags pass through when placed after '--', regardless
        # of leading dashes (nargs="*" captures everything past the separator).
        main(
            [
                "session",
                "--config",
                str(config_file),
                "vergil-tooling",
                "--",
                "claude",
                "--dangerously-skip-permissions",
            ]
        )
        inner = self._inner(mock_exec)
        assert "vrg-vm-resolve-session" in inner
        assert "-- --dangerously-skip-permissions" in inner

    def test_session_unknown_flag_without_dashdash_errors(
        self,
        _age: MagicMock,
        _copy: MagicMock,
        _link: MagicMock,
        _exec: MagicMock,
        config_file: Path,
    ) -> None:
        # Without '--', an unknown flag is a clear argparse error rather than being
        # silently swallowed and mis-executed (the old REMAINDER failure mode).
        with pytest.raises(SystemExit):
            main(
                [
                    "session",
                    "--config",
                    str(config_file),
                    "vergil-tooling",
                    "claude",
                    "--dangerously-skip-permissions",
                ]
            )

    def test_session_no_slot_flag(
        self,
        _age: MagicMock,
        _copy: MagicMock,
        _link: MagicMock,
        _exec: MagicMock,
        config_file: Path,
    ) -> None:
        # --slot is removed (#2607): sessions are addressed by name, not slot.
        with pytest.raises(SystemExit):
            main(["session", "--config", str(config_file), "--slot", "3", "vergil-tooling"])

    def test_session_fork_flag_removed(
        self,
        _age: MagicMock,
        _copy: MagicMock,
        _link: MagicMock,
        mock_exec: MagicMock,
        config_file: Path,
    ) -> None:
        # --fork is removed (#2653): argparse rejects it as an unrecognized flag.
        with pytest.raises(SystemExit):
            main(["session", "--config", str(config_file), "--fork", "vergil-tooling"])

    def test_session_resume_passed_to_resolver(
        self,
        _age: MagicMock,
        _copy: MagicMock,
        _link: MagicMock,
        mock_exec: MagicMock,
        config_file: Path,
    ) -> None:
        main(
            ["session", "--config", str(config_file), "--resume", "epic-85-adhoc", "vergil-tooling"]
        )
        assert "--resume-name epic-85-adhoc" in self._inner(mock_exec)

    def test_session_no_model_no_flag(
        self,
        _age: MagicMock,
        _copy: MagicMock,
        _link: MagicMock,
        mock_exec: MagicMock,
        config_file: Path,
    ) -> None:
        main(["session", "--config", str(config_file), "vergil-tooling"])
        assert "--model" not in self._inner(mock_exec)

    def test_session_cli_model_passed(
        self,
        _age: MagicMock,
        _copy: MagicMock,
        _link: MagicMock,
        mock_exec: MagicMock,
        config_file: Path,
    ) -> None:
        main(["session", "--config", str(config_file), "--model", "opus", "vergil-tooling"])
        assert "--model opus" in self._inner(mock_exec)

    def test_session_config_model_default(
        self,
        _age: MagicMock,
        _copy: MagicMock,
        _link: MagicMock,
        mock_exec: MagicMock,
        config_file_model: Path,
    ) -> None:
        main(["session", "--config", str(config_file_model), "vergil-tooling"])
        assert "--model sonnet" in self._inner(mock_exec)

    def test_session_cli_model_overrides_config(
        self,
        _age: MagicMock,
        _copy: MagicMock,
        _link: MagicMock,
        mock_exec: MagicMock,
        config_file_model: Path,
    ) -> None:
        main(["session", "--config", str(config_file_model), "--model", "opus", "vergil-tooling"])
        inner = self._inner(mock_exec)
        assert "--model opus" in inner
        assert "sonnet" not in inner

    def test_session_top_level_model_default(
        self,
        _age: MagicMock,
        _copy: MagicMock,
        _link: MagicMock,
        mock_exec: MagicMock,
        config_file_top_model: Path,
    ) -> None:
        # identity has no model; the top-level config default is used
        main(["session", "--config", str(config_file_top_model), "vergil-tooling"])
        assert "--model opus" in self._inner(mock_exec)

    def test_session_passes_user_plugin_dir_through(
        self,
        _age: MagicMock,
        _copy: MagicMock,
        _link: MagicMock,
        mock_exec: MagicMock,
        config_file: Path,
    ) -> None:
        # A user's own --plugin-dir after `--` reaches claude, exactly once.
        main(
            [
                "session",
                "--config",
                str(config_file),
                "vergil-tooling",
                "--",
                "claude",
                "--plugin-dir",
                "/x",
            ]
        )
        argv = shlex.split(self._inner(mock_exec).rsplit(" exec ", 1)[1])
        assert argv.count("--plugin-dir") == 1
        assert argv[argv.index("--plugin-dir") + 1] == "/x"


def test_session_inner_strips_leading_double_dash() -> None:
    import argparse

    from vergil_tooling.bin.vrg_vm import _session_inner

    ns = argparse.Namespace(cmd=["--", "bash"], resume=None)
    inner = _session_inner(ns, "p", "")
    assert "exec bash" in inner
    assert "vrg-vm-resolve-session" not in inner


def test_session_inner_raw_override_ignores_model() -> None:
    import argparse

    from vergil_tooling.bin.vrg_vm import _session_inner

    ns = argparse.Namespace(cmd=["--", "bash"], resume=None)
    inner = _session_inner(ns, "p", "opus")
    assert "exec bash" in inner
    assert "--model" not in inner


def test_session_inner_omits_deleted_thresholds() -> None:
    import argparse

    from vergil_tooling.bin.vrg_vm import _session_inner

    ns = argparse.Namespace(cmd=[], resume=None)
    inner = _session_inner(ns, "p", "")
    # session_stale_days / session_archive_days are deleted (#2608): the resolver
    # is no longer handed any staleness thresholds.
    assert "--stale-days" not in inner
    assert "--archive-days" not in inner


def test_session_inner_sources_conan_env() -> None:
    import argparse

    from vergil_tooling.bin.vrg_vm import _session_inner

    ns = argparse.Namespace(cmd=[], resume=None)
    inner = _session_inner(ns, "p", "")
    assert "conan.env" in inner
    assert "claude.env" in inner


def test_session_inner_resume_name() -> None:
    import argparse

    from vergil_tooling.bin.vrg_vm import _session_inner

    ns = argparse.Namespace(cmd=[], resume="epic-85-adhoc")
    inner = _session_inner(ns, "p", "")
    assert "--resume-name epic-85-adhoc" in inner


def test_session_inner_label() -> None:
    import argparse

    from vergil_tooling.bin.vrg_vm import _session_inner

    ns = argparse.Namespace(cmd=[], resume=None, label="epic-1")
    inner = _session_inner(ns, "p", "")
    assert "--label epic-1" in inner


def test_session_inner_passes_named_instance() -> None:
    # --name reaches the resolver as --instance, so the session name gains a
    # ':<instance>' field (#3066).
    import argparse

    from vergil_tooling.bin.vrg_vm import _session_inner

    ns = argparse.Namespace(cmd=[], resume=None, label="epic-1", name="cloud")
    inner = _session_inner(ns, "o/r", "")
    assert "--instance cloud" in inner


def test_session_inner_omits_instance_for_default() -> None:
    import argparse

    from vergil_tooling.bin.vrg_vm import _session_inner

    ns = argparse.Namespace(cmd=[], resume=None, label="epic-1", name=None)
    inner = _session_inner(ns, "o/r", "")
    assert "--instance" not in inner


def test_cmd_session_rejects_label_with_resume() -> None:
    import argparse

    from vergil_tooling.bin.vrg_vm import _cmd_session

    ns = argparse.Namespace(resume="epic-85", label="epic-1")
    assert _cmd_session(ns) == 1


def test_fresh_flag_rejected() -> None:
    # --fresh is removed: vrg-vm session names two verbs, --label and --resume, so
    # --fresh is an argparse usage error (exit 2) and never reaches the launch.
    import vergil_tooling.bin.vrg_vm as vm

    with (
        patch.object(vm, "_cmd_session", return_value=0) as launch,
        pytest.raises(SystemExit) as exc,
    ):
        main(["session", "vergil-tooling", "--fresh"])
    assert exc.value.code == 2
    launch.assert_not_called()


def test_format_age() -> None:
    from vergil_tooling.lib.session import format_age

    now = 100 * 86400.0
    assert format_age(None, now) == "unknown"
    assert format_age(now - 2 * 3600.0, now) == "2h"  # < 1 day
    assert format_age(now - 5 * 86400.0, now) == "5d"  # >= 1 day


def test_selected_states() -> None:
    import argparse

    from vergil_tooling.bin.vrg_vm import _selected_states

    def ns(**kw: bool) -> argparse.Namespace:
        base = {"all": False, "active": False, "idle": False}
        base.update(kw)
        return argparse.Namespace(**base)

    assert _selected_states(ns()) == {"active", "idle"}  # default
    assert _selected_states(ns(all=True)) == {"active", "idle"}  # --all is recency, not state
    assert _selected_states(ns(active=True)) == {"active"}
    assert _selected_states(ns(idle=True)) == {"idle"}


# -- _resolve_target (issue #99) ----------------------------------------------

_REPO_TOML_HEAD = """\
[project]
repository-type = "tooling"
versioning-scheme = "semver"
branching-model = "library-release"
release-model = "tagged-release"

[dependencies]
vergil = "v2.0"

[ci]
versions = ["3.14"]
"""


def _identities(tmp_path: Path, projects: Path) -> Path:
    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent(f"""\
        default_identity = "vergil-user"
        vergil = "v2.0"

        projects_dir = "{projects}"
        [identities.vergil-user]
        vm_instance = "vergil-user"
    """)
    )
    return p


def _make_repo(projects: Path, org: str, repo: str, vm_section: str = "") -> Path:
    repo_dir = projects / org / repo
    repo_dir.mkdir(parents=True)
    (repo_dir / "vergil.toml").write_text(_REPO_TOML_HEAD + vm_section)
    return repo_dir


def _args(config: Path, workspace: str | None) -> argparse.Namespace:
    return argparse.Namespace(config=config, identity=None, workspace=workspace)


_MQ_VM_SECTION = """
[vm]
packages = ["qemu-system-x86"]

[[vm.apt_repos]]
name = "hashicorp"
key_url = "https://apt.releases.hashicorp.com/gpg"
uri = "https://apt.releases.hashicorp.com"
suite = "noble"
components = "main"

[vm.vergil-user]
cpus = 12
memory = "64GiB"
disk = "300GiB"
vagrant_plugins = ["vagrant-libvirt"]
port_forwards = ["3000|10.50.0.2:3000"]
"""


class TestResolveTarget:
    def test_no_workspace_is_base(self, tmp_path: Path) -> None:
        cfg = _identities(tmp_path, tmp_path / "projects")
        target = _resolve_target(_args(cfg, None))
        assert isinstance(target, Target)
        assert target.org is None
        assert target.repo is None
        assert target.instance == "vergil-user"
        assert target.spec.dedicated is False
        assert target.fingerprint == ""

    def test_repo_without_vergil_toml_is_base(self, tmp_path: Path) -> None:
        projects = tmp_path / "projects"
        (projects / "org" / "plain").mkdir(parents=True)  # no vergil.toml
        cfg = _identities(tmp_path, projects)
        target = _resolve_target(_args(cfg, "org/plain"))
        assert target.spec.dedicated is False
        assert target.instance == "vergil-user"

    def test_plain_repo_with_no_vm_section_is_base(self, tmp_path: Path) -> None:
        projects = tmp_path / "projects"
        _make_repo(projects, "org", "plain")
        cfg = _identities(tmp_path, projects)
        target = _resolve_target(_args(cfg, "org/plain"))
        assert target.spec.dedicated is False
        assert target.instance == "vergil-user"

    def test_spec_repo_is_dedicated(self, tmp_path: Path) -> None:
        projects = tmp_path / "projects"
        _make_repo(projects, "lmf", "mq", _MQ_VM_SECTION)
        cfg = _identities(tmp_path, projects)
        target = _resolve_target(_args(cfg, "lmf/mq"))
        assert target.org == "lmf"
        assert target.repo == "mq"
        assert target.instance == "vergil-user.lmf.mq"
        assert target.spec.dedicated is True
        assert target.spec.cpus == 12
        assert target.spec.vagrant_plugins == ("vagrant-libvirt",)
        assert target.spec.port_forwards == ("3000|10.50.0.2:3000",)
        assert len(target.spec.apt_repos) == 1
        assert target.fingerprint != ""

    def test_packages_only_repo_is_dedicated(self, tmp_path: Path) -> None:
        projects = tmp_path / "projects"
        _make_repo(projects, "org", "pkgonly", '\n[vm]\npackages = ["qemu-system-x86"]\n')
        cfg = _identities(tmp_path, projects)
        target = _resolve_target(_args(cfg, "org/pkgonly"))
        assert target.spec.dedicated is True
        assert target.spec.apt_repos == ()
        assert target.spec.vagrant_plugins == ()
        assert target.spec.port_forwards == ()
        assert target.fingerprint != ""

    def test_one_level_workspace_is_base(self, tmp_path: Path) -> None:
        # The pre-existing 1-level session convention (a bare repo name) stays on base.
        cfg = _identities(tmp_path, tmp_path / "projects")
        target = _resolve_target(_args(cfg, "just-a-repo"))
        assert target.spec.dedicated is False
        assert target.instance == "vergil-user"

    def test_absolute_workspace_is_base(self, tmp_path: Path) -> None:
        cfg = _identities(tmp_path, tmp_path / "projects")
        target = _resolve_target(_args(cfg, "/abs/path"))
        assert target.spec.dedicated is False
        assert target.instance == "vergil-user"

    def test_borrow_redirects_instance_and_spec(self, tmp_path: Path) -> None:
        projects = tmp_path / "projects"
        _make_repo(projects, "lmf", "lab", _MQ_VM_SECTION)
        _make_repo(projects, "lmf", "tooling", '\n[vm]\nshared_from = "lmf/lab"\n')
        cfg = _identities(tmp_path, projects)
        target = _resolve_target(_args(cfg, "lmf/tooling"), borrow_allowed=True)
        # Instance + spec resolve to the LENDER, not the borrower.
        assert target.org == "lmf"
        assert target.repo == "lab"
        assert target.instance == "vergil-user.lmf.lab"
        assert target.spec.dedicated is True
        assert target.spec.cpus == 12

    def test_borrow_fingerprint_matches_lender(self, tmp_path: Path) -> None:
        projects = tmp_path / "projects"
        _make_repo(projects, "lmf", "lab", _MQ_VM_SECTION)
        _make_repo(projects, "lmf", "tooling", '\n[vm]\nshared_from = "lmf/lab"\n')
        cfg = _identities(tmp_path, projects)
        lender = _resolve_target(_args(cfg, "lmf/lab"))
        borrower = _resolve_target(_args(cfg, "lmf/tooling"), borrow_allowed=True)
        assert borrower.fingerprint == lender.fingerprint
        assert borrower.instance == lender.instance


_LENDER_VM = '\n[vm]\npackages = ["qemu-system-x86"]\ncpus = 12\n'
_BORROW_VM = '\n[vm]\nshared_from = "lmf/lab"\n'


class TestResolveBorrow:
    def test_no_shared_from_returns_none(self, tmp_path: Path) -> None:
        projects = tmp_path / "projects"
        _make_repo(projects, "lmf", "lab", _LENDER_VM)
        cfg = _identities(tmp_path, projects)
        _name, _identity, config = _resolve(_args(cfg, None))
        requested_vm = _read_repo_vm(config, "lmf", "lab")
        assert resolve_borrow(config, "lmf", "lab", requested_vm) is None

    def test_borrow_resolves_to_lender(self, tmp_path: Path) -> None:
        projects = tmp_path / "projects"
        _make_repo(projects, "lmf", "lab", _LENDER_VM)
        _make_repo(projects, "lmf", "tooling", _BORROW_VM)
        cfg = _identities(tmp_path, projects)
        _name, _identity, config = _resolve(_args(cfg, None))
        requested_vm = _read_repo_vm(config, "lmf", "tooling")
        borrow = resolve_borrow(config, "lmf", "tooling", requested_vm)
        assert borrow is not None
        assert (borrow.org, borrow.repo) == ("lmf", "lab")
        assert borrow.stanza.cpus == 12

    def test_self_reference_raises(self, tmp_path: Path) -> None:
        projects = tmp_path / "projects"
        _make_repo(projects, "lmf", "tooling", '\n[vm]\nshared_from = "lmf/tooling"\n')
        cfg = _identities(tmp_path, projects)
        _name, _identity, config = _resolve(_args(cfg, None))
        requested_vm = _read_repo_vm(config, "lmf", "tooling")
        with pytest.raises(BorrowError, match="its own VM"):
            resolve_borrow(config, "lmf", "tooling", requested_vm)

    def test_missing_lender_raises(self, tmp_path: Path) -> None:
        projects = tmp_path / "projects"
        _make_repo(projects, "lmf", "tooling", _BORROW_VM)  # lmf/lab does not exist
        cfg = _identities(tmp_path, projects)
        _name, _identity, config = _resolve(_args(cfg, None))
        requested_vm = _read_repo_vm(config, "lmf", "tooling")
        with pytest.raises(BorrowError, match="declares no \\[vm\\] stanza"):
            resolve_borrow(config, "lmf", "tooling", requested_vm)

    def test_lender_without_vm_raises(self, tmp_path: Path) -> None:
        projects = tmp_path / "projects"
        _make_repo(projects, "lmf", "lab")  # vergil.toml but no [vm]
        _make_repo(projects, "lmf", "tooling", _BORROW_VM)
        cfg = _identities(tmp_path, projects)
        _name, _identity, config = _resolve(_args(cfg, None))
        requested_vm = _read_repo_vm(config, "lmf", "tooling")
        with pytest.raises(BorrowError, match="declares no \\[vm\\] stanza"):
            resolve_borrow(config, "lmf", "tooling", requested_vm)

    def test_chain_raises(self, tmp_path: Path) -> None:
        projects = tmp_path / "projects"
        _make_repo(projects, "lmf", "lab", '\n[vm]\nshared_from = "lmf/base"\n')
        _make_repo(projects, "lmf", "base", _LENDER_VM)
        _make_repo(projects, "lmf", "tooling", _BORROW_VM)
        cfg = _identities(tmp_path, projects)
        _name, _identity, config = _resolve(_args(cfg, None))
        requested_vm = _read_repo_vm(config, "lmf", "tooling")
        with pytest.raises(BorrowError, match="chains are not allowed"):
            resolve_borrow(config, "lmf", "tooling", requested_vm)


class TestBorrowBlocks:
    def _setup(self, tmp_path: Path) -> Path:
        projects = tmp_path / "projects"
        _make_repo(projects, "lmf", "lab", _MQ_VM_SECTION)
        _make_repo(projects, "lmf", "tooling", '\n[vm]\nshared_from = "lmf/lab"\n')
        return _identities(tmp_path, projects)

    @pytest.mark.parametrize("command", ["create", "stop", "restart", "destroy", "rebuild"])
    def test_manage_command_blocked_on_borrower(
        self, command: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        cfg = self._setup(tmp_path)
        result = main([command, "lmf/tooling", "--config", str(cfg)])
        assert result == 1
        err = capsys.readouterr().err
        assert "borrows the VM of lmf/lab" in err
        assert f"vrg-vm {command} lmf/lab" in err

    def test_update_blocked_on_borrower(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        cfg = self._setup(tmp_path)
        result = main(["update", "lmf/tooling", "--config", str(cfg)])
        assert result == 1
        assert "borrows the VM of lmf/lab" in capsys.readouterr().err


# A role that declares named instances (a local Lima box + an off-platform cloud
# box) but no usable default. The base [vm.vergil-user] is a shared template the
# two instances inherit — it is NOT itself a bootable box.
_INSTANCES_VM = """
[vm.vergil-user]
packages = ["qemu-system-x86"]

[vm.vergil-user.instances.local]
cpus = 12

[vm.vergil-user.instances.cloud]
backend = "off-platform"
provider = "gcp"
region = "us-central1"
instance = "n2-standard-8"
volume = "200GiB"
"""


# The shape of the real repo behind #4806: the role sizes the box, and the named
# Lima instance adds only a disk, which the base tiers do not carry.
_NAMED_DISK_VM = """
[vm.vergil-user]
cpus = 24
memory = "64GiB"
packages = ["qemu-system-x86"]

[vm.vergil-user.instances.local]
disk = "300GiB"
"""


def _named_args(config: Path, workspace: str, name: str) -> argparse.Namespace:
    return argparse.Namespace(
        config=config, identity=None, workspace=workspace, command="session", name=name
    )


class TestNamedInstanceRequiresName:
    """A repo whose role declares named instances must be addressed with --name.

    Resolving one with no name aborts with a message that lists the instances,
    instead of silently composing a phantom base-only default that then fails a
    downstream 'VM does not exist' check (issue #2251).
    """

    def test_direct_no_name_aborts_listing_instances(self, tmp_path: Path) -> None:
        projects = tmp_path / "projects"
        _make_repo(projects, "lmf", "lab", _INSTANCES_VM)
        cfg = _identities(tmp_path, projects)
        with pytest.raises(SpecError) as exc:
            _resolve_target(_args(cfg, "lmf/lab"))
        msg = str(exc.value)
        assert "--name" in msg
        assert "local" in msg
        assert "cloud" in msg

    def test_borrow_no_name_aborts_listing_instances(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        projects = tmp_path / "projects"
        _make_repo(projects, "lmf", "lab", _INSTANCES_VM)
        _make_repo(projects, "lmf", "tooling", '\n[vm]\nshared_from = "lmf/lab"\n')
        cfg = _identities(tmp_path, projects)
        result = main(["session", "lmf/tooling", "--config", str(cfg)])
        assert result == 1
        err = capsys.readouterr().err
        assert "--name" in err
        assert "local" in err
        assert "cloud" in err

    def test_borrow_with_name_resolves_to_lender_instance(self, tmp_path: Path) -> None:
        projects = tmp_path / "projects"
        _make_repo(projects, "lmf", "lab", _INSTANCES_VM)
        _make_repo(projects, "lmf", "tooling", '\n[vm]\nshared_from = "lmf/lab"\n')
        cfg = _identities(tmp_path, projects)
        target = _resolve_target(_named_args(cfg, "lmf/tooling", "cloud"), borrow_allowed=True)
        assert target.spec.off_platform is True


_OFF_PLATFORM_VM = """
[vm]
backend = "off-platform"
provider = "gcp"
region = "us-central1"
instance = "n2-standard-8"
volume = "300GiB"
"""


class TestOffPlatformDispatch:
    def test_resolve_target_selects_off_platform_backend(self, tmp_path: Path) -> None:
        # An off-platform repo now resolves to a real OffPlatformBackend carrying the
        # cloud spec; the cloud lifecycle stages themselves land in a later task.
        from vergil_tooling.lib.vm_cloud import OffPlatformBackend

        projects = tmp_path / "projects"
        _make_repo(projects, "lmf", "cloud", _OFF_PLATFORM_VM)
        cfg = _identities(tmp_path, projects)
        target = _resolve_target(_args(cfg, "lmf/cloud"))
        assert isinstance(target.backend, OffPlatformBackend)
        assert target.backend.provider_label == "gcp"
        assert target.spec.off_platform


class TestCreateDedicated:
    @pytest.fixture(autouse=True)
    def _stub_instance_meta(self) -> Iterator[None]:
        """The dedicated create/rebuild path writes a real ``~/.lima`` sidecar via
        ``write_instance_meta``. With ``create_vm`` mocked the instance dir never
        exists, so the real writer now refuses (and, before that guard, silently
        poisoned the host's Lima home). Stub it so these unit tests stay hermetic."""
        with patch("vergil_tooling.bin.vrg_vm.write_instance_meta"):
            yield

    @patch("vergil_tooling.bin.vrg_vm.stop_vm")
    @patch("vergil_tooling.bin.vrg_vm.install_tooling")
    @patch("vergil_tooling.bin.vrg_vm.inject_credentials")
    @patch("vergil_tooling.bin.vrg_vm.link_claude_dirs")
    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.create_vm")
    @patch("vergil_tooling.bin.vrg_vm.fetch_template")
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="")
    def test_dedicated_create_passes_spec(
        self,
        _status: MagicMock,
        mock_fetch: MagicMock,
        mock_create: MagicMock,
        _start: MagicMock,
        _link: MagicMock,
        _inject: MagicMock,
        _install: MagicMock,
        _stop: MagicMock,
        tmp_path: Path,
    ) -> None:
        projects = tmp_path / "projects"
        _make_repo(projects, "lmf", "mq", _MQ_VM_SECTION)
        cfg = _identities(tmp_path, projects)
        template = tmp_path / "tpl.yaml"
        template.write_text("x")
        mock_fetch.return_value = template

        assert main(["create", "lmf/mq", "--config", str(cfg)]) == 0
        assert mock_create.call_args.args[0] == "vergil-user.lmf.mq"
        kwargs = mock_create.call_args.kwargs
        assert kwargs["cpus"] == 12
        assert kwargs["memory"] == "64GiB"
        assert kwargs["packages"] == ["qemu-system-x86"]
        assert kwargs["fingerprint"] != ""
        assert len(kwargs["apt_repos"]) == 1
        assert kwargs["vagrant_plugins"] == ["vagrant-libvirt"]
        assert kwargs["port_forwards"] == ["3000|10.50.0.2:3000"]

    @patch("vergil_tooling.bin.vrg_vm.stop_vm")
    @patch("vergil_tooling.bin.vrg_vm.install_tooling")
    @patch("vergil_tooling.bin.vrg_vm.inject_credentials")
    @patch("vergil_tooling.bin.vrg_vm.link_claude_dirs")
    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.create_vm")
    @patch("vergil_tooling.bin.vrg_vm.fetch_template")
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="")
    def test_dedicated_create_packages_only(
        self,
        _status: MagicMock,
        mock_fetch: MagicMock,
        mock_create: MagicMock,
        _start: MagicMock,
        _link: MagicMock,
        _inject: MagicMock,
        _install: MagicMock,
        _stop: MagicMock,
        tmp_path: Path,
    ) -> None:
        projects = tmp_path / "projects"
        _make_repo(projects, "org", "pkgonly", '\n[vm]\npackages = ["qemu-system-x86"]\n')
        cfg = _identities(tmp_path, projects)
        template = tmp_path / "tpl.yaml"
        template.write_text("x")
        mock_fetch.return_value = template

        assert main(["create", "org/pkgonly", "--config", str(cfg)]) == 0
        kwargs = mock_create.call_args.kwargs
        assert kwargs["packages"] == ["qemu-system-x86"]
        assert kwargs["apt_repos"] == []
        assert kwargs["vagrant_plugins"] == []
        assert kwargs["port_forwards"] == []

    @patch("vergil_tooling.bin.vrg_vm.stop_vm")
    @patch("vergil_tooling.bin.vrg_vm.install_tooling")
    @patch("vergil_tooling.bin.vrg_vm.inject_credentials")
    @patch("vergil_tooling.bin.vrg_vm.link_claude_dirs")
    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.create_vm")
    @patch("vergil_tooling.bin.vrg_vm.fetch_template")
    @patch("vergil_tooling.bin.vrg_vm.nested_virt_unsupported_reason", return_value=None)
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="")
    def test_dedicated_create_passes_nested(
        self,
        _status: MagicMock,
        mock_support: MagicMock,
        mock_fetch: MagicMock,
        mock_create: MagicMock,
        _start: MagicMock,
        _link: MagicMock,
        _inject: MagicMock,
        _install: MagicMock,
        _stop: MagicMock,
        tmp_path: Path,
    ) -> None:
        projects = tmp_path / "projects"
        _make_repo(projects, "lmf", "mq", _MQ_VM_SECTION + "\nnested = true\n")
        cfg = _identities(tmp_path, projects)
        template = tmp_path / "tpl.yaml"
        template.write_text("x")
        mock_fetch.return_value = template

        assert main(["create", "lmf/mq", "--config", str(cfg)]) == 0
        mock_support.assert_called_once()
        assert mock_create.call_args.kwargs["nested"] is True

    @patch("vergil_tooling.bin.vrg_vm.install_tooling")
    @patch("vergil_tooling.bin.vrg_vm.inject_credentials")
    @patch("vergil_tooling.bin.vrg_vm.link_claude_dirs")
    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.create_vm")
    @patch("vergil_tooling.bin.vrg_vm.fetch_template")
    @patch(
        "vergil_tooling.bin.vrg_vm.nested_virt_unsupported_reason",
        return_value="macOS 15+ on M3-or-later Apple silicon required",
    )
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="")
    def test_create_aborts_on_unsupported_host_before_build(
        self,
        _status: MagicMock,
        _support: MagicMock,
        mock_fetch: MagicMock,
        mock_create: MagicMock,
        _start: MagicMock,
        _link: MagicMock,
        _inject: MagicMock,
        _install: MagicMock,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        projects = tmp_path / "projects"
        _make_repo(projects, "lmf", "mq", _MQ_VM_SECTION + "\nnested = true\n")
        cfg = _identities(tmp_path, projects)

        assert main(["create", "lmf/mq", "--config", str(cfg)]) == 1
        assert "M3-or-later" in capsys.readouterr().err
        mock_fetch.assert_not_called()
        mock_create.assert_not_called()

    @patch("vergil_tooling.bin.vrg_vm.stop_vm")
    @patch("vergil_tooling.bin.vrg_vm.install_tooling")
    @patch("vergil_tooling.bin.vrg_vm.inject_credentials")
    @patch("vergil_tooling.bin.vrg_vm.link_claude_dirs")
    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.create_vm")
    @patch("vergil_tooling.bin.vrg_vm.fetch_template")
    @patch(
        "vergil_tooling.bin.vrg_vm.nested_virt_unsupported_reason",
        return_value="unsupported host",
    )
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="")
    def test_create_without_nested_skips_host_check(
        self,
        _status: MagicMock,
        mock_support: MagicMock,
        mock_fetch: MagicMock,
        _create: MagicMock,
        _start: MagicMock,
        _link: MagicMock,
        _inject: MagicMock,
        _install: MagicMock,
        _stop: MagicMock,
        tmp_path: Path,
    ) -> None:
        # An unsupported host must not block profiles that never asked for nested.
        projects = tmp_path / "projects"
        _make_repo(projects, "lmf", "mq", _MQ_VM_SECTION)
        cfg = _identities(tmp_path, projects)
        template = tmp_path / "tpl.yaml"
        template.write_text("x")
        mock_fetch.return_value = template

        assert main(["create", "lmf/mq", "--config", str(cfg)]) == 0
        mock_support.assert_not_called()

    @patch("vergil_tooling.bin.vrg_vm.copy_claude_config")
    @patch("vergil_tooling.bin.vrg_vm.link_claude_dirs")
    @patch("vergil_tooling.bin.vrg_vm.install_tooling")
    @patch("vergil_tooling.bin.vrg_vm.inject_credentials")
    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.create_vm")
    @patch("vergil_tooling.bin.vrg_vm.fetch_template")
    @patch(
        "vergil_tooling.bin.vrg_vm.nested_virt_unsupported_reason",
        return_value="unsupported host",
    )
    @patch("vergil_tooling.bin.vrg_vm.delete_vm")
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Stopped")
    def test_rebuild_aborts_on_unsupported_host_before_destroy(
        self,
        _status: MagicMock,
        mock_delete: MagicMock,
        _support: MagicMock,
        mock_fetch: MagicMock,
        _create: MagicMock,
        _start: MagicMock,
        _inject: MagicMock,
        _install: MagicMock,
        _link: MagicMock,
        _copy: MagicMock,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        # The preflight must fire before the old VM is destroyed, or an
        # unsupported host turns a rebuild into a destroy-only operation.
        projects = tmp_path / "projects"
        _make_repo(projects, "lmf", "mq", _MQ_VM_SECTION + "\nnested = true\n")
        cfg = _identities(tmp_path, projects)

        assert main(["rebuild", "lmf/mq", "--config", str(cfg)]) == 1
        assert "unsupported host" in capsys.readouterr().err
        mock_delete.assert_not_called()
        mock_fetch.assert_not_called()

    @patch("vergil_tooling.bin.vrg_vm.stop_vm")
    @patch("vergil_tooling.bin.vrg_vm.copy_claude_config")
    @patch("vergil_tooling.bin.vrg_vm.link_claude_dirs")
    @patch("vergil_tooling.bin.vrg_vm.install_tooling")
    @patch("vergil_tooling.bin.vrg_vm.inject_credentials")
    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.create_vm")
    @patch("vergil_tooling.bin.vrg_vm.fetch_template")
    @patch("vergil_tooling.bin.vrg_vm.delete_vm")
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Stopped")
    def test_dedicated_rebuild_passes_spec(
        self,
        _status: MagicMock,
        _delete: MagicMock,
        mock_fetch: MagicMock,
        mock_create: MagicMock,
        _start: MagicMock,
        _inject: MagicMock,
        _install: MagicMock,
        _link: MagicMock,
        _copy: MagicMock,
        _stop: MagicMock,
        tmp_path: Path,
    ) -> None:
        projects = tmp_path / "projects"
        _make_repo(projects, "lmf", "mq", _MQ_VM_SECTION)
        cfg = _identities(tmp_path, projects)
        template = tmp_path / "tpl.yaml"
        template.write_text("x")
        mock_fetch.return_value = template

        assert main(["rebuild", "lmf/mq", "--config", str(cfg)]) == 0
        assert mock_create.call_args.args[0] == "vergil-user.lmf.mq"
        assert mock_create.call_args.kwargs["fingerprint"] != ""


def _target(*, dedicated: bool, under: tuple[str, ...] = (), fingerprint: str = "fp") -> Target:
    ident = Identity(vm_instance="vergil-user")
    spec = ComposedSpec(
        cpus=12,
        memory="64GiB",
        disk="300GiB",
        stale_days=7,
        packages=(),
        apt_repos=(),
        vagrant_plugins=(),
        port_forwards=(),
        dedicated=dedicated,
        under=under,
    )
    cfg = IdentityConfig(identities={"vergil-user": ident}, default_identity="vergil-user")
    backend = select_backend(spec)
    if dedicated:
        return Target(
            "vergil-user",
            ident,
            cfg,
            "lmf",
            "mq",
            spec,
            "vergil-user.lmf.mq",
            fingerprint,
            backend,
        )
    return Target("vergil-user", ident, cfg, None, None, spec, "vergil-user", "", backend)


class TestPreflight:
    def test_base_passes(self) -> None:
        assert _preflight_target(_target(dedicated=False)) == 0

    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="")
    def test_dedicated_missing_aborts(self, _status: MagicMock) -> None:
        assert _preflight_target(_target(dedicated=True)) == 1

    @patch("vergil_tooling.bin.vrg_vm.vm_spec_status", return_value="needs-rebuild")
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_dedicated_drift_aborts(self, _status: MagicMock, _spec: MagicMock) -> None:
        assert _preflight_target(_target(dedicated=True)) == 1

    @patch("vergil_tooling.bin.vrg_vm.vm_spec_status", return_value="unreachable")
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_dedicated_unreachable_aborts_without_rebuild(
        self, _status: MagicMock, _spec: MagicMock, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # A Running-but-unreachable VM says nothing about its spec. The gate must
        # abort with a reachability message and must NOT tell the user to rebuild.
        assert _preflight_target(_target(dedicated=True)) == 1
        err = capsys.readouterr().err
        assert "reach" in err.lower()
        assert "rebuild" not in err.lower()

    @patch("vergil_tooling.bin.vrg_vm.vm_spec_status", return_value="needs-rebuild")
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Stopped")
    def test_dedicated_stopped_defers_spec_check(
        self, _status: MagicMock, mock_spec: MagicMock
    ) -> None:
        # A stopped guest's fingerprint lives at /etc/vergil/vm-spec.fingerprint
        # and is only readable over `limactl shell` while the VM runs. The drift
        # gate therefore cannot run pre-start; it must not block start (else every
        # stopped dedicated VM is un-startable and falsely told to rebuild). The
        # post-start spec-check stage performs the real check once the VM is up.
        assert _preflight_target(_target(dedicated=True)) == 0
        mock_spec.assert_not_called()

    @patch("vergil_tooling.bin.vrg_vm.vm_spec_status", return_value="ok")
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_dedicated_ok_passes(self, _status: MagicMock, _spec: MagicMock) -> None:
        assert _preflight_target(_target(dedicated=True)) == 0

    @patch("vergil_tooling.bin.vrg_vm.vm_spec_status", return_value="ok")
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_dedicated_under_warns(
        self, _status: MagicMock, _spec: MagicMock, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert _preflight_target(_target(dedicated=True, under=("mem",))) == 0
        assert "under-provisioned" in capsys.readouterr().err

    def test_warn_under_noop_when_empty(self, capsys: pytest.CaptureFixture[str]) -> None:
        _warn_under(_target(dedicated=True, under=()))
        assert capsys.readouterr().err == ""

    def test_target_ref_dedicated_and_base(self) -> None:
        assert _target_ref(_target(dedicated=True)) == "lmf/mq"
        assert _target_ref(_target(dedicated=False)) == "--identity vergil-user"


class TestDedicatedGateThroughCommands:
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="")
    def test_session_aborts_when_dedicated_missing(
        self, _status: MagicMock, tmp_path: Path
    ) -> None:
        projects = tmp_path / "projects"
        _make_repo(projects, "lmf", "mq", _MQ_VM_SECTION)
        cfg = _identities(tmp_path, projects)
        # session uses REMAINDER for `cmd`, so --config must precede the workspace.
        assert main(["session", "--config", str(cfg), "lmf/mq"]) == 1


class TestLifecyclePositional:
    @patch("vergil_tooling.bin.vrg_vm.delete_vm")
    @patch(
        "vergil_tooling.bin.vrg_vm._recorded_state_for_handle",
        return_value=None,  # will be set in test
    )
    def test_destroy_targets_dedicated_instance(
        self, mock_rs: MagicMock, mock_delete: MagicMock, tmp_path: Path
    ) -> None:
        from vergil_tooling.bin.vrg_vm import RecordedState

        # No repo/spec needed: an orphan (repo dropped [vm]) is still reachable by name.
        mock_rs.return_value = RecordedState(lima_instance="vergil-user.lmf.mq", tofu_dirs=[])
        cfg = _identities(tmp_path, tmp_path / "projects")
        assert main(["destroy", "--yes", "lmf/mq", "--config", str(cfg)]) == 0
        mock_delete.assert_called_once_with("vergil-user.lmf.mq")

    @patch("vergil_tooling.bin.vrg_vm.stop_vm")
    def test_stop_targets_dedicated_instance(self, mock_stop: MagicMock, tmp_path: Path) -> None:
        cfg = _identities(tmp_path, tmp_path / "projects")
        assert main(["stop", "lmf/mq", "--config", str(cfg)]) == 0
        mock_stop.assert_called_once_with("vergil-user.lmf.mq")


class TestDiscoverDedicated:
    def test_classifies_instances_via_targeted_reads(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        projects = tmp_path / "projects"
        _make_repo(projects, "org", "present", '\n[vm]\npackages = ["x"]\n')
        _make_repo(projects, "org", "nospec", "")  # valid vergil.toml, no [vm]
        instances = [
            "vergil-user.org.present",  # instance + spec -> present
            "vergil-user.org.gone",  # instance, no repo -> orphaned
            "vergil-user.org.nospec",  # repo without [vm] -> orphaned
            "vergil-user",  # base instance -> ignored (org is None)
            "weird.name",  # unparseable (2 tiers) -> ignored
            "vergil-audit.org.present",  # other identity -> ignored
        ]
        rows = discover_dedicated("vergil-user", instances, str(projects))
        by_repo = {r.repo: r.state for r in rows}
        assert by_repo == {
            "present": "present",
            "gone": "orphaned",
            "nospec": "orphaned",
        }
        assert all(isinstance(r, DedicatedRow) for r in rows)
        assert capsys.readouterr().err == ""  # clean configs -> no warnings

    def test_present_row_carries_parsed_stanza(self, tmp_path: Path) -> None:
        projects = tmp_path / "projects"
        _make_repo(projects, "org", "present", '\n[vm]\npackages = ["x"]\n')
        rows = discover_dedicated("vergil-user", ["vergil-user.org.present"], str(projects))
        assert rows[0].stanza is not None
        assert rows[0].stanza.packages == ["x"]

    def test_broken_config_is_loud_and_conservative(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        projects = tmp_path / "projects"
        broken = projects / "org" / "broken"
        broken.mkdir(parents=True)
        (broken / "vergil.toml").write_text("[invalid toml")  # ConfigError on read
        rows = discover_dedicated("vergil-user", ["vergil-user.org.broken"], str(projects))
        assert [(r.repo, r.state, r.stanza) for r in rows] == [("broken", "present", None)]
        err = capsys.readouterr().err
        assert "WARNING" in err
        assert str(broken / "vergil.toml") in err
        assert "vergil-user.org.broken" in err

    def test_no_instances_means_no_tree_scan(self, tmp_path: Path) -> None:
        projects = tmp_path / "projects"
        # Spec-bearing repos with no instance are NOT enumerated (no tree walk);
        # the session/start preflight gate owns that signal.
        _make_repo(projects, "org", "todo", '\n[vm]\npackages = ["x"]\n')
        assert discover_dedicated("vergil-user", [], str(projects)) == []

    def test_nonexistent_projects_dir(self, tmp_path: Path) -> None:
        rows = discover_dedicated("vergil-user", ["vergil-user.org.gone"], str(tmp_path / "nope"))
        assert [(r.repo, r.state) for r in rows] == [("gone", "orphaned")]


class TestBaseFootprint:
    def test_default_disk_is_100gib(self) -> None:
        ident = Identity(vm_instance="vergil-user")
        assert _base_footprint(ident) == {"cpus": 4, "memory": "4GiB", "disk": "100GiB"}

    def test_identity_disk_overrides_the_base(self) -> None:
        ident = Identity(vm_instance="vergil-user", disk="200GiB")
        assert _base_footprint(ident)["disk"] == "200GiB"


class TestListRows:
    def _identity(self, **over: Any) -> Identity:
        base: dict[str, Any] = {
            "vm_instance": "vergil-user",
            "cpus": 4,
            "memory": "4GiB",
            "disk": "50GiB",
        }
        base.update(over)
        return Identity(**base)

    def _row(self, rows: list[dict[str, object]], scope: str) -> dict[str, object]:
        return next(r for r in rows if r["scope"] == scope)

    def _present(self, projects: Path) -> list[DedicatedRow]:
        """One present lmf/mq row with its stanza threaded through discovery."""
        _make_repo(projects, "lmf", "mq", _MQ_VM_SECTION)
        return discover_dedicated("vergil-user", ["vergil-user.lmf.mq"], str(projects))

    @patch("vergil_tooling.bin.vrg_vm.spec_fingerprint", return_value="fp")
    def test_base_and_present_running_ok(self, _fp: MagicMock, tmp_path: Path) -> None:
        projects = tmp_path / "projects"
        ident = self._identity()
        dedic = self._present(projects)
        status = {"vergil-user": "Running", "vergil-user.lmf.mq": "Running"}
        probes = {"vergil-user": (2, 1, None), "vergil-user.lmf.mq": (2, 1, "fp")}
        rows = _list_rows("vergil-user", ident, dedic, status, probes)
        base = self._row(rows, "base")
        ded = self._row(rows, "lmf/mq")
        assert base["cpus"] == 4
        assert base["agents"] == "2"
        assert base["humans"] == "1"
        assert ded["cpus"] == 12
        assert ded["spec"] == "ok"

    @patch("vergil_tooling.bin.vrg_vm.spec_fingerprint", return_value="fp")
    def test_present_running_needs_rebuild(self, _fp: MagicMock, tmp_path: Path) -> None:
        projects = tmp_path / "projects"
        ident = self._identity()
        dedic = self._present(projects)
        status = {"vergil-user.lmf.mq": "Running"}
        probes = {"vergil-user.lmf.mq": (0, 0, "stale")}
        rows = _list_rows("vergil-user", ident, dedic, status, probes)
        assert self._row(rows, "lmf/mq")["spec"] == "NEEDS-REBUILD"

    @patch("vergil_tooling.bin.vrg_vm.spec_fingerprint", return_value="fp")
    def test_present_running_missing_fingerprint_needs_rebuild(
        self, _fp: MagicMock, tmp_path: Path
    ) -> None:
        projects = tmp_path / "projects"
        ident = self._identity()
        dedic = self._present(projects)
        status = {"vergil-user.lmf.mq": "Running"}
        probes = {"vergil-user.lmf.mq": (0, 0, None)}
        rows = _list_rows("vergil-user", ident, dedic, status, probes)
        assert self._row(rows, "lmf/mq")["spec"] == "NEEDS-REBUILD"

    @patch("vergil_tooling.bin.vrg_vm.spec_fingerprint", return_value="fp")
    def test_present_running_under(self, _fp: MagicMock, tmp_path: Path) -> None:
        projects = tmp_path / "projects"
        ident = self._identity(overrides={("lmf", "mq"): {"memory": "32GiB"}})
        dedic = self._present(projects)
        status = {"vergil-user.lmf.mq": "Running"}
        probes = {"vergil-user.lmf.mq": (0, 0, "fp")}
        rows = _list_rows("vergil-user", ident, dedic, status, probes)
        assert "under (mem)" in str(self._row(rows, "lmf/mq")["spec"])

    def test_present_not_running_is_ok(self, tmp_path: Path) -> None:
        projects = tmp_path / "projects"
        ident = self._identity()
        dedic = self._present(projects)
        rows = _list_rows("vergil-user", ident, dedic, {}, {})  # nothing running
        ded = self._row(rows, "lmf/mq")
        assert ded["spec"] == "ok"
        assert ded["agents"] == "—"

    def test_present_without_stanza_uses_base(self) -> None:
        # An unverified present row (broken config -> stanza None) falls back
        # to the base footprint.
        ident = self._identity()
        dedic = [DedicatedRow("lmf", "mq", "vergil-user.lmf.mq", "present", None)]
        rows = _list_rows("vergil-user", ident, dedic, {}, {})
        assert self._row(rows, "lmf/mq")["cpus"] == 4  # stanza None -> base footprint

    def test_orphaned(self) -> None:
        ident = self._identity()
        dedic = [DedicatedRow("o", "gone", "vergil-user.o.gone", "orphaned")]
        rows = _list_rows("vergil-user", ident, dedic, {}, {})
        assert self._row(rows, "o/gone")["spec"] == "orphaned"

    @patch("vergil_tooling.bin.vrg_vm.spec_fingerprint", return_value="fp")
    def test_a_failed_probe_shows_an_error_marker(self, _fp: MagicMock, tmp_path: Path) -> None:
        projects = tmp_path / "projects"
        ident = self._identity()
        dedic = self._present(projects)
        status = {"vergil-user": "Running", "vergil-user.lmf.mq": "Running"}
        probes = {"vergil-user": ProbeError("x"), "vergil-user.lmf.mq": ProbeError("y")}
        rows = _list_rows("vergil-user", ident, dedic, status, probes)
        base = self._row(rows, "base")
        ded = self._row(rows, "lmf/mq")
        assert (base["agents"], base["humans"]) == ("error", "error")
        assert (ded["agents"], ded["humans"]) == ("error", "error")
        assert ded["spec"] == "unknown (probe failed)"

    def test_orphaned_running_shows_occupancy(self) -> None:
        ident = self._identity()
        dedic = [DedicatedRow("o", "gone", "vergil-user.o.gone", "orphaned")]
        status = {"vergil-user.o.gone": "Running"}
        probes = {"vergil-user.o.gone": (1, 0, None)}
        rows = _list_rows("vergil-user", ident, dedic, status, probes)
        assert self._row(rows, "o/gone")["agents"] == "1"

    def test_disk_shows_the_actual_lima_size_when_it_matches(self) -> None:
        ident = self._identity()  # configured 50GiB
        rows = _list_rows("vergil-user", ident, [], {}, {}, {"vergil-user": 50 * 1024**3})
        assert self._row(rows, "base")["disk"] == "50GiB"

    def test_disk_marks_an_actual_size_that_differs_from_the_configured(self) -> None:
        # A base box created at 50GiB before its identity moved to 100GiB: list
        # must not claim the configured 100GiB it does not have (#5031).
        ident = self._identity(disk="100GiB")
        rows = _list_rows("vergil-user", ident, [], {}, {}, {"vergil-user": 50 * 1024**3})
        assert self._row(rows, "base")["disk"] == "50GiB≠100GiB"

    def test_disk_marks_a_dedicated_vm_whose_disk_differs(self, tmp_path: Path) -> None:
        projects = tmp_path / "projects"
        ident = self._identity()  # the mq repo declares 300GiB
        dedic = self._present(projects)
        disks = {"vergil-user.lmf.mq": 200 * 1024**3}
        rows = _list_rows("vergil-user", ident, dedic, {}, {}, disks)
        assert self._row(rows, "lmf/mq")["disk"] == "200GiB≠300GiB"

    def test_disk_shows_a_fractional_size_to_one_decimal(self) -> None:
        ident = self._identity()
        disks = {"vergil-user": 50 * 1024**3 + 512 * 1024**2}
        rows = _list_rows("vergil-user", ident, [], {}, {}, disks)
        assert self._row(rows, "base")["disk"] == "50.5GiB≠50GiB"

    def test_disk_is_the_configured_size_without_a_lima_record(self) -> None:
        ident = self._identity()
        rows = _list_rows("vergil-user", ident, [], {}, {})  # VM never created
        assert self._row(rows, "base")["disk"] == "50GiB"

    def test_orphaned_disk_shows_the_actual_size(self) -> None:
        # An orphaned VM has no configured size; its actual one is still shown.
        ident = self._identity()
        dedic = [DedicatedRow("o", "gone", "vergil-user.o.gone", "orphaned")]
        rows = _list_rows("vergil-user", ident, dedic, {}, {}, {"vergil-user.o.gone": 30 * 1024**3})
        assert self._row(rows, "o/gone")["disk"] == "30GiB"
        rows = _list_rows("vergil-user", ident, dedic, {}, {})
        assert self._row(rows, "o/gone")["disk"] == "—"

    def _rebuilt_named(
        self, tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> tuple[Path, Target, str]:
        """Build lmf/lab's `local` instance through the create/rebuild path.

        create_vm is stubbed to make the Lima instance dir (as limactl create
        does) and keep the fingerprint it was asked to stamp, so the sidecar
        that list reads the instance name back from is the real one.
        """
        projects = tmp_path / "projects"
        _make_repo(projects, "lmf", "lab", _NAMED_DISK_VM)
        cfg = _identities(tmp_path, projects)
        target = _resolve_target(_named_args(cfg, "lmf/lab", "local"))
        stamped: list[str] = []

        def fake_create(instance: str, *_a: object, **kw: object) -> None:
            (home / ".lima" / instance).mkdir(parents=True)
            stamped.append(str(kw["fingerprint"]))

        monkeypatch.setattr("vergil_tooling.bin.vrg_vm.create_vm", fake_create)
        _create_from_target(target, tmp_path / "t.yaml")
        return projects, target, stamped[0]

    def test_named_instance_is_ok_right_after_rebuild(
        self, tmp_path: Path, short_home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A named instance whose overlay sets a scalar (here disk) reads ok
        against the fingerprint create/rebuild stamped, with the overlay's
        disk in the row (#4806)."""
        projects, target, stamped = self._rebuilt_named(tmp_path, short_home, monkeypatch)
        dedic = discover_dedicated("vergil-user", [target.instance], str(projects))
        status = {target.instance: "Running"}
        probes = {target.instance: (0, 0, stamped)}
        rows = _list_rows("vergil-user", target.identity, dedic, status, probes)
        row = self._row(rows, "lmf/lab")
        assert row["instance"] == "local"
        assert row["spec"] == "ok"
        assert (row["cpus"], row["memory"], row["disk"]) == (24, "64GiB", "300GiB")

    def test_named_instance_no_longer_declared_is_orphaned(
        self, tmp_path: Path, short_home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        projects, target, _stamped = self._rebuilt_named(tmp_path, short_home, monkeypatch)
        (projects / "lmf" / "lab" / "vergil.toml").write_text(
            _REPO_TOML_HEAD + "\n[vm.vergil-user]\ncpus = 24\n"
        )
        dedic = discover_dedicated("vergil-user", [target.instance], str(projects))
        assert [(d.state, d.stanza) for d in dedic] == [("orphaned", None)]
        rows = _list_rows("vergil-user", target.identity, dedic, {}, {})
        assert self._row(rows, "lmf/lab")["spec"] == "orphaned"

    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="")
    def test_start_aborts_when_dedicated_missing(self, _status: MagicMock, tmp_path: Path) -> None:
        projects = tmp_path / "projects"
        _make_repo(projects, "lmf", "mq", _MQ_VM_SECTION)
        cfg = _identities(tmp_path, projects)
        assert main(["start", "lmf/mq", "--config", str(cfg)]) == 1

    def test_volume_rows_include_landed_machine_type(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("HOME", str(tmp_path))
        provider = tmp_path / ".config" / "vergil" / "tofu" / "vergil-lmf-cloud" / "gcp"
        provider.mkdir(parents=True)
        (provider / "volume.tfstate").write_text(
            json.dumps(
                {
                    "resources": [
                        {
                            "type": "google_compute_disk",
                            "instances": [
                                {
                                    "attributes": {
                                        "name": "vergil-lmf-cloud-data",
                                        "size": 300,
                                        "zone": "us-central1-f",
                                        "labels": {},
                                    }
                                }
                            ],
                        }
                    ]
                }
            )
        )
        (provider / "vm.tfstate").write_text(
            json.dumps(
                {
                    "resources": [
                        {
                            "type": "google_compute_instance",
                            "instances": [{"attributes": {"machine_type": "n2d-standard-8"}}],
                        }
                    ]
                }
            )
        )
        rows = _volume_rows()
        assert rows
        assert rows[0]["vm_type"] == "n2d-standard-8"


class TestProbeRunning:
    def _identity(self, tmp_path: Path) -> Identity:
        return Identity(vm_instance="vergil-user")

    @patch("vergil_tooling.bin.vrg_vm.vm_probe")
    def test_probes_running_only_with_fingerprint_for_present(
        self, mock_probe: MagicMock, tmp_path: Path
    ) -> None:
        mock_probe.side_effect = lambda _transport, *, fingerprint=False: (
            (1, 0, "fp") if fingerprint else (1, 0, None)
        )
        identities = {"vergil-user": self._identity(tmp_path)}
        discovered = {
            "vergil-user": [
                DedicatedRow("lmf", "mq", "vergil-user.lmf.mq", "present", None),
                DedicatedRow("o", "gone", "vergil-user.o.gone", "orphaned"),
                DedicatedRow("o", "off", "vergil-user.o.off", "present", None),
            ]
        }
        status = {
            "vergil-user": "Running",
            "vergil-user.lmf.mq": "Running",
            "vergil-user.o.gone": "Running",
            "vergil-user.o.off": "Stopped",
        }
        probes = _probe_running(identities, discovered, status)
        assert probes == {
            "vergil-user": (1, 0, None),
            "vergil-user.lmf.mq": (1, 0, "fp"),
            "vergil-user.o.gone": (1, 0, None),
        }
        wants = {c.args[0].instance: c.kwargs["fingerprint"] for c in mock_probe.call_args_list}
        assert wants == {
            "vergil-user": False,  # base: occupancy only
            "vergil-user.lmf.mq": True,  # present dedicated: combined probe
            "vergil-user.o.gone": False,  # orphaned: no spec to compare
        }
        assert all(isinstance(c.args[0], LimaTransport) for c in mock_probe.call_args_list)

    @patch("vergil_tooling.bin.vrg_vm.vm_probe")
    def test_nothing_running_probes_nothing(self, mock_probe: MagicMock, tmp_path: Path) -> None:
        identities = {"vergil-user": self._identity(tmp_path)}
        discovered: dict[str, list[DedicatedRow]] = {"vergil-user": []}
        assert _probe_running(identities, discovered, {"vergil-user": "Stopped"}) == {}
        mock_probe.assert_not_called()

    @patch("vergil_tooling.bin.vrg_vm.vm_probe")
    def test_a_failed_probe_is_kept_per_vm(
        self, mock_probe: MagicMock, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """GHSA-ch78-r3p7-2wmx: one VM's unparseable output does not abort the others."""
        failure = ProbeError("the occupancy probe returned no occupancy line: 'garbage'")

        def probe(transport: LimaTransport, *, fingerprint: bool = False) -> object:
            if transport.instance == "vergil-user.o.gone":
                raise failure
            return (1, 0, None)

        mock_probe.side_effect = probe
        identities = {"vergil-user": self._identity(tmp_path)}
        discovered = {"vergil-user": [DedicatedRow("o", "gone", "vergil-user.o.gone", "orphaned")]}
        status = {"vergil-user": "Running", "vergil-user.o.gone": "Running"}
        probes = _probe_running(identities, discovered, status)
        assert probes == {"vergil-user": (1, 0, None), "vergil-user.o.gone": failure}
        assert "vergil-user.o.gone: the occupancy probe returned no occupancy line" in (
            capsys.readouterr().err
        )

    @patch("vergil_tooling.bin.vrg_vm.vm_probe", side_effect=RuntimeError("boom"))
    def test_probe_errors_propagate(self, _probe: MagicMock, tmp_path: Path) -> None:
        # Parallelization must not swallow new error modes: anything beyond
        # vm_probe's ProbeError contract surfaces to the caller.
        identities = {"vergil-user": self._identity(tmp_path)}
        discovered: dict[str, list[DedicatedRow]] = {"vergil-user": []}
        with pytest.raises(RuntimeError, match="boom"):
            _probe_running(identities, discovered, {"vergil-user": "Running"})


def _lifecycle_target(tmp_path: Path) -> Any:
    from vergil_tooling.lib.identity import load_config
    from vergil_tooling.lib.vm_spec import compose_vm_spec

    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent("""\
        default_identity = "vergil"
        vergil = "v2.0"

        projects_dir = "/home/user/projects"
        [identities.vergil]
        vm_instance = "vergil-agent"
    """)
    )
    config = load_config(p)
    identity = config.identities["vergil"]
    spec = compose_vm_spec(
        identity="vergil",
        base={"cpus": 4, "memory": "4GiB", "disk": "50GiB"},
        stanza=None,
        override=None,
    )
    backend = select_backend(spec)
    return Target("vergil", identity, config, None, None, spec, "vergil-agent", "", backend)


class TestLifecycleStages:
    def test_create_stage_order_and_modes(self) -> None:
        from vergil_tooling.bin.vrg_vm import _create_stages

        stages = _create_stages()
        assert [s.name for s in stages] == [
            "fetch-template",
            "create",
            "start",
            "link-config",
            "credentials",
            "tooling",
            "cycle-ssh",
            "tooling-check",
        ]
        assert all(s.mode == "fail_fast" for s in stages)

    def test_create_check_runs_on_a_fresh_session(self) -> None:
        # #4742: the bare non-login check never rides the connection opened before
        # provisioning: on Lima it runs after cycle-ssh, on the cloud after close().
        from vergil_tooling.bin import vrg_vm  # noqa: PLC0415

        for stages in (vrg_vm._create_stages(), vrg_vm._rebuild_stages()):
            names = [s.name for s in stages]
            assert names.index("tooling-check") > names.index("cycle-ssh")
            check = next(s for s in stages if s.name == "tooling-check")
            assert check.fn is vrg_vm._st_check_tooling

        state = MagicMock()
        with patch("vergil_tooling.bin.vrg_vm.check_tooling") as check_tooling:
            vrg_vm._st_check_tooling(state)
        check_tooling.assert_called_once_with(state.target.backend.transport.return_value)

        order: list[str] = []
        cloud = MagicMock()
        cloud.vergil_version = "v2.1"
        cloud.transport.close.side_effect = lambda: order.append("close")
        with (
            patch(
                "vergil_tooling.bin.vrg_vm.install_tooling",
                side_effect=lambda *_a: order.append("install"),
            ),
            patch(
                "vergil_tooling.bin.vrg_vm.check_tooling",
                side_effect=lambda _t: order.append("check"),
            ),
        ):
            vrg_vm._cs_tooling(cloud)
        assert order == ["install", "close", "check"]

    def test_start_stage_order_and_modes(self) -> None:
        from vergil_tooling.bin.vrg_vm import _start_stages

        stages = _start_stages()
        assert [s.name for s in stages] == [
            "start",
            "spec-check",
            "credentials",
            "copy-config",
            "update-tooling",
            "update-plugins",
        ]
        modes = {s.name: s.mode for s in stages}
        # spec-check verifies the freshly-booted guest's fingerprint; it is
        # non-fatal (warn) so a drifted-but-running VM stays usable, and it sits
        # immediately after start so the warning surfaces before later work.
        # update-plugins is fail_fast (#5562): a session started without its
        # plugins silently lacks the paad and vergil skills, so a failed refresh
        # fails the start. update-tooling stays warn.
        assert modes == {
            "start": "fail_fast",
            "spec-check": "warn",
            "credentials": "fail_fast",
            "copy-config": "fail_fast",
            "update-tooling": "warn",
            "update-plugins": "fail_fast",
        }

    def test_rebuild_stage_order_and_modes(self) -> None:
        from vergil_tooling.bin.vrg_vm import _rebuild_stages

        stages = _rebuild_stages()
        assert [s.name for s in stages] == [
            "destroy",
            "fetch-template",
            "create",
            "start",
            "credentials",
            "tooling",
            "copy-config",
            "update-plugins",
            "cycle-ssh",
            "tooling-check",
        ]
        # Every stage is fail_fast: a failed plugin refresh fails the rebuild
        # (#5562), so the VM never comes up without its plugins.
        assert all(s.mode == "fail_fast" for s in stages)

    def test_st_create_requires_template(self, tmp_path: Path) -> None:
        from vergil_tooling.bin.vrg_vm import _LifecycleState, _st_create

        state = _LifecycleState(target=_lifecycle_target(tmp_path))
        with pytest.raises(RuntimeError, match="fetch-template did not run"):
            _st_create(state)

    def test_st_update_tooling_resolves_fallback(self, tmp_path: Path) -> None:
        from vergil_tooling.bin.vrg_vm import _LifecycleState, _st_update_tooling

        state = _LifecycleState(target=_lifecycle_target(tmp_path))
        with patch("vergil_tooling.bin.vrg_vm.update_tooling") as m_update:
            _st_update_tooling(state)
        m_update.assert_called_once_with(ANY, fallback_tag="v2.0")
        _assert_transport(m_update, "vergil-agent")

    def test_st_cycle_ssh_stops_then_starts(self, tmp_path: Path) -> None:
        # The cycle must be a stop *then* a start: only a full power cycle is
        # guaranteed to drop the stale boot-time SSH ControlMaster (#1463).
        from vergil_tooling.bin.vrg_vm import _LifecycleState, _st_cycle_ssh

        state = _LifecycleState(target=_lifecycle_target(tmp_path), timeout="45m")
        manager = MagicMock()
        with (
            patch("vergil_tooling.bin.vrg_vm.stop_vm") as m_stop,
            patch("vergil_tooling.bin.vrg_vm.start_vm") as m_start,
        ):
            manager.attach_mock(m_stop, "stop_vm")
            manager.attach_mock(m_start, "start_vm")
            _st_cycle_ssh(state)
        assert manager.mock_calls == [
            call.stop_vm("vergil-agent"),
            call.start_vm("vergil-agent", timeout="45m"),
        ]


class TestSpecCheckStage:
    """The post-start drift check: now the guest is up, its stamped fingerprint
    is finally readable. Warn-mode — it raises to surface a non-fatal ⚠, never
    aborts the start, and is skipped entirely for non-dedicated (base) targets."""

    @patch("vergil_tooling.bin.vrg_vm.vm_spec_status", return_value="needs-rebuild")
    def test_warns_on_drift(self, _spec: MagicMock) -> None:
        from vergil_tooling.bin.vrg_vm import (
            SpecDriftError,
            _LifecycleState,
            _st_spec_check,
        )

        with pytest.raises(SpecDriftError) as exc:
            _st_spec_check(_LifecycleState(target=_target(dedicated=True)))
        # The warning must carry the actionable rebuild command.
        assert "rebuild" in str(exc.value).lower()

    @patch("vergil_tooling.bin.vrg_vm.vm_spec_status", return_value="unreachable")
    def test_warns_unreachable_not_drift(self, _spec: MagicMock) -> None:
        from vergil_tooling.bin.vrg_vm import (
            SpecCheckUnreachableError,
            _LifecycleState,
            _st_spec_check,
        )

        # Post-start, a VM we cannot reach must warn about reachability — never
        # raise drift or suggest a rebuild (the spec was never read).
        with pytest.raises(SpecCheckUnreachableError) as exc:
            _st_spec_check(_LifecycleState(target=_target(dedicated=True)))
        assert "reach" in str(exc.value).lower()
        assert "rebuild" not in str(exc.value).lower()

    @patch("vergil_tooling.bin.vrg_vm.vm_spec_status", return_value="ok")
    def test_silent_when_in_spec(self, _spec: MagicMock) -> None:
        from vergil_tooling.bin.vrg_vm import _LifecycleState, _st_spec_check

        # In spec -> no raise (stage records "ok").
        _st_spec_check(_LifecycleState(target=_target(dedicated=True)))

    @patch("vergil_tooling.bin.vrg_vm.vm_spec_status")
    def test_skips_base_target(self, mock_spec: MagicMock) -> None:
        from vergil_tooling.bin.vrg_vm import _LifecycleState, _st_spec_check

        # A base (non-dedicated) box carries no per-repo spec to drift from.
        _st_spec_check(_LifecycleState(target=_target(dedicated=False)))
        mock_spec.assert_not_called()


class TestRunLifecycle:
    def _args(self) -> argparse.Namespace:
        return argparse.Namespace(output_window=5, output_format="plain")

    def test_cleans_up_template_on_success(self, tmp_path: Path) -> None:
        from vergil_tooling.bin.vrg_vm import _LifecycleState, _run_lifecycle
        from vergil_tooling.lib.progress import Stage

        template = tmp_path / "template.yaml"
        template.write_text("cpus: 4")
        state = _LifecycleState(target=_lifecycle_target(tmp_path), template=template)
        rc = _run_lifecycle(
            "create",
            state,
            [Stage("noop", lambda ctx: None, mode="fail_fast")],
            self._args(),
        )
        assert rc == 0
        assert not template.exists()

    def test_cleans_up_template_on_failure(self, tmp_path: Path) -> None:
        from vergil_tooling.bin.vrg_vm import _LifecycleState, _run_lifecycle
        from vergil_tooling.lib.progress import Stage

        def _boom(ctx: object) -> None:
            msg = "boom"
            raise RuntimeError(msg)

        template = tmp_path / "template.yaml"
        template.write_text("cpus: 4")
        state = _LifecycleState(target=_lifecycle_target(tmp_path), template=template)
        rc = _run_lifecycle("create", state, [Stage("bad", _boom, mode="fail_fast")], self._args())
        assert rc == 1
        assert not template.exists()

    @patch("vergil_tooling.bin.vrg_vm.update_plugins")
    @patch("vergil_tooling.bin.vrg_vm.copy_claude_config")
    @patch(
        "vergil_tooling.bin.vrg_vm.update_tooling",
        side_effect=RuntimeError("update failed"),
    )
    @patch("vergil_tooling.bin.vrg_vm.inject_credentials")
    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.vm_age_days", return_value=1.0)
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Stopped")
    def test_start_update_failure_is_warning_not_error(
        self,
        _status: MagicMock,
        _age: MagicMock,
        _start: MagicMock,
        _inject: MagicMock,
        _update: MagicMock,
        _copy: MagicMock,
        _plugins: MagicMock,
        config_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        # warn-mode stage: a failed tooling update must not fail the start.
        result = main(["start", "--config", str(config_file), "--output-format", "plain"])
        assert result == 0
        out = capsys.readouterr().out
        assert "⚠  warnings (non-fatal):" in out
        assert "update-tooling — RuntimeError: update failed" in out

    @patch(
        "vergil_tooling.bin.vrg_vm.update_plugins",
        side_effect=RuntimeError("plugin refresh failed"),
    )
    @patch("vergil_tooling.bin.vrg_vm.copy_claude_config")
    @patch("vergil_tooling.bin.vrg_vm.update_tooling")
    @patch("vergil_tooling.bin.vrg_vm.inject_credentials")
    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.vm_age_days", return_value=1.0)
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Stopped")
    def test_start_plugin_failure_fails_the_start(
        self,
        _status: MagicMock,
        _age: MagicMock,
        _start: MagicMock,
        _inject: MagicMock,
        _update: MagicMock,
        _copy: MagicMock,
        _plugins: MagicMock,
        config_file: Path,
    ) -> None:
        # #5562: update-plugins is fail_fast, so a failed plugin refresh exits 1
        # rather than finishing the start with the plugins missing.
        result = main(["start", "--config", str(config_file), "--output-format", "plain"])
        assert result == 1


class TestLogRoot:
    def test_inside_repo_uses_toplevel(self, tmp_path: Path) -> None:
        completed = MagicMock(returncode=0, stdout=f"{tmp_path}\n")
        with patch("vergil_tooling.bin.vrg_vm.subprocess.run", return_value=completed):
            assert _REAL_LOG_ROOT() == tmp_path

    def test_outside_repo_falls_back_to_home(self) -> None:
        completed = MagicMock(returncode=128, stdout="")
        with patch("vergil_tooling.bin.vrg_vm.subprocess.run", return_value=completed):
            assert _REAL_LOG_ROOT() == Path.home()


class TestPluginStage:
    def test_start_pipeline_includes_update_plugins(self) -> None:
        from vergil_tooling.bin.vrg_vm import _start_stages

        names = [s.name for s in _start_stages()]
        assert "update-plugins" in names
        # Runs after tooling, in fail_fast mode (#5562).
        assert names.index("update-plugins") > names.index("update-tooling")
        stage = next(s for s in _start_stages() if s.name == "update-plugins")
        assert stage.mode == "fail_fast"

    def test_rebuild_pipeline_includes_update_plugins(self) -> None:
        from vergil_tooling.bin.vrg_vm import _rebuild_stages

        names = [s.name for s in _rebuild_stages()]
        assert "update-plugins" in names
        stage = next(s for s in _rebuild_stages() if s.name == "update-plugins")
        assert stage.mode == "fail_fast"


# --- Off-platform (cloud) lifecycle ------------------------------------------


@pytest.fixture()
def _cloud_repo(tmp_path: Path) -> Path:
    """An identities.toml whose lmf/cloud repo declares an off-platform [vm]."""
    projects = tmp_path / "projects"
    _make_repo(projects, "lmf", "cloud", _OFF_PLATFORM_VM)
    return _identities(tmp_path, projects)


class _CloudPatches:
    """Bundle of patches that stub the entire cloud engine + backend surface.

    Patches ``vm_cloud.*`` module functions (vrg_vm calls them via the module),
    the credential/tooling helpers imported by name into vrg_vm, and the
    OffPlatformBackend methods that talk to gcloud/tofu.
    """

    def __init__(self, state_dir: Path, *, status: str = "") -> None:
        self.state_dir = state_dir
        self.status = status

    def __enter__(self) -> dict[str, MagicMock]:
        self._ctx = []
        mocks: dict[str, MagicMock] = {}

        _unset = object()

        def _patch(target: str, return_value: object = _unset) -> MagicMock | AsyncMock:
            if return_value is _unset:
                p = patch(target)
            else:
                p = patch(target, return_value=return_value)
            mock = p.start()
            mocks[target.rsplit(".", 1)[-1]] = mock
            self._ctx.append(p)
            return mock

        modules_root = self.state_dir / "modules"
        modules_root.mkdir(parents=True, exist_ok=True)
        _patch("vergil_tooling.bin.vrg_vm.vm_cloud.fetch_modules", return_value=modules_root)
        _patch(
            "vergil_tooling.bin.vrg_vm.vm_cloud.apply_volume",
            return_value=("vol-123", "us-central1-a"),
        )
        _patch(
            "vergil_tooling.bin.vrg_vm.vm_cloud.apply_vm",
            return_value={"host": "cloud-host"},
        )
        # region_zones is now dispatched through backend.strategy — patch the GCP
        # implementation so the test never shells out to gcloud.
        _patch(
            "vergil_tooling.lib.vm_provider.GcpStrategy.region_zones",
            return_value=["us-central1-a", "us-central1-b", "us-central1-c"],
        )
        _patch("vergil_tooling.bin.vrg_vm.vm_cloud.await_readiness")
        _patch("vergil_tooling.bin.vrg_vm.vm_cloud.bootstrap_volume")
        _patch("vergil_tooling.bin.vrg_vm.vm_cloud.link_cloud_claude_dirs")
        _patch(
            "vergil_tooling.bin.vrg_vm.vm_cloud.ensure_host_path",
            return_value="/Users/me/dev/projects/lmf/cloud",
        )
        _patch("vergil_tooling.bin.vrg_vm.vm_memory.project_memory")
        _patch("vergil_tooling.bin.vrg_vm.vm_memory.verify_projection")
        _patch("vergil_tooling.bin.vrg_vm.copy_claude_config")
        _patch("vergil_tooling.bin.vrg_vm.vm_cloud.preflight")
        _patch("vergil_tooling.bin.vrg_vm.vm_cloud.destroy_vm")
        _patch("vergil_tooling.bin.vrg_vm.vm_cloud.destroy_volume")
        _patch("vergil_tooling.bin.vrg_vm.inject_credentials")
        _patch("vergil_tooling.bin.vrg_vm.install_tooling")
        _patch(
            "vergil_tooling.lib.vm_cloud.OffPlatformBackend.state_dir",
            return_value=self.state_dir,
        )
        _patch(
            "vergil_tooling.lib.vm_cloud.OffPlatformBackend.status",
            return_value=self.status,
        )
        _patch(
            "vergil_tooling.lib.vm_cloud.OffPlatformBackend.transport",
            return_value=MagicMock(),
        )
        return mocks

    def __exit__(self, *exc: object) -> None:
        for p in reversed(self._ctx):
            p.stop()


class TestCandidateZones:
    def test_configured_zone_is_tried_first(self) -> None:
        backend = MagicMock()
        backend.spec.region = "us-central1"
        backend.spec.zone = "us-central1-c"
        backend.strategy.region_zones.return_value = [
            "us-central1-a",
            "us-central1-b",
            "us-central1-c",
        ]
        assert _candidate_zones(backend) == ["us-central1-c", "us-central1-a", "us-central1-b"]

    def test_no_configured_zone_returns_all_region_zones(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        backend = MagicMock()
        backend.spec.region = "us-central1"
        backend.spec.zone = ""
        backend.strategy.region_zones.return_value = ["us-central1-a", "us-central1-b"]
        monkeypatch.setattr("vergil_tooling.bin.vrg_vm.random.shuffle", lambda _seq: None)
        assert _candidate_zones(backend) == ["us-central1-a", "us-central1-b"]


class TestCloudStageGuards:
    def _state(self, tmp_path: Path) -> _CloudState:
        projects = tmp_path / "projects"
        _make_repo(projects, "lmf", "cloud", _OFF_PLATFORM_VM)
        cfg = _identities(tmp_path, projects)
        target = _resolve_target(_args(cfg, "lmf/cloud"))
        return _CloudState(
            target=target,
            backend=_cloud_backend(target),
            state_dir=tmp_path / "state",
        )

    def test_tofu_volume_reattach_skips_zone_sweep(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # An existing volume.tfstate means a reattach: the zonal disk is pinned, so no
        # zone enumeration/fallback (#1813).
        state = self._state(tmp_path)
        state.modules_root = tmp_path / "modules"
        state.state_dir.mkdir(parents=True, exist_ok=True)
        (state.state_dir / "volume.tfstate").write_text("{}")
        monkeypatch.setattr(
            "vergil_tooling.bin.vrg_vm.vm_cloud.apply_volume",
            MagicMock(return_value=("vol-1", "us-central1-b")),
        )
        mock_region_zones = MagicMock(return_value=["us-central1-a", "us-central1-b"])
        monkeypatch.setattr(
            "vergil_tooling.lib.vm_provider.GcpStrategy.region_zones",
            mock_region_zones,
        )
        _cs_tofu_volume(state)
        # region_zones must NOT be called on the reattach path — the zonal disk
        # is already pinned, so no zone sweep is needed.
        mock_region_zones.assert_not_called()
        # fallback_zones stays empty, and family fallback (not zone sweep) is
        # populated for reattach.
        assert state.fallback_zones == []
        assert state.zone == "us-central1-b"

    def test_tofu_volume_fresh_with_no_region_zones(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Fresh, but region_zones came back empty -> no zone override, no fallback.
        state = self._state(tmp_path)
        state.modules_root = tmp_path / "modules"
        monkeypatch.setattr(
            "vergil_tooling.bin.vrg_vm.vm_cloud.apply_volume",
            MagicMock(return_value=("vol-1", "us-central1-b")),
        )
        # region_zones now dispatches through backend.strategy; patch the GCP class.
        monkeypatch.setattr(
            "vergil_tooling.lib.vm_provider.GcpStrategy.region_zones",
            MagicMock(return_value=[]),
        )
        _cs_tofu_volume(state)
        assert state.fallback_zones == []

    def test_tofu_volume_reattach_populates_family_fallback(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Reattach: zone is pinned, so the recovery is a machine-family sweep (#1836).
        state = self._state(tmp_path)
        state.modules_root = tmp_path / "modules"
        state.state_dir.mkdir(parents=True, exist_ok=True)
        (state.state_dir / "volume.tfstate").write_text("{}")
        monkeypatch.setattr(
            "vergil_tooling.bin.vrg_vm.vm_cloud.apply_volume",
            MagicMock(return_value=("vol-1", "us-central1-b")),
        )
        _cs_tofu_volume(state)
        # instance_fallback_candidates routes through the strategy; verify the result
        # matches the module-level delegation (GCP backend) as a regression guard.
        expected = vm_cloud.instance_fallback_candidates(state.backend.spec.instance)[1:]
        assert state.fallback_instances == expected
        assert state.fallback_zones == []

    def test_tofu_volume_fresh_create_leaves_family_fallback_empty(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Fresh create keeps the zone sweep and never engages family fallback.
        state = self._state(tmp_path)
        state.modules_root = tmp_path / "modules"
        monkeypatch.setattr(
            "vergil_tooling.bin.vrg_vm.vm_cloud.apply_volume",
            MagicMock(return_value=("vol-1", "us-central1-b")),
        )
        # region_zones now dispatches through backend.strategy; patch the GCP class.
        monkeypatch.setattr(
            "vergil_tooling.lib.vm_provider.GcpStrategy.region_zones",
            MagicMock(return_value=["us-central1-a", "us-central1-b"]),
        )
        _cs_tofu_volume(state)
        assert state.fallback_instances == []

    def test_require_modules_raises(self, tmp_path: Path) -> None:
        with pytest.raises(RuntimeError, match="fetch-modules did not run"):
            _cs_tofu_volume(self._state(tmp_path))

    def test_require_transport_raises(self, tmp_path: Path) -> None:
        with pytest.raises(RuntimeError, match="tofu-vm did not run"):
            _cs_credentials(self._state(tmp_path))

    @pytest.mark.parametrize("authors", [_TRUSTED, None])
    def test_credentials_stage_delivers_trusted_authors(
        self, tmp_path: Path, authors: TrustedAuthors | None
    ) -> None:
        state = self._state(tmp_path)
        state.target.config.trusted_authors = authors
        transport = MagicMock()
        state.transport = transport
        with patch("vergil_tooling.bin.vrg_vm.inject_trusted_authors") as mock_trusted:
            _cs_credentials(state)
        mock_trusted.assert_called_once_with(transport, authors)


class TestTeardownSshMaster:
    def test_closes_the_shared_master(self) -> None:
        # On pipeline exit the shared SSH/IAP control master is torn down.
        state = MagicMock()
        transport = MagicMock()
        state.backend.transport.return_value = transport
        _teardown_ssh_master(state)
        transport.close.assert_called_once_with()

    def test_absent_box_state_is_a_quiet_noop(self) -> None:
        # A pipeline that failed before the box was applied has no master to close;
        # building the transport raises, and teardown swallows it rather than
        # masking the original failure with a cleanup error.
        state = MagicMock()
        state.backend.transport.side_effect = RuntimeError("zone not persisted")
        _teardown_ssh_master(state)  # no raise


class TestCloudLinkClaudeCopiesConfig:
    """The cloud link-claude stage must copy host ~/.claude config (parity with
    the Lima path's _st_copy_config) so the operator's permissions.defaultMode
    reaches the off-platform VM and bypassPermissions is reachable (#1825)."""

    def _state(self, tmp_path: Path) -> _CloudState:
        projects = tmp_path / "projects"
        _make_repo(projects, "lmf", "cloud", _OFF_PLATFORM_VM)
        cfg = _identities(tmp_path, projects)
        target = _resolve_target(_args(cfg, "lmf/cloud"))
        state = _CloudState(
            target=target,
            backend=_cloud_backend(target),
            state_dir=tmp_path / "state",
        )
        state.transport = MagicMock()
        return state

    @patch("vergil_tooling.bin.vrg_vm.vm_cloud.link_cloud_claude_dirs")
    @patch("vergil_tooling.bin.vrg_vm.copy_claude_config")
    def test_link_stage_copies_host_config_then_links(
        self, mock_copy: MagicMock, mock_link: MagicMock, tmp_path: Path
    ) -> None:
        state = self._state(tmp_path)
        _cs_link_claude(state)
        # copies host ~/.claude (settings.json carries permissions.defaultMode)...
        mock_copy.assert_called_once_with(state.transport, Path.home() / ".claude")
        # ...and still links the durable history subdirs onto the volume
        mock_link.assert_called_once_with(state.transport)


class TestCloudCreate:
    def test_cloud_create_happy_path(self, _cloud_repo: Path, tmp_path: Path) -> None:
        with _CloudPatches(tmp_path / "state") as m:
            result = main(
                ["create", "lmf/cloud", "--config", str(_cloud_repo), "--output-format", "plain"]
            )
        assert result == 0
        m["preflight"].assert_called_once()
        m["fetch_modules"].assert_called_once_with("v2.0")
        m["apply_volume"].assert_called_once()
        m["apply_vm"].assert_called_once()
        m["await_readiness"].assert_called_once()
        m["inject_credentials"].assert_called_once()
        m["install_tooling"].assert_called_once()
        m["bootstrap_volume"].assert_called_once()
        m["link_cloud_claude_dirs"].assert_called_once()
        m["destroy_vm"].assert_not_called()
        # await-readiness defaults to non-verbose (heartbeat only).
        assert m["await_readiness"].call_args.kwargs["verbose"] is False

    def test_cloud_create_verbose_flag_streams_provisioning(
        self, _cloud_repo: Path, tmp_path: Path
    ) -> None:
        with _CloudPatches(tmp_path / "state") as m:
            result = main(
                [
                    "create",
                    "lmf/cloud",
                    "--config",
                    str(_cloud_repo),
                    "--output-format",
                    "plain",
                    "--verbose",
                ]
            )
        assert result == 0
        assert m["await_readiness"].call_args.kwargs["verbose"] is True

    def test_cloud_create_verbose_via_env(
        self, _cloud_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("VERGIL_VM_VERBOSE", "1")
        with _CloudPatches(tmp_path / "state") as m:
            main(["create", "lmf/cloud", "--config", str(_cloud_repo), "--output-format", "plain"])
        assert m["await_readiness"].call_args.kwargs["verbose"] is True

    def test_cloud_create_cleans_up_modules(self, _cloud_repo: Path, tmp_path: Path) -> None:
        state = tmp_path / "state"
        with _CloudPatches(state):
            main(["create", "lmf/cloud", "--config", str(_cloud_repo), "--output-format", "plain"])
        # The fetched modules' parent temp dir is removed in the finally.
        assert not (state / "modules").exists()

    def test_cloud_create_concurrency_guard(
        self, _cloud_repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with _CloudPatches(tmp_path / "state", status="Running") as m:
            result = main(
                ["create", "lmf/cloud", "--config", str(_cloud_repo), "--output-format", "plain"]
            )
        assert result == 1
        assert "already exists" in capsys.readouterr().err
        m["apply_volume"].assert_not_called()


class TestCloudDestroy:
    def test_cloud_destroy_calls_destroy_vm(
        self, _cloud_repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from vergil_tooling.bin.vrg_vm import RecordedState

        state_dir = tmp_path / "state" / "gcp"
        rs = RecordedState(lima_instance=None, tofu_dirs=[("gcp", state_dir)])
        with (
            _CloudPatches(tmp_path / "state") as m,
            patch(
                "vergil_tooling.bin.vrg_vm._recorded_state_for_handle",
                return_value=rs,
            ),
        ):
            result = main(["destroy", "--yes", "lmf/cloud", "--config", str(_cloud_repo)])
        assert result == 0
        m["destroy_vm"].assert_called_once_with(ANY, state_dir, provider="gcp")
        m["destroy_volume"].assert_not_called()
        assert "Destroyed" in capsys.readouterr().out


class TestCloudRebuild:
    def test_cloud_rebuild_destroys_then_builds(self, _cloud_repo: Path, tmp_path: Path) -> None:
        # Rebuild is allowed even when Running: it destroys the disposable VM first.
        with _CloudPatches(tmp_path / "state", status="Running") as m:
            result = main(
                ["rebuild", "lmf/cloud", "--config", str(_cloud_repo), "--output-format", "plain"]
            )
        assert result == 0
        m["destroy_vm"].assert_called_once()
        m["apply_volume"].assert_called_once()
        m["apply_vm"].assert_called_once()

    def test_cloud_rebuild_incompatible_module_aborts_before_destroy(
        self, _typed_cloud_repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # The compat check runs BEFORE the destroy half, so an old module tag never
        # tears down a working box it then could not recreate with the asked-for type.
        with _CloudPatches(tmp_path / "state", status="Running") as m:
            result = main(["rebuild", "lmf/cloud", "--config", str(_typed_cloud_repo)])
        assert result == 1
        m["destroy_vm"].assert_not_called()
        m["apply_vm"].assert_not_called()
        assert "boot_disk_type is set" in capsys.readouterr().err


# --- boot_disk_type module-tag compatibility (#3056) -------------------------

_TYPED_OFF_PLATFORM_VM = _OFF_PLATFORM_VM + 'boot_disk_type = "pd-ssd"\n'


@pytest.fixture()
def _typed_cloud_repo(tmp_path: Path) -> Path:
    """Like ``_cloud_repo`` but the off-platform [vm] also sets ``boot_disk_type``."""
    projects = tmp_path / "projects"
    _make_repo(projects, "lmf", "cloud", _TYPED_OFF_PLATFORM_VM)
    return _identities(tmp_path, projects)


def _declare_boot_disk_type(modules_root: Path) -> None:
    vm = modules_root / "gcp" / "vm"
    vm.mkdir(parents=True)
    (vm / "variables.tf").write_text(
        'variable "boot_disk_type" {\n  type    = string\n  default = null\n}\n',
        encoding="utf-8",
    )


class TestCloudBootDiskTypeCompat:
    def test_create_with_compatible_module_threads_type(
        self, _typed_cloud_repo: Path, tmp_path: Path
    ) -> None:
        state = tmp_path / "state"
        with _CloudPatches(state) as m:
            _declare_boot_disk_type(state / "modules")
            result = main(
                ["create", "lmf/cloud", "--config", str(_typed_cloud_repo)]
                + ["--output-format", "plain"]
            )
        assert result == 0
        assert m["apply_vm"].call_args.kwargs["boot_disk_type"] == "pd-ssd"

    def test_create_with_old_module_fails_before_any_apply(
        self, _typed_cloud_repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with _CloudPatches(tmp_path / "state") as m:
            result = main(
                ["create", "lmf/cloud", "--config", str(_typed_cloud_repo)]
                + ["--output-format", "plain"]
            )
        assert result == 1
        m["apply_volume"].assert_not_called()
        m["apply_vm"].assert_not_called()
        # The remedy rides the exception text, so the pipeline's failure summary shows it.
        out = capsys.readouterr().out
        assert "fetch-modules" in out
        assert "ModuleCompatError" in out
        assert "v2.1.42" in out


class TestCloudSession:
    def test_cloud_session_prints_dev_banner_before_exec(
        self, _cloud_repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        transport = MagicMock()
        transport.exec_session.side_effect = lambda **_k: print("EXEC")
        with (
            _CloudPatches(tmp_path / "state") as m,
            patch("vergil_tooling.lib.vm_packages.dev_ref", return_value="develop") as ref,
        ):
            m["transport"].return_value = transport
            main(["session", "lmf/cloud", "--config", str(_cloud_repo)])
        out = capsys.readouterr().out
        assert "DEV tooling (ref develop) — dev ref, not a release\nEXEC" in out
        ref.assert_called_once_with(transport)

    def test_cloud_session_uses_iap_transport(self, _cloud_repo: Path, tmp_path: Path) -> None:
        transport = MagicMock()
        with _CloudPatches(tmp_path / "state") as m:
            m["transport"].return_value = transport
            main(["session", "lmf/cloud", "--config", str(_cloud_repo)])
        m["preflight"].assert_called_once()
        transport.exec_session.assert_called_once()
        kwargs = transport.exec_session.call_args.kwargs
        # #2410: the session now starts at the host-equivalent project path (the
        # ensure_host_path return), not the /vergil literal, so Claude derives the
        # host memory slug.
        assert kwargs["workdir"] == "/Users/me/dev/projects/lmf/cloud"
        assert "vrg-vm-resolve-session" in kwargs["inner"]

    def test_session_launch_injects_shared_paths(self, _cloud_repo: Path, tmp_path: Path) -> None:
        transport = MagicMock()
        with (
            _CloudPatches(tmp_path / "state") as m,
            patch("vergil_tooling.bin.vrg_vm.inject_shared_paths") as shared,
        ):
            m["transport"].return_value = transport
            manager = MagicMock()
            manager.attach_mock(shared, "shared")
            manager.attach_mock(transport.exec_session, "exec")
            main(["session", "lmf/cloud", "--config", str(_cloud_repo)])
        shared.assert_called_once()
        assert shared.call_args.args[0] is transport
        assert shared.call_args.args[2].endswith("/projects")
        order = [name for name, _, _ in manager.mock_calls]
        assert order.index("shared") < order.index("exec")

    def test_cloud_session_aligns_workdir_to_host_path(
        self, _cloud_repo: Path, tmp_path: Path
    ) -> None:
        # #2410 (Component 2a): _cloud_session must build the host-path indirection
        # (after relinking the volume dirs) and pass the host-equivalent path as the
        # session workdir, so the memory slug matches the physical host.
        transport = MagicMock()
        with _CloudPatches(tmp_path / "state") as m:
            m["transport"].return_value = transport
            manager = MagicMock()
            manager.attach_mock(m["link_cloud_claude_dirs"], "link")
            manager.attach_mock(m["ensure_host_path"], "ensure")
            manager.attach_mock(transport.exec_session, "exec")
            main(["session", "lmf/cloud", "--config", str(_cloud_repo)])
        m["ensure_host_path"].assert_called_once()
        ensure_args = m["ensure_host_path"].call_args.args
        assert ensure_args[0] is transport
        assert ensure_args[1].endswith("/projects")  # identity.projects_dir
        assert ensure_args[2] == "lmf"
        assert ensure_args[3] == "cloud"
        kwargs = transport.exec_session.call_args.kwargs
        assert kwargs["workdir"] == m["ensure_host_path"].return_value
        order = [name for name, _, _ in manager.mock_calls]
        # host-path indirection is built after the volume relink, before the exec
        assert order.index("link") < order.index("ensure") < order.index("exec")

    def test_cloud_session_projects_host_memory(self, _cloud_repo: Path, tmp_path: Path) -> None:
        # #2411 (Component 3): _cloud_session must project the host memory subset
        # (per-repo memory/ + MEMORY.md) and the global CLAUDE.md into the guest at
        # the host slug, AFTER building the host-path indirection (so the slug is
        # known) and BEFORE the process-replacing exec_session.
        transport = MagicMock()
        with _CloudPatches(tmp_path / "state") as m:
            m["transport"].return_value = transport
            manager = MagicMock()
            manager.attach_mock(m["ensure_host_path"], "ensure")
            manager.attach_mock(m["project_memory"], "project")
            manager.attach_mock(transport.exec_session, "exec")
            main(["session", "lmf/cloud", "--label", "work", "--config", str(_cloud_repo)])
        m["project_memory"].assert_called_once()
        assert m["project_memory"].call_args.args[0] is transport
        kwargs = m["project_memory"].call_args.kwargs
        assert kwargs["host_workdir"] == m["ensure_host_path"].return_value
        assert kwargs["claude_dir"] == Path.home() / ".claude"
        order = [name for name, _, _ in manager.mock_calls]
        # projection runs after the host-path indirection, before the exec
        assert order.index("ensure") < order.index("project") < order.index("exec")

    def test_cloud_session_verifies_projection(self, _cloud_repo: Path, tmp_path: Path) -> None:
        # #2413 (Component 6): _cloud_session must verify the projection resolved —
        # AFTER project_memory (so there is something to verify) and BEFORE the
        # process-replacing exec_session — so a broken host-path indirection aborts
        # the session loudly instead of degrading to empty memory.
        transport = MagicMock()
        with _CloudPatches(tmp_path / "state") as m:
            m["transport"].return_value = transport
            manager = MagicMock()
            manager.attach_mock(m["ensure_host_path"], "ensure")
            manager.attach_mock(m["project_memory"], "project")
            manager.attach_mock(m["verify_projection"], "verify")
            manager.attach_mock(transport.exec_session, "exec")
            main(["session", "lmf/cloud", "--label", "work", "--config", str(_cloud_repo)])
        m["verify_projection"].assert_called_once()
        assert m["verify_projection"].call_args.args[0] is transport
        kwargs = m["verify_projection"].call_args.kwargs
        assert kwargs["host_workdir"] == m["ensure_host_path"].return_value
        assert kwargs["slug"] == vm_memory.host_slug(m["ensure_host_path"].return_value)
        order = [name for name, _, _ in manager.mock_calls]
        # verification runs after the projection, before the exec
        assert order.index("project") < order.index("verify") < order.index("exec")

    def test_cloud_session_aborts_on_projection_error(
        self, _cloud_repo: Path, tmp_path: Path
    ) -> None:
        # A ProjectionError from verify_projection must propagate and abort the
        # session (no silent continue): exec_session is never reached.
        transport = MagicMock()
        with _CloudPatches(tmp_path / "state") as m:
            m["transport"].return_value = transport
            m["verify_projection"].side_effect = vm_memory.ProjectionError("broken projection")
            with pytest.raises(vm_memory.ProjectionError):
                main(["session", "lmf/cloud", "--label", "work", "--config", str(_cloud_repo)])
        transport.exec_session.assert_not_called()

    @pytest.mark.parametrize("cmd", [[], ["--", "claude", "--model", "x"]])
    def test_cloud_session_listing_skips_memory_projection(
        self, _cloud_repo: Path, tmp_path: Path, cmd: list[str]
    ) -> None:
        # #3346: with no session verb the resolver only lists sessions and exits, so
        # the slow memory projection (and its verification) must not run; the
        # resolver is still exec'd to print the list. A `-- claude ...` passthrough
        # still goes through the resolver, so it lists too.
        transport = MagicMock()
        with _CloudPatches(tmp_path / "state") as m:
            m["transport"].return_value = transport
            main(["session", "lmf/cloud", "--config", str(_cloud_repo), *cmd])
        m["project_memory"].assert_not_called()
        m["verify_projection"].assert_not_called()
        transport.exec_session.assert_called_once()
        assert "vrg-vm-resolve-session" in transport.exec_session.call_args.kwargs["inner"]

    @pytest.mark.parametrize(
        "verb",
        [
            ["--label", "work"],
            ["--resume", "work"],
            ["--", "bash"],
        ],
    )
    def test_cloud_session_projects_memory_when_session_named(
        self, _cloud_repo: Path, tmp_path: Path, verb: list[str]
    ) -> None:
        # #3346: any verb that opens a session — or a raw command override — still
        # projects and verifies memory before the exec.
        transport = MagicMock()
        with _CloudPatches(tmp_path / "state") as m:
            m["transport"].return_value = transport
            main(["session", "lmf/cloud", "--config", str(_cloud_repo), *verb])
        m["project_memory"].assert_called_once()
        m["verify_projection"].assert_called_once()
        transport.exec_session.assert_called_once()

    def test_cloud_session_seeds_claude_config(self, _cloud_repo: Path, tmp_path: Path) -> None:
        # #1999 (Fix A): the cloud session path must seed the operator's ~/.claude
        # config (settings.json carries permissions.defaultMode=bypassPermissions) and
        # relink the volume dirs BEFORE the process-replacing exec_session, mirroring
        # the Lima _cmd_session path. Without this an off-platform box never self-heals
        # a bad rebuild: it runs with no bypass and writes history off the volume.
        transport = MagicMock()
        with _CloudPatches(tmp_path / "state") as m:
            m["transport"].return_value = transport
            manager = MagicMock()
            manager.attach_mock(m["copy_claude_config"], "copy")
            manager.attach_mock(m["link_cloud_claude_dirs"], "link")
            manager.attach_mock(transport.exec_session, "exec")
            main(["session", "lmf/cloud", "--config", str(_cloud_repo)])
        m["copy_claude_config"].assert_called_once()
        assert m["copy_claude_config"].call_args.args[0] is transport
        m["link_cloud_claude_dirs"].assert_called_once_with(transport)
        transport.exec_session.assert_called_once()
        order = [name for name, _, _ in manager.mock_calls]
        assert order.index("copy") < order.index("exec")
        assert order.index("link") < order.index("exec")

    def test_session_passes_user_plugin_dir_through(
        self, _cloud_repo: Path, tmp_path: Path
    ) -> None:
        # A user's own --plugin-dir after `--` reaches claude, exactly once.
        transport = MagicMock()
        with _CloudPatches(tmp_path / "state") as m:
            m["transport"].return_value = transport
            assert (
                main(
                    [
                        "session",
                        "lmf/cloud",
                        "--config",
                        str(_cloud_repo),
                        "--",
                        "claude",
                        "--plugin-dir",
                        "/x",
                    ]
                )
                == 0
            )
        inner = transport.exec_session.call_args.kwargs["inner"]
        argv = shlex.split(inner.rsplit(" exec ", 1)[1])
        assert argv.count("--plugin-dir") == 1
        assert argv[argv.index("--plugin-dir") + 1] == "/x"


class TestCloudBorrowSession:
    """#2843: a cloud session that borrows another repo's VM ([vm] shared_from).

    On a cloud box there is no host mount, so the borrower repo is absent until the
    session checks it out; and the session must home on the borrower's checkout, not
    the lender's (whose org/repo `target` carries after the borrow redirect).
    """

    @staticmethod
    def _borrow_cfg(tmp_path: Path) -> Path:
        """lmf/lab is an off-platform lender; lmf/tooling borrows its VM."""
        projects = tmp_path / "projects"
        _make_repo(projects, "lmf", "lab", _OFF_PLATFORM_VM)
        _make_repo(projects, "lmf", "tooling", '\n[vm]\nshared_from = "lmf/lab"\n')
        return _identities(tmp_path, projects)

    def test_borrow_session_homes_on_borrower(self, tmp_path: Path) -> None:
        # The host-path indirection must be built for the BORROWER (args.workspace),
        # not the lender lmf/lab that target.org/repo carries after the redirect.
        cfg = self._borrow_cfg(tmp_path)
        transport = MagicMock()
        with _CloudPatches(tmp_path / "state") as m:
            m["transport"].return_value = transport
            main(["session", "lmf/tooling", "--config", str(cfg)])
        m["ensure_host_path"].assert_called_once()
        ensure_args = m["ensure_host_path"].call_args.args
        assert (ensure_args[2], ensure_args[3]) == ("lmf", "tooling")

    def test_borrow_session_checks_out_borrower(self, tmp_path: Path) -> None:
        # The borrower repo must be cloned-or-fetched onto the volume (bootstrap_volume)
        # BEFORE the host-path indirection homes the session on it.
        cfg = self._borrow_cfg(tmp_path)
        transport = MagicMock()
        with _CloudPatches(tmp_path / "state") as m:
            m["transport"].return_value = transport
            manager = MagicMock()
            manager.attach_mock(m["bootstrap_volume"], "bootstrap")
            manager.attach_mock(m["ensure_host_path"], "ensure")
            manager.attach_mock(transport.exec_session, "exec")
            main(["session", "lmf/tooling", "--config", str(cfg)])
        m["bootstrap_volume"].assert_called_once()
        boot_args = m["bootstrap_volume"].call_args.args
        assert boot_args[0] is transport
        assert (boot_args[2], boot_args[3]) == ("lmf", "tooling")
        order = [name for name, _, _ in manager.mock_calls]
        assert order.index("bootstrap") < order.index("ensure") < order.index("exec")

    def test_nonborrow_session_skips_bootstrap(self, _cloud_repo: Path, tmp_path: Path) -> None:
        # A repo that owns its VM was already checked out at create/start, so the
        # session path must NOT re-bootstrap it (no per-session fetch regression).
        transport = MagicMock()
        with _CloudPatches(tmp_path / "state") as m:
            m["transport"].return_value = transport
            main(["session", "lmf/cloud", "--config", str(_cloud_repo)])
        m["bootstrap_volume"].assert_not_called()


class TestCloudUpdate:
    def test_cloud_update_in_place_over_iap(self, _cloud_repo: Path, tmp_path: Path) -> None:
        # #1812: a running off-platform box updates IN PLACE over its IAP transport —
        # tooling + plugins refreshed, no destroy/re-apply (the corrected #1803 path).
        transport = MagicMock()
        with (
            _CloudPatches(tmp_path / "state", status="Running") as m,
            patch("vergil_tooling.bin.vrg_vm.update_tooling") as mock_update,
            patch("vergil_tooling.bin.vrg_vm.update_plugins") as mock_plugins,
            patch("vergil_tooling.bin.vrg_vm.prune_cache_images") as mock_prune,
            patch("vergil_tooling.bin.vrg_vm.get_tooling_version", return_value=None),
        ):
            m["transport"].return_value = transport
            result = main(["update", "lmf/cloud", "--config", str(_cloud_repo)])
        assert result == 0
        mock_update.assert_called_once()
        assert mock_update.call_args.args[0] is transport
        mock_plugins.assert_called_once_with(transport)
        # #3604: the box's own platform default repo set (/vergil/projects).
        mock_prune.assert_called_once_with(transport, None)
        # No rebuild: the disposable VM is never destroyed or re-applied.
        m["destroy_vm"].assert_not_called()
        m["apply_vm"].assert_not_called()

    def test_cloud_update_delivers_trusted_authors(self, _cloud_repo: Path, tmp_path: Path) -> None:
        # The host has no [trusted_authors] stanza, so the update removes the VM file.
        transport = MagicMock()
        with (
            _CloudPatches(tmp_path / "state", status="Running") as m,
            patch("vergil_tooling.bin.vrg_vm.inject_trusted_authors") as mock_trusted,
            patch("vergil_tooling.bin.vrg_vm.get_tooling_version", return_value=None),
        ):
            m["transport"].return_value = transport
            result = main(["update", "lmf/cloud", "--config", str(_cloud_repo)])
        assert result == 0
        mock_trusted.assert_called_once_with(transport, None)

    def test_cloud_update_refuses_when_not_running(
        self, _cloud_repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # In-place update needs IAP reachability, so a non-running box is refused with
        # an identity-qualified rebuild hint (two identities can share one org/repo).
        # The hint never names `vrg-vm start`, which refuses off-platform boxes (#3994).
        with _CloudPatches(tmp_path / "state", status="Stopped") as m:
            result = main(["update", "lmf/cloud", "--config", str(_cloud_repo)])
        assert result == 1
        err = capsys.readouterr().err
        assert "is not running (status: Stopped)" in err
        assert "vrg-vm rebuild lmf/cloud --identity vergil-user" in err
        assert "vrg-vm start" not in err
        m["destroy_vm"].assert_not_called()
        m["apply_vm"].assert_not_called()


class TestCloudStopStartUnsupported:
    @pytest.mark.parametrize("verb", ["stop", "restart", "start"])
    def test_ephemeral_message(
        self,
        verb: str,
        _cloud_repo: Path,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        with _CloudPatches(tmp_path / "state"):
            result = main([verb, "lmf/cloud", "--config", str(_cloud_repo)])
        assert result == 1
        assert "ephemeral" in capsys.readouterr().err


class TestDestroyVolume:
    def test_requires_off_platform(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        projects = tmp_path / "projects"
        _make_repo(projects, "lmf", "mq", _MQ_VM_SECTION)  # Lima dedicated repo
        cfg = _identities(tmp_path, projects)
        result = main(["destroy-volume", "lmf/mq", "--config", str(cfg), "--yes"])
        assert result == 1
        assert "only for off-platform" in capsys.readouterr().err

    def test_confirmation_mismatch_aborts(
        self, _cloud_repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with _CloudPatches(tmp_path / "state") as m, patch("builtins.input", return_value="nope"):
            result = main(["destroy-volume", "lmf/cloud", "--config", str(_cloud_repo)])
        assert result == 1
        assert "did not match" in capsys.readouterr().err
        m["destroy_volume"].assert_not_called()

    def test_confirmation_match_destroys(self, _cloud_repo: Path, tmp_path: Path) -> None:
        with (
            _CloudPatches(tmp_path / "state") as m,
            patch("builtins.input", return_value="lmf/cloud"),
        ):
            result = main(["destroy-volume", "lmf/cloud", "--config", str(_cloud_repo)])
        assert result == 0
        m["destroy_volume"].assert_called_once()

    def test_yes_flag_skips_prompt(self, _cloud_repo: Path, tmp_path: Path) -> None:
        with _CloudPatches(tmp_path / "state") as m:
            result = main(["destroy-volume", "lmf/cloud", "--config", str(_cloud_repo), "--yes"])
        assert result == 0
        m["destroy_volume"].assert_called_once()

    def test_warns_when_nothing_destroyed(
        self, _cloud_repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # destroy_volume reports False (state held no disk): the command must warn
        # that nothing was destroyed rather than claim success. (#1846)
        with _CloudPatches(tmp_path / "state") as m:
            m["destroy_volume"].return_value = False
            result = main(["destroy-volume", "lmf/cloud", "--config", str(_cloud_repo), "--yes"])
        captured = capsys.readouterr()
        assert "nothing was destroyed" in captured.err.lower()
        assert "destroyed (local tofu state removed)" not in captured.out
        assert result == 0


class TestCloudList:
    def test_backend_column_present(self, config_file: Path) -> None:
        from vergil_tooling.bin.vrg_vm import _cloud_list_rows

        with (
            patch("vergil_tooling.bin.vrg_vm.list_vms", return_value=[]),
            patch("vergil_tooling.bin.vrg_vm._cloud_list_rows", return_value=[]),
        ):
            assert _cloud_list_rows is not None  # imported symbol exists
            # exercise the printed header
            import io
            from contextlib import redirect_stdout

            buf = io.StringIO()
            with redirect_stdout(buf):
                result = main(["list", "--config", str(config_file)])
        assert result == 0
        assert "BACKEND" in buf.getvalue()
        assert "local" in buf.getvalue()

    def test_cloud_rows_enumerated_with_no_vm_status(
        self, config_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # volume.tfstate present, vm.tfstate absent -> no-vm row (volume orphaned from VM).
        fake_home = tmp_path / "home"
        tofu = fake_home / ".config" / "vergil" / "tofu" / "vergil-lmf-cloud" / "gcp"
        tofu.mkdir(parents=True)
        (tofu / "volume.tfstate").write_text("{}")
        monkeypatch.setattr(Path, "home", classmethod(lambda _cls: fake_home))

        import io
        from contextlib import redirect_stdout

        buf = io.StringIO()
        with (
            patch("vergil_tooling.bin.vrg_vm.list_vms", return_value=[]),
            redirect_stdout(buf),
        ):
            result = main(["list", "--config", str(config_file)])
        assert result == 0
        out = buf.getvalue()
        assert "vergil-lmf-cloud" in out
        assert "gcp" in out
        assert "no-vm" in out

    def test_cloud_rows_enumerated_with_degraded_status(
        self, config_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # volume.tfstate + vm.tfstate present, no zone -> degraded placeholder.
        fake_home = tmp_path / "home"
        tofu = fake_home / ".config" / "vergil" / "tofu" / "vergil-lmf-cloud" / "gcp"
        tofu.mkdir(parents=True)
        (tofu / "volume.tfstate").write_text("{}")
        (tofu / "vm.tfstate").write_text("{}")
        monkeypatch.setattr(Path, "home", classmethod(lambda _cls: fake_home))

        import io
        from contextlib import redirect_stdout

        buf = io.StringIO()
        with (
            patch("vergil_tooling.bin.vrg_vm.list_vms", return_value=[]),
            # No persisted zone -> read_zone raises -> degraded placeholder.
            redirect_stdout(buf),
        ):
            result = main(["list", "--config", str(config_file)])
        assert result == 0
        out = buf.getvalue()
        assert "vergil-lmf-cloud" in out
        assert "gcp" in out
        assert "unknown (no gcp creds)" in out

    def test_external_ip_column_header_present(self, config_file: Path) -> None:
        import io
        from contextlib import redirect_stdout

        buf = io.StringIO()
        with (
            patch("vergil_tooling.bin.vrg_vm.list_vms", return_value=[]),
            patch("vergil_tooling.bin.vrg_vm._cloud_list_rows", return_value=[]),
            redirect_stdout(buf),
        ):
            result = main(["list", "--config", str(config_file)])
        assert result == 0
        assert "EXTERNAL IP" in buf.getvalue()

    def test_cloud_list_rows_carries_external_ip(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from vergil_tooling.bin.vrg_vm import _cloud_list_rows

        fake_home = tmp_path / "home"
        tofu = fake_home / ".config" / "vergil" / "tofu" / "vergil-lmf-cloud" / "gcp"
        tofu.mkdir(parents=True)
        (tofu / "volume.tfstate").write_text("{}")
        (tofu / "vm.tfstate").write_text("{}")
        monkeypatch.setattr(Path, "home", classmethod(lambda _cls: fake_home))
        config = IdentityConfig(identities={}, default_identity=None)
        with patch(
            "vergil_tooling.bin.vrg_vm._cloud_instance_info",
            return_value=("RUNNING", "34.42.0.7"),
        ):
            rows = _cloud_list_rows(config)
        assert len(rows) == 1
        assert rows[0]["external_ip"] == "34.42.0.7"

    def test_cloud_list_rows_surfaces_missing_distinct_from_no_creds(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from vergil_tooling.bin.vrg_vm import _cloud_list_rows

        # A torn-down box reports MISSING (real drift), kept distinct from the
        # credential-less "" placeholder so neither is mistaken for the other (#1866).
        fake_home = tmp_path / "home"
        tofu = fake_home / ".config" / "vergil" / "tofu" / "vergil-lmf-cloud" / "gcp"
        tofu.mkdir(parents=True)
        (tofu / "volume.tfstate").write_text("{}")
        (tofu / "vm.tfstate").write_text("{}")
        monkeypatch.setattr(Path, "home", classmethod(lambda _cls: fake_home))
        config = IdentityConfig(identities={}, default_identity=None)
        with patch(
            "vergil_tooling.bin.vrg_vm._cloud_instance_info",
            return_value=("MISSING", ""),
        ):
            rows = _cloud_list_rows(config)
        assert rows[0]["status"] == "MISSING"

    def test_cloud_list_rows_external_ip_degrades_when_absent(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from vergil_tooling.bin.vrg_vm import _cloud_list_rows

        fake_home = tmp_path / "home"
        tofu = fake_home / ".config" / "vergil" / "tofu" / "vergil-lmf-cloud" / "gcp"
        tofu.mkdir(parents=True)
        (tofu / "volume.tfstate").write_text("{}")
        (tofu / "vm.tfstate").write_text("{}")
        monkeypatch.setattr(Path, "home", classmethod(lambda _cls: fake_home))
        config = IdentityConfig(identities={}, default_identity=None)
        # Internal-only box: running, but no external IP -> degrade to "—".
        with patch(
            "vergil_tooling.bin.vrg_vm._cloud_instance_info",
            return_value=("RUNNING", ""),
        ):
            rows = _cloud_list_rows(config)
        assert rows[0]["external_ip"] == "—"

    def test_list_prints_external_ip_for_cloud_vm(
        self, config_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_home = tmp_path / "home"
        tofu = fake_home / ".config" / "vergil" / "tofu" / "vergil-lmf-cloud" / "gcp"
        tofu.mkdir(parents=True)
        (tofu / "volume.tfstate").write_text("{}")
        (tofu / "vm.tfstate").write_text("{}")
        monkeypatch.setattr(Path, "home", classmethod(lambda _cls: fake_home))

        import io
        from contextlib import redirect_stdout

        buf = io.StringIO()
        with (
            patch("vergil_tooling.bin.vrg_vm.list_vms", return_value=[]),
            patch(
                "vergil_tooling.bin.vrg_vm._cloud_instance_info",
                return_value=("RUNNING", "34.42.0.7"),
            ),
            redirect_stdout(buf),
        ):
            result = main(["list", "--config", str(config_file)])
        assert result == 0
        assert "34.42.0.7" in buf.getvalue()

    def test_cloud_instance_info_reads_live_status_and_external_ip(self, tmp_path: Path) -> None:
        from vergil_tooling.bin.vrg_vm import _cloud_instance_info

        state_dir = tmp_path / "state"
        state_dir.mkdir()
        with patch("vergil_tooling.bin.vrg_vm.vm_cloud.read_zone", return_value="us-central1-a"):
            # One describe pulls both fields, separator-joined (status|natIP).
            completed = MagicMock(stdout="RUNNING|34.42.0.7\n")
            with patch("vergil_tooling.bin.vrg_vm.subprocess.run", return_value=completed):
                assert _cloud_instance_info(state_dir, "key") == ("RUNNING", "34.42.0.7")

    def test_cloud_instance_info_internal_only_has_no_external_ip(self, tmp_path: Path) -> None:
        from vergil_tooling.bin.vrg_vm import _cloud_instance_info

        state_dir = tmp_path / "state"
        state_dir.mkdir()
        with patch("vergil_tooling.bin.vrg_vm.vm_cloud.read_zone", return_value="us-central1-a"):
            # An internal-only box (no access_config) yields an empty natIP field.
            completed = MagicMock(stdout="RUNNING|\n")
            with patch("vergil_tooling.bin.vrg_vm.subprocess.run", return_value=completed):
                assert _cloud_instance_info(state_dir, "key") == ("RUNNING", "")

    def test_cloud_instance_info_gcloud_failure_is_empty(self, tmp_path: Path) -> None:
        from vergil_tooling.bin.vrg_vm import _cloud_instance_info

        state_dir = tmp_path / "state"
        state_dir.mkdir()
        with (
            patch("vergil_tooling.bin.vrg_vm.vm_cloud.read_zone", return_value="us-central1-a"),
            patch(
                "vergil_tooling.bin.vrg_vm.subprocess.run",
                side_effect=subprocess.CalledProcessError(1, "gcloud"),
            ),
        ):
            assert _cloud_instance_info(state_dir, "key") == ("", "")

    def test_cloud_instance_info_no_gcloud_is_empty(self, tmp_path: Path) -> None:
        from vergil_tooling.bin.vrg_vm import _cloud_instance_info

        # No gcloud on PATH is a credential-less environment, not drift -> the empty
        # placeholder, kept distinct from MISSING (#1866).
        state_dir = tmp_path / "state"
        state_dir.mkdir()
        with (
            patch("vergil_tooling.bin.vrg_vm.vm_cloud.read_zone", return_value="us-central1-a"),
            patch("vergil_tooling.bin.vrg_vm.subprocess.run", side_effect=FileNotFoundError),
        ):
            assert _cloud_instance_info(state_dir, "vrg-abc") == ("", "")

    def test_cloud_instance_info_not_found_is_missing(self, tmp_path: Path) -> None:
        from vergil_tooling.bin.vrg_vm import _cloud_instance_info

        # A describe that 404s means the instance is gone (drift), NOT a creds
        # failure — surface it as MISSING so the two stay distinct (#1866).
        state_dir = tmp_path / "state"
        state_dir.mkdir()
        not_found = subprocess.CalledProcessError(
            1, "gcloud", stderr="ERROR: The resource 'vrg-deadbeef' was not found"
        )
        with (
            patch("vergil_tooling.bin.vrg_vm.vm_cloud.read_zone", return_value="us-central1-a"),
            patch("vergil_tooling.bin.vrg_vm.subprocess.run", side_effect=not_found),
        ):
            assert _cloud_instance_info(state_dir, "vrg-deadbeef") == ("MISSING", "")

    def test_off_platform_vms_describes_by_cloud_resource_name(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from vergil_tooling.bin.vrg_vm import _off_platform_vms

        # The live describe must target the gcloud instance name (vrg-<hash>), not
        # the readable state key — querying by the state key 404s and degrades the
        # whole row to a misleading "no gcp creds" (#1866).
        fake_home = tmp_path / "home"
        tofu = fake_home / ".config" / "vergil" / "tofu" / "vergil-lmf-cloud" / "gcp"
        tofu.mkdir(parents=True)
        (tofu / "volume.tfstate").write_text("{}")
        (tofu / "vm.tfstate").write_text("{}")
        monkeypatch.setattr(Path, "home", classmethod(lambda _cls: fake_home))
        with patch(
            "vergil_tooling.bin.vrg_vm._cloud_instance_info",
            return_value=("RUNNING", "34.42.0.7"),
        ) as info:
            _off_platform_vms()
        info.assert_called_once_with(tofu, vm_cloud.cloud_resource_name("vergil-lmf-cloud"))

    def test_cloud_list_rows_empty_when_no_tofu_dir(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from vergil_tooling.bin.vrg_vm import _cloud_list_rows

        monkeypatch.setattr(Path, "home", classmethod(lambda _cls: tmp_path / "empty"))
        config = IdentityConfig(identities={}, default_identity=None)
        assert _cloud_list_rows(config) == []

    def test_off_platform_vms_recovers_identity_from_labels(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from vergil_tooling.bin.vrg_vm import _off_platform_vms

        fake_home = tmp_path / "home"
        tofu = fake_home / ".config" / "vergil" / "tofu" / "vergil-lmf-cloud" / "gcp"
        tofu.mkdir(parents=True)
        # A real applied volume state carries the persistent disk with vergil-* labels.
        state = {
            "resources": [
                {
                    "type": "google_compute_disk",
                    "instances": [
                        {
                            "attributes": {
                                "name": "vergil-lmf-cloud-data",
                                "size": 100,
                                "zone": "us-central1-a",
                                "labels": {
                                    "vergil-identity": "lmf",
                                    "vergil-org": "lmf",
                                    "vergil-repo": "cloud",
                                },
                            }
                        }
                    ],
                }
            ]
        }
        (tofu / "volume.tfstate").write_text(json.dumps(state))
        monkeypatch.setattr(Path, "home", classmethod(lambda _cls: fake_home))
        # No persisted zone file -> _cloud_instance_info degrades to ("", "") without raising.
        vms = _off_platform_vms()
        assert len(vms) == 1
        vm = vms[0]
        assert vm.name == "vergil-lmf-cloud"
        # name is the readable slug; the gcloud instance name is its deterministic
        # hash, which is what every cloud/IAP call must address (#1866).
        assert vm.cloud_name == vm_cloud.cloud_resource_name("vergil-lmf-cloud")
        assert vm.cloud_name.startswith("vrg-")
        assert vm.provider == "gcp"
        assert (vm.identity, vm.org, vm.repo) == ("lmf", "lmf", "cloud")
        assert vm.scope == "lmf/cloud"
        # Identity-qualified label and ref keep two boxes for one org/repo distinct (#1812).
        assert vm.label == "lmf/cloud [lmf]"
        assert vm.update_ref == "lmf/cloud --identity lmf"
        assert vm.status == ""
        assert vm.external_ip == ""
        assert vm.is_running is False

    def test_off_platform_vm_unlabeled_falls_back_to_resource_name(self) -> None:
        from vergil_tooling.bin.vrg_vm import OffPlatformVm

        # A never-applied / unlabeled state has no identity or org/repo, so the
        # display scope, label, and targeted ref all fall back to the resource name.
        vm = OffPlatformVm(
            name="vergil-orphan",
            provider="gcp",
            state_dir=Path("/x/gcp"),
            identity=None,
            org=None,
            repo=None,
            status="",
        )
        assert vm.scope == "vergil-orphan"
        assert vm.label == "vergil-orphan"
        assert vm.update_ref == "vergil-orphan"

    def test_off_platform_vm_unlabeled_with_identity_uses_identity_ref(self) -> None:
        from vergil_tooling.bin.vrg_vm import OffPlatformVm

        # Identity recovered but no org/repo (partially labeled): the box is reached
        # by --identity alone, and the label carries the identity for distinctness.
        vm = OffPlatformVm(
            name="vergil-orphan",
            provider="gcp",
            state_dir=Path("/x/gcp"),
            identity="lmf",
            org=None,
            repo=None,
            status="",
        )
        assert vm.scope == "vergil-orphan"
        assert vm.label == "vergil-orphan [lmf]"
        assert vm.update_ref == "--identity lmf"

    def test_off_platform_vm_labeled_without_identity_uses_org_repo_ref(self) -> None:
        from vergil_tooling.bin.vrg_vm import OffPlatformVm

        # org/repo labeled but no identity recovered: ref is the bare org/repo, and
        # the label has no identity suffix to add.
        vm = OffPlatformVm(
            name="vergil-lmf-cloud",
            provider="gcp",
            state_dir=Path("/x/gcp"),
            identity=None,
            org="lmf",
            repo="cloud",
            status="",
        )
        assert vm.scope == "lmf/cloud"
        assert vm.label == "lmf/cloud"
        assert vm.update_ref == "lmf/cloud"

    def test_off_platform_active_sessions_queries_over_transport(self) -> None:
        from vergil_tooling.bin.vrg_vm import OffPlatformVm, _off_platform_active_sessions

        vm = OffPlatformVm(
            name="vergil-lmf-cloud",
            provider="gcp",
            state_dir=Path("/x/gcp"),
            identity="vergil",
            org="lmf",
            repo="cloud",
            status="RUNNING",
        )
        transport = MagicMock()
        transport.run.return_value = MagicMock(
            stdout=json.dumps(
                [
                    {"sessionId": "c1", "name": "epic-1:lmf/cloud", "active": True},
                    {"sessionId": "c2", "name": "epic-2:lmf/cloud", "active": False},
                ]
            )
        )
        with patch(
            "vergil_tooling.bin.vrg_vm.vm_cloud.off_platform_transport", return_value=transport
        ) as mk:
            rows = _off_platform_active_sessions(vm)
        # The IAP session query addresses the box by its gcloud instance name
        # (vrg-<hash>), not the readable state key (#1866).
        mk.assert_called_once_with(
            vm_cloud.cloud_resource_name("vergil-lmf-cloud"), Path("/x/gcp"), "gcp"
        )
        transport.run.assert_called_once_with("vrg-vm-resolve-session", "--list-json")
        # Only the active row is retained, keyed by session id.
        assert set(rows) == {"c1"}


def test_list_shows_instance_column_and_no_vm_row(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    from vergil_tooling.bin import vrg_vm

    # Off-platform: a volume exists, VM is gone -> no-vm row with size.
    monkeypatch.setattr(
        vrg_vm,
        "_off_platform_vms",
        lambda: [
            vrg_vm.OffPlatformVm(
                name="vergil-user--lmf--mq--native-ha",
                provider="gcp",
                state_dir=tmp_path,
                identity="vergil-user",
                org="lmf",
                repo="mq",
                instance="native-ha",
                status="",
                volume_size="200GiB",
                vm_present=False,
            )
        ],
    )
    monkeypatch.setattr(vrg_vm, "list_vms", lambda: [])
    monkeypatch.setattr(
        vrg_vm,
        "load_config",
        lambda p: IdentityConfig(identities={}, default_identity=None),
    )
    args = argparse.Namespace(config=None, sessions=False)
    assert vrg_vm._cmd_list(args) == 0
    out = capsys.readouterr().out
    assert "INSTANCE" in out
    assert "native-ha" in out
    assert "no-vm" in out
    assert "200GiB" in out


def test_list_widens_scope_and_status_to_keep_columns_aligned(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    # A long org/repo handle (49 chars) overruns the old fixed 40-wide SCOPE, and the
    # 22-char 'unknown (no gcp creds)' overruns the 11-wide STATUS — both shoved every
    # later column out of alignment. The columns now size to their content (#1866).
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    from vergil_tooling.bin import vrg_vm

    long_scope = "logical-minds-foundry/mq-resiliency-lab-for-linux"
    row = {
        "identity": "vergil-user",
        "scope": long_scope,
        "instance": "cloud",
        "backend": "gcp",
        "status": "unknown (no gcp creds)",
        "external_ip": "—",
        "disk": "—",
        "spec": "ok",
    }
    monkeypatch.setattr(vrg_vm, "list_vms", lambda: [])
    monkeypatch.setattr(vrg_vm, "_cloud_list_rows", lambda _config: [row])
    monkeypatch.setattr(
        vrg_vm, "load_config", lambda p: IdentityConfig(identities={}, default_identity=None)
    )
    args = argparse.Namespace(config=None, sessions=False)
    assert vrg_vm._cmd_list(args) == 0

    lines = capsys.readouterr().out.splitlines()
    header = lines[0]
    data = next(line for line in lines if long_scope in line)
    # The full handle and full status both render, and because each column was sized
    # to its widest value, the field after each — INSTANCE after SCOPE, EXTERNAL IP
    # after STATUS — starts at the same column in the header and the data row.
    assert long_scope in data
    assert "unknown (no gcp creds)" in data
    inst_col = header.index("INSTANCE")
    assert data[inst_col:].startswith("cloud")
    ip_col = header.index("EXTERNAL IP")
    assert data[ip_col:].startswith("—")


# ---------------------------------------------------------------------------
# Helpers for _classify_off_platform tests
# ---------------------------------------------------------------------------

_REPO_TOML_HEAD = """\
[project]
repository-type = "tooling"
versioning-scheme = "semver"
branching-model = "library-release"
release-model = "tagged-release"

[dependencies]
vergil = "v2.0"

[ci]
versions = ["3.14"]
"""

_GCP_NAMED_INSTANCE_VM = """
[vm]
backend = "off-platform"
provider = "gcp"
region = "us-central1"
instance = "n2-standard-8"
volume = "300GiB"

[vm.vergil-user.instances.cloud-x86]
provider = "gcp"
region = "us-central1"
instance = "n2-standard-8"
volume = "300GiB"
"""

_AZURE_NAMED_INSTANCE_VM = """
[vm]
backend = "off-platform"
provider = "azure"
region = "eastus"
instance = "Standard_D8s_v3"
volume = "300GiB"

[vm.vergil-user.instances.cloud-x86]
provider = "azure"
region = "eastus"
instance = "Standard_D8s_v3"
volume = "300GiB"
"""

_NO_VM_TOML = """
[project]
repository-type = "tooling"
versioning-scheme = "semver"
branching-model = "library-release"
release-model = "tagged-release"

[dependencies]
vergil = "v2.0"

[ci]
versions = ["3.14"]
"""


def _make_classify_repo(projects: Path, org: str, repo: str, vm_section: str) -> None:
    repo_dir = projects / org / repo
    repo_dir.mkdir(parents=True, exist_ok=True)
    (repo_dir / "vergil.toml").write_text(_REPO_TOML_HEAD + vm_section)


def _config_with_gcp_instance(
    identity_name: str, org: str, repo: str, inst_name: str, tmp_path: Path
) -> IdentityConfig:
    """IdentityConfig whose identity declares a GCP named instance."""
    projects = tmp_path / "projects"
    _make_classify_repo(projects, org, repo, _GCP_NAMED_INSTANCE_VM)
    ident = Identity(vm_instance=identity_name)
    return IdentityConfig(
        identities={identity_name: ident},
        default_identity=identity_name,
        projects_dir=str(projects),
    )


def _config_with_azure_instance(
    identity_name: str, org: str, repo: str, inst_name: str, tmp_path: Path
) -> IdentityConfig:
    """IdentityConfig whose identity declares an Azure named instance."""
    projects = tmp_path / "projects"
    _make_classify_repo(projects, org, repo, _AZURE_NAMED_INSTANCE_VM)
    ident = Identity(vm_instance=identity_name)
    return IdentityConfig(
        identities={identity_name: ident},
        default_identity=identity_name,
        projects_dir=str(projects),
    )


def _config_no_repo_vm(identity_name: str, org: str, repo: str, tmp_path: Path) -> IdentityConfig:
    """IdentityConfig whose identity has a repo with no [vm] stanza."""
    projects = tmp_path / "projects"
    _make_classify_repo(projects, org, repo, "")
    ident = Identity(vm_instance=identity_name)
    return IdentityConfig(
        identities={identity_name: ident},
        default_identity=identity_name,
        projects_dir=str(projects),
    )


def _config_no_vergil_toml(
    identity_name: str, org: str, repo: str, tmp_path: Path
) -> IdentityConfig:
    """IdentityConfig whose identity has no vergil.toml in the repo dir."""
    projects = tmp_path / "projects"
    # Create the repo dir but no vergil.toml
    repo_dir = projects / org / repo
    repo_dir.mkdir(parents=True, exist_ok=True)
    ident = Identity(vm_instance=identity_name)
    return IdentityConfig(
        identities={identity_name: ident},
        default_identity=identity_name,
        projects_dir=str(projects),
    )


# ---------------------------------------------------------------------------
# Tests for _classify_off_platform
# ---------------------------------------------------------------------------


def test_classify_off_platform_orphaned_when_provider_switched(tmp_path: Path) -> None:
    from vergil_tooling.bin import vrg_vm

    # The repo's current profile composes off-platform/azure, but the recorded box is gcp.
    vm = vrg_vm.OffPlatformVm(
        name="vergil-user--lmf--mq--cloud-x86",
        provider="gcp",
        state_dir=tmp_path,
        identity="vergil-user",
        org="lmf",
        repo="mq",
        instance="cloud-x86",
        status="Running",
        volume_size=None,
        vm_present=True,
    )
    config = _config_with_azure_instance("vergil-user", "lmf", "mq", "cloud-x86", tmp_path)
    assert vrg_vm._classify_off_platform(vm, config) == "orphaned"


def test_classify_off_platform_orphaned_when_stanza_dropped(tmp_path: Path) -> None:
    from vergil_tooling.bin import vrg_vm

    vm = vrg_vm.OffPlatformVm(
        name="vergil-user--lmf--mq--cloud-x86",
        provider="gcp",
        state_dir=tmp_path,
        identity="vergil-user",
        org="lmf",
        repo="mq",
        instance="cloud-x86",
        status="Running",
        volume_size=None,
        vm_present=True,
    )
    # vergil.toml present but no [vm] stanza -> SpecError -> orphaned
    config = _config_no_repo_vm("vergil-user", "lmf", "mq", tmp_path)
    assert vrg_vm._classify_off_platform(vm, config) == "orphaned"


def test_classify_off_platform_ok_when_matches(tmp_path: Path) -> None:
    from vergil_tooling.bin import vrg_vm

    vm = vrg_vm.OffPlatformVm(
        name="vergil-user--lmf--mq--cloud-x86",
        provider="gcp",
        state_dir=tmp_path,
        identity="vergil-user",
        org="lmf",
        repo="mq",
        instance="cloud-x86",
        status="Running",
        volume_size=None,
        vm_present=True,
    )
    config = _config_with_gcp_instance("vergil-user", "lmf", "mq", "cloud-x86", tmp_path)
    assert vrg_vm._classify_off_platform(vm, config) == "ok"


def test_classify_off_platform_base_slug_returns_ok(tmp_path: Path) -> None:
    from vergil_tooling.bin import vrg_vm

    # A base slug (no org/repo) carries no per-repo spec -> always ok.
    vm = vrg_vm.OffPlatformVm(
        name="vergil-user",
        provider="gcp",
        state_dir=tmp_path,
        identity="vergil-user",
        org=None,
        repo=None,
        instance=None,
        status="Running",
        volume_size=None,
        vm_present=True,
    )
    config = IdentityConfig(identities={}, default_identity=None)
    assert vrg_vm._classify_off_platform(vm, config) == "ok"


def test_classify_off_platform_identity_not_in_config_orphaned(tmp_path: Path) -> None:
    from vergil_tooling.bin import vrg_vm

    # The slug decodes a valid identity name, but it's not in this config.
    vm = vrg_vm.OffPlatformVm(
        name="vergil-user--lmf--mq--cloud-x86",
        provider="gcp",
        state_dir=tmp_path,
        identity="vergil-user",
        org="lmf",
        repo="mq",
        instance="cloud-x86",
        status="Running",
        volume_size=None,
        vm_present=True,
    )
    config = IdentityConfig(identities={}, default_identity=None)
    assert vrg_vm._classify_off_platform(vm, config) == "orphaned"


def test_classify_off_platform_no_vergil_toml_orphaned(tmp_path: Path) -> None:
    from vergil_tooling.bin import vrg_vm

    vm = vrg_vm.OffPlatformVm(
        name="vergil-user--lmf--mq--cloud-x86",
        provider="gcp",
        state_dir=tmp_path,
        identity="vergil-user",
        org="lmf",
        repo="mq",
        instance="cloud-x86",
        status="Running",
        volume_size=None,
        vm_present=True,
    )
    config = _config_no_vergil_toml("vergil-user", "lmf", "mq", tmp_path)
    assert vrg_vm._classify_off_platform(vm, config) == "orphaned"


def test_classify_off_platform_config_error_returns_ok_with_warning(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A malformed vergil.toml triggers a stderr WARNING and conservatively returns 'ok'.

    Mirrors _classify_instance: a broken config must not be treated as orphaned
    (which could mislead an operator into destroying a live cloud box). The box is
    listed as 'ok' (unverified) until the config is fixed.
    """
    from vergil_tooling.bin import vrg_vm

    projects = tmp_path / "projects"
    repo_dir = projects / "lmf" / "mq"
    repo_dir.mkdir(parents=True, exist_ok=True)
    (repo_dir / "vergil.toml").write_text("[invalid toml")  # malformed -> ConfigError on read

    ident = Identity(vm_instance="vergil-user")
    config = IdentityConfig(
        identities={"vergil-user": ident},
        default_identity="vergil-user",
        projects_dir=str(projects),
    )

    vm = vrg_vm.OffPlatformVm(
        name="vergil-user--lmf--mq--cloud-x86",
        provider="gcp",
        state_dir=tmp_path,
        identity="vergil-user",
        org="lmf",
        repo="mq",
        instance="cloud-x86",
        status="Running",
        volume_size=None,
        vm_present=True,
    )

    result = vrg_vm._classify_off_platform(vm, config)
    assert result == "ok"
    captured = capsys.readouterr()
    assert "WARNING" in captured.err
    assert "vergil-user--lmf--mq--cloud-x86" in captured.err
    assert "unverified" in captured.err


class TestCloudUnderProvision:
    def _cloud_repo_instance(self, tmp_path: Path, instance: str, *, cpus: int) -> Path:
        projects = tmp_path / "projects"
        section = textwrap.dedent(f"""
            [vm]
            backend = "off-platform"
            provider = "gcp"
            region = "us-central1"
            instance = "{instance}"
            volume = "300GiB"

            [vm.vergil-user]
            cpus = {cpus}
            memory = "256GiB"
        """)
        _make_repo(projects, "lmf", "cloud", section)
        return _identities(tmp_path, projects)

    def test_warns_for_undersized_known_instance(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # n2-standard-8 is (8, 32); declared 16 cpus / 256GiB is bigger -> warn.
        cfg = self._cloud_repo_instance(tmp_path, "n2-standard-8", cpus=16)
        transport = MagicMock()
        with _CloudPatches(tmp_path / "state") as m:
            m["transport"].return_value = transport
            main(["session", "lmf/cloud", "--config", str(cfg)])
        assert "under-provisioned" in capsys.readouterr().err

    def test_silent_for_unknown_instance(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        cfg = self._cloud_repo_instance(tmp_path, "z9-mystery-99", cpus=16)
        transport = MagicMock()
        with _CloudPatches(tmp_path / "state") as m:
            m["transport"].return_value = transport
            main(["session", "lmf/cloud", "--config", str(cfg)])
        assert "under-provisioned" not in capsys.readouterr().err

    def test_silent_for_adequate_known_instance(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # n2-standard-16 is (16, 64); declared 8 cpus / 64GiB fits -> no warning.
        projects = tmp_path / "projects"
        section = textwrap.dedent("""
            [vm]
            backend = "off-platform"
            provider = "gcp"
            region = "us-central1"
            instance = "n2-standard-16"
            volume = "300GiB"

            [vm.vergil-user]
            cpus = 8
            memory = "64GiB"
        """)
        _make_repo(projects, "lmf", "cloud", section)
        cfg = _identities(tmp_path, projects)
        transport = MagicMock()
        with _CloudPatches(tmp_path / "state") as m:
            m["transport"].return_value = transport
            main(["session", "lmf/cloud", "--config", str(cfg)])
        assert "under-provisioned" not in capsys.readouterr().err


class TestResolveVmVerbose:
    def _ns(self, **kw: object) -> argparse.Namespace:
        return argparse.Namespace(**kw)

    def test_flag_wins(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("VERGIL_VM_VERBOSE", raising=False)
        assert _resolve_vm_verbose(self._ns(verbose=True)) is True

    def test_env_truthy(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("VERGIL_VM_VERBOSE", "yes")
        assert _resolve_vm_verbose(self._ns(verbose=False)) is True

    def test_env_falsey(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("VERGIL_VM_VERBOSE", "0")
        assert _resolve_vm_verbose(self._ns(verbose=False)) is False

    def test_absent_flag_and_env_is_false(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # The flag is missing entirely on non-cloud-aware parsers (getattr default).
        monkeypatch.delenv("VERGIL_VM_VERBOSE", raising=False)
        assert _resolve_vm_verbose(self._ns()) is False


def _write_volume_state(
    home: Path,
    state_key: str,
    *,
    provider: str = "gcp",
    name: str = "vergil-lmf-cloud-data",
    size: object = 300,
    zone: str = "us-central1-a",
    labels: dict[str, str] | None = None,
    raw: str | None = None,
) -> Path:
    """Plant a volume.tfstate under a fake ~/.config/vergil/tofu tree."""
    if labels is None:
        labels = {"vergil-identity": "vergil", "vergil-org": "lmf", "vergil-repo": "cloud"}
    tofu = home / ".config" / "vergil" / "tofu" / state_key / provider
    tofu.mkdir(parents=True)
    state = tofu / "volume.tfstate"
    if raw is not None:
        state.write_text(raw)
        return state
    state.write_text(
        json.dumps(
            {
                "version": 4,
                "resources": [
                    {
                        "type": "google_compute_disk",
                        "instances": [
                            {
                                "attributes": {
                                    "name": name,
                                    "size": size,
                                    "zone": zone,
                                    "labels": labels,
                                }
                            }
                        ],
                    }
                ],
            }
        )
    )
    return state


class TestVolumeRows:
    def test_empty_when_no_tofu_dir(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        from vergil_tooling.bin.vrg_vm import _volume_rows

        monkeypatch.setattr(Path, "home", classmethod(lambda _cls: tmp_path / "empty"))
        assert _volume_rows() == []

    def test_builds_row_from_labels_and_attributes(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from vergil_tooling.bin.vrg_vm import _volume_rows

        home = tmp_path / "home"
        _write_volume_state(home, "vergil-lmf-cloud")
        monkeypatch.setattr(Path, "home", classmethod(lambda _cls: home))
        (row,) = _volume_rows()
        assert row["identity"] == "vergil"
        assert row["scope"] == "lmf/cloud"
        assert row["name"] == "vergil-lmf-cloud-data"
        assert row["size"] == "300GiB"
        assert row["zone"] == "us-central1-a"
        assert row["region"] == "us-central1"
        assert row["provider"] == "gcp"
        assert row["instance"] == "—"  # default labels have no vergil-instance

    def test_builds_row_with_instance_label(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from vergil_tooling.bin.vrg_vm import _volume_rows

        home = tmp_path / "home"
        _write_volume_state(
            home,
            "vergil-lmf-cloud",
            labels={
                "vergil-identity": "vergil",
                "vergil-org": "lmf",
                "vergil-repo": "cloud",
                "vergil-instance": "cloud-x86",
            },
        )
        monkeypatch.setattr(Path, "home", classmethod(lambda _cls: home))
        (row,) = _volume_rows()
        assert row["instance"] == "cloud-x86"

    def test_placeholder_row_for_never_applied_state(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from vergil_tooling.bin.vrg_vm import _volume_rows

        home = tmp_path / "home"
        _write_volume_state(home, "vergil-lmf-cloud", raw="{}")
        monkeypatch.setattr(Path, "home", classmethod(lambda _cls: home))
        (row,) = _volume_rows()
        assert row["scope"] == "vergil-lmf-cloud"  # falls back to state-dir name
        assert row["identity"] == "—"
        assert row["name"] == "—"
        assert row["size"] == "—"
        assert row["instance"] == "—"

    def test_falls_back_to_state_key_when_labels_missing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from vergil_tooling.bin.vrg_vm import _volume_rows

        home = tmp_path / "home"
        _write_volume_state(home, "vergil-x-y", labels={})
        monkeypatch.setattr(Path, "home", classmethod(lambda _cls: home))
        (row,) = _volume_rows()
        assert row["scope"] == "vergil-x-y"
        assert row["identity"] == "—"
        assert row["name"] == "vergil-lmf-cloud-data"  # attributes still parse


class TestVolumeLiveStatus:
    def test_returns_live_status_when_present(self) -> None:
        from vergil_tooling.bin.vrg_vm import _volume_live_status

        completed = MagicMock(stdout="READY\n")
        with patch("vergil_tooling.bin.vrg_vm.subprocess.run", return_value=completed):
            assert _volume_live_status("d", "us-central1-a", "gcp") == "READY"

    def test_missing_when_provider_reports_not_found(self) -> None:
        from vergil_tooling.bin.vrg_vm import _volume_live_status

        err = subprocess.CalledProcessError(1, "gcloud")
        err.stderr = "ERROR: The resource 'd' was not found"
        with patch("vergil_tooling.bin.vrg_vm.subprocess.run", side_effect=err):
            assert _volume_live_status("d", "us-central1-a", "gcp") == "MISSING"

    def test_unknown_when_no_creds(self) -> None:
        from vergil_tooling.bin.vrg_vm import _volume_live_status

        err = subprocess.CalledProcessError(1, "gcloud")
        err.stderr = "ERROR: (gcloud) credentials problem"
        with patch("vergil_tooling.bin.vrg_vm.subprocess.run", side_effect=err):
            assert _volume_live_status("d", "us-central1-a", "gcp") == "unknown (no gcp creds)"

    def test_unknown_when_gcloud_absent(self) -> None:
        from vergil_tooling.bin.vrg_vm import _volume_live_status

        with patch("vergil_tooling.bin.vrg_vm.subprocess.run", side_effect=FileNotFoundError):
            assert _volume_live_status("d", "us-central1-a", "gcp") == "unknown (no gcloud)"

    def test_non_gcp_provider_skips_query(self) -> None:
        from vergil_tooling.bin.vrg_vm import _volume_live_status

        with patch("vergil_tooling.bin.vrg_vm.subprocess.run") as run:
            assert _volume_live_status("d", "z", "aws") == "unknown (no aws live check)"
            run.assert_not_called()

    def test_placeholder_volume_skips_query(self) -> None:
        from vergil_tooling.bin.vrg_vm import _volume_live_status

        with patch("vergil_tooling.bin.vrg_vm.subprocess.run") as run:
            assert _volume_live_status("—", "—", "gcp") == "unknown (no gcp live check)"
            run.assert_not_called()

    # ------------------------------------------------------------------
    # Azure live-status branch
    # ------------------------------------------------------------------

    _ARM_ID = "/subscriptions/sub-123/resourceGroups/rg-test/providers/Microsoft.Compute/disks/d"

    def test_azure_live_unattached(self) -> None:
        """Azure Unattached diskState is returned as-is (disk exists, not in use)."""
        from vergil_tooling.bin.vrg_vm import _volume_live_status

        completed = MagicMock(stdout="Unattached\n")
        with patch("vergil_tooling.bin.vrg_vm.subprocess.run", return_value=completed):
            assert _volume_live_status("d", "1", "azure", volume_id=self._ARM_ID) == "Unattached"

    def test_azure_live_attached(self) -> None:
        """Azure Attached diskState is returned as-is."""
        from vergil_tooling.bin.vrg_vm import _volume_live_status

        completed = MagicMock(stdout="Attached\n")
        with patch("vergil_tooling.bin.vrg_vm.subprocess.run", return_value=completed):
            assert _volume_live_status("d", "1", "azure", volume_id=self._ARM_ID) == "Attached"

    def test_azure_live_missing_when_not_found(self) -> None:
        """ResourceNotFound error from az disk show maps to MISSING (disk deleted out of band)."""
        from vergil_tooling.bin.vrg_vm import _volume_live_status

        err = subprocess.CalledProcessError(1, "az")
        err.stderr = "(ResourceNotFound) The Resource 'vrg-abc' was not found"
        with patch("vergil_tooling.bin.vrg_vm.subprocess.run", side_effect=err):
            assert _volume_live_status("d", "1", "azure", volume_id=self._ARM_ID) == "MISSING"

    def test_azure_live_unknown_when_no_creds(self) -> None:
        """CalledProcessError for auth failures degrades to 'unknown (no azure creds)'."""
        from vergil_tooling.bin.vrg_vm import _volume_live_status

        err = subprocess.CalledProcessError(1, "az")
        err.stderr = "ERROR: Please run 'az login'"
        with patch("vergil_tooling.bin.vrg_vm.subprocess.run", side_effect=err):
            result = _volume_live_status("d", "1", "azure", volume_id=self._ARM_ID)
            assert result == "unknown (no azure creds)"

    def test_azure_live_unknown_when_az_absent(self) -> None:
        """FileNotFoundError (az not installed) degrades to 'unknown (no az)'."""
        from vergil_tooling.bin.vrg_vm import _volume_live_status

        with patch("vergil_tooling.bin.vrg_vm.subprocess.run", side_effect=FileNotFoundError):
            result = _volume_live_status("d", "1", "azure", volume_id=self._ARM_ID)
            assert result == "unknown (no az)"

    def test_azure_live_no_volume_id_degrades(self) -> None:
        """Empty volume_id (volume not yet applied) degrades without calling az."""
        from vergil_tooling.bin.vrg_vm import _volume_live_status

        with patch("vergil_tooling.bin.vrg_vm.subprocess.run") as run:
            result = _volume_live_status("d", "1", "azure", volume_id="")
            assert result == "unknown (no azure volume_id)"
            run.assert_not_called()

    def test_azure_live_uses_ids_flag(self) -> None:
        """Verify az disk show is called with --ids <arm-id>."""
        from vergil_tooling.bin.vrg_vm import _volume_live_status

        completed = MagicMock(stdout="Unattached\n")
        with patch("vergil_tooling.bin.vrg_vm.subprocess.run", return_value=completed) as run:
            _volume_live_status("d", "1", "azure", volume_id=self._ARM_ID)
            argv = run.call_args[0][0]
            assert argv[:3] == ["az", "disk", "show"]
            assert "--ids" in argv
            assert self._ARM_ID in argv

    def test_gcp_live_status_unchanged(self) -> None:
        """GCP live status branch is byte-identical to pre-Task-6 behavior (regression guard)."""
        from vergil_tooling.bin.vrg_vm import _volume_live_status

        completed = MagicMock(stdout="READY\n")
        with patch("vergil_tooling.bin.vrg_vm.subprocess.run", return_value=completed):
            assert _volume_live_status("d", "us-central1-a", "gcp") == "READY"


class TestVolumesCommand:
    def test_lists_volumes_with_columns(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        home = tmp_path / "home"
        _write_volume_state(home, "vergil-lmf-cloud")
        monkeypatch.setattr(Path, "home", classmethod(lambda _cls: home))
        assert main(["volumes"]) == 0
        out = capsys.readouterr().out
        assert "IDENTITY" in out
        assert "ORG/REPO" in out
        assert "DISK NAME" in out
        assert "REGION" in out
        assert "lmf/cloud" in out
        assert "vergil-lmf-cloud-data" in out
        assert "300GiB" in out
        assert "us-central1-a" in out
        assert "us-central1" in out
        assert "LIVE" not in out  # no --live

    def test_empty_listing_prints_notice(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setattr(Path, "home", classmethod(lambda _cls: tmp_path / "empty"))
        assert main(["volumes"]) == 0
        out = capsys.readouterr().out
        assert "IDENTITY" in out  # header still printed
        assert "no off-platform volumes found" in out

    def test_live_flag_adds_column(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        home = tmp_path / "home"
        _write_volume_state(home, "vergil-lmf-cloud")
        monkeypatch.setattr(Path, "home", classmethod(lambda _cls: home))
        with patch("vergil_tooling.bin.vrg_vm._volume_live_status", return_value="READY") as live:
            assert main(["volumes", "--live"]) == 0
        out = capsys.readouterr().out
        assert "LIVE" in out
        assert "READY" in out
        live.assert_called_once_with("vergil-lmf-cloud-data", "us-central1-a", "gcp", volume_id="")

    def test_volumes_shows_instance_column(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
        from vergil_tooling.bin import vrg_vm

        monkeypatch.setattr(
            vrg_vm,
            "_volume_rows",
            lambda: [
                {
                    "identity": "vergil-user",
                    "scope": "lmf/mq",
                    "instance": "cloud-x86",
                    "name": "vrg-abc123",
                    "size": "300GiB",
                    "zone": "us-central1-b",
                    "region": "us-central1",
                    "provider": "gcp",
                }
            ],
        )
        args = vrg_vm.argparse.Namespace(live=False)
        assert vrg_vm._cmd_volumes(args) == 0
        out = capsys.readouterr().out
        assert "INSTANCE" in out
        assert "cloud-x86" in out

    def test_placeholder_row_renders_vm_type_dash(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # When volume.tfstate is malformed (parse_volume_state returns None) and
        # no vm.tfstate exists, _cmd_volumes must print the VM TYPE header and
        # render the "—" placeholder without raising.
        home = tmp_path / "home"
        _write_volume_state(home, "vergil-lmf-cloud", raw="{}")
        monkeypatch.setattr(Path, "home", classmethod(lambda _cls: home))
        assert main(["volumes"]) == 0
        out = capsys.readouterr().out
        assert "VM TYPE" in out
        assert "—" in out


# ---------------------------------------------------------------------------
# Task 7 — _recorded_state_for_handle / RecordedState
# ---------------------------------------------------------------------------
#
# instance_name() computes a Lima socket-path budget from the home directory.
# pytest's tmp_path is typically ≥50 chars, leaving <14 chars of budget — not
# enough for "vergil-user.lmf.mq.cloud-x86" (30 chars).  We therefore use a
# short home path created via tempfile.mkdtemp() (~13 chars), which leaves a
# budget of ≥57 chars — enough for the full unmangled instance name.


@pytest.fixture
def short_home(monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Home dir short enough to fit a Lima socket-path budget; auto-removed after the test."""
    short = Path(tempfile.mkdtemp())
    monkeypatch.setattr("pathlib.Path.home", lambda: short)
    yield short
    shutil.rmtree(short, ignore_errors=True)


def test_recorded_state_enumerates_lima_and_tofu(
    monkeypatch: pytest.MonkeyPatch,
    short_home: Path,
) -> None:
    home = short_home
    from vergil_tooling.bin.vrg_vm import _recorded_state_for_handle
    from vergil_tooling.lib.vm_spec import state_slug

    slug = state_slug("vergil-user", "lmf", "mq", "cloud-x86")
    for provider in ("gcp", "azure"):
        d = home / ".config" / "vergil" / "tofu" / slug / provider
        d.mkdir(parents=True)
        (d / "vm.tfstate").write_text("{}")
    # Lima instance presence is mocked via list_vms
    monkeypatch.setattr(
        "vergil_tooling.bin.vrg_vm.list_vms",
        lambda: [{"name": "vergil-user.lmf.mq.cloud-x86", "status": "Running"}],
    )

    rs = _recorded_state_for_handle("vergil-user", "lmf", "mq", "cloud-x86")
    assert rs.lima_instance == "vergil-user.lmf.mq.cloud-x86"
    assert {p for p, _ in rs.tofu_dirs} == {"gcp", "azure"}


def test_recorded_state_no_lima_when_absent(
    monkeypatch: pytest.MonkeyPatch,
    short_home: Path,
) -> None:
    monkeypatch.setattr("vergil_tooling.bin.vrg_vm.list_vms", lambda: [])
    from vergil_tooling.bin.vrg_vm import _recorded_state_for_handle

    rs = _recorded_state_for_handle("vergil-user", "lmf", "mq", "cloud-x86")
    assert rs.lima_instance is None
    assert rs.tofu_dirs == []


def test_recorded_state_volume_tfstate_included(
    monkeypatch: pytest.MonkeyPatch,
    short_home: Path,
) -> None:
    """volume.tfstate alone (no vm.tfstate) is still detected as recorded state."""
    home = short_home
    monkeypatch.setattr("vergil_tooling.bin.vrg_vm.list_vms", lambda: [])
    from vergil_tooling.bin.vrg_vm import _recorded_state_for_handle
    from vergil_tooling.lib.vm_spec import state_slug

    slug = state_slug("vergil-user", "lmf", "mq", "cloud-x86")
    d = home / ".config" / "vergil" / "tofu" / slug / "gcp"
    d.mkdir(parents=True)
    (d / "volume.tfstate").write_text("{}")

    rs = _recorded_state_for_handle("vergil-user", "lmf", "mq", "cloud-x86")
    assert rs.lima_instance is None
    assert {p for p, _ in rs.tofu_dirs} == {"gcp"}


def test_recorded_state_both_tfstate_files_included(
    monkeypatch: pytest.MonkeyPatch,
    short_home: Path,
) -> None:
    """A dir with both volume.tfstate and vm.tfstate appears exactly once."""
    home = short_home
    monkeypatch.setattr("vergil_tooling.bin.vrg_vm.list_vms", lambda: [])
    from vergil_tooling.bin.vrg_vm import _recorded_state_for_handle
    from vergil_tooling.lib.vm_spec import state_slug

    slug = state_slug("vergil-user", "lmf", "mq", "cloud-x86")
    d = home / ".config" / "vergil" / "tofu" / slug / "gcp"
    d.mkdir(parents=True)
    (d / "volume.tfstate").write_text("{}")
    (d / "vm.tfstate").write_text("{}")

    rs = _recorded_state_for_handle("vergil-user", "lmf", "mq", "cloud-x86")
    assert len(rs.tofu_dirs) == 1
    assert rs.tofu_dirs[0][0] == "gcp"


def test_recorded_state_dir_without_tfstate_excluded(
    monkeypatch: pytest.MonkeyPatch,
    short_home: Path,
) -> None:
    """A provider dir with no .tfstate files is not included in tofu_dirs."""
    home = short_home
    monkeypatch.setattr("vergil_tooling.bin.vrg_vm.list_vms", lambda: [])
    from vergil_tooling.bin.vrg_vm import _recorded_state_for_handle
    from vergil_tooling.lib.vm_spec import state_slug

    slug = state_slug("vergil-user", "lmf", "mq", "cloud-x86")
    d = home / ".config" / "vergil" / "tofu" / slug / "gcp"
    d.mkdir(parents=True)
    (d / "other.json").write_text("{}")  # no tfstate file

    rs = _recorded_state_for_handle("vergil-user", "lmf", "mq", "cloud-x86")
    assert rs.tofu_dirs == []


# ---------------------------------------------------------------------------
# Task 8 --- _cmd_destroy / confirmation contract
# ---------------------------------------------------------------------------


class _FakeIdentity:
    vm_instance = "vergil-user"


class _FakeConfig:
    trusted_authors = None
    projects_dir = "/projects"
    shared_root = "/shared"


def _destroy_args(
    workspace: str | None = None,
    name: str | None = None,
    yes: bool = False,
) -> argparse.Namespace:
    return argparse.Namespace(
        command="destroy",
        workspace=workspace,
        name=name,
        yes=yes,
        tag="",
        identity="vergil-user",
        config=None,
    )


def test_destroy_refuses_non_interactive_without_yes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from vergil_tooling.bin import vrg_vm

    rs = vrg_vm.RecordedState(lima_instance="vergil-user.lmf.mq.cloud-x86", tofu_dirs=[])
    monkeypatch.setattr(vrg_vm, "_recorded_state_for_handle", lambda *a: rs)
    monkeypatch.setattr(
        vrg_vm, "_resolve", lambda args: ("vergil-user", _FakeIdentity(), _FakeConfig())
    )
    monkeypatch.setattr(vrg_vm, "_read_repo_vm", lambda *a: None)
    monkeypatch.setattr(vrg_vm, "resolve_borrow", lambda *a: None)
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    args = _destroy_args(workspace="lmf/mq", name="cloud-x86", yes=False)

    rc = vrg_vm._cmd_destroy(args)
    assert rc == 1
    assert "--yes" in capsys.readouterr().err


def test_destroy_yes_tears_down_lima_and_all_providers(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from vergil_tooling.bin import vrg_vm

    rs = vrg_vm.RecordedState(
        lima_instance="vergil-user.lmf.mq.cloud-x86",
        tofu_dirs=[("gcp", Path("/x/gcp")), ("azure", Path("/x/azure"))],
    )
    monkeypatch.setattr(vrg_vm, "_recorded_state_for_handle", lambda *a: rs)
    monkeypatch.setattr(
        vrg_vm, "_resolve", lambda args: ("vergil-user", _FakeIdentity(), _FakeConfig())
    )
    monkeypatch.setattr(vrg_vm, "_read_repo_vm", lambda *a: None)
    monkeypatch.setattr(vrg_vm, "resolve_borrow", lambda *a: None)
    deleted: list[str] = []
    destroyed: list[tuple[Path, str]] = []

    def _capture_destroy(root: Path, d: Path, **kw: object) -> None:
        provider = cast("str", kw.get("provider", ""))
        destroyed.append((d, provider))

    monkeypatch.setattr(vrg_vm, "delete_vm", lambda i: deleted.append(i))
    monkeypatch.setattr(vrg_vm.vm_cloud, "fetch_modules", lambda tag: Path("/m/modules"))
    monkeypatch.setattr(vrg_vm.vm_cloud, "destroy_vm", _capture_destroy)
    monkeypatch.setattr(vrg_vm.shutil, "rmtree", lambda *a, **k: None)
    monkeypatch.setattr(vrg_vm, "resolve_vm_tag", lambda c, i: "v1")
    args = _destroy_args(workspace="lmf/mq", name="cloud-x86", yes=True)

    rc = vrg_vm._cmd_destroy(args)
    assert rc == 0
    assert deleted == ["vergil-user.lmf.mq.cloud-x86"]
    assert destroyed == [(Path("/x/gcp"), "gcp"), (Path("/x/azure"), "azure")]


def test_destroy_azure_prunes_known_hosts(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """_destroy_recorded prunes the vergil known_hosts entry for Azure boxes."""
    from vergil_tooling.bin import vrg_vm

    state_dir = tmp_path / "azure-state"
    state_dir.mkdir()
    (state_dir / "host").write_text("203.0.113.5")

    rs = vrg_vm.RecordedState(
        lima_instance=None,
        tofu_dirs=[("azure", state_dir)],
    )
    monkeypatch.setattr(vrg_vm, "_recorded_state_for_handle", lambda *a: rs)
    monkeypatch.setattr(
        vrg_vm, "_resolve", lambda args: ("vergil-user", _FakeIdentity(), _FakeConfig())
    )
    monkeypatch.setattr(vrg_vm, "_read_repo_vm", lambda *a: None)
    monkeypatch.setattr(vrg_vm, "resolve_borrow", lambda *a: None)
    monkeypatch.setattr(vrg_vm.vm_cloud, "fetch_modules", lambda tag: Path("/m/modules"))
    monkeypatch.setattr(vrg_vm.vm_cloud, "destroy_vm", lambda root, d, **kw: None)
    monkeypatch.setattr(vrg_vm.shutil, "rmtree", lambda *a, **k: None)
    monkeypatch.setattr(vrg_vm, "resolve_vm_tag", lambda c, i: "v1")

    pruned: list[str] = []
    from unittest.mock import MagicMock

    mock_strategy = MagicMock()
    mock_strategy.prune_known_hosts.side_effect = lambda host: pruned.append(host)
    # strategy_for is imported at module level in vrg_vm, so patch the bound name there.
    monkeypatch.setattr(vrg_vm, "strategy_for", lambda p: mock_strategy)

    args = _destroy_args(workspace="lmf/mq", name="cloud-x86", yes=True)
    rc = vrg_vm._cmd_destroy(args)
    assert rc == 0
    assert pruned == ["203.0.113.5"]


def test_destroy_gcp_does_not_prune_known_hosts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """GCP destroy does not call prune_known_hosts (host file absent, IAP pin-free)."""
    from vergil_tooling.bin import vrg_vm

    state_dir = tmp_path / "gcp-state"
    state_dir.mkdir()
    # No host file — GCP never writes one.

    rs = vrg_vm.RecordedState(
        lima_instance=None,
        tofu_dirs=[("gcp", state_dir)],
    )
    monkeypatch.setattr(vrg_vm, "_recorded_state_for_handle", lambda *a: rs)
    monkeypatch.setattr(
        vrg_vm, "_resolve", lambda args: ("vergil-user", _FakeIdentity(), _FakeConfig())
    )
    monkeypatch.setattr(vrg_vm, "_read_repo_vm", lambda *a: None)
    monkeypatch.setattr(vrg_vm, "resolve_borrow", lambda *a: None)
    monkeypatch.setattr(vrg_vm.vm_cloud, "fetch_modules", lambda tag: Path("/m/modules"))
    monkeypatch.setattr(vrg_vm.vm_cloud, "destroy_vm", lambda root, d, **kw: None)
    monkeypatch.setattr(vrg_vm.shutil, "rmtree", lambda *a, **k: None)
    monkeypatch.setattr(vrg_vm, "resolve_vm_tag", lambda c, i: "v1")

    pruned: list[str] = []
    from unittest.mock import MagicMock

    mock_strategy = MagicMock()
    mock_strategy.prune_known_hosts.side_effect = lambda host: pruned.append(host)
    # strategy_for is imported at module level in vrg_vm, so patch the bound name there.
    monkeypatch.setattr(vrg_vm, "strategy_for", lambda p: mock_strategy)

    args = _destroy_args(workspace="lmf/mq", name="cloud-x86", yes=True)
    rc = vrg_vm._cmd_destroy(args)
    assert rc == 0
    # No host file → RuntimeError → no prune call
    assert pruned == []


def test_destroy_nothing_recorded_returns_one(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from vergil_tooling.bin import vrg_vm

    monkeypatch.setattr(
        vrg_vm,
        "_recorded_state_for_handle",
        lambda *a: vrg_vm.RecordedState(lima_instance=None, tofu_dirs=[]),
    )
    monkeypatch.setattr(
        vrg_vm, "_resolve", lambda args: ("vergil-user", _FakeIdentity(), _FakeConfig())
    )
    monkeypatch.setattr(vrg_vm, "_read_repo_vm", lambda *a: None)
    monkeypatch.setattr(vrg_vm, "resolve_borrow", lambda *a: None)
    args = _destroy_args(workspace="lmf/mq", name="cloud-x86", yes=True)
    assert vrg_vm._cmd_destroy(args) == 1
    assert "no recorded" in capsys.readouterr().err.lower()


def test_destroy_interactive_y_proceeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from vergil_tooling.bin import vrg_vm

    rs = vrg_vm.RecordedState(lima_instance="vergil-user.lmf.mq.cloud-x86", tofu_dirs=[])
    monkeypatch.setattr(vrg_vm, "_recorded_state_for_handle", lambda *a: rs)
    monkeypatch.setattr(
        vrg_vm, "_resolve", lambda args: ("vergil-user", _FakeIdentity(), _FakeConfig())
    )
    monkeypatch.setattr(vrg_vm, "_read_repo_vm", lambda *a: None)
    monkeypatch.setattr(vrg_vm, "resolve_borrow", lambda *a: None)
    deleted: list[str] = []
    monkeypatch.setattr(vrg_vm, "delete_vm", lambda i: deleted.append(i))
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _: "y")
    args = _destroy_args(workspace="lmf/mq", name="cloud-x86", yes=False)

    rc = vrg_vm._cmd_destroy(args)
    assert rc == 0
    assert deleted == ["vergil-user.lmf.mq.cloud-x86"]


def test_destroy_interactive_n_aborts(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from vergil_tooling.bin import vrg_vm

    rs = vrg_vm.RecordedState(lima_instance="vergil-user.lmf.mq.cloud-x86", tofu_dirs=[])
    monkeypatch.setattr(vrg_vm, "_recorded_state_for_handle", lambda *a: rs)
    monkeypatch.setattr(
        vrg_vm, "_resolve", lambda args: ("vergil-user", _FakeIdentity(), _FakeConfig())
    )
    monkeypatch.setattr(vrg_vm, "_read_repo_vm", lambda *a: None)
    monkeypatch.setattr(vrg_vm, "resolve_borrow", lambda *a: None)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _: "n")
    args = _destroy_args(workspace="lmf/mq", name="cloud-x86", yes=False)

    rc = vrg_vm._cmd_destroy(args)
    assert rc == 1
    assert "aborted" in capsys.readouterr().err.lower()


def test_destroy_rejects_malformed_instance_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """destroy --name with a grammar-violating name (e.g. 'Bad_Name') must reject loudly
    before touching recorded state — not silently fall through to 'no recorded state'."""
    from vergil_tooling.bin import vrg_vm

    monkeypatch.setattr(
        vrg_vm, "_resolve", lambda args: ("vergil-user", _FakeIdentity(), _FakeConfig())
    )
    monkeypatch.setattr(vrg_vm, "_read_repo_vm", lambda *a: None)
    monkeypatch.setattr(vrg_vm, "resolve_borrow", lambda *a: None)
    # _recorded_state_for_handle must NOT be called — validation fires before it.
    called: list[object] = []

    def _fake_recorded_state(*a: object) -> vrg_vm.RecordedState:
        called.append(a)
        return vrg_vm.RecordedState(lima_instance=None, tofu_dirs=[])

    monkeypatch.setattr(vrg_vm, "_recorded_state_for_handle", _fake_recorded_state)
    args = _destroy_args(workspace="lmf/mq", name="Bad_Name", yes=True)

    rc = vrg_vm._cmd_destroy(args)
    assert rc == 1
    err = capsys.readouterr().err
    assert "Bad_Name" in err
    assert called == [], "recorded-state lookup must not run after a malformed name"


def test_destroy_single_box_uses_singular_wording(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """When exactly one box will be destroyed the listing header says 'box', not 'boxes',
    and the non-interactive refusal says '1 recorded box'."""
    from vergil_tooling.bin import vrg_vm

    rs = vrg_vm.RecordedState(lima_instance="vergil-user.lmf.mq.cloud-x86", tofu_dirs=[])
    monkeypatch.setattr(vrg_vm, "_recorded_state_for_handle", lambda *a: rs)
    monkeypatch.setattr(
        vrg_vm, "_resolve", lambda args: ("vergil-user", _FakeIdentity(), _FakeConfig())
    )
    monkeypatch.setattr(vrg_vm, "_read_repo_vm", lambda *a: None)
    monkeypatch.setattr(vrg_vm, "resolve_borrow", lambda *a: None)
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    args = _destroy_args(workspace="lmf/mq", name="cloud-x86", yes=False)

    rc = vrg_vm._cmd_destroy(args)
    assert rc == 1
    out = capsys.readouterr()
    assert "the following recorded box:" in out.out
    assert "1 recorded box" in out.err
    assert "boxes" not in out.out
    assert "boxes" not in out.err


# ---------------------------------------------------------------------------
# Task 9 — stop/start/restart resolve by handle, Lima-only
# ---------------------------------------------------------------------------


def _stop_args(
    workspace: str | None = None,
    name: str | None = None,
) -> argparse.Namespace:
    return argparse.Namespace(
        command="stop",
        workspace=workspace,
        name=name,
        tag="",
        identity="vergil-user",
        config=None,
    )


def _start_args(
    workspace: str | None = None,
    name: str | None = None,
) -> argparse.Namespace:
    return argparse.Namespace(
        command="start",
        workspace=workspace,
        name=name,
        tag="",
        timeout="30m",
        allow_stale_vm=False,
        identity="vergil-user",
        config=None,
    )


def _restart_args(
    workspace: str | None = None,
    name: str | None = None,
) -> argparse.Namespace:
    return argparse.Namespace(
        command="restart",
        workspace=workspace,
        name=name,
        tag="",
        timeout="30m",
        allow_stale_vm=False,
        identity="vergil-user",
        config=None,
    )


class _FakeTarget:
    """Minimal stand-in for Target with a configurable off_platform flag."""

    def __init__(self, *, off_platform: bool = False) -> None:
        self.spec = types.SimpleNamespace(off_platform=off_platform)
        self.identity_name = "vergil-user"


def test_stop_named_instance_targets_handle_lima(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """stop --name routes stop_vm to the 4-segment Lima instance name."""
    from vergil_tooling.bin import vrg_vm

    monkeypatch.setattr(vrg_vm, "_reject_if_off_platform", lambda args: False)
    monkeypatch.setattr(
        vrg_vm,
        "_resolve_instance",
        lambda args: (
            "vergil-user",
            _FakeIdentity(),
            _FakeConfig(),
            "vergil-user.lmf.mq.cloud-x86",
        ),
    )
    stopped: list[str] = []
    monkeypatch.setattr(vrg_vm, "stop_vm", lambda i: stopped.append(i))
    args = _stop_args(workspace="lmf/mq", name="cloud-x86")
    assert vrg_vm._cmd_stop(args) == 0
    assert stopped == ["vergil-user.lmf.mq.cloud-x86"]


def test_stop_named_off_platform_still_rejected(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """stop --name rejects off-platform targets before touching the VM."""
    from vergil_tooling.bin import vrg_vm

    monkeypatch.setattr(
        vrg_vm,
        "_resolve_target",
        lambda args, **k: _FakeTarget(off_platform=True),
    )
    stopped: list[str] = []
    monkeypatch.setattr(vrg_vm, "stop_vm", lambda i: stopped.append(i))
    args = _stop_args(workspace="lmf/mq", name="cloud-x86")
    assert vrg_vm._cmd_stop(args) == 1
    assert stopped == []
    assert "ephemeral" in capsys.readouterr().err.lower()


def test_start_named_off_platform_still_rejected(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """start --name rejects off-platform targets before touching the VM."""
    from vergil_tooling.bin import vrg_vm

    monkeypatch.setattr(
        vrg_vm,
        "_resolve_target",
        lambda args, **k: _FakeTarget(off_platform=True),
    )
    args = _start_args(workspace="lmf/mq", name="cloud-x86")
    assert vrg_vm._cmd_start(args) == 1
    assert "ephemeral" in capsys.readouterr().err.lower()


class _FakeLimaTarget:
    """A non-dedicated, Lima-backed target on a named instance (no spec drift gate)."""

    def __init__(self, instance: str) -> None:
        self.instance = instance
        self.identity_name = "vergil-user"
        self.spec = types.SimpleNamespace(off_platform=False, dedicated=False, stale_days=30)


def test_restart_named_instance_targets_handle_lima(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """restart --name stops and starts the 4-segment Lima instance name."""
    instance = "vergil-user.lmf.mq.cloud-x86"
    monkeypatch.setattr(vrg_vm, "_resolve_target", lambda args, **k: _FakeLimaTarget(instance))
    monkeypatch.setattr(vrg_vm, "vm_status", lambda i: "Running")
    monkeypatch.setattr(vrg_vm, "vm_age_days", lambda i: 1.0)
    stopped: list[str] = []
    monkeypatch.setattr(vrg_vm, "stop_vm", lambda i: stopped.append(i))
    ran: list[tuple[str, str]] = []

    def fake_run(verb: str, state: Any, stages: Any, args: Any) -> int:
        ran.append((verb, state.target.instance))
        return 0

    monkeypatch.setattr(vrg_vm, "_run_lifecycle", fake_run)
    args = _restart_args(workspace="lmf/mq", name="cloud-x86")
    assert vrg_vm._cmd_restart(args) == 0
    assert stopped == [instance]
    assert ran == [("restart", instance)]


def test_restart_named_off_platform_still_rejected(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """restart --name rejects off-platform targets before touching the VM."""
    from vergil_tooling.bin import vrg_vm

    monkeypatch.setattr(
        vrg_vm,
        "_resolve_target",
        lambda args, **k: _FakeTarget(off_platform=True),
    )
    stopped: list[str] = []
    monkeypatch.setattr(vrg_vm, "stop_vm", lambda i: stopped.append(i))
    args = _restart_args(workspace="lmf/mq", name="cloud-x86")
    assert vrg_vm._cmd_restart(args) == 1
    assert stopped == []
    assert "ephemeral" in capsys.readouterr().err.lower()


class TestHostGuard:
    # #2009 (Fix D): vrg-vm is a macOS host tool; run off-host it reads the wrong
    # ~/.claude. Warn (never block), mirroring the nested_virt pure-core pattern.
    def test_off_host_reason_flags_non_darwin(self) -> None:
        assert _off_host_reason("Darwin") is None
        reason = _off_host_reason("Linux")
        assert reason is not None
        assert "macOS host" in reason
        assert "Linux" in reason

    def test_off_host_reason_names_unknown_system(self) -> None:
        assert "unknown" in (_off_host_reason("") or "")

    def test_warn_if_off_host_emits_on_linux(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setattr("vergil_tooling.bin.vrg_vm.platform.system", lambda: "Linux")
        warn_if_off_host()
        assert "vrg-vm is a macOS host tool" in capsys.readouterr().err

    def test_warn_if_off_host_silent_on_darwin(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setattr("vergil_tooling.bin.vrg_vm.platform.system", lambda: "Darwin")
        warn_if_off_host()
        assert capsys.readouterr().err == ""

    def test_main_warns_when_off_host(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setattr("vergil_tooling.bin.vrg_vm.platform.system", lambda: "Linux")
        # No subcommand: main prints help and returns 1 — the warning still fires.
        assert main([]) == 1
        assert "vrg-vm is a macOS host tool" in capsys.readouterr().err


WS = "/Users/me/projects/acme/widgets"


class TestPlanCopy:
    def test_single_host_source_defaults_to_workspace(self) -> None:
        plan = plan_copy(["/host/a.pdf"], WS)
        assert plan.direction == "push"
        assert plan.sources == ["/host/a.pdf"]
        assert plan.dest == WS

    def test_multiple_host_sources_default_to_workspace(self) -> None:
        plan = plan_copy(["/host/a.pdf", "/host/b.pdf"], WS)
        assert plan.direction == "push"
        assert plan.sources == ["/host/a.pdf", "/host/b.pdf"]
        assert plan.dest == WS

    def test_relative_host_source_is_absolutized(self) -> None:
        plan = plan_copy(["rel.pdf"], WS)
        assert plan.sources == [str(Path("rel.pdf").resolve())]

    def test_push_to_guest_subdir_anchors_under_workspace(self) -> None:
        plan = plan_copy(["/host/a.pdf", ":docs"], WS)
        assert plan.direction == "push"
        assert plan.sources == ["/host/a.pdf"]
        assert plan.dest == f"{WS}/docs"

    def test_push_to_bare_colon_is_workspace_root(self) -> None:
        plan = plan_copy(["/host/a.pdf", ":"], WS)
        assert plan.direction == "push"
        assert plan.dest == WS

    def test_push_to_absolute_guest_path(self) -> None:
        plan = plan_copy(["/host/a.pdf", ":/tmp/x"], WS)  # noqa: S108
        assert plan.direction == "push"
        assert plan.dest == "/tmp/x"  # noqa: S108

    def test_pull_guest_source_to_host_dir(self) -> None:
        plan = plan_copy([":artifacts/out.json", "/host/dest"], WS)
        assert plan.direction == "pull"
        assert plan.sources == [f"{WS}/artifacts/out.json"]
        assert plan.dest == "/host/dest"

    def test_single_guest_source_defaults_to_cwd(self) -> None:
        plan = plan_copy([":out.json"], WS)
        assert plan.direction == "pull"
        assert plan.sources == [f"{WS}/out.json"]
        assert plan.dest == str(Path.cwd())

    def test_multiple_guest_sources_default_to_cwd(self) -> None:
        plan = plan_copy([":a", ":b"], WS)
        assert plan.direction == "pull"
        assert plan.sources == [f"{WS}/a", f"{WS}/b"]
        assert plan.dest == str(Path.cwd())

    def test_multiple_guest_sources_to_host_dir(self) -> None:
        plan = plan_copy([":a", ":b", "/host/dest"], WS)
        assert plan.direction == "pull"
        assert plan.sources == [f"{WS}/a", f"{WS}/b"]
        assert plan.dest == "/host/dest"

    def test_empty_paths_is_error(self) -> None:
        with pytest.raises(CopyPlanError):
            plan_copy([], WS)

    def test_mixed_sources_with_guest_dest_is_error(self) -> None:
        with pytest.raises(CopyPlanError):
            plan_copy(["/host/a.pdf", ":b", ":dest"], WS)

    def test_mixed_sources_with_host_dest_is_error(self) -> None:
        with pytest.raises(CopyPlanError):
            plan_copy(["/host/a.pdf", ":b", "/host/dest"], WS)


def _cp_args(paths: list[str], workspace: str = "acme/widgets") -> argparse.Namespace:
    return argparse.Namespace(
        command="cp",
        workspace=workspace,
        name=None,
        identity="vergil-user",
        config=None,
        paths=list(paths),
    )


def _cp_target(
    *,
    off_platform: bool = False,
    transport: object = None,
    org: str = "acme",
    repo: str = "widgets",
) -> types.SimpleNamespace:
    """A minimal Target stand-in whose backend hands back *transport*.

    projects_dir + workspace 'acme/widgets' resolve to WS via the real
    resolve_workspace, so the default-dest assertions line up with TestPlanCopy.
    """
    backend = types.SimpleNamespace(transport=lambda instance=None: transport)
    return types.SimpleNamespace(
        identity_name="vergil-user",
        config=types.SimpleNamespace(projects_dir="/Users/me/projects"),
        org=org,
        repo=repo,
        instance="vergil-user",
        spec=types.SimpleNamespace(off_platform=off_platform),
        backend=backend,
    )


class TestCmdCp:
    def test_push_copies_to_workspace_dir(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        from vergil_tooling.bin import vrg_vm

        src = tmp_path / "a.pdf"
        src.write_text("x")
        transport = MagicMock()
        target = _cp_target(transport=transport)
        monkeypatch.setattr(vrg_vm, "_resolve_target", lambda args, **k: target)
        ensured: list[object] = []
        monkeypatch.setattr(vrg_vm.vm_cloud, "ensure_host_path", lambda *a, **k: ensured.append(a))

        assert vrg_vm._cmd_cp(_cp_args([str(src)])) == 0
        transport.copy_to.assert_called_once_with([str(src)], WS)
        assert ensured == []  # on-platform: the mount is enough, no symlink dance
        assert any("mkdir -p" in " ".join(c.args) for c in transport.run.call_args_list)

    def test_push_off_platform_ensures_host_path_first(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        from vergil_tooling.bin import vrg_vm

        src = tmp_path / "a.pdf"
        src.write_text("x")
        transport = MagicMock()
        target = _cp_target(off_platform=True, transport=transport)
        monkeypatch.setattr(vrg_vm, "_resolve_target", lambda args, **k: target)
        calls: list[tuple[str, str, str]] = []
        monkeypatch.setattr(
            vrg_vm.vm_cloud,
            "ensure_host_path",
            lambda t, pd, org, repo: calls.append((pd, org, repo)),
        )

        assert vrg_vm._cmd_cp(_cp_args([str(src)])) == 0
        assert calls == [("/Users/me/projects", "acme", "widgets")]
        transport.copy_to.assert_called_once()

    def test_pull_makes_host_dir_and_copies_from_vm(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        from vergil_tooling.bin import vrg_vm

        transport = MagicMock()
        target = _cp_target(transport=transport)
        monkeypatch.setattr(vrg_vm, "_resolve_target", lambda args, **k: target)
        dest = tmp_path / "landing"

        assert vrg_vm._cmd_cp(_cp_args([":artifacts/out.json", str(dest)])) == 0
        assert dest.is_dir()
        transport.copy_from.assert_called_once_with([f"{WS}/artifacts/out.json"], str(dest))

    def test_push_missing_local_source_errors_before_copy(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from vergil_tooling.bin import vrg_vm

        transport = MagicMock()
        target = _cp_target(transport=transport)
        monkeypatch.setattr(vrg_vm, "_resolve_target", lambda args, **k: target)

        assert vrg_vm._cmd_cp(_cp_args(["/nonexistent/x.pdf"])) == 1
        transport.copy_to.assert_not_called()
        assert "not found" in capsys.readouterr().err

    def test_copy_failure_reports_reachability(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from vergil_tooling.bin import vrg_vm

        src = tmp_path / "a.pdf"
        src.write_text("x")
        transport = MagicMock()
        transport.copy_to.side_effect = subprocess.CalledProcessError(1, "scp")
        target = _cp_target(transport=transport)
        monkeypatch.setattr(vrg_vm, "_resolve_target", lambda args, **k: target)
        monkeypatch.setattr(vrg_vm.vm_cloud, "ensure_host_path", lambda *a, **k: None)

        assert vrg_vm._cmd_cp(_cp_args([str(src)])) == 1
        err = capsys.readouterr().err
        assert "reachable" in err.lower()
        assert "Start it with: vrg-vm start acme/widgets" in err

    def test_copy_failure_off_platform_hints_rebuild(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # An off-platform box has no `vrg-vm start` (#3994): the hint names rebuild.
        from vergil_tooling.bin import vrg_vm

        src = tmp_path / "a.pdf"
        src.write_text("x")
        transport = MagicMock()
        transport.copy_to.side_effect = subprocess.CalledProcessError(1, "scp")
        target = _cp_target(off_platform=True, transport=transport)
        monkeypatch.setattr(vrg_vm, "_resolve_target", lambda args, **k: target)
        monkeypatch.setattr(vrg_vm.vm_cloud, "ensure_host_path", lambda *a, **k: None)

        assert vrg_vm._cmd_cp(_cp_args([str(src)])) == 1
        err = capsys.readouterr().err
        assert "reachable" in err.lower()
        assert "Bring it back with: vrg-vm rebuild acme/widgets --identity vergil-user" in err
        assert "vrg-vm start" not in err

    def test_missing_off_platform_vm_hints_rebuild(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # A session never creates an off-platform box, so the hint names rebuild.
        from vergil_tooling.bin import vrg_vm

        src = tmp_path / "a.pdf"
        src.write_text("x")

        def _boom(instance: object = None) -> object:
            msg = "zone not persisted"
            raise RuntimeError(msg)

        target = _cp_target(off_platform=True, transport=None)
        target.backend = types.SimpleNamespace(transport=_boom)
        monkeypatch.setattr(vrg_vm, "_resolve_target", lambda args, **k: target)

        assert vrg_vm._cmd_cp(_cp_args([str(src)])) == 1
        err = capsys.readouterr().err
        assert "does not exist" in err.lower()
        assert "create it with: vrg-vm rebuild acme/widgets --identity vergil-user" in err
        assert "vrg-vm session" not in err

    def test_missing_vm_reports_clearly(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from vergil_tooling.bin import vrg_vm

        src = tmp_path / "a.pdf"
        src.write_text("x")

        def _boom(instance: object = None) -> object:
            msg = "zone not persisted"
            raise RuntimeError(msg)

        target = _cp_target(transport=None)
        target.backend = types.SimpleNamespace(transport=_boom)
        monkeypatch.setattr(vrg_vm, "_resolve_target", lambda args, **k: target)

        assert vrg_vm._cmd_cp(_cp_args([str(src)])) == 1
        err = capsys.readouterr().err
        assert "does not exist" in err.lower()
        assert "create it with: vrg-vm session acme/widgets" in err

    def test_main_dispatches_cp_and_reports_plan_errors(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from vergil_tooling.bin import vrg_vm

        target = _cp_target(transport=MagicMock())
        monkeypatch.setattr(vrg_vm, "_resolve_target", lambda args, **k: target)
        monkeypatch.setattr(vrg_vm, "warn_if_off_host", lambda: None)

        rc = vrg_vm.main(["cp", "acme/widgets", "/h/a.pdf", ":b", "/h/dest"])
        assert rc == 1
        assert "one host side" in capsys.readouterr().err


class TestDevToolingBanner:
    """Every vrg-vm command that touches a box says so when it runs a dev install."""

    _BANNER = "DEV tooling (ref develop) — dev ref, not a release"

    @pytest.fixture
    def dev_ref(self) -> Iterator[MagicMock | AsyncMock]:
        with patch("vergil_tooling.lib.vm_packages.dev_ref", return_value="develop") as m:
            yield m

    def test_update_over_transport_prints_banner_for_dev_install(
        self, dev_ref: MagicMock, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from vergil_tooling.bin import vrg_vm  # noqa: PLC0415

        transport = MagicMock()
        with patch("vergil_tooling.bin.vrg_vm.get_tooling_version", return_value=None):
            vrg_vm._update_over_transport(
                transport, "VM 'x'", "develop", "v2.1", config=_UPDATE_CONFIG
            )
        assert self._BANNER in capsys.readouterr().out
        dev_ref.assert_called_once_with(transport)

    def test_update_over_transport_no_banner_for_release_install(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from vergil_tooling.bin import vrg_vm  # noqa: PLC0415

        with patch("vergil_tooling.bin.vrg_vm.get_tooling_version", return_value="2.1.240-1"):
            vrg_vm._update_over_transport(
                MagicMock(), "VM 'x'", None, "v2.1", config=_UPDATE_CONFIG
            )
        out = capsys.readouterr().out
        assert "DEV tooling" not in out
        assert "vergil-tooling: 2.1.240-1 (already up to date)" in out

    def test_banner_follows_the_update(self, capsys: pytest.CaptureFixture[str]) -> None:
        # The banner reflects the state *after* the update: a plain update that
        # returned the box to the packaged install prints no banner.
        from vergil_tooling.bin import vrg_vm  # noqa: PLC0415

        order: list[str] = []
        with (
            patch(
                "vergil_tooling.bin.vrg_vm.update_tooling",
                side_effect=lambda *_a, **_k: order.append("update"),
            ),
            patch(
                "vergil_tooling.lib.vm_packages.dev_ref",
                side_effect=lambda _t: order.append("dev_ref"),
            ),
            patch("vergil_tooling.bin.vrg_vm.get_tooling_version", return_value=None),
        ):
            vrg_vm._update_over_transport(
                MagicMock(), "VM 'x'", None, "v2.1", config=_UPDATE_CONFIG
            )
        assert order == ["update", "dev_ref"]
        assert "DEV tooling" not in capsys.readouterr().out

    def test_lifecycle_install_prints_banner(
        self, dev_ref: MagicMock, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from vergil_tooling.bin import vrg_vm  # noqa: PLC0415

        state = MagicMock()
        state.vergil_version = "develop"
        vrg_vm._st_install_tooling(state)
        assert self._BANNER in capsys.readouterr().out
        assert dev_ref.called

    def test_lifecycle_update_prints_banner(
        self, dev_ref: MagicMock, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from vergil_tooling.bin import vrg_vm  # noqa: PLC0415

        state = MagicMock()
        with patch("vergil_tooling.bin.vrg_vm.resolve_vergil_version", return_value="v2.1"):
            vrg_vm._st_update_tooling(state)
        assert self._BANNER in capsys.readouterr().out
        assert dev_ref.called

    def test_cloud_install_prints_banner(
        self, dev_ref: MagicMock, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from vergil_tooling.bin import vrg_vm  # noqa: PLC0415

        state = MagicMock()
        state.vergil_version = "develop"
        vrg_vm._cs_tooling(state)
        assert self._BANNER in capsys.readouterr().out
        dev_ref.assert_called_once_with(state.transport)

    def test_cloud_install_no_banner_for_packaged(self, capsys: pytest.CaptureFixture[str]) -> None:
        from vergil_tooling.bin import vrg_vm  # noqa: PLC0415

        state = MagicMock()
        state.vergil_version = "v2.1"
        vrg_vm._cs_tooling(state)
        assert "DEV tooling" not in capsys.readouterr().out


# Every vrg-vm subcommand, with the smallest argv that parses, mapped to its handler.
_SUBCOMMAND_ARGV: dict[str, list[str]] = {
    "create": ["create"],
    "start": ["start"],
    "stop": ["stop"],
    "restart": ["restart"],
    "update": ["update"],
    "grow-disk": ["grow-disk"],
    "destroy": ["destroy"],
    "destroy-volume": ["destroy-volume"],
    "rebuild": ["rebuild"],
    "list": ["list"],
    "volumes": ["volumes"],
    "session": ["session", "."],
    "cp": ["cp", ".", "a", ":b"],
}


class TestAgentRefusal:
    """vrg-vm is a human tool: every subcommand refuses an agent before any work.

    Epic vergil-project/.github#760, spec §6 named `vrg-vm update`; the human
    extended the refusal to the whole command.
    """

    @pytest.fixture()
    def handlers(self) -> Iterator[dict[str, MagicMock]]:
        mocks = {name: MagicMock(return_value=0) for name in _SUBCOMMAND_ARGV}
        with contextlib.ExitStack() as stack:
            for name, mock in mocks.items():
                attr = "_cmd_" + name.replace("-", "_")
                stack.enter_context(patch(f"vergil_tooling.bin.vrg_vm.{attr}", mock))
            yield mocks

    def test_every_subcommand_is_covered(self, capsys: pytest.CaptureFixture[str]) -> None:
        # The usage line lists the subcommands as `{create,start,...}`.
        with pytest.raises(SystemExit):
            main(["--help"])
        usage = capsys.readouterr().out
        listed = usage[usage.index("{") + 1 : usage.index("}")].split(",")
        assert set(listed) == set(_SUBCOMMAND_ARGV)

    @pytest.mark.parametrize("command", list(_SUBCOMMAND_ARGV))
    def test_agent_is_refused(
        self,
        command: str,
        handlers: dict[str, MagicMock],
        monkeypatch: pytest.MonkeyPatch,
        config_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        monkeypatch.setenv("VRG_IDENTITY_MODE", "user")
        assert main(["--config", str(config_file), *_SUBCOMMAND_ARGV[command]]) == 1
        handlers[command].assert_not_called()
        assert f"Agents cannot run vrg-vm {command}." in capsys.readouterr().err

    @pytest.mark.parametrize("command", list(_SUBCOMMAND_ARGV))
    def test_any_agent_signal_is_refused(
        self,
        command: str,
        handlers: dict[str, MagicMock],
        monkeypatch: pytest.MonkeyPatch,
        config_file: Path,
    ) -> None:
        # A human mode value cannot talk the check out of a provisioned agent signal.
        monkeypatch.setenv("VRG_IDENTITY_MODE", "human")
        monkeypatch.setattr(identity_mode, "any_agent_signal", lambda: True)
        assert main(["--config", str(config_file), *_SUBCOMMAND_ARGV[command]]) == 1
        handlers[command].assert_not_called()

    @pytest.mark.parametrize("command", list(_SUBCOMMAND_ARGV))
    def test_human_reaches_the_handler(
        self, command: str, handlers: dict[str, MagicMock], config_file: Path
    ) -> None:
        assert main(["--config", str(config_file), *_SUBCOMMAND_ARGV[command]]) == 0
        handlers[command].assert_called_once()

    def test_agent_can_still_read_help(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setenv("VRG_IDENTITY_MODE", "user")
        with pytest.raises(SystemExit) as exc:
            main(["start", "--help"])
        assert exc.value.code == 0
        assert main([]) == 1
        out = capsys.readouterr().out
        assert "usage: vrg-vm start" in out
        assert "usage: vrg-vm" in out


class TestHostSettingsRequired:
    """#3988: every path that copies the guest Claude config requires the host
    ``~/.claude/settings.json`` and refuses, naming it, before touching any VM."""

    @pytest.mark.parametrize(
        ("argv", "command"),
        [
            (["start"], "start"),
            (["rebuild"], "rebuild"),
            (["session", "."], "session"),
        ],
    )
    @patch("vergil_tooling.bin.vrg_vm.os.execvp")
    @patch("vergil_tooling.bin.vrg_vm.delete_vm")
    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.vm_age_days", return_value=1.0)
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_lima_path_refuses_before_touching_the_vm(
        self,
        _status: MagicMock,
        _age: MagicMock,
        mock_start: MagicMock,
        mock_delete: MagicMock,
        mock_exec: MagicMock,
        argv: list[str],
        command: str,
        config_file: Path,
    ) -> None:
        with (
            patch(
                "vergil_tooling.bin.vrg_vm._require_host_settings", return_value=False
            ) as mock_check,
            patch("vergil_tooling.bin.vrg_vm.copy_claude_config") as mock_copy,
        ):
            assert main([argv[0], "--config", str(config_file), *argv[1:]]) == 1
        mock_check.assert_called_once_with(command)
        mock_start.assert_not_called()
        mock_delete.assert_not_called()
        mock_copy.assert_not_called()
        mock_exec.assert_not_called()

    @pytest.mark.parametrize(("verb", "status"), [("create", ""), ("rebuild", "Running")])
    def test_cloud_build_refuses_before_destroying_or_building(
        self, verb: str, status: str, _cloud_repo: Path, tmp_path: Path
    ) -> None:
        with (
            _CloudPatches(tmp_path / "state", status=status) as m,
            patch(
                "vergil_tooling.bin.vrg_vm._require_host_settings", return_value=False
            ) as mock_check,
        ):
            assert main([verb, "lmf/cloud", "--config", str(_cloud_repo)]) == 1
        mock_check.assert_called_once_with(verb)
        m["fetch_modules"].assert_not_called()
        m["destroy_vm"].assert_not_called()
        m["apply_vm"].assert_not_called()
        m["copy_claude_config"].assert_not_called()

    def test_cloud_session_refuses_before_connecting(
        self, _cloud_repo: Path, tmp_path: Path
    ) -> None:
        with (
            _CloudPatches(tmp_path / "state") as m,
            patch(
                "vergil_tooling.bin.vrg_vm._require_host_settings", return_value=False
            ) as mock_check,
        ):
            assert main(["session", "lmf/cloud", "--config", str(_cloud_repo)]) == 1
        mock_check.assert_called_once_with("session")
        m["transport"].assert_not_called()
        m["copy_claude_config"].assert_not_called()

    def test_missing_host_file_is_named_with_the_command(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        monkeypatch.setenv("HOME", str(tmp_path))
        assert _require_host_settings("start") is False
        err = capsys.readouterr().err
        settings = tmp_path / ".claude" / "settings.json"
        assert f"{settings} is required" in err
        assert "vrg-vm start copies it into the VM" in err


class TestFromForge:
    """``--from-forge <ref>`` (epic vergil-project/.github#2172, task 7).

    On create, rebuild and update it names the forge ref the VM template, the module
    archive and the guest's dev install are read from; without it nothing changes.
    """

    @pytest.fixture(autouse=True)
    def _mock_update_plugins(self) -> Iterator[MagicMock | AsyncMock]:
        with patch("vergil_tooling.bin.vrg_vm.update_plugins") as m:
            yield m

    @pytest.mark.parametrize("command", ["create", "rebuild", "update"])
    def test_the_flag_is_accepted_by_the_vm_commands(
        self, command: str, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with pytest.raises(SystemExit) as exc:
            main([command, "--help"])
        assert exc.value.code == 0
        assert "--from-forge" in capsys.readouterr().out

    @patch("vergil_tooling.bin.vrg_vm.stop_vm")
    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.create_vm")
    @patch("vergil_tooling.bin.vrg_vm.fetch_template")
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="")
    def test_create_reads_the_template_and_installs_tooling_from_the_forge(
        self,
        _status: MagicMock,
        mock_fetch: MagicMock,
        _create: MagicMock,
        _start: MagicMock,
        _stop: MagicMock,
        config_file: Path,
        tmp_path: Path,
    ) -> None:
        template = tmp_path / "template.yaml"
        template.write_text("cpus: 4")
        mock_fetch.return_value = template
        with patch("vergil_tooling.bin.vrg_vm.install_tooling") as mock_install:
            assert main(["create", "--from-forge", "develop", "--config", str(config_file)]) == 0
        mock_fetch.assert_called_once_with("v2.0", from_forge="develop")
        mock_install.assert_called_once_with(ANY, "v2.0", from_forge="develop")

    @patch("vergil_tooling.bin.vrg_vm.stop_vm")
    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.create_vm")
    @patch("vergil_tooling.bin.vrg_vm.fetch_template")
    @patch("vergil_tooling.bin.vrg_vm.delete_vm")
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_rebuild_reads_the_template_and_installs_tooling_from_the_forge(
        self,
        _status: MagicMock,
        _delete: MagicMock,
        mock_fetch: MagicMock,
        _create: MagicMock,
        _start: MagicMock,
        _stop: MagicMock,
        config_file: Path,
        tmp_path: Path,
    ) -> None:
        template = tmp_path / "template.yaml"
        template.write_text("cpus: 4")
        mock_fetch.return_value = template
        with patch("vergil_tooling.bin.vrg_vm.install_tooling") as mock_install:
            assert main(["rebuild", "--from-forge", "develop", "--config", str(config_file)]) == 0
        mock_fetch.assert_called_once_with("v2.0", from_forge="develop")
        mock_install.assert_called_once_with(ANY, "v2.0", from_forge="develop")

    @patch("vergil_tooling.bin.vrg_vm.get_tooling_version", return_value=None)
    @patch("vergil_tooling.bin.vrg_vm.update_tooling")
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_update_installs_tooling_from_the_forge(
        self, _status: MagicMock, mock_update: MagicMock, _ver: MagicMock, config_file: Path
    ) -> None:
        assert main(["update", "--from-forge", "develop", "--config", str(config_file)]) == 0
        mock_update.assert_called_once_with(ANY, None, fallback_tag="v2.0", from_forge="develop")
        _assert_transport(mock_update, "vergil-agent")

    @patch("vergil_tooling.bin.vrg_vm.get_tooling_version", return_value=None)
    @patch("vergil_tooling.bin.vrg_vm.update_tooling")
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="Running")
    def test_update_from_the_forge_refuses_a_tag_too(
        self,
        _status: MagicMock,
        mock_update: MagicMock,
        _ver: MagicMock,
        config_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        args = ["update", "--from-forge", "develop", "--tag", "v2.1", "--config", str(config_file)]
        assert main(args) == 2
        assert "--tag" in capsys.readouterr().err
        mock_update.assert_not_called()

    @patch("vergil_tooling.bin.vrg_vm.list_vms")
    def test_update_all_refuses_from_forge_before_touching_any_vm(
        self, mock_list: MagicMock, config_file: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        args = ["update", "--all", "--from-forge", "develop", "--config", str(config_file)]
        assert main(args) == 2
        assert "--all" in capsys.readouterr().err
        mock_list.assert_not_called()

    @patch("vergil_tooling.bin.vrg_vm.update_tooling")
    def test_an_off_platform_box_cannot_update_from_the_forge(
        self, mock_update: MagicMock, capsys: pytest.CaptureFixture[str]
    ) -> None:
        target = MagicMock()
        args = argparse.Namespace(tag="", prune=False, from_forge="develop")
        assert _cmd_update_off_platform(target, args) == 1
        assert "cannot reach the forge" in capsys.readouterr().err
        mock_update.assert_not_called()

    def test_cloud_create_reads_the_module_archive_from_the_forge(
        self, _cloud_repo: Path, tmp_path: Path
    ) -> None:
        with _CloudPatches(tmp_path / "state") as m:
            result = main(
                [
                    "create",
                    "lmf/cloud",
                    "--from-forge",
                    "develop",
                    "--config",
                    str(_cloud_repo),
                    "--output-format",
                    "plain",
                ]
            )
        assert result == 0
        m["fetch_modules"].assert_called_once_with("v2.0", from_forge="develop")

    @patch("vergil_tooling.bin.vrg_vm.stop_vm")
    @patch("vergil_tooling.bin.vrg_vm.start_vm")
    @patch("vergil_tooling.bin.vrg_vm.create_vm")
    @patch("vergil_tooling.bin.vrg_vm.fetch_template")
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="")
    def test_without_the_flag_nothing_changes(
        self,
        _status: MagicMock,
        mock_fetch: MagicMock,
        _create: MagicMock,
        _start: MagicMock,
        _stop: MagicMock,
        config_file: Path,
        tmp_path: Path,
    ) -> None:
        template = tmp_path / "template.yaml"
        template.write_text("cpus: 4")
        mock_fetch.return_value = template
        with patch("vergil_tooling.bin.vrg_vm.install_tooling") as mock_install:
            assert main(["create", "--config", str(config_file)]) == 0
        mock_fetch.assert_called_once_with("v2.0")
        mock_install.assert_called_once_with(ANY, "v2.0")

    @pytest.mark.parametrize("ref", ["-x", "a b", "x:y"])
    @patch("vergil_tooling.bin.vrg_vm.vm_status", return_value="")
    def test_a_ref_that_is_not_a_ref_name_is_refused_before_anything_runs(
        self,
        _status: MagicMock,
        ref: str,
        config_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        with patch("vergil_tooling.bin.vrg_vm.fetch_template") as mock_fetch:
            assert main(["create", f"--from-forge={ref}", "--config", str(config_file)]) == 2
        assert "ref" in capsys.readouterr().err
        mock_fetch.assert_not_called()
