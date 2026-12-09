"""Tests for the composable .gitignore fragment library.

The ground-truth check is the lossless-split invariant: the union of the base
fragment and every language fragment must equal the current monolithic
baseline's pattern set — no orphaned baseline lines, no invented fragment lines
(epic vergil-project/.github#325, spec §5).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from vergil_tooling.lib import gitignore
from vergil_tooling.lib.languages import (
    CARGO_CHECK_REPORT,
    CLIPPY_REPORT,
    COVERAGE_REPORT,
    JUNIT_REPORT,
    TYPESCRIPT_REPORT_FILES,
)

if TYPE_CHECKING:
    import pytest


#: The managed pattern set, frozen verbatim as the lossless-split regression
#: guard. It began as the 62 pattern lines of the pre-Task-10 monolith
#: (``src/vergil_tooling/data/gitignore.baseline``), captured before that file
#: was deleted (epic vergil-project/.github#325, Task 10). Epic #342 Task 4
#: (#3034) then removed the 18 dead Conan generator/CMakeDeps globs from the cpp
#: fragment — with #2912 landed, Conan writes them under the already-ignored
#: ``build/`` — so this frozen set drops them too, an *intentional, diffed* edit
#: (the guard exists to catch *silent* drift, not a reviewed removal). Task 4's
#: sweep over-pruned by one: ``CMakeUserPresets.json`` is written to the *source
#: root* even with ``--output-folder=build`` (by-design Conan 2 ``CMakeToolchain``
#: behavior — the user-presets pointer stub always lands beside the conanfile), so
#: #3044 re-ignored it, restoring it to the cpp fragment and to this set (the
#: sibling ``CMakePresets.json`` genuinely lives under ``build/`` and stays
#: pruned). #3377 then dropped the two patterns of a retired language's fragment
#: together with that fragment. #3666 added ``paad/security/`` to base so paad's
#: never-committed security reports stay ignored in every managed repo, and epic
#: vergil-project/.github#568 added ``paad/code-reviews/`` after it so the
#: report files of any paad review run never show in a worktree. Epic
#: vergil-project/.github#1091 then filled the empty rust fragment with
#: ``target/``, Cargo's build directory, a deliberate addition, and #4394 added
#: ``cargo-deny.json``, the rust audit gate's report, beside it. #4473 added
#: ``quality-clippy.json`` and ``quality-cargo-check.json``, the rust lint and
#: typecheck gates' reports. Epic vergil-project/.github#1174 added
#: coverage/, npm-audit.json, quality-eslint.json and
#: quality-tsc.txt, the typescript test, audit, lint and typecheck gates'
#: reports, to the typescript fragment. The
#: lossless-split invariant below proves ``base ∪ all-fragments`` still
#: reconstitutes exactly this set, so a future fragment edit that silently drops
#: or invents a pattern fails CI. This is the regression guard the monolith used
#: to be.
_LEGACY_GITIGNORE_PATTERNS: tuple[str, ...] = (
    "*.swp",
    "*.swo",
    "*~",
    "*.bak",
    ".idea/",
    ".vscode/",
    ".DS_Store",
    "Thumbs.db",
    ".env",
    ".env.*",
    "*.log",
    ".venv/",
    ".worktrees/",
    ".vergil/",
    ".superpowers/",
    "paad/security/",
    "paad/code-reviews/",
    ".claude/scheduled_tasks.lock",
    ".claude/settings.local.json",
    "build/",
    "build-sanitize/",
    "dist/",
    "*.egg-info/",
    "__pycache__/",
    "*.pyc",
    ".pytest_cache/",
    ".ruff_cache/",
    ".coverage",
    ".coverage.*",
    "coverage.xml",
    "junit.xml",
    "pip-audit.json",
    "licenses.json",
    "quality-ruff.json",
    "docs/site/site/",
    "docs/site/docs/changelog.md",
    "docs/site/docs/releases/",
    "docs/site/docs/repositories.md",
    "docs/site/overrides.staged/",
    "mkdocs.staged.yml",
    "node_modules/",
    "*.tsbuildinfo",
    "coverage/",
    "npm-audit.json",
    "quality-eslint.json",
    "quality-tsc.txt",
    "*.test",
    "*.out",
    "*.o",
    "*.obj",
    "*.a",
    "*.so",
    "CMakeUserPresets.json",
    "target/",
    "cargo-deny.json",
    "quality-clippy.json",
    "quality-cargo-check.json",
)


def _legacy_commented_monolith(extra: list[str] | None = None) -> str:
    """Reconstruct the pre-Task-10 fully-commented monolith from frozen data.

    The monolith file was deleted in Task 10; sync's scaffolding-stripping
    behavior (issue #2939) is still exercised by feeding an equivalent blob —
    every managed comment plus every managed pattern — optionally with genuine
    ``extra`` repo-local lines appended.
    """
    comments = sorted(gitignore._MANAGED_COMMENTS)
    patterns = sorted(gitignore.managed_vocabulary())
    return "\n".join([*comments, *patterns, *(extra or [])]) + "\n"


def test_split_is_lossless_against_baseline() -> None:
    """base ∪ all fragments == the frozen managed pattern set, exactly."""
    fragments = set(gitignore.load_base())
    for lang in gitignore.FRAGMENT_LANGS:
        fragments.update(gitignore.load_fragment(lang))
    assert fragments == set(_LEGACY_GITIGNORE_PATTERNS)


def test_fragment_langs_are_expected() -> None:
    assert gitignore.FRAGMENT_LANGS == (
        "python",
        "cpp",
        "go",
        "rust",
        "typescript",
    )


def test_load_base_is_nonempty_and_stripped() -> None:
    base = gitignore.load_base()
    assert base
    assert all(line == line.rstrip() for line in base)
    assert all(line.strip() for line in base)


def test_compose_per_language_length_is_base_plus_fragment() -> None:
    """Composed length equals base + fragment for every language (no dupes)."""
    base_len = len(gitignore.load_base())
    for lang in gitignore.FRAGMENT_LANGS:
        fragment = gitignore.load_fragment(lang)
        composed = gitignore.compose(lang)
        assert len(composed) == base_len + len(fragment)


def test_compose_python_contains_base_and_python_lines() -> None:
    composed = gitignore.compose("python")
    assert "__pycache__/" in composed
    assert "build/" in composed  # a base line


#: The Conan generator + CMakeDeps output patterns removed from the cpp fragment
#: (#3034, epic #342 Task 4). With #2912 landed, Conan writes all of these under
#: ``build/`` (already ignored via the base fragment), so the source-root globs
#: are dead. Frozen here so the removal is asserted by shape, not by absence of a
#: single sentinel. ``CMakeUserPresets.json`` was in this set until #3044 found it
#: leaks to the source root even with ``--output-folder=build`` (see the
#: ``_LEGACY_GITIGNORE_PATTERNS`` note); it is now *kept*, not dropped, so it is
#: absent here.
_DROPPED_CONAN_PATTERNS: tuple[str, ...] = (
    "CMakePresets.json",
    "cmakedeps_macros.cmake",
    "conan_toolchain.cmake",
    "conandeps_legacy.cmake",
    "conanbuild*.sh",
    "conanrun*.sh",
    "conanbuildenv-*.sh",
    "conanrunenv-*.sh",
    "deactivate_conanbuild*.sh",
    "deactivate_conanrun*.sh",
    "Find*.cmake",
    "*Config.cmake",
    "*ConfigVersion.cmake",
    "*Targets.cmake",
    "*-Target-*.cmake",
    "*-data.cmake",
    "module-*.cmake",
)


def test_baseline_drops_conan_generator_blocks() -> None:
    """The cpp compose no longer carries the dead Conan generator/CMakeDeps globs.

    Adapted from the epic-#342 Task-4 plan test (which named the pre-#325
    monolith API ``repo_config._load_gitignore_baseline()``) onto the live
    fragment model: ``gitignore.compose("cpp")`` is the current base ∪ cpp set.
    """
    patterns = gitignore.compose("cpp")
    for gone in ("conan_toolchain.cmake", "Find*.cmake", "module-*.cmake", "CMakePresets.json"):
        assert gone not in patterns
    assert "build/" in patterns  # still ignored (base fragment)
    for kept in ("build-sanitize/", "*.o", "*.obj", "*.a", "*.so"):
        assert kept in patterns  # compiled-artifact patterns stay


def test_compose_cpp_drops_conan_generator_patterns() -> None:
    """No dropped Conan pattern survives in the composed cpp set (#3034)."""
    composed = gitignore.compose("cpp")
    for pattern in _DROPPED_CONAN_PATTERNS:
        assert pattern not in composed


def test_compose_cpp_keeps_cmake_user_presets() -> None:
    """``CMakeUserPresets.json`` stays ignored — it leaks to the source root (#3044).

    Task 4 (#3034) over-pruned this file: Conan 2's ``CMakeToolchain`` always
    writes the *user* presets pointer stub beside the conanfile (the source
    root), regardless of ``--output-folder=build``, so a real ``conan install``
    leaves it untracked at the root. Both the composed cpp set and the fleet
    vocabulary must keep ignoring it (sibling ``CMakePresets.json`` genuinely
    lives under ``build/`` and stays pruned).
    """
    assert "CMakeUserPresets.json" in gitignore.compose("cpp")
    assert "CMakeUserPresets.json" in gitignore.managed_vocabulary()


def test_compose_none_is_base_only() -> None:
    assert gitignore.compose(None) == gitignore.load_base()


def test_base_ignores_paad_security() -> None:
    """paad's security reports must never be committed (#3666)."""
    assert "paad/security/" in gitignore.load_base()


def test_compose_every_language_ignores_paad_security() -> None:
    """Every composed fence, base-only included, ignores ``paad/security/``."""
    for lang in (*gitignore.FRAGMENT_LANGS, None):
        assert "paad/security/" in gitignore.compose(lang)


def test_base_ignores_paad_code_reviews() -> None:
    """paad's code-review reports must never be committed (epic .github#568)."""
    assert "paad/code-reviews/" in gitignore.load_base()


def test_compose_every_language_ignores_paad_code_reviews() -> None:
    """Every composed fence, base-only included, ignores ``paad/code-reviews/``."""
    for lang in (*gitignore.FRAGMENT_LANGS, None):
        assert "paad/code-reviews/" in gitignore.compose(lang)


def test_base_ignores_docs_staging_outputs() -> None:
    """Staging writes these two paths, so they must be ignored in every repo."""
    base = gitignore.load_base()
    assert "docs/site/docs/repositories.md" in base
    assert "docs/site/overrides.staged/" in base


def test_rendered_block_ignores_docs_staging_outputs() -> None:
    """The rendered managed block lists both docs staging outputs."""
    lines = gitignore.render_block("python").splitlines()
    assert "docs/site/docs/repositories.md" in lines
    assert "docs/site/overrides.staged/" in lines


def test_compose_unknown_language_is_base_only() -> None:
    assert gitignore.compose("shell") == gitignore.load_base()


def test_rust_fragment_ignores_cargo_target_and_audit_report() -> None:
    assert gitignore.load_fragment("rust") == [
        "target/",
        "cargo-deny.json",
        "quality-clippy.json",
        "quality-cargo-check.json",
    ]


def test_rust_gitignore_lists_quality_reports() -> None:
    """The rust lint and typecheck reports are ignored, by their contract names."""
    fragment = gitignore.load_fragment("rust")
    assert CLIPPY_REPORT in fragment
    assert CARGO_CHECK_REPORT in fragment


def test_typescript_fragment_ignores_reports() -> None:
    """Every TypeScript gate report is ignored, with Vitest's report directory.

    ``base`` already ignores ``coverage.xml`` and ``junit.xml``; the fragment
    adds the rest, so Prettier (which reads ``.gitignore``) never lints a
    previous run's reports and they are never committed (spec §6.6).
    """
    fragment = gitignore.load_fragment("typescript")
    assert fragment == [
        "*.tsbuildinfo",
        "coverage/",
        "npm-audit.json",
        "quality-eslint.json",
        "quality-tsc.txt",
    ]
    composed = gitignore.compose("typescript")
    for report in TYPESCRIPT_REPORT_FILES:
        # vrg-validate's transcripts are ``*.log``, which ``base`` ignores.
        assert report in composed or (report.endswith(".log") and "*.log" in composed), report
    assert COVERAGE_REPORT in gitignore.load_base()
    assert JUNIT_REPORT in gitignore.load_base()


def test_load_fragment_unknown_is_empty() -> None:
    assert gitignore.load_fragment("shell") == []
    assert gitignore.load_fragment(None) == []
    assert gitignore.load_fragment("") == []


def test_compose_order_is_base_then_fragment_no_dupes() -> None:
    base = gitignore.load_base()
    fragment = gitignore.load_fragment("python")
    composed = gitignore.compose("python")
    assert composed[: len(base)] == base
    assert composed[len(base) :] == fragment
    assert len(composed) == len(set(composed))


def test_compose_dedupes_overlap_between_base_and_fragment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A pattern shared by base and a fragment appears once, in base order."""
    monkeypatch.setattr(gitignore, "load_base", lambda: ["a", "b"])
    monkeypatch.setattr(gitignore, "load_fragment", lambda _lang: ["b", "c"])
    assert gitignore.compose("python") == ["a", "b", "c"]


def test_managed_vocabulary_contains_known_lines() -> None:
    vocab = gitignore.managed_vocabulary()
    assert "*.o" in vocab  # cpp (compiled-artifact pattern; the Conan globs left in #3034)
    assert ".ruff_cache/" in vocab  # python
    assert ".mypy_cache/" not in vocab  # mypy is gone from the python gate
    assert "build/" in vocab  # base


def test_managed_vocabulary_excludes_dropped_conan_patterns() -> None:
    """The dead Conan globs left the fleet vocabulary entirely (#3034)."""
    vocab = gitignore.managed_vocabulary()
    for pattern in _DROPPED_CONAN_PATTERNS:
        assert pattern not in vocab


def test_managed_vocabulary_equals_baseline_set() -> None:
    assert gitignore.managed_vocabulary() == set(_LEGACY_GITIGNORE_PATTERNS)


# --- Managed-block render/parse/check (Task 2) ------------------------------


def test_render_block_python_shape() -> None:
    block = gitignore.render_block("python")
    lines = block.splitlines()
    assert lines[0].startswith(gitignore.MANAGED_BEGIN_PREFIX)
    assert "base + python" in lines[0]
    assert lines[-1] == gitignore.MANAGED_END
    assert block.endswith("\n")
    assert "build/" in lines  # a base line
    assert "__pycache__/" in lines  # a python line


def test_render_block_none_is_base_descriptor() -> None:
    block = gitignore.render_block(None)
    lines = block.splitlines()
    descriptor_line = lines[0]
    assert descriptor_line.startswith(gitignore.MANAGED_BEGIN_PREFIX)
    assert "+" not in descriptor_line
    assert lines[-1] == gitignore.MANAGED_END
    assert "build/" in lines  # base line present
    assert "__pycache__/" not in lines  # no python fragment lines


def test_render_block_rust_includes_target() -> None:
    """The rust block names its fragment and ignores Cargo's ``target/``."""
    lines = gitignore.render_block("rust").splitlines()
    assert "base + rust" in lines[0]
    assert "target/" in lines
    assert "build/" in lines  # a base line


def test_parse_round_trips_repo_local_around_fence() -> None:
    fence_block = gitignore.render_block("python")
    text = "repo-local-1\n" + fence_block + "repo-local-2\n"
    repo_local, fence = gitignore.parse(text)
    assert repo_local == ["repo-local-1", "repo-local-2"]
    assert fence is not None
    assert fence.rstrip("\n") == fence_block.rstrip("\n")


def test_parse_no_fence_returns_all_lines_and_none() -> None:
    text = "alpha\nbeta\n"
    repo_local, fence = gitignore.parse(text)
    assert repo_local == ["alpha", "beta"]
    assert fence is None


def test_parse_malformed_begin_without_end_is_treated_as_no_fence() -> None:
    text = "alpha\n" + gitignore.MANAGED_BEGIN_PREFIX + " base (x) >>>\nbeta\n"
    repo_local, fence = gitignore.parse(text)
    assert fence is None
    assert repo_local == text.splitlines()


def test_check_compliant_for_rendered_python_block() -> None:
    result = gitignore.check(gitignore.render_block("python"), "python")
    assert result.compliant is True
    assert result.reasons == []


def test_check_compliant_for_base_only_block() -> None:
    result = gitignore.check(gitignore.render_block(None), None)
    assert result.compliant is True
    assert result.reasons == []


def test_check_flags_missing_fence() -> None:
    result = gitignore.check("just-a-local-line\n", "python")
    assert result.compliant is False
    assert any("fence" in reason.lower() for reason in result.reasons)


def test_check_flags_mangled_fence_body() -> None:
    block = gitignore.render_block("python")
    mangled = block.replace("__pycache__/", "__pycache__/EDITED")
    result = gitignore.check(mangled, "python")
    assert result.compliant is False
    assert any("match" in reason.lower() for reason in result.reasons)


def test_check_flags_stray_managed_line_outside_fence() -> None:
    block = gitignore.render_block("python")
    text = "my-local-thing/\n*.pyc\n" + block
    result = gitignore.check(text, "python")
    assert result.compliant is False
    assert any("outside" in reason.lower() for reason in result.reasons)


def test_check_allows_foreign_language_pattern_outside_base_only_fence() -> None:
    """A base-only repo may keep a foreign-language managed pattern repo-local.

    ``__pycache__/`` belongs to the Python fragment, not this base-only repo's
    own composed fence, so it is legitimately repo-local and must not be flagged
    as stray (issue #2966: vergil-containers' Python build tooling needs it).
    """
    block = gitignore.render_block(None)
    text = block + "\n# python build tooling writes bytecode here\n__pycache__/\n"
    result = gitignore.check(text, None)
    assert result.compliant is True
    assert result.reasons == []


# --- sync() bootstrap/update (Task 3) ---------------------------------------


def test_sync_bootstrap_filters_loose_and_foreign_lines() -> None:
    """A loose python repo whose .gitignore also carries cpp (foreign) lines.

    Bootstrap fences base+python, drops every managed line (python's own and the
    foreign cpp lines) from the repo-local section, preserves the genuine
    repo-local line, and reports the managed lines it removed.
    """
    base = gitignore.load_base()
    python = gitignore.load_fragment("python")
    cpp = gitignore.load_fragment("cpp")
    text = "\n".join(base + python + cpp + ["secrets.json"]) + "\n"

    result = gitignore.sync(text, "python")

    assert result.changed is True
    repo_local, fence = gitignore.parse(result.text)
    assert fence == gitignore.render_block("python")
    assert "secrets.json" in repo_local
    # Every cpp (foreign-language) line was dropped and reported as removed.
    for line in cpp:
        assert line in result.removed
    # The genuine repo-local line survives outside the fence.
    assert "secrets.json" not in gitignore.managed_vocabulary()


def test_sync_bootstrap_base_only_for_github_style_file() -> None:
    """A `.github`-style file (lang None) holding the full monolith.

    Bootstrap writes a base-only fence and reports every language-fragment line
    as removed; nothing repo-local remains.
    """
    monolith = "\n".join(sorted(gitignore.managed_vocabulary())) + "\n"

    result = gitignore.sync(monolith, None)

    assert result.changed is True
    repo_local, fence = gitignore.parse(result.text)
    assert fence == gitignore.render_block(None)
    assert fence is not None
    assert "+" not in fence.splitlines()[0]  # base-only descriptor
    assert repo_local == []
    for lang in gitignore.FRAGMENT_LANGS:
        for line in gitignore.load_fragment(lang):
            assert line in result.removed


def test_sync_is_idempotent() -> None:
    """A second sync is a no-op: no change, identical text, nothing removed."""
    base = gitignore.load_base()
    python = gitignore.load_fragment("python")
    cpp = gitignore.load_fragment("cpp")
    text = "\n".join(base + python + cpp + ["secrets.json"]) + "\n"

    first = gitignore.sync(text, "python")
    second = gitignore.sync(first.text, "python")

    assert second.changed is False
    assert second.text == first.text
    assert second.removed == []


def test_sync_update_rewrites_stale_fence_body() -> None:
    """An already-fenced file with a hand-added stale line inside the fence.

    Update rewrites the fence to the canonical rendered block (dropping the
    stale line) and leaves the repo-local section untouched.
    """
    block = gitignore.render_block("python")
    stale = block.replace(gitignore.MANAGED_END, "STALE_LINE\n" + gitignore.MANAGED_END)
    text = stale + "\nkeep-me/\n"

    result = gitignore.sync(text, "python")

    assert result.changed is True
    assert "STALE_LINE" not in result.text
    assert result.removed == []
    repo_local, fence = gitignore.parse(result.text)
    assert fence == gitignore.render_block("python")
    assert "keep-me/" in repo_local


def test_sync_rust_adds_target_keeps_repo_lines() -> None:
    """A rust repo's old base-only fence gains ``target/``; its own lines stay.

    Before epic vergil-project/.github#1091 the rust fragment was empty, so a
    rust repo carries a base-only fence. Syncing it rewrites the fence to add
    ``target/`` and leaves the repo-local ``scratch/`` line untouched.
    """
    text = gitignore.render_block(None) + "\nscratch/\n"

    result = gitignore.sync(text, "rust")

    assert result.changed is True
    assert result.removed == []
    repo_local, fence = gitignore.parse(result.text)
    assert fence == gitignore.render_block("rust")
    assert fence is not None
    assert "target/" in fence.splitlines()
    assert repo_local == ["", "scratch/"]


def test_sync_update_preserves_repo_local_ordering() -> None:
    """Update keeps the repo-local lines in their original order."""
    block = gitignore.render_block("python")
    text = block + "\nzeta/\nalpha/\nmiddle/\n"

    result = gitignore.sync(text, "python")

    assert result.changed is False  # already canonical
    repo_local, _fence = gitignore.parse(result.text)
    assert [line for line in repo_local if line] == ["zeta/", "alpha/", "middle/"]


# --- sync() bootstrap: stale baseline comment scaffolding (issue #2939) ------


def test_managed_comments_includes_322_append_header() -> None:
    """The #322 sweep append header is a managed comment too."""
    header = (
        "# --- Vergil baseline sync (vergil-project/.github#322): "
        "lines added to match gitignore.baseline ---"
    )
    assert header in gitignore._MANAGED_COMMENTS


def test_sync_bootstrap_strips_full_commented_baseline_scaffolding() -> None:
    """A docs-style file = the FULL commented monolith baseline, no repo-local.

    Bootstrap (lang None) must land JUST the base fence: every baseline comment
    and pattern is dropped, with no orphaned section headers and no
    'single source of truth' preamble surviving below the fence.
    """
    monolith = _legacy_commented_monolith()

    result = gitignore.sync(monolith, None)

    assert result.changed is True
    assert result.text == gitignore.render_block(None)
    repo_local, fence = gitignore.parse(result.text)
    assert fence == gitignore.render_block(None)
    # Nothing repo-local survives — no orphaned comments, no preamble.
    assert repo_local == []
    for comment in gitignore._MANAGED_COMMENTS:
        assert comment not in result.text
    assert "single source of truth" not in result.text


def test_sync_bootstrap_keeps_genuine_repo_local_comment_and_pattern() -> None:
    """A genuine repo-local comment + pattern mixed into the commented baseline.

    The genuine comment and pattern survive outside the fence; the baseline
    comment scaffolding and patterns do not.
    """
    text = _legacy_commented_monolith(["# my project data", "data/big.bin"])

    result = gitignore.sync(text, None)

    assert result.changed is True
    repo_local, fence = gitignore.parse(result.text)
    assert fence == gitignore.render_block(None)
    assert "# my project data" in repo_local
    assert "data/big.bin" in repo_local
    # Baseline scaffolding is gone.
    assert "# Editors" not in repo_local
    assert "single source of truth" not in result.text


def test_sync_bootstrap_normalizes_blank_lines() -> None:
    """Runs of blank lines around dropped content collapse and trim.

    The surviving repo-local section has no leading, trailing, or consecutive
    blank lines.
    """
    text = "\n\n# Editors\n*.swp\n\n\n\n# keep-a\n\n\nkeep-b/\n\n\n"

    result = gitignore.sync(text, None)

    repo_local, _fence = gitignore.parse(result.text)
    # Drop the single blank separator the assembler inserts after the fence.
    body = repo_local[1:] if repo_local and repo_local[0] == "" else repo_local
    # Interior blank run collapses to a single blank; no leading/trailing blanks.
    assert body == ["# keep-a", "", "keep-b/"]
    assert body[0].strip()
    assert body[-1].strip()
    assert "\n\n\n" not in result.text


def test_sync_bootstrap_strips_322_append_header() -> None:
    """The #322 sweep append header is dropped on bootstrap."""
    header = (
        "# --- Vergil baseline sync (vergil-project/.github#322): "
        "lines added to match gitignore.baseline ---"
    )
    text = "keep-me/\n" + header + "\nbuild/\n"

    result = gitignore.sync(text, None)

    repo_local, _fence = gitignore.parse(result.text)
    assert header not in result.text
    assert "keep-me/" in repo_local


def test_sync_bootstrap_comment_strip_is_idempotent() -> None:
    """A second sync on a scaffolding-stripped bootstrap is a no-op."""
    text = _legacy_commented_monolith(["# my project data", "data/big.bin"])

    first = gitignore.sync(text, None)
    second = gitignore.sync(first.text, None)

    assert second.changed is False
    assert second.text == first.text
    assert second.removed == []


# --- check() and sync() agree (issue #3568) ---------------------------------


def _check_write_cases() -> list[tuple[str, str | None, str]]:
    """Inputs on which ``check`` and ``sync`` must reach the same verdict."""
    block = gitignore.render_block("python")
    base = gitignore.render_block(None)
    own = gitignore.compose("python")[0]
    return [
        ("canonical", "python", block),
        ("canonical with repo-local", "python", block + "\n# mine\nkeep-me/\n"),
        ("empty file", "python", ""),
        ("no fence", "python", "keep-me/\n"),
        ("stale fence body", "python", block.replace("__pycache__/", "__pycache__/EDITED")),
        ("own pattern repeated after fence", "python", block + "\n" + own + "\n"),
        ("own pattern repeated before fence", "python", own + "\n" + block),
        ("own pattern with trailing space", "python", block + own + "   \n"),
        ("fence not first", "python", "keep-me/\n" + block),
        ("missing trailing newline", "python", block.rstrip("\n")),
        ("repo-local missing trailing newline", "python", block + "keep-me/"),
        ("crlf line endings", "python", block.replace("\n", "\r\n")),
        ("foreign pattern beside base-only fence", None, base + "__pycache__/\n"),
    ]


def test_check_agrees_with_sync_and_write_then_check_passes() -> None:
    """``check`` drifts exactly when ``sync`` would change the file (#3568).

    And the file ``sync`` writes always passes ``check``, so ``--write`` then
    ``--check`` is clean for every input.
    """
    for name, lang, text in _check_write_cases():
        result = gitignore.sync(text, lang)
        compliance = gitignore.check(text, lang)
        assert compliance.compliant is (not result.changed), name
        assert bool(compliance.reasons) is result.changed, name
        after = gitignore.check(result.text, lang)
        assert after.compliant is True, (name, after.reasons)
        assert gitignore.sync(result.text, lang).changed is False, name


def test_sync_update_removes_own_pattern_repeated_outside_fence() -> None:
    """The fence is the single source of truth: an exact repeat outside it goes.

    Each repeated line is reported in ``removed``; genuine repo-local lines and
    their order survive, and the fence moves to the top.
    """
    block = gitignore.render_block("python")
    own = gitignore.compose("python")[0]
    text = "early/\n" + own + "\n" + block + "\nlate/\n" + own + "  \n"

    result = gitignore.sync(text, "python")

    assert result.changed is True
    assert result.removed == [own, own + "  "]
    assert result.text == block + "early/\n\nlate/\n"


def test_sync_update_keeps_foreign_pattern_outside_fence() -> None:
    """A foreign-language managed pattern stays repo-local on update (#2966)."""
    text = gitignore.render_block(None) + "\n__pycache__/\n"

    result = gitignore.sync(text, None)

    assert result.changed is False
    assert result.removed == []


def test_check_reports_fence_not_first() -> None:
    result = gitignore.check("keep-me/\n" + gitignore.render_block("python"), "python")
    assert result.compliant is False
    assert any("first" in reason for reason in result.reasons)


def test_check_reports_missing_trailing_newline() -> None:
    result = gitignore.check(gitignore.render_block("python") + "keep-me/", "python")
    assert result.compliant is False
    assert any("trailing newline" in reason for reason in result.reasons)


def test_check_reports_other_layout_drift() -> None:
    """Drift with no more specific reason (CRLF line endings) still gets one."""
    text = gitignore.render_block("python").replace("\n", "\r\n")
    result = gitignore.check(text, "python")
    assert result.compliant is False
    assert any("canonical" in reason for reason in result.reasons)
