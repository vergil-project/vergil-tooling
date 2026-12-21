"""The cross-repo issue coordinate: an ``owner``, a ``repo`` and a ``number``.

A leaf module (standard library only). :mod:`vergil_tooling.lib.epics` defines
its callers' ``IssueRef`` through this module and re-exports it, so
``epics.IssueRef`` is unchanged. It lives here, not in ``epics``, because
:mod:`vergil_tooling.lib.trust` names an issue and ``epics`` imports ``trust``:
a name ``trust`` took from ``epics`` would be a circular import.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class IssueRef:
    """A cross-repo issue coordinate."""

    owner: str
    repo: str
    number: int

    @property
    def slug(self) -> str:
        return f"{self.owner}/{self.repo}#{self.number}"
