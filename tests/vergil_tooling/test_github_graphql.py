"""Tests for vergil_tooling.lib.github.graphql."""

from __future__ import annotations

import logging
from unittest.mock import patch

import pytest

from vergil_tooling.lib import github

# The stdout of ``gh api graphql -i`` for a 200 answer: the status line and headers, then the body.
_OK = "HTTP/2.0 200 OK\r\nContent-Type: application/json\r\n\r\n"


def test_graphql_returns_data() -> None:
    with patch(
        "vergil_tooling.lib.github.read_output",
        return_value=_OK + '{"data": {"node": {"number": 41}}}',
    ) as mock_read:
        result = github.graphql("query($id:ID!){node(id:$id){number}}", id="ABC")
    assert result == {"node": {"number": 41}}
    args = mock_read.call_args.args
    assert args[0] == "api"
    assert args[1] == "graphql"
    assert any(a.startswith("query=") for a in args)
    assert "id=ABC" in args


def test_graphql_string_var_uses_lowercase_f() -> None:
    with patch(
        "vergil_tooling.lib.github.read_output", return_value=_OK + '{"data": {}}'
    ) as mock_read:
        github.graphql("q", node_id="ABC")
    args = list(mock_read.call_args.args)
    assert args[args.index("node_id=ABC") - 1] == "-f"


def test_graphql_int_var_uses_uppercase_f() -> None:
    with patch(
        "vergil_tooling.lib.github.read_output", return_value=_OK + '{"data": {}}'
    ) as mock_read:
        github.graphql("q", number=41)
    args = list(mock_read.call_args.args)
    assert args[args.index("number=41") - 1] == "-F"


def test_graphql_raises_on_payload_errors() -> None:
    with (
        patch(
            "vergil_tooling.lib.github.read_output",
            return_value=_OK + '{"errors": [{"message": "boom"}]}',
        ),
        pytest.raises(RuntimeError, match="boom"),
    ):
        github.graphql("q")


_LOGGER = "vergil_tooling.lib.github"


def _answer(headers: str, body: str = '{"data": {"n": 1}}') -> str:
    return f"HTTP/2.0 200 OK\r\n{headers}\r\n{body}"


def _budget(caplog: pytest.LogCaptureFixture, stdout: str) -> list[str]:
    caplog.set_level(logging.INFO, logger=_LOGGER)
    with patch("vergil_tooling.lib.github.read_output", return_value=stdout):
        result = github.graphql("q")
    assert result == {"n": 1}
    return [r.getMessage() for r in caplog.records if r.name == _LOGGER]


def test_the_rate_limit_headers_are_logged_with_the_reset_as_iso_utc(
    caplog: pytest.LogCaptureFixture,
) -> None:
    headers = (
        "Content-Type: application/json\r\n"
        "x-ratelimit-remaining: 4990\r\n"
        "X-RateLimit-Used: 10\r\n"
        "x-ratelimit-reset: 1765929600\r\n"
    )
    assert _budget(caplog, _answer(headers)) == [
        "GraphQL rate limit: 4990 remaining, 10 used, resets at 2025-12-17T00:00:00Z"
    ]


def test_a_non_integer_reset_is_logged_as_given(caplog: pytest.LogCaptureFixture) -> None:
    headers = "x-ratelimit-remaining: 0\r\nx-ratelimit-used: 5000\r\nx-ratelimit-reset: soon\r\n"
    assert _budget(caplog, _answer(headers)) == [
        "GraphQL rate limit: 0 remaining, 5000 used, resets at soon"
    ]


def test_a_reset_too_large_to_show_is_logged_as_given(caplog: pytest.LogCaptureFixture) -> None:
    huge = "9" * 30
    headers = f"x-ratelimit-remaining: 1\r\nx-ratelimit-used: 2\r\nx-ratelimit-reset: {huge}\r\n"
    assert _budget(caplog, _answer(headers)) == [
        f"GraphQL rate limit: 1 remaining, 2 used, resets at {huge}"
    ]


@pytest.mark.parametrize(
    "headers",
    [
        "Content-Type: application/json\r\n",
        "x-ratelimit-remaining: 1\r\nx-ratelimit-used: 2\r\n",
        "x-ratelimit-remaining: 1\r\nno colon here\r\nx-ratelimit-reset: 3\r\n",
    ],
)
def test_an_answer_without_all_three_headers_says_so(
    caplog: pytest.LogCaptureFixture, headers: str
) -> None:
    assert _budget(caplog, _answer(headers)) == [
        "GraphQL rate limit: not reported in the response headers"
    ]


def test_an_answer_with_no_header_block_is_still_refused(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger=_LOGGER)
    with (
        patch("vergil_tooling.lib.github.read_output", return_value='{"data": {"n": 1}}'),
        pytest.raises(RuntimeError, match="no blank line"),
    ):
        github.graphql("q")
    assert [r.getMessage() for r in caplog.records if r.name == _LOGGER] == [
        "GraphQL rate limit: not reported in the response headers"
    ]
