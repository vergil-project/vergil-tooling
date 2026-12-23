"""Live branches across every repository a machine works in.

A per-branch cached dev image records its branch but not the repository that
built it (the tag is ``<base_tag>--<sanitized_branch>--<hash>``), and every repo
of a language shares one base image. So whether an image's branch is finished
cannot be asked of one repository: it has to be asked of all of them. This
module answers it — find the repo set, then collect each repo's live branches —
so ``vrg-container-cache prune`` (#3481) and the finalize-time orphan prune
(#3566) share one conservative definition of "live".

A branch is *live* in a repo when it is a local branch there (which covers every
worktree's branch) or exists on the repo's ``origin``. Origin is read with
``ls-remote``, not the possibly-stale remote-tracking refs, so a branch deleted
on GitHub is seen as gone; only when the origin cannot be read, or is not on
GitHub and not on the configured forge, do the tracking refs stand in, with a
warning. A forge origin (``forge_access.forge_origin_for``) is read with
``ls-remote`` like a GitHub one, so a branch deleted on the forge is seen as gone
too. Any other git failure
propagates: a repo whose branches cannot be read must stop the caller, never
count as "no live branches".
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from vergil_tooling.lib import forge_access, git, github
from vergil_tooling.lib.platform_env import Platform, current_platform
from vergil_tooling.lib.process_errors import error_text
from vergil_tooling.lib.vm_cloud import CLOUD_PROJECTS_VOLUME

if TYPE_CHECKING:
    from collections.abc import Iterable

# How deep under a root to look for repositories: the root itself, ``<org>`` and
# ``<org>/<repo>`` — the projects layout every vergil VM uses.
_MAX_DEPTH = 2


class RepoSetError(Exception):
    """The repo set cannot be determined; the message says what to pass instead."""


def default_repo_roots() -> list[Path]:
    """Return the platform's default repo roots.

    * **cloud-vm** — the checkout volume, ``/vergil/projects`` (each checkout is
      ``<volume>/<org>/<repo>``; see ``vm_cloud.ensure_host_path``).
    * **local-vm** — the projects directory Lima mounts path-preserved
      (``lima.create_vm``). The guest is not told that path, so it is derived
      from the current repo, which ``vrg-vm`` opens at ``<projects_dir>/<org>/<repo>``:
      the main worktree's grandparent, accepted only when it is a mount point.
    * **physical-host** — no default; the human names the roots.

    Raises :class:`RepoSetError` when no default can be confirmed.
    """
    plat = current_platform()
    if plat is Platform.CLOUD_VM:
        return [Path(CLOUD_PROJECTS_VOLUME)]
    if plat is Platform.LOCAL_VM:
        try:
            main_root = git.main_worktree_root()
        except subprocess.CalledProcessError as exc:
            msg = (
                "cannot find the Lima projects mount: not inside a git repository. "
                "Run from a checkout under the projects directory, or pass --root DIR."
            )
            raise RepoSetError(msg) from exc
        projects = main_root.parent.parent
        if not projects.is_mount():
            msg = (
                f"cannot find the Lima projects mount: {projects} (two levels above "
                f"{main_root}) is not a mount point. Pass --root DIR."
            )
            raise RepoSetError(msg)
        return [projects]
    msg = "no default repo set on the physical host. Pass --root DIR for each projects directory."
    raise RepoSetError(msg)


def _is_repo(path: Path) -> bool:
    """True when *path* is a checkout root (a ``.git`` directory or worktree file)."""
    return (path / ".git").exists()


def discover_repos(roots: Iterable[Path]) -> list[Path]:
    """Return the git repositories at or below each of *roots*, sorted, deduplicated.

    A root may be a repository itself, a directory of repositories, or a
    projects directory of ``<org>/<repo>`` checkouts. The search does not descend
    into a repository, so a repo's own ``.worktrees/`` are not separate entries
    (their branches are the repo's local branches). A root that does not exist
    or is not a directory raises :class:`RepoSetError` — a typo must not shrink
    the repo set silently.
    """
    found: set[Path] = set()
    for root in roots:
        if not root.is_dir():
            msg = f"repo root {root} does not exist or is not a directory"
            raise RepoSetError(msg)
        frontier = [root]
        for depth in range(_MAX_DEPTH + 1):
            next_frontier: list[Path] = []
            for path in frontier:
                if _is_repo(path):
                    found.add(path.resolve())
                elif depth < _MAX_DEPTH:
                    next_frontier.extend(p for p in sorted(path.iterdir()) if p.is_dir())
            frontier = next_frontier
    return sorted(found)


def repo_live_branches(repo: Path) -> frozenset[str]:
    """Return *repo*'s live branches: its local branches plus ``origin``'s.

    A repository with no ``origin`` remote contributes its local branches only.
    The ``ls-remote`` authenticates as *repo*'s own org, not the CWD's (see
    ``git._git_env``), so a repo set spanning orgs reads each origin with the
    right App installation.

    An ``origin`` that is neither on GitHub nor on the configured forge (another
    host, a local path) is not read over the network at all: its
    ``refs/remotes/origin/*`` stand in, with a warning naming the repo (#3624).
    No App token covers another host, and an unauthenticated ``ls-remote`` could
    reach for the human's credential helper or block on an SSH prompt; the URL
    itself is not printed, as it may embed credentials. A forge origin is read
    with ``ls-remote`` like a GitHub one (``git._git_env`` authenticates it with
    the forge credential, issue #5938).

    When ``ls-remote`` fails (a network error, or an origin repo that no longer
    exists), the repo's ``refs/remotes/origin/*`` stand in, with a warning
    naming the repo and the error. The fallback errs
    toward keeping: tracking refs are stale only in the direction of listing
    branches the remote has since deleted. Failing to read the repo itself (its
    local branches, remotes or tracking refs) still raises ``CalledProcessError``.
    """
    live = git.local_branches(repo)
    if "origin" in git.remote_names(repo):
        url = git.remote_url("origin", repo)
        if not github.is_github_url(url) and forge_access.forge_origin_for(repo) is None:
            print(
                f"warning: origin of {repo} is not on GitHub; "
                "using its local refs/remotes/origin/* instead",
                file=sys.stderr,
            )
            return frozenset(live | git.remote_tracking_branches("origin", repo))
        try:
            live |= git.remote_branches("origin", repo)
        except subprocess.CalledProcessError as exc:
            detail = " ".join(error_text(exc).split())
            print(
                f"warning: cannot read origin of {repo} ({detail}); "
                "using its local refs/remotes/origin/* instead",
                file=sys.stderr,
            )
            live |= git.remote_tracking_branches("origin", repo)
    return frozenset(live)


def live_branches(repos: Iterable[Path]) -> dict[Path, frozenset[str]]:
    """Map each of *repos* to its live branches (see :func:`repo_live_branches`)."""
    return {repo: repo_live_branches(repo) for repo in repos}
