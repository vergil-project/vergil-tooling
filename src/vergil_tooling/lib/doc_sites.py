"""The Vergil docs sites of each org in scope (issue #5229).

Each org records its repositories, which of them publish a docs site and
which of those mike versions, the hub site its header links to, and whether
the docs-links check enforces against it. :mod:`vergil_tooling.lib.doc_links`
reads these lists, so they are the one source of which Pages paths an org
publishes.

An org is enforcing once its links fail the check; until then its hits are
warnings. vergil-project's Pages host is always enforced, from every org.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from vergil_tooling.lib import forge_access, git, github

if TYPE_CHECKING:
    from pathlib import Path

#: The org whose Pages host (``vergil-project.github.io``) every repository's
#: links are judged against, whichever org the repository is in.
VERGIL_PROJECT_ORG = "vergil-project"


@dataclass(frozen=True)
class Repo:
    """A repository of an org, and what it publishes on the org's Pages host.

    *versioned* implies *docs_site*: mike versions only a docs site.
    """

    name: str
    docs_site: bool
    versioned: bool

    def __post_init__(self) -> None:
        if self.versioned and not self.docs_site:
            msg = f"{self.name}: a versioned repository must be a docs site"
            raise ValueError(msg)


@dataclass(frozen=True)
class OrgDocs:
    """The docs sites of one org.

    *hub_label* is the label of the header link to the hub, recorded in the
    inventory rather than derived from the hub's ``site_name``. *other_pages*
    names the Pages outputs that are not docs sites, such as ``packages``.
    """

    org: str
    has_hub: bool
    hub_label: str
    enforcing: bool
    repos: tuple[Repo, ...]
    other_pages: frozenset[str]


def _versioned(name: str) -> Repo:
    return Repo(name=name, docs_site=True, versioned=True)


def _unversioned(name: str) -> Repo:
    return Repo(name=name, docs_site=True, versioned=False)


def _no_site(name: str) -> Repo:
    return Repo(name=name, docs_site=False, versioned=False)


# Inventory taken 2026-12-03 (issue #5229, plan step 1): the non-archived repos
# of each org, and for each whether develop has docs/site/mkdocs.yml and
# whether its cd.yml deploys versioned docs. vergil-services was added later
# (issue #5737) as a no-site repo. vergil-project, logical-minds-foundry and
# mnemosys-project enforce (issue #5236); mq-rest-admin-project stays report-only.
ORGS: dict[str, OrgDocs] = {
    "vergil-project": OrgDocs(
        org="vergil-project",
        has_hub=True,
        hub_label="Vergil project docs",
        enforcing=True,
        repos=(
            _unversioned("docs"),
            _no_site("packages"),
            _no_site(".github"),
            _no_site("vergil-python"),
            _no_site("vergil-services"),
            _versioned("vergil-actions"),
            _versioned("vergil-claude-plugin"),
            _versioned("vergil-containers"),
            _versioned("vergil-fixture-python-app"),
            _versioned("vergil-fixture-python-lib"),
            _versioned("vergil-fixture-rust-app"),
            _versioned("vergil-fixture-rust-lib"),
            _versioned("vergil-fixture-ts-app"),
            _versioned("vergil-fixture-ts-lib"),
            _versioned("vergil-tooling"),
            _versioned("vergil-vm"),
        ),
        other_pages=frozenset({"packages"}),
    ),
    "logical-minds-foundry": OrgDocs(
        org="logical-minds-foundry",
        has_hub=True,
        hub_label="Logical Minds Foundry docs",
        enforcing=True,
        repos=(
            _unversioned("docs"),
            _unversioned("mq-resiliency-lab-for-linux"),
            _versioned("mq-resiliency-observability"),
            _no_site("mq-gateway-replay-lab"),
            _no_site(".github"),
        ),
        other_pages=frozenset({"packages"}),
    ),
    "mnemosys-project": OrgDocs(
        org="mnemosys-project",
        has_hub=True,
        hub_label="Mnemosys Project docs",
        enforcing=True,
        repos=(
            _unversioned("docs"),
            _no_site("melete"),
            _no_site(".github"),
        ),
        other_pages=frozenset(),
    ),
    "mq-rest-admin-project": OrgDocs(
        org="mq-rest-admin-project",
        has_hub=False,
        hub_label="",
        enforcing=False,
        repos=(
            _versioned("mq-rest-admin-common"),
            _versioned("mq-rest-admin-dev-environment"),
            _versioned("mq-rest-admin-go"),
            _versioned("mq-rest-admin-python"),
            _versioned("mq-rest-admin-rust"),
            _no_site(".github"),
        ),
        other_pages=frozenset(),
    ),
}


def org_docs(org: str) -> OrgDocs | None:
    """Return the docs of *org* (case-insensitive), or ``None`` if the
    inventory does not list it."""
    return ORGS.get(org.lower())


def _known(org: str) -> OrgDocs:
    found = org_docs(org)
    if found is None:
        msg = f"{org} is not in the docs inventory"
        raise ValueError(msg)
    return found


def is_enforcing(org: str | None) -> bool:
    """Return whether *org*'s links fail the check. An unknown or ``None``
    org is report-only, so it is ``False``."""
    if org is None:
        return False
    found = org_docs(org)
    return found is not None and found.enforcing


def published_sites(org: str) -> frozenset[str]:
    """Return every site name *org* publishes on its Pages host."""
    found = _known(org)
    return frozenset(repo.name for repo in found.repos if repo.docs_site) | found.other_pages


def versioned_sites(org: str) -> frozenset[str]:
    """Return the site names *org* publishes under mike, which need a version
    segment."""
    return frozenset(repo.name for repo in _known(org).repos if repo.versioned)


def hub_url(org: str) -> str:
    """Return the URL of *org*'s hub, the ``docs`` site on its Pages host."""
    return f"https://{org}.github.io/docs/"


def site_url(org: str, repo: str, *, version: str | None) -> str:
    """Return the URL of *repo*'s site on *org*'s Pages host, under *version*
    when given."""
    base = f"https://{org}.github.io/{repo}/"
    return f"{base}{version}/" if version is not None else base


def repo_origin(repo_root: Path) -> tuple[str, str] | None:
    """Return ``(owner, name)`` of the ``origin`` of *repo_root*, the owner
    lower-cased, read from github.com or from the local forge.

    ``None`` when the checkout has no ``origin``, or one on neither host. An
    ``origin`` on the local forge that names no single repository raises
    :class:`ValueError`, without echoing the URL (it can carry credentials). A
    git failure raises.
    """
    if "origin" not in git.remote_names(repo_root):
        return None
    url = git.remote_url("origin", repo_root)
    slug = github.github_remote_repo(url)
    if slug is None:
        forge = forge_access.forge_origin_for(repo_root)
        if forge is None:
            return None
        slug = forge_access.forge_repo(url, forge)
        if slug is None:
            msg = "the origin is on the local forge but names no single repository"
            raise ValueError(msg)
    owner, name = slug.split("/", 1)
    return owner.lower(), name


def repo_org(repo_root: Path) -> str | None:
    """Return the lower-cased owner of ``origin`` on github.com or the local
    forge, or ``None``."""
    origin = repo_origin(repo_root)
    return origin[0] if origin is not None else None
