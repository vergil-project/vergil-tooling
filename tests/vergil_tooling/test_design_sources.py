"""Tests for vergil_tooling.lib.design_sources: the fixed paths, the Evolution log, resolution."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING
from unittest.mock import MagicMock, patch

import pytest

from vergil_tooling.lib import (
    design_sources,
    epic_chain,
    epics,
    forge_access,
    forge_epics,
    proxies,
    trust,
)
from vergil_tooling.lib.design_sources import (
    DocPath,
    EvolutionLogError,
    Source,
    epic_dirs,
    evolution_span,
    parse_doc_path,
    strip_evolution,
)
from vergil_tooling.lib.epics import IssueRef
from vergil_tooling.lib.forgejo import issues as forge_issues
from vergil_tooling.lib.forgejo.client import ForgejoError
from vergil_tooling.lib.forgejo.issues import ForgeIssue

if TYPE_CHECKING:
    from collections.abc import Generator

EPIC = IssueRef("org", ".github", 12)
PRIMARY = IssueRef("other", ".github", 7)
PROXY = IssueRef("org", ".github", 40)
TASK = IssueRef("org", "repo", 42)
EVO = "## Evolution during execution"
FORGE = "http://forge.home.arpa:3300/"
FORGE_HOME = "http://forge.home.arpa:3300/org/.github"


def _issue(ref: IssueRef, labels: frozenset[str] = frozenset(), state: str = "open") -> ForgeIssue:
    return ForgeIssue(
        ref=ref,
        title="a title",
        body="",
        state=state,
        labels=labels,
        author="someone",
        original_author=None,
        is_pull=False,
    )


# --- the fixed paths ----------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("epics/12-a/spec.md", DocPath(12, "a", "spec")),
        (
            "epics/1919-tiered-task-run-triage/plan.md",
            DocPath(1919, "tiered-task-run-triage", "plan"),
        ),
        ("epics/3-a1-b2/retrospective.md", DocPath(3, "a1-b2", "retrospective")),
    ],
)
def test_parse_doc_path_accepts_fixed_form(path: str, expected: DocPath) -> None:
    assert parse_doc_path(path) == expected


@pytest.mark.parametrize(
    "path",
    [
        "docs/specs/x.md",
        "epics/12-a/notes.md",
        "epics/12-a/spec.markdown",
        "epics/12-a/spec.md.bak",
        "epics/12-a/sub/spec.md",
        "epics/abc-x/spec.md",
        "epics/12-A/spec.md",
        "epics/12-a--b/spec.md",
        "epics/12-/spec.md",
        "epics/0-a/spec.md",
        "epics/012-a/spec.md",
        "epics/archive/12-a/spec.md",
        "epics/12-a/spec.md\n",
        "vergil-vm:epics/12-a/spec.md",
        "/epics/12-a/spec.md",
        "",
    ],
)
def test_parse_doc_path_rejects(path: str) -> None:
    assert parse_doc_path(path) is None


def test_doc_path_path_is_the_fixed_form() -> None:
    assert DocPath(12, "a-b", "plan").path == "epics/12-a-b/plan.md"


# --- the Evolution log --------------------------------------------------------


def test_strip_evolution_drops_section_to_next_heading() -> None:
    text = f"# T\n\nintro\n\n{EVO}\n\nlog\n\n## Next\n\nkeep\n"
    assert strip_evolution(text) == "# T\n\nintro\n\n## Next\n\nkeep\n"


def test_strip_evolution_at_end_of_file() -> None:
    text = f"## A\n\nx\n\n{EVO}\n\nlog\n"
    assert strip_evolution(text) == "## A\n\nx\n\n"


def test_strip_evolution_heading_without_newline_at_eof() -> None:
    assert strip_evolution(f"## A\n{EVO}") == "## A\n"


def test_strip_evolution_level_three_heading_does_not_end_it() -> None:
    text = f"{EVO}\n\n### sub\n\nlog\n\n## Next\n"
    assert strip_evolution(text) == "## Next\n"


def test_strip_evolution_absent_is_identity() -> None:
    text = "## A\n\nno log here\n"
    assert strip_evolution(text) == text


def test_strip_evolution_keeps_crlf_outside_the_section() -> None:
    text = f"## A\r\n\r\nx\r\n\r\n{EVO}\r\n\r\nlog\r\n\r\n## B\r\n"
    assert strip_evolution(text) == "## A\r\n\r\nx\r\n\r\n## B\r\n"


def test_strip_evolution_heading_in_code_fence_is_not_the_section() -> None:
    text = f"```md\n{EVO}\n```\n\n## Keep\n"
    assert strip_evolution(text) == text


def test_strip_evolution_fence_in_section_does_not_end_it() -> None:
    text = f"{EVO}\n```\n## not a heading\n```\n## Next\n"
    assert strip_evolution(text) == "## Next\n"


def test_strip_evolution_tilde_fence_only_closes_on_tildes() -> None:
    text = f"{EVO}\n~~~\n```\n## not a heading\n~~~\n## Next\n"
    assert strip_evolution(text) == "## Next\n"


def test_strip_evolution_two_headings_raises() -> None:
    with pytest.raises(EvolutionLogError, match="occurs 2 times"):
        strip_evolution(f"{EVO}\n\na\n\n{EVO}\n\nb\n")


def test_evolution_span_gives_the_range() -> None:
    lines = ["a\n", f"{EVO}\n", "log\n", "## Next\n", "z\n"]
    assert evolution_span(lines) == (1, 3)


def test_evolution_span_none_when_absent() -> None:
    assert evolution_span(["## A\n", "text\n"]) is None


def test_evolution_span_to_end_when_no_next_heading() -> None:
    assert evolution_span([f"{EVO}\n", "log\n"]) == (0, 2)


def test_evolution_span_fenced_heading_is_not_counted() -> None:
    assert evolution_span(["```\n", f"{EVO}\n", "```\n"]) is None


def test_evolution_span_unclosed_fence_hides_later_heading() -> None:
    lines = [f"{EVO}\n", "```\n", "## Next\n"]
    assert evolution_span(lines) == (0, 3)


# --- the directory ------------------------------------------------------------


@pytest.mark.parametrize(
    ("tree", "expected"),
    [
        (["epics/12-x/spec.md", "epics/12-x/plan.md"], ["epics/12-x"]),
        (["epics/12-b/spec.md", "epics/12-a/plan.md"], ["epics/12-a", "epics/12-b"]),
        (["epics/120-x/spec.md", "epics/1-x/spec.md"], []),
        (["epics/12-A/spec.md", "epics/12-x", "README.md", "epics/archive/12-x/spec.md"], []),
        (["epics/12-x/a/b.md"], ["epics/12-x"]),
        ([], []),
    ],
)
def test_epic_dirs(tree: list[str], expected: list[str]) -> None:
    assert epic_dirs(tree, 12) == expected


# --- resolution ---------------------------------------------------------------


class _World:
    """Stands in for the lookups behind resolve(): the task, the proxy link and the git calls."""

    def __init__(self) -> None:
        self.found = epics.TaskEpic(TASK, EPIC, epics.DEVELOPMENT_KIND, EPIC, "OPEN")
        self.proxied = False
        self.primary: IssueRef | Exception = PRIMARY
        self.names: list[str] = []
        self.blobs: dict[str, bytes] = {}
        self.rev_error: Exception | None = None
        self.git = MagicMock()
        self.git.read_output.side_effect = self._read_output
        self.git.remote_url.return_value = "https://github.com/org/.github"
        self.git.blob_bytes.side_effect = lambda sha: self.blobs[sha.removeprefix("sha:")]
        self.read_issue = MagicMock()
        # The local forge: None means no forge origin (the GitHub path).
        self.forge: str | None = None
        self.client = MagicMock(name="forge client")
        self.forge_client = MagicMock(name="forge_client", return_value=self.client)
        self.issues: dict[IssueRef, ForgeIssue] = {}
        self.blockers: dict[IssueRef, list[IssueRef]] = {}
        self.read_error: Exception | None = None

    def get_issue(self, _client: object, ref: IssueRef) -> ForgeIssue:
        if self.read_error is not None:
            raise self.read_error
        return self.issues[ref]

    def blocks(self, _client: object, ref: IssueRef) -> list[IssueRef]:
        return self.blockers.get(ref, [])

    def _read_output(self, *args: str) -> str:
        if args[0] == "ls-tree":
            return "\0".join(self.names) + "\0"
        if args[-1].endswith("^{commit}"):
            if self.rev_error is not None:
                raise self.rev_error
            return "c0ffee"
        return f"sha:{args[-1].split(':', 1)[1]}"

    def primary_of(self, _proxy: IssueRef) -> IssueRef:
        if isinstance(self.primary, Exception):
            raise self.primary
        return self.primary


@pytest.fixture
def world() -> Generator[_World]:
    state = _World()
    with (
        patch.object(epics, "task_epic", side_effect=lambda _task: state.found),
        patch.object(proxies, "is_proxy_ref", side_effect=lambda _ref: state.proxied),
        patch.object(proxies, "primary_of", side_effect=state.primary_of),
        patch.object(design_sources, "git", state.git),
        patch.object(trust, "read_issue", state.read_issue),
        patch.object(forge_access, "forge_origin_for", side_effect=lambda _path: state.forge),
        patch.object(forge_access, "configured_forge_origin", side_effect=lambda: state.forge),
        patch.object(forge_epics, "forge_client", state.forge_client),
        patch.object(forge_issues, "get_issue", side_effect=state.get_issue),
        patch.object(forge_issues, "blocks", side_effect=state.blocks),
    ):
        yield state


def test_development_epic_sources_from_tree(world: _World) -> None:
    world.names = [
        "epics/12-x/spec.md",
        "epics/12-x/plan.md",
        "epics/12-x/retrospective.md",
        "epics/archive/12-old/spec.md",
    ]
    resolution = design_sources.resolve(TASK.slug)
    assert resolution.epic == EPIC
    assert resolution.sources == (
        Source("spec", "epics/12-x/spec.md"),
        Source("plan", "epics/12-x/plan.md"),
    )
    assert resolution.tree == "FETCH_HEAD"
    world.git.run.assert_called_once_with(
        "fetch", "--no-tags", "https://github.com/org/.github", "develop"
    )
    world.read_issue.assert_not_called()


def test_rev_reads_the_same_sources_without_a_fetch(world: _World) -> None:
    world.names = ["epics/12-x/spec.md", "epics/12-x/plan.md", "epics/12-x/retrospective.md"]
    resolution = design_sources.resolve(TASK.slug, rev="feature/5598")
    assert resolution.epic == EPIC
    assert resolution.tree == "c0ffee"
    assert resolution.sources == (
        Source("spec", "epics/12-x/spec.md"),
        Source("plan", "epics/12-x/plan.md"),
    )
    world.git.run.assert_not_called()
    world.git.read_output.assert_any_call(
        "rev-parse", "--verify", "--quiet", "feature/5598^{commit}"
    )
    world.git.read_output.assert_any_call("ls-tree", "-r", "-z", "--name-only", "c0ffee", "epics/")


def test_rev_origin_match_ignores_case_and_suffix(world: _World) -> None:
    world.names = ["epics/12-x/spec.md"]
    world.git.remote_url.return_value = "git@github.com:ORG/.github.git"
    resolution = design_sources.resolve(TASK.slug, rev="main")
    assert resolution.tree == "c0ffee"


def test_rev_origin_of_another_repo_is_a_value_error(world: _World) -> None:
    world.names = ["epics/12-x/spec.md"]
    world.git.remote_url.return_value = "https://github.com/other/fork.git"
    with pytest.raises(ValueError, match="other/fork.*org/.github"):
        design_sources.resolve(TASK.slug, rev="main")
    world.git.run.assert_not_called()


def test_rev_origin_not_on_github_is_a_value_error(world: _World) -> None:
    world.git.remote_url.return_value = "/srv/git/org-github.git"
    with pytest.raises(ValueError, match="not a github.com or forge remote.*org/.github"):
        design_sources.resolve(TASK.slug, rev="main")
    world.git.read_output.assert_not_called()


def test_rev_that_does_not_resolve_is_a_value_error(world: _World) -> None:
    world.rev_error = subprocess.CalledProcessError(128, ["git", "rev-parse"])
    with pytest.raises(ValueError, match="'nope' does not resolve to a commit"):
        design_sources.resolve(TASK.slug, rev="nope")
    world.git.run.assert_not_called()


def test_sources_from_tree_not_documents(world: _World) -> None:
    # The epic body is never read: its Documents links cannot choose the sources.
    world.names = ["epics/12-x/plan.md"]
    resolution = design_sources.resolve(TASK.slug)
    assert resolution.sources == (Source("plan", "epics/12-x/plan.md"),)
    world.read_issue.assert_not_called()


def test_hash_ref_uses_the_current_repo(world: _World) -> None:
    world.names = ["epics/12-x/spec.md"]
    with patch("vergil_tooling.lib.github.current_repo", return_value="org/.github") as current:
        design_sources.resolve("#42")
    current.assert_called_once_with()


def test_bad_ref_is_a_value_error(world: _World) -> None:
    with pytest.raises(ValueError, match="not an issue ref"):
        design_sources.resolve("nonsense")


def test_no_directory_exit_3(world: _World) -> None:
    with pytest.raises(design_sources.NoDesignSourceError, match="no design source"):
        design_sources.resolve(TASK.slug)


def test_directory_without_spec_or_plan_exit_3(world: _World) -> None:
    world.names = ["epics/12-x/retrospective.md"]
    with pytest.raises(design_sources.NoDesignSourceError, match="no design source"):
        design_sources.resolve(TASK.slug)


def test_ad_hoc_task_exit_3(world: _World) -> None:
    world.found = epics.TaskEpic(TASK, IssueRef("org", ".github", 5), epics.ADHOC.key, None, "OPEN")
    with pytest.raises(design_sources.NoDesignSourceError, match="ad-hoc task"):
        design_sources.resolve(TASK.slug)
    world.git.run.assert_not_called()


@pytest.mark.parametrize(
    ("kind", "epic", "reason"),
    [
        (epics.NO_PARENT_KIND, None, "has no parent epic"),
        (epics.NOT_EPIC_KIND, None, "has a parent that is not an epic"),
        (epics.ARCHIVE_KIND, IssueRef("org", ".github", 9), "is under an archived epic"),
    ],
)
def test_task_without_a_design_epic_exit_3(
    world: _World, kind: str, epic: IssueRef | None, reason: str
) -> None:
    world.found = epics.TaskEpic(TASK, epic, kind, None, "OPEN")
    with pytest.raises(design_sources.NoDesignSourceError, match=reason):
        design_sources.resolve(TASK.slug)
    world.git.run.assert_not_called()


def test_two_directories_exit_4(world: _World) -> None:
    world.names = ["epics/12-x/spec.md", "epics/12-y/plan.md"]
    with pytest.raises(design_sources.UndeterminedSourcesError, match="2 directories"):
        design_sources.resolve(TASK.slug)


def test_proxy_task_reads_primary_sources(world: _World) -> None:
    world.found = epics.TaskEpic(TASK, PROXY, "proxy", PROXY, "OPEN")
    world.proxied = True
    world.names = ["epics/7-x/spec.md", "epics/7-x/plan.md"]
    resolution = design_sources.resolve(TASK.slug)
    assert resolution.epic == PRIMARY
    assert [s.path for s in resolution.sources] == ["epics/7-x/spec.md", "epics/7-x/plan.md"]
    world.git.run.assert_called_once_with(
        "fetch", "--no-tags", "https://github.com/other/.github", "develop"
    )


@pytest.mark.parametrize(
    "failure",
    [
        proxies.ProxyLinkError("the Primary line is malformed"),
        trust.TrustReadError("issue", "body unreadable"),
        trust.UntrustedContentError(MagicMock(), "the issue body is untrusted"),
    ],
)
def test_proxy_unresolvable_primary_exit_4(world: _World, failure: Exception) -> None:
    world.found = epics.TaskEpic(TASK, PROXY, "proxy", PROXY, "OPEN")
    world.proxied = True
    world.primary = failure
    with pytest.raises(design_sources.UndeterminedSourcesError, match="primary of proxy"):
        design_sources.resolve(TASK.slug)
    world.git.run.assert_not_called()


def test_proxy_primary_without_directory_exit_4(world: _World) -> None:
    world.found = epics.TaskEpic(TASK, PROXY, "proxy", PROXY, "OPEN")
    world.proxied = True
    with pytest.raises(design_sources.UndeterminedSourcesError, match="has no design source"):
        design_sources.resolve(TASK.slug)


def test_proxy_primary_with_only_a_retrospective_exit_4(world: _World) -> None:
    world.found = epics.TaskEpic(TASK, PROXY, "proxy", PROXY, "OPEN")
    world.proxied = True
    world.names = ["epics/7-x/retrospective.md"]
    with pytest.raises(design_sources.UndeterminedSourcesError, match="has no design source"):
        design_sources.resolve(TASK.slug)


def test_proxy_primary_with_two_directories_exit_4(world: _World) -> None:
    world.found = epics.TaskEpic(TASK, PROXY, "proxy", PROXY, "OPEN")
    world.proxied = True
    world.names = ["epics/7-x/spec.md", "epics/7-y/spec.md"]
    with pytest.raises(design_sources.UndeterminedSourcesError, match="2 directories"):
        design_sources.resolve(TASK.slug)


def test_chain_drift_while_resolving_the_epic_exit_4(world: _World) -> None:
    drift = epic_chain.ChainDriftError(TASK, "label", "the continuation lost its epic label")
    with (
        patch.object(epics, "task_epic", side_effect=drift),
        pytest.raises(design_sources.UndeterminedSourcesError, match="chain drift") as exc,
    ):
        design_sources.resolve(TASK.slug)
    assert exc.value.__cause__ is drift
    world.git.run.assert_not_called()


def test_fetch_failure_propagates(world: _World) -> None:
    world.git.run.side_effect = subprocess.CalledProcessError(128, ["git"])
    with pytest.raises(subprocess.CalledProcessError):
        design_sources.resolve(TASK.slug)


def test_github_path_never_reads_the_forge(world: _World) -> None:
    world.names = ["epics/12-x/spec.md"]
    design_sources.resolve(TASK.slug)
    world.forge_client.assert_not_called()
    world.git.run.assert_called_once_with(
        "fetch", "--no-tags", "https://github.com/org/.github", "develop"
    )


# --- resolution on the forge --------------------------------------------------


def _forge_task(world: _World, *dependents: tuple[IssueRef, frozenset[str]]) -> None:
    """Put TASK on the forge, with *dependents* (ref and labels) depending on it."""
    world.forge = FORGE
    world.git.remote_url.return_value = FORGE_HOME
    world.issues[TASK] = _issue(TASK)
    world.blockers[TASK] = [ref for ref, _ in dependents]
    for ref, labels in dependents:
        world.issues[ref] = _issue(ref, labels)


def test_forge_home_sources_fetched_from_the_forge(world: _World) -> None:
    _forge_task(world, (EPIC, frozenset({"epic"})))
    world.names = ["epics/12-x/spec.md", "epics/12-x/plan.md", "epics/archive/12-old/spec.md"]
    with patch.object(design_sources.github, "target_org") as target_org:
        resolution = design_sources.resolve(TASK.slug)
    assert resolution.epic == EPIC
    assert resolution.sources == (
        Source("spec", "epics/12-x/spec.md"),
        Source("plan", "epics/12-x/plan.md"),
    )
    assert resolution.tree == "FETCH_HEAD"
    world.forge_client.assert_called_once_with()
    world.git.run.assert_called_once_with(
        "fetch", "--no-tags", "http://forge.home.arpa:3300/org/.github", "develop"
    )
    target_org.assert_not_called()
    world.read_issue.assert_not_called()


def test_forge_rev_accepts_a_forge_origin_of_the_home(world: _World) -> None:
    _forge_task(world, (EPIC, frozenset({"epic"})))
    world.names = ["epics/12-x/spec.md", "epics/12-x/plan.md"]
    resolution = design_sources.resolve(TASK.slug, rev="feature/5934")
    assert resolution.epic == EPIC
    assert resolution.tree == "c0ffee"
    assert [s.path for s in resolution.sources] == ["epics/12-x/spec.md", "epics/12-x/plan.md"]
    world.git.run.assert_not_called()


def test_forge_rev_origin_of_another_repo_is_a_value_error(world: _World) -> None:
    _forge_task(world, (EPIC, frozenset({"epic"})))
    world.git.remote_url.return_value = f"{FORGE}other/fork.git"
    world.names = ["epics/12-x/spec.md"]
    with pytest.raises(ValueError, match="other/fork.*org/.github"):
        design_sources.resolve(TASK.slug, rev="main")
    world.git.run.assert_not_called()


def test_forge_rev_origin_naming_no_repo_is_a_value_error(world: _World) -> None:
    _forge_task(world, (EPIC, frozenset({"epic"})))
    world.git.remote_url.return_value = f"{FORGE}org/.github/extra"
    with pytest.raises(ValueError, match="not a github.com or forge remote"):
        design_sources.resolve(TASK.slug, rev="main")


def test_forge_hash_ref_uses_the_origin_repo(world: _World) -> None:
    _forge_task(world, (EPIC, frozenset({"epic"})))
    world.git.remote_url.return_value = f"{FORGE}org/repo"
    world.names = ["epics/12-x/spec.md"]
    with patch("vergil_tooling.lib.github.current_repo") as current:
        resolution = design_sources.resolve("#42")
    current.assert_not_called()
    assert resolution.epic == EPIC


def test_forge_hash_ref_with_no_origin_repo_is_a_value_error(world: _World) -> None:
    _forge_task(world, (EPIC, frozenset({"epic"})))
    world.git.remote_url.return_value = f"{FORGE}org/repo/extra"
    with pytest.raises(ValueError, match="names no repo"):
        design_sources.resolve("#42")
    world.forge_client.assert_not_called()


def test_forge_task_without_an_epic_dependent_exit_3(world: _World) -> None:
    _forge_task(world)
    with pytest.raises(design_sources.NoDesignSourceError, match="has no parent epic"):
        design_sources.resolve(TASK.slug)
    world.git.run.assert_not_called()


def test_forge_ordering_dependents_are_ignored(world: _World) -> None:
    blocked = IssueRef("org", "repo", 50)
    _forge_task(world, (blocked, frozenset()), (EPIC, frozenset({"epic"})))
    world.names = ["epics/12-x/spec.md"]
    resolution = design_sources.resolve(TASK.slug)
    assert resolution.epic == EPIC


def test_forge_two_epic_dependents_raise_forge_epic_error(world: _World) -> None:
    other = IssueRef("org", ".github", 13)
    _forge_task(world, (EPIC, frozenset({"epic"})), (other, frozenset({"epic"})))
    with pytest.raises(forge_epics.ForgeEpicError, match="more than one epic") as exc:
        design_sources.resolve(TASK.slug)
    assert "org/.github#12" in str(exc.value)
    assert "org/.github#13" in str(exc.value)
    world.git.run.assert_not_called()


def test_forge_read_failure_raises_forge_epic_error(world: _World) -> None:
    _forge_task(world, (EPIC, frozenset({"epic"})))
    world.read_error = ForgejoError(500, "GET", "/api/v1/repos/org/repo/issues/42", "boom")
    with pytest.raises(forge_epics.ForgeEpicError, match="the forge read of org/repo#42 failed"):
        design_sources.resolve(TASK.slug)
    world.git.run.assert_not_called()


def test_forge_archive_exit_3(world: _World) -> None:
    _forge_task(world, (IssueRef("org", ".github", 9), frozenset({"archive"})))
    with pytest.raises(design_sources.NoDesignSourceError, match="is under an archived epic"):
        design_sources.resolve(TASK.slug)
    world.git.run.assert_not_called()


def test_forge_ad_hoc_exit_3(world: _World) -> None:
    _forge_task(world, (IssueRef("org", ".github", 5), frozenset({"epic", "ad-hoc"})))
    with pytest.raises(design_sources.NoDesignSourceError, match="ad-hoc task"):
        design_sources.resolve(TASK.slug)
    world.git.run.assert_not_called()


@pytest.mark.parametrize("kind_label", ["proxy", "continuation"])
def test_forge_proxy_or_continuation_epic_raises_forge_epic_error(
    world: _World, kind_label: str
) -> None:
    _forge_task(world, (IssueRef("org", ".github", 9), frozenset({"epic", kind_label})))
    with pytest.raises(forge_epics.ForgeEpicError, match="no continuation or proxy epics"):
        design_sources.resolve(TASK.slug)
    world.git.run.assert_not_called()


def test_forge_task_epic_reads_the_task_state(world: _World) -> None:
    world.issues[TASK] = _issue(TASK, state="closed")
    world.blockers[TASK] = []
    assert forge_epics.task_epic(TASK) == epics.TaskEpic(
        TASK, None, epics.NO_PARENT_KIND, None, "CLOSED"
    )


def test_forge_task_epic_development_epic(world: _World) -> None:
    world.issues[TASK] = _issue(TASK, state="open")
    world.issues[EPIC] = _issue(EPIC, frozenset({"epic"}))
    world.blockers[TASK] = [EPIC]
    assert forge_epics.task_epic(TASK) == epics.TaskEpic(
        TASK, EPIC, epics.DEVELOPMENT_KIND, EPIC, "OPEN"
    )


# --- the sources as written ---------------------------------------------------


def _resolution(*sources: Source, tree: str = "FETCH_HEAD") -> design_sources.Resolution:
    return design_sources.Resolution(EPIC, sources, tree)


def test_read_sources_writes_spec_as_is(world: _World) -> None:
    spec = b"# Spec\r\n\r\ntext with trailing space  \n\n"
    world.blobs = {"epics/12-x/spec.md": spec}
    [(source, data)] = design_sources.read_sources(
        _resolution(Source("spec", "epics/12-x/spec.md"))
    )
    assert source.kind == "spec"
    assert data == spec


def test_plan_written_without_evolution(world: _World) -> None:
    plan = f"# Plan\n\n## Task 1\n\nstep\n\n{EVO}\n\n- learned a thing\n\n## Notes\n\nkeep\n"
    world.blobs = {"epics/12-x/plan.md": plan.encode("utf-8")}
    [(source, data)] = design_sources.read_sources(
        _resolution(Source("plan", "epics/12-x/plan.md"))
    )
    assert source.kind == "plan"
    assert data == b"# Plan\n\n## Task 1\n\nstep\n\n## Notes\n\nkeep\n"


def test_read_sources_two_evolution_headings_exit_4(world: _World) -> None:
    plan = f"# Plan\n\n{EVO}\n\na\n\n{EVO}\n\nb\n"
    world.blobs = {"epics/12-x/plan.md": plan.encode("utf-8")}
    with pytest.raises(design_sources.UndeterminedSourcesError, match="occurs 2 times") as exc:
        design_sources.read_sources(_resolution(Source("plan", "epics/12-x/plan.md")))
    assert "epics/12-x/plan.md has an ambiguous plan" in str(exc.value)
    assert isinstance(exc.value.__cause__, design_sources.EvolutionLogError)


def test_read_sources_non_utf8_plan_is_a_value_error(world: _World) -> None:
    world.blobs = {"epics/12-x/plan.md": b"\xff\xfe bad"}
    with pytest.raises(ValueError):
        design_sources.read_sources(_resolution(Source("plan", "epics/12-x/plan.md")))


def test_read_sources_reads_the_fetched_head(world: _World) -> None:
    world.blobs = {"epics/12-x/spec.md": b"s"}
    design_sources.read_sources(_resolution(Source("spec", "epics/12-x/spec.md")))
    world.git.read_output.assert_called_with(
        "rev-parse", "--verify", "FETCH_HEAD:epics/12-x/spec.md"
    )


def test_read_sources_reads_the_resolved_rev(world: _World) -> None:
    plan = f"# Plan\n\n{EVO}\n\nlog\n"
    world.blobs = {"epics/12-x/plan.md": plan.encode("utf-8")}
    [(source, data)] = design_sources.read_sources(
        _resolution(Source("plan", "epics/12-x/plan.md"), tree="c0ffee")
    )
    world.git.read_output.assert_called_with("rev-parse", "--verify", "c0ffee:epics/12-x/plan.md")
    assert source.kind == "plan"
    assert data == b"# Plan\n\n"
