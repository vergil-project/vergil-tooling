"""Guest-side provisioning steps, transport-agnostic.

Every function here runs commands *inside* a guest via a
:class:`~vergil_tooling.lib.vm_transport.Transport`, so the same credential and
tooling logic serves a local Lima instance or a remote cloud host unchanged —
only the transport differs. Moved out of ``lima.py`` (#1706) so the Lima and
off-platform backends share one implementation rather than forking it.
"""

from __future__ import annotations

import json
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from vergil_tooling.lib import claude_marketplace, forge_access, vm_packages
from vergil_tooling.lib.atomic_write import atomic_write_cmd
from vergil_tooling.lib.shared_paths import VM_FILE_NAME as SHARED_PATHS_FILE_NAME
from vergil_tooling.lib.trusted_authors import VM_FILE_NAME, render_vm_file
from vergil_tooling.lib.vm_transport import TransportTimeoutError

if TYPE_CHECKING:
    from vergil_tooling.lib.identity import Identity
    from vergil_tooling.lib.trusted_authors import TrustedAuthors
    from vergil_tooling.lib.vm_transport import Transport

_TOOLING_TAG_FILE = "~/.config/vergil/tooling-tag"


def _read_host_git_config(key: str) -> str | None:
    """Read a single value from the host's global git config."""
    try:
        result = subprocess.run(  # noqa: S603
            ["git", "config", "--global", key],  # noqa: S607
            capture_output=True,
            text=True,
            check=True,
        )
        return result.stdout.strip()
    except subprocess.CalledProcessError, FileNotFoundError:
        return None


def _inject_host_git_identity(transport: Transport) -> None:
    """Copy user.name and user.email from host git config into the VM."""
    name = _read_host_git_config("user.name")
    email = _read_host_git_config("user.email")

    if name:
        print(f"  Setting git user.name: {name}")
        transport.run("git", "config", "--global", "user.name", name)
    if email:
        print(f"  Setting git user.email: {email}")
        transport.run("git", "config", "--global", "user.email", email)


def inject_credentials(transport: Transport, identity: Identity) -> None:
    """Inject GitHub App and Claude Code credentials into a running VM."""
    if identity.auth_type == "none":
        # Credential-less identity: skip the entire stage. No App key, no
        # app.env, no identity-mode file, no git identity, no HTTPS rewrite,
        # no Claude token. The box can only touch local files.
        print("  Skipping credential injection (credential-less identity)")
        return

    key_path = Path(identity.private_key_path).expanduser()
    if not key_path.exists():
        print(f"ERROR: private key not found: {key_path}", file=sys.stderr)
        raise SystemExit(1)

    if not identity.mode:
        print(
            "ERROR: cannot derive identity mode for VM — rename the"
            " identity in identities.toml so the name contains 'user' or 'audit'",
            file=sys.stderr,
        )
        raise SystemExit(1)

    key_content = key_path.read_text()

    print("  Injecting App private key...")
    transport.run("bash", "-c", "mkdir -p ~/.config/vergil")
    transport.pipe(
        atomic_write_cmd("~/.config/vergil/app.pem", 0o600),
        key_content,
    )

    print("  Injecting App configuration...")
    transport.pipe(
        atomic_write_cmd("~/.config/vergil/app.env", 0o600),
        f"APP_ID={identity.app_id}\n",
    )

    _inject_identity_mode(transport, identity.mode)

    _inject_host_git_identity(transport)

    print("  Configuring git for HTTPS GitHub access...")
    transport.run(
        "git",
        "config",
        "--global",
        "url.https://github.com/.insteadOf",
        "git@github.com:",
    )

    if identity.claude_token_path:
        _inject_claude_token(transport, identity.claude_token_path)

    if identity.conan_audit_token_path:
        _inject_conan_token(transport, identity.conan_audit_token_path)


_BASHRC_MODE_LINE = (
    "[ -f ~/.config/vergil/identity-mode ]"
    ' && export VRG_IDENTITY_MODE="$(cat ~/.config/vergil/identity-mode)"'
)


def _inject_identity_mode(transport: Transport, mode: str) -> None:
    """Write the identity-mode file and export it from the shell profile.

    The plain-text mode file is the single source of truth: the bashrc
    line exports it as ``VRG_IDENTITY_MODE`` for interactive shells (and
    skill preflights), and ``identity_mode.current_mode()`` reads the
    file directly as a fallback for processes that never sourced bashrc.
    """
    print(f"  Injecting identity mode ({mode})...")
    transport.pipe(
        atomic_write_cmd("~/.config/vergil/identity-mode", 0o600),
        f"{mode}\n",
    )
    export_cmd = (
        f'grep -qF "identity-mode" ~/.bashrc 2>/dev/null'
        f" || echo '{_BASHRC_MODE_LINE}' >> ~/.bashrc"
    )
    transport.run("bash", "-c", export_cmd)


_BASHRC_SOURCE_LINE = "[ -f ~/.config/vergil/claude.env ] && . ~/.config/vergil/claude.env"


def _inject_claude_token(transport: Transport, token_path: str) -> None:
    path = Path(token_path).expanduser()
    if not path.exists():
        print(f"ERROR: Claude token not found: {path}", file=sys.stderr)
        raise SystemExit(1)

    token = path.read_text().strip()

    print("  Injecting Claude Code token...")
    transport.pipe(
        atomic_write_cmd("~/.config/vergil/claude.env", 0o600),
        f"export CLAUDE_CODE_OAUTH_TOKEN={token}\n",
    )

    source_cmd = (
        f'grep -qF "claude.env" ~/.bashrc 2>/dev/null'
        f" || echo '{_BASHRC_SOURCE_LINE}' >> ~/.bashrc"
    )
    transport.run("bash", "-c", source_cmd)

    credentials = json.dumps({"claudeAiOauth": {"accessToken": token}})
    transport.run("bash", "-c", "mkdir -p ~/.claude")
    transport.pipe(
        atomic_write_cmd("~/.claude/.credentials.json", 0o600),
        credentials + "\n",
    )

    onboarding = json.dumps({"hasCompletedOnboarding": True})
    transport.pipe(atomic_write_cmd("~/.claude.json", 0o644), onboarding + "\n")


_TRUSTED_AUTHORS_FILE = f"~/.config/vergil/{VM_FILE_NAME}"


def inject_trusted_authors(transport: Transport, authors: TrustedAuthors | None) -> None:
    """Deliver the host's trusted-authors configuration into the VM, or remove it.

    Writes ``~/.config/vergil/trusted-authors.toml`` (mode 600), the
    ``[trusted_authors]`` lists with the ``[orgs.<org>]`` tables, when
    *authors* is set. When the host has no ``[trusted_authors]`` stanza
    (*authors* is ``None``) the VM file is **deleted**, so
    ``vrg-trusted-authors`` in the VM fails loudly instead of trusting a stale
    list from an earlier delivery.
    """
    if authors is None:
        print("  Removing trusted-authors file (host has no [trusted_authors] stanza)...")
        transport.run("bash", "-c", f"rm -f {_TRUSTED_AUTHORS_FILE}")
        return
    print("  Injecting trusted authors...")
    transport.run("bash", "-c", "mkdir -p ~/.config/vergil")
    transport.pipe(
        atomic_write_cmd(_TRUSTED_AUTHORS_FILE, 0o600),
        render_vm_file(authors),
    )


_SHARED_PATHS_FILE = f"~/.config/vergil/{SHARED_PATHS_FILE_NAME}"


def inject_shared_paths(transport: Transport, shared_root: str | None, projects_dir: str) -> None:
    """Deliver the host's shared root and ``projects_dir`` into the VM.

    Writes ``~/.config/vergil/shared-paths.toml`` (mode 600) holding
    ``projects_dir`` and, when set, ``shared_root``, with a header comment naming
    its source. ``vergil_tooling.lib.shared_paths.load_shared_paths`` reads it
    in the VM, so no shared path is built from the guest's ``~``.
    """
    lines = [
        "# Delivered by vrg-vm from the host's identities.toml; do not edit.",
        f"projects_dir = {json.dumps(projects_dir, ensure_ascii=False)}",
    ]
    if shared_root is not None:
        lines.append(f"shared_root = {json.dumps(shared_root, ensure_ascii=False)}")
    print("  Injecting shared paths...")
    transport.run("bash", "-c", "mkdir -p ~/.config/vergil")
    transport.pipe(atomic_write_cmd(_SHARED_PATHS_FILE, 0o600), "\n".join(lines) + "\n")


_BASHRC_CONAN_SOURCE_LINE = "[ -f ~/.config/vergil/conan.env ] && . ~/.config/vergil/conan.env"


def _inject_conan_token(transport: Transport, token_path: str) -> None:
    """Inject the Conan audit provider token as an env file sourced from bashrc.

    Mirrors ``_inject_claude_token``: read the bare token from the host file,
    write ``export CONAN_AUDIT_PROVIDER_TOKEN_CONANCENTER=<token>`` into
    ``~/.config/vergil/conan.env`` (peer to ``claude.env``), and add an
    idempotent ``~/.bashrc`` source line so interactive shells pick it up. The
    token value is shell-quoted so any special characters survive the export.

    ``conan.env`` is the canonical copy: ``vrg-container-run`` parses it at the
    point of use (``lib/conan_token``), so the container gets the token under any
    shell (#2902). The bashrc line is only a convenience for running ``conan``
    by hand in an interactive bash; nothing in the tooling depends on it.
    """
    path = Path(token_path).expanduser()
    if not path.exists():
        print(f"ERROR: Conan audit token not found: {path}", file=sys.stderr)
        raise SystemExit(1)

    token = path.read_text().strip()

    print("  Injecting Conan audit token...")
    transport.pipe(
        atomic_write_cmd("~/.config/vergil/conan.env", 0o600),
        f"export CONAN_AUDIT_PROVIDER_TOKEN_CONANCENTER={shlex.quote(token)}\n",
    )

    source_cmd = (
        f'grep -qF "conan.env" ~/.bashrc 2>/dev/null'
        f" || echo '{_BASHRC_CONAN_SOURCE_LINE}' >> ~/.bashrc"
    )
    transport.run("bash", "-c", source_cmd)


_FORGE_TOKEN_FILE = "~/.config/vergil/forge-token"  # noqa: S105 - a path, not a secret
# The host's services-forge-origin, copied into the guest (the guest does not mount the host's
# ~/.config) so the forge client there reads the same origin file it reads on the host.
_FORGE_ORIGIN_FILE = "~/.config/vergil/services-forge-origin"
_GUEST_HOSTS = "/etc/hosts"
_HOSTS_BEGIN = "# vergil-services begin"
_HOSTS_END = "# vergil-services end"
_HOSTS_LINE = re.compile(r"^\S+ [a-z0-9.-]+\.home\.arpa$")
# Where fj v0.7.0 keeps its credentials (decision record 0001, FORGE_CAPABILITIES).
_FJ_KEYS_FILE = "~/.local/share/forgejo-cli/keys.json"
_HELPER_KEY = re.compile(r"^credential\.(http://[a-z0-9.-]+\.home\.arpa(?::[0-9]+)?/)\.helper$")


def _read_hosts_lines(hosts_file: Path) -> list[str] | None:
    """Return the validated lines of *hosts_file*, or ``None`` when it does not exist.

    Every non-blank line must be ``<address> <name>.home.arpa``; the first that
    is not exits 1 naming the line, before anything is written to a guest.
    """
    if not hosts_file.exists():
        return None
    lines = [line.strip() for line in hosts_file.read_text().splitlines() if line.strip()]
    for line in lines:
        if not _HOSTS_LINE.fullmatch(line):
            print(
                f"ERROR: {hosts_file}: line {line!r} is not '<address> <name>.home.arpa'",
                file=sys.stderr,
            )
            raise SystemExit(1)
    return lines


def _read_forge_token(token_path: str) -> str:
    """Return the forge token from its host file, which must exist and be mode 0600."""
    path = Path(token_path).expanduser()
    if not path.is_file():
        print(f"ERROR: forge token file not found: {path}", file=sys.stderr)
        raise SystemExit(1)
    mode = path.stat().st_mode & 0o777
    if mode != 0o600:
        print(
            f"ERROR: forge token file {path} is mode {mode:04o}; it must be 0600 "
            f"(chmod 600 {path})",
            file=sys.stderr,
        )
        raise SystemExit(1)
    token = path.read_text().strip()
    if not token:
        print(f"ERROR: forge token file {path} is empty", file=sys.stderr)
        raise SystemExit(1)
    return token


def _hosts_without_block(current: str) -> tuple[str, bool]:
    """Return *current* (an ``/etc/hosts``) without the services block, and whether it had one."""
    kept: list[str] = []
    inside = found = False
    for line in current.splitlines():
        if line == _HOSTS_BEGIN:
            inside = found = True
        elif inside and line == _HOSTS_END:
            inside = False
        elif not inside:
            kept.append(line)
    if inside:
        print(
            f"ERROR: the guest's {_GUEST_HOSTS} has '{_HOSTS_BEGIN}' with no '{_HOSTS_END}'; "
            "fix the file by hand",
            file=sys.stderr,
        )
        raise SystemExit(1)
    return "".join(f"{line}\n" for line in kept), found


def _write_guest_hosts(transport: Transport, content: str) -> None:
    command = f"sudo bash -c {shlex.quote(atomic_write_cmd(_GUEST_HOSTS, 0o644))}"
    transport.pipe(command, content)


def _set_hosts_block(transport: Transport, lines: list[str]) -> None:
    """Replace the guest's services block in ``/etc/hosts`` with *lines*, keeping the rest."""
    current = transport.run("cat", _GUEST_HOSTS).stdout
    base, _found = _hosts_without_block(current)
    block = "".join(f"{line}\n" for line in [_HOSTS_BEGIN, *lines, _HOSTS_END])
    _write_guest_hosts(transport, base + block)


def _git_global(transport: Transport, *args: str) -> str:
    """Run ``git config --global`` *args* in the guest as one shell word list."""
    command = shlex.join(["git", "config", "--global", *args])
    return transport.run("bash", "-c", command).stdout


def _fj_on_path(transport: Transport) -> bool:
    try:
        transport.run("bash", "-c", "command -v fj >/dev/null")
    except subprocess.CalledProcessError:
        return False
    return True


def _credential_helper(username: str) -> str:
    """The git credential helper line: prints the account and the token file's content."""
    return (
        f'!f() {{ test "$1" = get && echo username={username} '
        f"&& printf 'password=%s\\n' \"$(cat {_FORGE_TOKEN_FILE})\"; }}; f"
    )


def _fj_host(origin: str) -> str:
    """The forge's host and port as ``fj`` records it, from an origin with a trailing slash."""
    return origin.removeprefix("http://").rstrip("/")


def _set_git_helper(transport: Transport, origin: str, username: str) -> None:
    print("  Configuring git credential helper for the forge...")
    _git_global(transport, f"credential.{origin}.helper", _credential_helper(username))


def _set_fj_credential(transport: Transport, origin: str, token: str) -> None:
    """Give ``fj`` the token for the forge's origin only, on stdin (never an argument)."""
    if not _fj_on_path(transport):
        print(
            "WARNING: fj is not installed in this VM (it was built before the fj template); "
            "fj gets no credential. Rebuild it with 'vrg-vm rebuild'.",
            file=sys.stderr,
        )
        return
    print("  Giving fj the forge token...")
    command = f"fj auth add-token -H {shlex.quote(origin.rstrip('/'))}"
    try:
        transport.pipe(command, token + "\n")
    except subprocess.CalledProcessError as exc:
        print(
            f"ERROR: fj auth add-token failed for {origin} (exit status {exc.returncode})",
            file=sys.stderr,
        )
        raise SystemExit(1) from exc


def _leftover_helper_keys(transport: Transport) -> list[tuple[str, str]]:
    """Return the guest's git credential helper keys that name a ``*.home.arpa`` origin.

    Each is ``(key, origin)``. ``git config --get-regexp`` exits 1 for no match,
    which is fine here; any other exit raises.
    """
    out = transport.run(
        "bash", "-c", "git config --global --get-regexp '^credential[.]'; [ $? -le 1 ]"
    ).stdout
    found: list[tuple[str, str]] = []
    for line in out.splitlines():
        key = line.split(" ", 1)[0]
        match = _HELPER_KEY.fullmatch(key)
        if match is not None:
            found.append((key, match.group(1)))
    return found


def _leftover_origin(origin_file: Path) -> str | None:
    """The origin *origin_file* holds, or ``None`` when it is absent or not an origin."""
    try:
        text = origin_file.read_text().strip()
    except OSError:
        return None
    return text if forge_access.ORIGIN_PATTERN.fullmatch(text) else None


def _remove_forge_access(transport: Transport, origin_file: Path) -> list[str]:
    """Remove any forge access an earlier run left in the guest; return what was removed."""
    removed: list[str] = []
    origins: list[str] = []

    for key, origin in _leftover_helper_keys(transport):
        origins.append(origin)
        _git_global(transport, "--unset", key)
        removed.append(f"git credential helper {key}")

    known = _leftover_origin(origin_file)
    if known is not None and known not in origins:
        origins.append(known)
    for origin in origins:
        host = _fj_host(origin)
        # rc 1 is "not there" (no key file, or no entry); any other failure raises.
        probe = f"test -f {_FJ_KEYS_FILE} && grep -qF -- {shlex.quote(host)} {_FJ_KEYS_FILE}"
        try:
            transport.run("bash", "-c", probe)
        except subprocess.CalledProcessError as exc:
            if exc.returncode != 1:
                raise
            continue
        if not _fj_on_path(transport):
            print(
                f"WARNING: fj still holds a credential for {host} but is not on this VM's "
                "PATH; remove it with 'fj auth logout' or rebuild the VM",
                file=sys.stderr,
            )
            continue
        transport.run("fj", "auth", "logout", host)
        removed.append(f"fj credential for {host}")

    token_gone = transport.run(
        "bash",
        "-c",
        f'f={_FORGE_TOKEN_FILE}; if [ -e "$f" ]; then rm -f -- "$f" && echo removed; fi',
    ).stdout
    if token_gone.strip() == "removed":
        removed.append(f"token file {_FORGE_TOKEN_FILE}")

    origin_gone = transport.run(
        "bash",
        "-c",
        f'f={_FORGE_ORIGIN_FILE}; if [ -e "$f" ]; then rm -f -- "$f" && echo removed; fi',
    ).stdout
    if origin_gone.strip() == "removed":
        removed.append(f"origin file {_FORGE_ORIGIN_FILE}")

    base, found = _hosts_without_block(transport.run("cat", _GUEST_HOSTS).stdout)
    if found:
        _write_guest_hosts(transport, base)
        removed.append(f"{_GUEST_HOSTS} block '{_HOSTS_BEGIN}'")
    return removed


def inject_forge_access(
    transport: Transport,
    identity: Identity,
    hosts_file: Path,
    origin_file: Path,
    *,
    identity_name: str = "",
) -> None:
    """Give a forge identity's Lima VM the forge's hosts lines, token and ``fj`` credential.

    For an identity whose stanza sets ``forge_token_path`` (a forge identity):
    replaces the services block of the guest's ``/etc/hosts`` with the lines of
    *hosts_file* (when it exists; each must be ``<address> <name>.home.arpa``),
    writes the token to ``~/.config/vergil/forge-token`` (mode 0600) and the
    origin to ``~/.config/vergil/services-forge-origin`` (the forge client's
    inputs in the guest), sets a git credential helper scoped to the forge's
    origin, read from *origin_file*, and gives ``fj`` the same token for that
    origin. The helper and ``fj``'s credential serve plain git and ``fj`` in the
    guest; ``vrg-git`` and the marketplace clone carry their own per-call
    credential and do not depend on them. Everything is validated on the
    host before anything is written to the guest; a token file that is not mode
    0600, or an origin file that does not hold exactly the forge's origin, exits
    1 naming the file.

    For any other identity it configures nothing, prints one line saying the
    identity has no forge account, and removes any forge access an earlier run
    left, naming what it removed, so an identity whose forge settings are taken
    away holds none after its next start or session.

    Call it for a Lima VM only: a cloud box can never reach the forge and gets
    no forge access.
    """
    if not identity.forge_token_path:
        label = identity_name or identity.vm_instance
        print(f"  identity {label} has no forge account: no forge network, hosts lines or token")
        removed = _remove_forge_access(transport, origin_file)
        if removed:
            print(f"  Removed leftover forge access: {', '.join(removed)}")
        return

    hosts_lines = _read_hosts_lines(hosts_file)
    origin = forge_access.read_forge_origin(origin_file)
    token = _read_forge_token(identity.forge_token_path)

    if hosts_lines is None:
        print(
            f"WARNING: {hosts_file} not found; the VM's /etc/hosts gets no forge lines. "
            "Run the services host's 'up' first.",
            file=sys.stderr,
        )
    else:
        print("  Writing the forge hosts lines...")
        _set_hosts_block(transport, hosts_lines)

    print("  Injecting the forge token...")
    transport.run("bash", "-c", "mkdir -p ~/.config/vergil")
    transport.pipe(atomic_write_cmd(_FORGE_TOKEN_FILE, 0o600), token + "\n")
    transport.pipe(atomic_write_cmd(_FORGE_ORIGIN_FILE, 0o644), origin + "\n")
    _set_git_helper(transport, origin, identity.forge_username)
    _set_fj_credential(transport, origin, token)


def get_tooling_version(transport: Transport) -> str | None:
    """Return the uv-installed vergil-tooling version on the VM, or None.

    Every install is a uv tool install, so ``uv tool list`` is the one source.
    A failing ``uv tool list`` raises; ``None`` means no vergil-tooling tool.
    """
    result = transport.run(
        "bash",
        "-c",
        'export PATH="$HOME/.local/bin:$PATH" && uv tool list',
    )
    for line in result.stdout.splitlines():
        if line.startswith("vergil-tooling "):
            return line.split()[1]
    return None


def _install(transport: Transport, tag: str, *, from_forge: bool = False) -> None:
    """Install vergil-tooling for *tag* with uv, then remove the vergil packages.

    A release installs its resolved commit, a dev ref its git ref. With
    *from_forge*, *tag* is a ref of the forge's vergil-tooling, installed inside
    the guest with the guest's forge token (:func:`vm_packages.dev_install`). The
    packages, the vergil apt source, key and pin an old packaged install left are
    removed only after the uv install has passed its check (every install raises
    first).
    """
    if from_forge:
        vm_packages.dev_install(transport, tag, from_forge=True)
    elif vm_packages.classify_ref(tag) == "dev":
        vm_packages.dev_install(transport, tag)
    else:
        vm_packages.released_install(transport, tag)
    vm_packages.cleanup_packages(transport)


def _write_tag_file(transport: Transport, tag: str) -> None:
    transport.run("bash", "-c", f"mkdir -p $(dirname {_TOOLING_TAG_FILE})")
    transport.pipe(atomic_write_cmd(_TOOLING_TAG_FILE, 0o644), f"{tag}\n")


# The guest's /etc/environment PATH, as vergil-vm's
# templates/provision/15-environment.sh writes it: the user's ~/.local/bin first,
# then Ubuntu's default directories. pam_env reads the file into every SSH session,
# so a non-login remote command (a `limactl shell` command, `gcloud compute ssh
# --command`, `ssh <host> <cmd>`) finds the uv-installed vrg-* with no PATH
# prepend (#4742). Keep the text identical to vergil-vm's.
_ETC_ENVIRONMENT = "/etc/environment"
_LOGIN_PATH_DIRS = (
    "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/usr/games:/usr/local/games"
)

# Every in-guest vrg-* call that runs bare, with no PATH prepend, so depends on the
# /etc/environment PATH line above, as (source file, function) pairs. Lima runs them
# through `limactl shell`, the cloud backends through ssh (IAP or plain); each is a
# non-login command. A static test keeps this list complete: a new bare call fails
# it until it is added here (#4742).
BARE_GUEST_CALLS: frozenset[tuple[str, str]] = frozenset(
    {
        # `vrg-vm list`: a running Lima VM's session roster (limactl shell).
        ("bin/vrg_vm.py", "_vm_active_sessions"),
        # `vrg-vm list`: an off-platform box's session roster (IAP or ssh).
        ("bin/vrg_vm.py", "_off_platform_active_sessions"),
        # `vrg-vm session`: the session resolver, on every transport.
        ("bin/vrg_vm.py", "_session_inner"),
        # The post-install check itself.
        ("lib/vm_guest.py", "check_tooling"),
    }
)


def _ensure_login_path_script(env_file: str) -> str:
    """The guest script that puts the PATH line in *env_file*; prints changed or unchanged."""
    env = shlex.quote(env_file)
    return "\n".join(
        [
            "set -eu",
            f'line="PATH=\\"$HOME/.local/bin:{_LOGIN_PATH_DIRS}\\""',
            f'if grep -qxF -- "$line" {env} 2>/dev/null; then echo unchanged; exit 0; fi',
            f"if grep -q '^PATH=' {env} 2>/dev/null; then",
            f'  sudo sed -i "s|^PATH=.*|$line|" {env}',
            "else",
            f"  printf '%s\\n' \"$line\" | sudo tee -a {env} >/dev/null",
            "fi",
            f'grep -qxF -- "$line" {env} || '
            f'{{ echo "ERROR: {env_file} still lacks $line" >&2; exit 1; }}',
            "echo changed",
        ]
    )


def ensure_login_path(transport: Transport) -> bool:
    """Put ``~/.local/bin`` first on the guest's ``/etc/environment`` PATH.

    Writes the same PATH line as vergil-vm's ``15-environment.sh``, replacing any
    other PATH line, or adding one when there is none. Returns True when it changed
    the file. pam_env reads the file once per SSH session, so a connection opened
    before the change still has the old PATH: the caller reconnects before a bare
    command relies on it (vergil-vm#110).
    """
    env_file = _ETC_ENVIRONMENT
    answer = transport.run("bash", "-c", _ensure_login_path_script(env_file)).stdout.strip()
    if answer == "changed":
        print(f"  Put ~/.local/bin on PATH in {env_file}")
        return True
    if answer == "unchanged":
        return False
    msg = f"unexpected answer from the {env_file} PATH update: {answer!r}"
    raise RuntimeError(msg)


def check_tooling(transport: Transport) -> None:
    """Run ``vrg-whoami --mode`` bare, as a non-login remote command; raise if it fails.

    No PATH prepend: it tests the /etc/environment guarantee itself, the PATH every
    bare in-guest call (:data:`BARE_GUEST_CALLS`) depends on. Run it on a session
    opened after that PATH was written.
    """
    try:
        transport.run("vrg-whoami", "--mode")
    except subprocess.CalledProcessError:
        print(
            "ERROR: a bare non-login 'vrg-whoami --mode' failed in the VM: "
            f"~/.local/bin is not on its PATH; check the PATH line in {_ETC_ENVIRONMENT}",
            file=sys.stderr,
        )
        raise


def install_tooling(transport: Transport, tag: str, *, from_forge: str | None = None) -> None:
    """Install vergil-tooling inside the VM, put it on the login PATH, and record the tag.

    With *from_forge* (a ref of the forge's vergil-tooling) the install is that
    ref from the forge, run inside the guest; the tag recorded is still *tag*, the
    release, so a later plain ``vrg-vm update`` returns to it.

    The bare check is the caller's, on a fresh session: ``vrg-vm create`` runs it
    after its ``cycle-ssh`` stage (Lima) or after closing its connection (cloud),
    never over the session opened before provisioning.
    """
    if from_forge:
        print(f"  Installing vergil-tooling from the forge ({from_forge})...")
        _install(transport, from_forge, from_forge=True)
    else:
        print(f"  Installing vergil-tooling ({tag})...")
        _install(transport, tag)
    ensure_login_path(transport)
    _write_tag_file(transport, tag)


def update_tooling(
    transport: Transport,
    tag: str | None = None,
    *,
    fallback_tag: str = "",
    from_forge: str | None = None,
) -> None:
    """Reinstall or upgrade vergil-tooling inside the VM.

    Uses *tag* if given, otherwise reads the tag from the marker file
    written by ``install_tooling``.  Falls back to *fallback_tag* when
    no marker exists (pre-existing VMs created before marker support).

    An explicit *tag* is treated as a temporary override and is not
    persisted to the marker file, so a later plain update returns to the
    persisted (identity) version — which, for a release version, installs
    that release over any dev install and clears its dev-ref marker.

    *from_forge*, a ref of the forge's vergil-tooling, is such an override too:
    the install is that ref from the forge, run inside the guest with the
    guest's forge token, and nothing is persisted. It replaces *tag*, so giving
    both raises :class:`ValueError`.

    It then puts ``~/.local/bin`` on the guest's login PATH, reconnecting when
    that changed it, and runs the bare check (#4742).
    """
    if from_forge and tag is not None:
        msg = "an update takes a tag or a forge ref, not both"
        raise ValueError(msg)
    explicit = tag is not None or bool(from_forge)
    if from_forge:
        tag = from_forge
    elif tag is None:
        result = transport.run("bash", "-c", f"cat {_TOOLING_TAG_FILE} 2>/dev/null || true")
        tag = result.stdout.strip() or fallback_tag
    if not tag:
        print("ERROR: no tooling tag found — run 'vrg-vm create' first", file=sys.stderr)
        raise SystemExit(1)
    if from_forge:
        print(f"  Updating vergil-tooling from the forge ({tag})...")
    else:
        print(f"  Updating vergil-tooling ({tag})...")
    _install(transport, tag, from_forge=bool(from_forge))
    if ensure_login_path(transport):
        # The open connection still has the old PATH: reconnect, so the check
        # runs on a session that reads the new one.
        transport.close()
    check_tooling(transport)
    if not explicit:
        _write_tag_file(transport, tag)


# Answers whether the box's installed vrg-container-cache can prune, with one token
# on stdout and exit 0 in every case: a box on a release older than the prune
# subcommand (#3481) is expected, not an error, so it must be told apart from a
# prune that ran and failed. `prune --help` exits before the command needs a
# container runtime or a repo set.
_PRUNE_PROBE = (
    'export PATH="$HOME/.local/bin:/usr/local/bin:$PATH"; '
    "if ! command -v vrg-container-cache >/dev/null 2>&1; then echo absent; "
    "elif vrg-container-cache prune --help >/dev/null 2>&1; then echo ok; "
    "else echo no-prune; fi"
)


def _print_indented(text: str, *, err: bool = False) -> None:
    for line in text.splitlines():
        print(f"    {line}" if line else "", file=sys.stderr if err else sys.stdout)


def prune_cache_images(transport: Transport, roots: list[str] | None = None) -> bool:
    """Remove the box's cached images of finished branches; report, never raise.

    Runs the box's own installed ``vrg-container-cache prune --apply`` (#3604), so
    it is the freshly updated version that decides. *roots* become ``--root``
    arguments; ``None`` keeps the box's platform default repo set. A Lima box
    needs them: its default is derived from the current checkout, and the
    transport runs from ``/tmp``.

    Best-effort by contract: the prune is housekeeping riding on an update, so
    a failure is printed loudly (the command's own output and the exit) and
    reported by returning ``False``, never raised into the update. A box whose
    tooling has no ``prune`` yet is reported plainly and skipped.
    """
    print("  Pruning cached images of finished branches...")
    try:
        answer = transport.run("bash", "-c", _PRUNE_PROBE).stdout.strip()
    except (subprocess.CalledProcessError, TransportTimeoutError) as exc:
        print(
            f"ERROR: cache prune skipped: could not check the box's vrg-container-cache "
            f"({_failure_reason(exc)}). The update itself is unaffected.",
            file=sys.stderr,
        )
        return False
    if answer != "ok":
        reasons = {
            "absent": "vrg-container-cache is not installed in the box",
            "no-prune": (
                "the box's vrg-container-cache has no 'prune' subcommand "
                "(its vergil-tooling predates it)"
            ),
        }
        reason = reasons.get(answer, f"unexpected probe output {answer!r}")
        print(f"WARNING: cache prune skipped: {reason}.", file=sys.stderr)
        return False

    root_args = "".join(f" --root {shlex.quote(r)}" for r in roots or [])
    cmd = f"{_PLUGIN_PATH_EXPORT} && vrg-container-cache prune --apply{root_args}"
    try:
        result = transport.run("bash", "-c", cmd)
    except (subprocess.CalledProcessError, TransportTimeoutError) as exc:
        if isinstance(exc, subprocess.CalledProcessError) and exc.stdout:
            _print_indented(exc.stdout, err=True)
        print(
            f"ERROR: cache prune failed in the box ({_failure_reason(exc)}). The update "
            "itself is unaffected; run 'vrg-container-cache prune' in the box to "
            "investigate.",
            file=sys.stderr,
        )
        return False
    _print_indented(result.stdout)
    return True


def _failure_reason(exc: subprocess.CalledProcessError | TransportTimeoutError) -> str:
    if isinstance(exc, subprocess.CalledProcessError):
        return f"exit status {exc.returncode}"
    return f"timed out after {exc.timeout:.0f}s"


# Prepended to every in-guest `claude` invocation. claude itself is on the base
# PATH (/usr/bin/claude, from apt node + `npm install -g`), but exporting PATH
# explicitly — exactly as update_tooling does — keeps resolution independent of
# the interactive environment. The guest's login shell is zsh (vergil-vm `chsh -s
# /bin/zsh`), configured via ~/.zshenv / /etc/environment, so a bash login shell
# would source none of its config; a non-login `bash -c` with an explicit PATH
# avoids depending on any of that.
_PLUGIN_PATH_EXPORT = 'export PATH="$HOME/.local/bin:/usr/local/bin:$PATH"'


_GUEST_SETTINGS = "~/.claude/settings.json"

# The in-guest read of _GUEST_SETTINGS. Like read_fingerprint's, it masks every
# file condition into a zero exit, here with a status line ("missing",
# "unreadable", or "ok" followed by the content), so a non-zero exit of the
# round-trip can only be the transport failing to reach the VM (#3990).
_READ_GUEST_SETTINGS = (
    'f="$HOME/.claude/settings.json"; '
    'if [ ! -e "$f" ]; then echo missing; '
    'elif content=$(cat "$f" 2>/dev/null); then printf \'ok\\n%s\\n\' "$content"; '
    "else echo unreadable; fi"
)


def _read_guest_settings(transport: Transport) -> dict[str, Any]:
    """Return the guest ``~/.claude/settings.json`` as a dict.

    The file is required: ``vrg-vm`` copies the host's in before every
    refresh, so a missing, unreadable or invalid one means something is
    broken, never "nothing declared" (spec §6 of epic
    vergil-project/.github#760).

    Raises:
        VmUnreachableError: (a ``RuntimeError``) the VM could not be reached,
            so the file was never looked at. The message names the file.
        RuntimeError: the file is missing or cannot be read. The message
            names the file and which of the two it is.
        claude_marketplace.MarketplaceError: (a ``RuntimeError``) the file is
            not valid JSON or not a JSON object. The message names the file.
    """
    try:
        result = transport.run("bash", "-c", _READ_GUEST_SETTINGS)
    except subprocess.CalledProcessError as exc:
        msg = (
            f"cannot read the guest {_GUEST_SETTINGS}: the VM could not be reached "
            f"({_failure_reason(exc)})"
        )
        raise VmUnreachableError(msg) from exc
    status, _, content = result.stdout.partition("\n")
    if status == "missing":
        msg = f"the guest {_GUEST_SETTINGS} is missing"
        raise RuntimeError(msg)
    if status == "unreadable":
        msg = f"the guest {_GUEST_SETTINGS} exists but cannot be read"
        raise RuntimeError(msg)
    if status != "ok":
        msg = f"cannot read the guest {_GUEST_SETTINGS}: unexpected output {status!r}"
        raise RuntimeError(msg)
    return claude_marketplace.parse_settings(content, f"the guest {_GUEST_SETTINGS}")


def update_plugins(transport: Transport) -> None:
    """Refresh and verify the Claude Code plugins inside the guest.

    Plugins are installed guest-locally from their GitHub marketplaces (declared
    in the copied settings.json); they are deliberately not shared from the host
    (see docs/site/docs/guides/agent-vm-claude-share-set.md).

    Runs the shared refresh (:func:`claude_marketplace.refresh`), the same
    sequence ``vrg-host plugins`` runs on the host: re-add each declared
    marketplace at its declared ref, update each of them by name, update every
    install of an enabled plugin at its own scope and install any enabled id
    that is missing, then verify each declared marketplace is registered at its
    declared repo and ref. Transport-generic (#1812): the same refresh runs over
    a local Lima instance or a remote off-platform box.

    Raises:
        VmUnreachableError: (a ``RuntimeError``) the VM could not be reached
            to read the guest settings.json.
        RuntimeError: the guest settings.json is missing, unreadable or
            invalid, or any step or the verification failed. The message names
            every failure, including those collected before a ``list --json``
            step raised (then a ``MarketplaceError``,
            vergil-project/vergil-tooling#3989).
        subprocess.CalledProcessError: a ``list --json`` command failed before
            any other step had failed.
    """
    print("  Refreshing Claude plugins...")
    settings = _read_guest_settings(transport)
    failures = claude_marketplace.refresh(transport.run, settings, _PLUGIN_PATH_EXPORT, guest=True)
    if failures:
        msg = f"plugin refresh failed: {', '.join(failures)}"
        print(f"ERROR: {msg}", file=sys.stderr)
        raise RuntimeError(msg)


# The guest modes of the copied files. The guest CLAUDE.md is a read-only copy
# of the host's on every transport (epic vergil-project/.github#760, spec §6);
# settings.json stays writable, because provisioning and the Claude runtime both
# write it.
_CLAUDE_MD_MODE = 0o444
_SETTINGS_MODE = 0o644
# The status line script must be executable, so Claude Code can run it.
_STATUSLINE_MODE = 0o755


def _read_host_file(source: Path) -> str:
    try:
        return source.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        msg = f"cannot read the host {source}: {exc}"
        raise RuntimeError(msg) from exc


def copy_claude_config(transport: Transport, claude_dir: Path) -> None:
    """Copy CLAUDE.md, statusline.sh and settings.json from host into the VM.

    The sole owner of the guest ``~/.claude/CLAUDE.md`` file mode: the copy
    writes it read-only (mode 444), on Lima as well as cloud, so every path that
    copies it (start, rebuild, session, cloud create, update) leaves it
    read-only. When the host has no ``CLAUDE.md``, any guest copy is removed, so
    the guest never keeps one the host does not have. The mode is a guard that
    makes an accidental write fail loudly; it is not a security boundary, since
    the guest user owns the file.

    The guest ``~/.claude/statusline.sh`` is copied the same way, with mode 755
    so Claude Code can run it, because the copied ``settings.json`` points its
    status line at it. When the host has no ``statusline.sh``, any guest copy is
    removed.

    Each file is written atomically (#3987): to a temp file in ``~/.claude``,
    given its final mode, then renamed into place (see
    :func:`~vergil_tooling.lib.atomic_write.atomic_write_cmd`). A concurrent
    reader never sees an empty or partial file, and a failed copy raises and
    leaves the existing file as it was. The rename needs only the directory to
    be writable, so a copy locked by an earlier run is replaced without
    reopening it (#2436).

    The host ``settings.json`` is required on every path (#3988): it is the
    single authority for the guest copy, which the plugin refresh reads. A
    missing host file is an error naming it, never a skip that would leave an
    earlier guest copy in place, and the text copied is first parsed and
    shape-checked as the refresh will read it. That provisioning writes an
    initial guest copy does not change this. Both host files are read, and the
    settings checked, before anything is written to the guest, so a refused copy
    leaves the guest as it was.

    Raises:
        RuntimeError: the host settings.json is missing or unusable, or a host
            file cannot be read.
        subprocess.CalledProcessError: a guest command failed, such as a copy
            that could not be written; the guest file it targeted is unchanged.
    """
    settings = claude_dir / "settings.json"
    if not settings.is_file():
        msg = (
            f"the host {settings} is missing; it is required, because it is the "
            "only source of the VM's copy, which the plugin refresh reads"
        )
        raise RuntimeError(msg)
    settings_content = _read_host_file(settings)
    # Check the exact text that is piped, as the refresh will read it, so a host
    # file changed since the check above is never copied unchecked.
    try:
        claude_marketplace.validate_settings(
            claude_marketplace.parse_settings(settings_content, f"the host {settings}")
        )
    except claude_marketplace.MarketplaceError as exc:
        msg = f"the host {settings} is unusable: {exc}"
        raise RuntimeError(msg) from exc
    claude_md = claude_dir / "CLAUDE.md"
    claude_md_content = _read_host_file(claude_md) if claude_md.exists() else None
    statusline = claude_dir / "statusline.sh"
    statusline_content = _read_host_file(statusline) if statusline.exists() else None

    transport.run("bash", "-c", "mkdir -p ~/.claude")
    if claude_md_content is None:
        # The guest keeps no CLAUDE.md the host lacks.
        transport.run("bash", "-c", "rm -f ~/.claude/CLAUDE.md")
    else:
        transport.pipe(atomic_write_cmd("~/.claude/CLAUDE.md", _CLAUDE_MD_MODE), claude_md_content)
    if statusline_content is None:
        # The guest keeps no statusline.sh the host lacks.
        transport.run("bash", "-c", "rm -f ~/.claude/statusline.sh")
    else:
        transport.pipe(
            atomic_write_cmd("~/.claude/statusline.sh", _STATUSLINE_MODE), statusline_content
        )
    transport.pipe(atomic_write_cmd("~/.claude/settings.json", _SETTINGS_MODE), settings_content)


# The agent-VM ~/.claude share set. See
# docs/site/docs/guides/agent-vm-claude-share-set.md for the full model.
#
# projects/ -> durable, host-shared transcript store. Resume-after-rebuild
#   reads these, so a conversation survives a VM rebuild (the data lives on
#   the host). Append-only writes, which work fine through the virtiofs mount.
# skills/   -> read-only reference mount.
# sessions/ -> NOT shared; see _CLAUDE_UNLINK_DIRS below. It is a disposable
#   VM-local roster (pid->session), regenerated each run. Resume does NOT
#   depend on it, so keeping it VM-local does not break resume.
# plugins/  -> NOT shared; kept current VM-locally via update_plugins (each VM
#   installs/refreshes from the GitHub marketplaces declared in the copied
#   settings.json). Sharing the host's materialized checkout across the
#   macOS/Linux boundary would be fragile and is unnecessary.
_CLAUDE_LINK_DIRS = ("projects", "skills")

# Subdirs that must NOT be symlinked onto the host mount and must stay
# VM-local. Claude writes the sessions roster atomically (temp file in the
# VM-local tmpdir, then rename() onto the target). Renaming across filesystems
# (VM-local ext -> virtiofs mount) fails with EXDEV, so the roster write
# silently fails and no file is ever produced. The roster is also per-platform
# (pids only mean anything on the owning machine), so there is no value in
# sharing it. We instead read each VM's local roster over the transport for
# session detection. See vergil-tooling #1301 and vergil-vm #73.
_CLAUDE_UNLINK_DIRS = ("sessions",)


def link_claude_dirs(transport: Transport, claude_dir: Path) -> None:
    """Point selected VM ~/.claude subdirs at the path-preserved host mounts.

    The .claude/{projects,skills} mounts are path-preserved
    (mountPoint == host location), but the VM's HOME differs from the host's,
    so Claude inside the VM reads ~/.claude/... instead of the mounted host
    path. Symlink those subdirs so they are shared with the host and survive
    VM rebuilds. Idempotent; an existing non-empty real directory is left in
    place with a warning rather than clobbered.

    sessions/ is deliberately left VM-local (see _CLAUDE_UNLINK_DIRS): a
    symlink onto the virtiofs mount breaks Claude's atomic roster write with
    EXDEV. Any pre-existing sessions/ symlink (from an older build) is removed
    so Claude recreates a real local directory; removing the symlink does not
    touch the host target's contents.
    """
    if not claude_dir.is_dir():
        return
    parts = ["mkdir -p ~/.claude"]
    for sub in _CLAUDE_LINK_DIRS:
        target = shlex.quote(str(claude_dir / sub))
        link = f'"$HOME/.claude/{sub}"'
        parts.append(
            f"if [ -L {link} ] || [ ! -e {link} ]; then ln -sfn {target} {link}; "
            f'elif [ -d {link} ] && [ -z "$(ls -A {link})" ]; then '
            f"rmdir {link} && ln -s {target} {link}; "
            f'else echo "WARNING: ~/.claude/{sub} exists and is not empty;'
            f' not linking" >&2; fi'
        )
    for sub in _CLAUDE_UNLINK_DIRS:
        link = f'"$HOME/.claude/{sub}"'
        parts.append(f"if [ -L {link} ]; then rm -f {link}; fi")
    transport.run("bash", "-c", " ; ".join(parts))


_FINGERPRINT_PATH = "/etc/vergil/vm-spec.fingerprint"


class VmUnreachableError(RuntimeError):
    """Raised when the shell transport to a VM fails (e.g. SSH connection
    refused) — the VM could not be contacted at all.

    Distinct from an absent spec marker or guest settings.json: an unreachable
    VM says nothing about whether a file is there, nor about
    whether its spec drifted, so callers must not collapse this into the
    "needs-rebuild" signal. Doing so misreports a reachability failure as spec
    drift and tells the user to rebuild a VM that may just be mid-boot or wedged.
    """


def read_fingerprint(transport: Transport) -> str | None:
    """Return the spec fingerprint stamped into the VM, or None if the marker is absent.

    The in-guest read is masked (``cat ... 2>/dev/null || true``) so a missing
    marker yields empty stdout from a zero exit rather than a non-zero exit. Any
    remaining failure of the shell round-trip is therefore unambiguously a
    transport failure (the VM is unreachable), which is raised as
    ``VmUnreachableError`` instead of being collapsed into None — an unreachable
    VM is not a drifted VM.
    """
    try:
        result = transport.run("bash", "-c", f"cat {_FINGERPRINT_PATH} 2>/dev/null || true")
    except subprocess.CalledProcessError as exc:
        raise VmUnreachableError from exc
    value = result.stdout.strip()
    return value or None


_FINGERPRINT_HEX_RE = re.compile(r"^[0-9a-f]{64}$")


def stamp_fingerprint(transport: Transport, fingerprint: str) -> None:
    """Rewrite the VM's stamped spec fingerprint, the marker create stamps.

    Used only by ``vrg-vm grow-disk`` once a grown disk leaves the composed spec
    matching the VM again. *fingerprint* must be a SHA-256 hex digest (what
    ``spec_fingerprint`` returns); anything else raises ValueError before the VM
    is touched. A failed write raises ``CalledProcessError``.
    """
    if not _FINGERPRINT_HEX_RE.fullmatch(fingerprint):
        msg = f"not a spec fingerprint (64 lowercase hex digits): {fingerprint!r}"
        raise ValueError(msg)
    transport.run(
        "bash",
        "-c",
        f"printf '%s\\n' {fingerprint} | sudo tee {_FINGERPRINT_PATH} >/dev/null",
    )


def root_fs_bytes(transport: Transport) -> int:
    """Return the size in bytes of the guest's root filesystem (``df -B1 /``).

    Raises ``CalledProcessError`` when the shell round-trip fails and
    ValueError when ``df`` prints no size.
    """
    result = transport.run("df", "-B1", "--output=size", "/")
    lines = result.stdout.split()
    if len(lines) < 2 or not lines[-1].isdigit():  # noqa: PLR2004 - header + value
        msg = f"cannot read the root filesystem size from df: {result.stdout!r}"
        raise ValueError(msg)
    return int(lines[-1])


def vm_spec_status(transport: Transport, expected_fingerprint: str) -> str:
    """Compare the VM's stamped fingerprint to the freshly composed one.

    Returns 'ok' on match, 'needs-rebuild' on drift (including a missing marker on a
    box that should carry one), and 'unreachable' when the VM cannot be contacted
    over the shell transport. 'unreachable' is deliberately *not* drift: the
    spec was never read, so the caller must remediate reachability, not rebuild.
    """
    try:
        actual = read_fingerprint(transport)
    except VmUnreachableError:
        return "unreachable"
    return "ok" if actual == expected_fingerprint else "needs-rebuild"


# In-VM classifier: count agent vs human login sessions by walking each logind user
# tty/pty session's process subtree for `claude`. Direct counts, no subtraction.
_OCCUPANCY_SCRIPT = r"""
set -u
has_claude() {
  local pids="$1" p comm next
  while [ -n "$pids" ]; do
    next=""
    for p in $pids; do
      comm=$(cat "/proc/$p/comm" 2>/dev/null || echo "")
      [ "$comm" = "claude" ] && return 0
      next="$next $(pgrep -P "$p" 2>/dev/null || true)"
    done
    pids="$next"
  done
  return 1
}
agents=0; humans=0
for s in $(loginctl list-sessions --no-legend 2>/dev/null | awk '{print $1}'); do
  cls=$(loginctl show-session "$s" -p Class --value 2>/dev/null || echo "")
  typ=$(loginctl show-session "$s" -p Type --value 2>/dev/null || echo "")
  [ "$cls" = "user" ] || continue
  case "$typ" in tty|pty) ;; *) continue ;; esac
  leader=$(loginctl show-session "$s" -p Leader --value 2>/dev/null || echo "")
  [ -n "$leader" ] || continue
  if has_claude "$leader"; then agents=$((agents+1)); else humans=$((humans+1)); fi
done
echo "agents=$agents humans=$humans"
"""

_OCCUPANCY_RE = re.compile(r"agents=(\d+)\s+humans=(\d+)")

# Appended to the occupancy script so one shell round-trip yields both values.
# Failure to read the marker is masked in-script: an absent fingerprint is the
# empty string, matching read_fingerprint's absent/unreadable -> None contract.
_FINGERPRINT_PROBE = f'\necho "fingerprint=$(cat {_FINGERPRINT_PATH} 2>/dev/null || true)"\n'

_FINGERPRINT_RE = re.compile(r"^fingerprint=(.*)$", re.MULTILINE)


class ProbeError(RuntimeError):
    """A running VM's occupancy probe failed to run or returned unparseable output.

    Raised rather than read as zero sessions: an occupied VM whose probe
    failed must never be shown as unoccupied (GHSA-ch78-r3p7-2wmx). Callers
    probing many VMs catch it per VM.
    """


def vm_probe(transport: Transport, *, fingerprint: bool = False) -> tuple[int, int, str | None]:
    """Probe a running VM in a single shell round-trip.

    Returns (agents, humans, fingerprint). Raises :class:`ProbeError` when
    the probe fails to run (a non-zero exit or a timeout) or its output has
    no occupancy line. The fingerprint is read in the same invocation when
    requested and is None when not requested, absent, or unreadable,
    matching read_fingerprint.
    """
    script = _OCCUPANCY_SCRIPT + _FINGERPRINT_PROBE if fingerprint else _OCCUPANCY_SCRIPT
    try:
        result = transport.run("bash", "-c", script)
    except (subprocess.CalledProcessError, TransportTimeoutError) as exc:
        msg = f"the occupancy probe failed to run ({_failure_reason(exc)})"
        raise ProbeError(msg) from exc
    match = _OCCUPANCY_RE.search(result.stdout)
    if match is None:
        msg = f"the occupancy probe returned no occupancy line: {result.stdout.strip()[:200]!r}"
        raise ProbeError(msg)
    agents, humans = int(match.group(1)), int(match.group(2))
    stamped: str | None = None
    if fingerprint:
        fp_match = _FINGERPRINT_RE.search(result.stdout)
        if fp_match:
            fingerprint_text: str = fp_match.group(1)
            stamped = fingerprint_text.strip() or None
    return agents, humans, stamped


def vm_occupancy(transport: Transport) -> tuple[int, int]:
    """Return (agents, humans) for a running VM by process-tree classification.

    Agents are login sessions whose subtree roots `claude`; humans are interactive
    user tty/pty sessions that are not agent-hosting. Raises :class:`ProbeError`
    on a run or parse failure rather than guessing.
    """
    agents, humans, _ = vm_probe(transport)
    return (agents, humans)
