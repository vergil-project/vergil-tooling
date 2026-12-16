"""Off-platform (cloud) VM backend: tofu two-state lifecycle + IAP transport."""

from __future__ import annotations

import contextlib
import hashlib
import ipaddress
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from vergil_tooling.lib import forge_fetch, progress
from vergil_tooling.lib.forgejo.client import ForgeCredentialError
from vergil_tooling.lib.vm_provider import (
    FALLBACK_SHAPES,  # noqa: F401 — re-exported; tests import from vm_cloud
    NESTED_VIRT_FAMILIES,  # noqa: F401 — re-exported; tests import from vm_cloud
    GcpStrategy,
    strategy_for,
)
from vergil_tooling.lib.vm_spec import spec_fingerprint, state_slug, validate_provision_values

if TYPE_CHECKING:
    from vergil_tooling.lib.identity import Identity
    from vergil_tooling.lib.vm_provider import Provider
    from vergil_tooling.lib.vm_spec import ComposedSpec
    from vergil_tooling.lib.vm_transport import Transport


def _slug(value: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return s or "x"


def cloud_resource_name(slug: str) -> str:
    """Deterministic short RFC1035 name 'vrg-<first 12 hex of sha256(slug)>' (16 chars).

    The four-segment slug overflows GCP's 63-char limit, so the readable slug keys
    the state path / labels while cloud resources take this opaque hash. Identity is
    carried in labels (which `list` and `tofu import` read), never in the name.
    """
    digest = hashlib.sha256(slug.encode()).hexdigest()[:12]
    return f"vrg-{digest}"


def cloud_labels(identity: str, org: str, repo: str, name: str | None = None) -> dict[str, str]:
    """Structured labels for label-based recovery (independent of the hashed name)."""
    labels = {
        "vergil-identity": _slug(identity),
        "vergil-org": _slug(org),
        "vergil-repo": _slug(repo),
    }
    if name:
        labels["vergil-instance"] = _slug(name)
    return labels


# GitHub auto-generates a source archive for any tag at this URL — a single
# unauthenticated GET, no git/clone/checkout (the cloud analog of the raw agent.yaml
# fetch). The version lives ONLY in the tag here: a versioned *release asset* would
# embed the version in both the path segment and the filename, and `v2.1` is a moving
# git tag (not a release), so there is no release coordinate to fetch. The moving tag
# tracks the latest 2.1.x, so the archive always reflects the current opentofu/ tree.
_MODULES_URL = "https://github.com/vergil-project/vergil-vm/archive/refs/tags/{tag}.tar.gz"
_TAG_RE = re.compile(r"^v\d+\.\d+(\.\d+)?$")


def fetch_modules(tag: str, *, from_forge: str | None = None) -> Path:
    """Download the vergil-vm OpenTofu modules at *tag* and return their modules root.

    Fetches GitHub's source archive for the tag. The archive roots at
    ``vergil-vm-<ref>/`` (GitHub strips the leading ``v``), so the modules live under
    ``vergil-vm-<ref>/opentofu/modules`` — found via a single-segment glob rather than
    a fixed root.

    With *from_forge*, a ref of the forge's vergil-vm, the archive is that ref's
    ``.tar.gz`` from the forge's API, read with the human's forge credential
    (epic vergil-project/.github#2172, task 7); *tag* is then unused. The forge's
    archive roots at one directory too, so the same glob finds the modules.
    """
    if from_forge is None and not _TAG_RE.fullmatch(tag):
        print(f"ERROR: invalid module tag '{tag}' (expected vN.N or vN.N.N)", file=sys.stderr)
        raise SystemExit(1)
    url = (
        f"the forge's archive of {forge_fetch.VM_REPO} at {from_forge!r}"
        if from_forge is not None
        else _MODULES_URL.format(tag=tag)
    )
    tmp = Path(tempfile.mkdtemp(prefix="vergil-modules-"))
    archive = tmp / "modules.tar.gz"
    try:
        if from_forge is not None:
            archive.write_bytes(forge_fetch.fetch_archive(forge_fetch.VM_REPO, from_forge))
        else:
            with urllib.request.urlopen(url) as resp:  # noqa: S310
                archive.write_bytes(resp.read())
        with tarfile.open(archive) as tar:
            tar.extractall(tmp, filter="data")  # noqa: S202
    except (
        urllib.error.URLError,
        tarfile.TarError,
        OSError,
        forge_fetch.ForgeFetchError,
        ForgeCredentialError,
    ) as exc:
        print(f"ERROR: failed to fetch modules from {url}: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    matches = sorted(tmp.glob("*/opentofu/modules"))
    if not matches:
        print(f"ERROR: archive missing */opentofu/modules ({url})", file=sys.stderr)
        raise SystemExit(1)
    return matches[0]


# Optional spec fields threaded to the VM module as a tofu variable of the same name,
# mapped to the first vergil-vm release whose modules declare it. A host may still
# resolve an older module tag, and tofu only WARNS about an undeclared variable in a
# -var-file, so passing one to an older module would silently drop it (e.g. create
# the default disk despite boot_disk_type = "pd-ssd") — hence the explicit check.
_OPTIONAL_VM_VARS = {"boot_disk_type": "v2.1.42"}  # vergil-vm#312 / vergil-tooling #3056


def _module_declares(module_dir: Path, variable: str) -> bool:
    """True when any ``*.tf`` file in *module_dir* declares ``variable "<variable>"``."""
    pattern = re.compile(rf'^\s*variable\s+"{re.escape(variable)}"', re.MULTILINE)
    return any(pattern.search(tf.read_text(encoding="utf-8")) for tf in module_dir.glob("*.tf"))


class ModuleCompatError(RuntimeError):
    """The fetched vergil-vm modules cannot honour a field the composed spec sets."""


def require_module_support(modules_root: Path, spec: ComposedSpec, tag: str) -> None:
    """Raise :class:`ModuleCompatError` when the fetched ``vm`` module lacks an optional var.

    The module tag comes from ``identities.toml`` (``vergil-vm``, else ``vergil``) or
    ``--tag``, independently of this tooling release, so a spec can set a field (e.g.
    ``boot_disk_type``) that the resolved vergil-vm tag predates. Checking the fetched
    module's own variable declarations — rather than comparing version numbers — stays
    correct for moving tags (``v2.1``) and pinned ones alike. The message is the
    exception text, so a pipeline stage's failure summary carries the remedy.
    """
    module_dir = modules_root / spec.provider / "vm"
    for variable, since in _OPTIONAL_VM_VARS.items():
        if getattr(spec, variable) and not _module_declares(module_dir, variable):
            msg = (
                f"[vm] {variable} is set, but the vergil-vm modules at tag '{tag}' predate "
                f"it (the {spec.provider}/vm module declares no '{variable}' variable; it "
                f"first ships in vergil-vm {since}). Point the module tag at that release "
                "or later ('vergil-vm' in identities.toml, or --tag), or remove "
                f"{variable} from the profile."
            )
            raise ModuleCompatError(msg)


def provision_params(
    *,
    packages: list[str] | None = None,
    apt_repos: list[dict[str, str]] | None = None,
    vagrant_plugins: list[str] | None = None,
    port_forwards: list[str] | None = None,
    nested: bool = False,
    fingerprint: str | None = None,
) -> dict[str, str]:
    """Assemble the provisioning ``param`` map shared by Lima and the cloud backend.

    The encodings are byte-identical to the values ``lima.create_vm`` passes via
    ``--set=.param.*`` so the same profile yields the same box on either backend:
    packages and vagrant plugins are space-joined; each apt repo is encoded
    ``name|key_url|uri|suite|components`` with repos joined by ``;``; port forwards
    are ``;``-joined; ``NESTED_VIRT``/``SPEC_FINGERPRINT`` are passthrough strings.
    Keys for unset pieces are omitted entirely (mirroring create_vm's ``if`` guards).
    """
    # The one choke point both backends pass through: nothing outside the allowlist
    # grammars reaches the guest's root-sourced provision.env (#5709).
    validate_provision_values(
        packages=packages or (),
        apt_repos=apt_repos or (),
        vagrant_plugins=vagrant_plugins or (),
        port_forwards=port_forwards or (),
    )
    params: dict[str, str] = {}
    if packages:
        params["EXTRA_PACKAGES"] = " ".join(packages)
    if apt_repos:
        params["APT_REPOS"] = ";".join(
            "|".join((r["name"], r["key_url"], r["uri"], r["suite"], r["components"]))
            for r in apt_repos
        )
    if vagrant_plugins:
        params["VAGRANT_PLUGINS"] = " ".join(vagrant_plugins)
    if port_forwards:
        params["PORT_FORWARDS"] = ";".join(port_forwards)
    if nested:
        params["NESTED_VIRT"] = "true"
    if fingerprint:
        params["SPEC_FINGERPRINT"] = fingerprint
    return params


# Every provision/*.sh sources provision.env under ``set -u`` and reads these keys
# directly (no ``${VAR:-}`` default), so the body must DEFINE all of them even when the
# spec leaves them unset — otherwise the script aborts on an unbound variable. The set and
# its empty defaults mirror Lima's ``agent.yaml.skel`` ``param:`` block byte-for-byte (the
# backend-neutral contract): Lima's template substitutes every ``.Param.*`` to empty, so
# the cloud writer must do the same. ``provision_params`` omits unset keys (correct for
# Lima's ``--set`` path), so we re-establish the full set here.
_PROVISION_ENV_DEFAULTS = {
    "EXTRA_PACKAGES": "",
    "APT_REPOS": "",
    "VAGRANT_PLUGINS": "",
    "SPEC_FINGERPRINT": "",
    "NESTED_VIRT": "",
    "PORT_FORWARDS": "",
}


def render_provision_env(params: dict[str, str], *, vergil_user: str, home: str) -> str:
    """Render the cloud ``provision.env`` body: the full canonical key set plus VERGIL_USER/HOME.

    ``params`` (from ``provision_params``, which omits unset keys) overrides the empty
    ``_PROVISION_ENV_DEFAULTS`` so every key the provision scripts source is always defined
    — provisioning runs under ``set -u`` and aborts on any unbound variable.

    Every value is ``shlex.quote``-escaped: the scripts source this file (``. provision.env``),
    so a multi-token value (EXTRA_PACKAGES' space-joined list, PORT_FORWARDS' ``|``/``;``
    records, APT_REPOS) written raw would be parsed as a ``VAR=x cmd args`` line instead of a
    plain assignment. (#1805)
    """
    merged = {**_PROVISION_ENV_DEFAULTS, **params}
    lines = [f"{key}={shlex.quote(value)}" for key, value in merged.items()]
    lines.append(f"VERGIL_USER={shlex.quote(vergil_user)}")
    lines.append(f"HOME={shlex.quote(home)}")
    return "\n".join(lines)


_TOFU_MIN = (1, 8, 0)


def _tofu_version_ok(stdout: str) -> bool:
    try:
        data = json.loads(stdout)
        raw = str(data["terraform_version"])
        parts = tuple(int(p) for p in raw.split("."))
    except json.JSONDecodeError, KeyError, ValueError:
        return False
    return parts >= _TOFU_MIN


def preflight(provider: str = "gcp") -> None:
    """Verify the cloud host prerequisites: OpenTofu >= 1.8.0 plus provider-specific checks.

    The OpenTofu version check is shared across all providers; the provider-specific
    credential checks (gcloud+ADC for GCP, az+token for Azure) are delegated to the
    strategy returned by :func:`strategy_for`.

    Each missing or unusable piece aborts with its own specific remediation
    rather than letting an opaque ``tofu``/``gcloud`` error surface later.
    """
    if shutil.which("tofu") is None:
        print("ERROR: OpenTofu not found — install OpenTofu >= 1.8.0", file=sys.stderr)
        raise SystemExit(1)
    try:
        result = subprocess.run(  # noqa: S603
            ["tofu", "version", "-json"],  # noqa: S607
            check=True,
            capture_output=True,
            text=True,
        )
    except subprocess.CalledProcessError, FileNotFoundError:
        print(
            "ERROR: could not query OpenTofu version — install OpenTofu >= 1.8.0",
            file=sys.stderr,
        )
        raise SystemExit(1) from None
    if not _tofu_version_ok(result.stdout):
        print("ERROR: OpenTofu too old — install OpenTofu >= 1.8.0", file=sys.stderr)
        raise SystemExit(1)

    strategy_for(provider).preflight()


# `uv tool install` puts vrg-git in ~/.local/bin, but a `gcloud compute ssh
# --command=…` / `ssh <host> <cmd>` runs a non-login, non-interactive shell whose
# PATH is the system default (no ~/.local/bin) and which sources no shell config.
# So a bare `vrg-git` resolves to nothing → exit 127. Every other in-guest tool
# call prepends ~/.local/bin for exactly this reason (see vm_guest's
# _PLUGIN_PATH_EXPORT / vm_packages._uv_tool_install); bootstrap_volume must too, or its
# vrg-git clone/fetch 127s (#2145, a regression from the git→vrg-git switch #1791).
_GIT_PATH_EXPORT = 'export PATH="$HOME/.local/bin:$PATH"'


def bootstrap_volume(transport: Transport, identity: Identity, org: str, repo: str) -> None:
    """Clone the repo onto the persistent volume, reattach (fetch), or skip.

    - ``auth_type == "none"``: credential-less identity — skip checkout, logged.
    - existing ``/vergil/projects/<org>/<repo>``: reattached volume — fetch only.
    - absent: fresh volume — in-guest ``vrg-git clone`` + seed ``/vergil/claude``.

    The ``vrg-git`` calls run through ``bash -c`` with ``_GIT_PATH_EXPORT`` so the
    ~/.local/bin binary resolves over the non-login guest shell (#2145).
    """
    if identity.auth_type == "none":
        print("  Skipping checkout (credential-less identity)")
        return
    path = f"/vergil/projects/{org}/{repo}"
    try:
        transport.run("test", "-d", path)
    except subprocess.CalledProcessError:
        print(f"  Cloning {org}/{repo} onto the volume...")
        url = f"https://github.com/{org}/{repo}.git"
        transport.run(
            "bash",
            "-c",
            f"{_GIT_PATH_EXPORT} && vrg-git clone {shlex.quote(url)} {shlex.quote(path)}",
        )
        transport.run("mkdir", "-p", "/vergil/claude")
    else:
        print(f"  Reattaching existing checkout for {org}/{repo}...")
        # vrg-git (not raw git) so the installation token is injected, run inside the
        # repo so `fetch` resolves the org from its own remote (#1790).
        transport.run("bash", "-c", f"{_GIT_PATH_EXPORT} && vrg-git fetch --all", workdir=path)


_FINGERPRINT_PATH = "/etc/vergil/vm-spec.fingerprint"
_CLOUD_INIT_LOG = "/var/log/cloud-init-output.log"

# How often the readiness gate re-queries cloud-init and emits an elapsed
# heartbeat. cloud-init provisioning on a fresh box runs many minutes, so a
# ~20s cadence gives the operator a steady "still alive" signal without
# hammering the IAP tunnel.
_READINESS_POLL_SECS = 20.0

# `ssh` (and `gcloud compute ssh`'s tunnel) exits 255 when the transport itself
# fails to connect — on a fresh box that is the IAP "4003: failed to connect to
# port 22" boot race, where the instance is RUNNING but sshd is not accepting
# yet. Keying off this code tells a transient connect failure (retry) apart from
# cloud-init's own error(1)/degraded(2) exits (terminal).
_CONNECT_FAILURE_RETURNCODE = 255

# The SSH-readiness wait probes a trivial command on this cadence, bounded by an
# overall timeout. The cadence is brisk because the boot race usually clears in
# seconds; the timeout is generous because a box not answering SSH after several
# minutes has genuinely failed to boot — distinct from cloud-init merely taking
# a long time, which the (unbounded) cloud-init poll handles separately.
_SSH_PROBE_INTERVAL_SECS = 5.0
_SSH_READY_TIMEOUT_SECS = 300.0

# cloud-init's terminal states (``cloud-init status`` output). "done" is the
# only clean success; "error" and "degraded done" mean provisioning finished
# with faults — both of which the old blocking ``status --wait`` surfaced as a
# nonzero exit, so we preserve that by treating them as hard failures.
_CLOUD_INIT_DONE = "done"
_CLOUD_INIT_FAILED = frozenset({"error", "degraded done"})


def _parse_cloud_init_status(stdout: str) -> tuple[str, str]:
    """Pull ``(status, detail)`` from ``cloud-init status --long`` output.

    Returns empty strings for any field not present — e.g. a transient SSH
    failure yields no ``status:`` line, which the caller reads as "not ready
    yet" and keeps polling.
    """
    status = ""
    detail = ""
    for raw in stdout.splitlines():
        line = raw.strip()
        if line.startswith("status:"):
            status = line.split(":", 1)[1].strip()
        elif line.startswith("detail:"):
            detail = line.split(":", 1)[1].strip()
    return status, detail


def _is_connection_failure(exc: subprocess.CalledProcessError) -> bool:
    """True when *exc* is the transport failing to connect (ssh/IAP exit 255).

    Distinguishes "cannot reach the box yet" (transient — retry) from a command
    that ran and exited nonzero (e.g. cloud-init's error/degraded states), so the
    readiness gate never mistakes a boot race for a provisioning fault.
    """
    return exc.returncode == _CONNECT_FAILURE_RETURNCODE


def _wait_for_ssh(
    transport: Transport,
    *,
    timeout_secs: float = _SSH_READY_TIMEOUT_SECS,
    poll_secs: float = _SSH_PROBE_INTERVAL_SECS,
) -> None:
    """Block until the guest accepts a trivial SSH command, or raise on timeout.

    A fresh box's sshd is not listening the instant the instance reports
    RUNNING, so the first probes race guest boot and the IAP tunnel fails to
    connect (ssh exit 255 / IAP 4003). Those are "not ready yet", not failures:
    we retry on a bounded cadence — emitting a heartbeat so the wait is visible —
    until a trivial command succeeds. The probe runs ``quiet`` so the expected
    connect errors do not spam the operator with misleading 4003 noise. Only an
    exhausted timeout is terminal, and its message says the box "never became
    reachable" (distinct from a cloud-init fault).
    """
    started = time.monotonic()
    deadline = started + timeout_secs
    while True:
        try:
            transport.run("true", quiet=True)
            return
        except subprocess.CalledProcessError as exc:
            now = time.monotonic()
            if now >= deadline:
                raise RuntimeError(
                    f"SSH never became reachable on the cloud box within "
                    f"{int(timeout_secs)}s (last exit {exc.returncode}) — "
                    "the box may have failed to boot"
                ) from exc
            beat = _readiness_heartbeat(now - started, "", "waiting for SSH (still booting)")
            progress.emit(beat)
            time.sleep(poll_secs)


def _poll_cloud_init_status(transport: Transport) -> tuple[str, str]:
    """Query cloud-init once and return its ``(status, detail)``.

    ``cloud-init status`` exits nonzero for the error(1)/degraded(2) states, but
    the status line still rides on stdout — so we parse the captured output of a
    failed call too. A transport-connect failure (ssh exit 255: SSH dropped /
    not up yet) is told apart from those by its return code and yields an empty
    status the poll loop treats as non-terminal. The probe runs ``quiet`` so a
    transient connect drop mid-provision does not spam a raw IAP error; a real
    cloud-init fault still surfaces via the parsed status the loop raises on.
    """
    try:
        result = transport.run("cloud-init", "status", "--long", quiet=True)
    except subprocess.CalledProcessError as exc:
        if _is_connection_failure(exc):
            return "", ""
        return _parse_cloud_init_status(exc.stdout or "")
    return _parse_cloud_init_status(result.stdout)


def _readiness_heartbeat(elapsed: float, status: str, detail: str) -> str:
    """One elapsed-vs-stage line, mirroring the Lima backend's ``[elapsed]`` beat."""
    stage = detail or status or "connecting"
    return f"[cloud-init] {progress.format_elapsed(elapsed)} elapsed — {stage}"


class _CloudInitTail:
    """Background ``tail -f`` of the guest cloud-init log, relayed to the renderer.

    Opt-in (``--verbose`` / ``VERGIL_VM_VERBOSE``) live provisioning output. The
    poll loop owns readiness; this is display-only, so a tail that never starts
    (older box, missing log) degrades to heartbeats rather than failing the gate.
    """

    def __init__(self, transport: Transport) -> None:
        self._transport = transport
        self._proc: subprocess.Popen[str] | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        # Spawn synchronously so ``_proc`` is set before the poll loop runs —
        # the thread only drains stdout, keeping ``stop()`` race-free.
        try:
            # ``-n +1`` replays the log from the top so output already written
            # before we attached is not lost.
            self._proc = self._transport.popen("sudo", "tail", "-n", "+1", "-f", _CLOUD_INIT_LOG)
        except OSError as exc:  # spawning the tunnel failed — degrade to heartbeats
            progress.emit(f"[cloud-init] live tail unavailable: {exc}")
            return
        self._thread = threading.Thread(target=self._drain, daemon=True)
        self._thread.start()

    def _drain(self) -> None:
        progress._block_stage_signals_here()  # noqa: SLF001 - the shared helper, as the pump threads use
        assert self._proc is not None  # noqa: S101 — start() set it before spawning the thread
        assert self._proc.stdout is not None  # noqa: S101 — Popen(stdout=PIPE) guarantees it
        for raw in self._proc.stdout:
            line = raw.rstrip("\n")
            if line:
                progress.emit(f"[cloud-init] {line}")

    def stop(self) -> None:
        if self._proc is not None:
            self._proc.terminate()
            with contextlib.suppress(subprocess.TimeoutExpired):
                self._proc.wait(timeout=5)
        if self._thread is not None:
            self._thread.join(timeout=5)


def _wait_for_cloud_init(
    transport: Transport, *, verbose: bool, poll_secs: float = _READINESS_POLL_SECS
) -> None:
    """Poll cloud-init to completion, emitting an elapsed heartbeat each cycle.

    Replaces a single blocking ``cloud-init status --wait`` (silent for the whole
    provisioning window) with a poll loop so the create pipeline shows steady
    progress. There is deliberately no timeout — matching ``--wait``'s
    wait-forever semantics — because the heartbeat itself is the signal the
    operator uses to decide a box is wedged and abort by hand. Raises
    ``RuntimeError`` on any cloud-init failure state so the gate still hard-fails.

    First waits for SSH reachability, so the cloud-init probe (and the verbose
    log tail, which also tunnels in) never races sshd startup and mistakes the
    boot-time IAP 4003 connect error for a provisioning failure.
    """
    _wait_for_ssh(transport)
    tail = _CloudInitTail(transport) if verbose else None
    if tail is not None:
        tail.start()
    started = time.monotonic()
    try:
        while True:
            status, detail = _poll_cloud_init_status(transport)
            if status == _CLOUD_INIT_DONE:
                return
            if status in _CLOUD_INIT_FAILED:
                raise RuntimeError(
                    f"cloud-init reported '{status}' on the cloud box — rebuild the VM"
                )
            progress.emit(_readiness_heartbeat(time.monotonic() - started, status, detail))
            time.sleep(poll_secs)
    finally:
        if tail is not None:
            tail.stop()


def _read_fingerprint(
    transport: Transport,
    *,
    timeout_secs: float = _SSH_READY_TIMEOUT_SECS,
    poll_secs: float = _SSH_PROBE_INTERVAL_SECS,
) -> str:
    """Read the stamped spec fingerprint, retrying transient connect failures.

    The fingerprint read is a single SSH call that lands right as cloud-init
    finishes — exactly when sshd may restart / regenerate host keys — so the IAP
    tunnel can fail to connect (ssh exit 255 / IAP 4003) for that one command on
    an otherwise-healthy box. Like ``_wait_for_ssh`` and ``_poll_cloud_init_status``,
    we treat a connect failure as "not ready yet" and retry on the same bounded
    cadence, emitting a heartbeat so the wait stays visible. A command that
    actually ran and exited nonzero (exit != 255) is a genuinely missing or
    unreadable marker and raises immediately; only an exhausted timeout of
    connect failures is otherwise terminal. The probe runs ``quiet`` so the
    expected transient 4003 noise does not spam the operator.
    """
    started = time.monotonic()
    deadline = started + timeout_secs
    while True:
        try:
            return transport.run("cat", _FINGERPRINT_PATH, quiet=True).stdout
        except subprocess.CalledProcessError as exc:
            if not _is_connection_failure(exc):
                raise RuntimeError(
                    f"could not read the spec fingerprint marker ({_FINGERPRINT_PATH}) "
                    "on the cloud box — rebuild the VM"
                ) from exc
            now = time.monotonic()
            if now >= deadline:
                raise RuntimeError(
                    f"could not read the spec fingerprint marker ({_FINGERPRINT_PATH}) "
                    f"on the cloud box: SSH never became reachable within "
                    f"{int(timeout_secs)}s (last exit {exc.returncode}) — rebuild the VM"
                ) from exc
            beat = _readiness_heartbeat(now - started, "", "reading spec fingerprint")
            progress.emit(beat)
            time.sleep(poll_secs)


def await_readiness(transport: Transport, fingerprint: str, *, verbose: bool = False) -> None:
    """Synthesize a hard-fail readiness gate for a cloud box.

    Waits for cloud-init to finish — emitting an elapsed/stage heartbeat each
    poll, plus a live log tail when ``verbose`` — then confirms the stamped spec
    fingerprint matches the freshly composed one. Either failure raises
    ``RuntimeError`` so the create pipeline aborts loudly (no half-ready box).
    """
    _wait_for_cloud_init(transport, verbose=verbose)
    stamped = _read_fingerprint(transport)
    if stamped.strip() != fingerprint:
        raise RuntimeError("spec fingerprint mismatch on the cloud box — rebuild the VM")


_CLOUD_CLAUDE_LINK_DIRS = ("projects", "todos", "plugins")
_CLOUD_CLAUDE_VOLUME = "/vergil/claude"


def link_cloud_claude_dirs(transport: Transport) -> None:
    """Link the durable ~/.claude subdirs onto the persistent volume.

    ``projects`` and ``todos`` are symlinked onto ``/vergil/claude`` so session
    history survives teardown. ``plugins`` is linked too (#2008, Fix B): the
    marketplace clones and installed plugins otherwise sit on the ephemeral boot
    disk and are wiped on every rebuild, forcing a full reinstall on each cold
    boot. It is safe on the ext4 volume — the EXDEV atomic-rename problem that
    keeps Lima plugins VM-local does not arise on a real block device. Injected
    credentials (``.credentials.json``, ``.claude.json``) stay on the ephemeral
    boot disk and die with the VM (acceptance: no injected credential on the
    detachable volume).

    Idempotent and merge-safe (#1999, Fix A'): a re-seed (e.g. from the cloud
    session path) may find ``~/.claude/<sub>`` already an equivalent symlink, or
    a *real* directory that Claude created on a box that was never linked. A real
    directory is merged onto the volume and then replaced by the symlink, rather
    than clobbered or left as a nested ``ln -sfn`` target.
    """
    volume_dirs = " ".join(f"{_CLOUD_CLAUDE_VOLUME}/{sub}" for sub in _CLOUD_CLAUDE_LINK_DIRS)
    parts = [f"mkdir -p ~/.claude {volume_dirs}"]
    for sub in _CLOUD_CLAUDE_LINK_DIRS:
        vol = f"{_CLOUD_CLAUDE_VOLUME}/{sub}"
        link = f'"$HOME/.claude/{sub}"'
        parts.append(
            f"if [ -L {link} ]; then ln -sfn {vol} {link}; "
            f"elif [ -d {link} ]; then cp -a {link}/. {vol}/ 2>/dev/null || true; "
            f"rm -rf {link}; ln -s {vol} {link}; "
            f"else ln -s {vol} {link}; fi"
        )
    transport.run("bash", "-c", " ; ".join(parts))


# Where a cloud VM keeps its checkouts: ``<volume>/<org>/<repo>``. Public because
# the multi-repo branch lookup scans it as the cloud VM's repo set (#3481).
CLOUD_PROJECTS_VOLUME = "/vergil/projects"


def ensure_host_path(transport: Transport, host_projects_dir: str, org: str, repo: str) -> str:
    """Symlink the host-equivalent project path onto the ``/vergil`` checkout.

    A cloud session must *start* at the host project path
    (``<host_projects_dir>/<org>/<repo>``) so Claude Code derives the same memory
    slug as the physical host and finds the projected memory under the guest's
    ``~/.claude/projects/<host-slug>/`` (spec Component 2a). The guest checkout
    lives at ``/vergil/projects/<org>/<repo>``; this creates the host path as a
    symlink onto it — ``mkdir -p`` the parent first, then ``ln -sfn`` the leaf —
    and returns the host-equivalent absolute path so the caller can open the
    session there.

    Both steps run under ``sudo``. The host prefix (e.g. ``/Users``) sits under
    root-owned ``/``, so an unprivileged ``mkdir -p /Users/...`` fails with
    "Permission denied" and aborts the session before it opens (regression
    #2431). The guest has passwordless sudo (already used for the cloud-init log
    tail), so ``sudo`` creates the prefix and the symlink; a root-owned symlink
    is fully traversable and its ``/vergil`` target stays ``ubuntu``-owned, so
    the session reads and writes the checkout normally.

    Idempotent: ``sudo mkdir -p`` is a no-op when the parent already exists, and
    ``sudo ln -sfn`` re-points an existing link rather than nesting a new one
    inside it. Follows the ``link_cloud_claude_dirs`` bash-over-transport idiom.
    """
    checkout = f"{CLOUD_PROJECTS_VOLUME}/{org}/{repo}"
    host_path = f"{host_projects_dir}/{org}/{repo}"
    host_parent = f"{host_projects_dir}/{org}"
    transport.run(
        "bash", "-c", f"sudo mkdir -p {host_parent} && sudo ln -sfn {checkout} {host_path}"
    )
    return host_path


# --- OpenTofu two-state runner -----------------------------------------------
#
# The cloud backend keeps the volume and the VM in *separate* tofu states under
# one per-identity state dir, so the disposable VM can be destroyed and rebuilt
# without ever touching the persistent volume. State, plugin cache, and the
# rendered tfvars all live under ~/.config/vergil/tofu so nothing is left in the
# (read-only, fetched-and-discarded) module tree.


def tofu_state_dir(state_key: str, provider: str) -> Path:
    """Per-(identity, provider) tofu state directory, created on demand."""
    path = Path.home() / ".config" / "vergil" / "tofu" / state_key / provider
    path.mkdir(parents=True, exist_ok=True)
    return path


def _resolve_project() -> str:
    """The GCP project for the off-platform backend: ``GOOGLE_CLOUD_PROJECT`` if set,
    else ``gcloud config get-value project``. The google OpenTofu provider does NOT read
    gcloud config, so we resolve it here and inject it into the tofu environment.

    Thin delegation to :meth:`GcpStrategy._resolve_project` kept for backwards
    compatibility (tests import ``vm_cloud._resolve_project``).
    """
    return GcpStrategy()._resolve_project()


def _tofu_env(strategy: Provider | None = None) -> dict[str, str]:
    """Environment for every tofu invocation: non-interactive, shared plugin cache, and
    the provider credentials. Defaults to GCP (for backwards compatibility).

    ``strategy`` may be any :class:`~vergil_tooling.lib.vm_provider.Provider` instance;
    when ``None`` a fresh :class:`~vergil_tooling.lib.vm_provider.GcpStrategy` is used.
    """
    if strategy is None:
        strategy = GcpStrategy()
    return strategy.tofu_env()


def _run_tofu(
    module_dir: Path,
    state: Path,
    action: str,
    tofu_vars: dict[str, object],
    strategy: Provider | None = None,
) -> None:
    """Run ``tofu init`` then ``tofu <action>`` against a single state file.

    The var values are written next to the state as ``<state>.tfvars.json`` so a
    later ``destroy`` can reuse them verbatim without re-deriving the inputs. When
    ``tofu_vars`` is empty (the destroy case) the existing tfvars file is reused;
    if neither vars nor a stored file exist we fail loudly rather than run an
    under-specified destroy.
    """
    var_file = Path(f"{state}.tfvars.json")
    if tofu_vars:
        var_file.write_text(json.dumps(tofu_vars), encoding="utf-8")
    elif not var_file.exists():
        msg = f"no tofu vars supplied and no stored {var_file} to reuse"
        raise RuntimeError(msg)

    env = _tofu_env(strategy)
    progress.run(["tofu", f"-chdir={module_dir}", "init", "-input=false"], env=env)

    args = [
        "tofu",
        f"-chdir={module_dir}",
        action,
        "-input=false",
        f"-state={state}",
        f"-var-file={var_file}",
    ]
    if action in {"apply", "destroy"}:
        args.append("-auto-approve")
    progress.run(args, env=env)


def _tofu_output(
    module_dir: Path,
    state: Path,
    strategy: Provider | None = None,
) -> dict[str, str]:
    """Return ``tofu output -json`` for a state file flattened to ``{name: str(value)}``."""
    result = subprocess.run(  # noqa: S603
        ["tofu", f"-chdir={module_dir}", "output", "-json", f"-state={state}"],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
        env=_tofu_env(strategy),
    )
    data = json.loads(result.stdout)
    return {key: str(entry["value"]) for key, entry in data.items()}


def apply_volume(
    modules_root: Path,
    state_dir: Path,
    *,
    name: str,
    region: str,
    size_gib: int,
    labels: dict[str, str],
    zone: str = "",
    provider: str = "gcp",
) -> tuple[str, str]:
    """Apply the persistent-volume module; return ``(volume_id, zone)``.

    The resolved zone is persisted to ``<state_dir>/zone`` so the VM apply and the
    IAP transport can address the disk's zone without re-querying tofu. ``zone`` is an
    optional explicit GCP zone; empty falls back to the module's ``${region}-b`` default
    (the module coalesces it away), so existing region-b volumes are unaffected (#1797).
    ``provider`` selects the cloud-specific module sub-directory (``gcp`` or ``azure``).
    """
    strategy = strategy_for(provider)
    module_dir = modules_root / provider / "volume"
    state = state_dir / "volume.tfstate"
    _run_tofu(
        module_dir,
        state,
        "apply",
        {
            "name": name,
            "region": region,
            "size_gib": size_gib,
            "labels": labels,
            "zone": zone,
        },
        strategy=strategy,
    )
    out = _tofu_output(module_dir, state, strategy=strategy)
    (state_dir / "zone").write_text(out["zone"], encoding="utf-8")
    (state_dir / "volume_id").write_text(out["volume_id"], encoding="utf-8")
    return out["volume_id"], out["zone"]


def apply_vm(
    modules_root: Path,
    state_dir: Path,
    *,
    name: str,
    zone: str,
    instance_type: str,
    nested: bool,
    volume_id: str,
    ssh_user: str,
    provision_env: str,
    labels: dict[str, str],
    boot_disk_gib: int | None = None,
    boot_disk_type: str | None = None,
    provider: str = "gcp",
) -> dict[str, str]:
    """Apply the VM module against the existing volume; return its outputs (host, ssh_user).

    A VM apply creates the global ``google_compute_firewall.ssh`` before the zonal
    instance. When the instance fails — most often a capacity stockout (#1797) — tofu
    persists the already-created firewall to vm.tfstate but the apply errors out, so the
    next create tries to re-create the global firewall and fails with a 409
    ``already exists`` that blocks every retry (#1804). To keep a failed create cleanly
    retryable we roll the partial apply back with a ``tofu destroy`` against the VM state
    before re-raising. The VM state holds only the firewall and instance — the persistent
    volume lives in its own state — so the rollback never touches the reusable disk.
    ``provider`` selects the cloud-specific module sub-directory (``gcp`` or ``azure``).
    """
    strategy = strategy_for(provider)
    module_dir = modules_root / provider / "vm"
    state = state_dir / "vm.tfstate"
    tofu_vars: dict[str, object] = {
        "name": name,
        "zone": zone,
        "instance_type": instance_type,
        "nested": nested,
        "volume_id": volume_id,
        "ssh_user": ssh_user,
        "provision_env": provision_env,
        "labels": labels,
    }
    # Only override the module's boot_disk_gib default when an explicit size was
    # composed — omitting the var keeps the unchanged-default behaviour (#1907).
    if boot_disk_gib is not None:
        tofu_vars["boot_disk_gib"] = boot_disk_gib
    # Same rule for the boot-disk type (#3056): omitted -> the module's default type.
    if boot_disk_type is not None:
        tofu_vars["boot_disk_type"] = boot_disk_type
    try:
        _run_tofu(module_dir, state, "apply", tofu_vars, strategy=strategy)
    except subprocess.CalledProcessError:
        # Best-effort rollback: tear down the partial state (the orphaned NIC/VM on
        # Azure, or the orphan firewall on GCP) so the retry starts clean.  The
        # rollback is state-driven — ``tofu destroy`` against vm.tfstate — so it
        # covers the Azure ephemeral set (public IP + NIC + VM) automatically,
        # provided those resources are in the vm module state (not the volume state).
        # KNOWN RESIDUAL: the session-time NSG *source* rule added by ``nsg_refresh``
        # (Task 3) is NOT in tofu state, so a rollback after a failed Azure apply
        # will NOT clear that rule.  The rule is scoped to the operator's /32 so it
        # is not a security gap, but it is a stale firewall entry until the next
        # ``nsg_refresh`` overwrites it.  Track cleanup in the nsg_refresh teardown.
        # A rollback failure must never mask the real apply error — swallow it and
        # re-raise the original so the operator still sees why the create failed; a
        # stubborn orphan can be cleared with `vrg-vm destroy`.
        print("VM apply failed — rolling back the partial state...", file=sys.stderr)
        with contextlib.suppress(subprocess.CalledProcessError):
            _run_tofu(module_dir, state, "destroy", {}, strategy=strategy)
        raise
    out = _tofu_output(module_dir, state, strategy=strategy)
    (state_dir / "host").write_text(out.get("host", ""), encoding="utf-8")
    return out


def destroy_vm(modules_root: Path, state_dir: Path, *, provider: str = "gcp") -> None:
    """Destroy the disposable VM, reusing the stored tfvars; the volume is untouched.

    A no-op when there is no ``vm.tfstate`` (a volume-only box, the steady state
    after a prior destroy preserved the volume): there is nothing to tear down, so
    skip rather than letting ``_run_tofu`` raise on the absent tfvars. When the
    state *does* exist but its tfvars are gone, ``_run_tofu`` still fails loudly —
    that is a genuinely under-specified destroy, not an empty one. (#1845)
    ``provider`` selects the cloud-specific module sub-directory (``gcp`` or ``azure``).
    """
    strategy = strategy_for(provider)
    vm_state = state_dir / "vm.tfstate"
    if not vm_state.exists():
        return
    _run_tofu(modules_root / provider / "vm", vm_state, "destroy", {}, strategy=strategy)


def destroy_volume(modules_root: Path, state_dir: Path, *, provider: str = "gcp") -> bool:
    """Destroy the persistent volume, then remove the whole state dir for a clean rebuild.

    Returns whether the state actually managed a disk: ``True`` when a disk
    resource was present (a real teardown), ``False`` when it held none (an
    empty/placeholder state, or one already drifted out of band — tofu destroys
    nothing). The caller reports the no-op honestly rather than claiming a disk
    was destroyed, which would mask a cloud disk orphaned under another state
    dir. (#1846)
    ``provider`` selects the cloud-specific module sub-directory (``gcp`` or ``azure``).
    """
    strategy = strategy_for(provider)
    had_disk = parse_volume_state(state_dir / "volume.tfstate", provider=provider) is not None
    _run_tofu(
        modules_root / provider / "volume",
        state_dir / "volume.tfstate",
        "destroy",
        {},
        strategy=strategy,
    )
    shutil.rmtree(state_dir)
    return had_disk


def read_host(state_dir: Path) -> str:
    """Read the public IP persisted by ``apply_vm`` for Azure; raise if absent or empty."""
    host_file = state_dir / "host"
    if not host_file.exists():
        msg = f"no persisted host at {host_file} — apply the VM first"
        raise RuntimeError(msg)
    host = host_file.read_text(encoding="utf-8").strip()
    if not host:
        raise RuntimeError(
            f"persisted host at {host_file} is empty — re-apply the VM to recover the public IP"
        )
    return host


def read_volume_id(state_dir: Path) -> str:
    """Read the volume ID persisted by ``apply_volume``; raise if absent."""
    vid_file = state_dir / "volume_id"
    if not vid_file.exists():
        msg = f"no persisted volume_id at {vid_file} — apply the volume first"
        raise RuntimeError(msg)
    return vid_file.read_text(encoding="utf-8").strip()


def read_zone(state_dir: Path) -> str:
    """Read the zone persisted by ``apply_volume``; raise if no volume has been applied."""
    zone_file = state_dir / "zone"
    if not zone_file.is_file():
        msg = f"no persisted zone at {zone_file} — apply the volume first"
        raise RuntimeError(msg)
    return zone_file.read_text(encoding="utf-8").strip()


# --- Instance-family fallback ladder (#1836) ---------------------------------
#
# NESTED_VIRT_FAMILIES and FALLBACK_SHAPES are imported from vm_provider (where they
# are defined inside GcpStrategy) and re-exported here so existing imports from
# vm_cloud keep working.
#
# The thin delegation functions below keep existing call sites working.


def is_zone_capacity_error(exc: subprocess.CalledProcessError) -> bool:
    """True when a tofu apply failed purely because the zone is out of capacity.

    Thin delegation to :class:`~vergil_tooling.lib.vm_provider.GcpStrategy`.
    """
    return GcpStrategy().is_zone_capacity_error(exc)


def region_zones(region: str) -> list[str]:
    """The UP zones of a GCP region, sorted (e.g. us-central1 -> -a/-b/-c/-f).

    Thin delegation to :class:`~vergil_tooling.lib.vm_provider.GcpStrategy`.
    """
    return GcpStrategy().region_zones(region)


def instance_fallback_candidates(requested: str) -> list[str]:
    """Ordered machine types to try for ``requested``, the requested type first.

    Thin delegation to :class:`~vergil_tooling.lib.vm_provider.GcpStrategy`.
    """
    return GcpStrategy().instance_fallback_candidates(requested)


def apply_vm_with_zone_fallback(
    modules_root: Path,
    state_dir: Path,
    backend: OffPlatformBackend,
    *,
    zone: str,
    volume_id: str,
    fallback_zones: list[str],
    fallback_instances: list[str] | None = None,
) -> tuple[str, str, dict[str, str]]:
    """Apply the VM in ``zone``; on a capacity stockout, recover by either swapping the
    machine family in the SAME zone (reattach — the zonal data disk pins the zone) or,
    on a fresh create, recreating the empty volume in each ``fallback_zones`` entry.

    ``fallback_instances`` (the ladder minus the requested type, from
    ``instance_fallback_candidates``) is supplied on a reattach; ``fallback_zones`` on a
    fresh create. The two are mutually exclusive today. Family fallback keeps
    ``volume_id`` untouched — the disk holds data and never moves — whereas the zone
    sweep destroys the *empty* disk to relocate it. With neither list a capacity error
    is fatal. (#1813, #1836)
    """
    provider = backend.provider_label
    instances = list(fallback_instances or [])
    tried_zones = [zone]
    tried_instances = [backend.spec.instance]
    vm_vars = cast("dict[str, Any]", backend.vm_vars(zone=zone, volume_id=volume_id))
    try:
        return volume_id, zone, apply_vm(modules_root, state_dir, **vm_vars, provider=provider)
    except subprocess.CalledProcessError as exc:
        if not backend.strategy.is_zone_capacity_error(exc):
            raise
        if not instances and not fallback_zones:
            raise  # reattach with no ladder (unsupported shape) — original behavior

    # Family fallback — same zone, same volume (a zonal disk with data cannot move).
    for instance in instances:
        print(
            f"  zone {zone}: {tried_instances[-1]} out of capacity — trying {instance}...",
            file=sys.stderr,
        )
        tried_instances.append(instance)
        vm_vars = cast(
            "dict[str, Any]",
            backend.vm_vars(zone=zone, volume_id=volume_id, instance_override=instance),
        )
        try:
            return volume_id, zone, apply_vm(modules_root, state_dir, **vm_vars, provider=provider)
        except subprocess.CalledProcessError as exc:
            if not backend.strategy.is_zone_capacity_error(exc):
                raise

    # Zone fallback — fresh create only; recreate the empty disk in each next zone.
    for next_zone in fallback_zones:
        print(f"  zone {zone}: no capacity — trying {next_zone}...", file=sys.stderr)
        # Tear down the empty disk and rmtree the state dir before recreating.
        destroy_volume(modules_root, state_dir, provider=provider)
        state_dir.mkdir(parents=True, exist_ok=True)
        volume_vars = cast("dict[str, Any]", {**backend.volume_vars(), "zone": next_zone})
        volume_id, zone = apply_volume(modules_root, state_dir, **volume_vars, provider=provider)
        tried_zones.append(zone)
        vm_vars = cast("dict[str, Any]", backend.vm_vars(zone=zone, volume_id=volume_id))
        try:
            return volume_id, zone, apply_vm(modules_root, state_dir, **vm_vars, provider=provider)
        except subprocess.CalledProcessError as exc:
            if not backend.strategy.is_zone_capacity_error(exc):
                raise

    # fallback_instances (reattach) and fallback_zones (fresh create) are mutually exclusive
    # today; if both ever populate, this message names only the families tried.
    if len(tried_instances) > 1:
        msg = (
            f"no nested-virt machine family has capacity in {zone} "
            f"(tried: {', '.join(tried_instances)}). Wait for capacity, raise quota, "
            "or try another region."
        )
    else:
        msg = (
            f"no zone in {backend.spec.region} has capacity for {backend.spec.instance} "
            f"(tried: {', '.join(tried_zones)}). Try a different instance family "
            "or wait for capacity."
        )
    raise RuntimeError(msg)


# --- Volume state parsing ----------------------------------------------------
#
# Each off-platform volume's tofu state carries the one resource that matters
# for an inventory: ``google_compute_disk.data``, stamped at apply time with the
# disk's name, size, zone, and the vergil-{identity,org,repo} labels. Parsing it
# lets ``vrg-vm volumes`` build a full listing from purely local state — no
# gcloud, no network — reflecting exactly what vrg-vm manages.


@dataclass(frozen=True)
class VolumeState:
    """The ``google_compute_disk.data`` attributes parsed from a volume.tfstate."""

    name: str
    size_gib: int | None
    zone: str
    labels: dict[str, str]


def _coerce_int(value: object) -> int | None:
    """Best-effort int from a tofu attribute, ``None`` when it is absent/non-numeric."""
    if isinstance(value, bool):  # bool is an int subclass; a label-like bool is not a size
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return None
    return None


def _zone_name(zone: str) -> str:
    """Normalize a zone that may be a full selfLink URL down to its bare name."""
    return zone.rsplit("/", 1)[-1] if zone else ""


def zone_to_region(zone: str) -> str:
    """Derive a GCP region from a zone name (``us-central1-a`` -> ``us-central1``).

    Returns the empty string for a zone with no trailing ``-<suffix>`` (or none at
    all), so the caller can show a placeholder rather than a malformed region.
    """
    if not zone or "-" not in zone:
        return ""
    return zone.rsplit("-", 1)[0]


def parse_volume_state(state_file: Path, provider: str = "gcp") -> VolumeState | None:
    """Parse a ``volume.tfstate``, returning the persistent disk's attributes.

    Returns ``None`` when the file is absent, unreadable, malformed, or carries
    no applied disk resource (e.g. the ``{}`` placeholder of a never-applied
    state). A bad state degrades to a placeholder volume row in the caller
    rather than erroring the whole listing — there is no network call here,
    only the local state file.

    ``provider`` selects which resource type and attribute names to look for:
    - ``"gcp"`` (default): ``google_compute_disk``, size from ``size``,
      labels from ``labels``.
    - ``"azure"``: ``azurerm_managed_disk``, size from ``disk_size_gb``,
      labels from ``tags``.  Azure zones are bare AZ integers (``"1"``);
      GCP zones may be full selfLink URLs, normalised by :func:`_zone_name`.

    GCP attribute names verified against existing usage; Azure attribute names
    verified against the azurerm Terraform provider schema (2026-06-25):
    https://registry.terraform.io/providers/hashicorp/azurerm/latest/docs/resources/managed_disk
    """
    from vergil_tooling.lib.vm_provider import strategy_for

    strategy = strategy_for(provider)
    disk_type = strategy.volume_disk_type()

    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
    except OSError, json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    for resource in data.get("resources", []):
        if not isinstance(resource, dict) or resource.get("type") != disk_type:
            continue
        instances = resource.get("instances") or []
        if not instances or not isinstance(instances[0], dict):
            continue
        attrs = instances[0].get("attributes")
        if not isinstance(attrs, dict):
            continue
        if provider == "azure":
            raw_labels = attrs.get("tags") or {}
            size_val = attrs.get("disk_size_gb")
        else:
            raw_labels = attrs.get("labels") or {}
            size_val = attrs.get("size")
        labels = (
            {str(k): str(v) for k, v in raw_labels.items()} if isinstance(raw_labels, dict) else {}
        )
        return VolumeState(
            name=str(attrs.get("name", "")),
            size_gib=_coerce_int(size_val),
            zone=_zone_name(str(attrs.get("zone", ""))),
            labels=labels,
        )
    return None


def parse_vm_machine_type(state_file: Path) -> str | None:
    """Return the bare machine type from a ``vm.tfstate``'s instance, or ``None``.

    Mirrors ``parse_volume_state``: ``None`` when the file is absent, unreadable,
    malformed, or carries no applied ``google_compute_instance``. ``machine_type`` may
    be a bare type or a full selfLink — normalize to the bare name. This is the single
    source of truth for the family a reattach fallback actually landed on. (#1836)
    """
    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
    except OSError, json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    for resource in data.get("resources", []):
        if not isinstance(resource, dict) or resource.get("type") != "google_compute_instance":
            continue
        instances = resource.get("instances") or []
        if not instances or not isinstance(instances[0], dict):
            continue
        attrs = instances[0].get("attributes")
        if not isinstance(attrs, dict):
            continue
        machine_type = attrs.get("machine_type")
        if not machine_type:
            continue
        return str(machine_type).rsplit("/", 1)[-1]
    return None


# --- Off-platform backend ----------------------------------------------------

# ASSUMPTION pending real-cloud e2e (vergil-vm gated test): the GCE image's
# default user that cloud-init's VERGIL_USER provisioning runs as. Overridable
# via VRG_OFF_PLATFORM_SSH_USER.
_DEFAULT_SSH_USER = "ubuntu"


def _effective_ssh_user() -> str:
    return os.environ.get("VRG_OFF_PLATFORM_SSH_USER", _DEFAULT_SSH_USER)


# --- Azure keypair helpers ---------------------------------------------------

_DEFAULT_PUBLIC_IP_ENDPOINT = "https://api.ipify.org"


def _run_keygen(priv: Path) -> None:
    """Generate an ed25519 keypair at *priv* and *priv*.pub via ssh-keygen.

    Factored into a seam so tests can monkeypatch it without spawning a real process.
    """
    subprocess.run(  # noqa: S603
        [  # noqa: S607
            "ssh-keygen",
            "-t",
            "ed25519",
            "-N",
            "",
            "-f",
            str(priv),
        ],
        check=True,
        capture_output=True,
    )


def ensure_keypair(state_dir: Path) -> tuple[Path, str]:
    """Return ``(private_key_path, public_key_openssh)`` for *state_dir*, generating once.

    If ``<state_dir>/id_ed25519`` already exists the keypair is reused unchanged
    (idempotent). The public key string is stripped of surrounding whitespace.
    """
    priv = state_dir / "id_ed25519"
    pub = priv.with_suffix(".pub")
    if not priv.exists():
        _run_keygen(priv)
    return priv, pub.read_text(encoding="utf-8").strip()


def _fetch_public_ip(url: str) -> str:
    """Fetch the operator's current public IP from *url* and return it as a string.

    Factored into a seam so tests can monkeypatch it without making a real HTTP call.
    Raises ``urllib.error.URLError`` on network failure.
    """
    req = urllib.request.Request(url, headers={"User-Agent": "vergil-tooling"})  # noqa: S310
    with urllib.request.urlopen(req, timeout=10) as resp:  # noqa: S310
        raw: bytes = resp.read()
        return raw.decode("ascii").strip()


def _operator_public_ip() -> str:
    """Return the operator's current public IP address (fail-closed).

    Queries the echo endpoint (default ``https://api.ipify.org``, overridable via
    ``VRG_PUBLIC_IP_ENDPOINT``). Aborts with ``SystemExit`` if the response is empty,
    not a valid IP address (including out-of-range octets), or unreachable — never
    falls back to ``0.0.0.0/0`` or any wildcard.
    This is a security property: the NSG rule must only ever admit the operator's /32.
    """
    url = os.environ.get("VRG_PUBLIC_IP_ENDPOINT", _DEFAULT_PUBLIC_IP_ENDPOINT)
    try:
        ip = _fetch_public_ip(url)
    except Exception as exc:  # noqa: BLE001
        print(
            f"ERROR: failed to discover operator public IP from {url}: {exc}\n"
            "Refusing to proceed — the NSG would be left unreachable or wide-open.",
            file=sys.stderr,
        )
        sys.exit(1)
    if not ip:
        print(
            f"ERROR: public IP endpoint {url!r} returned an empty response\n"
            "Refusing to proceed — cannot safely restrict the NSG source.",
            file=sys.stderr,
        )
        sys.exit(1)
    try:
        ipaddress.ip_address(ip)
    except ValueError:
        print(
            f"ERROR: public IP endpoint {url!r} returned an unexpected value: {ip!r}\n"
            "Refusing to proceed — cannot safely restrict the NSG source.",
            file=sys.stderr,
        )
        sys.exit(1)
    return ip


def nsg_refresh(resource_group: str, nsg_name: str, rule: str) -> None:
    """Rewrite the NSG inbound rule's source to the operator's current /32.

    Calls ``az network nsg rule update -g <rg> --nsg-name <nsg> -n <rule>
    --source-address-prefixes <ip>/32`` so the firewall locks port 22 to the
    operator's roaming IP rather than a placeholder that blocks all traffic.
    Fails loudly if the operator's IP cannot be discovered (see
    :func:`_operator_public_ip`).
    """
    ip = _operator_public_ip()
    subprocess.run(  # noqa: S603
        [  # noqa: S607
            "az",
            "network",
            "nsg",
            "rule",
            "update",
            "-g",
            resource_group,
            "--nsg-name",
            nsg_name,
            "-n",
            rule,
            "--source-address-prefixes",
            f"{ip}/32",
        ],
        check=True,
    )


def _azure_resource_group_from_volume_id(volume_id: str) -> str:
    """Extract the resource group name from an Azure ARM resource ID.

    Azure ARM IDs follow the pattern:
        /subscriptions/<sub>/resourceGroups/<rg>/providers/...
    The resource group is at index 4 of the ``/``-split parts.
    """
    parts = volume_id.split("/")
    # parts[0] is "" (leading slash), [1] "subscriptions", [2] <sub>,
    # [3] "resourceGroups", [4] <rg>
    if len(parts) < 5:  # noqa: PLR2004
        msg = f"Cannot parse resource group from volume_id: {volume_id!r}"
        raise ValueError(msg)
    if parts[1].lower() != "subscriptions" or parts[3].lower() != "resourcegroups":
        msg = (
            f"volume_id does not match ARM ID structure "
            f"(/subscriptions/<sub>/resourceGroups/<rg>/...): {volume_id!r}"
        )
        raise ValueError(msg)
    return parts[4]


def off_platform_transport(name: str, state_dir: Path, provider: str = "gcp") -> Transport:
    """Build the right transport for an already-applied off-platform box from local state.

    Delegates to the provider strategy so the caller never branches on *provider*:
    GCP returns an :class:`IapTransport` (sourced from the persisted ``zone`` file);
    Azure returns an :class:`SshTransport` (sourced from the persisted ``host`` /
    ``volume_id`` files, after refreshing the NSG rule for the operator's current IP).

    ``provider`` defaults to ``"gcp"`` so existing call sites that were written
    before Azure support are unaffected by the signature change.

    Raises ``RuntimeError`` when the required state files are absent (e.g. the
    volume was never applied and there is nothing to reach).
    """
    from vergil_tooling.lib.vm_provider import strategy_for

    return strategy_for(provider).transport(name, state_dir, _effective_ssh_user())


class OffPlatformBackend:
    """Cloud (OpenTofu + GCP) backend behind the ``Backend`` protocol.

    The cloud host is always addressed by its deterministic resource name, so the
    ``instance`` arg on ``transport``/``status`` exists only for protocol parity
    with ``LimaBackend`` and is ignored.
    """

    def __init__(
        self,
        spec: ComposedSpec,
        identity: str,
        org: str,
        repo: str,
        name: str | None = None,
    ) -> None:
        self.spec = spec
        self.identity = identity
        self.org = org
        self.repo = repo
        self.instance_name = name
        # Readable slug keys the state path; the cloud resource name is its hash.
        self.slug = state_slug(identity, org, repo, name)
        self.name = cloud_resource_name(self.slug)
        self.labels = cloud_labels(identity, org, repo, name)
        self.state_key = self.slug
        self.ssh_user = _effective_ssh_user()
        # Plain attribute (not a property): the Backend protocol declares
        # provider_label as a settable variable, which a read-only property fails.
        self.provider_label = spec.provider
        self.strategy = strategy_for(spec.provider)

    def _project(self) -> str:
        return _resolve_project()

    def state_dir(self) -> Path:
        return tofu_state_dir(self.state_key, self.spec.provider)

    def transport(self, instance: str | None = None) -> Transport:  # noqa: ARG002
        return self.strategy.transport(self.name, self.state_dir(), self.ssh_user)

    def status(self, instance: str | None = None) -> str:  # noqa: ARG002
        """Delegate to the provider strategy for a normalized status string."""
        return self.strategy.status(self.name, self.state_dir())

    def volume_vars(self) -> dict[str, object]:
        return {
            "name": self.name,
            "region": self.spec.region,
            "size_gib": int(self.spec.volume.removesuffix("GiB")),
            "labels": self.labels,
            "zone": self.spec.zone,
        }

    def vm_vars(
        self, *, zone: str, volume_id: str, instance_override: str | None = None
    ) -> dict[str, object]:
        provision_env = render_provision_env(
            provision_params(
                packages=list(self.spec.packages),
                apt_repos=list(self.spec.apt_repos),
                vagrant_plugins=list(self.spec.vagrant_plugins),
                port_forwards=list(self.spec.port_forwards),
                nested=self.spec.nested,
                fingerprint=spec_fingerprint(self.spec),
            ),
            vergil_user=self.ssh_user,
            home=f"/home/{self.ssh_user}",
        )
        result: dict[str, object] = {
            "name": self.name,
            "zone": zone,
            # A family fallback swaps the machine type here ONLY; self.spec is never
            # mutated, so fingerprint=spec_fingerprint(self.spec) above stays the
            # declared hash and the drift check never reads a fallback as drift. (#1836)
            "instance_type": instance_override or self.spec.instance,
            "nested": self.spec.nested,
            "volume_id": volume_id,
            "ssh_user": self.ssh_user,
            "provision_env": provision_env,
            "labels": self.labels,
        }
        # boot_disk is optional: thread it as the tofu boot_disk_gib var only when the
        # spec declares one, so an unset profile rides the module default (#1907).
        if self.spec.boot_disk:
            result["boot_disk_gib"] = int(self.spec.boot_disk.removesuffix("GiB"))
        # boot_disk_type likewise rides only when declared (#3056); compose_vm_spec has
        # already checked it against the provider's allowed set, and the fetched module
        # was checked to declare the variable (require_module_support).
        if self.spec.boot_disk_type:
            result["boot_disk_type"] = self.spec.boot_disk_type
        # Azure: generate/persist an ed25519 keypair and pass the public key to the
        # module so it can install it in cloud-init's authorized_keys. GCP uses IAP
        # (OS Login / metadata keys managed by gcloud) so it needs no injected key —
        # ssh_public_key is absent from the GCP dict entirely.
        if self.strategy.name == "azure":
            _key_path, ssh_public_key = ensure_keypair(self.state_dir())
            result["ssh_public_key"] = ssh_public_key
        return result
