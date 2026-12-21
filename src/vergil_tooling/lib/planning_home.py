"""Refuse the GitHub planning reads when the org's ``.github`` home is on the forge.

The epic and planning issues of ``<org>/.github`` move to the local forge at the
cutover (epic vergil-project/vergil-tooling#5937, verdict G). The host-side tools
that read them through GitHub (the ``--label`` check of ``vrg-vm session`` and the
``vrg-transcripts`` sweep) must not judge by the stale GitHub copy. This module is
the one test they both make before any read:

* no forge is configured on this machine: GitHub is the only home, and nothing
  is read here;
* the org's ``.github`` clone has an ``origin`` on the forge: the home is the
  forge. The forge epic tools exist (vergil-project/vergil-tooling#5947 and
  #5948), but this tool does not read them yet, so it refuses;
* the clone's ``origin`` is on GitHub as ``<org>/.github``: the home is GitHub;
* anything else, including no clone at all, means the home cannot be told, and
  the tool refuses rather than guess.

The check never echoes an origin URL, which can carry credentials.
"""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

from vergil_tooling.lib import forge_access, git, github, live_branches

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


class PlanningHomeError(Exception):
    """The home of ``<org>/.github`` is forge-hosted or cannot be told; the message says which."""


def _default_roots() -> list[Path]:
    """The platform's default repo roots, else the main worktree's grandparent, else none."""
    try:
        return live_branches.default_repo_roots()
    except live_branches.RepoSetError:
        try:
            return [git.main_worktree_root().parent.parent]
        except subprocess.CalledProcessError:
            return []


def _clones(org: str, roots: Sequence[Path]) -> list[Path]:
    """The ``<root>/<org>/.github`` clones under the existing *roots*."""
    clones: list[Path] = []
    for root in roots:
        if not root.is_dir():
            continue
        clone = root / org / ".github"
        if (clone / ".git").exists():
            clones.append(clone)
    return clones


def require_github_home(org: str, *, roots: Sequence[Path] | None = None) -> None:
    """Return when GitHub is the home of ``<org>/.github``; else raise :class:`PlanningHomeError`.

    With no forge configured on this machine the home is GitHub and nothing is
    read. Otherwise the ``origin`` of each ``<org>/.github`` clone under *roots*
    (default: :func:`live_branches.default_repo_roots`) decides it: a forge origin
    for ``<org>/.github`` refuses (this tool does not read the forge epic tools yet), a GitHub
    origin for ``<org>/.github`` passes, and an origin that names neither, an
    unreadable origin, or no clone at all refuses as "cannot tell".
    """
    forge = forge_access.configured_forge_origin()
    if forge is None:
        return
    candidates = _default_roots() if roots is None else list(roots)
    clones = _clones(org, candidates)
    if not clones:
        listed = ", ".join(str(root) for root in candidates) or "(no roots)"
        msg = (
            f"cannot tell where the home of {org}/.github is: a forge is configured, but no "
            f"clone of {org}/.github was found under {listed}; refusing rather than guessing"
        )
        raise PlanningHomeError(msg)
    target = f"{org}/.github".casefold()
    forged: list[Path] = []
    unknown: list[str] = []
    for clone in clones:
        try:
            url = git.remote_url("origin", clone)
        except subprocess.CalledProcessError:
            unknown.append(f"{clone}: its origin cannot be read")
            continue
        forge_repo = forge_access.forge_repo(url, forge)
        github_repo = github.github_remote_repo(url)
        if forge_repo is not None and forge_repo.casefold() == target:
            forged.append(clone)
        elif github_repo is None or github_repo.casefold() != target:
            unknown.append(
                f"{clone}: its origin names neither the forge nor GitHub's {org}/.github"
            )
    if forged:
        msg = (
            f"{org}/.github is forge-hosted: its epic and planning issues are on the forge "
            f"(clone {forged[0]}). The forge epic tools exist (vergil-project/vergil-tooling#5947 "
            "and #5948), but this tool does not read them yet, so it refuses instead of "
            "reading the stale GitHub copy"
        )
        raise PlanningHomeError(msg)
    if unknown:
        msg = (
            f"cannot tell where the home of {org}/.github is: "
            f"{'; '.join(unknown)}; refusing rather than guessing"
        )
        raise PlanningHomeError(msg)
