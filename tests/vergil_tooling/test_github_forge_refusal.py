"""GitHub item operations refused in a forge clone (issue vergil-project/vergil-tooling#5931).

These run real git in clones whose ``origin`` is, or is not, on the local forge.
A ``gh`` subprocess is never allowed to run: the recorder below fails the test
if one does, so a refusal that fires late would show as a failure.
"""

from __future__ import annotations

import importlib
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from tests.vergil_tooling import forgejo_fake
from vergil_tooling.lib import checkpoint, gh_version, github, issue_body, retry, trust
from vergil_tooling.lib.forgejo.client import ForgeCredentialError, ForgejoClient

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence

_FORGE = "http://forge.home.arpa:3300/"
_FORGE_ORIGIN_URL = f"{_FORGE}vergil-project/vergil-tooling.git"
_GITHUB_URL = "https://github.com/vergil-project/vergil-tooling.git"
_REAL_RUN = subprocess.run
_REPO = "vergil-project/vergil-tooling"

# The tools with a forge path (the trust layer, the issue body writes): they run in a
# forge clone through the forge, and are refused only if they reach GitHub.
_FORGE_PATH_TOOLS = ("vrg-issue-read", "vrg-checkpoint")

# Every tool the issue names as a GitHub item tool with no forge path yet, refused in a forge clone.
_REFUSED_TOOLS = (
    "vrg-epic-create",
    "vrg-epic-link",
    "vrg-epic-move",
    "vrg-epic-rollup",
    "vrg-epic-docs",
    "vrg-adhoc-epic",
    "vrg-issue-create",
    "vrg-intake-create",
    "vrg-intake-route",
    "vrg-queue",
    "vrg-ensure-label",
    "vrg-roadmap",
    "vrg-non-review-item",
    "vrg-ruling",
    "vrg-ruling-reply",
    "vrg-scope-change",
    "vrg-design-round",
    "vrg-pr-review-comments",
    "vrg-activity-log",
    "vrg-branch-sweep",
    "vrg-release-group",
    "vrg-security-record",
)

# The refused tools with a tool-specific message (spec section 7.3 and 7.11, G13).
_SPECIFIC_MESSAGE_WORDING = {
    "vrg-security-record": (
        "labelled `security`",
        "vrg-forge-issue create --label security",
        "is not rebuilt on the forge",
    ),
    "vrg-release-group": ("GitHub-only", "releases are the human's", "run it from a GitHub clone"),
}

# Refused tools whose first read is the trust layer's, which takes the forge path in a
# forge clone: they reach no GitHub call before that read, so the refusal fires only if
# and when they call GitHub. Their test checks the read goes to the forge, not GitHub.
_TRUST_FIRST_TOOLS = ("vrg-intake-route", "vrg-non-review-item", "vrg-ruling", "vrg-design-round")
# Refused tools that name their refusal before any GitHub call (their own tests check it):
# vrg-epic-docs refuses at the top of its main, so the GitHub refusal here never fires for it.
_NAMED_REFUSAL_TOOLS = ("vrg-epic-docs",)
# vrg-security-record refuses first in main, for every subcommand, so it has its own
# per-subcommand tests below rather than the single-argv call-first test.
_SECURITY_RECORD_TOOLS = ("vrg-security-record",)
_CALL_FIRST_TOOLS = tuple(
    tool
    for tool in _REFUSED_TOOLS
    if tool not in _TRUST_FIRST_TOOLS
    and tool not in _NAMED_REFUSAL_TOOLS
    and tool not in _SECURITY_RECORD_TOOLS
)

# The release-time tools that read GitHub on purpose. vrg-release-group is refused
# (a GitHub-only coordinated release group, spec section 7.11 G13), not allowed.
_ALLOWED_TOOLS = (
    "vrg-release",
    "vrg-release-lock",
    "vrg-release-record",
    "vrg-release-validate-inputs",
    "vrg-ci-evidence",
    "vrg-docs-stage",
)

# Near misses and other tools: refused in a forge clone.
_NEAR_MISS_TOOLS = ("vrg-releasefoo", "vrg-gh", "vrg-submit-pr")

# Tools that run only under one identity mode, and those that refuse without a terminal
# (their confirmation prompt) before any GitHub call. The test supplies each.
_IDENTITY_MODE = {"vrg-ruling": "user"}
_NEEDS_TERMINAL = frozenset({"vrg-ruling-reply", "vrg-scope-change"})

# A minimal valid argv per tool in _REFUSED_TOOLS, so each one parses and reaches
# its first GitHub call. The refusal must fire there, before any gh runs.
_TOOL_ARGV: dict[str, list[str]] = {
    "vrg-epic-create": ["--title", "Epic"],
    "vrg-epic-link": ["--epic", f"{_REPO}#1", "--task", f"{_REPO}#2"],
    "vrg-epic-move": ["--task", f"{_REPO}#2", "--epic", f"{_REPO}#1"],
    "vrg-epic-rollup": ["--task", f"{_REPO}#2"],
    "vrg-epic-docs": ["set", "--epic", f"{_REPO}#1"],
    "vrg-adhoc-epic": ["ensure", "--repo", _REPO],
    "vrg-issue-create": ["--epic", f"{_REPO}#1", "--title", "Issue"],
    "vrg-intake-create": ["--title", "Item", "--repo", _REPO],
    "vrg-intake-route": [f"{_REPO}#1", "drop", "--reason", "x"],
    "vrg-queue": ["intake"],
    "vrg-ensure-label": ["--repo", _REPO, "--label", "x", "--color", "ffffff"],
    "vrg-roadmap": [],
    "vrg-non-review-item": ["next-id", "--issue", f"{_REPO}#1"],
    "vrg-ruling": ["read", "--issue", f"{_REPO}#1", "--request", "1"],
    "vrg-ruling-reply": ["--issue", f"{_REPO}#1", "--request", "1", "--response-text", "x"],
    "vrg-scope-change": ["--issue", f"{_REPO}#1", "--text", "x"],
    "vrg-design-round": ["orphans", "--issue", f"{_REPO}#1", "--epic", "1", "--worktree", "."],
    "vrg-pr-review-comments": ["--repo", _REPO, "--pr", "1"],
    "vrg-activity-log": ["--org", "vergil-project"],
    "vrg-branch-sweep": ["--repo", _REPO],
    "vrg-release-group": ["list", "--epic", f"{_REPO}#1"],
}

# A minimal valid argv per vrg-security-record subcommand. The refusal fires in main,
# before any file is read or any subcommand runs, so the paths need not exist.
_SECURITY_RECORD_ARGV: dict[str, list[str]] = {
    "create": [
        "create",
        "--repo",
        _REPO,
        "--title",
        "A neutral title",
        "--body-file",
        "body.md",
        "--details-file",
        "details.md",
        "--severity",
        "low",
    ],
    "list": ["list"],
    "show": ["show", f"{_REPO}#1"],
    "close": ["close", "GHSA-aaaa-bbbb-cccc", "--reason", "x"],
    "note": ["note", "GHSA-aaaa-bbbb-cccc", "--file", "note.md"],
    "retarget": [
        "retarget",
        "GHSA-aaaa-bbbb-cccc",
        "--from",
        f"{_REPO}#1",
        "--to",
        f"{_REPO}#2",
    ],
    "sync": ["sync"],
}


def _git(repo: Path, *args: str) -> None:
    _REAL_RUN(("git", *args), cwd=repo, check=True, capture_output=True, text=True)


def _clone(root: Path, origin: str | None, extra: dict[str, str] | None = None) -> Path:
    """A git repository with the given ``origin`` (none when *origin* is None) and remotes."""
    repo = root / "clone"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "develop")
    if origin is not None:
        _git(repo, "remote", "add", "origin", origin)
    for name, url in (extra or {}).items():
        _git(repo, "remote", "add", name, url)
    return repo


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A HOME holding the vergil config directory, with a gitconfig that rewrites nothing."""
    (tmp_path / "gitconfig").write_text("")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    home = tmp_path / "home"
    (home / ".config" / "vergil").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: home)
    return home


def _record_forge_file(home: Path, text: str = _FORGE + "\n") -> None:
    (home / ".config" / "vergil" / "services-forge-origin").write_text(text)


@pytest.fixture
def trusted(home: Path) -> None:
    """A trusted-authors file, so a tool reads its trust configuration and reaches GitHub."""
    (home / ".config" / "vergil" / "trusted-authors.toml").write_text(
        'human = ["human"]\n'
        'agents = ["vergil-user", "human-vergil-user"]\n'
        "\n"
        "[orgs.vergil-project]\n"
        'automation_app = "vergil-automation"\n'
    )


@pytest.fixture
def forge_clone(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The cwd: a clone whose ``origin`` is on the local forge, on a machine with a forge."""
    _record_forge_file(home)
    repo = _clone(tmp_path, _FORGE_ORIGIN_URL)
    monkeypatch.chdir(repo)
    return repo


@pytest.fixture
def spawned(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Every subprocess the test runs. Only ``git`` may run; any other fails the test."""
    calls: list[list[str]] = []

    def recorder(
        args: Sequence[str], *rest: Any, **kwargs: Any
    ) -> subprocess.CompletedProcess[Any]:
        argv = [str(a) for a in args]
        calls.append(argv)
        if argv[0] != "git":
            msg = f"a non-git subprocess ran where the forge refusal must fire: {argv}"
            raise AssertionError(msg)
        return _REAL_RUN(args, *rest, **kwargs)

    monkeypatch.setattr(subprocess, "run", recorder)
    return calls


def _gh_calls(calls: list[list[str]]) -> list[list[str]]:
    return [c for c in calls if c and c[0] == "gh"]


def _set_tool(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    monkeypatch.setattr(sys, "argv", [name])


def _entry_points() -> dict[str, Callable[[], object]]:
    """Each lib/github call that reaches GitHub, called with a plausible argument.

    ``target_org`` is not here: it makes no GitHub call, so a forge-aware path inside
    it is not refused (see :func:`test_target_org_alone_is_not_refused_in_a_forge_clone`).
    """
    return {
        "_gh_env": lambda: github._gh_env(),
        "run": lambda: github.run("issue", "list"),
        "graphql": lambda: github.graphql("query { viewer { login } }"),
        "read_output": lambda: github.read_output("issue", "view", "1"),
        "read_json": lambda: github.read_json("issue", "view", "1"),
    }


# -- a forge clone refuses every GitHub item entry point -----------------------


@pytest.mark.parametrize("entry", sorted(_entry_points()))
def test_forge_clone_refuses_each_entry_point_before_any_gh_runs(
    forge_clone: Path,
    spawned: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
    entry: str,
) -> None:
    _set_tool(monkeypatch, "vrg-ruling")
    with pytest.raises(github.ForgeCloneError) as exc:
        _entry_points()[entry]()
    assert "vrg-forge-issue" in str(exc.value.code)
    assert "vrg-forge-pr" in str(exc.value.code)
    assert str(exc.value.code).startswith("ERROR: vrg-ruling: ")
    assert _gh_calls(spawned) == []


def test_forge_clone_refusal_is_a_system_exit_not_an_exception(
    forge_clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A caller's ``except Exception`` cannot swallow it: no silent failure."""
    _set_tool(monkeypatch, "vrg-issue-read")
    with pytest.raises(SystemExit) as exc:
        github.read_output("issue", "view", "1")
    assert not isinstance(exc.value, Exception)
    assert isinstance(exc.value, github.ForgeCloneError)


def test_forge_clone_refusal_with_no_tool_name_says_this_tool(
    forge_clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_tool(monkeypatch, "")
    with pytest.raises(github.ForgeCloneError) as exc:
        github.refuse_in_forge_clone()
    assert str(exc.value.code).startswith("ERROR: this tool: ")


def test_target_org_alone_is_not_refused_in_a_forge_clone(
    forge_clone: Path, spawned: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Entering a target_org context makes no GitHub call, so a forge path inside it runs."""
    _set_tool(monkeypatch, "vrg-checkpoint")
    with github.target_org("vergil-project"):
        assert github._target_org.get() == "vergil-project"
    assert _gh_calls(spawned) == []


def test_gh_call_inside_target_org_is_refused_in_a_forge_clone(
    forge_clone: Path, spawned: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The refusal fires at the first GitHub call made within the target_org block."""
    _set_tool(monkeypatch, "vrg-epic-create")
    with pytest.raises(github.ForgeCloneError) as exc, github.target_org("vergil-project"):
        github.run("issue", "list")
    assert str(exc.value.code).startswith("ERROR: vrg-epic-create: ")
    assert _gh_calls(spawned) == []


# -- a GitHub clone, a non-repository and a machine with no forge work as before -


def test_github_clone_is_not_refused(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spawned: list[list[str]]
) -> None:
    _record_forge_file(home)
    repo = _clone(tmp_path, _GITHUB_URL)
    monkeypatch.chdir(repo)
    _set_tool(monkeypatch, "vrg-ruling")
    monkeypatch.setattr(github, "get_installation_token", lambda *_a, **_k: "tok")
    assert github.refuse_in_forge_clone() is None
    with github.target_org("vergil-project"):
        assert github._target_org.get() == "vergil-project"
    env = github._gh_env()
    assert env is not None
    assert env["GH_TOKEN"] == "tok"  # noqa: S105


def test_directory_that_is_no_repository_is_not_refused(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spawned: list[list[str]]
) -> None:
    _record_forge_file(home)
    plain = tmp_path / "plain"
    plain.mkdir()
    monkeypatch.chdir(plain)
    _set_tool(monkeypatch, "vrg-ruling")
    assert github.refuse_in_forge_clone() is None
    assert _gh_calls(spawned) == []


def test_machine_with_no_forge_origin_file_refuses_nothing_and_spawns_nothing(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spawned: list[list[str]]
) -> None:
    repo = _clone(tmp_path, _FORGE_ORIGIN_URL)
    monkeypatch.chdir(repo)
    _set_tool(monkeypatch, "vrg-ruling")
    assert github.refuse_in_forge_clone() is None
    assert spawned == []


def test_github_origin_beside_a_forge_remote_is_not_refused(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A forge file alone does not make a GitHub origin a forge clone."""
    _record_forge_file(home)
    monkeypatch.chdir(_clone(tmp_path, _GITHUB_URL, {"forge": _FORGE_ORIGIN_URL}))
    _set_tool(monkeypatch, "vrg-ruling")
    assert github.refuse_in_forge_clone() is None


# -- only origin counts: a github remote beside a forge origin is still refused -


def test_forge_origin_with_a_github_remote_beside_it_is_refused(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spawned: list[list[str]]
) -> None:
    _record_forge_file(home)
    repo = _clone(tmp_path, _FORGE_ORIGIN_URL, {"github": _GITHUB_URL})
    monkeypatch.chdir(repo)
    _set_tool(monkeypatch, "vrg-activity-log")
    with pytest.raises(github.ForgeCloneError):
        github.refuse_in_forge_clone()
    assert _gh_calls(spawned) == []


# -- the allow-list ------------------------------------------------------------


@pytest.mark.parametrize("tool", _ALLOWED_TOOLS)
def test_allow_list_names_are_allowed(tool: str) -> None:
    assert github.forge_clone_allows(tool) is True


@pytest.mark.parametrize("tool", _REFUSED_TOOLS + _NEAR_MISS_TOOLS)
def test_refused_names_are_not_allowed(tool: str) -> None:
    assert github.forge_clone_allows(tool) is False


@pytest.mark.parametrize("tool", _ALLOWED_TOOLS)
def test_allowed_tool_passes_refusal_in_a_forge_clone(
    forge_clone: Path, monkeypatch: pytest.MonkeyPatch, tool: str
) -> None:
    _set_tool(monkeypatch, tool)
    assert github.refuse_in_forge_clone() is None


@pytest.mark.parametrize("tool", _REFUSED_TOOLS + _NEAR_MISS_TOOLS)
def test_refused_tool_is_refused_in_a_forge_clone(
    forge_clone: Path, monkeypatch: pytest.MonkeyPatch, tool: str
) -> None:
    _set_tool(monkeypatch, tool)
    with pytest.raises(github.ForgeCloneError) as exc:
        github.refuse_in_forge_clone()
    assert str(exc.value.code).startswith(f"ERROR: {tool}: ")


def test_allowed_tool_reaches_the_installation_token_in_a_forge_clone(
    forge_clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_tool(monkeypatch, "vrg-release")
    monkeypatch.setattr(github, "get_installation_token", lambda *_a, **_k: "tok")
    env = github._gh_env()
    assert env is not None
    assert env["GH_TOKEN"] == "tok"  # noqa: S105


# -- calling_tool normalization ------------------------------------------------


@pytest.mark.parametrize(
    ("argv0", "expected"),
    [
        ("/x/vrg_release.py", "vrg-release"),
        ("/x/vrg-ruling", "vrg-ruling"),
        ("vrg_release", "vrg-release"),
        ("", ""),
    ],
)
def test_calling_tool_names_the_running_tool(
    monkeypatch: pytest.MonkeyPatch, argv0: str, expected: str
) -> None:
    _set_tool(monkeypatch, argv0)
    assert github.calling_tool() == expected


# -- per-tool acceptance -------------------------------------------------------


@pytest.mark.parametrize("tool", _CALL_FIRST_TOOLS)
def test_tool_refuses_in_a_forge_clone_naming_the_forge_tools(
    forge_clone: Path,
    trusted: None,
    spawned: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
    tool: str,
) -> None:
    """Each tool's ``main``, run in a forge clone, exits through the refusal and runs no gh."""
    module = importlib.import_module(f"vergil_tooling.bin.{tool.replace('-', '_')}")
    _set_tool(monkeypatch, tool)
    if tool in _IDENTITY_MODE:
        monkeypatch.setenv("VRG_IDENTITY_MODE", _IDENTITY_MODE[tool])
    if tool in _NEEDS_TERMINAL:
        monkeypatch.setattr(module, "_is_interactive", lambda: True)
    with pytest.raises(github.ForgeCloneError) as exc:
        module.main(_TOOL_ARGV[tool])
    message = str(exc.value.code)
    assert message.startswith(f"ERROR: {tool}: ")
    assert "vrg-forge-issue" in message
    assert "vrg-forge-pr" in message
    assert _gh_calls(spawned) == []


@pytest.mark.parametrize("tool", _TRUST_FIRST_TOOLS)
def test_trust_first_tool_reads_the_forge_not_github_in_a_forge_clone(
    forge_clone: Path,
    trusted: None,
    spawned: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
    tool: str,
) -> None:
    """The trust layer's first read goes to the forge: no refusal there, and no gh runs."""
    module = importlib.import_module(f"vergil_tooling.bin.{tool.replace('-', '_')}")
    _set_tool(monkeypatch, tool)
    if tool in _IDENTITY_MODE:
        monkeypatch.setenv("VRG_IDENTITY_MODE", _IDENTITY_MODE[tool])
    if tool in _NEEDS_TERMINAL:
        monkeypatch.setattr(module, "_is_interactive", lambda: True)
    forge_reads: list[str] = []

    def forge_client() -> ForgejoClient:
        forge_reads.append(tool)
        msg = "no forge token in this test"
        raise ForgeCredentialError(msg)

    monkeypatch.setattr(trust, "forge_client", forge_client)
    module.main(_TOOL_ARGV[tool])
    assert forge_reads
    assert _gh_calls(spawned) == []


# -- the forge-path tools run in a forge clone through the forge ---------------

_FORGE_SLUG = f"{forgejo_fake.OWNER}/{forgejo_fake.REPO}"
_FORGE_ARGV: dict[str, list[str]] = {
    "vrg-issue-read": [f"{_FORGE_SLUG}#1"],
    "vrg-checkpoint": ["status", "--workflow", "epic-create", f"{_FORGE_SLUG}#1"],
}


@pytest.fixture
def forge_served(
    forge_clone: Path, trusted: None, monkeypatch: pytest.MonkeyPatch
) -> Iterator[forgejo_fake.ForgeFake]:
    """A fake forge serving the forge clone's reads and writes, over local HTTP."""
    with forgejo_fake.ForgeFake() as forge:

        def client() -> ForgejoClient:
            return ForgejoClient(forge.origin, "t")

        monkeypatch.setattr(trust, "forge_client", client)
        monkeypatch.setattr(issue_body, "forge_client", client)
        yield forge


@pytest.mark.parametrize("tool", _FORGE_PATH_TOOLS)
def test_forge_path_tool_is_not_refused_in_a_forge_clone(
    forge_served: forgejo_fake.ForgeFake,
    spawned: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tool: str,
) -> None:
    """A tool with a forge path answers from the forge: no refusal, and no gh runs."""
    module = importlib.import_module(f"vergil_tooling.bin.{tool.replace('-', '_')}")
    _set_tool(monkeypatch, tool)
    if tool == "vrg-issue-read":
        forge_served.add_issue(1, title="t", body="the forge body", author="human")
        assert module.main(_FORGE_ARGV[tool]) == 0
        assert "the forge body" in capsys.readouterr().out
    else:
        body = "Planning: org/repo#1\n\n" + checkpoint.render("epic-create", ()) + "\n"
        forge_served.add_issue(1, title="t", body=body, author="human")
        assert module.main(_FORGE_ARGV[tool]) == 0
    assert _gh_calls(spawned) == []


def test_forge_path_tool_that_calls_gh_is_refused_in_a_forge_clone(
    forge_served: forgejo_fake.ForgeFake,
    spawned: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A forge-path tool's GitHub call, outside the forge path, is still refused."""
    _set_tool(monkeypatch, "vrg-issue-read")
    with pytest.raises(github.ForgeCloneError) as exc:
        github.run("issue", "list")
    assert str(exc.value.code).startswith("ERROR: vrg-issue-read: ")
    assert "vrg-forge-issue" in str(exc.value.code)
    assert _gh_calls(spawned) == []


# -- the tool-specific refusal messages (spec section 7.3 and 7.11, G13) -------

_GITHUB_ONLY_TOOLS = ("vrg-release-group", "vrg-security-record")


@pytest.mark.parametrize("tool", _GITHUB_ONLY_TOOLS)
def test_github_only_tool_is_not_refused_in_a_github_clone(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spawned: list[list[str]], tool: str
) -> None:
    _record_forge_file(home)
    repo = _clone(tmp_path, _GITHUB_URL)
    monkeypatch.chdir(repo)
    _set_tool(monkeypatch, tool)
    assert github.refuse_in_forge_clone() is None
    assert _gh_calls(spawned) == []


@pytest.mark.parametrize(("tool", "wording"), sorted(_SPECIFIC_MESSAGE_WORDING.items()))
def test_tool_specific_refusal_message_names_its_forge_path(
    forge_clone: Path, monkeypatch: pytest.MonkeyPatch, tool: str, wording: tuple[str, ...]
) -> None:
    _set_tool(monkeypatch, tool)
    with pytest.raises(github.ForgeCloneError) as exc:
        github.refuse_in_forge_clone()
    message = str(exc.value.code)
    assert message.startswith(f"ERROR: {tool}: ")
    assert "vrg-forge-issue" in message
    assert "vrg-forge-pr" in message
    for text in wording:
        assert text in message
    assert "has no forge path yet" not in message


@pytest.mark.parametrize("tool", [t for t in _REFUSED_TOOLS if t not in _SPECIFIC_MESSAGE_WORDING])
def test_other_refused_tools_keep_the_generic_message(
    forge_clone: Path, monkeypatch: pytest.MonkeyPatch, tool: str
) -> None:
    _set_tool(monkeypatch, tool)
    with pytest.raises(github.ForgeCloneError) as exc:
        github.refuse_in_forge_clone()
    message = str(exc.value.code)
    assert message.endswith(f" {tool} has no forge path yet, so it stays refused in a forge clone.")
    assert "labelled" not in message
    assert "GitHub-only" not in message


def test_release_group_main_refuses_with_its_message_and_spawns_no_gh(
    forge_clone: Path,
    spawned: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = importlib.import_module("vergil_tooling.bin.vrg_release_group")
    _set_tool(monkeypatch, "vrg-release-group")
    with pytest.raises(github.ForgeCloneError) as exc:
        module.main(_TOOL_ARGV["vrg-release-group"])
    message = str(exc.value.code)
    assert message.startswith("ERROR: vrg-release-group: ")
    assert "GitHub-only" in message
    assert _gh_calls(spawned) == []


@pytest.mark.parametrize("subcommand", sorted(_SECURITY_RECORD_ARGV))
def test_security_record_subcommand_refuses_with_its_message_and_spawns_no_gh(
    forge_clone: Path,
    trusted: None,
    spawned: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
    subcommand: str,
) -> None:
    """Every ``vrg-security-record`` subcommand refuses in main, naming the forge issue path."""
    module = importlib.import_module("vergil_tooling.bin.vrg_security_record")
    _set_tool(monkeypatch, "vrg-security-record")
    with pytest.raises(github.ForgeCloneError) as exc:
        module.main(_SECURITY_RECORD_ARGV[subcommand])
    message = str(exc.value.code)
    assert message.startswith("ERROR: vrg-security-record: ")
    assert "labelled `security`" in message
    assert "vrg-forge-issue create --label security" in message
    assert _gh_calls(spawned) == []


# -- the direct gh callers outside _gh_env (#5975) -----------------------------
# vrg-gh's _run_gh and the package index collector run gh without _gh_env, so they
# refuse on their own, before any token is minted or gh runs.

_COLLECT_MODULE = "vergil_tooling.lib.package.index.collect"


def test_vrg_gh_run_gh_refuses_in_a_forge_clone_before_minting_or_running_gh(
    forge_clone: Path,
    spawned: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vrg_gh = importlib.import_module("vergil_tooling.bin.vrg_gh")
    _set_tool(monkeypatch, "vrg-gh")
    mints: list[tuple[object, ...]] = []
    version_checks: list[int] = []
    runs: list[tuple[object, ...]] = []

    def mint(*args: object, **_kwargs: object) -> str:
        mints.append(args)
        return "tok"

    def run(*args: object, **_kwargs: object) -> None:
        runs.append(args)

    monkeypatch.setattr(github, "get_installation_token", mint)
    monkeypatch.setattr(gh_version, "require_minimum", lambda **_k: version_checks.append(1))
    monkeypatch.setattr(retry, "run_with_retry", run)
    with pytest.raises(github.ForgeCloneError) as exc:
        vrg_gh._run_gh(["release", "list"], None)
    assert str(exc.value.code).startswith("ERROR: vrg-gh: ")
    assert mints == []
    assert version_checks == []
    assert runs == []
    assert _gh_calls(spawned) == []


def test_vrg_gh_run_gh_reaches_gh_for_an_allowed_tool_in_a_forge_clone(
    forge_clone: Path,
    spawned: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vrg_gh = importlib.import_module("vergil_tooling.bin.vrg_gh")
    _set_tool(monkeypatch, "vrg-release")
    monkeypatch.setattr(github, "get_installation_token", lambda *_a, **_k: None)
    monkeypatch.setattr(gh_version, "require_minimum", lambda **_k: None)
    ran: list[list[str]] = []

    def fake_run(args: list[str], **_k: object) -> subprocess.CompletedProcess[str]:
        ran.append(list(args))
        return subprocess.CompletedProcess(list(args), 0, "out\n", "")

    monkeypatch.setattr(retry, "run_with_retry", fake_run)
    assert vrg_gh._run_gh(["release", "list"], None) == 0
    assert ran == [["gh", "release", "list"]]
    assert _gh_calls(spawned) == []


def test_package_index_gh_call_refuses_in_a_forge_clone_and_runs_nothing(
    forge_clone: Path,
    spawned: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    collect = importlib.import_module(_COLLECT_MODULE)
    _set_tool(monkeypatch, "vrg-package")
    runs: list[tuple[str, ...]] = []
    requires: list[int] = []

    def fake_run(*argv: str) -> subprocess.CompletedProcess[str]:
        runs.append(argv)
        return subprocess.CompletedProcess(list(argv), 0, "", "")

    monkeypatch.setattr(github, "require_gh", lambda: requires.append(1))
    with pytest.raises(github.ForgeCloneError) as exc:
        collect._invoke(fake_run, "gh", "release", "list")
    assert str(exc.value.code).startswith("ERROR: vrg-package: ")
    assert runs == []
    assert requires == []
    assert _gh_calls(spawned) == []


def test_package_index_gh_call_is_made_for_an_allowed_tool_in_a_forge_clone(
    forge_clone: Path,
    spawned: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    collect = importlib.import_module(_COLLECT_MODULE)
    _set_tool(monkeypatch, "vrg-release")
    monkeypatch.setattr(github, "require_gh", lambda: None)
    runs: list[tuple[str, ...]] = []

    def fake_run(*argv: str) -> subprocess.CompletedProcess[str]:
        runs.append(argv)
        return subprocess.CompletedProcess(list(argv), 0, "", "")

    result = collect._invoke(fake_run, "gh", "release", "list")
    assert result.returncode == 0
    assert runs == [("gh", "release", "list")]
    assert _gh_calls(spawned) == []


def test_package_index_local_tool_is_not_refused_in_a_forge_clone(
    forge_clone: Path,
    spawned: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The refusal guards gh only: dpkg-deb, rpm and rpmkeys run as before."""
    collect = importlib.import_module(_COLLECT_MODULE)
    _set_tool(monkeypatch, "vrg-package")
    runs: list[tuple[str, ...]] = []

    def fake_run(*argv: str) -> subprocess.CompletedProcess[str]:
        runs.append(argv)
        return subprocess.CompletedProcess(list(argv), 0, "", "")

    collect._invoke(fake_run, "rpm", "-qp", "x.rpm")
    assert runs == [("rpm", "-qp", "x.rpm")]
    assert _gh_calls(spawned) == []
