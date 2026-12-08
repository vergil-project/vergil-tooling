"""Manage per-branch cached container images with vergil-tooling pre-installed.

Subcommands:

    build      Build (or refresh) the cached image for the current branch
    clean      Remove the cached image for the current branch
    status     Show cache state for the current branch
    clean-all  Remove the cached images vrg-container-run built (dry run unless --apply)
    prune     Remove cached images whose branch is finished in every repo
"""

from __future__ import annotations

import argparse
import shlex
import subprocess
import sys
from pathlib import Path

from vergil_tooling.lib import git
from vergil_tooling.lib.cache_prune import (
    images_in_use,
    list_cache_images,
    plan_prune,
    remove_images,
)
from vergil_tooling.lib.cache_space import CacheSpaceError
from vergil_tooling.lib.cli import cli_main
from vergil_tooling.lib.config import ConfigError
from vergil_tooling.lib.container import (
    PackageJsonError,
    assert_runtime_available,
    default_image,
    detect_runtime,
    repo_resolution,
    report_package_json_error,
    resolve_language,
    resolve_prefix,
)
from vergil_tooling.lib.container_cache import (
    CacheKey,
    cache_image_tag,
    cache_repo_name,
    cache_sensitive_files,
    cached_tooling,
    current_cache_key,
    ensure_cached_image,
    find_cached_image,
    tooling_detail,
)
from vergil_tooling.lib.live_branches import (
    RepoSetError,
    default_repo_roots,
    discover_repos,
    live_branches,
)
from vergil_tooling.lib.process_errors import error_text
from vergil_tooling.lib.tooling_release import ToolingResolveError
from vergil_tooling.lib.versions import VersionsError
from vergil_tooling.lib.versions.extensions import container_env


@cli_main
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="vrg-container-cache",
        description="Manage per-branch cached container images.",
    )
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("build", help="Build or refresh the cached image")
    sub.add_parser("clean", help="Remove cached image for current branch")
    sub.add_parser("status", help="Show cache state for current branch")
    clean_all = sub.add_parser(
        "clean-all",
        help="Remove all cached images (dry run unless --apply)",
        description=(
            "Remove every cached image vrg-container-run built, in either the current or "
            "the legacy format; no other image is ever a candidate. Dry run by default; "
            "--apply removes."
        ),
    )
    clean_all.add_argument(
        "--apply", action="store_true", help="Remove the images (dry run unless --apply)"
    )
    prune = sub.add_parser(
        "prune",
        help="Remove cached images whose branch is finished (dry run unless --apply)",
        description=(
            "Remove cached per-branch images whose branch matches no live branch "
            "(local, worktree or origin) in any repo of the repo set. Protected "
            "branches and images used by a container are always kept. A "
            "protected-branch image of a repository not in the repo set is kept "
            "and listed as unplaced, for removal by hand. Dry run by default; "
            "--apply removes."
        ),
    )
    prune.add_argument("--apply", action="store_true", help="Remove the images (default: dry run)")
    prune.add_argument(
        "--root",
        action="append",
        type=Path,
        metavar="DIR",
        help=(
            "Projects directory (or repo) to take live branches from; repeatable. "
            "Replaces the platform default (/vergil/projects on a cloud VM, the "
            "projects mount on a Lima VM)."
        ),
    )

    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 1

    runtime = detect_runtime()

    dispatch = {
        "build": _cmd_build,
        "clean": _cmd_clean,
        "status": _cmd_status,
        "clean-all": _cmd_clean_all,
        "prune": _cmd_prune,
    }
    try:
        return dispatch[args.command](args, runtime=runtime)
    except PackageJsonError as exc:
        report_package_json_error(exc)
    except (VersionsError, CacheSpaceError, ToolingResolveError, ConfigError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


def _cmd_build(_args: argparse.Namespace, *, runtime: str) -> int:
    repo_root = git.repo_root()
    lang = resolve_language(repo_root)
    resolution = repo_resolution(repo_root, lang)
    base = default_image(resolution, fallback=True, prefix=resolve_prefix(repo_root))
    assert_runtime_available(runtime)
    image = ensure_cached_image(
        repo_root, lang, base, runtime=runtime, build_env=container_env(resolution)
    )
    if image == base:
        print("No caching applied (Python repo or no cache-sensitive files).")
    return 0


def _cmd_clean(_args: argparse.Namespace, *, runtime: str) -> int:
    repo_root = git.repo_root()
    lang = resolve_language(repo_root)
    base = default_image(
        repo_resolution(repo_root, lang), fallback=True, prefix=resolve_prefix(repo_root)
    )
    branch = git.current_branch()
    existing = find_cached_image(base, branch, repo=cache_repo_name(repo_root), runtime=runtime)
    if existing is None:
        print("No cached image for this branch.")
        return 0
    failures = remove_images([existing[0]], runtime)
    if failures:
        _report_failures(failures)
        return 1
    print(f"Removed: {existing[0]}")
    return 0


def _cmd_status(_args: argparse.Namespace, *, runtime: str) -> int:
    repo_root = git.repo_root()
    lang = resolve_language(repo_root)
    resolution = repo_resolution(repo_root, lang)
    base = default_image(resolution, fallback=True, prefix=resolve_prefix(repo_root))
    branch = git.current_branch()
    repo = cache_repo_name(repo_root)
    existing = find_cached_image(base, branch, repo=repo, runtime=runtime)
    files = cache_sensitive_files(repo_root, lang)

    def _current_key() -> CacheKey:
        # The key ensure_cached_image computes, shared so the two never drift.
        return current_cache_key(
            repo_root,
            base,
            files,
            build_env=container_env(resolution),
            existing_tag=existing[0] if existing else None,
            runtime=runtime,
        )

    if existing is None:
        print("No cached image for this branch.")
        if files:
            key = _current_key()
            print(f"Expected tag: {cache_image_tag(base, branch, key.cache_hash, repo=repo)}")
            _print_tooling(key)
        return 0
    print(f"Cached image: {existing[0]}")
    print(f"Hash:         {existing[1]}")
    if files:
        key = _current_key()
        held = cached_tooling(existing[0], runtime=runtime)
        _print_tooling(key, held=held)
        if key.cache_hash == existing[1]:
            print("Status:       current")
        else:
            print(f"Status:       stale (current hash: {key.cache_hash})")
            if key.tooling and held != key.tooling:
                was = held or "an unrecorded release"
                print(
                    f"              vergil-tooling: the image holds {was}; "
                    f"{key.pin} now installs {key.tooling}"
                )
            print(
                "              vrg-container-run rebuilds it on its next run; "
                "vrg-container-cache build rebuilds it now"
            )
    return 0


def _print_tooling(key: CacheKey, *, held: str | None = None) -> None:
    """Print the vergil-tooling release the cache installs, and the cached one."""
    if key.resolved is None:
        print("Tooling:      none installed (self-repo uses its local dev version)")
        return
    print(f"Tooling:      {key.tooling}{tooling_detail(key.pin, key.resolved)}")
    if held is not None:
        print(f"Cached with:  {held}")


def _cmd_clean_all(args: argparse.Namespace, *, runtime: str) -> int:
    """Report, or with --apply remove, every cached image Vergil built.

    Only references :func:`list_cache_images` parses as a cached image are
    candidates, in either format, so a foreign image whose tag holds ``--`` is
    never removed. Dry run by default, as ``prune``. A failure to list the images
    stops before a single removal.
    """
    try:
        images = list_cache_images(runtime)
    except RuntimeError as exc:
        print(f"error: {' '.join(str(exc).split())}", file=sys.stderr)
        return 1
    if not images:
        print("No cached images.")
        return 0

    doomed = [image.ref for image in images]
    for ref in doomed:
        print(f"  {ref}")
    if not args.apply:
        print(
            f"Dry run: {len(doomed)} cached image(s) would be removed; nothing was removed. "
            "Re-run with --apply to remove them."
        )
        return 0
    failures = remove_images(doomed, runtime)
    print(f"Removed {len(doomed) - len(failures)} of {len(doomed)} cached image(s).")
    _report_failures(failures)
    return 1 if failures else 0


def _cmd_prune(args: argparse.Namespace, *, runtime: str) -> int:
    """Report, or with --apply remove, cached images of finished branches.

    Dry run by default, as vrg-branch-sweep: the verdicts rest on a name
    match the tag cannot make exact (repo by directory name, sanitized branch), so the human
    sees the list before anything is deleted. Any failure to read the repo set,
    the images or a repo's branches stops before a single removal; a failed
    rmi is reported and makes the run exit 1 (#3481).
    """
    try:
        roots = args.root or default_repo_roots()
        repos = discover_repos(roots)
    except RepoSetError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    where = ", ".join(str(r) for r in roots)
    if not repos:
        print(
            f"error: no git repositories under {where}; refusing to prune against an "
            "empty repo set. Pass --root DIR.",
            file=sys.stderr,
        )
        return 1
    print(f"Repo set: {len(repos)} repo(s) under {where}")
    for repo in repos:
        print(f"  {repo}")

    try:
        images = list_cache_images(runtime)
        if not images:
            print("No cached per-branch images.")
            return 0
        live = live_branches(repos)
        in_use = images_in_use(runtime)
    except (RuntimeError, subprocess.CalledProcessError) as exc:
        print(f"error: {' '.join(error_text(exc).split())}", file=sys.stderr)
        return 1

    verdicts = plan_prune(images, live, in_use)
    print()
    for verdict in verdicts:
        action = "remove" if verdict.remove else "keep"
        print(f"  {action:<6}  {verdict.image.ref}  ({verdict.reason})")
    doomed = [v.image.ref for v in verdicts if v.remove]
    print()
    _report_unplaced([v.image.ref for v in verdicts if v.unplaced], roots, runtime=runtime)
    if not args.apply:
        print(
            f"Dry run: {len(doomed)} of {len(verdicts)} cached image(s) would be removed. "
            "Re-run with --apply to remove them."
        )
        return 0
    failures = remove_images(doomed, runtime)
    print(f"Removed {len(doomed) - len(failures)} of {len(doomed)} cached image(s).")
    _report_failures(failures)
    return 1 if failures else 0


def _report_unplaced(refs: list[str], roots: list[Path], *, runtime: str) -> None:
    """Name the kept images prune cannot place in the repo set (#5000).

    Each names a protected branch of a repository found under none of the
    roots: a repo that is gone, or one that lives elsewhere. The tag cannot
    tell which, so prune never removes one; the human removes those whose
    repository is gone. ``--root`` replaces the roots, so the hint for a
    repository that lives elsewhere repeats every current root beside it:
    naming that directory alone would shrink the repo set and let ``--apply``
    remove other repos' live images.
    """
    if not refs:
        return
    where = ", ".join(str(r) for r in roots)
    keep_roots = " ".join(f"--root {shlex.quote(str(r))}" for r in roots)
    print(
        f"Unplaced: {len(refs)} cached image(s) of a protected branch name a repository "
        f"found under none of {where}, so prune keeps them. If a repository lives "
        "elsewhere, add its directory to the current roots (never name it alone, which "
        f"shrinks the repo set): vrg-container-cache prune {keep_roots} --root DIR. "
        "If it is gone, remove its image by hand:"
    )
    for ref in refs:
        print(f"  {runtime} rmi {ref}")
    print()


def _report_failures(failures: list[tuple[str, str]]) -> None:
    """Print each failed ``rmi`` with the runtime's error (#3566)."""
    for ref, error in failures:
        print(f"error: could not remove {ref}: {error}", file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
