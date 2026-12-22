"""Safe gh wrapper for AI agent sessions.

Enforces identity-aware subcommand allowlists and flag deny lists.
Injects GitHub App installation tokens when available.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from vergil_tooling.lib import (
    epics,
    gh_version,
    github,
    identity_mode,
    linkage,
    operational_close,
    retry,
    trust,
)
from vergil_tooling.lib.cli import cli_main
from vergil_tooling.lib.release_groups import guard
from vergil_tooling.lib.trusted_authors import TrustedAuthorsNotConfiguredError

if TYPE_CHECKING:
    from collections.abc import Callable

_ALLOWED: dict[str, set[str]] = {
    "issue": {"view", "close", "reopen", "edit", "list", "comment", "transfer"},
    # `update-branch` (optionally `--rebase`) brings a PR branch up to date
    # with its base server-side, with no checkout or force-push, and crosses
    # no human gate. It writes, so it stays off the audit allowlist. See
    # issue #3542. An agent's update of a PR into develop is refused: every
    # new head of such a PR is made through the one PR path (epic
    # vergil-project/.github#1664; see _update_branch_refusal).
    "pr": {
        "view",
        "checks",
        "list",
        "diff",
        "comment",
        "edit",
        "review",
        "merge",
        "update-branch",
    },
    # `rerun` lets an agent retry a failed CI job without a human round trip:
    # it repeats an existing run and crosses no human gate. It needs the user
    # App's Actions: write grant (issue #5208). It starts CI work, so it stays
    # off the audit allowlist. See issue #3420.
    "run": {"list", "view", "watch", "rerun"},
    # `workflow` and `cache` are read-only here. `workflow run` is denied
    # outright (see _DENIED_ALWAYS); enable/disable and cache delete fall to
    # the action-level allowlist's deny-by-default. See issue #3420.
    "workflow": {"list", "view"},
    "cache": {"list"},
    "repo": {"view", "list"},
    # `release` is read-only here: `list` and `view` query release facts
    # directly (#2539), and `download` fetches a release's assets, such as its
    # evidence bundle and manifest, so a validation run reads them through the
    # wrapper rather than curl (#5002). It writes only local files. Write
    # actions (create/edit/delete/upload) are denied by the action-level
    # allowlist's deny-by-default.
    "release": {"list", "view", "download"},
    "label": {"list", "create"},
    # `variable` is read-only here: `list` and `get` read a repo's or org's
    # Actions variables (not secrets). `set` and `delete` are denied by the
    # action-level allowlist's deny-by-default. See issue #5001.
    "variable": {"list", "get"},
    # `gh search` is read-only across all its subcommands (code/commits/
    # issues/prs/repos), so it fits the wrapper's no-mutation safety model.
    # Enables cross-org GitHub code search for fleet-wide sweeps (#2505).
    "search": {"code", "commits", "issues", "prs", "repos"},
}

_ALLOWED_AUDIT: dict[str, set[str]] = {
    "pr": {"view", "diff", "list", "checks", "comment", "review"},
    # Listing and viewing workflows and caches only reads CI configuration
    # and state, which a reviewer may need to judge a PR's checks, so the
    # least-privilege audit identity gets them too. See issue #3420.
    "workflow": {"list", "view"},
    "cache": {"list"},
}

_DENIED_ALWAYS: dict[str, dict[str, str]] = {
    "issue": {
        # Issue creation must go through a shape-specific tool so there is no
        # bypass around linkage. Denied for every identity. See issues #2017,
        # #2069. Each tool forces its shape: a task is born linked to an epic, an
        # epic is top-level in <org>/.github, an intake capture is born linked
        # under its home's intake epic.
        "create": (
            "Use vrg-issue-create (task under an epic), vrg-epic-create "
            "(top-level epic), or vrg-intake-create (intake issue linked under "
            "the intake epic) instead of gh issue create."
        ),
    },
    "pr": {
        "close": "gh pr close is denied by vrg-gh.",
    },
    "repo": {
        "edit": "gh repo edit is denied by vrg-gh.",
        "create": "gh repo create is denied by vrg-gh.",
        "delete": "gh repo delete is denied by vrg-gh.",
    },
    # Dispatching a workflow can start CD or a release, which is a human
    # action. Denied for every identity. See issue #3420.
    "workflow": {
        "run": (
            "Dispatching a workflow can start CD or a release, which is a "
            "human action; ask the human to run it."
        ),
    },
}

_DENIED_AGENT: dict[str, dict[str, str]] = {
    # The agent opens and merges its own PR only through the gated path:
    # report-ready records it, vrg-submit-pr runs the gates, opens it and turns
    # auto-merge on (epic vergil-project/.github#1384). Raw gh stays denied.
    "pr": {
        "create": (
            "The user agent opens a PR only through the gated path: record it with "
            "'vrg-pr-workflow report-ready', then run vrg-submit-pr."
        ),
        "edit": (
            "No agent edits a PR with gh; the user agent corrects the PR metadata with "
            "'vrg-pr-workflow report-ready' before vrg-submit-pr opens the PR."
        ),
        "merge": (
            "The user agent merges its PR only through the gated path: vrg-submit-pr turns "
            "auto-merge on after 'vrg-pr-workflow report-ready'."
        ),
    },
    # `issue` has no agent-denied pairs: `close` and `reopen` are both
    # non-destructive and reversible, so both are allowed for the USER agent
    # (closing is automated/mechanical; reopening is trivially re-closed and
    # lets an agent run reopen remediation directly). AUDIT stays barred from
    # both because `issue` is not in its allowlist at all (least privilege).
    # See issues #1966 (original close/reopen split) and #2260 (un-denying
    # reopen).
}

_DENIED_HUMAN: dict[str, dict[str, str]] = {
    "pr": {
        "create": "Use vrg-submit-pr instead of gh pr create.",
    },
}

_DENIED_TOP: dict[str, str] = {
    "auth": "gh auth is denied by vrg-gh.",
}

# `gh api` is identity-aware (handled in main, not in _DENIED_TOP):
#   human -> full; audit -> read-only GET; user/other agent -> denied.
# These flags flip gh's default verb from GET to POST.
_API_WRITE_FLAGS: set[str] = {"-f", "-F", "--field", "--raw-field", "--input"}

_MIN_MERGE_ARGS = 3

# `run job-log` is a wrapper-native command, not a gh subcommand: gh can read
# one job's log only by downloading the whole run's log archive (`gh run view
# --job <id> --log`), which fails on a run with many jobs. It maps to exactly
# one read-only REST endpoint, built here from validated parts, so it reopens
# none of the `gh api` access the user identity is denied. It is available to
# every identity, audit included, because it only reads. See issue #4597.
_JOB_LOG_SUB = "job-log"
_JOB_LOG_USAGE = "usage: vrg-gh run job-log --repo <owner>/<repo> --job <job-id>"
# GitHub owner (user or org) names: alphanumerics and hyphens, at most 39
# characters, not starting with a hyphen. Repository names: alphanumerics,
# '.', '-' and '_', at most 100 characters. Neither admits '/', '?', '#', '%',
# '{' or whitespace, so the endpoint path cannot be redirected or extended.
_OWNER_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")
_REPO_RE = re.compile(r"[A-Za-z0-9._-]{1,100}")
_JOB_ID_RE = re.compile(r"[1-9][0-9]{0,19}")
# Terminal escape sequences: CSI (ESC [ ... final byte), OSC (ESC ] ... BEL or
# ESC \), and any other two-byte ESC sequence. Then every remaining C0 control
# character except tab and newline, DEL, and the C1 controls (which include
# the 8-bit CSI and OSC introducers).
_ESCAPE_SEQUENCE_RE = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b\n]*(?:\x07|\x1b\\)?|\x1b[^\n]?"
)
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


@cli_main
def main(argv: list[str] | None = None) -> int:
    if argv is None:
        argv = sys.argv[1:]

    if not argv:
        print("usage: vrg-gh <subcommand> <action> [args...]", file=sys.stderr)
        return 2

    if argv[0] in ("-h", "--help"):
        _print_help()
        return 0

    top = argv[0]

    if top in _DENIED_TOP:
        msg = _DENIED_TOP[top]
        print(f"vrg-gh: {top} is denied. {msg}", file=sys.stderr)
        return 1

    if top == "run" and len(argv) >= 2 and argv[1] == _JOB_LOG_SUB:  # noqa: PLR2004
        return _job_log(argv[2:])

    # Identity-aware `gh api`: the broad escape hatch is gated per identity.
    if top == "api":
        mode = identity_mode.current_mode()
        if mode == identity_mode.IdentityMode.USER:
            print(
                "vrg-gh: gh api is denied for the user identity "
                "(broad write-capable escape hatch).",
                file=sys.stderr,
            )
            return 1
        if mode == identity_mode.IdentityMode.AUDIT and not _api_is_get(argv):
            print(
                "vrg-gh: gh api is restricted to read-only GET calls for the audit identity.",
                file=sys.stderr,
            )
            return 1
        # human (full) or audit GET: execute directly, bypassing the
        # subcommand-pair allowlist (api has no fixed sub-actions).
        return _exec_gh(argv)

    allowed = _get_allowed()

    if top not in allowed:
        print(
            f"vrg-gh: {top} is not recognized. Allowed: {', '.join(sorted(allowed))}",
            file=sys.stderr,
        )
        return 1

    if len(argv) < 2:  # noqa: PLR2004
        print(
            f"vrg-gh: {top} requires a subcommand. Allowed: {', '.join(sorted(allowed[top]))}",
            file=sys.stderr,
        )
        return 1

    sub = argv[1]

    denied_pairs = _get_denied_pairs()
    if top in denied_pairs and sub in denied_pairs[top]:
        msg = denied_pairs[top][sub]
        print(f"vrg-gh: {top} {sub} is denied. {msg}", file=sys.stderr)
        return 1

    if sub not in allowed[top]:
        print(
            f"vrg-gh: {top} {sub} is not recognized. Allowed: {', '.join(sorted(allowed[top]))}",
            file=sys.stderr,
        )
        return 1

    mode = identity_mode.current_mode()

    if (
        top == "pr"
        and sub == "review"
        and "--approve" in argv
        and mode not in (identity_mode.IdentityMode.AUDIT, identity_mode.IdentityMode.HUMAN)
    ):
        print(
            "vrg-gh: pr review --approve is denied. "
            "PR approval is restricted to the audit identity or a human maintainer.",
            file=sys.stderr,
        )
        return 1

    if (
        top == "pr"
        and sub == "merge"
        and not identity_mode.is_agent()
        and len(argv) < _MIN_MERGE_ARGS
    ):
        print(
            "vrg-gh: pr merge is denied. pr merge requires a PR number or URL.",
            file=sys.stderr,
        )
        return 1

    if top == "issue" and sub == "edit":
        raw = _raw_subissue_flag(argv[2:])
        if raw is not None:
            print(
                f"vrg-gh: issue edit {raw} is refused. A raw sub-issue write bypasses "
                "the epic chain, which links past GitHub's 100-child limit through "
                "continuations (vergil-project/.github#1609): link a task with "
                "vrg-epic-link and move one with vrg-epic-move.",
                file=sys.stderr,
            )
            return 1

    if top == "issue" and sub == "close" and identity_mode.is_agent():
        refused = _operational_close_refusal(argv[2:])
        if refused is not None:
            print(f"vrg-gh: issue close is refused. {refused}", file=sys.stderr)
            return 1

    if top == "issue" and sub == "transfer":
        refused = _transfer_refusal(argv[2:])
        if refused is not None:
            print(f"vrg-gh: issue transfer is refused. {refused}", file=sys.stderr)
            return 1

    if top == "pr" and sub == "update-branch" and identity_mode.is_agent():
        refused = _update_branch_refusal(argv[2:])
        if refused is not None:
            print(f"vrg-gh: pr update-branch is refused. {refused}", file=sys.stderr)
            return 1

    if top == "run" and sub == "rerun" and mode == identity_mode.IdentityMode.USER:
        refused = _run_rerun_refusal(argv[2:])
        if refused is not None:
            print(f"vrg-gh: run rerun is refused. {refused}", file=sys.stderr)
            return 1

    if top == "pr" and sub == "edit":
        refused = _closing_line_refusal(argv[2:])
        if refused is not None:
            print(f"vrg-gh: pr edit is refused. {refused}", file=sys.stderr)
            return 1

    rc = _exec_gh(argv)
    # `--help` forwards to gh's own help and exits 0 with no rerun requested.
    if (
        top == "run"
        and sub == "rerun"
        and rc == 0
        and not any(arg in ("-h", "--help") for arg in argv[2:])
    ):
        print(_rerun_confirmation(argv[2:]))
    return rc


def _rerun_confirmation(args: list[str]) -> str:
    """Return the line confirming a successful ``run rerun`` of *args*.

    gh prints its own "Requested rerun" line only when its stdout is a
    terminal, and vrg-gh captures gh's output, so a successful rerun would
    otherwise print nothing and look the same as a no-op (#5175). A run or
    job ID is named only when it is all digits, so no argument text reaches
    the terminal unchecked.
    """
    job: str | None = None
    run: str | None = None
    failed = False
    i = 0
    while i < len(args):
        arg = args[i]
        i += 1
        if arg in ("--job", "-j") and i < len(args):
            job = args[i]
            i += 1
        elif arg.startswith("--job="):
            job = arg.removeprefix("--job=")
        elif arg in ("--repo", "-R"):
            i += 1
        elif arg == "--failed":
            failed = True
        elif not arg.startswith("-") and run is None:
            run = arg
    if job is not None:
        return f"Requested rerun of job {job}" if _JOB_ID_RE.fullmatch(job) else "Requested rerun"
    scope = " (failed jobs)" if failed else ""
    if run is not None and _JOB_ID_RE.fullmatch(run):
        return f"Requested rerun{scope} of run {run}"
    return f"Requested rerun{scope}"


# The user agent's `run rerun` is narrowed to the forms it needs (issue #5208):
# a run id with --failed, --job <id> and --repo <owner/repo>. Anything else is
# refused before gh runs.
_RERUN_ALLOWED = (
    "Allowed: <run-id> with --failed, --job <id> and --repo <owner/repo>; other flags are refused."
)
_RERUN_RUN_ID = "<run-id>"


def _run_rerun_refusal(args: list[str]) -> str | None:
    """Why the user agent's ``run rerun`` *args* must not run, or ``None`` when they may.

    Only a ``<run-id>`` (digits), ``--failed``, ``--job <id>`` (digits) and
    ``--repo <owner/repo>`` are admitted, each value flag at most once, and a
    run id or a job id is required: a bare ``run rerun`` would prompt
    interactively. A missing value, a non-numeric id and any other flag are
    refused. ``--help`` is not gated and forwards to gh.
    """
    if any(arg in ("-h", "--help") for arg in args):
        return None
    seen: set[str] = set()
    i = 0
    while i < len(args):
        arg = args[i]
        i += 1
        if arg == "--failed":
            continue
        flag, sep, inline = arg.partition("=")
        if sep and flag in ("--job", "--repo"):
            name, value = flag, inline
        elif arg in ("--job", "-j", "--repo", "-R"):
            if i >= len(args):
                return f"{arg} needs a value. {_RERUN_ALLOWED}"
            name, value = arg, args[i]
            i += 1
        elif arg.startswith("-"):
            return f"{arg!r} is not allowed. {_RERUN_ALLOWED}"
        else:
            name, value = _RERUN_RUN_ID, arg
        canon = {"-j": "--job", "-R": "--repo"}.get(name, name)
        if canon in seen:
            return f"{canon} is given more than once. {_RERUN_ALLOWED}"
        seen.add(canon)
        if canon == "--repo":
            if not value or value.startswith("-"):
                return f"{canon} needs an <owner/repo> value. {_RERUN_ALLOWED}"
        elif not _JOB_ID_RE.fullmatch(value):
            return f"{name} takes a numeric id, not {value!r}. {_RERUN_ALLOWED}"
    if "--job" not in seen and _RERUN_RUN_ID not in seen:
        return f"A <run-id> or --job <id> is required. {_RERUN_ALLOWED}"
    return None


def _get_allowed() -> dict[str, set[str]]:
    if identity_mode.current_mode() == identity_mode.IdentityMode.AUDIT:
        return _ALLOWED_AUDIT
    return _ALLOWED


def _get_denied_pairs() -> dict[str, dict[str, str]]:
    merged: dict[str, dict[str, str]] = {}
    for top, subs in _DENIED_ALWAYS.items():
        merged.setdefault(top, {}).update(subs)
    extra = _DENIED_AGENT if identity_mode.is_agent() else _DENIED_HUMAN
    for top, subs in extra.items():
        merged.setdefault(top, {}).update(subs)
    return merged


def _api_is_get(argv: list[str]) -> bool:
    """Return True if a ``gh api`` invocation is a read-only GET.

    gh defaults to GET, flips to POST when fields are present, and
    honors an explicit ``-X``/``--method``.
    """
    method: str | None = None
    has_fields = False
    i = 1
    while i < len(argv):
        arg = argv[i]
        if arg in ("-X", "--method"):
            if i + 1 < len(argv):
                method = argv[i + 1].upper()
            i += 2
            continue
        if arg.startswith("--method="):
            method = arg.split("=", 1)[1].upper()
        elif arg in _API_WRITE_FLAGS or arg.startswith(("--field=", "--raw-field=")):
            has_fields = True
        i += 1
    if method is not None:
        return method == "GET"
    return not has_fields


def _parse_repo_slug(value: str) -> str | None:
    """``OWNER/REPO`` of a repository value (``-R``/``--repo``, ``repo view``).

    gh accepts ``OWNER/REPO``, ``HOST/OWNER/REPO``, and full URL forms.
    """
    for prefix in ("https://", "http://"):
        if value.startswith(prefix):
            value = value[len(prefix) :]
            break
    parts = [part for part in value.split("/") if part]
    if len(parts) >= 3:  # noqa: PLR2004 -- HOST/OWNER/REPO
        return f"{parts[1]}/{parts[2]}"
    if len(parts) == 2:  # noqa: PLR2004 -- OWNER/REPO
        return f"{parts[0]}/{parts[1]}"
    return None


def _parse_repo_owner(value: str) -> str | None:
    """Extract the owner from a repository value (``-R``/``--repo``, ``repo view``)."""
    slug = _parse_repo_slug(value)
    return slug.split("/", 1)[0] if slug is not None else None


# The `issue close` reasons that do not claim the task was done; any other
# close (gh's default reason is "completed") is gated for an operational task.
_NOT_DONE_REASONS = frozenset({"not planned", "duplicate"})
_ISSUE_NUMBER_RE = re.compile(r"#?([1-9][0-9]*)")
_ISSUE_URL_RE = re.compile(
    r"https?://[^/\s]+/([^/\s]+)/([^/\s]+)/issues/([1-9][0-9]*)/?(?:[?#]\S*)?"
)


def _operational_close_refusal(args: list[str]) -> str | None:
    """Why an agent's ``issue close`` *args* must not run, or ``None`` when they may.

    An operational task closes as completed only once a trusted comment on it
    records ``Outcome: SUCCESS`` (:func:`operational_close.refusal`), so a close
    sent in one batch with a result comment that failed is refused rather than
    closing the task with no result above it (#4997). A close as ``not
    planned`` or a duplicate claims no result and is not gated, and neither is
    ``--help``. A target this cannot resolve, or a read that cannot complete,
    refuses the close rather than letting it through unchecked.
    """
    if any(arg in ("-h", "--help") for arg in args):
        return None
    parsed = _parse_args(args, _VALUE_FLAGS[("issue", "close")])
    reason = "completed"
    for flag, value in parsed.flag_values:
        if flag in ("--reason", "-r"):
            reason = value.strip().lower()
    if any(flag == "--duplicate-of" for flag, _ in parsed.flag_values):
        reason = "duplicate"
    if reason in _NOT_DONE_REASONS:
        return None
    try:
        ref = _close_target(parsed)
        return operational_close.refusal(ref)
    except (
        subprocess.CalledProcessError,
        trust.TrustReadError,
        TrustedAuthorsNotConfiguredError,
        ValueError,
        github.NoInstallationError,
        github.AppAuthError,
    ) as exc:
        return (
            "vrg-gh could not check whether the issue is an operational task with a "
            f"recorded 'Outcome: SUCCESS', so it does not close it: {exc}"
        )


_DEVELOP = "develop"


def _update_branch_refusal(args: list[str]) -> str | None:
    """Why an agent's ``pr update-branch`` *args* must not run, or ``None`` when they may.

    Spec §5.4 of epic vergil-project/.github#1664: every new head of an open
    PR into ``develop`` is made through the one PR path, and a server-side
    update (merging the base in, or ``--rebase``) makes a new head outside
    it. So the PR's base is read first, with ``gh pr view`` on the same
    target and ``--repo`` and under the target owner's installation, and an
    update of a PR into ``develop`` is refused, naming the path. A PR into
    any other base is updated as before, and ``--help`` is not gated. The
    lookup fails closed: a target it cannot resolve, a read that fails, or
    a response with no base refuses the update.
    """
    if any(arg in ("-h", "--help") for arg in args):
        return None
    parsed = _parse_args(args, _VALUE_FLAGS[("pr", "update-branch")])
    owners = _target_owners(["pr", "update-branch", *args])
    unreadable = "vrg-gh could not read the PR's base, so it does not update its branch: "
    if len(parsed.positionals) > 1:
        return f"{unreadable}update-branch takes at most one PR number, URL or branch"
    if len(owners) > 1:
        return f"{unreadable}the command names more than one owner ({', '.join(owners)})"
    view = ["pr", "view", *parsed.positionals, "--json", "baseRefName"]
    if parsed.repo_values:
        view += ["--repo", parsed.repo_values[-1]]
    try:
        with github.target_org(owners[0] if owners else None):
            data = github.read_json(*view)
    except (
        subprocess.CalledProcessError,
        github.NoInstallationError,
        github.AppAuthError,
        gh_version.GhVersionError,
        ValueError,
        OSError,
    ) as exc:
        return f"{unreadable}{exc}"
    base = data.get("baseRefName") if isinstance(data, dict) else None
    if not isinstance(base, str) or not base:
        return f"{unreadable}gh pr view returned no base branch: {data!r}"
    if base != _DEVELOP:
        return None
    return (
        f"The PR is into {_DEVELOP}, and every new head of an open PR into {_DEVELOP} "
        "is made through the one PR path, never by GitHub updating the branch "
        "server-side (epic vergil-project/.github#1664). Bring the branch up to date "
        "locally (vrg-git fetch origin, then vrg-git rebase origin/develop) and push "
        "it with 'vrg-submit-pr --push'."
    )


_PR_EDIT_BODY_FLAGS = ("--body", "-b", "--body-file", "-F")
_PR_EDIT_INLINE_BODY_FLAGS = ("--body", "-b")


def _closing_line_refusal(args: list[str]) -> str | None:
    """Why a ``pr edit`` *args* must not run, or ``None`` when they may.

    Spec §5.2 of epic vergil-project/.github#1672: a PR's closing lines stay as
    checked. An edit that sets the body (``--body``, ``-b``, ``--body-file`` or
    ``-F``) of a PR into ``develop``, or that moves it into ``develop`` with
    ``--base``, is refused when the multiset of its Ref lines and
    closing-keyword references (:func:`linkage.closing_lines`) differs from the
    current body's. The guard applies to every identity. An edit on any other
    base, or one that leaves the body alone (a title-only edit), passes without
    a body read, and ``--help`` is not gated.

    The lookup fails closed, as the update-branch guard does: the target is
    read with ``gh pr view`` on the same target, ``--repo`` and owner
    installation, and a read that fails, a response with no base or body, a
    body that cannot be read, or a body given more than one way, refuses the
    edit. A new body read from stdin (``--body-file -``) on a develop PR is
    refused too, since vrg-gh cannot read it without consuming it.
    """
    if any(arg in ("-h", "--help") for arg in args):
        return None
    parsed = _parse_args(args, _VALUE_FLAGS[("pr", "edit")])
    body_sources = [(f, v) for f, v in parsed.flag_values if f in _PR_EDIT_BODY_FLAGS]
    requested_bases = [v for f, v in parsed.flag_values if f in ("--base", "-B")]
    if not body_sources and not requested_bases:
        return None
    owners = _target_owners(["pr", "edit", *args])
    unreadable = "vrg-gh could not read the PR's base and body, so it does not edit the body: "
    if len(parsed.positionals) > 1:
        return f"{unreadable}pr edit takes at most one PR number, URL or branch"
    if len(owners) > 1:
        return f"{unreadable}the command names more than one owner ({', '.join(owners)})"
    view = ["pr", "view", *parsed.positionals, "--json", "baseRefName,body"]
    if parsed.repo_values:
        view += ["--repo", parsed.repo_values[-1]]
    try:
        with github.target_org(owners[0] if owners else None):
            data = github.read_json(*view)
    except (
        subprocess.CalledProcessError,
        github.NoInstallationError,
        github.AppAuthError,
        gh_version.GhVersionError,
        ValueError,
        OSError,
    ) as exc:
        return f"{unreadable}{exc}"
    base = data.get("baseRefName") if isinstance(data, dict) else None
    if not isinstance(base, str) or not base:
        return f"{unreadable}gh pr view returned no base branch: {data!r}"
    if base != _DEVELOP and not (requested_bases and requested_bases[-1] == _DEVELOP):
        return None
    if not body_sources:
        return None
    current = data.get("body") if isinstance(data, dict) else None
    if not isinstance(current, str):
        return f"{unreadable}gh pr view returned no body: {data!r}"
    if len(body_sources) > 1:
        return f"{unreadable}the edit gives the body more than one way"
    flag, value = body_sources[0]
    if flag in _PR_EDIT_INLINE_BODY_FLAGS:
        new_body = value
    elif value == "-":
        return (
            f"The PR is into {_DEVELOP}, and its new body would come from stdin, which "
            "vrg-gh cannot read for the closing-line check. Pass the body with --body or "
            "a --body-file path."
        )
    else:
        try:
            new_body = Path(value).read_text(encoding="utf-8")
        except (OSError, ValueError) as exc:
            return (
                f"vrg-gh could not read the new body from {value!r}, so it does not "
                f"edit the body: {exc}"
            )
    before = linkage.closing_lines(current)
    after = linkage.closing_lines(new_body)
    if before == after:
        return None
    removed = sorted((before - after).elements())
    added = sorted((after - before).elements())
    changes = []
    if removed:
        changes.append(f"removes {', '.join(removed)}")
    if added:
        changes.append(f"adds {', '.join(added)}")
    return (
        f"The PR is into {_DEVELOP}, and its closing lines (Ref and Closes, and Fixes and "
        "Resolves) stay as checked (epic vergil-project/.github#1672): this edit "
        f"{' and '.join(changes)}. Keep the closing lines unchanged; the PR's linkage is "
        "set by 'vrg-submit-pr'."
    )


_RAW_SUBISSUE_FLAGS = ("--parent", "--add-sub-issue", "--remove-sub-issue")


def _raw_subissue_flag(args: list[str]) -> str | None:
    """Return the first raw sub-issue flag of an ``issue edit``'s *args*, or ``None``.

    The epic chain owns every sub-issue write (spec §4.2 of epic
    vergil-project/.github#1609), so ``--parent``, ``--add-sub-issue`` and
    ``--remove-sub-issue`` are refused for every identity, in the
    separate-value and ``=`` forms alike. The args are parsed as gh parses
    them (:func:`_parse_args`), so a value-taking flag's value is never read
    as a flag, and a ``--`` taken as such a value (``--title -- --parent 7``)
    does not end the flags.
    """
    parsed = _parse_args(args, _VALUE_FLAGS[("issue", "edit")])
    for flag, _value in parsed.flag_values:
        if flag in _RAW_SUBISSUE_FLAGS:
            return flag
    return None


def _transfer_refusal(args: list[str]) -> str | None:
    """Why an ``issue transfer`` of *args* must not run, or ``None`` when it may.

    A grouped task stays where its group is (spec §5.1), so a transfer of a task in a live
    release group is refused, and so is a read of its group that fails. A target this
    cannot resolve refuses the transfer too, rather than letting it through unchecked
    (#5344). ``--help`` is not gated.
    """
    if any(arg in ("-h", "--help") for arg in args):
        return None
    parsed = _parse_args(args, _VALUE_FLAGS[("issue", "transfer")])
    try:
        ref = _transfer_target(parsed)
        return guard.refusal(ref, doing="transfer")
    except (
        subprocess.CalledProcessError,
        trust.TrustReadError,
        TrustedAuthorsNotConfiguredError,
        ValueError,
        github.NoInstallationError,
        github.AppAuthError,
    ) as exc:
        return (
            "vrg-gh could not check whether the issue is in a release group, so it does not "
            f"transfer it: {exc}"
        )


def _transfer_target(parsed: _ParsedArgs) -> epics.IssueRef:
    """The issue an ``issue transfer`` names: its first positional, then the destination."""
    if len(parsed.positionals) != 2:  # noqa: PLR2004
        msg = "issue transfer takes an issue number or URL and a destination repo"
        raise ValueError(msg)
    return _issue_ref(parsed, parsed.positionals[0], "issue transfer")


def _close_target(parsed: _ParsedArgs) -> epics.IssueRef:
    """The issue an ``issue close`` names: a URL, or a number in ``--repo`` or the cwd repo."""
    if len(parsed.positionals) != 1:
        msg = "issue close takes exactly one issue number or URL"
        raise ValueError(msg)
    return _issue_ref(parsed, parsed.positionals[0], "issue close")


def _issue_ref(parsed: _ParsedArgs, target: str, command: str) -> epics.IssueRef:
    """The issue *target* names for *command*: a URL, or a number in ``--repo`` or the cwd repo."""
    url = _ISSUE_URL_RE.fullmatch(target)
    if url is not None:
        return epics.IssueRef(owner=url[1], repo=url[2], number=int(url[3]))
    number = _ISSUE_NUMBER_RE.fullmatch(target)
    if number is None:
        msg = f"the {command} target is not an issue number or URL"
        raise ValueError(msg)
    if parsed.repo_values:
        slug = _parse_repo_slug(parsed.repo_values[-1])
        if slug is None:
            msg = f"the {command} --repo value is not OWNER/REPO"
            raise ValueError(msg)
    else:
        slug = github.current_repo()
    owner, repo = slug.split("/", 1)
    return epics.IssueRef(owner=owner, repo=repo, number=int(number[1]))


@dataclass
class _ParsedArgs:
    """The parts of a wrapped argv that can name a target owner, and every flag's value."""

    repo_values: list[str] = field(default_factory=list)
    owner_values: list[str] = field(default_factory=list)
    positionals: list[str] = field(default_factory=list)
    # Every value-taking flag's value, as (flag, value), in argv order.
    flag_values: list[tuple[str, str]] = field(default_factory=list)


def _parse_args(
    args: list[str],
    value_flags: frozenset[str],
    owner_flags: frozenset[str] = frozenset({"--owner"}),
) -> _ParsedArgs:
    """Split *args* into ``-R``/``--repo`` values, owner values and positionals.

    *value_flags* names the flags (long ``--x`` and short ``-x``) that take a
    value, so a flag's value is never mistaken for a positional. *owner_flags*
    names the flags whose value is an owner (``--owner`` by default; a
    command's ``--org``/``-o`` where it names one). ``-R``/``--repo`` and the
    owner flags always take a value. A flag not in the table is
    treated as boolean: that errs toward reading a token as a positional, so
    an owner it names is found rather than skipped. Handles separate-value
    (``-R x``), equals (``--repo=x``, ``-R=x``), glued-shorthand (``-Rx``) and
    clustered-shorthand (``-wR x``) forms, and ``--`` ending the flags.
    """
    value_flags = value_flags | {"-R", "--repo"} | owner_flags
    parsed = _ParsedArgs()

    def record(flag: str, value: str) -> None:
        parsed.flag_values.append((flag, value))
        if flag in ("-R", "--repo"):
            parsed.repo_values.append(value)
        elif flag in owner_flags:
            parsed.owner_values.append(value)

    i = 0
    while i < len(args):
        arg = args[i]
        i += 1
        if arg == "--":
            parsed.positionals.extend(args[i:])
            break
        if arg.startswith("--"):
            name, sep, value = arg.partition("=")
            if sep:
                record(name, value)
            elif name in value_flags and i < len(args):
                record(name, args[i])
                i += 1
            continue
        if arg.startswith("-") and len(arg) > 1:
            for pos, letter in enumerate(arg[1:], start=2):
                short = f"-{letter}"
                if short not in value_flags:
                    continue
                rest = arg[pos:].removeprefix("=")
                if rest:
                    record(short, rest)
                elif i < len(args):
                    record(short, args[i])
                    i += 1
                break
            continue
        parsed.positionals.append(arg)
    return parsed


def _flags(*names: str) -> frozenset[str]:
    return frozenset(names)


# The value-taking flags of every command whose positionals can name an owner,
# as `gh <command> --help` lists them (gh 2.8x). `-R`/`--repo` and `--owner`
# are added for every command by _parse_args.
_OUTPUT_FLAGS = ("--jq", "-q", "--json", "--template", "-t")
_SEARCH_COMMON = (*_OUTPUT_FLAGS, "--limit", "-L", "--match", "--order", "--sort", "--visibility")
_VALUE_FLAGS: dict[tuple[str, str], frozenset[str]] = {
    ("issue", "view"): _flags(*_OUTPUT_FLAGS),
    ("issue", "close"): _flags("--comment", "-c", "--duplicate-of", "--reason", "-r"),
    ("issue", "reopen"): _flags("--comment", "-c"),
    ("issue", "edit"): _flags(
        "--add-assignee",
        "--add-blocked-by",
        "--add-blocking",
        "--add-label",
        "--add-project",
        "--add-sub-issue",
        "--attach",
        "--body",
        "-b",
        "--body-file",
        "-F",
        "--milestone",
        "-m",
        "--parent",
        "--remove-assignee",
        "--remove-blocked-by",
        "--remove-blocking",
        "--remove-label",
        "--remove-project",
        "--remove-sub-issue",
        "--title",
        "-t",
        "--type",
    ),
    ("issue", "comment"): _flags("--attach", "--body", "-b", "--body-file", "-F"),
    ("issue", "transfer"): _flags(),
    ("pr", "view"): _flags(*_OUTPUT_FLAGS),
    ("pr", "checks"): _flags(*_OUTPUT_FLAGS, "--interval", "-i"),
    ("pr", "diff"): _flags("--color", "--exclude", "-e"),
    ("pr", "comment"): _flags("--attach", "--body", "-b", "--body-file", "-F"),
    ("pr", "edit"): _flags(
        "--add-assignee",
        "--add-label",
        "--add-project",
        "--add-reviewer",
        "--base",
        "-B",
        "--body",
        "-b",
        "--body-file",
        "-F",
        "--milestone",
        "-m",
        "--remove-assignee",
        "--remove-label",
        "--remove-project",
        "--remove-reviewer",
        "--title",
        "-t",
    ),
    ("pr", "review"): _flags("--body", "-b", "--body-file", "-F"),
    ("pr", "merge"): _flags(
        "--author-email",
        "-A",
        "--body",
        "-b",
        "--body-file",
        "-F",
        "--match-head-commit",
        "--subject",
        "-t",
    ),
    ("pr", "update-branch"): _flags(),
    ("release", "download"): _flags(
        "--archive", "-A", "--dir", "-D", "--output", "-O", "--pattern", "-p"
    ),
    ("variable", "list"): _flags(*_OUTPUT_FLAGS, "--env", "-e"),
    ("variable", "get"): _flags(*_OUTPUT_FLAGS, "--env", "-e"),
    ("repo", "view"): _flags(*_OUTPUT_FLAGS, "--branch", "-b"),
    ("repo", "list"): _flags(
        *_OUTPUT_FLAGS, "--language", "-l", "--limit", "-L", "--topic", "--visibility"
    ),
    ("search", "code"): _flags(
        *_OUTPUT_FLAGS,
        "--extension",
        "--filename",
        "--language",
        "--limit",
        "-L",
        "--match",
        "--size",
    ),
    ("search", "commits"): _flags(
        *_SEARCH_COMMON,
        "--author",
        "--author-date",
        "--author-email",
        "--author-name",
        "--committer",
        "--committer-date",
        "--committer-email",
        "--committer-name",
        "--hash",
        "--parent",
        "--tree",
    ),
    ("search", "issues"): _flags(
        *_SEARCH_COMMON,
        "--app",
        "--assignee",
        "--author",
        "--closed",
        "--commenter",
        "--comments",
        "--created",
        "--interactions",
        "--involves",
        "--label",
        "--language",
        "--mentions",
        "--milestone",
        "--project",
        "--reactions",
        "--search-type",
        "--state",
        "--team-mentions",
        "--updated",
    ),
    ("search", "prs"): _flags(
        *_SEARCH_COMMON,
        "--app",
        "--assignee",
        "--author",
        "--base",
        "-B",
        "--checks",
        "--closed",
        "--commenter",
        "--comments",
        "--created",
        "--head",
        "-H",
        "--interactions",
        "--involves",
        "--label",
        "--language",
        "--mentions",
        "--merged-at",
        "--milestone",
        "--project",
        "--reactions",
        "--review",
        "--review-requested",
        "--reviewed-by",
        "--state",
        "--team-mentions",
        "--updated",
    ),
    ("search", "repos"): _flags(
        *_SEARCH_COMMON,
        "--created",
        "--followers",
        "--forks",
        "--good-first-issues",
        "--help-wanted-issues",
        "--include-forks",
        "--language",
        "--license",
        "--number-topics",
        "--size",
        "--stars",
        "--topic",
        "--updated",
    ),
}
# The flags whose value is an owner, per command, where they are not just
# `--owner`. `gh variable list|get --org/-o <org>` reads an organization's
# variables, so the token must come from that org's installation (#5001).
_OWNER_FLAGS: dict[str, frozenset[str]] = {
    "variable": _flags("--org", "-o"),
}
_API_VALUE_FLAGS = _flags(
    "--method",
    "-X",
    "--header",
    "-H",
    "--field",
    "-F",
    "--raw-field",
    "-f",
    "--input",
    "--jq",
    "-q",
    "--template",
    "-t",
    "--cache",
    "--preview",
    "-p",
    "--hostname",
)

# An issue or PR URL: http(s)://<host>/<owner>/<repo>[/...].
_URL_OWNER_RE = re.compile(r"https?://[^/\s]+/([^/\s]+)/[^/\s]+(?:/.*)?")
# A search qualifier naming an owner: repo:<owner>/<repo>, org:<owner>, user:<owner>.
_QUALIFIER_RE = re.compile(r"(repo|org|user):\"?([^\s\"]+)\"?")
# An API endpoint scoped to one owner: [/]repos/<owner>/..., [/]orgs/<owner>, [/]users/<owner>.
_API_OWNER_RE = re.compile(r"/?(?:repos|orgs|users)/([^/?\s]+)")
# A full-URL API endpoint's scheme and host, and a GHES /api/v3 prefix: gh
# uses an endpoint holding "://" as-is, so its path is what names the owner.
_API_URL_PREFIX_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^/]*(?:/api/v3)?")


def _api_endpoint(argv: list[str]) -> str:
    """The path of a ``gh api`` call's endpoint, a full URL reduced to its path."""
    parsed = _parse_args(argv[1:], _API_VALUE_FLAGS)
    endpoint = parsed.positionals[0] if parsed.positionals else ""
    prefix = _API_URL_PREFIX_RE.match(endpoint)
    return endpoint[prefix.end() :] if prefix else endpoint


def _is_graphql(argv: list[str]) -> bool:
    """True for a ``gh api graphql`` call, by name or by URL."""
    return argv[0] == "api" and _api_endpoint(argv).strip("/") in ("graphql", "api/graphql")


def _owner_if_valid(owner: str | None) -> str | None:
    """*owner* when it is a GitHub owner name; a ``{owner}`` placeholder or junk is ``None``."""
    if owner is not None and _OWNER_RE.fullmatch(owner):
        return owner
    return None


def _positional_owners(top: str, sub: str, positionals: list[str]) -> list[str | None]:
    """The owners the command's positional arguments name, per gh's grammar for it."""
    if top == "repo" and sub == "view":
        return [_parse_repo_owner(positionals[0])] if positionals else []
    if top == "repo" and sub == "list":
        return [_owner_if_valid(positionals[0])] if positionals else []
    if top in ("issue", "pr"):
        # A number or branch names no owner; a branch may contain '/', so only
        # a full URL is read, never a bare OWNER/REPO.
        owners: list[str | None] = []
        for value in positionals:
            match = _URL_OWNER_RE.fullmatch(value)
            owners.append(match.group(1) if match else None)
        if top == "issue" and sub == "transfer" and len(positionals) >= 2:  # noqa: PLR2004
            owners[1] = _parse_repo_owner(positionals[1])
        return owners
    if top == "search":
        owners = []
        for word in " ".join(positionals).split():
            # Grouping parentheses may hug a qualifier: (org:a OR org:b).
            match = _QUALIFIER_RE.fullmatch(word.strip("()"))
            if match:
                kind, value = match.groups()
                owners.append(_parse_repo_owner(value) if kind == "repo" else value)
        checked: list[str | None] = owners
        return checked
    return []


def _target_owners(argv: list[str]) -> list[str]:
    """Every distinct owner the wrapped *argv* names, in the order first named.

    Owners are compared case-insensitively, as GitHub does; the first spelling
    is kept. Sources: ``-R``/``--repo``, ``--owner``, and the command's
    positional target (a ``repo view``/``repo list`` owner, an issue or PR
    URL, an ``issue transfer`` destination, a ``repo:``/``org:``/``user:``
    search qualifier, or an ``api`` endpoint's ``repos|orgs|users/<owner>``,
    given as a path or a full URL).
    """
    if argv[0] == "api":
        parsed = _parse_args(argv[1:], _API_VALUE_FLAGS)
        match = _API_OWNER_RE.match(_api_endpoint(argv))
        candidates: list[str | None] = [match.group(1) if match else None]
    else:
        top, sub = argv[0], argv[1]
        parsed = _parse_args(
            argv[2:],
            _VALUE_FLAGS.get((top, sub), _flags()),
            _OWNER_FLAGS.get(top, _flags("--owner")),
        )
        candidates = _positional_owners(top, sub, parsed.positionals)
        if top != "search" and parsed.repo_values:
            # Outside search, -R/--repo takes one value and the last one wins.
            parsed.repo_values = parsed.repo_values[-1:]
    candidates += [_parse_repo_owner(value) for value in parsed.repo_values]
    candidates += parsed.owner_values

    owners: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        owner = _owner_if_valid(candidate)
        if owner is not None and owner.lower() not in seen:
            seen.add(owner.lower())
            owners.append(owner)
    return owners


def _exec_gh(argv: list[str]) -> int:
    """Inject the installation token and execute ``gh`` with retry.

    The App installation is selected by the owner the command targets, in
    whatever form it names it (see :func:`_target_owners`), and falls back to
    cwd remote detection only when the command names no owner. A targeted
    owner with no installation fails loudly: a token minted for a different
    installation cannot write to that owner's repos or use the permissions
    granted there (#1413, #4762). In App mode, a command that names more than
    one owner is refused, since no single installation token acts for them all,
    and so is ``api graphql``, which names its owner inside the query.
    """
    if _is_graphql(argv) and github.is_app_mode():
        print(
            "vrg-gh: api graphql is refused in GitHub App mode: a GraphQL call names "
            "its target owner inside the query, where vrg-gh cannot read it, so the "
            "token would silently come from the working directory's org. Use a REST "
            "endpoint (repos/<owner>/..., orgs/<owner>/...) or a gh subcommand instead.",
            file=sys.stderr,
        )
        return 1
    owners = _target_owners(argv)
    if len(owners) > 1 and github.is_app_mode():
        print(
            f"vrg-gh: this command targets more than one owner ({', '.join(owners)}); "
            "one GitHub App installation token cannot act for all of them, so "
            "writes to the others would fail. Run it once per owner.",
            file=sys.stderr,
        )
        return 1
    return _run_gh(argv, owners[0] if owners else None)


def _parse_job_log_args(args: list[str]) -> tuple[str, str, str] | str:
    """Parse and validate ``run job-log``'s arguments.

    Returns ``(owner, repo, job_id)``, or an error message. Only
    ``--repo``/``-R`` and ``--job`` are accepted, each exactly once, in
    separate-value or ``=`` form. Anything else is refused rather than
    forwarded: no argument is passed through to gh.
    """
    names = {"--repo": "repo", "-R": "repo", "--job": "job"}
    values: dict[str, str] = {}
    i = 0
    while i < len(args):
        arg = args[i]
        flag, sep, value = arg.partition("=")
        if flag not in names:
            return f"unexpected argument {arg!r}."
        if not sep:
            if i + 1 >= len(args):
                return f"{flag} requires a value."
            value = args[i + 1]
            i += 1
        key = names[flag]
        if key in values:
            return f"--{key} was given more than once."
        values[key] = value
        i += 1
    missing = [f"--{key}" for key in ("repo", "job") if key not in values]
    if missing:
        return f"missing {' and '.join(missing)}."
    owner, sep, repo = values["repo"].partition("/")
    if not (
        sep and _OWNER_RE.fullmatch(owner) and _REPO_RE.fullmatch(repo) and repo not in (".", "..")
    ):
        return f"--repo must be <owner>/<repo>, got {values['repo']!r}."
    if not _JOB_ID_RE.fullmatch(values["job"]):
        return f"--job must be a numeric job ID, got {values['job']!r}."
    return owner, repo, values["job"]


def _job_log(args: list[str]) -> int:
    """Print one Actions job's log from the read-only per-job log endpoint."""
    if any(arg in ("-h", "--help") for arg in args):
        print(
            f"{_JOB_LOG_USAGE}\n"
            "\n"
            "Print the log of one GitHub Actions job, by its numeric job ID, from\n"
            "the read-only per-job log endpoint. Unlike 'run view --job <id> --log',\n"
            "it does not download the whole run's log archive. Terminal escape\n"
            "sequences and other control characters are stripped. Available to every\n"
            "identity."
        )
        return 0
    parsed = _parse_job_log_args(args)
    if isinstance(parsed, str):
        print(f"vrg-gh: run job-log: {parsed}\n{_JOB_LOG_USAGE}", file=sys.stderr)
        return 2
    owner, repo, job_id = parsed
    endpoint = f"repos/{owner}/{repo}/actions/jobs/{job_id}/logs"
    # Job logs routinely carry ANSI color codes, which gh refuses to print
    # unless told to. The wrapper accepts them from gh and strips every
    # terminal control sequence itself, so none reaches the terminal.
    return _run_gh(
        ["api", "--method", "GET", "--allow-escape-sequences", endpoint],
        owner,
        clean=_strip_terminal_controls,
    )


def _strip_terminal_controls(text: str) -> str:
    """Remove terminal escape sequences and other control characters from *text*.

    Keeps tab and newline; a carriage return is dropped, so CRLF becomes LF.
    """
    return _CONTROL_CHAR_RE.sub("", _ESCAPE_SEQUENCE_RE.sub("", text))


def _unchanged(text: str) -> str:
    return text


def _run_gh(argv: list[str], owner: str | None, *, clean: Callable[[str], str] = _unchanged) -> int:
    """Execute ``gh`` with *owner*'s installation token (cwd detection when None).

    *clean* is applied to gh's output before it is replayed. gh must be at
    least :data:`gh_version.MIN_GH_VERSION`, checked before any token is
    minted: an older gh is refused here with the version it needs, never
    left to fail with its own unknown-flag error (#4613).

    The forge-clone refusal (#5931, #5975) runs first, before the gh version
    check and before any token is minted: this path runs gh directly, not
    through ``_gh_env``, so it must refuse on its own in a forge clone.
    """
    github.refuse_in_forge_clone()
    try:
        gh_version.require_minimum()
    except gh_version.GhVersionError as exc:
        print(f"vrg-gh: {exc}", file=sys.stderr)
        return 1
    try:
        token = github.get_installation_token(org=owner, require_installation=owner is not None)
    except github.NoInstallationError as exc:
        known = ", ".join(exc.known) if exc.known else "none"
        print(
            f"vrg-gh: the GitHub App has no installation for owner "
            f"'{exc.org}' (the command's target). Known installations: {known}.",
            file=sys.stderr,
        )
        return 1
    except github.AppAuthError as exc:
        print(f"vrg-gh: {github.app_auth_message(exc)}", file=sys.stderr)
        return 1
    env: dict[str, str] | None = None
    if token is not None:
        env = {**os.environ, "GH_TOKEN": token}
    try:
        result = retry.run_with_retry(
            ["gh", *argv],  # noqa: S607
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )
    except subprocess.CalledProcessError as exc:
        if exc.stdout:
            sys.stdout.write(clean(exc.stdout))
        if exc.stderr:
            sys.stderr.write(clean(exc.stderr))
        return exc.returncode
    if result.stdout:
        sys.stdout.write(clean(result.stdout))
    if result.stderr:
        sys.stderr.write(clean(result.stderr))
    return 0


def _print_help() -> None:
    """Print vrg-gh's own help — what the wrapper enforces before forwarding."""
    allowed = ", ".join(
        f"{top} ({'/'.join(sorted(subs))})" for top, subs in sorted(_ALLOWED.items())
    )
    print(
        "usage: vrg-gh <subcommand> <action> [args...]\n"
        "\n"
        "A safe, identity-aware gh wrapper for agent sessions: it forwards to gh\n"
        "only after enforcing policy, injecting the GitHub App installation token\n"
        "for the target owner.\n"
        "\n"
        "What it enforces:\n"
        f"  - Allowed (human/user): {allowed}.\n"
        "    The audit identity is narrower (pr read/review actions, workflow\n"
        "    list/view, cache list); agents are barred from pr create/edit/merge.\n"
        "  - Denied outright: gh auth, issue create, pr close, repo\n"
        "    edit/create/delete, workflow run.\n"
        "  - gh api is gated by identity: human full, audit read-only GET, user\n"
        "    denied.\n"
        "  - An agent's issue close of an operational task as completed is\n"
        "    refused until a trusted comment on it records 'Outcome: SUCCESS'.\n"
        "  - issue edit's raw sub-issue flags (--parent, --add-sub-issue,\n"
        "    --remove-sub-issue) are refused: use vrg-epic-link or vrg-epic-move.\n"
        "  - An agent's pr update-branch (with or without --rebase) of a PR into\n"
        "    develop is refused: update the branch locally and push it with\n"
        "    'vrg-submit-pr --push'.\n"
        "  - pr edit that sets the body of a PR into develop (or moves it there\n"
        "    with --base) is refused, for every identity, when it adds, removes or\n"
        "    changes a Ref or closing line (Closes, Fixes, Resolves).\n"
        "  - run job-log --repo <owner>/<repo> --job <id> prints one Actions\n"
        "    job's log from the read-only per-job log endpoint, for every identity.\n"
        "\n"
        "Identity mode is resolved via vrg-whoami. Per-subcommand gh help still\n"
        "forwards, e.g. 'vrg-gh pr view --help'."
    )


if __name__ == "__main__":
    sys.exit(main())
