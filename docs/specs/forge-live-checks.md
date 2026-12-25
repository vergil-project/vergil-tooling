# Forge live checks

The live checks that settle the forge behaviours the tooling assumes from Gitea lineage, not from a run
against Forgejo: audit gap G16, recorded as vergil-project/vergil-tooling#5940 (source: the forge readiness
audit, `docs/specs/forge-readiness-audit.md`, vergil-project/vergil-tooling#5926). Written 2026-12-22 against
the code on this branch.

This document plans the checks and says how each is run. The results of the run of 2026-12-25 are recorded in
section 5. Every expected result below is an expectation, labelled as such; the observed results are in section 5.

Code references are by file and function, under `src/vergil_tooling/` unless a `bin/` path is given. The
audit's line numbers are stale: the code has moved since it was written.

## 1. Purpose and scope

- **Gap.** The audit's G16 (with C8 and H3 in its area sections) lists client behaviours that were written
  from Gitea-lineage knowledge and are marked "unverified: needs a live check". This file is that list.
- **Where the checks run.** Against the kept trial org `vergil-project-trial` on Forgejo 17.0.2 (the version
  T1, vergil-project/vergil-services#95, recorded). Never against the production forge org.
- **What the checks may write.** Reads only, or writes to disposable fixture items in the trial org (section 3).
  No check writes to a repo outside the trial org.
- **When.** Before the cutover replay. Every row in section 5 is filled in before the replay runs. A differing
  result stops the replay until its fix task is approved (section 3.6).
- **Not in scope.** The known gaps the audit lists and does not re-propose: #5917 (comment paging), #5924
  (verify authorship) and #5925 (`vrg-git`'s issue and branch checks). The audit's C1 is #5924 and is not
  checked here.

Code on this branch already differs from the audit in three places, so the checks test the current code:

- The client pages with `X-Total-Count`, and stops on an empty page once the rows reach that count (audit C2).
  A forge that caps `limit` below 50 is read in full when it sends the header, and the read ends on an empty
  page when it does not. See `ForgejoClient.request` in `lib/forgejo/client.py`.
- `list_comments` in `lib/forgejo/issues.py` checks the row count against the issue's own `comments` count
  (audit C3). For a PR the expected rows are that count less the PR's published reviews, because Forgejo 17
  counts a review in `comments` and the comments route never lists one. L23 tests that the field is present
  and equal to the rows on a migrated issue, and that the review adjustment holds on a migrated PR.
- The repo-visibility 404 is handled in `lib/cutover/replay.py` (`_exists`, `repo_visible`) and in
  `lib/cutover/verify.py` (`_Forge`, audit C10). L21 and L22 test the forge's answers.

## 2. Already confirmed live (data, not checks)

These were confirmed during the epic. They are cited here, not re-run, and are not listed as checks. The
paging checks (L1 to L4) therefore cover only the dependencies, blocks and pulls routes and the server cap.

- The issue list accepts `q`, `labels` and `type`, and the label routes work: #5947.
- `X-Total-Count` paging on the issue list: #5939.
- Once a PR's head branch is deleted, its `head.ref` reads `refs/pull/<N>/head`: #5950.
- The agent's merge is refused with HTTP 405: T1 step 10 (vergil-services#95).
- A renamed user's old name answers HTTP 307: vergil-services#127. The client refuses every redirect
  (`_NoRedirect`), so a 307 is a `ForgejoError` with status 307.
- The API never fills `original_author` on issues or comments: T1 step 9 (vergil-services#95).

## 3. How a check is run

### 3.1 Fixtures

Create or identify these once, in the trial org, before section 4 runs. Each is disposable.

- **F1, migrated closed issue** in `vergil-project-trial/<fixture repo>`, chosen by its issue number. Name it
  directly, not by the `migrated` field: after `remap-authors` every item reads `migrated: false`, so the field
  no longer finds migrated items. The run used `vergil-services#129`; check with
  `vrg-forge-issue list --repo vergil-project-trial/<fixture repo> --json` that its `state` is `closed`.
- **F2, migrated open issue** in the same repo, chosen by its issue number (the same reason as F1). The run used
  `vergil-services#106`. L13 closes it, and `vrg-forge-issue reopen` restores it afterwards.
- **O1, O2 and O3, native open issues**, created by the run: `vrg-forge-issue create --repo
  vergil-project-trial/<fixture repo> --title "live check O1" --body-file <file>`, and likewise O2 and O3. O3 is
  used only by L12.
- **C1, native closed issue**, created by the run and then closed with `vrg-forge-issue close`.
- **P1, migrated open PR** whose head branch still exists. Find it by reading the forge, and use it read only. Look
  first in the trial org. The run used `vergil-project-trial/vergil-containers#1149`, head
  `automation/upstream-refresh/51539308295`, in the trial org, read only. If no such PR exists at all, L16 is
  recorded as "no fixture", not as a pass.
- **B1, slash-named branch** `feature/<O3>-live-check-slash` in the fixture repo, where `<O3>` is O3's issue number
  (so O3 is created first). Push it with `vrg-git push`, with one open PR into `develop`, made by
  `vrg-forge-pr create --repo vergil-project-trial/<fixture repo> --head feature/<O3>-live-check-slash --base develop
  --title "live check slash" --body-file <file>`. `vrg-git` refuses the name `feature/live-check/slash`, so it is
  not used. The branch name keeps a `/` after `feature`, which is what the slash checks need.
- **X, a repo the token cannot see: not available.** No repo on the trial forge is hidden from a signed-in token,
  because every repo on the forge is public inside the sealed instance (`vergil-project/.github`
  `epics/2172-forgejo-migration/spec.md` section 7.4: every org and repo on the forge is public inside the sealed instance).
  L21 is therefore recorded as "no fixture" (section 4, L21). Nothing is sent to an invisible repo.
- **Largest trial repo**, `<largest repo>`: the trial repo with the most issues and pull requests, used by L4
  and L15.
- **The fixture repo's `develop` branch** exists (L3, L17 and `vrg-forge-pr create` use it).

### 3.2 Credentials

- The checks use the human's forge token, read by the tooling from `~/.config/vergil/forge-human-token`
  (`lib/forge_access.py:human_token_path`). It is read through `forge_client()` in `lib/forgejo/client.py`;
  the origin comes from `~/.config/vergil/services-forge-origin`. No command or snippet in this file puts a
  token on a command line, in a URL, or in output.
- Run the checks from the host, from the vergil-tooling checkout with `uv run` (the dev setup in the repo's
  CLAUDE.md). The human runs them, or the user agent session on the host runs them when `vrg-whoami` does not
  report `audit`.
- Never run the checks inside an agent VM. `forge_client()` then uses the guest's agent token
  (`lib/forge_access.py:in_guest`), not the human's. The audit identity never runs them.
- The probe in 3.3 calls the client's private `_exchange` because `ForgejoClient.request` hides the status and
  the headers. If that helper is renamed, the probe changes with it.

### 3.3 Tools

Run the existing tools first:

- `vrg-forge-issue` (`bin/vrg_forge_issue.py`): `read`, `list --json`, `create`, `comment`, `label add|remove`,
  `edit`, `reopen`, `ensure-label`, `close`, `dep add|remove|list`. A `ForgejoError` prints its method, path
  and status, so a wrong status shows on failure. A refused close prints `is blocked by open issues: <blockers>`
  and exits 1.
- `vrg-forge-pr` (`bin/vrg_forge_pr.py`): `create`, and `status --repo <owner/repo> --number <N>`, which prints
  the PR as JSON (`head`, `base`, `state`, `merged`).
- `vrg-git`: `push`, `fetch` and `ls-remote` against the fixture repo's origin.

Where no tool shows the status, headers or raw body, use the probe. It is one `python -I` snippet; the checks
name it as "the probe":

```text
uv run python -I -c '
import json, sys
from vergil_tooling.lib.forgejo.client import forge_client
method, path = sys.argv[1], sys.argv[2]
body = None if len(sys.argv) < 4 else json.load(open(sys.argv[3]))
status, raw, headers = forge_client()._exchange(method, path, path, body, tuple(range(100, 600)))
rows = json.loads(raw) if raw.startswith(b"[") else None
print("status", status, "X-Total-Count", headers.get("X-Total-Count"),
      "rows", None if rows is None else len(rows))
print(raw[:300].decode(errors="replace"))
' GET /repos/<owner>/<repo>/issues/<N>
```

The path is relative to `/api/v1`. A JSON body (for PATCH or DELETE) is written to a file outside the repo,
and its path is the third argument. Only the status, the header and the first 300 bytes of the body are
printed.

For the archive and the repo-visibility checks there is no CLI. Those checks use two more snippets, written
where they are used (L14 and L21).

### 3.4 Who runs what

The checks are read-only, or write only to fixtures in section 3.1. They do not run `vrg-cutover replay`, which
writes to the forge as the cutover step. The repo-visibility snippet calls `replay._exists` and `repo_visible`,
which only read.

### 3.5 Recording results

Each run fills in its row in section 5: the date, the observed result (a status, a count, a field shape, an
exit code or a message, with no token and no body text beyond the probe's 300 bytes), whether it matches the
expectation, and the change the code needs if it does not. A result not yet known is "not run".

### 3.6 A differing result

A check whose result differs from its expectation files a fix task in vergil-project/vergil-tooling before the
cutover replay. The fix task needs the human's approval before it is filed. The replay does not start while any
row is "not run", or while a row differs without an approved fix task. The owner accepted L1 and L2 as settled
(section 5, notes), so no fix task is filed for them and they are not held to this rule.

## 4. The checks

Each check gives: the call site, what the code assumes, the command to run against the trial org, the expected
result (an expectation, not an observation), and the code that changes if the result differs.

The dependency checks use one set of native issues, so the order of runs in section 5 matters: O1 depends on O2
(L5), C1 depends on O2 (L6), O1 depends on C1 (L7), F2 depends on F1 (L8). Those links are read by L1 to L4, then
L9 removes O1's link to O2, and L12 and L13 then add their own blocker links.

### L1. Paging on the dependencies route

- **Call site.** `lib/forgejo/issues.py:dependencies`, and `_open_blockers` (which runs after a 412).
- **Assumes.** `GET /repos/{o}/{r}/issues/{n}/dependencies` takes `page` and `limit`, sends `X-Total-Count`, and
  honours `limit`. `ForgejoClient.request` sends both parameters on every page.
- **Command.** On O1, which has two dependencies (O2 and C1): `vrg-forge-issue dep list
  vergil-project-trial/<fixture repo>#<O1>`. Then the probe with `GET /repos/vergil-project-trial/<fixture
  repo>/issues/<O1>/dependencies?page=1&limit=1`, and again with `page=2&limit=1`.
- **Expected.** `limit=1` returns one row, `X-Total-Count` is 2, and `page=2` returns the other row. The `dep list`
  output lists O2 and C1.
- **Code that changes if it differs.** If `limit` or `page` is refused (a 4xx), `ForgejoClient.request` must not
  send `limit` on this route: add a per-route page size. If the route ignores `page` but sends `X-Total-Count`,
  `request` raises the repeated-page error (loud, no silent loss) and the route is the fix. If it ignores `limit`
  only, no code change, since `request` reads by page.

### L2. Paging on the blocks route

- **Call site.** `lib/forgejo/issues.py:blocks`, used by `vrg-forge-issue dep list`.
- **Assumes.** As L1, on `GET .../issues/{n}/blocks`.
- **Command.** On O2, which blocks O1 and C1 (both depend on it): the probe with `GET
  /repos/vergil-project-trial/<fixture repo>/issues/<O2>/blocks?page=1&limit=1`, then `page=2&limit=1`.
- **Expected.** As L1: one row for `limit=1`, `X-Total-Count` is 2, and `page=2` returns the other row.
- **Code that changes if it differs.** As L1: the fix is in `ForgejoClient.request` or in `blocks`.

### L3. Paging on the pulls route

- **Call site.** `lib/forgejo/pulls.py:open_pulls` (the push guard `bin/vrg_git.py:_forge_open_pr_refusal` calls
  it) and `pulls_for_branch`.
- **Assumes.** `GET /repos/{o}/{r}/pulls?state=open` takes `page` and `limit`, sends `X-Total-Count`, and honours
  `limit`. `open_pulls` keeps only the PRs whose base matches its `base` argument (`develop` in the push guard).
- **Command.** The probe on `GET /repos/vergil-project-trial/<fixture repo>/pulls?state=open&page=1&limit=1`, for
  `X-Total-Count` (the count of all open PRs). Then this snippet, which pages the listing and applies the same
  base filter as `open_pulls`:

  ```text
  uv run python -I -c '
  from vergil_tooling.lib.forgejo import pulls
  from vergil_tooling.lib.forgejo.client import forge_client
  c = forge_client()
  repo = "vergil-project-trial/<fixture repo>"
  rows = c.request("GET", f"/repos/{repo}/pulls?state=open", paged=True)
  found = pulls.open_pulls(c, repo, base="develop")
  print("open rows", len(rows), "open into develop", len(found))
  print("develop numbers", sorted(p.number for p in found))
  '
  ```

- **Expected.** `open rows` equals the probe's `X-Total-Count`. The `develop numbers` are the rows whose `base.ref`
  is `develop`. (Expectation.)
- **Code that changes if it differs.** A row count below `X-Total-Count`: a defect in the paged loop of
  `ForgejoClient.request`, which the fix changes. The push guard fails closed on a lookup error, so a wrong
  count refuses pushes rather than letting them through.

### L4. The server cap, MAX_RESPONSE_ITEMS

- **Call site.** The server setting `[api] MAX_RESPONSE_ITEMS` in the trial forge's `app.ini`. Forgejo's
  configuration reference gives 50 as the default; that is outside knowledge, not read from this repo. The client
  sends `PAGE_LIMIT` (50) in `lib/forgejo/client.py`. Every paged route is capped the same way (L1 to L3 and
  `list_issues`).
- **Assumes.** The server caps `limit` at `MAX_RESPONSE_ITEMS`, and a read whose `limit` is above the cap is still
  read in full through `page`, because the client stops on `X-Total-Count`.
- **Command.** On `<largest repo>` (more than 50 issues, so the cap is reached): the probe with `GET
  /repos/vergil-project-trial/<largest repo>/issues?state=all&page=1&limit=1000`, and the same with `limit=10`.
  The first reports the rows returned against `X-Total-Count`; the second reports 10 rows when the total is above
  10. Then this snippet, which reads the list through the client:

  ```text
  uv run python -I -c '
  from vergil_tooling.lib.forgejo import issues
  from vergil_tooling.lib.forgejo.client import forge_client
  rows = issues.list_issues(forge_client(), "vergil-project-trial/<largest repo>")
  print("list_issues rows", len(rows))
  '
  ```

  Compare `list_issues rows` with the `X-Total-Count` of the `state=all` probe (the `limit=1000` probe, which
  is the same listing).
- **Expected.** With `limit=1000` the rows returned are `min(total, cap)`. With the default cap (50, outside
  knowledge), that is 50 when the total exceeds 50. With `limit=10` the rows returned are 10. `list_issues rows`
  equals `X-Total-Count`. The cap is recorded from the rows the probe returns and checked against the trial
  forge's `app.ini`, which the human reads on the forge host.
- **Code that changes if it differs.** `list_issues` with fewer rows than `X-Total-Count` is a defect in the paged
  loop of `ForgejoClient.request`, which the fix changes. If a route sends no `X-Total-Count` and the cap is below
  50, the empty-page rule still reads it in full, so no change is needed; a route that ignores `page` raises the
  repeated-page error instead.

### L5. add_dependency between two open issues (baseline)

- **Call site.** `lib/forgejo/issues.py:add_dependency` (POST, `ok=(201,)`), and its read-back `dependencies`.
- **Assumes.** A link between two open native issues is created with 201, and the read-back shows it.
- **Command.** `vrg-forge-issue dep add <O1> <O2>`, then `vrg-forge-issue dep list <O1>`.
- **Expected.** Exit 0, and `depends on:` lists O2. This is the baseline the other dependency checks compare with.
- **Code that changes if it differs.** If the POST is not 201, `ok=(201,)` in `add_dependency` changes, after the
  observed status is recorded. If the read-back omits the link, `_ref_of` (the row's `repository.full_name` and
  `number`) is where the row shape is read.

### L6. add_dependency with a closed dependent

- **Call site.** `lib/forgejo/issues.py:add_dependency`.
- **Assumes.** The forge accepts a dependency on a closed dependent. `replay()` in `lib/cutover/replay.py` writes
  links before it closes continuations, so the dependent is still open when the link is written.
- **Command.** `vrg-forge-issue dep add <C1> <O2>`, then `vrg-forge-issue dep list <C1>`.
- **Expected.** Exit 0, and the link is listed. (Expectation.)
- **Code that changes if it differs.** If the forge refuses a link on a closed dependent, `replay()` must link a
  closed dependent before it closes it: the order is in `replay()`, and `_close_continuation` is the closing step.
  `add_dependency` itself does not change.

### L7. add_dependency with a closed blocker

- **Call site.** `lib/forgejo/issues.py:add_dependency`; `_open_blockers` counts only rows whose `state` is `open`.
- **Assumes.** The forge accepts a closed blocker, and its row reads `state` `closed`, which `_open_blockers` skips.
- **Command.** `vrg-forge-issue dep add <O1> <C1>`, then `vrg-forge-issue dep list <O1>`.
- **Expected.** Exit 0, and C1 is listed under `depends on:`. L12 checks that `_open_blockers` does not count C1.
  (Expectation.)
- **Code that changes if it differs.** If the forge refuses a closed blocker, `replay()` writes that link before it
  closes the blocker, as for L6. If a closed row's `state` is neither `open` nor `closed`, `_open_blockers` raises on
  it (loud); its state test changes.

### L8. add_dependency with a migrated dependent and a migrated blocker

- **Call site.** `lib/forgejo/issues.py:add_dependency`; `replay()` and `_require_issues` in `lib/cutover/replay.py`.
- **Assumes.** Migrated items (poster `Ghost`, no `original_author`) take dependencies the same way as native ones.
- **Command.** `vrg-forge-issue dep add <F2> <F1>`, then `vrg-forge-issue dep list <F2>`.
- **Expected.** Exit 0, and F1 is listed under `depends on:`. (Expectation.)
- **Code that changes if it differs.** If the forge refuses a migrated dependent or blocker, the replay cannot write
  those edges: `replay()` raises, and nothing after that edge is written. Record it as a stop for the replay. If a
  migrated row's `repository` has another shape, `_ref_of` raises naming the ref (loud).

### L9. remove_dependency returns 201 and the link is gone

- **Call site.** `lib/forgejo/issues.py:remove_dependency` (DELETE `.../dependencies` with the blocker as a JSON body,
  `ok=(201,)`).
- **Assumes.** Forgejo 17 answers 201, and reads the blocker from the body.
- **Command.** `vrg-forge-issue dep remove <O1> <O2>`, then `vrg-forge-issue dep list <O1>`. For the status, add the
  link again with `vrg-forge-issue dep add <O1> <O2>`, then use the probe with method `DELETE`, path
  `/repos/vergil-project-trial/<fixture repo>/issues/<O1>/dependencies`, and a body file holding
  `{"index": <O2 number>, "owner": "vergil-project-trial", "repo": "<fixture repo>"}`.
- **Expected.** The CLI exits 0, which means 201 since `ok=(201,)`, and O2 is gone from `dep list`. The probe reports
  `status 201`. (Expectation.)
- **Code that changes if it differs.** If the status is 204 or 200, `ok=(201,)` in `remove_dependency` changes to the
  observed code. If the link stays, the forge ignores the body, and `remove_dependency` needs another request form.
- **Noted (from the run, not a check).** Removing a dependency that is not there answers HTTP 500, not 404. The tool
  reports it as an error (`vrg-forge-issue` exits 1 with the status). No code changes for it.

### L10. add_labels by name

- **Call site.** `lib/forgejo/issues.py:add_labels` (POST `.../labels` with `{"labels": [names]}`, `ok=(200,)`). Used by
  `vrg-forge-issue label add`, and by the advisories fold for `security` (`lib/cutover/advisories.py`).
- **Assumes.** Forgejo 17 takes label names, not ids, and answers 200.
- **Command.** `vrg-forge-issue ensure-label --repo vergil-project-trial/<fixture repo> live-check`, then
  `vrg-forge-issue label add vergil-project-trial/<fixture repo>#<O1> live-check`, then
  `vrg-forge-issue list --repo vergil-project-trial/<fixture repo> --json`, checking O1's `labels`.
- **Expected.** Exit 0, and O1's `labels` include `live-check`. (Expectation: the forge answers 200.)
- **Code that changes if it differs.** A status other than 200: `ok=(200,)` changes. If the forge takes only ids,
  `add_labels` resolves the names through the repo's label list (the route `ensure_label` reads) before the POST.

### L11. add_labels with an unknown label

- **Call site.** `lib/forgejo/issues.py:add_labels`. `create_issue` labels through it (audit C9).
- **Assumes.** Forgejo 17 does not refuse an unknown label name on add. The v17.0 source
  (codeberg.org/forgejo/forgejo, branch v17.0, `routers/api/v1/repo/issue_label.go`, `AddIssueLabels` through
  `prepareForReplaceOrAdd`) resolves the names with `GetLabelIDsInRepoByNames` (`models/issues/label.go`), a
  `WHERE repo_id=? AND name IN (...)` find that drops a name matching no label. It then adds the rest and answers 200
  with the issue's full label list. So the forge answers 200 and the name is silently dropped. (Source reading, not
  yet observed live.) `add_labels` therefore reads the 200 body back and raises a 422 `ForgejoError` for an absent
  name. `remove_label` needs no change: it reads the issue's labels first and raises a 404 when the label is absent.
- **Command.** `vrg-forge-issue label add vergil-project-trial/<fixture repo>#<O1> no-such-live-check-label`, then
  `vrg-forge-issue list --repo vergil-project-trial/<fixture repo> --json`, checking O1's `labels`.
- **Expected.** A non-zero exit whose message names `no-such-live-check-label` and says the repo has no such label,
  and no label added. The 422 comes from the client's read-back of the 200 body, not from the forge. (Expectation,
  from the source reading above. A 200 that skipped the name with no read-back would be a silent failure.)
- **Code that changes if it differs.** A 4xx for the unknown name: the forge's status and message reach the caller,
  which is already loud, and the read-back is not reached. A 200 whose body carries the name: the forge created the
  label, so this expectation is wrong and the spec is revised with the observed answer.

### L12. close with an open blocker: the 412 shape, and the blockers read

- **Call site.** `lib/forgejo/issues.py:close` (PATCH `{"state": "closed"}`, `ok=(200, 201)`; a 412 becomes
  `BlockedCloseError`) and `_open_blockers`.
- **Assumes.** A close with an open dependency is answered 412, with a body whose `message` `_message` reads, and
  `_open_blockers` lists the open blocker.
- **Command.** On O3, a native open issue that no other check links: `vrg-forge-issue dep add <O3> <O1>`, then
  `vrg-forge-issue close vergil-project-trial/<fixture repo>#<O3>`, which should exit 1 naming O1. Then the probe
  with method `PATCH`, path `/repos/vergil-project-trial/<fixture repo>/issues/<O3>`, and a body file holding
  `{"state": "closed"}`, to see the status and body. Then `vrg-forge-issue dep remove <O3> <O1>`, and
  `vrg-forge-issue close` on O3 again.
- **Expected.** The first close exits 1 with `is blocked by open issues: ...O1`. The probe reports `status 412` with a
  JSON `message`. The second close exits 0. (Expectation.)
- **Code that changes if it differs.** A status other than 412 (for example 409): the `exc.status != 412` test in
  `close` changes. A missing `message` is read by `_message` as the body text, so only a body with no text changes it.
  If the blockers are not listed, `_open_blockers` (its `repository` and `state` reads) changes.

### L13. close with an open blocker on a migrated issue

- **Call site.** `lib/forgejo/issues.py:close` and `_open_blockers`, on a migrated issue.
- **Assumes.** The 412 and the blocker listing are the same for a migrated dependent (audit C8).
- **Command.** `vrg-forge-issue dep add <F2> <O1>`, then `vrg-forge-issue close vergil-project-trial/<fixture repo>#<F2>`
  (exit 1 naming O1 expected), then the probe with `PATCH` on F2 and body `{"state": "closed"}`. Then
  `vrg-forge-issue dep remove <F2> <O1>`, and `vrg-forge-issue close` on F2 (exit 0 expected). Last,
  `vrg-forge-issue reopen vergil-project-trial/<fixture repo>#<F2>` restores F2 for L23.
- **Expected.** As L12: exit 1 naming O1, then `status 412` with a JSON `message`, then exit 0 once the blocker is gone.
  (Expectation.)
- **Code that changes if it differs.** As L12. A migrated row whose `repository` or `state` differs from a native row
  makes `_ref_of` or `_open_blockers` raise naming the ref (loud): the reader for that shape changes.

### L14. Archive for a ref containing `/`

- **Call site.** `lib/forge_fetch.py:fetch_archive` (`urllib.parse.quote(ref, safe="/")`, then `_get`, which calls
  `ForgejoClient.request_bytes`). The ref passes `lib/tooling_install.py:check_forge_ref`, whose `_FORGE_REF` allows
  `/`. The caller is `lib/vm_cloud.py` (the archive for `--from-forge`).
- **Assumes.** `GET /repos/{o}/{r}/archive/feature/<O3>-live-check-slash.tar.gz` answers 200 with a gzip body (`<O3>` is
  the B1 branch's number, as in 3.1).
- **Command.** Run:

  ```text
  uv run python -I -c '
  import sys, time
  from vergil_tooling.lib.forge_fetch import fetch_archive
  repo, ref = sys.argv[1], sys.argv[2]
  start = time.monotonic()
  data = fetch_archive(repo, ref)
  print("bytes", len(data), "gzip", data[:2] == b"\x1f\x8b",
        "seconds", round(time.monotonic() - start, 2))
  ' vergil-project-trial/<fixture repo> feature/<O3>-live-check-slash
  ```

- **Expected.** `gzip True`, with a byte count above zero. (Expectation.)
- **Code that changes if it differs.** A 404 for a ref with `/`: the archive route does not take a slashed ref.
  `fetch_archive` then resolves the ref to a commit sha and archives by sha, or `_FORGE_REF` refuses `/`
  (`lib/tooling_install.py`), which also changes what `vrg-vm --from-forge` accepts. A 4xx for another reason is
  recorded with its status.

### L15. Archive generation time against the 30 second timeout

- **Call site.** `lib/forgejo/client.py:TIMEOUT_SECONDS` (30), passed to `urllib` by `_exchange` for every request, and
  `fetch_archive` on the largest trial repo.
- **Assumes.** The archive is generated and sent within 30 seconds. Python's `urllib` timeout bounds each blocking
  socket operation, not the whole request (outside knowledge, the documented behaviour of Python's socket timeout), so
  an archive that trickles bytes can run past 30 seconds without a timeout error. The wall time is therefore measured
  and compared with 30.
- **Command.** The snippet of L14, with `<largest repo>` in place of `<fixture repo>` and `develop` as the ref.
- **Expected.** A wall time under 30 seconds. (Expectation; the repo records no measurement.)
- **Code that changes if it differs.** A timeout error (a `ForgeFetchError` for status 0, "request failed: timed out"):
  archive requests get their own timeout in `ForgejoClient` or `fetch_archive`. A wall time over 30 seconds with no
  error: the same change, since the limit is then not what the code assumes. The audit records no size cap; adding one
  is a separate decision, not a change this check makes.

### L16. A migrated open PR's head.ref is the branch name

- **Call site.** `lib/forgejo/pulls.py:open_pulls` (`head.ref`, read with `row_text`) and `pulls_for_branch`. The push
  guard `bin/vrg_git.py:_forge_open_pr_refusal` matches a branch against `head`.
- **Assumes.** For a migrated open PR whose head branch still exists, `head.ref` is that branch name. A deleted branch
  reads `refs/pull/<N>/head` (#5950, data), so this check uses a live branch.
- **Command.** `vrg-forge-pr status --repo <repo of P1> --number <P1>`, which prints `head`, and the `open_pulls` snippet
  of L3 for the same PR (with `<repo of P1>` in place of the fixture repo). P1 is found by reading, and is only read.
  The run used `vergil-project-trial/vergil-containers#1149` (head `automation/upstream-refresh/51539308295`) in the
  trial org, read only, because the fixture repo held no migrated open PR with a live head branch. Its result is
  recorded in section 5.
- **Expected.** `head` equals the branch name of P1. (Expectation.)
- **Code that changes if it differs.** A `refs/pull/<N>/head` head on a live branch: `open_pulls` and `pulls_for_branch`
  never match the branch, so `_forge_open_pr_refusal` lets a push to that branch through. The fix is in `_pull` and
  `open_pulls` (`lib/forgejo/pulls.py`): resolve the head by `head_sha`, or refuse a PR whose head is not a branch.

### L17. An open PR from a slash-named branch

- **Call site.** `lib/forgejo/pulls.py:open_pulls` and `pulls_for_branch`; `vrg-forge-pr create` (`bin/vrg_forge_pr.py`).
- **Assumes.** `head.ref` for `feature/<O3>-live-check-slash` (B1's branch, 3.1) is that exact string, with its slash, and
  `pulls_for_branch` finds the PR by it.
- **Command.** `vrg-forge-pr status --repo vergil-project-trial/<fixture repo> --number <B1>`, and then:

  ```text
  uv run python -I -c '
  from vergil_tooling.lib.forgejo import pulls
  from vergil_tooling.lib.forgejo.client import forge_client
  found = pulls.pulls_for_branch(forge_client(), "vergil-project-trial/<fixture repo>",
                                 "feature/<O3>-live-check-slash", state="open")
  print("matches", [p.number for p in found])
  '
  ```

- **Expected.** `head` is `feature/<O3>-live-check-slash`, and `matches` lists B1's number alone. (Expectation.)
- **Code that changes if it differs.** A different `head` string: `_pull` reads it as `head.ref` (`lib/forgejo/pulls.py`),
  so the change is there. A correct `head` with no match is a comparison defect in `pulls_for_branch`.

### L18. Relay refs under refs/vergil/pr-workflow/

- **Call site.** `lib/pr_workflow/github_transport.py`: `GitHubTransport.write` (a force push of a one-file commit to
  `refs/vergil/pr-workflow/<branch>`), `delete` (a push of `:ref`), `_remote_ref_exists` and `list_relay_branches`
  (`ls-remote` on the prefix). The prefix is also set in `lib/pr_workflow/reported.py` (`RELAY_PREFIX`) and
  `lib/in_flight.py` (`_RELAY_PREFIX`). `GitHubTransport.read` refuses on a forge origin before it fetches
  (`lib/trust.py:refuse_on_forge`), so this check does not test the read.
- **Assumes.** The forge accepts pushes, force pushes, fetches and deletes under `refs/vergil/pr-workflow/`.
- **Command.** In a scratch clone of the fixture repo whose origin is the trial forge, with two commits on a scratch
  branch (shas `<S1>` and `<S2>`):

  ```text
  vrg-git push origin <S1>:refs/vergil/pr-workflow/live-check/relay
  vrg-git ls-remote origin 'refs/vergil/pr-workflow/live-check/*'
  vrg-git fetch origin refs/vergil/pr-workflow/live-check/relay
  vrg-git rev-parse FETCH_HEAD
  git push --force origin <S2>:refs/vergil/pr-workflow/live-check/relay
  vrg-git push origin :refs/vergil/pr-workflow/live-check/relay
  ```

  `vrg-git` denies `--force` by design, so the force push is the one step run with plain `git` in the same scratch
  clone. Try `vrg-git push --force` first and record the guard's refusal; then run the plain `git` push and record the
  forge's answer. The run did this.

- **Expected.** Each push is accepted. `ls-remote` shows `<S1>`. `FETCH_HEAD` equals `<S1>`. The force push is accepted
  (by plain `git`, as above). The delete is accepted, and `ls-remote` is then empty. (Expectation.) If `vrg-git` refuses a
  push before it reaches the forge, record the guard's message: that is a result of the guard, not of the forge.
- **Code that changes if it differs.** A forge refusal of the namespace: the relay needs another prefix, so `_REF_PREFIX`
  in `lib/pr_workflow/github_transport.py` and its two copies (`lib/pr_workflow/reported.py`, `lib/in_flight.py`) change
  together. A refused force push only: `GitHubTransport.write` changes.

### L19. Draft refs under refs/vergil/ruling-draft/ and refs/vergil/scope-draft/

- **Call site.** `lib/rulings/draft_ref.py`: `_REF_NAMESPACE` (`vergil/ruling-draft`) and `_SCOPE_REF_NAMESPACE`
  (`vergil/scope-draft`). `require_remote_is` in the same module already accepts a forge push URL.
- **Assumes.** The forge accepts pushes and deletes under both namespaces.
- **Command.** As L18, with `<S1>:refs/vergil/ruling-draft/<N>/live-check` and `<S1>:refs/vergil/scope-draft/<N>`, then
  `vrg-git ls-remote origin 'refs/vergil/*'`, then the two deletes (`:refs/...`) to remove them.
- **Expected.** Each push and delete is accepted. (Expectation.)
- **Code that changes if it differs.** `_REF_NAMESPACE` or `_SCOPE_REF_NAMESPACE` in `lib/rulings/draft_ref.py`.

### L20. Release-lock and repo-owner refs

- **Call site.** `bin/vrg_git.py`: `_RELEASE_LOCK_PREFIX` (`refs/vergil/release-lock`) and `_REPO_OWNER_PREFIX`
  (`refs/vergil/repo-owner`). `vrg-git` refuses every push under either prefix by design, so this check cannot run
  through `vrg-git`. `lib/release_lock/refs.py` (`LOCK_REF`, `HISTORY_REF`, `ARMING_PREFIX`) writes through
  `lib/ref_store/transport.py`, whose `origin_url` is `lib/develop_clone.py:clone_url`, a `https://github.com/` URL (as
  read). So the tool's lock path does not reach the forge; this check tests the forge alone.
- **Assumes.** The forge accepts a push, a delete and a compare-and-swap push under the release-lock and repo-owner
  prefixes.
- **Command.** Run by the human in a scratch clone whose origin is the trial forge, with plain git, because the guard
  refuses these prefixes by design. The fixture names sit under the prefixes but are not the lock or ownership refs
  themselves:

  ```text
  git push origin <S1>:refs/vergil/release-lock-live-check
  git ls-remote origin 'refs/vergil/release-lock-live-check'
  git push origin :refs/vergil/release-lock-live-check
  git push origin <S1>:refs/vergil/repo-owner/live-check
  git push origin :refs/vergil/repo-owner/live-check
  ```

- **Expected.** Each push and delete is accepted by the forge. (Expectation.)
- **Code that changes if it differs.** A forge refusal means the lock and ownership refs cannot be carried on the forge.
  The fix changes `LOCK_REF` (and the prefix checks in `bin/vrg_git.py`), and the origin in
  `lib/ref_store/transport.py:origin_url`. Either is a design decision (section 3.6).

### L21. A repo the token cannot see answers 404

- **Call site.** `lib/cutover/replay.py:repo_visible` (a 404 on `GET /repos/{o}/{r}` means not visible) and `_exists`
  (a 404 on the issue, with the repo not visible, raises `RepoNotVisibleError`). `lib/cutover/verify.py:_Forge._read`,
  `hide_if_unseen` and `_walk_repo` use the same test.
- **Assumes.** Forgejo answers 404 for a repo the token cannot see, the same as for a repo that does not exist (T1 does
  not record it; audit C10).
- **No fixture (run of 2026-12-25).** There is no repo the token cannot see (3.1, X): every repo on the forge is public
  inside the sealed instance (`vergil-project/.github` `epics/2172-forgejo-migration/spec.md` section 7.4: every org and
  repo on the forge is public inside the sealed instance), so no repo is hidden from a signed-in token.
  The check is recorded as "no fixture", not as a pass. The steps below stay for a forge that does hide a repo.
- **Command.** The snippet below, with `<invisible owner>`, `<private repo>` and an issue number `<N>`. It only reads.

  ```text
  uv run python -I -c '
  import sys
  from vergil_tooling.lib.cutover.replay import _exists, repo_visible
  from vergil_tooling.lib.forgejo.client import forge_client
  from vergil_tooling.lib.issue_ref import IssueRef
  owner, repo, number = sys.argv[1], sys.argv[2], int(sys.argv[3])
  c = forge_client()
  print("repo visible", repo_visible(c, owner, repo, {}))
  print("issue exists", _exists(c, IssueRef(owner, repo, number), {}))
  ' <invisible owner> <private repo> <N>
  ```

  Also the probe on `GET /repos/<invisible owner>/<private repo>`.
- **Expected.** The probe reports `status 404`. The snippet prints `repo visible False`, then raises
  `RepoNotVisibleError`. (Expectation.)
- **Code that changes if it differs.** A 403 or 401 for an invisible repo: `repo_visible` raises on any status other than
  404 (loud), so `repo_visible` and the test in `_walk_repo` change to treat that status as not visible. A 404 with the
  repo reported visible: the repo read in `repo_visible` is the defect.

### L22. A visible repo with a missing issue number

- **Call site.** `lib/cutover/replay.py:_exists` (a 404 with the repo visible returns False) and `_require_issues`
  (raises `MissingRefsError`); `lib/cutover/verify.py:_Forge._read` (returns None, a missing-issue difference).
- **Assumes.** A 404 on a missing issue of a visible repo is the case that reads as "missing".
- **Command.** The probe on `GET /repos/vergil-project-trial/<fixture repo>/issues/999999`, and on
  `GET /repos/vergil-project-trial/<fixture repo>` (which should be 200). Then the snippet of L21 with
  `vergil-project-trial <fixture repo> 999999`.
- **Expected.** The issue probe reports `status 404`, the repo probe reports `status 200`, and the snippet prints
  `repo visible True` and `issue exists False`. (Expectation.)
- **Code that changes if it differs.** A status other than 404 for a missing issue: `_exists` raises on it (loud), so
  `_exists` changes to treat that status as missing. A visible repo read as not visible: `repo_visible` changes.

### L23. A migrated issue's comments count, and the comments read

- **Call site.** `lib/forgejo/issues.py:list_comments` (reads `comments` from the issue, then the unpaged comments
  route, and raises when the counts differ). For a PR (an issue row with a non-null `pull_request`) it also reads
  `GET /repos/{owner}/{repo}/pulls/{n}/reviews` (all pages, via `_counted_reviews`) and expects the comment rows to
  equal `comments` less the reviews whose state is neither `PENDING` nor `REQUEST_REVIEW`. Its callers are
  `_close_continuation` (`lib/cutover/replay.py`), the advisories fold (`lib/cutover/advisories.py`) and
  `_judge_issue` (`lib/cutover/verify.py`).
- **Assumes.** A migrated issue has a non-null `comments` field equal to the number of rows the comments route returns,
  and the route returns all of them (audit C3). A migrated PR's `comments` field also counts one row per published
  review, which the comments route does not list. The counting rule is Forgejo 17 source (codeberg.org/forgejo/forgejo,
  branch v17.0): `models/issues/comment.go` `UpdateIssueNumCommentsBuilder` counts the types in
  `ConversationCountedCommentType()` (`CommentTypeComment`, `CommentTypeReview`); `routers/api/v1/repo/issue_comment.go`
  `ListIssueComments` lists only `CommentTypeComment`; `models/issues/review.go` `SubmitReview` and `InsertReviews` create
  one review row per published review, and a pending review or review request creates none;
  `routers/api/v1/repo/pull_review.go` `ListPullReviews` lists every review, so the reviews read is filtered by state.
- **Command.** `vrg-forge-issue read vergil-project-trial/<fixture repo>#<F2>` (exit 0 expected; a count mismatch raises
  an error that names both counts and, for a PR, the reviews subtracted). Then the field, the rows and, for a PR, the
  reviews, with this snippet:

  ```text
  uv run python -I -c '
  from vergil_tooling.lib.forgejo.client import forge_client
  c = forge_client()
  repo = "vergil-project-trial/<fixture repo>"
  issue = c.request("GET", f"/repos/{repo}/issues/<F2>")
  rows = c.request("GET", f"/repos/{repo}/issues/<F2>/comments")
  print("comments field", issue.get("comments"), "comment rows", len(rows))
  if issue.get("pull_request") is not None:
      reviews = c.request("GET", f"/repos/{repo}/pulls/<F2>/reviews", paged=True)
      states = [r["state"] for r in reviews]
      print("reviews", len(reviews), "counted", sum(s not in ("PENDING", "REQUEST_REVIEW") for s in states))
  '
  ```

- **Expected.** `read` exits 0. For an issue, the `comments` field is present, and it equals the comment row count. For a
  PR, the `comments` field equals the comment row count plus the counted reviews, so the rows alone no longer equal the
  field when the PR has a published review; the field minus the counted reviews equals the rows. (Expectation.)
- **Code that changes if it differs.** A missing or null `comments` field: `list_comments` raises naming the ref (loud), so
  its completeness check needs another source and `list_comments` changes. A count mismatch on an issue: the comments route
  is paged or incomplete for this issue, and `list_comments` (which reads it unpaged) changes; #5917 (comment paging) is the
  related known gap. A count mismatch on a PR that the reviews subtraction does not explain: the reviews read or the
  Forgejo counting rule above differs, and `_counted_reviews` changes.

## 5. Results

Filled in from the run of 2026-12-25 on the re-migrated trial org (the T1 re-run, vergil-project/vergil-services#95,
results in its comments 8066821992 and 8068895911). Every check ran as the human identity (`vrg-whoami` reported
`human`); L20 used plain `git`, as section 4 says. Status is "not run" until a run records a
result (section 3.5). A row that differs needs its fix task approved before the cutover replay (section 3.6), except
L1 and L2, which the owner accepted as settled with no fix task (notes below). The
tooling version is given only where the run records it: 2.1.389 for the first L11 run, and 2.1.390 for its re-run and
for the two fixes.

| Check | Date run | Result | Matches expected | Change needed | Status |
|---|---|---|---|---|---|
| L1 dependencies paging | 2026-12-25 | `limit=1` page 1 gave 1 row (#136), page 2 gave the other (#138); no `X-Total-Count`; `dep list` showed both | no (no header) | none; the client reads by page and stops on an empty page | differs, no fix |
| L2 blocks paging | 2026-12-25 | `limit=1` page 1 gave 2 rows (`limit` ignored), page 2 gave 0; no `X-Total-Count` | no (`limit` ignored) | none; the read ends on the empty page and keeps both rows | differs, no fix |
| L3 pulls paging | 2026-12-25 | `X-Total-Count` 1; open rows 1; open into develop 1 (#139) | yes | none | pass |
| L4 server cap, MAX_RESPONSE_ITEMS | 2026-12-25 | `limit=1000` gave 50 rows of `X-Total-Count` 5987; `limit=10` gave 10; `list_issues` read 5987 rows; `MAX_RESPONSE_ITEMS` not confirmed (the app.ini read failed, see notes) | yes (observed cap 50, Forgejo's default) | none for the read; confirm the setting in `app.ini` | open: setting not confirmed, observed cap 50 |
| L5 add_dependency, open and open | 2026-12-25 | exit 0; `depends on:` lists #136 | yes | none | pass |
| L6 add_dependency, closed dependent | 2026-12-25 | exit 0; the link is listed on #138 | yes | none | pass |
| L7 add_dependency, closed blocker | 2026-12-25 | exit 0; #138 listed under `depends on:` of #135 | yes | none | pass |
| L8 add_dependency, migrated and migrated | 2026-12-25 | exit 0; #129 listed under `depends on:` of #106 | yes | none | pass |
| L9 remove_dependency returns 201 | 2026-12-25 | `dep remove` exit 0 and link gone; probe DELETE status 201 | yes | none | pass |
| L10 add_labels by name | 2026-12-25 | `ensure-label` created `live-check`; `label add` exit 0; labels include `live-check` | yes | none | pass |
| L11 add_labels, unknown label | 2026-12-25 | 2.1.389: exit 0, label not added. 2.1.390 re-run: exit 1, 422 "the repo has no label named" the name, none added | no on 2.1.389; yes on 2.1.390 | #6021 (v2.1.390) | differed, fixed |
| L12 close with open blocker, native | 2026-12-25 | first close exit 1 "is blocked by open issues" naming #135; probe PATCH status 412, `message` "cannot close this issue because it still has open dependencies"; second close exit 0 | yes | none | pass |
| L13 close with open blocker, migrated | 2026-12-25 | on #106: close exit 1 naming #140; probe status 412 with the same `message`; close exit 0 once the link was removed; reopen exit 0 | yes | none | pass |
| L14 archive for a slash ref | 2026-12-25 | ref `feature/137-live-check-slash`: 334651 bytes, gzip True, 2.01 s | yes | none | pass |
| L15 archive time against 30 s | 2026-12-25 | `vergil-tooling` develop: 6260591 bytes, gzip True, 2.03 s | yes | none | pass |
| L16 migrated open PR head.ref | 2026-12-25 | read only on `vergil-project-trial/vergil-containers#1149` (trial org); `head` is the branch name, `automation/upstream-refresh/51539308295` (per the results issue; no log) | yes | none | pass (no P1 in the fixture repo) |
| L17 slash-branch PR head.ref | 2026-12-25 | `head` feature/137-live-check-slash, base develop, state open, `same_repo` True; `pulls_for_branch` matched #139 alone | yes | none | pass |
| L18 relay refs, refs/vergil/pr-workflow/ | 2026-12-25 | push accepted; `ls-remote` showed S1; `FETCH_HEAD` equal to S1; `vrg-git push --force` denied by the guard; plain `git` force push accepted; delete accepted; `ls-remote` empty | yes (force push by plain git) | none | pass |
| L19 draft refs, ruling and scope | 2026-12-25 | both pushes and both deletes accepted; `ls-remote` showed both refs, then none | yes | none | pass |
| L20 release-lock and repo-owner refs | 2026-12-25 | plain `git`: release-lock push, compare-and-swap push (`--force-with-lease`) and delete accepted; repo-owner push and delete accepted; `ls-remote` empty after | yes | none | pass |
| L21 invisible repo answers 404 | 2026-12-25 | not exercised: no repo the token cannot see (3.1, X) | n/a | none | no fixture |
| L22 visible repo, missing issue | 2026-12-25 | issue probe status 404 (`IsErrIssueNotExist`); repo probe status 200; `repo visible` True; `issue exists` False | yes | none | pass |
| L23 migrated comments count | 2026-12-25 | on #106 (an issue): read exit 0; `comments` 0 and 0 comment rows. On a PR with a review: differed before #6020 | yes (issue); PR with a review: no, before the fix | #6020 (v2.1.390) for the PR with a review | pass (issue); PR with a review: differed, fixed |

### Notes on the results

- Evidence: the raw logs are kept outside the repo, under the cutover build directory of the human's checkout, with
  these names. `run-2026-12-25.log` holds L1 to L7, L9 to L12 (the first L11 run, on 2.1.389), L14, L15, L17 to L20
  and L22. `run-2026-12-25-fixtures.log` holds L8, L13 and L23 on #106, with the cleanup. `run-2026-12-25-l11.log`
  holds the L11 re-run on 2.1.390. `l4-app-ini.log` holds the app.ini check. L16 and the PR-with-review half of L23
  have no log here; their results are the results issue's.
- L4: `MAX_RESPONSE_ITEMS` is not confirmed. The `app.ini` check (`l4-app-ini.log`) gave the path of the file wrongly, so
  its output proves nothing about the setting, and it is not evidence that the setting is at its default. The
  evidence is the observed cap of 50 rows, which is Forgejo's default, read from the rows the probe returns. The row
  stays open until the human reads `MAX_RESPONSE_ITEMS` in the trial forge's `app.ini` on the forge host, at the
  correct path.
- L1 and L2 differ from their expectations and stay "differs, no fix". The owner accepted both as settled, so no fix
  task is filed for either (section 3.6).
- Noted, not a check: removing a dependency that is not there answers HTTP 500, not 404, and `vrg-forge-issue` reports
  it as an error (exit 1). It came up when a cleanup removed a link already removed by L13.
- The run's fixtures: F1 `vergil-services#129` and F2 `vergil-services#106` (chosen by number, 3.1), O1 to O3 and C1 as
  created by the run (numbers in the logs), and B1 as a PR from `feature/<O3>-live-check-slash`.
- L20 also ran a compare-and-swap push with `--force-with-lease`, which section 4 does not list. It passed.

### Order of runs

1. Fixtures (3.1) are set up first, and the human confirms they are present and of the kind 3.1 names.
2. Links first: L5 (O1 depends on O2), then L6 (C1 depends on O2), L7 (O1 depends on C1), L8 (F2 depends on F1).
3. Reads over those links: L1, L2, L3, L4.
4. L9, which removes O1's link to O2.
5. L12 (O3 depends on O1; the close is refused, then allowed once the link is removed).
6. L13 (F2 depends on O1; the close is refused, then allowed once the link is removed; F2 is reopened afterwards).
7. Labels: L10, then L11 (both on O1).
8. Reads that need no links: L14, L15, L16, L17, L21, L22.
9. Refs: L18, then L19, then L20 (human-run). Each run deletes its own fixture refs at the end.
10. L23 last, on F2 after its reopen.
11. A check that cannot run because its fixture is missing (L16 with no P1, for example) is recorded "not run", with the reason.
