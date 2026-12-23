"""Main-clone resolution and the fleet's repo set, on the existing clone discovery.

Spec §5.1 of epic vergil-project/.github#1818. ``take`` resolves the main clone of
every repo of its group before it takes anything, since the run submits each PR
from that clone (§5.5, step 1); ``status`` with no ``--repo`` uses the same
discovery to find the repos it covers. Discovery is
:func:`live_branches.discover_repos` over the roots, matched by ``origin`` through
:func:`in_flight.find_clones`, so one projects-level root covers every org.
``status --repo``, ``give-up`` and ``handoff`` resolve no clone at all.
"""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

from vergil_tooling.lib import forge_access, git, github, in_flight, live_branches
from vergil_tooling.lib.process_errors import error_text
from vergil_tooling.lib.repo_owner.model import RepoOwnerError

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


class MissingCloneError(RepoOwnerError):
    """A repo of a take has no main clone under the repo roots, so nothing is taken."""


def origin_slug(checkout: Path) -> str | None:
    """The ``owner/repo`` a checkout's origin names on GitHub or the forge, else ``None``.

    The one origin slug every clone match uses (:func:`forge_access.origin_repo`),
    so a forge-origin clone matches like a GitHub one.
    """
    try:
        if "origin" not in git.remote_names(checkout):
            return None
        return forge_access.origin_repo(git.remote_url("origin", checkout))
    except subprocess.CalledProcessError as exc:
        msg = f"cannot read the origin remote of {checkout}: {error_text(exc)}"
        raise RepoOwnerError(msg) from exc


def _clones_of(repo: str, roots: Sequence[Path]) -> list[Path]:
    """Checkouts under *roots* whose origin is *repo*, as ``find_clones`` matches them."""
    found: list[Path] = []
    for checkout in live_branches.discover_repos(roots):
        slug = origin_slug(checkout)
        if slug is not None and slug.casefold() == repo.casefold():
            found.append(checkout)
    return found


def main_clone(repo: str, roots: Sequence[Path] | None) -> Path:
    """The main clone of *repo* (``owner/repo``) under *roots*, default the platform's repo roots.

    Raises :class:`MissingCloneError` naming the repo when there is none, and the
    existing :class:`in_flight.InFlightError` for two clones of it.
    """
    search = live_branches.default_repo_roots() if roots is None else list(roots)
    try:
        return in_flight.find_clones([repo], search)[repo]
    except in_flight.InFlightError as exc:
        if _clones_of(repo, search):
            raise
        listed = ", ".join(str(root) for root in search)
        msg = (
            f"{repo} has no main clone under the repo roots ({listed}); clone it there, "
            "or pass --root for the directory that holds it"
        )
        raise MissingCloneError(msg) from exc


def fleet_repos(roots: Sequence[Path]) -> list[str]:
    """The repos under *roots* whose origin is in an org with a ``.github`` repo, sorted.

    Checkouts with no origin are left out. A failed check of an org's ``.github``
    repo raises :class:`RepoOwnerError`; it is never read as absent.
    """
    has_home: dict[str, bool] = {}
    repos: set[str] = set()
    for checkout in live_branches.discover_repos(roots):
        slug = origin_slug(checkout)
        if slug is None:
            continue
        org = slug.split("/", 1)[0]
        if org not in has_home:
            try:
                has_home[org] = github.repo_exists(org, ".github")
            except github.GitHubAPIError as exc:
                msg = f"cannot check for {org}/.github, the org's home: {exc}"
                raise RepoOwnerError(msg) from exc
        if has_home[org]:
            repos.add(slug)
    return sorted(repos, key=str.casefold)
