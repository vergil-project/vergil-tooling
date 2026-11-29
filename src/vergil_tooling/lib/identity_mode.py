"""Agent identity-mode detection from VM environment.

VM provisioning (``lima.inject_credentials``) derives the mode from the
identity's name in ``identities.toml``, writes it to
``~/.config/vergil/identity-mode``, and adds a ``~/.bashrc`` line that
exports it as ``VRG_IDENTITY_MODE``. The mode determines which
allowlists and behaviors apply in identity-aware tools (``vrg-gh``,
``vrg-submit-pr``, ``vrg-git``).

Detection falls back from the environment variable to the mode file to
the presence of provisioned App credentials, so an agent VM resolves to
an agent mode even when the shell never sourced the export — bare
credentials with no recorded mode resolve to USER (the most-gated
mode), never HUMAN.

``VRG_IDENTITY_MODE`` is a Layer 1 ergonomic, not a security control.
An adversarial agent that becomes root inside the VM can set or unset
it; doing so only relaxes soft-gate allowlists. The real identity
boundary is the GitHub App credential provisioned to the VM, which no
value of this variable can change. See the design spec's Three-Layer
Security Model.

The ``automation`` mode is different: it is detected from the credential,
never from a mode signal. ``VRG_AUTOMATION_APP`` names the org automation App
and only decides whether verification runs; the token must then prove it is
that App's installation token. See :mod:`vergil_tooling.lib.automation_identity`
for the check and for what it trusts. No ``VRG_IDENTITY_MODE`` value or mode
file can select ``automation``: such a value is unrecognized and falls through.

This module covers in-VM *runtime* mode detection. It is distinct from
``vergil_tooling.lib.identity``, which parses the host-side
``identities.toml`` provisioning configuration.
"""

from __future__ import annotations

import enum
import os
from dataclasses import dataclass
from pathlib import Path

from vergil_tooling.lib import automation_identity


class IdentityMode(enum.Enum):
    HUMAN = "human"
    USER = "user"
    AUDIT = "audit"
    AUTOMATION = "automation"


class Signal(enum.Enum):
    """A source the resolver consults, in fallback order."""

    AUTOMATION_APP = "automation-app"
    ENV_VAR = "env-var"
    MODE_FILE = "mode-file"
    APP_KEY = "app-pem"
    APP_ID = "app-id"
    DEFAULT = "default"


_AGENT_MODES = frozenset({IdentityMode.USER, IdentityMode.AUDIT})
# The modes a mode signal (the env var or the mode file) may name. AUTOMATION
# is absent: it comes only from a verified credential.
_SIGNAL_MODES = frozenset({IdentityMode.HUMAN, *_AGENT_MODES})


class ContradictoryIdentityError(automation_identity.AutomationIdentityError):
    """A credential verified as the automation App alongside an agent signal."""


_ENV_VAR = "VRG_IDENTITY_MODE"
_APP_ID_VAR = "VRG_APP_ID"

_MODE_FILE = "~/.config/vergil/identity-mode"
_APP_KEY_FILE = "~/.config/vergil/app.pem"


@dataclass(frozen=True)
class SignalReading:
    """The state of one resolution signal at a point in time.

    ``present`` is True when the signal exists at all (env var set,
    file on disk). ``implied`` is the mode that signal asserts when it
    is both present and recognizable — ``None`` for an absent signal or
    a present-but-unparseable value (e.g. a garbage mode file), which is
    why the resolver falls through it.
    """

    signal: Signal
    detail: str
    present: bool
    implied: IdentityMode | None


@dataclass(frozen=True)
class Resolution:
    """The resolved mode plus the full evidence it was resolved from."""

    mode: IdentityMode
    resolved_by: Signal
    readings: tuple[SignalReading, ...]

    @property
    def disagreement(self) -> bool:
        """True when present signals imply more than one distinct mode.

        These are exactly the conditions that precede a misread — e.g.
        an env var saying ``human`` while a provisioned ``app.pem``
        implies ``user``.
        """
        implied = {r.implied for r in self.readings if r.present and r.implied is not None}
        return len(implied) > 1


def _parse_mode(raw: str) -> IdentityMode | None:
    raw = raw.strip().lower()
    if not raw:
        return None
    try:
        mode = IdentityMode(raw)
    except ValueError:
        return None
    return mode if mode in _SIGNAL_MODES else None


def _read_signals() -> list[SignalReading]:
    """Gather every resolution signal's current state, in fallback order."""
    env_raw = os.environ.get(_ENV_VAR, "")
    mode_file = Path(_MODE_FILE).expanduser()
    file_present = mode_file.exists()
    app_key_present = Path(_APP_KEY_FILE).expanduser().exists()
    app_id_raw = os.environ.get(_APP_ID_VAR, "")
    return [
        SignalReading(
            signal=Signal.ENV_VAR,
            detail=f"${_ENV_VAR}",
            present=bool(env_raw.strip()),
            implied=_parse_mode(env_raw),
        ),
        SignalReading(
            signal=Signal.MODE_FILE,
            detail=_MODE_FILE,
            present=file_present,
            implied=_parse_mode(mode_file.read_text()) if file_present else None,
        ),
        SignalReading(
            signal=Signal.APP_KEY,
            detail=_APP_KEY_FILE,
            present=app_key_present,
            implied=IdentityMode.USER if app_key_present else None,
        ),
        SignalReading(
            signal=Signal.APP_ID,
            detail=f"${_APP_ID_VAR}",
            present=bool(app_id_raw.strip()),
            implied=IdentityMode.USER if app_id_raw.strip() else None,
        ),
    ]


def resolve() -> Resolution:
    """Resolve the identity mode and record the evidence behind it.

    This is the single source of truth for identity resolution; both
    :func:`current_mode` and the ``vrg-whoami`` CLI consult it. The
    fallback order is:

    0. ``VRG_AUTOMATION_APP`` set: the token must verify as that App's
       installation token (:func:`automation_identity.verify_token_is_app`),
       and no agent signal may be present; then AUTOMATION. Anything else
       raises :class:`automation_identity.AutomationIdentityError`.
    1. ``VRG_IDENTITY_MODE`` environment variable (valid value)
    2. ``~/.config/vergil/identity-mode`` written by VM provisioning
    3. presence of ``~/.config/vergil/app.pem`` (provisioned App
       credential) implies an agent VM and resolves to USER
    4. ``VRG_APP_ID`` environment variable resolves to USER
    5. HUMAN

    Without ``VRG_AUTOMATION_APP``, steps 1-5 run exactly as before and no
    network request is made. The first present, recognizable signal wins.
    An unset env var or a present-but-unparseable value is *not* a vote for
    HUMAN — it means "fall through to the next signal."
    """
    readings = _read_signals()
    slug = automation_identity.env_slug()
    if slug is not None:
        return _resolve_automation(slug, readings)
    for reading in readings:
        if reading.present and reading.implied is not None:
            return Resolution(
                mode=reading.implied,
                resolved_by=reading.signal,
                readings=tuple(readings),
            )
    return Resolution(
        mode=IdentityMode.HUMAN,
        resolved_by=Signal.DEFAULT,
        readings=tuple(readings),
    )


def _resolve_automation(slug: str, readings: list[SignalReading]) -> Resolution:
    """Resolve to AUTOMATION for a verified *slug* token, or raise."""
    automation_identity.verify_token_is_app(slug)
    agent = [r for r in readings if r.present and r.implied in _AGENT_MODES]
    if agent:
        named = ", ".join(f"{r.detail}={r.implied.value}" for r in agent if r.implied is not None)
        msg = (
            f"identity signals contradict: the token is verified as the automation App "
            f"{slug!r} (${automation_identity.AUTOMATION_ENV}), but an agent identity "
            f"signal is also present ({named}). The automation identity is never used "
            "for agent work."
        )
        raise ContradictoryIdentityError(msg)
    automation = SignalReading(
        signal=Signal.AUTOMATION_APP,
        detail=f"${automation_identity.AUTOMATION_ENV}={slug}",
        present=True,
        implied=IdentityMode.AUTOMATION,
    )
    return Resolution(
        mode=IdentityMode.AUTOMATION,
        resolved_by=Signal.AUTOMATION_APP,
        readings=(automation, *readings),
    )


def current_mode() -> IdentityMode:
    """Detect the current identity mode from the environment.

    Thin wrapper over :func:`resolve`; see it for the resolution order.
    """
    return resolve().mode


def is_agent() -> bool:
    """Return True if running as any agent identity (never for AUTOMATION)."""
    return current_mode() in _AGENT_MODES


def is_automation() -> bool:
    """Return True if running as the verified org automation App."""
    return current_mode() == IdentityMode.AUTOMATION


def any_agent_signal() -> bool:
    """Return True when **any** resolution signal implies an agent identity.

    Unlike :func:`resolve`, where the first present signal wins, this is the
    fail-closed reading for guards that must not be talked out of their
    refusal: a ``VRG_IDENTITY_MODE=human`` value cannot override a provisioned
    agent signal (the mode file, ``app.pem`` or ``VRG_APP_ID``). Used by the
    local-settings guard (epic vergil-project/.github#558); the wider resolver
    question is vergil-project/.github#593.
    """
    return any(reading.present and reading.implied in _AGENT_MODES for reading in _read_signals())


def agent_indicated() -> bool:
    """Return True when an agent identity is indicated, failing closed.

    The shared check a human-only command refuses on: ``is_agent() or
    any_agent_signal()``. With ``VRG_AUTOMATION_APP`` unset it makes no network
    call. With it set, ``is_agent()`` runs :func:`resolve`, which verifies the
    token, so this raises :class:`automation_identity.AutomationIdentityError`
    (:class:`ContradictoryIdentityError` when a verified token sits alongside an
    agent signal) rather than returning a value, when verification fails or
    contradicts an agent signal. A caller exits with that error; it never treats
    the raise as a refusal or a pass. ``is_agent()`` is kept for parity with the
    inline copies of this check; ``any_agent_signal()`` carries the decision.
    """
    return is_agent() or any_agent_signal()


def is_human() -> bool:
    """Return True if running as the human (Chief Steward); never for AUTOMATION."""
    return current_mode() == IdentityMode.HUMAN
