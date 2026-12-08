"""Canonical work-unit identifier: branch name ⇄ worktree directory name.

One unit of work threads a single identifier across the tooling —
``feature/<N>-<slug>`` as the git branch and ``issue-<N>-<slug>`` as the
canonical ``.worktrees/`` directory. This module is the single source of
truth for parsing and validating that identifier, so the format cannot
drift between the commit-time guard (``vrg-commit``) and the
creation-time guard (``vrg-git worktree add``/``checkout -b``). Issue #2550.

An "issue branch" is one whose prefix commits it to carrying a repo issue
number: ``feature/``, ``bugfix/``, ``hotfix/``, ``chore/``. Integration and
release branches (``develop``, ``main``, ``release/*``, ``promotion/*``) are
deliberately *not* issue branches — they carry no issue number and are left
untouched by every helper here.

A scratch branch, ``scratch/<owner>/<repo>/<N>-<slug>``, is a separate form for
local, never-pushed scratch commits of a validation procedure run in a repo
other than the task's own. It names the task's full ref (owner, repo and issue
number) but is *not* an issue branch: no issue is looked up for it, and the
issue-branch helpers above ignore it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Branch prefixes that must carry a repo issue number. Kept as a tuple so the
# two regexes below and the human-facing message all read from one list.
ISSUE_BRANCH_TYPES: tuple[str, ...] = ("feature", "bugfix", "hotfix", "chore")

_TYPES_ALT = "|".join(ISSUE_BRANCH_TYPES)

# A branch *commits to* the issue-number rule as soon as it uses an issue-branch
# prefix; whether it satisfies the rule is a separate check (_ISSUE_FORMAT_RE).
_ISSUE_REQUIRED_RE = re.compile(rf"^({_TYPES_ALT})/")

# The full canonical form: <type>/<N>-<slug>, where <N> is one or more digits and
# <slug> starts with a lowercase alphanumeric then lowercase alphanumerics, dots
# or hyphens. The capture groups back parse_issue_branch.
_ISSUE_FORMAT_RE = re.compile(rf"^({_TYPES_ALT})/([0-9]+)-([a-z0-9][a-z0-9.-]*)$")

# The canonical worktree-directory prefix. The directory is type-agnostic —
# always ``issue-<N>-<slug>`` regardless of the branch's <type> — matching the
# convention in lib/worktrees.py (_branch_from_worktree_name, match_worktrees).
WORKTREE_DIR_PREFIX = "issue-"

# Shown wherever a branch fails the format check, so the two guards give an
# identical, actionable message.
FORMAT_HINT = "Expected format: {type}/{issue}-{description}  (example: feature/42-add-caching)"

# The scratch-branch prefix and its full form, which names the task's own repo.
# The owner and repo follow GitHub's owner/repo rules; the issue number and slug
# follow the issue-branch rules above.
#
# A repo name may start with "." (a dot-prefixed repo such as ``.github``), but
# git forbids a ref component that starts with ".", so that leading dot is
# written as ``%2E`` in the branch. The encoded form is accepted only as a
# leading upper-case ``%2E`` followed by the normal repo characters; a raw
# leading dot stays malformed. parse_scratch_branch decodes it back.
SCRATCH_PREFIX = "scratch/"
_SCRATCH_ENCODED_DOT = "%2E"
_SCRATCH_REPO_PATTERN = rf"(?:{_SCRATCH_ENCODED_DOT}[A-Za-z0-9._-]+|[A-Za-z0-9][A-Za-z0-9._-]*)"
_SCRATCH_FORMAT_RE = re.compile(
    rf"^scratch/([A-Za-z0-9][A-Za-z0-9-]*)/({_SCRATCH_REPO_PATTERN})/"
    r"([0-9]+)-([a-z0-9][a-z0-9.-]*)$"
)


def _is_ref_safe_component(component: str) -> bool:
    """True when *component* cannot make a git ref invalid on its own.

    Git refuses a ref component containing ``..``, ending in ``.lock`` or
    ending in ``.``. The scratch regex admits these in the repo and slug, so
    each component is checked explicitly after the match.
    """
    return ".." not in component and not component.endswith((".lock", "."))


SCRATCH_FORMAT_HINT = (
    "Expected format: scratch/{owner}/{repo}/{issue}-{description}  "
    "(example: scratch/vergil-project/vergil-tooling/5582-design-guard-scratch; "
    "a repo name starting with '.' writes its leading dot as %2E, "
    "example: scratch/vergil-project/%2Egithub/1919-design-guard)"
)


@dataclass(frozen=True)
class ParsedBranch:
    """The three components of a canonical issue branch."""

    type: str
    number: str
    slug: str


@dataclass(frozen=True)
class ScratchBranch:
    """The four components of a well-formed scratch branch.

    ``repo`` is the decoded repo name: a branch's ``%2E`` leading dot reads
    back as ``.``, so ``.github`` round-trips.
    """

    owner: str
    repo: str
    number: str
    slug: str


def requires_issue_number(branch: str) -> bool:
    """True when *branch*'s prefix commits it to carrying a repo issue number.

    Only the issue-branch prefixes (``feature/`` etc.) qualify; ``develop``,
    ``main``, ``release/*`` and the like return False and are never subject to
    the format rule.
    """
    return bool(_ISSUE_REQUIRED_RE.match(branch))


def is_valid_issue_branch(branch: str) -> bool:
    """True when *branch* is a fully-formed ``<type>/<N>-<slug>`` issue branch."""
    return bool(_ISSUE_FORMAT_RE.match(branch))


def parse_issue_branch(branch: str) -> ParsedBranch | None:
    """Split *branch* into ``ParsedBranch(type, number, slug)``, or None.

    Returns None for anything that is not a fully-formed issue branch — a
    non-issue prefix, or an issue prefix missing the ``<N>-<slug>`` body — so a
    caller can distinguish "not our concern" from a positive parse.
    """
    match = _ISSUE_FORMAT_RE.match(branch)
    if match is None:
        return None
    return ParsedBranch(type=match.group(1), number=match.group(2), slug=match.group(3))


def is_scratch_branch(branch: str) -> bool:
    """True when *branch* is committed to the scratch form (``scratch/`` prefix).

    Tests the prefix only: a malformed ``scratch/`` branch is still a scratch
    branch, and the commit and creation guards refuse it.
    """
    return branch.startswith(SCRATCH_PREFIX)


def parse_scratch_branch(branch: str) -> ScratchBranch | None:
    """Split *branch* into ``ScratchBranch(owner, repo, number, slug)``, or None.

    Returns None for a non-scratch branch and for a ``scratch/`` branch that does
    not match ``scratch/<owner>/<repo>/<N>-<slug>``. No issue lookup is made: the
    number is parsed, never checked against the repo.
    """
    match = _SCRATCH_FORMAT_RE.match(branch)
    if match is None:
        return None
    owner, encoded_repo, number, slug = match.group(1, 2, 3, 4)
    repo = encoded_repo
    if repo.startswith(_SCRATCH_ENCODED_DOT):
        # The encoded leading dot decodes back to the repo's real name.
        repo = "." + repo[len(_SCRATCH_ENCODED_DOT) :]
    # Both the branch's repo text and its decoded name must be ref-safe.
    if not all(_is_ref_safe_component(c) for c in (owner, encoded_repo, repo, slug)):
        return None
    return ScratchBranch(owner=owner, repo=repo, number=number, slug=slug)


def expected_worktree_dirname(branch: str) -> str | None:
    """Return the canonical ``issue-<N>-<slug>`` directory name for *branch*.

    Derived from the same ``<N>`` and ``<slug>`` as the branch so the two stay
    in lockstep (issue #2550). Returns None when *branch* is not a fully-formed
    issue branch, since there is no canonical directory to derive.
    """
    parsed = parse_issue_branch(branch)
    if parsed is None:
        return None
    return f"{WORKTREE_DIR_PREFIX}{parsed.number}-{parsed.slug}"
