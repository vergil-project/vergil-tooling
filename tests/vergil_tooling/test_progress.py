"""Tests for vergil_tooling.lib.progress."""

from __future__ import annotations

import argparse
import io
import os
import re
import signal
import subprocess
import sys
import threading
from typing import TYPE_CHECKING
from unittest.mock import MagicMock, patch

import pytest
from rich.spinner import Spinner
from rich.text import Text

from vergil_tooling.lib import progress
from vergil_tooling.lib.progress import PipelineError, Stage, StageResult

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

_MOD = "vergil_tooling.lib.progress"


def test_stage_defaults() -> None:
    stage = Stage("audit", lambda ctx: None, mode="fail_fast")
    assert stage.skip_flag is None


def test_pipeline_error_message_single() -> None:
    failures = [StageResult("build-images", "failed", 4.0, "boom")]
    err = PipelineError(failures)
    assert str(err) == "1 stage failed (build-images)"
    assert err.failures == failures


def test_pipeline_error_message_plural() -> None:
    failures = [
        StageResult("a", "failed", 1.0, "x"),
        StageResult("b", "failed", 2.0, "y"),
    ]
    assert str(PipelineError(failures)) == "2 stages failed (a, b)"


def test_format_elapsed_seconds() -> None:
    assert progress.format_elapsed(3.21) == "3.2s"


def test_format_elapsed_minutes() -> None:
    assert progress.format_elapsed(61) == "1m01s"


def test_format_total() -> None:
    assert progress.format_total(61) == "01:01"
    assert progress.format_total(58) == "00:58"


def test_is_github_actions_true(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert progress.is_github_actions() is True


def test_is_github_actions_false() -> None:
    assert progress.is_github_actions() is False


def test_detect_format_tty() -> None:
    with patch("sys.stdout") as mock_stdout:
        mock_stdout.isatty.return_value = True
        assert progress.detect_format() == "rich"


def test_detect_format_gha(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    with patch("sys.stdout") as mock_stdout:
        mock_stdout.isatty.return_value = False
        assert progress.detect_format() == "gha"


def test_detect_format_plain() -> None:
    with patch("sys.stdout") as mock_stdout:
        mock_stdout.isatty.return_value = False
        assert progress.detect_format() == "plain"


def test_runlog_creates_timestamped_file(tmp_path: Path) -> None:
    log = progress.RunLog("vrg-release", tmp_path)
    assert log.path.parent == tmp_path / ".vergil"
    assert log.path.name.startswith("vrg-release-")
    assert log.path.name.endswith(".log")
    log.close()


def test_runlog_write_strips_ansi(tmp_path: Path) -> None:
    log = progress.RunLog("vrg-release", tmp_path)
    log.write("\x1b[32mgreen\x1b[0m line")
    log.close()
    assert log.path.read_text() == "green line\n"


def test_runlog_header_is_the_first_line(tmp_path: Path) -> None:
    log = progress.RunLog("vrg-release", tmp_path, header="vrg-release: vergil-tooling 9.9.9")
    log.write("next")
    log.close()
    assert log.path.read_text() == "vrg-release: vergil-tooling 9.9.9\nnext\n"


def test_tooling_version_line_names_the_installed_version() -> None:
    with patch(_MOD + ".metadata.version", return_value="2.1.400") as version:
        line = progress.tooling_version_line("vrg-submit-pr")
    assert line == "vrg-submit-pr: vergil-tooling 2.1.400"
    version.assert_called_once_with("vergil-tooling")


def test_runlog_prunes_to_retain_count(tmp_path: Path) -> None:
    log_dir = tmp_path / ".vergil"
    log_dir.mkdir()
    for i in range(25):
        (log_dir / f"vrg-release-20260101-{i:06d}.log").write_text("old")
    (log_dir / "vrg-validate-20260101-000000.log").write_text("other command")
    log = progress.RunLog("vrg-release", tmp_path)
    log.close()
    release_logs = sorted(log_dir.glob("vrg-release-*.log"))
    assert len(release_logs) == progress.LOG_RETAIN
    # newest survives, oldest pruned, other commands untouched
    assert log.path in release_logs
    assert (log_dir / "vrg-validate-20260101-000000.log").exists()
    assert not (log_dir / "vrg-release-20260101-000000.log").exists()


def _results_mixed() -> list[StageResult]:
    return [
        StageResult("audit", "skipped", 0.0, "skipped via --skip-audit"),
        StageResult("changelog", "ok", 3.2),
        StageResult("build-images", "failed", 65.0, "docker build exited 1"),
    ]


def test_build_summary_with_failures(tmp_path: Path) -> None:
    text = progress.build_summary("release 2.1.2", _results_mixed(), 61.0, tmp_path / "x.log")
    assert "⚠  warnings (non-fatal):" in text
    assert "audit — skipped via --skip-audit" in text
    assert "✗  failures:" in text
    assert "build-images — docker build exited 1" in text
    assert "release 2.1.2 completed with errors  (total: 01:01)" in text
    assert "PipelineError: 1 stage failed (build-images) · exit 1" in text
    assert str(tmp_path / "x.log") in text


def test_build_summary_success(tmp_path: Path) -> None:
    text = progress.build_summary(
        "release 2.1.2", [StageResult("changelog", "ok", 3.2)], 58.0, tmp_path / "x.log"
    )
    assert "✓  release 2.1.2 complete  (total: 00:58)" in text
    assert "PipelineError" not in text


def test_build_summary_success_label_overrides_completion_line(tmp_path: Path) -> None:
    text = progress.build_summary(
        "vrg-release",
        [StageResult("changelog", "ok", 3.2)],
        58.0,
        tmp_path / "x.log",
        success_label="vrg-release v2.1.44",
    )
    assert "✓  vrg-release v2.1.44 complete  (total: 00:58)" in text


def test_build_summary_success_label_not_used_on_failure(tmp_path: Path) -> None:
    """A failed run never claims the version was released."""
    text = progress.build_summary(
        "vrg-release",
        _results_mixed(),
        61.0,
        tmp_path / "x.log",
        success_label="vrg-release v2.1.44",
    )
    assert "vrg-release completed with errors  (total: 01:01)" in text
    assert "v2.1.44" not in text


def test_plain_renderer_lifecycle() -> None:
    out = io.StringIO()
    r = progress.PlainRenderer(out)
    r.start_stage("audit")
    r.stage_line("checking things")
    r.end_stage(StageResult("audit", "ok", 2.1))
    r.end_stage(StageResult("docs", "skipped", 0.0, "skipped via --skip-docs"))
    r.summary("SUMMARY")
    r.close()
    text = out.getvalue()
    assert "→ audit  starting..." in text
    assert "checking things" in text
    assert "✓ audit  2.1s" in text
    assert "⚠ docs — skipped via --skip-docs" in text
    assert "SUMMARY" in text


def test_gha_renderer_groups_and_error() -> None:
    out = io.StringIO()
    r = progress.GhaRenderer(out)
    r.start_stage("audit")
    r.stage_line("checking")
    r.end_stage(StageResult("audit", "failed", 2.0, "boom"))
    r.summary("SUMMARY")
    r.close()
    text = out.getvalue()
    assert "::group::audit\n" in text
    assert "checking\n" in text
    assert "::endgroup::\n" in text
    assert "::error title=audit failed::boom" in text
    assert "SUMMARY" in text


def _rich_renderer() -> tuple[progress.RichRenderer, io.StringIO]:
    out = io.StringIO()
    return progress.RichRenderer(out, window=2, force_terminal=True), out


def test_rich_renderer_lifecycle_and_window() -> None:
    r, out = _rich_renderer()
    r.start_stage("build")
    for i in range(5):
        r.stage_line(f"line {i}")
    assert list(r._tail) == ["line 3", "line 4"]  # window of 2
    r.end_stage(StageResult("build", "ok", 2.1))
    assert r._active is None
    assert not r._tail
    r.summary("SUMMARY TEXT")
    r.close()
    assert "SUMMARY TEXT" in out.getvalue()
    assert "build" in out.getvalue()


def test_rich_renderer_window_zero_streams() -> None:
    out = io.StringIO()
    r = progress.RichRenderer(out, window=0, force_terminal=True)
    r.start_stage("build")
    r.stage_line("streamed line")
    r.end_stage(StageResult("build", "ok", 1.0))
    r.summary("S")
    r.close()
    assert "streamed line" in out.getvalue()


def _auto_renderer(height: int) -> progress.RichRenderer:
    out = io.StringIO()
    return progress.RichRenderer(out, window=None, force_terminal=True, width=80, height=height)


def _rendered_tail_lines(r: progress.RichRenderer) -> list[str]:
    """Extract the dim tail lines from the current renderable (after the spinner)."""
    parts = list(r._renderable().renderables)
    spinner_idx = next(i for i, p in enumerate(parts) if isinstance(p, Spinner))
    return [part.plain for part in parts[spinner_idx + 1 :] if isinstance(part, Text)]


def test_rich_renderer_auto_window_caps_on_tall_terminal() -> None:
    r = _auto_renderer(height=100)
    r.start_stage("build")
    for i in range(progress.AUTO_WINDOW_CAP + 20):
        r.stage_line(f"line {i}")
    tail = _rendered_tail_lines(r)
    assert len(tail) == progress.AUTO_WINDOW_CAP
    # most recent lines, not the oldest
    assert tail[-1].strip() == f"line {progress.AUTO_WINDOW_CAP + 19}"
    r.close()


def test_rich_renderer_auto_window_fits_short_terminal() -> None:
    r = _auto_renderer(height=24)
    for name in ("one", "two", "three"):
        r.end_stage(StageResult(name, "ok", 1.0))
    r.start_stage("build")
    for i in range(50):
        r.stage_line(f"line {i}")
    # height − completed(3) − spinner(1) − margin = visible
    expected = 24 - 3 - 1 - progress.AUTO_WINDOW_MARGIN
    assert len(_rendered_tail_lines(r)) == expected
    r.close()


def test_rich_renderer_auto_window_shrinks_as_stages_complete() -> None:
    r = _auto_renderer(height=24)
    r.start_stage("first")
    for i in range(50):
        r.stage_line(f"line {i}")
    before = len(_rendered_tail_lines(r))
    r.end_stage(StageResult("first", "ok", 1.0))
    r.start_stage("second")
    for i in range(50):
        r.stage_line(f"line {i}")
    after = len(_rendered_tail_lines(r))
    assert after == before - 1
    r.close()


def test_rich_renderer_auto_window_floor_on_degenerate_terminal() -> None:
    r = _auto_renderer(height=4)
    r.start_stage("build")
    for i in range(50):
        r.stage_line(f"line {i}")
    assert len(_rendered_tail_lines(r)) == progress.AUTO_WINDOW_FLOOR
    r.close()


def test_rich_renderer_auto_buffers_only_up_to_cap() -> None:
    r = _auto_renderer(height=100)
    assert r._tail.maxlen == progress.AUTO_WINDOW_CAP
    r.close()


def _physical_height(r: progress.RichRenderer) -> int:
    """Rows the current renderable actually occupies, after wrapping."""
    lines = r._console.render_lines(r._renderable(), r._console.options, pad=False)
    return len(lines)


def test_rich_renderer_long_lines_do_not_overflow_viewport() -> None:
    """Regression (#1517): streamed lines longer than the console width — e.g.
    CI-check rows ending in ~95-char job URLs — must not wrap to multiple
    physical rows.

    The auto-window budgets *logical* lines, but Rich's LiveRender measures
    *physical* rows. Wrapped lines push the live block past the viewport, Rich
    ellipsis-crops it to the full viewport height, and a full-viewport block
    scrolls the terminal on every repaint — leaking duplicated top rows (the
    repeated ``✓ audit`` lines seen in vrg-release)."""
    height = 30
    out = io.StringIO()
    r = progress.RichRenderer(out, window=None, force_terminal=True, width=100, height=height)
    for name in ("audit", "preflight", "prepare", "merge-release", "confirm-main"):
        r.end_stage(StageResult(name, "ok", 3.3))
    r.start_stage("back-merge-bump")
    long = (
        "quality / typecheck / 3.14\tpass\t25s\t"
        "https://github.com/vergil-project/vergil-tooling/actions/runs/27133407446/job/80079745066"
    )
    for _ in range(200):  # saturate the tail with would-be-wrapping lines
        r.stage_line(long)
    # Each line occupies exactly one row, so the block stays within the viewport
    # and Rich never has to crop/scroll it.
    expected_rows = len(r._completed) + 1 + min(r._visible_window(), len(r._tail))
    assert _physical_height(r) == expected_rows
    assert _physical_height(r) <= height
    r.close()


def test_rich_renderer_completed_status_line_does_not_wrap() -> None:
    """A completed-stage line with a long error must occupy one physical row,
    not wrap and inflate the block height (#1517)."""
    out = io.StringIO()
    r = progress.RichRenderer(out, window=None, force_terminal=True, width=60, height=24)
    r.end_stage(StageResult("build-images", "failed", 4.0, "x" * 200))
    r.start_stage("next")
    assert _physical_height(r) == len(r._completed) + 1  # completed row + spinner
    r.close()


class _FakeRenderer:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def start_stage(self, name: str) -> None:
        pass

    def stage_line(self, line: str) -> None:
        self.lines.append(line)

    def end_stage(self, result: StageResult) -> None:
        pass

    def summary(self, text: str) -> None:
        pass

    def close(self) -> None:
        pass


def _fake_session(tmp_path: Path) -> tuple[_FakeRenderer, progress.RunLog]:
    renderer = _FakeRenderer()
    log = progress.RunLog("test-cmd", tmp_path)
    progress._session = progress._Session(renderer=renderer, log=log)
    return renderer, log


def test_emit_without_session_prints(capsys: pytest.CaptureFixture[str]) -> None:
    progress._session = None
    progress.emit("hello")
    assert capsys.readouterr().out == "hello\n"


def test_emit_with_session_routes_to_renderer_and_log(tmp_path: Path) -> None:
    renderer, log = _fake_session(tmp_path)
    try:
        progress.emit("\x1b[31mred\x1b[0m line")
    finally:
        progress._session = None
        log.close()
    assert renderer.lines == ["\x1b[31mred\x1b[0m line"]  # raw to renderer
    assert log.path.read_text() == "red line\n"  # stripped in log


def test_emit_writer_buffers_partial_lines(tmp_path: Path) -> None:
    renderer, log = _fake_session(tmp_path)
    try:
        w = progress._EmitWriter()
        w.write("par")
        w.write("tial\nsecond\nthi")
        w.flush()  # flushes the partial third line
    finally:
        progress._session = None
        log.close()
    assert renderer.lines == ["partial", "second", "thi"]


def test_run_streams_lines_to_session(tmp_path: Path) -> None:
    renderer, log = _fake_session(tmp_path)
    try:
        rc = progress.run(
            (sys.executable, "-c", "import sys; print('out1'); print('err1', file=sys.stderr)")
        )
    finally:
        progress._session = None
        log.close()
    assert rc == 0
    assert "out1" in renderer.lines
    assert "err1" in renderer.lines


def test_run_raises_with_captured_output(tmp_path: Path) -> None:
    progress._session = None
    code = "import sys; print('so long'); print('bad', file=sys.stderr); sys.exit(3)"
    with pytest.raises(subprocess.CalledProcessError) as excinfo:
        progress.run((sys.executable, "-c", code))
    assert excinfo.value.returncode == 3
    assert "so long" in excinfo.value.output
    assert "bad" in excinfo.value.stderr


def test_run_check_false_returns_code() -> None:
    progress._session = None
    rc = progress.run((sys.executable, "-c", "import sys; sys.exit(2)"), check=False)
    assert rc == 2


def test_run_writes_every_output_line_to_the_transcript() -> None:
    progress._session = None
    transcript = io.StringIO()
    code = "import sys; print('out1'); print('err1', file=sys.stderr); sys.exit(1)"
    rc = progress.run((sys.executable, "-c", code), check=False, transcript=transcript)
    assert rc == 1
    assert sorted(transcript.getvalue().splitlines()) == ["err1", "out1"]


def test_run_raises_a_transcript_write_error_once_the_command_exits() -> None:
    progress._session = None

    class _Full(io.StringIO):
        def write(self, s: str) -> int:
            msg = "disk full"
            raise OSError(msg)

    with pytest.raises(OSError, match="disk full"):
        progress.run(
            (sys.executable, "-c", "print('a'); print('b')"), check=False, transcript=_Full()
        )


def test_run_stdin_devnull_gives_child_eof() -> None:
    """Issue #1470: ``stdin=subprocess.DEVNULL`` reaches the child, which
    sees immediate EOF instead of inheriting (and potentially blocking on)
    the parent's stdin."""
    progress._session = None
    code = "import sys; sys.exit(0 if sys.stdin.read() == '' else 1)"
    rc = progress.run((sys.executable, "-c", code), check=False, stdin=subprocess.DEVNULL)
    assert rc == 0


def _args(**skips: bool) -> argparse.Namespace:
    return argparse.Namespace(output_window=5, output_format="plain", **skips)


def _pipeline(tmp_path: Path, stages: list[Stage], args: argparse.Namespace) -> int:
    return progress.run_pipeline(
        None, stages, command="test-cmd", label="test", args=args, repo_root=tmp_path
    )


def test_pipeline_success_exit_zero(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    calls: list[str] = []
    stages = [
        Stage("one", lambda ctx: calls.append("one"), mode="fail_fast"),
        Stage("two", lambda ctx: calls.append("two"), mode="fail_defer"),
    ]
    assert _pipeline(tmp_path, stages, _args()) == 0
    assert calls == ["one", "two"]
    out = capsys.readouterr().out
    assert "✓  test complete" in out


def test_pipeline_stage_print_is_captured(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    stages = [Stage("noisy", lambda ctx: print("deep print"), mode="fail_defer")]
    _pipeline(tmp_path, stages, _args())
    assert "deep print" in capsys.readouterr().out
    logs = list((tmp_path / ".vergil").glob("test-cmd-*.log"))
    assert len(logs) == 1
    assert "deep print" in logs[0].read_text()


def _boom(ctx: object) -> None:
    msg = "boom"
    raise RuntimeError(msg)


def test_pipeline_fail_defer_continues(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    calls: list[str] = []
    stages = [
        Stage("bad", _boom, mode="fail_defer"),
        Stage("after", lambda ctx: calls.append("after"), mode="fail_defer"),
    ]
    assert _pipeline(tmp_path, stages, _args()) == 1
    assert calls == ["after"]
    out = capsys.readouterr().out
    assert "✗  failures:" in out
    assert "bad — RuntimeError: boom" in out


def test_pipeline_fail_fast_stops(tmp_path: Path) -> None:
    calls: list[str] = []
    stages = [
        Stage("bad", _boom, mode="fail_fast"),
        Stage("after", lambda ctx: calls.append("after"), mode="fail_fast"),
    ]
    assert _pipeline(tmp_path, stages, _args()) == 1
    assert calls == []


def test_pipeline_success_label_resolved_after_stages(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The success label is read at summary time, so a stage can supply it."""
    state: dict[str, str] = {}
    stages = [Stage("one", lambda ctx: state.update(v="2.1.44"), mode="fail_fast")]
    rc = progress.run_pipeline(
        None,
        stages,
        command="test-cmd",
        label="test",
        success_label=lambda: f"test v{state['v']}" if "v" in state else None,
        args=_args(),
        repo_root=tmp_path,
    )
    assert rc == 0
    assert "✓  test v2.1.44 complete" in capsys.readouterr().out


def test_pipeline_success_label_none_keeps_plain_label(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    stages = [Stage("one", lambda ctx: None, mode="fail_fast")]
    rc = progress.run_pipeline(
        None,
        stages,
        command="test-cmd",
        label="test",
        success_label=lambda: None,
        args=_args(),
        repo_root=tmp_path,
    )
    assert rc == 0
    assert "✓  test complete" in capsys.readouterr().out


def test_pipeline_warn_does_not_affect_exit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    stages = [Stage("meh", _boom, mode="warn")]
    assert _pipeline(tmp_path, stages, _args()) == 0
    assert "⚠  warnings (non-fatal):" in capsys.readouterr().out


def test_mark_warn_downgrades_normal_stage_to_warn(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A stage that returns normally but calls mark_warn is recorded ⚠, not ✓,
    with the reason on its status row — and the run still exits 0."""
    stages = [
        Stage(
            "confirm",
            lambda ctx: progress.mark_warn("publish deferred: docker-publish"),
            mode="fail_defer",
        ),
    ]
    assert _pipeline(tmp_path, stages, _args()) == 0
    out = capsys.readouterr().out
    assert "⚠ confirm" in out
    assert "publish deferred: docker-publish" in out
    assert "✓ confirm" not in out


def test_mark_warn_is_isolated_between_stages(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A warn marked in one stage does not leak into a later clean stage."""
    stages = [
        Stage("dirty", lambda ctx: progress.mark_warn("deferred"), mode="fail_defer"),
        Stage("clean", lambda ctx: None, mode="fail_defer"),
    ]
    assert _pipeline(tmp_path, stages, _args()) == 0
    out = capsys.readouterr().out
    assert "⚠ dirty" in out
    assert "✓ clean" in out


def test_mark_warn_recorded_in_log(tmp_path: Path) -> None:
    """The downgraded stage is logged as warn with its reason for the full log."""
    stages = [
        Stage(
            "confirm", lambda ctx: progress.mark_warn("publish deferred: docs"), mode="fail_defer"
        ),
    ]
    _pipeline(tmp_path, stages, _args())
    log_text = next((tmp_path / ".vergil").glob("test-cmd-*.log")).read_text()
    assert "confirm: warn (publish deferred: docs)" in log_text


def test_mark_warn_without_session_is_noop() -> None:
    """Calling mark_warn outside a running pipeline is a harmless no-op."""
    progress.mark_warn("nothing is listening")  # must not raise


def test_note_shown_on_ok_stage_and_logged(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A note set by a stage that returns normally rides on its ✓ line and in the log."""
    stages = [
        Stage("open", lambda ctx: progress.note("PR #12 auto-merge on"), mode="fail_defer"),
        Stage("plain", lambda ctx: None, mode="fail_defer"),
    ]
    assert _pipeline(tmp_path, stages, _args()) == 0
    out = capsys.readouterr().out
    assert re.search(r"^✓ open  \d+\.\ds — PR #12 auto-merge on$", out, re.MULTILINE)
    # The note does not leak into the next stage.
    assert re.search(r"^✓ plain  \d+\.\ds$", out, re.MULTILINE)
    log_text = next((tmp_path / ".vergil").glob("test-cmd-*.log")).read_text()
    assert "=== open: ok (PR #12 auto-merge on, " in log_text


def test_note_yields_to_a_warning(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A stage that is marked with mark_warn shows its warning, not its note."""

    def _both(_ctx: object) -> None:
        progress.note("did a thing")
        progress.mark_warn("but deferred")

    _pipeline(tmp_path, [Stage("s", _both, mode="fail_defer")], _args())
    out = capsys.readouterr().out
    assert "⚠ s" in out
    assert "but deferred" in out
    assert "did a thing" not in out


def test_note_without_session_is_noop() -> None:
    progress.note("nothing is listening")  # must not raise


def test_log_only_reaches_the_log_and_not_the_terminal(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    stages = [Stage("quiet", lambda ctx: progress.log_only("for the log alone"), mode="fail_defer")]
    assert _pipeline(tmp_path, stages, _args()) == 0
    assert "for the log alone" not in capsys.readouterr().out
    log_text = next((tmp_path / ".vergil").glob("test-cmd-*.log")).read_text()
    assert "=== quiet: started ===\nfor the log alone\n=== quiet: ok (" in log_text


def test_log_only_without_session_is_noop(capsys: pytest.CaptureFixture[str]) -> None:
    progress.log_only("nothing is listening")  # must not raise
    assert capsys.readouterr().out == ""


def _stage_failed(_ctx: object) -> None:
    raise progress.StageFailedError("no PR opened: the push was refused")


def test_stage_failed_error_reason_has_no_type_prefix(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """StageFailedError fails the stage with its message alone as the reason."""
    assert _pipeline(tmp_path, [Stage("pr", _stage_failed, mode="fail_defer")], _args()) == 1
    out = capsys.readouterr().out
    assert re.search(r"^✗ pr  \d+\.\ds — no PR opened: the push was refused$", out, re.MULTILINE)
    assert "StageFailedError:" not in out


def test_failure_exit_none_names_no_exit_status(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = progress.run_pipeline(
        None,
        [Stage("bad", _boom, mode="fail_defer")],
        command="test-cmd",
        label="test",
        args=_args(),
        repo_root=tmp_path,
        failure_exit=None,
    )
    assert rc == 1
    out = capsys.readouterr().out
    assert "PipelineError: 1 stage failed (bad)\n" in out
    assert "· exit" not in out


def test_build_summary_names_the_given_failure_exit(tmp_path: Path) -> None:
    text = progress.build_summary("x", _results_mixed(), 1.0, tmp_path / "x.log", failure_exit=3)
    assert "PipelineError: 1 stage failed (build-images) · exit 3" in text


def test_pipeline_skip_flag(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    calls: list[str] = []
    stages = [
        Stage("audit", lambda ctx: calls.append("audit"), mode="fail_fast", skip_flag="skip_audit"),
        Stage("after", lambda ctx: calls.append("after"), mode="fail_defer"),
    ]
    assert _pipeline(tmp_path, stages, _args(skip_audit=True)) == 0
    assert calls == ["after"]  # audit never ran
    assert "audit — skipped via --skip-audit" in capsys.readouterr().out


def _exit_one(ctx: object) -> None:
    raise SystemExit(1)


def test_pipeline_systemexit_is_stage_failure(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A stage calling sys.exit() is a recorded failure, not a silent process exit."""
    calls: list[str] = []
    stages = [
        Stage("bad", _exit_one, mode="fail_defer"),
        Stage("after", lambda ctx: calls.append("after"), mode="fail_defer"),
    ]
    assert _pipeline(tmp_path, stages, _args()) == 1
    assert calls == ["after"]
    out = capsys.readouterr().out
    assert "bad — SystemExit: 1" in out


def _interrupt(ctx: object) -> None:
    raise KeyboardInterrupt


def test_pipeline_interrupt_exits_130(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    calls: list[str] = []
    stages = [
        Stage("slow", _interrupt, mode="fail_defer"),
        Stage("after", lambda ctx: calls.append("after"), mode="fail_defer"),
    ]
    assert _pipeline(tmp_path, stages, _args()) == 130
    assert calls == []
    out = capsys.readouterr().out
    assert "slow — interrupted" in out
    assert "full log →" in out


def _signal_self(signum: int) -> Callable[[object], None]:
    return lambda ctx: os.kill(os.getpid(), signum)


@pytest.mark.parametrize(
    ("signum", "signame", "code"),
    [(signal.SIGTERM, "SIGTERM", 143), (signal.SIGHUP, "SIGHUP", 129)],
)
def test_pipeline_signal_exits_128_plus_signum(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    signum: int,
    signame: str,
    code: int,
) -> None:
    before = {sig: signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGHUP)}
    calls: list[str] = []
    stages = [
        Stage("slow", _signal_self(signum), mode="fail_defer"),
        Stage("after", lambda ctx: calls.append("after"), mode="fail_defer"),
    ]
    assert _pipeline(tmp_path, stages, _args()) == code
    assert calls == []
    out = capsys.readouterr().out
    assert f"slow — terminated by {signame}" in out
    assert "full log →" in out
    logs = list((tmp_path / ".vergil").glob("test-cmd-*.log"))
    assert len(logs) == 1
    assert f"=== slow: interrupted (terminated by {signame}) ===" in logs[0].read_text()
    # The stage handlers are gone once the run has finished.
    assert {sig: signal.getsignal(sig) for sig in before} == before


@pytest.mark.parametrize(
    ("signum", "signame", "code"),
    [(signal.SIGTERM, "SIGTERM", 143), (signal.SIGHUP, "SIGHUP", 129)],
)
def test_pipeline_signal_between_stages_still_summarizes(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    signum: int,
    signame: str,
    code: int,
) -> None:
    before = {sig: signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGHUP)}
    calls: list[str] = []
    stages = [
        Stage("one", lambda ctx: calls.append("one"), mode="fail_defer"),
        Stage("two", lambda ctx: calls.append("two"), mode="fail_defer"),
    ]
    # The signal lands in the renderer's start_stage for the second stage, which
    # runs outside that stage's own try, between the two stages.
    original_start_stage = progress.PlainRenderer.start_stage

    def start_stage(self: progress.PlainRenderer, name: str) -> None:
        if name == "two":
            os.kill(os.getpid(), signum)
        original_start_stage(self, name)

    monkeypatch.setattr(progress.PlainRenderer, "start_stage", start_stage)
    assert _pipeline(tmp_path, stages, _args()) == code
    assert calls == ["one"]
    out = capsys.readouterr().out
    assert "✓ one" in out
    # The summary names the stop and that the run did not finish, never "complete".
    assert f"interrupted (terminated by {signame}): the run did not complete" in out
    assert "test complete" not in out
    assert "full log →" in out
    # The stage handlers are gone once the run has finished.
    assert {sig: signal.getsignal(sig) for sig in before} == before


def test_pipeline_interrupt_between_stages_names_the_stop(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    stages = [Stage("one", lambda ctx: calls.append("one"), mode="fail_defer")]
    original_start_stage = progress.PlainRenderer.start_stage

    def start_stage(self: progress.PlainRenderer, name: str) -> None:
        if name == "one":
            raise KeyboardInterrupt
        original_start_stage(self, name)

    monkeypatch.setattr(progress.PlainRenderer, "start_stage", start_stage)
    assert _pipeline(tmp_path, stages, _args()) == 130
    assert calls == []
    out = capsys.readouterr().out
    assert "✗  test interrupted: the run did not complete" in out
    assert "test complete" not in out


@pytest.mark.skipif(not hasattr(signal, "pthread_sigmask"), reason="needs pthread_sigmask")
@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGHUP])
def test_defer_stop_signals_holds_a_signal_until_the_block_ends(signum: int) -> None:
    delivered: list[int] = []
    previous = signal.signal(signum, lambda sig, _frame: delivered.append(sig))
    mask_before = signal.pthread_sigmask(signal.SIG_BLOCK, set())
    try:
        with progress.defer_stop_signals():
            signal.pthread_kill(threading.get_ident(), signum)
            inside = list(delivered)
        after = list(delivered)
        mask_after = signal.pthread_sigmask(signal.SIG_BLOCK, set())
    finally:
        signal.signal(signum, signal.SIG_DFL if previous is None else previous)
    assert inside == []
    assert after == [signum]
    assert mask_after == mask_before


def test_block_stage_signals_here_is_a_no_op_without_pthread_sigmask(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delattr(signal, "pthread_sigmask")
    progress._block_stage_signals_here()


def test_defer_stop_signals_is_a_plain_yield_without_pthread_sigmask(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delattr(signal, "pthread_sigmask")
    ran: list[str] = []
    with progress.defer_stop_signals():
        ran.append("block")
    assert ran == ["block"]


@pytest.mark.skipif(not hasattr(signal, "pthread_sigmask"), reason="needs pthread_sigmask")
def test_pump_thread_blocks_the_stage_signals(monkeypatch: pytest.MonkeyPatch) -> None:
    # emit runs on the pump thread that reads the child's output, so the mask
    # read there is the one a pump thread has for its whole life.
    masks: list[frozenset[int]] = []

    def record_mask(_line: str) -> None:
        masks.append(frozenset(signal.pthread_sigmask(signal.SIG_BLOCK, set())))

    monkeypatch.setattr(progress, "emit", record_mask)
    mask_before = signal.pthread_sigmask(signal.SIG_BLOCK, set())
    assert progress.run((sys.executable, "-c", "print('out1')")) == 0
    assert masks
    for mask in masks:
        assert {int(signum) for signum in progress._STAGE_SIGNALS} <= mask
    # The calling thread's own mask is not changed by the pump threads.
    assert signal.pthread_sigmask(signal.SIG_BLOCK, set()) == mask_before


# A fresh interpreter has no threads but the main one and the blocking worker, so
# the kernel's only choices for a process-directed signal are the two of them.
_PROCESS_DIRECTED_SCRIPT = """
import os, signal, sys, threading
from vergil_tooling.lib import progress

signum = int(sys.argv[1])
delivered = []
signal.signal(signum, lambda sig, _frame: delivered.append(sig))
ready = threading.Event()
release = threading.Event()

def other_thread():
    progress._block_stage_signals_here()
    ready.set()
    release.wait()

worker = threading.Thread(target=other_thread, daemon=True)
worker.start()
ready.wait()
with progress.defer_stop_signals():
    os.kill(os.getpid(), signum)
    inside = list(delivered)
after = list(delivered)
release.set()
worker.join()
print(inside, after)
"""


@pytest.mark.skipif(not hasattr(signal, "pthread_sigmask"), reason="needs pthread_sigmask")
@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGHUP])
def test_defer_stop_signals_holds_a_process_directed_signal(signum: int) -> None:
    done = subprocess.run(
        [sys.executable, "-c", _PROCESS_DIRECTED_SCRIPT, str(signum)],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    # Not delivered while the block runs, though the kernel offered it to the
    # other thread; delivered once the block has ended.
    assert done.stdout.strip() == f"[] [{int(signum)}]"


def test_pipeline_installs_no_signal_handler_off_main_thread(tmp_path: Path) -> None:
    seen: list[object] = []
    stages = [
        Stage("one", lambda ctx: seen.append(signal.getsignal(signal.SIGTERM)), mode="fail_fast")
    ]
    before = signal.getsignal(signal.SIGTERM)
    codes: list[int] = []
    worker = threading.Thread(target=lambda: codes.append(_pipeline(tmp_path, stages, _args())))
    worker.start()
    worker.join()
    assert codes == [0]
    assert seen == [before]


def test_pipeline_traceback_in_log(tmp_path: Path) -> None:
    stages = [Stage("bad", _boom, mode="fail_defer")]
    _pipeline(tmp_path, stages, _args())
    log = next((tmp_path / ".vergil").glob("test-cmd-*.log"))
    assert "Traceback" in log.read_text()


class _DetailedError(Exception):
    """Exception carrying a verbose ``detail`` attribute, like ReleaseError."""

    def __init__(self) -> None:
        self.detail = "actions.permissions: expected='selected', actual='all'"
        super().__init__("Repository configuration is non-compliant.")


def _boom_with_detail(ctx: object) -> None:
    raise _DetailedError


def test_pipeline_writes_exception_detail_to_log(tmp_path: Path) -> None:
    """A failing stage's exception ``detail`` is recorded in the full log so
    the real reason survives where the summary's 'full log →' pointer sends
    the user (issue #1691)."""
    stages = [Stage("audit", _boom_with_detail, mode="fail_fast")]
    _pipeline(tmp_path, stages, _args())
    log_text = next((tmp_path / ".vergil").glob("test-cmd-*.log")).read_text()
    assert "actions.permissions: expected='selected', actual='all'" in log_text


def test_pipeline_detail_kept_out_of_one_line_status(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The verbose detail goes to the log, not the one-line failure summary."""
    stages = [Stage("audit", _boom_with_detail, mode="fail_fast")]
    _pipeline(tmp_path, stages, _args())
    out = capsys.readouterr().out
    assert "audit — _DetailedError: Repository configuration is non-compliant." in out
    assert "expected='selected'" not in out


def test_add_progress_args_generates_flags() -> None:
    parser = argparse.ArgumentParser()
    stages = [Stage("audit", lambda ctx: None, mode="fail_fast", skip_flag="skip_audit")]
    progress.add_progress_args(parser, stages)
    args = parser.parse_args(["--skip-audit", "--output-window", "3"])
    assert args.skip_audit is True
    assert args.output_window == 3
    assert args.output_format is None
    args = parser.parse_args([])
    assert args.skip_audit is False
    assert args.output_window is None  # auto-size to terminal height


def test_add_progress_args_rejects_skip_on_non_fail_fast() -> None:
    parser = argparse.ArgumentParser()
    stages = [Stage("docs", lambda ctx: None, mode="fail_defer", skip_flag="skip_docs")]
    with pytest.raises(ValueError, match="skip_flag is only supported on fail_fast stages"):
        progress.add_progress_args(parser, stages)


def test_gha_renderer_ok_stage_no_error_annotation() -> None:
    out = io.StringIO()
    r = progress.GhaRenderer(out)
    r.start_stage("lint")
    r.end_stage(StageResult("lint", "ok", 1.0))
    r.close()
    text = out.getvalue()
    assert "::endgroup::" in text
    assert "::error" not in text


def test_rich_renderer_close_without_summary_stops_live() -> None:
    out = io.StringIO()
    r = progress.RichRenderer(out, window=2, force_terminal=True)
    r.start_stage("build")
    r.close()  # live still started — close() must stop it
    assert r._live.is_started is False


def test_make_renderer_selects_by_format() -> None:
    out = io.StringIO()
    rich_renderer = progress._make_renderer("rich", out, 5)
    assert isinstance(rich_renderer, progress.RichRenderer)
    rich_renderer.close()
    auto_renderer = progress._make_renderer("rich", out, None)
    assert isinstance(auto_renderer, progress.RichRenderer)
    auto_renderer.close()
    assert isinstance(progress._make_renderer("gha", out, 5), progress.GhaRenderer)
    plain = progress._make_renderer("plain", out, 5)
    assert isinstance(plain, progress.PlainRenderer)
    assert not isinstance(plain, progress.GhaRenderer)


def test_run_keyboard_interrupt_terminates_child() -> None:
    progress._session = None
    fake_proc = MagicMock()
    fake_proc.stdout = io.StringIO("")
    fake_proc.stderr = io.StringIO("")
    fake_proc.wait.side_effect = [KeyboardInterrupt, 130]
    with (
        patch(_MOD + ".subprocess.Popen", return_value=fake_proc),
        pytest.raises(KeyboardInterrupt),
    ):
        progress.run(("sleep", "60"))
    fake_proc.terminate.assert_called_once_with()
    assert fake_proc.wait.call_count == 2


# --- status blocks and the standalone stage (issue #4694) ---------------------------


_BLOCK_A = ["Watch status after 0m00s:", "  #1  checks pending (2)", "  0 merged, 1 pending"]
_BLOCK_B = ["Watch status after 0m15s:", "  #1  merged", "  1 merged, 0 pending"]


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_plain_renderer_status_block_prints_changes_and_heartbeats() -> None:
    out = io.StringIO()
    clock = _Clock()
    r = progress.PlainRenderer(out, clock=clock)
    r.start_stage("watch")
    # The first block is printed whatever *changed* says.
    r.stage_status(_BLOCK_A, changed=False, heartbeat="beat 1")
    # Unchanged and within the heartbeat interval: nothing.
    clock.now += progress.STATUS_HEARTBEAT_SECS - 1
    r.stage_status(_BLOCK_A, changed=False, heartbeat="beat 2")
    # Unchanged, the interval up: the heartbeat line alone.
    clock.now += 1
    r.stage_status(_BLOCK_A, changed=False, heartbeat="beat 3")
    # The heartbeat restarts the interval.
    clock.now += 10
    r.stage_status(_BLOCK_A, changed=False, heartbeat="beat 4")
    # A change prints the whole block at once.
    clock.now += 1
    r.stage_status(_BLOCK_B, changed=True, heartbeat="beat 5")
    assert out.getvalue() == "\n".join(
        ["→ watch  starting...", "", *_BLOCK_A, "beat 3", "", *_BLOCK_B, ""]
    )


def test_plain_renderer_status_block_restarts_with_each_stage() -> None:
    out = io.StringIO()
    r = progress.PlainRenderer(out, clock=_Clock())
    r.start_stage("one")
    r.stage_status(_BLOCK_A, changed=True, heartbeat="beat")
    r.start_stage("two")
    r.stage_status(_BLOCK_A, changed=False, heartbeat="beat")
    assert out.getvalue().count(_BLOCK_A[0]) == 2


def test_gha_renderer_status_block_is_append_only() -> None:
    out = io.StringIO()
    r = progress.GhaRenderer(out, clock=_Clock())
    r.start_stage("watch")
    r.stage_status(_BLOCK_A, changed=True, heartbeat="beat")
    r.stage_status(_BLOCK_A, changed=False, heartbeat="beat")
    r.stage_status(_BLOCK_B, changed=True, heartbeat="beat")
    text = out.getvalue()
    assert text.count("Watch status after") == 2
    assert "beat" not in text


def _rendered_plain(r: progress.RichRenderer) -> list[str]:
    return [part.plain for part in r._renderable().renderables if isinstance(part, Text)]


def test_rich_renderer_status_block_redraws_in_place() -> None:
    r = _auto_renderer(height=40)
    r.start_stage("watch")
    r.stage_status(_BLOCK_A, changed=True, heartbeat="beat")
    r.stage_line("https://github.com/o/r/pull/1: merged")
    r.stage_status(_BLOCK_B, changed=True, heartbeat="beat")
    rendered = _rendered_plain(r)
    # The block replaced the last one, between the spinner and the rolling window.
    assert rendered == [
        *(f"   {line}" for line in _BLOCK_B),
        "   https://github.com/o/r/pull/1: merged",
    ]
    r.stage_status(_BLOCK_B, changed=False, heartbeat="beat")
    assert "beat" not in " ".join(_rendered_plain(r))
    r.close()


def test_rich_renderer_status_block_collapses_with_its_stage() -> None:
    r = _auto_renderer(height=40)
    r.start_stage("watch")
    r.stage_status(_BLOCK_A, changed=True, heartbeat="beat")
    r.end_stage(StageResult("watch", "ok", 192.0, note="4 merged, 0 failed"))
    assert _rendered_plain(r) == ["✓ watch  3m12s — 4 merged, 0 failed"]
    r.start_stage("close-refs")
    assert _rendered_plain(r) == ["✓ watch  3m12s — 4 merged, 0 failed"]
    r.close()


def test_rich_renderer_auto_window_leaves_room_for_the_status_block() -> None:
    r = _auto_renderer(height=24)
    r.start_stage("watch")
    before = r._visible_window()
    r.stage_status(_BLOCK_A, changed=True, heartbeat="beat")
    assert r._visible_window() == before - len(_BLOCK_A)
    r.close()


def test_status_line_shows_a_note() -> None:
    assert progress._status_line(StageResult("watch", "ok", 2.0, note="2 merged")) == (
        "✓ watch  2.0s — 2 merged"
    )
    result = StageResult("watch", "warn", 2.0, "1 merged, 1 failed")
    assert progress._status_line(result) == "⚠ watch  2.0s — 1 merged, 1 failed"


class _StatusRenderer(_FakeRenderer):
    def __init__(self) -> None:
        super().__init__()
        self.blocks: list[tuple[list[str], bool, str]] = []

    def stage_status(self, lines: list[str], *, changed: bool, heartbeat: str) -> None:
        self.blocks.append((list(lines), changed, heartbeat))


def test_status_block_with_session_logs_changes_with_a_timestamp(tmp_path: Path) -> None:
    renderer = _StatusRenderer()
    log = progress.RunLog("test-cmd", tmp_path)
    progress._session = progress._Session(renderer=renderer, log=log)
    try:
        progress.status_block(_BLOCK_A, changed=True, heartbeat="beat")
        progress.status_block(_BLOCK_A, changed=False, heartbeat="beat")
        progress.status_block(_BLOCK_B, changed=True, heartbeat="beat")
    finally:
        progress._session = None
        log.close()
    # The renderer sees every update; the log only the changes.
    assert [changed for _, changed, _ in renderer.blocks] == [True, False, True]
    lines = log.path.read_text().splitlines()
    assert len(lines) == 2 * (1 + len(_BLOCK_A))
    assert re.fullmatch(
        r"\[\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d\] status changed:", lines[0]
    )
    assert lines[1:4] == _BLOCK_A
    assert lines[4].endswith("] status changed:")
    assert lines[5:] == _BLOCK_B


def test_status_block_without_session_prints_changes_only(
    capsys: pytest.CaptureFixture[str],
) -> None:
    progress._session = None
    progress.status_block(_BLOCK_A, changed=True, heartbeat="beat")
    progress.status_block(_BLOCK_A, changed=False, heartbeat="beat")
    assert capsys.readouterr().out == "\n" + "".join(f"{line}\n" for line in _BLOCK_A)


def _stage_args(fmt: str = "plain") -> argparse.Namespace:
    return argparse.Namespace(output_window=None, output_format=fmt)


def test_run_stage_returns_its_value_and_keeps_the_log_open(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    log = progress.RunLog("test-cmd", tmp_path)

    def fn() -> list[str]:
        print("https://github.com/o/r/pull/1: merged")
        progress.status_block(_BLOCK_B, changed=True, heartbeat="beat")
        return ["merged"]

    value = progress.run_stage(
        "watch", fn, args=_stage_args(), log=log, describe=lambda v: ("ok", f"{len(v)} merged")
    )
    log.write("after the stage")
    log.close()
    assert value == ["merged"]
    assert progress._session is None
    out = capsys.readouterr().out
    assert out.startswith("→ watch  starting...\nhttps://github.com/o/r/pull/1: merged\n")
    assert "\n".join(_BLOCK_B) in out
    assert re.search(r"✓ watch  \d+\.\ds — 1 merged\n", out)
    # No pipeline summary: the caller prints what comes next.
    assert "complete" not in out
    text = log.path.read_text()
    assert "=== watch: started ===" in text
    assert "https://github.com/o/r/pull/1: merged" in text
    assert "=== watch: ok (1 merged, " in text
    assert text.endswith("after the stage\n")


def test_run_stage_warn(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    log = progress.RunLog("test-cmd", tmp_path)
    try:
        progress.run_stage(
            "watch",
            lambda: 1,
            args=_stage_args(),
            log=log,
            describe=lambda _: ("warn", "0 merged, 1 failed"),
        )
    finally:
        log.close()
    assert re.search(r"⚠ watch  \d+\.\ds — 0 merged, 1 failed\n", capsys.readouterr().out)


def test_run_stage_failure_is_shown_and_raised(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    log = progress.RunLog("test-cmd", tmp_path)

    def fn() -> None:
        raise RuntimeError("reading the PR failed")

    try:
        with pytest.raises(RuntimeError, match="reading the PR failed"):
            progress.run_stage(
                "watch", fn, args=_stage_args(), log=log, describe=lambda _: ("ok", "")
            )
    finally:
        log.close()
    assert progress._session is None
    out = capsys.readouterr().out
    assert re.search(r"✗ watch  \d+\.\ds — RuntimeError: reading the PR failed\n", out)
    text = log.path.read_text()
    assert "=== watch: failed (RuntimeError: reading the PR failed) ===" in text
    assert "Traceback" in text


def test_run_stage_interrupt_is_shown_and_raised(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    log = progress.RunLog("test-cmd", tmp_path)

    def fn() -> None:
        raise KeyboardInterrupt

    try:
        with pytest.raises(KeyboardInterrupt):
            progress.run_stage(
                "watch", fn, args=_stage_args(), log=log, describe=lambda _: ("ok", "")
            )
    finally:
        log.close()
    assert progress._session is None
    assert "✗ watch" in capsys.readouterr().out
    assert "=== watch: interrupted ===" in log.path.read_text()


@pytest.mark.parametrize(
    ("signum", "signame", "code"),
    [(signal.SIGTERM, "SIGTERM", 143), (signal.SIGHUP, "SIGHUP", 129)],
)
def test_run_stage_signal_is_shown_logged_and_raised(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    signum: int,
    signame: str,
    code: int,
) -> None:
    before = {sig: signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGHUP)}
    log = progress.RunLog("test-cmd", tmp_path)

    def fn() -> None:
        os.kill(os.getpid(), signum)

    try:
        with pytest.raises(progress.TerminatedBySignal) as info:
            progress.run_stage(
                "watch", fn, args=_stage_args(), log=log, describe=lambda _: ("ok", "")
            )
    finally:
        log.close()
    assert info.value.signum == signum
    assert progress.interrupt_exit_code(info.value) == code
    assert progress._session is None
    # The stage line names the stop, and the log records it with its signal.
    out = capsys.readouterr().out
    assert re.search(rf"✗ watch  \d+\.\ds — terminated by {signame}\n", out)
    assert f"=== watch: interrupted (terminated by {signame}) ===" in log.path.read_text()
    # The stage handlers are gone once the stage has ended.
    assert {sig: signal.getsignal(sig) for sig in before} == before


def test_run_stage_on_a_tty_ends_on_its_collapsed_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(
        progress,
        "_make_renderer",
        lambda fmt, o, window: progress.RichRenderer(
            o, window, force_terminal=True, width=80, height=24
        ),
    )
    log = progress.RunLog("test-cmd", tmp_path)

    def fn() -> int:
        progress.status_block(_BLOCK_A, changed=True, heartbeat="beat")
        progress.status_block(_BLOCK_B, changed=True, heartbeat="beat")
        return 0

    try:
        progress.run_stage(
            "watch", fn, args=_stage_args("rich"), log=log, describe=lambda _: ("ok", "1 merged")
        )
    finally:
        log.close()
    # The live display's last frame, left on the terminal, is the collapsed line alone.
    last_frame = progress._ANSI_RE.sub("", out.getvalue()).rstrip("\n").split("\n")
    assert re.fullmatch(r"✓ watch  \d+\.\ds — 1 merged", last_frame[-1])


def test_pipeline_writes_to_a_given_log_and_leaves_it_open(tmp_path: Path) -> None:
    log = progress.RunLog("test-cmd", tmp_path)
    log.write("from the watch")
    stages = [Stage("one", lambda ctx: print("in one"), mode="fail_fast")]
    rc = progress.run_pipeline(
        None, stages, command="test-cmd", label="test", args=_args(), repo_root=tmp_path, log=log
    )
    log.write("after the pipeline")
    log.close()
    assert rc == 0
    assert list(tmp_path.joinpath(".vergil").glob("test-cmd-*.log")) == [log.path]
    text = log.path.read_text()
    assert text.startswith("from the watch\n=== one: started ===\nin one\n")
    assert f"full log → {log.path}" in text
    assert text.endswith("after the pipeline\n")
