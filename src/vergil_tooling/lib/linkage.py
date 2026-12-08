"""Shared issue-linkage regex patterns.

Shared across the linkage tooling — ``vrg-resolve-tracking-issue`` and the
PR-body construction guard (``find_linkage_keyword``) — so linkage recognition
stays consistent everywhere it is applied.
"""

from __future__ import annotations

import re
from collections import Counter

# ``ALLOWED_LINKAGES`` is the keyword set accepted as a PR *submission-field*
# value (the ``--linkage`` choices for vrg-submit-pr). ``Ref``
# references without closing; ``Closes`` auto-closes the linked task on merge and
# is selected automatically by vrg-submit-pr for managed tasks — a task with an
# ``epic``-labeled parent (epic vergil-project/.github#75). ``Fixes``/``Resolves``
# stay banned so there is exactly one close keyword; the body patterns below
# recognize the close family so the gate and extract_* helpers read either keyword.
ALLOWED_LINKAGES = ("Ref", "Closes")

# Primary linkage in a PR body: ``Ref`` or the close family (canonical
# ``Closes``; ``Close``/``Closed`` accepted as equivalents). The groups are
# named (keyword, repo, number), so the extract_* helpers recognize a task
# linked by either keyword and extract_tracking_refs can tell them apart.
LINKAGE_RE = re.compile(
    r"^\s*[-*]?\s*(?P<keyword>Ref|Close[sd]?):?\s+"
    r"(?P<repo>[a-zA-Z0-9._-]+/[a-zA-Z0-9._-]+)?#(?P<number>[0-9]+)",
    re.MULTILINE | re.IGNORECASE,
)

# Auto-close keywords that remain BANNED in PR bodies (``Fixes``/``Resolves`` and
# variants); ``Closes`` is sanctioned above as the one close keyword. Used only
# by the PR-body gate — commit-message auto-close banning has its own regex in
# ``commit_message.py``.
AUTOCLOSE_RE = re.compile(
    r"^\s*[-*]?\s*(fix(?:e[sd])?|resolve[sd]?):?\s+"
    r"([a-zA-Z0-9._-]+/[a-zA-Z0-9._-]+)?#[0-9]+",
    re.MULTILINE | re.IGNORECASE,
)

# A linkage *value* in the PR submission fields: a bare keyword, optionally
# followed by an issue reference (``#42`` or ``org/repo#42``). The reference is
# matched so it can be stripped — the issue number is appended automatically
# when the PR body is rendered, so it must not be carried on the keyword.
LINKAGE_VALUE_RE = re.compile(
    r"^\s*(?P<keyword>[A-Za-z]+)"
    r"(?:\s+(?:[a-zA-Z0-9._-]+/[a-zA-Z0-9._-]+)?#[0-9]+)?\s*$"
)


def normalize_linkage(value: str) -> tuple[str, str | None]:
    """Validate and normalize a PR issue-linkage value to a bare keyword.

    The linkage stored in the PR submission fields must be a *bare* allowed
    keyword (e.g. ``Ref``); the issue number is appended automatically when the
    PR body is built. Passing the keyword *with* the issue number
    (``Ref #1761``) is a common and unambiguous mistake, so strip the number and
    return a warning rather than hard-failing.

    Returns a ``(canonical, warning)`` pair:

    - ``canonical`` is the bare allowed keyword to use downstream.
    - ``warning`` is a human-readable note when a stray issue number was
      stripped, or ``None`` when *value* was already a clean bare keyword.

    Raises ``ValueError`` with a user-ready message when *value* is not a
    recognized linkage keyword (the message states the contract and echoes the
    offending value so the caller can surface it verbatim).
    """
    match = LINKAGE_VALUE_RE.match(value)
    keyword: str | None = match.group("keyword") if match else None
    if keyword not in ALLOWED_LINKAGES:
        allowed = ", ".join(ALLOWED_LINKAGES)
        raise ValueError(
            f"linkage must be a bare keyword (one of: {allowed}) — the issue "
            f"number is added automatically; got {value!r}. "
            f"Pass just {ALLOWED_LINKAGES[0]!r}."
        )
    if value.strip() == keyword:
        return keyword, None
    warning = (
        f"linkage {value!r} includes an issue number; using bare {keyword!r} "
        "(the issue number is appended automatically)."
    )
    checked: tuple[str, str | None] = keyword, warning
    return checked


# Any issue-linkage keyword (Ref, or the close/fix/resolve family) followed by an
# issue reference, matched mid-line (not anchored) so a smuggled "... this also
# Closes #999" is caught. A bare "#200" does NOT match, so a lightweight
# cross-reference in free text is still allowed. This is the guard for the
# free-text PR fields (--notes/--summary): broader than LINKAGE_RE (anchored,
# Ref/Close only) and commit_message.AUTOCLOSE_RE (close family only).
_FREETEXT_LINKAGE_RE = re.compile(
    r"\b(?:ref|close[sd]?|fix(?:e[sd])?|resolve[sd]?):?\s+"
    r"(?:[a-zA-Z0-9._-]+/[a-zA-Z0-9._-]+)?#[0-9]+",
    re.IGNORECASE,
)


def find_linkage_keyword(text: str) -> str | None:
    """Return the first issue-linkage keyword+ref in *text*, or None.

    Matches Ref / Close[sd] / Fix(es|ed) / Resolve[sd] followed by an issue
    reference (#N or owner/repo#N), anywhere in the line. A bare "#200" does not
    match. The returned substring (e.g. "Ref #157") names the offending text in
    the guard's error message.
    """
    match = _FREETEXT_LINKAGE_RE.search(text)
    return match.group(0) if match else None


def freetext_linkage_error(found: str, primary_issue: str) -> str:
    """User-ready error for a linkage keyword smuggled into --notes/--summary.

    Rejects rather than strips: a keyword the agent typed is a signal that a real
    relationship exists, so the message redirects that reasoning to a lossless
    home — a comment on the primary issue — instead of discarding it.

    *primary_issue* is ``N``, ``#N`` or ``owner/repo#N``. The printed command
    names the issue by number, with ``--repo`` for a cross-repo ref, so it
    carries no ``#`` for the shell to read as a comment or a glob (#3966).
    """
    repo_part, _, number = primary_issue.rpartition("#")
    target = f"{number} --repo {repo_part}" if repo_part else number
    return (
        f"notes/summary must not contain an issue-linkage keyword (found {found!r}). "
        "A PR links exactly one task, and that link is added for you automatically. "
        "If this change genuinely relates to another issue, record it — and why — "
        "as a comment on the primary issue: "
        f'vrg-gh issue comment {target} --body "Related to #N — <the reason>". '
        "Don't encode it as a bare linkage in notes, where the reasoning is lost."
    )


# Merge-commit subject patterns for recovering the PR a commit closed, when the
# GitHub ``/commits/{sha}/pulls`` API is unavailable. ``Merge pull request #N
# from ...`` is the merge-commit subject; ``... (#N)`` is the squash-merge
# subject. Shared by ``vrg-resolve-tracking-issue`` and the CI-evidence harvest
# layer so merge→PR recovery is recognized identically in both.
_MERGE_PR_RE = re.compile(r"^Merge pull request #(\d+) from ")
_SQUASH_PR_RE = re.compile(r"\(#(\d+)\)\s*$")


def extract_merge_pr(subject: str) -> int | None:
    """Return the PR number a merge/squash commit *subject* closed, or None.

    Recognizes the merge-commit subject (``Merge pull request #N from ...``)
    and the squash-merge subject (``... (#N)``). The fallback used when the
    ``/commits/{sha}/pulls`` API returns no PR.
    """
    m = _MERGE_PR_RE.match(subject)
    if m:
        return int(m.group(1))
    m = _SQUASH_PR_RE.search(subject)
    if m:
        return int(m.group(1))
    return None


def extract_tracking_issue(text: str) -> int | None:
    """Return the tracking issue number from a ``Ref #N`` / ``Closes #N`` match.

    Recognizes a task linked by either sanctioned keyword. Raises ``ValueError``
    if multiple linkage lines are found.
    """
    matches = list(LINKAGE_RE.finditer(text))
    if not matches:
        return None
    if len(matches) > 1:
        msg = f"multiple tracking issue references found ({len(matches)})"
        raise ValueError(msg)
    return int(matches[0]["number"])


def extract_tracking_ref(text: str) -> str | None:
    """Return the single linkage as ``"#N"`` or ``"owner/repo#N"`` (cross-repo).

    Like :func:`extract_tracking_issue` but preserves the optional ``owner/repo``
    so callers can identify a cross-repo linkage (e.g. a mistaken link to an epic
    in ``.github``). Matches ``Ref`` or ``Closes``. Raises ``ValueError`` if
    multiple linkage lines are found.
    """
    refs = extract_tracking_refs(text)
    if not refs:
        return None
    if len(refs) > 1:
        msg = f"multiple tracking issue references found ({len(refs)})"
        raise ValueError(msg)
    return refs[0][1]


def extract_tracking_refs(text: str) -> list[tuple[str, str]]:
    """Return every linkage in *text* as ``(keyword, ref)``, in body order.

    ``keyword`` is ``"Ref"`` or ``"Closes"`` (the close family, ``Close`` and
    ``Closed`` included, any case, reads as ``"Closes"``); ``ref`` is ``"#N"``
    or ``"owner/repo#N"``. A batch PR body carries one ``Closes`` line per
    issue, so a caller that must see every issue reads this instead of
    :func:`extract_tracking_ref`, which keeps its single-linkage contract.
    """
    refs: list[tuple[str, str]] = []
    for match in LINKAGE_RE.finditer(text):
        keyword = "Ref" if match["keyword"].lower() == "ref" else "Closes"
        repo_part = match["repo"]
        number = match["number"]
        refs.append((keyword, f"{repo_part}#{number}" if repo_part else f"#{number}"))
    return refs


def closing_lines(body: str) -> Counter[str]:
    """The multiset of a PR body's Ref lines and closing-keyword references.

    Each line is ``"<Keyword> <ref>"``, with the keyword as the linkage parser
    names it (``Ref``, or ``Closes`` for the close family) and ``Fixes`` or
    ``Resolves`` for the autoclose family (:data:`AUTOCLOSE_RE`). Lines
    count whether plain or in ``- <label>:`` form, and a keyword mid-line is
    prose, so it does not count.
    """
    lines = [f"{keyword} {ref}" for keyword, ref in extract_tracking_refs(body)]
    for match in AUTOCLOSE_RE.finditer(body):
        keyword = "Fixes" if match[1].lower().startswith("fix") else "Resolves"
        number = match[0].rsplit("#", 1)[1]
        ref = f"{match[2]}#{number}" if match[2] else f"#{number}"
        lines.append(f"{keyword} {ref}")
    return Counter(lines)
