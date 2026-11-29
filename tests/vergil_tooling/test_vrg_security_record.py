"""Tests for vergil_tooling.bin.vrg_security_record (epic vergil-project/.github#517)."""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from unittest.mock import DEFAULT, MagicMock, call, patch

import pytest

from tests.vergil_tooling import trust_stubs
from tests.vergil_tooling.subissue_fake import FakeSubIssueGraph
from vergil_tooling.bin import vrg_security_record
from vergil_tooling.bin.vrg_security_record import main
from vergil_tooling.lib import epic_chain, github, security_records, trust
from vergil_tooling.lib.epics import ClosedEpicError, IssueRef
from vergil_tooling.lib.security_records import (
    Advisory,
    RetargetError,
    RetargetRefusedError,
    SecurityIssue,
)
from vergil_tooling.lib.security_records import pair as real_pair
from vergil_tooling.lib.security_records import pair_check as real_pair_check
from vergil_tooling.lib.trusted_authors import TrustedAuthorsNotConfiguredError

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

_SR = "vergil_tooling.bin.vrg_security_record.security_records"
_EP = "vergil_tooling.bin.vrg_security_record.epics"
_GH = "vergil_tooling.bin.vrg_security_record.github"
_MOD = "vergil_tooling.bin.vrg_security_record"

HOME = "org/.github"
GHSA = "GHSA-abcd-2345-wxyz"
OTHER = "GHSA-zzzz-9999-aaaa"
INTAKE = IssueRef("org", ".github", 7)
ISSUE = IssueRef("org", ".github", 321)
URL = "https://github.com/org/.github/issues/321"
EXISTING = IssueRef("org", "tool", 55)
# Stands in for private advisory text: it must never reach stderr or a plain list.
SECRET = "FIXTURE-PRIVATE-SUMMARY-TEXT"


@pytest.fixture
def files(tmp_path: Path) -> dict[str, str]:
    body = tmp_path / "body.md"
    body.write_text("A neutral description of the affected area.\n")
    details = tmp_path / "details.md"
    details.write_text(f"{SECRET}\n\nThe full private finding.\n")
    return {"body": str(body), "details": str(details)}


@pytest.fixture
def graph(monkeypatch: pytest.MonkeyPatch) -> FakeSubIssueGraph:
    """The intake epic's sub-issue graph, read and linked through the chain layer."""
    graph = FakeSubIssueGraph().install(monkeypatch)
    graph.add_issue(INTAKE, title="Intake", labels=["epic"])
    return graph


def _add_item(graph: FakeSubIssueGraph, ref: IssueRef, under: IssueRef = INTAKE, **kw: Any) -> None:
    """Add *ref* to *graph*, linked under *under* (the intake epic by default)."""
    graph.add_issue(ref, title=f"issue {ref.number}", labels=["security"], **kw)
    graph.link(under, ref)


@pytest.fixture
def env(graph: FakeSubIssueGraph) -> Iterator[MagicMock]:
    """Stub every boundary the CLI calls, attached to one manager to record order.

    Links and the intake epic's chain are *graph*'s. ``create_issue`` stays a
    mock, whose calls the tests assert, that adds the issue it creates to
    *graph* (unlinked) so the chain layer can link it.
    """
    manager = MagicMock()

    def created(**kwargs: Any) -> object:
        if ISSUE not in graph.issues:
            graph.add_issue(
                ISSUE,
                title=kwargs["title"],
                labels=kwargs.get("labels") or (),
                body=kwargs.get("body", ""),
                author=trust_stubs.AGENT,
            )
        return DEFAULT

    with (
        patch(f"{_SR}.advisory_home", return_value=HOME) as home,
        patch(f"{_SR}.find_duplicate", return_value=None) as dup,
        patch(f"{_SR}.create_advisory", return_value=GHSA) as create_adv,
        patch(f"{_SR}.mark_issue") as mark,
        patch(f"{_SR}.retarget") as retarget,
        patch.multiple(_SR, pair=DEFAULT, pair_check=DEFAULT) as pairing,
        patch(f"{_SR}.list_advisories", return_value=[]) as list_adv,
        patch(f"{_SR}.read_text", return_value=(SECRET, f"{SECRET} details")) as read_text,
        patch(f"{_EP}.queue_home", return_value=(HOME, "org")) as queue_home,
        patch(f"{_EP}.ensure_intake_epic", return_value=INTAKE) as ensure_intake,
        patch(f"{_MOD}.ensure_labels_or_report", return_value=True) as ensure_labels,
        patch(f"{_GH}.create_issue", return_value=URL, side_effect=created) as create_issue,
        patch(f"{_GH}.read_json_paginated", return_value=[]) as paginated,
        patch(f"{_GH}.read_json", return_value={"body": ""}) as read_json,
        patch(f"{_GH}.detect_org", return_value="org") as detect,
        # sync reads an org with no security issues whose .github exists.
        patch(f"{_SR}.security_issues", return_value=[]),
        patch(f"{_GH}.repo_exists", return_value=True),
    ):
        for name, mock in {
            "advisory_home": home,
            "find_duplicate": dup,
            "create_advisory": create_adv,
            "mark_issue": mark,
            "retarget": retarget,
            "pair": pairing["pair"],
            "pair_check": pairing["pair_check"],
            "list_advisories": list_adv,
            "read_text": read_text,
            "queue_home": queue_home,
            "ensure_intake_epic": ensure_intake,
            "ensure_labels": ensure_labels,
            "create_issue": create_issue,
            "read_json_paginated": paginated,
            "read_json": read_json,
            "detect_org": detect,
        }.items():
            manager.attach_mock(mock, name)
        yield manager


def _create_argv(files: dict[str, str], *extra: str) -> list[str]:
    return [
        "create",
        "--repo",
        "org/tool",
        "--title",
        "Hardening needed in the request parser",
        "--body-file",
        files["body"],
        "--details-file",
        files["details"],
        "--severity",
        "high",
        *extra,
    ]


def _names(manager: MagicMock) -> list[str]:
    return [entry[0] for entry in manager.mock_calls if "." not in entry[0]]


def _gh_error(stdout: str = "", stderr: str = "HTTP 502") -> github.GitHubAPIError:
    return github.GitHubAPIError(1, ["gh", "api", "x"], stdout, stderr)


# --- create: the full pair --------------------------------------------------


def _parent_at_pair(env: MagicMock, graph: FakeSubIssueGraph, issue: IssueRef) -> list[object]:
    """Record *issue*'s native parent each time ``pair`` runs: the link comes first."""
    seen: list[object] = []
    env.pair.side_effect = lambda *_args: seen.append(graph.parent_of(issue))
    return seen


def test_create_full_pair_order(
    env: MagicMock,
    graph: FakeSubIssueGraph,
    files: dict[str, str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    at_pair = _parent_at_pair(env, graph, ISSUE)
    assert main(_create_argv(files)) == 0
    order = [
        n
        for n in _names(env)
        if n
        in {
            "find_duplicate",
            "create_advisory",
            "ensure_labels",
            "create_issue",
            "pair",
        }
    ]
    assert order == [
        "find_duplicate",
        "create_advisory",
        "ensure_labels",
        "create_issue",
        "pair",
    ]
    # Linked into the intake epic's chain after the create, before the pair.
    assert at_pair == [INTAKE]
    assert graph.children_of(INTAKE) == [ISSUE]
    assert graph.mutations == [("add", INTAKE, ISSUE)]
    env.find_duplicate.assert_called_once_with(HOME, summary=SECRET, affected_repo="org/tool")
    adv = env.create_advisory.call_args
    assert adv.kwargs["summary"] == SECRET
    assert adv.kwargs["affected_repo"] == "org/tool"
    assert adv.kwargs["severity"] == "high"
    assert "The full private finding." in adv.kwargs["details"]
    env.ensure_labels.assert_called_once_with("vrg-security-record", HOME, ["security"])
    issue = env.create_issue.call_args.kwargs
    assert issue["repo"] == HOME
    assert issue["labels"] == ["security"]
    assert issue["body"] == (
        f"A neutral description of the affected area.\n\nSecurity advisory: {HOME} {GHSA}"
    )
    assert SECRET not in issue["body"]
    assert SECRET not in issue["title"]
    env.pair.assert_called_once_with(HOME, GHSA, ISSUE)
    env.ensure_intake_epic.assert_called_once_with("org/tool")
    captured = capsys.readouterr()
    assert f"Recorded {GHSA} in {HOME}, tracked by {ISSUE.slug}." in captured.out
    assert SECRET not in captured.out + captured.err


def test_create_uses_explicit_summary(env: MagicMock, files: dict[str, str]) -> None:
    assert main(_create_argv(files, "--summary", "  Explicit summary  ")) == 0
    assert env.create_advisory.call_args.kwargs["summary"] == "Explicit summary"


def test_create_empty_body_is_just_the_advisory_line(
    env: MagicMock, files: dict[str, str], tmp_path: Path
) -> None:
    empty = tmp_path / "empty.md"
    empty.write_text("\n")
    argv = _create_argv(files)
    argv[argv.index("--body-file") + 1] = str(empty)
    assert main(argv) == 0
    assert env.create_issue.call_args.kwargs["body"] == f"Security advisory: {HOME} {GHSA}"


def test_create_link_failure_prints_resume_with_issue(
    env: MagicMock,
    graph: FakeSubIssueGraph,
    files: dict[str, str],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # GitHub fails the sub-issue link, with the advisory text on the call's stdout.
    answer = graph.graphql

    def failing_link(query: str, **variables: Any) -> dict[str, Any]:
        if "addSubIssue" in query:
            raise _gh_error(stdout=SECRET)
        return answer(query, **variables)

    monkeypatch.setattr(github, "graphql", failing_link)
    assert main(_create_argv(files)) == 1
    err = capsys.readouterr().err
    assert f"advisory {GHSA} exists but linking {ISSUE.slug}" in err
    assert f"--resume {GHSA}" in err
    assert f"--issue '{ISSUE.slug}'" in err
    assert SECRET not in err
    env.pair.assert_not_called()
    assert graph.parent_of(ISSUE) is None
    assert graph.mutations == []


def test_resume_with_issue_links_under_intake_idempotently(
    env: MagicMock, graph: FakeSubIssueGraph, files: dict[str, str]
) -> None:
    graph.add_issue(ISSUE, title="the neutral issue", labels=["security"])
    at_pair = _parent_at_pair(env, graph, ISSUE)
    argv = _create_argv(files, "--resume", GHSA, "--issue", ISSUE.slug)
    assert main(argv) == 0
    env.find_duplicate.assert_not_called()
    env.create_advisory.assert_not_called()
    env.create_issue.assert_not_called()
    env.mark_issue.assert_called_once_with(ISSUE, HOME, GHSA)
    env.pair.assert_called_once_with(HOME, GHSA, ISSUE)
    # Linked into the intake epic's chain before the pair, with one parent.
    assert at_pair == [INTAKE]
    assert graph.children_of(INTAKE) == [ISSUE]
    assert graph.mutations == [("add", INTAKE, ISSUE)]

    # Already linked: the re-run is a no-op for the link, then the PATCH.
    env.reset_mock()
    graph.clear_log()
    assert main(argv) == 0
    assert graph.mutations == []
    assert graph.parent_of(ISSUE) == INTAKE
    env.pair.assert_called_once_with(HOME, GHSA, ISSUE)


def test_create_attach_mode_marks_existing_issue(
    env: MagicMock,
    graph: FakeSubIssueGraph,
    files: dict[str, str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    # EXISTING is not in the graph, so any read of its parent would fail the run.
    assert main(_create_argv(files, "--issue", EXISTING.slug)) == 0
    env.create_advisory.assert_called_once()
    env.create_issue.assert_not_called()
    env.ensure_labels.assert_not_called()
    env.mark_issue.assert_called_once_with(EXISTING, HOME, GHSA)
    # Attach mode keeps the existing issue's current parent: nothing is linked.
    assert graph.events == []
    env.pair.assert_called_once_with(HOME, GHSA, EXISTING)
    assert f"tracked by {EXISTING.slug}" in capsys.readouterr().out


def test_create_issue_failure_prints_resume_command(
    env: MagicMock,
    graph: FakeSubIssueGraph,
    files: dict[str, str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    env.create_issue.side_effect = _gh_error(stdout=SECRET, stderr="HTTP 502: Bad Gateway")
    argv = _create_argv(files, "--summary", SECRET)
    assert main(argv) == 1
    err = capsys.readouterr().err
    assert "--resume GHSA-" in err
    assert "--issue" not in err
    assert "HTTP 502: Bad Gateway" in err
    assert SECRET not in err
    assert graph.mutations == []


def test_create_tracking_failure_prints_resume_with_issue(
    env: MagicMock, files: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    env.pair.side_effect = RetargetError(f"advisory {GHSA}: rewriting the tracking lines failed")
    assert main(_create_argv(files)) == 1
    err = capsys.readouterr().err
    assert f"writing the tracking line for {ISSUE.slug} failed" in err
    assert f"--resume {GHSA}" in err
    assert f"--issue '{ISSUE.slug}'" in err
    assert SECRET not in err


C2 = IssueRef("org", ".github", 8)


def _advisory_body(text: str = "Neutral.") -> str:
    return f"{text}\n\nSecurity advisory: {HOME} {GHSA}  \n"


def test_create_resume_finds_issue_among_intake_children(
    env: MagicMock, graph: FakeSubIssueGraph, files: dict[str, str]
) -> None:
    _add_item(graph, IssueRef("org", ".github", 300))
    _add_item(graph, ISSUE, body=_advisory_body())
    graph.clear_log()
    with patch.object(github, "read_json") as search:
        assert main(_create_argv(files, "--resume", GHSA)) == 0
    # The items' bodies are read through the trust layer, never a REST
    # sub-issue listing or search.
    assert sorted(graph.layer.reads) == [("org/.github", 300), ("org/.github", 321)]
    env.read_json_paginated.assert_not_called()
    search.assert_not_called()
    env.create_issue.assert_not_called()
    assert graph.mutations == []
    env.pair.assert_called_once_with(HOME, GHSA, ISSUE)


def test_security_record_resume_finds_item_in_continuation(
    env: MagicMock, graph: FakeSubIssueGraph, files: dict[str, str]
) -> None:
    # The resumed issue sits in continuation C2 of the intake epic's chain.
    _add_item(graph, IssueRef("org", ".github", 300))
    graph.add_continuation(C2, INTAKE, INTAKE)
    _add_item(graph, ISSUE, under=C2, body=_advisory_body())
    graph.clear_log()
    assert main(_create_argv(files, "--resume", GHSA)) == 0
    env.create_issue.assert_not_called()
    assert graph.mutations == []
    assert graph.parent_of(ISSUE) == C2
    env.pair.assert_called_once_with(HOME, GHSA, ISSUE)


def test_resume_lookup_refuses_a_body_read_with_neither_body_nor_skip(
    env: MagicMock,
    graph: FakeSubIssueGraph,
    files: dict[str, str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    # The trust layer always gives a body or its skip record; a read with
    # neither is never taken as "not this issue".
    _add_item(graph, ISSUE, body=_advisory_body())
    graph.clear_log()
    empty = trust.BodyContent(body=None, body_role=None, author_role=None, skipped=None)
    with patch.object(trust, "read_bodies", return_value={ISSUE.number: empty}):
        assert main(_create_argv(files, "--resume", GHSA)) == 1
    err = capsys.readouterr().err
    assert "exists but finding the issue failed" in err
    assert f"the trust layer read no body of {ISSUE.slug} and no skip" in err
    env.create_issue.assert_not_called()
    assert graph.mutations == []


def _untrusted_item(
    graph: FakeSubIssueGraph, ref: IssueRef, body: str, author: object, editor: object
) -> None:
    """Add *ref* under the intake epic, its *body* served by *author* and edited by *editor*."""
    _add_item(graph, ref, body=body)
    # The fake takes only an author; an editor is set on its trust-layer item.
    graph.layer.items[(f"{ref.owner}/{ref.repo}", ref.number)] = trust_stubs.item(
        body=body, author=author, editor=editor
    )


@pytest.mark.parametrize(
    ("author", "editor", "kind", "login"),
    [
        (trust_stubs.OUTSIDER, None, "issue", "drive-by"),
        (trust_stubs.HUMAN, trust_stubs.OUTSIDER, "edit", "drive-by"),
        (trust_stubs.IMPOSTOR, None, "issue", "vergil-user"),
    ],
)
def test_resume_ignores_untrusted_body_match(  # noqa: PLR0913 - pytest fixtures and params
    env: MagicMock,
    graph: FakeSubIssueGraph,
    files: dict[str, str],
    capsys: pytest.CaptureFixture[str],
    author: object,
    editor: object,
    kind: str,
    login: str,
) -> None:
    # An item whose untrusted body carries the line is never the resumed issue:
    # the resume creates and links a new one, and reports the skip.
    untrusted = IssueRef("org", ".github", 400)
    _untrusted_item(graph, untrusted, _advisory_body(trust_stubs.SPAM_TEXT), author, editor)
    graph.clear_log()
    assert main(_create_argv(files, "--resume", GHSA)) == 0
    env.create_issue.assert_called_once()
    new = IssueRef("org", ".github", 321)
    assert graph.children_of(INTAKE) == [untrusted, new]
    assert graph.mutations == [("add", INTAKE, new)]
    env.pair.assert_called_once_with(HOME, GHSA, ISSUE)
    err = capsys.readouterr().err
    at = trust_stubs.EDITED if editor is not None else trust_stubs.CREATED
    assert f"skipped untrusted content: org/.github#400 {kind} {login} at {at} on body" in err
    assert "SPAM-MARKER-TEXT" not in err
    assert SECRET not in err


def test_resume_reports_no_untrusted_body_once_an_item_matches(
    env: MagicMock,
    graph: FakeSubIssueGraph,
    files: dict[str, str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    # An untrusted body is reported only when no item matches: the issue found
    # makes the skipped one irrelevant.
    body = _advisory_body(trust_stubs.SPAM_TEXT)
    _untrusted_item(graph, IssueRef("org", ".github", 300), body, trust_stubs.OUTSIDER, None)
    _add_item(graph, ISSUE, body=_advisory_body())
    graph.clear_log()
    assert main(_create_argv(files, "--resume", GHSA)) == 0
    env.create_issue.assert_not_called()
    assert graph.mutations == []
    env.pair.assert_called_once_with(HOME, GHSA, ISSUE)
    assert "skipped untrusted content" not in capsys.readouterr().err


def test_resume_ignores_an_item_whose_trusted_body_lacks_the_line(
    env: MagicMock, graph: FakeSubIssueGraph, files: dict[str, str]
) -> None:
    # The trusted body mentions the line only mid-line and names another
    # advisory on a line of its own: not the resumed issue.
    line = f"Security advisory: {HOME} {GHSA}"
    other = IssueRef("org", ".github", 400)
    _add_item(graph, other, body=f"Neutral, see {line}.\n\nSecurity advisory: {HOME} {OTHER}\n")
    graph.clear_log()
    assert main(_create_argv(files, "--resume", GHSA)) == 0
    env.create_issue.assert_called_once()
    assert graph.children_of(INTAKE) == [other, ISSUE]
    env.pair.assert_called_once_with(HOME, GHSA, ISSUE)


def test_create_resume_creates_issue_when_none_found(
    env: MagicMock, graph: FakeSubIssueGraph, files: dict[str, str]
) -> None:
    assert main(_create_argv(files, "--resume", GHSA)) == 0
    env.create_advisory.assert_not_called()
    env.create_issue.assert_called_once()
    assert graph.children_of(INTAKE) == [ISSUE]
    assert graph.parent_of(ISSUE) == INTAKE
    assert graph.mutations == [("add", INTAKE, ISSUE)]


def _refuse(kind: str, graph: FakeSubIssueGraph, monkeypatch: pytest.MonkeyPatch) -> str:
    """Make the intake epic's capacity check refuse; the refusal's message."""
    if kind == "depth":
        error = epic_chain.ChainDepthError(INTAKE, items=3, containers=7)

        def refuse(_head: IssueRef) -> None:
            raise error

        monkeypatch.setattr(epic_chain, "check_capacity", refuse)
        return str(error)
    # A closed intake epic is refused (closed is closed).
    graph.close(INTAKE)
    graph.clear_log()
    return str(ClosedEpicError(INTAKE))


@pytest.mark.parametrize("kind", ["depth", "closed"])
def test_security_record_refusal_creates_nothing(
    env: MagicMock,
    graph: FakeSubIssueGraph,
    files: dict[str, str],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    message = _refuse(kind, graph, monkeypatch)
    with pytest.raises(SystemExit) as excinfo:
        main(_create_argv(files))
    assert excinfo.value.code == 1
    assert capsys.readouterr().err == f"vrg-security-record: {message}\n"
    # Refused before the duplicate check: no advisory, no issue, no link.
    env.find_duplicate.assert_not_called()
    env.create_advisory.assert_not_called()
    env.create_issue.assert_not_called()
    assert graph.events == []


@pytest.mark.parametrize("kind", ["depth", "closed"])
def test_resume_capacity_refusal_names_the_resume_and_creates_no_issue(
    env: MagicMock,
    graph: FakeSubIssueGraph,
    files: dict[str, str],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    # The advisory exists and no issue does yet: the check runs before the create.
    message = _refuse(kind, graph, monkeypatch)
    assert main(_create_argv(files, "--resume", GHSA)) == 1
    err = capsys.readouterr().err
    assert (
        f"advisory {GHSA} exists but checking the capacity of intake epic {INTAKE.slug} "
        f"failed: {message}. Finish the pair with: vrg-security-record create"
    ) in err
    assert f"--resume {GHSA}" in err
    assert "--issue" not in err
    env.create_advisory.assert_not_called()
    env.create_issue.assert_not_called()
    env.pair.assert_not_called()
    assert graph.events == []


def test_create_resume_ignores_empty_details(
    env: MagicMock, files: dict[str, str], tmp_path: Path
) -> None:
    empty = tmp_path / "empty.md"
    empty.write_text("")
    argv = _create_argv(files, "--resume", GHSA)
    argv[argv.index("--details-file") + 1] = str(empty)
    assert main(argv) == 0


def test_create_refuses_duplicate(
    env: MagicMock, files: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    env.find_duplicate.return_value = OTHER
    assert main(_create_argv(files)) == 1
    err = capsys.readouterr().err
    assert OTHER in err
    assert f"--resume {OTHER}" in err
    assert SECRET not in err
    env.create_advisory.assert_not_called()
    env.create_issue.assert_not_called()


def test_create_advisory_failure_reports_nothing_created(
    env: MagicMock, files: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    env.create_advisory.side_effect = _gh_error(stdout=SECRET)
    assert main(_create_argv(files)) == 1
    err = capsys.readouterr().err
    assert "creating the advisory in org/.github failed" in err
    assert "duplicate guard" in err
    assert SECRET not in err
    env.create_issue.assert_not_called()


def test_create_label_failure_is_reported_with_resume(
    env: MagicMock, files: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    env.ensure_labels.return_value = False
    assert main(_create_argv(files)) == 1
    err = capsys.readouterr().err
    assert f"advisory {GHSA} exists but its pair is unfinished" in err
    assert "'security' label could not be ensured in org/.github" in err
    assert f"--resume {GHSA}" in err
    env.create_issue.assert_not_called()


def test_create_unparseable_issue_url_is_reported(
    env: MagicMock, files: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    env.create_issue.return_value = "not a url"
    assert main(_create_argv(files)) == 1
    err = capsys.readouterr().err
    assert "not an issue URL" in err
    assert f"--resume {GHSA}" in err


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        (("--resume", "GHSA-bad"), "--resume must be a GHSA ID"),
        (("--issue", "#5"), "--issue must be owner/repo#N"),
        (("--summary", "   "), "the advisory summary is empty"),
        (("--summary", "x" * 1025), "longer than 1024 characters"),
    ],
)
def test_create_refuses_bad_input(
    env: MagicMock,
    files: dict[str, str],
    capsys: pytest.CaptureFixture[str],
    extra: tuple[str, ...],
    message: str,
) -> None:
    assert main(_create_argv(files, *extra)) == 1
    assert message in capsys.readouterr().err
    env.advisory_home.assert_not_called()


def test_create_refuses_bad_repo(
    env: MagicMock, files: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    argv = _create_argv(files)
    argv[argv.index("--repo") + 1] = "tool"
    assert main(argv) == 1
    assert "--repo must be owner/name, got 'tool'" in capsys.readouterr().err


def test_create_refuses_empty_details_first_line(
    env: MagicMock, files: dict[str, str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    empty = tmp_path / "empty.md"
    empty.write_text("")
    argv = _create_argv(files)
    argv[argv.index("--details-file") + 1] = str(empty)
    assert main(argv) == 1
    assert "the advisory summary is empty" in capsys.readouterr().err


def test_create_refuses_unreadable_file(
    env: MagicMock, files: dict[str, str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = _create_argv(files)
    argv[argv.index("--body-file") + 1] = str(tmp_path / "missing.md")
    assert main(argv) == 1
    assert "cannot read --body-file" in capsys.readouterr().err


_MOVE_LINES = (f"Moved from: {OTHER}", f"Moved to: fix/.github {OTHER}")


@pytest.mark.parametrize("resume", [(), ("--resume", GHSA)], ids=["fresh", "resume"])
@pytest.mark.parametrize("line", _MOVE_LINES, ids=["moved-from", "moved-to"])
@pytest.mark.parametrize("flag", ["--body-file", "--details-file"])
def test_create_refuses_a_move_line_in_a_file(  # noqa: PLR0913 - pytest fixtures and params
    env: MagicMock,
    files: dict[str, str],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    flag: str,
    line: str,
    resume: tuple[str, ...],
) -> None:
    path = tmp_path / "forged.md"
    path.write_text(f"{SECRET}\n\n{line}\n")
    argv = _create_argv(files, *resume)
    argv[argv.index(flag) + 1] = str(path)
    assert main(argv) == 1
    err = capsys.readouterr().err
    assert f"{flag} has a 'Moved from:' or 'Moved to:' line" in err
    assert "only retarget writes those lines" in err
    assert SECRET not in err
    assert "--resume" not in err
    env.advisory_home.assert_not_called()
    env.create_advisory.assert_not_called()
    env.create_issue.assert_not_called()


@pytest.mark.parametrize("line", _MOVE_LINES, ids=["moved-from", "moved-to"])
def test_create_refuses_a_move_line_as_summary(
    env: MagicMock, files: dict[str, str], capsys: pytest.CaptureFixture[str], line: str
) -> None:
    assert main(_create_argv(files, "--summary", line)) == 1
    err = capsys.readouterr().err
    assert "--summary has a 'Moved from:' or 'Moved to:' line" in err
    env.advisory_home.assert_not_called()
    env.create_advisory.assert_not_called()


def test_create_allows_a_move_line_mentioned_mid_line(
    env: MagicMock, files: dict[str, str], tmp_path: Path
) -> None:
    path = tmp_path / "details.md"
    path.write_text(f"{SECRET}\n\nSee the line Moved from: {OTHER} in the copy.\n")
    argv = _create_argv(files)
    argv[argv.index("--details-file") + 1] = str(path)
    assert main(argv) == 0
    env.create_advisory.assert_called_once()


def test_create_no_installation_is_reported(
    env: MagicMock, files: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    env.advisory_home.side_effect = github.NoInstallationError("org", ["other"])
    assert main(_create_argv(files)) == 1
    assert "vrg-security-record:" in capsys.readouterr().err


# --- create: the first pairing (vergil-tooling#4718) -------------------------

TRACKED = IssueRef("org", ".github", 99)


class _Advisory:
    """The advisory's description behind the real pair and pair_check."""

    def __init__(self, env: MagicMock, description: str) -> None:
        self.description = description
        env.read_text.side_effect = lambda _home, _ghsa: (SECRET, self.description)
        env.pair.side_effect = real_pair
        env.pair_check.side_effect = real_pair_check

    def write(self, _home: str, _ghsa: str, description: str) -> None:
        self.description = description


@pytest.fixture
def advisory(env: MagicMock) -> Iterator[_Advisory]:
    state = _Advisory(env, SECRET)
    with patch(f"{_SR}._write_description", side_effect=state.write) as write:
        env.attach_mock(write, "write_description")
        yield state


def _tracks(advisory: _Advisory) -> tuple[IssueRef, ...]:
    return security_records.parse_tracking(advisory.description)


def test_create_pairs_new_advisory(
    env: MagicMock, files: dict[str, str], advisory: _Advisory
) -> None:
    assert main(_create_argv(files)) == 0
    assert _tracks(advisory) == (ISSUE,)
    env.mark_issue.assert_called_once_with(ISSUE, HOME, GHSA)
    names = _names(env)
    assert names.index("pair_check") < names.index("create_issue")
    assert names.index("mark_issue") < names.index("write_description")


def test_create_attach_pairs(env: MagicMock, files: dict[str, str], advisory: _Advisory) -> None:
    assert main(_create_argv(files, "--issue", EXISTING.slug)) == 0
    assert _tracks(advisory) == (EXISTING,)
    assert call(EXISTING, HOME, GHSA) in env.mark_issue.call_args_list


def test_create_resume_finishes_pair(
    env: MagicMock, graph: FakeSubIssueGraph, files: dict[str, str], advisory: _Advisory
) -> None:
    # The earlier run wrote the tracking line; the resume finishes the mark only.
    graph.add_issue(ISSUE, title="the neutral issue", labels=["security"])
    advisory.description = f"{SECRET}\n\n{security_records.tracking_line(ISSUE)}"
    argv = _create_argv(files, "--resume", GHSA, "--issue", ISSUE.slug)
    assert main(argv) == 0
    assert graph.parent_of(ISSUE) == INTAKE
    assert _tracks(advisory) == (ISSUE,)
    assert call(ISSUE, HOME, GHSA) in env.mark_issue.call_args_list
    env.write_description.assert_not_called()


@pytest.mark.parametrize("extra", [(), ("--issue", ISSUE.slug)])
def test_create_resume_onto_tracked_advisory_writes_nothing(  # noqa: PLR0913 - pytest fixtures
    env: MagicMock,
    graph: FakeSubIssueGraph,
    files: dict[str, str],
    advisory: _Advisory,
    capsys: pytest.CaptureFixture[str],
    extra: tuple[str, ...],
) -> None:
    advisory.description = f"{SECRET}\n\n{security_records.tracking_line(TRACKED)}"
    assert main(_create_argv(files, "--resume", GHSA, *extra)) == 1
    err = capsys.readouterr().err
    assert f"advisory {GHSA} already tracks {TRACKED.slug}" in err
    assert "--resume" not in err
    assert SECRET not in err
    env.create_issue.assert_not_called()
    env.mark_issue.assert_not_called()
    assert graph.mutations == []
    env.write_description.assert_not_called()
    assert _tracks(advisory) == (TRACKED,)


# --- list -------------------------------------------------------------------


_ADVISORIES = [
    Advisory(GHSA, "draft", "tool", (ISSUE,), external=False),
    Advisory(OTHER, "closed", None, (), external=True),
]


def test_list_omits_summary_without_details(
    env: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    env.list_advisories.return_value = _ADVISORIES
    assert main(["list"]) == 0
    out = capsys.readouterr().out
    assert f"{GHSA}  draft  tool  tracks: {ISSUE.slug}" in out
    assert f"{OTHER}  closed  (no affected repo)  tracks: (no tracking issue)" in out
    assert "[external report]" in out
    assert SECRET not in out
    env.read_text.assert_not_called()
    env.detect_org.assert_called_once_with()


def test_list_details_prints_summaries(env: MagicMock, capsys: pytest.CaptureFixture[str]) -> None:
    env.list_advisories.return_value = _ADVISORIES[:1]
    assert main(["list", "--details"]) == 0
    assert f"    summary: {SECRET}" in capsys.readouterr().out
    env.read_text.assert_called_once_with(HOME, GHSA)


def test_list_filters_by_state_and_repo(env: MagicMock, capsys: pytest.CaptureFixture[str]) -> None:
    env.list_advisories.return_value = _ADVISORIES
    assert main(["list", "--repo", "org/tool", "--state", "draft"]) == 0
    out = capsys.readouterr().out
    assert GHSA in out
    assert OTHER not in out
    env.detect_org.assert_not_called()

    assert main(["list", "--state", "closed", "--repo", "org/tool"]) == 0
    assert "No security records in org/.github match." in capsys.readouterr().out


def test_list_details_refused_under_github_actions(
    env: MagicMock, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    env.list_advisories.return_value = _ADVISORIES
    assert main(["list", "--details"]) == 1
    assert "--details is refused under GitHub Actions" in capsys.readouterr().err
    env.advisory_home.assert_not_called()
    env.read_text.assert_not_called()
    # Without --details the job may still list.
    assert main(["list"]) == 0


def test_list_undetectable_org_is_refused(
    env: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    env.detect_org.return_value = None
    assert main(["list"]) == 1
    assert "could not determine the GitHub org" in capsys.readouterr().err


# --- list: dates, --since and --json -----------------------------------------

OPENED_IN = "2026-06-10T08:00:00Z"
CLOSED_IN = "2026-07-01T09:30:00Z"
# Dated before the window of the --since tests below, so only its closed date can match.
EARLY_OPEN = "2025-01-01T00:00:00Z"
EARLY_CLOSE = "2025-02-01T00:00:00Z"
THIRD = "GHSA-3333-4444-5555"
FOURTH = "GHSA-6666-7777-8888"

_DATED = [
    Advisory(GHSA, "draft", "tool", (ISSUE,), external=False, created_at=OPENED_IN),
    Advisory(
        OTHER,
        "closed",
        None,
        (),
        external=True,
        created_at=EARLY_OPEN,
        closed_at=CLOSED_IN,
    ),
    Advisory(
        THIRD,
        "closed",
        "tool",
        (EXISTING,),
        external=False,
        created_at=EARLY_OPEN,
        closed_at=EARLY_CLOSE,
    ),
    Advisory(FOURTH, "draft", "tool", (), external=False),
]


def test_list_prints_opened_and_closed_dates(
    env: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    env.list_advisories.return_value = _DATED[:2]
    assert main(["list"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines == [
        f"{GHSA}  draft  tool  tracks: {ISSUE.slug}  opened: 2026-06-10",
        f"{OTHER}  closed  (no affected repo)  tracks: (no tracking issue)"
        "  opened: 2025-01-01  closed: 2026-07-01  [external report]",
    ]


def test_list_omits_dates_that_are_none(env: MagicMock, capsys: pytest.CaptureFixture[str]) -> None:
    env.list_advisories.return_value = [_DATED[3]]
    assert main(["list"]) == 0
    assert capsys.readouterr().out == f"{FOURTH}  draft  tool  tracks: (no tracking issue)\n"


def test_list_since_keeps_opened_or_closed_in_window(
    env: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    env.list_advisories.return_value = _DATED
    assert main(["list", "--since", "2026-06-01"]) == 0
    out = capsys.readouterr().out
    # GHSA was opened in the window, OTHER only closed in it; THIRD (opened and
    # closed before) and FOURTH (no dates) are left out.
    assert GHSA in out
    assert OTHER in out
    assert THIRD not in out
    assert FOURTH not in out


def test_list_since_matches_on_the_opened_date(
    env: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    env.list_advisories.return_value = [_DATED[0]]
    assert main(["list", "--since", "2026-06-10"]) == 0
    assert GHSA in capsys.readouterr().out
    assert main(["list", "--since", "2026-06-11"]) == 0
    assert "No security records in org/.github match." in capsys.readouterr().out


def test_list_since_keeps_a_record_closed_in_window(
    env: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    env.list_advisories.return_value = [_DATED[1]]
    assert main(["list", "--since", "2026-07-01"]) == 0
    assert OTHER in capsys.readouterr().out
    assert main(["list", "--since", "2026-07-02"]) == 0
    assert "No security records in org/.github match." in capsys.readouterr().out


def test_list_since_without_match_prints_the_prose_message(
    env: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    env.list_advisories.return_value = _DATED
    assert main(["list", "--since", "2030-01-01"]) == 0
    assert capsys.readouterr().out == "No security records in org/.github match.\n"


@pytest.mark.parametrize("bad", ["2026-13-01", "2026-02-30", "2026-6-1", "yesterday", ""])
def test_list_since_rejects_an_invalid_date(
    env: MagicMock, capsys: pytest.CaptureFixture[str], bad: str
) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(["list", "--since", bad])
    assert excinfo.value.code == 2
    assert "argument --since" in capsys.readouterr().err
    env.list_advisories.assert_not_called()


def test_list_json_prints_one_array_sorted_by_ghsa(
    env: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    env.list_advisories.return_value = _DATED[:3]
    assert main(["list", "--json"]) == 0
    out = capsys.readouterr().out
    assert SECRET not in out
    rows = json.loads(out)
    assert [row["ghsa_id"] for row in rows] == sorted([GHSA, OTHER, THIRD])
    by_id = {row["ghsa_id"]: row for row in rows}
    assert by_id[GHSA] == {
        "ghsa_id": GHSA,
        "state": "draft",
        "affected": "tool",
        "tracking": [ISSUE.slug],
        "external": False,
        "opened": "2026-06-10",
        "closed": None,
    }
    assert by_id[OTHER] == {
        "ghsa_id": OTHER,
        "state": "closed",
        "affected": None,
        "tracking": [],
        "external": True,
        "opened": "2025-01-01",
        "closed": "2026-07-01",
    }
    assert by_id[THIRD]["tracking"] == [EXISTING.slug]
    env.read_text.assert_not_called()


def test_list_json_empty_is_an_empty_array(
    env: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    env.list_advisories.return_value = _DATED
    assert main(["list", "--json", "--since", "2030-01-01"]) == 0
    assert capsys.readouterr().out == "[]\n"


def test_list_json_honours_state_and_since(
    env: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    env.list_advisories.return_value = _DATED
    assert main(["list", "--json", "--state", "closed", "--since", "2026-06-01"]) == 0
    assert [row["ghsa_id"] for row in json.loads(capsys.readouterr().out)] == [OTHER]


def test_day_takes_the_date_part_and_fails_on_anything_else() -> None:
    assert vrg_security_record._day("2026-03-04T05:06:07Z") == "2026-03-04"
    assert vrg_security_record._day(None) is None
    with pytest.raises(ValueError, match="not an ISO 8601 timestamp"):
        vrg_security_record._day("March 4th")


def test_list_json_with_details_is_refused(
    env: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    env.list_advisories.return_value = _DATED
    assert main(["list", "--json", "--details"]) == 1
    err = capsys.readouterr().err
    assert "--json cannot be combined with --details" in err
    assert SECRET not in err
    env.detect_org.assert_not_called()
    env.read_text.assert_not_called()


# --- show -------------------------------------------------------------------


def test_show_by_ghsa_prints_details(env: MagicMock, capsys: pytest.CaptureFixture[str]) -> None:
    env.list_advisories.return_value = _ADVISORIES
    assert main(["show", GHSA]) == 0
    out = capsys.readouterr().out
    assert f"{GHSA}  draft  tool" in out
    assert f"summary: {SECRET}" in out
    assert f"{SECRET} details" in out


def test_show_by_issue_ref_reads_its_advisory_line(
    env: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    env.list_advisories.return_value = _ADVISORIES
    env.read_json.return_value = {"body": f"Neutral.\n\nSecurity advisory: {HOME} {GHSA}"}
    assert main(["show", ISSUE.slug]) == 0
    env.read_json.assert_called_once_with(
        "issue", "view", "321", "--repo", "org/.github", "--json", "body"
    )
    env.detect_org.assert_not_called()
    assert f"summary: {SECRET}" in capsys.readouterr().out


def test_show_issue_without_advisory_line(
    env: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["show", ISSUE.slug]) == 1
    assert f"{ISSUE.slug} has no Security advisory: line" in capsys.readouterr().err


def test_show_missing_advisory(env: MagicMock, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["show", GHSA]) == 1
    assert f"advisory {GHSA} does not exist in {HOME}" in capsys.readouterr().err
    env.read_text.assert_not_called()


def test_show_issue_prints_every_pair(env: MagicMock, capsys: pytest.CaptureFixture[str]) -> None:
    env.list_advisories.return_value = [
        _ADVISORIES[0],
        Advisory(OTHER, "closed", None, (ISSUE,), external=True),
    ]
    env.read_json.return_value = {
        "body": f"Neutral.\n\nSecurity advisory: {HOME} {OTHER}\nSecurity advisory: {HOME} {GHSA}"
    }
    env.read_text.side_effect = lambda _home, ghsa: (f"summary of {ghsa}", f"details of {ghsa}")
    assert main(["show", ISSUE.slug]) == 0
    assert env.list_advisories.call_count == 1
    assert capsys.readouterr().out == (
        f"{OTHER}  closed  (no affected repo)  tracks: {ISSUE.slug}  [external report]\n"
        f"summary: summary of {OTHER}\n"
        "description:\n"
        f"details of {OTHER}\n"
        "\n"
        f"{GHSA}  draft  tool  tracks: {ISSUE.slug}\n"
        f"summary: summary of {GHSA}\n"
        "description:\n"
        f"details of {GHSA}\n"
    )


def test_show_issue_omits_untracked_advisory(
    env: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    # OTHER is named by the body but tracks no issue: its details never print.
    env.list_advisories.return_value = _ADVISORIES
    env.read_json.return_value = {
        "body": f"Security advisory: {HOME} {OTHER}\nSecurity advisory: {HOME} {GHSA}"
    }
    env.read_text.side_effect = lambda _home, ghsa: (f"summary of {ghsa}", f"details of {ghsa}")
    assert main(["show", ISSUE.slug]) == 0
    captured = capsys.readouterr()
    assert f"summary of {GHSA}" in captured.out
    assert OTHER not in captured.out
    assert captured.err == (
        f"vrg-security-record: not shown: advisory {OTHER} does not track {ISSUE.slug}\n"
    )
    env.read_text.assert_called_once_with(HOME, GHSA)


def test_show_issue_refuses_when_no_named_advisory_tracks_it(
    env: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    env.list_advisories.return_value = [
        Advisory(GHSA, "draft", "tool", (EXISTING,), external=False),
        _ADVISORIES[1],
    ]
    env.read_json.return_value = {
        "body": f"Security advisory: {HOME} {GHSA}\nSecurity advisory: {HOME} {OTHER}"
    }
    assert main(["show", ISSUE.slug]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"vrg-security-record: not shown: advisories {GHSA}, {OTHER} do not track {ISSUE.slug}\n"
        f"vrg-security-record: no advisory {ISSUE.slug} names tracks it\n"
    )
    env.read_text.assert_not_called()


def test_show_by_ghsa_needs_no_tracking(env: MagicMock, capsys: pytest.CaptureFixture[str]) -> None:
    # Asked for by GHSA ID, the advisory itself is the subject: no issue to track.
    env.list_advisories.return_value = _ADVISORIES
    assert main(["show", OTHER]) == 0
    assert f"summary: {SECRET}" in capsys.readouterr().out


def test_show_issue_refuses_when_a_named_advisory_is_missing(
    env: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = "GHSA-mmmm-mmmm-mmmm"
    env.list_advisories.return_value = _ADVISORIES
    env.read_json.return_value = {
        "body": f"Security advisory: {HOME} {GHSA}\nSecurity advisory: {HOME} {missing}"
    }
    assert main(["show", ISSUE.slug]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert f"advisory {missing} does not exist in {HOME}" in captured.err
    assert GHSA not in captured.err
    env.read_text.assert_not_called()


def test_show_issue_refuses_naming_every_missing_advisory(
    env: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    first, second = "GHSA-mmmm-mmmm-mmmm", "GHSA-nnnn-nnnn-nnnn"
    env.list_advisories.return_value = _ADVISORIES
    env.read_json.return_value = {
        "body": (
            f"Security advisory: {HOME} {first}\n"
            f"Security advisory: {HOME} {GHSA}\n"
            f"Security advisory: {HOME} {second}"
        )
    }
    assert main(["show", ISSUE.slug]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert f"advisories {first}, {second} do not exist in {HOME}" in captured.err
    env.read_text.assert_not_called()


# --- retarget ---------------------------------------------------------------


def test_retarget_cli_moves_tracking(env: MagicMock, capsys: pytest.CaptureFixture[str]) -> None:
    second = IssueRef("org", ".github", 400)
    assert (
        main(["retarget", GHSA, "--from", EXISTING.slug, "--to", ISSUE.slug, "--to", second.slug])
        == 0
    )
    env.retarget.assert_called_once_with(HOME, GHSA, [ISSUE, second], source=EXISTING, drop=[])
    assert f"Retargeted {GHSA} to {ISSUE.slug}, {second.slug}." in capsys.readouterr().out


def test_retarget_cli_prints_each_transfer_note(
    env: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    note = (
        f"org/.github#10 was transferred to {ISSUE.slug}, a target: "
        "nothing left to unmark at org/.github#10"
    )
    env.retarget.return_value = (note,)
    assert main(["retarget", GHSA, "--from", EXISTING.slug, "--to", ISSUE.slug]) == 0
    assert capsys.readouterr().out == f"{GHSA}: {note}.\nRetargeted {GHSA} to {ISSUE.slug}.\n"


def test_retarget_cli_failure_exits_nonzero(
    env: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    env.retarget.side_effect = RetargetError(f"advisory {GHSA}: marking {ISSUE.slug} failed")
    assert main(["retarget", GHSA, "--from", EXISTING.slug, "--to", ISSUE.slug]) == 1
    assert f"advisory {GHSA}: marking {ISSUE.slug} failed" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["retarget", "nope", "--from", "org/a#2", "--to", "org/a#1"], "GHSA must be a GHSA ID"),
        (["retarget", GHSA, "--from", EXISTING.slug, "--to", "#1"], "--to must be owner/repo#N"),
        (
            ["retarget", GHSA, "--from", EXISTING.slug, "--to", "org/a#1", "--to", "other/b#2"],
            "the --to issues span orgs (org, other)",
        ),
    ],
)
def test_retarget_cli_refuses_bad_input(
    env: MagicMock, capsys: pytest.CaptureFixture[str], argv: list[str], message: str
) -> None:
    assert main(argv) == 1
    assert message in capsys.readouterr().err
    env.retarget.assert_not_called()


def test_cli_retarget_requires_from(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(["retarget", GHSA, "--to", ISSUE.slug])
    assert excinfo.value.code == 2
    assert "--from" in capsys.readouterr().err


def test_cli_retarget_passes_each_drop(env: MagicMock) -> None:
    second = IssueRef("org", ".github", 400)
    argv = ["retarget", GHSA, "--from", EXISTING.slug, "--to", ISSUE.slug]
    assert main([*argv, "--drop", second.slug, "--drop", TRACKED.slug]) == 0
    env.retarget.assert_called_once_with(
        HOME, GHSA, [ISSUE], source=EXISTING, drop=[second, TRACKED]
    )


def test_cli_retarget_refusal_exits_nonzero(
    env: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    env.retarget.side_effect = RetargetRefusedError(
        f"advisory {GHSA}: --from {EXISTING.slug} is not an issue it tracks"
    )
    assert main(["retarget", GHSA, "--from", EXISTING.slug, "--to", ISSUE.slug]) == 1
    assert "is not an issue it tracks" in capsys.readouterr().err


_FIX = IssueRef("fix", ".github", 20)
_FIX2 = IssueRef("fix", "tool", 21)
_COPY = "GHSA-c0py-2345-wxyz"


def test_cli_retarget_to_another_org_moves_the_advisory(
    env: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    note = f"{EXISTING.slug} was transferred to org/tool#56: followed the transfer"
    env.retarget.return_value = (note, security_records.moved_to_line("fix/.github", _COPY))
    argv = ["retarget", GHSA, "--from", EXISTING.slug, "--to", _FIX.slug, "--to", _FIX2.slug]
    with patch(f"{_GH}.target_org", wraps=github.target_org) as target_org:
        assert main(argv) == 0
    # The CLI enters the advisory's own org; the library enters the fix org.
    target_org.assert_called_once_with("org")
    env.advisory_home.assert_called_once_with("org")
    env.retarget.assert_called_once_with(HOME, GHSA, [_FIX, _FIX2], source=EXISTING, drop=[])
    assert capsys.readouterr().out == (
        f"{GHSA}: {note}.\n"
        f"Moved {GHSA} to fix/.github as {_COPY}, tracked by {_FIX.slug}, {_FIX2.slug}; "
        f"{GHSA} is closed as moved.\n"
    )


def test_cli_retarget_targets_spanning_orgs_are_refused(
    env: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = ["retarget", GHSA, "--from", EXISTING.slug, "--to", ISSUE.slug, "--to", _FIX.slug]
    assert main(argv) == 1
    err = capsys.readouterr().err
    assert "duplicate the advisory into each org" in err
    assert "break the finding up into separate advisories" in err
    env.retarget.assert_not_called()


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["--from", "#1", "--to", "org/a#1"], "--from must be owner/repo#N"),
        (["--from", "org/a#2", "--to", "org/a#1", "--drop", "#3"], "--drop must be owner/repo#N"),
        (["--from", "org/a#2", "--to", "org/a#1", "--drop", "other/b#3"], "cross-org"),
        (["--from", "org/a#2", "--to", "fix/a#1", "--drop", "fix/b#3"], "cross-org"),
    ],
)
def test_cli_retarget_refuses_a_bad_source_or_drop(
    env: MagicMock, capsys: pytest.CaptureFixture[str], argv: list[str], message: str
) -> None:
    assert main(["retarget", GHSA, *argv]) == 1
    assert message in capsys.readouterr().err
    env.retarget.assert_not_called()


# --- close (issue #4000) ----------------------------------------------------

_REASON = "the epic was closed as not planned"


def _close_result(closed: bool = True, notes: tuple[str, ...] = ()) -> security_records.CloseResult:
    return security_records.CloseResult(issues=(ISSUE, EXISTING), notes=notes, closed=closed)


def test_close_cli_closes_and_names_the_issues(
    env: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    with patch(f"{_SR}.close_record", return_value=_close_result()) as close:
        assert main(["close", GHSA, "--reason", f" {_REASON} "]) == 0
    close.assert_called_once_with(HOME, GHSA, _REASON)
    captured = capsys.readouterr()
    assert captured.out == (
        f"Closed {GHSA} in {HOME}; the reason is on {ISSUE.slug}, {EXISTING.slug}.\n"
    )
    assert _REASON not in captured.out
    assert captured.err == ""


def test_close_cli_reports_an_already_closed_record_and_its_notes(
    env: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    note = f"org/.github#10 was transferred to {ISSUE.slug}: commented there"
    result = _close_result(closed=False, notes=(note,))
    with patch(f"{_SR}.close_record", return_value=result):
        assert main(["close", GHSA, "--reason", _REASON]) == 0
    assert capsys.readouterr().out == (
        f"{GHSA}: {note}.\n"
        f"{GHSA} was already closed in {HOME}; the reason is on {ISSUE.slug}, {EXISTING.slug}.\n"
    )


def test_close_cli_failure_exits_nonzero(
    env: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    error = security_records.CloseError(f"advisory {GHSA}: open issue {ISSUE.slug}; close")
    with patch(f"{_SR}.close_record", side_effect=error):
        assert main(["close", GHSA, "--reason", _REASON]) == 1
    assert capsys.readouterr().err == (
        f"vrg-security-record: advisory {GHSA}: open issue {ISSUE.slug}; close\n"
    )


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["close", "nope", "--reason", _REASON], "GHSA must be a GHSA ID"),
        (["close", GHSA, "--reason", "  "], "--reason: the close reason is empty"),
        (["close", GHSA, "--reason", "a\nb"], "--reason: the close reason must be one line"),
    ],
)
def test_close_cli_refuses_bad_input(
    env: MagicMock, capsys: pytest.CaptureFixture[str], argv: list[str], message: str
) -> None:
    with patch(f"{_SR}.close_record") as close:
        assert main(argv) == 1
    assert message in capsys.readouterr().err
    close.assert_not_called()
    env.advisory_home.assert_not_called()


def test_close_cli_requires_a_reason(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["close", GHSA])
    assert exc.value.code == 2
    assert "--reason" in capsys.readouterr().err


def test_close_cli_undetectable_org_is_refused(
    env: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    env.detect_org.return_value = None
    with patch(f"{_SR}.close_record") as close:
        assert main(["close", GHSA, "--reason", _REASON]) == 1
    assert "could not determine the GitHub org" in capsys.readouterr().err
    close.assert_not_called()


# --- sync -------------------------------------------------------------------

_REAL_LIST_ADVISORIES = security_records.list_advisories
_STATE_URL = f"repos/{HOME}/security-advisories"
_CLOSED_ISSUE = SecurityIssue(ISSUE, False, (GHSA,), "completed")


def _sync(
    env: MagicMock,
    argv: list[str],
    *,
    issues: list[SecurityIssue],
    advisories: list[Advisory] | None,
    write: MagicMock,
) -> int:
    # advisories=None leaves list_advisories to the caller's own patch.
    if advisories is not None:
        env.list_advisories.return_value = advisories
    # Every tracked issue is unparented: the close guard fires on no queue item.
    with (
        patch(f"{_SR}.security_issues", return_value=issues),
        patch(f"{_SR}.epics.native_parent_of", return_value=None),
        patch(f"{_GH}.repo_exists", return_value=True),
        patch(f"{_GH}.write_json", write),
    ):
        return main(argv)


def test_sync_holds_an_advisory_a_non_completed_close_ended(
    env: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    write = MagicMock()
    rc = _sync(
        env,
        ["sync"],
        issues=[SecurityIssue(ISSUE, False, (GHSA,), "not_planned")],
        advisories=[Advisory(GHSA, "draft", "tool", (ISSUE,), external=False)],
        write=write,
    )
    assert rc == 0
    write.assert_not_called()
    out = capsys.readouterr().out
    assert "0 advisory states synced, 0 broken pairs, 1 held, 0 errors." in out
    assert f"- held: {GHSA} ({ISSUE.slug}): retarget it to a fix task" in out


def test_sync_help_says_who_runs_it(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["sync", "--help"])
    text = " ".join(capsys.readouterr().out.split())
    assert "the human or the user agent runs it" in text
    assert "held:" in text


def test_sync_sets_paired_advisory_states(
    env: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    write = MagicMock()
    reopened = IssueRef("org", "tool", 9)
    rc = _sync(
        env,
        ["sync"],
        issues=[_CLOSED_ISSUE, SecurityIssue(reopened, True, (OTHER,), None)],
        advisories=[
            Advisory(GHSA, "draft", "tool", (ISSUE,), external=False),
            Advisory(OTHER, "closed", "tool", (reopened,), external=False),
        ],
        write=write,
    )
    assert rc == 0
    assert write.call_args_list == [
        call("PATCH", f"{_STATE_URL}/{GHSA}", {"state": "closed"}),
        call("PATCH", f"{_STATE_URL}/{OTHER}", {"state": "draft"}),
    ]
    env.detect_org.assert_called_once_with()
    env.advisory_home.assert_called_once_with("org")
    out = capsys.readouterr().out
    assert "Security records: 2 advisory states synced, 0 broken pairs, 0 held, 0 errors." in out


def test_sync_dry_run_writes_nothing(env: MagicMock, capsys: pytest.CaptureFixture[str]) -> None:
    write = MagicMock()
    rc = _sync(
        env,
        ["sync", "--dry-run"],
        issues=[_CLOSED_ISSUE],
        advisories=[Advisory(GHSA, "draft", "tool", (ISSUE,), external=False)],
        write=write,
    )
    assert rc == 0
    write.assert_not_called()
    out = capsys.readouterr().out
    assert (
        "Security records (preview): 1 advisory state would sync, 0 broken pairs, 0 held, 0 errors."
        in out
    )


@pytest.mark.parametrize(("argv", "expected_rc"), [(["sync"], 1), (["sync", "--dry-run"], 0)])
def test_sync_reports_broken_pairs(
    env: MagicMock, capsys: pytest.CaptureFixture[str], argv: list[str], expected_rc: int
) -> None:
    write = MagicMock()
    rc = _sync(
        env,
        argv,
        issues=[_CLOSED_ISSUE],
        advisories=[
            Advisory(GHSA, "draft", "tool", (ISSUE,), external=False),
            Advisory(OTHER, "draft", "tool", (), external=False),
        ],
        write=write,
    )
    # Sync fails on a broken pair after syncing the rest; the preview only reports.
    assert rc == expected_rc
    assert write.call_count == (1 if expected_rc else 0)
    out = capsys.readouterr().out
    assert "1 broken pair, 0 held, 0 errors." in out
    assert f"- broken: {OTHER}: no security issue names this advisory" in out


def test_sync_lists_external_reports_untouched(
    env: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    write = MagicMock()
    external = Advisory(OTHER, "triage", None, (), external=True)
    rc = _sync(env, ["sync"], issues=[], advisories=[external], write=write)
    assert rc == 0
    write.assert_not_called()
    out = capsys.readouterr().out
    assert "Security records: 0 advisory states synced, 0 broken pairs, 0 held, 0 errors." in out
    assert f"- unpaired external report (left untouched): {OTHER}" in out


@pytest.mark.parametrize("write_fails", [False, True])
def test_sync_output_names_only_ids_and_states(
    env: MagicMock, capsys: pytest.CaptureFixture[str], *, write_fails: bool
) -> None:
    # The raw API rows carry the private summary and description; the pass must
    # never print them, on success or when a state write fails.
    rows = [
        {
            "ghsa_id": GHSA,
            "state": "draft",
            "summary": SECRET,
            "description": SECRET,
            "affected": "tool",
            "submission": False,
            "tracking": [f"Tracking issue: {ISSUE.slug}"],
        },
        {"ghsa_id": OTHER, "state": "draft", "summary": SECRET, "tracking": []},
    ]
    error = github.GitHubAPIError(1, ["gh", "api"], SECRET, "HTTP 403: Forbidden")
    write = MagicMock(side_effect=error if write_fails else None)
    env.read_json_paginated.return_value = rows
    with patch(f"{_SR}.list_advisories", _REAL_LIST_ADVISORIES):
        rc = _sync(env, ["sync"], issues=[_CLOSED_ISSUE], advisories=None, write=write)
    assert rc == 1
    captured = capsys.readouterr()
    assert SECRET not in captured.out
    assert SECRET not in captured.err
    if write_fails:
        assert "vrg-security-record: security records pass failed" in captured.err
        assert "HTTP 403: Forbidden" in captured.err
    else:
        assert "1 advisory state synced, 1 broken pair, 0 held, 0 errors." in captured.out
        assert OTHER in captured.out


def test_sync_list_failure_fails_loud(env: MagicMock, capsys: pytest.CaptureFixture[str]) -> None:
    env.list_advisories.side_effect = _gh_error(stderr="HTTP 403: Resource not accessible")
    rc = _sync(
        env, ["sync", "--dry-run"], issues=[_CLOSED_ISSUE], advisories=None, write=MagicMock()
    )
    assert rc == 1
    captured = capsys.readouterr()
    assert "vrg-security-record: security records pass failed" in captured.err
    assert "Resource not accessible" in captured.err
    assert "Security records" not in captured.out


def test_sync_org_without_security_items_skips_home_lookup(
    env: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    # An owner with no security issue and no .github has nothing to check: the
    # advisory home is never resolved and the pass is not an error.
    write = MagicMock()
    with (
        patch(f"{_SR}.security_issues", return_value=[]),
        patch(f"{_GH}.repo_exists", return_value=False) as exists,
        patch(f"{_GH}.write_json", write),
    ):
        rc = main(["sync"])
    assert rc == 0
    exists.assert_called_once_with("org", ".github")
    env.advisory_home.assert_not_called()
    write.assert_not_called()
    assert "Security records: none." in capsys.readouterr().out


def test_sync_missing_token_exits_1(env: MagicMock, capsys: pytest.CaptureFixture[str]) -> None:
    missing = github.MissingGitHubTokenError(1, ["gh"], "", "set the GH_TOKEN environment variable")
    with (
        patch(f"{_SR}.security_issues", side_effect=missing),
        pytest.raises(SystemExit) as excinfo,
    ):
        main(["sync"])
    assert excinfo.value.code == 1
    assert "no GitHub token available" in capsys.readouterr().err
    env.advisory_home.assert_not_called()


def test_sync_undetectable_org_is_refused(
    env: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    env.detect_org.return_value = None
    assert main(["sync"]) == 1
    assert "could not determine the GitHub org" in capsys.readouterr().err
    env.advisory_home.assert_not_called()


def test_sync_help_names_its_permission(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["sync", "--help"])
    assert exc.value.code == 0
    text = " ".join(capsys.readouterr().out.split())
    assert "Repository security advisories: read and write" in text
    assert "--dry-run" in text


# --- helpers ----------------------------------------------------------------


def test_reason_keeps_stderr_drops_stdout() -> None:
    reason = vrg_security_record._reason
    text = reason(_gh_error(stdout=SECRET, stderr="  HTTP 422\n  Validation  "))
    assert "HTTP 422 Validation" in text
    assert SECRET not in text
    as_bytes = subprocess.CalledProcessError(1, ["gh"], SECRET.encode(), b"boom")
    assert reason(as_bytes).endswith("stderr: boom")
    no_stderr = subprocess.CalledProcessError(2, ["gh"], SECRET, None)
    assert "stderr" not in reason(no_stderr)
    assert SECRET not in reason(no_stderr)
    assert reason(ValueError("a\n b")) == "a b"


def test_ref_from_url() -> None:
    assert vrg_security_record._ref_from_url(URL + "/") == ISSUE
    with pytest.raises(ValueError, match="not an issue URL"):
        vrg_security_record._ref_from_url("https://github.com/org/.github/pull/3")


def test_main_requires_a_subcommand(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main([])
    assert exc.value.code == 2
    assert "vrg-security-record" in capsys.readouterr().err


def test_main_unknown_failure_propagates(env: MagicMock) -> None:
    env.list_advisories.side_effect = RuntimeError("unexpected")
    with pytest.raises(RuntimeError, match="unexpected"):
        main(["list"])
    assert env.list_advisories.mock_calls == [call(HOME)]


# --- note (issue #3998) -------------------------------------------------------

# Stands in for the private note text: it must never reach stdout or stderr.
_NOTE = "FIXTURE-PRIVATE-NOTE-TEXT"


@pytest.fixture
def note_file(tmp_path: Path) -> str:
    path = tmp_path / "note.md"
    path.write_text(f"{_NOTE}\n")
    return str(path)


@pytest.mark.parametrize("written", [True, False])
def test_note_cli_appends_and_prints_ids_only(
    env: MagicMock, capsys: pytest.CaptureFixture[str], note_file: str, written: bool
) -> None:
    before = datetime.now(UTC).date()
    with patch(f"{_SR}.note_record", return_value=written) as note:
        assert main(["note", GHSA, "--file", note_file]) == 0
    home, ghsa, text, day = note.call_args.args
    assert (home, ghsa, text) == (HOME, GHSA, _NOTE)
    assert before <= day <= datetime.now(UTC).date()
    captured = capsys.readouterr()
    assert captured.out == f"Noted {GHSA} in {HOME}.\n"
    assert captured.err == ""


def test_note_cli_failure_exits_nonzero_without_the_note(
    env: MagicMock, capsys: pytest.CaptureFixture[str], note_file: str
) -> None:
    error = security_records.NoteError(f"advisory {GHSA} does not exist in {HOME}")
    with patch(f"{_SR}.note_record", side_effect=error):
        assert main(["note", GHSA, "--file", note_file]) == 1
    captured = capsys.readouterr()
    assert captured.err == f"vrg-security-record: advisory {GHSA} does not exist in {HOME}\n"
    assert captured.out == ""
    assert _NOTE not in captured.err


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("\n  \n", "--file: the note is empty"),
        (
            f"{_NOTE}\nTracking issue: org/tool#12\n",
            "--file: the note has a 'Tracking issue:' line",
        ),
        *(
            (f"{_NOTE}\n{line}\n", "--file: the note has a 'Moved from:' or 'Moved to:' line")
            for line in _MOVE_LINES
        ),
    ],
)
def test_note_cli_refuses_a_bad_note(
    env: MagicMock,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    content: str,
    message: str,
) -> None:
    path = tmp_path / "note.md"
    path.write_text(content)
    with patch(f"{_SR}.note_record") as note:
        assert main(["note", GHSA, "--file", str(path)]) == 1
    err = capsys.readouterr().err
    assert message in err
    assert _NOTE not in err
    note.assert_not_called()
    env.advisory_home.assert_not_called()


def test_note_cli_refuses_a_bad_ghsa_or_unreadable_file(
    env: MagicMock, capsys: pytest.CaptureFixture[str], tmp_path: Path, note_file: str
) -> None:
    with patch(f"{_SR}.note_record") as note:
        assert main(["note", "nope", "--file", note_file]) == 1
        assert "GHSA must be a GHSA ID" in capsys.readouterr().err
        assert main(["note", GHSA, "--file", str(tmp_path / "missing.md")]) == 1
        assert "cannot read --file" in capsys.readouterr().err
    note.assert_not_called()


def test_note_cli_requires_a_file(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["note", GHSA])
    assert exc.value.code == 2
    assert "--file" in capsys.readouterr().err


def test_note_cli_undetectable_org_is_refused(
    env: MagicMock, capsys: pytest.CaptureFixture[str], note_file: str
) -> None:
    env.detect_org.return_value = None
    with patch(f"{_SR}.note_record") as note:
        assert main(["note", GHSA, "--file", note_file]) == 1
    assert "could not determine the GitHub org" in capsys.readouterr().err
    note.assert_not_called()


# --- trusted issue bodies only (epic vergil-project/.github#1467) -------------------

_SKIP = trust.Skipped("org/tool", 55, "issue", "drive-by", "t", "body", "untrusted")


def test_create_attach_to_an_untrusted_issue_stops_with_one_line(
    env: MagicMock, files: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    env.mark_issue.side_effect = trust.UntrustedContentError(_SKIP, "the issue body is untrusted")
    assert main(_create_argv(files, "--issue", EXISTING.slug)) == 1
    err = capsys.readouterr().err
    assert err.count("\n") == 1
    assert (
        f"advisory {GHSA} exists but marking {EXISTING.slug} failed: stopped before any write"
        in err
    )
    assert "org/tool#55 issue drive-by" in err
    assert "--resume" in err
    assert SECRET not in err
    env.pair.assert_not_called()


def test_sync_reports_an_untrusted_issue_and_exits_1(
    env: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    write = MagicMock()
    untrusted = SecurityIssue(EXISTING, False, (), "completed", skipped=_SKIP)
    advisory = Advisory(GHSA, "draft", "tool", (EXISTING,), external=False)
    rc = _sync(env, ["sync"], issues=[untrusted], advisories=[advisory], write=write)
    assert rc == 1
    write.assert_not_called()
    captured = capsys.readouterr()
    assert "Security records: 0 advisory states synced, 0 broken pairs, 0 held, 0 errors." in (
        captured.out
    )
    assert f"- untrusted: {GHSA}: an issue it tracks has an untrusted body, left unchanged" in (
        captured.out
    )
    assert captured.err == (
        "skipped untrusted content: org/tool#55 issue drive-by at t on body (untrusted)\n"
    )


@pytest.mark.parametrize(
    "error",
    [
        trust.TrustReadError("read_issue org/tool#55", "the GraphQL call failed: HTTP 502"),
        trust.UntrustedContentError(_SKIP, "the issue body is untrusted"),
        TrustedAuthorsNotConfiguredError("trusted authors are not configured"),
    ],
)
def test_a_trust_error_reaching_the_boundary_is_one_line(
    env: MagicMock,
    capsys: pytest.CaptureFixture[str],
    error: Exception,
) -> None:
    # cli_main maps a trust-layer error that escapes a command to one line.
    env.list_advisories.side_effect = error
    with pytest.raises(SystemExit) as excinfo:
        main(["list"])
    assert excinfo.value.code == 1
    assert capsys.readouterr().err == f"vrg-security-record: {error}\n"


def test_an_untrusted_stop_under_actions_names_only_its_cause(
    env: MagicMock, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    env.list_advisories.side_effect = trust.UntrustedContentError(_SKIP, "the body is untrusted")
    with pytest.raises(SystemExit) as excinfo:
        main(["list"])
    assert excinfo.value.code == 1
    err = capsys.readouterr().err
    assert err == (
        "vrg-security-record: stopped before any write on untrusted content (untrusted)\n"
    )
    assert "drive-by" not in err
