"""Check that the plugin release carrying given tasks is loaded in every running session (#5391).

``vrg-plugin-loaded --task <owner>/<repo>#<N> [--task ...] [--plugin NAME]
[--claude-dir DIR] [--json]`` answers one read-only question: is the release
that carries these tasks loaded in every running Claude Code session? It runs
three checks in order, each relying on the one before it:

1. **release**: each task's release, from
   :func:`vrg_release_record.check` (the same verdict and record that
   ``vrg-release-record check`` prints). Every task must pass; the passing
   records give each release's version and tag. The tasks must all be in one
   repo, since one plugin is released from one repo.
2. **installed**: ``<claude-dir>/plugins/installed_plugins.json`` names the
   plugin (the key ``<name>@<marketplace>``, matched on ``<name>``) at the
   release version or later. Its ``gitCommitSha`` must contain each release
   tag's commit: equal to it when the install is at that tag's version, a
   descendant of it when the install is later. The tag commits are read with
   ``git ls-remote`` and the ancestry with ``git merge-base --is-ancestor`` in
   a temporary bare fetch of the task's repo, as ``vrg-release-record`` does.
   Of the installs that pass, the one with the latest ``lastUpdated`` is used;
   its ``lastUpdated`` is the install time.
3. **sessions**: every transcript ``<claude-dir>/projects/*/*.jsonl`` (top
   level only, not subagents) whose mtime is after the install time, and which
   uses the plugin, must have its effective start after the install time. The
   effective start is the later of its session start (the timestamp of its
   first record that carries one) and its last ``/reload-plugins`` record (a
   user record whose content holds ``<command-name>/reload-plugins</command-name>``).
   A transcript uses the plugin when its text holds ``/<plugin>:`` (a skill or
   command of the plugin) or ``plugins/cache/<marketplace>/<plugin>/`` (its
   install path), for any marketplace the plugin is installed from.

Every read fails loudly: a malformed transcript line, an entry missing a
field, or a failed GitHub or git read is an error on stderr and exits 1; it is
never read as a pass. The output is one JSON object with ``--json``, else a
readable summary. Exit 0 when all three checks pass, 3 when a check fails
(each failed check is named, with its reasons), 1 on a read error, 2 on bad
arguments.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, cast

from vergil_tooling.bin import vrg_release_record
from vergil_tooling.lib import git
from vergil_tooling.lib.cli import cli_main
from vergil_tooling.lib.pending_release import LOOKUP_ERRORS, lookup_failure_reason
from vergil_tooling.lib.trusted_authors import TrustedAuthorsNotConfiguredError

if TYPE_CHECKING:
    from collections.abc import Generator, Sequence

EXIT_PASS = 0
EXIT_ERROR = 1
EXIT_FAIL = 3

_TASK_RE = re.compile(r"^(?P<repo>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#(?P<number>[1-9][0-9]*)$")
_PLUGIN_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_VERSION_RE = re.compile(r"^(?P<major>[0-9]+)\.(?P<minor>[0-9]+)\.(?P<patch>[0-9]+)$")
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_SHORT_SHA = 7
_INSTALLED_FILE = Path("plugins") / "installed_plugins.json"
_RELOAD_COMMAND = "<command-name>/reload-plugins</command-name>"
_NOT_EVALUATED = "not-evaluated"
_RELEASE_UNKNOWN = "the release check failed, so the release is not known"
# The GitHub URL the bare fetch reads a repo from (tests point it at a local origin).
_GITHUB_URL = "https://github.com"


class PluginLoadedError(Exception):
    """A read or parse the check cannot complete: printed on stderr, exit 1."""


@cli_main
def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    claude_dir = args.claude_dir if args.claude_dir is not None else Path.home() / ".claude"
    try:
        report = run(tuple(args.task), plugin=args.plugin, claude_dir=claude_dir)
    except PluginLoadedError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return EXIT_ERROR
    except (*LOOKUP_ERRORS, TrustedAuthorsNotConfiguredError) as exc:
        print(f"ERROR: {lookup_failure_reason(exc)}", file=sys.stderr)
        return EXIT_ERROR
    except OSError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return EXIT_ERROR
    if args.json:
        print(json.dumps(report.as_json(), indent=2))
    else:
        print(report.summary())
    return EXIT_PASS if report.verdict == "pass" else EXIT_FAIL


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Check that the plugin release carrying the given tasks is installed, and that"
            " every running Claude Code session reloaded after the install."
        ),
    )
    parser.add_argument(
        "--task",
        action="append",
        required=True,
        metavar="OWNER/REPO#N",
        help="A task whose release must be loaded. Repeat for each task; all in one repo.",
    )
    parser.add_argument(
        "--plugin", default="vergil", help="The plugin's name (default: %(default)s)."
    )
    parser.add_argument(
        "--claude-dir",
        type=Path,
        default=None,
        help="The Claude Code directory (default: ~/.claude).",
    )
    parser.add_argument("--json", action="store_true", help="Print the JSON report.")
    args = parser.parse_args(argv)
    for task in args.task:
        if _TASK_RE.match(task) is None:
            parser.error(f"task {task!r} is not <owner>/<repo>#<N>")
    repos = {_repo_of(task).lower() for task in args.task}
    if len(repos) > 1:
        parser.error("every --task must be in one repo: a plugin is released from one repo")
    if _PLUGIN_RE.match(args.plugin) is None:
        parser.error(f"plugin {args.plugin!r} is not a plugin name")
    return args


@dataclass(frozen=True)
class Report:
    """The three checks, in order, each a JSON-able dict with a ``verdict``."""

    plugin: str
    checks: dict[str, dict[str, object]]

    @property
    def failed(self) -> list[str]:
        return [name for name, check in self.checks.items() if check["verdict"] == "fail"]

    @property
    def verdict(self) -> str:
        every_pass = all(check["verdict"] == "pass" for check in self.checks.values())
        return "pass" if every_pass else "fail"

    def as_json(self) -> dict[str, object]:
        return {
            "plugin": self.plugin,
            "verdict": self.verdict,
            "failed": self.failed,
            "checks": self.checks,
        }

    def summary(self) -> str:
        lines = [f"vrg-plugin-loaded: {self.verdict} (plugin {self.plugin})"]
        for name, check in self.checks.items():
            lines.append(f"{name}: {check['verdict']}")
            reasons = cast("list[str]", check["reasons"])
            lines.extend(f"  - {reason}" for reason in reasons)
        return "\n".join(lines)


@dataclass(frozen=True)
class _Install:
    """One ``installed_plugins.json`` entry of the plugin."""

    key: str
    marketplace: str
    version: str
    scope: str
    install_path: str
    installed_at: datetime
    last_updated: datetime
    sha: str

    def as_json(self, reasons: list[str], *, used: bool) -> dict[str, object]:
        return {
            "key": self.key,
            "version": self.version,
            "scope": self.scope,
            "installPath": self.install_path,
            "installedAt": self.installed_at.isoformat(),
            "lastUpdated": self.last_updated.isoformat(),
            "gitCommitSha": self.sha,
            "used": used,
            "reasons": reasons,
        }


def run(tasks: Sequence[str], *, plugin: str, claude_dir: Path) -> Report:
    """The three checks for *tasks*' release, against *claude_dir*. Raises on a failed read."""
    results = [vrg_release_record.check(task) for task in tasks]
    failing = [result for result in results if result.verdict != "pass"]
    reasons = [f"{r.task} carries no passing release ({r.verdict})" for r in failing]
    release: dict[str, object] = {
        "verdict": "fail" if failing else "pass",
        "reasons": reasons,
        "tasks": [result.as_json() for result in results],
    }
    if failing:
        return Report(
            plugin,
            {
                "release": release,
                "installed": _not_evaluated(_RELEASE_UNKNOWN),
                "sessions": _not_evaluated(_RELEASE_UNKNOWN),
            },
        )
    releases = {
        record.tag: record.version
        for record in (result.record for result in results)
        if record is not None
    }
    repo = _repo_of(results[0].task)
    installs = _plugin_installs(claude_dir / _INSTALLED_FILE, plugin)
    installed, chosen = _installed_check(installs, plugin, repo, releases, claude_dir)
    if chosen is None:
        sessions = _not_evaluated("the installed check failed, so no install time is known")
    else:
        marketplaces = {install.marketplace for install in installs}
        sessions = _sessions_check(claude_dir, plugin, marketplaces, chosen.last_updated)
    return Report(plugin, {"release": release, "installed": installed, "sessions": sessions})


def _repo_of(task: str) -> str:
    """The repo of *task* (``<owner>/<repo>#<N>``, already validated)."""
    return task.rsplit("#", 1)[0]


def _not_evaluated(reason: str) -> dict[str, object]:
    return {"verdict": _NOT_EVALUATED, "reasons": [reason]}


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        msg = f"{path} is not UTF-8: {exc}"
        raise PluginLoadedError(msg) from exc


def _parse_time(value: object, where: str) -> datetime:
    """An ISO 8601 timestamp with a timezone; anything else is an error naming *where*."""
    if not isinstance(value, str):
        msg = f"{where} is missing or not a timestamp: {value!r}"
        raise PluginLoadedError(msg)
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        msg = f"{where} is not an ISO 8601 timestamp: {value!r}"
        raise PluginLoadedError(msg) from exc
    if parsed.tzinfo is None:
        msg = f"{where} has no timezone: {value!r}"
        raise PluginLoadedError(msg)
    return parsed


def _plugin_installs(path: Path, plugin: str) -> list[_Install]:
    """Every entry of *plugin* in *path* (``installed_plugins.json``), strictly parsed."""
    if not path.is_file():
        msg = f"no installed_plugins.json at {path}, so the plugin's install is unknown"
        raise PluginLoadedError(msg)
    try:
        data = json.loads(_read(path))
    except json.JSONDecodeError as exc:
        msg = f"{path} is not valid JSON: {exc.msg} at line {exc.lineno}"
        raise PluginLoadedError(msg) from exc
    is_v2 = isinstance(data, dict) and data.get("version") == 2
    if not is_v2 or not isinstance(data.get("plugins"), dict):
        msg = f"{path} is not an installed_plugins.json of version 2 with a plugins object"
        raise PluginLoadedError(msg)
    installs: list[_Install] = []
    for key, entries in cast("dict[str, object]", data["plugins"]).items():
        name, separator, marketplace = key.partition("@")
        if not separator or not name or not marketplace:
            msg = f"{path}: plugin key {key!r} is not <name>@<marketplace>"
            raise PluginLoadedError(msg)
        if name != plugin:
            continue
        if not isinstance(entries, list):
            msg = f"{path}: {key} is not a list of installs"
            raise PluginLoadedError(msg)
        for index, entry in enumerate(cast("list[object]", entries)):
            installs.append(_install(path, key, marketplace, index, entry))
    return installs


def _install(path: Path, key: str, marketplace: str, index: int, entry: object) -> _Install:
    where = f"{path}: {key}[{index}]"
    if not isinstance(entry, dict):
        msg = f"{where} is not an object"
        raise PluginLoadedError(msg)
    fields = cast("dict[str, object]", entry)
    version = _text(fields, "version", where)
    if _VERSION_RE.match(version) is None:
        msg = f"{where} has version {version!r}, not X.Y.Z"
        raise PluginLoadedError(msg)
    sha = _text(fields, "gitCommitSha", where)
    if _SHA_RE.match(sha) is None:
        msg = f"{where} has gitCommitSha {sha!r}, not a 40-character lowercase SHA"
        raise PluginLoadedError(msg)
    return _Install(
        key=key,
        marketplace=marketplace,
        version=version,
        scope=_text(fields, "scope", where),
        install_path=_text(fields, "installPath", where),
        installed_at=_parse_time(fields.get("installedAt"), f"{where} installedAt"),
        last_updated=_parse_time(fields.get("lastUpdated"), f"{where} lastUpdated"),
        sha=sha,
    )


def _text(fields: dict[str, object], name: str, where: str) -> str:
    value = fields.get(name)
    if not isinstance(value, str) or not value:
        msg = f"{where} has no {name} string: {value!r}"
        raise PluginLoadedError(msg)
    return value


def _version_key(version: str) -> tuple[int, ...]:
    """A validated ``X.Y.Z`` version as numbers, so 2.1.10 sorts after 2.1.9."""
    return tuple(int(part) for part in version.split("."))


def _installed_check(
    installs: list[_Install],
    plugin: str,
    repo: str,
    releases: dict[str, str],
    claude_dir: Path,
) -> tuple[dict[str, object], _Install | None]:
    """The installed check, and the install it uses (``None`` when it fails)."""
    required = max(releases.values(), key=_version_key)
    rows: list[tuple[_Install, list[str]]] = []
    with _bare_fetch(repo) as (here, bare):
        tag_commits = {tag: _tag_commit(here, repo, tag) for tag in releases}
        # Only an install at the release version or later is read from the repo.
        newer = [i for i in installs if _version_key(i.version) >= _version_key(required)]
        shas = sorted({*tag_commits.values(), *(install.sha for install in newer)})
        git.read_output(*here, "fetch", "--quiet", "--no-tags", "--filter=tree:0", "origin", *shas)
        for install in installs:
            if _version_key(install.version) >= _version_key(required):
                reasons = _carries(install, releases, tag_commits, bare)
            else:
                reasons = [
                    f"{install.key} is at {install.version}, older than the release {required}"
                ]
            rows.append((install, reasons))
    passing = [install for install, reasons in rows if not reasons]
    chosen = max(passing, key=lambda install: install.last_updated) if passing else None
    if not installs:
        reasons_out = [f"{plugin} is not installed in {claude_dir / _INSTALLED_FILE}"]
    else:
        reasons_out = [] if chosen is not None else [r for _, rs in rows for r in rs]
    check: dict[str, object] = {
        "verdict": "pass" if chosen is not None else "fail",
        "reasons": reasons_out,
        "release": required,
        "tags": tag_commits,
        "installs": [install.as_json(reasons, used=install is chosen) for install, reasons in rows],
    }
    return check, chosen


def _carries(
    install: _Install, releases: dict[str, str], tag_commits: dict[str, str], bare: Path
) -> list[str]:
    """Why *install* does not carry each release tag; empty when it carries them all."""
    reasons: list[str] = []
    for tag, version in releases.items():
        commit = tag_commits[tag]
        if version == install.version:
            if install.sha != commit:
                reasons.append(
                    f"{install.key} {install.version} is at {install.sha[:_SHORT_SHA]}, "
                    f"but {tag} is at {commit[:_SHORT_SHA]}"
                )
        elif not git.is_ancestor(commit, install.sha, repo=bare):
            reasons.append(
                f"{tag} ({commit[:_SHORT_SHA]}) is not in {install.key} {install.version} "
                f"at {install.sha[:_SHORT_SHA]}"
            )
    return reasons


@contextmanager
def _bare_fetch(repo: str) -> Generator[tuple[tuple[str, ...], Path]]:
    """A temporary bare repository fetching *repo* from GitHub: commits only, no trees or blobs."""
    with tempfile.TemporaryDirectory(prefix="vrg-plugin-loaded-") as tmp:
        bare = Path(tmp) / "repo.git"
        git.read_output("init", "--quiet", "--bare", str(bare))
        here = ("-C", str(bare))
        git.read_output(*here, "remote", "add", "origin", _remote_url(repo))
        git.read_output(*here, "config", "remote.origin.promisor", "true")
        git.read_output(*here, "config", "remote.origin.partialclonefilter", "tree:0")
        yield here, bare


def _remote_url(repo: str) -> str:
    """The URL the bare fetch reads *repo* from."""
    return f"{_GITHUB_URL}/{repo}.git"


def _tag_commit(here: tuple[str, ...], repo: str, tag: str) -> str:
    """The commit origin's *tag* resolves to (peeled); an error when the repo has no such tag."""
    raw, peeled = f"refs/tags/{tag}", f"refs/tags/{tag}^{{}}"
    listing = git.read_output(*here, "ls-remote", "origin", raw, peeled)
    by_ref = {ref: sha for sha, _, ref in (line.partition("\t") for line in listing.splitlines())}
    commit = by_ref.get(peeled) or by_ref.get(raw)
    if commit is None:
        msg = f"{repo} has no tag {tag}, so the release is not in it"
        raise PluginLoadedError(msg)
    if _SHA_RE.match(commit) is None:
        msg = f"git ls-remote returned a malformed SHA for {tag}: {commit!r}"
        raise PluginLoadedError(msg)
    return commit


def _sessions_check(
    claude_dir: Path, plugin: str, marketplaces: set[str], install_time: datetime
) -> dict[str, object]:
    """Each active transcript that uses *plugin* must start or reload after *install_time*."""
    projects = claude_dir / "projects"
    if not projects.is_dir():
        msg = f"no projects directory at {projects}, so the sessions cannot be checked"
        raise PluginLoadedError(msg)
    checked = 0
    failed: list[dict[str, object]] = []
    reasons: list[str] = []
    for path in sorted(projects.glob("*/*.jsonl")):
        if not path.is_file():
            continue
        modified = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)
        if modified <= install_time:
            continue
        text = _read(path)
        if not _uses_plugin(text, plugin, marketplaces):
            continue
        checked += 1
        started, last_reload = _session_times(path, text)
        effective = started if last_reload is None else max(started, last_reload)
        if effective > install_time:
            continue
        detail: dict[str, object] = {
            "session": path.stem,
            "project": path.parent.name,
            "path": str(path),
            "started": started.isoformat(),
            "lastReload": None if last_reload is None else last_reload.isoformat(),
        }
        failed.append(detail)
        reasons.append(
            f"session {path.stem} in {path.parent.name} started {started.isoformat()}, last reload "
            f"{'none' if last_reload is None else last_reload.isoformat()}: not after the install "
            f"at {install_time.isoformat()}"
        )
    return {
        "verdict": "fail" if failed else "pass",
        "reasons": reasons,
        "install": install_time.isoformat(),
        "checked": checked,
        "failed": failed,
    }


def _uses_plugin(text: str, plugin: str, marketplaces: set[str]) -> bool:
    return f"/{plugin}:" in text or any(
        f"plugins/cache/{marketplace}/{plugin}/" in text for marketplace in marketplaces
    )


def _session_times(path: Path, text: str) -> tuple[datetime, datetime | None]:
    """A transcript's session start and its last ``/reload-plugins``, both strictly parsed."""
    records: list[tuple[int, dict[str, object]]] = []
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            msg = f"{path}:{number} is not valid JSON: {exc.msg}"
            raise PluginLoadedError(msg) from exc
        if not isinstance(record, dict):
            msg = f"{path}:{number} is not a JSON object"
            raise PluginLoadedError(msg)
        records.append((number, cast("dict[str, object]", record)))
    stamped = [(number, record) for number, record in records if "timestamp" in record]
    if not stamped:
        msg = f"{path} has no record with a timestamp, so its session start is unknown"
        raise PluginLoadedError(msg)
    first_number, first = stamped[0]
    started = _parse_time(first["timestamp"], f"{path}:{first_number} timestamp")
    reloads = [
        _parse_time(record.get("timestamp"), f"{path}:{number} timestamp")
        for number, record in records
        if _is_reload(record)
    ]
    return started, max(reloads) if reloads else None


def _is_reload(record: dict[str, object]) -> bool:
    """Whether *record* is a user record whose content runs ``/reload-plugins``."""
    if record.get("type") != "user":
        return False
    message = record.get("message")
    if not isinstance(message, dict):
        return False
    content = cast("dict[str, object]", message).get("content")
    if isinstance(content, str):
        return _RELOAD_COMMAND in content
    if isinstance(content, list):
        return any(
            isinstance(block, dict)
            and isinstance(block.get("text"), str)
            and _RELOAD_COMMAND in block["text"]
            for block in cast("list[object]", content)
        )
    return False


if __name__ == "__main__":
    sys.exit(main())
