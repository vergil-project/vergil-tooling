"""The checkpoint a resumable Capture keeps between runs (#5911).

A Capture reads an org page by page. As each page is read and parsed, its items
and the cursor of the next page are written to a checkpoint file, so a run cut
short (by GitHub's rate limit, say) resumes from the last page it finished
instead of from the first repo. The sections are one per connection paged: the
org's repos under ``repos``, and each repo's issues, pull requests and releases
under ``<repo>/issues``, ``<repo>/pulls`` and ``<repo>/releases``. A section is
done once its last page is read.

The file holds the text of every item read, so it is created at mode 0600.

The file records the identity of the read (the org, a hash of the accounts file
and the tool version). A file written for another identity is refused, never
reused. A finished read discards the file, so a later run always starts from
GitHub.
"""

from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pathlib import Path

#: The file format's version. Version 2 saves each author's GitHub numeric ID, which
#: version 1 did not, so a version-1 checkpoint is refused rather than read without it.
FORMAT_VERSION = 2

#: The file's mode: owner read and write only, as it holds the text Capture reads.
_MODE = 0o600


class CheckpointError(RuntimeError):
    """A checkpoint that cannot be resumed from: unusable, or written for another read."""


def _unusable(path: Path, why: str) -> CheckpointError:
    return CheckpointError(f"{path} is not a usable checkpoint ({why}); delete it to start again")


def _usable_section(section: object) -> bool:
    """Whether *section* is a section a checkpoint may hold: items, a cursor and a done flag."""
    if not isinstance(section, dict):
        return False
    items, done, after = section.get("items"), section.get("done"), section.get("after")
    if not isinstance(items, list) or not isinstance(done, bool):
        return False
    if after is None:
        return done  # a section with no cursor is only usable once it is done
    return isinstance(after, str)


def _load(path: Path) -> dict[str, Any]:
    """The data of the checkpoint file at *path*, checked to be one this version can resume from."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise _unusable(path, f"cannot be read: {exc}") from exc
    if not isinstance(data, dict):
        raise _unusable(path, "not a JSON object")
    if type(data.get("format")) is not int or data["format"] != FORMAT_VERSION:
        raise _unusable(path, f"not format {FORMAT_VERSION}")
    if not isinstance(data.get("identity"), dict):
        raise _unusable(path, "no identity object")
    sections = data.get("sections")
    if not isinstance(sections, dict):
        raise _unusable(path, "no sections object")
    for key, section in sections.items():
        if not _usable_section(section):
            raise _unusable(path, f"section {key!r} is malformed")
    return data


def _same_identity(path: Path, stored: dict[str, Any], identity: dict[str, str]) -> None:
    if stored == identity:
        return
    differing = sorted(k for k in set(stored) | set(identity) if stored.get(k) != identity.get(k))
    raise CheckpointError(
        f"{path} was written for a different {', '.join(differing)}; delete it to start again,"
        " or name another with --state"
    )


class Checkpoint:
    """The progress of one Capture, saved in the file at *path* after every page.

    *identity* names the read (the org, the accounts file's hash, the tool version).
    If the file exists it is loaded and must have been written for the same identity;
    :attr:`resumed` says so. A file that cannot be used, or was written for another
    identity, raises :class:`CheckpointError`.
    """

    def __init__(self, path: Path, identity: dict[str, str]) -> None:
        self.path = path
        self.identity = identity
        self.resumed = path.exists()
        self.sections: dict[str, dict[str, Any]] = {}
        if self.resumed:
            data = _load(path)
            _same_identity(path, data["identity"], identity)
            self.sections = data["sections"]

    def section(self, key: str) -> dict[str, Any] | None:
        """The saved section *key*, or None if none was saved."""
        return self.sections.get(key)

    def record(self, key: str, items: list[Any], after: str | None, *, done: bool) -> None:
        """Append *items* to section *key*, set its next-page cursor and done flag, and save."""
        section = self.sections.setdefault(key, {"items": [], "after": None, "done": False})
        section["items"].extend(items)
        section["after"] = after
        section["done"] = done
        self._save()

    def discard(self) -> None:
        """Remove the checkpoint file, if there is one: the read it held is finished."""
        self.path.unlink(missing_ok=True)

    def _save(self) -> None:
        """Write the file to ``<path>.partial``, then move it over the file.

        A write cut short leaves the previous file in place. The file holds the text
        of every item read, so it is created owner-only (mode 0600): the mode is set
        on the open file, so neither the umask nor a leftover partial file can widen it.
        """
        body = json.dumps(
            {"format": FORMAT_VERSION, "identity": self.identity, "sections": self.sections},
            sort_keys=True,
        )
        partial = self.path.with_name(f"{self.path.name}.partial")
        fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, _MODE)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            os.fchmod(handle.fileno(), _MODE)
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
        partial.replace(self.path)
