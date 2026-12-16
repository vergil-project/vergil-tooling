"""Lima VM subprocess wrappers."""

from __future__ import annotations

import json
import platform
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from vergil_tooling.lib import forge_access, forge_fetch, progress
from vergil_tooling.lib.forgejo.client import ForgeCredentialError
from vergil_tooling.lib.vm_cloud import provision_params

_TEMPLATE_URL = (
    "https://raw.githubusercontent.com/vergil-project/vergil-vm/{tag}/templates/agent.yaml"
)


def _limactl(*args: str) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(  # noqa: S603
            ["limactl", *args],  # noqa: S607
            check=True,
            capture_output=True,
            text=True,
        )
    except subprocess.CalledProcessError as exc:
        if exc.stderr:
            print(exc.stderr, end="", file=sys.stderr)
        raise


def _limactl_stream(*args: str) -> None:
    """Run limactl, streaming output through the progress framework.

    Used for the long-running lifecycle verbs whose output is the only
    progress signal (issue #1454); quick query verbs stay on ``_limactl``'s
    captured model.
    """
    progress.run(("limactl", *args))


def shell_run(
    instance: str,
    *args: str,
    workdir: str = "/tmp",  # noqa: S108
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(  # noqa: S603
            [  # noqa: S607
                "limactl",
                "shell",
                "--workdir",
                workdir,
                instance,
                "--",
                *args,
            ],
            check=True,
            capture_output=True,
            text=True,
        )
    except subprocess.CalledProcessError as exc:
        if exc.stderr:
            print(exc.stderr, end="", file=sys.stderr)
        raise


def shell_pipe(
    instance: str,
    cmd: str,
    input_data: str,
    *,
    workdir: str = "/tmp",  # noqa: S108
) -> None:
    try:
        subprocess.run(  # noqa: S603
            [  # noqa: S607
                "limactl",
                "shell",
                "--workdir",
                workdir,
                instance,
                "--",
                "bash",
                "-c",
                cmd,
            ],
            check=True,
            input=input_data,
            capture_output=True,
            text=True,
        )
    except subprocess.CalledProcessError as exc:
        if exc.stderr:
            print(exc.stderr, end="", file=sys.stderr)
        raise


def vm_status(instance: str) -> str:
    """Return VM status: ``Running``, ``Stopped``, or ``""`` if not found."""
    try:
        result = _limactl("list", "--json")
    except subprocess.CalledProcessError:
        return ""
    for line in result.stdout.strip().splitlines():
        entry = json.loads(line)
        if entry.get("name") == instance:
            return str(entry.get("status", ""))
    return ""


def list_vms() -> list[dict[str, str]]:
    """Return all Lima instances as ``[{name, status, disk}]``.

    ``disk`` is the instance's disk size in bytes, as a decimal string: the
    ``disk`` field of ``limactl list --json`` (an int64 byte count Lima reads
    from the instance's ``lima.yaml``; ``limactl edit --disk`` changes it and
    the next ``limactl start`` grows the disk image to it). It is ``""`` when
    Lima's record carries no size.
    """
    try:
        result = _limactl("list", "--json")
    except subprocess.CalledProcessError:
        return []
    vms: list[dict[str, str]] = []
    for line in result.stdout.strip().splitlines():
        entry = json.loads(line)
        disk = entry.get("disk")
        vms.append(
            {
                "name": entry.get("name", ""),
                "status": entry.get("status", ""),
                "disk": str(int(disk)) if disk else "",
            }
        )
    return vms


def vm_disk_bytes(instance: str) -> int | None:
    """Return the instance's disk size in bytes as Lima reports it, or None if absent.

    Reads the ``disk`` field of ``limactl list --json`` (see :func:`list_vms`).
    None means Lima lists no such instance, or lists it with no size. Unlike
    :func:`list_vms`, a failed ``limactl list`` raises: a caller about to
    resize a disk must never read a failure as "no disk".
    """
    result = _limactl("list", "--json")
    for line in result.stdout.strip().splitlines():
        entry = json.loads(line)
        if entry.get("name") == instance:
            disk = entry.get("disk")
            return int(disk) if disk else None
    return None


def edit_disk(instance: str, size_gib: int) -> None:
    """Set a stopped instance's disk size with ``limactl edit --disk <GiB>``.

    Lima (v1.1 and later) writes ``.disk = "<N>GiB"`` into the instance's
    ``lima.yaml``, refuses a running instance and a smaller size, and grows
    the disk image on the next ``limactl start``. ``--tty=false`` keeps it
    from asking whether to start the instance.
    """
    _limactl("edit", "--tty=false", f"--disk={size_gib}", instance)


_TAG_PATTERN = re.compile(r"^v\d+\.\d+(\.\d+)?$")
_FORGE_TEMPLATE_PATH = "templates/agent.yaml"


def _fetch_template_from_forge(ref: str) -> bytes:
    """``templates/agent.yaml`` of the forge's vergil-vm at *ref*; exits 1 on any failure."""
    try:
        return forge_fetch.fetch_file(forge_fetch.VM_REPO, _FORGE_TEMPLATE_PATH, ref)
    except (forge_fetch.ForgeFetchError, ForgeCredentialError) as exc:
        print(
            f"ERROR: failed to fetch {_FORGE_TEMPLATE_PATH} of {forge_fetch.VM_REPO} "
            f"at {ref!r} from the forge: {exc}",
            file=sys.stderr,
        )
        raise SystemExit(1) from exc


def fetch_template(tag: str, *, from_forge: str | None = None) -> Path:
    """Download ``agent.yaml`` from vergil-vm at *tag*. Returns temp file path.

    With *from_forge*, a ref of the forge's vergil-vm, the file is read from the
    forge's API at that ref with the human's forge credential instead (*tag* is
    then unused): GitHub holds only released states after the cutover (epic
    vergil-project/.github#2172, task 7). A failure exits 1 naming the request.
    """
    if from_forge is not None:
        content = _fetch_template_from_forge(from_forge)
    else:
        if not _TAG_PATTERN.fullmatch(tag):
            print(f"ERROR: invalid template tag '{tag}' (expected vN.N or vN.N.N)", file=sys.stderr)
            raise SystemExit(1)
        url = _TEMPLATE_URL.format(tag=tag)
        try:
            with urllib.request.urlopen(url) as resp:  # noqa: S310
                content = resp.read()
        except urllib.error.URLError as exc:
            print(f"ERROR: failed to fetch template from {url}: {exc}", file=sys.stderr)
            raise SystemExit(1) from exc

    tmp = tempfile.NamedTemporaryFile(  # noqa: SIM115
        suffix=".yaml", prefix="vergil-vm-", delete=False
    )
    tmp.write(content)
    tmp.close()
    return Path(tmp.name)


_NESTED_VIRT_REQUIREMENT = "nested virtualization requires macOS 15+ on M3-or-later Apple silicon"
_NESTED_VIRT_MIN_MACOS_MAJOR = 15
_NESTED_VIRT_MIN_APPLE_M = 3


def _nested_virt_unsupported_reason(system: str, mac_ver: str, cpu_brand: str) -> str | None:
    """Pure-logic core of nested_virt_unsupported_reason (testable without a host)."""
    if system != "Darwin":
        return f"{_NESTED_VIRT_REQUIREMENT}; host OS is {system or 'unknown'}"
    major = mac_ver.split(".", 1)[0]
    if not major.isdigit() or int(major) < _NESTED_VIRT_MIN_MACOS_MAJOR:
        return f"{_NESTED_VIRT_REQUIREMENT}; host macOS is {mac_ver or 'unknown'}"
    match = re.search(r"\bApple M(\d+)\b", cpu_brand)
    if match is None or int(match.group(1)) < _NESTED_VIRT_MIN_APPLE_M:
        return f"{_NESTED_VIRT_REQUIREMENT}; host CPU is {cpu_brand or 'unknown'}"
    return None


def nested_virt_unsupported_reason() -> str | None:
    """Return why this host cannot do nested virtualization, or None if it can.

    First line of the three-layer defense for the per-profile ``nested`` knob
    (issue #1447): abort before any build starts. Lima's own rejection is the
    backstop; the template's in-guest /dev/kvm check is the last line.
    """
    system = platform.system()
    if system != "Darwin":
        return _nested_virt_unsupported_reason(system, "", "")
    result = subprocess.run(  # noqa: S603
        ["sysctl", "-n", "machdep.cpu.brand_string"],  # noqa: S607
        check=False,
        capture_output=True,
        text=True,
    )
    # An unreadable brand string yields a reason (abort), never a silent pass.
    cpu_brand = result.stdout.strip() if result.returncode == 0 else ""
    return _nested_virt_unsupported_reason(system, platform.mac_ver()[0], cpu_brand)


# The shared VM network a forge identity's VMs join (decision record 0001 in
# vergil-project/vergil-services, ``NETWORK_MODE``): Lima's ``user-v2``, which
# needs no root-installed helper.
FORGE_NETWORK = "user-v2"

# Lima matches ``portForwards`` rules first-match-wins, so this rule, placed
# after every repository forward, turns off every automatic forward (the
# record's ``RESOLUTION``): an agent VM forwards only what its repository
# lists, and never the forge's port.
_IGNORE_ALL_FORWARDS: dict[str, object] = {
    "guestIP": "0.0.0.0",  # noqa: S104 - a Lima rule matching every guest address
    "guestIPMustBeZero": False,
    "proto": "any",
    "guestPortRange": [1, 65535],
    "ignore": True,
}


def port_forward_rules(port_forwards: list[str] | None, forge_port: int) -> list[dict[str, object]]:
    """Return a VM's Lima ``portForwards``: its repository's forwards, then ignore-all.

    Each repository ``port_forwards`` entry (``<port>|<host>:<port>``) becomes a
    rule forwarding that guest port to the same port on the Mac, ahead of the
    ignore-all rule, so it keeps working. An entry on *forge_port* exits 1,
    naming the port: only the services VM may hold the Mac's forge port, and a
    repository forward there would be forwarded to it whenever the services VM
    is stopped.
    """
    rules: list[dict[str, object]] = []
    for entry in port_forwards or []:
        port = int(entry.split("|", 1)[0])
        if port == forge_port:
            print(
                f"ERROR: port_forwards entry {entry!r} uses port {port}, the forge's port: "
                "only the services VM may hold the Mac's forge port. Use another port.",
                file=sys.stderr,
            )
            raise SystemExit(1)
        rules.append({"guestPort": port, "hostPort": port})
    rules.append(dict(_IGNORE_ALL_FORWARDS))
    return rules


def create_vm(
    instance: str,
    template: Path,
    projects_dir: str,
    *,
    cpus: int | None = None,
    memory: str | None = None,
    disk: str | None = None,
    packages: list[str] | None = None,
    apt_repos: list[dict[str, str]] | None = None,
    vagrant_plugins: list[str] | None = None,
    port_forwards: list[str] | None = None,
    fingerprint: str | None = None,
    nested: bool = False,
    forge_network: bool = False,
) -> None:
    """Create a Lima VM from *template*.

    *forge_network* attaches the shared forge network (:data:`FORGE_NETWORK`), for
    a forge identity's VM only; the static template carries no shared network.
    Every VM gets the ignore-all ``portForwards`` rule after its repository's
    own forwards (:func:`port_forward_rules`).
    """
    # Refuse a repository forward on the forge's port before anything is created.
    forge_port = forge_access.forge_port(forge_access.services_forge_origin_path())
    forwards = port_forward_rules(port_forwards, forge_port)
    claude_projects_path = Path.home() / ".claude" / "projects"
    claude_skills_path = Path.home() / ".claude" / "skills"
    claude_projects_path.mkdir(parents=True, exist_ok=True)
    claude_skills_path.mkdir(parents=True, exist_ok=True)
    claude_projects = str(claude_projects_path)
    claude_skills = str(claude_skills_path)

    args = [
        "create",
        f"--name={instance}",
        "--tty=false",
        f'--set=.mounts[0].location = "{projects_dir}"',
        f'--set=.mounts[0].mountPoint = "{projects_dir}"',
        f'--set=.mounts[1].location = "{claude_projects}"',
        f'--set=.mounts[1].mountPoint = "{claude_projects}"',
        "--set=.mounts[1].writable = true",
        f'--set=.mounts[2].location = "{claude_skills}"',
        f'--set=.mounts[2].mountPoint = "{claude_skills}"',
        "--set=.mounts[2].writable = false",
        f"--set=.portForwards = {json.dumps(forwards)}",
    ]
    if forge_network:
        args.append(f"--set=.networks = {json.dumps([{'lima': FORGE_NETWORK}])}")
    if cpus is not None:
        args.append(f"--set=.cpus = {cpus}")
    if memory is not None:
        args.append(f'--set=.memory = "{memory}"')
    if disk is not None:
        args.append(f'--set=.disk = "{disk}"')
    # The .param.* values are assembled by the shared provision_params() so the
    # same profile yields a byte-identical box on the Lima and cloud backends
    # (#1706); create_vm maps each entry to the Lima --set=.param.* form here.
    params = provision_params(
        packages=packages,
        apt_repos=apt_repos,
        vagrant_plugins=vagrant_plugins,
        port_forwards=port_forwards,
        nested=nested,
        fingerprint=fingerprint,
    )
    for key in ("EXTRA_PACKAGES", "APT_REPOS", "VAGRANT_PLUGINS", "PORT_FORWARDS"):
        if key in params:
            args.append(f'--set=.param.{key} = "{params[key]}"')
    if fingerprint:
        args.append(f'--set=.param.SPEC_FINGERPRINT = "{params["SPEC_FINGERPRINT"]}"')
    if nested:
        # Both halves together (vergil-vm#131): the Lima config knob exposes
        # /dev/kvm, the template param turns on the in-guest verification that
        # fails the build loudly when it didn't appear.
        args.append("--set=.nestedVirtualization = true")
        args.append(f'--set=.param.NESTED_VIRT = "{params["NESTED_VIRT"]}"')
    args.append(str(template))
    _limactl(*args)


_GUEST_LOG_POLL_SECS = 2.0
_HEARTBEAT_SECS = 30.0

_DURATION_RE = re.compile(r"(\d+(?:\.\d+)?)([hms])")


def _parse_duration_secs(value: str) -> float | None:
    """Parse a Go-style duration ('30m', '1h30m', '90s') to seconds, or None."""
    parts = _DURATION_RE.findall(value)
    if not parts or "".join(f"{n}{u}" for n, u in parts) != value:
        return None
    scale = {"h": 3600.0, "m": 60.0, "s": 1.0}
    return sum(float(n) * scale[u] for n, u in parts)


def _serial_dir(instance: str) -> Path:
    return Path.home() / ".lima" / instance


_META_FILE = "vergil-meta.json"


def write_instance_meta(
    instance: str, identity: str, org: str, repo: str, name: str | None = None
) -> None:
    """Record the handle beside the instance so a mangled name stays reversible.

    Lives in ``~/.lima/<instance>/``, removed when ``limactl delete --force`` deletes
    that dir. ``name`` is the optional fourth handle segment (empty for the default).

    The instance dir must already exist — ``limactl create`` makes it before this is
    called. We refuse to create it ourselves: a dir under ``~/.lima`` without a
    ``lima.yaml`` makes ``limactl`` fatally abort on *every* command, so conjuring a
    meta-only dir would poison the whole Lima home. Failing loudly turns a caller
    mistake (e.g. an un-stubbed unit test) into a test failure instead of a
    developer-host outage.
    """
    meta_dir = _serial_dir(instance)
    if not meta_dir.is_dir():
        raise FileNotFoundError(
            f"Lima instance dir {meta_dir} does not exist; refusing to write a "
            "meta-only sidecar that would poison limactl (limactl create must run "
            "first)."
        )
    payload = {
        "schema": 2,
        "identity": identity,
        "org": org,
        "repo": repo,
        "name": name or "",
    }
    (meta_dir / _META_FILE).write_text(json.dumps(payload))


def read_instance_meta(instance: str) -> dict[str, object] | None:
    """Return the instance's recorded metadata, or None if no sidecar exists.

    Carries an int ``schema``, string ``identity``/``org``/``repo``, and (schema 2+)
    a string ``name``. Raises on a malformed sidecar rather than silently falling
    back. Schema-1 sidecars (no ``name``) are read as the default instance.
    """
    path = _serial_dir(instance) / _META_FILE
    if not path.exists():
        return None
    data: dict[str, object] = json.loads(path.read_text())
    _ = (data["identity"], data["org"], data["repo"])  # fail loudly on a garbled file
    data.setdefault("name", "")
    return data


def _drain_serial_logs(serial_dir: Path, offsets: dict[Path, int]) -> None:
    """Emit complete new lines appended to the instance's serial logs.

    The serial console carries the in-guest provision output (cloud-init,
    extra-package installs, vagrant plugin builds) that ``limactl start``
    itself never prints. Partial trailing lines are held back until the
    newline arrives; *offsets* tracks per-file progress between calls.
    """
    for path in sorted(serial_dir.glob("serial*.log")):
        try:
            start = offsets.get(path, 0)
            with path.open("rb") as fh:
                fh.seek(start)
                chunk = fh.read()
        except OSError:
            continue
        cut = chunk.rfind(b"\n")
        if cut == -1:
            continue
        offsets[path] = start + cut + 1
        for raw in chunk[: cut + 1].decode("utf-8", errors="replace").splitlines():
            line = raw.strip()
            if line:
                progress.emit(f"[guest] {line}")


def _heartbeat(elapsed: float, timeout: str, budget: float | None) -> str:
    """One elapsed-vs-budget line, so an approaching timeout cliff is visible."""
    if budget:
        return f"[elapsed] {progress.format_elapsed(elapsed)} of {timeout} timeout budget"
    return f"[elapsed] {progress.format_elapsed(elapsed)}"


def _provision_monitor(
    serial_dir: Path,
    timeout: str,
    stop: threading.Event,
    *,
    poll_secs: float = _GUEST_LOG_POLL_SECS,
    heartbeat_secs: float = _HEARTBEAT_SECS,
) -> None:
    """Tail serial logs and emit a periodic heartbeat until *stop* is set."""
    progress._block_stage_signals_here()  # noqa: SLF001 - the shared helper, as the pump threads use
    offsets: dict[Path, int] = {}
    budget = _parse_duration_secs(timeout)
    started = time.monotonic()
    next_beat = heartbeat_secs
    while not stop.wait(poll_secs):
        _drain_serial_logs(serial_dir, offsets)
        elapsed = time.monotonic() - started
        if elapsed >= next_beat:
            progress.emit(_heartbeat(elapsed, timeout, budget))
            next_beat = elapsed + heartbeat_secs
    _drain_serial_logs(serial_dir, offsets)


def start_vm(instance: str, *, timeout: str = "30m") -> None:
    """Start the VM, streaming limactl output and in-guest provision progress."""
    status = vm_status(instance)
    if status == "Running":
        return
    stop = threading.Event()
    monitor = threading.Thread(
        target=_provision_monitor,
        args=(_serial_dir(instance), timeout, stop),
        daemon=True,
    )
    monitor.start()
    try:
        _limactl_stream("start", f"--timeout={timeout}", instance)
    finally:
        stop.set()
        monitor.join()


def stop_vm(instance: str) -> None:
    status = vm_status(instance)
    if status != "Running":
        return
    # Flush the guest page cache before stopping. A non-synced shutdown can
    # truncate files written just before the stop — notably the uv cache and
    # tool receipt that `install_tooling` writes immediately before the
    # rebuild's terminal `cycle-ssh` stop — which then poisons the next
    # `vrg-vm session` update (see `vm_packages._uv_tool_install`). Best-effort: a failed
    # sync must never block the stop, but surface it rather than swallow it.
    try:
        shell_run(instance, "sync")
    except subprocess.CalledProcessError:
        print(
            f"  WARNING: guest sync before stop failed for '{instance}' — stopping anyway",
            file=sys.stderr,
        )
    _limactl("stop", instance)


def delete_vm(instance: str) -> None:
    _limactl("delete", "--force", instance)


def vm_age_days(instance: str) -> float | None:
    """Return VM age in fractional days, or None if not found."""
    try:
        result = _limactl("list", "--json")
    except subprocess.CalledProcessError:
        return None
    for line in result.stdout.strip().splitlines():
        entry = json.loads(line)
        if entry.get("name") == instance:
            vm_dir = entry.get("dir", "")
            if not vm_dir:
                return None
            dir_path = Path(vm_dir)
            if not dir_path.exists():
                return None
            st = dir_path.stat()
            created: float = getattr(st, "st_birthtime", st.st_mtime)
            return (time.time() - created) / 86400
    return None
