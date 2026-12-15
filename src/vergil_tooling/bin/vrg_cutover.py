"""The cutover tools that move an org from GitHub to the local Forgejo.

``vrg-cutover capture --org <org> --accounts <file> --out <path> [--check]``
reads the org's sub-issue graph, its ``Blocked-by:`` lines and native
blocked-by links, and every item of outside-authored text, from GitHub. It
lists every problem (a shape the migration cannot map) and every outside item
by kind and author, never by text. With ``--check`` it writes nothing; without
it, it writes the link graph file to ``--out`` once no problem remains. Exits 0
when no problem remains, 1 when any does or the read fails, 2 on a usage error.

``vrg-cutover fold-advisories --org <org> --forge-org <forge-org> [--close]``
writes each GitHub security advisory of the org onto the Forgejo issues it
tracks (a comment and the ``security`` label), safe to run again. It lists the
advisories it refused (an open one tracking nothing or an issue outside the
org), listed apart and skipped as moved, by ID only, never by text. With
``--close`` it closes each open advisory once all its issues carry it. Exits 1
only when an advisory was refused or the run failed, 2 on a usage error.

The org is always a flag with no default.
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path

from vergil_tooling.lib import github
from vergil_tooling.lib.cli import cli_main
from vergil_tooling.lib.cutover import advisories as advisories_lib
from vergil_tooling.lib.cutover import capture as capture_lib
from vergil_tooling.lib.cutover.accounts import AccountsError, load_accounts
from vergil_tooling.lib.cutover.graph import write_graph
from vergil_tooling.lib.forgejo.client import ForgejoError, forge_client


@cli_main
def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.command == "fold-advisories":
        return _fold(args)
    return _capture(args)


def _fold(args: argparse.Namespace) -> int:
    try:
        with github.target_org(args.org):
            summary = advisories_lib.fold(
                forge_client(), args.org, args.forge_org, close=args.close
            )
    except (ForgejoError, github.GitHubAPIError, RuntimeError, ValueError, TypeError) as exc:
        print(f"vrg-cutover: {exc}", file=sys.stderr)
        return 1
    print(f"Written: {summary.written}")
    print(f"Present: {summary.present}")
    print(f"Closed: {summary.closed}")
    for title, rows in (
        ("Refused", summary.refused),
        ("Listed apart", summary.listed_apart),
        ("Skipped (moved)", summary.skipped_moved),
    ):
        print(f"{title}: {len(rows)}")
        for row in rows:
            print(f"  {row}")
    if summary.refused:
        print(
            "vrg-cutover: advisories were refused; fix their tracking and run again.",
            file=sys.stderr,
        )
        return 1
    return 0


def _capture(args: argparse.Namespace) -> int:
    try:
        accounts = load_accounts(Path(args.accounts))
        with github.target_org(args.org):
            result = capture_lib.capture(args.org, accounts)
    except (AccountsError, capture_lib.CaptureError, github.GitHubAPIError, RuntimeError) as exc:
        print(f"vrg-cutover: {exc}", file=sys.stderr)
        return 1
    _report(result)
    if result.problems:
        print("vrg-cutover: problems remain; no graph is written.", file=sys.stderr)
        return 1
    if not args.check:
        write_graph(Path(args.out), result.graph)
        print(f"Wrote {args.out}.")
    return 0


def _report(result: capture_lib.CaptureResult) -> None:
    """Print the counts, then each problem and each outside item (never its text)."""
    problems = Counter(p.kind for p in result.problems)
    items = Counter((i.kind, i.author) for i in result.graph.outside_items)
    print(f"Problems: {len(result.problems)}")
    for kind in capture_lib.PROBLEM_KINDS:
        print(f"  {kind}: {problems[kind]}")
    for problem in result.problems:
        print(f"  {problem.kind}: {', '.join(problem.refs)}")
    print(f"Outside items: {len(result.graph.outside_items)}")
    for (kind, author), count in sorted(items.items()):
        print(f"  {kind} by {author}: {count}")
    for item in result.graph.outside_items:
        print(f"  {item.kind} {item.ref} id {item.item_id} by {item.author}")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(description="The cutover tools for the move to Forgejo.")
    commands = parser.add_subparsers(dest="command", required=True)
    cap = commands.add_parser("capture", help="Read an org's links and outside content from GitHub")
    cap.add_argument("--org", required=True, help="The GitHub org to capture (no default)")
    cap.add_argument(
        "--accounts", required=True, help="TOML file listing the fleet's accounts and their types"
    )
    cap.add_argument("--out", required=True, help="Where to write the link graph file")
    cap.add_argument(
        "--check", action="store_true", help="List problems and outside items; write nothing"
    )
    fold = commands.add_parser(
        "fold-advisories", help="Write an org's security advisories onto the Forgejo issues"
    )
    fold.add_argument("--org", required=True, help="The GitHub org whose advisories to fold")
    fold.add_argument("--forge-org", required=True, help="The Forgejo org holding the issues")
    fold.add_argument(
        "--close", action="store_true", help="Close each open advisory once it is written"
    )
    return parser.parse_args(argv)


if __name__ == "__main__":
    sys.exit(main())
