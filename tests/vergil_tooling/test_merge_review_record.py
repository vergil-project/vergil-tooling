"""Tests for the merge-review record (``lib.merge_review.record``, ``vrg-merge-review-close``)."""

from __future__ import annotations

import contextlib
import hashlib
import json
import subprocess
from typing import TYPE_CHECKING, Any

import pytest

from tests.vergil_tooling import trust_stubs
from vergil_tooling.bin import vrg_merge_review_close
from vergil_tooling.lib import github, identity_mode, machine_record, trust
from vergil_tooling.lib.change_fingerprint import change_fingerprint, commit_fingerprint
from vergil_tooling.lib.identity_mode import IdentityMode
from vergil_tooling.lib.merge_review import record as record_module
from vergil_tooling.lib.merge_review import state
from vergil_tooling.lib.merge_review.record import (
    COUNTS_KIND,
    NOT_ELIGIBLE_REASONS,
    RECORD_PREFIX,
    Record,
    RecordError,
    accepted_risk,
    batch_member_change,
    branch_as_reviewed,
    check_outcome,
    closing_body,
    counts_line,
    covered_change,
    parse_record,
    records,
    render_record,
    run_counts,
)
from vergil_tooling.lib.pr_workflow import batch_marker
from vergil_tooling.lib.trusted_authors import TrustedAuthors

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path

HEAD = "a" * 40
LINE = f"Merge review record: head={HEAD} fingerprint={'b' * 64} outcome=eligible"
FP = "b" * 64
AUTHORS = TrustedAuthors(human=("human",), agents=("human-vergil-user",))
AGENT: dict[str, str] = {"__typename": "Bot", "login": "human-vergil-user"}
IMPOSTOR: dict[str, str] = {"__typename": "User", "login": "human-vergil-user"}
KEY = ("o/r", 7)

ELIGIBLE = "Merge review: done: eligible; accepted-risk 0"
ITEMS = "\n- R1: fixed\n- R2: kept by ruling\n"


def _closing(outcome: str = "eligible", head: str = HEAD, fp: str = FP) -> str:
    return (
        f"Merge review: done: {outcome}; accepted-risk 0\n"
        f"{render_record(head, fp, outcome)}\n{ITEMS}"
    )


# --- render and parse --------------------------------------------------------


@pytest.mark.parametrize(
    "outcome", ["eligible", *(f"not-eligible ({reason})" for reason in NOT_ELIGIBLE_REASONS)]
)
def test_record_round_trip(outcome: str) -> None:
    line = render_record(HEAD, FP, outcome)
    assert line == f"{RECORD_PREFIX} head={HEAD} fingerprint={FP} outcome={outcome}"
    assert parse_record(_closing(outcome)) == Record(HEAD, FP, outcome)
    with_branch = (
        f"Merge review: done: {outcome}; accepted-risk 2\nBranch as reviewed: no\n{line}\n{ITEMS}"
    )
    assert parse_record(with_branch) == Record(HEAD, FP, outcome)


@pytest.mark.parametrize(
    "outcome",
    [
        "stopped",
        "stopped: request 41",
        "waiting",
        "waiting: non-review items",
        "fatal",
        "error",
        "not-eligible",
        "not-eligible (because)",
        "not-eligible (human-ruling) ",
        "Eligible",
        "",
    ],
)
def test_incomplete_outcome_is_refused(outcome: str) -> None:
    with pytest.raises(RecordError, match="has no record"):
        check_outcome(outcome)
    with pytest.raises(RecordError):
        render_record(HEAD, FP, outcome)


@pytest.mark.parametrize(
    ("head", "fp"),
    [("a" * 39, FP), ("A" * 40, FP), (HEAD, "b" * 63), (HEAD, "B" * 64), ("HEAD", FP)],
)
def test_render_refuses_a_bad_head_or_fingerprint(head: str, fp: str) -> None:
    with pytest.raises(RecordError):
        render_record(head, fp, "eligible")


@pytest.mark.parametrize(
    "body",
    [
        # Not a closing comment: a step comment quoting a record in the reviewer's reply.
        f"Merge review: review: pass; defect 0\n\nRequest: x\n{LINE}",
        # The record line out of its place.
        f"{ELIGIBLE}\n\n- R1: fixed\n{render_record(HEAD, FP, 'eligible')}",
        # An outcome other than the eligibility line's.
        f"{ELIGIBLE}\n{render_record(HEAD, FP, 'not-eligible (human-ruling)')}",
        # Two record lines.
        f"{_closing()}{render_record(HEAD, FP, 'eligible')}\n",
        # A malformed record line.
        f"{ELIGIBLE}\n{RECORD_PREFIX} head={HEAD} fingerprint={FP}",
        f"{ELIGIBLE}\n{RECORD_PREFIX} head={HEAD} fingerprint={FP} outcome=eligible extra",
        # No record at all.
        f"{ELIGIBLE}\n{ITEMS}",
        ELIGIBLE,
        "",
    ],
)
def test_parse_record_refuses_a_record_out_of_place(body: str) -> None:
    assert parse_record(body) is None


# --- closing_body --------------------------------------------------------------


def test_closing_body_keeps_every_line_and_places_the_record() -> None:
    line = render_record(HEAD, FP, "eligible")
    assert closing_body(f"{ELIGIBLE}\n{ITEMS}", "eligible", line, None) == (
        f"{ELIGIBLE}\n{line}\n{ITEMS}"
    )


def test_closing_body_writes_the_branch_line_from_the_run_below_the_eligibility_line() -> None:
    outcome = "not-eligible (human-ruling)"
    top = f"Merge review: done: {outcome}; accepted-risk 0"
    line = render_record(HEAD, FP, outcome)
    assert closing_body(f"{top}\n{ITEMS}", outcome, line, "yes") == (
        f"{top}\nBranch as reviewed: yes\n{line}\n{ITEMS}"
    )
    assert closing_body(f"{top}\n{ITEMS}", outcome, line, "no") == (
        f"{top}\nBranch as reviewed: no\n{line}\n{ITEMS}"
    )


def test_closing_body_keeps_a_body_branch_line_that_matches_the_run() -> None:
    outcome = "not-eligible (human-ruling)"
    top = f"Merge review: done: {outcome}; accepted-risk 0\nBranch as reviewed: yes"
    line = render_record(HEAD, FP, outcome)
    assert closing_body(f"{top}\n{ITEMS}", outcome, line, "yes") == f"{top}\n{line}\n{ITEMS}"


@pytest.mark.parametrize(
    ("body", "branch", "match"),
    [
        # The body says yes where the run's files say no: the computed value decides.
        (f"{ELIGIBLE}\nBranch as reviewed: yes\n{ITEMS}", "no", "disagrees"),
        (f"{ELIGIBLE}\nBranch as reviewed: no\n{ITEMS}", "yes", "disagrees"),
        # A branch line on a run that is not a fix to an open PR.
        (f"{ELIGIBLE}\nBranch as reviewed: no\n{ITEMS}", None, "drop the line"),
    ],
)
def test_closing_body_refuses_a_branch_line_the_run_does_not_give(
    body: str, branch: str | None, match: str
) -> None:
    with pytest.raises(RecordError, match=match):
        closing_body(body, "eligible", render_record(HEAD, FP, "eligible"), branch)


@pytest.mark.parametrize(
    ("body", "match"),
    [
        (f"- R1: fixed\n{ELIGIBLE}\n", "first line must be the eligibility line"),
        ("Merge review: done: eligible\n", "first line must be the eligibility line"),
        (
            "Merge review: done: not-eligible (check-failed); accepted-risk 0\n",
            "not --outcome 'eligible'",
        ),
        (f"{ELIGIBLE}\n\n{RECORD_PREFIX} head=x\n", "already has a line"),
        (f"{ELIGIBLE}\n" + "x" * 70000, "over 65536 bytes"),
    ],
)
def test_closing_body_refuses(body: str, match: str) -> None:
    with pytest.raises(RecordError, match=match):
        closing_body(body, "eligible", render_record(HEAD, FP, "eligible"), None)


@pytest.mark.parametrize(
    ("body", "risk"),
    [(ELIGIBLE, 0), ("Merge review: done: not-eligible (human-ruling); accepted-risk 12\n", 12)],
)
def test_accepted_risk_reads_the_eligibility_line(body: str, risk: int) -> None:
    assert accepted_risk(body) == risk


def test_accepted_risk_refuses_a_body_without_an_eligibility_line() -> None:
    with pytest.raises(RecordError, match="first line must be the eligibility line"):
        accepted_risk("Merge review: done: eligible\n")


# --- records -------------------------------------------------------------------


@pytest.fixture
def items(monkeypatch: pytest.MonkeyPatch) -> trust_stubs.FakeItems:
    fake = trust_stubs.FakeItems(strict=True)
    monkeypatch.setattr(github, "graphql", fake)
    return fake


def test_records_ignore_non_agent_authors(items: trust_stubs.FakeItems) -> None:
    body = _closing()
    items.items[KEY] = trust_stubs.item(
        nodes=[
            trust_stubs.comment(1, body, trust_stubs.HUMAN),
            trust_stubs.comment(2, body, trust_stubs.OUTSIDER),
            trust_stubs.comment(3, body, IMPOSTOR),
            trust_stubs.comment(4, body, {"__typename": "Bot", "login": "o-automation"}),
            trust_stubs.comment(5, body, AGENT, editor=AGENT),
            trust_stubs.comment(6, body, AGENT, editor=trust_stubs.HUMAN),
            trust_stubs.comment(7, f"{ELIGIBLE}\n{ITEMS}", AGENT),
            trust_stubs.comment(8, body, AGENT),
        ]
    )
    assert records("o/r#7", authors=AUTHORS) == [
        Record(
            HEAD,
            FP,
            "eligible",
            comment_id=8,
            author="human-vergil-user",
            at=trust_stubs.CREATED,
        )
    ]


def test_records_carry_the_comment_time_and_the_record_line_is_unchanged(
    items: trust_stubs.FakeItems,
) -> None:
    body = _closing()
    posted = "2026-11-03T08:15:00Z"
    items.items[KEY] = trust_stubs.item(nodes=[trust_stubs.comment(8, body, AGENT, created=posted)])
    found = records("o/r#7", authors=AUTHORS)
    assert found == [
        Record(HEAD, FP, "eligible", comment_id=8, author="human-vergil-user", at=posted)
    ]
    assert found[0].at == posted
    # The stored line is the same one a record written before the time field carried.
    assert parse_record(body) == Record(HEAD, FP, "eligible")
    assert render_record(HEAD, FP, "eligible") in body


def test_records_read_the_human_and_agent_streams_and_keep_only_agent_records(
    items: trust_stubs.FakeItems, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[frozenset[trust.Role]] = []
    real = trust.read_comment_stream

    def spy(repo: str, number: int, **kwargs: Any) -> trust.CommentStream:
        seen.append(kwargs["roles"])
        return real(repo, number, **kwargs)

    monkeypatch.setattr(trust, "read_comment_stream", spy)
    items.items[KEY] = trust_stubs.item(
        nodes=[
            trust_stubs.comment(1, _closing(), trust_stubs.HUMAN),
            trust_stubs.comment(2, _closing(), AGENT),
        ]
    )
    assert [r.comment_id for r in records("o/r#7", authors=AUTHORS)] == [2]
    assert seen == [frozenset({trust.Role.HUMAN, trust.Role.AGENTS})]


def test_records_accept_a_human_scope_change_as_vrg_issue_read_does(
    items: trust_stubs.FakeItems, capsys: pytest.CaptureFixture[str]
) -> None:
    """#5387: submit's record read takes the human's scope change, as vrg-issue-read does.

    The read covers the human and agent roles, so the human's ``Scope change``
    comment is read, not reported as ``not-accepted``; only the agent's
    comment can be a record.
    """
    scope = "Scope change\n\nAlso cover the release path."
    items.items[KEY] = trust_stubs.item(
        nodes=[
            trust_stubs.comment(1, scope, trust_stubs.HUMAN),
            trust_stubs.comment(2, _closing(), AGENT),
        ]
    )
    assert records("o/r#7", authors=AUTHORS) == [
        Record(
            HEAD,
            FP,
            "eligible",
            comment_id=2,
            author="human-vergil-user",
            at=trust_stubs.CREATED,
        )
    ]
    err = capsys.readouterr().err
    assert "not-accepted" not in err
    assert "ignored content" not in err
    content = trust.read_issue("o/r", 7, roles=trust.ALL_ROLES, authors=AUTHORS)
    assert [(c.id, c.role, c.body) for c in content.comments] == [
        ("1", trust.Role.HUMAN, scope),
        ("2", trust.Role.AGENTS, _closing()),
    ]
    assert content.skipped == ()


@pytest.mark.parametrize("answer", [{}, {"repository": None}])
def test_records_read_failure_raises(items: trust_stubs.FakeItems, answer: dict[str, Any]) -> None:
    items.items[KEY] = answer
    with pytest.raises(trust.TrustReadError):
        records("o/r#7", authors=AUTHORS)


def test_records_gh_failure_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(_query: str, **_variables: Any) -> Any:
        raise github.GitHubAPIError(1, ("gh", "api"), None, "HTTP 502")

    monkeypatch.setattr(github, "graphql", boom)
    with pytest.raises(trust.TrustReadError, match="HTTP 502"):
        records("o/r#7", authors=AUTHORS)


# --- vrg-merge-review-close ----------------------------------------------------


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-c", "commit.gpgsign=false", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def _commit(repo: Path, path: str, text: str, message: str) -> str:
    (repo / path).write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A clone of o/r on ``feature``, with ``origin/develop`` at its one base commit."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for var in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{var}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{var}_EMAIL", "test@example.com")
    path = tmp_path / "repo"
    path.mkdir()
    _git(path, "init", "-q", "-b", "develop")
    (path / ".gitignore").write_text("build/\nbody.md\n")
    base = _commit(path, "a.txt", "one\ntwo\nthree\n", "base")
    _git(path, "update-ref", "refs/remotes/origin/develop", base)
    _git(path, "remote", "add", "origin", "https://github.com/o/r.git")
    _git(path, "checkout", "-q", "-b", "feature")
    monkeypatch.chdir(path)
    return path


class Poster:
    def __init__(self) -> None:
        self.posted: list[tuple[str, str]] = []

    def __call__(self, path: str, payload: dict[str, Any], *, timeout: int) -> dict[str, Any]:
        del timeout
        self.posted.append((path, payload["body"]))
        return {"id": 100}


@pytest.fixture
def poster(items: trust_stubs.FakeItems, monkeypatch: pytest.MonkeyPatch) -> Poster:
    items.items.setdefault(KEY, trust_stubs.item())
    fake = Poster()
    monkeypatch.setattr(github, "post_json_once", fake)
    monkeypatch.setattr(vrg_merge_review_close, "load_trusted_authors", lambda: AUTHORS)
    monkeypatch.setattr(identity_mode, "current_mode", lambda: IdentityMode.USER)

    @contextlib.contextmanager
    def no_org(_org: str | None) -> Generator[None]:
        yield

    monkeypatch.setattr(github, "target_org", no_org)
    return fake


def _close(repo: Path, body: str, outcome: str = "eligible", issue: str = "o/r#7") -> int:
    (repo / "body.md").write_text(body)
    return vrg_merge_review_close.main(
        ["--issue", issue, "--outcome", outcome, "--body-file", str(repo / "body.md")]
    )


def _posted_record(poster: Poster) -> Record:
    assert len(poster.posted) == 1
    path, body = poster.posted[0]
    assert path == "repos/o/r/issues/7/comments"
    found = parse_record(body)
    assert found is not None
    return found


@pytest.mark.parametrize("flag", ["--fingerprint", "--head"])
def test_close_computes_fingerprint_not_caller(
    repo: Path, poster: Poster, flag: str, capsys: pytest.CaptureFixture[str]
) -> None:
    head = _commit(repo, "a.txt", "one\nTWO\nthree\n", "the change")
    with pytest.raises(SystemExit) as exc:
        vrg_merge_review_close.main(
            ["--issue", "o/r#7", "--outcome", "eligible", "--body-file", "b", flag, FP]
        )
    assert exc.value.code == 2
    assert poster.posted == []
    capsys.readouterr()

    assert _close(repo, f"{ELIGIBLE}\n{ITEMS}") == 0
    assert capsys.readouterr().out == "100\n"
    recorded = _posted_record(poster)
    assert recorded == Record(
        head, change_fingerprint(repo, "origin/develop", head), "eligible", kinds={}
    )
    assert poster.posted[0][1] == (
        f"{ELIGIBLE}\n{render_record(head, recorded.fingerprint, 'eligible')}\n"
        f"\n- R1: fixed\n- R2: kept by ruling\n{NULL_LINE}"
    )


def test_close_record_survives_a_clean_rebase(repo: Path, poster: Poster) -> None:
    _commit(repo, "a.txt", "one\nTWO\nthree\n", "the change")
    assert _close(repo, f"{ELIGIBLE}\n{ITEMS}") == 0
    recorded = _posted_record(poster).fingerprint
    _git(repo, "checkout", "-q", "develop")
    _commit(repo, "b.txt", "elsewhere\n", "develop moves")
    _git(repo, "update-ref", "refs/remotes/origin/develop", "HEAD")
    _git(repo, "checkout", "-q", "feature")
    _git(repo, "rebase", "-q", "origin/develop")
    assert change_fingerprint(repo, "origin/develop", "HEAD") == recorded


RULED = "not-eligible (human-ruling)"
RULED_TOP = f"Merge review: done: {RULED}; accepted-risk 0"


def _run(repo: Path, head: str, *, open_pr: bool = True) -> Path:
    """Task #7's merge-review dir in *repo*: a run that stopped for a human ruling at *head*.

    Its ruling items are all Decide items, its screen names no security item,
    and it ran no fix step. With *open_pr* it is a fix to an open PR.
    """
    run = state.ensure_private_dir(repo, 7)
    (run / "stop-reason.txt").write_text("human-ruling\n")
    (run / "request-review.json").write_text(json.dumps({"head_sha": head}))
    (run / "screen-review.json").write_text(
        json.dumps({"request_id": "1", "security_ids": [], "withhold": False})
    )
    (run / "ruling-review.json").write_text(
        json.dumps([{"id": "R1", "security": False}, {"id": "R2", "security": False}])
    )
    if open_pr:
        (run / "open-pr.json").write_text(json.dumps({"pr": "https://github.com/o/r/pull/9"}))
    return run


def test_close_writes_the_branch_line_the_run_gives(repo: Path, poster: Poster) -> None:
    head = _commit(repo, "a.txt", "one\nTWO\nthree\n", "the change")
    _run(repo, head)
    assert _close(repo, f"{RULED_TOP}\n{ITEMS}", RULED) == 0
    body = poster.posted[0][1]
    lines = body.split("\n")
    assert lines[:2] == [RULED_TOP, "Branch as reviewed: yes"]
    assert lines[2].startswith(RECORD_PREFIX)
    assert _posted_record(poster).head == head


def test_close_writes_no_for_a_run_that_ran_a_fix_step(repo: Path, poster: Poster) -> None:
    head = _commit(repo, "a.txt", "one\nTWO\nthree\n", "the change")
    (_run(repo, head) / "request-check.json").write_text("{}")
    assert _close(repo, f"{RULED_TOP}\n{ITEMS}", RULED) == 0
    assert poster.posted[0][1].split("\n")[1] == "Branch as reviewed: no"


def test_close_refuses_a_body_line_the_run_contradicts(
    repo: Path, poster: Poster, capsys: pytest.CaptureFixture[str]
) -> None:
    head = _commit(repo, "a.txt", "one\nTWO\nthree\n", "the change")
    (_run(repo, head) / "request-check.json").write_text("{}")
    assert _close(repo, f"{RULED_TOP}\nBranch as reviewed: yes\n{ITEMS}", RULED) == 1
    assert "disagrees with the run's files" in capsys.readouterr().err
    assert poster.posted == []


def test_close_writes_no_branch_line_outside_an_open_pr(repo: Path, poster: Poster) -> None:
    head = _commit(repo, "a.txt", "one\nTWO\nthree\n", "the change")
    _run(repo, head, open_pr=False)
    assert _close(repo, f"{RULED_TOP}\n{ITEMS}", RULED) == 0
    lines = poster.posted[0][1].split("\n")
    assert lines[0] == RULED_TOP
    assert lines[1].startswith(RECORD_PREFIX)


def test_close_refuses_a_branch_line_outside_an_open_pr(
    repo: Path, poster: Poster, capsys: pytest.CaptureFixture[str]
) -> None:
    head = _commit(repo, "a.txt", "one\nTWO\nthree\n", "the change")
    _run(repo, head, open_pr=False)
    assert _close(repo, f"{RULED_TOP}\nBranch as reviewed: yes\n{ITEMS}", RULED) == 1
    assert "drop the line" in capsys.readouterr().err
    assert poster.posted == []


def test_close_names_an_unreadable_state_file_and_writes_no(
    repo: Path, poster: Poster, capsys: pytest.CaptureFixture[str]
) -> None:
    head = _commit(repo, "a.txt", "one\nTWO\nthree\n", "the change")
    (_run(repo, head) / "request-review.json").write_text("[")
    assert _close(repo, f"{RULED_TOP}\n{ITEMS}", RULED) == 0
    assert "request-review.json cannot be read" in capsys.readouterr().err
    assert poster.posted[0][1].split("\n")[1] == "Branch as reviewed: no"


def test_branch_as_reviewed_is_yes_when_every_fact_holds(repo: Path) -> None:
    _run(repo, HEAD)
    assert branch_as_reviewed(repo, 7, HEAD, 0).value == "yes"


def test_branch_as_reviewed_has_no_line_without_an_open_pr(repo: Path) -> None:
    _run(repo, HEAD, open_pr=False)
    assert branch_as_reviewed(repo, 7, HEAD, 0).value is None


def test_branch_as_reviewed_has_no_line_without_a_run(repo: Path) -> None:
    assert branch_as_reviewed(repo, 7, HEAD, 0).value is None


@pytest.mark.parametrize(
    ("name", "text"),
    [
        pytest.param("stop-reason.txt", "too-many-blockers\n", id="other-stop"),
        pytest.param("stop-reason.txt", None, id="no-stop-reason"),
        pytest.param("ruling-review.json", json.dumps([{"id": "D1"}]), id="d1-stop"),
        pytest.param("ruling-review.json", json.dumps([{"id": "M1"}]), id="m1-stop"),
        pytest.param("ruling-review.json", "{}", id="ruling-not-a-list"),
        pytest.param("ruling-review.json", "[1]", id="ruling-item-not-an-object"),
        pytest.param("request-check.json", "{}", id="fix-step"),
        pytest.param("request-check-2.json", "{}", id="later-fix-step"),
        pytest.param("request-review.json", json.dumps({"head_sha": "c" * 40}), id="head-moved"),
        pytest.param("request-review.json", None, id="no-review-request"),
        pytest.param("screen-review.json", json.dumps({"security_ids": ["R3"]}), id="security"),
        pytest.param("screen-review.json", None, id="no-screen"),
        pytest.param("screen-review.json", "[]", id="screen-not-an-object"),
    ],
)
def test_branch_as_reviewed_is_no_when_a_fact_is_not_met(
    repo: Path, name: str, text: str | None
) -> None:
    run = _run(repo, HEAD)
    if text is None:
        (run / name).unlink()
    else:
        (run / name).write_text(text)
    assert branch_as_reviewed(repo, 7, HEAD, 0).value == "no"


def test_branch_as_reviewed_is_no_with_an_accepted_risk(repo: Path) -> None:
    _run(repo, HEAD)
    assert branch_as_reviewed(repo, 7, HEAD, 1).value == "no"


@pytest.mark.parametrize(
    ("name", "data"),
    [
        pytest.param("stop-reason.txt", b"\xff", id="stop-reason-not-utf8"),
        pytest.param("request-review.json", b"[", id="review-not-json"),
        pytest.param("screen-review.json", None, id="screen-is-a-directory"),
    ],
)
def test_branch_as_reviewed_names_an_unreadable_file(
    repo: Path, name: str, data: bytes | None
) -> None:
    run = _run(repo, HEAD)
    (run / name).unlink()
    if data is None:
        (run / name).mkdir()
    else:
        (run / name).write_bytes(data)
    found = branch_as_reviewed(repo, 7, HEAD, 0)
    assert (found.value, found.unreadable) == ("no", (name,))


def test_branch_as_reviewed_refuses_a_run_dir_that_fails_its_checks(
    repo: Path, tmp_path: Path
) -> None:
    (repo / "build").symlink_to(tmp_path)
    with pytest.raises(RecordError, match="not a real directory"):
        branch_as_reviewed(repo, 7, HEAD, 0)


@pytest.mark.parametrize("outcome", ["stopped", "waiting", "fatal", "error"])
def test_close_refuses_an_incomplete_outcome(
    repo: Path, poster: Poster, outcome: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit(repo, "a.txt", "one\nTWO\nthree\n", "the change")
    assert _close(repo, f"Merge review: done: {outcome}; accepted-risk 0\n", outcome) == 1
    assert "has no record" in capsys.readouterr().err
    assert poster.posted == []


def test_close_refuses_a_dirty_worktree(
    repo: Path, poster: Poster, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit(repo, "a.txt", "one\nTWO\nthree\n", "the change")
    (repo / "a.txt").write_text("uncommitted\n")
    assert _close(repo, f"{ELIGIBLE}\n{ITEMS}") == 1
    assert "not clean" in capsys.readouterr().err
    assert poster.posted == []


def test_close_refuses_an_empty_change(
    repo: Path, poster: Poster, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _close(repo, f"{ELIGIBLE}\n{ITEMS}") == 1
    assert "empty" in capsys.readouterr().err
    assert poster.posted == []


def test_close_refuses_another_repos_issue(
    repo: Path, poster: Poster, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit(repo, "a.txt", "one\nTWO\nthree\n", "the change")
    assert _close(repo, f"{ELIGIBLE}\n{ITEMS}", issue="o/other#7") == 1
    assert "o/other" in capsys.readouterr().err
    assert poster.posted == []


def test_close_refuses_outside_user_mode(
    repo: Path, poster: Poster, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit(repo, "a.txt", "one\nTWO\nthree\n", "the change")
    monkeypatch.setattr(identity_mode, "current_mode", lambda: IdentityMode.AUDIT)
    assert _close(repo, f"{ELIGIBLE}\n{ITEMS}") == 1
    assert "'user' identity mode" in capsys.readouterr().err
    assert poster.posted == []


def test_close_rerun_posts_nothing(
    repo: Path,
    poster: Poster,
    items: trust_stubs.FakeItems,
    capsys: pytest.CaptureFixture[str],
) -> None:
    head = _commit(repo, "a.txt", "one\nTWO\nthree\n", "the change")
    fp = change_fingerprint(repo, "origin/develop", head)
    items.items[KEY] = trust_stubs.item(
        nodes=[
            trust_stubs.comment(
                55,
                f"{ELIGIBLE}\n{render_record(head, fp, 'eligible')}\n"
                f"\n- R1: fixed\n- R2: kept by ruling\n{NULL_LINE}",
                AGENT,
            )
        ]
    )
    assert _close(repo, f"{ELIGIBLE}\n{ITEMS}") == 0
    captured = capsys.readouterr()
    assert captured.out == "55\n"
    assert "already posted" in captured.err
    assert poster.posted == []


def test_close_read_failure_posts_nothing(
    repo: Path,
    poster: Poster,
    items: trust_stubs.FakeItems,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _commit(repo, "a.txt", "one\nTWO\nthree\n", "the change")
    items.items[KEY] = {}
    assert _close(repo, f"{ELIGIBLE}\n{ITEMS}") == 1
    assert capsys.readouterr().err.startswith("vrg-merge-review-close: ")
    assert poster.posted == []


# --- a batch member ------------------------------------------------------------


def _batch(repo: Path) -> str:
    base = _git(repo, "rev-parse", "HEAD")
    batch_marker.write_markers(repo, ["#6", "#7"], base_sha=base)
    _commit(repo, "a.txt", "ONE\ntwo\nthree\n", "the first issue (#6)")
    return base


def test_close_batch_member_records_its_own_commit(repo: Path, poster: Poster) -> None:
    _batch(repo)
    previous = _git(repo, "rev-parse", "HEAD")
    _commit(repo, "c.txt", "seven\n", "the second issue (#7)")
    head = _commit(repo, "c.txt", "seven, fixed\n", "fixup! the second issue (#7)")
    assert _close(repo, f"{ELIGIBLE}\n{ITEMS}") == 0
    found = _posted_record(poster)
    assert found.head == head
    assert found.fingerprint == change_fingerprint(repo, previous, head)
    assert found.fingerprint != change_fingerprint(repo, "origin/develop", head)
    # Folded, the issue's one commit has the recorded fingerprint.
    _git(repo, "-c", "sequence.editor=true", "rebase", "-q", "-i", "--autosquash", previous)
    assert _git(repo, "log", "--format=%s", f"{previous}..HEAD") == "the second issue (#7)"
    assert commit_fingerprint(repo, "HEAD") == found.fingerprint


def test_close_first_batch_member_uses_the_base(
    repo: Path, poster: Poster, items: trust_stubs.FakeItems
) -> None:
    items.items[("o/r", 6)] = trust_stubs.item()
    base = _batch(repo)
    head = _git(repo, "rev-parse", "HEAD")
    assert _close(repo, f"{ELIGIBLE}\n{ITEMS}", issue="o/r#6") == 0
    _path, body = poster.posted[0]
    found = parse_record(body)
    assert found is not None
    assert found.fingerprint == commit_fingerprint(repo, head)
    assert found.fingerprint == change_fingerprint(repo, base, head)


@pytest.mark.parametrize(
    ("subjects", "match"),
    [
        # The member has no commit of its own, only a later issue's.
        (["the third issue (#9)"], "holds 0"),
        # Only a fixup of the member's commit, with no commit of its own.
        (["fixup! the second issue (#7)"], "holds 0"),
        # Two commits of the member's own.
        (["the second issue (#7)", "the second again (#7)"], "holds 2"),
        # A fixup of the member's commit after another commit: it must be folded first.
        (
            ["the second issue (#7)", "a stray commit", "fixup! the second issue (#7)"],
            "fold it into its commit first",
        ),
    ],
)
def test_close_batch_refuses_a_member_with_no_single_commit(
    repo: Path,
    poster: Poster,
    capsys: pytest.CaptureFixture[str],
    subjects: list[str],
    match: str,
) -> None:
    _batch(repo)
    for n, subject in enumerate(subjects):
        _commit(repo, f"f{n}.txt", f"{n}\n", subject)
    assert _close(repo, f"{ELIGIBLE}\n{ITEMS}") == 1
    assert match in capsys.readouterr().err
    assert poster.posted == []


def test_close_batch_member_needs_no_previous_issues_commit(
    repo: Path, poster: Poster, items: trust_stubs.FakeItems
) -> None:
    items.items[("o/r", 7)] = trust_stubs.item()
    base = _git(repo, "rev-parse", "HEAD")
    batch_marker.write_markers(repo, ["#6", "#7"], base_sha=base)
    head = _commit(repo, "c.txt", "seven\n", "the second issue (#7)")
    assert _close(repo, f"{ELIGIBLE}\n{ITEMS}") == 0
    found = _posted_record(poster)
    assert found == Record(head, commit_fingerprint(repo, head), "eligible", kinds={})


def test_close_batch_member_records_a_middle_commit_with_later_commits(
    repo: Path, poster: Poster, items: trust_stubs.FakeItems
) -> None:
    for number in (6, 7, 8):
        items.items[("o/r", number)] = trust_stubs.item()
    batch_marker.write_markers(repo, ["#6", "#7", "#8"], base_sha=_git(repo, "rev-parse", "HEAD"))
    _commit(repo, "a.txt", "ONE\ntwo\nthree\n", "the first issue (#6)")
    _commit(repo, "c.txt", "seven\n", "the second issue (#7)")
    middle = _git(repo, "rev-parse", "HEAD")
    _commit(repo, "d.txt", "eight\n", "the third issue (#8)")
    assert _close(repo, f"{ELIGIBLE}\n{ITEMS}", issue="o/r#7") == 0
    found = _posted_record(poster)
    assert found == Record(middle, commit_fingerprint(repo, middle), "eligible", kinds={})


def test_close_batch_member_excludes_later_commits(
    repo: Path, poster: Poster, items: trust_stubs.FakeItems
) -> None:
    items.items[("o/r", 6)] = trust_stubs.item()
    batch_marker.write_markers(repo, ["#6", "#7"], base_sha=_git(repo, "rev-parse", "HEAD"))
    first = _commit(repo, "a.txt", "ONE\ntwo\nthree\n", "the first issue (#6)")
    _commit(repo, "c.txt", "seven\n", "the second issue (#7)")
    _commit(repo, "c.txt", "seven, fixed\n", "fixup! the second issue (#7)")
    assert _close(repo, f"{ELIGIBLE}\n{ITEMS}", issue="o/r#6") == 0
    path, body = poster.posted[0]
    assert path == "repos/o/r/issues/6/comments"
    found = parse_record(body)
    assert found == Record(first, commit_fingerprint(repo, first), "eligible", kinds={})
    assert found.fingerprint != change_fingerprint(repo, "origin/develop", "HEAD")


def test_close_batch_member_folds_a_middle_members_fixups(
    repo: Path, poster: Poster, items: trust_stubs.FakeItems
) -> None:
    for number in (6, 7, 8):
        items.items[("o/r", number)] = trust_stubs.item()
    batch_marker.write_markers(repo, ["#6", "#7", "#8"], base_sha=_git(repo, "rev-parse", "HEAD"))
    _commit(repo, "a.txt", "ONE\ntwo\nthree\n", "the first issue (#6)")
    previous = _git(repo, "rev-parse", "HEAD")
    _commit(repo, "c.txt", "seven\n", "the second issue (#7)")
    head = _commit(repo, "c.txt", "seven, fixed\n", "fixup! the second issue (#7)")
    _commit(repo, "d.txt", "eight\n", "the third issue (#8)")
    assert _close(repo, f"{ELIGIBLE}\n{ITEMS}", issue="o/r#7") == 0
    found = _posted_record(poster)
    assert found.head == head
    assert found.fingerprint == change_fingerprint(repo, previous, head)


def test_batch_member_change_ignores_the_marker_base(repo: Path) -> None:
    _batch(repo)
    marker = batch_marker.Marker(issues=["#6", "#7"], base_sha="0" * 40)
    _commit(repo, "c.txt", "seven\n", "the second issue (#7)")
    head = _git(repo, "rev-parse", "HEAD")
    covered = batch_member_change(repo, marker, "#7", head)
    assert covered.head == head
    assert covered.fingerprint == commit_fingerprint(repo, head)


def test_batch_member_change_refuses_an_issue_not_in_the_batch(repo: Path) -> None:
    _batch(repo)
    marker = batch_marker.Marker(issues=["#6", "#7"], base_sha=_git(repo, "rev-parse", "HEAD"))
    with pytest.raises(RecordError, match="#9 is not in the batch"):
        batch_member_change(repo, marker, "#9", _git(repo, "rev-parse", "HEAD"))


def test_close_batch_refuses_a_merge_commit(
    repo: Path, poster: Poster, capsys: pytest.CaptureFixture[str]
) -> None:
    _batch(repo)
    _git(repo, "checkout", "-q", "-b", "side", "HEAD~1")
    _commit(repo, "side.txt", "side\n", "a side line")
    _git(repo, "checkout", "-q", "feature")
    _git(repo, "merge", "-q", "--no-edit", "--no-ff", "side")
    assert _close(repo, f"{ELIGIBLE}\n{ITEMS}") == 1
    assert "is a merge commit" in capsys.readouterr().err
    assert poster.posted == []


def test_close_refuses_an_unreadable_batch_marker(
    repo: Path, poster: Poster, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit(repo, "a.txt", "one\nTWO\nthree\n", "the change")
    batch_marker.write_markers(repo, ["#6", "#7"], base_sha=_git(repo, "rev-parse", "HEAD"))
    batch_marker.marker_path(repo, "#7").write_text("not json")
    assert _close(repo, f"{ELIGIBLE}\n{ITEMS}") == 1
    assert "not valid JSON" in capsys.readouterr().err
    assert poster.posted == []


def test_batch_member_change_refuses_an_unreadable_range(repo: Path) -> None:
    marker = batch_marker.Marker(issues=["#6", "#7"], base_sha="0" * 40)
    with pytest.raises(RecordError, match="cannot read the commits"):
        batch_member_change(repo, marker, "#7", "0" * 40)


def test_parent_of_an_unknown_commit_refuses(repo: Path) -> None:
    with pytest.raises(RecordError, match="cannot read the parent"):
        record_module._parent(repo, "0" * 40)


def test_batch_member_change_refuses_unparsable_git_output(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(record_module.git, "read_output", lambda *_args: "garbage")
    marker = batch_marker.Marker(issues=["#6", "#7"], base_sha="0" * 40)
    with pytest.raises(RecordError, match="cannot parse the git rev-list line"):
        batch_member_change(repo, marker, "#7", "HEAD")


def test_covered_change_refuses_outside_a_repo(tmp_path: Path) -> None:
    with pytest.raises(RecordError, match="cannot read HEAD"):
        covered_change(tmp_path, 7, main_root=tmp_path)


def test_close_posts_past_another_agent_comment(
    repo: Path, poster: Poster, items: trust_stubs.FakeItems
) -> None:
    _commit(repo, "a.txt", "one\nTWO\nthree\n", "the change")
    items.items[KEY] = trust_stubs.item(nodes=[trust_stubs.comment(5, "an older note", AGENT)])
    assert _close(repo, f"{ELIGIBLE}\n{ITEMS}") == 0
    assert len(poster.posted) == 1


def test_close_reports_a_git_failure(
    repo: Path, poster: Poster, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def boom() -> str:
        raise subprocess.CalledProcessError(128, ["git", "status"])

    monkeypatch.setattr(vrg_merge_review_close.git, "working_tree_status", boom)
    assert _close(repo, f"{ELIGIBLE}\n{ITEMS}") == 1
    assert "git failed (exit 128): git status" in capsys.readouterr().err
    assert poster.posted == []


def test_close_leaves_a_missing_token_to_the_cli_boundary(
    repo: Path, poster: Poster, monkeypatch: pytest.MonkeyPatch
) -> None:
    _commit(repo, "a.txt", "one\nTWO\nthree\n", "the change")

    def no_token(*_args: Any, **_kwargs: Any) -> Any:
        raise github.MissingGitHubTokenError(4, ("gh", "api"), "", "set GH_TOKEN")

    monkeypatch.setattr(github, "graphql", no_token)
    with pytest.raises(SystemExit) as exc:
        _close(repo, f"{ELIGIBLE}\n{ITEMS}")
    assert exc.value.code == 1
    assert poster.posted == []


# --- the per-kind counts record ------------------------------------------------

RUN_RID = "3f2a9c0e5b7d41a8c6e2f0b9d3a7c514"
GOOD_KINDS: dict[str, int] = {
    "defect": 1,
    "design-question": 0,
    "out-of-scope": 2,
    "pre-existing": 0,
}
GOOD_PAYLOAD: dict[str, Any] = {"kind": COUNTS_KIND, "v": 1, "kinds": GOOD_KINDS}
GOOD_LINE = (
    '<!-- vergil-record {"kind":"merge-review-counts","kinds":{"defect":1,'
    '"design-question":0,"out-of-scope":2,"pre-existing":0},"v":1} -->'
)
NULL_LINE = '<!-- vergil-record {"kind":"merge-review-counts","kinds":null,"v":1} -->'
#: Counts records written by hand, each refused by the schema or the payload layer.
MALFORMED = [
    pytest.param({**GOOD_PAYLOAD, "kinds": {**GOOD_KINDS, "bogus": 0}}, id="unknown-kind"),
    pytest.param(
        {**GOOD_PAYLOAD, "kinds": {k: n for k, n in GOOD_KINDS.items() if k != "defect"}},
        id="missing-kind",
    ),
    pytest.param({**GOOD_PAYLOAD, "kinds": {**GOOD_KINDS, "defect": "1"}}, id="string-count"),
    pytest.param({**GOOD_PAYLOAD, "kinds": {**GOOD_KINDS, "defect": True}}, id="bool-count"),
    pytest.param({**GOOD_PAYLOAD, "kinds": {**GOOD_KINDS, "defect": -1}}, id="negative-count"),
    pytest.param({**GOOD_PAYLOAD, "kinds": {**GOOD_KINDS, "defect": 1.0}}, id="float-count"),
    pytest.param({**GOOD_PAYLOAD, "kinds": []}, id="kinds-not-an-object"),
    pytest.param({"kind": COUNTS_KIND, "v": 1}, id="kinds-missing"),
    pytest.param({**GOOD_PAYLOAD, "extra": 1}, id="extra-key"),
    pytest.param({"v": 1, "kinds": GOOD_KINDS}, id="kind-missing"),
    pytest.param({**GOOD_PAYLOAD, "v": 2}, id="unregistered-version"),
]


def _raw_counts(payload: dict[str, Any]) -> str:
    return f"{machine_record.RECORD_PREFIX}{json.dumps(payload)}{machine_record.RECORD_SUFFIX}"


def test_records_old_comment_has_no_kinds(items: trust_stubs.FakeItems) -> None:
    assert parse_record(_closing()) == Record(HEAD, FP, "eligible")
    items.items[KEY] = trust_stubs.item(nodes=[trust_stubs.comment(8, _closing(), AGENT)])
    assert records("o/r#7", authors=AUTHORS) == [
        Record(
            HEAD,
            FP,
            "eligible",
            comment_id=8,
            author="human-vergil-user",
            at=trust_stubs.CREATED,
        )
    ]


def test_records_ignore_prose_counts() -> None:
    prose = (
        f"{ELIGIBLE}\n{render_record(HEAD, FP, 'eligible')}\n"
        f"Counts: {json.dumps(GOOD_KINDS)}\n{ITEMS}"
    )
    assert parse_record(prose) == Record(HEAD, FP, "eligible")
    quoted = f"{_closing()}Quoted: {GOOD_LINE}"
    assert parse_record(quoted) == Record(HEAD, FP, "eligible")


def test_records_read_a_null_counts_record_as_no_result() -> None:
    assert parse_record(f"{_closing()}{NULL_LINE}") == Record(HEAD, FP, "eligible", kinds={})


def test_records_read_a_valid_counts_record_back(items: trust_stubs.FakeItems) -> None:
    body = f"{_closing()}{GOOD_LINE}"
    assert parse_record(body) == Record(HEAD, FP, "eligible", kinds=GOOD_KINDS)
    items.items[KEY] = trust_stubs.item(nodes=[trust_stubs.comment(8, body, AGENT)])
    assert records("o/r#7", authors=AUTHORS) == [
        Record(
            HEAD,
            FP,
            "eligible",
            comment_id=8,
            author="human-vergil-user",
            at=trust_stubs.CREATED,
            kinds=GOOD_KINDS,
        )
    ]


@pytest.mark.parametrize("payload", MALFORMED)
def test_records_malformed_counts_raise(payload: dict[str, Any]) -> None:
    with pytest.raises(RecordError):
        parse_record(f"{_closing()}{_raw_counts(payload)}")


def test_records_raise_on_a_malformed_counts_record_from_the_stream(
    items: trust_stubs.FakeItems,
) -> None:
    body = f"{_closing()}{_raw_counts({**GOOD_PAYLOAD, 'kinds': {**GOOD_KINDS, 'bogus': 0}})}"
    items.items[KEY] = trust_stubs.item(nodes=[trust_stubs.comment(8, body, AGENT)])
    with pytest.raises(RecordError, match="counts record is malformed"):
        records("o/r#7", authors=AUTHORS)


def test_records_counts_off_the_last_line_or_in_a_step_comment_are_never_read(
    items: trust_stubs.FakeItems,
) -> None:
    middle = f"{ELIGIBLE}\n{render_record(HEAD, FP, 'eligible')}\n{GOOD_LINE}\n{ITEMS}"
    malformed_middle = (
        f"{ELIGIBLE}\n{render_record(HEAD, FP, 'eligible')}\n"
        f"{_raw_counts({**GOOD_PAYLOAD, 'kinds': {**GOOD_KINDS, 'bogus': 0}})}\n{ITEMS}"
    )
    step = f"Merge review: review: pass; defect 0\n\nRequest: x\n{LINE}\n{GOOD_LINE}"
    assert parse_record(middle) == Record(HEAD, FP, "eligible")
    assert parse_record(malformed_middle) == Record(HEAD, FP, "eligible")
    assert parse_record(step) is None
    items.items[KEY] = trust_stubs.item(
        nodes=[
            trust_stubs.comment(1, step, AGENT),
            trust_stubs.comment(2, malformed_middle, AGENT),
        ]
    )
    assert records("o/r#7", authors=AUTHORS) == [
        Record(
            HEAD,
            FP,
            "eligible",
            comment_id=2,
            author="human-vergil-user",
            at=trust_stubs.CREATED,
        )
    ]


def test_counts_line_renders_the_kinds_or_null() -> None:
    assert counts_line(GOOD_KINDS) == GOOD_LINE
    assert counts_line(None) == NULL_LINE


def test_counts_line_refuses_an_incomplete_kinds_dict() -> None:
    with pytest.raises(RecordError, match="kinds must hold exactly"):
        counts_line({"defect": 1})


def test_closing_body_places_the_counts_line_last() -> None:
    line = render_record(HEAD, FP, "eligible")
    body = closing_body(f"{ELIGIBLE}\n{ITEMS}\n\n", "eligible", line, None, counts_line=GOOD_LINE)
    assert body == f"{ELIGIBLE}\n{line}\n\n- R1: fixed\n- R2: kept by ruling\n{GOOD_LINE}"
    assert parse_record(body) == Record(HEAD, FP, "eligible", kinds=GOOD_KINDS)


def test_closing_body_refuses_a_counts_looking_line_in_the_body() -> None:
    line = render_record(HEAD, FP, "eligible")
    body = f"{ELIGIBLE}\n{machine_record.RECORD_PREFIX}x{machine_record.RECORD_SUFFIX}\n{ITEMS}"
    with pytest.raises(RecordError, match="counts record is computed"):
        closing_body(body, "eligible", line, None, counts_line=GOOD_LINE)


def test_closing_body_size_limit_counts_the_counts_line() -> None:
    line = render_record(HEAD, FP, "eligible")
    body = f"{ELIGIBLE}\n" + "x" * 65293
    assert len(closing_body(body, "eligible", line, None).encode("utf-8")) <= record_module.MAX_BODY
    with pytest.raises(RecordError, match="over 65536 bytes"):
        closing_body(body, "eligible", line, None, counts_line=GOOD_LINE)


def _found(finding_id: str, kind: str, *, security: bool = False) -> dict[str, Any]:
    finding: dict[str, Any] = {
        "id": finding_id,
        "question": "merge-quality",
        "kind": kind,
        "security": security,
        "location": "src/example/module.py:42",
    }
    if not security:
        finding["summary"] = "A finding."
    return finding


def _write_result(run: Path, step: str, findings: list[dict[str, Any]]) -> None:
    """Write a step's request and result into the run dir *run*; the whole diff is read."""
    request: dict[str, Any] = {
        "schema": "merge-review-request/1",
        "request_id": RUN_RID,
        "step": step,
        "change_class": "code",
        "diff_lines": 10,
    }
    block: dict[str, Any] = {
        "schema": "merge-review-result/1",
        "step": step,
        "request_id": RUN_RID,
        "findings": findings,
    }
    coverage = ["Diff read: through line 10"]
    if step != "review":
        request.update(earlier_finding_ids=["R1"], fix_diff_lines=4)
        block["fix_status"] = [{"id": "R1", "status": "fixed"}]
        coverage.insert(0, "Fix diff read: through line 4")
    (run / f"request-{step}.json").write_text(json.dumps(request))
    reply = f"```merge-review-result\n{json.dumps(block, indent=2)}\n```\n\nR1: prose.\n"
    (run / f"result-{step}.md").write_text(reply + "\n".join(coverage) + "\n")
    capture(run, step, RUN_RID)


def capture(run: Path, step: str, request_id: str) -> None:
    """Write the capture record the plugin's hook would write for *step*'s result in *run*.

    It holds the SHA-256 of the result's bytes as they now are, so a test that
    edits the result afterwards must call this again, or the result is refused.
    """
    result_bytes = (run / f"result-{step}.md").read_bytes()
    record = {
        "schema": "merge-review-capture/1",
        "step": step,
        "request_id": request_id,
        "result_sha256": hashlib.sha256(result_bytes).hexdigest(),
        "agent_id": "agent-1",
    }
    (run / f"capture-{step}.json").write_text(json.dumps(record))


def test_run_counts_is_none_without_a_run(repo: Path) -> None:
    assert run_counts(repo, 7) is None


def test_run_counts_is_none_without_a_result_file(repo: Path) -> None:
    run = state.ensure_private_dir(repo, 7)
    (run / "result-notes.md").write_text("not a step\n")
    assert run_counts(repo, 7) is None


def test_run_counts_sums_every_step_and_excludes_security(repo: Path) -> None:
    run = state.ensure_private_dir(repo, 7)
    review = [
        _found("R1", "defect"),
        _found("R2", "out-of-scope"),
        _found("R3", "defect", security=True),
    ]
    _write_result(run, "review", review)
    _write_result(run, "check", [_found("C1", "design-question")])
    assert run_counts(repo, 7) == {
        "defect": 1,
        "design-question": 1,
        "out-of-scope": 1,
        "pre-existing": 0,
    }


def test_run_counts_is_zero_for_a_clean_review(repo: Path) -> None:
    run = state.ensure_private_dir(repo, 7)
    _write_result(run, "review", [])
    assert run_counts(repo, 7) == {
        "defect": 0,
        "design-question": 0,
        "out-of-scope": 0,
        "pre-existing": 0,
    }


@pytest.mark.parametrize(
    ("name", "action", "data", "message"),
    [
        pytest.param(
            "result-review.md", "write", b"\xff", "result-review.md is not UTF-8", id="result-utf8"
        ),
        pytest.param(
            "result-review.md", "dir", None, "cannot read result-review.md", id="result-dir"
        ),
        pytest.param(
            "request-review.json",
            "delete",
            None,
            "cannot read request-review.json",
            id="no-request",
        ),
        pytest.param(
            "request-review.json",
            "write",
            b"[",
            "request-review.json is not valid JSON",
            id="request-json",
        ),
        pytest.param(
            "request-review.json",
            "write",
            b"[]",
            "request-review.json must hold a JSON object",
            id="request-array",
        ),
        pytest.param(
            "request-review.json",
            "write",
            b"\xff",
            "request-review.json is not UTF-8",
            id="request-utf8",
        ),
        pytest.param(
            "request-review.json",
            "write",
            b'{"request_id": "x"}',
            "against request-review.json",
            id="request-fails-check",
        ),
    ],
)
def test_run_counts_names_an_unreadable_or_refused_file(
    repo: Path, name: str, action: str, data: bytes | None, message: str
) -> None:
    run = state.ensure_private_dir(repo, 7)
    _write_result(run, "review", [_found("R1", "defect")])
    if action == "delete":
        (run / name).unlink()
    elif action == "dir":
        (run / name).unlink()
        (run / name).mkdir()
    else:
        assert data is not None
        (run / name).write_bytes(data)
        if name == "result-review.md":
            # The capture holds these bytes, so the refusal is the UTF-8 one, not rule 10.
            capture(run, "review", RUN_RID)
    with pytest.raises(RecordError, match=message):
        run_counts(repo, 7)


def test_run_counts_refuses_a_result_edited_after_its_capture(repo: Path) -> None:
    run = state.ensure_private_dir(repo, 7)
    _write_result(run, "review", [_found("R1", "defect")])
    # Still a valid result, but not the bytes the hook captured.
    result_path = run / "result-review.md"
    result_path.write_text(result_path.read_text().replace("R1: prose.", "R1: tidied."))
    with pytest.raises(RecordError, match="cannot count result-review.md against") as raised:
        run_counts(repo, 7)
    assert "rule 10 (capture)" in str(raised.value)
    assert "the result was changed after the capture" in str(raised.value)


def test_run_counts_refuses_a_result_with_no_capture_record(repo: Path) -> None:
    run = state.ensure_private_dir(repo, 7)
    _write_result(run, "review", [_found("R1", "defect")])
    (run / "capture-review.json").unlink()
    with pytest.raises(RecordError, match="cannot count result-review.md against") as raised:
        run_counts(repo, 7)
    assert "rule 10 (capture): the result has no capture record" in str(raised.value)


def test_run_counts_refuses_a_capture_of_another_request(repo: Path) -> None:
    run = state.ensure_private_dir(repo, 7)
    _write_result(run, "review", [_found("R1", "defect")])
    capture(run, "review", "0" * 32)
    with pytest.raises(RecordError, match="rule 10 \\(capture\\): the capture record's request_id"):
        run_counts(repo, 7)


def test_run_counts_refuses_a_run_dir_that_fails_its_checks(repo: Path, tmp_path: Path) -> None:
    (repo / "build").symlink_to(tmp_path)
    with pytest.raises(RecordError, match="not a real directory"):
        run_counts(repo, 7)
