"""The local forge's origin and port, as the services host's CLI records them.

Epic vergil-project/.github#1996 runs a Forgejo on the services host. Its CLI
writes two files under ``~/.config/vergil/``: ``services-hosts`` (``<address>
<name>`` lines for the guests' ``/etc/hosts``) and ``services-forge-origin``
(one line, the forge's only origin). ``vrg-vm`` reads them to give a forge
identity's Lima VMs the forge hosts lines, token and ``fj`` credential
(:func:`vergil_tooling.lib.vm_guest.inject_forge_access`), and to keep every
Lima VM off the forge's port on the Mac (:mod:`vergil_tooling.lib.lima`).

This module is an import-graph leaf: it uses only the standard library.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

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


def forge_port(origin_file: Path) -> int:
    """Return the forge's port: the origin's, or the default when no origin is recorded."""
    if not origin_file.exists():
        return DEFAULT_FORGE_PORT
    origin = read_forge_origin(origin_file)  # exactly http://forge.home.arpa:<port>/
    return int(origin.rstrip("/").rsplit(":", 1)[1])
