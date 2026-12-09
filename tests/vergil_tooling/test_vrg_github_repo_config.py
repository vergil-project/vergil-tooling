"""Tests for vergil_tooling.bin.vrg_github_repo_config."""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from vergil_tooling.bin.vrg_github_repo_config import (
    APPLY_DEPRECATION,
    SYNC_PR_TITLE,
    _apply_repo,
    _audit_and_apply,
    _audit_repo,
    _cwd_matches_repo,
    _fetch_config_from_ref,
    _load_cwd_config,
    _load_local_config,
    _resolve_config,
    _resolve_repo,
    main,
    parse_args,
)
from vergil_tooling.lib import dependabot, develop_clone, github, gitignore, repo_config
from vergil_tooling.lib.automation_identity import AutomationIdentityError
from vergil_tooling.lib.config import (
    DEFAULT_VALIDATION_COMMAND,
    CiConfig,
    ContainerConfig,
    MarkdownlintConfig,
    ProjectConfig,
    PublishConfig,
    ValidationConfig,
    VergilConfig,
)
from vergil_tooling.lib.github import GitHubAPIError
from vergil_tooling.lib.github_config import (
    MERGE_SETTINGS_READ,
    BypassUnreadable,
    ClassicProtectionReport,
    ConfigDiff,
    DiffItem,
    FetchResult,
    NotChecked,
    UndeclaredParam,
    compute_desired_state,
)
from vergil_tooling.lib.identity_mode import IdentityMode
from vergil_tooling.lib.mechanized_pr import MechanizedPRError, PRNotMergedError, SyncResult
from vergil_tooling.lib.repo_config import (
    CLAUDE_MD_MARKER_BEGIN,
    CLAUDE_MD_MARKER_END,
    load_claude_md_template,
    render_claude_settings,
    render_hook_guard_shim,
)
from vergil_tooling.lib.repo_config_fixes import CannotFix
from vergil_tooling.lib.versions import ResolutionError

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterator

    from tests.vergil_tooling.conftest import FakeApp

# -- Argument parsing ---------------------------------------------------------


def test_parse_audit_single_repo() -> None:
    args = parse_args(["audit", "--repo", "o/r"])
    assert args.command == "audit"
    assert args.repo == "o/r"


def test_parse_diff_single_repo() -> None:
    args = parse_args(["diff", "--repo", "o/r"])
    assert args.command == "diff"


def test_parse_apply_single_repo() -> None:
    args = parse_args(["apply", "--repo", "o/r"])
    assert args.command == "apply"


def test_parse_no_target_defaults() -> None:
    args = parse_args(["audit"])
    assert args.repo is None


def test_parse_config_flag() -> None:
    args = parse_args(["audit", "--repo", "o/r", "--config", "local/vergil.toml"])
    assert args.config == "local/vergil.toml"


def test_parse_config_flag_absent() -> None:
    args = parse_args(["audit", "--repo", "o/r"])
    assert args.config is None


def test_parse_no_command_fails() -> None:
    with pytest.raises(SystemExit):
        parse_args(["--repo", "o/r"])


def test_parse_owner_flag_rejected() -> None:
    with pytest.raises(SystemExit):
        parse_args(["audit", "--owner", "acme"])


def test_parse_project_flag_rejected() -> None:
    with pytest.raises(SystemExit):
        parse_args(["audit", "--project", "3"])


# -- _resolve_repo ------------------------------------------------------------


def test_resolve_repo_explicit() -> None:
    args = argparse.Namespace(repo="o/r")
    assert _resolve_repo(args) == "o/r"


def test_resolve_repo_defaults_to_current() -> None:
    args = argparse.Namespace(repo=None)
    with patch(
        "vergil_tooling.bin.vrg_github_repo_config.github.current_repo",
        return_value="acme/my-repo",
    ):
        assert _resolve_repo(args) == "acme/my-repo"


# -- Helpers ------------------------------------------------------------------

_MODULE = "vergil_tooling.bin.vrg_github_repo_config"


def _mock_local_compliant() -> ConfigDiff:
    return ConfigDiff(items=[])


def _mock_local_noncompliant() -> ConfigDiff:
    return ConfigDiff(
        items=[DiffItem(field="local.vergil_toml", expected="present", actual="missing")]
    )


def _mock_github_compliant() -> ConfigDiff:
    return ConfigDiff(items=[])


def _mock_github_noncompliant() -> ConfigDiff:
    return ConfigDiff(
        items=[
            DiffItem(field="repo_settings.allow_auto_merge", expected=False, actual=True),
        ]
    )


# The org automation App the tests' runs resolve (epic vergil-project/.github#1064).
_APP_SLUG = "acme-automation"
_APP_ID = 7654321


@pytest.fixture(autouse=True)
def _hermetic_automation_app() -> Iterator[tuple[MagicMock | AsyncMock, MagicMock | AsyncMock]]:
    """Resolve the automation App's slug and ID without GitHub."""
    with (
        patch(f"{_MODULE}.automation_app_slug", return_value=_APP_SLUG) as mock_slug,
        patch(f"{_MODULE}.automation_app_id", return_value=_APP_ID) as mock_id,
    ):
        yield mock_slug, mock_id


@pytest.fixture(autouse=True)
def _hermetic_develop_clone(tmp_path: Path) -> Iterator[None]:
    """Never clone from GitHub: ``clone_develop`` yields an empty local directory,
    and the managed-file checks report compliant. A test that patches either
    one itself, or runs the real clone against a local origin, overrides this."""
    clone = tmp_path / "hermetic-clone"
    clone.mkdir()

    @contextlib.contextmanager
    def _fake_clone(_repo: str) -> Generator[Path]:
        yield clone

    with (
        patch(f"{_MODULE}.clone_develop", side_effect=_fake_clone),
        patch(f"{_MODULE}.audit_local_config", return_value=_mock_local_compliant()),
    ):
        yield


# -- Audit/diff mode (combined local + GitHub) --------------------------------


def test_audit_both_compliant_returns_zero() -> None:
    with (
        patch(f"{_MODULE}._cwd_matches_repo", return_value=True),
        patch(f"{_MODULE}.audit_local_config", return_value=_mock_local_compliant()),
        patch(f"{_MODULE}._audit_repo", return_value=_mock_github_compliant()),
        patch(f"{_MODULE}._resolve_repo", return_value="o/r"),
        patch(f"{_MODULE}._resolve_config"),
    ):
        assert main(["audit", "--repo", "o/r"]) == 0


def test_audit_warning_prints_but_stays_compliant(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # A deprecated-but-tolerated marketplace ref (#1974) warns without failing.
    warned = ConfigDiff(items=[], warnings=["vergil-marketplace source.ref deprecated"])
    with (
        patch(f"{_MODULE}._cwd_matches_repo", return_value=True),
        patch(f"{_MODULE}.audit_local_config", return_value=warned),
        patch(f"{_MODULE}._audit_repo", return_value=_mock_github_compliant()),
        patch(f"{_MODULE}._resolve_repo", return_value="o/r"),
        patch(f"{_MODULE}._resolve_config"),
    ):
        assert main(["audit", "--repo", "o/r"]) == 0
    out = capsys.readouterr().out
    assert "local: compliant" in out
    assert "WARNING: vergil-marketplace source.ref deprecated" in out


def test_audit_local_noncompliant_returns_one() -> None:
    with (
        patch(f"{_MODULE}._cwd_matches_repo", return_value=True),
        patch(f"{_MODULE}.audit_local_config", return_value=_mock_local_noncompliant()),
        patch(f"{_MODULE}._audit_repo", return_value=_mock_github_compliant()),
        patch(f"{_MODULE}._resolve_repo", return_value="o/r"),
        patch(f"{_MODULE}._resolve_config"),
    ):
        assert main(["audit", "--repo", "o/r"]) == 1


def test_audit_github_noncompliant_returns_one() -> None:
    with (
        patch(f"{_MODULE}._cwd_matches_repo", return_value=True),
        patch(f"{_MODULE}.audit_local_config", return_value=_mock_local_compliant()),
        patch(f"{_MODULE}._audit_repo", return_value=_mock_github_noncompliant()),
        patch(f"{_MODULE}._resolve_repo", return_value="o/r"),
        patch(f"{_MODULE}._resolve_config"),
    ):
        assert main(["audit", "--repo", "o/r"]) == 1


# -- audit --in-tree-templates (vergil-tooling's own release, #4414) ----------


@contextlib.contextmanager
def _in_tree(
    *, self_repo: bool = True, code: int = 0
) -> Generator[tuple[MagicMock | AsyncMock, MagicMock | AsyncMock]]:
    """The in-tree path with the clone's self-repo test and child exit code fixed.

    The installed-template audit must never run on this path."""
    with (
        patch(f"{_MODULE}.is_self_repo", return_value=self_repo),
        patch(f"{_MODULE}.in_tree_audit.run", return_value=code) as mock_run,
        patch(f"{_MODULE}.audit_local_config", side_effect=AssertionError("installed audit")),
        patch(f"{_MODULE}._audit_repo", return_value=_mock_github_compliant()) as mock_github,
        patch(f"{_MODULE}._cwd_matches_repo", return_value=True),
        patch(f"{_MODULE}._resolve_config"),
    ):
        yield mock_run, mock_github


def test_parse_args_in_tree_templates_is_audit_only() -> None:
    assert parse_args(["audit", "--in-tree-templates"]).in_tree_templates is True
    assert parse_args(["audit"]).in_tree_templates is False
    with pytest.raises(SystemExit):
        parse_args(["update", "--in-tree-templates"])


def test_audit_in_tree_compliant_runs_the_github_side(tmp_path: Path) -> None:
    with _in_tree(code=0) as (mock_run, mock_github):
        assert main(["audit", "--repo", "o/vergil-tooling", "--in-tree-templates"]) == 0
    mock_run.assert_called_once_with(tmp_path / "hermetic-clone")
    mock_github.assert_called_once()


def test_audit_in_tree_drift_returns_one() -> None:
    with _in_tree(code=10) as (_, mock_github):
        assert main(["audit", "--repo", "o/vergil-tooling", "--in-tree-templates"]) == 1
    mock_github.assert_called_once()


def test_audit_in_tree_github_drift_returns_one() -> None:
    with _in_tree(code=0) as (_, mock_github):
        mock_github.return_value = _mock_github_noncompliant()
        assert main(["audit", "--repo", "o/vergil-tooling", "--in-tree-templates"]) == 1


def test_audit_in_tree_failure_exits_two(capsys: pytest.CaptureFixture[str]) -> None:
    with _in_tree(code=1) as (_, mock_github):
        assert main(["audit", "--repo", "o/vergil-tooling", "--in-tree-templates"]) == 2
    mock_github.assert_not_called()
    assert "in-tree audit of o/vergil-tooling's managed files could not complete (exit 1)" in (
        capsys.readouterr().err
    )


def test_audit_in_tree_refuses_another_repo(capsys: pytest.CaptureFixture[str]) -> None:
    with _in_tree(self_repo=False) as (mock_run, mock_github):
        assert main(["audit", "--repo", "o/r", "--in-tree-templates"]) == 2
    mock_run.assert_not_called()
    mock_github.assert_not_called()
    assert "--in-tree-templates audits vergil-tooling only" in capsys.readouterr().err


def test_audit_without_the_flag_never_runs_in_tree() -> None:
    with (
        patch(f"{_MODULE}.in_tree_audit.run", side_effect=AssertionError("in-tree")),
        patch(f"{_MODULE}._cwd_matches_repo", return_value=True),
        patch(f"{_MODULE}._audit_repo", return_value=_mock_github_compliant()),
        patch(f"{_MODULE}._resolve_config"),
    ):
        assert main(["audit", "--repo", "o/r"]) == 0


def test_diff_always_returns_zero() -> None:
    with (
        patch(f"{_MODULE}._cwd_matches_repo", return_value=True),
        patch(f"{_MODULE}.audit_local_config", return_value=_mock_local_noncompliant()),
        patch(f"{_MODULE}._audit_repo", return_value=_mock_github_noncompliant()),
        patch(f"{_MODULE}._resolve_repo", return_value="o/r"),
        patch(f"{_MODULE}._resolve_config"),
    ):
        assert main(["diff", "--repo", "o/r"]) == 0


def _mock_github_not_checked(*, drift: bool = False) -> ConfigDiff:
    items = _mock_github_noncompliant().items if drift else []
    return ConfigDiff(
        items=items,
        not_checked=[
            NotChecked(field="security.vulnerability_alerts", permission="administration=read"),
            NotChecked(field="classic_protection.develop", permission="administration=read"),
        ],
    )


def _run_main(command: str, diff: ConfigDiff) -> tuple[int, MagicMock | AsyncMock]:
    with (
        patch(f"{_MODULE}._cwd_matches_repo", return_value=True),
        patch(f"{_MODULE}.audit_local_config", return_value=_mock_local_compliant()),
        patch(f"{_MODULE}._audit_repo", return_value=diff),
        patch(f"{_MODULE}._resolve_repo", return_value="o/r"),
        patch(f"{_MODULE}._resolve_config"),
        patch(f"{_MODULE}._apply_repo", return_value=[]) as mock_apply,
    ):
        code = main([command, "--repo", "o/r"])
    return code, mock_apply


def test_audit_not_checked_without_drift_exits_two(capsys: pytest.CaptureFixture[str]) -> None:
    # A setting the identity cannot read is never a clean result (#3816).
    code, _ = _run_main("audit", _mock_github_not_checked())
    assert code == 2
    captured = capsys.readouterr()
    assert "o/r: NOT FULLY AUDITED" in captured.out
    assert "o/r: compliant" not in captured.out
    assert "security.vulnerability_alerts: not checked (needs administration=read)" in captured.out
    assert "classic_protection.develop: not checked (needs administration=read)" in captured.out
    assert "Could not fully audit o/r: 2 setting(s) not checked" in captured.err
    assert "administration=read" in captured.err


def test_audit_not_checked_with_drift_exits_one(capsys: pytest.CaptureFixture[str]) -> None:
    code, _ = _run_main("audit", _mock_github_not_checked(drift=True))
    assert code == 1
    out = capsys.readouterr().out
    assert "o/r: NON-COMPLIANT (1 issues)" in out
    assert "security.vulnerability_alerts: not checked (needs administration=read)" in out


def test_diff_not_checked_reports_and_exits_two(capsys: pytest.CaptureFixture[str]) -> None:
    # A diff that could not read every setting did not complete (#4322).
    code, _ = _run_main("diff", _mock_github_not_checked(drift=True))
    assert code == 2
    captured = capsys.readouterr()
    assert "not checked (needs administration=read)" in captured.out
    assert "Could not fully audit o/r: 2 setting(s) not checked" in captured.err


def _rolling_tag_branch_item() -> DiffItem:
    return DiffItem(field="rolling_tag_branches.v2.1", expected="absent", actual="present")


def test_apply_leaves_rolling_tag_branch_as_drift(capsys: pytest.CaptureFixture[str]) -> None:
    # apply never deletes a branch, so a shadowing branch keeps it at exit 1.
    code, mock_apply = _run_main("apply", ConfigDiff(items=[_rolling_tag_branch_item()]))
    assert code == 1
    mock_apply.assert_not_called()
    out = capsys.readouterr().out
    assert "rolling_tag_branches.v2.1: expected='absent', actual='present'" in out
    assert "delete the branch(es) named like a rolling tag by hand, then re-run: v2.1" in out


def test_apply_converges_other_drift_beside_rolling_tag_branch() -> None:
    other = DiffItem(field="repo_settings.has_wiki", expected=True, actual=False)
    code, mock_apply = _run_main("apply", ConfigDiff(items=[other, _rolling_tag_branch_item()]))
    assert code == 1
    mock_apply.assert_called_once()


def test_audit_rolling_tag_branch_is_noncompliant() -> None:
    code, _ = _run_main("audit", ConfigDiff(items=[_rolling_tag_branch_item()]))
    assert code == 1


def _inactive_workflow_item() -> DiffItem:
    return DiffItem(
        field="inactive_workflows..github/workflows/epic-sweep.yml",
        expected="active",
        actual="disabled_inactivity",
    )


def test_apply_reports_inactive_workflow_and_never_re_enables(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # vergil-tooling#5226: the audit reports a workflow GitHub disabled for
    # inactivity and leaves it for a human, at exit 1.
    code, mock_apply = _run_main("apply", ConfigDiff(items=[_inactive_workflow_item()]))
    assert code == 1
    mock_apply.assert_not_called()
    out = capsys.readouterr().out
    assert (
        "inactive_workflows..github/workflows/epic-sweep.yml: "
        "expected='active', actual='disabled_inactivity'"
    ) in out
    assert "apply does not re-enable workflows" in out
    assert "then re-run: .github/workflows/epic-sweep.yml" in out


def test_apply_converges_other_drift_beside_inactive_workflow() -> None:
    other = DiffItem(field="repo_settings.has_wiki", expected=True, actual=False)
    code, mock_apply = _run_main("apply", ConfigDiff(items=[other, _inactive_workflow_item()]))
    assert code == 1
    mock_apply.assert_called_once()


def test_apply_reports_inactive_workflow_beside_rolling_tag_branch() -> None:
    items = [_rolling_tag_branch_item(), _inactive_workflow_item()]
    code, mock_apply = _run_main("apply", ConfigDiff(items=items))
    assert code == 1
    mock_apply.assert_not_called()


def test_audit_inactive_workflow_is_noncompliant() -> None:
    code, _ = _run_main("audit", ConfigDiff(items=[_inactive_workflow_item()]))
    assert code == 1


def test_apply_refuses_when_settings_not_checked(capsys: pytest.CaptureFixture[str]) -> None:
    code, mock_apply = _run_main("apply", _mock_github_not_checked(drift=True))
    assert code == 2
    mock_apply.assert_not_called()
    assert "Refusing to apply: Could not fully audit o/r" in capsys.readouterr().err


def _missing_merge_setting_fetch() -> FetchResult:
    """A fetch of a compliant repo whose response left out allow_merge_commit (#4322)."""
    state = compute_desired_state(
        _make_config(),
        skip_bypass=False,
        automation_app_id=_APP_ID,
    )
    state.repo_settings.allow_merge_commit = False  # the placeholder for the unread field
    return FetchResult(
        state=state,
        not_checked=[
            NotChecked(field="repo_settings.allow_merge_commit", permission=MERGE_SETTINGS_READ)
        ],
    )


@pytest.mark.parametrize("command", ["audit", "diff", "apply"])
def test_missing_merge_setting_is_not_checked_not_drift(
    command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    # A merge setting GitHub did not return is reported as not checked, never
    # as drift; every subcommand exits 2, and apply writes nothing (#4322).
    with (
        patch(f"{_MODULE}._cwd_matches_repo", return_value=True),
        patch(f"{_MODULE}.audit_local_config", return_value=_mock_local_compliant()),
        patch(f"{_MODULE}._resolve_repo", return_value="o/r"),
        patch(f"{_MODULE}._resolve_config", return_value=_make_config()),
        patch(f"{_MODULE}.github.is_app_mode", return_value=False),
        patch(f"{_MODULE}.fetch_actual_state", return_value=_missing_merge_setting_fetch()),
        patch(f"{_MODULE}.apply_desired_state") as mock_apply,
        patch("vergil_tooling.lib.github_config.github.write_json") as mock_write,
    ):
        code = main([command, "--repo", "o/r"])
    assert code == 2
    mock_apply.assert_not_called()
    mock_write.assert_not_called()
    captured = capsys.readouterr()
    assert "o/r: NOT FULLY AUDITED" in captured.out
    assert (
        "repo_settings.allow_merge_commit: not checked "
        "(needs contents=read and contents=write)" in captured.out
    )
    assert "expected=" not in captured.out
    assert "Could not fully audit o/r: 1 setting(s) not checked" in captured.err


def test_audit_runs_local_checks_first(capsys: pytest.CaptureFixture[str]) -> None:
    with (
        patch(f"{_MODULE}._cwd_matches_repo", return_value=True),
        patch(f"{_MODULE}.audit_local_config", return_value=_mock_local_noncompliant()),
        patch(f"{_MODULE}._audit_repo", return_value=_mock_github_noncompliant()),
        patch(f"{_MODULE}._resolve_repo", return_value="o/r"),
        patch(f"{_MODULE}._resolve_config"),
    ):
        main(["audit", "--repo", "o/r"])
    output = capsys.readouterr().out
    local_pos = output.find("local:")
    github_pos = output.find("o/r:")
    assert local_pos < github_pos, "Local results should print before GitHub results"


# -- Apply mode ---------------------------------------------------------------


def test_apply_all_compliant_does_nothing() -> None:
    with (
        patch(f"{_MODULE}._cwd_matches_repo", return_value=True),
        patch(f"{_MODULE}.audit_local_config", return_value=_mock_local_compliant()),
        patch(f"{_MODULE}._audit_repo", return_value=_mock_github_compliant()),
        patch(f"{_MODULE}._resolve_repo", return_value="o/r"),
        patch(f"{_MODULE}._resolve_config"),
        patch(f"{_MODULE}._apply_repo") as mock_apply,
    ):
        result = main(["apply", "--repo", "o/r"])
    assert result == 0
    mock_apply.assert_not_called()


def test_apply_github_noncompliant_applies() -> None:
    with (
        patch(f"{_MODULE}._cwd_matches_repo", return_value=True),
        patch(f"{_MODULE}.audit_local_config", return_value=_mock_local_compliant()),
        patch(f"{_MODULE}._audit_repo", return_value=_mock_github_noncompliant()),
        patch(f"{_MODULE}._resolve_repo", return_value="o/r"),
        patch(f"{_MODULE}._resolve_config"),
        patch(f"{_MODULE}._apply_repo", return_value=[]) as mock_apply,
    ):
        result = main(["apply", "--repo", "o/r"])
    assert result == 0
    mock_apply.assert_called_once()


def test_main_remote_config_error_exits_two_without_traceback(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A config-resolution failure means the audit could not run — exit 2
    (could-not-complete), distinct from exit 1 (genuinely non-compliant),
    so callers like vrg-release don't mislabel it (issue #1691)."""
    with (
        patch(f"{_MODULE}._cwd_matches_repo", return_value=True),
        patch(f"{_MODULE}.audit_local_config", return_value=_mock_local_compliant()),
        patch(f"{_MODULE}._resolve_repo", return_value="o/r"),
        patch(
            f"{_MODULE}._resolve_config",
            side_effect=RuntimeError("vergil.toml not found on default branch; pass --config"),
        ),
        patch(f"{_MODULE}._audit_repo") as mock_audit,
    ):
        result = main(["apply", "--repo", "o/r"])
    assert result == 2
    mock_audit.assert_not_called()
    err = capsys.readouterr().err
    # The actionable message reaches stderr, emitted cleanly (no traceback).
    # Assert on substance, not the prefix: emit_error formats differ between
    # interactive (`ERROR: ...`) and CI (`::error ::...`) environments.
    assert "--config" in err
    assert "Traceback" not in err


def test_audit_github_api_error_exits_two_without_traceback(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """An API/auth failure while fetching GitHub state (e.g. HTTP 403 reading
    actions/permissions under an App token) exits 2 with a clean diagnostic,
    not a raw traceback and not a false 'non-compliant' verdict (issue #1691)."""
    api_error = GitHubAPIError(
        1,
        ("gh", "api", "repos/o/r/actions/permissions"),
        '{"message":"Resource not accessible by integration","status":"403"}',
        "gh: Resource not accessible by integration (HTTP 403)",
    )
    with (
        patch(f"{_MODULE}._cwd_matches_repo", return_value=True),
        patch(f"{_MODULE}.audit_local_config", return_value=_mock_local_compliant()),
        patch(f"{_MODULE}._resolve_repo", return_value="o/r"),
        patch(f"{_MODULE}._resolve_config"),
        patch(f"{_MODULE}._audit_repo", side_effect=api_error),
    ):
        result = main(["audit", "--repo", "o/r"])
    assert result == 2
    err = capsys.readouterr().err
    assert "403" in err
    assert "Traceback" not in err


def test_apply_surfaces_runtime_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with (
        patch(f"{_MODULE}._cwd_matches_repo", return_value=True),
        patch(f"{_MODULE}.audit_local_config", return_value=_mock_local_compliant()),
        patch(f"{_MODULE}._audit_repo", return_value=_mock_github_noncompliant()),
        patch(f"{_MODULE}._resolve_repo", return_value="o/r"),
        patch(f"{_MODULE}._resolve_config"),
        patch(
            f"{_MODULE}._apply_repo",
            side_effect=RuntimeError("o/r: cannot apply repository settings: Server Error"),
        ),
    ):
        result = main(["apply", "--repo", "o/r"])
    assert result == 1
    err = capsys.readouterr().err
    assert "cannot apply repository settings: Server Error" in err
    assert "Traceback" not in err


def test_apply_returns_one_when_local_issues_remain() -> None:
    with (
        patch(f"{_MODULE}._cwd_matches_repo", return_value=True),
        patch(f"{_MODULE}.audit_local_config", return_value=_mock_local_noncompliant()),
        patch(f"{_MODULE}._audit_repo", return_value=_mock_github_compliant()),
        patch(f"{_MODULE}._resolve_repo", return_value="o/r"),
        patch(f"{_MODULE}._resolve_config"),
    ):
        result = main(["apply", "--repo", "o/r"])
    assert result == 1


def test_apply_reports_classic_protection_cleanup(capsys: pytest.CaptureFixture[str]) -> None:
    reports = [
        ClassicProtectionReport(
            branch="develop",
            removed_contexts=["audit / dependencies / 3.12"],
            preserved_settings=["required_pull_request_reviews"],
        ),
    ]
    with (
        patch(f"{_MODULE}._cwd_matches_repo", return_value=True),
        patch(f"{_MODULE}.audit_local_config", return_value=_mock_local_compliant()),
        patch(f"{_MODULE}._audit_repo", return_value=_mock_github_noncompliant()),
        patch(f"{_MODULE}._resolve_repo", return_value="o/r"),
        patch(f"{_MODULE}._resolve_config"),
        patch(f"{_MODULE}._apply_repo", return_value=reports),
    ):
        main(["apply", "--repo", "o/r"])
    output = capsys.readouterr().out
    assert "classic protection on develop" in output
    assert "audit / dependencies / 3.12" in output
    assert "required_pull_request_reviews" in output


def test_audit_prints_skipped_bypass_fields(capsys: pytest.CaptureFixture[str]) -> None:
    diff = ConfigDiff(items=[], skipped=["rulesets.Tag protection.bypass_actors"])
    with (
        patch(f"{_MODULE}._cwd_matches_repo", return_value=True),
        patch(f"{_MODULE}.audit_local_config", return_value=_mock_local_compliant()),
        patch(f"{_MODULE}._audit_repo", return_value=diff),
        patch(f"{_MODULE}._resolve_repo", return_value="o/r"),
        patch(f"{_MODULE}._resolve_config"),
    ):
        result = main(["audit", "--repo", "o/r"])
    assert result == 0
    output = capsys.readouterr().out
    assert "bypass_actors: skipped (not visible with GitHub App credentials)" in output


def test_audit_compliant_public_repo_no_skipped(capsys: pytest.CaptureFixture[str]) -> None:
    with (
        patch(f"{_MODULE}._cwd_matches_repo", return_value=True),
        patch(f"{_MODULE}.audit_local_config", return_value=_mock_local_compliant()),
        patch(f"{_MODULE}._audit_repo", return_value=_mock_github_compliant()),
        patch(f"{_MODULE}._resolve_repo", return_value="o/r"),
        patch(f"{_MODULE}._resolve_config"),
    ):
        main(["audit", "--repo", "o/r"])
    output = capsys.readouterr().out
    assert "skipped" not in output


def test_audit_non_bypass_skipped_fields_not_printed(
    capsys: pytest.CaptureFixture[str],
) -> None:
    diff = ConfigDiff(items=[], skipped=["security.secret_scanning"])
    with (
        patch(f"{_MODULE}._cwd_matches_repo", return_value=True),
        patch(f"{_MODULE}.audit_local_config", return_value=_mock_local_compliant()),
        patch(f"{_MODULE}._audit_repo", return_value=diff),
        patch(f"{_MODULE}._resolve_repo", return_value="o/r"),
        patch(f"{_MODULE}._resolve_config"),
    ):
        main(["audit", "--repo", "o/r"])
    output = capsys.readouterr().out
    assert "skipped" not in output


# -- --config flag integration ------------------------------------------------

_VALID_TOML = b"""\
[project]
repository-type = "library"
versioning-scheme = "semver"
branching-model = "library-release"
release-model = "tagged-release"
primary-language = "python"

[dependencies]
vergil = "v2.0"

[ci]
versions = ["3.14"]
"""


def test_config_flag_bypasses_remote_fetch(tmp_path: Path) -> None:
    p = tmp_path / "vergil.toml"
    p.write_bytes(_VALID_TOML)

    with (
        patch(f"{_MODULE}._cwd_matches_repo", return_value=True),
        patch(f"{_MODULE}.audit_local_config", return_value=_mock_local_compliant()),
        patch(f"{_MODULE}._audit_repo", return_value=_mock_github_compliant()),
        patch(f"{_MODULE}._resolve_repo", return_value="o/r"),
        patch(f"{_MODULE}._resolve_config") as mock_remote,
    ):
        result = main(["audit", "--repo", "o/r", "--config", str(p)])
    assert result == 0
    mock_remote.assert_not_called()


# -- _fetch_config_from_ref --------------------------------------------------


def _not_found_error() -> GitHubAPIError:
    return GitHubAPIError(
        1,
        ("gh", "api", "repos/o/r/contents/vergil.toml?ref=main"),
        '{"message":"Not Found","status":"404"}',
        "gh: Not Found (HTTP 404)",
    )


def test_fetch_config_from_ref_success() -> None:
    import base64

    encoded = base64.b64encode(_VALID_TOML).decode()
    with patch(f"{_MODULE}.github.read_json", return_value={"content": encoded}):
        cfg = _fetch_config_from_ref("o/r", "main")
    assert cfg is not None
    assert cfg.project.primary_language == "python"


def test_fetch_config_from_ref_not_found_returns_none() -> None:
    with patch(f"{_MODULE}.github.read_json", side_effect=_not_found_error()):
        assert _fetch_config_from_ref("o/r", "main") is None


def test_fetch_config_from_ref_other_api_error_propagates() -> None:
    server_error = GitHubAPIError(
        1,
        ("gh", "api", "repos/o/r/contents/vergil.toml?ref=main"),
        '{"message":"Server Error","status":"500"}',
        "gh: Server Error (HTTP 500)",
    )
    with (
        patch(f"{_MODULE}.github.read_json", side_effect=server_error),
        pytest.raises(GitHubAPIError),
    ):
        _fetch_config_from_ref("o/r", "main")


def test_fetch_config_from_ref_non_dict_response() -> None:
    with (
        patch(f"{_MODULE}.github.read_json", return_value=[]),
        pytest.raises(RuntimeError, match="Unexpected response"),
    ):
        _fetch_config_from_ref("o/r", "main")


def test_fetch_config_from_ref_no_content_field() -> None:
    with (
        patch(f"{_MODULE}.github.read_json", return_value={"encoding": "base64"}),
        pytest.raises(RuntimeError, match="No content field"),
    ):
        _fetch_config_from_ref("o/r", "main")


# -- _resolve_config (main -> develop -> local cwd) --------------------------


def _by_ref(results: dict[str, object]) -> Callable[[str, str], object]:
    """Build a _fetch_config_from_ref side_effect from a ref->result mapping."""

    def _fake(_repo: str, ref: str) -> object:
        return results[ref]

    return _fake


def test_resolve_config_resolves_from_develop() -> None:
    cfg = _make_config()
    with patch(
        f"{_MODULE}._fetch_config_from_ref",
        side_effect=_by_ref({"develop": cfg}),
    ) as mock_fetch:
        result = _resolve_config("o/r")
    assert result is cfg
    # Only the default branch (develop) is consulted; main is never fetched —
    # under GitFlow main can't hold a vergil.toml that develop lacks.
    assert mock_fetch.call_count == 1
    assert mock_fetch.call_args.args[1] == "develop"


def test_resolve_config_falls_back_to_local_when_cwd_matches() -> None:
    cfg = _make_config()
    with (
        patch(
            f"{_MODULE}._fetch_config_from_ref",
            side_effect=_by_ref({"develop": None}),
        ),
        patch(f"{_MODULE}._cwd_matches_repo", return_value=True),
        patch(f"{_MODULE}._load_cwd_config", return_value=cfg) as mock_local,
    ):
        result = _resolve_config("o/r")
    assert result is cfg
    mock_local.assert_called_once()


def test_resolve_config_no_local_fallback_when_cwd_mismatch() -> None:
    with (
        patch(
            f"{_MODULE}._fetch_config_from_ref",
            side_effect=_by_ref({"develop": None}),
        ),
        patch(f"{_MODULE}._cwd_matches_repo", return_value=False),
        patch(f"{_MODULE}._load_cwd_config") as mock_local,
        pytest.raises(RuntimeError, match="--config"),
    ):
        _resolve_config("o/r")
    mock_local.assert_not_called()


def test_load_cwd_config_present(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "vergil.toml").write_bytes(_VALID_TOML)
    monkeypatch.chdir(tmp_path)
    cfg = _load_cwd_config()
    assert cfg is not None
    assert cfg.project.primary_language == "python"


def test_load_cwd_config_absent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    assert _load_cwd_config() is None


def test_resolve_config_errors_when_absent_everywhere() -> None:
    with (
        patch(
            f"{_MODULE}._fetch_config_from_ref",
            side_effect=_by_ref({"develop": None}),
        ),
        patch(f"{_MODULE}._cwd_matches_repo", return_value=True),
        patch(f"{_MODULE}._load_cwd_config", return_value=None),
        pytest.raises(RuntimeError) as excinfo,
    ):
        _resolve_config("o/r")
    message = str(excinfo.value)
    assert "o/r" in message
    assert "develop" in message
    assert "develop" in message
    assert "--config" in message


# -- _load_local_config -------------------------------------------------------


def test_load_local_config_success(tmp_path: Path) -> None:
    p = tmp_path / "vergil.toml"
    p.write_bytes(_VALID_TOML)
    cfg = _load_local_config(str(p))
    assert cfg.project.primary_language == "python"


# -- _audit_repo --------------------------------------------------------------


def _make_config() -> VergilConfig:
    return VergilConfig(
        project=ProjectConfig(
            repository_type="library",
            versioning_scheme="semver",
            branching_model="library-release",
            release_model="tagged-release",
            primary_language="python",
        ),
        dependencies={"vergil": "v2.0"},
        markdownlint=MarkdownlintConfig(ignore=[]),
        ci=CiConfig(versions=["3.14"], integration_tests=False),
        publish=PublishConfig(release=False, docs=True, install=None),
        container=ContainerConfig(env_prefixes=[], system_packages=[]),
        validation=ValidationConfig(container_command=DEFAULT_VALIDATION_COMMAND),
    )


def test_audit_repo_calls_pipeline() -> None:
    cfg = _make_config()
    with (
        patch(f"{_MODULE}.fetch_actual_state") as mock_fetch,
        patch(f"{_MODULE}.compute_desired_state"),
        patch(f"{_MODULE}.compute_diff", return_value=ConfigDiff(items=[])) as mock_diff,
    ):
        result = _audit_repo("o/r", cfg)
    mock_fetch.assert_called_once_with("o/r")
    mock_diff.assert_called_once()
    assert result.is_compliant()


def _desired_kwargs(mock: MagicMock) -> tuple[object, object]:
    kwargs = mock.call_args.kwargs
    return kwargs["skip_bypass"], kwargs["automation_app_id"]


def test_audit_repo_skips_bypass_for_non_automation_app(
    _hermetic_automation_app: tuple[MagicMock, MagicMock],
) -> None:
    mock_slug, mock_id = _hermetic_automation_app
    with (
        patch(f"{_MODULE}.github.is_app_mode", return_value=True),
        patch(f"{_MODULE}.identity_mode.is_automation", return_value=False),
        patch(f"{_MODULE}.fetch_actual_state"),
        patch(f"{_MODULE}.compute_desired_state") as mock_desired,
        patch(f"{_MODULE}.compute_diff", return_value=ConfigDiff(items=[])) as mock_diff,
    ):
        _audit_repo("o/r", _make_config())
    assert _desired_kwargs(mock_desired) == (True, None)
    assert mock_diff.call_args.kwargs["automation"] is False
    mock_slug.assert_not_called()
    mock_id.assert_not_called()


def test_audit_repo_human_resolves_app_id(
    _hermetic_automation_app: tuple[MagicMock, MagicMock],
) -> None:
    mock_slug, mock_id = _hermetic_automation_app
    with (
        patch(f"{_MODULE}.github.is_app_mode", return_value=False),
        patch(f"{_MODULE}.identity_mode.is_automation", return_value=False),
        patch(f"{_MODULE}.fetch_actual_state"),
        patch(f"{_MODULE}.compute_desired_state") as mock_desired,
        patch(f"{_MODULE}.compute_diff", return_value=ConfigDiff(items=[])) as mock_diff,
    ):
        _audit_repo("o/r", _make_config())
    assert _desired_kwargs(mock_desired) == (False, _APP_ID)
    assert mock_diff.call_args.kwargs["automation"] is False
    mock_slug.assert_called_once_with("o")
    mock_id.assert_called_once_with(_APP_SLUG)


def test_audit_repo_automation_manages_bypass_and_detects_unreadable() -> None:
    with (
        patch(f"{_MODULE}.github.is_app_mode", return_value=True),
        patch(f"{_MODULE}.identity_mode.is_automation", return_value=True) as mock_auto,
        patch(f"{_MODULE}.fetch_actual_state"),
        patch(f"{_MODULE}.compute_desired_state") as mock_desired,
        patch(f"{_MODULE}.compute_diff", return_value=ConfigDiff(items=[])) as mock_diff,
    ):
        _audit_repo("o/r", _make_config())
    assert _desired_kwargs(mock_desired) == (False, _APP_ID)
    assert mock_diff.call_args.kwargs["automation"] is True
    mock_auto.assert_called_once()


def test_app_id_lookup_failure_exits_two(capsys: pytest.CaptureFixture[str]) -> None:
    failure = AutomationIdentityError(
        "the org-level Actions variable VRG_AUTOMATION_APP is not set in o"
    )
    with (
        patch(f"{_MODULE}._resolve_config", return_value=_make_config()),
        patch(f"{_MODULE}.github.is_app_mode", return_value=False),
        patch(f"{_MODULE}.automation_app_slug", side_effect=failure),
        patch(f"{_MODULE}.fetch_actual_state") as mock_fetch,
        patch(f"{_MODULE}.apply_desired_state") as mock_apply,
    ):
        code = main(["apply", "--repo", "o/r"])
    assert code == 2
    mock_fetch.assert_not_called()
    mock_apply.assert_not_called()
    assert "VRG_AUTOMATION_APP is not set in o" in capsys.readouterr().err


def _fetch_with_empty_bypass() -> FetchResult:
    """A repo in sync but for Tag protection's bypass list, which reads back empty."""
    state = compute_desired_state(
        _make_config(),
        skip_bypass=False,
        automation_app_id=_APP_ID,
    )
    for rs in state.rulesets:
        if rs.name == "Tag protection":
            rs.bypass_actors = []
    return FetchResult(state=state)


def test_unreadable_bypass_stops_apply_before_any_write(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Under the automation identity an empty read of a non-empty desired bypass
    # list is unreadable: nothing is converged (epic vergil-project/.github#1064).
    with (
        patch(f"{_MODULE}._resolve_config", return_value=_make_config()),
        patch(f"{_MODULE}.github.is_app_mode", return_value=True),
        patch(f"{_MODULE}.identity_mode.is_automation", return_value=True),
        patch(f"{_MODULE}.fetch_actual_state", return_value=_fetch_with_empty_bypass()),
        patch(f"{_MODULE}.apply_desired_state") as mock_apply,
        patch("vergil_tooling.lib.github_config.github.write_json") as mock_write,
        patch("vergil_tooling.lib.github_config.github.delete") as mock_delete,
    ):
        code = main(["apply", "--repo", "o/r"])
    assert code == 2
    mock_apply.assert_not_called()
    mock_write.assert_not_called()
    mock_delete.assert_not_called()
    captured = capsys.readouterr()
    assert "o/r: NOT FULLY AUDITED" in captured.out
    assert (
        "rulesets.Tag protection.bypass_actors: not checked (read back empty under the "
        "automation identity, so unreadable; needs administration=write)" in captured.out
    )
    assert "Refusing to apply: Could not fully audit o/r: 1 setting(s) not checked" in (
        captured.err
    )


def test_human_apply_converges_emptied_bypass_list() -> None:
    # The same read for a human run is drift, and apply converges it.
    with (
        patch(f"{_MODULE}._resolve_config", return_value=_make_config()),
        patch(f"{_MODULE}.github.is_app_mode", return_value=False),
        patch(f"{_MODULE}.fetch_actual_state", return_value=_fetch_with_empty_bypass()),
        patch(f"{_MODULE}._fetch_ci_workflow", return_value="ci"),
        patch(f"{_MODULE}.assert_ci_gates_producible"),
        patch(f"{_MODULE}.apply_desired_state", return_value=[]) as mock_apply,
    ):
        code = main(["apply", "--repo", "o/r"])
    assert code == 0
    desired = mock_apply.call_args.args[1]
    tag = next(rs for rs in desired.rulesets if rs.name == "Tag protection")
    assert tag.bypass_actors == [
        {"actor_id": 5, "actor_type": "RepositoryRole", "bypass_mode": "always"},
        {"actor_id": _APP_ID, "actor_type": "Integration", "bypass_mode": "always"},
    ]


def _fetch_with_legacy_ci_gates() -> FetchResult:
    """A repo in sync but still on the shared ``CI gates`` ruleset (pre-split)."""
    state = compute_desired_state(
        _make_config(),
        skip_bypass=False,
        automation_app_id=_APP_ID,
    )
    develop = next(rs for rs in state.rulesets if rs.name == "CI gates (develop)")
    legacy = dataclasses.replace(
        develop, name="CI gates", ref_include=["refs/heads/main", "refs/heads/develop"]
    )
    state.rulesets = [rs for rs in state.rulesets if not rs.name.startswith("CI gates")]
    state.rulesets.append(legacy)
    return FetchResult(state=state)


def test_repo_config_reports_both(capsys: pytest.CaptureFixture[str]) -> None:
    """The audit of a repo still on the shared ruleset names it as replaced by
    the develop and main pair, and reports both as missing (spec §6.1)."""
    with (
        patch(f"{_MODULE}._cwd_matches_repo", return_value=True),
        patch(f"{_MODULE}.audit_local_config", return_value=_mock_local_compliant()),
        patch(f"{_MODULE}._resolve_repo", return_value="o/r"),
        patch(f"{_MODULE}._resolve_config", return_value=_make_config()),
        patch(f"{_MODULE}.github.is_app_mode", return_value=False),
        patch(f"{_MODULE}.fetch_actual_state", return_value=_fetch_with_legacy_ci_gates()),
    ):
        main(["audit", "--repo", "o/r"])
    output = capsys.readouterr().out
    assert "o/r: NON-COMPLIANT" in output
    assert (
        "rulesets.CI gates: expected=\"absent (replaced by 'CI gates (develop)' and "
        "'CI gates (main)')\", actual='present'" in output
    )
    for name in ("CI gates (develop)", "CI gates (main)"):
        assert f"rulesets.{name}: expected='present', actual='missing'" in output
        assert (
            f"rulesets.{name}.missing_ci_gates_ruleset: expected='desired', actual='missing'"
            in output
        )


def test_repo_config_apply_writes_both() -> None:
    """``apply`` checks and writes both CI-gates rulesets, and not the legacy one."""
    with (
        patch(f"{_MODULE}.github.read_json", return_value=_ci_contents(_ALL_CI_JOBS)),
        patch(f"{_MODULE}.apply_desired_state", return_value=[]) as mock_apply,
    ):
        _apply_repo("o/r", _make_config())
    desired = mock_apply.call_args.args[1]
    gates = [rs.name for rs in desired.rulesets if rs.name.startswith("CI gates")]
    assert gates == ["CI gates (develop)", "CI gates (main)"]


# -- _apply_repo --------------------------------------------------------------


def test_apply_repo_never_skips_bypass(
    _hermetic_automation_app: tuple[MagicMock, MagicMock],
) -> None:
    # The rulesets are written whole, so even an App run resolves the App ID.
    mock_slug, _ = _hermetic_automation_app
    with (
        patch(f"{_MODULE}.github.is_app_mode", return_value=True),
        patch(f"{_MODULE}.compute_desired_state") as mock_desired,
        patch(f"{_MODULE}._fetch_ci_workflow", return_value="ci"),
        patch(f"{_MODULE}.assert_ci_gates_producible"),
        patch(f"{_MODULE}.apply_desired_state", return_value=[]),
    ):
        _apply_repo("o/r", _make_config())
    assert _desired_kwargs(mock_desired) == (False, _APP_ID)
    mock_slug.assert_called_once_with("o")


def test_apply_repo_calls_pipeline() -> None:
    cfg = _make_config()
    with (
        patch(f"{_MODULE}.fetch_actual_state") as mock_fetch,
        patch(f"{_MODULE}.compute_desired_state"),
        patch(f"{_MODULE}._fetch_ci_workflow", return_value="ci") as mock_ci,
        patch(f"{_MODULE}.assert_ci_gates_producible") as mock_guard,
        patch(f"{_MODULE}.apply_desired_state", return_value=[]) as mock_apply,
    ):
        result = _apply_repo("o/r", cfg)
    # The desired state no longer depends on the repo's visibility or owner, so
    # apply reads nothing of the actual state before writing it.
    mock_fetch.assert_not_called()
    mock_ci.assert_called_once_with("o/r", "develop")
    mock_guard.assert_called_once()
    mock_apply.assert_called_once()
    assert result == []


# -- _apply_repo: CI-gates producibility guard on the sync path (#2788) -------


def _ci_contents(jobs: list[str]) -> dict[str, object]:
    """A contents-API response for a ci.yml calling the named reusable workflows."""
    import base64

    reusable = {
        "audit": "ci-audit.yml",
        "quality": "ci-quality.yml",
        "security": "ci-security.yml",
        "docs": "ci-docs.yml",
        "test": "ci-test.yml",
        "version": "ci-version-bump.yml",
    }
    lines = ["name: CI\n", "on:\n", "  pull_request:\n", "jobs:\n"]
    for job in jobs:
        lines.append(f"  {job}:\n")
        lines.append(
            f"    uses: vergil-project/vergil-actions/.github/workflows/{reusable[job]}@v2.1\n"
        )
    return {"content": base64.b64encode("".join(lines).encode()).decode()}


_ALL_CI_JOBS = ["audit", "quality", "security", "docs", "test", "version"]


def test_apply_repo_applies_when_ci_yml_emits_every_required_gate() -> None:
    with (
        patch(f"{_MODULE}.github.read_json", return_value=_ci_contents(_ALL_CI_JOBS)) as mock_read,
        patch(f"{_MODULE}.apply_desired_state", return_value=[]) as mock_apply,
    ):
        assert _apply_repo("o/r", _make_config()) == []
    mock_read.assert_called_once_with(
        "api", "repos/o/r/contents/.github/workflows/ci.yml?ref=develop"
    )
    mock_apply.assert_called_once()


def test_apply_repo_refuses_unproducible_required_gate() -> None:
    """The docs incident: the ruleset requires `docs / docs` but the committed
    ci.yml has no docs job on pull_request — refuse before writing anything."""
    jobs = [j for j in _ALL_CI_JOBS if j != "docs"]
    with (
        patch(f"{_MODULE}.github.read_json", return_value=_ci_contents(jobs)),
        patch(f"{_MODULE}.apply_desired_state") as mock_apply,
        pytest.raises(RuntimeError) as exc,
    ):
        _apply_repo("o/r", _make_config())
    mock_apply.assert_not_called()
    assert "o/r@develop:.github/workflows/ci.yml never emits" in str(exc.value)
    assert "docs / docs" in str(exc.value)


def test_apply_repo_refuses_when_ci_yml_absent() -> None:
    not_found = GitHubAPIError(
        1,
        ("gh", "api", "repos/o/r/contents/.github/workflows/ci.yml?ref=develop"),
        '{"message":"Not Found","status":"404"}',
        "gh: Not Found (HTTP 404)",
    )
    with (
        patch(f"{_MODULE}.github.read_json", side_effect=not_found),
        patch(f"{_MODULE}.apply_desired_state") as mock_apply,
        pytest.raises(RuntimeError, match=r"\.github/workflows/ci\.yml is absent"),
    ):
        _apply_repo("o/r", _make_config())
    mock_apply.assert_not_called()


def test_apply_repo_ci_yml_fetch_other_error_propagates() -> None:
    server_error = GitHubAPIError(
        1,
        ("gh", "api", "repos/o/r/contents/.github/workflows/ci.yml?ref=develop"),
        '{"message":"Server Error","status":"500"}',
        "gh: Server Error (HTTP 500)",
    )
    with (
        patch(f"{_MODULE}.github.read_json", side_effect=server_error),
        patch(f"{_MODULE}.apply_desired_state") as mock_apply,
        pytest.raises(GitHubAPIError),
    ):
        _apply_repo("o/r", _make_config())
    mock_apply.assert_not_called()


def test_main_apply_refusal_exits_nonzero(capsys: pytest.CaptureFixture[str]) -> None:
    """A producibility refusal surfaces as a clean error and exit 1, not a traceback."""
    jobs = [j for j in _ALL_CI_JOBS if j != "docs"]
    with (
        patch(f"{_MODULE}.github.current_repo", return_value="o/r"),
        patch(f"{_MODULE}.audit_local_config", return_value=_mock_local_compliant()),
        patch(f"{_MODULE}._resolve_config", return_value=_make_config()),
        patch(f"{_MODULE}._audit_repo", return_value=_mock_github_noncompliant()),
        patch(f"{_MODULE}.github.read_json", return_value=_ci_contents(jobs)),
        patch(f"{_MODULE}.apply_desired_state") as mock_apply,
    ):
        assert main(["apply", "--repo", "o/r"]) == 1
    mock_apply.assert_not_called()
    assert "docs / docs" in capsys.readouterr().err


# -- Managed-file checks read a fresh clone of develop (epic .github#1064) ----


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ("git", *args), cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def develop_origin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A bare origin whose develop holds ``marker`` = ``develop``, cloned through
    the real ``clone_develop`` (its URL pointed at this local origin)."""
    for var in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{var}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{var}_EMAIL", "test@example.com")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", "-b", "develop", str(origin))
    seed = tmp_path / "seed"
    _git(tmp_path, "clone", "-q", str(origin), str(seed))
    _git(seed, "checkout", "-q", "-b", "develop")
    (seed / "marker").write_text("develop\n")
    _git(seed, "add", "marker")
    _git(seed, "commit", "-qm", "seed")
    _git(seed, "push", "-q", "origin", "develop")
    monkeypatch.setattr(develop_clone, "clone_url", lambda _repo: origin.as_uri())
    return seed


def _recording_local_audit(seen: list[tuple[Path, str]]) -> Callable[[Path], ConfigDiff]:
    def _audit(repo_root: Path) -> ConfigDiff:
        seen.append((repo_root, (repo_root / "marker").read_text()))
        return _mock_local_compliant()

    return _audit


def _github_side() -> contextlib.ExitStack:
    stack = contextlib.ExitStack()
    stack.enter_context(patch(f"{_MODULE}._resolve_config"))
    stack.enter_context(patch(f"{_MODULE}._audit_repo", return_value=_mock_github_compliant()))
    return stack


def test_audit_reads_develop_not_cwd(develop_origin: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A dirty checkout of the repo as cwd does not change what is audited."""
    (develop_origin / "marker").write_text("dirty working tree\n")
    monkeypatch.chdir(develop_origin)
    seen: list[tuple[Path, str]] = []
    with (
        patch(f"{_MODULE}.clone_develop", side_effect=develop_clone.clone_develop),
        patch(f"{_MODULE}.audit_local_config", side_effect=_recording_local_audit(seen)),
        patch(f"{_MODULE}.github.current_repo", return_value="o/r"),
        _github_side(),
    ):
        result = main(["audit"])
    assert result == 0
    assert len(seen) == 1
    root, marker = seen[0]
    assert marker == "develop\n"
    assert root != develop_origin
    assert root != Path.cwd()


def test_audit_runs_without_checkout(
    develop_origin: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """--repo from an unrelated, non-git cwd still audits the repo's files."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    seen: list[tuple[Path, str]] = []
    with (
        patch(f"{_MODULE}.clone_develop", side_effect=develop_clone.clone_develop),
        patch(f"{_MODULE}.audit_local_config", side_effect=_recording_local_audit(seen)),
        patch(
            f"{_MODULE}.github.current_repo",
            side_effect=subprocess.CalledProcessError(1, "gh"),
        ),
        _github_side(),
    ):
        result = main(["audit", "--repo", "other/repo"])
    assert result == 0
    assert [marker for _root, marker in seen] == ["develop\n"]
    captured = capsys.readouterr()
    assert "local: compliant" in captured.out
    assert "skipped" not in captured.out
    assert "WARNING" not in captured.err


@pytest.mark.parametrize("command", ["audit", "diff", "apply"])
def test_local_noncompliance_from_clone_is_reported(command: str) -> None:
    """Every subcommand runs the clone's checks; drift there fails audit and apply."""
    with (
        patch(f"{_MODULE}.audit_local_config", return_value=_mock_local_noncompliant()),
        patch(f"{_MODULE}._apply_repo", return_value=[]),
        _github_side(),
    ):
        result = main([command, "--repo", "o/r"])
    assert result == (0 if command == "diff" else 1)


def test_clone_removed_after_run(develop_origin: Path) -> None:
    seen: list[tuple[Path, str]] = []
    with (
        patch(f"{_MODULE}.clone_develop", side_effect=develop_clone.clone_develop),
        patch(f"{_MODULE}.audit_local_config", side_effect=_recording_local_audit(seen)),
        _github_side(),
    ):
        assert main(["audit", "--repo", "o/r"]) == 0
    root = seen[0][0]
    assert not root.exists()
    assert not root.parent.exists()


def test_clone_failure_exits_2_naming_repo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A clone that fails means the audit could not complete: exit 2, naming the
    repo, with no GitHub-side audit and no false 'non-compliant' verdict."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    missing = tmp_path / "missing.git"
    monkeypatch.setattr(develop_clone, "clone_url", lambda _repo: missing.as_uri())
    with (
        patch(f"{_MODULE}.clone_develop", side_effect=develop_clone.clone_develop),
        patch(f"{_MODULE}.audit_local_config") as mock_local,
        patch(f"{_MODULE}._resolve_config") as mock_config,
        patch(f"{_MODULE}._audit_repo") as mock_audit,
    ):
        result = main(["audit", "--repo", "other/repo"])
    assert result == 2
    mock_local.assert_not_called()
    mock_config.assert_not_called()
    mock_audit.assert_not_called()
    err = capsys.readouterr().err
    assert "Could not clone the 'develop' branch of other/repo" in err
    assert "Traceback" not in err


# -- Issue #1210: delta output for status check mismatches -------------------


def test_print_diff_shows_delta_for_rules_mismatch(
    capsys: pytest.CaptureFixture[str],
) -> None:
    expected_rules: list[dict[str, object]] = [
        {
            "type": "required_status_checks",
            "parameters": {
                "strict_required_status_checks_policy": True,
                "required_status_checks": [
                    {"context": "quality / common", "integration_id": 15368},
                ],
            },
        },
    ]
    actual_rules: list[dict[str, object]] = [
        {
            "type": "required_status_checks",
            "parameters": {
                "strict_required_status_checks_policy": True,
                "required_status_checks": [
                    {"context": "quality / common", "integration_id": 15368},
                    {"context": "CodeQL", "integration_id": 57789},
                ],
            },
        },
    ]
    diff = ConfigDiff(
        items=[
            DiffItem(
                field="rulesets.CI gates (develop).rules",
                expected=expected_rules,
                actual=actual_rules,
            )
        ]
    )
    with (
        patch(f"{_MODULE}._cwd_matches_repo", return_value=True),
        patch(f"{_MODULE}.audit_local_config", return_value=_mock_local_compliant()),
        patch(f"{_MODULE}._audit_repo", return_value=diff),
        patch(f"{_MODULE}._resolve_repo", return_value="o/r"),
        patch(f"{_MODULE}._resolve_config"),
    ):
        main(["audit", "--repo", "o/r"])
    output = capsys.readouterr().out
    assert "extra (1)" in output
    assert "CodeQL (integration_id: 57789)" in output
    assert "missing (0)" in output


def test_print_local_diff_shows_delta_for_rules_mismatch(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from vergil_tooling.bin.vrg_github_repo_config import print_local_diff

    expected_rules: list[dict[str, object]] = [
        {
            "type": "required_status_checks",
            "parameters": {
                "strict_required_status_checks_policy": True,
                "required_status_checks": [
                    {"context": "quality / common", "integration_id": 15368},
                    {"context": "security / trivy", "integration_id": 15368},
                ],
            },
        },
    ]
    actual_rules: list[dict[str, object]] = [
        {
            "type": "required_status_checks",
            "parameters": {
                "strict_required_status_checks_policy": True,
                "required_status_checks": [
                    {"context": "quality / common", "integration_id": 15368},
                ],
            },
        },
    ]
    diff = ConfigDiff(
        items=[
            DiffItem(
                field="rulesets.CI gates (develop).rules",
                expected=expected_rules,
                actual=actual_rules,
            )
        ]
    )
    print_local_diff(diff)
    output = capsys.readouterr().out
    assert "missing (1)" in output
    assert "security / trivy (integration_id: 15368)" in output
    assert "extra (0)" in output


def test_print_diff_falls_back_for_rules_without_status_checks(
    capsys: pytest.CaptureFixture[str],
) -> None:
    expected_rules: list[dict[str, object]] = [{"type": "deletion"}]
    actual_rules: list[dict[str, object]] = [
        {"type": "deletion"},
        {"type": "non_fast_forward"},
    ]
    diff = ConfigDiff(
        items=[
            DiffItem(
                field="rulesets.Branch protection.rules",
                expected=expected_rules,
                actual=actual_rules,
            )
        ]
    )
    with (
        patch(f"{_MODULE}._cwd_matches_repo", return_value=True),
        patch(f"{_MODULE}.audit_local_config", return_value=_mock_local_compliant()),
        patch(f"{_MODULE}._audit_repo", return_value=diff),
        patch(f"{_MODULE}._resolve_repo", return_value="o/r"),
        patch(f"{_MODULE}._resolve_config"),
    ):
        main(["audit", "--repo", "o/r"])
    output = capsys.readouterr().out
    assert "expected=" in output
    assert "actual=" in output


def test_print_diff_falls_back_for_non_rules_field(
    capsys: pytest.CaptureFixture[str],
) -> None:
    diff = ConfigDiff(
        items=[DiffItem(field="repo_settings.allow_auto_merge", expected=False, actual=True)]
    )
    with (
        patch(f"{_MODULE}._cwd_matches_repo", return_value=True),
        patch(f"{_MODULE}.audit_local_config", return_value=_mock_local_compliant()),
        patch(f"{_MODULE}._audit_repo", return_value=diff),
        patch(f"{_MODULE}._resolve_repo", return_value="o/r"),
        patch(f"{_MODULE}._resolve_config"),
    ):
        main(["audit", "--repo", "o/r"])
    output = capsys.readouterr().out
    assert "expected=False, actual=True" in output


# -- Issue #1288: bypass_actors skipped in App mode ---------------------------


def test_audit_prints_skipped_bypass_actors(capsys: pytest.CaptureFixture[str]) -> None:
    diff = ConfigDiff(
        items=[],
        skipped=[
            "rulesets.Tag protection.bypass_actors",
            "rulesets.Branch protection.bypass_actors",
            "rulesets.CI gates (develop).bypass_actors",
        ],
    )
    with (
        patch(f"{_MODULE}._cwd_matches_repo", return_value=True),
        patch(f"{_MODULE}.audit_local_config", return_value=_mock_local_compliant()),
        patch(f"{_MODULE}._audit_repo", return_value=diff),
        patch(f"{_MODULE}._resolve_repo", return_value="o/r"),
        patch(f"{_MODULE}._resolve_config"),
    ):
        result = main(["audit", "--repo", "o/r"])
    assert result == 0
    output = capsys.readouterr().out
    assert "bypass_actors: skipped" in output
    assert "GitHub App credentials" in output


# -- App-token scoping (#3220) ------------------------------------------------


@pytest.mark.parametrize("cwd_org", [None, "cwd-org"], ids=["outside-repo", "other-org"])
def test_token_minted_for_repo_owner(fake_app: FakeApp, cwd_org: str | None) -> None:
    """Config resolution, audit and apply all run under the --repo owner's token."""
    fake_app.cwd_org = cwd_org
    owners: list[str] = []

    def _record(result: object) -> Callable[..., object]:
        def _call(*_args: object, **_kwargs: object) -> object:
            owners.append(fake_app.token_owner())
            return result

        return _call

    with (
        patch(f"{_MODULE}._cwd_matches_repo", return_value=False),
        patch(f"{_MODULE}._resolve_config", side_effect=_record(object())),
        patch(f"{_MODULE}._audit_repo", side_effect=_record(_mock_github_noncompliant())),
        patch(f"{_MODULE}._apply_repo", side_effect=_record([])),
    ):
        result = main(["apply", "--repo", "target-org/r"])
    assert result == 0
    assert owners == ["target-org", "target-org", "target-org"]


def test_default_repo_mints_for_resolved_repo_owner(fake_app: FakeApp) -> None:
    """Without --repo the cwd repo is the target, so its owner's token is used."""
    fake_app.cwd_org = "cwd-org"
    owners: list[str] = []

    def _audit(*_args: object, **_kwargs: object) -> ConfigDiff:
        owners.append(fake_app.token_owner())
        return _mock_github_compliant()

    with (
        patch(f"{_MODULE}.audit_local_config", return_value=_mock_local_compliant()),
        patch(f"{_MODULE}.github.current_repo", return_value="cwd-org/here"),
        patch(f"{_MODULE}._resolve_config"),
        patch(f"{_MODULE}._audit_repo", side_effect=_audit),
    ):
        result = main(["audit"])
    assert result == 0
    assert owners == ["cwd-org"]


def test_missing_installation_for_repo_owner_exits_two(
    fake_app: FakeApp, capsys: pytest.CaptureFixture[str]
) -> None:
    """An uninstalled --repo owner means the audit could not complete (exit 2),
    not a false 'non-compliant' exit 1, and never an ambient-auth fallback."""
    fake_app.cwd_org = "cwd-org"

    def _first_gh_call(*_args: object) -> object:
        return fake_app.token_owner()

    with (
        patch(f"{_MODULE}._cwd_matches_repo", return_value=False),
        patch(f"{_MODULE}._resolve_config", side_effect=_first_gh_call),
        patch(f"{_MODULE}._audit_repo") as mock_audit,
    ):
        result = main(["audit", "--repo", "lonely-org/r"])
    assert result == 2
    mock_audit.assert_not_called()
    err = capsys.readouterr().err
    assert "Could not audit lonely-org/r" in err
    assert "no installation for owner 'lonely-org'" in err


def test_app_auth_failure_exits_two(capsys: pytest.CaptureFixture[str]) -> None:
    """A failed App token mint is could-not-complete (exit 2), not exit 1."""
    failure = github.AppAuthError("o", "12345", Path("/k/app.pem"), "bad key")
    with (
        patch(f"{_MODULE}._cwd_matches_repo", return_value=False),
        patch(f"{_MODULE}._resolve_config", side_effect=failure),
    ):
        result = main(["audit", "--repo", "o/r"])
    assert result == 2
    err = capsys.readouterr().err
    assert "Could not audit o/r" in err
    assert "GitHub App authentication failed for owner 'o'" in err


def test_config_resolution_api_error_exits_two(capsys: pytest.CaptureFixture[str]) -> None:
    """A non-404 API error fetching vergil.toml is could-not-complete (exit 2)."""
    api_error = GitHubAPIError(1, ("gh", "api"), "", "gh: Server Error (HTTP 500)")
    with (
        patch(f"{_MODULE}._cwd_matches_repo", return_value=False),
        patch(f"{_MODULE}._resolve_config", side_effect=api_error),
        patch(f"{_MODULE}._audit_repo") as mock_audit,
    ):
        result = main(["audit", "--repo", "o/r"])
    assert result == 2
    mock_audit.assert_not_called()
    err = capsys.readouterr().err
    assert "Could not resolve vergil.toml for o/r" in err
    assert "HTTP 500" in err
    assert "Traceback" not in err


def _apply_notice(command: str) -> str:
    """The stderr line ``apply``, and only ``apply``, starts with."""
    return f"{APPLY_DEPRECATION}\n" if command == "apply" else ""


_WINDOW_ERROR = (
    "[ci].versions pins 1.25, which is not in the go window (1.27, 1.26). "
    "Fix: remove it from [ci].versions or update the pin to a window version"
)


@pytest.mark.parametrize("command", ["audit", "diff", "apply"])
def test_version_window_error_in_audit_exits_two_on_one_line(
    command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """A [ci].versions pin outside the window is one ERROR line and exit 2 (#3670)."""
    config = _make_config()
    # Integration tests on: the desired CI-gates ruleset resolves the versions.
    config.ci.integration_tests = True
    with (
        patch(f"{_MODULE}._cwd_matches_repo", return_value=False),
        patch(f"{_MODULE}._resolve_config", return_value=config),
        patch(f"{_MODULE}.fetch_actual_state"),
        patch(
            "vergil_tooling.lib.versions.resolve.resolve_config",
            side_effect=ResolutionError(_WINDOW_ERROR),
        ),
        patch(f"{_MODULE}._apply_repo") as mock_apply,
    ):
        result = main([command, "--repo", "o/r"])
    assert result == 2
    mock_apply.assert_not_called()
    err = capsys.readouterr().err
    assert "Traceback" not in err
    assert err == _apply_notice(command) + (
        f"ERROR: Could not resolve the CI versions for o/r: {_WINDOW_ERROR}\n"
    )
    assert err.count("ERROR:") == 1


def test_version_window_error_in_apply_exits_two_on_one_line(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The same failure raised while applying is reported the same way (#3670)."""
    command = "apply"
    with (
        patch(f"{_MODULE}._cwd_matches_repo", return_value=False),
        patch(f"{_MODULE}._resolve_config", return_value=_make_config()),
        patch(f"{_MODULE}._audit_repo", return_value=_mock_github_noncompliant()),
        patch(f"{_MODULE}._apply_repo", side_effect=ResolutionError(_WINDOW_ERROR)),
    ):
        result = main(["apply", "--repo", "o/r"])
    assert result == 2
    err = capsys.readouterr().err
    assert "Traceback" not in err
    assert err == _apply_notice(command) + (
        f"ERROR: Could not resolve the CI versions for o/r: {_WINDOW_ERROR}\n"
    )
    assert err.count("ERROR:") == 1


# -- Undeclared ruleset parameters (#3548) ------------------------------------


def _mock_github_undeclared(*, with_items: bool = False) -> ConfigDiff:
    items = (
        [DiffItem(field="repo_settings.allow_auto_merge", expected=False, actual=True)]
        if with_items
        else []
    )
    return ConfigDiff(
        items=items,
        undeclared=[
            UndeclaredParam(
                ruleset="Branch protection",
                rule_type="pull_request",
                key="require_brand_new_knob",
                value=True,
            )
        ],
    )


def test_audit_undeclared_parameter_is_noncompliant_and_actionable(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with (
        patch(f"{_MODULE}._cwd_matches_repo", return_value=True),
        patch(f"{_MODULE}.audit_local_config", return_value=_mock_local_compliant()),
        patch(f"{_MODULE}._audit_repo", return_value=_mock_github_undeclared()),
        patch(f"{_MODULE}._resolve_repo", return_value="o/r"),
        patch(f"{_MODULE}._resolve_config"),
    ):
        assert main(["audit", "--repo", "o/r"]) == 1
    out = capsys.readouterr().out
    assert "o/r: NON-COMPLIANT (1 issues)" in out
    assert "UNDECLARED PARAMETER" in out
    assert "rulesets.Branch protection rule 'pull_request'" in out
    assert "'require_brand_new_knob' = True" in out
    assert "Declare it on or off in the desired ruleset" in out
    assert "_STRIP_RULE_PARAMS" in out


def test_audit_counts_undeclared_with_value_items(capsys: pytest.CaptureFixture[str]) -> None:
    with (
        patch(f"{_MODULE}._cwd_matches_repo", return_value=True),
        patch(f"{_MODULE}.audit_local_config", return_value=_mock_local_compliant()),
        patch(f"{_MODULE}._audit_repo", return_value=_mock_github_undeclared(with_items=True)),
        patch(f"{_MODULE}._resolve_repo", return_value="o/r"),
        patch(f"{_MODULE}._resolve_config"),
    ):
        assert main(["audit", "--repo", "o/r"]) == 1
    out = capsys.readouterr().out
    assert "o/r: NON-COMPLIANT (2 issues)" in out
    assert "repo_settings.allow_auto_merge" in out


def test_apply_only_undeclared_skips_write_and_fails(capsys: pytest.CaptureFixture[str]) -> None:
    # apply cannot converge an undeclared parameter: the PUT omits the key and
    # GitHub re-applies its default, so nothing is written and the run fails.
    with (
        patch(f"{_MODULE}._cwd_matches_repo", return_value=True),
        patch(f"{_MODULE}.audit_local_config", return_value=_mock_local_compliant()),
        patch(f"{_MODULE}._audit_repo", return_value=_mock_github_undeclared()),
        patch(f"{_MODULE}._resolve_repo", return_value="o/r"),
        patch(f"{_MODULE}._resolve_config"),
        patch(f"{_MODULE}._apply_repo") as mock_apply,
    ):
        assert main(["apply", "--repo", "o/r"]) == 1
    mock_apply.assert_not_called()
    out = capsys.readouterr().out
    assert "apply cannot resolve 1 undeclared ruleset parameter(s)" in out


def test_apply_with_undeclared_still_converges_value_drift(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with (
        patch(f"{_MODULE}._cwd_matches_repo", return_value=True),
        patch(f"{_MODULE}.audit_local_config", return_value=_mock_local_compliant()),
        patch(f"{_MODULE}._audit_repo", return_value=_mock_github_undeclared(with_items=True)),
        patch(f"{_MODULE}._resolve_repo", return_value="o/r"),
        patch(f"{_MODULE}._resolve_config"),
        patch(f"{_MODULE}._apply_repo", return_value=[]) as mock_apply,
    ):
        assert main(["apply", "--repo", "o/r"]) == 1
    mock_apply.assert_called_once()
    out = capsys.readouterr().out
    assert "o/r: applied" in out
    assert "apply cannot resolve 1 undeclared ruleset parameter(s)" in out


# -- _cwd_matches_repo (the vergil.toml bootstrap fallback's gate) -----------


_GH_ORIGIN = "https://github.com/o/r.git"


def _git_checkout(path: Path, *remotes: tuple[str, str]) -> Path:
    """Create a git checkout at *path* with the given ``(name, url)`` remotes."""
    subprocess.run(["git", "init", "-q"], cwd=path, check=True, capture_output=True)  # noqa: S607
    for name, url in remotes:
        subprocess.run(  # noqa: S603
            ["git", "remote", "add", name, url],  # noqa: S607
            cwd=path,
            check=True,
            capture_output=True,
        )
    return path


@pytest.mark.parametrize(
    ("origin", "expected"),
    [
        (_GH_ORIGIN, True),
        ("git@github.com:O/R.git", True),
        ("https://github.com/o/other.git", False),
        ("https://github.com/other/r.git", False),
        ("https://gitlab.com/o/r.git", False),
    ],
)
def test_cwd_matches_repo_compares_origin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, origin: str, *, expected: bool
) -> None:
    monkeypatch.chdir(_git_checkout(tmp_path, ("origin", origin)))
    assert _cwd_matches_repo("o/r") is expected


def test_cwd_matches_repo_false_outside_a_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    assert _cwd_matches_repo("o/r") is False


def test_cwd_matches_repo_false_without_an_origin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(_git_checkout(tmp_path, ("upstream", _GH_ORIGIN)))
    assert _cwd_matches_repo("o/r") is False


def test_cwd_matches_repo_needs_no_gh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(_git_checkout(tmp_path, ("origin", _GH_ORIGIN)))
    with patch(f"{_MODULE}.github.current_repo") as mock_current:
        assert _cwd_matches_repo("o/r") is True
    mock_current.assert_not_called()


_DUBIOUS = "fatal: detected dubious ownership in repository at '/src'\n"


def test_cwd_matches_repo_propagates_an_unexpected_git_error() -> None:
    failed = subprocess.CompletedProcess(["git"], 128, stdout="", stderr=_DUBIOUS)
    with (
        patch(f"{_MODULE}.subprocess.run", return_value=failed) as mock_run,
        pytest.raises(RuntimeError, match="detected dubious ownership"),
    ):
        _cwd_matches_repo("o/r")
    assert mock_run.call_args.kwargs["env"]["LC_ALL"] == "C"


def test_cwd_matches_repo_names_a_silent_git_failure() -> None:
    failed = subprocess.CompletedProcess(["git"], 1, stdout="", stderr="")
    with (
        patch(f"{_MODULE}.subprocess.run", return_value=failed),
        pytest.raises(RuntimeError, match="git exited 1 with no message"),
    ):
        _cwd_matches_repo("o/r")


def test_apply_reports_a_cwd_check_failure(capsys: pytest.CaptureFixture[str]) -> None:
    failed = subprocess.CompletedProcess(["git"], 128, stdout="", stderr=_DUBIOUS)
    with (
        patch(f"{_MODULE}._fetch_config_from_ref", side_effect=_by_ref({"develop": None})),
        patch(f"{_MODULE}.subprocess.run", return_value=failed),
        patch(f"{_MODULE}._load_cwd_config") as mock_local,
    ):
        code = _audit_and_apply(
            argparse.Namespace(config=None, command="apply"), "o/r", local_compliant=True
        )
    assert code == 2
    assert "detected dubious ownership" in capsys.readouterr().err
    mock_local.assert_not_called()


# -- update (epic vergil-project/.github#1064, Task 6) ------------------------


_PR_URL = "https://github.com/o/r/pull/9"
_HUMAN_LOGIN = "hand-runner"
_JOB_WORDING = "The repo-config sync job opened it and watches it until it merges"


def _merged(*_args: object, **_kwargs: object) -> SyncResult:
    return SyncResult(status="merged", pr_url=_PR_URL)


def _in_sync(*_args: object, **_kwargs: object) -> SyncResult:
    return SyncResult(status="in_sync", pr_url=None)


def _update_env(
    *,
    mode: IdentityMode = IdentityMode.HUMAN,
    github_diff: ConfigDiff | None = None,
    sync: Callable[..., SyncResult] = _merged,
    fixers: list[Callable[[Path], bool]] | None = None,
) -> tuple[contextlib.ExitStack, dict[str, MagicMock | AsyncMock]]:
    """Patch ``update``'s collaborators: the identity, the GitHub side and the PR.

    The managed-file side uses the hermetic clone and audit unless a test
    patches them again; *fixers* replaces :data:`FIXERS` (empty by default,
    since the hermetic clone is an empty directory).
    """
    stack = contextlib.ExitStack()
    stack.enter_context(patch(f"{_MODULE}.identity_mode.current_mode", return_value=mode))
    stack.enter_context(patch(f"{_MODULE}.automation_identity.env_slug", return_value=_APP_SLUG))
    stack.enter_context(patch(f"{_MODULE}._resolve_config"))
    stack.enter_context(patch(f"{_MODULE}.FIXERS", [] if fixers is None else fixers))
    mocks = {
        "login": stack.enter_context(
            patch(f"{_MODULE}.github.read_output", return_value=_HUMAN_LOGIN)
        ),
        "audit": stack.enter_context(
            patch(
                f"{_MODULE}._audit_repo",
                return_value=_mock_github_compliant() if github_diff is None else github_diff,
            )
        ),
        "apply": stack.enter_context(patch(f"{_MODULE}._apply_repo", return_value=[])),
        "sync": stack.enter_context(patch(f"{_MODULE}.open_sync_pr", side_effect=sync)),
    }
    return stack, mocks


def test_parse_update_single_repo() -> None:
    args = parse_args(["update", "--repo", "o/r", "--config", "v.toml"])
    assert (args.command, args.repo, args.config) == ("update", "o/r", "v.toml")


@pytest.mark.parametrize("mode", [IdentityMode.USER, IdentityMode.AUDIT])
def test_update_refuses_agent_modes(mode: IdentityMode, capsys: pytest.CaptureFixture[str]) -> None:
    stack, mocks = _update_env(mode=mode)
    with stack, patch(f"{_MODULE}.clone_develop") as mock_clone:
        assert main(["update", "--repo", "o/r"]) == 2
    mocks["audit"].assert_not_called()
    mocks["apply"].assert_not_called()
    mocks["sync"].assert_not_called()
    mock_clone.assert_not_called()
    captured = capsys.readouterr()
    assert f"Refusing to update: the identity mode is {mode.value!r}, an AI agent mode" in (
        captured.err
    )
    assert "identity:" not in captured.out


def test_update_refuses_an_unverified_automation_identity(
    capsys: pytest.CaptureFixture[str],
) -> None:
    stack, mocks = _update_env()
    failure = AutomationIdentityError("the token belongs to 'other[bot]', not 'acme[bot]'")
    with stack, patch(f"{_MODULE}.identity_mode.current_mode", side_effect=failure):
        assert main(["update", "--repo", "o/r"]) == 2
    mocks["audit"].assert_not_called()
    mocks["sync"].assert_not_called()
    assert "the token belongs to 'other[bot]'" in capsys.readouterr().err


@pytest.mark.parametrize("mode", [IdentityMode.HUMAN, IdentityMode.AUTOMATION])
def test_update_runs_for_human_and_automation(
    mode: IdentityMode, capsys: pytest.CaptureFixture[str]
) -> None:
    stack, mocks = _update_env(mode=mode, github_diff=_mock_github_noncompliant())
    with stack:
        assert main(["update", "--repo", "o/r"]) == 0
    mocks["apply"].assert_called_once()
    mocks["sync"].assert_called_once()
    args, kwargs = mocks["sync"].call_args
    assert args[0] == "o/r"
    assert kwargs["job"] == "repo-config-sync"
    out = capsys.readouterr().out
    assert f"o/r: sync PR {_PR_URL} merged" in out


def test_update_converges_github_before_the_clone() -> None:
    # The sync PR's auto-merge needs allow_auto_merge, which convergence sets.
    calls: list[str] = []

    @contextlib.contextmanager
    def _clone(_repo: str) -> Generator[Path]:
        calls.append("clone")
        yield Path()

    stack, mocks = _update_env(github_diff=_mock_github_noncompliant())
    mocks_apply = mocks["apply"]
    with stack, patch(f"{_MODULE}.clone_develop", side_effect=_clone):
        mocks_apply.side_effect = lambda *_a: calls.append("apply") or []
        mocks["sync"].side_effect = lambda *_a, **_k: calls.append("sync") or _merged()
        assert main(["update", "--repo", "o/r"]) == 0
    assert calls == ["apply", "clone", "sync"]


def test_update_in_sync_exits_0_no_pr(capsys: pytest.CaptureFixture[str]) -> None:
    stack, mocks = _update_env(sync=_in_sync)
    with stack:
        assert main(["update", "--repo", "o/r"]) == 0
    # Still called, so that an earlier run's PR is closed (Task 4).
    mocks["sync"].assert_called_once()
    mocks["apply"].assert_not_called()
    out = capsys.readouterr().out
    assert "o/r: managed files need no sync PR" in out
    assert "local: compliant" in out


def test_update_reports_closed_earlier_runs(capsys: pytest.CaptureFixture[str]) -> None:
    old = "https://github.com/o/r/pull/3"
    stack, _ = _update_env(sync=lambda *_a, **_k: SyncResult("in_sync", None, [old]))
    with stack:
        assert main(["update", "--repo", "o/r"]) == 0
    assert f"o/r: closed the earlier sync PR {old}" in capsys.readouterr().out


def test_update_reports_a_sync_pr_held_by_a_release(capsys: pytest.CaptureFixture[str]) -> None:
    url = "https://github.com/o/r/pull/4"
    held = SyncResult("held", url, [], detail="held for release 2.1.400")
    stack, _ = _update_env(sync=lambda *_a, **_k: held)
    with stack:
        assert main(["update", "--repo", "o/r"]) == 0
    out = capsys.readouterr().out
    assert (
        f"o/r: sync PR {url} is held for release 2.1.400; the release's re-arm sweep arms it" in out
    )


@pytest.mark.parametrize("bypass", [False, True])
def test_update_unreadable_github_setting_opens_nothing(
    bypass: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    unread: NotChecked = (
        BypassUnreadable(field="rulesets.Tag protection.bypass_actors", permission="x")
        if bypass
        else NotChecked(field="security.vulnerability_alerts", permission="administration=read")
    )
    diff = ConfigDiff(items=_mock_github_noncompliant().items, not_checked=[unread])
    stack, mocks = _update_env(mode=IdentityMode.AUTOMATION, github_diff=diff)
    with stack, patch(f"{_MODULE}.clone_develop") as mock_clone:
        assert main(["update", "--repo", "o/r"]) == 2
    mocks["apply"].assert_not_called()
    mock_clone.assert_not_called()
    mocks["sync"].assert_not_called()
    assert "Refusing to update: Could not fully audit o/r: 1 setting(s)" in capsys.readouterr().err


def test_update_empty_bypass_read_under_automation_is_fatal(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Review focus 2 through ``update``: an empty bypass read of a non-empty
    desired list, under the automation identity, converges nothing and opens
    no PR, with the real desired state and diff."""
    with (
        patch(f"{_MODULE}.identity_mode.current_mode", return_value=IdentityMode.AUTOMATION),
        patch(f"{_MODULE}.automation_identity.env_slug", return_value=_APP_SLUG),
        patch(f"{_MODULE}._resolve_config", return_value=_make_config()),
        patch(f"{_MODULE}.github.is_app_mode", return_value=True),
        patch(f"{_MODULE}.fetch_actual_state", return_value=_fetch_with_empty_bypass()),
        patch(f"{_MODULE}.apply_desired_state") as mock_apply,
        patch("vergil_tooling.lib.github_config.github.write_json") as mock_write,
        patch("vergil_tooling.lib.github_config.github.delete") as mock_delete,
        patch(f"{_MODULE}.clone_develop") as mock_clone,
        patch(f"{_MODULE}.open_sync_pr") as mock_sync,
    ):
        assert main(["update", "--repo", "o/r"]) == 2
    mock_apply.assert_not_called()
    mock_write.assert_not_called()
    mock_delete.assert_not_called()
    mock_clone.assert_not_called()
    mock_sync.assert_not_called()
    captured = capsys.readouterr()
    assert "rulesets.Tag protection.bypass_actors: not checked (read back empty" in captured.out
    assert "Refusing to update: Could not fully audit o/r: 1 setting(s) not checked" in (
        captured.err
    )


def test_update_refuses_a_skipped_bypass_field(capsys: pytest.CaptureFixture[str]) -> None:
    # A human run on an App credential skips bypass_actors: not audited, so not converged.
    diff = ConfigDiff(items=[], skipped=["rulesets.Tag protection.bypass_actors"])
    stack, mocks = _update_env(github_diff=diff)
    with stack:
        assert main(["update", "--repo", "o/r"]) == 2
    mocks["sync"].assert_not_called()
    err = capsys.readouterr().err
    assert "Refusing to update: rulesets.Tag protection.bypass_actors of o/r" in err


# -- update logs its identity and the bypass actors read (vergil-tooling#4433) --


@pytest.mark.parametrize(
    ("mode", "logged"),
    [
        (IdentityMode.HUMAN, "human"),
        (IdentityMode.AUTOMATION, f"automation ({_APP_SLUG}[bot])"),
    ],
)
def test_update_logs_its_identity_mode(
    mode: IdentityMode, logged: str, capsys: pytest.CaptureFixture[str]
) -> None:
    stack, _ = _update_env(mode=mode)
    with stack:
        assert main(["update", "--repo", "o/r"]) == 0
    out = capsys.readouterr().out
    assert f"  o/r: identity: {logged}\n" in out
    assert out.index("o/r: identity:") < out.index("o/r: sync PR")


def test_update_automation_mode_without_its_variable_is_an_error() -> None:
    # AUTOMATION resolves only from $VRG_AUTOMATION_APP: its absence here is a
    # broken invariant, never a mode logged without its App.
    stack, mocks = _update_env(mode=IdentityMode.AUTOMATION)
    with (
        stack,
        patch(f"{_MODULE}.automation_identity.env_slug", return_value=None),
        pytest.raises(RuntimeError, match="without \\$VRG_AUTOMATION_APP set"),
    ):
        main(["update", "--repo", "o/r"])
    mocks["audit"].assert_not_called()


def _fetch_in_sync() -> FetchResult:
    """A repo whose rulesets, bypass lists included, read back as desired."""
    state = compute_desired_state(
        _make_config(),
        skip_bypass=False,
        automation_app_id=_APP_ID,
    )
    return FetchResult(state=state)


def _desired_ruleset_names() -> list[str]:
    return [rs.name for rs in _fetch_in_sync().state.rulesets]


def _update_reading(
    fetch: FetchResult,
    capsys: pytest.CaptureFixture[str],
    *,
    mode: IdentityMode,
    app_mode: bool,
) -> tuple[int, str, str]:
    """Run ``update`` on the real audit of *fetch*; return its exit code, stdout, stderr."""
    with (
        patch(f"{_MODULE}.identity_mode.current_mode", return_value=mode),
        patch(f"{_MODULE}.automation_identity.env_slug", return_value=_APP_SLUG),
        patch(f"{_MODULE}._resolve_config", return_value=_make_config()),
        patch(f"{_MODULE}.github.is_app_mode", return_value=app_mode),
        patch(f"{_MODULE}.fetch_actual_state", return_value=fetch),
        patch(f"{_MODULE}._fetch_ci_workflow", return_value="ci"),
        patch(f"{_MODULE}.assert_ci_gates_producible"),
        patch(f"{_MODULE}.apply_desired_state", return_value=[]),
        patch(f"{_MODULE}.FIXERS", []),
        patch(f"{_MODULE}.github.read_output", return_value=_HUMAN_LOGIN),
        patch(f"{_MODULE}.open_sync_pr", side_effect=_in_sync),
    ):
        code = main(["update", "--repo", "o/r"])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _read_back(out: str, ruleset: str) -> str:
    """The logged read-back of *ruleset*'s bypass list."""
    prefix = f"  o/r: rulesets.{ruleset}.bypass_actors read back: "
    lines = [line for line in out.splitlines() if line.startswith(prefix)]
    assert len(lines) == 1, out
    return lines[0].removeprefix(prefix)


def test_update_automation_logs_every_rulesets_bypass_actors_read(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, out, _ = _update_reading(
        _fetch_in_sync(), capsys, mode=IdentityMode.AUTOMATION, app_mode=True
    )
    assert code == 0
    assert f"  o/r: identity: automation ({_APP_SLUG}[bot])" in out
    names = _desired_ruleset_names()
    assert {"Tag protection", "Automation branches", "Rolling tag branch names"} <= set(names)
    for name in names:
        _read_back(out, name)
    assert _read_back(out, "Tag protection") == (
        f"RepositoryRole 5 always, Integration {_APP_ID} always"
    )
    assert _read_back(out, "Automation branches") == (
        f"Integration {_APP_ID} always, RepositoryRole 5 always"
    )
    assert _read_back(out, "Rolling tag branch names") == "none"
    assert out.index("o/r: identity:") < out.index("bypass_actors read back:")


def test_update_logs_an_unreadable_bypass_list_as_not_checked(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, out, _ = _update_reading(
        _fetch_with_empty_bypass(), capsys, mode=IdentityMode.AUTOMATION, app_mode=True
    )
    assert code == 2
    assert _read_back(out, "Tag protection") == (
        "not checked (read back empty under the automation identity, so unreadable)"
    )
    # The read-back of every other ruleset is still logged.
    assert _read_back(out, "Automation branches") == (
        f"Integration {_APP_ID} always, RepositoryRole 5 always"
    )


def test_update_logs_a_skipped_bypass_list(capsys: pytest.CaptureFixture[str]) -> None:
    # A human run on an App token (not the automation App) cannot see the field.
    code, out, err = _update_reading(
        _fetch_in_sync(), capsys, mode=IdentityMode.HUMAN, app_mode=True
    )
    assert code == 2
    assert "  o/r: identity: human" in out
    for name in _desired_ruleset_names():
        assert _read_back(out, name) == "skipped (not visible with GitHub App credentials)"
    assert "Refusing to update: rulesets." in err


def test_update_human_logs_the_bypass_actors_read(capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = _update_reading(
        _fetch_with_empty_bypass(), capsys, mode=IdentityMode.HUMAN, app_mode=False
    )
    assert code == 0
    assert "  o/r: identity: human" in out
    # For a human an empty read is taken at its word: drift, which update converges.
    assert _read_back(out, "Tag protection") == "none"
    assert _read_back(out, "Automation branches") == (
        f"Integration {_APP_ID} always, RepositoryRole 5 always"
    )


def test_update_logs_an_absent_ruleset_as_not_read(capsys: pytest.CaptureFixture[str]) -> None:
    fetch = _fetch_in_sync()
    fetch.state.rulesets = [rs for rs in fetch.state.rulesets if rs.name != "Tag protection"]
    _, out, _ = _update_reading(fetch, capsys, mode=IdentityMode.AUTOMATION, app_mode=True)
    assert _read_back(out, "Tag protection") == "not read (the ruleset does not exist on o/r)"


def test_audit_repo_logs_no_bypass_read_outside_update(capsys: pytest.CaptureFixture[str]) -> None:
    with (
        patch(f"{_MODULE}.github.is_app_mode", return_value=False),
        patch(f"{_MODULE}.identity_mode.is_automation", return_value=False),
        patch(f"{_MODULE}.fetch_actual_state", return_value=_fetch_in_sync()),
    ):
        _audit_repo("o/r", _make_config())
    assert "read back" not in capsys.readouterr().out


def test_update_skipped_non_bypass_field_is_not_a_refusal() -> None:
    # Only a skipped bypass list refuses an update: any other skipped field is
    # unmanaged, not unread.
    diff = ConfigDiff(items=[], skipped=["security.secret_scanning"])
    stack, mocks = _update_env(github_diff=diff)
    with stack:
        assert main(["update", "--repo", "o/r"]) == 0
    mocks["sync"].assert_called_once()


@pytest.mark.parametrize(
    "failure",
    [RuntimeError("Refusing to apply the CI-gates ruleset"), _not_found_error()],
    ids=["refusal", "api-error"],
)
def test_update_failed_github_write_exits_2_opens_nothing(
    failure: Exception, capsys: pytest.CaptureFixture[str]
) -> None:
    stack, mocks = _update_env(github_diff=_mock_github_noncompliant())
    with stack, patch(f"{_MODULE}.clone_develop") as mock_clone:
        mocks["apply"].side_effect = failure
        assert main(["update", "--repo", "o/r"]) == 2
    mock_clone.assert_not_called()
    mocks["sync"].assert_not_called()
    assert "Traceback" not in capsys.readouterr().err


def test_apply_failed_write_keeps_exit_1() -> None:
    # apply's behaviour is unchanged: a refused write is still exit 1.
    stack, mocks = _update_env(github_diff=_mock_github_noncompliant())
    with stack:
        mocks["apply"].side_effect = RuntimeError("Refusing to apply the CI-gates ruleset")
        assert main(["apply", "--repo", "o/r"]) == 1
    mocks["sync"].assert_not_called()


def test_apply_github_api_error_still_propagates() -> None:
    # apply's behaviour is unchanged: an API error from a write is not caught.
    stack, mocks = _update_env(github_diff=_mock_github_noncompliant())
    with stack, pytest.raises(GitHubAPIError):
        mocks["apply"].side_effect = _not_found_error()
        main(["apply", "--repo", "o/r"])


def test_update_undeclared_parameter_still_opens_pr_then_exits_1(
    capsys: pytest.CaptureFixture[str],
) -> None:
    stack, mocks = _update_env(github_diff=_mock_github_undeclared())
    with stack:
        assert main(["update", "--repo", "o/r"]) == 1
    mocks["sync"].assert_called_once()
    assert "apply cannot resolve 1 undeclared ruleset parameter(s)" in capsys.readouterr().out


def test_update_inactive_workflow_still_opens_pr_then_exits_1(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # vergil-tooling#5226: the nightly update reports the workflow and fails
    # the run, but never re-enables it and still syncs the managed files.
    stack, mocks = _update_env(github_diff=ConfigDiff(items=[_inactive_workflow_item()]))
    with stack:
        assert main(["update", "--repo", "o/r"]) == 1
    mocks["apply"].assert_not_called()
    mocks["sync"].assert_called_once()
    assert "apply does not re-enable workflows" in capsys.readouterr().out


@pytest.mark.parametrize(
    "failure",
    [
        MechanizedPRError("mechanized PR for o/r: arming the PR failed: boom"),
        develop_clone.DevelopCloneError("Could not clone the 'develop' branch of o/r: boom"),
    ],
    ids=["pr", "clone"],
)
def test_update_pr_or_clone_failure_exits_2(
    failure: Exception, capsys: pytest.CaptureFixture[str]
) -> None:
    stack, mocks = _update_env()
    with stack:
        if isinstance(failure, MechanizedPRError):
            mocks["sync"].side_effect = failure
            assert main(["update", "--repo", "o/r"]) == 2
        else:
            with patch(f"{_MODULE}.clone_develop", side_effect=failure):
                assert main(["update", "--repo", "o/r"]) == 2
    assert str(failure) in capsys.readouterr().err


def test_update_pr_that_does_not_merge_exits_2_naming_it(
    capsys: pytest.CaptureFixture[str],
) -> None:
    failure = PRNotMergedError("o/r", _PR_URL, "Checks failed on PR x: ci / test")
    stack, mocks = _update_env()
    with stack:
        mocks["sync"].side_effect = failure
        assert main(["update", "--repo", "o/r"]) == 2
    err = capsys.readouterr().err
    assert f"mechanized PR for o/r: {_PR_URL} did not merge: Checks failed on PR x" in err


def test_update_sync_pr_the_path_refused_exits_2_naming_why(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # A refused arm fails the job with the path's reason (spec §5.4).
    reason = "the one PR path did not arm it (refused): provenance violations found (x)"
    stack, mocks = _update_env()
    with stack:
        mocks["sync"].side_effect = PRNotMergedError("o/r", _PR_URL, reason)
        assert main(["update", "--repo", "o/r"]) == 2
    assert f"mechanized PR for o/r: {_PR_URL} did not merge: {reason}" in capsys.readouterr().err


def test_update_unmerged_pr_outranks_unfixable_drift() -> None:
    # Exit 1 (drift it cannot fix) applies only once the PR merged; 2 outranks it.
    failure = PRNotMergedError("o/r", _PR_URL, "PR x did not merge within the 2400s deadline.")
    stack, mocks = _update_env(github_diff=_mock_github_undeclared())
    with stack:
        mocks["sync"].side_effect = failure
        assert main(["update", "--repo", "o/r"]) == 2


def test_update_missing_installation_exits_two(capsys: pytest.CaptureFixture[str]) -> None:
    stack, _ = _update_env()
    failure = github.NoInstallationError("o", ["acme"])
    with stack, patch(f"{_MODULE}._update_identity", side_effect=failure):
        assert main(["update", "--repo", "o/r"]) == 2
    assert "Could not audit o/r" in capsys.readouterr().err


def test_update_app_pr_body_says_the_job_opened_it() -> None:
    # Under the App identity the job itself opens the PR, and no login is read.
    stack, mocks = _update_env(
        mode=IdentityMode.AUTOMATION, github_diff=_mock_github_noncompliant()
    )
    with stack:
        assert main(["update", "--repo", "o/r"]) == 0
    mocks["login"].assert_not_called()
    body = mocks["sync"].call_args.kwargs["body"]
    assert _JOB_WORDING in body
    assert "hand-run" not in body
    assert _HUMAN_LOGIN not in body


def test_update_human_pr_body_names_the_hand_run_and_login() -> None:
    # A person running update by hand opens the PR, so the body must not claim the job did.
    stack, mocks = _update_env(mode=IdentityMode.HUMAN, github_diff=_mock_github_noncompliant())
    with stack:
        assert main(["update", "--repo", "o/r"]) == 0
    mocks["login"].assert_called_once_with("api", "user", "--jq", ".login")
    body = mocks["sync"].call_args.kwargs["body"]
    assert _JOB_WORDING not in body
    assert "A person ran `vrg-github-repo-config update` by hand" in body
    assert f"(login `{_HUMAN_LOGIN}`)" in body
    assert f"@{_HUMAN_LOGIN}" not in body


def test_update_human_unreadable_login_exits_2_audits_nothing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    stack, mocks = _update_env()
    with (
        stack,
        patch(f"{_MODULE}.clone_develop") as mock_clone,
        patch(f"{_MODULE}.github.read_output", side_effect=_not_found_error()),
    ):
        assert main(["update", "--repo", "o/r"]) == 2
    mock_clone.assert_not_called()
    mocks["audit"].assert_not_called()
    mocks["apply"].assert_not_called()
    mocks["sync"].assert_not_called()
    err = capsys.readouterr().err
    assert "cannot read the login this run opens the sync PR as" in err


def test_update_collects_cannot_fix_and_runs_every_fixer(
    capsys: pytest.CaptureFixture[str],
) -> None:
    ran: list[str] = []

    def _broken(_root: Path) -> bool:
        ran.append("broken")
        raise CannotFix("local.claude_md", "no template markers")

    def _fixed(_root: Path) -> bool:
        ran.append("fixed")
        return True

    _fixed.__name__ = "fix_hook_guard_shim"
    stack, mocks = _update_env(fixers=[_broken, _fixed])
    with stack:
        assert main(["update", "--repo", "o/r"]) == 1
    assert ran == ["broken", "fixed"]
    mocks["sync"].assert_called_once()
    out = capsys.readouterr().out
    assert "o/r: local.claude_md: cannot fix: no template markers" in out
    assert "o/r: fixed hook_guard_shim" in out


# -- update on a real clone: every fixable file in one PR (review focus 1) ----


_SYNC_TOML = """\
[project]
repository-type = "library"
versioning-scheme = "semver"
branching-model = "library-release"
release-model = "tagged-release"
primary-language = "python"

[project.co-authors]

[ci]
versions = ["3.12"]

[dependencies]
vergil = "v2.1"
"""

_OPS_YML = (
    "on:\n  schedule:\n    - cron: '7 6 * * *'\n  workflow_dispatch:\n"
    "jobs:\n  github-config:\n"
    "    uses: vergil-project/vergil-actions/.github/workflows/ops-github-config.yml@{pin}\n"
)

_SHIM = Path(".claude/hooks/guard.sh")
_SETTINGS = Path(".claude/settings.json")
_OPS = Path(".github/workflows/ops.yml")


def _write_file(root: Path, rel: Path | str, data: str | bytes, mode: int = 0o644) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data.encode("utf-8") if isinstance(data, str) else data)
    path.chmod(mode)


def _claude_md(region: str) -> str:
    return f"# CLAUDE.md\n\n{CLAUDE_MD_MARKER_BEGIN}\n{region}{CLAUDE_MD_MARKER_END}\n"


def _write_managed_in_sync(root: Path) -> None:
    """Every managed file correct, so the real ``audit_local_config`` passes."""
    _write_file(root, "vergil.toml", _SYNC_TOML)
    _write_file(root, _SHIM, render_hook_guard_shim(), 0o755)
    _write_file(root, "CLAUDE.md", _claude_md(load_claude_md_template()))
    _write_file(root, _SETTINGS, render_claude_settings())
    _write_file(root, ".gitignore", gitignore.render_block("python"))
    _write_file(root, dependabot.DEPENDABOT_PATH, dependabot.render("python"))
    _write_file(root, _OPS, _OPS_YML.format(pin="v2.1"))


def _drift_every_fixable_file(root: Path) -> None:
    """Drift every file a fixer owns, each its own way."""
    (root / _SHIM).chmod(0o644)  # right bytes, not executable (review focus 5)
    _write_file(root, "CLAUDE.md", _claude_md("stale template region\n"))
    _write_file(root, _SETTINGS, "{}\n")
    _write_file(root, ".gitignore", "local-scratch/\n")
    _write_file(root, dependabot.DEPENDABOT_PATH, "version: 2\nupdates: []\n")
    _write_file(root, _OPS, _OPS_YML.format(pin="v2.0"))


_FIXABLE_PATHS = {
    _SHIM.as_posix(),
    "CLAUDE.md",
    _SETTINGS.as_posix(),
    ".gitignore",
    dependabot.DEPENDABOT_PATH.as_posix(),
    _OPS.as_posix(),
}


def _origin_with(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, write: Callable[[Path], None]
) -> None:
    """A bare origin whose develop holds the files *write* lays down, cloned
    through the real ``clone_develop``."""
    for var in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{var}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{var}_EMAIL", "test@example.com")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    origin = tmp_path / "sync-origin.git"
    _git(tmp_path, "init", "-q", "--bare", "-b", "develop", str(origin))
    seed = tmp_path / "sync-seed"
    _git(tmp_path, "clone", "-q", str(origin), str(seed))
    _git(seed, "checkout", "-q", "-b", "develop")
    write(seed)
    _git(seed, "add", "--all")
    _git(seed, "commit", "-qm", "seed")
    _git(seed, "push", "-q", "origin", "develop")
    monkeypatch.setattr(develop_clone, "clone_url", lambda _repo: origin.as_uri())


@dataclass(frozen=True)
class _SyncCall:
    job: str
    body: str
    changed: set[str]
    shim_mode: int


class _RecordingSync:
    """Stands in for ``open_sync_pr``: records what the clone holds when it is called."""

    def __init__(self) -> None:
        self.calls: list[_SyncCall] = []

    def __call__(self, repo: str, clone: Path, *, job: str, title: str, body: str) -> SyncResult:
        assert (repo, title) == ("o/r", SYNC_PR_TITLE)
        _git(clone, "add", "--all")
        changed = set(_git(clone, "diff", "--cached", "--name-only").splitlines())
        shim_mode = (clone / _SHIM).stat().st_mode & 0o777
        self.calls.append(_SyncCall(job=job, body=body, changed=changed, shim_mode=shim_mode))
        if not changed:
            return SyncResult(status="in_sync", pr_url=None)
        return SyncResult(status="merged", pr_url=_PR_URL)


def _real_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, write: Callable[[Path], None]
) -> tuple[int, _RecordingSync]:
    """Run ``update`` with the real clone, fixers and audit; only GitHub is faked."""
    _origin_with(tmp_path, monkeypatch, write)
    sync = _RecordingSync()
    with (
        patch(f"{_MODULE}.identity_mode.current_mode", return_value=IdentityMode.AUTOMATION),
        patch(f"{_MODULE}.automation_identity.env_slug", return_value=_APP_SLUG),
        patch(f"{_MODULE}._resolve_config"),
        patch(f"{_MODULE}._audit_repo", return_value=_mock_github_compliant()),
        patch(f"{_MODULE}.clone_develop", side_effect=develop_clone.clone_develop),
        patch(f"{_MODULE}.audit_local_config", side_effect=repo_config.audit_local_config),
        patch(f"{_MODULE}.open_sync_pr", side_effect=sync),
    ):
        code = main(["update", "--repo", "o/r"])
    return code, sync


def test_update_real_clone_in_sync_exits_0_no_pr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, sync = _real_update(tmp_path, monkeypatch, _write_managed_in_sync)
    assert code == 0
    [call] = sync.calls
    assert call.changed == set()


def test_update_opens_one_pr_for_all_fixable_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def _write(root: Path) -> None:
        _write_managed_in_sync(root)
        _drift_every_fixable_file(root)

    code, sync = _real_update(tmp_path, monkeypatch, _write)
    assert code == 0
    [call] = sync.calls
    assert call.job == "repo-config-sync"
    assert call.changed == _FIXABLE_PATHS
    assert call.shim_mode == 0o755
    assert "Left for a human" not in call.body
    out = capsys.readouterr().out
    assert "local: compliant" in out
    assert f"o/r: sync PR {_PR_URL} merged" in out


def test_update_opens_pr_then_exits_1_for_no_fixer_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Review focus 1: drift in several managed files and a failing no-fixer
    check at once give one PR with every fixable file, then exit 1 naming the
    no-fixer check."""

    def _write(root: Path) -> None:
        _write_managed_in_sync(root)
        _drift_every_fixable_file(root)
        _write_file(root, "AGENTS.md", "# Agents\n")  # no fixer: a human removes it

    code, sync = _real_update(tmp_path, monkeypatch, _write)
    assert code == 1
    [call] = sync.calls
    assert call.changed == _FIXABLE_PATHS
    assert "AGENTS.md" not in call.changed
    assert "- `local.agents_md`:" in call.body
    out = capsys.readouterr().out
    assert f"o/r: sync PR {_PR_URL} merged" in out
    assert "local: NON-COMPLIANT (1 issues)" in out
    assert "local.agents_md" in out


def test_update_cannot_fix_holds_back_no_other_fix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A fix that cannot be computed (CLAUDE.md without markers) still lets
    every other fixer's change into the one PR, and the run exits 1."""

    def _write(root: Path) -> None:
        _write_managed_in_sync(root)
        _drift_every_fixable_file(root)
        _write_file(root, "CLAUDE.md", "# CLAUDE.md\n\nNo markers here.\n")

    code, sync = _real_update(tmp_path, monkeypatch, _write)
    assert code == 1
    [call] = sync.calls
    assert call.changed == _FIXABLE_PATHS - {"CLAUDE.md"}
    assert "- `local.claude_md`:" in call.body
    assert "o/r: local.claude_md: cannot fix:" in capsys.readouterr().out


# -- apply is deprecated, its behaviour unchanged ----------------------------


@pytest.mark.parametrize(
    ("local", "github_diff", "expected"),
    [
        (_mock_local_compliant(), _mock_github_compliant(), 0),
        (_mock_local_compliant(), _mock_github_noncompliant(), 0),
        (_mock_local_noncompliant(), _mock_github_compliant(), 1),
        (_mock_local_compliant(), _mock_github_undeclared(), 1),
        (_mock_local_compliant(), _mock_github_not_checked(drift=True), 2),
    ],
    ids=["compliant", "converges", "local-drift", "undeclared", "not-checked"],
)
def test_apply_unchanged_and_prints_deprecation(
    local: ConfigDiff,
    github_diff: ConfigDiff,
    expected: int,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fixer = MagicMock(return_value=True)
    stack, mocks = _update_env(github_diff=github_diff, fixers=[fixer])
    with stack, patch(f"{_MODULE}.audit_local_config", return_value=local):
        assert main(["apply", "--repo", "o/r"]) == expected
    # apply fixes no managed file and opens no PR, and has no identity gate.
    fixer.assert_not_called()
    mocks["sync"].assert_not_called()
    err = capsys.readouterr().err
    assert "vrg-github-repo-config apply is deprecated" in err
    assert "use 'vrg-github-repo-config update'" in err


@pytest.mark.parametrize("command", ["audit", "diff", "update"])
def test_only_apply_prints_the_deprecation(
    command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    stack, _ = _update_env()
    with stack:
        main([command, "--repo", "o/r"])
    assert "deprecated" not in capsys.readouterr().err
