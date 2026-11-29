"""A run's identity: its run directory, its ``run.json`` and its hand-off record.

Spec §5.1 and §5.2 of epic vergil-project/.github#1818. A run is one execution of the
run skill on one coordinated release task. Its identity is a
:class:`~.model.RunIdentity` (``identity`` from ``vrg-whoami``, ``host``, ``run_dir``,
``token``), and its state lives in the task's ``operational`` state directory in
the home repo's main clone, ``build/.vergil-state/operational/<N>/``.

- :func:`load_or_create` makes the run directory through
  :func:`~vergil_tooling.lib.merge_review.state.ensure_task_dir`, so every level is a
  real directory, mode 700, and a level that fails is refused. It writes
  ``run.json`` (mode 600) with a fresh token exactly once; later calls read it back.
- :func:`load_or_create_in` is the same, named by the run directory: ``vrg-repo-owner
  take`` uses it, so a take creates the run's identity when ``run.json`` is absent,
  and reads it when present. A run directory whose levels fail the same checks is
  refused, never used or repaired.
- :func:`current` reads the identity of an existing run directory. It re-checks
  every level the same way, creates nothing, and raises :class:`RunDirError` when a
  level fails or ``run.json`` is absent or malformed. ``give-up`` and ``handoff``
  read the identity with it, so they fail when no take has created ``run.json``.
- :func:`write_handoff` and :func:`check_handoff` record and verify the run's
  hand-off of the releases in ``handoff.json``, bound to the run identity.
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
import secrets
import socket
import stat
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from vergil_tooling.lib import identity_mode
from vergil_tooling.lib.build_dir import BUILD_DIR
from vergil_tooling.lib.merge_review.state import ensure_task_dir
from vergil_tooling.lib.repo_owner import refs
from vergil_tooling.lib.repo_owner.model import RepoOwnerError, RunIdentity

if TYPE_CHECKING:
    from collections.abc import Sequence

#: The run identity file in the run directory, written once.
RUN_FILE = "run.json"
#: The hand-off record in the run directory.
HANDOFF_FILE = "handoff.json"
#: The task state directory kind the run directory lives under.
KIND = "operational"
#: The mode of ``run.json``: readable by its owner only.
RUN_FILE_MODE = 0o600
#: The only permission bits a state-directory level may have (as ``ensure_task_dir``).
PRIVATE_MODE = 0o700

_STATE_ROOT = ".vergil-state"
_FIELDS = ("identity", "host", "run_dir", "token")
_RUN_NUMBER = re.compile(r"[1-9][0-9]*")


class RunDirError(RepoOwnerError):
    """A run directory fails its checks, or its run identity cannot be read."""


class HandoffError(RepoOwnerError):
    """A hand-off is not recorded, or is not bound to the run that asks."""


def utc_now() -> str:
    """The current time as an ISO 8601 UTC string, to the second."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_or_create_in(run_dir: Path) -> RunIdentity:
    """The identity of the run in *run_dir*, creating ``run.json`` there when absent.

    *run_dir* must be the absolute path ``<main clone>/build/.vergil-state/operational/<N>``
    with *N* a positive integer written without a leading zero, else :class:`RunDirError`
    is raised before anything is created. The levels are then checked and made by
    :func:`load_or_create`, which refuses a level that fails before writing below it.
    """
    _check_layout(run_dir)
    identity = load_or_create(run_dir.parents[3], int(run_dir.name))
    if identity.run_dir != str(run_dir):
        msg = f"{run_dir} is not where its run identity is recorded ({identity.run_dir})"
        raise RunDirError(msg)
    return identity


def load_or_create(main_clone: Path, task: int) -> RunIdentity:
    """The identity of the run on coordinated release task *task*, creating it on first use.

    The run directory is checked and made by :func:`ensure_task_dir`, which raises
    ``StateDirError`` for a level that fails, before anything is read or written.
    """
    run_dir = ensure_task_dir(main_clone, KIND, task)
    path = run_dir / RUN_FILE
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, RUN_FILE_MODE)
    except FileExistsError:
        return _read_run(run_dir)
    identity = RunIdentity(
        identity=identity_mode.current_mode().value,
        host=socket.gethostname(),
        run_dir=str(run_dir),
        token=secrets.token_hex(16),
    )
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(dataclasses.asdict(identity), indent=2, sort_keys=True) + "\n")
    return identity


def current(run_dir: Path) -> RunIdentity:
    """The identity recorded in *run_dir*, after re-checking each level; creates nothing."""
    _check_levels(run_dir)
    return _read_run(run_dir)


def _check_layout(run_dir: Path) -> None:
    """Raise :class:`RunDirError` unless *run_dir* is ``build/.vergil-state/operational/<N>``.

    The path must be absolute, and its last component a positive integer written
    without a leading zero. Only the path's text is judged; nothing is read or created.
    """
    if not run_dir.is_absolute():
        msg = f"the run directory must be an absolute path, not {run_dir}"
        raise RunDirError(msg)
    operational = run_dir.parent
    state_root = operational.parent
    build = state_root.parent
    if (operational.name, state_root.name, build.name) != (KIND, _STATE_ROOT, BUILD_DIR):
        msg = f"{run_dir} is not {BUILD_DIR}/{_STATE_ROOT}/{KIND}/<N> under a main clone"
        raise RunDirError(msg)
    if _RUN_NUMBER.fullmatch(run_dir.name) is None:
        msg = f"the run directory's name must be a task number, not {run_dir.name!r}"
        raise RunDirError(msg)


def _check_levels(run_dir: Path) -> None:
    """Check build, .vergil-state, operational and *run_dir* as ``ensure_task_dir`` does."""
    _check_layout(run_dir)
    operational = run_dir.parent
    state_root = operational.parent
    build = state_root.parent
    _check_dir(build, private=False)
    _check_dir(state_root, private=True)
    _check_dir(operational, private=True)
    _check_dir(run_dir, private=True)


def _check_dir(path: Path, *, private: bool) -> None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        msg = f"{path} is absent: the run directory was not made by load_or_create"
        raise RunDirError(msg) from None
    if stat.S_ISLNK(info.st_mode):
        msg = f"{path} is a symlink, not a directory"
        raise RunDirError(msg)
    if not stat.S_ISDIR(info.st_mode):
        msg = f"{path} is not a directory"
        raise RunDirError(msg)
    mode = stat.S_IMODE(info.st_mode)
    if private and mode != PRIVATE_MODE:
        msg = f"{path} has mode {mode:o}, not {PRIVATE_MODE:o}: it must be private"
        raise RunDirError(msg)


def _read_run(run_dir: Path) -> RunIdentity:
    path = run_dir / RUN_FILE
    try:
        info = path.lstat()
    except FileNotFoundError:
        msg = f"{path} is absent: no run has been recorded in {run_dir}"
        raise RunDirError(msg) from None
    if not stat.S_ISREG(info.st_mode):
        msg = f"{path} is not a regular file"
        raise RunDirError(msg)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        msg = f"{path} cannot be read as a run identity: {exc}"
        raise RunDirError(msg) from exc
    identity = _identity_of(data, path)
    if identity.run_dir != str(run_dir):
        msg = f"{path} names run directory {identity.run_dir}, not {run_dir}"
        raise RunDirError(msg)
    return identity


def _identity_of(data: object, source: Path) -> RunIdentity:
    """The run identity a parsed JSON object holds; :class:`RunDirError` for anything else."""
    if not isinstance(data, dict) or set(data) != set(_FIELDS):
        msg = f"{source} is not a run identity with fields {', '.join(_FIELDS)}"
        raise RunDirError(msg)
    if not all(isinstance(data[name], str) for name in _FIELDS):
        msg = f"{source} has a run identity field that is not a string"
        raise RunDirError(msg)
    try:
        return RunIdentity(**{name: data[name] for name in _FIELDS})
    except ValueError as exc:
        msg = f"{source} has an empty run identity field: {exc}"
        raise RunDirError(msg) from exc


def write_handoff(run: RunIdentity, repos: Sequence[str], *, at: str) -> Path:
    """Record the run's hand-off of *repos* in ``handoff.json``, if each is bound to *run*.

    Raises :class:`HandoffError` naming each repo that is not bound, writing nothing.
    """
    unbound = _unbound(run, repos)
    if unbound:
        msg = "no hand-off was recorded: " + "; ".join(unbound)
        raise HandoffError(msg)
    path = Path(run.run_dir) / HANDOFF_FILE
    text = json.dumps({"run": dataclasses.asdict(run), "at": at}, indent=2, sort_keys=True)
    path.write_text(text + "\n", encoding="utf-8")
    return path


def check_handoff(run: RunIdentity, repos: Sequence[str]) -> str:
    """Verify the recorded hand-off is *run*'s and that each of *repos* is still bound to it.

    Returns the hand-off's time. Raises :class:`HandoffError` naming the first
    difference: no ``handoff.json``, another run, or a repo not bound to *run*.
    """
    path = Path(run.run_dir) / HANDOFF_FILE
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        msg = f"no {HANDOFF_FILE} in {run.run_dir}: the run has not handed off"
        raise HandoffError(msg) from None
    except (OSError, UnicodeDecodeError) as exc:
        msg = f"{path} cannot be read: {exc}"
        raise HandoffError(msg) from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        msg = f"{path} is not valid JSON: {exc}"
        raise HandoffError(msg) from exc
    if not isinstance(data, dict) or not isinstance(data.get("run"), dict):
        msg = f"{path} does not record a run"
        raise HandoffError(msg)
    recorded = _identity_of(data["run"], path)
    for name in _FIELDS:
        if getattr(recorded, name) != getattr(run, name):
            msg = f"{path} records another run: its {name} differs from this run's"
            raise HandoffError(msg)
    unbound = _unbound(run, repos)
    if unbound:
        msg = "the hand-off no longer holds: " + "; ".join(unbound)
        raise HandoffError(msg)
    at = data.get("at")
    return at if isinstance(at, str) else ""


def _unbound(run: RunIdentity, repos: Sequence[str]) -> list[str]:
    """One message per repo whose ownership is not bound to *run*; a failed read raises."""
    problems: list[str] = []
    for repo in sorted(set(repos)):
        state = refs.read_owner(repo)
        if state.record is None:
            problems.append(
                f"{repo} is not held by this run"
                if state.sha is None
                else f"{repo} is held but unreadable"
            )
        elif state.record.run != run:
            problems.append(
                f"{repo} is held by run {state.record.run.identity} "
                f"on {state.record.run.host}, not this run"
            )
    return problems
