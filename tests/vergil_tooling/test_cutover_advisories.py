"""Tests for the cutover advisory fold (epic vergil-project/.github#2172, task 10)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.vergil_tooling.forgejo_fake import OWNER, REPO, ForgeFake
from vergil_tooling.lib import security_records
from vergil_tooling.lib.cutover import advisories
from vergil_tooling.lib.epics import IssueRef
from vergil_tooling.lib.forgejo.client import ForgejoClient, ForgejoError

if TYPE_CHECKING:
    from pathlib import Path

GH_ORG = "gh-org"
TEXTS = {"GHSA-aaaa-aaaa-aaaa": ("Summary A", "Details A\nmore"), "GHSA-bbbb-bbbb-bbbb": ("B", "D")}


def _gh(n: int, org: str = GH_ORG) -> IssueRef:
    return IssueRef(org, REPO, n)


def _adv(
    ghsa: str,
    *,
    state: str = "draft",
    tracking: tuple[IssueRef, ...] = (),
    moved_to: tuple[tuple[str, str], ...] = (),
) -> security_records.Advisory:
    return security_records.Advisory(
        ghsa_id=ghsa,
        state=state,
        affected=None,
        tracking=tracking,
        external=False,
        moved_to=moved_to,
    )


class _Gh:
    """The GitHub side, patched into ``security_records``."""

    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, rows: list[security_records.Advisory]
    ) -> None:
        self.closed: list[str] = []
        self.read: list[str] = []
        monkeypatch.setattr(security_records, "list_advisories", lambda home: rows)
        monkeypatch.setattr(security_records, "read_text", self._read)
        monkeypatch.setattr(
            security_records, "set_state", lambda home, ghsa, state: self.closed.append(ghsa)
        )

    def _read(self, home: str, ghsa: str) -> tuple[str, str]:
        assert home == f"{GH_ORG}/.github"
        self.read.append(ghsa)
        return TEXTS.get(ghsa, ("S", "D"))


def _c(fake: ForgeFake) -> ForgejoClient:
    return ForgejoClient(fake.origin, "tok")


def _forge() -> ForgeFake:
    """A fake forge whose repo has the ``security`` label, as the cutover makes it."""
    fake = ForgeFake()
    fake.add_label(advisories.SECURITY_LABEL)
    return fake


def _fold(fake: ForgeFake, *, close: bool = False) -> advisories.FoldSummary:
    return advisories.fold(_c(fake), GH_ORG, OWNER, close=close)


A = "GHSA-aaaa-aaaa-aaaa"
B = "GHSA-bbbb-bbbb-bbbb"


def test_fold_writes_comment_and_label(monkeypatch: pytest.MonkeyPatch) -> None:
    _Gh(monkeypatch, [_adv(A, tracking=(_gh(1),))])
    with _forge() as fake:
        fake.add_issue(1)
        summary = _fold(fake)
        body = fake.comments[1][0]["body"]
        labels = [x["name"] for x in fake.issues[1]["labels"]]
    assert body == f"<!-- advisory: {A} -->\nSummary A\n\nDetails A\nmore"
    assert labels == ["security"]
    assert summary == advisories.FoldSummary(
        written=1, present=0, refused=[], listed_apart=[], skipped_moved=[], closed=0
    )


def test_fold_twice_writes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    _Gh(monkeypatch, [_adv(A, tracking=(_gh(1),))])
    with _forge() as fake:
        fake.add_issue(1)
        _fold(fake)
        before = len(fake.calls("POST"))
        summary = _fold(fake)
        after = len(fake.calls("POST"))
    assert before == after
    assert (summary.written, summary.present) == (0, 1)


def test_untracked_advisory_refused_others_written(monkeypatch: pytest.MonkeyPatch) -> None:
    _Gh(monkeypatch, [_adv(A), _adv(B, tracking=(_gh(2),))])
    with _forge() as fake:
        fake.add_issue(2)
        summary = _fold(fake)
        written = fake.comments
    assert summary.refused == [A]
    assert summary.written == 1
    assert list(written) == [2]


def test_open_advisory_tracking_outside_the_org_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _Gh(monkeypatch, [_adv(A, tracking=(_gh(1), _gh(2, "other")))])
    with _forge() as fake:
        fake.add_issue(1)
        summary = _fold(fake)
        written = fake.comments
    assert summary.refused == [A]
    assert not written


def test_closed_advisory_folded(monkeypatch: pytest.MonkeyPatch) -> None:
    _Gh(monkeypatch, [_adv(A, state="closed", tracking=(_gh(1),))])
    with _forge() as fake:
        fake.add_issue(1)
        summary = _fold(fake)
    assert summary.written == 1
    assert summary.listed_apart == []


def test_closed_untracked_advisory_listed_apart_exit_0(monkeypatch: pytest.MonkeyPatch) -> None:
    _Gh(
        monkeypatch,
        [
            _adv(A, state="closed"),
            _adv(B, state="closed", tracking=(_gh(1), _gh(9, "other"))),
        ],
    )
    with _forge() as fake:
        fake.add_issue(1)
        summary = _fold(fake)
    assert summary.refused == []
    assert summary.written == 1
    assert len(summary.listed_apart) == 2
    assert A in summary.listed_apart[0]
    assert "tracks no issue" in summary.listed_apart[0]
    assert B in summary.listed_apart[1]
    assert "other/repo#9" in summary.listed_apart[1]


def test_moved_original_skipped_exit_0(monkeypatch: pytest.MonkeyPatch) -> None:
    gh = _Gh(monkeypatch, [_adv(A, state="closed", moved_to=(("elsewhere", B),))])
    with _forge() as fake:
        summary = _fold(fake, close=True)
        calls = fake.requests
    assert summary.skipped_moved == [A]
    assert summary.refused == [] and summary.written == 0 and summary.closed == 0
    assert [r[:2] for r in calls] == [("GET", "/api/v1/user")]
    assert gh.read == []


def test_close_closes_open_advisory_after_write(monkeypatch: pytest.MonkeyPatch) -> None:
    gh = _Gh(monkeypatch, [_adv(A, tracking=(_gh(1),))])
    with _forge() as fake:
        fake.add_issue(1)
        summary = _fold(fake, close=True)
    assert gh.closed == [A]
    assert summary.closed == 1


def test_close_leaves_closed_advisory_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    gh = _Gh(monkeypatch, [_adv(A, state="closed", tracking=(_gh(1),))])
    with _forge() as fake:
        fake.add_issue(1)
        summary = _fold(fake, close=True)
    assert gh.closed == []
    assert summary.closed == 0


def test_without_close_closes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    gh = _Gh(monkeypatch, [_adv(A, tracking=(_gh(1),))])
    with _forge() as fake:
        fake.add_issue(1)
        _fold(fake)
    assert gh.closed == []


def test_close_only_after_all_written(monkeypatch: pytest.MonkeyPatch) -> None:
    gh = _Gh(monkeypatch, [_adv(A, tracking=(_gh(1), _gh(2)))])
    with _forge() as fake:
        fake.add_issue(1)  # issue 2 does not exist on the forge
        with pytest.raises(ForgejoError):
            _fold(fake, close=True)
    assert gh.closed == []


def test_close_covers_an_already_present_advisory(monkeypatch: pytest.MonkeyPatch) -> None:
    gh = _Gh(monkeypatch, [_adv(A, tracking=(_gh(1),))])
    with _forge() as fake:
        fake.add_issue(1)
        _fold(fake)
        summary = _fold(fake, close=True)
    assert gh.closed == [A]
    assert (summary.written, summary.present, summary.closed) == (0, 1, 1)


def test_triage_advisory_counts_as_open(monkeypatch: pytest.MonkeyPatch) -> None:
    _Gh(monkeypatch, [_adv(A, state="triage")])
    with _forge() as fake:
        summary = _fold(fake)
    assert summary.refused == [A]


def test_details_file_deleted_after_write(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(advisories.tempfile, "tempdir", str(tmp_path))
    _Gh(monkeypatch, [_adv(A, tracking=(_gh(1),))])
    with _forge() as fake:
        fake.add_issue(1)
        _fold(fake)
    assert list(tmp_path.iterdir()) == []


def test_details_file_deleted_on_an_exception(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(advisories.tempfile, "tempdir", str(tmp_path))
    _Gh(monkeypatch, [_adv(A, tracking=(_gh(2),))])
    with _forge() as fake, pytest.raises(ForgejoError):
        _fold(fake)  # issue 2 does not exist
    assert list(tmp_path.iterdir()) == []


def test_details_file_is_private(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(advisories.tempfile, "tempdir", str(tmp_path))
    modes: list[int] = []
    real = advisories._post

    def spy(c: ForgejoClient, ref: IssueRef, path: Path) -> None:
        modes.append(path.stat().st_mode & 0o777)
        real(c, ref, path)

    monkeypatch.setattr(advisories, "_post", spy)
    _Gh(monkeypatch, [_adv(A, tracking=(_gh(1),))])
    with _forge() as fake:
        fake.add_issue(1)
        _fold(fake)
    assert modes == [0o600]


def test_text_read_once_for_several_issues_and_not_when_present(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gh = _Gh(monkeypatch, [_adv(A, tracking=(_gh(1), _gh(2)))])
    with _forge() as fake:
        fake.add_issue(1)
        fake.add_issue(2)
        _fold(fake)
        _fold(fake)
    assert gh.read == [A]


def _marker_comment(ghsa: str, *, author: str, fake: ForgeFake, number: int = 1) -> None:
    fake.add_comment(number, f"{advisories.marker(ghsa)}\nS\n\nD", author=author)


def test_a_marker_posted_by_the_folding_account_is_present(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _Gh(monkeypatch, [_adv(A, tracking=(_gh(1),))])
    with _forge() as fake:
        fake.add_issue(1)
        _marker_comment(A, author="agent", fake=fake)
        summary = _fold(fake)
        posts = fake.calls("POST")
    assert (summary.written, summary.present) == (0, 1)
    assert not posts


@pytest.mark.parametrize("poster", ["Ghost", "mallory"])
def test_a_marker_posted_by_another_account_is_not_present(
    monkeypatch: pytest.MonkeyPatch, poster: str
) -> None:
    _Gh(monkeypatch, [_adv(A, tracking=(_gh(1),))])
    with _forge() as fake:
        fake.add_issue(1)
        _marker_comment(A, author=poster, fake=fake)
        summary = _fold(fake)
        bodies = [c["body"] for c in fake.comments[1]]
    assert (summary.written, summary.present) == (1, 0)
    assert len(bodies) == 2
    assert bodies[1].startswith(f"{advisories.marker(A)}\n")


def test_a_marker_posted_by_the_folding_account_in_another_case_is_present(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _Gh(monkeypatch, [_adv(A, tracking=(_gh(1),))])
    with _forge() as fake:
        fake.add_issue(1)
        _marker_comment(A, author="AGENT", fake=fake)
        summary = _fold(fake)
    assert (summary.written, summary.present) == (0, 1)


def test_the_folding_account_is_the_forge_user_read_once_per_fold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _Gh(monkeypatch, [_adv(A, tracking=(_gh(1),)), _adv(B, tracking=(_gh(2),))])
    with _forge() as fake:
        fake.login = "robot"
        fake.add_issue(1)
        fake.add_issue(2)
        first = _fold(fake)
        reads = [r for r in fake.calls("GET") if r[1] == "/api/v1/user"]
        summary = _fold(fake)
        reads_after = [r for r in fake.calls("GET") if r[1] == "/api/v1/user"]
    assert len(reads) == 1
    assert len(reads_after) == 2
    assert (first.written, first.present) == (2, 0)
    assert (summary.written, summary.present) == (0, 2)


def test_a_failed_user_read_fails_the_fold(monkeypatch: pytest.MonkeyPatch) -> None:
    _Gh(monkeypatch, [_adv(A, tracking=(_gh(1),))])
    with _forge() as fake:
        fake.add_issue(1)
        fake.force("GET", "/api/v1/user", 500, {"message": "down"})
        with pytest.raises(ForgejoError, match="/user"):
            _fold(fake)
        assert not fake.calls("POST")


@pytest.mark.parametrize("answer", [["agent"], {"id": 1}, {"login": ""}, {"login": 7}])
def test_a_user_read_without_a_login_fails_the_fold(
    monkeypatch: pytest.MonkeyPatch, answer: object
) -> None:
    _Gh(monkeypatch, [_adv(A, tracking=(_gh(1),))])
    with _forge() as fake:
        fake.add_issue(1)
        fake.force("GET", "/api/v1/user", 200, answer)
        with pytest.raises(ForgejoError, match="did not name a login"):
            _fold(fake)
        assert not fake.calls("POST")


def test_forge_org_remaps_refs(monkeypatch: pytest.MonkeyPatch) -> None:
    _Gh(monkeypatch, [_adv(A, tracking=(IssueRef(GH_ORG, REPO, 1),))])
    with _forge() as fake:
        fake.add_issue(1)
        _fold(fake)
        paths = [r[1] for r in fake.calls("POST")]
    assert all(p.startswith(f"/api/v1/repos/{OWNER}/{REPO}/") for p in paths)
