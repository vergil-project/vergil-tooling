from __future__ import annotations

import itertools
import json
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

if TYPE_CHECKING:
    from collections.abc import Iterator

from vergil_tooling.lib import ci_evidence
from vergil_tooling.lib.release.confirm import (
    _CD_POLL_ATTEMPTS,
    _CD_POLL_INTERVAL,
    _CD_RUN_LOOKUP_ATTEMPTS,
    confirm_develop,
    confirm_main,
)
from vergil_tooling.lib.release.context import ReleaseContext, ReleaseError
from vergil_tooling.lib.release.run_wait import RunView
from vergil_tooling.lib.release.state import FailedJob, StateBlock, initial_state
from vergil_tooling.lib.retry import KnownResourceNotFoundError

_MOD = "vergil_tooling.lib.release.confirm"
_SHA = "abc123def456"
# What the wait returns for a run whose attempt completed.
_DONE = RunView(status="completed", conclusion="success", attempt=1, url="https://run")


def _job(
    name: str, status: str = "completed", conclusion: str | None = "success"
) -> dict[str, str | None]:
    return {"name": name, "status": status, "conclusion": conclusion}


# Reusable-workflow leaf jobs are surfaced as "<caller> / <job>".
_MAIN_JOBS_OK = [_job("docs / docs"), _job("release / release")]
_DEVELOP_JOBS_OK = [_job("docs / docs")]


def _ctx() -> ReleaseContext:
    ctx = ReleaseContext(
        repo="owner/repo",
        version="2.1.0",
        repo_root=Path("/tmp/repo"),  # noqa: S108
        version_override=None,
    )
    ctx.issue_number = 42
    # back-merge-bump records this; confirm-develop pins its CD run to it (#3329).
    ctx.bump_pr_url = "https://github.com/o/r/pull/101"
    ctx.bump_merge_sha = _SHA
    ctx.state = initial_state(version="2.1.0", cut="c" * 40, issues=(), without_deps=False)
    return ctx


@pytest.fixture(autouse=True)
def write_state() -> Iterator[MagicMock | AsyncMock]:
    """Stand in for the tracking-issue write: keep the new state on *ctx*."""

    def fake(ctx: ReleaseContext, new: StateBlock) -> None:
        ctx.state = new

    with patch(_MOD + ".write_state", side_effect=fake) as m_write:
        yield m_write


def test_watch_cd_reports_completed(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from vergil_tooling.lib.release.confirm import _watch_cd

    ctx = _ctx()
    with (
        patch(
            _MOD + ".github.read_output",
            side_effect=["12345", "https://github.com/o/r/actions/runs/12345"],
        ),
        patch(_MOD + ".wait_run_completed", return_value=_DONE),
        patch(_MOD + ".git.run"),
        patch(_MOD + ".git.read_output", return_value=_SHA),
    ):
        run_id, run_url = _watch_cd(ctx, branch="main")
    assert run_id == "12345"
    out = capsys.readouterr().out
    assert "CD workflow completed" in out
    assert "CD workflow succeeded" not in out


def test_confirm_main_success() -> None:
    ctx = _ctx()
    with (
        patch(
            _MOD + ".github.read_output",
            side_effect=[
                "12345",
                "https://github.com/o/r/actions/runs/12345",
                "https://github.com/o/r/releases/tag/v2.1.0",
            ],
        ),
        patch(_MOD + "._fetch_run_jobs", return_value=_MAIN_JOBS_OK),
        patch(_MOD + ".wait_run_completed", return_value=_DONE),
        patch(_MOD + ".git.run"),
        patch(_MOD + ".git.read_output", return_value=_SHA),
        patch(_MOD + ".git.ref_exists", return_value=True),
    ):
        confirm_main(ctx)

    assert ctx.cd_run_id == "12345"
    assert ctx.cd_run_url == "https://github.com/o/r/actions/runs/12345"
    assert ctx.tag == "v2.1.0"
    assert ctx.release_url == "https://github.com/o/r/releases/tag/v2.1.0"


def test_confirm_main_polls_until_run_appears() -> None:
    ctx = _ctx()
    with (
        patch(
            _MOD + ".github.read_output",
            side_effect=[
                "",
                "",
                "12345",
                "https://github.com/o/r/actions/runs/12345",
                "https://github.com/o/r/releases/tag/v2.1.0",
            ],
        ),
        patch(_MOD + "._fetch_run_jobs", return_value=_MAIN_JOBS_OK),
        patch(_MOD + ".wait_run_completed", return_value=_DONE),
        patch(_MOD + ".git.run"),
        patch(_MOD + ".git.read_output", return_value=_SHA),
        patch(_MOD + ".git.ref_exists", return_value=True),
        patch(_MOD + ".time.sleep"),
    ):
        confirm_main(ctx)

    assert ctx.cd_run_id == "12345"


def test_confirm_main_fails_no_cd_run() -> None:
    ctx = _ctx()
    with (
        patch(_MOD + ".github.read_output", return_value=""),
        patch(_MOD + ".git.run"),
        patch(_MOD + ".git.read_output", return_value=_SHA),
        patch(_MOD + ".time.sleep"),
        pytest.raises(ReleaseError, match="No CD workflow run found on main"),
    ):
        confirm_main(ctx)


def test_confirm_main_fails_release_job_not_found() -> None:
    # The release job is the only hard gate; a missing release job raises.
    ctx = _ctx()
    jobs = [_job("docs / docs")]  # release job absent
    with (
        patch(_MOD + "._watch_cd", return_value=("123", "https://run/123")),
        patch(_MOD + "._settled_run_jobs", return_value=jobs),
        patch(_MOD + "._verify_artifacts"),
        pytest.raises(ReleaseError, match="not found"),
    ):
        confirm_main(ctx)


def test_confirm_main_non_release_job_failure_defers_not_raises() -> None:
    # A failing docs job is recorded in the state block, not re-raised.
    ctx = _ctx()
    jobs = [_job("docs / docs", conclusion="failure"), _job("release / release")]
    with (
        patch(_MOD + "._watch_cd", return_value=("123", "https://run/123")),
        patch(_MOD + "._settled_run_jobs", return_value=jobs),
        patch(_MOD + "._verify_artifacts"),
    ):
        confirm_main(ctx)  # must NOT raise
    assert ctx.deferred_publish_failures == ["docs / docs"]
    assert ctx.state is not None
    assert ctx.state.failed_jobs == (FailedJob("main", "123", "docs / docs"),)


def test_confirm_main_fails_tag_missing() -> None:
    ctx = _ctx()
    with (
        patch(
            _MOD + ".github.read_output",
            side_effect=[
                "12345",
                "https://github.com/o/r/actions/runs/12345",
            ],
        ),
        patch(_MOD + "._fetch_run_jobs", return_value=_MAIN_JOBS_OK),
        patch(_MOD + ".wait_run_completed", return_value=_DONE),
        patch(_MOD + ".git.run"),
        patch(_MOD + ".git.read_output", return_value=_SHA),
        patch(_MOD + ".git.ref_exists", return_value=False),
        pytest.raises(ReleaseError, match="Tag.*does not exist"),
    ):
        confirm_main(ctx)


def test_confirm_main_does_not_require_develop_tag() -> None:
    """Only the release tag is checked: no ``develop-v*`` tag is required (#4770)."""
    ctx = _ctx()
    with (
        patch(
            _MOD + ".github.read_output",
            side_effect=[
                "12345",
                "https://github.com/o/r/actions/runs/12345",
                "https://github.com/o/r/releases/tag/v2.1.0",
            ],
        ),
        patch(_MOD + "._fetch_run_jobs", return_value=_MAIN_JOBS_OK),
        patch(_MOD + ".wait_run_completed", return_value=_DONE),
        patch(_MOD + ".git.run"),
        patch(_MOD + ".git.read_output", return_value=_SHA),
        patch(_MOD + ".git.ref_exists", side_effect=lambda ref: ref == "v2.1.0") as ref_exists,
    ):
        confirm_main(ctx)

    assert [c.args[0] for c in ref_exists.call_args_list] == ["v2.1.0"]
    assert ctx.tag == "v2.1.0"


def test_confirm_develop_success() -> None:
    ctx = _ctx()
    with (
        patch(
            _MOD + ".github.read_output",
            side_effect=[
                "67890",
                "https://github.com/o/r/actions/runs/67890",
            ],
        ),
        patch(_MOD + "._fetch_run_jobs", return_value=_DEVELOP_JOBS_OK),
        patch(_MOD + ".wait_run_completed", return_value=_DONE),
        patch(_MOD + ".git.run"),
        patch(_MOD + ".git.read_output", return_value=_SHA),
    ):
        confirm_develop(ctx)

    assert ctx.develop_cd_run_id == "67890"
    assert ctx.develop_cd_run_url == "https://github.com/o/r/actions/runs/67890"


def test_confirm_develop_fails_no_cd_run() -> None:
    ctx = _ctx()
    with (
        patch(_MOD + ".github.read_output", return_value=""),
        patch(_MOD + ".git.run"),
        patch(_MOD + ".git.read_output", return_value=_SHA),
        patch(_MOD + ".time.sleep"),
        pytest.raises(ReleaseError, match="No CD workflow run found on develop"),
    ):
        confirm_develop(ctx)


def test_fetch_run_jobs_parses_jobs_array() -> None:
    from vergil_tooling.lib.release.confirm import _fetch_run_jobs

    ctx = _ctx()
    payload = '{"jobs": [{"name": "docs / docs", "status": "completed", "conclusion": "success"}]}'
    with patch(_MOD + ".github.read_output", return_value=payload):
        jobs = _fetch_run_jobs(ctx, "12345")
    assert jobs == [{"name": "docs / docs", "status": "completed", "conclusion": "success"}]


def test_fetch_run_jobs_empty_output_returns_empty() -> None:
    from vergil_tooling.lib.release.confirm import _fetch_run_jobs

    ctx = _ctx()
    with patch(_MOD + ".github.read_output", return_value=""):
        assert _fetch_run_jobs(ctx, "12345") == []


def test_find_job_substring_matches_reusable_leaf() -> None:
    from vergil_tooling.lib.cd_runs import is_docs_job
    from vergil_tooling.lib.release.confirm import _find_job

    jobs = [_job("docs / docs"), _job("release / release")]
    matched = _find_job(jobs, is_docs_job)
    assert matched is not None
    assert matched["name"] == "docs / docs"
    assert _find_job(jobs, lambda name: "missing" in name) is None


def test_settled_run_jobs_polls_until_leaf_conclusion_settles() -> None:
    """Regression #1611: a reusable-workflow leaf whose conclusion lags the
    run-level status is polled until it settles, not read once."""
    from vergil_tooling.lib.cd_runs import is_docs_job, is_release_job
    from vergil_tooling.lib.release.confirm import _settled_run_jobs

    ctx = _ctx()
    lagging = [
        _job("docs / docs", status="in_progress", conclusion=None),
        _job("release / release"),
    ]
    settled = [_job("docs / docs"), _job("release / release")]
    with (
        patch(_MOD + "._fetch_run_jobs", side_effect=[lagging, settled]),
        patch(_MOD + ".time.sleep") as sleep,
    ):
        jobs = _settled_run_jobs(ctx, "12345", (is_docs_job, is_release_job))
    assert jobs == settled
    sleep.assert_called_once()


def test_poll_attempts_constant() -> None:
    assert _CD_POLL_ATTEMPTS == 30


def test_run_lookup_budget_is_about_ten_minutes() -> None:
    assert _CD_RUN_LOOKUP_ATTEMPTS == 60
    assert _CD_RUN_LOOKUP_ATTEMPTS * _CD_POLL_INTERVAL == 600


def test_poll_for_run_lists_without_branch_filter_and_matches_head_branch() -> None:
    """The lookup must not pass --branch (#5645); it matches headSha and headBranch."""
    from vergil_tooling.lib.release.confirm import _poll_for_run

    with patch(_MOD + ".github.read_output", return_value="777") as read:
        assert _poll_for_run("owner/repo", "develop", _SHA) == "777"

    args = read.call_args.args
    assert "--branch" not in args
    assert args[args.index("--limit") + 1] == "20"
    assert args[args.index("--json") + 1] == "databaseId,headSha,headBranch"
    jq = args[args.index("--jq") + 1]
    assert f'.headSha == "{_SHA}" and .headBranch == "develop"' in jq
    assert jq.endswith("[0].databaseId // empty")


def test_confirm_main_finds_run_the_branch_filtered_listing_omits() -> None:
    """A run the branch-filtered listing lags on is found via the unfiltered query."""
    ctx = _ctx()
    with (
        patch(
            _MOD + ".github.read_output",
            side_effect=[
                "12345",
                "https://github.com/o/r/actions/runs/12345",
                "https://github.com/o/r/releases/tag/v2.1.0",
            ],
        ) as read,
        patch(_MOD + "._fetch_run_jobs", return_value=_MAIN_JOBS_OK),
        patch(_MOD + ".wait_run_completed", return_value=_DONE),
        patch(_MOD + ".git.run"),
        patch(_MOD + ".git.read_output", return_value=_SHA),
        patch(_MOD + ".git.ref_exists", return_value=True),
    ):
        confirm_main(ctx)

    assert ctx.cd_run_id == "12345"
    list_call = read.call_args_list[0].args
    assert list_call[:4] == ("run", "list", "--repo", "owner/repo")
    assert "--branch" not in list_call


def test_confirm_develop_finds_run_via_unfiltered_listing() -> None:
    ctx = _ctx()
    with (
        patch(_MOD + ".github.read_output", side_effect=["67890", "https://run/67890"]) as read,
        patch(_MOD + "._fetch_run_jobs", return_value=_DEVELOP_JOBS_OK),
        patch(_MOD + ".wait_run_completed", return_value=_DONE),
        patch(_MOD + ".git.run"),
        patch(_MOD + ".git.read_output", return_value=_SHA),
    ):
        confirm_develop(ctx)

    assert ctx.develop_cd_run_id == "67890"
    list_call = read.call_args_list[0].args
    assert "--branch" not in list_call
    assert f'.headSha == "{_SHA}" and .headBranch == "develop"' in list_call[-1]


def test_no_matching_run_fails_naming_query_and_wait() -> None:
    from vergil_tooling.lib.release.confirm import _poll_for_run

    with (
        patch(_MOD + ".github.read_output", return_value="") as read,
        patch(_MOD + ".time.sleep") as sleep,
        pytest.raises(ReleaseError) as excinfo,
    ):
        _poll_for_run("owner/repo", "main", _SHA)

    err = excinfo.value
    assert err.phase == "confirm-main"
    assert str(err).startswith(f"No CD workflow run found on main for commit {_SHA[:12]}.")
    assert err.command == (
        "gh run list --repo owner/repo --workflow cd.yml --limit 20 "
        "--json databaseId,headSha,headBranch"
    )
    assert err.command in str(err)
    assert "no --branch filter" in str(err)
    assert "waited 600 seconds (60 attempts at 10 seconds)" in str(err)
    assert read.call_count == _CD_RUN_LOOKUP_ATTEMPTS
    assert sleep.call_count == _CD_RUN_LOOKUP_ATTEMPTS


def test_confirm_main_prints_run_url_before_watching(
    capsys: pytest.CaptureFixture[str],
) -> None:
    ctx = _ctx()
    watch_output: list[str] = []

    def fake_watch(*_args: object, **_kwargs: object) -> RunView:
        watch_output.append(capsys.readouterr().out)
        return _DONE

    with (
        patch(
            _MOD + ".github.read_output",
            side_effect=[
                "12345",
                "https://github.com/o/r/actions/runs/12345",
                "https://github.com/o/r/releases/tag/v2.1.0",
            ],
        ),
        patch(_MOD + "._fetch_run_jobs", return_value=_MAIN_JOBS_OK),
        patch(_MOD + ".wait_run_completed", side_effect=fake_watch),
        patch(_MOD + ".git.run"),
        patch(_MOD + ".git.read_output", return_value=_SHA),
        patch(_MOD + ".git.ref_exists", return_value=True),
    ):
        confirm_main(ctx)

    assert "https://github.com/o/r/actions/runs/12345" in watch_output[0]


def test_confirm_develop_prints_run_url_before_watching(
    capsys: pytest.CaptureFixture[str],
) -> None:
    ctx = _ctx()
    watch_output: list[str] = []

    def fake_watch(*_args: object, **_kwargs: object) -> RunView:
        watch_output.append(capsys.readouterr().out)
        return _DONE

    with (
        patch(
            _MOD + ".github.read_output",
            side_effect=[
                "67890",
                "https://github.com/o/r/actions/runs/67890",
            ],
        ),
        patch(_MOD + "._fetch_run_jobs", return_value=_DEVELOP_JOBS_OK),
        patch(_MOD + ".wait_run_completed", side_effect=fake_watch),
        patch(_MOD + ".git.run"),
        patch(_MOD + ".git.read_output", return_value=_SHA),
    ):
        confirm_develop(ctx)

    assert "https://github.com/o/r/actions/runs/67890" in watch_output[0]


def test_verify_release_job_success_returns() -> None:
    from vergil_tooling.lib.release.confirm import _verify_release_job

    _verify_release_job([_job("release / release")])  # no raise


def test_verify_release_job_failure_raises() -> None:
    from vergil_tooling.lib.release.confirm import _verify_release_job

    with pytest.raises(ReleaseError, match="did not succeed"):
        _verify_release_job([_job("release / release", conclusion="failure")])


def test_verify_release_job_missing_raises() -> None:
    from vergil_tooling.lib.release.confirm import _verify_release_job

    with pytest.raises(ReleaseError, match="not found"):
        _verify_release_job([_job("docs / docs")])


def test_verify_release_job_is_exact_not_substring() -> None:
    from vergil_tooling.lib.release.confirm import _verify_release_job

    # a "release-notes" job must NOT satisfy the hard gate
    with pytest.raises(ReleaseError, match="not found"):
        _verify_release_job([_job("release-notes / build")])


def test_verify_release_job_accepts_inline_release_job() -> None:
    from vergil_tooling.lib.release.confirm import _verify_release_job

    # vergil-actions defines the reusable cd-release workflow and cannot call
    # itself, so its CD runs an inline job surfaced as "cd / release" rather
    # than the reusable leaf "release / release" (#2001). The leaf segment is
    # still "release", so the hard gate must accept it.
    _verify_release_job([_job("cd / release")])  # no raise


def test_release_job_name_constant() -> None:
    from vergil_tooling.lib.release.confirm import _RELEASE_JOB_NAME

    assert _RELEASE_JOB_NAME == "release / release"


def test_confirm_main_defers_docker_publish_failure() -> None:
    ctx = _ctx()
    jobs = [
        _job("release / release"),
        _job("docker-publish / publish: prod-base:latest", conclusion="failure"),
    ]
    with (
        patch(_MOD + "._watch_cd", return_value=("123", "https://run/123")),
        patch(_MOD + "._settled_run_jobs", return_value=jobs),
        patch(_MOD + "._verify_artifacts"),
    ):
        confirm_main(ctx)  # must NOT raise
    assert ctx.deferred_publish_failures == ["docker-publish / publish: prod-base:latest"]
    assert ctx.cd_run_id == "123"


def test_confirm_main_release_failure_still_raises() -> None:
    ctx = _ctx()
    jobs = [_job("release / release", conclusion="failure")]
    with (
        patch(_MOD + "._watch_cd", return_value=("123", "https://run/123")),
        patch(_MOD + "._settled_run_jobs", return_value=jobs),
        patch(_MOD + "._verify_artifacts"),
        pytest.raises(ReleaseError, match="did not succeed"),
    ):
        confirm_main(ctx)
    assert ctx.deferred_publish_failures == []


def test_confirm_main_clean_run_defers_nothing() -> None:
    ctx = _ctx()
    with (
        patch(_MOD + "._watch_cd", return_value=("123", "https://run/123")),
        patch(_MOD + "._settled_run_jobs", return_value=_MAIN_JOBS_OK),
        patch(_MOD + "._verify_artifacts"),
    ):
        confirm_main(ctx)
    assert ctx.deferred_publish_failures == []


def test_confirm_develop_defers_docs_failure() -> None:
    ctx = _ctx()
    jobs = [_job("docs / docs", conclusion="failure")]
    with (
        patch(_MOD + "._watch_cd", return_value=("9", "https://run/9")),
        patch(_MOD + "._settled_run_jobs", return_value=jobs),
    ):
        confirm_develop(ctx)  # must NOT raise
    assert ctx.deferred_publish_failures == ["docs / docs"]
    assert ctx.state is not None
    assert ctx.state.failed_jobs == (FailedJob("develop", "9", "docs / docs"),)
    assert ctx.develop_cd_run_id == "9"


def test_confirm_develop_clean_defers_nothing() -> None:
    ctx = _ctx()
    with (
        patch(_MOD + "._watch_cd", return_value=("9", "https://run/9")),
        patch(_MOD + "._settled_run_jobs", return_value=_DEVELOP_JOBS_OK),
    ):
        confirm_develop(ctx)
    assert ctx.deferred_publish_failures == []


def test_confirm_main_marks_stage_warn_on_deferral() -> None:
    """A deferred publish failure downgrades confirm-main's stage row to ⚠."""
    ctx = _ctx()
    jobs = [
        _job("release / release"),
        _job("docker-publish / publish: prod-base:latest", conclusion="failure"),
    ]
    with (
        patch(_MOD + "._watch_cd", return_value=("123", "https://run/123")),
        patch(_MOD + "._settled_run_jobs", return_value=jobs),
        patch(_MOD + "._verify_artifacts"),
        patch(_MOD + ".progress.mark_warn") as mark_warn,
    ):
        confirm_main(ctx)
    mark_warn.assert_called_once()
    assert "docker-publish" in mark_warn.call_args.args[0]


def test_confirm_main_clean_run_does_not_mark_warn() -> None:
    """A fully-clean confirm-main keeps its ✓ — mark_warn is never called."""
    ctx = _ctx()
    with (
        patch(_MOD + "._watch_cd", return_value=("123", "https://run/123")),
        patch(_MOD + "._settled_run_jobs", return_value=_MAIN_JOBS_OK),
        patch(_MOD + "._verify_artifacts"),
        patch(_MOD + ".progress.mark_warn") as mark_warn,
    ):
        confirm_main(ctx)
    mark_warn.assert_not_called()


def test_confirm_develop_marks_stage_warn_on_deferral() -> None:
    """A deferred publish failure downgrades confirm-develop's stage row to ⚠,
    and is recorded beside the jobs already deferred on main, which it keeps."""
    ctx = _ctx()
    main_job = FailedJob("main", "1", "docker-publish / publish: prod-base:latest")
    assert ctx.state is not None
    ctx.state = replace(ctx.state, failed_jobs=(main_job,))
    jobs = [_job("docker-publish / publish: dev-base:latest", conclusion="failure")]
    with (
        patch(_MOD + "._watch_cd", return_value=("9", "https://run/9")),
        patch(_MOD + "._settled_run_jobs", return_value=jobs),
        patch(_MOD + ".progress.mark_warn") as mark_warn,
    ):
        confirm_develop(ctx)
    mark_warn.assert_called_once()
    assert "docker-publish" in mark_warn.call_args.args[0]
    assert ctx.state.failed_jobs == (
        main_job,
        FailedJob("develop", "9", "docker-publish / publish: dev-base:latest"),
    )


def test_confirm_develop_clean_run_does_not_mark_warn() -> None:
    ctx = _ctx()
    with (
        patch(_MOD + "._watch_cd", return_value=("9", "https://run/9")),
        patch(_MOD + "._settled_run_jobs", return_value=_DEVELOP_JOBS_OK),
        patch(_MOD + ".progress.mark_warn") as mark_warn,
    ):
        confirm_develop(ctx)
    mark_warn.assert_not_called()


def test_settled_run_jobs_exhaust_returns_last_snapshot() -> None:
    """When no expected job ever settles, _settled_run_jobs exhausts all
    attempts and returns the final (unsettled) jobs snapshot."""
    from vergil_tooling.lib.cd_runs import is_release_job
    from vergil_tooling.lib.release.confirm import (
        _JOB_SETTLE_ATTEMPTS,
        _settled_run_jobs,
    )

    ctx = _ctx()
    # Jobs that never contain the expected "release" job.
    unsettled = [_job("docs / docs")]
    with (
        patch(
            _MOD + "._fetch_run_jobs",
            return_value=unsettled,
        ) as mock_fetch,
        patch(_MOD + ".time.sleep") as mock_sleep,
    ):
        result = _settled_run_jobs(ctx, "runid", (is_release_job,))

    assert result == unsettled
    assert mock_fetch.call_count == _JOB_SETTLE_ATTEMPTS
    # sleep is called between attempts (not after the last one)
    assert mock_sleep.call_count == _JOB_SETTLE_ATTEMPTS - 1


def test_confirm_main_settles_on_release_leaf_not_first_release_job() -> None:
    """Regression #3102: cd-release's package jobs (vergil-actions#905) surface
    as ``release / package-matrix`` etc. and finish before ``release / release``.
    The settle wait must key on the release leaf, not the first job whose name
    contains "release", or the #1611 race returns."""
    ctx = _ctx()
    lagging = [
        _job("release / package-matrix"),
        _job("release / release", status="in_progress", conclusion=None),
    ]
    settled = [_job("release / package-matrix"), _job("release / release")]
    with (
        patch(_MOD + "._watch_cd", return_value=("123", "https://run/123")),
        patch(_MOD + "._fetch_run_jobs", side_effect=[lagging, settled]) as fetch,
        patch(_MOD + ".time.sleep") as sleep,
        patch(_MOD + "._verify_artifacts"),
    ):
        confirm_main(ctx)
    assert fetch.call_count == 2
    sleep.assert_called_once()
    assert ctx.deferred_publish_failures == []


def test_confirm_main_release_skipped_after_package_sign_failure_raises() -> None:
    """#3102: when ``release / package-sign`` fails, ``release / release`` is
    skipped; the settled release job did not succeed, so confirm fails."""
    ctx = _ctx()
    jobs = [
        _job("release / package-matrix"),
        _job("release / package-build / linux-amd64"),
        _job("release / package-sign", conclusion="failure"),
        _job("release / release", conclusion="skipped"),
    ]
    with (
        patch(_MOD + "._watch_cd", return_value=("123", "https://run/123")),
        patch(_MOD + "._fetch_run_jobs", return_value=jobs) as fetch,
        patch(_MOD + ".time.sleep") as sleep,
        patch(_MOD + "._verify_artifacts"),
        pytest.raises(ReleaseError, match="did not succeed"),
    ):
        confirm_main(ctx)
    fetch.assert_called_once()
    sleep.assert_not_called()


def test_confirm_main_settles_on_inline_release_job() -> None:
    """#2001 + #3102: vergil-actions' own inline ``cd / release`` job is the
    release leaf the settle wait keys on."""
    ctx = _ctx()
    lagging = [_job("cd / release", status="queued", conclusion=None)]
    settled = [_job("cd / release")]
    with (
        patch(_MOD + "._watch_cd", return_value=("123", "https://run/123")),
        patch(_MOD + "._fetch_run_jobs", side_effect=[lagging, settled]) as fetch,
        patch(_MOD + ".time.sleep"),
        patch(_MOD + "._verify_artifacts"),
    ):
        confirm_main(ctx)
    assert fetch.call_count == 2


def test_confirm_develop_still_settles_on_docs_substring() -> None:
    """The docs settle keeps its substring match (``docs / docs``)."""
    ctx = _ctx()
    lagging = [_job("docs / docs", status="in_progress", conclusion=None)]
    with (
        patch(_MOD + "._watch_cd", return_value=("9", "https://run/9")),
        patch(_MOD + "._fetch_run_jobs", side_effect=[lagging, _DEVELOP_JOBS_OK]) as fetch,
        patch(_MOD + ".time.sleep"),
    ):
        confirm_develop(ctx)
    assert fetch.call_count == 2


# --- #3137: a just-listed CD run (or just-published release) may 404 briefly ---

_RETRY_SLEEP = "vergil_tooling.lib.retry.time.sleep"
_RETRY_CLOCK = "vergil_tooling.lib.retry.time.monotonic"


def _not_found(stderr: str = "HTTP 404: Not Found") -> subprocess.CalledProcessError:
    return subprocess.CalledProcessError(1, ["gh"], output="", stderr=stderr)


def test_watch_cd_retries_404_on_just_listed_run_url() -> None:
    """The 2.1.232 failure: `gh run list` returned the run, `gh run view` 404'd."""
    from vergil_tooling.lib.release.confirm import _watch_cd

    url = "https://github.com/o/r/actions/runs/37784562892"
    with (
        patch(
            _MOD + ".github.read_output",
            side_effect=["37784562892", _not_found(), url],
        ),
        patch(_MOD + ".wait_run_completed", return_value=_DONE),
        patch(_MOD + ".git.run"),
        patch(_MOD + ".git.read_output", return_value=_SHA),
        patch(_RETRY_SLEEP) as sleep,
    ):
        assert _watch_cd(_ctx(), branch="main") == ("37784562892", url)
    sleep.assert_called_once()


def test_watch_cd_persistent_404_fails_with_clear_error() -> None:
    from vergil_tooling.lib.release.confirm import _watch_cd

    def read_output(*args: str) -> str:
        if args[:2] == ("run", "list"):
            return "37784562892"
        raise _not_found()

    with (
        patch(_MOD + ".github.read_output", side_effect=read_output),
        patch(_MOD + ".wait_run_completed", return_value=_DONE) as watch,
        patch(_MOD + ".git.run"),
        patch(_MOD + ".git.read_output", return_value=_SHA),
        patch(_RETRY_SLEEP),
        # Each clock read advances 10s, so the 60s budget runs out quickly.
        patch(_RETRY_CLOCK, side_effect=itertools.count(0.0, 10.0)),
        pytest.raises(
            KnownResourceNotFoundError,
            match="CD run 37784562892 was reported by GitHub but still returns 404 after 60s",
        ),
    ):
        _watch_cd(_ctx(), branch="main")
    watch.assert_not_called()


def test_watch_cd_waits_on_the_run_in_its_phase() -> None:
    """The wait is the run-reading one, never ``gh run watch`` (#5174)."""
    from vergil_tooling.lib.release.confirm import _watch_cd

    with (
        patch(_MOD + ".github.read_output", side_effect=["12345", "https://run/12345"]),
        patch(_MOD + ".wait_run_completed", return_value=_DONE) as watch,
        patch(_MOD + ".git.run"),
        patch(_MOD + ".git.read_output", return_value=_SHA),
    ):
        _watch_cd(_ctx(), branch="main")
    watch.assert_called_once_with("owner/repo", "12345", phase="confirm-main", attempt=None)


def test_watch_cd_read_failure_is_not_a_run_failure() -> None:
    """A wait that cannot read the run raises its own error, unchanged."""
    from vergil_tooling.lib.release.confirm import _watch_cd

    err = ReleaseError(phase="confirm-main", command="gh run view", message="persistent read")
    with (
        patch(_MOD + ".github.read_output", side_effect=["12345", "https://run/12345"]),
        patch(_MOD + ".wait_run_completed", side_effect=err),
        patch(_MOD + ".git.run"),
        patch(_MOD + ".git.read_output", return_value=_SHA),
        pytest.raises(ReleaseError, match="persistent read"),
    ):
        _watch_cd(_ctx(), branch="main")


def test_watch_cd_non_404_error_is_not_retried() -> None:
    from vergil_tooling.lib.release.confirm import _watch_cd

    err = subprocess.CalledProcessError(1, ["gh"], stderr="HTTP 403: Forbidden")
    with (
        patch(_MOD + ".github.read_output", side_effect=["12345", err]) as read,
        patch(_MOD + ".git.run"),
        patch(_MOD + ".git.read_output", return_value=_SHA),
        patch(_RETRY_SLEEP) as sleep,
        pytest.raises(subprocess.CalledProcessError, match="returned non-zero"),
    ):
        _watch_cd(_ctx(), branch="main")
    assert read.call_count == 2
    sleep.assert_not_called()


def test_fetch_run_jobs_retries_404() -> None:
    from vergil_tooling.lib.release.confirm import _fetch_run_jobs

    with (
        patch(
            _MOD + ".github.read_output",
            side_effect=[_not_found(), '{"jobs": [{"name": "docs / docs"}]}'],
        ) as read,
        patch(_RETRY_SLEEP),
    ):
        assert _fetch_run_jobs(_ctx(), "12345") == [{"name": "docs / docs"}]
    assert read.call_count == 2


def test_verify_artifacts_retries_404_on_just_published_release() -> None:
    from vergil_tooling.lib.release.confirm import _verify_artifacts

    ctx = _ctx()
    url = "https://github.com/o/r/releases/tag/v2.1.0"
    with (
        patch(
            _MOD + ".github.read_output",
            side_effect=[_not_found("release not found"), url],
        ) as read,
        patch(_MOD + ".git.run"),
        patch(_MOD + ".git.ref_exists", return_value=True),
        patch(_MOD + ".git.read_output", return_value=_SHA) as git_read,
        patch(_RETRY_SLEEP),
    ):
        _verify_artifacts(ctx)
    assert ctx.release_url == url
    assert read.call_count == 2
    git_read.assert_called_once_with("rev-parse", "v2.1.0^{commit}")
    assert ctx.tag_commit == _SHA


# --- #3329: confirm-develop verifies the back-merge commit, not develop's tip ---

_BACK_MERGE_SHA = "b4c4me4ge5ha0000"
_MOVED_TIP_SHA = "d3p5upd4te0000"


def test_confirm_develop_on_resume_verifies_back_merge_not_moved_tip() -> None:
    """Resume after develop moved past the back-merge (e.g. a deps PR merged).

    Develop's tip now has its own CD run. confirm-develop must poll for the
    back-merge commit's run, never read the tip.
    """
    ctx = _ctx()
    ctx.bump_merge_sha = _BACK_MERGE_SHA
    with (
        patch(
            _MOD + ".github.read_output",
            side_effect=["555", "https://github.com/o/r/actions/runs/555"],
        ) as read,
        patch(_MOD + "._fetch_run_jobs", return_value=_DEVELOP_JOBS_OK),
        patch(_MOD + ".wait_run_completed", return_value=_DONE) as watch,
        patch(_MOD + ".git.run") as git_run,
        patch(_MOD + ".git.read_output", return_value=_MOVED_TIP_SHA) as git_read,
    ):
        confirm_develop(ctx)

    run_list_jq = read.call_args_list[0].args[-1]
    assert f'.headSha == "{_BACK_MERGE_SHA}"' in run_list_jq
    assert _MOVED_TIP_SHA not in run_list_jq
    git_read.assert_not_called()
    git_run.assert_not_called()
    watch.assert_called_once_with("owner/repo", "555", phase="confirm-develop", attempt=None)
    assert ctx.develop_cd_run_id == "555"


def test_confirm_develop_without_back_merge_sha_fails_loud() -> None:
    """No recorded back-merge SHA: fail, never fall back to develop's tip."""
    ctx = _ctx()
    ctx.bump_merge_sha = None
    with (
        patch(_MOD + ".github.read_output") as read,
        patch(_MOD + ".git.run") as git_run,
        patch(_MOD + ".git.read_output", return_value=_MOVED_TIP_SHA) as git_read,
        pytest.raises(ReleaseError, match="merge commit SHA is not recorded") as excinfo,
    ):
        confirm_develop(ctx)
    assert excinfo.value.phase == "confirm-develop"
    assert "https://github.com/o/r/pull/101" in str(excinfo.value)
    read.assert_not_called()
    git_run.assert_not_called()
    git_read.assert_not_called()


def test_confirm_main_still_verifies_main_tip() -> None:
    """confirm-main is unchanged: it resolves the tip of origin/main."""
    from vergil_tooling.lib.release.confirm import _cd_head_sha

    ctx = _ctx()
    with (
        patch(_MOD + ".git.run") as git_run,
        patch(_MOD + ".git.read_output", return_value=_MOVED_TIP_SHA) as git_read,
    ):
        assert _cd_head_sha(ctx, "main") == _MOVED_TIP_SHA
    git_run.assert_called_once_with("fetch", "origin", "main")
    git_read.assert_called_once_with("rev-parse", "origin/main")


# --- #3352: a stale non-terminal job record is not a failed publish ---

# vergil-vm v2.1.47: every step of release / package-matrix ran, but the jobs API
# kept reporting it in_progress with a null conclusion after the run concluded.
_STALE_MATRIX = _job("release / package-matrix", status="in_progress", conclusion=None)
_STALE_MAIN_JOBS = [
    _job("docs / docs"),
    _STALE_MATRIX,
    _job("release / release"),
    _job("release / package-build / ${{ matrix.id }}", conclusion="skipped"),
    _job("release / package-sign", conclusion="skipped"),
]


def test_confirm_main_stale_record_in_successful_run_is_not_deferred(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Regression #3352: a successful run whose only non-success job is a stale
    in_progress record confirms without deferring, and names the stale job."""
    ctx = _ctx()
    with (
        patch(_MOD + "._watch_cd", return_value=("123", "https://run/123")),
        patch(_MOD + "._fetch_run_jobs", return_value=_STALE_MAIN_JOBS) as fetch,
        patch(_MOD + "._run_conclusion", return_value="success"),
        patch(_MOD + ".time.sleep"),
        patch(_MOD + "._verify_artifacts"),
        patch(_MOD + ".progress.mark_warn") as mark_warn,
    ):
        confirm_main(ctx)
    from vergil_tooling.lib.release.confirm import _JOB_SETTLE_ATTEMPTS

    assert fetch.call_count == _JOB_SETTLE_ATTEMPTS  # waited out the settle budget
    assert ctx.deferred_publish_failures == []
    mark_warn.assert_called_once_with("stale job record: release / package-matrix")
    out = capsys.readouterr().out
    assert "did not succeed" not in out
    assert "Publish deferred" not in out
    assert "release / package-matrix never reached 'completed'" in out


def test_confirm_main_unsettled_job_in_failed_run_is_deferred_by_full_name() -> None:
    """When the run did not conclude success, an unsettled job may really have
    failed: defer it, by full name, as never settled."""
    ctx = _ctx()
    with (
        patch(_MOD + "._watch_cd", return_value=("123", "https://run/123")),
        patch(_MOD + "._fetch_run_jobs", return_value=_STALE_MAIN_JOBS),
        patch(_MOD + "._run_conclusion", return_value="failure"),
        patch(_MOD + ".time.sleep"),
        patch(_MOD + "._verify_artifacts"),
    ):
        confirm_main(ctx)
    assert ctx.deferred_publish_failures == ["release / package-matrix"]


def test_confirm_main_settles_lagging_non_release_job() -> None:
    """The settle wait also absorbs a brief lag on a non-release job (#1611
    applies to every leaf), so a job that settles is judged normally and the
    run conclusion is never needed."""
    ctx = _ctx()
    lagging = [_STALE_MATRIX, _job("release / release")]
    settled = [_job("release / package-matrix"), _job("release / release")]
    with (
        patch(_MOD + "._watch_cd", return_value=("123", "https://run/123")),
        patch(_MOD + "._fetch_run_jobs", side_effect=[lagging, settled]) as fetch,
        patch(_MOD + "._run_conclusion") as conclusion,
        patch(_MOD + ".time.sleep"),
        patch(_MOD + "._verify_artifacts"),
    ):
        confirm_main(ctx)
    assert fetch.call_count == 2
    conclusion.assert_not_called()
    assert ctx.deferred_publish_failures == []


def test_failed_job_labels_skips_unsettled_jobs() -> None:
    from vergil_tooling.lib.cd_runs import failed_job_labels
    from vergil_tooling.lib.release.confirm import _unsettled_jobs

    assert failed_job_labels(_STALE_MAIN_JOBS) == []
    assert _unsettled_jobs(_STALE_MAIN_JOBS) == ["release / package-matrix"]


def test_confirm_main_combines_deferral_and_stale_warning() -> None:
    """mark_warn is last-call-wins, so a stage with both a real deferral and a
    stale record carries one combined reason."""
    ctx = _ctx()
    jobs = [*_STALE_MAIN_JOBS, _job("docker-publish / publish: x", conclusion="failure")]
    with (
        patch(_MOD + "._watch_cd", return_value=("123", "https://run/123")),
        patch(_MOD + "._settled_run_jobs", return_value=jobs),
        patch(_MOD + "._run_conclusion", return_value="success"),
        patch(_MOD + "._verify_artifacts"),
        patch(_MOD + ".progress.mark_warn") as mark_warn,
    ):
        confirm_main(ctx)
    assert ctx.deferred_publish_failures == ["docker-publish / publish: x"]
    mark_warn.assert_called_once_with(
        "publish deferred: docker-publish / publish: x; stale job record: release / package-matrix"
    )


def test_confirm_develop_stale_record_in_successful_run_is_not_deferred() -> None:
    ctx = _ctx()
    jobs = [_job("docs / docs"), _job("codeql / analyze", status="queued", conclusion=None)]
    with (
        patch(_MOD + "._watch_cd", return_value=("9", "https://run/9")),
        patch(_MOD + "._settled_run_jobs", return_value=jobs),
        patch(_MOD + "._run_conclusion", return_value="success"),
        patch(_MOD + ".progress.mark_warn") as mark_warn,
    ):
        confirm_develop(ctx)
    assert ctx.deferred_publish_failures == []
    mark_warn.assert_called_once_with("stale job record: codeql / analyze")


def test_run_conclusion_reads_run_level_conclusion() -> None:
    from vergil_tooling.lib.release.confirm import _run_conclusion

    with patch(_MOD + ".github.read_output", return_value="success\n") as read:
        assert _run_conclusion(_ctx(), "123") == "success"
    args = read.call_args.args
    assert args[:5] == ("run", "view", "--repo", "owner/repo", "123")
    assert args[5:] == ("--json", "conclusion", "--jq", ".conclusion")


# --- A failed CD release job is recorded, and recovered on resume ---------
# (spec §4.5 of epic vergil-project/.github#1440; replaces #4405's hand-run steps)

_RELEASE_PR = "https://github.com/owner/repo/pull/10"
_PR_HEAD = "feedface1234"
_FAILED_RELEASE = [_job("docs / docs"), _job("release / release", conclusion="failure")]


def _resumed_ctx(failed_release_run: str | None = "222") -> ReleaseContext:
    """A resumed release whose last run failed at the release job of CD run 222."""
    ctx = _ctx()
    ctx.release_pr_url = _RELEASE_PR
    assert ctx.state is not None
    ctx.state = replace(ctx.state, failed_release_run=failed_release_run)
    return ctx


def test_confirm_main_records_failed_release_run(write_state: MagicMock) -> None:
    """A failed CD release job writes failed_release_run before the stage fails."""
    ctx = _ctx()
    ctx.release_pr_url = _RELEASE_PR
    with (
        patch(_MOD + "._watch_cd", return_value=("222", "https://run/222")),
        patch(_MOD + "._settled_run_jobs", return_value=_FAILED_RELEASE),
        patch(_MOD + "._verify_artifacts") as verify_artifacts,
        patch(_MOD + ".rerun_and_watch") as rerun,
        pytest.raises(ReleaseError, match="Release job did not succeed") as raised,
    ):
        confirm_main(ctx)
    verify_artifacts.assert_not_called()
    rerun.assert_not_called()
    write_state.assert_called_once()
    assert ctx.state is not None
    assert ctx.state.failed_release_run == "222"
    message = str(raised.value)
    assert raised.value.phase == "confirm-main"
    assert "CD run 222 is recorded as the failed release run" in message
    assert "`vrg-release --resume 2.1.0`" in message
    # No hand-run steps: the resume does the re-runs.
    assert "gh run rerun" not in message
    # The release PR is merged: the resume never re-runs its CI (#5153).
    assert "CI run" not in message


# vergil-fixture-ts-lib release 0.1.10 (#5153): the release PR's CI run passed
# at attempt 1, before the merge; attempt 2, re-run after it, failed version-bump.
_PASSED_LATEST = ci_evidence.PassedAttempt(
    run_id=111, attempt=1, latest_attempt=1, url="https://run/111", check_suite_id=5
)
_PASSED_BEFORE_RERUN = ci_evidence.PassedAttempt(
    run_id=111,
    attempt=1,
    latest_attempt=2,
    url="https://run/111/attempts/1",
    check_suite_id=5,
    next_started_at="2026-11-24T23:09:08Z",
)


def _recover(
    ctx: ReleaseContext,
    jobs: list[dict[str, Any]],
    passed: ci_evidence.PassedAttempt = _PASSED_LATEST,
) -> MagicMock | AsyncMock:
    """Run confirm_main on a resume whose recorded CD release run 222 is on main's tip."""
    with (
        patch(_MOD + "._cd_head_sha", return_value=_SHA),
        patch(_MOD + ".github.read_output", return_value=_SHA),
        patch(_MOD + ".github.head_sha", return_value=_PR_HEAD) as head_sha,
        patch(_MOD + ".ci_evidence.select_passed_attempt", return_value=passed) as select,
        patch(_MOD + ".rerun_and_watch") as m_rerun,
        patch(_MOD + "._watch_cd", return_value=("222", "https://run/222")),
        patch(_MOD + "._settled_run_jobs", return_value=jobs),
        patch(_MOD + "._verify_artifacts"),
    ):
        try:
            confirm_main(ctx)
        finally:
            head_sha.assert_called_once_with(_RELEASE_PR)
            select.assert_called_once_with("owner/repo", _PR_HEAD)
    return m_rerun


def test_confirm_main_resume_after_the_merge_reruns_only_cd(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The release PR's CI is judged before the merge and never re-run after it (#5153)."""
    ctx = _resumed_ctx()
    rerun = _recover(ctx, _MAIN_JOBS_OK)
    assert [(c.args[1], c.kwargs["phase"]) for c in rerun.call_args_list] == [
        ("222", "confirm-main"),
    ]
    assert rerun.call_args.kwargs.get("rerun_args", ()) == ()
    assert ctx.cd_run_id == "222"
    assert ctx.state is not None
    assert ctx.state.failed_release_run is None
    out = capsys.readouterr().out
    assert "The release PR's CI run 111 passed at attempt 1" in out
    assert "not re-run" in out
    assert "Re-running the release PR's CI run" not in out


def test_confirm_main_resume_names_the_attempt_that_passed_before_a_failed_rerun(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A CI head whose latest attempt failed but an earlier one passed is accepted, and named."""
    ctx = _resumed_ctx()
    rerun = _recover(ctx, _MAIN_JOBS_OK, passed=_PASSED_BEFORE_RERUN)
    assert [c.args[1] for c in rerun.call_args_list] == ["222"]
    assert ctx.state is not None
    assert ctx.state.failed_release_run is None
    out = capsys.readouterr().out
    assert (
        "The release PR's CI run 111 passed at attempt 1 (https://run/111/attempts/1); "
        "its latest attempt, 2, did not pass." in out
    )
    assert "Using attempt 1" in out


def test_confirm_main_resume_while_release_still_fails_keeps_it_recorded() -> None:
    """A resume whose CD re-run fails again is still refused, and the run stays recorded."""
    ctx = _resumed_ctx()
    with pytest.raises(ReleaseError, match="Release job did not succeed") as raised:
        _recover(ctx, _FAILED_RELEASE, passed=_PASSED_BEFORE_RERUN)
    assert ctx.state is not None
    assert ctx.state.failed_release_run == "222"
    assert ctx.state.tag is None
    assert "CD run 222 is recorded as the failed release run" in str(raised.value)


def test_recovery_refuses_a_run_not_on_mains_tip() -> None:
    ctx = _resumed_ctx()
    with (
        patch(_MOD + "._cd_head_sha", return_value=_SHA),
        patch(_MOD + ".github.read_output", return_value="0" * 12),
        patch(_MOD + ".rerun_and_watch") as rerun,
        pytest.raises(ReleaseError, match="not main's tip"),
    ):
        confirm_main(ctx)
    rerun.assert_not_called()


def test_recovery_without_release_pr_refuses() -> None:
    ctx = _resumed_ctx()
    ctx.release_pr_url = None
    with (
        patch(_MOD + "._cd_head_sha", return_value=_SHA),
        patch(_MOD + ".github.read_output", return_value=_SHA),
        patch(_MOD + ".rerun_and_watch") as rerun,
        pytest.raises(ReleaseError, match="release PR is not recorded"),
    ):
        confirm_main(ctx)
    rerun.assert_not_called()


@pytest.mark.parametrize(
    "error",
    [
        ci_evidence.NoQualifyingRunError(_PR_HEAD),
        subprocess.CalledProcessError(1, ["gh", "api"], stderr="HTTP 502"),
        ValueError("attempt 1 of run 111 is not a JSON object"),
    ],
)
def test_recovery_ci_lookup_failure_is_named(error: Exception) -> None:
    """No attempt of the release PR's CI that passed is a refusal before CD is touched."""
    ctx = _resumed_ctx()
    with (
        patch(_MOD + "._cd_head_sha", return_value=_SHA),
        patch(_MOD + ".github.read_output", return_value=_SHA),
        patch(_MOD + ".github.head_sha", return_value=_PR_HEAD),
        patch(_MOD + ".ci_evidence.select_passed_attempt", side_effect=error),
        patch(_MOD + ".rerun_and_watch") as rerun,
        pytest.raises(ReleaseError, match="CI run could not be looked up") as raised,
    ):
        confirm_main(ctx)
    rerun.assert_not_called()
    assert raised.value.command == (
        f"gh api repos/owner/repo/actions/runs?head_sha={_PR_HEAD} (and each run's attempts)"
    )
    assert ctx.state is not None
    assert ctx.state.failed_release_run == "222"


def test_release_job_not_found_records_nothing(write_state: MagicMock) -> None:
    ctx = _ctx()
    with (
        patch(_MOD + "._watch_cd", return_value=("222", "https://run/222")),
        patch(_MOD + "._settled_run_jobs", return_value=[_job("docs / docs")]),
        pytest.raises(ReleaseError, match=r"^Release job 'release / release' not found"),
    ):
        confirm_main(ctx)
    write_state.assert_not_called()


def test_no_recorded_failed_release_run_reruns_nothing(write_state: MagicMock) -> None:
    ctx = _resumed_ctx(failed_release_run=None)
    with (
        patch(_MOD + "._watch_cd", return_value=("222", "https://run/222")),
        patch(_MOD + "._settled_run_jobs", return_value=_MAIN_JOBS_OK),
        patch(_MOD + ".rerun_and_watch") as rerun,
        patch(_MOD + "._verify_artifacts"),
    ):
        confirm_main(ctx)
    rerun.assert_not_called()
    write_state.assert_not_called()


def test_rerun_and_watch_waits_for_the_new_attempt() -> None:
    from vergil_tooling.lib.release.confirm import rerun_and_watch

    ctx = _ctx()
    with (
        patch(_MOD + ".github.read_output", side_effect=["1", "1", "2"]),
        patch(_MOD + ".github.run") as run,
        patch(_MOD + "._watch_run", return_value="https://run/5") as watch,
        patch(_MOD + ".time.sleep"),
    ):
        url = rerun_and_watch(ctx, "5", rerun_args=("--failed",), phase="cd-publish")
    run.assert_called_once_with("run", "rerun", "5", "--repo", "owner/repo", "--failed")
    # The wait is for the new attempt, never the one that already finished.
    watch.assert_called_once_with(ctx, "5", phase="cd-publish", attempt=2)
    assert url == "https://run/5"


def test_rerun_and_watch_attempt_never_registers_fails() -> None:
    from vergil_tooling.lib.release.confirm import rerun_and_watch

    ctx = _ctx()
    with (
        patch(_MOD + ".github.read_output", return_value="1"),
        patch(_MOD + ".github.run"),
        patch(_MOD + "._watch_run") as watch,
        patch(_MOD + ".time.sleep"),
        pytest.raises(ReleaseError, match="no attempt after attempt 1 registered"),
    ):
        rerun_and_watch(ctx, "5", phase="cd-publish")
    watch.assert_not_called()


def test_rerun_and_watch_unreadable_attempt_fails_loudly() -> None:
    from vergil_tooling.lib.release.confirm import rerun_and_watch

    ctx = _ctx()
    with (
        patch(_MOD + ".github.read_output", return_value="null"),
        patch(_MOD + ".github.run") as run,
        pytest.raises(ValueError, match="returned 'null', not an attempt number"),
    ):
        rerun_and_watch(ctx, "5", phase="cd-publish")
    run.assert_not_called()


def test_confirm_main_without_a_state_block_refuses() -> None:
    ctx = _ctx()
    ctx.state = None
    jobs = [_job("release / release"), _job("docs / docs", conclusion="failure")]
    with (
        patch(_MOD + "._watch_cd", return_value=("123", "https://run/123")),
        patch(_MOD + "._settled_run_jobs", return_value=jobs),
        pytest.raises(ReleaseError, match="no release state block"),
    ):
        confirm_main(ctx)


def test_confirm_main_resume_judgement_replaces_mains_recorded_jobs() -> None:
    """A re-judged main run's failures replace main's recorded jobs; develop's stay."""
    ctx = _ctx()
    develop_job = FailedJob("develop", "9", "docs / docs")
    assert ctx.state is not None
    ctx.state = replace(ctx.state, failed_jobs=(FailedJob("main", "123", "old / job"), develop_job))
    jobs = [_job("release / release"), _job("pypi / publish", conclusion="failure")]
    with (
        patch(_MOD + "._watch_cd", return_value=("123", "https://run/123")),
        patch(_MOD + "._settled_run_jobs", return_value=jobs),
        patch(_MOD + "._verify_artifacts"),
    ):
        confirm_main(ctx)
    assert ctx.state.failed_jobs == (develop_job, FailedJob("main", "123", "pypi / publish"))


# -- a superseded CD run (epic vergil-project/.github#1218, Task 7) ----------

_RUN1 = "https://github.com/owner/repo/actions/runs/100"
_RUN2 = "https://github.com/owner/repo/actions/runs/200"
_RUN3 = "https://github.com/owner/repo/actions/runs/300"
_SUPERSEDED_MAIN_JOBS = [
    _job("docs / docs", conclusion="cancelled"),
    _job("release / release", conclusion="cancelled"),
]
_DOCS_SUPERSEDED_MAIN_JOBS = [
    _job("docs / docs", conclusion="cancelled"),
    _job("release / release"),
]
_CANCELLED_DOCS = [_job("docs / docs", conclusion="cancelled")]


def _listed(*runs: tuple[int, str, str]) -> str:
    """A ``gh run list`` JSON payload of ``(id, event, createdAt)`` runs on _SHA."""
    return json.dumps(
        [
            {"databaseId": run_id, "headSha": _SHA, "event": event, "createdAt": created}
            for run_id, event, created in runs
        ]
    )


_DISPATCHED = (200, "workflow_dispatch", "2099-01-01T00:00:00Z")
_CANCELLED_PUSH = (100, "push", "2020-01-01T00:00:00Z")


def test_confirm_main_redispatches_superseded_once(capsys: pytest.CaptureFixture[str]) -> None:
    ctx = _ctx()
    with (
        patch(_MOD + "._watch_cd", return_value=("100", _RUN1)),
        patch(
            _MOD + "._settled_run_jobs", side_effect=[_SUPERSEDED_MAIN_JOBS, _MAIN_JOBS_OK]
        ) as settle,
        patch(_MOD + "._supersede_group", return_value="cd") as group,
        patch(_MOD + ".github.read_output", side_effect=[_SHA, _listed(_DISPATCHED)]),
        patch(_MOD + ".github.run") as dispatch,
        patch(_MOD + "._watch_run", return_value=_RUN2) as watch,
        patch(_MOD + "._verify_artifacts"),
    ):
        confirm_main(ctx)
    dispatch.assert_called_once_with(
        "workflow", "run", "cd.yml", "--repo", "owner/repo", "--ref", "main"
    )
    group.assert_called_once_with("100", _RUN1)
    watch.assert_called_once_with(ctx, "200", phase="confirm-main")
    assert [c.args[1] for c in settle.call_args_list] == ["100", "200"]
    assert ctx.cd_run_id == "200"
    assert ctx.cd_run_url == _RUN2
    assert ctx.deferred_publish_failures == []
    out = capsys.readouterr().out
    assert "superseded" in out
    assert "CD run 100" in out


def test_docs_only_supersede_no_redispatch() -> None:
    ctx = _ctx()
    with (
        patch(_MOD + "._watch_cd", return_value=("100", _RUN1)),
        patch(_MOD + "._settled_run_jobs", return_value=_DOCS_SUPERSEDED_MAIN_JOBS),
        patch(_MOD + "._supersede_group", return_value="cd-docs") as group,
        patch(_MOD + ".github.run") as dispatch,
        patch(_MOD + "._verify_artifacts") as verify,
    ):
        confirm_main(ctx)
    group.assert_not_called()
    dispatch.assert_not_called()
    verify.assert_called_once_with(ctx)
    assert ctx.cd_run_id == "100"
    assert ctx.deferred_publish_failures == ["docs / docs"]


def test_redispatch_ignores_cancelled_run() -> None:
    """Until the dispatched run registers, the only runs on the SHA are the
    cancelled one and an older dispatch: confirm keeps polling for the new run
    and never watches or re-judges either."""
    ctx = _ctx()
    old_dispatch = (90, "workflow_dispatch", "2020-01-01T00:00:00Z")
    listings = [
        _listed(_CANCELLED_PUSH),
        _listed(_CANCELLED_PUSH, old_dispatch),
        _listed(_DISPATCHED, _CANCELLED_PUSH, old_dispatch),
    ]
    with (
        patch(_MOD + "._watch_cd", return_value=("100", _RUN1)),
        patch(_MOD + "._settled_run_jobs", side_effect=[_SUPERSEDED_MAIN_JOBS, _MAIN_JOBS_OK]),
        patch(_MOD + "._supersede_group", return_value="cd") as group,
        patch(_MOD + ".github.read_output", side_effect=[_SHA, *listings]),
        patch(_MOD + ".github.run"),
        patch(_MOD + "._watch_run", return_value=_RUN2) as watch,
        patch(_MOD + ".time.sleep") as sleep,
        patch(_MOD + "._verify_artifacts"),
    ):
        confirm_main(ctx)
    assert sleep.call_count == 2
    group.assert_called_once_with("100", _RUN1)
    watch.assert_called_once_with(ctx, "200", phase="confirm-main")
    assert ctx.cd_run_id == "200"


def test_redispatched_run_that_never_registers_fails() -> None:
    ctx = _ctx()
    with (
        patch(_MOD + "._watch_cd", return_value=("100", _RUN1)),
        patch(_MOD + "._settled_run_jobs", return_value=_SUPERSEDED_MAIN_JOBS),
        patch(_MOD + "._supersede_group", return_value="cd"),
        patch(
            _MOD + ".github.read_output",
            side_effect=[_SHA, *[_listed(_CANCELLED_PUSH)] * _CD_POLL_ATTEMPTS],
        ),
        patch(_MOD + ".github.run"),
        patch(_MOD + "._watch_run") as watch,
        patch(_MOD + ".time.sleep"),
        pytest.raises(ReleaseError, match=r"vrg-release --resume 2\.1\.0") as exc,
    ):
        confirm_main(ctx)
    watch.assert_not_called()
    assert "re-dispatched" in str(exc.value)


def test_confirm_main_second_supersede_fails() -> None:
    ctx = _ctx()
    with (
        patch(_MOD + "._watch_cd", return_value=("100", _RUN1)),
        patch(_MOD + "._settled_run_jobs", return_value=_SUPERSEDED_MAIN_JOBS),
        patch(_MOD + "._supersede_group", return_value="cd"),
        patch(_MOD + ".github.read_output", side_effect=[_SHA, _listed(_DISPATCHED)]),
        patch(_MOD + ".github.run") as dispatch,
        patch(_MOD + "._watch_run", return_value=_RUN2),
        patch(_MOD + "._verify_artifacts") as verify,
        pytest.raises(ReleaseError) as exc,
    ):
        confirm_main(ctx)
    dispatch.assert_called_once()
    verify.assert_not_called()
    message = str(exc.value)
    assert "superseded again" in message
    assert _RUN2 in message
    assert "vrg-release --resume 2.1.0" in message


def test_confirm_main_other_cancel_fails() -> None:
    """A cancel that is not a concurrency supersede is never re-dispatched: the
    release job's cancel fails the gate."""
    ctx = _ctx()
    with (
        patch(_MOD + "._watch_cd", return_value=("100", _RUN1)),
        patch(_MOD + "._settled_run_jobs", return_value=_SUPERSEDED_MAIN_JOBS),
        patch(_MOD + "._supersede_group", return_value=None),
        patch(_MOD + ".github.run") as dispatch,
        patch(_MOD + "._verify_artifacts") as verify,
        pytest.raises(ReleaseError, match="conclusion: 'cancelled'"),
    ):
        confirm_main(ctx)
    dispatch.assert_not_called()
    verify.assert_not_called()


def test_confirm_main_unreadable_supersede_fails_loudly() -> None:
    ctx = _ctx()
    with (
        patch(_MOD + "._watch_cd", return_value=("100", _RUN1)),
        patch(_MOD + "._settled_run_jobs", return_value=_SUPERSEDED_MAIN_JOBS),
        patch(_MOD + "._supersede_group", side_effect=ValueError("no jobs list")),
        patch(_MOD + ".github.run") as dispatch,
        pytest.raises(ReleaseError, match="no jobs list"),
    ):
        confirm_main(ctx)
    dispatch.assert_not_called()


def test_confirm_main_all_jobs_superseded_without_release_job_redispatches() -> None:
    ctx = _ctx()
    with (
        patch(_MOD + "._watch_cd", return_value=("100", _RUN1)),
        patch(_MOD + "._settled_run_jobs", side_effect=[_CANCELLED_DOCS, _MAIN_JOBS_OK]),
        patch(_MOD + "._supersede_group", return_value="cd"),
        patch(_MOD + ".github.read_output", side_effect=[_SHA, _listed(_DISPATCHED)]),
        patch(_MOD + ".github.run") as dispatch,
        patch(_MOD + "._watch_run", return_value=_RUN2),
        patch(_MOD + "._verify_artifacts"),
    ):
        confirm_main(ctx)
    dispatch.assert_called_once()
    assert ctx.cd_run_id == "200"


def test_confirm_develop_supersede_warns(capsys: pytest.CaptureFixture[str]) -> None:
    ctx = _ctx()
    with (
        patch(_MOD + "._watch_cd", return_value=("300", _RUN3)),
        patch(_MOD + "._settled_run_jobs", return_value=_CANCELLED_DOCS),
        patch(_MOD + "._supersede_group", return_value="cd-docs"),
        patch(_MOD + ".github.run") as dispatch,
        patch(_MOD + ".progress.mark_warn") as mark_warn,
    ):
        confirm_develop(ctx)  # must NOT raise
    dispatch.assert_not_called()
    assert ctx.develop_cd_run_id == "300"
    assert ctx.deferred_publish_failures == []
    mark_warn.assert_called_once()
    assert "superseded" in mark_warn.call_args.args[0]
    out = capsys.readouterr().out
    assert "superseded, not failed" in out
    assert "cd-docs" in out


def test_confirm_develop_other_cancel_still_defers() -> None:
    ctx = _ctx()
    with (
        patch(_MOD + "._watch_cd", return_value=("300", _RUN3)),
        patch(_MOD + "._settled_run_jobs", return_value=_CANCELLED_DOCS),
        patch(_MOD + "._supersede_group", return_value=None),
    ):
        confirm_develop(ctx)
    assert ctx.deferred_publish_failures == ["docs / docs"]


def test_confirm_develop_unreadable_supersede_defers_and_says_why(
    capsys: pytest.CaptureFixture[str],
) -> None:
    ctx = _ctx()
    with (
        patch(_MOD + "._watch_cd", return_value=("300", _RUN3)),
        patch(_MOD + "._settled_run_jobs", return_value=_CANCELLED_DOCS),
        patch(_MOD + "._supersede_group", side_effect=ValueError("no jobs list")),
    ):
        confirm_develop(ctx)
    assert ctx.deferred_publish_failures == ["docs / docs"]
    assert "no jobs list" in capsys.readouterr().out
