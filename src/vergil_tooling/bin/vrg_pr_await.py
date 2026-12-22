"""Block until a pull request merges, or cannot merge, and print the outcome as JSON.

``vrg-pr-await <PR>`` waits for a PR submitted with auto-merge on (epic
vergil-project/.github#1218) to merge. It is what ``pr-repair`` waits on after a fix. The
judging lives in :mod:`vergil_tooling.lib.pr_await`; this command maps its
outcome to an exit status, so no caller has to look the PR up again to tell a
merge from a failure:

- **0, merged.** The PR merged, during the wait or before it started.
- **1, cannot merge.** The PR cannot merge as it stands. The JSON's
  ``reason`` names why: ``check_failed`` (``failed_checks`` names the
  required checks), ``check_cancelled`` (a required check was cancelled
  and no newer run replaced it; ``failed_checks`` names it), ``conflict``
  (GitHub reported it at the same head for two minutes, the settle rule
  ``vrg-finalize-pr`` applies), ``refused`` (the PR was unarmed with no
  release lock held, and the one PR path refused to re-arm it; ``detail``
  names the path's reason), ``closed``, ``orphaned_check``
  (``orphaned_checks`` names them) or ``timed_out``
  (``$VRG_FINALIZE_DEADLINE`` passed with the PR still pending). The same
  reason is printed on stderr. The agent running pr-repair deals with it.
- **2, any other error.** Bad arguments, a malformed ``$VRG_FINALIZE_DEADLINE``
  or ``$VRG_ORPHAN_GRACE`` (checked before any waiting), a GitHub API or
  permission failure, a PR state that cannot be read, a release lock read,
  re-arm or reclaim that failed: a message on stderr and nothing on stdout.
  Exit 1 never means anything but "cannot merge".
- **6, held by release** (``EXIT_HELD_BY_RELEASE``, shared with
  ``vrg-finalize-pr``; epic vergil-project/.github#1664, spec §5.5). The
  deadline passed while the release lock held the PR. ``reason`` is
  ``held_by_release`` and ``detail`` names the release, its version, its
  stage and its health. This is not a failure: run the same wait again.

On a forge clone (epic vergil-project/.github#2172, spec 7.11) the PR is a
forge PR: a forge PR URL, or a bare number in this clone's repo. A GitHub URL
on a GitHub clone keeps the path above, and a forge URL always takes the forge
branch. The forge branch never reads GitHub or the release lock. It waits with
the forge's own poll until the PR merges, is closed or the deadline passes, and
prints the same JSON keys, with ``merge_state_status`` null and the two lists
empty. Exit 0 is a merge, exit 1 a closed PR (``reason`` ``closed``) or a
deadline with the PR still open (``timed_out``: the human has not merged it),
and exit 2 any forge read, credential or configuration failure. Exit 6 is
never used on a forge: no release lock holds a forge PR.

Under the release lock the wait waits (``lib/release_lock/watch.py``): a
PR a release holds is reported as held on stderr, never as auto-merge off.
With no lock held, the wait re-arms its own unarmed PR through the one PR
path, the one way it turns auto-merge on; it never turns auto-merge off,
and never takes or breaks a lock, though it reclaims a stale one.

On 0, 1 and 6 it prints one JSON object: ``pr``, ``outcome`` (``merged``,
``cannot_merge`` or ``held_by_release``), ``reason`` (``null`` when
merged), ``detail``, ``head_sha``, ``merge_commit`` (``null`` unless
merged), ``merge_state_status``, ``failed_checks`` and ``orphaned_checks``.

A new review or a new commit does not end the wait. The ``--since-sha`` and
``--since-reviews`` baselines of the old settle-and-return contract are
removed: passing either is an error (exit 2) that says so.

When the PR is given as a URL, every GitHub call is scoped to the URL's owner
(``github.target_org``) so the App installation token is minted for the PR's
org regardless of the cwd -- e.g. under a Monitor whose cwd is not a git repo,
where cwd org detection finds nothing and no token is injected (#3055). A bare
PR number keeps the cwd-based resolution, matching how ``gh`` resolves it.

A permission failure (HTTP 403 / "Resource not accessible by integration" --
typically on the checks/statusCheckRollup or Actions reads) is named as a
GitHub App permissions problem for the PR's repo, pointing at the **Checks**,
**Commit statuses** and **Actions** repository permissions (#2862, #3215).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import traceback

from vergil_tooling.lib import finalize_watch, forge_pr_flow, github, pr_await
from vergil_tooling.lib.cli import cli_main
from vergil_tooling.lib.forgejo import pulls
from vergil_tooling.lib.release_lock.watch import LockWatch

#: Exit statuses: merged, cannot merge, any other error, held by release.
EXIT_MERGED = 0
EXIT_CANNOT_MERGE = 1
EXIT_ERROR = 2
EXIT_HELD_BY_RELEASE = finalize_watch.EXIT_HELD_BY_RELEASE

_EPILOG = f"""\
exit status:
  {EXIT_MERGED}  merged
  {EXIT_CANNOT_MERGE}  cannot merge as it stands: check_failed, check_cancelled, conflict,
     refused (the one PR path refused to re-arm it), closed, orphaned_check
     or timed_out
  {EXIT_ERROR}  any other error
  {EXIT_HELD_BY_RELEASE}  held by release: the deadline passed while the release lock held
     the PR; run the same wait again

on a forge clone the PR is a forge PR (a forge URL, or a number in this repo):
  it waits for the human to merge it, with no release lock. Exit 1 is closed
  (reason closed) or still open at the deadline (reason timed_out); a forge
  read or credential failure is exit 2. Exit 6 is never used there.
"""

_BARE_NUMBER = re.compile(r"[0-9]+")

_PR_URL_OWNER_RE = re.compile(r"github\.com/([^/]+)/[^/]+/pull/\d+")
_PR_URL_REPO_RE = re.compile(r"github\.com/([^/]+/[^/]+)/pull/\d+")

# Lowercased substrings of gh's output that mark an API permission failure.
# The GraphQL checks read reports only the "not accessible" text; the REST
# Actions read reports "HTTP 403" alongside it.
_PERMISSION_SIGNATURES = ("resource not accessible by integration", "http 403")

_REMOVED_FLAGS = ("--since-sha", "--since-reviews")


@cli_main
def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if on_forge_branch(args.pr):
        return forge_wait(args.pr)
    try:
        # Mint the App token for the PR's owner, not the cwd org (#3055).
        with github.target_org(pr_owner(args.pr)):
            result = pr_await.wait_for_merge(args.pr, lock=LockWatch())
    except github.AppAuthError as exc:
        print(f"vrg-pr-await: {github.app_auth_message(exc)}", file=sys.stderr)
        return EXIT_ERROR
    except github.NoInstallationError as exc:
        print(f"vrg-pr-await: {github.no_installation_message(exc)}", file=sys.stderr)
        return EXIT_ERROR
    except github.GitHubAPIError as exc:
        print(api_error_message(args.pr, exc), file=sys.stderr)
        return EXIT_ERROR
    except finalize_watch.FinalizeWatchError as exc:
        # The PR read wraps gh's failure; a missing token or a 403 keeps its guidance.
        cause = exc.__cause__
        if isinstance(cause, github.GitHubAPIError):
            print(api_error_message(args.pr, cause), file=sys.stderr)
        print(f"vrg-pr-await: {exc}", file=sys.stderr)
        return EXIT_ERROR
    except (pr_await.PrAwaitError, ValueError) as exc:
        print(f"vrg-pr-await: {exc}", file=sys.stderr)
        return EXIT_ERROR
    except Exception:  # noqa: BLE001 -- exit 1 is reserved for "cannot merge"
        # Python exits 1 on an uncaught exception, which a caller would read as
        # "cannot merge". Print the whole traceback and exit 2 instead.
        print("vrg-pr-await: unexpected error:", file=sys.stderr)
        traceback.print_exc()
        return EXIT_ERROR
    print(json.dumps(result.to_output(), indent=2))
    if result.merged:
        return EXIT_MERGED
    if result.held:
        print(
            f"vrg-pr-await: {result.pr} held by release ({result.reason}): {result.detail}",
            file=sys.stderr,
        )
        return EXIT_HELD_BY_RELEASE
    print(
        f"vrg-pr-await: {result.pr} cannot merge ({result.reason}): {result.detail}",
        file=sys.stderr,
    )
    return EXIT_CANNOT_MERGE


def on_forge_branch(pr: str) -> bool:
    """Whether *pr* takes the forge branch: a forge PR URL, or a bare number on a forge clone.

    A GitHub URL is never the forge branch, on a GitHub clone or a forge one.
    """
    if forge_pr_flow.parse_pr_url(pr) is not None:
        return True
    return _BARE_NUMBER.fullmatch(pr) is not None and forge_pr_flow.on_forge()


def forge_wait(pr: str) -> int:
    """Wait for the forge PR *pr* to merge, close or reach the deadline; print its outcome.

    The deadline is read before the first forge read, so a malformed
    ``$VRG_FINALIZE_DEADLINE`` exits 2 with no wait. Nothing here reads GitHub:
    the human merges the PR on the forge.
    """
    try:
        parsed = forge_pr_flow.parse_pr_url(pr)
        repo, number = parsed if parsed is not None else (forge_pr_flow.current_repo(), int(pr))
        deadline = finalize_watch.deadline_secs()
        client = forge_pr_flow.forge_client()
        url = pulls.pull_url(client, repo, number)
        try:
            pull = pulls.wait_for_merge(
                client,
                repo,
                number,
                timeout=deadline,
                interval=forge_pr_flow.FORGE_POLL_SECS,
            )
        except pulls.PullAwaitTimeout as exc:
            detail = (
                f"still open at the {deadline}s deadline ({finalize_watch.DEADLINE_ENV}); "
                "the human has not merged it"
            )
            return _forge_outcome(url, exc.pull, reason="timed_out", detail=detail)
        if pull.status != "merged":
            return _forge_outcome(
                url, pull, reason="closed", detail="the PR was closed without merging"
            )
        if pull.merge_sha is None:
            msg = f"{url}: the forge reports the PR merged but names no merge commit"
            raise forge_pr_flow.ForgeFlowError(msg)
        return _forge_outcome(url, pull, reason=None, detail="")
    except (*forge_pr_flow.FORGE_READ_ERRORS, ValueError) as exc:
        print(f"vrg-pr-await: {exc}", file=sys.stderr)
        return EXIT_ERROR


def _forge_outcome(
    url: str, pull: pulls.Pull, *, reason: str | None, detail: str
) -> int:
    """Print the forge PR's JSON outcome, the GitHub path's keys, and return its exit status."""
    merged = reason is None
    payload: dict[str, object] = {
        "pr": url,
        "outcome": "merged" if merged else "cannot_merge",
        "reason": reason,
        "detail": detail,
        "head_sha": pull.head_sha,
        "merge_commit": pull.merge_sha if merged else None,
        "merge_state_status": None,
        "failed_checks": [],
        "orphaned_checks": [],
    }
    print(json.dumps(payload, indent=2))
    if merged:
        return EXIT_MERGED
    print(f"vrg-pr-await: {url} cannot merge ({reason}): {detail}", file=sys.stderr)
    return EXIT_CANNOT_MERGE


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse command-line arguments; a removed flag is an error (exit 2)."""
    parser = argparse.ArgumentParser(
        description=(
            "Block until a PR merges (exit 0) or cannot merge (exit 1, with the "
            "reason); any other error exits 2, and a PR the release lock still holds "
            "at the deadline exits 6."
        ),
        epilog=_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("pr", help="PR URL or number")
    for flag in _REMOVED_FLAGS:
        parser.add_argument(flag, default=None, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    for flag in _REMOVED_FLAGS:
        if getattr(args, flag.removeprefix("--").replace("-", "_")) is not None:
            parser.error(
                f"{flag} was removed: vrg-pr-await now waits for the PR to merge, "
                "and a new commit or review no longer ends the wait"
            )
    return args


def pr_owner(pr: str) -> str | None:
    """The owner of *pr* when it is a PR URL, else ``None`` (cwd resolution)."""
    match = _PR_URL_OWNER_RE.search(pr)
    checked: str | None = match.group(1) if match else None
    return checked


def pr_repo(pr: str) -> str | None:
    """The ``owner/repo`` of *pr* when it is a PR URL, else ``None``."""
    match = _PR_URL_REPO_RE.search(pr)
    checked: str | None = match.group(1) if match else None
    return checked


def api_error_message(pr: str, exc: github.GitHubAPIError) -> str:
    """The stderr message for a failed GitHub call: missing token, 403 or plain."""
    if isinstance(exc, github.MissingGitHubTokenError):
        return github.missing_token_message("vrg-pr-await")
    if is_permission_error(exc):
        return f"vrg-pr-await: {permission_error_message(pr, exc)}"
    return f"vrg-pr-await: GitHub API error: {exc}"


def is_permission_error(exc: github.GitHubAPIError) -> bool:
    """True when *exc* is a GitHub API permission (403) failure."""
    text = f"{exc.stderr or ''}\n{exc.stdout or ''}".lower()
    return any(signature in text for signature in _PERMISSION_SIGNATURES)


def permission_error_message(pr: str, exc: github.GitHubAPIError) -> str:
    """An actionable message for a 403 reading the PR's checks/Actions state."""
    repo = pr_repo(pr) or "the current repository"
    return (
        f"GitHub App permissions problem for {repo}: the agent identity's App "
        "installation was denied reading PR checks/Actions state (HTTP 403). "
        "The App likely needs the Checks (checks: read), Commit statuses "
        "(statuses: read) and Actions (actions: read) repository permissions "
        "set to Read-only, accepted on its installation for this repository.\n"
        f"{exc}"
    )


if __name__ == "__main__":
    sys.exit(main())
