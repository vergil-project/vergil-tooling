"""Tests for ``vrg-merge-review-close``'s per-kind counts record, from the run's results."""

from __future__ import annotations

from typing import TYPE_CHECKING

from tests.vergil_tooling import test_merge_review_record as record_tests
from tests.vergil_tooling.test_merge_review_record import (
    ELIGIBLE,
    ITEMS,
    _close,
    _commit,
    _found,
    _posted_record,
    _write_result,
)
from vergil_tooling.lib.merge_review import state

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

    from tests.vergil_tooling.test_merge_review_record import Poster

#: The record tests' fixtures, shared here: pytest reads them from this module.
items = record_tests.items
poster = record_tests.poster
repo = record_tests.repo

NULL_LINE = '<!-- vergil-record {"kind":"merge-review-counts","kinds":null,"v":1} -->'
CHANGED = "one\nTWO\nthree\n"


def test_close_records_counts(repo: Path, poster: Poster) -> None:
    _commit(repo, "a.txt", CHANGED, "the change")
    run = state.ensure_private_dir(repo, 7)
    _write_result(
        run,
        "review",
        [_found("R1", "defect"), _found("R2", "out-of-scope"), _found("R3", "out-of-scope")],
    )
    assert _close(repo, f"{ELIGIBLE}\n{ITEMS}") == 0
    assert _posted_record(poster).kinds == {
        "defect": 1,
        "design-question": 0,
        "out-of-scope": 2,
        "pre-existing": 0,
    }


def test_close_records_null_without_result(repo: Path, poster: Poster) -> None:
    _commit(repo, "a.txt", CHANGED, "the change")
    state.ensure_private_dir(repo, 7)
    assert _close(repo, f"{ELIGIBLE}\n{ITEMS}") == 0
    _path, body = poster.posted[0]
    assert body.split("\n")[-1] == NULL_LINE
    assert _posted_record(poster).kinds == {}


def test_close_counts_every_step_result(repo: Path, poster: Poster) -> None:
    _commit(repo, "a.txt", CHANGED, "the change")
    run = state.ensure_private_dir(repo, 7)
    _write_result(run, "review", [_found("R1", "defect")])
    _write_result(run, "check", [_found("C1", "design-question")])
    assert _close(repo, f"{ELIGIBLE}\n{ITEMS}") == 0
    assert _posted_record(poster).kinds == {
        "defect": 1,
        "design-question": 1,
        "out-of-scope": 0,
        "pre-existing": 0,
    }


def test_close_fails_on_unreadable_result(
    repo: Path, poster: Poster, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit(repo, "a.txt", CHANGED, "the change")
    run = state.ensure_private_dir(repo, 7)
    _write_result(run, "review", [_found("R1", "defect")])
    (run / "result-review.md").write_bytes(b"\xff")
    record_tests.capture(run, "review", record_tests.RUN_RID)
    assert _close(repo, f"{ELIGIBLE}\n{ITEMS}") == 1
    assert "result-review.md is not UTF-8" in capsys.readouterr().err
    assert poster.posted == []


def test_close_refuses_a_result_edited_after_its_capture(
    repo: Path, poster: Poster, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit(repo, "a.txt", CHANGED, "the change")
    run = state.ensure_private_dir(repo, 7)
    _write_result(run, "review", [_found("R1", "defect")])
    result_path = run / "result-review.md"
    result_path.write_text(result_path.read_text().replace("R1: prose.", "R1: tidied."))
    assert _close(repo, f"{ELIGIBLE}\n{ITEMS}") == 1
    err = capsys.readouterr().err
    assert "cannot count result-review.md against request-review.json" in err
    assert "the result was changed after the capture" in err
    assert poster.posted == []


def test_close_refuses_a_result_with_no_capture_record(
    repo: Path, poster: Poster, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit(repo, "a.txt", CHANGED, "the change")
    run = state.ensure_private_dir(repo, 7)
    _write_result(run, "review", [_found("R1", "defect")])
    (run / "capture-review.json").unlink()
    assert _close(repo, f"{ELIGIBLE}\n{ITEMS}") == 1
    assert "cannot count result-review.md against" in capsys.readouterr().err
    assert poster.posted == []
