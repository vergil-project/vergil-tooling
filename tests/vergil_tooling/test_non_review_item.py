"""Tests for ``vrg-non-review-item``: the N0.<i> IDs of non-review items, with GitHub faked."""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING, Any

import pytest

from tests.vergil_tooling.test_vrg_ruling import (
    AGENT,
    AUTHORS,
    HUMAN,
    FakeIssue,
    reply_comment,
    request_comment,
    response_comment,
)
from vergil_tooling.bin import vrg_non_review_item
from vergil_tooling.lib import github, identity_mode
from vergil_tooling.lib.identity_mode import IdentityMode
from vergil_tooling.lib.non_review_items import highest_id, render
from vergil_tooling.lib.rulings.comments import IssueComment
from vergil_tooling.lib.rulings.marker import MARKER_PREFIX
from vergil_tooling.lib.trusted_authors import TrustedAuthors, TrustedAuthorsNotConfiguredError

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path

HEADING = "Awaiting a ruling"
OTHER = "mallory"


def comment(cid: int, author: str, body: str) -> IssueComment:
    return IssueComment(cid, author, body, False)


@contextlib.contextmanager
def _no_org(_org: str | None) -> Generator[None]:
    yield


@pytest.fixture
def issue(monkeypatch: pytest.MonkeyPatch) -> FakeIssue:
    fake = FakeIssue()
    monkeypatch.setattr(github, "graphql", fake.graphql)
    monkeypatch.setattr(github, "post_json_once", fake.post_json_once)
    monkeypatch.setattr(github, "target_org", _no_org)
    monkeypatch.setattr("vergil_tooling.lib.rulings.post.time.sleep", lambda _s: None)
    monkeypatch.setattr(vrg_non_review_item, "load_trusted_authors", lambda: AUTHORS)
    monkeypatch.setattr(identity_mode, "current_mode", lambda: IdentityMode.USER)
    return fake


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    try:
        code = vrg_non_review_item.main(list(argv))
    except SystemExit as exc:
        code = int(exc.code or 0)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def item_file(tmp_path: Path, text: str, name: str = "item.txt") -> str:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return str(path)


POST = ("post", "--issue", "o/r#7")


# --- highest_id: the counting rule -----------------------------------------------


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("N0.2 and N0.9 and N0.4", 9),
        ("Human ruling: N0.4 fix: do it", 4),
        ("N0.3: filed as a follow-up", 3),
        ("N0.10 is past nine", 10),
        ("N0.S7 is security and never counts", 0),
        ("XN0.7 and N0.7x are not tokens", 0),
        ("N0.07 has a leading zero", 0),
        ("N0.0 is not an ID", 0),
        ("the value N0.3. ends a sentence", 3),
    ],
)
def test_highest_id_counts_whole_tokens_only(body: str, expected: int) -> None:
    assert highest_id([body]) == expected


def test_highest_id_of_no_bodies_is_zero() -> None:
    assert highest_id([]) == 0


# --- next-id ---------------------------------------------------------------------


def test_next_id_with_no_comments_is_n0_1(
    issue: FakeIssue, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err = run(capsys, "next-id", "--issue", "o/r#7")
    assert (code, out, err) == (0, "N0.1\n", "")


def test_next_id_counts_an_id_in_a_trusted_comment(
    issue: FakeIssue, capsys: pytest.CaptureFixture[str]
) -> None:
    issue.comments = [comment(41, AGENT, f"{HEADING}\n\n- N0.2: a finding")]
    code, out, _err = run(capsys, "next-id", "--issue", "o/r#7")
    assert (code, out) == (0, "N0.3\n")


def test_next_id_ignores_an_id_in_an_untrusted_comment(
    issue: FakeIssue, capsys: pytest.CaptureFixture[str]
) -> None:
    issue.comments = [comment(41, OTHER, "- N0.5: a drive-by claim")]
    code, out, _err = run(capsys, "next-id", "--issue", "o/r#7")
    assert (code, out) == (0, "N0.1\n")


def test_next_id_ignores_a_security_id(
    issue: FakeIssue, capsys: pytest.CaptureFixture[str]
) -> None:
    issue.comments = [comment(41, HUMAN, "N0.S3: a security item")]
    code, out, _err = run(capsys, "next-id", "--issue", "o/r#7")
    assert (code, out) == (0, "N0.1\n")


def test_next_id_counts_an_id_inside_a_human_ruling(
    issue: FakeIssue, capsys: pytest.CaptureFixture[str]
) -> None:
    issue.comments = [comment(41, HUMAN, "Human ruling: N0.4 fix: do it")]
    code, out, _err = run(capsys, "next-id", "--issue", "o/r#7")
    assert (code, out) == (0, "N0.5\n")


def test_next_id_takes_the_highest_of_several(
    issue: FakeIssue, capsys: pytest.CaptureFixture[str]
) -> None:
    issue.comments = [
        comment(41, AGENT, "- N0.2: first"),
        comment(42, HUMAN, "N0.10 mentioned"),
        comment(43, AGENT, "- N0.9: third"),
    ]
    code, out, _err = run(capsys, "next-id", "--issue", "o/r#7")
    assert (code, out) == (0, "N0.11\n")


def test_next_id_does_not_need_the_agent_identity(
    issue: FakeIssue, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(identity_mode, "current_mode", lambda: IdentityMode.HUMAN)
    code, out, _err = run(capsys, "next-id", "--issue", "o/r#7")
    assert (code, out) == (0, "N0.1\n")


# --- post: IDs, the one comment, the refusals -------------------------------------


def test_post_one_item_prints_the_comment_and_its_id(
    issue: FakeIssue, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = item_file(tmp_path, "Fix the flaky test.\nDetails on the second line.\n")
    code, out, err = run(capsys, *POST, "--item-file", path)
    assert (code, out) == (0, "100\n")
    assert issue.posted == [
        f"{HEADING}\n\n- N0.1: Fix the flaky test.\n  Details on the second line."
    ]
    assert err == "vrg-non-review-item: posted 1 non-review item(s) on o/r#7:\n  N0.1\n"


def test_post_two_items_get_consecutive_ids_after_the_highest(
    issue: FakeIssue, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    issue.comments = [comment(41, AGENT, "- N0.4: earlier")]
    first = item_file(tmp_path, "first finding", "one.txt")
    second = item_file(tmp_path, "second finding", "two.txt")
    code, _out, err = run(capsys, *POST, "--item-file", first, "--item-file", second)
    assert code == 0
    assert issue.posted == [f"{HEADING}\n\n- N0.5: first finding\n- N0.6: second finding"]
    assert "  N0.5\n  N0.6\n" in err


def test_post_is_one_comment_even_with_a_multi_line_item(
    issue: FakeIssue, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    one = item_file(tmp_path, "alpha\nbeta", "one.txt")
    two = item_file(tmp_path, "gamma", "two.txt")
    code, _out, _err = run(capsys, *POST, "--item-file", one, "--item-file", two)
    assert code == 0
    assert len(issue.posted) == 1
    assert issue.posted[0] == f"{HEADING}\n\n- N0.1: alpha\n  beta\n- N0.2: gamma"


def test_post_refuses_an_item_that_starts_with_an_id(
    issue: FakeIssue, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = item_file(tmp_path, "N0.3: already numbered by the run")
    code, out, err = run(capsys, *POST, "--item-file", path)
    assert (code, out) == (1, "")
    assert "starts with an N0. ID" in err
    assert issue.posted == []


def test_post_refuses_a_security_token_and_posts_nothing(
    issue: FakeIssue, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fine = item_file(tmp_path, "an ordinary finding", "one.txt")
    secure = item_file(tmp_path, "see N0.S1 for the details", "two.txt")
    code, out, err = run(capsys, *POST, "--item-file", fine, "--item-file", secure)
    assert (code, out) == (1, "")
    assert "security items are never posted here" in err
    assert "only a count is posted" in err
    assert issue.posted == []


def test_post_refuses_a_security_token_of_any_digits(
    issue: FakeIssue, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = item_file(tmp_path, "XN0.S12 still names a security item")
    code, _out, err = run(capsys, *POST, "--item-file", path)
    assert code == 1
    assert "security items are never posted here" in err
    assert issue.posted == []


def test_post_without_an_item_file_is_a_usage_error(
    issue: FakeIssue, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as caught:
        vrg_non_review_item.main(list(POST))
    assert caught.value.code == 2
    assert capsys.readouterr().out == ""
    assert issue.posted == []
    assert issue.reads == 0


def test_post_refuses_while_a_ruling_exchange_is_open(
    issue: FakeIssue, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    issue.comments = [request_comment(41)]
    path = item_file(tmp_path, "a finding")
    code, out, err = run(capsys, *POST, "--item-file", path)
    assert (code, out) == (1, "")
    assert "has open request 41" in err
    assert "vrg-ruling read --issue o/r#7 --request 41" in err
    assert issue.posted == []


def test_post_after_a_closed_exchange_is_allowed(
    issue: FakeIssue, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    issue.comments = [
        request_comment(41),
        reply_comment(42),
        response_comment(43, 41, 42),
    ]
    path = item_file(tmp_path, "a finding after the round")
    code, out, _err = run(capsys, *POST, "--item-file", path)
    assert (code, out) == (0, "100\n")
    assert issue.posted == [f"{HEADING}\n\n- N0.1: a finding after the round"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("   \n\t \n", "is empty or whitespace only"),
        ("tabbed\there", "is not plain text: character U+0009"),
        (f"a note with {MARKER_PREFIX} inside", "contains the vergil marker prefix"),
    ],
)
def test_post_refuses_an_item_that_is_not_plain_text(
    issue: FakeIssue,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    text: str,
    expected: str,
) -> None:
    path = item_file(tmp_path, text)
    code, out, err = run(capsys, *POST, "--item-file", path)
    assert (code, out) == (1, "")
    assert expected in err
    assert issue.posted == []


def test_post_refuses_an_unreadable_item_file(
    issue: FakeIssue, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err = run(capsys, *POST, "--item-file", str(tmp_path / "absent.txt"))
    assert (code, out) == (1, "")
    assert "cannot read the item file" in err
    assert issue.posted == []


def test_post_refuses_an_item_file_that_is_not_utf8(
    issue: FakeIssue, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "bytes.txt"
    path.write_bytes(b"caf\xe9")
    code, out, err = run(capsys, *POST, "--item-file", str(path))
    assert (code, out) == (1, "")
    assert "cannot read the item file" in err


def test_post_refuses_outside_the_user_identity_mode(
    issue: FakeIssue,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(identity_mode, "current_mode", lambda: IdentityMode.HUMAN)
    path = item_file(tmp_path, "a finding")
    code, out, err = run(capsys, *POST, "--item-file", path)
    assert (code, out) == (1, "")
    assert "'human' mode" in err
    assert issue.posted == []


def test_post_refuses_an_agent_login_not_on_the_list(
    issue: FakeIssue,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    authors = TrustedAuthors(human=(HUMAN,), agents=("someone-else",))
    monkeypatch.setattr(vrg_non_review_item, "load_trusted_authors", lambda: authors)
    path = item_file(tmp_path, "a finding")
    code, _out, err = run(capsys, *POST, "--item-file", path)
    assert code == 1
    assert "h-vergil-user" in err
    assert issue.posted == []


def test_post_not_landed_is_refused_and_posts_nothing_more(
    issue: FakeIssue,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls: list[str] = []

    def fail(endpoint: str, _body: object, **_k: object) -> dict[str, Any]:
        calls.append(endpoint)
        raise github.GitHubAPIError(1, ("gh",), None, "HTTP 502")

    monkeypatch.setattr(github, "post_json_once", fail)
    path = item_file(tmp_path, "a finding")
    code, out, err = run(capsys, *POST, "--item-file", path)
    assert (code, out) == (1, "")
    assert len(calls) == 1
    assert "did not land" in err
    assert "Re-running the post is safe" in err


def test_post_outcome_unknown_says_not_to_re_run(
    issue: FakeIssue, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    issue.post_error = github.GitHubAPIError(1, ("gh",), None, "HTTP 502")
    issue.read_error_after_post = github.GitHubAPIError(1, ("gh",), None, "HTTP 502")
    path = item_file(tmp_path, "a finding")
    code, out, err = run(capsys, *POST, "--item-file", path)
    assert (code, out) == (1, "")
    assert "could not tell whether the comment landed" in err
    assert "Do not re-run the post to settle it" in err
    assert len(issue.posted) == 1


def test_render_indents_continuation_lines_by_two_spaces() -> None:
    assert render(["head\nmore\n\nlast"], 3) == (f"{HEADING}\n\n- N0.3: head\n  more\n  \n  last")


# --- the trusted stream and GitHub failures --------------------------------------


def test_github_failure_reading_exits_1(
    issue: FakeIssue, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fail(_query: str, **_variables: object) -> dict[str, Any]:
        raise github.GitHubAPIError(1, ("gh",), None, "HTTP 500")

    monkeypatch.setattr(github, "graphql", fail)
    code, out, err = run(capsys, "next-id", "--issue", "o/r#7")
    assert (code, out) == (1, "")
    assert "HTTP 500" in err


def test_trust_read_error_is_one_line_and_posts_nothing(
    issue: FakeIssue, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    issue.comments = [reply_comment(42)]
    # An actor without __typename: the layer never guesses its type.
    issue.authors[42] = {"login": HUMAN}
    path = item_file(tmp_path, "a finding")
    code, out, err = run(capsys, *POST, "--item-file", path)
    assert code == 1
    assert err.startswith("vrg-non-review-item: cannot read who wrote the content")
    assert err.count("\n") == 1
    assert out == ""
    assert issue.posted == []


def test_missing_token_reaches_the_cli_boundary(
    issue: FakeIssue, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def no_token(_query: str, **_variables: object) -> dict[str, Any]:
        raise github.MissingGitHubTokenError(4, ("gh",), None, "no token")

    monkeypatch.setattr(github, "graphql", no_token)
    code, out, err = run(capsys, "next-id", "--issue", "o/r#7")
    assert (code, out) == (1, "")
    assert "token" in err.lower()


def test_trusted_authors_not_configured_exits_1(
    issue: FakeIssue, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def load() -> TrustedAuthors:
        raise TrustedAuthorsNotConfiguredError("not configured")

    monkeypatch.setattr(vrg_non_review_item, "load_trusted_authors", load)
    code, out, err = run(capsys, "next-id", "--issue", "o/r#7")
    assert (code, out) == (1, "")
    assert "not configured" in err


@pytest.mark.parametrize(
    "error",
    [ValueError("bad trusted authors"), RuntimeError("graphql said no")],
)
def test_an_invalid_configuration_or_api_error_exits_1(
    issue: FakeIssue,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    error: Exception,
) -> None:
    def load() -> TrustedAuthors:
        raise error

    monkeypatch.setattr(vrg_non_review_item, "load_trusted_authors", load)
    code, out, err = run(capsys, "next-id", "--issue", "o/r#7")
    assert (code, out) == (1, "")
    assert str(error) in err


def test_bad_issue_reference_exits_1(issue: FakeIssue, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, err = run(capsys, "next-id", "--issue", "o/r")
    assert (code, out) == (1, "")
    assert "--issue must be owner/repo#N" in err
