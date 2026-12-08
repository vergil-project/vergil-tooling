"""Tests for the machine-record payload and comment-record layers (lib/machine_record)."""

from __future__ import annotations

import json
from typing import Any, cast

import pytest

from vergil_tooling.lib import machine_record
from vergil_tooling.lib.machine_record import (
    MachineRecordError,
    check_keys,
    decode_payload,
    encode_payload,
    is_carrier,
    read_record,
    register,
    render_record,
    validate_payload,
)

PREFIX = "<!-- vergil-record "
SUFFIX = " -->"


def _test_schema(payload: dict[str, Any]) -> None:
    check_keys(payload, required=("name",), optional=("text",))
    if not isinstance(payload["name"], str):
        raise MachineRecordError("name must be a str")


def _other_schema(payload: dict[str, Any]) -> None:
    check_keys(payload, required=("count",))
    if not isinstance(payload["count"], int):
        raise MachineRecordError("count must be an int")


def _free_schema(payload: dict[str, Any]) -> None:
    check_keys(payload, required=("blob",))


def _is_test_carrier(body: str) -> bool:
    return body.startswith("## Test kind")


def _is_other_carrier(body: str) -> bool:
    return body.startswith("## Other kind")


def _never_carrier(_body: str) -> bool:
    return False


@pytest.fixture
def registry(monkeypatch: pytest.MonkeyPatch) -> dict[tuple[str, int], Any]:
    """An empty module-global registry, restored after the test."""
    reg: dict[tuple[str, int], Any] = {}
    monkeypatch.setattr(machine_record, "_REGISTRY", reg)
    return reg


@pytest.fixture
def kinds(monkeypatch: pytest.MonkeyPatch) -> None:
    """A fresh registry holding test-kind v1 and other-kind v1."""
    monkeypatch.setattr(machine_record, "_REGISTRY", {})
    register("test-kind", 1, _test_schema, _is_test_carrier)
    register("other-kind", 1, _other_schema, _is_other_carrier)


def _raw(payload: dict[str, Any]) -> str:
    """A record line built without the validating encoder, so tests can hand-make bad records."""
    return PREFIX + json.dumps(payload, sort_keys=True, separators=(",", ":")) + SUFFIX


def _body(line: str) -> str:
    return f"## Test kind\n\n{line}\n"


@pytest.mark.usefixtures("kinds")
def test_payload_round_trips() -> None:
    payload = {"kind": "test-kind", "v": 1, "name": "a"}
    text = encode_payload(payload)
    assert "\n" not in text
    assert text == '{"kind":"test-kind","name":"a","v":1}'
    assert decode_payload(text) == payload


@pytest.mark.usefixtures("kinds")
def test_payload_unknown_key_refused() -> None:
    with pytest.raises(MachineRecordError, match="zzz"):
        validate_payload({"kind": "test-kind", "v": 1, "name": "a", "zzz": 1})


@pytest.mark.usefixtures("kinds")
def test_payload_missing_kind_refused() -> None:
    with pytest.raises(MachineRecordError, match="kind"):
        validate_payload({"v": 1, "name": "a"})


@pytest.mark.usefixtures("kinds")
def test_payload_missing_v_refused() -> None:
    with pytest.raises(MachineRecordError, match="int"):
        validate_payload({"kind": "test-kind", "name": "a"})


@pytest.mark.usefixtures("kinds")
def test_payload_unregistered_kind_version_refused() -> None:
    with pytest.raises(MachineRecordError) as unknown_kind:
        validate_payload({"kind": "nope", "v": 1, "name": "a"})
    assert "nope" in str(unknown_kind.value)
    assert "1" in str(unknown_kind.value)

    with pytest.raises(MachineRecordError) as unknown_version:
        validate_payload({"kind": "test-kind", "v": 2, "name": "a"})
    assert "test-kind" in str(unknown_version.value)
    assert "2" in str(unknown_version.value)


@pytest.mark.usefixtures("kinds")
def test_duplicate_registration_refused() -> None:
    with pytest.raises(MachineRecordError, match="test-kind"):
        register("test-kind", 1, _test_schema, _is_test_carrier)
    # A new version of the same kind is not a duplicate.
    register("test-kind", 2, _test_schema, _is_test_carrier)


@pytest.mark.usefixtures("kinds")
def test_render_then_read_round_trips() -> None:
    line = render_record("test-kind", {"name": "a"})
    assert read_record(_body(line), "test-kind") == {"kind": "test-kind", "v": 1, "name": "a"}


@pytest.mark.usefixtures("kinds")
def test_payload_cannot_close_the_comment() -> None:
    value = "x --> <b> & y"
    line = render_record("test-kind", {"name": value})
    assert line.startswith(PREFIX)
    assert line.endswith(SUFFIX)
    assert line.count("-->") == 1
    inner = line[len(PREFIX) : -len(SUFFIX)]
    assert "<" not in inner
    assert ">" not in inner
    assert "&" not in inner
    assert read_record(_body(line), "test-kind") == {"kind": "test-kind", "v": 1, "name": value}


@pytest.mark.usefixtures("kinds")
def test_escapes_are_json_unicode() -> None:
    line = render_record("test-kind", {"name": "<>&"})
    assert line.startswith(PREFIX)
    assert line.endswith(SUFFIX)
    assert '"name":"\\u003c\\u003e\\u0026"' in line
    inner = line[len(PREFIX) : -len(SUFFIX)]
    assert not any(ch in inner for ch in "<>&")


@pytest.mark.usefixtures("kinds")
def test_no_record_line_reads_none() -> None:
    assert read_record("## Test kind\n\nhello\n", "test-kind") is None
    assert read_record("", "test-kind") is None
    assert read_record("## Test kind\n\n   \n\n", "test-kind") is None


@pytest.mark.usefixtures("kinds")
def test_record_line_not_last_is_plain_text() -> None:
    line = render_record("test-kind", {"name": "a"})
    assert read_record(f"## Test kind\n\n{line}\n\nmore text\n", "test-kind") is None


@pytest.mark.usefixtures("kinds")
def test_record_line_inside_fence_is_plain_text() -> None:
    line = render_record("test-kind", {"name": "a"})
    body = (
        "## Test kind\n\n<details>\n\n```\n"
        + line
        + "\n```\n\nSome prose after the block.\n</details>\n"
    )
    assert read_record(body, "test-kind") is None


@pytest.mark.usefixtures("kinds")
def test_earlier_record_line_ignored() -> None:
    quoted = render_record("test-kind", {"name": "old"})
    current = render_record("test-kind", {"name": "new"})
    payload = read_record(f"## Test kind\n\n> {quoted}\n\n{current}\n", "test-kind")
    assert payload == {"kind": "test-kind", "v": 1, "name": "new"}


@pytest.mark.usefixtures("kinds")
def test_record_line_needs_exact_prefix() -> None:
    line = render_record("test-kind", {"name": "a"})
    assert read_record(_body("  " + line), "test-kind") is None
    assert read_record(_body(line.replace("vergil-record", "vergil_record")), "test-kind") is None
    assert read_record(_body(line.replace("<!-- vergil", "<!--vergil", 1)), "test-kind") is None


@pytest.mark.usefixtures("kinds")
def test_trailing_blank_lines_and_crlf_ignored() -> None:
    line = render_record("test-kind", {"name": "a"})
    body = f"## Test kind\r\n\r\n{line}\r\n\n   \n\t\n"
    assert read_record(body, "test-kind") == {"kind": "test-kind", "v": 1, "name": "a"}


@pytest.mark.usefixtures("kinds")
def test_bare_prefix_and_suffix_line_raises() -> None:
    with pytest.raises(MachineRecordError):
        read_record("## Test kind\n\n<!-- vergil-record -->", "test-kind")


@pytest.mark.usefixtures("kinds")
def test_bad_json_raises() -> None:
    with pytest.raises(MachineRecordError):
        read_record(_body(PREFIX + "{not json" + SUFFIX), "test-kind")


@pytest.mark.usefixtures("kinds")
def test_unknown_key_raises() -> None:
    line = _raw({"kind": "test-kind", "v": 1, "name": "a", "zzz": 1})
    with pytest.raises(MachineRecordError, match="zzz"):
        read_record(_body(line), "test-kind")


@pytest.mark.usefixtures("kinds")
def test_missing_key_raises() -> None:
    line = _raw({"kind": "test-kind", "v": 1})
    with pytest.raises(MachineRecordError, match="name"):
        read_record(_body(line), "test-kind")


@pytest.mark.usefixtures("kinds")
def test_other_kind_reads_none() -> None:
    line = render_record("other-kind", {"count": 1})
    assert read_record(f"## Other kind\n\n{line}\n", "test-kind") is None


@pytest.mark.usefixtures("kinds")
def test_unregistered_kind_raises() -> None:
    with pytest.raises(MachineRecordError, match="nope"):
        read_record(_body(""), "nope")
    with pytest.raises(MachineRecordError, match="nope"):
        is_carrier("## Test kind", "nope")


@pytest.mark.usefixtures("kinds")
def test_invalid_other_kind_raises() -> None:
    line = _raw({"kind": "other-kind", "v": 1, "count": "x"})
    with pytest.raises(MachineRecordError, match="count"):
        read_record(f"## Other kind\n\n{line}\n", "test-kind")


@pytest.mark.usefixtures("kinds")
def test_payload_must_be_a_dict() -> None:
    with pytest.raises(MachineRecordError):
        validate_payload(cast("dict[str, Any]", cast("object", [1])))
    with pytest.raises(MachineRecordError):
        decode_payload("[1]")
    with pytest.raises(MachineRecordError):
        decode_payload("{not json")
    with pytest.raises(MachineRecordError):
        render_record("test-kind", cast("dict[str, Any]", cast("object", ["not", "a", "dict"])))


@pytest.mark.usefixtures("kinds")
def test_payload_keys_must_be_strings() -> None:
    with pytest.raises(MachineRecordError):
        validate_payload(
            cast(
                "dict[str, Any]", cast("object", {1: "x", "kind": "test-kind", "v": 1, "name": "a"})
            )
        )


@pytest.mark.usefixtures("kinds")
def test_payload_kind_and_v_types_refused() -> None:
    with pytest.raises(MachineRecordError, match="kind"):
        validate_payload({"kind": 1, "v": 1, "name": "a"})
    with pytest.raises(MachineRecordError, match="int"):
        validate_payload({"kind": "test-kind", "v": True, "name": "a"})
    with pytest.raises(MachineRecordError, match="int"):
        validate_payload({"kind": "test-kind", "v": "1", "name": "a"})


@pytest.mark.usefixtures("kinds")
def test_schema_refusal_propagates() -> None:
    with pytest.raises(MachineRecordError, match="name must be a str"):
        validate_payload({"kind": "test-kind", "v": 1, "name": 3})


@pytest.mark.usefixtures("registry")
def test_encode_refuses_unserialisable_payload() -> None:
    register("free-kind", 1, _free_schema, _never_carrier)
    with pytest.raises(MachineRecordError):
        encode_payload({"kind": "free-kind", "v": 1, "blob": object()})
    with pytest.raises(MachineRecordError):
        encode_payload({"kind": "free-kind", "v": 1, "blob": float("nan")})


@pytest.mark.usefixtures("kinds")
def test_decode_refuses_non_object_json() -> None:
    with pytest.raises(MachineRecordError):
        decode_payload('"just a string"')


@pytest.mark.usefixtures("kinds")
def test_render_refusals() -> None:
    with pytest.raises(MachineRecordError, match="nope"):
        render_record("nope", {"name": "a"})
    with pytest.raises(MachineRecordError, match="kind"):
        render_record("test-kind", {"kind": "test-kind", "name": "a"})
    with pytest.raises(MachineRecordError, match="v"):
        render_record("test-kind", {"v": 1, "name": "a"})


@pytest.mark.usefixtures("registry")
def test_render_uses_highest_version() -> None:
    register("test-kind", 1, _test_schema, _is_test_carrier)
    register("test-kind", 2, _test_schema, _is_test_carrier)
    line = render_record("test-kind", {"name": "a"})
    assert read_record(_body(line), "test-kind") == {"kind": "test-kind", "v": 2, "name": "a"}


@pytest.mark.usefixtures("registry")
def test_is_carrier_true_when_any_version_accepts() -> None:
    register("test-kind", 1, _test_schema, _never_carrier)
    register("test-kind", 2, _test_schema, _is_test_carrier)
    assert is_carrier("## Test kind\n\nbody", "test-kind") is True
    assert is_carrier("## Other\n", "test-kind") is False


@pytest.mark.usefixtures("kinds")
def test_is_carrier_per_kind() -> None:
    assert is_carrier("## Test kind\n", "other-kind") is False
    assert is_carrier("## Other kind\n", "other-kind") is True


def test_check_keys_names_missing_and_unknown() -> None:
    check_keys({"kind": "k", "v": 1, "a": 1, "b": 2}, required=("a",), optional=("b",))
    with pytest.raises(MachineRecordError, match="c"):
        check_keys({"kind": "k", "v": 1}, required=("c",))
    with pytest.raises(MachineRecordError, match="x"):
        check_keys({"kind": "k", "v": 1, "x": 1}, required=())
    with pytest.raises(MachineRecordError) as both:
        check_keys({"kind": "k", "v": 1, "x": 1}, required=("c",))
    assert "c" in str(both.value)
    assert "x" in str(both.value)
