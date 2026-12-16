"""Tests for ``vrg-non-review-item``: the N0.<i> IDs of non-review items, with GitHub faked."""

from __future__ import annotations

import contextlib
import json
import subprocess
from pathlib import Path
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
from vergil_tooling.lib import github, identity_mode, machine_record
from vergil_tooling.lib.identity_mode import IdentityMode
from vergil_tooling.lib.machine_record import MachineRecordError
from vergil_tooling.lib.non_review_items import (
    Cite,
    Item,
    PostedItem,
    Recommend,
    _leading_sentences,
    highest_id,
    load_items,
    post_items,
    posted_items,
    render,
)
from vergil_tooling.lib.rulings import RulingError
from vergil_tooling.lib.rulings.comments import IssueComment
from vergil_tooling.lib.rulings.marker import MARKER_PREFIX
from vergil_tooling.lib.trusted_authors import TrustedAuthors, TrustedAuthorsNotConfiguredError

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

HEADING = "Awaiting a ruling"
SETTLED = "Settled in the run"
KIND = "non-review-items"
OTHER = "mallory"
POST = ("post", "--issue", "o/r#7")

_BEGIN = "<!-- vergil:template:claude-md:begin -->"
_END = "<!-- vergil:template:claude-md:end -->"
CLAUDE_MD = (
    f"{_BEGIN}\n"
    "## Engineering principles\n"
    "Intro prose before the bullets.\n"
    "- Correctness over cost over speed.\n"
    "  \n"
    "- Keep the change small and\n"
    "  clear. A second sentence stays out.\n"
    "- No silent failures\n"
    "\n"
    "Trailing prose ends the section's last bullet.\n"
    "\n"
    "## Next\n"
    f"{_END}\n"
)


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


@pytest.fixture
def make_repo(tmp_path: Path) -> Callable[[str | None], Path]:
    """Return a function that makes a fresh repo whose one commit holds CLAUDE.md (or a README)."""

    def make(claude_md: str | None) -> Path:
        _git(tmp_path, "init", "-q", "-b", "develop")
        if claude_md is None:
            (tmp_path / "README.md").write_text("# r\n", encoding="utf-8")
            _git(tmp_path, "add", "README.md")
        else:
            (tmp_path / "CLAUDE.md").write_text(claude_md, encoding="utf-8")
            _git(tmp_path, "add", "CLAUDE.md")
        _git(tmp_path, "commit", "-q", "-m", "base")
        return tmp_path

    return make


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        [
            "git",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            *args,
        ],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )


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


def json_file(tmp_path: Path, obj: object, name: str = "item.json") -> str:
    return item_file(tmp_path, json.dumps(obj), name)


def prose_of(body: str) -> str:
    """The prose of a posted body: everything before its blank line and record line."""
    return body.rsplit("\n\n", 1)[0]


def record_of(body: str) -> dict[str, Any] | None:
    return machine_record.read_record(body, KIND)


def items_of(body: str) -> list[dict[str, Any]]:
    payload = record_of(body)
    assert payload is not None
    items: list[dict[str, Any]] = payload["items"]
    return items


def record_payload(heading: str, items: list[dict[str, Any]]) -> dict[str, Any]:
    return {"kind": KIND, "v": 1, "heading": heading, "items": items}


def legacy(text: str) -> Item:
    return Item(tier=None, text=text, cites=None, recommend=None)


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


def test_next_id_ignores_a_recorded_security_line(
    issue: FakeIssue, capsys: pytest.CaptureFixture[str]
) -> None:
    issue.comments = [
        comment(41, AGENT, f"{HEADING}\n\n- N0.2: a finding"),
        comment(42, AGENT, "Recorded: N0.S3"),
    ]
    code, out, _err = run(capsys, "next-id", "--issue", "o/r#7")
    assert (code, out) == (0, "N0.3\n")


def test_next_id_counts_settled_comments(
    issue: FakeIssue, capsys: pytest.CaptureFixture[str]
) -> None:
    settled = render([Item("A", "a settled finding", None, None)], 3)
    issue.comments = [comment(41, AGENT, settled)]
    code, out, _err = run(capsys, "next-id", "--issue", "o/r#7")
    assert (code, out) == (0, "N0.4\n")


def test_next_id_does_not_need_the_agent_identity(
    issue: FakeIssue, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(identity_mode, "current_mode", lambda: IdentityMode.HUMAN)
    code, out, _err = run(capsys, "next-id", "--issue", "o/r#7")
    assert (code, out) == (0, "N0.1\n")


# --- post: legacy items, IDs, the one comment, the refusals -----------------------


def test_post_one_item_prints_the_comment_and_its_id(
    issue: FakeIssue, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = item_file(tmp_path, "Fix the flaky test.\nDetails on the second line.\n")
    code, out, err = run(capsys, *POST, "--item-file", path)
    assert (code, out) == (0, "100\n")
    assert prose_of(issue.posted[0]) == (
        f"{HEADING}\n\n- N0.1: Fix the flaky test.\n  Details on the second line."
    )
    assert err == "vrg-non-review-item: posted 1 non-review item(s) on o/r#7:\n  N0.1\n"


def test_post_legacy_item_without_tier(
    issue: FakeIssue, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = item_file(tmp_path, "Fix the flaky test.\nDetails.\n")
    code, _out, _err = run(capsys, *POST, "--item-file", path)
    assert code == 0
    assert issue.posted == [
        f"{HEADING}\n\n- N0.1: Fix the flaky test.\n  Details.\n\n"
        '<!-- vergil-record {"heading":"awaiting","items":[{"cites":null,"id":"N0.1",'
        '"recommend":null,"tier":null}],"kind":"non-review-items","v":1} -->'
    ]


def test_post_two_items_get_consecutive_ids_after_the_highest(
    issue: FakeIssue, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    issue.comments = [comment(41, AGENT, "- N0.4: earlier")]
    first = item_file(tmp_path, "first finding", "one.txt")
    second = item_file(tmp_path, "second finding", "two.txt")
    code, _out, err = run(capsys, *POST, "--item-file", first, "--item-file", second)
    assert code == 0
    assert prose_of(issue.posted[0]) == (
        f"{HEADING}\n\n- N0.5: first finding\n- N0.6: second finding"
    )
    assert "  N0.5\n  N0.6\n" in err


def test_post_is_one_comment_even_with_a_multi_line_item(
    issue: FakeIssue, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    one = item_file(tmp_path, "alpha\nbeta", "one.txt")
    two = item_file(tmp_path, "gamma", "two.txt")
    code, _out, _err = run(capsys, *POST, "--item-file", one, "--item-file", two)
    assert code == 0
    assert len(issue.posted) == 1
    assert prose_of(issue.posted[0]) == f"{HEADING}\n\n- N0.1: alpha\n  beta\n- N0.2: gamma"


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
    assert prose_of(issue.posted[0]) == f"{HEADING}\n\n- N0.1: a finding after the round"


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


def test_a_json_scalar_file_is_a_legacy_item(
    issue: FakeIssue, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = item_file(tmp_path, '"quoted text"')
    code, _out, _err = run(capsys, *POST, "--item-file", path)
    assert code == 0
    assert prose_of(issue.posted[0]) == f'{HEADING}\n\n- N0.1: "quoted text"'
    assert items_of(issue.posted[0])[0]["tier"] is None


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
    body = render([legacy("head\nmore\n\nlast")], 3)
    assert prose_of(body) == f"{HEADING}\n\n- N0.3: head\n  more\n  \n  last"


# --- tiered items: the headings, the prose and the record ----------------------------


def test_post_tier_a_renders_settled_heading(
    issue: FakeIssue, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = json_file(tmp_path, {"tier": "A", "text": "Rename the helper."})
    code, out, _err = run(capsys, *POST, "--item-file", path)
    assert (code, out) == (0, "100\n")
    body = issue.posted[0]
    assert body.startswith(f"{SETTLED}\n\n- N0.1 [A]: Rename the helper.\n\n<!-- vergil-record ")
    assert record_of(body) == record_payload(
        "settled", [{"id": "N0.1", "tier": "A", "cites": None, "recommend": None}]
    )


def test_post_tier_b_records_citation(
    issue: FakeIssue, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = json_file(
        tmp_path,
        {"tier": "B", "text": "Keep the name.", "cites": {"source": "spec", "ref": "section 5.1"}},
    )
    code, _out, _err = run(capsys, *POST, "--item-file", path)
    assert code == 0
    body = issue.posted[0]
    assert "- N0.1 [B]: Keep the name.\n  Cites: spec section 5.1\n" in body
    assert record_of(body) == record_payload(
        "settled",
        [
            {
                "id": "N0.1",
                "tier": "B",
                "cites": {"source": "spec", "ref": "section 5.1"},
                "recommend": None,
            }
        ],
    )


def test_post_tier_c_records_recommendation(
    issue: FakeIssue, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = json_file(
        tmp_path,
        {
            "tier": "C",
            "text": "Maybe rename it.",
            "recommend": {"word": "accept", "direction": "keep the name"},
        },
    )
    code, _out, _err = run(capsys, *POST, "--item-file", path)
    assert code == 0
    body = issue.posted[0]
    assert body.startswith(f"{HEADING}\n\n- N0.1 [C]: Maybe rename it.\n  Recommend: accept: ")
    assert record_of(body) == record_payload(
        "awaiting",
        [
            {
                "id": "N0.1",
                "tier": "C",
                "cites": None,
                "recommend": {"word": "accept", "direction": "keep the name"},
            }
        ],
    )


def test_post_refuses_mixed_settled_and_tier_c(
    issue: FakeIssue, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    settled_path = json_file(tmp_path, {"tier": "A", "text": "one"}, "one.json")
    awaiting_path = json_file(
        tmp_path,
        {"tier": "C", "text": "two", "recommend": {"word": "fix", "direction": "d"}},
        "two.json",
    )
    code, out, err = run(capsys, *POST, "--item-file", settled_path, "--item-file", awaiting_path)
    assert (code, out) == (1, "")
    assert "one.json" in err
    assert "two.json" in err
    assert issue.posted == []
    assert issue.reads == 0


@pytest.mark.parametrize(
    "settled_obj",
    [
        {"tier": "A", "text": "one"},
        {"tier": "B", "text": "one", "cites": {"source": "spec", "ref": "section 2"}},
    ],
)
def test_post_refuses_legacy_mixed_with_settled(
    issue: FakeIssue,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    settled_obj: dict[str, Any],
) -> None:
    settled_path = json_file(tmp_path, settled_obj, "settled.json")
    legacy_path = item_file(tmp_path, "a legacy finding", "legacy.txt")
    code, out, err = run(capsys, *POST, "--item-file", settled_path, "--item-file", legacy_path)
    assert (code, out) == (1, "")
    assert "settled.json" in err
    assert "legacy.txt" in err
    assert issue.posted == []


def test_post_legacy_with_tier_c_awaits(
    issue: FakeIssue, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    legacy_path = item_file(tmp_path, "a legacy finding", "legacy.txt")
    awaiting_path = json_file(
        tmp_path,
        {"tier": "C", "text": "a tiered finding", "recommend": {"word": "file", "direction": "d"}},
    )
    code, _out, _err = run(capsys, *POST, "--item-file", legacy_path, "--item-file", awaiting_path)
    assert code == 0
    body = issue.posted[0]
    assert body.startswith(
        f"{HEADING}\n\n- N0.1: a legacy finding\n- N0.2 [C]: a tiered finding\n  Recommend: file: d"
    )
    assert record_of(body) == record_payload(
        "awaiting",
        [
            {"id": "N0.1", "tier": None, "cites": None, "recommend": None},
            {
                "id": "N0.2",
                "tier": "C",
                "cites": None,
                "recommend": {"word": "file", "direction": "d"},
            },
        ],
    )


def test_post_a_and_b_together(
    issue: FakeIssue, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    first = json_file(tmp_path, {"tier": "A", "text": "first"}, "first.json")
    second = json_file(
        tmp_path,
        {"tier": "B", "text": "second", "cites": {"source": "plan", "ref": "Task 2"}},
        "second.json",
    )
    code, _out, err = run(capsys, *POST, "--item-file", first, "--item-file", second)
    assert code == 0
    assert len(issue.posted) == 1
    assert prose_of(issue.posted[0]) == (
        f"{SETTLED}\n\n- N0.1 [A]: first\n- N0.2 [B]: second\n  Cites: plan Task 2"
    )
    assert "  N0.1\n  N0.2\n" in err


def test_post_items_refuses_a_mix_and_an_empty_list_before_reading(
    issue: FakeIssue,
) -> None:
    mixed = [
        Item("A", "one", None, None),
        Item("C", "two", None, Recommend("fix", "d")),
    ]
    with pytest.raises(RulingError, match="cannot post settled and awaiting items"):
        post_items("o/r", 7, mixed, agent=AGENT, authors=AUTHORS)
    with pytest.raises(RulingError, match="no non-review item to post"):
        post_items("o/r", 7, [], agent=AGENT, authors=AUTHORS)
    assert issue.reads == 0
    assert issue.posted == []


@pytest.mark.parametrize(
    ("obj", "expected"),
    [
        ({"tier": "B", "text": "x"}, "a Tier B item needs cites"),
        ({"tier": "C", "text": "x"}, "a Tier C item needs recommend"),
        (
            {"tier": "A", "text": "x", "cites": {"source": "spec", "ref": "s"}},
            "cites are for Tier B only",
        ),
        (
            {"tier": "A", "text": "x", "recommend": {"word": "fix", "direction": "d"}},
            "recommend is for Tier C only",
        ),
        (
            {
                "tier": "C",
                "text": "x",
                "recommend": {"word": "fix", "direction": "d"},
                "cites": {"source": "spec", "ref": "s"},
            },
            "cites are for Tier B only",
        ),
        (
            {"tier": "C", "text": "x", "recommend": {"word": "ship", "direction": "d"}},
            "recommend.word must be one of",
        ),
        ({"tier": "D", "text": "x"}, 'tier must be "A", "B" or "C"'),
        ({"tier": None, "text": "x"}, 'tier must be "A", "B" or "C"'),
        ({"tier": "A"}, "missing keys ['text']"),
        ({"tier": "A", "text": "  "}, "text must be a non-empty string"),
        ({"tier": "A", "text": 5}, "text must be a non-empty string"),
        ({"tier": "A", "text": "x", "priority": 1}, "unknown keys ['priority']"),
        ({"tier": "A", "text": "x", "kind": KIND}, "only a payload holds"),
        ({"tier": "B", "text": "x", "cites": "spec"}, "cites must be an object"),
        (
            {"tier": "B", "text": "x", "cites": {"source": "web", "ref": "s"}},
            "cites.source must be one of",
        ),
        (
            {"tier": "B", "text": "x", "cites": {"source": "spec", "ref": ""}},
            "cites.ref must be a non-empty one-line string",
        ),
        (
            {"tier": "B", "text": "x", "cites": {"source": "spec", "ref": "a\nb"}},
            "cites.ref must be a non-empty one-line string",
        ),
        (
            {"tier": "B", "text": "x", "cites": {"source": "spec", "ref": "see N0.S1"}},
            "holds an N0.S token",
        ),
        ({"tier": "C", "text": "x", "recommend": "fix"}, "recommend must be an object"),
        (
            {"tier": "C", "text": "x", "recommend": {"word": "fix", "direction": ""}},
            "recommend.direction must be a non-empty one-line string",
        ),
        (
            {"tier": "C", "text": "x", "recommend": {"word": "fix"}},
            "missing keys ['direction']",
        ),
        ({"tier": "A", "text": "N0.3: numbered"}, "starts with an N0. ID"),
    ],
)
def test_bad_item_files_are_refused_with_the_file_named(
    issue: FakeIssue,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    obj: dict[str, Any],
    expected: str,
) -> None:
    path = json_file(tmp_path, obj, "bad.json")
    code, out, err = run(capsys, *POST, "--item-file", path)
    assert (code, out) == (1, "")
    assert expected in err
    assert "bad.json" in err
    assert issue.posted == []


@pytest.mark.parametrize(
    "shape",
    [
        "Human ruling: fix it",
        "Driver ruling: fix it",
        "Recorded: 2026-01-01",
        "- N0.4: copied from a run",
        "<!-- a comment -->",
        "see vergil-record here",
        "a VERGIL-RECORD in capitals",
    ],
)
@pytest.mark.parametrize("indent", ["", "   "])
@pytest.mark.parametrize("first_line", [True, False])
def test_item_text_imitating_a_record_refused(
    issue: FakeIssue,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    shape: str,
    indent: str,
    first_line: bool,
) -> None:
    text = f"{indent}{shape}\nmore" if first_line else f"Finding.\n{indent}{shape}"
    path = item_file(tmp_path, text, "imitate.txt")
    code, out, err = run(capsys, *POST, "--item-file", path)
    assert (code, out) == (1, "")
    assert "imitate.txt" in err
    assert "imitates a ruling or a machine record" in err
    assert issue.posted == []


def test_tiered_item_text_imitating_a_record_refused(
    issue: FakeIssue, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = json_file(tmp_path, {"tier": "A", "text": "Finding.\n  Driver ruling: fix"}, "a.json")
    code, _out, err = run(capsys, *POST, "--item-file", path)
    assert code == 1
    assert "a.json" in err
    assert issue.posted == []


def test_a_cited_ref_imitating_a_record_is_refused(
    issue: FakeIssue, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = json_file(
        tmp_path,
        {"tier": "B", "text": "x", "cites": {"source": "spec", "ref": "a <!-- b"}},
        "ref.json",
    )
    code, _out, err = run(capsys, *POST, "--item-file", path)
    assert code == 1
    assert "ref.json" in err
    assert "imitates a ruling or a machine record" in err


def test_a_non_ascii_citation_is_refused_as_not_plain_text(
    issue: FakeIssue, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = json_file(
        tmp_path,
        {"tier": "B", "text": "x", "cites": {"source": "spec", "ref": "§5.1"}},
        "sect.json",
    )
    code, _out, err = run(capsys, *POST, "--item-file", path)
    assert code == 1
    assert "is not plain text" in err
    assert issue.posted == []


# --- principle citations, checked at --base -----------------------------------------


def _principle_item(tmp_path: Path, ref: str, name: str = "principle.json") -> str:
    return json_file(
        tmp_path,
        {"tier": "B", "text": "Follow it.", "cites": {"source": "principle", "ref": ref}},
        name,
    )


@pytest.mark.parametrize(
    "ref",
    [
        "Correctness over cost over speed.",
        "Keep the change small and clear.",
        "No silent failures",
    ],
)
def test_principle_citation_checked_at_base(
    make_repo: Callable[[str | None], Path], tmp_path: Path, ref: str
) -> None:
    """Each bullet's leading sentence, joined across its lines, passes at the base."""
    root = make_repo(CLAUDE_MD)
    path = _principle_item(tmp_path, ref)
    items = load_items([Path(path)], repo_root=root, base="HEAD")
    assert items == [Item("B", "Follow it.", Cite("principle", ref), None)]


@pytest.mark.parametrize(
    "ref",
    [
        "Keep the change small and clear",
        "Keep the change small and clear. ",
        "keep the change small and clear.",
        "A second sentence stays out.",
        "Intro prose before the bullets.",
        "Only in the worktree.",
    ],
)
def test_principle_citation_that_is_not_a_leading_sentence_is_refused(
    make_repo: Callable[[str | None], Path], tmp_path: Path, ref: str
) -> None:
    """A ref that differs by a character, is a later sentence, is no bullet, or is uncommitted."""
    root = make_repo(CLAUDE_MD)
    (root / "CLAUDE.md").write_text(CLAUDE_MD + "- Only in the worktree.\n", encoding="utf-8")
    path = _principle_item(tmp_path, ref)
    with pytest.raises(RulingError, match="principle.json") as caught:
        load_items([Path(path)], repo_root=root, base="HEAD")
    assert "is not the leading sentence of a bullet" in str(caught.value)


def test_principle_citation_without_base_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], issue: FakeIssue
) -> None:
    path = json_file(
        tmp_path,
        {"tier": "B", "text": "x", "cites": {"source": "principle", "ref": "No silent failures"}},
        "nobase.json",
    )
    code, out, err = run(capsys, *POST, "--item-file", path)
    assert (code, out) == (1, "")
    assert "nobase.json" in err
    assert "pass --base <sha>" in err
    assert issue.posted == []


def test_principle_citation_is_posted_through_the_cli_at_base(
    issue: FakeIssue,
    make_repo: Callable[[str | None], Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = make_repo(CLAUDE_MD)
    monkeypatch.chdir(root)
    path = json_file(
        tmp_path,
        {"tier": "B", "text": "x", "cites": {"source": "principle", "ref": "No silent failures"}},
        "cli.json",
    )
    code, _out, _err = run(capsys, *POST, "--item-file", path, "--base", "HEAD")
    assert code == 0
    assert items_of(issue.posted[0])[0]["cites"] == {
        "source": "principle",
        "ref": "No silent failures",
    }


def test_base_outside_a_git_repository_exits_1_without_a_traceback(
    issue: FakeIssue,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``--base`` where git reports no repository is a refusal on stderr, not a traceback."""

    def not_a_repository() -> Path:
        raise subprocess.CalledProcessError(128, ["git", "rev-parse", "--show-toplevel"])

    monkeypatch.setattr(vrg_non_review_item.git, "repo_root", not_a_repository)
    path = json_file(
        tmp_path,
        {"tier": "B", "text": "x", "cites": {"source": "principle", "ref": "No silent failures"}},
        "outside.json",
    )
    code, out, err = run(capsys, *POST, "--item-file", path, "--base", "HEAD")
    assert (code, out) == (1, "")
    assert err == "vrg-non-review-item: --base needs a git repository; run it inside one\n"
    assert "Traceback" not in err
    assert issue.posted == []


@pytest.mark.parametrize(
    ("base", "claude_md", "expected"),
    [
        ("no-such-rev", CLAUDE_MD, "cannot read the engineering principles at no-such-rev"),
        ("-option", CLAUDE_MD, "not a git revision"),
        ("HEAD", None, "cannot read the engineering principles at HEAD"),
        ("HEAD", "no template region here\n", "cannot read the engineering principles"),
        (
            "HEAD",
            f"{_BEGIN}\n## Other\n- text\n{_END}\n",
            "no ## Engineering principles section",
        ),
    ],
)
def test_principles_that_cannot_be_read_refuse_with_the_file_named(
    make_repo: Callable[[str | None], Path],
    tmp_path: Path,
    base: str,
    claude_md: str | None,
    expected: str,
) -> None:
    root = make_repo(claude_md)
    path = json_file(
        tmp_path,
        {"tier": "B", "text": "x", "cites": {"source": "principle", "ref": "No silent failures"}},
        "unreadable.json",
    )
    with pytest.raises(RulingError, match="unreadable.json") as caught:
        load_items([Path(path)], repo_root=root, base=base)
    assert expected in str(caught.value)


def test_leading_sentences_join_continuation_lines_and_drop_the_bullet_end() -> None:
    section = (
        "## Engineering principles\n"
        "- one\n"
        "  two. Second.\n"
        "- three\n"
        "Plain line ends the bullet.\n"
        "  indented after prose\n"
        "- four.\n"
    )
    assert _leading_sentences(section) == {"one two.", "three", "four."}


# --- the record: the schema refusals ---------------------------------------------------


def _record(items: list[Any], heading: str = "settled") -> dict[str, Any]:
    return record_payload(heading, items)


def _item(tier: str | None, **fields: Any) -> dict[str, Any]:
    base: dict[str, Any] = {"id": "N0.1", "tier": tier, "cites": None, "recommend": None}
    base.update(fields)
    return base


CITE = {"source": "spec", "ref": "s"}
RECOMMEND = {"word": "fix", "direction": "d"}


@pytest.mark.parametrize(
    "payload",
    [
        _record([_item("A")], heading="maybe"),
        _record([]),
        {"kind": KIND, "v": 1, "heading": "settled", "items": "x"},
        {"kind": KIND, "v": 1, "heading": "settled", "items": ["x"]},
        _record([_item("A", id="N0.0")]),
        _record([_item("A", id="N0.01")]),
        _record([_item("A", id="N0.S1")]),
        _record([_item("A", id=3)]),
        _record([_item("D")]),
        _record([_item("C", recommend=RECOMMEND)]),
        _record([_item("A", cites=CITE)]),
        _record([_item("B")]),
        _record([_item("C")]),
        _record([_item(None, cites=CITE)]),
        _record([_item("A", extra=1)]),
        _record([_item("A", v=1)]),
        _record([_item("B", cites={"source": "web", "ref": "s"})]),
        _record([_item("B", cites="spec")]),
        _record([_item("B", cites={"source": "spec", "ref": ""})]),
        _record([_item("C", recommend={"word": "ship", "direction": "d"})]),
        _record([_item("C", recommend="fix")]),
        _record([_item("C", recommend={"word": "fix", "direction": ""})]),
        _record([_item("A", tier_x=None)]),
        _record(["not an item"]),
        _record([_item(None), _item("A")]),
        _record([_item("C", recommend=RECOMMEND)], heading="settled"),
        _record([_item("A")], heading="awaiting"),
        _record([_item(None)], heading="settled"),
    ],
)
def test_record_schema_refuses_a_bad_payload(payload: dict[str, Any]) -> None:
    with pytest.raises(MachineRecordError):
        machine_record.validate_payload(payload)


def test_record_schema_accepts_the_tiers_each_heading_holds() -> None:
    machine_record.validate_payload(_record([_item("A"), _item("B", cites=CITE)]))
    machine_record.validate_payload(
        _record([_item("C", recommend=RECOMMEND), _item(None)], heading="awaiting")
    )


# --- posted_items: the record only, carriers only --------------------------------------


def test_posted_items_reads_record_not_prose() -> None:
    body = render(
        [Item("A", "x", None, None), Item("B", "y", Cite("spec", "section 5.1"), None)], 1
    )
    forged = body.replace("- N0.1 [A]: x", "- N0.9 [C]: forged", 1)
    assert forged != body
    assert posted_items(forged) == [
        PostedItem("N0.1", "A", None, None),
        PostedItem("N0.2", "B", Cite("spec", "section 5.1"), None),
    ]


def test_posted_items_reads_tier_c_recommendations() -> None:
    body = render([Item("C", "maybe", None, Recommend("dismiss", "drop it"))], 4)
    assert posted_items(body) == [PostedItem("N0.4", "C", None, Recommend("dismiss", "drop it"))]


def test_posted_items_of_legacy_items_is_tier_none() -> None:
    body = render([legacy("old style")], 2)
    assert posted_items(body) == [PostedItem("N0.2", None, None, None)]


def test_non_carrier_never_read(issue: FakeIssue) -> None:
    """A merge-review step comment quoting a record gives no items, wherever the quote stands."""
    record = render([Item("A", "x", None, None)], 1).rsplit("\n\n", 1)[1]
    quoted_middle = f"Merge review step\n\nThe reviewer quoted:\n{record}\nand went on.\n"
    quoted_last = f"Merge review step\n\nThe reviewer quoted:\n{record}"
    assert posted_items(quoted_middle) is None
    assert posted_items(quoted_last) is None
    assert posted_items("") is None


def test_a_carrier_without_a_record_has_no_items() -> None:
    assert posted_items(f"{SETTLED}\n\n- N0.1 [A]: legacy prose with no record\n") is None


def test_a_carrier_of_another_kind_has_no_items(monkeypatch: pytest.MonkeyPatch) -> None:
    registry = dict(machine_record._REGISTRY)  # noqa: SLF001
    monkeypatch.setattr(machine_record, "_REGISTRY", registry)
    machine_record.register(
        "other-kind",
        1,
        lambda payload: machine_record.check_keys(payload, required=("blob",)),
        lambda _body: False,
    )
    other = machine_record.render_record("other-kind", {"blob": "x"})
    assert posted_items(f"{HEADING}\n\n{other}") is None


def test_a_carrier_with_a_bad_record_raises() -> None:
    bad = '<!-- vergil-record {"heading":"settled","items":"x","kind":"non-review-items","v":1} -->'
    with pytest.raises(MachineRecordError):
        posted_items(f"{SETTLED}\n\n{bad}")


# --- render and post_items: the record and the prose ----------------------------------


def test_render_of_settled_and_awaiting_records_both_headings() -> None:
    settled = render([Item("A", "one", None, None)], 1)
    assert settled.startswith(f"{SETTLED}\n\n- N0.1 [A]: one\n\n<!-- vergil-record ")
    awaiting = render([Item("C", "two", None, Recommend("file", "d"))], 2)
    assert awaiting.startswith(f"{HEADING}\n\n- N0.2 [C]: two\n  Recommend: file: d\n\n")


def test_render_refuses_a_prose_that_is_not_plain_text() -> None:
    with pytest.raises(RulingError, match="rendered non-review items is not plain text"):
        render([Item("A", "tab\there", None, None)], 1)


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


@pytest.mark.parametrize("command", ["status", "tally"])
def test_status_and_tally_need_an_issue(command: str, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _err = run(capsys, command)
    assert (code, out) == (2, "")
