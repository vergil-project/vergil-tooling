"""Docs staging and nav patching utilities."""

from __future__ import annotations

import re
import shutil
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING

from vergil_tooling.lib import doc_sites, git
from vergil_tooling.lib.ci_evidence import evidence_asset_name

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from vergil_tooling.lib.doc_sites import OrgDocs

_SEMVER_RE = re.compile(r"v?(\d+)\.(\d+)\.(\d+)")
_HEADER_RE = re.compile(r"^#\s+Release\s+(\S+)\s+\((\d{4}-\d{2}-\d{2})\)")

#: The repo whose staging writes the hub's Repositories page, in its org.
_HUB_REPO_NAME = "docs"
#: The file the hub's Repositories page is staged to, under the docs directory.
REPOSITORIES_PAGE = "repositories.md"


@dataclass(frozen=True)
class StagedRepo:
    """The repository whose docs are staged, by its owner and name on GitHub.

    Its owner selects the org whose docs inventory decides whether this
    repository is the hub, and so whether staging writes the Repositories page.
    """

    owner: str
    name: str

    @classmethod
    def from_slug(cls, slug: str) -> StagedRepo:
        """Parse ``OWNER/NAME``; any other shape is an error, never a guess."""
        owner, sep, name = slug.partition("/")
        if not sep or not owner or not name or "/" in name:
            msg = f"expected OWNER/NAME for the repository, got {slug!r}"
            raise ValueError(msg)
        return cls(owner=owner, name=name)

    @property
    def slug(self) -> str:
        return f"{self.owner}/{self.name}"


def checkout_repo(repo_root: Path) -> StagedRepo | None:
    """Return the repo that the checkout at *repo_root* is a clone of, from its origin.

    ``None`` when the checkout has no origin on github.com, so a caller that
    needs the owner refuses rather than guessing it.
    """
    origin = doc_sites.repo_origin(repo_root)
    return None if origin is None else StagedRepo(owner=origin[0], name=origin[1])


def _hub_of(repo: StagedRepo) -> OrgDocs | None:
    """Return the docs of *repo*'s org when *repo* is that org's hub, else ``None``."""
    if repo.name != _HUB_REPO_NAME:
        return None
    found = doc_sites.org_docs(repo.owner)
    return found if found is not None and found.has_hub else None


def render_repositories_page(org_docs: OrgDocs) -> str:
    """Return the hub's Repositories page: one row per repo of the org, by name.

    A docs site links its site root; any other repo links its GitHub page. A
    repo in ``other_pages`` also links its Pages URL.
    """
    org = org_docs.org
    lines = [
        "# Repositories",
        "",
        "This page is generated from vergil-tooling's `lib/doc_sites.py`; "
        "edit the lists there, not this page.",
        "",
        "| Repository | Links |",
        "|---|---|",
    ]
    for repo in sorted(org_docs.repos, key=lambda r: r.name):
        if repo.docs_site:
            links = [f"[Docs site]({doc_sites.site_url(org, repo.name, version=None)})"]
        else:
            links = [f"[GitHub](https://github.com/{org}/{repo.name})"]
        if repo.name in org_docs.other_pages and not repo.docs_site:
            links.append(f"[Pages]({doc_sites.site_url(org, repo.name, version=None)})")
        lines.append(f"| {repo.name} | {', '.join(links)} |")
    return "\n".join(lines) + "\n"


def semver_key(name: str) -> tuple[int, ...]:
    """Extract (major, minor, patch) from a version string for sorting."""
    m = _SEMVER_RE.search(name)
    if m:
        return (int(m.group(1)), int(m.group(2)), int(m.group(3)))
    return (0, 0, 0)


@dataclass(frozen=True)
class ReleaseEntry:
    version: str
    date: str
    filename: str


def collect_releases(releases_dir: Path) -> list[ReleaseEntry]:
    """Collect release note files and extract version/date metadata.

    Returns entries sorted by semver descending (newest first).
    """
    entries: list[ReleaseEntry] = []
    if not releases_dir.is_dir():
        return entries
    for f in releases_dir.glob("v*.md"):
        content = f.read_text(encoding="utf-8")
        first_line = content.lstrip().split("\n", 1)[0]
        m = _HEADER_RE.match(first_line)
        if m:
            entries.append(ReleaseEntry(version=m.group(1), date=m.group(2), filename=f.name))
        else:
            version = f.stem
            entries.append(ReleaseEntry(version=version.lstrip("v"), date="", filename=f.name))
    entries.sort(key=lambda e: semver_key(e.version), reverse=True)
    return entries


def generate_release_index(entries: list[ReleaseEntry]) -> str:
    """Generate releases/index.md content from collected entries."""
    lines = ["# Release Notes", ""]
    if not entries:
        lines.append("No releases yet.")
        return "\n".join(lines) + "\n"
    lines.append("| Version | Date |")
    lines.append("|---------|------|")
    for entry in entries:
        link = f"[{entry.version}]({entry.filename})"
        lines.append(f"| {link} | {entry.date} |")
    return "\n".join(lines) + "\n"


def evidence_link_line(repo: str, tag: str, *, has_asset: bool) -> str | None:
    """Return the CI-evidence download line for a release page, or ``None``.

    Pure: the asset lookup is done by the caller (which passes ``has_asset`` —
    resolved once from a single batched releases listing, not per release), so
    this function stays trivially testable. The asset filename is shared with the
    harvester via :func:`~vergil_tooling.lib.ci_evidence.evidence_asset_name`,
    so the linked name cannot drift from the published one.
    """
    if not has_asset:
        return None
    asset = evidence_asset_name(tag)
    url = f"https://github.com/{repo}/releases/download/{tag}/{asset}"
    return f"**CI Evidence:** All gates passed — full audit bundle available. [Download →]({url})"


def staging_outputs(
    *,
    staged_config: Path,
    docs_dir: Path,
    releases_dir: Path,
    changelog: Path,
    repo: StagedRepo,
) -> list[Path]:
    """The paths that staging the docs sources in place writes.

    :func:`stage_docs` writes the release index, the changelog when there is
    one, one page per release note and, for an org's hub, the Repositories
    page into *docs_dir*; the nav patch goes to *staged_config*, a sibling
    copy of the tracked mkdocs config. A caller that stages in the working
    tree checks that each is gitignored before writing any, so staging never
    dirties it.
    """
    paths = [staged_config, docs_dir / "releases" / "index.md"]
    if changelog.is_file():
        paths.append(docs_dir / "changelog.md")
    paths += [docs_dir / "releases" / e.filename for e in collect_releases(releases_dir)]
    if _hub_of(repo) is not None:
        paths.append(docs_dir / REPOSITORIES_PAGE)
    return paths


def unignored_staging_error(repo_root: Path, paths: list[Path]) -> str | None:
    """The error for staging outputs that are not gitignored, or ``None``.

    Staging in place must never dirty the working tree, so a caller refuses
    before writing anything when this returns a message: a tracked staged
    copy, or a repo whose gitignore predates the staging patterns.
    """
    unignored = [p for p in paths if not git.is_ignored(p)]
    if not unignored:
        return None
    listing = "\n".join(f"  {p.relative_to(repo_root)}" for p in unignored)
    return (
        "docs staging would write paths that are not gitignored:\n"
        f"{listing}\n"
        "Stop tracking any of these that are committed (vrg-git rm --cached <path>).\n"
        "The managed .gitignore fence on develop is fixed by vrg-github-repo-config "
        "update, run by the human or the nightly ops job, through a sync PR; once it "
        "has merged, bring this branch up to date with develop."
    )


def stage_docs(
    *,
    docs_dir: Path,
    releases_dir: Path,
    changelog: Path | None,
    repo: StagedRepo,
    has_evidence_asset: Callable[[str], bool] | None = None,
) -> int:
    """Stage changelog and release notes into the docs build directory.

    When *has_evidence_asset* is given, each staged release page gets a
    CI-evidence download line appended (via :func:`evidence_link_line`) if the
    release carries the evidence asset — ``has_evidence_asset(tag)`` resolves
    that (the impure ``gh`` lookup lives in the caller). For the hub of an org
    with one, the Repositories page is written too, from the org's docs
    inventory; a ``docs`` repo of an org missing from that inventory gets a
    notice instead, and no page.
    Returns the number of release notes staged.
    """
    docs_releases = docs_dir / "releases"
    docs_releases.mkdir(parents=True, exist_ok=True)

    if changelog and changelog.is_file():
        shutil.copy2(changelog, docs_dir / "changelog.md")

    entries = collect_releases(releases_dir)
    for entry in entries:
        src = releases_dir / entry.filename
        dst = docs_releases / entry.filename
        shutil.copy2(src, dst)
        if has_evidence_asset is not None:
            tag = dst.stem
            line = evidence_link_line(repo.slug, tag, has_asset=has_evidence_asset(tag))
            if line is not None:
                with dst.open("a", encoding="utf-8") as fh:
                    fh.write(f"\n{line}\n")

    index_content = generate_release_index(entries)
    (docs_releases / "index.md").write_text(index_content, encoding="utf-8")

    if repo.name == _HUB_REPO_NAME and doc_sites.org_docs(repo.owner) is None:
        print(
            f"NOTICE: docs: {repo.owner} is not in the docs inventory; "
            "no Repositories page is staged",
            file=sys.stderr,
        )
    hub = _hub_of(repo)
    if hub is not None:
        (docs_dir / REPOSITORIES_PAGE).write_text(render_repositories_page(hub), encoding="utf-8")

    return len(entries)


def patch_nav(mkdocs_yml: Path, releases_dir: Path) -> None:
    """Patch mkdocs.yml nav to include release note version entries.

    Scans the releases directory for version files and rebuilds
    the "Release Notes" nav section with semver-sorted entries.
    """
    content = mkdocs_yml.read_text(encoding="utf-8")
    lines = content.split("\n")

    release_notes_idx = None
    index_md_idx = None
    indent = ""

    for i, line in enumerate(lines):
        stripped = line.lstrip()
        if stripped.startswith("- Release Notes:"):
            release_notes_idx = i
        elif release_notes_idx is not None and "releases/index.md" in line:
            index_md_idx = i
            indent = line[: len(line) - len(stripped)]
            break

    if index_md_idx is None:
        return

    end_idx = index_md_idx + 1
    while end_idx < len(lines):
        line = lines[end_idx]
        if not line.strip():
            end_idx += 1
            continue
        line_indent = len(line) - len(line.lstrip())
        base_indent = len(indent)
        if line_indent < base_indent:
            break
        if line_indent == base_indent and "releases/v" not in line:
            break
        end_idx += 1

    entries = collect_releases(releases_dir)
    new_lines = [f"{indent}- {e.version}: releases/{e.filename}" for e in entries]

    lines[index_md_idx + 1 : end_idx] = new_lines
    mkdocs_yml.write_text("\n".join(lines), encoding="utf-8")
