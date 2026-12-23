"""The cutover tools that move an org from GitHub to the local Forgejo.

``vrg-cutover capture --org <org> --accounts <file> --out <path> [--state <path>] [--check]``
reads the org's sub-issue graph, its ``Blocked-by:`` lines and native
blocked-by links, and every item of outside-authored text, from GitHub. It
lists every problem (a shape the migration cannot map) and every outside item
by kind and author, never by text. With ``--check`` it writes nothing; without
it, it writes the link graph file to ``--out`` once no problem remains. Exits 0
when no problem remains, 1 when any does or the read fails, 2 on a usage error.
A read keeps its progress in a state file, ``--state`` (default: ``--out`` with
``.state`` appended), saved after each page it reads. A read cut short, by the
GraphQL rate limit say, is resumed by running again with the same arguments; a
finished read removes the state file, and ``--check`` does the same. A state
file written for another org, accounts file or tool version is refused, not
reused: delete it, or name another with ``--state``. The GraphQL rate-limit
budget of each page is logged at info level on stderr.

``vrg-cutover fold-advisories --org <org> --forge-org <forge-org> [--close]``
writes each GitHub security advisory of the org onto the Forgejo issues it
tracks (a comment and the ``security`` label), safe to run again. It lists the
advisories it refused (an open one tracking nothing or an issue outside the
org), listed apart and skipped as moved, by ID only, never by text. With
``--close`` it closes each open advisory once all its issues carry it. Exits 1
only when an advisory was refused or the run failed, 2 on a usage error.

``vrg-cutover replay --graph <file> --forge-org <org> --accounts <file>
[--decisions <file>]`` writes the graph's links onto the forge's issues, then
closes each continuation epic. It refuses, writing nothing, while an issue the
graph names is missing on the forge, and is safe to run again. ``vrg-cutover
verify`` (the same flags, one ``--repo <name>`` for each repo of the fixed set,
and ``--after-capture`` for the trial) compares the forge with the graph, walks
every issue and PR of those repos for outside authors, prints each difference,
and exits 1 if there is any. A
replay exits 0 when it wrote or found every link, 1 when it refused or the
forge failed.

A malformed repo name (a ``--forge-org`` or ``--repo`` name, or a graph ref's repo)
is refused with exit 1 and a message naming it, before any forge write.

The org is always a flag with no default.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import logging
import sys
from collections import Counter
from importlib import metadata
from pathlib import Path
from typing import TYPE_CHECKING

from vergil_tooling.lib import github
from vergil_tooling.lib.cli import cli_main
from vergil_tooling.lib.cutover import advisories as advisories_lib
from vergil_tooling.lib.cutover import capture as capture_lib
from vergil_tooling.lib.cutover.accounts import AccountsError, load_accounts
from vergil_tooling.lib.cutover.checkpoint import Checkpoint, CheckpointError
from vergil_tooling.lib.cutover.graph import GraphFileError, read_graph, write_graph
from vergil_tooling.lib.cutover.replay import (
    DecisionsError,
    ReplayError,
    check_name,
    read_decisions,
    replay,
)
from vergil_tooling.lib.cutover.verify import Difference, verify
from vergil_tooling.lib.forgejo.client import ForgeCredentialError, ForgejoError, forge_client

if TYPE_CHECKING:
    from vergil_tooling.lib.cutover.accounts import Accounts
    from vergil_tooling.lib.cutover.graph import LinkGraph
    from vergil_tooling.lib.cutover.replay import KeptPairs
    from vergil_tooling.lib.forgejo.client import ForgejoClient


@cli_main
def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.command == "fold-advisories":
        return _fold(args)
    if args.command == "capture":
        return _capture(args)
    return _on_forge(args)


def _on_forge(args: argparse.Namespace) -> int:
    """Run ``replay`` or ``verify``: read the inputs, then act on the forge."""
    try:
        accounts = load_accounts(Path(args.accounts))
        graph = read_graph(Path(args.graph))
        kept = read_decisions(None if args.decisions is None else Path(args.decisions))
        check_name(args.forge_org, "--forge-org")
        if args.command == "verify":
            for repo in args.repo:
                check_name(repo, "--repo")
        client = forge_client()
        if args.command == "replay":
            return _replay(client, graph, args.forge_org, kept)
        return _verify(client, graph, args, kept, accounts)
    except (
        AccountsError,
        GraphFileError,
        DecisionsError,
        ReplayError,
        ForgejoError,
        ForgeCredentialError,
    ) as exc:
        print(f"vrg-cutover: {exc}", file=sys.stderr)
        return 1
    except (ValueError, OSError, http.client.HTTPException) as exc:
        # A backstop: a request the forge client could not form, not a name the
        # checks above refuse. The message is shown, never swallowed.
        print(f"vrg-cutover: the forge request was malformed: {exc}", file=sys.stderr)
        return 1


def _replay(client: ForgejoClient, graph: LinkGraph, forge_org: str, kept: KeptPairs) -> int:
    summary = replay(client, graph, forge_org, kept)
    print(f"Written: {summary.written}")
    print(f"Already present: {summary.present}")
    print(f"Outside edges skipped: {summary.skipped_outside}")
    print(f"Continuations closed: {summary.closed_continuations}")
    return 0


def _verify(
    client: ForgejoClient,
    graph: LinkGraph,
    args: argparse.Namespace,
    kept: KeptPairs,
    accounts: Accounts,
) -> int:
    report = verify(
        client,
        graph,
        args.forge_org,
        kept,
        accounts,
        repos=args.repo,
        after_capture=args.after_capture,
    )
    print(f"Differences: {len(report.differences)}")
    _list(report.differences)
    if args.after_capture:
        print(f"After capture (not differences): {len(report.listed_apart)}")
        _list(report.listed_apart)
    return 1 if report.differences else 0


def _list(rows: list[Difference]) -> None:
    for row in rows:
        print(f"  {row.kind} {row.ref}: {row.detail}")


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


def _identity(args: argparse.Namespace) -> dict[str, str]:
    """What a state file is for: the org, the accounts file's bytes, and the tool version."""
    return {
        "org": args.org,
        "accounts": hashlib.sha256(Path(args.accounts).read_bytes()).hexdigest(),
        "tool": metadata.version("vergil-tooling"),
    }


def _capture(args: argparse.Namespace) -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    state = Path(args.state) if args.state is not None else Path(f"{args.out}.state")
    try:
        accounts = load_accounts(Path(args.accounts))
        checkpoint = Checkpoint(state, _identity(args))
        with github.target_org(args.org):
            result = capture_lib.capture(args.org, accounts, checkpoint=checkpoint)
    except CheckpointError as exc:
        print(f"vrg-cutover: {exc}", file=sys.stderr)
        return 1
    except (AccountsError, capture_lib.CaptureError, github.GitHubAPIError, RuntimeError) as exc:
        print(f"vrg-cutover: {exc}", file=sys.stderr)
        if state.exists():
            print(
                f"vrg-cutover: progress is kept in {state}; run again with the same arguments"
                " to resume.",
                file=sys.stderr,
            )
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
        "--state",
        help="The state file a rerun with the same arguments resumes from"
        " (default: --out with .state appended)",
    )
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
    for name, text in (
        ("replay", "Write the graph's links onto the forge's issues"),
        ("verify", "Compare the forge with the graph and list outside authors"),
    ):
        sub = commands.add_parser(name, help=text)
        sub.add_argument("--graph", required=True, help="The link graph file Capture wrote")
        sub.add_argument(
            "--forge-org", required=True, help="The forge org holding the repos (no default)"
        )
        sub.add_argument(
            "--accounts", required=True, help="TOML file listing the fleet's accounts and types"
        )
        sub.add_argument(
            "--decisions", help="TOML file of the human's decisions on outside content (kept pairs)"
        )
        if name == "verify":
            sub.add_argument(
                "--repo",
                action="append",
                required=True,
                help="A repo of the fixed set in the forge org to walk for outside authors; repeat",
            )
            sub.add_argument(
                "--after-capture",
                action="store_true",
                help="Trial only: list outside items made after the capture apart",
            )
    return parser.parse_args(argv)


if __name__ == "__main__":
    sys.exit(main())
