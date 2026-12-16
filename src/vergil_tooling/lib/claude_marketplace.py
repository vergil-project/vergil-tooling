"""The shared Claude Code marketplace refresh, run on the host and in VMs.

One sequence serves both places (epic vergil-project/.github#760, spec §6):
for each marketplace the settings declare, ``claude plugin marketplace add
<repo>@<ref>``, then ``claude plugin marketplace update <name>`` for each of
those same marketplaces, then the per-install ``claude plugin update``. Only
the marketplaces the refresh adds are updated: the declared ones, plus
``claude-plugins-official`` when an enabled plugin needs it and the settings do
not declare it. Any other registered marketplace is not the fleet's to manage,
so it is never touched (vergil-project/vergil-tooling#3879). The fleet owns
``settings.json``, so it must declare the marketplace of every plugin it
enables (``claude-plugins-official`` aside): a plugin enabled from any other
marketplace is an error, raised before any ``claude`` call, that names the
plugin and its marketplace (vergil-project/vergil-tooling#3995). Likewise an
install that ``claude plugin list --json`` reports enabled from such a
marketplace (one enabled by a project's own settings, say) is a fatal error,
raised before any plugin update. No enabled plugin is updated from a catalog
the refresh did not refresh first. Installs from Claude Code's built-in
``builtin`` marketplace are the CLI's own: they are neither checked nor
updated, and one line names them (vergil-project/vergil-tooling#5567).
Once ``settings.json`` declares a new ref, the re-add re-clones the
marketplace at that ref and rewrites its registration, which is how a machine
switches ref (proven on Claude Code 2.1.312 by
vergil-project/vergil-tooling#3850).

The sequence ends by **verifying** that each declared GitHub marketplace is
registered at the declared repo and ref, read from ``claude plugin
marketplace list --json``. A mismatch is a reported failure, so a Claude
Code release that stops re-adding at a new ref fails loudly instead of
leaving a machine on the old ref.

Every function takes a *run* callable with the shape of ``Transport.run``
and a shell *prefix* (the VM's ``PATH`` export, or ``""`` on the host). Every
Claude CLI call goes through :func:`shell`, with each declared value passed
through :func:`shlex.quote`. Nothing here edits Claude Code's internal
registration files.

Failures are collected and returned as labels, never swallowed: the caller
decides how to report them (``vm_guest.update_plugins`` raises, ``vrg-host
plugins`` exits 2). A failed command is reported with both of its output
streams and its exit status: the ``Run`` echoes its stderr, and
:func:`_report` prints its stdout (``claude`` writes some failure causes only
to stdout).
"""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from vergil_tooling.lib import forge_access, forge_git

# The shape of ``Transport.run(*argv)``: run a command, raise on a nonzero exit.
type Run = Callable[..., subprocess.CompletedProcess[str]]

_OFFICIAL_MARKETPLACE = "claude-plugins-official"
_OFFICIAL_MARKETPLACE_SOURCE = "anthropics/claude-plugins-official"
# Claude Code's built-in plugins (#5567). They ship inside the CLI: there is no
# catalog to refresh, so they are neither checked nor updated nor installed.
_BUILTIN_MARKETPLACE = "builtin"

# Scopes whose install belongs to one project. `claude plugin update` has no
# project flag (only `--scope`); the CLI takes the project from the working
# directory, so these are updated from inside the entry's projectPath (#3764).
_PROJECT_SCOPES = frozenset({"project", "local"})


class MarketplaceError(RuntimeError):
    """The Claude CLI answered in a shape the refresh cannot read."""


@dataclass(frozen=True)
class Declared:
    """One GitHub marketplace declared in ``extraKnownMarketplaces``."""

    name: str
    repo: str
    ref: str | None


@dataclass(frozen=True)
class DeclaredGit:
    """One ``git`` marketplace (a URL, such as the forge's) in ``extraKnownMarketplaces``."""

    name: str
    url: str
    ref: str | None


def local_run(*argv: str) -> subprocess.CompletedProcess[str]:
    """Run *argv* on this machine, raising on a nonzero exit (the host's ``Run``).

    Runs from the home directory, so a project ``.claude/settings.json`` in the
    caller's working directory never changes what the Claude CLI sees (the VM
    transport likewise runs from a neutral directory). On a failure the
    child's stderr is echoed before the error is raised, as ``Transport.run``
    does, so the cause is never lost.
    """
    try:
        return subprocess.run(  # noqa: S603
            argv, check=True, capture_output=True, text=True, cwd=Path.home()
        )
    except subprocess.CalledProcessError as exc:
        if exc.stderr:
            print(exc.stderr, end="", file=sys.stderr)
        raise


def shell(prefix: str, command: str) -> list[str]:
    """Return the ``bash -c`` argv for *command*, after *prefix* when one is given."""
    return ["bash", "-c", f"{prefix} && {command}" if prefix else command]


def _report(label: str, exc: subprocess.CalledProcessError) -> None:
    """Print the failed step's stdout, then which step failed and its exit status.

    The step's own stderr has already been echoed by the ``Run`` (``local_run``
    or ``Transport.run``), so it is not printed again here. No ``Run`` echoes
    stdout, and ``claude`` writes some failure causes only there
    (vergil-project/vergil-tooling#3879), so it is printed here.
    """
    if exc.stdout:
        print(exc.stdout, end="" if exc.stdout.endswith("\n") else "\n", file=sys.stderr)
    print(f"ERROR: {label} failed (exit status {exc.returncode})", file=sys.stderr)


def _run_reported(run: Run, prefix: str, command: str) -> subprocess.CompletedProcess[str]:
    """Run *command*; on a failure, report it with :func:`_report` and re-raise."""
    try:
        return run(*shell(prefix, command))
    except subprocess.CalledProcessError as exc:
        _report(command, exc)
        raise


def parse_settings(text: str, where: str) -> dict[str, Any]:
    """Parse a ``settings.json`` text read from *where* (named in every error).

    Shared by the host (``vrg-host plugins``) and the guest
    (``vm_guest.update_plugins``) so both reject the same inputs the same way.

    Raises:
        MarketplaceError: *text* is not valid JSON or not a JSON object.
    """
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        msg = f"{where} is not valid JSON: {exc}"
        raise MarketplaceError(msg) from exc
    if not isinstance(data, dict):
        msg = f"{where} is not a JSON object"
        raise MarketplaceError(msg)
    return data


def read_settings_file(path: Path) -> dict[str, Any]:
    """Read and parse a host ``settings.json`` at *path* (named in every error).

    Shared by ``vrg-host plugins``, which refreshes from it, and ``vrg-vm
    update``, which checks it before copying it into any VM.

    Raises:
        MarketplaceError: the file is missing, unreadable, not UTF-8, not
            valid JSON, or not a JSON object.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        msg = f"cannot read {path}: {exc}"
        raise MarketplaceError(msg) from exc
    return parse_settings(text, str(path))


def _section(settings: dict[str, Any], key: str) -> dict[str, Any]:
    """Return the settings object *key*, or ``{}`` when it is absent.

    Raises:
        MarketplaceError: the value is present but not a JSON object.
    """
    value = settings.get(key)
    if value is None:
        return {}
    if not isinstance(value, dict):
        msg = f"settings.json {key} is not a JSON object"
        raise MarketplaceError(msg)
    return value


_SOURCE_STRINGS = ("source", "repo", "url", "path", "ref")


def _declared_sources(settings: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """Return each ``extraKnownMarketplaces`` entry's name and ``source`` object.

    Every returned source has a non-empty ``repo``, ``url`` or ``path``, and a
    ``github`` source has a ``repo``, so each entry is one the refresh can add
    (and, for a ``github`` source, verify). An empty ``ref`` reads as no ref.

    A null or sourceless entry is an error, never read as empty: an entry the
    refresh skipped would be silently neither added nor verified
    (vergil-project/vergil-tooling#3992).

    Raises:
        MarketplaceError: an entry, its ``source``, or one of the source's
            string fields has the wrong JSON type; an entry or its ``source``
            is null or missing; the source has no ``repo``, ``url`` or
            ``path``; or a ``github`` source has no ``repo``.
    """
    entries: list[tuple[str, dict[str, Any]]] = []
    for name, spec in _section(settings, "extraKnownMarketplaces").items():
        where = f"settings.json extraKnownMarketplaces.{name}"
        if spec is None:
            msg = f"{where} is null"
            raise MarketplaceError(msg)
        if not isinstance(spec, dict):
            msg = f"{where} is not a JSON object"
            raise MarketplaceError(msg)
        src = spec.get("source")
        if src is None:
            msg = f"{where} has no source"
            raise MarketplaceError(msg)
        if not isinstance(src, dict):
            msg = f"{where}.source is not a JSON object"
            raise MarketplaceError(msg)
        for field in _SOURCE_STRINGS:
            if src.get(field) is not None and not isinstance(src[field], str):
                msg = f"{where}.source.{field} is not a string"
                raise MarketplaceError(msg)
        if src.get("source") == "github" and not src.get("repo"):
            msg = f"{where}.source is a github source with no repo"
            raise MarketplaceError(msg)
        if not (src.get("repo") or src.get("url") or src.get("path")):
            msg = f"{where}.source has no repo, url or path"
            raise MarketplaceError(msg)
        entries.append((name, {**src, "ref": src.get("ref") or None}))
    return entries


def declared_marketplaces(settings: dict[str, Any]) -> list[Declared]:
    """Return the GitHub marketplaces ``extraKnownMarketplaces`` declares.

    Only a ``github`` source is returned (it always has a ``repo``; one
    without is an error): that is the source shape whose registration
    ``marketplace list --json`` reports as a repo and ref, so it is the one
    the refresh can verify. An empty ``ref`` reads as no ref, as it does for
    the add.

    Raises:
        MarketplaceError: ``extraKnownMarketplaces`` has the wrong shape.
    """
    declared: list[Declared] = []
    for name, src in _declared_sources(settings):
        if src.get("source") != "github":
            continue
        declared.append(Declared(name, src["repo"], src["ref"]))
    return declared


def declared_git_marketplaces(settings: dict[str, Any]) -> list[DeclaredGit]:
    """Return the ``git`` marketplaces ``extraKnownMarketplaces`` declares.

    A ``git`` source has a ``url`` and may have a ``ref``; the vergil marketplace
    is declared this way at ``<forge origin>vergil-project/vergil-claude-plugin.git``
    (epic vergil-project/.github#2172, task 7). Claude Code's ``marketplace list
    --json`` reports such a registration as ``source: "git"`` with its ``url`` and
    ``ref`` (recorded on Claude Code 2.1.341), so :func:`verify` can check both.
    An empty ``ref`` reads as no ref, as it does for the add.

    Raises:
        MarketplaceError: ``extraKnownMarketplaces`` has the wrong shape, or a
            ``git`` source has no ``url``.
    """
    declared: list[DeclaredGit] = []
    for name, src in _declared_sources(settings):
        if src.get("source") != "git":
            continue
        if not src.get("url"):
            msg = f"settings.json extraKnownMarketplaces.{name}.source is a git source with no url"
            raise MarketplaceError(msg)
        declared.append(DeclaredGit(name, src["url"], src["ref"]))
    return declared


def _guest_forge_auth(settings: dict[str, Any]) -> str:
    """The shell prefix giving a guest's ``claude`` the forge token, or ``""`` for none.

    Claude Code clones a ``git`` marketplace with the git in its environment, so
    the guest token's extra header is passed as ``GIT_CONFIG_*`` variables the
    shell exports for that one command alone (:func:`forge_git.guest_auth_lines`):
    no token is written to any git config or settings file. Only a declared ``git``
    source on the forge's origin needs it; any other declaration gets no prefix.
    """
    origins = {
        origin
        for declared in declared_git_marketplaces(settings)
        if (origin := forge_access.origin_of(declared.url)) is not None
    }
    if not origins:
        return ""
    if len(origins) > 1:
        msg = "settings.json declares git marketplaces on more than one forge origin: " + ", ".join(
            sorted(origins)
        )
        raise MarketplaceError(msg)
    (origin,) = origins
    return " && ".join(forge_git.guest_auth_lines(origin))


def _enabled_plugin_ids(settings: dict[str, Any]) -> set[str]:
    """Return the plugin ids ``enabledPlugins`` marks true.

    Declarative desired set: the authoritative list of what *should* be
    present, independent of what is installed. An enabled entry is not proof
    of an install: the Claude Code v2.1.195 changelog says only that external
    plugins enabled solely by a project ``.claude/settings.json`` need explicit
    install consent. Whether user-enabled plugins install on their own is
    still unverified (vergil-project/.github#578).

    Raises:
        MarketplaceError: ``enabledPlugins`` is not a JSON object, or one of
            its values is not a boolean.
    """
    enabled: set[str] = set()
    for pid, on in _section(settings, "enabledPlugins").items():
        if not isinstance(on, bool):
            msg = f"settings.json enabledPlugins.{pid} is not a boolean"
            raise MarketplaceError(msg)
        if on:
            enabled.add(pid)
    return enabled


def _marketplace_of(pid: str) -> str | None:
    """Return the marketplace a ``name@marketplace`` id names, or None without one."""
    return pid.split("@", 1)[1] if "@" in pid else None


def _refreshed_names(declared: list[tuple[str, dict[str, Any]]], enabled: set[str]) -> set[str]:
    """Return the marketplace names whose plugins the refresh may update.

    The declared names, plus ``claude-plugins-official`` when a plugin in
    *enabled* comes from it: the refresh then adds and updates it itself,
    from its known Anthropic source (#2029), so its catalog is refreshed.
    """
    names = {name for name, _ in declared}
    if any(_marketplace_of(pid) == _OFFICIAL_MARKETPLACE for pid in enabled):
        names.add(_OFFICIAL_MARKETPLACE)
    return names


def _check_enabled_marketplaces(
    declared: list[tuple[str, dict[str, Any]]], enabled: set[str]
) -> None:
    """Refuse an enabled plugin whose marketplace *declared* does not name.

    The refresh updates only the marketplaces it adds, so a plugin from any
    other marketplace would be updated from a catalog nobody refreshed and
    could stay stale while the refresh reports success. The fleet owns
    ``settings.json``, so it must declare every marketplace it enables a
    plugin from (vergil-project/vergil-tooling#3995). The exceptions are
    ``claude-plugins-official`` (see :func:`_refreshed_names`) and the built-in
    ``builtin`` marketplace (vergil-project/vergil-tooling#5567). An id with no
    ``@marketplace`` suffix names no marketplace, so it is not checked here.

    Raises:
        MarketplaceError: one or more enabled plugins come from an undeclared
            marketplace; the message names each plugin and its marketplace.
    """
    names = _refreshed_names(declared, enabled)
    undeclared = []
    for pid in sorted(enabled):
        market = _marketplace_of(pid)
        if market is not None and market not in names and market != _BUILTIN_MARKETPLACE:
            undeclared.append(f"{pid} (marketplace {market})")
    if undeclared:
        msg = (
            "settings.json enabledPlugins enables a plugin from a marketplace "
            "extraKnownMarketplaces does not declare: " + ", ".join(undeclared)
        )
        raise MarketplaceError(msg)


def _check_enabled_installs(settings: dict[str, Any], entries: list[dict[str, Any]]) -> None:
    """Refuse an install the listing reports enabled from an unrefreshed marketplace.

    ``claude plugin list --json`` can report an install as enabled that
    ``settings.json`` does not enable (a project-scope install enabled by a
    project's own settings, say). The refresh updates every enabled install,
    so one whose marketplace ``settings.json`` does not declare would be
    updated from a catalog nobody refreshed. The fleet owns this config, so
    such stray state is a fatal error, never left to a stale catalog
    (vergil-project/vergil-tooling#3995). ``claude-plugins-official`` counts
    only when the refresh refreshed it, that is when ``settings.json``
    declares it or enables a plugin from it. Installs from the built-in
    ``builtin`` marketplace are Claude Code's own and are never checked
    (vergil-project/vergil-tooling#5567).

    Raises:
        MarketplaceError: one or more enabled installs come from such a
            marketplace; the message names each install, by id and scope,
            and its marketplace.
    """
    names = _refreshed_names(_declared_sources(settings), _enabled_plugin_ids(settings))
    undeclared = []
    for entry in sorted(entries, key=_plugin_entry_label):
        market = _marketplace_of(entry["id"])
        if (
            entry.get("enabled")
            and market is not None
            and market not in names
            and market != _BUILTIN_MARKETPLACE
        ):
            undeclared.append(f"{_plugin_entry_label(entry)} (marketplace {market})")
    if undeclared:
        msg = (
            "claude plugin list --json reports an enabled install from a marketplace "
            "settings.json extraKnownMarketplaces does not declare: " + ", ".join(undeclared)
        )
        raise MarketplaceError(msg)


def validate_settings(settings: dict[str, Any]) -> None:
    """Check *settings* is what the refresh reads, before any ``claude`` call.

    Runs the same ``extraKnownMarketplaces`` and ``enabledPlugins`` checks the
    refresh runs, so a caller (``vrg-vm update``) can reject a misshapen or
    incomplete file before copying it anywhere.

    Raises:
        MarketplaceError: either section has the wrong shape, or an enabled
            plugin comes from an undeclared marketplace.
    """
    _check_enabled_marketplaces(_declared_sources(settings), _enabled_plugin_ids(settings))


def _marketplace_adds(settings: dict[str, Any]) -> list[tuple[str, str]]:
    """Return ``(marketplace name, quoted add-arg)`` for each marketplace to add.

    Primarily the ``extraKnownMarketplaces`` entries (each ``source`` -> an
    add-arg: ``owner/repo[@ref]``, a URL ``[#ref]``, or a path). Headless
    ``claude plugin marketplace update``/``list`` do NOT register these on a
    fresh box (#2021); only ``marketplace add <source>`` clones the catalog.
    Each declared value is quoted on its own, so ``repo@ref`` stays one shell
    word.

    Hardening (#2029): an enabled plugin of the built-in
    ``claude-plugins-official``, which the settings do not always declare,
    gets that marketplace added from its Anthropic repo. An enabled plugin of
    any other undeclared marketplace is an error, raised here before any
    ``claude`` call (vergil-project/vergil-tooling#3995).

    Raises:
        MarketplaceError: the settings have the wrong shape, or an enabled
            plugin comes from an undeclared marketplace.
    """
    declared = _declared_sources(settings)
    enabled = _enabled_plugin_ids(settings)
    _check_enabled_marketplaces(declared, enabled)
    extra = {name for name, _ in declared}
    adds: list[tuple[str, str]] = []
    for name, src in declared:
        # #3751: keep a declared `ref`. Claude Code refuses an add whose source
        # does not match the extraKnownMarketplaces entry (failureCode
        # "declared"). A github repo pins with `@ref` (the form `marketplace
        # list` shows); a git URL pins with `#ref` (Claude Code docs, "Add a
        # marketplace"). A path has no ref. `_declared_sources` guarantees one
        # of repo, url or path (#3992).
        ref = src["ref"]
        if src.get("repo"):
            base, sep = src["repo"], "@"
        elif src.get("url"):
            base, sep = src["url"], "#"
        else:
            base, sep = src["path"], ""
        arg = shlex.quote(base)
        if ref and sep:
            arg = f"{arg}{sep}{shlex.quote(ref)}"
        adds.append((name, arg))
    official = (_OFFICIAL_MARKETPLACE, _OFFICIAL_MARKETPLACE_SOURCE)
    for pid in enabled:
        if "@" not in pid:
            continue
        market = pid.split("@", 1)[1]
        if market in extra:
            continue
        # Deduplicate on the source, as before the move: the official repo
        # declared under another name is already added.
        if market == _OFFICIAL_MARKETPLACE and official[1] not in {arg for _, arg in adds}:
            adds.append(official)
    return adds


def registered_marketplaces(run: Run, prefix: str) -> dict[str, tuple[str | None, str | None]]:
    """Return each registered marketplace's ``(repo, ref)``, by name.

    Read from ``claude plugin marketplace list --json``, whose entries carry
    ``name``, ``repo`` and ``ref`` (the shape recorded by
    vergil-project/vergil-tooling#3850). A missing ``repo`` or ``ref`` reads
    as ``None``; a ``git`` source has no ``repo`` (it reports a ``url``, which
    :func:`verify` reads).

    Raises:
        MarketplaceError: the output is not a JSON list of objects that each
            carry a string ``name``.
    """
    return {
        name: (entry.get("repo"), entry.get("ref"))
        for name, entry in _registered_entries(run, prefix).items()
    }


def _registered_entries(run: Run, prefix: str) -> dict[str, dict[str, Any]]:
    """Return each registered marketplace's whole ``list --json`` entry, by name."""
    result = _run_reported(run, prefix, "claude plugin marketplace list --json")
    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        msg = f"claude plugin marketplace list --json printed invalid JSON: {exc}"
        raise MarketplaceError(msg) from exc
    if not isinstance(data, list):
        msg = f"claude plugin marketplace list --json printed {type(data).__name__}, not a list"
        raise MarketplaceError(msg)
    registered: dict[str, dict[str, Any]] = {}
    for entry in data:
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
            msg = f"claude plugin marketplace list --json has an entry without a name: {entry!r}"
            raise MarketplaceError(msg)
        registered[entry["name"]] = entry
    return registered


def _describe(repo: str | None, ref: str | None) -> str:
    return f"repo {repo or '(none)'} ref {ref or '(none)'}"


def _describe_git(url: str | None, ref: str | None) -> str:
    return f"git url {url or '(none)'} ref {ref or '(none)'}"


def verify(run: Run, settings: dict[str, Any], prefix: str) -> list[str]:
    """Check each declared GitHub or ``git`` marketplace is registered as declared.

    A ``github`` declaration is checked at its repo and ref. A ``git`` declaration
    (the vergil marketplace at the forge) is checked at its ``url`` and ``ref``,
    and must be registered as a ``git`` source: a name registered as a GitHub
    repo is a mismatch. Returns one ``marketplace:<name>`` label per declared
    marketplace that is not registered, or whose registration differs from the
    declared one. A registration with no ``ref`` differs from a declared ref.

    Raises:
        MarketplaceError: ``marketplace list --json`` is malformed.
    """
    declared = declared_marketplaces(settings)
    declared_git = declared_git_marketplaces(settings)
    if not declared and not declared_git:
        return []
    registered = _registered_entries(run, prefix)
    failures: list[str] = []
    for want in declared:
        label = f"marketplace:{want.name}"
        if want.name not in registered:
            print(f"ERROR: {label} is declared but not registered", file=sys.stderr)
            failures.append(label)
            continue
        entry = registered[want.name]
        repo, ref = entry.get("repo"), entry.get("ref")
        if (repo, ref) != (want.repo, want.ref):
            print(
                f"ERROR: {label} is registered at {_describe(repo, ref)}, "
                f"but settings.json declares {_describe(want.repo, want.ref)}",
                file=sys.stderr,
            )
            failures.append(label)
    for want_git in declared_git:
        label = f"marketplace:{want_git.name}"
        if want_git.name not in registered:
            print(f"ERROR: {label} is declared but not registered", file=sys.stderr)
            failures.append(label)
            continue
        entry = registered[want_git.name]
        url, ref = entry.get("url"), entry.get("ref")
        for field, value in (("url", url), ("ref", ref)):
            if value is not None and not isinstance(value, str):
                msg = (
                    f"claude plugin marketplace list --json entry {want_git.name!r} has a "
                    f"{field} that is not a string: {value!r}"
                )
                raise MarketplaceError(msg)
        if entry.get("source") != "git" or (url, ref) != (want_git.url, want_git.ref):
            print(
                f"ERROR: {label} is registered at "
                f"{_describe_git(url, ref)} (source {entry.get('source') or '(none)'}), "
                f"but settings.json declares {_describe_git(want_git.url, want_git.ref)}",
                file=sys.stderr,
            )
            failures.append(label)
    return failures


def _plugin_entry_label(entry: dict[str, Any]) -> str:
    """Name one install entry by id, scope and (for a project install) project."""
    scope = entry.get("scope", "user")
    if scope in _PROJECT_SCOPES:
        project = entry.get("projectPath") or "<no projectPath>"
        return f"{entry['id']} ({scope}: {project})"
    return f"{entry['id']} ({scope})"


def _update_plugin_entry(run: Run, entry: dict[str, Any], prefix: str) -> str | None:
    """Update one install entry at its own scope; return a failure label or None.

    A project-scoped entry runs from inside its projectPath. If that directory
    no longer exists, ``cd`` fails and the entry is reported as a failure
    naming its scope and project, never skipped. A project-scoped entry with
    no projectPath cannot be targeted at all (running it from the home
    directory would update the wrong project), so it is reported as a failure
    without running anything.
    """
    pid = entry["id"]
    scope = entry.get("scope", "user")
    label = _plugin_entry_label(entry)
    print(f"    update {label}...")
    update = f"claude plugin update {shlex.quote(pid)} --scope {shlex.quote(scope)}"
    if scope in _PROJECT_SCOPES:
        project = entry.get("projectPath")
        if not project:
            print(f"ERROR: {label}: no projectPath to update it in", file=sys.stderr)
            return label
        update = f"cd {shlex.quote(project)} && {update}"
    try:
        run(*shell(prefix, update))
    except subprocess.CalledProcessError as exc:
        _report(f"update {label}", exc)
        return label
    return None


# The install-entry fields the refresh reads, and the JSON type each must have
# when present (`id` is checked on its own, since it is required).
_INSTALL_FIELD_TYPES: tuple[tuple[str, type], ...] = (
    ("scope", str),
    ("projectPath", str),
    ("enabled", bool),
)


def _installed_entries(run: Run, prefix: str) -> list[dict[str, Any]]:
    """Return ``claude plugin list --json``: one entry per install.

    Raises:
        MarketplaceError: the output is not a JSON list of objects that each
            carry a string ``id``, or an entry's ``scope`` or ``projectPath``
            is present but not a string, or its ``enabled`` is present but not
            a boolean.
    """
    listing = _run_reported(run, prefix, "claude plugin list --json")
    try:
        entries = json.loads(listing.stdout)
    except json.JSONDecodeError as exc:
        msg = f"claude plugin list --json printed invalid JSON: {exc}"
        raise MarketplaceError(msg) from exc
    if not isinstance(entries, list) or not all(
        isinstance(e, dict) and isinstance(e.get("id"), str) for e in entries
    ):
        msg = "claude plugin list --json is not a list of objects that each carry an id"
        raise MarketplaceError(msg)
    for entry in entries:
        for field, kind in _INSTALL_FIELD_TYPES:
            if field in entry and not isinstance(entry[field], kind):
                msg = (
                    f"claude plugin list --json entry {entry['id']!r} has a "
                    f"{field} that is not a {kind.__name__}: {entry[field]!r}"
                )
                raise MarketplaceError(msg)
    return entries


def update_installed_plugins(run: Run, settings: dict[str, Any], prefix: str) -> list[str]:
    """Update every install of an enabled plugin and install enabled-but-missing ids.

    `claude plugin install`/`update` have no bulk form: each takes a specific
    id and honours a scope. ``claude plugin list --json`` has one entry per
    install, so one id can appear at user scope and again at project scope for
    each project (#3764). Every install entry is updated at its own scope; a
    project-scope entry is updated from inside its ``projectPath``. An enabled
    id with no **user-scope** install entry is installed at user scope, even
    when it has a project- or local-scope install: *settings* is the user
    settings.json, and the user file owns plugin installation, so a project
    install never stands in for the user one (#3836). An entry with no
    ``scope`` reads as user scope, as in the update.

    Installs from the built-in ``builtin`` marketplace are skipped: they are
    neither checked, updated nor installed, and one line names them
    (vergil-project/vergil-tooling#5567).

    Best-effort across the set: one failure does not block the others.
    Returns the failure labels, naming each entry's scope and project.

    Raises:
        MarketplaceError: the listing is malformed, or it reports an enabled
            install from a marketplace *settings* does not declare (see
            :func:`_check_enabled_installs`). Either is raised before any
            update or install runs.
    """
    failures: list[str] = []
    # A built-in (`@builtin`) id is Claude Code's own: never installed (#5567).
    desired = {
        pid for pid in _enabled_plugin_ids(settings) if _marketplace_of(pid) != _BUILTIN_MARKETPLACE
    }
    # One entry per INSTALL, not per id (#3764): never key by id.
    listing = _installed_entries(run, prefix)
    builtin = [e for e in listing if _marketplace_of(e["id"]) == _BUILTIN_MARKETPLACE]
    if builtin:
        names = ", ".join(_plugin_entry_label(e) for e in sorted(builtin, key=_plugin_entry_label))
        print(f"    skip built-in plugins (not checked or updated): {names}")
    entries = [e for e in listing if _marketplace_of(e["id"]) != _BUILTIN_MARKETPLACE]
    # Before any update: an enabled install from a marketplace the refresh did
    # not refresh is fatal (#3995).
    _check_enabled_installs(settings, entries)
    user_installed_ids = {e["id"] for e in entries if e.get("scope", "user") == "user"}

    # Refresh every install of a declared-enabled id, plus any install that is
    # itself enabled (the pre-#2006 behaviour), each at its own scope/project.
    updates = [e for e in entries if e["id"] in desired or e.get("enabled")]
    for entry in sorted(updates, key=_plugin_entry_label):
        failure = _update_plugin_entry(run, entry, prefix)
        if failure:
            failures.append(failure)

    for pid in sorted(desired - user_installed_ids):
        label = f"{pid} (user)"
        print(f"    install {label}...")
        try:
            run(*shell(prefix, f"claude plugin install {shlex.quote(pid)} --scope user"))
        except subprocess.CalledProcessError as exc:
            _report(f"install {label}", exc)
            failures.append(label)
    return failures


def refresh(run: Run, settings: dict[str, Any], prefix: str, *, guest: bool = False) -> list[str]:
    """Re-add and update each declared marketplace, update the installs, then verify.

    The re-add at the declared ref is what switches a registered marketplace
    to a new ref (spec §6). Each added marketplace (see
    :func:`_marketplace_adds`) is then updated by name, so any other
    registered marketplace is never touched and cannot fail the refresh
    (vergil-project/vergil-tooling#3879). A failed add or update is labelled
    ``marketplace:<name>``. Returns every failure label, the verification's
    included; an empty list means the refresh succeeded and every declared
    GitHub or ``git`` marketplace is registered at its declared source and ref.

    A ``git`` marketplace on the forge (epic vergil-project/.github#2172, task 7)
    is cloned by Claude Code with the machine's forge credential. *guest* says
    *run* runs inside an agent VM: then each ``claude`` command is run with the
    guest token's extra header in its own environment (``GIT_CONFIG_*``,
    exported for that command alone, the token read from its file when it runs).
    On the host (*guest* false) nothing is added, so the human's own credential
    helper answers. No token is written to any git config or settings file.

    Raises:
        MarketplaceError: the settings are misshapen or enable a plugin from
            an undeclared marketplace (raised before any ``claude`` call),
            ``claude plugin list --json`` reports an enabled install from a
            marketplace the settings do not declare (raised before any plugin
            update), a ``list --json`` output is malformed, or a
            ``list --json`` step raised after an earlier step had already
            failed. Then the message names the step's error and every earlier
            failure label, and the error is chained from the step's exception
            (vergil-project/vergil-tooling#3989).
        subprocess.CalledProcessError: a ``list --json`` command failed, so
            the state could not be read at all, and no earlier step had failed.
    """
    failures: list[str] = []
    adds = _marketplace_adds(settings)
    auth = _guest_forge_auth(settings) if guest else ""
    if auth:
        prefix = f"{prefix} && {auth}" if prefix else auth
    for name, source in adds:
        print(f"    registering marketplace {source}...")
        try:
            run(*shell(prefix, f"claude plugin marketplace add {source}"))
        except subprocess.CalledProcessError as exc:
            _report(f"marketplace add {source}", exc)
            failures.append(f"marketplace:{name}")
    for name, _ in adds:
        print(f"    updating marketplace {name}...")
        try:
            run(*shell(prefix, f"claude plugin marketplace update {shlex.quote(name)}"))
        except subprocess.CalledProcessError as exc:
            _report(f"marketplace update {name}", exc)
            failures.append(f"marketplace:{name}")
    try:
        failures.extend(update_installed_plugins(run, settings, prefix))
        failures.extend(verify(run, settings, prefix))
    except (MarketplaceError, subprocess.CalledProcessError) as exc:
        if not failures:
            raise
        # The caller prints this error, never the list it did not receive, so
        # the earlier failures go into its message (#3989).
        earlier = ", ".join(dict.fromkeys(failures))
        msg = f"{type(exc).__name__}: {exc}; failed before it: {earlier}"
        raise MarketplaceError(msg) from exc
    # A marketplace whose add failed usually fails its update and verification
    # too; all carry the same `marketplace:<name>` label, so it is named once.
    return list(dict.fromkeys(failures))
