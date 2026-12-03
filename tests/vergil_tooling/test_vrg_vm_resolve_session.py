from __future__ import annotations

import argparse
import datetime
import json
import os
import textwrap
from pathlib import Path
from typing import Any

import pytest

from vergil_tooling.bin import vrg_vm_resolve_session as r
from vergil_tooling.lib import epics

UTC = datetime.UTC


def test_last_activity_reads_last_timestamped_entry(tmp_path: Path) -> None:
    f = tmp_path / "s.jsonl"
    f.write_text(
        '{"type":"user","timestamp":"2026-05-01T00:00:00.000Z"}\n'
        '{"type":"assistant","timestamp":"2026-05-02T00:00:00.000Z"}\n'
        '{"type":"agent-name","agentName":"vergil:01:p","sessionId":"s"}\n'
    )
    assert r._last_activity(f) == datetime.datetime(2026, 5, 2, tzinfo=UTC).timestamp()


def test_last_activity_none_when_no_timestamp(tmp_path: Path) -> None:
    f = tmp_path / "s.jsonl"
    f.write_text('{"type":"agent-name","agentName":"vergil:01:p","sessionId":"s"}\n')
    assert r._last_activity(f) is None


def test_last_activity_missing_file(tmp_path: Path) -> None:
    assert r._last_activity(tmp_path / "nope.jsonl") is None


def test_last_activity_skips_malformed_json(tmp_path: Path) -> None:
    f = tmp_path / "s.jsonl"
    f.write_text(
        '{"type":"x","timestamp": BROKEN}\n{"type":"user","timestamp":"2026-05-02T00:00:00.000Z"}\n'
    )
    assert r._last_activity(f) == datetime.datetime(2026, 5, 2, tzinfo=UTC).timestamp()


def test_last_activity_handles_large_file_via_tail(tmp_path: Path) -> None:
    f = tmp_path / "s.jsonl"
    pad = "x" * 1000
    lines = [
        f'{{"type":"user","timestamp":"2020-01-01T00:00:00.000Z","pad":"{pad}"}}'
        for _ in range(5000)
    ]
    lines.append('{"type":"assistant","timestamp":"2026-05-30T12:00:00.000Z"}')
    f.write_text("\n".join(lines) + "\n")
    assert r._last_activity(f) == datetime.datetime(2026, 5, 30, 12, tzinfo=UTC).timestamp()


# --- transcript_cwd (issue #2607) ---


def test_transcript_cwd_returns_first_recorded(tmp_path: Path) -> None:
    # A leading entry without cwd is skipped; the first entry carrying a cwd wins.
    f = tmp_path / "s.jsonl"
    f.write_text(
        '{"type":"summary","leafUuid":"x"}\n'
        '{"type":"user","cwd":"/work/repo","timestamp":"2026-05-02T00:00:00.000Z"}\n'
        '{"type":"user","cwd":"/other","timestamp":"2026-05-03T00:00:00.000Z"}\n'
    )
    assert r.transcript_cwd(f) == "/work/repo"


def test_transcript_cwd_skips_malformed_then_matches(tmp_path: Path) -> None:
    f = tmp_path / "s.jsonl"
    f.write_text('{"type":"x","cwd": BROKEN}\n{"type":"user","cwd":"/good"}\n')
    assert r.transcript_cwd(f) == "/good"


def test_transcript_cwd_ignores_non_string_or_empty(tmp_path: Path) -> None:
    f = tmp_path / "s.jsonl"
    f.write_text('{"type":"a","cwd":123}\n{"type":"b","cwd":""}\n{"type":"c","cwd":"/w"}\n')
    assert r.transcript_cwd(f) == "/w"


def test_transcript_cwd_none_when_absent(tmp_path: Path) -> None:
    f = tmp_path / "s.jsonl"
    f.write_text('{"type":"user","message":"hi"}\n')
    assert r.transcript_cwd(f) is None


def test_transcript_cwd_missing_file(tmp_path: Path) -> None:
    assert r.transcript_cwd(tmp_path / "nope.jsonl") is None


def test_parse_ts_invalid_returns_none() -> None:
    assert r._parse_ts("not a date") is None
    assert r._parse_ts(12345) is None


def test_last_activity_skips_bad_timestamp_lines(tmp_path: Path) -> None:
    # from the end: malformed JSON, then non-string timestamp, then a valid one
    f = tmp_path / "s.jsonl"
    f.write_text(
        '{"type":"user","timestamp":"2026-05-02T00:00:00.000Z"}\n'
        '{"type":"a","timestamp":123}\n'
        '{"type":"b","timestamp": BROKEN}\n'
    )
    assert r._last_activity(f) == datetime.datetime(2026, 5, 2, tzinfo=UTC).timestamp()


def test_archive_machinery_is_removed() -> None:
    # Auto-archive/staleness is deleted (issue #2608): no _archive_session,
    # _run_sweep, _now_iso, or _archived_rows survive on the resolver module.
    for gone in ("_archive_session", "_run_sweep", "_now_iso", "_archived_rows"):
        assert not hasattr(r, gone), f"{gone} should be deleted"


# --- _last_session_name ---


def test_last_session_name_last_wins(tmp_path: Path) -> None:
    f = tmp_path / "s.jsonl"
    f.write_text(
        "\n".join(
            [
                '{"type":"agent-name","agentName":"id:01:a","sessionId":"s"}',
                '{"type":"user","message":"hi"}',
                "",  # blank line skipped
                "not even close to json but has agent-name token? no",
                '{"type":"agent-name","agentName":"id:02:b","sessionId":"s"}',
            ]
        )
    )
    assert r._last_session_name(f) == "id:02:b"


def test_last_session_name_skips_malformed_json(tmp_path: Path) -> None:
    f = tmp_path / "s.jsonl"
    f.write_text('{"type":"agent-name", BROKEN "agentName":"x"}\n')
    assert r._last_session_name(f) is None


def test_last_session_name_ignores_non_string_value(tmp_path: Path) -> None:
    f = tmp_path / "s.jsonl"
    f.write_text('{"type":"agent-name","agentName":123}\n')
    assert r._last_session_name(f) is None


def test_last_session_name_missing_file_returns_none(tmp_path: Path) -> None:
    assert r._last_session_name(tmp_path / "nope.jsonl") is None


def test_last_session_name_ignores_other_type_with_token(tmp_path: Path) -> None:
    # line carries the "agent-name" substring but is not an agent-name entry
    f = tmp_path / "s.jsonl"
    f.write_text('{"type":"user","agent-name":"not really"}\n')
    assert r._last_session_name(f) is None


def test_last_session_name_reads_via_bounded_tail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A large transcript whose only naming event is the last line: the scan must
    # find it from the end via a bounded read, not by reading the whole file
    # (the resume path runs this for every transcript in a slug, so a full
    # forward read of accumulated history is what stalls reconnect).
    f = tmp_path / "s.jsonl"
    pad = "x" * 1000
    lines = [f'{{"type":"user","message":"{pad}"}}' for _ in range(300)]
    lines.append('{"type":"custom-title","customTitle":"id:09:z","sessionId":"s"}')
    f.write_text("\n".join(lines) + "\n")
    total = f.stat().st_size
    assert total > 128 * 1024  # comfortably larger than one tail block

    consumed = 0
    real_open: Any = type(f).open

    class _CountingFile:
        # Counts bytes/chars consumed however the implementation reads — line
        # iteration (a forward scan) or block reads (a tail scan) — so the
        # assertion below measures behavior, not a particular read strategy.
        def __init__(self, fh: Any) -> None:
            self._fh = fh

        def read(self, *a: Any, **k: Any) -> Any:
            nonlocal consumed
            data = self._fh.read(*a, **k)
            consumed += len(data)
            return data

        def __iter__(self) -> Any:
            nonlocal consumed
            for line in self._fh:
                consumed += len(line)
                yield line

        def __getattr__(self, name: str) -> Any:
            return getattr(self._fh, name)

        def __enter__(self) -> _CountingFile:
            self._fh.__enter__()
            return self

        def __exit__(self, *exc: Any) -> Any:
            return self._fh.__exit__(*exc)

    def counting_open(self: Path, *a: Any, **k: Any) -> _CountingFile:
        return _CountingFile(real_open(self, *a, **k))

    monkeypatch.setattr(type(f), "open", counting_open)
    assert r._last_session_name(f) == "id:09:z"
    assert consumed < total  # bounded tail read, not the whole file


# --- custom-title naming events (issue #1493) ---


def test_last_session_name_reads_custom_title(tmp_path: Path) -> None:
    # Claude Code >= 2.1.16x records session names as custom-title events.
    f = tmp_path / "s.jsonl"
    f.write_text('{"type":"custom-title","customTitle":"id:01:a","sessionId":"s"}\n')
    assert r._last_session_name(f) == "id:01:a"


def test_last_session_name_mixed_event_types_last_wins(tmp_path: Path) -> None:
    # A transcript spanning the Claude rename carries both event types; the
    # last naming event in file order wins regardless of type.
    f = tmp_path / "s.jsonl"
    f.write_text(
        '{"type":"agent-name","agentName":"id:01:a","sessionId":"s"}\n'
        '{"type":"custom-title","customTitle":"id:02:b","sessionId":"s"}\n'
    )
    assert r._last_session_name(f) == "id:02:b"
    f.write_text(
        '{"type":"custom-title","customTitle":"id:02:b","sessionId":"s"}\n'
        '{"type":"agent-name","agentName":"id:03:c","sessionId":"s"}\n'
    )
    assert r._last_session_name(f) == "id:03:c"


def test_last_session_name_ignores_non_string_custom_title(tmp_path: Path) -> None:
    f = tmp_path / "s.jsonl"
    f.write_text('{"type":"custom-title","customTitle":123}\n')
    assert r._last_session_name(f) is None


def test_last_session_name_ignores_non_string_type(tmp_path: Path) -> None:
    # a non-string (unhashable) "type" carrying the token must not crash
    f = tmp_path / "s.jsonl"
    f.write_text('{"type":["agent-name"],"agentName":"id:01:a"}\n')
    assert r._last_session_name(f) is None


def test_last_session_name_ignores_other_type_with_custom_title_token(
    tmp_path: Path,
) -> None:
    # line carries the "custom-title" substring but is not a custom-title entry
    f = tmp_path / "s.jsonl"
    f.write_text('{"type":"user","custom-title":"not really"}\n')
    assert r._last_session_name(f) is None


def test_name_by_session_reads_custom_title(tmp_path: Path) -> None:
    slug = tmp_path / "slug"
    slug.mkdir()
    (slug / "s1.jsonl").write_text(
        '{"type":"custom-title","customTitle":"id:01:a","sessionId":"s1"}\n'
    )
    assert r.name_by_session(tmp_path) == {"s1": "id:01:a"}


def test_claude_dir_points_at_dot_claude() -> None:
    assert r._claude_dir().name == ".claude"


# --- name_by_session ---


def test_name_by_session_missing_dir(tmp_path: Path) -> None:
    assert r.name_by_session(tmp_path / "absent") == {}


def test_name_by_session_maps_stem_to_name(tmp_path: Path) -> None:
    slug = tmp_path / "slug"
    slug.mkdir()
    (slug / "s1.jsonl").write_text('{"type":"agent-name","agentName":"id:01:a","sessionId":"s1"}\n')
    (slug / "s2.jsonl").write_text('{"type":"user"}\n')  # no name -> skipped
    assert r.name_by_session(tmp_path) == {"s1": "id:01:a"}


# --- read_roster ---


def test_read_roster_missing_dir(tmp_path: Path) -> None:
    assert r.read_roster(tmp_path / "absent") == []


def test_read_roster_filters_bad_files(tmp_path: Path) -> None:
    (tmp_path / "ok.json").write_text('{"pid": 1, "sessionId": "s"}')
    (tmp_path / "broken.json").write_text("{not json")
    (tmp_path / "list.json").write_text("[1, 2, 3]")  # not a dict
    entries = r.read_roster(tmp_path)
    assert entries == [{"pid": 1, "sessionId": "s"}]


# --- roster_names ---


def test_roster_names_maps_session_to_name() -> None:
    roster: list[dict[str, object]] = [
        {"sessionId": "s1", "name": "vergil:02:p"},
        {"sessionId": "s2"},  # no name -> skipped
        {"name": "vergil:03:p"},  # no sessionId -> skipped
        {"sessionId": 5, "name": "vergil:04:p"},  # non-string sessionId -> skipped
    ]
    assert r.roster_names(roster) == {"s1": "vergil:02:p"}


# --- _parse_starttime ---


def test_parse_starttime_extracts_field() -> None:
    # synthetic: "(comm)" then fields; state 'S' is field 3, starttime field 22
    tail = " ".join(["x"] * 19 + ["START"] + ["y"] * 5)
    assert r._parse_starttime(f"123 (claude) {tail}") == "START"


def test_parse_starttime_no_paren() -> None:
    assert r._parse_starttime("garbage with no paren") is None


def test_parse_starttime_too_short() -> None:
    assert r._parse_starttime("123 (c) S 1 2 3") is None


# --- _proc_start / _is_live ---


def test_proc_start_real_process_is_digits() -> None:
    val = r._proc_start(os.getpid())
    assert val is not None and val.isdigit()


def test_proc_start_missing_pid() -> None:
    assert r._proc_start(2**30) is None


def test_is_live_dead_pid(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(r, "_proc_start", lambda _pid: None)
    assert r._is_live(123, "999") is False


def test_is_live_without_procstart(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(r, "_proc_start", lambda _pid: "555")
    assert r._is_live(123, None) is True


def test_is_live_matching_and_mismatch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(r, "_proc_start", lambda _pid: "555")
    assert r._is_live(123, "555") is True
    assert r._is_live(123, "777") is False


# --- active_session_ids ---


def test_active_session_ids_filters_and_checks_liveness(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(r, "_is_live", lambda pid, _ps: pid == 10)
    roster: list[dict[str, object]] = [
        {"pid": 10, "sessionId": "live", "procStart": "1"},
        {"pid": 20, "sessionId": "dead", "procStart": "2"},
        {"pid": "x", "sessionId": "bad-pid"},  # wrong type
        {"pid": 30},  # no sessionId
    ]
    assert r.active_session_ids(roster) == {"live"}


# --- resolve ---


@pytest.fixture()
def capture_exec(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    calls: list[list[str]] = []
    monkeypatch.setattr(os, "execvp", lambda _f, argv: calls.append(argv))
    return calls


DAY = 86400.0


def _resolve(
    identity: str,
    path: str,
    resume_name: str | None = None,
    label: str | None = None,
    instance: str | None = None,
    **kw: object,
) -> int:
    defaults: dict[str, object] = {
        "fresh": False,
        "extra": [],
    }
    defaults.update(kw)
    return r.resolve(  # type: ignore[arg-type]
        identity, path, resume_name=resume_name, label=label, instance=instance, **defaults
    )


# --- --label (named creation, issue #2606) ---


class _StubStore:
    """Minimal SessionStore stub for the label path: resolve_name + reserve_name."""

    def __init__(self, result: object) -> None:
        self._result = result
        self.reserved: list[tuple[str, str]] = []

    def resolve_name(self, name: str) -> object:  # noqa: ARG002
        if isinstance(self._result, Exception):
            raise self._result
        return self._result

    def reserve_name(self, session_id: str, name: str, cwd: str = "") -> None:  # noqa: ARG002
        self.reserved.append((session_id, name))


@pytest.mark.usefixtures("open_epic_reads")
def test_resolve_label_creates_when_name_free(
    monkeypatch: pytest.MonkeyPatch,
    capture_exec: list[list[str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    # No visible session holds the composed name -> reserve it, then create.
    store = _StubStore(None)
    monkeypatch.setattr(r, "_store", lambda *_a: store)
    monkeypatch.setattr(r, "_new_session_id", lambda: "SID")
    assert _resolve("id", "vergil-project/tooling", label="epic-implement-1") == 0
    assert capture_exec == [
        ["claude", "--session-id", "SID", "-n", "epic-implement-1:vergil-project/tooling"]
    ]
    # The name was reserved against the same id claude is pinned to (#2654).
    assert store.reserved == [("SID", "epic-implement-1:vergil-project/tooling")]
    assert "Creating session epic-implement-1:vergil-project/tooling" in capsys.readouterr().err


@pytest.mark.usefixtures("open_epic_reads")
def test_resolve_label_rejects_existing_name(
    monkeypatch: pytest.MonkeyPatch,
    capture_exec: list[list[str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    from vergil_tooling.lib.session_store import SessionInfo

    hit = SessionInfo("s1", "epic-implement-1:p", "/w", active=True, last_active=None)
    monkeypatch.setattr(r, "_store", lambda *_a: _StubStore(hit))
    assert _resolve("id", "p", label="epic-implement-1") == 1
    assert capture_exec == []  # uniqueness collision -> never execs
    assert "already exists" in capsys.readouterr().err


@pytest.mark.usefixtures("open_epic_reads")
def test_resolve_label_rejects_ambiguous_name(
    monkeypatch: pytest.MonkeyPatch,
    capture_exec: list[list[str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Two live sessions hold the name -> the seam fails loud; still a collision.
    monkeypatch.setattr(r, "_store", lambda *_a: _StubStore(r.AmbiguousSessionError("boom")))
    assert _resolve("id", "p", label="epic-implement-1") == 1
    assert capture_exec == []
    assert "already exists" in capsys.readouterr().err


def test_resolve_label_refuses_label_outside_table(
    monkeypatch: pytest.MonkeyPatch,
    capture_exec: list[list[str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    # A label outside the closed table is refused before any read or reservation.
    store = _StubStore(None)
    monkeypatch.setattr(r, "_store", lambda *_a: store)
    assert _resolve("id", "p", label="scratch") == 1
    assert capture_exec == []
    assert store.reserved == []
    assert "session label table" in capsys.readouterr().err


def test_resolve_label_rejects_invalid_slug(
    monkeypatch: pytest.MonkeyPatch,
    capture_exec: list[list[str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    # A ':' in the label is structurally invalid -> fail loud before any store read.
    called = False

    def _boom(*_a: object) -> object:
        nonlocal called
        called = True
        return _StubStore(None)

    monkeypatch.setattr(r, "_store", _boom)
    assert _resolve("id", "p", label="bad:name") == 1
    assert capture_exec == []
    assert called is False  # validation short-circuits before the uniqueness check
    assert "ERROR" in capsys.readouterr().err


@pytest.mark.usefixtures("open_epic_reads")
def test_resolve_label_detects_collision_before_name_registers(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    capture_exec: list[list[str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Regression (#2654): a rapid second --label detects the collision even though
    the first session's name has not yet reached the transcript or roster.

    Uses a *real* ScrapeStore over a temp claude dir so the reservation the first
    create writes persists to the second invocation — the cross-process durability
    the fix depends on. No transcript or roster is ever written, reproducing the
    registration-latency window in which the old code missed the collision and
    racily created a duplicate.
    """
    claude_dir = tmp_path / ".claude"
    monkeypatch.setattr(r, "_claude_dir", lambda: claude_dir)
    ids = iter(["SID-1", "SID-2"])
    monkeypatch.setattr(r, "_new_session_id", lambda: next(ids))

    # First --label: the name is free, so it reserves the name and execs a create
    # pinned to SID-1. Nothing writes the transcript/roster (the race window).
    assert _resolve("id", "vergil-project/tooling", label="epic-implement-1") == 0
    assert capture_exec == [
        ["claude", "--session-id", "SID-1", "-n", "epic-implement-1:vergil-project/tooling"]
    ]

    # Second --label for the same name, still inside the window: the reservation
    # makes the collision visible, so it refuses and never execs a second session.
    assert _resolve("id", "vergil-project/tooling", label="epic-implement-1") == 1
    assert len(capture_exec) == 1  # no duplicate create
    assert "already exists" in capsys.readouterr().err


def test_resolve_refuse(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # A Refuse from the plan (e.g. --fresh with every slot in use) prints ERROR and
    # exits 1 without ever exec'ing claude.
    from vergil_tooling.lib.session import Refuse

    monkeypatch.setattr(r, "_read_state", lambda *_a: ({}, set(), {}))
    monkeypatch.setattr(r, "plan_session", lambda *_a, **_k: Refuse("all 99 slots are in use"))
    assert _resolve("vergil", "p", fresh=True) == 1
    assert "ERROR" in capsys.readouterr().err


def test_resolve_fresh_creates_without_archiving(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    capture_exec: list[list[str]],
) -> None:
    # Auto-archive is deleted (issue #2608): --fresh now just creates a fresh
    # session in the target slot; nothing is archived (the retire-rename is Task 5).
    now = 100 * DAY
    monkeypatch.setattr(
        r, "_read_state", lambda *_a: ({"s1": "vergil:01:p"}, set(), {"s1": now - 1 * DAY})
    )
    assert _resolve("vergil", "p", fresh=True) == 0
    assert capture_exec == [["claude", "-n", "vergil:01:p"]]


def test_exec_claude_invokes_execvp(capture_exec: list[list[str]]) -> None:
    assert r._exec_claude(["-n", "x"]) == 0
    assert capture_exec == [["claude", "-n", "x"]]


def test_new_session_id_is_a_canonical_uuid() -> None:
    import uuid as _uuid

    sid = r._new_session_id()
    assert str(_uuid.UUID(sid)) == sid  # parses as, and round-trips to, a canonical UUID


# --- --fresh retire-rename (issue #2609) ---


class _RenameStore:
    """A SessionStore fake that records rename calls for the --fresh path.

    ``resolve_name`` delegates to the pure ``resolve_over`` so it reproduces the
    seam's real fail-loud/None semantics; ``rename`` just records the call so a
    test can assert the retire-rename happened (and never a deletion).
    """

    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows
        self.renames: list[tuple[str, str]] = []
        self.reserved: list[tuple[str, str]] = []

    def list_sessions(self) -> list[Any]:
        return list(self._rows)

    def resolve_name(self, name: str) -> Any:
        from vergil_tooling.lib.session_store import resolve_over

        return resolve_over(self._rows, name)

    def rename(self, session_id: str, new_name: str) -> None:
        self.renames.append((session_id, new_name))

    def reserve_name(self, session_id: str, name: str, cwd: str = "") -> None:  # noqa: ARG002
        self.reserved.append((session_id, name))


def test_retired_name_suffixes_with_stamp() -> None:
    assert (
        r.retired_name("epic-implement-1:w", "20260807T101500Z")
        == "epic-implement-1:w~20260807T101500Z"
    )


def test_now_stamp_is_compact_utc() -> None:
    import re

    assert re.fullmatch(r"\d{8}T\d{6}Z", r._now_stamp())


def test_plan_fresh_retires_existing_then_creates() -> None:
    # A visible idle session holds the name: the plan retires it to <name>~<stamp>
    # and then creates a fresh session with the clean name.
    store = _RenameStore([_info("old", "epic-implement-1:w", False, 10.0)])
    plan = r.plan_fresh(store, "epic-implement-1:w", "STAMP")
    assert plan.name == "epic-implement-1:w"
    assert plan.retire == ("old", "epic-implement-1:w~STAMP")


def test_plan_fresh_no_retire_when_name_free() -> None:
    # No visible session of that name: nothing to retire, just create.
    store = _RenameStore([_info("other", "epic-2:w", True, 10.0)])
    plan = r.plan_fresh(store, "epic-implement-1:w", "STAMP")
    assert plan.retire is None
    assert plan.name == "epic-implement-1:w"


def test_plan_fresh_fails_loud_on_ambiguous() -> None:
    # Two co-equal live sessions hold the name -> --fresh never guesses which to
    # retire; the seam's fail-loud propagates.
    store = _RenameStore(
        [_info("a", "epic-implement-1:w", True, 1.0), _info("b", "epic-implement-1:w", True, 2.0)]
    )
    with pytest.raises(r.AmbiguousSessionError):
        r.plan_fresh(store, "epic-implement-1:w", "STAMP")


@pytest.mark.usefixtures("open_epic_reads")
def test_resolve_fresh_label_retires_and_creates(
    monkeypatch: pytest.MonkeyPatch,
    capture_exec: list[list[str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    # --fresh --label: retire the prior visible session via store.rename (never a
    # deletion), then exec a fresh session with the clean composed name.
    store = _RenameStore([_info("old", "epic-implement-1:tooling", False, 10.0)])
    monkeypatch.setattr(r, "_store", lambda *_a: store)
    monkeypatch.setattr(r, "_now_stamp", lambda: "STAMP")
    monkeypatch.setattr(r, "_new_session_id", lambda: "SID")
    assert _resolve("id", "tooling", label="epic-implement-1", fresh=True) == 0
    assert store.renames == [("old", "epic-implement-1:tooling~STAMP")]
    assert store.reserved == [("SID", "epic-implement-1:tooling")]
    assert capture_exec == [["claude", "--session-id", "SID", "-n", "epic-implement-1:tooling"]]
    err = capsys.readouterr().err
    assert "Retired prior session epic-implement-1:tooling -> epic-implement-1:tooling~STAMP" in err


@pytest.mark.usefixtures("open_epic_reads")
def test_resolve_fresh_label_creates_when_name_free(
    monkeypatch: pytest.MonkeyPatch, capture_exec: list[list[str]]
) -> None:
    store = _RenameStore([])
    monkeypatch.setattr(r, "_store", lambda *_a: store)
    monkeypatch.setattr(r, "_now_stamp", lambda: "STAMP")
    monkeypatch.setattr(r, "_new_session_id", lambda: "SID")
    assert _resolve("id", "tooling", label="epic-implement-1", fresh=True) == 0
    assert store.renames == []  # nothing to retire
    assert store.reserved == [("SID", "epic-implement-1:tooling")]
    assert capture_exec == [["claude", "--session-id", "SID", "-n", "epic-implement-1:tooling"]]


def test_resolve_fresh_label_refuses_label_outside_table(
    monkeypatch: pytest.MonkeyPatch,
    capture_exec: list[list[str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = _RenameStore([_info("old", "scratch:tooling", False, 10.0)])
    monkeypatch.setattr(r, "_store", lambda *_a: store)
    assert _resolve("id", "tooling", label="scratch", fresh=True) == 1
    assert store.renames == []  # a refused label retires nothing
    assert store.reserved == []
    assert capture_exec == []
    assert "session label table" in capsys.readouterr().err


# --- the --label GitHub check (issue #5649) ---


@pytest.fixture()
def open_epic_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    """An open development epic and an open planning issue, the happy path of the check."""
    _stub_label_reads(monkeypatch)


def _stub_label_reads(
    monkeypatch: pytest.MonkeyPatch,
    *,
    epic: tuple[str, str] = (epics.DEVELOPMENT_KIND, "OPEN"),
    task: tuple[str, str] = ("planning", "OPEN"),
    seen: list[epics.IssueRef] | None = None,
) -> None:
    def fake_epic_kind(ref: epics.IssueRef) -> epics.EpicKind:
        if seen is not None:
            seen.append(ref)
        return epics.EpicKind(ref, epic[0], epic[1])

    def fake_task_epic(ref: epics.IssueRef) -> epics.TaskEpic:
        if seen is not None:
            seen.append(ref)
        return epics.TaskEpic(task=ref, epic=None, kind=task[0], container=None, state=task[1])

    monkeypatch.setattr(epics, "epic_kind", fake_epic_kind)
    monkeypatch.setattr(epics, "task_epic", fake_task_epic)


@pytest.mark.parametrize("kind", ["planning", "intake", "deferred", "ad-hoc"])
def test_label_check_refuses_non_development_epic(
    monkeypatch: pytest.MonkeyPatch,
    capture_exec: list[list[str]],
    capsys: pytest.CaptureFixture[str],
    kind: str,
) -> None:
    _stub_label_reads(monkeypatch, epic=(kind, "OPEN"))
    store = _StubStore(None)
    monkeypatch.setattr(r, "_store", lambda *_a: store)
    assert _resolve("id", "vergil-project/tooling", label="epic-implement-5") == 1
    assert capture_exec == []
    assert store.reserved == []
    assert "development epic" in capsys.readouterr().err


def test_label_check_refuses_closed_development_epic(
    monkeypatch: pytest.MonkeyPatch,
    capture_exec: list[list[str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    _stub_label_reads(monkeypatch, epic=(epics.DEVELOPMENT_KIND, "CLOSED"))
    store = _StubStore(None)
    monkeypatch.setattr(r, "_store", lambda *_a: store)
    assert _resolve("id", "vergil-project/tooling", label="epic-implement-5") == 1
    assert capture_exec == []
    assert store.reserved == []
    assert "closed" in capsys.readouterr().err


@pytest.mark.parametrize("kind", ["intake", "deferred", epics.DEVELOPMENT_KIND])
def test_label_check_refuses_issue_outside_planning(
    monkeypatch: pytest.MonkeyPatch,
    capture_exec: list[list[str]],
    capsys: pytest.CaptureFixture[str],
    kind: str,
) -> None:
    _stub_label_reads(monkeypatch, task=(kind, "OPEN"))
    store = _StubStore(None)
    monkeypatch.setattr(r, "_store", lambda *_a: store)
    assert _resolve("id", "vergil-project/tooling", label="epic-create-9") == 1
    assert capture_exec == []
    assert store.reserved == []
    assert "planning" in capsys.readouterr().err


def test_label_check_refuses_closed_planning_issue(
    monkeypatch: pytest.MonkeyPatch,
    capture_exec: list[list[str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    _stub_label_reads(monkeypatch, task=("planning", "CLOSED"))
    store = _StubStore(None)
    monkeypatch.setattr(r, "_store", lambda *_a: store)
    assert _resolve("id", "vergil-project/tooling", label="epic-create-9") == 1
    assert capture_exec == []
    assert store.reserved == []
    assert "closed" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("label", "read"),
    [("epic-implement-5", "epic_kind"), ("epic-create-9", "task_epic")],
)
def test_label_check_read_failure_refuses(
    monkeypatch: pytest.MonkeyPatch,
    capture_exec: list[list[str]],
    capsys: pytest.CaptureFixture[str],
    label: str,
    read: str,
) -> None:
    def boom(_ref: epics.IssueRef) -> None:
        msg = "gh: API rate limit exceeded"
        raise RuntimeError(msg)

    _stub_label_reads(monkeypatch)
    monkeypatch.setattr(epics, read, boom)
    store = _StubStore(None)
    monkeypatch.setattr(r, "_store", lambda *_a: store)
    assert _resolve("id", "vergil-project/tooling", label=label) == 1
    assert capture_exec == []
    assert store.reserved == []
    assert "rate limit exceeded" in capsys.readouterr().err


def test_label_check_reads_the_workspace_org_issue(
    monkeypatch: pytest.MonkeyPatch,
    capture_exec: list[list[str]],
) -> None:
    seen: list[epics.IssueRef] = []
    _stub_label_reads(monkeypatch, seen=seen)
    monkeypatch.setattr(r, "_store", lambda *_a: _StubStore(None))
    monkeypatch.setattr(r, "_new_session_id", lambda: "SID")
    assert _resolve("id", "vergil-project/tooling", label="epic-implement-5") == 0
    assert seen == [epics.IssueRef("vergil-project", ".github", 5)]


@pytest.mark.parametrize("label", ["adhoc-spike", "hoshin-kanri", "epic-implement-adhoc"])
def test_label_check_skips_temporary_and_reused_labels(
    monkeypatch: pytest.MonkeyPatch,
    capture_exec: list[list[str]],
    label: str,
) -> None:
    def no_read(_ref: epics.IssueRef) -> None:
        msg = "a temporary or reused label must not read GitHub"
        raise AssertionError(msg)

    monkeypatch.setattr(epics, "epic_kind", no_read)
    monkeypatch.setattr(epics, "task_epic", no_read)
    monkeypatch.setattr(r, "_store", lambda *_a: _StubStore(None))
    monkeypatch.setattr(r, "_new_session_id", lambda: "SID")
    assert _resolve("id", "p", label=label) == 0
    assert capture_exec == [["claude", "--session-id", "SID", "-n", f"{label}:p"]]


def test_label_refused_launches_nothing(
    monkeypatch: pytest.MonkeyPatch,
    capture_exec: list[list[str]],
) -> None:
    # A refused --label never reserves its name and never execs claude.
    def boom(_ref: epics.IssueRef) -> None:
        msg = "boom"
        raise RuntimeError(msg)

    monkeypatch.setattr(epics, "epic_kind", boom)
    store = _StubStore(None)
    monkeypatch.setattr(r, "_store", lambda *_a: store)
    assert _resolve("id", "p", label="epic-implement-5") == 1
    assert store.reserved == []
    assert capture_exec == []


def test_resolve_fresh_label_rejects_invalid_slug(
    monkeypatch: pytest.MonkeyPatch,
    capture_exec: list[list[str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = _RenameStore([])
    monkeypatch.setattr(r, "_store", lambda *_a: store)
    assert _resolve("id", "tooling", label="bad:name", fresh=True) == 1
    assert store.renames == []
    assert capture_exec == []
    assert "ERROR" in capsys.readouterr().err


@pytest.mark.usefixtures("open_epic_reads")
def test_resolve_fresh_label_fails_loud_on_ambiguous(
    monkeypatch: pytest.MonkeyPatch,
    capture_exec: list[list[str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = _RenameStore(
        [
            _info("a", "epic-implement-1:tooling", True, 1.0),
            _info("b", "epic-implement-1:tooling", True, 2.0),
        ]
    )
    monkeypatch.setattr(r, "_store", lambda *_a: store)
    assert _resolve("id", "tooling", label="epic-implement-1", fresh=True) == 1
    assert store.renames == []  # never renames when it cannot tell which to retire
    assert capture_exec == []
    assert "live sessions" in capsys.readouterr().err


# --- plan_resume (seam-based exact-name attach, issue #2607) ---


class _FakeStore:
    """A minimal SessionStore for plan_resume tests.

    ``resolve_name`` delegates to the pure ``resolve_over`` over the supplied
    rows, so it reproduces the seam's real fail-loud/None semantics without any
    transcript I/O.
    """

    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def list_sessions(self) -> list[Any]:
        return list(self._rows)

    def resolve_name(self, name: str) -> Any:
        from vergil_tooling.lib.session_store import resolve_over

        return resolve_over(self._rows, name)

    def rename(self, session_id: str, new_name: str) -> None:  # pragma: no cover
        raise NotImplementedError

    def reserve_name(self, session_id: str, name: str, cwd: str = "") -> None:  # pragma: no cover
        raise NotImplementedError


def _info(
    sid: str,
    name: str | None,
    active: bool,
    last: float | None,
    cwd: str = "/w",
    materialized: bool = True,
) -> Any:
    from vergil_tooling.lib.session_store import SessionInfo

    return SessionInfo(sid, name, cwd, active, last, materialized=materialized)


def test_plan_resume_resolves_name_to_id() -> None:
    store = _FakeStore([_info("a", "epic-1:w", False, 10.0), _info("b", "epic-1:w", True, 5.0)])
    action = r.plan_resume(store, "epic-1:w")
    assert action.session_id == "b"  # the active one wins
    assert action.cwd == "/w"


def test_plan_resume_errors_when_absent(capsys: pytest.CaptureFixture[str]) -> None:
    store = _FakeStore([_info("a", "other:w", True, 1.0)])
    with pytest.raises(SystemExit):
        r.plan_resume(store, "nope:w")
    assert "no session named 'nope:w'" in capsys.readouterr().err


def test_plan_resume_fails_loud_on_ambiguous(capsys: pytest.CaptureFixture[str]) -> None:
    store = _FakeStore([_info("a", "epic-1:w", True, 10.0), _info("b", "epic-1:w", True, 20.0)])
    with pytest.raises(SystemExit):
        r.plan_resume(store, "epic-1:w")
    assert "live sessions" in capsys.readouterr().err


def test_resume_by_name_execs_with_resolved_id_and_cwd(
    monkeypatch: pytest.MonkeyPatch,
    capture_exec: list[list[str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    # --resume resolves the name to a session via the seam, chdirs to the
    # resolved session's cwd (memory-slug parity), then execs claude --resume
    # with -n re-asserting the exact name.
    store = _FakeStore([_info("b", "epic-1:w", False, 5.0, cwd="/work/repo")])
    monkeypatch.setattr(r, "ScrapeStore", lambda *_a, **_k: store)
    chdirs: list[str] = []
    monkeypatch.setattr(os, "chdir", lambda p: chdirs.append(p))
    assert _resolve("id", "w", resume_name="epic-1:w") == 0
    assert chdirs == ["/work/repo"]
    assert capture_exec == [["claude", "--resume", "b", "-n", "epic-1:w"]]
    assert "Resuming session epic-1:w" in capsys.readouterr().err


def test_resume_materialized_session_uses_resume(
    monkeypatch: pytest.MonkeyPatch,
    capture_exec: list[list[str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    # A session whose transcript claude has written (materialized=True) is attached
    # with `claude --resume <id>` — the normal path stays intact (#2669).
    store = _FakeStore([_info("b", "epic-1:w", False, 5.0, cwd="/work/repo", materialized=True)])
    monkeypatch.setattr(r, "ScrapeStore", lambda *_a, **_k: store)
    monkeypatch.setattr(os, "chdir", lambda _p: None)
    assert _resolve("id", "w", resume_name="epic-1:w") == 0
    assert capture_exec == [["claude", "--resume", "b", "-n", "epic-1:w"]]
    assert "Resuming session epic-1:w" in capsys.readouterr().err


def test_resume_created_but_unused_session_reenters_at_id_2669(
    monkeypatch: pytest.MonkeyPatch,
    capture_exec: list[list[str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Regression for #2669: `--label` mints an id and reserves the name, but the
    # session is left unused so claude never materializes a transcript. On resume
    # the name still resolves (via the reservation) to that id, but `claude
    # --resume <id>` would fail with 'No conversation found'. A reservation-only
    # (materialized=False) session must instead be re-entered AT its id with
    # `claude --session-id <id> -n <name>`, exactly as it was created — keeping the
    # name→id binding stable and materializing the conversation on entry.
    store = _FakeStore(
        [_info("uuid-1", "adhoc-recheck:w", False, None, cwd="/work/repo", materialized=False)]
    )
    monkeypatch.setattr(r, "ScrapeStore", lambda *_a, **_k: store)
    chdirs: list[str] = []
    monkeypatch.setattr(os, "chdir", lambda p: chdirs.append(p))
    assert _resolve("id", "w", resume_name="adhoc-recheck:w") == 0
    assert chdirs == ["/work/repo"]
    # Re-entered at the reserved id, NOT `--resume` (which would 'No conversation found').
    assert capture_exec == [["claude", "--session-id", "uuid-1", "-n", "adhoc-recheck:w"]]
    err = capsys.readouterr().err
    assert "--resume" not in err
    assert "adhoc-recheck:w" in err


def test_no_verb_lists_and_guides(
    monkeypatch: pytest.MonkeyPatch,
    capture_exec: list[list[str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    # No --resume (and no fork/fresh): the old auto-resume-most-recent/create
    # default is gone. Print the recency list + the two verbs and exit non-zero;
    # never exec claude.
    store = _FakeStore([_info("b", "epic-1:w", False, 5.0), _info("a", "epic-2:w", True, 50.0)])
    monkeypatch.setattr(r, "ScrapeStore", lambda *_a, **_k: store)
    assert _resolve("id", "p") == 1
    err = capsys.readouterr().err
    assert "--label" in err
    assert "--resume" in err
    assert "epic-2:w" in err  # most-recent first
    assert capture_exec == []


def test_resume_by_name_skips_chdir_when_cwd_unknown(
    monkeypatch: pytest.MonkeyPatch, capture_exec: list[list[str]]
) -> None:
    # An idle session whose cwd could not be recovered (empty) is still resumed;
    # the resolver simply does not chdir (the launch cwd stands in).
    store = _FakeStore([_info("b", "epic-1:w", False, 5.0, cwd="")])
    monkeypatch.setattr(r, "ScrapeStore", lambda *_a, **_k: store)
    chdirs: list[str] = []
    monkeypatch.setattr(os, "chdir", lambda p: chdirs.append(p))
    assert _resolve("id", "w", resume_name="epic-1:w") == 0
    assert chdirs == []
    assert capture_exec == [["claude", "--resume", "b", "-n", "epic-1:w"]]


# --- --resume argument composition (issue #2653: bare label + workspace match) ---


def test_compose_resume_name_composes_bare_label() -> None:
    # A bare label (no ':') is composed with the workspace positional, symmetric
    # with --label.
    assert r._compose_resume_name("epic-1", "vergil-project/tooling") == (
        "epic-1:vergil-project/tooling"
    )


def test_compose_resume_name_accepts_full_name_matching_workspace() -> None:
    # A full 'label:workspace' whose workspace segment equals the positional is
    # accepted unchanged (back-compat).
    assert r._compose_resume_name("epic-1:w", "w") == "epic-1:w"


def test_compose_resume_name_accepts_legacy_multicolon_matching_workspace() -> None:
    # A legacy '<identity>:<NN>:<path>' name has two colons; the workspace segment
    # is the part after the FINAL ':', so it still matches its positional.
    name = "vergil-user:02:vergil-project/vergil-tooling"
    assert r._compose_resume_name(name, "vergil-project/vergil-tooling") == name


def test_compose_resume_name_rejects_mismatched_workspace(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # A full name whose workspace segment disagrees with the positional fails loud
    # rather than silently preferring either side.
    with pytest.raises(SystemExit):
        r._compose_resume_name("epic-1:other", "w")
    err = capsys.readouterr().err
    assert "must match" in err
    assert "'other'" in err
    assert "'w'" in err


def test_resume_bare_label_composes_and_resolves(
    monkeypatch: pytest.MonkeyPatch,
    capture_exec: list[list[str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    # End to end: --resume with a bare label composes '<label>:<workspace>' from the
    # workspace positional, resolves it through the seam, and execs the resume.
    store = _FakeStore([_info("b", "epic-1:w", False, 5.0, cwd="/work/repo")])
    monkeypatch.setattr(r, "ScrapeStore", lambda *_a, **_k: store)
    monkeypatch.setattr(os, "chdir", lambda _p: None)
    assert _resolve("id", "w", resume_name="epic-1") == 0
    assert capture_exec == [["claude", "--resume", "b", "-n", "epic-1:w"]]
    assert "Resuming session epic-1:w" in capsys.readouterr().err


def test_resume_full_name_mismatched_workspace_errors(
    monkeypatch: pytest.MonkeyPatch,
    capture_exec: list[list[str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    # A full name whose workspace disagrees with the positional aborts before any
    # store read or exec.
    def _boom(*_a: object, **_k: object) -> object:
        raise AssertionError("store must not be consulted on a workspace mismatch")

    monkeypatch.setattr(r, "ScrapeStore", _boom)
    with pytest.raises(SystemExit):
        _resolve("id", "w", resume_name="epic-1:other")
    assert capture_exec == []
    assert "must match" in capsys.readouterr().err


def test_no_verb_guide_when_no_sessions(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # With nothing to list, the guide still names the two verbs and exits nonzero.
    store = _FakeStore([_info("a", None, True, 1.0)])  # unnamed rows are filtered out
    monkeypatch.setattr(r, "ScrapeStore", lambda *_a, **_k: store)
    assert _resolve("id", "p") == 1
    err = capsys.readouterr().err
    assert "No sessions yet" in err
    assert "--label" in err


def test_transcript_cwd_stops_at_line_cap(tmp_path: Path) -> None:
    # No cwd within the bounded line budget ⇒ None (a huge cwd-less transcript is
    # not read in full).
    f = tmp_path / "s.jsonl"
    f.write_text("".join('{"type":"user","message":"x"}\n' for _ in range(250)))
    assert r.transcript_cwd(f) is None


# --- selection correctness: archived names never leak in (issue #2602) ---
#
# #2602: reconnecting to the base VM landed in an *archived* session — the title
# bar showed the full ``archived@<ts>@<orig>`` name instead of the requested one,
# silently pulling stale context into what should have been a clean resume. The
# structural fix (Stages A/B) made attach resolve by *exact name* through the seam
# (``resolve_over`` matches ``row.name == name`` only) and re-assert that name with
# ``-n``. These tests pin that: a legacy ``archived@`` row — deliberately the most
# recent and live, i.e. exactly what the old slot machinery would have picked — is
# invisible to a request for the clean name, and the no-verb path never auto-selects.

_REQUESTED = "vergil-user:02:vergil-project/vergil-tooling"
_ARCHIVED = "archived@2026-05-01T00:00:00Z@vergil-user:02:vergil-project/vergil-tooling"


def test_resume_selects_requested_not_archived_2602() -> None:
    # The archived row is live and more recent than the requested one; the old
    # recency-based selection would have picked it. Exact-name resolution filters
    # it out entirely (its name is a different string), so the requested idle
    # session is the only match and wins.
    store = _FakeStore(
        [
            _info("arch", _ARCHIVED, active=True, last=999.0),
            _info("want", _REQUESTED, active=False, last=1.0),
        ]
    )
    info = r.plan_resume(store, _REQUESTED)
    assert info.session_id == "want"
    assert info.name == _REQUESTED  # never the archived candidate


def test_resume_requested_absent_does_not_fall_back_to_archived_2602(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # If only the archived session exists, requesting the clean name must fail
    # loud (create it with --label) — it must NOT silently attach the archived
    # one. This is the exact #2602 harm: no fallback into stale context.
    store = _FakeStore([_info("arch", _ARCHIVED, active=True, last=999.0)])
    with pytest.raises(SystemExit):
        r.plan_resume(store, _REQUESTED)
    assert "no session named" in capsys.readouterr().err


def test_resume_by_name_reasserts_requested_title_over_archived_2602(
    monkeypatch: pytest.MonkeyPatch,
    capture_exec: list[list[str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    # End to end: the exec resumes the requested session's id and re-asserts the
    # requested name via -n, so the title bar shows the requested name — never the
    # archived candidate's id or name (the #2602 title-bar tell).
    store = _FakeStore(
        [
            _info("arch", _ARCHIVED, active=True, last=999.0, cwd="/stale"),
            _info("want", _REQUESTED, active=False, last=1.0, cwd="/work/repo"),
        ]
    )
    monkeypatch.setattr(r, "ScrapeStore", lambda *_a, **_k: store)
    chdirs: list[str] = []
    monkeypatch.setattr(os, "chdir", lambda p: chdirs.append(p))
    assert _resolve("id", "vergil-project/vergil-tooling", resume_name=_REQUESTED) == 0
    assert chdirs == ["/work/repo"]  # requested session's cwd, not the archived /stale
    assert capture_exec == [["claude", "--resume", "want", "-n", _REQUESTED]]
    assert _ARCHIVED not in capsys.readouterr().err


def test_no_verb_never_auto_selects_even_with_archived_2602(
    monkeypatch: pytest.MonkeyPatch,
    capture_exec: list[list[str]],
) -> None:
    # No verb: even with a live, most-recent archived session present, nothing is
    # auto-selected. The old auto-resume-most-recent default (which is how #2602
    # landed in the archived session) is gone — list-and-guide, exit nonzero, and
    # never exec claude.
    store = _FakeStore(
        [
            _info("arch", _ARCHIVED, active=True, last=999.0),
            _info("want", _REQUESTED, active=False, last=1.0),
        ]
    )
    monkeypatch.setattr(r, "ScrapeStore", lambda *_a, **_k: store)
    assert _resolve("id", "p") == 1
    assert capture_exec == []  # never auto-selects


# --- list_json ---


class _ListStore:
    """Minimal SessionStore exposing only list_sessions for list_json tests."""

    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def list_sessions(self) -> list[Any]:
        return list(self._rows)


def test_list_json_emits_session_info_rows(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # list_json now emits raw SessionInfo rows (name/cwd/active/lastActive); the
    # host applies the recency filter. A legacy archived@ name rides as an opaque
    # string — no archived state, no archivedAt field.
    rows = [
        _info("s1", "epic-1:p", True, 1748000000.0, cwd="/w"),
        _info("a1", "archived@2026-05-01T00:00:00Z@vergil:03:p", False, 1746000000.0),
    ]
    monkeypatch.setattr(r, "_store", lambda *_a, **_k: _ListStore(rows))
    assert r.list_json() == 0
    out = json.loads(capsys.readouterr().out)
    by = {x["sessionId"]: x for x in out}
    assert by["s1"] == {
        "sessionId": "s1",
        "name": "epic-1:p",
        "cwd": "/w",
        "active": True,
        "lastActive": 1748000000.0,
    }
    assert by["a1"]["name"] == "archived@2026-05-01T00:00:00Z@vergil:03:p"
    assert by["a1"]["active"] is False
    assert "archivedAt" not in by["a1"]


def test_list_json_includes_unnamed_row(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    rows = [_info("s1", None, True, None, cwd="")]
    monkeypatch.setattr(r, "_store", lambda *_a, **_k: _ListStore(rows))
    assert r.list_json() == 0
    out = json.loads(capsys.readouterr().out)
    assert out == [{"sessionId": "s1", "name": None, "cwd": "", "active": True, "lastActive": None}]


# --- _read_state integration ---


def test_read_state_combines(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    projects = tmp_path / "projects" / "slug"
    projects.mkdir(parents=True)
    (projects / "s1.jsonl").write_text(
        '{"type":"agent-name","agentName":"id:01:p","sessionId":"s1"}\n'
    )
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    (sessions / "100.json").write_text('{"pid": 100, "sessionId": "s1"}')
    monkeypatch.setattr(r, "_claude_dir", lambda: tmp_path)
    monkeypatch.setattr(r, "_is_live", lambda _pid, _ps: True)
    names, active, _la = r._read_state()
    assert names == {"s1": "id:01:p"}
    assert active == {"s1"}


def test_read_state_returns_last_active(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    projects = tmp_path / "projects" / "slug"
    projects.mkdir(parents=True)
    (projects / "s1.jsonl").write_text(
        '{"type":"user","timestamp":"2026-05-02T00:00:00.000Z"}\n'
        '{"type":"agent-name","agentName":"vergil:01:p","sessionId":"s1"}\n'
    )
    (projects / "s2.jsonl").write_text(
        '{"type":"agent-name","agentName":"vergil:02:p","sessionId":"s2"}\n'
    )
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    (sessions / "100.json").write_text('{"pid":100,"sessionId":"s2","updatedAt":1748000000000}')
    monkeypatch.setattr(r, "_claude_dir", lambda: tmp_path)
    monkeypatch.setattr(r, "_is_live", lambda _pid, _ps: True)
    names, active, last_active = r._read_state()
    assert active == {"s2"}
    assert last_active["s2"] == 1748000000.0
    assert last_active["s1"] == datetime.datetime(2026, 5, 2, tzinfo=UTC).timestamp()


def test_read_state_names_roster_session_without_transcript(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # A live session named in the roster but with no transcript yet (a freshly
    # created session, zero turns) must still be named and reported active.
    (tmp_path / "projects").mkdir()
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    (sessions / "100.json").write_text(
        '{"pid":100,"sessionId":"s1","name":"vergil:02:vergil-project/tooling"}'
    )
    monkeypatch.setattr(r, "_claude_dir", lambda: tmp_path)
    monkeypatch.setattr(r, "_is_live", lambda _pid, _ps: True)
    names, active, _la = r._read_state()
    assert names == {"s1": "vergil:02:vergil-project/tooling"}
    assert active == {"s1"}


# --- main ---


def test_main_list_json(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(r, "_store", lambda *_a, **_k: _ListStore([]))
    assert r.main(["--list-json"]) == 0
    assert json.loads(capsys.readouterr().out) == []


def test_main_requires_identity_and_path(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert r.main(["--identity", "id"]) == 1
    assert "required" in capsys.readouterr().err


def test_main_dispatches_resolve(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}

    def fake_resolve(*args: object) -> int:
        seen["args"] = args
        return 0

    monkeypatch.setattr(r, "resolve", fake_resolve)
    code = r.main(["--identity", "id", "--path", "p", "--fresh", "x"])
    assert code == 0
    # args order: identity, path, fresh, extra, resume_name, label, instance
    assert seen["args"] == ("id", "p", True, ["x"], None, None, None)


def test_main_passes_resume_name(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}
    monkeypatch.setattr(r, "resolve", lambda *args: seen.update(args=args) or 0)
    r.main(["--identity", "id", "--path", "p", "--resume-name", "epic-85-adhoc"])
    # resume_name precedes label and instance (the final two positional args).
    passed = seen["args"]
    assert isinstance(passed, tuple)
    assert passed[-3] == "epic-85-adhoc"
    assert passed[-2] is None  # label unset


def test_main_passes_label(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}
    monkeypatch.setattr(r, "resolve", lambda *args: seen.update(args=args) or 0)
    r.main(["--identity", "id", "--path", "p", "--label", "epic-1"])
    passed = seen["args"]
    assert isinstance(passed, tuple)
    assert passed[-2] == "epic-1"  # label precedes instance


def test_main_strips_leading_double_dash(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}
    monkeypatch.setattr(
        r,
        "resolve",
        lambda *args: captured.update(extra=args[3]) or 0,  # noqa: ARG005
    )
    r.main(["--identity", "id", "--path", "p", "--", "claude", "--model", "opus"])
    assert captured["extra"] == ["claude", "--model", "opus"]


# --- cwd-scoped resolution (issue #1339) ---


def test_project_slug_encodes_path() -> None:
    # Claude encodes a cwd into a project slug by replacing every
    # non-alphanumeric character (including the leading slash and dots) with "-".
    assert r._project_slug("/work/tool") == "-work-tool"
    assert r._project_slug("/a.b/c") == "-a-b-c"


def test_name_by_session_scoped_to_one_slug(tmp_path: Path) -> None:
    (tmp_path / "-a").mkdir()
    (tmp_path / "-b").mkdir()
    (tmp_path / "-a" / "s1.jsonl").write_text(
        '{"type":"agent-name","agentName":"id:01:a","sessionId":"s1"}\n'
    )
    (tmp_path / "-b" / "s2.jsonl").write_text(
        '{"type":"agent-name","agentName":"id:01:b","sessionId":"s2"}\n'
    )
    # Scoped to "-a": only that slug's transcript is read.
    assert r.name_by_session(tmp_path, "-a") == {"s1": "id:01:a"}
    # No slug: full scan across every slug (unchanged behavior).
    assert r.name_by_session(tmp_path) == {"s1": "id:01:a", "s2": "id:01:b"}


def test_resume_by_name_scans_all_slugs_and_derives_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capture_exec: list[list[str]]
) -> None:
    # --resume resolves the exact name across every slug (not just the launch
    # cwd's) and chdirs to the resolved session's transcript-recorded cwd, so the
    # memory slug follows the session rather than any positional (#2607).
    claude = tmp_path / ".claude"
    projects = claude / "projects"
    (projects / "-work-tool").mkdir(parents=True)
    (projects / "-work-tool" / "good.jsonl").write_text(
        '{"type":"user","cwd":"/work/tool","timestamp":"2026-05-02T00:00:00.000Z"}\n'
        '{"type":"custom-title","customTitle":"epic-7:tool","sessionId":"good"}\n'
    )
    (claude / "sessions").mkdir()
    monkeypatch.setattr(r, "_claude_dir", lambda: claude)
    chdirs: list[str] = []
    monkeypatch.setattr(os, "chdir", lambda p: chdirs.append(p))
    # The workspace positional matches the name's workspace segment ("tool"), but the
    # session's transcript-recorded cwd ("/work/tool") is a different path and is what
    # the resolver chdirs to — the memory slug follows the session, not the positional.
    assert _resolve("id", "tool", resume_name="epic-7:tool") == 0
    assert chdirs == ["/work/tool"]
    assert capture_exec == [["claude", "--resume", "good", "-n", "epic-7:tool"]]


# --- _resolve_target / _resolve_instance named-instance tests (issue #1831) ---

_REPO_TOML_HEAD = """\
[project]
repository-type = "tooling"
versioning-scheme = "semver"
branching-model = "library-release"
release-model = "tagged-release"

[dependencies]
vergil = "v2.0"

[ci]
versions = ["3.14"]
"""

_NAMED_INSTANCE_OFF_PLATFORM_VM = """
[vm]
backend = "off-platform"
provider = "gcp"
region = "us-central1"
instance = "n2-standard-8"
volume = "300GiB"

[vm.vergil-user.instances.cloud-x86]
provider = "gcp"
region = "us-central1"
instance = "n2-standard-8"
volume = "300GiB"
"""

_NAMED_INSTANCE_LOCAL_VM = """
[vm]
packages = ["qemu-system-x86"]

[vm.vergil-user.instances.rdqm-rhel]
"""


def _make_args(
    *,
    workspace: str | None = None,
    name: str | None = None,
    identity: str | None = None,
    command: str = "create",
    config: Path | None = None,
) -> argparse.Namespace:
    return argparse.Namespace(
        config=config,
        identity=identity,
        workspace=workspace,
        name=name,
        command=command,
    )


def _make_identity_config(tmp_path: Path, projects: Path) -> Path:
    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent(f"""\
        default_identity = "vergil-user"
        vergil = "v2.0"

        [identities.vergil-user]
        vm_instance = "vergil-user"
        projects_dir = "{projects}"
    """)
    )
    return p


def _make_repo(projects: Path, org: str, repo: str, vm_section: str = "") -> None:
    repo_dir = projects / org / repo
    repo_dir.mkdir(parents=True)
    (repo_dir / "vergil.toml").write_text(_REPO_TOML_HEAD + vm_section)


@pytest.fixture()
def named_instance_config(tmp_path: Path) -> Path:
    """Identity config with lmf/mq declaring an off-platform named instance 'cloud-x86'."""
    projects = tmp_path / "projects"
    _make_repo(projects, "lmf", "mq", _NAMED_INSTANCE_OFF_PLATFORM_VM)
    return _make_identity_config(tmp_path, projects)


@pytest.fixture()
def named_instance_local_config(tmp_path: Path) -> Path:
    """Identity config with lmf/mq declaring a local named instance 'rdqm-rhel'."""
    projects = tmp_path / "projects"
    _make_repo(projects, "lmf", "mq", _NAMED_INSTANCE_LOCAL_VM)
    return _make_identity_config(tmp_path, projects)


def test_resolve_target_named_instance(named_instance_config: Path) -> None:
    from vergil_tooling.bin.vrg_vm import Target, _resolve_target
    from vergil_tooling.lib.vm_cloud import OffPlatformBackend

    args = _make_args(
        workspace="lmf/mq", name="cloud-x86", identity="vergil-user", config=named_instance_config
    )
    target = _resolve_target(args)
    assert isinstance(target, Target)
    assert target.instance_name_arg == "cloud-x86"
    assert target.instance == "vergil-user.lmf.mq.cloud-x86"
    assert target.spec.off_platform
    assert isinstance(target.backend, OffPlatformBackend)
    assert target.backend.slug == "vergil-user--lmf--mq--cloud-x86"


def test_destroy_volume_named_targets_instance_volume(named_instance_config: Path) -> None:
    # destroy-volume --name must resolve the NAMED instance's volume state, not the
    # default's — it is irreversible and billable.
    from vergil_tooling.bin.vrg_vm import _resolve_target
    from vergil_tooling.lib.vm_cloud import OffPlatformBackend

    args = _make_args(
        command="destroy-volume",
        workspace="lmf/mq",
        name="cloud-x86",
        identity="vergil-user",
        config=named_instance_config,
    )
    target = _resolve_target(args)
    assert isinstance(target.backend, OffPlatformBackend)
    assert target.backend.state_key == "vergil-user--lmf--mq--cloud-x86"


def test_update_named_resolves_instance_lima_name(named_instance_local_config: Path) -> None:
    # update (single) routes through _resolve_instance, which must honor --name.
    from vergil_tooling.bin.vrg_vm import _resolve_instance

    args = _make_args(
        command="update",
        workspace="lmf/mq",
        name="rdqm-rhel",
        identity="vergil-user",
        config=named_instance_local_config,
    )
    _name, _identity, _config, instance = _resolve_instance(args)
    assert instance == "vergil-user.lmf.mq.rdqm-rhel"


def test_resolve_target_name_without_workspace_raises(named_instance_config: Path) -> None:
    # --name without an org/repo workspace must raise SpecError.
    from vergil_tooling.bin.vrg_vm import _resolve_target
    from vergil_tooling.lib.vm_spec import SpecError

    args = _make_args(
        workspace=None, name="cloud-x86", identity="vergil-user", config=named_instance_config
    )
    with pytest.raises(SpecError, match="--name requires"):
        _resolve_target(args)


# --- named-instance session names (issue #3066) ---


def test_compose_resume_name_bare_label_with_instance() -> None:
    assert r._compose_resume_name("epic-1", "o/r", "cloud") == "epic-1:o/r:cloud"


def test_compose_resume_name_two_field_full_name_gains_instance() -> None:
    # A pre-instance full name given with --name targets the three-field name
    # (adopt_legacy then renames the old session to it).
    assert r._compose_resume_name("epic-1:o/r", "o/r", "cloud") == "epic-1:o/r:cloud"


def test_compose_resume_name_three_field_matching() -> None:
    assert r._compose_resume_name("epic-1:o/r:cloud", "o/r", "cloud") == "epic-1:o/r:cloud"


def test_compose_resume_name_rejects_mismatched_instance(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit):
        r._compose_resume_name("epic-1:o/r:local", "o/r", "cloud")
    err = capsys.readouterr().err
    assert "instance 'local'" in err
    assert "instance 'cloud'" in err


def test_compose_resume_name_rejects_instance_without_name_flag(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # A three-field name with no --name on the command line is a mismatch too.
    with pytest.raises(SystemExit):
        r._compose_resume_name("epic-1:o/r:cloud", "o/r")
    assert "must match" in capsys.readouterr().err


def test_compose_resume_name_three_field_mismatched_workspace(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit):
        r._compose_resume_name("epic-1:other:cloud", "o/r", "cloud")
    assert "workspace 'other'" in capsys.readouterr().err


def test_compose_resume_name_legacy_slot_name_unchanged_with_instance() -> None:
    # A legacy '<identity>:<NN>:<path>' slot name keeps the old rule.
    name = "vergil-user:02:o/r"
    assert r._compose_resume_name(name, "o/r", "cloud") == name


def test_compose_resume_name_opaque_multicolon_keeps_old_rule(
    capsys: pytest.CaptureFixture[str],
) -> None:
    name = "archived@2026-05-30T14:23:07Z@vergil:01:o/r"
    assert r._compose_resume_name(name, "o/r") == name
    with pytest.raises(SystemExit):
        r._compose_resume_name(name, "other")
    assert "must match" in capsys.readouterr().err


def test_legacy_name_strips_instance_field() -> None:
    assert r._legacy_name("epic-1:o/r:cloud", "cloud") == "epic-1:o/r"


def test_legacy_name_none_without_instance_or_suffix() -> None:
    assert r._legacy_name("epic-1:o/r", None) is None
    assert r._legacy_name("vergil-user:02:o/r", "cloud") is None


def test_adopt_legacy_renames_materialized_session(
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = _RenameStore([_info("old", "epic-1:o/r", False, 5.0)])
    info = r.adopt_legacy(store, "epic-1:o/r:cloud", "epic-1:o/r")
    assert info is not None
    assert info.session_id == "old"
    # A supported rename (history kept), never a deletion.
    assert store.renames == [("old", "epic-1:o/r:cloud")]
    assert "Renamed legacy session epic-1:o/r -> epic-1:o/r:cloud" in capsys.readouterr().err


def test_adopt_legacy_reservation_only_session_not_renamed_in_store() -> None:
    # No transcript to rename: the -n launch names it instead.
    store = _RenameStore([_info("old", "epic-1:o/r", False, 5.0, materialized=False)])
    info = r.adopt_legacy(store, "epic-1:o/r:cloud", "epic-1:o/r")
    assert info is not None
    assert store.renames == []


def test_adopt_legacy_new_name_wins() -> None:
    store = _RenameStore(
        [_info("new", "epic-1:o/r:cloud", False, 9.0), _info("old", "epic-1:o/r", False, 5.0)]
    )
    assert r.adopt_legacy(store, "epic-1:o/r:cloud", "epic-1:o/r") is None
    assert store.renames == []


def test_adopt_legacy_nothing_to_adopt() -> None:
    store = _RenameStore([_info("x", "other:o/r", False, 5.0)])
    assert r.adopt_legacy(store, "epic-1:o/r:cloud", "epic-1:o/r") is None
    assert store.renames == []


def test_adopt_legacy_fails_loud_on_ambiguous_legacy(
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = _RenameStore(
        [_info("a", "epic-1:o/r", True, 10.0), _info("b", "epic-1:o/r", True, 20.0)]
    )
    with pytest.raises(SystemExit):
        r.adopt_legacy(store, "epic-1:o/r:cloud", "epic-1:o/r")
    assert store.renames == []
    assert "live sessions" in capsys.readouterr().err


def test_resume_with_instance_adopts_legacy_and_attaches(
    monkeypatch: pytest.MonkeyPatch,
    capture_exec: list[list[str]],
) -> None:
    store = _RenameStore([_info("old", "epic-1:o/r", False, 5.0, cwd="/work/repo")])
    monkeypatch.setattr(r, "ScrapeStore", lambda *_a, **_k: store)
    monkeypatch.setattr(os, "chdir", lambda _p: None)
    assert _resolve("id", "o/r", resume_name="epic-1", instance="cloud") == 0
    assert store.renames == [("old", "epic-1:o/r:cloud")]
    # Attached under the new three-field name.
    assert capture_exec == [["claude", "--resume", "old", "-n", "epic-1:o/r:cloud"]]


def test_resume_with_instance_prefers_existing_three_field_name(
    monkeypatch: pytest.MonkeyPatch,
    capture_exec: list[list[str]],
) -> None:
    store = _RenameStore(
        [_info("new", "epic-1:o/r:cloud", False, 9.0), _info("old", "epic-1:o/r", False, 5.0)]
    )
    monkeypatch.setattr(r, "ScrapeStore", lambda *_a, **_k: store)
    monkeypatch.setattr(os, "chdir", lambda _p: None)
    assert _resolve("id", "o/r", resume_name="epic-1", instance="cloud") == 0
    assert store.renames == []
    assert capture_exec == [["claude", "--resume", "new", "-n", "epic-1:o/r:cloud"]]


def test_resume_with_instance_absent_everywhere_errors(
    monkeypatch: pytest.MonkeyPatch,
    capture_exec: list[list[str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = _RenameStore([])
    monkeypatch.setattr(r, "ScrapeStore", lambda *_a, **_k: store)
    with pytest.raises(SystemExit):
        _resolve("id", "o/r", resume_name="epic-1", instance="cloud")
    assert capture_exec == []
    assert "no session named 'epic-1:o/r:cloud'" in capsys.readouterr().err


@pytest.mark.usefixtures("open_epic_reads")
def test_resolve_label_with_instance_creates_three_field_name(
    monkeypatch: pytest.MonkeyPatch,
    capture_exec: list[list[str]],
) -> None:
    store = _RenameStore([])
    monkeypatch.setattr(r, "_store", lambda *_a: store)
    monkeypatch.setattr(r, "_new_session_id", lambda: "SID")
    assert _resolve("id", "o/r", label="epic-implement-1", instance="cloud") == 0
    assert capture_exec == [["claude", "--session-id", "SID", "-n", "epic-implement-1:o/r:cloud"]]
    assert store.reserved == [("SID", "epic-implement-1:o/r:cloud")]


@pytest.mark.usefixtures("open_epic_reads")
def test_resolve_label_with_instance_refuses_beside_legacy_session(
    monkeypatch: pytest.MonkeyPatch,
    capture_exec: list[list[str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = _RenameStore([_info("old", "epic-implement-1:o/r", False, 5.0)])
    monkeypatch.setattr(r, "_store", lambda *_a: store)
    assert _resolve("id", "o/r", label="epic-implement-1", instance="cloud") == 1
    assert capture_exec == []
    assert store.reserved == []
    err = capsys.readouterr().err
    assert "pre-instance session named 'epic-implement-1:o/r'" in err
    assert "--resume epic-implement-1" in err


@pytest.mark.usefixtures("open_epic_reads")
def test_resolve_label_with_instance_rejects_existing_three_field_name(
    monkeypatch: pytest.MonkeyPatch,
    capture_exec: list[list[str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = _RenameStore([_info("new", "epic-implement-1:o/r:cloud", False, 5.0)])
    monkeypatch.setattr(r, "_store", lambda *_a: store)
    assert _resolve("id", "o/r", label="epic-implement-1", instance="cloud") == 1
    assert capture_exec == []
    assert "'epic-implement-1:o/r:cloud' already exists" in capsys.readouterr().err


@pytest.mark.usefixtures("open_epic_reads")
def test_resolve_fresh_label_with_instance_retires_three_field_name(
    monkeypatch: pytest.MonkeyPatch,
    capture_exec: list[list[str]],
) -> None:
    store = _RenameStore([_info("prior", "epic-implement-1:o/r:cloud", False, 5.0)])
    monkeypatch.setattr(r, "_store", lambda *_a: store)
    monkeypatch.setattr(r, "_new_session_id", lambda: "SID")
    monkeypatch.setattr(r, "_now_stamp", lambda: "STAMP")
    assert _resolve("id", "o/r", label="epic-implement-1", instance="cloud", fresh=True) == 0
    assert store.renames == [("prior", "epic-implement-1:o/r:cloud~STAMP")]
    assert capture_exec == [["claude", "--session-id", "SID", "-n", "epic-implement-1:o/r:cloud"]]


def test_resolve_rejects_malformed_instance(
    monkeypatch: pytest.MonkeyPatch,
    capture_exec: list[list[str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    def _boom(*_a: object, **_k: object) -> object:
        raise AssertionError("store must not be consulted for a malformed instance")

    monkeypatch.setattr(r, "_store", _boom)
    assert _resolve("id", "o/r", label="epic-1", instance="a:b") == 1
    assert capture_exec == []
    assert "instance must not contain ':'" in capsys.readouterr().err


def test_main_passes_instance(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}
    monkeypatch.setattr(r, "resolve", lambda *args: seen.update(args=args) or 0)
    r.main(["--identity", "id", "--path", "p", "--label", "epic-1", "--instance", "cloud"])
    passed = seen["args"]
    assert isinstance(passed, tuple)
    assert passed[-1] == "cloud"  # instance is the final positional arg


# --- a failed read raises, never reads as "nothing" (transcript archive) ---


def _unreadable(monkeypatch: pytest.MonkeyPatch) -> None:
    def deny(self: Path, *args: Any, **kwargs: Any) -> Any:
        raise PermissionError(13, "denied", str(self))

    monkeypatch.setattr(Path, "open", deny)


def test_last_session_name_unreadable_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = tmp_path / "s.jsonl"
    f.write_text('{"type":"custom-title","customTitle":"a:b"}\n')
    _unreadable(monkeypatch)
    with pytest.raises(PermissionError):
        r._last_session_name(f)


def test_last_activity_unreadable_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    f = tmp_path / "s.jsonl"
    f.write_text('{"timestamp":"2026-05-02T00:00:00Z"}\n')
    _unreadable(monkeypatch)
    with pytest.raises(PermissionError):
        r._last_activity(f)


def test_name_by_session_unreadable_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    slug = tmp_path / "slug"
    slug.mkdir()
    (slug / "s.jsonl").write_text('{"type":"custom-title","customTitle":"a:b"}\n')
    _unreadable(monkeypatch)
    with pytest.raises(PermissionError):
        r.name_by_session(tmp_path)


def test_first_activity_reads_first_timestamped_entry(tmp_path: Path) -> None:
    f = tmp_path / "s.jsonl"
    f.write_text(
        '{"type":"summary"}\nnot json "timestamp"\n'
        '{"timestamp":"2026-05-01T00:00:00Z"}\n{"timestamp":"2026-05-02T00:00:00Z"}\n'
    )
    with f.open("rb") as fh:
        assert r._first_activity_from(fh) == datetime.datetime(2026, 5, 1, tzinfo=UTC).timestamp()
    f.write_text('{"type":"summary"}\n["timestamp"]\n')
    with f.open("rb") as fh:
        assert r._first_activity_from(fh) is None
