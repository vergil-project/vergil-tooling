"""Tests for vergil_tooling.lib.container."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING
from unittest.mock import MagicMock, patch

import pytest

from vergil_tooling.lib.config import ConfigError
from vergil_tooling.lib.container import (
    _NPM_GLOBAL_ROOT,
    NEVER_FORWARDED,
    NEVER_FORWARDED_PREFIXES,
    PYCACHE_PREFIX,
    VALID_PREFIXES,
    VERSION_WINDOW_MOUNT,
    PackageJsonError,
    assert_docker_available,
    build_container_args,
    build_docker_args,
    container_platform,
    default_image,
    detect_language,
    detect_runtime,
    docker_platform,
    read_package_json,
    repo_resolution,
    report_package_json_error,
    resolve_language,
    resolve_prefix,
    version_window_override,
    withheld_reason,
    workspace_mount_args,
    worktree_parent_gitdir,
)
from vergil_tooling.lib.versions.resolve import ResolutionError
from vergil_tooling.lib.versions.window import WINDOW_ENV, WindowError

if TYPE_CHECKING:
    from pathlib import Path


# -- detect_runtime -----------------------------------------------------------


class TestDetectRuntime:
    def test_prefers_nerdctl(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("shutil.which", lambda cmd: f"/usr/bin/{cmd}")
        assert detect_runtime() == "nerdctl"

    def test_falls_back_to_docker(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            "shutil.which", lambda cmd: "/usr/bin/docker" if cmd == "docker" else None
        )
        assert detect_runtime() == "docker"

    def test_exits_if_none(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("shutil.which", lambda cmd: None)
        with pytest.raises(SystemExit):
            detect_runtime()


# -- detect_language ----------------------------------------------------------


def test_detect_python(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[project]\n")
    assert detect_language(tmp_path) == "python"


def test_detect_go(tmp_path: Path) -> None:
    (tmp_path / "go.mod").write_text("module example\n")
    assert detect_language(tmp_path) == "go"


def test_detect_rust(tmp_path: Path) -> None:
    (tmp_path / "Cargo.toml").write_text("[package]\n")
    assert detect_language(tmp_path) == "rust"


def test_detect_none(tmp_path: Path) -> None:
    assert detect_language(tmp_path) == ""


def test_detect_cpp_conanfile_py(tmp_path: Path) -> None:
    # C++ needs BOTH a CMakeLists.txt and a conanfile — the pair is the marker.
    (tmp_path / "CMakeLists.txt").write_text("")
    (tmp_path / "conanfile.py").write_text("")
    assert detect_language(tmp_path) == "cpp"


def test_detect_cpp_conanfile_txt(tmp_path: Path) -> None:
    (tmp_path / "CMakeLists.txt").write_text("")
    (tmp_path / "conanfile.txt").write_text("")
    assert detect_language(tmp_path) == "cpp"


def test_detect_cpp_requires_cmakelists(tmp_path: Path) -> None:
    # A conanfile alone (no CMakeLists.txt) is not enough to claim cpp.
    (tmp_path / "conanfile.py").write_text("")
    assert detect_language(tmp_path) == ""


def test_detect_cpp_requires_conanfile(tmp_path: Path) -> None:
    # A CMakeLists.txt alone (no conanfile) is not enough to claim cpp.
    (tmp_path / "CMakeLists.txt").write_text("")
    assert detect_language(tmp_path) == ""


def test_detect_typescript_tsconfig(tmp_path: Path) -> None:
    # A tsconfig.json is a sufficient TypeScript marker on its own.
    (tmp_path / "tsconfig.json").write_text("{}")
    assert detect_language(tmp_path) == "typescript"


def test_detect_typescript_package_json_dev_dep(tmp_path: Path) -> None:
    # A package.json carrying a `typescript` devDependency is a TypeScript marker.
    (tmp_path / "package.json").write_text('{"devDependencies": {"typescript": "^5.4.0"}}')
    assert detect_language(tmp_path) == "typescript"


def test_package_json_without_typescript_is_not_typescript(tmp_path: Path) -> None:
    # A plain (JS-only) package.json with no `typescript` devDependency and no
    # tsconfig.json is a real "not TypeScript" answer, not a failure.
    (tmp_path / "package.json").write_text('{"devDependencies": {"eslint": "^9.0.0"}}')
    assert detect_language(tmp_path) == ""


def test_detect_typescript_bare_package_json_not_detected(tmp_path: Path) -> None:
    # A package.json with no devDependencies block at all is not a TS marker.
    (tmp_path / "package.json").write_text('{"name": "example"}')
    assert detect_language(tmp_path) == ""


def test_detect_typescript_package_json_without_ts_dep_and_tsconfig(tmp_path: Path) -> None:
    # A parsed package.json without the dep does not undo the tsconfig.json marker.
    (tmp_path / "package.json").write_text('{"name": "example"}')
    (tmp_path / "tsconfig.json").write_text("{}")
    assert detect_language(tmp_path) == "typescript"


def test_malformed_package_json_errors(tmp_path: Path) -> None:
    # A package.json that is not JSON is an error naming the file and the fix,
    # never "not TypeScript" (epic vergil-project/.github#1174 §6.7).
    path = tmp_path / "package.json"
    path.write_text("{not json")
    with pytest.raises(PackageJsonError) as excinfo:
        detect_language(tmp_path)
    msg = str(excinfo.value)
    assert msg.startswith(f"package.json at {path} cannot be parsed: ")
    assert msg.endswith(". Fix: correct the JSON")


def test_malformed_package_json_with_tsconfig_errors(tmp_path: Path) -> None:
    # A tsconfig.json does not hide a broken package.json.
    (tmp_path / "package.json").write_text("{not json")
    (tmp_path / "tsconfig.json").write_text("{}")
    with pytest.raises(PackageJsonError, match="cannot be parsed"):
        detect_language(tmp_path)


def test_package_json_array_errors(tmp_path: Path) -> None:
    # Valid JSON that is not an object is not a package.json.
    (tmp_path / "package.json").write_text('["typescript"]')
    with pytest.raises(PackageJsonError, match="the top level is a JSON list, not an object"):
        detect_language(tmp_path)


def test_read_package_json_returns_object(tmp_path: Path) -> None:
    path = tmp_path / "package.json"
    path.write_text('{"name": "example", "devDependencies": {"typescript": "^6.0.0"}}')
    assert read_package_json(path) == {
        "name": "example",
        "devDependencies": {"typescript": "^6.0.0"},
    }


def test_read_package_json_unreadable_errors(tmp_path: Path) -> None:
    # A path that cannot be read (here a directory) names the OS failure.
    path = tmp_path / "package.json"
    path.mkdir()
    with pytest.raises(PackageJsonError, match=r"cannot be parsed: Is a directory\. Fix"):
        read_package_json(path)


def test_read_package_json_not_utf8_errors(tmp_path: Path) -> None:
    path = tmp_path / "package.json"
    path.write_bytes(b'{"name": "\xff"}')
    with pytest.raises(PackageJsonError, match="cannot be parsed: not UTF-8"):
        read_package_json(path)


def test_report_package_json_error_prints_and_exits(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as excinfo:
        report_package_json_error(PackageJsonError("package.json at /r cannot be parsed: x"))
    assert excinfo.value.code == 1
    captured = capsys.readouterr()
    assert captured.err == "ERROR: package.json at /r cannot be parsed: x\n"
    assert captured.out == ""


# -- resolve_language ---------------------------------------------------------

# A minimal valid vergil.toml whose [project].primary-language we vary per test.
_RESOLVE_TOML = """\
[project]
repository-type = "library"
versioning-scheme = "semver"
branching-model = "library-release"
release-model = "tagged-release"
primary-language = "{lang}"

[dependencies]
vergil = "v2.0"

[ci]
versions = ["{version}"]
"""


def _write_vergil(tmp_path: Path, *, lang: str, version: str = "3.14") -> None:
    (tmp_path / "vergil.toml").write_text(_RESOLVE_TOML.format(lang=lang, version=version))


def test_resolve_language_asserted_wins_without_markers(tmp_path: Path) -> None:
    # The bootstrap case (issue #2858): a repo declares cpp but has none of the
    # C++ filesystem markers yet. The asserted language must still resolve to cpp
    # so the C++ image is selected instead of the base image.
    _write_vergil(tmp_path, lang="cpp", version="clang-20")
    assert resolve_language(tmp_path) == "cpp"


def test_resolve_language_asserted_wins_over_conflicting_markers(tmp_path: Path) -> None:
    # An asserted language overrides a conflicting filesystem marker: the repo
    # declares go but also carries a pyproject.toml.
    _write_vergil(tmp_path, lang="go")
    (tmp_path / "pyproject.toml").write_text("[project]\n")
    assert resolve_language(tmp_path) == "go"


def test_resolve_language_falls_back_to_detection_without_config(tmp_path: Path) -> None:
    # No vergil.toml: fall back to filesystem detection.
    (tmp_path / "pyproject.toml").write_text("[project]\n")
    assert resolve_language(tmp_path) == "python"


def test_resolve_language_falls_back_when_language_unset(tmp_path: Path) -> None:
    # A config that omits primary-language asserts nothing; detection wins.
    toml = (
        "[project]\n"
        'repository-type = "infrastructure"\n'
        'versioning-scheme = "semver"\n'
        'branching-model = "library-release"\n'
        'release-model = "tagged-release"\n'
        "\n[dependencies]\n"
        'vergil = "v2.0"\n'
        '\n[ci]\nversions = ["3.14"]\n'
    )
    (tmp_path / "vergil.toml").write_text(toml)
    (tmp_path / "go.mod").write_text("module example\n")
    assert resolve_language(tmp_path) == "go"


def test_declared_language_skips_detection(tmp_path: Path) -> None:
    # A declared primary-language never reads package.json, so a broken one does
    # not change the answer (the fixtures declare theirs).
    _write_vergil(tmp_path, lang="typescript", version="node-24")
    (tmp_path / "package.json").write_text("{not json")
    assert resolve_language(tmp_path) == "typescript"


def test_resolve_language_detection_reports_broken_package_json(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text("{not json")
    with pytest.raises(PackageJsonError):
        resolve_language(tmp_path)


def test_resolve_language_empty_when_neither_asserted_nor_detected(tmp_path: Path) -> None:
    # No config and no markers: empty, exactly like detect_language.
    assert resolve_language(tmp_path) == ""


# -- default_image / repo_resolution -----------------------------------------
#
# The image comes from the resolver's primary version, read from the fixture
# window (conftest's VRG_VERSION_WINDOW): python 3.14/3.13/3.12, cpp clang
# 20/19 and gcc 14, typescript node 24/22.


def _write_config(
    root: Path, language: str, *, versions: list[str] | None = None, repo_type: str = "tooling"
) -> None:
    pin = "" if versions is None else "versions = [" + ", ".join(f'"{v}"' for v in versions) + "]"
    (root / "vergil.toml").write_text(
        "[project]\n"
        f'repository-type = "{repo_type}"\n'
        'versioning-scheme = "semver"\n'
        'branching-model = "library-release"\n'
        'release-model = "tagged-release"\n'
        f'primary-language = "{language}"\n'
        "[dependencies]\n"
        'vergil = "v2.1"\n'
        f"[ci]\n{pin}\n"
    )


def _image(root: Path, language: str, *, prefix: str = "prod") -> str:
    return default_image(repo_resolution(root, language), prefix=prefix)


def test_default_image_no_resolution_no_fallback() -> None:
    assert default_image(None) == ""


def test_default_image_no_resolution_with_fallback() -> None:
    assert default_image(None, fallback=True) == "ghcr.io/vergil-project/prod-base:latest"


def test_default_image_fallback_dev_prefix() -> None:
    assert default_image(None, fallback=True, prefix="dev") == (
        "ghcr.io/vergil-project/dev-base:latest"
    )


def _write_prefix(root: Path, prefix: str) -> None:
    _write_config(root, "python")
    text = (root / "vergil.toml").read_text()
    (root / "vergil.toml").write_text(
        text + f'[container]\nenv-prefixes = []\nprefix = "{prefix}"\n'
    )


def test_resolve_prefix_no_config_no_flag_is_prod(tmp_path: Path) -> None:
    assert resolve_prefix(tmp_path) == "prod"


def test_resolve_prefix_config_without_prefix_key_is_prod(tmp_path: Path) -> None:
    _write_config(tmp_path, "python")
    assert resolve_prefix(tmp_path) == "prod"


def test_resolve_prefix_config_dev(tmp_path: Path) -> None:
    _write_prefix(tmp_path, "dev")
    assert resolve_prefix(tmp_path) == "dev"


def test_resolve_prefix_config_prod(tmp_path: Path) -> None:
    _write_prefix(tmp_path, "prod")
    assert resolve_prefix(tmp_path) == "prod"


def test_resolve_prefix_flag_overrides_config(tmp_path: Path) -> None:
    _write_prefix(tmp_path, "dev")
    assert resolve_prefix(tmp_path, "prod") == "prod"


def test_resolve_prefix_flag_overrides_default_without_config(tmp_path: Path) -> None:
    assert resolve_prefix(tmp_path, "dev") == "dev"


def test_resolve_prefix_flag_prod_over_config_prod(tmp_path: Path) -> None:
    _write_prefix(tmp_path, "prod")
    assert resolve_prefix(tmp_path, "prod") == "prod"


def test_resolve_prefix_invalid_flag_raises_naming_value(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="invalid prefix 'staging'"):
        resolve_prefix(tmp_path, "staging")


def test_resolve_prefix_invalid_configured_value_raises(tmp_path: Path) -> None:
    _write_config(tmp_path, "python")
    text = (tmp_path / "vergil.toml").read_text()
    (tmp_path / "vergil.toml").write_text(
        text + '[container]\nenv-prefixes = []\nprefix = "staging"\n'
    )
    with pytest.raises(ConfigError, match="staging"):
        resolve_prefix(tmp_path)


def test_valid_prefixes_are_dev_and_prod() -> None:
    assert VALID_PREFIXES == ("dev", "prod")


def test_default_image_unpinned_app_is_newest_window_version(tmp_path: Path) -> None:
    _write_config(tmp_path, "python")
    assert _image(tmp_path, "python") == "ghcr.io/vergil-project/prod-python:3.14"


def test_default_image_unpinned_library_primary_is_newest(tmp_path: Path) -> None:
    _write_config(tmp_path, "python", repo_type="library")
    assert _image(tmp_path, "python") == "ghcr.io/vergil-project/prod-python:3.14"


def test_default_image_pin_wins(tmp_path: Path) -> None:
    _write_config(tmp_path, "python", versions=["3.12"])
    assert _image(tmp_path, "python") == "ghcr.io/vergil-project/prod-python:3.12"


def test_default_image_pinned_library_primary_is_newest_pin(tmp_path: Path) -> None:
    # The primary is the newest resolved version, not the first list entry.
    _write_config(tmp_path, "python", versions=["3.12", "3.13"], repo_type="library")
    assert _image(tmp_path, "python") == "ghcr.io/vergil-project/prod-python:3.13"


def test_default_image_dev_prefix(tmp_path: Path) -> None:
    _write_config(tmp_path, "python")
    assert _image(tmp_path, "python", prefix="dev") == "ghcr.io/vergil-project/dev-python:3.14"


def test_default_image_cpp_family_rides_the_suffix(tmp_path: Path) -> None:
    # clang-20 resolves to prod-cpp-clang:20: the family is the window
    # family's image suffix and only the version is the tag.
    _write_config(tmp_path, "cpp", versions=["clang-20"])
    assert _image(tmp_path, "cpp") == "ghcr.io/vergil-project/prod-cpp-clang:20"


def test_default_image_cpp_gcc(tmp_path: Path) -> None:
    _write_config(tmp_path, "cpp", versions=["gcc-14"])
    assert _image(tmp_path, "cpp", prefix="dev") == "ghcr.io/vergil-project/dev-cpp-gcc:14"


def test_default_image_typescript_node(tmp_path: Path) -> None:
    _write_config(tmp_path, "typescript", versions=["node-22"])
    assert _image(tmp_path, "typescript") == "ghcr.io/vergil-project/prod-ts-node:22"


def test_repo_resolution_pin_outside_window_is_fatal(tmp_path: Path) -> None:
    # No fallback image: a pin the window no longer builds stops the run.
    _write_config(tmp_path, "python", versions=["3.11"])
    with pytest.raises(ResolutionError, match=r"3\.11"):
        repo_resolution(tmp_path, "python")


def test_repo_resolution_no_config_no_language_is_none(tmp_path: Path) -> None:
    assert repo_resolution(tmp_path, "") is None


def test_repo_resolution_detected_language_without_config_is_fatal(tmp_path: Path) -> None:
    # A language detected from files, with no vergil.toml, has no Vergil ref to
    # read the window at; there is no built-in default to fall back to.
    with pytest.raises(ResolutionError, match=r"no vergil\.toml"):
        repo_resolution(tmp_path, "python")


def test_repo_resolution_detected_language_stands_in(tmp_path: Path) -> None:
    # A vergil.toml with no primary-language resolves the detected language.
    (tmp_path / "vergil.toml").write_text(
        "[project]\n"
        'repository-type = "tooling"\n'
        'versioning-scheme = "semver"\n'
        'branching-model = "library-release"\n'
        'release-model = "tagged-release"\n'
        "[dependencies]\n"
        'vergil = "v2.1"\n'
        "[ci]\n"
    )
    resolution = repo_resolution(tmp_path, "go")
    assert resolution is not None
    assert resolution.versions == ("1.26",)


# -- container_platform -------------------------------------------------------


@pytest.mark.parametrize(
    ("machine", "expected"),
    [
        ("arm64", "linux/arm64"),
        ("aarch64", "linux/arm64"),
        ("x86_64", "linux/amd64"),
        ("AMD64", "linux/amd64"),
    ],
)
def test_container_platform_known(machine: str, expected: str) -> None:
    with patch("vergil_tooling.lib.container.platform.machine", return_value=machine):
        assert container_platform() == expected


def test_container_platform_unknown_defaults_to_amd64() -> None:
    with patch("vergil_tooling.lib.container.platform.machine", return_value="riscv64"):
        assert container_platform() == "linux/amd64"


# -- docker_platform alias ----------------------------------------------------


def test_docker_platform_alias() -> None:
    assert docker_platform is container_platform


# -- workspace_mount_args -----------------------------------------------------


def test_workspace_mount_args_python_masks_venv(tmp_path: Path) -> None:
    # A Python repo gets the bind mount, workdir, AND the anonymous `.venv`
    # mask together — one source of truth shared by the run and cache-build
    # paths so a mount site can't reintroduce host-venv corruption (#2495).
    (tmp_path / "pyproject.toml").write_text("[project]\n")
    args = workspace_mount_args(tmp_path)
    assert args == ["-v", f"{tmp_path}:/workspace", "-w", "/workspace", "-v", "/workspace/.venv"]


def test_workspace_mount_args_non_python_omits_venv_mask(tmp_path: Path) -> None:
    # A non-Python repo has no `.venv` to protect, so no mask is added (#2495).
    (tmp_path / "go.mod").write_text("module example\n")
    args = workspace_mount_args(tmp_path)
    assert args == ["-v", f"{tmp_path}:/workspace", "-w", "/workspace"]
    assert "/workspace/.venv" not in args


def test_workspace_mount_args_asserted_python_masks_venv_without_markers(tmp_path: Path) -> None:
    # The venv mask keys off the asserted language too (issue #2858): a repo that
    # declares python but has no pyproject.toml marker yet still gets the mask, so
    # the mount decision matches the image the same asserted language selects.
    _write_vergil(tmp_path, lang="python")
    args = workspace_mount_args(tmp_path)
    assert "/workspace/.venv" in args


# -- build_container_args -----------------------------------------------------


def test_build_container_args_basic(tmp_path: Path) -> None:
    with patch.dict("os.environ", {}, clear=True):
        args = build_container_args(tmp_path, "img:1", ["echo", "hello"], runtime="docker")
    assert args[0:3] == ["docker", "run", "--rm"]
    assert any(a.startswith("--platform=linux/") for a in args)
    assert "--pull=always" in args
    assert f"{tmp_path}:/workspace" in args
    assert "img:1" in args
    assert args[-2:] == ["echo", "hello"]


def test_build_container_args_nerdctl(tmp_path: Path) -> None:
    with patch.dict("os.environ", {}, clear=True):
        args = build_container_args(tmp_path, "img:1", ["echo", "hello"], runtime="nerdctl")
    assert args[0:3] == ["nerdctl", "run", "--rm"]


def _env_value(args: list[str], name: str) -> str | None:
    """Return the value passed via ``-e NAME=value``, or None if absent."""
    for i, a in enumerate(args):
        if a == "-e" and i + 1 < len(args) and args[i + 1].startswith(f"{name}="):
            return args[i + 1].split("=", 1)[1]
    return None


def test_build_container_args_defaults_uv_link_mode_copy(tmp_path: Path) -> None:
    # The uv cache and the /workspace venv target are on different filesystems,
    # so uv falls back to copy; we pin it to copy to silence the warning (#2461).
    with patch.dict("os.environ", {}, clear=True):
        args = build_container_args(tmp_path, "img:1", ["cmd"], runtime="docker")
    assert _env_value(args, "UV_LINK_MODE") == "copy"


def test_build_container_args_respects_host_uv_link_mode(tmp_path: Path) -> None:
    # An operator's explicit UV_LINK_MODE wins over the copy default.
    with patch.dict("os.environ", {"UV_LINK_MODE": "hardlink"}, clear=True):
        args = build_container_args(tmp_path, "img:1", ["cmd"], runtime="docker")
    assert _env_value(args, "UV_LINK_MODE") == "hardlink"


def test_build_container_args_defaults_pycache_prefix_off_mount(tmp_path: Path) -> None:
    # Bytecode must never land on the bind-mounted tree: concurrent xdist
    # writes over the macOS<->container mount left truncated .pyc files that
    # broke later runs (#3111). The prefix is container-local, not /workspace.
    with patch.dict("os.environ", {}, clear=True):
        args = build_container_args(tmp_path, "img:1", ["cmd"], runtime="docker")
    prefix = _env_value(args, "PYTHONPYCACHEPREFIX")
    assert prefix == PYCACHE_PREFIX
    assert not prefix.startswith("/workspace")


def test_build_container_args_pycache_prefix_applies_to_nerdctl(tmp_path: Path) -> None:
    with patch.dict("os.environ", {}, clear=True):
        args = build_container_args(tmp_path, "img:1", ["cmd"], runtime="nerdctl")
    assert _env_value(args, "PYTHONPYCACHEPREFIX") == PYCACHE_PREFIX


def test_build_container_args_pycache_prefix_precedes_image(tmp_path: Path) -> None:
    # Options after the image would be passed to the command, not the runtime.
    with patch.dict("os.environ", {}, clear=True):
        args = build_container_args(tmp_path, "img:1", ["cmd"], runtime="docker")
    assert args.index(f"PYTHONPYCACHEPREFIX={PYCACHE_PREFIX}") < args.index("img:1")


def test_build_container_args_respects_host_pycache_prefix(tmp_path: Path) -> None:
    # An operator's explicit PYTHONPYCACHEPREFIX wins over the default.
    with patch.dict("os.environ", {"PYTHONPYCACHEPREFIX": "/var/cache/py"}, clear=True):
        args = build_container_args(tmp_path, "img:1", ["cmd"], runtime="docker")
    assert _env_value(args, "PYTHONPYCACHEPREFIX") == "/var/cache/py"


def test_build_container_args_empty_host_pycache_prefix_uses_default(tmp_path: Path) -> None:
    # An empty value would disable the prefix and put bytecode back on the
    # mount, so it is treated as unset rather than forwarded.
    with patch.dict("os.environ", {"PYTHONPYCACHEPREFIX": ""}, clear=True):
        args = build_container_args(tmp_path, "img:1", ["cmd"], runtime="docker")
    assert _env_value(args, "PYTHONPYCACHEPREFIX") == PYCACHE_PREFIX


def test_build_container_args_env_prefix_passthrough_cannot_override_pycache_prefix(
    tmp_path: Path,
) -> None:
    # A consumer's [container].env-prefixes matching PYTHON* forwards the bare
    # name; the explicit `-e NAME=value` comes later and carries the same
    # resolved value, so the passthrough can never reintroduce on-mount bytecode
    # (the runtime applies the last `-e` for a name).
    with patch.dict("os.environ", {"PYTHONPYCACHEPREFIX": ""}, clear=True):
        args = build_container_args(
            tmp_path, "img:1", ["cmd"], runtime="docker", env_prefixes=("PYTHON",)
        )
    bare = args.index("PYTHONPYCACHEPREFIX")
    explicit = args.index(f"PYTHONPYCACHEPREFIX={PYCACHE_PREFIX}")
    assert bare < explicit


def test_build_container_args_extra_env_after_passthrough(tmp_path: Path) -> None:
    # extra_env is emitted as `-e NAME=value` after the env-prefixes
    # passthrough, so a forwarded host variable cannot override it (#3322).
    with patch.dict("os.environ", {"VRG_TEST_CONTEXT": "bogus"}, clear=True):
        args = build_container_args(
            tmp_path,
            "img:1",
            ["cmd"],
            runtime="docker",
            env_prefixes=("VRG_",),
            extra_env={"VRG_TEST_CONTEXT": "local-vm", "VRG_TEST_WORKERS": "12"},
        )
    assert args.index("VRG_TEST_CONTEXT") < args.index("VRG_TEST_CONTEXT=local-vm")
    assert "VRG_TEST_WORKERS=12" in args


def test_build_container_args_env_names_forward_by_name_only(tmp_path: Path) -> None:
    # env_names are emitted as bare `-e NAME`, so the runtime reads the value
    # from its own environment and a secret never lands in the argv (#2902).
    with patch.dict("os.environ", {"SECRET_NAME": "do-not-print-me"}, clear=True):
        args = build_container_args(
            tmp_path, "img:1", ["cmd"], runtime="docker", env_names=("SECRET_NAME",)
        )
    idx = args.index("SECRET_NAME")
    assert args[idx - 1] == "-e"
    assert not any("do-not-print-me" in a for a in args)


def test_build_container_args_masks_venv_for_python(tmp_path: Path) -> None:
    # A Python repo gets an anonymous volume masking the bind-mounted host
    # `.venv`, so in-container `uv sync` builds a throwaway venv that cannot
    # corrupt the host venv (#2486).
    (tmp_path / "pyproject.toml").write_text("[project]\n")
    with patch.dict("os.environ", {}, clear=True):
        args = build_container_args(tmp_path, "img:1", ["cmd"], runtime="docker")
    assert "/workspace/.venv" in args
    idx = args.index("/workspace/.venv")
    assert args[idx - 1] == "-v"


def test_build_container_args_omits_venv_mask_for_non_python(tmp_path: Path) -> None:
    # A non-Python repo has no `.venv` to protect, so no mask is added (#2486).
    (tmp_path / "go.mod").write_text("module example\n")
    with patch.dict("os.environ", {}, clear=True):
        args = build_container_args(tmp_path, "img:1", ["cmd"], runtime="docker")
    assert "/workspace/.venv" not in args


_TOML_WITH_BUILD_COMMAND = """\
[project]
repository-type = "library"
versioning-scheme = "semver"
branching-model = "library-release"
release-model = "tagged-release"
primary-language = "typescript"

[dependencies]
vergil = "v2.0"

[ci]
versions = ["node-24"]

[container]
env-prefixes = []
build-command = "npm install -g is-number"
"""


def test_build_container_args_sets_node_path_when_build_command_declared(
    tmp_path: Path,
) -> None:
    # A [container].build-command global install bakes a library outside
    # /workspace but off Node's default require path; NODE_PATH points at the
    # npm global root so it resolves (#2781).
    (tmp_path / "vergil.toml").write_text(_TOML_WITH_BUILD_COMMAND)
    with patch.dict("os.environ", {}, clear=True):
        args = build_container_args(tmp_path, "img:1", ["cmd"], runtime="docker")
    assert _env_value(args, "NODE_PATH") == _NPM_GLOBAL_ROOT
    assert _NPM_GLOBAL_ROOT == "/usr/lib/node_modules"


def test_build_container_args_no_node_path_without_build_command(tmp_path: Path) -> None:
    # No build-command ⇒ behaviour is byte-identical to before: no NODE_PATH is
    # injected for any repo that declares none (#2781).
    baseline = None
    with patch.dict("os.environ", {}, clear=True):
        baseline = build_container_args(tmp_path, "img:1", ["cmd"], runtime="docker")
    assert _env_value(baseline, "NODE_PATH") is None
    assert "NODE_PATH" not in " ".join(baseline)


def test_build_container_args_no_node_path_when_config_has_no_build_command(
    tmp_path: Path,
) -> None:
    # A vergil.toml present, with a [container] table but no build-command, is
    # still unchanged — the gate is the build-command, not the table.
    (tmp_path / "vergil.toml").write_text(
        _TOML_WITH_BUILD_COMMAND.replace('build-command = "npm install -g is-number"\n', "")
    )
    with patch.dict("os.environ", {}, clear=True):
        args = build_container_args(tmp_path, "img:1", ["cmd"], runtime="docker")
    assert _env_value(args, "NODE_PATH") is None


def test_build_container_args_host_node_path_overrides_default(tmp_path: Path) -> None:
    # An explicit host NODE_PATH wins over the npm-global-root default, so a
    # consumer can point resolution elsewhere (#2781).
    (tmp_path / "vergil.toml").write_text(_TOML_WITH_BUILD_COMMAND)
    with patch.dict("os.environ", {"NODE_PATH": "/custom/modules"}, clear=True):
        args = build_container_args(tmp_path, "img:1", ["cmd"], runtime="docker")
    assert _env_value(args, "NODE_PATH") == "/custom/modules"


def test_build_container_args_host_node_path_ignored_without_build_command(
    tmp_path: Path,
) -> None:
    # The gate is the declared build-command, not the host env: a host NODE_PATH
    # alone does not inject the flag for a repo that declares no build-command.
    with patch.dict("os.environ", {"NODE_PATH": "/custom/modules"}, clear=True):
        args = build_container_args(tmp_path, "img:1", ["cmd"], runtime="docker")
    assert _env_value(args, "NODE_PATH") is None


def test_build_docker_args_basic(tmp_path: Path) -> None:
    with patch.dict("os.environ", {}, clear=True):
        args = build_docker_args(tmp_path, "img:1", ["echo", "hello"])
    assert args[0:3] == ["docker", "run", "--rm"]
    assert any(a.startswith("--platform=linux/") for a in args)
    assert "--pull=always" in args
    assert f"{tmp_path}:/workspace" in args
    assert "img:1" in args
    assert args[-2:] == ["echo", "hello"]


def test_build_docker_args_network(tmp_path: Path) -> None:
    with patch.dict("os.environ", {"DOCKER_NETWORK": "mynet"}, clear=True):
        args = build_docker_args(tmp_path, "img:1", ["cmd"])
    assert "--network" in args
    assert "mynet" in args


def test_build_docker_args_extra_volumes(tmp_path: Path) -> None:
    with patch.dict("os.environ", {"DOCKER_EXTRA_VOLUMES": "/a:/b;/c:/d"}, clear=True):
        args = build_docker_args(tmp_path, "img:1", ["cmd"])
    assert "/a:/b" in args
    assert "/c:/d" in args


def test_build_container_args_mounts_volumes_after_extra_volumes(tmp_path: Path) -> None:
    with patch.dict("os.environ", {"DOCKER_EXTRA_VOLUMES": "/a:/b"}, clear=True):
        args = build_container_args(tmp_path, "img:1", ["cmd"], volumes=("vol:/c", "vol2:/d"))
    assert args.index("/a:/b") < args.index("vol:/c") < args.index("vol2:/d") < args.index("img:1")
    assert args[args.index("vol:/c") - 1] == "-v"
    assert args[args.index("vol2:/d") - 1] == "-v"


def test_build_docker_args_empty_extra_volumes(tmp_path: Path) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    with (
        patch.dict("os.environ", {"DOCKER_EXTRA_VOLUMES": ";"}, clear=True),
        patch("vergil_tooling.lib.container.Path.home", return_value=fake_home),
    ):
        args = build_docker_args(tmp_path, "img:1", ["cmd"])
    v_indices = [i for i, a in enumerate(args) if a == "-v"]
    assert len(v_indices) == 1


def test_build_docker_args_env_passthrough(tmp_path: Path) -> None:
    env = {"MQ_HOST": "localhost", "GH_TOKEN": "tok", "OTHER": "x"}
    with patch.dict("os.environ", env, clear=True):
        args = build_docker_args(tmp_path, "img:1", ["cmd"], env_prefixes=("MQ_",))
    assert "MQ_HOST" in args
    assert "GH_TOKEN" not in args
    assert "OTHER" not in args


def test_build_docker_args_no_prefixes_no_passthrough(tmp_path: Path) -> None:
    env = {"MQ_HOST": "localhost", "GH_TOKEN": "tok", "GITHUB_SHA": "abc"}
    with patch.dict("os.environ", env, clear=True):
        args = build_docker_args(tmp_path, "img:1", ["cmd"])
    assert "MQ_HOST" not in args
    assert "GH_TOKEN" not in args
    assert "GITHUB_SHA" not in args


def test_build_docker_args_no_unrelated_env(tmp_path: Path) -> None:
    with patch.dict("os.environ", {"HOME": "/home/user"}, clear=True):
        args = build_docker_args(tmp_path, "img:1", ["cmd"], env_prefixes=("MQ_",))
    assert "HOME" not in args


def test_build_docker_args_mounts_gitconfig(tmp_path: Path) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    gitconfig = fake_home / ".gitconfig"
    gitconfig.write_text("[user]\n\tname = Test\n")
    with (
        patch.dict("os.environ", {}, clear=True),
        patch("vergil_tooling.lib.container.Path.home", return_value=fake_home),
    ):
        args = build_docker_args(tmp_path, "img:1", ["cmd"])
    assert f"{gitconfig}:/root/.gitconfig:ro" in args


def test_build_docker_args_mounts_ssh_dir(tmp_path: Path) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    ssh_dir = fake_home / ".ssh"
    ssh_dir.mkdir()
    (ssh_dir / "id_rsa").write_text("key\n")
    with (
        patch.dict("os.environ", {}, clear=True),
        patch("vergil_tooling.lib.container.Path.home", return_value=fake_home),
    ):
        args = build_docker_args(tmp_path, "img:1", ["cmd"])
    assert f"{ssh_dir}:/root/.ssh:ro" in args


def test_build_docker_args_no_ssh_dir(tmp_path: Path) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    with (
        patch.dict("os.environ", {}, clear=True),
        patch("vergil_tooling.lib.container.Path.home", return_value=fake_home),
    ):
        args = build_docker_args(tmp_path, "img:1", ["cmd"])
    assert all("/root/.ssh" not in a for a in args)


def test_build_docker_args_no_gitconfig(tmp_path: Path) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    with (
        patch.dict("os.environ", {}, clear=True),
        patch("vergil_tooling.lib.container.Path.home", return_value=fake_home),
    ):
        args = build_docker_args(tmp_path, "img:1", ["cmd"])
    assert all("/root/.gitconfig" not in a for a in args)


# -- assert_docker_available --------------------------------------------------


def test_assert_docker_available_success() -> None:
    mock_result = MagicMock(returncode=0)
    with patch("vergil_tooling.lib.container.subprocess.run", return_value=mock_result):
        assert_docker_available()  # should not raise


def test_assert_docker_available_failure() -> None:
    mock_result = MagicMock(returncode=1)
    with (
        patch("vergil_tooling.lib.container.subprocess.run", return_value=mock_result),
        pytest.raises(SystemExit),
    ):
        assert_docker_available()


def test_assert_docker_available_not_installed() -> None:
    with (
        patch("vergil_tooling.lib.container.subprocess.run", side_effect=FileNotFoundError),
        pytest.raises(SystemExit),
    ):
        assert_docker_available()


def test_assert_docker_available_timeout() -> None:
    with (
        patch(
            "vergil_tooling.lib.container.subprocess.run",
            side_effect=subprocess.TimeoutExpired(cmd="docker version", timeout=15),
        ),
        pytest.raises(SystemExit),
    ):
        assert_docker_available()


# -- worktree_parent_gitdir ---------------------------------------------------


def test_worktree_parent_gitdir_main_worktree(tmp_path: Path) -> None:
    """Main worktree has `.git` as a directory; returns None."""
    (tmp_path / ".git").mkdir()
    assert worktree_parent_gitdir(tmp_path) is None


def test_worktree_parent_gitdir_no_git_at_all(tmp_path: Path) -> None:
    """No `.git` present; returns None (defensive)."""
    assert worktree_parent_gitdir(tmp_path) is None


def test_worktree_parent_gitdir_secondary_worktree(tmp_path: Path) -> None:
    """`.git` file points at <parent>/.git/worktrees/<name>; returns parent .git."""
    parent_git = tmp_path / "main-repo" / ".git"
    parent_git.mkdir(parents=True)
    worktree_metadata = parent_git / "worktrees" / "issue-1-x"
    worktree_metadata.mkdir(parents=True)
    worktree = tmp_path / "main-repo" / ".worktrees" / "issue-1-x"
    worktree.mkdir(parents=True)
    (worktree / ".git").write_text(f"gitdir: {worktree_metadata}\n", encoding="utf-8")

    assert worktree_parent_gitdir(worktree) == parent_git


def test_worktree_parent_gitdir_malformed_no_gitdir_prefix(tmp_path: Path) -> None:
    """Unexpected file content; returns None (don't crash)."""
    (tmp_path / ".git").write_text("not a real gitdir pointer\n", encoding="utf-8")
    assert worktree_parent_gitdir(tmp_path) is None


def test_worktree_parent_gitdir_unrecognized_layout(tmp_path: Path) -> None:
    """`.git` points somewhere that isn't `<parent>/worktrees/<name>`; returns None."""
    target = tmp_path / "elsewhere" / "custom-path"
    target.mkdir(parents=True)
    (tmp_path / ".git").write_text(f"gitdir: {target}\n", encoding="utf-8")
    assert worktree_parent_gitdir(tmp_path) is None


def test_worktree_parent_gitdir_oserror_on_read(tmp_path: Path) -> None:
    """Unreadable `.git` file (permissions, race, etc.) returns None safely."""
    (tmp_path / ".git").write_text("gitdir: /irrelevant\n", encoding="utf-8")
    with patch(
        "vergil_tooling.lib.container.Path.read_text",
        side_effect=OSError("permission denied"),
    ):
        assert worktree_parent_gitdir(tmp_path) is None


def test_build_docker_args_mounts_parent_git_when_worktree(tmp_path: Path) -> None:
    """Issue #293: secondary worktree triggers an extra parent-.git mount
    so the worktree's `.git` gitdir pointer resolves inside the container.
    """
    parent_git = tmp_path / "main-repo" / ".git"
    parent_git.mkdir(parents=True)
    worktree_metadata = parent_git / "worktrees" / "issue-1-x"
    worktree_metadata.mkdir(parents=True)
    worktree = tmp_path / "main-repo" / ".worktrees" / "issue-1-x"
    worktree.mkdir(parents=True)
    (worktree / ".git").write_text(f"gitdir: {worktree_metadata}\n", encoding="utf-8")

    fake_home = tmp_path / "home"
    fake_home.mkdir()
    with (
        patch.dict("os.environ", {}, clear=True),
        patch("vergil_tooling.lib.container.Path.home", return_value=fake_home),
    ):
        args = build_docker_args(worktree, "img:1", ["cmd"])

    assert f"{parent_git}:{parent_git}" in args


def test_build_docker_args_no_extra_mount_for_main_worktree(tmp_path: Path) -> None:
    """Main worktree (`.git` is a directory) gets no extra mount."""
    (tmp_path / ".git").mkdir()
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    with (
        patch.dict("os.environ", {}, clear=True),
        patch("vergil_tooling.lib.container.Path.home", return_value=fake_home),
    ):
        args = build_docker_args(tmp_path, "img:1", ["cmd"])

    # Only the workspace mount; no parent-.git mount.
    v_indices = [i for i, a in enumerate(args) if a == "-v"]
    assert len(v_indices) == 1
    assert args[v_indices[0] + 1] == f"{tmp_path}:/workspace"


# -- pull policy --------------------------------------------------------------


def test_build_docker_args_pull_always_by_default(tmp_path: Path) -> None:
    with patch.dict("os.environ", {}, clear=True):
        args = build_docker_args(tmp_path, "img:1", ["cmd"])
    assert "--pull=always" in args


def test_build_docker_args_pull_never_omits_pull_flag(tmp_path: Path) -> None:
    with patch.dict("os.environ", {}, clear=True):
        args = build_docker_args(tmp_path, "img:1", ["cmd"], pull_policy="never")
    assert "--pull=always" not in args
    assert not any(a.startswith("--pull=") for a in args)


# -- VRG_VERSION_WINDOW override (issue #3392) ---------------------------------


def test_version_window_override_unset_is_none() -> None:
    assert version_window_override({}) is None


def test_version_window_override_reads_os_environ(tmp_path: Path) -> None:
    window_file = tmp_path / "window.json"
    window_file.write_text("{}")
    with patch.dict("os.environ", {WINDOW_ENV: str(window_file)}, clear=True):
        assert version_window_override() == window_file.resolve()


def test_version_window_override_absolutises_relative_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "window.json").write_text("{}")
    monkeypatch.chdir(tmp_path)
    resolved = version_window_override({WINDOW_ENV: "window.json"})
    assert resolved == (tmp_path / "window.json").resolve()
    assert resolved is not None
    assert resolved.is_absolute()


def test_version_window_override_missing_file_names_the_path(tmp_path: Path) -> None:
    missing = tmp_path / "nope" / "window.json"
    with pytest.raises(WindowError, match="not an existing file") as exc:
        version_window_override({WINDOW_ENV: str(missing)})
    assert str(missing.resolve()) in str(exc.value)


def test_version_window_override_directory_is_not_a_file(tmp_path: Path) -> None:
    with pytest.raises(WindowError, match="not an existing file"):
        version_window_override({WINDOW_ENV: str(tmp_path)})


def test_version_window_override_empty_fails() -> None:
    with pytest.raises(WindowError, match="set but empty"):
        version_window_override({WINDOW_ENV: ""})


def test_version_window_override_rejects_colon_path(tmp_path: Path) -> None:
    window_file = tmp_path / "a:b.json"
    window_file.write_text("{}")
    with pytest.raises(WindowError, match="cannot be bind-mounted") as exc:
        version_window_override({WINDOW_ENV: str(window_file)})
    assert str(window_file.resolve()) in str(exc.value)


def test_build_container_args_mounts_version_window_read_only(tmp_path: Path) -> None:
    window_file = tmp_path / "window.json"
    window_file.write_text("{}")
    with patch.dict("os.environ", {}, clear=True):
        args = build_container_args(
            tmp_path, "img:1", ["cmd"], runtime="docker", version_window=window_file
        )
    assert f"{window_file}:{VERSION_WINDOW_MOUNT}:ro" in args
    assert _env_value(args, WINDOW_ENV) == VERSION_WINDOW_MOUNT
    assert args.index(f"{window_file}:{VERSION_WINDOW_MOUNT}:ro") < args.index("img:1")


def test_build_container_args_without_version_window_adds_nothing(tmp_path: Path) -> None:
    with patch.dict("os.environ", {}, clear=True):
        args = build_container_args(tmp_path, "img:1", ["cmd"], runtime="docker")
    assert not any(VERSION_WINDOW_MOUNT in a for a in args)
    assert not any(a.startswith(WINDOW_ENV) for a in args)


def test_build_container_args_never_forwards_raw_window_path(tmp_path: Path) -> None:
    # A VRG_ passthrough must not forward the host path: the container cannot
    # see it. Only the rewritten mount path reaches the container.
    window_file = tmp_path / "window.json"
    window_file.write_text("{}")
    env = {WINDOW_ENV: str(window_file), "VRG_OTHER": "x"}
    with patch.dict("os.environ", env, clear=True):
        args = build_container_args(
            tmp_path,
            "img:1",
            ["cmd"],
            runtime="docker",
            env_prefixes=("VRG_",),
            version_window=window_file,
        )
        bare = build_container_args(
            tmp_path, "img:1", ["cmd"], runtime="docker", env_prefixes=("VRG_",)
        )
    assert "VRG_OTHER" in args
    assert WINDOW_ENV not in args
    assert [a for a in args if a.startswith(f"{WINDOW_ENV}=")] == [
        f"{WINDOW_ENV}={VERSION_WINDOW_MOUNT}"
    ]
    assert WINDOW_ENV not in bare
    assert not any(a.startswith(f"{WINDOW_ENV}=") for a in bare)


# -- names the env-prefixes passthrough never forwards (epic .github#1095) ------


def test_never_forwarded_names_the_window_env() -> None:
    # The constant spells the name literally so container.py keeps importing
    # versions.window lazily; it must still match the window module's name.
    assert "VRG_VERSION_WINDOW" in NEVER_FORWARDED
    assert WINDOW_ENV == "VRG_VERSION_WINDOW"
    assert WINDOW_ENV in NEVER_FORWARDED


def test_env_prefixes_never_forward_rustup_selection(tmp_path: Path) -> None:
    # A RUST prefix also matches rustup's variables, and a forwarded `-e NAME`
    # beats the image's ENV pin: the host must not select the toolchain.
    env = {
        "RUST_LOG": "debug",
        "RUSTUP_TOOLCHAIN": "1.80",
        "RUSTUP_AUTO_INSTALL": "1",
    }
    with patch.dict("os.environ", env, clear=True):
        args = build_container_args(
            tmp_path, "img:1", ["cmd"], runtime="docker", env_prefixes=("RUST",)
        )
    assert "RUST_LOG" in args
    assert args[args.index("RUST_LOG") - 1] == "-e"
    assert "RUSTUP_TOOLCHAIN" not in args
    assert "RUSTUP_AUTO_INSTALL" not in args
    assert not any("RUSTUP_" in a for a in args)


def test_rustup_withheld_with_notice(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # A withheld variable is never dropped silently: rustup's two names each
    # print one notice with their reason.
    env = {"RUST_LOG": "debug", "RUSTUP_TOOLCHAIN": "1.80", "RUSTUP_AUTO_INSTALL": "1"}
    with patch.dict("os.environ", env, clear=True):
        build_container_args(tmp_path, "img:1", ["cmd"], runtime="docker", env_prefixes=("RUST",))
    lines = capsys.readouterr().err.splitlines()
    reason = "it would override the image's Rust toolchain"
    assert sorted(lines) == [
        f"vrg-container-run: not forwarding RUSTUP_AUTO_INSTALL from the host: {reason}",
        f"vrg-container-run: not forwarding RUSTUP_TOOLCHAIN from the host: {reason}",
    ]


def test_window_env_withheld_with_notice(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with patch.dict("os.environ", {WINDOW_ENV: "/host/window.json"}, clear=True):
        build_container_args(tmp_path, "img:1", ["cmd"], runtime="docker", env_prefixes=("VRG_",))
    assert capsys.readouterr().err.splitlines() == [
        f"vrg-container-run: not forwarding {WINDOW_ENV} from the host: "
        "it names a host path the container cannot see"
    ]


# -- Node and npm settings are never forwarded (epic .github#1281, spec §6.3) ---

_NODE_HOST_ENV = {
    "NODE_ENV": "production",
    "NODE_OPTIONS": "--require /host/preload.js",
    "npm_config_registry": "https://registry.example/",
    "NPM_CONFIG_REGISTRY": "https://registry.example/",
    "COREPACK_HOME": "/host/corepack",
    "VOLTA_HOME": "/host/volta",
}
_NODE_PREFIXES = ("NODE", "npm", "NPM", "COREPACK", "VOLTA")
_NODE_REASON = "it would change how Node or npm behaves inside the container"


def test_env_prefixes_withhold_node_and_npm(tmp_path: Path) -> None:
    with patch.dict("os.environ", _NODE_HOST_ENV, clear=True):
        args = build_container_args(
            tmp_path, "img:1", ["cmd"], runtime="docker", env_prefixes=_NODE_PREFIXES
        )
    assert args[args.index("NODE_ENV") - 1] == "-e"
    for name in _NODE_HOST_ENV.keys() - {"NODE_ENV"}:
        assert not any(a == name or a.startswith(f"{name}=") for a in args), name


def test_withheld_variable_prints_a_notice(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with patch.dict("os.environ", _NODE_HOST_ENV, clear=True):
        build_container_args(
            tmp_path, "img:1", ["cmd"], runtime="docker", env_prefixes=_NODE_PREFIXES
        )
    lines = capsys.readouterr().err.splitlines()
    expected = sorted(
        f"vrg-container-run: not forwarding {name} from the host: {_NODE_REASON}"
        for name in _NODE_HOST_ENV.keys() - {"NODE_ENV"}
    )
    assert sorted(lines) == expected


def test_other_node_variables_still_forwarded(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Review Focus 5: of the NODE_* names, only NODE_OPTIONS is withheld.
    env = {"NODE_EXTRA_CA_CERTS": "/host/ca.pem", "NODE_OPTIONS": "--inspect"}
    with patch.dict("os.environ", env, clear=True):
        args = build_container_args(
            tmp_path, "img:1", ["cmd"], runtime="docker", env_prefixes=("NODE",)
        )
    assert args[args.index("NODE_EXTRA_CA_CERTS") - 1] == "-e"
    assert "NODE_OPTIONS" not in args
    assert capsys.readouterr().err.splitlines() == [
        f"vrg-container-run: not forwarding NODE_OPTIONS from the host: {_NODE_REASON}"
    ]


def test_node_path_unchanged(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # NODE_PATH moves where global modules are found, not which Node runs: a
    # NODE prefix neither withholds it nor drops the host override (#2781).
    (tmp_path / "vergil.toml").write_text(_TOML_WITH_BUILD_COMMAND)
    with patch.dict("os.environ", {"NODE_PATH": "/custom/modules"}, clear=True):
        args = build_container_args(
            tmp_path, "img:1", ["cmd"], runtime="docker", env_prefixes=("NODE",)
        )
    assert _env_value(args, "NODE_PATH") == "/custom/modules"
    assert capsys.readouterr().err == ""


def test_nothing_withheld_prints_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with patch.dict("os.environ", {"MQ_HOST": "x"}, clear=True):
        build_container_args(tmp_path, "img:1", ["cmd"], runtime="docker", env_prefixes=("MQ_",))
    assert capsys.readouterr().err == ""


def test_unmatched_withheld_name_prints_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # A notice is printed only for a name the repo's prefixes match.
    env = {"NODE_OPTIONS": "--inspect", "MQ_HOST": "x"}
    with patch.dict("os.environ", env, clear=True):
        build_container_args(tmp_path, "img:1", ["cmd"], runtime="docker", env_prefixes=("MQ_",))
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize(
    ("name", "reason"),
    [
        ("RUSTUP_TOOLCHAIN", "it would override the image's Rust toolchain"),
        ("RUSTUP_AUTO_INSTALL", "it would override the image's Rust toolchain"),
        ("VRG_VERSION_WINDOW", "it names a host path the container cannot see"),
        ("NODE_OPTIONS", _NODE_REASON),
        ("npm_config_cache", _NODE_REASON),
        ("NPM_CONFIG_CACHE", _NODE_REASON),
        ("Npm_Config_Cache", _NODE_REASON),
        ("COREPACK_HOME", _NODE_REASON),
        ("corepack_home", _NODE_REASON),
        ("VOLTA_HOME", _NODE_REASON),
        ("NODE_ENV", None),
        ("NODE_EXTRA_CA_CERTS", None),
        ("NODE_PATH", None),
        ("node_options", None),
        ("NPM_TOKEN", None),
        ("VOLTA", None),
        ("MQ_HOST", None),
    ],
)
def test_withheld_reason(name: str, reason: str | None) -> None:
    assert withheld_reason(name) == reason


def test_never_forwarded_names_and_prefixes() -> None:
    assert "NODE_OPTIONS" in NEVER_FORWARDED
    assert NEVER_FORWARDED_PREFIXES == ("npm_config_", "COREPACK_", "VOLTA_")


def test_read_package_json_missing_names_the_fix(tmp_path: Path) -> None:
    path = tmp_path / "package.json"
    with pytest.raises(PackageJsonError) as excinfo:
        read_package_json(path)
    assert str(excinfo.value) == f"package.json not found at {path}. Fix: create it"
