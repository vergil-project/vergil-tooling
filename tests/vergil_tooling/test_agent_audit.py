"""Tests for the daily agent audit (``lib.agent_audit``, ``vrg-agent-audit``; .github#1384 Task 12).

Each test builds a real ``origin`` (a bare repository) with ``develop`` and
``main`` histories and the merged PRs' ``refs/pull/<n>/head``, and a clone of
it to audit. GitHub's answers come from :class:`FakeGitHub`, which holds the
marker refs and answers the REST reads in the projected shapes the audit's
``--jq`` filters give. The gate evaluator and the provenance check are
stubbed: their own tests cover them.
"""

from __future__ import annotations

import subprocess
from collections.abc import Iterator, MutableMapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock, patch

import pytest

from vergil_tooling.bin import vrg_agent_audit
from vergil_tooling.lib import (
    agent_audit,
    agent_gates,
    design_approval,
    epics,
    git,
    github,
    pr_path,
    pr_provenance,
    trust,
)
from vergil_tooling.lib.agent_gates import GateResult
from vergil_tooling.lib.design_approval import ApprovedChange
from vergil_tooling.lib.pr_path import PRPathError
from vergil_tooling.lib.release_lock import refs as lock_refs
from vergil_tooling.lib.release_lock import stale as lock_stale
from vergil_tooling.lib.release_lock import status as lock_status
from vergil_tooling.lib.release_lock.model import LockRecord, RefReadError, rearm_command
from vergil_tooling.lib.release_lock.refs import LockState
from vergil_tooling.lib.release_lock.stale import IssueReadError, Staleness
from vergil_tooling.lib.release_lock.status import StatusError
from vergil_tooling.lib.repo_owner import clones as owner_clones
from vergil_tooling.lib.repo_owner import refs as owner_refs
from vergil_tooling.lib.repo_owner import stale as owner_stale
from vergil_tooling.lib.repo_owner import status as owner_status
from vergil_tooling.lib.repo_owner.model import OwnerReadError, OwnerRecord, RunIdentity
from vergil_tooling.lib.repo_owner.refs import OwnerState
from vergil_tooling.lib.rulings import RulingError
from vergil_tooling.lib.trusted_authors import (
    OrgConfig,
    TrustedAuthors,
    TrustedAuthorsNotConfiguredError,
)

if TYPE_CHECKING:
    from pathlib import Path

REPO = "o/r"
AUTHORS = TrustedAuthors(
    human=("human",),
    agents=("human-vergil-user",),
    orgs={"o": OrgConfig(automation_app="o-automation")},
)
HUMAN = {"login": "human", "type": "User"}
AGENT = {"login": "human-vergil-user[bot]", "type": "Bot"}
AUTOMATION = {"login": "o-automation[bot]", "type": "Bot"}
OUTSIDER = {"login": "drive-by", "type": "User"}
WORKFLOW = ".github/workflows/ci.yml"
# The REST head of a fork PR, as the audit projects it for ``trust.is_same_repo``.
_FORK: dict[str, object] = {
    "isCrossRepository": True,
    "headRepositoryOwner": {"login": "forker"},
    "headRepository": {"name": "r"},
}


# --- git ----------------------------------------------------------------------------


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-c", "commit.gpgsign=false", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


class Origin:
    """A bare ``origin`` and a scratch clone that writes its history."""

    def __init__(self, root: Path) -> None:
        self.bare = root / "origin.git"
        _git(root, "init", "-q", "--bare", "-b", "develop", str(self.bare))
        self.work = root / "work"
        _git(root, "clone", "-q", str(self.bare), str(self.work))
        _git(self.work, "checkout", "-q", "-b", "develop")
        self.commit({"a.txt": "one\n", WORKFLOW: "on: push\n"}, "base")
        _git(self.work, "push", "-q", "origin", "develop", "develop:main")

    def commit(self, files: dict[str, str], message: str) -> str:
        for name, text in files.items():
            path = self.work / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        _git(self.work, "add", "-A")
        _git(self.work, "commit", "-q", "-m", message)
        return _git(self.work, "rev-parse", "HEAD")

    def tip(self, branch: str) -> str:
        return _git(self.bare, "rev-parse", branch)

    def has(self, branch: str) -> bool:
        return bool(_git(self.bare, "for-each-ref", "--format=%(refname)", f"refs/heads/{branch}"))

    def delete(self, branch: str) -> None:
        """Delete *branch* from ``origin``, as a repo that never had it."""
        _git(self.bare, "update-ref", "-d", f"refs/heads/{branch}")

    def squash(self, number: int, files: dict[str, str], *, onto: str = "develop") -> str:
        """Open PR *number* off *onto* with one commit, then squash-merge it: the merge commit."""
        _git(self.work, "checkout", "-q", "-B", f"pr{number}", f"origin/{onto}")
        self.commit(files, f"pr {number}")
        _git(self.work, "push", "-q", "-f", "origin", f"HEAD:refs/pull/{number}/head")
        _git(self.work, "checkout", "-q", "-B", onto, f"origin/{onto}")
        _git(self.work, "merge", "-q", "--squash", f"pr{number}")
        _git(self.work, "commit", "-q", "-m", f"squash {number}")
        _git(self.work, "push", "-q", "origin", onto)
        _git(self.work, "fetch", "-q", "origin")
        return _git(self.work, "rev-parse", "HEAD")

    def pull_head(self, number: int) -> str:
        return _git(self.bare, "rev-parse", f"refs/pull/{number}/head")


@pytest.fixture
def origin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Origin:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for var in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{var}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{var}_EMAIL", "test@example.com")
    for var in ("GH_TOKEN", "GITHUB_TOKEN", "VRG_APP_ID", "VRG_PRIVATE_KEY_PATH"):
        monkeypatch.delenv(var, raising=False)
    return Origin(tmp_path)


@pytest.fixture
def clone(tmp_path: Path, origin: Origin) -> Path:
    path = tmp_path / "clone"
    _git(tmp_path, "clone", "-q", str(origin.bare), str(path))
    return path


# --- GitHub -------------------------------------------------------------------------


@dataclass
class PR:
    number: int
    merge_commit: str
    commits: tuple[str, ...]
    author: dict[str, str] | None
    merged_by: dict[str, str] | None
    base: str = "develop"
    events: list[dict[str, Any]] = field(default_factory=list)
    body: str | None = "Summary.\n\n- Ref #7\n"
    pull: dict[str, object] = field(default_factory=dict)
    # The repository activity of the PR's head branch: by default its
    # author created it before opening the PR.
    activity: list[dict[str, Any]] | None = None

    @property
    def head_ref(self) -> str:
        return f"feature/{self.number}-change"

    def activity_rows(self) -> list[dict[str, Any]]:
        if self.activity is not None:
            return self.activity
        return [_activity("branch_creation", self.author, _BEFORE_OPEN, self.head_ref)]


_BEFORE_OPEN = "2026-11-22T08:00:00Z"
_OPENED_AT = "2026-11-22T09:00:00Z"
_WHILE_OPEN = "2026-11-22T09:30:00Z"
_MERGED_AT = "2026-11-22T10:00:00Z"
_AFTER_MERGE = "2026-11-22T11:00:00Z"


def _activity(
    kind: str, actor: dict[str, str] | None, at: str, branch: str, **extra: object
) -> dict[str, Any]:
    """One repository activity entry, as the audit's ``--jq`` projects it."""
    return {
        "activity_type": kind,
        "timestamp": at,
        "ref": f"refs/heads/{branch}",
        "actor": actor,
        "has_actor": True,
        **extra,
    }


class Markers(MutableMapping[str, str]):
    """The marker branches, kept as real branches of ``origin``, by name."""

    def __init__(self, origin: Origin) -> None:
        self.bare = origin.bare

    def _names(self) -> list[str]:
        out = _git(self.bare, "for-each-ref", "--format=%(refname)", "refs/heads/vergil/")
        return [line.removeprefix("refs/heads/") for line in out.splitlines()]

    def __getitem__(self, name: str) -> str:
        if name not in self._names():
            raise KeyError(name)
        return _git(self.bare, "rev-parse", f"refs/heads/{name}")

    def __setitem__(self, name: str, sha: str) -> None:
        _git(self.bare, "update-ref", f"refs/heads/{name}", sha)

    def __delitem__(self, name: str) -> None:
        _git(self.bare, "update-ref", "-d", f"refs/heads/{name}")

    def __iter__(self) -> Iterator[str]:
        return iter(self._names())

    def __len__(self) -> int:
        return len(self._names())


class FakeGitHub:
    """The marker refs and the REST reads of one repository."""

    def __init__(self, origin: Origin) -> None:
        self.origin = origin
        self.refs = Markers(origin)
        self.prs: dict[int, PR] = {}
        self.writes: list[tuple[str, str, dict[str, object]]] = []
        self.fail_on: set[str] = set()
        self.activity_reads: list[str] = []

    # the refs
    def read_ref(self, repo: str, branch: str) -> str | None:
        assert repo == REPO
        if branch in ("develop", "main"):
            return self.origin.tip(branch) if self.origin.has(branch) else None
        return self.refs.get(branch)

    def write_json(self, method: str, endpoint: str, body: dict[str, object]) -> None:
        self.writes.append((method, endpoint, body))
        if method == "POST":
            assert endpoint == f"repos/{REPO}/git/refs"
            name = str(body["ref"]).removeprefix("refs/heads/")
            if name in self.refs:
                raise subprocess.CalledProcessError(1, ("gh",), "", "Reference already exists")
            self.refs[name] = str(body["sha"])
            return
        assert method == "PATCH"
        assert body["force"] is False
        name = endpoint.removeprefix(f"repos/{REPO}/git/refs/heads/")
        self.refs[name] = str(body["sha"])

    # the reads
    def add(self, pr: PR, *, merger: dict[str, str] | None = None) -> PR:
        if merger is not None:
            pr.events.append({"event": "merged", "actor": merger, "has_actor": True})
        # A PR made by hand has no head branch of its own: its head is its merge
        # commit, so the audit can fetch ``refs/pull/<n>/head`` as it does for any PR.
        head = f"refs/pull/{pr.number}/head"
        if not _git(self.origin.bare, "for-each-ref", "--format=%(refname)", head):
            _git(self.origin.bare, "update-ref", head, pr.merge_commit)
        self.prs[pr.number] = pr
        return pr

    def _check(self, endpoint: str) -> None:
        if any(part in endpoint for part in self.fail_on):
            raise subprocess.CalledProcessError(1, ("gh", "api", endpoint), "", "HTTP 502")

    def read_json_paginated(
        self, endpoint: str, key: str | None = None, *, jq: str | None = None
    ) -> list[object]:
        self._check(endpoint)
        assert jq is not None
        activity = f"repos/{REPO}/activity?ref=refs/heads/"
        if endpoint.startswith(activity):
            branch = endpoint.removeprefix(activity)
            self.activity_reads.append(branch)
            return [
                row
                for pr in self.prs.values()
                if pr.head_ref == branch
                for row in pr.activity_rows()
            ]
        parts = endpoint.removeprefix(f"repos/{REPO}/").split("/")
        if parts[0] == "commits":
            sha = parts[1]
            return [
                {
                    "number": pr.number,
                    "merged_at": "2026-11-22T10:00:00Z",
                    "merge_commit_sha": pr.merge_commit,
                    "base": pr.base,
                }
                for pr in self.prs.values()
                if sha in pr.commits
            ]
        if parts[0] == "issues" and parts[2] == "timeline":
            return list(self.prs[int(parts[1])].events)
        raise AssertionError(endpoint)

    def read_json(self, *args: str) -> dict[str, object]:
        assert args[0] == "api"
        self._check(args[1])
        number = int(args[1].rsplit("/", 1)[1])
        pr = self.prs[number]
        return {
            "number": number,
            "html_url": f"https://github.com/{REPO}/pull/{number}",
            "merged": True,
            "merge_commit_sha": pr.merge_commit,
            "created_at": _OPENED_AT,
            "merged_at": _MERGED_AT,
            "head_ref": pr.head_ref,
            "user": pr.author,
            "merged_by": pr.merged_by,
            # A same-repo PR unless the test says otherwise: the projection
            # of the REST head that ``trust.is_same_repo`` reads.
            "isCrossRepository": False,
            "headRepositoryOwner": {"login": REPO.split("/")[0]},
            "headRepository": {"name": REPO.split("/")[1]},
            **pr.pull,
        }

    def read_issue(self, repo: str, number: int, **_: object) -> trust.IssueContent:
        self._check(f"body/{number}")
        body = self.prs[number].body
        return trust.IssueContent(
            body=body,
            body_role=None if body is None else trust.Role.HUMAN,
            author_role=trust.Role.HUMAN,
            comments=(),
            skipped=(),
            created_at="2026-11-01T09:30:00Z",
        )


@dataclass
class Gates:
    calls: list[dict[str, Any]] = field(default_factory=list)
    result: GateResult = GateResult(ok=True, reasons=())

    def __call__(self, repo: Path, **kwargs: Any) -> GateResult:
        self.calls.append(kwargs)
        return self.result


@pytest.fixture
def gh(origin: Origin, monkeypatch: pytest.MonkeyPatch) -> FakeGitHub:
    fake = FakeGitHub(origin)
    monkeypatch.setattr(agent_audit, "_read_ref", fake.read_ref)
    monkeypatch.setattr(github, "write_json", fake.write_json)
    monkeypatch.setattr(github, "read_json_paginated", fake.read_json_paginated)
    monkeypatch.setattr(github, "read_json", fake.read_json)
    monkeypatch.setattr(trust, "read_issue", fake.read_issue)
    monkeypatch.setattr(pr_provenance, "check_pr", lambda pr: pr_provenance.ProvenanceResult())
    return fake


@pytest.fixture
def gates(monkeypatch: pytest.MonkeyPatch) -> Gates:
    fake = Gates()
    monkeypatch.setattr(agent_gates, "evaluate", fake)
    return fake


_NOW = datetime(2026, 11, 27, 12, 0, 0, tzinfo=UTC)
_LOCK_SHA = "c" * 40
_LIVE = Staleness(
    stale=False, live=True, reason="running with a fresh heartbeat", tracking_issue=""
)


def _lock_record(**changes: str) -> LockRecord:
    fields = {
        "holder_identity": "human",
        "holder_host": "mac.local",
        "version": "2.1.400",
        "worktree": "/w/.worktrees/release-2.1.400",
        "tracking_issue": f"{REPO}#5300",
        "stage": "cut",
        "health": "running",
        "broken_stage": "",
        "started_at": "2026-11-27T11:00:00Z",
        "heartbeat_at": "2026-11-27T11:59:00Z",
        "token": "a1b2c3",
    }
    fields.update(changes)
    return LockRecord(**fields)


def _open_pr(
    number: int, *, draft: bool = False, armed: bool = False, refusal: str | None = None
) -> dict[str, object]:
    """One open PR into ``develop``, as ``status.develop_prs`` gives it, and the path's verdict."""
    return {
        "number": number,
        "url": f"https://github.com/{REPO}/pull/{number}",
        "isDraft": draft,
        "autoMergeRequest": {"enabledAt": "2026-11-27T10:00:00Z"} if armed else None,
        "refusal": refusal,
    }


@dataclass
class FakeLock:
    """The release lock's state and the open ``develop`` PRs the backstop reads."""

    state: LockState | Exception = field(
        default_factory=lambda: LockState(sha=None, record=None, error="")
    )
    staleness: Staleness | Exception = _LIVE
    prs: list[dict[str, object]] | Exception = field(default_factory=list)
    accept_errors: dict[int, Exception] = field(default_factory=dict)
    accepted: list[str] = field(default_factory=list)
    #: What the lock's later reads give, in turn, in place of ``state``.
    later: list[LockState | Exception] = field(default_factory=list)
    reads: int = 0

    def hold(self, **changes: str) -> None:
        self.state = LockState(sha=_LOCK_SHA, record=_lock_record(**changes), error="")

    def read_lock(self, repo: str) -> LockState:
        assert repo == REPO
        self.reads += 1
        state = self.later.pop(0) if self.reads > 1 and self.later else self.state
        if isinstance(state, Exception):
            raise state
        return state

    def judge(self, repo: str, state: LockState, *, now: datetime) -> Staleness:
        assert repo == REPO
        assert state.record is not None
        if isinstance(self.staleness, Exception):
            raise self.staleness
        return self.staleness

    def develop_prs(self, repo: str) -> list[dict[str, object]]:
        assert repo == REPO
        if isinstance(self.prs, Exception):
            raise self.prs
        return [{k: v for k, v in pr.items() if k != "refusal"} for pr in self.prs]

    def accepts(self, url: str) -> str | None:
        self.accepted.append(url)
        number = int(url.rsplit("/", 1)[1])
        if number in self.accept_errors:
            raise self.accept_errors[number]
        assert isinstance(self.prs, list)
        found = next(pr for pr in self.prs if pr["number"] == number)
        refusal = found["refusal"]
        return None if refusal is None else str(refusal)


@pytest.fixture
def lock(monkeypatch: pytest.MonkeyPatch) -> FakeLock:
    fake = FakeLock()
    monkeypatch.setattr(lock_refs, "read_lock", fake.read_lock)
    monkeypatch.setattr(lock_stale, "judge", fake.judge)
    monkeypatch.setattr(lock_status, "develop_prs", fake.develop_prs)
    monkeypatch.setattr(pr_path, "accepts", fake.accepts)
    return fake


_OWNER_SHA = "d" * 40


def _owner_record() -> OwnerRecord:
    return OwnerRecord(
        epic=f"{REPO}#1818",
        task=f"{REPO}#5361",
        group=(REPO,),
        run=RunIdentity(identity="human", host="mac.local", run_dir="/run", token="t"),
        taken_at="2026-11-27T11:00:00Z",
    )


@dataclass
class FakeOwner:
    """The repo's own ownership as the audit reads it: the ref, and the staleness judged."""

    state: OwnerState | Exception = field(
        default_factory=lambda: OwnerState(sha=None, record=None, error="")
    )
    staleness: owner_stale.Staleness | Exception = owner_stale.Staleness(
        stale=False, reason="task and epic open"
    )

    def hold(self) -> None:
        self.state = OwnerState(sha=_OWNER_SHA, record=_owner_record(), error="")

    def read_owner(self, repo: str) -> OwnerState:
        assert repo == REPO
        if isinstance(self.state, Exception):
            raise self.state
        return self.state

    def judge(self, state: OwnerState) -> owner_stale.Staleness:
        assert state.record is not None
        if isinstance(self.staleness, Exception):
            raise self.staleness
        return self.staleness


@pytest.fixture(autouse=True)
def owner(monkeypatch: pytest.MonkeyPatch) -> FakeOwner:
    """Every test here reads the ownership through this fake, absent unless a test holds it."""
    fake = FakeOwner()
    monkeypatch.setattr(owner_refs, "read_owner", fake.read_owner)
    monkeypatch.setattr(owner_stale, "judge", fake.judge)
    return fake


def _backstop_kinds(result: agent_audit.Backstop) -> list[tuple[str, str]]:
    return [(f.kind, f.subject) for f in result.findings]


def _mark(gh: FakeGitHub, origin: Origin) -> None:
    for branch in ("develop", "main"):
        gh.refs[agent_audit.marker_branch(branch)] = origin.tip(branch)


def _kinds(results: list[agent_audit.BranchAudit]) -> list[str]:
    return [finding.kind for result in results for finding in result.findings]


def _squash_pr(
    gh: FakeGitHub,
    origin: Origin,
    number: int,
    files: dict[str, str],
    *,
    author: dict[str, str] | None = AGENT,
    merger: dict[str, str] | None = AGENT,
    base: str = "develop",
) -> PR:
    merge = origin.squash(number, files, onto=base)
    return gh.add(
        PR(number, merge, (merge,), author=author, merged_by=merger, base=base), merger=merger
    )


# --- the markers -------------------------------------------------------------------


def test_init_sets_marker_and_audits_nothing(origin: Origin, gh: FakeGitHub, gates: Gates) -> None:
    done = agent_audit.init_markers(REPO)
    assert [(d.marker, d.sha, d.created) for d in done] == [
        ("vergil/agent-audit/develop", origin.tip("develop"), True),
        ("vergil/agent-audit/main", origin.tip("main"), True),
    ]
    assert gh.refs == {
        "vergil/agent-audit/develop": origin.tip("develop"),
        "vergil/agent-audit/main": origin.tip("main"),
    }
    assert gates.calls == []
    assert agent_audit.MARKER_BRANCHES == (
        "vergil/agent-audit/develop",
        "vergil/agent-audit/main",
    )


def test_init_leaves_an_existing_marker_untouched(origin: Origin, gh: FakeGitHub) -> None:
    old = origin.tip("develop")
    _squash_pr(gh, origin, 11, {"b.txt": "b\n"})
    gh.refs["vergil/agent-audit/develop"] = old
    done = agent_audit.init_markers(REPO)
    assert (done[0].marker, done[0].sha, done[0].created) == (
        "vergil/agent-audit/develop",
        old,
        False,
    )
    assert gh.refs["vergil/agent-audit/develop"] == old
    assert [w[0] for w in gh.writes] == ["POST"]


def test_missing_marker_is_a_finding(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates
) -> None:
    gh.refs["vergil/agent-audit/main"] = origin.tip("main")
    _squash_pr(gh, origin, 11, {"b.txt": "b\n"})
    results = agent_audit.audit(clone, REPO, AUTHORS)
    develop = results[0]
    assert [(f.kind, f.repo, f.branch) for f in develop.findings] == [
        ("missing-marker", REPO, "develop")
    ]
    assert develop.audited_to is None
    assert "vergil/agent-audit/develop" not in gh.refs
    assert not [w for w in gh.writes if w[0] == "POST"]
    assert gates.calls == []


def test_marker_off_the_branch_history_is_a_finding(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates
) -> None:
    _mark(gh, origin)
    stray = origin.commit({"z.txt": "z\n"}, "never pushed to develop")
    _git(origin.work, "push", "-q", "origin", "HEAD:refs/heads/elsewhere")
    gh.refs["vergil/agent-audit/develop"] = stray
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert _kinds(results) == ["marker-not-ancestor"]
    assert gh.refs["vergil/agent-audit/develop"] == stray


# --- an audited branch the repo does not have (.github#1384, ruling N0.18) ------------
#
# The four rows of vergil-tooling#5131, for --init and the audit: the branch
# present with no marker and with one are the tests above; these are the
# branch absent with no marker (skipped, and said so) and with one (refused or
# a finding: deleting a branch never escapes the audit), and no develop at all.


def test_init_skips_an_absent_branch_with_no_marker(origin: Origin, gh: FakeGitHub) -> None:
    origin.delete("main")
    done = agent_audit.init_markers(REPO)
    assert [(d.branch, d.marker, d.sha, d.created, d.skipped) for d in done] == [
        ("develop", "vergil/agent-audit/develop", origin.tip("develop"), True, False),
        ("main", "vergil/agent-audit/main", None, False, True),
    ]
    assert gh.refs == {"vergil/agent-audit/develop": origin.tip("develop")}
    assert agent_audit.not_audited(REPO, "main") == "o/r: no main branch; not audited"


def test_init_refuses_an_absent_branch_whose_marker_is_set(origin: Origin, gh: FakeGitHub) -> None:
    gh.refs["vergil/agent-audit/main"] = origin.tip("main")
    origin.delete("main")
    with pytest.raises(agent_audit.AuditError, match=r"o/r has no main branch, but its marker"):
        agent_audit.init_markers(REPO)
    assert gh.writes == []  # refused before any marker is created


@pytest.mark.parametrize("marked", [False, True], ids=["no-marker", "marker"])
def test_init_refuses_a_repo_with_no_develop(origin: Origin, gh: FakeGitHub, marked: bool) -> None:
    if marked:
        gh.refs["vergil/agent-audit/develop"] = origin.tip("develop")
    origin.delete("develop")
    with pytest.raises(agent_audit.AuditError, match=r"o/r has no develop branch"):
        agent_audit.init_markers(REPO)
    assert gh.writes == []


def test_audit_skips_an_absent_branch_with_no_marker(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates
) -> None:
    gh.refs["vergil/agent-audit/develop"] = origin.tip("develop")
    origin.delete("main")
    merged = _squash_pr(gh, origin, 11, {"b.txt": "b\n"})
    develop, main = agent_audit.audit(clone, REPO, AUTHORS)
    assert (develop.skipped, develop.findings, develop.audited_to) == (
        False,
        [],
        merged.merge_commit,
    )
    assert (main.branch, main.skipped, main.findings, main.audited_to) == ("main", True, [], None)
    assert "vergil/agent-audit/main" not in gh.refs
    assert [w[1] for w in gh.writes] == [f"repos/{REPO}/git/refs/heads/vergil/agent-audit/develop"]


def test_audit_reports_an_absent_branch_whose_marker_is_set(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates
) -> None:
    _mark(gh, origin)
    held = origin.tip("main")
    origin.delete("main")
    main = agent_audit.audit(clone, REPO, AUTHORS)[1]
    assert not main.skipped
    assert [(f.kind, f.branch, f.subject) for f in main.findings] == [
        ("missing-branch", "main", "main")
    ]
    assert held[:12] in main.findings[0].detail
    assert main.audited_to is None
    assert gh.refs["vergil/agent-audit/main"] == held


@pytest.mark.parametrize("marked", [False, True], ids=["no-marker", "marker"])
def test_audit_reports_a_repo_with_no_develop(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates, marked: bool
) -> None:
    _mark(gh, origin)
    if not marked:
        del gh.refs["vergil/agent-audit/develop"]
    origin.delete("develop")
    develop, main = agent_audit.audit(clone, REPO, AUTHORS)
    assert not develop.skipped
    assert [(f.kind, f.branch) for f in develop.findings] == [("missing-branch", "develop")]
    assert "every repo has one" in develop.findings[0].detail
    assert main.findings == []


def test_cli_init_reports_a_skipped_branch(
    origin: Origin, cli: Path, gh: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    origin.delete("main")
    assert vrg_agent_audit.main(["--repo", REPO, "--init"]) == 0
    out = capsys.readouterr().out
    assert "o/r: vergil/agent-audit/develop created at" in out
    assert "o/r: no main branch; not audited\n" in out
    assert set(gh.refs) == {"vergil/agent-audit/develop"}


def test_cli_init_refuses_an_absent_branch_whose_marker_is_set(
    origin: Origin, cli: Path, gh: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    gh.refs["vergil/agent-audit/main"] = origin.tip("main")
    origin.delete("main")
    assert vrg_agent_audit.main(["--repo", REPO, "--init"]) == 1
    assert "o/r has no main branch, but its marker" in capsys.readouterr().err


@pytest.mark.parametrize("argv", [["--init"], []], ids=["init", "audit"])
def test_cli_refuses_in_a_forge_clone_before_any_github_call(
    argv: list[str], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both forms refuse by name in a forge clone, before the first GitHub read or write."""
    monkeypatch.setattr(trust, "on_forge", lambda: True)

    def no_github(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("a forge clone must refuse before any GitHub call")

    monkeypatch.setattr(agent_audit, "init_markers", no_github)
    monkeypatch.setattr(agent_audit, "audit", no_github)
    monkeypatch.setattr(github, "target_org", no_github)
    assert vrg_agent_audit.main(["--repo", REPO, *argv]) == 1
    assert capsys.readouterr().err == (
        "vrg-agent-audit: this clone's origin is on the local forge; the audit of agent merges"
        " reads GitHub and has no forge path yet; nothing was read or changed.\n"
    )


def test_cli_audit_reports_a_skipped_branch_and_exits_0(
    origin: Origin, cli: Path, gh: FakeGitHub, gates: Gates, capsys: pytest.CaptureFixture[str]
) -> None:
    gh.refs["vergil/agent-audit/develop"] = origin.tip("develop")
    origin.delete("main")
    assert vrg_agent_audit.main(["--repo", REPO]) == 0
    out = capsys.readouterr().out
    assert "o/r develop: 0 finding(s)" in out
    assert "o/r: no main branch; not audited\n" in out
    assert "o/r main:" not in out


def test_cli_audit_reports_an_absent_branch_whose_marker_is_set(
    origin: Origin, cli: Path, gh: FakeGitHub, gates: Gates, capsys: pytest.CaptureFixture[str]
) -> None:
    _mark(gh, origin)
    origin.delete("main")
    assert vrg_agent_audit.main(["--repo", REPO]) == 1
    out = capsys.readouterr().out
    assert "missing-branch: o/r main: main:" in out
    assert "not audited" not in out


# --- catching up ----------------------------------------------------------------------


def test_missed_run_is_caught_up_from_marker(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates
) -> None:
    _mark(gh, origin)
    first = _squash_pr(gh, origin, 11, {"b.txt": "b\n"})
    second = _squash_pr(gh, origin, 12, {"c.txt": "c\n"})
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert _kinds(results) == []
    assert [call["head"] for call in gates.calls] == [origin.pull_head(11), origin.pull_head(12)]
    assert gh.refs["vergil/agent-audit/develop"] == second.merge_commit
    assert first.merge_commit != second.merge_commit


def test_main_merges_caught_up_from_main_marker(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates
) -> None:
    _mark(gh, origin)
    one = _squash_pr(gh, origin, 21, {"r1.txt": "1\n"}, author=HUMAN, merger=HUMAN, base="main")
    two = _squash_pr(gh, origin, 22, {"r2.txt": "2\n"}, author=HUMAN, merger=HUMAN, base="main")
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert _kinds(results) == []
    assert gh.refs["vergil/agent-audit/main"] == two.merge_commit
    assert gh.refs["vergil/agent-audit/develop"] == origin.tip("develop")
    assert one.merge_commit in {pr.merge_commit for pr in gh.prs.values()}
    assert gates.calls == []  # main is checked for its actors only


def test_marker_stays_when_nothing_landed(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates
) -> None:
    _mark(gh, origin)
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert _kinds(results) == []
    assert [r.audited_to for r in results] == [None, None]
    assert gh.writes == []


def test_commit_with_no_pr_is_a_finding(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates
) -> None:
    _mark(gh, origin)
    _git(origin.work, "checkout", "-q", "develop")
    direct = origin.commit({"d.txt": "d\n"}, "direct push")
    _git(origin.work, "push", "-q", "origin", "develop")
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert _kinds(results) == ["no-pr"]
    assert results[0].findings[0].subject == direct[:12]
    assert gh.refs["vergil/agent-audit/develop"] == direct


# --- reading a merged PR ----------------------------------------------------------------


def test_merged_squash_pr_read_from_pull_ref(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates
) -> None:
    _mark(gh, origin)
    before = origin.tip("develop")
    pr = _squash_pr(gh, origin, 11, {"b.txt": "b\n"})
    agent_audit.audit(clone, REPO, AUTHORS)
    assert gates.calls == [
        {
            "base": before,
            "head": origin.pull_head(11),
            "issue_refs": ["o/r#7"],
            "authors": AUTHORS,
        }
    ]
    assert pr.merge_commit != origin.pull_head(11)


def test_merged_rebase_batch_read_from_pull_ref(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates
) -> None:
    _mark(gh, origin)
    before = origin.tip("develop")
    _git(origin.work, "checkout", "-q", "-B", "batch", "origin/develop")
    c1 = origin.commit({"b.txt": "b\n"}, "first (#7)")
    c2 = origin.commit({"c.txt": "c\n"}, "second (#8)")
    _git(origin.work, "push", "-q", "origin", "HEAD:refs/pull/13/head")
    _git(origin.work, "checkout", "-q", "-B", "develop", "origin/develop")
    origin.commit({"x.txt": "develop moved\n"}, "unrelated (#99)")
    _git(origin.work, "push", "-q", "origin", "develop")
    gh.add(
        PR(99, origin.tip("develop"), (origin.tip("develop"),), author=HUMAN, merged_by=HUMAN),
        merger=HUMAN,
    )
    mid = origin.tip("develop")
    _git(origin.work, "cherry-pick", c1, c2)
    _git(origin.work, "push", "-q", "origin", "develop")
    r2 = origin.tip("develop")
    r1 = _git(origin.work, "rev-parse", "HEAD^")
    gh.add(
        PR(13, r2, (r1, r2), author=AGENT, merged_by=AGENT, body="- Closes #7\n- Closes #8\n"),
        merger=AGENT,
    )
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert _kinds(results) == []
    assert gates.calls == [
        {
            "base": mid,
            "head": origin.pull_head(13),
            "issue_refs": ["o/r#7", "o/r#8"],
            "authors": AUTHORS,
        }
    ]
    assert before != mid
    assert gh.refs["vergil/agent-audit/develop"] == r2


# --- the actor check --------------------------------------------------------------------


def test_untrusted_actor_reported(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates
) -> None:
    _mark(gh, origin)
    _squash_pr(gh, origin, 11, {"b.txt": "b\n"}, author=HUMAN, merger=OUTSIDER)
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert _kinds(results) == ["untrusted-actor"]
    assert "drive-by" in results[0].findings[0].detail


def test_unexpected_actor_reported(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates
) -> None:
    _mark(gh, origin)
    # The user agent merging the human's PR, and the automation App merging the
    # agent's, each from a fork: the one PR path accepts neither.
    _squash_pr(gh, origin, 11, {"b.txt": "b\n"}, author=HUMAN, merger=AGENT).pull = _FORK
    _squash_pr(gh, origin, 12, {"c.txt": "c\n"}, author=AGENT, merger=AUTOMATION).pull = _FORK
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert [(f.kind, f.subject) for f in results[0].findings] == [
        ("unexpected-actor", "PR #11"),
        ("unexpected-actor", "PR #12"),
    ]


def test_auto_merge_enabled_by_outsider_reported(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates
) -> None:
    _mark(gh, origin)
    pr = _squash_pr(gh, origin, 11, {"b.txt": "b\n"}, author=HUMAN, merger=HUMAN)
    pr.events.insert(0, {"event": "auto_squash_enabled", "actor": OUTSIDER, "has_actor": True})
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert "untrusted-actor" in _kinds(results)


def test_no_recorded_merge_actor_is_reported(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates
) -> None:
    _mark(gh, origin)
    _squash_pr(gh, origin, 11, {"b.txt": "b\n"}, author=HUMAN, merger=None)
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert _kinds(results) == ["unexpected-actor"]


def test_deleted_merge_actor_is_reported(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates
) -> None:
    _mark(gh, origin)
    pr = _squash_pr(gh, origin, 11, {"b.txt": "b\n"}, author=HUMAN, merger=HUMAN)
    pr.merged_by = None
    pr.events = [{"event": "merged", "actor": None, "has_actor": True}]
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert _kinds(results) == ["untrusted-actor"]
    assert "(deleted account)" in results[0].findings[0].detail


def test_main_merge_by_agent_reported(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates
) -> None:
    _mark(gh, origin)
    _squash_pr(gh, origin, 21, {"r.txt": "r\n"}, author=AGENT, merger=AGENT, base="main")
    _squash_pr(gh, origin, 22, {"s.txt": "s\n"}, author=AUTOMATION, merger=AUTOMATION, base="main")
    results = agent_audit.audit(clone, REPO, AUTHORS)
    main = results[1]
    assert [(f.kind, f.subject) for f in main.findings] == [
        ("main-merge", "PR #21"),
        ("main-merge", "PR #22"),
    ]


def test_provenance_violation_reported(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mark(gh, origin)
    _squash_pr(gh, origin, 11, {"b.txt": "b\n"})
    violation = pr_provenance.Action("human-vergil-user", pr_provenance.Role.USER, "approved")
    monkeypatch.setattr(
        pr_provenance,
        "check_pr",
        lambda pr: pr_provenance.ProvenanceResult(violations=[violation]),
    )
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert _kinds(results) == ["provenance"]


# --- the one PR path's relaxation (epic .github#1664, spec §5.1 and §5.9) ------------
#
# Any trusted identity may arm, or merge at clean status, a same-repo PR whose
# branch has a trusted author, whoever authored it; arming and that merge are
# not involvement, so they do not make the PR gated.


def _arm(actor: dict[str, str]) -> dict[str, object]:
    return {"event": "auto_squash_enabled", "actor": actor, "has_actor": True}


def _direct_merge(gh: FakeGitHub, pr: PR, actor: dict[str, str]) -> None:
    """Record *pr* as merged directly by *actor*, with the close GitHub writes beside it."""
    pr.merged_by = actor
    pr.events = [
        {"event": "merged", "actor": actor, "has_actor": True, "created_at": _MERGED_AT},
        {"event": "closed", "actor": actor, "has_actor": True, "created_at": _MERGED_AT},
    ]
    gh.prs[pr.number] = pr


def test_audit_actor_accepts_trusted_enable_on_others_pr(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates
) -> None:
    _mark(gh, origin)
    # The user agent arms the human's PR; the App arms and merges the agent's.
    human_pr = _squash_pr(gh, origin, 11, {"b.txt": "b\n"}, author=HUMAN, merger=HUMAN)
    human_pr.events.insert(0, _arm(AGENT))
    agent_pr = _squash_pr(gh, origin, 12, {"c.txt": "c\n"}, author=AGENT, merger=AUTOMATION)
    agent_pr.events.insert(0, _arm(AUTOMATION))
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert _kinds(results) == []


def test_audit_actor_flags_enable_on_fork_pr(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates
) -> None:
    _mark(gh, origin)
    pr = _squash_pr(gh, origin, 11, {"b.txt": "b\n"}, author=HUMAN, merger=HUMAN)
    pr.events.insert(0, _arm(AGENT))
    pr.pull = _FORK
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert [(f.kind, f.subject) for f in results[0].findings] == [("unexpected-actor", "PR #11")]


def test_audit_actor_flags_enable_on_untrusted_authors_pr(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates
) -> None:
    _mark(gh, origin)
    _squash_pr(gh, origin, 11, {"b.txt": "b\n"}, author=OUTSIDER, merger=AGENT)
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert ("unexpected-actor", "PR #11") in [(f.kind, f.subject) for f in results[0].findings]


def test_audit_agent_armed_human_pr_not_gated(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates
) -> None:
    _mark(gh, origin)
    pr = _squash_pr(gh, origin, 11, {WORKFLOW: "on: pull_request\n"}, author=HUMAN, merger=HUMAN)
    pr.events[:0] = [
        _arm(AGENT),
        {"event": "auto_merge_disabled", "actor": AGENT, "has_actor": True},
        _arm(AGENT),
    ]
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert _kinds(results) == []
    assert gates.calls == []


def test_audit_agent_direct_merged_human_pr_not_gated(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates
) -> None:
    _mark(gh, origin)
    pr = _squash_pr(gh, origin, 11, {WORKFLOW: "on: pull_request\n"}, author=HUMAN, merger=HUMAN)
    _direct_merge(gh, pr, AGENT)
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert _kinds(results) == []
    assert gates.calls == []


def test_audit_agent_direct_merged_fork_pr_is_gated_and_flagged(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates
) -> None:
    _mark(gh, origin)
    pr = _squash_pr(gh, origin, 11, {"b.txt": "b\n"}, author=HUMAN, merger=HUMAN)
    _direct_merge(gh, pr, AGENT)
    pr.pull = _FORK
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert _kinds(results) == ["unexpected-actor"]
    assert len(gates.calls) == 1


def test_read_pull_contradictory_head_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    answer = {
        "number": 11,
        "merged": True,
        "html_url": "u",
        "merge_commit_sha": "c" * 40,
        "created_at": _OPENED_AT,
        "merged_at": _MERGED_AT,
        "head_ref": "feature/11-change",
        "isCrossRepository": False,
        "headRepositoryOwner": {"login": "someone-else"},
        "headRepository": {"name": "r"},
    }
    monkeypatch.setattr(github, "read_json", lambda *args: answer)
    with pytest.raises(agent_audit.AuditError, match="cannot read o/r PR #11"):
        agent_audit._read_pull(REPO, 11)


def test_timeline_leaves_out_arming_and_the_path_merge(monkeypatch: pytest.MonkeyPatch) -> None:
    rows: list[object] = [
        _arm(AGENT),
        {"event": "merged", "actor": AGENT, "has_actor": True, "created_at": _MERGED_AT},
        {"event": "closed", "actor": AGENT, "has_actor": True, "created_at": _MERGED_AT},
    ]
    _rows(monkeypatch, rows)
    agent = trust.Identity("human-vergil-user[bot]", "Bot")
    on_path = agent_audit._read_timeline(REPO, 11, on_path=True)
    assert on_path.actors == ()
    assert on_path.mergers == (agent, agent)
    off_path = agent_audit._read_timeline(REPO, 11, on_path=False)
    assert off_path.actors == (agent, agent)


# --- agent involvement and the gates -------------------------------------------------


def test_automation_only_pr_skips_record_check(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates
) -> None:
    _mark(gh, origin)
    _squash_pr(
        gh, origin, 11, {WORKFLOW: "on: pull_request\n"}, author=AUTOMATION, merger=AUTOMATION
    )
    _squash_pr(gh, origin, 12, {"b.txt": "b\n"}, author=HUMAN, merger=HUMAN)
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert _kinds(results) == []
    assert gates.calls == []


def test_agent_action_on_human_pr_makes_it_involved(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates
) -> None:
    _mark(gh, origin)
    pr = _squash_pr(gh, origin, 11, {"b.txt": "b\n"}, author=HUMAN, merger=HUMAN)
    pr.events.insert(0, {"event": "head_ref_force_pushed", "actor": AGENT, "has_actor": True})
    agent_audit.audit(clone, REPO, AUTHORS)
    assert len(gates.calls) == 1


def test_mention_of_agent_does_not_make_it_involved(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates
) -> None:
    _mark(gh, origin)
    pr = _squash_pr(gh, origin, 11, {"b.txt": "b\n"}, author=HUMAN, merger=HUMAN)
    for event in ("mentioned", "subscribed", "cross-referenced"):
        pr.events.insert(0, {"event": event, "actor": AGENT, "has_actor": True})
    agent_audit.audit(clone, REPO, AUTHORS)
    assert gates.calls == []


def test_deleted_author_is_not_human_only(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates
) -> None:
    _mark(gh, origin)
    _squash_pr(gh, origin, 11, {"b.txt": "b\n"}, author=None, merger=HUMAN)
    agent_audit.audit(clone, REPO, AUTHORS)
    assert len(gates.calls) == 1


# The head branch's pushers, from the repository activity.


def _human_pr_with_activity(gh: FakeGitHub, origin: Origin, activity: list[dict[str, Any]]) -> PR:
    pr = _squash_pr(gh, origin, 11, {"b.txt": "b\n"}, author=HUMAN, merger=HUMAN)
    pr.activity = activity
    return pr


@pytest.mark.parametrize("kind", ["branch_creation", "push", "force_push"])
def test_agent_pushed_branch_of_human_pr_is_gated(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates, kind: str
) -> None:
    _mark(gh, origin)
    branch = "feature/11-change"
    _human_pr_with_activity(
        gh,
        origin,
        [
            _activity("branch_creation", HUMAN, _BEFORE_OPEN, branch),
            _activity(kind, AGENT, _BEFORE_OPEN, branch),
        ],
    )
    gates.result = GateResult(ok=False, reasons=("merge review: no record covers it",))
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert _kinds(results) == ["gates"]
    assert gh.activity_reads == [branch]


def test_human_pushed_branch_of_human_pr_is_not_gated(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates
) -> None:
    _mark(gh, origin)
    branch = "feature/11-change"
    _human_pr_with_activity(
        gh,
        origin,
        [
            _activity("branch_creation", HUMAN, _BEFORE_OPEN, branch),
            _activity("push", HUMAN, _WHILE_OPEN, branch),
        ],
    )
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert _kinds(results) == []
    assert gates.calls == []


def test_agent_push_in_an_earlier_life_of_the_branch_is_not_counted(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates
) -> None:
    _mark(gh, origin)
    branch = "feature/11-change"
    _human_pr_with_activity(
        gh,
        origin,
        [
            _activity("branch_creation", AGENT, "2026-11-01T08:00:00Z", branch),
            _activity("branch_deletion", AGENT, "2026-11-02T08:00:00Z", branch),
            _activity("branch_creation", HUMAN, _BEFORE_OPEN, branch),
            _activity("branch_deletion", AGENT, _AFTER_MERGE, branch),
            _activity("branch_creation", AGENT, _AFTER_MERGE, branch),
        ],
    )
    agent_audit.audit(clone, REPO, AUTHORS)
    assert gates.calls == []


def test_push_in_the_same_second_as_the_bounding_deletion_is_counted(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates
) -> None:
    _mark(gh, origin)
    branch = "feature/11-change"
    _human_pr_with_activity(
        gh,
        origin,
        [
            _activity("branch_deletion", HUMAN, _BEFORE_OPEN, branch),
            _activity("branch_creation", AGENT, _BEFORE_OPEN, branch),
            _activity("push", HUMAN, _WHILE_OPEN, branch),
        ],
    )
    agent_audit.audit(clone, REPO, AUTHORS)
    assert len(gates.calls) == 1


def test_deleted_pusher_makes_the_pr_involved(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates
) -> None:
    _mark(gh, origin)
    branch = "feature/11-change"
    _human_pr_with_activity(gh, origin, [_activity("push", None, _BEFORE_OPEN, branch)])
    agent_audit.audit(clone, REPO, AUTHORS)
    assert len(gates.calls) == 1


def test_branch_with_no_activity_is_gated(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates
) -> None:
    _mark(gh, origin)
    _human_pr_with_activity(gh, origin, [])
    agent_audit.audit(clone, REPO, AUTHORS)
    assert len(gates.calls) == 1


def test_fork_pr_branch_activity_is_not_read(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates
) -> None:
    _mark(gh, origin)
    pr = _human_pr_with_activity(gh, origin, [])
    pr.pull = _FORK
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert _kinds(results) == []
    assert gh.activity_reads == []
    assert gates.calls == []


def test_main_landing_reads_no_branch_activity(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates
) -> None:
    _mark(gh, origin)
    _squash_pr(gh, origin, 11, {"b.txt": "b\n"}, author=HUMAN, merger=HUMAN, base="main")
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert _kinds(results) == []
    assert gh.activity_reads == []


def test_branch_activity_read_failure_is_a_read_failure(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates
) -> None:
    _mark(gh, origin)
    before = origin.tip("develop")
    _squash_pr(gh, origin, 11, {"b.txt": "b\n"}, author=HUMAN, merger=HUMAN)
    gh.fail_on.add("/activity?")
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert [(f.kind, f.detail[:40]) for f in results[0].findings] == [
        ("read-failure", "cannot read the activity of o/r branch f")
    ]
    assert gh.refs["vergil/agent-audit/develop"] == before


_PULL_FOR_ACTIVITY = agent_audit._PullRequest(
    number=11,
    url="u",
    author=trust.Identity("human", "User"),
    merged_by=trust.Identity("human", "User"),
    merge_commit="c" * 40,
    same_repo=True,
    head_ref="feature/11 #x",
    created_at=agent_audit._timestamp(_OPENED_AT, "t", "t"),
    merged_at=agent_audit._timestamp(_MERGED_AT, "t", "t"),
)


def test_branch_activity_endpoint_quotes_the_ref(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    def read(endpoint: str, jq: str | None = None) -> list[object]:
        seen.append(endpoint)
        return [_activity("push", HUMAN, _BEFORE_OPEN, "feature/11 #x")]

    monkeypatch.setattr(github, "read_json_paginated", read)
    pushers = agent_audit._branch_pushers(REPO, _PULL_FOR_ACTIVITY)
    assert seen == ["repos/o/r/activity?ref=refs/heads/feature/11%20%23x"]
    assert pushers == (trust.Identity("human", "User"),)


@pytest.mark.parametrize(
    ("row", "error"),
    [
        ("not a row", "an entry has no type"),
        (_activity("", HUMAN, _BEFORE_OPEN, "feature/11 #x"), "an entry has no type"),
        (_activity("push", HUMAN, _BEFORE_OPEN, "other"), "an entry is for another ref"),
        (
            {
                k: v
                for k, v in _activity("push", HUMAN, _BEFORE_OPEN, "feature/11 #x").items()
                if k != "has_actor"
            },
            "an entry has no actor",
        ),
        (_activity("push", HUMAN, "yesterday", "feature/11 #x"), "an entry's time is not a time"),
        (_activity("push", HUMAN, "2026-11-22T08:00:00", "feature/11 #x"), "is not a time"),
    ],
)
def test_branch_activity_malformed_raises(
    monkeypatch: pytest.MonkeyPatch, row: object, error: str
) -> None:
    _rows(monkeypatch, [row])
    with pytest.raises(agent_audit.AuditError, match=error):
        agent_audit._branch_pushers(REPO, _PULL_FOR_ACTIVITY)


@pytest.mark.parametrize(
    ("field_name", "value", "error"),
    [
        ("head_ref", None, "it has no head branch"),
        ("head_ref", "", "it has no head branch"),
        ("created_at", None, "its creation time is not a time"),
        ("merged_at", "soon", "its merge time is not a time"),
    ],
)
def test_read_pull_without_head_or_times_raises(
    monkeypatch: pytest.MonkeyPatch, field_name: str, value: object, error: str
) -> None:
    answer = {
        "number": 11,
        "merged": True,
        "html_url": "u",
        "merge_commit_sha": "c" * 40,
        "created_at": _OPENED_AT,
        "merged_at": _MERGED_AT,
        "head_ref": "feature/11-change",
        field_name: value,
    }
    monkeypatch.setattr(github, "read_json", lambda *args: answer)
    with pytest.raises(agent_audit.AuditError, match=error):
        agent_audit._read_pull(REPO, 11)


def test_gate_failure_is_a_finding_and_the_marker_moves(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates
) -> None:
    _mark(gh, origin)
    pr = _squash_pr(gh, origin, 11, {"b.txt": "b\n"})
    gates.result = GateResult(ok=False, reasons=("merge review: no record covers it",))
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert [(f.kind, f.detail) for f in results[0].findings] == [
        ("gates", "merge review: no record covers it")
    ]
    assert gh.refs["vergil/agent-audit/develop"] == pr.merge_commit


def test_untrusted_pr_body_is_a_finding(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates
) -> None:
    _mark(gh, origin)
    pr = _squash_pr(gh, origin, 11, {"b.txt": "b\n"})
    pr.body = None
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert _kinds(results) == ["task-issue"]
    assert gates.calls == []


def test_squash_onto_a_develop_that_changed_the_same_file_is_clean(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates
) -> None:
    _mark(gh, origin)
    # The PR edits the workflow's first line; develop meanwhile adds a second,
    # so the squash commit's workflow is neither side's blob. Only the gates
    # judge the landing: there is no per-file condition.
    _git(origin.work, "checkout", "-q", "-B", "pr11", "origin/develop")
    origin.commit({WORKFLOW: "on: pull_request\n"}, "pr 11")
    _git(origin.work, "push", "-q", "origin", "HEAD:refs/pull/11/head")
    _git(origin.work, "checkout", "-q", "-B", "develop", "origin/develop")
    origin.commit({WORKFLOW: "on: push\njobs: {}\n"}, "human edit")
    _git(origin.work, "push", "-q", "origin", "develop")
    gh.add(
        PR(98, origin.tip("develop"), (origin.tip("develop"),), author=HUMAN, merged_by=HUMAN),
        merger=HUMAN,
    )
    origin.commit({WORKFLOW: "on: pull_request\njobs: {}\n"}, "squash 11")
    _git(origin.work, "push", "-q", "origin", "develop")
    gh.add(
        PR(11, origin.tip("develop"), (origin.tip("develop"),), author=AGENT, merged_by=AGENT),
        merger=AGENT,
    )
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert _kinds(results) == []
    assert len(gates.calls) == 1
    assert gates.calls[0]["head"] == _git(origin.bare, "rev-parse", "refs/pull/11/head")


# --- read failures --------------------------------------------------------------------


def test_read_failure_stops_and_keeps_the_marker_before_it(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates
) -> None:
    _mark(gh, origin)
    first = _squash_pr(gh, origin, 11, {"b.txt": "b\n"})
    _squash_pr(gh, origin, 12, {"c.txt": "c\n"})
    gh.fail_on.add("issues/12/timeline")
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert _kinds(results) == ["read-failure"]
    assert gh.refs["vergil/agent-audit/develop"] == first.merge_commit


def test_gate_lookup_failure_is_a_read_failure(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates
) -> None:
    _mark(gh, origin)
    marker = gh.refs["vergil/agent-audit/develop"]
    _squash_pr(gh, origin, 11, {"b.txt": "b\n"})
    gates.result = GateResult(
        ok=False, reasons=("merge review: lookup failed for x...y: HTTP 502",), read_failure=True
    )
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert _kinds(results) == ["read-failure"]
    assert gh.refs["vergil/agent-audit/develop"] == marker


def test_marker_write_failure_is_reported(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mark(gh, origin)
    _squash_pr(gh, origin, 11, {"b.txt": "b\n"})

    def refuse(method: str, endpoint: str, body: dict[str, object]) -> None:
        raise subprocess.CalledProcessError(1, ("gh",), "", "Reference update failed")

    monkeypatch.setattr(github, "write_json", refuse)
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert _kinds(results) == ["read-failure"]


# --- the CLI ------------------------------------------------------------------------------


@pytest.fixture
def cli(clone: Path, lock: FakeLock, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(clone)
    monkeypatch.setattr(vrg_agent_audit, "load_trusted_authors", lambda: AUTHORS)
    monkeypatch.setattr(vrg_agent_audit, "require_remote_is", lambda repo, command: None)
    return clone


def test_cli_clean_exits_0(
    origin: Origin, cli: Path, gh: FakeGitHub, gates: Gates, capsys: pytest.CaptureFixture[str]
) -> None:
    _mark(gh, origin)
    _squash_pr(gh, origin, 11, {"b.txt": "b\n"})
    assert vrg_agent_audit.main(["--repo", REPO]) == 0
    out = capsys.readouterr().out
    assert "o/r develop: 0 finding(s)" in out


def test_read_failure_exits_1(
    origin: Origin, cli: Path, gh: FakeGitHub, gates: Gates, capsys: pytest.CaptureFixture[str]
) -> None:
    _mark(gh, origin)
    _squash_pr(gh, origin, 11, {"b.txt": "b\n"})
    gh.fail_on.add("commits/")
    assert vrg_agent_audit.main(["--repo", REPO]) == 1
    assert "read-failure: o/r develop" in capsys.readouterr().out


def test_cli_missing_marker_exits_1(
    origin: Origin, cli: Path, gh: FakeGitHub, gates: Gates, capsys: pytest.CaptureFixture[str]
) -> None:
    assert vrg_agent_audit.main(["--repo", REPO]) == 1
    out = capsys.readouterr().out
    assert "missing-marker: o/r develop: vergil/agent-audit/develop" in out
    assert "missing-marker: o/r main: vergil/agent-audit/main" in out
    assert gh.refs == {}


def test_cli_init_exits_0(
    origin: Origin, cli: Path, gh: FakeGitHub, gates: Gates, capsys: pytest.CaptureFixture[str]
) -> None:
    assert vrg_agent_audit.main(["--repo", REPO, "--init"]) == 0
    assert "vergil/agent-audit/develop created at" in capsys.readouterr().out
    assert set(gh.refs) == set(agent_audit.MARKER_BRANCHES)


def test_missing_trusted_authors_configuration_refuses(
    origin: Origin,
    cli: Path,
    gh: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _mark(gh, origin)

    def missing() -> TrustedAuthors:
        raise TrustedAuthorsNotConfiguredError("no trusted authors configured")

    monkeypatch.setattr(vrg_agent_audit, "load_trusted_authors", missing)
    assert vrg_agent_audit.main(["--repo", REPO]) == 1
    assert "trusted-authors configuration" in capsys.readouterr().err
    assert gh.writes == []


@pytest.mark.parametrize("humans", [(), ("human", "other")])
def test_trusted_authors_must_name_one_human(
    origin: Origin,
    cli: Path,
    gh: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    humans: tuple[str, ...],
) -> None:
    _mark(gh, origin)
    authors = TrustedAuthors(human=humans, agents=AUTHORS.agents, orgs=AUTHORS.orgs)
    monkeypatch.setattr(vrg_agent_audit, "load_trusted_authors", lambda: authors)
    assert vrg_agent_audit.main(["--repo", REPO]) == 1


def test_cli_refuses_a_shallow_clone(
    origin: Origin,
    tmp_path: Path,
    gh: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    shallow = tmp_path / "shallow"
    _git(tmp_path, "clone", "-q", "--depth", "1", f"file://{origin.bare}", str(shallow))
    monkeypatch.chdir(shallow)
    monkeypatch.setattr(vrg_agent_audit, "load_trusted_authors", lambda: AUTHORS)
    monkeypatch.setattr(vrg_agent_audit, "require_remote_is", lambda repo, command: None)
    assert vrg_agent_audit.main(["--repo", REPO]) == 1
    assert "shallow" in capsys.readouterr().err


def test_cli_usage_error_exits_2() -> None:
    with pytest.raises(SystemExit) as exc:
        vrg_agent_audit.main(["--repo", "not-a-repo"])
    assert exc.value.code == 2


def test_cli_init_failure_exits_1(
    origin: Origin,
    cli: Path,
    gh: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(agent_audit, "_read_ref", lambda repo, branch: None)
    assert vrg_agent_audit.main(["--repo", REPO, "--init"]) == 1
    assert "has no develop branch" in capsys.readouterr().err


def test_cli_refuses_another_repos_clone(
    origin: Origin,
    cli: Path,
    gh: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def refuse(repo: str, command: str) -> None:
        raise RulingError("the 'origin' remote is not o/r")

    monkeypatch.setattr(vrg_agent_audit, "require_remote_is", refuse)
    assert vrg_agent_audit.main(["--repo", REPO]) == 1
    assert "is not o/r" in capsys.readouterr().err


def test_cli_refuses_outside_a_clone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    bare = tmp_path / "not-a-clone"
    bare.mkdir()
    monkeypatch.chdir(bare)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    monkeypatch.setattr(vrg_agent_audit, "load_trusted_authors", lambda: AUTHORS)
    monkeypatch.setattr(vrg_agent_audit, "require_remote_is", lambda repo, command: None)
    assert vrg_agent_audit.main(["--repo", REPO]) == 1
    assert "cannot read the clone" in capsys.readouterr().err


# --- the backstop (epic .github#1664, spec §5.9) ------------------------------------------


def test_audit_flags_accepted_pr_unarmed_with_no_lock(lock: FakeLock) -> None:
    lock.prs = [_open_pr(21), _open_pr(22, armed=True)]
    result = agent_audit.backstop(REPO, now=_NOW)
    assert _backstop_kinds(result) == [("invariant-breach", "PR #21")]
    finding = result.findings[0]
    assert finding.branch == "develop"
    assert "auto-merge off while no release lock is held" in finding.detail
    assert f"https://github.com/{REPO}/pull/21" in finding.detail
    # The finding names the one remedy: the audit never arms, a human re-arms by hand.
    assert "the audit never arms it" in finding.detail
    url = f"https://github.com/{REPO}/pull/21"
    assert finding.detail.endswith(f"re-arm it by hand with: {rearm_command(url)}")
    assert result.outsiders == []


@pytest.mark.parametrize("unreadable", [False, True])
def test_audit_quiet_on_unarmed_pr_while_lock_held(lock: FakeLock, *, unreadable: bool) -> None:
    if unreadable:
        lock.state = LockState(sha=_LOCK_SHA, record=None, error="the lock is not JSON")
    else:
        lock.hold()
    lock.prs = [_open_pr(21), _open_pr(22)]
    result = agent_audit.backstop(REPO, now=_NOW)
    assert [kind for kind, _ in _backstop_kinds(result)] == (
        ["unreadable-lock"] if unreadable else []
    )


def test_audit_flags_draft_pr_into_develop(lock: FakeLock) -> None:
    lock.prs = [_open_pr(23, draft=True), _open_pr(24, draft=True, refusal="a fork's head")]
    result = agent_audit.backstop(REPO, now=_NOW)
    assert _backstop_kinds(result) == [("draft-pr", "PR #23"), ("draft-pr", "PR #24")]
    assert "draft" in result.findings[0].detail
    # A draft is invalid whoever opened it; the path is not asked about it.
    assert lock.accepted == []
    assert result.outsiders == []


def test_audit_flags_stale_lock(lock: FakeLock) -> None:
    lock.hold(health="broken", broken_stage="cut")
    lock.staleness = Staleness(
        stale=True,
        live=False,
        reason=f"its tracking issue {REPO}#5300 is closed",
        tracking_issue=f"{REPO}#5300",
    )
    lock.prs = [_open_pr(21)]
    result = agent_audit.backstop(REPO, now=_NOW)
    # The stale lock is still held, so the PR it holds unarmed is no breach.
    assert _backstop_kinds(result) == [("stale-lock", "the release lock")]
    detail = result.findings[0].detail
    assert f"its tracking issue {REPO}#5300 is closed" in detail
    assert "2.1.400" in detail
    assert _LOCK_SHA[:12] in detail


def test_audit_live_lock_is_no_finding(lock: FakeLock) -> None:
    lock.hold()
    assert _backstop_kinds(agent_audit.backstop(REPO, now=_NOW)) == []


def test_audit_flags_unreadable_lock(lock: FakeLock, monkeypatch: pytest.MonkeyPatch) -> None:
    error = "refs/vergil/release-lock is unreadable: the lock file is not JSON"
    lock.state = LockState(sha=_LOCK_SHA, record=None, error=error)

    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("the audit never deletes or rewrites the lock")

    monkeypatch.setattr(lock_refs, "delete_lock", forbidden)
    monkeypatch.setattr(lock_refs, "update_lock", forbidden)
    monkeypatch.setattr(lock_stale, "judge", forbidden)
    result = agent_audit.backstop(REPO, now=_NOW)
    assert _backstop_kinds(result) == [("unreadable-lock", "the release lock")]
    assert error in result.findings[0].detail
    assert _LOCK_SHA[:12] in result.findings[0].detail


def test_audit_reports_outsider_prs_on_own_line_not_breach(lock: FakeLock) -> None:
    refusal = f"https://github.com/{REPO}/pull/25: its head is not a same-repo branch"
    lock.prs = [_open_pr(25, refusal=refusal), _open_pr(26, armed=True, refusal=refusal)]
    result = agent_audit.backstop(REPO, now=_NOW)
    assert result.findings == []
    assert [o.number for o in result.outsiders] == [25, 26]
    line = result.outsiders[0].render(REPO)
    assert line == f"outsider-pr: {REPO} develop: PR #25: {refusal}"


def test_audit_never_arms(lock: FakeLock, gh: FakeGitHub, monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("the backstop audit never arms, merges or writes")

    for target, name in (
        (pr_path, "arm"),
        (github, "graphql"),
        (github, "run"),
        (lock_refs, "take_lock"),
        (lock_refs, "update_lock"),
        (lock_refs, "delete_lock"),
    ):
        monkeypatch.setattr(target, name, forbidden)
    lock.prs = [_open_pr(21), _open_pr(23, draft=True), _open_pr(25, refusal="a fork")]
    result = agent_audit.backstop(REPO, now=_NOW)
    assert _backstop_kinds(result) == [("invariant-breach", "PR #21"), ("draft-pr", "PR #23")]
    assert gh.writes == []


# --- the repo's own ownership (epic vergil-project/.github#1818, spec §5.6) ---------------


def test_audit_reports_stale_ownership(lock: FakeLock, owner: FakeOwner) -> None:
    owner.hold()
    owner.staleness = owner_stale.Staleness(stale=True, reason="task closed")
    result = agent_audit.backstop(REPO, now=_NOW)
    assert _backstop_kinds(result) == [("stale-ownership", "the repo ownership")]
    detail = result.findings[0].detail
    assert result.findings[0].branch == "develop"
    assert f"{REPO}#5361" in detail
    assert f"{REPO}#1818" in detail
    assert "task closed" in detail
    assert "only a human breaks it" in detail
    assert f'`vrg-repo-owner break --repo {REPO} --reason "<why>"`' in detail
    assert "the audit never does" in detail


def test_audit_reports_unreadable_ownership(
    lock: FakeLock, owner: FakeOwner, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("an unreadable ownership is not judged, nor deleted")

    monkeypatch.setattr(owner_stale, "judge", forbidden)
    owner.state = OwnerState(sha=_OWNER_SHA, record=None, error="the record is not JSON")
    result = agent_audit.backstop(REPO, now=_NOW)
    assert _backstop_kinds(result) == [("unreadable-ownership", "the repo ownership")]
    detail = result.findings[0].detail
    assert "the record is not JSON" in detail
    assert _OWNER_SHA[:12] in detail
    assert "the audit never deletes it" in detail


@pytest.mark.parametrize(
    ("failure", "prefix"),
    [
        ("read", "cannot read the repo ownership: "),
        ("judge", "cannot judge whether the ownership is stale: "),
    ],
)
def test_audit_ownership_failure_is_a_read_failure(
    lock: FakeLock, owner: FakeOwner, failure: str, prefix: str
) -> None:
    if failure == "read":
        owner.state = OwnerReadError("reading refs/vergil/repo-owner failed: HTTP 502")
    else:
        owner.hold()
        owner.staleness = owner_stale.IssueReadError(f"could not read the state of {REPO}#5361")
    result = agent_audit.backstop(REPO, now=_NOW)
    assert _backstop_kinds(result) == [("read-failure", "the repo ownership")]
    assert result.findings[0].detail.startswith(prefix)


def test_audit_live_ownership_is_no_finding(lock: FakeLock, owner: FakeOwner) -> None:
    owner.hold()
    assert _backstop_kinds(agent_audit.backstop(REPO, now=_NOW)) == []


def test_audit_never_writes_owner_refs(
    lock: FakeLock, owner: FakeOwner, monkeypatch: pytest.MonkeyPatch
) -> None:
    take, delete, gather = MagicMock(), MagicMock(), MagicMock()
    monkeypatch.setattr(owner_refs, "take_owner", take)
    monkeypatch.setattr(owner_refs, "delete_owner", delete)
    monkeypatch.setattr(owner_status, "gather", gather)
    monkeypatch.setattr(owner_clones, "main_clone", gather)
    monkeypatch.setattr(owner_clones, "fleet_repos", gather)
    owner.hold()
    owner.staleness = owner_stale.Staleness(stale=True, reason="epic closed")
    result = agent_audit.backstop(REPO, now=_NOW)
    assert _backstop_kinds(result) == [("stale-ownership", "the repo ownership")]
    take.assert_not_called()
    delete.assert_not_called()
    gather.assert_not_called()


def test_cli_reports_stale_ownership(
    origin: Origin, cli: Path, gh: FakeGitHub, owner: FakeOwner, capsys: pytest.CaptureFixture[str]
) -> None:
    _mark(gh, origin)
    owner.hold()
    owner.staleness = owner_stale.Staleness(stale=True, reason="task closed")
    assert vrg_agent_audit.main(["--repo", REPO]) == 1
    out = capsys.readouterr().out
    assert "stale-ownership: o/r develop: the repo ownership: " in out
    assert "o/r backstop: 1 finding(s); 0 outsider PR(s)" in out


def test_audit_agent_reclaimed_human_pr_not_breach(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates, lock: FakeLock
) -> None:
    # A human's PR, armed by the human, disarmed by a release, re-armed by an
    # agent's reclaim of that release's stale lock, then disarmed and armed
    # again by the next release, which the human runs.
    _mark(gh, origin)
    pr = _squash_pr(gh, origin, 11, {WORKFLOW: "on: pull_request\n"}, author=HUMAN, merger=HUMAN)
    disarm = {"event": "auto_merge_disabled", "actor": HUMAN, "has_actor": True}
    pr.events[:0] = [_arm(HUMAN), disarm, _arm(AGENT), disarm, _arm(HUMAN)]
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert _kinds(results) == []
    assert gates.calls == []
    # While it was open and armed again, the backstop saw no breach either.
    lock.prs = [_open_pr(11, armed=True)]
    assert agent_audit.backstop(REPO, now=_NOW).findings == []


def test_backstop_lock_read_failure_is_a_read_failure(lock: FakeLock) -> None:
    lock.state = RefReadError("git ls-remote failed: HTTP 502")
    lock.prs = [_open_pr(21), _open_pr(23, draft=True), _open_pr(25, refusal="a fork's head")]
    result = agent_audit.backstop(REPO, now=_NOW)
    # With the lock unknown, no breach can be judged; a draft and an
    # outsider still can.
    assert _backstop_kinds(result) == [("read-failure", "the release lock"), ("draft-pr", "PR #23")]
    assert "HTTP 502" in result.findings[0].detail
    assert [o.number for o in result.outsiders] == [25]


def test_backstop_staleness_read_failure_is_a_read_failure(lock: FakeLock) -> None:
    lock.hold(health="broken", broken_stage="cut")
    lock.staleness = IssueReadError("could not read the state of the lock's tracking issue")
    result = agent_audit.backstop(REPO, now=_NOW)
    assert _backstop_kinds(result) == [("read-failure", "the release lock")]
    assert "tracking issue" in result.findings[0].detail


def test_backstop_pr_listing_failure_is_a_read_failure(lock: FakeLock) -> None:
    lock.prs = StatusError("could not list the open PRs into develop of o/r: HTTP 502")
    result = agent_audit.backstop(REPO, now=_NOW)
    assert _backstop_kinds(result) == [("read-failure", "the open PRs")]
    assert "HTTP 502" in result.findings[0].detail


def test_backstop_path_read_failure_is_a_read_failure_for_that_pr(lock: FakeLock) -> None:
    lock.prs = [_open_pr(21), _open_pr(22)]
    lock.accept_errors[21] = PRPathError("cannot read PR #21: HTTP 502")
    result = agent_audit.backstop(REPO, now=_NOW)
    assert _backstop_kinds(result) == [("read-failure", "PR #21"), ("invariant-breach", "PR #22")]
    assert "HTTP 502" in result.findings[0].detail


def test_backstop_lock_taken_between_reads_no_breach(lock: FakeLock) -> None:
    # A release takes the lock and disarms its PRs between the first read and
    # the listing: the second read sees the lock held, so no breach.
    lock.later = [LockState(sha=_LOCK_SHA, record=_lock_record(), error="")]
    lock.prs = [_open_pr(21), _open_pr(23, draft=True)]
    result = agent_audit.backstop(REPO, now=_NOW)
    assert _backstop_kinds(result) == [("draft-pr", "PR #23")]
    assert lock.reads == 2


def test_backstop_unreadable_lock_taken_between_reads_no_breach(lock: FakeLock) -> None:
    lock.later = [LockState(sha=_LOCK_SHA, record=None, error="the lock is not JSON")]
    lock.prs = [_open_pr(21)]
    assert agent_audit.backstop(REPO, now=_NOW).findings == []


def test_backstop_lock_free_at_both_reads_reports_breach(lock: FakeLock) -> None:
    lock.prs = [_open_pr(21), _open_pr(22, armed=True)]
    result = agent_audit.backstop(REPO, now=_NOW)
    assert _backstop_kinds(result) == [("invariant-breach", "PR #21")]
    assert lock.reads == 2


def test_backstop_second_lock_read_fails(lock: FakeLock) -> None:
    lock.later = [RefReadError("git ls-remote failed: HTTP 502")]
    lock.prs = [_open_pr(21), _open_pr(23, draft=True), _open_pr(25, refusal="a fork's head")]
    result = agent_audit.backstop(REPO, now=_NOW)
    # With the lock unknown at the second read, no breach is judged; a draft
    # and an outsider still are.
    assert _backstop_kinds(result) == [("read-failure", "the release lock"), ("draft-pr", "PR #23")]
    assert "HTTP 502" in result.findings[0].detail
    assert "again" in result.findings[0].detail
    assert [o.number for o in result.outsiders] == [25]


def test_backstop_held_at_first_read_reads_lock_once(lock: FakeLock) -> None:
    lock.hold()
    lock.prs = [_open_pr(21)]
    assert agent_audit.backstop(REPO, now=_NOW).findings == []
    assert lock.reads == 1


def test_cli_reports_backstop_findings_and_exits_1(
    origin: Origin,
    cli: Path,
    gh: FakeGitHub,
    gates: Gates,
    lock: FakeLock,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _mark(gh, origin)
    lock.prs = [_open_pr(21), _open_pr(25, refusal="a fork's head")]
    assert vrg_agent_audit.main(["--repo", REPO]) == 1
    out = capsys.readouterr().out
    assert "invariant-breach: o/r develop: PR #21:" in out
    assert "outsider-pr: o/r develop: PR #25: a fork's head\n" in out
    assert "o/r backstop: 1 finding(s); 1 outsider PR(s)\n" in out


def test_cli_outsider_prs_alone_exit_0(
    origin: Origin,
    cli: Path,
    gh: FakeGitHub,
    gates: Gates,
    lock: FakeLock,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _mark(gh, origin)
    lock.prs = [_open_pr(25, refusal="a fork's head")]
    assert vrg_agent_audit.main(["--repo", REPO]) == 0
    out = capsys.readouterr().out
    assert "outsider-pr: o/r develop: PR #25: a fork's head\n" in out
    assert "o/r backstop: 0 finding(s); 1 outsider PR(s)\n" in out


# --- the GitHub reads, one at a time -------------------------------------------------


class _Answer:
    def __init__(self, stdout: str, returncode: int = 0) -> None:
        self.stdout = stdout
        self.returncode = returncode


def _ref_answer(monkeypatch: pytest.MonkeyPatch, answer: object) -> None:
    def run(cmd: tuple[str, ...], *, is_answer: Any) -> object:
        assert cmd == ("gh", "api", "-i", "repos/o/r/git/ref/heads/vergil/agent-audit/develop")
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(github, "run_tolerating", run)


def test_read_marker_reads_the_ref(monkeypatch: pytest.MonkeyPatch) -> None:
    sha = "a" * 40
    body = f'{{"ref": "refs/heads/vergil/agent-audit/develop", "object": {{"sha": "{sha}"}}}}'
    _ref_answer(monkeypatch, _Answer(f"HTTP/2.0 200 OK\r\nX: y\r\n\r\n{body}"))
    assert agent_audit.read_marker(REPO, "develop") == sha


def test_read_marker_absent_is_none(monkeypatch: pytest.MonkeyPatch) -> None:
    _ref_answer(monkeypatch, _Answer("HTTP/2.0 404 Not Found\r\n\r\n{}", 1))
    assert agent_audit.read_marker(REPO, "develop") is None


@pytest.mark.parametrize(
    "answer",
    [
        _Answer("HTTP/2.0 200 OK\r\n\r\nnot json"),
        _Answer('HTTP/2.0 200 OK\r\n\r\n{"ref": "refs/heads/vergil/agent-audit/develop"}'),
        _Answer(
            'HTTP/2.0 200 OK\r\n\r\n{"ref": "refs/heads/vergil/agent-audit/develop-x",'
            f' "object": {{"sha": "{"a" * 40}"}}}}'
        ),
        github.GitHubAPIError(1, ("gh", "api"), "", "HTTP 502"),
    ],
)
def test_read_marker_failure_raises(monkeypatch: pytest.MonkeyPatch, answer: object) -> None:
    _ref_answer(monkeypatch, answer)
    with pytest.raises(agent_audit.AuditError, match="cannot read o/r branch"):
        agent_audit.read_marker(REPO, "develop")


def test_create_marker_failure_raises(origin: Origin, gh: FakeGitHub) -> None:
    agent_audit.create_marker(REPO, "develop", origin.tip("develop"))
    with pytest.raises(agent_audit.AuditError, match="Reference already exists"):
        agent_audit.create_marker(REPO, "develop", origin.tip("develop"))


def _rows(monkeypatch: pytest.MonkeyPatch, rows: list[object]) -> None:
    monkeypatch.setattr(github, "read_json_paginated", lambda endpoint, jq=None: rows)


def test_prs_of_a_commit_keep_merged_prs_into_the_branch(monkeypatch: pytest.MonkeyPatch) -> None:
    merge = "b" * 40
    _rows(
        monkeypatch,
        [
            {"number": 1, "merged_at": None, "merge_commit_sha": None, "base": "develop"},
            {"number": 2, "merged_at": "t", "merge_commit_sha": merge, "base": "main"},
            {"number": 3, "merged_at": "t", "merge_commit_sha": merge, "base": "develop"},
        ],
    )
    assert agent_audit._merged_prs_of(REPO, "develop", merge) == {3: merge}


@pytest.mark.parametrize(
    "row",
    [
        {"number": "1", "merged_at": "t", "merge_commit_sha": "b" * 40, "base": "develop"},
        {"number": 1, "merged_at": "t", "merge_commit_sha": None, "base": "develop"},
        "not a row",
    ],
)
def test_prs_of_a_commit_malformed_raises(monkeypatch: pytest.MonkeyPatch, row: object) -> None:
    _rows(monkeypatch, [row])
    with pytest.raises(agent_audit.AuditError, match="cannot read the PRs"):
        agent_audit._merged_prs_of(REPO, "develop", "b" * 40)


def test_timeline_event_without_a_name_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    _rows(monkeypatch, [{"actor": HUMAN, "has_actor": True}])
    with pytest.raises(agent_audit.AuditError, match="an event has no name"):
        agent_audit._read_timeline(REPO, 11, on_path=False)


def test_timeline_reads_a_reviews_user(monkeypatch: pytest.MonkeyPatch) -> None:
    _rows(monkeypatch, [{"event": "reviewed", "user": AGENT, "has_user": True}])
    timeline = agent_audit._read_timeline(REPO, 11, on_path=False)
    assert timeline.actors == (trust.Identity("human-vergil-user[bot]", "Bot"),)
    assert timeline.mergers == ()


@pytest.mark.parametrize(
    "answer",
    [
        {"number": 11, "merged": False, "html_url": "u", "merge_commit_sha": "c" * 40},
        {"number": 12, "merged": True, "html_url": "u", "merge_commit_sha": "c" * 40},
        {"number": 11, "merged": True, "html_url": None, "merge_commit_sha": "c" * 40},
        ["not", "a", "PR"],
    ],
)
def test_read_pull_malformed_raises(monkeypatch: pytest.MonkeyPatch, answer: object) -> None:
    monkeypatch.setattr(github, "read_json", lambda *args: answer)
    with pytest.raises(agent_audit.AuditError, match="cannot read o/r PR #11"):
        agent_audit._read_pull(REPO, 11)


def test_read_pull_bad_json_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    def bad(*args: str) -> object:
        raise ValueError("Expecting value")

    monkeypatch.setattr(github, "read_json", bad)
    with pytest.raises(agent_audit.AuditError, match="Expecting value"):
        agent_audit._read_pull(REPO, 11)


def test_pr_body_read_failure_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(repo: str, number: int, **_: object) -> object:
        raise trust.TrustReadError("read_issue o/r#11", "truncated")

    monkeypatch.setattr(trust, "read_issue", fail)
    with pytest.raises(agent_audit.AuditError, match="cannot read the body"):
        agent_audit._task_refs(REPO, 11, AUTHORS)


# --- the rest of the audit's failure paths ---------------------------------------------


def test_marker_disagreeing_with_git_is_a_read_failure(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mark(gh, origin)
    real = gh.read_ref
    monkeypatch.setattr(
        agent_audit,
        "_read_ref",
        lambda repo, branch: "d" * 40 if branch.startswith("vergil/") else real(repo, branch),
    )
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert _kinds(results) == ["read-failure", "read-failure"]
    assert gh.writes == []


def test_git_failure_is_a_read_failure(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mark(gh, origin)

    def broken(*args: object, **kwargs: object) -> bool:
        raise subprocess.CalledProcessError(128, ("git", "merge-base"), "", "fatal")

    monkeypatch.setattr(agent_audit.git, "is_ancestor", broken)
    assert _kinds(agent_audit.audit(clone, REPO, AUTHORS)) == ["read-failure", "read-failure"]


def test_commit_merging_several_prs_is_a_read_failure(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates
) -> None:
    _mark(gh, origin)
    pr = _squash_pr(gh, origin, 11, {"b.txt": "b\n"})
    gh.add(PR(12, pr.merge_commit, pr.commits, author=AGENT, merged_by=AGENT), merger=AGENT)
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert _kinds(results) == ["read-failure"]
    assert "several PRs" in results[0].findings[0].detail


def test_direct_push_before_a_landing_is_a_finding(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates
) -> None:
    _mark(gh, origin)
    _git(origin.work, "checkout", "-q", "develop")
    direct = origin.commit({"d.txt": "d\n"}, "direct push")
    _git(origin.work, "push", "-q", "origin", "develop")
    _git(origin.work, "fetch", "-q", "origin")
    pr = _squash_pr(gh, origin, 11, {"b.txt": "b\n"})
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert [(f.kind, f.subject) for f in results[0].findings] == [("no-pr", direct[:12])]
    assert [call["base"] for call in gates.calls] == [direct]
    assert gh.refs["vergil/agent-audit/develop"] == pr.merge_commit


def test_merge_commit_mismatch_is_a_read_failure(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates
) -> None:
    _mark(gh, origin)
    pr = _squash_pr(gh, origin, 11, {"b.txt": "b\n"})
    pr.pull["merge_commit_sha"] = "e" * 40
    assert _kinds(agent_audit.audit(clone, REPO, AUTHORS)) == ["read-failure"]


def test_provenance_read_failure_is_a_read_failure(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mark(gh, origin)
    _squash_pr(gh, origin, 11, {"b.txt": "b\n"})

    def fail(pr: str) -> object:
        raise subprocess.CalledProcessError(1, ("gh",), "", "HTTP 502")

    monkeypatch.setattr(pr_provenance, "check_pr", fail)
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert _kinds(results) == ["read-failure"]
    assert "provenance" in results[0].findings[0].detail


def test_missing_pull_ref_is_a_read_failure(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates
) -> None:
    _mark(gh, origin)
    pr = _squash_pr(gh, origin, 11, {"b.txt": "b\n"})
    _git(origin.bare, "update-ref", "-d", "refs/pull/11/head")
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert _kinds(results) == ["read-failure"]
    assert "refs/pull/11/head" in results[0].findings[0].detail
    assert gh.refs["vergil/agent-audit/develop"] != pr.merge_commit


# -- the audit's fetch and its ref-lock race (#5457) -------------------------

_RACE_NEW = "008583f35026556afdb9f1468b7eda56d187e6f9"
_RACE_OLD = "3111ea2754d0e73fba8aaee3ddd771f07a9f7b89"
_RACE_LINE = (
    "error: cannot lock ref 'refs/remotes/origin/main': "
    f"is at {_RACE_NEW} but expected {_RACE_OLD}\n"
)
_FETCH_SHA = "b" * 40


def _audit_fetch_fake(
    fetches: list[subprocess.CompletedProcess[str]],
) -> tuple[Any, list[tuple[str, ...]]]:
    """A ``subprocess.run`` stand-in: each ``fetch`` pops the next result; rev-parse gives a sha."""
    pending = list(fetches)
    calls: list[tuple[str, ...]] = []

    def run(argv: tuple[str, ...], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(tuple(argv))
        if "fetch" in argv:
            result = pending.pop(0)
            if kwargs.get("check") and result.returncode:
                raise subprocess.CalledProcessError(
                    result.returncode, argv, output=result.stdout, stderr=result.stderr
                )
            return result
        return subprocess.CompletedProcess(argv, 0, stdout=f"{_FETCH_SHA}\n", stderr="")

    return run, calls


def test_audit_fetch_lock_race_is_retried_and_clears(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    race = subprocess.CompletedProcess((), 1, stdout="", stderr=_RACE_LINE)
    done = subprocess.CompletedProcess((), 0, stdout="", stderr="")
    fake, calls = _audit_fetch_fake([race, done])
    with (
        patch("vergil_tooling.lib.git.github.get_installation_token", return_value=None),
        patch("vergil_tooling.lib.git.subprocess.run", side_effect=fake),
        patch("vergil_tooling.lib.git.time.sleep") as m_sleep,
    ):
        assert agent_audit._fetch(tmp_path, "refs/heads/main", "refs/x/main") == _FETCH_SHA
    assert sum("fetch" in call for call in calls) == 2
    assert m_sleep.call_count == 1
    assert "ref-lock race" in capsys.readouterr().err


def test_audit_fetch_lock_race_that_persists_raises_audit_error(tmp_path: Path) -> None:
    race = subprocess.CompletedProcess((), 1, stdout="", stderr=_RACE_LINE)
    fake, calls = _audit_fetch_fake([race] * (git.LOCK_RACE_RETRIES + 1))
    with (
        patch("vergil_tooling.lib.git.github.get_installation_token", return_value=None),
        patch("vergil_tooling.lib.git.subprocess.run", side_effect=fake),
        patch("vergil_tooling.lib.git.time.sleep") as m_sleep,
        pytest.raises(
            agent_audit.AuditError,
            match=r"git fetch --no-tags --quiet origin \+refs/heads/main:refs/x/main failed",
        ),
    ):
        agent_audit._fetch(tmp_path, "refs/heads/main", "refs/x/main")
    assert sum("fetch" in call for call in calls) == git.LOCK_RACE_RETRIES + 1
    assert m_sleep.call_count == git.LOCK_RACE_RETRIES


# --- the design-source check (epic vergil-project/.github#1919, spec §5.5) ---------------

_EPIC = "epics/12-a"
_SPEC = f"{_EPIC}/spec.md"
_PLAN = f"{_EPIC}/plan.md"
_EVO = "## Evolution during execution"
_STEPS = "".join(f"step {n}\n" for n in range(1, 21))
# Two edits far enough apart to merge cleanly when one lands after the other.
_HEAD_EDIT = _STEPS.replace("step 1\n", "step one\n", 1)
_TAIL_EDIT = _STEPS.replace("step 20\n", "step twenty\n", 1)


@dataclass
class Design:
    """The epic's state and approvals the audit reads, by epic number."""

    closed: dict[int, str] = field(default_factory=dict)
    approved: dict[int, list[ApprovedChange]] = field(default_factory=dict)
    closed_error: Exception | None = None
    approval_error: Exception | None = None
    epic_reads: list[int] = field(default_factory=list)
    approval_reads: list[str] = field(default_factory=list)


@pytest.fixture
def design(monkeypatch: pytest.MonkeyPatch) -> Design:
    fake = Design()

    def closed_at(ref: epics.IssueRef) -> str:
        assert (ref.owner, ref.repo) == ("o", "r")
        fake.epic_reads.append(ref.number)
        if fake.closed_error is not None:
            raise fake.closed_error
        return fake.closed.get(ref.number, "")

    def approvals(epic_ref: str, *, authors: TrustedAuthors) -> list[ApprovedChange]:
        fake.approval_reads.append(epic_ref)
        if fake.approval_error is not None:
            raise fake.approval_error
        return list(fake.approved.get(int(epic_ref.rsplit("#", 1)[1]), []))

    monkeypatch.setattr(epics, "issue_closed_at", closed_at)
    monkeypatch.setattr(design_approval, "approvals", approvals)
    return fake


def _publish_epic(origin: Origin) -> None:
    origin.commit({_SPEC: "# Spec\n", _PLAN: _STEPS}, "publish epic 12")
    _git(origin.work, "push", "-q", "origin", "develop")


def _pr_head(origin: Origin, number: int, files: dict[str, str], *, onto: str = "develop") -> None:
    """Branch PR *number* off *onto* with a commit of *files*, and publish its head; no landing."""
    _git(origin.work, "checkout", "-q", "-B", f"pr{number}", f"origin/{onto}")
    origin.commit(files, f"pr {number}")
    _git(origin.work, "push", "-q", "-f", "origin", f"HEAD:refs/pull/{number}/head")


def _land(
    gh: FakeGitHub,
    origin: Origin,
    number: int,
    *,
    base: str = "develop",
    author: dict[str, str] | None = AGENT,
    merger: dict[str, str] | None = AGENT,
) -> PR:
    """Squash-merge the head of PR *number* into *base*, as GitHub does."""
    _git(origin.work, "checkout", "-q", "-B", base, f"origin/{base}")
    _git(origin.work, "merge", "-q", "--squash", f"pr{number}")
    _git(origin.work, "commit", "-q", "-m", f"squash {number}")
    _git(origin.work, "push", "-q", "origin", base)
    _git(origin.work, "fetch", "-q", "origin")
    merge = _git(origin.work, "rev-parse", "HEAD")
    return gh.add(
        PR(number, merge, (merge,), author=author, merged_by=merger, base=base), merger=merger
    )


def _blob(origin: Origin, rev: str, path: str) -> str:
    return _git(origin.bare, "rev-parse", f"{rev}:{path}")


def _plan_change(origin: Origin, base_rev: str, head_rev: str) -> ApprovedChange:
    """The approval of a plan modify from *base_rev*'s blob to *head_rev*'s, by exact blobs."""
    base = _blob(origin, base_rev, _PLAN)
    head = _blob(origin, head_rev, _PLAN)
    return ApprovedChange("modify", _PLAN, None, base, head)


def _design_findings(results: list[agent_audit.BranchAudit]) -> list[tuple[str, str, str]]:
    return [(f.kind, f.subject, f.detail) for r in results for f in r.findings]


def test_audit_reports_unapproved_design_change(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates, design: Design
) -> None:
    _publish_epic(origin)
    _mark(gh, origin)
    _pr_head(origin, 11, {_PLAN: _TAIL_EDIT})
    _land(gh, origin, 11)
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert _design_findings(results) == [
        (
            "unapproved-design-change",
            "PR #11",
            f"modify {_PLAN} of epic #12 merged with no matching approval",
        )
    ]
    assert design.epic_reads == [12]
    assert gh.refs["vergil/agent-audit/develop"] == origin.tip("develop")


def test_audit_base_moved_on_same_plan(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates, design: Design
) -> None:
    _publish_epic(origin)
    base = origin.tip("develop")
    _mark(gh, origin)
    # Both PRs branch from the same plan; PR 12 lands first and changes the plan on develop.
    _pr_head(origin, 11, {_PLAN: _TAIL_EDIT})
    _pr_head(origin, 12, {_PLAN: _HEAD_EDIT})
    _land(gh, origin, 12)
    _land(gh, origin, 11)
    # The guard judges each PR from the merge base (the plan it branched from),
    # so each is approved by the blobs at that base and at its own head.
    design.approved[12] = [
        _plan_change(origin, base, "refs/pull/11/head"),
        _plan_change(origin, base, "refs/pull/12/head"),
    ]
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert _design_findings(results) == []
    assert gh.refs["vergil/agent-audit/develop"] == origin.tip("develop")


def test_audit_reports_unapproved_new_directory(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates, design: Design
) -> None:
    _publish_epic(origin)
    _mark(gh, origin)
    _pr_head(origin, 11, {"epics/12-b/spec.md": "# Spec b\n"})
    _land(gh, origin, 11)
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert _design_findings(results) == [
        (
            "unapproved-design-change",
            "PR #11",
            "add epics/12-b/spec.md of epic #12 merged with no matching approval",
        )
    ]


def test_audit_reports_unapproved_rename_between_design_sources(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates, design: Design
) -> None:
    _publish_epic(origin)
    _mark(gh, origin)
    _git(origin.work, "checkout", "-q", "-B", "pr11", "origin/develop")
    (origin.work / "epics" / "12-b").mkdir(parents=True)
    _git(origin.work, "mv", _PLAN, "epics/12-b/plan.md")
    _git(origin.work, "commit", "-q", "-m", "move plan")
    _git(origin.work, "push", "-q", "-f", "origin", "HEAD:refs/pull/11/head")
    _land(gh, origin, 11)
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert _design_findings(results) == [
        (
            "unapproved-design-change",
            "PR #11",
            f"rename {_PLAN} to epics/12-b/plan.md of epic #12 merged with no matching approval",
        )
    ]


def test_audit_passes_approved_and_evolution_only_merges(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates, design: Design
) -> None:
    _publish_epic(origin)
    _mark(gh, origin)
    base = origin.tip("develop")
    _pr_head(origin, 11, {_PLAN: _TAIL_EDIT})
    design.approved[12] = [_plan_change(origin, base, "refs/pull/11/head")]
    _land(gh, origin, 11)
    _pr_head(origin, 13, {_PLAN: f"{_TAIL_EDIT}\n{_EVO}\n\n- one\n"})
    _land(gh, origin, 13)
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert _design_findings(results) == []
    assert design.approval_reads == ["o/r#12"]
    assert gh.refs["vergil/agent-audit/develop"] == origin.tip("develop")


def test_audit_epic_closed_after_the_merge_is_judged(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates, design: Design
) -> None:
    _publish_epic(origin)
    _mark(gh, origin)
    _pr_head(origin, 11, {_PLAN: _TAIL_EDIT})
    _land(gh, origin, 11)
    design.closed[12] = _AFTER_MERGE
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert _kinds(results) == ["unapproved-design-change"]


def test_audit_epic_closed_before_the_merge_is_not_judged(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates, design: Design
) -> None:
    _publish_epic(origin)
    _mark(gh, origin)
    _pr_head(origin, 11, {_PLAN: _TAIL_EDIT})
    _land(gh, origin, 11)
    design.closed[12] = "2026-11-22T09:00:00Z"
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert _kinds(results) == []
    assert design.approval_reads == []


def test_merge_into_main_is_not_judged(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates, design: Design
) -> None:
    _publish_epic(origin)
    _git(origin.work, "push", "-q", "-f", "origin", "develop:main")
    _mark(gh, origin)
    _pr_head(origin, 11, {_PLAN: _TAIL_EDIT}, onto="main")
    _land(gh, origin, 11, base="main", author=HUMAN, merger=HUMAN)
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert _kinds(results) == []
    assert design.epic_reads == []
    assert design.approval_reads == []


def test_non_epic_merge_reads_nothing_for_the_design_check(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates, design: Design
) -> None:
    _mark(gh, origin)
    _squash_pr(gh, origin, 11, {"b.txt": "b\n"})
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert _kinds(results) == []
    assert design.epic_reads == []
    assert design.approval_reads == []


@pytest.mark.parametrize("failing", ["closed_error", "approval_error"])
def test_audit_read_failure_is_error(
    origin: Origin, clone: Path, gh: FakeGitHub, gates: Gates, design: Design, failing: str
) -> None:
    _publish_epic(origin)
    _mark(gh, origin)
    marker = gh.refs["vergil/agent-audit/develop"]
    _pr_head(origin, 11, {_PLAN: _TAIL_EDIT})
    _land(gh, origin, 11)
    setattr(design, failing, github.GitHubAPIError(1, ("gh", "api"), "", "boom"))
    results = agent_audit.audit(clone, REPO, AUTHORS)
    assert [f.kind for r in results for f in r.findings] == ["read-failure"]
    assert "PR #11" in results[0].findings[0].detail
    assert gh.refs["vergil/agent-audit/develop"] == marker
