"""Read a file or an archive of a forge repository at a ref (epic #2172, task 7).

``vrg-vm --from-forge <ref>`` reads vergil-vm's Lima template and OpenTofu module
archive from the forge's API instead of GitHub, which holds only released states
after the cutover. It runs on the host, so the credential is the human's own
(:func:`vergil_tooling.lib.forgejo.client.forge_client`): no agent token, and no
identity's ``forge_token_path``, is read.
"""

from __future__ import annotations

import urllib.parse

from vergil_tooling.lib import tooling_install
from vergil_tooling.lib.forgejo.client import ForgejoError, forge_client

VM_REPO = "vergil-project/vergil-vm"


class ForgeFetchError(RuntimeError):
    """A ref is not a ref name, or the forge did not return the file or archive."""


def _checked(ref: str) -> str:
    try:
        tooling_install.check_forge_ref(ref)
    except tooling_install.ToolingInstallError as exc:
        raise ForgeFetchError(str(exc)) from exc
    return ref


def fetch_file(repo: str, path: str, ref: str) -> bytes:
    """Return *path* of forge repository *repo* (``owner/name``) at *ref*, undecoded.

    Raises :class:`ForgeFetchError` for a *ref* that is not a ref name (before any
    request) or a forge error naming the request, and
    :class:`~vergil_tooling.lib.forgejo.client.ForgeCredentialError` when the
    human's token is missing.
    """
    query = urllib.parse.quote(_checked(ref), safe="")
    return _get(f"/repos/{repo}/raw/{path}?ref={query}")


def fetch_archive(repo: str, ref: str) -> bytes:
    """Return the ``.tar.gz`` of forge repository *repo* at *ref*, undecoded.

    Errors as :func:`fetch_file`.
    """
    name = urllib.parse.quote(_checked(ref), safe="/")
    return _get(f"/repos/{repo}/archive/{name}.tar.gz")


def _get(path: str) -> bytes:
    client = forge_client()
    try:
        return client.request_bytes(path)
    except ForgejoError as exc:
        raise ForgeFetchError(f"the forge could not return {path}: {exc}") from exc
