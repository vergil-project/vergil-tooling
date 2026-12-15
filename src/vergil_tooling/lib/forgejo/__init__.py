"""A minimal Forgejo client for the local forge (epic vergil-project/.github#2172).

Deliberately small: no continuation epics, proxy epics, trust layer or retry
machinery (the epic's "No GitHub workarounds on the Forgejo side" constraint).
:mod:`vergil_tooling.lib.forgejo.client` is the HTTP client and credential
choice; :mod:`vergil_tooling.lib.forgejo.issues` is the issue operations.
"""
