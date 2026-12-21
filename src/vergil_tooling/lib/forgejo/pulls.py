"""Pull requests on the local forge (epic vergil-project/.github#2172, spec 7.4).

Deliberately minimal: open a PR and list the open ones into a base branch. There
is no merge call and no auto-merge here: until the forge has a required check
the human merges every PR by hand (spec 3.3, 7.6).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from vergil_tooling.lib.forgejo.client import as_rows, row_int, row_object, row_text

if TYPE_CHECKING:
    from vergil_tooling.lib.forgejo.client import ForgejoClient


@dataclass(frozen=True)
class OpenPull:
    """An open pull request as the forge reports it."""

    number: int
    url: str
    head: str
    base: str


def pull_url(c: ForgejoClient, repo: str, number: int) -> str:
    """The web URL of pull request *number* of *repo* (``owner/repo``) on the client's forge."""
    return f"{c.origin}/{repo}/pulls/{number}"


def create_pull(  # noqa: PLR0913
    c: ForgejoClient, repo: str, head: str, base: str, title: str, body: str
) -> int:
    """Open a PR of *head* into *base* on *repo* (``owner/repo``) and return its number.

    Auto-merge is never set: this makes the one create request and nothing else.
    """
    got = c.request(
        "POST",
        f"/repos/{repo}/pulls",
        json={"head": head, "base": base, "title": title, "body": body},
        ok=(201,),
    )
    return row_int(got, "number", repo)


def open_pulls(c: ForgejoClient, repo: str, *, base: str) -> list[OpenPull]:
    """Every open PR on *repo* (``owner/repo``) into *base*, across all pages.

    A row the forge reshapes, or lacks a field the tooling reads, is a
    :class:`~vergil_tooling.lib.forgejo.client.ForgejoError` naming *repo*.
    """
    rows = as_rows(c.request("GET", f"/repos/{repo}/pulls?state=open", paged=True), repo)
    found: list[OpenPull] = []
    for row in rows:
        pull_base = row_text(row_object(row, "base", repo), "ref", repo)
        if pull_base != base:
            continue
        number = row_int(row, "number", repo)
        found.append(
            OpenPull(
                number=number,
                url=str(row.get("html_url") or pull_url(c, repo, number)),
                head=row_text(row_object(row, "head", repo), "ref", repo),
                base=pull_base,
            )
        )
    return found
