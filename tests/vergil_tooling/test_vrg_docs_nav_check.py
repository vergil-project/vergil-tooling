"""The vrg-docs-nav-check command in gate mode (epic .github#1668, Task 4).

Findings print ``WARNING:`` lines and exit 0 in a report-only org, and
``ERROR:`` lines and exit 1 in an enforcing one. An internal error exits 2 in
either mode.
"""

from __future__ import annotations

import dataclasses
import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

from vergil_tooling.bin.vrg_docs_nav_check import main
from vergil_tooling.lib import doc_sites

if TYPE_CHECKING:
    import pytest

_FIXTURE = Path(__file__).resolve().parent / "data" / "docs_nav" / "member"


def _site_with_orphan(tmp_path: Path) -> Path:
    site = tmp_path / "site"
    shutil.copytree(_FIXTURE, site)
    shutil.copyfile(site / "logbook" / "day.html", site / "logbook" / "stray.html")
    return site


def _enforcing(org: str) -> Any:  # noqa: ANN401
    """Patch *org* in the lists to enforcing, as the switch in Task 13 will."""
    return patch.dict(
        doc_sites.ORGS,
        {org: dataclasses.replace(doc_sites.ORGS[org], enforcing=True)},
    )


def test_gate_unknown_org_reports_and_passes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    site = _site_with_orphan(tmp_path)

    rc = main(["--site-dir", str(site), "--org", "nope", "--repo", "vergil-tooling"])

    assert rc == 0
    captured = capsys.readouterr()
    assert "WARNING: docs-nav: orphan: logbook/stray.html: " in captured.err
    assert "ERROR:" not in captured.err
    assert "org nope is not in the lists" in captured.out


def test_gate_enforcing_org_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    site = _site_with_orphan(tmp_path)

    with _enforcing("vergil-project"):
        rc = main(["--site-dir", str(site), "--org", "vergil-project", "--repo", "vergil-tooling"])

    assert rc == 1
    captured = capsys.readouterr()
    assert "ERROR: docs-nav: orphan: logbook/stray.html: " in captured.err
    assert "WARNING:" not in captured.err


def test_report_only_flag_overrides_enforcing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    site = _site_with_orphan(tmp_path)

    with _enforcing("vergil-project"):
        rc = main(
            [
                "--site-dir",
                str(site),
                "--org",
                "vergil-project",
                "--repo",
                "vergil-tooling",
                "--report-only",
            ]
        )

    assert rc == 0
    captured = capsys.readouterr()
    assert "WARNING: docs-nav: orphan: logbook/stray.html: " in captured.err
    assert "ERROR:" not in captured.err


def test_internal_error_exits_2_in_report_only(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    site = _site_with_orphan(tmp_path)

    with patch("vergil_tooling.lib.docs_nav.check_site", side_effect=RuntimeError("boom")):
        rc = main(
            ["--site-dir", str(site), "--org", "nope", "--repo", "vergil-tooling", "--report-only"]
        )

    assert rc == 2
    err = capsys.readouterr().err
    assert "internal error" in err
    assert "boom" in err


def test_internal_error_exits_2_when_enforcing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    site = _site_with_orphan(tmp_path)

    with (
        _enforcing("vergil-project"),
        patch("vergil_tooling.lib.docs_nav.check_site", side_effect=RuntimeError("boom")),
    ):
        rc = main(["--site-dir", str(site), "--org", "vergil-project", "--repo", "vergil-tooling"])

    assert rc == 2
    assert "internal error" in capsys.readouterr().err


def test_missing_site_dir_exits_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = main(["--site-dir", str(tmp_path / "absent"), "--org", "nope", "--repo", "vergil-tooling"])

    assert rc == 2
    assert "absent" in capsys.readouterr().err


def test_org_and_repo_default_from_origin(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    site = _site_with_orphan(tmp_path)

    with (
        patch("vergil_tooling.lib.git.repo_root", return_value=tmp_path),
        patch(
            "vergil_tooling.lib.doc_sites.repo_origin",
            return_value=("vergil-project", "vergil-tooling"),
        ),
    ):
        rc = main(["--site-dir", str(site)])

    assert rc == 0
    captured = capsys.readouterr()
    assert "WARNING: docs-nav: orphan: logbook/stray.html: " in captured.err
    assert "not in the lists" not in captured.out


def test_checkout_without_origin_is_report_only_and_passes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    site = _site_with_orphan(tmp_path)

    with (
        patch("vergil_tooling.lib.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.lib.doc_sites.repo_origin", return_value=None),
    ):
        rc = main(["--site-dir", str(site)])

    assert rc == 0
    captured = capsys.readouterr()
    assert (
        "NOTICE: docs-nav: the checkout's org and repo could not be identified "
        "(no GitHub origin); findings are report-only"
    ) in captured.out
    assert "WARNING: docs-nav: orphan: logbook/stray.html: " in captured.err
    assert "ERROR:" not in captured.err
