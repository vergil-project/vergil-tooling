"""The directories the host and the VMs share, built from configuration, never from ``~``.

Inside a Lima VM ``~`` is the guest's home, not the host's, and
``~/.claude/projects`` there is a symlink onto the host's. Every path the host
and the VMs must agree on is therefore built from two global settings of the
host's ``identities.toml`` (epic vergil-project/.github#1976, spec 7.0):

- ``shared_root``, the host's home directory. The live transcript store is
  ``<shared_root>/.claude/projects``.
- ``projects_dir``, the directory holding the checkouts. The transcript archive
  is ``<projects_dir>/.vergil-transcripts``.

The settings reach each place they are read as the trusted authors do
(:mod:`vergil_tooling.lib.trusted_authors`): the host reads ``identities.toml``
in place, and ``vrg-vm`` delivers them into every VM as
``~/.config/vergil/shared-paths.toml``. :func:`load_shared_paths` reads the VM
file first, then the host's configuration, and refuses rather than fall back
to ``~`` or a default.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

from vergil_tooling.lib.identity import default_config_path, load_config

VM_FILE_NAME = "shared-paths.toml"
_PROVISION_HINT = "run `vrg-vm update --all` on the host to provision it"


class SharedPathsError(Exception):
    """The shared paths are not configured, or a configured directory is absent."""


@dataclass(frozen=True)
class SharedPaths:
    shared_root: Path | None
    projects_dir: Path

    @property
    def live_store(self) -> Path:
        """The live transcript store, ``<shared_root>/.claude/projects``."""
        if self.shared_root is None:
            msg = (
                "shared_root is not set: add a top-level shared_root (the host's home "
                "directory) to identities.toml, then run `vrg-vm update --all`"
            )
            raise SharedPathsError(msg)
        return self.shared_root / ".claude" / "projects"

    @property
    def archive_root(self) -> Path:
        """The transcript archive, ``<projects_dir>/.vergil-transcripts``."""
        return self.projects_dir / ".vergil-transcripts"


def vm_file_path() -> Path:
    """The shared-paths file ``vrg-vm`` delivers into a VM."""
    return Path.home() / ".config" / "vergil" / VM_FILE_NAME


def _require_dir(source: Path, setting: str, value: Path, *, vm: bool) -> None:
    if value.is_dir():
        return
    msg = f"{source}: {setting} ({value}) is not an existing directory"
    if vm:
        msg += f"; fix the setting in identities.toml and {_PROVISION_HINT}"
    raise SharedPathsError(msg)


def _from_vm_file(path: Path) -> SharedPaths:
    try:
        with path.open("rb") as f:
            raw = tomllib.load(f)
    except tomllib.TOMLDecodeError as exc:
        msg = f"{path}: invalid TOML: {exc}; {_PROVISION_HINT}"
        raise SharedPathsError(msg) from exc
    projects = raw.get("projects_dir")
    if not isinstance(projects, str) or not projects:
        msg = f"{path}: projects_dir is missing; {_PROVISION_HINT}"
        raise SharedPathsError(msg)
    root = raw.get("shared_root")
    if root is not None and (not isinstance(root, str) or not root):
        msg = f"{path}: shared_root must be a non-empty string; {_PROVISION_HINT}"
        raise SharedPathsError(msg)
    _require_dir(path, "projects_dir", Path(projects), vm=True)
    if root is not None:
        _require_dir(path, "shared_root", Path(root), vm=True)
    return SharedPaths(shared_root=Path(root) if root else None, projects_dir=Path(projects))


def _from_host_config(path: Path) -> SharedPaths:
    config = load_config(path)
    if not config.projects_dir:
        msg = f"{path}: projects_dir is not set; add a top-level projects_dir"
        raise SharedPathsError(msg)
    _require_dir(path, "projects_dir", Path(config.projects_dir), vm=False)
    if config.shared_root is not None:
        _require_dir(path, "shared_root", Path(config.shared_root), vm=False)
    return SharedPaths(
        shared_root=Path(config.shared_root) if config.shared_root else None,
        projects_dir=Path(config.projects_dir),
    )


def load_shared_paths() -> SharedPaths:
    """Load the shared paths from the first source that exists.

    The VM file if it exists; else the host's ``identities.toml``, through
    :class:`~vergil_tooling.lib.identity.IdentityConfig`, which reads the
    top-level ``projects_dir`` and ``shared_root`` as ``vrg-vm`` does. Raises
    :class:`SharedPathsError` when neither exists, ``projects_dir`` is missing or
    a configured directory does not exist, naming the file and the setting (for
    a VM, also ``vrg-vm update --all``). Never falls back to ``~``.
    """
    vm_file = vm_file_path()
    if vm_file.exists():
        return _from_vm_file(vm_file)
    host_file = default_config_path()
    if host_file.exists():
        return _from_host_config(host_file)
    msg = f"shared paths are not configured: no {vm_file} and no {host_file}; {_PROVISION_HINT}"
    raise SharedPathsError(msg)
