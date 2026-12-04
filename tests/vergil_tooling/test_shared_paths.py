from __future__ import annotations

import textwrap
from typing import TYPE_CHECKING

import pytest

from vergil_tooling.lib.shared_paths import (
    SharedPaths,
    SharedPathsError,
    load_shared_paths,
    vm_file_path,
)

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    (home / ".config" / "vergil").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    return home


def _write_host(home: Path, body: str) -> None:
    (home / ".config" / "vergil" / "identities.toml").write_text(textwrap.dedent(body))


def _write_vm(home: Path, body: str) -> None:
    vm_file_path().write_text(textwrap.dedent(body))


def test_load_prefers_vm_file(home: Path, tmp_path: Path) -> None:
    root = tmp_path / "shared"
    projects = tmp_path / "projects"
    root.mkdir()
    projects.mkdir()
    _write_vm(home, f'projects_dir = "{projects}"\nshared_root = "{root}"\n')
    # A host file that disagrees must not be read when the VM file exists.
    _write_host(home, 'projects_dir = "/nonexistent"\n[identities.a]\nvm_instance = "a"\n')

    paths = load_shared_paths()

    assert paths == SharedPaths(shared_root=root, projects_dir=projects)


def test_load_falls_back_to_host_config(home: Path, tmp_path: Path) -> None:
    root = tmp_path / "shared"
    projects = tmp_path / "projects"
    root.mkdir()
    projects.mkdir()
    _write_host(
        home,
        f"""\
        shared_root = "{root}"
        projects_dir = "{projects}"

        [identities.a]
        vm_instance = "a"
        """,
    )

    assert load_shared_paths() == SharedPaths(shared_root=root, projects_dir=projects)


def test_host_refuses_per_identity_projects_dir(
    home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # A per-identity projects_dir is refused at load, so it is never read as the
    # shared directory: the host file must name the top-level setting instead.
    projects = tmp_path / "projects"
    projects.mkdir()
    _write_host(
        home,
        f"""\
        [identities.a]
        vm_instance = "a"
        projects_dir = "{projects}"
        """,
    )

    with pytest.raises(SystemExit):
        load_shared_paths()
    assert "'a'" in capsys.readouterr().err


def test_host_load_top_level_projects_dir_without_shared_root(
    home: Path, tmp_path: Path
) -> None:
    projects = tmp_path / "projects"
    projects.mkdir()
    _write_host(
        home,
        f'projects_dir = "{projects}"\n[identities.a]\nvm_instance = "a"\n',
    )

    assert load_shared_paths() == SharedPaths(shared_root=None, projects_dir=projects)


def test_load_refuses_missing_vm_file(home: Path) -> None:
    # No VM file and no host config: the message names the VM provisioning command.
    with pytest.raises(SharedPathsError, match=r"vrg-vm update --all"):
        load_shared_paths()


def test_load_refuses_missing_projects_dir(home: Path) -> None:
    _write_host(home, '[identities.a]\nvm_instance = "a"\n')

    with pytest.raises(SharedPathsError, match=r"projects_dir"):
        load_shared_paths()


def test_load_refuses_absent_directory(home: Path, tmp_path: Path) -> None:
    present = tmp_path / "present"
    present.mkdir()
    absent = tmp_path / "absent"
    _write_vm(home, f'projects_dir = "{present}"\nshared_root = "{absent}"\n')

    with pytest.raises(SharedPathsError) as excinfo:
        load_shared_paths()

    message = str(excinfo.value)
    assert "shared_root" in message
    assert str(absent) in message
    assert "vrg-vm update --all" in message


def test_load_refuses_absent_projects_dir_on_host(home: Path, tmp_path: Path) -> None:
    _write_host(
        home, f'projects_dir = "{tmp_path / "absent"}"\n[identities.a]\nvm_instance = "a"\n'
    )

    with pytest.raises(SharedPathsError, match=r"projects_dir"):
        load_shared_paths()


def test_load_refuses_vm_file_without_projects_dir(home: Path) -> None:
    _write_vm(home, "# empty\n")

    with pytest.raises(SharedPathsError, match=r"projects_dir is missing.*vrg-vm update --all"):
        load_shared_paths()


def test_load_vm_file_without_shared_root(home: Path, tmp_path: Path) -> None:
    projects = tmp_path / "projects"
    projects.mkdir()
    _write_vm(home, f'projects_dir = "{projects}"\n')

    assert load_shared_paths() == SharedPaths(shared_root=None, projects_dir=projects)


def test_load_refuses_empty_shared_root(home: Path, tmp_path: Path) -> None:
    projects = tmp_path / "projects"
    projects.mkdir()
    _write_vm(home, f'projects_dir = "{projects}"\nshared_root = ""\n')

    with pytest.raises(SharedPathsError, match=r"shared_root must be a non-empty string"):
        load_shared_paths()


def test_load_refuses_invalid_vm_file(home: Path) -> None:
    _write_vm(home, "projects_dir = \n")

    with pytest.raises(SharedPathsError, match=r"invalid TOML"):
        load_shared_paths()


def test_live_store_and_archive_root(tmp_path: Path) -> None:
    paths = SharedPaths(shared_root=tmp_path / "root", projects_dir=tmp_path / "projects")

    assert paths.live_store == tmp_path / "root" / ".claude" / "projects"
    assert paths.archive_root == tmp_path / "projects" / ".vergil-transcripts"


def test_live_store_refuses_without_shared_root(tmp_path: Path) -> None:
    paths = SharedPaths(shared_root=None, projects_dir=tmp_path)

    with pytest.raises(SharedPathsError, match=r"shared_root"):
        _ = paths.live_store
    assert paths.archive_root == tmp_path / ".vergil-transcripts"
