"""Tests for vergil_tooling.bin.vrg_docs_stage CLI."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest

from vergil_tooling.bin.vrg_docs_stage import (
    _evidence_asset_tags,
    _evidence_resolver,
    _is_auth_error,
    main,
)
from vergil_tooling.lib import github
from vergil_tooling.lib.github import GitHubAPIError

if TYPE_CHECKING:
    from pathlib import Path

    from tests.vergil_tooling.conftest import FakeApp

_MOD = "vergil_tooling.bin.vrg_docs_stage"


def test_stages_successfully(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    releases = tmp_path / "releases"
    releases.mkdir()
    (releases / "v1.0.0.md").write_text("# Release 1.0.0 (2026-01-01)\n")
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text("# Changelog\n")
    with (
        patch(f"{_MOD}.write_output") as mock_out,
        patch(f"{_MOD}.github.current_repo", return_value="o/r"),
        patch(f"{_MOD}._evidence_asset_tags", return_value=frozenset()),
    ):
        rc = main(
            [
                "--docs-dir",
                str(docs),
                "--releases-dir",
                str(releases),
                "--changelog",
                str(changelog),
            ]
        )
    assert rc == 0
    mock_out.assert_called_once_with("releases_staged", "1")
    assert (docs / "changelog.md").is_file()
    assert (docs / "releases" / "index.md").is_file()


def _stage_argv(tmp_path: Path) -> tuple[Path, list[str]]:
    docs = tmp_path / "docs"
    docs.mkdir()
    releases = tmp_path / "releases"
    releases.mkdir()
    (releases / "v1.0.0.md").write_text("# Release 1.0.0 (2026-01-01)\n")
    return docs, ["--docs-dir", str(docs), "--releases-dir", str(releases)]


def test_writes_repositories_page_on_hub(tmp_path: Path) -> None:
    docs, argv = _stage_argv(tmp_path)
    with (
        patch(f"{_MOD}.write_output"),
        patch(f"{_MOD}._evidence_asset_tags", return_value=frozenset()),
    ):
        rc = main([*argv, "--repo", "vergil-project/docs"])
    assert rc == 0
    assert (docs / "repositories.md").is_file()


def test_no_repositories_page_off_hub(tmp_path: Path) -> None:
    docs, argv = _stage_argv(tmp_path)
    # vergil-tooling is a member site of the vergil-project hub, so its staging
    # reads the mkdocs config beside the docs dir for the header link.
    (tmp_path / "mkdocs.yml").write_text(_MEMBER_MKDOCS_YML)
    with (
        patch(f"{_MOD}.write_output"),
        patch(f"{_MOD}._evidence_asset_tags", return_value=frozenset()),
    ):
        rc = main([*argv, "--repo", "vergil-project/vergil-tooling"])
    assert rc == 0
    assert not (docs / "repositories.md").exists()


def test_repo_defaults_to_the_remote_for_the_hub_page(tmp_path: Path) -> None:
    docs, argv = _stage_argv(tmp_path)
    with (
        patch(f"{_MOD}.write_output"),
        patch(f"{_MOD}.github.current_repo", return_value="vergil-project/docs"),
        patch(f"{_MOD}._evidence_asset_tags", return_value=frozenset()),
    ):
        rc = main(argv)
    assert rc == 0
    assert (docs / "repositories.md").is_file()


def test_links_evidence_with_explicit_repo(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    releases = tmp_path / "releases"
    releases.mkdir()
    (releases / "v2.1.129.md").write_text("# Release 2.1.129 (2026-07-01)\n")
    with (
        patch(f"{_MOD}.write_output"),
        patch(f"{_MOD}._evidence_asset_tags", return_value=frozenset({"v2.1.129"})) as mock_tags,
        patch(f"{_MOD}.github.current_repo") as mock_current,
    ):
        rc = main(
            [
                "--docs-dir",
                str(docs),
                "--releases-dir",
                str(releases),
                "--changelog",
                str(tmp_path / "nope.md"),
                "--repo",
                "o/r",
            ]
        )
    assert rc == 0
    mock_current.assert_not_called()  # explicit --repo skips remote resolution
    mock_tags.assert_called_once_with("o/r")  # one batched call, not per release
    staged = (docs / "releases" / "v2.1.129.md").read_text()
    assert "**CI Evidence:**" in staged
    assert "v2.1.129-ci-evidence.tar.gz" in staged


def test_single_api_call_for_many_releases(tmp_path: Path) -> None:
    """The batched lookup makes exactly one API call regardless of release count."""
    docs = tmp_path / "docs"
    docs.mkdir()
    releases = tmp_path / "releases"
    releases.mkdir()
    tags = ["v1.0.0", "v1.1.0", "v2.0.0", "v2.1.0"]
    for tag in tags:
        (releases / f"{tag}.md").write_text(f"# Release {tag.lstrip('v')} (2026-01-01)\n")
    payload = [{"tag_name": tag, "assets": [{"name": f"{tag}-ci-evidence.tar.gz"}]} for tag in tags]
    with (
        patch(f"{_MOD}.write_output"),
        patch(f"{_MOD}.github.read_json", return_value=payload) as mock_read,
    ):
        rc = main(
            [
                "--docs-dir",
                str(docs),
                "--releases-dir",
                str(releases),
                "--changelog",
                str(tmp_path / "nope.md"),
                "--repo",
                "o/r",
            ]
        )
    assert rc == 0
    mock_read.assert_called_once_with("api", "repos/o/r/releases", "--paginate")
    for tag in tags:
        assert "**CI Evidence:**" in (docs / "releases" / f"{tag}.md").read_text()


def test_missing_docs_dir(tmp_path: Path) -> None:
    with patch(f"{_MOD}.emit_error") as mock_err:
        rc = main(["--docs-dir", str(tmp_path / "missing"), "--releases-dir", str(tmp_path)])
    assert rc == 1
    mock_err.assert_called_once()


def test_missing_changelog(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    releases = tmp_path / "releases"
    releases.mkdir()
    with (
        patch(f"{_MOD}.write_output"),
        patch(f"{_MOD}.github.current_repo", return_value="o/r"),
        patch(f"{_MOD}._evidence_asset_tags", return_value=frozenset()),
    ):
        rc = main(
            [
                "--docs-dir",
                str(docs),
                "--releases-dir",
                str(releases),
                "--changelog",
                str(tmp_path / "nonexistent" / "CHANGELOG.md"),
            ]
        )
    assert rc == 0
    assert (docs / "changelog.md").read_text() == "# Changelog\n\nNo releases yet.\n"


def test_empty_releases_makes_no_api_call(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    releases = tmp_path / "releases"
    releases.mkdir()
    with (
        patch(f"{_MOD}.write_output") as mock_out,
        patch(f"{_MOD}.github.current_repo", return_value="o/r"),
        patch(f"{_MOD}.github.read_json") as mock_read,
    ):
        rc = main(["--docs-dir", str(docs), "--releases-dir", str(releases)])
    assert rc == 0
    mock_out.assert_called_once_with("releases_staged", "0")
    mock_read.assert_not_called()  # lazy resolver: zero release pages, zero calls


def test_auth_error_emits_clean_message(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    releases = tmp_path / "releases"
    releases.mkdir()
    (releases / "v1.0.0.md").write_text("# Release 1.0.0 (2026-01-01)\n")
    err = GitHubAPIError(
        1, "gh api", stderr="gh: To use GitHub CLI, populate the GH_TOKEN environment variable"
    )
    with (
        patch(f"{_MOD}.github.read_json", side_effect=err),
        patch(f"{_MOD}.emit_error") as mock_err,
    ):
        rc = main(
            [
                "--docs-dir",
                str(docs),
                "--releases-dir",
                str(releases),
                "--repo",
                "o/r",
            ]
        )
    assert rc == 1
    mock_err.assert_called_once()
    assert "GH_TOKEN" in mock_err.call_args.args[0]


def test_non_auth_error_propagates(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    releases = tmp_path / "releases"
    releases.mkdir()
    (releases / "v1.0.0.md").write_text("# Release 1.0.0 (2026-01-01)\n")
    err = GitHubAPIError(1, "gh api", stderr="HTTP 500 boom")
    with (
        patch(f"{_MOD}.github.read_json", side_effect=err),
        pytest.raises(GitHubAPIError),
    ):
        main(
            [
                "--docs-dir",
                str(docs),
                "--releases-dir",
                str(releases),
                "--repo",
                "o/r",
            ]
        )


class TestEvidenceAssetTags:
    def test_asset_present(self) -> None:
        payload = [{"tag_name": "v2.1.129", "assets": [{"name": "v2.1.129-ci-evidence.tar.gz"}]}]
        with patch(f"{_MOD}.github.read_json", return_value=payload):
            assert _evidence_asset_tags("o/r") == frozenset({"v2.1.129"})

    def test_asset_absent(self) -> None:
        payload = [{"tag_name": "v2.1.129", "assets": [{"name": "other.txt"}]}]
        with patch(f"{_MOD}.github.read_json", return_value=payload):
            assert _evidence_asset_tags("o/r") == frozenset()

    def test_mixed_releases_single_call(self) -> None:
        payload = [
            {"tag_name": "v1.0.0", "assets": [{"name": "v1.0.0-ci-evidence.tar.gz"}]},
            {"tag_name": "v1.1.0", "assets": [{"name": "sbom.json"}]},
            {"tag_name": "v1.2.0", "assets": [{"name": "v1.2.0-ci-evidence.tar.gz"}]},
        ]
        with patch(f"{_MOD}.github.read_json", return_value=payload) as mock_read:
            assert _evidence_asset_tags("o/r") == frozenset({"v1.0.0", "v1.2.0"})
        mock_read.assert_called_once_with("api", "repos/o/r/releases", "--paginate")

    def test_non_list_payload_is_empty(self) -> None:
        with patch(f"{_MOD}.github.read_json", return_value={"message": "Not Found"}):
            assert _evidence_asset_tags("o/r") == frozenset()

    def test_non_dict_release_skipped(self) -> None:
        payload = [
            "junk",
            {"tag_name": "v1.0.0", "assets": [{"name": "v1.0.0-ci-evidence.tar.gz"}]},
        ]
        with patch(f"{_MOD}.github.read_json", return_value=payload):
            assert _evidence_asset_tags("o/r") == frozenset({"v1.0.0"})

    def test_non_str_tag_skipped(self) -> None:
        payload = [{"tag_name": None, "assets": [{"name": "x"}]}]
        with patch(f"{_MOD}.github.read_json", return_value=payload):
            assert _evidence_asset_tags("o/r") == frozenset()

    def test_non_list_assets_is_no_asset(self) -> None:
        payload = [{"tag_name": "v1.0.0", "assets": None}]
        with patch(f"{_MOD}.github.read_json", return_value=payload):
            assert _evidence_asset_tags("o/r") == frozenset()

    def test_non_dict_asset_skipped(self) -> None:
        payload = [
            {"tag_name": "v1.0.0", "assets": ["junk", {"name": "v1.0.0-ci-evidence.tar.gz"}]},
        ]
        with patch(f"{_MOD}.github.read_json", return_value=payload):
            assert _evidence_asset_tags("o/r") == frozenset({"v1.0.0"})

    def test_error_propagates(self) -> None:
        err = GitHubAPIError(1, "gh api", stderr="HTTP 500 boom")
        with (
            patch(f"{_MOD}.github.read_json", side_effect=err),
            pytest.raises(GitHubAPIError),
        ):
            _evidence_asset_tags("o/r")


class TestEvidenceResolver:
    def test_resolves_membership(self) -> None:
        with patch(f"{_MOD}._evidence_asset_tags", return_value=frozenset({"v1.0.0"})):
            resolve = _evidence_resolver("o/r")
            assert resolve("v1.0.0") is True
            assert resolve("v2.0.0") is False

    def test_caches_single_call(self) -> None:
        with patch(f"{_MOD}._evidence_asset_tags", return_value=frozenset({"v1.0.0"})) as mock_tags:
            resolve = _evidence_resolver("o/r")
            resolve("v1.0.0")
            resolve("v2.0.0")
            resolve("v1.0.0")
        mock_tags.assert_called_once_with("o/r")

    def test_lazy_no_call_when_unused(self) -> None:
        with patch(f"{_MOD}._evidence_asset_tags") as mock_tags:
            _evidence_resolver("o/r")
        mock_tags.assert_not_called()


class TestIsAuthError:
    def test_gh_token_message(self) -> None:
        exc = GitHubAPIError(1, "gh api", stderr="populate the GH_TOKEN environment variable")
        assert _is_auth_error(exc) is True

    def test_gh_auth_login_message(self) -> None:
        exc = GitHubAPIError(1, "gh api", stderr="please run: gh auth login")
        assert _is_auth_error(exc) is True

    def test_other_message(self) -> None:
        exc = GitHubAPIError(1, "gh api", stderr="HTTP 500 boom")
        assert _is_auth_error(exc) is False

    def test_no_stderr(self) -> None:
        exc = GitHubAPIError(1, "gh api", stderr=None)
        assert _is_auth_error(exc) is False


# -- App-token scoping (#3220) ------------------------------------------------


def _docs_with_release(tmp_path: Path) -> list[str]:
    """argv staging one release page, so the evidence lookup runs."""
    docs = tmp_path / "docs"
    docs.mkdir()
    releases = tmp_path / "releases"
    releases.mkdir()
    (releases / "v1.0.0.md").write_text("# Release 1.0.0 (2026-01-01)\n")
    return ["--docs-dir", str(docs), "--releases-dir", str(releases)]


class TestTokenScopedToRepoOwner:
    """The releases lookup runs under a token minted for the target repo's owner."""

    @pytest.mark.parametrize("cwd_org", [None, "cwd-org"], ids=["outside-repo", "other-org"])
    def test_explicit_repo_mints_for_repo_owner(
        self, tmp_path: Path, fake_app: FakeApp, cwd_org: str | None
    ) -> None:
        fake_app.cwd_org = cwd_org
        owners: list[str] = []

        def _read_json(*_args: str) -> list[object]:
            owners.append(fake_app.token_owner())
            return []

        with (
            patch(f"{_MOD}.write_output"),
            patch(f"{_MOD}.github.read_json", side_effect=_read_json),
            patch(f"{_MOD}.github.current_repo") as mock_current,
        ):
            rc = main([*_docs_with_release(tmp_path), "--repo", "target-org/r"])
        assert rc == 0
        assert owners == ["target-org"]
        mock_current.assert_not_called()

    def test_default_repo_mints_for_resolved_repo_owner(
        self, tmp_path: Path, fake_app: FakeApp
    ) -> None:
        fake_app.cwd_org = "cwd-org"
        owners: list[str] = []

        def _read_json(*_args: str) -> list[object]:
            owners.append(fake_app.token_owner())
            return []

        with (
            patch(f"{_MOD}.write_output"),
            patch(f"{_MOD}.github.read_json", side_effect=_read_json),
            patch(f"{_MOD}.github.current_repo", return_value="cwd-org/here"),
        ):
            rc = main(_docs_with_release(tmp_path))
        assert rc == 0
        assert owners == ["cwd-org"]

    def test_default_repo_outside_checkout_stops_with_no_target_org(
        self, tmp_path: Path, fake_app: FakeApp, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """No --repo and no cwd remote: NoTargetOrgError, never ambient auth."""
        fake_app.cwd_org = None
        with (
            patch(f"{_MOD}.write_output") as mock_out,
            patch("vergil_tooling.lib.retry.run_with_retry") as mock_run,
            pytest.raises(SystemExit) as excinfo,
        ):
            main(_docs_with_release(tmp_path))
        assert excinfo.value.code == 1
        mock_run.assert_not_called()
        mock_out.assert_not_called()
        assert "no target org" in capsys.readouterr().err

    def test_missing_installation_fails_loudly(
        self, tmp_path: Path, fake_app: FakeApp, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """An uninstalled --repo owner is an error, not an ambient-auth fallback."""
        fake_app.cwd_org = "cwd-org"
        with (
            patch(f"{_MOD}.write_output") as mock_out,
            patch("vergil_tooling.lib.retry.run_with_retry") as mock_run,
            pytest.raises(SystemExit) as excinfo,
        ):
            main([*_docs_with_release(tmp_path), "--repo", "lonely-org/r"])
        assert excinfo.value.code == 1
        mock_run.assert_not_called()
        mock_out.assert_not_called()
        err = capsys.readouterr().err
        assert "vrg-docs-stage:" in err
        assert "no installation for owner 'lonely-org'" in err


# -- the header link to the hub on member sites (epic .github#1668, Task 6b) ------

_MEMBER_REPO = "vergil-project/vergil-fixture-python-lib"
_MEMBER_MKDOCS_YML = """\
site_name: Member
repo_url: https://github.com/vergil-project/vergil-fixture-python-lib
docs_dir: docs
extra:
  version:
    provider: mike
theme:
  name: material
nav:
  - Home: index.md
"""


def _member_site(root: Path) -> None:
    (root / "docs" / "site" / "docs").mkdir(parents=True)
    (root / "docs" / "site" / "mkdocs.yml").write_text(_MEMBER_MKDOCS_YML)
    (root / "releases").mkdir()


def _stage_args(root: Path, repo: str) -> list[str]:
    return [
        "--docs-dir",
        str(root / "docs" / "site" / "docs"),
        "--releases-dir",
        str(root / "releases"),
        "--changelog",
        str(root / "CHANGELOG.md"),
        "--repo",
        repo,
    ]


def test_member_site_stages_the_overrides_dir(tmp_path: Path) -> None:
    _member_site(tmp_path)
    with (
        patch(f"{_MOD}.write_output"),
        patch(f"{_MOD}._evidence_asset_tags", return_value=frozenset()),
    ):
        assert main(_stage_args(tmp_path, _MEMBER_REPO)) == 0
    partial = tmp_path / "docs" / "site" / "overrides.staged" / "partials" / "source.html"
    assert partial.is_file()
    # vrg-docs-patch-nav patches the config; the staging step leaves it alone.
    assert (tmp_path / "docs" / "site" / "mkdocs.yml").read_text() == _MEMBER_MKDOCS_YML


@pytest.mark.parametrize(
    "repo",
    ["vergil-project/docs", "mq-rest-admin-project/mq-rest-admin-python", "someone-else/tool"],
)
def test_hub_repo_hubless_or_unknown_org_stages_no_overrides(tmp_path: Path, repo: str) -> None:
    _member_site(tmp_path)
    with (
        patch(f"{_MOD}.write_output"),
        patch(f"{_MOD}._evidence_asset_tags", return_value=frozenset()),
    ):
        assert main(_stage_args(tmp_path, repo)) == 0
    assert not (tmp_path / "docs" / "site" / "overrides.staged").exists()


def test_member_site_without_a_config_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _member_site(tmp_path)
    (tmp_path / "docs" / "site" / "mkdocs.yml").unlink()
    with (
        patch(f"{_MOD}.write_output") as mock_out,
        patch(f"{_MOD}._evidence_asset_tags", return_value=frozenset()),
    ):
        assert main(_stage_args(tmp_path, _MEMBER_REPO)) == 1
    mock_out.assert_not_called()
    assert "no mkdocs config" in capsys.readouterr().err


def _clone_with_origin(path: Path, url: str) -> Path:
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)  # noqa: S607
    subprocess.run(
        ["git", "-C", str(path), "remote", "add", "origin", url],  # noqa: S607
        check=True,
    )
    return path


def test_repo_from_forge_origin_when_no_repo_given(
    tmp_path: Path, forge_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs, argv = _stage_argv(tmp_path)
    clone = _clone_with_origin(
        tmp_path / "clone", "http://forge.home.arpa:3300/vergil-project/docs.git"
    )
    monkeypatch.chdir(clone)
    with (
        patch(f"{_MOD}.write_output"),
        patch(f"{_MOD}.github.current_repo") as mock_current,
        patch(f"{_MOD}._evidence_asset_tags", return_value=frozenset()),
    ):
        rc = main(argv)
    assert rc == 0
    mock_current.assert_not_called()
    assert (docs / "repositories.md").is_file()


def test_forge_checkout_without_an_origin_to_name_refuses(
    tmp_path: Path,
    forge_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _docs, argv = _stage_argv(tmp_path)
    clone = _clone_with_origin(
        tmp_path / "clone", "http://forge.home.arpa:3300/vergil-project/docs.git"
    )
    monkeypatch.chdir(clone)
    with (
        patch(f"{_MOD}.write_output") as mock_out,
        patch(f"{_MOD}.checkout_repo", return_value=None),
    ):
        rc = main(argv)
    assert rc == 1
    mock_out.assert_not_called()
    assert "none found" in capsys.readouterr().err


def test_github_checkout_still_uses_current_repo_with_forge_configured(
    tmp_path: Path, forge_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs, argv = _stage_argv(tmp_path)
    clone = _clone_with_origin(tmp_path / "clone", "https://github.com/vergil-project/docs.git")
    monkeypatch.chdir(clone)
    with (
        patch(f"{_MOD}.write_output"),
        patch(f"{_MOD}.github.current_repo", return_value="vergil-project/docs") as mock_current,
        patch(f"{_MOD}._evidence_asset_tags", return_value=frozenset()),
    ):
        rc = main(argv)
    assert rc == 0
    mock_current.assert_called_once_with()
    assert (docs / "repositories.md").is_file()


# -- a forge-hosted repo whose owner has no GitHub App installation (#5959) ----


def _forge_clone_chdir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Chdir into a checkout whose origin is on the forge, so the repo is forge-hosted."""
    clone = _clone_with_origin(
        tmp_path / "clone", "http://forge.home.arpa:3300/forge-only-org/docs.git"
    )
    monkeypatch.chdir(clone)


def test_forge_owner_without_installation_names_the_cause(
    tmp_path: Path,
    forge_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    docs, argv = _stage_argv(tmp_path)
    _forge_clone_chdir(tmp_path, monkeypatch)
    missing = github.NoInstallationError("forge-only-org", ["vergil-project"])
    with (
        patch(f"{_MOD}.write_output") as mock_out,
        patch(f"{_MOD}.github.target_org", side_effect=missing),
        patch(f"{_MOD}.stage_docs") as mock_stage,
        patch(f"{_MOD}._evidence_asset_tags") as mock_tags,
    ):
        rc = main([*argv, "--repo", "forge-only-org/docs"])
    assert rc == 1
    mock_stage.assert_not_called()  # the evidence read never starts
    mock_tags.assert_not_called()
    mock_out.assert_not_called()
    assert not (docs / "repositories.md").exists()
    err = capsys.readouterr().err
    assert "release evidence cannot be read from GitHub for owner 'forge-only-org'" in err
    assert "the GitHub App has no installation for it" in err
    assert "Known installations: vergil-project." in err


def test_forge_owner_with_installation_reads_evidence(
    tmp_path: Path, forge_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _docs, argv = _stage_argv(tmp_path)
    _forge_clone_chdir(tmp_path, monkeypatch)
    with (
        patch(f"{_MOD}.write_output") as mock_out,
        patch(f"{_MOD}._evidence_asset_tags", return_value=frozenset()) as mock_tags,
    ):
        rc = main([*argv, "--repo", "forge-only-org/docs"])
    assert rc == 0
    mock_tags.assert_called_once_with("forge-only-org/docs")
    mock_out.assert_called_once_with("releases_staged", "1")


def test_forge_github_error_still_propagates(
    tmp_path: Path, forge_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _docs, argv = _stage_argv(tmp_path)
    _forge_clone_chdir(tmp_path, monkeypatch)
    err = GitHubAPIError(1, "gh api", stderr="HTTP 500 boom")
    with (
        patch(f"{_MOD}.github.read_json", side_effect=err),
        pytest.raises(GitHubAPIError),
    ):
        main([*argv, "--repo", "forge-only-org/docs"])


def test_github_hosted_missing_installation_still_propagates(
    tmp_path: Path,
    forge_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A GitHub-hosted repo keeps the cli_main failure, with no forge-specific message."""
    _docs, argv = _stage_argv(tmp_path)
    clone = _clone_with_origin(tmp_path / "clone", "https://github.com/lonely-org/docs.git")
    monkeypatch.chdir(clone)
    missing = github.NoInstallationError("lonely-org", [])
    with (
        patch(f"{_MOD}.write_output"),
        patch(f"{_MOD}.github.target_org", side_effect=missing),
        pytest.raises(SystemExit) as excinfo,
    ):
        main([*argv, "--repo", "lonely-org/docs"])
    assert excinfo.value.code == 1
    err = capsys.readouterr().err
    assert "the GitHub App has no installation for owner 'lonely-org'" in err
    assert "release evidence cannot be read" not in err
