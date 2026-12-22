"""Shared helpers for the repo-owner tests: one local bare origin per repo, and run identities.

Each repo's ownership refs live in their own bare repository, reached through
``develop_clone.clone_url`` (the repo-owner stores' GitHub origin), which is pointed
at that bare repository, so the tests exercise the real ref transport with no network.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from tests.vergil_tooling.release_lock_stubs import Origin, make_bare
from vergil_tooling.lib import develop_clone
from vergil_tooling.lib.repo_owner.model import OwnerRecord, RunIdentity

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

EPIC = "org/.github#1818"
TASK = "org/.github#5300"
OTHER_TASK = "org/.github#5301"
THIRD_TASK = "org/.github#5302"
ALPHA = "org/alpha"
BETA = "org/beta"
GAMMA = "org/gamma"
GROUP = (ALPHA, BETA, GAMMA)


def make_origins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, repos: list[str] | tuple[str, ...]
) -> dict[str, Origin]:
    """A bare origin for each of *repos*, each repo's refs read and written in its own."""
    origins: dict[str, Origin] = {}
    for index, repo in enumerate(repos):
        home = tmp_path / f"origin-{index}"
        home.mkdir()
        origins[repo] = make_bare(home, monkeypatch)
    paths = {repo: str(origin.path) for repo, origin in origins.items()}
    monkeypatch.setattr(develop_clone, "clone_url", lambda repo: paths[repo])
    return origins


def make_run(tmp_path: Path, token: str, host: str = "host-a") -> RunIdentity:
    """A run identity whose run directory is a real directory under *tmp_path*."""
    run_dir = tmp_path / f"run-{token}"
    run_dir.mkdir(exist_ok=True)
    return RunIdentity(identity="human", host=host, run_dir=str(run_dir), token=token)


def record(
    group: tuple[str, ...] | list[str],
    run: RunIdentity,
    *,
    task: str = TASK,
    epic: str = EPIC,
) -> OwnerRecord:
    return OwnerRecord(
        epic=epic,
        task=task,
        group=tuple(sorted(group)),
        run=run,
        taken_at="2026-11-29T10:00:00Z",
    )
