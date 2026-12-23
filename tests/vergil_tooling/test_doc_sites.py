"""Tests for vergil_tooling.lib.doc_sites (issue #5229)."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest

from vergil_tooling.lib import doc_sites
from vergil_tooling.lib.doc_sites import Repo

if TYPE_CHECKING:
    from pathlib import Path

_VERGIL_VERSIONED = {
    "vergil-actions",
    "vergil-claude-plugin",
    "vergil-containers",
    "vergil-fixture-python-app",
    "vergil-fixture-python-lib",
    "vergil-fixture-rust-app",
    "vergil-fixture-rust-lib",
    "vergil-fixture-ts-app",
    "vergil-fixture-ts-lib",
    "vergil-tooling",
    "vergil-vm",
}


def test_org_docs_vergil_project_matches_today() -> None:
    """The lists the check used before this module, now read from it."""
    org = doc_sites.org_docs("vergil-project")
    assert org is not None
    assert doc_sites.versioned_sites("vergil-project") == frozenset(_VERGIL_VERSIONED)
    assert doc_sites.published_sites("vergil-project") == frozenset(
        _VERGIL_VERSIONED | {"docs", "packages"}
    )
    assert org.other_pages == frozenset({"packages"})


def test_vergil_services_is_listed_as_a_no_site_repo() -> None:
    """A repo with no docs site is listed, so coverage does not report it."""
    org = doc_sites.org_docs("vergil-project")
    assert org is not None
    assert Repo(name="vergil-services", docs_site=False, versioned=False) in org.repos
    assert "vergil-services" not in doc_sites.published_sites("vergil-project")
    assert "vergil-services" not in doc_sites.versioned_sites("vergil-project")


def test_org_docs_unknown_org_is_report_only() -> None:
    assert doc_sites.org_docs("nope") is None
    assert doc_sites.is_enforcing("nope") is False
    assert doc_sites.is_enforcing(None) is False


def test_org_docs_lookup_is_case_insensitive() -> None:
    org = doc_sites.org_docs("Vergil-Project")
    assert org is not None
    assert org.org == "vergil-project"


def test_only_in_scope_orgs_enforce() -> None:
    in_scope = {"vergil-project", "logical-minds-foundry", "mnemosys-project"}
    enforcing = {name for name, org in doc_sites.ORGS.items() if org.enforcing}
    assert enforcing == in_scope
    assert all(doc_sites.is_enforcing(name) is True for name in in_scope)
    assert doc_sites.is_enforcing("mq-rest-admin-project") is False
    assert doc_sites.ORGS["mq-rest-admin-project"].enforcing is False


def test_versioned_implies_docs_site() -> None:
    for org in doc_sites.ORGS.values():
        for repo in org.repos:
            assert not (repo.versioned and not repo.docs_site), repo.name


def test_repo_versioned_without_docs_site_is_refused() -> None:
    with pytest.raises(ValueError, match="versioned"):
        Repo(name="x", docs_site=False, versioned=True)


def test_inventory_lists_every_org_in_scope() -> None:
    assert set(doc_sites.ORGS) == {
        "vergil-project",
        "logical-minds-foundry",
        "mnemosys-project",
        "mq-rest-admin-project",
    }
    assert doc_sites.ORGS["vergil-project"].hub_label == "Vergil project docs"
    assert doc_sites.ORGS["logical-minds-foundry"].hub_label == "Logical Minds Foundry docs"
    assert doc_sites.ORGS["mnemosys-project"].hub_label == "Mnemosys Project docs"
    assert doc_sites.ORGS["mq-rest-admin-project"].has_hub is False
    assert doc_sites.ORGS["mq-rest-admin-project"].hub_label == ""


def test_other_orgs_published_and_versioned_sites() -> None:
    assert doc_sites.published_sites("logical-minds-foundry") == frozenset(
        {"docs", "mq-resiliency-lab-for-linux", "mq-resiliency-observability", "packages"}
    )
    assert doc_sites.versioned_sites("logical-minds-foundry") == frozenset(
        {"mq-resiliency-observability"}
    )
    assert doc_sites.published_sites("mnemosys-project") == frozenset({"docs"})
    assert doc_sites.versioned_sites("mq-rest-admin-project") == frozenset(
        {
            "mq-rest-admin-common",
            "mq-rest-admin-dev-environment",
            "mq-rest-admin-go",
            "mq-rest-admin-python",
            "mq-rest-admin-rust",
        }
    )


def test_logical_minds_lab_for_linux_stays_unversioned() -> None:
    assert "mq-resiliency-lab-for-linux" in doc_sites.published_sites("logical-minds-foundry")
    assert "mq-resiliency-lab-for-linux" not in doc_sites.versioned_sites("logical-minds-foundry")


def test_published_sites_unknown_org_refused() -> None:
    with pytest.raises(ValueError, match="not in the docs inventory"):
        doc_sites.published_sites("nope")
    with pytest.raises(ValueError, match="not in the docs inventory"):
        doc_sites.versioned_sites("nope")


def test_hub_url_and_site_url() -> None:
    assert doc_sites.hub_url("logical-minds-foundry") == (
        "https://logical-minds-foundry.github.io/docs/"
    )
    assert doc_sites.site_url("vergil-project", "vergil-tooling", version=None) == (
        "https://vergil-project.github.io/vergil-tooling/"
    )
    assert doc_sites.site_url("vergil-project", "vergil-tooling", version="latest") == (
        "https://vergil-project.github.io/vergil-tooling/latest/"
    )


def _git(path: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True)


def _repo(path: Path, url: str | None) -> Path:
    path.mkdir(parents=True)
    _git(path, "init", "-q")
    if url is not None:
        _git(path, "remote", "add", "origin", url)
    return path


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "https://github.com/Vergil-Project/vergil-tooling.git",
            ("vergil-project", "vergil-tooling"),
        ),
        (
            "git@github.com:logical-minds-foundry/docs.git",
            ("logical-minds-foundry", "docs"),
        ),
    ],
)
def test_repo_origin_on_github(tmp_path: Path, url: str, expected: tuple[str, str]) -> None:
    repo = _repo(tmp_path / "clone", url)
    assert doc_sites.repo_origin(repo) == expected
    assert doc_sites.repo_org(repo) == expected[0]


@pytest.mark.parametrize(
    "url",
    [None, "https://gitlab.com/vergil-project/vergil-tooling.git"],
)
def test_repo_origin_none_off_github(tmp_path: Path, url: str | None) -> None:
    repo = _repo(tmp_path / "clone", url)
    assert doc_sites.repo_origin(repo) is None
    assert doc_sites.repo_org(repo) is None


def test_repo_origin_git_failure_raises(tmp_path: Path) -> None:
    with pytest.raises(subprocess.CalledProcessError):
        doc_sites.repo_org(tmp_path)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "http://forge.home.arpa:3300/vergil-project/vergil-tooling.git",
            ("vergil-project", "vergil-tooling"),
        ),
        (
            "http://forge.home.arpa:3300/vergil-project/vergil-tooling",
            ("vergil-project", "vergil-tooling"),
        ),
        (
            "http://forge.home.arpa:3300/Vergil-Project/vergil-tooling/",
            ("vergil-project", "vergil-tooling"),
        ),
    ],
)
def test_repo_origin_on_forge(
    tmp_path: Path, forge_home: Path, url: str, expected: tuple[str, str]
) -> None:
    repo = _repo(tmp_path / "clone", url)
    assert doc_sites.repo_origin(repo) == expected
    assert doc_sites.repo_org(repo) == expected[0]


def test_repo_origin_on_forge_naming_no_repo_raises(tmp_path: Path, forge_home: Path) -> None:
    repo = _repo(tmp_path / "clone", "http://forge.home.arpa:3300/a/b/c")
    with pytest.raises(ValueError, match="names no single repository") as excinfo:
        doc_sites.repo_origin(repo)
    assert "forge.home.arpa" not in str(excinfo.value)
    with pytest.raises(ValueError, match="names no single repository"):
        doc_sites.repo_org(repo)


@pytest.mark.parametrize(
    "url",
    ["http://other.home.arpa:3300/vergil-project/vergil-tooling.git"],
)
def test_repo_origin_none_off_the_forge_and_github(
    tmp_path: Path, forge_home: Path, url: str
) -> None:
    repo = _repo(tmp_path / "clone", url)
    assert doc_sites.repo_origin(repo) is None
    assert doc_sites.repo_org(repo) is None
