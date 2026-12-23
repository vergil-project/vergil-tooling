"""The docs navigation check's rules on built sites (epic .github#1668, Task 4).

The fixture ``data/docs_nav/member`` is a small site shaped like MkDocs
Material output that conforms to every rule the gate judges. Each test copies
it and changes one thing.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import urllib.error
from email.message import Message
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import MagicMock, patch

import pytest

from vergil_tooling.lib import doc_sites
from vergil_tooling.lib.docs_nav import (
    REPO_LIST_LIMIT,
    STANDARD_URL,
    BuildError,
    FetchError,
    audit_build,
    audit_published,
    audit_published_site,
    check_site,
    checkout_identity,
    coverage,
    crawl,
    fetch_published,
    http_fetch,
    org_inventory,
)

if TYPE_CHECKING:
    from vergil_tooling.lib.docs_nav import Finding

_FIXTURE = Path(__file__).resolve().parent / "data" / "docs_nav" / "member"
_TABS = re.compile(r'<nav class="md-tabs".*?</nav>\n', re.DOTALL)
_TAB_LAST = '<a href="management/" class="md-tabs__link">Management</a></li>'
_NAV_LAST = (
    '<li class="md-nav__item"><a href="management/" class="md-nav__link">Management</a></li>'
)
_EXTRA_TAB = '<li class="md-tabs__item"><a href="logbook/" class="md-tabs__link">Extra</a></li>'
_EXTRA_NAV = '<li class="md-nav__item"><a href="logbook/" class="md-nav__link">Extra</a></li>'


_ABOUT_TAB = '<li class="md-tabs__item"><a href="about.html" class="md-tabs__link">About</a></li>'


def _member(tmp_path: Path) -> Path:
    site = tmp_path / "site"
    shutil.copytree(_FIXTURE, site)
    return site


def _rewrite(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert text.count(old) == 1, f"{old!r} must occur once in {path.name}"
    path.write_text(text.replace(old, new), encoding="utf-8")


def _pages(site: Path) -> dict[str, str]:
    return {
        page.relative_to(site).as_posix(): page.read_text(encoding="utf-8")
        for page in site.rglob("*.html")
    }


def _found(findings: list[Finding], rule: str) -> list[tuple[str, str]]:
    return [(f.rule, f.path) for f in findings if f.rule == rule]


def test_conforming_member_site_has_no_findings(tmp_path: Path) -> None:
    site = _member(tmp_path)
    assert check_site(site, org="vergil-project", repo="vergil-tooling") == []


def test_orphan_page_reported(tmp_path: Path) -> None:
    site = _member(tmp_path)
    shutil.copyfile(site / "logbook" / "day.html", site / "logbook" / "stray.html")

    findings = check_site(site, org="vergil-project", repo="vergil-tooling")

    assert _found(findings, "orphan") == [("orphan", "logbook/stray.html")]
    assert len(findings) == 1
    assert STANDARD_URL in findings[0].message


_STAGED_PAGES = ("changelog/index.html", "releases/index.html", "releases/v1.0.0/index.html")


def _stage(site: Path, page: str) -> None:
    """Add *page* to *site* as a copy of the fixture's day page."""
    (site / page).parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(site / "logbook" / "day.html", site / page)


def test_staged_changelog_and_release_pages_not_orphans(tmp_path: Path) -> None:
    site = _member(tmp_path)
    for page in _STAGED_PAGES:
        _stage(site, page)

    # Nothing links these pages, and they are generated, so none is an orphan.
    assert crawl(_pages(site), "index.html").isdisjoint(_STAGED_PAGES)
    findings = check_site(site, org="vergil-project", repo="vergil-tooling")
    assert _found(findings, "orphan") == []


def test_linked_page_outside_nav_not_orphan(tmp_path: Path) -> None:
    site = _member(tmp_path)
    # day.html is in no navigation, only linked from logbook/index.html's content.
    assert "day.html" not in (site / "index.html").read_text(encoding="utf-8")

    assert "logbook/day.html" in crawl(_pages(site), "index.html")
    assert check_site(site, org="vergil-project", repo="vergil-tooling") == []


def test_home_map_tab_only_section_is_finding(tmp_path: Path) -> None:
    site = _member(tmp_path)
    # Logbook stays reachable through the tab row, but the home page's content
    # no longer links into it.
    _rewrite(site / "index.html", '<a href="logbook/">Logbook</a>', "Logbook")

    findings = check_site(site, org="vergil-project", repo="vergil-tooling")

    assert [(f.rule, f.path) for f in findings] == [("home-map", "logbook/index.html")]
    assert "Logbook" in findings[0].message


@pytest.mark.parametrize(
    ("section", "page"),
    [("releases/", "releases/index.html"), ("changelog/", "changelog/index.html")],
)
def test_home_map_generated_section_needs_no_home_link(
    tmp_path: Path, section: str, page: str
) -> None:
    site = _member(tmp_path)
    _stage(site, page)
    tab = f'<li class="md-tabs__item"><a href="{section}" class="md-tabs__link">Output</a></li>'
    nav = f'<li class="md-nav__item"><a href="{section}" class="md-nav__link">Output</a></li>'
    _rewrite(site / "index.html", _TAB_LAST, _TAB_LAST + tab)
    _rewrite(site / "index.html", _NAV_LAST, _NAV_LAST + nav)
    # The home page's content does not link the section, which is generated: only
    # its tab and navigation entries do.
    findings = check_site(site, org="vergil-project", repo="vergil-tooling")

    assert _found(findings, "home-map") == []


@pytest.mark.parametrize(
    ("entries", "tabs", "expected"),
    [
        (7, True, []),
        (8, True, ["tab-cap"]),
        (8, False, []),
    ],
)
def test_tab_cap_eight_entries_is_finding(
    tmp_path: Path, entries: int, tabs: bool, expected: list[str]
) -> None:
    site = _member(tmp_path)
    home = site / "index.html"
    if tabs:
        _rewrite(home, _TAB_LAST, _TAB_LAST + _EXTRA_TAB * (entries - 3))
    else:
        text = home.read_text(encoding="utf-8")
        stripped = _TABS.sub("", text)
        assert stripped != text
        home.write_text(stripped, encoding="utf-8")
        _rewrite(home, _NAV_LAST, _NAV_LAST + _EXTRA_NAV * (entries - 3))

    findings = check_site(site, org="vergil-project", repo="vergil-tooling")

    assert [f.rule for f in findings if f.rule == "tab-cap"] == expected


@pytest.mark.parametrize(
    ("org", "repo", "missing"),
    [
        ("vergil-project", "vergil-tooling", ["management/index.html"]),
        ("vergil-project", "docs", []),
        ("mq-rest-admin-project", "mq-rest-admin-go", []),
        (None, "vergil-tooling", []),
        (None, None, []),
        ("nope", "vergil-tooling", []),
    ],
)
def test_hub_link_missing_on_member_site(
    tmp_path: Path, org: str | None, repo: str | None, missing: list[str]
) -> None:
    site = _member(tmp_path)
    _rewrite(site / "management" / "index.html", 'class="vrg-hub-link"', 'class="other-link"')

    findings = check_site(site, org=org, repo=repo)

    assert _found(findings, "hub-link") == [("hub-link", path) for path in missing]


def test_checkout_without_origin_has_no_identity(tmp_path: Path) -> None:
    with patch("vergil_tooling.lib.doc_sites.repo_origin", return_value=None):
        assert checkout_identity(tmp_path) == (None, None)


def test_checkout_with_origin_identity(tmp_path: Path) -> None:
    with patch(
        "vergil_tooling.lib.doc_sites.repo_origin",
        return_value=("vergil-project", "vergil-tooling"),
    ):
        assert checkout_identity(tmp_path) == ("vergil-project", "vergil-tooling")


def test_checkout_identity_from_forge_origin(tmp_path: Path, forge_home: Path) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)  # noqa: S607
    origin = "http://forge.home.arpa:3300/vergil-project/vergil-tooling.git"
    subprocess.run(
        ["git", "-C", str(tmp_path), "remote", "add", "origin", origin],  # noqa: S607
        check=True,
    )
    assert checkout_identity(tmp_path) == ("vergil-project", "vergil-tooling")


def test_crawl_ignores_external_and_special_targets() -> None:
    pages = {
        "index.html": (
            '<a href="#x">x</a><a href="mailto:a@example.org">mail</a>'
            '<a href="https://vergil-project.github.io/other/">other</a>'
            '<a href="logbook/">logbook</a><a name="top">Top</a><a href="../../escape.html">out</a>'
        ),
        "logbook/index.html": (
            '<a href="../">home</a><a href="#y">y</a><a href="../../escape.html">out</a>'
        ),
        "escape.html": "<p>reached only by leaving the site</p>",
        "other/index.html": "<p>linked only from another site</p>",
    }

    assert crawl(pages, "index.html") == {"index.html", "logbook/index.html"}


def test_crawl_never_reports_special_files_as_orphans(tmp_path: Path) -> None:
    site = _member(tmp_path)
    (site / "assets" / "app.js").write_text("console.log(1);\n", encoding="utf-8")

    reached = crawl(_pages(site), "index.html")
    assert {"404.html", "search/index.html"}.isdisjoint(reached)

    findings = check_site(site, org="vergil-project", repo="vergil-tooling")
    assert _found(findings, "orphan") == []


def test_crawl_follows_directory_link_without_slash() -> None:
    pages = {
        "index.html": '<a href="logbook">logbook</a><a href="nope.html">nope</a>',
        "logbook/index.html": "<p>a section index</p>",
    }

    assert crawl(pages, "index.html") == {"index.html", "logbook/index.html"}


def test_crawl_without_start_page_reaches_nothing() -> None:
    assert crawl({"other.html": "<p>x</p>"}, "index.html") == set()


def test_parser_tolerates_unbalanced_markup() -> None:
    pages = {
        "index.html": '<div><span><a href="x/">x</a></div></span><a href="y/">y</a>',
        "x/index.html": "<p>x</p>",
        "y/index.html": "<p>y</p>",
    }

    assert crawl(pages, "index.html") == {"index.html", "x/index.html", "y/index.html"}


def test_home_map_ignores_external_content_links(tmp_path: Path) -> None:
    site = _member(tmp_path)
    # Logbook is reachable only through the tab row, and the home page's
    # content links out to a page of another site instead.
    _rewrite(
        site / "index.html",
        '<a href="logbook/">Logbook</a>',
        'Logbook <a href="https://example.org/">elsewhere</a>',
    )

    findings = check_site(site, org="vergil-project", repo="vergil-tooling")

    assert _found(findings, "home-map") == [("home-map", "logbook/index.html")]


@pytest.mark.parametrize("linked", [True, False])
def test_home_map_root_page_section(tmp_path: Path, linked: bool) -> None:
    site = _member(tmp_path)
    shutil.copyfile(site / "404.html", site / "about.html")
    _rewrite(site / "index.html", _TAB_LAST, _TAB_LAST + _ABOUT_TAB)
    if linked:
        _rewrite(
            site / "index.html",
            '<a href="management/">Management</a>',
            '<a href="management/">Management</a> <a href="about.html">About</a>',
        )

    findings = check_site(site, org="vergil-project", repo="vergil-tooling")

    expected = [] if linked else [("home-map", "about.html")]
    assert _found(findings, "home-map") == expected


def test_home_map_skips_tab_entries_that_name_no_page(tmp_path: Path) -> None:
    site = _member(tmp_path)
    _rewrite(
        site / "index.html",
        _TAB_LAST,
        _TAB_LAST + '<li class="md-tabs__item"><a class="md-tabs__link">Label</a></li>'
        '<li class="md-tabs__item"><a href="missing/" class="md-tabs__link">Missing</a></li>',
    )

    assert check_site(site, org="vergil-project", repo="vergil-tooling") == []


def test_unreadable_site_is_unjudged(tmp_path: Path) -> None:
    missing = check_site(tmp_path / "absent", org="vergil-project", repo="vergil-tooling")
    assert [f.rule for f in missing] == ["unjudged"]
    assert STANDARD_URL in missing[0].message

    no_index = tmp_path / "no-index"
    no_index.mkdir()
    (no_index / "a.html").write_text("<p>not the home page</p>", encoding="utf-8")
    assert [f.rule for f in check_site(no_index, org=None, repo="x")] == ["unjudged"]

    binary = tmp_path / "binary"
    binary.mkdir()
    (binary / "index.html").write_bytes(b"\xff\xfe\x00")
    assert [f.rule for f in check_site(binary, org=None, repo="x")] == ["unjudged"]


# -- the audit (epic .github#1668, Task 5) ----------------------------------------

_START = "https://vergil-project.github.io/vergil-tooling/dev/"


class _Served:
    """A fake fetcher over full URLs; it records each request, and *redirects*
    maps a requested URL to the URL it finally lands on."""

    def __init__(self, pages: dict[str, str], redirects: dict[str, str] | None = None) -> None:
        self.pages = pages
        self.redirects = redirects or {}
        self.calls: list[str] = []

    def __call__(self, url: str) -> tuple[str, str]:
        self.calls.append(url)
        if url not in self.pages:
            raise FetchError("HTTP 404")
        return self.redirects.get(url, url), self.pages[url]


def _html(*hrefs: str) -> str:
    links = "".join(f'<p><a href="{href}">x</a></p>' for href in hrefs)
    return f"<html><body>{links}</body></html>"


def _sitemap(locs: list[str]) -> str:
    entries = "".join(f"<url><loc>{loc}</loc></url>" for loc in locs)
    return f'<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{entries}</urlset>'


def _published_site(start: str, pages: dict[str, str]) -> dict[str, str]:
    """Serve *pages* (site-relative keys) under *start*, with a sitemap listing
    each of them as mkdocs writes one."""
    served = {start + key: html for key, html in pages.items()}
    if "index.html" in pages:
        served[start] = pages["index.html"]
    locs = [start + key.removesuffix("index.html") for key in pages]
    served[start + "sitemap.xml"] = _sitemap(locs)
    return served


def _paths(findings: list[Finding]) -> list[tuple[str, str, str | None]]:
    return [(f.rule, f.path, f.source) for f in findings]


def test_audit_published_crawl_stays_under_dev() -> None:
    served_pages = _published_site(
        _START,
        {
            "index.html": _html("../latest/", "../2.1/", "guides/"),
            "guides/index.html": _html("../../latest/", "../../2.1/guides/"),
        },
    )
    served_pages["https://vergil-project.github.io/vergil-tooling/latest/index.html"] = _html()
    served = _Served(served_pages)

    assert audit_published(_START, org=None, repo=None, fetch=served) == []

    assert served.calls
    assert all(url.startswith(_START) for url in served.calls)


def test_audit_unversioned_site_crawls_root() -> None:
    root = "https://vergil-project.github.io/docs/"
    served = _Served(
        _published_site(
            root, {"index.html": _html("management/"), "management/index.html": _html("../")}
        )
    )

    assert audit_published_site("vergil-project", "docs", fetch=served) == []

    assert served.calls[0] == root


def test_audit_versioned_site_crawls_dev() -> None:
    # mq-rest-admin-project has no hub, so its pages owe no hub link.
    start = "https://mq-rest-admin-project.github.io/mq-rest-admin-go/dev/"
    served = _Served(_published_site(start, {"index.html": _html()}))

    assert audit_published_site("mq-rest-admin-project", "mq-rest-admin-go", fetch=served) == []

    assert served.calls[0] == start


def test_audit_published_generated_page_orphan() -> None:
    served = _Served(
        _published_site(_START, {"index.html": _html(), "activity/index.html": _html()})
    )

    findings = audit_published(_START, org=None, repo=None, fetch=served)

    assert _paths(findings) == [("orphan", "activity/index.html", "published")]


def test_audit_fetch_failure_is_unjudged() -> None:
    findings = audit_published(_START, org=None, repo=None, fetch=_Served({}))

    assert _paths(findings) == [("unjudged", _START, "published")]
    assert STANDARD_URL in findings[0].message


def test_audit_sitemap_failure_is_unjudged_and_home_still_judged() -> None:
    served = _Served({_START: _html()})

    findings = audit_published(_START, org=None, repo=None, fetch=served)

    assert _paths(findings) == [("unjudged", _START + "sitemap.xml", "published")]


def test_audit_page_cap_is_unjudged() -> None:
    served = _Served(
        _published_site(
            _START,
            {"index.html": _html("a/", "b/"), "a/index.html": _html(), "b/index.html": _html()},
        )
    )

    pages, findings = fetch_published(_START, fetch=served, page_cap=2)

    assert len(pages) == 2
    assert _paths(findings) == [("unjudged", _START, None)]
    assert "more than 2 pages" in findings[0].message


def test_audit_redirect_outside_site_is_unjudged() -> None:
    pages = _published_site(_START, {"index.html": _html("guides/"), "guides/index.html": _html()})
    outside = "https://elsewhere.example/"

    home = _Served(pages, redirects={_START: outside})
    assert _paths(audit_published(_START, org=None, repo=None, fetch=home)) == [
        ("unjudged", _START, "published")
    ]

    page = _Served(pages, redirects={_START + "guides/index.html": outside + "x/"})
    assert _paths(audit_published(_START, org=None, repo=None, fetch=page)) == [
        ("unjudged", _START + "guides/index.html", "published")
    ]


def test_audit_follows_only_site_pages() -> None:
    pages = {
        "index.html": _html(
            "style.css", "mailto:a@b.example", "https://other.example/x/", "#top", "guides"
        ),
        "guides/index.html": _html("../index.html?x=1"),
    }
    served = _Served(_published_site(_START, pages))

    assert audit_published(_START, org=None, repo=None, fetch=served) == []

    assert sorted(served.calls) == sorted(
        [_START, _START + "sitemap.xml", _START + "guides/index.html"]
    )


def test_audit_linked_page_that_cannot_be_fetched_is_unjudged() -> None:
    pages = {"index.html": _html("missing/")}
    served = _Served(_published_site(_START, pages))

    findings = audit_published(_START, org=None, repo=None, fetch=served)

    assert _paths(findings) == [
        ("unjudged", _START + "missing/index.html", "published"),
    ]


def test_audit_anchor_without_href_is_not_a_link() -> None:
    served = _Served(_published_site(_START, {"index.html": '<p><a name="top">x</a></p>'}))

    assert audit_published(_START, org=None, repo=None, fetch=served) == []
    assert served.calls == [_START, _START + "sitemap.xml"]


def test_audit_published_site_without_identity_is_unjudged() -> None:
    no_origin = audit_published_site(None, None, fetch=_Served({}))
    unlisted = audit_published_site("nope", "vergil-tooling", fetch=_Served({}))

    assert _paths(no_origin) == [("unjudged", "published site", "published")]
    assert _paths(unlisted) == [("unjudged", "published site", "published")]


def test_audit_build_failure_is_finding() -> None:
    def build() -> Path:
        msg = "strict mkdocs build of docs/site/mkdocs.yml exited 1"
        raise BuildError(msg)

    findings = audit_build(build, org=None, repo=None, where="docs/site/mkdocs.yml")

    assert _paths(findings) == [("unjudged", "docs/site/mkdocs.yml", "build")]
    assert "exited 1" in findings[0].message


def test_audit_build_judges_the_site_and_removes_it(tmp_path: Path) -> None:
    site = _member(tmp_path)
    shutil.copyfile(site / "logbook" / "day.html", site / "logbook" / "stray.html")

    findings = audit_build(
        lambda: site, org="vergil-project", repo="vergil-tooling", where="docs/site/mkdocs.yml"
    )

    assert _paths(findings) == [("orphan", "logbook/stray.html", "build")]
    assert not site.exists()


def test_audit_reports_every_finding(tmp_path: Path) -> None:
    site = _member(tmp_path)
    _rewrite(site / "index.html", _TAB_LAST, _TAB_LAST + _EXTRA_TAB * 5)
    shutil.copyfile(site / "logbook" / "day.html", site / "logbook" / "stray.html")
    shutil.copyfile(site / "logbook" / "day.html", site / "logbook" / "other.html")

    findings = audit_build(
        lambda: site, org="vergil-project", repo="vergil-tooling", where="docs/site/mkdocs.yml"
    )

    assert sorted(f.rule for f in findings) == ["orphan", "orphan", "tab-cap"]


def test_coverage_reports_unlisted_repo_and_site() -> None:
    findings = coverage(
        "logical-minds-foundry",
        ["docs", "new-repo", "mq-gateway-replay-lab"],
        ["docs", "mq-gateway-replay-lab", "new-site"],
    )

    assert _paths(findings) == [
        ("coverage", "new-repo", "coverage"),
        ("coverage", "mq-gateway-replay-lab", "coverage"),
        ("coverage", "new-site", "coverage"),
    ]
    assert "docs_site" in findings[1].message


def test_coverage_of_vergil_services_is_clean_once_listed() -> None:
    """vergil-services is a no-site repo of vergil-project, so the listed
    inventory reports no coverage finding for it."""
    org = doc_sites.org_docs("vergil-project")
    assert org is not None
    repos = [repo.name for repo in org.repos]
    sites = [repo.name for repo in org.repos if repo.docs_site]
    assert "vergil-services" in repos
    assert coverage("vergil-project", repos, sites) == []


def test_coverage_of_unknown_org_lists_every_repo() -> None:
    assert _paths(coverage("nope", ["a"], [])) == [("coverage", "a", "coverage")]


def test_org_inventory_reads_repos_and_docs_sites() -> None:
    rows = [
        {"name": "a", "isArchived": False},
        {"name": "b", "isArchived": True},
        {"name": "c", "isArchived": False},
    ]

    def tolerating(cmd: tuple[str, ...], *, is_answer: object) -> subprocess.CompletedProcess[str]:
        has_site = cmd[-1].startswith("repos/vergil-project/a/")
        return subprocess.CompletedProcess(cmd, 0 if has_site else 1, "HTTP/2.0 404\n", "")

    with (
        patch("vergil_tooling.lib.github.read_json", return_value=rows) as m_list,
        patch("vergil_tooling.lib.github.run_tolerating", side_effect=tolerating) as m_api,
    ):
        assert org_inventory("vergil-project") == (["a", "c"], ["a"])

    assert m_list.call_args.args[:3] == ("repo", "list", "vergil-project")
    assert m_api.call_count == 2


def test_org_inventory_refuses_a_truncated_repo_list() -> None:
    rows = [{"name": f"r{i}", "isArchived": False} for i in range(REPO_LIST_LIMIT)]

    with (
        patch("vergil_tooling.lib.github.read_json", return_value=rows),
        pytest.raises(ValueError, match="may be truncated"),
    ):
        org_inventory("vergil-project")


def test_org_inventory_failure_propagates() -> None:
    rows = [{"name": "a", "isArchived": False}]

    with (
        patch("vergil_tooling.lib.github.read_json", return_value=rows),
        patch("vergil_tooling.lib.github.run_tolerating", side_effect=RuntimeError("boom")),
        pytest.raises(RuntimeError, match="boom"),
    ):
        org_inventory("vergil-project")


def test_org_inventory_refuses_malformed_rows() -> None:
    with (
        patch("vergil_tooling.lib.github.read_json", return_value=[42]),
        pytest.raises(ValueError, match="unexpected row"),
    ):
        org_inventory("vergil-project")
    with (
        patch(
            "vergil_tooling.lib.github.read_json",
            return_value=[{"name": "a", "isArchived": "no"}],
        ),
        pytest.raises(ValueError, match="archived flag"),
    ):
        org_inventory("vergil-project")


def _response(landed: str, body: bytes) -> MagicMock:
    response = MagicMock()
    response.__enter__.return_value = response
    response.geturl.return_value = landed
    response.read.return_value = body
    return response


def test_http_fetch_returns_landed_url_and_text() -> None:
    url = "https://vergil-project.github.io/vergil-tooling/dev/"
    with patch("urllib.request.urlopen", return_value=_response(url, "<p>é</p>".encode())):
        assert http_fetch(url) == (url, "<p>é</p>")


def test_http_fetch_http_error_is_fetch_error() -> None:
    error = urllib.error.HTTPError("https://x.example/", 404, "Not Found", Message(), None)
    with (
        patch("urllib.request.urlopen", side_effect=error),
        pytest.raises(FetchError, match=r"^HTTP 404$"),
    ):
        http_fetch("https://x.example/")


def test_http_fetch_network_failure_is_fetch_error() -> None:
    with (
        patch("urllib.request.urlopen", side_effect=urllib.error.URLError("no route")),
        pytest.raises(FetchError, match="no route"),
    ):
        http_fetch("https://x.example/")


def test_http_fetch_text_that_is_not_utf8_is_fetch_error() -> None:
    response = _response("https://x.example/", b"\xff\xfe")
    with (
        patch("urllib.request.urlopen", return_value=response),
        pytest.raises(FetchError, match="utf-8"),
    ):
        http_fetch("https://x.example/")
