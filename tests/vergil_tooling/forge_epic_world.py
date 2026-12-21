"""The fake forge, wired as a forge clone's epic reads see it (spec §7.11).

The clone's ``origin`` is on the forge (:func:`trust.on_forge`), the forge is
served by :class:`ForgeFake` over local HTTP, and the trust layer judges the
bodies by login against :data:`AUTHORS`. Every read goes to the fake, never to
GitHub, so a test that also makes GitHub raise shows the forge path is GitHub-free.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from tests.vergil_tooling.forgejo_fake import OWNER, REPO, ForgeFake
from vergil_tooling.lib import forge_access, forge_epics, git, trust
from vergil_tooling.lib.forgejo.client import ForgejoClient
from vergil_tooling.lib.trusted_authors import TrustedAuthors

if TYPE_CHECKING:
    from collections.abc import Iterator

    import pytest

ORIGIN = "http://forge.home.arpa:3300/"
REPO_SLUG = f"{OWNER}/{REPO}"
AUTHORS = TrustedAuthors(human=("human",), agents=("vergil-user",))
AT = "2026-11-01T09:30:00Z"


def wired_forge(monkeypatch: pytest.MonkeyPatch) -> Iterator[ForgeFake]:
    """Serve a fresh :class:`ForgeFake` and point the forge reads at it, for one test."""
    with ForgeFake() as forge:

        def client() -> ForgejoClient:
            return ForgejoClient(forge.origin, "t")

        monkeypatch.setattr(forge_epics, "forge_client", client)
        monkeypatch.setattr(trust, "forge_client", client)
        monkeypatch.setattr(trust, "on_forge", lambda: True)
        monkeypatch.setattr(trust, "load_trusted_authors", lambda: AUTHORS)
        monkeypatch.setattr(forge_access, "configured_forge_origin", lambda: ORIGIN)
        monkeypatch.setattr(git, "remote_url", lambda *_a, **_k: f"{ORIGIN}{REPO_SLUG}.git")
        yield forge


def add_task(
    forge: ForgeFake,
    number: int,
    *,
    labels: tuple[str, ...] = (),
    state: str = "open",
    title: str = "t",
    body: str = "",
    author: str = "human",
) -> None:
    """Add an issue of the repo, by a trusted author unless *author* says otherwise."""
    forge.add_issue(
        number,
        title=title,
        body=body,
        state=state,
        labels=labels,
        author=author,
        created_at=AT,
    )
