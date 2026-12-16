# Credential Management

VERGIL agents authenticate as **GitHub Apps**. There are no stored
tokens, no classic PATs, and no `gh auth` account juggling in the
agent path. The tooling holds an App's private key, mints a
short-lived installation token on demand, and discards it. Each
operation runs under the App identity whose permission shape bounds
what it can do.

For App registration and initial setup, see
[Account Setup](account-setup.md). For the identity model that
credentials serve, see
[Identity Architecture](identity-architecture.md).

## The credential is the App

An agent's only credential is its GitHub App private key, recorded
in `identities.toml` as `private_key_path`. From that key the
tooling derives everything else at runtime:

- **No static tokens.** Installation tokens live ~1 hour and are
  minted per operation. There is nothing long-lived to leak or
  rotate beyond the private key itself.
- **No `gh auth` dependency in the agent path.** The agent does not
  rely on a logged-in account or a `-vergil` suffix. The App ID and
  private key are injected into the agent VM by provisioning.
- **Permission shape is the boundary.** The token a given App mints
  can only do what that App's declared permissions allow. The audit
  App's token cannot write code, and neither agent App is a bypass
  actor of the "Main updates" ruleset, so neither can update `main`. See [Identity Architecture](identity-architecture.md) for
  the inverted shapes.

## How a token is minted

The implementation lives in `src/vergil_tooling/lib/github.py`. The
flow is:

1. **Read the App config.** `VRG_APP_ID` and `VRG_PRIVATE_KEY_PATH`
   identify the App and locate its private key. In an agent VM these
   come from the identity's `app_id` and `private_key_path` in
   `identities.toml`.
2. **Generate a JWT.** A short-lived JWT is signed with the private
   key, using the App ID as the `iss` claim (`iat` backdated 60s,
   `exp` 10 minutes out).
3. **Resolve the installation.** The JWT authenticates a call to
   `GET /app/installations`; the tooling matches the installation
   for the target org.
4. **Mint an installation token.** The matched installation yields a
   ~1-hour token, which is injected as `GH_TOKEN` into the `gh`
   subprocess environment for that operation.

The token is never written to disk and never persisted across
operations. Parallel sessions each mint their own token
independently — no shared state, no lock contention.

!!! note "App ID, not Client ID — for now"
    The tooling authenticates using the numeric **App ID** today (it
    becomes the JWT `iss` claim via `VRG_APP_ID`). GitHub is
    gradually migrating GitHub App authentication toward the Client
    ID, but that migration is only partially rolled out. Record the
    Client ID during setup so the eventual switch needs no return
    trip to the GitHub UI, but the App ID is what the tooling uses
    until the migration lands.

### Token sources (mechanized jobs)

A mechanized job that outlives one token's hour registers a **token
source** instead (`github.set_token_source`, epic
vergil-project/.github#1168). While one is registered, every `gh` and
`git` call takes its token from the source, and the retrying callers
rebuild their environment for every attempt, so a renewed token
reaches the next call even in the middle of a long wait. The one
source today is `lib/app_token.py`'s `AppTokenSource`, which
`vrg-upstream-refresh publish` uses: it mints repo-scoped automation
App tokens, renews them and revokes them (see
[Upstream Refresh](../reference/upstream-refresh-config.md#identity-and-credentials)).
A token source refuses to run while the agent App mode is configured
(`VRG_APP_ID` or `VRG_PRIVATE_KEY_PATH` set), so the two kinds of
token never mix.

## Credential selection

### The tool selects the credential, not the caller

There is no flag, no env var override, no way for the caller to
choose a different identity. Which App a VM authenticates as is
fixed by provisioning (`VRG_APP_ID` / `VRG_PRIVATE_KEY_PATH` for that
VM). The user VM is the user App; the audit VM is the audit App.

### The permission shape decides what succeeds

Because each App's token is bounded by its declared permissions, the
identity boundary is enforced server-side, not by the wrapper:

- The **user** App can push code, workflow files included, and open
  and merge its own PRs into `develop` — its token holds
  `pull_requests: write` and `workflows: write` (epic
  vergil-project/.github#1384). It cannot update `main`: the
  "Main updates" ruleset lets only the human admin do that.
- The **audit** App can write PR reviews, but cannot write code or
  merge — its token holds `contents: read`, and merging through the
  API requires `contents: write`.

The `vrg-gh`/`vrg-git` wrappers add a soft ergonomic layer (clear
errors, allowlists) on top of this hard gate, but the App permission
shape is the real boundary.

### Graceful degradation

If App config is absent (no `VRG_APP_ID` / `VRG_PRIVATE_KEY_PATH`),
the token-minting path returns nothing and the `gh` subprocess
inherits the parent environment. This lets the tooling run in CI
environments where credentials are provided through other mechanisms
(for example, an Actions-provided token).

Degradation applies only when App config is absent. When App config
is present, these three cases stop the command rather than fall back
to ambient `gh`/`git` auth:

- **No target org.** The target org comes from an explicit owner
  (for `vrg-gh`, any way the command names one, listed below; a
  command's own target argument such as `--repo owner/repo`; or a
  `vrg-git clone` URL) or else from the current repo's GitHub `origin`
  remote. If neither yields an org (for example, `vrg-gh issue list`
  run outside a repo), the command stops with `GitHub App mode is
  configured ... but no target org could be determined` and exits
  non-zero. Run it inside a repo whose `origin` is on GitHub, or name
  the target explicitly.
- **More than one target org.** One installation token acts for one
  org only, so a `vrg-gh` command naming two owners (for
  example, `search prs --owner a --owner b`) stops with `this command
  targets more than one owner`. Run it once per owner. `vrg-gh api
  graphql` is refused in App mode for the same reason: a GraphQL call
  names its owner inside the query, where the wrapper cannot read it.
- **Minting fails.** A broken or rotated key stops the command with
  `GitHub App authentication failed for owner '<owner>'` (see
  [Rotating an App private key](#rotating-an-app-private-key)).

`vrg-gh` reads the target owner from every form `gh` accepts:
`-R`/`--repo`, `--owner`, a `repo view <owner>/<repo>` or
`repo list <owner>` positional, an issue or pull request URL, an
`issue transfer` destination, a `repo:`, `org:` or `user:` search
qualifier, and an `api repos|orgs|users/<owner>/...` endpoint, given as
a path or a full URL. Only a
command that names no owner falls back to the current repo's `origin`.
This matters across orgs: a token for the current repo's org can still
read other orgs' repos, so a wrong-org read would not fail. Its writes
would, and it would run without the permissions granted on the target
org.

Ambient auth may be a human's `gh` login. Falling back to it would
let an agent act under a different identity without any sign.

One case still falls back: the org is known, but the App has no
installation on it, and the command did not name that owner
explicitly. The tooling logs a warning naming the owner, then uses
ambient auth for it. Some human-run commands and anonymous fetches
of public repos rely on this. A command that names the owner
explicitly fails with `the GitHub App has no installation for owner`
instead.

## The forge token

The GitHub App key is still the only credential on GitHub. An identity
that works on the local forge (epic
[vergil-project/.github#1996](https://github.com/vergil-project/.github/issues/1996))
also holds one static forge token, the one exception to "no static
tokens" above. Its handling:

- **One identity, one token.** Only an identity whose stanza sets
  `forge_token_path` and `forge_username` (see
  [Account Setup](account-setup.md#the-local-forge-forge_token_path-and-forge_username))
  is given it, today `vergil-user` only. The audit identity gets none.
  Setting one key without the other is a load error.
- **Stored on the Mac** in the file `forge_token_path` names: mode
  `0600` (`vrg-vm` refuses any other mode), outside the projects
  directory and every other mount the VMs share.
- **Delivered to Lima VMs only**, never a cloud box: at create, start,
  rebuild, update and every session launch, so a rotated token reaches
  a running VM at its next session. It is written to
  `~/.config/vergil/forge-token` in the VM (mode `0600`, replaced
  atomically). It is never put on a command line: git reads it through a
  credential helper scoped to the forge's origin, and `fj` takes it on
  standard input, for that origin only.
- **Removed with the setting.** Taking the two keys out of the stanza
  makes the identity's next start or session delete the token file, the
  credential helper, the `fj` credential and the hosts block from its
  VMs. The token stays valid on the forge until it is revoked there,
  with the services host's `bin/services revoke-agent-token` command
  (vergil-services).
- **Rotated at the forge**, with the services host's
  `bin/services rotate-agent-token` command (vergil-services), which also
  works when no token file exists yet. Once `forge_token_path` holds the
  new token, each VM picks it up at its next start or session.

## Security model

Credential security does not rest on token scope. Defense in depth,
in priority order:

1. **App permission shape** — the installation token can only
   perform what the App declares. This is the primary, server-side
   boundary. An audit-App token cannot merge a PR.
2. **Branch protection** — rulesets require a pull request (no direct
   pushes to protected branches) and require CI to pass. They
   require no approving review: the mechanized `automation/` PRs
   merge on CI alone, and a development PR merges into `develop`
   through the auto-merge `vrg-submit-pr` turns on, run by the user
   agent or the human. The "Main updates" ruleset lets only the human
   admin update `main`.
3. **`vrg-gh` / `vrg-git` wrappers** — gate which operations an agent
   may attempt and surface clear errors. A soft ergonomic layer,
   bypassable by root, not the security boundary.
4. **Short-lived tokens** — ~1-hour installation tokens minted on
   demand, with no long-lived secret beyond the private key.

## Multi-org support

A single App installed on multiple accounts works across every org
the contributor operates in. Installation tokens are minted per-org
from the same private key, so adding a new org requires only
installing the existing App on it — no new keys, no credential
reconfiguration.

## Rotating an App private key

Routine rotation replaces an agent App's private key while the old
key is still trusted. The user App (`<username>-vergil-user`) and the
audit App (`<username>-vergil-audit`) each have their own key, so
rotate them one at a time with the steps below. If a key is known or
suspected to be exposed, do not use this procedure. Follow
[Responding to a compromised credential](#responding-to-a-compromised-credential)
instead, which deletes the old key first.

A GitHub App can hold more than one active private key at a time.
Rotation relies on that: you add the new key, switch the agent VM to
it, prove it works, and only then delete the old one. The agent is
never left without a working credential.

No rotation cadence is set for these keys. The date in each key's
filename (see [Account Setup](account-setup.md), Step 1.3) records
when it was generated.

### Steps

1. **Generate a new key.** On the App's settings page, go to
   **Private keys** and click **Generate a private key**, as in
   [Account Setup](account-setup.md), Step 1.3 (user App) or Step 2.3
   (audit App). Leave the existing key in place for now.

2. **Store it next to the old key.** Move the downloaded file into
   `~/.config/vergil/keys/` and keep GitHub's filename, which carries
   the generation date:

   ```bash
   mv ~/Downloads/<username>-vergil-<role>.<YYYY-MM-DD>.private-key.pem \
      ~/.config/vergil/keys/
   ```

3. **Point `identities.toml` at the new key.** In
   `~/.config/vergil/identities.toml`, set the identity's
   `private_key_path` to the new file. The `app_id`, the App's
   permissions, and its installations do not change.

4. **Re-inject the key into the agent VM.** Provisioning copies the
   key into the VM as `~/.config/vergil/app.pem`, and it does so only
   when the VM is created, started, restarted, or rebuilt. A running VM
   keeps using the old key until one of those happens:

   - **Lima:** `vrg-vm restart --identity <identity>` stops the VM,
     then starts it through the same pipeline as `vrg-vm start`, which
     re-injects credentials. This ends any session
     running in the VM, so do it between sessions.
   - **Off-platform:** `vrg-vm rebuild --identity <identity>`.
     Off-platform VMs do not support `restart`, so the rebuild destroys
     the VM and creates it again. Its persistent volume is reattached.

   Do this for every VM provisioned from the identity, including any
   dedicated workspace VM (pass its `<org>/<repo>` after the command,
   for example `vrg-vm restart --identity <identity> <org>/<repo>`).

5. **Verify the new key.** Inside the VM, run a read that has to mint
   an installation token, for example:

   ```bash
   vrg-gh pr list --repo <owner>/<repo>
   ```

   `pr list` is allowed for both the user and the audit identity. Use
   a repository on an account the App is installed on. The check
   passes when the command lists PRs. If the key cannot mint a token,
   `vrg-gh` stops before running `gh`, prints
   `GitHub App authentication failed for owner '<owner>'` with the App
   ID, the key path, and GitHub's error, and exits non-zero. It never
   falls back to another login, so a broken key cannot pass the check
   by acting as someone else. Every other `vrg-*` command fails the same
   way while the key is broken.

   `vrg-whoami --explain` is not a key check. It reports which
   identity the VM resolves to, from the injected files, but it does
   not use the key to authenticate.

6. **Delete the old key on GitHub.** Back on the App's **Private keys**
   list, delete the old key. Each key is listed with its creation date
   and a SHA-256 fingerprint. To match a local file to a fingerprint,
   run:

   ```bash
   openssl rsa -in <key-file>.pem -pubout -outform DER \
     | openssl sha256 -binary | openssl base64
   ```

   Do not delete the old key before step 5 passes. Until it is deleted,
   a copy of it can still mint tokens.

7. **Delete the old key file.** Remove the old `.pem` from
   `~/.config/vergil/keys/`.

Repeat the steps for the other App.

The org automation Apps (`<org>-automation`) are not covered by these
steps. Their keys are consumed by the `APP_PRIVATE_KEY` Actions secret,
not by an agent VM. The CI publishing secrets are not covered either.
For both, see
[Org automation Apps](#org-automation-apps) and
[CI publishing secrets](#ci-publishing-secrets) under the compromise
procedure below.

## Responding to a compromised credential

Use this procedure when a credential is known or suspected to be
exposed: a private key copied off its host, a secret printed in a log,
a lost or untrusted machine. Act on suspicion. Revoking a credential
that turns out to be safe costs a few minutes of re-provisioning.
Leaving a leaked one live can cost far more.

### The response, in order

1. **Contain.** Revoke or suspend the credential so it cannot be used
   again. The per-credential steps are below.
2. **Halt dependent work.** Stop the operations that use the
   credential, such as agent sessions, releases, and publishing
   workflows, until a replacement is in place. If the agent VM is the
   suspected source of the leak, stop it (`vrg-vm stop` on Lima) or
   destroy it (`vrg-vm destroy` off-platform, where `stop` is not
   supported). An off-platform VM's injected credentials live on its
   ephemeral boot disk and are deleted with it.
3. **Review activity.** Check what the identity did during the window
   of suspected exposure (see [Reviewing activity](#reviewing-activity)).
4. **Restore.** Issue a replacement credential and re-provision
   whatever consumed the old one.
5. **Retrospect.** Find out how the credential was exposed, and decide
   what process or tooling change stops it from happening again.

### Agent App private key (user or audit App)

The private key in `private_key_path` is the agent's only long-lived
credential. Installation tokens are derived from it and expire after
about an hour.

**Blast radius.** The holder of the key can mint tokens for every
account the App is installed on. Each token can reach the repositories
that installation covers. The token is limited to the App's declared
permissions, as listed in [Account Setup](account-setup.md):

| | `<username>-vergil-user` key | `<username>-vergil-audit` key |
|---|---|---|
| Contents | **Read and write.** Can push branches and read all code in covered repos. | **Read-only.** Can read all code in covered repos. |
| Issues | **Read and write.** Can create, edit, and comment on issues. | Read-only |
| Pull requests | **Read and write.** Can open PRs, comment on them and turn their auto-merge on. | **Read and write.** Can write PR reviews and comments. |
| Repository security advisories | **Read and write.** Can read, create and edit the draft advisories in each covered org's `.github`, which hold security findings. | No access |
| Workflows | **Read and write.** Can push under `.github/workflows/`. A workflow pushed on a feature branch runs without the `automation` environment's secrets, which only `develop` and `main` reach. | No access. Cannot push under `.github/workflows/`. |
| Merge | Can merge a PR into `develop` once its required checks pass. Cannot update `main`, which the "Main updates" ruleset keeps to the human admin. | Cannot merge, because merging needs `contents: write`. |

Branch protection still limits a leaked user-App key. It cannot push
directly to a protected branch or update `main`. It can still push
malicious content to feature branches, open a PR and merge it into
`develop` once its required checks pass, and it can read and edit the
draft security advisories in each covered org's `.github`.

**Contain.**

- **Delete the compromised key.** Open the App's settings page and go
  to **Private keys**. Delete the compromised key so that no new
  tokens can be minted from it. A token minted before the deletion
  stays valid until it expires (about an hour).
- **Suspend the installations** to cut off access immediately, before
  the outstanding tokens expire. In the settings of each account the
  App is installed on, open the App's installation and suspend it.
  Unsuspend it after the replacement key is in place.

**Restore.** Generate a new private key for the same App as in
[Account Setup](account-setup.md), Step 1.3 or 2.3. Point
`private_key_path` in `identities.toml` at the new file and delete the
old `.pem` from `~/.config/vergil/keys/`. Then re-inject the key into
the agent VM. Credentials are injected when a VM is created, started,
restarted, or rebuilt, so run `vrg-vm restart` on Lima or
`vrg-vm rebuild` off-platform. The App ID, permissions, and
installations do not change. Verify the new key as described in
[Rotating an App private key](#rotating-an-app-private-key), step 5.
For routine, non-emergency key rotation, use that procedure instead.

### The human account

**Blast radius.** This is the most severe case. The human account
holds the authority that the agent Apps lack: review, approval, merge,
and administration (see
[Identity Architecture](identity-architecture.md)). It is also an
owner of the orgs the agents work in, and it owns both agent Apps,
which are registered under its Developer settings. Anyone in control of
the human account can therefore generate fresh keys for both agent
Apps.

**Contain and restore.** Secure the GitHub account itself, then treat
**both** agent App keys as compromised and work through the App-key
procedure above for each one. Review the account's recent merge and
administrative activity in addition to the agent activity.

### Org automation Apps

Each org has its own automation App, owned by the org:
`vergil-project-automation`, `logical-minds-foundry-automation`,
`mnemosys-project-automation` and `mq-rest-admin-project-automation` (see
[Identity Architecture](identity-architecture.md#the-org-automation-apps)).
CI reaches an org's App through the `APP_CLIENT_ID` and
`APP_PRIVATE_KEY` secrets, which live only in each repo's `automation`
environment, limited to `develop` and `main` (epic
vergil-project/.github#1384). A caller in `vergil-project` passes them
to the vergil-actions workflows with `secrets: inherit`; a caller in
any other organization passes them by name, as does a call job to its
repo's own local reusable workflow (see
[CI Architecture](ci-architecture.md#cd-and-ops-reusable-workflow-secrets)).
The nightly `ops` workflow uses them
for the `github-config` job (`vrg-github-repo-config update`, the
automatic fleet sync), the branch sweep and the `dependabot-audit` job.
The `publish` job of `ops-upstream-refresh.yml` passes them to
`vrg-upstream-refresh publish`, which mints its own repo-scoped tokens
(see [Upstream Refresh](../reference/upstream-refresh-config.md#identity-and-credentials)).
The `epic-rollup` and epic-sweep workflows use them to close epics and
tasks. The `cd-release` workflow uses them to push the release tags
and to dispatch to the org's `packages` repository (see
[Package config](../reference/package-config.md)).

**Blast radius.** Each App is installed on its org with access to all
repositories, not per contributor, so a leaked key reaches every repo
in that org. It does not reach the other orgs, which have their own
Apps and keys. Its permission set is not listed in the Account Setup
tables; the vergil-actions
[configuration reference](https://vergil-project.github.io/vergil-actions/latest/configuration/)
lists it. Read the exact permissions from the App's settings page before
you assess the impact. The key mints tokens with every permission the
App holds, whatever the workflows' scoped tokens request. With
Administration: Read and write, it can change repo settings and
rulesets, including the bypass lists. With Contents, Pull requests and
Workflows: Read and write, it can push branches (workflow files
included), open PRs and merge any whose required checks pass into a branch
other than `main`, and it is a bypass actor of every repo's
`Automation branches` ruleset, though not of `Main updates`. With
Dependabot alerts: Read, it can read every covered repo's open alerts.
With Actions: Read, it can read the `automation` environment and its
deployment branch policies, which `vrg-github-repo-config` checks. The
App
holds no Repository security advisories permission, so it cannot read
the draft advisories in the org's `.github` (see
[Security Records](security-records.md)).

**Contain and restore.** Follow the same steps as for an agent App key:
delete the key, suspend the installation if access must stop at once,
and generate a new key. Then update the `APP_PRIVATE_KEY` secret in
each repo's `automation` environment. Until you do, the workflows that depend on it
(ops, upstream refresh, epic roll-up and sweep, release tagging,
package-index dispatch) will fail.

### CI publishing secrets

In a `vergil-project` repo the release workflow passes the publishing
secrets to `cd-release` through `secrets: inherit`. In a repo of any
other organization the `release` job passes `CARGO_REGISTRY_TOKEN` by
name and does not carry the package-signing secrets;
[vergil-project/.github#1592](https://github.com/vergil-project/.github/issues/1592)
tracks passing them by name
(see [CI Architecture](ci-architecture.md#cd-and-ops-reusable-workflow-secrets)):

| Secret | Blast radius |
|---|---|
| `CARGO_REGISTRY_TOKEN` | Can publish to that registry under the project's account |
| `PACKAGE_SIGNING_KEY`/`PACKAGE_SIGNING_PASSPHRASE` | Can sign `.deb`/`.rpm` packages that apt/dnf clients will trust, because clients trust the org signing key |

Python publishing uses PyPI OIDC trusted publishing, so there is no
stored PyPI token to leak.

**Contain.** Revoke the token or key **at its issuer**, such as the
registry account or the GPG key, so that a leaked copy stops working.
Changing only the GitHub secret leaves the leaked copy valid. Halt
releases until a replacement is in place.

**Restore.** Issue a replacement at the issuer. Then update the
repository, organization, or environment secret that held it.
`PACKAGE_SIGNING_*` live in the `package-signing` environment. The
package signing key is more involved to replace than the others,
because clients pin it. Its primary fingerprint is pinned in
vergil-tooling (`lib/package/orgs.py`), published in
[Getting Started](../getting-started.md), and shipped in the
`vergil-archive-keyring` package. Replacing it means changing all
of those together.

### Reviewing activity

- **Org audit log.** In the organization's settings, open **Audit
  log** and filter by the compromised identity across the window of
  suspected exposure. For an agent App, that identity is the
  `<username>-vergil-<role>[bot]` actor. Repeat for every org the
  App is installed on.
- **Repository history.** Every commit, PR, review, and comment made
  through an App carries its bot identity, so the App's work stands
  out in branch, PR, and issue history. Look for unexpected branches,
  pushes, PRs, reviews, and issue edits.
- **Release artifacts.** For a publishing secret, check the registry
  or package index for versions you did not release.

## Related

- [Account Setup](account-setup.md) — registering the Apps,
  generating private keys, and configuring `identities.toml`
- [Identity Architecture](identity-architecture.md) — the agent-App
  model and naming conventions
- [Permission Model](permission-model.md) — enforcement layers
  beyond credential selection
- [Credential management design spec][cred-spec] — full decision
  rationale and alternatives considered

[cred-spec]: https://github.com/vergil-project/vergil-tooling/blob/develop/docs/specs/2026-05-14-credential-management-design.md
