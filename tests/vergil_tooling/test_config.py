"""Tests for vergil_tooling.lib.config."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest

from vergil_tooling.lib.config import (
    _ENUMS,
    DEFAULT_CPP_STD,
    DEFAULT_CPP_STDLIB,
    DEFAULT_TYPESCRIPT_MODULE,
    DEFAULT_TYPESCRIPT_TARGET,
    DEFAULT_VALIDATION_COMMAND,
    INTEGRATION_BRANCH_BY_MODEL,
    REPOSITORY_TYPE_DEFINITIONS,
    CiConfig,
    ConfigError,
    ContainerConfig,
    CppConfig,
    DependencyUpdateConfig,
    MarkdownlintConfig,
    MergeReviewConfig,
    PathRule,
    TestConfig,
    TypeScriptConfig,
    ValidationConfig,
    VmStanza,
    _ci_bool,
    _warn_unrecognized_keys,
    container_build_cache_files,
    container_build_command,
    container_env_prefixes,
    container_prefix,
    container_system_packages,
    declared_primary_language,
    dependency_update_hook,
    integration_branch,
    parse_test_workers,
    parse_vm_stanza,
    read_config,
    single_vendor,
    validation_container_command,
    vrg_install_tag,
)

if TYPE_CHECKING:
    from pathlib import Path


# -- vrg_install_tag -----------------------------------------------------------

_INSTALL_TAG_TOML = """\
[project]
repository-type = "library"
versioning-scheme = "semver"
branching-model = "library-release"
release-model = "tagged-release"
primary-language = "python"

[dependencies]
vergil = "v2.0"

[ci]
versions = ["3.14"]
"""


def test_tag_from_config(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_INSTALL_TAG_TOML)
    with patch.dict("os.environ", {}, clear=True):
        assert vrg_install_tag(tmp_path) == "v2.0"


def test_tag_missing_file(tmp_path: Path) -> None:
    with (
        patch.dict("os.environ", {}, clear=True),
        pytest.raises(FileNotFoundError),
    ):
        vrg_install_tag(tmp_path)


def test_env_override(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_INSTALL_TAG_TOML)
    with patch.dict("os.environ", {"VRG_DOCKER_INSTALL_TAG": "v2.0"}, clear=True):
        assert vrg_install_tag(tmp_path) == "v2.0"


def test_env_override_skips_file_read(tmp_path: Path) -> None:
    with patch.dict("os.environ", {"VRG_DOCKER_INSTALL_TAG": "v2.0"}, clear=True):
        assert vrg_install_tag(tmp_path) == "v2.0"


# -- read_config (vergil.toml) --------------------------------------

_BASE_TOML = """\
[project]
repository-type = "library"
versioning-scheme = "semver"
branching-model = "library-release"
release-model = "tagged-release"
primary-language = "python"

[dependencies]
vergil = "v2.0"
"""

_VALID_TOML = _BASE_TOML + '\n[ci]\nversions = ["3.14"]\n'


def test_read_config_valid(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_VALID_TOML)
    cfg = read_config(tmp_path)
    assert cfg.project.repository_type == "library"
    assert cfg.project.versioning_scheme == "semver"
    assert cfg.project.branching_model == "library-release"
    assert cfg.project.release_model == "tagged-release"
    assert cfg.project.primary_language == "python"
    assert cfg.dependencies["vergil"] == "v2.0"


def test_read_config_actions_extra_allowed_patterns(tmp_path: Path) -> None:
    toml = (
        _VALID_TOML + '\n[actions]\nextra-allowed-patterns = ["dataaxiom/ghcr-cleanup-action@*"]\n'
    )
    (tmp_path / "vergil.toml").write_text(toml)
    cfg = read_config(tmp_path)
    assert cfg.actions.extra_allowed_patterns == ["dataaxiom/ghcr-cleanup-action@*"]


def test_read_config_no_actions_section_defaults_empty(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_VALID_TOML)
    cfg = read_config(tmp_path)
    assert cfg.actions.extra_allowed_patterns == []


def test_read_config_actions_extra_allowed_patterns_not_a_list(tmp_path: Path) -> None:
    toml = _VALID_TOML + '\n[actions]\nextra-allowed-patterns = "nope"\n'
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=r"\[actions\]\.extra-allowed-patterns must be a list"):
        read_config(tmp_path)


def test_read_config_missing_file(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="vergil.toml"):
        read_config(tmp_path)


def test_read_config_invalid_toml(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text("[invalid\n")
    with pytest.raises(ConfigError, match="not valid TOML"):
        read_config(tmp_path)


def test_repository_type_definitions_cover_every_type() -> None:
    # Version resolution reads repository-type (epic vergil-project/.github#407),
    # so every allowed value carries a definition.
    assert set(REPOSITORY_TYPE_DEFINITIONS) == _ENUMS["repository-type"]
    assert all(REPOSITORY_TYPE_DEFINITIONS.values())


# -- declared_primary_language (asserted language for container selection) -----


def test_declared_primary_language_returns_asserted(tmp_path: Path) -> None:
    # The asserted [project].primary-language is authoritative for container
    # selection (issue #2858), independent of any filesystem markers.
    toml = _VALID_TOML.replace('primary-language = "python"', 'primary-language = "cpp"')
    (tmp_path / "vergil.toml").write_text(toml)
    assert declared_primary_language(tmp_path) == "cpp"


def test_declared_primary_language_none_when_no_config(tmp_path: Path) -> None:
    # No vergil.toml: the caller falls back to filesystem detection.
    assert declared_primary_language(tmp_path) is None


def test_declared_primary_language_none_when_unset(tmp_path: Path) -> None:
    # A config that omits primary-language asserts nothing; the caller falls back.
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
    assert declared_primary_language(tmp_path) is None


def test_declared_primary_language_propagates_config_error(tmp_path: Path) -> None:
    # A malformed config fails loudly rather than silently defaulting (issue #2858).
    (tmp_path / "vergil.toml").write_text("[invalid\n")
    with pytest.raises(ConfigError):
        declared_primary_language(tmp_path)


def test_read_config_missing_required_project_field(tmp_path: Path) -> None:
    toml = _VALID_TOML.replace('release-model = "tagged-release"\n', "")
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match="release-model"):
        read_config(tmp_path)


def test_read_config_invalid_enum(tmp_path: Path) -> None:
    toml = _VALID_TOML.replace('"library"', '"banana"')
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match="repository-type.*banana"):
        read_config(tmp_path)


def test_read_config_missing_dependencies_key(tmp_path: Path) -> None:
    toml = _VALID_TOML.replace('vergil = "v2.0"', 'other = "v1.0"')
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=r"must contain 'vergil'"):
        read_config(tmp_path)


def test_read_config_ignores_leftover_co_authors(tmp_path: Path) -> None:
    co_authors = (
        '\n[project.co-authors]\nagent = "Co-Authored-By: x <1+x@users.noreply.github.com>"\n'
    )
    (tmp_path / "vergil.toml").write_text(_VALID_TOML + co_authors)
    cfg = read_config(tmp_path)
    assert not hasattr(cfg.project, "co_authors")


# -- optional primary-language -------------------------------------------------


def test_config_without_primary_language(tmp_path: Path) -> None:
    """Repos with no toolchain can omit primary-language."""
    toml = (
        "[project]\n"
        'repository-type = "infrastructure"\n'
        'versioning-scheme = "semver"\n'
        'branching-model = "library-release"\n'
        'release-model = "tagged-release"\n'
        "\n[dependencies]\n"
        'vergil = "v2.0.60"\n'
        '\n[ci]\nversions = ["3.12"]\n'
    )
    (tmp_path / "vergil.toml").write_text(toml)
    cfg = read_config(tmp_path)
    assert cfg.project.primary_language is None


def test_config_warns_on_shell_language(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    toml = _VALID_TOML.replace('primary-language = "python"', 'primary-language = "shell"')
    (tmp_path / "vergil.toml").write_text(toml)
    cfg = read_config(tmp_path)
    assert cfg.project.primary_language is None
    assert "unrecognized primary-language 'shell'" in capsys.readouterr().err


def test_config_warns_on_none_language(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    toml = _VALID_TOML.replace('primary-language = "python"', 'primary-language = "none"')
    (tmp_path / "vergil.toml").write_text(toml)
    cfg = read_config(tmp_path)
    assert cfg.project.primary_language is None
    assert "unrecognized primary-language 'none'" in capsys.readouterr().err


def test_config_warns_on_claude_plugin_language(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    toml = _VALID_TOML.replace('primary-language = "python"', 'primary-language = "claude-plugin"')
    (tmp_path / "vergil.toml").write_text(toml)
    cfg = read_config(tmp_path)
    assert cfg.project.primary_language is None
    assert "unrecognized primary-language 'claude-plugin'" in capsys.readouterr().err


def test_config_rejects_retired_ruby_language(tmp_path: Path) -> None:
    """A retired language fails loudly instead of warning and reading as unset."""
    toml = _VALID_TOML.replace('primary-language = "python"', 'primary-language = "ruby"')
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=r"primary-language 'ruby' is no longer supported"):
        read_config(tmp_path)


def test_config_rejects_retired_java_language(tmp_path: Path) -> None:
    """Java is retired: it fails loudly instead of reading as unset."""
    toml = _VALID_TOML.replace('primary-language = "python"', 'primary-language = "java"')
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(
        ConfigError,
        match=re.escape(
            "primary-language 'java' is no longer supported"
            " (Java support was removed in epic vergil-project/.github#952)"
        ),
    ):
        read_config(tmp_path)


def test_config_accepts_cpp_language(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """``primary-language = "cpp"`` is a recognized language (no warning)."""
    toml = _VALID_TOML.replace('primary-language = "python"', 'primary-language = "cpp"')
    (tmp_path / "vergil.toml").write_text(toml)
    cfg = read_config(tmp_path)
    assert cfg.project.primary_language == "cpp"
    assert "unrecognized primary-language" not in capsys.readouterr().err


def test_config_warns_on_unknown_language_after_cpp_added(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Adding cpp does not weaken the enum — an unknown value still warns."""
    toml = _VALID_TOML.replace('primary-language = "python"', 'primary-language = "cobol"')
    (tmp_path / "vergil.toml").write_text(toml)
    cfg = read_config(tmp_path)
    assert cfg.project.primary_language is None
    assert "unrecognized primary-language 'cobol'" in capsys.readouterr().err


def test_config_accepts_typescript_language(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``primary-language = "typescript"`` is a recognized language (no warning)."""
    toml = _VALID_TOML.replace('primary-language = "python"', 'primary-language = "typescript"')
    (tmp_path / "vergil.toml").write_text(toml)
    cfg = read_config(tmp_path)
    assert cfg.project.primary_language == "typescript"
    assert "unrecognized primary-language" not in capsys.readouterr().err


def test_config_warns_on_unknown_language_after_typescript_added(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Adding typescript does not weaken the enum — an unknown value still warns."""
    toml = _VALID_TOML.replace('primary-language = "python"', 'primary-language = "fortran"')
    (tmp_path / "vergil.toml").write_text(toml)
    cfg = read_config(tmp_path)
    assert cfg.project.primary_language is None
    assert "unrecognized primary-language 'fortran'" in capsys.readouterr().err


# -- [markdownlint] section ---------------------------------------------------

_ML_IGNORE_TOML = (
    _VALID_TOML
    + """
[markdownlint]
ignore = ["docs/site/docs/research"]
"""
)


def test_read_config_markdownlint_ignore(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_ML_IGNORE_TOML)
    cfg = read_config(tmp_path)
    assert cfg.markdownlint == MarkdownlintConfig(ignore=["docs/site/docs/research"])


def test_read_config_markdownlint_multiple_ignores(tmp_path: Path) -> None:
    toml = (
        _VALID_TOML
        + '[markdownlint]\nignore = ["docs/site/docs/research", "docs/site/docs/archive"]\n'
    )
    (tmp_path / "vergil.toml").write_text(toml)
    cfg = read_config(tmp_path)
    assert cfg.markdownlint.ignore == [
        "docs/site/docs/research",
        "docs/site/docs/archive",
    ]


def test_read_config_no_markdownlint_section(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_VALID_TOML)
    cfg = read_config(tmp_path)
    assert cfg.markdownlint == MarkdownlintConfig(ignore=[])


def test_read_config_markdownlint_empty_ignore(tmp_path: Path) -> None:
    toml = _VALID_TOML + "[markdownlint]\nignore = []\n"
    (tmp_path / "vergil.toml").write_text(toml)
    cfg = read_config(tmp_path)
    assert cfg.markdownlint.ignore == []


def test_read_config_markdownlint_no_ignore_key(tmp_path: Path) -> None:
    toml = _VALID_TOML + "[markdownlint]\n"
    (tmp_path / "vergil.toml").write_text(toml)
    cfg = read_config(tmp_path)
    assert cfg.markdownlint.ignore == []


def test_read_config_markdownlint_ignore_not_a_list(tmp_path: Path) -> None:
    toml = _VALID_TOML + '[markdownlint]\nignore = "not-a-list"\n'
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=r"\[markdownlint\]\.ignore must be a list"):
        read_config(tmp_path)


def test_read_config_markdownlint_paths(tmp_path: Path) -> None:
    toml = _VALID_TOML + '[markdownlint]\npaths = ["skills", "docs/extra/guide.md"]\n'
    (tmp_path / "vergil.toml").write_text(toml)
    cfg = read_config(tmp_path)
    assert cfg.markdownlint == MarkdownlintConfig(
        ignore=[], paths=["skills", "docs/extra/guide.md"]
    )


def test_read_config_markdownlint_paths_default_empty(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_VALID_TOML)
    cfg = read_config(tmp_path)
    assert cfg.markdownlint.paths == []


def test_read_config_markdownlint_paths_not_a_list(tmp_path: Path) -> None:
    toml = _VALID_TOML + '[markdownlint]\npaths = "skills"\n'
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=r"\[markdownlint\]\.paths must be a list of strings"):
        read_config(tmp_path)


def test_read_config_markdownlint_paths_not_strings(tmp_path: Path) -> None:
    toml = _VALID_TOML + "[markdownlint]\npaths = [1]\n"
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=r"\[markdownlint\]\.paths must be a list of strings"):
        read_config(tmp_path)


def test_read_config_markdownlint_paths_absolute_rejected(tmp_path: Path) -> None:
    toml = _VALID_TOML + '[markdownlint]\npaths = ["/etc/docs"]\n'
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=r"paths entry '/etc/docs' must be repo-relative"):
        read_config(tmp_path)


def test_read_config_markdownlint_paths_dotdot_rejected(tmp_path: Path) -> None:
    toml = _VALID_TOML + '[markdownlint]\npaths = ["skills", "../other/notes"]\n'
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=r"paths entry '\.\./other/notes' must not contain"):
        read_config(tmp_path)


def test_read_config_markdownlint_paths_empty_entry_rejected(tmp_path: Path) -> None:
    toml = _VALID_TOML + '[markdownlint]\npaths = [""]\n'
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=r"paths entry '' must name a file or directory"):
        read_config(tmp_path)


@pytest.mark.parametrize("entry", [".", "./"])
def test_read_config_markdownlint_paths_repo_root_rejected(tmp_path: Path, entry: str) -> None:
    toml = _VALID_TOML + f'[markdownlint]\npaths = ["{entry}"]\n'
    (tmp_path / "vergil.toml").write_text(toml)
    pattern = rf"paths entry '{re.escape(entry)}' must name a file or directory, not the repo root"
    with pytest.raises(ConfigError, match=pattern):
        read_config(tmp_path)


# -- [ci] section --------------------------------------------------------------

_CI_TOML = (
    _BASE_TOML
    + """
[ci]
versions = ["3.12", "3.13", "3.14"]
integration-tests = true
"""
)


def test_read_config_ci_section(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_CI_TOML)
    cfg = read_config(tmp_path)
    assert cfg.ci == CiConfig(versions=["3.12", "3.13", "3.14"], integration_tests=True)


def test_primary_version_unset_is_empty(tmp_path: Path) -> None:
    # Without an explicit [ci].primary-version the raw field is empty; the
    # resolver (lib.versions) makes the newest resolved version the primary.
    toml = _BASE_TOML + '[ci]\nversions = ["3.12", "3.14", "3.13"]\n'
    (tmp_path / "vergil.toml").write_text(toml)
    assert read_config(tmp_path).ci.primary_version == ""


def test_primary_version_explicit_override(tmp_path: Path) -> None:
    # An explicit [ci].primary-version wins over the highest-version default.
    toml = _BASE_TOML + '[ci]\nversions = ["3.12", "3.14"]\nprimary-version = "3.12"\n'
    (tmp_path / "vergil.toml").write_text(toml)
    assert read_config(tmp_path).ci.primary_version == "3.12"


def test_primary_version_non_string_raises(tmp_path: Path) -> None:
    # A non-string [ci].primary-version is rejected, not silently coerced.
    toml = _BASE_TOML + '[ci]\nversions = ["3.14"]\nprimary-version = 314\n'
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=r"\[ci\]\.primary-version must be a string"):
        read_config(tmp_path)


def test_read_config_ci_no_integration_tests(tmp_path: Path) -> None:
    toml = _BASE_TOML + '[ci]\nversions = ["3.14"]\n'
    (tmp_path / "vergil.toml").write_text(toml)
    cfg = read_config(tmp_path)
    assert cfg.ci is not None
    assert cfg.ci.integration_tests is False


def test_read_config_ci_integration_tests_true(tmp_path: Path) -> None:
    toml = _BASE_TOML + "[ci]\nintegration-tests = true\n"
    (tmp_path / "vergil.toml").write_text(toml)
    assert read_config(tmp_path).ci.integration_tests is True


def test_read_config_ci_integration_tests_false(tmp_path: Path) -> None:
    toml = _BASE_TOML + "[ci]\nintegration-tests = false\n"
    (tmp_path / "vergil.toml").write_text(toml)
    assert read_config(tmp_path).ci.integration_tests is False


@pytest.mark.parametrize("value", ['"true"', '"false"', "1", "0"])
def test_read_config_ci_integration_tests_non_boolean_raises(tmp_path: Path, value: str) -> None:
    # A non-boolean [ci].integration-tests is rejected, not coerced: "false"
    # would otherwise read as true and require a gate the repo never runs.
    toml = _BASE_TOML + f"[ci]\nintegration-tests = {value}\n"
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=r"\[ci\]\.integration-tests must be a boolean"):
        read_config(tmp_path)


def test_ci_bool_unset_is_the_default() -> None:
    assert _ci_bool({}, "images", False, "vergil.toml") is False
    assert _ci_bool({}, "integration-tests", True, "vergil.toml") is True


@pytest.mark.parametrize("value", [True, False])
def test_ci_bool_returns_a_bool_value(value: bool) -> None:
    assert _ci_bool({"images": value}, "images", True, "vergil.toml") is value


@pytest.mark.parametrize("value", ["false", "true", 1, 0])
def test_ci_bool_non_boolean_names_source_and_key(value: object) -> None:
    with pytest.raises(
        ConfigError,
        match=r"^/repo/vergil\.toml: \[ci\]\.integration-tests must be a boolean \(got ",
    ):
        _ci_bool({"integration-tests": value}, "integration-tests", False, "/repo/vergil.toml")


def test_read_config_ci_images_defaults_false(tmp_path: Path) -> None:
    # A repo that never runs ci-images.yml need not say so.
    toml = _BASE_TOML + '[ci]\nversions = ["3.14"]\n'
    (tmp_path / "vergil.toml").write_text(toml)
    assert read_config(tmp_path).ci.images is False


def test_read_config_ci_images_true(tmp_path: Path) -> None:
    toml = _BASE_TOML + "[ci]\nimages = true\n"
    (tmp_path / "vergil.toml").write_text(toml)
    assert read_config(tmp_path).ci.images is True


def test_read_config_ci_images_is_a_known_key(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    toml = _BASE_TOML + "[ci]\nimages = false\n"
    (tmp_path / "vergil.toml").write_text(toml)
    assert read_config(tmp_path).ci.images is False
    assert "unrecognized key 'images'" not in capsys.readouterr().err


def test_read_config_ci_images_non_boolean_raises(tmp_path: Path) -> None:
    # A non-boolean [ci].images is rejected, not coerced: "false" would
    # otherwise read as true and require a gate the repo never runs.
    toml = _BASE_TOML + '[ci]\nimages = "false"\n'
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=r"\[ci\]\.images must be a boolean"):
        read_config(tmp_path)


def test_read_config_ci_versions_optional(tmp_path: Path) -> None:
    # No [ci].versions: the repo follows the published version window.
    toml = _BASE_TOML + "[ci]\nintegration-tests = true\n"
    (tmp_path / "vergil.toml").write_text(toml)
    assert read_config(tmp_path).ci.versions is None


def test_read_config_ci_empty_versions(tmp_path: Path) -> None:
    toml = _BASE_TOML + "[ci]\nversions = []\n"
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match="versions.*at least one"):
        read_config(tmp_path)


def test_read_config_ci_versions_not_strings(tmp_path: Path) -> None:
    toml = _BASE_TOML + "[ci]\nversions = [3.12, 3.13]\n"
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match="versions.*strings"):
        read_config(tmp_path)


def test_read_config_no_ci_section_raises(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_BASE_TOML)
    with pytest.raises(ConfigError, match=r"missing required section \[ci\]"):
        read_config(tmp_path)


# -- [publish] section --------------------------------------------------------

_PUBLISH_TOML = """\
[project]
repository-type = "library"
versioning-scheme = "semver"
branching-model = "library-release"
release-model = "tagged-release"
primary-language = "python"

[dependencies]
vergil = "v2.0"

[ci]
versions = ["3.14"]

[publish]
release = true
docs = true
"""


def test_publish_section_parsed(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_PUBLISH_TOML)
    cfg = read_config(tmp_path)
    assert cfg.publish is not None
    assert cfg.publish.release is True
    assert cfg.publish.docs is True


def test_publish_section_defaults_when_absent(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_INSTALL_TAG_TOML)
    cfg = read_config(tmp_path)
    assert cfg.publish is not None
    assert cfg.publish.release is False
    assert cfg.publish.docs is True


_PUBLISH_RELEASE_ONLY_TOML = """\
[project]
repository-type = "library"
versioning-scheme = "semver"
branching-model = "library-release"
release-model = "tagged-release"
primary-language = "python"

[dependencies]
vergil = "v2.0"

[ci]
versions = ["3.14"]

[publish]
release = true
"""


def test_publish_docs_defaults_true(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_PUBLISH_RELEASE_ONLY_TOML)
    cfg = read_config(tmp_path)
    assert cfg.publish.docs is True


def test_publish_install(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    toml = _VALID_TOML + '\n[publish]\ninstall = "vrg-tooling-install v<MINOR>"\n'
    (tmp_path / "vergil.toml").write_text(toml)
    cfg = read_config(tmp_path)
    assert cfg.publish.install == "vrg-tooling-install v<MINOR>"
    assert capsys.readouterr().err == ""


def test_publish_install_default_none(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_VALID_TOML)
    cfg = read_config(tmp_path)
    assert cfg.publish.install is None


def test_config_reads_deprecated_consumer_refresh_with_warning(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The old key is read for one minor version, with a deprecation warning (spec §4.6)."""
    toml = _VALID_TOML + '\n[publish]\nconsumer-refresh = "uv tool install pkg@v<VERSION>"\n'
    (tmp_path / "vergil.toml").write_text(toml)
    cfg = read_config(tmp_path)
    assert cfg.publish.install == "uv tool install pkg@v<VERSION>"
    err = capsys.readouterr().err
    assert "[publish].consumer-refresh is deprecated; rename it to [publish].install" in err
    assert "unrecognized key" not in err


def test_config_both_keys_is_error(tmp_path: Path) -> None:
    toml = _VALID_TOML + '\n[publish]\ninstall = "a"\nconsumer-refresh = "b"\n'
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match="sets both install and the deprecated consumer-refresh"):
        read_config(tmp_path)


def test_publish_install_must_be_a_string(tmp_path: Path) -> None:
    toml = _VALID_TOML + "\n[publish]\ninstall = 1\n"
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=r"\[publish\]\.install must be a string"):
        read_config(tmp_path)


def test_publish_reload_plugins_defaults_false(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_VALID_TOML)
    cfg = read_config(tmp_path)
    assert cfg.publish.reload_plugins is False


def test_publish_reload_plugins_true_parsed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    toml = _VALID_TOML + "\n[publish]\nreload-plugins = true\n"
    (tmp_path / "vergil.toml").write_text(toml)
    cfg = read_config(tmp_path)
    assert cfg.publish.reload_plugins is True
    # A known key: no unrecognized-key warning.
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("value", ['"true"', "1", "0"])
def test_publish_reload_plugins_must_be_a_bool(tmp_path: Path, value: str) -> None:
    toml = _VALID_TOML + f"\n[publish]\nreload-plugins = {value}\n"
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=r"\[publish\]\.reload-plugins must be a boolean"):
        read_config(tmp_path)


def test_publish_release_defaults_false(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_VALID_TOML)
    cfg = read_config(tmp_path)
    assert cfg.publish.release is False


@pytest.mark.parametrize(("value", "expected"), [("true", True), ("false", False)])
def test_publish_release_and_docs_bool_parsed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], value: str, expected: bool
) -> None:
    toml = _VALID_TOML + f"\n[publish]\nrelease = {value}\ndocs = {value}\n"
    (tmp_path / "vergil.toml").write_text(toml)
    cfg = read_config(tmp_path)
    assert cfg.publish.release is expected
    assert cfg.publish.docs is expected
    # Known keys: no unrecognized-key warning.
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("value", ['"true"', '"false"', "1", "0"])
def test_publish_release_must_be_a_bool(tmp_path: Path, value: str) -> None:
    toml = _VALID_TOML + f"\n[publish]\nrelease = {value}\n"
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=r"\[publish\]\.release must be a boolean"):
        read_config(tmp_path)


@pytest.mark.parametrize("value", ['"true"', '"false"', "1", "0"])
def test_publish_docs_must_be_a_bool(tmp_path: Path, value: str) -> None:
    toml = _VALID_TOML + f"\n[publish]\ndocs = {value}\n"
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=r"\[publish\]\.docs must be a boolean"):
        read_config(tmp_path)


# -- unrecognized-key warnings ------------------------------------------------

_EXTRA_PROJECT_KEY_TOML = (
    "[project]\n"
    'repository-type = "library"\n'
    'versioning-scheme = "semver"\n'
    'branching-model = "library-release"\n'
    'release-model = "tagged-release"\n'
    'primary-language = "python"\n'
    'version-file = "custom/VERSION"\n'
    "\n[dependencies]\n"
    'vergil = "v2.0"\n'
    '\n[ci]\nversions = ["3.14"]\n'
)


def test_warns_unrecognized_project_key(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "vergil.toml").write_text(_EXTRA_PROJECT_KEY_TOML)
    read_config(tmp_path)
    err = capsys.readouterr().err
    assert "unrecognized key 'version-file' in [project]" in err


def test_warns_unrecognized_top_level_section(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    toml = _VALID_TOML + '\n[custom]\nfoo = "bar"\n'
    (tmp_path / "vergil.toml").write_text(toml)
    read_config(tmp_path)
    err = capsys.readouterr().err
    assert "unrecognized section [custom]" in err


def test_warns_unrecognized_dependency_key(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    toml = _VALID_TOML.replace('vergil = "v2.0"', 'vergil = "v2.0"\nother-tool = "v1.0"')
    (tmp_path / "vergil.toml").write_text(toml)
    read_config(tmp_path)
    err = capsys.readouterr().err
    assert "unrecognized key 'other-tool' in [dependencies]" in err


def test_warns_unrecognized_ci_key(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    toml = _BASE_TOML + '\n[ci]\nversions = ["3.14"]\nfoo = true\n'
    (tmp_path / "vergil.toml").write_text(toml)
    read_config(tmp_path)
    err = capsys.readouterr().err
    assert "unrecognized key 'foo' in [ci]" in err


def test_warns_unrecognized_publish_key(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    toml = _VALID_TOML + "\n[publish]\nrelease = true\nfoo = true\n"
    (tmp_path / "vergil.toml").write_text(toml)
    read_config(tmp_path)
    err = capsys.readouterr().err
    assert "unrecognized key 'foo' in [publish]" in err


def test_skips_non_dict_known_section(capsys: pytest.CaptureFixture[str]) -> None:
    raw: dict[str, object] = {"ci": "not-a-dict"}
    _warn_unrecognized_keys(raw)
    err = capsys.readouterr().err
    assert err == ""


def test_no_warnings_for_valid_config(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "vergil.toml").write_text(_VALID_TOML)
    read_config(tmp_path)
    err = capsys.readouterr().err
    assert err == ""


# -- messages include the config path (issue #1411) ---------------------------


def test_primary_language_warning_includes_config_path(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    toml = _VALID_TOML.replace('primary-language = "python"', 'primary-language = "none"')
    (tmp_path / "vergil.toml").write_text(toml)
    cfg = read_config(tmp_path)
    err = capsys.readouterr().err
    assert f"warning: {tmp_path / 'vergil.toml'}: unrecognized primary-language 'none'" in err
    assert cfg.project.primary_language is None


def test_unrecognized_key_warning_includes_config_path(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "vergil.toml").write_text(_EXTRA_PROJECT_KEY_TOML)
    read_config(tmp_path)
    err = capsys.readouterr().err
    assert f"{tmp_path / 'vergil.toml'}: unrecognized key 'version-file' in [project]" in err


def test_unrecognized_section_warning_includes_config_path(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    toml = _VALID_TOML + '\n[custom]\nfoo = "bar"\n'
    (tmp_path / "vergil.toml").write_text(toml)
    read_config(tmp_path)
    err = capsys.readouterr().err
    assert f"{tmp_path / 'vergil.toml'}: unrecognized section [custom]" in err


def test_config_error_includes_config_path(tmp_path: Path) -> None:
    toml = _VALID_TOML.replace('release-model = "tagged-release"\n', "")
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError) as excinfo:
        read_config(tmp_path)
    assert str(tmp_path / "vergil.toml") in str(excinfo.value)


def test_invalid_toml_error_includes_config_path(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text("[invalid\n")
    with pytest.raises(ConfigError) as excinfo:
        read_config(tmp_path)
    assert str(tmp_path / "vergil.toml") in str(excinfo.value)


def test_vm_key_warning_includes_config_path(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "vergil.toml").write_text(_VALID_TOML + "\n[vm]\nbogus = 1\n")
    read_config(tmp_path)
    err = capsys.readouterr().err
    assert f"{tmp_path / 'vergil.toml'}: unrecognized key 'bogus' in [vm]" in err


def test_vm_role_warning_includes_config_path(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "vergil.toml").write_text(_VALID_TOML + "\n[vm.vergil-user]\nbogus = 1\n")
    read_config(tmp_path)
    err = capsys.readouterr().err
    assert f"{tmp_path / 'vergil.toml'}: unrecognized key 'bogus' in [vm.vergil-user]" in err


# -- [container] section ------------------------------------------------------

_CONTAINER_TOML = (
    _VALID_TOML
    + """
[container]
env-prefixes = ["MQ_"]
"""
)


def test_read_config_container_section(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_CONTAINER_TOML)
    cfg = read_config(tmp_path)
    assert cfg.container == ContainerConfig(env_prefixes=["MQ_"], system_packages=[])


def test_read_config_no_container_section(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_VALID_TOML)
    cfg = read_config(tmp_path)
    assert cfg.container == ContainerConfig(env_prefixes=[], system_packages=[])


def test_read_config_container_empty_prefixes(tmp_path: Path) -> None:
    toml = _VALID_TOML + "[container]\nenv-prefixes = []\n"
    (tmp_path / "vergil.toml").write_text(toml)
    cfg = read_config(tmp_path)
    assert cfg.container.env_prefixes == []


def test_read_config_container_multiple_prefixes(tmp_path: Path) -> None:
    toml = _VALID_TOML + '[container]\nenv-prefixes = ["MQ_", "KAFKA_"]\n'
    (tmp_path / "vergil.toml").write_text(toml)
    cfg = read_config(tmp_path)
    assert cfg.container.env_prefixes == ["MQ_", "KAFKA_"]


def test_read_config_container_missing_env_prefixes(tmp_path: Path) -> None:
    toml = _VALID_TOML + "[container]\n"
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=r"\[container\].*env-prefixes"):
        read_config(tmp_path)


def test_read_config_container_prefixes_not_list(tmp_path: Path) -> None:
    toml = _VALID_TOML + '[container]\nenv-prefixes = "MQ_"\n'
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=r"\[container\]\.env-prefixes must be a list"):
        read_config(tmp_path)


def test_read_config_container_prefixes_not_strings(tmp_path: Path) -> None:
    toml = _VALID_TOML + "[container]\nenv-prefixes = [1, 2]\n"
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=r"\[container\]\.env-prefixes must be a list of strings"):
        read_config(tmp_path)


def test_warns_unrecognized_container_key(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    toml = _VALID_TOML + '[container]\nenv-prefixes = ["MQ_"]\nfoo = true\n'
    (tmp_path / "vergil.toml").write_text(toml)
    read_config(tmp_path)
    err = capsys.readouterr().err
    assert "unrecognized key 'foo' in [container]" in err


# -- container_env_prefixes convenience function ------------------------------


def test_container_env_prefixes_with_config(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_CONTAINER_TOML)
    assert container_env_prefixes(tmp_path) == ["MQ_"]


def test_container_env_prefixes_no_file(tmp_path: Path) -> None:
    assert container_env_prefixes(tmp_path) == []


def test_container_env_prefixes_no_section(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_VALID_TOML)
    assert container_env_prefixes(tmp_path) == []


# -- [container].prefix (dev or prod; the resolver in lib/container applies the default) --


def test_read_config_container_prefix_unset_is_none(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_CONTAINER_TOML)
    assert read_config(tmp_path).container.prefix is None


@pytest.mark.parametrize("value", ["dev", "prod"])
def test_read_config_container_prefix_accepts_dev_and_prod(tmp_path: Path, value: str) -> None:
    toml = _VALID_TOML + f'[container]\nenv-prefixes = []\nprefix = "{value}"\n'
    (tmp_path / "vergil.toml").write_text(toml)
    assert read_config(tmp_path).container.prefix == value


@pytest.mark.parametrize("value", ['"staging"', '"PROD"', '""'])
def test_read_config_container_prefix_rejects_other_strings(tmp_path: Path, value: str) -> None:
    toml = _VALID_TOML + f"[container]\nenv-prefixes = []\nprefix = {value}\n"
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=r'\[container\]\.prefix must be "dev" or "prod"'):
        read_config(tmp_path)


def test_read_config_container_prefix_names_the_bad_value(tmp_path: Path) -> None:
    toml = _VALID_TOML + '[container]\nenv-prefixes = []\nprefix = "staging"\n'
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match="got 'staging'"):
        read_config(tmp_path)


def test_read_config_container_prefix_not_string(tmp_path: Path) -> None:
    toml = _VALID_TOML + "[container]\nenv-prefixes = []\nprefix = 1\n"
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=r"\[container\]\.prefix must be"):
        read_config(tmp_path)


def test_container_prefix_with_config(tmp_path: Path) -> None:
    toml = _VALID_TOML + '[container]\nenv-prefixes = []\nprefix = "dev"\n'
    (tmp_path / "vergil.toml").write_text(toml)
    assert container_prefix(tmp_path) == "dev"


def test_container_prefix_unset_is_none(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_VALID_TOML)
    assert container_prefix(tmp_path) is None


def test_container_prefix_no_file_is_none(tmp_path: Path) -> None:
    assert container_prefix(tmp_path) is None


def test_container_prefix_malformed_config_raises(tmp_path: Path) -> None:
    toml = _VALID_TOML + '[container]\nenv-prefixes = []\nprefix = "staging"\n'
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match="staging"):
        container_prefix(tmp_path)


# -- [container].system-packages (epic vergil-project/.github#272) -------------


def test_read_config_container_system_packages(tmp_path: Path) -> None:
    toml = _VALID_TOML + '[container]\nenv-prefixes = ["MQ_"]\nsystem-packages = ["lilypond"]\n'
    (tmp_path / "vergil.toml").write_text(toml)
    cfg = read_config(tmp_path)
    assert cfg.container.system_packages == ["lilypond"]


def test_read_config_container_no_system_packages_defaults_empty(tmp_path: Path) -> None:
    toml = _VALID_TOML + '[container]\nenv-prefixes = ["MQ_"]\n'
    (tmp_path / "vergil.toml").write_text(toml)
    cfg = read_config(tmp_path)
    assert cfg.container.system_packages == []


def test_read_config_container_no_container_section_system_packages_empty(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_VALID_TOML)
    cfg = read_config(tmp_path)
    assert cfg.container.system_packages == []


def test_read_config_container_system_packages_not_list(tmp_path: Path) -> None:
    toml = _VALID_TOML + '[container]\nenv-prefixes = ["MQ_"]\nsystem-packages = "lilypond"\n'
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=r"\[container\]\.system-packages must be a list"):
        read_config(tmp_path)


def test_read_config_container_system_packages_not_strings(tmp_path: Path) -> None:
    toml = _VALID_TOML + '[container]\nenv-prefixes = ["MQ_"]\nsystem-packages = [1, 2]\n'
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=r"\[container\]\.system-packages must be a list"):
        read_config(tmp_path)


def test_container_system_packages_accessor(tmp_path: Path) -> None:
    toml = (
        _VALID_TOML
        + '[container]\nenv-prefixes = []\nsystem-packages = ["lilypond", "fluidsynth"]\n'
    )
    (tmp_path / "vergil.toml").write_text(toml)
    assert container_system_packages(tmp_path) == ["lilypond", "fluidsynth"]


def test_container_system_packages_no_file(tmp_path: Path) -> None:
    assert container_system_packages(tmp_path) == []


# -- [container].build-command + build-cache-files (epic .github#291) ----------


def test_read_config_container_build_command(tmp_path: Path) -> None:
    toml = (
        _VALID_TOML
        + "[container]\nenv-prefixes = []\n"
        + 'build-command = "npm install -g @coderline/alphatab"\n'
        + 'build-cache-files = ["melete-render/package-lock.json"]\n'
    )
    (tmp_path / "vergil.toml").write_text(toml)
    cfg = read_config(tmp_path)
    assert cfg.container.build_command == "npm install -g @coderline/alphatab"
    assert cfg.container.build_cache_files == ["melete-render/package-lock.json"]


def test_read_config_container_build_command_defaults(tmp_path: Path) -> None:
    toml = _VALID_TOML + "[container]\nenv-prefixes = []\n"
    (tmp_path / "vergil.toml").write_text(toml)
    cfg = read_config(tmp_path)
    assert cfg.container.build_command is None
    assert cfg.container.build_cache_files == []


def test_read_config_container_no_section_build_command_defaults(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_VALID_TOML)
    cfg = read_config(tmp_path)
    assert cfg.container.build_command is None
    assert cfg.container.build_cache_files == []


def test_read_config_container_build_command_not_string(tmp_path: Path) -> None:
    toml = _VALID_TOML + '[container]\nenv-prefixes = []\nbuild-command = ["a", "b"]\n'
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=r"\[container\]\.build-command must be a string"):
        read_config(tmp_path)


def test_read_config_container_build_cache_files_not_list(tmp_path: Path) -> None:
    toml = _VALID_TOML + '[container]\nenv-prefixes = []\nbuild-cache-files = "lock"\n'
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=r"\[container\]\.build-cache-files must be a list"):
        read_config(tmp_path)


def test_read_config_container_build_cache_files_not_strings(tmp_path: Path) -> None:
    toml = _VALID_TOML + "[container]\nenv-prefixes = []\nbuild-cache-files = [1, 2]\n"
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=r"\[container\]\.build-cache-files must be a list"):
        read_config(tmp_path)


def test_container_build_command_accessor(tmp_path: Path) -> None:
    toml = _VALID_TOML + '[container]\nenv-prefixes = []\nbuild-command = "make deps"\n'
    (tmp_path / "vergil.toml").write_text(toml)
    assert container_build_command(tmp_path) == "make deps"


def test_container_build_command_no_file(tmp_path: Path) -> None:
    assert container_build_command(tmp_path) is None


def test_container_build_cache_files_accessor(tmp_path: Path) -> None:
    toml = (
        _VALID_TOML + '[container]\nenv-prefixes = []\nbuild-cache-files = ["a.lock", "b.lock"]\n'
    )
    (tmp_path / "vergil.toml").write_text(toml)
    assert container_build_cache_files(tmp_path) == ["a.lock", "b.lock"]


def test_container_build_cache_files_no_file(tmp_path: Path) -> None:
    assert container_build_cache_files(tmp_path) == []


# -- [validation] section -----------------------------------------------------

_VALIDATION_TOML = _VALID_TOML + '[validation]\ncontainer-command = "uv run vrg-validate"\n'


def test_read_config_validation_section(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_VALIDATION_TOML)
    cfg = read_config(tmp_path)
    assert cfg.validation == ValidationConfig(container_command="uv run vrg-validate")


def test_read_config_no_validation_section_defaults(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_VALID_TOML)
    cfg = read_config(tmp_path)
    assert cfg.validation == ValidationConfig(container_command=DEFAULT_VALIDATION_COMMAND)


def test_read_config_validation_missing_container_command(tmp_path: Path) -> None:
    toml = _VALID_TOML + "[validation]\n"
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=r"\[validation\].*container-command"):
        read_config(tmp_path)


def test_read_config_validation_command_not_string(tmp_path: Path) -> None:
    toml = _VALID_TOML + "[validation]\ncontainer-command = 42\n"
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=r"\[validation\]\.container-command must be a non-empty"):
        read_config(tmp_path)


def test_read_config_validation_command_empty(tmp_path: Path) -> None:
    toml = _VALID_TOML + '[validation]\ncontainer-command = "   "\n'
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=r"\[validation\]\.container-command must be a non-empty"):
        read_config(tmp_path)


def test_warns_unrecognized_validation_key(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    toml = _VALIDATION_TOML + "foo = true\n"
    (tmp_path / "vergil.toml").write_text(toml)
    read_config(tmp_path)
    assert "unrecognized key 'foo' in [validation]" in capsys.readouterr().err


# -- validation_container_command convenience function ------------------------


def test_validation_container_command_with_override(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_VALIDATION_TOML)
    assert validation_container_command(tmp_path) == "uv run vrg-validate"


def test_validation_container_command_no_file(tmp_path: Path) -> None:
    assert validation_container_command(tmp_path) == DEFAULT_VALIDATION_COMMAND


def test_validation_container_command_no_section(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_VALID_TOML)
    assert validation_container_command(tmp_path) == DEFAULT_VALIDATION_COMMAND


# -- [dependency-update] section (epic vergil-project/.github#381) ------------


def test_dependency_update_absent_defaults_to_no_hook(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_VALID_TOML)
    cfg = read_config(tmp_path)
    assert cfg.dependency_update == DependencyUpdateConfig(hook=None)
    assert dependency_update_hook(tmp_path) is None


def test_dependency_update_hook_parsed(tmp_path: Path) -> None:
    toml = _VALID_TOML + '\n[dependency-update]\nhook = "scripts/dev/update-deps.sh"\n'
    (tmp_path / "vergil.toml").write_text(toml)
    assert dependency_update_hook(tmp_path) == "scripts/dev/update-deps.sh"


def test_dependency_update_hook_no_file_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        dependency_update_hook(tmp_path)


@pytest.mark.parametrize(
    ("toml", "match"),
    [
        (_VALID_TOML + '\n[dependency-update]\nhook = ""\n', "must be a non-empty string"),
        (_VALID_TOML + '\n[dependency-update]\nhook = "   "\n', "must be a non-empty string"),
        (_VALID_TOML + "\n[dependency-update]\nhook = 3\n", "must be a non-empty string"),
        (_VALID_TOML + "\n[dependency-update]\n", "missing required field 'hook'"),
        # A bare top-level key must precede every table header, so it leads.
        ('dependency-update = "x"\n' + _VALID_TOML, r"\[dependency-update\] must be a table"),
    ],
)
def test_dependency_update_invalid(tmp_path: Path, toml: str, match: str) -> None:
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=match):
        read_config(tmp_path)


def test_dependency_update_unknown_key_warns(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    toml = _VALID_TOML + '\n[dependency-update]\nhook = "h"\nschedule = "x"\n'
    (tmp_path / "vergil.toml").write_text(toml)
    read_config(tmp_path)
    assert "unrecognized key 'schedule' in [dependency-update]" in capsys.readouterr().err


# -- [merge-review] section (epic vergil-project/.github#881) -----------------


def test_merge_review_absent_gives_no_paths(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_VALID_TOML)
    assert read_config(tmp_path).merge_review == MergeReviewConfig(docs_paths=())


def test_merge_review_without_docs_paths_gives_no_paths(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_VALID_TOML + "\n[merge-review]\n")
    assert read_config(tmp_path).merge_review.docs_paths == ()


def test_merge_review_docs_paths_parsed(tmp_path: Path) -> None:
    toml = _VALID_TOML + '\n[merge-review]\ndocs-paths = ["docs/guide/", "NOTICE.md"]\n'
    (tmp_path / "vergil.toml").write_text(toml)
    assert read_config(tmp_path).merge_review.docs_paths == ("docs/guide/", "NOTICE.md")


@pytest.mark.parametrize(
    ("toml", "match"),
    [
        (_VALID_TOML + '\n[merge-review]\ndocs-paths = "docs/"\n', "must be a list of strings"),
        (_VALID_TOML + "\n[merge-review]\ndocs-paths = [3]\n", r"docs-paths\[0\] must be a non"),
        (_VALID_TOML + '\n[merge-review]\ndocs-paths = ["a/", ""]\n', r"docs-paths\[1\] must be"),
        (_VALID_TOML + '\n[merge-review]\ndocs-paths = ["/docs/"]\n', "repo-relative path"),
        ('merge-review = "x"\n' + _VALID_TOML, r"\[merge-review\] must be a table"),
    ],
)
def test_merge_review_invalid(tmp_path: Path, toml: str, match: str) -> None:
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=match):
        read_config(tmp_path)


def test_merge_review_unknown_key_warns(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    toml = _VALID_TOML + '\n[merge-review]\ndocs-paths = []\nexclude = ["x"]\n'
    (tmp_path / "vergil.toml").write_text(toml)
    read_config(tmp_path)
    assert "unrecognized key 'exclude' in [merge-review]" in capsys.readouterr().err


# -- [upstream-refresh] section (epic vergil-project/.github#472) -------------


def test_config_upstream_refresh_absent(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_VALID_TOML)
    assert read_config(tmp_path).upstream_refresh is None


def test_config_upstream_refresh_parses(tmp_path: Path) -> None:
    toml = _VALID_TOML + '\n[upstream-refresh]\nhook = "scripts/dev/upstream-refresh.sh"\n'
    (tmp_path / "vergil.toml").write_text(toml)
    cfg = read_config(tmp_path)
    assert cfg.upstream_refresh is not None
    assert cfg.upstream_refresh.hook == "scripts/dev/upstream-refresh.sh"
    # The two hooks are separate: [upstream-refresh] never sets [dependency-update].
    assert cfg.dependency_update.hook is None


def test_config_upstream_refresh_unknown_key(tmp_path: Path) -> None:
    toml = _VALID_TOML + '\n[upstream-refresh]\nhook = "h"\nschedule = "daily"\n'
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=r"unknown key\(s\) in \[upstream-refresh\]: schedule"):
        read_config(tmp_path)


@pytest.mark.parametrize(
    ("toml", "match"),
    [
        (_VALID_TOML + '\n[upstream-refresh]\nhook = ""\n', "must be a non-empty string"),
        (_VALID_TOML + '\n[upstream-refresh]\nhook = "  "\n', "must be a non-empty string"),
        (_VALID_TOML + "\n[upstream-refresh]\nhook = 3\n", "must be a non-empty string"),
        (_VALID_TOML + "\n[upstream-refresh]\n", "hook is required"),
        ('upstream-refresh = "x"\n' + _VALID_TOML, r"\[upstream-refresh\] must be a table"),
    ],
)
def test_config_upstream_refresh_invalid(tmp_path: Path, toml: str, match: str) -> None:
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=match):
        read_config(tmp_path)


# -- [upstream-refresh].paths, the path fence's allowlist (epic .github#1168) --


def _refresh_toml(paths: str) -> str:
    return _VALID_TOML + f'\n[upstream-refresh]\nhook = "h"\npaths = {paths}\n'


def test_config_upstream_refresh_paths_default_empty(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_VALID_TOML + '\n[upstream-refresh]\nhook = "h"\n')
    cfg = read_config(tmp_path)
    assert cfg.upstream_refresh is not None
    assert cfg.upstream_refresh.paths == ()


def test_config_accepts_paths_key(tmp_path: Path) -> None:
    paths = (
        '[\n  "docker/pins/toolchains.yml",\n'
        "  { path = \"docker/common/*\", lines = '^ARG (?P<version>\\d+)$' },\n"
        '  { path = "docs/**" },\n]'
    )
    (tmp_path / "vergil.toml").write_text(_refresh_toml(paths))
    cfg = read_config(tmp_path)
    assert cfg.upstream_refresh is not None
    assert cfg.upstream_refresh.paths == (
        PathRule(glob="docker/pins/toolchains.yml"),
        PathRule(glob="docker/common/*", lines=r"^ARG (?P<version>\d+)$"),
        PathRule(glob="docs/**"),
    )


def test_config_rejects_bad_line_regex(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_refresh_toml("[{ path = \"x\", lines = '^(ARG$' }]"))
    with pytest.raises(ConfigError, match=r"paths\[0\]\.lines is not a valid regex"):
        read_config(tmp_path)


@pytest.mark.parametrize(
    ("paths", "match"),
    [
        ('[{ path = "x", glob = "y" }]', r"paths\[0\]: unknown key\(s\): glob"),
        ('[{ path = "x", lines = "a", extra = 1 }]', r"paths\[0\]: unknown key\(s\): extra"),
    ],
)
def test_config_rejects_unknown_key(tmp_path: Path, paths: str, match: str) -> None:
    (tmp_path / "vergil.toml").write_text(_refresh_toml(paths))
    with pytest.raises(ConfigError, match=match):
        read_config(tmp_path)


@pytest.mark.parametrize(
    ("paths", "match"),
    [
        ('"docker/*"', r"\[upstream-refresh\]\.paths must be an array"),
        ("[3]", r"paths\[0\] must be a glob string or a \{ path, lines \} table"),
        ('[{ lines = "a" }]', r"paths\[0\]\.path is required"),
        ('[{ path = "x", lines = "" }]', r"paths\[0\]\.lines must be a non-empty regex"),
        ('[{ path = "x", lines = 3 }]', r"paths\[0\]\.lines must be a non-empty regex"),
        ('["ok", ""]', r"paths\[1\]: '' must be a repo-relative glob"),
        ('["/etc/x"]', "must be a repo-relative glob"),
        ('["docker//x"]', "must be a repo-relative glob"),
        ('["docker/../.github/x"]', "must be a repo-relative glob"),
        ('["./x"]', "must be a repo-relative glob"),
    ],
)
def test_config_rejects_bad_paths(tmp_path: Path, paths: str, match: str) -> None:
    (tmp_path / "vergil.toml").write_text(_refresh_toml(paths))
    with pytest.raises(ConfigError, match=match):
        read_config(tmp_path)


# -- [vm] cascade (issue #99) -------------------------------------------------


class TestParseVmStanza:
    def test_absent_vm_section_returns_none(self) -> None:
        assert parse_vm_stanza({}) is None

    def test_flat_vm_packages_and_footprint(self) -> None:
        raw = {
            "vm": {
                "packages": ["qemu-system-x86", "libvirt-clients"],
            }
        }
        stanza = parse_vm_stanza(raw)
        assert isinstance(stanza, VmStanza)
        assert stanza.packages == ["qemu-system-x86", "libvirt-clients"]
        assert stanza.apt_repos == []
        assert stanza.vagrant_plugins == []
        assert stanza.port_forwards == []
        assert stanza.cpus is None
        assert stanza.roles == {}

    def test_apt_repos_and_vagrant_plugins_parsed(self) -> None:
        repo = {
            "name": "hashicorp",
            "key_url": "https://apt.releases.hashicorp.com/gpg",
            "uri": "https://apt.releases.hashicorp.com",
            "suite": "noble",
            "components": "main",
        }
        raw = {
            "vm": {
                "apt_repos": [repo],
                "vagrant_plugins": ["vagrant-libvirt"],
                "port_forwards": ["3000|10.50.0.2:3000"],
                "vergil-user": {
                    "apt_repos": [repo],
                    "vagrant_plugins": ["vagrant-libvirt"],
                    "port_forwards": ["8080|10.50.0.2:8080"],
                    "packages": ["vagrant"],
                },
            }
        }
        stanza = parse_vm_stanza(raw)
        assert stanza is not None
        assert stanza.apt_repos == [repo]
        assert stanza.vagrant_plugins == ["vagrant-libvirt"]
        assert stanza.port_forwards == ["3000|10.50.0.2:3000"]
        overlay = stanza.roles["vergil-user"]
        assert overlay.apt_repos == [repo]
        assert overlay.vagrant_plugins == ["vagrant-libvirt"]
        assert overlay.port_forwards == ["8080|10.50.0.2:8080"]
        assert overlay.packages == ["vagrant"]

    def test_role_overlay_parsed(self) -> None:
        raw = {
            "vm": {
                "packages": ["qemu-system-x86"],
                "vergil-user": {"cpus": 12, "memory": "64GiB", "stale_days": 7},
            }
        }
        stanza = parse_vm_stanza(raw)
        assert stanza is not None
        assert stanza.packages == ["qemu-system-x86"]
        assert "vergil-user" in stanza.roles
        overlay = stanza.roles["vergil-user"]
        assert overlay.cpus == 12
        assert overlay.memory == "64GiB"
        assert overlay.stale_days == 7
        assert overlay.packages == []

    def test_nested_parsed_at_vm_and_role_tiers(self) -> None:
        raw = {"vm": {"nested": True, "vergil-user": {"nested": False}}}
        stanza = parse_vm_stanza(raw)
        assert stanza is not None
        assert stanza.nested is True
        assert stanza.roles["vergil-user"].nested is False

    def test_nested_absent_is_none(self) -> None:
        stanza = parse_vm_stanza({"vm": {"packages": []}})
        assert stanza is not None
        assert stanza.nested is None

    def test_nested_not_flagged_unrecognized(self, capsys: pytest.CaptureFixture[str]) -> None:
        parse_vm_stanza({"vm": {"nested": True, "vergil-user": {"nested": True}}})
        assert "unrecognized" not in capsys.readouterr().err

    def test_port_forwards_not_flagged_unrecognized(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        parse_vm_stanza(
            {
                "vm": {
                    "port_forwards": ["3000|10.50.0.2:3000"],
                    "vergil-user": {"port_forwards": ["8080|10.50.0.2:8080"]},
                }
            }
        )
        assert "unrecognized" not in capsys.readouterr().err

    def test_vm_section_not_flagged_unrecognized(self, capsys: pytest.CaptureFixture[str]) -> None:
        _warn_unrecognized_keys({"vm": {"packages": [], "vergil-user": {"cpus": 4}}})
        err = capsys.readouterr().err
        assert "unrecognized section [vm]" not in err
        assert "unrecognized key" not in err

    def test_unrecognized_scalar_key_in_vm_warns(self, capsys: pytest.CaptureFixture[str]) -> None:
        parse_vm_stanza({"vm": {"bogus": 1, "packages": []}})
        assert "unrecognized key 'bogus' in [vm]" in capsys.readouterr().err

    def test_unrecognized_key_in_role_warns(self, capsys: pytest.CaptureFixture[str]) -> None:
        parse_vm_stanza({"vm": {"vergil-user": {"bogus": 1, "cpus": 4}}})
        assert "unrecognized key 'bogus' in [vm.vergil-user]" in capsys.readouterr().err

    def test_read_config_surfaces_vm_stanza(self, tmp_path: Path) -> None:
        (tmp_path / "vergil.toml").write_text(_VALID_TOML + '\n[vm]\npackages = ["x"]\n')
        cfg = read_config(tmp_path)
        assert cfg.vm is not None
        assert cfg.vm.packages == ["x"]

    def test_read_config_no_vm_stanza_is_none(self, tmp_path: Path) -> None:
        (tmp_path / "vergil.toml").write_text(_VALID_TOML)
        assert read_config(tmp_path).vm is None

    def test_shared_from_parsed_to_org_repo(self) -> None:
        stanza = parse_vm_stanza({"vm": {"shared_from": "lmf/mq-resiliency-lab"}})
        assert stanza is not None
        assert stanza.shared_from == ("lmf", "mq-resiliency-lab")
        assert stanza.packages == []
        assert stanza.roles == {}

    def test_shared_from_absent_is_none(self) -> None:
        stanza = parse_vm_stanza({"vm": {"packages": []}})
        assert stanza is not None
        assert stanza.shared_from is None

    def test_shared_from_not_flagged_unrecognized(self, capsys: pytest.CaptureFixture[str]) -> None:
        parse_vm_stanza({"vm": {"shared_from": "lmf/mq"}})
        assert "unrecognized" not in capsys.readouterr().err

    def test_shared_from_bare_repo_rejected(self) -> None:
        with pytest.raises(ConfigError, match="shared_from must be 'org/repo'"):
            parse_vm_stanza({"vm": {"shared_from": "mq-resiliency-lab"}})

    def test_shared_from_empty_side_rejected(self) -> None:
        with pytest.raises(ConfigError, match="shared_from must be 'org/repo'"):
            parse_vm_stanza({"vm": {"shared_from": "lmf/"}})

    def test_shared_from_extra_slash_rejected(self) -> None:
        with pytest.raises(ConfigError, match="shared_from must be 'org/repo'"):
            parse_vm_stanza({"vm": {"shared_from": "lmf/mq/extra"}})

    def test_shared_from_whitespace_rejected(self) -> None:
        with pytest.raises(ConfigError, match="whitespace"):
            parse_vm_stanza({"vm": {"shared_from": "lmf / mq"}})

    def test_shared_from_non_string_rejected(self) -> None:
        with pytest.raises(ConfigError, match="must be a string"):
            parse_vm_stanza({"vm": {"shared_from": 123}})

    def test_shared_from_with_footprint_key_rejected(self) -> None:
        with pytest.raises(ConfigError, match="cannot be combined"):
            parse_vm_stanza({"vm": {"shared_from": "lmf/mq", "cpus": 8}})

    def test_shared_from_with_packages_rejected(self) -> None:
        with pytest.raises(ConfigError, match="cannot be combined"):
            parse_vm_stanza({"vm": {"shared_from": "lmf/mq", "packages": ["x"]}})

    def test_shared_from_with_role_overlay_rejected(self) -> None:
        with pytest.raises(ConfigError, match="cannot be combined"):
            parse_vm_stanza({"vm": {"shared_from": "lmf/mq", "vergil-user": {"cpus": 8}}})

    def test_shared_from_inside_role_rejected(self) -> None:
        with pytest.raises(ConfigError, match="shared_from is not allowed in a role"):
            parse_vm_stanza({"vm": {"vergil-user": {"shared_from": "lmf/mq"}}})

    # -- off-platform (cloud) keys (vergil-vm #199 / #1706) -------------------

    def test_off_platform_keys_parsed_at_vm_tier(self) -> None:
        raw = {
            "vm": {
                "backend": "off-platform",
                "provider": "gcp",
                "region": "us-central1",
                "instance": "n2-standard-16",
                "volume": "300GiB",
            }
        }
        stanza = parse_vm_stanza(raw)
        assert stanza is not None
        assert stanza.backend == "off-platform"
        assert stanza.provider == "gcp"
        assert stanza.region == "us-central1"
        assert stanza.instance == "n2-standard-16"
        assert stanza.volume == "300GiB"

    def test_off_platform_keys_parsed_at_role_tier(self) -> None:
        raw = {
            "vm": {
                "backend": "off-platform",
                "vergil-user": {"instance": "n2-standard-16", "volume": "300GiB"},
            }
        }
        stanza = parse_vm_stanza(raw)
        assert stanza is not None
        assert stanza.backend == "off-platform"
        overlay = stanza.roles["vergil-user"]
        assert overlay.instance == "n2-standard-16"
        assert overlay.volume == "300GiB"
        assert overlay.backend is None  # only the [vm] tier declared it

    def test_off_platform_keys_absent_are_none(self) -> None:
        stanza = parse_vm_stanza({"vm": {"packages": []}})
        assert stanza is not None
        assert stanza.backend is None
        assert stanza.provider is None
        assert stanza.region is None
        assert stanza.instance is None
        assert stanza.volume is None

    def test_off_platform_keys_not_flagged_unrecognized(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        parse_vm_stanza(
            {
                "vm": {
                    "backend": "off-platform",
                    "provider": "gcp",
                    "vergil-user": {"region": "us-central1"},
                }
            }
        )
        assert "unrecognized" not in capsys.readouterr().err

    def test_backend_non_string_rejected(self) -> None:
        with pytest.raises(ConfigError, match="'backend' must be a string"):
            parse_vm_stanza({"vm": {"backend": 1}})

    def test_provider_non_string_in_role_rejected(self) -> None:
        with pytest.raises(ConfigError, match="'provider' must be a string"):
            parse_vm_stanza({"vm": {"vergil-user": {"provider": ["gcp"]}}})

    def test_shared_from_with_backend_rejected(self) -> None:
        with pytest.raises(ConfigError, match="cannot be combined"):
            parse_vm_stanza({"vm": {"shared_from": "lmf/mq", "backend": "off-platform"}})

    # -- boot_disk (ephemeral root-disk size) — vergil-tooling #1907 ----------

    def test_boot_disk_parsed_at_vm_tier(self) -> None:
        stanza = parse_vm_stanza({"vm": {"boot_disk": "100GiB"}})
        assert stanza is not None
        assert stanza.boot_disk == "100GiB"

    def test_boot_disk_parsed_at_role_tier(self) -> None:
        stanza = parse_vm_stanza({"vm": {"vergil-user": {"boot_disk": "120GiB"}}})
        assert stanza is not None
        assert stanza.roles["vergil-user"].boot_disk == "120GiB"
        assert stanza.boot_disk is None  # only the role tier declared it

    def test_boot_disk_parsed_at_instance_tier(self) -> None:
        stanza = parse_vm_stanza(
            {"vm": {"vergil-user": {"instances": {"big": {"boot_disk": "150GiB"}}}}}
        )
        assert stanza is not None
        assert stanza.roles["vergil-user"].instances["big"].boot_disk == "150GiB"

    def test_boot_disk_absent_is_none(self) -> None:
        stanza = parse_vm_stanza({"vm": {"packages": []}})
        assert stanza is not None
        assert stanza.boot_disk is None

    def test_boot_disk_not_flagged_unrecognized(self, capsys: pytest.CaptureFixture[str]) -> None:
        parse_vm_stanza({"vm": {"vergil-user": {"boot_disk": "100GiB"}}})
        assert "unrecognized" not in capsys.readouterr().err

    def test_boot_disk_non_string_rejected(self) -> None:
        with pytest.raises(ConfigError, match="'boot_disk' must be a string"):
            parse_vm_stanza({"vm": {"boot_disk": 100}})

    # -- boot_disk_type (ephemeral root-disk type) — vergil-tooling #3056 -----

    def test_boot_disk_type_parsed_at_vm_tier(self) -> None:
        stanza = parse_vm_stanza({"vm": {"boot_disk_type": "pd-ssd"}})
        assert stanza is not None
        assert stanza.boot_disk_type == "pd-ssd"

    def test_boot_disk_type_parsed_at_role_tier(self) -> None:
        stanza = parse_vm_stanza({"vm": {"vergil-user": {"boot_disk_type": "pd-balanced"}}})
        assert stanza is not None
        assert stanza.roles["vergil-user"].boot_disk_type == "pd-balanced"
        assert stanza.boot_disk_type is None  # only the role tier declared it

    def test_boot_disk_type_parsed_at_instance_tier(self) -> None:
        stanza = parse_vm_stanza(
            {"vm": {"vergil-user": {"instances": {"cloud": {"boot_disk_type": "pd-ssd"}}}}}
        )
        assert stanza is not None
        overlay = stanza.roles["vergil-user"]
        assert overlay.instances["cloud"].boot_disk_type == "pd-ssd"
        assert overlay.boot_disk_type is None

    def test_boot_disk_type_absent_is_none(self) -> None:
        stanza = parse_vm_stanza({"vm": {"packages": []}})
        assert stanza is not None
        assert stanza.boot_disk_type is None

    def test_boot_disk_type_not_flagged_unrecognized(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        parse_vm_stanza({"vm": {"vergil-user": {"boot_disk_type": "pd-ssd"}}})
        assert "unrecognized" not in capsys.readouterr().err

    def test_boot_disk_type_non_string_rejected(self) -> None:
        with pytest.raises(ConfigError, match="'boot_disk_type' must be a string"):
            parse_vm_stanza({"vm": {"boot_disk_type": True}})


# -- [project] ghas key (retired in epic vergil-project/.github#1476) ---------

_GHAS_TOML_TEMPLATE = """\
[project]
repository-type = "library"
versioning-scheme = "semver"
branching-model = "library-release"
release-model = "tagged-release"
primary-language = "python"
{ghas_line}

[dependencies]
vergil = "v2.1"

[ci]
versions = ["3.14"]
"""


def test_project_without_ghas_loads(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_GHAS_TOML_TEMPLATE.format(ghas_line=""))
    cfg = read_config(tmp_path)
    assert not hasattr(cfg.project, "ghas")


@pytest.mark.parametrize("ghas_line", ["ghas = true", "ghas = false", 'ghas = "yes"'])
def test_project_ghas_is_retired(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], ghas_line: str
) -> None:
    """Any ``[project].ghas`` fails with the retirement reason, not a warning."""
    (tmp_path / "vergil.toml").write_text(_GHAS_TOML_TEMPLATE.format(ghas_line=ghas_line))
    with pytest.raises(ConfigError) as excinfo:
        read_config(tmp_path)
    assert str(excinfo.value).endswith(
        ": [project].ghas was removed in epic vergil-project/.github#1476: every repo is public"
    )
    assert "unrecognized key 'ghas'" not in capsys.readouterr().err


# -- named instances (vergil-tooling #1831) ------------------------------------


def test_parse_vm_stanza_named_instances() -> None:
    raw = {
        "vm": {
            "vergil-user": {
                "cpus": 12,
                "instances": {
                    "cloud-x86": {
                        "backend": "off-platform",
                        "provider": "gcp",
                        "region": "us-central1",
                        "instance": "n2-standard-16",
                        "volume": "300GiB",
                    }
                },
            }
        }
    }
    stanza = parse_vm_stanza(raw)
    assert stanza is not None
    role = stanza.roles["vergil-user"]
    assert role.cpus == 12
    assert set(role.instances) == {"cloud-x86"}
    inst = role.instances["cloud-x86"]
    assert inst.backend == "off-platform"
    assert inst.instance == "n2-standard-16"
    assert inst.instances == {}  # no nested instances


def test_parse_vm_stanza_rejects_all_identity_instances_tier() -> None:
    raw = {"vm": {"instances": {"cloud-x86": {"cpus": 4}}}}
    with pytest.raises(ConfigError, match="no all-identity .*instances"):
        parse_vm_stanza(raw)


def test_parse_vm_stanza_rejects_invalid_instance_name() -> None:
    raw = {"vm": {"vergil-user": {"instances": {"bad--name": {"cpus": 4}}}}}
    with pytest.raises(ConfigError, match="instance name"):
        parse_vm_stanza(raw)


def test_parse_vm_stanza_rejects_nested_instances_in_overlay() -> None:
    raw = {"vm": {"vergil-user": {"instances": {"cloud-x86": {"instances": {"nope": {}}}}}}}
    with pytest.raises(ConfigError, match="nested instances"):
        parse_vm_stanza(raw)


def test_parse_vm_stanza_rejects_instances_not_a_table() -> None:
    raw = {"vm": {"vergil-user": {"instances": "not-a-table"}}}
    with pytest.raises(ConfigError, match="must be a table"):
        parse_vm_stanza(raw)


def test_parse_vm_stanza_rejects_instance_entry_not_a_table() -> None:
    raw = {"vm": {"vergil-user": {"instances": {"cloud-x86": "not-a-table"}}}}
    with pytest.raises(ConfigError, match="must be a table"):
        parse_vm_stanza(raw)


# -- [cpp] section (epic vergil-project/.github#207, T4) -----------------------

_CPP_BASE_TOML = """\
[project]
repository-type = "application"
versioning-scheme = "semver"
branching-model = "application-promotion"
release-model = "environment-promotion"
primary-language = "cpp"

[dependencies]
vergil = "v2.0"

[ci]
versions = ["clang-20", "gcc-15"]
"""


def test_cpp_block_defaults_when_absent(tmp_path: Path) -> None:
    """With no [cpp] block, std/stdlib fall back to the v1 pins."""
    (tmp_path / "vergil.toml").write_text(_CPP_BASE_TOML)
    cfg = read_config(tmp_path)
    assert cfg.cpp == CppConfig(std=DEFAULT_CPP_STD, stdlib=DEFAULT_CPP_STDLIB)
    assert cfg.cpp.std == "c++20"
    assert cfg.cpp.stdlib == "libstdc++"


def test_cpp_block_parsed(tmp_path: Path) -> None:
    toml = _CPP_BASE_TOML + '\n[cpp]\nstd = "c++23"\nstdlib = "libstdc++"\n'
    (tmp_path / "vergil.toml").write_text(toml)
    cfg = read_config(tmp_path)
    assert cfg.cpp == CppConfig(std="c++23", stdlib="libstdc++")


def test_cpp_block_std_only_stdlib_defaults(tmp_path: Path) -> None:
    toml = _CPP_BASE_TOML + '\n[cpp]\nstd = "c++17"\n'
    (tmp_path / "vergil.toml").write_text(toml)
    cfg = read_config(tmp_path)
    assert cfg.cpp.std == "c++17"
    assert cfg.cpp.stdlib == DEFAULT_CPP_STDLIB


def test_cpp_block_stdlib_only_std_defaults(tmp_path: Path) -> None:
    toml = _CPP_BASE_TOML + '\n[cpp]\nstdlib = "libstdc++"\n'
    (tmp_path / "vergil.toml").write_text(toml)
    cfg = read_config(tmp_path)
    assert cfg.cpp.std == DEFAULT_CPP_STD
    assert cfg.cpp.stdlib == "libstdc++"


@pytest.mark.parametrize("std", ["c++17", "c++20", "c++23"])
def test_cpp_std_valid_values(tmp_path: Path, std: str) -> None:
    toml = _CPP_BASE_TOML + f'\n[cpp]\nstd = "{std}"\n'
    (tmp_path / "vergil.toml").write_text(toml)
    assert read_config(tmp_path).cpp.std == std


def test_cpp_std_rejects_nonsense(tmp_path: Path) -> None:
    toml = _CPP_BASE_TOML + '\n[cpp]\nstd = "banana"\n'
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=r"\[cpp\]\.std 'banana'"):
        read_config(tmp_path)


def test_cpp_std_non_string_rejected(tmp_path: Path) -> None:
    toml = _CPP_BASE_TOML + "\n[cpp]\nstd = 20\n"
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=r"\[cpp\]\.std must be a string"):
        read_config(tmp_path)


def test_cpp_stdlib_rejects_nonsense(tmp_path: Path) -> None:
    # libc++ is deferred (spec §9 ledger #2): not yet a valid value, so it is
    # rejected rather than silently ignored.
    toml = _CPP_BASE_TOML + '\n[cpp]\nstdlib = "libc++"\n'
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=r"\[cpp\]\.stdlib 'libc\+\+'"):
        read_config(tmp_path)


def test_cpp_stdlib_non_string_rejected(tmp_path: Path) -> None:
    toml = _CPP_BASE_TOML + "\n[cpp]\nstdlib = true\n"
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=r"\[cpp\]\.stdlib must be a string"):
        read_config(tmp_path)


def test_warns_unrecognized_cpp_key(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    toml = _CPP_BASE_TOML + '\n[cpp]\nstd = "c++20"\nabi = 1\n'
    (tmp_path / "vergil.toml").write_text(toml)
    read_config(tmp_path)
    assert "unrecognized key 'abi' in [cpp]" in capsys.readouterr().err


def test_cpp_block_not_flagged_as_unrecognized_section(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    toml = _CPP_BASE_TOML + '\n[cpp]\nstd = "c++20"\n'
    (tmp_path / "vergil.toml").write_text(toml)
    read_config(tmp_path)
    assert "unrecognized section [cpp]" not in capsys.readouterr().err


# -- [typescript] section (epic vergil-project/.github#284, T3) ----------------

_TYPESCRIPT_BASE_TOML = """\
[project]
repository-type = "application"
versioning-scheme = "semver"
branching-model = "application-promotion"
release-model = "environment-promotion"
primary-language = "typescript"

[dependencies]
vergil = "v2.0"

[ci]
versions = ["node-24", "node-22"]
"""


def test_typescript_block_defaults_when_absent(tmp_path: Path) -> None:
    """With no [typescript] block, module/target fall back to the v1 pins."""
    (tmp_path / "vergil.toml").write_text(_TYPESCRIPT_BASE_TOML)
    cfg = read_config(tmp_path)
    assert cfg.typescript == TypeScriptConfig(
        module=DEFAULT_TYPESCRIPT_MODULE, target=DEFAULT_TYPESCRIPT_TARGET
    )
    assert cfg.typescript.module == "esm"
    assert cfg.typescript.target == "es2022"


def test_typescript_block_parsed(tmp_path: Path) -> None:
    toml = _TYPESCRIPT_BASE_TOML + '\n[typescript]\nmodule = "esm"\ntarget = "es2022"\n'
    (tmp_path / "vergil.toml").write_text(toml)
    cfg = read_config(tmp_path)
    assert cfg.typescript == TypeScriptConfig(module="esm", target="es2022")


def test_typescript_block_module_only_target_defaults(tmp_path: Path) -> None:
    toml = _TYPESCRIPT_BASE_TOML + '\n[typescript]\nmodule = "esm"\n'
    (tmp_path / "vergil.toml").write_text(toml)
    cfg = read_config(tmp_path)
    assert cfg.typescript.module == "esm"
    assert cfg.typescript.target == DEFAULT_TYPESCRIPT_TARGET


def test_typescript_block_target_only_module_defaults(tmp_path: Path) -> None:
    toml = _TYPESCRIPT_BASE_TOML + '\n[typescript]\ntarget = "es2022"\n'
    (tmp_path / "vergil.toml").write_text(toml)
    cfg = read_config(tmp_path)
    assert cfg.typescript.module == DEFAULT_TYPESCRIPT_MODULE
    assert cfg.typescript.target == "es2022"


def test_typescript_module_rejects_nonsense(tmp_path: Path) -> None:
    # cjs is deferred (spec §9 ledger): not yet a valid value, so it is
    # rejected rather than silently ignored.
    toml = _TYPESCRIPT_BASE_TOML + '\n[typescript]\nmodule = "cjs"\n'
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=r"\[typescript\]\.module 'cjs'"):
        read_config(tmp_path)


def test_typescript_module_non_string_rejected(tmp_path: Path) -> None:
    toml = _TYPESCRIPT_BASE_TOML + "\n[typescript]\nmodule = 6\n"
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=r"\[typescript\]\.module must be a string"):
        read_config(tmp_path)


def test_typescript_target_rejects_nonsense(tmp_path: Path) -> None:
    toml = _TYPESCRIPT_BASE_TOML + '\n[typescript]\ntarget = "banana"\n'
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=r"\[typescript\]\.target 'banana'"):
        read_config(tmp_path)


def test_typescript_target_non_string_rejected(tmp_path: Path) -> None:
    toml = _TYPESCRIPT_BASE_TOML + "\n[typescript]\ntarget = 2022\n"
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=r"\[typescript\]\.target must be a string"):
        read_config(tmp_path)


def test_warns_unrecognized_typescript_key(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    toml = _TYPESCRIPT_BASE_TOML + '\n[typescript]\nmodule = "esm"\nlib = "es2022"\n'
    (tmp_path / "vergil.toml").write_text(toml)
    read_config(tmp_path)
    assert "unrecognized key 'lib' in [typescript]" in capsys.readouterr().err


def test_typescript_block_not_flagged_as_unrecognized_section(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    toml = _TYPESCRIPT_BASE_TOML + '\n[typescript]\nmodule = "esm"\n'
    (tmp_path / "vergil.toml").write_text(toml)
    read_config(tmp_path)
    assert "unrecognized section [typescript]" not in capsys.readouterr().err


# -- [test] section (epic vergil-project/.github#333, Task 5) ------------------


def test_test_config_defaults_parallel_true_when_section_absent(tmp_path: Path) -> None:
    """With no [test] block, parallel defaults on (no repo is left known-broken)."""
    (tmp_path / "vergil.toml").write_text(_VALID_TOML)
    cfg = read_config(tmp_path)
    assert cfg.test == TestConfig(parallel=True)
    assert cfg.test.parallel is True


def test_test_config_parallel_false_opt_out(tmp_path: Path) -> None:
    toml = _VALID_TOML + "\n[test]\nparallel = false\n"
    (tmp_path / "vergil.toml").write_text(toml)
    cfg = read_config(tmp_path)
    assert cfg.test == TestConfig(parallel=False)
    assert cfg.test.parallel is False


def test_test_config_parallel_true_explicit(tmp_path: Path) -> None:
    toml = _VALID_TOML + "\n[test]\nparallel = true\n"
    (tmp_path / "vergil.toml").write_text(toml)
    cfg = read_config(tmp_path)
    assert cfg.test.parallel is True


def test_test_config_non_bool_parallel_raises_config_error(tmp_path: Path) -> None:
    toml = _VALID_TOML + '\n[test]\nparallel = "yes"\n'
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=r"\[test\]\.parallel must be a boolean"):
        read_config(tmp_path)


def test_warns_unrecognized_test_key(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    toml = _VALID_TOML + "\n[test]\nparallel = true\nbogus = 4\n"
    (tmp_path / "vergil.toml").write_text(toml)
    read_config(tmp_path)
    assert "unrecognized key 'bogus' in [test]" in capsys.readouterr().err


# -- [test].workers and [test.<context>] (issue #3322) ------------------------


def test_test_workers_defaults_auto(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_VALID_TOML)
    cfg = read_config(tmp_path)
    assert cfg.test.workers == "auto"
    assert cfg.test.context_workers == {}


@pytest.mark.parametrize(
    ("value", "expected"),
    [("12", 12), ("1", 1), ('"auto"', "auto"), ('"12"', 12)],
)
def test_test_workers_accepts_auto_or_positive_int(
    tmp_path: Path, value: str, expected: int | str
) -> None:
    (tmp_path / "vergil.toml").write_text(_VALID_TOML + f"\n[test]\nworkers = {value}\n")
    assert read_config(tmp_path).test.workers == expected


@pytest.mark.parametrize("value", ["0", "-2", '"many"', "true", "1.5"])
def test_test_workers_rejects_invalid(tmp_path: Path, value: str) -> None:
    (tmp_path / "vergil.toml").write_text(_VALID_TOML + f"\n[test]\nworkers = {value}\n")
    with pytest.raises(ConfigError, match=r'\[test\]\.workers must be "auto" or a positive'):
        read_config(tmp_path)


def test_test_context_override_parsed(tmp_path: Path) -> None:
    toml = _VALID_TOML + '\n[test]\nworkers = "auto"\n\n[test.local-vm]\nworkers = 12\n'
    (tmp_path / "vergil.toml").write_text(toml)
    cfg = read_config(tmp_path)
    assert cfg.test.context_workers == {"local-vm": 12}


def test_test_context_table_not_flagged_unrecognized(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    toml = _VALID_TOML + "\n[test.ci]\nworkers = 4\n\n[test.cloud-vm]\nworkers = 8\n"
    (tmp_path / "vergil.toml").write_text(toml)
    read_config(tmp_path)
    assert "unrecognized" not in capsys.readouterr().err


def test_test_unknown_context_table_warns(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    toml = _VALID_TOML + "\n[test.my-laptop]\nworkers = 4\n"
    (tmp_path / "vergil.toml").write_text(toml)
    cfg = read_config(tmp_path)
    assert "unrecognized key 'my-laptop' in [test]" in capsys.readouterr().err
    assert cfg.test.context_workers == {}


def test_test_context_unknown_key_warns(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    toml = _VALID_TOML + "\n[test.local-vm]\nworkers = 12\nparallel = false\n"
    (tmp_path / "vergil.toml").write_text(toml)
    read_config(tmp_path)
    assert "unrecognized key 'parallel' in [test.local-vm]" in capsys.readouterr().err


def test_test_context_missing_workers_raises(tmp_path: Path) -> None:
    toml = _VALID_TOML + "\n[test.local-vm]\n"
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=r"\[test\.local-vm\] missing required field 'workers'"):
        read_config(tmp_path)


def test_test_context_not_a_table_raises(tmp_path: Path) -> None:
    toml = _VALID_TOML + "\n[test]\nlocal-vm = 12\n"
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=r"\[test\.local-vm\] must be a table"):
        read_config(tmp_path)


def test_test_context_invalid_workers_raises(tmp_path: Path) -> None:
    toml = _VALID_TOML + "\n[test.local-vm]\nworkers = 0\n"
    (tmp_path / "vergil.toml").write_text(toml)
    with pytest.raises(ConfigError, match=r"\[test\.local-vm\]\.workers must be"):
        read_config(tmp_path)


def test_resolve_workers_context_override_wins() -> None:
    cfg = TestConfig(workers=4, context_workers={"local-vm": 12})
    assert cfg.resolve_workers("local-vm") == (12, "[test.local-vm].workers")


@pytest.mark.parametrize("context", [None, "ci"])
def test_resolve_workers_falls_back_to_default(context: str | None) -> None:
    cfg = TestConfig(workers=4, context_workers={"local-vm": 12})
    assert cfg.resolve_workers(context) == (4, "[test].workers")


def test_parse_test_workers_accepts_digit_string() -> None:
    assert parse_test_workers(" 16 ", "VRG_TEST_WORKERS") == 16
    assert parse_test_workers("auto", "VRG_TEST_WORKERS") == "auto"


def test_parse_test_workers_error_names_source() -> None:
    with pytest.raises(ConfigError, match=r"^VRG_TEST_WORKERS must be"):
        parse_test_workers("0", "VRG_TEST_WORKERS")


def test_test_block_not_flagged_as_unrecognized_section(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    toml = _VALID_TOML + "\n[test]\nparallel = true\n"
    (tmp_path / "vergil.toml").write_text(toml)
    read_config(tmp_path)
    assert "unrecognized section [test]" not in capsys.readouterr().err


# -- [package] (epic vergil-project/.github#356, spec §5.2/§5.4) -------------

_PKG_PY = (
    _VALID_TOML
    + """
[package]
builder = "python"
vendor = "vergil"
summary = "Shared tooling"
smoke = "vrg-whoami --mode"

[package.python]
runtime = "3.14.4"
"""
)

_PKG_STAGED = (
    _VALID_TOML
    + """
[package]
builder = "staged"
vendor = "vergil"
name = "vergil-archive-keyring"
summary = "Keyring"
smoke = "true"
noarch = true
"""
)

_KEYRING_OVERLAY = (
    "contents:\n  - src: keys/vergil.asc\n    dst: /usr/share/keyrings/vergil-archive-keyring.asc\n"
)


def _with_pkg_line(body: str, line: str) -> str:
    return body.replace("[package]\n", f"[package]\n{line}\n", 1)


def test_package_python_parses(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "vergil.toml").write_text(_PKG_PY)
    (tmp_path / "uv.lock").write_text("version = 1\n")
    pkg = read_config(tmp_path).package
    assert pkg is not None
    assert pkg.python is not None
    assert (pkg.builder, pkg.vendor, pkg.python.runtime) == ("python", "vergil", "3.14.4")
    assert (pkg.summary, pkg.smoke) == ("Shared tooling", "vrg-whoami --mode")
    assert (pkg.exclude, pkg.targets, pkg.native, pkg.noarch) == ([], None, [], False)
    assert (pkg.name, pkg.version, pkg.python.commands, pkg.staged) == (None, None, None, None)
    err = capsys.readouterr().err
    assert "unrecognized section [package]" not in err
    assert "unrecognized key" not in err


def test_package_python_full_parse(tmp_path: Path) -> None:
    body = (
        _PKG_PY.replace(
            "[package]\n",
            '[package]\nname = "vt"\nversion = "3.14.4+20261001"\nexclude = ["rhel/*/arm64"]\n'
            'native = ["ubuntu/26.04/*"]\n',
        )
        + 'commands = ["vrg-git"]\n'
    )
    (tmp_path / "vergil.toml").write_text(body)
    (tmp_path / "uv.lock").write_text("version = 1\n")
    pkg = read_config(tmp_path).package
    assert pkg is not None
    assert pkg.python is not None
    assert (pkg.name, pkg.version) == ("vt", "3.14.4+20261001")
    assert (pkg.exclude, pkg.native, pkg.python.commands) == (
        ["rhel/*/arm64"],
        ["ubuntu/26.04/*"],
        ["vrg-git"],
    )


def test_package_upstream_version_parses(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "vergil.toml").write_text(
        _with_pkg_line(_PKG_STAGED, 'upstream-version = "3.15.1+20261021"')
        + '[package.staged]\nbuild-command = "x"\n'
    )
    pkg = read_config(tmp_path).package
    assert pkg is not None
    assert (pkg.version, pkg.upstream_version) == (None, "3.15.1+20261021")
    assert "unrecognized key" not in capsys.readouterr().err


def test_upstream_version_and_version_exclusive(tmp_path: Path) -> None:
    body = _with_pkg_line(_PKG_STAGED, 'version = "2.0"\nupstream-version = "3.15.1+20261021"')
    (tmp_path / "vergil.toml").write_text(body)
    with pytest.raises(ConfigError, match=r"\[package\] sets both version and upstream-version"):
        read_config(tmp_path)


def test_package_targets_subset_parses(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_with_pkg_line(_PKG_PY, 'targets = ["ubuntu/*/*"]'))
    (tmp_path / "uv.lock").write_text("version = 1\n")
    pkg = read_config(tmp_path).package
    assert pkg is not None
    assert pkg.targets == ["ubuntu/*/*"]


def test_no_package_section_is_none(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_VALID_TOML)
    assert read_config(tmp_path).package is None


@pytest.mark.parametrize(
    ("extra", "match"),
    [
        ('exclude = ["x/y/z"]', r"\[package\]\.exclude pattern 'x/y/z' matches no target"),
        ('targets = ["x/y/z"]', r"\[package\]\.targets pattern 'x/y/z' matches no target"),
        ('exclude = ["*/*/*"]', r"\[package\] selects no targets"),
        ("targets = []", r"\[package\] selects no targets"),
        (
            'targets = ["ubuntu/*/*"]\nexclude = ["rhel/*/*"]',
            r"\[package\]: set at most one of exclude, targets",
        ),
        (
            'native = ["rhel/*/*"]\ntargets = ["ubuntu/*/*"]',
            r"\[package\]\.native pattern 'rhel/\*/\*' matches no selected target",
        ),
        ('builder = "cmake"', r"\[package\]\.builder must be one of python, staged"),
        ('exclude = "rhel/*/*"', r"\[package\]\.exclude must be a list of strings"),
        ("targets = [1]", r"\[package\]\.targets must be a list of strings"),
        ('noarch = "yes"', r"\[package\]\.noarch must be a boolean"),
        ('version = "v1"', r"\[package\]\.version must match"),
        ("version = 1", r"\[package\]\.version must match"),
        ('upstream-version = "v1"', r"\[package\]\.upstream-version must match"),
        ("upstream-version = 1", r"\[package\]\.upstream-version must match"),
        (
            'version = "2.0"\nupstream-version = "3.15.1+20261021"',
            r"\[package\] sets both version and upstream-version",
        ),
        ("name = 5", r"\[package\]\.name must be a non-empty string"),
        ('name = ""', r"\[package\]\.name must be a non-empty string"),
        ('native = ["*/*/*"]\nnoarch = true', r"\[package\]\.native cannot be combined with"),
    ],
)
def test_package_errors(tmp_path: Path, extra: str, match: str) -> None:
    body = _PKG_PY.replace('builder = "python"\n', "") if extra.startswith("builder") else _PKG_PY
    (tmp_path / "vergil.toml").write_text(_with_pkg_line(body, extra))
    with pytest.raises(ConfigError, match=match):
        read_config(tmp_path)


@pytest.mark.parametrize("key", ["vendor", "summary", "smoke"])
def test_package_required_strings(tmp_path: Path, key: str) -> None:
    lines = [ln for ln in _PKG_PY.splitlines(keepends=True) if not ln.startswith(f"{key} =")]
    (tmp_path / "vergil.toml").write_text("".join(lines))
    with pytest.raises(ConfigError, match=rf"\[package\]\.{key} is required"):
        read_config(tmp_path)


def test_package_must_be_a_table(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text('package = "yes"\n' + _VALID_TOML)
    with pytest.raises(ConfigError, match=r"\[package\] must be a table"):
        read_config(tmp_path)


def test_exclude_everything_is_an_error(tmp_path: Path) -> None:  # Review Focus 4
    (tmp_path / "vergil.toml").write_text(_with_pkg_line(_PKG_PY, 'exclude = ["*/*/*"]'))
    with pytest.raises(ConfigError, match=r"selects no targets"):
        read_config(tmp_path)


def test_error_names_the_config_path(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_with_pkg_line(_PKG_PY, 'exclude = ["*/*/*"]'))
    with pytest.raises(ConfigError, match=str(tmp_path / "vergil.toml")):
        read_config(tmp_path)


def test_python_builder_requires_uv_lock(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_PKG_PY)
    with pytest.raises(ConfigError, match=r'builder = "python" requires a uv\.lock'):
        read_config(tmp_path)


def test_staged_builder_does_not_need_uv_lock(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_PKG_STAGED + '\n[package.staged]\nbuild-command = "x"\n')
    assert read_config(tmp_path).package is not None


def test_python_builder_runtime_is_optional(tmp_path: Path) -> None:
    # Absent, the runtime follows the resolved version (epic .github#407 spec §7).
    (tmp_path / "vergil.toml").write_text(
        _PKG_PY.replace('\n[package.python]\nruntime = "3.14.4"\n', "")
    )
    (tmp_path / "uv.lock").write_text("version = 1\n")
    pkg = read_config(tmp_path).package
    assert pkg is not None
    assert pkg.python is not None
    assert (pkg.python.runtime, pkg.python.commands) == (None, None)


def test_python_table_without_runtime_is_unpinned(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(
        _PKG_PY.replace('runtime = "3.14.4"', 'commands = ["vrg-whoami"]')
    )
    (tmp_path / "uv.lock").write_text("version = 1\n")
    pkg = read_config(tmp_path).package
    assert pkg is not None
    assert pkg.python is not None
    assert (pkg.python.runtime, pkg.python.commands) == (None, ["vrg-whoami"])


@pytest.mark.parametrize("runtime", ['"3.14"', '"3.14.4rc1"', "3", '"3.14.4\\n"'])
def test_runtime_must_be_exact_patch(tmp_path: Path, runtime: str) -> None:
    (tmp_path / "vergil.toml").write_text(_PKG_PY.replace('"3.14.4"', runtime))
    with pytest.raises(ConfigError, match=r"runtime must be an exact CPython patch"):
        read_config(tmp_path)


def test_python_commands_must_be_strings(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_PKG_PY + "commands = [1]\n")
    with pytest.raises(ConfigError, match=r"\[package\.python\]\.commands must be a list"):
        read_config(tmp_path)


def test_python_subtable_must_be_a_table(tmp_path: Path) -> None:
    body = _PKG_PY.replace('\n[package.python]\nruntime = "3.14.4"\n', "")
    (tmp_path / "vergil.toml").write_text(_with_pkg_line(body, 'python = "3.14.4"'))
    with pytest.raises(ConfigError, match=r"\[package\.python\] must be a table"):
        read_config(tmp_path)


def test_unknown_subtable_keys_warn(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "vergil.toml").write_text(_PKG_PY + 'comands = ["x"]\n')
    (tmp_path / "uv.lock").write_text("version = 1\n")
    read_config(tmp_path)
    assert "unrecognized key 'comands' in [package.python]" in capsys.readouterr().err


def test_cross_builder_subtable_is_an_error(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_PKG_PY + '\n[package.staged]\nbuild-command = "x"\n')
    with pytest.raises(
        ConfigError, match=r"\[package\.staged\] is only valid with builder = \"staged\""
    ):
        read_config(tmp_path)


def test_python_subtable_with_staged_builder_is_an_error(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_PKG_STAGED + '\n[package.python]\nruntime = "3.14.4"\n')
    with pytest.raises(
        ConfigError, match=r"\[package\.python\] is only valid with builder = \"python\""
    ):
        read_config(tmp_path)


def test_staged_needs_command_or_overlay_files(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_PKG_STAGED)
    with pytest.raises(
        ConfigError,
        match=r"builder = \"staged\" needs \[package\.staged\]\.build-command or overlay contents",
    ):
        read_config(tmp_path)


def test_staged_overlay_without_contents_is_not_enough(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_PKG_STAGED)
    (tmp_path / "packaging").mkdir()
    (tmp_path / "packaging" / "nfpm.overlay.yaml").write_text("provides: [x]\n")
    with pytest.raises(ConfigError, match=r"needs \[package\.staged\]\.build-command"):
        read_config(tmp_path)


def test_staged_with_overlay_contents_is_valid(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_PKG_STAGED)
    (tmp_path / "packaging").mkdir()
    (tmp_path / "packaging" / "nfpm.overlay.yaml").write_text(_KEYRING_OVERLAY)
    pkg = read_config(tmp_path).package
    assert pkg is not None
    assert pkg.name == "vergil-archive-keyring"
    assert pkg.noarch
    assert pkg.staged is not None
    assert pkg.staged.build_command is None
    assert pkg.python is None


def test_staged_with_build_command_is_valid(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(
        _PKG_STAGED + '\n[package.staged]\nbuild-command = "packaging/build.sh"\n'
    )
    pkg = read_config(tmp_path).package
    assert pkg is not None
    assert pkg.staged is not None
    assert pkg.staged.build_command == "packaging/build.sh"


def test_staged_build_command_must_be_a_string(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_PKG_STAGED + "\n[package.staged]\nbuild-command = 1\n")
    with pytest.raises(ConfigError, match=r"\[package\.staged\]\.build-command must be a string"):
        read_config(tmp_path)


def test_staged_requires_name(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(
        _PKG_STAGED.replace('name = "vergil-archive-keyring"\n', "")
        + '\n[package.staged]\nbuild-command = "x"\n'
    )
    with pytest.raises(ConfigError, match=r"\[package\]\.name is required for builder = .staged."):
        read_config(tmp_path)


def test_overlay_must_be_a_mapping(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_PKG_PY)
    (tmp_path / "packaging").mkdir()
    (tmp_path / "packaging" / "nfpm.overlay.yaml").write_text("- not a mapping\n")
    with pytest.raises(ConfigError, match=r"nfpm.overlay.yaml must be a YAML mapping"):
        read_config(tmp_path)


def test_overlay_must_be_valid_yaml(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_PKG_PY)
    (tmp_path / "packaging").mkdir()
    (tmp_path / "packaging" / "nfpm.overlay.yaml").write_text("contents: [unclosed\n")
    with pytest.raises(ConfigError, match=r"nfpm.overlay.yaml is not valid YAML"):
        read_config(tmp_path)


def test_empty_overlay_is_allowed(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_PKG_PY)
    (tmp_path / "uv.lock").write_text("version = 1\n")
    (tmp_path / "packaging").mkdir()
    (tmp_path / "packaging" / "nfpm.overlay.yaml").write_text("")
    assert read_config(tmp_path).package is not None


def test_overlay_may_not_set_identity_keys(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_PKG_PY)
    (tmp_path / "packaging").mkdir()
    (tmp_path / "packaging" / "nfpm.overlay.yaml").write_text("name: other\n")
    with pytest.raises(ConfigError, match=r"overlay may not set 'name'"):
        read_config(tmp_path)


def test_overlay_is_ignored_without_package_section(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_VALID_TOML)
    (tmp_path / "packaging").mkdir()
    (tmp_path / "packaging" / "nfpm.overlay.yaml").write_text("name: other\n")
    assert read_config(tmp_path).package is None


# -- [[package]]: several packages per repo (epic vergil-project/.github#472) ---


def _staged_entry(name: str | None, vendor: str = "vergil", extra: str = "") -> str:
    name_line = f'name = "{name}"\n' if name is not None else ""
    return (
        "\n[[package]]\n"
        'builder = "staged"\n'
        f'vendor = "{vendor}"\n'
        f"{name_line}"
        'summary = "S"\n'
        'smoke = "true"\n'
        "noarch = true\n"
        f"{extra}"
        "\n[package.staged]\n"
        'build-command = "x"\n'
    )


def _python_entry(name: str | None) -> str:
    name_line = f'name = "{name}"\n' if name is not None else ""
    return (
        "\n[[package]]\n"
        'builder = "python"\n'
        'vendor = "vergil"\n'
        f"{name_line}"
        'summary = "S"\n'
        'smoke = "true"\n'
    )


def test_single_table_is_one_entry(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_PKG_PY)
    (tmp_path / "uv.lock").write_text("version = 1\n")
    cfg = read_config(tmp_path)
    assert len(cfg.packages) == 1
    assert cfg.package is cfg.packages[0]
    assert single_vendor(cfg) == "vergil"


def test_single_array_entry_is_one_entry(tmp_path: Path) -> None:
    # One [[package]] entry is a single package: the pyproject name fallback holds.
    (tmp_path / "vergil.toml").write_text(_VALID_TOML + _python_entry(None))
    (tmp_path / "uv.lock").write_text("version = 1\n")
    cfg = read_config(tmp_path)
    assert len(cfg.packages) == 1
    assert cfg.package is cfg.packages[0]
    assert cfg.packages[0].name is None


def test_single_array_entry_may_use_overlay(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_VALID_TOML + _staged_entry("a"))
    (tmp_path / "packaging").mkdir()
    (tmp_path / "packaging" / "nfpm.overlay.yaml").write_text(_KEYRING_OVERLAY)
    assert read_config(tmp_path).package is not None


def test_array_of_tables_parses(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "vergil.toml").write_text(_VALID_TOML + _staged_entry("a") + _staged_entry("b"))
    cfg = read_config(tmp_path)
    assert [p.name for p in cfg.packages] == ["a", "b"]
    assert isinstance(cfg.packages, tuple)
    assert single_vendor(cfg) == "vergil"
    assert "unrecognized" not in capsys.readouterr().err


def test_array_entry_unknown_key_warns(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    body = _VALID_TOML + _staged_entry("a") + _staged_entry("b", extra="bogus = 1\n")
    (tmp_path / "vergil.toml").write_text(body)
    read_config(tmp_path)
    assert "unrecognized key 'bogus' in [package]" in capsys.readouterr().err


def test_multi_requires_names(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_VALID_TOML + _staged_entry("a") + _python_entry(None))
    (tmp_path / "uv.lock").write_text("version = 1\n")
    with pytest.raises(ConfigError, match=r"every \[\[package\]\] entry must set name"):
        read_config(tmp_path)


def test_multi_unique_names(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_VALID_TOML + _staged_entry("a") + _staged_entry("a"))
    with pytest.raises(ConfigError, match=r"duplicate \[\[package\]\] name 'a'"):
        read_config(tmp_path)


def test_multi_single_vendor(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(
        _VALID_TOML + _staged_entry("a", "vergil") + _staged_entry("b", "other")
    )
    with pytest.raises(ConfigError, match=r"all \[\[package\]\] entries must share one vendor"):
        read_config(tmp_path)


def test_multi_refuses_overlay(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_VALID_TOML + _staged_entry("a") + _staged_entry("b"))
    (tmp_path / "packaging").mkdir()
    (tmp_path / "packaging" / "nfpm.overlay.yaml").write_text(_KEYRING_OVERLAY)
    with pytest.raises(
        ConfigError,
        match=r"packaging/nfpm\.overlay\.yaml applies only to a single \[package\]",
    ):
        read_config(tmp_path)


def test_multi_checks_each_entry(tmp_path: Path) -> None:
    # The repo-level checks run per entry: a python entry still needs uv.lock.
    (tmp_path / "vergil.toml").write_text(_VALID_TOML + _staged_entry("a") + _python_entry("b"))
    with pytest.raises(ConfigError, match=r'builder = "python" requires a uv\.lock'):
        read_config(tmp_path)


def test_multi_entry_errors_propagate(tmp_path: Path) -> None:
    body = _VALID_TOML + _staged_entry("a") + _staged_entry("b", extra='exclude = "x"\n')
    (tmp_path / "vergil.toml").write_text(body)
    with pytest.raises(ConfigError, match=r"\[package\]\.exclude must be a list of strings"):
        read_config(tmp_path)


def test_package_array_entry_must_be_a_table(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text("package = [1, 2]\n" + _VALID_TOML)
    with pytest.raises(ConfigError, match=r"every \[\[package\]\] entry must be a table"):
        read_config(tmp_path)


def test_empty_package_array_is_an_error(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text("package = []\n" + _VALID_TOML)
    with pytest.raises(ConfigError, match=r"\[\[package\]\] must have at least one entry"):
        read_config(tmp_path)


def test_package_property_refuses_multi(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_VALID_TOML + _staged_entry("a") + _staged_entry("b"))
    cfg = read_config(tmp_path)
    with pytest.raises(
        ConfigError, match=r"declares 2 \[\[package\]\] entries; read cfg\.packages"
    ):
        _ = cfg.package


def test_no_package_empty(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_VALID_TOML)
    cfg = read_config(tmp_path)
    assert cfg.packages == ()
    assert cfg.package is None
    assert single_vendor(cfg) is None


# -- integration_branch (issue #3386) ------------------------------------------


@pytest.mark.parametrize(
    "model", ["library-release", "application-promotion", "docs-single-branch"]
)
def test_integration_branch_per_model(tmp_path: Path, model: str) -> None:
    toml = _VALID_TOML.replace('"library-release"', f'"{model}"')
    (tmp_path / "vergil.toml").write_text(toml)
    assert integration_branch(tmp_path) == INTEGRATION_BRANCH_BY_MODEL[model]


def test_integration_branch_every_model_is_mapped() -> None:
    # A new branching model must declare its integration branch, never fall
    # through to a silent default.
    assert set(INTEGRATION_BRANCH_BY_MODEL) == _ENUMS["branching-model"]


def test_integration_branch_missing_config_raises(tmp_path: Path) -> None:
    # No vergil.toml is a loud error, never a guessed integration branch (#5715).
    with pytest.raises(FileNotFoundError, match="vergil.toml not found at"):
        integration_branch(tmp_path)


def test_integration_branch_propagates_config_error(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text("[invalid\n")
    with pytest.raises(ConfigError):
        integration_branch(tmp_path)
