"""Publish and check the GitHub Actions copies of the trusted-authors configuration.

A GitHub Actions job cannot read the human's host ``identities.toml``, so each
Vergil org carries two org-level Actions variables derived from it (epic
vergil-project/.github#1467, spec §5.1a):

- ``VRG_TRUSTED_AUTHORS``: the compact JSON of
  :func:`~vergil_tooling.lib.trusted_authors.render_actions_value`, the
  ``human`` and ``agents`` lists and **every** listed org's automation App;
- ``VRG_AUTOMATION_APP``: the slug of this org's own automation App.

:func:`publish` writes both from the configuration, with visibility ``all``.
It is a setup step the human runs when an org is set up or the file changes.
:func:`check` reads them back and reports each one that is missing, invalid
or not visible to every repo, and every repository-level variable of either
name, which would override the org copy in that repo's jobs. It is
automation: the daily config audit runs it as the org's automation App.
:func:`expected_values` is what the host file implies, with no GitHub call,
so :func:`drift` can compare it with the audit's uploaded values. :func:`drift`
fetches the ``trusted-authors-values`` artifact of the org's latest Ops run on
``develop``, verifies that run as the org's own Ops workflow, and reports how
its values differ from :func:`expected_values`. Agents may run it: it reads
the artifact only.

Every value here is a login or an App slug, all public. Nothing here reads a
credential. A GitHub API error raises :class:`TrustPublishError` naming the
call; it never reads as "missing" or "clean".
"""

from __future__ import annotations

import difflib
import json
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, cast

from vergil_tooling.lib import github
from vergil_tooling.lib.automation_identity import ORG_VARIABLE as AUTOMATION_VARIABLE
from vergil_tooling.lib.process_errors import error_text
from vergil_tooling.lib.trusted_authors import (
    ACTIONS_ENV,
    org_config,
    parse_actions_value,
    render_actions_value,
)

if TYPE_CHECKING:
    from vergil_tooling.lib.trusted_authors import TrustedAuthors

TRUSTED_AUTHORS_VARIABLE = ACTIONS_ENV
ORG_VARIABLES = (TRUSTED_AUTHORS_VARIABLE, AUTOMATION_VARIABLE)
# Every repo of the org must see the org copies: a repo the variable is not
# visible to would get an empty value, and its jobs would stop.
VISIBILITY = "all"
_APP_PREFIX = "app/"
_BOT_SUFFIX = "[bot]"
# The artifact the Ops workflow uploads from `vrg-trusted-authors check --values-out`.
TRUSTED_ARTIFACT = "trusted-authors-values"
TRUSTED_ARTIFACT_FILE = f"{TRUSTED_ARTIFACT}.json"
# The only run :func:`ops_values` trusts as the source: the org's own Ops workflow on develop.
OPS_WORKFLOW_PATH = ".github/workflows/ops.yml"
OPS_EVENTS = ("schedule", "workflow_dispatch")
OPS_BRANCH = "develop"
_PRETTY_INDENT = 2
_ARTIFACT_LABEL = "actions artifact"
_EXPECTED_LABEL = "configuration (render)"


class TrustPublishError(RuntimeError):
    """A GitHub call of :func:`check` or :func:`publish` failed, or answered in an unknown shape."""


class PublishRefusedError(RuntimeError):
    """:func:`publish` refused before writing: a repository-level variable shadows the org copy."""


@dataclass(frozen=True)
class CheckResult:
    """What :func:`check` found for one org.

    *findings* has one line per problem, metadata only. *shadows* is the
    subset that names a repository-level variable. *values* maps each org
    variable that exists to its current value.
    """

    findings: list[str] = field(default_factory=list)
    shadows: list[str] = field(default_factory=list)
    values: dict[str, str] = field(default_factory=dict)


def expected_values(org: str, authors: TrustedAuthors) -> dict[str, str]:
    """The org variables the configuration implies for *org*, with no GitHub call.

    Raises :class:`ValueError` when *org* has no ``[orgs.<org>]`` stanza.
    """
    config = org_config(authors, org)
    if config is None:
        msg = f"{org} is not a Vergil org: the configuration has no [orgs.{org}] stanza"
        raise ValueError(msg)
    return {
        TRUSTED_AUTHORS_VARIABLE: render_actions_value(authors),
        AUTOMATION_VARIABLE: config.automation_app,
    }


def _read_list(endpoint: str, key: str | None) -> list[dict[str, object]]:
    """Every item of the REST list *endpoint*, each a JSON object, or raise."""
    try:
        items = github.read_json_paginated(endpoint, key)
    except (subprocess.CalledProcessError, ValueError) as exc:
        msg = f"GET {endpoint} failed: {error_text(exc)}"
        raise TrustPublishError(msg) from exc
    objects: list[dict[str, object]] = []
    for item in items:
        if not isinstance(item, dict):
            msg = f"GET {endpoint} returned an item that is not an object"
            raise TrustPublishError(msg)
        objects.append(cast("dict[str, object]", item))
    return objects


def _string_field(item: dict[str, object], name: str, endpoint: str) -> str:
    value = item.get(name)
    if not isinstance(value, str):
        msg = f"GET {endpoint} returned an item with no string {name!r}"
        raise TrustPublishError(msg)
    return value


def _org_variables(org: str) -> dict[str, dict[str, object]]:
    """*org*'s Actions variables of :data:`ORG_VARIABLES`, by name."""
    endpoint = f"orgs/{org}/actions/variables"
    found: dict[str, dict[str, object]] = {}
    for item in _read_list(endpoint, "variables"):
        name = _string_field(item, "name", endpoint).upper()
        if name in ORG_VARIABLES:
            found[name] = item
    return found


def _slug_problem(slug: str) -> str | None:
    """Why *slug* is not a valid bare App slug, or ``None`` when it is."""
    if not slug.strip():
        return "it is empty"
    if slug != slug.strip():
        return "it has surrounding whitespace"
    if slug.startswith(_APP_PREFIX):
        return "it has the 'app/' prefix"
    if slug.endswith(_BOT_SUFFIX):
        return "it has the '[bot]' suffix"
    return None


def _value_findings(org: str, values: dict[str, str]) -> list[str]:
    """The findings on the values of the org variables that exist."""
    findings: list[str] = []
    authors = None
    if TRUSTED_AUTHORS_VARIABLE in values:
        where = f"{org}: org variable {TRUSTED_AUTHORS_VARIABLE} is invalid"
        try:
            authors = parse_actions_value(values[TRUSTED_AUTHORS_VARIABLE], where=where)
        except ValueError as exc:
            findings.append(str(exc))
    slug = values.get(AUTOMATION_VARIABLE)
    if slug is not None:
        problem = _slug_problem(slug)
        if problem is not None:
            findings.append(f"{org}: org variable {AUTOMATION_VARIABLE} is invalid: {problem}")
            slug = None
    if authors is not None and slug is not None:
        config = org_config(authors, org)
        if config is None:
            findings.append(
                f"{org}: org variable {TRUSTED_AUTHORS_VARIABLE} has no stanza for {org}"
            )
        elif config.automation_app != slug:
            findings.append(
                f"{org}: org variable {AUTOMATION_VARIABLE} is {slug!r}, but"
                f" {TRUSTED_AUTHORS_VARIABLE} names {config.automation_app!r} for {org}"
            )
    return findings


def _repo_shadows(org: str) -> list[str]:
    """One finding per repository-level variable of either name in any repo of *org*."""
    repos_endpoint = f"orgs/{org}/repos?type=all"
    shadows: list[str] = []
    for repo in _read_list(repos_endpoint, None):
        full_name = _string_field(repo, "full_name", repos_endpoint)
        endpoint = f"repos/{full_name}/actions/variables"
        for item in _read_list(endpoint, "variables"):
            name = _string_field(item, "name", endpoint).upper()
            if name in ORG_VARIABLES:
                shadows.append(
                    f"{full_name}: repository variable {name} shadows the org variable"
                    " in this repo's jobs"
                )
    return shadows


def check(org: str) -> CheckResult:
    """Check *org*'s Actions copies of the configuration, reading GitHub only.

    A finding for each of :data:`ORG_VARIABLES` that is missing, invalid or
    not visible to every repo, for a ``VRG_AUTOMATION_APP`` that differs from
    the org's ``automation_app`` in ``VRG_TRUSTED_AUTHORS``, and for every
    repository-level variable of either name. Raises
    :class:`TrustPublishError` when a read fails.
    """
    findings: list[str] = []
    values: dict[str, str] = {}
    variables = _org_variables(org)
    endpoint = f"orgs/{org}/actions/variables"
    for name in ORG_VARIABLES:
        item = variables.get(name)
        if item is None:
            findings.append(f"{org}: org variable {name} is missing")
            continue
        values[name] = _string_field(item, "value", endpoint)
        visibility = item.get("visibility")
        if visibility != VISIBILITY:
            findings.append(
                f"{org}: org variable {name} has visibility {visibility!r}, not {VISIBILITY!r}"
            )
    findings += _value_findings(org, values)
    shadows = _repo_shadows(org)
    return CheckResult(findings=findings + shadows, shadows=shadows, values=values)


def publish(org: str, authors: TrustedAuthors) -> CheckResult:
    """Set *org*'s org variables from *authors*, visibility ``all``; return the check before it.

    Runs :func:`check` first and raises :class:`PublishRefusedError`, writing
    nothing, when a repository-level variable shadows either org variable:
    the published copy would not reach that repo's jobs. Raises
    :class:`ValueError` when *org* is not listed, and
    :class:`TrustPublishError` when a read or a write fails.
    """
    expected = expected_values(org, authors)
    before = check(org)
    if before.shadows:
        listed = "; ".join(before.shadows)
        msg = f"refusing to publish to {org}: remove the repository-level variables first: {listed}"
        raise PublishRefusedError(msg)
    for name, value in expected.items():
        body: dict[str, object] = {"name": name, "value": value, "visibility": VISIBILITY}
        if name in before.values:
            method, endpoint = "PATCH", f"orgs/{org}/actions/variables/{name}"
        else:
            method, endpoint = "POST", f"orgs/{org}/actions/variables"
        try:
            github.write_json(method, endpoint, body)
        except subprocess.CalledProcessError as exc:
            msg = f"{method} {endpoint} failed: {error_text(exc)}"
            raise TrustPublishError(msg) from exc
    return before


@dataclass(frozen=True)
class OpsValues:
    """The values one Ops run uploaded as the ``trusted-authors-values`` artifact.

    *values* maps each variable name to its value; *url* is the run's page when
    GitHub gives one.
    """

    org: str
    run_id: str
    created_at: str
    url: str | None
    values: dict[str, str]


@dataclass(frozen=True)
class DriftResult:
    """What :func:`drift` compared for one org: the artifact's values and the configuration's."""

    ops: OpsValues
    expected: dict[str, str]

    @property
    def differs(self) -> bool:
        """True when the two sides are not exactly equal, names and values both."""
        return self.ops.values != self.expected

    @property
    def formatting_only(self) -> bool:
        """True when the sides differ but their pretty-printed forms are identical."""
        return self.differs and _pretty_all(self.ops.values) == _pretty_all(self.expected)


def _pretty(value: str) -> str:
    """*value* pretty-printed when it parses as JSON, else as-is."""
    try:
        parsed = json.loads(value)
    except ValueError:
        return value
    return json.dumps(parsed, indent=_PRETTY_INDENT, sort_keys=False, ensure_ascii=False)


def _pretty_all(values: dict[str, str]) -> dict[str, str]:
    return {name: _pretty(value) for name, value in values.items()}


def _lines(text: str | None) -> list[str]:
    """The lines of *text* for a diff, none when the variable is absent on that side."""
    return [] if text is None else text.split("\n")


def drift_report(result: DriftResult) -> list[str]:
    """The lines to print for one org: its Ops run, then no drift or the diff of each variable."""
    ops = result.ops
    run = f"Ops run {ops.run_id} ({ops.created_at})"
    if ops.url is not None:
        run = f"{run} {ops.url}"
    lines = [f"{ops.org}: {run}"]
    if not result.differs:
        return [*lines, f"{ops.org}: no drift"]
    lines.append(f"DRIFT: {ops.org}: the values the Ops run uploaded differ from the configuration")
    if result.formatting_only:
        return [*lines, "differs only in formatting"]
    for name in sorted(ops.values.keys() | result.expected.keys()):
        actual = ops.values.get(name)
        expected = result.expected.get(name)
        left = None if actual is None else _pretty(actual)
        right = None if expected is None else _pretty(expected)
        if left == right:
            continue
        lines.append(f"{name}:")
        lines += difflib.unified_diff(
            _lines(left),
            _lines(right),
            fromfile=_ARTIFACT_LABEL,
            tofile=_EXPECTED_LABEL,
            lineterm="",
        )
    checked: list[str] = lines
    return checked


def _int_field(item: dict[str, object], name: str, endpoint: str) -> int:
    value = item.get(name)
    if not isinstance(value, int):
        msg = f"GET {endpoint} returned an item with no integer {name!r}"
        raise TrustPublishError(msg)
    return value


def _run_endpoint(org: str, run_id: int) -> str:
    return f"repos/{org}/.github/actions/runs/{run_id}"


def _newest_ops_run_id(org: str, artifacts: list[dict[str, object]], endpoint: str) -> int:
    """The run id of the newest unexpired artifact a *develop* run uploaded, or raise."""
    candidates: list[tuple[str, int]] = []
    for item in artifacts:
        expired = item.get("expired")
        if not isinstance(expired, bool):
            msg = f"GET {endpoint} returned an item with no boolean 'expired'"
            raise TrustPublishError(msg)
        if expired:
            continue
        workflow_run = item.get("workflow_run")
        if not isinstance(workflow_run, dict):
            msg = f"GET {endpoint} returned an item with no 'workflow_run' object"
            raise TrustPublishError(msg)
        run = cast("dict[str, object]", workflow_run)
        if _string_field(run, "head_branch", endpoint) == OPS_BRANCH:
            created = _string_field(item, "created_at", endpoint)
            candidates.append((created, _int_field(run, "id", endpoint)))
    if not candidates:
        msg = (
            f"no unexpired {TRUSTED_ARTIFACT} artifact of a {OPS_BRANCH} run in {org}/.github:"
            " the drift comparison cannot run, and is never read as no drift"
        )
        raise TrustPublishError(msg)
    return max(candidates)[1]


def _ops_run(org: str, run_id: int) -> dict[str, object]:
    """Ops run *run_id* of *org*'s ``.github``, read back and verified as the trusted source."""
    endpoint = _run_endpoint(org, run_id)
    try:
        raw = github.read_json("api", endpoint)
    except (subprocess.CalledProcessError, ValueError) as exc:
        msg = f"GET {endpoint} failed: {error_text(exc)}"
        raise TrustPublishError(msg) from exc
    if not isinstance(raw, dict):
        msg = f"GET {endpoint} returned an answer that is not an object"
        raise TrustPublishError(msg)
    run = raw
    mismatches: list[str] = []
    if run.get("path") != OPS_WORKFLOW_PATH:
        mismatches.append(f"path is {run.get('path')!r}, not {OPS_WORKFLOW_PATH!r}")
    if run.get("event") not in OPS_EVENTS:
        mismatches.append(f"event is {run.get('event')!r}, not one of {', '.join(OPS_EVENTS)}")
    if run.get("head_branch") != OPS_BRANCH:
        mismatches.append(f"head_branch is {run.get('head_branch')!r}, not {OPS_BRANCH!r}")
    if mismatches:
        msg = (
            f"Ops run {run_id} of {org}/.github is not a run of the org's Ops workflow on"
            f" {OPS_BRANCH}: " + "; ".join(mismatches)
        )
        raise TrustPublishError(msg)
    return run


def _artifact_document(org: str, run_id: int) -> object:
    """The parsed JSON of ``trusted-authors-values.json`` from Ops run *run_id*.

    The download goes to a fresh directory; the file is parsed, never run, and
    no path is taken from its content.
    """
    where = f"the {TRUSTED_ARTIFACT} artifact of Ops run {run_id} in {org}/.github"
    with tempfile.TemporaryDirectory() as tmp:
        try:
            github.read_output(
                "run",
                "download",
                str(run_id),
                "--repo",
                f"{org}/.github",
                "--name",
                TRUSTED_ARTIFACT,
                "--dir",
                tmp,
            )
        except (subprocess.CalledProcessError, ValueError) as exc:
            msg = f"could not download {where}: {error_text(exc)}"
            raise TrustPublishError(msg) from exc
        path = Path(tmp) / TRUSTED_ARTIFACT_FILE
        if not path.is_file():
            msg = f"{where} has no {TRUSTED_ARTIFACT_FILE}"
            raise TrustPublishError(msg)
        raw = path.read_bytes()
    try:
        return json.loads(raw)
    except ValueError as exc:
        msg = f"{TRUSTED_ARTIFACT_FILE} in {where} is not JSON: {exc}"
        raise TrustPublishError(msg) from exc


def _artifact_values(org: str, document: object, run_id: int) -> dict[str, str]:
    """*org*'s variables from *document*, which must be ``{"<org>": {name: value}}``."""
    where = f"{TRUSTED_ARTIFACT_FILE} of Ops run {run_id} in {org}/.github"
    if not isinstance(document, dict):
        msg = f"{where} is not a JSON object"
        raise TrustPublishError(msg)
    entries = cast("dict[str, object]", document)
    for entry_org, entry in entries.items():
        if not isinstance(entry, dict) or not all(
            isinstance(value, str) for value in cast("dict[str, object]", entry).values()
        ):
            msg = f"{where} has no {{name: value}} object of string values for {entry_org!r}"
            raise TrustPublishError(msg)
    if org not in entries:
        msg = f"{where} has no entry for {org}"
        raise TrustPublishError(msg)
    return dict(cast("dict[str, str]", entries[org]))


def ops_values(org: str) -> OpsValues:
    """The values of *org*'s ``trusted-authors-values`` artifact from its latest *develop* Ops run.

    Only a run of ``.github/workflows/ops.yml`` on ``develop``, by a schedule or
    a manual dispatch, is trusted as the source. Raises :class:`TrustPublishError`
    when no unexpired artifact of such a run exists, when a read, the download
    or the run's check fails, or when the artifact is not the expected JSON.
    """
    endpoint = f"repos/{org}/.github/actions/artifacts?name={TRUSTED_ARTIFACT}"
    run_id = _newest_ops_run_id(org, _read_list(endpoint, "artifacts"), endpoint)
    run = _ops_run(org, run_id)
    values = _artifact_values(org, _artifact_document(org, run_id), run_id)
    html_url = run.get("html_url")
    return OpsValues(
        org=org,
        run_id=str(run_id),
        created_at=_string_field(run, "created_at", _run_endpoint(org, run_id)),
        url=html_url if isinstance(html_url, str) else None,
        values=values,
    )


def drift(org: str, authors: TrustedAuthors) -> DriftResult:
    """Compare *org*'s artifact values with what :func:`expected_values` renders from *authors*.

    Raises :class:`ValueError` when *org* has no ``[orgs.<org>]`` stanza, and
    :class:`TrustPublishError` as :func:`ops_values` does.
    """
    expected = expected_values(org, authors)
    return DriftResult(ops=ops_values(org), expected=expected)
