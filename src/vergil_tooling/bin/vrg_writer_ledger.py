"""The writer-commits ledger of ``issue-implement``: record the writer's commits, and check them.

The ledger is ``build/.vergil-state/issue-implement/<N>/writer-commits`` in
the task repository's main clone, one line per commit: its kind, its full
SHA and its subject, tab separated. The subcommands:

- ``add --issue owner/name#N --kind {writer,security-fix,rebase} --commit SHA
  [--commit SHA ...]`` appends a line for each commit; ``--issue`` may be given
  once, and a repeat is a usage error. Each subject is read
  from git, and every commit must be an ancestor of ``HEAD``. All commits are
  checked before any line is written. A line already on the ledger is skipped
  with a note on stderr, so a re-run is safe. Each line written is printed on
  stdout.
- ``check --issue owner/name#N [--issue owner/name#N ...] --base REF
  [--after-rebase]`` is the run's gate. Each named issue's ledger must exist (a
  missing ledger means the run must not continue). Every commit of ``REF..HEAD``
  must have its subject on the union of the named ledgers, matched by subject,
  never by SHA. ``--after-rebase`` also requires every subject of that union
  that is not a ``fixup!`` subject to appear exactly once in the range.

Both run in a clone or worktree of the issue's repository, as ``vrg-state-dir``
does, and resolve the ledger from the main clone. Each ``--issue`` reference's
owner/repo must match the clone's ``origin`` repo, on github.com or on the forge
when this machine has one: a clone of another repository is refused, naming both
repositories, and so is an ``origin`` that is neither or none. Nothing is created
by ``check``.

Exit codes: ``0`` success, ``1`` a refusal or error (the reason on stderr,
nothing on stdout), ``2`` a usage error.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from typing import TYPE_CHECKING

from vergil_tooling.lib import git
from vergil_tooling.lib.build_dir import BuildDirError
from vergil_tooling.lib.cli import cli_main
from vergil_tooling.lib.merge_review import request as req
from vergil_tooling.lib.merge_review.state import StateDirError
from vergil_tooling.lib.writer_ledger import (
    KINDS,
    TASK_KIND,
    LedgerError,
    append,
    check,
    commit_entry,
)

if TYPE_CHECKING:
    from pathlib import Path

EXIT_OK = 0
EXIT_ERROR = 1

_COMMAND = "vrg-writer-ledger"


@cli_main
def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "add":
            issue = req.parse_task_issue(args.issue)
            req.check_clone_is_issue_repo(issue, command=_COMMAND)
            main_root = git.main_worktree_root()
            return _add(main_root, issue.number, args.kind, args.commit)
        issues = _task_issues(args.issue)
        main_root = git.main_worktree_root()
        return _check(main_root, issues, args)
    except req.RequestError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return exc.exit_code
    except LedgerError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return EXIT_ERROR
    except subprocess.CalledProcessError as exc:
        print(f"ERROR: git failed (exit {exc.returncode}): {' '.join(exc.cmd)}", file=sys.stderr)
        return EXIT_ERROR
    except (BuildDirError, StateDirError, OSError, UnicodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return EXIT_ERROR


def _add(main_root: Path, issue: int, kind: str, revs: list[str]) -> int:
    """Validate every commit, then append their lines; print the lines written."""
    entries = [commit_entry(kind, rev) for rev in revs]
    written, skipped = append(main_root, issue, entries)
    for line in skipped:
        print(f"{_COMMAND}: already in the ledger, skipped: {line}", file=sys.stderr)
    for line in written:
        print(line)
    return EXIT_OK


def _task_issues(refs: list[str]) -> list[int]:
    """The issue numbers of *refs*, each checked to be in this clone's repository.

    A repeated issue is dropped, keeping the first occurrence's place, since
    checking one ledger twice changes nothing.
    """
    numbers: list[int] = []
    for ref in refs:
        issue = req.parse_task_issue(ref)
        req.check_clone_is_issue_repo(issue, command=_COMMAND)
        if issue.number not in numbers:
            numbers.append(issue.number)
    return numbers


def _check(main_root: Path, issues: list[int], args: argparse.Namespace) -> int:
    print(check(main_root, issues, args.base, after_rebase=args.after_rebase))
    return EXIT_OK


class _Once(argparse.Action):
    """Store the value, refusing a second occurrence of the option with a usage error."""

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: object,
        option_string: str | None = None,
    ) -> None:
        if getattr(namespace, self.dest, None) is not None:
            parser.error(f"{option_string} may be given only once")
        setattr(namespace, self.dest, values)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=_COMMAND,
        description=(
            "Record the writer's commits in the issue-implement ledger, and check that"
            " every commit of a run is on it."
        ),
        epilog="Exit codes: 0 success, 1 a refusal or error, 2 a usage error.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    add = sub.add_parser("add", help="Append a line for each commit, its subject read from git")
    add.add_argument(
        "--issue",
        required=True,
        action=_Once,
        help="The task issue, owner/name#N (given once; a repeat is a usage error)",
    )
    add.add_argument(
        "--kind",
        required=True,
        choices=KINDS,
        help="What the commits are: writer, security-fix or rebase",
    )
    add.add_argument(
        "--commit",
        required=True,
        action="append",
        metavar="SHA",
        help="A commit that is an ancestor of HEAD (repeat for each commit)",
    )

    check_cmd = sub.add_parser(
        "check",
        help=f"Refuse unless every commit of REF..HEAD is on the {TASK_KIND} ledger",
    )
    check_cmd.add_argument(
        "--issue",
        required=True,
        action="append",
        metavar="owner/name#N",
        help=(
            "A task issue, owner/name#N (repeat for each issue of a batch PR; the check"
            " reads the union of their ledgers)"
        ),
    )
    check_cmd.add_argument("--base", required=True, help="The base ref or SHA, REF..HEAD")
    check_cmd.add_argument(
        "--after-rebase",
        action="store_true",
        help="Also require every ledger subject that is not a fixup! subject to appear once",
    )
    return parser


if __name__ == "__main__":
    sys.exit(main())
