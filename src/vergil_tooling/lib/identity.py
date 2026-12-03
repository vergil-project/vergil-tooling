"""Parse identity VM configuration from ``identities.toml``."""

from __future__ import annotations

import re
import sys
import tomllib
from dataclasses import dataclass
from dataclasses import field as dc_field
from pathlib import Path

from vergil_tooling.lib.trusted_authors import STANZA as _TRUSTED_AUTHORS_STANZA
from vergil_tooling.lib.trusted_authors import TrustedAuthors, orgs_table, parse_trusted_authors

_SIZE_PATTERN = re.compile(r"^\d+GiB$")

# The recency window was removed (the session list groups by name instead). A
# value left in identities.toml is ignored with a warning, never refused.
_REMOVED_SESSION_RECENT_DAYS = "session_recent_days"


@dataclass
class Identity:
    vm_instance: str
    auth_type: str = "app"
    mode: str = ""  # "user" / "audit", derived from the stanza name at load time
    app_id: str = ""
    private_key_path: str = ""
    claude_token_path: str = ""
    conan_audit_token_path: str = ""
    projects_dir: str = ""
    vergil: str = ""
    vergil_vm: str = ""
    model: str = ""
    cpus: int | None = None
    memory: str | None = None
    disk: str | None = None
    overrides: dict[tuple[str, str], dict[str, object]] = dc_field(default_factory=dict)


@dataclass
class IdentityConfig:
    identities: dict[str, Identity]
    default_identity: str | None = None
    vergil: str = ""
    vergil_vm: str = ""
    model: str = ""
    # The optional [trusted_authors] stanza with the [orgs.*] stanzas; None
    # when the host has no [trusted_authors] stanza.
    trusted_authors: TrustedAuthors | None = None
    # The host's home directory, shared with every VM (absolute, ``~``
    # expanded); None when ``identities.toml`` has no top-level ``shared_root``.
    shared_root: str | None = None
    # The global projects directory, absolute. Resolved in ``__post_init__``:
    # the top-level value, else (transition) the per-identity value every
    # identity that sets one agrees on, else "".
    projects_dir: str = ""

    def __post_init__(self) -> None:
        self.projects_dir = _resolve_projects_dir(self.projects_dir, self.identities)


def _expand(value: object) -> str:
    """Expand a leading ``~`` to an absolute path; keep an empty value as ``""``."""
    return str(Path(str(value)).expanduser()) if value else ""


def _resolve_projects_dir(top_level: str, identities: dict[str, Identity]) -> str:
    """Return the global ``projects_dir``, reading both layouts during the transition.

    The top-level value wins; with none, the per-identity value, which every
    identity that sets one must share. Identities that disagree, or a
    per-identity value that differs from the top-level one, refuse. With no
    value anywhere the result is ``""`` and the refusal stays with the caller
    that needs a directory.
    """
    per_identity = {
        name: identity.projects_dir
        for name, identity in identities.items()
        if identity.projects_dir
    }
    if top_level:
        differing = sorted(name for name, value in per_identity.items() if value != top_level)
        if differing:
            names = ", ".join(repr(n) for n in differing)
            print(
                f"ERROR: identities {names} set a projects_dir that differs from the "
                f"top-level projects_dir ({top_level!r}) in identities.toml; "
                "remove the per-identity value or make them agree",
                file=sys.stderr,
            )
            raise SystemExit(1)
        return top_level
    if len(set(per_identity.values())) > 1:
        listing = ", ".join(f"{n}={v!r}" for n, v in sorted(per_identity.items()))
        print(
            f"ERROR: identities in identities.toml disagree on projects_dir ({listing}); "
            "set one top-level projects_dir",
            file=sys.stderr,
        )
        raise SystemExit(1)
    return next(iter(per_identity.values()), "")


def _warn_removed_session_recent_days(path: Path, raw: dict[str, object]) -> None:
    """Warn, naming each place it is set, that ``session_recent_days`` is removed and ignored."""
    places: list[str] = []
    if _REMOVED_SESSION_RECENT_DAYS in raw:
        places.append("top level")
    identities = raw.get("identities", {})
    if isinstance(identities, dict):
        places.extend(
            f"identity '{name}'"
            for name, data in identities.items()
            if isinstance(data, dict) and _REMOVED_SESSION_RECENT_DAYS in data
        )
    if places:
        print(
            f"WARNING: {path}: {_REMOVED_SESSION_RECENT_DAYS} is removed and ignored "
            f"(set at {', '.join(places)}); the session list shows every name. "
            f"Delete the {_REMOVED_SESSION_RECENT_DAYS} line from identities.toml.",
            file=sys.stderr,
        )


_VALID_AUTH_TYPES = ("app", "none")


def _validate_auth_type(name: str, identity: Identity) -> None:
    if identity.auth_type not in _VALID_AUTH_TYPES:
        print(
            f"ERROR: identity '{name}': auth_type must be one of "
            f"{', '.join(_VALID_AUTH_TYPES)}, got {identity.auth_type!r}",
            file=sys.stderr,
        )
        raise SystemExit(1)


def _validate_identity_resources(name: str, identity: Identity) -> None:
    if identity.cpus is not None and (not isinstance(identity.cpus, int) or identity.cpus < 1):
        print(
            f"ERROR: identity '{name}': cpus must be a positive integer, got {identity.cpus!r}",
            file=sys.stderr,
        )
        raise SystemExit(1)
    for field in ("memory", "disk"):
        value = getattr(identity, field)
        if value is not None and not _SIZE_PATTERN.fullmatch(value):
            print(
                f"ERROR: identity '{name}': {field} must be '<number>GiB'"
                f' (e.g., "32GiB"), got {value!r}',
                file=sys.stderr,
            )
            raise SystemExit(1)


def derive_identity_mode(name: str) -> str:
    """Derive the identity mode (``"user"`` or ``"audit"``) from an identity name.

    The dual-identity convention names stanzas ``vergil-user`` and
    ``vergil-audit``; the role token in the name is the mode. Returns
    ``""`` when the name contains neither token or both — callers that
    require a mode (VM provisioning) must fail loudly on ``""`` rather
    than guess.
    """
    has_user = "user" in name
    has_audit = "audit" in name
    if has_user == has_audit:
        return ""
    return "user" if has_user else "audit"


def load_config(path: Path) -> IdentityConfig:
    if not path.exists():
        print(f"ERROR: identity config not found: {path}", file=sys.stderr)
        raise SystemExit(1)

    with path.open("rb") as f:
        raw = tomllib.load(f)

    default_identity = raw.get("default_identity")
    vergil = raw.get("vergil", "")
    vergil_vm = raw.get("vergil-vm", "")
    model = raw.get("model", "")
    _warn_removed_session_recent_days(path, raw)

    trusted_authors = _load_trusted_authors_stanza(path, raw)

    identities: dict[str, Identity] = {}
    for name, data in raw.get("identities", {}).items():
        # Nested [identities.<id>.<org>.<repo>] tables appear as dict-of-dict values in
        # `data`; scalar identity fields (cpus, etc.) are non-dict and are skipped.
        overrides: dict[tuple[str, str], dict[str, object]] = {}
        for org_key, org_val in data.items():
            if not isinstance(org_val, dict):
                continue
            for repo_key, repo_val in org_val.items():
                if isinstance(repo_val, dict):
                    overrides[(org_key, repo_key)] = repo_val

        # Expand a leading ~ at load so every consumer gets an absolute path:
        # Lima rejects a mountPoint starting with ~, and on-disk vergil.toml
        # lookups (Path joins) won't resolve a literal ~. Keep "" as "" so the
        # downstream "no projects_dir configured" check still fires.
        projects_dir = _expand(data.get("projects_dir", ""))

        identities[name] = Identity(
            vm_instance=data["vm_instance"],
            auth_type=data.get("auth_type", "app"),
            mode=derive_identity_mode(name),
            app_id=str(data.get("app_id", "")),
            private_key_path=data.get("private_key_path", ""),
            claude_token_path=data.get("claude_token_path", ""),
            conan_audit_token_path=data.get("conan_audit_token_path", ""),
            projects_dir=projects_dir,
            vergil=data.get("vergil", ""),
            vergil_vm=data.get("vergil-vm", ""),
            model=data.get("model", ""),
            cpus=data.get("cpus"),
            memory=data.get("memory"),
            disk=data.get("disk"),
            overrides=overrides,
        )
        _validate_auth_type(name, identities[name])
        _validate_identity_resources(name, identities[name])
    return IdentityConfig(
        identities=identities,
        default_identity=default_identity,
        vergil=vergil,
        vergil_vm=vergil_vm,
        model=model,
        trusted_authors=trusted_authors,
        shared_root=_expand(raw.get("shared_root", "")) or None,
        projects_dir=_expand(raw.get("projects_dir", "")),
    )


def _load_trusted_authors_stanza(path: Path, raw: dict[str, object]) -> TrustedAuthors | None:
    """Parse the optional [trusted_authors] stanza with the [orgs.*] stanzas.

    Exits loudly when the stanza is invalid or no org stanza accompanies it.
    """
    stanza = raw.get(_TRUSTED_AUTHORS_STANZA)
    if stanza is None:
        return None
    if not isinstance(stanza, dict):
        print(f"ERROR: {path}: [trusted_authors] must be a table", file=sys.stderr)
        raise SystemExit(1)
    try:
        return parse_trusted_authors(stanza, orgs_table(raw))
    except ValueError as exc:
        print(f"ERROR: {path}: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


def default_config_path() -> Path:
    return Path.home() / ".config" / "vergil" / "identities.toml"


def resolve_identity(config: IdentityConfig, name: str | None = None) -> Identity:
    if name is not None:
        if name not in config.identities:
            print(f"ERROR: identity '{name}' not found", file=sys.stderr)
            raise SystemExit(1)
        return config.identities[name]

    if config.default_identity is not None:
        if config.default_identity not in config.identities:
            print(
                f"ERROR: default_identity '{config.default_identity}' not found",
                file=sys.stderr,
            )
            raise SystemExit(1)
        return config.identities[config.default_identity]

    if len(config.identities) == 1:
        return next(iter(config.identities.values()))

    print(
        "ERROR: multiple identities configured — use --identity to select one",
        file=sys.stderr,
    )
    raise SystemExit(1)


def resolve_identity_by_name(
    config: IdentityConfig, name: str | None = None
) -> tuple[str, Identity]:
    if name is not None:
        if name not in config.identities:
            print(f"ERROR: identity '{name}' not found", file=sys.stderr)
            raise SystemExit(1)
        return name, config.identities[name]

    if config.default_identity is not None:
        if config.default_identity not in config.identities:
            print(
                f"ERROR: default_identity '{config.default_identity}' not found",
                file=sys.stderr,
            )
            raise SystemExit(1)
        return config.default_identity, config.identities[config.default_identity]

    if len(config.identities) == 1:
        key = next(iter(config.identities))
        return key, config.identities[key]

    print(
        "ERROR: multiple identities configured — use --identity to select one",
        file=sys.stderr,
    )
    raise SystemExit(1)


def resolve_vergil_version(config: IdentityConfig, identity: Identity) -> str:
    """Return the vergil ecosystem version: identity-level, then config-level."""
    if identity.vergil:
        return identity.vergil
    if config.vergil:
        return config.vergil
    print("ERROR: no 'vergil' version configured in identities.toml", file=sys.stderr)
    raise SystemExit(1)


def resolve_vm_tag(config: IdentityConfig, identity: Identity) -> str:
    """Return the VM template tag: identity vergil-vm, config vergil-vm, then vergil."""
    if identity.vergil_vm:
        return identity.vergil_vm
    if config.vergil_vm:
        return config.vergil_vm
    return resolve_vergil_version(config, identity)


def resolve_model(config: IdentityConfig, identity: Identity, cli_model: str = "") -> str:
    """Return the Claude model: CLI override, then identity, then config-level.

    Returns ``""`` when none is configured, meaning no ``--model`` flag is passed.
    """
    if cli_model:
        return cli_model
    if identity.model:
        return identity.model
    return config.model


def resolve_workspace(path: str, projects_dir: str) -> str:
    if path.startswith("/"):
        return path
    return f"{projects_dir}/{path}"
