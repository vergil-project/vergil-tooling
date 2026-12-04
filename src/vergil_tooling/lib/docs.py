"""Docs staging and nav patching utilities."""

from __future__ import annotations

import json
import re
import shutil
import sys
from dataclasses import dataclass
from importlib.resources import files
from typing import TYPE_CHECKING

from vergil_tooling.lib import doc_sites, docs_nav, git
from vergil_tooling.lib.ci_evidence import evidence_asset_name

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from vergil_tooling.lib.doc_sites import OrgDocs

_SEMVER_RE = re.compile(r"v?(\d+)\.(\d+)\.(\d+)")
_HEADER_RE = re.compile(r"^#\s+Release\s+(\S+)\s+\((\d{4}-\d{2}-\d{2})\)")
_TOP_KEY_RE = re.compile(r"^([A-Za-z_][\w-]*):(.*)$")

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


#: The changelog page staged for a repo with no CHANGELOG.md yet (before its
#: first release), so the nav's Changelog entry still resolves in a strict build.
CHANGELOG_PLACEHOLDER = "# Changelog\n\nNo releases yet.\n"


def staging_outputs(
    *,
    staged_config: Path,
    docs_dir: Path,
    releases_dir: Path,
    changelog: Path,
    repo: StagedRepo,
    hub_link_dir: Path | None = None,
) -> list[Path]:
    """The paths that staging the docs sources in place writes.

    :func:`stage_docs` writes the changelog page (a copy of the changelog, or
    a placeholder when there is none), the release index, one page per release
    note and, for an org's hub, the Repositories page into *docs_dir*; the nav
    patch goes to *staged_config*, a sibling copy of the tracked mkdocs config.
    When the hub link is staged
    (*hub_link_dir* is the overrides directory beside the config, see
    :func:`hub_link_for`), the directory's partial is listed. It is listed as
    a file inside the directory: git reads a directory path that does not
    exist yet as a file, which the directory's ignore pattern does not match.
    A caller that stages in the working tree checks that each is gitignored
    before writing any, so staging never dirties it.
    """
    paths = [staged_config, docs_dir / "releases" / "index.md", docs_dir / "changelog.md"]
    paths +=[docs_dir / "releases" / e.filename for e in collect_releases(releases_dir)]
    if _hub_of(repo) is not None:
        paths.append(docs_dir / REPOSITORIES_PAGE)
    if hub_link_dir is not None:
        paths.append(hub_link_dir / _HUB_PARTIAL)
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

    *changelog* is the source CHANGELOG.md, or ``None`` (or a path that is not a
    file) for a repo with none yet: the changelog page is then the placeholder
    :data:`CHANGELOG_PLACEHOLDER`, so the nav's Changelog entry still builds.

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

    if changelog is not None and changelog.is_file():
        shutil.copy2(changelog, docs_dir / "changelog.md")
    else:
        (docs_dir / "changelog.md").write_text(CHANGELOG_PLACEHOLDER, encoding="utf-8")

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


# -- the header link to the hub on member sites (epic .github#1668, Task 6b) ------

#: The directory, beside the mkdocs config, that a member site's staged build
#: takes its theme overrides from. The managed base gitignore ignores it.
HUB_OVERRIDES_DIR = "overrides.staged"

# The partial that renders the hub link: a copy of Material's source.html with
# the anchor added (data/docs_overrides/partials/source.html). Material's
# header includes it inside the header, beside the repo link.
_HUB_PARTIAL = "partials/source.html"

# A site that overrides one of these keeps its own header, so staging adds no
# hub link to it; the hub-link rule of docs_nav reports the site instead.
_OWN_HEADER_PARTIALS = ("partials/header.html", "partials/source.html")


class DocsStagingError(ValueError):
    """A docs staging step that cannot stage the hub link; the message says why."""


@dataclass(frozen=True)
class HubLink:
    """The header link to an org's hub that a member site's staged build carries.

    *custom_dir* is the site's own ``theme.custom_dir`` as its config writes it,
    or ``None``. Staging copies that directory into the staged one.
    """

    url: str
    label: str
    custom_dir: str | None


def split_repo(repo: str) -> tuple[str, str]:
    """Split ``owner/name`` into its owner and name, or fail naming the value."""
    owner, sep, name = repo.partition("/")
    if not sep or not owner or not name:
        msg = f"repository {repo!r} is not owner/name"
        raise DocsStagingError(msg)
    return owner, name


def hub_link_for(*, org: str | None, repo: str | None, config: Path) -> HubLink | None:
    """Return the hub link the staged build of this checkout carries, or ``None``.

    This is the one predicate CI's staging, the local gate's and the audit's
    share, so they agree on whether the link is staged. A member site is a repo
    of an org with a hub, other than the hub's own repo; an unidentified checkout
    or an org without a hub stages nothing. The config (the site's ``mkdocs.yml``)
    is read only for a member site, because its ``theme:`` mapping takes the link.

    ``None`` also comes back for a site that already overrides its header (its
    header is judged by the hub-link rule, not overwritten) and for a config that
    is already staged. Raises :class:`DocsStagingError` for a config whose
    ``theme:`` or ``extra:`` is not a block mapping, that has no ``theme:``, or
    that sets ``extra.vergil_hub`` by hand.
    """
    if org is None or repo is None:
        return None
    hub = doc_sites.org_docs(org)
    if hub is None or not hub.has_hub or repo == docs_nav.HUB_REPO:
        return None
    if not config.is_file():
        msg = f"no mkdocs config at {config} to stage the hub link into"
        raise DocsStagingError(msg)
    lines = config.read_text(encoding="utf-8").split("\n")
    theme = _block(lines, "theme")
    if theme is None:
        msg = f"{config}: no theme: mapping to stage the hub link into"
        raise DocsStagingError(msg)
    custom_dir: str | None = None
    if "custom_dir" in _children(lines, theme):
        custom_dir = _children(lines, theme)["custom_dir"][1] or None
    extra = _block(lines, "extra")
    if extra is not None and "vergil_hub" in _children(lines, extra):
        if custom_dir == HUB_OVERRIDES_DIR:
            return None
        msg = f"{config}: extra.vergil_hub is already set; remove it to stage the hub link"
        raise DocsStagingError(msg)
    if (
        custom_dir is not None
        and custom_dir != HUB_OVERRIDES_DIR
        and _owns_header(config.parent / custom_dir)
    ):
        return None
    return HubLink(url=doc_sites.hub_url(hub.org), label=hub.hub_label, custom_dir=custom_dir)


def _owns_header(directory: Path) -> bool:
    return any((directory / partial).is_file() for partial in _OWN_HEADER_PARTIALS)


def _hub_partial() -> bytes:
    return (
        files("vergil_tooling.data") / "docs_overrides" / "partials" / "source.html"
    ).read_bytes()


def stage_hub_link(link: HubLink, config_dir: Path) -> Path:
    """Write the hub link's overrides directory beside the config; return it.

    A site's own ``custom_dir`` is copied in first, then the partial is added. A
    stale directory is removed before it is rewritten; it is build output. A
    ``custom_dir`` already named :data:`HUB_OVERRIDES_DIR` is an earlier staging,
    so its contents are kept and only the partial is written.
    """
    out = config_dir / HUB_OVERRIDES_DIR
    if link.custom_dir != HUB_OVERRIDES_DIR:
        if out.exists():
            shutil.rmtree(out)
        if link.custom_dir is None:
            out.mkdir(parents=True)
        else:
            source = config_dir / link.custom_dir
            if not source.is_dir():
                msg = f"theme.custom_dir {link.custom_dir!r} is not a directory: {source}"
                raise DocsStagingError(msg)
            shutil.copytree(source, out)
    partial = out / _HUB_PARTIAL
    partial.parent.mkdir(parents=True, exist_ok=True)
    partial.write_bytes(_hub_partial())
    return out


def merge_hub_link(config_text: str, link: HubLink) -> str:
    """Return *config_text* with the hub link merged into its mappings.

    The merge is text based, so a tag YAML cannot load (``!relative``) survives.
    The ``vergil_hub`` entry goes at the end of the ``extra:`` mapping, created
    when absent, and ``theme.custom_dir`` is set at the end of the ``theme:``
    mapping (or replaced in place). Existing keys are kept and no second
    top-level key is written.
    """
    lines = config_text.rstrip("\n").split("\n")
    extra = _block(lines, "extra")
    entry = ["vergil_hub:", f"  url: {json.dumps(link.url)}", f"  label: {json.dumps(link.label)}"]
    if extra is None:
        lines += ["extra:", *(f"  {line}" for line in entry)]
    else:
        if "vergil_hub" in _children(lines, extra):
            msg = "extra.vergil_hub is already set; the hub link is not merged twice"
            raise DocsStagingError(msg)
        pad = " " * extra.indent
        lines[extra.end + 1 : extra.end + 1] = [f"{pad}{line}" for line in entry]
    theme = _block(lines, "theme")
    if theme is None:
        msg = "no theme: mapping to stage the hub link into"
        raise DocsStagingError(msg)
    value = f"{' ' * theme.indent}custom_dir: {HUB_OVERRIDES_DIR}"
    children = _children(lines, theme)
    if "custom_dir" in children:
        lines[children["custom_dir"][0]] = value
    else:
        lines[theme.end + 1 : theme.end + 1] = [value]
    return "\n".join(lines) + "\n"


def apply_hub_link(config: Path, *, org: str | None, repo: str | None) -> HubLink | None:
    """Merge the hub link into the config in place when it is staged; return it.

    Used by ``vrg-docs-patch-nav`` and the local gate, on the staged copy of the
    config. Returns ``None`` and leaves the file alone when the link is not staged.
    """
    link = hub_link_for(org=org, repo=repo, config=config)
    if link is None:
        return None
    config.write_text(merge_hub_link(config.read_text(encoding="utf-8"), link), encoding="utf-8")
    return link


@dataclass(frozen=True)
class _Block:
    """A top-level block mapping: its key's line, its last non-blank line, its children's indent."""

    start: int
    end: int
    indent: int


def _scalar(value: str) -> str:
    text = value.split(" #", 1)[0].strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        text = text[1:-1]
    return text


def _block(lines: list[str], key: str) -> _Block | None:
    """Return the top-level *key* block mapping, ``None`` when absent, and fail on a non-mapping."""
    found: list[tuple[int, str]] = []
    for i, line in enumerate(lines):
        match = _TOP_KEY_RE.match(line)
        if match is not None and match.group(1) == key:
            found.append((i, match.group(2)))
    if not found:
        return None
    if len(found) > 1:
        msg = f"the mkdocs config has more than one top-level {key}: key"
        raise DocsStagingError(msg)
    start, rest = found[0]
    if _scalar(rest):
        msg = f"the mkdocs config's {key}: is not a block mapping ({_scalar(rest)})"
        raise DocsStagingError(msg)
    end = start
    indent = 0
    for j in range(start + 1, len(lines)):
        line = lines[j]
        if not line.strip():
            continue
        if not line.startswith(" "):
            break
        if indent == 0 and not line.lstrip().startswith("#"):
            indent = len(line) - len(line.lstrip(" "))
        end = j
    return _Block(start=start, end=end, indent=indent or 2)


def _children(lines: list[str], block: _Block) -> dict[str, tuple[int, str]]:
    """Map each direct child key of *block* to its line index and scalar value."""
    children: dict[str, tuple[int, str]] = {}
    for j in range(block.start + 1, block.end + 1):
        line = lines[j]
        body = line.lstrip(" ")
        if not body or body.startswith("#") or len(line) - len(body) != block.indent:
            continue
        key, sep, value = body.partition(":")
        if sep:
            children[key.strip()] = (j, _scalar(value))
    return children
