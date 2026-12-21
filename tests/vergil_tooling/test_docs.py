"""Tests for vergil_tooling.lib.docs."""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import replace
from importlib.resources import files
from pathlib import Path
from typing import Any

import pytest
import yaml

from vergil_tooling.lib.doc_sites import ORGS, OrgDocs, Repo
from vergil_tooling.lib.docs import (
    HUB_OVERRIDES_DIR,
    DocsStagingError,
    HubLink,
    ReleaseEntry,
    StagedRepo,
    apply_hub_link,
    checkout_repo,
    collect_releases,
    evidence_link_line,
    generate_release_index,
    hub_link_for,
    merge_hub_link,
    patch_nav,
    render_repositories_page,
    semver_key,
    split_repo,
    stage_docs,
    stage_hub_link,
    staging_outputs,
    unignored_staging_error,
)

_MEMBER = StagedRepo(owner="vergil-project", name="vergil-tooling")
_HUB = StagedRepo(owner="vergil-project", name="docs")
_ACME = OrgDocs(
    org="acme",
    has_hub=True,
    hub_label="Acme docs",
    enforcing=False,
    repos=(
        Repo(name="zeta", docs_site=False, versioned=False),
        Repo(name="alpha", docs_site=True, versioned=True),
        Repo(name="mid", docs_site=True, versioned=False),
    ),
    other_pages=frozenset({"zeta"}),
)


class TestSemverKey:
    def test_basic(self) -> None:
        assert semver_key("v1.2.3") == (1, 2, 3)

    def test_without_v(self) -> None:
        assert semver_key("1.2.3") == (1, 2, 3)

    def test_from_filename(self) -> None:
        assert semver_key("v2.0.59.md") == (2, 0, 59)

    def test_no_match(self) -> None:
        assert semver_key("invalid") == (0, 0, 0)


class TestCollectReleases:
    def test_collects_and_sorts(self, tmp_path: Path) -> None:
        (tmp_path / "v1.0.0.md").write_text("# Release 1.0.0 (2026-01-01)\n")
        (tmp_path / "v2.0.0.md").write_text("# Release 2.0.0 (2026-03-01)\n")
        (tmp_path / "v1.5.0.md").write_text("# Release 1.5.0 (2026-02-01)\n")
        entries = collect_releases(tmp_path)
        versions = [e.version for e in entries]
        assert versions == ["2.0.0", "1.5.0", "1.0.0"]

    def test_extracts_dates(self, tmp_path: Path) -> None:
        (tmp_path / "v1.0.0.md").write_text("# Release 1.0.0 (2026-04-15)\n")
        entries = collect_releases(tmp_path)
        assert entries[0].date == "2026-04-15"

    def test_handles_missing_header(self, tmp_path: Path) -> None:
        (tmp_path / "v1.0.0.md").write_text("No proper header\n")
        entries = collect_releases(tmp_path)
        assert len(entries) == 1
        assert entries[0].version == "1.0.0"
        assert entries[0].date == ""

    def test_empty_dir(self, tmp_path: Path) -> None:
        assert collect_releases(tmp_path) == []

    def test_missing_dir(self, tmp_path: Path) -> None:
        assert collect_releases(tmp_path / "nonexistent") == []

    def test_ignores_non_version_files(self, tmp_path: Path) -> None:
        (tmp_path / "v1.0.0.md").write_text("# Release 1.0.0 (2026-01-01)\n")
        (tmp_path / "index.md").write_text("# Index\n")
        (tmp_path / "README.md").write_text("# Readme\n")
        entries = collect_releases(tmp_path)
        assert len(entries) == 1

    def test_leading_whitespace_in_header(self, tmp_path: Path) -> None:
        (tmp_path / "v1.0.0.md").write_text("\n# Release 1.0.0 (2026-01-01)\n")
        entries = collect_releases(tmp_path)
        assert entries[0].version == "1.0.0"


class TestGenerateReleaseIndex:
    def test_with_entries(self) -> None:
        entries = [
            ReleaseEntry(version="2.0.0", date="2026-03-01", filename="v2.0.0.md"),
            ReleaseEntry(version="1.0.0", date="2026-01-01", filename="v1.0.0.md"),
        ]
        content = generate_release_index(entries)
        assert "# Release Notes" in content
        assert "[2.0.0](v2.0.0.md)" in content
        assert "[1.0.0](v1.0.0.md)" in content
        assert content.index("2.0.0") < content.index("1.0.0")

    def test_empty(self) -> None:
        content = generate_release_index([])
        assert "No releases yet." in content


class TestEvidenceLinkLine:
    def test_present(self) -> None:
        line = evidence_link_line("o/r", "v2.1.129", has_asset=True)
        assert line is not None
        assert "All gates passed" in line
        assert "v2.1.129-ci-evidence.tar.gz" in line
        assert "https://github.com/o/r/releases/download/v2.1.129/" in line

    def test_absent(self) -> None:
        assert evidence_link_line("o/r", "v1.0.0", has_asset=False) is None


class TestStageDocs:
    def test_stages_changelog_and_releases(self, tmp_path: Path) -> None:
        docs_dir = tmp_path / "docs"
        docs_dir.mkdir()
        releases = tmp_path / "releases"
        releases.mkdir()
        (releases / "v1.0.0.md").write_text("# Release 1.0.0 (2026-01-01)\n")
        changelog = tmp_path / "CHANGELOG.md"
        changelog.write_text("# Changelog\n")
        count = stage_docs(
            docs_dir=docs_dir, releases_dir=releases, changelog=changelog, repo=_MEMBER
        )
        assert count == 1
        assert (docs_dir / "changelog.md").is_file()
        assert (docs_dir / "releases" / "v1.0.0.md").is_file()
        assert (docs_dir / "releases" / "index.md").is_file()

    def test_no_changelog_writes_placeholder(self, tmp_path: Path) -> None:
        docs_dir = tmp_path / "docs"
        docs_dir.mkdir()
        releases = tmp_path / "releases"
        releases.mkdir()
        (releases / "v1.0.0.md").write_text("# Release 1.0.0 (2026-01-01)\n")
        count = stage_docs(docs_dir=docs_dir, releases_dir=releases, changelog=None, repo=_MEMBER)
        assert count == 1
        assert (docs_dir / "changelog.md").read_text() == ("# Changelog\n\nNo releases yet.\n")

    def test_missing_changelog_file_writes_placeholder(self, tmp_path: Path) -> None:
        docs_dir = tmp_path / "docs"
        docs_dir.mkdir()
        releases = tmp_path / "releases"
        releases.mkdir()
        stage_docs(
            docs_dir=docs_dir,
            releases_dir=releases,
            changelog=tmp_path / "CHANGELOG.md",
            repo=_MEMBER,
        )
        assert (docs_dir / "changelog.md").read_text() == ("# Changelog\n\nNo releases yet.\n")

    def test_present_changelog_is_copied_not_replaced(self, tmp_path: Path) -> None:
        docs_dir = tmp_path / "docs"
        docs_dir.mkdir()
        releases = tmp_path / "releases"
        releases.mkdir()
        changelog = tmp_path / "CHANGELOG.md"
        changelog.write_text("# Changelog\n\n## v1.0.0\n\nFirst.\n")
        stage_docs(docs_dir=docs_dir, releases_dir=releases, changelog=changelog, repo=_MEMBER)
        assert (docs_dir / "changelog.md").read_text() == changelog.read_text()

    def test_empty_releases(self, tmp_path: Path) -> None:
        docs_dir = tmp_path / "docs"
        docs_dir.mkdir()
        releases = tmp_path / "releases"
        releases.mkdir()
        count = stage_docs(docs_dir=docs_dir, releases_dir=releases, changelog=None, repo=_MEMBER)
        assert count == 0
        index = (docs_dir / "releases" / "index.md").read_text()
        assert "No releases yet." in index

    def test_appends_evidence_line_when_asset_present(self, tmp_path: Path) -> None:
        docs_dir = tmp_path / "docs"
        docs_dir.mkdir()
        releases = tmp_path / "releases"
        releases.mkdir()
        (releases / "v2.1.129.md").write_text("# Release 2.1.129 (2026-07-01)\n")
        stage_docs(
            docs_dir=docs_dir,
            releases_dir=releases,
            changelog=None,
            repo=_MEMBER,
            has_evidence_asset=lambda tag: True,
        )
        staged = (docs_dir / "releases" / "v2.1.129.md").read_text()
        assert "**CI Evidence:**" in staged
        assert "v2.1.129-ci-evidence.tar.gz" in staged

    def test_no_evidence_line_when_asset_absent(self, tmp_path: Path) -> None:
        docs_dir = tmp_path / "docs"
        docs_dir.mkdir()
        releases = tmp_path / "releases"
        releases.mkdir()
        (releases / "v2.1.129.md").write_text("# Release 2.1.129 (2026-07-01)\n")
        stage_docs(
            docs_dir=docs_dir,
            releases_dir=releases,
            changelog=None,
            repo=_MEMBER,
            has_evidence_asset=lambda tag: False,
        )
        staged = (docs_dir / "releases" / "v2.1.129.md").read_text()
        assert "CI Evidence" not in staged

    def test_no_evidence_linking_without_resolver(self, tmp_path: Path) -> None:
        docs_dir = tmp_path / "docs"
        docs_dir.mkdir()
        releases = tmp_path / "releases"
        releases.mkdir()
        (releases / "v2.1.129.md").write_text("# Release 2.1.129 (2026-07-01)\n")
        stage_docs(docs_dir=docs_dir, releases_dir=releases, changelog=None, repo=_MEMBER)
        staged = (docs_dir / "releases" / "v2.1.129.md").read_text()
        assert "CI Evidence" not in staged


class TestRepositoriesPage:
    def test_lists_every_repo_sorted_by_name(self) -> None:
        rows = [
            line
            for line in render_repositories_page(_ACME).splitlines()
            if line.startswith("| ") and not line.startswith("| Repository")
        ]
        assert rows == [
            "| alpha | [Docs site](https://acme.github.io/alpha/) |",
            "| mid | [Docs site](https://acme.github.io/mid/) |",
            "| zeta | [GitHub](https://github.com/acme/zeta), "
            "[Pages](https://acme.github.io/zeta/) |",
        ]

    def test_one_row_per_repo_of_the_real_inventory(self) -> None:
        org = ORGS["vergil-project"]
        rows = [
            line
            for line in render_repositories_page(org).splitlines()
            if line.startswith("| ") and not line.startswith("| Repository")
        ]
        assert len(rows) == len(org.repos)

    def test_opens_by_saying_it_is_generated(self) -> None:
        page = render_repositories_page(_ACME)
        assert page.startswith("# Repositories\n")
        assert "generated from vergil-tooling's `lib/doc_sites.py`" in page

    def test_stage_writes_repositories_only_on_hub(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        releases = tmp_path / "releases"
        releases.mkdir()
        hub_docs = tmp_path / "hub" / "docs"
        hub_docs.mkdir(parents=True)
        stage_docs(docs_dir=hub_docs, releases_dir=releases, changelog=None, repo=_HUB)
        assert (hub_docs / "repositories.md").read_text(encoding="utf-8") == (
            render_repositories_page(ORGS["vergil-project"])
        )

        member_docs = tmp_path / "member" / "docs"
        member_docs.mkdir(parents=True)
        stage_docs(docs_dir=member_docs, releases_dir=releases, changelog=None, repo=_MEMBER)
        assert not (member_docs / "repositories.md").exists()

        unknown_docs = tmp_path / "unknown" / "docs"
        unknown_docs.mkdir(parents=True)
        stage_docs(
            docs_dir=unknown_docs,
            releases_dir=releases,
            changelog=None,
            repo=StagedRepo(owner="nobody-org", name="docs"),
        )
        assert not (unknown_docs / "repositories.md").exists()
        assert "NOTICE: docs: nobody-org is not in the docs inventory" in capsys.readouterr().err

    def test_hubless_org_writes_no_page(self, tmp_path: Path) -> None:
        docs_dir = tmp_path / "docs"
        docs_dir.mkdir()
        releases = tmp_path / "releases"
        releases.mkdir()
        stage_docs(
            docs_dir=docs_dir,
            releases_dir=releases,
            changelog=None,
            repo=StagedRepo(owner="mq-rest-admin-project", name="docs"),
        )
        assert not (docs_dir / "repositories.md").exists()

    def test_repositories_page_unignored_is_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)  # noqa: S607
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".gitignore").write_text("")
        outputs = staging_outputs(
            staged_config=tmp_path / "mkdocs.staged.yml",
            docs_dir=tmp_path / "docs",
            releases_dir=tmp_path / "releases",
            repo=_HUB,
        )
        assert tmp_path / "docs" / "repositories.md" in outputs
        error = unignored_staging_error(tmp_path, outputs)
        assert error is not None
        assert "docs/repositories.md" in error

        (tmp_path / ".gitignore").write_text(
            "mkdocs.staged.yml\ndocs/releases/\ndocs/changelog.md\ndocs/repositories.md\n"
        )
        assert unignored_staging_error(tmp_path, outputs) is None

    def test_staging_outputs_without_new_entries_outside_hubs(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)  # noqa: S607
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".gitignore").write_text(
            "docs/site/mkdocs.staged.yml\ndocs/site/docs/releases/\ndocs/site/docs/changelog.md\n"
        )
        for owner in (_MEMBER, StagedRepo(owner="nobody-org", name="docs")):
            outputs = staging_outputs(
                staged_config=tmp_path / "docs/site/mkdocs.staged.yml",
                docs_dir=tmp_path / "docs/site/docs",
                releases_dir=tmp_path / "releases",
                repo=owner,
            )
            assert all(p.name != "repositories.md" for p in outputs)
            assert unignored_staging_error(tmp_path, outputs) is None


class TestStagedRepo:
    def test_from_slug(self) -> None:
        assert StagedRepo.from_slug("vergil-project/docs") == _HUB
        assert _HUB.slug == "vergil-project/docs"

    @pytest.mark.parametrize("slug", ["", "docs", "/docs", "vergil-project/", "a/b/c"])
    def test_from_slug_rejects_other_shapes(self, slug: str) -> None:
        with pytest.raises(ValueError, match="expected OWNER/NAME"):
            StagedRepo.from_slug(slug)

    def test_checkout_repo_names_the_origin(self, tmp_path: Path) -> None:
        subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)  # noqa: S607
        origin = "git@github.com:Vergil-Project/docs.git"
        subprocess.run(
            ["git", "-C", str(tmp_path), "remote", "add", "origin", origin],  # noqa: S607
            check=True,
        )
        assert checkout_repo(tmp_path) == _HUB

    def test_checkout_repo_without_origin_is_none(self, tmp_path: Path) -> None:
        subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)  # noqa: S607
        assert checkout_repo(tmp_path) is None

    def test_checkout_repo_names_the_forge_origin(self, tmp_path: Path, forge_home: Path) -> None:
        subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)  # noqa: S607
        origin = "http://forge.home.arpa:3300/Vergil-Project/docs.git"
        subprocess.run(
            ["git", "-C", str(tmp_path), "remote", "add", "origin", origin],  # noqa: S607
            check=True,
        )
        assert checkout_repo(tmp_path) == _HUB


_NAV_TEMPLATE = """\
nav:
  - Home: index.md
  - Releases:
      - Changelog: changelog.md
      - Release Notes:
          - releases/index.md
  - Getting Started: getting-started.md
"""


class TestPatchNav:
    def test_inserts_version_entries(self, tmp_path: Path) -> None:
        mkdocs = tmp_path / "mkdocs.yml"
        mkdocs.write_text(_NAV_TEMPLATE)
        releases = tmp_path / "releases"
        releases.mkdir()
        (releases / "v2.0.0.md").write_text("# Release 2.0.0 (2026-03-01)\n")
        (releases / "v1.0.0.md").write_text("# Release 1.0.0 (2026-01-01)\n")
        patch_nav(mkdocs, releases)
        content = mkdocs.read_text()
        assert "- 2.0.0: releases/v2.0.0.md" in content
        assert "- 1.0.0: releases/v1.0.0.md" in content
        assert content.index("2.0.0") < content.index("1.0.0")
        assert "releases/index.md" in content

    def test_preserves_other_nav(self, tmp_path: Path) -> None:
        mkdocs = tmp_path / "mkdocs.yml"
        mkdocs.write_text(_NAV_TEMPLATE)
        releases = tmp_path / "releases"
        releases.mkdir()
        (releases / "v1.0.0.md").write_text("# Release 1.0.0 (2026-01-01)\n")
        patch_nav(mkdocs, releases)
        content = mkdocs.read_text()
        assert "- Home: index.md" in content
        assert "- Getting Started: getting-started.md" in content

    def test_replaces_existing_entries(self, tmp_path: Path) -> None:
        nav_with_entries = _NAV_TEMPLATE.replace(
            "          - releases/index.md\n",
            "          - releases/index.md\n          - 1.0.0: releases/v1.0.0.md\n",
        )
        mkdocs = tmp_path / "mkdocs.yml"
        mkdocs.write_text(nav_with_entries)
        releases = tmp_path / "releases"
        releases.mkdir()
        (releases / "v2.0.0.md").write_text("# Release 2.0.0 (2026-03-01)\n")
        (releases / "v1.0.0.md").write_text("# Release 1.0.0 (2026-01-01)\n")
        patch_nav(mkdocs, releases)
        content = mkdocs.read_text()
        assert content.count("1.0.0: releases/v1.0.0.md") == 1
        assert "2.0.0: releases/v2.0.0.md" in content

    def test_no_release_notes_section(self, tmp_path: Path) -> None:
        mkdocs = tmp_path / "mkdocs.yml"
        mkdocs.write_text("nav:\n  - Home: index.md\n")
        releases = tmp_path / "releases"
        releases.mkdir()
        (releases / "v1.0.0.md").write_text("# Release 1.0.0 (2026-01-01)\n")
        patch_nav(mkdocs, releases)
        content = mkdocs.read_text()
        assert "v1.0.0" not in content

    def test_empty_releases(self, tmp_path: Path) -> None:
        mkdocs = tmp_path / "mkdocs.yml"
        mkdocs.write_text(_NAV_TEMPLATE)
        releases = tmp_path / "releases"
        releases.mkdir()
        patch_nav(mkdocs, releases)
        content = mkdocs.read_text()
        assert "releases/index.md" in content

    def test_blank_lines_between_entries(self, tmp_path: Path) -> None:
        nav_with_blanks = _NAV_TEMPLATE.replace(
            "          - releases/index.md\n",
            "          - releases/index.md\n\n          - 1.0.0: releases/v1.0.0.md\n",
        )
        mkdocs = tmp_path / "mkdocs.yml"
        mkdocs.write_text(nav_with_blanks)
        releases = tmp_path / "releases"
        releases.mkdir()
        (releases / "v2.0.0.md").write_text("# Release 2.0.0 (2026-03-01)\n")
        patch_nav(mkdocs, releases)
        content = mkdocs.read_text()
        assert "2.0.0: releases/v2.0.0.md" in content
        assert content.count("1.0.0") == 0

    def test_release_notes_at_end_of_nav(self, tmp_path: Path) -> None:
        nav_at_end = (
            "nav:\n"
            "  - Home: index.md\n"
            "  - Releases:\n"
            "      - Release Notes:\n"
            "          - releases/index.md\n"
        )
        mkdocs = tmp_path / "mkdocs.yml"
        mkdocs.write_text(nav_at_end)
        releases = tmp_path / "releases"
        releases.mkdir()
        (releases / "v1.0.0.md").write_text("# Release 1.0.0 (2026-01-01)\n")
        patch_nav(mkdocs, releases)
        content = mkdocs.read_text()
        assert "1.0.0: releases/v1.0.0.md" in content

    def test_stops_at_non_version_same_indent(self, tmp_path: Path) -> None:
        nav_with_extra = _NAV_TEMPLATE.replace(
            "          - releases/index.md\n",
            "          - releases/index.md\n          - Other: other.md\n",
        )
        mkdocs = tmp_path / "mkdocs.yml"
        mkdocs.write_text(nav_with_extra)
        releases = tmp_path / "releases"
        releases.mkdir()
        (releases / "v1.0.0.md").write_text("# Release 1.0.0 (2026-01-01)\n")
        patch_nav(mkdocs, releases)
        content = mkdocs.read_text()
        assert "1.0.0: releases/v1.0.0.md" in content
        assert "Other: other.md" in content


# -- the header link to the hub on member sites (epic .github#1668, Task 6b) ------

_ORG = "vergil-project"
_REPO = "vergil-fixture-python-lib"
_HUB_URL = "https://vergil-project.github.io/docs/"
_HUB_ANCHOR = (
    '<a class="vrg-hub-link" href="{{ config.extra.vergil_hub.url }}">'
    "{{ config.extra.vergil_hub.label }}</a>"
)
_LINK = HubLink(url=_HUB_URL, label="Vergil project docs", custom_dir=None)

_MEMBER_CONFIG = """\
site_name: Member
repo_url: https://github.com/vergil-project/vergil-fixture-python-lib
docs_dir: docs
extra:
  version:
    provider: mike
theme:
  name: material
  features:
    - navigation.tabs
nav:
  - Home: index.md
"""


def _config(root: Path, text: str = _MEMBER_CONFIG) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    config = root / "mkdocs.yml"
    config.write_text(text, encoding="utf-8")
    return config


def _with_custom_dir(name: str) -> str:
    return _MEMBER_CONFIG.replace("  name: material\n", f"  name: material\n  custom_dir: {name}\n")


def _installed_material_source() -> str:
    """Return the text of the ``partials/source.html`` of the Material the image's mkdocs runs.

    The image's ``mkdocs`` is a uv tool script whose shebang names the tool's
    interpreter, so that interpreter imports the same Material the strict build
    renders with. A missing ``mkdocs`` or Material fails the test, never skips it.
    """
    mkdocs = shutil.which("mkdocs")
    assert mkdocs is not None, "mkdocs is not on PATH; the drift test needs the image's Material"
    with Path(mkdocs).open("rb") as fh:
        shebang = fh.readline().decode("utf-8", "replace")
    assert shebang.startswith("#!"), f"{mkdocs} is not a script with a shebang"
    code = (
        "import pathlib, material; "
        "print(pathlib.Path(material.__file__).parent / 'templates' / 'partials' / 'source.html')"
    )
    out = subprocess.run(  # noqa: S603
        [shebang[2:].strip(), "-c", code],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    return Path(out).read_text(encoding="utf-8")


class TestSplitRepo:
    def test_owner_and_name(self) -> None:
        assert split_repo("vergil-project/docs") == ("vergil-project", "docs")

    def test_needs_an_owner(self) -> None:
        with pytest.raises(DocsStagingError, match="owner/name"):
            split_repo("docs")


class TestHubLinkFor:
    def test_member_site_gets_the_link_from_the_inventory(self, tmp_path: Path) -> None:
        config = _config(tmp_path)
        assert hub_link_for(org=_ORG, repo=_REPO, config=config) == _LINK

    @pytest.mark.parametrize(
        ("org", "repo"),
        [
            ("vergil-project", "docs"),
            ("mq-rest-admin-project", "mq-rest-admin-python"),
            ("someone-else", "tool"),
            ("vergil-project", None),
            (None, "tool"),
        ],
    )
    def test_hub_hubless_unknown_or_unidentified_stages_nothing(
        self, tmp_path: Path, org: str | None, repo: str | None
    ) -> None:
        # The config is never read for these, so a missing one is no error.
        missing = tmp_path / "missing" / "mkdocs.yml"
        assert hub_link_for(org=org, repo=repo, config=missing) is None

    def test_missing_config_on_a_member_site_fails(self, tmp_path: Path) -> None:
        with pytest.raises(DocsStagingError, match="no mkdocs config"):
            hub_link_for(org=_ORG, repo=_REPO, config=tmp_path / "mkdocs.yml")

    @pytest.mark.parametrize("theme", ["theme: material\n", "theme: {}\n"])
    def test_theme_must_be_a_block_mapping(self, tmp_path: Path, theme: str) -> None:
        config = _config(tmp_path, f"site_name: x\n{theme}nav: []\n")
        with pytest.raises(DocsStagingError, match="theme: is not a block mapping"):
            hub_link_for(org=_ORG, repo=_REPO, config=config)

    def test_theme_must_exist(self, tmp_path: Path) -> None:
        config = _config(tmp_path, "site_name: x\nextra:\n  version:\n    provider: mike\n")
        with pytest.raises(DocsStagingError, match="no theme: mapping"):
            hub_link_for(org=_ORG, repo=_REPO, config=config)

    def test_extra_must_be_a_block_mapping(self, tmp_path: Path) -> None:
        config = _config(tmp_path, "extra: {}\ntheme:\n  name: material\n")
        with pytest.raises(DocsStagingError, match="extra: is not a block mapping"):
            hub_link_for(org=_ORG, repo=_REPO, config=config)

    def test_existing_custom_dir_is_read_for_the_copy(self, tmp_path: Path) -> None:
        config = _config(tmp_path, _with_custom_dir("overrides"))
        link = hub_link_for(org=_ORG, repo=_REPO, config=config)
        assert link == replace(_LINK, custom_dir="overrides")

    @pytest.mark.parametrize("partial", ["partials/header.html", "partials/source.html"])
    def test_own_header_override_stages_nothing(self, tmp_path: Path, partial: str) -> None:
        config = _config(tmp_path, _with_custom_dir("overrides"))
        own = tmp_path / "overrides" / partial
        own.parent.mkdir(parents=True)
        own.write_text("<nav>own header</nav>\n", encoding="utf-8")
        assert hub_link_for(org=_ORG, repo=_REPO, config=config) is None

    def test_already_staged_config_stages_nothing(self, tmp_path: Path) -> None:
        config = _config(tmp_path, merge_hub_link(_MEMBER_CONFIG, _LINK))
        assert hub_link_for(org=_ORG, repo=_REPO, config=config) is None

    def test_vergil_hub_already_set_by_hand_fails(self, tmp_path: Path) -> None:
        text = _MEMBER_CONFIG.replace("extra:\n", "extra:\n  vergil_hub:\n    url: x\n")
        with pytest.raises(DocsStagingError, match="vergil_hub is already set"):
            hub_link_for(org=_ORG, repo=_REPO, config=_config(tmp_path, text))

    def test_a_quoted_custom_dir_is_unquoted(self, tmp_path: Path) -> None:
        text = _MEMBER_CONFIG.replace(
            "  name: material\n", '  name: material\n  custom_dir: "overrides"\n'
        )
        link = hub_link_for(org=_ORG, repo=_REPO, config=_config(tmp_path, text))
        assert link == replace(_LINK, custom_dir="overrides")

    def test_two_top_level_theme_keys_fail(self, tmp_path: Path) -> None:
        text = _MEMBER_CONFIG + "theme:\n  name: material\n"
        with pytest.raises(DocsStagingError, match="more than one top-level theme: key"):
            hub_link_for(org=_ORG, repo=_REPO, config=_config(tmp_path, text))


class TestMergeHubLink:
    def test_keeps_the_mike_selector_and_theme_and_adds_the_link(self) -> None:
        merged = merge_hub_link(_MEMBER_CONFIG, _LINK)
        top = [ln for ln in merged.splitlines() if ln.startswith(("extra:", "theme:"))]
        assert top == ["extra:", "theme:"]
        data = yaml.safe_load(merged)
        assert data["extra"] == {
            "version": {"provider": "mike"},
            "vergil_hub": {"url": _HUB_URL, "label": "Vergil project docs"},
        }
        assert data["theme"] == {
            "name": "material",
            "features": ["navigation.tabs"],
            "custom_dir": HUB_OVERRIDES_DIR,
        }
        assert data["nav"] == [{"Home": "index.md"}]

    def test_adds_an_extra_block_when_there_is_none(self) -> None:
        data = yaml.safe_load(merge_hub_link("site_name: x\ntheme:\n  name: material\n", _LINK))
        assert data["extra"] == {"vergil_hub": {"url": _HUB_URL, "label": "Vergil project docs"}}
        assert data["theme"] == {"name": "material", "custom_dir": HUB_OVERRIDES_DIR}

    def test_replaces_an_existing_custom_dir_value(self) -> None:
        link = replace(_LINK, custom_dir="overrides")
        merged = merge_hub_link(_with_custom_dir("overrides"), link)
        assert merged.count("custom_dir") == 1
        assert yaml.safe_load(merged)["theme"]["custom_dir"] == HUB_OVERRIDES_DIR

    def test_is_text_based_and_keeps_tags_it_cannot_load(self) -> None:
        text = _MEMBER_CONFIG.replace(
            "docs_dir: docs\n",
            "docs_dir: docs\nmarkdown_extensions:\n  - pymdownx.snippets:\n"
            "      base_path: !relative $docs_dir\n",
        )
        assert "base_path: !relative $docs_dir" in merge_hub_link(text, _LINK)

    def test_a_sequence_at_the_child_indent_is_kept(self) -> None:
        text = _MEMBER_CONFIG.replace("    - navigation.tabs\n", "  - navigation.tabs\n")
        data = yaml.safe_load(merge_hub_link(text, _LINK))
        assert data["theme"]["features"] == ["navigation.tabs"]

    def test_a_vergil_hub_already_set_is_not_merged_twice(self) -> None:
        text = _MEMBER_CONFIG.replace("extra:\n", "extra:\n  vergil_hub:\n    url: x\n")
        with pytest.raises(DocsStagingError, match="not merged twice"):
            merge_hub_link(text, _LINK)

    def test_a_config_without_a_theme_fails(self) -> None:
        with pytest.raises(DocsStagingError, match="no theme: mapping"):
            merge_hub_link("site_name: x\nextra:\n  version:\n    provider: mike\n", _LINK)


class TestApplyHubLink:
    def test_merges_in_place_and_is_idempotent(self, tmp_path: Path) -> None:
        config = _config(tmp_path)
        assert apply_hub_link(config, org=_ORG, repo=_REPO) == _LINK
        once = config.read_text(encoding="utf-8")
        assert apply_hub_link(config, org=_ORG, repo=_REPO) is None
        assert config.read_text(encoding="utf-8") == once

    def test_hubless_org_leaves_the_config_alone(self, tmp_path: Path) -> None:
        config = _config(tmp_path)
        assert apply_hub_link(config, org="mq-rest-admin-project", repo="x") is None
        assert config.read_text(encoding="utf-8") == _MEMBER_CONFIG


class TestStageHubLink:
    def test_writes_the_material_source_with_the_anchor(self, tmp_path: Path) -> None:
        out = stage_hub_link(_LINK, tmp_path)
        assert out == tmp_path / HUB_OVERRIDES_DIR
        text = (out / "partials" / "source.html").read_text(encoding="utf-8")
        assert text.count(_HUB_ANCHOR) == 1
        assert text.startswith("{#-\n  This file was automatically generated")

    def test_copies_the_site_custom_dir_and_adds_the_override(self, tmp_path: Path) -> None:
        (tmp_path / "overrides" / "stylesheets").mkdir(parents=True)
        (tmp_path / "overrides" / "stylesheets" / "site.css").write_text("body {}\n")
        out = stage_hub_link(replace(_LINK, custom_dir="overrides"), tmp_path)
        assert (out / "stylesheets" / "site.css").read_text() == "body {}\n"
        assert (out / "partials" / "source.html").is_file()
        assert not (tmp_path / "overrides" / "partials").exists()

    def test_replaces_a_stale_output(self, tmp_path: Path) -> None:
        stale = tmp_path / HUB_OVERRIDES_DIR / "stale.txt"
        stale.parent.mkdir()
        stale.write_text("old\n")
        stage_hub_link(_LINK, tmp_path)
        assert not stale.exists()

    def test_an_already_staged_custom_dir_keeps_its_contents(self, tmp_path: Path) -> None:
        kept = tmp_path / HUB_OVERRIDES_DIR / "keep.css"
        kept.parent.mkdir()
        kept.write_text("x\n")
        stage_hub_link(replace(_LINK, custom_dir=HUB_OVERRIDES_DIR), tmp_path)
        assert kept.read_text() == "x\n"
        assert (kept.parent / "partials" / "source.html").is_file()

    def test_a_missing_custom_dir_fails(self, tmp_path: Path) -> None:
        with pytest.raises(DocsStagingError, match="not a directory"):
            stage_hub_link(replace(_LINK, custom_dir="overrides"), tmp_path)


class TestHubPartialIsMaterialsSourceWithTheAnchor:
    def test_matches_the_installed_material_apart_from_the_anchor(self) -> None:
        partial = files("vergil_tooling.data") / "docs_overrides" / "partials" / "source.html"
        text = partial.read_text(encoding="utf-8")
        assert text.count(_HUB_ANCHOR + "\n") == 1
        assert text.replace(_HUB_ANCHOR + "\n", "") == _installed_material_source()


class TestStagingOutputsHubLink:
    def test_lists_the_overrides_file_only_when_staging_writes_the_link(
        self, tmp_path: Path
    ) -> None:
        site = tmp_path / "docs" / "site"
        base: dict[str, Any] = {
            "staged_config": site / "mkdocs.staged.yml",
            "docs_dir": site / "docs",
            "releases_dir": tmp_path / "releases",
            "repo": _MEMBER,
        }
        assert not any("overrides.staged" in str(p) for p in staging_outputs(**base))
        listed = staging_outputs(**base, hub_link_dir=site / HUB_OVERRIDES_DIR)
        assert site / HUB_OVERRIDES_DIR / "partials" / "source.html" in listed

    def test_always_lists_the_changelog_page(self, tmp_path: Path) -> None:
        # Staging writes the changelog page whether or not there is a CHANGELOG.md
        # to copy (a placeholder is written when there is none), so it is always listed.
        site = tmp_path / "docs" / "site"
        outputs = staging_outputs(
            staged_config=site / "mkdocs.staged.yml",
            docs_dir=site / "docs",
            releases_dir=tmp_path / "releases",
            repo=_MEMBER,
        )
        assert site / "docs" / "changelog.md" in outputs
