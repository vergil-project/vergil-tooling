"""Audit, diff, update and apply repository configuration for managed repos.

Combines the managed-file checks (vergil.toml, CLAUDE.md,
.claude/settings.json, .claude/hooks/, ...), run against a fresh shallow
clone of the repo's ``develop`` branch, with GitHub API configuration
auditing.

``update`` converges the GitHub side, then fixes the managed files in the
clone and proposes them as one sync PR, which it watches until merged (epic
vergil-project/.github#1064). ``apply``, which converges only the GitHub
side, is deprecated in its favour.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING

from vergil_tooling.lib import automation_identity, github, identity_mode, in_tree_audit
from vergil_tooling.lib.automation_identity import (
    AutomationIdentityError,
    automation_app_id,
    automation_app_slug,
)
from vergil_tooling.lib.cli import cli_main
from vergil_tooling.lib.config import VergilConfig, _parse_raw_config
from vergil_tooling.lib.develop_clone import DevelopCloneError, clone_develop
from vergil_tooling.lib.github_config import (
    INACTIVE_WORKFLOW_FIELD,
    ROLLING_TAG_BRANCH_FIELD,
    BypassUnreadable,
    ClassicProtectionReport,
    ConfigDiff,
    DesiredState,
    DiffItem,
    UndeclaredParam,
    apply_desired_state,
    assert_ci_gates_producible,
    compute_desired_state,
    compute_diff,
    fetch_actual_state,
    format_rules_delta,
)
from vergil_tooling.lib.mechanized_pr import MechanizedPRError, SyncResult, open_sync_pr
from vergil_tooling.lib.output import emit_error
from vergil_tooling.lib.remote_config import decode_contents as _decode_contents
from vergil_tooling.lib.remote_config import fetch_config_from_ref as _fetch_config_from_ref
from vergil_tooling.lib.remote_config import is_not_found as _is_not_found
from vergil_tooling.lib.repo_config import audit_local_config
from vergil_tooling.lib.repo_config_fixes import FIXERS, CannotFix
from vergil_tooling.lib.self_repo import is_self_repo
from vergil_tooling.lib.versions import VersionsError

if TYPE_CHECKING:
    from collections.abc import Callable

#: The automation job name of ``update``'s sync PRs: their branches are
#: ``automation/repo-config-sync/<run-id>`` (epic vergil-project/.github#1064).
SYNC_JOB = "repo-config-sync"

SYNC_PR_TITLE = "chore(repo-config): sync the managed files with the released templates"

#: The identity modes ``update`` refuses: the AI agent modes. The automation
#: identity is for mechanized work only, and ``update`` is never agent work.
_UPDATE_REFUSED_MODES = frozenset(
    {identity_mode.IdentityMode.USER, identity_mode.IdentityMode.AUDIT}
)

APPLY_DEPRECATION = (
    "vrg-github-repo-config apply is deprecated: use 'vrg-github-repo-config update', "
    "which converges the same GitHub settings and also fixes managed-file drift "
    "through one sync PR. apply's behaviour is unchanged."
)


@cli_main
def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.command == "apply":
        print(APPLY_DEPRECATION, file=sys.stderr)

    repo = _resolve_repo(args)
    if args.command == "update":
        return _in_target_org(repo, lambda: _update_repo(args, repo))

    # The managed-file checks read what is committed on *repo*'s develop, in a
    # fresh shallow clone, never the caller's checkout: a dirty or unrelated
    # cwd cannot change the result, and --repo audits from anywhere.
    in_tree = args.command == "audit" and args.in_tree_templates
    try:
        with clone_develop(repo) as clone:
            local_compliant = _audit_local_in_tree(repo, clone) if in_tree else _audit_local(clone)
    except DevelopCloneError as exc:
        # Without the files the audit could not complete: exit 2, never 1.
        emit_error(str(exc))
        return 2
    if local_compliant is None:
        return 2

    return _in_target_org(
        repo, lambda: _audit_and_apply(args, repo, local_compliant=local_compliant)
    )


def _audit_local(clone: Path) -> bool:
    """Audit the clone's managed files with the installed templates; print the report."""
    diff = audit_local_config(clone)
    print_local_diff(diff)
    return diff.is_compliant()


def _audit_local_in_tree(repo: str, clone: Path) -> bool | None:
    """Audit the clone's managed files with the clone's own source tree (#4414).

    ``audit --in-tree-templates`` is for vergil-tooling alone, which holds the
    master templates (``vrg-release`` passes it when releasing vergil-tooling):
    the managed files of its ``develop`` are checked against the templates
    being released, not the installed release's. Returns whether they are
    compliant, or ``None`` when the audit could not complete: *repo*'s
    ``develop`` is not vergil-tooling, or the source-tree audit failed. The
    report is printed by the source-tree process.
    """
    if not is_self_repo(clone):
        emit_error(
            f"--in-tree-templates audits vergil-tooling only, and {repo}'s develop "
            "is not the vergil-tooling project (its pyproject.toml does not name it)."
        )
        return None
    code = in_tree_audit.run(clone)
    if code == in_tree_audit.COMPLIANT:
        return True
    if code == in_tree_audit.NON_COMPLIANT:
        return False
    emit_error(
        f"The in-tree audit of {repo}'s managed files could not complete "
        f"(exit {code}); its output is above."
    )
    return None


def _in_target_org(repo: str, run: Callable[[], int]) -> int:
    """Run *run* with App tokens minted for *repo*'s owner.

    Every GitHub call targets *repo*, so the App token is minted for its owner
    rather than the cwd org (#3220). Under ``target_org`` a missing
    installation for that owner raises ``NoInstallationError`` instead of
    falling back to ambient auth.
    """
    try:
        with github.target_org(repo.split("/", 1)[0]):
            return run()
    except (github.NoInstallationError, github.AppAuthError) as exc:
        # The audit could not complete: exit 2, never the "non-compliant"
        # exit 1 that cli_main would otherwise give an auth failure (#1691).
        if isinstance(exc, github.NoInstallationError):
            emit_error(f"Could not audit {repo}: {github.no_installation_message(exc)}")
        else:
            emit_error(f"Could not audit {repo}: {github.app_auth_message(exc)}")
        return 2


def _update_repo(args: argparse.Namespace, repo: str) -> int:
    """``update``: converge *repo*'s GitHub side, then sync its managed files by PR.

    The steps: the identity gate, and for a human run the login its sync PR
    is opened as; the GitHub-side audit and convergence,
    shared with ``apply``; every fixer in :data:`FIXERS` on a fresh clone of
    ``develop``; one sync PR for whatever the fixers changed
    (:func:`open_sync_pr`); and the audit of the fixed clone.

    Exit codes:

    - **0:** the GitHub side converged and the managed files are in sync:
      no sync PR was needed, or the one opened this run merged;
    - **1:** drift that could not be fixed: a managed-file check with no
      fixer, a fix that cannot be computed (:class:`CannotFix`), an
      undeclared ruleset parameter, a branch named like a rolling tag,
      which must be deleted by hand, or a workflow GitHub disabled for
      inactivity, which must be re-enabled by hand. The sync PR for the fixable drift is
      still opened, and exit 1 applies only once it has merged;
    - **2:** something could not be audited or converged: an agent identity,
      the login a human run opens its PR as not being readable,
      a setting not checked (a ``BypassUnreadable`` included), a GitHub write,
      the clone or the PR failing, or a sync PR that did not merge (a failed
      check, a conflict, a closed PR, the branch-update cap or the deadline;
      the error names the PR and the reason). 2 outranks 1. A setting not
      checked or a failed GitHub write stops the run before the clone, so no
      PR is opened.
    """
    try:
        mode = _update_identity()
    except _IdentityRefusedError as exc:
        emit_error(str(exc))
        return 2
    print(f"  {repo}: identity: {_describe_identity(mode)}")
    try:
        opener = _opener_login(mode)
    except _IdentityRefusedError as exc:
        emit_error(str(exc))
        return 2

    github_code = _audit_and_apply(args, repo, local_compliant=True)
    if github_code == 2:
        return 2

    try:
        with clone_develop(repo) as clone:
            cannot_fix = _run_fixers(repo, clone)
            remaining = audit_local_config(clone)
            result = open_sync_pr(
                repo,
                clone,
                job=SYNC_JOB,
                title=SYNC_PR_TITLE,
                body=_sync_pr_body(repo, remaining, opener),
            )
    except (DevelopCloneError, MechanizedPRError) as exc:
        emit_error(str(exc))
        return 2

    _print_sync_result(repo, result)
    print_local_diff(remaining)
    if github_code == 1 or cannot_fix or not remaining.is_compliant():
        return 1
    return 0


class _IdentityRefusedError(Exception):
    """``update`` refuses this run's identity; the message says why."""


def _update_identity() -> identity_mode.IdentityMode:
    """This run's identity mode, which ``update`` may run as.

    Raises :class:`_IdentityRefusedError` when it refuses. ``update`` runs
    for the human and the verified org automation App, and refuses the AI
    agent modes by name. A run whose identity cannot be resolved
    (``$VRG_AUTOMATION_APP`` set but the token is not that App's, or an agent
    signal beside it) is refused with the resolver's reason.
    """
    try:
        mode = identity_mode.current_mode()
    except AutomationIdentityError as exc:
        msg = f"Refusing to update: the identity could not be resolved: {exc}"
        raise _IdentityRefusedError(msg) from exc
    if mode in _UPDATE_REFUSED_MODES:
        msg = (
            f"Refusing to update: the identity mode is {mode.value!r}, an AI agent mode. "
            f"update runs only as the human or the org automation App, and the "
            f"automation identity is never used for agent work."
        )
        raise _IdentityRefusedError(msg)
    return mode


def _opener_login(mode: identity_mode.IdentityMode) -> str | None:
    """The login a run in *mode* opens its sync PR as; ``None`` under the App.

    A human run reads the login the credentials post as, through the same
    ``gh api user`` call as the human-post ruling, since the PR body names it.
    A failed read refuses the run: it never falls back to the job's wording,
    which would claim the job opened a PR a person opened.
    """
    if mode is not identity_mode.IdentityMode.HUMAN:
        return None
    try:
        return github.read_output("api", "user", "--jq", ".login")
    except github.GitHubAPIError as exc:
        msg = (
            "Refusing to update: cannot read the login this run opens the sync PR as "
            f"(gh api user failed; run update logged in to gh): {exc}"
        )
        raise _IdentityRefusedError(msg) from exc


def _describe_identity(mode: identity_mode.IdentityMode) -> str:
    """The resolved identity mode as ``update`` logs it (vergil-tooling#4433).

    The automation mode names the App's bot login, which the resolver has
    verified the token belongs to: ``automation (<slug>[bot])``. Every other
    mode is its name alone. No credential is read or printed.
    """
    if mode is identity_mode.IdentityMode.AUTOMATION:
        slug = automation_identity.env_slug()
        if slug is None:
            msg = "the automation identity resolved without $VRG_AUTOMATION_APP set"
            raise RuntimeError(msg)
        return f"{mode.value} ({slug}[bot])"
    return str(mode.value)


def _run_fixers(repo: str, clone: Path) -> list[CannotFix]:
    """Run every fixer in :data:`FIXERS` on *clone*; return what could not be fixed.

    A :class:`CannotFix` is collected and never stops the fixers after it, so
    one unfixable file does not hold back the fixes that can be made.
    """
    cannot_fix: list[CannotFix] = []
    for fixer in FIXERS:
        try:
            changed = fixer(clone)
        except CannotFix as exc:
            print(f"  {repo}: {exc}")
            cannot_fix.append(exc)
            continue
        if changed:
            name = getattr(fixer, "__name__", repr(fixer))
            print(f"  {repo}: fixed {name.removeprefix('fix_')}")
    return cannot_fix


def _sync_pr_body(repo: str, remaining: ConfigDiff, opener: str | None) -> str:
    """The sync PR's body: what it is, who opened it, and what it leaves for a human.

    *opener* is the login a hand-run ``update`` opens the PR as, or ``None``
    when the sync job (the App) opens it. *remaining* is the audit of the
    fixed clone. Every :class:`CannotFix` is in it too, since a fixer and its
    check share one ``<name>_drift``.
    """
    watching = (
        "watches it until it merges, updating the branch when `develop` moves and "
        "merging it once its required checks pass. A later run replaces it while it "
        "is still open."
    )
    if opener is None:
        who = f"The repo-config sync job opened it and {watching}"
    else:
        who = (
            "A person ran `vrg-github-repo-config update` by hand (login "
            f"`{opener}`) and opened it; the run {watching}"
        )
    lines = [
        f"`vrg-github-repo-config update` found managed files on `develop` of {repo} "
        f"that differ from the released master copies. This PR brings them in sync.",
        "",
        who,
    ]
    if remaining.items:
        lines += ["", "Left for a human, since this run could not fix them:", ""]
        lines += [f"- `{item.field}`: {item.actual}" for item in remaining.items]
    return "\n".join(lines) + "\n"


def _print_sync_result(repo: str, result: SyncResult) -> None:
    for url in result.closed:
        print(f"  {repo}: closed the earlier sync PR {url}")
    if result.status == "merged":
        print(f"  {repo}: sync PR {result.pr_url} merged")
    elif result.status == "held":
        print(
            f"  {repo}: sync PR {result.pr_url} is {result.detail}; "
            "the release's re-arm sweep arms it"
        )
    else:
        print(f"  {repo}: managed files need no sync PR")


def _audit_and_apply(args: argparse.Namespace, repo: str, *, local_compliant: bool) -> int:
    """Audit *repo*'s GitHub config and, for ``apply`` and ``update``, converge it.

    Runs inside the caller's ``github.target_org`` scope for *repo*'s owner.
    ``update`` shares this path with ``apply``, with two differences: a write
    that fails is exit 2 for ``update`` (not converged), never ``apply``'s
    exit 1, and a ``bypass_actors`` field skipped as unreadable makes
    ``update`` refuse, since it converges only what it has audited.
    """
    updating = args.command == "update"
    all_compliant = local_compliant
    # Exit codes are a contract for callers (e.g. vrg-release): 0 = compliant,
    # 1 = genuinely non-compliant, 2 = the audit could not complete. Config
    # resolution and the GitHub state fetch can fail operationally (missing
    # vergil.toml, a [ci].versions pin outside the published version window,
    # HTTP 403 reading actions/permissions under an App token); those are exit
    # 2 with a clean diagnostic, never a false "non-compliant" verdict or a raw
    # traceback (#1691, #3670).
    try:
        config = _load_local_config(args.config) if args.config else _resolve_config(repo)
    except github.GitHubAPIError as exc:
        emit_error(f"Could not resolve vergil.toml for {repo}: {exc}")
        return 2
    except RuntimeError as exc:
        emit_error(str(exc))
        return 2

    try:
        github_diff = _audit_repo(repo, config, log_bypass=updating)
    except VersionsError as exc:
        # The desired state carries the CI versions resolved from the published
        # window; the error already says what to fix, so report it on one line.
        emit_error(f"Could not resolve the CI versions for {repo}: {exc}")
        return 2
    except (github.GitHubAPIError, RuntimeError) as exc:
        emit_error(f"Could not audit {repo}: {exc}")
        return 2
    _print_diff(repo, github_diff)
    if github_diff.has_drift():
        all_compliant = False

    if args.command == "diff":
        if github_diff.not_checked:
            # A diff that could not read every setting is incomplete (#4322).
            emit_error(_not_checked_summary(repo, github_diff))
            return 2
        return 0
    if args.command == "audit":
        if not all_compliant:
            return 1
        if github_diff.not_checked:
            # No drift in what was read, but some settings could not be read:
            # the audit did not complete, so it is never a clean exit 0 (#3816).
            emit_error(_not_checked_summary(repo, github_diff))
            return 2
        return 0

    if github_diff.not_checked:
        # apply and update converge every setting, so they need to read them
        # all first: nothing is converged, and update opens no PR.
        emit_error(f"Refusing to {args.command}: {_not_checked_summary(repo, github_diff)}")
        return 2
    skipped_bypass = [f for f in github_diff.skipped if f.endswith(".bypass_actors")]
    if updating and skipped_bypass:
        emit_error(
            f"Refusing to update: {', '.join(skipped_bypass)} of {repo} could not be "
            f"read with GitHub App credentials, so they were not audited. Run update "
            f"as the human or the org automation App."
        )
        return 2

    branch_prefix = f"{ROLLING_TAG_BRANCH_FIELD}."
    shadowing = [i for i in github_diff.items if i.field.startswith(branch_prefix)]
    workflow_prefix = f"{INACTIVE_WORKFLOW_FIELD}."
    inactive = [i for i in github_diff.items if i.field.startswith(workflow_prefix)]
    if github_diff.is_compliant():
        print("GitHub config compliant, nothing to apply.")
    elif len(github_diff.items) > len(shadowing) + len(inactive):
        print(f"  Applying to {repo}...")
        try:
            reports = _apply_repo(repo, config)
        except VersionsError as exc:
            emit_error(f"Could not resolve the CI versions for {repo}: {exc}")
            return 2
        except RuntimeError as exc:
            emit_error(str(exc))
            # apply keeps its exit 1; for update the GitHub side did not converge.
            return 2 if updating else 1
        except github.GitHubAPIError as exc:
            if not updating:
                raise
            emit_error(f"Could not converge {repo}: {exc}")
            return 2
        print(f"  {repo}: applied")
        for report in reports:
            print(f"  {repo}: classic protection on {report.branch} — {report.summary()}")

    if github_diff.undeclared:
        # apply cannot converge an undeclared parameter: the PUT body omits
        # the key, so GitHub re-applies its server-side default and the repo
        # stays non-compliant until the spec decides on/off (#3548).
        print(
            f"  {repo}: apply cannot resolve {len(github_diff.undeclared)} undeclared "
            f"ruleset parameter(s); declare each on or off in the desired spec, or "
            f"add it to _STRIP_RULE_PARAMS, then re-run."
        )
        return 1

    if shadowing:
        # apply never deletes a branch: one named like a rolling tag shadows
        # the tag for consumers that resolve a branch first, so it stays drift
        # until a human removes it (the branch-name ruleset allows deletion).
        names = ", ".join(i.field.removeprefix(branch_prefix) for i in shadowing)
        print(
            f"  {repo}: apply does not delete branches; delete the branch(es) named "
            f"like a rolling tag by hand, then re-run: {names}"
        )
        return 1

    if inactive:
        # Report only (vergil-tooling#5226): GitHub switched these scheduled
        # workflows off after 60 days with no repository activity, so they
        # fail silently by not running. apply never turns a workflow back on.
        paths = ", ".join(i.field.removeprefix(workflow_prefix) for i in inactive)
        print(
            f"  {repo}: apply does not re-enable workflows; GitHub disabled these "
            f"for inactivity, so they no longer run. Re-enable each by hand "
            f"(gh workflow enable <file name> --repo {repo}), then re-run: {paths}"
        )
        return 1

    if not local_compliant:
        return 1

    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Enforce canonical repository configuration.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    for name in ("audit", "diff", "update", "apply"):
        sp = sub.add_parser(name)
        sp.add_argument(
            "--repo",
            help="Single repo (OWNER/REPO); defaults to current git remote",
        )
        sp.add_argument(
            "--config",
            help="Local path to vergil.toml (overrides remote fetch)",
        )
        if name == "audit":
            sp.add_argument(
                "--in-tree-templates",
                action="store_true",
                help=(
                    "vergil-tooling only: check its managed files against the templates "
                    "in its develop's source tree instead of the installed release's"
                ),
            )

    return parser.parse_args(argv)


def _resolve_repo(args: argparse.Namespace) -> str:
    """Return the repo to operate on."""
    if args.repo:
        return str(args.repo)
    return github.current_repo()


def _load_local_config(path: str) -> VergilConfig:
    """Load and parse vergil.toml from a local file path."""
    with Path(path).open("rb") as f:
        raw = tomllib.load(f)
    return _parse_raw_config(raw, source=path)


# Canonical config branches, in resolution order: the released/stable branch
# first, then the integration branch as a bootstrap fallback.
_DEFAULT_BRANCH = "develop"


_CI_WORKFLOW_PATH = ".github/workflows/ci.yml"


def _fetch_ci_workflow(repo: str, ref: str) -> str:
    """Fetch the committed ``.github/workflows/ci.yml`` of ``repo`` at ``ref``.

    An absent ci.yml (HTTP 404) is a hard error, never a skip: the CI-gates
    rulesets always require status checks, and with no ci.yml nothing posts them
    on a pull_request, so applying the rulesets would block every merge — the
    exact failure the producibility guard exists to prevent (issue #2788).
    Non-404 API errors propagate unchanged.
    """
    try:
        content_data = github.read_json(
            "api",
            f"repos/{repo}/contents/{_CI_WORKFLOW_PATH}?ref={ref}",
        )
    except github.GitHubAPIError as exc:
        if _is_not_found(exc):
            msg = (
                f"Refusing to apply the CI-gates rulesets to {repo}: "
                f"{_CI_WORKFLOW_PATH} is absent from the '{ref}' branch, so no "
                f"required status check could ever report on a pull_request and "
                f"every merge would be blocked. Commit a ci.yml to '{ref}' "
                f"(vrg-github-repo-init generates the canonical one) before applying."
            )
            raise RuntimeError(msg) from exc
        raise
    return _decode_contents(repo, ref, _CI_WORKFLOW_PATH, content_data)


def _load_cwd_config() -> VergilConfig | None:
    """Load vergil.toml from the current working directory, or None if absent."""
    path = Path.cwd() / "vergil.toml"
    if not path.exists():
        return None
    return _load_local_config(str(path))


def _resolve_config(repo: str) -> VergilConfig:
    """Resolve the canonical vergil.toml for ``repo`` from the default branch.

    Resolution order: the ``develop`` branch (the fleet default branch), then
    the local working-directory copy when the cwd is a checkout of ``repo``.
    Config tracks the **default branch**: everything else GitHub does off a
    repo — workflows above all — runs from the default branch, so a config
    change merged to ``develop`` must apply immediately, the same paradigm.

    ``main`` is deliberately NOT consulted. Under GitFlow, content reaches
    ``main`` only by way of ``develop``, so ``main`` can never hold a
    vergil.toml that ``develop`` lacks — a ``main`` fallback could only ever
    return the same file or a staler one, never a uniquely-available one. And
    reading ``main`` *first* was the original bug: it silently ignored a
    merged-to-develop change until a release carried it to ``main``, and
    ``main`` may not exist at all in a new or unreleased repo
    (vergil-tooling#2530).

    The local copy is the final bootstrap fallback — run ``apply`` from the
    repo root before the file has landed on ``develop`` — so a human can apply
    a config that has not landed yet. Agents may *write* vergil.toml, so the
    fallback is safe only where no agent edit can be read unreviewed. A human
    run (``apply``) is owned by the human, who sees the checkout it runs in.
    An automation run (``update`` in ops, epic vergil-project/.github#1064)
    has no human in the loop, but its job runs only from ``develop`` and
    checks out ``ref: develop``, so its working copy holds only content
    already merged to ``develop``, never an unmerged agent edit. The fallback
    is gated on the cwd matching the target repo so a ``--repo other/repo``
    run can never apply the current directory's unrelated config.
    """
    config = _fetch_config_from_ref(repo, _DEFAULT_BRANCH)
    if config is not None:
        return config
    cwd_is_repo = _cwd_matches_repo(repo)
    if cwd_is_repo:
        local = _load_cwd_config()
        if local is not None:
            return local
    locations = "the 'develop' branch"
    if cwd_is_repo:
        locations += " and the current directory"
    msg = (
        f"vergil.toml could not be resolved for {repo}: it is absent from "
        f"{locations}. Confirm the file exists on a canonical branch or in this "
        f"checkout, that the repo exists, and that your credentials have access. "
        f"To apply from a specific file, pass --config <path/to/vergil.toml>."
    )
    raise RuntimeError(msg)


def _bypass_mode(repo: str, *, automation: bool) -> tuple[bool, int | None]:
    """``(skip_bypass, automation_app_id)`` for this run's identity.

    *automation* is :func:`identity_mode.is_automation`, resolved by the caller.

    ``bypass_actors`` are skipped only for an App token that is not the
    automation identity (an agent App's token or a CI ``GITHUB_TOKEN``):
    GitHub never shows that field to it. Every other run, the human's and the automation App's,
    manages them, so it needs the org automation App's numeric ID for the
    automation-branch ruleset (epic vergil-project/.github#1064, spec §6.1).
    A failed lookup raises :class:`AutomationIdentityError`.
    """
    if github.is_app_mode() and not automation:
        return True, None
    owner = repo.split("/", 1)[0]
    return False, automation_app_id(automation_app_slug(owner))


def _audit_repo(repo: str, config: VergilConfig, *, log_bypass: bool = False) -> ConfigDiff:
    """Compute diff between desired and actual GitHub state for a repo.

    Under the automation identity an empty ``bypass_actors`` read of a
    non-empty desired list is recorded as not checked
    (:class:`BypassUnreadable`), so the audit is incomplete and ``apply``
    refuses before writing anything.

    *log_bypass* (``update``'s) prints each managed ruleset's
    ``bypass_actors`` as read back (:func:`_print_bypass_read`).
    """
    # Resolved once: under VRG_AUTOMATION_APP each resolution asks GitHub.
    automation = identity_mode.is_automation()
    skip_bypass, app_id = _bypass_mode(repo, automation=automation)
    result = fetch_actual_state(repo)
    desired = compute_desired_state(
        config,
        skip_bypass=skip_bypass,
        automation_app_id=app_id,
    )
    diff = compute_diff(
        desired=desired,
        actual=result.state,
        not_checked=result.not_checked,
        automation=automation,
    )
    if log_bypass:
        _print_bypass_read(repo, desired, result.state, diff)
    return diff


def _print_bypass_read(
    repo: str, desired: DesiredState, actual: DesiredState, diff: ConfigDiff
) -> None:
    """Print each managed ruleset's ``bypass_actors`` as read back (vergil-tooling#4433).

    One line per ruleset of the desired state: the actors read, each as
    ``<actor_type> <actor_id> <bypass_mode>``, or ``none`` for an empty read
    taken at its word; or why the list was not read back: skipped (the field
    is unmanaged for this identity), not checked (an empty read under the
    automation identity, a :class:`BypassUnreadable`), or the ruleset absent.
    """
    actual_by_name = {rs.name: rs for rs in actual.rulesets}
    unreadable = {nc.field for nc in diff.not_checked if isinstance(nc, BypassUnreadable)}
    for rs in desired.rulesets:
        field = f"rulesets.{rs.name}.bypass_actors"
        live = actual_by_name.get(rs.name)
        if rs.bypass_actors is None:
            read = "skipped (not visible with GitHub App credentials)"
        elif field in unreadable:
            read = "not checked (read back empty under the automation identity, so unreadable)"
        elif live is None:
            read = f"not read (the ruleset does not exist on {repo})"
        elif not live.bypass_actors:
            read = "none"
        else:
            read = ", ".join(
                f"{actor.get('actor_type')} {actor.get('actor_id')} {actor.get('bypass_mode')}"
                for actor in live.bypass_actors
            )
        print(f"  {repo}: {field} read back: {read}")


def _format_item(item: DiffItem) -> str:
    if item.field.startswith("rulesets.") and item.field.endswith(".rules"):
        delta = format_rules_delta(item.expected, item.actual)
        if delta is not None:
            indented = "\n".join(f"      {line}" for line in delta.splitlines())
            return f"    {item.field}:\n{indented}"
    return f"    {item.field}: expected={item.expected!r}, actual={item.actual!r}"


def _format_undeclared(param: UndeclaredParam) -> str:
    """Render an undeclared ruleset parameter as an actionable line (#3548)."""
    return (
        f"    UNDECLARED PARAMETER: rulesets.{param.ruleset} rule {param.rule_type!r} "
        f"has {param.key!r} = {param.value!r} live, but the desired spec does not "
        f"declare it (likely a new GitHub default). Declare it on or off in the "
        f"desired ruleset (lib/github_config.py), or add it to _STRIP_RULE_PARAMS "
        f"if it should be ignored."
    )


def print_local_diff(diff: ConfigDiff) -> None:
    """Print local config audit results."""
    if diff.is_compliant():
        print("  local: compliant")
    else:
        print(f"  local: NON-COMPLIANT ({len(diff.items)} issues)")
        for item in diff.items:
            print(_format_item(item))
    _print_warnings(diff)


def _print_warnings(diff: ConfigDiff) -> None:
    """Print advisory warnings (non-compliance-affecting) for a diff."""
    for warning in diff.warnings:
        print(f"    WARNING: {warning}")


def _not_checked_summary(repo: str, diff: ConfigDiff) -> str:
    """One line saying the audit of *repo* is incomplete, and what it needs."""
    permissions = ", ".join(sorted({nc.permission for nc in diff.not_checked}))
    return (
        f"Could not fully audit {repo}: {len(diff.not_checked)} setting(s) not checked "
        f"(needs {permissions}). Run the audit as an identity that holds it."
    )


def _print_diff(repo: str, diff: ConfigDiff) -> None:
    """Print GitHub config diff results for a repo."""
    if diff.has_drift():
        print(f"  {repo}: NON-COMPLIANT ({len(diff.items) + len(diff.undeclared)} issues)")
        for item in diff.items:
            print(_format_item(item))
        for param in diff.undeclared:
            print(_format_undeclared(param))
    elif diff.not_checked:
        print(
            f"  {repo}: NOT FULLY AUDITED (no drift in the settings read; "
            f"{len(diff.not_checked)} not checked)"
        )
    else:
        print(f"  {repo}: compliant")
    for nc in diff.not_checked:
        if isinstance(nc, BypassUnreadable):
            print(
                f"    {nc.field}: not checked (read back empty under the automation "
                f"identity, so unreadable; needs {nc.permission})"
            )
        else:
            print(f"    {nc.field}: not checked (needs {nc.permission})")
    for field_name in diff.skipped:
        if field_name.endswith(".bypass_actors"):
            print(f"    {field_name}: skipped (not visible with GitHub App credentials)")
    _print_warnings(diff)


def _apply_repo(repo: str, config: VergilConfig) -> list[ClassicProtectionReport]:
    """Apply desired state to a repo. Returns the classic-protection cleanup report.

    Before anything is written, every desired CI-gates ruleset
    (``CI gates (develop)`` and, with a ``main`` branch, ``CI gates (main)``) is
    cross-checked against the repo's committed ci.yml on the default branch —
    the same producibility guard repo-init runs — so a routine sync can never
    (re)apply a required status check no pull_request job emits (issue #2788).

    The rulesets are written whole, so their ``bypass_actors`` are never
    skipped here: the org automation App's ID is always resolved.
    """
    owner = repo.split("/", 1)[0]
    app_id = automation_app_id(automation_app_slug(owner))
    desired = compute_desired_state(
        config,
        skip_bypass=False,
        automation_app_id=app_id,
    )
    ci_yaml = _fetch_ci_workflow(repo, _DEFAULT_BRANCH)
    assert_ci_gates_producible(
        desired,
        ci_yaml,
        source=f"{repo}@{_DEFAULT_BRANCH}:{_CI_WORKFLOW_PATH}",
    )
    return apply_desired_state(repo, desired)


def _cwd_matches_repo(repo: str) -> bool:
    """Check whether CWD's git ``origin`` remote names the target repo.

    The comparison is local and case-insensitive (GitHub owner and repo names
    are), so it needs no network and no token: ``apply`` runs it inside the
    target owner's ``target_org`` scope, where a ``gh`` lookup of an unrelated
    checkout in another org would fail rather than read as "not this repo".

    Only the answers that mean "not this repo" read as no match: a CWD that is
    not a git checkout, has no ``origin`` remote, or whose ``origin`` is not a
    github.com repo, or names another one. Any other failure propagates, so the
    user sees why the current directory could not be checked (vergil-tooling#4311).
    """
    origin = _cwd_origin_url()
    if origin is None:
        return False
    cwd_repo = github.github_remote_repo(origin)
    return cwd_repo is not None and cwd_repo.lower() == repo.lower()


# git's diagnostics for "the CWD is not a checkout" and "it has no such remote",
# read under LC_ALL=C so a localized git cannot reword them.
_NOT_A_CHECKOUT_MARKERS = ("not a git repository", "No such remote")


def _cwd_origin_url() -> str | None:
    """The CWD checkout's ``origin`` URL, or ``None`` when there is no such remote.

    ``None`` only when git reports that the CWD is not a checkout or has no
    ``origin``. Any other git failure (a refused ``safe.directory``, a corrupt
    repository) raises :class:`RuntimeError` carrying git's own diagnostic,
    which ``apply`` reports as a clean exit-2 error. Run directly rather than
    through ``lib.git``, whose failure path echoes git's stderr: here a
    non-checkout is an expected answer, not an error.
    """
    result = subprocess.run(  # noqa: S603
        ["git", "remote", "get-url", "origin"],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "LC_ALL": "C", "GIT_TERMINAL_PROMPT": "0"},
    )
    if result.returncode == 0:
        return result.stdout.strip()
    if any(marker in result.stderr for marker in _NOT_A_CHECKOUT_MARKERS):
        return None
    detail = result.stderr.strip() or f"git exited {result.returncode} with no message"
    msg = f"could not read the current directory's git 'origin' remote: {detail}"
    raise RuntimeError(msg)


if __name__ == "__main__":
    sys.exit(main())
