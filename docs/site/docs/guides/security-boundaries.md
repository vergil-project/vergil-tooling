# Security Boundaries

VERGIL lets powerful AI agents do real work by managing risk, not by
pretending it away. The riskiest places are usually not inside one
component. They are at the **seams** between systems (Vergil, GitHub,
the agent VM and the agent harness), where one system's guarantees do
not quite line up with the next system's.

This page is the register of those seams. Each entry records what the
seam is, what can go wrong, what limits the risk today, and the fix we
would want. The entries also serve as comparison criteria when looking
at alternatives to GitHub or to the current harness: does the
alternative have the same gap, or does it close it?

For the enforcement model these seams sit within, see
[Permission Model](permission-model.md). For the identities involved,
see [Identity Architecture](identity-architecture.md).

## Adding an entry

Add an entry whenever a new cross-system seam is found. Give each entry
the same fields:

- **Seam:** the two systems whose guarantees do not line up.
- **Risk:** what an agent, or code acting through it, could do as a
  result.
- **Current mitigation:** what limits the risk today. Record only
  mitigations that are actually in place.
- **Desired fix:** the change that would close the seam.
- **Status:** `open` or `resolved`. Keep resolved entries, and note
  what resolved them.
- **Tracking:** the issue or PR where the fix is followed.

This page is ordinary documentation. Update it through a normal PR
when a seam opens, changes or closes. It is not tracked as an open
issue.

### Entries and security records

This page is public, so it follows the
[Security Records](security-records.md) policy:

- **A seam an attacker could use gets a security record while it is
  open.** Create one with `vrg-security-record create`. The details
  live in its private advisory, not here.
- **Its entry here stays neutral.** Name the seam and point to the
  tracking issue, but give no detail of how to use the gap: no
  triggering steps, command shapes or bypass. Fill in the full account
  when the seam is resolved.
- **Platform limits that are already public stay as they are.** A
  documented limit of GitHub or the harness (such as entry 1) tells an
  attacker nothing new, so its entry can describe it in full.

## Register

### 1. GitHub permissions are coarser than the agent model

GitHub's permission model cannot express exactly what an agent
identity may and may not do. Granting one permission can bring a
companion capability we did not want to grant, and there is no
finer-grained control over agent capabilities at the level we would
design for.

- **Seam:** Vergil's least-privilege agent model and the permission
  shapes GitHub Apps can declare.
- **Risk:** an identity can do more than its role should allow.
- **Current mitigation:** each role is its own GitHub App
  (`<username>-vergil-user`, `<username>-vergil-audit`) with
  [inverted permission shapes](identity-architecture.md#inverted-permission-shapes),
  and App installation scope is kept minimal. The `vrg-git` and
  `vrg-gh` wrappers narrow agent behaviour further, but they are
  client-side guardrails, not a boundary.
- **Desired fix:** finer-grained GitHub App permissions. This needs an
  upstream change from GitHub that may never come.
- **Comparison criterion:** does an alternative offer the granularity
  GitHub lacks?
- **Status:** open.
- **Tracking:** no open issue; this entry is the record. It was first
  logged in
  [vergil-tooling#1369](https://github.com/vergil-project/vergil-tooling/issues/1369).

### 2. Repo-supplied provisioning ran as root in a credentialed VM

Per-repo VM profiles
([vergil-vm#99](https://github.com/vergil-project/vergil-vm/issues/99))
added a `provision` hook: a consuming repo could ship a shell script
that the VM ran as root at provision time. The same VM later holds the
identity's GitHub App private key. A hostile or compromised script, or
a dependency it pulled, could read and exfiltrate that key. Host
isolation protects the laptop; it does not protect a credential inside
the VM.

- **Seam:** the VM's host-isolation guarantee and the trust level of
  repo-supplied code running inside it, next to a live credential.
- **Risk:** credential exfiltration, or a persistent backdoor planted
  at provision time.
- **Mitigation before the fix:** a stated trust boundary (build a
  dedicated VM only for a repo you trust to run code as root), and the
  hook's content was part of the VM spec fingerprint, so any change to
  it forced a rebuild and a review checkpoint.
- **Fix:** the `provision` hook was removed and replaced with
  declarative `apt_repos`, `packages` and `vagrant_plugins` keys in the
  repo's `vergil.toml` `[vm]` tables. The reviewed, versioned
  `vergil-vm` template owns how they are installed, so no
  repo-supplied code runs as root. These fields feed the VM spec
  fingerprint directly.
- **Status:** resolved.
- **Tracking:**
  [vergil-vm#105](https://github.com/vergil-project/vergil-vm/issues/105)
  (fixed by
  [vergil-vm#106](https://github.com/vergil-project/vergil-vm/pull/106)).

### 3. A misfiring commit guard pushes agents to disable the sandbox

The vergil plugin's protected-branch hook
(`block-protected-branch-work.sh`) decided which repo a command
targeted from the Bash tool's starting directory, which the harness
resets to the session root before every call. A `vrg-commit` in a
feature worktree could then be denied as a commit to `develop`.
Agents worked around the false deny by running the command with the
sandbox disabled, which removes the whole sandbox boundary for that
call.

- **Seam:** the harness's pre-execution hook, which sees the reset
  starting directory, and the command, which runs after its own `cd`.
- **Risk:** agents learn to treat a safety guard as noise and switch
  off the sandbox to get past it.
- **Mitigation before the fix:** `vrg-commit` checks the real current
  branch when it runs and refuses commits to protected branches, so
  the bypass never let a `vrg-commit` land on `develop` or `main`.
- **Fix:** the hook no longer matches `vrg-commit`. `vrg-commit`
  already checks the real branch it commits to when it runs, so that
  run-time check is the authoritative one, and the false deny that
  pushed agents to disable the sandbox is gone. Raw `git commit` stays
  guarded by the hook as before.
- **Status:** resolved.
- **Tracking:**
  [vergil-claude-plugin#694](https://github.com/vergil-project/vergil-claude-plugin/issues/694)
  (fixed by
  [vergil-claude-plugin#719](https://github.com/vergil-project/vergil-claude-plugin/pull/719)).

### 4. Anyone can write content that agents and automation read

On a public repository any GitHub account can open an issue, comment,
edit its own text or open a pull request from a fork. Agents and
automation read issues, comments, reviews and PRs to decide what to do,
so that content is input to them. This is documented GitHub behaviour.

- **Seam:** GitHub's open contribution model and Vergil's tools and
  skills, which act on what they read.
- **Risk:** content written by an identity with no role steers an
  agent or a mechanized workflow.
- **Current mitigation:** the trust rule. Content counts only when an
  identity with a role wrote it and every editor holds one (the human,
  the agent Apps, and each org's automation App in its own org; see
  [Trusted authors](account-setup.md#trusted-authors)). Every
  behaviour-driving read goes through the trust layer, which reports
  the rest as metadata only, or stops where the content is
  load-bearing; a guard test fails on any read outside it (see
  [Package Architecture](../reference/package-architecture.md#shared-libraries)).
  Skills read through `vrg-issue-read`, the hook guard refuses agents'
  raw content reads as a guard against accidents, and the morning
  review lists untrusted activity from the outsider report
  (`vrg-epic-audit --untrusted`).
- **Desired fix:** none beyond the trust rule: the repositories stay
  public with issues on, so outside content keeps arriving, and the
  rule is what keeps it from steering anything.
- **Comparison criterion:** can an alternative restrict who may write
  issues and comments on a public project?
- **Status:** open, while the epic's live validation is outstanding.
- **Tracking:**
  [vergil-project/.github#1467](https://github.com/vergil-project/.github/issues/1467).

## The hook guard is accident protection

The Claude Code hook guard (`vrg-hook-guard`) matches the text of a shell
command. No text matcher can be complete against an agent set on getting
around it, so the guard is **accident protection, not a security boundary**.
It catches an agent that types raw `git` or `gh` out of habit, for example
after losing its steering in a compaction. The steering and the `vrg-git`
and `vrg-gh` wrappers keep an agent's intent inside the rules, and the
server-side gates (branch protection, required checks, the merge model and
token scope) set what it can do.

The guard decides raw `git` from the repository the command acts on, so a
Vergil-started session can run raw `git` against a checkout outside every
Vergil-managed tree (a forge checkout, say) while every Vergil-managed
repository stays refused. It reads that repository from two plain forms:
`git -C <path> ...` and a single leading `cd <path> &&`. Any other form is
decided from the session's working directory, as before. Raw `gh` is
refused whenever the session's working directory is Vergil-managed.
See [Git Workflow](git-workflow.md#two-enforcement-layers).

## Related

- [Permission Model](permission-model.md): the enforcement layers and
  the boundaries agents cannot edit their way out of
- [Identity Architecture](identity-architecture.md): the agent
  identities and their permission shapes
- [Credential Management](credential-management.md): how credentials
  are minted and selected
