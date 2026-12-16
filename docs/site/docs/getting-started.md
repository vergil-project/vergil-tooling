# Getting Started

A quickstart for putting a repository under vergil-tooling. You
install the host tools, let `vrg-github-repo-init` create (or adopt)
the repository, and verify the result. For the detailed walkthrough,
see [Consuming Repo Setup](guides/consuming-repo-setup.md).

## Prerequisites

Install these on your host:

- **Homebrew** (macOS) — with the Xcode Command Line Tools, which Homebrew
  needs (`xcode-select --install`). Install the host tools below with it.
- **git** — `brew install git` on macOS; `vrg-git`, `vrg-commit` and the PR
  workflow run it on the host
- **Docker** — the dev container engine
- **uv** — Python package manager
  ([install](https://docs.astral.sh/uv/getting-started/installation/))
- **`gh` CLI** — GitHub CLI, authenticated as you
  (`gh auth login`)
- **macOS or Linux** (Bash)

Everything else — language runtimes, linters, test frameworks — lives
inside the dev container. The `vrg-*` tools are installed on the host
with `uv tool install`.

This list is the minimum to get started. On macOS, once vergil-tooling is
installed (step 1), `vrg-host status` is the complete host-dependency check: it
reports every tool Vergil needs on the host, including the Command Line Tools,
git and the agent-VM tools, and flags anything missing or out of date.

## 1. Install vergil-tooling on the host

Set `VERSION` to the newest release on the
[releases page](https://github.com/vergil-project/vergil-tooling/releases)
(for example `2.1.10`, with no leading `v`), then run:

```bash
VERSION=X.Y.Z
env -u UV_PYTHON -u UV_PYTHON_PREFERENCE -u UV_NO_MANAGED_PYTHON \
  uv tool install --force --no-config --python 3.15 --managed-python \
  "vergil-tooling @ git+https://github.com/vergil-project/vergil-tooling@v${VERSION}"
vrg-tooling-install "v${VERSION}"
```

The first line installs the tag `v<VERSION>` on uv's managed Python 3.15,
with no uv config file and no `UV_PYTHON*` variable able to change the
interpreter, but with its dependencies resolved fresh. The second,
[`vrg-tooling-install`](reference/cli-tools-overview.md#vrg-tooling-install),
reinstalls the same tag with its dependencies pinned by that tag's own
`uv.lock`. Each vergil-tooling release runs `vrg-tooling-install` with the
just-released version (its `[publish].install` in `vergil.toml`),
but only on the Mac that runs that release. On any other host, run
`vrg-tooling-install vX.Y.Z` with the new version to upgrade; see
[Keeping up to date](guides/consuming-repo-setup.md#keeping-up-to-date). If
an installed `vrg-tooling-install` ever fails, these two lines are also the
way to reinstall by hand. A release of a Claude Code plugin repo, which
sets `[publish].reload-plugins = true` in its `vergil.toml`, also ends with
a reminder to run `/reload-plugins` (or restart) in every running Claude
Code session; see [the reload reminder](guides/releasing.md#the-reload-reminder).

This installs all `vrg-*` console scripts into `~/.local/bin/`.
`uv`'s official installer already puts that directory on `PATH`; with
a Homebrew-installed `uv`, run `uv tool update-shell` once to add it.

```bash
which vrg-container-run    # should resolve to ~/.local/bin/vrg-container-run
vrg-container-run --help   # should print usage
```

On macOS, `vrg-host` then reports the health of every tool Vergil needs on
the host (installed vs. latest, missing tools, health checks) and upgrades
them:

```bash
vrg-host                   # read-only status report; exit 0 = all OK
vrg-host upgrade --all     # upgrade the tools vrg-host manages
```

See the [vrg-host reference](reference/dev/host.md) for the dependency list
and for pinning a tool that a new release has broken.

vergil-tooling is also published as a signed `.deb`/`.rpm` package for
Linux consumers outside Vergil. Vergil's own installs (the dev container
cache, CI and the Lima and cloud agent VMs) use `uv` from git, not the
package. To use the package, follow the
[`vergil-project/packages` README](https://github.com/vergil-project/packages#readme)
to set up the apt or dnf repository. Check the downloaded signing key
against the pinned primary fingerprint
`B3A1D804DC03AB036566A4E367861822166ECABE`.

### From the forge

After the move to the local forge (epic
[vergil-project/.github#2172](https://github.com/vergil-project/.github/issues/2172)),
GitHub holds only released states. A change that exists only on the forge, such as a
fix to `vrg-git`, the hook guard or a `vrg-forge-*` tool, is installed by hand from the
forge. Each path below reads the forge's origin from
`~/.config/vergil/services-forge-origin` and authenticates with the machine's own
forge credential: on the Mac, the human's (git uses the credential helper the human set
up for the forge origin, and the forge API reads the token in
`~/.config/vergil/forge-human-token`, mode `0600`); in an agent VM, the agent's guest
token in `~/.config/vergil/forge-token`. A VM never falls back to the Mac's credential:
a missing guest token is an error naming its path. No token is written to any git
config or settings file.

- **Tooling on the Mac.** `vrg-tooling-install --from-forge <ref>` resolves and fetches a
  branch, tag or commit of the forge's `vergil-project/vergil-tooling` and installs it
  as `vrg-tooling-install <ref>` does for GitHub, locked to that commit's `uv.lock`.
- **Tooling in an agent VM.** `vrg-vm update --from-forge <ref>` installs that ref of the
  forge's vergil-tooling inside the running VM, with the guest's token and origin file
  that `vrg-vm` injected. Like `--tag`, it is a temporary override: a plain
  `vrg-vm update` returns the VM to its release. `vrg-vm create --from-forge <ref>` and
  `vrg-vm rebuild --from-forge <ref>` install the same way when they build the VM.
  Off-platform boxes cannot reach the forge, so `update --from-forge` refuses them.
- **VM templates.** `vrg-vm create --from-forge <ref>` and `rebuild --from-forge <ref>`
  read `templates/agent.yaml` of the forge's `vergil-project/vergil-vm` at `<ref>` (and,
  for an off-platform box, its OpenTofu module archive) from the forge's API, with the
  human's token. Without `--from-forge` both come from GitHub at the release tag.
- **The plugin.** Declare the vergil marketplace as a `git` source in
  `~/.claude/settings.json`, with the ref to follow, instead of the `github` source:

  ```json
  "extraKnownMarketplaces": {
    "vergil-marketplace": {
      "source": {
        "source": "git",
        "url": "http://forge.home.arpa:<port>/vergil-project/vergil-claude-plugin.git",
        "ref": "develop"
      }
    }
  }
  ```

  `vrg-host plugins` and every VM refresh (`vrg-vm update`, `start`, `rebuild`) then add,
  update and verify it like any other marketplace, so the next refresh never reverts it.
  Claude Code's clone authenticates through `GIT_CONFIG_*` environment variables that
  the refresh sets for its own calls only: the guest token's header in a VM, and nothing
  on the Mac. Verification checks the `git` source by its `url` and `ref`, which is what
  `claude plugin marketplace list --json` reports for it (`"source": "git"`, with no
  `repo`, recorded on Claude Code 2.1.341); a name registered at another URL or ref is a
  reported failure. A plugin installed any other way is reverted by the next refresh.

## 2. Create or adopt the repository

`vrg-github-repo-init` builds a managed repository that conforms from
its first commit. Run it in a human shell: it uses your `gh`
credentials for `gh repo create` and the GitHub settings, and it
refuses to run under an agent identity.

**A new repository.** Run it from inside the directory named after
the GitHub org (or any subdirectory of it), or name the clone's
parent directory with `--target-dir`:

```bash
cd ~/dev/projects/<org>
vrg-github-repo-init <org>/<name>
```

The wizard prompts for the project description, repository type,
primary language, branching model, versioning scheme, release model
and the other `vergil.toml` values. Every prompt has a matching flag;
`--non-interactive` runs with no prompts and fails loudly if a
required flag is missing (see `vrg-github-repo-init --help`).

**An existing repository.** From the root of its clone, on a feature
branch:

```bash
vrg-github-repo-init --adopt
```

Adopt overwrites every Vergil-managed file to its canonical state —
`vergil.toml`, `CLAUDE.md`, `.claude/settings.json`,
`.claude/hooks/guard.sh`, `LICENSE`, `README.md`, `.gitignore`,
`.github/dependabot.yml`, the CI/CD workflows and the docs site config — and applies the GitHub
settings, rulesets and labels. It asks for confirmation first. Values
already in `vergil.toml` become the prompt defaults, and hand-written
tables such as `[package]` or `[container]` are kept. Review the
resulting commits and land them through a PR.

Either way, the repository ends up with:

| Path | What it is |
|---|---|
| `vergil.toml` | The repository profile and tooling config |
| `CLAUDE.md` | Agent guidance: a short header, the canonical template region between its `vergil:template:claude-md` markers (fleet-wide agent policy such as worktrees, `vrg-git`/`vrg-gh`, validation and the PR handoff), then your repo's own notes; at most 200 lines in all (see [Consuming Repo Setup](guides/consuming-repo-setup.md#claudemd)) |
| `.claude/settings.json` | Wires the hook guard, enables the Vergil Claude Code plugin, turns off Claude Code's AI co-author attribution, and turns off idle compaction |
| `.claude/hooks/guard.sh` | Hook-guard shim that blocks raw `git`/`gh`, and raw issue and PR content reads, in agent sessions |
| `.gitignore` | The vergil-managed ignore block for your language, including `.worktrees/` |
| `.github/dependabot.yml` | The canonical report-only Dependabot config: every entry has `open-pull-requests-limit: 0`, so Dependabot never opens a PR |
| `.github/workflows/` | `ci.yml`, `ops.yml` (nightly config update and fleet sync, branch sweep and Dependabot alert audit), `epic-rollup.yml`, and `cd.yml` when the repo publishes releases or docs |

`.claude/settings.json` is the packaged template
[`claude_settings.json`](https://github.com/vergil-project/vergil-tooling/blob/develop/src/vergil_tooling/data/claude_settings.json),
unchanged. It enables the plugin but does not define its marketplace,
which lives in your user settings (see
[Claude Config Ownership](guides/claude-config-ownership.md)). Its
`attribution` block is what keeps Claude Code from adding an AI
co-author trailer to commits and PRs; AI co-author attribution is not
used (#3200):

```json
"attribution": {
  "commit": "",
  "pr": ""
}
```

## 3. Verify

```bash
# Full validation, inside the dev container
vrg-container-run -- vrg-validate

# Config audit: vergil.toml, CLAUDE.md, .claude/, .gitignore, workflows,
# and the GitHub settings (exit 0 compliant, 1 drift, 2 could not complete)
vrg-github-repo-config audit
```

`vrg-validate` includes the
[repo-profile check](reference/lint/repo-profile.md), which checks
`vergil.toml`.
The hook guard fires on Claude Code `Bash` tool calls; to test it end
to end, have Claude Code try a raw `git commit` in a session in the
repository.

## Next steps

- **[Consuming Repo Setup](guides/consuming-repo-setup.md)** —
  what each generated file does, the `vergil.toml` profile, CI, the
  config audit, keeping up to date, and troubleshooting.
- **[Identity Setup](guides/account-setup.md)** — the GitHub App
  identities that AI agents run as.
- **[Git Workflow](guides/git-workflow.md)** — branching, commit /
  PR / finalize cycle, two-layer enforcement, worktrees in practice.
- **[Worktree convention spec][worktree-spec]**
  — full rationale for the parallel-agent convention, failure
  modes, memory-path implications.

[worktree-spec]: https://github.com/vergil-project/vergil-tooling/blob/develop/docs/specs/worktree-convention.md
