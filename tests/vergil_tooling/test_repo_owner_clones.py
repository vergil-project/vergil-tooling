"""Main-clone resolution and the fleet's repo set for ``vrg-repo-owner`` (spec §5.1, epic #1818).

Clones are real checkouts under a projects-level root, laid out ``<root>/<org>/<repo>``,
with ``origin`` naming their GitHub repo; discovery is the fleet's own.
"""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest

from vergil_tooling.lib import git, github, in_flight
from vergil_tooling.lib.repo_owner import clones
from vergil_tooling.lib.repo_owner.model import RepoOwnerError

if TYPE_CHECKING:
    from pathlib import Path


def _clone(root: Path, path: str, origin: str) -> Path:
    """A checkout at ``root/path`` whose origin is ``https://github.com/<origin>.git``."""
    checkout = root / path
    checkout.mkdir(parents=True)
    git.read_output("init", "--quiet", str(checkout))
    url = f"https://github.com/{origin}.git"
    git.read_output("-C", str(checkout), "remote", "add", "origin", url)
    return checkout


def test_clone_found_across_orgs_under_one_projects_root(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    alpha = _clone(root, "org1/alpha", "org1/alpha")
    beta = _clone(root, "org2/beta", "org2/beta")
    assert clones.main_clone("org1/alpha", [root]) == alpha.resolve()
    assert clones.main_clone("org2/beta", [root]) == beta.resolve()


def test_missing_clone_error_names_repo(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    _clone(root, "org1/alpha", "org1/alpha")
    with pytest.raises(clones.MissingCloneError, match="org2/beta"):
        clones.main_clone("org2/beta", [root])


def test_duplicate_clone_refused(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    _clone(root, "org1/alpha", "org1/alpha")
    _clone(root, "org1/alpha-copy", "org1/alpha")
    with pytest.raises(in_flight.InFlightError, match="more than one clone"):
        clones.main_clone("org1/alpha", [root])


def test_status_lists_repos_under_projects_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "projects"
    _clone(root, "org1/alpha", "org1/alpha")
    _clone(root, "org1/beta", "org1/beta")
    _clone(root, "org2/gamma", "org2/gamma")
    (root / "org2" / "no-origin").mkdir(parents=True)
    git.read_output("init", "--quiet", str(root / "org2" / "no-origin"))
    monkeypatch.setattr(
        github, "repo_exists", lambda org, name: org == "org1" and name == ".github"
    )
    assert clones.fleet_repos([root]) == ["org1/alpha", "org1/beta"]


def test_unreadable_origin_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "projects"
    _clone(root, "org1/alpha", "org1/alpha")

    def failing(*args: object, **kwargs: object) -> str:
        del args, kwargs
        raise subprocess.CalledProcessError(128, ["git"], output="", stderr="fatal")

    monkeypatch.setattr(git, "remote_url", failing)
    with pytest.raises(RepoOwnerError, match="cannot read the origin remote"):
        clones.fleet_repos([root])


def test_github_error_on_org_check_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "projects"
    _clone(root, "org1/alpha", "org1/alpha")

    def failing(org: str, name: str) -> bool:
        del org, name
        raise github.GitHubAPIError(1, ["gh"], output="", stderr="HTTP 502")

    monkeypatch.setattr(github, "repo_exists", failing)
    with pytest.raises(RepoOwnerError, match="cannot check for org1/.github"):
        clones.fleet_repos([root])
