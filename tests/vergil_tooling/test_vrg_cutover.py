"""Tests for ``vrg-cutover capture``."""

from __future__ import annotations

import argparse
import logging
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock, patch

import pytest

from tests.vergil_tooling.cutover_fake import OUTSIDER, FakeOrg
from vergil_tooling.bin import vrg_cutover
from vergil_tooling.lib import github
from vergil_tooling.lib.cutover import capture as capture_lib
from vergil_tooling.lib.cutover.checkpoint import Checkpoint

if TYPE_CHECKING:
    from pathlib import Path

ACCOUNTS = '[[account]]\nlogin = "wphillipmoore"\ntype = "User"\n'
# The instant the capture clock reads (capture stamps captured_at with it).
_PINNED_INSTANT = datetime(2026, 12, 21, 13, 29, 52)  # noqa: DTZ001


def _clock_at(instant: datetime) -> Any:
    """Patch the clock capture stamps captured_at with so it reads *instant*."""
    clock = MagicMock()
    clock.now.return_value = instant
    return patch.object(capture_lib, "datetime", clock)


@pytest.fixture
def accounts(tmp_path: Path) -> Path:
    path = tmp_path / "accounts.toml"
    path.write_text(ACCOUNTS)
    return path


@pytest.fixture
def org(monkeypatch: pytest.MonkeyPatch) -> FakeOrg:
    fake = FakeOrg()
    monkeypatch.setattr(github, "graphql", fake)
    monkeypatch.setattr(github, "target_org", _target_org)
    monkeypatch.setattr(github, "read_json_paginated", _rest_listing(fake))
    return fake


def _target_org(_org: str | None) -> Any:
    from contextlib import nullcontext

    return nullcontext()


def _rest_listing(fake: FakeOrg) -> Any:
    """The REST release listing of ``repos/<org>/<repo>/releases``, answered by *fake*."""

    def paginated(endpoint: str, key: str | None = None, *, jq: str | None = None) -> list[object]:
        repo = endpoint.split("/")[2]
        return list(fake.rest_releases("org", repo))

    return paginated


def argv(accounts: Path, out: Path, *extra: str) -> list[str]:
    return ["capture", "--org", "org", "--accounts", str(accounts), "--out", str(out), *extra]


def test_capture_writes_the_graph_and_lists_outside_items(
    org: FakeOrg, accounts: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    org.issue("repo", 1, labels=("epic",), subs=("repo#2",))
    org.issue(
        "repo",
        2,
        parent="repo#1",
        by=OUTSIDER,
        body="hidden text",
        comments=[(OUTSIDER, "more hidden")],
    )
    out = tmp_path / "graph.json"
    assert vrg_cutover.main(argv(accounts, out)) == 0
    shown = capsys.readouterr().out
    assert "Problems: 0" in shown
    assert "Outside items: 2" in shown
    assert "issue-body by mallory: 1" in shown
    assert "comment repo#2 id" in shown
    assert "hidden text" not in shown
    assert out.read_text().startswith("{")
    assert "hidden text" not in out.read_text()
    assert "Wrote" in shown


def test_check_writes_nothing(
    org: FakeOrg, accounts: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    org.issue("repo", 1)
    out = tmp_path / "graph.json"
    assert vrg_cutover.main(argv(accounts, out, "--check")) == 0
    assert not out.exists()
    assert "Wrote" not in capsys.readouterr().out


@pytest.mark.parametrize("extra", [(), ("--check",)])
def test_a_problem_blocks_the_write(
    org: FakeOrg,
    accounts: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    extra: tuple[str, ...],
) -> None:
    org.issue("repo", 2, body="Parent: org/repo#1")
    org.issue("repo", 1, labels=("epic",))
    out = tmp_path / "graph.json"
    assert vrg_cutover.main(argv(accounts, out, *extra)) == 1
    captured = capsys.readouterr()
    assert "body-only-parent: 1" in captured.out
    assert "body-only-parent: repo#1, repo#2" in captured.out
    assert "no graph is written" in captured.err
    assert not out.exists()


def test_the_org_is_required_and_named(
    accounts: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc:
        vrg_cutover.main(["capture", "--accounts", str(accounts), "--out", str(tmp_path / "g")])
    assert exc.value.code == 2
    assert "--org" in capsys.readouterr().err


def test_a_bad_accounts_file_ends_the_run(
    org: FakeOrg, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = tmp_path / "bad.toml"
    bad.write_text("")
    assert vrg_cutover.main(argv(bad, tmp_path / "g.json")) == 1
    assert "vrg-cutover:" in capsys.readouterr().err


def failing_on(fake: FakeOrg, call: int) -> Any:
    """*fake*, except that call number *call* (1-based) fails as a GraphQL rate limit does."""
    count = 0

    def answer(query: str, **variables: Any) -> dict[str, object]:
        nonlocal count
        count += 1
        if count == call:
            raise RuntimeError("the GraphQL rate limit is exceeded")
        return fake(query, **variables)

    return answer


def populate(org: FakeOrg) -> None:
    org.issue(
        "repo",
        1,
        labels=("epic",),
        subs=("repo#2", "repo#3"),
        comments=[(OUTSIDER, "c1"), (OUTSIDER, "c2"), (OUTSIDER, "c3")],
    )
    org.issue("repo", 2, parent="repo#1", by=OUTSIDER, body="two")
    org.issue("repo", 3, parent="repo#1", blockers=("repo#2",))
    org.pull("repo", 4, by=OUTSIDER, body="pr", reviews=[(OUTSIDER, "r", [(OUTSIDER, "c")])])
    org.release("other", "v1", by=OUTSIDER, note="n")


@pytest.mark.parametrize("named", [False, True])
def test_an_interrupted_capture_names_its_state_file_and_says_so(
    org: FakeOrg,
    accounts: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    named: bool,
) -> None:
    populate(org)
    out = tmp_path / "graph.json"
    extra = ("--state", str(tmp_path / "named.json")) if named else ()
    state_name = "named.json" if named else "graph.json.state"
    monkeypatch.setattr(github, "graphql", failing_on(org, 2))
    assert vrg_cutover.main(argv(accounts, out, *extra)) == 1
    state = tmp_path / state_name
    assert f"progress is kept in {state}; run again with the same arguments to resume." in (
        capsys.readouterr().err
    )
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(["accounts.toml", state_name])
    assert not out.exists()


@pytest.mark.parametrize("extra", [(), ("--check",)])
def test_an_interrupted_capture_resumes_on_rerun_to_the_same_graph(
    org: FakeOrg,
    accounts: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    extra: tuple[str, ...],
) -> None:
    populate(org)
    reference = tmp_path / "reference.json"
    with _clock_at(_PINNED_INSTANT):
        assert vrg_cutover.main(argv(accounts, reference)) == 0
    out = tmp_path / "graph.json"
    state = tmp_path / "graph.json.state"
    monkeypatch.setattr(github, "graphql", failing_on(org, 3))
    with _clock_at(_PINNED_INSTANT):
        assert vrg_cutover.main(argv(accounts, out, *extra)) == 1
    assert state.exists()

    monkeypatch.setattr(github, "graphql", org)
    caplog.set_level(logging.INFO)
    with _clock_at(_PINNED_INSTANT):
        assert vrg_cutover.main(argv(accounts, out, *extra)) == 0
    assert f"resuming from {state}" in caplog.text
    assert not state.exists()
    if extra == ():
        assert out.read_bytes() == reference.read_bytes()
    else:
        assert not out.exists()


def test_a_resumed_capture_across_a_second_boundary_differs_only_in_its_stamp(
    org: FakeOrg,
    accounts: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    populate(org)
    # The reference is stamped at :52 and the resumed capture at :53 (#5920 class).
    reference_at = _PINNED_INSTANT
    resumed_at = _PINNED_INSTANT + timedelta(seconds=1)
    reference = tmp_path / "reference.json"
    with _clock_at(reference_at):
        assert vrg_cutover.main(argv(accounts, reference)) == 0
    out = tmp_path / "graph.json"
    state = tmp_path / "graph.json.state"
    monkeypatch.setattr(github, "graphql", failing_on(org, 3))
    with _clock_at(_PINNED_INSTANT):
        assert vrg_cutover.main(argv(accounts, out)) == 1
    assert state.exists()

    monkeypatch.setattr(github, "graphql", org)
    caplog.set_level(logging.INFO)
    with _clock_at(resumed_at):
        assert vrg_cutover.main(argv(accounts, out)) == 0
    assert f"resuming from {state}" in caplog.text

    reference_stamp = reference_at.strftime("%Y-%m-%dT%H:%M:%SZ").encode()
    resumed_stamp = resumed_at.strftime("%Y-%m-%dT%H:%M:%SZ").encode()
    assert reference_stamp != resumed_stamp
    assert reference.read_bytes().count(reference_stamp) == 1
    assert out.read_bytes().count(resumed_stamp) == 1
    # Only the captured_at stamp is normalised; the rest of the graph must match exactly.
    normalised = out.read_bytes().replace(resumed_stamp, reference_stamp)
    assert normalised == reference.read_bytes()


@pytest.mark.parametrize(
    ("field", "value"),
    [("org", "other"), ("accounts", "0" * 64), ("tool", "0.0.0")],
)
def test_a_state_file_for_another_run_is_refused_with_no_resume_hint(
    org: FakeOrg,
    accounts: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    field: str,
    value: str,
) -> None:
    identity = vrg_cutover._identity(argparse.Namespace(org="org", accounts=str(accounts)))
    state = tmp_path / "graph.json.state"
    Checkpoint(state, {**identity, field: value}).record("repos", [], None, done=True)
    out = tmp_path / "graph.json"
    assert vrg_cutover.main(argv(accounts, out)) == 1
    err = capsys.readouterr().err
    assert f"was written for a different {field};" in err
    assert "progress is kept" not in err
    assert state.exists()
    assert not out.exists()


def test_a_failed_read_ends_the_run(
    accounts: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(github, "target_org", _target_org)

    def fail(*_args: object, **_kwargs: object) -> None:
        raise capture_lib.CaptureError("boom")

    monkeypatch.setattr(capture_lib, "capture", fail)
    assert vrg_cutover.main(argv(accounts, tmp_path / "g.json")) == 1
    assert "vrg-cutover: boom" in capsys.readouterr().err
