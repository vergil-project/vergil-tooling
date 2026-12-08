"""Non-review items on a task issue: the ``N0.<i>`` IDs of doctrine §1.7, assigned by the tool.

A non-review item is a finding left for the human on the task issue. Its ID
is assigned here, from the highest ``N0.<i>`` in the bodies of the issue's
trusted comments, plus one (``N0.1`` when there is none). The subcommands:

- ``next-id --issue owner/name#N`` prints the ID the next item would get.
  It is read-only.
- ``post --issue owner/name#N --item-file FILE [--item-file FILE ...] [--base SHA]``
  posts one comment with the items in file order, IDs running on from the
  next ID. Each file is either a JSON object, a tiered item
  ``{"tier": "A" | "B" | "C", "text": ..., "cites": ..., "recommend": ...}``,
  or a **legacy** item: any other content, its whole text an untiered item.
  Tier A and B items are settled, and the comment is headed
  ``Settled in the run``; Tier C and legacy items await a ruling, and the
  comment is headed ``Awaiting a ruling``. The comment carries a
  ``non-review-items`` machine record on its last line. ``--base`` names the
  revision whose ``CLAUDE.md`` a principle citation is checked against; it is
  needed when an item cites a principle. At least one ``--item-file`` is
  required, so an item is never posted without an ID.
- ``status --issue owner/name#N [--json]`` prints each non-review item and
  whether it is settled, and by what: a Tier A or B entry in a record (``tier-a``
  or ``driver``), a ``Human ruling:`` line on its ID (``human``), or a
  ``Recorded:`` line (``recorded``). Only records and those lines settle an item;
  prose never does. A corrected ruling is a ``Human ruling:`` line of the form
  ``<ID> <word>: <direction>. Supersedes: <comment-id>. <time>`` that names an
  earlier item-word ruling on the same ID; the newest ruling in such a chain
  counts. ``--json`` prints the items as a JSON list.
- ``tally --issue owner/name#N [--json] [--post]`` prints the task's tally line:
  the items by tier, the merge review's ``out-of-scope`` and ``defect`` findings,
  the human rulings by word and how many matched the recommendation. ``--json``
  prints the tally's fields as a JSON object; with ``--post`` it posts the line,
  or with ``--json`` the JSON after posting. ``--post`` posts the line exactly
  once, in the ``user`` identity mode only, and is refused, with nothing posted,
  while a ruling or ``Recorded:`` line is malformed (the tally would be incomplete).

``status`` refuses, with exit 1, a **legacy** comment (an ``Awaiting a ruling``
comment with no ``non-review-items`` record, posted before that record existed),
a malformed ``Human ruling:`` or ``Recorded:`` line, a non-review item ID in more
than one record, more than one item-word ruling on an ID with no supersedes link
between them, a supersedes that names no earlier item-word ruling on its ID, and a
malformed record;
the reason names the comment's ID (and the item ID, for a refusal of an ID), and for
a legacy comment the remedy: delete it and run the task again. ``tally`` counts a
legacy comment as ``legacy`` and goes on; it reports a malformed ruling or
``Recorded:`` line on stderr, counts it nowhere, and exits 1. It refuses, with
exit 1 and nothing posted, an item ID in more than one record, an unlinked
duplicate item-word ruling on an ID, or a supersedes that names no earlier ruling
on its ID.

A ``post`` is refused, with nothing posted, when an item file is unreadable or
empty, when an item starts with an ``N0.`` ID (the tool assigns the ID), when any
item holds an ``N0.S<i>`` security token (security items are never posted here;
their details stay in the terminal and only a count is posted), when a text is
not plain text, when a text has a line that imitates a ruling or a machine record,
when settled and awaiting items are mixed, and when the issue has an open ruling
exchange (the open request is named).

``post`` runs only in the ``user`` identity mode, as the derived agent login,
and posts exactly once. Every GitHub call is scoped to the issue's owner.

Exit codes: ``0`` success, ``1`` a refusal or error (the reason on stderr,
nothing posted), ``2`` a usage error, ``3`` ``status`` only: a non-review item
is not settled (the items are listed on stderr).
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

from vergil_tooling.lib import git, github, identity_mode, trust
from vergil_tooling.lib.cli import cli_main
from vergil_tooling.lib.machine_record import MachineRecordError
from vergil_tooling.lib.merge_review.record import RecordError
from vergil_tooling.lib.non_review_items import load_items, next_item_id, post_items
from vergil_tooling.lib.rulings import RulingError, comments
from vergil_tooling.lib.rulings.identity import agent_login
from vergil_tooling.lib.triage_tally import (
    ItemState,
    TriageError,
    malformed_problem,
    post_tally,
    render_line,
    status,
    tally_report,
)
from vergil_tooling.lib.trusted_authors import (
    TrustedAuthors,
    TrustedAuthorsNotConfiguredError,
    load_trusted_authors,
)

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_PENDING = 3

_PROG = "vrg-non-review-item"


@cli_main
def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        authors = load_trusted_authors()
        repo, issue = comments.parse_issue_ref(args.issue)
        with github.target_org(repo.split("/", 1)[0]):
            if args.command == "next-id":
                print(next_item_id(repo, issue, authors))
                return EXIT_OK
            if args.command == "status":
                return _status(repo, issue, authors=authors, as_json=args.json)
            if args.command == "tally":
                return _tally(repo, issue, authors=authors, as_json=args.json, post=args.post)
            agent = agent_login(authors, identity_mode.current_mode())
            repo_root: Path | None = None
            if args.base is not None:
                try:
                    repo_root = git.repo_root()
                except subprocess.CalledProcessError:
                    # git exits non-zero outside a repository; that is the one failure caught here.
                    print(
                        f"{_PROG}: --base needs a git repository; run it inside one",
                        file=sys.stderr,
                    )
                    return EXIT_ERROR
            items = load_items(
                [Path(path) for path in args.item_file], repo_root=repo_root, base=args.base
            )
            comment_id, ids = post_items(repo, issue, items, agent=agent, authors=authors)
            print(comment_id)
            print(
                f"{_PROG}: posted {len(ids)} non-review item(s) on {repo}#{issue}:", file=sys.stderr
            )
            for item_id in ids:
                print(f"  {item_id}", file=sys.stderr)
            return EXIT_OK
    except TriageError as exc:
        for problem in exc.problems:
            print(f"{_PROG}: {problem}", file=sys.stderr)
        return EXIT_ERROR
    except (
        RulingError,
        RecordError,
        MachineRecordError,
        TrustedAuthorsNotConfiguredError,
        trust.TrustReadError,
    ) as exc:
        print(f"{_PROG}: {exc}", file=sys.stderr)
        return EXIT_ERROR
    except github.MissingGitHubTokenError:
        raise
    except (github.GitHubAPIError, RuntimeError, ValueError) as exc:
        # ValueError covers an invalid trusted-authors configuration and output
        # that is not JSON; RuntimeError covers GraphQL errors.
        print(f"{_PROG}: {exc}", file=sys.stderr)
        return EXIT_ERROR


def _state_text(state: ItemState) -> str:
    tier = "untiered" if state.tier is None else f"tier {state.tier}"
    if state.by is None:
        return f"{state.id} {tier}: pending"
    return f"{state.id} {tier}: settled ({state.by})"


def _status(repo: str, issue: int, *, authors: TrustedAuthors, as_json: bool) -> int:
    """Print each item's state; exit 3 and list the pending items when any is not settled."""
    states = status(repo, issue, authors=authors)
    if as_json:
        print(json.dumps([asdict(state) for state in states]))
    else:
        for state in states:
            print(_state_text(state))
    pending = [state.id for state in states if not state.settled]
    if pending:
        print(
            f"{_PROG}: {len(pending)} non-review item(s) not settled on {repo}#{issue}:"
            f" {', '.join(pending)}",
            file=sys.stderr,
        )
        return EXIT_PENDING
    return EXIT_OK


def _tally(repo: str, issue: int, *, authors: TrustedAuthors, as_json: bool, post: bool) -> int:
    """Print the tally (the line, or the JSON fields); ``--post`` posts the line once first."""
    report = tally_report(repo, issue, authors=authors)
    for comment_id in report.legacy:
        print(
            f"{_PROG}: comment {comment_id} is a legacy-format comment: counted as legacy,"
            " its prose is not read",
            file=sys.stderr,
        )
    for comment_id, line in report.malformed:
        print(f"{_PROG}: {malformed_problem(comment_id, line)}", file=sys.stderr)
    if post:
        if report.malformed:
            msg = (
                f"not posted: {len(report.malformed)} malformed ruling or Recorded line(s) on"
                f" {repo}#{issue}; the tally would be incomplete"
            )
            raise TriageError([msg])
        agent = agent_login(authors, identity_mode.current_mode())
        comment_id = post_tally(
            repo,
            issue,
            render_line(report.tally),
            author=agent,
            before=report.before,
            authors=authors,
        )
        print(
            f"{_PROG}: posted the tally as comment {comment_id} on {repo}#{issue}", file=sys.stderr
        )
    print(json.dumps(asdict(report.tally)) if as_json else render_line(report.tally))
    return EXIT_ERROR if report.malformed else EXIT_OK


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse command-line arguments; a missing ``--item-file`` is a usage error."""
    parser = argparse.ArgumentParser(
        prog=_PROG,
        description=(
            "Assign the next N0.<i> ID to a non-review item on a task issue, post the items,"
            " each with its ID, in one comment, and report the items' settled state and the"
            " task's triage tally."
        ),
        epilog=(
            "Exit codes: 0 success, 1 a refusal or error, 2 a usage error,"
            " 3 status: an item is not settled."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    next_cmd = sub.add_parser("next-id", help="Print the ID the next non-review item would get")
    next_cmd.add_argument("--issue", required=True, help="The task issue, owner/repo#N")

    post_cmd = sub.add_parser("post", help="Post non-review items, each with its assigned ID")
    post_cmd.add_argument("--issue", required=True, help="The task issue, owner/repo#N")
    post_cmd.add_argument(
        "--item-file",
        required=True,
        action="append",
        metavar="FILE",
        help="A file holding one item, with no ID in it (repeat for each item)",
    )
    post_cmd.add_argument(
        "--base",
        metavar="SHA",
        help=(
            "The revision whose CLAUDE.md's engineering principles a principle citation is"
            " checked against; needed when an item cites a principle"
        ),
    )

    status_cmd = sub.add_parser(
        "status",
        help="Report which non-review items are settled; exit 3 when any is not",
    )
    status_cmd.add_argument("--issue", required=True, help="The task issue, owner/repo#N")
    status_cmd.add_argument(
        "--json", action="store_true", help="Print the items as a JSON list, not as text"
    )

    tally_cmd = sub.add_parser("tally", help="Print the task's triage tally line")
    tally_cmd.add_argument("--issue", required=True, help="The task issue, owner/repo#N")
    tally_cmd.add_argument(
        "--json",
        action="store_true",
        help=(
            "Print the tally's fields as a JSON object, not the line. With --post, the line is"
            " posted and the JSON is printed"
        ),
    )
    tally_cmd.add_argument(
        "--post",
        action="store_true",
        help=(
            "Post the tally line on the issue, once, as the agent (user identity mode only),"
            " and print it; refused while a ruling or Recorded line is malformed"
        ),
    )
    return parser.parse_args(argv)


if __name__ == "__main__":
    sys.exit(main())
