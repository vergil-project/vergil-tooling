"""Tests for vergil_tooling.bin.vrg_docs_patch_nav CLI."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import patch

import yaml

from vergil_tooling.bin.vrg_docs_patch_nav import main

if TYPE_CHECKING:
    from pathlib import Path

_MOD = "vergil_tooling.bin.vrg_docs_patch_nav"

_HUBLESS = "mq-rest-admin-project/mq-rest-admin-python"
_MEMBER = "vergil-project/vergil-fixture-python-lib"

_NAV = """\
nav:
  - Home: index.md
  - Releases:
      - Changelog: changelog.md
      - Release Notes:
          - releases/index.md
  - Getting Started: getting-started.md
"""

_MEMBER_HEAD = """\
extra:
  version:
    provider: mike
theme:
  name: material
  features:
    - navigation.tabs
"""


def _releases(tmp_path: Path) -> Path:
    releases = tmp_path / "releases"
    releases.mkdir()
    (releases / "v1.0.0.md").write_text("# Release 1.0.0 (2026-01-01)\n")
    return releases


def test_patches_nav(tmp_path: Path) -> None:
    mkdocs = tmp_path / "mkdocs.yml"
    mkdocs.write_text(_NAV)
    releases = _releases(tmp_path)
    rc = main(["--mkdocs-yml", str(mkdocs), "--releases-dir", str(releases), "--repo", _HUBLESS])
    assert rc == 0
    assert "1.0.0: releases/v1.0.0.md" in mkdocs.read_text()
    assert "vergil_hub" not in mkdocs.read_text()


def test_member_site_gets_the_hub_link_and_keeps_its_theme(tmp_path: Path) -> None:
    mkdocs = tmp_path / "mkdocs.yml"
    mkdocs.write_text(_MEMBER_HEAD + _NAV)
    releases = _releases(tmp_path)
    rc = main(["--mkdocs-yml", str(mkdocs), "--releases-dir", str(releases), "--repo", _MEMBER])
    assert rc == 0
    data = yaml.safe_load(mkdocs.read_text())
    assert data["extra"] == {
        "version": {"provider": "mike"},
        "vergil_hub": {
            "url": "https://vergil-project.github.io/docs/",
            "label": "Vergil project docs",
        },
    }
    assert data["theme"] == {
        "name": "material",
        "features": ["navigation.tabs"],
        "custom_dir": "overrides.staged",
    }
    assert "- 1.0.0: releases/v1.0.0.md" in mkdocs.read_text()


def test_member_site_without_a_theme_fails(tmp_path: Path) -> None:
    mkdocs = tmp_path / "mkdocs.yml"
    mkdocs.write_text(_NAV)
    releases = _releases(tmp_path)
    with patch(f"{_MOD}.emit_error") as mock_err:
        rc = main(["--mkdocs-yml", str(mkdocs), "--releases-dir", str(releases), "--repo", _MEMBER])
    assert rc == 1
    assert "no theme: mapping" in mock_err.call_args.args[0]
    assert "vergil_hub" not in mkdocs.read_text()


def test_identity_comes_from_the_checkout_origin_without_repo(tmp_path: Path) -> None:
    mkdocs = tmp_path / "mkdocs.yml"
    mkdocs.write_text(_MEMBER_HEAD + _NAV)
    releases = _releases(tmp_path)
    with (
        patch(f"{_MOD}.git.repo_root", return_value=tmp_path),
        patch(
            "vergil_tooling.lib.docs_nav.checkout_identity",
            return_value=("vergil-project", "vergil-fixture-python-lib"),
        ),
    ):
        rc = main(["--mkdocs-yml", str(mkdocs), "--releases-dir", str(releases)])
    assert rc == 0
    assert yaml.safe_load(mkdocs.read_text())["theme"]["custom_dir"] == "overrides.staged"


def test_no_origin_stages_no_hub_link(tmp_path: Path) -> None:
    mkdocs = tmp_path / "mkdocs.yml"
    mkdocs.write_text(_MEMBER_HEAD + _NAV)
    releases = _releases(tmp_path)
    with (
        patch(f"{_MOD}.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.lib.docs_nav.checkout_identity", return_value=(None, None)),
    ):
        rc = main(["--mkdocs-yml", str(mkdocs), "--releases-dir", str(releases)])
    assert rc == 0
    assert "vergil_hub" not in mkdocs.read_text()


def test_rerun_on_a_patched_config_is_idempotent(tmp_path: Path) -> None:
    mkdocs = tmp_path / "mkdocs.yml"
    mkdocs.write_text(_MEMBER_HEAD + _NAV)
    releases = _releases(tmp_path)
    args = ["--mkdocs-yml", str(mkdocs), "--releases-dir", str(releases), "--repo", _MEMBER]
    assert main(args) == 0
    once = mkdocs.read_text()
    assert main(args) == 0
    assert mkdocs.read_text() == once


def test_missing_mkdocs(tmp_path: Path) -> None:
    releases = tmp_path / "releases"
    releases.mkdir()
    with patch(f"{_MOD}.emit_error") as mock_err:
        rc = main(["--mkdocs-yml", str(tmp_path / "missing.yml"), "--releases-dir", str(releases)])
    assert rc == 1
    mock_err.assert_called_once()


def test_missing_releases_dir(tmp_path: Path) -> None:
    mkdocs = tmp_path / "mkdocs.yml"
    mkdocs.write_text(_NAV)
    with patch(f"{_MOD}.emit_error") as mock_err:
        rc = main(["--mkdocs-yml", str(mkdocs), "--releases-dir", str(tmp_path / "missing")])
    assert rc == 1
    mock_err.assert_called_once()
