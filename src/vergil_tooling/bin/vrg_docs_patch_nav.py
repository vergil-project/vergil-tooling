"""Patch mkdocs.yml nav with release version entries."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from vergil_tooling.lib import docs_nav, git
from vergil_tooling.lib.cli import cli_main
from vergil_tooling.lib.docs import DocsStagingError, apply_hub_link, patch_nav, split_repo
from vergil_tooling.lib.output import emit_error


@cli_main
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="vrg-docs-patch-nav",
        description="Patch mkdocs.yml nav with release version entries.",
    )
    parser.add_argument(
        "--mkdocs-yml",
        type=Path,
        required=True,
        help="Path to mkdocs.yml",
    )
    parser.add_argument(
        "--releases-dir",
        type=Path,
        required=True,
        help="Docs releases directory to scan",
    )
    parser.add_argument(
        "--repo",
        default=None,
        help="owner/name of the repo, which decides whether a member site's config takes "
        "the hub link (default: resolved from the checkout's GitHub origin)",
    )
    args = parser.parse_args(argv)

    if not args.mkdocs_yml.is_file():
        emit_error(f"mkdocs.yml not found: {args.mkdocs_yml}")
        return 1

    if not args.releases_dir.is_dir():
        emit_error(f"releases directory not found: {args.releases_dir}")
        return 1

    patch_nav(args.mkdocs_yml, args.releases_dir)
    try:
        org, name = _identity(args.repo)
        apply_hub_link(args.mkdocs_yml, org=org, repo=name)
    except DocsStagingError as exc:
        emit_error(str(exc))
        return 1
    return 0


def _identity(repo: str | None) -> tuple[str | None, str | None]:
    """Return the ``(owner, name)`` of the repo: *repo* when given, else the checkout's origin."""
    if repo is not None:
        return split_repo(repo)
    return docs_nav.checkout_identity(git.repo_root())


if __name__ == "__main__":
    sys.exit(main())
