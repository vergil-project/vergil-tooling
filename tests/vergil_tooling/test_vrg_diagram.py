"""Tests for the ``vrg-diagram`` command (``bin/vrg_diagram.py``)."""

from __future__ import annotations

import stat
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import MagicMock, patch

import pytest

from vergil_tooling.bin import vrg_diagram

if TYPE_CHECKING:
    from collections.abc import Iterator

_MOD = "vergil_tooling.bin.vrg_diagram"


@pytest.fixture
def in_container() -> Iterator[MagicMock]:
    with patch(_MOD + ".in_dev_container", return_value=True) as mock:
        assert isinstance(mock, MagicMock)
        yield mock


def _git_repo(path: Path) -> None:
    subprocess.run(["git", "-C", str(path), "init", "-q"], check=True, capture_output=True)  # noqa: S603, S607


def test_render_outside_container_exits_1(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with patch(_MOD + ".in_dev_container", return_value=False):
        assert vrg_diagram.main(["render"]) == 1
    err = capsys.readouterr().err
    assert "vrg-container-run" in err


def test_render_with_no_sources_exits_1(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    in_container: MagicMock,
) -> None:
    _git_repo(tmp_path)
    monkeypatch.chdir(tmp_path)

    assert vrg_diagram.main(["render"]) == 1
    assert "no .d2 source found" in capsys.readouterr().err


def test_render_outside_a_repo_exits_1(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    in_container: MagicMock,
) -> None:
    not_a_repo = tmp_path / "plain"
    not_a_repo.mkdir()
    monkeypatch.chdir(not_a_repo)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))

    assert vrg_diagram.main(["render"]) == 1
    assert "ERROR: git failed" in capsys.readouterr().err


def test_render_default_renders_every_discovered_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    in_container: MagicMock,
) -> None:
    _git_repo(tmp_path)
    (tmp_path / "context.d2").write_text("a -> b\n")
    monkeypatch.chdir(tmp_path)

    assert vrg_diagram.main(["render"]) == 0
    assert (tmp_path / "context.svg").read_text().startswith("<?xml")
    assert str(tmp_path / "context.svg") in capsys.readouterr().out


def test_render_named_paths_exit_0(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    in_container: MagicMock,
) -> None:
    source = tmp_path / "flow.d2"
    source.write_text("a -> b\n")

    assert vrg_diagram.main(["render", str(source)]) == 0
    assert (tmp_path / "flow.svg").exists()
    assert capsys.readouterr().err == ""


def test_render_reports_each_problem_and_exits_1(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    in_container: MagicMock,
) -> None:
    good = tmp_path / "good.d2"
    good.write_text("a -> b\n")
    bad = tmp_path / "bad.d2"
    bad.write_text("a -> {\n")
    missing = tmp_path / "missing.d2"

    assert vrg_diagram.main(["render", str(bad), str(good), str(missing)]) == 1

    err = capsys.readouterr().err
    assert f"ERROR: {bad}: d2 failed" in err
    assert f"ERROR: {missing}: no such source file" in err
    assert (tmp_path / "good.svg").exists()
    assert not (tmp_path / "bad.svg").exists()


_HEADER = "| Task | Repo | Kind | What | Group | Blocked by |"
_SEPARATOR = "|---|---|---|---|---|---|"
_START = "<!-- vrg-diagram:task-graph -->"
_END = "<!-- /vrg-diagram:task-graph -->"


def _plan_text(second_group: str = "-") -> str:
    return "\n".join(
        [
            "# Plan",
            "",
            "## Delivery",
            "",
            _HEADER,
            _SEPARATOR,
            "| 1 | `vergil-project/vergil-tooling` | task | One | - | - |",
            f"| 2 | `vergil-project/vergil-tooling` | task | Two | {second_group} | 1 |",
            "",
        ]
    )


def test_task_graph_rewrites_plan_in_place(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plan = tmp_path / "plan.md"
    plan.write_text(_plan_text(), encoding="utf-8")

    assert vrg_diagram.main(["task-graph", str(plan)]) == 0

    text = plan.read_text(encoding="utf-8")
    assert "    n1 --> n2" in text
    assert text.count(_START) == 1
    assert text.count(_END) == 1
    assert capsys.readouterr().err == ""

    # A second run over the same plan changes nothing.
    assert vrg_diagram.main(["task-graph", str(plan)]) == 0
    assert plan.read_text(encoding="utf-8") == text


def test_task_graph_refusal_names_rule_and_line_and_leaves_plan(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plan = tmp_path / "plan.md"
    original = _plan_text(second_group="")
    plan.write_text(original, encoding="utf-8")

    assert vrg_diagram.main(["task-graph", str(plan)]) == 1

    err = capsys.readouterr().err
    assert f"ERROR: {plan}:8: a table cell must not be empty" in err
    assert plan.read_text(encoding="utf-8") == original


def test_task_graph_works_outside_the_dev_container(tmp_path: Path) -> None:
    plan = tmp_path / "plan.md"
    plan.write_text(_plan_text(), encoding="utf-8")

    with patch(_MOD + ".in_dev_container", return_value=False) as mock:
        assert vrg_diagram.main(["task-graph", str(plan)]) == 0

    mock.assert_not_called()
    assert _START in plan.read_text(encoding="utf-8")


def test_task_graph_missing_plan_exits_1(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plan = tmp_path / "absent.md"

    assert vrg_diagram.main(["task-graph", str(plan)]) == 1
    assert f"ERROR: {plan}: cannot read the plan" in capsys.readouterr().err
    assert not plan.exists()


def test_task_graph_unreadable_plan_exits_1(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plan = tmp_path / "binary.md"
    plan.write_bytes(b"\xff\xfe\x00 not text")

    assert vrg_diagram.main(["task-graph", str(plan)]) == 1
    assert f"ERROR: {plan}: cannot read the plan" in capsys.readouterr().err


def test_task_graph_write_failure_exits_1(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plan = tmp_path / "plan.md"
    original = _plan_text()
    plan.write_text(original, encoding="utf-8")

    with patch.object(Path, "write_text", side_effect=OSError("disk full")):
        assert vrg_diagram.main(["task-graph", str(plan)]) == 1

    assert f"ERROR: {plan}: cannot write the plan: disk full" in capsys.readouterr().err
    assert plan.read_text(encoding="utf-8") == original


def test_task_graph_success_leaves_no_temp_file_and_keeps_mode(
    tmp_path: Path,
) -> None:
    plan = tmp_path / "plan.md"
    plan.write_text(_plan_text(), encoding="utf-8")
    plan.chmod(0o640)

    assert vrg_diagram.main(["task-graph", str(plan)]) == 0

    assert _START in plan.read_text(encoding="utf-8")
    assert stat.S_IMODE(plan.stat().st_mode) == 0o640
    assert sorted(entry.name for entry in tmp_path.iterdir()) == ["plan.md"]


def test_task_graph_write_failure_keeps_plan_byte_identical_and_no_temp(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plan = tmp_path / "plan.md"
    original = _plan_text()
    plan.write_bytes(original.encode("utf-8"))

    with patch.object(Path, "write_text", side_effect=OSError("disk full")):
        assert vrg_diagram.main(["task-graph", str(plan)]) == 1

    assert f"ERROR: {plan}: cannot write the plan: disk full" in capsys.readouterr().err
    assert plan.read_bytes() == original.encode("utf-8")
    assert sorted(entry.name for entry in tmp_path.iterdir()) == ["plan.md"]


def test_task_graph_replace_failure_keeps_plan_byte_identical_and_no_temp(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plan = tmp_path / "plan.md"
    original = _plan_text()
    plan.write_bytes(original.encode("utf-8"))

    with patch.object(Path, "replace", side_effect=OSError("rename refused")):
        assert vrg_diagram.main(["task-graph", str(plan)]) == 1

    assert f"ERROR: {plan}: cannot write the plan: rename refused" in capsys.readouterr().err
    assert plan.read_bytes() == original.encode("utf-8")
    assert sorted(entry.name for entry in tmp_path.iterdir()) == ["plan.md"]
