"""Tests for ``design_guard``: the design-source changes of a branch, and the approval check.

Each test builds a real git repository in ``tmp_path``. The epic's state and
the trust layer's comment read are faked; the approvals are read by the real
``design_approval`` code from those comments.
"""

from __future__ import annotations

import subprocess
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from tests.vergil_tooling import forge_epic_world
from tests.vergil_tooling.forgejo_fake import OWNER, REPO, ForgeFake
from vergil_tooling.lib import design_approval, design_guard, epics, github, trust
from vergil_tooling.lib.design_approval import ApprovedChange
from vergil_tooling.lib.design_guard import Change, DesignGuardError
from vergil_tooling.lib.rulings import comments
from vergil_tooling.lib.rulings.comments import IssueComment, Stream
from vergil_tooling.lib.trusted_authors import TrustedAuthors

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

HUMAN = "h"
AGENT = "h-vergil-user"
AUTHORS = TrustedAuthors(human=(HUMAN,), agents=(AGENT,))
HOME = "o/.github"
PLAN = "epics/12-a/plan.md"
SPEC = "epics/12-a/spec.md"
RETRO = "epics/12-a/retrospective.md"
EVO = "## Evolution during execution"
BASE_PLAN = "# Plan\n\nBody\n"
BAD_RECORD = (
    "Design-source approval\n\n"
    '<!-- vergil-record {"kind":"design-source-approval","v":1,"changes":[]} -->'
)


class World:
    """A repo on ``develop`` with epic 12's directory, and a ``feature`` branch checked out."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.states: dict[int, str] = {12: "OPEN"}
        self.state_error: Exception | None = None
        self.comments: list[IssueComment] = []
        self.read_error: Exception | None = None
        self.reads = 0

    def git(self, *args: str) -> str:
        result = subprocess.run(
            ["git", "-c", "commit.gpgsign=false", *args],
            cwd=self.root,
            check=True,
            capture_output=True,
            text=True,
        )
        return result.stdout.strip()

    def write(self, path: str, text: str | bytes) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(text, bytes):
            target.write_bytes(text)
        else:
            target.write_text(text)

    def commit(self, message: str = "change") -> None:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)

    def blob(self, rev: str, path: str) -> str:
        return self.git("rev-parse", f"{rev}:{path}")

    def publish(self, path: str, text: str | bytes) -> None:
        """Put *text* at *path* on ``develop`` (via ``feature``), then branch ``entry`` from it."""
        self.write(path, text)
        self.commit("publish")
        self.git("checkout", "-q", "develop")
        self.git("merge", "-q", "--ff-only", "feature")
        self.git("checkout", "-q", "-b", "entry")

    def approve(self, changes: list[Change], *, cid: int = 100, edited: bool = False) -> None:
        body = design_approval.render_approval([c.as_approved() for c in changes])
        self.comments.append(IssueComment(cid, HUMAN, body, edited, role=trust.Role.HUMAN))


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for var in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{var}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{var}_EMAIL", "test@example.com")
    fixture = World(tmp_path / "repo")
    fixture.root.mkdir()
    fixture.git("init", "-q", "-b", "develop")
    fixture.write(SPEC, "# Spec\n\nS\n")
    fixture.write(PLAN, BASE_PLAN)
    fixture.write(RETRO, "# Retro\n")
    fixture.commit("base")
    fixture.git("checkout", "-q", "-b", "feature")

    def issue_state(ref: epics.IssueRef) -> str:
        assert (ref.owner, ref.repo) == ("o", ".github")
        if fixture.state_error is not None:
            raise fixture.state_error
        return fixture.states[ref.number]

    def read_stream(repo: str, issue: int, authors: object = None, **_kw: object) -> Stream:
        assert (repo, issue) == ("o/.github", 12)
        fixture.reads += 1
        if fixture.read_error is not None:
            raise fixture.read_error
        return Stream(comments=list(fixture.comments), all_ids=frozenset())

    monkeypatch.setattr(epics, "issue_state", issue_state)
    monkeypatch.setattr(comments, "read_stream", read_stream)
    return fixture


def _changes(world: World, base: str = "develop", head: str = "feature") -> list[Change]:
    return design_guard.changes(world.root, base, head)


def _check(world: World, base: str = "develop", head: str = "feature") -> design_guard.GuardResult:
    return design_guard.check(HOME, world.root, base, head, authors=AUTHORS)


def _modify_plan(world: World, text: str) -> None:
    world.write(PLAN, text)
    world.commit()


# --- which changes are design-source changes -----------------------------------------


def test_added_file_is_not_a_change(world: World) -> None:
    world.write("epics/12-a/notes.md", "notes\n")
    world.write(RETRO, "# Retro, again\n")
    world.commit()
    assert _changes(world) == []


def test_first_directory_is_not_a_change(world: World) -> None:
    world.git("checkout", "-q", "develop")
    world.git("checkout", "-q", "-b", "fresh")
    world.write("epics/13-b/spec.md", "# Spec 13\n")
    world.write("epics/13-b/plan.md", "# Plan 13\n")
    world.commit()
    assert _changes(world, "develop", "fresh") == []


def test_new_directory_for_open_epic_is_a_change(world: World) -> None:
    world.write("epics/12-b/spec.md", "# Spec, second directory\n")
    world.commit()
    head = world.blob("feature", "epics/12-b/spec.md")
    assert _changes(world) == [Change("add", "epics/12-b/spec.md", None, None, head, False)]
    result = _check(world)
    assert result.violations == _changes(world)
    assert result.command == "vrg-design-approval --base develop --head feature"


def test_modify_published_plan_is_violation(world: World) -> None:
    _modify_plan(world, "# Plan\n\nBody changed\n")
    found = _changes(world)
    assert found == [
        Change(
            "modify", PLAN, None, world.blob("develop", PLAN), world.blob("feature", PLAN), False
        )
    ]
    assert _check(world).violations == found


def test_change_to_closed_epic_is_not_guarded(world: World) -> None:
    world.states[12] = "CLOSED"
    _modify_plan(world, "# Plan\n\nBody changed\n")
    result = _check(world)
    assert result.violations == []
    assert result.command is None


def test_delete_detected(world: World) -> None:
    world.git("rm", "-q", SPEC)
    world.commit()
    assert _changes(world) == [
        Change("delete", SPEC, None, world.blob("develop", SPEC), None, False)
    ]


def _move(world: World, source: str, target: str) -> None:
    """Move *source* to *target* as a rename of the same content (git detects it)."""
    world.write(target, world.git("show", f"develop:{source}") + "\n")
    world.git("rm", "-q", source)
    world.commit("move")


def test_rename_between_design_sources_is_a_rename(world: World) -> None:
    _move(world, PLAN, "epics/13-b/plan.md")
    base_plan = world.blob("develop", PLAN)
    head_plan = world.blob("feature", "epics/13-b/plan.md")
    assert _changes(world) == [
        Change("rename", "epics/13-b/plan.md", PLAN, base_plan, head_plan, False)
    ]


@pytest.mark.parametrize("target", ["epics/12-a/renamed.md", "docs/plan.md"])
def test_rename_out_of_the_design_sources_is_a_delete(world: World, target: str) -> None:
    # The new path is not a spec or plan at the fixed place, so the design is
    # gone from PLAN: the change is a delete of PLAN, with its base blob set.
    _move(world, PLAN, target)
    base_plan = world.blob("develop", PLAN)
    assert _changes(world) == [Change("delete", PLAN, None, base_plan, None, False)]
    assert [v.op for v in _check(world).violations] == ["delete"]


def test_rename_out_of_the_design_sources_is_covered_by_its_approval(world: World) -> None:
    _move(world, PLAN, "docs/plan.md")
    world.approve(_changes(world))
    assert _check(world).violations == []


def test_rename_from_a_non_source_is_not_a_change(world: World) -> None:
    world.publish("epics/12-a/notes.md", "notes that are not a source\n")
    world.git("mv", "epics/12-a/notes.md", "epics/12-a/moved.md")
    world.commit("moved")
    assert _changes(world, "develop", "entry") == []


def test_retrospective_change_is_not_guarded(world: World) -> None:
    world.write(RETRO, "# Retro, edited\n")
    world.commit()
    assert _changes(world) == []


def test_retrospective_change_gives_no_exemption_to_a_spec_change(world: World) -> None:
    # A retrospective changed in the same branch as a spec exempts nothing.
    world.write(RETRO, "# Retro, edited\n")
    world.write(SPEC, "# Spec, changed\n\nS\n")
    world.commit()
    assert [c.path for c in _changes(world)] == [SPEC]
    assert [v.path for v in _check(world).violations] == [SPEC]


def test_modify_of_a_non_design_file_is_not_a_change(world: World) -> None:
    world.write("docs/guide.md", "guide\n")
    world.commit("guide")
    world.write("docs/guide.md", "guide, changed\n")
    world.commit("guide again")
    assert _changes(world) == []


# --- the Evolution-only exception -----------------------------------------------------


def _evolution(*lines: str) -> str:
    return "\n".join(["# Plan", "", "Body", "", EVO, "", *lines]) + "\n"


def test_evolution_addition_only_passes(world: World) -> None:
    world.publish(PLAN, _evolution("- one"))
    world.write(PLAN, _evolution("- one", "- two"))
    world.commit("entry")
    assert [c.evolution_only for c in _changes(world, "develop", "entry")] == [True]
    assert _check(world, "develop", "entry").violations == []


def test_evolution_section_created_at_end_passes(world: World) -> None:
    world.write(PLAN, BASE_PLAN + EVO + "\n\n- one\n")
    world.commit("section")
    assert [c.evolution_only for c in _changes(world)] == [True]
    assert _check(world).violations == []


def test_evolution_section_created_after_one_blank_line_passes(world: World) -> None:
    # markdownlint wants a blank line before the new heading: it does not make the change ordinary.
    world.write(PLAN, BASE_PLAN + "\n" + EVO + "\n\n- one\n")
    world.commit("section after one blank line")
    assert [c.evolution_only for c in _changes(world)] == [True]
    assert _check(world).violations == []


def test_evolution_section_created_after_two_blank_lines_passes(world: World) -> None:
    world.write(PLAN, BASE_PLAN + "\n\n" + EVO + "\n\n- one\n")
    world.commit("section after two blank lines")
    assert [c.evolution_only for c in _changes(world)] == [True]


def test_evolution_section_created_after_base_blank_line_passes(world: World) -> None:
    # The base already ends with a blank line, so the heading's padding is the base's own.
    world.publish(PLAN, BASE_PLAN + "\n")
    world.write(PLAN, BASE_PLAN + "\n" + EVO + "\n\n- one\n")
    world.commit("section after the base's blank line")
    assert [c.evolution_only for c in _changes(world, "develop", "entry")] == [True]


def test_evolution_section_after_blank_line_and_added_line_is_a_change(world: World) -> None:
    # A line added above the section, blank or not, is an ordinary change.
    world.write(PLAN, BASE_PLAN + "extra\n\n" + EVO + "\n\n- one\n")
    world.commit("section after an added line and a blank")
    assert [c.evolution_only for c in _changes(world)] == [False]


def test_evolution_section_created_above_last_line_is_a_change(world: World) -> None:
    world.publish(PLAN, "# Plan\n\nBody\nLast\n")
    world.write(PLAN, "# Plan\n\nBody\n\n" + EVO + "\n\n- one\nLast\n")
    world.commit("section above the last line")
    assert [c.evolution_only for c in _changes(world, "develop", "entry")] == [False]


def test_evolution_section_created_with_content_before_heading_is_a_change(world: World) -> None:
    world.write(PLAN, BASE_PLAN + "extra\n" + EVO + "\n\n- one\n")
    world.commit("section after extra")
    assert [c.evolution_only for c in _changes(world)] == [False]
    assert [v.op for v in _check(world).violations] == ["modify"]


def test_evolution_addition_with_outside_edit_is_a_change(world: World) -> None:
    world.publish(PLAN, _evolution("- one"))
    world.write(PLAN, "# Plan\n\nBody changed\n\n" + EVO + "\n\n- one\n- two\n")
    world.commit("entry and an outside edit")
    assert [c.evolution_only for c in _changes(world, "develop", "entry")] == [False]


def test_evolution_edit_of_existing_entry_is_a_change(world: World) -> None:
    world.publish(PLAN, _evolution("- one"))
    world.write(PLAN, _evolution("- one, and more"))
    world.commit("edit an entry")
    assert [c.evolution_only for c in _changes(world, "develop", "entry")] == [False]


def test_plan_edit_without_evolution_is_a_change(world: World) -> None:
    _modify_plan(world, "# Plan\n\nBody\nmore\n")
    assert [c.evolution_only for c in _changes(world)] == [False]


def test_two_evolution_headings_is_a_change(world: World) -> None:
    world.write(PLAN, BASE_PLAN + EVO + "\n\n- one\n\n" + EVO + "\n\n- two\n")
    world.commit("two headings")
    assert [c.evolution_only for c in _changes(world)] == [False]


def test_two_evolution_headings_in_base_is_a_change(world: World) -> None:
    two = BASE_PLAN + EVO + "\n\n- one\n\n" + EVO + "\n\n- two\n"
    world.publish(PLAN, two)
    world.write(PLAN, two + "- three\n")
    world.commit("entry")
    assert [c.evolution_only for c in _changes(world, "develop", "entry")] == [False]


def test_non_utf8_plan_is_never_evolution_only(world: World) -> None:
    world.publish(PLAN, b"# Plan\n\nBody \xff\n")
    world.write(PLAN, b"# Plan\n\nBody \xff\n\n" + EVO.encode() + b"\n\n- one\n")
    world.commit("entry")
    assert [c.evolution_only for c in _changes(world, "develop", "entry")] == [False]


def test_spec_addition_is_never_evolution_only(world: World) -> None:
    world.write(SPEC, "# Spec\n\nS\n" + EVO + "\n\n- one\n")
    world.commit("spec evolution")
    assert [c.evolution_only for c in _changes(world)] == [False]


# --- approvals ------------------------------------------------------------------------


def test_approval_matches_exact_blobs(world: World) -> None:
    _modify_plan(world, "# Plan\n\nBody changed\n")
    world.approve(_changes(world))
    assert _check(world).violations == []


def test_approval_survives_rebase(world: World) -> None:
    _modify_plan(world, "# Plan\n\nBody changed\n")
    world.approve(_changes(world))
    world.git("checkout", "-q", "develop")
    world.write("docs/unrelated.md", "moved on\n")
    world.commit("develop moved on")
    world.git("checkout", "-q", "feature")
    world.git("rebase", "-q", "develop")
    assert _check(world).violations == []


def test_approval_invalidated_by_further_edit(world: World) -> None:
    _modify_plan(world, "# Plan\n\nBody changed\n")
    world.approve(_changes(world))
    _modify_plan(world, "# Plan\n\nBody changed again\n")
    assert [v.head_blob for v in _check(world).violations] == [world.blob("feature", PLAN)]


def test_edited_approval_is_ignored(world: World) -> None:
    _modify_plan(world, "# Plan\n\nBody changed\n")
    world.approve(_changes(world), edited=True)
    assert len(_check(world).violations) == 1


def test_agent_approval_is_ignored(world: World) -> None:
    _modify_plan(world, "# Plan\n\nBody changed\n")
    body = design_approval.render_approval([c.as_approved() for c in _changes(world)])
    world.comments.append(IssueComment(101, AGENT, body, False, role=trust.Role.AGENTS))
    assert len(_check(world).violations) == 1


def test_approval_prose_without_record_is_ignored(world: World) -> None:
    _modify_plan(world, "# Plan\n\nBody changed\n")
    prose = f"Design-source approval\n\n- modify {PLAN} (approved in prose)"
    world.comments.append(IssueComment(102, HUMAN, prose, False, role=trust.Role.HUMAN))
    assert len(_check(world).violations) == 1


def test_approval_for_other_blobs_does_not_match(world: World) -> None:
    _modify_plan(world, "# Plan\n\nBody changed\n")
    stale = ApprovedChange("modify", PLAN, None, world.blob("develop", PLAN), "c" * 40)
    body = design_approval.render_approval([stale])
    world.comments.append(IssueComment(103, HUMAN, body, False, role=trust.Role.HUMAN))
    assert len(_check(world).violations) == 1


def test_approvals_are_read_once_per_epic(world: World) -> None:
    world.write(PLAN, "# Plan\n\nBody changed\n")
    world.write(SPEC, "# Spec, changed\n\nS\n")
    world.write("epics/12-b/spec.md", "# Spec 12b\n")
    world.commit()
    assert len(_check(world).violations) == 3
    assert world.reads == 1


def test_epic_state_is_read_once_per_epic(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []
    monkeypatch.setattr(epics, "issue_state", lambda ref: calls.append(ref.number) or "OPEN")
    world.write(PLAN, "# Plan\n\nBody changed\n")
    world.write(SPEC, "# Spec, changed\n\nS\n")
    world.commit()
    _check(world)
    assert calls == [12]


# --- read failures raise, never pass --------------------------------------------------


def _api_error() -> github.GitHubAPIError:
    return github.GitHubAPIError(1, ("gh", "api"), "", "boom")


def _bad_record(world: World) -> None:
    world.comments.append(IssueComment(104, HUMAN, BAD_RECORD, False, role=trust.Role.HUMAN))


@pytest.mark.parametrize(
    "setup",
    [
        lambda w: setattr(w, "state_error", _api_error()),
        lambda w: setattr(w, "read_error", trust.TrustReadError("comments", "cut short")),
        _bad_record,
    ],
    ids=["epic-state", "trust-read", "bad-record"],
)
def test_read_failure_raises_never_passes(world: World, setup: Callable[[World], object]) -> None:
    _modify_plan(world, "# Plan\n\nBody changed\n")
    setup(world)
    with pytest.raises(DesignGuardError):
        _check(world)


def test_git_failure_raises_never_passes(world: World) -> None:
    with pytest.raises(DesignGuardError) as info:
        _check(world, "no-such-base", "feature")
    assert isinstance(info.value.__cause__, subprocess.CalledProcessError)


def test_option_like_ref_raises_never_passes(world: World) -> None:
    with pytest.raises(DesignGuardError):
        _check(world, "--output=x", "feature")


def test_unparseable_home_raises_never_passes(world: World) -> None:
    _modify_plan(world, "# Plan\n\nBody changed\n")
    with pytest.raises(DesignGuardError):
        design_guard.check("no-slash", world.root, "develop", "feature", authors=AUTHORS)


def _symlink_over(world: World, path: str, target: str) -> None:
    (world.root / path).unlink()
    (world.root / path).symlink_to(target)
    world.commit("symlink")


@pytest.mark.parametrize("path", [PLAN, SPEC])
def test_type_change_to_a_symlink_is_a_modify_violation(world: World, path: str) -> None:
    _symlink_over(world, path, "retrospective.md")
    assert world.git("diff", "--name-status", "develop...feature").startswith("T")
    blobs = (world.blob("develop", path), world.blob("feature", path))
    assert _changes(world) == [Change("modify", path, None, *blobs, False)]
    assert [v.path for v in _check(world).violations] == [path]


def test_type_change_of_a_plan_is_covered_by_its_approval(world: World) -> None:
    _symlink_over(world, PLAN, "spec.md")
    world.approve(_changes(world))
    assert _check(world).violations == []


def test_type_change_back_to_a_regular_file_is_a_violation(world: World) -> None:
    _symlink_over(world, PLAN, "spec.md")
    world.git("checkout", "-q", "develop")
    world.git("merge", "-q", "--ff-only", "feature")
    world.git("checkout", "-q", "-b", "entry")
    (world.root / PLAN).unlink()
    world.write(PLAN, BASE_PLAN)
    world.commit("regular again")
    assert [v.op for v in _check(world, "develop", "entry").violations] == ["modify"]


def test_type_change_of_a_non_source_is_not_a_change(world: World) -> None:
    world.publish("epics/12-a/notes.md", "notes\n")
    _symlink_over(world, "epics/12-a/notes.md", "spec.md")
    assert _changes(world, "develop", "entry") == []


def test_unclassified_status_raises_never_passes(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(design_guard.git, "diff_name_status", lambda *_a, **_k: [("X", PLAN, None)])
    with pytest.raises(DesignGuardError, match="unclassified"):
        _check(world)


def test_clean_branch_passes(world: World) -> None:
    assert _check(world) == design_guard.GuardResult(violations=[], command=None)


def test_changes_read_failure_is_a_guard_error(world: World) -> None:
    with pytest.raises(DesignGuardError):
        design_guard.changes(world.root, "develop", "no-such-head")


def test_change_outside_an_epic_raises_never_passes() -> None:
    outside = Change("modify", "docs/guide.md", None, "a" * 40, "b" * 40, False)
    with pytest.raises(DesignGuardError, match="not under an epics"):
        design_guard.unapproved(HOME, [outside], authors=AUTHORS)


# --- the epic's state at a time ---------------------------------------------------------

_MERGED = datetime(2026, 11, 22, 10, 0, 0, tzinfo=UTC)
_CHANGE = Change("modify", PLAN, None, "a" * 40, "b" * 40, False)


@pytest.fixture
def closed_at(monkeypatch: pytest.MonkeyPatch) -> dict[int, str]:
    """The epics' ``closed_at`` by number; an absent number is still open."""
    closes: dict[int, str] = {}

    def read(ref: epics.IssueRef) -> str:
        assert (ref.owner, ref.repo) == ("o", ".github")
        return closes.get(ref.number, "")

    monkeypatch.setattr(epics, "issue_closed_at", read)
    return closes


@pytest.mark.parametrize(
    ("closed", "judged"),
    [("", True), ("2026-11-22T11:00:00Z", True), ("2026-11-22T09:00:00Z", False)],
    ids=["open-now", "closed-after-merge", "closed-before-merge"],
)
def test_unapproved_open_at_judges_the_epic_as_it_stood(
    world: World, closed_at: dict[int, str], closed: str, judged: bool
) -> None:
    closed_at[12] = closed
    found = design_guard.unapproved(HOME, [_CHANGE], authors=AUTHORS, open_at=_MERGED)
    assert (found == [_CHANGE]) is judged


def test_unapproved_without_open_at_judges_the_epic_as_it_stands_now(
    world: World, closed_at: dict[int, str]
) -> None:
    world.states[12] = "CLOSED"
    assert design_guard.unapproved(HOME, [_CHANGE], authors=AUTHORS) == []
    assert closed_at == {}


# --- a forge clone: the epic's state is read from the forge ----------------------------

FORGE_HOME = f"{OWNER}/{REPO}"


def _no_github(*_args: object, **_kwargs: object) -> object:
    raise AssertionError("a forge clone must not read the epic from GitHub")


@pytest.fixture
def forge(world: World, monkeypatch: pytest.MonkeyPatch) -> Iterator[ForgeFake]:
    """Epic 12 on the fake forge, open, with its approvals on the same fixture's comments.

    GitHub's epic reads are replaced by a failure, so a forge judgement that reached
    GitHub would show here.
    """
    monkeypatch.setattr(epics, "issue_state", _no_github)
    monkeypatch.setattr(epics, "issue_closed_at", _no_github)

    def read_stream(repo: str, issue: int, authors: object = None, **_kw: object) -> Stream:
        assert (repo, issue) == (FORGE_HOME, 12)
        return Stream(comments=list(world.comments), all_ids=frozenset())

    monkeypatch.setattr(comments, "read_stream", read_stream)
    yield from forge_epic_world.wired_forge(monkeypatch)


def _forge_epic(forge: ForgeFake, state: str = "open") -> None:
    forge.add_issue(12, repo=REPO, labels=("epic",), state=state)


def test_forge_open_epic_needs_an_approval(world: World, forge: ForgeFake) -> None:
    _forge_epic(forge)
    _modify_plan(world, "# Plan\n\nBody v2\n")
    found = _changes(world)
    assert design_guard.unapproved(FORGE_HOME, found, authors=AUTHORS) == found


def test_forge_closed_epic_is_not_guarded(world: World, forge: ForgeFake) -> None:
    _forge_epic(forge, state="closed")
    _modify_plan(world, "# Plan\n\nBody v2\n")
    assert design_guard.unapproved(FORGE_HOME, _changes(world), authors=AUTHORS) == []


def test_forge_approved_change_passes(world: World, forge: ForgeFake) -> None:
    _forge_epic(forge)
    _modify_plan(world, "# Plan\n\nBody v2\n")
    world.approve(_changes(world))
    assert design_guard.unapproved(FORGE_HOME, _changes(world), authors=AUTHORS) == []


def test_forge_state_read_failure_raises_never_passes(world: World, forge: ForgeFake) -> None:
    _forge_epic(forge)
    _modify_plan(world, "# Plan\n\nBody v2\n")
    forge.force("GET", f"/api/v1/repos/{OWNER}/{REPO}/issues/12", 500, {"message": "boom"})
    with pytest.raises(DesignGuardError, match=r"the forge read of org/repo#12 failed"):
        design_guard.unapproved(FORGE_HOME, _changes(world), authors=AUTHORS)


def test_forge_unknown_state_raises_never_passes(world: World, forge: ForgeFake) -> None:
    _forge_epic(forge, state="merged")
    _modify_plan(world, "# Plan\n\nBody v2\n")
    with pytest.raises(DesignGuardError, match="'merged'"):
        design_guard.unapproved(FORGE_HOME, _changes(world), authors=AUTHORS)


def test_forge_open_at_is_refused_never_guessed(world: World, forge: ForgeFake) -> None:
    """The forge keeps no close time, so the audit's judgement at a merge time is refused."""
    _forge_epic(forge)
    _modify_plan(world, "# Plan\n\nBody v2\n")
    with pytest.raises(DesignGuardError, match="the forge keeps no close time"):
        design_guard.unapproved(FORGE_HOME, _changes(world), authors=AUTHORS, open_at=_MERGED)
