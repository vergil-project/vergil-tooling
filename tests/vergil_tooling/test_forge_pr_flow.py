"""Tests for the forge branch of the PR tools (:mod:`vergil_tooling.lib.forge_pr_flow`).

A forge PR is read from the fake forge (:class:`ForgeFake`) through a real
:class:`ForgejoClient`. A GitHub clone's repo is read from ``github.current_repo``,
which is faked, so no GitHub call is made.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.vergil_tooling.forgejo_fake import OWNER, REPO, ForgeFake
from vergil_tooling.lib import forge_access, forge_pr_flow, git, github, trust
from vergil_tooling.lib.forgejo.client import ForgejoClient, ForgejoError

if TYPE_CHECKING:
    from collections.abc import Iterator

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
