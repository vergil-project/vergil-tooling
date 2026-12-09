"""The strict ty gate: its rules, command, version parse and the ruff selection.

The gate's constants live in :mod:`vergil_tooling.lib.ty_gate`; the rule names
it raises are checked against the snapshot files under ``data/ty``. The last
tests run the real tools (ty, and ruff under the gate's own flags) on a tiny
project, to prove the flags behave as the plan says.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from typing import TYPE_CHECKING

import pytest

from vergil_tooling.lib import ty_gate
from vergil_tooling.lib.languages import CheckKind, language_commands
from vergil_tooling.lib.ty_gate import (
    ANN_RULES,
    TY_MINIMUM_VERSION,
    TY_RAISED_RULES,
    TyVersionError,
    parse_ty_version,
    ty_check_argv,
)
from vergil_tooling.lib.ty_rule_snapshot import SNAPSHOT_DIR, snapshot_path

if TYPE_CHECKING:
    from pathlib import Path


def _snapshot_names(version: tuple[int, int, int]) -> set[str]:
    text = snapshot_path(".".join(str(part) for part in version), SNAPSHOT_DIR).read_text(
        encoding="utf-8"
    )
    return {line for line in text.splitlines() if line and not line.startswith("#")}


def test_raised_rules_exist_in_minimum_snapshot() -> None:
    assert snapshot_path("1.3.0", SNAPSHOT_DIR).is_file()
    names = _snapshot_names(TY_MINIMUM_VERSION)
    assert len(TY_RAISED_RULES) == 15
    assert len(set(TY_RAISED_RULES)) == len(TY_RAISED_RULES)
    missing = [rule for rule in TY_RAISED_RULES if rule not in names]
    assert missing == []


def test_renames_exist_in_their_snapshot() -> None:
    for version, old, new in ty_gate.TY_RULE_RENAMES:
        names = _snapshot_names(version)
        if new is not None:
            assert new in names, (version, new)
        assert old not in names, (version, old)


def test_ty_check_argv_exact() -> None:
    assert ty_check_argv((1, 3, 0)) == [
        "ty",
        "check",
        "--error-on-warning",
        "--config",
        "analysis.respect-type-ignore-comments=false",
        "--error",
        "blanket-ignore-comment",
        "--error",
        "disjoint-cast",
        "--error",
        "division-by-zero",
        "--error",
        "dynamic-function-decorator-return",
        "--error",
        "invalid-legacy-positional-parameter",
        "--error",
        "mismatched-enum-name",
        "--error",
        "mismatched-namedtuple-name",
        "--error",
        "mismatched-sentinel-name",
        "--error",
        "missing-type-argument",
        "--error",
        "possibly-missing-attribute",
        "--error",
        "possibly-missing-import",
        "--error",
        "possibly-unresolved-reference",
        "--error",
        "unsound-return",
        "--error",
        "unsound-yield",
        "--error",
        "unsupported-dynamic-base",
        "src",
        "tests",
    ]


def test_ty_check_argv_applies_renames(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        ty_gate,
        "TY_RULE_RENAMES",
        (
            ((1, 4, 0), "unsound-yield", "unsound-yield-renamed"),
            ((1, 4, 0), "disjoint-cast", None),
        ),
    )
    old = ty_check_argv((1, 3, 0))
    assert ["--error", "unsound-yield"] in [old[i : i + 2] for i in range(len(old))]
    assert ["--error", "disjoint-cast"] in [old[i : i + 2] for i in range(len(old))]

    new = ty_check_argv((1, 4, 0))
    pairs = [new[i : i + 2] for i in range(len(new))]
    assert ["--error", "unsound-yield-renamed"] in pairs
    assert ["--error", "unsound-yield"] not in pairs
    assert ["--error", "disjoint-cast"] not in pairs
    assert new[-2:] == ["src", "tests"]


def test_parse_ty_version() -> None:
    assert parse_ty_version("ty 1.3.0 (abc123 2026-11-30)") == (1, 3, 0)
    assert parse_ty_version("ty 1.3.0") == (1, 3, 0)
    assert parse_ty_version("ty 1.3.0\nextra line") == (1, 3, 0)


@pytest.mark.parametrize("text", ["", "ty", "ruff 1.3.0", "ty 1.3", "x ty 1.3.0"])
def test_parse_ty_version_rejects_other_text(text: str) -> None:
    with pytest.raises(TyVersionError):
        parse_ty_version(text)


def test_python_typecheck_is_the_ty_command_alone() -> None:
    cmds = language_commands("python", CheckKind.TYPECHECK)
    assert cmds == [ty_check_argv(TY_MINIMUM_VERSION)]


def test_python_lint_ruff_check_commands_extend_select_the_ann_rules() -> None:
    cmds = language_commands("python", CheckKind.LINT)
    checks = [c for c in cmds if c[:2] == ["ruff", "check"]]
    assert len(checks) == 2
    for cmd in checks:
        assert "--extend-select" in cmd
        assert cmd[cmd.index("--extend-select") + 1] == ",".join(ANN_RULES)


def test_ann_rules_are_the_eight_annotation_codes() -> None:
    assert ANN_RULES == (
        "ANN001",
        "ANN002",
        "ANN003",
        "ANN201",
        "ANN202",
        "ANN204",
        "ANN205",
        "ANN206",
    )


def _ty_available() -> bool:
    return shutil.which("ty") is not None


@pytest.mark.skipif(not _ty_available(), reason="ty not installed in this environment")
def test_type_ignore_does_not_suppress(tmp_path: Path) -> None:
    """With the gate's flags a ``# type: ignore`` no longer hides a diagnostic."""
    (tmp_path / "bad.py").write_text('x: int = "a"  # type: ignore\n', encoding="utf-8")
    argv = ty_check_argv(TY_MINIMUM_VERSION)
    argv = [*argv[:-2], "bad.py"]
    result = subprocess.run(argv, cwd=tmp_path, capture_output=True, text=True, check=False)
    assert result.returncode != 0, result.stdout + result.stderr
    assert "invalid-assignment" in result.stdout + result.stderr


def _ruff_check_argv(*paths: str) -> list[str]:
    """The gate's ``ruff check`` command, with its path arguments replaced by *paths*."""
    (cmd,) = [
        c
        for c in language_commands("python", CheckKind.LINT)
        if c[:2] == ["ruff", "check"] and "--output-format=json" not in c
    ]
    return [arg for arg in cmd if arg not in ("src/", "tests/")] + list(paths)


def _ruff_codes(cwd: Path, *paths: str) -> set[str]:
    result = subprocess.run(
        [*_ruff_check_argv(*paths), "--output-format=json"],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    findings = json.loads(result.stdout or "[]")
    return {finding["code"] for finding in findings}


@pytest.mark.skipif(shutil.which("ruff") is None, reason="ruff not installed")
def test_extend_select_keeps_select_all(tmp_path: Path) -> None:
    """Under ``select = ["ALL"]``, ``--extend-select`` narrows nothing: ERA001 still fires."""
    (tmp_path / "pyproject.toml").write_text('[tool.ruff.lint]\nselect = ["ALL"]\n')
    (tmp_path / "x.py").write_text("# x = 1\n", encoding="utf-8")
    assert "ERA001" in _ruff_codes(tmp_path, "x.py")


@pytest.mark.skipif(shutil.which("ruff") is None, reason="ruff not installed")
def test_extend_select_overrides_global_ignore(tmp_path: Path) -> None:
    """Under ``ignore = ["ANN"]``, the gate's ``--extend-select`` still reports an unannotated def."""
    (tmp_path / "pyproject.toml").write_text('[tool.ruff.lint]\nignore = ["ANN"]\n')
    (tmp_path / "x.py").write_text("def f(x):\n    return x\n", encoding="utf-8")
    assert "ANN001" in _ruff_codes(tmp_path, "x.py")


@pytest.mark.skipif(shutil.which("ruff") is None, reason="ruff not installed")
def test_per_file_ignore_still_wins(tmp_path: Path) -> None:
    """A ``per-file-ignores`` entry of ``ANN`` for a file silences it under the gate's flags."""
    (tmp_path / "pyproject.toml").write_text(
        '[tool.ruff.lint.per-file-ignores]\n"x.py" = ["ANN"]\n'
    )
    (tmp_path / "x.py").write_text("def f(x):\n    return x\n", encoding="utf-8")
    assert not _ruff_codes(tmp_path, "x.py") & set(ANN_RULES)
