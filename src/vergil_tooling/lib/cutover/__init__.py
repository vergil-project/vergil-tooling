"""The cutover tools that move an org from GitHub to the local Forgejo.

``vrg-cutover`` (epic vergil-project/.github#2172, spec section 7.3) reads an
org's links and outside-authored content from GitHub (:mod:`.capture`), keeps
them in the link graph file (:mod:`.graph`), and tells the fleet's accounts
from everyone else by a TOML file, never by names in code (:mod:`.accounts`).
"""
