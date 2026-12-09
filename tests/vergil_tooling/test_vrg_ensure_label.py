"""Tests for vergil_tooling.bin.vrg_ensure_label."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, patch

import pytest

from vergil_tooling.bin.vrg_ensure_label import main, parse_args
from vergil_tooling.lib import github
from vergil_tooling.lib.labels import load_labels

if TYPE_CHECKING:
    from contextlib import AbstractContextManager
    from unittest.mock import MagicMock

_MOD = "vergil_tooling.bin.vrg_ensure_label"

# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------


def test_parse_args_single_label() -> None:
    args = parse_args(["--repo", "owner/repo", "--label", "bug"])
    assert args.repo == "owner/repo"
    assert args.label == "bug"
    assert args.sync is False


def test_parse_args_single_with_color_description() -> None:
    args = parse_args(
        [
            "--repo",
            "owner/repo",
            "--label",
            "feature",
            "--color",
            "0e8a16",
            "--description",
            "New feature",
        ]
    )
    assert args.color == "0e8a16"
    assert args.description == "New feature"


def test_parse_args_sync_mode() -> None:
    args = parse_args(["--repo", "owner/repo", "--sync"])
    assert args.sync is True
    assert args.repo == "owner/repo"


def test_parse_args_project_mode() -> None:
    args = parse_args(["--owner", "myorg", "--project", "3", "--sync"])
    assert args.owner == "myorg"
    assert args.project == "3"
    assert args.sync is True


def test_parse_args_project_without_sync_fails() -> None:
    with pytest.raises(SystemExit):
        parse_args(["--owner", "myorg", "--project", "3"])


def test_parse_args_sync_without_repo_fails() -> None:
    with pytest.raises(SystemExit):
        parse_args(["--sync"])


def test_parse_args_no_args_fails() -> None:
    with pytest.raises(SystemExit):
        parse_args([])


def _help_text(capsys: pytest.CaptureFixture[str]) -> str:
    """Return the ``--help`` output with its line wrapping collapsed."""
    with pytest.raises(SystemExit) as exc:
        parse_args(["--help"])
    assert exc.value.code == 0
    return " ".join(capsys.readouterr().out.split())


def test_help_describes_registry_backed_label(capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        "Alone, the label is created or updated with its colour and description "
        "from the canonical label registry, and a name not in the registry is refused"
    ) in _help_text(capsys)


def test_help_describes_explicit_form(capsys: pytest.CaptureFixture[str]) -> None:
    text = _help_text(capsys)
    assert "Giving --color or --description uses the given values instead of the registry's" in text


# ---------------------------------------------------------------------------
# Single-label mode
# ---------------------------------------------------------------------------


def test_main_single_label() -> None:
    # With neither --color nor --description, the label comes from the registry.
    spec = next(e for e in load_labels()["labels"] if e["name"] == "bug")
    with patch("vergil_tooling.bin.vrg_ensure_label.github.run") as mock_run:
        result = main(["--repo", "o/r", "--label", "bug"])
    assert result == 0
    mock_run.assert_called_once_with(
        "label",
        "create",
        "bug",
        "--repo",
        "o/r",
        "--force",
        "--color",
        spec["color"],
        "--description",
        spec["description"],
    )


def test_main_registry_label_from_registry(capsys: pytest.CaptureFixture[str]) -> None:
    with (
        patch(f"{_MOD}.ensure_labels") as mock_ensure,
        patch(f"{_MOD}.github.run") as mock_run,
    ):
        result = main(["--repo", "o/r", "--label", "epic-development"])
    assert result == 0
    mock_ensure.assert_called_once_with("o/r", ["epic-development"])
    mock_run.assert_not_called()
    assert capsys.readouterr().out == "  epic-development\n"


def test_main_registry_label_unknown_fails(capsys: pytest.CaptureFixture[str]) -> None:
    with patch(f"{_MOD}.github.run") as mock_run:
        result = main(["--repo", "o/r", "--label", "no-such-label"])
    assert result == 1
    mock_run.assert_not_called()
    captured = capsys.readouterr()
    assert captured.err.startswith("vrg-ensure-label: unknown label 'no-such-label'")
    assert captured.out == ""


def test_main_single_label_color_only_keeps_explicit_form() -> None:
    with (
        patch("vergil_tooling.lib.labels.load_labels") as mock_registry,
        patch(f"{_MOD}.github.run") as mock_run,
    ):
        result = main(["--repo", "o/r", "--label", "custom", "--color", "123456"])
    assert result == 0
    mock_registry.assert_not_called()
    mock_run.assert_called_once_with(
        "label",
        "create",
        "custom",
        "--repo",
        "o/r",
        "--force",
        "--color",
        "123456",
    )


def test_main_single_label_description_only_keeps_explicit_form() -> None:
    with (
        patch("vergil_tooling.lib.labels.load_labels") as mock_registry,
        patch(f"{_MOD}.github.run") as mock_run,
    ):
        result = main(["--repo", "o/r", "--label", "custom", "--description", "Custom"])
    assert result == 0
    mock_registry.assert_not_called()
    mock_run.assert_called_once_with(
        "label",
        "create",
        "custom",
        "--repo",
        "o/r",
        "--force",
        "--description",
        "Custom",
    )


def test_main_single_label_with_color_description() -> None:
    with patch("vergil_tooling.bin.vrg_ensure_label.github.run") as mock_run:
        result = main(
            [
                "--repo",
                "o/r",
                "--label",
                "feature",
                "--color",
                "0e8a16",
                "--description",
                "New feature",
            ]
        )
    assert result == 0
    mock_run.assert_called_once_with(
        "label",
        "create",
        "feature",
        "--repo",
        "o/r",
        "--force",
        "--color",
        "0e8a16",
        "--description",
        "New feature",
    )


# ---------------------------------------------------------------------------
# Sync mode
# ---------------------------------------------------------------------------


def _repo_with(*names: str) -> AbstractContextManager[MagicMock | AsyncMock]:
    """Patch ``gh label list`` to report a repo that has exactly *names*."""
    return patch(f"{_MOD}.github.read_json", return_value=[{"name": n} for n in names])


def _deleted(mock_run: MagicMock) -> list[str]:
    return [c.args[2] for c in mock_run.call_args_list if c.args[1] == "delete"]


def test_main_sync_provisions_all_labels() -> None:
    with _repo_with(), patch("vergil_tooling.bin.vrg_ensure_label.github.run") as mock_run:
        result = main(["--repo", "o/r", "--sync"])
    assert result == 0
    # Should have called once per label + once for the delete
    label_calls = [c for c in mock_run.call_args_list if c.args[1] == "create"]
    # 18 before retiring the deprecated 'standing' alias (retire-standing task);
    # 18 again after adding the 'retrospective' kind label;
    # 19 after adding the 'archive' label (adhoc-archive-rename epic #281);
    # 21 after adding 'bug' and 'docs' to complete the kind axis (issue #1971);
    # 22 after adding 'dependency-update' (issue #3253);
    # 25 after adding 'intake', 'planning', and 'in-progress' (issue #2481);
    # 22 after removing the retired 'triage', 'idea', 'research' (issue #3546);
    # 25 after adding 'security' and 'security-disclosed' (issue #3677);
    # 29 after adding the four 'epic-size:*' labels (issue #4486);
    # 30 after adding 'hoshin' (issue #4797);
    # 31 after adding the 'proxy' epic label (issue #4799);
    # 33 after adding 'epic-development' and 'epic-management' (issue #4861);
    # 35 after adding 'operations' and 'ops-report' (issue #4962);
    # 36 after adding the 'continuation' epic label (issue #5157);
    # 37 after adding the 'coordinated-release' operational label (epic #1818, issue #5358).
    assert len(label_calls) == 37


def test_main_sync_uses_force_with_color_description() -> None:
    with _repo_with(), patch("vergil_tooling.bin.vrg_ensure_label.github.run") as mock_run:
        main(["--repo", "o/r", "--sync"])
    # Check one representative call has --force, --color, --description
    first_create = next(c for c in mock_run.call_args_list if c.args[1] == "create")
    assert "--force" in first_create.args
    assert "--color" in first_create.args
    assert "--description" in first_create.args


def test_main_sync_lists_existing_labels_once() -> None:
    with _repo_with() as mock_list, patch(f"{_MOD}.github.run"):
        main(["--repo", "o/r", "--sync"])
    mock_list.assert_called_once_with(
        "label", "list", "--repo", "o/r", "--json", "name", "--limit", "1000"
    )


def test_main_sync_deletes_deprecated_labels() -> None:
    with _repo_with("bug", "enhancement", "standing"), patch(f"{_MOD}.github.run") as mock_run:
        main(["--repo", "o/r", "--sync"])
    assert _deleted(mock_run) == ["enhancement", "standing"]
    delete = next(c for c in mock_run.call_args_list if c.args[1] == "delete")
    assert delete.args == ("label", "delete", "enhancement", "--repo", "o/r", "--yes")


def test_main_sync_deletes_retired_intake_labels(capsys: pytest.CaptureFixture[str]) -> None:
    # The retired intake kinds (epic .github#176) are de-provisioned, and each
    # removal is reported.
    with (
        _repo_with("bug", "triage", "idea", "research"),
        patch(f"{_MOD}.github.run") as mock_run,
    ):
        result = main(["--repo", "o/r", "--sync"])
    assert result == 0
    assert _deleted(mock_run) == ["idea", "research", "triage"]
    out = capsys.readouterr().out
    for name in ("idea", "research", "triage"):
        assert f"  deleted {name}\n" in out


def test_main_sync_clean_repo_deletes_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    # Idempotent: a repo without any deprecated or retired label is a no-op.
    with _repo_with("bug", "epic"), patch(f"{_MOD}.github.run") as mock_run:
        result = main(["--repo", "o/r", "--sync"])
    assert result == 0
    assert _deleted(mock_run) == []
    assert "deleted" not in capsys.readouterr().out


def test_main_sync_delete_failure_propagates() -> None:
    # A real API error on delete is never swallowed.
    error = github.GitHubAPIError(1, ["gh"], "", "HTTP 403: Resource not accessible")

    def side_effect(*args: str) -> None:
        if args[1] == "delete":
            raise error

    with (
        _repo_with("triage"),
        patch(f"{_MOD}.github.run", side_effect=side_effect),
        pytest.raises(github.GitHubAPIError),
    ):
        main(["--repo", "o/r", "--sync"])


def test_main_sync_rejects_non_list_label_listing() -> None:
    with (
        patch(f"{_MOD}.github.read_json", return_value={"message": "nope"}),
        patch(f"{_MOD}.github.run"),
        pytest.raises(TypeError, match="unexpected `gh label list` output for o/r"),
    ):
        main(["--repo", "o/r", "--sync"])


# ---------------------------------------------------------------------------
# Project mode
# ---------------------------------------------------------------------------


def test_main_project_mode_discovers_and_syncs() -> None:
    with (
        patch(
            "vergil_tooling.bin.vrg_ensure_label.list_project_repos",
            return_value=["owner/a", "owner/b"],
        ) as mock_discover,
        _repo_with(),
        patch("vergil_tooling.bin.vrg_ensure_label.github.run"),
    ):
        result = main(["--owner", "myorg", "--project", "3", "--sync"])
    assert result == 0
    mock_discover.assert_called_once_with("myorg", "3")


# ---------------------------------------------------------------------------
# Token scoping (issue #2070)
# ---------------------------------------------------------------------------


def test_main_single_label_scopes_token_to_repo_owner() -> None:
    """Labelling a repo outside the cwd org mints for the --repo owner (#2070)."""
    with (
        patch(f"{_MOD}.github.target_org") as mock_scope,
        patch(f"{_MOD}.github.run"),
    ):
        result = main(["--repo", "other-org/repo", "--label", "bug"])
    assert result == 0
    mock_scope.assert_called_once_with("other-org")


def test_main_project_mode_scopes_token_to_owner() -> None:
    with (
        patch(f"{_MOD}.github.target_org") as mock_scope,
        patch(f"{_MOD}.list_project_repos", return_value=[]),
        patch(f"{_MOD}.github.run"),
    ):
        result = main(["--owner", "myorg", "--project", "3", "--sync"])
    assert result == 0
    mock_scope.assert_called_once_with("myorg")


def test_main_reports_missing_installation() -> None:
    with patch(
        f"{_MOD}.github.run",
        side_effect=github.NoInstallationError("other-org", []),
    ):
        result = main(["--repo", "other-org/repo", "--label", "bug"])
    assert result == 1
