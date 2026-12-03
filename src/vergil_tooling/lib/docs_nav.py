"""The docs navigation check: the rules a built Vergil docs site follows.

A check judges one built MkDocs Material site (the standard is on the hub at
:data:`STANDARD_URL`) by four rules: orphans, the home-page map, the tab cap
and the hub link. It needs no network. A site it cannot judge is a finding,
never a pass, and whether findings fail anything is decided by the caller from
the org's mode in :mod:`vergil_tooling.lib.doc_sites`.
"""

from __future__ import annotations

import posixpath
import sys
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import TYPE_CHECKING, Literal
from urllib.parse import unquote, urlsplit

from vergil_tooling.lib import doc_sites

if TYPE_CHECKING:
    from collections.abc import Container, Mapping, Sequence
    from pathlib import Path

#: The hub's page on the navigation standard, named by every finding.
STANDARD_URL = "https://vergil-project.github.io/docs/management/navigation-standard/"

#: The most top-level entries a tab row may hold, Home included (rule 1).
TAB_CAP = 7

#: The site every crawl starts from, and the page the home-map rule reads.
HOME = "index.html"

#: The hub's repository name. The hub is not a member site, so it has no hub link.
HUB_REPO = "docs"

Rule = Literal["orphan", "home-map", "tab-cap", "hub-link", "unjudged", "docs-link", "coverage"]

#: Where an audit finding comes from: the checkout's strict build, its published
#: site, the docs-link check over its markdown, or the org's lists.
Source = Literal["build", "published", "links", "coverage"]

_HUB_LINK_CLASS = "vrg-hub-link"

# Generated pages that are part of a site but are not content, so they are
# never orphans: the 404 page and the search page, and everything under the
# assets and search directories.
_GENERATED_PAGES = frozenset({"404.html", "search/index.html"})
_GENERATED_PREFIXES = ("assets/", "search/")

# HTML elements that never have content and so never close.
_VOID = frozenset(
    {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "wbr"}
)


@dataclass(frozen=True)
class Finding:
    """One way a site fails a rule, at *path* (a site-relative page, or the
    site directory when the whole site cannot be judged)."""

    rule: Rule
    path: str
    message: str
    #: The audit source the finding is labelled with; the gate leaves it unset.
    source: Source | None = None


@dataclass(frozen=True)
class _Anchor:
    """An ``a`` element of a built page, with the layout regions it sits in.

    *regions* names the parts of the MkDocs Material layout the rules read:
    ``tabs`` (the tab row), ``primary`` (the side panel), ``content`` (the
    page's own content) and ``header`` (the site header). *list_depth* counts
    the lists between the side panel and the anchor, so 1 is its top level.
    """

    href: str | None
    text: str
    classes: frozenset[str]
    regions: frozenset[str]
    list_depth: int


@dataclass(frozen=True)
class _Open:
    tag: str
    regions: frozenset[str]
    list_depth: int


@dataclass
class _PendingAnchor:
    href: str | None
    classes: frozenset[str]
    regions: frozenset[str]
    list_depth: int
    text: list[str] = field(default_factory=list)


_ROOT = _Open(tag="", regions=frozenset(), list_depth=0)


class _SiteParser(HTMLParser):
    """The one HTML parser of the check: it collects every anchor of a page.

    The crawl and the rules both read anchors from it, so the layout regions
    are decided in one place.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.anchors: list[_Anchor] = []
        self._open: list[_Open] = []
        self._pending: _PendingAnchor | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        classes = frozenset((values.get("class") or "").split())
        parent = self._open[-1] if self._open else _ROOT
        regions = parent.regions
        list_depth = parent.list_depth
        if tag == "nav" and "md-tabs" in classes:
            regions = regions | {"tabs"}
        if tag == "nav" and "md-nav--primary" in classes:
            regions = regions | {"primary"}
            list_depth = 0
        if tag == "article" and "md-content__inner" in classes:
            regions = regions | {"content"}
        if tag == "header" and "md-header" in classes:
            regions = regions | {"header"}
        if tag == "ul" and "primary" in regions:
            list_depth += 1
        if tag not in _VOID:
            self._open.append(_Open(tag=tag, regions=regions, list_depth=list_depth))
        if tag == "a":
            self._pending = _PendingAnchor(
                href=values.get("href"),
                classes=classes,
                regions=regions,
                list_depth=list_depth,
            )

    def handle_endtag(self, tag: str) -> None:
        if tag == "a":
            self._finish_anchor()
        for index in range(len(self._open) - 1, -1, -1):
            if self._open[index].tag == tag:
                del self._open[index:]
                break

    def handle_data(self, data: str) -> None:
        if self._pending is not None:
            self._pending.text.append(data)

    def close(self) -> None:
        super().close()
        self._finish_anchor()

    def _finish_anchor(self) -> None:
        if self._pending is None:
            return
        pending = self._pending
        self._pending = None
        self.anchors.append(
            _Anchor(
                href=pending.href,
                text=" ".join("".join(pending.text).split()),
                classes=pending.classes,
                regions=pending.regions,
                list_depth=pending.list_depth,
            )
        )


def _anchors(html: str) -> list[_Anchor]:
    parser = _SiteParser()
    parser.feed(html)
    parser.close()
    return parser.anchors


def _target(known: Container[str], page: str, href: str) -> str | None:
    """Return the page of *known* that *href*, on *page*, links to.

    ``None`` for anything the crawl does not follow: an external URL, a
    root-relative path, a fragment or query on the same page, a path that
    leaves the site, or a path naming no page of the site.
    """
    parts = urlsplit(href)
    if parts.scheme or parts.netloc or parts.path.startswith("/") or not parts.path:
        return None
    path = unquote(parts.path)
    directory = path.endswith("/") or path.rsplit("/", 1)[-1] in {".", ".."}
    resolved = posixpath.normpath(posixpath.join(posixpath.dirname(page), path))
    if resolved == ".." or resolved.startswith("../"):
        return None
    if resolved == ".":
        resolved = ""
    if directory:
        candidate = posixpath.join(resolved, "index.html")
        return candidate if candidate in known else None
    if resolved in known:
        return resolved
    candidate = f"{resolved}/index.html"
    return candidate if candidate in known else None


def _crawl(parsed: Mapping[str, list[_Anchor]], start: str) -> set[str]:
    if start not in parsed:
        return set()
    reached = {start}
    todo = [start]
    while todo:
        page = todo.pop()
        for anchor in parsed[page]:
            if anchor.href is None:
                continue
            target = _target(parsed, page, anchor.href)
            if target is not None and target not in reached:
                reached.add(target)
                todo.append(target)
    return reached


def crawl(pages: Mapping[str, str], start: str) -> set[str]:
    """Return the pages reached from *start* over in-site links.

    *pages* maps a site-relative path to its HTML. Every anchor counts, the
    navigation entries included. A start page not in *pages* reaches nothing.
    """
    return _crawl({path: _anchors(html) for path, html in pages.items()}, start)


def _finding(rule: Rule, path: str, detail: str) -> Finding:
    """Build a finding; every message names :data:`STANDARD_URL`."""
    return Finding(rule=rule, path=path, message=f"{detail}; see {STANDARD_URL}")


def _is_generated(path: str) -> bool:
    return path in _GENERATED_PAGES or path.startswith(_GENERATED_PREFIXES)


def _read_site(site_dir: Path) -> dict[str, str]:
    return {
        page.relative_to(site_dir).as_posix(): page.read_text(encoding="utf-8")
        for page in sorted(site_dir.rglob("*.html"))
        if page.is_file()
    }


def _orphans(parsed: Mapping[str, list[_Anchor]]) -> list[Finding]:
    reached = _crawl(parsed, HOME)
    return [
        _finding(
            "orphan",
            path,
            "no link or navigation entry from the home page reaches this page",
        )
        for path in sorted(parsed)
        if path not in reached and not _is_generated(path)
    ]


def _content_links(known: Container[str], home: list[_Anchor]) -> set[str]:
    links: set[str] = set()
    for anchor in home:
        if "content" in anchor.regions and anchor.href is not None:
            target = _target(known, HOME, anchor.href)
            if target is not None:
                links.add(target)
    return links


def _sections(home: list[_Anchor]) -> list[_Anchor]:
    """The top-level sections: the tab row's entries, or with no tab row the
    side panel's top level."""
    tabs = [anchor for anchor in home if "tabs" in anchor.regions]
    if tabs:
        return tabs
    return [anchor for anchor in home if "primary" in anchor.regions and anchor.list_depth == 1]


def _section_linked(target: str, linked: set[str]) -> bool:
    directory = posixpath.dirname(target)
    if not directory:
        return target in linked
    return any(link == target or link.startswith(f"{directory}/") for link in linked)


def _home_map(known: Container[str], home: list[_Anchor]) -> list[Finding]:
    """Every top-level section must be linked from the home page's content."""
    linked = _content_links(known, home)
    findings: list[Finding] = []
    for section in _sections(home):
        if section.href is None:
            continue
        target = _target(known, HOME, section.href)
        if target is None or target == HOME or _section_linked(target, linked):
            continue
        name = section.text or target
        findings.append(
            _finding(
                "home-map",
                target,
                f"top-level section {name!r} is not linked from the home page's content",
            )
        )
    return findings


def _tab_cap(home: list[_Anchor]) -> list[Finding]:
    tabs = sum(1 for anchor in home if "tabs" in anchor.regions)
    if tabs <= TAB_CAP:
        return []
    return [
        _finding(
            "tab-cap",
            HOME,
            f"the tab row has {tabs} top-level entries, more than the {TAB_CAP} allowed "
            "(Home included)",
        )
    ]


def _has_hub_link(anchors: list[_Anchor], expected: str) -> bool:
    return any(
        anchor.href == expected and _HUB_LINK_CLASS in anchor.classes and "header" in anchor.regions
        for anchor in anchors
    )


def _hub_links(
    parsed: Mapping[str, list[_Anchor]], *, org: str | None, repo: str | None
) -> list[Finding]:
    """Every page of a member site carries the header link to its org's hub."""
    hub = doc_sites.org_docs(org) if org is not None else None
    if hub is None or not hub.has_hub or repo == HUB_REPO:
        return []
    expected = doc_sites.hub_url(hub.org)
    return [
        _finding("hub-link", path, f"the site header has no link to the hub at {expected}")
        for path in sorted(parsed)
        if not _has_hub_link(parsed[path], expected)
    ]


def check_site(site_dir: Path, *, org: str | None, repo: str | None) -> list[Finding]:
    """Judge the built site in *site_dir* and return its findings.

    *org* and *repo* name the checkout the site was built from, and either is
    ``None`` when it could not be identified. An unknown or ``None`` org skips
    the hub link, which needs the org's lists. A site that cannot be read or
    has no home page is one ``unjudged`` finding.
    """
    if not site_dir.is_dir():
        return [_finding("unjudged", str(site_dir), "not a site directory")]
    try:
        pages = _read_site(site_dir)
    except (OSError, UnicodeDecodeError) as exc:
        return [_finding("unjudged", str(site_dir), f"cannot read the site: {exc}")]
    if HOME not in pages:
        return [_finding("unjudged", str(site_dir), f"no {HOME} to start the crawl from")]
    parsed = {path: _anchors(html) for path, html in pages.items()}
    return [
        *_orphans(parsed),
        *_home_map(parsed, parsed[HOME]),
        *_tab_cap(parsed[HOME]),
        *_hub_links(parsed, org=org, repo=repo),
    ]


def checkout_identity(repo_root: Path) -> tuple[str | None, str | None]:
    """Return the ``(org, repo)`` of the checkout at *repo_root*, from its
    GitHub origin. With no GitHub origin both are ``None``: the checkout's org
    and repo are not identified, so nothing is guessed from its directory."""
    origin = doc_sites.repo_origin(repo_root)
    if origin is None:
        return None, None
    return origin


def org_notice(org: str | None) -> str | None:
    """Return the notice that an org the lists do not know is report-only, or
    ``None`` when the org is listed."""
    if org is None:
        return (
            "NOTICE: docs-nav: the checkout's org and repo could not be identified "
            "(no GitHub origin); findings are report-only"
        )
    if doc_sites.org_docs(org) is None:
        return f"NOTICE: docs-nav: org {org} is not in the lists; findings are report-only"
    return None


def report(findings: Sequence[Finding], *, enforcing: bool) -> bool:
    """Print each finding to stderr, as ``ERROR:`` when *enforcing* and
    ``WARNING:`` otherwise. Return whether the findings fail the gate."""
    label = "ERROR" if enforcing else "WARNING"
    for finding in findings:
        line = f"{label}: docs-nav: {finding.rule}: {finding.path}: {finding.message}"
        print(line, file=sys.stderr)
    return enforcing and bool(findings)
