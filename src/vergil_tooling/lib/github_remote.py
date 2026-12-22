"""The parser of GitHub remote URLs: which URLs are on github.com, and which repo they name.

:mod:`vergil_tooling.lib.github` and :mod:`vergil_tooling.lib.forge_access` both
need this parser, and :mod:`vergil_tooling.lib.github` imports
:mod:`vergil_tooling.lib.forge_access`. The parser lives here, in a module that
imports nothing from vergil-tooling, so each of them can use it without
importing the other (#5979).

This module is an import-graph leaf: it uses only the standard library.
"""

from __future__ import annotations

import re

# The github.com part of a remote URL, in the forms git accepts: a URL
# (``https``, ``http``, ``ssh``, ``git``, ``git+ssh`` or ``ssh+git``, with an
# optional user and port) or scp-style ``[user@]github.com:``. The user part
# excludes ``@``, ``/``, ``?``, ``#``, ``\`` and whitespace, so the host matched
# is the host a URL parser sees (``https://evil.example#@github.com/o/r`` is on
# evil.example, not github.com).
_GITHUB_URL_HOST = r"(?:https?|ssh|git|git\+ssh|ssh\+git)://(?:[^@/?#\\\s]+@)?github\.com(?::\d+)?"
_GITHUB_SCP_HOST = r"(?:[^@/:?#\\\s]+@)?github\.com:"
# A remote URL on github.com, whatever its path.
_GITHUB_HOST_RE = re.compile(rf"^(?:{_GITHUB_URL_HOST}(?:/|$)|{_GITHUB_SCP_HOST})", re.IGNORECASE)
# A remote URL naming one repo on github.com: the path is exactly
# ``<owner>/<repo>``, with an optional ``.git`` and trailing slash (and, in the
# scp form, an optional leading slash, which GitHub serves too).
_GITHUB_REMOTE_RE = re.compile(
    rf"^(?:{_GITHUB_URL_HOST}/|{_GITHUB_SCP_HOST}/?)"
    r"(?P<owner>[A-Za-z0-9_.-]+)/(?P<repo>[A-Za-z0-9_.-]+?)(?:\.git)?/?$",
    re.IGNORECASE,
)


def github_remote_repo(url: str) -> str | None:
    """``owner/repo`` of a github.com remote *url*, or ``None`` if it names none.

    The one parser of GitHub remote URLs, shared with :func:`is_github_url`
    (which reads the same host grammar) and used by ``github.detect_org`` and
    ``vrg-promote``, so they agree on which URLs are on github.com. It never
    echoes *url*, which can carry credentials; a caller refusing a ``None``
    must not echo it either.
    """
    m = _GITHUB_REMOTE_RE.match(url.strip())
    if m is None:
        return None
    return f"{m.group('owner')}/{m.group('repo')}"


def is_github_url(url: str) -> bool:
    """True when the remote *url* points at github.com, whatever its path.

    Broader than :func:`github_remote_repo` on purpose: a remote on github.com
    whose path names no ``owner/repo`` still counts, so ``github.has_github_remote``
    fails closed on it rather than hand it to ambient auth (#3217). The host
    grammar is the same, so the two never disagree on the host.
    """
    return bool(_GITHUB_HOST_RE.match(url.strip()))
