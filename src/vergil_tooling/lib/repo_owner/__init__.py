"""Epic ownership of repos: the ownership ref, its history and its record.

Epic vergil-project/.github#1818, spec §5.1. A repo is owned by one coordinated
release task at a time, through ``refs/vergil/repo-owner``:

- :mod:`.model`: the record (:class:`.model.OwnerRecord`), its run identity and
  its errors, which are a :class:`.model.RepoOwnerError`, never a release-lock error.
- :mod:`.refs`: the ownership ref, taken create-only and given up by
  compare-and-swap; an unreadable ref reads as held.
- :mod:`.history`: the ownership history, ``refs/vergil/repo-owner-history``.

All of it goes through :mod:`vergil_tooling.lib.ref_store`, and ``vrg-git``
refuses every push under ``refs/vergil/repo-owner``.
"""
