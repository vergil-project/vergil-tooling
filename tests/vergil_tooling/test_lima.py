from __future__ import annotations

import json
import signal
import subprocess
import threading
import urllib.error
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from vergil_tooling.lib.lima import (
    _limactl,
    _nested_virt_unsupported_reason,
    create_vm,
    delete_vm,
    edit_disk,
    fetch_template,
    list_vms,
    nested_virt_unsupported_reason,
    shell_pipe,
    shell_run,
    start_vm,
    stop_vm,
    vm_age_days,
    vm_disk_bytes,
    vm_status,
)


class TestLimactl:
    @patch("vergil_tooling.lib.lima.subprocess.run")
    def test_limactl_wrapper(self, mock_run: MagicMock) -> None:
        mock_run.return_value = subprocess.CompletedProcess([], 0, stdout="ok", stderr="")
        result = _limactl("list", "--json")
        mock_run.assert_called_once()
        assert result.stdout == "ok"
        args = mock_run.call_args[0][0]
        assert args == ["limactl", "list", "--json"]

    @patch("vergil_tooling.lib.lima.subprocess.run")
    def test_shell_run_constructs_command(self, mock_run: MagicMock) -> None:
        mock_run.return_value = subprocess.CompletedProcess([], 0, stdout="", stderr="")
        shell_run("vergil-agent", "echo", "hello", workdir="/projects")
        mock_run.assert_called_once()
        args = mock_run.call_args[0][0]
        assert args == [
            "limactl",
            "shell",
            "--workdir",
            "/projects",
            "vergil-agent",
            "--",
            "echo",
            "hello",
        ]

    @patch("vergil_tooling.lib.lima.subprocess.run")
    def test_shell_run_default_workdir(self, mock_run: MagicMock) -> None:
        mock_run.return_value = subprocess.CompletedProcess([], 0, stdout="", stderr="")
        shell_run("vergil-agent", "ls")
        args = mock_run.call_args[0][0]
        assert "--workdir" in args
        idx = args.index("--workdir")
        assert args[idx + 1] == "/tmp"  # noqa: S108

    @patch("vergil_tooling.lib.lima.subprocess.run")
    def test_shell_pipe_sends_input(self, mock_run: MagicMock) -> None:
        mock_run.return_value = subprocess.CompletedProcess([], 0, stdout="", stderr="")
        shell_pipe("vergil-agent", "cat > /tmp/out", "hello")
        mock_run.assert_called_once()
        assert mock_run.call_args[1]["input"] == "hello"
        args = mock_run.call_args[0][0]
        assert "bash" in args
        assert "-c" in args
        assert "cat > /tmp/out" in args

    @patch("vergil_tooling.lib.lima.subprocess.run")
    def test_limactl_prints_stderr_on_error(
        self, mock_run: MagicMock, capsys: pytest.CaptureFixture[str]
    ) -> None:
        err = subprocess.CalledProcessError(1, "limactl")
        err.stderr = "FATA[0000] instance not found\n"
        err.stdout = ""
        mock_run.side_effect = err
        with pytest.raises(subprocess.CalledProcessError):
            _limactl("start", "nonexistent")
        captured = capsys.readouterr()
        assert "instance not found" in captured.err

    @patch("vergil_tooling.lib.lima.subprocess.run")
    def test_shell_run_prints_stderr_on_error(
        self, mock_run: MagicMock, capsys: pytest.CaptureFixture[str]
    ) -> None:
        err = subprocess.CalledProcessError(1, "limactl shell")
        err.stderr = "command failed\n"
        err.stdout = ""
        mock_run.side_effect = err
        with pytest.raises(subprocess.CalledProcessError):
            shell_run("vergil-agent", "false")
        captured = capsys.readouterr()
        assert "command failed" in captured.err

    @patch("vergil_tooling.lib.lima.subprocess.run")
    def test_shell_pipe_prints_stderr_on_error(
        self, mock_run: MagicMock, capsys: pytest.CaptureFixture[str]
    ) -> None:
        err = subprocess.CalledProcessError(1, "limactl shell")
        err.stderr = "pipe error\n"
        err.stdout = ""
        mock_run.side_effect = err
        with pytest.raises(subprocess.CalledProcessError):
            shell_pipe("vergil-agent", "cat > /tmp/out", "data")
        captured = capsys.readouterr()
        assert "pipe error" in captured.err

    @patch("vergil_tooling.lib.lima.subprocess.run")
    def test_limactl_error_no_stderr(self, mock_run: MagicMock) -> None:
        err = subprocess.CalledProcessError(1, "limactl")
        err.stderr = ""
        err.stdout = ""
        mock_run.side_effect = err
        with pytest.raises(subprocess.CalledProcessError):
            _limactl("start", "nonexistent")

    @patch("vergil_tooling.lib.lima.subprocess.run")
    def test_shell_run_error_no_stderr(self, mock_run: MagicMock) -> None:
        err = subprocess.CalledProcessError(1, "limactl shell")
        err.stderr = ""
        err.stdout = ""
        mock_run.side_effect = err
        with pytest.raises(subprocess.CalledProcessError):
            shell_run("vergil-agent", "false")

    @patch("vergil_tooling.lib.lima.subprocess.run")
    def test_shell_pipe_error_no_stderr(self, mock_run: MagicMock) -> None:
        err = subprocess.CalledProcessError(1, "limactl shell")
        err.stderr = ""
        err.stdout = ""
        mock_run.side_effect = err
        with pytest.raises(subprocess.CalledProcessError):
            shell_pipe("vergil-agent", "cat > /tmp/out", "data")


class TestVmStatus:
    @patch("vergil_tooling.lib.lima._limactl")
    def test_returns_running(self, mock: MagicMock) -> None:
        mock.return_value = subprocess.CompletedProcess(
            [], 0, stdout=json.dumps({"name": "vergil-agent", "status": "Running"}) + "\n"
        )
        assert vm_status("vergil-agent") == "Running"

    @patch("vergil_tooling.lib.lima._limactl")
    def test_returns_empty_when_not_found(self, mock: MagicMock) -> None:
        mock.return_value = subprocess.CompletedProcess(
            [], 0, stdout=json.dumps({"name": "other-vm", "status": "Running"}) + "\n"
        )
        assert vm_status("vergil-agent") == ""

    @patch("vergil_tooling.lib.lima._limactl")
    def test_returns_empty_on_error(self, mock: MagicMock) -> None:
        mock.side_effect = subprocess.CalledProcessError(1, "limactl")
        assert vm_status("vergil-agent") == ""

    @patch("vergil_tooling.lib.lima._limactl")
    def test_multiple_vms(self, mock: MagicMock) -> None:
        lines = "\n".join(
            [
                json.dumps({"name": "default", "status": "Stopped"}),
                json.dumps({"name": "vergil-agent", "status": "Running"}),
            ]
        )
        mock.return_value = subprocess.CompletedProcess([], 0, stdout=lines + "\n")
        assert vm_status("vergil-agent") == "Running"
        assert vm_status("default") == "Stopped"


class TestListVms:
    @patch("vergil_tooling.lib.lima._limactl")
    def test_returns_vm_list(self, mock: MagicMock) -> None:
        lines = "\n".join(
            [
                json.dumps({"name": "default", "status": "Stopped"}),
                json.dumps({"name": "vergil-agent", "status": "Running"}),
            ]
        )
        mock.return_value = subprocess.CompletedProcess([], 0, stdout=lines + "\n")
        result = list_vms()
        assert len(result) == 2
        assert result[0] == {"name": "default", "status": "Stopped", "disk": ""}
        assert result[1] == {"name": "vergil-agent", "status": "Running", "disk": ""}

    @patch("vergil_tooling.lib.lima._limactl")
    def test_carries_the_disk_bytes_lima_reports(self, mock: MagicMock) -> None:
        # Lima's `limactl list --json` carries `disk` as an int64 byte count.
        lines = json.dumps({"name": "vergil-agent", "status": "Stopped", "disk": 53687091200})
        mock.return_value = subprocess.CompletedProcess([], 0, stdout=lines + "\n")
        assert list_vms() == [{"name": "vergil-agent", "status": "Stopped", "disk": "53687091200"}]

    @patch("vergil_tooling.lib.lima._limactl")
    def test_returns_empty_on_error(self, mock: MagicMock) -> None:
        mock.side_effect = subprocess.CalledProcessError(1, "limactl")
        assert list_vms() == []


class TestVmDiskBytes:
    @patch("vergil_tooling.lib.lima._limactl")
    def test_returns_the_instance_disk_bytes(self, mock: MagicMock) -> None:
        lines = "\n".join(
            [
                json.dumps({"name": "other", "status": "Running", "disk": 1}),
                json.dumps({"name": "vergil-agent", "status": "Stopped", "disk": 53687091200}),
            ]
        )
        mock.return_value = subprocess.CompletedProcess([], 0, stdout=lines + "\n")
        assert vm_disk_bytes("vergil-agent") == 53687091200
        mock.assert_called_once_with("list", "--json")

    @patch("vergil_tooling.lib.lima._limactl")
    def test_none_for_an_absent_instance_or_size(self, mock: MagicMock) -> None:
        lines = json.dumps({"name": "vergil-agent", "status": "Stopped"})
        mock.return_value = subprocess.CompletedProcess([], 0, stdout=lines + "\n")
        assert vm_disk_bytes("vergil-agent") is None
        assert vm_disk_bytes("missing") is None

    @patch("vergil_tooling.lib.lima._limactl")
    def test_a_failed_list_raises(self, mock: MagicMock) -> None:
        # Never read a limactl failure as "no disk" ahead of a resize.
        mock.side_effect = subprocess.CalledProcessError(1, "limactl")
        with pytest.raises(subprocess.CalledProcessError):
            vm_disk_bytes("vergil-agent")


class TestEditDisk:
    @patch("vergil_tooling.lib.lima._limactl")
    def test_runs_limactl_edit_disk_without_a_tty(self, mock: MagicMock) -> None:
        edit_disk("vergil-agent", 200)
        mock.assert_called_once_with("edit", "--tty=false", "--disk=200", "vergil-agent")


class TestFetchTemplate:
    @patch("vergil_tooling.lib.lima.urllib.request.urlopen")
    def test_downloads_and_writes_tempfile(self, mock_urlopen: MagicMock) -> None:
        mock_resp = MagicMock()
        mock_resp.read.return_value = b"cpus: 4\nmemory: 2GiB\n"
        mock_resp.__enter__ = lambda s: s
        mock_resp.__exit__ = MagicMock(return_value=False)
        mock_urlopen.return_value = mock_resp

        result = fetch_template("v2.0")
        assert result.exists()
        assert result.read_text() == "cpus: 4\nmemory: 2GiB\n"
        assert result.suffix == ".yaml"
        result.unlink()

        url = mock_urlopen.call_args[0][0]
        assert "v2.0" in url
        assert "vergil-vm" in url

    @patch("vergil_tooling.lib.lima.urllib.request.urlopen")
    def test_exits_on_network_error(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.side_effect = urllib.error.URLError("network error")
        with pytest.raises(SystemExit):
            fetch_template("v2.0")

    def test_rejects_invalid_tag(self) -> None:
        with pytest.raises(SystemExit):
            fetch_template("../../etc/passwd")

    def test_rejects_arbitrary_string(self) -> None:
        with pytest.raises(SystemExit):
            fetch_template("main")

    @patch("vergil_tooling.lib.lima.urllib.request.urlopen")
    def test_accepts_patch_version(self, mock_urlopen: MagicMock) -> None:
        mock_resp = MagicMock()
        mock_resp.read.return_value = b"cpus: 4\n"
        mock_resp.__enter__ = lambda s: s
        mock_resp.__exit__ = MagicMock(return_value=False)
        mock_urlopen.return_value = mock_resp

        result = fetch_template("v2.0.1")
        assert result.exists()
        result.unlink()


class TestCreateVm:
    @patch("vergil_tooling.lib.lima.Path.home")
    @patch("vergil_tooling.lib.lima._limactl")
    def test_constructs_create_command(
        self, mock: MagicMock, mock_home: MagicMock, tmp_path: Path
    ) -> None:
        mock_home.return_value = tmp_path
        tpl = Path("/tmp/template.yaml")  # noqa: S108
        create_vm("vergil-agent", tpl, "/home/user/projects")
        mock.assert_called_once()
        args = mock.call_args[0]
        assert args[0] == "create"
        assert "--name=vergil-agent" in args
        assert "--tty=false" in args
        assert str(tpl) in args
        location_arg = [a for a in args if ".mounts[0].location" in a]
        assert len(location_arg) == 1
        assert "/home/user/projects" in location_arg[0]
        mount_point_arg = [a for a in args if ".mounts[0].mountPoint" in a]
        assert len(mount_point_arg) == 1
        assert "/home/user/projects" in mount_point_arg[0]

    @patch("vergil_tooling.lib.lima.Path.home")
    @patch("vergil_tooling.lib.lima._limactl")
    def test_adds_claude_submounts(
        self, mock: MagicMock, mock_home: MagicMock, tmp_path: Path
    ) -> None:
        mock_home.return_value = tmp_path
        tpl = Path("/tmp/template.yaml")  # noqa: S108
        create_vm("vergil-agent", tpl, "/home/user/projects")
        args = mock.call_args[0]
        claude_projects = str(tmp_path / ".claude" / "projects")
        claude_skills = str(tmp_path / ".claude" / "skills")
        assert f'--set=.mounts[1].location = "{claude_projects}"' in args
        assert f'--set=.mounts[1].mountPoint = "{claude_projects}"' in args
        assert "--set=.mounts[1].writable = true" in args
        assert f'--set=.mounts[2].location = "{claude_skills}"' in args
        assert f'--set=.mounts[2].mountPoint = "{claude_skills}"' in args
        assert "--set=.mounts[2].writable = false" in args
        # The vestigial sessions mount (mounts[3]) is removed; sessions stays VM-local.
        assert not any(".mounts[3]" in a for a in args)

    @patch("vergil_tooling.lib.lima.Path.home")
    @patch("vergil_tooling.lib.lima._limactl")
    def test_creates_host_claude_dirs(
        self, _mock: MagicMock, mock_home: MagicMock, tmp_path: Path
    ) -> None:
        mock_home.return_value = tmp_path
        tpl = Path("/tmp/template.yaml")  # noqa: S108
        create_vm("vergil-agent", tpl, "/home/user/projects")
        assert (tmp_path / ".claude" / "projects").is_dir()
        assert (tmp_path / ".claude" / "skills").is_dir()
        # create_vm no longer backs a sessions mount, so it must not create the dir.
        assert not (tmp_path / ".claude" / "sessions").is_dir()

    @patch("vergil_tooling.lib.lima.Path.home")
    @patch("vergil_tooling.lib.lima._limactl")
    def test_passes_cpu_override(
        self, mock: MagicMock, mock_home: MagicMock, tmp_path: Path
    ) -> None:
        mock_home.return_value = tmp_path
        tpl = Path("/tmp/template.yaml")  # noqa: S108
        create_vm("vergil-agent", tpl, "/home/user/projects", cpus=12)
        args = mock.call_args[0]
        cpu_args = [a for a in args if "cpus" in a]
        assert len(cpu_args) == 1
        assert cpu_args[0] == "--set=.cpus = 12"

    @patch("vergil_tooling.lib.lima.Path.home")
    @patch("vergil_tooling.lib.lima._limactl")
    def test_passes_memory_override(
        self, mock: MagicMock, mock_home: MagicMock, tmp_path: Path
    ) -> None:
        mock_home.return_value = tmp_path
        tpl = Path("/tmp/template.yaml")  # noqa: S108
        create_vm("vergil-agent", tpl, "/home/user/projects", memory="32GiB")
        args = mock.call_args[0]
        mem_args = [a for a in args if ".memory" in a]
        assert len(mem_args) == 1
        assert mem_args[0] == '--set=.memory = "32GiB"'

    @patch("vergil_tooling.lib.lima.Path.home")
    @patch("vergil_tooling.lib.lima._limactl")
    def test_passes_disk_override(
        self, mock: MagicMock, mock_home: MagicMock, tmp_path: Path
    ) -> None:
        mock_home.return_value = tmp_path
        tpl = Path("/tmp/template.yaml")  # noqa: S108
        create_vm("vergil-agent", tpl, "/home/user/projects", disk="100GiB")
        args = mock.call_args[0]
        disk_args = [a for a in args if ".disk" in a]
        assert len(disk_args) == 1
        assert disk_args[0] == '--set=.disk = "100GiB"'

    @patch("vergil_tooling.lib.lima.Path.home")
    @patch("vergil_tooling.lib.lima._limactl")
    def test_omits_none_overrides(
        self, mock: MagicMock, mock_home: MagicMock, tmp_path: Path
    ) -> None:
        mock_home.return_value = tmp_path
        tpl = Path("/tmp/template.yaml")  # noqa: S108
        create_vm("vergil-agent", tpl, "/home/user/projects")
        args = mock.call_args[0]
        assert not any(".cpus" in a for a in args)
        assert not any(".memory" in a for a in args)
        assert not any(".disk" in a for a in args)

    @patch("vergil_tooling.lib.lima.Path.home")
    @patch("vergil_tooling.lib.lima._limactl")
    def test_passes_all_overrides(
        self, mock: MagicMock, mock_home: MagicMock, tmp_path: Path
    ) -> None:
        mock_home.return_value = tmp_path
        tpl = Path("/tmp/template.yaml")  # noqa: S108
        create_vm(
            "vergil-agent",
            tpl,
            "/home/user/projects",
            cpus=8,
            memory="24GiB",
            disk="100GiB",
        )
        args = mock.call_args[0]
        assert "--set=.cpus = 8" in args
        assert '--set=.memory = "24GiB"' in args
        assert '--set=.disk = "100GiB"' in args
        assert str(tpl) == args[-1]

    @patch("vergil_tooling.lib.lima.Path.home")
    @patch("vergil_tooling.lib.lima._limactl")
    def test_nested_sets_both_lima_halves(
        self, mock: MagicMock, mock_home: MagicMock, tmp_path: Path
    ) -> None:
        mock_home.return_value = tmp_path
        tpl = Path("/tmp/template.yaml")  # noqa: S108
        create_vm("vergil-agent", tpl, "/home/user/projects", nested=True)
        args = mock.call_args[0]
        assert "--set=.nestedVirtualization = true" in args
        assert '--set=.param.NESTED_VIRT = "true"' in args

    @patch("vergil_tooling.lib.lima.Path.home")
    @patch("vergil_tooling.lib.lima._limactl")
    def test_no_nested_flags_by_default(
        self, mock: MagicMock, mock_home: MagicMock, tmp_path: Path
    ) -> None:
        mock_home.return_value = tmp_path
        tpl = Path("/tmp/template.yaml")  # noqa: S108
        create_vm("vergil-agent", tpl, "/home/user/projects")
        args = mock.call_args[0]
        assert not any("nestedVirtualization" in a for a in args)
        assert not any("NESTED_VIRT" in a for a in args)


class TestNestedVirtSupport:
    """Host-support preflight for nested virtualization (macOS 15+, M3+)."""

    def test_non_darwin_host_unsupported(self) -> None:
        reason = _nested_virt_unsupported_reason("Linux", "", "")
        assert reason is not None
        assert "macOS 15" in reason
        assert "Linux" in reason

    def test_old_macos_unsupported(self) -> None:
        reason = _nested_virt_unsupported_reason("Darwin", "14.7.1", "Apple M3 Pro")
        assert reason is not None
        assert "14.7.1" in reason

    def test_pre_m3_chip_unsupported(self) -> None:
        reason = _nested_virt_unsupported_reason("Darwin", "15.2", "Apple M2 Max")
        assert reason is not None
        assert "Apple M2 Max" in reason

    def test_unknown_cpu_brand_unsupported(self) -> None:
        reason = _nested_virt_unsupported_reason("Darwin", "15.2", "")
        assert reason is not None

    def test_intel_mac_unsupported(self) -> None:
        reason = _nested_virt_unsupported_reason(
            "Darwin", "15.2", "Intel(R) Core(TM) i9-9980HK CPU @ 2.40GHz"
        )
        assert reason is not None

    def test_m3_on_macos_15_supported(self) -> None:
        assert _nested_virt_unsupported_reason("Darwin", "15.2", "Apple M3 Pro") is None

    def test_m4_on_macos_26_supported(self) -> None:
        assert _nested_virt_unsupported_reason("Darwin", "26.0", "Apple M4") is None

    @patch("vergil_tooling.lib.lima.subprocess.run")
    @patch("vergil_tooling.lib.lima.platform.mac_ver", return_value=("15.2", ("", "", ""), ""))
    @patch("vergil_tooling.lib.lima.platform.system", return_value="Darwin")
    def test_wrapper_gathers_host_facts(
        self, _system: MagicMock, _ver: MagicMock, mock_run: MagicMock
    ) -> None:
        mock_run.return_value = MagicMock(returncode=0, stdout="Apple M3 Pro\n")
        assert nested_virt_unsupported_reason() is None
        assert mock_run.call_args.args[0] == ["sysctl", "-n", "machdep.cpu.brand_string"]

    @patch("vergil_tooling.lib.lima.subprocess.run")
    @patch("vergil_tooling.lib.lima.platform.mac_ver", return_value=("15.2", ("", "", ""), ""))
    @patch("vergil_tooling.lib.lima.platform.system", return_value="Darwin")
    def test_wrapper_sysctl_failure_is_unsupported(
        self, _system: MagicMock, _ver: MagicMock, mock_run: MagicMock
    ) -> None:
        # No silent failures: an unreadable CPU brand aborts rather than guessing.
        mock_run.return_value = MagicMock(returncode=1, stdout="")
        assert nested_virt_unsupported_reason() is not None

    @patch("vergil_tooling.lib.lima.platform.system", return_value="Linux")
    def test_wrapper_non_darwin_short_circuits(self, _system: MagicMock) -> None:
        assert nested_virt_unsupported_reason() is not None


class TestStartStopVm:
    @patch("vergil_tooling.lib.lima._limactl_stream")
    @patch("vergil_tooling.lib.lima.vm_status", return_value="Stopped")
    def test_start_streams_limactl_with_default_timeout(
        self, _status: MagicMock, mock: MagicMock
    ) -> None:
        start_vm("vergil-agent")
        mock.assert_called_once_with("start", "--timeout=30m", "vergil-agent")

    @patch("vergil_tooling.lib.lima._limactl_stream")
    @patch("vergil_tooling.lib.lima.vm_status", return_value="Stopped")
    def test_start_passes_custom_timeout(self, _status: MagicMock, mock: MagicMock) -> None:
        start_vm("vergil-agent", timeout="1h")
        mock.assert_called_once_with("start", "--timeout=1h", "vergil-agent")

    @patch("vergil_tooling.lib.lima._limactl_stream")
    @patch("vergil_tooling.lib.lima.vm_status", return_value="Running")
    def test_start_skips_if_running(self, _status: MagicMock, mock: MagicMock) -> None:
        start_vm("vergil-agent")
        mock.assert_not_called()

    @patch("vergil_tooling.lib.lima._limactl_stream", side_effect=RuntimeError("boom"))
    @patch("vergil_tooling.lib.lima.vm_status", return_value="Stopped")
    def test_start_stops_monitor_on_failure(self, _status: MagicMock, mock: MagicMock) -> None:
        # The monitor thread must be stopped and joined even when limactl fails.
        with pytest.raises(RuntimeError, match="boom"):
            start_vm("vergil-agent")
        mock.assert_called_once()

    @patch("vergil_tooling.lib.lima.shell_run")
    @patch("vergil_tooling.lib.lima._limactl")
    @patch("vergil_tooling.lib.lima.vm_status", return_value="Running")
    def test_stop_calls_limactl(
        self, _status: MagicMock, mock: MagicMock, _mock_shell: MagicMock
    ) -> None:
        stop_vm("vergil-agent")
        mock.assert_called_once_with("stop", "vergil-agent")

    @patch("vergil_tooling.lib.lima._limactl")
    @patch("vergil_tooling.lib.lima.vm_status", return_value="Stopped")
    def test_stop_skips_if_stopped(self, _status: MagicMock, mock: MagicMock) -> None:
        stop_vm("vergil-agent")
        mock.assert_not_called()

    @patch("vergil_tooling.lib.lima.shell_run")
    @patch("vergil_tooling.lib.lima._limactl")
    @patch("vergil_tooling.lib.lima.vm_status", return_value="Running")
    def test_stop_syncs_guest_before_stopping(
        self, _status: MagicMock, mock_limactl: MagicMock, mock_shell: MagicMock
    ) -> None:
        # Flush the guest page cache before the VM stops so the just-written uv
        # cache/receipt are not truncated by a non-synced shutdown.
        manager = MagicMock()
        manager.attach_mock(mock_shell, "shell_run")
        manager.attach_mock(mock_limactl, "limactl")
        stop_vm("vergil-agent")
        mock_shell.assert_called_once_with("vergil-agent", "sync")
        mock_limactl.assert_called_once_with("stop", "vergil-agent")
        assert [c[0] for c in manager.mock_calls] == ["shell_run", "limactl"]

    @patch(
        "vergil_tooling.lib.lima.shell_run",
        side_effect=subprocess.CalledProcessError(1, "sync"),
    )
    @patch("vergil_tooling.lib.lima._limactl")
    @patch("vergil_tooling.lib.lima.vm_status", return_value="Running")
    def test_stop_proceeds_when_sync_fails(
        self, _status: MagicMock, mock_limactl: MagicMock, _mock_shell: MagicMock
    ) -> None:
        # The sync is best-effort: a failed flush must never block the stop.
        stop_vm("vergil-agent")
        mock_limactl.assert_called_once_with("stop", "vergil-agent")

    @patch("vergil_tooling.lib.lima.shell_run")
    @patch("vergil_tooling.lib.lima._limactl")
    @patch("vergil_tooling.lib.lima.vm_status", return_value="Stopped")
    def test_stop_skips_sync_if_stopped(
        self, _status: MagicMock, mock_limactl: MagicMock, mock_shell: MagicMock
    ) -> None:
        stop_vm("vergil-agent")
        mock_shell.assert_not_called()
        mock_limactl.assert_not_called()


class TestDeleteVm:
    @patch("vergil_tooling.lib.lima._limactl")
    def test_force_deletes(self, mock: MagicMock) -> None:
        delete_vm("vergil-agent")
        mock.assert_called_once_with("delete", "--force", "vergil-agent")


class TestVmAgeDays:
    @patch("vergil_tooling.lib.lima._limactl")
    def test_returns_age_in_days(self, mock: MagicMock, tmp_path: Path) -> None:
        vm_dir = tmp_path / "vergil-agent"
        vm_dir.mkdir()

        mock.return_value = subprocess.CompletedProcess(
            [], 0, stdout=json.dumps({"name": "vergil-agent", "dir": str(vm_dir)}) + "\n"
        )

        age = vm_age_days("vergil-agent")
        assert age is not None
        assert age >= 0

    @patch("vergil_tooling.lib.lima._limactl")
    def test_returns_none_when_vm_not_found(self, mock: MagicMock) -> None:
        mock.return_value = subprocess.CompletedProcess(
            [],
            0,
            stdout=json.dumps({"name": "other-vm", "dir": "/tmp/other"}) + "\n",  # noqa: S108
        )
        assert vm_age_days("vergil-agent") is None

    @patch("vergil_tooling.lib.lima._limactl")
    def test_returns_none_on_error(self, mock: MagicMock) -> None:
        mock.side_effect = subprocess.CalledProcessError(1, "limactl")
        assert vm_age_days("vergil-agent") is None

    @patch("vergil_tooling.lib.lima._limactl")
    def test_returns_none_when_dir_empty(self, mock: MagicMock) -> None:
        mock.return_value = subprocess.CompletedProcess(
            [], 0, stdout=json.dumps({"name": "vergil-agent", "dir": ""}) + "\n"
        )
        assert vm_age_days("vergil-agent") is None

    @patch("vergil_tooling.lib.lima._limactl")
    def test_returns_none_when_dir_not_exists(self, mock: MagicMock) -> None:
        mock.return_value = subprocess.CompletedProcess(
            [],
            0,
            stdout=json.dumps({"name": "vergil-agent", "dir": "/nonexistent/path"}) + "\n",
        )
        assert vm_age_days("vergil-agent") is None


class TestCreateVmProfileParams:
    @patch("vergil_tooling.lib.lima.Path.home")
    @patch("vergil_tooling.lib.lima._limactl")
    def test_profile_params_passed_via_set(
        self, mock_limactl: MagicMock, mock_home: MagicMock, tmp_path: Path
    ) -> None:
        mock_home.return_value = tmp_path
        template = tmp_path / "agent.yaml"
        template.write_text("dummy", encoding="utf-8")
        create_vm(
            "vergil-user.org.repo",
            template,
            "/projects",
            cpus=12,
            memory="64GiB",
            disk="300GiB",
            packages=["qemu-system-x86", "libvirt-clients"],
            apt_repos=[
                {
                    "name": "hashicorp",
                    "key_url": "https://apt.releases.hashicorp.com/gpg",
                    "uri": "https://apt.releases.hashicorp.com",
                    "suite": "noble",
                    "components": "main",
                }
            ],
            vagrant_plugins=["vagrant-libvirt"],
            port_forwards=["3000|10.50.0.2:3000", "8080|10.50.0.2:8080"],
            fingerprint="abc123",
        )
        args = mock_limactl.call_args[0]
        assert '--set=.param.EXTRA_PACKAGES = "qemu-system-x86 libvirt-clients"' in args
        assert (
            '--set=.param.APT_REPOS = "hashicorp|https://apt.releases.hashicorp.com/gpg|'
            'https://apt.releases.hashicorp.com|noble|main"' in args
        )
        assert '--set=.param.VAGRANT_PLUGINS = "vagrant-libvirt"' in args
        # records joined by ";" to match the template's IFS=';' parser
        assert '--set=.param.PORT_FORWARDS = "3000|10.50.0.2:3000;8080|10.50.0.2:8080"' in args
        assert '--set=.param.SPEC_FINGERPRINT = "abc123"' in args
        assert "--set=.cpus = 12" in args
        assert "create" in args

    @patch("vergil_tooling.lib.lima.Path.home")
    @patch("vergil_tooling.lib.lima._limactl")
    def test_base_create_adds_no_profile_params(
        self, mock_limactl: MagicMock, mock_home: MagicMock, tmp_path: Path
    ) -> None:
        mock_home.return_value = tmp_path
        template = tmp_path / "agent.yaml"
        template.write_text("dummy", encoding="utf-8")
        create_vm("vergil-user", template, "/projects")
        args = mock_limactl.call_args[0]
        assert not any("param.EXTRA_PACKAGES" in a for a in args)
        assert not any("param.APT_REPOS" in a for a in args)
        assert not any("param.VAGRANT_PLUGINS" in a for a in args)
        assert not any("param.PORT_FORWARDS" in a for a in args)
        assert not any("param.SPEC_FINGERPRINT" in a for a in args)


_IGNORE_ALL = {
    "guestIP": "0.0.0.0",  # noqa: S104 - the rule's value, not a bind
    "guestIPMustBeZero": False,
    "proto": "any",
    "guestPortRange": [1, 65535],
    "ignore": True,
}


class TestForgeNetworkAndPortForwards:
    """Epic vergil-project/.github#1996, task 7: the shared network and the forward guard."""

    @pytest.fixture()
    def home(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        (tmp_path / ".config" / "vergil").mkdir(parents=True)
        return tmp_path

    @staticmethod
    def _create(
        tmp_path: Path, *, forge_network: bool = False, port_forwards: list[str] | None = None
    ) -> tuple[str, ...]:
        template = tmp_path / "agent.yaml"
        template.write_text("dummy", encoding="utf-8")
        with patch("vergil_tooling.lib.lima._limactl") as mock:
            create_vm(
                "vergil-user",
                template,
                "/projects",
                forge_network=forge_network,
                port_forwards=port_forwards,
            )
        argv: tuple[str, ...] = mock.call_args[0]
        return argv

    @staticmethod
    def _rules(args: tuple[str, ...]) -> list[dict[str, object]]:
        (arg,) = [a for a in args if a.startswith("--set=.portForwards = ")]
        rules: list[dict[str, object]] = json.loads(arg.removeprefix("--set=.portForwards = "))
        return rules

    def test_network_only_for_forge_identity(self, home: Path) -> None:
        forge = self._create(home, forge_network=True)
        assert '--set=.networks = [{"lima": "user-v2"}]' in forge
        assert not any("bridged" in a for a in forge)

        plain = self._create(home)
        assert not any(".networks" in a for a in plain)
        assert not any("bridged" in a for a in plain)

    @pytest.mark.parametrize("forge_network", [True, False])
    @pytest.mark.parametrize("forwards", [None, ["3000|10.50.0.2:3000", "9443|10.50.0.2:9443"]])
    def test_forge_port_never_forwarded(
        self, home: Path, forge_network: bool, forwards: list[str] | None
    ) -> None:
        rules = self._rules(self._create(home, forge_network=forge_network, port_forwards=forwards))

        assert rules[-1] == _IGNORE_ALL
        assert all(not r.get("ignore") for r in rules[:-1])
        assert all(r["guestPort"] != 3300 and r["hostPort"] != 3300 for r in rules[:-1])

    def test_forge_port_follows_the_recorded_origin(self, home: Path) -> None:
        (home / ".config" / "vergil" / "services-forge-origin").write_text(
            "http://forge.home.arpa:3443/\n"
        )
        # 3300 is no longer the forge's port, so it is an ordinary repository forward.
        rules = self._rules(self._create(home, port_forwards=["3300|10.50.0.2:3300"]))
        assert rules[0] == {"guestPort": 3300, "hostPort": 3300}

        with pytest.raises(SystemExit) as exc:
            self._create(home, port_forwards=["3443|10.50.0.2:3443"])
        assert exc.value.code == 1

    def test_repo_port_forwards_precede_ignore_all(self, home: Path) -> None:
        rules = self._rules(
            self._create(home, port_forwards=["9443|10.50.0.2:9443", "3000|10.50.0.2:3000"])
        )

        assert rules == [
            {"guestPort": 9443, "hostPort": 9443},
            {"guestPort": 3000, "hostPort": 3000},
            _IGNORE_ALL,
        ]

    def test_repo_port_forward_on_forge_port_refused(
        self, home: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        template = home / "agent.yaml"
        template.write_text("dummy", encoding="utf-8")
        with patch("vergil_tooling.lib.lima._limactl") as mock, pytest.raises(SystemExit) as exc:
            create_vm(
                "vergil-user",
                template,
                "/projects",
                port_forwards=["3000|10.50.0.2:3000", "3300|10.50.0.2:3300"],
            )

        assert exc.value.code == 1
        assert "3300" in capsys.readouterr().err
        mock.assert_not_called()


class TestLimactlStream:
    @patch("vergil_tooling.lib.lima.progress")
    def test_delegates_to_progress_run(self, m_progress: MagicMock) -> None:
        from vergil_tooling.lib.lima import _limactl_stream

        _limactl_stream("start", "--timeout=30m", "vergil-agent")
        m_progress.run.assert_called_once_with(
            ("limactl", "start", "--timeout=30m", "vergil-agent")
        )


class TestParseDurationSecs:
    def test_minutes(self) -> None:
        from vergil_tooling.lib.lima import _parse_duration_secs

        assert _parse_duration_secs("30m") == 1800

    def test_compound(self) -> None:
        from vergil_tooling.lib.lima import _parse_duration_secs

        assert _parse_duration_secs("1h30m") == 5400

    def test_seconds(self) -> None:
        from vergil_tooling.lib.lima import _parse_duration_secs

        assert _parse_duration_secs("90s") == 90

    def test_invalid(self) -> None:
        from vergil_tooling.lib.lima import _parse_duration_secs

        assert _parse_duration_secs("soon") is None

    def test_empty(self) -> None:
        from vergil_tooling.lib.lima import _parse_duration_secs

        assert _parse_duration_secs("") is None

    def test_trailing_garbage(self) -> None:
        from vergil_tooling.lib.lima import _parse_duration_secs

        assert _parse_duration_secs("30mxx") is None


class TestDrainSerialLogs:
    def test_emits_new_complete_lines(self, tmp_path: Path) -> None:
        from vergil_tooling.lib.lima import _drain_serial_logs

        (tmp_path / "serial.log").write_bytes(b"boot one\nboot two\npartial")
        offsets: dict[Path, int] = {}
        with patch("vergil_tooling.lib.lima.progress.emit") as m_emit:
            _drain_serial_logs(tmp_path, offsets)
        assert [c.args[0] for c in m_emit.call_args_list] == [
            "[guest] boot one",
            "[guest] boot two",
        ]
        # partial line held back; offset stops at the last newline
        assert offsets[tmp_path / "serial.log"] == len(b"boot one\nboot two\n")

    def test_second_drain_emits_only_appended(self, tmp_path: Path) -> None:
        from vergil_tooling.lib.lima import _drain_serial_logs

        log = tmp_path / "serial.log"
        log.write_bytes(b"first\n")
        offsets: dict[Path, int] = {}
        with patch("vergil_tooling.lib.lima.progress.emit") as m_emit:
            _drain_serial_logs(tmp_path, offsets)
            log.write_bytes(b"first\nsecond\n")
            _drain_serial_logs(tmp_path, offsets)
        assert [c.args[0] for c in m_emit.call_args_list] == [
            "[guest] first",
            "[guest] second",
        ]

    def test_no_complete_line_is_silent(self, tmp_path: Path) -> None:
        from vergil_tooling.lib.lima import _drain_serial_logs

        (tmp_path / "serial.log").write_bytes(b"no newline yet")
        with patch("vergil_tooling.lib.lima.progress.emit") as m_emit:
            _drain_serial_logs(tmp_path, {})
        m_emit.assert_not_called()

    def test_missing_dir_is_noop(self, tmp_path: Path) -> None:
        from vergil_tooling.lib.lima import _drain_serial_logs

        with patch("vergil_tooling.lib.lima.progress.emit") as m_emit:
            _drain_serial_logs(tmp_path / "absent", {})
        m_emit.assert_not_called()

    def test_unreadable_file_is_skipped(self, tmp_path: Path) -> None:
        from vergil_tooling.lib.lima import _drain_serial_logs

        (tmp_path / "serial.log").write_bytes(b"line\n")
        with (
            patch("vergil_tooling.lib.lima.progress.emit") as m_emit,
            patch.object(Path, "open", side_effect=OSError),
        ):
            _drain_serial_logs(tmp_path, {})
        m_emit.assert_not_called()

    def test_blank_lines_not_emitted(self, tmp_path: Path) -> None:
        from vergil_tooling.lib.lima import _drain_serial_logs

        (tmp_path / "serial.log").write_bytes(b"\r\n\nreal line\r\n")
        with patch("vergil_tooling.lib.lima.progress.emit") as m_emit:
            _drain_serial_logs(tmp_path, {})
        assert [c.args[0] for c in m_emit.call_args_list] == ["[guest] real line"]


class TestHeartbeat:
    def test_with_budget(self) -> None:
        from vergil_tooling.lib.lima import _heartbeat

        line = _heartbeat(125.0, "30m", 1800.0)
        assert line == "[elapsed] 2m05s of 30m timeout budget"

    def test_without_budget(self) -> None:
        from vergil_tooling.lib.lima import _heartbeat

        assert _heartbeat(3.0, "soon", None) == "[elapsed] 3.0s"


class _PollsThenStop:
    """Stop event stand-in: ``wait`` reports "keep going" for *polls* calls, then stops."""

    def __init__(self, polls: int) -> None:
        self._remaining = polls

    def wait(self, _timeout: float) -> bool:
        if self._remaining == 0:
            return True
        self._remaining -= 1
        return False


def _run_monitor_polls(
    serial_dir: Path, monotonic_values: list[float], polls: int, heartbeat_secs: float
) -> list[str]:
    """Run _provision_monitor synchronously on a fake clock; return the emitted lines.

    ``monotonic_values[0]`` is the start time and each later value is the clock
    read on one poll, so the loop's heartbeat decision is fixed by the test.
    """
    from typing import cast

    from vergil_tooling.lib.lima import _provision_monitor

    # _provision_monitor blocks SIGTERM and SIGHUP on the thread it runs on;
    # here that is the main thread, so put its signal mask back afterwards.
    has_mask = hasattr(signal, "pthread_sigmask")
    mask_before = signal.pthread_sigmask(signal.SIG_BLOCK, set()) if has_mask else set()
    try:
        with (
            patch("vergil_tooling.lib.lima.progress.emit") as m_emit,
            patch("vergil_tooling.lib.lima.time") as m_time,
        ):
            m_time.monotonic.side_effect = monotonic_values
            _provision_monitor(
                serial_dir,
                "30m",
                cast("threading.Event", _PollsThenStop(polls)),
                poll_secs=0.01,
                heartbeat_secs=heartbeat_secs,
            )
    finally:
        if has_mask:
            signal.pthread_sigmask(signal.SIG_SETMASK, mask_before)
    return [c.args[0] for c in m_emit.call_args_list]


class TestProvisionMonitor:
    def test_poll_below_interval_emits_no_heartbeat(self, tmp_path: Path) -> None:
        (tmp_path / "serial.log").write_bytes(b"boot line\n")
        # start at 0.0; one poll at 0.01s, under the 0.03s heartbeat interval
        emitted = _run_monitor_polls(tmp_path, [0.0, 0.01], polls=1, heartbeat_secs=0.03)
        assert emitted == ["[guest] boot line"]

    def test_poll_at_interval_emits_heartbeat_and_advances_it(self, tmp_path: Path) -> None:
        (tmp_path / "serial.log").write_bytes(b"boot line\n")
        # poll 1 at 0.01s: below the interval, no beat.
        # poll 2 at 0.05s: beats, and the next beat moves to 0.05 + 0.03 = 0.08s.
        # poll 3 at 0.06s: within the new interval, so no second beat.
        emitted = _run_monitor_polls(
            tmp_path, [0.0, 0.01, 0.05, 0.06], polls=3, heartbeat_secs=0.03
        )
        assert "[guest] boot line" in emitted
        beats = [e for e in emitted if e.startswith("[elapsed]")]
        assert len(beats) == 1
        assert beats[0].endswith("of 30m timeout budget")

    def test_stop_preset_drains_once_and_exits(self, tmp_path: Path) -> None:
        import threading

        from vergil_tooling.lib.lima import _provision_monitor

        (tmp_path / "serial.log").write_bytes(b"final line\n")
        stop = threading.Event()
        stop.set()
        # _provision_monitor blocks SIGTERM and SIGHUP on the thread it runs on;
        # here that is the main thread, so put its signal mask back afterwards.
        has_mask = hasattr(signal, "pthread_sigmask")
        mask_before = signal.pthread_sigmask(signal.SIG_BLOCK, set()) if has_mask else set()
        try:
            with patch("vergil_tooling.lib.lima.progress.emit") as m_emit:
                _provision_monitor(tmp_path, "30m", stop, poll_secs=0.01, heartbeat_secs=0.03)
        finally:
            if has_mask:
                signal.pthread_sigmask(signal.SIG_SETMASK, mask_before)
        assert [c.args[0] for c in m_emit.call_args_list] == ["[guest] final line"]


@pytest.mark.skipif(not hasattr(signal, "pthread_sigmask"), reason="needs pthread_sigmask")
def test_provision_monitor_thread_blocks_the_stop_signals(tmp_path: Path) -> None:
    from vergil_tooling.lib import lima

    # The final drain runs on the monitor thread, so the mask read there is the
    # one that thread has for its whole life.
    masks: list[frozenset[int]] = []

    def record(*_args: object) -> None:
        masks.append(frozenset(signal.pthread_sigmask(signal.SIG_BLOCK, set())))

    stop = threading.Event()
    stop.set()
    mask_before = signal.pthread_sigmask(signal.SIG_BLOCK, set())
    with patch.object(lima, "_drain_serial_logs", side_effect=record):
        thread = threading.Thread(target=lima._provision_monitor, args=(tmp_path, "30m", stop))
        thread.start()
        thread.join()
    assert masks
    for mask in masks:
        assert {int(signal.SIGTERM), int(signal.SIGHUP)} <= mask
    # The calling thread's own mask is not changed by the monitor thread.
    assert signal.pthread_sigmask(signal.SIG_BLOCK, set()) == mask_before
