"""Pull requests on the local forge (epic vergil-project/.github#2172, spec 7.4).

Deliberately minimal: open a PR and list the open ones into a base branch. There
is no merge call and no auto-merge here: until the forge has a required check
the human merges every PR by hand (spec 3.3, 7.6).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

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


def _field(row: dict[str, Any], key: str, what: str) -> Any:
    if key not in row:
        raise TypeError(f"the forge returned {what} with no {key}")
    return row[key]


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
    if not isinstance(got, dict):
        raise TypeError(f"the forge returned {type(got).__name__} for a new PR, not an object")
    return int(_field(got, "number", "a new PR"))


def open_pulls(c: ForgejoClient, repo: str, *, base: str) -> list[OpenPull]:
    """Every open PR on *repo* (``owner/repo``) into *base*, across all pages."""
    rows = c.request("GET", f"/repos/{repo}/pulls?state=open", paged=True)
    found: list[OpenPull] = []
    for row in cast("list[dict[str, Any]]", rows):
        pull_base = _field(_field(row, "base", "a PR"), "ref", "a PR base")
        if pull_base != base:
            continue
        number = int(_field(row, "number", "a PR"))
        found.append(
            OpenPull(
                number=number,
                url=str(row.get("html_url") or pull_url(c, repo, number)),
                head=str(_field(_field(row, "head", "a PR"), "ref", "a PR head")),
                base=pull_base,
            )
        )
    return found
