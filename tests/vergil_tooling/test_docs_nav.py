"""The docs navigation check's rules on built sites (epic .github#1668, Task 4).

The fixture ``data/docs_nav/member`` is a small site shaped like MkDocs
Material output that conforms to every rule the gate judges. Each test copies
it and changes one thing.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest

from vergil_tooling.lib.docs_nav import STANDARD_URL, check_site, checkout_identity, crawl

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
