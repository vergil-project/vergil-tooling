"""Tests for the triage tally: ``status`` and ``tally`` over a task's non-review items.

GitHub is faked with the trust layer's stubs (:mod:`tests.vergil_tooling.trust_stubs`).
The authors are the ones :mod:`tests.vergil_tooling.test_merge_review_record` uses: a
post is made as the derived ``<human>-vergil-user`` login, which must be on the agents list.
"""

from __future__ import annotations

import contextlib
import json
from typing import TYPE_CHECKING, Any

import pytest

from tests.vergil_tooling import trust_stubs
from vergil_tooling.bin import vrg_non_review_item
from vergil_tooling.lib import github, identity_mode
from vergil_tooling.lib.identity_mode import IdentityMode
from vergil_tooling.lib.machine_record import MachineRecordError
from vergil_tooling.lib.merge_review.record import counts_line
from vergil_tooling.lib.merge_review.record import render_record as render_review_record
from vergil_tooling.lib.non_review_items import (
    HEADING,
    SETTLED_HEADING,
    Cite,
    Item,
    Recommend,
    render,
)
from vergil_tooling.lib.rulings import RulingError, comments
from vergil_tooling.lib.triage_tally import (
    ItemState,
    Tally,
    TriageError,
    post_tally,
    render_line,
    status,
    tally,
    tally_report,
)
from vergil_tooling.lib.trusted_authors import TrustedAuthors

if TYPE_CHECKING:
    from collections.abc import Generator

KEY = ("o/r", 7)
AUTHORS = TrustedAuthors(human=("human",), agents=("human-vergil-user",))
AGENT: dict[str, str] = {"__typename": "Bot", "login": "human-vergil-user"}
IMPOSTOR: dict[str, str] = {"__typename": "User", "login": "human-vergil-user"}
HEAD = "a" * 40
FP = "b" * 64

A = Item("A", "fix the typo", None, None)
B = Item("B", "tidy the doc", Cite("spec", "5.3"), None)
C = Item("C", "decide the name", None, Recommend("accept", "keep the name"))
UNTIERED = Item(None, "an old finding", None, None)

LEGACY_TEXT = f"{HEADING}\n\n- N0.1: an old finding"
BAD_RECORD = (
    '<!-- vergil-record {"heading":"awaiting","items":[],"kind":"non-review-items","v":1} -->'
)
ZERO_HUMAN = {"accept": 0, "fix": 0, "decline": 0, "dismiss": 0, "file": 0}

DOCTRINE_FORMS = [
    "Human ruling: N0.S1 record: keep the note. 2026-11-01T10:00:00Z",
    "Human ruling: N0.S1 reject: drop the finding. 2026-11-01T10:00:00Z",
    "Human ruling: N0.1 extract: take it out. 2026-11-01T10:00:00Z",
    "Human ruling: N0.1 continue: go on. 2026-11-01T10:00:00Z",
    "Human ruling: N0.1 handoff: hand off what is done. 2026-11-01T10:00:00Z",
    "Human ruling: N0.1 unbatch: split the batch. 2026-11-01T10:00:00Z",
    "Human ruling: security: 1 findings: 0 fix, 1 record, 0 reject. 2026-11-01T10:00:00Z",
]


@contextlib.contextmanager
def _no_org(_org: str | None) -> Generator[None]:
    yield


@pytest.fixture
def layer(monkeypatch: pytest.MonkeyPatch) -> trust_stubs.FakeItems:
    fake = trust_stubs.FakeItems(strict=True)
    monkeypatch.setattr(github, "graphql", fake)
    monkeypatch.setattr(github, "target_org", _no_org)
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


def set_issue(layer: trust_stubs.FakeItems, *nodes: dict[str, Any]) -> None:
    layer.items[KEY] = trust_stubs.item(nodes=list(nodes))


def by_agent(cid: int, body: str, **kwargs: Any) -> dict[str, Any]:
    return trust_stubs.comment(cid, body, AGENT, **kwargs)


def ruling(item_id: str, word: str) -> str:
    return f"Human ruling: {item_id} {word}: keep it. 2026-11-01T10:00:00Z"


def ruling_superseding(item_id: str, word: str, comment_id: int) -> str:
    """A corrected ruling line that names the comment it replaces."""
    return (
        f"Human ruling: {item_id} {word}: keep it. Supersedes: {comment_id}. 2026-11-01T10:00:00Z"
    )


def counts(defect: int = 0, out_of_scope: int = 0) -> str:
    """A merge-review counts record line, one count per kind."""
    return counts_line(
        {"defect": defect, "design-question": 0, "out-of-scope": out_of_scope, "pre-existing": 0}
    )


def review_closing(counts_record: str | None) -> str:
    """A merge-review closing comment; *counts_record* None is an older comment with no counts."""
    record = render_review_record(HEAD, FP, "eligible")
    body = f"Merge review: done: eligible; accepted-risk 0\n{record}\n- R1: fixed"
    return body if counts_record is None else f"{body}\n{counts_record}"


def stat() -> list[ItemState]:
    return status("o/r", 7, authors=AUTHORS)


def tal() -> Tally:
    return tally("o/r", 7, authors=AUTHORS)


# --- status -------------------------------------------------------------------------


def test_status_settled_by_records(layer: trust_stubs.FakeItems) -> None:
    set_issue(layer, by_agent(1, render([A, B], 1)), by_agent(2, render([C], 3)))
    assert stat() == [
        ItemState("N0.1", "A", True, "tier-a"),
        ItemState("N0.2", "B", True, "driver"),
        ItemState("N0.3", "C", False, None),
    ]
    set_issue(
        layer,
        by_agent(1, render([A, B], 1)),
        by_agent(2, render([C], 3)),
        by_agent(3, ruling("N0.3", "accept")),
    )
    assert stat()[2] == ItemState("N0.3", "C", True, "human")


def test_status_ignores_prose(layer: trust_stubs.FakeItems) -> None:
    set_issue(
        layer,
        by_agent(1, render([C], 3)),
        by_agent(2, "Driver ruling: N0.3: accept. 2026-11-01T10:00:00Z\nDriver ruling: N0.3 done"),
    )
    assert stat() == [ItemState("N0.3", "C", False, None)]


def test_status_recorded_settles_by_recorded(layer: trust_stubs.FakeItems) -> None:
    set_issue(
        layer,
        by_agent(1, render([C], 1)),
        by_agent(2, "Recorded: N0.1"),
        by_agent(3, "Prose that names Recorded: N0.1 settles nothing"),
    )
    assert stat() == [ItemState("N0.1", "C", True, "recorded")]


def test_status_malformed_record_exits_1(
    layer: trust_stubs.FakeItems, capsys: pytest.CaptureFixture[str]
) -> None:
    body = f"{HEADING}\n\n- N0.1: x\n\n{BAD_RECORD}"
    set_issue(layer, by_agent(1, body))
    with pytest.raises(MachineRecordError):
        stat()
    code, out, _err = run(capsys, "status", "--issue", "o/r#7")
    assert (code, out) == (1, "")


def test_status_ignores_records_of_other_kinds(
    layer: trust_stubs.FakeItems, capsys: pytest.CaptureFixture[str]
) -> None:
    set_issue(layer, by_agent(1, render([A], 1)), by_agent(2, review_closing(counts(defect=2))))
    assert stat() == [ItemState("N0.1", "A", True, "tier-a")]
    assert run(capsys, "status", "--issue", "o/r#7")[0] == 0
    assert run(capsys, "tally", "--issue", "o/r#7")[0] == 0


def test_status_legacy_comment_exits_1(layer: trust_stubs.FakeItems) -> None:
    set_issue(layer, by_agent(7, LEGACY_TEXT))
    with pytest.raises(TriageError) as caught:
        stat()
    message = "\n".join(caught.value.problems)
    assert "comment 7 is a legacy-format comment" in message
    assert "delete the legacy comment and run the task again" in message


@pytest.mark.parametrize(
    "body",
    [
        "## Awaiting a ruling\n\nN0.1: something\n\nN0.2: other",
        "#Awaiting a ruling\n\nN0.1: something",
        "### Awaiting a ruling   \n\nN0.1: something",
    ],
)
def test_status_markdown_headed_legacy_comment_exits_1(
    layer: trust_stubs.FakeItems, capsys: pytest.CaptureFixture[str], body: str
) -> None:
    set_issue(layer, by_agent(7, body))
    with pytest.raises(TriageError) as caught:
        stat()
    message = "\n".join(caught.value.problems)
    assert "comment 7 is a legacy-format comment" in message
    assert "delete the legacy comment and run the task again" in message
    code, out, err = run(capsys, "status", "--issue", "o/r#7")
    assert (code, out) == (1, "")
    assert "comment 7 is a legacy-format comment" in err


def test_tally_counts_markdown_headed_legacy_comment(
    layer: trust_stubs.FakeItems, capsys: pytest.CaptureFixture[str]
) -> None:
    set_issue(layer, by_agent(1, "## Awaiting a ruling\n\nN0.1: something\n\nN0.2: other"))
    code, out, err = run(capsys, "tally", "--issue", "o/r#7", "--json")
    assert code == 0
    data = json.loads(out)
    assert (data["legacy"], data["untiered"], data["a"], data["b"], data["c"]) == (1, 0, 0, 0, 0)
    assert "comment 1 is a legacy-format comment" in err


def test_status_settled_heading_without_a_record_is_refused(layer: trust_stubs.FakeItems) -> None:
    set_issue(layer, by_agent(1, f"{SETTLED_HEADING}\n\n- N0.1 [A]: x"))
    with pytest.raises(TriageError, match="comment 1 has the 'Settled in the run' heading"):
        stat()


def test_status_read_failure_exits_1(
    layer: trust_stubs.FakeItems,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fail(_query: str, **_variables: object) -> dict[str, Any]:
        raise github.GitHubAPIError(1, ("gh",), None, "HTTP 500")

    monkeypatch.setattr(github, "graphql", fail)
    code, out, err = run(capsys, "status", "--issue", "o/r#7")
    assert (code, out) == (1, "")
    assert "HTTP 500" in err


STATUS_CASES: list[tuple[list[str], int]] = [
    ([render([A], 1)], 0),
    ([render([C], 1)], 3),
    ([render([C], 1), ruling("N0.1", "accept")], 0),
    ([LEGACY_TEXT], 1),
    ([render([C], 1), "Human ruling: N0.1 bogus: keep it. 2026-11-01T10:00:00Z"], 1),
]


@pytest.mark.parametrize(("bodies", "code"), STATUS_CASES)
def test_status_cli_exit_codes(
    layer: trust_stubs.FakeItems,
    capsys: pytest.CaptureFixture[str],
    bodies: list[str],
    code: int,
) -> None:
    set_issue(layer, *(by_agent(i, body) for i, body in enumerate(bodies, start=1)))
    assert run(capsys, "status", "--issue", "o/r#7")[0] == code


def test_status_cli_pending_lists_the_items(
    layer: trust_stubs.FakeItems, capsys: pytest.CaptureFixture[str]
) -> None:
    set_issue(layer, by_agent(1, render([A], 1)), by_agent(2, render([UNTIERED], 2)))
    code, out, err = run(capsys, "status", "--issue", "o/r#7")
    assert code == 3
    assert out == "N0.1 tier A: settled (tier-a)\nN0.2 untiered: pending\n"
    assert err == "vrg-non-review-item: 1 non-review item(s) not settled on o/r#7: N0.2\n"


def test_status_cli_json(layer: trust_stubs.FakeItems, capsys: pytest.CaptureFixture[str]) -> None:
    set_issue(
        layer,
        by_agent(1, render([A], 1)),
        by_agent(2, render([C], 2)),
        by_agent(3, ruling("N0.2", "accept")),
    )
    code, out, _err = run(capsys, "status", "--issue", "o/r#7", "--json")
    assert code == 0
    assert json.loads(out) == [
        {"id": "N0.1", "tier": "A", "settled": True, "by": "tier-a"},
        {"id": "N0.2", "tier": "C", "settled": True, "by": "human"},
    ]


# --- rulings ------------------------------------------------------------------------


def test_status_ignores_a_ruling_on_an_unknown_id(layer: trust_stubs.FakeItems) -> None:
    set_issue(layer, by_agent(1, render([C], 1)), by_agent(2, ruling("N0.4", "accept")))
    assert stat() == [ItemState("N0.1", "C", False, None)]
    t = tal()
    assert t.human == {**ZERO_HUMAN, "accept": 1}
    assert (t.matched, t.matched_of) == (0, 0)


@pytest.mark.parametrize("line", DOCTRINE_FORMS)
def test_doctrine_ruling_forms_recognised(layer: trust_stubs.FakeItems, line: str) -> None:
    set_issue(layer, by_agent(1, render([C], 1)), by_agent(2, line))
    assert stat() == [ItemState("N0.1", "C", False, None)]
    report = tally_report("o/r", 7, authors=AUTHORS)
    assert report.malformed == ()
    assert report.tally.human == ZERO_HUMAN
    assert (report.tally.matched, report.tally.matched_of) == (0, 0)


BAD_RULINGS = [
    "Human ruling: N0.1 accept: keep it.",
    "Human ruling: N0.1 record: keep it. 2026-11-01T10:00:00Z",
    "Human ruling: N0.S1 accept: keep it. 2026-11-01T10:00:00Z",
    "Human ruling: security: 1 findings: 0 fix. 2026-11-01T10:00:00Z",
    "Human ruling: accept: keep it. Supersedes: 2. 2026-11-01T10:00:00Z",
    "Human ruling: N0.1 accept: keep it. Supersedes: abc. 2026-11-01T10:00:00Z",
    "Human ruling: N0.1 accept: keep it. Supersedes: 0. 2026-11-01T10:00:00Z",
    "Human ruling: N0.1 accept: keep it. Supersedes: 2.",
]


@pytest.mark.parametrize("line", BAD_RULINGS)
def test_unknown_ruling_line_exits_1(
    layer: trust_stubs.FakeItems, capsys: pytest.CaptureFixture[str], line: str
) -> None:
    set_issue(layer, by_agent(1, render([C], 1)), by_agent(5, line))
    assert tally_report("o/r", 7, authors=AUTHORS).malformed == ((5, line),)
    with pytest.raises(TriageError) as caught:
        stat()
    assert caught.value.problems == (f"comment 5: malformed ruling line, counted nowhere: {line}",)
    code, _out, err = run(capsys, "tally", "--issue", "o/r#7")
    assert code == 1
    assert f"comment 5: malformed ruling line, counted nowhere: {line}" in err


REPEATED_RULING = (
    "non-review item N0.1 has more than one item-word ruling: comment 2 and comment 3;"
    " the ID is refused, and no ruling on it is kept"
)


@pytest.mark.parametrize("second", ["accept", "fix"])
def test_repeated_item_word_ruling_is_refused(
    layer: trust_stubs.FakeItems, capsys: pytest.CaptureFixture[str], second: str
) -> None:
    set_issue(
        layer,
        by_agent(1, render([C], 1)),
        by_agent(2, ruling("N0.1", "fix")),
        by_agent(3, ruling("N0.1", second)),
    )
    with pytest.raises(TriageError) as status_caught:
        stat()
    assert status_caught.value.problems == (REPEATED_RULING,)
    with pytest.raises(TriageError) as tally_caught:
        tal()
    assert tally_caught.value.problems == (REPEATED_RULING,)
    code, out, err = run(capsys, "tally", "--issue", "o/r#7")
    assert (code, out) == (1, "")
    assert f"{REPEATED_RULING}\n" in err


def test_repeated_non_item_rulings_are_still_skipped(layer: trust_stubs.FakeItems) -> None:
    set_issue(
        layer,
        by_agent(1, render([C], 1)),
        by_agent(2, ruling("N0.1", "fix")),
        by_agent(3, "Human ruling: N0.1 extract: take it out. 2026-11-01T10:00:00Z"),
        by_agent(4, "Human ruling: N0.1 continue: go on. 2026-11-01T10:00:00Z"),
        by_agent(5, DOCTRINE_FORMS[-1]),
        by_agent(6, DOCTRINE_FORMS[-1]),
    )
    t = tal()
    assert t.human == {**ZERO_HUMAN, "fix": 1}
    assert (t.matched, t.matched_of) == (0, 1)
    assert stat() == [ItemState("N0.1", "C", True, "human")]


def test_superseded_ruling_is_replaced_by_the_newer_one(layer: trust_stubs.FakeItems) -> None:
    set_issue(
        layer,
        by_agent(1, render([C], 1)),
        by_agent(2, ruling("N0.1", "fix")),
        by_agent(3, ruling_superseding("N0.1", "accept", 2)),
    )
    assert stat() == [ItemState("N0.1", "C", True, "human")]
    t = tal()
    assert t.human == {**ZERO_HUMAN, "accept": 1}
    assert (t.matched, t.matched_of) == (1, 1)


def test_chain_of_superseding_rulings_counts_the_newest(layer: trust_stubs.FakeItems) -> None:
    set_issue(
        layer,
        by_agent(1, render([C], 1)),
        by_agent(2, ruling("N0.1", "fix")),
        by_agent(3, ruling_superseding("N0.1", "accept", 2)),
        by_agent(4, ruling_superseding("N0.1", "decline", 3)),
    )
    assert stat() == [ItemState("N0.1", "C", True, "human")]
    t = tal()
    assert t.human == {**ZERO_HUMAN, "decline": 1}
    assert (t.matched, t.matched_of) == (0, 1)


def test_two_rulings_on_one_id_in_one_comment_are_refused(
    layer: trust_stubs.FakeItems, capsys: pytest.CaptureFixture[str]
) -> None:
    set_issue(
        layer,
        by_agent(1, render([C], 1)),
        by_agent(2, ruling("N0.1", "fix") + "\n" + ruling("N0.1", "accept")),
    )
    msg = (
        "non-review item N0.1 has more than one item-word ruling: comment 2 and comment 2;"
        " the ID is refused, and no ruling on it is kept"
    )
    with pytest.raises(TriageError) as caught:
        stat()
    assert caught.value.problems == (msg,)
    code, _out, err = run(capsys, "tally", "--issue", "o/r#7")
    assert code == 1
    assert f"{msg}\n" in err


@pytest.mark.parametrize(
    ("ruling_comments", "msg"),
    [
        (
            [(2, ruling("N0.1", "fix")), (3, ruling_superseding("N0.1", "accept", 9))],
            "non-review item N0.1: the ruling in comment 3 supersedes comment 9, which is not an"
            " earlier item-word ruling on N0.1; the ID is refused, and no ruling on it is kept",
        ),
        (
            [(2, ruling("N0.2", "fix")), (3, ruling_superseding("N0.1", "accept", 2))],
            "non-review item N0.1: the ruling in comment 3 supersedes comment 2, which is not an"
            " earlier item-word ruling on N0.1; the ID is refused, and no ruling on it is kept",
        ),
        (
            [(2, ruling_superseding("N0.1", "accept", 1))],
            "non-review item N0.1: the ruling in comment 2 supersedes comment 1, which is not an"
            " earlier item-word ruling on N0.1; the ID is refused, and no ruling on it is kept",
        ),
    ],
    ids=["nonexistent", "other-id", "not-a-ruling"],
)
def test_supersedes_naming_a_non_ruling_is_refused(
    layer: trust_stubs.FakeItems,
    capsys: pytest.CaptureFixture[str],
    ruling_comments: list[tuple[int, str]],
    msg: str,
) -> None:
    set_issue(
        layer,
        by_agent(1, render([C], 1)),
        *(by_agent(cid, body) for cid, body in ruling_comments),
    )
    with pytest.raises(TriageError) as status_caught:
        stat()
    assert status_caught.value.problems == (msg,)
    with pytest.raises(TriageError) as tally_caught:
        tal()
    assert tally_caught.value.problems == (msg,)
    code, out, err = run(capsys, "tally", "--issue", "o/r#7")
    assert (code, out) == (1, "")
    assert f"{msg}\n" in err


def test_supersedes_a_later_ruling_is_refused(layer: trust_stubs.FakeItems) -> None:
    set_issue(
        layer,
        by_agent(1, render([C], 1)),
        by_agent(2, ruling_superseding("N0.1", "fix", 3)),
        by_agent(3, ruling("N0.1", "accept")),
    )
    with pytest.raises(TriageError) as caught:
        stat()
    assert caught.value.problems == (
        "non-review item N0.1: the ruling in comment 2 supersedes comment 3, which is not an"
        " earlier item-word ruling on N0.1; the ID is refused, and no ruling on it is kept",
    )


def test_two_rulings_superseding_one_are_refused(layer: trust_stubs.FakeItems) -> None:
    set_issue(
        layer,
        by_agent(1, render([C], 1)),
        by_agent(2, ruling("N0.1", "fix")),
        by_agent(3, ruling_superseding("N0.1", "accept", 2)),
        by_agent(4, ruling_superseding("N0.1", "decline", 2)),
    )
    with pytest.raises(TriageError) as caught:
        stat()
    assert caught.value.problems == (
        "non-review item N0.1 has more than one item-word ruling: comment 3 and comment 4;"
        " the ID is refused, and no ruling on it is kept",
    )


def test_unlinked_duplicate_after_a_superseded_ruling_is_refused(
    layer: trust_stubs.FakeItems,
) -> None:
    set_issue(
        layer,
        by_agent(1, render([C], 1)),
        by_agent(2, ruling("N0.1", "fix")),
        by_agent(3, ruling_superseding("N0.1", "accept", 2)),
        by_agent(4, ruling("N0.1", "decline")),
    )
    with pytest.raises(TriageError) as caught:
        stat()
    assert caught.value.problems == (
        "non-review item N0.1 has more than one item-word ruling: comment 3 and comment 4;"
        " the ID is refused, and no ruling on it is kept",
    )


def test_plain_ruling_mentioning_supersedes_is_unaffected(layer: trust_stubs.FakeItems) -> None:
    plain = "Human ruling: N0.1 fix: keep. Supersedes is not used here. 2026-11-01T10:00:00Z"
    set_issue(layer, by_agent(1, render([C], 1)), by_agent(2, plain))
    assert stat() == [ItemState("N0.1", "C", True, "human")]
    assert tal().human == {**ZERO_HUMAN, "fix": 1}


@pytest.mark.parametrize(
    "line",
    [
        "Recorded:",
        "Recorded: N0.01",
        "Recorded: N0.1 extra",
        "Recorded: n0.1",
        "Recorded: N0.S1",
    ],
)
def test_malformed_recorded_line_exits_1(
    layer: trust_stubs.FakeItems,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    line: str,
) -> None:
    set_issue(layer, by_agent(1, render([C], 1)), by_agent(5, line))
    problem = f"comment 5: malformed Recorded line, counted nowhere: {line}"
    assert tally_report("o/r", 7, authors=AUTHORS).malformed == ((5, line),)
    with pytest.raises(TriageError) as caught:
        stat()
    assert caught.value.problems == (problem,)
    code, _out, err = run(capsys, "tally", "--issue", "o/r#7")
    assert code == 1
    assert f"{problem}\n" in err

    def boom(*_args: object, **_kwargs: object) -> Any:
        raise AssertionError("nothing may be posted")

    monkeypatch.setattr(github, "post_json_once", boom)
    code, out, err = run(capsys, "tally", "--issue", "o/r#7", "--post")
    assert (code, out) == (1, "")
    assert "not posted" in err


def test_item_in_two_records_is_refused(
    layer: trust_stubs.FakeItems,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    set_issue(layer, by_agent(1, render([C], 1)), by_agent(2, render([C], 1)))
    problem = (
        "non-review item N0.1 is in more than one non-review-items record: comment 1 and"
        " comment 2; the ID is refused, and it is counted nowhere"
    )
    with pytest.raises(TriageError) as status_caught:
        stat()
    assert status_caught.value.problems == (problem,)
    with pytest.raises(TriageError) as tally_caught:
        tal()
    assert tally_caught.value.problems == (problem,)
    code, out, err = run(capsys, "tally", "--issue", "o/r#7")
    assert (code, out) == (1, "")
    assert f"{problem}\n" in err

    def boom(*_args: object, **_kwargs: object) -> Any:
        raise AssertionError("nothing may be posted")

    monkeypatch.setattr(github, "post_json_once", boom)
    code, out, err = run(capsys, "tally", "--issue", "o/r#7", "--post")
    assert (code, out) == (1, "")


@pytest.mark.parametrize("flags", [[], ["--json"], ["--post"], ["--post", "--json"]])
def test_tally_reads_the_trusted_stream_once(
    layer: trust_stubs.FakeItems,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    flags: list[str],
) -> None:
    set_issue(
        layer,
        by_agent(1, render([C], 1)),
        by_agent(2, ruling("N0.1", "accept")),
        by_agent(3, review_closing(counts(defect=1))),
    )
    reads: list[tuple[str, int]] = []
    read_stream = comments.read_stream

    def counting(*args: Any, **kwargs: Any) -> Any:
        reads.append((args[0], args[1]))
        return read_stream(*args, **kwargs)

    posted: list[str] = []

    def fake_post(_endpoint: str, body: dict[str, object], **_kwargs: object) -> Any:
        posted.append(str(body["body"]))
        return {"id": 99}

    monkeypatch.setattr(comments, "read_stream", counting)
    monkeypatch.setattr(github, "post_json_once", fake_post)
    code, out, _err = run(capsys, "tally", "--issue", "o/r#7", *flags)
    assert code == 0
    assert reads == [("o/r", 7)]
    line = (
        "Triage: A 0, B 0, C 1; review: 0 out-of-scope, 1 defect (1 records); human: 1 accept,"
        " 0 fix, 0 decline, 0 dismiss, 0 file; matched recommendation 1/1"
    )
    assert posted == ([line] if "--post" in flags else [])
    if "--json" in flags:
        assert json.loads(out)["defect"] == 1
    else:
        assert out == f"{line}\n"


# --- tally --------------------------------------------------------------------------


def test_tally_counts_tiers(layer: trust_stubs.FakeItems) -> None:
    set_issue(layer, by_agent(1, render([A, A, B], 1)), by_agent(2, render([C], 4)))
    t = tal()
    assert (t.a, t.b, t.c, t.untiered) == (2, 1, 1, 0)


def test_tally_counts_untiered_items(layer: trust_stubs.FakeItems) -> None:
    set_issue(layer, by_agent(1, render([UNTIERED], 1)))
    t = tal()
    assert (t.a, t.b, t.c, t.untiered) == (0, 0, 0, 1)


def test_tally_counts_legacy_comments(
    layer: trust_stubs.FakeItems, capsys: pytest.CaptureFixture[str]
) -> None:
    set_issue(layer, by_agent(1, LEGACY_TEXT))
    code, out, err = run(capsys, "tally", "--issue", "o/r#7", "--json")
    assert code == 0
    data = json.loads(out)
    assert (data["legacy"], data["untiered"], data["a"], data["b"], data["c"]) == (1, 0, 0, 0, 0)
    assert "comment 1 is a legacy-format comment" in err


def test_tally_human_rulings_on_tier_c_only(layer: trust_stubs.FakeItems) -> None:
    set_issue(
        layer,
        by_agent(1, render([C], 1)),
        by_agent(2, render([UNTIERED], 2)),
        by_agent(3, ruling("N0.1", "fix")),
        by_agent(4, ruling("N0.2", "accept")),
    )
    t = tal()
    assert t.human == {**ZERO_HUMAN, "fix": 1, "accept": 1}
    assert (t.matched, t.matched_of) == (0, 1)


@pytest.mark.parametrize(("word", "matched"), [("accept", 1), ("fix", 0)])
def test_tally_matched_recommendation(
    layer: trust_stubs.FakeItems, word: str, matched: int
) -> None:
    set_issue(layer, by_agent(1, render([C], 1)), by_agent(2, ruling("N0.1", word)))
    t = tal()
    assert (t.matched, t.matched_of) == (matched, 1)
    assert render_line(t).endswith(f"matched recommendation {matched}/1")


def test_tally_sums_review_records(layer: trust_stubs.FakeItems) -> None:
    set_issue(
        layer,
        by_agent(1, review_closing(counts(defect=1))),
        by_agent(2, review_closing(counts(defect=1, out_of_scope=2))),
    )
    t = tal()
    assert (t.out_of_scope, t.defect, t.records, t.records_without_counts) == (2, 2, 2, 0)
    assert render_line(t).split("; ")[1] == "review: 2 out-of-scope, 2 defect (2 records)"


def test_tally_record_without_counts(layer: trust_stubs.FakeItems) -> None:
    set_issue(
        layer,
        by_agent(1, review_closing(None)),
        by_agent(2, review_closing(counts_line(None))),
    )
    t = tal()
    assert (t.records, t.records_without_counts, t.out_of_scope, t.defect) == (2, 1, 0, 0)
    assert "(2 records, 1 without counts)" in render_line(t)


def test_tally_malformed_counts_record_exits_1(
    layer: trust_stubs.FakeItems, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = '<!-- vergil-record {"kind":"merge-review-counts","kinds":"x","v":1} -->'
    record = render_review_record(HEAD, FP, "eligible")
    closing = f"Merge review: done: eligible; accepted-risk 0\n{record}\n{bad}"
    set_issue(layer, by_agent(2, closing))
    code, out, err = run(capsys, "tally", "--issue", "o/r#7")
    assert (code, out) == (1, "")
    assert "merge-review-counts" in err


def test_tally_ignores_untrusted_and_edited_comments(layer: trust_stubs.FakeItems) -> None:
    set_issue(
        layer,
        trust_stubs.comment(1, render([A], 1), trust_stubs.OUTSIDER),
        by_agent(2, render([B], 2), editor=AGENT),
        by_agent(3, render([C], 3)),
        trust_stubs.comment(4, ruling("N0.3", "accept"), trust_stubs.HUMAN),
        by_agent(5, ruling("N0.3", "fix"), editor=AGENT),
        trust_stubs.comment(6, ruling("N0.3", "decline"), trust_stubs.OUTSIDER),
    )
    t = tal()
    assert (t.a, t.b, t.c) == (0, 0, 1)
    assert t.human == ZERO_HUMAN
    assert stat() == [ItemState("N0.3", "C", False, None)]


# --- rendering ----------------------------------------------------------------------


def test_render_line_exact() -> None:
    t = Tally(
        a=4,
        b=2,
        c=1,
        untiered=0,
        legacy=0,
        out_of_scope=0,
        defect=1,
        records=1,
        records_without_counts=0,
        human={**ZERO_HUMAN, "accept": 1},
        matched=1,
        matched_of=1,
    )
    assert render_line(t) == (
        "Triage: A 4, B 2, C 1; review: 0 out-of-scope, 1 defect (1 records);"
        " human: 1 accept, 0 fix, 0 decline, 0 dismiss, 0 file; matched recommendation 1/1"
    )


def test_render_line_bracketed_parts() -> None:
    t = Tally(
        a=0,
        b=0,
        c=2,
        untiered=1,
        legacy=3,
        out_of_scope=1,
        defect=0,
        records=2,
        records_without_counts=1,
        human={**ZERO_HUMAN, "fix": 2},
        matched=0,
        matched_of=2,
    )
    assert render_line(t) == (
        "Triage: A 0, B 0, C 2, untiered 1, 3 legacy comments;"
        " review: 1 out-of-scope, 0 defect (2 records, 1 without counts);"
        " human: 0 accept, 2 fix, 0 decline, 0 dismiss, 0 file; matched recommendation 0/2"
    )


def test_cli_json(layer: trust_stubs.FakeItems, capsys: pytest.CaptureFixture[str]) -> None:
    set_issue(
        layer,
        by_agent(1, render([A], 1)),
        by_agent(2, render([C], 2)),
        by_agent(3, ruling("N0.2", "accept")),
    )
    code, out, _err = run(capsys, "tally", "--issue", "o/r#7", "--json")
    assert code == 0
    assert json.loads(out) == {
        "a": 1,
        "b": 0,
        "c": 1,
        "untiered": 0,
        "legacy": 0,
        "out_of_scope": 0,
        "defect": 0,
        "records": 0,
        "records_without_counts": 0,
        "human": {**ZERO_HUMAN, "accept": 1},
        "matched": 1,
        "matched_of": 1,
    }


# --- posting ------------------------------------------------------------------------

PENDING_LINE = (
    "Triage: A 0, B 0, C 1; review: 0 out-of-scope, 0 defect (0 records); human: 0 accept,"
    " 0 fix, 0 decline, 0 dismiss, 0 file; matched recommendation 0/0"
)


@pytest.mark.parametrize("flags", [[], ["--json"]])
def test_cli_post_posts_once(
    layer: trust_stubs.FakeItems,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    flags: list[str],
) -> None:
    set_issue(layer, by_agent(1, render([C], 1)))
    posted: list[str] = []

    def fake_post(endpoint: str, body: dict[str, object], *, timeout: float | None = None) -> Any:
        assert (endpoint, timeout) == ("repos/o/r/issues/7/comments", 30)
        posted.append(str(body["body"]))
        return {"id": 99}

    monkeypatch.setattr(github, "post_json_once", fake_post)
    code, out, err = run(capsys, "tally", "--issue", "o/r#7", "--post", *flags)
    assert code == 0
    assert posted == [PENDING_LINE]
    assert "posted the tally as comment 99" in err
    if flags:
        assert json.loads(out)["c"] == 1
    else:
        assert out == f"{PENDING_LINE}\n"


def test_tally_post_refused_outside_the_user_mode(
    layer: trust_stubs.FakeItems,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    set_issue(layer, by_agent(1, render([C], 1)))
    monkeypatch.setattr(identity_mode, "current_mode", lambda: IdentityMode.HUMAN)

    def boom(*_args: object, **_kwargs: object) -> Any:
        raise AssertionError("nothing may be posted")

    monkeypatch.setattr(github, "post_json_once", boom)
    code, out, err = run(capsys, "tally", "--issue", "o/r#7", "--post")
    assert code == 1
    assert "'human' mode" in err


def test_tally_post_refused_with_a_malformed_ruling_line(
    layer: trust_stubs.FakeItems,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    set_issue(layer, by_agent(1, render([C], 1)), by_agent(2, "Human ruling: N0.1 accept"))

    def boom(*_args: object, **_kwargs: object) -> Any:
        raise AssertionError("nothing may be posted")

    monkeypatch.setattr(github, "post_json_once", boom)
    code, out, err = run(capsys, "tally", "--issue", "o/r#7", "--post")
    assert code == 1
    assert "malformed ruling line" in err
    assert "not posted" in err


def _fail_post(
    layer: trust_stubs.FakeItems, monkeypatch: pytest.MonkeyPatch, *, reads_fail: bool
) -> list[str]:
    """Make the post fail with a 502; the re-reads after it fail too when *reads_fail*."""
    posted: list[str] = []
    state = {"posted": False}

    def fail(_endpoint: str, body: dict[str, object], **_kwargs: object) -> Any:
        posted.append(str(body["body"]))
        state["posted"] = True
        raise github.GitHubAPIError(1, ("gh",), None, "HTTP 502")

    def graphql(query: str, **variables: Any) -> Any:
        if reads_fail and state["posted"]:
            raise github.GitHubAPIError(1, ("gh",), None, "HTTP 502")
        return layer(query, **variables)

    monkeypatch.setattr(github, "post_json_once", fail)
    monkeypatch.setattr(github, "graphql", graphql)
    monkeypatch.setattr("vergil_tooling.lib.rulings.post.time.sleep", lambda _s: None)
    return posted


def test_post_tally_not_landed_is_refused(
    layer: trust_stubs.FakeItems, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_issue(layer)
    posted = _fail_post(layer, monkeypatch, reads_fail=False)
    with pytest.raises(RulingError, match="did not land") as caught:
        post_tally(
            "o/r", 7, PENDING_LINE, author="human-vergil-user", before=frozenset(), authors=AUTHORS
        )
    assert "Re-running the post is safe" in str(caught.value)
    assert len(posted) == 1


def test_post_tally_outcome_unknown_says_not_to_re_run(
    layer: trust_stubs.FakeItems, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_issue(layer)
    posted = _fail_post(layer, monkeypatch, reads_fail=True)
    with pytest.raises(RulingError, match="could not tell whether the comment landed") as caught:
        post_tally(
            "o/r", 7, PENDING_LINE, author="human-vergil-user", before=frozenset(), authors=AUTHORS
        )
    assert "Do not re-run the post to settle it" in str(caught.value)
    assert len(posted) == 1
