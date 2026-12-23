"""Tests for the planning-home check (``lib.planning_home``, vergil-tooling#5937)."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest

from tests.vergil_tooling.planning_home_world import (
    FORGE_ORIGIN,
    configure_forge,
    make_clone,
)
from vergil_tooling.lib import forge_access, git, live_branches, planning_home

if TYPE_CHECKING:
    from pathlib import Path

ORG = "vergil-project"


def _no_read() -> list[Path]:
    msg = "the planning-home check must not search the default roots without a forge"
    raise AssertionError(msg)


def test_no_forge_configured_reads_nothing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(forge_access, "configured_forge_origin", lambda: None)
    monkeypatch.setattr(live_branches, "default_repo_roots", _no_read)
    planning_home.require_github_home(ORG)
    planning_home.require_github_home(ORG, roots=[tmp_path])


def test_forge_configured_without_a_clone_refuses(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(forge_access, "configured_forge_origin", lambda: FORGE_ORIGIN)
    with pytest.raises(planning_home.PlanningHomeError, match="no clone of vergil-project/.github"):
        planning_home.require_github_home(ORG, roots=[tmp_path])


def test_forge_configured_with_no_roots_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(forge_access, "configured_forge_origin", lambda: FORGE_ORIGIN)
    with pytest.raises(planning_home.PlanningHomeError, match=r"\(no roots\)"):
        planning_home.require_github_home(ORG, roots=[])


def test_a_directory_without_git_is_not_a_clone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(forge_access, "configured_forge_origin", lambda: FORGE_ORIGIN)
    (tmp_path / ORG / ".github").mkdir(parents=True)
    with pytest.raises(planning_home.PlanningHomeError, match="no clone"):
        planning_home.require_github_home(ORG, roots=[tmp_path])


def test_missing_and_file_roots_are_not_searched(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(forge_access, "configured_forge_origin", lambda: FORGE_ORIGIN)
    a_file = tmp_path / "a-file"
    a_file.write_text("")
    with pytest.raises(planning_home.PlanningHomeError, match="no clone"):
        planning_home.require_github_home(ORG, roots=[tmp_path / "missing", a_file])


def test_forge_hosted_clone_refuses_naming_the_forge_tools(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(forge_access, "configured_forge_origin", lambda: FORGE_ORIGIN)
    make_clone(tmp_path, ORG, f"{FORGE_ORIGIN}{ORG}/.github")
    with pytest.raises(planning_home.PlanningHomeError) as info:
        planning_home.require_github_home(ORG, roots=[tmp_path])
    message = str(info.value)
    assert "forge-hosted" in message
    assert "#5947" in message
    assert "#5948" in message
    assert "does not read them yet" in message


def test_forge_hosted_clone_matches_the_repo_name_casefolded(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(forge_access, "configured_forge_origin", lambda: FORGE_ORIGIN)
    make_clone(tmp_path, ORG, f"{FORGE_ORIGIN}Vergil-Project/.GitHub.git")
    with pytest.raises(planning_home.PlanningHomeError, match="forge-hosted"):
        planning_home.require_github_home(ORG, roots=[tmp_path])


def test_github_clone_passes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(forge_access, "configured_forge_origin", lambda: FORGE_ORIGIN)
    make_clone(tmp_path, ORG, "git@github.com:Vergil-Project/.github.git")
    planning_home.require_github_home(ORG, roots=[tmp_path])


def test_forge_repo_of_another_name_is_not_the_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # A forge repository that is not <org>/.github is not the home: it names neither.
    monkeypatch.setattr(forge_access, "configured_forge_origin", lambda: FORGE_ORIGIN)
    make_clone(tmp_path, ORG, f"{FORGE_ORIGIN}{ORG}/other")
    with pytest.raises(planning_home.PlanningHomeError, match="cannot tell"):
        planning_home.require_github_home(ORG, roots=[tmp_path])


def test_other_origin_refuses_without_echoing_the_url(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(forge_access, "configured_forge_origin", lambda: FORGE_ORIGIN)
    clone = make_clone(tmp_path, ORG, "https://user:hunter2@example.com/elsewhere/.github")
    with pytest.raises(planning_home.PlanningHomeError) as info:
        planning_home.require_github_home(ORG, roots=[tmp_path])
    message = str(info.value)
    assert "cannot tell" in message
    assert "neither the forge nor GitHub" in message
    assert str(clone) in message
    assert "hunter2" not in message
    assert "example.com" not in message


def test_github_repo_of_another_name_refuses(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(forge_access, "configured_forge_origin", lambda: FORGE_ORIGIN)
    make_clone(tmp_path, ORG, "https://github.com/vergil-project/other-repo")
    with pytest.raises(planning_home.PlanningHomeError, match="cannot tell"):
        planning_home.require_github_home(ORG, roots=[tmp_path])


def test_unreadable_origin_refuses_naming_the_clone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(forge_access, "configured_forge_origin", lambda: FORGE_ORIGIN)
    clone = make_clone(tmp_path, ORG, None)
    with pytest.raises(planning_home.PlanningHomeError) as info:
        planning_home.require_github_home(ORG, roots=[tmp_path])
    assert "cannot be read" in str(info.value)
    assert str(clone) in str(info.value)


def test_github_clone_beside_an_unreadable_one_refuses(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(forge_access, "configured_forge_origin", lambda: FORGE_ORIGIN)
    make_clone(tmp_path / "a", ORG, "git@github.com:vergil-project/.github.git")
    make_clone(tmp_path / "b", ORG, None)
    with pytest.raises(planning_home.PlanningHomeError, match="cannot be read"):
        planning_home.require_github_home(ORG, roots=[tmp_path / "a", tmp_path / "b"])


def test_forge_clone_wins_over_an_unknown_clone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(forge_access, "configured_forge_origin", lambda: FORGE_ORIGIN)
    make_clone(tmp_path / "a", ORG, f"{FORGE_ORIGIN}{ORG}/.github")
    make_clone(tmp_path / "b", ORG, None)
    with pytest.raises(planning_home.PlanningHomeError, match="forge-hosted"):
        planning_home.require_github_home(ORG, roots=[tmp_path / "a", tmp_path / "b"])


def test_default_roots_are_searched_when_none_are_given(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    make_clone(tmp_path, ORG, f"{FORGE_ORIGIN}{ORG}/.github")
    configure_forge(monkeypatch, [tmp_path])
    with pytest.raises(planning_home.PlanningHomeError, match="forge-hosted"):
        planning_home.require_github_home(ORG)


def test_repo_set_error_falls_back_to_the_main_worktree_grandparent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(forge_access, "configured_forge_origin", lambda: FORGE_ORIGIN)

    def no_default() -> list[Path]:
        msg = "no default"
        raise live_branches.RepoSetError(msg)

    projects = tmp_path / "projects"
    make_clone(projects, ORG, "git@github.com:vergil-project/.github.git")
    monkeypatch.setattr(live_branches, "default_repo_roots", no_default)
    # <projects>/<org>/vergil-tooling: its grandparent is <projects>, the root of the clone.
    monkeypatch.setattr(git, "main_worktree_root", lambda: projects / ORG / "vergil-tooling")
    planning_home.require_github_home(ORG)


def test_repo_set_error_outside_a_repository_has_no_roots(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(forge_access, "configured_forge_origin", lambda: FORGE_ORIGIN)

    def no_default() -> list[Path]:
        msg = "no default"
        raise live_branches.RepoSetError(msg)

    def no_repository() -> Path:
        raise subprocess.CalledProcessError(128, ["git"])

    monkeypatch.setattr(live_branches, "default_repo_roots", no_default)
    monkeypatch.setattr(git, "main_worktree_root", no_repository)
    with pytest.raises(planning_home.PlanningHomeError, match=r"\(no roots\)"):
        planning_home.require_github_home(ORG)
