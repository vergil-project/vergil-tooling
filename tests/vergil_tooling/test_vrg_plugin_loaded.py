"""vrg-plugin-loaded (#5391): is the release carrying given tasks loaded in every running session?

Only the release check, ``vrg_release_record.check``, is mocked. The
``installed_plugins.json`` and transcript files are real files written under
``tmp_path``, and the tag and ancestry checks run git for real against a local
origin standing in for the task's repo on GitHub.
"""

from __future__ import annotations

import json
import os
import subprocess
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest

from vergil_tooling.bin import vrg_plugin_loaded
from vergil_tooling.bin.vrg_plugin_loaded import main
from vergil_tooling.bin.vrg_release_record import CheckResult, Record

if TYPE_CHECKING:
    from pathlib import Path

_TASK = "o/r#5"
_CHECK = "vergil_tooling.bin.vrg_release_record.check"
_PLUGIN_KEY = "vergil@vergil-project"
_INSTALL = "2026-11-20T09:00:00Z"
_EARLY = "2026-11-20T08:00:00Z"
_LATE = "2026-11-20T10:00:00Z"
# File modification times: after the install (a candidate) and before it (stale).
_AFTER_EPOCH = datetime(2026, 11, 20, 10, 0, tzinfo=UTC).timestamp()
_BEFORE_EPOCH = datetime(2026, 11, 20, 8, 0, tzinfo=UTC).timestamp()
_DROP = object()


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


class _Origin:
    """The task's repo on GitHub, as a local repository at ``<github>/o/r.git``."""

    def __init__(self, github: Path) -> None:
        self.path = github / "o" / "r.git"
        self.path.mkdir(parents=True)
        _git(self.path, "init", "-q", "-b", "develop")
        _git(self.path, "config", "user.name", "t")
        _git(self.path, "config", "user.email", "t@example.com")
        # What GitHub allows: a filtered fetch and a fetch of any reachable SHA.
        _git(self.path, "config", "uploadpack.allowFilter", "true")
        _git(self.path, "config", "uploadpack.allowAnySHA1InWant", "true")

    def commit(self, message: str) -> str:
        (self.path / "f.txt").write_text(message)
        _git(self.path, "add", "-A")
        _git(self.path, "commit", "-q", "-m", message)
        return _git(self.path, "rev-parse", "HEAD")

    def tag(self, name: str) -> None:
        _git(self.path, "tag", "-a", name, "-m", name)

    def side_commit(self, branch: str, message: str) -> str:
        """A commit on a branch the develop tip does not contain."""
        _git(self.path, "checkout", "-q", "-b", branch)
        sha = self.commit(message)
        _git(self.path, "checkout", "-q", "develop")
        return sha


@pytest.fixture
def origin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Origin:
    github = tmp_path / "github"
    monkeypatch.setattr(vrg_plugin_loaded, "_GITHUB_URL", f"file://{github}")
    return _Origin(github)


@pytest.fixture
def claude(tmp_path: Path) -> Path:
    """A Claude Code directory with an empty projects directory."""
    root = tmp_path / "claude"
    (root / "projects").mkdir(parents=True)
    return root


def _release(version: str, *, task: str = _TASK) -> CheckResult:
    url = f"https://github.com/o/r/releases/tag/v{version}"
    return CheckResult(task, "pass", Record(version, f"v{version}", url), "pass", ())


def _no_release() -> CheckResult:
    return CheckResult(_TASK, "none", None, None, ())


def _entry(version: str, sha: str, *, last_updated: str = _INSTALL) -> dict[str, Any]:
    return {
        "scope": "user",
        "installPath": f"/home/u/.claude/plugins/cache/vergil-project/vergil/{version}",
        "version": version,
        "installedAt": "2026-11-20T08:59:00Z",
        "lastUpdated": last_updated,
        "gitCommitSha": sha,
    }


def _installed(claude: Path, plugins: dict[str, Any]) -> None:
    text = json.dumps({"version": 2, "plugins": plugins})
    (claude / "plugins").mkdir(exist_ok=True)
    (claude / "plugins" / "installed_plugins.json").write_text(text)


def _start(timestamp: str, text: str = "/vergil:issue-deploy") -> dict[str, Any]:
    return {"type": "user", "timestamp": timestamp, "message": {"role": "user", "content": text}}


def _reload(timestamp: str) -> dict[str, Any]:
    content = (
        "<command-name>/reload-plugins</command-name>\n<command-message>reload</command-message>"
    )
    return {"type": "user", "timestamp": timestamp, "message": {"role": "user", "content": content}}


def _transcript(
    claude: Path,
    records: list[Any],
    *,
    session: str = "s1",
    project: str = "-home-u-proj",
    mtime: float = _AFTER_EPOCH,
) -> Path:
    """A transcript: dict records are written as JSON lines, str records as raw lines."""
    path = claude / "projects" / project / f"{session}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(r if isinstance(r, str) else json.dumps(r) for r in records) + "\n")
    os.utime(path, (mtime, mtime))
    return path


def _run(argv: list[str], capsys: pytest.CaptureFixture[str], release: Any) -> tuple[int, str, str]:
    with patch(_CHECK, side_effect=release):
        rc = main(argv)
    out = capsys.readouterr()
    return rc, out.out, out.err


def _args(claude: Path, *extra: str, task: str = _TASK) -> list[str]:
    return ["--task", task, "--claude-dir", str(claude), "--json", *extra]


def _json(out: str) -> dict[str, Any]:
    parsed: dict[str, Any] = json.loads(out)
    return parsed


def _one_release(version: str) -> Any:
    return lambda task: _release(version, task=task)


def test_pass_when_installed_and_session_reloaded_after(
    origin: _Origin, claude: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    origin.commit("base")
    sha = origin.commit("feat: the change (#7)")
    origin.tag("v2.1.3")
    _installed(claude, {_PLUGIN_KEY: [_entry("2.1.3", sha)]})
    _transcript(claude, [_start(_LATE)])
    rc, out, err = _run(_args(claude), capsys, _one_release("2.1.3"))
    assert rc == 0, err
    result = _json(out)
    assert result["verdict"] == "pass"
    assert result["failed"] == []
    assert result["checks"]["installed"]["tags"] == {"v2.1.3": sha}
    assert result["checks"]["sessions"]["checked"] == 1
    assert result["checks"]["sessions"]["install"] == "2026-11-20T09:00:00+00:00"


@pytest.mark.parametrize(
    ("records", "passes", "last_reload"),
    [
        pytest.param([_start(_EARLY)], False, None, id="started-before-no-reload"),
        pytest.param([_start(_EARLY), _reload(_EARLY)], False, _EARLY, id="reload-before-install"),
        pytest.param([_start(_EARLY), _reload(_LATE)], True, _LATE, id="reload-after-install"),
        pytest.param([_start(_LATE)], True, None, id="started-after-install"),
        pytest.param(
            [_start(_EARLY), _reload(_LATE), _reload(_EARLY)],
            True,
            _LATE,
            id="latest-reload-wins",
        ),
    ],
)
def test_session_passes_only_when_started_or_reloaded_after_install(
    origin: _Origin,
    claude: Path,
    capsys: pytest.CaptureFixture[str],
    records: list[dict[str, Any]],
    passes: bool,  # noqa: FBT001 - a parametrized expectation
    last_reload: str | None,
) -> None:
    sha = origin.commit("feat: the change (#7)")
    origin.tag("v2.1.3")
    _installed(claude, {_PLUGIN_KEY: [_entry("2.1.3", sha)]})
    _transcript(claude, records)
    rc, out, err = _run(_args(claude), capsys, _one_release("2.1.3"))
    result = _json(out) if out else {}
    sessions = result.get("checks", {}).get("sessions", {})
    if passes:
        assert rc == 0, err
        assert sessions["failed"] == []
    else:
        assert rc == 3
        assert result["failed"] == ["sessions"]
        [failed] = sessions["failed"]
        assert failed["session"] == "s1"
        assert failed["project"] == "-home-u-proj"
        expected_reload = None if last_reload is None else datetime.fromisoformat(last_reload)
        assert failed["lastReload"] == (
            None if expected_reload is None else expected_reload.isoformat()
        )
        assert sessions["reasons"], "a failed session is named with its times"
    assert sessions["checked"] == 1


def test_session_started_before_install_with_no_reload_fails(
    origin: _Origin, claude: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sha = origin.commit("feat: the change (#7)")
    origin.tag("v2.1.3")
    _installed(claude, {_PLUGIN_KEY: [_entry("2.1.3", sha)]})
    path = _transcript(claude, [_start(_EARLY), {"type": "assistant", "timestamp": _LATE}])
    rc, out, _ = _run(_args(claude), capsys, _one_release("2.1.3"))
    assert rc == 3
    result = _json(out)
    assert result["verdict"] == "fail"
    assert result["failed"] == ["sessions"]
    [failed] = result["checks"]["sessions"]["failed"]
    assert failed == {
        "session": "s1",
        "project": "-home-u-proj",
        "path": str(path),
        "started": "2026-11-20T08:00:00+00:00",
        "lastReload": None,
    }
    assert (
        "session s1 in -home-u-proj started 2026-11-20T08:00:00+00:00"
        in (result["checks"]["sessions"]["reasons"][0])
    )


def test_only_non_reload_records_do_not_count(
    origin: _Origin, claude: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # The reload text in an assistant record, in a user record with no message,
    # and in a user block with no text is not a reload.
    sha = origin.commit("feat: the change (#7)")
    origin.tag("v2.1.3")
    _installed(claude, {_PLUGIN_KEY: [_entry("2.1.3", sha)]})
    reload_text = "<command-name>/reload-plugins</command-name>"
    _transcript(
        claude,
        [
            _start(_EARLY),
            {"type": "assistant", "timestamp": _LATE, "message": {"content": reload_text}},
            {"type": "user", "timestamp": _LATE},
            {"type": "user", "timestamp": _LATE, "message": {"content": [{"type": "image"}]}},
            {"type": "user", "timestamp": _LATE, "message": {"content": None}},
        ],
    )
    rc, out, _ = _run(_args(claude), capsys, _one_release("2.1.3"))
    assert rc == 3
    assert _json(out)["checks"]["sessions"]["failed"][0]["lastReload"] is None


def test_reload_in_content_blocks_counts(
    origin: _Origin, claude: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sha = origin.commit("feat: the change (#7)")
    origin.tag("v2.1.3")
    _installed(claude, {_PLUGIN_KEY: [_entry("2.1.3", sha)]})
    block_reload = {
        "type": "user",
        "timestamp": _LATE,
        "message": {
            "role": "user",
            "content": [
                {"type": "image"},
                {"type": "text", "text": "<command-name>/reload-plugins</command-name>"},
            ],
        },
    }
    _transcript(claude, [_start(_EARLY), block_reload])
    rc, out, err = _run(_args(claude), capsys, _one_release("2.1.3"))
    assert rc == 0, err
    assert _json(out)["checks"]["sessions"]["failed"] == []


def test_stale_session_is_ignored(
    origin: _Origin, claude: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sha = origin.commit("feat: the change (#7)")
    origin.tag("v2.1.3")
    _installed(claude, {_PLUGIN_KEY: [_entry("2.1.3", sha)]})
    # Started before the install with no reload, but not active since it.
    _transcript(claude, [_start(_EARLY)], mtime=_BEFORE_EPOCH)
    rc, out, err = _run(_args(claude), capsys, _one_release("2.1.3"))
    assert rc == 0, err
    assert _json(out)["checks"]["sessions"]["checked"] == 0


def test_session_not_using_the_plugin_is_ignored(
    origin: _Origin, claude: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sha = origin.commit("feat: the change (#7)")
    origin.tag("v2.1.3")
    _installed(claude, {_PLUGIN_KEY: [_entry("2.1.3", sha)]})
    _transcript(claude, [_start(_EARLY, text="/other:thing and no plugin cache path")])
    rc, out, err = _run(_args(claude), capsys, _one_release("2.1.3"))
    assert rc == 0, err
    assert _json(out)["checks"]["sessions"]["checked"] == 0


def test_session_using_the_plugin_by_install_path_counts(
    origin: _Origin, claude: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sha = origin.commit("feat: the change (#7)")
    origin.tag("v2.1.3")
    _installed(claude, {_PLUGIN_KEY: [_entry("2.1.3", sha)]})
    path_text = "Read /home/u/.claude/plugins/cache/vergil-project/vergil/2.1.3/skills"
    _transcript(claude, [_start(_EARLY, text=path_text)])
    rc, out, _ = _run(_args(claude), capsys, _one_release("2.1.3"))
    assert rc == 3
    assert _json(out)["checks"]["sessions"]["checked"] == 1


def test_blank_lines_and_a_transcript_named_directory_are_skipped(
    origin: _Origin, claude: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sha = origin.commit("feat: the change (#7)")
    origin.tag("v2.1.3")
    _installed(claude, {_PLUGIN_KEY: [_entry("2.1.3", sha)]})
    _transcript(claude, [_start(_LATE), "", "   "])
    (claude / "projects" / "-home-u-proj" / "dir.jsonl").mkdir()
    rc, out, err = _run(_args(claude), capsys, _one_release("2.1.3"))
    assert rc == 0, err
    assert _json(out)["checks"]["sessions"]["checked"] == 1


def test_release_not_passing_fails_and_skips_the_later_checks(
    claude: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # No installed_plugins.json: the release check fails first, so it is never read.
    rc, out, err = _run(_args(claude), capsys, lambda task: _no_release())
    assert rc == 3, err
    result = _json(out)
    assert result["verdict"] == "fail"
    assert result["failed"] == ["release"]
    assert result["checks"]["release"]["tasks"][0]["verdict"] == "none"
    assert result["checks"]["installed"]["verdict"] == "not-evaluated"
    assert result["checks"]["sessions"]["verdict"] == "not-evaluated"


def test_plugin_not_installed_fails(
    origin: _Origin, claude: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    origin.commit("base")
    origin.tag("v2.1.3")
    _installed(claude, {"other@vergil-project": [_entry("2.1.3", "a" * 40)]})
    rc, out, _ = _run(_args(claude), capsys, _one_release("2.1.3"))
    assert rc == 3
    result = _json(out)
    assert result["failed"] == ["installed"]
    assert result["checks"]["installed"]["installs"] == []
    assert "vergil is not installed" in result["checks"]["installed"]["reasons"][0]
    assert result["checks"]["sessions"]["verdict"] == "not-evaluated"


def test_install_older_than_the_release_fails(
    origin: _Origin, claude: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sha = origin.commit("feat: the change (#7)")
    origin.tag("v2.1.3")
    _installed(claude, {_PLUGIN_KEY: [_entry("2.1.2", sha)]})
    rc, out, _ = _run(_args(claude), capsys, _one_release("2.1.3"))
    assert rc == 3
    installed = _json(out)["checks"]["installed"]
    assert installed["reasons"] == [f"{_PLUGIN_KEY} is at 2.1.2, older than the release 2.1.3"]


def test_install_at_the_release_version_with_another_sha_fails(
    origin: _Origin, claude: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base = origin.commit("base")
    origin.tag("v2.1.3")
    later = origin.commit("feat: merged after the tag (#7)")
    _installed(claude, {_PLUGIN_KEY: [_entry("2.1.3", later)]})
    rc, out, _ = _run(_args(claude), capsys, _one_release("2.1.3"))
    assert rc == 3
    [reason] = _json(out)["checks"]["installed"]["reasons"]
    assert reason == (f"{_PLUGIN_KEY} 2.1.3 is at {later[:7]}, but v2.1.3 is at {base[:7]}")


def test_later_install_containing_the_release_passes(
    origin: _Origin, claude: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    origin.commit("base")
    origin.commit("feat: the change (#7)")
    origin.tag("v2.1.3")
    later = origin.commit("feat: a later change")
    _installed(claude, {_PLUGIN_KEY: [_entry("2.1.4", later)]})
    _transcript(claude, [_start(_LATE)])
    rc, out, err = _run(_args(claude), capsys, _one_release("2.1.3"))
    assert rc == 0, err
    assert _json(out)["checks"]["installed"]["installs"][0]["used"] is True


def test_later_install_not_containing_the_release_fails(
    origin: _Origin, claude: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    origin.commit("base")
    # A branch off base that develop's later tagged commit does not contain.
    side = origin.side_commit("other", "feat: on another branch")
    origin.commit("feat: the change (#7)")
    origin.tag("v2.1.3")
    _installed(claude, {_PLUGIN_KEY: [_entry("2.1.4", side)]})
    rc, out, _ = _run(_args(claude), capsys, _one_release("2.1.3"))
    assert rc == 3
    [reason] = _json(out)["checks"]["installed"]["reasons"]
    assert reason.startswith("v2.1.3 (")
    assert reason.endswith(f"is not in {_PLUGIN_KEY} 2.1.4 at {side[:7]}")


def test_latest_passing_install_is_the_one_used(
    origin: _Origin, claude: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sha = origin.commit("feat: the change (#7)")
    origin.tag("v2.1.3")
    earlier = _entry("2.1.3", sha, last_updated="2026-11-20T07:00:00Z")
    latest = _entry("2.1.3", sha, last_updated=_INSTALL)
    # Newer than both, but older than the release: it is not a passing install.
    too_old = _entry("2.1.2", sha, last_updated="2026-11-20T11:00:00Z")
    _installed(claude, {_PLUGIN_KEY: [earlier, latest, too_old]})
    # Started between the two installs: it fails against the latest, the one used.
    _transcript(claude, [_start("2026-11-20T08:30:00Z")])
    rc, out, _ = _run(_args(claude), capsys, _one_release("2.1.3"))
    assert rc == 3
    sessions = _json(out)["checks"]["sessions"]
    assert sessions["install"] == "2026-11-20T09:00:00+00:00"
    assert _json(out)["checks"]["installed"]["installs"][2]["reasons"]


def test_missing_installed_plugins_file_is_an_error(
    origin: _Origin, claude: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    origin.commit("base")
    origin.tag("v2.1.3")
    rc, out, err = _run(_args(claude), capsys, _one_release("2.1.3"))
    assert rc == 1
    assert out == ""
    assert "no installed_plugins.json at" in err


def test_missing_projects_directory_is_an_error(
    origin: _Origin, claude: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sha = origin.commit("feat: the change (#7)")
    origin.tag("v2.1.3")
    _installed(claude, {_PLUGIN_KEY: [_entry("2.1.3", sha)]})
    (claude / "projects").rmdir()
    rc, out, err = _run(_args(claude), capsys, _one_release("2.1.3"))
    assert rc == 1
    assert out == ""
    assert "no projects directory at" in err


@pytest.mark.parametrize(
    ("lines", "message"),
    [
        pytest.param([_start(_EARLY), "{not json"], "s1.jsonl:2 is not valid JSON", id="malformed"),
        pytest.param([_start(_EARLY), "[1, 2]"], "s1.jsonl:2 is not a JSON object", id="array"),
        pytest.param(
            [{"type": "user", "message": {"content": "/vergil:x"}}],
            "has no record with a timestamp",
            id="no-timestamp",
        ),
        pytest.param(
            [_start("2026-11-20T08:00:00"), _reload(_LATE)],
            "s1.jsonl:1 timestamp has no timezone",
            id="naive-start",
        ),
        pytest.param([_start("yesterday")], "s1.jsonl:1 timestamp is not an ISO 8601", id="bad"),
    ],
)
def test_malformed_transcript_is_an_error_naming_the_file(
    origin: _Origin,
    claude: Path,
    capsys: pytest.CaptureFixture[str],
    lines: list[Any],
    message: str,
) -> None:
    sha = origin.commit("feat: the change (#7)")
    origin.tag("v2.1.3")
    _installed(claude, {_PLUGIN_KEY: [_entry("2.1.3", sha)]})
    _transcript(claude, lines)
    rc, out, err = _run(_args(claude), capsys, _one_release("2.1.3"))
    assert rc == 1
    assert out == ""
    assert message in err
    assert "s1.jsonl" in err


def test_reload_record_without_timestamp_is_an_error(
    origin: _Origin, claude: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sha = origin.commit("feat: the change (#7)")
    origin.tag("v2.1.3")
    _installed(claude, {_PLUGIN_KEY: [_entry("2.1.3", sha)]})
    reload_without_time = _reload(_LATE)
    del reload_without_time["timestamp"]
    _transcript(claude, [_start(_EARLY), reload_without_time])
    rc, out, err = _run(_args(claude), capsys, _one_release("2.1.3"))
    assert rc == 1
    assert out == ""
    assert "s1.jsonl:2 timestamp is missing" in err


def test_non_utf8_transcript_is_an_error(
    origin: _Origin, claude: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sha = origin.commit("feat: the change (#7)")
    origin.tag("v2.1.3")
    _installed(claude, {_PLUGIN_KEY: [_entry("2.1.3", sha)]})
    path = claude / "projects" / "-home-u-proj" / "s1.jsonl"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"\xff/vergil:x\n")
    os.utime(path, (_AFTER_EPOCH, _AFTER_EPOCH))
    rc, out, err = _run(_args(claude), capsys, _one_release("2.1.3"))
    assert rc == 1
    assert out == ""
    assert "is not UTF-8" in err


def _bad_installed(**changes: object) -> dict[str, Any]:
    entry = _entry("2.1.3", "a" * 40)
    for name, value in changes.items():
        if value is _DROP:
            del entry[name]
        else:
            entry[name] = value
    return entry


@pytest.mark.parametrize(
    ("text", "message"),
    [
        pytest.param("not json", "is not valid JSON: Expecting value at line 1", id="not-json"),
        pytest.param('{"version": 1, "plugins": {}}', "of version 2", id="version-1"),
        pytest.param('{"version": 2, "plugins": []}', "of version 2", id="plugins-list"),
        pytest.param(
            '{"version": 2, "plugins": {"vergil": []}}', "not <name>@<marketplace>", id="no-at"
        ),
        pytest.param(
            '{"version": 2, "plugins": {"vergil@": []}}',
            "not <name>@<marketplace>",
            id="no-marketplace",
        ),
        pytest.param(
            '{"version": 2, "plugins": {"@m": []}}', "not <name>@<marketplace>", id="no-name"
        ),
        pytest.param(
            '{"version": 2, "plugins": {"vergil@m": {}}}',
            "is not a list of installs",
            id="not-list",
        ),
        pytest.param(
            '{"version": 2, "plugins": {"vergil@m": ["x"]}}', "is not an object", id="entry-string"
        ),
        pytest.param({"version": "2.1"}, "has version '2.1', not X.Y.Z", id="bad-version"),
        pytest.param({"gitCommitSha": "abc"}, "not a 40-character", id="bad-sha"),
        pytest.param({"installPath": ""}, "has no installPath string", id="empty-path"),
        pytest.param({"scope": _DROP}, "has no scope string", id="no-scope"),
        pytest.param({"installedAt": _DROP}, "installedAt is missing", id="no-installed-at"),
        pytest.param({"lastUpdated": "yesterday"}, "lastUpdated is not an ISO 8601", id="bad-time"),
        pytest.param(
            {"lastUpdated": "2026-11-20T09:00:00"}, "lastUpdated has no timezone", id="naive-time"
        ),
    ],
)
def test_malformed_installed_plugins_is_an_error(
    origin: _Origin,
    claude: Path,
    capsys: pytest.CaptureFixture[str],
    text: Any,
    message: str,
) -> None:
    origin.commit("base")
    origin.tag("v2.1.3")
    plugins_file = claude / "plugins"
    plugins_file.mkdir()
    if isinstance(text, dict):
        entry = _bad_installed(**text)
        text = json.dumps({"version": 2, "plugins": {_PLUGIN_KEY: [entry]}})
    (plugins_file / "installed_plugins.json").write_text(text)
    rc, out, err = _run(_args(claude), capsys, _one_release("2.1.3"))
    assert rc == 1
    assert out == ""
    assert message in err


def test_a_tag_the_repo_does_not_have_is_an_error(
    origin: _Origin, claude: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    origin.commit("base")
    _installed(claude, {_PLUGIN_KEY: [_entry("9.9.9", "a" * 40)]})
    rc, out, err = _run(_args(claude), capsys, _one_release("9.9.9"))
    assert rc == 1
    assert out == ""
    assert "o/r has no tag v9.9.9" in err


def test_a_malformed_tag_sha_from_ls_remote_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        vrg_plugin_loaded.git, "read_output", lambda *_args: "zz\trefs/tags/v1.0.0^{}"
    )
    with pytest.raises(vrg_plugin_loaded.PluginLoadedError, match="malformed SHA"):
        vrg_plugin_loaded._tag_commit(("-C", "/x"), "o/r", "v1.0.0")  # noqa: SLF001


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        pytest.param(OSError("disk on fire"), "disk on fire", id="os-error"),
        pytest.param(
            subprocess.CalledProcessError(1, ["gh"], stderr="HTTP 502"),
            "HTTP 502",
            id="lookup-error",
        ),
    ],
)
def test_a_failed_release_read_is_an_error_exit_1(
    claude: Path, capsys: pytest.CaptureFixture[str], error: Exception, expected: str
) -> None:
    rc, out, err = _run(_args(claude), capsys, error)
    assert rc == 1
    assert out == ""
    assert expected in err


def test_readable_summary_without_json(
    origin: _Origin, claude: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sha = origin.commit("feat: the change (#7)")
    origin.tag("v2.1.3")
    _installed(claude, {_PLUGIN_KEY: [_entry("2.1.3", sha)]})
    _transcript(claude, [_start(_EARLY)])
    argv = ["--task", _TASK, "--claude-dir", str(claude)]
    rc, out, err = _run(argv, capsys, _one_release("2.1.3"))
    assert rc == 3, err
    assert out.startswith("vrg-plugin-loaded: fail (plugin vergil)\n")
    assert "release: pass" in out
    assert "installed: pass" in out
    assert "sessions: fail" in out
    assert "  - session s1 in -home-u-proj" in out


def test_default_claude_dir_is_the_home_claude_directory(
    origin: _Origin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    sha = origin.commit("feat: the change (#7)")
    origin.tag("v2.1.3")
    claude_dir = home / ".claude"
    (claude_dir / "projects").mkdir(parents=True)
    _installed(claude_dir, {_PLUGIN_KEY: [_entry("2.1.3", sha)]})
    rc, out, err = _run(["--task", _TASK, "--json"], capsys, _one_release("2.1.3"))
    assert rc == 0, err
    assert _json(out)["verdict"] == "pass"


@pytest.mark.parametrize(
    "argv",
    [
        pytest.param(["--task", "not-a-task"], id="bad-task"),
        pytest.param(["--task", "o/r#5", "--task", "o/s#6"], id="two-repos"),
        pytest.param(["--task", "o/r#5", "--plugin", "a@b"], id="bad-plugin"),
    ],
)
def test_bad_arguments_are_usage_errors(
    argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc:
        main(argv)
    assert exc.value.code == 2
    assert capsys.readouterr().out == ""


def test_report_verdict_failed_and_output_shapes() -> None:
    report = vrg_plugin_loaded.Report(
        "vergil",
        {"release": {"verdict": "pass", "reasons": []}},
    )
    assert report.verdict == "pass"
    assert report.failed == []
    assert report.as_json() == {
        "plugin": "vergil",
        "verdict": "pass",
        "failed": [],
        "checks": {"release": {"verdict": "pass", "reasons": []}},
    }
    assert report.summary() == "vrg-plugin-loaded: pass (plugin vergil)\nrelease: pass"
