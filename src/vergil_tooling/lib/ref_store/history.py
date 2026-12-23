"""An appended history ref: one commit per entry, each on the entry before it.

Spec §5.2 of epic vergil-project/.github#1664, generalized by §5.1 of epic
vergil-project/.github#1818. An entry is a one-file commit whose file is the
entry's JSON object (sorted keys, two-space indent) and whose parent is the
entry before it. An append is a compare-and-swap against the tip it was built
on, rebuilt on the new tip when another append won, and a failed push whose
entry landed (alone or under entries appended since) is a success, never a
second copy. Like the ref it extends, the history is read with no
trusted-author check.

Each store names its own actions and fields and passes its own error classes.
"""

from __future__ import annotations

import json
import subprocess
from typing import TYPE_CHECKING, Protocol

from vergil_tooling.lib import git
from vergil_tooling.lib.process_errors import error_text
from vergil_tooling.lib.ref_store import transport

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from contextlib import AbstractContextManager
    from pathlib import Path

#: How many times an append is rebuilt on a tip another append moved.
_APPEND_ATTEMPTS = 5


class RefOps(Protocol):
    """The ref primitives a history reads and writes through, bound to no error class.

    The signatures are those of :mod:`.transport` with its failure classes
    already given, as a store's own ref module exposes them. The scratch
    repository is not among them: the history makes its own, with the origin
    its caller gave it.
    """

    def remote_sha(self, where: Path, ref: str) -> str | None:
        """The sha *ref* has on origin, ``None`` when absent."""

    def fetch(self, where: Path, ref: str) -> str:
        """Fetch *ref* into the scratch repository; the sha fetched."""

    def read_file(self, where: Path, sha: str, filename: str) -> str:
        """The text of *filename* in commit *sha*."""

    def build(
        self,
        where: Path,
        text: str,
        filename: str,
        message: str,
        *,
        parent: str | None = None,
    ) -> str:
        """Build the one-file commit a write pushes; its sha."""

    def write_ref(self, where: Path, ref: str, *, new: str | None, expected: str | None) -> bool:
        """Set *ref* to *new* if it is at *expected*; False on a lease mismatch."""


class _BoundTransport:
    """The shared transport with *read_error* and *write_error* given, as :class:`RefOps`."""

    def __init__(self, read_error: type[Exception], write_error: type[Exception]) -> None:
        self._read = read_error
        self._write = write_error

    def remote_sha(self, where: Path, ref: str) -> str | None:
        return transport.remote_sha(where, ref, read_error=self._read)

    def fetch(self, where: Path, ref: str) -> str:
        return transport.fetch(where, ref, read_error=self._read)

    def read_file(self, where: Path, sha: str, filename: str) -> str:
        return transport.read_file(where, sha, filename, read_error=self._read)

    def build(
        self,
        where: Path,
        text: str,
        filename: str,
        message: str,
        *,
        parent: str | None = None,
    ) -> str:
        return transport.build(
            where, text, filename, message, write_error=self._write, parent=parent
        )

    def write_ref(self, where: Path, ref: str, *, new: str | None, expected: str | None) -> bool:
        return transport.write_ref(
            where,
            ref,
            new=new,
            expected=expected,
            read_error=self._read,
            write_error=self._write,
        )


class AppendedHistory:
    """The history ref *ref*, whose entries are files *filename* with exactly *fields*.

    *actions* are the only values an entry's ``action`` field may take. A read
    raises *read_error* on any failure; an append raises *write_error*. The ref
    primitives come from *ops* (a store's own ref module, so that its patches
    apply here too), or from :mod:`.transport` bound to the two error classes.

    *origin_url* names the URL a repo's history lives on, given the repo
    (``<owner>/<repo>``). It is required: the history never assumes where its
    refs are.
    """

    def __init__(
        self,
        ref: str,
        filename: str,
        actions: tuple[str, ...],
        fields: tuple[str, ...],
        message_prefix: str,
        *,
        read_error: type[Exception],
        write_error: type[Exception],
        origin_url: Callable[[str], str],
        ops: RefOps | None = None,
    ) -> None:
        self.ref = ref
        self.filename = filename
        self.actions = actions
        self.fields = fields
        self.message_prefix = message_prefix
        self.read_error = read_error
        self.write_error = write_error
        self._origin_url = origin_url
        self._ops: RefOps = ops if ops is not None else _BoundTransport(read_error, write_error)

    def _scratch(self, repo: str, error: type[Exception]) -> AbstractContextManager[Path]:
        """A scratch repository whose origin is the one *origin_url* names for *repo*."""
        return transport.scratch(repo, error, origin=self._origin_url(repo))

    def _check(self, entry: Mapping[str, str | list[str]]) -> None:
        if entry.get("action") not in self.actions:
            msg = f"action is {entry.get('action')!r}, not one of {', '.join(self.actions)}"
            raise ValueError(msg)
        if set(entry) != set(self.fields):
            msg = f"entry fields are {sorted(entry)}, not {sorted(self.fields)}"
            raise ValueError(msg)

    def _parse(self, text: str, sha: str) -> dict[str, str | list[str]]:
        what = f"{self.ref} entry {sha}"
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            msg = f"{what} is not valid JSON: {exc}"
            raise self.read_error(msg) from None
        if not isinstance(data, dict) or set(data) != set(self.fields):
            msg = f"{what} is not a history entry"
            raise self.read_error(msg)
        if data.get("action") not in self.actions:
            msg = (
                f"{what} is not valid: action is {data.get('action')!r}, not one of "
                f"{', '.join(self.actions)}"
            )
            raise self.read_error(msg)
        for value in data.values():
            if not isinstance(value, str) and not (
                isinstance(value, list) and all(isinstance(item, str) for item in value)
            ):
                msg = f"{what} has a field of the wrong type"
                raise self.read_error(msg)
        checked: dict[str, str | list[str]] = data
        return checked

    def read(self, repo: str) -> list[dict[str, str | list[str]]]:
        """Every entry in *repo*'s history, oldest first; *read_error* on any failure."""
        with self._scratch(repo, self.read_error) as where:
            if self._ops.remote_sha(where, self.ref) is None:
                return []
            tip = self._ops.fetch(where, self.ref)
            try:
                shas = git.read_output("-C", str(where), "rev-list", "--reverse", tip).split()
            except subprocess.CalledProcessError as exc:
                msg = f"listing {self.ref} failed: {error_text(exc)}"
                raise self.read_error(msg) from exc
            return [
                self._parse(self._ops.read_file(where, sha, self.filename), sha) for sha in shas
            ]

    def _tip(self, where: Path) -> str | None:
        """The history's tip on origin, fetched with its history; ``None`` when it has none."""
        try:
            if self._ops.remote_sha(where, self.ref) is None:
                return None
            return self._ops.fetch(where, self.ref)
        except self.read_error as exc:
            msg = f"appending to {self.ref}: {exc}"
            raise self.write_error(msg) from exc

    def _buried(self, where: Path, built: str) -> bool:
        """Whether *built* landed, under entries appended since, in the history now on origin."""
        tip = self._tip(where)
        if tip is None:
            return False
        try:
            return git.is_ancestor(built, tip, repo=where)
        except subprocess.CalledProcessError as exc:
            msg = (
                f"appending to {self.ref}: checking {built} against the tip"
                f" failed: {error_text(exc)}"
            )
            raise self.write_error(msg) from exc

    def append(self, repo: str, entry: Mapping[str, str | list[str]]) -> None:
        """Append *entry* to *repo*'s history by compare-and-swap.

        Rebuilt on the new tip when another append won, up to a bound past which
        it raises *write_error*. A failed push whose entry landed is a success.
        """
        self._check(entry)
        text = json.dumps(dict(entry), indent=2, sort_keys=True) + "\n"
        message = f"{self.message_prefix} {entry['action']}"
        with self._scratch(repo, self.write_error) as where:
            for _attempt in range(_APPEND_ATTEMPTS):
                tip = self._tip(where)
                built = self._ops.build(where, text, self.filename, message, parent=tip)
                if self._ops.write_ref(where, self.ref, new=built, expected=tip):
                    return
                if self._buried(where, built):
                    return
            msg = f"appending to {self.ref} lost to a concurrent append {_APPEND_ATTEMPTS} times"
            raise self.write_error(msg)
