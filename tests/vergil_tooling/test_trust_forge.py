"""Tests for the trust layer's forge branch (spec §7.11): forge reads, judged by login.

The fake forge (:class:`ForgeFake`) is served over local HTTP and the layer
reads it through a real :class:`ForgejoClient`. A GitHub clone's reads are
checked too: the forge is not asked, and GitHub's GraphQL answers as before.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import pytest

from tests.vergil_tooling import trust_stubs
from tests.vergil_tooling.forgejo_fake import OWNER, REPO, ForgeFake
from vergil_tooling.bin import vrg_issue_read
from vergil_tooling.lib import forge_access, git, github, trust
from vergil_tooling.lib.forgejo import issues as forge_issues
from vergil_tooling.lib.forgejo.client import ForgeCredentialError, ForgejoClient, ForgejoError
from vergil_tooling.lib.pr_workflow.github_transport import GitHubTransport
from vergil_tooling.lib.trust import (
    BodyContent,
    Judgement,
    Role,
    Skipped,
    StreamComment,
    TrustedComment,
    TrustReadError,
    UntrustedContentError,
)
from vergil_tooling.lib.trusted_authors import TrustedAuthors

if TYPE_CHECKING:
    from collections.abc import Iterator

SLUG = f"{OWNER}/{REPO}"
ORIGIN = "http://forge.home.arpa:3300/"
AUTHORS = TrustedAuthors(human=("human",), agents=("vergil-user",))
AT = "2026-11-01T09:30:00Z"


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[ForgeFake]:
    """The fake forge, with the layer reading it: the current clone's origin is on the forge."""
    with ForgeFake() as forge:
        monkeypatch.setattr(trust, "forge_client", lambda: ForgejoClient(forge.origin, "t"))
        monkeypatch.setattr(trust, "on_forge", lambda: True)
        monkeypatch.setattr(forge_access, "configured_forge_origin", lambda: ORIGIN)
        yield forge


def _no_github(*_args: object, **_kwargs: object) -> object:
    raise AssertionError("a forge clone must not read GitHub")


# --- the forge judge --------------------------------------------------------------


@pytest.mark.parametrize(("author", "role"), [("human", Role.HUMAN), ("vergil-user", Role.AGENTS)])
def test_listed_logins_are_trusted(author: str, role: Role) -> None:
    assert trust.forge_role(author, authors=AUTHORS) == Judgement(role, None)


@pytest.mark.parametrize("author", ["Ghost", "ghost", "GHOST"])
def test_ghost_is_deleted_whatever_its_case(author: str) -> None:
    assert trust.forge_role(author, authors=AUTHORS) == Judgement(None, trust.DELETED)


@pytest.mark.parametrize("author", ["drive-by", "Human", "app/vergil-user", "vergil-user[bot]"])
def test_unlisted_or_reshaped_logins_are_untrusted(author: str) -> None:
    # Exact comparison: no app/ or [bot] is stripped, and no account type is checked.
    assert trust.forge_role(author, authors=AUTHORS) == Judgement(None, trust.UNTRUSTED)


@pytest.mark.parametrize("original", [None, ""])
def test_migrator_with_no_original_author_is_unknown_and_deleted(original: str | None) -> None:
    assert trust.forge_role("migrator", original, authors=AUTHORS) == Judgement(None, trust.DELETED)


def test_original_author_never_grants_trust() -> None:
    # The GitHub author a migration recorded is not the account the rule judges.
    assert trust.forge_role("migrator", "human", authors=AUTHORS) == Judgement(
        None, trust.UNTRUSTED
    )
    assert trust.forge_role("drive-by", "human", authors=AUTHORS) == Judgement(
        None, trust.UNTRUSTED
    )


def test_a_trusted_login_is_not_refused_by_its_original_author() -> None:
    assert trust.forge_role("human", "drive-by", authors=AUTHORS) == Judgement(Role.HUMAN, None)


def test_a_role_the_reader_does_not_accept_is_not_accepted() -> None:
    accepts = frozenset({Role.AGENTS})
    assert trust.forge_role("human", authors=AUTHORS, roles=accepts) == Judgement(
        None, trust.NOT_ACCEPTED
    )
    assert trust.forge_role("vergil-user", authors=AUTHORS, roles=accepts) == Judgement(
        Role.AGENTS, None
    )


@pytest.mark.parametrize("remote", [True, False])
def test_on_forge_is_the_forge_remote_of_the_current_directory(
    remote: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[Path] = []
    monkeypatch.chdir(tmp_path)

    def forge_remote(path: Path, **_kwargs: object) -> bool:
        seen.append(path)
        return remote

    monkeypatch.setattr(forge_access, "forge_remote", forge_remote)
    assert trust.on_forge() is remote
    assert seen == [Path.cwd()]


# --- reading an issue on the forge ---------------------------------------------------


def test_read_issue_judges_the_body_and_comments_by_login(fake: ForgeFake) -> None:
    fake.add_issue(1, body="the body", author="human", created_at=AT)
    human = fake.add_comment(1, "trusted words", author="human", created_at=AT)
    agent = fake.add_comment(1, "agent words", author="vergil-user", created_at=AT)

    content = trust.read_issue(SLUG, 1, authors=AUTHORS)

    assert content.body == "the body"
    assert content.body_role == Role.HUMAN
    assert content.author_role == Role.HUMAN
    assert content.created_at == AT
    assert content.comments == (
        TrustedComment(str(human), "trusted words", Role.HUMAN, AT),
        TrustedComment(str(agent), "agent words", Role.AGENTS, AT),
    )
    assert content.skipped == ()


def test_untrusted_comments_are_skipped_metadata_only(fake: ForgeFake) -> None:
    fake.add_issue(1, author="human", created_at=AT)
    bad = fake.add_comment(1, "SPAM-MARKER-TEXT", author="drive-by", created_at=AT)
    ghost = fake.add_comment(1, "gone", author="Ghost", created_at=AT)
    unknown = fake.add_comment(1, "lost", author="migrator", created_at=AT)
    migrated = fake.add_comment(1, "old", author="migrator", original_author="human", created_at=AT)

    content = trust.read_issue(SLUG, 1, authors=AUTHORS)

    assert content.comments == ()
    assert content.skipped == (
        Skipped(SLUG, 1, "comment", "drive-by", AT, f"comment {bad}", trust.UNTRUSTED),
        Skipped(SLUG, 1, "comment", None, AT, f"comment {ghost}", trust.DELETED),
        Skipped(SLUG, 1, "comment", None, AT, f"comment {unknown}", trust.DELETED),
        Skipped(SLUG, 1, "comment", "migrator", AT, f"comment {migrated}", trust.UNTRUSTED),
    )
    assert "SPAM-MARKER-TEXT" not in repr(content.skipped)


def test_untrusted_body_is_left_out_and_reported(fake: ForgeFake) -> None:
    fake.add_issue(1, body="SPAM-MARKER-TEXT", author="drive-by", created_at=AT)

    content = trust.read_issue(SLUG, 1, authors=AUTHORS)

    assert content.body is None
    assert content.body_role is None
    assert content.author_role is None
    assert content.skipped == (Skipped(SLUG, 1, "issue", "drive-by", AT, "body", trust.UNTRUSTED),)
    assert trust.outsider_opened(content) == content.skipped[0]


def test_require_body_stops_on_an_untrusted_body_without_its_text(fake: ForgeFake) -> None:
    fake.add_issue(1, body="SPAM-MARKER-TEXT", author="drive-by", created_at=AT)

    with pytest.raises(UntrustedContentError) as caught:
        trust.read_issue(SLUG, 1, require_body=True, authors=AUTHORS)

    assert caught.value.item == Skipped(SLUG, 1, "issue", "drive-by", AT, "body", trust.UNTRUSTED)
    assert caught.value.reason == "the issue body is untrusted"
    assert "SPAM-MARKER-TEXT" not in str(caught.value)


def test_a_pull_request_is_read_and_its_untrusted_body_is_kind_pr(fake: ForgeFake) -> None:
    fake.add_issue(2, body="a pr body", author="human", pull=True)
    fake.add_issue(3, body="spam", author="drive-by", pull=True, created_at=AT)

    assert trust.read_issue(SLUG, 2, authors=AUTHORS).body == "a pr body"
    content = trust.read_issue(SLUG, 3, authors=AUTHORS)
    assert content.skipped == (Skipped(SLUG, 3, "pr", "drive-by", AT, "body", trust.UNTRUSTED),)
    with pytest.raises(UntrustedContentError) as caught:
        trust.read_issue(SLUG, 3, require_body=True, authors=AUTHORS)
    assert caught.value.item.kind == "pr"
    assert caught.value.reason == "the pr body is untrusted"


def test_roles_the_reader_does_not_accept_are_reported_not_accepted(fake: ForgeFake) -> None:
    fake.add_issue(1, body="the body", author="human", created_at=AT)
    fake.add_comment(1, "words", author="human", created_at=AT)

    content = trust.read_issue(SLUG, 1, roles=frozenset({Role.AGENTS}), authors=AUTHORS)

    assert content.body is None
    assert content.comments == ()
    assert [s.cause for s in content.skipped] == [trust.NOT_ACCEPTED, trust.NOT_ACCEPTED]
    assert [s.login for s in content.skipped] == ["human", "human"]


def test_a_comment_count_the_forge_does_not_confirm_fails_closed(fake: ForgeFake) -> None:
    fake.add_issue(1, author="human")
    fake.add_comment(1, "a", author="human")
    fake.issues[1]["comments"] = 3

    with pytest.raises(TrustReadError) as caught:
        trust.read_issue(SLUG, 1, authors=AUTHORS)

    assert caught.value.call == f"read_issue {SLUG}#1"
    assert "but the issue says it has 3" in caught.value.detail


def test_a_forge_http_error_is_a_read_error(fake: ForgeFake) -> None:
    fake.force("GET", f"/api/v1/repos/{OWNER}/{REPO}/issues/1", 500, {"message": "boom"})

    with pytest.raises(TrustReadError) as caught:
        trust.read_issue(SLUG, 1, authors=AUTHORS)

    assert caught.value.call == f"read_issue {SLUG}#1"
    assert "the forge read failed" in caught.value.detail


def test_a_missing_forge_credential_is_a_read_error(
    fake: ForgeFake, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_credential() -> ForgejoClient:
        raise ForgeCredentialError("no forge token at /home/x/.config/vergil/forge-token")

    monkeypatch.setattr(trust, "forge_client", no_credential)
    with pytest.raises(TrustReadError) as caught:
        trust.read_issue(SLUG, 1, authors=AUTHORS)
    assert "no forge token" in caught.value.detail


@pytest.mark.parametrize(
    "error",
    [
        ForgejoError(500, "GET", "/x", "boom"),
        KeyError("title"),
        TypeError("a row of the wrong shape"),
        ValueError("a malformed row"),
        OSError("connection reset"),
    ],
)
def test_a_failed_forge_read_is_a_read_error_naming_the_cause(
    fake: ForgeFake, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    def fail(_client: object, _ref: object) -> object:
        raise error

    monkeypatch.setattr(forge_issues, "get_issue", fail)
    with pytest.raises(TrustReadError) as caught:
        trust.read_issue(SLUG, 1, authors=AUTHORS)

    assert caught.value.call == f"read_issue {SLUG}#1"
    assert str(error) in caught.value.detail


def test_a_repo_that_is_not_owner_slash_name_is_a_value_error(fake: ForgeFake) -> None:
    with pytest.raises(ValueError, match="owner/name"):
        trust.read_issue("not-a-repo", 1, authors=AUTHORS)


# --- the comment stream and bodies on the forge -----------------------------------


def test_comment_stream_keeps_each_login_and_is_never_edited(fake: ForgeFake) -> None:
    fake.add_issue(1, author="human", created_at=AT)
    human = fake.add_comment(1, "h", author="human", created_at=AT)
    agent = fake.add_comment(1, "a", author="vergil-user", created_at=AT)
    bad = fake.add_comment(1, "x", author="drive-by", created_at=AT)

    stream = trust.read_comment_stream(SLUG, 1, authors=AUTHORS)

    assert stream.comments == (
        StreamComment(str(human), "human", "h", Role.HUMAN, AT, edited=False),
        StreamComment(str(agent), "vergil-user", "a", Role.AGENTS, AT, edited=False),
    )
    assert stream.ids == frozenset({str(human), str(agent), str(bad)})
    assert stream.skipped == (
        Skipped(SLUG, 1, "comment", "drive-by", AT, f"comment {bad}", trust.UNTRUSTED),
    )


def test_comment_stream_count_mismatch_fails_closed(fake: ForgeFake) -> None:
    fake.add_issue(1, author="human")
    fake.add_comment(1, "a", author="human")
    fake.issues[1]["comments"] = 2

    with pytest.raises(TrustReadError) as caught:
        trust.read_comment_stream(SLUG, 1, authors=AUTHORS)
    assert caught.value.call == f"read_comment_stream {SLUG}#1"


def test_read_bodies_judges_each_body_and_reads_no_comments(fake: ForgeFake) -> None:
    fake.add_issue(1, body="one", author="human", created_at=AT)
    fake.add_issue(2, body="two", author="drive-by", created_at=AT)
    fake.add_comment(1, "a comment nobody reads here", author="human")

    found = trust.read_bodies(SLUG, [1, 2, 1], authors=AUTHORS)

    assert found == {
        1: BodyContent("one", Role.HUMAN, Role.HUMAN, None),
        2: BodyContent(
            None,
            None,
            None,
            Skipped(SLUG, 2, "issue", "drive-by", AT, "body", trust.UNTRUSTED),
        ),
    }
    # Each item is read once, however many times it is asked for, and never its comments.
    assert [r[1] for r in fake.requests if r[1].endswith("/issues/1")] == [
        f"/api/v1/repos/{OWNER}/{REPO}/issues/1"
    ]
    assert not [r for r in fake.requests if r[1].endswith("/comments")]


def test_read_bodies_of_nothing_reads_nothing(fake: ForgeFake) -> None:
    assert trust.read_bodies(SLUG, [], authors=AUTHORS) == {}
    assert fake.requests == []


def test_read_bodies_of_a_missing_item_is_a_read_error(fake: ForgeFake) -> None:
    with pytest.raises(TrustReadError) as caught:
        trust.read_bodies(SLUG, [9], authors=AUTHORS)
    assert caught.value.call == f"read_bodies {SLUG}#9"


# --- the relay ref is refused on a forge origin -----------------------------------


def test_require_trusted_commit_is_refused_naming_the_origin(
    fake: ForgeFake, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(github, "graphql", _no_github)

    with pytest.raises(TrustReadError) as caught:
        trust.require_trusted_commit(SLUG, "a" * 40, field="the relay ref", authors=AUTHORS)

    assert ORIGIN in caught.value.detail
    assert "a relay-ref read is not supported" in caught.value.detail


def test_relay_read_is_refused_before_anything_is_fetched(
    fake: ForgeFake, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_git(*args: object, **_kwargs: object) -> str:
        raise AssertionError(f"git {args} must not run on a forge origin")

    monkeypatch.setattr(git, "read_output", no_git)

    with pytest.raises(TrustReadError) as caught:
        GitHubTransport("feature/1-x").read()

    assert ORIGIN in caught.value.detail


# --- a GitHub clone is unchanged ------------------------------------------------


def test_a_github_clone_reads_through_graphql_and_never_the_forge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(trust, "on_forge", lambda: False)

    def no_forge() -> ForgejoClient:
        raise AssertionError("a GitHub clone must not reach the forge")

    monkeypatch.setattr(trust, "forge_client", no_forge)
    items = trust_stubs.FakeItems({(SLUG, 1): trust_stubs.item(body="gh body")})
    monkeypatch.setattr(github, "graphql", items)

    content = trust.read_issue(SLUG, 1, authors=trust_stubs.AUTHORS)

    assert content.body == "gh body"
    assert items.reads == [(SLUG, 1)]


# --- vrg-issue-read on a forge ----------------------------------------------------


@pytest.fixture
def issue_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """The command reads the forge (never GitHub) and judges by :data:`AUTHORS`."""
    monkeypatch.setattr(vrg_issue_read, "load_trusted_authors", lambda: AUTHORS)
    monkeypatch.setattr(github, "graphql", _no_github)


def _run(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, str, str]:
    rc = vrg_issue_read.main(argv)
    out = capsys.readouterr()
    return rc, out.out, out.err


def test_issue_read_text_prints_the_trusted_body_and_comments(
    fake: ForgeFake, issue_read: None, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.add_issue(1, body="the body", author="human", created_at=AT)
    reply = fake.add_comment(1, "a reply", author="vergil-user", created_at=AT)
    fake.add_comment(1, "SPAM-MARKER-TEXT", author="drive-by", created_at=AT)

    rc, out, err = _run([f"{SLUG}#1"], capsys)

    assert rc == 0
    assert out == (
        f"== {SLUG}#1 body by human\nthe body\n\n== comment {reply} by agents at {AT}\na reply\n"
    )
    assert "drive-by" in err
    assert "SPAM-MARKER-TEXT" not in err


def test_issue_read_json_has_the_forge_content(
    fake: ForgeFake, issue_read: None, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.add_issue(1, body="the body", author="human", created_at=AT)

    rc, out, _ = _run([f"{SLUG}#1", "--json"], capsys)

    data = json.loads(out)
    assert rc == 0
    assert (data["repo"], data["number"]) == (SLUG, 1)
    assert data["issue"]["body"] == "the body"
    assert data["issue"]["body_role"] == "human"
    assert data["reviews"] is None


def test_issue_read_stops_on_an_untrusted_forge_body(
    fake: ForgeFake, issue_read: None, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.add_issue(1, body="SPAM-MARKER-TEXT", author="drive-by")

    rc, out, err = _run([f"{SLUG}#1"], capsys)

    assert rc == 3
    assert out == ""
    assert "SPAM-MARKER-TEXT" not in err


@pytest.mark.parametrize(
    "argv",
    [
        [f"{SLUG}#1", "--pr"],
        ["--repo", SLUG],
        ["--owner", OWNER],
        ["--repo", SLUG, "--search", "fixture"],
    ],
)
def test_issue_read_refuses_reviews_and_searches_on_a_forge(
    fake: ForgeFake, issue_read: None, capsys: pytest.CaptureFixture[str], argv: list[str]
) -> None:
    rc, out, err = _run(argv, capsys)

    assert rc == 1
    assert out == ""
    assert err.startswith("ERROR: ")
    assert "not supported on a forge origin yet" in err
    assert fake.calls() == []


# --- prs_for_branch on a forge -----------------------------------------------------

BRANCH = "feature/1-a"
SHA = "a" * 40
MERGE = "b" * 40


def _branch_prs(
    state: Literal["open", "merged", "all"], **kwargs: Any
) -> tuple[list[trust.PRRef], list[Skipped]]:
    return trust.prs_for_branch(SLUG, BRANCH, state=state, authors=AUTHORS, **kwargs)


def _ref(
    number: int, fake: ForgeFake, *, role: Role, state: str, merge: str | None = None
) -> trust.PRRef:
    return trust.PRRef(
        number=number,
        url=f"{fake.origin}{SLUG}/pulls/{number}",
        title="t",
        head=BRANCH,
        head_oid=SHA,
        base="develop",
        author_role=role,
        state=state,
        merge_oid=merge,
    )


def test_forge_branch_pr_maps_an_open_pr_to_a_prref(fake: ForgeFake) -> None:
    fake.add_pull(1, head=BRANCH, author="human", head_sha=SHA, created_at=AT)
    prs, skipped = _branch_prs("open")
    assert skipped == []
    assert prs == [_ref(1, fake, role=Role.HUMAN, state="OPEN")]


def test_forge_branch_pr_maps_a_merged_pr_with_its_merge_commit(fake: ForgeFake) -> None:
    fake.add_pull(2, head=BRANCH, author="vergil-user", head_sha=SHA)
    fake.merge_pull(2, merge_sha=MERGE)
    prs, skipped = _branch_prs("merged")
    assert skipped == []
    assert prs == [_ref(2, fake, role=Role.AGENTS, state="MERGED", merge=MERGE)]


def test_forge_branch_pr_maps_a_closed_pr_to_closed(fake: ForgeFake) -> None:
    fake.add_pull(3, head=BRANCH, author="human", head_sha=SHA)
    fake.close_pull(3)
    prs, _ = _branch_prs("all")
    assert prs == [_ref(3, fake, role=Role.HUMAN, state="CLOSED")]


def test_forge_branch_state_filter_keeps_only_the_named_states(fake: ForgeFake) -> None:
    fake.add_pull(1, head=BRANCH, author="human")
    fake.add_pull(2, head=BRANCH, author="human")
    fake.merge_pull(2)
    fake.add_pull(3, head=BRANCH, author="human")
    fake.close_pull(3)
    fake.add_pull(4, head="feature/4-b", author="human")  # another branch: never listed
    assert [pr.number for pr in _branch_prs("open")[0]] == [1]
    assert [pr.number for pr in _branch_prs("merged")[0]] == [2]
    assert [pr.number for pr in _branch_prs("all")[0]] == [1, 2, 3]


@pytest.mark.parametrize(
    ("author", "same", "field", "cause", "login"),
    [
        ("drive-by", True, "author", trust.UNTRUSTED, "drive-by"),
        ("Ghost", True, "author", trust.DELETED, None),
        ("drive-by", False, "head", trust.CROSS_REPOSITORY, "drive-by"),
        ("Ghost", False, "head", trust.CROSS_REPOSITORY, None),
    ],
)
def test_forge_branch_skips_a_fork_or_an_untrusted_author(  # noqa: PLR0913
    fake: ForgeFake,
    *,
    author: str,
    same: bool,
    field: str,
    cause: str,
    login: str | None,
) -> None:
    fake.add_pull(5, head=BRANCH, author=author, same_repo=same, created_at=AT)
    prs, skipped = _branch_prs("open")
    assert prs == []
    assert skipped == [Skipped(SLUG, 5, "pr", login, AT, field, cause)]


def test_forge_branch_a_fork_by_a_trusted_author_is_still_skipped(fake: ForgeFake) -> None:
    fake.add_pull(6, head=BRANCH, author="human", same_repo=False, created_at=AT)
    prs, skipped = _branch_prs("open")
    assert prs == []
    assert skipped == [Skipped(SLUG, 6, "pr", "human", AT, "head", trust.CROSS_REPOSITORY)]


def test_forge_branch_skips_an_author_whose_role_the_reader_does_not_accept(fake: ForgeFake) -> None:
    fake.add_pull(7, head=BRANCH, author="human", created_at=AT)
    prs, skipped = _branch_prs("open", roles=frozenset({Role.AGENTS}))
    assert prs == []
    assert skipped == [Skipped(SLUG, 7, "pr", "human", AT, "author", trust.NOT_ACCEPTED)]


def test_forge_branch_read_failure_is_a_trust_read_error(fake: ForgeFake) -> None:
    fake.force("GET", f"/api/v1/repos/{SLUG}/pulls", 500, {"message": "boom"})
    with pytest.raises(TrustReadError, match="boom") as info:
        _branch_prs("open")
    assert info.value.call == f"prs_for_branch {SLUG} {BRANCH}"


def test_a_github_clone_lists_branch_prs_through_graphql_never_the_forge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(trust, "on_forge", lambda: False)

    def no_forge() -> ForgejoClient:
        raise AssertionError("a GitHub clone must not reach the forge")

    monkeypatch.setattr(trust, "forge_client", no_forge)
    seen: list[dict[str, object]] = []

    def graphql(_call: str, _query: str, **variables: object) -> dict[str, object]:
        seen.append(variables)
        empty = {"nodes": [], "pageInfo": {"hasNextPage": False, "endCursor": None}}
        return {"repository": {"pullRequests": empty}}

    monkeypatch.setattr(trust, "_graphql", graphql)

    assert _branch_prs("open") == ([], [])
    assert seen == [{"owner": OWNER, "name": REPO, "branch": BRANCH}]
