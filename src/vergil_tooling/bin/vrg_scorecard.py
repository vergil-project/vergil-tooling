"""Run OpenSSF Scorecard inside a dev container with GitHub credentials.

Resolves a GitHub token via App installation token exchange and
injects it into the container.  All CLI arguments are passed through
to the ``scorecard`` binary.
"""

from __future__ import annotations

import sys

from vergil_tooling.lib import git, github
from vergil_tooling.lib.cli import cli_main
from vergil_tooling.lib.config import ConfigError
from vergil_tooling.lib.container import (
    VALID_PREFIXES,
    PackageJsonError,
    assert_runtime_available,
    build_container_args,
    detect_runtime,
    report_package_json_error,
    resolve_prefix,
)
from vergil_tooling.lib.process import exec_replace

_GHCR = "ghcr.io/vergil-project"

_USAGE = """\
usage: vrg-scorecard [--prefix <dev|prod>] [scorecard-args...]

Run OpenSSF Scorecard inside a dev container with GitHub credentials.

All arguments after optional flags are passed through to the scorecard
CLI.  The human account's GitHub token is resolved via gh auth and
injected into the container as GH_TOKEN.

options:
  -h, --help              show this help message and exit
  --prefix <dev|prod>     image prefix (default: the repo's [container].prefix
                          in vergil.toml, else prod)

examples:
  vrg-scorecard --repo=github.com/vergil-project/vergil-tooling
  vrg-scorecard --prefix dev --repo=github.com/vergil-project/vergil-tooling
  vrg-scorecard --repo=github.com/vergil-project/vergil-tooling --format=json
"""


@cli_main
def main(argv: list[str] | None = None) -> int:
    args = list(argv if argv is not None else sys.argv[1:])

    if {"-h", "--help"} & set(args):
        print(_USAGE, end="")
        return 0

    flag_prefix: str | None = None
    if "--prefix" in args:
        pi = args.index("--prefix")
        if pi + 1 >= len(args):
            print(
                "error: --prefix requires a value (dev or prod)",
                file=sys.stderr,
            )
            return 1
        flag_prefix = args[pi + 1]
        if flag_prefix not in VALID_PREFIXES:
            allowed = ", ".join(sorted(VALID_PREFIXES))
            print(
                f"error: invalid prefix '{flag_prefix}' (allowed: {allowed})",
                file=sys.stderr,
            )
            return 1
        del args[pi : pi + 2]

    repo_root = git.repo_root()
    try:
        prefix = resolve_prefix(repo_root, flag_prefix)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    image = f"{_GHCR}/{prefix}-base:latest"

    token = github.get_installation_token()
    if token is None:
        print(
            "error: no GitHub App credentials configured; scorecard requires authentication",
            file=sys.stderr,
        )
        return 1

    runtime = detect_runtime()
    assert_runtime_available(runtime)

    try:
        container_args = build_container_args(
            repo_root, image, ["scorecard", *args], runtime=runtime
        )
    except PackageJsonError as exc:
        report_package_json_error(exc)
    idx = container_args.index(image)
    container_args[idx:idx] = ["-e", f"GH_TOKEN={token}"]

    exec_replace(runtime, container_args)
    return 0  # pragma: no cover


if __name__ == "__main__":
    sys.exit(main())
