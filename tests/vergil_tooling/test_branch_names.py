"""Tests for the canonical work-unit identifier helpers (issue #2550)."""

from __future__ import annotations

import pytest

from vergil_tooling.lib import branch_names


class TestRequiresIssueNumber:
    @pytest.mark.parametrize(
        "branch",
        ["feature/1-x", "bugfix/2-y", "hotfix/3-z", "chore/4-w", "feature/no-number"],
    )
    def test_issue_prefixes_require(self, branch: str) -> None:
        assert branch_names.requires_issue_number(branch) is True

    @pytest.mark.parametrize(
        "branch",
        ["develop", "main", "release/2.1.180", "promotion/main", "gh-pages", ""],
    )
    def test_non_issue_prefixes_exempt(self, branch: str) -> None:
        assert branch_names.requires_issue_number(branch) is False


class TestIsValidIssueBranch:
    @pytest.mark.parametrize(
        "branch",
        [
            "feature/42-add-caching",
            "bugfix/99-fix-parsing",
            "hotfix/7-patch",
            "chore/5-update-deps",
            "feature/1-a",
            "feature/12-a.b-c",
        ],
    )
    def test_valid(self, branch: str) -> None:
        assert branch_names.is_valid_issue_branch(branch) is True

    @pytest.mark.parametrize(
        "branch",
        [
            "feature/no-number",
            "feature/-leading-dash",
            "feature/42",
            "feature/42-",
            "feature/42-Upper",
            "feature/42-has space",
            "release/2.1.180",
            "develop",
            "feature//double",
        ],
    )
    def test_invalid(self, branch: str) -> None:
        assert branch_names.is_valid_issue_branch(branch) is False


class TestParseIssueBranch:
    def test_parses_components(self) -> None:
        parsed = branch_names.parse_issue_branch("feature/911-authz-apply-tag")
        assert parsed == branch_names.ParsedBranch(
            type="feature", number="911", slug="authz-apply-tag"
        )

    def test_parses_each_type(self) -> None:
        parsed = branch_names.parse_issue_branch("chore/5-x")
        assert parsed is not None
        assert parsed.type == "chore"

    def test_returns_none_for_non_issue_branch(self) -> None:
        assert branch_names.parse_issue_branch("release/2.1.180") is None

    def test_returns_none_for_malformed(self) -> None:
        assert branch_names.parse_issue_branch("feature/no-number") is None


class TestIsScratchBranch:
    @pytest.mark.parametrize(
        "branch",
        [
            "scratch/vergil-project/vergil-tooling/5582-design-guard-scratch",
            "scratch/no-number",
            "scratch/",
        ],
    )
    def test_scratch_prefix_is_scratch(self, branch: str) -> None:
        assert branch_names.is_scratch_branch(branch) is True

    @pytest.mark.parametrize(
        "branch",
        ["feature/42-x", "release/2.1.180", "develop", "Scratch/o/r/1-x", "myscratch/o/r/1-x"],
    )
    def test_other_branches_are_not_scratch(self, branch: str) -> None:
        assert branch_names.is_scratch_branch(branch) is False


class TestParseScratchBranch:
    def test_parses_components(self) -> None:
        parsed = branch_names.parse_scratch_branch(
            "scratch/vergil-project/vergil-tooling/5582-design-guard-scratch"
        )
        assert parsed == branch_names.ScratchBranch(
            owner="vergil-project",
            repo="vergil-tooling",
            number="5582",
            slug="design-guard-scratch",
        )

    @pytest.mark.parametrize(
        "branch",
        [
            "scratch/o/r/1-x",
            "scratch/Owner-1/repo.name_2/12-a.b-c",
            "scratch/a/b/0-z",
            "scratch/vergil-project/.github/1919-epic",
        ],
    )
    def test_valid(self, branch: str) -> None:
        assert branch_names.parse_scratch_branch(branch) is not None

    @pytest.mark.parametrize(
        "branch",
        [
            "scratch/no-number",
            "scratch/o/r/",
            "scratch/o/r/42",
            "scratch/o/r/42-",
            "scratch/o/r/42-Upper",
            "scratch/o/r/no-number-slug",
            "scratch/o/r/-1-x",
            "scratch/-owner/r/1-x",
            "scratch/o/-repo/1-x",
            "scratch/o/r/1-has space",
            "scratch/o/r/extra/1-x",
            "scratch/o//1-x",
            "scratch/o/r/1-x/",
            "scratch//r/1-x",
            "scratch/o/r.git/1-",
            "validate/5582-design-guard-scratch",
            "feature/42-add-caching",
            "develop",
        ],
    )
    def test_malformed_or_other_returns_none(self, branch: str) -> None:
        assert branch_names.parse_scratch_branch(branch) is None

    def test_scratch_hint_names_the_form(self) -> None:
        assert branch_names.SCRATCH_FORMAT_HINT.startswith(
            "Expected format: scratch/{owner}/{repo}/{issue}-{description}"
        )

    def test_issue_helpers_ignore_scratch(self) -> None:
        # Scratch is not an issue branch: no issue-number rule, no directory.
        branch = "scratch/o/r/1-x"
        assert branch_names.requires_issue_number(branch) is False
        assert branch_names.is_valid_issue_branch(branch) is False
        assert branch_names.expected_worktree_dirname(branch) is None


class TestExpectedWorktreeDirname:
    def test_derives_issue_dir(self) -> None:
        assert (
            branch_names.expected_worktree_dirname("feature/911-authz-apply-tag")
            == "issue-911-authz-apply-tag"
        )

    def test_type_agnostic_prefix(self) -> None:
        # The directory prefix is always ``issue-`` regardless of branch type.
        assert branch_names.expected_worktree_dirname("bugfix/5-fix") == "issue-5-fix"

    def test_none_for_non_issue_branch(self) -> None:
        assert branch_names.expected_worktree_dirname("release/2.1.180") is None

    def test_none_for_malformed(self) -> None:
        assert branch_names.expected_worktree_dirname("feature/no-number") is None
