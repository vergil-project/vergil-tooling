"""Tests for the forge branch of the PR tools (:mod:`vergil_tooling.lib.forge_pr_flow`).

A forge PR is read from the fake forge (:class:`ForgeFake`) through a real
:class:`ForgejoClient`. A GitHub clone's repo is read from ``github.current_repo``,
which is faked, so no GitHub call is made.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.vergil_tooling.forgejo_fake import OWNER, REPO, ForgeFake
from vergil_tooling.lib import (
    finalize_watch,
    forge_access,
    forge_pr_flow,
    git,
    github,
    trust,
    trusted_authors,
)
from vergil_tooling.lib.forgejo import pulls
from vergil_tooling.lib.forgejo.client import ForgeCredentialError, ForgejoClient, ForgejoError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

SLUG = f"{OWNER}/{REPO}"
ORIGIN = "http://forge.home.arpa:3300/"
FORGE_CLONE_URL = f"{ORIGIN}{SLUG}.git"


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[ForgeFake]:
    """The fake forge, read through the machine's client; this machine's forge is :data:`ORIGIN`."""
    with ForgeFake() as forge:
        monkeypatch.setattr(forge_pr_flow, "forge_client", lambda: ForgejoClient(forge.origin, "t"))
        monkeypatch.setattr(forge_access, "configured_forge_origin", lambda: ORIGIN)
        yield forge


def _forge_clone(monkeypatch: pytest.MonkeyPatch, url: str = FORGE_CLONE_URL) -> None:
    """This clone is a forge clone whose origin is *url*."""
    monkeypatch.setattr(forge_pr_flow, "on_forge", lambda: True)
    monkeypatch.setattr(git, "remote_url", lambda remote="origin": url)


def _github_clone(monkeypatch: pytest.MonkeyPatch, repo: str = SLUG) -> None:
    """This clone is a GitHub clone, whose repo is *repo*."""
    monkeypatch.setattr(forge_pr_flow, "on_forge", lambda: False)
    monkeypatch.setattr(github, "current_repo", lambda **_kwargs: repo)


# -- on_forge -------------------------------------------------------------------


def test_on_forge_is_the_trust_layers_test(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(trust, "on_forge", lambda: True)
    assert forge_pr_flow.on_forge() is True


# -- current_repo ---------------------------------------------------------------


def test_current_repo_on_a_github_clone_is_github_current_repo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _github_clone(monkeypatch, "acme/tools")
    assert forge_pr_flow.current_repo() == "acme/tools"


def test_current_repo_on_a_forge_clone_is_its_forge_origin_repo(
    fake: ForgeFake, monkeypatch: pytest.MonkeyPatch
) -> None:
    _forge_clone(monkeypatch)
    assert forge_pr_flow.current_repo() == SLUG


def test_current_repo_refuses_a_forge_origin_that_names_no_repo(
    fake: ForgeFake, monkeypatch: pytest.MonkeyPatch
) -> None:
    _forge_clone(monkeypatch, f"{ORIGIN}only-owner")
    with pytest.raises(forge_pr_flow.ForgeFlowError, match="not a forge repository"):
        forge_pr_flow.current_repo()


# -- parse_pr_url ---------------------------------------------------------------


def test_parse_pr_url_names_the_repo_and_number(fake: ForgeFake) -> None:
    assert forge_pr_flow.parse_pr_url(f"{ORIGIN}{SLUG}/pulls/7") == (SLUG, 7)


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/acme/tools/pull/50",
        "http://other.home.arpa:3300/acme/tools/pulls/7",
        "http://forge.home.arpa:3301/acme/tools/pulls/7",
        f"{ORIGIN}{SLUG}/pulls/7/files",
        f"{ORIGIN}{SLUG}/pulls/7/",
        f"{ORIGIN}{SLUG}/pulls/x",
        f"{ORIGIN}{SLUG}/issues/7",
        f"{ORIGIN}{SLUG}/pulls/",
        f"{ORIGIN}acme/tools/extra/pulls/7",
        f"{ORIGIN}../tools/pulls/7",
        f"{ORIGIN}acme/../pulls/7",
        "",
    ],
)
def test_parse_pr_url_is_none_for_anything_but_a_forge_pr_url(fake: ForgeFake, url: str) -> None:
    assert forge_pr_flow.parse_pr_url(url) is None


def test_parse_pr_url_is_none_on_a_machine_with_no_forge(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(forge_access, "configured_forge_origin", lambda: None)
    assert forge_pr_flow.parse_pr_url(f"{ORIGIN}{SLUG}/pulls/7") is None


# -- read_pull ------------------------------------------------------------------


def test_read_pull_of_a_url_reads_that_pr(fake: ForgeFake, monkeypatch: pytest.MonkeyPatch) -> None:
    fake.add_pull(7, head="feature/7-a", head_sha="a" * 40, body="Closes #7")
    repo, pull = forge_pr_flow.read_pull(f"{ORIGIN}{SLUG}/pulls/7")
    assert repo == SLUG
    assert (pull.number, pull.base, pull.head_sha) == (7, "develop", "a" * 40)
    assert pull.body == "Closes #7"
    assert fake.calls("GET")[0][1] == f"/api/v1/repos/{SLUG}/pulls/7"


def test_read_pull_of_a_bare_number_is_in_this_clones_repo(
    fake: ForgeFake, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake.add_pull(8, head="feature/8-a")
    _forge_clone(monkeypatch)
    repo, pull = forge_pr_flow.read_pull("8")
    assert (repo, pull.number) == (SLUG, 8)


def test_read_pull_of_a_bare_number_on_a_github_clone_uses_its_repo(
    fake: ForgeFake, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake.add_pull(9, head="feature/9-a")
    _github_clone(monkeypatch)
    repo, pull = forge_pr_flow.read_pull("9")
    assert (repo, pull.number) == (SLUG, 9)


def test_read_pull_refuses_a_pr_that_is_neither_a_number_nor_a_forge_url(
    fake: ForgeFake,
) -> None:
    with pytest.raises(forge_pr_flow.ForgeFlowError, match="neither a PR number"):
        forge_pr_flow.read_pull("https://github.com/acme/tools/pull/50")


def test_read_pull_refuses_a_non_ascii_number(fake: ForgeFake) -> None:
    with pytest.raises(forge_pr_flow.ForgeFlowError, match="neither a PR number"):
        forge_pr_flow.read_pull("٣")


def test_read_pull_propagates_a_forge_read_failure(
    fake: ForgeFake, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ForgejoError) as exc:
        forge_pr_flow.read_pull(f"{ORIGIN}{SLUG}/pulls/99")
    assert exc.value.status == 404  # noqa: PLR2004


# -- open_pull ------------------------------------------------------------------

HEAD = "feature/7-a"
HEAD_SHA = "a" * 40
CREATE_PATH = f"/api/v1/repos/{SLUG}/pulls"


def test_open_pull_makes_one_create_request_and_returns_its_url(fake: ForgeFake) -> None:
    url = forge_pr_flow.open_pull(SLUG, HEAD, "develop", "T", "the body", HEAD_SHA)
    assert url == f"{fake.origin}{SLUG}/pulls/100"
    posts = fake.calls("POST")
    assert [(path, payload) for _method, path, _auth, payload in posts] == [
        (CREATE_PATH, {"head": HEAD, "base": "develop", "title": "T", "body": "the body"})
    ]


def test_open_pull_never_asks_for_a_merge(fake: ForgeFake) -> None:
    forge_pr_flow.open_pull(SLUG, HEAD, "develop", "T", "", HEAD_SHA)
    assert [path for _method, path, _auth, _payload in fake.calls()] == [CREATE_PATH]


def test_open_pull_adopts_the_pr_a_failed_create_left(fake: ForgeFake) -> None:
    fake.force("POST", CREATE_PATH, 409, {"message": "pull request already exists"})
    fake.add_pull(7, head=HEAD, title="T", head_sha=HEAD_SHA)
    url = forge_pr_flow.open_pull(SLUG, HEAD, "develop", "T", "", HEAD_SHA)
    assert url == f"{fake.origin}{SLUG}/pulls/7"


@pytest.mark.parametrize(
    ("head_sha", "title", "same_repo"),
    [
        ("b" * 40, "T", True),
        (HEAD_SHA, "another title", True),
        (HEAD_SHA, "T", False),
    ],
    ids=["other-head", "other-title", "a-fork"],
)
def test_open_pull_refuses_another_open_pr_of_the_branch(
    fake: ForgeFake, head_sha: str, title: str, same_repo: bool
) -> None:
    fake.force("POST", CREATE_PATH, 409, {"message": "pull request already exists"})
    fake.add_pull(7, head=HEAD, head_sha=head_sha, title=title, same_repo=same_repo)
    with pytest.raises(forge_pr_flow.ForgeFlowError, match="not this submit's PR") as exc:
        forge_pr_flow.open_pull(SLUG, HEAD, "develop", "T", "", HEAD_SHA)
    assert f"PR #7 ({fake.origin}{SLUG}/pulls/7)" in str(exc.value)
    assert isinstance(exc.value.__cause__, ForgejoError)


def test_open_pull_refuses_several_open_prs_of_the_branch(fake: ForgeFake) -> None:
    fake.force("POST", CREATE_PATH, 409, {"message": "pull request already exists"})
    fake.add_pull(7, head=HEAD, title="T", head_sha=HEAD_SHA)
    fake.add_pull(8, head=HEAD, title="T", head_sha=HEAD_SHA)
    with pytest.raises(forge_pr_flow.ForgeFlowError, match="not this submit's PR") as exc:
        forge_pr_flow.open_pull(SLUG, HEAD, "develop", "T", "", HEAD_SHA)
    assert f"PR #7 ({fake.origin}{SLUG}/pulls/7)" in str(exc.value)
    assert f"PR #8 ({fake.origin}{SLUG}/pulls/8)" in str(exc.value)


def test_open_pull_names_the_failed_create_when_no_pr_is_open(fake: ForgeFake) -> None:
    fake.force("POST", CREATE_PATH, 409, {"message": "pull request already exists"})
    with pytest.raises(forge_pr_flow.ForgeFlowError, match="could not open a PR of") as exc:
        forge_pr_flow.open_pull(SLUG, HEAD, "develop", "T", "", HEAD_SHA)
    assert f"could not open a PR of {HEAD} into develop on {SLUG}" in str(exc.value)
    assert isinstance(exc.value.__cause__, ForgejoError)


def test_open_pull_ignores_an_open_pr_into_another_base(fake: ForgeFake) -> None:
    fake.force("POST", CREATE_PATH, 409, {"message": "pull request already exists"})
    fake.add_pull(7, head=HEAD, base="release", title="T", head_sha=HEAD_SHA)
    with pytest.raises(forge_pr_flow.ForgeFlowError, match="could not open a PR of"):
        forge_pr_flow.open_pull(SLUG, HEAD, "develop", "T", "", HEAD_SHA)


# -- watch ----------------------------------------------------------------------


class _Clock:
    """A fake clock: ``sleep`` moves it on, after *on_sleep* runs (a test merges a PR there)."""

    def __init__(self, on_sleep: Callable[[], None] | None = None) -> None:
        self.now = 0.0
        self.slept: list[float] = []
        self._on_sleep = on_sleep

    def monotonic(self) -> float:
        return self.now

    def sleep(self, secs: float) -> None:
        self.slept.append(secs)
        if self._on_sleep is not None:
            self._on_sleep()
        self.now += secs


def _watch(numbers: list[int], clock: _Clock) -> list[finalize_watch.PRResult]:
    """Watch PRs *numbers* by their URLs on the configured forge, against *clock*."""
    prs = [f"{ORIGIN}{SLUG}/pulls/{number}" for number in numbers]
    return forge_pr_flow.watch(prs, interval=15.0, sleep=clock.sleep, monotonic=clock.monotonic)


def _url(fake: ForgeFake, number: int) -> str:
    """The URL the watch reports PR *number* by: the forge the client reads."""
    return f"{fake.origin}{SLUG}/pulls/{number}"


def test_watch_reports_a_pr_merged_during_the_wait(
    fake: ForgeFake, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _forge_clone(monkeypatch)
    fake.add_pull(7, head="feature/7-a", title="T", head_sha=HEAD_SHA)
    clock = _Clock(on_sleep=lambda: fake.merge_pull(7, merge_sha="c" * 40))
    results = _watch([7], clock)
    assert results == [
        finalize_watch.PRResult(
            pr=_url(fake, 7),
            outcome="merged",
            detail="",
            head="c" * 40,
            title="T",
            branch="feature/7-a",
            labels=(),
        )
    ]
    assert clock.slept == [15.0]
    assert capsys.readouterr().err == f"waiting for the human to merge {_url(fake, 7)}\n"


def test_watch_merged_without_a_merge_sha_is_its_head(
    fake: ForgeFake, monkeypatch: pytest.MonkeyPatch
) -> None:
    _forge_clone(monkeypatch)
    fake.add_pull(7, head="feature/7-a", head_sha=HEAD_SHA, state="closed", merged=True)
    [result] = _watch([7], _Clock())
    assert (result.outcome, result.head) == ("merged", HEAD_SHA)


def test_watch_reports_a_pr_closed_without_a_merge(
    fake: ForgeFake, monkeypatch: pytest.MonkeyPatch
) -> None:
    _forge_clone(monkeypatch)
    fake.add_pull(7, head="feature/7-a", head_sha=HEAD_SHA)
    clock = _Clock(on_sleep=lambda: fake.close_pull(7))
    [result] = _watch([7], clock)
    assert (result.outcome, result.detail, result.head) == (
        "failed: closed",
        "closed without a merge",
        HEAD_SHA,
    )


def test_watch_times_out_a_pr_still_open_at_the_deadline(
    fake: ForgeFake, monkeypatch: pytest.MonkeyPatch
) -> None:
    _forge_clone(monkeypatch)
    monkeypatch.setenv(finalize_watch.DEADLINE_ENV, "30")
    fake.add_pull(7, head="feature/7-a", head_sha=HEAD_SHA)
    clock = _Clock()
    [result] = _watch([7], clock)
    assert (result.outcome, result.detail, result.head) == (
        "timed out",
        "still open at the deadline",
        HEAD_SHA,
    )
    assert clock.slept == [15.0, 15.0]


def test_watch_shares_one_deadline_and_still_reads_each_pr_once(
    fake: ForgeFake, monkeypatch: pytest.MonkeyPatch
) -> None:
    _forge_clone(monkeypatch)
    monkeypatch.setenv(finalize_watch.DEADLINE_ENV, "30")
    fake.add_pull(7, head="feature/7-a", head_sha=HEAD_SHA)
    fake.add_pull(8, head="feature/8-b", head_sha=HEAD_SHA, state="closed", merged=True)
    clock = _Clock()
    results = _watch([7, 8], clock)
    # PR 7 spends the whole deadline; PR 8 is read once after it, and is merged.
    assert [(r.pr, r.outcome) for r in results] == [
        (_url(fake, 7), "timed out"),
        (_url(fake, 8), "merged"),
    ]
    assert clock.slept == [15.0, 15.0]


def test_watch_times_out_a_pr_not_yet_read_past_the_deadline(
    fake: ForgeFake, monkeypatch: pytest.MonkeyPatch
) -> None:
    _forge_clone(monkeypatch)
    monkeypatch.setenv(finalize_watch.DEADLINE_ENV, "30")
    fake.add_pull(7, head="feature/7-a", head_sha=HEAD_SHA)
    fake.add_pull(8, head="feature/8-b", head_sha=HEAD_SHA)
    clock = _Clock()
    results = _watch([7, 8], clock)
    assert [r.outcome for r in results] == ["timed out", "timed out"]
    # The second PR is read at the deadline, so it waits for nothing more.
    assert clock.slept == [15.0, 15.0]


def test_watch_watches_a_repeated_pr_once(fake: ForgeFake, monkeypatch: pytest.MonkeyPatch) -> None:
    _forge_clone(monkeypatch)
    fake.add_pull(7, head="feature/7-a", head_sha=HEAD_SHA, state="closed", merged=True)
    results = _watch([7, 7], _Clock())
    assert [r.outcome for r in results] == ["merged"]


def test_watch_takes_a_bare_number_in_this_clones_repo(
    fake: ForgeFake, monkeypatch: pytest.MonkeyPatch
) -> None:
    _forge_clone(monkeypatch)
    monkeypatch.setattr(forge_pr_flow, "current_repo", lambda: SLUG)
    fake.add_pull(7, head="feature/7-a", head_sha=HEAD_SHA, state="closed", merged=True)
    clock = _Clock()
    [result] = forge_pr_flow.watch(["7"], sleep=clock.sleep, monotonic=clock.monotonic)
    assert (result.pr, result.outcome) == (_url(fake, 7), "merged")


def test_watch_refuses_a_pr_that_is_neither_a_number_nor_a_forge_url(
    fake: ForgeFake, monkeypatch: pytest.MonkeyPatch
) -> None:
    _forge_clone(monkeypatch)
    with pytest.raises(finalize_watch.FinalizeWatchError, match="neither a PR number"):
        forge_pr_flow.watch(["https://github.com/o/r/pull/3"], sleep=_Clock().sleep)


def test_watch_names_a_pr_the_forge_cannot_read(
    fake: ForgeFake, monkeypatch: pytest.MonkeyPatch
) -> None:
    _forge_clone(monkeypatch)
    with pytest.raises(finalize_watch.FinalizeWatchError, match="could not read") as exc:
        _watch([99], _Clock())
    assert _url(fake, 99) in str(exc.value)
    assert isinstance(exc.value.__cause__, ForgejoError)


def test_watch_names_a_missing_forge_credential(
    fake: ForgeFake, monkeypatch: pytest.MonkeyPatch
) -> None:
    _forge_clone(monkeypatch)

    def no_credential() -> ForgejoClient:
        raise ForgeCredentialError("no forge credential at /x/token")

    monkeypatch.setattr(forge_pr_flow, "forge_client", no_credential)
    with pytest.raises(finalize_watch.FinalizeWatchError, match="no forge credential"):
        _watch([7], _Clock())


def test_watch_refuses_a_malformed_deadline(
    fake: ForgeFake, monkeypatch: pytest.MonkeyPatch
) -> None:
    _forge_clone(monkeypatch)
    monkeypatch.setenv(finalize_watch.DEADLINE_ENV, "soon")
    with pytest.raises(ValueError, match="VRG_FINALIZE_DEADLINE"):
        _watch([7], _Clock())


# -- author_judgement -----------------------------------------------------------

_AUTHORS = trusted_authors.TrustedAuthors(human=("human",), agents=("agent",))


def _pull_by(author: str) -> pulls.Pull:
    return pulls.Pull(
        number=7,
        url=_url_of(7),
        title="T",
        head="feature/7-a",
        head_sha=HEAD_SHA,
        base="develop",
        state="open",
        merged=False,
        merge_sha=None,
        author=author,
        created_at="",
        same_repo=True,
    )


def _url_of(number: int) -> str:
    return f"{ORIGIN}{SLUG}/pulls/{number}"


@pytest.mark.parametrize(
    ("author", "role"),
    [("human", trust.Role.HUMAN), ("agent", trust.Role.AGENTS)],
    ids=["human", "agent"],
)
def test_author_judgement_gives_a_trusted_author_its_role(author: str, role: trust.Role) -> None:
    judgement = forge_pr_flow.author_judgement(_pull_by(author), authors=_AUTHORS)
    assert (judgement.role, judgement.cause) == (role, None)


def test_author_judgement_gives_an_untrusted_author_no_role() -> None:
    judgement = forge_pr_flow.author_judgement(_pull_by("stranger"), authors=_AUTHORS)
    assert judgement.role is None
    assert judgement.cause == trust.UNTRUSTED
