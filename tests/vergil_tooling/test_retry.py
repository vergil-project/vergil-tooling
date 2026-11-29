"""Tests for vergil_tooling.lib.retry."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest

from vergil_tooling.lib import retry

if TYPE_CHECKING:
    from collections.abc import Callable


def _api_error(
    returncode: int = 1, stderr: str = "", stdout: str = ""
) -> subprocess.CalledProcessError:
    exc = subprocess.CalledProcessError(returncode=returncode, cmd=["gh"])
    exc.stderr = stderr
    exc.stdout = stdout
    return exc


def _completed(
    returncode: int = 0, stdout: str = "", stderr: str = ""
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


class TestIsRetryable:
    @pytest.mark.parametrize(
        "stderr",
        [
            "HTTP 502 Bad Gateway",
            "HTTP 503 Service Unavailable",
            "HTTP 504 Gateway Timeout",
            "HTTP 429 rate limit exceeded",
            "HTTP 401: Bad credentials (https://api.github.com/graphql)",
            "Bad credentials",
            "request timed out",
            "connection reset by peer",
            # net/http transport-layer transients
            'Post "https://api.github.com/graphql": net/http: TLS handshake timeout',
            'Get "https://api.github.com/...": net/http: TLS handshake timeout',
            "dial tcp: i/o timeout",
            "dial tcp 140.82.112.5:443: connect: connection refused",
            "lookup api.github.com on 127.0.0.53:53: no such host",
            "lookup api.github.com: server misbehaving",
            "unexpected EOF",
        ],
    )
    def test_retryable_errors(self, stderr: str) -> None:
        assert retry.is_retryable(_api_error(stderr=stderr)) is True

    def test_retryable_error_in_stdout(self) -> None:
        assert retry.is_retryable(_api_error(stdout="HTTP 504")) is True

    @pytest.mark.parametrize(
        "stderr",
        [
            # gh's 502/503/504 phrasing during the 2026-08-13 incident, which
            # carries no "HTTP <code>" token so the code-only patterns miss it.
            'non-200 OK status code: 502 Bad Gateway body: "<html>..."',
            "502 Bad Gateway",
            "error: 503 Service Unavailable",
            "504 Gateway Timeout",
            "504 Gateway Time-out",
            # raw git transport transients (git never reached retry before #2835)
            "fatal: Could not read from remote repository.",
            "fatal: the remote end hung up unexpectedly",
            "Connection closed by 140.82.112.3 port 22",
            "kex_exchange_identification: Connection closed by remote host",
            # SSH auth backend hiccup rejecting a valid, static key: retried
            # loudly per the issue #2835 decision (a real misconfig still
            # surfaces after the loud retries and the final raise).
            "git@github.com: Permission denied (publickey).",
        ],
    )
    def test_retryable_transport_and_incident_errors(self, stderr: str) -> None:
        assert retry.is_retryable(_api_error(stderr=stderr)) is True

    @pytest.mark.parametrize(
        "stderr",
        [
            # GitHub's generic GraphQL server-side failure, as gh renders it
            # (seen in vrg-release confirm/wait stages, #3148).
            "GraphQL: Something went wrong while executing your query. Please include "
            "`C0DE:1234:ABCD:5678:9EF0` when reporting this issue.",
            "Something went wrong while executing your query. This may be the result of a timeout,"
            " or it could be a GitHub bug.",
        ],
    )
    def test_retryable_graphql_something_went_wrong(self, stderr: str) -> None:
        assert retry.is_retryable(_api_error(stderr=stderr)) is True

    def test_generic_something_went_wrong_is_not_retryable(self) -> None:
        # Only GitHub's exact GraphQL phrasing is transient; a bare
        # "something went wrong" from any other source must still fail fast.
        assert retry.is_retryable(_api_error(stderr="error: something went wrong")) is False

    @pytest.mark.parametrize(
        "stderr",
        [
            "HTTP 404 Not Found",
            "HTTP 422 Unprocessable Entity",
            "GraphQL: Pull request is not mergeable (mergePullRequest)",
            "could not resolve to a Repository with the name 'x/y'",
            "HTTP 403: Resource not accessible by integration",
        ],
    )
    def test_non_retryable_error(self, stderr: str) -> None:
        assert retry.is_retryable(_api_error(stderr=stderr)) is False

    def test_empty_output(self) -> None:
        assert retry.is_retryable(_api_error()) is False


class TestComputeDelay:
    def test_increases_with_attempt(self) -> None:
        with patch("vergil_tooling.lib.retry.random.random", return_value=0.5):
            delays = [retry.compute_delay(i) for i in range(4)]
        assert delays[0] < delays[1] < delays[2] < delays[3]

    def test_capped_at_max(self) -> None:
        with patch("vergil_tooling.lib.retry.random.random", return_value=0.5):
            delay = retry.compute_delay(100)
        assert delay <= retry.MAX_DELAY_SECS * 1.5

    def test_jitter_range(self) -> None:
        with patch("vergil_tooling.lib.retry.random.random", return_value=0.0):
            low = retry.compute_delay(0)
        with patch("vergil_tooling.lib.retry.random.random", return_value=1.0):
            high = retry.compute_delay(0)
        assert low < high
        assert low == retry.BASE_DELAY_SECS * 0.5
        assert high == retry.BASE_DELAY_SECS * 1.5


class TestRunWithRetry:
    def test_succeeds_on_first_attempt(self) -> None:
        with patch("vergil_tooling.lib.retry.subprocess.run") as mock_run:
            mock_run.return_value = _completed(stdout="ok")
            result = retry.run_with_retry(("gh", "pr", "view"), check=True)
        assert result.stdout == "ok"
        assert mock_run.call_count == 1

    def test_retries_on_504_then_succeeds(self) -> None:
        err = _api_error(stderr="HTTP 504 Gateway Timeout")
        with (
            patch(
                "vergil_tooling.lib.retry.subprocess.run",
                side_effect=[err, err, _completed(stdout="ok")],
            ) as mock_run,
            patch("vergil_tooling.lib.retry.time.sleep") as mock_sleep,
            patch("vergil_tooling.lib.retry.random.random", return_value=0.5),
        ):
            result = retry.run_with_retry(("gh", "pr", "view"), check=True)
        assert result.stdout == "ok"
        assert mock_run.call_count == 3
        assert mock_sleep.call_count == 2

    def test_raises_after_max_retries(self) -> None:
        err = _api_error(stderr="HTTP 504 Gateway Timeout")
        with (
            patch("vergil_tooling.lib.retry.subprocess.run", side_effect=err),
            patch("vergil_tooling.lib.retry.time.sleep"),
            patch("vergil_tooling.lib.retry.random.random", return_value=0.5),
            pytest.raises(subprocess.CalledProcessError) as excinfo,
        ):
            retry.run_with_retry(("gh", "pr", "view"), check=True)
        # The original error is re-raised, not a wrapped or rebuilt one.
        assert excinfo.value is err

    def test_retries_graphql_blip_then_succeeds(self) -> None:
        err = _api_error(stderr="GraphQL: Something went wrong while executing your query.")
        with (
            patch(
                "vergil_tooling.lib.retry.subprocess.run",
                side_effect=[err, _completed(stdout="ok")],
            ) as mock_run,
            patch("vergil_tooling.lib.retry.time.sleep") as mock_sleep,
            patch("vergil_tooling.lib.retry.random.random", return_value=0.5),
        ):
            result = retry.run_with_retry(("gh", "pr", "view"), check=True)
        assert result.stdout == "ok"
        assert mock_run.call_count == 2
        assert mock_sleep.call_count == 1

    def test_persistent_graphql_failure_raises_original_error(self) -> None:
        err = _api_error(stderr="GraphQL: Something went wrong while executing your query.")
        with (
            patch("vergil_tooling.lib.retry.subprocess.run", side_effect=err) as mock_run,
            patch("vergil_tooling.lib.retry.time.sleep") as mock_sleep,
            patch("vergil_tooling.lib.retry.random.random", return_value=0.5),
            pytest.raises(subprocess.CalledProcessError) as excinfo,
        ):
            retry.run_with_retry(("gh", "pr", "view"), check=True)
        assert excinfo.value is err
        assert mock_run.call_count == retry.MAX_RETRIES + 1
        assert mock_sleep.call_count == retry.MAX_RETRIES

    def test_raises_immediately_on_non_retryable(self) -> None:
        err = _api_error(stderr="HTTP 404 Not Found")
        with (
            patch("vergil_tooling.lib.retry.subprocess.run", side_effect=err),
            patch("vergil_tooling.lib.retry.time.sleep") as mock_sleep,
            pytest.raises(subprocess.CalledProcessError),
        ):
            retry.run_with_retry(("gh", "pr", "view"), check=True)
        mock_sleep.assert_not_called()

    def test_backoff_delay_increases(self) -> None:
        err = _api_error(stderr="HTTP 504 Gateway Timeout")
        with (
            patch(
                "vergil_tooling.lib.retry.subprocess.run",
                side_effect=[err, err, err, _completed()],
            ),
            patch("vergil_tooling.lib.retry.time.sleep") as mock_sleep,
            patch("vergil_tooling.lib.retry.random.random", return_value=0.5),
        ):
            retry.run_with_retry(("gh", "pr", "view"), check=True)
        delays = [c.args[0] for c in mock_sleep.call_args_list]
        assert delays[0] < delays[1] < delays[2]


class TestCallWithRetry:
    """The callable form behind run_with_retry, for injected ``Run`` transports (#3153)."""

    def test_returns_first_success_without_sleeping(self) -> None:
        calls: list[int] = []

        def fn() -> str:
            calls.append(1)
            return "ok"

        with patch("vergil_tooling.lib.retry.time.sleep") as mock_sleep:
            assert retry.call_with_retry(fn) == "ok"
        assert calls == [1]
        mock_sleep.assert_not_called()

    def test_retries_transient_then_succeeds(self) -> None:
        outcomes: list[Any] = [_api_error(stderr="HTTP 502"), "ok"]

        def fn() -> str:
            out = outcomes.pop(0)
            if isinstance(out, Exception):
                raise out
            return str(out)

        with (
            patch("vergil_tooling.lib.retry.time.sleep") as mock_sleep,
            patch("vergil_tooling.lib.retry.random.random", return_value=0.5),
        ):
            assert retry.call_with_retry(fn) == "ok"
        assert mock_sleep.call_count == 1

    def test_persistent_transient_raises_original_after_budget(self) -> None:
        err = _api_error(stderr="HTTP 503")
        calls: list[int] = []

        def fn() -> str:
            calls.append(1)
            raise err

        with (
            patch("vergil_tooling.lib.retry.time.sleep") as mock_sleep,
            pytest.raises(subprocess.CalledProcessError) as excinfo,
        ):
            retry.call_with_retry(fn)
        assert excinfo.value is err
        assert len(calls) == retry.MAX_RETRIES + 1
        assert mock_sleep.call_count == retry.MAX_RETRIES

    def test_non_transient_raises_immediately(self) -> None:
        err = _api_error(stderr="release not found")

        def fn() -> str:
            raise err

        with (
            patch("vergil_tooling.lib.retry.time.sleep") as mock_sleep,
            pytest.raises(subprocess.CalledProcessError) as excinfo,
        ):
            retry.call_with_retry(fn)
        assert excinfo.value is err
        mock_sleep.assert_not_called()

    def test_default_classifier_does_not_retry_500(self) -> None:
        calls, fn = _sequence(_api_error(stderr="HTTP 500"), "ok")
        with (
            patch("vergil_tooling.lib.retry.time.sleep") as mock_sleep,
            pytest.raises(subprocess.CalledProcessError),
        ):
            retry.call_with_retry(fn)
        assert calls == [1]
        mock_sleep.assert_not_called()

    def test_read_classifier_retries_500_then_succeeds(self) -> None:
        calls, fn = _sequence(_api_error(stderr="HTTP 500"), "ok")
        with patch("vergil_tooling.lib.retry.time.sleep") as mock_sleep:
            assert retry.call_with_retry(fn, retryable=retry.is_retryable_read) == "ok"
        assert calls == [1, 1]
        assert mock_sleep.call_count == 1


class TestIsRetryableRead:
    """The read-only classifier: the shared list plus HTTP 500 (#4119)."""

    @pytest.mark.parametrize(
        "stderr",
        [
            # gh's rendering of the 2026-11-09 release-asset failures.
            "HTTP 500 (https://api.github.com/repos/vergil-project/vergil-tooling/releases/"
            "assets/663982521)",
            "HTTP 500: Internal Server Error",
            "500 Internal Server Error",
        ],
    )
    def test_500_is_retryable_for_reads_only(self, stderr: str) -> None:
        assert retry.is_retryable_read(_api_error(stderr=stderr)) is True
        assert retry.is_retryable(_api_error(stderr=stderr)) is False

    def test_500_in_stdout(self) -> None:
        assert retry.is_retryable_read(_api_error(stdout="HTTP 500")) is True

    @pytest.mark.parametrize(
        "stderr", ["HTTP 502 Bad Gateway", "HTTP 503", "unexpected EOF", "HTTP 401"]
    )
    def test_shared_transients_stay_retryable(self, stderr: str) -> None:
        assert retry.is_retryable_read(_api_error(stderr=stderr)) is True

    @pytest.mark.parametrize(
        "stderr", ["HTTP 404 Not Found", "HTTP 422 Unprocessable Entity", "release not found", ""]
    )
    def test_answer_type_errors_stay_fatal(self, stderr: str) -> None:
        assert retry.is_retryable_read(_api_error(stderr=stderr)) is False


class TestIsRateLimited:
    """The GraphQL rate-limit matcher behind the wait in ``github.graphql`` (#5449)."""

    @pytest.mark.parametrize(
        "stderr",
        [
            "GraphQL: API rate limit already exceeded for user ID 42.",
            "GraphQL: API rate limit exceeded for installation ID 7. (https://api.github.com/graphql)",
        ],
    )
    def test_graphql_rate_limit_is_matched(self, stderr: str) -> None:
        assert retry.is_rate_limited(_api_error(stderr=stderr)) is True

    def test_rate_limit_in_stdout_is_matched(self) -> None:
        assert retry.is_rate_limited(_api_error(stdout="API rate limit exceeded")) is True

    @pytest.mark.parametrize(
        "stderr", ["HTTP 502 Bad Gateway", "HTTP 404: Not Found", "HTTP 401: Bad credentials", ""]
    )
    def test_other_errors_are_not_rate_limits(self, stderr: str) -> None:
        assert retry.is_rate_limited(_api_error(stderr=stderr)) is False

    def test_rate_limit_is_not_a_shared_transient(self) -> None:
        # Backoff of a few seconds cannot outlast an hourly reset, so it must not
        # reach the generic retry, which would fail on its own after four tries.
        assert retry.is_retryable(_api_error(stderr="API rate limit exceeded")) is False


class TestSecondaryRateLimit:
    """Telling a GitHub secondary rate limit apart from the primary one (#5530)."""

    _SECONDARY = (
        "GraphQL: You have exceeded a secondary rate limit. Please wait a few minutes "
        "before you try again. (https://api.github.com/graphql)"
    )

    def test_secondary_limit_is_matched(self) -> None:
        err = _api_error(stderr=self._SECONDARY)
        assert retry.is_secondary_rate_limited(err) is True
        # It is still a rate limit, so the graphql wait sees it.
        assert retry.is_rate_limited(err) is True

    @pytest.mark.parametrize(
        "stderr",
        [
            "GraphQL: API rate limit already exceeded for user ID 42.",
            "GraphQL: API rate limit exceeded for installation ID 7.",
            "HTTP 502 Bad Gateway",
        ],
    )
    def test_primary_limit_is_not_secondary(self, stderr: str) -> None:
        assert retry.is_secondary_rate_limited(_api_error(stderr=stderr)) is False

    def test_retry_after_is_read_from_the_error_text(self) -> None:
        err = _api_error(stderr="HTTP 403\nRetry-After: 120\n" + self._SECONDARY)
        assert retry.retry_after_secs(err) == 120.0

    def test_retry_after_is_read_case_insensitively_from_stdout(self) -> None:
        assert retry.retry_after_secs(_api_error(stdout="retry-after: 7")) == 7.0

    @pytest.mark.parametrize(
        "text",
        [
            "You have exceeded a secondary rate limit.",
            "Retry-After: Wed, 21 Oct 2026 07:28:00 GMT",  # HTTP-date form is not read
        ],
    )
    def test_missing_or_unreadable_retry_after_is_none(self, text: str) -> None:
        assert retry.retry_after_secs(_api_error(stderr=text)) is None


class _FakeClock:
    """Deterministic monotonic clock whose ``sleep`` advances time instantly."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, secs: float) -> None:
        self.sleeps.append(secs)
        self.now += secs


def _sequence(*outcomes: object) -> tuple[list[int], Callable[[], object]]:
    """Return ``(calls, fn)`` where *fn* raises/returns *outcomes* in order."""
    calls: list[int] = []
    queue = list(outcomes)

    def fn() -> object:
        calls.append(1)
        outcome = queue.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    return calls, fn


class TestIsNotFound:
    @pytest.mark.parametrize(
        "stderr",
        [
            "HTTP 404: Not Found (https://api.github.com/repos/o/r/actions/runs/1)",
            "release not found",
            "GraphQL: Could not resolve to a PullRequest with the number of 7.",
            "GraphQL: Could not resolve to an issue or pull request with the number of 7.",
        ],
    )
    def test_not_found_errors(self, stderr: str) -> None:
        assert retry.is_not_found(_api_error(stderr=stderr)) is True

    def test_not_found_in_stdout(self) -> None:
        assert retry.is_not_found(_api_error(stdout="HTTP 404")) is True

    @pytest.mark.parametrize("stderr", ["", "HTTP 422 Unprocessable Entity", "HTTP 403"])
    def test_other_errors(self, stderr: str) -> None:
        assert retry.is_not_found(_api_error(stderr=stderr)) is False

    def test_general_retry_still_treats_404_as_fatal(self) -> None:
        # The known-resource rule is opt-in per call: the general retryable set
        # must never absorb 404, or a genuinely missing resource would retry.
        assert retry.is_retryable(_api_error(stderr="HTTP 404: Not Found")) is False


class TestPollUntil:
    @staticmethod
    def _poll(
        fn: Callable[[], object], clock: _FakeClock, waits: list[tuple[object, float]]
    ) -> tuple[bool, object]:
        return retry.poll_until(
            fn,
            lambda result: result == "ready",
            budget=60.0,
            sleep=clock.sleep,
            clock=clock.monotonic,
            on_wait=lambda result, delay: waits.append((result, delay)),
        )

    def test_ready_at_once_never_sleeps(self) -> None:
        clock = _FakeClock()
        waits: list[tuple[object, float]] = []
        calls, fn = _sequence("ready")
        assert self._poll(fn, clock, waits) == (True, "ready")
        assert len(calls) == 1
        assert clock.sleeps == []
        assert waits == []

    def test_polls_with_backoff_until_ready(self) -> None:
        clock = _FakeClock()
        waits: list[tuple[object, float]] = []
        calls, fn = _sequence("a", "b", "ready")
        with patch("vergil_tooling.lib.retry.random.random", return_value=0.5):
            got = self._poll(fn, clock, waits)
            expected = [retry.compute_delay(0), retry.compute_delay(1)]
        assert got == (True, "ready")
        assert len(calls) == 3
        assert clock.sleeps == expected
        # on_wait sees each unready result and the delay that follows it.
        assert waits == [("a", expected[0]), ("b", expected[1])]

    def test_budget_spent_returns_last_result(self) -> None:
        clock = _FakeClock()
        waits: list[tuple[object, float]] = []
        calls, fn = _sequence(*[f"miss {i}" for i in range(50)])
        with patch("vergil_tooling.lib.retry.random.random", return_value=0.5):
            ready, last = self._poll(fn, clock, waits)
        assert ready is False
        assert last == f"miss {len(calls) - 1}"
        # The last sleep is clamped to land on the deadline, then one final probe.
        assert sum(clock.sleeps) == pytest.approx(60.0)
        assert len(calls) == len(clock.sleeps) + 1

    def test_probe_exception_ends_the_poll(self) -> None:
        clock = _FakeClock()
        waits: list[tuple[object, float]] = []
        err = ValueError("boom")
        calls, fn = _sequence("a", err, "ready")
        with pytest.raises(ValueError, match="boom") as excinfo:
            self._poll(fn, clock, waits)
        assert excinfo.value is err
        assert len(calls) == 2
        assert len(clock.sleeps) == 1


class TestRetryKnownResource:
    def test_returns_immediately_on_success(self) -> None:
        clock = _FakeClock()
        calls, fn = _sequence("ok")
        result = retry.retry_known_resource(
            fn, resource="run 1", sleep=clock.sleep, clock=clock.monotonic
        )
        assert result == "ok"
        assert len(calls) == 1
        assert clock.sleeps == []

    def test_404_then_success(self) -> None:
        clock = _FakeClock()
        err = _api_error(stderr="HTTP 404: Not Found")
        calls, fn = _sequence(err, err, "https://github.com/o/r/actions/runs/1")
        with patch("vergil_tooling.lib.retry.random.random", return_value=0.5):
            result = retry.retry_known_resource(
                fn, resource="run 1", sleep=clock.sleep, clock=clock.monotonic
            )
            expected = [retry.compute_delay(0), retry.compute_delay(1)]
        assert result == "https://github.com/o/r/actions/runs/1"
        assert len(calls) == 3
        # Reuses compute_delay's exponential backoff.
        assert clock.sleeps == expected

    def test_404_until_budget_exhausted_raises_clear_error(self) -> None:
        clock = _FakeClock()
        err = _api_error(stderr="HTTP 404: Not Found")
        calls, fn = _sequence(*([err] * 50))
        with (
            patch("vergil_tooling.lib.retry.random.random", return_value=0.5),
            pytest.raises(retry.KnownResourceNotFoundError) as excinfo,
        ):
            retry.retry_known_resource(
                fn, resource="CD run 37784562892", sleep=clock.sleep, clock=clock.monotonic
            )
        message = str(excinfo.value)
        assert "CD run 37784562892" in message
        assert "still returns 404 after 60s" in message
        assert "HTTP 404: Not Found" in message
        assert excinfo.value.__cause__ is err
        # Bounded by the time budget, not an attempt count: total sleep lands
        # exactly on the deadline (the last sleep is clamped), with one final
        # read at the deadline before giving up.
        assert sum(clock.sleeps) == pytest.approx(retry.KNOWN_RESOURCE_BUDGET_SECS)
        assert len(calls) == len(clock.sleeps) + 1

    def test_exhausted_error_is_a_called_process_error(self) -> None:
        clock = _FakeClock()
        err = _api_error(returncode=4, stderr="HTTP 404", stdout="body")
        _, fn = _sequence(*([err] * 50))
        with pytest.raises(subprocess.CalledProcessError) as excinfo:
            retry.retry_known_resource(
                fn, resource="run 1", budget=5.0, sleep=clock.sleep, clock=clock.monotonic
            )
        assert excinfo.value.returncode == 4
        assert excinfo.value.cmd == ["gh"]
        assert excinfo.value.stderr == "HTTP 404"
        assert excinfo.value.stdout == "body"
        assert "after 5s" in str(excinfo.value)

    def test_exhausted_error_without_output(self) -> None:
        clock = _FakeClock()
        err = subprocess.CalledProcessError(1, ["gh"], stderr="not found")
        _, fn = _sequence(*([err] * 50))
        with pytest.raises(retry.KnownResourceNotFoundError) as excinfo:
            retry.retry_known_resource(
                fn, resource="run 1", budget=1.0, sleep=clock.sleep, clock=clock.monotonic
            )
        assert str(excinfo.value).endswith("not found")

    def test_non_404_error_is_not_retried(self) -> None:
        clock = _FakeClock()
        err = _api_error(stderr="HTTP 422 Unprocessable Entity")
        calls, fn = _sequence(err, "never")
        with pytest.raises(subprocess.CalledProcessError) as excinfo:
            retry.retry_known_resource(
                fn, resource="run 1", sleep=clock.sleep, clock=clock.monotonic
            )
        assert excinfo.value is err
        assert len(calls) == 1
        assert clock.sleeps == []

    def test_defaults_use_real_time(self) -> None:
        err = _api_error(stderr="HTTP 404")
        calls, fn = _sequence(err, "ok")
        with patch("vergil_tooling.lib.retry.time.sleep") as mock_sleep:
            assert retry.retry_known_resource(fn, resource="run 1") == "ok"
        assert len(calls) == 2
        mock_sleep.assert_called_once()


# --------------------------------------------------------------------------- env_factory
# A caller whose credentials can change between attempts rebuilds the
# environment for every attempt (#4496).


def test_run_with_retry_env_factory_rebuilds_env_per_attempt() -> None:
    envs = iter([{"GH_TOKEN": "t1"}, {"GH_TOKEN": "t2"}])
    err = subprocess.CalledProcessError(1, ["gh"], stderr="HTTP 401: Bad credentials")
    ok = subprocess.CompletedProcess(["gh"], 0, "", "")
    with (
        patch("vergil_tooling.lib.retry.subprocess.run", side_effect=[err, ok]) as mock_run,
        patch("vergil_tooling.lib.retry.time.sleep"),
    ):
        result = retry.run_with_retry(["gh"], check=True, env_factory=lambda: next(envs))
    assert result is ok
    assert [c.kwargs["env"] for c in mock_run.call_args_list] == [
        {"GH_TOKEN": "t1"},
        {"GH_TOKEN": "t2"},
    ]


def test_run_with_retry_env_factory_none_inherits_the_environment() -> None:
    ok = subprocess.CompletedProcess(["gh"], 0, "", "")
    with patch("vergil_tooling.lib.retry.subprocess.run", return_value=ok) as mock_run:
        retry.run_with_retry(["gh"], check=True, env_factory=lambda: None)
    mock_run.assert_called_once_with(["gh"], check=True)


def test_run_with_retry_refuses_env_and_env_factory() -> None:
    with pytest.raises(TypeError, match="env or env_factory"):
        retry.run_with_retry(["gh"], env={}, env_factory=lambda: None)


def test_call_with_retry_env_factory_passes_a_fresh_env_per_attempt() -> None:
    envs = iter([{"GH_TOKEN": "t1"}, {"GH_TOKEN": "t2"}])
    seen: list[dict[str, str] | None] = []
    err = subprocess.CalledProcessError(1, ["gh"], stderr="HTTP 502")

    def fn(env: dict[str, str] | None) -> str:
        seen.append(env)
        if len(seen) == 1:
            raise err
        return "ok"

    with patch("vergil_tooling.lib.retry.time.sleep"):
        assert retry.call_with_retry(fn, env_factory=lambda: next(envs)) == "ok"
    assert seen == [{"GH_TOKEN": "t1"}, {"GH_TOKEN": "t2"}]


# --------------------------------------------------------------------------- bounded
# The arm call of the one PR path is bounded, retries included (release-lock
# spec §5.4): past the bound it stops and is not retried.


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """A fake monotonic clock that the retry's sleeps advance."""
    now = [100.0]
    monkeypatch.setattr(retry.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(retry.time, "sleep", lambda secs: now.__setitem__(0, now[0] + secs))
    return now


def test_bounded_transient_error_past_the_bound_is_not_retried(clock: list[float]) -> None:
    calls: list[int] = []

    def fn() -> str:
        calls.append(1)
        clock[0] += 59.5
        raise _api_error(stderr="HTTP 502 Bad Gateway")

    with (
        retry.bounded(60, what="the arm call"),
        pytest.raises(retry.DeadlineExceededError) as info,
    ):
        retry.call_with_retry(fn)
    assert calls == [1]
    assert str(info.value).startswith("the arm call ran past its bound of 60s: a transient error")
    assert "HTTP 502" in str(info.value)
    assert not isinstance(info.value, subprocess.CalledProcessError)


def test_bounded_retry_inside_the_bound_goes_ahead(clock: list[float]) -> None:
    err = _api_error(stderr="HTTP 502")
    calls, fn = _sequence(err, "ok")
    with retry.bounded(60, what="the arm call"):
        assert retry.call_with_retry(fn) == "ok"
    assert len(calls) == 2


def test_bounded_no_attempt_starts_past_the_bound(clock: list[float]) -> None:
    calls: list[int] = []
    with retry.bounded(60, what="the arm call"):
        clock[0] += 61
        with pytest.raises(retry.DeadlineExceededError, match="no further call was made"):
            retry.call_with_retry(lambda: calls.append(1))
    assert calls == []


def test_bounded_subprocess_gets_the_time_left_and_is_stopped(clock: list[float]) -> None:
    expired = subprocess.TimeoutExpired(["gh"], 50)
    with (
        patch("vergil_tooling.lib.retry.subprocess.run", side_effect=expired) as mock_run,
        retry.bounded(60, what="the arm call"),
    ):
        clock[0] += 10
        with pytest.raises(retry.DeadlineExceededError, match="the call was stopped after 50.0s"):
            retry.run_with_retry(["gh"], check=True)
    mock_run.assert_called_once_with(["gh"], check=True, timeout=50.0)


def test_bounded_keeps_a_shorter_own_timeout(clock: list[float]) -> None:
    ok = subprocess.CompletedProcess(["gh"], 0, "", "")
    with (
        patch("vergil_tooling.lib.retry.subprocess.run", return_value=ok) as mock_run,
        retry.bounded(60, what="the arm call"),
    ):
        retry.run_with_retry(["gh"], check=True, timeout=5)
    mock_run.assert_called_once_with(["gh"], check=True, timeout=5)


def test_bounded_nested_keeps_the_nearer_bound(clock: list[float]) -> None:
    ok = subprocess.CompletedProcess(["gh"], 0, "", "")
    with (
        patch("vergil_tooling.lib.retry.subprocess.run", return_value=ok) as mock_run,
        retry.bounded(30, what="outer"),
        retry.bounded(60, what="inner"),
    ):
        retry.run_with_retry(["gh"], check=True)
    mock_run.assert_called_once_with(["gh"], check=True, timeout=30.0)


def test_unbounded_call_has_no_timeout() -> None:
    ok = subprocess.CompletedProcess(["gh"], 0, "", "")
    with patch("vergil_tooling.lib.retry.subprocess.run", return_value=ok) as mock_run:
        retry.run_with_retry(["gh"], check=True)
    mock_run.assert_called_once_with(["gh"], check=True)


class TestPause:
    def test_sleeps_without_a_bound(self) -> None:
        with patch.object(retry.time, "sleep") as sleep:
            retry.pause(3.0)
        sleep.assert_called_once_with(3.0)

    def test_sleeps_inside_a_bound_with_room(self) -> None:
        with patch.object(retry.time, "sleep") as sleep, retry.bounded(60, what="the call"):
            retry.pause(3.0)
        sleep.assert_called_once_with(3.0)

    def test_a_pause_that_would_pass_the_bound_raises_without_sleeping(self) -> None:
        with (
            patch.object(retry.time, "sleep") as sleep,
            retry.bounded(2, what="the arm call"),
            pytest.raises(retry.DeadlineExceededError, match="the arm call ran past its bound"),
        ):
            retry.pause(3.0)
        sleep.assert_not_called()
