"""The local forge's origin and port, as the services host's CLI records them.

Epic vergil-project/.github#1996 runs a Forgejo on the services host. Its CLI
writes two files under ``~/.config/vergil/``: ``services-hosts`` (``<address>
<name>`` lines for the guests' ``/etc/hosts``) and ``services-forge-origin``
(one line, the forge's only origin). ``vrg-vm`` reads them to give a forge
identity's Lima VMs the forge hosts lines, token and ``fj`` credential
(:func:`vergil_tooling.lib.vm_guest.inject_forge_access`), and to keep every
Lima VM off the forge's port on the Mac (:mod:`vergil_tooling.lib.lima`).

It also says whether a repository's ``origin`` is on the forge
(:func:`forge_remote`) and which repository a forge URL names
(:func:`forge_repo`), the two tests ``vrg-git`` applies to a forge clone.

This module imports only the standard library and
:mod:`vergil_tooling.lib.github_remote` (itself standard-library only).
:mod:`vergil_tooling.lib.github` imports this module, not the reverse (#5979).
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

from vergil_tooling.lib import github_remote

# The port the services host publishes the forge on when it has recorded no
# origin yet (``FORGE_PORT`` in its ``config.env``).
DEFAULT_FORGE_PORT = 3300

ORIGIN_PATTERN = re.compile(r"^http://forge\.home\.arpa:([0-9]+)/$")
_URL_ORIGIN = re.compile(r"^(http://forge\.home\.arpa:[0-9]+/)")

# The file ``vrg-vm`` stamps into every agent VM it builds (``vm_guest``,
# ``vm_cloud``) and the Mac never has. It is the one test for "am I in an
# agent VM": every choice of forge credential between guest and host calls
# :func:`in_guest`, and no caller writes a check of its own.
GUEST_MARKER = Path("/etc/vergil/vm-spec.fingerprint")


def in_guest() -> bool:
    """Return whether this machine is an agent VM ``vrg-vm`` built (the marker exists)."""
    return GUEST_MARKER.exists()


def origin_of(url: str) -> str | None:
    """Return the forge origin *url* starts with, else ``None``.

    The origin is ``http://forge.home.arpa:<port>/``. This is the test for "is this
    a URL on the forge" that needs no origin file: a declared marketplace URL is
    judged by its own text.
    """
    match = _URL_ORIGIN.match(url)
    return str(match.group(1)) if match else None


def guest_token_path() -> Path:
    """The agent's forge token in a guest, written by ``inject_forge_access``."""
    return Path.home() / ".config" / "vergil" / "forge-token"


def human_token_path() -> Path:
    """The human's forge token on the host, made by the human and only read by the tooling."""
    return Path.home() / ".config" / "vergil" / "forge-human-token"


def services_hosts_path() -> Path:
    """The services host's hosts lines (``<address> <name>``)."""
    return Path.home() / ".config" / "vergil" / "services-hosts"


def services_forge_origin_path() -> Path:
    """The file holding the forge's one origin."""
    return Path.home() / ".config" / "vergil" / "services-forge-origin"


def read_forge_origin(origin_file: Path) -> str:
    """Return the forge origin *origin_file* holds, such as ``http://forge.home.arpa:3300/``.

    The file must exist and hold exactly one line that is the forge's origin
    (``http://forge.home.arpa:<port>/``); anything else exits 1 naming the file.
    """
    try:
        lines = origin_file.read_text().splitlines()
    except OSError as exc:
        print(f"ERROR: forge origin file {origin_file} is unreadable: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    if len(lines) != 1 or not ORIGIN_PATTERN.fullmatch(lines[0]):
        print(
            f"ERROR: forge origin file {origin_file} must hold exactly one line, "
            "http://forge.home.arpa:<port>/",
            file=sys.stderr,
        )
        raise SystemExit(1)
    return lines[0]


def configured_forge_origin() -> str | None:
    """The forge origin this machine records, or ``None`` when no forge is configured.

    A missing origin file means no forge is configured: it is never an error.
    A file that exists but is malformed exits 1, as :func:`read_forge_origin` does.
    """
    origin_file = services_forge_origin_path()
    if not os.path.lexists(origin_file):
        return None
    return read_forge_origin(origin_file)


# The ``git remote get-url`` exit for "this repository has no ``origin``".
_NO_ORIGIN_EXIT = 2
# The ``git remote get-url`` exit for "this directory is no repository" (or a
# broken gitdir). The lenient reading takes it as "no origin"; ``strict`` does not.
_NOT_A_REPO_EXIT = 128


def forge_origin_for(repo_root: Path, *, strict: bool = False) -> str | None:
    """The forge's origin when *repo_root*'s ``origin`` is on the forge, else ``None``.

    Only ``origin`` counts: a ``github`` remote beside a forge ``origin`` is
    ignored. The origin is read with ``git remote get-url origin``, so an
    ``url.<base>.insteadOf`` rewrite counts. No forge configured on this
    machine, no ``origin`` remote, or an origin elsewhere is ``None``; a
    malformed origin file still exits 1.

    *strict* is for a caller that must fail closed where it cannot read the
    origin (the hook guard). Then a git exit 128, meaning the directory is no
    repository or its gitdir is broken, is a failure rather than "no origin":
    it raises :class:`subprocess.CalledProcessError`. Without *strict* it is
    ``None``, as ``vrg-git`` has always read it. An unconfigured ``origin`` is
    ``None`` in both modes.
    """
    forge = configured_forge_origin()
    if forge is None:
        return None
    result = subprocess.run(  # noqa: S603
        ["git", "-C", str(repo_root), "remote", "get-url", "origin"],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    )
    no_origin_exits = (_NO_ORIGIN_EXIT,) if strict else (_NO_ORIGIN_EXIT, _NOT_A_REPO_EXIT)
    if result.returncode in no_origin_exits:
        return None
    if result.returncode != 0:
        raise subprocess.CalledProcessError(
            result.returncode, result.args, output=result.stdout, stderr=result.stderr
        )
    return forge if result.stdout.strip().startswith(forge) else None


def forge_remote(repo_root: Path, *, strict: bool = False) -> bool:
    """Whether *repo_root*'s ``origin`` is on the local forge (see :func:`forge_origin_for`).

    This is the one forge-remote rule: ``vrg-git`` and the hook guard both ask it.
    *strict* passes through to :func:`forge_origin_for`.
    """
    return forge_origin_for(repo_root, strict=strict) is not None


_REPO_SEGMENT = re.compile(r"[A-Za-z0-9._-]+")


def forge_repo(url: str, forge_origin: str) -> str | None:
    """The ``owner/repo`` a forge URL names, or ``None`` when it names no one repository.

    *url* must start with *forge_origin* and continue with exactly an owner and
    a repository (an optional ``.git`` and trailing ``/`` are dropped). Another
    host or port, a longer path, a query and ``.``/``..`` segments name none.
    """
    if not url.startswith(forge_origin):
        return None
    path = url[len(forge_origin) :].removesuffix("/").removesuffix(".git")
    segments = path.split("/")
    if len(segments) != 2 or any(  # noqa: PLR2004
        s in (".", "..") or not _REPO_SEGMENT.fullmatch(s) for s in segments
    ):
        return None
    return path


def origin_repo(url: str) -> str | None:
    """The ``owner/repo`` a clone's origin *url* names, on GitHub or on the local forge.

    A github.com URL goes through :func:`github_remote.github_remote_repo`; otherwise a
    URL on the forge this machine records goes through :func:`forge_repo`. Any
    other URL, and every URL on a machine with no forge configured, is ``None``.
    A forge URL naming no single repository is ``None``. Never echoes *url*,
    which can carry credentials.
    """
    slug = github_remote.github_remote_repo(url)
    if slug is not None:
        return slug
    forge = configured_forge_origin()
    if forge is None:
        return None
    return forge_repo(url.strip(), forge)


def forge_port(origin_file: Path) -> int:
    """Return the forge's port: the origin's, or the default when no origin is recorded."""
    if not origin_file.exists():
        return DEFAULT_FORGE_PORT
    origin = read_forge_origin(origin_file)  # exactly http://forge.home.arpa:<port>/
    return int(origin.rstrip("/").rsplit(":", 1)[1])
