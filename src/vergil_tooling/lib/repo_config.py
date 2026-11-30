"""Local repository configuration audit checks.

Checks files on disk — vergil.toml, CLAUDE.md, .claude/settings.json,
.claude/hooks/guard.sh, .gitignore, .github/dependabot.yml, the
per-language managed files and .github/workflows/ops.yml — without making any API calls.

A managed file that ``vrg-github-repo-config update`` can fix has one
``<name>_drift`` function here, which both its ``_check_*`` and its fixer in
:mod:`vergil_tooling.lib.repo_config_fixes` call. It returns the
:class:`ManagedFileDrift` (the audit items and the writes that remove them), or
``None`` when the file is correct, so the check and the fixer share one
definition of the correct file and cannot disagree (epic
vergil-project/.github#1064, Task 3a).
"""

from __future__ import annotations

import importlib.resources
import json
import stat
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from vergil_tooling.lib import dependabot, git, gitignore
from vergil_tooling.lib.config import ConfigError, declared_primary_language, read_config
from vergil_tooling.lib.github_config import ConfigDiff, DiffItem
from vergil_tooling.lib.update_deps.context import UpdateDepsError
from vergil_tooling.lib.vergil_refs import (
    is_pin_version,
    iter_workflow_refs,
    read_source_version,
    rewrite_workflow_refs,
)

if TYPE_CHECKING:
    from pathlib import Path


#: Packaged template files.
CLAUDE_MD_TEMPLATE = "claude_md_consumer.md"
SETTINGS_TEMPLATE = "claude_settings.json"
HOOK_GUARD_SHIM_TEMPLATE = "hook_guard_shim.sh"

#: Where the hook guard shim lives in a repo, relative to its root.
HOOK_GUARD_SHIM_PATH = ".claude/hooks/guard.sh"

#: Where the Claude settings live in a repo, relative to its root.
CLAUDE_SETTINGS_PATH = ".claude/settings.json"

#: Where CLAUDE.md lives in a repo, relative to its root.
CLAUDE_MD_PATH = "CLAUDE.md"

#: Where the managed ``.gitignore`` lives in a repo, relative to its root.
GITIGNORE_PATH = ".gitignore"

#: Where the nightly config-audit caller lives in a repo, relative to its root.
OPS_WORKFLOW_PATH = ".github/workflows/ops.yml"

#: The mode the hook guard shim is written with.
HOOK_GUARD_SHIM_MODE = 0o755

#: The mode a newly created managed file other than the shim is written with.
NEW_FILE_MODE = 0o644

#: Every execute bit; a shim missing any of them is drift.
_EXEC_BITS = stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH

#: The CLAUDE.md line budget (epic vergil-project/.github#558), counted as
#: ``len(text.splitlines())`` so a trailing newline is not an extra line.
CLAUDE_MD_MAX_LINES = 200


@dataclass(frozen=True)
class FileFix:
    """The write that makes one managed file correct.

    ``path`` is relative to the repo root. The fixer replaces the whole file
    with ``data`` and leaves it at ``mode``.
    """

    path: str
    data: bytes
    mode: int


@dataclass(frozen=True)
class ManagedFileDrift:
    """Why a managed file is not correct, and how to make it so.

    ``items`` is what the audit reports, never empty. ``fixes`` is the writes
    that make the files correct, one per file, so one check can cover several
    files (the workflow pins do), or ``None`` when no fix can be computed (for
    example, a CLAUDE.md with no template markers).
    """

    items: tuple[DiffItem, ...]
    fixes: tuple[FileFix, ...] | None

    @classmethod
    def single(cls, item: DiffItem, fix: FileFix | None) -> ManagedFileDrift:
        """One audit item, made correct by at most one write."""
        return cls(items=(item,), fixes=None if fix is None else (fix,))

    @property
    def reason(self) -> str:
        """Why the files are not correct: the audit items' actual values, joined."""
        return "; ".join(str(item.actual) for item in self.items)


def _report(drift: ManagedFileDrift | None, items: list[DiffItem]) -> None:
    """Append ``drift``'s audit items, if there is drift, to ``items``."""
    if drift is not None:
        items.extend(drift.items)


def _file_mode(path: Path) -> int:
    """The mode a fix leaves a file at: its own, or 0644 for a new file."""
    return path.stat().st_mode & 0o777 if path.is_file() else NEW_FILE_MODE


def _read_data_file(name: str) -> str:
    return (
        importlib.resources.files("vergil_tooling.data").joinpath(name).read_text(encoding="utf-8")
    )


def render_hook_guard_shim() -> str:
    """Return the ``.claude/hooks/guard.sh`` text: the packaged hook guard shim.

    The file is fully managed: the audit requires a repo's copy to match it
    byte for byte, ``vrg-github-repo-init`` writes it for a new repo, and
    ``vrg-github-repo-config update`` writes it for an existing one. A missing
    packaged file raises; it is never treated as an empty shim.
    """
    return _read_data_file(HOOK_GUARD_SHIM_TEMPLATE)


def render_claude_settings() -> str:
    """Return the ``.claude/settings.json`` text: the packaged template.

    The audit requires the repo file to equal the template after JSON
    parsing; this is the text ``vrg-github-repo-init`` and the fixer write.
    """
    return json.dumps(_load_settings_template(), indent=2) + "\n"


def _load_template() -> str:
    return _read_data_file(CLAUDE_MD_TEMPLATE)


def _load_settings_template() -> dict[str, Any]:
    template = json.loads(_read_data_file(SETTINGS_TEMPLATE))
    if not isinstance(template, dict):  # pragma: no cover - packaging error
        msg = f"{SETTINGS_TEMPLATE} template is not a JSON object"
        raise TypeError(msg)
    return template


def _gitignore_language(repo_root: Path) -> str | None:
    """Resolve the fence language for the ``.gitignore`` audit.

    Uses the asserted ``[project].primary-language`` — the same source the rest
    of the validation stack trusts — normalized to ``None`` (base-only) for any
    language without a managed fragment, when no language is declared, or when
    there is no ``vergil.toml``. A base-only fence is exactly what is expected
    there (e.g. ``.github`` is ``shell`` and ``docs`` declares nothing — both
    take the base fragment only).

    A config that fails to load raises
    :class:`~vergil_tooling.lib.config.ConfigError` rather than resolving to
    base-only: a silent base-only would hide the real failure behind a fence
    verdict (#3451). Every caller must surface it.
    """
    lang = declared_primary_language(repo_root)
    return lang if lang in gitignore.FRAGMENT_LANGS else None


def _check_gitignore(repo_root: Path, items: list[DiffItem]) -> None:
    """Assert the repo ``.gitignore`` is a correct vergil-managed fence (epic #325).

    Only a correct fenced ``base + <language>`` managed block for the repo's
    resolved language passes. The transitional legacy baseline-superset arm was
    removed in Task 10 once the whole fleet was fenced, so ``base +
    all-fragments`` (via :func:`gitignore.check`) is the single source of truth
    for acceptance. Each fence-compliance failure is appended as a ``DiffItem``.

    When ``vergil.toml`` fails to load, the fence language is unknown, so the
    fence is not judged at all: the check appends one explicit failure naming
    the config error instead of a false compliant/differs verdict (#3451).
    """
    _report(gitignore_drift(repo_root), items)


def gitignore_drift(repo_root: Path) -> ManagedFileDrift | None:
    """Return how ``.gitignore`` drifts, or ``None`` when its managed fence is correct.

    The verdict is :func:`gitignore.check`'s and the fix is
    :func:`gitignore.sync`'s text, which ``check`` drifts exactly when it
    would change: the fence is rewritten to the canonical block and moved to
    the top, and the repo's own lines are kept (on a bootstrap, less the
    managed vocabulary). The file is read in text mode, so its line ends
    never count; a fixed file is written with LF line ends, keeping its mode,
    or 0644 for a new file. A ``vergil.toml`` that fails to load is drift
    with no fix: the fence language is unknown (#3451).
    """
    path = repo_root / GITIGNORE_PATH
    text = path.read_text(encoding="utf-8") if path.is_file() else ""

    try:
        lang = _gitignore_language(repo_root)
    except ConfigError as exc:
        item = DiffItem(
            field="local.gitignore",
            expected="resolvable [project].primary-language",
            actual=f"cannot resolve the fence language: {exc}",
        )
        return ManagedFileDrift.single(item, None)
    compliance = gitignore.check(text, lang)
    if compliance.compliant:
        return None
    items = tuple(
        DiffItem(field="local.gitignore", expected="vergil-managed fence", actual=reason)
        for reason in compliance.reasons
    )
    data = gitignore.sync(text, lang).text.encode("utf-8")
    fix = FileFix(path=GITIGNORE_PATH, data=data, mode=_file_mode(path))
    return ManagedFileDrift(items=items, fixes=(fix,))


def _check_dependabot_yml(repo_root: Path, items: list[DiffItem]) -> None:
    """Assert ``.github/dependabot.yml`` is the canonical report-only file (epic #420).

    Exact-match against :func:`dependabot.render` for the repo's resolved
    primary language (via :func:`dependabot.check`), so a missing file, a local
    addition, or a stale render all fail. Each reason is appended as a
    ``DiffItem``.

    When ``vergil.toml`` fails to load, the language is unknown, so the file is
    not judged at all: the check appends one explicit failure naming the config
    error instead of comparing against a silent actions-only render (#3451).
    """
    _report(dependabot_yml_drift(repo_root), items)


def dependabot_yml_drift(repo_root: Path) -> ManagedFileDrift | None:
    """Return how ``.github/dependabot.yml`` drifts, or ``None`` when it is canonical.

    The file is fully managed: the verdict is :func:`dependabot.check`'s and
    the fix replaces the whole file with :func:`dependabot.render` for the
    repo's language, local additions included, keeping its mode, or 0644 for
    a new file. The file is read in text mode, so its line ends never count.
    A ``vergil.toml`` that fails to load is drift with no fix: the language
    is unknown (#3451).
    """
    path = repo_root / dependabot.DEPENDABOT_PATH
    text = path.read_text(encoding="utf-8") if path.is_file() else None

    try:
        lang = dependabot.resolve_language(repo_root)
    except ConfigError as exc:
        item = DiffItem(
            field="local.dependabot",
            expected="resolvable [project].primary-language",
            actual=f"cannot resolve the dependabot language: {exc}",
        )
        return ManagedFileDrift.single(item, None)
    reasons = dependabot.check(text, lang)
    if not reasons:
        return None
    items = tuple(
        DiffItem(
            field="local.dependabot",
            expected="canonical report-only dependabot.yml",
            actual=reason,
        )
        for reason in reasons
    )
    fix = FileFix(
        path=dependabot.DEPENDABOT_PATH.as_posix(),
        data=dependabot.render(lang).encode("utf-8"),
        mode=_file_mode(path),
    )
    return ManagedFileDrift(items=items, fixes=(fix,))


@dataclass(frozen=True)
class LanguageManagedFile:
    """A whole file managed for repos of one primary language.

    ``repo_path`` is where the file lives in a repo, relative to its root.
    ``master`` is its master copy, relative to the packaged
    ``vergil_tooling.configs`` directory, where the gates already read it,
    so there is one copy of each.
    """

    repo_path: str
    master: str


#: The whole files managed per ``[project].primary-language``, each a
#: byte-for-byte copy of its master (epic vergil-project/.github#1174, spec
#: §6.4). Another language adds managed files with an entry here.
LANGUAGE_MANAGED_FILES: dict[str, tuple[LanguageManagedFile, ...]] = {
    "typescript": (
        LanguageManagedFile("tsconfig.vergil.json", "typescript/tsconfig.base.json"),
        LanguageManagedFile("eslint.vergil.config.mjs", "typescript/eslint.config.mjs"),
        LanguageManagedFile(".prettierrc.json", "typescript/prettier.config.json"),
    ),
}


def read_language_master(entry: LanguageManagedFile) -> bytes:
    """Return the bytes of ``entry``'s packaged master copy.

    A missing master raises; it is never treated as an empty file.
    """
    return importlib.resources.files("vergil_tooling.configs").joinpath(entry.master).read_bytes()


def language_managed_files(language: str | None) -> tuple[LanguageManagedFile, ...]:
    """Return the managed files for ``language``; none for an unmanaged or absent one."""
    if language is None:
        return ()
    return LANGUAGE_MANAGED_FILES.get(language, ())


def managed_paths(language: str | None) -> tuple[str, ...]:
    """Return every file the config audit holds to Vergil's content, for ``language``.

    The paths are relative to the repo root: the files every repo shares
    (``CLAUDE.md``, whose template region is managed, the Claude settings and
    hook guard shim, ``.gitignore``, ``.github/dependabot.yml`` and the
    ``ops.yml`` audit caller), then the whole files
    :data:`LANGUAGE_MANAGED_FILES` lists for ``language``. A repo cannot
    reformat any of them: the fleet sync rewrites them, or the audit reports
    the change. TypeScript's Prettier check leaves them out for that reason
    (vergil-project/vergil-tooling#4541), so a file added here, or to
    :data:`LANGUAGE_MANAGED_FILES`, is left out with them.
    """
    return (
        CLAUDE_MD_PATH,
        CLAUDE_SETTINGS_PATH,
        HOOK_GUARD_SHIM_PATH,
        GITIGNORE_PATH,
        dependabot.DEPENDABOT_PATH.as_posix(),
        OPS_WORKFLOW_PATH,
        *(entry.repo_path for entry in language_managed_files(language)),
    )


def _check_language_files(repo_root: Path, items: list[DiffItem]) -> None:
    """Assert the per-language managed files match their masters (.github#1174)."""
    _report(language_files_drift(repo_root), items)


def language_files_drift(repo_root: Path) -> ManagedFileDrift | None:
    """Return how the repo's per-language managed files drift, or ``None`` when they match.

    The files are those :data:`LANGUAGE_MANAGED_FILES` lists for the repo's
    ``[project].primary-language``; a repo of any other language, or with no
    ``vergil.toml``, has none, so a file of the same name there is left
    alone. Each file is fully managed: a missing file, or one whose bytes
    differ from its master, is one audit item, and its fix writes the master
    whole, keeping the file's mode, or 0644 for a new file. A ``vergil.toml``
    that fails to load is drift with no fix: the language is unknown (#3451).
    """
    try:
        lang = declared_primary_language(repo_root)
    except ConfigError as exc:
        item = DiffItem(
            field="local.language_files",
            expected="resolvable [project].primary-language",
            actual=f"cannot resolve the managed-file language: {exc}",
        )
        return ManagedFileDrift.single(item, None)
    items: list[DiffItem] = []
    fixes: list[FileFix] = []
    for entry in language_managed_files(lang):
        path = repo_root / entry.repo_path
        master = read_language_master(entry)
        expected = f"{entry.repo_path}: matches the master (configs/{entry.master})"
        if not path.is_file():
            actual = f"{entry.repo_path}: missing"
        elif path.read_bytes() != master:
            actual = f"{entry.repo_path}: differs from the master (stale or locally edited)"
        else:
            continue
        items.append(DiffItem(field="local.language_files", expected=expected, actual=actual))
        fixes.append(FileFix(path=entry.repo_path, data=master, mode=_file_mode(path)))
    if not items:
        return None
    return ManagedFileDrift(items=tuple(items), fixes=tuple(fixes))


def _check_required_workflows(repo_root: Path, items: list[DiffItem]) -> None:
    """Assert .github/workflows/ops.yml exists, wires the audit, and is scheduled.

    Three first-class non-compliances, each surfaced by
    :func:`audit_local_config` (the aggregate the fleet audits through), so a
    governance gap can't stay silent (epic #338, Task 12):

    1. A **missing** ops.yml — the nightly caller of ``vrg-github-repo-config
       apply`` is absent, so the repo never self-canonicalizes.
    2. A **present but unwired** ops.yml — it does not call the reusable
       ops-github-config workflow, so the nightly run audits nothing.
    3. A **present but un-scheduled** ops.yml — no ``cron`` trigger, so it can
       silently never run nightly.

    The remaining limitation is operational, not a detection gap: a repo
    *missing* ops.yml has no nightly workflow to run this check on itself, so
    for those repos the missing signal surfaces only when the audit is driven
    centrally (a manual run or a fleet sweep) — which is exactly what the
    Task 13 backfill uses to close the gap fleet-wide. (#311, #338)
    """
    ops = repo_root / OPS_WORKFLOW_PATH
    if not ops.is_file():
        items.append(DiffItem(field="local.ops_workflow", expected="present", actual="missing"))
        return
    content = ops.read_text(encoding="utf-8")
    if "ops-github-config.yml" not in content:
        items.append(
            DiffItem(
                field="local.ops_workflow",
                expected="calls ops-github-config.yml",
                actual="ops.yml present but does not wire the config audit",
            )
        )
    if "cron:" not in content:
        items.append(
            DiffItem(
                field="local.ops_workflow",
                expected="scheduled (cron) trigger",
                actual="ops.yml present but has no schedule",
            )
        )


def audit_local_config(repo_root: Path) -> ConfigDiff:
    """Run all local config checks against a repo root directory."""
    items: list[DiffItem] = []
    _check_vergil_toml(repo_root, items)
    _check_hook_guard_shim(repo_root, items)
    _check_claude_md(repo_root, items)
    _check_claude_md_length(repo_root, items)
    _check_agents_md(repo_root, items)
    _check_claude_settings(repo_root, items)
    _check_workflow_refs(repo_root, items)
    _check_gitignore(repo_root, items)
    _check_dependabot_yml(repo_root, items)
    _check_language_files(repo_root, items)
    _check_required_workflows(repo_root, items)
    return ConfigDiff(items=items)


def _check_vergil_toml(repo_root: Path, items: list[DiffItem]) -> None:
    toml_path = repo_root / "vergil.toml"
    if not toml_path.is_file():
        items.append(
            DiffItem(
                field="local.vergil_toml",
                expected="present",
                actual="missing",
            )
        )
        return
    try:
        read_config(repo_root)
    except (ConfigError, FileNotFoundError) as exc:
        items.append(
            DiffItem(
                field="local.vergil_toml",
                expected="valid",
                actual=str(exc),
            )
        )


#: Markers delimiting the canonical-template region in a consuming
#: repo's CLAUDE.md. Exactly one begin/end pair; the lines between
#: them (ignoring leading/trailing blank lines) must equal the
#: template verbatim. Repo-local content outside the markers never
#: affects compliance. Issue #1439.
CLAUDE_MD_MARKER_BEGIN = "<!-- vergil:template:claude-md:begin -->"
CLAUDE_MD_MARKER_END = "<!-- vergil:template:claude-md:end -->"


def _check_claude_md(repo_root: Path, items: list[DiffItem]) -> None:
    _report(claude_md_drift(repo_root), items)


def claude_md_drift(repo_root: Path) -> ManagedFileDrift | None:
    """Return how CLAUDE.md's template region drifts, or ``None`` when it matches.

    Only the region between the markers is managed. The fix replaces the
    lines between the two marker lines with the template, verbatim, and
    keeps every byte outside them, the marker lines and their line ends
    included, and the file's mode. A region that matches apart from blank
    lines next to the markers is not drift. A missing CLAUDE.md, or one with
    absent or malformed markers, is drift with no fix: where the region
    belongs cannot be known without guessing.
    """
    claude_md = repo_root / CLAUDE_MD_PATH
    if not claude_md.is_file():
        item = DiffItem(field="local.claude_md", expected="present", actual="missing")
        return ManagedFileDrift.single(item, None)

    # Decoded from bytes, never read in text mode, so the line ends the fix
    # keeps survive unchanged. ``splitlines`` with and without ``keepends``
    # split at the same places, so a marker index is valid in both lists.
    text = claude_md.read_bytes().decode("utf-8")
    lines = text.splitlines()
    try:
        begin, end = claude_md_marker_lines(lines)
    except ClaudeMdMarkerError as exc:
        item = DiffItem(
            field="local.claude_md",
            expected="well-formed template markers",
            actual=str(exc),
        )
        return ManagedFileDrift.single(item, None)

    divergence = claude_md_region_divergence(lines, begin, end)
    if divergence is None:
        return None
    raw_lines = text.splitlines(keepends=True)
    template = load_claude_md_template()
    if not template.endswith("\n"):
        template += "\n"
    new_text = "".join(raw_lines[: begin + 1]) + template + "".join(raw_lines[end:])
    fix = FileFix(
        path=CLAUDE_MD_PATH,
        data=new_text.encode("utf-8"),
        mode=claude_md.stat().st_mode & 0o777,
    )
    return ManagedFileDrift.single(divergence, fix)


class ClaudeMdMarkerError(ValueError):
    """A CLAUDE.md whose template markers are absent or malformed.

    The message is the diagnostic the audit reports as the actual value, for
    example ``"no template markers"`` or ``"multiple begin markers"``.
    """


def load_claude_md_template() -> str:
    """Return the packaged consumer template that the marked region must carry."""
    return _load_template()


def claude_md_marker_lines(lines: list[str]) -> tuple[int, int]:
    """Return the indexes of the begin and end marker lines in ``lines``.

    ``lines`` is the CLAUDE.md text split with :meth:`str.splitlines`. A
    marker line matches after stripping surrounding whitespace. Raises
    :class:`ClaudeMdMarkerError` unless there is exactly one begin marker
    followed by exactly one end marker. This is the one marker parser: the
    audit and its fixer both use it.
    """
    begins = [i for i, line in enumerate(lines) if line.strip() == CLAUDE_MD_MARKER_BEGIN]
    ends = [i for i, line in enumerate(lines) if line.strip() == CLAUDE_MD_MARKER_END]
    malformed = _marker_structure_error(begins, ends)
    if malformed is not None:
        raise ClaudeMdMarkerError(malformed)
    return begins[0], ends[0]


def claude_md_region_divergence(lines: list[str], begin: int, end: int) -> DiffItem | None:
    """Describe where the marked region leaves the template, or ``None`` when it matches.

    ``begin`` and ``end`` are the marker line indexes from
    :func:`claude_md_marker_lines`. Leading and trailing blank lines inside
    the markers are ignored; every other line must equal the template's.
    """
    template_lines = _load_template().splitlines()
    start, stop = _region_bounds(lines, begin, end)
    region = lines[start:stop]
    if region == template_lines:
        return None
    return _first_divergence(region, start, stop, template_lines)


#: The heading of the section of engineering principles in the template region.
ENGINEERING_PRINCIPLES_HEADING = "## Engineering principles"


class EngineeringPrinciplesError(ValueError):
    """A template region whose engineering principles section is absent, repeated or empty.

    The message names the section, so a caller can print it as the reason.
    """


def engineering_principles(claude_md: str) -> str:
    """Return the ``## Engineering principles`` section inside the template region.

    The section runs from its heading to the next level-2 heading or the
    region's end marker, whichever comes first. Trailing blank lines are
    dropped, and the text ends with one newline. A section outside the
    region does not count. Raises :class:`ClaudeMdMarkerError` for a missing
    or broken region, and :class:`EngineeringPrinciplesError` for a section
    that is missing, repeated or has no text under its heading.
    """
    lines = claude_md.splitlines()
    begin, end = claude_md_marker_lines(lines)
    headings = [
        i for i in range(begin + 1, end) if lines[i].strip() == ENGINEERING_PRINCIPLES_HEADING
    ]
    if not headings:
        msg = f"no {ENGINEERING_PRINCIPLES_HEADING} section in the template region"
        raise EngineeringPrinciplesError(msg)
    if len(headings) > 1:
        msg = f"more than one {ENGINEERING_PRINCIPLES_HEADING} section in the template region"
        raise EngineeringPrinciplesError(msg)
    start = headings[0]
    stop = next(
        (i for i in range(start + 1, end) if lines[i].startswith("## ")),
        end,
    )
    while stop > start and not lines[stop - 1].strip():
        stop -= 1
    if stop == start + 1:
        msg = f"the {ENGINEERING_PRINCIPLES_HEADING} section has no text"
        raise EngineeringPrinciplesError(msg)
    return "\n".join(lines[start:stop]) + "\n"


def engineering_principles_at(repo_root: Path, rev: str) -> str:
    """Return the engineering principles section of CLAUDE.md as committed at *rev*.

    The text is read from the object database with ``git show``, never from
    the working tree, so an edit not yet committed plays no part. Raises
    :class:`subprocess.CalledProcessError` when git fails (an unknown
    revision, or no CLAUDE.md at it), :class:`ValueError` for a revision git
    would read as an option, and the errors of :func:`engineering_principles`.
    """
    if not rev or rev.startswith("-"):
        msg = f"not a git revision: {rev!r}"
        raise ValueError(msg)
    text = git.read_output("-C", str(repo_root), "show", f"{rev}:{CLAUDE_MD_PATH}")
    return engineering_principles(text)


def _check_claude_md_length(repo_root: Path, items: list[DiffItem]) -> None:
    """Hold CLAUDE.md to the line budget, template region included.

    A missing CLAUDE.md is reported by :func:`_check_claude_md`, not here.
    """
    claude_md = repo_root / "CLAUDE.md"
    if not claude_md.is_file():
        return
    count = len(claude_md.read_text(encoding="utf-8").splitlines())
    if count > CLAUDE_MD_MAX_LINES:
        items.append(
            DiffItem(
                field="local.claude_md_length",
                expected=f"at most {CLAUDE_MD_MAX_LINES} lines",
                actual=f"{count} lines",
            )
        )


def _check_agents_md(repo_root: Path, items: list[DiffItem]) -> None:
    """Fail whenever AGENTS.md exists: CLAUDE.md is the one instruction file.

    A symlink counts, dangling or not.
    """
    agents_md = repo_root / "AGENTS.md"
    if agents_md.exists() or agents_md.is_symlink():
        items.append(DiffItem(field="local.agents_md", expected="absent", actual="present"))


def _marker_structure_error(begins: list[int], ends: list[int]) -> str | None:
    """Return a diagnostic for malformed markers, or None if well-formed."""
    if not begins and not ends:
        return "no template markers"
    if len(begins) > 1:
        return "multiple begin markers"
    if len(ends) > 1:
        return "multiple end markers"
    if not ends:
        return "begin marker without end marker"
    if not begins:
        return "end marker without begin marker"
    if ends[0] < begins[0]:
        return "end marker before begin marker"
    return None


def _region_bounds(lines: list[str], begin: int, end: int) -> tuple[int, int]:
    """Return the marked region's line slice, without leading/trailing blank lines."""
    start = begin + 1
    stop = end
    while start < stop and not lines[start].strip():
        start += 1
    while stop > start and not lines[stop - 1].strip():
        stop -= 1
    return start, stop


def _first_divergence(
    region: list[str],
    start: int,
    stop: int,
    template_lines: list[str],
) -> DiffItem:
    """Describe the first line where the marked region leaves the template.

    Reports both the template line number and the absolute CLAUDE.md line
    number, so drift is fixable without manual diffing. Only called once the
    region is known to differ, so a divergent line always exists.
    """
    offset = next(
        i
        for i in range(max(len(region), len(template_lines)))
        if (region[i] if i < len(region) else None)
        != (template_lines[i] if i < len(template_lines) else None)
    )
    expected = (
        f"template line {offset + 1}: {template_lines[offset]}"
        if offset < len(template_lines)
        else "end of template"
    )
    actual = (
        f"CLAUDE.md line {start + offset + 1}: {region[offset]}"
        if offset < len(region)
        else f"CLAUDE.md line {stop + 1}: end of marked region"
    )
    return DiffItem(field="local.claude_md", expected=expected, actual=actual)


def _check_hook_guard_shim(repo_root: Path, items: list[DiffItem]) -> None:
    _report(hook_guard_shim_drift(repo_root), items)


def hook_guard_shim_drift(repo_root: Path) -> ManagedFileDrift | None:
    """Return how ``.claude/hooks/guard.sh`` drifts, or ``None`` when it is correct.

    Correct is the packaged shim byte for byte, with every execute bit set:
    Claude Code cannot run a non-executable hook. A stale copy (one that does
    not fail closed) or a local edit is drift. The comparison is on bytes, so
    a CRLF copy, which bash cannot run, is drift too. The fix writes the
    packaged shim, mode 0755. An unreadable file is reported, never passed,
    and has no fix.
    """
    shim_path = repo_root / HOOK_GUARD_SHIM_PATH
    managed = render_hook_guard_shim().encode("utf-8")
    fix = FileFix(path=HOOK_GUARD_SHIM_PATH, data=managed, mode=HOOK_GUARD_SHIM_MODE)
    if not shim_path.is_file():
        item = DiffItem(field="local.hook_guard_shim", expected="present", actual="missing")
        return ManagedFileDrift.single(item, fix)
    try:
        current = shim_path.read_bytes()
    except OSError as exc:
        item = DiffItem(
            field="local.hook_guard_shim",
            expected="readable",
            actual=f"unreadable ({exc})",
        )
        return ManagedFileDrift.single(item, None)
    if current != managed:
        item = DiffItem(
            field="local.hook_guard_shim",
            expected="matches the packaged shim (src/vergil_tooling/data/hook_guard_shim.sh)",
            actual="differs from the packaged shim (stale or locally edited)",
        )
        return ManagedFileDrift.single(item, fix)
    mode = shim_path.stat().st_mode
    if mode & _EXEC_BITS != _EXEC_BITS:
        item = DiffItem(
            field="local.hook_guard_shim",
            expected="executable (mode 0755)",
            actual=f"not executable (mode {mode & 0o777:04o})",
        )
        return ManagedFileDrift.single(item, fix)
    return None


def _check_claude_settings(repo_root: Path, items: list[DiffItem]) -> None:
    _report(claude_settings_drift(repo_root), items)


def claude_settings_drift(repo_root: Path) -> ManagedFileDrift | None:
    """Return how ``.claude/settings.json`` drifts, or ``None`` when it is correct.

    The file is fully managed: correct is equal to the template after JSON
    parsing, so key order and whitespace never count. The fix replaces the
    whole file with :func:`render_claude_settings` (it never merges keys),
    keeping the file's mode, or 0644 for a new file. A file that is not
    valid JSON or not a JSON object is replaced too. An unreadable file is
    reported and has no fix.
    """
    settings_path = repo_root / CLAUDE_SETTINGS_PATH
    if not settings_path.is_file():
        item = DiffItem(field="local.claude_settings", expected="present", actual="missing")
        return ManagedFileDrift.single(item, _claude_settings_fix(NEW_FILE_MODE))

    try:
        text = settings_path.read_text(encoding="utf-8")
    except OSError as exc:
        item = DiffItem(field="local.claude_settings", expected="valid JSON", actual=str(exc))
        return ManagedFileDrift.single(item, None)

    fix = _claude_settings_fix(settings_path.stat().st_mode & 0o777)
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        item = DiffItem(field="local.claude_settings", expected="valid JSON", actual=str(exc))
        return ManagedFileDrift.single(item, fix)

    if not isinstance(raw, dict):
        item = DiffItem(
            field="local.claude_settings",
            expected="JSON object",
            actual=type(raw).__name__,
        )
        return ManagedFileDrift.single(item, fix)

    template = _load_settings_template()
    if raw == template:
        return None
    item = DiffItem(
        field="local.claude_settings",
        expected=(
            "equal to the template (src/vergil_tooling/data/claude_settings.json) "
            "after JSON parsing"
        ),
        actual=_describe_settings_drift(raw, template),
    )
    return ManagedFileDrift.single(item, fix)


def _claude_settings_fix(mode: int) -> FileFix:
    data = render_claude_settings().encode("utf-8")
    return FileFix(path=CLAUDE_SETTINGS_PATH, data=data, mode=mode)


def _describe_settings_drift(raw: dict[str, Any], template: dict[str, Any]) -> str:
    """Name the top-level keys that keep ``raw`` from equalling ``template``."""
    parts = [f"missing key: {k}" for k in template if k not in raw]
    parts += [f"unexpected key: {k}" for k in raw if k not in template]
    parts += [f"differs: {k}" for k in template if k in raw and raw[k] != template[k]]
    return "; ".join(parts)


def _check_workflow_refs(repo_root: Path, items: list[DiffItem]) -> None:
    """Assert every vergil-* reusable-workflow pin matches the vergil.toml version.

    Unlike the marketplace ref, workflow pins use the version even for the
    marketplace source repo — the plugin repo still consumes vergil-actions at a
    pinned version.
    """
    _report(workflow_refs_drift(repo_root), items)


def workflow_refs_drift(repo_root: Path) -> ManagedFileDrift | None:
    """Return how the workflows' vergil-* pins drift, or ``None`` when they all match.

    Each pin under ``.github/workflows`` that differs from
    ``[dependencies].vergil`` is one audit item. The fix rewrites every
    workflow file with such a pin, changing only the pins' versions and
    keeping every other byte and the file's mode. A vergil.toml that cannot
    be read is not judged here: ``_check_vergil_toml`` reports it. A
    ``[dependencies].vergil`` that is not a ``vX.Y`` version is drift with
    no fix (one more item names it), since a pin rewritten to it would no
    longer be recognized as a pin.
    """
    try:
        expected = read_source_version(repo_root)
    except UpdateDepsError, OSError, ValueError:
        return None  # vergil.toml problems are reported by _check_vergil_toml
    items: list[DiffItem] = []
    stale: dict[Path, None] = {}  # the files to rewrite, in order
    for path, actual in iter_workflow_refs(repo_root):
        if actual != expected:
            items.append(
                DiffItem(
                    field="local.workflow_ref",
                    expected=f"{path.name}: {expected}",
                    actual=f"{path.name}: {actual}",
                )
            )
            stale[path] = None
    if not items:
        return None
    if not is_pin_version(expected):
        items.append(
            DiffItem(
                field="local.workflow_ref",
                expected="[dependencies].vergil as a vX.Y version",
                actual=f"[dependencies].vergil is {expected!r}; the pins cannot be set to it",
            )
        )
        return ManagedFileDrift(items=tuple(items), fixes=None)
    fixes = tuple(_workflow_refs_fix(repo_root, path, expected) for path in stale)
    return ManagedFileDrift(items=tuple(items), fixes=fixes)


def _workflow_refs_fix(repo_root: Path, path: Path, version: str) -> FileFix:
    """The write that sets every vergil-* pin in the workflow at ``path`` to ``version``.

    Decoded from bytes, never read in text mode, so the line ends survive.
    """
    text = path.read_bytes().decode("utf-8")
    return FileFix(
        path=path.relative_to(repo_root).as_posix(),
        data=rewrite_workflow_refs(text, version).encode("utf-8"),
        mode=_file_mode(path),
    )
