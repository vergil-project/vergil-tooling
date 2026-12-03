"""In-VM resolver for ``vrg-vm session``.

Runs **inside** the identity VM (vergil-tooling is installed there). It reads the
VM-local roster (``~/.claude/sessions/*.json``) and the shared transcripts
(``~/.claude/projects/*/*.jsonl``), classifies the sessions for an identity +
workspace path, applies the slot-selection rules, and execs Claude Code. In
``--list-json`` mode it instead emits every named session's state for the host's
``vrg-vm list --sessions``.

Reading the store from inside the VM is what makes detection correct: the roster
is VM-local, so every ``pid`` belongs to this VM and liveness is checkable here.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from vergil_tooling.lib import epics
from vergil_tooling.lib.cli import cli_main
from vergil_tooling.lib.process import exec_replace
from vergil_tooling.lib.session import (
    Create,
    Decision,
    LabelSpec,
    Refuse,
    build_slots,
    make_label_name,
    parse_name,
    plan_session,
    validate_instance,
    validate_label,
)
from vergil_tooling.lib.session_store import (
    AmbiguousSessionError,
    ScrapeStore,
    SessionInfo,
    SessionStore,
)


@cli_main
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="vrg-vm-resolve-session")
    parser.add_argument("--identity")
    parser.add_argument("--path")
    parser.add_argument("--fresh", action="store_true")
    parser.add_argument("--resume-name", dest="resume_name", default=None)
    parser.add_argument("--label", dest="label", default=None)
    parser.add_argument("--instance", dest="instance", default=None)
    parser.add_argument("--list-json", action="store_true", dest="list_json")
    parser.add_argument("extra", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)

    if args.list_json:
        return list_json()

    if not args.identity or not args.path:
        print("ERROR: --identity and --path are required", file=sys.stderr)
        return 1

    extra = args.extra
    if extra and extra[0] == "--":
        extra = extra[1:]
    return resolve(
        args.identity,
        args.path,
        args.fresh,
        extra,
        args.resume_name,
        args.label,
        args.instance,
    )


def _claude_dir() -> Path:
    return Path.home() / ".claude"


def _project_slug(cwd: str) -> str:
    """Encode a cwd into Claude's project-slug form.

    Claude stores each session's transcript under
    ``~/.claude/projects/<slug>/`` where ``<slug>`` is the cwd with every
    non-alphanumeric character (slashes, dots, etc.) replaced by ``-`` — the
    same directory ``claude --resume`` searches.
    """
    return "".join(c if c.isalnum() else "-" for c in cwd)


# Transcript event types that carry a session name, mapped to their value
# field. Claude Code originally wrote ``agent-name`` events and renamed them
# to ``custom-title`` (~2.1.16x); both forms must be read.
_NAME_EVENT_FIELDS = {"agent-name": "agentName", "custom-title": "customTitle"}


def _name_from_line(raw: bytes) -> str | None:
    """Extract a session-name value from one transcript line, or ``None``.

    A line names the session only if it is a JSON object whose ``type`` is a
    recognized naming event (``agent-name``/``custom-title``) carrying a string
    value in the matching field. The cheap substring guard skips the JSON parse
    for the overwhelming majority of lines (ordinary turns) that cannot name.
    """
    line = raw.strip()
    if not line or (b'"agent-name"' not in line and b'"custom-title"' not in line):
        return None
    try:
        entry = json.loads(line)
    except json.JSONDecodeError:
        return None
    event_type = entry.get("type")
    if not isinstance(event_type, str):
        return None
    field = _NAME_EVENT_FIELDS.get(event_type)
    if field is None:
        return None
    value = entry.get(field)
    return value if isinstance(value, str) else None


def _last_session_name_from(fh: BinaryIO) -> str | None:
    """Return the last session-name value in an open transcript, or ``None``.

    The last naming event in file order wins, regardless of which of the two
    event types (``agent-name`` or ``custom-title``) carries it. The file is
    read end-first in blocks and the scan stops at the first naming event seen
    from the end — which is the last in file order — so a large transcript need
    not be read in full. This matters because the resume path runs this for
    every transcript in a project slug, and that history accumulates on a
    persistent volume across VM rebuilds; a full forward read of all of it is
    what stalls reconnect before Claude starts. A failed read raises
    :class:`OSError`.
    """
    fh.seek(0, 2)
    pos = fh.tell()
    block = 64 * 1024
    data = b""
    while pos > 0:
        step = min(block, pos)
        pos -= step
        fh.seek(pos)
        data = fh.read(step) + data
        lines = data.split(b"\n")
        data = lines[0] if pos > 0 else b""
        candidates = lines[1:] if pos > 0 else lines
        for raw in reversed(candidates):
            name = _name_from_line(raw)
            if name is not None:
                return name
    return None


def _last_session_name(transcript: Path) -> str | None:
    """Return the last session-name value in a transcript, or ``None`` when it has none.

    A transcript that cannot be read raises :class:`OSError`: an unreadable file
    is not the same as one that names no session, and a caller that took it for
    one would act on a wrong name. A transcript that is absent is the one
    exception and gives ``None``: callers ask after sessions a roster or a
    reservation names before claude has written a transcript.
    """
    try:
        with transcript.open("rb") as fh:
            return _last_session_name_from(fh)
    except FileNotFoundError:
        return None


def name_by_session(projects_dir: Path, slug: str | None = None) -> dict[str, str]:
    """Map session id (transcript stem) to its current name.

    With ``slug`` set, only that one project slug's transcripts are read — the
    scoping ``claude --resume`` itself uses. Without it, every slug is scanned.
    """
    result: dict[str, str] = {}
    if not projects_dir.is_dir():
        return result
    pattern = f"{slug}/*.jsonl" if slug is not None else "*/*.jsonl"
    for transcript in sorted(projects_dir.glob(pattern)):
        name = _last_session_name(transcript)
        if name is not None:
            result[transcript.stem] = name
    return result


def _parse_ts(value: object) -> float | None:
    """Parse an ISO-8601 (``Z`` or offset) timestamp string to epoch seconds."""
    if not isinstance(value, str):
        return None
    try:
        return datetime.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _line_timestamp(raw: bytes) -> float | None:
    """The epoch seconds of one transcript line's ``timestamp``, or ``None``."""
    line = raw.strip()
    if not line or b'"timestamp"' not in line:
        return None
    try:
        entry = json.loads(line)
    except json.JSONDecodeError:
        return None
    if not isinstance(entry, dict):
        return None
    return _parse_ts(entry.get("timestamp"))


def _last_activity_from(fh: BinaryIO) -> float | None:
    """Epoch seconds of the last *timestamped* entry of an open transcript.

    Reads the file end-first in chunks so large transcripts stay cheap, scanning
    backward for the most recent line that carries a ``timestamp``. A failed read
    raises :class:`OSError`.
    """
    fh.seek(0, 2)
    pos = fh.tell()
    block = 64 * 1024
    data = b""
    while pos > 0:
        step = min(block, pos)
        pos -= step
        fh.seek(pos)
        data = fh.read(step) + data
        lines = data.split(b"\n")
        data = lines[0] if pos > 0 else b""
        candidates = lines[1:] if pos > 0 else lines
        for raw in reversed(candidates):
            ts = _line_timestamp(raw)
            if ts is not None:
                return ts
    return None


def _first_activity_from(fh: BinaryIO) -> float | None:
    """Epoch seconds of the first *timestamped* entry of an open transcript, or ``None``."""
    fh.seek(0)
    for raw in fh:
        ts = _line_timestamp(raw)
        if ts is not None:
            return ts
    return None


def _last_activity(transcript: Path) -> float | None:
    """Epoch seconds of the last timestamped entry; ``None`` when it has none.

    A transcript that cannot be read raises :class:`OSError`, so ``None`` means
    a transcript that holds no timestamped line, or one that is absent (callers
    ask after sessions a roster names before claude has written a transcript).
    """
    try:
        with transcript.open("rb") as fh:
            return _last_activity_from(fh)
    except FileNotFoundError:
        return None


def transcript_cwd(transcript: Path) -> str | None:
    """The working directory a session ran in, from its transcript, or ``None``.

    Every substantive transcript entry records the ``cwd`` it executed in. The
    first one found (read forward and bounded — a leading ``summary`` entry
    carries none, but the first real turn does) is authoritative and stable for
    the session, so a large transcript need not be read in full. This is what
    lets the seam report a cwd for an *idle* session absent from the live roster,
    so ``--resume`` can derive its memory slug from the resolved session (#2607).
    """
    try:
        with transcript.open("rb") as fh:
            for _ in range(200):
                raw = fh.readline()
                if not raw:
                    break
                line = raw.strip()
                if not line or b'"cwd"' not in line:
                    continue
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                cwd = entry.get("cwd")
                if isinstance(cwd, str) and cwd:
                    return cwd
    except OSError:
        return None
    return None


def read_roster(sessions_dir: Path) -> list[dict[str, object]]:
    """Read the VM-local roster files into a list of dicts."""
    entries: list[dict[str, object]] = []
    if not sessions_dir.is_dir():
        return entries
    for path in sorted(sessions_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text())
        except OSError, json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            entries.append(data)
    return entries


def _parse_starttime(stat: str) -> str | None:
    """Extract field 22 (starttime) from a ``/proc/<pid>/stat`` string.

    The comm field (field 2) may contain spaces and parentheses, so everything
    after the final ``)`` is parsed positionally: state is the first token
    (field 3), making starttime index 19 in that tail.
    """
    try:
        tail = stat.rsplit(")", 1)[1].split()
    except IndexError:
        return None
    if len(tail) <= 19:
        return None
    return tail[19]


def _proc_start(pid: int) -> str | None:
    """Process start time for ``pid``, or ``None`` if it does not exist."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    return _parse_starttime(stat)


def _is_live(pid: int, proc_start: object) -> bool:
    """True if ``pid`` is alive and (when known) matches ``proc_start``."""
    actual = _proc_start(pid)
    if actual is None:
        return False
    if proc_start is None:
        return True
    return str(proc_start) == actual


def active_session_ids(roster: list[dict[str, object]]) -> set[str]:
    """Session ids whose roster ``pid`` is live (PID-reuse safe)."""
    out: set[str] = set()
    for entry in roster:
        pid = entry.get("pid")
        session_id = entry.get("sessionId")
        if not isinstance(pid, int) or not isinstance(session_id, str):
            continue
        if _is_live(pid, entry.get("procStart")):
            out.add(session_id)
    return out


def projects_glob(projects_dir: Path, session_id: str) -> Path:
    """Path to a session's transcript (``<slug>/<sessionId>.jsonl``)."""
    matches = sorted(projects_dir.glob(f"*/{session_id}.jsonl"))
    return matches[0] if matches else projects_dir / f"{session_id}.jsonl"


def _roster_updated_at(roster: list[dict[str, object]]) -> dict[str, float]:
    """Map session id to last-active epoch seconds from roster ``updatedAt`` (ms)."""
    out: dict[str, float] = {}
    for entry in roster:
        sid = entry.get("sessionId")
        upd = entry.get("updatedAt")
        if isinstance(sid, str) and isinstance(upd, (int, float)):
            out[sid] = float(upd) / 1000.0
    return out


def roster_names(roster: list[dict[str, object]]) -> dict[str, str]:
    """Map session id to its roster ``name`` (authoritative for live sessions).

    The roster records each live session's current name directly, so a session
    that has not yet written a naming event to its transcript — e.g. a freshly
    created session with no turns, hence no transcript at all — is still named
    here. Transcript names, by contrast, only cover sessions that have run.
    """
    out: dict[str, str] = {}
    for entry in roster:
        sid = entry.get("sessionId")
        name = entry.get("name")
        if isinstance(sid, str) and isinstance(name, str):
            out[sid] = name
    return out


def _store(slug: str | None = None) -> ScrapeStore:
    """Build the ``SessionStore`` backend the resolver enumerates/resolves through.

    A single seam constructor so every resolver path (state read, label
    uniqueness check) goes through the same backend — and tests can substitute a
    fake store by patching this one function.
    """
    return ScrapeStore(_claude_dir(), slug)


def _read_state(
    slug: str | None = None,
) -> tuple[dict[str, str], set[str], dict[str, float]]:
    """Enumerate sessions through the ``SessionStore`` seam.

    The transcript/roster scrape now lives behind :class:`ScrapeStore`; this
    adapter collapses the seam's :class:`SessionInfo` rows back into the
    ``(name_by_session, active_ids, last_active)`` tuple the slot machinery still
    consumes. A ``name=None`` row (a live-but-unnamed session) contributes to the
    active set and last-activity map but not to the name map — exactly as the
    prior direct read did.
    """
    rows = _store(slug).list_sessions()
    names = {row.session_id: row.name for row in rows if row.name is not None}
    active = {row.session_id for row in rows if row.active}
    last_active = {row.session_id: row.last_active for row in rows if row.last_active is not None}
    return names, active, last_active


def _exec_claude(args: list[str]) -> int:
    exec_replace("claude", ["claude", *args])
    return 0  # reached only when execvp is stubbed (tests)


def _new_session_id() -> str:
    """A fresh session id to pin a created session to via ``claude --session-id``.

    Minting the id here — rather than letting claude choose it — is what lets the
    ``--label`` create path reserve the name against this exact id *before* exec
    (#2654), so the reservation and the session claude adopts are the same row. A
    seam so tests can pin it deterministically (mirrors :func:`_now_stamp`).
    """
    return str(uuid.uuid4())


def _note(message: str) -> None:
    print(message, file=sys.stderr)


def _execute(action: Decision, extra: list[str], session_id: str | None = None) -> int:
    """Carry out a ``--fresh`` plan action.

    With ``--slot`` and the auto-resume-most-recent default gone (#2607), the only
    actions that still reach here are ``Create`` (``--fresh`` creating a fresh
    session in the target slot) and ``Refuse`` (``--fresh`` over a live or
    exhausted slot). Exact-name attach (``--resume``) resolves through the seam in
    :func:`_resume_by_name`, not here.

    ``session_id`` pins the created session to a specific id via ``--session-id``.
    The ``--label`` create paths pass the id they reserved the name against (#2654)
    so the reservation and the real session are one; the legacy slot ``Create`` path
    passes ``None`` and keeps letting claude mint the id.
    """
    if isinstance(action, Refuse):
        print(f"ERROR: {action.message}", file=sys.stderr)
        return 1
    if isinstance(action, Create):
        _note(f"Creating session {action.name}")
        prefix = ["--session-id", session_id] if session_id is not None else []
        return _exec_claude([*prefix, "-n", action.name, *extra])
    # Resume was the other slot-selection outcome; it is not reachable now that
    # selection is by exact name. Guard loudly rather than mis-exec.
    raise RuntimeError(f"unexpected session action {type(action).__name__}")  # pragma: no cover


def _resolve_or_exit(store: SessionStore, name: str) -> SessionInfo | None:
    """Resolve ``name`` through the seam, aborting loudly on ambiguity."""
    try:
        return store.resolve_name(name)
    except AmbiguousSessionError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


def plan_resume(store: SessionStore, name: str) -> SessionInfo:
    """Resolve an exact session name to the session to resume, via the seam.

    Delegates to ``store.resolve_name`` and applies the fail-loud contract of
    exact-name attach (#2607): a name that resolves to **no** visible session and
    a name that resolves to **two or more co-equal live** sessions both abort with
    a nonzero exit and an actionable message — the resolver never guesses which
    session the caller meant. On success the resolved :class:`SessionInfo` carries
    both the session id (for ``--resume``) and the cwd (for memory-slug parity).
    """
    info = _resolve_or_exit(store, name)
    if info is None:
        print(f"ERROR: no session named {name!r} — create it with --label", file=sys.stderr)
        raise SystemExit(1)
    return info


def adopt_legacy(store: SessionStore, name: str, legacy_name: str) -> SessionInfo | None:
    """Rename a pre-instance ``label:workspace`` session to its instance-qualified name.

    Sessions created before named instances carried a ``:<instance>`` field
    (#3066) still hold the two-field ``legacy_name``. When ``name`` (the
    three-field form) resolves to nothing but ``legacy_name`` does, that session is
    renamed to ``name`` through the supported ``store.rename`` (history kept) and
    returned so the caller attaches to it. ``None`` means there is nothing to adopt:
    either ``name`` already exists (it wins; the legacy session is left untouched)
    or no legacy session exists either. Ambiguity on either name fails loud.

    A reservation-only legacy session (never materialized) has no transcript to
    rename; its launch at ``--session-id <id> -n <name>`` names it instead.
    """
    if _resolve_or_exit(store, name) is not None:
        return None
    legacy = _resolve_or_exit(store, legacy_name)
    if legacy is None:
        return None
    if legacy.materialized:
        store.rename(legacy.session_id, name)
    _note(f"Renamed legacy session {legacy_name} -> {name}")
    return legacy


def _name_mismatch(resume_name: str, field: str, named: str | None, wanted: str | None) -> None:
    """Abort when a full ``--resume`` name disagrees with the command line."""
    print(
        f"ERROR: --resume {resume_name!r} targets {field} {named!r}, but the command "
        f"line names {field} {wanted!r}; they must match. Pass just the bare label to "
        f"compose the name from the command line.",
        file=sys.stderr,
    )
    raise SystemExit(1)


def _compose_resume_name(resume_name: str, path: str, instance: str | None = None) -> str:
    """Resolve a ``--resume`` argument to the exact session name to attach to.

    ``--resume`` is symmetric with ``--label``: it accepts a **bare** ``<label>``
    and composes ``<label>:<workspace>[:<instance>]`` from the required workspace
    positional (``path``) and the named instance, if any. A **full**
    ``label:workspace[:instance]`` name is still accepted, but its workspace (and
    instance, when present) MUST equal the command line's; on a mismatch this
    fails loud rather than silently preferring either side. A full name is then
    recomposed with the command line's instance, so a two-field legacy name given
    with ``--name`` targets the three-field name (and is adopted by
    :func:`adopt_legacy`). A legacy ``<identity>:<NN>:<path>`` slot name (or any
    other opaque multi-colon name) keeps the old rule — its final segment is the
    workspace — and is returned unchanged.
    """
    if ":" not in resume_name:
        return make_label_name(resume_name, path, instance)
    fields = resume_name.split(":")
    if len(fields) > 3 or parse_name(resume_name) is not None:  # noqa: PLR2004
        workspace = fields[-1]
        if workspace != path:
            _name_mismatch(resume_name, "workspace", workspace, path)
        return resume_name
    label, workspace = fields[0], fields[1]
    named = fields[2] if len(fields) == 3 else None  # noqa: PLR2004
    if workspace != path:
        _name_mismatch(resume_name, "workspace", workspace, path)
    if named is not None and named != instance:
        _name_mismatch(resume_name, "instance", named, instance)
    return make_label_name(label, path, instance)


def _legacy_name(name: str, instance: str | None) -> str | None:
    """The pre-instance two-field form of an instance-qualified ``name``, if any."""
    suffix = f":{instance}"
    if instance is None or not name.endswith(suffix):
        return None
    return name.removesuffix(suffix)


def _resume_by_name(name: str, extra: list[str], legacy_name: str | None = None) -> int:
    """Attach to the session named ``name`` exactly, deriving cwd from it.

    The store is unscoped (every slug) so the name resolves globally; the bootstrap
    cwd is then taken from the resolved session's own cwd rather than any positional
    the caller passed, so Claude derives the same memory slug the session was created
    under (#2607). ``-n`` re-asserts the exact name so the prompt-box title is
    restored even when the last transcript naming event is a legacy ``agent-name``.

    A **materialized** session (claude has written its transcript) is attached with
    ``--resume <id>``. A **reservation-only** session — one that ``--label`` minted
    and named but whose id claude never persisted a conversation to, because the
    session was created and left unused (claude writes the transcript lazily) — has
    no conversation for ``--resume`` to find, so it is re-entered *at* its id with
    ``--session-id <id> -n <name>``, exactly as the create path launched it. That
    materializes the conversation under the same id and name, keeping the
    name→id binding stable, instead of failing with 'No conversation found with
    session ID: <id>' (#2669).

    ``legacy_name`` (set when resuming on a named instance) is the pre-instance
    two-field form of ``name``; when only it exists, :func:`adopt_legacy` renames
    that session to ``name`` and it is attached under the new name (#3066).
    """
    store = ScrapeStore(_claude_dir())
    adopted = adopt_legacy(store, name, legacy_name) if legacy_name is not None else None
    info = adopted if adopted is not None else plan_resume(store, name)
    if info.cwd:
        os.chdir(info.cwd)
    if info.materialized:
        _note(f"Resuming session {name}")
        return _exec_claude(["--resume", info.session_id, "-n", name, *extra])
    _note(f"Entering created-but-unused session {name}")
    return _exec_claude(["--session-id", info.session_id, "-n", name, *extra])


def _list_and_guide(slug: str) -> int:
    """No verb given: show this workspace's sessions by recency, name the two verbs.

    The old no-arg behavior — auto-resume the most-recent idle session, else create
    one — is gone (#2607). A session is now addressed explicitly: ``--label`` to
    create ``label:workspace`` (Task 2) or ``--resume`` to attach by exact name.
    Returns nonzero: no session was launched.
    """
    rows = [row for row in ScrapeStore(_claude_dir(), slug).list_sessions() if row.name is not None]
    rows.sort(key=lambda row: (row.last_active is not None, row.last_active or 0.0), reverse=True)
    if rows:
        print("Sessions for this workspace (most recent first):", file=sys.stderr)
        for row in rows:
            marker = "* " if row.active else "  "
            print(f"  {marker}{row.name}", file=sys.stderr)
    else:
        print("No sessions yet for this workspace.", file=sys.stderr)
    print(
        "\nName the session you want — choose one verb:\n"
        "  --label <label>   start a new session named <label>:<workspace>[:<instance>]\n"
        "  --resume <name>   attach to an existing session by its exact name",
        file=sys.stderr,
    )
    return 1


def _name_taken(store: SessionStore, name: str) -> bool:
    """Whether a visible session holds ``name``.

    A single match, or ambiguously many (the seam fails loud), both mean the name
    is taken — creation must never silently shadow an existing session.
    """
    try:
        return store.resolve_name(name) is not None
    except AmbiguousSessionError:
        return True


class LabelRefusedError(Exception):
    """A ``--label`` refused by its GitHub check (issue #5649); the message is the reason."""


def check_label_issue(spec: LabelSpec, org: str) -> None:
    """Check the epic issue an archived *spec* names against GitHub, before anything launches.

    Only an ``archived`` label names an issue, and it is read in ``<org>/.github``.
    ``epic-create-<M>`` must be an open issue of the planning queue: its native
    parent's kind is :data:`epics.PLANNING`. ``epic-implement-<N>`` must be an open
    development epic: its kind is :data:`epics.DEVELOPMENT_KIND`. Any other label
    passes without a read. A refusal, or a read that fails, raises
    :class:`LabelRefusedError`; a failed read carries its error in the message.
    """
    if spec.cls != "archived" or spec.number is None:
        return
    ref = epics.IssueRef(owner=org, repo=".github", number=spec.number)
    try:
        if spec.kind == "epic-create":
            issue = epics.task_epic(ref)
            kind, state = issue.kind, issue.state
        else:
            found = epics.epic_kind(ref)
            kind, state = found.kind, found.state
    except Exception as exc:
        msg = f"label {spec.label!r} cannot be checked: could not read {ref.slug}: {exc}"
        raise LabelRefusedError(msg) from exc
    if spec.kind == "epic-create":
        if kind != epics.PLANNING.key:
            msg = (
                f"label {spec.label!r} needs an open issue in the planning queue, "
                f"but {ref.slug} is not one (its epic kind is {kind!r})"
            )
            raise LabelRefusedError(msg)
    elif kind != epics.DEVELOPMENT_KIND:
        msg = (
            f"label {spec.label!r} needs an open development epic, "
            f"but {ref.slug} is a {kind!r} epic"
        )
        raise LabelRefusedError(msg)
    if state != "OPEN":
        msg = f"label {spec.label!r} needs an open issue, but {ref.slug} is closed"
        raise LabelRefusedError(msg)


def _label_refusal(label: str, path: str) -> str | None:
    """Why the ``--label`` *label* must not launch in workspace *path*, or ``None`` when it may.

    The label is validated against the closed table first, then checked against GitHub
    (:func:`check_label_issue`) with the workspace's first path segment as the org.
    """
    try:
        spec = validate_label(label)
        check_label_issue(spec, path.split("/", 1)[0])
    except (ValueError, LabelRefusedError) as exc:
        return str(exc)
    return None


def _resolve_label(path: str, label: str, extra: list[str], instance: str | None = None) -> int:
    """Create a purpose-named ``label:workspace`` session, enforcing uniqueness.

    The named-creation path (``--label``): validate the label against the closed
    session label table and check its issue against GitHub (:func:`_label_refusal`),
    refusing with no reservation and no launch; compose
    ``label:workspace``, and refuse if a **visible** session already holds that
    name — creation must never silently shadow an existing session, so a collision
    (one match, or ambiguously many) is an error directing the user to ``--resume``
    it or pick another label. Otherwise reserve the name and exec ``Create``.

    The reservation (keyed by the ``--session-id`` the new session is pinned to) is
    written *before* the exec so the name is resolvable the instant this create is
    decided. That closes the registration-latency race (#2654): a rapid second
    ``--label`` for the same name sees the reservation and refuses, rather than
    racily creating a duplicate while claude has yet to write the first session's
    transcript ``custom-title`` / roster ``name``.

    On a named ``instance`` the name gains a ``:<instance>`` field, and a
    pre-instance ``label:workspace`` session also counts as a collision: creating
    beside it would leave two sessions for one purpose, so the user is directed to
    ``--resume`` it, which renames it to the instance-qualified name (#3066).
    """
    refusal = _label_refusal(label, path)
    if refusal is not None:
        print(f"ERROR: {refusal}", file=sys.stderr)
        return 1
    name = make_label_name(label, path, instance)
    store = _store(_project_slug(str(Path.cwd())))
    if _name_taken(store, name):
        print(
            f"ERROR: a session named {name!r} already exists; --resume it or pick another label",
            file=sys.stderr,
        )
        return 1
    legacy_name = _legacy_name(name, instance)
    if legacy_name is not None and _name_taken(store, legacy_name):
        print(
            f"ERROR: a pre-instance session named {legacy_name!r} already exists; "
            f"--resume {label} to rename it to {name!r}, or pick another label",
            file=sys.stderr,
        )
        return 1
    session_id = _new_session_id()
    store.reserve_name(session_id, name, str(Path.cwd()))
    return _execute(Create(name), extra, session_id)


def retired_name(name: str, stamp: str) -> str:
    """Compose the retired name for a session being replaced by ``--fresh``.

    A retired session keeps its full history under a suffixed name
    ``<name>~<stamp>``. The ``~`` separates the original name from the retire
    stamp and never appears in a live ``label:workspace`` name, so a retired name
    never collides with — nor resolves as — an active one. Nothing is deleted; the
    transcript lives on under this name (the supported retire-rename, #2609).
    """
    return f"{name}~{stamp}"


def _now_stamp() -> str:
    """A compact UTC timestamp (``YYYYMMDDThhmmssZ``) for a retired-session suffix.

    Supplied by the CLI layer so the pure planning (:func:`plan_fresh`,
    :func:`retired_name`) never reaches for the wall clock itself.
    """
    return datetime.datetime.now(tz=datetime.UTC).strftime("%Y%m%dT%H%M%SZ")


@dataclass(frozen=True)
class FreshPlan:
    """The plan for a ``--fresh --label`` launch.

    ``name`` is the clean ``label:workspace`` name to create. ``retire`` is
    ``(old_session_id, retired_name)`` when a visible session already holds
    ``name`` and must be renamed out of the way first, or ``None`` when the name
    is free (nothing to retire — a plain create).
    """

    name: str
    retire: tuple[str, str] | None


def plan_fresh(store: SessionStore, name: str, stamp: str) -> FreshPlan:
    """Plan a ``--fresh --label`` launch: retire-rename the prior session, then create.

    Resolves the prior visible session named ``name`` through the seam. If one
    exists, the plan retires it to :func:`retired_name` — carried out by the
    caller via ``store.rename`` (a *supported* rename, never a deletion) — and
    then a fresh session with the clean ``name`` is created. If no visible session
    holds the name, the plan is a plain create. Ambiguity (two co-equal live
    sessions) propagates as :class:`AmbiguousSessionError`: ``--fresh`` never
    guesses which live session to retire (fail loud).
    """
    existing = store.resolve_name(name)
    if existing is None:
        return FreshPlan(name=name, retire=None)
    return FreshPlan(name=name, retire=(existing.session_id, retired_name(name, stamp)))


def _resolve_fresh(
    path: str, label: str, stamp: str, extra: list[str], instance: str | None = None
) -> int:
    """Create a fresh ``label:workspace`` session, retiring any prior one by name.

    The ``--fresh --label`` path: validate the label against the closed session
    label table and check its issue against GitHub (:func:`_label_refusal`), so a
    refused label retires nothing and launches nothing. Then compose
    ``label:workspace``, and plan a retire-rename via the seam. A prior visible
    session of that name is renamed to ``<name>~<stamp>`` through ``store.rename``
    — a supported rename, so the transcript is never deleted — then a fresh session
    with the clean name is created. Ambiguity fails loud (never renames when it
    cannot tell which session to retire).
    """
    refusal = _label_refusal(label, path)
    if refusal is not None:
        print(f"ERROR: {refusal}", file=sys.stderr)
        return 1
    name = make_label_name(label, path, instance)
    store = _store(_project_slug(str(Path.cwd())))
    try:
        plan = plan_fresh(store, name, stamp)
    except AmbiguousSessionError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    if plan.retire is not None:
        old_session_id, retired = plan.retire
        store.rename(old_session_id, retired)
        _note(f"Retired prior session {name} -> {retired}")
    session_id = _new_session_id()
    store.reserve_name(session_id, plan.name, str(Path.cwd()))
    return _execute(Create(plan.name), extra, session_id)


def resolve(
    identity: str,
    path: str,
    fresh: bool,
    extra: list[str],
    resume_name: str | None = None,
    label: str | None = None,
    instance: str | None = None,
) -> int:
    """Attach a named session, or (no verb) list this workspace and guide.

    ``instance`` is the named VM instance (``vrg-vm session --name``). When set,
    every composed name gains a ``:<instance>`` field (``label:workspace:instance``)
    so the session title says which instance it runs on, and ``--resume`` renames a
    pre-instance ``label:workspace`` session to that name (#3066). A structurally
    invalid instance fails loud before anything is read or launched.

    ``label`` short-circuits into the named-creation path (``--label``): it
    composes and uniqueness-checks ``label:workspace`` and creates that session
    (see :func:`_resolve_label`), bypassing the slot machinery entirely. Combined
    with ``fresh`` (``--fresh --label``) it instead *retires* any prior visible
    session of that name via a supported rename and creates a fresh one in its
    place (see :func:`_resolve_fresh`) — the transcript is never deleted (#2609).

    ``resume_name`` (``--resume``) accepts a bare ``<label>`` (composed with the
    workspace positional, symmetric with ``--label``) or a full ``label:workspace``
    whose workspace segment must match the positional (see
    :func:`_compose_resume_name`); it then resolves that exact name to a session id
    through the ``SessionStore`` seam and attaches, deriving the bootstrap cwd from
    the resolved session (#2607). With no verb the recency list + the two verbs are
    printed and a nonzero code returned — there is no auto-resume-most-recent /
    auto-create default and no ``--slot``. ``fresh`` (without a ``label``) retains
    the legacy slot machinery; auto-archive and the staleness sweep are gone (#2608).
    """
    if instance is not None:
        try:
            validate_instance(instance)
        except ValueError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
    if label is not None:
        if fresh:
            return _resolve_fresh(path, label, _now_stamp(), extra, instance)
        return _resolve_label(path, label, extra, instance)
    if resume_name is not None:
        name = _compose_resume_name(resume_name, path, instance)
        return _resume_by_name(name, extra, _legacy_name(name, instance))
    slug = _project_slug(str(Path.cwd()))
    if not fresh:
        return _list_and_guide(slug)
    names, active, last_active = _read_state(slug)
    slots = build_slots(identity, path, names, active, last_active)
    action = plan_session(identity, path, slots, None, fresh)
    return _execute(action, extra)


def list_json() -> int:
    """Print every session the seam sees as JSON (for ``list --sessions``).

    Emits :class:`SessionInfo`-shaped rows straight from the store — session id,
    name (``None`` for a live-but-unnamed session), cwd, liveness, and
    last-activity. A legacy ``archived@…`` name rides through as an opaque string;
    the archive *behavior* is gone (#2608), but the seam still lists and resolves
    such a name. The host applies the recency display-filter; this only enumerates.
    """
    rows = [
        {
            "sessionId": row.session_id,
            "name": row.name,
            "cwd": row.cwd,
            "active": row.active,
            "lastActive": row.last_active,
        }
        for row in _store().list_sessions()
    ]
    print(json.dumps(rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
