# vrg-plugin-loaded

**Installed as:** `vrg-plugin-loaded` (Python console script)

**Source:** `src/vergil_tooling/bin/vrg_plugin_loaded.py`

Answers one read-only question: is the plugin release that carries a set of
tasks loaded in every running Claude Code session? A deployment task whose
step is "every running session reloads its plugins" uses it instead of asking
a human to paste `/reload-plugins` output, which gives only counts and not
which version was loaded. Its release check reuses
[`vrg-release-record`](release-record.md).

Any identity may run it. It only reads: GitHub, through the release check;
the task's repo, through a temporary bare fetch; and the local Claude Code
directory.

## Usage

```text
vrg-plugin-loaded --task OWNER/REPO#N [--task OWNER/REPO#M ...] [--plugin NAME] [--claude-dir DIR] [--json]
```

| Argument | Meaning |
|---|---|
| `--task OWNER/REPO#N` | A task whose release must be loaded. Repeat for each task. Every task must be in one repo, since one plugin is released from one repo |
| `--plugin NAME` | The plugin's name, matched on the part of its `installed_plugins.json` key before `@`. Default `vergil` |
| `--claude-dir DIR` | The Claude Code directory. Default `~/.claude` |
| `--json` | Print the JSON report. Without it, a readable summary. The exit codes are the same either way |

## What it does

1. **release**: runs the [`vrg-release-record`](release-record.md) check on
   each task. Every task must pass; the passing records give each release's
   version and tag.
2. **installed**: reads `<claude-dir>/plugins/installed_plugins.json`, of the
   form `{"version": 2, "plugins": {"<name>@<marketplace>": [entry, ...]}}`.
   An entry must carry `version` (`X.Y.Z`), `scope`, `installPath`,
   `installedAt`, `lastUpdated` (an ISO 8601 timestamp with a timezone) and
   `gitCommitSha` (40 lowercase hex characters). A missing or invalid field is
   an error. An entry passes when its version is the release version or later,
   and its `gitCommitSha` carries each release tag's commit: equal to it when
   the entry is at that tag's version, a descendant of it when the entry is
   later. The tag commits come from `git ls-remote`, and the ancestry from
   `git merge-base --is-ancestor` in a temporary bare fetch of the task's repo.
   Of the passing entries, the one with the latest `lastUpdated` is used, and
   its `lastUpdated` is the install time. The `scope` is reported, not checked.
3. **sessions**: reads each transcript `<claude-dir>/projects/*/*.jsonl` (the
   top level only, not subagents) whose file modification time is after the
   install time and which uses the plugin. A transcript uses the plugin when
   its text holds `/<plugin>:` (a skill or command of the plugin) or
   `plugins/cache/<marketplace>/<plugin>/` (the plugin's install path). Its
   effective start is the later of its session start and its last reload. The
   session start is the timestamp of its first record that carries one. A
   reload is a user record whose content holds
   `<command-name>/reload-plugins</command-name>`, taken at that record's
   timestamp. A session passes when its effective start is after the install
   time. Every failing session is named with its session id, project
   directory, start and last reload.

A check that cannot be made is never a pass. A transcript with a malformed
JSON line, or a record whose timestamp is missing or has no timezone, is an
error naming the file and line. A missing `installed_plugins.json` or
`projects` directory is an error too. When the release check fails, the
installed and sessions checks are `not-evaluated`, since the release is not
known.

## Output

One JSON object on stdout with `--json`:

```json
{
  "plugin": "vergil",
  "verdict": "fail",
  "failed": ["sessions"],
  "checks": {
    "release": {"verdict": "pass", "reasons": [], "tasks": []},
    "installed": {
      "verdict": "pass",
      "reasons": [],
      "release": "2.1.3",
      "tags": {"v2.1.3": "<sha>"},
      "installs": [{"key": "vergil@vergil-project", "version": "2.1.3", "used": true}]
    },
    "sessions": {
      "verdict": "fail",
      "reasons": ["session <id> in <project> started <time>, last reload none: not after the install at <time>"],
      "install": "2026-11-20T09:00:00+00:00",
      "checked": 2,
      "failed": [{"session": "<id>", "project": "<project>", "path": "<path>", "started": "<time>", "lastReload": null}]
    }
  }
}
```

`verdict` is `pass` only when all three checks pass. `failed` names each check
whose verdict is `fail`; a `not-evaluated` check is explained in its
`reasons`.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | `pass`: the release is installed in the plugin and every running session reloaded after the install |
| 1 | An error: a release or git read failed, or `installed_plugins.json`, the `projects` directory or a transcript is missing or malformed. The error is on stderr and nothing is printed on stdout |
| 2 | A usage error |
| 3 | `fail`: a check failed; `failed` and the reasons name each one |
