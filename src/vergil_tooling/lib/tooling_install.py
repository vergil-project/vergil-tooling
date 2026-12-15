"""Resolve a vergil-tooling ref once and render its locked ``uv tool install``.

Every vergil-tooling install installs one commit (epic
vergil-project/.github#1350, spec §4.1 and §4.2):

- a **line** pin ``vX.Y`` follows its rolling tag: it resolves to the commit
  the tag ``vX.Y`` peels to and the one ``vX.Y.Z`` tag on that commit, never
  simply the newest ``vX.Y.Z``, so a line demoted with ``vrg-promote`` is
  followed by every caller (epic vergil-project/.github#1440, spec §4.6). An
  **exact** pin ``vX.Y.Z`` resolves to its SHA. Each takes one
  ``git ls-remote``. Everything after the resolution uses the SHA: the code
  (``git+…@<sha>``), the ``uv.lock`` the constraints come from, and the log;
- a released install is constrained by that commit's own ``uv.lock``, read
  over git (a shallow fetch of the commit and ``uv export``), never through a
  raw-content URL;
- a **dev** ref installs from git, unconstrained;
- every install runs ``uv tool install --no-config --python 3.15
  --managed-python`` with ``UV_PYTHON``, ``UV_PYTHON_PREFERENCE`` and
  ``UV_NO_MANAGED_PYTHON`` unset, so no uv config file and no interpreter
  variable can change or block it.

The install is rendered as shell lines (:func:`install_lines`,
:func:`check_lines`) for the callers that run it somewhere else: the
container cache build and ``vrg-vm``. The lines run under ``bash`` and need
no ``set -e``: each step that can fail names itself and exits non-zero.

:func:`install_ref` runs the same released install in Python, here, for
a host: ``vrg-tooling-install`` (vergil-tooling#4827), which takes a line
``vX.Y`` through the same resolver as well as an exact ``vX.Y.Z``, and any
other git ref of vergil-tooling (a branch, a tag or a full commit SHA,
vergil-tooling#4841), resolved to one commit and locked to that commit's
``uv.lock`` too. :func:`resolve` keeps its release-or-dev contract for the
rendered installs. The Mac's
install stage (``vergil.toml``'s ``[publish].install``) runs the
installed ``vrg-tooling-install`` (vergil-tooling#4830), so the
installed vergil-tooling installs the just-released one; that reverses spec
§4.5's "nothing runs vergil-tooling to install vergil-tooling" for the Mac.
If the installed copy is broken, the documented install by hand is the
workaround while it is fixed. The container and VM paths keep the
rendered lines for now; vergil-project/.github#1435 looks at moving them to
:func:`install_ref`.
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from vergil_tooling.lib import forge_access, forge_git, git, retry

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

GIT_URL = "https://github.com/vergil-project/vergil-tooling"
# The forge's copy of vergil-tooling, under the forge origin (epic
# vergil-project/.github#2172, spec §7.4).
FORGE_REPO = "vergil-project/vergil-tooling"

_LINE = re.compile(r"v(\d+)\.(\d+)")
_EXACT = re.compile(r"v(\d+)\.(\d+)\.(\d+)")
_PACKAGE = "vergil-tooling"
_PYTHON = "3.15"
_UV_VARS = ("UV_PYTHON", "UV_PYTHON_PREFERENCE", "UV_NO_MANAGED_PYTHON")
_SHA = re.compile(r"[0-9a-f]{40}")
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_HOME_PREFIX = "$HOME/"
# A constraints line that names the project itself, an editable, a local path
# or a git source: none belongs in a third-party constraints file.
_NOT_THIRD_PARTY = r"^(-e[[:space:]]|vergil-tooling([[:space:]=@;<>!~]|$)|\.|/|git\+)"
# The same test as _NOT_THIRD_PARTY (a POSIX ERE for grep), for Python.
_NOT_THIRD_PARTY_RE = re.compile(r"^(-e\s|vergil-tooling([\s=@;<>!~]|$)|\.|/|git\+)")
_MESSAGE_VARS = {
    "<sha>": "${vt_sha}",
    "<found>": "${vt_found:-nothing}",
    "<expected>": "${vt_expected}",
}
_EXPORT = (
    "uv export --no-config --frozen --no-dev --no-emit-project --no-hashes "
    "--format requirements-txt"
)


@dataclass(frozen=True)
class Source:
    """Where a vergil-tooling ref is resolved and fetched: a git URL and its credential.

    :data:`GITHUB` is the default, as every install has always run. A forge
    source (:func:`forge_source`) carries the forge's *origin*, and every git
    command it runs gets the machine's forge credential through
    :func:`vergil_tooling.lib.forge_git.auth_env`: the guest's token in an
    agent VM, and on the host nothing, so the human's own credential helper
    answers.
    """

    url: str
    origin: str | None = None

    def env(self, base: Mapping[str, str]) -> dict[str, str]:
        """*base* with this source's git credential added (a forge source only)."""
        if self.origin is None:
            return dict(base)
        return forge_git.auth_env(base, self.origin)


GITHUB = Source(GIT_URL)


def forge_source() -> Source:
    """The forge's vergil-tooling: ``<forge origin>vergil-project/vergil-tooling.git``.

    The origin is the one recorded in ``~/.config/vergil/services-forge-origin``
    (on the host by the services host, in a guest by ``vrg-vm``); a missing or
    malformed file exits 1 naming it.
    """
    origin = forge_access.read_forge_origin(forge_access.services_forge_origin_path())
    return Source(f"{origin}{FORGE_REPO}.git", origin)


def classify_ref(ref: str) -> Literal["line", "exact", "dev"]:
    """Classify a tooling ref: a release line, an exact release, or a dev ref."""
    if _EXACT.fullmatch(ref):
        return "exact"
    if _LINE.fullmatch(ref):
        return "line"
    return "dev"


class ToolingInstallError(RuntimeError):
    """A vergil-tooling ref could not be resolved or its install rendered."""


@dataclass(frozen=True)
class ResolvedRef:
    """A vergil-tooling ref and what it resolved to.

    ``tag`` and ``sha`` are both set for a resolved release. An exact pin from
    :func:`unresolved` has its ``tag`` and no ``sha``: the rendered install
    resolves it, once, at run time. A dev ref has neither.
    """

    ref: str
    kind: Literal["line", "exact", "dev"]
    tag: str | None
    sha: str | None


def git_ls_remote(url: str, pattern: str, *, env: Mapping[str, str] | None = None) -> str:
    """``git ls-remote --tags <url> <pattern>``'s output; raises on any failure.

    *env* is the environment git runs in (a forge source's credential), or the
    caller's own when ``None``.
    """
    try:
        result = subprocess.run(  # noqa: S603
            ("git", "ls-remote", "--tags", url, pattern),  # noqa: S607
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )
    except OSError as exc:
        msg = f"git ls-remote {url} {pattern} could not run: {exc}"
        raise ToolingInstallError(msg) from exc
    if result.returncode != 0:
        msg = (
            f"git ls-remote {url} {pattern} failed (exit {result.returncode}): "
            f"{result.stderr.strip()}"
        )
        raise ToolingInstallError(msg)
    return result.stdout


def _tag_shas(listing: str) -> dict[str, str]:
    """Map each tag in an ``ls-remote`` *listing* to its commit SHA.

    An annotated tag lists twice: the tag object, then ``<tag>^{}``, the
    commit it points at. The commit wins; a lightweight tag lists once, as
    its commit.
    """
    direct: dict[str, str] = {}
    peeled: dict[str, str] = {}
    for line in listing.splitlines():
        fields = line.split()
        if len(fields) != 2 or not fields[1].startswith("refs/tags/"):  # noqa: PLR2004
            continue
        sha, name = fields[0], fields[1].removeprefix("refs/tags/")
        if name.endswith("^{}"):
            peeled[name.removesuffix("^{}")] = sha
        else:
            direct[name] = sha
    return {name: peeled.get(name, sha) for name, sha in direct.items()}


def resolve(ref: str, *, ls_remote: Callable[[str, str], str], url: str = GIT_URL) -> ResolvedRef:
    """Resolve *ref* to one tag and commit SHA with a single *ls_remote* call.

    A line ``vX.Y`` follows its rolling tag: the one listing of
    ``refs/tags/vX.Y*`` holds the tag ``vX.Y`` itself, peeled to its commit,
    and the line's ``vX.Y.Z`` tags, and the release the line names is the one
    ``vX.Y.Z`` tag on that commit. It is never simply the newest ``vX.Y.Z``,
    so a line demoted with ``vrg-promote`` is followed. An exact ``vX.Y.Z``
    resolves to itself. Both carry the tag's commit SHA. A dev ref returns
    with no tag and no SHA, and makes no call. *ls_remote* is
    :func:`git_ls_remote`'s shape, ``(url, pattern) -> listing``.

    A failed call, a missing tag, or a line tag whose commit carries no
    ``vX.Y.Z`` tag (or more than one) raises :class:`ToolingInstallError`
    naming the URL and the ref, never falling back to another or an
    already-installed release.
    """
    kind = classify_ref(ref)
    if kind == "dev":
        return ResolvedRef(ref=ref, kind="dev", tag=None, sha=None)
    tag, sha = _resolve_release(ref, kind, ls_remote=ls_remote, url=url)
    return ResolvedRef(ref=ref, kind=kind, tag=tag, sha=sha)


def _resolve_release(
    ref: str,
    kind: Literal["line", "exact"],
    *,
    ls_remote: Callable[[str, str], str],
    url: str = GIT_URL,
) -> tuple[str, str]:
    """:func:`resolve` of a release *ref*: its exact ``vX.Y.Z`` tag and commit SHA."""
    try:
        listing = ls_remote(url, f"refs/tags/{ref}*")
    except (ToolingInstallError, OSError, subprocess.SubprocessError) as exc:
        msg = f"could not list the tags of {url} to resolve {ref}: {exc}"
        raise ToolingInstallError(msg) from exc
    tags = _tag_shas(listing)
    if ref not in tags:
        detail = f": the line tag {ref} does not exist" if kind == "line" else ""
        msg = f"no release tag for {ref} at {url}{detail}"
        raise ToolingInstallError(msg)
    tag = ref if kind == "exact" else _release_on_line(ref, tags, url)
    sha = tags[tag]
    if not _SHA.fullmatch(sha):
        msg = f"tag {tag} at {url} lists {sha!r}, not a commit SHA"
        raise ToolingInstallError(msg)
    return tag, sha


def _release_on_line(line: str, tags: Mapping[str, str], url: str = GIT_URL) -> str:
    """The one ``vX.Y.Z`` tag in *tags* on the commit the *line* tag peels to."""
    commit = tags[line]
    on_line = re.compile(re.escape(line) + r"\.\d+")
    releases = sorted(n for n, sha in tags.items() if sha == commit and on_line.fullmatch(n))
    if len(releases) != 1:
        found = f"several ({', '.join(releases)})" if releases else "none"
        msg = (
            f"the line tag {line} at {url} names commit {commit}, which carries "
            f"{found} of the {line}.Z release tags, not exactly one"
        )
        raise ToolingInstallError(msg)
    return releases[0]


def unresolved(ref: str) -> ResolvedRef:
    """An exact pin with no SHA, built with no network call.

    :func:`install_lines` resolves its SHA in shell, once, where the install
    runs. So an exact pin's cache key can use the tag alone, offline. A line or
    dev ref raises :class:`ToolingInstallError`: a line must be resolved
    first, and a dev ref has no tag.
    """
    if classify_ref(ref) != "exact":
        msg = f"{ref!r} is not an exact release (vX.Y.Z); only an exact pin installs unresolved"
        raise ToolingInstallError(msg)
    return ResolvedRef(ref=ref, kind="exact", tag=ref, sha=None)


def _say(msg: str) -> str:
    """A shell line printing *msg* (a constant, shell-quoted) to stderr."""
    return f"printf '%s\\n' {shlex.quote(msg)} >&2"


def _fail(msg: str) -> str:
    """A shell fragment, for after ``||``, printing *msg* to stderr and exiting 1.

    *msg* is escaped for double quotes, then each ``<sha>``, ``<found>`` and
    ``<expected>`` in it becomes a reference to that ``vt_*`` variable, so no
    ref or path in *msg* is ever expanded or run.
    """
    escaped = re.sub(r'([\\"$`])', r"\\\1", f"vergil-tooling: {msg}")
    for token, var in _MESSAGE_VARS.items():
        escaped = escaped.replace(token, var)
    return f"{{ printf '%s\\n' \"{escaped}\" >&2; exit 1; }}"


def _shell_path(path: str) -> str:
    """*path* as a shell word: absolute, or under ``$HOME/`` (expanded at run time)."""
    if path.startswith(_HOME_PREFIX):
        return f'"$HOME"/{shlex.quote(path.removeprefix(_HOME_PREFIX))}'
    if path.startswith("/"):
        return shlex.quote(path)
    msg = f"{path!r} is neither an absolute path nor under $HOME/"
    raise ToolingInstallError(msg)


def _environment_lines(
    python_dir_env: str | None, tool_dir: str | None, bin_dir: str | None
) -> list[str]:
    lines = [f"unset {' '.join(_UV_VARS)}"]
    if python_dir_env is not None:
        if not _ENV_NAME.fullmatch(python_dir_env):
            msg = f"{python_dir_env!r} is not a shell variable name"
            raise ToolingInstallError(msg)
        lines += [
            f'if [ -n "${{{python_dir_env}:-}}" ]; then',
            f'  export UV_PYTHON_INSTALL_DIR="${python_dir_env}"',
            "  export UV_PYTHON_DOWNLOADS=never",
            "else",
            f"  {_say(f'vergil-tooling: no {python_dir_env}; uv may download {_PYTHON}')}",
            "fi",
        ]
    if tool_dir is not None:
        lines.append(f"export UV_TOOL_DIR={_shell_path(tool_dir)}")
    if bin_dir is not None:
        lines.append(f"export UV_TOOL_BIN_DIR={_shell_path(bin_dir)}")
    return lines


def _resolve_in_shell_lines(tag: str) -> list[str]:
    """Shell lines setting ``vt_sha`` to *tag*'s commit, with one ``git ls-remote``."""
    name = f"refs/tags/{tag}"
    peel = '$2 == t "^{}" {p = $1} $2 == t {d = $1} END {print (p != "" ? p : d)}'
    return [
        f'vt_refs="$(git ls-remote --tags {GIT_URL} {shlex.quote(name + "*")})" '
        f"|| {_fail(f'listing the tags of {GIT_URL} for {tag} failed')}",
        f'vt_sha="$(printf \'%s\\n\' "$vt_refs" | awk -v t={shlex.quote(name)} '
        f'{shlex.quote(peel)})"',
        f'[[ "$vt_sha" =~ ^[0-9a-f]{{40}}$ ]] || {_fail(f"no release tag {tag} at {GIT_URL}")}',
    ]


def _released_lines(tag: str) -> list[str]:
    """Shell lines exporting commit ``$vt_sha``'s lock and installing it constrained."""
    spec = f"{_PACKAGE} @ git+{GIT_URL}@"
    return [
        f'vt_tmp="$(mktemp -d)" || {_fail("mktemp failed")}',
        "trap 'rm -rf \"$vt_tmp\"' EXIT",
        '{ git init -q "$vt_tmp/src" && '
        f'git -C "$vt_tmp/src" fetch -q --depth 1 {GIT_URL} "$vt_sha" && '
        'git -C "$vt_tmp/src" checkout -q FETCH_HEAD; } '
        f"|| {_fail(f'fetching commit <sha> ({tag}) from {GIT_URL} failed')}",
        f'(cd "$vt_tmp/src" && {_EXPORT} -o "$vt_tmp/constraints.txt" >/dev/null) '
        f"|| {_fail(f'exporting the uv.lock of commit <sha> ({tag}) failed')}",
        f'[ -s "$vt_tmp/constraints.txt" ] '
        f"|| {_fail(f'the uv.lock export of commit <sha> ({tag}) is empty')}",
        f'if grep -Eq {shlex.quote(_NOT_THIRD_PARTY)} "$vt_tmp/constraints.txt"; then '
        f"{_fail(f'the uv.lock export of commit <sha> ({tag}) names a non-registry package')}"
        "; fi",
        f"uv tool install --force --no-config --python {_PYTHON} --managed-python "
        f'-c "$vt_tmp/constraints.txt" "{spec}$vt_sha" '
        f"|| {_fail(f'uv tool install of {tag} (commit <sha>) failed')}",
        'rm -rf "$vt_tmp"',
        "trap - EXIT",
        f"printf '%s\\n' \"vergil-tooling: installed {tag} (commit $vt_sha)\" >&2",
    ]


def install_lines(
    resolved: ResolvedRef,
    *,
    python_dir_env: str | None,
    tool_dir: str | None,
    bin_dir: str | None,
) -> list[str]:
    """The shell lines installing *resolved* with uv.

    They clear the three ``UV_*`` interpreter variables, export the commit's
    ``uv.lock`` as constraints, run ``uv tool install --force`` of the commit
    and log its tag and SHA. A dev ref installs unconstrained, with
    ``--reinstall`` so a moved branch is fetched again.

    *python_dir_env* names a variable (e.g. ``"VERGIL_CORE_PYTHON_DIR"``):
    when it is set at run time the install uses the managed Python under it and
    never downloads one; when it is not, the lines log that uv may download
    3.15. *tool_dir* and *bin_dir* set ``UV_TOOL_DIR`` and ``UV_TOOL_BIN_DIR``;
    each is absolute or starts with ``$HOME/``. ``None`` keeps uv's default.

    An exact pin from :func:`unresolved` resolves its SHA in shell first, with
    one ``git ls-remote``, and fails if the tag is missing.

    The lines set ``vt_*`` shell variables, and a released install sets an
    ``EXIT`` trap that removes its temporary directory, then clears it once
    the install succeeds; a caller's own ``EXIT`` trap does not survive them.
    """
    lines = _environment_lines(python_dir_env, tool_dir, bin_dir)
    if resolved.kind == "dev":
        spec = shlex.quote(f"{_PACKAGE} @ git+{GIT_URL}@{resolved.ref}")
        return [
            *lines,
            f"uv tool install --force --reinstall --no-config --python {_PYTHON} "
            f"--managed-python {spec} "
            f"|| {_fail(f'uv tool install of dev ref {resolved.ref} failed')}",
            _say(f"vergil-tooling: installed dev ref {resolved.ref} (unconstrained)"),
        ]
    if resolved.tag is None:
        msg = f"released ref {resolved.ref!r} has no tag"
        raise ToolingInstallError(msg)
    if resolved.sha is None:
        lines += _resolve_in_shell_lines(resolved.tag)
    elif _SHA.fullmatch(resolved.sha):
        lines.append(f"vt_sha={resolved.sha}")
    else:
        msg = f"{resolved.sha!r} is not a commit SHA"
        raise ToolingInstallError(msg)
    return [*lines, *_released_lines(resolved.tag)]


_FORGE_ORIGIN_FILE = "$HOME/.config/vergil/services-forge-origin"
_FORGE_REF = re.compile(r"[A-Za-z0-9._/-]+")


def check_forge_ref(ref: str) -> None:
    """Raise unless *ref* is a plain git ref name to read from the forge.

    :func:`check_ref_name`'s rules (never an option, a URL or a refspec), and only
    letters, digits, ``.``, ``_``, ``-`` and ``/``, so the ref is safe in a URL, a
    query and a double-quoted shell word. ``vrg-vm --from-forge`` and the guest's
    dev install both take only such a ref.
    """
    check_ref_name(ref)
    if not _FORGE_REF.fullmatch(ref):
        msg = f"{ref!r} is not a plain ref name (letters, digits, '.', '_', '-' and '/' only)"
        raise ToolingInstallError(msg)


def forge_dev_install_lines(
    ref: str,
    *,
    python_dir_env: str | None,
    tool_dir: str | None,
    bin_dir: str | None,
) -> list[str]:
    """The shell lines installing the forge's vergil-tooling at *ref* inside an agent VM.

    The install is unconstrained and forced (``--reinstall``), as a dev ref from
    GitHub is. The lines read the forge origin from the guest's
    ``~/.config/vergil/services-forge-origin`` and the guest's token from
    ``~/.config/vergil/forge-token`` when they run (each missing, empty or
    malformed file exits 1 naming it), so the script holds no origin and no
    token, and the token reaches git only as a ``GIT_CONFIG_*`` header in this
    one process's environment. Nothing falls back to the host's credential.

    *ref* must be a plain ref name made of letters, digits, ``.``, ``_``, ``-`` and
    ``/``, so it is safe inside the double-quoted install spec; anything else
    raises :class:`ToolingInstallError`. *python_dir_env*, *tool_dir* and *bin_dir*
    are as for :func:`install_lines`.
    """
    check_forge_ref(ref)
    origin_file = _shell_path(_FORGE_ORIGIN_FILE)
    pattern = shlex.quote(r"^http://forge\.home\.arpa:[0-9]+/$")
    unreadable = shlex.quote("vergil-tooling: the forge origin file %s is missing or unreadable\n")
    malformed = shlex.quote(
        "vergil-tooling: the forge origin file %s must hold exactly one line, "
        "http://forge.home.arpa:<port>/\n"
    )
    spec = f"{_PACKAGE} @ git+${{vt_origin}}{FORGE_REPO}.git@{ref}"
    return [
        *_environment_lines(python_dir_env, tool_dir, bin_dir),
        f"vt_origin_file={origin_file}",
        f'[ -r "$vt_origin_file" ] || {{ printf {unreadable} "$vt_origin_file" >&2; exit 1; }}',
        'vt_origin="$(cat "$vt_origin_file")"',
        f"vt_origin_re={pattern}",
        '[[ "$vt_origin" =~ $vt_origin_re ]] || '
        f'{{ printf {malformed} "$vt_origin_file" >&2; exit 1; }}',
        *forge_git.guest_auth_lines("${vt_origin}"),
        f"uv tool install --force --reinstall --no-config --python {_PYTHON} "
        f'--managed-python "{spec}" '
        f"|| {_fail(f'uv tool install of forge ref {ref} failed')}",
        _say(f"vergil-tooling: installed forge ref {ref} (unconstrained)"),
    ]


def check_lines(bin_dir: str) -> list[str]:
    """Shell lines checking ``vrg-whoami`` resolves to *bin_dir* and runs.

    A stale ``/usr/bin/vrg-whoami`` shim (an old package install) earlier on
    ``PATH`` fails the check, as does a ``vrg-whoami`` that does not run.
    *bin_dir* is absolute or starts with ``$HOME/``.
    """
    expected = f"{_shell_path(bin_dir)}/vrg-whoami"
    return [
        f"vt_expected={expected}",
        'vt_found="$(command -v vrg-whoami || true)"',
        '[ "$vt_found" = "$vt_expected" ] '
        f"|| {_fail('vrg-whoami resolves to <found>, not <expected>')}",
        f"vrg-whoami --mode >/dev/null || {_fail('<expected> --mode failed')}",
    ]


@dataclass(frozen=True)
class Installed:
    """What :func:`install_ref` installed: the ref it reports and its commit.

    ``ref`` is the exact ``vX.Y.Z`` for a release (a line reports the release
    its tag names) and the ref as given for any other ref.
    """

    ref: str
    sha: str


@dataclass(frozen=True)
class _Target:
    """What :func:`install_ref` fetches, and how its steps and errors name it."""

    ref: str
    label: str
    fetch: str
    expected_sha: str | None
    source: str


# What git's ref-name rules (``git check-ref-format``) refuse, with ``:``
# refusing a URL or a refspec too.
_REF_BAD_CHARS = frozenset(" ~^:?*[\\")
_REF_BAD_SEQUENCES = ("..", "@{", "//")
_REF_NAMESPACES = ("refs/heads/", "refs/tags/")
_DEL = 0x7F
_SPACE = 0x20


def check_ref_name(ref: str, url: str = GIT_URL) -> None:
    """Raise unless *ref* is a plain git ref name, never an option, URL or refspec.

    It refuses anything starting with ``-`` (so it can never be read as an
    option), and anything git's ref-name rules refuse: a ``:`` (which a URL
    or a refspec needs), whitespace or a control character, any of
    ``~^?*[\\``, ``..``, ``@{``, ``//``, a leading ``+`` or ``/``, a trailing
    ``/`` or ``.``, a ``.lock`` suffix, a path component starting with ``.``,
    or ``@`` alone. A full name under ``refs/`` must be a branch
    (``refs/heads/``) or a tag (``refs/tags/``). It checks the form only:
    whether the ref exists is for the resolution to say.
    """
    if not ref:
        msg = "the ref is empty"
        raise ToolingInstallError(msg)
    if ref.startswith("-"):
        msg = f"{ref!r} starts with '-'; a ref is never an option"
        raise ToolingInstallError(msg)
    bad = (
        any(c in _REF_BAD_CHARS or ord(c) <= _SPACE or ord(c) == _DEL for c in ref)
        or any(s in ref for s in _REF_BAD_SEQUENCES)
        or ref.startswith(("+", "/"))
        or ref.endswith(("/", ".", ".lock"))
        or any(part.startswith(".") for part in ref.split("/"))
        or ref == "@"
    )
    if bad:
        msg = f"{ref!r} is not a git ref name (a branch, tag or commit SHA of {url})"
        raise ToolingInstallError(msg)
    if ref.startswith("refs/") and not ref.startswith(_REF_NAMESPACES):
        msg = f"{ref!r} is neither a branch (refs/heads/) nor a tag (refs/tags/)"
        raise ToolingInstallError(msg)


def git_ls_refs(
    url: str, patterns: tuple[str, ...], *, env: Mapping[str, str] | None = None
) -> str:
    """``git ls-remote <url> <patterns…>``'s output; raises on any failure.

    *env* is the environment git runs in (a forge source's credential), or the
    caller's own when ``None``.
    """
    shown = " ".join(patterns)
    try:
        result = subprocess.run(  # noqa: S603
            ("git", "ls-remote", url, *patterns),  # noqa: S607
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )
    except OSError as exc:
        msg = f"git ls-remote {url} {shown} could not run: {exc}"
        raise ToolingInstallError(msg) from exc
    if result.returncode != 0:
        msg = (
            f"git ls-remote {url} {shown} failed (exit {result.returncode}): "
            f"{result.stderr.strip()}"
        )
        raise ToolingInstallError(msg)
    return result.stdout


def git_reachable(url: str, sha: str, *, env: Mapping[str, str] | None = None) -> bool:
    """Whether commit *sha* is reachable from a branch or tag of *url*; raises on failure.

    In a temporary bare repository it fetches the commit history only
    (``--filter=tree:0``) of every branch and tag of *url*, nothing else, and
    lists every commit those refs reach. With lazy fetching off, a commit no
    branch or tag reaches is never fetched, so it is never listed. *env* is the
    environment git runs in (a forge source's credential), or the caller's own
    when ``None``.
    """
    env = {
        **(os.environ if env is None else env),
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_TERMINAL_PROMPT": "0",
    }
    with tempfile.TemporaryDirectory(prefix="vrg-tooling-reach-") as tmp:
        repo = str(Path(tmp) / "refs.git")
        _run_step(("git", "init", "-q", "--bare", repo), env=env, what="creating a git repository")
        _run_fetch(
            (
                *("git", "-C", repo, "fetch", "-q", "--no-tags", "--filter=tree:0", url),
                *("+refs/heads/*:refs/heads/*", "+refs/tags/*:refs/tags/*"),
            ),
            env=env,
            what=f"fetching the branches and tags of {url}",
        )
        listing = _run_step(
            ("git", "-C", repo, "rev-list", "--all"),
            env=env,
            what=f"listing the commits the branches and tags of {url} reach",
        )
    return sha in listing.split()


def _ref_shas(listing: str) -> dict[str, str]:
    """Map each ref in an ``ls-remote`` *listing* to its commit, peeling annotated tags."""
    direct: dict[str, str] = {}
    peeled: dict[str, str] = {}
    for line in listing.splitlines():
        fields = line.split()
        if len(fields) != 2 or not fields[1].startswith("refs/"):  # noqa: PLR2004
            continue
        sha, name = fields
        if name.endswith("^{}"):
            peeled[name.removesuffix("^{}")] = sha
        else:
            direct[name] = sha
    return {name: peeled.get(name, sha) for name, sha in direct.items()}


def _resolve_any(
    ref: str,
    *,
    url: str,
    ls_refs: Callable[[str, tuple[str, ...]], str],
    reachable: Callable[[str, str], bool],
) -> _Target:
    """The commit a non-release *ref* names: a full SHA as itself, else its branch or tag.

    A 40-character SHA names its commit, which must be reachable from a
    branch or tag of *url* (one *reachable* call): any other SHA
    is refused, naming the URL and the SHA. Any other ref is
    looked up with one *ls_refs* call among the branches and tags of
    *url* (never its pull-request or other refs): it must name
    exactly one, else the resolution fails, naming the URL and the ref. Each
    tag name is also asked for as ``<tag>^{}``: ``ls-remote`` lists an
    annotated tag's peeled commit only under that pattern, and the commit,
    not the tag object, is what is fetched and checked.
    """
    if _SHA.fullmatch(ref):
        try:
            reached = reachable(url, ref)
        except (ToolingInstallError, OSError, subprocess.SubprocessError) as exc:
            msg = f"could not check that commit {ref} is on a branch or tag of {url}: {exc}"
            raise ToolingInstallError(msg) from exc
        if not reached:
            msg = (
                f"commit {ref} is not reachable from any branch or tag of {url}; "
                "only a commit of vergil-tooling's own history installs"
            )
            raise ToolingInstallError(msg)
        return _Target(ref, f"commit {ref}", ref, ref, "ref names")
    names = (ref,) if ref.startswith(_REF_NAMESPACES) else tuple(p + ref for p in _REF_NAMESPACES)
    patterns = tuple(
        pattern
        for name in names
        for pattern in ((name, f"{name}^{{}}") if name.startswith("refs/tags/") else (name,))
    )
    try:
        listing = ls_refs(url, patterns)
    except (ToolingInstallError, OSError, subprocess.SubprocessError) as exc:
        msg = f"could not list the refs of {url} to resolve {ref}: {exc}"
        raise ToolingInstallError(msg) from exc
    refs = _ref_shas(listing)
    found = [name for name in names if name in refs]
    if not found:
        msg = f"no branch or tag {ref} at {url} (a commit is named by its full 40-character SHA)"
        raise ToolingInstallError(msg)
    if len(found) > 1:
        msg = f"{ref} is both a branch and a tag at {url}; name one: {' or '.join(found)}"
        raise ToolingInstallError(msg)
    name = found[0]
    sha = refs[name]
    if not _SHA.fullmatch(sha):
        msg = f"{name} at {url} lists {sha!r}, not a commit SHA"
        raise ToolingInstallError(msg)
    kind = "branch" if name.startswith("refs/heads/") else "tag"
    label = f"{kind} {name.removeprefix('refs/heads/').removeprefix('refs/tags/')}"
    return _Target(ref, label, sha, sha, f"{label} names")


def _target(  # noqa: PLR0913
    ref: str,
    *,
    url: str,
    ls_remote: Callable[[str, str], str],
    ls_refs: Callable[[str, tuple[str, ...]], str],
    reachable: Callable[[str, str], bool],
) -> _Target:
    """What :func:`install_ref` fetches for *ref*, resolved (but not fetched) here."""
    kind = classify_ref(ref)
    if kind == "dev":
        check_ref_name(ref, url)
        return _resolve_any(ref, url=url, ls_refs=ls_refs, reachable=reachable)
    if kind == "line":
        tag, sha = _resolve_release(ref, kind, ls_remote=ls_remote, url=url)
        return _Target(tag, f"tag {tag}", f"refs/tags/{tag}", sha, "line's tag names")
    return _Target(ref, f"tag {ref}", f"refs/tags/{ref}", None, "")


def install_ref(  # noqa: PLR0913
    ref: str,
    *,
    source: Source = GITHUB,
    environ: Mapping[str, str] | None = None,
    ls_remote: Callable[[str, str], str] | None = None,
    ls_refs: Callable[[str, tuple[str, ...]], str] | None = None,
    reachable: Callable[[str, str], bool] | None = None,
) -> Installed:
    """Install the commit *ref* names with uv here, locked to that commit's ``uv.lock``.

    *ref* is a git ref of *source*'s repository (:data:`GITHUB`'s
    :data:`GIT_URL` by default; ``--from-forge`` passes :func:`forge_source`),
    and only of it (vergil-tooling#4841). Every git and uv command runs in the
    environment *source* gives (:meth:`Source.env`): the forge's credential for
    the forge, and nothing added for GitHub.

    - a line ``vX.Y`` is first resolved with :func:`resolve`'s release
      resolution (one *ls_remote* call, default :func:`git_ls_remote`) to the
      exact ``vX.Y.Z`` its rolling tag names, and that exact tag is what is
      fetched, installed and reported. The fetched commit must be the one the
      line resolved to;
    - an exact ``vX.Y.Z`` is fetched as that tag;
    - any other ref is first checked by :func:`check_ref_name`, then
      resolved: a full commit SHA as itself, once one *reachable* call
      (default :func:`git_reachable`) shows a branch or tag of
      :data:`GIT_URL` reaches it, and a branch (``develop``) or any other
      tag with one *ls_refs* call (default :func:`git_ls_refs`) to the
      commit it names now. That commit is fetched by its SHA, and the fetched
      commit must be it. It is reported as *ref*, as given.

    :func:`resolve` and its other callers are unchanged: the container cache
    and ``vrg-vm`` still install a non-release ref from git, unconstrained,
    while this host install locks every ref to its commit's ``uv.lock``.

    In a temporary directory it shallow-fetches the commit over git, reads it,
    exports its ``uv.lock`` as constraints and runs ``uv tool install --force
    --no-config --python 3.15 --managed-python`` of that commit under them.
    The code and the lock therefore come from one commit. ``UV_PYTHON``,
    ``UV_PYTHON_PREFERENCE`` and ``UV_NO_MANAGED_PYTHON`` are removed from
    the environment each command sees (*environ*, or ``os.environ``), so no
    interpreter variable can change or block the install. The temporary
    directory is removed however the install ends.

    Every failure raises :class:`ToolingInstallError` naming the step that
    failed and its error output: a *ref* that is not a ref name, one that
    does not resolve, a commit SHA no branch or tag reaches, a failed git or
    uv command, a fetch that names no commit (or not the resolved one), an
    empty constraints export, or one that names a non-registry package.
    ``uv tool install``'s own output goes straight to this process's
    standard output and error.

    The running ``vrg-tooling-install`` is itself an installed vergil-tooling,
    which the install replaces: nothing is imported after it.
    """
    url = source.url
    base = os.environ if environ is None else environ
    env = source.env({key: value for key, value in base.items() if key not in _UV_VARS})
    if source.origin is None:
        ls_remote = ls_remote or git_ls_remote
        ls_refs = ls_refs or git_ls_refs
        reachable = reachable or git_reachable
    else:
        # A forge source: every listing runs in the environment that holds its credential.
        ls_remote = ls_remote or partial(git_ls_remote, env=env)
        ls_refs = ls_refs or partial(git_ls_refs, env=env)
        reachable = reachable or partial(git_reachable, env=env)
    target = _target(ref, url=url, ls_remote=ls_remote, ls_refs=ls_refs, reachable=reachable)
    name, label = target.ref, target.label
    with tempfile.TemporaryDirectory(prefix="vrg-tooling-install-") as tmp:
        src = Path(tmp) / "src"
        constraints = Path(tmp) / "constraints.txt"
        _run_step(("git", "init", "-q", str(src)), env=env, what="creating a git repository")
        _run_fetch(
            ("git", "-C", str(src), "fetch", "-q", "--depth", "1", url, target.fetch),
            env=env,
            what=f"fetching {label} from {url}",
        )
        _run_step(
            ("git", "-C", str(src), "checkout", "-q", "FETCH_HEAD"),
            env=env,
            what=f"checking out {label}",
        )
        sha = _run_step(
            ("git", "-C", str(src), "rev-parse", "HEAD"),
            env=env,
            what=f"reading the commit of {label}",
        ).strip()
        if not _SHA.fullmatch(sha):
            msg = f"{label} from {url} checked out as {sha!r}, not a commit SHA"
            raise ToolingInstallError(msg)
        if target.expected_sha is not None and sha != target.expected_sha:
            msg = (
                f"{label} from {url} checked out as commit {sha}, not the commit "
                f"{target.expected_sha} the {target.source}"
            )
            raise ToolingInstallError(msg)
        _run_step(
            (*shlex.split(_EXPORT), "-o", str(constraints)),
            env=env,
            cwd=src,
            what=f"exporting the uv.lock of {name} (commit {sha})",
        )
        _check_constraints(constraints, tag=name, sha=sha)
        spec = f"{_PACKAGE} @ git+{url}@{sha}"
        argv = (
            *("uv", "tool", "install", "--force", "--no-config"),
            *("--python", _PYTHON, "--managed-python", "-c", str(constraints), spec),
        )
        sys.stdout.flush()
        try:
            result = subprocess.run(argv, env=env, check=False)  # noqa: S603
        except OSError as exc:
            msg = f"uv tool install of {name} (commit {sha}) could not run: {exc}"
            raise ToolingInstallError(msg) from exc
        if result.returncode != 0:
            msg = f"uv tool install of {name} (commit {sha}) failed (exit {result.returncode})"
            raise ToolingInstallError(msg)
    return Installed(ref=name, sha=sha)


def _run_once(
    argv: tuple[str, ...], *, env: Mapping[str, str], what: str, cwd: Path | None = None
) -> subprocess.CompletedProcess[str]:
    """Run one install step once, capturing its output; raise naming *what* if it cannot run."""
    try:
        return subprocess.run(  # noqa: S603
            argv, capture_output=True, text=True, env=env, cwd=cwd, check=False
        )
    except OSError as exc:
        msg = f"{what} failed: {argv[0]} could not run: {exc}"
        raise ToolingInstallError(msg) from exc


def _step_stdout(result: subprocess.CompletedProcess[str], *, what: str) -> str:
    """The stdout of a finished install step; raise naming *what* when it exited non-zero."""
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip() or "no error output"
        msg = f"{what} failed (exit {result.returncode}): {detail}"
        raise ToolingInstallError(msg)
    return result.stdout


def _run_step(
    argv: tuple[str, ...], *, env: Mapping[str, str], what: str, cwd: Path | None = None
) -> str:
    """Run one install step, capturing its output; its stdout, or raise naming *what*."""
    return _step_stdout(_run_once(argv, env=env, what=what, cwd=cwd), what=what)


def _run_fetch(argv: tuple[str, ...], *, env: Mapping[str, str], what: str) -> None:
    """Run one ``git fetch`` install step, retrying its ref-lock race as ``git.run`` does (#5457).

    The fetch runs with ``LC_ALL=C`` added to *env*, so git's race message is
    the English text :func:`git.is_fetch_ref_lock_race` matches. A race is
    retried under :data:`git.LOCK_RACE_RETRIES`, with the same backoff and
    announcement as ``git.run``. Once that budget is spent, or for any other
    failure, the :class:`ToolingInstallError` :func:`_run_step` raises is raised
    unchanged. No other retry applies here.
    """
    fetch_env = {**env, "LC_ALL": "C"}
    lock_race_retries = 0
    while True:
        result = _run_once(argv, env=fetch_env, what=what)
        race = git.is_fetch_ref_lock_race("fetch", result.returncode, result.stderr)
        if not race or lock_race_retries == git.LOCK_RACE_RETRIES:
            _step_stdout(result, what=what)
            return
        delay = retry.compute_delay(lock_race_retries)
        lock_race_retries += 1
        print(
            "git fetch: ref-lock race (another fetch moved a ref), retrying in "
            f"{delay:.1f}s (attempt {lock_race_retries}/{git.LOCK_RACE_RETRIES + 1})",
            file=sys.stderr,
        )
        time.sleep(delay)


def _check_constraints(path: Path, *, tag: str, sha: str) -> None:
    """Raise unless *path* is a non-empty export naming registry packages only."""
    try:
        text = path.read_text()
    except OSError as exc:
        msg = f"the uv.lock export of {tag} (commit {sha}) could not be read: {exc}"
        raise ToolingInstallError(msg) from exc
    if not text.strip():
        msg = f"the uv.lock export of {tag} (commit {sha}) is empty"
        raise ToolingInstallError(msg)
    bad = [line for line in text.splitlines() if _NOT_THIRD_PARTY_RE.match(line)]
    if bad:
        msg = f"the uv.lock export of {tag} (commit {sha}) names a non-registry package: {bad[0]!r}"
        raise ToolingInstallError(msg)
