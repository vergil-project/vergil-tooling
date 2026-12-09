"""Tests for vergil_tooling.bin.vrg_container_cache CLI."""

from __future__ import annotations

import contextlib
import subprocess
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from tests.vergil_tooling.conftest import fixture_tooling_sha, window_default_resolution
from vergil_tooling.bin.vrg_container_cache import main
from vergil_tooling.lib import git as git_lib
from vergil_tooling.lib.cache_prune import CacheImage
from vergil_tooling.lib.live_branches import RepoSetError
from vergil_tooling.lib.versions.resolve import ResolutionError

if TYPE_CHECKING:
    from collections.abc import Generator, Iterator
    from pathlib import Path

# The hermetic listing (conftest) resolves the pin v2.0 in _VALID_TOML to v2.0.7.
_SHA_207 = fixture_tooling_sha("v2.0.7")

_VALID_TOML = """\
[project]
repository-type = "library"
versioning-scheme = "semver"
branching-model = "library-release"
release-model = "tagged-release"
primary-language = "go"

[dependencies]
vergil = "v2.0"

[ci]
versions = ["3.14"]
"""


@pytest.fixture(autouse=True)
def _marker_language_resolution() -> Iterator[None]:
    # Tests drop only a language marker (no vergil.toml); resolve the language
    # to its newest fixture-window version instead of reading a vergil.toml.
    with patch(
        "vergil_tooling.bin.vrg_container_cache.repo_resolution",
        side_effect=window_default_resolution,
    ):
        yield


@pytest.fixture(autouse=True)
def _repo_name() -> Iterator[None]:
    # The tests' repo roots are bare temp directories, not git repositories;
    # every command runs as repo "my-repo" (cache_repo_name, #4162).
    with patch("vergil_tooling.bin.vrg_container_cache.cache_repo_name", return_value="my-repo"):
        yield


@pytest.fixture(autouse=True)
def _cached_tooling() -> Iterator[MagicMock | AsyncMock]:
    # status reads the release a cached image holds from the image; by
    # default it holds the release the pin v2.0 resolves to (v2.0.7).
    with patch(
        "vergil_tooling.bin.vrg_container_cache.cached_tooling", return_value="v2.0.7"
    ) as held:
        yield held


# -- no subcommand ------------------------------------------------------------


def test_no_subcommand() -> None:
    assert main([]) == 1


# -- build subcommand ---------------------------------------------------------


def test_build_calls_ensure(tmp_path: Path) -> None:
    with (
        patch("vergil_tooling.bin.vrg_container_cache.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_container_cache.assert_runtime_available"),
        patch("vergil_tooling.bin.vrg_container_cache.detect_runtime", return_value="docker"),
        patch(
            "vergil_tooling.bin.vrg_container_cache.ensure_cached_image",
            return_value="img:cached",
        ),
    ):
        assert main(["build"]) == 0


def test_build_follows_the_repo_prefix(tmp_path: Path) -> None:
    # No flag here: the cache builds over the base image the repo's [container].prefix names.
    (tmp_path / "vergil.toml").write_text(
        _VALID_TOML + '[container]\nenv-prefixes = []\nprefix = "dev"\n'
    )
    with (
        patch("vergil_tooling.bin.vrg_container_cache.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_container_cache.assert_runtime_available"),
        patch("vergil_tooling.bin.vrg_container_cache.detect_runtime", return_value="docker"),
        patch(
            "vergil_tooling.bin.vrg_container_cache.ensure_cached_image",
            return_value="img:cached",
        ) as ensure,
    ):
        assert main(["build"]) == 0
    assert ensure.call_args[0][2].startswith("ghcr.io/vergil-project/dev-")


def test_build_cache_space_error_fails_cleanly(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from vergil_tooling.lib.cache_space import CacheSpaceError

    with (
        patch("vergil_tooling.bin.vrg_container_cache.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_container_cache.assert_runtime_available"),
        patch("vergil_tooling.bin.vrg_container_cache.detect_runtime", return_value="docker"),
        patch(
            "vergil_tooling.bin.vrg_container_cache.ensure_cached_image",
            side_effect=CacheSpaceError("not enough disk space"),
        ),
    ):
        assert main(["build"]) == 1
    assert "error: not enough disk space" in capsys.readouterr().err


_PY_ENV = {"UV_PYTHON": "3.14", "UV_PYTHON_PREFERENCE": "only-system"}


def test_build_passes_the_resolved_python_env(tmp_path: Path) -> None:
    # The cache build runs with the resolver's container env, as the run does (#3421).
    with (
        patch("vergil_tooling.bin.vrg_container_cache.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_container_cache.assert_runtime_available"),
        patch("vergil_tooling.bin.vrg_container_cache.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_container_cache.resolve_language", return_value="python"),
        patch(
            "vergil_tooling.bin.vrg_container_cache.ensure_cached_image",
            return_value="img:cached",
        ) as ensure,
    ):
        assert main(["build"]) == 0
    assert ensure.call_args.kwargs["build_env"] == _PY_ENV


def test_status_hash_includes_the_resolved_python_env(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # status keys the cache exactly as ensure_cached_image does, env included.
    (tmp_path / "vergil.toml").write_text(_VALID_TOML)
    (tmp_path / "uv.lock").write_text("lock\n")
    from vergil_tooling.lib.container_cache import cache_sensitive_files, compute_cache_hash

    files = cache_sensitive_files(tmp_path, "python")
    h = compute_cache_hash(
        files,
        base_digest="sha256:abc",
        salt=tmp_path.name,
        env=_PY_ENV,
        tooling="v2.0.7",
        tooling_sha=_SHA_207,
    )
    cached = (f"ghcr.io/r/dev-python:3.14--feature-42--{h}", h)
    with (
        patch("vergil_tooling.bin.vrg_container_cache.git.repo_root", return_value=tmp_path),
        patch(
            "vergil_tooling.bin.vrg_container_cache.git.current_branch",
            return_value="feature/42",
        ),
        patch("vergil_tooling.bin.vrg_container_cache.detect_runtime", return_value="docker"),
        patch(
            "vergil_tooling.lib.container_cache.resolve_base_digest",
            return_value=("sha256:abc", True),
        ),
        patch("vergil_tooling.bin.vrg_container_cache.find_cached_image", return_value=cached),
        patch("vergil_tooling.bin.vrg_container_cache.resolve_language", return_value="python"),
        patch(
            "vergil_tooling.bin.vrg_container_cache.default_image",
            return_value="ghcr.io/r/dev-python:3.14",
        ),
    ):
        assert main(["status"]) == 0
    assert "Status:       current" in capsys.readouterr().out


def test_resolution_error_exits_1(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with (
        patch("vergil_tooling.bin.vrg_container_cache.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_container_cache.detect_runtime", return_value="docker"),
        patch(
            "vergil_tooling.bin.vrg_container_cache.repo_resolution",
            side_effect=ResolutionError("pin 3.11 is outside the window"),
        ),
        patch("vergil_tooling.bin.vrg_container_cache.ensure_cached_image") as ensure,
    ):
        assert main(["build"]) == 1
    ensure.assert_not_called()
    assert "error: pin 3.11 is outside the window" in capsys.readouterr().err


# -- status subcommand --------------------------------------------------------


def test_status_no_cache(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with (
        patch("vergil_tooling.bin.vrg_container_cache.git.repo_root", return_value=tmp_path),
        patch(
            "vergil_tooling.bin.vrg_container_cache.git.current_branch",
            return_value="feature/42",
        ),
        patch("vergil_tooling.bin.vrg_container_cache.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_container_cache.find_cached_image", return_value=None),
    ):
        assert main(["status"]) == 0
    assert "No cached image" in capsys.readouterr().out


def test_status_with_cache(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cached = ("img:1.26--feature-42--abcd1234", "abcd1234")
    with (
        patch("vergil_tooling.bin.vrg_container_cache.git.repo_root", return_value=tmp_path),
        patch(
            "vergil_tooling.bin.vrg_container_cache.git.current_branch",
            return_value="feature/42",
        ),
        patch("vergil_tooling.bin.vrg_container_cache.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_container_cache.find_cached_image", return_value=cached),
    ):
        assert main(["status"]) == 0
    out = capsys.readouterr().out
    assert "abcd1234" in out


# -- clean subcommand ---------------------------------------------------------


def test_clean_no_cache(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with (
        patch("vergil_tooling.bin.vrg_container_cache.git.repo_root", return_value=tmp_path),
        patch(
            "vergil_tooling.bin.vrg_container_cache.git.current_branch",
            return_value="feature/42",
        ),
        patch("vergil_tooling.bin.vrg_container_cache.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_container_cache.find_cached_image", return_value=None),
    ):
        assert main(["clean"]) == 0
    assert "No cached image" in capsys.readouterr().out


# -- clean-all subcommand -----------------------------------------------------


def test_clean_removes_existing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cached = ("img:1.26--feature-42--abcd1234", "abcd1234")
    with (
        patch("vergil_tooling.bin.vrg_container_cache.git.repo_root", return_value=tmp_path),
        patch(
            "vergil_tooling.bin.vrg_container_cache.git.current_branch",
            return_value="feature/42",
        ),
        patch("vergil_tooling.bin.vrg_container_cache.detect_runtime", return_value="docker"),
        patch(
            "vergil_tooling.bin.vrg_container_cache.find_cached_image", return_value=cached
        ) as find,
        patch(_CLI + ".remove_images", return_value=[]) as m_remove,
    ):
        assert main(["clean"]) == 0
    # clean removes only this repository's image (#4162).
    assert find.call_args.kwargs["repo"] == "my-repo"
    m_remove.assert_called_once_with([cached[0]], "docker")
    assert "Removed:" in capsys.readouterr().out


def test_clean_fails_loudly_on_rmi_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A failed rmi names the image and the runtime's error and exits 1 (#3566)."""
    cached = ("img:1.26--feature-42--abcd1234", "abcd1234")
    with (
        patch("vergil_tooling.bin.vrg_container_cache.git.repo_root", return_value=tmp_path),
        patch(
            "vergil_tooling.bin.vrg_container_cache.git.current_branch",
            return_value="feature/42",
        ),
        patch("vergil_tooling.bin.vrg_container_cache.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_container_cache.find_cached_image", return_value=cached),
        patch(_CLI + ".remove_images", return_value=[(cached[0], "image is in use")]),
    ):
        assert main(["clean"]) == 1
    out = capsys.readouterr()
    assert "Removed:" not in out.out
    assert f"error: could not remove {cached[0]}: image is in use" in out.err


def test_build_no_caching(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with (
        patch("vergil_tooling.bin.vrg_container_cache.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_container_cache.assert_runtime_available"),
        patch("vergil_tooling.bin.vrg_container_cache.detect_runtime", return_value="docker"),
        patch(
            "vergil_tooling.bin.vrg_container_cache.ensure_cached_image",
            return_value="ghcr.io/r/dev-base:latest",
        ),
        patch(
            "vergil_tooling.bin.vrg_container_cache.default_image",
            return_value="ghcr.io/r/dev-base:latest",
        ),
    ):
        assert main(["build"]) == 0
    assert "No caching applied" in capsys.readouterr().out


# -- status subcommand (branches) --------------------------------------------


def test_status_no_cache_with_expected_tag(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "vergil.toml").write_text(_VALID_TOML)
    with (
        patch("vergil_tooling.bin.vrg_container_cache.git.repo_root", return_value=tmp_path),
        patch(
            "vergil_tooling.bin.vrg_container_cache.git.current_branch",
            return_value="feature/42",
        ),
        patch("vergil_tooling.bin.vrg_container_cache.detect_runtime", return_value="docker"),
        patch(
            "vergil_tooling.lib.container_cache.resolve_base_digest",
            return_value=("sha256:abc", True),
        ),
        patch(
            "vergil_tooling.bin.vrg_container_cache.find_cached_image", return_value=None
        ) as find,
        patch("vergil_tooling.bin.vrg_container_cache.resolve_language", return_value="go"),
        patch(
            "vergil_tooling.bin.vrg_container_cache.default_image",
            return_value="ghcr.io/r/dev-go:1.26",
        ),
    ):
        assert main(["status"]) == 0
    out = capsys.readouterr().out
    # Only this repository's image is looked for, and the tag names it (#4162).
    assert find.call_args.kwargs["repo"] == "my-repo"
    assert "Expected tag: ghcr.io/r/dev-go:1.26--feature-42--my-repo." in out


def test_status_current(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "vergil.toml").write_text(_VALID_TOML)
    from vergil_tooling.lib.container_cache import cache_sensitive_files, compute_cache_hash

    files = cache_sensitive_files(tmp_path, "go")
    # status must compute the hash the same way ensure_cached_image does:
    # salt (repo name) + base digest.
    h = compute_cache_hash(
        files, base_digest="sha256:abc", salt=tmp_path.name, tooling="v2.0.7", tooling_sha=_SHA_207
    )
    cached = (f"ghcr.io/r/dev-go:1.26--feature-42--{h}", h)
    with (
        patch("vergil_tooling.bin.vrg_container_cache.git.repo_root", return_value=tmp_path),
        patch(
            "vergil_tooling.bin.vrg_container_cache.git.current_branch",
            return_value="feature/42",
        ),
        patch("vergil_tooling.bin.vrg_container_cache.detect_runtime", return_value="docker"),
        patch(
            "vergil_tooling.lib.container_cache.resolve_base_digest",
            return_value=("sha256:abc", True),
        ),
        patch("vergil_tooling.bin.vrg_container_cache.find_cached_image", return_value=cached),
        patch("vergil_tooling.bin.vrg_container_cache.resolve_language", return_value="go"),
        patch(
            "vergil_tooling.bin.vrg_container_cache.default_image",
            return_value="ghcr.io/r/dev-go:1.26",
        ),
    ):
        assert main(["status"]) == 0
    assert "current" in capsys.readouterr().out


def test_status_stale(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "vergil.toml").write_text(_VALID_TOML)
    cached = ("ghcr.io/r/dev-go:1.26--feature-42--oldold00", "oldold00")
    with (
        patch("vergil_tooling.bin.vrg_container_cache.git.repo_root", return_value=tmp_path),
        patch(
            "vergil_tooling.bin.vrg_container_cache.git.current_branch",
            return_value="feature/42",
        ),
        patch("vergil_tooling.bin.vrg_container_cache.detect_runtime", return_value="docker"),
        patch(
            "vergil_tooling.lib.container_cache.resolve_base_digest",
            return_value=("sha256:abc", True),
        ),
        patch("vergil_tooling.bin.vrg_container_cache.find_cached_image", return_value=cached),
        patch("vergil_tooling.bin.vrg_container_cache.resolve_language", return_value="go"),
        patch(
            "vergil_tooling.bin.vrg_container_cache.default_image",
            return_value="ghcr.io/r/dev-go:1.26",
        ),
    ):
        assert main(["status"]) == 0
    assert "stale" in capsys.readouterr().out


def test_status_stale_when_base_digest_changes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "vergil.toml").write_text(_VALID_TOML)
    from vergil_tooling.lib.container_cache import cache_sensitive_files, compute_cache_hash

    files = cache_sensitive_files(tmp_path, "go")
    # Cache built against an OLD base digest; the live base now has a NEW digest.
    old_hash = compute_cache_hash(
        files, base_digest="sha256:OLD", salt=tmp_path.name, tooling="v2.0.7", tooling_sha=_SHA_207
    )
    cached = (f"ghcr.io/r/dev-go:1.26--feature-42--{old_hash}", old_hash)
    with (
        patch("vergil_tooling.bin.vrg_container_cache.git.repo_root", return_value=tmp_path),
        patch(
            "vergil_tooling.bin.vrg_container_cache.git.current_branch",
            return_value="feature/42",
        ),
        patch("vergil_tooling.bin.vrg_container_cache.detect_runtime", return_value="docker"),
        patch(
            "vergil_tooling.lib.container_cache.resolve_base_digest",
            return_value=("sha256:NEW", True),
        ),
        patch("vergil_tooling.bin.vrg_container_cache.find_cached_image", return_value=cached),
        patch("vergil_tooling.bin.vrg_container_cache.resolve_language", return_value="go"),
        patch(
            "vergil_tooling.bin.vrg_container_cache.default_image",
            return_value="ghcr.io/r/dev-go:1.26",
        ),
    ):
        assert main(["status"]) == 0
    assert "stale" in capsys.readouterr().out


# -- status and the vergil-tooling release (#4550) ----------------------------


def _go_hash(repo_root: Path, tooling: str, sha: str = "") -> str:
    from vergil_tooling.lib.container_cache import cache_sensitive_files, compute_cache_hash

    files = cache_sensitive_files(repo_root, "go")
    return compute_cache_hash(
        files, base_digest="sha256:abc", salt=repo_root.name, tooling=tooling, tooling_sha=sha
    )


def _line_hash(repo_root: Path, tag: str) -> str:
    """The key of an image built from the line pin v2.0 when it resolved to *tag*."""
    return _go_hash(repo_root, tag, fixture_tooling_sha(tag))


def _status(repo_root: Path, cached: tuple[str, str]) -> int:
    with (
        patch("vergil_tooling.bin.vrg_container_cache.git.repo_root", return_value=repo_root),
        patch(
            "vergil_tooling.bin.vrg_container_cache.git.current_branch",
            return_value="feature/42",
        ),
        patch("vergil_tooling.bin.vrg_container_cache.detect_runtime", return_value="docker"),
        patch(
            "vergil_tooling.lib.container_cache.resolve_base_digest",
            return_value=("sha256:abc", True),
        ),
        patch("vergil_tooling.bin.vrg_container_cache.find_cached_image", return_value=cached),
        patch("vergil_tooling.bin.vrg_container_cache.resolve_language", return_value="go"),
        patch(
            "vergil_tooling.bin.vrg_container_cache.default_image",
            return_value="ghcr.io/r/dev-go:1.26",
        ),
    ):
        return main(["status"])


def test_status_current_names_the_resolved_release(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "vergil.toml").write_text(_VALID_TOML)
    h = _line_hash(tmp_path, "v2.0.7")
    assert _status(tmp_path, (f"ghcr.io/r/dev-go:1.26--feature-42--my-repo.{h}", h)) == 0
    out = capsys.readouterr().out
    assert f"Tooling:      v2.0.7 (pin v2.0, commit {_SHA_207})\n" in out
    assert "Cached with:  v2.0.7" in out
    assert "Status:       current" in out


def test_status_for_the_self_repo_names_no_release(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], _cached_tooling: MagicMock
) -> None:
    (tmp_path / "vergil.toml").write_text(_VALID_TOML)
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "vergil-tooling"\n')
    _cached_tooling.return_value = None
    h = _go_hash(tmp_path, "")
    assert _status(tmp_path, (f"ghcr.io/r/dev-go:1.26--feature-42--my-repo.{h}", h)) == 0
    out = capsys.readouterr().out
    assert "Tooling:      none installed (self-repo uses its local dev version)" in out
    assert "Cached with" not in out
    assert "Status:       current" in out


def test_status_stale_when_the_pinned_line_has_a_newer_release(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], _cached_tooling: MagicMock
) -> None:
    # The image was built when v2.0 resolved to v2.0.6; the index now lists
    # v2.0.7. Nothing else changed, and the cache is not reported current.
    (tmp_path / "vergil.toml").write_text(_VALID_TOML)
    _cached_tooling.return_value = "v2.0.6"
    h = _line_hash(tmp_path, "v2.0.6")
    assert _status(tmp_path, (f"ghcr.io/r/dev-go:1.26--feature-42--my-repo.{h}", h)) == 0
    out = capsys.readouterr().out
    assert "Status:       current" not in out
    assert f"Status:       stale (current hash: {_line_hash(tmp_path, 'v2.0.7')})" in out
    assert "vergil-tooling: the image holds v2.0.6; v2.0 now installs v2.0.7" in out
    assert "vrg-container-cache build rebuilds it now" in out


def test_status_stale_names_an_image_with_no_recorded_release(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], _cached_tooling: MagicMock
) -> None:
    # An image built before #4550 records no release, and its key names none.
    (tmp_path / "vergil.toml").write_text(_VALID_TOML)
    _cached_tooling.return_value = None
    h = _go_hash(tmp_path, "")
    assert _status(tmp_path, (f"ghcr.io/r/dev-go:1.26--feature-42--my-repo.{h}", h)) == 0
    out = capsys.readouterr().out
    assert "Status:       stale" in out
    assert "the image holds an unrecorded release; v2.0 now installs v2.0.7" in out


def test_status_fails_when_the_release_cannot_be_resolved(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    _cached_tooling: MagicMock,
) -> None:
    # Offline, the release v2.0 resolves to is unknown: status says so, names
    # the release the cached image holds, and never reports it current.
    from vergil_tooling.lib import tooling_release
    from vergil_tooling.lib.tooling_install import ToolingInstallError

    def offline(url: str, pattern: str) -> str:
        msg = f"git ls-remote --tags {url} {pattern} failed (exit 128): no route to host"
        raise ToolingInstallError(msg)

    monkeypatch.setattr(tooling_release, "_ls_remote", offline)
    (tmp_path / "vergil.toml").write_text(_VALID_TOML)
    _cached_tooling.return_value = "v2.0.6"
    h = _line_hash(tmp_path, "v2.0.6")
    with patch("vergil_tooling.lib.container_cache.cached_tooling", return_value="v2.0.6"):
        assert _status(tmp_path, (f"ghcr.io/r/dev-go:1.26--feature-42--my-repo.{h}", h)) == 1
    captured = capsys.readouterr()
    assert "Status:" not in captured.out
    assert "error: cannot resolve vergil-tooling v2.0 to a release" in captured.err
    assert "no route to host" in captured.err
    assert "VRG_DOCKER_INSTALL_TAG=v2.0.6 once the network is back" in captured.err


def test_status_with_an_exact_override_needs_no_index(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    _cached_tooling: MagicMock,
) -> None:
    # The offline way out: an exact pin's key is its tag alone, so an image
    # built under VRG_DOCKER_INSTALL_TAG=v2.0.6 is found current with no listing.
    from vergil_tooling.lib import tooling_release

    def no_network(url: str, pattern: str) -> str:
        msg = f"unexpected ls-remote: {url} {pattern}"
        raise AssertionError(msg)

    monkeypatch.setattr(tooling_release, "_ls_remote", no_network)
    monkeypatch.setenv("VRG_DOCKER_INSTALL_TAG", "v2.0.6")
    (tmp_path / "vergil.toml").write_text(_VALID_TOML)
    _cached_tooling.return_value = "v2.0.6"
    h = _go_hash(tmp_path, "v2.0.6")
    assert _status(tmp_path, (f"ghcr.io/r/dev-go:1.26--feature-42--my-repo.{h}", h)) == 0
    out = capsys.readouterr().out
    assert "Tooling:      v2.0.6\n" in out
    assert "Status:       current" in out


# -- clean-all subcommand -----------------------------------------------------


# The runtime's image listing, as clean-all reads it: a cached image in each
# format, and foreign images whose tag holds "--" (#5583).
_CA_CURRENT = "ghcr.io/vergil-project/prod-python:3.14--feature-1--repo-a.0123abcd"
_CA_LEGACY = "ghcr.io/vergil-project/prod-python:3.14--feature-2--0123abcd"
_CA_FOREIGN = ("postgres:16--alpine", "ghcr.io/other/app:1.0--x--y")
_CA_LISTING = MagicMock(
    returncode=0,
    stdout="".join(
        f"{ref}\tid-{i}\n" for i, ref in enumerate([_CA_CURRENT, *_CA_FOREIGN, _CA_LEGACY])
    ),
)


@contextlib.contextmanager
def _clean_all_env(
    listing: MagicMock = _CA_LISTING, *, removed: list[tuple[str, str]] | None = None
) -> Generator[MagicMock | AsyncMock]:
    with (
        patch(_CLI + ".detect_runtime", return_value="docker"),
        patch("vergil_tooling.lib.cache_prune.subprocess.run", return_value=listing),
        patch(_CLI + ".remove_images", return_value=removed or []) as m_remove,
    ):
        yield m_remove


def test_clean_all_is_a_dry_run_by_default(capsys: pytest.CaptureFixture[str]) -> None:
    with _clean_all_env() as m_remove:
        assert main(["clean-all"]) == 0
    m_remove.assert_not_called()
    out = capsys.readouterr().out
    assert f"  {_CA_CURRENT}\n" in out
    assert f"  {_CA_LEGACY}\n" in out
    for foreign in _CA_FOREIGN:
        assert foreign not in out
    assert (
        "Dry run: 2 cached image(s) would be removed; nothing was removed. "
        "Re-run with --apply to remove them."
    ) in out


def test_clean_all_apply_removes_only_cached_images_in_both_formats(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with _clean_all_env() as m_remove:
        assert main(["clean-all", "--apply"]) == 0
    m_remove.assert_called_once_with([_CA_CURRENT, _CA_LEGACY], "docker")
    assert "Removed 2 of 2 cached image(s)." in capsys.readouterr().out


def test_clean_all_never_removes_a_foreign_image_with_a_double_dash_tag() -> None:
    listing = MagicMock(
        returncode=0,
        stdout="postgres:16--alpine\tid-a\nghcr.io/other/app:1.0--x--y\tid-b\n",
    )
    with _clean_all_env(listing) as m_remove:
        assert main(["clean-all", "--apply"]) == 0
    m_remove.assert_not_called()


def test_clean_all_with_no_cached_images_removes_nothing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    listing = MagicMock(returncode=0, stdout="postgres:16--alpine\tid-a\n")
    with _clean_all_env(listing) as m_remove:
        assert main(["clean-all", "--apply"]) == 0
    m_remove.assert_not_called()
    assert "No cached images." in capsys.readouterr().out


def test_clean_all_fails_loudly_on_rmi_error(capsys: pytest.CaptureFixture[str]) -> None:
    """Every image is attempted; each failure is named and the run exits 1 (#3566)."""
    failure = (_CA_LEGACY, "conflict: image is in use")
    with _clean_all_env(removed=[failure]):
        assert main(["clean-all", "--apply"]) == 1
    out = capsys.readouterr()
    assert "Removed 1 of 2 cached image(s)." in out.out
    assert f"error: could not remove {failure[0]}: {failure[1]}" in out.err


def test_clean_all_stops_before_removing_when_the_listing_fails(
    capsys: pytest.CaptureFixture[str],
) -> None:
    listing = MagicMock(returncode=1, stdout="", stderr="cannot connect to daemon\n")
    with _clean_all_env(listing) as m_remove:
        assert main(["clean-all", "--apply"]) == 1
    m_remove.assert_not_called()
    captured = capsys.readouterr()
    assert "Removed" not in captured.out
    assert "error:" in captured.err
    assert "failed: cannot connect to daemon" in captured.err


# -- prune subcommand (#3481) -------------------------------------------------

_CLI = "vergil_tooling.bin.vrg_container_cache"
_PY = "ghcr.io/vergil-project/prod-python"


def _prune_images() -> list[CacheImage]:
    return [
        CacheImage(f"{_PY}:3.14--develop--repo-a.0123abcd", "id-dev", "develop", "repo-a"),
        CacheImage(
            f"{_PY}:3.14--feature-1-live--repo-a.0123abcd", "id-live", "feature-1-live", "repo-a"
        ),
        CacheImage(
            f"{_PY}:3.14--feature-2-gone--repo-a.0123abcd", "id-gone", "feature-2-gone", "repo-a"
        ),
        CacheImage(
            f"{_PY}:3.14--feature-3-used--repo-a.0123abcd", "id-used", "feature-3-used", "repo-a"
        ),
    ]


def _projects(tmp_path: Path) -> Path:
    (tmp_path / "org" / "repo-a" / ".git").mkdir(parents=True)
    return tmp_path


@contextlib.contextmanager
def _prune_env(
    tmp_path: Path, *, removed: list[tuple[str, str]] | None = None
) -> Generator[MagicMock | AsyncMock]:
    repo = (tmp_path / "org" / "repo-a").resolve()
    with (
        patch(_CLI + ".detect_runtime", return_value="nerdctl"),
        patch(_CLI + ".default_repo_roots", return_value=[_projects(tmp_path)]),
        patch(_CLI + ".list_cache_images", return_value=_prune_images()),
        patch(_CLI + ".live_branches", return_value={repo: frozenset({"feature/1-live"})}),
        patch(_CLI + ".images_in_use", return_value={"id-used"}),
        patch(_CLI + ".remove_images", return_value=removed or []) as m_remove,
    ):
        yield m_remove


def test_prune_is_a_dry_run_by_default(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with _prune_env(tmp_path) as m_remove:
        assert main(["prune"]) == 0
    m_remove.assert_not_called()
    out = capsys.readouterr().out
    assert f"Repo set: 1 repo(s) under {tmp_path}" in out
    assert "keep    ghcr.io/vergil-project/prod-python:3.14--develop--repo-a.0123abcd" in out
    assert "(protected branch 'develop')" in out
    assert "(branch 'feature-1-live' live in org/repo-a)" in out
    assert "Unplaced:" not in out
    assert "(in use by a container)" in out
    assert "remove  ghcr.io/vergil-project/prod-python:3.14--feature-2-gone--repo-a.0123abcd" in out
    assert "Dry run: 1 of 4 cached image(s) would be removed." in out


_UNPLACED = f"{_PY}:3.14--develop--spike.0123abcd"


def test_prune_reports_unplaced_images_and_keeps_them(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A protected-branch image of a repo under none of the roots is named, with
    the command to remove it by hand, and never removed (#5000)."""
    images = [*_prune_images(), CacheImage(_UNPLACED, "id-spike", "develop", "spike")]
    with (
        _prune_env(tmp_path) as m_remove,
        patch(_CLI + ".list_cache_images", return_value=images),
    ):
        assert main(["prune"]) == 0
        assert main(["prune", "--apply"]) == 0
    m_remove.assert_called_once_with([f"{_PY}:3.14--feature-2-gone--repo-a.0123abcd"], "nerdctl")
    out = capsys.readouterr().out
    assert (
        f"keep    {_UNPLACED}  (protected branch 'develop' of repository 'spike', "
        "which is not in the repo set; unplaced)"
    ) in out
    assert (
        "Unplaced: 1 cached image(s) of a protected branch name a repository found under "
        f"none of {tmp_path}, so prune keeps them."
    ) in out
    # --root replaces the roots, so the hint keeps the current one (#5000).
    assert f"vrg-container-cache prune --root {tmp_path} --root DIR." in out
    assert f"  nerdctl rmi {_UNPLACED}\n" in out
    assert "Dry run: 1 of 5 cached image(s) would be removed." in out


def test_prune_apply_removes_only_finished_images(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with _prune_env(tmp_path) as m_remove:
        assert main(["prune", "--apply"]) == 0
    m_remove.assert_called_once_with([f"{_PY}:3.14--feature-2-gone--repo-a.0123abcd"], "nerdctl")
    assert "Removed 1 of 1 cached image(s)." in capsys.readouterr().out


def test_prune_apply_fails_loudly_on_rmi_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ref = f"{_PY}:3.14--feature-2-gone--repo-a.0123abcd"
    with _prune_env(tmp_path, removed=[(ref, "image is being used")]):
        assert main(["prune", "--apply"]) == 1
    captured = capsys.readouterr()
    assert "Removed 0 of 1 cached image(s)." in captured.out
    assert f"error: could not remove {ref}: image is being used" in captured.err


def test_prune_root_replaces_the_default(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _projects(tmp_path / "explicit")
    with (
        _prune_env(tmp_path),
        patch(_CLI + ".default_repo_roots") as m_default,
    ):
        assert main(["prune", "--root", str(root)]) == 0
    m_default.assert_not_called()
    assert f"under {root}" in capsys.readouterr().out


def _git(*args: str, cwd: Path) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
    )


def _real_repo(path: Path, *remotes: tuple[str, str]) -> Path:
    path.mkdir(parents=True)
    _git("init", "-q", "-b", "main", cwd=path)
    _git("commit", "-q", "--allow-empty", "-m", "init", cwd=path)
    for name, url in remotes:
        _git("remote", "add", name, url, cwd=path)
    return path


def test_prune_from_outside_a_repo_spans_a_mixed_repo_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # #3624: in App mode, run from a non-repo CWD (as vrg-vm update does from
    # /tmp), a repo with no remotes or an origin off GitHub must not abort the
    # prune; the GitHub repo still reads its origin with its own org's token.
    monkeypatch.setenv("VRG_APP_ID", "12345")
    monkeypatch.setenv("VRG_PRIVATE_KEY_PATH", "/keys/app.pem")
    projects = tmp_path / "projects"
    _git("branch", "feature/2-local", cwd=_real_repo(projects / "me" / "no-remotes"))
    gitlab = _real_repo(projects / "them" / "gitlab", ("origin", "https://gitlab.com/them/r.git"))
    _git("update-ref", "refs/remotes/origin/feature/3-tracked", "HEAD", cwd=gitlab)
    github_repo = _real_repo(projects / "gh-org" / "r", ("origin", "git@github.com:gh-org/r.git"))
    cwd = tmp_path / "elsewhere"
    cwd.mkdir()
    monkeypatch.chdir(cwd)

    def _ls_remote(remote: str, repo: Path) -> set[str]:
        # Only the GitHub repo reaches ls-remote, authenticated as its own org.
        assert repo == github_repo.resolve()
        env = git_lib._git_env(("-C", str(repo), "ls-remote", "--heads", remote))
        assert "Authorization: Basic" in env["GIT_CONFIG_VALUE_0"]
        return {"feature/1-live"}

    def _token(org: str | None) -> str:
        assert org == "gh-org"
        return "ghs_gh_org"

    images = [
        CacheImage(
            f"{_PY}:3.14--feature-{n}--repo-a.0123abcd",
            f"id-{n}",
            f"feature-{n}",
            "repo-a",
        )
        for n in ("1-live", "2-local", "3-tracked", "4-gone")
    ]
    with (
        patch(_CLI + ".detect_runtime", return_value="docker"),
        patch(_CLI + ".list_cache_images", return_value=images),
        patch(_CLI + ".images_in_use", return_value=set()),
        patch("vergil_tooling.lib.live_branches.git.remote_branches", side_effect=_ls_remote),
        patch("vergil_tooling.lib.github.get_installation_token", side_effect=_token),
    ):
        assert main(["prune", "--root", str(projects)]) == 0
    captured = capsys.readouterr()
    assert "Repo set: 3 repo(s)" in captured.out
    assert f"remove  {_PY}:3.14--feature-4-gone--repo-a.0123abcd" in captured.out
    assert "Dry run: 1 of 4 cached image(s) would be removed." in captured.out
    assert f"warning: origin of {gitlab.resolve()} is not on GitHub" in captured.err


def test_prune_refuses_an_empty_repo_set(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with (
        patch(_CLI + ".detect_runtime", return_value="docker"),
        patch(_CLI + ".list_cache_images") as m_list,
    ):
        assert main(["prune", "--root", str(tmp_path)]) == 1
    m_list.assert_not_called()
    assert "no git repositories under" in capsys.readouterr().err


def test_prune_reports_an_undeterminable_repo_set(capsys: pytest.CaptureFixture[str]) -> None:
    with (
        patch(_CLI + ".detect_runtime", return_value="docker"),
        patch(_CLI + ".default_repo_roots", side_effect=RepoSetError("pass --root DIR")),
    ):
        assert main(["prune"]) == 1
    assert "error: pass --root DIR" in capsys.readouterr().err


def test_prune_with_no_cached_images(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with (
        _prune_env(tmp_path),
        patch(_CLI + ".list_cache_images", return_value=[]),
        patch(_CLI + ".live_branches") as m_live,
    ):
        assert main(["prune"]) == 0
    m_live.assert_not_called()
    assert "No cached per-branch images." in capsys.readouterr().out


@pytest.mark.parametrize(
    "error",
    [
        RuntimeError("'nerdctl ps' failed: boom"),
        subprocess.CalledProcessError(128, ("git", "ls-remote"), stderr="fatal: boom"),
    ],
)
def test_prune_stops_before_removing_when_a_lookup_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], error: Exception
) -> None:
    with (
        _prune_env(tmp_path) as m_remove,
        patch(_CLI + ".live_branches", side_effect=error),
    ):
        assert main(["prune", "--apply"]) == 1
    m_remove.assert_not_called()
    assert "boom" in capsys.readouterr().err


# -- a package.json that cannot be parsed (epic vergil-project/.github#1174) ----


@pytest.mark.parametrize("command", ["build", "clean", "status"])
def test_container_cache_reports_broken_package_json(
    command: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "package.json").write_text("{not json")
    with (
        patch("vergil_tooling.bin.vrg_container_cache.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_container_cache.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_container_cache.repo_resolution") as resolution,
        pytest.raises(SystemExit) as excinfo,
    ):
        main([command])
    assert excinfo.value.code == 1
    err = capsys.readouterr().err
    assert err.startswith(f"ERROR: package.json at {tmp_path / 'package.json'} cannot be parsed")
    assert "Traceback" not in err
    resolution.assert_not_called()
