"""Retry logic for transient GitHub API and git transport errors.

Shared by ``github.py`` (library wrappers), ``vrg_gh.py`` (CLI wrapper),
``git.py`` and ``vrg_git.py`` (raw git network ops) so every path that
talks to GitHub handles HTTP 401/502/503/504/429, proxy/gateway bodies
("502 Bad Gateway"), GitHub's transient GraphQL "Something went wrong
while executing your query" failure (#3148), ``net/http`` transport failures (TLS handshake, i/o
timeout, connection refused, DNS lookup, EOF) and raw git/SSH transport
drops identically (#2835).

HTTP 500 is retried **only for read-only callers**, through
:func:`is_retryable_read` (#4119); see ``_READ_RETRYABLE_PATTERNS``.

HTTP 401 "Bad credentials" is treated as transient: GitHub's API
(notably the GraphQL endpoint behind ``gh pr checks --watch``)
intermittently rejects a valid token, with the immediately following
call succeeding. Retrying is safe even for write operations because a
401 is rejected at authentication, before any mutation occurs.

Transport-layer failures (TLS handshake timeout, i/o timeout, connection
refused, DNS "no such host", "server misbehaving", EOF) are emitted by
``gh``'s Go ``net/http`` stack when the request never reaches GitHub's
application layer. Like the 401 case they occur before any server-side
mutation, so retrying is safe for writes as well as reads.

HTTP 404 is **fatal by default**: a 404 normally means the resource does not
exist, so retrying it would only delay a real error (a mistyped run ID, a PR
number from user input or config). The one exception is a resource whose
existence GitHub itself has *just* established — a run ID read from
``gh run list``, a PR URL returned by ``gh pr create`` or ``gh pr list``, an
issue number from ``gh issue create``/``list``. GitHub's API can list or return
such an ID moments before it can serve it (the 2.1.232 ``confirm-main``
failure, #3137), so there a 404 means "not readable yet", not "missing". Wrap
exactly those reads in :func:`retry_known_resource`, which retries a 404 with
the same backoff as transient errors under a ~60 s time budget and then fails
with a clear :class:`KnownResourceNotFoundError`. Never wrap a read whose ID
came from user input or config — it must keep failing fast.

:func:`bounded` puts a wall-clock bound on every call made inside it, retries
included (the arm call of the one PR path, epic vergil-project/.github#1664,
spec §5.4). Each subprocess :func:`run_with_retry` runs is killed once the
bound is reached, no attempt starts past it, and a transient error whose
backoff would end past it is not retried. Each of these stops the call with
:class:`DeadlineExceededError`, which is not a
:class:`subprocess.CalledProcessError`, so no caller mistakes it for a
``gh`` error.
"""

from __future__ import annotations

import contextlib
import contextvars
import logging
import random
import re
import subprocess
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, overload

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

    # Builds a subprocess environment for one attempt: a dict, or ``None`` to
    # inherit the caller's environment. A caller whose credentials can change
    # between attempts (a registered token source that renews, #4496) passes
    # one, so every attempt, a retry after HTTP 401 included, gets a fresh one.
    type EnvFactory = Callable[[], dict[str, str] | None]

log = logging.getLogger(__name__)

MAX_RETRIES = 4
BASE_DELAY_SECS = 2.0
MAX_DELAY_SECS = 60.0
_RETRYABLE_PATTERNS = (
    # HTTP-layer transients
    "http 401",
    "bad credentials",
    "http 502",
    "http 503",
    "http 504",
    "http 429",
    # Proxy/gateway phrasings that carry no "HTTP <code>" token: gh emits
    # "non-200 OK status code: 502 Bad Gateway ..." (and nginx bodies say
    # "502 Bad Gateway"), which the code-only patterns above miss. This gap
    # let a 502 fail `gh pr merge` on the first attempt during the 2026-08-13
    # GitHub incident (#2835).
    "bad gateway",
    "service unavailable",
    "gateway timeout",
    "gateway time-out",  # nginx's hyphenated 504 wording
    # GitHub's generic GraphQL server-side failure ("GraphQL: Something went
    # wrong while executing your query. Please include `<id>` when reporting
    # this issue."). It is GitHub's 5xx-equivalent for GraphQL — usually a
    # backend timeout — and repeatedly stopped vrg-release confirm/wait stages
    # where a plain re-run always succeeded (#3148). Matched on GitHub's exact
    # phrasing so an unrelated "something went wrong" still fails fast. Like
    # the 502/504 patterns above, a write that hits this is retried; a mutation
    # that actually landed then fails loudly on the retry (e.g. "already
    # merged"), never silently.
    "something went wrong while executing your query",
    # net/http transport-layer transients (request never reached the app
    # layer, so retrying is safe for writes too)
    "timed out",
    "timeout",  # "TLS handshake timeout", "i/o timeout", "Client.Timeout"
    "tls handshake",
    "connection reset",
    "connection refused",
    "connection closed",  # SSH transport drop mid-op during an incident
    "kex_exchange_identification",  # SSH handshake aborted by GitHub's frontend
    "no such host",  # DNS resolution failure
    "server misbehaving",  # Go DNS resolver transient
    "eof",  # "unexpected EOF" / "EOF" mid-request
    # raw git transport transients — now reachable because git network ops
    # are wrapped in retry too (#2835), not only the gh/API path.
    "could not read from remote",
    "the remote end hung up",
    # A valid, static SSH key rejected because GitHub's key-lookup backend is
    # degraded presents identically to a real misconfigured key. Per #2835 we
    # retry it, but every attempt is announced (see git.py / vrg_git.py), so a
    # genuine misconfig still surfaces loudly and hard-fails after the last try.
    "permission denied (publickey)",
)


# Retryable only for a read-only call, never through :func:`is_retryable`.
# GitHub's REST API answers a backend blip with a bare HTTP 500 (gh prints
# "HTTP 500 (<url>)"); the release-asset endpoint did so intermittently on
# 2026-11-09, failing three package-index builds in a row on a different old
# asset each time (#4119). A 500 is not in the shared list because GitHub can
# return one after a write has landed: retrying a ``gh issue create`` would
# then create a duplicate silently, where the 502/504 retry's duplicates fail
# loudly. A read has no such risk.
_READ_RETRYABLE_PATTERNS = (
    "http 500",
    "internal server error",
)


def is_retryable(exc: subprocess.CalledProcessError) -> bool:
    """Return True if the error looks like a transient GitHub API failure."""
    detail = ((exc.stderr or "") + (exc.stdout or "")).lower()
    return any(p in detail for p in _RETRYABLE_PATTERNS)


def is_retryable_read(exc: subprocess.CalledProcessError) -> bool:
    """Return True if a **read-only** call's error is transient.

    Everything :func:`is_retryable` accepts, plus GitHub's HTTP 500. Pass it as
    ``call_with_retry(..., retryable=is_retryable_read)`` only where every call
    wrapped is a read, so a 500 that landed server-side can never repeat a
    mutation.
    """
    if is_retryable(exc):
        return True
    detail = ((exc.stderr or "") + (exc.stdout or "")).lower()
    return any(p in detail for p in _READ_RETRYABLE_PATTERNS)


def is_rate_limited(exc: subprocess.CalledProcessError) -> bool:
    """Return True if the error is GitHub refusing a call for exceeding a rate limit.

    gh prints the GraphQL limit as "API rate limit already exceeded for user ID"
    or "API rate limit exceeded for installation ID". The call is refused before
    it runs, so :func:`github.graphql` waits for the limit to reset and retries
    (#5449); this is deliberately not in :data:`_RETRYABLE_PATTERNS`, whose
    backoff is far too short for a limit that resets on the hour.
    """
    detail = ((exc.stderr or "") + (exc.stdout or "")).lower()
    return "rate limit" in detail


def is_secondary_rate_limited(exc: subprocess.CalledProcessError) -> bool:
    """Return True if GitHub refused the call for a *secondary* rate limit (#5530).

    A secondary limit (abuse protection) names itself "secondary rate limit", and
    reports how long to wait as a ``Retry-After`` interval (see
    :func:`retry_after_secs`) rather than a reset time. It is also
    :func:`is_rate_limited`, so the caller tells the two apart here.
    """
    detail = ((exc.stderr or "") + (exc.stdout or "")).lower()
    return "secondary rate limit" in detail


_RETRY_AFTER_PATTERN = re.compile(r"retry-after:\s*(\d+)", re.IGNORECASE)


def retry_after_secs(exc: subprocess.CalledProcessError) -> float | None:
    """The ``Retry-After`` interval in seconds reported with *exc*, or None if none is in it.

    Only the delta-seconds form is read; an HTTP-date, or no ``Retry-After`` at
    all, gives None and the caller backs off instead, logging why.
    """
    detail = (exc.stderr or "") + (exc.stdout or "")
    match = _RETRY_AFTER_PATTERN.search(detail)
    if match is None:
        return None
    return float(match.group(1))


class DeadlineExceededError(Exception):
    """A call inside a :func:`bounded` block ran past its bound, and was not retried."""


@dataclass(frozen=True)
class _Bound:
    deadline: float  # a time.monotonic() value
    secs: float
    what: str


_bound: contextvars.ContextVar[_Bound | None] = contextvars.ContextVar("retry_bound", default=None)


@contextlib.contextmanager
def bounded(secs: float, *, what: str) -> Generator[None]:
    """Bound every call inside the block, retries included, to *secs* seconds from now.

    *what* names the bounded step in the :class:`DeadlineExceededError` that
    a call past the bound raises. Each subprocess :func:`run_with_retry` runs
    gets the time left as its timeout and is killed when it runs out, no
    attempt starts once the bound is reached, and a transient error whose
    backoff would end past the bound is raised as
    :class:`DeadlineExceededError` instead of being retried. A block nested
    in another keeps the nearer of the two bounds.
    """
    bound = _Bound(deadline=time.monotonic() + secs, secs=secs, what=what)
    outer = _bound.get()
    if outer is not None and outer.deadline < bound.deadline:
        bound = outer
    token = _bound.set(bound)
    try:
        yield
    finally:
        _bound.reset(token)


def _past_bound(bound: _Bound, detail: str) -> DeadlineExceededError:
    return DeadlineExceededError(f"{bound.what} ran past its bound of {bound.secs:g}s: {detail}")


def _remaining(bound: _Bound) -> float:
    """Seconds left before *bound*; :class:`DeadlineExceededError` when none are."""
    left = bound.deadline - time.monotonic()
    if left <= 0:
        raise _past_bound(bound, "no further call was made")
    return left


def _run_bounded(args: tuple[Any, ...], kwargs: dict[str, Any]) -> subprocess.CompletedProcess[str]:
    """One ``subprocess.run`` attempt, killed at the bound of the :func:`bounded` block, if any."""
    bound = _bound.get()
    if bound is None:
        unbounded: subprocess.CompletedProcess[str] = subprocess.run(*args, **kwargs)  # noqa: S603
        return unbounded
    left = _remaining(bound)
    own = kwargs.get("timeout")
    if own is not None and own <= left:
        own_bound: subprocess.CompletedProcess[str] = subprocess.run(*args, **kwargs)  # noqa: S603
        return own_bound
    try:
        timed: dict[str, Any] = {**kwargs, "timeout": left}
        bounded_run: subprocess.CompletedProcess[str] = subprocess.run(*args, **timed)  # noqa: S603
        return bounded_run
    except subprocess.TimeoutExpired as exc:
        raise _past_bound(bound, f"the call was stopped after {left:.1f}s") from exc


def pause(secs: float) -> None:
    """Sleep *secs*, unless the :func:`bounded` block's bound would pass first.

    A pause that would end at or past the bound raises
    :class:`DeadlineExceededError` without sleeping, so a caller's own retry
    loop stays inside the bound as :func:`call_with_retry`'s does.
    """
    bound = _bound.get()
    if bound is not None and time.monotonic() + secs >= bound.deadline:
        raise _past_bound(bound, "a pause before trying again would end past it")
    time.sleep(secs)


def compute_delay(attempt: int) -> float:
    """Return a jittered exponential backoff delay for the given attempt."""
    delay: float = min(BASE_DELAY_SECS * (2**attempt), MAX_DELAY_SECS)
    jitter: float = 0.5 + random.random()  # noqa: S311
    return delay * jitter


def run_with_retry(
    *args: Any, env_factory: EnvFactory | None = None, **kwargs: Any
) -> subprocess.CompletedProcess[str]:
    """Run ``subprocess.run`` with retry on transient GitHub API errors.

    Requires ``check=True`` and ``capture_output=True`` (or equivalent)
    so that ``CalledProcessError`` carries stderr/stdout for detection.

    With *env_factory*, the environment is rebuilt for every attempt and
    passed as ``env`` (none when the factory returns ``None``, so the child
    inherits this process's environment). It cannot be combined with an
    ``env`` keyword.
    """
    if env_factory is None:
        return call_with_retry(lambda: _run_bounded(args, kwargs))
    if "env" in kwargs:
        msg = "run_with_retry takes env or env_factory, not both"
        raise TypeError(msg)

    def _attempt(env: dict[str, str] | None) -> subprocess.CompletedProcess[str]:
        attempt_kwargs = kwargs if env is None else {**kwargs, "env": env}
        return _run_bounded(args, attempt_kwargs)

    return call_with_retry(_attempt, env_factory=env_factory)


@overload
def call_with_retry[T](
    fn: Callable[[], T],
    *,
    retryable: Callable[[subprocess.CalledProcessError], bool] = ...,
    env_factory: None = None,
) -> T: ...


@overload
def call_with_retry[T](
    fn: Callable[[dict[str, str] | None], T],
    *,
    retryable: Callable[[subprocess.CalledProcessError], bool] = ...,
    env_factory: EnvFactory,
) -> T: ...


def call_with_retry(
    fn: Callable[..., Any],
    *,
    retryable: Callable[[subprocess.CalledProcessError], bool] = is_retryable,
    env_factory: EnvFactory | None = None,
) -> Any:
    """Call *fn*, retrying a transient ``CalledProcessError`` with bounded backoff.

    The callable form of :func:`run_with_retry`, for code that runs ``gh``
    through an injected transport (e.g. the package-index collector's ``Run``,
    #3153) rather than ``subprocess.run`` directly. An error that *retryable*
    (default :func:`is_retryable`) does not classify as transient is raised at
    once; a transient one is retried up to :data:`MAX_RETRIES` times and then
    the original error is raised. A caller whose calls are all reads may pass
    :func:`is_retryable_read`.

    With *env_factory*, *fn* takes the environment as its one argument, and
    the factory is called afresh before every attempt (#4496), so a retry
    after HTTP 401 never repeats an expired token.
    """
    for attempt in range(MAX_RETRIES + 1):
        bound = _bound.get()
        if bound is not None:
            _remaining(bound)
        try:
            return fn() if env_factory is None else fn(env_factory())
        except subprocess.CalledProcessError as exc:
            if attempt == MAX_RETRIES or not retryable(exc):
                raise
            delay = compute_delay(attempt)
            if bound is not None and time.monotonic() + delay >= bound.deadline:
                detail = ((exc.stderr or "") + (exc.stdout or "")).strip() or str(exc)
                raise _past_bound(bound, f"a transient error was not retried: {detail}") from exc
            log.warning(
                "GitHub API error (attempt %d/%d), retrying in %.1fs",
                attempt + 1,
                MAX_RETRIES + 1,
                delay,
            )
            time.sleep(delay)
    raise AssertionError("unreachable")  # pragma: no cover


# Total time a just-discovered resource may keep returning 404 before we give
# up. GitHub's list-before-readable lag is seconds (#3137); 60 s is generous
# while still surfacing a real problem promptly.
KNOWN_RESOURCE_BUDGET_SECS = 60.0
# Only consulted by retry_known_resource — never part of _RETRYABLE_PATTERNS.
# gh renders a missing resource as "HTTP 404: Not Found" (REST), "release not
# found", or "Could not resolve to a/an <Type>" (GraphQL: pr/issue view).
_NOT_FOUND_PATTERNS = (
    "http 404",
    "not found",
    "could not resolve to a",
)


def is_not_found(exc: subprocess.CalledProcessError) -> bool:
    """Return True if the error is GitHub reporting the resource as missing."""
    detail = ((exc.stderr or "") + (exc.stdout or "")).lower()
    return any(p in detail for p in _NOT_FOUND_PATTERNS)


class KnownResourceNotFoundError(subprocess.CalledProcessError):
    """A resource GitHub just reported still returned 404 after the budget."""

    def __init__(self, resource: str, budget: float, last: subprocess.CalledProcessError) -> None:
        super().__init__(last.returncode, last.cmd, last.stdout, last.stderr)
        self.resource = resource
        self.budget = budget

    def __str__(self) -> str:
        after = f"{self.budget:g}s"
        message = f"{self.resource} was reported by GitHub but still returns 404 after {after}"
        detail = ((self.stderr or "") + (self.stdout or "")).strip()
        return f"{message}: {detail}" if detail else message


def poll_until[T](
    probe: Callable[[], T],
    ready: Callable[[T], bool],
    *,
    budget: float,
    sleep: Callable[[float], None],
    clock: Callable[[], float],
    on_wait: Callable[[T, float], None],
) -> tuple[bool, T]:
    """Call *probe* until *ready* holds for its result or *budget* seconds run out.

    The one poll loop behind every known-resource wait (#3821): between probes
    it sleeps :func:`compute_delay`'s jittered backoff, the last sleep clamped
    to land on the deadline, followed by one final probe. Before each sleep it
    calls *on_wait* with the probe's result and the delay, so the caller can
    log what it is waiting for. Returns ``(True, result)`` as soon as *ready*
    holds, or ``(False, last_result)`` once the budget is spent; deciding what
    a timeout means is the caller's job. An exception from *probe* propagates
    at once and ends the poll.
    """
    deadline = clock() + budget
    attempt = 0
    while True:
        result = probe()
        if ready(result):
            return True, result
        remaining = deadline - clock()
        if remaining <= 0:
            return False, result
        delay = min(compute_delay(attempt), remaining)
        on_wait(result, delay)
        sleep(delay)
        attempt += 1


def retry_known_resource[T](
    fn: Callable[[], T],
    *,
    resource: str,
    budget: float = KNOWN_RESOURCE_BUDGET_SECS,
    sleep: Callable[[float], None] | None = None,
    clock: Callable[[], float] | None = None,
) -> T:
    """Call *fn*, retrying a 404 on a resource whose existence is established.

    Use only when the ID was **just obtained from GitHub itself** (see the
    module docstring). A not-found error is retried with
    :func:`compute_delay`'s backoff until *budget* seconds have elapsed —
    the last sleep is clamped to land on the deadline, followed by one final
    attempt — and then :class:`KnownResourceNotFoundError` names *resource*.
    Any other error propagates immediately (transient errors are already
    retried inside the ``github``/``run_with_retry`` layer *fn* calls).
    *sleep* and *clock* default to :func:`time.sleep`/:func:`time.monotonic`
    (resolved at call time) and are injectable for tests. The loop itself is
    :func:`poll_until`.
    """

    # A probe result is the value boxed in a 1-tuple, or the not-found error.
    def probe() -> tuple[T] | subprocess.CalledProcessError:
        try:
            return (fn(),)
        except subprocess.CalledProcessError as exc:
            if not is_not_found(exc):
                raise
            return exc

    def on_wait(_missing: object, delay: float) -> None:
        log.warning(
            "%s not readable yet (404 right after GitHub reported it), retrying in %.1fs",
            resource,
            delay,
        )

    _, outcome = poll_until(
        probe,
        lambda result: not isinstance(result, subprocess.CalledProcessError),
        budget=budget,
        sleep=sleep or time.sleep,
        clock=clock or time.monotonic,
        on_wait=on_wait,
    )
    if isinstance(outcome, subprocess.CalledProcessError):
        raise KnownResourceNotFoundError(resource, budget, outcome) from outcome
    return outcome[0]
