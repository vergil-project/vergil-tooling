"""Tests for ``vergil_tooling.lib.rulings.marker``."""

from __future__ import annotations

from typing import cast

import pytest

from vergil_tooling.lib.rulings import RulingError
from vergil_tooling.lib.rulings.comments import IssueComment
from vergil_tooling.lib.rulings.marker import (
    MARKER_PREFIX,
    REQUEST_KINDS,
    Marker,
    RequestKind,
    malformed_marker,
    parse_marker,
    render_marker,
)

AGENT = "h-vergil-user"


def _agent(body: str) -> IssueComment:
    return IssueComment(1, AGENT, body, False)


def test_render_marker_exact_forms() -> None:
    assert render_marker(Marker("request", None, None)) == "<!-- vrg-ruling kind=request -->"
    assert (
        render_marker(Marker("response", 4300000001, 12))
        == "<!-- vrg-ruling kind=response request=4300000001 reply=12 -->"
    )
    assert render_marker(Marker("request", None, None)).startswith(MARKER_PREFIX)


@pytest.mark.parametrize(
    "marker",
    [
        Marker("request", 1, None),
        Marker("request", None, 2),
        Marker("response", None, 2),
        Marker("response", 1, None),
        Marker("response", 0, 2),
        Marker("response", 1, -2),
    ],
)
def test_render_marker_refuses_inconsistent_ids(marker: Marker) -> None:
    with pytest.raises(RulingError, match="marker"):
        render_marker(marker)


def test_marker_round_trip() -> None:
    for m in (Marker("response", 11, 12), Marker("request", None, None)):
        c = _agent("text\n" + render_marker(m))
        assert parse_marker(c, AGENT) == m
        assert malformed_marker(c, AGENT) is False


def test_marker_alone_and_with_trailing_whitespace() -> None:
    line = render_marker(Marker("request", None, None))
    assert parse_marker(_agent(line), AGENT) == Marker("request", None, None)
    assert parse_marker(_agent(f"x\r\n{line}\r\n \n"), AGENT) == Marker("request", None, None)


def test_quoted_marker_is_plain_text() -> None:
    quoted = render_marker(Marker("request", None, None))
    mid = IssueComment(1, AGENT, f"findings\n{quoted}\nmore", False)
    fenced = IssueComment(2, AGENT, f"```\n{quoted}\n```", False)
    two = IssueComment(3, AGENT, f"{quoted}\n{quoted}", False)
    for c in (mid, fenced, two):
        assert parse_marker(c, AGENT) is None
        assert malformed_marker(c, AGENT) is False


def test_malformed_marker_is_not_parsed() -> None:
    c = _agent("x\n<!-- vrg-ruling kind=bogus -->")
    assert parse_marker(c, AGENT) is None
    assert malformed_marker(c, AGENT) is True


@pytest.mark.parametrize(
    "line",
    [
        "<!-- vrg-ruling kind=request-->",
        "<!-- vrg-ruling  kind=request -->",
        "<!-- vrg-ruling kind=request --> x",
        "<!-- vrg-ruling kind=response -->",
        "<!-- vrg-ruling kind=response request=1 -->",
        "<!-- vrg-ruling kind=response request=01 reply=2 -->",
        "<!-- vrg-ruling kind=response request=0 reply=2 -->",
        "<!-- vrg-ruling kind=response request=1 reply=2 extra=3 -->",
        "<!-- vrg-ruling kind=response reply=2 request=1 -->",
        "<!-- vrg-ruling kind=response request=١ reply=2 -->",
        "<!-- vrg-ruling kind=request request=1 reply=2 -->",
        "<!-- vrg-ruling",
        "<!-- vrg-ruling kind=request type=bogus -->",
        "<!-- vrg-ruling kind=request type= -->",
        "<!-- vrg-ruling kind=request type=Merge-Review-Exemption -->",
        "<!-- vrg-ruling kind=request  type=merge-review-exemption -->",
        "<!-- vrg-ruling type=merge-review-exemption kind=request -->",
        "<!-- vrg-ruling kind=response request=1 reply=2 type=merge-review-exemption -->",
    ],
)
def test_near_miss_markers_are_malformed(line: str) -> None:
    c = _agent(f"x\n{line}")
    assert parse_marker(c, AGENT) is None
    assert malformed_marker(c, AGENT) is True


def test_parse_marker_never_raises_on_odd_bodies() -> None:
    for body in ("", "\n\n", "   ", "‮<!-- vrg-ruling kind=request -->", "\x00"):
        c = _agent(body)
        assert parse_marker(c, AGENT) is None
        assert malformed_marker(c, AGENT) is False


def test_marker_ignored_unless_by_agent() -> None:
    body = render_marker(Marker("request", None, None))
    assert parse_marker(IssueComment(1, "h", body, False), AGENT) is None
    assert malformed_marker(IssueComment(1, "h", "<!-- vrg-ruling bogus", False), AGENT) is False
    assert parse_marker(IssueComment(1, "", body, False), "") is None
    assert parse_marker(IssueComment(1, "h-vergil-audit", body, False), AGENT) is None


# --- the request kinds (epic .github#1384, Task 6a) ---------------------------------


def test_typed_request_marker_round_trips() -> None:
    marker = Marker("request", None, None, "merge-review-exemption")
    line = render_marker(marker)
    assert line == "<!-- vrg-ruling kind=request type=merge-review-exemption -->"
    c = _agent(f"text\n\n{line}")
    assert parse_marker(c, AGENT) == marker
    assert malformed_marker(c, AGENT) is False


def test_removed_protected_change_type_is_malformed() -> None:
    """``type=protected-change`` was a request kind; it is now an unknown type."""
    c = _agent("text\n\n<!-- vrg-ruling kind=request type=protected-change -->")
    assert parse_marker(c, AGENT) is None
    assert malformed_marker(c, AGENT) is True
    with pytest.raises(RulingError, match="type"):
        render_marker(
            Marker("request", None, None, cast("RequestKind", cast("object", "protected-change")))
        )


def test_existing_requests_unchanged() -> None:
    """An old-form request marker still parses as an ordinary request, with no type."""
    c = _agent("R1.1: fix or file? Recommendation: fix\n\n<!-- vrg-ruling kind=request -->")
    assert parse_marker(c, AGENT) == Marker("request", None, None)
    assert parse_marker(c, AGENT) == Marker("request", None, None, None)
    assert render_marker(Marker("request", None, None)) == "<!-- vrg-ruling kind=request -->"


def test_request_kinds_are_only_the_exemption() -> None:
    assert tuple(REQUEST_KINDS) == ("merge-review-exemption",)


@pytest.mark.parametrize(
    "marker",
    [
        Marker("response", 1, 2, "merge-review-exemption"),
        Marker("request", None, None, cast("RequestKind", cast("object", "bogus"))),
    ],
)
def test_render_marker_refuses_a_misplaced_or_unknown_type(marker: Marker) -> None:
    with pytest.raises(RulingError, match="type"):
        render_marker(marker)
