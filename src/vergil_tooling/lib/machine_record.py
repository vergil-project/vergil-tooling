"""The one writer and reader of machine records, in two layers.

A machine record is a small typed JSON payload that the tooling leaves in
a GitHub comment for a later run to read back. This module owns both halves
of that: the payload layer, which validates and encodes a payload against a
registered schema, and the comment-record layer, which puts the payload on
one ``<!-- vergil-record <json> -->`` line in a comment body and reads it
back.

The payload layer knows nothing about comments. A schema is a callable that
raises :class:`MachineRecordError` when a payload fails it, and a carrier is
a callable that says whether a comment body carries a kind of record at all.
Each module that owns a kind registers its own (kind, version) schema and
carrier here; this module carries no kind-specific code. :func:`check_keys`
is the shared key check those schemas use.

The record line is the only place a payload meets a comment, so it is the
only place that escapes ``<``, ``>`` and ``&`` (as JSON ``\\u`` escapes): a
payload value can never close the HTML comment it sits in.

Only the last non-empty line of a body can be a record. A record-looking line
anywhere else (quoted above other text, or inside a fenced block) is plain
text and is ignored, so a quoted record cannot be mistaken for the real one.

This module is an import-graph leaf: it uses only the standard library.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any, NamedTuple

RECORD_PREFIX = "<!-- vergil-record "
RECORD_SUFFIX = " -->"


class MachineRecordError(ValueError):
    """A machine record or payload is malformed, unregistered or refused by its schema."""


Schema = Callable[[dict[str, Any]], None]
Carrier = Callable[[str], bool]


class _Entry(NamedTuple):
    schema: Schema
    carrier: Carrier


_REGISTRY: dict[tuple[str, int], _Entry] = {}


def register(kind: str, v: int, schema: Schema, carrier: Carrier) -> None:
    """Register the *schema* and *carrier* for record *kind* at version *v*.

    Raises :class:`MachineRecordError` when ``(kind, v)`` is already registered.
    """
    if (kind, v) in _REGISTRY:
        raise MachineRecordError(f"machine-record kind {kind!r} version {v} is already registered")
    _REGISTRY[(kind, v)] = _Entry(schema, carrier)


def _kind_versions(kind: str) -> dict[int, _Entry]:
    """Every registered version of *kind*, keyed by version; empty when *kind* is unknown."""
    return {v: entry for (k, v), entry in _REGISTRY.items() if k == kind}


def _require_kind(kind: str) -> dict[int, _Entry]:
    """Every registered version of *kind*; raises when *kind* is not registered."""
    versions = _kind_versions(kind)
    if not versions:
        raise MachineRecordError(f"machine-record kind {kind!r} is not registered")
    return versions


def check_keys(
    payload: dict[str, Any], *, required: tuple[str, ...], optional: tuple[str, ...] = ()
) -> None:
    """Refuse *payload* when a *required* key is missing or a key is not known.

    ``kind`` and ``v`` always count as known keys. Raises
    :class:`MachineRecordError` naming the missing and the unknown keys.
    """
    known = {"kind", "v", *required, *optional}
    missing = sorted(set(required) - payload.keys())
    unknown = sorted(set(payload) - known)
    problems: list[str] = []
    if missing:
        problems.append(f"missing keys {missing}")
    if unknown:
        problems.append(f"unknown keys {unknown}")
    if problems:
        raise MachineRecordError("machine-record payload has " + " and ".join(problems))


def validate_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Check *payload* against its registered schema and return it.

    The payload must be a dict with string keys, a str ``kind`` and an int
    ``v`` (a bool is refused). Raises :class:`MachineRecordError` for any of
    those, for an unregistered ``(kind, v)``, or when the schema refuses it.
    """
    if not isinstance(payload, dict):
        raise MachineRecordError("a machine-record payload must be a JSON object")
    if not all(isinstance(key, str) for key in payload):
        raise MachineRecordError("a machine-record payload must have only string keys")
    if "kind" not in payload or not isinstance(payload["kind"], str):
        raise MachineRecordError('a machine-record payload needs a str "kind"')
    if "v" not in payload or not isinstance(payload["v"], int) or isinstance(payload["v"], bool):
        raise MachineRecordError('a machine-record payload needs an int "v" (not a bool)')
    kind: str = payload["kind"]
    v: int = payload["v"]
    entry = _REGISTRY.get((kind, v))
    if entry is None:
        raise MachineRecordError(f"no machine-record schema for kind {kind!r} at version {v}")
    entry.schema(payload)
    return payload


def encode_payload(payload: dict[str, Any]) -> str:
    """Validate *payload* and return it as one line of canonical JSON."""
    validate_payload(payload)
    try:
        return json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
        )
    except (TypeError, ValueError) as exc:
        raise MachineRecordError(f"machine-record payload is not encodable as JSON: {exc}") from exc


def decode_payload(text: str) -> dict[str, Any]:
    """Parse *text* as a JSON object, validate it and return it.

    Raises :class:`MachineRecordError` for bad JSON, a non-object, or any
    payload that :func:`validate_payload` refuses.
    """
    try:
        payload = json.loads(text)
    except ValueError as exc:
        raise MachineRecordError(f"machine-record payload is not valid JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise MachineRecordError("a machine-record payload must be a JSON object")
    return validate_payload(payload)


def render_record(kind: str, payload: dict[str, Any]) -> str:
    """Return the one ``<!-- vergil-record <json> -->`` line that carries *payload* as *kind*.

    ``kind`` and ``v`` are added to *payload*; ``v`` is the highest registered
    version of *kind*. Raises :class:`MachineRecordError` when *kind* is not
    registered, when *payload* already holds ``kind`` or ``v``, or when the
    payload fails validation.
    """
    versions = _require_kind(kind)
    if not isinstance(payload, dict):
        raise MachineRecordError("a machine-record payload must be a JSON object")
    if "kind" in payload or "v" in payload:
        raise MachineRecordError(
            'a machine-record payload must not set "kind" or "v"; render_record adds them'
        )
    full = {**payload, "kind": kind, "v": max(versions)}
    encoded = encode_payload(full)
    escaped = encoded.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return RECORD_PREFIX + escaped + RECORD_SUFFIX


def read_record(body: str, kind: str) -> dict[str, Any] | None:
    """Return the record of *kind* on the last line of a carrier comment *body*, or None.

    Call this only on a comment that carries *kind*. Only the last non-empty
    line can be a record; any other line is plain text. A last line that is
    not a record, or a record of another registered kind, gives None. A
    last-line record of *kind* that is malformed, at an unregistered version,
    or refused by its schema raises :class:`MachineRecordError`.
    """
    _require_kind(kind)
    lines = [line.rstrip() for line in body.splitlines() if line.strip()]
    if not lines:
        return None
    last = lines[-1]
    if not (last.startswith(RECORD_PREFIX) and last.endswith(RECORD_SUFFIX)):
        return None
    payload = decode_payload(last[len(RECORD_PREFIX) : -len(RECORD_SUFFIX)])
    if payload["kind"] != kind:
        return None
    return payload


def is_carrier(body: str, kind: str) -> bool:
    """Whether any registered version of *kind* has a carrier that accepts *body*.

    Raises :class:`MachineRecordError` when *kind* is not registered.
    """
    return any(entry.carrier(body) for entry in _require_kind(kind).values())
