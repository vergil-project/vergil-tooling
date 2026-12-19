"""Safe git wrapper for AI agent sessions.

Enforces a subcommand allowlist and flag deny lists.

vrg-git protects origin, not the local checkout. The guards that protect
origin (the push deny-list, the frozen-push refusal, the refusal of a plain
push to an open develop PR's branch or to a release-lock ref) are strict. Rewriting
or discarding local work (``reset``, ``clean``, a pathspec ``checkout`` and
``rebase -i --autosquash``) is allowed on a branch that is neither protected
nor frozen, and refused, failing closed, everywhere else (#4217).
"""

from __future__ import annotations

import contextlib
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, cast

from vergil_tooling.lib import branch_names, epics, forge_access, github, pr_path, retry, trust
from vergil_tooling.lib.cli import cli_main
from vergil_tooling.lib.forgejo import issues as forge_issues
from vergil_tooling.lib.forgejo import pulls
from vergil_tooling.lib.forgejo.client import ForgeCredentialError, ForgejoError, forge_client
from vergil_tooling.lib.git import (
    LOCK_RACE_RETRIES,
    _git_auth_env,
    is_fetch_ref_lock_race,
    is_workflow_push_refusal,
    main_worktree_root,
    workflow_push_refusal_text,
)
from vergil_tooling.lib.pr_workflow import freeze
from vergil_tooling.lib.process_errors import error_text
from vergil_tooling.lib.trusted_authors import TrustedAuthorsNotConfiguredError

if TYPE_CHECKING:
    from collections.abc import Callable

_ALLOWED_SIMPLE: set[str] = {
    # Read-only inspection commands. These only read history, objects, or
    # refs and have no mode that mutates the repository, so they are allowed
    # unconditionally for triage and debugging (#1602).
    "status",
    "log",
    "diff",
    "show",
    "branch",
    "ls-remote",
    "rev-parse",
    "annotate",
    "blame",
    "cat-file",
    "cherry",
    "count-objects",
    "describe",
    "diff-files",
    "diff-index",
    "diff-tree",
    "for-each-ref",
    "grep",
    "ls-files",
    "ls-tree",
    "merge-base",
    "name-rev",
    "rev-list",
    "shortlog",
    "show-branch",
    "show-ref",
    "var",
    "verify-commit",
    "verify-tag",
    "whatchanged",
    # Mutating commands, gated further by _FLAG_DENY and worktree checks.
    "add",
    "mv",
    "rm",
    "push",
    "fetch",
    "pull",
    # A network "create": the off-platform volume bootstrap runs `vrg-git clone
    # <url> <dest>` on the cloud box (vm_cloud.bootstrap_volume). Gated like the other
    # remote ops — identity-token injection via _REMOTE_SUBCOMMANDS. (#1780)
    "clone",
    "checkout",
    "switch",
    "stash",
    "merge",
    "cherry-pick",
    "rebase",
    # Local rewrites: allowed only on a branch that is neither protected nor
    # frozen, by _check_local_rewrite (#4217).
    "reset",
    "clean",
}

_ALLOWED_COMPOUND: dict[str, set[str]] = {
    "worktree": {"add", "list", "remove"},
}

# Commands whose default/listing form is read-only but which also expose
# mutating sub-operations. The read-only forms (bare invocation plus any
# sub-operation not listed here) are allowed; the listed sub-operations are
# denied. Used for high-value debugging commands like reflog (#1602).
_READONLY_WITH_DENIED_SUBS: dict[str, set[str]] = {
    "reflog": {"expire", "delete"},
}

# symbolic-ref reads a symbolic ref with one positional argument and writes or
# deletes one otherwise (`<name> <ref>`, -d/--delete, -m). Only the read form,
# with these flags, is allowed: paad's skills resolve the default branch
# with `git symbolic-ref refs/remotes/origin/HEAD` (#3722).
_SYMBOLIC_REF_READ_FLAGS: frozenset[str] = frozenset({"-q", "--quiet", "--short"})

# remote, config and tag each mix read forms with forms that change the
# repository. Only the read forms are allowed, each by an exact allowlist of
# its shape and flags, so any other form fails closed (#5001).
#
# remote: `remote [-v|--verbose]` (the list), `remote get-url [--push] [--all]
# <name>` and `remote show -n <name>...` (-n keeps show from querying the
# remote). A `-v` before another sub-operation (`remote -v add ...`) is refused.
_REMOTE_LIST_FLAGS: frozenset[str] = frozenset({"-v", "--verbose"})
_REMOTE_GET_URL_FLAGS: frozenset[str] = frozenset({"--push", "--all"})
_REMOTE_READ_USAGE = (
    "remote is denied except its read forms: remote [-v|--verbose], "
    "remote get-url [--push] [--all] <name>, remote show -n <name>..."
)

# config: exactly one read action, optional scope and output flags, and the
# action's positionals. Every write (a bare `<name> <value>`, --add, --unset,
# --replace-all, --rename-section, --remove-section, -e/--edit) is refused.
# Each read action maps to its (min, max) count of positionals.
_CONFIG_READ_ACTIONS: dict[str, tuple[int, int]] = {
    "--get": (1, 2),
    "--get-all": (1, 2),
    "--get-regexp": (1, 2),
    "--list": (0, 0),
    "-l": (0, 0),
}
_CONFIG_READ_FLAGS: frozenset[str] = frozenset(
    {
        "--global",
        "--system",
        "--local",
        "--worktree",
        "--show-origin",
        "--show-scope",
        "--name-only",
        "--null",
        "-z",
        "--includes",
        "--no-includes",
        "--bool",
        "--int",
        "--bool-or-int",
        "--path",
        "--expiry-date",
    }
)
_CONFIG_READ_FLAG_PREFIXES: tuple[str, ...] = ("--type=",)
# Git 2.46's subcommand forms (#5018): `config list` and `config get <name>`,
# taking the same scope and output flags. `get` also takes its own read-only
# options; a value-taking one is allowed only in its `--opt=<value>` form, so
# its value can never be read as the name. Every writing subcommand (set,
# unset, rename-section, remove-section, edit) is refused, and a subcommand
# name is recognized only as the first argument, as git parses it.
_CONFIG_GET_FLAGS: frozenset[str] = frozenset(
    {"--all", "--regexp", "--fixed-value", "--show-names"}
)
_CONFIG_GET_FLAG_PREFIXES: tuple[str, ...] = ("--value=", "--url=", "--default=")
# Every git config subcommand name. In the action-flag form, a first
# positional that names one is refused, whatever flags surround it.
_CONFIG_SUBCOMMANDS: frozenset[str] = frozenset(
    {"list", "get", "set", "unset", "rename-section", "remove-section", "edit"}
)
_CONFIG_READ_USAGE = (
    "config is denied except its read forms: config [<scope>] "
    "--get|--get-all|--get-regexp <name> [<value-pattern>], "
    "config [<scope>] --list|-l, config get [<scope>] [--all] [--regexp] "
    "[--value=<pattern>] [--fixed-value] [--url=<url>] [--default=<value>] "
    "[--show-names] <name>, or config list [<scope>]"
)

# tag: the list forms only. With no positional `tag` lists; a positional needs
# a list-mode flag, which makes it a pattern, never a tag to create. Any other
# flag (-a, -s, -u, -m, -F, -f, -d, -v, -e) is refused.
_TAG_LIST_MODE_FLAGS: frozenset[str] = frozenset(
    {"-l", "--list", "--contains", "--no-contains", "--points-at", "--merged", "--no-merged"}
)
_TAG_LIST_FLAGS: frozenset[str] = _TAG_LIST_MODE_FLAGS | frozenset(
    {"-i", "--ignore-case", "--column", "--no-column", "--omit-empty"}
)
_TAG_LIST_MODE_PREFIXES: tuple[str, ...] = (
    "--contains=",
    "--no-contains=",
    "--points-at=",
    "--merged=",
    "--no-merged=",
)
_TAG_LIST_FLAG_PREFIXES: tuple[str, ...] = (
    *_TAG_LIST_MODE_PREFIXES,
    "--sort=",
    "--format=",
    "--column=",
)
# -n[<num>]: print that many lines of each tag's annotation; implies --list.
_TAG_ANNOTATION_LINES_RE = re.compile(r"-n[0-9]*")
_TAG_LIST_USAGE = (
    "tag is denied except its list forms: tag with no tag name, or with "
    "-l/--list, --contains, --no-contains, --points-at, --merged or --no-merged"
)

_DENIED: dict[str, str] = {
    "commit": "Use vrg-commit instead of git commit.",
    "gc": "git gc is denied by vrg-git.",
    "prune": "git prune is denied by vrg-git.",
    "filter-branch": "git filter-branch is denied by vrg-git.",
    "replace": "git replace is denied by vrg-git.",
}

_FLAG_DENY: dict[str, set[str]] = {
    "branch": {"-D", "--force"},
    "push": {"-f", "--force", "--force-with-lease"},
    # -i/--interactive is allowed only together with --autosquash (#4217).
    "rebase": {"-i", "--interactive"},
}


_REMOTE_SUBCOMMANDS: set[str] = {"push", "pull", "fetch", "ls-remote", "clone"}


@cli_main
def main(argv: list[str] | None = None) -> int:
    if argv is None:
        argv = sys.argv[1:]

    targets, argv = _split_dash_c(argv)
    if targets is None:
        print("vrg-git: option '-C' requires a value", file=sys.stderr)
        return 2
    if not targets:
        return _run(argv)
    # Apply each `-C <path>` the way git does (each relative to the one before,
    # an empty one a no-op) by changing into it *before* any check runs, so
    # every cwd-derived check and the token's org follow the -C repo exactly as
    # they would follow a `cd` (#3737). The -C options are not forwarded: git
    # already runs in the target, and re-applying a relative path would land
    # elsewhere. The previous cwd is restored on return for in-process callers.
    with contextlib.ExitStack() as stack:
        for target in targets:
            if not target:
                continue
            try:
                stack.enter_context(contextlib.chdir(target))
            except OSError as exc:
                print(
                    f"vrg-git: cannot change to '{target}': {exc.strerror or exc}",
                    file=sys.stderr,
                )
                return 128
        return _run(argv)


def _split_dash_c(argv: list[str]) -> tuple[list[str] | None, list[str]]:
    """Split the leading global ``-C <path>`` options off *argv*.

    Returns ``(paths, rest)``: the ``-C`` paths in order and the remaining
    arguments, starting at the subcommand. ``paths`` is None when a ``-C`` has
    no value. Only the separate ``-C <path>`` form is git's (``-C<path>`` is
    not), and only before the subcommand; any other global option stays an
    unrecognized subcommand and is refused.
    """
    paths: list[str] = []
    index = 0
    while index < len(argv) and argv[index] == "-C":
        if index + 1 >= len(argv):
            return None, []
        paths.append(argv[index + 1])
        index += 2
    return paths, argv[index:]


def _run(argv: list[str]) -> int:
    """Check *argv* against the policy in the current directory and run it."""
    if not argv:
        print("usage: vrg-git [-C <path>]... <subcommand> [args...]", file=sys.stderr)
        return 2

    if argv[0] in ("-h", "--help"):
        _print_help()
        return 0

    subcmd = argv[0]

    if subcmd in _DENIED:
        msg = _DENIED[subcmd]
        print(f"vrg-git: {subcmd} is denied. {msg}", file=sys.stderr)
        return 1

    if subcmd in _READONLY_WITH_DENIED_SUBS:
        denied_subs = _READONLY_WITH_DENIED_SUBS[subcmd]
        # The mutating sub-operation, if any, is the first positional token.
        sub = argv[1] if len(argv) >= 2 else None
        if sub in denied_subs:
            print(f"vrg-git: {subcmd} {sub} is denied by vrg-git.", file=sys.stderr)
            return 1
        result = subprocess.run(["git", *argv], check=False)  # noqa: S603, S607
        return result.returncode

    if subcmd in _READ_FORM_CHECKS:
        read_err = _READ_FORM_CHECKS[subcmd](argv[1:])
        if read_err:
            print(f"vrg-git: {read_err}", file=sys.stderr)
            return 1
        result = subprocess.run(["git", *argv], check=False)  # noqa: S603, S607
        return result.returncode

    if subcmd in _ALLOWED_COMPOUND:
        allowed_subs = _ALLOWED_COMPOUND[subcmd]
        if len(argv) < 2 or argv[1] not in allowed_subs:
            sub = argv[1] if len(argv) >= 2 else "(none)"
            print(
                f"vrg-git: {subcmd} {sub} is not recognized. "
                f"Allowed: {', '.join(sorted(allowed_subs))}",
                file=sys.stderr,
            )
            return 1

        flag_err = _check_denied_flags(subcmd, argv[1:])
        if flag_err:
            print(f"vrg-git: {flag_err}", file=sys.stderr)
            return 1

        if subcmd == "worktree" and argv[1] == "add":
            add_err = _check_worktree_add(argv[2:])
            if add_err:
                print(f"vrg-git: {add_err}", file=sys.stderr)
                return 1
            # Fetch only after every check passes, so a refused add never
            # touches the network (#5552).
            fetch_rc = _fetch_worktree_start(argv[2:])
            if fetch_rc:
                return fetch_rc

        result = subprocess.run(["git", *argv], check=False)  # noqa: S603, S607
        return result.returncode

    if subcmd not in _ALLOWED_SIMPLE:
        allowed = (
            _ALLOWED_SIMPLE
            | set(_ALLOWED_COMPOUND)
            | set(_READONLY_WITH_DENIED_SUBS)
            | set(_READ_FORM_CHECKS)
        )
        print(
            f"vrg-git: {subcmd} is not recognized. Allowed: {', '.join(sorted(allowed))}",
            file=sys.stderr,
        )
        return 1

    flag_err = _check_denied_flags(subcmd, argv[1:])
    if flag_err:
        print(f"vrg-git: {flag_err}", file=sys.stderr)
        return 1

    # The worktree convention only refuses, so checking it first never allows
    # more; it gives the clearer message for a branch switch in the main
    # worktree, whatever HEAD the checkout is on (CI runs on a detached HEAD).
    worktree_err = _check_worktree_convention(subcmd, argv[1:])
    if worktree_err:
        print(f"vrg-git: {worktree_err}", file=sys.stderr)
        return 1

    rewrite_err = _check_local_rewrite(subcmd, argv[1:])
    if rewrite_err:
        print(rewrite_err, file=sys.stderr)
        return 1

    branch_name_err = _check_new_branch_name(subcmd, argv[1:])
    if branch_name_err:
        print(f"vrg-git: {branch_name_err}", file=sys.stderr)
        return 1

    if subcmd == "push":
        frozen_msg = _check_frozen_push(argv[1:])
        if frozen_msg is not None:
            print(frozen_msg, file=sys.stderr)
            return 1
        destination_msg = _check_push_destinations(argv[1:])
        if destination_msg is not None:
            print(destination_msg, file=sys.stderr)
            return 1

    env = None
    if subcmd in _REMOTE_SUBCOMMANDS:
        try:
            env = _remote_env(subcmd, argv[1:])
        except ForgeCredentialError as exc:
            print(f"vrg-git: {exc}", file=sys.stderr)
            return 1

    if subcmd == "rebase":
        env = _noninteractive_rebase_env(env)

    if subcmd in _REMOTE_SUBCOMMANDS:
        # Network op: capture output so its stderr can be inspected for
        # retryable transients (GitHub 502s, SSH-backend blips), and ride
        # those out instead of failing the first attempt (#2835).
        net_result = _run_network_with_retry(argv, env)
        if net_result.stdout:
            sys.stdout.write(net_result.stdout)
        if net_result.stderr:
            sys.stderr.write(net_result.stderr)
        if (
            subcmd == "push"
            and net_result.returncode != 0
            and is_workflow_push_refusal(net_result.stderr)
        ):
            # Every in-scope installation grants the user App
            # `workflows: write`, so this refusal is a failure: name the
            # missing grant and keep the push's own returncode (#5176).
            print(f"\nvrg-git: error: {workflow_push_refusal_text()}", file=sys.stderr)
        return net_result.returncode

    result = subprocess.run(["git", *argv], check=False, env=env)  # noqa: S603, S607
    return result.returncode


def _forge_target(subcmd: str, args: list[str]) -> bool:
    """Whether the remote command *subcmd* *args* talks to the local forge.

    ``clone`` runs outside any repo, so it is judged by its URL argument; every
    other remote command by the ``origin`` of the repo it runs in. No forge
    configured on this machine means never (epic vergil-project/.github#2172).
    """
    if subcmd == "clone":
        forge = forge_access.configured_forge_origin()
        return forge is not None and any(arg.startswith(forge) for arg in args)
    return forge_access.forge_remote(Path.cwd())


def _remote_env(subcmd: str, args: list[str]) -> dict[str, str] | None:
    """The environment that authenticates the remote command *subcmd* *args*, or None.

    A forge remote gets the forge environment and no GitHub token lookup at
    all, so no GitHub org is looked for or required. Raises
    :class:`ForgeCredentialError` when a guest's forge token is unusable.
    """
    if _forge_target(subcmd, args):
        return _git_auth_env(None, forge=True)
    # clone runs outside any repo, so get_installation_token's default
    # org-from-remote detection finds nothing — derive the org from the
    # clone URL argument instead. (#1785)
    org = _org_from_clone_url(args) if subcmd == "clone" else None
    token = github.get_installation_token(org)
    return _git_auth_env(token) if token is not None else None


def _check_symbolic_ref_read(args: list[str]) -> str | None:
    """Refuse every symbolic-ref form except the read: one ref, optional read flags."""
    flags = [a for a in args if a.startswith("-")]
    positionals = [a for a in args if not a.startswith("-")]
    bad_flags = [f for f in flags if f not in _SYMBOLIC_REF_READ_FLAGS]
    if bad_flags or len(positionals) != 1:
        return (
            "symbolic-ref is denied except its read form: "
            "symbolic-ref [-q|--quiet] [--short] <name>."
        )
    return None


def _check_remote_read(args: list[str]) -> str | None:
    """Refuse every remote form except the list, ``get-url`` and ``show -n``."""
    if all(a in _REMOTE_LIST_FLAGS for a in args):
        return None
    sub, rest = args[0], args[1:]
    flags = [a for a in rest if a.startswith("-")]
    positionals = [a for a in rest if not a.startswith("-")]
    if sub == "get-url":
        if all(f in _REMOTE_GET_URL_FLAGS for f in flags) and len(positionals) == 1:
            return None
    elif sub == "show" and flags and all(f == "-n" for f in flags):
        return None
    return _REMOTE_READ_USAGE


def _check_config_read(args: list[str]) -> str | None:
    """Refuse every config form except one read action with read-only flags."""
    if args and args[0] in ("get", "list"):
        return _check_config_subcommand_read(args[0], args[1:])
    actions = [a for a in args if a in _CONFIG_READ_ACTIONS]
    others = [a for a in args if a not in _CONFIG_READ_ACTIONS]
    flags = [a for a in others if a.startswith("-")]
    positionals = [a for a in others if not a.startswith("-")]
    bad_flags = [
        f
        for f in flags
        if f not in _CONFIG_READ_FLAGS and not f.startswith(_CONFIG_READ_FLAG_PREFIXES)
    ]
    if len(actions) != 1 or bad_flags:
        return _CONFIG_READ_USAGE
    if positionals and positionals[0] in _CONFIG_SUBCOMMANDS:
        return _CONFIG_READ_USAGE
    low, high = _CONFIG_READ_ACTIONS[actions[0]]
    if not low <= len(positionals) <= high:
        return _CONFIG_READ_USAGE
    return None


def _check_config_subcommand_read(sub: str, args: list[str]) -> str | None:
    """Refuse a ``config get``/``config list`` form unless every flag is a read flag.

    ``list`` takes no positional and ``get`` exactly one, the name. The
    legacy action flags (``--get``, ``--list`` and the rest) are not taken
    after a subcommand.
    """
    flags = [a for a in args if a.startswith("-")]
    positionals = [a for a in args if not a.startswith("-")]
    allowed = _CONFIG_READ_FLAGS | (_CONFIG_GET_FLAGS if sub == "get" else frozenset())
    prefixes = _CONFIG_READ_FLAG_PREFIXES + (_CONFIG_GET_FLAG_PREFIXES if sub == "get" else ())
    bad_flags = [f for f in flags if f not in allowed and not f.startswith(prefixes)]
    if bad_flags or len(positionals) != (1 if sub == "get" else 0):
        return _CONFIG_READ_USAGE
    return None


def _check_tag_read(args: list[str]) -> str | None:
    """Refuse every tag form except a list: no tag name, or a list-mode flag.

    With no positional, or with a list-mode flag, git lists tags and treats
    every positional as a pattern; anything else could create a tag.
    """
    flags = [a for a in args if a.startswith("-")]
    positionals = [a for a in args if not a.startswith("-")]
    bad_flags = [
        f
        for f in flags
        if f not in _TAG_LIST_FLAGS
        and not f.startswith(_TAG_LIST_FLAG_PREFIXES)
        and not _TAG_ANNOTATION_LINES_RE.fullmatch(f)
    ]
    # -n<num> implies --list, as the list-mode flags do.
    list_mode = any(
        f in _TAG_LIST_MODE_FLAGS
        or f.startswith(_TAG_LIST_MODE_PREFIXES)
        or _TAG_ANNOTATION_LINES_RE.fullmatch(f)
        for f in flags
    )
    if bad_flags or (positionals and not list_mode):
        return _TAG_LIST_USAGE
    return None


# Subcommands allowed only in their read forms, each with the check that
# returns the refusal for any other form (None for a read form).
_READ_FORM_CHECKS: dict[str, Callable[[list[str]], str | None]] = {
    "symbolic-ref": _check_symbolic_ref_read,
    "remote": _check_remote_read,
    "config": _check_config_read,
    "tag": _check_tag_read,
}


def _org_from_clone_url(args: list[str]) -> str | None:
    """Return the owner of the first github.com repo URL among clone args.

    Used to mint the installation token for ``clone``, which runs outside any
    repo, so the org cannot come from a remote. An arg counts only when
    :func:`github.github_remote_repo`, the one GitHub remote URL parser, reads
    it as naming a repo on github.com (#4088).
    """
    for arg in args:
        repo = github.github_remote_repo(arg)
        if repo is not None:
            return repo.split("/", 1)[0]
    return None


_PROTECTED_BRANCHES: set[str] = {"develop", "main"}
_PROTECTED_PREFIXES: tuple[str, ...] = ("release/",)


def _is_protected_branch_name(branch_name: str) -> bool:
    if branch_name in _PROTECTED_BRANCHES:
        return True
    return any(branch_name.startswith(p) for p in _PROTECTED_PREFIXES)


def _is_protected_branch() -> bool:
    result = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],  # noqa: S603, S607
        capture_output=True,
        text=True,
        check=False,
    )
    return _is_protected_branch_name(result.stdout.strip())


def _is_upstream_gone(branch_name: str) -> bool:
    """Return True only if the local branch's upstream is recorded as gone.

    Reads the branch's own tracking state with ``for-each-ref`` rather than
    parsing ``git branch -vv``, whose line also carries the commit subject
    and marks worktree branches with ``+`` (GHSA-rp4r-x254-p53h). A
    ``for-each-ref`` pattern also matches as a prefix, so the ref name is
    checked exactly. The track text is untranslated for ``for-each-ref``;
    ``LC_ALL=C`` pins it all the same.
    """
    ref = f"refs/heads/{branch_name}"
    result = subprocess.run(  # noqa: S603
        ["git", "for-each-ref", "--format=%(refname)%00%(upstream:track)", ref],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "LC_ALL": "C"},
    )
    if result.returncode != 0:
        # Fail closed (the -D is denied), but say why rather than let the
        # denial read as a live upstream.
        print(
            f"vrg-git: could not read the upstream state of {branch_name}: {result.stderr.strip()}",
            file=sys.stderr,
        )
        return False
    for line in result.stdout.splitlines():
        refname, sep, track = line.partition("\0")
        if sep and refname == ref:
            return track == "[gone]"
    return False


def _upstream_is_integration_branch(branch_name: str) -> bool:
    """Return True if the branch's upstream is a protected integration branch.

    Branches created per the worktree convention
    (``git worktree add -b <branch> ... origin/develop``) track
    ``origin/develop``, which is never gone — so the upstream-gone
    signal carries no information about unpushed work for them (#1426).
    """
    result = subprocess.run(  # noqa: S603
        ["git", "rev-parse", "--abbrev-ref", f"{branch_name}@{{upstream}}"],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return False
    # Strip the remote name (e.g. "origin/develop" -> "develop").
    _, _, upstream = result.stdout.strip().partition("/")
    return _is_protected_branch_name(upstream)


def _noninteractive_rebase_env(base_env: dict[str, str] | None) -> dict[str, str]:
    """Force no-op editors so a rebase never blocks on an editor.

    vrg-git allows ``-i``/``--interactive`` only with ``--autosquash``, and
    with these editors that rebase runs its generated todo list unedited, so
    every rebase it runs is non-interactive by policy. git can still try to
    launch a sequence or
    commit editor for a plain ``rebase <upstream>`` (depending on git
    version and config) — which hangs in a headless agent session and
    leaves the worktree stranded mid-rebase with a stale ``index.lock``
    (#1742). Pointing both editors at ``true`` makes any such launch a
    clean no-op while leaving the rebase itself untouched.
    """
    env = dict(base_env) if base_env is not None else dict(os.environ)
    env["GIT_SEQUENCE_EDITOR"] = "true"
    env["GIT_EDITOR"] = "true"
    return env


def _check_denied_flags(subcmd: str, args: list[str]) -> str | None:
    denied_flags = _FLAG_DENY.get(subcmd, set())
    if not denied_flags:
        return None

    if subcmd == "rebase":
        if _rebase_is_interactive(args) and not _rebase_has_autosquash(args):
            return (
                "rebase -i/--interactive is denied without --autosquash; use "
                "vrg-git rebase -i --autosquash <base>."
            )
        return None

    if subcmd == "push":
        for arg in args:
            if arg in ("-f", "--force"):
                return f"push {arg} is denied by vrg-git."
            if arg == "--force-with-lease" and _is_protected_branch():
                return "push --force-with-lease is denied on a protected branch."
        return None

    if subcmd == "branch":
        for arg in args:
            if arg == "--force":
                return "branch --force is denied by vrg-git."
            if arg == "-D":
                idx = args.index("-D")
                if idx + 1 >= len(args):
                    return "branch -D is denied by vrg-git."
                branch_name = args[idx + 1]
                if _is_protected_branch_name(branch_name):
                    return f"branch -D is denied for protected branch {branch_name}."
                if not _is_upstream_gone(branch_name) and not _upstream_is_integration_branch(
                    branch_name
                ):
                    return (
                        f"branch -D is denied (upstream is not gone and not an "
                        f"integration branch for {branch_name})."
                    )
        return None

    for arg in args:
        if arg in denied_flags:
            return f"{subcmd} {arg} is denied by vrg-git."
    return None


# rebase short options whose value is the rest of the cluster, or the next
# token when nothing follows in the cluster (-S takes only an attached
# value); and long options that take the next token as their value. A value
# is never read as a flag.
_REBASE_SHORT_WITH_VALUE: set[str] = set("xsXC")
_REBASE_SHORT_ATTACHED_VALUE: set[str] = set("S")
_REBASE_LONG_WITH_VALUE: set[str] = {"--exec", "--strategy", "--strategy-option", "--onto"}


def _rebase_flags(args: list[str]) -> list[str]:
    """Return the option tokens of ``rebase *args*``, with option values removed.

    Each short cluster is split into one ``-<c>`` per flag, so ``-ri`` reads
    as ``-r`` and ``-i``. Positionals and option values are dropped.
    """
    return _split_rebase_args(args)[0]


def _rebase_positionals(args: list[str]) -> list[str]:
    """Return the positionals of ``rebase *args*``: ``[<upstream> [<branch>]]``."""
    return _split_rebase_args(args)[1]


def _rebase_names_branch(args: list[str]) -> bool:
    """Return True when ``rebase *args*`` names a ``<branch>`` to check out and rewrite.

    git reads ``rebase [<upstream> [<branch>]]``, or ``rebase --root
    [<branch>]``, where the one positional is the branch. ``--root`` and any
    abbreviation git would accept for it count.
    """
    root = any(
        len(flag) >= len("--ro") and "--root".startswith(flag.split("=", 1)[0])
        for flag in _rebase_flags(args)
    )
    return len(_rebase_positionals(args)) > (0 if root else 1)


def _split_rebase_args(args: list[str]) -> tuple[list[str], list[str]]:
    """Split ``rebase *args*`` into its flags and its positionals, values dropped."""
    flags: list[str] = []
    positionals: list[str] = []
    skip_next = False
    for arg in args:
        if skip_next:
            skip_next = False
            continue
        if arg == "--":
            continue
        if arg == "-" or not arg.startswith("-"):
            positionals.append(arg)
            continue
        if arg.startswith("--"):
            flags.append(arg)
            skip_next = arg in _REBASE_LONG_WITH_VALUE
            continue
        cluster = arg[1:]
        for index, char in enumerate(cluster):
            flags.append(f"-{char}")
            if char in _REBASE_SHORT_ATTACHED_VALUE:
                break
            if char in _REBASE_SHORT_WITH_VALUE:
                skip_next = index == len(cluster) - 1
                break
    return flags, positionals


def _rebase_is_interactive(args: list[str]) -> bool:
    """Return True when ``rebase *args*`` asks for an interactive rebase.

    Over-approximates on purpose: ``-i`` anywhere in a short cluster and any
    abbreviation git would accept for ``--interactive`` count, so an
    interactive rebase cannot slip past the ``--autosquash`` rule.
    """
    for flag in _rebase_flags(args):
        if flag == "-i":
            return True
        name = flag.split("=", 1)[0]
        if len(name) > len("--") and "--interactive".startswith(name):
            return True
    return False


def _rebase_has_autosquash(args: list[str]) -> bool:
    """Return True when ``rebase *args*`` ends with ``--autosquash`` in effect.

    Only the exact ``--autosquash`` turns it on; a later ``--no-autosquash``
    (or an abbreviation of it) turns it off again, as in git.
    """
    enabled = False
    for flag in _rebase_flags(args):
        if flag == "--autosquash":
            enabled = True
        elif len(flag) >= len("--no-autosq") and "--no-autosquash".startswith(flag):
            enabled = False
    return enabled


# checkout options that take the next token as their value.
_CHECKOUT_LONG_WITH_VALUE: set[str] = {"--orphan", "--conflict"}
_CHECKOUT_SHORT_WITH_VALUE: set[str] = set("bB")


def _checkout_has_pathspec(args: list[str]) -> bool:
    """Return True when ``checkout *args*`` restores paths instead of switching.

    A pathspec checkout overwrites local changes, so it is a local rewrite.
    It is one when it has ``--``, ``-p``/``--patch`` or
    ``--pathspec-from-file``, more than one positional, or a single
    positional that names neither a commit nor a remote-tracking branch
    (``checkout .``, ``checkout src/``). A plain branch or commit switch, with
    or without ``-b``, is not.
    """
    positionals: list[str] = []
    skip_next = False
    for arg in args:
        if skip_next:
            skip_next = False
            continue
        if arg == "--":
            return True
        if arg == "-":
            # `checkout -` switches to the previous branch.
            continue
        if arg.startswith("--"):
            if arg.split("=", 1)[0] in ("--patch", "--pathspec-from-file"):
                return True
            skip_next = arg in _CHECKOUT_LONG_WITH_VALUE
            continue
        if arg.startswith("-"):
            cluster = arg[1:]
            for index, char in enumerate(cluster):
                if char == "p":
                    return True
                if char in _CHECKOUT_SHORT_WITH_VALUE:
                    skip_next = index == len(cluster) - 1
                    break
            continue
        positionals.append(arg)
    if len(positionals) > 1:
        return True
    if not positionals:
        return False
    return not _names_commit_or_remote_branch(positionals[0])


def _names_commit_or_remote_branch(name: str) -> bool:
    """Return True when *name* is a commit, or a branch git would make from a remote.

    The two things a one-argument ``checkout <name>`` switches to: a
    commit-ish, or (git's ``--guess``) a branch that exists only as
    ``<remote>/<name>``. Anything else is read as a path.
    """
    commit = subprocess.run(  # noqa: S603
        ["git", "rev-parse", "--verify", "--quiet", f"{name}^{{commit}}"],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    )
    if commit.returncode == 0:
        return True
    remotes = subprocess.run(
        ["git", "for-each-ref", "--format=%(refname:strip=3)", "refs/remotes/"],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    )
    if remotes.returncode != 0:
        return False
    return name in remotes.stdout.splitlines()


def _is_local_rewrite(subcmd: str, args: list[str]) -> bool:
    """Return True when ``git *subcmd* *args*`` rewrites or discards local work."""
    if subcmd in ("reset", "clean"):
        return True
    if subcmd == "checkout":
        return _checkout_has_pathspec(args)
    if subcmd == "rebase":
        return _rebase_is_interactive(args)
    return False


def _rewrite_target_branch() -> str | None:
    """Return the branch a local rewrite here would change, or None.

    The checked-out branch; or, while a rebase is in progress (HEAD is
    detached), the branch being rebased, which the rebase updates when it
    finishes. None for any other detached HEAD or an unresolvable one, so an
    unknown is refused rather than treated as a feature branch.
    """
    head = subprocess.run(
        ["git", "symbolic-ref", "--quiet", "--short", "HEAD"],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    )
    if head.returncode == 0 and head.stdout.strip():
        return head.stdout.strip()
    for state in ("rebase-merge/head-name", "rebase-apply/head-name"):
        located = subprocess.run(  # noqa: S603
            ["git", "rev-parse", "--git-path", state],  # noqa: S607
            capture_output=True,
            text=True,
            check=False,
        )
        if located.returncode != 0 or not located.stdout.strip():
            return None
        try:
            head_name = Path(located.stdout.strip()).read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            continue
        except OSError:
            return None
        if head_name.startswith("refs/heads/"):
            return head_name.removeprefix("refs/heads/")
        return None
    return None


def _check_local_rewrite(subcmd: str, args: list[str]) -> str | None:
    """Refuse a local rewrite unless the branch is neither protected nor frozen.

    ``reset``, ``clean``, a pathspec ``checkout`` and ``rebase -i
    --autosquash`` rewrite or discard local work. vrg-git protects origin,
    not the local checkout, so they are allowed on a feature branch, but
    refused on ``develop``, ``main`` and ``release/*``, on a detached HEAD,
    and on a branch reported ready (the freeze, #1719). Unlike commit and
    push, which warn and proceed, they fail closed when the PR-workflow
    state exists but cannot be read, because they throw work away (#4217).
    """
    if not _is_local_rewrite(subcmd, args):
        return None
    if subcmd == "rebase" and _rebase_names_branch(args):
        # `rebase <upstream> <branch>` and `rebase --root <branch>` check out
        # and rewrite <branch>, which the checks below (made on the current
        # branch) would never see.
        return (
            "vrg-git: rebase -i --autosquash takes only <base>; check out the "
            "branch to rebase in its own worktree and run it there."
        )
    branch = _rewrite_target_branch()
    if branch is None:
        return (
            f"vrg-git: {subcmd} is refused here: HEAD is not on a branch, or the "
            "branch cannot be resolved. vrg-git allows local rewrites only on a "
            "checked-out feature branch."
        )
    if _is_protected_branch_name(branch):
        return (
            f"vrg-git: {subcmd} is refused on protected branch {branch} "
            "(develop, main, release/*). vrg-git allows local rewrites only on a "
            "feature branch."
        )
    root = _current_worktree_root()
    if root is None:
        return (
            f"vrg-git: {subcmd} is refused here: the worktree root cannot be "
            "resolved, so the report-ready freeze cannot be checked."
        )
    check = freeze.check_worktree(root, action="rewrite this branch")
    if check.read_error is not None:
        return (
            f"vrg-git: {subcmd} is refused: could not read PR-workflow state "
            f"({check.read_error}). A local rewrite discards work, so it fails "
            "closed instead of skipping the freeze check. Fix or remove "
            f"{root / '.vergil' / 'pr-workflow.json'}, then re-run "
            "vrg-pr-workflow report-ready if the branch was reported ready."
        )
    if check.frozen:
        return check.message
    return None


_BRANCH_SWITCH_SUBCOMMANDS: set[str] = {"checkout", "switch"}


def _is_main_worktree() -> bool:
    git_path = Path(".git")
    return git_path.is_dir()


def _worktree_convention_active() -> bool:
    return Path(".worktrees").is_dir()


def _parse_branch_target(subcmd: str, args: list[str]) -> str | None:
    if subcmd == "checkout":
        after_separator = False
        for arg in args:
            if arg == "--":
                after_separator = True
                continue
            if after_separator:
                return None
            if arg.startswith("-"):
                continue
            return arg
        return None

    if subcmd == "switch":
        skip_next = False
        for arg in args:
            if skip_next:
                skip_next = False
                return arg
            if arg in ("-c", "-C"):
                skip_next = True
                continue
            if arg.startswith("-"):
                continue
            return arg
        return None

    return None


def _check_worktree_convention(subcmd: str, args: list[str]) -> str | None:
    if subcmd not in _BRANCH_SWITCH_SUBCOMMANDS:
        return None
    if not _is_main_worktree() or not _worktree_convention_active():
        return None
    target = _parse_branch_target(subcmd, args)
    if target is None:
        return None
    if target in _PROTECTED_BRANCHES:
        return None
    return (
        "Branch switches in the main worktree are blocked. "
        "Use a worktree under .worktrees/ instead."
    )


# `worktree add` options that consume the following token as their value, so
# the path-positional scan must skip both the flag and its argument. `=`-joined
# forms (e.g. `--reason=busy`) start with `-` and are skipped as plain flags.
_WORKTREE_ADD_VALUE_OPTS: set[str] = {"-b", "-B", "--reason"}


def _parse_worktree_add_path(args: list[str]) -> str | None:
    """Return the ``<path>`` positional from ``worktree add`` *args*, or None.

    *args* are the tokens after ``add``. The first token that is neither an
    option nor an option's consumed value is the path; the optional
    ``<commit-ish>`` that follows is ignored.
    """
    skip_next = False
    for arg in args:
        if skip_next:
            skip_next = False
            continue
        if arg in _WORKTREE_ADD_VALUE_OPTS:
            skip_next = True
            continue
        if arg.startswith("-"):
            continue
        return arg
    return None


def _parse_worktree_add_start(args: list[str]) -> str | None:
    """Return the ``<commit-ish>`` start point from ``worktree add`` *args*, or None.

    *args* are the tokens after ``add``. The start point is the positional that
    follows the ``<path>`` positional; None when there is none (or no path).
    """
    positionals: list[str] = []
    skip_next = False
    for arg in args:
        if skip_next:
            skip_next = False
            continue
        if arg in _WORKTREE_ADD_VALUE_OPTS:
            skip_next = True
            continue
        if arg.startswith("-"):
            continue
        positionals.append(arg)
        if len(positionals) == 2:
            return positionals[1]
    return None


def _parse_new_branch(create_flags: tuple[str, ...], args: list[str]) -> str | None:
    """Return the branch name a ``-b``/``-B``/``-c``/``-C`` flag creates, or None.

    *create_flags* is the set of new-branch flags for the subcommand (``-b``/
    ``-B`` for ``worktree add`` and ``checkout``; ``-c``/``-C`` for ``switch``).
    Returns the token immediately following the first such flag; None when no
    new branch is being created (existing-branch checkout/adoption).
    """
    for index, arg in enumerate(args):
        if arg in create_flags:
            return args[index + 1] if index + 1 < len(args) else None
    return None


def _branch_format_error(branch: str) -> str:
    """The shared refusal for an issue-family branch name missing ``<N>-<slug>``.

    Same rule and wording as the vrg-commit Check-4 guard (both read from
    lib.branch_names), so a branch rejected at creation and one rejected at
    commit read identically (issue #2550).
    """
    return f"branch name must include a repo issue number ({branch}). {branch_names.FORMAT_HINT}"


def _scratch_branch_refusal(branch: str) -> str | None:
    """Refuse a malformed ``scratch/`` branch name; None when it is well formed.

    A scratch branch is not an issue branch, so there is no issue lookup and no
    directory lockstep. Its only creation rule is the scratch form, read from
    lib.branch_names so it matches the vrg-commit guard.
    """
    if branch_names.parse_scratch_branch(branch) is not None:
        return None
    return f"scratch branch name is not well formed ({branch}). {branch_names.SCRATCH_FORMAT_HINT}"


def _check_worktree_add(args: list[str]) -> str | None:
    """Reject a ``worktree add`` that violates the work-unit conventions.

    Two invariants, both required for the ``issue -> branch -> worktree`` chain
    to thread one identifier (issue #2550):

    1. **Anchoring (#1922).** The new worktree's resolved path must be a direct
       child of ``<main_worktree_root>/.worktrees/``. This rejects a relative
       path resolved from inside another worktree (the nesting bug) and any
       absolute or ``../`` path that escapes the canonical container.
    2. **Branch/directory lockstep (#2550).** When ``-b``/``-B`` creates an
       issue-family branch, the branch must be a well-formed ``<type>/<N>-<slug>``
       and the directory must be the ``issue-<N>-<slug>`` derived from it — so the
       directory name, branch name, and issue number never diverge at the source.

    When the main worktree root cannot be resolved (not in a repo), the guard is
    skipped so git reports its own error rather than this layer masking it.
    """
    path = _parse_worktree_add_path(args)
    if path is None:
        return None
    try:
        root = main_worktree_root()
    except subprocess.CalledProcessError, OSError:
        return None
    target = Path(path)
    if not target.is_absolute():
        target = Path.cwd() / target
    target = target.resolve()
    canonical = (root / ".worktrees").resolve()
    if target.parent != canonical:
        return (
            f"worktree add target must be a direct child of {canonical} "
            f"(it resolved to {target}). Run the command from the project root "
            f"with a relative path like .worktrees/issue-<N>-<slug>; never create "
            f"a worktree from inside another worktree."
        )

    # Branch/directory lockstep: only when -b/-B creates an issue-family branch.
    # A worktree adopting an existing branch (no -b), or creating a release/*
    # branch, carries no issue number and is left untouched. A scratch/ branch
    # gets the scratch-form check only: it is not an issue branch.
    new_branch = _parse_new_branch(("-b", "-B"), args)
    if new_branch is not None and branch_names.is_scratch_branch(new_branch):
        return _scratch_branch_refusal(new_branch)
    if new_branch is None or not branch_names.requires_issue_number(new_branch):
        return None
    if not branch_names.is_valid_issue_branch(new_branch):
        return _branch_format_error(new_branch)
    expected = branch_names.expected_worktree_dirname(new_branch)
    if target.name != expected:
        return (
            f"worktree directory name '{target.name}' does not match branch "
            f"'{new_branch}'. Use '.worktrees/{expected}' so the directory, "
            f"branch, and issue number stay in lockstep (issue #2550)."
        )
    return _check_issue_is_open_task(new_branch)


def _fetch_worktree_start(args: list[str]) -> int:
    """Fetch a remote-tracking start point before ``worktree add`` creates from it.

    When the start point is ``origin/<branch>``, run ``git fetch origin <branch>``
    so the new worktree starts from the current remote ref, not a stale one
    (#5552). Returns 0 when there is nothing to fetch or the fetch succeeded.
    On a failed fetch it shows the fetch's error and returns its non-zero code;
    the caller then refuses the add, so no worktree or branch is created. The
    ref is never used as it stands after a failed fetch.

    Any other start point (a SHA, a local branch, or none) is left alone.
    """
    start = _parse_worktree_add_start(args)
    if start is None or not start.startswith("origin/"):
        return 0
    branch = start.removeprefix("origin/")
    try:
        env = _remote_env("fetch", [])
    except ForgeCredentialError as exc:
        print(f"vrg-git: worktree add is refused: {exc}", file=sys.stderr)
        return 1
    result = _run_network_with_retry(["fetch", "origin", branch], env)
    if result.returncode == 0:
        return 0
    if result.stdout:
        sys.stdout.write(result.stdout)
    if result.stderr:
        sys.stderr.write(result.stderr)
    print(
        f"vrg-git: worktree add is refused: git fetch origin {branch} failed, so "
        f"{start} may be stale and no worktree was created. Fix the fetch and retry.",
        file=sys.stderr,
    )
    return result.returncode


# `git branch` options that select a mode naming no new branch: listing (and the
# filters that imply it; -a/-r refuse a name), deleting, and upstream or
# description edits. Any one of them means the command creates nothing.
_BRANCH_NO_CREATE_LONG: set[str] = {
    "--list",
    "--all",
    "--remotes",
    "--verbose",
    "--show-current",
    "--contains",
    "--no-contains",
    "--merged",
    "--no-merged",
    "--points-at",
    "--delete",
    "--set-upstream-to",
    "--unset-upstream",
    "--edit-description",
}
_BRANCH_NO_CREATE_SHORT: set[str] = set("lavrdDu")
# Rename (-m/-M/--move) and copy (-c/-C/--copy) take ``[<old>] <new>``.
_BRANCH_RENAME_LONG: set[str] = {"--move", "--copy"}
_BRANCH_RENAME_SHORT: set[str] = set("mMcC")
# Short flags whose remaining cluster characters are their value, not flags.
_BRANCH_SHORT_WITH_VALUE: set[str] = set("tu")
# Long options that consume the following token as their value.
_BRANCH_VALUE_OPTS: set[str] = {"--sort", "--format"}


def _parse_branch_create(args: list[str]) -> str | None:
    """Return the branch name ``git branch *args*`` brings into being, or None.

    Three forms name a new branch: ``branch [-f] <name> [<start>]``, a copy
    (``-c``/``-C``/``--copy``) and a rename (``-m``/``-M``/``--move``), whose
    new name is the last of ``[<old>] <new>``. A rename is covered because
    renaming a branch *to* an issue-branch name makes that branch as surely as
    creating it; a rename to a non-issue name is unaffected. Every other form
    (listing, deleting, upstream and description edits, ``--show-current``)
    names no new branch and returns None.
    """
    positionals: list[str] = []
    rename = False
    skip_next = False
    after_separator = False
    for arg in args:
        if skip_next:
            skip_next = False
            continue
        if after_separator or not arg.startswith("-"):
            positionals.append(arg)
            continue
        if arg == "--":
            after_separator = True
            continue
        if arg.startswith("--"):
            name = arg.split("=", 1)[0]
            if name in _BRANCH_NO_CREATE_LONG:
                return None
            if name in _BRANCH_RENAME_LONG:
                rename = True
            elif arg in _BRANCH_VALUE_OPTS:
                skip_next = True
            continue
        for char in arg[1:]:
            if char in _BRANCH_NO_CREATE_SHORT:
                return None
            if char in _BRANCH_RENAME_SHORT:
                rename = True
            if char in _BRANCH_SHORT_WITH_VALUE:
                break
    if not positionals:
        return None
    return positionals[-1] if rename else positionals[0]


def _check_new_branch_name(subcmd: str, args: list[str]) -> str | None:
    """Reject ``checkout -b``/``switch -c``/``branch`` making a bad issue branch.

    Extends the issue-number rule to the other creation paths the worktree
    convention allows inside a secondary worktree, so a non-conforming branch is
    caught at creation rather than only later at commit (issue #2550); ``branch
    <name>`` and its copy/rename forms no longer bypass it (issue #3606). A
    non-issue branch (e.g. ``release/*``), a plain checkout/switch of an
    existing branch, and the non-creating ``branch`` forms are left untouched.
    """
    if subcmd == "branch":
        new_branch = _parse_branch_create(args)
    else:
        create_flags = {"checkout": ("-b", "-B"), "switch": ("-c", "-C")}.get(subcmd)
        if create_flags is None:
            return None
        new_branch = _parse_new_branch(create_flags, args)
    if new_branch is not None and branch_names.is_scratch_branch(new_branch):
        return _scratch_branch_refusal(new_branch)
    if new_branch is None or not branch_names.requires_issue_number(new_branch):
        return None
    if not branch_names.is_valid_issue_branch(new_branch):
        return _branch_format_error(new_branch)
    return _check_issue_is_open_task(new_branch)


# A failed issue read, in any of the shapes the gh boundary raises: gh exiting
# non-zero (incl. GitHubAPIError), gh not runnable, unparseable JSON
# (JSONDecodeError is a ValueError), or no App token for the repo's owner.
_ISSUE_READ_ERRORS = (
    subprocess.CalledProcessError,
    OSError,
    ValueError,
    github.NoInstallationError,
    github.AppAuthError,
)


def _check_issue_is_open_task(branch: str) -> str | None:
    """Refuse an issue branch whose ``<N>`` is not an open task (#3592).

    For a well-formed ``<type>/<N>-<slug>`` *branch*, the issue ``<N>``, read
    from the current repo, must be open and carry neither the ``epic`` nor the
    ``archive`` label: a branch is one task's single PR, and an epic or archive
    is never closed by a PR (#2842). Refusing here stops the work at its source
    rather than at report-ready or submit, after it is built. Any other branch
    name is not this convention's and is left alone (no lookup).

    The task must also be opened by a trusted author (epic
    vergil-project/.github#1467, spec §5.3): an outsider-opened issue is a
    stop, refused with the trust layer's metadata-only message. One ``gh issue
    view`` reads state and labels together; only an open task is then read
    through the trust layer (:func:`_check_issue_opener`). Fail closed: a
    failed or malformed read refuses with the reason and never passes as "a
    task".
    """
    parsed = branch_names.parse_issue_branch(branch)
    if parsed is None:
        return None
    number = parsed.number
    try:
        forge_slug = _forge_issue_repo()
    except _ISSUE_READ_ERRORS as exc:
        return _issue_read_refusal(branch, number, str(exc).strip() or type(exc).__name__)
    if forge_slug is not None:
        return _check_forge_issue_is_open_task(branch, forge_slug, number)
    try:
        raw = github.read_json("issue", "view", number, "--json", "state,labels")
    except _ISSUE_READ_ERRORS as exc:
        return _issue_read_refusal(branch, number, str(exc).strip() or type(exc).__name__)
    if not isinstance(raw, dict):
        return _issue_read_refusal(branch, number, f"unexpected response {raw!r}")
    labels = {str(label.get("name", "")) for label in _as_label_list(raw.get("labels"))}
    kind = epics.non_task_kind_of_labels(labels)
    if kind is not None:
        return epics.non_task_refusal_message(branch, f"#{number}", kind)
    if raw.get("state") != "OPEN":
        return (
            f"{branch} (#{number}) is not an open issue (state: {raw.get('state')}); "
            "a branch carries an open task's work. Reopen the issue, or create a "
            "new task and use its number."
        )
    return _check_issue_opener(branch, number)


def _forge_issue_repo() -> str | None:
    """The forge ``owner/repo`` of the current clone's ``origin``, or ``None`` off the forge.

    A forge ``origin`` that names no single ``owner/repo`` raises
    :class:`ValueError`, so the caller refuses (fail closed): the issue cannot
    be read from a repository that cannot be named.
    """
    forge = forge_access.configured_forge_origin()
    if forge is None or forge_access.forge_origin_for(Path.cwd()) is None:
        return None
    origin_url = _git_read("remote", "get-url", "origin")
    repo = forge_access.forge_repo(origin_url, forge)
    if repo is None:
        raise ValueError(f"origin {origin_url!r} names no one repository on the forge")
    return repo


_FORGE_READ_ERRORS = (
    ForgejoError,
    ForgeCredentialError,
    TypeError,
    ValueError,
    KeyError,
    OSError,
)

# The forge account a migration records unattributed history under: content it
# holds without an ``original_author`` is of unknown authorship, never trusted.
_FORGE_MIGRATION_ACCOUNT = "migrator"


def _forge_issue_refusal(branch: str, ref: str, reason: str) -> str:
    """The refusal when forge issue *ref* cannot be read to vet *branch*."""
    return (
        f"cannot create {branch}: could not read forge issue {ref} to confirm it is "
        f"an open task, not an epic or archive ({reason}). Check that "
        f"'vrg-forge-issue read {ref}' works here (forge credential, network, and "
        "that the issue exists in this repo), then retry."
    )


def _check_forge_issue_is_open_task(branch: str, repo: str, number: str) -> str | None:
    """:func:`_check_issue_is_open_task` for a clone whose ``origin`` is on the forge.

    The issue is read through the forge client, and the same refusals apply:
    an epic or archive, an issue that is not open, a pull request in place of
    an issue, and an issue not opened by a trusted author. A failed read, or
    a malformed one, refuses with the forge's error and never passes as "a task".
    """
    owner, _, name = repo.partition("/")
    ref = epics.IssueRef(owner, name, int(number))
    try:
        found = forge_issues.get_issue(forge_client(), ref)
    except _FORGE_READ_ERRORS as exc:
        return _forge_issue_refusal(branch, ref.slug, str(exc).strip() or type(exc).__name__)
    if found.is_pull:
        return (
            f"cannot create {branch}: {ref.slug} is a pull request, not an issue; "
            "a branch carries an open task's work."
        )
    kind = epics.non_task_kind_of_labels(set(found.labels))
    if kind is not None:
        return epics.non_task_refusal_message(branch, ref.slug, kind)
    if found.state != "open":
        return (
            f"{branch} ({ref.slug}) is not an open issue (state: {found.state}); "
            "a branch carries an open task's work. Reopen the issue, or create a "
            "new task and use its number."
        )
    return _check_forge_issue_opener(branch, ref, found)


def _check_forge_issue_opener(
    branch: str, ref: epics.IssueRef, found: forge_issues.ForgeIssue
) -> str | None:
    """Refuse *branch* when forge issue *ref* was not opened by a trusted author.

    The opener is the GitHub author a migration recorded, else the forge
    account that holds the text; an item the migration account holds with no
    recorded author is of unknown authorship. The login must be one the
    trusted-authors configuration names (human, agent, or the org's automation
    App). The forge reports no account type, so only the login is judged. No
    configuration to judge by refuses too (fail closed).
    """
    try:
        authors = trust.load_trusted_authors()
    except (TrustedAuthorsNotConfiguredError, ValueError) as exc:
        return (
            f"cannot create {branch}: could not confirm who opened forge issue {ref.slug} "
            f"({exc}). A task's branch needs an issue opened by a trusted author."
        )
    login = trust.normalise_login(found.original_author or found.author)
    automation = trust.org_config(authors, ref.owner)
    trusted = login in (*authors.human, *authors.agents) or (
        automation is not None and login == automation.automation_app
    )
    unattributed = found.original_author is None and found.author == _FORGE_MIGRATION_ACCOUNT
    if trusted and not unattributed:
        return None
    return (
        f"cannot create {branch}: stopped before any write: forge issue {ref.slug} was "
        f"opened by an untrusted author ({login}). The human decides next."
    )


def _check_issue_opener(branch: str, number: str) -> str | None:
    """Refuse *branch* when issue #*number* was not opened by a trusted author.

    Only the author decides it, as for any tool pointed at an item: a trusted
    task with untrusted comments is a task. The refusal is the trust layer's
    stop message, metadata only. A read the layer cannot complete, or no
    trusted-authors configuration to judge by, refuses too (fail closed).
    """
    try:
        repo = github.current_repo()
        content = trust.read_issue(repo, int(number))
        opened = trust.outsider_opened(content)
    except _ISSUE_READ_ERRORS as exc:
        return _issue_read_refusal(branch, number, str(exc).strip() or type(exc).__name__)
    except (trust.TrustReadError, TrustedAuthorsNotConfiguredError) as exc:
        return (
            f"cannot create {branch}: could not confirm who opened issue #{number} "
            f"({exc}). A task's branch needs an issue opened by a trusted author."
        )
    if opened is None:
        return None
    stop = trust.UntrustedContentError(opened, "the issue was opened by an untrusted author")
    return f"cannot create {branch}: {stop}"


def _as_label_list(value: object) -> list[dict[str, object]]:
    """The label objects of a ``gh issue view --json labels`` payload."""
    if not isinstance(value, list):
        return []
    return [label for label in value if isinstance(label, dict)]


def _issue_read_refusal(branch: str, number: str, reason: str) -> str:
    """The refusal when issue #*number* cannot be read to vet *branch*."""
    return (
        f"cannot create {branch}: could not read issue #{number} to confirm it is "
        f"an open task, not an epic or archive ({reason}). Check that "
        f"'vrg-gh issue view {number}' works here (auth, network, and that the "
        "issue exists in this repo), then retry."
    )


def _current_worktree_root() -> Path | None:
    """Return the CWD's worktree root, or None when not resolvable.

    Used to locate ``.vergil/pr-workflow.json`` for the freeze check. A
    non-repo CWD (or any resolution failure) yields None so the push falls
    through to git's own error rather than this layer masking it.
    """
    result = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],  # noqa: S603, S607
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return None
    root = result.stdout.strip()
    return Path(root) if root else None


# Push flags that change only output/upstream bookkeeping, never *what* is
# pushed or how. Anything else (``--all``, ``--mirror``, ``--tags``,
# ``--delete``, ``--force-with-lease``, ``-o``, ...) keeps the frozen push
# refused — the reported-commit allowance is fail-closed (issue #3071).
_PUBLISH_SAFE_PUSH_FLAGS = frozenset(
    {"-u", "--set-upstream", "-q", "--quiet", "-v", "--verbose", "--progress", "--no-progress"}
)


def _pushes_only_branch_at_head(args: list[str], branch: str) -> bool:
    """Return True when ``git push *args`` publishes only *branch* at HEAD.

    Fail-closed parse: every flag must be in :data:`_PUBLISH_SAFE_PUSH_FLAGS`,
    there must be an explicit remote **and** at least one explicit refspec, and
    every refspec must take its source from HEAD/*branch* and land on *branch*
    — no ``+`` force, no other source commit or destination. A bare ``push``
    is refused because what it publishes depends on ``push.default`` config.
    """
    positionals: list[str] = []
    for arg in args:
        if arg.startswith("-"):
            if arg not in _PUBLISH_SAFE_PUSH_FLAGS:
                return False
        else:
            positionals.append(arg)
    if len(positionals) < 2:
        return False
    names = {branch, f"refs/heads/{branch}"}
    for refspec in positionals[1:]:
        src, sep, dst = refspec.partition(":")
        if src not in names | {"HEAD"}:
            return False
        if sep and dst not in names:
            return False
    return True


def _check_frozen_push(args: list[str]) -> str | None:
    """Return a refusal message when the current worktree's branch is frozen.

    A branch reported ready (``report-ready``) is done; advancing it with a push
    produces the reused-branch straggler (issue #1719). The human's
    ``vrg-submit-pr`` pushes via ``lib.git`` directly, not this wrapper, so this
    guard only stops an *agent* push of a frozen branch. Returns None (push
    allowed) when not frozen or when the worktree root cannot be resolved.

    One frozen push is allowed: publishing the branch at exactly the reported
    commit (HEAD == recorded ``head_sha``, on the recorded branch, with refspecs
    that push only that branch at HEAD). That push cannot move the branch past
    what ``report-ready`` recorded, so it is not drift — and it is what a relay
    ``vrg-submit-pr <branch>`` needs when the branch was not pushed before
    ``report-ready`` (issue #3071). A missing ``head_sha`` or unresolvable HEAD
    never qualifies.
    """
    root = _current_worktree_root()
    if root is None:
        return None
    check = freeze.check_worktree(root, action="advance this branch with a push")
    if check.read_error is not None:
        print(
            f"vrg-git: warning: could not read PR-workflow state ({check.read_error}); "
            "proceeding without a freeze check.",
            file=sys.stderr,
        )
    if not check.frozen:
        return None
    branch = check.publishable_branch
    if branch is None:
        return check.message
    if _pushes_only_branch_at_head(args, branch):
        print(
            "vrg-git: branch is frozen, but HEAD is exactly the reported commit; "
            "allowing this push (it publishes the reported commit, not new work).",
            file=sys.stderr,
        )
        return None
    return (
        f"{check.message}\n\n"
        "HEAD is still exactly the reported commit, so publishing it is allowed —\n"
        "but only with an explicit push of this branch:\n"
        f"  vrg-git push -u origin {branch}"
    )


# -- the open-PR and release-lock push refusal (spec §5.4, epic .github#1664) --

#: Every ref under this prefix (the lock, ``refs/vergil/release-lock-history``
#: and every ``refs/vergil/release-lock-arming/*`` ref) is written only by the
#: tooling, through ``lib.git``; a push to one through vrg-git is always refused.
_RELEASE_LOCK_PREFIX = "refs/vergil/release-lock"

#: Every ref under this prefix (the repo ownership record and its history, spec §5.1 of epic
#: vergil-project/.github#1818) is written only by the ownership tool, through ``lib.git``; a
#: push to one through vrg-git is always refused, a delete included.
_REPO_OWNER_PREFIX = "refs/vergil/repo-owner"

# Push options that take no value and never push a ref no refspec names.
_PUSH_PLAIN_FLAGS = frozenset(
    {
        "-u",
        "--set-upstream",
        "-q",
        "--quiet",
        "-v",
        "--verbose",
        "--progress",
        "--no-progress",
        "-n",
        "--dry-run",
        "--porcelain",
        "--atomic",
        "--no-atomic",
        "--verify",
        "--no-verify",
        "--tags",
        "--follow-tags",
        "--no-follow-tags",
        "--thin",
        "--no-thin",
        "-4",
        "--ipv4",
        "-6",
        "--ipv6",
        "--signed",
        "--no-signed",
        "--force-with-lease",
        "--no-force-with-lease",
        "--force-if-includes",
        "--no-force-if-includes",
        "--no-recurse-submodules",
    }
)
# Push options whose value is the next token unless attached with ``=``.
_PUSH_VALUE_OPTIONS = frozenset(
    {"-o", "--push-option", "--receive-pack", "--exec", "--repo", "--recurse-submodules"}
)
# Push options that take a value only when it is attached with ``=``.
_PUSH_ATTACHED_OPTIONS = frozenset({"--signed", "--force-with-lease"})
# Options that push refs no refspec names, so their destinations cannot be judged.
_PUSH_UNJUDGEABLE = frozenset({"--all", "--branches", "--mirror", "--prune"})
# The only submodule modes that push nothing in another repository.
_PUSH_SUBMODULE_SAFE = frozenset({"check", "no"})
# Short push flags, without a value, that may be clustered (``-uq``).
_PUSH_SHORT_PLAIN = frozenset("uqvnd46")


@dataclass(frozen=True)
class _PushArgs:
    """What a ``git push`` command line names.

    *repository* is the remote or URL (``None`` for the default). Each of
    *refspecs* is ``(source, destination)``, the destination ``None`` when
    the refspec names only a source and an empty source a delete. *leases*
    holds the ref of each ``--force-with-lease=<ref>[:<expect>]``.
    """

    repository: str | None
    refspecs: tuple[tuple[str, str | None], ...]
    leases: tuple[str, ...]


def _push_option(arg: str, rest: list[str]) -> tuple[str, str, int] | None:
    """``(name, value, tokens used from rest)`` of a value-taking push option, else None."""
    if arg.startswith("-o") and arg != "-o":
        return "-o", arg[2:], 0
    name, sep, value = arg.partition("=")
    if name not in _PUSH_VALUE_OPTIONS or (sep and name == "-o"):
        return None
    if sep:
        return name, value, 0
    if not rest:
        return name, "", -1
    return name, rest[0], 1


def _parse_push_args(args: list[str]) -> _PushArgs | str:  # noqa: C901, PLR0911, PLR0912
    """Parse ``git push *args*``, or say why its destinations cannot be told.

    Fail-closed: an option it does not know, an option that pushes refs no
    refspec names (``--all``, ``--mirror``, ``--prune``), a submodule mode
    that pushes in another repository and a refspec it cannot read are
    refused, never guessed at.
    """
    positionals: list[str] = []
    leases: list[str] = []
    repo_option: str | None = None
    delete = False
    index = 0
    while index < len(args):
        arg = args[index]
        index += 1
        if arg == "--":
            positionals.extend(args[index:])
            break
        if not arg.startswith("-") or arg == "-":
            positionals.append(arg)
            continue
        if arg in _PUSH_UNJUDGEABLE:
            return f"push {arg} pushes refs no refspec names, so vrg-git cannot judge them"
        if arg in ("-d", "--delete"):
            delete = True
            continue
        if arg in _PUSH_PLAIN_FLAGS:
            continue
        name, sep, value = arg.partition("=")
        if sep and name in _PUSH_ATTACHED_OPTIONS:
            if name == "--force-with-lease":
                leases.append(value.partition(":")[0])
            continue
        option = _push_option(arg, args[index:])
        if option is not None:
            name, value, used = option
            if used < 0:
                return f"push {arg} needs a value"
            index += used
            if name == "--repo":
                repo_option = value
            if name == "--recurse-submodules" and value not in _PUSH_SUBMODULE_SAFE:
                return (
                    f"push --recurse-submodules={value} pushes in another repository, "
                    "so vrg-git cannot judge it"
                )
            continue
        if not arg.startswith("--") and set(arg[1:]) <= _PUSH_SHORT_PLAIN:
            delete = delete or "d" in arg
            continue
        return f"push {arg} is not an option vrg-git can judge a push with"
    repository = positionals[0] if positionals else repo_option
    refspecs: list[tuple[str, str | None]] = []
    words = positionals[1:]
    index = 0
    while index < len(words):
        word = words[index]
        index += 1
        if word == "tag" and not delete:
            if index >= len(words):
                return "push refspec 'tag' needs a tag name"
            refspecs.append((f"refs/tags/{words[index]}", f"refs/tags/{words[index]}"))
            index += 1
            continue
        parsed = _parse_refspec(word, delete=delete)
        if isinstance(parsed, str):
            return parsed
        refspecs.append(parsed)
    return _PushArgs(repository=repository, refspecs=tuple(refspecs), leases=tuple(leases))


def _parse_refspec(refspec: str, *, delete: bool) -> tuple[str, str | None] | str:
    """``(source, destination)`` of one push *refspec*, or why it cannot be read.

    A delete (``:<dst>``, or any refspec under ``--delete``) has an empty
    source. A refspec naming only a source has the destination ``None``. A
    wildcard, a negative or matching refspec, more than one ``:`` and an
    empty destination cannot be read.
    """
    unreadable = f"push refspec '{refspec}' cannot be parsed, so vrg-git cannot judge it"
    spec = refspec.removeprefix("+")
    if not spec or spec.startswith("^") or "*" in spec or spec.count(":") > 1 or spec == ":":
        return unreadable
    src, sep, dst = spec.partition(":")
    if delete:
        return unreadable if sep or spec != refspec else ("", src)
    if sep and not dst:
        return unreadable
    return (src, dst) if sep else (src, None)


def _ref_candidates(name: str) -> set[str]:
    """Every full ref name git may resolve the short or full ref *name* to."""
    if name.startswith("refs/"):
        return {name}
    return {name, f"refs/{name}", f"refs/tags/{name}", f"refs/heads/{name}"}


def _branch_candidates(name: str) -> set[str]:
    """Every branch name the destination *name* may be (none for a non-branch ref)."""
    if name.startswith("refs/heads/"):
        return {name.removeprefix("refs/heads/")}
    if name.startswith("refs/"):
        return set()
    found = {name}
    if name.startswith("heads/"):
        found.add(name.removeprefix("heads/"))
    return found


def _lock_refusal(names: list[str]) -> str | None:
    """Refuse when any of *names* may be a ref under ``refs/vergil/release-lock``."""
    for name in names:
        if any(ref.startswith(_RELEASE_LOCK_PREFIX) for ref in _ref_candidates(name)):
            return (
                f"vrg-git: the push to {name} is refused: refs under {_RELEASE_LOCK_PREFIX} "
                "(the release lock, its history and its arming refs) are written only by "
                "the tooling, never by a push through vrg-git. There is no bypass."
            )
    return None


def _could_name_owner_ref(ref: str) -> bool:
    """Whether *ref* may be, or may glob to, a ref under ``refs/vergil/repo-owner``.

    A wildcard is judged by its literal head: ``:refs/vergil/*`` deletes every ref under
    ``refs/vergil/``, the ownership refs among them, so its head is a prefix of the owner ref.
    """
    if ref.startswith(_REPO_OWNER_PREFIX):
        return True
    if "*" in ref:
        return _REPO_OWNER_PREFIX.startswith(ref.split("*", 1)[0])
    return False


def _owner_refusal(names: list[str]) -> str | None:
    """Refuse when any of *names* may be a ref under ``refs/vergil/repo-owner``."""
    for name in names:
        if any(_could_name_owner_ref(ref) for ref in _ref_candidates(name)):
            return (
                f"vrg-git: the push to {name} is refused: refs under {_REPO_OWNER_PREFIX} "
                "(the repo ownership record and its history) are written only by the "
                "tooling, never by a push through vrg-git. There is no bypass."
            )
    return None


def _git_read(*args: str, ok: tuple[int, ...] = (0,)) -> str:
    """Stripped stdout of a local ``git *args`` read.

    An exit status outside *ok* raises :class:`subprocess.CalledProcessError`,
    which the caller turns into a refusal (it never reads as an empty answer).
    """
    result = subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode not in ok:
        raise subprocess.CalledProcessError(
            result.returncode, result.args, output=result.stdout, stderr=result.stderr
        )
    return result.stdout.strip()


def _current_branch() -> str | None:
    """The checked-out branch, or None on a detached HEAD."""
    branch = _git_read("symbolic-ref", "-q", "--short", "HEAD", ok=(0, 1))
    return branch or None


def _remote_push_refspecs(remote: str) -> list[str]:
    """``remote.<remote>.push``, which changes where a source-only refspec lands."""
    return _git_read("config", "--get-all", f"remote.{remote}.push", ok=(0, 1)).split()


def _bare_push_destination(repository: str | None) -> tuple[str, str] | str:
    """``(remote, destination ref)`` a bare push resolves to, or why it cannot be told.

    The current branch's push target (``@{push}``), falling back to its
    upstream. A push that may also push other refs (``remote.<r>.push`` set,
    ``push.default=matching``) cannot be judged by one destination and is
    refused, as is one named to a remote other than the one it resolves to.
    """
    branch = _current_branch()
    if branch is None:
        return "a bare push on a detached HEAD has no destination vrg-git can judge"
    fields = _git_read(
        "for-each-ref",
        "--format=%(push)%00%(push:remotename)%00%(upstream)%00%(upstream:remotename)"
        "%00%(upstream:remoteref)",
        f"refs/heads/{branch}",
    ).split("\0")
    if len(fields) != 5:  # noqa: PLR2004
        return f"the push target of {branch} cannot be read"
    push_ref, push_remote, up_tracking, up_remote, up_ref = fields
    resolved: tuple[str, str] | None = None
    if push_ref and push_ref == up_tracking and up_remote and up_ref:
        # It pushes to its upstream (push.default upstream, or simple with
        # the same name): the destination is the upstream's own ref.
        resolved = (up_remote, up_ref)
    elif push_ref and push_remote:
        # Otherwise @{push} is the branch of the same name (current, simple).
        resolved = (push_remote, f"refs/heads/{branch}")
    elif up_remote and up_ref:
        resolved = (up_remote, up_ref)
    if resolved is None:
        return f"{branch} has no push target or upstream, so a bare push has no destination"
    if repository is not None and repository != resolved[0]:
        return f"a bare push to {repository} does not go to {branch}'s push remote {resolved[0]}"
    if _remote_push_refspecs(resolved[0]):
        return f"remote.{resolved[0]}.push is set, so a bare push may push other refs too"
    if _git_read("config", "--get", "push.default", ok=(0, 1)) == "matching":
        return "push.default is matching, so a bare push pushes every matching branch"
    return resolved


def _forge_clone_origin(origin_url: str) -> str | None:
    """The forge's origin when *origin_url* (a clone's ``origin``) is on the forge, else None."""
    forge = forge_access.configured_forge_origin()
    return forge if forge is not None and origin_url.startswith(forge) else None


def _push_target_refusal(remote: str | None) -> str | None:
    """Refuse a push that may go anywhere but origin's GitHub (or forge) repository.

    For a forge ``origin`` the repository is the forge's ``owner/repo`` and
    every push URL must name that same one.

    The open-PR lookup reads origin's repository, so the push is judged
    only when it goes there. Its repository must be a configured remote,
    never a URL typed on the command line, and every push URL of that
    remote, as git itself resolves it (remote get-url --push --all,
    with any insteadOf and pushInsteadOf rewrite applied, from the
    environment's config too), must be origin's repository on GitHub. A
    local path is refused like any other target: what vrg-git takes for a
    path may be a URL to git, so no target escapes the lookup.
    """
    remote = remote or "origin"
    if remote not in _git_read("remote").split():
        return (
            f"vrg-git: the push to {remote} is refused: name a configured remote (origin), "
            "not a URL or path, so vrg-git can judge where it goes."
        )
    origin_url = _git_read("remote", "get-url", "origin")
    urls = _git_read("remote", "get-url", "--push", "--all", remote).splitlines()
    forge = _forge_clone_origin(origin_url)
    if forge is not None:
        forge_origin = forge_access.forge_repo(origin_url, forge)
        if (
            forge_origin is None
            or not urls
            or any(forge_access.forge_repo(u, forge) != forge_origin for u in urls)
        ):
            return (
                f"vrg-git: the push to {remote} is refused: it does not push only to origin's "
                "forge repository, so vrg-git cannot tell whether its destination is an open "
                "PR's branch."
            )
        return None
    origin = github.github_remote_repo(origin_url)
    if origin is None or not urls or any(github.github_remote_repo(u) != origin for u in urls):
        return (
            f"vrg-git: the push to {remote} is refused: it does not push only to origin's "
            "GitHub repository, so vrg-git cannot tell whether its destination is an open "
            "PR's branch."
        )
    return None


def _resolve_destinations(spec: _PushArgs) -> tuple[str | None, list[str]] | str:
    """The remote and every destination ref name the push writes, or why they cannot be told."""
    if not spec.refspecs:
        found = _bare_push_destination(spec.repository)
        if isinstance(found, str):
            return found
        return found[0], [found[1]]
    remote = spec.repository
    configured = remote is not None and bool(_remote_push_refspecs(remote))
    dests: list[str] = []
    for src, dst in spec.refspecs:
        if dst is not None:
            dests.append(dst)
        elif configured:
            return f"remote.{remote}.push is set, so '{src}' alone may land on another ref"
        elif src in ("HEAD", "@"):
            branch = _current_branch()
            if branch is None:
                return f"'{src}' on a detached HEAD has no destination vrg-git can judge"
            dests.append(f"refs/heads/{branch}")
        else:
            dests.append(src)
    return remote, dests


def _open_pr_refusal(branches: set[str]) -> str | None:
    """Refuse when any of *branches* is the branch of an open PR into ``develop``."""
    for branch in sorted(branches):
        try:
            pr_url = pr_path.open_develop_pr_url(branch)
        except pr_path.PRPathError as exc:
            return (
                f"vrg-git: the push is refused: it cannot be told whether {branch} is the "
                f"branch of an open PR into develop ({exc}). Fix the cause and push again."
            )
        if pr_url is not None:
            return (
                f"vrg-git: a plain push to {branch} is refused: it is the branch of an open PR "
                f"into develop ({pr_url}). Every new head of an open PR goes through the one PR "
                "path, which judges it before it pushes it: push it with `vrg-submit-pr --push` "
                "(add --force-with-lease for a rebased head)."
            )
    return None


def _forge_open_pr_refusal(branches: set[str], repo: str) -> str | None:
    """Refuse when any of *branches* is the head of an open PR into ``develop`` on the forge.

    The lookup goes through the forge client and fails closed: a lookup that
    fails, or a branch with several open PRs, refuses the push.
    """
    try:
        found = pulls.open_pulls(forge_client(), repo, base="develop")
    except (ForgejoError, ForgeCredentialError, TypeError, ValueError) as exc:
        return (
            "vrg-git: the push is refused: it cannot be told whether the branch is the "
            f"branch of an open PR into develop ({exc}). Fix the cause and push again."
        )
    for branch in sorted(branches):
        matching = [pr for pr in found if pr.head == branch]
        if len(matching) > 1:
            numbers = ", ".join(f"#{pr.number}" for pr in matching)
            return (
                f"vrg-git: the push is refused: {branch} has {len(matching)} open PRs into "
                f"develop ({numbers})."
            )
        if matching:
            return (
                f"vrg-git: a push to {branch} is refused: it is the branch of an open PR "
                f"into develop ({matching[0].url}). vrg-git does not push to an open PR's "
                "branch on the forge."
            )
    return None


def _check_push_destinations(args: list[str]) -> str | None:
    """Refuse a push to a release-lock ref or to an open develop PR's branch (spec §5.4).

    Every destination the push's refspecs name is judged, not only the
    current branch's, and a bare push by the destination it resolves to. A
    push under ``refs/vergil/release-lock`` is always refused, a delete and a
    lease create included. A push to the branch of an open PR into
    ``develop`` is refused, naming ``vrg-submit-pr --push``. There is no
    bypass (no environment variable, flag or marker), and it fails closed:
    when the refspecs or the state it judges by cannot be read, it refuses,
    naming why. The path's own push goes through ``lib.git``, never here.
    """
    spec = _parse_push_args(args)
    if isinstance(spec, str):
        return f"vrg-git: the push is refused: {spec}."
    named = [dst if dst is not None else src for src, dst in spec.refspecs]
    written = named + [lease for lease in spec.leases if lease]
    lock = _lock_refusal(written)
    if lock is not None:
        return lock
    owner = _owner_refusal(written)
    if owner is not None:
        return owner
    return _check_open_pr_push(spec)


def _check_open_pr_push(spec: _PushArgs) -> str | None:
    """Resolve *spec*'s destinations and refuse one that is an open develop PR's branch."""
    try:
        resolved = _resolve_destinations(spec)
        if isinstance(resolved, str):
            return f"vrg-git: the push is refused: {resolved}."
        remote, dests = resolved
        lock = _lock_refusal(dests)
        if lock is not None:
            return lock
        owner = _owner_refusal(dests)
        if owner is not None:
            return owner
        branches: set[str] = set()
        for dst in dests:
            branches |= _branch_candidates(dst)
        if not branches:
            return None
        elsewhere = _push_target_refusal(remote)
        origin_url = _git_read("remote", "get-url", "origin")
        forge = _forge_clone_origin(origin_url)
    except (subprocess.CalledProcessError, OSError) as exc:
        return (
            f"vrg-git: the push is refused: its destination could not be read ({error_text(exc)})."
        )
    if elsewhere is not None:
        return elsewhere
    if forge is not None:
        # The push-target check above refused unless origin names one forge repository.
        repo = cast("str", forge_access.forge_repo(origin_url, forge))
        return _forge_open_pr_refusal(branches, repo)
    return _open_pr_refusal(branches)


def _run_network_with_retry(
    argv: list[str], env: dict[str, str] | None
) -> subprocess.CompletedProcess[str]:
    """Run ``git *argv`` capturing output, retrying transient GitHub failures.

    Returns the final attempt's ``CompletedProcess``. Network ops are captured
    (not streamed) so their stderr can be inspected for retryable transients —
    GitHub 502s, SSH-backend blips rejecting a valid key. Every retry is
    announced on stderr so a genuinely non-transient failure (a real auth error,
    a missing repo) still surfaces before the final result — no silent masking
    (#2835).

    A ``fetch`` that loses a ref-lock race is retried under its own budget,
    :data:`LOCK_RACE_RETRIES`, as :func:`vergil_tooling.lib.git._retry_network`
    does; the final failing result is returned unchanged (#5431).
    """
    subcommand = argv[0]
    if subcommand == "fetch":
        # Pin the locale so the ref-lock race message is the English text
        # is_fetch_ref_lock_race matches (#5431).
        env = {**(os.environ if env is None else env), "LC_ALL": "C"}
    network_retries = 0
    lock_race_retries = 0
    while True:
        result = subprocess.run(  # noqa: S603
            ["git", *argv],  # noqa: S607
            check=False,
            env=env,
            capture_output=True,
            text=True,
        )
        if result.returncode == 0:
            return result
        if is_fetch_ref_lock_race(subcommand, result.returncode, result.stderr):
            if lock_race_retries == LOCK_RACE_RETRIES:
                return result
            delay = retry.compute_delay(lock_race_retries)
            lock_race_retries += 1
            sys.stderr.write(
                f"vrg-git {subcommand}: ref-lock race (another fetch moved a ref), retrying in "
                f"{delay:.1f}s (attempt {lock_race_retries}/{LOCK_RACE_RETRIES + 1})\n"
            )
            time.sleep(delay)
            continue
        if network_retries == retry.MAX_RETRIES:
            return result
        exc = subprocess.CalledProcessError(
            result.returncode, ("git", *argv), output=result.stdout, stderr=result.stderr
        )
        if not retry.is_retryable(exc):
            return result
        delay = retry.compute_delay(network_retries)
        sys.stderr.write(
            f"vrg-git {subcommand}: transient GitHub failure, retrying in "
            f"{delay:.1f}s (attempt {network_retries + 1}/{retry.MAX_RETRIES + 1})\n"
        )
        network_retries += 1
        time.sleep(delay)


def _print_help() -> None:
    """Print vrg-git's own help — what the wrapper enforces before forwarding."""
    denied = ", ".join(sorted(_DENIED))
    print(
        "usage: vrg-git [-C <path>]... <subcommand> [args...]\n"
        "\n"
        "A safe git wrapper for agent sessions: it forwards to git only after\n"
        "enforcing policy, so it is not a drop-in replacement for git.\n"
        "\n"
        "-C <path> runs as if started in <path> (repeatable, each relative to\n"
        "the one before, as in git). It changes directory before any check,\n"
        "so every check below, and the org of the identity token, applies to\n"
        "the -C repo. No other global git option is accepted.\n"
        "\n"
        "What it enforces:\n"
        "  - Subcommand allowlist: read-only inspection commands plus a vetted\n"
        "    set of mutating ones (add, push, fetch, pull, clone, checkout,\n"
        "    switch, stash, merge, cherry-pick, rebase, reset, clean,\n"
        "    worktree add/list/remove).\n"
        "  - Read-only forms only: reflog (expire/delete denied);\n"
        "    symbolic-ref [-q|--quiet] [--short] <name> (setting a ref,\n"
        "    -d/--delete and -m are denied); remote [-v], remote get-url\n"
        "    [--push] [--all] <name> and remote show -n <name>...; config\n"
        "    --get/--get-all/--get-regexp/--list, config get <name> and\n"
        "    config list (every write is denied);\n"
        "    tag with no tag name or with a list flag (-l/--list, --contains,\n"
        "    --no-contains, --points-at, --merged, --no-merged).\n"
        f"  - Denied subcommands: {denied} (use vrg-commit for commits).\n"
        "  - Flag deny-list: push -f/--force, branch -D/--force; rebase -i\n"
        "    only with --autosquash; --force-with-lease is blocked on protected\n"
        "    branches (develop, main, release/*).\n"
        "  - Local rewrites: vrg-git protects origin, not the local checkout.\n"
        "    reset, clean, a pathspec checkout (checkout ., checkout -- <path>)\n"
        "    and rebase -i --autosquash run only on a branch that is neither\n"
        "    protected nor frozen; an unreadable PR-workflow state refuses them.\n"
        "  - Worktree convention: branch switches in the main worktree and\n"
        "    'worktree add' targets outside .worktrees/ are refused.\n"
        "  - Work-unit identifier: creating an issue-family branch (via\n"
        "    'worktree add -b', 'checkout -b', 'switch -c') requires the\n"
        "    <type>/<N>-<slug> form, and 'worktree add' requires the directory\n"
        "    to be the matching issue-<N>-<slug> (dir/branch stay in lockstep).\n"
        "    Issue <N> must be open and not an epic or archive; a failed issue\n"
        "    read refuses the branch.\n"
        "  - Freeze: a push or a local rewrite is refused once the branch was\n"
        "    reported ready\n"
        "    (vrg-pr-workflow report-ready); unfreeze deliberately to reopen it.\n"
        "  - Open PRs: a plain push to the branch of an open PR into develop is\n"
        "    refused (push it with vrg-submit-pr --push), judged on every\n"
        "    destination the refspecs name (a bare push by its @{push} target,\n"
        "    else its upstream); an unparseable refspec or a failed PR lookup\n"
        "    refuses it. A push under refs/vergil/release-lock is always refused.\n"
        "  - Identity: remote ops run with the GitHub App installation token for\n"
        "    the resolved identity mode (see vrg-whoami).\n"
        "\n"
        "Per-subcommand git help still forwards, e.g. 'vrg-git log --help'."
    )


if __name__ == "__main__":
    sys.exit(main())
