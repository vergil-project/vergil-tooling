from __future__ import annotations

import datetime
import json
import os
from pathlib import Path

import pytest

from vergil_tooling.lib import session_store as store
from vergil_tooling.lib.session_store import (
    _RESERVATION_TTL_SECONDS,
    AmbiguousSessionError,
    ScrapeStore,
    SessionInfo,
    SessionStore,
    UnreadableReservationError,
    resolve_over,
    session_trees,
)
from vergil_tooling.lib.shared_paths import SharedPathsError


def _s(sid: str, name: str | None, active: bool, last: float | None) -> SessionInfo:
    return SessionInfo(sid, name, "/w", active, last)


# --- pure resolve_over ---


def test_resolve_picks_active_over_idle() -> None:
    rows = [_s("a", "epic-1:w", False, 10.0), _s("b", "epic-1:w", True, 5.0)]
    result = resolve_over(rows, "epic-1:w")
    assert result is not None
    assert result.session_id == "b"


def test_resolve_idle_by_most_recent() -> None:
    rows = [_s("a", "epic-1:w", False, 10.0), _s("b", "epic-1:w", False, 20.0)]
    result = resolve_over(rows, "epic-1:w")
    assert result is not None
    assert result.session_id == "b"


def test_resolve_none_when_absent() -> None:
    assert resolve_over([_s("a", "other:w", True, 1.0)], "epic-1:w") is None


def test_resolve_raises_on_two_active() -> None:
    rows = [_s("a", "epic-1:w", True, 10.0), _s("b", "epic-1:w", True, 20.0)]
    with pytest.raises(AmbiguousSessionError):
        resolve_over(rows, "epic-1:w")


def test_resolve_ignores_unnamed_rows() -> None:
    # A live-but-unnamed session (name is None) never matches a requested name.
    rows = [_s("a", None, True, 10.0), _s("b", "epic-1:w", False, 5.0)]
    result = resolve_over(rows, "epic-1:w")
    assert result is not None
    assert result.session_id == "b"


def test_resolve_idle_unknown_age_loses_to_known() -> None:
    rows = [_s("a", "epic-1:w", False, None), _s("b", "epic-1:w", False, 1.0)]
    result = resolve_over(rows, "epic-1:w")
    assert result is not None
    assert result.session_id == "b"


# --- ScrapeStore over the transcript/roster scrape ---


def _write_title(path: Path, sid: str, name: str) -> None:
    path.write_text(f'{{"type":"custom-title","customTitle":"{name}","sessionId":"{sid}"}}\n')


def test_scrape_store_lists_named_sessions(tmp_path: Path) -> None:
    claude = tmp_path / ".claude"
    slug = claude / "projects" / "-w"
    slug.mkdir(parents=True)
    _write_title(slug / "s1.jsonl", "s1", "epic-1:w")
    (claude / "sessions").mkdir()

    rows = ScrapeStore(claude).list_sessions()
    by_id = {r.session_id: r for r in rows}
    assert by_id["s1"].name == "epic-1:w"
    assert by_id["s1"].active is False


def test_store_has_no_rename() -> None:
    # Vergil writes into no transcript: neither the seam nor the scrape backend renames.
    assert not hasattr(SessionStore, "rename")
    assert not hasattr(ScrapeStore, "rename")


def test_roster_cwds_keeps_only_string_id_and_cwd() -> None:
    # An entry without a cwd, or with a non-string id, records no working directory.
    from vergil_tooling.lib.session_store import _roster_cwds

    roster: list[dict[str, object]] = [
        {"sessionId": "s1", "cwd": "/w"},
        {"sessionId": "s2"},
        {"sessionId": 4, "cwd": "/x"},
    ]
    assert _roster_cwds(roster) == {"s1": "/w"}


def test_scrape_store_surfaces_roster_cwd_and_active(tmp_path: Path) -> None:
    # A live session named only in the roster (no transcript yet) is surfaced
    # active, with the cwd the roster records.
    claude = tmp_path / ".claude"
    (claude / "projects").mkdir(parents=True)
    sessions = claude / "sessions"
    sessions.mkdir()
    (sessions / "100.json").write_text(
        '{"pid":100,"sessionId":"s1","name":"epic-9:w","cwd":"/work/repo",'
        '"updatedAt":1748000000000}'
    )

    import vergil_tooling.bin.vrg_vm_resolve_session as res

    monkey = pytest.MonkeyPatch()
    monkey.setattr(res, "_is_live", lambda _pid, _ps: True)
    try:
        rows = {r.session_id: r for r in ScrapeStore(claude).list_sessions()}
    finally:
        monkey.undo()
    assert rows["s1"].name == "epic-9:w"
    assert rows["s1"].cwd == "/work/repo"
    assert rows["s1"].active is True
    assert rows["s1"].last_active == 1748000000.0


def test_scrape_store_derives_idle_cwd_from_transcript(tmp_path: Path) -> None:
    # An idle session (no live roster entry) still reports its cwd, read from the
    # transcript, so --resume can derive that session's memory slug (#2607).
    claude = tmp_path / ".claude"
    slug = claude / "projects" / "-work-repo"
    slug.mkdir(parents=True)
    (slug / "s1.jsonl").write_text(
        '{"type":"user","cwd":"/work/repo","timestamp":"2026-05-02T00:00:00.000Z"}\n'
        '{"type":"custom-title","customTitle":"epic-1:w","sessionId":"s1"}\n'
    )
    (claude / "sessions").mkdir()

    rows = {r.session_id: r for r in ScrapeStore(claude).list_sessions()}
    assert rows["s1"].name == "epic-1:w"
    assert rows["s1"].active is False
    assert rows["s1"].cwd == "/work/repo"


def test_scrape_store_resolve_name_uses_resolve_over(tmp_path: Path) -> None:
    claude = tmp_path / ".claude"
    slug = claude / "projects" / "-w"
    slug.mkdir(parents=True)
    _write_title(slug / "s1.jsonl", "s1", "epic-1:w")
    (claude / "sessions").mkdir()

    store = ScrapeStore(claude)
    resolved = store.resolve_name("epic-1:w")
    assert resolved is not None
    assert resolved.session_id == "s1"
    assert store.resolve_name("nope:w") is None


# --- reserve_name: the eager name source that closes the --label race (#2654) ---


def _write_reservation(claude: Path, sid: str, name: str, created: float) -> None:
    """Hand-write a reservation file with a chosen createdAt (for TTL tests)."""
    reservations = claude / "vrg-session-reservations"
    reservations.mkdir(parents=True, exist_ok=True)
    (reservations / f"{sid}.json").write_text(
        json.dumps({"sessionId": sid, "name": name, "cwd": "/work/repo", "createdAt": created})
        + "\n"
    )


def test_reserved_name_resolves_before_transcript_or_roster(tmp_path: Path) -> None:
    # The core regression: a session that exists only as a reservation (claude has
    # not yet written its transcript custom-title or roster name) is still resolved,
    # so a rapid second --label sees the collision.
    claude = tmp_path / ".claude"
    (claude / "projects").mkdir(parents=True)
    (claude / "sessions").mkdir()

    store = ScrapeStore(claude)
    store.reserve_name("s1", "epic-1:w", "/work/repo")

    resolved = store.resolve_name("epic-1:w")
    assert resolved is not None
    assert resolved.session_id == "s1"
    assert resolved.active is False  # a reservation is never counted as live
    assert resolved.cwd == "/work/repo"  # recorded cwd stands in until registration


def test_reservation_only_session_is_not_materialized(tmp_path: Path) -> None:
    # #2669: a reservation-only session (claude has written no transcript) resolves
    # by name but is reported materialized=False, so the resume path re-enters it at
    # its id instead of `claude --resume`ing an id with no conversation.
    claude = tmp_path / ".claude"
    (claude / "projects").mkdir(parents=True)
    (claude / "sessions").mkdir()

    store = ScrapeStore(claude)
    store.reserve_name("s1", "adhoc-recheck:w", "/work/repo")

    resolved = store.resolve_name("adhoc-recheck:w")
    assert resolved is not None
    assert resolved.session_id == "s1"
    assert resolved.materialized is False


def test_session_with_transcript_is_materialized(tmp_path: Path) -> None:
    # The counterpart: a session claude has written a transcript for is reported
    # materialized=True, so the resume path uses `claude --resume <id>` (#2669).
    claude = tmp_path / ".claude"
    slug = claude / "projects" / "-w"
    slug.mkdir(parents=True)
    (claude / "sessions").mkdir()
    _write_title(slug / "s1.jsonl", "s1", "epic-1:w")

    resolved = ScrapeStore(claude).resolve_name("epic-1:w")
    assert resolved is not None
    assert resolved.materialized is True


def test_reservation_and_real_transcript_dedup_to_one_row(tmp_path: Path) -> None:
    # Because the reservation is keyed by the id claude adopts (--session-id), once
    # the real transcript appears the two are the SAME row — one session, the
    # authoritative transcript name winning — never a phantom duplicate.
    claude = tmp_path / ".claude"
    slug = claude / "projects" / "-w"
    slug.mkdir(parents=True)
    (claude / "sessions").mkdir()

    store = ScrapeStore(claude)
    store.reserve_name("s1", "epic-1:w", "/work/repo")
    _write_title(slug / "s1.jsonl", "s1", "epic-1:w")  # claude has now registered

    rows = [row for row in store.list_sessions() if row.session_id == "s1"]
    assert len(rows) == 1
    assert rows[0].name == "epic-1:w"


def test_reservation_swept_once_transcript_exists(tmp_path: Path) -> None:
    # A reservation is redundant once its transcript exists; the next reserve_name
    # sweeps it, so the directory never accumulates superseded reservations.
    claude = tmp_path / ".claude"
    slug = claude / "projects" / "-w"
    slug.mkdir(parents=True)
    (claude / "sessions").mkdir()

    store = ScrapeStore(claude)
    store.reserve_name("s1", "epic-1:w", "/work/repo")
    _write_title(slug / "s1.jsonl", "s1", "epic-1:w")
    store.reserve_name("s2", "epic-2:w", "/work/repo")  # triggers the sweep

    reservations = claude / "vrg-session-reservations"
    assert not (reservations / "s1.json").exists()  # superseded -> swept
    assert (reservations / "s2.json").exists()  # still bridging -> kept


def test_expired_reservation_is_ignored(tmp_path: Path) -> None:
    # A stale reservation whose session never materialized cannot pin a name
    # forever: past the TTL it is ignored by the read.
    claude = tmp_path / ".claude"
    (claude / "projects").mkdir(parents=True)
    (claude / "sessions").mkdir()
    _write_reservation(claude, "s1", "epic-1:w", created=0.0)  # epoch 0 -> long expired

    store = ScrapeStore(claude)
    assert store.resolve_name("epic-1:w") is None


def test_fresh_reservation_within_ttl_is_honored(tmp_path: Path) -> None:
    import time

    claude = tmp_path / ".claude"
    (claude / "projects").mkdir(parents=True)
    (claude / "sessions").mkdir()
    _write_reservation(claude, "s1", "epic-1:w", created=time.time() - _RESERVATION_TTL_SECONDS / 2)

    store = ScrapeStore(claude)
    resolved = store.resolve_name("epic-1:w")
    assert resolved is not None
    assert resolved.session_id == "s1"


def test_two_reservations_same_name_do_not_falsely_conflict_as_live(tmp_path: Path) -> None:
    # Reservations are idle rows, so two of them holding one name resolve to a
    # single session (still a collision) rather than raising the fail-loud
    # two-live-sessions error that is reserved for genuinely live duplicates.
    claude = tmp_path / ".claude"
    (claude / "projects").mkdir(parents=True)
    (claude / "sessions").mkdir()

    store = ScrapeStore(claude)
    store.reserve_name("s1", "epic-1:w", "/work/repo")
    store.reserve_name("s2", "epic-1:w", "/work/repo")

    resolved = store.resolve_name("epic-1:w")  # must not raise AmbiguousSessionError
    assert resolved is not None
    assert resolved.session_id in {"s1", "s2"}


def test_malformed_reservations_are_ignored(tmp_path: Path) -> None:
    # A valid-but-non-dict payload and a dict missing the required fields contribute
    # no rows and are left in place to age out. Unparseable files are a different
    # case: see test_unreadable_reservation_raises_naming_the_file.
    claude = tmp_path / ".claude"
    (claude / "projects").mkdir(parents=True)
    (claude / "sessions").mkdir()
    reservations = claude / "vrg-session-reservations"
    reservations.mkdir()
    (reservations / "list.json").write_text("[1, 2, 3]")
    (reservations / "nofields.json").write_text('{"sessionId": 5}')

    store = ScrapeStore(claude)
    assert store.list_sessions() == []  # nothing usable -> no rows
    assert store.resolve_name("epic-1:w") is None
    assert (reservations / "list.json").exists()
    assert (reservations / "nofields.json").exists()


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(b"{ not json", id="unparseable-json"),
        pytest.param(b"\xff\xfe\x00", id="not-utf8"),
    ],
)
def test_unreadable_reservation_raises_naming_the_file(tmp_path: Path, body: bytes) -> None:
    # A broken reservation must be reported, not dropped: listing fails loudly and
    # names the file, so a --label collision cannot hide behind a silent skip.
    claude = tmp_path / ".claude"
    (claude / "projects").mkdir(parents=True)
    (claude / "sessions").mkdir()
    reservations = claude / "vrg-session-reservations"
    reservations.mkdir()
    broken = reservations / "bad.json"
    broken.write_bytes(body)

    store = ScrapeStore(claude)
    with pytest.raises(UnreadableReservationError, match="bad.json"):
        store.list_sessions()
    with pytest.raises(UnreadableReservationError):
        store.resolve_name("epic-1:w")


def test_reserve_name_sweeps_unparseable_reservation(tmp_path: Path) -> None:
    # The write-time sweep in reserve_name deletes an unparseable reservation. This is
    # store-level only: the --label flow refuses before reserve_name runs, so there the
    # user must remove or repair the named file; listing does not recover by itself.
    claude = tmp_path / ".claude"
    (claude / "projects").mkdir(parents=True)
    (claude / "sessions").mkdir()
    reservations = claude / "vrg-session-reservations"
    reservations.mkdir()
    broken = reservations / "bad.json"
    broken.write_text("{ not json")

    store = ScrapeStore(claude)
    with pytest.raises(UnreadableReservationError, match="bad.json"):
        store.list_sessions()

    store.reserve_name("s1", "epic-1:w", "/w")
    assert not broken.exists()
    assert [row.session_id for row in store.list_sessions()] == ["s1"]


def test_unreadable_reservation_directory_raises(tmp_path: Path) -> None:
    # A directory named like a reservation is an OSError on read, not a parse error.
    claude = tmp_path / ".claude"
    (claude / "projects").mkdir(parents=True)
    (claude / "sessions").mkdir()
    (claude / "vrg-session-reservations" / "dir.json").mkdir(parents=True)

    with pytest.raises(UnreadableReservationError, match="dir.json"):
        ScrapeStore(claude).list_sessions()


def test_reservation_vanished_between_glob_and_read_is_skipped(tmp_path: Path) -> None:
    # A dangling symlink is listed by the glob but fails the read with
    # FileNotFoundError: the file was swept by a concurrent writer, so it is gone,
    # not broken, and listing carries on with the remaining reservations.
    import time

    claude = tmp_path / ".claude"
    (claude / "projects").mkdir(parents=True)
    (claude / "sessions").mkdir()
    reservations = claude / "vrg-session-reservations"
    reservations.mkdir()
    (reservations / "gone.json").symlink_to(tmp_path / "does-not-exist.json")
    _write_reservation(claude, "s1", "epic-1:w", created=time.time())

    assert [row.session_id for row in ScrapeStore(claude).list_sessions()] == ["s1"]


# --- session_trees: the transcript files of each session ---

SID = "11111111-1111-4111-8111-111111111111"
SID_B = "22222222-2222-4222-8222-222222222222"


def _live(tmp_path: Path) -> Path:
    live = tmp_path / "home" / ".claude" / "projects"
    live.mkdir(parents=True)
    return live


def _write_session(project: Path, sid: str = SID, name: str = "org:repo") -> None:
    project.mkdir(exist_ok=True)
    (project / f"{sid}.jsonl").write_text(
        json.dumps(
            {"type": "custom-title", "customTitle": name, "timestamp": "2026-05-01T00:00:00Z"}
        )
        + "\n"
        + json.dumps({"type": "user", "timestamp": "2026-05-02T00:00:00Z"})
        + "\n"
    )


def test_session_trees_lists_files_and_facts(tmp_path: Path) -> None:
    live = _live(tmp_path)
    project = live / "slug"
    _write_session(project)
    (project / SID / "subagents").mkdir(parents=True)
    (project / SID / "subagents" / "a.jsonl").write_text("{}\n")
    (project / SID / "tool.txt").write_text("t")
    trees, skips = session_trees(live)
    assert skips == []
    (tree,) = trees
    assert tree.session_id == SID
    assert tree.name == "org:repo"
    assert tree.project_dir == project
    assert tree.files == (
        Path(f"{SID}.jsonl"),
        Path(f"{SID}/subagents/a.jsonl"),
        Path(f"{SID}/tool.txt"),
    )
    assert tree.dirs == (Path(SID), Path(f"{SID}/subagents"))
    assert tree.first_ts == datetime.datetime(2026, 5, 1, tzinfo=datetime.UTC).timestamp()
    assert tree.last_ts == datetime.datetime(2026, 5, 2, tzinfo=datetime.UTC).timestamp()


def test_session_trees_skips(tmp_path: Path) -> None:
    live = _live(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.jsonl").write_text("secret")
    project = live / "slug"
    _write_session(project, SID)
    (project / SID_B).mkdir()  # a folder with no transcript beside it
    (project / "33333333-3333-4333-8333-333333333333.jsonl").symlink_to(outside / "secret.jsonl")
    (project / "notes.jsonl").write_text("n")
    (project / "..jsonl").write_text("n")
    (project / "stray.txt").write_text("n")
    (project / "memory.txt").write_text("n")

    _write_session(project, "44444444-4444-4444-8444-444444444444")
    (project / "44444444-4444-4444-8444-444444444444" / "d").mkdir(parents=True)
    (project / "44444444-4444-4444-8444-444444444444" / "d" / "link").symlink_to(outside)
    (project / "44444444-4444-4444-8444-444444444444" / "fifo").parent.mkdir(exist_ok=True)
    os.mkfifo(project / "44444444-4444-4444-8444-444444444444" / "fifo")

    trees, skips = session_trees(live)
    assert [t.session_id for t in trees] == [SID]
    assert all(f.parts[0] in {f"{SID}.jsonl"} or f.parts[0] == SID for t in trees for f in t.files)
    skipped = {s.path.name: s.reason for s in skips}
    assert set(skipped) == {
        SID_B,
        "33333333-3333-4333-8333-333333333333.jsonl",
        "notes.jsonl",
        "..jsonl",
        "stray.txt",
        "memory.txt",
        "link",
        "fifo",
    }
    assert "symbolic link" in skipped["link"]
    assert "non-regular" in skipped["fifo"]
    assert (outside / "secret.jsonl").read_text() == "secret"


def test_session_trees_skips_stray_entries_of_the_store(tmp_path: Path) -> None:
    live = _live(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (live / "linked").symlink_to(outside)
    (live / "file.txt").write_text("x")
    trees, skips = session_trees(live)
    assert trees == []
    assert {s.path.name for s in skips} == {"linked", "file.txt"}


def test_session_trees_from_real_live_store(tmp_path: Path) -> None:
    live = _live(tmp_path)
    _write_session(live / "slug")
    vm_home = tmp_path / "vm-home" / ".claude"
    vm_home.mkdir(parents=True)
    (vm_home / "projects").symlink_to(live)
    trees, _ = session_trees(live)
    assert [t.session_id for t in trees] == [SID]

    # The VM's own ~/.claude/projects is a symlink, so it is refused, never read as empty.
    with pytest.raises(SharedPathsError):
        session_trees(vm_home / "projects")
    with pytest.raises(SharedPathsError):
        session_trees(tmp_path / "absent")
    plain = tmp_path / "plain"
    plain.write_text("x")
    with pytest.raises(SharedPathsError):
        session_trees(plain)


def test_session_trees_ignores_memory(tmp_path: Path) -> None:
    live = _live(tmp_path)
    project = live / "slug"
    _write_session(project)
    (project / "memory").mkdir()
    (project / "memory" / "MEMORY.md").write_text("m")
    (project / "memory" / "link").symlink_to(tmp_path)
    (project / "unknown").mkdir()
    trees, skips = session_trees(live)
    assert [t.session_id for t in trees] == [SID]
    assert [s.path.name for s in skips] == ["unknown"]


def test_session_trees_reports_a_symlinked_memory(tmp_path: Path) -> None:
    live = _live(tmp_path)
    project = live / "slug"
    project.mkdir()
    (project / "memory").symlink_to(tmp_path)
    _, skips = session_trees(live)
    assert [s.path.name for s in skips] == ["memory"]


def test_session_trees_timestamps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    live = _live(tmp_path)
    project = live / "slug"
    project.mkdir()
    (project / f"{SID}.jsonl").write_text('{"type":"summary"}\n')
    (tree,) = session_trees(live)[0]
    assert tree.last_ts is None
    assert tree.first_ts is None
    assert tree.name == ""

    from vergil_tooling.bin import vrg_vm_resolve_session as res

    def broken(fh: object) -> float | None:
        msg = "io error"
        raise OSError(msg)

    monkeypatch.setattr(res, "_last_activity_from", broken)
    with pytest.raises(OSError, match="io error"):
        session_trees(live)


def test_session_trees_dir_swapped_while_listing_is_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    live = _live(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    project = live / "slug"
    _write_session(project)
    (project / SID / "d").mkdir(parents=True)
    real_lstat = store._lstat

    def swapping(dir_fd: int, name: str) -> os.stat_result | None:
        result = real_lstat(dir_fd, name)
        if name == "d":
            (project / SID / "d").rmdir()
            (project / SID / "d").symlink_to(outside)
        return result

    monkeypatch.setattr(store, "_lstat", swapping)
    trees, skips = session_trees(live)
    assert trees == []
    assert [s.path.name for s in skips] == [SID]


def test_is_session_id() -> None:
    assert store.is_session_id(SID)
    assert not store.is_session_id("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa".upper())
    assert not store.is_session_id(".")
    assert not store.is_session_id("notes")


def test_session_trees_entries_that_vanish_while_listing_are_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    live = _live(tmp_path)
    project = live / "slug"
    _write_session(project)
    (project / SID / "d").mkdir(parents=True)
    real_list = store.list_dir

    def with_ghost(fd: int) -> list[str]:
        return [*real_list(fd), "zz-ghost"]

    monkeypatch.setattr(store, "list_dir", with_ghost)
    trees, skips = session_trees(live)
    assert [t.session_id for t in trees] == [SID]
    assert skips == []


def test_session_trees_project_swapped_while_listing_is_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    live = _live(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    project = live / "slug"
    _write_session(project)
    real_lstat = store._lstat

    def swapping(dir_fd: int, name: str) -> os.stat_result | None:
        result = real_lstat(dir_fd, name)
        if name == "slug":
            (project / f"{SID}.jsonl").unlink()
            project.rmdir()
            project.symlink_to(outside)
        return result

    monkeypatch.setattr(store, "_lstat", swapping)
    trees, skips = session_trees(live)
    assert trees == []
    assert [s.path.name for s in skips] == ["slug"]
