"""The merge-review request builder's rules: what it checks and what it writes.

``vrg-merge-review-request`` (the CLI) gathers the inputs; this module holds
every refusal and builds the request object of
``docs/specs/merge-review-protocol.md`` ("The request"). A refusal is a
:class:`RequestError` naming the reason, raised through :func:`refuse`; its
``exit_code`` is 1, or :data:`EXIT_REBASED` when a check's fix base is no
longer an ancestor of ``HEAD``, so the caller can tell that stop apart.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn

from vergil_tooling.lib import (
    epic_audit,
    epic_chain,
    epics,
    github,
    proxies,
    repo_config,
    repo_steering,
    trust,
)
from vergil_tooling.lib.epics import parse_issue_ref
from vergil_tooling.lib.merge_review.capture import capture_path, check_capture
from vergil_tooling.lib.merge_review.result import ResultError, check_request, parse_result
from vergil_tooling.lib.merge_review.schema import (
    MAX_READ_LINES,
    REQUEST_SCHEMA,
    earlier_steps,
    patch_checker,
)
from vergil_tooling.lib.repo_config import ClaudeMdMarkerError, EngineeringPrinciplesError
from vergil_tooling.lib.rulings import RulingError
from vergil_tooling.lib.rulings.comments import read_stream
from vergil_tooling.lib.rulings.draft_ref import require_remote_is
from vergil_tooling.lib.rulings.identity import human_login
from vergil_tooling.lib.trusted_authors import (
    TrustedAuthorsNotConfiguredError,
    load_trusted_authors,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from vergil_tooling.lib.epics import IssueRef
    from vergil_tooling.lib.merge_review.result import Result
    from vergil_tooling.lib.rulings.comments import IssueComment
    from vergil_tooling.lib.validate_record import ValidateRecord

#: The exit code of a check whose fix base was rebased away (the skill's ``B1``).
EXIT_REBASED = 3

#: A full commit SHA, SHA-1 or SHA-256, as ``git rev-parse`` prints it.
_COMMIT_SHA_RE = re.compile(r"^[0-9a-f]{40}(?:[0-9a-f]{24})?$")


class RequestError(Exception):
    """The builder refuses; ``exit_code`` is what the CLI exits with."""

    def __init__(self, message: str, exit_code: int = 1) -> None:
        super().__init__(message)
        self.exit_code = exit_code


def refuse(message: str, exit_code: int = 1) -> NoReturn:
    """Raise the builder's one refusal, :class:`RequestError`."""
    raise RequestError(message, exit_code)


def _unreadable(detail: str) -> NoReturn:
    """Refuse because the issue or its epic could not be read as expected."""
    refuse(f"cannot read the issue or its epic: {detail}")


def request_file(step: str) -> str:
    """The request's file name for *step*."""
    return f"request-{step}.json"


def commits_file(step: str) -> str:
    """A batch PR's per-commit patch file name for *step*."""
    return f"commits-{step}.patch"


_LINE_RE = re.compile(rb"[^\n]*\n")


def split_lines(data: bytes, max_lines: int) -> list[bytes]:
    """Split *data* on line boundaries into chunks of at most *max_lines* newlines.

    A line is the bytes up to and including a newline. Bytes after the last
    newline, if any, join the last chunk, so the chunks always concatenate
    back to *data* exactly, and each chunk's newline count is at most
    *max_lines*.
    """
    if max_lines < 1:
        msg = "max_lines must be at least 1"
        raise ValueError(msg)
    lines = _LINE_RE.findall(data)
    if not lines:
        return [data] if data else []
    chunks = [b"".join(lines[i : i + max_lines]) for i in range(0, len(lines), max_lines)]
    chunks[-1] += data[sum(len(line) for line in lines) :]
    return chunks


def plan_parts(data: bytes, part_path: Callable[[int], Path]) -> list[tuple[Path, bytes]]:
    """The numbered parts of a diff *data* of more than :data:`MAX_READ_LINES` lines.

    Each part holds at most :data:`MAX_READ_LINES` lines and is written to
    ``part_path(number)``, numbered from 1. A diff at or under the limit has
    no parts, so the result is empty.
    """
    if data.count(b"\n") <= MAX_READ_LINES:
        return []
    return [
        (part_path(number), chunk)
        for number, chunk in enumerate(split_lines(data, MAX_READ_LINES), start=1)
    ]


def part_manifest(parts: Sequence[tuple[Path, bytes]]) -> list[dict[str, object]]:
    """The request's manifest of *parts*: each ``{"path", "lines"}``, lines being its newlines."""
    return [{"path": str(path), "lines": chunk.count(b"\n")} for path, chunk in parts]


def read_engineering_principles(worktree: Path, base_sha: str) -> str:
    """Return the engineering principles CLAUDE.md carries at *base_sha*.

    The text is read at the base, never the worktree, so the reviewer judges
    the change against the principles its base states. A missing or broken
    template region, or a missing or repeated section, refuses, naming
    CLAUDE.md at the base. A git failure is left to the caller's handler.
    """
    try:
        return repo_config.engineering_principles_at(worktree, base_sha)
    except (ClaudeMdMarkerError, EngineeringPrinciplesError) as exc:
        _refuse_claude_md(base_sha, exc)


def read_repo_steering(worktree: Path, base_sha: str) -> str:
    """Return the task repo's own steering CLAUDE.md carries at *base_sha*.

    The raw text outside the template region, as ``vrg-repo-steering --rev
    <base_sha>`` prints it, ``""`` when the repo wrote none. It is read at the
    base, never the worktree, as the principles are. A missing CLAUDE.md or a
    missing or broken template region refuses, naming CLAUDE.md at the base.
    A git failure is left to the caller's handler.
    """
    try:
        return repo_steering.own_steering_at(worktree, base_sha)
    except (ClaudeMdMarkerError, repo_steering.MissingClaudeMdError) as exc:
        _refuse_claude_md(base_sha, exc)


def _refuse_claude_md(base_sha: str, exc: Exception) -> NoReturn:
    """Refuse because CLAUDE.md at *base_sha* cannot be read as the request needs."""
    refuse(f"CLAUDE.md at {base_sha[:12]}: {exc}")


def parse_task_issue(ref: str) -> IssueRef:
    """Parse ``--issue``: exactly ``owner/name#N`` with ``N`` at least 1."""
    try:
        issue = parse_issue_ref(ref, default_repo="")
    except ValueError:
        refuse(f"--issue must be owner/name#N, not {ref!r}")
    if issue.number < 1:
        refuse(f"--issue must name an issue number of 1 or more, not {ref!r}")
    return issue


def check_clone_is_repo(
    owner: str,
    repo: str,
    command: str = "vrg-merge-review-request",
    what: str = "the issue's repo",
) -> None:
    """Refuse unless the current clone's ``origin`` is the ``owner/repo`` repository.

    The private directory is resolved from the current directory's main
    clone, so a run from a clone of another repository would write there,
    where a resumed run never looks. The check is
    :func:`vergil_tooling.lib.rulings.draft_ref.require_remote_is`, the one
    ``vrg-ruling draft`` makes: every push URL of ``origin`` must name the
    repository on github.com or, on a machine with a forge, on the forge. The refusal names both repositories, calls the
    expected one *what*, never a URL, and tells the caller to run *command*
    in a clone of that repository.
    """
    try:
        require_remote_is(f"{owner}/{repo}", command=command, what=what)
    except RulingError as exc:
        refuse(str(exc))


def check_clone_is_issue_repo(issue: IssueRef, command: str = "vrg-merge-review-request") -> None:
    """Refuse unless the current clone's ``origin`` is *issue*'s repository.

    :func:`check_clone_is_repo` for the issue's own repository.
    """
    check_clone_is_repo(issue.owner, issue.repo, command=command)


def check_validated(record: ValidateRecord, head: str, *, worktree_clean: bool) -> None:
    """Refuse unless ``HEAD`` is committed and passed a full, clean vrg-validate run."""
    rerun = "run vrg-container-run -- vrg-validate on the committed branch"
    if not worktree_clean:
        refuse("the worktree has uncommitted or untracked changes: commit them first")
    if record.head != head:
        refuse(f"vrg-validate last ran at {record.head[:12]}, not at HEAD {head[:12]}: {rerun}")
    if record.exit_code != 0:
        refuse(f"the last vrg-validate run exited {record.exit_code}: {rerun}")
    if not record.full:
        refuse(f"the last vrg-validate run was partial (--check): {rerun} in full")
    if not record.clean_at_start:
        refuse(f"the last vrg-validate run started with uncommitted changes: {rerun}")
    if record.not_passed:
        names = ", ".join(record.not_passed)
        refuse(f"the last vrg-validate run did not pass every stage ({names}): {rerun}")


@dataclass(frozen=True)
class TaskContext:
    """What GitHub holds about the task: its body and its epic's other open tasks."""

    issue_body: str
    epic_open_tasks: list[dict[str, str]]


def fetch_task_context(issue: IssueRef, batch: Sequence[IssueRef] = ()) -> TaskContext:
    """Read *issue*'s body and derive its epic's open tasks, both from GitHub.

    The task is **under an epic** when its native parent, read through the
    chain layer (a continuation means its chain's head), carries the ``epic``
    label and not ``ad-hoc``; its open tasks are then the open native
    children of the whole chain, as ``{"ref": "owner/name#N", "title": "..."}``,
    leaving out the task itself and every issue of its *batch* PR, whose
    scopes the request carries. When that parent is a **proxy** (it also
    carries ``proxy``), they are instead the open children of the proxy's
    primary, its own and every proxy's, as ``vrg-epic-audit --epic`` lists
    them (:func:`_primary_open_tasks`). A task with no native parent, or
    whose parent is not such an epic, has none. Nothing is taken from a file
    the agent wrote. A read failure, an unexpected shape or a broken proxy
    link is a refusal, never an empty body or an empty list; a missing GitHub
    token propagates to the CLI's auth-error boundary.
    """
    left_out = {ref.slug.lower() for ref in (issue, *batch)}
    try:
        with github.target_org(issue.owner):
            body, parent, is_proxy = _fetch_task(issue)
        if parent is None:
            tasks = []
        elif is_proxy:
            tasks = _primary_open_tasks(parent, left_out)
        else:
            with github.target_org(issue.owner):
                tasks = _open_sub_issues(parent, left_out)
    except github.MissingGitHubTokenError:
        raise
    except github.NoInstallationError as exc:
        _unreadable(github.no_installation_message(exc))
    except (
        TrustedAuthorsNotConfiguredError,
        github.GitHubAPIError,
        # A GraphQL error, a short sub-issue or label read, chain drift
        # (ChainDriftError), or a broken proxy link (ProxyLinkError).
        RuntimeError,
        # A proxy body the trust layer does not trust gives no Primary: link,
        # or one it cannot read in full (spec §5.2 of epic .github#1467).
        trust.UntrustedContentError,
        trust.TrustReadError,
    ) as exc:
        _unreadable(str(exc))
    return TaskContext(issue_body=body, epic_open_tasks=tasks)


def _primary_open_tasks(proxy: IssueRef, left_out: set[str]) -> list[dict[str, str]]:
    """The open children of *proxy*'s primary, its own and its proxies', without *left_out*.

    The primary comes from the proxy's ``Primary:`` line
    (:func:`proxies.primary_of`), and its trusted ``Proxy:`` comments must name
    *proxy* back; the children are :func:`epic_audit.epic_children`'s, which
    checks every listed proxy's ``Primary:`` line the same way. A broken link
    on either side raises :class:`proxies.ProxyLinkError`, never a shorter
    list. Each read runs under the token of the org it touches. *left_out*
    holds lowercased ``owner/name#N`` slugs.
    """
    with github.target_org(proxy.owner):
        primary = proxies.primary_of(proxy)
    with github.target_org(primary.owner):
        listed = proxies.proxies_of(primary)
    if proxy.slug.lower() not in {ref.slug.lower() for ref in listed}:
        raise proxies.ProxyLinkError(proxies.unlisted_message(proxy, primary))
    return [
        {"ref": child.ref.slug, "title": child.title}
        for child in epic_audit.epic_children(primary)
        if child.state.upper() == "OPEN" and child.ref.slug.lower() not in left_out
    ]


def fetch_issue_body(issue: IssueRef) -> str:
    """Read *issue*'s body from GitHub, refusing as :func:`fetch_task_context` does."""
    try:
        with github.target_org(issue.owner):
            body, _parent, _is_proxy = _fetch_task(issue)
    except github.MissingGitHubTokenError:
        raise
    except (
        TrustedAuthorsNotConfiguredError,
        github.GitHubAPIError,
        RuntimeError,  # a GraphQL error
        trust.UntrustedContentError,
        trust.TrustReadError,
    ) as exc:
        _unreadable(str(exc))
    return body


def _labels_of(epic: IssueRef) -> set[str]:
    """*epic*'s label names, refusing a response of any other shape."""
    raw = github.read_json(
        "issue", "view", str(epic.number), "--repo", f"{epic.owner}/{epic.repo}",
        "--json", "labels",
    )  # fmt: skip
    labels = raw.get("labels") if isinstance(raw, dict) else None
    if not isinstance(labels, list):
        _unreadable(f"{epic.slug}: its labels are unreadable")
    names: set[str] = set()
    for label in labels:
        name = label.get("name") if isinstance(label, dict) else None
        if not isinstance(name, str):
            _unreadable(f"{epic.slug}: a label has no name")
        names.add(name)
    return names


def _fetch_task(issue: IssueRef) -> tuple[str, IssueRef | None, bool]:
    """*issue*'s body and, when it is under an epic, that epic's ref and whether it is a proxy.

    The body comes through the trust layer and must be trusted
    (``require_body=True``): an untrusted body raises
    :class:`~vergil_tooling.lib.trust.UntrustedContentError`, metadata only,
    and is never handed to the reviewer as the task's scope.

    The epic is read through the chain layer (epic vergil-project/.github#1609):
    a task linked in a continuation is under its chain's head
    (:func:`epics.native_parent_of`), and the head's labels decide. Chain
    drift raises, as any failed read does.
    """
    content = trust.read_issue(f"{issue.owner}/{issue.repo}", issue.number, require_body=True)
    body = content.body or ""
    parent = epics.native_parent_of(issue)
    if parent is None:
        return body, None, False
    names = _labels_of(parent)
    if "epic" not in names or "ad-hoc" in names:
        return body, None, False
    return body, parent, epics.is_proxy(names)


def _open_sub_issues(epic: IssueRef, left_out: set[str]) -> list[dict[str, str]]:
    """*epic*'s open native children across its chain, as ``{ref, title}``, without *left_out*.

    *epic* is a head: its items and every continuation's, in container order,
    the continuations themselves excluded
    (:func:`~vergil_tooling.lib.epic_chain.chain_child_states`; chain drift
    raises). *left_out* holds lowercased ``owner/name#N`` slugs.
    """
    return [
        {"ref": child.ref.slug, "title": child.title}
        for child in epic_chain.chain_child_states(epic)
        if child.state == "OPEN" and child.ref.slug.lower() not in left_out
    ]


@dataclass(frozen=True)
class HumanComments:
    """The human's unedited comments on the issue, and how many edited ones were left out."""

    comments: list[dict[str, str]]
    excluded_edited: int


def human_comments(comments: Sequence[IssueComment], human: str) -> HumanComments:
    """The comments by *human*, oldest first, as ``{"author", "created_at", "body"}``.

    Only a comment authenticated as the human login can amend the scope a
    merge review judges against, so every other author (an agent, a third
    party, a deleted account) is dropped. An edited human comment is left
    out too, as ``vrg-ruling`` refuses an edited reply, and counted. A kept
    comment whose ``created_at`` is not an ISO 8601 timestamp with a time
    zone is refused by its comment ID, never echoing a value.
    """
    kept: list[dict[str, str]] = []
    edited = 0
    for comment in comments:
        if comment.author != human:
            continue
        if comment.edited:
            edited += 1
            continue
        if not _is_zoned_timestamp(comment.created_at):
            refuse(
                f"comment {comment.id} on the issue has a created_at that is not"
                " an ISO 8601 timestamp with a time zone"
            )
        kept.append(
            {"author": comment.author, "created_at": comment.created_at, "body": comment.body}
        )
    return HumanComments(comments=kept, excluded_edited=edited)


def fetch_human_comments(issue: IssueRef) -> HumanComments:
    """Read every page of *issue*'s comments and keep the human's unedited ones.

    The human login comes from the trusted-authors configuration, which must
    list exactly one; the comments come from
    :func:`vergil_tooling.lib.rulings.comments.read_stream`, the trust-layer
    reader ``vrg-ruling`` uses, so a comment by a User account named like a
    trusted one, or one an outsider edited, is never kept. A configuration or
    read failure is a refusal, but
    a missing GitHub token propagates to the CLI's auth-error boundary. An
    invalid configuration's ``ValueError`` propagates too; the CLI reports it.
    """
    try:
        authors = load_trusted_authors()
        human = human_login(authors)
        with github.target_org(issue.owner):
            fetched = read_stream(f"{issue.owner}/{issue.repo}", issue.number, authors).comments
    except github.MissingGitHubTokenError:
        raise
    except (
        RulingError,
        TrustedAuthorsNotConfiguredError,
        trust.TrustReadError,
        github.GitHubAPIError,
        RuntimeError,  # a GraphQL error response
    ) as exc:
        refuse(f"cannot read the issue's comments: {exc}")
    return human_comments(fetched, human)


def _is_zoned_timestamp(text: str) -> bool:
    """Whether *text* is an ISO 8601 date and time that carries a time zone."""
    try:
        stamp = datetime.fromisoformat(text)
    except ValueError:
        return False
    return stamp.tzinfo is not None


def design_source_paths(paths: Sequence[str]) -> list[str]:
    """Each design source as an absolute path, refusing one that is not a file."""
    resolved: list[str] = []
    for raw in paths:
        path = Path(raw).resolve()
        if not path.is_file():
            refuse(f"design source {raw} is not a readable file")
        resolved.append(str(path))
    return resolved


def read_earlier_results(
    private_dir: Path, step: str, result_paths: Sequence[str]
) -> list[tuple[str, Result]]:
    """Check every earlier step's result against that step's stored request.

    *result_paths* are in step order, one per step before *step*. Each is
    checked as ``vrg-merge-review-check`` checks it, against
    ``request-<earlier>.json`` in *private_dir*: first its capture record
    (:func:`check_capture`, rule 10), so a result edited after its own
    step's check is refused, then :func:`parse_result`. The patches beside
    each result (``diff-<earlier>.patch``, ``fix-<earlier>.patch``) are read
    only when a coverage line reports ``N+1`` lines, as the check CLI reads
    them. Returns ``(absolute path, checked result)`` pairs.
    """
    steps = earlier_steps(step)
    if len(result_paths) != len(steps):
        refuse(
            f"a {step} needs one --earlier-result per earlier step, in order"
            f" ({', '.join(steps)}); got {len(result_paths)}"
        )
    checked: list[tuple[str, Result]] = []
    for earlier, raw in zip(steps, result_paths, strict=True):
        path = Path(raw).resolve()
        request_path = private_dir / request_file(earlier)
        try:
            request = json.loads(request_path.read_text(encoding="utf-8"))
            result_bytes = path.read_bytes()
            text = result_bytes.decode("utf-8")
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            refuse(f"cannot read the {earlier} request or result: {exc}")
        if not isinstance(request, dict):
            refuse(f"{request_path} must hold a JSON object")
        try:
            check_capture(
                capture_path(path, earlier),
                result_bytes,
                step=earlier,
                request_id=check_request(request).request_id,
            )
            checked.append(
                (
                    str(path),
                    parse_result(
                        text,
                        request,
                        patch_ends_with_newline=patch_checker(path.parent, earlier, ResultError),
                    ),
                )
            )
        except ResultError as exc:
            refuse(f"the {earlier} result {path} fails the result check: {exc}")
    return checked


def check_fix_base(private_dir: Path, step: str, fix_base_sha: str) -> None:
    """Refuse a check's fix base unless it is the ``HEAD`` the previous step judged.

    The previous step's ``head_sha`` is read from its stored
    ``request-<previous>.json`` in *private_dir*, so the check's fix diff
    always starts where the judged change ended.
    """
    previous = earlier_steps(step)[-1]
    request_path = private_dir / request_file(previous)
    try:
        request = json.loads(request_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        refuse(f"cannot read the {previous} request: {exc}")
    judged = request.get("head_sha") if isinstance(request, dict) else None
    if not isinstance(judged, str) or _COMMIT_SHA_RE.fullmatch(judged) is None:
        refuse(f"{request_path} must hold a head_sha that is a full commit SHA")
    if fix_base_sha != judged:
        refuse(
            f"--fix-base {fix_base_sha[:12]} is not the HEAD the {previous} judged"
            f" ({judged[:12]}, the head_sha of {request_path.name}): give that commit"
        )


def earlier_finding_ids(
    results: Sequence[Result], fix_ids: Sequence[str], ruled_ids: Sequence[str]
) -> list[str]:
    """The IDs a check asks about: *fix_ids*, once every rule on them holds.

    Every ID in *fix_ids* (asked to change) and *ruled_ids* (an earlier
    defect the human excused) must have been raised by an earlier result,
    and none may be in both. Every earlier defect must be named by one of
    the two, unless its latest status in a later result is ``fixed``.
    *ruled_ids* are not sent to the reviewer.
    """
    if not fix_ids:
        refuse("nothing to check: give --fix-id for each earlier finding asked to change")
    for flag, ids in (("--fix-id", fix_ids), ("--ruled-id", ruled_ids)):
        repeated = sorted({i for i in ids if ids.count(i) > 1})
        if repeated:
            refuse(f"{flag} names {', '.join(repeated)} more than once")
    both = sorted(set(fix_ids) & set(ruled_ids))
    if both:
        refuse(f"{', '.join(both)} given to both --fix-id and --ruled-id")
    raised = {finding.id: finding for result in results for finding in result.findings}
    unknown = [i for i in (*fix_ids, *ruled_ids) if i not in raised]
    if unknown:
        refuse(f"no earlier result raised {', '.join(unknown)}")
    latest: dict[str, str] = {}
    for result in results:
        latest.update(result.fix_status)
    excused = {*fix_ids, *ruled_ids, *(i for i, status in latest.items() if status == "fixed")}
    unnamed = [i for i, finding in raised.items() if finding.kind == "defect" and i not in excused]
    if unnamed:
        refuse(f"earlier defect {', '.join(unnamed)} named by neither --fix-id nor --ruled-id")
    return list(fix_ids)


@dataclass(frozen=True)
class CheckFields:
    """The fields a check adds to the request.

    ``fix_diff_lines`` is the newline count of the fix diff, and
    ``fix_diff_parts`` its manifest, which only a fix diff over
    :data:`MAX_READ_LINES` lines carries.
    """

    fix_base_sha: str
    fix_diff_path: str
    fix_diff_lines: int
    fix_diff_parts: list[dict[str, object]]
    earlier_result_paths: list[str]
    earlier_finding_ids: list[str]


@dataclass(frozen=True)
class BatchFields:
    """The fields a request for a fix to an open batch PR adds.

    ``issues`` is ``batch_issues``: every other issue the PR closes, each
    with its own scope. ``commits`` is ``batch_commits``: every commit under
    review, with the issue it belongs to. ``commits_path`` is
    ``batch_commits_path``, the patch of each commit on its own.
    """

    issues: list[dict[str, object]]
    commits: list[dict[str, str]]
    commits_path: str


@dataclass(frozen=True)
class FixFields:
    """The fields every ``--pr`` request adds: which commits are the fix to the open PR.

    ``pr_head_sha`` is ``pr_head_sha``, the PR's head commit as GitHub reports
    it. ``commits`` is ``fix_commits``: the commits after it up to ``HEAD``,
    oldest first, each ``{"sha", "subject"}``; ``None`` (JSON ``null``) when
    the PR head is no longer an ancestor of ``HEAD``, the branch was rebased.
    """

    pr_head_sha: str
    commits: list[dict[str, str]] | None


@dataclass(frozen=True)
class RequestFields:
    """Every field a review's request carries; ``batch`` and ``fix`` only with a ``--pr``.

    ``diff_parts`` is the manifest of the diff's parts, which only a diff over
    :data:`MAX_READ_LINES` lines carries.
    """

    request_id: str
    step: str
    issue: IssueRef
    issue_body: str
    issue_comments: HumanComments
    base_sha: str
    head_sha: str
    worktree: str
    diff_path: str
    diff_lines: int
    diff_parts: list[dict[str, object]]
    change_class: str
    design_sources: list[str]
    validate_stages: list[str]
    epic_open_tasks: list[dict[str, str]]
    engineering_principles: str
    repo_steering: str
    batch: BatchFields | None = None
    fix: FixFields | None = None


def build_request(fields: RequestFields, check: CheckFields | None) -> dict[str, object]:
    """The request object, a batch PR's, a ``--pr``'s and a check's fields added when given."""
    request: dict[str, object] = {
        "schema": REQUEST_SCHEMA,
        "request_id": fields.request_id,
        "step": fields.step,
        "repo": f"{fields.issue.owner}/{fields.issue.repo}",
        "issue": fields.issue.slug,
        "issue_body": fields.issue_body,
        "issue_comments": fields.issue_comments.comments,
        "issue_comments_excluded_edited": fields.issue_comments.excluded_edited,
        "base_sha": fields.base_sha,
        "head_sha": fields.head_sha,
        "worktree": fields.worktree,
        "diff_path": fields.diff_path,
        "diff_lines": fields.diff_lines,
        "change_class": fields.change_class,
        "design_sources": fields.design_sources,
        "validate_stages": fields.validate_stages,
        "epic_open_tasks": fields.epic_open_tasks,
        "engineering_principles": fields.engineering_principles,
        "repo_steering": fields.repo_steering,
    }
    if fields.diff_lines > MAX_READ_LINES:
        request["diff_parts"] = fields.diff_parts
    if fields.batch is not None:
        request["batch_issues"] = fields.batch.issues
        request["batch_commits"] = fields.batch.commits
        request["batch_commits_path"] = fields.batch.commits_path
    if fields.fix is not None:
        request["pr_head_sha"] = fields.fix.pr_head_sha
        request["fix_commits"] = fields.fix.commits
    if check is not None:
        request["fix_base_sha"] = check.fix_base_sha
        request["fix_diff_path"] = check.fix_diff_path
        request["fix_diff_lines"] = check.fix_diff_lines
        if check.fix_diff_lines > MAX_READ_LINES:
            request["fix_diff_parts"] = check.fix_diff_parts
        request["earlier_result_paths"] = check.earlier_result_paths
        request["earlier_finding_ids"] = check.earlier_finding_ids
    return request
