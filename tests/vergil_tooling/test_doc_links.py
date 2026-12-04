"""Tests for vergil_tooling.lib.doc_links (issues #3831, #4599, #4612, #5229)."""

from __future__ import annotations

import pytest

from vergil_tooling.lib import doc_links, doc_sites

_OWNER = "vergil-project"
_HOST = "https://vergil-project.github.io"
_LMF_HOST = "https://logical-minds-foundry.github.io"


@pytest.mark.parametrize(
    "url",
    [
        f"{_HOST}/vergil-tooling/latest/guides/x/",
        f"{_HOST}/vergil-tooling/dev/reference/",
        f"{_HOST}/vergil-actions/2.1/configuration/",
        f"{_HOST}/vergil-actions/2/configuration/",
        f"{_HOST}/vergil-actions/2.1.3/configuration/",
        f"{_HOST}/vergil-tooling/latest",
        f"{_HOST}/vergil-tooling/latest#anchor",
        f"{_HOST}/vergil-tooling/latest?q=1",
    ],
)
def test_versioned_link_allowed(url: str) -> None:
    assert doc_links.unversioned_links(f"See [the docs]({url}).\n", owner=_OWNER) == []


@pytest.mark.parametrize(
    "url",
    [
        f"{_HOST}/vergil-tooling",
        f"{_HOST}/vergil-tooling/",
        f"{_HOST}/vergil-tooling#top",
        f"{_HOST}/vergil-tooling/#top",
        f"{_HOST}/vergil-tooling/?q=1",
    ],
)
def test_bare_root_allowed(url: str) -> None:
    assert doc_links.unversioned_links(f"<{url}>\n", owner=_OWNER) == []


@pytest.mark.parametrize(
    "url",
    [
        f"{_HOST}/docs/guides/x/",
        f"{_HOST}/packages/simple/",
        f"{_HOST}/vergil-tooling-old/guides/x/",
        f"{_HOST}/standard-actions/guides/",
        "https://example.github.io/vergil-tooling/guides/x/",
    ],
)
def test_unversioned_site_not_flagged(url: str) -> None:
    assert doc_links.unversioned_links(f"[x]({url})\n", owner=_OWNER) == []


@pytest.mark.parametrize("site", sorted(doc_sites.versioned_sites(_OWNER)))
def test_every_versioned_site_flagged(site: str) -> None:
    url = f"{_HOST}/{site}/guides/x/"
    assert doc_links.unversioned_links(f"[x]({url})\n", owner=_OWNER) == [(1, url)]


def test_deep_link_flagged_with_line() -> None:
    text = (
        "# Title\n"
        "\n"
        f"Read [config]({_HOST}/vergil-actions/configuration/) first.\n"
        f"And <{_HOST}/vergil-tooling/latest/ok/> is fine.\n"
        f'<a href="{_HOST}/vergil-vm/install/">vm</a>\n'
    )
    assert doc_links.unversioned_links(text, owner=_OWNER) == [
        (3, f"{_HOST}/vergil-actions/configuration/"),
        (5, f"{_HOST}/vergil-vm/install/"),
    ]


def test_version_alias_prefix_is_not_a_version() -> None:
    """``latestx`` and ``v2.1`` are ordinary path segments, not versions."""
    text = f"{_HOST}/vergil-tooling/latestx/a/ {_HOST}/vergil-tooling/v2.1/a/\n"
    assert [url for _line, url in doc_links.unversioned_links(text, owner=_OWNER)] == [
        f"{_HOST}/vergil-tooling/latestx/a/",
        f"{_HOST}/vergil-tooling/v2.1/a/",
    ]


def test_code_span_and_reference_link_end_at_delimiter() -> None:
    text = f"`{_HOST}/vergil-tooling/guides/` and\n[ref]: {_HOST}/vergil-containers/architecture/\n"
    assert doc_links.unversioned_links(text, owner=_OWNER) == [
        (1, f"{_HOST}/vergil-tooling/guides/"),
        (2, f"{_HOST}/vergil-containers/architecture/"),
    ]


def test_host_case_insensitive_and_http() -> None:
    url = "http://Vergil-Project.GitHub.io/vergil-tooling/guides/"
    assert doc_links.unversioned_links(url, owner=_OWNER) == [(1, url)]


def test_query_or_fragment_first_segment_flagged() -> None:
    """A page segment followed by a fragment is still not a version."""
    url = f"{_HOST}/vergil-tooling/guides#x"
    assert doc_links.unversioned_links(url, owner=_OWNER) == [(1, url)]


def test_versioned_form_inserts_latest() -> None:
    assert (
        doc_links.versioned_form(f"{_HOST}/vergil-actions/configuration/", _OWNER)
        == f"{_HOST}/vergil-actions/latest/configuration/"
    )


def test_versioned_form_rejects_other_url() -> None:
    with pytest.raises(ValueError, match="not a Vergil docs site URL"):
        doc_links.versioned_form("https://example.com/x/", _OWNER)


def test_versioned_form_rejects_other_owners_host() -> None:
    with pytest.raises(ValueError, match="not a Vergil docs site URL"):
        doc_links.versioned_form(f"{_LMF_HOST}/mq-resiliency-observability/x/", _OWNER)


# -- unpublished_links (issue #4599) -----------------------------------------


@pytest.mark.parametrize("site", sorted(doc_sites.published_sites(_OWNER)))
@pytest.mark.parametrize("path", ["", "/", "/latest/guides/x/", "/guides/x/", "#top"])
def test_published_site_not_flagged_as_unpublished(site: str, path: str) -> None:
    assert doc_links.unpublished_links(f"[x]({_HOST}/{site}{path})\n", owner=_OWNER) == []


@pytest.mark.parametrize(
    ("url", "site"),
    [
        (f"{_HOST}/standard-actions/guides/", "standard-actions"),
        (f"{_HOST}/standard-actions/latest/guides/", "standard-actions"),
        (f"{_HOST}/standard-actions", "standard-actions"),
        (f"{_HOST}/vergil-tooling-old/", "vergil-tooling-old"),
        (f"{_HOST}/vergil-python/", "vergil-python"),
        (f"{_HOST}/Vergil-Tooling/latest/", "Vergil-Tooling"),
        (f"{_HOST}/index.html", "index.html"),
        ("http://Vergil-Project.GitHub.io/old-site/x/", "old-site"),
    ],
)
def test_unpublished_site_flagged(url: str, site: str) -> None:
    assert doc_links.unpublished_links(f"See [x]({url}).\n", owner=_OWNER) == [(1, site, url)]


def test_unpublished_links_report_line_and_text_order() -> None:
    text = (
        "# Title\n"
        f"<{_HOST}/vergil-tooling/latest/ok/> and <{_HOST}/gone-a/x/>\n"
        "\n"
        f'<a href="{_HOST}/gone-b/">b</a> `{_HOST}/gone-c/y/`\n'
    )
    assert doc_links.unpublished_links(text, owner=_OWNER) == [
        (2, "gone-a", f"{_HOST}/gone-a/x/"),
        (4, "gone-b", f"{_HOST}/gone-b/"),
        (4, "gone-c", f"{_HOST}/gone-c/y/"),
    ]


def test_unpublished_links_trailing_dot_is_punctuation() -> None:
    """A URL ending a sentence at the site name keeps its dot out of the name."""
    text = f"See {_HOST}/vergil-tooling. Or {_HOST}/gone.\n"
    assert doc_links.unpublished_links(text, owner=_OWNER) == [(1, "gone", f"{_HOST}/gone")]


def test_unpublished_links_host_alone_and_other_hosts_ignored() -> None:
    text = (
        f"{_HOST}/ and {_HOST} and https://example.github.io/gone/x/ "
        "and https://vergil-project.github.io.evil.example/gone/\n"
    )
    assert doc_links.unpublished_links(text, owner=_OWNER) == []


def test_vergil_project_links_judged_from_every_org() -> None:
    """A link to vergil-project's host is judged whichever org's repo holds it:
    the owner passed is vergil-project, so an unpublished site is a hit."""
    gone = f"{_HOST}/gone/x/"
    text = f"<{gone}>\n"
    assert doc_links.unpublished_links(text, owner="vergil-project") == [(1, "gone", gone)]
    deep = f"{_HOST}/vergil-tooling/guides/"
    assert doc_links.unversioned_links(f"<{deep}>\n", owner="vergil-project") == [(1, deep)]


def test_own_org_links_judged_for_listed_org() -> None:
    gone = f"{_LMF_HOST}/nope/"
    text = f"<{gone}>\n"
    assert doc_links.unpublished_links(text, owner="logical-minds-foundry") == [(1, "nope", gone)]


def test_other_org_host_not_judged_under_this_owner() -> None:
    """Links to a host of an org other than the owner are never matched."""
    text = f"<{_LMF_HOST}/nope/> <{_HOST}/gone/>\n"
    assert doc_links.unpublished_links(text, owner="logical-minds-foundry") == [
        (1, "nope", f"{_LMF_HOST}/nope/")
    ]


def test_packages_output_of_listed_org_is_not_a_docs_finding() -> None:
    """The org's ``packages`` Pages output is listed as published, so a link to
    it is not an unpublished-site finding for that org."""
    pkgs = f"{_LMF_HOST}/packages/simple/"
    assert doc_links.unpublished_links(f"<{pkgs}>\n", owner="logical-minds-foundry") == []
    assert doc_links.unversioned_links(f"<{pkgs}>\n", owner="logical-minds-foundry") == []


def test_listed_org_sites_use_its_own_lists() -> None:
    mq = f"{_LMF_HOST}/mq-resiliency-observability/guides/x/"
    versioned = f"{_LMF_HOST}/mq-resiliency-observability/dev/guides/x/"
    lab = f"{_LMF_HOST}/mq-resiliency-lab-for-linux/guides/x/"
    assert doc_links.unversioned_links(f"<{mq}>\n", owner="logical-minds-foundry") == [(1, mq)]
    assert doc_links.unversioned_links(f"<{versioned}>\n", owner="logical-minds-foundry") == []
    assert doc_links.unversioned_links(f"<{lab}>\n", owner="logical-minds-foundry") == []
    assert doc_links.unpublished_links(f"<{mq}>\n", owner="logical-minds-foundry") == []
    assert doc_links.unpublished_links(f"<{mq}>\n", owner=_OWNER) == []


# -- the checking repo's own site (issue #4612) ------------------------------


@pytest.mark.parametrize("path", ["", "/", "/latest/guides/x/", "/dev/", "#top"])
def test_own_site_not_flagged_as_unpublished(path: str) -> None:
    text = f"[x]({_HOST}/vergil-new-repo{path})\n"
    assert doc_links.unpublished_links(text, owner=_OWNER) == [
        (1, "vergil-new-repo", f"{_HOST}/vergil-new-repo{path}")
    ]
    assert doc_links.unpublished_links(text, owner=_OWNER, own_site="vergil-new-repo") == []


def test_own_site_does_not_publish_other_sites() -> None:
    text = f"<{_HOST}/gone/x/>\n"
    assert doc_links.unpublished_links(text, owner=_OWNER, own_site="vergil-new-repo") == [
        (1, "gone", f"{_HOST}/gone/x/")
    ]


def test_own_site_is_versioned() -> None:
    """``repo_init`` creates every site under mike, so a deep link to the
    repo's own site still needs a version segment."""
    deep = f"{_HOST}/vergil-new-repo/guides/x/"
    text = f"<{deep}> <{_HOST}/vergil-new-repo/latest/guides/x/> <{_HOST}/vergil-new-repo/>\n"
    assert doc_links.unversioned_links(text, owner=_OWNER) == []
    assert doc_links.unversioned_links(text, owner=_OWNER, own_site="vergil-new-repo") == [
        (1, deep)
    ]
