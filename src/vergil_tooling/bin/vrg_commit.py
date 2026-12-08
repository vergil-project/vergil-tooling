"""Commit wrapper that constructs standards-compliant commit messages.

Performs branch / context validation before invoking ``git commit``. A
``scratch/<owner>/<repo>/<N>-<slug>`` branch (local, never-pushed validation
scratch commits in another repo) is accepted by its own form check instead of
the issue-branch checks.
Commits carry no AI co-author trailer (#3200).

``--fixup <commit>`` instead makes a ``fixup! <subject>`` commit of an earlier
commit on the current branch (``git commit --fixup``), through the same
context and freeze checks (epic vergil-project/.github#1019).
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from vergil_tooling.lib import branch_names, config, git, local_settings
from vergil_tooling.lib.cli import cli_main
from vergil_tooling.lib.commit_message import (
    ALLOWED_TYPES,
    build_commit_message,
    contains_autoclose,
)
from vergil_tooling.lib.pr_workflow import freeze

_PROTECTED_BRANCHES = {"develop", "release", "main"}

_BRANCHING_MODELS: dict[str, tuple[str, str]] = {
    "docs-single-branch": (
        r"^(feature|bugfix|chore)/",
        "feature/*, bugfix/*, or chore/*",
    ),
    "application-promotion": (
        r"^(feature|bugfix|hotfix|chore|promotion)/",
        "feature/*, bugfix/*, hotfix/*, chore/*, or promotion/*",
    ),
    "library-release": (
        r"^(feature|bugfix|hotfix|chore|release)/",
        "feature/*, bugfix/*, hotfix/*, chore/*, or release/*",
    ),
}

_WORKTREES_DIRNAME = ".worktrees"

# A fixup target must be branch-local: reachable from HEAD and not yet part of
# this base, so folding it later never rewrites shared history.
_FIXUP_BASE = "origin/develop"


@cli_main
def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    # Local-settings guard (epic vergil-project/.github#558): refuse an agent,
    # warn a human, while a loadable .claude/settings.local.json is not {}.
    if local_settings.enforce(Path.cwd()) != 0:
        return 1
    root = git.repo_root()

    try:
        vergil_config = config.read_config(root)
        branching_model = vergil_config.project.branching_model
    except FileNotFoundError:
        vergil_config = None
        branching_model = ""
    except config.ConfigError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    rc = _validate_commit_context(root, branching_model)
    if rc != 0:
        return rc

    # Freeze gate: once this branch was reported ready, a new commit would move
    # its tip past the reported/merged commit and strand the worktree
    # (issue #1719). Reopening requires the deliberate `vrg-pr-workflow unfreeze`.
    freeze_check = freeze.check_worktree(root, action="add a commit")
    if freeze_check.read_error is not None:
        print(
            f"WARNING: could not read PR-workflow state ({freeze_check.read_error}); "
            "proceeding without a freeze check.",
            file=sys.stderr,
        )
    if freeze_check.frozen:
        print(freeze_check.message, file=sys.stderr)
        return 1

    if args.fixup is not None:
        rc = _validate_fixup_target(args.fixup)
        if rc != 0:
            return rc

    if args.body and contains_autoclose(args.body):
        return _reject(
            "ERROR: commit body contains a GitHub auto-close keyword "
            "(close/fix/resolve). Commit bodies must carry no issue-linkage "
            "keyword.",
            "Issue linkage is set on the PR at submit time (via "
            "'vrg-pr-workflow report-ready' / 'vrg-submit-pr'), not in the "
            "commit body. Issues must remain open until post-merge workflows "
            "succeed.",
        )

    if not args.allow_empty:
        try:
            staged = git.has_staged_changes()
        except subprocess.CalledProcessError as exc:
            print(
                "ERROR: could not check for staged changes "
                f"(git diff --cached --quiet exited {exc.returncode}): "
                f"{(exc.stderr or '').strip()}",
                file=sys.stderr,
            )
            return 1
        if not staged:
            print(
                "ERROR: no staged changes. Stage files with 'git add' before committing.",
                file=sys.stderr,
            )
            return 1

    if args.fixup is not None:
        fixup_args = ["commit", f"--fixup={args.fixup}"]
        if args.allow_empty:
            fixup_args.append("--allow-empty")
        git.run(*fixup_args)
        return 0

    message = build_commit_message(
        commit_type=args.commit_type,
        scope=args.scope,
        message=args.message,
        body=args.body,
    )

    with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as f:
        f.write(message)
        tmp_path = f.name

    try:
        commit_args = ["commit", "--file", tmp_path]
        if args.allow_empty:
            commit_args.append("--allow-empty")
        git.run(*commit_args)
    finally:
        Path(tmp_path).unlink(missing_ok=True)

    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(
        description="Construct a standards-compliant conventional commit."
    )
    parser.add_argument(
        "--type",
        choices=ALLOWED_TYPES,
        dest="commit_type",
        help="Conventional commit type (required unless --fixup)",
    )
    parser.add_argument("--scope", help="Conventional commit scope (required unless --fixup)")
    parser.add_argument("--message", help="Commit description (required unless --fixup)")
    parser.add_argument("--body", help="Detailed commit body")
    parser.add_argument(
        "--fixup",
        metavar="COMMIT",
        help=(
            "Make a 'fixup! <subject>' commit of COMMIT, an earlier commit on this "
            "branch; not allowed with --type, --scope, --message or --body"
        ),
    )
    parser.add_argument(
        "--allow-empty",
        action="store_true",
        default=False,
        help="Allow a commit with no staged changes (e.g. to re-trigger CI)",
    )
    args = parser.parse_args(argv)
    message_flags = (
        ("--type", args.commit_type),
        ("--scope", args.scope),
        ("--message", args.message),
    )
    if args.fixup is not None:
        given = [
            flag for flag, value in (*message_flags, ("--body", args.body)) if value is not None
        ]
        if given:
            parser.error(f"--fixup cannot be used with {', '.join(given)}")
    else:
        missing = [flag for flag, value in message_flags if value is None]
        if missing:
            parser.error(f"the following arguments are required: {', '.join(missing)}")
        if args.body is None:
            args.body = ""
    return args


def _reject(reason: str, *hints: str) -> int:
    """Print rejection reason and hints to stderr; return 1."""
    print(reason, file=sys.stderr)
    for hint in hints:
        print(hint, file=sys.stderr)
    return 1


def _validate_fixup_target(commit: str) -> int:
    """Refuse a fixup target that is not a commit made on this branch.

    The target must resolve to a commit, be reachable from HEAD and not be
    reachable from ``origin/develop``. Returns 0 on success, 1 on rejection.
    """
    if not git.ref_exists(f"{commit}^{{commit}}"):
        return _reject(f"ERROR: --fixup commit '{commit}' does not resolve to a commit.")
    if not git.ref_exists(_FIXUP_BASE):
        return _reject(
            f"ERROR: cannot resolve '{_FIXUP_BASE}' to check that --fixup commit "
            f"'{commit}' is on this branch.",
            "Run 'vrg-git fetch origin' and retry.",
        )
    if not git.is_ancestor(commit, "HEAD"):
        return _reject(
            f"ERROR: --fixup commit '{commit}' is not on the current branch "
            "(not reachable from HEAD).",
        )
    if git.is_ancestor(commit, _FIXUP_BASE):
        return _reject(
            f"ERROR: --fixup commit '{commit}' is already part of '{_FIXUP_BASE}'; "
            "only a commit made on this branch can take a fixup.",
        )
    return 0


def _validate_commit_context(root: Path, branching_model: str) -> int:
    """Run the branch / context checks before any commit.

    Checks 1 and 2 always run. A ``scratch/`` branch then takes its own form
    check, accepted under any branching model, and skips checks 3 to 5, which
    are for issue branches. Returns 0 on success, 1 on rejection (with
    diagnostic on stderr).
    """
    current_branch = git.current_branch()

    # Check 1: detached HEAD
    if current_branch == "HEAD":
        return _reject(
            "ERROR: detached HEAD is not allowed for commits.",
            "Create a short-lived branch and open a PR.",
        )

    # Check 2: protected branches
    if current_branch in _PROTECTED_BRANCHES:
        return _reject(
            f"ERROR: direct commits to protected branches are forbidden ({current_branch}).",
            "Create a short-lived branch and open a PR.",
        )

    # Scratch branches: local, never-pushed commits of a validation procedure in
    # a repo other than the task's own. They are not issue branches, so the
    # branching model, issue-number and main-worktree checks do not apply.
    if branch_names.is_scratch_branch(current_branch):
        if branch_names.parse_scratch_branch(current_branch) is None:
            return _reject(
                f"ERROR: scratch branch name is not well formed ({current_branch}).",
                branch_names.SCRATCH_FORMAT_HINT,
            )
        return 0

    if branching_model and branching_model not in _BRANCHING_MODELS:
        return _reject(
            f"ERROR: unrecognized branching_model '{branching_model}' in {config.CONFIG_FILE}.",
        )

    if branching_model:
        allowed_regex, allowed_display = _BRANCHING_MODELS[branching_model]
    else:
        print(
            f"WARNING: branching_model not found in {config.CONFIG_FILE}; "
            "falling back to feature/*/bugfix/*.",
            file=sys.stderr,
        )
        allowed_regex = r"^(feature|bugfix|chore)/"
        allowed_display = "feature/*, bugfix/*, or chore/*"

    # Check 3: branch prefix matches branching model
    if not re.search(allowed_regex, current_branch):
        return _reject(
            f"ERROR: branch name must use {allowed_display} ({current_branch}).",
            "Rename the branch before committing.",
        )

    # Check 4: feature/bugfix/hotfix/chore branches must include an issue number.
    # Shared with the vrg-git creation-time guard via lib.branch_names so the
    # format cannot drift between the two enforcement points (issue #2550).
    if branch_names.requires_issue_number(current_branch) and not (
        branch_names.is_valid_issue_branch(current_branch)
    ):
        return _reject(
            f"ERROR: branch name must include a repo issue number ({current_branch}).",
            branch_names.FORMAT_HINT,
        )

    # Check 5: feature-branch commits from the main worktree are forbidden
    # when `.worktrees/` is present (worktree-convention rule 3).
    if (
        branch_names.requires_issue_number(current_branch)
        and (root / _WORKTREES_DIRNAME).is_dir()
        and git.is_main_worktree()
    ):
        return _reject(
            "ERROR: feature-branch commits from the main worktree are forbidden "
            f"({current_branch}).",
            "The main worktree is read-only under the worktree convention; "
            "edits flow through a worktree on a feature branch.",
            "To proceed:",
            f"  cd {root}/{_WORKTREES_DIRNAME}/<issue-N-slug>  "
            "# if a worktree already exists for this branch",
            f"  git worktree add {_WORKTREES_DIRNAME}/issue-N-<slug> "
            f"-b {current_branch} origin/develop  # to create one",
            "See docs/specs/worktree-convention.md for the full convention.",
        )

    return 0


if __name__ == "__main__":
    sys.exit(main())
