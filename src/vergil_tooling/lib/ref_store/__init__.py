"""The ref-agnostic helpers every ``refs/vergil/*`` store is built on.

Epic vergil-project/.github#1818, spec §5.1. The release lock (:mod:`..release_lock`)
and the repo ownership record (:mod:`..repo_owner`) both keep their state in refs
on a repo's origin, and both need the same primitives:

- :mod:`.transport`: a scratch repository whose ``origin`` is the repo, the reads,
  the one-file commit builder and the create-only and compare-and-swap writes.
- :mod:`.history`: an appended history ref, one commit per entry.

Neither module defines an error class. Every function that can fail takes the
read or write class it raises, so each store raises its own errors.
"""
