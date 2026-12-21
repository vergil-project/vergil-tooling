"""Real ``<org>/.github`` clones for the planning-home check (``lib.planning_home``, #5937).

The check reads a clone's ``origin`` with ``git``, so the tests make real clones
under a tmp path instead of faking the reads. :func:`configure_forge` names the
forge the machine records and the roots the check searches.
"""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

from vergil_tooling.lib import forge_access, live_branches

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

FORGE_ORIGIN = "http://forge.home.arpa:3300/"


def no_forge_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    """Record no forge on this machine, so the planning-home check passes through to GitHub."""
    monkeypatch.setattr(forge_access, "configured_forge_origin", lambda: None)


def _git(*args: str) -> None:
    subprocess.run(["git", *args], check=True, capture_output=True, text=True)  # noqa: S603, S607


def make_clone(root: Path, org: str, origin: str | None) -> Path:
    """A ``<root>/<org>/.github`` repository whose ``origin`` is *origin* (none when ``None``)."""
    clone = root / org / ".github"
    clone.mkdir(parents=True)
    _git("init", "-q", str(clone))
    if origin is not None:
        _git("-C", str(clone), "remote", "add", "origin", origin)
    return clone


def configure_forge(monkeypatch: pytest.MonkeyPatch, roots: list[Path]) -> None:
    """Record a forge on this machine and search *roots* for the ``.github`` clones."""
    monkeypatch.setattr(forge_access, "configured_forge_origin", lambda: FORGE_ORIGIN)
    monkeypatch.setattr(live_branches, "default_repo_roots", lambda: list(roots))


def forge_hosted_home(monkeypatch: pytest.MonkeyPatch, root: Path, org: str) -> Path:
    """Configure a forge and make ``<org>/.github`` a clone whose origin is on the forge."""
    clone = make_clone(root, org, f"{FORGE_ORIGIN}{org}/.github")
    configure_forge(monkeypatch, [root])
    return clone
