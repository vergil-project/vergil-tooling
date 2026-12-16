"""A home with the files of an agent VM or of the Mac, and a log of every file read.

Shared by the tests of the forge install paths (epic vergil-project/.github#2172,
task 7): each pins what the guest's token and the human's credential do, and that
an agent identity's host ``forge_token_path`` file is never opened.
"""

from __future__ import annotations

import base64
from pathlib import Path
from typing import TYPE_CHECKING, Any

from vergil_tooling.lib import forge_access

if TYPE_CHECKING:
    import os

    import pytest

ORIGIN = "http://forge.home.arpa:3300/"
GUEST_TOKEN = "guest-token-value"  # noqa: S105
HUMAN_TOKEN = "human-token-value"  # noqa: S105
AGENT_TOKEN = "agent-token-value"  # noqa: S105
# The extra header git is given in a guest: basic auth with the guest token.
_BASIC = base64.b64encode(f"x-access-token:{GUEST_TOKEN}".encode()).decode()
GUEST_HEADER = f"Authorization: Basic {_BASIC}"


class Machine:
    """A temporary home, the guest marker, and every file read through ``Path``."""

    def __init__(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        *,
        guest: bool,
        origin: str | None = ORIGIN,
        token: bool = True,
    ) -> None:
        self.home = tmp_path / "home"
        self.config_dir = self.home / ".config" / "vergil"
        self.config_dir.mkdir(parents=True)
        self.marker = tmp_path / "vm-spec.fingerprint"
        self.read: list[Path] = []
        monkeypatch.setattr(Path, "home", lambda: self.home)
        monkeypatch.setattr(forge_access, "GUEST_MARKER", self.marker)
        real_read, real_stat = Path.read_text, Path.stat

        def read_text(path: Path, *args: Any, **kwargs: Any) -> str:
            self.read.append(path)
            return real_read(path, *args, **kwargs)

        def stat(path: Path, *args: Any, **kwargs: Any) -> os.stat_result:
            self.read.append(path)
            return real_stat(path, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", read_text)
        monkeypatch.setattr(Path, "stat", stat)
        if guest:
            self.marker.write_text("fp\n")
        if origin is not None:
            self.config("services-forge-origin", origin + "\n", mode=0o644)
        if token:
            self.config("forge-token" if guest else "forge-human-token", self._token(guest) + "\n")
        # An agent identity's host token file, which nothing outside a guest may open.
        self.agent_token_file = self.home / "agent-user.token"
        self.agent_token_file.write_text(AGENT_TOKEN + "\n")
        self.agent_token_file.chmod(0o600)
        self.config("identities.toml", f'[x]\nforge_token_path = "{self.agent_token_file}"\n')

    @staticmethod
    def _token(guest: bool) -> str:
        return GUEST_TOKEN if guest else HUMAN_TOKEN

    def config(self, name: str, text: str, mode: int = 0o600) -> Path:
        path = self.config_dir / name
        path.write_text(text)
        path.chmod(mode)
        return path

    @property
    def guest_token_path(self) -> Path:
        return self.config_dir / "forge-token"

    @property
    def human_token_path(self) -> Path:
        return self.config_dir / "forge-human-token"

    def read_agent_token(self) -> bool:
        """Whether the agent identity's host token file, or identities.toml, was opened."""
        return (
            self.agent_token_file in self.read or self.config_dir / "identities.toml" in self.read
        )
