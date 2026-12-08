"""Print the container image prefix this repo resolves to, for CI consumption.

The prefix is ``dev`` or ``prod``. Resolution order: ``--prefix`` when given;
else the repo's ``[container].prefix`` in ``vergil.toml``; else ``prod``. The
output is that one prefix on a line, so a workflow can read it directly.
"""

from __future__ import annotations

import argparse
import sys

from vergil_tooling.lib import git
from vergil_tooling.lib.cli import cli_main
from vergil_tooling.lib.config import ConfigError
from vergil_tooling.lib.container import VALID_PREFIXES, resolve_prefix


@cli_main
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Print the container image prefix (dev or prod) this repo resolves to.",
    )
    parser.add_argument(
        "--prefix",
        choices=VALID_PREFIXES,
        default=None,
        help="override the repo's [container].prefix (default: that setting, else prod)",
    )
    args = parser.parse_args(argv)

    try:
        prefix = resolve_prefix(git.repo_root(), args.prefix)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(prefix)
    return 0


if __name__ == "__main__":
    sys.exit(main())
