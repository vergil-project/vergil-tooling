from __future__ import annotations

import pytest

from vergil_tooling.lib.session import (
    LabelSpec,
    NameGroup,
    classify_label,
    group_by_name,
    make_label_name,
    parse_session_name,
    validate_instance,
    validate_label,
)
from vergil_tooling.lib.session_store import SessionInfo

# --- make_label_name / validate_label (issue #2606) ---


def test_make_label_name_composes() -> None:
    assert (
        make_label_name("epic-213-x", "vergil-project/vergil-tooling")
        == "epic-213-x:vergil-project/vergil-tooling"
    )


def test_make_label_name_drops_identity() -> None:
    # The name is purpose:workspace only — no identity segment.
    assert make_label_name("adhoc-spike", ".") == "adhoc-spike:."


def test_make_label_name_appends_instance() -> None:
    # A named VM instance becomes the third field (#3066).
    assert (
        make_label_name("adhoc-x", "vergil-project/vergil-tooling", "cloud")
        == "adhoc-x:vergil-project/vergil-tooling:cloud"
    )


def test_make_label_name_default_instance_unchanged() -> None:
    assert make_label_name("adhoc-x", "o/r", None) == "adhoc-x:o/r"


def test_validate_instance_accepts_clean_name() -> None:
    validate_instance("local")


@pytest.mark.parametrize("bad", ["", "   ", "a:b", "a b"])
def test_validate_instance_rejects_malformed(bad: str) -> None:
    with pytest.raises(ValueError, match="instance must not"):
        validate_instance(bad)


# --- the closed session label table (issue #5649) ---


@pytest.mark.parametrize(
    ("label", "expected"),
    [
        ("epic-create-12", LabelSpec("epic-create-12", "archived", "epic-create", 12)),
        ("epic-create-12-foo", LabelSpec("epic-create-12-foo", "archived", "epic-create", 12)),
        ("epic-implement-7", LabelSpec("epic-implement-7", "archived", "epic-implement", 7)),
        (
            "epic-implement-7-bar-2",
            LabelSpec("epic-implement-7-bar-2", "archived", "epic-implement", 7),
        ),
        ("epic-implement-adhoc", LabelSpec("epic-implement-adhoc", "reused", "reused", None)),
        ("adhoc-intake", LabelSpec("adhoc-intake", "temporary", "adhoc", None)),
        ("adhoc-spike-2", LabelSpec("adhoc-spike-2", "temporary", "adhoc", None)),
        ("epic-review-intake", LabelSpec("epic-review-intake", "reused", "reused", None)),
        ("epic-review-planning", LabelSpec("epic-review-planning", "reused", "reused", None)),
        ("epic-review-deferred", LabelSpec("epic-review-deferred", "reused", "reused", None)),
        (
            "epic-review-operations",
            LabelSpec("epic-review-operations", "reused", "reused", None),
        ),
        ("hoshin-kanri", LabelSpec("hoshin-kanri", "reused", "reused", None)),
    ],
)
def test_classify_label_table(label: str, expected: LabelSpec) -> None:
    assert classify_label(label) == expected


@pytest.mark.parametrize(
    "label",
    [
        "epic-create-x",
        "epic-implement-x",
        "epic-1467-trusted",
        "epic-create-",
        "epic-review-other",
        "adhoc-",
        "adhoc-Intake",
        "scratch",
        "",
    ],
)
def test_classify_label_outside_table_is_none(label: str) -> None:
    assert classify_label(label) is None


def test_validate_label_returns_spec_for_table_label() -> None:
    assert validate_label("epic-create-213") == LabelSpec(
        "epic-create-213", "archived", "epic-create", 213
    )


def test_validate_label_refuses_off_table() -> None:
    with pytest.raises(ValueError, match="session label table"):
        validate_label("scratch")
    with pytest.raises(ValueError, match="session label table"):
        validate_label("epic-implement-x")


def test_validate_label_rejects_colon() -> None:
    with pytest.raises(ValueError, match="':'"):
        validate_label("bad:name")


def test_validate_label_rejects_whitespace() -> None:
    with pytest.raises(ValueError, match="whitespace"):
        validate_label("bad name")


def test_validate_label_rejects_empty() -> None:
    with pytest.raises(ValueError, match="empty"):
        validate_label("")
    with pytest.raises(ValueError, match="empty"):
        validate_label("   ")


def test_parse_session_name_two_and_three_fields() -> None:
    assert parse_session_name("adhoc-x:o/r") == ("adhoc-x", "o/r", None)
    assert parse_session_name("adhoc-x:o/r:cloud") == ("adhoc-x", "o/r", "cloud")


@pytest.mark.parametrize("name", ["adhoc-x", "a:b:c:d", ":o/r", "adhoc-x:", "adhoc-x::cloud"])
def test_parse_session_name_rejects_malformed(name: str) -> None:
    assert parse_session_name(name) is None


def test_parse_session_name_does_not_classify() -> None:
    # A name splits into fields; its label is refused only at classification.
    assert parse_session_name("vergil:o/r") == ("vergil", "o/r", None)
    assert classify_label("vergil") is None


DAY = 86400.0
NOW = 100 * DAY


# --- group_by_name (one list row per name, issue #5651) ---


def _named(sid: str, name: str | None, active: bool, last: float | None) -> SessionInfo:
    return SessionInfo(sid, name, "/w", active, last)


def test_group_by_name() -> None:
    rows = [
        _named("old", "epic-1:w", False, NOW - 30 * DAY),
        _named("new", "epic-1:w", False, NOW - 1 * DAY),
        _named("mid", "epic-1:w", False, NOW - 5 * DAY),
        _named("other", "epic-2:w", False, NOW - 2 * DAY),
    ]
    assert group_by_name(rows) == [
        NameGroup("epic-1:w", rows[1], 2),
        NameGroup("epic-2:w", rows[3], 0),
    ]


def test_group_by_name_live_older_session_is_newest() -> None:
    rows = [
        _named("live-old", "epic-1:w", True, NOW - 20 * DAY),
        _named("idle-new", "epic-1:w", False, NOW - 1 * DAY),
    ]
    assert group_by_name(rows) == [NameGroup("epic-1:w", rows[0], 1)]


def test_group_by_name_unnamed_rows_stay_one_per_row() -> None:
    rows = [
        _named("u-idle", None, False, NOW - 1 * DAY),
        _named("u-live", None, True, None),
    ]
    groups = group_by_name(rows)
    assert [g.newest.session_id for g in groups] == ["u-live", "u-idle"]
    assert all(g.earlier == 0 for g in groups)


# --- plan_session (legacy --fresh slot machinery; archive removed) ---


# --- select_by_name (resume a session by its exact display name) ---
