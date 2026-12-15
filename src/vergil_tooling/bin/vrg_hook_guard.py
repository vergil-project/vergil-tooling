"""Claude Code PreToolUse hook guard for Vergil-managed repos.

Blocks raw ``git`` and ``gh`` commands, directing agents to use
``vrg-git`` and ``vrg-gh`` wrappers instead.  Reads Claude Code
hook JSON from stdin and outputs a deny decision on stdout when
a raw invocation is detected.

Matching starts from the canonical quote-strip + command-position rule
shared with the vergil-claude-plugin hook scripts (spec:
vergil-claude-plugin
``docs/specs/2026-06-05-450-command-matcher-quoting-design.md``):
quoted spans are replaced with ``""``, then tool names match only
at command position in the stripped text. It also scans the command's
shell words, so ``git``/``gh`` is found past a variable assignment, a
wrapper (``env``, ``command``, ``sudo``...), a path (``/usr/bin/git``),
a ``$(...)`` or backtick substitution, and a nested ``bash -c`` or ``eval``.

For agent identities it also refuses the obvious raw ``vrg-gh`` reads of
issue and PR content (epic vergil-project/.github#1467, spec §6.4), naming
``vrg-issue-read``, the trusted read command, as the replacement:

- ``--comments`` on any ``issue`` or ``pr`` command;
- ``--json`` selecting ``body``, ``comments``, ``reviews``,
  ``latestReviews`` or ``closingIssuesReferences`` on an ``issue``, ``pr``
  or ``search issues|prs`` command;
- an ``issue view`` or ``pr view`` with no ``--json``, whose default output
  prints the body;
- an ``api`` path with a ``comments`` or ``reviews`` segment;
- an ``issue list``, ``pr list``, ``search issues`` or ``search prs`` whose
  query matches text (a free-text term or an ``in:`` qualifier, in a list's
  ``--search`` or a search's query, or a search's ``--match``), so that
  content picks the results.

Lists and searches follow one rule: one made only of qualifiers (labels,
states, dates, authors, ``reason:``, ``is:``) that requests no content field
is a metadata read and stays allowed, as do metadata reads such as
``issue view --json labels,parent,state`` and run and release listings.

It is a blocklist against accidents, not a security boundary: forms it cannot
see (a GraphQL query, a command built at runtime, a script or interpreter
that runs ``git`` itself) are outside it. It finds ``vrg-gh`` by the same command-position
rule, on the command's shell words, so quoted text never counts as a command,
and it reads the arguments unquoted, so a quoted ``--json`` value still counts.
Human mode is unchanged: the check applies only when an agent identity signal
is present (:func:`identity_mode.any_agent_signal`, which a
``VRG_IDENTITY_MODE=human`` value cannot override).

A forge clone (epic vergil-project/.github#2172) is a repo whose ``origin``
URL starts with the local forge's origin, the one
``~/.config/vergil/services-forge-origin`` records. ``origin`` is read with
``git config`` from the repo root (the parent of the ``vergil.toml`` found),
so a worktree reads its own; a ``github`` or other remote never counts. In a
forge clone the guard refuses ``gh``, and ``vrg-gh`` at command position
(including inside ``bash -c``), naming ``vrg-forge-issue`` and
``vrg-forge-pr`` as the replacements. Raw ``git`` is refused as before and
``vrg-forge-*`` is allowed. A GitHub origin, or no forge origin file (which
reads nothing and means no forge), behaves exactly as before. A malformed
forge origin file, or an origin ``git`` cannot read, fails closed, but only
when a ``gh`` or ``vrg-gh`` invocation is found.

Gated on managed-repo detection: no-op in repos without
``vergil.toml``.

Fails closed: inside a managed repo, input the guard cannot check
(unreadable or empty stdin, invalid JSON, a non-object payload, or a
missing ``tool_input.command`` string) is refused with Claude Code's
blocking exit code 2 and a stderr message naming the problem, rather
than let through unchecked.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, NamedTuple, cast

from vergil_tooling.lib import identity_mode
from vergil_tooling.lib.cli import cli_main
from vergil_tooling.lib.forge_access import read_forge_origin, services_forge_origin_path

# Canonical command-position anchor (spec section 2.2): the tool name
# matches only at line start or after a command separator, applied per
# line of the quote-stripped text.
_RAW_GIT_RE = re.compile(r"(?:^|[;&|({]\s*)git(?:\s|$)", re.MULTILINE)

_RAW_GH_RE = re.compile(r"(?:^|[;&|({]\s*)gh(?:\s|$)", re.MULTILINE)

# Canonical quote-stripping alternation (spec section 2.1): an
# escape-aware double-quoted span or a single-quoted span, combined as
# one alternation so leftmost-match-wins mirrors shell scanning.
_QUOTED_STR_RE = re.compile(r"\"(?:\\.|[^\"\\])*\"|'[^']*'")

# Raw tools the guard refuses, found by the shell-word scan below as well as
# by the canonical anchor, so a prefix (an assignment, ``env``, ``command``,
# ``sudo``), a path (``/usr/bin/git``), a command or backtick substitution
# and a nested shell (``bash -c``, ``eval``) no longer hide one.
_RAW_TOOLS = frozenset({"git", "gh"})

_SHELLS = frozenset({"bash", "sh", "zsh", "dash", "ksh"})

# A shell variable assignment that prefixes a command (``FOO=1 git ...``).
_ASSIGNMENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\+?=")

# Words that precede a command without being it.
_KEYWORDS = frozenset(
    {"!", "{", "}", "if", "then", "else", "elif", "do", "while", "until", "time", "coproc"},
)

# Wrappers whose own flags are skipped, and whose next word is the command.
_SIMPLE_WRAPPERS = frozenset({"command", "exec", "builtin", "nohup", "setsid"})

# Wrappers whose options can take a value (``sudo -u root git``): any later
# word may be the command, so each is checked as one.
_SCANNING_WRAPPERS = frozenset(
    {
        "env",
        "sudo",
        "doas",
        "timeout",
        "nice",
        "ionice",
        "stdbuf",
        "xargs",
        "chroot",
        "watch",
        "unbuffer",
        "caffeinate",
    },
)

# Nesting deeper than this is refused as a raw invocation: no real command
# needs it, and the scan stays bounded.
_MAX_NESTING = 8

_GIT_DENY_REASON = (
    "Raw git is blocked in Vergil-managed repos. "
    "Use vrg-git instead. All git operations must go "
    "through the vrg-git wrapper. Raw git is refused for a Vergil-managed "
    "target and allowed for a target outside every Vergil-managed tree "
    "(`git -C <path> ...`, or a single leading `cd <path> &&`)."
)

_GH_DENY_REASON = (
    "Raw gh is blocked in Vergil-managed repos. "
    "Use vrg-gh instead. All GitHub CLI operations must "
    "go through the vrg-gh wrapper."
)

_FORGE_DENY_REASON = (
    "Raw gh and vrg-gh are blocked in this repo: its origin is the local forge, "
    "which the GitHub tools do not reach. Use vrg-forge-issue for issues and "
    "vrg-forge-pr for pull requests instead."
)

# ``git config --get`` exits 1 when the key is not set, and any other non-zero
# exit is a failure to read it.
_GIT_KEY_UNSET = 1

_CONTENT_READ_REMEDY = (
    "Agents read issue and PR content only through vrg-issue-read, which "
    "keeps only trusted content: `vrg-issue-read OWNER/REPO#N [--pr] [--json]` "
    "for one issue or PR, or `vrg-issue-read (--repo OWNER/REPO | --owner ORG) "
    "[--search QUERY] [--pr] [--state STATE] [--json]` for a list or search. "
    "Metadata reads (`--json` with fields such as labels, parent or state, "
    "and lists and searches by qualifiers only) stay available through vrg-gh."
)

# The ``--json`` fields that carry issue or PR content, or links read from it.
_CONTENT_FIELDS = frozenset(
    {"body", "comments", "reviews", "latestReviews", "closingIssuesReferences"},
)

# Commands that change the shell's directory.
_DIR_CHANGES = frozenset({"cd", "pushd", "popd"})

# Characters that end a simple command: the canonical anchor's ``;&|(``,
# plus ``)`` and a newline.
_SEPARATORS = frozenset(";&|()\n`")

# ``gh search issues|prs`` flags that take no value; every other flag is
# taken to consume the next word. A boolean flag missing here can only hide a
# query term (a false negative), never refuse a read.
_SEARCH_BOOL_FLAGS = frozenset(
    {
        "--archived",
        "--draft",
        "--help",
        "--include-prs",
        "--locked",
        "--merged",
        "--no-assignee",
        "--no-label",
        "--no-milestone",
        "--no-project",
        "--web",
        "-h",
        "-w",
    },
)

# ``gh api`` flags that take no value.
_API_BOOL_FLAGS = frozenset({"--include", "--paginate", "--silent", "--slurp", "--verbose", "-i"})

# A GitHub search qualifier (``label:x``, ``is:open``, ``in:title``).
_QUALIFIER_RE = re.compile(r"^([A-Za-z][A-Za-z_-]*):")
# One GitHub search term: a double-quoted phrase or a run of non-space.
_QUERY_TERM_RE = re.compile(r'"[^"]*"?|\S+')
_QUERY_OPERATORS = frozenset({"AND", "OR", "NOT"})

# A backslash escape inside a double-quoted shell span.
_DQ_ESCAPE_RE = re.compile(r'\\([\\"$`])')


# Claude Code's blocking exit code for a PreToolUse hook: the tool call is
# refused and stderr is fed back to the agent.
_BLOCKING_EXIT = 2


class _MalformedInputError(Exception):
    """The hook input cannot be checked; the message names the problem."""


class _OriginError(Exception):
    """The forge origin cannot be checked; the message names the problem."""


@cli_main
def main() -> int:
    try:
        data = _load_input()
    except _MalformedInputError as exc:
        # Unparseable input names no cwd, so scope falls back to the hook
        # process's own working directory (Claude Code runs hooks there).
        if _find_vergil_toml(Path()) is None:
            return 0
        return _fail_closed(str(exc))

    toml = _find_vergil_toml(_scope_dir(data))
    if toml is None:
        return 0

    if _is_other_tool(data):
        return 0

    try:
        command = _command_of(data)
    except _MalformedInputError as exc:
        return _fail_closed(str(exc))
    if not command:
        return 0

    stripped = _QUOTED_STR_RE.sub('""', command)
    hits = _raw_hits(command)

    git_found = _RAW_GIT_RE.search(stripped) or any(hit.tool == "git" for hit in hits)
    if git_found and _git_targets_vergil(command, stripped, hits, _scope_dir(data)):
        _deny(_GIT_DENY_REASON)
        return 0

    gh_found = bool(_RAW_GH_RE.search(stripped)) or any(hit.tool == "gh" for hit in hits)
    if gh_found or _vrg_gh_invoked(command):
        try:
            forge = _forge_repo(toml.parent)
        except _OriginError as exc:
            return _fail_closed(str(exc))
        if forge:
            _deny(_FORGE_DENY_REASON)
            return 0
    if gh_found:
        _deny(_GH_DENY_REASON)
        return 0

    form = _content_read(command)
    if form is not None:
        try:
            agent = identity_mode.any_agent_signal()
        except (OSError, UnicodeDecodeError) as exc:
            _deny(
                f"vrg-hook-guard cannot read the identity signals ({exc}), so it "
                f"refuses this raw content read: {form}. {_CONTENT_READ_REMEDY}"
            )
            return 0
        if agent:
            _deny(f"{form} reads raw issue or PR content. {_CONTENT_READ_REMEDY}")
    return 0


def _vrg_gh_invoked(command: str) -> bool:
    """True when *command* runs ``vrg-gh`` at command position, or in a nested ``bash -c``."""
    for simple in _simple_commands(command):
        words = simple[_command_start(simple) :]
        if words and words[0] == "vrg-gh":
            return True
        if (
            len(words) > 2  # noqa: PLR2004
            and words[0] in ("bash", "sh")
            and words[1] == "-c"
            and _vrg_gh_invoked(words[2])
        ):
            return True
    return False


def _forge_repo(repo_root: Path) -> bool:
    """True when the ``origin`` of *repo_root* is the local forge.

    A missing forge origin file means no forge is configured, so nothing is
    read and the answer is False. A malformed file, or an origin that git cannot
    read, raises :class:`_OriginError`. Only ``origin`` counts.
    """
    origin_file = services_forge_origin_path()
    if not os.path.lexists(origin_file):
        return False
    captured = io.StringIO()
    try:
        with contextlib.redirect_stderr(captured):
            forge = read_forge_origin(origin_file)
    except SystemExit as exc:
        detail = captured.getvalue().strip().removeprefix("ERROR: ")
        msg = f"the forge origin file could not be used ({detail})"
        raise _OriginError(msg) from exc
    url = _origin_url(repo_root)
    return url is not None and url.startswith(forge)


def _origin_url(repo_root: Path) -> str | None:
    """The URL of *repo_root*'s ``origin`` remote, or ``None`` when it has none."""
    git = shutil.which("git")
    if git is None:
        msg = f"git could not run to read the origin of {repo_root} (git is not on PATH)"
        raise _OriginError(msg)
    try:
        proc = subprocess.run(  # noqa: S603 - fixed argv, the origin key only
            [git, "-C", str(repo_root), "config", "--get", "remote.origin.url"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        msg = f"git could not run to read the origin of {repo_root} ({exc})"
        raise _OriginError(msg) from exc
    if proc.returncode == _GIT_KEY_UNSET:
        return None
    if proc.returncode != 0:
        msg = f"git could not read the origin of {repo_root} ({proc.stderr.strip()})"
        raise _OriginError(msg)
    return proc.stdout.strip()


def _content_read(command: str) -> str | None:
    """Describe the first raw ``vrg-gh`` content read in *command*, or ``None``."""
    for simple in _simple_commands(command):
        words = simple[_command_start(simple) :]
        if not words:
            continue
        if words[0] in ("bash", "sh") and len(words) > 2 and words[1] == "-c":  # noqa: PLR2004
            form = _content_read(words[2])
        elif words[0] == "vrg-gh":
            form = _vrg_gh_content_read(words[1:])
        else:
            form = None
        if form is not None:
            return form
    return None


class _Hit(NamedTuple):
    """One raw ``git`` or ``gh`` invocation found in a command."""

    tool: str
    #: The separator run before the command (see :func:`_lexed_commands`).
    lead: str
    #: The invocation's words, from the tool name on.
    words: list[str]
    #: True only for the plain form ``git ...`` at the start of its command,
    #: with no prefix, path, wrapper or nesting.
    plain: bool


def _raw_hits(command: str, depth: int = 0) -> list[_Hit]:
    """Every raw ``git``/``gh`` invocation in *command*, however it is spelled.

    Found on the command's shell words, past assignments, keywords and
    wrappers, by the tool's basename (so ``/usr/bin/git`` counts), and inside
    a nested shell (``bash -c``, ``eval``) and a ``$(...)`` or backtick
    substitution, at any depth up to :data:`_MAX_NESTING`. Deeper than that
    the guard fails closed and reports an invocation.
    """
    if depth > _MAX_NESTING:
        return [_Hit("git", "", ["git"], plain=False)]
    hits: list[_Hit] = []
    for lead, words in _lexed_commands(command):
        hits.extend(_command_hits(lead, words, depth))
    for inner in _substitutions(command):
        hits.extend(_raw_hits(inner, depth + 1))
    return hits


def _nested_hits(command: str, depth: int) -> list[_Hit]:
    """The hits inside a nested command string, none of them plain."""
    return [hit._replace(plain=False) for hit in _raw_hits(command, depth + 1)]


def _command_hits(lead: str, words: list[str], depth: int) -> list[_Hit]:
    """The raw ``git``/``gh`` invocations of one simple command's *words*."""
    start = _command_start(words)
    if start >= len(words):
        return []
    name = words[start]
    base = name.rsplit("/", 1)[-1]
    rest = words[start + 1 :]
    if base in _RAW_TOOLS:
        return [_Hit(base, lead, words[start:], plain=start == 0 and name == base)]
    if base in _SCANNING_WRAPPERS:
        return [
            hit._replace(plain=False)
            for j in range(len(rest))
            for hit in _command_hits(lead, rest[j:], depth)
        ]
    if base in _SHELLS:
        arg = _shell_command_arg(rest)
        return _nested_hits(arg, depth) if arg is not None else []
    if base == "eval":
        return _nested_hits(" ".join(rest), depth)
    return []


def _command_start(words: list[str]) -> int:
    """The index of the command word of *words*, past what only prefixes it.

    Skips keywords (``!``, ``{``, ``then``, ``time``...), variable assignments
    and the flags of ``command``, ``exec``, ``builtin`` and ``nohup``. A
    ``command -v``/``-V`` only looks a name up, so it names no command and
    ``len(words)`` is returned.
    """
    i = 0
    while i < len(words):
        word = words[i]
        wrapper = word.rsplit("/", 1)[-1]
        if word in _KEYWORDS or _ASSIGNMENT_RE.match(word):
            i += 1
        elif wrapper in _SIMPLE_WRAPPERS:
            i += 1
            while i < len(words) and words[i].startswith("-"):
                if wrapper == "command" and ("v" in words[i] or "V" in words[i]):
                    return len(words)
                i += 1
        else:
            break
    return i


def _shell_command_arg(args: list[str]) -> str | None:
    """The command string of ``<shell> [-flags] -c <string>``, or ``None``."""
    for i, arg in enumerate(args):
        if not arg.startswith("-") or arg.startswith("--"):
            return None
        if "c" in arg[1:]:
            return args[i + 1] if i + 1 < len(args) else None
    return None


def _keep_double_quoted(match: re.Match[str]) -> str:
    """Keep a double-quoted span (it expands substitutions); empty a single-quoted one."""
    span = match.group(0)
    return span if span[0] == '"' else "''"


def _substitutions(command: str) -> list[str]:
    """The text of each ``$(...)`` and backtick substitution in *command*.

    Single-quoted spans are skipped, since the shell does not expand them.
    Nested substitutions are found when the caller scans each result in turn.
    An unterminated one runs to the end of the text.
    """
    text = _QUOTED_STR_RE.sub(_keep_double_quoted, command)
    found: list[str] = []
    i = 0
    while i < len(text):
        if text.startswith("$(", i):
            depth = 1
            j = i + 2
            while j < len(text) and depth:
                depth += (text[j] == "(") - (text[j] == ")")
                j += 1
            found.append(text[i + 2 : j - 1 if depth == 0 else j])
            i = j
        elif text[i] == "`":
            end = text.find("`", i + 1)
            if end == -1:
                found.append(text[i + 1 :])
                break
            found.append(text[i + 1 : end])
            i = end + 1
        else:
            i += 1
    return found


def _simple_commands(text: str) -> list[list[str]]:
    """Split *text* into simple commands, each a list of unquoted shell words."""
    return [words for _, words in _lexed_commands(text)]


def _lexed_commands(text: str) -> list[tuple[str, list[str]]]:
    """Split *text* into ``(lead, words)`` simple commands.

    *lead* is the run of separator characters just before the command (empty
    for the first), so ``&&`` is told from ``;``, ``||`` and ``|``.

    A small shell lexer. Single quotes, double quotes (backslash-escaped),
    backslash escapes and line continuations are honoured, and ``;``, ``&``,
    ``|``, ``(``, ``)`` and a newline outside quotes end a command. An
    unbalanced quote is an ordinary character, as the canonical quote-strip
    leaves it unstripped. A backtick also ends a command.
    """
    commands: list[tuple[str, list[str]]] = []
    words: list[str] = []
    word: list[str] = []
    lead = ""
    in_word = False
    i = 0
    while i < len(text):
        ch = text[i]
        span = _quoted_span(text, i)
        if span is not None:
            content, i = span
            word.append(content)
            in_word = True
            continue
        if ch == "\\" and i + 1 < len(text):
            if text[i + 1] != "\n":
                word.append(text[i + 1])
                in_word = True
            i += 2
            continue
        if ch in _SEPARATORS or ch in " \t\r":
            if in_word:
                words.append("".join(word))
                word.clear()
                in_word = False
            if ch in _SEPARATORS:
                if words:
                    commands.append((lead, words))
                    words = []
                    lead = ""
                lead += ch
        else:
            word.append(ch)
            in_word = True
        i += 1
    if in_word:
        words.append("".join(word))
    if words:
        commands.append((lead, words))
    return commands


def _quoted_span(text: str, i: int) -> tuple[str, int] | None:
    """The unquoted content of a balanced quoted span at *i*, and its end."""
    if text[i] not in "'\"":
        return None
    span = _QUOTED_STR_RE.match(text, i)
    if span is None:
        return None
    inner = span.group(0)[1:-1]
    if text[i] == '"':
        inner = _DQ_ESCAPE_RE.sub(r"\1", inner.replace("\\\n", ""))
    return inner, span.end()


def _vrg_gh_content_read(args: list[str]) -> str | None:
    """Describe the raw content read in ``vrg-gh <args>``, or ``None``."""
    if len(args) < 2:  # noqa: PLR2004
        return None
    top, sub, rest = args[0], args[1], args[2:]
    if _has_flag(args, "--help") or "-h" in args:
        return None
    if top == "api":
        return _api_content_read(args[1:])
    if top in ("issue", "pr"):
        return _item_content_read(top, sub, rest)
    if top == "search" and sub in ("issues", "prs"):
        return _search_content_read(sub, rest)
    return None


def _item_content_read(top: str, sub: str, rest: list[str]) -> str | None:
    """Describe the content read in ``vrg-gh issue|pr <sub> <rest>``, or ``None``."""
    if _has_flag(rest, "--comments"):
        return f"`vrg-gh {top} {sub} --comments`"
    field = _content_field(rest)
    if field is not None:
        return f"`vrg-gh {top} {sub} --json {field}`"
    if sub == "view" and not _has_flag(rest, "--json"):
        return f"`vrg-gh {top} view` without `--json` (its default output prints the body)"
    if sub in ("list", "ls"):
        for query in _flag_values(rest, ("--search", "-S")):
            term = _query_text_term(query)
            if term is not None:
                return f"`vrg-gh {top} {sub} --search` with a query matching text ({term})"
    return None


def _search_content_read(sub: str, rest: list[str]) -> str | None:
    """Describe the content read in ``vrg-gh search issues|prs <rest>``, or ``None``."""
    field = _content_field(rest)
    if field is not None:
        return f"`vrg-gh search {sub} --json {field}`"
    if _has_flag(rest, "--match"):
        return f"`vrg-gh search {sub} --match`"
    term = _text_query_term(rest)
    if term is not None:
        return f"`vrg-gh search {sub}` with a query matching text ({term})"
    return None


def _has_flag(args: list[str], flag: str) -> bool:
    return any(a == flag or a.startswith(f"{flag}=") for a in args)


def _flag_values(args: list[str], names: tuple[str, ...]) -> list[str]:
    """Every value *args* give a flag named in *names* (``--f v`` or ``--f=v``)."""
    values: list[str] = []
    for i, arg in enumerate(args):
        if arg in names and i + 1 < len(args):
            values.append(args[i + 1])
            continue
        for name in names:
            if arg.startswith(f"{name}="):
                values.append(arg.removeprefix(f"{name}="))
    return values


def _content_field(args: list[str]) -> str | None:
    """The first content field a ``--json`` in *args* selects, or ``None``."""
    for i, arg in enumerate(args):
        if arg == "--json" and i + 1 < len(args):
            value = args[i + 1]
        elif arg.startswith("--json="):
            value = arg.removeprefix("--json=")
        else:
            continue
        for field in value.split(","):
            if field.strip() in _CONTENT_FIELDS:
                return field.strip()
    return None


def _positionals(args: list[str], bool_flags: frozenset[str]) -> list[str]:
    """The positional words of *args*; a flag not in *bool_flags* takes a value."""
    out: list[str] = []
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--":
            out.extend(args[i + 1 :])
            break
        if arg.startswith("-") and len(arg) > 1:
            i += 1 if ("=" in arg or arg in bool_flags) else 2
            continue
        out.append(arg)
        i += 1
    return out


def _text_query_term(args: list[str]) -> str | None:
    """Name the first query term of a search that matches text, or ``None``."""
    for positional in _positionals(args, _SEARCH_BOOL_FLAGS):
        term = _query_text_term(positional)
        if term is not None:
            return term
    return None


def _query_text_term(query: str) -> str | None:
    """Name the first term of a GitHub search *query* that matches text, or ``None``."""
    for raw in _QUERY_TERM_RE.findall(query):
        term = raw.strip("()").removeprefix("-")
        if not term or term in _QUERY_OPERATORS:
            continue
        qualifier = _QUALIFIER_RE.match(term)
        if qualifier is None:
            return "a free-text term"
        if qualifier.group(1).lower() == "in":
            return "an `in:` qualifier"
    return None


def _api_content_read(args: list[str]) -> str | None:
    """Describe a ``vrg-gh api`` read of comments or reviews, or ``None``."""
    positionals = _positionals(args, _API_BOOL_FLAGS)
    if not positionals:
        return None
    path = positionals[0].split("?", 1)[0]
    segments = [s for s in path.split("/") if s]
    for segment in ("comments", "reviews"):
        if segment in segments:
            return f"`vrg-gh api` on a `{segment}` path"
    return None


def _load_input() -> dict[str, Any]:
    """Read and parse the hook JSON from stdin, or raise naming the problem."""
    try:
        raw = sys.stdin.read()
    except (OSError, UnicodeDecodeError) as exc:
        msg = f"could not read the hook input from stdin ({exc})"
        raise _MalformedInputError(msg) from exc
    if not raw.strip():
        msg = "the hook input on stdin is empty"
        raise _MalformedInputError(msg)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        msg = f"the hook input is not valid JSON ({exc})"
        raise _MalformedInputError(msg) from exc
    if not isinstance(data, dict):
        msg = f"the hook input is not a JSON object (got {type(data).__name__})"
        raise _MalformedInputError(msg)
    return cast("dict[str, Any]", data)


def _scope_dir(data: dict[str, Any]) -> Path:
    """The directory whose ancestry decides whether the guard applies."""
    tool_input = data.get("tool_input")
    if isinstance(tool_input, dict):
        inner = tool_input.get("cwd")
        if isinstance(inner, str) and inner:
            return Path(inner)
    outer = data.get("cwd")
    if isinstance(outer, str) and outer:
        return Path(outer)
    return Path()


def _is_other_tool(data: dict[str, Any]) -> bool:
    """True for a well-formed payload naming a tool other than Bash."""
    tool_name = data.get("tool_name")
    return isinstance(tool_name, str) and tool_name != "Bash"


def _command_of(data: dict[str, Any]) -> str:
    """The Bash command to check, or raise naming the structural problem."""
    tool_input = data.get("tool_input")
    if not isinstance(tool_input, dict):
        msg = "the hook input has no tool_input object"
        raise _MalformedInputError(msg)
    command = tool_input.get("command")
    if not isinstance(command, str):
        msg = "the hook input has no tool_input.command string"
        raise _MalformedInputError(msg)
    return command


def _fail_closed(problem: str) -> int:
    print(
        f"vrg-hook-guard: blocked: {problem}. The guard cannot check this "
        "call for raw git/gh, so it fails closed and refuses it. This is a "
        "hook-protocol problem, not a problem with the command itself.",
        file=sys.stderr,
    )
    return _BLOCKING_EXIT


def _resolved(path: Path, base: Path | None = None) -> Path:
    """*path* with ``~`` expanded, made absolute against *base*, symlinks resolved.

    The one path resolution the guard's scope walk and its git targets share.
    """
    expanded = path.expanduser()
    if base is not None and not expanded.is_absolute():
        expanded = base / expanded
    return expanded.resolve()


def _git_targets_vergil(command: str, stripped: str, hits: list[_Hit], cwd: Path) -> bool:
    """True when any raw ``git`` invocation in *command* acts on a Vergil repo.

    An invocation is decided from its target only in two plain forms:
    ``git -C <path> ...`` and a ``git`` chained with ``&&`` after a single
    leading ``cd <path> &&``. Any other form, a path that is not a directory,
    or an invocation the lexer cannot account for is decided from the
    session's directory, which the caller has already found Vergil-managed,
    so it counts as a Vergil target. This is accident protection, not a
    security boundary: forms the matcher cannot see stay accepted gaps.
    """
    lexed = _lexed_commands(command)
    gits = [(lead, words) for lead, words in lexed if words[0] == "git"]
    found = max(len(_RAW_GIT_RE.findall(stripped)), sum(hit.tool == "git" for hit in hits))
    if len(gits) != found or any(hit.tool == "git" and not hit.plain for hit in hits):
        return True
    cd_target = _leading_cd_target(lexed, cwd)
    for lead, words in gits:
        target = _git_target_dir(lead, words, cwd, cd_target)
        if target is None or _find_vergil_toml(target) is not None:
            return True
    return False


def _leading_cd_target(lexed: list[tuple[str, list[str]]], cwd: Path) -> Path | None:
    """The directory a single leading ``cd <path> &&`` moves to, or ``None``.

    ``None`` too when a later ``cd``, ``pushd`` or ``popd`` could move on again.
    """
    first = lexed[0][1] if lexed else []
    if len(first) != 2 or first[0] != "cd":  # noqa: PLR2004
        return None
    if any(words[0] in _DIR_CHANGES for _, words in lexed[1:]):
        return None
    return _existing_dir(first[1], cwd)


def _git_target_dir(lead: str, words: list[str], cwd: Path, cd_target: Path | None) -> Path | None:
    """The directory the ``git`` invocation *words* acts on, or ``None``.

    ``None`` means the form is not plain and the session's directory decides.
    *lead* is the separator run before the invocation: only the first command
    or one after ``&&`` is plain, so a pipe, ``;``, ``||`` or a subshell is not.
    """
    if lead not in ("", "&&"):
        return None
    if len(words) > 2 and words[1] == "-C":  # noqa: PLR2004
        return _existing_dir(words[2], cd_target or cwd)
    if cd_target is not None and lead == "&&":
        return cd_target
    return None


def _existing_dir(raw: str, base: Path) -> Path | None:
    """*raw* resolved against *base*, or ``None`` when it is not a directory."""
    try:
        target = _resolved(Path(raw), base)
    except RuntimeError, OSError:
        # An unknown ``~user`` or a path that cannot be resolved is not a
        # directory the guard can name: the session's directory decides.
        return None
    return target if target.is_dir() else None


def _find_vergil_toml(start: Path) -> Path | None:
    current = _resolved(start)
    for parent in (current, *current.parents):
        candidate = parent / "vergil.toml"
        if candidate.exists():
            return candidate
    return None


def _deny(reason: str) -> None:
    json.dump(
        {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            },
        },
        sys.stdout,
    )
