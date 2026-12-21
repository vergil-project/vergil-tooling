"""Git subprocess wrappers."""

from __future__ import annotations

import base64
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING

from vergil_tooling.lib import forge_access, forge_git, github, progress, retry

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

# Subcommands that may contact the remote and therefore need the installation
# token. "remote" is included because `git remote prune`/`update` ls-remote the
# origin to compute stale refs — a network op (#1830) — but its listing and
# get-url actions (_LOCAL_REMOTE_ACTIONS) are purely local and need none (#3624).
_REMOTE_SUBCOMMANDS: set[str] = {"push", "pull", "fetch", "ls-remote", "remote"}

# `git remote` actions that never contact the remote: the bare listing (``git
# remote [-v]``, action "") and ``get-url``. Every other action keeps the token,
# so one that may reach the remote (``add -f``, ``set-head -a``) is never starved.
_LOCAL_REMOTE_ACTIONS: frozenset[str] = frozenset({"", "get-url"})

# Subcommands whose transient GitHub failures we retry (#2835). A subset of
# _REMOTE_SUBCOMMANDS: "remote" is excluded because `git remote prune` is
# finalize-time cleanup, out of the approved retry scope. Each transfers to or
# from GitHub, so a 502/SSH-backend blip should be ridden out rather than
# becoming a manual-recovery showstopper.
_RETRYABLE_SUBCOMMANDS: frozenset[str] = frozenset({"push", "pull", "fetch", "ls-remote", "clone"})

# GitHub's refusal of a push that creates or updates a ``.github/workflows/**``
# file with a token lacking the ``workflows`` permission. Every in-scope
# installation grants the user App ``workflows: write``
# (vergil-project/.github#1415), so a refusal means an installation has not
# accepted that permission: a failure, named as such (#5176).
_WORKFLOW_PUSH_REFUSAL_RE = re.compile(
    r"refusing to allow.*workflow.*without.*workflows.*permission",
    re.IGNORECASE,
)

WORKFLOWS_PATH = ".github/workflows/"


def is_workflow_push_refusal(stderr: str | None) -> bool:
    """Return True when a failed push's *stderr* is GitHub's workflow-permission refusal."""
    return bool(_WORKFLOW_PUSH_REFUSAL_RE.search(stderr or ""))


def workflow_push_refusal_text() -> str:
    """Name the cause of a workflow-permission push refusal and its remedy (#5176).

    Shared by ``vrg-git push`` and ``vrg-pr-workflow report-ready``, so both
    report the same failure the same way. Starts with the headline (no tool
    prefix); each later line is indented for the caller's own message.
    """
    return (
        f"GitHub refused the push for {WORKFLOWS_PATH}** changes: the GitHub App\n"
        "  this push authenticates as lacks `workflows: write` in this repository's\n"
        "  installation. This is a failure, not an expected hand-off: the human must accept\n"
        "  the App's `workflows: write` permission on the installation, then push again.\n"
        "  Do NOT remove the workflow files from the commit to force a push."
    )


# Retries of git's ref-lock race on a ``fetch`` (#5431): another fetch in the
# same clone moved a remote-tracking ref between this fetch's read and its
# update, so git refuses the update and exits 1. The budget is separate from
# the network budget (``retry.MAX_RETRIES``): a lock race never spends it.
LOCK_RACE_RETRIES = 3

# One whole ``error:`` line of git's ref-lock race, as git prints it.
_LOCK_RACE_LINE_RE = re.compile(
    r"^error: cannot lock ref '[^'\n]+': is at [0-9a-f]{40,64} but expected [0-9a-f]{40,64}$",
)
# A line that git reports as an error or a fatal error, wherever it appears.
_ERROR_MARK_RE = re.compile(r"error:|fatal:")


def is_fetch_ref_lock_race(subcommand: str, returncode: int, stderr: str | None) -> bool:
    """Return True when a failed git run is a ref-lock race on a ``fetch`` (#5431).

    Matches only a ``fetch`` that exited 1 whose every ``error:``/``fatal:``
    line is a whole ``error: cannot lock ref '<ref>': is at <sha> but expected
    <sha>`` line, with at least one such line. Any other error line, another
    exit status, or another subcommand is not a match, so it fails as before.
    Status lines such as `` ! ... (unable to update local ref)`` carry no
    error mark and are ignored.
    """
    if subcommand != "fetch" or returncode != 1 or stderr is None:
        return False
    lock_lines = 0
    for line in stderr.splitlines():
        if not _ERROR_MARK_RE.search(line):
            continue
        if not _LOCK_RACE_LINE_RE.match(line):
            return False
        lock_lines += 1
    return lock_lines > 0


def was_retried(exc: subprocess.CalledProcessError) -> bool:
    """Whether *exc* was raised by a retried network call, so an earlier attempt may have landed.

    True once :func:`_retry_network` had already re-run the command when it raised *exc*. An
    error that did not come through the retry layer reads as not retried.
    """
    return getattr(exc, "retried", False) is True


def _retry_network[T](subcommand: str, run_once: Callable[[], T]) -> T:
    """Invoke *run_once* for a network *subcommand*, retrying transient failures.

    *run_once* runs the command once and raises ``CalledProcessError`` on
    failure. Every retry is announced on stderr so a genuinely non-transient
    failure (e.g. a real SSH auth error, not a GitHub backend blip) still
    surfaces before the final raise — no silent masking (#2835).

    A ``fetch`` that loses a ref-lock race (:func:`is_fetch_ref_lock_race`) is
    retried under its own budget, :data:`LOCK_RACE_RETRIES`, with the same
    backoff and announcement. Once either budget is spent the original
    ``CalledProcessError`` is raised unchanged (#5431).
    """
    network_retries = 0
    lock_race_retries = 0
    while True:
        try:
            return run_once()
        except subprocess.CalledProcessError as exc:
            exc.__dict__["retried"] = network_retries + lock_race_retries > 0
            if is_fetch_ref_lock_race(subcommand, exc.returncode, exc.stderr):
                if lock_race_retries == LOCK_RACE_RETRIES:
                    raise
                delay = retry.compute_delay(lock_race_retries)
                lock_race_retries += 1
                print(
                    f"git {subcommand}: ref-lock race (another fetch moved a ref), retrying in "
                    f"{delay:.1f}s (attempt {lock_race_retries}/{LOCK_RACE_RETRIES + 1})",
                    file=sys.stderr,
                )
                time.sleep(delay)
                continue
            if network_retries == retry.MAX_RETRIES or not retry.is_retryable(exc):
                raise
            delay = retry.compute_delay(network_retries)
            print(
                f"git {subcommand}: transient GitHub failure, retrying in "
                f"{delay:.1f}s (attempt {network_retries + 1}/{retry.MAX_RETRIES + 1})",
                file=sys.stderr,
            )
            network_retries += 1
            time.sleep(delay)


def _git_auth_env(token: str | None, *, forge: bool = False) -> dict[str, str]:
    """Return env dict that authenticates HTTPS git, to GitHub or to the local forge.

    For GitHub (the default) *token* is the installation token. For a forge
    ``origin`` (*forge*; epic vergil-project/.github#2172) no GitHub token is
    sent, and:

    - in an agent VM (:func:`forge_access.in_guest`) git is given the agent's
      guest token as an ``http.<forge origin>.extraHeader`` (HTTP basic auth),
      the pattern used for GitHub; nothing is written to any git config, and no
      credential helper is needed. A missing, unsafe or empty guest token raises
      :class:`ForgeCredentialError` naming its path, never falling back to the
      host's credential;
    - on the host no header is added: git authenticates with the human's own
      credential helper for the forge origin. This never resolves an identity or
      reads an identity's ``forge_token_path``.
    """
    if forge:
        if token is not None:
            raise ValueError("a forge origin gets no GitHub token")
        return _forge_auth_env()
    if token is None:
        raise ValueError("the GitHub git environment needs a token")
    credentials = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    return {
        **os.environ,
        # Fail fast on a credential miss instead of blocking on an interactive
        # prompt no automated caller can answer (#1830).
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "http.https://github.com/.extraHeader",
        "GIT_CONFIG_VALUE_0": f"Authorization: Basic {credentials}",
    }


def _forge_auth_env() -> dict[str, str]:
    """The environment for git against the local forge (see :func:`_git_auth_env`)."""
    origin = forge_access.read_forge_origin(forge_access.services_forge_origin_path())
    return forge_git.auth_env(os.environ, origin)


def _split_repo(args: tuple[str, ...]) -> tuple[str | None, str]:
    """Return ``(repo, subcommand)`` for *args*, reading a leading ``-C <repo>``.

    ``-C`` runs git against another repository (the multi-repo branch lookup,
    #3481); the subcommand after it still decides auth and retry handling, and
    the repo decides which org's token authenticates it.
    """
    if len(args) >= 2 and args[0] == "-C":
        return args[1], (args[2] if len(args) > 2 else "")
    return None, (args[0] if args else "")


def _subcommand(args: tuple[str, ...]) -> str:
    """Return the git subcommand in *args* (see :func:`_split_repo`)."""
    return _split_repo(args)[1]


def _needs_token(args: tuple[str, ...]) -> bool:
    """True when the git invocation *args* may contact the remote (see _REMOTE_SUBCOMMANDS)."""
    repo, subcommand = _split_repo(args)
    if subcommand == "remote":
        rest = args[3:] if repo is not None else args[1:]
        action = next((arg for arg in rest if not arg.startswith("-")), "")
        return action not in _LOCAL_REMOTE_ACTIONS
    return subcommand in _REMOTE_SUBCOMMANDS


def _forge_origin_for_args(args: tuple[str, ...]) -> str | None:
    """The forge origin of the repo *args* run in (``-C <repo>``, else the CWD), or None.

    None when no forge is configured or the repo's ``origin`` is not on it
    (:func:`forge_access.forge_origin_for`).
    """
    repo = _split_repo(args)[0]
    return forge_access.forge_origin_for(Path(repo) if repo is not None else Path.cwd())


def _remote_env(args: tuple[str, ...]) -> dict[str, str]:
    """Build the env for a remote-capable git invocation, choosing its credential.

    A forge clone (its ``origin`` on the configured forge) is authenticated with
    the forge credential (:func:`forge_git.auth_env`) and never looks up a GitHub
    token. Any other repo takes the GitHub token path: a registered token source
    (``github.set_token_source``) first, in the same header form, with the App
    mode not consulted (#4496); else the installation token of the repo's org
    (``github.repo_installation_token`` for ``-C``, ``get_installation_token``
    for the CWD), and none when there is none.
    """
    forge = _forge_origin_for_args(args)
    if forge is not None:
        return forge_git.auth_env(os.environ, forge)
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    source_token = github.registered_token()
    if source_token is not None:
        return _git_auth_env(source_token)
    repo = _split_repo(args)[0]
    token = (
        github.repo_installation_token(repo)
        if repo is not None
        else github.get_installation_token()
    )
    if token is not None:
        env = _git_auth_env(token)
    return env


def _git_env(args: tuple[str, ...]) -> dict[str, str]:
    """Build the env for a git invocation.

    GIT_TERMINAL_PROMPT=0 is set unconditionally (#1830): a network op missing
    credentials we did not supply must fail fast, never hang forever on an
    unanswerable interactive prompt (the bug that wedged `git remote prune` in
    vrg-finalize-pr). For remote-capable subcommands the credential is chosen
    by :func:`_remote_env`: the forge credential in a forge clone, otherwise
    the GitHub token (the registered source's, else the installation token of
    the ``-C <repo>``'s org, or the CWD's), and none for a repo with no remote
    on GitHub. The header lives only in the child's environment; no git config
    file is written.
    """
    env = (
        _remote_env(args)
        if _needs_token(args)
        else {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    )
    if _subcommand(args) == "fetch":
        # Pin the locale so git's ref-lock race message is the English text
        # is_fetch_ref_lock_race matches (#5431).
        env["LC_ALL"] = "C"
    return env


def _git_env_factory(args: tuple[str, ...]) -> Callable[[], dict[str, str]]:
    """The per-attempt environment builder for a git invocation's retry loop.

    With a token source registered, every attempt calls :func:`_git_env`
    afresh, so a retried push or fetch gets the source's current token
    (#4496). With none, the environment is built once, here, and reused for
    every attempt, exactly as before.
    """
    if github.has_token_source():
        return lambda: _git_env(args)
    env = _git_env(args)
    return lambda: env


def run(*args: str) -> None:
    """Run a git command, streaming output, and raise on failure.

    Network subcommands (push/pull/fetch/ls-remote/clone) are retried on
    transient GitHub failures; every other subcommand runs exactly once (#2835).
    """
    env_for = _git_env_factory(args)

    def _once() -> int:
        # check=True: a nonzero exit must raise CalledProcessError, never be
        # returned as a value the caller might ignore (#5430).
        return progress.run(("git", *args), env=env_for(), check=True)

    subcommand = _subcommand(args)
    if subcommand in _RETRYABLE_SUBCOMMANDS:
        _retry_network(subcommand, _once)
    else:
        _once()


def read_output(*args: str) -> str:
    """Run a git command and return stripped stdout.

    Network subcommands (e.g. ``ls-remote``) are retried on transient GitHub
    failures; every other subcommand runs exactly once (#2835).
    """
    env_for = _git_env_factory(args)

    def _once() -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603
            ("git", *args),  # noqa: S607
            check=True,
            text=True,
            capture_output=True,
            env=env_for(),
        )

    try:
        subcommand = _subcommand(args)
        if subcommand in _RETRYABLE_SUBCOMMANDS:
            result = _retry_network(subcommand, _once)
        else:
            result = _once()
    except subprocess.CalledProcessError as exc:
        if exc.stderr:
            print(exc.stderr, end="", file=sys.stderr)
        raise
    return result.stdout.strip()


def read_output_stdin(stdin: str, *args: str) -> str:
    """Run a git command feeding *stdin*, and return stripped stdout.

    The stdin sibling of ``read_output``, for plumbing that reads its payload
    from standard input (``hash-object --stdin``, ``mktree``) rather than argv.
    """
    env = _git_env(args)
    try:
        result = subprocess.run(  # noqa: S603
            ("git", *args),  # noqa: S607
            check=True,
            text=True,
            capture_output=True,
            input=stdin,
            env=env,
        )
    except subprocess.CalledProcessError as exc:
        if exc.stderr:
            print(exc.stderr, end="", file=sys.stderr)
        raise
    return result.stdout.strip()


def repo_root() -> Path:
    """Return the repository root directory."""
    return Path(read_output("rev-parse", "--show-toplevel"))


def is_main_worktree() -> bool:
    """Return True when the CWD belongs to the main worktree.

    Secondary worktrees have a ``.git`` file whose git-dir points into
    ``.git/worktrees/<name>/``, while the main worktree's git-dir is
    ``.git`` itself — ``--git-dir`` and ``--git-common-dir`` are equal
    only for the main worktree.
    """
    git_dir = Path(read_output("rev-parse", "--git-dir")).resolve()
    common_dir = Path(read_output("rev-parse", "--git-common-dir")).resolve()
    return git_dir == common_dir


def main_worktree_root() -> Path:
    """Return the root directory of the main worktree."""
    common_dir = Path(read_output("rev-parse", "--git-common-dir")).resolve()
    return common_dir.parent


def main_clone_root() -> Path:
    """Return the main clone's root, from a linked worktree or from the clone itself.

    ``--path-format=absolute`` makes git print the common directory as an
    absolute path whatever the CWD, so its parent is the main clone's root.
    Raises ``CalledProcessError`` when git cannot resolve it; there is no
    fallback.
    """
    common_dir = Path(read_output("rev-parse", "--path-format=absolute", "--git-common-dir"))
    return common_dir.parent


def current_branch() -> str:
    """Return the current branch name."""
    return read_output("rev-parse", "--abbrev-ref", "HEAD")


def has_staged_changes() -> bool:
    """Return True if there are staged changes.

    ``git diff --cached --quiet`` exits 0 for no staged changes and 1 for
    staged changes; any other exit (e.g. 128 for an unreadable tree object) is
    an error and raises ``CalledProcessError`` rather than reading as a silent
    "staged changes" (the same contract as ``is_ancestor``).
    """
    args = ("diff", "--cached", "--quiet")
    result = subprocess.run(  # noqa: S603
        ("git", *args),  # noqa: S607
        check=False,
        text=True,
        capture_output=True,
        env=_git_env(args),
    )
    if result.returncode in (0, 1):
        return result.returncode == 1
    raise subprocess.CalledProcessError(
        result.returncode, ("git", *args), output=result.stdout, stderr=result.stderr
    )


def ref_exists(ref: str) -> bool:
    """Return True if a git ref exists.

    Only the return code is consulted, so both streams are discarded: on
    success ``git rev-parse --verify`` prints the resolved SHA to stdout
    (``--quiet`` suppresses only the failure diagnostic), which would
    otherwise leak to the terminal — e.g. above the ``vrg-repo-status``
    table when the detached/rebase path probes a ref (issue #2658).
    """
    args = ("rev-parse", "--verify", "--quiet", ref)
    result = subprocess.run(  # noqa: S603
        ("git", *args),  # noqa: S607
        check=False,
        env=_git_env(args),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return result.returncode == 0


def is_ancestor(ancestor: str, descendant: str, repo: Path | None = None) -> bool:
    """Return True if *ancestor* is an ancestor of (or equal to) *descendant*.

    ``git merge-base --is-ancestor`` exits 0 for yes and 1 for no; any other
    exit (e.g. 128 for an unknown commit) is an error and raises
    ``CalledProcessError`` rather than reading as a silent "no". *repo* runs
    it in that repository instead of the CWD's.
    """
    args = (*_in_repo(repo), "merge-base", "--is-ancestor", ancestor, descendant)
    result = subprocess.run(  # noqa: S603
        ("git", *args),  # noqa: S607
        check=False,
        text=True,
        capture_output=True,
        env=_git_env(args),
    )
    if result.returncode in (0, 1):
        return result.returncode == 0
    raise subprocess.CalledProcessError(
        result.returncode, ("git", *args), output=result.stdout, stderr=result.stderr
    )


def is_ignored(path: str | Path) -> bool:
    """Return True if *path* is ignored by the repository's gitignore rules.

    ``git check-ignore -q`` exits 0 for ignored and 1 for not ignored. A
    tracked file is never reported as ignored, so a tracked path reads as
    "no". Any other exit (128, e.g. a path outside the repository) is an error
    and raises ``CalledProcessError`` rather than reading as a silent "no".
    """
    args = ("check-ignore", "-q", str(path))
    result = subprocess.run(  # noqa: S603
        ("git", *args),  # noqa: S607
        check=False,
        text=True,
        capture_output=True,
        env=_git_env(args),
    )
    if result.returncode in (0, 1):
        return result.returncode == 0
    raise subprocess.CalledProcessError(
        result.returncode, ("git", *args), output=result.stdout, stderr=result.stderr
    )


def ignored_paths(paths: Sequence[str], repo: Path | None = None) -> set[str]:
    """Return the subset of *paths* ignored by the repository's gitignore rules.

    The batch form of :func:`is_ignored`: one ``git check-ignore --stdin -z``
    call for the whole list, so walking a large tree costs one process, not one
    per file. Each ignored path is returned exactly as it was passed. A tracked
    file is never reported as ignored. Exit 0 means some paths are ignored, 1
    means none are; any other exit (128, e.g. *repo* is not a repository) is an
    error and raises ``CalledProcessError`` rather than reading as "none".
    """
    if not paths:
        return set()
    args = (*_in_repo(repo), "check-ignore", "--stdin", "-z")
    result = subprocess.run(  # noqa: S603
        ("git", *args),  # noqa: S607
        check=False,
        text=True,
        capture_output=True,
        input="".join(f"{path}\0" for path in paths),
        env=_git_env(args),
    )
    if result.returncode == 1:
        return set()
    if result.returncode == 0:
        return {path for path in result.stdout.split("\0") if path}
    raise subprocess.CalledProcessError(
        result.returncode, ("git", *args), output=result.stdout, stderr=result.stderr
    )


def commit_sha(ref: str) -> str:
    """Return the commit SHA that *ref* resolves to."""
    return read_output("rev-parse", ref)


def branch_commit(branch: str) -> str:
    """Return the commit local *branch* points at, read as ``refs/heads/<branch>``.

    A bare name is resolved as a tag before a branch, so a same-named tag
    would shadow it (GHSA-j7c6-37h8-hjvg). The full ref, ``--verify`` and
    ``--end-of-options`` resolve the branch or fail.
    """
    return read_output(
        "rev-parse", "--verify", "--end-of-options", f"refs/heads/{branch}^{{commit}}"
    )


def remote_tracking_branches(remote: str = "origin", repo: Path | None = None) -> set[str]:
    """Return the branch names under ``refs/remotes/<remote>/`` (local, no network).

    As of the last fetch, so possibly stale: a branch deleted on the remote stays
    listed until a pruning fetch. ``<remote>/HEAD`` is a pointer, not a branch,
    and is omitted.
    """
    output = read_output(
        *_in_repo(repo),
        "for-each-ref",
        "--format=%(refname:lstrip=3)",
        f"refs/remotes/{remote}",
    )
    return {name for name in output.splitlines() if name and name != "HEAD"}


def remote_url(remote: str = "origin", repo: Path | None = None) -> str:
    """Return the URL of *remote* in *repo* (or the CWD's repo); local, no network."""
    return read_output(*_in_repo(repo), "remote", "get-url", remote)


def remote_names(repo: Path | None = None) -> set[str]:
    """Return the names of the remotes configured in *repo* (or the CWD's repo)."""
    output = read_output(*_in_repo(repo), "remote")
    return set(output.splitlines()) if output else set()


def worktree_git_dir(path: str | Path) -> Path:
    """Return the absolute git-dir for the worktree at *path*.

    For a linked worktree this is ``.git/worktrees/<name>/`` — where the
    per-worktree state of an in-progress operation lives, including a paused
    rebase's ``rebase-merge/`` (or ``rebase-apply/``) directory. Used to detect
    a mid-rebase worktree and recover the branch it is rebuilding (#2634).
    """
    return Path(read_output("-C", str(path), "rev-parse", "--absolute-git-dir"))


def committer_timestamp(path: str | Path) -> int:
    """Return the committer date (epoch seconds) of *path*'s checked-out HEAD.

    Run with ``-C`` so the caller need not change CWD. A canonical worktree
    always has its branch checked out, so ``HEAD`` is the branch tip.
    """
    return int(read_output("-C", str(path), "log", "-1", "--format=%ct", "HEAD"))


def merged_branches(target: str) -> list[str]:
    """Return local branches merged into *target*."""
    output = read_output("branch", "--merged", target, "--format=%(refname:short)")
    if not output:
        return []
    return output.splitlines()


def commits_ahead(base: str, branch: str) -> int:
    """Return the number of commits on *branch* not reachable from *base*."""
    return int(read_output("rev-list", "--count", f"{base}..{branch}"))


def commit_records(
    base: str, head: str = "HEAD", repo: Path | None = None
) -> list[tuple[str, str, str]]:
    """Return ``(sha, committer date, subject)`` for each commit of ``base..head``, oldest first.

    Read with ``log -z`` and ``%H``, ``%cI`` and ``%s``: NUL ends each
    commit's record, and a newline separates its three fields, since a
    subject is one line. *repo* runs git in that repository. A record that
    does not split into three fields raises ``ValueError``, never a guess.
    """
    _check_revs(base, head)
    listing = read_output(
        *_in_repo(repo),
        "log",
        "-z",
        "--reverse",
        "--format=%H%n%cI%n%s",
        f"{base}..{head}",
    )
    records: list[tuple[str, str, str]] = []
    for raw in listing.split("\0"):
        if not raw:
            continue
        fields = raw.split("\n", 2)
        if len(fields) != 3:
            msg = f"git log gave a record that is not sha, date and subject: {raw!r}"
            raise ValueError(msg)
        records.append((fields[0], fields[1], fields[2]))
    return records


def _check_revs(*revs: str) -> None:
    """Refuse an empty revision, or one git would read as an option."""
    for rev in revs:
        if not rev or rev.startswith("-"):
            msg = f"not a git revision: {rev!r}"
            raise ValueError(msg)


def merge_base(base: str, head: str, repo: Path | None = None) -> str:
    """Return the SHA of the best common ancestor of *base* and *head*.

    *repo* runs git in that repository instead of the working directory.
    Raises ``CalledProcessError`` when there is none or a ref is unknown, and
    ``ValueError`` for a revision git would read as an option.
    """
    _check_revs(base, head)
    return read_output(*_in_repo(repo), "merge-base", base, head)


def diff_name_status(
    base: str, head: str, repo: Path | None = None
) -> list[tuple[str, str, str | None]]:
    """Return the files *head* changed since its merge base with *base*.

    Each entry is ``(status, path, new path)``: the ``--name-status`` status
    (``A``, ``M``, ``D``, ``T``, ``R<score>`` ...), the path, and for a rename
    or copy the new path (``None`` otherwise). The diff is
    ``<base>...<head>``, from the merge base, so commits added to *base*
    after the branch was cut never appear. Renames are detected (``-M``);
    ``-z`` keeps any path exactly as git stores it. *repo* runs git in that
    repository instead of the working directory. Raises
    ``CalledProcessError`` when git fails, and ``ValueError`` for a revision
    git would read as an option or output git did not shape as expected.
    """
    _check_revs(base, head)
    output = read_output(
        *_in_repo(repo),
        "diff",
        "--no-ext-diff",
        "--no-color",
        "--name-status",
        "-M",
        "-z",
        f"{base}...{head}",
    )
    fields = output.removesuffix("\0").split("\0") if output else []
    changes: list[tuple[str, str, str | None]] = []
    index = 0
    while index < len(fields):
        status = fields[index]
        paths = 2 if status[:1] in ("R", "C") else 1
        if index + paths >= len(fields):
            msg = f"git diff --name-status: truncated {status} entry"
            raise ValueError(msg)
        new_path = fields[index + 2] if paths == 2 else None
        changes.append((status, fields[index + 1], new_path))
        index += 1 + paths
    return changes


def file_at(commit: str, path: str) -> str | None:
    """Return the text of *path* as committed in *commit*, or ``None`` when absent.

    Reads the object database only, never the working tree, so uncommitted
    edits play no part. Raises ``ValueError`` when *path* names something
    other than a file there (a directory or a submodule) or for a revision
    git would read as an option, and ``CalledProcessError`` when git fails
    (an unknown commit).
    """
    _check_revs(commit)
    listing = read_output("ls-tree", "-z", "--full-tree", commit, "--", path)
    if not listing:
        return None
    kind = listing.split(" ", 2)[1]
    if kind != "blob":
        msg = f"{path} at {commit} is a {kind}, not a file"
        raise ValueError(msg)
    return read_output("cat-file", "blob", f"{commit}:{path}")


def blob_bytes(sha: str, repo: Path | None = None) -> bytes:
    """Return the blob *sha*'s content exactly as git stores it.

    Nothing is decoded or stripped, so two blobs compare equal only when
    their bytes are. *repo* reads the object store of that repository instead
    of the working directory's. Raises ``CalledProcessError`` when git fails
    (an unknown object, or one that is not a blob), and ``ValueError`` for a
    revision git would read as an option.
    """
    _check_revs(sha)
    args = ("cat-file", "blob", sha)
    return subprocess.run(  # noqa: S603
        ("git", *_in_repo(repo), *args),  # noqa: S607
        check=True,
        capture_output=True,
        env=_git_env(args),
    ).stdout


def diff_patch(base: str, head: str) -> bytes:
    """Return ``git diff <base> <head>`` exactly as git prints it.

    No external diff driver, text conversion or colour applies, so the patch
    is the same whatever the user's configuration. Raises
    ``CalledProcessError`` when git fails, and ``ValueError`` for a revision
    git would read as an option.
    """
    _check_revs(base, head)
    return _patch_bytes("diff", "--no-ext-diff", "--no-textconv", "--no-color", base, head)


def log_patch(base: str, head: str) -> bytes:
    """Return each commit of ``base..head``, oldest first, with its own patch.

    Every commit opens with a ``commit <full SHA>`` line and a
    ``Subject: <subject>`` line, then its diff against its parent, so a reader
    that cannot run git can tell which change each commit made. The diff
    options are :func:`diff_patch`'s. Raises ``CalledProcessError`` when git
    fails, and ``ValueError`` for a revision git would read as an option.
    """
    _check_revs(base, head)
    return _patch_bytes(
        "log",
        "--reverse",
        "--patch",
        "--no-ext-diff",
        "--no-textconv",
        "--no-color",
        "--format=commit %H%nSubject: %s%n",
        f"{base}..{head}",
        "--",
    )


def _patch_bytes(*args: str) -> bytes:
    """Run a git command that prints a patch; return its stdout exactly as printed."""
    result = subprocess.run(  # noqa: S603
        ("git", *args),  # noqa: S607
        check=False,
        capture_output=True,
        env=_git_env(args),
    )
    if result.returncode != 0:
        raise subprocess.CalledProcessError(
            result.returncode, ("git", *args), output=result.stdout, stderr=result.stderr
        )
    return result.stdout


def _in_repo(repo: Path | None) -> tuple[str, ...]:
    """Return the ``-C <repo>`` prefix that runs git in *repo* (none for the CWD)."""
    return ("-C", str(repo)) if repo is not None else ()


def local_branches(repo: Path | None = None) -> set[str]:
    """Return the short names of all local branches.

    Used to tell whether a cached per-branch dev image is orphaned: an image is a
    local artifact of a local branch, so a branch absent here has no live work
    referencing its image (#2600). *repo* reads another repository instead of
    the CWD's (#3481).
    """
    output = read_output(*_in_repo(repo), "branch", "--format=%(refname:short)")
    if not output:
        return set()
    return set(output.splitlines())


def remote_branches(remote: str = "origin", repo: Path | None = None) -> set[str]:
    """Return the branch names present on *remote* (via ``ls-remote --heads``).

    Strips the ``refs/heads/`` prefix, so a nested name like ``feature/123-x``
    comes back whole. Used to tell whether a branch still exists on the remote
    when deciding if a reserved ref keyed to it has been orphaned (#2369).
    *repo* reads another repository instead of the CWD's (#3481).
    """
    prefix = "refs/heads/"
    names: set[str] = set()
    for line in read_output(*_in_repo(repo), "ls-remote", "--heads", remote).splitlines():
        _sha, _tab, ref = line.partition("\t")
        if ref.startswith(prefix):
            names.add(ref[len(prefix) :])
    return names


def remote_branch_tip(branch: str, remote: str = "origin") -> str | None:
    """The SHA *remote*'s ``refs/heads/<branch>`` points at, or None when it has none.

    ``ls-remote`` matches a pattern by its tail, so ``refs/heads/<branch>``
    also lists a ref such as ``refs/heads/a/refs/heads/<branch>``, which may
    sort first. Only the line whose ref field is exactly
    ``refs/heads/<branch>`` is read (GHSA-f4j7-x3f8-59gv).
    """
    ref = f"refs/heads/{branch}"
    listing = read_output("ls-remote", remote, ref)
    shas = [
        sha
        for sha, _tab, name in (line.partition("\t") for line in listing.splitlines())
        if name == ref
    ]
    return shas[0] if shas else None


def branch_upstreams() -> dict[str, tuple[str, str]]:
    """Map each local branch that tracks a remote branch to ``(remote, branch)``.

    Read from local config with ``for-each-ref``, so it is present even after
    the remote branch is deleted. Branches with no upstream, or with a local
    upstream (remote ``.``), are omitted. Used to tell whether a worktree's
    branch was deleted on its remote (issue #3386).
    """
    output = read_output(
        "for-each-ref",
        "--format=%(refname:short)%09%(upstream:remotename)%09%(upstream:remoteref)",
        "refs/heads",
    )
    upstreams: dict[str, tuple[str, str]] = {}
    for line in output.splitlines():
        branch, remote, ref = (line.split("\t") + ["", ""])[:3]
        if branch and remote and remote != "." and ref:
            upstreams[branch] = (remote, ref.removeprefix("refs/heads/"))
    return upstreams


def working_tree_status() -> str:
    """Return ``git status --porcelain`` output (empty string when clean)."""
    return read_output("status", "--porcelain")
