"""Open a pull request on the local forge (epic vergil-project/.github#2172, spec 7.4).

``create`` opens a PR and prints its URL. It never enables auto-merge and has no
flag for it: until the forge has a required check, the human merges each PR by
hand. The forge credential is the machine's own (the agent's guest token in an
agent VM, the human's token on the host); see ``lib/forgejo/client.py``.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from vergil_tooling.lib.cli import cli_main
from vergil_tooling.lib.forgejo import pulls
from vergil_tooling.lib.forgejo.client import ForgeCredentialError, ForgejoError, forge_client


@cli_main
def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        c = forge_client()
        number = pulls.create_pull(
            c, args.repo, args.head, args.base, args.title, _read_body(args.body_file)
        )
        print(pulls.pull_url(c, args.repo, number))
    except (ForgejoError, ForgeCredentialError, TypeError, ValueError, OSError) as exc:
        print(f"vrg-forge-pr: {exc}", file=sys.stderr)
        return 1
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(description="Open a pull request on the local forge.")
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("create", help="Open a PR and print its URL (never sets auto-merge)")
    create.add_argument("--repo", required=True, help="owner/repo")
    create.add_argument("--head", required=True, help="The branch to merge")
    create.add_argument("--base", default="develop", help="The branch to merge into (develop)")
    create.add_argument("--title", required=True)
    create.add_argument("--body-file", required=True, help="Body file, or - for stdin")
    return parser.parse_args(argv)


def _read_body(path: str) -> str:
    return str(sys.stdin.read() if path == "-" else Path(path).read_text())


if __name__ == "__main__":
    sys.exit(main())
