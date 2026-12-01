"""The design-review round record of ``epic-create``: clear a round's scratch copy, and find the orphans.

A design-review round's findings are kept in a scratch copy under
``build/.vergil-state/design-review/<M>/<ID>/`` in the docs repository's main
clone, until the round's comment is posted on the planning issue. The
subcommands:

- ``clear --issue owner/name#M --round ID`` removes that scratch copy, and only
  when a trusted round comment for ``ID`` is on the planning issue and none of
  the matching comments says the copy is kept. A round comment is one whose
  first line starts ``Design review: <stage> round <n>:``, so round 1 never
  matches round 10. With no matching comment the copy is kept, and the message
  says the comment must be posted and confirmed first. A copy that says it is
  kept (``scratch copy kept``) is kept until the human rules. When the round's
  directory is absent there is nothing to clear, and that is a note on stderr,
  not a failure. Only the round's own directory is removed; the ``<M>/`` seal
  and the other rounds are never touched. Each level down to the round must be
  a real directory, not a symlink, or the command refuses.
- ``orphans --issue owner/name#M --epic N --worktree PATH [--base REF]`` lists
  the docs-branch commits of ``REF..HEAD`` in the worktree whose subject starts
  ``docs(epic-<N>)``, that no trusted round comment names, and that were
  committed after the latest round comment. A round comment names a commit by
  a hex token of 7 to 40 characters that is a prefix of the commit's full SHA,
  full or short. A commit before the latest round comment is not an orphan,
  and with no round comment there are none (the tool cannot tell a round
  commit from any other without one). ``--base`` defaults to ``origin/develop``.
  Each orphan is printed on stdout, one line of SHA, commit time and subject,
  tab separated.

Exit codes: ``0`` success (for ``clear``, also an absent directory; for
``orphans``, no orphan), ``1`` a refusal or error (the reason on stderr),
``2`` a usage error, ``3`` the check found a problem: ``clear`` kept the copy
(nothing deleted) or ``orphans`` found a commit to show the human.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

from vergil_tooling.lib import git, github, trust
from vergil_tooling.lib.build_dir import BuildDirError
from vergil_tooling.lib.cli import cli_main
from vergil_tooling.lib.design_round import (
    Commit,
    DesignRoundError,
    Verdict,
    existing_round_dir,
    judge_round,
    orphan_commits,
    remove_round_dir,
)
from vergil_tooling.lib.merge_review import request as req
from vergil_tooling.lib.merge_review.state import StateDirError, check_round_id
from vergil_tooling.lib.rulings import RulingError, comments
from vergil_tooling.lib.trusted_authors import (
    TrustedAuthorsNotConfiguredError,
    load_trusted_authors,
)

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_PROBLEM = 3

_COMMAND = "vrg-design-round"
_DEFAULT_BASE = "origin/develop"
_POSITIVE = re.compile(r"[1-9][0-9]*")


@cli_main
def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "clear":
            return _clear(args)
        return _orphans(args)
    except req.RequestError as exc:
        print(f"{_COMMAND}: {exc}", file=sys.stderr)
        return exc.exit_code
    except subprocess.CalledProcessError as exc:
        print(f"{_COMMAND}: git failed (exit {exc.returncode}): {' '.join(exc.cmd)}", file=sys.stderr)
        return EXIT_ERROR
    except (
        DesignRoundError,
        RulingError,
        StateDirError,
        BuildDirError,
        TrustedAuthorsNotConfiguredError,
        trust.TrustReadError,
        OSError,
        ValueError,
    ) as exc:
        print(f"{_COMMAND}: {exc}", file=sys.stderr)
        return EXIT_ERROR


def _clear(args: argparse.Namespace) -> int:
    """Clear the round's scratch copy, or refuse and name what is missing."""
    repo, number = args.issue
    owner = repo.split("/", 1)[0]
    # The planning issue may live in a member repo; its directory is in the docs
    # repo's main clone, <owner>/.github (doctrine §1.5, §1.9, §2.7).
    req.check_clone_is_repo(owner, ".github", command=_COMMAND, what="the docs repo")
    with github.target_org(owner):
        path = existing_round_dir(git.main_worktree_root(), number, args.round)
        if path is None:
            print(
                f"{_COMMAND}: no scratch copy of round {args.round} for {repo}#{number}:"
                " nothing to clear",
                file=sys.stderr,
            )
            return EXIT_OK
        stream = comments.read_stream(repo, number, load_trusted_authors())
        verdict = judge_round(stream.comments, args.round)
        if verdict is Verdict.NO_COMMENT:
            print(
                f"{_COMMAND}: no trusted round {args.round} comment on {repo}#{number}."
                " Post the round comment and confirm it is listed before clearing."
                f" The scratch copy at {path} is the only copy of the round's findings,"
                " so nothing was removed.",
                file=sys.stderr,
            )
            return EXIT_PROBLEM
        if verdict is Verdict.KEPT:
            print(
                f"{_COMMAND}: the round {args.round} comment on {repo}#{number} says the"
                f" scratch copy at {path} is kept until the human rules, so nothing was"
                " removed.",
                file=sys.stderr,
            )
            return EXIT_PROBLEM
        remove_round_dir(path)
    print(f"{_COMMAND}: removed the scratch copy {path}", file=sys.stderr)
    return EXIT_OK


def _orphans(args: argparse.Namespace) -> int:
    """Print each round commit no round comment names, and refuse while there is one."""
    repo, number = args.issue
    owner = repo.split("/", 1)[0]
    with github.target_org(owner):
        stream = comments.read_stream(repo, number, load_trusted_authors())
    records = git.commit_records(args.base, "HEAD", repo=args.worktree)
    orphans = orphan_commits([Commit(*record) for record in records], stream.comments, args.epic)
    if not orphans:
        return EXIT_OK
    for commit in orphans:
        print(f"{commit.sha}\t{commit.committed_at}\t{commit.subject}")
    print(
        f"{_COMMAND}: {len(orphans)} docs-branch commit(s) of epic {args.epic} have no round"
        f" comment on {repo}#{number}. Stop: show the human each commit listed above, and do"
        " not reconstruct the round's findings from memory.",
        file=sys.stderr,
    )
    return EXIT_PROBLEM


def _issue_arg(value: str) -> tuple[str, int]:
    try:
        return comments.parse_issue_ref(value)
    except RulingError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _round_arg(value: str) -> str:
    try:
        check_round_id(value)
    except StateDirError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc
    return value


def _positive_arg(value: str) -> int:
    if _POSITIVE.fullmatch(value) is None:
        msg = f"must be a positive whole number, not {value!r}"
        raise argparse.ArgumentTypeError(msg)
    return int(value)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=_COMMAND,
        description=(
            "Clear a design-review round's scratch copy once its round comment is posted,"
            " and find the docs-branch round commits no round comment names."
        ),
        epilog="Exit codes: 0 success, 1 a refusal or error, 2 a usage error,"
        " 3 the check found a problem.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    clear = sub.add_parser(
        "clear",
        help="Remove a round's scratch copy, only after its trusted round comment is posted",
    )
    clear.add_argument(
        "--issue",
        required=True,
        type=_issue_arg,
        metavar="OWNER/NAME#M",
        help="the planning issue, owner/name#M",
    )
    clear.add_argument(
        "--round",
        required=True,
        type=_round_arg,
        metavar="ID",
        help="the round: S, P or A then digits, e.g. S2",
    )

    orphans = sub.add_parser(
        "orphans",
        help="List the docs-branch round commits that no round comment names",
    )
    orphans.add_argument(
        "--issue",
        required=True,
        type=_issue_arg,
        metavar="OWNER/NAME#M",
        help="the planning issue, owner/name#M",
    )
    orphans.add_argument(
        "--epic",
        required=True,
        type=_positive_arg,
        metavar="N",
        help="the epic number N, whose commits have subject docs(epic-N)",
    )
    orphans.add_argument(
        "--worktree",
        required=True,
        type=Path,
        metavar="PATH",
        help="the docs repo worktree whose commits are read",
    )
    orphans.add_argument(
        "--base",
        default=_DEFAULT_BASE,
        metavar="REF",
        help=f"the base of the range base..HEAD (default {_DEFAULT_BASE})",
    )
    return parser


if __name__ == "__main__":
    sys.exit(main())
