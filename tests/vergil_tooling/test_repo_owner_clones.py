"""Main-clone resolution and the fleet's repo set for ``vrg-repo-owner`` (spec §5.1, epic #1818).

Clones are real checkouts under a projects-level root, laid out ``<root>/<org>/<repo>``,
with ``origin`` naming their GitHub repo; discovery is the fleet's own.
"""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest

from vergil_tooling.lib import forge_access, git, github, in_flight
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


_FORGE = "http://forge.home.arpa:3300/"


@pytest.fixture(autouse=True)
def _no_forge(monkeypatch: pytest.MonkeyPatch) -> None:
    """No forge is configured unless a test sets one, so the host's origin file is never read."""
    monkeypatch.setattr(forge_access, "configured_forge_origin", lambda: None)


def _clone_with_origin(root: Path, path: str, url: str | None) -> Path:
    """A checkout at ``root/path`` whose origin is *url* (no origin when None)."""
    checkout = root / path
    checkout.mkdir(parents=True)
    git.read_output("init", "--quiet", str(checkout))
    if url is not None:
        git.read_output("-C", str(checkout), "remote", "add", "origin", url)
    return checkout


def test_origin_slug_names_a_github_repo(tmp_path: Path) -> None:
    checkout = _clone(tmp_path, "org/beta", "org/beta")
    assert clones.origin_slug(checkout) == "org/beta"


def test_origin_slug_names_a_forge_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(forge_access, "configured_forge_origin", lambda: _FORGE)
    checkout = _clone_with_origin(tmp_path, "org/alpha", f"{_FORGE}org/alpha.git")
    assert clones.origin_slug(checkout) == "org/alpha"


def test_origin_slug_without_an_origin_is_none(tmp_path: Path) -> None:
    checkout = _clone_with_origin(tmp_path, "org/bare", None)
    assert clones.origin_slug(checkout) is None


def test_forge_origin_clone_found_by_main_clone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(forge_access, "configured_forge_origin", lambda: _FORGE)
    root = tmp_path / "projects"
    alpha = _clone_with_origin(root, "org1/alpha", f"{_FORGE}org1/alpha.git")
    assert clones.main_clone("org1/alpha", [root]) == alpha.resolve()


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
