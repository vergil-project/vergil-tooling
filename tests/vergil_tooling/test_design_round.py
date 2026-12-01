"""Tests for ``vrg-design-round``: clearing a round's scratch copy, and finding round orphans.

GitHub is faked by replacing the planning issue's trusted comment read. The
scratch directories and the docs repository's commits are real, in temp git
repositories.
"""

from __future__ import annotations

import contextlib
import os
import subprocess
from typing import TYPE_CHECKING

import pytest

from vergil_tooling.bin import vrg_design_round
from vergil_tooling.lib import git, github, trust
from vergil_tooling.lib.design_round import (
    Commit,
    DesignRoundError,
    Verdict,
    heading_round,
    judge_round,
    orphan_commits,
    round_key,
)
from vergil_tooling.lib.merge_review.state import StateDirError, ensure_design_review_dir
from vergil_tooling.lib.rulings import RulingError, comments
from vergil_tooling.lib.rulings.comments import IssueComment, Stream

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path

Cap = pytest.CaptureFixture[str]

ISSUE = "acme/.github#7"
ISSUE_ARG = ["--issue", ISSUE]
DOCS_URL = "https://github.com/acme/.github.git"
WIDGET_URL = "https://github.com/acme/widget.git"
SPEC_ONE = "Design review: spec pushback round 1: findings below"
SPEC_TWO = "Design review: spec pushback round 2: findings below"
SPEC_TEN = "Design review: spec pushback round 10: findings below"
ROUND_TIME = "2026-01-02T10:00:00Z"
LATER_TIME = "2026-01-04T10:00:00Z"


def _git(repo: Path, *args: str, when: str | None = None) -> str:
    env = dict(os.environ)
    if when is not None:
        env["GIT_AUTHOR_DATE"] = when
        env["GIT_COMMITTER_DATE"] = when
    result = subprocess.run(
        ["git", "-c", "commit.gpgsign=false", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    return result.stdout.strip()


@pytest.fixture
def docs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A main clone of the docs repository, with one base commit, as the cwd."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for var in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{var}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{var}_EMAIL", "test@example.com")
    path = (tmp_path / "docs").resolve()
    path.mkdir()
    _git(path, "init", "-q", "-b", "develop")
    _git(path, "remote", "add", "origin", DOCS_URL)
    (path / ".gitignore").write_text("build/\n")
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "-m", "base")
    monkeypatch.chdir(path)
    return path


@contextlib.contextmanager
def _no_org(_org: str | None) -> Generator[None]:
    yield


def _no_authors() -> None:
    """The fake read ignores the trusted-authors configuration, so none is loaded."""


@pytest.fixture
def planning(monkeypatch: pytest.MonkeyPatch) -> list[IssueComment]:
    """The planning issue's trusted comments: a test appends to the list it gets."""
    found: list[IssueComment] = []

    def read(repo: str, issue: int, authors: object = None, **_kwargs: object) -> Stream:
        assert (repo, issue) == ("acme/.github", 7)
        return Stream(comments=list(found), all_ids=frozenset(c.id for c in found))

    monkeypatch.setattr(comments, "read_stream", read)
    monkeypatch.setattr(vrg_design_round, "load_trusted_authors", _no_authors)
    monkeypatch.setattr(github, "target_org", _no_org)
    return found


def _comment(body: str, cid: int = 1, at: str = ROUND_TIME) -> IssueComment:
    return IssueComment(cid, "agent", body, False, created_at=at)


def _run(capsys: Cap, argv: list[str]) -> tuple[int, str, str]:
    code = vrg_design_round.main(argv)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _clear_argv(round_id: str) -> list[str]:
    return ["clear", *ISSUE_ARG, "--round", round_id]


def _scratch(docs: Path, round_id: str) -> Path:
    """Make round *round_id*'s scratch directory with one findings file."""
    path = ensure_design_review_dir(docs, 7, round_id)
    (path / "findings.md").write_text("finding\n", encoding="utf-8")
    return path


def _seal(docs: Path) -> Path:
    """The planning issue's ``<M>/`` directory, which a clear never touches."""
    return ensure_design_review_dir(docs, 7)


# --- clear: the verdict and the removal -------------------------------------------


def test_clear_removes_the_copy_after_its_round_comment(
    docs: Path, planning: list[IssueComment], capsys: Cap
) -> None:
    scratch = _scratch(docs, "S2")
    other = _scratch(docs, "S1")
    planning.append(_comment(SPEC_TWO))
    code, out, err = _run(capsys, _clear_argv("S2"))
    assert (code, out) == (0, "")
    assert "removed the scratch copy" in err
    assert not scratch.exists()
    # The other round and the <M>/ seal stay.
    assert other.is_dir()
    assert _seal(docs).is_dir()


def test_clear_refuses_with_no_round_comment_and_keeps_the_copy(
    docs: Path, planning: list[IssueComment], capsys: Cap
) -> None:
    scratch = _scratch(docs, "S2")
    code, out, err = _run(capsys, _clear_argv("S2"))
    assert (code, out) == (3, "")
    assert "Post the round comment and confirm it is listed" in err
    assert "only copy of the round's findings" in err
    assert (scratch / "findings.md").read_text(encoding="utf-8") == "finding\n"


@pytest.mark.parametrize(("scratch_id", "comment"), [("S1", SPEC_TEN), ("S10", SPEC_ONE)])
def test_round_one_comment_does_not_satisfy_round_ten(
    docs: Path,
    planning: list[IssueComment],
    capsys: Cap,
    scratch_id: str,
    comment: str,
) -> None:
    scratch = _scratch(docs, scratch_id)
    planning.append(_comment(comment))
    code, _out, _err = _run(capsys, _clear_argv(scratch_id))
    assert code == 3
    assert scratch.is_dir()


def test_a_kept_copy_is_refused_until_the_human_rules(
    docs: Path, planning: list[IssueComment], capsys: Cap
) -> None:
    scratch = _scratch(docs, "S2")
    planning.append(_comment(f"{SPEC_TWO}\n\nThe scratch copy kept until the human rules."))
    code, out, err = _run(capsys, _clear_argv("S2"))
    assert (code, out) == (3, "")
    assert "kept until the human rules" in err
    assert scratch.is_dir()


def test_one_kept_matching_comment_refuses_even_with_a_clean_one(
    docs: Path, planning: list[IssueComment], capsys: Cap
) -> None:
    scratch = _scratch(docs, "S2")
    planning.append(_comment(SPEC_TWO, cid=1))
    planning.append(_comment(f"{SPEC_TWO}\nscratch copy kept", cid=2, at=LATER_TIME))
    code, _out, _err = _run(capsys, _clear_argv("S2"))
    assert code == 3
    assert scratch.is_dir()


@pytest.mark.parametrize("depth", [0, 1, 2, 3, 4])
def test_an_absent_directory_is_a_note_not_a_failure(
    docs: Path, planning: list[IssueComment], capsys: Cap, depth: int
) -> None:
    """The first *depth* levels of ``build/.vergil-state/design-review/7/S2`` exist, mode 700."""
    build = docs / "build"
    state = build / ".vergil-state"
    review = state / "design-review"
    levels = [build, state, review, review / "7"]
    for level in levels[:depth]:
        level.mkdir(mode=0o700)
    code, out, err = _run(capsys, _clear_argv("S2"))
    assert (code, out) == (0, "")
    assert "nothing to clear" in err


def test_a_round_directory_that_is_a_file_is_refused(
    docs: Path, planning: list[IssueComment], capsys: Cap
) -> None:
    seal = _seal(docs)
    (seal / "S2").write_text("not a directory\n", encoding="utf-8")
    planning.append(_comment(SPEC_TWO))
    code, _out, err = _run(capsys, _clear_argv("S2"))
    assert code == 1
    assert "is not a directory" in err
    assert (seal / "S2").is_file()


def _outside(docs: Path) -> Path:
    """A directory outside the state tree that holds a round's copy, for a link to point at."""
    outside = docs.parent / "outside"
    (outside / "S2").mkdir(parents=True)
    (outside / "S2" / "findings.md").write_text("finding\n", encoding="utf-8")
    return outside


def test_a_symlinked_round_directory_is_refused_and_its_target_kept(
    docs: Path, planning: list[IssueComment], capsys: Cap
) -> None:
    seal = _seal(docs)
    outside = _outside(docs)
    (seal / "S2").symlink_to(outside / "S2", target_is_directory=True)
    planning.append(_comment(SPEC_TWO))
    code, _out, err = _run(capsys, _clear_argv("S2"))
    assert code == 1
    assert "is a symlink" in err
    assert (outside / "S2" / "findings.md").is_file()
    assert (seal / "S2").is_symlink()


def test_a_symlinked_issue_directory_is_refused_and_its_target_kept(
    docs: Path, planning: list[IssueComment], capsys: Cap
) -> None:
    seal = _seal(docs)
    outside = _outside(docs)
    seal.rmdir()
    seal.symlink_to(outside, target_is_directory=True)
    planning.append(_comment(SPEC_TWO))
    code, _out, err = _run(capsys, _clear_argv("S2"))
    assert code == 1
    assert "is a symlink" in err
    assert (outside / "S2" / "findings.md").is_file()


def test_a_read_failure_on_the_comments_is_an_error_and_keeps_the_copy(
    docs: Path, monkeypatch: pytest.MonkeyPatch, capsys: Cap
) -> None:
    scratch = _scratch(docs, "S2")

    def unreadable(*_args: object, **_kwargs: object) -> Stream:
        raise trust.TrustReadError("gh api", "the comments could not be read in full")

    monkeypatch.setattr(comments, "read_stream", unreadable)
    monkeypatch.setattr(vrg_design_round, "load_trusted_authors", _no_authors)
    monkeypatch.setattr(github, "target_org", _no_org)
    code, out, err = _run(capsys, _clear_argv("S2"))
    assert (code, out) == (1, "")
    assert "could not be read in full" in err
    assert scratch.is_dir()


def test_a_clone_of_another_repository_is_refused(
    docs: Path, planning: list[IssueComment], capsys: Cap
) -> None:
    scratch = _scratch(docs, "S2")
    planning.append(_comment(SPEC_TWO))
    _git(docs, "remote", "set-url", "origin", WIDGET_URL)
    code, _out, err = _run(capsys, _clear_argv("S2"))
    assert code == 1
    assert "origin" in err
    assert scratch.is_dir()


# --- arguments: a usage error is exit 2 --------------------------------------------


@pytest.mark.parametrize(
    "argv",
    [
        ["clear", *ISSUE_ARG, "--round", "X1"],
        ["clear", *ISSUE_ARG, "--round", "S0x"],
        ["clear", "--issue", "not-an-issue", "--round", "S1"],
        ["orphans", *ISSUE_ARG, "--epic", "0", "--worktree", "."],
        ["orphans", *ISSUE_ARG, "--epic", "5"],
    ],
)
def test_a_bad_argument_is_a_usage_error(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as excinfo:
        vrg_design_round.main(argv)
    assert excinfo.value.code == 2


# --- the round heading and the verdict (library) -----------------------------------


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (SPEC_TWO, ("spec pushback", 2)),
        ("Design review: plan pushback round 3: x", ("plan pushback", 3)),
        ("Design review: alignment round 1:\nmore", ("alignment", 1)),
        ("Design review: alignment round 1:\r\nmore", ("alignment", 1)),
        ("Design review: alignment round 1 (no colon)", None),
        ("Not a review\nDesign review: spec pushback round 2:", None),
        ("", None),
    ],
)
def test_the_heading_names_the_stage_and_round(body: str, expected: object) -> None:
    assert heading_round(body) == expected


def test_a_round_id_maps_to_its_stage_and_number() -> None:
    assert round_key("A12") == ("alignment", 12)
    with pytest.raises(StateDirError):
        round_key("Q1")


def test_judge_round_has_three_verdicts() -> None:
    assert judge_round([], "S2") is Verdict.NO_COMMENT
    assert judge_round([_comment(SPEC_TWO)], "S2") is Verdict.CLEAR
    assert judge_round([_comment(f"{SPEC_TWO}\nscratch copy kept")], "S2") is Verdict.KEPT


# --- orphans: real git commits, fake comments ---------------------------------------


def _commit(docs: Path, subject: str, when: str) -> str:
    """An empty commit with *subject*, committed at *when*; return its full SHA."""
    _git(docs, "commit", "-q", "--allow-empty", "-m", subject, when=when)
    return _git(docs, "rev-parse", "HEAD")


def _base(docs: Path) -> str:
    return _git(docs, "rev-parse", "HEAD")


def _orphans_argv(base: str, *, epic: int = 5, worktree: Path | None = None) -> list[str]:
    return [
        "orphans",
        *ISSUE_ARG,
        "--epic",
        str(epic),
        "--worktree",
        str(worktree if worktree is not None else "."),
        "--base",
        base,
    ]


def test_a_round_commit_with_no_round_comment_is_reported(
    docs: Path, planning: list[IssueComment], capsys: Cap
) -> None:
    base = _base(docs)
    spec = _commit(docs, "docs(epic-5): add the spec", "2026-01-01T10:00:00+00:00")
    planning.append(_comment(SPEC_ONE))
    orphan = _commit(docs, "docs(epic-5): record round S1", "2026-01-03T10:00:00+00:00")
    code, out, err = _run(capsys, _orphans_argv(base))
    assert code == 3
    assert out == f"{orphan}\t2026-01-03T10:00:00+00:00\tdocs(epic-5): record round S1\n"
    assert spec not in out
    assert "Stop: show the human each commit" in err
    assert "do not reconstruct" in err


@pytest.mark.parametrize("prefix_len", [40, 7], ids=["full-sha", "short-sha"])
def test_a_commit_named_by_a_round_comment_is_accounted(
    docs: Path, planning: list[IssueComment], capsys: Cap, prefix_len: int
) -> None:
    """The commit's committer time is after the comment, so only its name accounts for it."""
    base = _base(docs)
    named = _commit(docs, "docs(epic-5): record round S1", "2026-01-03T10:00:00+00:00")
    planning.append(_comment(f"{SPEC_ONE}\nCommit {named[:prefix_len]} holds it."))
    code, out, _err = _run(capsys, _orphans_argv(base))
    assert (code, out) == (0, "")


def test_a_commit_before_the_latest_round_comment_is_not_flagged(
    docs: Path, planning: list[IssueComment], capsys: Cap
) -> None:
    base = _base(docs)
    _commit(docs, "docs(epic-5): add the plan", "2026-01-01T10:00:00+00:00")
    planning.append(_comment(SPEC_ONE, at=ROUND_TIME))
    code, out, _err = _run(capsys, _orphans_argv(base))
    assert (code, out) == (0, "")


def test_with_no_round_comment_there_are_no_orphans(
    docs: Path, planning: list[IssueComment], capsys: Cap
) -> None:
    base = _base(docs)
    _commit(docs, "docs(epic-5): add the spec", "2026-01-01T10:00:00+00:00")
    code, out, _err = _run(capsys, _orphans_argv(base))
    assert (code, out) == (0, "")


def test_commits_outside_the_epic_prefix_are_ignored(
    docs: Path, planning: list[IssueComment], capsys: Cap
) -> None:
    base = _base(docs)
    planning.append(_comment(SPEC_ONE, at=ROUND_TIME))
    _commit(docs, "feat: a change to the tool", "2026-01-03T10:00:00+00:00")
    _commit(docs, "docs(epic-50): another epic", "2026-01-03T10:00:00+00:00")
    code, out, _err = _run(capsys, _orphans_argv(base, epic=5))
    assert (code, out) == (0, "")


def test_an_unreadable_worktree_is_an_error(
    docs: Path, planning: list[IssueComment], tmp_path: Path, capsys: Cap
) -> None:
    planning.append(_comment(SPEC_ONE))
    plain = tmp_path / "plain"
    plain.mkdir()
    code, out, err = _run(capsys, _orphans_argv("HEAD", worktree=plain))
    assert (code, out) == (1, "")
    assert "git failed" in err


def test_a_comment_read_failure_is_an_error(
    docs: Path, monkeypatch: pytest.MonkeyPatch, capsys: Cap
) -> None:
    base = _base(docs)

    def unreadable(*_args: object, **_kwargs: object) -> Stream:
        raise RulingError("the comment stream is malformed")

    monkeypatch.setattr(comments, "read_stream", unreadable)
    monkeypatch.setattr(vrg_design_round, "load_trusted_authors", _no_authors)
    monkeypatch.setattr(github, "target_org", _no_org)
    code, out, err = _run(capsys, _orphans_argv(base))
    assert (code, out) == (1, "")
    assert "malformed" in err


def test_a_round_comment_without_a_zone_is_an_error(
    docs: Path, planning: list[IssueComment], capsys: Cap
) -> None:
    base = _base(docs)
    _commit(docs, "docs(epic-5): add the spec", "2026-01-01T10:00:00+00:00")
    planning.append(_comment(SPEC_ONE, at="2026-01-02T10:00:00"))
    code, out, err = _run(capsys, _orphans_argv(base))
    assert (code, out) == (1, "")
    assert "has a time with no zone" in err


def test_a_git_record_that_is_not_three_fields_is_an_error(
    docs: Path, planning: list[IssueComment], monkeypatch: pytest.MonkeyPatch, capsys: Cap
) -> None:
    base = _base(docs)
    planning.append(_comment(SPEC_ONE))
    monkeypatch.setattr(git, "read_output", lambda *_args: "only-one-field\0")
    code, out, err = _run(capsys, _orphans_argv(base))
    assert (code, out) == (1, "")
    assert "not sha, date and subject" in err


# --- the library's orphan rule -------------------------------------------------------


def test_orphan_commits_with_no_round_comment_is_empty() -> None:
    commit = Commit("a" * 40, "2026-01-03T10:00:00+00:00", "docs(epic-5): x")
    assert orphan_commits([commit], [], 5) == []


def test_orphan_commits_lists_commits_after_the_latest_round_comment() -> None:
    commit = Commit("a" * 40, "2026-01-03T10:00:00+00:00", "docs(epic-5): x")
    later = Commit("b" * 40, "2026-01-05T10:00:00+00:00", "docs(epic-5): y")
    assert orphan_commits([commit, later], [_comment(SPEC_ONE)], 5) == [commit, later]


def test_a_commit_time_with_no_zone_is_an_error() -> None:
    commit = Commit("a" * 40, "2026-01-03T10:00:00", "docs(epic-5): x")
    with pytest.raises(DesignRoundError, match="has a time with no zone"):
        orphan_commits([commit], [_comment(SPEC_ONE)], 5)


def test_a_round_comment_with_no_time_is_an_error() -> None:
    commit = Commit("a" * 40, "2026-01-03T10:00:00+00:00", "docs(epic-5): x")
    with pytest.raises(DesignRoundError, match="no readable time"):
        orphan_commits([commit], [_comment(SPEC_ONE, at="")], 5)


def test_a_comment_that_is_not_a_round_is_ignored_for_orphans() -> None:
    commit = Commit("a" * 40, "2026-01-03T10:00:00+00:00", "docs(epic-5): x")
    chat = _comment("Just a remark, no round heading", at="")
    assert orphan_commits([commit], [chat], 5) == []


def test_an_unrelated_hex_word_in_a_round_comment_names_no_commit() -> None:
    commit = Commit("a" * 40, "2026-01-05T10:00:00+00:00", "docs(epic-5): x")
    body = f"{SPEC_ONE}\nThe words bbbbbbb and {'a' * 3}z name no commit."
    assert orphan_commits([commit], [_comment(body)], 5) == [commit]
