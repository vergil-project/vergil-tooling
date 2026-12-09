"""Tests for publishing and checking the Actions copies of the trusted authors.

Every login, slug and org here is invented (``example-*``). The fake GitHub
returns the field shapes of the REST responses the module reads: ``GET
orgs/{org}/actions/variables`` (``name``, ``value``, ``created_at``,
``updated_at``, ``visibility``), ``GET orgs/{org}/repos`` (``full_name`` among
the repo fields) and ``GET repos/{owner}/{repo}/actions/variables`` (as the org
list, without ``visibility``), flattened as
:func:`~vergil_tooling.lib.github.read_json_paginated` returns them.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import cast

import pytest

from vergil_tooling.bin import vrg_trusted_authors
from vergil_tooling.lib import gh_version, github, trust_publish
from vergil_tooling.lib.identity_mode import IdentityMode
from vergil_tooling.lib.trust_publish import (
    ORG_VARIABLES,
    PublishRefusedError,
    TrustPublishError,
    check,
    expected_values,
    publish,
)
from vergil_tooling.lib.trusted_authors import (
    OrgConfig,
    TrustedAuthors,
    parse_actions_value,
    render_actions_value,
)

ORG = "example-org"
OTHER_ORG = "example-other-org"
AUTHORS = TrustedAuthors(
    human=("example-human",),
    agents=("example-agent", "example-audit-agent"),
    orgs={
        ORG: OrgConfig(automation_app="example-org-automation"),
        OTHER_ORG: OrgConfig(automation_app="example-other-automation"),
    },
)

_IDENTITIES = """\
[trusted_authors]
human = ["example-human"]
agents = ["example-agent", "example-audit-agent"]

[orgs.example-org]
automation_app = "example-org-automation"

[orgs.example-other-org]
automation_app = "example-other-automation"
"""

_STAMP = "2026-11-20T10:00:00Z"


def _org_variable(name: str, value: str, visibility: str = "all") -> dict[str, object]:
    return {
        "name": name,
        "value": value,
        "created_at": _STAMP,
        "updated_at": _STAMP,
        "visibility": visibility,
    }


def _repo_variable(name: str, value: str) -> dict[str, object]:
    return {"name": name, "value": value, "created_at": _STAMP, "updated_at": _STAMP}


def _repo(name: str) -> dict[str, object]:
    return {
        "id": 1,
        "name": name,
        "full_name": f"{ORG}/{name}",
        "private": False,
        "archived": False,
    }


def _published(org: str = ORG) -> list[dict[str, object]]:
    values = expected_values(org, AUTHORS)
    # An unrelated org variable is listed too, and ignored.
    unrelated = _org_variable("EXAMPLE_UNRELATED", "x", "private")
    return [unrelated, *(_org_variable(name, value) for name, value in values.items())]


class FakeGitHub:
    """Answers the module's REST reads from a table and records its writes."""

    def __init__(
        self,
        org_variables: list[dict[str, object]],
        repos: dict[str, list[dict[str, object]]] | None = None,
        *,
        fail: str | None = None,
    ) -> None:
        self.org_variables = org_variables
        self.repos = repos if repos is not None else {"repo-a": [], "repo-b": []}
        self.fail = fail
        self.writes: list[tuple[str, str, dict[str, object]]] = []

    def read_json_paginated(self, endpoint: str, key: str | None = None) -> list[object]:
        if self.fail is not None and endpoint.startswith(self.fail):
            cmd = ("gh", "api", "--paginate", endpoint)
            raise subprocess.CalledProcessError(1, cmd, "", "HTTP 403: Resource not accessible")
        if endpoint == f"orgs/{ORG}/actions/variables":
            assert key == "variables"
            return list(self.org_variables)
        if endpoint == f"orgs/{ORG}/repos?type=all":
            assert key is None
            return [_repo(name) for name in self.repos]
        for name, variables in self.repos.items():
            if endpoint == f"repos/{ORG}/{name}/actions/variables":
                assert key == "variables"
                return list(variables)
        msg = f"unexpected endpoint {endpoint}"
        raise AssertionError(msg)

    def write_json(self, method: str, endpoint: str, body: dict[str, object]) -> None:
        self.writes.append((method, endpoint, body))


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeGitHub:
    gh = FakeGitHub(_published())
    monkeypatch.setattr(trust_publish.github, "read_json_paginated", gh.read_json_paginated)
    monkeypatch.setattr(trust_publish.github, "write_json", gh.write_json)
    return gh


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))


def _write_identities(tmp_path: Path) -> None:
    d = tmp_path / ".config" / "vergil"
    d.mkdir(parents=True, exist_ok=True)
    (d / "identities.toml").write_text(_IDENTITIES)


def _set_mode(monkeypatch: pytest.MonkeyPatch, mode: IdentityMode) -> None:
    monkeypatch.setattr(vrg_trusted_authors.identity_mode, "current_mode", lambda: mode)


class TestPublish:
    def test_publish_sets_both_variables(self, fake: FakeGitHub) -> None:
        fake.org_variables = [_org_variable("VRG_AUTOMATION_APP", "example-org-automation")]
        publish(ORG, AUTHORS)
        assert fake.writes == [
            (
                "POST",
                f"orgs/{ORG}/actions/variables",
                {
                    "name": "VRG_TRUSTED_AUTHORS",
                    "value": render_actions_value(AUTHORS),
                    "visibility": "all",
                },
            ),
            (
                "PATCH",
                f"orgs/{ORG}/actions/variables/VRG_AUTOMATION_APP",
                {
                    "name": "VRG_AUTOMATION_APP",
                    "value": "example-org-automation",
                    "visibility": "all",
                },
            ),
        ]
        # The published value carries every listed org, not only this one.
        published = parse_actions_value(str(fake.writes[0][2]["value"]), where="test")
        assert published == AUTHORS

    def test_publish_refuses_when_repo_shadow_exists(self, fake: FakeGitHub) -> None:
        fake.repos = {"repo-a": [_repo_variable("vrg_trusted_authors", "{}")], "repo-b": []}
        with pytest.raises(PublishRefusedError, match=rf"{ORG}/repo-a: repository variable"):
            publish(ORG, AUTHORS)
        assert fake.writes == []

    def test_publish_refuses_unlisted_org(self, fake: FakeGitHub) -> None:
        with pytest.raises(ValueError, match="not a Vergil org"):
            publish("example-unlisted-org", AUTHORS)
        assert fake.writes == []

    def test_publish_write_error_raises(
        self, fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def _fail(method: str, endpoint: str, body: dict[str, object]) -> None:
            raise subprocess.CalledProcessError(1, ("gh", "api", endpoint), "", "HTTP 403")

        monkeypatch.setattr(trust_publish.github, "write_json", _fail)
        with pytest.raises(TrustPublishError, match=rf"PATCH orgs/{ORG}/actions/variables/"):
            publish(ORG, AUTHORS)

    def test_cli_publish_runs_only_as_human(
        self,
        fake: FakeGitHub,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        _write_identities(tmp_path)
        for mode in (IdentityMode.USER, IdentityMode.AUDIT, IdentityMode.AUTOMATION):
            _set_mode(monkeypatch, mode)
            assert vrg_trusted_authors.main(["publish", "--org", ORG]) == 1
            assert "runs only as the human" in capsys.readouterr().err
        assert fake.writes == []
        _set_mode(monkeypatch, IdentityMode.HUMAN)
        assert vrg_trusted_authors.main(["publish", "--org", ORG]) == 0
        assert [name for _, _, body in fake.writes for name in [body["name"]]] == list(
            ORG_VARIABLES
        )


class TestCheck:
    def test_check_clean(self, fake: FakeGitHub) -> None:
        result = check(ORG)
        assert result.findings == []
        assert result.shadows == []
        assert result.values == expected_values(ORG, AUTHORS)

    @pytest.mark.parametrize(
        ("variables", "expected"),
        [
            (
                [_org_variable("VRG_AUTOMATION_APP", "example-org-automation")],
                "example-org: org variable VRG_TRUSTED_AUTHORS is missing",
            ),
            (
                [_org_variable("VRG_TRUSTED_AUTHORS", render_actions_value(AUTHORS))],
                "example-org: org variable VRG_AUTOMATION_APP is missing",
            ),
            (
                [
                    _org_variable("VRG_TRUSTED_AUTHORS", "not json"),
                    _org_variable("VRG_AUTOMATION_APP", "example-org-automation"),
                ],
                "example-org: org variable VRG_TRUSTED_AUTHORS is invalid: invalid JSON",
            ),
            (
                [
                    _org_variable("VRG_TRUSTED_AUTHORS", json.dumps({"human": ["example-human"]})),
                    _org_variable("VRG_AUTOMATION_APP", "example-org-automation"),
                ],
                "example-org: org variable VRG_TRUSTED_AUTHORS is invalid: trusted_authors:"
                " 'agents' is missing",
            ),
            (
                [
                    _org_variable("VRG_TRUSTED_AUTHORS", render_actions_value(AUTHORS)),
                    _org_variable("VRG_AUTOMATION_APP", "example-org-automation[bot]"),
                ],
                "example-org: org variable VRG_AUTOMATION_APP is invalid: it has the '[bot]'"
                " suffix",
            ),
            (
                [
                    _org_variable("VRG_TRUSTED_AUTHORS", render_actions_value(AUTHORS)),
                    _org_variable("VRG_AUTOMATION_APP", " "),
                ],
                "example-org: org variable VRG_AUTOMATION_APP is invalid: it is empty",
            ),
            (
                [
                    _org_variable("VRG_TRUSTED_AUTHORS", render_actions_value(AUTHORS)),
                    _org_variable("VRG_AUTOMATION_APP", "example-org-automation "),
                ],
                "example-org: org variable VRG_AUTOMATION_APP is invalid: it has surrounding"
                " whitespace",
            ),
            (
                [
                    _org_variable("VRG_TRUSTED_AUTHORS", render_actions_value(AUTHORS)),
                    _org_variable("VRG_AUTOMATION_APP", "app/example-org-automation"),
                ],
                "example-org: org variable VRG_AUTOMATION_APP is invalid: it has the 'app/' prefix",
            ),
            (
                [
                    _org_variable("VRG_TRUSTED_AUTHORS", render_actions_value(AUTHORS)),
                    _org_variable("VRG_AUTOMATION_APP", "example-other-automation"),
                ],
                "example-org: org variable VRG_AUTOMATION_APP is 'example-other-automation',"
                " but VRG_TRUSTED_AUTHORS names 'example-org-automation' for example-org",
            ),
            (
                [
                    _org_variable(
                        "VRG_TRUSTED_AUTHORS",
                        render_actions_value(
                            TrustedAuthors(
                                human=AUTHORS.human,
                                agents=AUTHORS.agents,
                                orgs={OTHER_ORG: AUTHORS.orgs[OTHER_ORG]},
                            )
                        ),
                    ),
                    _org_variable("VRG_AUTOMATION_APP", "example-org-automation"),
                ],
                "example-org: org variable VRG_TRUSTED_AUTHORS has no stanza for example-org",
            ),
            (
                [
                    _org_variable("VRG_TRUSTED_AUTHORS", render_actions_value(AUTHORS), "private"),
                    _org_variable("VRG_AUTOMATION_APP", "example-org-automation"),
                ],
                "example-org: org variable VRG_TRUSTED_AUTHORS has visibility 'private', not 'all'",
            ),
        ],
    )
    def test_check_flags_missing_or_invalid(
        self, fake: FakeGitHub, variables: list[dict[str, object]], expected: str
    ) -> None:
        fake.org_variables = variables
        result = check(ORG)
        assert len(result.findings) == 1
        assert result.findings[0].startswith(expected)
        assert result.shadows == []

    def test_check_flags_repo_level_shadow(self, fake: FakeGitHub) -> None:
        fake.repos = {
            "repo-a": [_repo_variable("UNRELATED", "x")],
            "repo-b": [
                _repo_variable("VRG_AUTOMATION_APP", "example-shadow"),
                _repo_variable("VRG_TRUSTED_AUTHORS", "{}"),
            ],
        }
        result = check(ORG)
        assert result.shadows == [
            f"{ORG}/repo-b: repository variable VRG_AUTOMATION_APP shadows the org variable"
            " in this repo's jobs",
            f"{ORG}/repo-b: repository variable VRG_TRUSTED_AUTHORS shadows the org variable"
            " in this repo's jobs",
        ]
        assert result.findings == result.shadows

    @pytest.mark.parametrize(
        "failing",
        [f"orgs/{ORG}/actions/variables", f"orgs/{ORG}/repos", f"repos/{ORG}/repo-b/"],
    )
    def test_check_api_error_raises(self, fake: FakeGitHub, failing: str) -> None:
        fake.fail = failing
        with pytest.raises(TrustPublishError, match=rf"(?s)GET {failing}.* failed: .*HTTP 403"):
            check(ORG)

    def test_check_unknown_shape_raises(self, fake: FakeGitHub) -> None:
        fake.org_variables = [{"name": "VRG_TRUSTED_AUTHORS"}]
        with pytest.raises(TrustPublishError, match="no string 'value'"):
            check(ORG)

    def test_check_item_not_an_object_raises(self, fake: FakeGitHub) -> None:
        fake.org_variables = cast(
            "list[dict[str, object]]", cast("object", ["VRG_TRUSTED_AUTHORS"])
        )
        with pytest.raises(TrustPublishError, match="an item that is not an object"):
            check(ORG)

    def test_cli_check_clean_without_values_out(
        self, fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _set_mode(monkeypatch, IdentityMode.HUMAN)
        assert vrg_trusted_authors.main(["check", "--org", ORG]) == 0
        assert capsys.readouterr().out == "trusted-authors variables are clean in example-org\n"

    def test_check_writes_values_to_summary(
        self,
        fake: FakeGitHub,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        _set_mode(monkeypatch, IdentityMode.AUTOMATION)
        fake.org_variables = [_org_variable("VRG_AUTOMATION_APP", "example-org-automation")]
        out = tmp_path / "values.json"
        assert vrg_trusted_authors.main(["check", "--org", ORG, "--values-out", str(out)]) == 1
        assert json.loads(out.read_text()) == {
            ORG: {"VRG_AUTOMATION_APP": "example-org-automation"}
        }
        assert "FINDING: example-org: org variable VRG_TRUSTED_AUTHORS is missing" in (
            capsys.readouterr().out
        )

    @pytest.mark.parametrize("mode", [IdentityMode.USER, IdentityMode.AUDIT])
    def test_check_refuses_agent_mode(
        self,
        fake: FakeGitHub,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        mode: IdentityMode,
    ) -> None:
        _set_mode(monkeypatch, mode)
        reads: list[str] = []
        monkeypatch.setattr(
            trust_publish.github,
            "read_json_paginated",
            lambda endpoint, key=None: reads.append(endpoint) or [],
        )
        assert vrg_trusted_authors.main(["check", "--org", ORG]) == 2
        assert "an agent mode" in capsys.readouterr().err
        assert reads == []

    def test_check_refuses_unresolvable_identity(
        self, fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        def _unresolvable() -> IdentityMode:
            msg = "the token belongs to someone else"
            raise vrg_trusted_authors.AutomationIdentityError(msg)

        monkeypatch.setattr(vrg_trusted_authors.identity_mode, "current_mode", _unresolvable)
        assert vrg_trusted_authors.main(["check", "--org", ORG]) == 2
        assert "could not be resolved" in capsys.readouterr().err

    def test_check_runs_as_automation(
        self,
        fake: FakeGitHub,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        # Under Actions with no configuration at all: --org needs none.
        monkeypatch.setenv("GITHUB_ACTIONS", "true")
        _set_mode(monkeypatch, IdentityMode.AUTOMATION)
        out = tmp_path / "values.json"
        assert vrg_trusted_authors.main(["check", "--org", ORG, "--values-out", str(out)]) == 0
        assert json.loads(out.read_text()) == {ORG: expected_values(ORG, AUTHORS)}
        assert "clean in example-org" in capsys.readouterr().out

    def test_check_api_error_exits_2(
        self, fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _set_mode(monkeypatch, IdentityMode.AUTOMATION)
        fake.fail = f"orgs/{ORG}/repos"
        assert vrg_trusted_authors.main(["check", "--org", ORG]) == 2
        assert "HTTP 403" in capsys.readouterr().err

    @pytest.mark.parametrize(
        ("error", "expected"),
        [
            (
                github.NoInstallationError(ORG, ["other-org"]),
                f"no installation for owner '{ORG}'. Known installations: other-org.",
            ),
            (
                github.AppAuthError(ORG, "123", Path("/key.pem"), "the key was rejected"),
                "the key was rejected",
            ),
            (
                github.MissingGitHubTokenError(4, ["gh", "api"], "", "no token"),
                f"GET orgs/{ORG}/actions/variables failed",
            ),
            (gh_version.GhVersionError("gh 2.0.0 is older than 2.97.0"), "older than 2.97.0"),
        ],
    )
    def test_check_auth_or_setup_error_exits_2(
        self,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        error: Exception,
        expected: str,
    ) -> None:
        # issue #5079: a check that read nothing "could not run" (2), never
        # "found a problem" (1), the code cli_main would give these.
        _set_mode(monkeypatch, IdentityMode.AUTOMATION)

        def _fail(*_args: object, **_kwargs: object) -> list[object]:
            raise error

        monkeypatch.setattr(trust_publish.github, "read_json_paginated", _fail)
        assert vrg_trusted_authors.main(["check", "--org", ORG]) == 2
        captured = capsys.readouterr()
        assert expected in captured.err
        assert "FINDING" not in captured.out

    def test_check_missing_token_names_the_fix(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # A missing token that escapes the reads unwrapped is "could not run"
        # too, with the configuration fix in its message.
        _set_mode(monkeypatch, IdentityMode.AUTOMATION)

        def _fail(_org: str) -> object:
            raise github.MissingGitHubTokenError(4, ["gh", "api"], "", "no token")

        monkeypatch.setattr(vrg_trusted_authors.trust_publish, "check", _fail)
        assert vrg_trusted_authors.main(["check", "--org", ORG]) == 2
        assert "vrg-trusted-authors: no GitHub token available" in capsys.readouterr().err


class TestRender:
    def test_render_matches_publish(
        self,
        fake: FakeGitHub,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        _write_identities(tmp_path)
        _set_mode(monkeypatch, IdentityMode.HUMAN)
        fake.org_variables = []
        assert vrg_trusted_authors.main(["publish", "--org", ORG]) == 0
        capsys.readouterr()
        assert vrg_trusted_authors.main(["render", "--org", ORG]) == 0
        rendered = json.loads(capsys.readouterr().out)
        published = {str(body["name"]): str(body["value"]) for _, _, body in fake.writes}
        assert rendered == {ORG: published}

    def test_render_every_org_without_github(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        def _no_github(*args: object, **kwargs: object) -> list[object]:
            msg = "render must not call GitHub"
            raise AssertionError(msg)

        monkeypatch.setattr(trust_publish.github, "read_json_paginated", _no_github)
        _write_identities(tmp_path)
        assert vrg_trusted_authors.main(["render"]) == 0
        rendered = json.loads(capsys.readouterr().out)
        assert rendered == {
            ORG: expected_values(ORG, AUTHORS),
            OTHER_ORG: expected_values(OTHER_ORG, AUTHORS),
        }
        assert rendered[OTHER_ORG]["VRG_AUTOMATION_APP"] == "example-other-automation"

    def test_render_unlisted_org_exits_1(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _write_identities(tmp_path)
        assert vrg_trusted_authors.main(["render", "--org", "example-unlisted-org"]) == 1
        assert "not a Vergil org" in capsys.readouterr().err


_ARTIFACTS_ENDPOINT = f"repos/{ORG}/.github/actions/artifacts?name=trusted-authors-values"
_RUN_ID = 4242
_OLD_STAMP = "2026-11-19T10:00:00Z"


def _run_url(run_id: int) -> str:
    return f"https://github.com/{ORG}/.github/actions/runs/{run_id}"


def _artifact(
    run_id: int = _RUN_ID,
    *,
    branch: str = "develop",
    expired: bool = False,
    created: str = _STAMP,
) -> dict[str, object]:
    return {
        "id": run_id,
        "name": "trusted-authors-values",
        "expired": expired,
        "created_at": created,
        "workflow_run": {"id": run_id, "head_branch": branch},
    }


def _run(run_id: int = _RUN_ID, **fields: object) -> dict[str, object]:
    """An Ops run as the runs endpoint answers it, with *fields* overriding it."""
    run: dict[str, object] = {
        "id": run_id,
        "path": trust_publish.OPS_WORKFLOW_PATH,
        "event": "schedule",
        "head_branch": "develop",
        "created_at": _STAMP,
        "html_url": _run_url(run_id),
    }
    run.update(fields)
    return run


def _document(values: dict[str, str], org: str = ORG) -> bytes:
    """The bytes of ``trusted-authors-values.json`` for *org* holding *values*."""
    return json.dumps({org: values}).encode()


def _failed(endpoint: str) -> subprocess.CalledProcessError:
    cmd = ("gh", "api", endpoint)
    return subprocess.CalledProcessError(1, cmd, "", "HTTP 500: Internal Server Error")


class FakeOps:
    """Answers the artifact, run and download reads of ``ops_values`` from tables.

    *files* maps a run id to the bytes the download writes as
    ``trusted-authors-values.json`` in its ``--dir``, or to ``None`` for a
    download that writes no such file.
    """

    def __init__(
        self,
        artifacts: list[dict[str, object]],
        runs: dict[int, object],
        files: dict[int, bytes | None],
        *,
        fail: str | None = None,
    ) -> None:
        self.artifacts = artifacts
        self.runs = runs
        self.files = files
        self.fail = fail
        self.downloads: list[str] = []

    def read_json_paginated(self, endpoint: str, key: str | None = None) -> list[object]:
        assert key == "artifacts"
        assert endpoint == _ARTIFACTS_ENDPOINT
        if self.fail == "artifacts":
            raise _failed(endpoint)
        return list(self.artifacts)

    def read_json(self, *args: str) -> dict[str, object] | list[object]:
        assert args[0] == "api"
        endpoint = args[1]
        run_id = int(endpoint.rsplit("/", 1)[1])
        assert endpoint == f"repos/{ORG}/.github/actions/runs/{run_id}"
        if self.fail == "run":
            raise _failed(endpoint)
        return cast("dict[str, object] | list[object]", self.runs[run_id])

    def read_output(self, *args: str) -> str:
        assert args[:2] == ("run", "download")
        assert args[args.index("--repo") + 1] == f"{ORG}/.github"
        assert args[args.index("--name") + 1] == "trusted-authors-values"
        run_id = int(args[2])
        if self.fail == "download":
            raise _failed(" ".join(args))
        self.downloads.append(args[2])
        content = self.files[run_id]
        if content is not None:
            target = Path(args[args.index("--dir") + 1]) / "trusted-authors-values.json"
            target.write_bytes(content)
        return ""


@pytest.fixture
def ops(monkeypatch: pytest.MonkeyPatch) -> FakeOps:
    gh = FakeOps(
        artifacts=[_artifact()],
        runs={_RUN_ID: _run()},
        files={_RUN_ID: _document(expected_values(ORG, AUTHORS))},
    )
    monkeypatch.setattr(trust_publish.github, "read_json_paginated", gh.read_json_paginated)
    monkeypatch.setattr(trust_publish.github, "read_json", gh.read_json)
    monkeypatch.setattr(trust_publish.github, "read_output", gh.read_output)
    return gh


def _values_with(name: str, value: str) -> dict[str, str]:
    return {**expected_values(ORG, AUTHORS), name: value}


class TestOpsValues:
    def test_reads_the_newest_develop_artifact(self, ops: FakeOps) -> None:
        # The newest artifact has the lower run id; run 10 is never looked up.
        ops.artifacts = [_artifact(10, created=_OLD_STAMP), _artifact(11, created=_STAMP)]
        ops.runs = {11: _run(11)}
        ops.files = {11: _document(expected_values(ORG, AUTHORS))}
        result = trust_publish.ops_values(ORG)
        assert result == trust_publish.OpsValues(
            org=ORG,
            run_id="11",
            created_at=_STAMP,
            url=_run_url(11),
            values=expected_values(ORG, AUTHORS),
        )
        assert ops.downloads == ["11"]

    @pytest.mark.parametrize(
        "artifacts",
        [
            pytest.param([], id="no-artifact"),
            pytest.param([_artifact(expired=True)], id="expired-only"),
            pytest.param([_artifact(branch="example-feature")], id="wrong-branch-only"),
        ],
    )
    def test_no_usable_artifact_raises(
        self, ops: FakeOps, artifacts: list[dict[str, object]]
    ) -> None:
        ops.artifacts = artifacts
        with pytest.raises(TrustPublishError, match="cannot run, and is never read as no drift"):
            trust_publish.ops_values(ORG)
        assert ops.downloads == []

    @pytest.mark.parametrize(
        "item",
        [
            pytest.param({"expired": "no", "created_at": _STAMP}, id="expired-not-bool"),
            pytest.param(
                {"expired": False, "created_at": _STAMP, "workflow_run": None},
                id="no-workflow-run",
            ),
            pytest.param(
                {
                    "expired": False,
                    "created_at": _STAMP,
                    "workflow_run": {"id": "1", "head_branch": "develop"},
                },
                id="run-id-not-int",
            ),
            pytest.param(
                {"expired": False, "created_at": _STAMP, "workflow_run": {"id": 1}},
                id="no-head-branch",
            ),
            pytest.param(
                {"expired": False, "workflow_run": {"id": 1, "head_branch": "develop"}},
                id="no-created-at",
            ),
        ],
    )
    def test_malformed_artifact_raises(self, ops: FakeOps, item: dict[str, object]) -> None:
        ops.artifacts = [item]
        with pytest.raises(TrustPublishError, match=r"GET repos/example-org/\.github"):
            trust_publish.ops_values(ORG)

    def test_artifact_list_api_error_raises(self, ops: FakeOps) -> None:
        ops.fail = "artifacts"
        with pytest.raises(TrustPublishError, match=r"GET repos/example-org/\.github/actions"):
            trust_publish.ops_values(ORG)

    def test_run_api_error_raises(self, ops: FakeOps) -> None:
        ops.fail = "run"
        with pytest.raises(TrustPublishError, match=rf"GET repos/{ORG}/\.github/actions/runs/4242"):
            trust_publish.ops_values(ORG)

    def test_run_answer_not_an_object_raises(self, ops: FakeOps) -> None:
        ops.runs = {_RUN_ID: ["not", "an", "object"]}
        with pytest.raises(TrustPublishError, match="not an object"):
            trust_publish.ops_values(ORG)

    @pytest.mark.parametrize(
        "override",
        [
            pytest.param({"path": ".github/workflows/ci.yml"}, id="other-workflow"),
            pytest.param({"path": None}, id="no-path"),
            pytest.param({"event": "push"}, id="push-event"),
            pytest.param({"event": ["schedule"]}, id="event-not-a-string"),
            pytest.param({"head_branch": "example-feature"}, id="other-branch"),
        ],
    )
    def test_run_that_is_not_the_trusted_source_raises(
        self, ops: FakeOps, override: dict[str, object]
    ) -> None:
        ops.runs = {_RUN_ID: {**_run(), **override}}
        with pytest.raises(TrustPublishError, match="is not a run of the org's Ops workflow"):
            trust_publish.ops_values(ORG)
        assert ops.downloads == []

    def test_download_error_raises(self, ops: FakeOps) -> None:
        ops.fail = "download"
        with pytest.raises(TrustPublishError, match="could not download the"):
            trust_publish.ops_values(ORG)

    def test_download_without_the_file_raises(self, ops: FakeOps) -> None:
        ops.files = {_RUN_ID: None}
        with pytest.raises(TrustPublishError, match=r"has no trusted-authors-values\.json"):
            trust_publish.ops_values(ORG)

    @pytest.mark.parametrize(
        ("content", "match"),
        [
            pytest.param(b"{not json", "is not JSON", id="not-json"),
            pytest.param(b"[]", "is not a JSON object", id="not-an-object"),
            pytest.param(b'{"example-org": "x"}', "no \\{name: value\\} object", id="entry-string"),
            pytest.param(
                b'{"example-org": {"VRG_AUTOMATION_APP": 1}}',
                "no \\{name: value\\} object",
                id="value-not-string",
            ),
            pytest.param(
                b'{"example-org": {}, "example-other-org": ["x"]}',
                "no \\{name: value\\} object",
                id="other-org-malformed",
            ),
            pytest.param(b'{"example-other-org": {}}', "has no entry for example-org", id="absent"),
        ],
    )
    def test_malformed_document_raises(self, ops: FakeOps, content: bytes, match: str) -> None:
        ops.files = {_RUN_ID: content}
        with pytest.raises(TrustPublishError, match=match):
            trust_publish.ops_values(ORG)


class TestDrift:
    def test_no_drift_reports_the_run_and_no_drift(self, ops: FakeOps) -> None:
        result = trust_publish.drift(ORG, AUTHORS)
        assert not result.differs
        assert not result.formatting_only
        assert trust_publish.drift_report(result) == [
            f"{ORG}: Ops run {_RUN_ID} ({_STAMP}) {_run_url(_RUN_ID)}",
            f"{ORG}: no drift",
        ]

    def test_header_without_run_url(self, ops: FakeOps) -> None:
        ops.runs = {_RUN_ID: _run(html_url=None)}
        lines = trust_publish.drift_report(trust_publish.drift(ORG, AUTHORS))
        assert lines[0] == f"{ORG}: Ops run {_RUN_ID} ({_STAMP})"

    def test_changed_variable_is_named_with_its_diff(self, ops: FakeOps) -> None:
        ops.files = {_RUN_ID: _document(_values_with("VRG_AUTOMATION_APP", "example-old-app"))}
        result = trust_publish.drift(ORG, AUTHORS)
        assert result.differs
        assert not result.formatting_only
        lines = trust_publish.drift_report(result)
        assert lines[1] == (
            f"DRIFT: {ORG}: the values the Ops run uploaded differ from the configuration"
        )
        assert lines[2] == "VRG_AUTOMATION_APP:"
        assert lines[3] == "--- actions artifact"
        assert lines[4] == "+++ configuration (render)"
        assert "-example-old-app" in lines
        assert "+example-org-automation" in lines
        assert "VRG_TRUSTED_AUTHORS:" not in lines

    def test_extra_and_missing_variables_are_drift(self, ops: FakeOps) -> None:
        values = {"VRG_TRUSTED_AUTHORS": expected_values(ORG, AUTHORS)["VRG_TRUSTED_AUTHORS"]}
        ops.files = {_RUN_ID: _document({**values, "EXAMPLE_EXTRA": "x"})}
        lines = trust_publish.drift_report(trust_publish.drift(ORG, AUTHORS))
        assert "EXAMPLE_EXTRA:" in lines
        assert "-x" in lines
        assert "VRG_AUTOMATION_APP:" in lines
        assert "+example-org-automation" in lines

    def test_formatting_only_difference_is_not_a_diff(self, ops: FakeOps) -> None:
        compact = expected_values(ORG, AUTHORS)["VRG_TRUSTED_AUTHORS"]
        pretty = json.dumps(json.loads(compact), indent=2)
        ops.files = {_RUN_ID: _document(_values_with("VRG_TRUSTED_AUTHORS", pretty))}
        result = trust_publish.drift(ORG, AUTHORS)
        assert result.differs
        assert result.formatting_only
        lines = trust_publish.drift_report(result)
        assert lines[1].startswith(f"DRIFT: {ORG}:")
        assert lines[2:] == ["differs only in formatting"]

    def test_formatting_only_variable_beside_a_real_drift(self, ops: FakeOps) -> None:
        compact = expected_values(ORG, AUTHORS)["VRG_TRUSTED_AUTHORS"]
        pretty = json.dumps(json.loads(compact), indent=2)
        values = {"VRG_TRUSTED_AUTHORS": pretty, "VRG_AUTOMATION_APP": "example-old-app"}
        ops.files = {_RUN_ID: _document(values)}
        result = trust_publish.drift(ORG, AUTHORS)
        assert not result.formatting_only
        lines = trust_publish.drift_report(result)
        assert "VRG_AUTOMATION_APP:" in lines
        assert "VRG_TRUSTED_AUTHORS:" not in lines

    def test_json_value_is_pretty_printed_in_the_diff(self, ops: FakeOps) -> None:
        ops.files = {_RUN_ID: _document(_values_with("VRG_TRUSTED_AUTHORS", '{"x": 1}'))}
        lines = trust_publish.drift_report(trust_publish.drift(ORG, AUTHORS))
        # The artifact's side is pretty-printed: its one line is three lines.
        assert '-  "x": 1' in lines

    def test_drift_raises_for_unlisted_org_before_any_read(self, ops: FakeOps) -> None:
        with pytest.raises(ValueError, match="not a Vergil org"):
            trust_publish.drift("example-unlisted-org", AUTHORS)


class TestDriftCli:
    def test_exit_0_when_no_drift_in_an_agent_mode(
        self,
        ops: FakeOps,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        _write_identities(tmp_path)
        _set_mode(monkeypatch, IdentityMode.USER)
        assert vrg_trusted_authors.main(["drift", "--org", ORG]) == 0
        assert f"{ORG}: no drift" in capsys.readouterr().out

    def test_exit_1_on_drift(
        self,
        ops: FakeOps,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        _write_identities(tmp_path)
        _set_mode(monkeypatch, IdentityMode.HUMAN)
        ops.files = {_RUN_ID: _document(_values_with("VRG_AUTOMATION_APP", "example-old-app"))}
        assert vrg_trusted_authors.main(["drift", "--org", ORG]) == 1
        assert "DRIFT:" in capsys.readouterr().out

    def test_exit_2_when_no_artifact_could_be_read(
        self,
        ops: FakeOps,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        _write_identities(tmp_path)
        _set_mode(monkeypatch, IdentityMode.USER)
        ops.artifacts = []
        assert vrg_trusted_authors.main(["drift", "--org", ORG]) == 2
        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err.startswith("ERROR: no unexpired trusted-authors-values artifact")

    def test_exit_2_when_not_configured(
        self, ops: FakeOps, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.delenv("VRG_TRUSTED_AUTHORS", raising=False)
        assert vrg_trusted_authors.main(["drift", "--org", ORG]) == 2
        assert capsys.readouterr().err.startswith("ERROR:")

    def test_exit_2_for_an_unlisted_org(
        self, ops: FakeOps, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _write_identities(tmp_path)
        assert vrg_trusted_authors.main(["drift", "--org", "example-unlisted-org"]) == 2
        assert "not a Vergil org" in capsys.readouterr().err

    def test_exit_2_on_a_setup_error(
        self,
        ops: FakeOps,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        _write_identities(tmp_path)

        def _no_installation(org: str, authors: TrustedAuthors) -> trust_publish.DriftResult:
            raise github.NoInstallationError(org, [])

        monkeypatch.setattr(trust_publish, "drift", _no_installation)
        assert vrg_trusted_authors.main(["drift", "--org", ORG]) == 2
        assert capsys.readouterr().err.startswith("ERROR:")

    def test_every_org_without_org_flag(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        _write_identities(tmp_path)
        _set_mode(monkeypatch, IdentityMode.USER)

        def _stub(org: str, authors: TrustedAuthors) -> trust_publish.DriftResult:
            expected = expected_values(org, authors)
            values = dict(expected)
            if org == OTHER_ORG:
                values["VRG_AUTOMATION_APP"] = "example-old-app"
            ops = trust_publish.OpsValues(
                org=org, run_id="1", created_at=_STAMP, url=None, values=values
            )
            return trust_publish.DriftResult(ops=ops, expected=expected)

        monkeypatch.setattr(trust_publish, "drift", _stub)
        assert vrg_trusted_authors.main(["drift"]) == 1
        out = capsys.readouterr().out
        assert f"{ORG}: no drift" in out
        assert f"DRIFT: {OTHER_ORG}:" in out
