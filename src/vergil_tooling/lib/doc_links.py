"""Links to the Vergil docs sites (issues #3831, #4599, #5229).

Each mike-versioned site serves its pages under a version segment
(``latest``, ``dev`` or a version number such as ``2.1``). A deep link with
no version segment returns 404; only the bare site root redirects. A link to
a site name the org does not publish at all returns 404 whatever its path.
This module finds both kinds of link in markdown text, against the lists of
the org's sites in :mod:`vergil_tooling.lib.doc_sites`, so the check needs no
network. The owner is the GitHub org whose Pages host the link is on, and
each function judges the links to that one host.
"""

from __future__ import annotations

import functools
import re

from vergil_tooling.lib import doc_sites

#: The version aliases mike publishes besides numbered versions.
VERSION_ALIASES: frozenset[str] = frozenset({"latest", "dev"})

_VERSION_NUMBER = re.compile(r"\d+(?:\.\d+)*")


@functools.cache
def _site_url(owner: str) -> re.Pattern[str]:
    """Match a URL on *owner*'s Pages host: the site name, then the rest of
    the URL up to whitespace or a character that closes a markdown link, an
    HTML attribute or a code span. The host is matched case-insensitively, as
    DNS is."""
    return re.compile(
        rf"https?://(?i:{re.escape(owner)}\.github\.io)/"
        r"(?P<site>[A-Za-z0-9._-]+)"
        r"(?P<rest>[^\s<>()\[\]\"'`]*)"
    )


def unversioned_links(
    text: str, *, owner: str, own_site: str | None = None
) -> list[tuple[int, str]]:
    """Return ``(line, url)`` for every link in *text* to a versioned site of
    *owner* whose first path segment is not a version, in text order.

    *own_site*, the checking repository's own site on *owner*'s host, is
    versioned too: ``repo_init`` creates every site under mike. ``line`` is
    1-based. A bare site root (with or without a trailing slash, query or
    fragment) is allowed, since mike redirects it to the default version. A
    site not versioned by *owner* is never flagged here:
    :func:`unpublished_links` flags one that is not published at all.
    """
    versioned = doc_sites.versioned_sites(owner)
    if own_site is not None:
        versioned = versioned | {own_site}
    pattern = _site_url(owner)
    hits: list[tuple[int, str]] = []
    for number, line in enumerate(text.splitlines(), start=1):
        for match in pattern.finditer(line):
            if match.group("site") not in versioned:
                continue
            rest = match.group("rest")
            if not rest.startswith("/"):
                # Nothing after the site name, or only a query or fragment.
                continue
            first = re.split(r"[/?#]", rest[1:], maxsplit=1)[0]
            if not first or first in VERSION_ALIASES or _VERSION_NUMBER.fullmatch(first):
                continue
            hits.append((number, match.group(0)))
    return hits


def unpublished_links(
    text: str, *, owner: str, own_site: str | None = None
) -> list[tuple[int, str, str]]:
    """Return ``(line, site, url)`` for every link in *text* to a site on
    *owner*'s Pages host that is neither published by *owner* nor *own_site*,
    the checking repository's own site, in text order.

    ``line`` is 1-based. The site name is compared exactly, as the Pages path
    is. A link to the host alone, with no site name, is never flagged. When
    the URL ends at the site name, trailing dots are sentence punctuation,
    not part of the name (as GitHub's autolinks treat them), so
    ``…github.io/vergil-tooling.`` is the published site.
    """
    published = doc_sites.published_sites(owner)
    if own_site is not None:
        published = published | {own_site}
    pattern = _site_url(owner)
    hits: list[tuple[int, str, str]] = []
    for number, line in enumerate(text.splitlines(), start=1):
        for match in pattern.finditer(line):
            site = match.group("site")
            url = match.group(0)
            if not match.group("rest"):
                site = site.rstrip(".")
                url = url.rstrip(".")
            if site and site not in published:
                hits.append((number, site, url))
    return hits


def versioned_form(url: str, owner: str) -> str:
    """Return *url*, a link on *owner*'s Pages host, with ``latest/`` inserted
    after the site name: the fix the check suggests for an unversioned link."""
    match = _site_url(owner).match(url)
    if match is None:
        msg = f"not a Vergil docs site URL: {url}"
        raise ValueError(msg)
    return f"{url[: match.end('site')]}/latest{match.group('rest')}"
