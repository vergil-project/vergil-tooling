"""Open and follow pull requests on the local forge (epic vergil-project/.github#2172, spec 7.4).

``create`` opens a PR and prints its URL. ``status`` prints one PR's state as
one JSON object. ``await`` waits until the PR is no longer open (the human has
merged or closed it) and prints the same object: exit 0 when merged, 3 when
closed without a merge, 6 when the deadline passes with the PR still open.

Nothing here enables auto-merge, and there is no flag for it: until the forge
has a required check, the human merges each PR by hand. The forge credential is
the machine's own (the agent's guest token in an agent VM, the human's token on
the host); see ``lib/forgejo/client.py``.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import math
import sys
from pathlib import Path

from vergil_tooling.lib.cli import cli_main
from vergil_tooling.lib.forgejo import pulls
from vergil_tooling.lib.forgejo.client import ForgeCredentialError, ForgejoError, forge_client

EXIT_MERGED = 0
EXIT_CLOSED = 3
EXIT_TIMEOUT = 6
EXIT_ERROR = 1
DEFAULT_TIMEOUT = 7200.0
DEFAULT_INTERVAL = 30.0


@cli_main
def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        c = forge_client()
        if args.command == "create":
            number = pulls.create_pull(
                c, args.repo, args.head, args.base, args.title, _read_body(args.body_file)
            )
            print(pulls.pull_url(c, args.repo, number))
            return 0
        if args.command == "status":
            pull = pulls.get_pull(c, args.repo, args.number)
            print(json.dumps(_as_json(pull)))
            return 0
        pull = pulls.wait_for_merge(
            c, args.repo, args.number, timeout=args.timeout, interval=args.interval
        )
    except pulls.PullAwaitTimeout as exc:
        print(
            f"vrg-forge-pr: pull request {exc.pull.number} is still open after {args.timeout:g}s",
            file=sys.stderr,
        )
        return EXIT_TIMEOUT
    except (ForgejoError, ForgeCredentialError, TypeError, ValueError, OSError) as exc:
        print(f"vrg-forge-pr: {exc}", file=sys.stderr)
        return EXIT_ERROR
    print(json.dumps(_as_json(pull)))
    return EXIT_MERGED if pull.status == "merged" else EXIT_CLOSED


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(
        description="Open and follow pull requests on the local forge."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("create", help="Open a PR and print its URL (never sets auto-merge)")
    create.add_argument("--repo", required=True, help="owner/repo")
    create.add_argument("--head", required=True, help="The branch to merge")
    create.add_argument("--base", default="develop", help="The branch to merge into (develop)")
    create.add_argument("--title", required=True)
    create.add_argument("--body-file", required=True, help="Body file, or - for stdin")
    status = sub.add_parser("status", help="Print one PR's state as JSON")
    _add_pull_args(status)
    wait = sub.add_parser(
        "await", help="Wait until the PR is no longer open; print it as JSON (never merges)"
    )
    _add_pull_args(wait)
    wait.add_argument(
        "--timeout",
        type=_positive,
        default=DEFAULT_TIMEOUT,
        help="Seconds to wait before exit 6 (default 7200)",
    )
    wait.add_argument(
        "--interval",
        type=_positive,
        default=DEFAULT_INTERVAL,
        help="Seconds between reads (default 30)",
    )
    return parser.parse_args(argv)


def _add_pull_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--repo", required=True, help="owner/repo")
    parser.add_argument("--number", required=True, type=_positive_int, help="The PR number")


def _positive(text: str) -> float:
    """A finite number above zero, as argparse reads it."""
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {text!r}") from None
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError(f"must be a positive number of seconds: {text!r}")
    return value


def _positive_int(text: str) -> int:
    """A whole number above zero, as argparse reads it."""
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a whole number: {text!r}") from None
    if value <= 0:
        raise argparse.ArgumentTypeError(f"must be above zero: {text!r}")
    return value


def _as_json(pull: pulls.Pull) -> dict[str, object]:
    """The PR's fields, plus its ``status`` (``merged``, ``closed`` or ``open``).

    The description (``body``) is left out, so the JSON is the same as before it was added.
    """
    fields = {k: v for k, v in dataclasses.asdict(pull).items() if k != "body"}
    return {**fields, "status": pull.status}


def _read_body(path: str) -> str:
    return str(sys.stdin.read() if path == "-" else Path(path).read_text())


if __name__ == "__main__":
    sys.exit(main())
