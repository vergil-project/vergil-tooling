"""Tests for local repo config audit checks."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from vergil_tooling.lib import dependabot, gitignore, repo_config
from vergil_tooling.lib.config import ConfigError
from vergil_tooling.lib.repo_config import ClaudeMdMarkerError, audit_local_config

if TYPE_CHECKING:
    from vergil_tooling.lib.github_config import ConfigDiff, DiffItem

_MINIMAL_VERGIL_TOML = """\
[project]
repository-type = "library"
versioning-scheme = "semver"
branching-model = "library-release"
release-model = "tagged-release"
primary-language = "python"

[project.co-authors]

[ci]
versions = ["3.12"]

[dependencies]
vergil = "v2.0.7"
"""

_MINIMAL_VERGIL_TOML_VER = """\
[project]
repository-type = "library"
versioning-scheme = "semver"
branching-model = "library-release"
release-model = "tagged-release"
primary-language = "python"

[project.co-authors]

[ci]
versions = ["3.12"]

[dependencies]
vergil = "{version}"
"""


class TestVergilToml:
    def test_missing(self, tmp_path: Path) -> None:
        diff = audit_local_config(tmp_path)
        fields = {i.field for i in diff.items}
        assert "local.vergil_toml" in fields

    def test_malformed(self, tmp_path: Path) -> None:
        (tmp_path / "vergil.toml").write_text("not valid toml {{{")
        diff = audit_local_config(tmp_path)
        matches = [i for i in diff.items if i.field == "local.vergil_toml"]
        assert len(matches) == 1
        actual = str(matches[0].actual).lower()
        assert "not valid toml" in actual or "invalid" in actual

    def test_missing_required_field(self, tmp_path: Path) -> None:
        (tmp_path / "vergil.toml").write_text("[project]\n")
        diff = audit_local_config(tmp_path)
        matches = [i for i in diff.items if i.field == "local.vergil_toml"]
        assert len(matches) == 1

    def test_valid(self, tmp_path: Path) -> None:
        (tmp_path / "vergil.toml").write_text(_MINIMAL_VERGIL_TOML)
        diff = audit_local_config(tmp_path)
        fields = {i.field for i in diff.items}
        assert "local.vergil_toml" not in fields


_TEMPLATE_PATH = (
    Path(__file__).resolve().parents[2]
    / "src"
    / "vergil_tooling"
    / "data"
    / "claude_md_consumer.md"
)
_TEMPLATE_TEXT = _TEMPLATE_PATH.read_text(encoding="utf-8")
_SHIM_PATH = _TEMPLATE_PATH.with_name("hook_guard_shim.sh")


class TestHookGuardShim:
    def test_missing(self, tmp_path: Path) -> None:
        diff = audit_local_config(tmp_path)
        fields = {i.field for i in diff.items}
        assert "local.hook_guard_shim" in fields

    @staticmethod
    def _shim_items(root: Path) -> list[DiffItem]:
        return [i for i in audit_local_config(root).items if i.field == "local.hook_guard_shim"]

    @staticmethod
    def _write_shim(root: Path, data: bytes) -> Path:
        hooks_dir = root / ".claude" / "hooks"
        hooks_dir.mkdir(parents=True)
        path = hooks_dir / "guard.sh"
        path.write_bytes(data)
        path.chmod(0o755)
        return path

    def test_missing_reports_missing(self, tmp_path: Path) -> None:
        [item] = self._shim_items(tmp_path)
        assert (item.expected, item.actual) == ("present", "missing")

    def test_matching_shim_passes(self, tmp_path: Path) -> None:
        self._write_shim(tmp_path, _SHIM_PATH.read_bytes())
        assert self._shim_items(tmp_path) == []

    def test_stale_shim_is_drift(self, tmp_path: Path) -> None:
        """A copy that is present but not the packaged shim fails the audit (#4109)."""
        self._write_shim(tmp_path, b"#!/usr/bin/env bash\nexec vrg-hook-guard\n")
        [item] = self._shim_items(tmp_path)
        assert item.actual == "differs from the packaged shim (stale or locally edited)"
        assert item.expected == (
            "matches the packaged shim (src/vergil_tooling/data/hook_guard_shim.sh)"
        )

    def test_crlf_shim_is_drift(self, tmp_path: Path) -> None:
        """The comparison is on bytes: a CRLF copy is drift, not a newline-normalized pass."""
        self._write_shim(tmp_path, _SHIM_PATH.read_bytes().replace(b"\n", b"\r\n"))
        [item] = self._shim_items(tmp_path)
        assert item.actual == "differs from the packaged shim (stale or locally edited)"

    def test_unreadable_shim_is_reported(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A shim that cannot be read is a reported item, never a pass."""
        path = self._write_shim(tmp_path, _SHIM_PATH.read_bytes())
        real_read_bytes = Path.read_bytes

        def failing_read_bytes(self: Path) -> bytes:
            if self == path:
                raise PermissionError("Permission denied")
            return real_read_bytes(self)

        monkeypatch.setattr(Path, "read_bytes", failing_read_bytes)
        [item] = self._shim_items(tmp_path)
        assert item.expected == "readable"
        assert item.actual == "unreadable (Permission denied)"

    def test_missing_packaged_shim_is_fatal(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A missing packaged shim raises; it never makes every repo's shim pass or fail."""
        self._write_shim(tmp_path, _SHIM_PATH.read_bytes())

        def missing(name: str) -> str:
            raise FileNotFoundError(name)

        monkeypatch.setattr(repo_config, "_read_data_file", missing)
        with pytest.raises(FileNotFoundError, match="hook_guard_shim.sh"):
            repo_config._check_hook_guard_shim(tmp_path, [])

    def test_render_is_the_packaged_file(self) -> None:
        assert repo_config.render_hook_guard_shim() == _SHIM_PATH.read_text(encoding="utf-8")


class TestClaudeMd:
    def test_missing_file(self, tmp_path: Path) -> None:
        diff = audit_local_config(tmp_path)
        fields = {i.field for i in diff.items}
        assert "local.claude_md" in fields

    def test_without_template(self, tmp_path: Path) -> None:
        (tmp_path / "CLAUDE.md").write_text("# CLAUDE.md\n\nSome other content.\n")
        diff = audit_local_config(tmp_path)
        fields = {i.field for i in diff.items}
        assert "local.claude_md" in fields

    def test_claude_md_legacy_form_fails(self, tmp_path: Path) -> None:
        # The legacy no-marker form (the template verbatim, unmarked) was
        # retired with the bridge (epic vergil-project/.github#558).
        content = "# CLAUDE.md\n\n" + _TEMPLATE_TEXT + "\n## Project Overview\n"
        (tmp_path / "CLAUDE.md").write_text(content)
        diff = audit_local_config(tmp_path)
        [item] = [i for i in diff.items if i.field == "local.claude_md"]
        assert item.expected == "well-formed template markers"
        assert item.actual == "no template markers"
        assert diff.warnings == []

    def test_single_char_difference_fails(self, tmp_path: Path) -> None:
        modified = _TEMPLATE_TEXT.replace("vrg-git", "vrg-Git", 1)
        (tmp_path / "CLAUDE.md").write_text(f"{_BEGIN}\n{modified}{_END}\n")
        diff = audit_local_config(tmp_path)
        fields = {i.field for i in diff.items}
        assert "local.claude_md" in fields


_BEGIN = "<!-- vergil:template:claude-md:begin -->"
_END = "<!-- vergil:template:claude-md:end -->"


def _claude_md_items(tmp_path: Path) -> list[DiffItem]:
    diff = audit_local_config(tmp_path)
    return [i for i in diff.items if i.field == "local.claude_md"]


class TestClaudeMdMarkers:
    def test_marked_region_matching_template_is_compliant(self, tmp_path: Path) -> None:
        content = f"# CLAUDE.md\n\n{_BEGIN}\n{_TEMPLATE_TEXT}{_END}\n"
        (tmp_path / "CLAUDE.md").write_text(content)
        assert _claude_md_items(tmp_path) == []

    def test_repo_local_content_outside_markers_is_ignored(self, tmp_path: Path) -> None:
        content = (
            f"# CLAUDE.md\n\nIntro prose.\n\n{_BEGIN}\n{_TEMPLATE_TEXT}{_END}\n"
            "\n## Identity modes\n\nRepo-local guidance, including the words\n"
            "template not found, which must not confuse the check.\n"
        )
        (tmp_path / "CLAUDE.md").write_text(content)
        assert _claude_md_items(tmp_path) == []

    def test_blank_lines_around_region_are_tolerated(self, tmp_path: Path) -> None:
        content = f"# CLAUDE.md\n\n{_BEGIN}\n\n\n{_TEMPLATE_TEXT}\n\n{_END}\n"
        (tmp_path / "CLAUDE.md").write_text(content)
        assert _claude_md_items(tmp_path) == []

    def test_divergent_line_reports_both_line_numbers(self, tmp_path: Path) -> None:
        first_line = _TEMPLATE_TEXT.splitlines()[0]
        mutated = _TEMPLATE_TEXT.replace(first_line, first_line + " (edited)", 1)
        # _BEGIN is line 1, so template line 1 lands on CLAUDE.md line 2.
        content = f"{_BEGIN}\n{mutated}{_END}\n"
        (tmp_path / "CLAUDE.md").write_text(content)
        items = _claude_md_items(tmp_path)
        assert len(items) == 1
        assert "template line 1" in str(items[0].expected)
        assert first_line in str(items[0].expected)
        assert "line 2" in str(items[0].actual)
        assert f"{first_line} (edited)" in str(items[0].actual)

    def test_truncated_region_reports_missing_template_line(self, tmp_path: Path) -> None:
        template_lines = _TEMPLATE_TEXT.splitlines()
        truncated = "\n".join(template_lines[:-1]) + "\n"
        content = f"{_BEGIN}\n{truncated}{_END}\n"
        (tmp_path / "CLAUDE.md").write_text(content)
        items = _claude_md_items(tmp_path)
        assert len(items) == 1
        assert f"template line {len(template_lines)}" in str(items[0].expected)
        assert "end of marked region" in str(items[0].actual)

    def test_extra_region_content_after_template_fails(self, tmp_path: Path) -> None:
        content = f"{_BEGIN}\n{_TEMPLATE_TEXT}## Extra section\n{_END}\n"
        (tmp_path / "CLAUDE.md").write_text(content)
        items = _claude_md_items(tmp_path)
        assert len(items) == 1
        assert "end of template" in str(items[0].expected)
        assert "## Extra section" in str(items[0].actual)

    def test_begin_without_end_fails(self, tmp_path: Path) -> None:
        content = f"{_BEGIN}\n{_TEMPLATE_TEXT}"
        (tmp_path / "CLAUDE.md").write_text(content)
        items = _claude_md_items(tmp_path)
        assert len(items) == 1
        assert "end marker" in str(items[0].actual)

    def test_end_without_begin_fails(self, tmp_path: Path) -> None:
        content = f"{_TEMPLATE_TEXT}{_END}\n"
        (tmp_path / "CLAUDE.md").write_text(content)
        items = _claude_md_items(tmp_path)
        assert len(items) == 1
        assert "begin marker" in str(items[0].actual)

    def test_multiple_begin_markers_fail(self, tmp_path: Path) -> None:
        content = f"{_BEGIN}\n{_BEGIN}\n{_TEMPLATE_TEXT}{_END}\n"
        (tmp_path / "CLAUDE.md").write_text(content)
        items = _claude_md_items(tmp_path)
        assert len(items) == 1
        assert "multiple begin markers" in str(items[0].actual)

    def test_multiple_end_markers_fail(self, tmp_path: Path) -> None:
        content = f"{_BEGIN}\n{_TEMPLATE_TEXT}{_END}\n{_END}\n"
        (tmp_path / "CLAUDE.md").write_text(content)
        items = _claude_md_items(tmp_path)
        assert len(items) == 1
        assert "multiple end markers" in str(items[0].actual)

    def test_end_before_begin_fails(self, tmp_path: Path) -> None:
        content = f"{_END}\n{_TEMPLATE_TEXT}{_BEGIN}\n"
        (tmp_path / "CLAUDE.md").write_text(content)
        items = _claude_md_items(tmp_path)
        assert len(items) == 1
        assert "before begin marker" in str(items[0].actual)

    def test_verbatim_template_outside_markers_does_not_help(self, tmp_path: Path) -> None:
        mutated = _TEMPLATE_TEXT.replace("vrg-git", "vrg-Git", 1)
        # The verbatim template appears outside the marked region, but the
        # marked region itself diverges — only the marked region counts.
        content = f"{_TEMPLATE_TEXT}\n{_BEGIN}\n{mutated}{_END}\n"
        (tmp_path / "CLAUDE.md").write_text(content)
        items = _claude_md_items(tmp_path)
        assert len(items) == 1


#: The template region as it stood before epic vergil-project/.github#558
#: started (its first line). The bridge that accepted it is gone, so a region
#: that still opens with it fails against the current template.
_OLD_TEMPLATE_FIRST_LINE = "## Memory management"


class TestClaudeMdTemplate:
    @staticmethod
    def _audit(tmp_path: Path, content: str) -> ConfigDiff:
        (tmp_path / "CLAUDE.md").write_text(content)
        return audit_local_config(tmp_path)

    @staticmethod
    def _md_items(diff: ConfigDiff) -> list[DiffItem]:
        return [i for i in diff.items if i.field == "local.claude_md"]

    def test_template_read_only_line_allows_build_scratch(self) -> None:
        # The worktree convention's read-only rule carries one exception:
        # ignored scratch in the main clone's build/. The template's
        # read-only line must state it, so no consumer CLAUDE.md contradicts
        # the convention.
        [line] = [ln for ln in _TEMPLATE_TEXT.splitlines() if "main worktree is read-only" in ln]
        assert "ignored `build/` scratch" in line

    def test_template_validation_section_allows_ad_hoc_container_runs(self) -> None:
        # The Validation section routes every tool through vrg-container-run,
        # allows one-off ad hoc runs while working, and keeps a full
        # vrg-validate as the finishing gate, replacing the older rule that
        # vrg-validate was the only permitted validation command.
        section = _TEMPLATE_TEXT.split("## Validation\n", 1)[1].split("\n## ", 1)[0]
        assert "vrg-container-run -- vrg-validate" in section
        assert "ad hoc" in section
        assert "never directly on the host" in section
        assert "is the only validation command" not in _TEMPLATE_TEXT

    def test_template_names_the_gates_markdown_lint(self) -> None:
        # The ad-hoc markdown lint is vrg-validate's single-file lint, which
        # uses the gate's config; a bare markdownlint run does not (#4589).
        section = _TEMPLATE_TEXT.split("## Validation\n", 1)[1].split("\n## ", 1)[0]
        assert "vrg-container-run -- vrg-validate --markdown" in section
        assert "vrg-container-run -- markdownlint" not in _TEMPLATE_TEXT

    def test_template_prefers_machine_readable_tool_output(self) -> None:
        # The engineering principles carry the machine-readable output rule
        # and the lesson that a switch needs a test of the old misread (#4645).
        section = repo_config.engineering_principles(_marked(_TEMPLATE_TEXT))
        assert "machine-readable output" in section
        assert "`--json`" in section
        assert "fail loudly" in section
        assert "not as a sweep" in section
        assert "old parse misread" in section

    def test_template_states_the_managed_task_closes_upgrade(self) -> None:
        # Report-ready records Ref, and vrg-submit-pr upgrades a managed task's
        # linkage to Closes so its PR closes it on merge (#5191): the PR handoff
        # section must say so beside its "leave --linkage at its default" line.
        section = _TEMPLATE_TEXT.split("## PR handoff\n", 1)[1].split("\n## ", 1)[0]
        assert "`--linkage` at its default (`Ref`)" in section
        assert "upgrades it to `Closes` for a managed task" in section

    def test_template_hands_human_steps_as_copy_paste_blocks(self) -> None:
        # Steps the human runs are handed as plain copy-paste blocks for their
        # own terminal, apart from the agent's narrative and without the `!`
        # prefix (#5243).
        section = _TEMPLATE_TEXT.split("## Git and GitHub\n", 1)[1].split("\n## ", 1)[0]
        assert "copy-paste block" in section
        assert "never with the `!` prefix" in section
        assert "`! <command>`" not in _TEMPLATE_TEXT

    def test_previous_template_files_are_gone(self) -> None:
        assert not (_TEMPLATE_PATH.parent / "claude_md_consumer_previous.md").exists()
        assert not (_TEMPLATE_PATH.parent / "claude_settings_previous.json").exists()

    def test_claude_md_region_current_clean(self, tmp_path: Path) -> None:
        diff = self._audit(tmp_path, f"# CLAUDE.md\n\n{_BEGIN}\n{_TEMPLATE_TEXT}{_END}\n")
        assert self._md_items(diff) == []
        assert diff.warnings == []

    def test_claude_md_region_other_fails_against_current(self, tmp_path: Path) -> None:
        diff = self._audit(tmp_path, f"{_BEGIN}\n{_OLD_TEMPLATE_FIRST_LINE}\n{_END}\n")
        [item] = self._md_items(diff)
        first_line = _TEMPLATE_TEXT.splitlines()[0]
        assert f"template line 1: {first_line}" in str(item.expected)
        assert diff.warnings == []


def _write_lines(tmp_path: Path, count: int, *, trailing_newline: bool = True) -> None:
    """Write a CLAUDE.md of exactly ``count`` lines: the marked template, then filler."""
    head = f"{_BEGIN}\n{_TEMPLATE_TEXT}{_END}\n"
    filler = count - len(head.splitlines())
    assert filler >= 0
    text = head + "".join(f"line {i}\n" for i in range(filler))
    if not trailing_newline:
        text = text.removesuffix("\n")
    (tmp_path / "CLAUDE.md").write_text(text)
    assert len(text.splitlines()) == count


def _length_items(tmp_path: Path) -> list[DiffItem]:
    return [i for i in audit_local_config(tmp_path).items if i.field == "local.claude_md_length"]


class TestClaudeMdLength:
    def test_claude_md_200_lines_passes(self, tmp_path: Path) -> None:
        _write_lines(tmp_path, 200)
        assert _length_items(tmp_path) == []
        assert _claude_md_items(tmp_path) == []

    def test_claude_md_201_lines_fails(self, tmp_path: Path) -> None:
        _write_lines(tmp_path, 201)
        [item] = _length_items(tmp_path)
        assert item.expected == "at most 200 lines"
        assert item.actual == "201 lines"

    def test_claude_md_trailing_newline_not_counted(self, tmp_path: Path) -> None:
        _write_lines(tmp_path, 200, trailing_newline=True)
        assert _length_items(tmp_path) == []
        _write_lines(tmp_path, 200, trailing_newline=False)
        assert _length_items(tmp_path) == []

    def test_max_lines_constant(self) -> None:
        assert repo_config.CLAUDE_MD_MAX_LINES == 200

    def test_missing_claude_md_reports_only_presence(self, tmp_path: Path) -> None:
        assert _length_items(tmp_path) == []
        assert len(_claude_md_items(tmp_path)) == 1


class TestAgentsMd:
    @staticmethod
    def _agents_items(tmp_path: Path) -> list[DiffItem]:
        return [i for i in audit_local_config(tmp_path).items if i.field == "local.agents_md"]

    def test_agents_md_absent_passes(self, tmp_path: Path) -> None:
        assert self._agents_items(tmp_path) == []

    def test_agents_md_present_fails(self, tmp_path: Path) -> None:
        (tmp_path / "AGENTS.md").write_text("# AGENTS.md\n")
        [item] = self._agents_items(tmp_path)
        assert item.expected == "absent"
        assert item.actual == "present"

    def test_agents_md_symlink_fails(self, tmp_path: Path) -> None:
        (tmp_path / "CLAUDE.md").write_text("# CLAUDE.md\n")
        (tmp_path / "AGENTS.md").symlink_to("CLAUDE.md")
        assert len(self._agents_items(tmp_path)) == 1

    def test_agents_md_dangling_symlink_fails(self, tmp_path: Path) -> None:
        (tmp_path / "AGENTS.md").symlink_to("nowhere.md")
        assert len(self._agents_items(tmp_path)) == 1


_DATA_DIR = Path(__file__).resolve().parents[2] / "src" / "vergil_tooling" / "data"
_SETTINGS_TEMPLATE = json.loads((_DATA_DIR / "claude_settings.json").read_text(encoding="utf-8"))
#: The settings shape before epic vergil-project/.github#558: the current
#: template plus the marketplace entry seeded at ``ref: main``.
_SETTINGS_PREVIOUS = {
    **_SETTINGS_TEMPLATE,
    "extraKnownMarketplaces": {
        "vergil-marketplace": {
            "source": {
                "source": "github",
                "repo": "vergil-project/vergil-claude-plugin",
                "ref": "main",
            }
        }
    },
}

#: The exact settings shape pinned by epic vergil-project/.github#558's plan.
_PINNED_SETTINGS = {
    "permissions": {"allow": ["Bash(vrg-*)"]},
    "hooks": {
        "PreToolUse": [
            {
                "matcher": "Bash",
                "hooks": [
                    {
                        "type": "command",
                        "command": "${CLAUDE_PROJECT_DIR}/.claude/hooks/guard.sh",
                    }
                ],
            }
        ]
    },
    "enabledPlugins": {"vergil@vergil-marketplace": True},
    "attribution": {"commit": "", "pr": ""},
    "idleCompaction": False,
}


def _write_settings(tmp_path: Path, settings: object, *, indent: int | None = None) -> None:
    (tmp_path / ".claude").mkdir(exist_ok=True)
    (tmp_path / ".claude" / "settings.json").write_text(json.dumps(settings, indent=indent))


def _settings_items(diff: ConfigDiff) -> list[DiffItem]:
    return [i for i in diff.items if i.field.startswith("local.claude_settings")]


class TestSettingsTemplates:
    def test_current_template_is_the_pinned_shape(self) -> None:
        assert _SETTINGS_TEMPLATE == _PINNED_SETTINGS
        assert "extraKnownMarketplaces" not in _SETTINGS_TEMPLATE


class TestClaudeSettings:
    def test_missing_file(self, tmp_path: Path) -> None:
        diff = audit_local_config(tmp_path)
        fields = {i.field for i in diff.items}
        assert "local.claude_settings" in fields

    def test_invalid_json(self, tmp_path: Path) -> None:
        (tmp_path / ".claude").mkdir()
        (tmp_path / ".claude" / "settings.json").write_text("{bad json")
        diff = audit_local_config(tmp_path)
        matches = [i for i in diff.items if i.field == "local.claude_settings"]
        assert len(matches) == 1
        assert "valid JSON" in str(matches[0].expected)

    def test_not_an_object(self, tmp_path: Path) -> None:
        (tmp_path / ".claude").mkdir()
        (tmp_path / ".claude" / "settings.json").write_text('"just a string"')
        diff = audit_local_config(tmp_path)
        matches = [i for i in diff.items if i.field == "local.claude_settings"]
        assert len(matches) == 1
        assert "JSON object" in str(matches[0].expected)

    def test_settings_current_template_passes_clean(self, tmp_path: Path) -> None:
        _write_settings(tmp_path, _SETTINGS_TEMPLATE, indent=2)
        diff = audit_local_config(tmp_path)
        assert _settings_items(diff) == []
        assert diff.warnings == []

    def test_settings_key_order_irrelevant(self, tmp_path: Path) -> None:
        reordered = dict(reversed(list(_SETTINGS_TEMPLATE.items())))
        reordered["attribution"] = {"pr": "", "commit": ""}
        assert list(reordered) != list(_SETTINGS_TEMPLATE)
        (tmp_path / ".claude").mkdir()
        (tmp_path / ".claude" / "settings.json").write_text(
            json.dumps(reordered, separators=(",", ":"))
        )
        diff = audit_local_config(tmp_path)
        assert _settings_items(diff) == []
        assert diff.warnings == []

    def test_settings_previous_template_now_fails(self, tmp_path: Path) -> None:
        # The bridge is gone: the previous shape is one DiffItem, no warning.
        _write_settings(tmp_path, _SETTINGS_PREVIOUS, indent=4)
        diff = audit_local_config(tmp_path)
        [item] = _settings_items(diff)
        assert item.field == "local.claude_settings"
        assert item.actual == "unexpected key: extraKnownMarketplaces"
        assert diff.warnings == []

    def test_settings_other_shape_fails(self, tmp_path: Path) -> None:
        # The current template plus the old packaged (ref-less) marketplace entry.
        other = {
            **_SETTINGS_TEMPLATE,
            "extraKnownMarketplaces": {
                "vergil-marketplace": {
                    "source": {"source": "github", "repo": "vergil-project/vergil-claude-plugin"}
                }
            },
        }
        _write_settings(tmp_path, other)
        diff = audit_local_config(tmp_path)
        [item] = _settings_items(diff)
        assert item.field == "local.claude_settings"
        assert "unexpected key: extraKnownMarketplaces" in str(item.actual)
        assert "claude_settings.json" in str(item.expected)
        assert diff.warnings == []

    def test_missing_key_named(self, tmp_path: Path) -> None:
        partial = {k: v for k, v in _SETTINGS_TEMPLATE.items() if k != "attribution"}
        _write_settings(tmp_path, partial)
        [item] = _settings_items(audit_local_config(tmp_path))
        assert item.actual == "missing key: attribution"

    def test_attribution_false_fails(self, tmp_path: Path) -> None:
        # ``attribution: false`` needs a newer Claude Code and makes older
        # versions skip the whole file, so the empty-string form is required.
        _write_settings(tmp_path, {**_SETTINGS_TEMPLATE, "attribution": False})
        [item] = _settings_items(audit_local_config(tmp_path))
        assert item.actual == "differs: attribution"

    def test_idle_compaction_missing_fails(self, tmp_path: Path) -> None:
        # Idle compaction is off fleet-wide (#3795); a repo not yet synced
        # to the template fails the audit.
        partial = {k: v for k, v in _SETTINGS_TEMPLATE.items() if k != "idleCompaction"}
        _write_settings(tmp_path, partial)
        [item] = _settings_items(audit_local_config(tmp_path))
        assert item.actual == "missing key: idleCompaction"

    def test_idle_compaction_true_fails(self, tmp_path: Path) -> None:
        _write_settings(tmp_path, {**_SETTINGS_TEMPLATE, "idleCompaction": True})
        [item] = _settings_items(audit_local_config(tmp_path))
        assert item.actual == "differs: idleCompaction"

    def test_plugin_manager_clobber_detected(self, tmp_path: Path) -> None:
        # Regression for issue #1427: Claude Code's plugin manager rewrote a
        # checked-in settings.json, emptying enabledPlugins.
        _write_settings(tmp_path, {**_SETTINGS_TEMPLATE, "enabledPlugins": {}})
        [item] = _settings_items(audit_local_config(tmp_path))
        assert item.actual == "differs: enabledPlugins"

    def test_several_differences_listed_together(self, tmp_path: Path) -> None:
        settings = {k: v for k, v in _SETTINGS_TEMPLATE.items() if k != "hooks"}
        settings["permissions"] = {"allow": []}
        settings["env"] = {}
        _write_settings(tmp_path, settings)
        [item] = _settings_items(audit_local_config(tmp_path))
        assert item.actual == "missing key: hooks; unexpected key: env; differs: permissions"


def _write_compliant_repo(root: Path) -> None:
    """Scaffold a fully compliant repo structure."""
    (root / "vergil.toml").write_text(_MINIMAL_VERGIL_TOML_VER.format(version="v2.1"))
    hooks_dir = root / ".claude" / "hooks"
    hooks_dir.mkdir(parents=True)
    (hooks_dir / "guard.sh").write_bytes(_SHIM_PATH.read_bytes())
    (hooks_dir / "guard.sh").chmod(0o755)
    (root / "CLAUDE.md").write_text(f"# CLAUDE.md\n\n{_BEGIN}\n{_TEMPLATE_TEXT}{_END}\n")
    (root / ".claude" / "settings.json").write_text(json.dumps(_SETTINGS_TEMPLATE))
    # A fully compliant repo carries the fenced managed .gitignore for its
    # declared language (python) and a wired, scheduled ops.yml (epic
    # vergil-project/.github#311, #325). The ops.yml ref is pinned to the repo's
    # declared vergil version (v2.1) so _check_workflow_refs stays clean.
    (root / ".gitignore").write_text(gitignore.render_block("python"), encoding="utf-8")
    wf = root / ".github" / "workflows"
    wf.mkdir(parents=True, exist_ok=True)
    (wf / "ops.yml").write_text(_SCHED + "\njobs:\n" + _WIRED, encoding="utf-8")
    # ...and the canonical report-only dependabot.yml for python (epic #420).
    (root / dependabot.DEPENDABOT_PATH).write_text(dependabot.render("python"), encoding="utf-8")


class TestIntegration:
    def test_empty_directory_reports_all_missing(self, tmp_path: Path) -> None:
        diff = audit_local_config(tmp_path)
        assert not diff.is_compliant()
        fields = {i.field for i in diff.items}
        assert "local.vergil_toml" in fields
        assert "local.hook_guard_shim" in fields
        assert "local.claude_md" in fields
        assert "local.claude_settings" in fields

    def test_compliant_repo(self, tmp_path: Path) -> None:
        _write_compliant_repo(tmp_path)
        diff = audit_local_config(tmp_path)
        assert diff.is_compliant(), [f"{i.field}: {i.actual}" for i in diff.items]
        assert diff.warnings == []

    def test_unswept_repo_is_not_compliant(self, tmp_path: Path) -> None:
        # With the bridge removed, a repo still carrying the legacy no-marker
        # CLAUDE.md and the previous settings shape fails, without warnings.
        _write_compliant_repo(tmp_path)
        (tmp_path / "CLAUDE.md").write_text("# CLAUDE.md\n\n" + _TEMPLATE_TEXT + "\n")
        (tmp_path / ".claude" / "settings.json").write_text(json.dumps(_SETTINGS_PREVIOUS))
        diff = audit_local_config(tmp_path)
        assert {i.field for i in diff.items} == {"local.claude_md", "local.claude_settings"}
        assert diff.warnings == []

    def test_this_repo_steering_files_pass_from_source(self) -> None:
        # vergil-tooling audits from source: its own CLAUDE.md and settings must
        # pass the checks this package ships (epic vergil-project/.github#558).
        root = Path(__file__).resolve().parents[2]
        diff = audit_local_config(root)
        steering = {
            "local.claude_md",
            "local.claude_md_length",
            "local.agents_md",
            "local.claude_settings",
        }
        assert [i for i in diff.items if i.field in steering] == []
        assert diff.warnings == []

    def test_oversized_claude_md_and_agents_md_fail(self, tmp_path: Path) -> None:
        _write_compliant_repo(tmp_path)
        _write_lines(tmp_path, repo_config.CLAUDE_MD_MAX_LINES + 1)
        (tmp_path / "AGENTS.md").write_text("# AGENTS.md\n")
        diff = audit_local_config(tmp_path)
        assert {i.field for i in diff.items} == {"local.claude_md_length", "local.agents_md"}


class TestWorkflowRefs:
    def _write_wf(self, base: Path, version: str, pin: str) -> None:
        (base / "vergil.toml").write_text(_MINIMAL_VERGIL_TOML_VER.format(version=version))
        wf = base / ".github" / "workflows"
        wf.mkdir(parents=True)
        (wf / "ci.yml").write_text(
            f"jobs:\n  a:\n    uses: vergil-project/vergil-actions/.github/workflows/ci.yml@{pin}\n"
        )

    def test_matching_pin_clean(self, tmp_path: Path) -> None:
        self._write_wf(tmp_path, "v2.0", "v2.0")
        diff = audit_local_config(tmp_path)
        assert not [i for i in diff.items if i.field == "local.workflow_ref"]

    def test_drifted_pin_flagged(self, tmp_path: Path) -> None:
        self._write_wf(tmp_path, "v2.1", "v2.0")
        diff = audit_local_config(tmp_path)
        flagged = [i for i in diff.items if i.field == "local.workflow_ref"]
        assert len(flagged) == 1
        assert "v2.1" in str(flagged[0].expected)
        assert "v2.0" in str(flagged[0].actual)

    def test_no_workflows_no_flag(self, tmp_path: Path) -> None:
        (tmp_path / "vergil.toml").write_text(_MINIMAL_VERGIL_TOML_VER.format(version="v2.0"))
        diff = audit_local_config(tmp_path)
        assert not [i for i in diff.items if i.field == "local.workflow_ref"]


def _write_gitignore(p: Path, text: str) -> None:
    p.write_text(text, encoding="utf-8")


class TestGitignorePatterns:
    def test_baseline_has_required_patterns(self) -> None:
        # The composed base + python set (and the fleet-wide managed vocabulary)
        # must carry these canonical patterns (epic vergil-project/.github#325).
        composed = gitignore.compose("python")
        vocab = gitignore.managed_vocabulary()
        for required in (".venv/", ".worktrees/", "quality-ruff.json", "docs/site/site/"):
            assert required in composed
            assert required in vocab


_VERGIL_TOML_NO_LANG = """\
[project]
repository-type = "library"
versioning-scheme = "semver"
branching-model = "library-release"
release-model = "tagged-release"

[project.co-authors]

[ci]
versions = ["3.12"]

[dependencies]
vergil = "v2.0.7"
"""


class TestCheckGitignore:
    """Fenced-only acceptance: only a correct ``base + <language>`` fence passes.

    The transitional legacy-superset arm was removed in Task 10 (epic #325) once
    the whole fleet was fenced; base + all-fragments is now the single source of
    truth for what the audit accepts.
    """

    def test_fenced_python_block_passes(self, tmp_path: Path) -> None:
        (tmp_path / "vergil.toml").write_text(_MINIMAL_VERGIL_TOML)
        _write_gitignore(tmp_path / ".gitignore", gitignore.render_block("python"))
        items: list[DiffItem] = []
        repo_config._check_gitignore(tmp_path, items)
        assert items == []

    def test_base_only_fence_on_no_language_repo_passes(self, tmp_path: Path) -> None:
        (tmp_path / "vergil.toml").write_text(_VERGIL_TOML_NO_LANG)
        _write_gitignore(tmp_path / ".gitignore", gitignore.render_block(None))
        items: list[DiffItem] = []
        repo_config._check_gitignore(tmp_path, items)
        assert items == []

    def test_neither_form_fails(self, tmp_path: Path) -> None:
        (tmp_path / "vergil.toml").write_text(_MINIMAL_VERGIL_TOML)
        _write_gitignore(tmp_path / ".gitignore", "just-some-random-line/\nanother\n")
        items: list[DiffItem] = []
        repo_config._check_gitignore(tmp_path, items)
        assert items, "expected a DiffItem when the fence is absent"
        assert {i.field for i in items} == {"local.gitignore"}

    def test_unfenced_managed_patterns_rejected(self, tmp_path: Path) -> None:
        # The core of the Task-10 tightening: an unfenced file that carries the
        # managed patterns loose (the old legacy-superset form) must now FAIL —
        # a bare, comment-free superset no longer satisfies the audit.
        (tmp_path / "vergil.toml").write_text(_MINIMAL_VERGIL_TOML)
        loose = "\n".join(sorted(gitignore.managed_vocabulary())) + "\n"
        _write_gitignore(tmp_path / ".gitignore", loose)
        items: list[DiffItem] = []
        repo_config._check_gitignore(tmp_path, items)
        assert items, "fenced-only mode must reject an unfenced managed superset"
        assert {i.field for i in items} == {"local.gitignore"}

    def test_absent_gitignore_fails(self, tmp_path: Path) -> None:
        # No .gitignore at all: the fence is missing, so the repo is non-compliant.
        (tmp_path / "vergil.toml").write_text(_MINIMAL_VERGIL_TOML)
        items: list[DiffItem] = []
        repo_config._check_gitignore(tmp_path, items)
        assert items, "an absent .gitignore has no fence and must fail"
        assert {i.field for i in items} == {"local.gitignore"}

    def test_unreadable_config_is_an_explicit_failure(self, tmp_path: Path) -> None:
        # #3451: a vergil.toml that fails to load must not resolve to base-only
        # and pass a base-only fence; the audit names the config failure instead.
        (tmp_path / "vergil.toml").write_text("not = [valid toml")
        _write_gitignore(tmp_path / ".gitignore", gitignore.render_block(None))
        items: list[DiffItem] = []
        repo_config._check_gitignore(tmp_path, items)
        assert len(items) == 1
        assert items[0].field == "local.gitignore"
        assert items[0].expected == "resolvable [project].primary-language"
        assert isinstance(items[0].actual, str)
        assert items[0].actual.startswith("cannot resolve the fence language: ")
        assert "not valid TOML" in items[0].actual

    def test_absent_config_is_base_only(self, tmp_path: Path) -> None:
        _write_gitignore(tmp_path / ".gitignore", gitignore.render_block(None))
        items: list[DiffItem] = []
        repo_config._check_gitignore(tmp_path, items)
        assert items == []


class TestGitignoreLanguage:
    def test_config_error_propagates(self, tmp_path: Path) -> None:
        (tmp_path / "vergil.toml").write_text("not = [valid toml")
        with pytest.raises(ConfigError, match="not valid TOML"):
            repo_config._gitignore_language(tmp_path)

    def test_absent_config_is_none(self, tmp_path: Path) -> None:
        assert repo_config._gitignore_language(tmp_path) is None

    def test_undeclared_language_is_none(self, tmp_path: Path) -> None:
        (tmp_path / "vergil.toml").write_text(_VERGIL_TOML_NO_LANG)
        assert repo_config._gitignore_language(tmp_path) is None


def _write_dependabot(root: Path, text: str) -> None:
    path = root / dependabot.DEPENDABOT_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class TestCheckDependabotYml:
    def test_audit_dependabot_canonical_passes(self, tmp_path: Path) -> None:
        (tmp_path / "vergil.toml").write_text(_MINIMAL_VERGIL_TOML)
        _write_dependabot(tmp_path, dependabot.render("python"))
        items: list[DiffItem] = []
        repo_config._check_dependabot_yml(tmp_path, items)
        assert items == []

    def test_audit_dependabot_absent_config_is_actions_only(self, tmp_path: Path) -> None:
        _write_dependabot(tmp_path, dependabot.render(None))
        items: list[DiffItem] = []
        repo_config._check_dependabot_yml(tmp_path, items)
        assert items == []

    def test_audit_dependabot_missing(self, tmp_path: Path) -> None:
        (tmp_path / "vergil.toml").write_text(_MINIMAL_VERGIL_TOML)
        items: list[DiffItem] = []
        repo_config._check_dependabot_yml(tmp_path, items)
        assert len(items) == 1
        assert items[0].field == "local.dependabot"
        assert items[0].expected == "canonical report-only dependabot.yml"
        assert items[0].actual == "missing .github/dependabot.yml"

    def test_audit_dependabot_noncanonical(self, tmp_path: Path) -> None:
        # The actions-only render is non-canonical for a python repo: it drops
        # the uv ecosystem.
        (tmp_path / "vergil.toml").write_text(_MINIMAL_VERGIL_TOML)
        _write_dependabot(tmp_path, dependabot.render(None))
        items: list[DiffItem] = []
        repo_config._check_dependabot_yml(tmp_path, items)
        assert len(items) == 1
        assert items[0].field == "local.dependabot"
        assert items[0].actual == "differs from the canonical render"

    def test_audit_dependabot_unreadable_config_is_an_explicit_failure(
        self, tmp_path: Path
    ) -> None:
        # #3451: a vergil.toml that fails to load must not resolve to the
        # actions-only render and pass it; the audit names the config failure.
        (tmp_path / "vergil.toml").write_text("not = [valid toml")
        _write_dependabot(tmp_path, dependabot.render(None))
        items: list[DiffItem] = []
        repo_config._check_dependabot_yml(tmp_path, items)
        assert len(items) == 1
        assert items[0].field == "local.dependabot"
        assert items[0].expected == "resolvable [project].primary-language"
        assert isinstance(items[0].actual, str)
        assert items[0].actual.startswith("cannot resolve the dependabot language: ")
        assert "not valid TOML" in items[0].actual


_WIRED = (
    "  github-config:\n"
    "    uses: vergil-project/vergil-actions/.github/workflows/ops-github-config.yml@v2.1\n"
)
_SCHED = "on:\n  schedule:\n    - cron: '7 6 * * *'\n  workflow_dispatch:\n"


def _write_ops(dir_: Path, body: str) -> None:
    wf = dir_ / ".github" / "workflows"
    wf.mkdir(parents=True, exist_ok=True)
    (wf / "ops.yml").write_text(body, encoding="utf-8")


class TestCheckRequiredWorkflows:
    def test_present_wired_scheduled_passes(self, tmp_path: Path) -> None:
        _write_ops(tmp_path, _SCHED + "\njobs:\n" + _WIRED)
        items: list[DiffItem] = []
        repo_config._check_required_workflows(tmp_path, items)
        assert items == []

    def test_absent_fails(self, tmp_path: Path) -> None:
        items: list[DiffItem] = []
        repo_config._check_required_workflows(tmp_path, items)
        assert [i.field for i in items] == ["local.ops_workflow"]
        assert items[0].actual == "missing"

    def test_present_but_not_wired_fails(self, tmp_path: Path) -> None:
        _write_ops(
            tmp_path,
            _SCHED
            + "\njobs:\n  x:\n"
            + "    uses: vergil-project/vergil-actions/.github/workflows/ci.yml@v2.1\n",
        )
        items: list[DiffItem] = []
        repo_config._check_required_workflows(tmp_path, items)
        assert all(i.field == "local.ops_workflow" for i in items)
        assert any(isinstance(i.actual, str) and "does not wire" in i.actual for i in items)

    def test_wired_but_unscheduled_fails(self, tmp_path: Path) -> None:
        _write_ops(tmp_path, "on:\n  workflow_dispatch:\n\njobs:\n" + _WIRED)
        items: list[DiffItem] = []
        repo_config._check_required_workflows(tmp_path, items)
        assert all(i.field == "local.ops_workflow" for i in items)
        assert any(isinstance(i.actual, str) and "no schedule" in i.actual for i in items)


# --- per-language managed files (epic vergil-project/.github#1174) ---------

_TS_FILES = ("tsconfig.vergil.json", "eslint.vergil.config.mjs", ".prettierrc.json")


def _write_lang_toml(root: Path, lang: str) -> None:
    (root / "vergil.toml").write_text(_MINIMAL_VERGIL_TOML.replace('"python"', f'"{lang}"'))


def _write_ts_files(root: Path) -> None:
    for entry in repo_config.LANGUAGE_MANAGED_FILES["typescript"]:
        (root / entry.repo_path).write_bytes(repo_config.read_language_master(entry))


def _language_items(root: Path) -> list[DiffItem]:
    return [i for i in audit_local_config(root).items if i.field == "local.language_files"]


class TestManagedPaths:
    """The files the audit holds to Vergil's content (#4541)."""

    def test_shared_files_then_the_language_files(self) -> None:
        shared = [
            "CLAUDE.md",
            ".claude/settings.json",
            ".claude/hooks/guard.sh",
            ".gitignore",
            ".github/dependabot.yml",
            ".github/workflows/ops.yml",
        ]
        assert list(repo_config.managed_paths(None)) == shared
        assert list(repo_config.managed_paths("python")) == shared
        assert list(repo_config.managed_paths("typescript")) == [*shared, *_TS_FILES]

    def test_every_fixer_writes_only_managed_paths(self, tmp_path: Path) -> None:
        """What the fleet sync writes in a bare TypeScript repo is all listed.

        A fixer added for a new managed file fails here until its file is in
        ``managed_paths``, and so left out of TypeScript's Prettier check.
        """
        from vergil_tooling.lib.repo_config_fixes import FIXERS

        _write_lang_toml(tmp_path, "typescript")
        # A CLAUDE.md with an empty template region, so its fixer has one to fill.
        (tmp_path / "CLAUDE.md").write_text(
            f"{repo_config.CLAUDE_MD_MARKER_BEGIN}\n{repo_config.CLAUDE_MD_MARKER_END}\n",
            encoding="utf-8",
        )
        for fixer in FIXERS:
            fixer(tmp_path)
        written = sorted(
            p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file()
        )
        listed = set(repo_config.managed_paths("typescript"))
        assert [rel for rel in written if rel != "vergil.toml" and rel not in listed] == []
        assert ".prettierrc.json" in written


class TestLanguageFiles:
    def test_typescript_table(self) -> None:
        """TypeScript manages its three base configs, each from its packaged master."""
        table = repo_config.LANGUAGE_MANAGED_FILES["typescript"]
        assert [(e.repo_path, e.master) for e in table] == [
            ("tsconfig.vergil.json", "typescript/tsconfig.base.json"),
            ("eslint.vergil.config.mjs", "typescript/eslint.config.mjs"),
            (".prettierrc.json", "typescript/prettier.config.json"),
        ]
        for entry in table:
            assert repo_config.read_language_master(entry)

    def test_typescript_repo_missing_files_is_drift(self, tmp_path: Path) -> None:
        _write_lang_toml(tmp_path, "typescript")
        items = _language_items(tmp_path)
        assert [i.actual for i in items] == [f"{name}: missing" for name in _TS_FILES]
        drift = repo_config.language_files_drift(tmp_path)
        assert drift is not None
        assert drift.fixes is not None
        assert [(f.path, f.mode) for f in drift.fixes] == [(name, 0o644) for name in _TS_FILES]

    def test_edited_managed_file_is_drift(self, tmp_path: Path) -> None:
        _write_lang_toml(tmp_path, "typescript")
        _write_ts_files(tmp_path)
        (tmp_path / ".prettierrc.json").write_text('{"semi": false}\n')
        [item] = _language_items(tmp_path)
        assert item.actual == ".prettierrc.json: differs from the master (stale or locally edited)"
        assert item.expected == (
            ".prettierrc.json: matches the master (configs/typescript/prettier.config.json)"
        )

    def test_crlf_copy_is_drift(self, tmp_path: Path) -> None:
        """The comparison is on bytes, so a copy with other line ends is drift."""
        _write_lang_toml(tmp_path, "typescript")
        _write_ts_files(tmp_path)
        path = tmp_path / "tsconfig.vergil.json"
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
        assert [str(i.actual).split(":")[0] for i in _language_items(tmp_path)] == [
            "tsconfig.vergil.json"
        ]

    def test_matching_files_no_drift(self, tmp_path: Path) -> None:
        _write_lang_toml(tmp_path, "typescript")
        _write_ts_files(tmp_path)
        assert _language_items(tmp_path) == []
        assert repo_config.language_files_drift(tmp_path) is None

    @pytest.mark.parametrize("lang", ["python", "rust", "go", "cpp", "shell"])
    def test_non_typescript_repo_gets_none(self, tmp_path: Path, lang: str) -> None:
        _write_lang_toml(tmp_path, lang)
        assert repo_config.language_files_drift(tmp_path) is None

    def test_no_vergil_toml_gets_none(self, tmp_path: Path) -> None:
        """With no vergil.toml there is no language; the vergil.toml check reports it."""
        assert repo_config.language_files_drift(tmp_path) is None

    def test_unloadable_vergil_toml_is_drift_with_no_fix(self, tmp_path: Path) -> None:
        (tmp_path / "vergil.toml").write_text("[project]\n")
        drift = repo_config.language_files_drift(tmp_path)
        assert drift is not None
        assert drift.fixes is None
        [item] = drift.items
        assert item.field == "local.language_files"
        assert str(item.actual).startswith("cannot resolve the managed-file language: ")

    def test_language_managed_files_lookup(self) -> None:
        assert repo_config.language_managed_files(None) == ()
        assert repo_config.language_managed_files("python") == ()
        assert (
            repo_config.language_managed_files("typescript")
            == (repo_config.LANGUAGE_MANAGED_FILES["typescript"])
        )


def _marked(body: str) -> str:
    """CLAUDE.md text whose template region holds ``body``."""
    return f"{_BEGIN}\n{body}{_END}\n"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        [
            "git",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            *args,
        ],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )


class TestEngineeringPrinciples:
    def test_engineering_principles_from_template(self) -> None:
        text = repo_config.engineering_principles(_marked(_TEMPLATE_TEXT))
        body = _TEMPLATE_TEXT.split("\n## Engineering principles\n", 1)[1]
        assert text == "## Engineering principles\n" + body.split("\n## ", 1)[0].rstrip("\n") + "\n"
        assert text.startswith("## Engineering principles\n")
        assert "## paad" not in text

    def test_engineering_principles_outside_region_ignored(self) -> None:
        content = _marked("## Memory\n\nx\n") + "\n## Engineering principles\n- rule\n"
        with pytest.raises(repo_config.EngineeringPrinciplesError, match="no .*section"):
            repo_config.engineering_principles(content)

    def test_engineering_principles_missing_section(self) -> None:
        with pytest.raises(repo_config.EngineeringPrinciplesError, match="no .*section"):
            repo_config.engineering_principles(_marked("## Memory\n\nx\n"))

    def test_engineering_principles_duplicated_section(self) -> None:
        body = "## Engineering principles\n- one\n\n## Engineering principles\n- two\n"
        with pytest.raises(repo_config.EngineeringPrinciplesError, match="more than one"):
            repo_config.engineering_principles(_marked(body))

    def test_engineering_principles_ends_at_next_level_two_heading(self) -> None:
        body = "## Engineering principles\n- a\n\n### Detail\n- b\n\n## Next\n- c\n"
        text = repo_config.engineering_principles(_marked(body))
        assert text == "## Engineering principles\n- a\n\n### Detail\n- b\n"

    def test_engineering_principles_empty_section_raises(self) -> None:
        body = "## Engineering principles\n\n## Next\n- c\n"
        with pytest.raises(repo_config.EngineeringPrinciplesError, match="has no text"):
            repo_config.engineering_principles(_marked(body))

    def test_engineering_principles_without_region_raises(self) -> None:
        with pytest.raises(ClaudeMdMarkerError, match="no template markers"):
            repo_config.engineering_principles("## Engineering principles\n- a\n")

    def test_engineering_principles_broken_region_raises(self) -> None:
        content = f"{_BEGIN}\n## Engineering principles\n- a\n"
        with pytest.raises(ClaudeMdMarkerError, match="begin marker without end marker"):
            repo_config.engineering_principles(content)

    def test_engineering_principles_at_reads_base_not_worktree(self, tmp_path: Path) -> None:
        _git(tmp_path, "init", "-q", "-b", "develop")
        (tmp_path / "CLAUDE.md").write_text(_marked("## Engineering principles\n- base rule\n"))
        _git(tmp_path, "add", "CLAUDE.md")
        _git(tmp_path, "commit", "-q", "-m", "base")
        (tmp_path / "CLAUDE.md").write_text(_marked("## Engineering principles\n- worktree rule\n"))
        text = repo_config.engineering_principles_at(tmp_path, "HEAD")
        assert "base rule" in text
        assert "worktree rule" not in text

    def test_engineering_principles_at_missing_file_raises(self, tmp_path: Path) -> None:
        _git(tmp_path, "init", "-q", "-b", "develop")
        (tmp_path / "README.md").write_text("# r\n")
        _git(tmp_path, "add", "README.md")
        _git(tmp_path, "commit", "-q", "-m", "base")
        with pytest.raises(subprocess.CalledProcessError):
            repo_config.engineering_principles_at(tmp_path, "HEAD")

    def test_engineering_principles_at_unknown_rev_raises(self, tmp_path: Path) -> None:
        _git(tmp_path, "init", "-q", "-b", "develop")
        with pytest.raises(subprocess.CalledProcessError):
            repo_config.engineering_principles_at(tmp_path, "no-such-rev")

    def test_engineering_principles_at_option_like_rev_raises(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="not a git revision"):
            repo_config.engineering_principles_at(tmp_path, "--output=x")
