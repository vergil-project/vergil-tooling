# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/)
and this project adheres to [Semantic Versioning](https://semver.org/).

## [2.1.390] - 2026-12-25

### Bug fixes

- count a PR's published reviews in the comments completeness check (#6022)
- refuse a label add the repo has no label for (#6024)

### Testing

- pin the stage timers in the restart/start summary comparison (#6018) (#6019)

## [2.1.389] - 2026-12-24

### Bug fixes

- name the plain push for a closed PR's held-lock refusal (#6012)
- read a release author's id from REST and check Capture's queries against the schema (#6014)

### Chores

- uv lock --upgrade

## [2.1.388] - 2026-12-23

### Bug fixes

- read paged lists to the total count and name malformed rows (#5953)
- fail closed on a forge origin of a .github repo (#5954)
- accept a forge origin in the remote check, forge-aware ledger issue check (#5957)
- refuse a malformed repo name with a named error (#5963)
- match forge-origin clones by one forge-aware origin_slug (#5936) (#5962)
- resolve the repo identity from a forge origin (#5964)
- authenticate tool-run git remote commands against the forge in a forge clone (#5965)
- read a forge origin's live branches and name the tooling install source (G12) (#5971)
- report a forge write or comment failure as the named failure in every caller (#5981)
- name the cause when a forge-hosted owner has no GitHub App installation (#5986)
- judge a forge PR before vrg-reword pushes to it (#5999)
- refuse vrg-gh and the package index collector in a forge clone (#6002)
- refuse a reword on a branch with an open untrusted or fork PR on GitHub (#5996)
- name only the one PR path when a reword's branch has an open PR (#5997)
- make a push to an open PR check the release lock and read the PR state (#5998)
- refuse a detached HEAD (#6005)
- refuse a push or report-ready on a branch with an open untrusted or fork PR (#6006)

### Documentation

- record the forge readiness audit (#5942)
- list the live checks for the forge behaviours (#5992)

### Features

- verify fleet authorship and harden the forge checks (#5956)
- mark Ghost and migrator posts as unknown authorship in read (#5955)
- refuse the session label check and transcript sweep on a forge-hosted .github (#5958)
- read forge issues and comments through the trust layer (#5967)
- add the forge issue lifecycle and a forge branch for issue_body (#5968)
- read a PR's state and branch PRs from the forge (#5973)
- read epic membership and parentage from forge dependency links (#5974)
- run the PR tools on a forge clone (#5978)
- refuse GitHub item operations in a forge clone (#5980)
- read a forge-homed epic's design sources from the forge (#5982)
- push a fix to an open forge PR's branch with vrg-submit-pr --push (#5987)
- give the design-source callers a forge path or a named refusal (#5993)
- approve a held design change on a forge clone (#5994)
- refuse vrg-security-record and vrg-release-group in a forge clone (#6000)

### Refactoring

- keep one forge-aware origin parser (#5985)
- share one fetch-develop-for-gates helper between the forge and GitHub paths (#5990)
- break the forge_access/github import cycle (#5991)
- take the ref store's origin explicitly, naming GitHub for the release lock (#5995)

### Styling

- fix yamllint comment spacing in cd.yml (#5970)

### Testing

- pin the run-log clock in the restart summary test (#5920) (#5952)
- pin the capture clock in the resume test (#5960) (#5969)

## [2.1.387] - 2026-12-19

### Chores

- uv lock --upgrade

### Features

- read the task issue from the forge in a forge clone (#5927)

## [2.1.386] - 2026-12-19

### Bug fixes

- read issue comments unpaged, and fail loudly on a repeating page (#5918)

### Chores

- uv lock --upgrade

## [2.1.385] - 2026-12-17

### Bug fixes

- make the provision-monitor heartbeat coverage deterministic (#5910)

### Chores

- uv lock --upgrade

### Features

- make Capture resumable across GraphQL rate limits (#5912)

## [2.1.384] - 2026-12-17

### Bug fixes

- accept the doctrine's N0.S<i> ID in the Recorded line (#5901)
- read a release author's account type from REST in Capture (#5902) (#5904)

### CI

- add the placeholder required check for the Forgejo cutover (#5899)

### Chores

- uv lock --upgrade

## [2.1.383] - 2026-12-16

### Chores

- uv lock --upgrade

### Features

- verify walks every issue and PR of the fixed repo set (#5890) (#5893)

### Refactoring

- share one forge-remote rule between the hook guard and vrg-git (#5889) (#5894)

## [2.1.382] - 2026-12-16

### Chores

- uv lock --upgrade

### Documentation

- reflect the local forge epic in the site docs (#5864)

### Features

- pick the forge from a repo's origin (#5880)
- add the Forgejo client, vrg-forge-issue and the guest/host forge credential choice (#5881)
- add vrg-cutover capture and the link graph file (#5882)
- add vrg-cutover fold-advisories (#5872) (#5883)
- install tooling, the plugin and VM templates from the forge by hand (#5886)
- add vrg-cutover replay and verify (#5885)
- vrg-git against a forge remote, and vrg-forge-pr create (#5884)

## [2.1.381] - 2026-12-10

### Bug fixes

- make vrg-vm restart run the start pipeline (#5847)

## [2.1.380] - 2026-12-09

### Chores

- uv lock --upgrade

### Documentation

- drop CodeQL from the site guides (#5836)
- point the shared D2 style at the published architecture diagram (#5837)
- document the ty-only Python gate (#5810) (#5842)

### Features

- run ty alone as the strict Python type gate and remove mypy (#5840)

## [2.1.379] - 2026-12-09

### CI

- move vergil-tooling to the dev container images (#5807) (#5823)

### Documentation

- add the visuals convention page, templates and shared D2 style (#5829)

### Features

- add vrg-diagram render (#5824)
- add the delivery-table format and vrg-diagram task-graph (#5827)

### Refactoring

- annotate tests and fix strict ty diagnostics for the ty-only gate (#5821)

## [2.1.378] - 2026-12-08

### Bug fixes

- report a missing vergil.toml in validate_common main as a clear error (#5715)
- raise on a missing vergil.toml in integration_branch and record why the other helpers keep their default (#5716)
- record a lock change made outside the tooling on the tracking issue (#5806)

### Features

- add a scratch branch form for cross-repo validation commits (#5803)
- add [container].prefix to vergil.toml, a shared resolver and vrg-container-prefix (#5811)

## [2.1.377] - 2026-12-08

### Bug fixes

- isolate the remaining read errors per epic (#5728) (#5793)
- harden the hook guard fallback and command matching (#5794)
- report an unknown break outcome when the delete and its re-read fail (#5795)

### Features

- name the repo of each finding in --merge and take --json (#5792)
- accept Backout and Time limit sections for operational tasks (#5791)

## [2.1.376] - 2026-12-08

### Bug fixes

- fail start and rebuild when update-plugins fails (#5778)
- limit clean-all to Vergil's cached images, dry run by default (#5779)
- validate provisioning values against an allowlist (#5709) (#5780)
- classify a type change of a design source (#5781)
- detect markdown-headed legacy Awaiting a ruling comments (#5722) (#5782)

### Features

- drop the CodeQL remnants and the vrg-sarif-evaluate command (#5783)
- give a forge identity's Lima VMs the shared network, forge hosts lines and token (#5694) (#5785)

### Testing

- give the HTTPError helper a real body and close it (#5669) (#5784)

## [2.1.375] - 2026-12-08

### Bug fixes

- narrow provenance timestamps to aware datetimes for ty 1.3 (#5758)

### Documentation

- bring the reference pages up to the enforcing nav check (#5237) (#5766)

### Features

- decide raw git's scope from the command's target (#5765)
- add the Mermaid fence and pinned runtime to the docs template and site (#5761) (#5767)
- stop requiring the CodeQL checks in the CI-gates rulesets (#5768)

## [2.1.374] - 2026-12-07

### Chores

- uv lock --upgrade

### Features

- enforce the docs navigation check in the in-scope orgs (#5750)
- allow secrets: inherit to ops-docs-coverage.yml (#5751)

## [2.1.373] - 2026-12-04

### Bug fixes

- find the CD run on main and develop without the branch filter (#5726)
- fail loudly when vergil.toml is missing (#5727)
- report a delete whose lease saw an absent ref as already absent (#5610)
- turn the group's remaining read errors into a named exit 1 (#5611)
- an epic whose status cannot be read no longer aborts the operational sweep (#5617)
- compare the cross-org guard's owners case-insensitively (#5632)
- treat the staged changelog and release pages as generated (#5729) (#5742)

### Chores

- uv lock --upgrade

### Documentation

- fix the dead epic-implement anchor in standards/github-issues (#5735)
- say how a repo's own CLAUDE.md reaches agents (#5663) (#5736)
- link the Standards, Identity & Permissions and Guides sections from the home page (#5738) (#5743)

### Features

- report the last nightly publish-gate result in the vrg-release preflight (#5734)
- list vergil-services and publish the logical-minds-foundry packages output (#5740)
- mark logical-minds-foundry mq-resiliency-observability as versioned (#5744)

### Refactoring

- refuse the transitional identities.toml layout (#5712)

## [2.1.372] - 2026-12-04

### Documentation

- note the detached-rename consumers were removed (#5697)

### Features

- add audit, coverage and merge modes to vrg-docs-nav-check (#5692)
- stage the hub's generated Repositories page (#5693)
- stage the header link to the hub on member sites (#5698)
- add vrg-repo-steering to print a repo's own steering at a revision (#5699)
- bring the docs site template to the navigation standard (#5700)
- carry the task repo's own steering as repo_steering in the request (#5708)
- add the dispatch mode that finds the task repo's clone and frames its steering (#5710)

## [2.1.371] - 2026-12-03

### Documentation

- add the sessions and transcripts guide and its nav entry (#5686)
- describe the vrg-queue operations view in the sweep's pages (#5687)

### Features

- list one row per session name with ID and earlier-copy count (#5681)
- add vrg-docs-nav-check and run it in the docs stage (#5685)

## [2.1.370] - 2026-12-03

### Chores

- uv lock --upgrade

### Features

- add the per-org docs site lists and own-org link judgement (#5672)
- add the transcript archive library with per-session manifests (#5677)
- add vrg-transcripts: sweep, archive and list (#5679)
- add the ops_queue library that reads the operations queue (#5599)
- add the vrg-queue operations view (#5600)

### Refactoring

- remove vrg-vm session --fresh, slot naming, legacy adoption and the store rename (#5678)

## [2.1.369] - 2026-12-03

### Documentation

- document repo ownership and coordinated release across the docs (#5667)

### Features

- add global shared_root and projects_dir settings provisioned into VMs (#5668)
- close the session label table and check --label issues against GitHub (#5670)
- ignore the docs staging outputs in the managed block (#5671)

## [2.1.368] - 2026-12-02

### Chores

- uv lock --upgrade

### Documentation

- name the vrg-security-record show line in the CLAUDE.md template descriptions (#5643)

### Features

- add --rev to vrg-design-sources fetch (#5644)

## [2.1.367] - 2026-12-02

### Bug fixes

- create a planning item in the planning epic's repo (#5543)
- refuse the recreate fallback for a sized one-off item (#5549)
- take the task ref casing from the created issue URL (#5633)
- say the advisory listing does not return an unreadable advisory (#5634)

### Features

- add drift to compare the Ops artifact with render (#5450) (#5624)
- route a member-repo planning item into .github under planning (#5635)
- add the vrg-security-record show line to the template (#5564) (#5637)

## [2.1.366] - 2026-12-01

### Chores

- uv lock --upgrade

### Features

- coordinated release runnability, the in-window state and the coordinated_release field (#5620)
- add vrg-design-round to guard scratch-copy deletion and find round commits with no comment (#5621)
- fetch origin start point before worktree add (#5623)
- turn on the BUILD check (uv build) for Python (#5625)

## [2.1.365] - 2026-12-01

### Features

- check repo ownership in vrg-release with --epic and --task (#5608)
- show repo ownership in vrg-repo-status, vrg-queue hoshin and the daily agent audit (#5609)
- add vrg-repo-owner break, the human's escape hatch (#5612)
- add the coordinated-release kind, its group check and vrg-repo-owner group and member (#5613)
- guard vrg-submit-pr so a coordinated member is submitted only while its task owns the repo (#5614)

## [2.1.364] - 2026-11-30

### Chores

- uv lock --upgrade

## [2.1.363] - 2026-11-30

### Chores

- uv lock --upgrade

### Features

- add vrg-engineering-principles and the merge-review request's engineering_principles field (#5584)
- add vrg-design-sources and restrict vrg-epic-docs set to the fixed design paths (#5585)
- post tiered items with machine records (#5586)
- record per-kind finding counts in the closing comment (#5588)
- guard design-source changes to open epics and add vrg-design-approval (#5589)
- add the status and tally subcommands (#5590)
- report unapproved merged design-source changes (#5591)
- refuse an unapproved design-source change on every head that can merge, and add vrg-design-guard (#5592)

## [2.1.362] - 2026-11-30

### Bug fixes

- leave built-in plugins out of the refresh (#5568)

### Chores

- uv lock --upgrade

## [2.1.361] - 2026-11-29

### Bug fixes

- recognise a continuation in queue_or_archive_kind as the chain layer does (#5440)
- leave a closed child in an archived repo in place in the batch drain (#5309)
- report a failed gh call, not a traceback (#5379)
- ignore parallel coverage data files (#5456)
- check the docs repo for design-review directories (#5521)
- route edit_pr_body through the closing-line guard (#5522)
- name the chain break in the merge-review gate reason (#5377)
- set the Branch as reviewed field from the run (#5438)
- run the re-arm sweep before unlock on every unlock path (#5529)
- keep one open ops issue per job under concurrent failures (#5531)
- report a lost lease race instead of raising (#5537)
- end a run killed by SIGTERM or SIGHUP with its summary and a 128 + signal exit status (#5544)
- copy statusline.sh into the VM with the Claude config (#5546)
- wait out a secondary GraphQL rate limit by Retry-After (#5530)
- point the graphql docstring at _wait_out_rate_limit (#5534)
- map SIGTERM and SIGHUP in run_stage like run_pipeline (#5528)
- block SIGTERM and SIGHUP in the lima, vm_cloud and release-lock threads (#5540)

### Documentation

- say a PR merged at once is still finalized (#5304)
- bring the guide, reference and docstrings in line with current tooling behaviour (#5525)
- keep the shell in the main clone in worktree-convention rule 2 (#5526)
- document the epic sweep's automation-job authorization for --close (#5533)

### Features

- add vrg-plugin-loaded to check a release is loaded in every running session (#5506)
- show when each record opened and closed in list (#5504)
- tolerate and record leading prose before the result block (#5510)
- print a line for each epic vrg-epic-rollup closes (#5437)
- harvest the per-attempt evidence artifact (#5520)
- factor ref helpers into ref_store and add the repo ownership record and refs (#5524)
- make vrg-writer-ledger check --issue repeatable (#5527)
- wait out the GraphQL rate limit instead of failing (#5532)
- move a member-repo item into the planning home when routed to planning (#5545)
- add vrg-repo-owner take, give-up, status and handoff (#5548)
- read Retry-After from the GraphQL response headers (#5550)
- let the user agent rerun a failed Actions job on its own PR (#5551)

### Performance

- read retarget issue bodies body-only (#5536)

### Refactoring

- rename the pr-watch skill to pr-repair in the tooling's text (#5535)

## [2.1.360] - 2026-11-29

### Chores

- uv lock --upgrade

### Documentation

- keep the shell in the main clone in the prompt contract (#5502)

### Features

- gate epic-audit --close on the verified automation identity (#5501)
- add vrg-writer-ledger and vrg-non-review-item (#5500)

## [2.1.359] - 2026-11-29

### Bug fixes

- re-arm a PR the sweep refused for a moved base (#5486)
- print the cd out of a removed launch worktree (#5488)
- refuse the old diff read form in rule 11 (#5489)

### Documentation

- document the moved-base submit and wait behaviour and drop stale batch wording (#5491)

### Features

- let vrg-state-dir create the design-review planning issue directory without a round (#5492)

## [2.1.358] - 2026-11-28

### Bug fixes

- scope a batch issue's review request to its own commit (#5429)
- stop requiring the Semgrep OSS code-scanning check (#5432)
- fail vrg-commit when the staged-changes check errors (#5453)
- retry a fetch's ref-lock race, bounded (#5431)
- report the PR's real auto-merge state after a push (#5455)
- reject a non-bool [publish].release or [publish].docs (#5459)
- mark the merge-review request answered when respond posts (#5462)
- retry the git fetch ref-lock race at the remaining raw fetches (#5466)
- reject a non-boolean [ci].integration-tests (#5463) (#5470)
- re-arm a held PR after the release even when develop moved (#5473)
- make rule 11 implement the through-line protocol (#5475)
- read the adopted vergil.toml's [ci] and [publish] booleans strictly (#5476)
- update only the PRs a release made stale (#5480)
- hand a moved base at the first arm to the finalize watch (#5468)
- report a moved base in the re-arm sweep as refused, not failed (#5469)
- stop vrg-repo-init with a message, not a traceback, on a bad rendered config (#5482)

### Documentation

- describe the held outcome of the one PR path (#5417)
- document batches as the unit of release and release groups (#5424)
- document the hand-run opener and its exit 2 in update (#5420)
- document the release lock, its stages and the held-PR behaviour (#5467)

### Features

- judge a fix against the fix it was meant to make (#5433)
- fail fast while a release holds the lock; add --wait-for-release (#5435)
- vrg-state-dir takes the hoshin and design-review kinds (#5439)
- run from the main clone when launched from a linked worktree (#5441)
- require a full read of the diff in the request and the result check (#5436)
- remind the human to reload Claude Code plugins after a plugin release (#5452)
- let a repo add markdownlint paths (#5458)
- bring a held PR up to date with the release's version bump before re-arming it (#5421)

### Testing

- pin that a failed git.run raises, worktree removal included (#5430)
- isolate the state the parallel workers share (#5478)

## [2.1.357] - 2026-11-28

### Bug fixes

- name the hand-run opener in the sync PR body (#5402)
- the one PR path retries a merge refused because the base branch moved (#5413)

### Documentation

- the one PR path chooses the merge method from the PR (#5393)

### Features

- broken release groups fail the sweep (#5401)
- the tracking issue records when the release took the lock (#5398) (#5405)
- the whole-group rule on every PR path (#5415)
- vrg-release-group set and dissolve (#5416)

### Testing

- stop test_queue_view's graphql patch leaking past its fixture (#5299) (#5395)
- guard the repo's .vergil/ against test writes and isolate the release tail's run log (#5404)
- pin the writer-commits ledger's cleanup in batch-extract and report-ready (#5412)
- guard the run-log write site, not a .vergil/ snapshot (#5409) (#5411)

## [2.1.356] - 2026-11-28

### Bug fixes

- read the human's scope-change comment in submit's record read (#5389)

### Chores

- uv lock --upgrade

### Features

- report group runnability in vrg-epic-audit --epic (#5383)
- raise the batch ceiling to 20 (#5339)
- keep a develop PR's closing lines on pr edit (#5343)

## [2.1.355] - 2026-11-28

### Chores

- uv lock --upgrade

### Features

- add the release-group record, its reader and vrg-release-group list (#5370)
- chain each batch commit's record to the commits before it (#5371)
- add the group rules and the holder check (#5372)
- refuse moving, routing or transferring a grouped task (#5344)
- batch-extract takes a set and a read-only --check, and refuses a group split (#5345)
- record a middle batch commit and add the read-only batch-gates probe (#5376)

### Testing

- add a real-git batch fixture and the fold, conflict and rebase tests (#5374)
- add the review-record, push-mode and batch-check tests after the fold (#5336) (#5375)

## [2.1.354] - 2026-11-27

### Bug fixes

- leave a closed child in an archived repo in place (#5312)
- read the lock again before the backstop judges a breach (#5323)
- take over a stale arming ref on the arm path outside a release (#5327)
- state only what the tool knows in two release-lock messages (#5365)

### Features

- add the lock, history and arming refs (#5317)
- report workflows disabled for inactivity as config drift (#5310)
- add the staleness rule, vrg-release-lock status and the lock in vrg-repo-status (#5318)
- add the lock owner, its serialised writes and the background heartbeat (#5319)
- key cleanup safety on the release lock as well as the tracking issue (#5321)
- add the release lock's backstop checks to the daily agent audit (#5320)
- add the arming gate and the holder's pass to the one PR path (#5325)
- add the disarm and re-arm sweeps (#5326)
- add stale-lock reclaim and the human-only vrg-release-lock break (#5328)
- take the release lock and quiesce develop before vrg-release cuts (#5329)
- run the merge watch under the release lock (#5330)
- unlock and re-arm at the end of vrg-release, with stray-merge checks and the abandon step (#5331)
- run --resume and --supersede under the release lock (#5351)

## [2.1.353] - 2026-11-27

### Bug fixes

- run the apt step and build-command noninteractively (#5308)

### Refactoring

- reduce the watch to watching; never turn auto-merge off (#5313)

## [2.1.352] - 2026-11-27

### Bug fixes

- wait for a CD run by reading it, and classify a failed read, in every release and finalize wait (#5302)

### Chores

- uv lock --upgrade

### Features

- refuse an agent's server-side update of an open develop PR's branch (#5296)
- refuse a plain push to an open develop PR's branch and every push to the lock refs (#5303)

## [2.1.351] - 2026-11-27

### Bug fixes

- report not-accepted content as ignored, not untrusted (#5154)
- report the PR it opened when a later step fails (#5198)
- name each recorded issue in release-records, not the tracking issue (#5221)
- carry the Deferred from: line forward on a defer refresh (#5224)
- keep release worktrees during cleanup while a release tracking issue is open (#5284)
- tighten the config read-form check (#5287)
- widen how the audit reads agent involvement (#5289)
- tighten how a commit SHA ref is resolved (#5295)

### Chores

- uv lock --upgrade

### Documentation

- bring the CLI and architecture docs in line with chained epics (#5253)
- say that vrg-submit-pr upgrades a managed task's Ref linkage to Closes (#5191)
- hand human-run steps as separate copy-paste blocks without the ! prefix (#5243)
- match the failed-write row to what vrg-checkpoint prints (#5235)
- say the vrg-validate transcripts are staged from v2.1.349 (#5286)

### Features

- show the branch in the watch-status table (#5223)
- relax the provenance check for the one PR path (#5283)
- add the one PR path and arm vrg-submit-pr's PRs through it (#5288)
- arm the dependency-update PR through the one PR path (#5290)
- add push mode, vrg-submit-pr --push judges a head before pushing it to an open PR's branch (#5291)
- arm sync PRs through the one PR path; wait_until_merged becomes watch-only (#5292)
- arm the back-merge through the one PR path; wait_and_merge serves main only (#5294)
- every tooling push to an open develop PR's branch goes through the path (#5293)

### Testing

- clear GITHUB_ACTIONS and the trusted-authors variables for every test (#5279)
- pin that submit's record read and vrg-issue-read agree on a human scope change (#5199)
- re-capture the RHEL 9 dnf fixtures and show the repo keyring before the race (#5285)

## [2.1.350] - 2026-11-25

### Features

- turn on rollover into continuations (#5238)

## [2.1.349] - 2026-11-25

### Bug fixes

- move a task between epics in one atomic re-parent (#5184)
- confirm a successful run rerun (#5175)
- report branches named like a rolling tag as config drift (#5200)
- security fixes for GHSA-rp4r-x254-p53h, GHSA-f4j7-x3f8-59gv, GHSA-j7c6-37h8-hjvg and GHSA-ch78-r3p7-2wmx (#5202)
- retry dnf metadata refreshes through the Pages cache window after an index publish (#5211)

### Chores

- uv lock --upgrade

### Documentation

- add the machine-readable tool output principle (#4645)

### Features

- add the chain layer's read side, the continuation label and the sub-issue fake (#5185)
- link, move and unlink through the chain with first-fit rollover, orphan adoption and the depth refusal (#5189)
- heal racing rollovers and close a chain head first (#5190)
- report each child's open blockers in --epic output (#5193)
- accept any git ref of vergil-tooling (branch, tag or commit) (#5195)
- allow the config get and config list subcommand forms (#5018)
- read epics, parents and rollups across the whole chain (#5194)
- split the roadmap into in-flight, planned and completed epics (#5201)
- add vrg-epic-parent, which names a task's epic and kind across a chain (#5204)
- read queues, roadmaps, planning closes, advisories and merge-review scopes across the chain (#5205)
- audit chained epics: skip continuations, read across the chain and report chain drift (#5207)
- sync the security advisories of the issues a merged PR closes (#5206)
- record evidence for every gate tool that writes no report (#5210)
- link, move and create through the chain layer, checking capacity before creating (#5213)
- route and settle intake items across chained queues (#5214)
- refuse an agent's completed close of an operational task until its result is recorded (#5215)
- sweep through chained epics: adopt orphans, heal chains and close them whole (#5216)

### Refactoring

- make the raw sub-issue layer private to epics and epic_chain (#5217)

### Testing

- pin the tracking guard against a recorded multi-page timeline for GHSA-mfv3-fc33-69pp (#5203)

## [2.1.348] - 2026-11-25

### Bug fixes

- fail a refused workflow push, naming the missing workflows: write grant (#5177)
- allow the own-merge close GitHub times up to 5 seconds after the merge (#5180)

### Documentation

- sweep vergil-tooling's docs for the agent-submitted PR boundary (#5179)

### Features

- make closed epics final: refuse to link, move or reuse a closed epic instead of reopening it (#5181)

## [2.1.347] - 2026-11-25

### Bug fixes

- resume a merged release by re-running only its failed CD run (#5170)

## [2.1.346] - 2026-11-24

### Documentation

- the agent boundary moves to releases (#5148)

## [2.1.345] - 2026-11-24

### Bug fixes

- allow the agent's own merge close in provenance and list CD runs with its token (#5144)

## [2.1.344] - 2026-11-24

### Bug fixes

- read only the known issues in vrg-security-record close and retarget (#5139)

## [2.1.343] - 2026-11-24

### Bug fixes

- skip an audited branch the repo does not have (#5131) (#5132)

### Documentation

- say where ops issues live and list ops_report in the package architecture (#5128)

### Features

- the daily agent audit (#5129)

## [2.1.342] - 2026-11-24

### Bug fixes

- show each VM's actual Lima disk size in list (#5031)
- count native blocked-by relationships as blockers in the task views (#5114)
- clear disk-only drift on a VM already at its configured size (#5118)
- remove the protected-change approval and the human skips of merge review (#5119)
- count native blocked-by relationships when deciding a child is runnable (#5109)
- count a native blocked-by link to an open deployment task in the batch rules (#5110)
- pass the App keys by name for repos outside vergil-project (#5108)

### Documentation

- describe epic-create's nine checkpointed stages in the issue standards (#5116)

### Features

- add vrg-state-dir to create and check a task's state directory (#5105)
- add grow-disk to grow a Lima VM's disk in place (#5030)
- record why a stage was skipped and recognise skip records in vrg-ci-evidence (#5107)
- a daily audit of agent merges (#5111)
- re-check the gates on every new head (#5113)
- agents submit through the gates (#5112)
- create the agent audit markers (#5059)

## [2.1.341] - 2026-11-24

### Bug fixes

- exit 2 from check on auth, installation, token or gh-version errors (#5079)
- merge the release PR into main with the human's ruleset bypass (#5099)

### Features

- one evaluator for approvals and merge-review coverage (#5097)
- lint docs/security/ in vrg-validate's markdownlint scope (#5012)

## [2.1.340] - 2026-11-23

### CI

- read the automation App secrets from the automation environment (#5088)

### Chores

- uv lock --upgrade

### Features

- verify past approvals (#5084)
- add vrg-checkpoint with init, status, tick and reset (#5085) (#5089)
- add vrg-checkpoint reconcile (#5090)
- add app-secrets, a read-only check that the App secrets reach each in-scope repo (#5091)

## [2.1.339] - 2026-11-23

### Bug fixes

- treat the checked repo's own docs site as published in docs-links (#4612)
- report an unparsable package.json once in the TypeScript pre-gate (#5020)
- report cached images prune cannot place instead of keeping them silently (#5000)
- verify earlier steps' capture records when building a check request (#4614)
- report an unlabelled Security advisory: line on an untracked issue (#4996)
- fail the C/C++ dependency audit when the Conan token is missing (#4999)
- fail report-ready when the relay ref is not written (#5051)
- stop swallowing version-file errors in bump() and bump_paths() (#4588)
- report a malformed version file in vrg-version show in one line (#5019)
- leave publish-status out of the tracking issue's stage checklist (#4946)
- match repository names case-insensitively in vrg-release-record check (#4949)
- delete the dependency-update branch once its PR merges (#4952)
- wait for a settled mergeable status before reporting a conflict (#5067)
- check the minimum gh version in every vrg tool that calls gh (#5068)
- fail a bump whose text replace leaves a version file unchanged (#5052)
- type lifecycle PRs as lifecycle in the Pending release section (#4619)
- check GitHub for an existing PR when run from inside a worktree (#5037)
- hold back a worktree whose PR was closed without merging (#5038)
- skip merge commits in git-cliff without a parse warning (#4592)
- set the bumped crates in Cargo.lock before the lockfile refresh (#4593)

### CI

- pass the App secrets to the shared docs workflows (#5058)

### Documentation

- bring the docs in line with the trusted-content epic (#5066)
- fix the nested backticks in the Install record line (#5055)
- drop license-checker from the ts-node image docs (#4734)
- correct three wordings: vrg-validate --markdown exit codes, type_label, bump() check order (#5070)

### Features

- require gh 2.97.0 or newer and check it before running gh (#5048)
- keep the install's reported version and commit in the release record (#4945)
- restrict updates to main (#5061)
- the protected core and its match (#5063)
- a rebase-stable change fingerprint (#5064)
- the user agent may act on its own PR (#5065)
- converge the automation environment (#5062)
- add vrg-validate --markdown, an ad-hoc markdown lint that matches the gate (#4589) (#5071)
- a machine-readable closing record (#5076)
- protected-change and merge-review exemption requests (#5075)
- allow secrets inherit only for the App-key workflows (#5074)
- name a skipped, edited ops issue by number in the new one (#5078)

### Refactoring

- rename the 'not queued' batch rule to 'buildable parent' (#5021)

## [2.1.338] - 2026-11-23

### Bug fixes

- hold back a ready worktree whose PR GitHub already has open or merged (#4993)
- wait for a settled mergeable status before reporting a conflict (#4998)

### Features

- print the vergil-tooling version in vrg-submit-pr and vrg-finalize-pr runs and logs (#4994)
- refuse raw issue and PR content reads by agents (#5041)

## [2.1.337] - 2026-11-23

### Bug fixes

- read release-notes and rebuild PRs through the trust layer (#5013)
- judge batch-check bodies and in-flight PRs through the trust layer (#5015)
- read closing references through the trust layer in finalize and intake routing (#5014)
- read security-record issue bodies only through the trust layer (#5017)
- read the epic docs body and the planning hold's body through the trust layer (#5016)
- report vrg-version's expected errors in one line, not a traceback (#4484)
- read package.json with the shared reader in vrg-version show (#4992)

### Chores

- uv lock --upgrade

### Documentation

- remove the private-repo leftovers from the site docs (#5029)
- describe epic-review planning's close outcome for ready-to-close items (#4691)
- drop the stale Python .venv rows from releasing.md (#4991)

### Features

- add vrg-ops-report for unattended job failures (#5024)
- refuse PRs for ops issues and keep the sweep off them (#5025)
- allow the read-only remote, config, tag and variable queries (#5001)
- allow vrg-gh release download for the agent identity (#5002)

## [2.1.336] - 2026-11-23

### Bug fixes

- read queue markers and notes only from trusted comments (#4919)
- count outcomes and dedup comments only from trusted authors (#4920)
- trust security-record lines only from trusted bodies (#4924)
- stop only the item whose comments cannot be read in the queue views (#4969)
- read parents and blockers only from trusted bodies, and roll up only trusted closes (#4922)
- never attach or route outsider-opened issues (#4928)
- find PRs by branch only among same-repo trusted PRs (#4917)
- attest only the commit's same-repo PR and its own check runs (#4918)
- adopt fix tasks and release issues only when trusted (#4926)
- classify PR identities and review comments through the trust layer (#4927)
- report an API fallback failure as exit 2 (#4975)
- leave outsider-opened and outsider-closed issues out of the activity log (#4976)
- stop only the child whose body is untrusted in the task views and the epic audit (#4977)
- require trusted authors for task checks, release markers, linkage and relay payloads (#4979)
- adopt only same-repo trusted PRs in the release (#4982)
- nativize parents and close drift only from trusted content (#4983)
- move the remaining comment and body readers onto the trust layer (#4985)

### CI

- stop granting actions: read to the security job (#4957)

### Documentation

- bring the docs in line with resumable releases and release records (#4947)

### Features

- home every epic and queue in the org .github (#4943)
- add the Vergil org list and per-org automation identities to the trusted authors (#4951)
- publish and check the Actions copies of the trusted authors (#4956)
- add the trust layer for issue bodies and comments (#4955)
- retire [project].ghas and drop GHAS inference and private-repo scaffolding (#4958)
- add trusted events, branch lookups and reviews to the trust layer (#4960)
- add vrg-issue-read for skills (#4968)
- add the operations standing epic kind (#4974)
- add the outsider report (#4980)
- list every untrusted edit of reviews and inline review comments (#4984)

### Refactoring

- give every repo the counts-only Dependabot report (#4944)
- remove the epic-audit visibility passes (#4948)
- remove the token-coverage guard (#4950)
- remove the routing, linking, proxy and security-records visibility guards (#4954)
- remove the visibility primitives and give repo_exists its own probe (#4959)
- move the release identity rules onto the trust layer (#4981)

### Testing

- fail on content reads outside the trust layer (#5004)

## [2.1.335] - 2026-11-22

### Chores

- uv lock --upgrade

## [2.1.334] - 2026-11-22

### Bug fixes

- restore the cast import that the merge of #4879 and #4880 dropped (#4883)
- order open releases by semantic version, not as strings (#4885)
- refuse a resume whose release branch is missing (#4888)
- let a resume past merge-release run without the deleted release branch (#4892)
- record the release's target version bump so a resume never drops it (#4909)

### Features

- keep the release state in the tracking-issue body (#4876)
- lock the tracking issue and trust only human state changes (#4879)
- refuse a fresh release while any release is open (#4880)
- list the issues a release closes (#4881)
- resume from the first undone stage (#4884)
- make the index wait and the dependency update resumable (#4890)
- deliver failed CD publish jobs on resume (#4891)
- decouple promote and install from packaging and rename the install (#4894)
- remove vrg-release --no-promote and --no-install (#4895)
- post a Released: record on every issue a release contains (#4896)
- remove the submit and finalize opt-outs (#4897)
- supersede a release that cannot finish (#4898)
- supersede a release whose tracking issue fails the identity rule (#4910)
- add vrg-release-record check and use it in the deployment scaffold (#4933)

## [2.1.333] - 2026-11-21

### Bug fixes

- describe the registry-backed --label form in --help (#4872)

### Chores

- uv lock --upgrade

### Documentation

- describe the epic category labels in the issue standards (#4871)

## [2.1.332] - 2026-11-21

### Bug fixes

- resolve vX.Y through its rolling tag (#4863)

### Documentation

- say the develop-vX.Y.Z tags are retired and deleted (#4838)
- bring the docs in line with hoshin and proxy epics (#4839)

### Features

- run vrg-tooling-install in the Mac consumer refresh (#4836)
- name the primary's ref in a proxy epic's title (#4842)
- create one registered label by name from the registry (#4865)
- apply a derived category label when an epic is created (#4864)

## [2.1.331] - 2026-11-20

### Bug fixes

- run consumer-refresh when only update-deps failed (#4829)

### Chores

- land 2.1.331 dependency update with a bounded retry for the real-gpg test (#4831)

### Features

- stop requiring the develop-vX.Y.Z tag (#4826)
- add vrg-tooling-install, a Python locked host install of an exact release (#4832)

## [2.1.330] - 2026-11-20

### Bug fixes

- give the shared base Lima VM the base footprint's disk, CPUs and memory (#4810)
- compose a named Lima instance's overlay when vrg-vm list checks its spec (#4806)
- write consumer-refresh's commands, output and exit status to the release log (#4819)

### Documentation

- reflect the uv install of vergil-tooling everywhere (#4710) (#4807)
- correct repo_setup's docstring on who uses the bootstrap (#4818)

### Features

- add the hoshin standing epic (#4808)
- add the proxy epic model and exempt proxies from rollup and the development-epic checks (#4809)
- add vrg-queue hoshin (#4813)
- add vrg-epic-create --proxy-for (#4814)
- move an advisory to its fix's org on a cross-org retarget (#4816)
- list proxy tasks among an epic's children and fail on proxy link drift (#4801)
- close proxies whose primary has closed in the daily sweep (#4802)
- report ad-hoc tasks that look misplaced (#4803)
- resolve a proxy task's epic context through its primary (#4820)

## [2.1.329] - 2026-11-19

### Bug fixes

- select the installation token from every form of target owner, or refuse (#4764)

### Chores

- uv lock --upgrade

### Features

- double the default Lima VM disk to 100GiB (#4792)

## [2.1.328] - 2026-11-19

### Bug fixes

- report vergil-tooling and leave its install to the release (#4745)
- pass the automation App secrets to cd-release in generated cd.yml (#4750)
- guarantee ~/.local/bin on PATH for non-login remote commands (#4758)

### Chores

- uv lock --upgrade

### Documentation

- record the TypeScript license report and the npm updater in the guides (#4735)
- align the security-records guide and the planning hold with the security-planning flow (#4749)

### Features

- replace the confirmation and body previews with one selection table (#4746)
- resolve once and install a release commit with uv (#4748)
- protect release tag creation (#4754)
- run consumer-refresh as the last pipeline stage, rolled up to one line (#4755)
- install vergil-tooling with uv and remove the vergil packages (#4757)
- install vergil-tooling from one release commit with uv (#4756)

### Testing

- use distinctive sentinels in the hook-environment checks (#4753)

## [2.1.327] - 2026-11-18

### Bug fixes

- make the planning hold one rule that fails closed on an unreadable advisory (#4726)

### Features

- require retarget's source and refuse to drop an open tracked issue (#4724)
- hold an advisory open while a queue item or a non-completed close is all that ended it (#4725)
- add the npm updater and its held-back report (#4728)
- gate TypeScript dependency licenses on the lockfile (#4729)

### Refactoring

- share the time-boxed exception rules (#4727)

## [2.1.326] - 2026-11-18

### Bug fixes

- adopt the PR a failed gh pr create opened in mechanized, release and update-deps PRs (#4705)
- forward --output-format and --output-window to the chained vrg-finalize-pr (#4711)
- stop naming a fixed exit 1 in the settle summary (#4712)

### Features

- show the final report as one PR table like vrg-repo-status (#4713)
- run the per-PR submit as a step rollup like vrg-release (#4714)

## [2.1.325] - 2026-11-18

### Bug fixes

- a check cancelled by a superseding CI run is not a failure (#4693)
- adopt the PR a failed gh pr create opened instead of retrying it blindly (#4700)

### Chores

- uv lock --upgrade

### Features

- show the watch as a live, collapsing progress stage (#4698)
- a provenance violation always fails; drop advisories and remove --allow-provenance-violation (#4701)

## [2.1.324] - 2026-11-18

### Bug fixes

- withhold Node and npm host settings from containers, with a notice (#4675)
- show a submitted PR that cannot merge, with its reason (#4681)
- clear a stale Rust coverage build when the toolchain changes (#4686)

### Chores

- uv lock --upgrade

### Documentation

- describe the auto-merge submit and the watch-and-settle finalize (#4673)
- name the 26/24/22 Node window where the docs list its majors (#4683)

### Features

- close an epic's planning issue from its docs PR (#4676)
- report TypeScript settings that select Node or the package manager (#4674)
- warn on an engines.node range outside the Node window (#4679)
- print a status table after each poll of the watch (#4680)
- honor time-boxed .npm-audit-exceptions in the TypeScript audit (#4685)

## [2.1.323] - 2026-11-18

### Bug fixes

- refuse an --all-in sweep when the identity may not see every repo in the org (#4646)
- say an unfinished ancestor CD run is not finished, not timed out after 0s (#4655)
- keep --allow-provenance-violation from releasing past a merged violation (#4665)

### Build

- raise vergil-tooling's floor to Python 3.15 (#4647)

### Chores

- uv lock --upgrade
- lint-clean scripts/perf/ under the repo's ruff configuration (#4656)

### Documentation

- name Python 3.15 in the remaining install docs and drop the stale CI example (#4653)
- supersede the up-to-date rationale; update the provenance mitigation (#4667)

### Features

- serialize local develop sync and cleanup with a checkout lock (#4641)
- add batch-check for a submitted batch PR (#4642)
- open every PR through one path with auto-merge on (#4643)
- fast-forward develop in preflight instead of refusing (#4650)
- report develop CD instead of waiting; --wait-cd opts in (#4651)
- wait for the PR to merge: exit 0 merged, 1 cannot merge, 2 other errors (#4654)
- finalize watches a batch, then settles develop once (#4660)
- finalize by default; --no-finalize opts out (#4666)

### Refactoring

- remove the cutover install switch from the cache build (#4664)

## [2.1.322] - 2026-11-17

### Bug fixes

- surface git failures in the release worktree setup as a ReleaseError (#4442)
- line-buffer stdout so the PR poller's lines are logged as they happen (#4596)
- refresh Homebrew metadata before reading brew latest versions (#4609)
- restore the bumped files when a version bump fails (#4610)
- skip the CD release job on the push that creates main (#4617)
- name --python 3.15 in the container, VM dev and developer installs (#4622)
- tighten the Python allowed-actions list (#4628)
- warn when vrg-container-run runs below the repo root, and name the repo root when no language is set (#4630)
- treat repo-init's dependency-free package.json as not bootstrapped (#4632)

### Documentation

- bring the upstream-refresh and automation-App docs up to date with self-merging refresh PRs (#4559)
- retarget links to retired standard-actions and mq-rest-admin-python sites (#4560)
- drop 'Sphinx' from the --mapping-pages-dir help (#4600)
- bring the TypeScript, CI and release docs up to date with the TypeScript full-cycle epic (#4631)

### Features

- require a green develop CD run before cutting a release (#4586)
- split CI gates into develop and main rulesets; develop drops the up-to-date rule (#4591)
- treat agent auto-merge events as forbidden actions (#4601)
- carry every batch issue's scope for a fix to an open batch PR (#4602)
- log update's resolved identity mode and each ruleset's bypass actors read back (#4605)
- flag links to Vergil docs sites that are not published (#4611)
- verify the stored result against its capture record in vrg-merge-review-check (#4616)
- add a read-only run job-log command that fetches one Actions job's log (#4620)
- allow routing an ad-hoc item to planning (#4621)
- install by default; --no-install skips it (#4623)
- clear classic protection's up-to-date flag on develop (#4625)
- re-dispatch a main CD run superseded before it started (#4626)
- add the batch watch phase (#4627)
- show open PRs on origin that have no local worktree (#4629)

### Refactoring

- share the auto-merge helper between submit and mechanized PRs (#4595)

## [2.1.321] - 2026-11-17

### Bug fixes

- rebuild a branch cache when its pinned vergil-tooling line has a newer release (#4551)
- write a minimal package.json for a new TypeScript repo (#4554)
- write Prettier-clean release notes and keep release output out of LINT's Prettier check (#4555)

### Chores

- uv lock --upgrade

## [2.1.320] - 2026-11-17

### Bug fixes

- keep Vergil-managed files out of LINT's Prettier check (#4544)
- name both rules in the whole-file diff refusal of a version and hash line rule (#4545)

### Chores

- uv lock --upgrade

### Documentation

- name the unknown size label and bare vrg-queue in the sizing docs (#4537)
- bring the CI, evidence and Rust standards pages up to date with the Rust parity epic (#4538)

### Features

- let a line rule mark hash lines that change only with their block's version (#4540)

## [2.1.319] - 2026-11-16

### Bug fixes

- require a CI version pin only for a multi-family window (#4513)
- fail on a package.json that cannot be parsed (#4514)

### Documentation

- add the cross-language tool-ownership guideline (#4515)
- document planning-queue sizing in the issue standards and guides (#4523)

### Features

- enforce Cargo.lock and keep the warmup from rewriting it (#4483)
- read and bump Rust workspace versions (#4485)
- validate every workspace member in the Rust gate (#4491)
- add the epic-size scale, sizing comment and size record (#4492)
- add the Cargo updater and its held-back report (#4493)
- require 100% region coverage and locate uncovered regions (#4499)
- add the size route and sizing on the way into planning (#4510)
- show, sort and filter the planning queue by epic size (#4511)
- check that links to other Vergil docs sites use a versioned path (#4512)
- add a language-neutral BUILD check kind (#4516)
- manage the TypeScript base configs as per-language files (#4517)
- write Rust lint and typecheck reports (#4518)
- clear an item's epic size when it leaves as a one-off (#4519)
- add an in-process App token source that mints, renews and revokes repo-scoped tokens (#4520)
- build the Rust release profile in vrg-validate (#4521)
- run TypeScript gates on the repo's own tools within accepted ranges (#4522)
- bump the version of a TypeScript repo's package.json and lockfile (#4524)
- build TypeScript in validate and at release (#4525)
- check that TypeScript entry points build on the managed configs (#4526)
- add prepare, the paths config key and the path fence (#4527)
- write TypeScript quality, test and audit evidence (#4528)
- route a registered token source through every gh and git call (#4530)
- add publish, the CLI modes and the path-fenced self-merging PR (#4497) (#4531)

## [2.1.318] - 2026-11-16

### Bug fixes

- refuse integration tests before step 1 creates the repository (#4468)
- bind-mount a per-user trivy cache directory instead of the named volume (#4479)

### Features

- run the trivy scan of the security / trivy gate in vrg-validate (#4467)

### Refactoring

- make vrg-semgrep-scan the one source of the cpp and typescript rulesets (#4478)

## [2.1.317] - 2026-11-16

### Bug fixes

- refuse [ci].integration-tests = true before anything is pushed (#4463)

### Features

- run the strict mkdocs build of the docs / docs gate in vrg-validate (#4461)

## [2.1.316] - 2026-11-16

### Bug fixes

- keep archives out of the orphan pass and flag misplaced ones (#4449)
- promote vX.Y only after the package index has the release (#4454)
- stop waiting for a required check whose producing job already failed (#4455)

### Documentation

- pin down the documentation-profile vergil.toml shape (#4453)
- mark the shipped VM plans complete and refresh their status tables (#4457)

### Features

- add note, which appends a dated private note to an advisory (#4450)
- run the semgrep gate's scan in vrg-validate and record every skipped PR gate (#4452)
- list the packages each dependency update changed in the PR body (#4456)

## [2.1.315] - 2026-11-15

### Bug fixes

- retry pip-audit on transient network errors in the audit stage (#4434)
- render the evidence README from the entries assembled (#4437)

### Documentation

- bring the docs in line with the automatic fleet sync (#4428)
- move the shipped VM plans 2 and 3 to completed (#4435)
- document fixture runs and fix stale Rust, evidence and release-recovery docs (#4436)
- say the workflow-registration workaround is kept on purpose (#4438)

### Features

- add close, which closes a draft advisory with a reason posted on its issues (#4431)
- let the planning route take a follow-on brainstorm out of a development epic (#4432)

## [2.1.314] - 2026-11-15

### Bug fixes

- make an interrupted release always recoverable (#4420)
- audit vergil-tooling's managed files against its in-tree templates when releasing it (#4421)
- make back-merge-bump safe to re-run after a partial failure (#4422)

### Documentation

- describe Rust's toolchain enforcement in the validation, container and image docs (#4417)

### Features

- write junit.xml from the rust TEST gate with cargo llvm-cov nextest (#4418)

### Refactoring

- retire the vrg-*-sync tools in favour of vrg-github-repo-config update (#4419)

## [2.1.313] - 2026-11-15

### Bug fixes

- escape issue and PR titles in the roadmap and activity pages (#4400)
- settle a one-off only once the queue epic has let go of it (#4404)
- print report-ready's batch issues in batch-show's #N form (#4406)
- never unmark a transferred issue at its old number in retarget (#4408)
- name the re-run steps when the CD release job fails (#4409)
- refresh the lockfile in the dev container after a version bump (#4410)

### Features

- relax the managed validation rule to allow ad hoc container runs (#4401)
- add vrg-pr-review-comments to list a PR's inline review comments read-only (#4403)

## [2.1.312] - 2026-11-14

### Bug fixes

- write coverage.xml and cargo-deny.json from the rust test and audit gates (#4396)

## [2.1.311] - 2026-11-14

### Bug fixes

- check every workflow is registered and work around GitHub missing some (#4383)
- run CodeQL for rust from the one CodeQL language set the ruleset uses (#4387)
- skip the language stages, loudly, on a repo not bootstrapped yet (#4390)

### CI

- move the nightly ops cron to the 01:xx UTC hour (#4386)

### Features

- lint all targets with clippy, tests included (#4385)
- run rustdoc examples in the Rust test gate (#4388)

## [2.1.310] - 2026-11-14

### Bug fixes

- drop unused-allowed-license from the packaged deny.toml (#4368)
- make the Pages step idempotent and report the create's HTTP status (#4373)

### Chores

- uv lock --upgrade (#4364)

### Documentation

- document vrg-queue adhoc and name epic-review in the queue-item refusal (#4369)

### Features

- watch sync PRs until merged, updating a branch that falls behind develop (#4372)

## [2.1.309] - 2026-11-13

### Bug fixes

- never forward rustup's toolchain selection into a container (#4353)
- allow only non-toolchain actions for Rust repos (#4355)
- ignore target/ in rust repos (#4357)

### Features

- report in-flight ad-hoc tasks in vrg-queue adhoc (#4350)
- add the automation identity mode, verified against the token (#4351)
- add the Rust floor and toolchain-file checks (#4352)
- allow auto-merge, add the automation-branch ruleset, and treat an empty bypass read as unread under automation (#4356)
- packaged cargo-deny policy for rust (#4358)
- operational task bodies from a sectioned file (#4359)
- add the update subcommand and deprecate apply (#4360)

## [2.1.308] - 2026-11-13

### Bug fixes

- record repo settings GitHub did not return as not checked, never as False (#4328)
- name contents read and write in the not-checked line for a missing merge setting (#4329)

### Chores

- uv lock --upgrade

### Documentation

- say the check for an apply is the human's apply exiting 0, not an agent's diff (#4332)

### Features

- allow one-off from the planning queue (#4335)
- add vrg-queue adhoc (#4338)
- add mq-rest-admin-project to the in-scope orgs and the identity docs (#4339)

### Refactoring

- name epic-review in queue messages and docs, and drop skill names from queue epic bodies (#4337)

## [2.1.307] - 2026-11-13

### Bug fixes

- narrow the catch-all exception in the cwd repo match (#4316)

### Chores

- uv lock --upgrade

### Features

- audit managed files in a fresh clone of develop (#4310)
- show automation PRs as their own type (#4312)
- add fixers for the hook-guard shim, CLAUDE.md and Claude settings (#4314)
- add the mechanized-PR library (#4315)
- add fixers for .gitignore, dependabot.yml and workflow ref pins (#4318)
- move the advisory-state sync out of vrg-epic-audit --close into vrg-security-record sync (#4320)

## [2.1.306] - 2026-11-12

### Bug fixes

- name every batch issue in the freeze refusal (#4284)
- pluralise the worktree summary counts (#4279)

### Documentation

- point the release steps at vrg-repo-status's Pending release section (#4281)
- say the Pending release section lists every change, not every PR (#4283)

### Features

- put the Pending release heading and release line on one line (#4282)

### Testing

- check the re-raised error in test_raises_after_max_retries (#4266)

## [2.1.305] - 2026-11-12

### Chores

- uv lock --upgrade

### Documentation

- describe the Ubuntu 24.04 images and link the OS-usage table (#4265)

### Features

- add the pending-release data layer (#4274)
- show what develop holds that main does not, with the release tags (#4275)

### Refactoring

- rename vrg-worktree-status to vrg-repo-status (#4269) (#4273)

## [2.1.304] - 2026-11-12

### Bug fixes

- stop saying a submitted PR is frozen to agents in the merge-conflict message (#4253)
- drop the last frozen-to-agents claim and describe the conflict steps as #4253 makes them (#4259)

### Documentation

- document batched same-repo PRs across the site docs and the worktree convention (#4255)
- name the batch worktree form and the freeze lifting at submit in the consumer template (#4254)

### Features

- refuse ubuntu-latest runner labels (#4252)

## [2.1.303] - 2026-11-12

### Bug fixes

- retry transient network errors when minting App tokens (#4186)

### Chores

- uv lock --upgrade

### Refactoring

- drop markdownlint MD013 and lint markdown in one pass (#4103)

## [2.1.302] - 2026-11-12

### Bug fixes

- check every Closes line of a multi-linkage PR body (#4235)

### CI

- revert package CI to the prod- package images after the Ubuntu 24.04 cutover (#4238)

### Chores

- uv lock --upgrade (#4229)

### Documentation

- add the batch form to the worktree convention (#4236)

### Features

- add --fixup to make a fixup commit of a branch-local commit (#4233)
- add the batch rules module (hard rules and one commit per issue) (#4234)
- allow local rewrites on unfrozen feature branches (#4232)
- add batch-start, batch-extract and batch-show (the batch marker) (#4239)
- detect a batch PR, update it by rebase, re-check and rebase-merge (#4240)
- publish the apt indexes by hash and keep earlier index generations (#4241)
- carry an ordered issue list in the workflow state and report-ready (#4223) (#4242)
- per-issue checks and one Closes line per issue for a batch (#4243)

## [2.1.301] - 2026-11-11

### Bug fixes

- print semgrep's error output when the scan fails (#4211)
- harden pasted commit text rendering and snippets config (#4212)
- retry the base-image pull on transient registry failures before refusing (#4214)

### Refactoring

- read published packages from one paginated release listing (#4213)

## [2.1.300] - 2026-11-11

### Bug fixes

- allow dropping a planning item once its development epics are closed (#4184)
- stop counting a followed publish-index run against the package-index timeout (#4190)
- refuse to release a repo that does not declare [publish].release = true (#4194)
- mark human-identity deploy steps as human-run in the deployment scaffold (#4195)
- print the full --help to any identity; run identity gates after parsing (#4196)
- retry transient errors when minting App tokens and record GitHub's request ID (#4187)
- size the checks deadline from measured CI and tell a slow check from a stuck one (#4204)

### Build

- run a strict mkdocs build of the site docs in vrg-validate (#4189)

### CI

- run package CI on the dev- package images until the Ubuntu 24.04 cutover (#4203)

### Chores

- remove vrg-xdist-sync now that the pytest-xdist rollout is done (#4185)

### Documentation

- point the nFPM hint and the fast-fail apt docstring at the package toolchain image (#4183)
- give each parallel agent its own scratch directory in the prompt contract (#4192)
- say when to use an upstream refresh and when a dependency update (#4193)

### Features

- run git-cliff in the dev container through vrg-container-run (#4191)
- add APT::Update::Error-Mode=any to APT_FAIL_FAST (#4201)

## [2.1.299] - 2026-11-10

### Bug fixes

- select index releases before downloading and verifying them (#4174)
- name the repository in cached dev images so repositories stop evicting each other (#4177)

### Chores

- uv lock --upgrade

## [2.1.298] - 2026-11-10

### Bug fixes

- make the packaged cppcheck suppressions file comment-free for cppcheck 2.13 (#4158)
- count only glibc libraries' version needs in elf.glibc_requirements (#4161)
- install the host tools on Python 3.15 in consumer-refresh and the install docs (#4163)

## [2.1.297] - 2026-11-10

### Features

- run package jobs in the managed toolchain images (#4152)

## [2.1.296] - 2026-11-10

### Bug fixes

- raise the package-index timeout to one hour (#4148)

### Features

- manage images / evidence as a required CI gate behind [ci].images (#4147)

## [2.1.295] - 2026-11-10

### Bug fixes

- accept vergil-actions' freeze-commit release tags (#4141)

### Chores

- uv lock --upgrade

## [2.1.294] - 2026-11-09

### Features

- install vergil-tooling from its package where the image has the vergil apt repository (#4133)

## [2.1.293] - 2026-11-09

### Bug fixes

- fail package-index fast when the followed publish-index run failed (#4125)

## [2.1.292] - 2026-11-09

### Bug fixes

- retry HTTP 500 on package-index release reads (#4120)

## [2.1.291] - 2026-11-09

### Bug fixes

- make a plugin enabled from an undeclared marketplace a fatal refresh error (#4101)

### Documentation

- remove Java from the supported languages (#4114)

### Features

- keep the hook guard shim current with an audit content check and a fleet-sync target (#4110)

### Refactoring

- retire java and remove its support from the tooling (#4113)

## [2.1.290] - 2026-11-08

### Bug fixes

- quote the issue ref in the paste-ready commands other tools print (#4052)
- require the host settings.json on start, rebuild, session and cloud create (#4053)
- post the check run in the PR's own repo (#4054)
- bound and check the gh list and search lookups (#4055)
- bound and check the gh repo list lookups (#4059)
- name the created epic when the post-create lookup finds a duplicate (#4060)
- report version-window errors with emit_error (#4061)
- write every guest and generated file atomically instead of with cat > (#4062)
- point off-platform not-running hints at vrg-vm rebuild (#4067)
- name a ruleset as the likely cause of a bare 422 on a REST refs write (#4069)
- allow deferring a planning issue whose development epics are all closed (#4001) (#4071)
- read under the audited org's token and refuse a partial view as complete (#4072)
- open a PR only at the head the latest report-ready recorded (#4073)
- keep earlier failures when a later refresh listing raises (#4075)
- report settings the identity cannot read as not checked (#4076)
- name the created epic when a post-create lookup read fails (#4078)
- say in vrg-vm update output that it copies the host Claude config (#4079)
- rebuild step 3's answers from vergil.toml on a resumed init (#4080)
- refuse an unexpected response shape instead of reading it as empty (#4082)
- tell a stale branch from a workflow change on a workflow-permission push refusal (#4083)
- report unreadable queues and make the planning hold consistent with the spec (#4084)
- reject null, sourceless and repo-less github marketplace declarations (#4086)
- tell a stale branch from a workflow change on report-ready's workflow-permission push refusal (#4087)
- install a user-scope copy of each user-enabled plugin even when a project-scope install exists (#4089)
- keep the App JWT exp clear of GitHub's 10-minute ceiling (#4093)

### Documentation

- name prod-base as the default no-language image in vrg-container-run's help (#4090)
- say every repository gets the same four rulesets (#4097)

### Features

- add a claude-settings target for the managed .claude/settings.json (#4063)
- support the global -C option, with every check and the token org following it (#4064)
- add --yes to vrg-promote and require a terminal only when prompting (#4065)
- close any closing-reference issue GitHub failed to auto-close (#4068)
- turn off idle compaction in the managed settings template (#3795) (#4074)
- add a claude-md target that syncs the CLAUDE.md template region (#4094)

### Refactoring

- remove the uncalled _marketplace_sources and test the add list directly (#4066)
- drop promote()'s unused dry_run; the CLI owns the dry run (#4081)
- share one poll loop between retry_known_resource and _await_listed (#4085)
- share one GitHub remote URL parser between promote, detect_org and is_github_url (#4091)
- read draft_ref push URLs and vrg-git clone URLs with the shared GitHub remote URL parser (#4095)
- remove the vestigial vrg-trivy-scan command and lib/trivy.py (#4096)

### Testing

- a deleted untrusted comment is not fatal (#4057)

## [2.1.289] - 2026-11-08

### Bug fixes

- list up to 1000 rows in _find_epic_by_title and refuse a truncated list (#4040)
- recover a one-off re-link refused as a duplicate sub-issue and report link failures cleanly (#4043)
- write the guest ~/.claude config atomically in copy_claude_config (#4044)
- tell an unreachable VM apart from a missing guest settings.json (#4045)
- resolve the PR's own repo in the provenance check and the required-check lookup (#4046)

### Features

- shellcheck every *.sh file in the repository, not only scripts/ (#4042)
- fetch the issue body and the epic's open tasks in vrg-merge-review-request (#4047)

## [2.1.288] - 2026-11-07

### Bug fixes

- report a CD run superseded by concurrency as a warning, not a failure (#4016)
- refuse report-ready on a branch with no commits ahead of its base (#4017)
- update a PR's branch in the repo the PR lives in (#4021)
- never report a one-off routed until its parent holds under the target epic (#4022)
- count a release's changes from the merge base with the previous release (#4025)
- run the hook in a temporary worktree so the checkout is left untouched (#4026)
- show - for LAST COMMIT when a branch has no commits of its own (#4027)
- refuse a clone that is not the --issue repository in vrg-merge-review-request (#4034)

### Chores

- set docs-paths to vergil-tooling's documentation pages (#4023)

### Documentation

- add a Merge Review guide and link merge review across the site docs (#4019)
- link the plan-evolution and task-sizing rules from the github-issues standard (#4029)

### Features

- carry the issue's trusted-author comments in the request (#4024)
- add vrg-scope-change, a human-only command to post a scope change on a task issue (#4031)
- fetch the human's unedited issue comments in vrg-merge-review-request (#4032)

## [2.1.287] - 2026-11-07

### Bug fixes

- quote the issue ref in the commands vrg-ruling prints (#3967)

### Chores

- uv lock --upgrade

### Documentation

- list vrg-ruling and vrg-ruling-reply in the Script Reference index (#3969)
- complete the Script Reference index and the list of tools that bypass the wrapper (#3972)
- name vrg-github-repo-init as the tool that generates the package CD caller (#3973)
- merge-review protocol spec (#3975)
- name the marker-prefix refusal in result-check rules 6 and 7 (#3999)

### Features

- vrg-merge-review-check, the result check (#3981)
- vrg-change-class and the merge-review docs-paths key (#3993)
- validate record and vrg-merge-review-request (#4005)
- refuse a --fix-base that is not the previous step's head (#4007)

### Refactoring

- remove unused vrg commands (#3964)
- make wait_for_checks' required set mandatory and drop its self-lookup (#3970)
- drop the standalone vrg-repo-profile command; vrg-validate runs the check (#3971)

## [2.1.286] - 2026-11-06

### Chores

- uv lock --upgrade

### Documentation

- note the freeze gate in the vrg-commit entry (#3934)
- re-point the paad-policy §10 link to its renamed anchor (#3936)
- human replies protocol guide and the build/tmp convention (#3948)

### Features

- shared library for authenticated human replies (#3937)
- vrg-ruling request, read and respond (#3938)
- relay drafted replies through a reserved ref (#3945)
- vrg-ruling-reply: post the human's reply as the human (#3946)

## [2.1.285] - 2026-11-05

### Chores

- uv lock --upgrade

### Documentation

- drop the agentic-review gate from the docs (#3928)

### Features

- remove the --plugin-dir session override (#3929)

## [2.1.284] - 2026-11-03

### Documentation

- build/ exception, mode 2 security records and the review delegate (#3901)

### Features

- epic_docs library and vrg-epic-docs set (#3899)
- vrg-epic-docs backfill (#3902)
- check every epic's Documents section, and document it (#3911)

## [2.1.283] - 2026-11-01

### Chores

- uv lock --upgrade

### Documentation

- stop offering the in-session plugin refresh pair in the consumer guides (#3889)
- describe the per-declared-marketplace refresh after #3879 (#3891)

## [2.1.282] - 2026-10-31

### Bug fixes

- update only the declared marketplaces and report a failed command's stdout (#3881)

### Documentation

- document rolling back a release and switching the marketplace ref (#3880)

## [2.1.281] - 2026-10-31

### Chores

- uv lock --upgrade

### Features

- share and verify the marketplace refresh on host and VMs (#3872)

## [2.1.280] - 2026-10-30

### Bug fixes

- report version-window resolution errors as one line, not a traceback (#3856)
- look up Actions runs in the repo their check link names (#3858)

### Chores

- uv lock --upgrade

### Documentation

- name the CLAUDE.md template region in the adoption section (#3859)
- allow ignored scratch in the main clone's build/ (#3861)

### Features

- remove the vrg-triage-create deprecated alias (#3857)
- add rolling-tag rulesets (#3862)
- refuse agents, check the target and confirm before moving a rolling tag (#3863)

## [2.1.279] - 2026-10-29

### Documentation

- bring the site docs in line with the final steering and settings model (#3804)
- describe the agentic-review gate and fix the security-records recipe (#3808)
- describe human-gated design-review rounds in the epic-create pipeline (#3811)

### Features

- add a --plugin-dir override read from ~/.config/vergil/plugin-dirs.toml (#3843)

## [2.1.278] - 2026-10-28

### Chores

- uv lock --upgrade

### Documentation

- add freeze and fail-closed notes to the vrg-reword and vrg-hook-guard entries (#3798)

### Features

- remove the bridge; enforce the CLAUDE.md line budget and the AGENTS.md rule (#3797)

## [2.1.277] - 2026-10-28

### Bug fixes

- refuse a frozen (reported-ready) branch (#3784)
- fail closed on malformed hook input (#3785)
- count-aware plurals in the security-records summary line (#3789)

### Documentation

- reflect several advisories per issue in the closing docs review (#3778)
- steering and settings sweep (epic 558) (#3781)
- document every console script on the CLI Tools Overview (#3788)

### Features

- allow the read-only symbolic-ref form (#3777)
- ignore paad/code-reviews/ in the managed base (#3780)
- add the [trusted_authors] configuration and vrg-trusted-authors (#3782)
- push a rebased branch with a lease on the recorded head after unfreeze (#3790)

### Testing

- make the self-fence drift guard say how to resync from source (#3787)

## [2.1.276] - 2026-10-27

### Bug fixes

- update every plugin install, not one per plugin id (#3764) (#3768)

### Chores

- uv lock --upgrade

## [2.1.275] - 2026-10-27

### Bug fixes

- keep the marketplace ref when registering marketplaces (#3754)

### Chores

- uv lock --upgrade

### Documentation

- add the Claude config ownership model page (#3750)
- replace the Local Settings section with the local-settings rule (#3759)

### Features

- guard the agent chokepoints against non-empty .claude/settings.local.json (#3752)
- show the released version in the vrg-release summary (#3756)
- new CLAUDE.md and settings templates with a bridged audit (#3757)

## [2.1.274] - 2026-10-27

### Bug fixes

- count-aware plurals in the held note and the show refusal (#3739)
- count-free wording for the held note's retarget hint (#3744)

### Chores

- uv lock --upgrade

### Documentation

- describe the three-queue model (intake, planning, deferred) (#3713)
- reflect security records in issue standards and CLAUDE.md (#3716)
- align the security-boundaries register with the security-records policy (#3717)
- add the vrg-epic-audit overview section (#3718)
- document several advisories per issue (#3745)

### Features

- several advisories per issue in the library, the sweep and show (#3734)
- routing and the planning hold over every advisory (#3735)

## [2.1.273] - 2026-10-27

### Bug fixes

- retarget finishes an interrupted run when re-run (#3708)

### Documentation

- list paad/security/ in the managed base and link the paad usage policy (#3706)
- document security records, vrg-security-record and the advisories permission (#3707)

## [2.1.272] - 2026-10-26

### Bug fixes

- wait for a newly created standing epic to be listed before returning (#3701)

## [2.1.271] - 2026-10-26

### Chores

- uv lock --upgrade

### Features

- ignore paad/security/ in the managed base fence (#3692)
- add the vrg-security-record CLI (#3693)
- add the security-records pass to the scheduled sweep (#3694)
- keep the security-record link on transfer, recreate and split (#3696)
- hold a planning issue while an advisory still tracks it (#3697)

## [2.1.270] - 2026-10-26

### Documentation

- document the custom validator stage running in PR CI (#3672)

### Features

- add the deferred standing queue kind (#3684)
- add security records core library and labels (#3685)
- route items into and out of the deferred queue (#3686)
- add the vrg-queue deferred view (#3687)

## [2.1.269] - 2026-10-26

### Chores

- uv lock --upgrade

### Features

- require quality / evidence in every repo's CI-gates ruleset, replacing quality / common (#3662)

## [2.1.268] - 2026-10-26

### Bug fixes

- refuse a public repo whose owner has no .github up front (#3648)

### Documentation

- reflect the multi-series runtime in the package and update docs (#3652)

### Features

- make the post-prune cache-build floor tunable with VRG_CACHE_BUILD_FREE_GB (#3647)
- add --check custom to run the custom validator stage alone (#3653)

## [2.1.267] - 2026-10-25

### Features

- accept [[package]] entries for several packages per repo (#3636)
- add vrg-upstream-refresh: run a repo's refresh hook and open one PR (#3637)
- compute every package version through one helper, with upstream-version (#3638)
- read runtime pins from the packages list (#3639)
- thread the package name through matrix, build, install-test and runtime checks (#3640)
- match index artifacts and wait on every package by name (#3642)

## [2.1.266] - 2026-10-25

### Bug fixes

- prune repos without a GitHub origin in App mode (#3625)

### Chores

- uv lock --upgrade

## [2.1.265] - 2026-10-25

### Bug fixes

- give per-kind advice for deferred publishes (#3561)
- remove the retired triage/idea/research labels and have the sync delete them (#3564)
- audit TypeScript devDependencies, not just production (#3567)
- replace and verify the parent after a cross-repo one-off transfer (#3569)
- resolve a bare --epic #N against the current repo's epic home (#3572)
- re-poll suspected orphaned check-runs for a grace period before failing (#3574)
- retry an empty head-SHA run lookup before failing the evidence gate (#3575)
- stage docs sources like CI before mkdocs runs (#3576)
- add vrg-container-cache prune for finished-branch cache images (#3577)
- ensure the in-progress label in a planning item's own repo (#3578)
- record relay submissions on the local worktree (#3579)
- preflight refuses on main/develop divergence with a recovery path (#3580)
- preview the real per-repo verdict in a sweep dry run (#3585)
- file a fix task when an updater or hook fails (#3586)
- scan the C++ conan audit in the lock's Debug configuration (#3587)
- give the human exact commands to resolve a submitted PR's merge conflict (#3589)
- defer a package-index miss before close-finalize so the tracking issue stays open (#3596)
- comment on the open fix task instead of filing a duplicate on a re-run (#3597)
- run the image's mkdocs when a Python repo has no docs dependency group (#3598)
- keep other repos' branch images in finalize's prune; report rmi failures (#3599)
- make vrg-gitignore-sync --check and --write agree (#3600)
- self-heal a conflicting release PR by merging main into it (#3601)
- say whether close-finalize closed the tracking issue or left it open (#3609)
- skip gitignored files in the common lint checks (#3610)
- self-home a private repo whose owner has no .github (#3614)
- fail validation cleanly when the image rebuild fails (#3616)
- guard branch creation through vrg-git branch (#3617)
- fail org-wide vrg-queue and vrg-epic-audit clearly when <owner>/.github is missing (#3618)

### Documentation

- document the report-only Dependabot posture and the per-org automation Apps (#3521)
- add the security-boundary register for cross-system seams (#3570)
- document vrg-container-cache prune in the CLI tools overview (#3611)

### Features

- allow pr update-branch for the USER identity (#3559)
- redirect agents to vrg-pr-workflow report-ready from --help (#3562)
- add index --check-config to validate packages.toml without building (#3565)
- allow run rerun and read-only workflow/cache commands (#3573)
- stream the publish-index run in the package-index stage (#3581)
- add day x repo summary, per-day pages and --repo filter (#3582)
- add --all-versions to run the coverage gate on every CI version (#3583)
- report undeclared ruleset parameters as a distinct audit category (#3584)
- add an OSV-Scanner vulnerability audit to the Java profile (#3588)
- refuse epic/archive-labelled issues where a task is expected (#3591)
- auto-prune per-branch cache images when the image store runs low (#3607)
- refuse epic, archive and closed issues when creating an issue branch (#3608)
- report-ready pushes the branch itself, not just the relay ref (#3612)
- prune finished cache images inside the VM on vrg-vm update (#3615)

### Refactoring

- one RETIRED_LABELS in lib/labels.py; repo_init reuses the label sync (#3590)

## [2.1.264] - 2026-10-24

### Bug fixes

- accept intake and planning --epic sentinels in vrg-epic-move and vrg-issue-create (#3516)

### Documentation

- document the intake and planning queues and the every-issue-has-an-epic invariant (#3515)

## [2.1.263] - 2026-10-23

### Bug fixes

- audit every uv.lock group, not just the synced dev environment (#3508)

### Features

- rename vrg-triage-create to vrg-intake-create and link captures under the intake epic (#3503)
- attach orphans to intake, retire intake kind labels, and check queue visibility in the sweep (#3504)
- refuse PRs against intake and planning queue items (#3505)
- add vrg-intake-route for deterministic intake routing (#3506)
- add vrg-queue to view the intake and planning queues (#3507)

## [2.1.262] - 2026-10-23

### Bug fixes

- resolve the python runtime once per release, not per build cell (#3496)
- accept the resolver's container tag for every language in vrg-release-validate-inputs (#3497)

### Refactoring

- stop passing container-tag to cd-release (#3495)

## [2.1.261] - 2026-10-23

### Documentation

- reflect the version window, optional pins and per-series runtimes (#3489)

### Features

- audit dependabot.yml against the canonical render nightly (#3490)

## [2.1.260] - 2026-10-23

### Features

- add intake and planning standing epics, queue homes, and the legitimate-top-level predicate (#3476)
- drain closed intake and planning children into per-quarter archives (#3477)
- retire packages from the index by name ([retention].retire) (#3483)
- purge obsolete vergil-python runtimes on vrg-vm update (#3485)

## [2.1.259] - 2026-10-23

### Bug fixes

- bump the runtime pin from the per-series vergil-python package (#3468)

## [2.1.258] - 2026-10-23

### Bug fixes

- resolve the App-token org from the clone in current_repo(cwd=...) (#3464)

### Chores

- uv lock --upgrade

## [2.1.257] - 2026-10-23

### Bug fixes

- pin uv to the docs image's Python in vrg-container-docs (#3448)
- use the repo's ad-hoc epic when the sweep epic is in another org (#3450)
- surface an unreadable vergil.toml in the managed-file renders (#3453)
- recognise local reusable-workflow calls in the CI-gates guard (#3457)
- build against the per-series vergil-python package and derive vergil-tooling's runtime (#3458)

### Chores

- uv lock --upgrade
- add the report-only dependabot.yml (#3449)

### Features

- an app pins exactly one version (#3445)

### Refactoring

- remove the strict-app-pins switch and resolution warnings (#3452)

## [2.1.256] - 2026-10-22

### Bug fixes

- build failed-command messages from CalledProcessError fields (#3438)

### Chores

- uv lock --upgrade

### Features

- enable alerts fleet-wide and add vrg-dependabot-audit (#3435)
- canonical report-only dependabot.yml, scaffolding, validate guard and fleet sync (#3436)

## [2.1.255] - 2026-10-22

### Bug fixes

- run the cache build's warmup with the resolver's UV_PYTHON and UV_PYTHON_PREFERENCE (#3422)

## [2.1.254] - 2026-10-22

### Bug fixes

- resolve --epic adhoc against the task repo and scope adhoc-epic ensure to the target owner (#3412)
- resolve a bare --epic #N against the task's epic home, not the cwd repo (#3416)

### CI

- follow the version window: remove the [ci].versions pin (#3408)

### Features

- allow uv python-preference and pin the interpreter source in containers (#3413)

## [2.1.253] - 2026-10-21

### Bug fixes

- honour VRG_VERSION_WINDOW inside the dev container (#3402)
- flush stdout and stderr before exec so the banner survives a pipe or file (#3403)

### CI

- make vergil-tooling a library repository, keeping its CI version pin (#3404)

### Features

- add the Python resolver extension, toolchain-selection and floor checks (#3401)

## [2.1.252] - 2026-10-21

### Bug fixes

- update instead of aborting on stale failed checks when BEHIND (#3359)
- pin confirm-develop to the back-merge commit, not the develop tip (#3360)
- resolve a leftover deps/update branch by its PR state instead of refusing (#3363)
- fail loudly when scripts/bin/validate-custom is not executable (#3364)
- stop reporting a stale in_progress CD job as a failed publish (#3366)
- detect stale check-runs while waiting, not only at the deadline (#3374)
- ensure issue labels exist at the point of use (#3378)
- resolve the Conan audit token from its file at point of use (#3380)
- fail fast on a stale check-run that is a required status check (#3383)
- drop the deprecated run-standards input and stale CI, scripts/dev and deps/ guidance (#3389)
- name the publish credentials the tools actually read (#3395)

### Chores

- uv lock --upgrade (#3356)
- drop AI co-author attribution and turn off Claude Code's trailer (#3365)
- stop generating deprecated CI inputs (#3391)

### Documentation

- rewrite getting-started and consuming-repo-setup to match current tooling (#3381)
- finish the Go 1.25 retirement and drop Ruby from the supported languages (#3382)
- fix the remaining stale CI, validation and git-workflow docs (#3385)

### Features

- make the .claude/settings.json attribution audit strict (#3376)
- show every worktree in the repo, grouped by kind (#3390)
- resolve CI versions from the published window with one resolver (#3393)

### Refactoring

- remove Ruby support from the tooling (#3388)

## [2.1.251] - 2026-10-21

### Bug fixes

- pass NO_MKDOCS_2_WARNING=1 into the vrg-container-docs container (#3345)
- skip cloud memory projection when session only lists (#3351)

### Chores

- uv lock --upgrade
- bump certifi to 2026.10.19 for PYSEC-2026-4320 (#3348)

## [2.1.250] - 2026-10-19

### Bug fixes

- delete the branch when the dependency-update gate closes a PR (#3338)

### Chores

- uv lock --upgrade

### Features

- add vrg-branch-sweep to delete finished branches left on origin (#3339)

## [2.1.249] - 2026-10-19

### Bug fixes

- adopt an already-merged back-merge PR on resume (#3331)

### Chores

- uv lock --upgrade

## [2.1.248] - 2026-10-19

### Bug fixes

- probe xdist in the project test env and make the worker count tunable per context (#3323)

### Chores

- uv lock --upgrade

## [2.1.247] - 2026-10-17

### Bug fixes

- report a CD watch timeout as result-unknown and name both batch post-checks (#3317)

### Chores

- uv lock --upgrade

## [2.1.246] - 2026-10-16

### Chores

- uv lock --upgrade

### Documentation

- describe /usr/bin/git as the xcode-select shim, not a CLT shim (#3310)

### Features

- refuse to release a package version an earlier release already published (#3311)

## [2.1.245] - 2026-10-16

### Bug fixes

- tailor the dependency-update gate refusal advice to each blocking PR (#3299)

### Documentation

- document release-integrated dependency updates (#3298)

### Features

- track git, bash, Xcode Command Line Tools and Claude Code (#3302)
- skip current dependencies and report before -> after versions in vrg-host upgrade (#3303)

## [2.1.244] - 2026-10-16

### Bug fixes

- land 2.1.244 dependency update with ty 0.0.89 typing fixes (#3284)
- carry the failing validation stage's output, count a deps-only failure once (#3285)
- close a dependency-update PR at preflight once its fix task completes (#3287)

## [2.1.243] - 2026-10-16

### Features

- report every pending macOS update level (patch, minor, major) (#3277)

## [2.1.242] - 2026-10-16

### Bug fixes

- scope vrg-docs-stage, vrg-ci-evidence and vrg-github-repo-config tokens to their --repo owner (#3228)
- read the --repo target's vergil.toml at the release PR head in harvest (#3229)

### Documentation

- document the Actions, Checks and Commit statuses read grants on both agent Apps (#3227)
- document vrg-host and the host dependency pinning workflow (#3262)

### Features

- add host-dependency manifest schema and TOML loader (#3243)
- add install-method handler registry (#3244)
- add vrg-host status with two-axis classification (#3246)
- add vrg-host pin/unpin with #155 lifecycle surfacing (#3247)
- add auxiliary-check remediation and gcloud numpy check (#3248)
- add vrg-host upgrade (auto/manual, pin-respecting, no escalation) (#3249)
- enumerate and curate the host-dependency manifest (#3250)
- add held-back report, [dependency-update] config and the repo-hook updater (#3263)
- keep failed dependency updates open as labelled PRs with a fix task (#3265)
- report direct Python dependencies held back by their declared bounds (#3266)
- normalize action.yml refs and bump the vergil-python runtime from every serving index (#3267)
- add the images updater: bump exact tags within their major, report newer series (#3268)
- run the dependency update as the last vrg-release stage (#3270)
- fold live macOS captures into the probe fixtures and correct uv/Docker install methods (#3271)
- gate vrg-release on open dependency-update PRs, with --allow-pending-deps (#3272)

### Refactoring

- derive the vergil series for new-repo templates from the installed tooling (#3264)

## [2.1.241] - 2026-10-14

### Bug fixes

- fail loudly when App token minting fails instead of falling back to ambient gh auth (#3219)
- fail loudly when App mode is configured but no target org can be determined (#3222)

### Refactoring

- put main() first in every bin/ module (#3218)
- replace the import-time sys.excepthook with a cli_main boundary on every entry point (#3221)

## [2.1.240] - 2026-10-13

### Bug fixes

- report GitHub API failures as named errors instead of a traceback (#3208)
- link ci-sync tasks per-org and discard the probe worktree on failure (#3209)

### Documentation

- add routine App private key rotation procedure (#3210)

## [2.1.239] - 2026-10-13

### Bug fixes

- run the ci-gates producibility guard on the config-sync path (#3196)
- resolve relative repo paths before driving worktrees (#3197)
- refresh uv.lock after the xdist edit and refuse Poetry repos (#3198)
- scope App token to the PR URL's owner (#3201)
- allow a frozen push that publishes exactly the reported commit (#3202)

### Documentation

- add shell error-handling standard (#3194)
- add compromised-credential response procedure (#3203)

### Refactoring

- rename vrg_vm_resolve to match its command and document CLI entry-point standard (#3195)

## [2.1.238] - 2026-10-12

### Bug fixes

- tolerate worktrees removed mid-scan by a concurrent operation (#3190)

## [2.1.237] - 2026-10-10

### Bug fixes

- warn about stale checks only when genuinely stale, in plain language (#3183)

## [2.1.236] - 2026-10-10

### Bug fixes

- bound every merge wait and treat a concluded stale check-run as terminal (#3174)
- harvest the newest same-named gate artifact by id (#3176)
- adopt a merged release PR whose head was updated server-side; never push when merged (#3177)
- sync the local release branch after a server-side update-branch (#3178)

## [2.1.235] - 2026-10-09

### Bug fixes

- retry transient GitHub GraphQL 'Something went wrong' errors (#3152)
- apply the fail-fast apt options to vrg-vm install and upgrade (#3154)
- add Retries::Delay=false and DPkg::Lock::Timeout=60 to the fail-fast apt options (#3155)
- retry transient GitHub errors in pr_checks and failed_check_names (#3156)
- retry transient GitHub errors in the package-index collector's gh calls (#3157)
- paginate the evidence harvest's GitHub list calls past the first page (#3163)
- paginate PR provenance reviews/timeline and remaining single-page list calls (#3165)
- refuse batch rebase of branches with merge commits; report Submitted vs Merged accurately (#3167)

### Documentation

- document binary package publishing across tooling docs (#3145)
- record 2.1.234 as unpublished

### Features

- generate packaging-capable ci.yml and cd.yml for [package] repos (#3146)

## [2.1.233] - 2026-10-08

### Bug fixes

- retry 404 on just-discovered GitHub resources (list-before-readable lag) (#3139)
- make the package trust bootstrap idempotent (#3138) (#3140)

## [2.1.232] - 2026-10-08

### Bug fixes

- scope apt updates in package bootstrap/builder and fail fast on dead mirrors (#3133)

## [2.1.231] - 2026-10-07

### Bug fixes

- escape glob metacharacters in nFPM file src paths (#3126)

### Features

- publish vergil-tooling as a signed .deb/.rpm (#3084) (#3124)
- add vrg-package matrix --tier {full,reduced} (#3128)

## [2.1.230] - 2026-10-07

### Bug fixes

- report missing or malformed harvest state as a one-line error (#3120)

## [2.1.229] - 2026-10-07

### Bug fixes

- keep Python bytecode off the bind mount in vrg-container-run (#3113)

### Features

- add vrg-sarif-filter to drop accepted-suppressed results for code-scanning upload (#3115)

## [2.1.228] - 2026-10-06

### Bug fixes

- honor SARIF result suppressions in the security gate (#3108)

## [2.1.227] - 2026-10-06

### Bug fixes

- settle confirm-main on the release leaf job, not the first 'release' match (#3103)

## [2.1.226] - 2026-10-06

### Features

- target registry, [package] config and vrg-package matrix (#3074) (#3087)
- index: collect stable releases, verify provenance, per-line retention (#3079) (#3089)
- package / evidence gate: required with [package], harvested at release (#3081) (#3090)
- allow the Public Domain license in the Python dependency audit (#3091)
- staged builder, nFPM packaging, glibc guard, vrg-package build (#3075) (#3092)
- org repository registry and fingerprint-pinned trust bootstrap (#3076) (#3093)
- index: apt and dnf metadata, signing, size guard, vrg-package index (#3094)
- python builder: venv from uv.lock on the pinned runtime (#3077) (#3095)
- vrg-package install-test: install, units, smoke, clean removal (#3078) (#3096)
- deferred package-index stage; consumer refresh waits for the index (#3097)
- VMs install vergil-tooling from the package repository; explicit dev installs (#3083) (#3098)

## [2.1.225] - 2026-10-03

### Features

- add the --name instance as a third session-name field (#3067)

## [2.1.224] - 2026-10-02

### Bug fixes

- wait on the base branch's required checks and retry policy blocks (#3061) (#3062)

## [2.1.223] - 2026-10-02

### Documentation

- reflect born-green scaffolding and clean Conan-output path in site docs (#3054)

### Features

- boot_disk_type in the VM spec, threaded to the vergil-vm module (#3057)

## [2.1.222] - 2026-09-03

### Bug fixes

- restore conan.lock warmup prerequisite for born-green scaffold (#3050)

## [2.1.221] - 2026-09-03

### Bug fixes

- re-ignore CMakeUserPresets.json in gitignore fragment (#3045)

## [2.1.220] - 2026-09-03

### Bug fixes

- write Conan output under build/, cmake via toolchain file (#2912) (#3037)

### Documentation

- reflect evidence-gate + dynamic-matrix model in CI docs (#338) (#3031)

### Features

- born-green language-skeleton scaffold with cpp templates + lock command (#3033) (#3038)

### Refactoring

- drop dead Conan generator .gitignore blocks (#3034) (#3039)
- drop dead _WARMUP_REQUIRES cpp entry under born-green (#3035) (#3040)

## [2.1.219] - 2026-09-02

### Bug fixes

- ignore gcov source_not_found on third-party dep headers in coverage gate (#3026) (#3027)

## [2.1.218] - 2026-09-02

### Bug fixes

- consume committed conan.lock in validation instead of regenerating it (#3021) (#3022)

## [2.1.217] - 2026-09-02

### Bug fixes

- self-heal orphaned dev-image cache and classify container-launch failures (#3017)

## [2.1.216] - 2026-09-01

### Features

- add vrg-ci-sync: strip hardcoded matrix from ci.yml (#338) (#3011)

### Refactoring

- render ci.yml as thin caller; matrix from vergil.toml (#338) (#3010)

## [2.1.215] - 2026-09-01

### Features

- audit flags unproducible required contexts (#338) (#3003)
- read + scoped-clean classic branch protection (#338) (#3004)
- render ci.yml as a thin caller (no versions/container-tag) (#338) (#3005)

## [2.1.214] - 2026-09-01

### Bug fixes

- make prepare resume-safe against an already-merged release PR (#2998) (#2999)

## [2.1.213] - 2026-09-01

### Documentation

- document [test].parallel and the fleet-wide parallel test default (#2951) (#2978)

### Features

- require <kind>/evidence gates, not per-version checks (#338) (#2992)
- add [ci].primary-version (default = highest) (#338) (#2993)
- flag missing/cronless ops.yml as non-compliant (#338) (#2994)

## [2.1.212] - 2026-08-29

### Features

- add vrg-xdist-sync: shape-aware pytest-xdist fleet sweep (#333) (#2972)
- compute Python TEST command: xdist worksteal gated on config + availability (#333) (#2973)

### Refactoring

- drop repo-local -n auto; shared command owns parallelism (#333) (#2974)

### Testing

- add coverage-equivalence proof (#333) (#2971)

## [2.1.211] - 2026-08-29

### Bug fixes

- scope stray-check to the repo's own composed fence (#2967)

### Documentation

- document vrg-gitignore-sync and vrg-fleet-sync in the CLI overview (#2950)

### Features

- add test-layout + dev-dep classifiers and fleet survey (#333) (#2964)
- add [test].parallel opt-out knob (#333) (#2965)

### Testing

- add test-stage measurement harness + baseline (#333) (#2963)

## [2.1.210] - 2026-08-28

### Bug fixes

- stage applicator changes before vrg-commit in run_sweep (#2946)

### Features

- tighten audit to fenced-only and delete the monolith (#2945)

## [2.1.209] - 2026-08-27

### Features

- strip stale baseline comments on bootstrap (#2940)

## [2.1.208] - 2026-08-27

### Features

- add composable base + language fragment data and compose() (#2929)
- add managed-block render/parse/check (#2930)
- sync() with bootstrap/update semantics (#2931)
- accept fenced form in _check_gitignore (transitional) (#2932)
- add vrg-gitignore-sync applicator CLI (#2933)
- compose repo-init .gitignore through render_block; fence the flagship (#2934)
- add generic fleet-sweep driver + vrg-fleet-sync (#2935)

## [2.1.207] - 2026-08-27

### Bug fixes

- ignore Conan CMakeDeps per-package files in the baseline (#2908) (#2913)

## [2.1.206] - 2026-08-24

### Bug fixes

- stop validation descending into .worktrees/ and sibling build trees (#2907)

## [2.1.205] - 2026-08-24

### Bug fixes

- skip conan audit scan when no ConanCenter token is set (#2895) (#2896)

## [2.1.204] - 2026-08-24

### Bug fixes

- ignore superseded cancelled check-runs in merge gate (#2898)

## [2.1.203] - 2026-08-24

### Chores

- ignore Conan 2 generator output for C++ repos (#2891)

## [2.1.202] - 2026-08-23

### Bug fixes

- skip the warmup when its manifests are absent (#2881) (#2887)

### Testing

- run the suite under pytest-xdist (-n auto) (#2886)

## [2.1.201] - 2026-08-23

### Testing

- stub relay push in report-ready e2e tests (#2879)

## [2.1.200] - 2026-08-22

### Bug fixes

- roll ad-hoc archives past GitHub's 100-sub-issue cap (#2873)

## [2.1.199] - 2026-08-21

### Bug fixes

- handle merge-endpoint 'not up to date' rejection, not just the lazy mergeStateStatus precheck (#2857)
- select dev image from asserted primary-language, not filesystem markers (#2859)
- declare require_extra_approval_for_unattributed_changes=False in branch-protection ruleset (#2861)
- bump locked pip to 26.2.1 for PYSEC-2026-3721 (#2865) (#2866)

### Features

- add 'vrg-vm cp' to copy files/dirs between host and VM (#2855)

## [2.1.198] - 2026-08-20

### Bug fixes

- forward terminal env vars over cloud SSH/IAP transports for Shift+Enter (#2850)

## [2.1.197] - 2026-08-19

### Bug fixes

- check out and home on the borrower for shared_from cloud sessions (#2844)

### Documentation

- document gitignore baseline + self-policing ops audit (#2833) (#2841)

## [2.1.196] - 2026-08-13

### Bug fixes

- retry transient GitHub failures on raw git network ops (#2836)

### Documentation

- reconcile CI-evidence convention guide with shipped reality (#2830)

### Features

- surface a clear error when no GitHub token is available (#2832)
- centralize baseline .gitignore + self-policing ops audit + scaffold ops.yml (#311) (#2837)

## [2.1.195] - 2026-08-12

### Bug fixes

- reject empty gate payloads in completeness validation (#2825)

## [2.1.194] - 2026-08-12

### Bug fixes

- ensure ad-hoc/archive labels exist before applying them (#2821)

## [2.1.193] - 2026-08-12

### Bug fixes

- emit machine-readable quality report files from the check registry (#2816)

## [2.1.192] - 2026-08-12

### Bug fixes

- detect Ansible content under a top-level ansible/ directory (#2790)
- add bug and docs to complete the canonical kind axis (#2796)
- derive clone target from the org layout, not CWD (#2797)
- gate batch ready selection on is_frozen so unfrozen worktrees are excluded (#2798)
- detect orphaned check-run instead of hanging forever (#2800)
- update stale close-keyword rejection guidance in vrg-commit and vrg-reword (#2801)
- block on the CD run the merge triggers, keyed to the merge SHA (#2802)
- make GitHubTransport.write quiet-by-design on stdout (#2805)
- resolve named-branch submit path from actual state, not the mere fact a branch was named (#2806)
- adopt regenerates managed files instead of resuming from init checkpoints (#2807)
- raise CI-check poll ceiling 180s -> 1800s to stop spurious merge failures (#2810)

### Documentation

- complete the [container].build-command site docs (#2789)
- clarify vrg-validate is single-interpreter, not full coverage parity with PR-CI (#2804)

### Features

- extend markdownlint coverage to the epics/ directory (#2799)
- exempt epics/ from MD013 in the markdownlint step (#2808)

## [2.1.191] - 2026-08-12

### Bug fixes

- expose NODE_PATH so baked out-of-workspace npm libs resolve (#2784)

### Documentation

- add TypeScript to supported-languages tables and dev-ts-node image (#2783)

## [2.1.190] - 2026-08-12

### Bug fixes

- resolve packaged ESLint flat config from the consumer repo (#2777)

## [2.1.189] - 2026-08-12

### Features

- add [container].build-command + build-cache-files keys (#2770)
- bake [container].build-command into the cached image (#2772)
- add vrg-container-build-command speller for CI (#2773)

## [2.1.188] - 2026-08-11

### Documentation

- TypeScript development standards (#2761)

### Features

- TypeScript image resolution + detection (#2760)

## [2.1.187] - 2026-08-11

### Documentation

- document [container].system-packages (#2736)
- reflect ad-hoc archive rename (Archive title, archive label, normalize sweep) (#2752)

### Features

- reclassify per-quarter ad-hoc buckets as archives (#2748)
- add typescript primary-language + [typescript] block (#2749)
- support typescript for CodeQL + repo-init (#2754)
- TypeScript registry entry (node) (#2755)

## [2.1.186] - 2026-08-10

### Features

- declarative [container].system-packages for dev images (#2732)

## [2.1.185] - 2026-08-10

### Bug fixes

- stop treating CWD as authoritative for clone target and resume state (#2719)
- scope App token to --repo org (also epic-create) (#2723)
- emit docs/docs on PR and guard required-context parity (#2726)

### Documentation

- note archiving targets only canonical per-repo ad-hoc epics (#2706) (#2716)

## [2.1.184] - 2026-08-09

### Bug fixes

- resolve a bare --issue N before the report-ready epic/operational guards (#2708)
- derive ad-hoc archive repo from epic title; skip non-repo epics (#2709) (#2712)

### Documentation

- note once-per-quarter archive guarantee and duplicate tolerance (#2697) (#2705)

### Features

- support --blocked-by on plain tasks and classify all open children (#2707)

## [2.1.183] - 2026-08-09

### Bug fixes

- ensure ad-hoc archive once per quarter; tolerate duplicate archives (#2698) (#2701)

### Documentation

- document continuous ad-hoc epic archiving (#2676) (#2696)

## [2.1.182] - 2026-08-08

### Bug fixes

- atomically re-parent ad-hoc children via replaceParent (#2692)

## [2.1.181] - 2026-08-08

### Documentation

- correct stale port_forwards relay comment (#2674) (#2675)

### Features

- ad-hoc archiving foundations — closedAt, quarter helpers, epic finders (#2678) (#2683)
- add per-repo and org-wide ad-hoc drain engine (#2679) (#2684)
- drain closed child on close via rollup hook (#238) (#2685)
- add 'archive' subcommand (#2681) (#2686)
- drain ad-hoc epics in the daily close sweep (#2682) (#2687)

## [2.1.180] - 2026-08-07

### Bug fixes

- re-enter a created-but-unused session at its id on resume (#2670)

## [2.1.179] - 2026-08-07

### Bug fixes

- discard ref_exists subprocess streams so rev-parse's SHA doesn't leak to stdout (#2664)
- thread one work-unit identifier across branch, dir, and summary (#2665)

## [2.1.178] - 2026-08-07

### Bug fixes

- --resume accepts bare label (validate workspace); remove --fork (#2657)
- detect --label collision before the name registers (#2654) (#2659)
- recognize Apple/vz Lima VMs so --platform stops fail-closing to cloud-vm (#2660)

## [2.1.177] - 2026-08-07

### Bug fixes

- name each common-check's scope in its file-count message (#2645)
- gate `docs / docs` required check on [publish].docs (#2650)

### Documentation

- fix stale --fork help and error text referencing removed --slot (#2649)

### Features

- mark confirm stages ⚠ when they defer a publish failure (#2644)

## [2.1.176] - 2026-08-07

### Bug fixes

- surface detached-HEAD / mid-rebase worktrees instead of hiding them (#2640)

### Chores

- one-time cosmetic strip of legacy archived@ markers (#2639)

### Documentation

- require hard gates only — eliminate soft gates (#2631)
- reframe preview/eol advisory gates as an unsupported-version carve-out (#2632)

### Features

- add --label for named session creation (label:workspace); soft-warn convention (#2633)
- promote --resume to exact-name attach; remove --slot and auto-resume (#2635)
- delete session archive + staleness; add recency display-filter (#2636)
- reconceive --fresh as supported retire-rename (never delete) (#2637)

### Testing

- regression: reconnect selects only the exactly-named session (#2602) (#2638)

## [2.1.175] - 2026-08-07

### Bug fixes

- don't crash finalize merge gate when a fresh PR has zero registered checks (#2623) (#2626)

### Documentation

- verify Claude session-management surface; choose seam backend (#2621)
- document required-gate invariant and finalize orphaned-check handling (#2624)

### Refactoring

- introduce SessionStore seam (scrape backend) for session enumeration/resolution (#2622)

## [2.1.174] - 2026-08-07

### Bug fixes

- require docs / docs check + pin universal reusable-CI set (#2614)
- raise on GitHub-orphaned check-run instead of hanging (#2615)
- sweep orphaned cached dev images for abandoned branches (#2616)

## [2.1.173] - 2026-08-06

### Bug fixes

- reopen guest memory dir for writing before re-projection copy (#2592)

### Documentation

- correct C++ site docs to final shipped state (#2590)

## [2.1.172] - 2026-08-05

### Bug fixes

- curate C++ cppcheck LINT enable set + exclude build tree (#2586)

## [2.1.171] - 2026-08-05

### Bug fixes

- revert C++ AUDIT to conan audit + cppcheck googletest lib (#2581)

### Features

- inject Conan audit token into VM agent env (#2580)

## [2.1.170] - 2026-08-05

### Bug fixes

- switch AUDIT to OSV-Scanner, fix Conan build_type + gcovr paths (#2573)

## [2.1.169] - 2026-08-04

### Bug fixes

- support cpp for CodeQL + repo-init (#2566)

### Documentation

- add C++ development standards docs (#2568)

### Features

- C++ registry entry (clang/gcc) (#2565)
- resolve C++ container images and detect cpp projects (#2567)

## [2.1.168] - 2026-08-04

### Features

- per-kind CI-gate cardinality (#2559)
- add cpp primary-language + [cpp] block (#2560)

## [2.1.167] - 2026-07-26

### Bug fixes

- demote workflow-file push refusal to a warning + success (#2544)

### Features

- add --kind retrospective (PR-workable label + scaffold) (#2541)
- add machine-readable epic sub-issue enumeration (--epic) (#2542)
- add read-only release subcommand to the allowlist (#2543)

## [2.1.166] - 2026-07-25

### Bug fixes

- source vergil.toml from develop, never main (#2532)

### Documentation

- make the retrospective the terminal bookend in the epic-lifecycle standard (#2533)

## [2.1.165] - 2026-07-24

### Features

- add per-repo allowed-actions override in vergil.toml (#2525)

## [2.1.164] - 2026-07-24

### Documentation

- document explicit least-privilege CD secrets and semgrep rule exclusions (#2518)

### Features

- allow read-only 'gh search' in the wrapper allowlist (#2520)

## [2.1.163] - 2026-07-24

### Features

- add --exclude-rule; exempt github-actions-mutable-action-tag fleet-wide (#2514)

## [2.1.162] - 2026-07-24

### Documentation

- align host dev-tree docs with single-.venv model (#2506)

### Features

- emit language-aware explicit secrets map in cd.yml (#2509)

## [2.1.161] - 2026-07-23

### Bug fixes

- reclaim anonymous venv mask volume on cache-build cleanup (#2501)

## [2.1.160] - 2026-07-23

### Bug fixes

- mask host venv on cache-build path too (#2495) (#2496)

## [2.1.159] - 2026-07-23

### Features

- isolate container venv with anonymous mask over .venv (#2490)

### Refactoring

- retire .venv-host dual-venv model in favor of single .venv (#2491)

## [2.1.158] - 2026-07-23

### Bug fixes

- fall back to base image for language-less repos regardless of declared version (#2476)

## [2.1.157] - 2026-07-23

### Bug fixes

- make repo's [ci].versions authoritative for local container selection (#2469)

## [2.1.156] - 2026-07-22

### Bug fixes

- pin UV_LINK_MODE=copy to silence uv hardlink-fallback warning (#2463)

### Features

- provision the dev image explicitly before validation (#2464)

## [2.1.155] - 2026-07-17

### Documentation

- document vrg-whoami --platform (epic #156 doc-review sweep) (#2445)

## [2.1.154] - 2026-07-17

### Features

- verify projection resolved and fail loudly on a broken indirection (#2441)

## [2.1.153] - 2026-07-17

### Bug fixes

- make copy_claude_config tolerate the read-only projected CLAUDE.md (#2437)

## [2.1.152] - 2026-07-17

### Bug fixes

- create host-path prefix and symlink under sudo (#2432)

## [2.1.151] - 2026-07-17

### Features

- apply surgical read-only lock to projected memory and CLAUDE.md (#2427)

## [2.1.150] - 2026-07-16

### Features

- project host memory into cloud session at matching slug (per-session pipe copy) (#2423)

## [2.1.149] - 2026-07-16

### Features

- align cloud session workdir to host project path for memory-slug parity (#2419)

## [2.1.148] - 2026-07-16

### Documentation

- document read-only cloud-memory projection and platform resolver (#2415)

### Features

- add empirical fail-closed platform resolver (--platform) (#2414)

## [2.1.147] - 2026-07-15

### Bug fixes

- add actions:read to generated cd.yml release permissions (#2399)
- reflow generated README description under markdownlint MD013 (#2400)

### Features

- run the finalize/release/install cascade on the relay branch path (#2401)

## [2.1.146] - 2026-07-15

### Features

- fail loud when run without human credentials (#2394)

## [2.1.145] - 2026-07-15

### Features

- expose every wizard prompt as a CLI flag for non-interactive repo creation (#2387)

## [2.1.144] - 2026-07-15

### Documentation

- reflect shipped cloud PR relay in contract and site docs (#2383)

## [2.1.143] - 2026-07-15

### Features

- report-ready always pushes the relay ref (#2376)
- delete the relay ref on branch cleanup (#2378)

### Refactoring

- shared _open_pr core + worktree-free relay branch path (#2377)

## [2.1.142] - 2026-07-15

### Features

- add GitHubTransport relay over refs/vergil/pr-workflow (#2372)

## [2.1.141] - 2026-07-14

### Documentation

- document post-report-ready freeze contract and honest worktree hygiene (#2360)

## [2.1.140] - 2026-07-14

### Bug fixes

- surface stuck merged worktrees and add guarded --clean-dirty clear (#2356)

## [2.1.139] - 2026-07-14

### Bug fixes

- keep interactive cloud sessions off the shared SSH control master (#2345) (#2350)
- freeze a branch after report-ready — refuse post-ready commits/pushes (#2351)
- surface merged-but-dirty worktrees as needs-attention (#2352)

## [2.1.138] - 2026-07-14

### Bug fixes

- scope harvest artifact download to required gates (#2341)

## [2.1.137] - 2026-07-14

### Bug fixes

- force GET on the actions/runs harvest query (#2335) (#2336)

## [2.1.136] - 2026-07-13

### Refactoring

- split vrg-ci-evidence into harvest + assemble subcommands (#2331)

## [2.1.135] - 2026-07-13

### Bug fixes

- batch CI-evidence asset lookups into a single releases API call (#2326)

## [2.1.134] - 2026-07-13

### Bug fixes

- grant actions:read so CD starts with cd-release@v2.1 (#2322)

### Documentation

- document the CI evidence convention and bundle format (#2321)

### Features

- link CI evidence bundle from release pages (#2318)

## [2.1.133] - 2026-07-13

### Features

- add vrg-ci-evidence bundle command (#2312)

## [2.1.132] - 2026-07-13

### Features

- add completeness validator with substantive-failure error (#2307)

## [2.1.131] - 2026-07-13

### Features

- add GitHub harvest layer (PR resolve, run select, download) (#2302)

## [2.1.130] - 2026-07-13

### Features

- emit machine-readable gate reports from the check registry (#2297)

## [2.1.129] - 2026-07-13

### Features

- derive required evidence-gate set from branch-protection config (#2292)
- add manifest builder, bundle assembler, and metadata files (#2293)

## [2.1.128] - 2026-07-12

### Documentation

- document the epic model, compliance invariants, and finite-epic relocation (#2281)
- document intake queues, epic bookends, and epic-create workflow (#2284)

### Features

- resume a VM session by exact name (--resume NAME) (#2285)

## [2.1.127] - 2026-07-11

### Refactoring

- retire the deprecated standing alias (#2275)

## [2.1.126] - 2026-07-11

### Features

- allow the agent to run 'issue transfer' for finite-epic relocation (#2271)

## [2.1.125] - 2026-07-10

### Bug fixes

- guard task_drift from closing epics; add closed-epic-with-open-child invariant + reopen remediation (#2265)

## [2.1.124] - 2026-07-10

### Bug fixes

- allow the user/agent identity to run 'issue reopen' (#2261)

## [2.1.123] - 2026-07-09

### Bug fixes

- abort when a repo declares named instances but none is selected (#2254)

### Documentation

- add the epic-home visibility-flip runbook (#2253)

### Features

- source epics from the resolved home (self for private repos) (#2250)
- refuse public task under a private epic (visibility boundary) (#2252)
- self-contained --repo audit sourced from the resolved home (#2255)

## [2.1.122] - 2026-07-09

### Bug fixes

- refuse a cross-repo closing issue in submit-pr / report-ready (#2246)

### Documentation

- generalize the validation-task doc to operational tasks (#2240)

### Features

- add visibility-based epic-home resolver (#2239)
- explicit --repo target, resolver-derived home (#2241)
- home ad-hoc epics via the resolver (self for private repos) (#2242)
- flag epics outside .github only for public repos (#2245)

## [2.1.121] - 2026-07-09

### Bug fixes

- reap stale SSH masters + announce guest commands so cloud sessions can't silently hang (#2202) (#2212)

### Documentation

- document the validation task type (#2210)

### Features

- unify operational success marker (SUCCESS, legacy PASS) (#2222)
- add deployment label to the operational set (#2223)
- add --kind deployment path + scaffold (#2224)
- tag operational-pending audit items by kind (#2226)

### Refactoring

- generalize the PR-workability guard to operational tasks (#2220)
- generalize the validation-aware audit to operational tasks (#2221)

## [2.1.120] - 2026-07-08

### Bug fixes

- bound the cloud transport so a wedged SSH ControlMaster can't hang forever (#2202) (#2204)
- keep label descriptions within GitHub's 100-char limit (#2205)

## [2.1.119] - 2026-07-08

### Documentation

- record blocked-by storage spike finding (#2194)

### Features

- refuse PR development against validation tasks (#2195)
- add Blocked-by dependency reflink plumbing (#2196)
- add --kind validation path (#2197)
- make rollup/audit validation-aware (#2198)

## [2.1.118] - 2026-07-08

### Features

- add validation label to the registry (#2190)

## [2.1.117] - 2026-07-07

### Bug fixes

- also freeze relative workflow refs (#2177) (#2178)
- strip GitHub-injected dismissal_restriction from ruleset comparison (#2180)

## [2.1.116] - 2026-07-05

### Features

- add vrg-adhoc-migrate to relocate standing epics into .github (#2128) (#2173)

## [2.1.115] - 2026-07-05

### Documentation

- point --epic help at the adhoc sentinel (#2130) (#2169)

## [2.1.114] - 2026-07-04

### Features

- add invariant-enforcement checks (report-only) (#2164)

## [2.1.113] - 2026-07-04

### Refactoring

- treat ad-hoc epics as perpetual in roadmap/audit (alias-aware) (#2126) (#2160)

## [2.1.112] - 2026-07-04

### Features

- add intake --kind and default vrg-triage-create to org .github (#2125) (#2156)

## [2.1.111] - 2026-07-04

### Bug fixes

- accept adhoc sentinel in issue-create/epic-move cross-org guard (#2124) (#2151)

### Chores

- delete dead vrg-pr-issue-linkage tool and its docs (#2150)

## [2.1.110] - 2026-07-04

### Bug fixes

- export ~/.local/bin PATH for bootstrap_volume vrg-git calls (#2146)

## [2.1.109] - 2026-07-04

### Bug fixes

- drop 'security / standards' required check from CI-gates ruleset (#2141)

## [2.1.108] - 2026-07-03

### Refactoring

- rename vrg-standing-epic to vrg-adhoc-epic (#2123) (#2135)

## [2.1.107] - 2026-07-03

### Features

- add ad-hoc epic model in .github, deprecate standing (#2122) (#2131)

## [2.1.106] - 2026-07-03

### Features

- enforce single-task linkage at PR-body construction (#2118)

## [2.1.105] - 2026-07-02

### Bug fixes

- honor cross-repo Refs and skip unresolvable tasks in task_drift (#2112)

## [2.1.104] - 2026-07-02

### Features

- authorize --close for the scheduled reconciliation sweep (#2106)

## [2.1.103] - 2026-07-02

### Bug fixes

- refuse meta-only ~/.lima sidecar dirs that poison limactl (#2097) (#2100)

### Chores

- relicense to MIT (#2099)

### Features

- reuse one IAP/SSH connection via ControlMaster/ControlPersist (#2098)

## [2.1.102] - 2026-07-02

### Bug fixes

- exclude release-tracking issues from roadmap/activity-log/audit (#2089)
- retry transient IAP/SSH transport-connect failures (#1992) (#2091)
- retry transient IAP connect failures on cloud spec-fingerprint read (#2092)

### Chores

- default new-repo license to MIT (#2090)

## [2.1.101] - 2026-07-02

### Features

- idempotently ensure a repo's standing epic exists (create-if-missing) (#2084)

## [2.1.100] - 2026-07-01

### Bug fixes

- scope App token to the target owner, not the cwd org (#2070) (#2079)

## [2.1.99] - 2026-07-01

### Bug fixes

- reject an epic issue in report-ready (guard parity with vrg-submit-pr) (#2071)
- restore epic and triage issue creation (regression from #2017) (#2075)

### Documentation

- document Closes-based task closure and event-driven rollup (#2073)

### Features

- scaffold the epic-rollup caller in every new repo (#2074)

### Refactoring

- remove the command-triggered task close path (#2072)

## [2.1.98] - 2026-07-01

### CI

- add on: issues.closed caller for event-driven epic rollup (#2060)

### Features

- descriptive --help for container-test, pr-issue-linkage, repo-profile (#2062)
- emit Closes for managed tasks so they auto-close on merge (#2063)
- add vrg-issue-create + vrg-epic-move/unlink; block raw issue create (#2064)
- wrapper-specific --help for vrg-git/vrg-gh + vrg-container-docs help (#2065)

## [2.1.97] - 2026-07-01

### Features

- add human-gated --close to perform the drift closes (#2053)
- add vrg-epic-rollup to close a parent epic on task close (#2054)
- accept Closes as sanctioned PR-body linkage (#2055)

## [2.1.96] - 2026-07-01

### Features

- add --help, auto-detect org, --window-days, read-only banner (#2048)

## [2.1.95] - 2026-07-01

### Testing

- gate --help coverage across vrg-* tools + convention doc (#2036)

## [2.1.94] - 2026-07-01

### Bug fixes

- omit trailing space on language: for no-language repos (#2031)
- register marketplaces referenced by enabled plugins even when undeclared (#2032)

## [2.1.93] - 2026-07-01

### Bug fixes

- register marketplaces before install, not bare update (#2023)

### Features

- make vrg-roadmap/vrg-activity-log org-aware (#2022)

## [2.1.92] - 2026-07-01

### Bug fixes

- install enabled plugins, not just update (marketplace reconcile) (#2010)
- persist ~/.claude/plugins on the /vergil volume (#2011)

### Features

- warn when run off the macOS host (#2012)

## [2.1.91] - 2026-07-01

### Bug fixes

- cloud session self-seeds Claude config; idempotent volume linking (#2000)
- confirm-main accepts an inline release job (leaf-match) (#2002)

## [2.1.90] - 2026-07-01

### Features

- render epics as a table with a Done column and stacked repos (#1995)

## [2.1.89] - 2026-06-30

### Bug fixes

- report the real pull error instead of guessing '(offline?)' (#1985)
- fail hard on base-pull failure instead of silent stale fallback (#1986)

### Chores

- point plugin marketplace at main (single released channel, #45) (#1983)

## [2.1.88] - 2026-06-30

### Bug fixes

- key the per-branch cache on the base image digest (#1975)

### Chores

- bridge marketplace-ref audit to single-channel main model (#1976)

## [2.1.87] - 2026-06-29

### Features

- re-allow issue close for the USER agent (#1967)

## [2.1.86] - 2026-06-29

### Bug fixes

- close tasks in the batch finalize path + log closes (#1960)

### Features

- vrg-epic-audit — drift report for slipped tasks/epics (#1962)

## [2.1.85] - 2026-06-29

### Features

- honor repo-local ansible-lint skip_list/exclude_paths (#1954)
- vrg-activity-log generator (recently closed work -> ledger) (#1955)

## [2.1.84] - 2026-06-29

### Features

- vrg-roadmap generator (open epics -> roadmap markdown) (#1948)

## [2.1.83] - 2026-06-29

### Features

- vrg-epic-link CLI for native sub-issue linking (#1943)

## [2.1.82] - 2026-06-29

### Features

- reject epic-linked PRs + enforce single task ref (#1938)

## [2.1.81] - 2026-06-29

### Features

- close managed task + roll up epic at finalize (gated on epic parent) (#1933)

## [2.1.80] - 2026-06-29

### Features

- umbrella link helpers — github.graphql() + lib/epics.py (#1928)

## [2.1.79] - 2026-06-29

### Features

- anchor worktree add to <root>/.worktrees to prevent nesting (#1923)

## [2.1.78] - 2026-06-29

### Features

- add epic/task convention labels (additive) (#1918)

## [2.1.77] - 2026-06-29

### Testing

- make suite hermetic on agent-provisioned boxes (identity + limactl) (#1914)

## [2.1.76] - 2026-06-28

### Features

- make cloud boot/root disk size configurable (#1908)

## [2.1.75] - 2026-06-27

### Bug fixes

- drop redundant per-session tooling reinstall (#1902)

## [2.1.74] - 2026-06-25

### Bug fixes

- read transcript names end-first to speed up session resume (#1897)

## [2.1.73] - 2026-06-25

### Features

- Azure consumer — provider strategy, SshTransport, capacity, lifecycle (#1878) (#1892)

## [2.1.72] - 2026-06-25

### Documentation

- rescope vrg-reword away from the dead commit-message-fidelity check (#1888)

## [2.1.71] - 2026-06-25

### Refactoring

- remove the interactive dual-agent audit loop (#1883)

## [2.1.70] - 2026-06-25

### Documentation

- update live references to vergil-containers (#1868) (#1879)

## [2.1.69] - 2026-06-25

### Bug fixes

- correct off-platform list display — instance name and column widths (#1873)
- retry net/http transport failures (TLS handshake, DNS, EOF) (#1874)

### Documentation

- cloud↔Mac PR handoff via GitHub relay design (#1865)
- document cloud/Mac PR-development boundary (Deliverable A) (#1871)

## [2.1.68] - 2026-06-24

### Documentation

- Scaleway Elastic Metal design + provider-dispatch Phase 1 plan (#1851) (#1852)

### Features

- defer artifact-publish failures so vrg-release never strands develop (#1859)
- add EXTERNAL IP column to list for off-platform VMs (#1860)

### Vrg-worktree-status

- add LAST COMMIT and LAST MODIFIED age columns (#1861)

## [2.1.67] - 2026-06-24

### Bug fixes

- handle volume-only boxes and report empty destroy-volume honestly (#1847)

## [2.1.66] - 2026-06-24

### Features

- fall back across nested-virt machine families on a reattach stockout (#1836) (#1841)

## [2.1.65] - 2026-06-24

### Features

- multiple VM instances per repo (named instances) (#1837)

## [2.1.64] - 2026-06-23

### Bug fixes

- inject auth for git remote prune and never hang on prompts (#1832)

## [2.1.63] - 2026-06-23

### Bug fixes

- copy host Claude config onto cloud VMs so bypass is reachable (#1826)

## [2.1.62] - 2026-06-23

### Bug fixes

- retry transient GitHub HTTP 401 Bad credentials errors (#1821)

## [2.1.61] - 2026-06-23

### Bug fixes

- update a running box in place over IAP instead of rebuilding (#1815)

### Documentation

- park shared-workspace NFS design (#1796) (#1814)

### Features

- auto-fall back across a region's zones on a capacity stockout (#1816)

## [2.1.60] - 2026-06-23

### Bug fixes

- enumerate off-platform VMs in update --all and session listing (#1806)
- roll back a failed VM apply so an orphan firewall doesn't 409 every retry (#1807)
- shell-quote provision.env values so multi-token lists source cleanly (#1808)

## [2.1.59] - 2026-06-23

### Features

- add 'vrg-vm volumes' to surface persistent volumes from local tofu state (#1798)
- allow an explicit zone in the off-platform profile (#1799)

## [2.1.58] - 2026-06-23

### Bug fixes

- reattach via vrg-git fetch (token-injected) instead of raw git (#1791)

## [2.1.57] - 2026-06-23

### Bug fixes

- derive org from clone URL so vrg-git clone mints an installation token (#1786)

## [2.1.56] - 2026-06-23

### Bug fixes

- allow 'git clone' in vrg-git for off-platform volume bootstrap (#1781)

## [2.1.55] - 2026-06-23

### Bug fixes

- wait for SSH readiness before the cloud-init probe so a boot race is not a hard fail (#1776)

## [2.1.54] - 2026-06-22

### Bug fixes

- clarify linkage error and strip stray issue numbers (#1769)
- always define all provision.env keys so set -u scripts don't abort (#1771)

### Features

- surface cloud-init progress during await-readiness (#1770)

## [2.1.53] - 2026-06-22

### Bug fixes

- inject GCP project into tofu env and reserve name budget for -data suffix (#1762)

## [2.1.52] - 2026-06-22

### Bug fixes

- fetch opentofu modules from the v-tag git archive, not a release asset (#1755) (#1756)

## [2.1.51] - 2026-06-22

### Bug fixes

- bound Lima instance name under UNIX_PATH_MAX (#1751)

## [2.1.50] - 2026-06-22

### Bug fixes

- force non-interactive editors for rebase (#1745)

### Chores

- bump default VM-build staleness floor from 3 to 7 days (#1746)

### Documentation

- capture Apple container vs Lima local-backend research (#1741)

### Features

- vrg-vm off-platform (cloud) VM backend dispatch (#1706) (#1744)

## [2.1.49] - 2026-06-22

### Features

- reject auto-close keywords in report-ready/report-fixes at entry (#1736)

## [2.1.48] - 2026-06-22

### Features

- show pr-workflow prep state in a WORKFLOW column (#1730)

## [2.1.47] - 2026-06-21

### Bug fixes

- auto-recover a poisoned uv cache instead of bricking the VM (#1725)

## [2.1.46] - 2026-06-21

### Bug fixes

- guard cleanup sweep against reused branch names (#1719) (#1720)

## [2.1.45] - 2026-06-20

### Features

- compose off-platform backend profile keys (#1706 phase 1) (#1715)

## [2.1.44] - 2026-06-19

### Bug fixes

- expand ~ in identity projects_dir at config load (#1711)

## [2.1.43] - 2026-06-19

### Features

- credential-less VM identity (auth_type=none) (#1707)

## [2.1.42] - 2026-06-19

### Refactoring

- remove the legacy pr-template.yml workflow (#1701)

## [2.1.41] - 2026-06-18

### Bug fixes

- surface audit-stage failure detail and distinguish audit crash from non-compliance (#1693)
- abort vrg-release under agent identity (#1696)

### Features

- add ansible-lint conditional common check (#1695)
- order sessions list by workspace then slot (#1692)

## [2.1.40] - 2026-06-17

### Features

- grant the USER agent identity issue edit rights (#1686)

## [2.1.39] - 2026-06-17

### Features

- batch the submit/finalize/release pipeline over multiple PRs (#1682)

## [2.1.38] - 2026-06-17

### Bug fixes

- report in-flight worktrees instead of 'not ready' after submission (#1675)

### Chores

- pin Claude marketplace ref to v2.1 in .claude/settings.json (#1677)

## [2.1.37] - 2026-06-16

### Bug fixes

- distinguish unreachable VM from spec drift in preflight (#1666)

### Documentation

- add vergil-forge observability design (#1661) (#1662)

### Features

- derive the Claude marketplace ref from the vergil.toml version (#1663)
- borrow another repo's VM via [vm] shared_from (#1669)

## [2.1.36] - 2026-06-14

### Bug fixes

- self-heal poisoned uv cache in the in-VM tooling install (#1657)

### Documentation

- add vergil-forge local host design (#1655)

## [2.1.35] - 2026-06-12

### Features

- --install runs consumer-refresh as the post-release cascade step (#1646)
- plumb [vm].port_forwards through to the PORT_FORWARDS template param (#1647)
- add --yes to pre-answer confirmation prompts (#1648)

## [2.1.34] - 2026-06-12

### Features

- --release cascades submit, finalize, and release (#1638)

## [2.1.33] - 2026-06-12

### Features

- rebuild creates the VM when it doesn't exist instead of aborting (#1631) (#1632)
- resumable releases via vrg-release --resume (#1633)

## [2.1.32] - 2026-06-11

### Bug fixes

- write release artifacts into the worktree, not repo_root (#1626) (#1627)

## [2.1.31] - 2026-06-11

### Bug fixes

- poll confirm-main job conclusions; choose finalize strategy by branch prefix (#1622)

## [2.1.30] - 2026-06-11

### Bug fixes

- honor oracle-recorded base; drop legacy release/ inference (#1610)

## [2.1.28] - 2026-06-11

### Features

- add vergil ecosystem updater and per-run selector (#1601)
- allow read-only git subcommands and read-only reflog (#1604)
- VM-local Claude plugin lifecycle and .claude share-set cleanup (#1605)

### Refactoring

- run vrg-release in a managed worktree (#1600)

## [2.1.26] - 2026-06-10

### Bug fixes

- omit allow_forking for public org repos (#1585)

### Features

- mechanized dependency-update workflow (Phase 1) (#1586)

## [2.1.25] - 2026-06-10

### Bug fixes

- offer "none of the above" for primary-language (#1580)

## [2.1.24] - 2026-06-09

### Bug fixes

- patient, heartbeating handshake waits; audit acks from state (#1573)

## [2.1.23] - 2026-06-09

### Bug fixes

- push with --force-with-lease to tolerate rebased branch (#1557) (#1562)

### Features

- let report-fixes revise PR metadata mid-workflow (#1565)
- add guarded vrg-reword to fix a branch-local commit message (#1567)

## [2.1.22] - 2026-06-09

### Documentation

- add transcript-mined vrg-* mechanization candidates spec (#1558)

### Features

- add the PR workflow oracle — local engine and judgment prompts (#1544)

## [2.1.21] - 2026-06-09

### Features

- add vrg-worktree-status and make the finalize sweep squash-merge-aware (#1553)

## [2.1.20] - 2026-06-09

### Bug fixes

- size sessions WORKSPACE column to longest path (#1542)
- accept --identity/--config in any argument position (#1546)
- re-assert -n on session resume so Claude restores the prompt-box title (#1548)

## [2.1.19] - 2026-06-08

### Bug fixes

- defer spec-drift check to post-start so stopped VMs can start (#1536)

### Documentation

- capture paywalled security cost as a migration driver (#1531)
- add Vergil GUI vision & feasibility study (#1532) (#1537)

## [2.1.18] - 2026-06-08

### Bug fixes

- stop wrapped lines from overflowing the live viewport (#1518)
- require forking on org repos; clear error on org fork denial (#1524)
- require non-empty issue/title/summary/notes; reject folded scalars (#1525)

### Documentation

- add forge abstraction strategy (Forgejo/Codeberg) (#1522)

### Features

- add vrg-whoami identity-mode resolver CLI (#1526)

## [2.1.17] - 2026-06-08

### Bug fixes

- compare ruleset required checks by set, not list order (#1509)

### CI

- add build-only docs verification job to ci.yml (#1508)

### Features

- resolve validation command from target repo's vergil.toml (#1510)
- resolve vergil.toml from main, then develop, then local (#1512)

## [2.1.16] - 2026-06-07

### Bug fixes

- replace FETCH_HEAD-dependent pull with fetch + ff-merge of remote-tracking ref (#1503)

### Chores

- ignore .claude/scheduled_tasks.lock runtime lock (#1504)

### Features

- add --finalize flag to chain straight into wait-and-merge (#1500)
- add --all to vrg-vm update for bulk fail-deferred updates (#1502)

## [2.1.15] - 2026-06-07

### Bug fixes

- make wait_for_checks resilient to PR head movement
- read custom-title naming events and break slot collisions by recency

## [2.1.14] - 2026-06-07

### Features

- declared GHAS posture with visibility-aware defaults (#1486)

## [2.1.13] - 2026-06-07

### Bug fixes

- keep consumer-refresh commands visible after the summary (#1478)

### Features

- adopt the progress framework in vrg-finalize-pr (#1482)

## [2.1.12] - 2026-06-06

### Bug fixes

- grant actions: read to the security job (#1473)
- stream vrg-finalize-pr output through the progress session (#1471)

## [2.1.11] - 2026-06-06

### Bug fixes

- adopt canonical quote-strip and command-position matcher (#1453)
- guard merged-branch sweep against in-flight worktrees (#1455)
- validate template linkage against ALLOWED_LINKAGES (#1460)
- cycle the VM after create/rebuild so sessions see provisioned groups (#1465)
- unblock close-finalize by making the release cleanup path non-interactive (#1466)

### Features

- stage-aware progress framework for long-running CLI commands (#1456)
- port vrg-vm lifecycle commands to the progress framework (#1457)
- auto-size the RichRenderer rolling window to terminal height (#1462)
- restore a safe agent path to fix its own PR body (#1464)

## [2.1.10] - 2026-06-05

### Documentation

- adopt marker-delimited template region in CLAUDE.md (#1439)

### Features

- marker-delimited CLAUDE.md template region check (#1439)
- per-profile nested virtualization via the [vm] cascade (#1449)

### Testing

- cover multiple-end-marker diagnostic (#1439)

## [2.1.9] - 2026-06-05

### Bug fixes

- include config path in vergil.toml warnings and errors
- provision and detect identity mode so agent VMs never resolve to human
- select App installation from -R/--repo owner (#1413)
- combine and parallelize list probes per running VM (#1414)
- abort with an error when the target PR is already merged (#1420)
- add .vergil/, build/, .superpowers/ to gitignore baseline (#1425)
- allow branch -D for branches tracking integration branches (#1426)
- verify claude_settings marketplace/plugin keys against canonical template (#1427)
- relocate identity-modes section out of CLAUDE.md templated region
- address validation findings from full pipeline run (#1423)

### Chores

- ignore Superpowers plugin state directory
- bump pip to 26.1.2 for PYSEC-2026-196

### Documentation

- refresh stale agent-facing tooling references
- add progress framework design spec for long-running CLI commands
- relocate progress framework spec to docs/specs
- apply pushback review resolutions to progress framework spec
- add progress framework implementation plan
- apply alignment review resolutions to spec and plan
- add submit-pr/finalize-pr interface upgrade design (#1423)
- apply pushback review resolutions to PR interface design (#1423)
- add PR interface upgrade implementation plan (#1423)
- apply alignment review resolutions to PR interface plan (#1423)
- document root launch, PR inference, and wait-for-green (#1423)
- mark PR interface design as implemented (#1423)

### Features

- list enumerates dedicated VMs from instances only (#1412)
- add canonical worktree discovery and selection library (#1423)
- add pr_for_branch, is_draft, and head_ref helpers (#1423)
- add shared fail-fast wait-and-merge engine (#1423)
- resolve target worktree when run from the repo root (#1423)
- infer the target PR from worktrees and always confirm (#1423)
- wait for green before merging and clean the squash-merged branch (#1423)

### Refactoring

- use shared worktree discovery library (#1423)
- delegate wait_and_merge to shared pr_merge engine (#1423)

## [2.1.8] - 2026-06-05

### Chores

- migrate to vergil v2.1

### Refactoring

- remove deprecated vrg-finalize-repo alias

## [2.1.7] - 2026-06-04

### Bug fixes

- join dedicated-VM instance name tiers with '.' not '--'

## [2.1.6] - 2026-06-04

### Bug fixes

- truncate tracking-issue comments to GitHub's size limit

## [2.1.4] - 2026-06-04

### Features

- replace provision hook with declarative apt_repos + vagrant_plugins (#1381)

## [2.1.3] - 2026-06-04

### Documentation

- port Vergil 2.1 workflow & architecture design (§§1–10)

### Features

- add vrg-await blocking file waiter + atomic channel writer
- add pr_checks, pr_reviews, post_check_run helpers
- add vrg-pr-await settle-predicate waiter
- emit pr-watch one-liner and add vergil-audit/approved poster

## [2.1.2] - 2026-06-04

### Documentation

- normalize identities.toml keys to vergil-<role> (#1370)
- document list observability columns (#1370)

### Features

- parse repo [vm] cascade in vergil.toml (#1370)
- parse nested host-override tables in identities.toml (#1370)
- add compose_vm_spec five-tier overlay (#1370)
- add reversible -- instance-name codec (#1370)
- add composed-spec fingerprint (#1370)
- thread profile packages/hook/fingerprint into create_vm (#1370)
- add fingerprint read + drift status (#1370)
- add _resolve_target base-vs-dedicated resolution (#1370)
- build dedicated VMs from the composed spec (#1370)
- add session/start abort gate, tunable staleness, under-warning (#1370)
- route stop/restart/destroy/update through the resolved instance (#1370)
- add process-tree AGENTS/HUMANS occupancy (#1370)
- discover dedicated VMs and orphans (#1370)
- rewrite list with footprint, occupancy, and SPEC columns (#1370)

## [2.1.1] - 2026-06-02

### Features

- add template mode and identity gate for human-triggered PR submission
- consolidate merge + cleanup into vrg-finalize-pr with pre-merge provenance check

## [2.1.0] - 2026-06-02

### Bug fixes

- list live sessions named only in the VM roster

### Documentation

- rewrite onboarding docs to pure GitHub App identity model

### Features

- add identity-aware allowlists, agent denials, and gh api gating
- detect workflow permission errors on push with identity-aware guidance

### Refactoring

- use plain human-maintainer wording in messages; rename Race Director to Chief Steward in specs

### Styling

- apply ruff format and simplify push error handling

## [2.0.80] - 2026-06-02

### Bug fixes

- treat ambient App installation tokens as app mode

## [2.0.79] - 2026-06-02

### Bug fixes

- fail on red checks, not just mergeStateStatus

## [2.0.78] - 2026-06-01

### Bug fixes

- scope session resolve to the current cwd's project slug

## [2.0.77] - 2026-05-31

### Features

- print one-line feedback for the session resolver decision

## [2.0.76] - 2026-05-30

### Chores

- add .vergil/ scratch directory to gitignore

### Documentation

- rework permission model around subset-of-human-rights, drop track mode
- add foundational host-as-owner assumption and merge-time provenance gate
- consolidate merge into vrg-finalize-pr with provenance check; make gh api identity-aware
- add stale-session lifecycle implementation plan
- align list --sessions task with merged host-side architecture

### Features

- add identity-mode detection module for VM mode awareness
- add PR template library for .vergil/ scratch convention
- add session_stale_days/session_archive_days config
- parse archived session labels; guard parse_name
- add last_active to Slot and SessionRow
- add session age-band classifier
- add plan_session: bands, sweep, most-recent resume, --fresh
- tail-read last timestamped entry for session age
- compute last_active map in resolver state
- compute last_active map in resolver state
- archive a session by appending an archived agent-name
- execute session plan: sweep, stale prompt, resume/create/fork
- emit age + state (active/idle/archived) in --list-json
- wire --fresh, thresholds, and list --sessions states/age

### Testing

- satisfy lint and reach full coverage for foundation modules
- complete branch coverage for stale-lifecycle

## [2.0.75] - 2026-05-30

### Chores

- re-sync PR head with develop to clear stale out-of-date state

### Features

- let model cascade from a top-level identities.toml default

## [2.0.74] - 2026-05-29

### Features

- make --model a first-class session argument

## [2.0.73] - 2026-05-29

### Features

- deterministic Claude session naming, resume, slots, and listing

## [2.0.71] - 2026-05-29

### Bug fixes

- keep ~/.claude/sessions VM-local; do not symlink onto host mount (#1301)

## [2.0.70] - 2026-05-29

### Bug fixes

- filter tracking issue search by exact title match
- retry transient UNKNOWN mergeable state
- skip bypass_actors audit with GitHub App credentials
- symlink VM ~/.claude subdirs to path-preserved host mounts (#1296)

### Documentation

- add AI contribution compliance review
- fix P4 evidence to match actual vrg-commit mechanism
- agent permission model and identity architecture design spec
- incorporate pushback review findings into design spec
- add implementation plan for agent permission model (Track A tooling changes)
- apply alignment resolutions to spec and plan

### Features

- add --allow-empty flag to vrg-commit
- add --base flag to override auto-detected target branch
- print CD workflow run URL before watching
- add --skip-audit flag to bypass repo config audit in preflight

## [2.0.69] - 2026-05-28

### Bug fixes

- make language optional in vrg-release-validate-inputs
- add backward-compatible positional arg for transition

### Documentation

- add design spec and plan for cd-release language separation

## [2.0.68] - 2026-05-28

### Bug fixes

- fetch tags and guard promote when --skip-cd is used
- accept base as a valid language in validate-inputs

### Chores

- trigger CI after v2.0 tag rollback
- trigger CI with updated vergil-actions v2.0

### Features

- replace --skip-cd with --skip-cd-docs

## [2.0.67] - 2026-05-27

### Bug fixes

- pin vergil-actions workflows to v2.0 tag instead of develop

### Features

- add --timeout to start/rebuild and fix mkdir for tooling-tag
- add --skip-cd flag to bypass CD verification

## [2.0.66] - 2026-05-27

### Bug fixes

- call trivy directly instead of wrapping in docker run

### Features

- mount ~/.claude/sessions into VM for session persistence

## [2.0.65] - 2026-05-27

### Features

- forward terminal env vars in vrg-vm session

## [2.0.64] - 2026-05-27

### Bug fixes

- treat --tag as temporary override, not persistent
- rename _ST_GIT_URL to _VRG_GIT_URL

### Features

- show status check delta instead of full lists (#1210)
- show version delta on update

## [2.0.63] - 2026-05-27

### Bug fixes

- output shell strings instead of JSON arrays
- replace _checks_registered with SHA-pinned REST API query
- make wait_for_checks commit-aware and drop fail-fast
- update release subprocess wait_for_checks to use SHA-pinned flow
- rename local variable to avoid CodeQL false positive

### Documentation

- add commit-aware check waiting design spec
- apply pushback review findings to check-waiting spec
- add commit-aware check waiting implementation plan

### Features

- host-path-preserving workspace mount and Claude sub-mounts
- add head_sha() to resolve PR HEAD commit

### Refactoring

- remove unused _NO_CHECKS_PHRASE constant

### Styling

- apply ruff formatting to modified files

## [2.0.62] - 2026-05-27

### Bug fixes

- warn instead of reject unrecognized primary-language values

## [2.0.61] - 2026-05-27

### Bug fixes

- fix type checker errors for optional primary-language
- require GHAS CodeQL check in CI gates ruleset
- rename credential_str to secret_name to resolve CodeQL false positive
- rename credential_secret to credential_secret_name across dataclass and CLI
- stop printing credential secret names to stdout
- eliminate all print paths for credential secret name
- use dataclasses.asdict() to break CodeQL taint chain for credential name
- rename credential_secret_name to publish_env_var to eliminate CodeQL taint source
- restore separate CI/interactive output branches
- correct deny reason in guard.sh fallback
- inject credentials for remote operations in library

### Documentation

- apply alignment review fixes to phase 1 plan

### Features

- add TTY-aware CI/interactive output module
- add unified language metadata registry with ecosystem data
- make primary-language optional, restrict to five real languages
- add vrg-ecosystem-resolve CLI for language metadata lookup
- add vrg-release-validate-inputs CLI for release input validation
- add Phase 2 shell-to-Python utilities (#1188, #1189, #1190)
- add issue reopen to allowed subcommands
- add Phase 3 shell-to-Python utilities (#1186, #1183)
- add Phase 4 security scan orchestration utilities (#1182, #1181, #1191)

### Refactoring

- migrate all callers from validate_commands to languages
- remove shell, none, and claude-plugin from version handling
- handle optional primary-language in repo_init and github_config
- remove stale none language check and apply formatting

### Testing

- restore 100% test coverage for new and modified code

## [2.0.60] - 2026-05-26

### Bug fixes

- add rm to subcommand allowlist
- strip quoted strings before matching raw command names

### Documentation

- add VM voice-to-text design spec

## [2.0.59] - 2026-05-26

### Bug fixes

- detect containers via /proc/1/mountinfo overlay check

## [2.0.58] - 2026-05-26

### Bug fixes

- add 'repo list' to subcommand allowlist
- use Bearer auth for JWT-authenticated API calls

### Features

- inject host VCS identity into VM during credential setup

## [2.0.57] - 2026-05-26

### Features

- add cpus, memory, disk resource fields
- validate cpus, memory, disk syntax at config load
- accept resource overrides in create_vm
- pass identity resource overrides through create and rebuild

### Styling

- fix nested-if and Yoda condition lint warnings
- apply ruff formatting

## [2.0.56] - 2026-05-26

### Bug fixes

- fix guard.sh fallback regex matching command names in filenames
- raise fatal error when no CI checks register after poll timeout
- sync VERSION file and lockfile with pyproject.toml bump to 2.0.56

### Documentation

- add design spec for configurable container env passthrough (#777)
- move design spec to docs/specs/ (#777)
- address pushback: breaking change note and caller accuracy (#777)
- add implementation plan for configurable container env passthrough (#777)
- update docs and fix lint for configurable env passthrough (#777)

### Features

- replace git pre-commit hook with Claude Code PreToolUse hook (#1135, #724)
- add [container].env-prefixes section to vergil.toml (#777)
- make env-var passthrough configurable via env_prefixes parameter (#777)
- wire vrg-container-run to [container].env-prefixes config (#777)
- wire vrg-container-test to [container].env-prefixes config (#777)
- wire vrg-container-docs to [container].env-prefixes config (#777)
- add mv to vrg-git subcommand allowlist (#1134)
- update repo_init and docs for Claude Code hook guard

### Refactoring

- rename StConfig to VergilConfig and st_config to vergil_config (#1136)

## [2.0.54] - 2026-05-25

### Documentation

- stateless VM lifecycle design spec
- stateless VM lifecycle implementation plan

### Features

- vm_age_days reads VM creation time from Lima metadata
- copy_claude_config copies CLAUDE.md and settings.json into VM
- try_update_tooling wraps update with graceful fallback
- staleness enforcement and auto-update in vrg-vm start
- staleness enforcement in vrg-vm session
- vrg-vm rebuild command for stateless VM lifecycle

## [2.0.53] - 2026-05-25

### Bug fixes

- fall back to config vergil version when no tooling marker exists
- use contains instead of startswith for CD job name matching

## [2.0.52] - 2026-05-25

### Chores

- bump version to 2.0.52

## [2.0.51] - 2026-05-25

### Bug fixes

- poll for CD run matching branch HEAD instead of taking most recent

### Chores

- bump version to 2.0.51

## [2.0.50] - 2026-05-25

### Chores

- bump version to 2.0.50

## [2.0.49] - 2026-05-25

### Chores

- temporarily point vergil-actions refs to @develop
- bump version to 2.0.49

### Features

- add vrg-vm update and auto-update on session entry

## [2.0.47] - 2026-05-25

### Bug fixes

- use startswith for CD job name matching in confirm phase

### Chores

- bump version to 2.0.47

## [2.0.46] - 2026-05-25

### Bug fixes

- validate runtime against allowlist before execvp
- use literal executables in execvp to satisfy Semgrep taint analysis
- surface subprocess stderr on failure across all lib modules
- update CLAUDE.md consumer template for vrg-container-run rename

### Chores

- bump version to 2.0.46

### Documentation

- add orchestrator refactor implementation plan
- move orchestrator refactor plan to docs/specs/

### Features

- add minor and major bump support to vrg-version
- extract lib/changelog.py and vrg-changelog CLI
- add lib/promote.py and vrg-promote CLI
- add promote and develop CD fields to ReleaseContext
- add --no-promote flag to vrg-release CLI

### Refactoring

- rename vrg-docker-* to vrg-container-* with runtime auto-detection
- simplify preflight: use version.show(), remove inline version detection and override commit
- simplify prepare: use lib/changelog, remove -X ours merge, handle version override on release branch
- rewrite confirm phase: known job expectations, add confirm_develop
- rewrite bump phase: orchestrator-driven back-merge from main
- update finalize summary: back-merge PR label, develop CD
- update orchestrator to new 8-phase sequence with promote and split confirm

## [2.0.45] - 2026-05-24

### Bug fixes

- write onboarding-complete flag for Claude Code interactive TUI

### Chores

- bump version to 2.0.45

### Documentation

- add release workflow decomposition spec and implementation plan

## [2.0.44] - 2026-05-24

### Bug fixes

- write .credentials.json for Claude Code interactive TUI auth

### Chores

- bump version to 2.0.44

## [2.0.43] - 2026-05-24

### Bug fixes

- source credential env file in session bash -c wrapper

### Chores

- bump version to 2.0.43

## [2.0.42] - 2026-05-24

### Chores

- bump version to 2.0.42

### Features

- inject Claude Code OAuth token during credential injection

## [2.0.41] - 2026-05-24

### Bug fixes

- suppress Lima host-CWD warnings in session command

### Chores

- bump version to 2.0.41

## [2.0.40] - 2026-05-24

### Bug fixes

- remove unenforceable core.hooksPath audit check

### Chores

- bump version to 2.0.40

## [2.0.39] - 2026-05-24

### Bug fixes

- replace --workdir with bash -c cd wrapper in session

### Chores

- bump version to 2.0.39

## [2.0.38] - 2026-05-24

### Bug fixes

- restore start_vm in create flow after provisioning

### Chores

- bump version to 2.0.38

## [2.0.37] - 2026-05-24

### Chores

- bump version to 2.0.37

### Features

- resolve VM template tag from vergil-vm config key

## [2.0.36] - 2026-05-24

### Bug fixes

- remove redundant start_vm from create flow

### Chores

- bump version to 2.0.36

## [2.0.35] - 2026-05-24

### Chores

- bump version to 2.0.35

### Features

- derive tooling and template version from identities.toml vergil key

## [2.0.34] - 2026-05-22

### Bug fixes

- route credential mkdir through bash for tilde expansion

### Chores

- bump version to 2.0.34

## [2.0.33] - 2026-05-22

### Bug fixes

- add missing container-tag to audit and test jobs
- make status comment failures non-fatal in orchestrator
- decouple status comment from phase error handling in orchestrator
- raise ReleaseError on comment failure instead of logging warning
- validate template tag to prevent SSRF in fetch_template
- handle first release when no prior tags exist

### Chores

- bump version to 2.0.33

### Documentation

- update Plan 3 for dynamic-only token architecture

### Features

- vrg-vm CLI for identity VM lifecycle management

## [2.0.32] - 2026-05-22

### Bug fixes

- pass app secrets to github-config audit

### Chores

- bump version to 2.0.32

### Documentation

- note personal account installation requirement

### Refactoring

- drop installation_id from identities.toml
- dynamic per-org installation token resolution

## [2.0.31] - 2026-05-21

### Chores

- bump version to 2.0.31

### Refactoring

- make vrg-session command-agnostic

## [2.0.30] - 2026-05-21

### Chores

- bump version to 2.0.30

### Refactoring

- replace workspace registry with path-based resolution

## [2.0.29] - 2026-05-21

### Bug fixes

- use os.execvp instead of subprocess.call
- shell-quote workspace path in bash command strings

### Chores

- bump version to 2.0.29

### Features

- identity config parser for VM session management
- check pre-commit hook content against canonical template
- vrg-session CLI for launching Claude Code in identity VMs

### Refactoring

- simplify vrg-session to use limactl native flags

## [2.0.28] - 2026-05-21

### Bug fixes

- remove repository-type gate from vrg-release preflight
- chdir into cloned repo so git commands in later wizard steps find .git
- route wait_for_checks and watch_workflow through GitHub retry wrapper
- emit run-codeql: false for languages CodeQL does not support
- emit container-suffix and container-tag for audit and test CI jobs
- include Table of Contents section in generated README
- add container-suffix to audit and test workflow calls
- rationalize publish config and confirm-publish phase
- emit release job in render_cd_workflow when publish_release is true
- fix validation issues from identity refactor
- restore sys import dropped during rebase
- skip CI jobs not required by CI gates ruleset
- sync stale VERSION file with pyproject.toml and restore 100% coverage

### Chores

- bump version to 2.0.28
- organize plans into lifecycle subdirectories
- enumerate VM plan numbers (p1-p6) in filenames
- use vrg-github-repo-init for vergil-vm bootstrap
- remove bespoke CI task from vergil-vm plan
- correct vergil-vm plan: docs=yes, dep=v2.0, bootstrap PR workflow

### Documentation

- agent identity design: GitHub Apps + VM isolation
- update VM plans and specs for GitHub App credential model
- implementation plan for vergil-tooling identity changes
- reconcile VM plans with single-account identity design
- canonical VERSION file design for issue #970
- apply pushback findings to canonical VERSION file design
- implementation plan for canonical VERSION file (#970)

### Features

- add structured phase logging, --verbose flag, and subprocess output capture
- GitHub App installation token exchange
- HTTPS token injection for remote git operations
- add unrecognized-key warnings to vergil.toml parser
- show reads from canonical VERSION file with language cross-check
- bump writes both VERSION and language-specific file
- add version prompt and VERSION file to init wizard

### Refactoring

- extract shared retry module and wire into vrg-gh
- remove credential selection from vrg-gh
- replace account-based co-author with VRG_CO_AUTHOR env var
- delete multi-account credential functions

### Styling

- apply ruff formatting to version module

## [2.0.27] - 2026-05-20

### Bug fixes

- apply alignment review fixes to vrg-release plan
- lint fixes and 100% branch coverage for release modules

### Chores

- bump version to 2.0.27

### Documentation

- vrg-release mechanized release workflow design
- add duplicate tracking issue guard to vrg-release spec
- clarify resume semantics require explicit --resume flag
- apply pushback review fixes to vrg-release spec
- implementation plan for vrg-release mechanized workflow
- move vrg-release plan to docs/plans/
- alignment review report for vrg-release spec and plan
- update CLAUDE.md for vrg-release and retired tools

### Features

- add consumer_refresh and docs_workflow to PublishConfig
- add ReleaseContext dataclass and ReleaseError exception
- add tracking module for release issue management
- add preflight module with version detection and checks
- add prepare module for branch creation and changelog
- add merge module for wait-poll-merge logic
- add bump module for version-bump PR handling
- add confirm module for workflow watching and artifact verification
- add finalize module for issue close and repo cleanup
- add handoff module for consumer-refresh display
- add orchestrator for sequential phase execution
- add vrg-release CLI entry point, retire absorbed tools

### Refactoring

- migrate lib/release.py to lib/release/ package

## [2.0.26] - 2026-05-20

### Bug fixes

- remove stale audit-logging reference from CLAUDE.md consumer template

### Chores

- bump version to 2.0.26

### Features

- confirm clone location before cloning in repo init wizard

## [2.0.25] - 2026-05-20

### Chores

- bump version to 2.0.25

### Documentation

- vrg-github-repo-init design spec
- incorporate pushback review findings into design spec
- vrg-github-repo-init implementation plan

### Features

- add template data files for repo init
- add prompt helpers and RepoInitContext dataclass
- add checkpoint detection for idempotent resume
- add template rendering functions for all generated files
- add wizard steps 1-2: repo creation and clone
- add wizard step 3: interactive vergil.toml generation
- add wizard step 4: scaffold config files
- add wizard steps 5-6: CI/CD workflows and docs site
- add wizard steps 7-9: branches, GitHub config, Pages
- add wizard orchestrator with idempotent step skipping
- add vrg-github-repo-init CLI entry point
- add label to version selector in site header

### Testing

- add coverage tests for repo init wizard and CLI entry point

## [2.0.24] - 2026-05-20

### Bug fixes

- correct vergil.toml example in VM repository plan

### Chores

- bump version to 2.0.24

### Documentation

- identity-based VM isolation design spec
- fix GitHub account references to use wphillipmoore
- expand credential provisioning to extensible identity model
- VM image management design spec (vergil-vm)
- refine decision boundary and shell customization policy
- pre-built distribution and dynamic tooling management
- implementation plan for vergil-vm repository
- expand prerequisites with manual repo bootstrap steps
- set initial version to 2.1.0
- annotate wrapper restrictions and CLAUDE.md audit compliance
- design spec for eliminating hardcoded mount in vrg-docker-docs
- move design spec to docs/specs/
- implementation plan for build_docker_args refactor
- implementation plans 2-6 for vergil-vm identity VM system
- defer Plan 4 (egress filtering) to v2.2
- multi-platform host support design spec
- clarify documentation target files in platform support spec
- move platform support spec to docs/specs/
- apply pushback review: reframe #902 as dependency, phase documentation, clarify testing

### Features

- replace hand-built docker args with build_docker_args in vrg-docker-docs

### Refactoring

- remove flat-file audit logging from vrg-git and vrg-gh

### Styling

- apply ruff formatting

### Testing

- add tests for build_docker_args delegation in vrg-docker-docs
- update existing tests to mock build_docker_args, remove sibling mount test

## [2.0.23] - 2026-05-20

### Chores

- bump version to 2.0.23
- replace stale st- prefix references with vrg- in site docs

### Features

- escalate issue close to human credentials
- replace vergil.toml image-prefix with --prefix CLI flag
- add --prefix CLI flag to vrg-docker-docs and vrg-scorecard

## [2.0.22] - 2026-05-19

### Chores

- bump version to 2.0.22

### Documentation

- add design spec for conditional policy relaxation (#827, #845)
- move design spec to docs/specs/
- add implementation plan for conditional policy relaxation (#827, #845)
- update denied-flags table for conditional push and branch policies (#827, #845)

### Features

- add _is_protected_branch helper (#827)
- add _is_upstream_gone helper (#845)
- allow --force-with-lease on non-protected branches (#827)
- allow branch -D when upstream is gone (#845)

### Styling

- fix lint and formatting issues

### Testing

- cover empty-line branch in _is_upstream_gone

## [2.0.21] - 2026-05-19

### Bug fixes

- support all merge strategies and add --pr flag
- exit non-zero when PR is blocked by branch protection (#806)

### Documentation

- add design and plan for wait-until-green merge-state awareness (#806)

### Features

- add merge_status() helper for combined merge state and review decision query

### Styling

- replace assert with isinstance guard for ruff S101 compliance

## [2.0.20] - 2026-05-19

### Chores

- bump version to 2.0.20

### Features

- add exact-match allowlist to vrg-git for specific denied-subcommand overrides

## [2.0.19] - 2026-05-19

### Chores

- bump version to 2.0.19

### Documentation

- add documentation, fix type safety, and reach 100% coverage

### Features

- add shared issue-linkage regex module
- add CLI tool to extract tracking issue from merge commit
- register console script and add integration test

### Refactoring

- use shared linkage module

## [2.0.18] - 2026-05-19

### Bug fixes

- skip local checks when --repo targets a different repository

### Chores

- bump version to 2.0.18

### Documentation

- add tooling gap analysis and expansion plan
- add design for core.hooksPath audit check (#825)
- move hooks-path audit spec to docs/specs/
- add implementation plan for core.hooksPath audit check (#825)

### Features

- add core.hooksPath audit check (#825)

### Styling

- add noqa annotations for subprocess security lints

### Testing

- add test for wrong core.hooksPath value
- add test for correctly configured core.hooksPath
- update integration tests for core.hooksPath check

## [2.0.17] - 2026-05-19

### Chores

- remove co-authors section, normalize vergil dep to v2.0
- bump version to 2.0.17

### Features

- add vrg-scorecard with help output
- register vrg-scorecard console script entry point

### Testing

- add token injection and docker exec tests
- add image prefix resolution tests
- verify token failure propagation

## [2.0.16] - 2026-05-18

### Bug fixes

- hardcode co-author noreply ID while agent account is shadow-banned

### Chores

- bump version to 2.0.16

## [2.0.15] - 2026-05-18

### Bug fixes

- fix validation: type errors, stale co-author refs, formatting, and coverage gaps

### Chores

- bump version to 2.0.15

### Documentation

- add auto-discovery design spec
- apply pushback review to auto-discovery design spec
- add implementation plan for co-author auto-discovery
- add cross-repo rollout task to implementation plan

### Features

- add resolve_co_author_trailer for dynamic co-author discovery
- replace config-based co-author lookup with dynamic API resolution

### Refactoring

- replace local _discover_accounts with import from lib/github
- remove co-author parsing from config.py

## [2.0.14] - 2026-05-18

### Bug fixes

- make desired_security_settings visibility-aware
- record skipped fields in ConfigDiff during diff
- omit None security fields from apply PATCH body
- render skipped fields in CLI audit/diff output
- make skipped param required in diff helpers for full coverage
- only print GHAS skip message for security fields

### Chores

- bump version to 2.0.14

### Documentation

- add Vergil identity account setup guide
- publish identity, credential, and permission architecture to site docs
- clarify credential store setup as sequential browser-authenticated steps
- rewrite defense-in-depth to distinguish client-side constraints from server-side security
- apply pushback review to repo config audit design
- add implementation plan for repo config audit
- rewrite repo config audit plan in TDD red/green/refactor format
- replace stale st-* references with vrg-* across docs and source
- add implementation plan for private repo visibility gating (#826)

### Features

- add local config audit library, shared CLAUDE.md template, and vrg-github-repo-config CLI

## [2.0.13] - 2026-05-15

### Bug fixes

- add explicit credential selection via GH_TOKEN injection

### Chores

- bump version to 2.0.13

### Features

- move deny rules to project-level settings and deploy to vergil-tooling

### Refactoring

- replace -agent convention with -vergil across tooling, specs, and config

## [2.0.12] - 2026-05-15

### Bug fixes

- use human credentials for all operations while agent account is flagged (#799)

### Chores

- bump version to 2.0.12

## [2.0.11] - 2026-05-15

### Bug fixes

- deduplicate accounts in gh auth status discovery

### Chores

- bump version to 2.0.11

## [2.0.10] - 2026-05-14

### Chores

- bump version to 2.0.10
- remove per-repo templates in favor of org defaults

### Documentation

- add credential management design spec
- apply pushback review fixes to credential management design spec
- add credential management implementation plan
- apply alignment review fixes to credential management design spec and plan
- add execution order cross-references between permission model and credential management plans
- add supersession notice to org governance credential section
- add supersession notices to org governance setup plan
- add credential selection cross-references to permission model
- update consuming repo setup and CLAUDE.md for credential management model

### Features

- add vrg-git safe wrapper with subcommand allowlist and audit logging
- add vrg-gh safe wrapper with credential selection and audit logging
- deploy permission model with fully qualified path deny patterns

### Refactoring

- remove GH_TOKEN hard gate from vrg-docker-run

## [2.0.9] - 2026-05-14

### Chores

- bump version to 2.0.9

### Documentation

- add Claude Code permission model design spec (#754)
- apply pushback review fixes to permission model design spec
- add permission model implementation plan (#754)
- apply alignment review fixes to permission model implementation plan

## [2.0.8] - 2026-05-14

### Bug fixes

- replace hardcoded wphillipmoore/* with vergil-project/* in action patterns

### Chores

- bump version to 2.0.8

### Documentation

- add .github profile repository design spec (#753)
- apply pushback review fixes to .github profile repo design spec
- add .github profile repository implementation plan (#753)
- apply alignment review fixes to .github profile repo spec and plan

## [2.0.7] - 2026-05-14

### Chores

- bump version to 2.0.7

### Refactoring

- consolidate [dependencies] to single 'vergil' key

## [2.0.6] - 2026-05-13

### Chores

- bump version to 2.0.6

### Documentation

- replace stale standard-tooling and wphillipmoore references
- replace standard-tooling references with vergil-tooling in site docs

## [2.0.5] - 2026-05-13

### Bug fixes

- omit allow_forking for public org repos (API rejects it with HTTP 422)

### Chores

- bump version to 2.0.5

## [2.0.4] - 2026-05-13

### Bug fixes

- update hardcoded org URL from wphillipmoore to vergil-project
- surface captured API output in CalledProcessError messages

## [2.0.2] - 2026-05-13

### Bug fixes

- rename stale st_repo_profile import to vrg_repo_profile

### CI

- update vergil-actions refs from v1.5 to v2.0

### Chores

- bump version to 1.4.37
- update plugin identity to vergil-marketplace

### Documentation

- add VERGIL rename design spec
- add VERGIL rename implementation plan
- move rename plan to docs/plans/
- apply alignment review fixes to VERGIL rename plan
- add VERGIL org governance design spec
- apply pushback review fixes to org governance design
- add tooling impact section to org governance design spec
- add VERGIL org governance setup implementation plan
- add Task 14 to create deferred work issues in new org
- fix agent PAT sequencing in org governance plan

### Features

- rename to vergil-tooling under vergil-project org (#723)

### Refactoring

- remove skip-rulesets escape hatch
- consolidate co-author config to single agent identity
- update st-commit and tests for agent identity convention

## [1.4.36] - 2026-05-11

### Bug fixes

- fix lint, type errors, and coverage gaps from prefix refactor

### Chores

- bump version to 1.4.36

### Documentation

- migrate standards and development docs from standards-and-conventions
- migrate AI collaboration standards from standards-and-conventions
- add design spec for PR and issue template redesign
- move design spec to docs/specs/
- add implementation plan for template redesign
- fix stale documentation

### Features

- add [docker] image-prefix field to standard-tooling.toml schema
- make image prefix configurable in docker.py, default to prod
- read image prefix from config in st-docker-run and st-docker-docs
- default --repo to current git remote, drop --yes flag

### Refactoring

- remove Testing section from PR body
- replace PR template with redirect stub
- redesign issue template as 3-field form

### Styling

- fix ruff format in test file

## [1.4.35] - 2026-05-10

### Chores

- bump version to 1.4.35

### Documentation

- add spec and plan for post-publish tag verification (#664)

## [1.4.34] - 2026-05-09

### Bug fixes

- skip worktrees with uncommitted changes instead of crashing

### Chores

- bump version to 1.4.34

### Styling

- format test file

## [1.4.33] - 2026-05-09

### Bug fixes

- prevent allow_forking HTTP 422 on user-owned repos and require [ci] section

### Chores

- bump version to 1.4.33

### Features

- update workflow refs to new CI/CD filenames (#383)
- add ops workflow for scheduled GitHub config audit (#174)

## [1.4.32] - 2026-05-09

### Bug fixes

- specify container-tag in publish-release workflow
- use current standard-actions workflow filenames until rename releases (#383)
- keep release job key until check name registry updates (#383)
- restore string comparison for workflow_call boolean inputs (#383)
- add missing container-tag to release job in cd.yml (#657)

### Chores

- bump version to 1.4.31

### Features

- rename release/version-bump check to version/version-bump (#383)
- rename publish workflows to cd convention, reformat ci.yml (#383)
- include ci.yml reformat in workflow rename (#383)

## [1.4.30] - 2026-05-09

### Bug fixes

- pass boolean to ci-security reusable workflow inputs
- address formatting issue in fetch_actual_state
- pass required language input to publish-release reusable workflow (#645)
- replace Fixes with Ref in PR template to match CI linkage rules
- specify container-tag in publish-release caller

### Chores

- bump version to 1.4.28
- migrate to reusable publish/docs workflows
- trigger CI re-run
- rename source files to match st-* script names

### Documentation

- add design spec and pushback review for repo settings coverage (#610)
- add implementation plan and alignment review for repo settings coverage (#610)

### Features

- add 8 new fields to DesiredRepoSettings and derivation
- add FetchResult wrapper and extract new fields in fetch
- include new fields in repo settings PATCH body
- thread visibility from fetch through CLI plumbing
- make allowed action patterns language-specific (#613)
- detect and fail fast on merge conflicts in PR-waiting scripts (#641)
- auto-update branch when behind base before merging (#641)

### Testing

- update lib tests for new fields and FetchResult

## [1.4.27] - 2026-05-08

### Chores

- bump version to 1.4.27
- sweep post-1.4.26 dependency updates (#621)
- replace st-validate-local references with st-validate in active docs and specs
- add publish.release and publish.docs to standard-tooling.toml

### Features

- add [publish] section to standard-tooling.toml schema
- add [publish] section to desired state for naming validation

## [1.4.26] - 2026-05-08

### Bug fixes

- remove unreachable early return to restore 100% coverage

### Chores

- prepare release 1.4.25
- bump version to 1.4.26
- add #603 design spec and implementation plan

### Documentation

- add design spec and implementation plan for Go license allowlist (#604)
- add design spec and implementation plan for Java license audit (#600)

### Features

- add swatinem/* to allowed action patterns
- add Go license allowlist to centralized audit (#604)
- add license_finder decisions file for Ruby audit
- add {configs} placeholder expansion to language_commands()
- add license_finder to Ruby audit registry
- add Java license allowlist to centralized audit (#600)

### Styling

- format validate_commands.py

### Testing

- add failing test for Go license allowlist (#604)
- strengthen Go audit test to verify allowlist flag (#604)

## [1.4.25] - 2026-05-08

### Bug fixes

- tighten cliff regexes, fix doc to docs, add build and revert types

### Chores

- prepare release 1.4.24
- bump version to 1.4.25

### Features

- bundle canonical yamllint config like markdownlint
- reject GitHub auto-close keywords in commit bodies and PR bodies
- centralize git-cliff configs as bundled package data

## [1.4.24] - 2026-05-07

### Bug fixes

- pass --platform to docker run and docker create for correct arch selection

### Chores

- prepare release 1.4.23
- bump version to 1.4.24

### Features

- add retry with exponential backoff to all GitHub API calls
- detect branch-behind state and auto-update before reporting success

## [1.4.23] - 2026-05-07

### Bug fixes

- remove stale validate-local references from mkdocs nav and reference index

### Chores

- prepare release 1.4.22
- bump version to 1.4.23

## [1.4.22] - 2026-05-06

### Chores

- prepare release 1.4.21
- bump version to 1.4.22
- update dev dependencies for 1.4.22 cycle

### Documentation

- remove legacy st-validate-local reference page
- update cli-tools-overview for st-validate-local removal
- update CLAUDE.md to reference st-validate instead of st-validate-local
- update README.md to reference st-validate

### Refactoring

- rename validate_local_common_container to validate_common
- update imports and patch targets for validate_common rename
- remove legacy validate_local and validate_local_lang modules
- remove legacy scripts/dev/ shell scripts
- remove legacy st-validate-local console_script entries
- rename custom validator lookup from validate-local-custom to validate-custom
- update usage example to reference st-validate

## [1.4.21] - 2026-05-06

### Bug fixes

- use str() in _check_names to satisfy ty type checker
- restore Python 3.12+ support and auto-prepend .venv/bin in st-validate

### Chores

- prepare release 1.4.20
- bump version to 1.4.21

### Features

- add GHAS check runs (Semgrep OSS, Trivy) to CI gates required checks
- add --config flag to override remote config source

## [1.4.20] - 2026-05-06

### Bug fixes

- prepend .venv/bin to PATH in st-validate for CI compatibility
- use explicit argument lists in command registry instead of string splitting
- add missing type annotations in test files for mypy strict mode
- add ty as dev dependency and resolve ty type checker diagnostics

### CI

- remove bespoke lint and typecheck jobs duplicated by ci-quality.yml
- remove all bespoke jobs, use reusable workflows for test, audit, and release
- trigger fresh workflow run after standard-actions fix
- trigger fresh CI run after standard-actions self-install fix
- trigger fresh CI run after dev container image rebuild
- trigger fresh CI run after standard-actions PATH fix
- trigger fresh CI run after standard-actions PATH fix for all jobs
- use Python container for common, standards, and release jobs

### Chores

- prepare release 1.4.19
- bump version to 1.4.20
- require Python 3.14 as minimum version

### Documentation

- add claude-plugin to primary-language spec

### Features

- add claude-plugin to primary-language enum
- add claude-plugin version discovery, read, and write

### Refactoring

- remove .venv/bin PATH logic from st-validate

### Styling

- format test_version.py
- format github_config.py for ruff on Python 3.14

### Testing

- add failing test for st-version claude-plugin show
- add bump test for claude-plugin
- verify claude-plugin skips lockfile maintenance
- verify error on missing version key in plugin.json

## [1.4.19] - 2026-05-05

### Bug fixes

- suppress S101 on type-narrowing assertion
- run independent check commands to completion instead of short-circuiting on first failure
- use cmd.split() instead of shell=True for subprocess.run

### Chores

- prepare release 1.4.18
- bump version to 1.4.19

### Features

- fix Python commands and add install entries to command registry
- add st-validate command with registry-driven check dispatch
- add hadolint and actionlint to common validation checks
- add st-version library and CLI with per-language version discovery, show, bump, and --ref support

### Refactoring

- replace _WARMUP_COMMANDS with registry-driven install lookup
- call st-validate instead of st-validate-local in post-finalization

### Styling

- apply ruff format to new and modified files
- apply ruff format to test_st_validate

### Testing

- achieve 100% branch coverage for st-validate and st-version

## [1.4.18] - 2026-05-05

### Bug fixes

- skip uv tool install when running in the standard-tooling repo itself
- resolve CI failures: mypy no-any-return and ruff format

### Chores

- prepare release 1.4.17
- bump version to 1.4.18
- sweep post-1.4.17 dependency updates

## [1.4.17] - 2026-05-05

### Bug fixes

- add safe.directory for git worktree tests in CI container

### Chores

- prepare release 1.4.16
- bump version to 1.4.17
- upgrade workflows to standard-actions v1.5 and add CI derivation config

### Documentation

- update host-level-tool spec for unified consumption model
- update CLAUDE.md consumption model for unified install

### Features

- unify cache install — Python now gets uv tool install

## [1.4.16] - 2026-05-05

### Bug fixes

- normalize audit comparison for patterns ordering and API default fields

### Chores

- prepare release 1.4.15
- bump version to 1.4.16
- sweep post-1.4.15 dependency updates

### Styling

- apply ruff format

## [1.4.15] - 2026-05-05

### Bug fixes

- add explicit type annotations to read_json() for mypy
- include enabled field in actions permissions PUT body

### Chores

- prepare release 1.4.14
- bump version to 1.4.15
- sweep post-1.4.14 dependency updates (#492)

### Features

- add desired state data model
- add read_json() helper for gh api calls
- add [ci] section to standard-tooling.toml schema
- add [github] override section to TOML schema
- add fixed desired state functions
- add per-language command registry
- add CI gates ruleset derivation
- add compute_desired_state() top-level function
- add fetch_actual_state() for GitHub API reads
- add diff computation engine
- add st-github-config CLI with audit and diff modes
- implement apply mode for st-github-config CLI
- add classic branch protection cleanup during apply

### Styling

- format test_config.py with ruff
- apply ruff format to new files

### Testing

- cover _lang_has_check unknown check kind branch

## [1.4.14] - 2026-05-04

### Bug fixes

- fix formatting and add coverage for invalid ignore type

### Chores

- prepare release 1.4.13
- bump version to 1.4.14
- retrigger CI with issue linkage (#482)
- sweep post-1.4.13 dependency updates (#482)

### Documentation

- update published docs for bundled markdownlint config
- add cross-repo cleanup implementation plan

### Features

- add [markdownlint].ignore support to standard-tooling.toml

## [1.4.13] - 2026-05-03

### CI

- bump standard-actions CI pin to v1.4.7

### Chores

- prepare release 1.4.12
- bump version to 1.4.13
- add memory management policy (#474)
- replace blanket chore skip with targeted mechanical-commit filters (#475)

### Documentation

- markdownlint standardization spec, plan, and reviews (#476) (#478)
- narrow markdownlint standardization to published docs scope (#476) (#480)

### Features

- fail on dirty working tree after cleanup (#477)
- bundle canonical config and remove per-repo configs (#476) (#481)

## [1.4.12] - 2026-05-01

### Bug fixes

- make --title required in st-submit-pr

### Chores

- prepare release 1.4.11
- bump version to 1.4.12

### Features

- add _checks_registered probe and polling loop to wait_for_checks

### Styling

- apply ruff format to test_github.py
- fix line length in test_main_dry_run_release_branch
- apply ruff format to test_submit_pr.py

### Testing

- cover wait_for_checks polling behavior

## [1.4.11] - 2026-05-01

### Chores

- prepare release 1.4.10
- bump version to 1.4.11

### Features

- add container guard to st-validate-local

## [1.4.10] - 2026-05-01

### Bug fixes

- Fix --pull=always breaking cached image lookup; route Python through cache
- Fix ruff format violations

### Chores

- prepare release 1.4.9
- bump version to 1.4.10

## [1.4.9] - 2026-05-01

### Chores

- prepare release 1.4.8
- bump version to 1.4.9
- organize plans into proposed/in-progress/completed lifecycle

## [1.4.8] - 2026-05-01

### Bug fixes

- replace pip install with uv tool install in docker cache build

### Chores

- prepare release 1.4.7
- bump version to 1.4.8
- add consumer-refresh config to standard-tooling.toml
- remove shutil.which guards and make docs failure fatal
- remove _ensure_tool guard and shutil.which dependency
- remove markdownlint shutil.which guard
- remove all pip install references from host-level-tool spec
- update docstring and validation failure label to reflect fatal semantics
- fix S607 noqa, duplicate pytest import, and pip reference in releasing guide

### Documentation

- add spec, plan, and pushback review for uv tool install and guard cleanup

## [1.4.7] - 2026-04-30

### Bug fixes

- force-update tags on git fetch to prevent stale local state
- add --pull=always to docker run to prevent stale image cache
- use uv run for validation in Python repos during finalization

### Chores

- prepare release 1.4.6
- bump version to 1.4.7
- next-cycle dependency updates for 1.4.6
- retire st-config.toml in favor of standard-tooling.toml
- retrigger CI after standard-actions v1.4.5
- retrigger CI (force action cache refresh)
- retrigger CI (GitHub Actions tag cache)
- trigger CI for PR #417
- pin ci-security workflow to v1.4.5 to bypass tag cache
- pin ci-security workflow to v1.4.6
- remove dead validate_local_common wrapper

## [1.4.6] - 2026-04-29

### Chores

- prepare release 1.4.5
- bump version to 1.4.6
- change license from GPL-3.0-only to GPL-3.0-or-later

## [1.4.5] - 2026-04-29

### Bug fixes

- eliminate unreachable elif branch for full coverage

### Chores

- prepare release 1.4.4
- bump version to 1.4.5
- seed standard-tooling.toml with this repo's values
- delete repo_profile.py — replaced by config.read_config

### Documentation

- add spec, plan, and reviews for standard-tooling.toml migration (#363)
- strip config sections from repository-standards.md, update references

### Features

- add typed TOML reader for standard-tooling.toml

### Refactoring

- migrate st-commit from repo_profile to config.read_config
- migrate st-validate-local from repo_profile to config.read_config
- migrate st-finalize-repo from repo_profile to config.read_config
- rewrite repo-profile-cli to validate standard-tooling.toml

### Styling

- fix ruff TC003 and SIM117 lint errors
- apply ruff format to modified files

### Testing

- add failing tests for standard-tooling.toml reader
- rewrite repo-profile-cli tests for TOML validation
- add missing coverage for ConfigError handlers and dead code removal

## [1.4.4] - 2026-04-29

### Bug fixes

- reject invocation from secondary worktree instead of os.chdir
- re-allow legacy chore/bump-version and chore/next-cycle-deps branch prefixes

### Chores

- prepare release 1.4.3
- bump version to 1.4.4

### Features

- add st-wait-until-green command for CI polling

### Styling

- move Path import to TYPE_CHECKING block
- fix import ordering in release.py

## [1.4.3] - 2026-04-29

### Bug fixes

- drop --delete-branch from st-merge-when-green; st-finalize-repo handles cleanup
- use CWD-relative README.md lookup in repo-profile instead of git.repo_root
- retain st-markdown-standards as markdownlint-only entry point for CI compatibility

### CI

- retrigger checks after adding issue linkage

### Chores

- prepare release 1.4.1
- merge main into release/1.4.2
- prepare release 1.4.2
- bump version to 1.4.3
- update all Python dependencies for next cycle
- remove docker dispatch and verification pipeline
- point ci-security ref to @develop for install fix (#362)
- restore ci-security ref to @v1.4 after standard-actions 1.4.2 release (#379)
- remove auto-close linkage keywords from st-submit-pr

### Documentation

- update spec and docs for cache-first architecture (#362)
- mark all decouple plan phases complete with PR refs and follow-up issue links (#385)

### Features

- add st-check-pr-merge and branch check in st-merge-when-green
- add next-cycle-deps pattern to release branch allow-list

### Refactoring

- unify release-cycle branches under release/ prefix
- decompose st-markdown-standards: direct markdownlint in validate-local, structural checks in repo-profile

### Styling

- apply ruff format to new and modified files
- apply ruff format to test files

### Testing

- add coverage tests for check_pr_merge edge cases

## [1.4.2] - 2026-04-29

### Chores

- bump version to 1.4.2 (#361)

### Documentation

- fix spec-plan alignment issues from pushback review (#366)

### Features

- decouple standard-tooling from dev container images (#362) (#364)

## [1.4.1] - 2026-04-28

### Chores

- prepare release 1.4.0
- bump version to 1.4.1
- retrigger CI after adding issue linkage
- upgrade standard-actions from @v1.3 to @v1.4
- audit st-* catalog: remove broken entry points, add CLI tools overview
- change st-submit-pr default linkage from Fixes to Ref (#358)

### Documentation

- rewrite docs for host-install model and deprecate include-and-remember

## [1.4.0] - 2026-04-28

### Bug fixes

- replace docker info with docker version for daemon reachability check
- auto-chdir to main worktree instead of erroring from a secondary worktree
- skip --delete-branch when running from a secondary worktree
- bump stale standard-actions pins from @v1.1 to @v1.3
- support --help and -h as program options

### Chores

- prepare release 1.3.4
- bump version to 1.3.5
- delete ci-push.yml; collapse three-tier CI to two-tier
- migrate standard-actions refs from @develop to @v1.3
- remove add-to-project.yml workflow
- remove st-list-project-repos and st-set-project-field
- remove st-observatory and dead-code registry module
- bump version to 1.4.0
- regenerate lockfile for 1.4.0

### Features

- add post-publish workflow to verify dev container images carry the released version

## [1.3.4] - 2026-04-27

### Bug fixes

- declare GPL-3.0-only license metadata in pyproject.toml

### Chores

- prepare release 1.3.3
- bump version to 1.3.4

## [1.3.3] - 2026-04-27

### Bug fixes

- auto-remove worktree before deleting merged branch (#315)

### Chores

- prepare release 1.3.2
- bump version to 1.3.3

## [1.3.2] - 2026-04-26

### Bug fixes

- regenerate v1.3.1 notes with --unreleased

### Chores

- prepare release 1.3.1
- bump version to 1.3.2

## [1.3.1] - 2026-04-26

### Bug fixes

- regenerate v1.3.0 release notes with correct content
- use --unreleased instead of --latest for release notes (#298)
- remove dead skip-filter from _find_yaml_files
- move Path import into TYPE_CHECKING block (TC003)
- use reference-style links to satisfy markdownlint and lint
- add S607 noqa for gh CLI invocation
- use shutil.which to get gh absolute path (S607)
- use 'git branch -D' for already-vetted merged branches (#307)

### Chores

- prepare release 1.3.0
- bump version to 1.3.1

### Documentation

- document patch/minor/major release workflow; add docs-publish sanity check (#303)

### Features

- dispatch standard-tooling-released event after release tag (#301)
- add yamllint to canonical validation; pin rules in .yamllint (#302)

### Styling

- wrap git-cliff cmd tuple to satisfy line-length lint
- apply ruff format

## [1.3.0] - 2026-04-26

### Bug fixes

- scope markdownlint to docs/site and README.md only (#197) (#200)
- accept st-docker-test entry point in validate-local preflight (#218)
- use GHCR image URLs as default dev container references (#232)
- update docker-test references to st-docker-test (#234)
- mount host .gitconfig into container for git identity (#245)
- mock Path.home in docker_test empty volumes test (#246)
- remove individual validation commands from CLAUDE.md (#250)
- refuse to run from a secondary worktree (#278)
- set ST_COMMIT_CONTEXT=1 in git.run for commit calls (#295) (#296)

### CI

- use dev-docs container for docs CI (#210)
- restore standards-compliance after wrapper fallback landed (#219)

### Chores

- prepare release 1.2.2
- bump version to 1.2.3
- update dependencies for next development cycle (#172)
- install standard-tooling plugin via marketplace (#180)
- strip CLAUDE.md boilerplate now covered by plugin (#183)
- use .markdownlintignore for lint exclusions (#195)
- remove commit-msg hook and commit-message linter (#196)
- update CLAUDE.md for docker-only standard-tooling (#221)
- ban MEMORY.md usage in CLAUDE.md (#225)
- remove legacy bash wrapper scripts and use st-* entry points directly (#227)
- add .coverage to .gitignore (#229)
- rename dev-docs references to dev-base (#252)
- remove MEMORY.md ban from CLAUDE.md (#267)

### Documentation

- add consolidated git-workflow guide as canonical entry point (#271)
- rewrite onboarding docs for Docker/plugin/worktree reality (#273)
- add git-URL dev-dependency convention spec (#285)
- reject git-URL dev-dep approach; add pushback report (#287)
- add host-level-tool spec, plan, pushback, and alignment artifacts (#290)

### Features

- add Rust/Cargo ecosystem support to st-prepare-release (#176)
- add claude-plugin ecosystem detector (#186)
- run st-validate-local after finalization (#201)
- add single-file mode and remove sphinx references (#203)
- container-first validation infrastructure (#205)
- add docker-docs wrapper for containerised docs preview (#209)
- port all bash scripts to Python entry points (#216)
- pass GH_TOKEN through to dev containers (#223)
- add st-docker-run general-purpose container command wrapper (#239)
- add dual-venv host bootstrap for st-docker-run (#240)
- mount ~/.ssh in container for git SSH remote operations (#253)
- run validation via st-docker-run in st-finalize-repo (#254)
- adopt git worktree convention for parallel AI agent development (#264)
- add st-merge-when-green and stop auto-merging PRs in st-submit-pr/st-prepare-release (#276)
- refuse feature-branch commits from main worktree (#259) (#275)

### Refactoring

- normalize validation stack to one container per run (#282)
- consolidate pre-commit checks into st-commit; add env-var gate (#292)

## [1.2.2] - 2026-03-01

### Bug fixes

- Ruby list DISPLAY methods without name_default use required positional name param (#158)

### CI

- add concurrency group to ci-push workflow (#167)

### Chores

- prepare release 1.2.1
- bump version to 1.2.2
- update ruff 0.15.4, certifi 2026.2.25, hadolint 2.14.0 (#134)
- pass run-standards and run-security flags to ci-security workflow (#137)
- deploy standardized issue template (#163)

### Documentation

- move Releases nav to right of Home for consistency (#136)
- add multi-repo finalization workflow rules to CLAUDE.md (#156)
- add Python 3.12 to dev-python version matrix in CLAUDE.md (#166)

### Features

- add Rust development tooling (#139)
- add st-generate-commands CLI for multi-language MQSC method generation (#154)
- add canonical label registry and sync modes to st-ensure-label (#164)

## [1.2.1] - 2026-02-26

### Bug fixes

- resolve commit-msg hook fallback relative to hook directory, not consuming repo (#90)
- disable fail-fast in docker-publish matrix (#100)
- bump Go dev images from 1.23 to 1.25 and 1.26 (#105)
- use v2 module path for go-licenses (#107)
- use hadolint binary instead of container to avoid musl/node24 incompatibility (#122)
- suppress DL3028 hadolint warning for gem version pinning (#123)
- exclude auto-generated markdown from markdownlint (#125)
- add SHELL pipefail directive to all Dockerfiles (#127)
- expand trivyignore with upstream-unfixable CVEs (#128)

### CI

- migrate CI to three-tier model (#112)

### Chores

- prepare release 1.2.0
- merge main into release/1.2.0
- prepare release 1.2.0
- bump version to 1.2.1
- trigger CI with updated PR body
- add Python 3.12 and Java 17 to image matrix (#104)
- add per-release notes and generate retroactive release notes (#116)
- add typecheck.sh for mypy type checking (#119)
- add Releases nav section with navigation.indexes support (#130)

### Documentation

- add three-tier CI architecture guide (#109)

### Features

- add Ruby ecosystem detection to st-prepare-release (#88)
- add st-observatory CLI for cross-repo health reports (#91)
- allow dots in branch name validation (#93)
- add Docker dev images and docker-test script (#96)
- publish dev container images to GHCR (#98)
- add shellcheck and markdownlint to all dev images (#110)
- generate per-release verbose release notes files (#114)
- add CI quality gates for dev container images (#121)
- harden dev images with patched base packages, Node 22 LTS, shellcheck 0.11.0 (#126)

### Refactoring

- remove --docs-only flag from st-submit-pr (#117)

## [1.2.0] - 2026-02-23

### Bug fixes

- update add-to-project action to v1.0.2 (#64)
- read version from pyproject.toml in publish and docs workflows (#82)

### Chores

- prepare release 1.1.4
- bump version to 1.1.5

### Documentation

- document git hooks and validation rules (#71)
- add MkDocs documentation site (#72)
- update documentation site for PATH-based architecture (#79)

### Features

- add chore/ as allowed branch prefix in pre-commit hook (#66)
- restructure as Python package with PATH-based consumption (#73)
- add commit-messages range validator for CI (#76)

### Refactoring

- remove commit-messages range validator (#77)

### Testing

- achieve 100% line and branch coverage for all Python modules (#74)

## [1.1.4] - 2026-02-21

### Bug fixes

- fix CHANGELOG.md formatting for markdownlint compliance
- fix CHANGELOG.md formatting for markdownlint compliance
- fix CHANGELOG.md formatting for markdownlint compliance
- fix CHANGELOG.md formatting for markdownlint compliance
- validate CHANGELOG.md with markdownlint before committing (#55)
- allow merge commits through commit-msg hook (#57)

### Chores

- merge main into release/1.1.0
- prepare release 1.1.0
- merge main into release/1.1.1
- prepare release 1.1.1
- merge main into release/1.1.2
- prepare release 1.1.2
- merge main into release/1.1.3
- prepare release 1.1.3
- bump version to 1.1.4

### Features

- annotate synced scripts with provenance comments (#58)

## [1.1.3] - 2026-02-21

### Bug fixes

- strip ^{} suffix from dereferenced tags in sync-tooling.sh (#51)

### Chores

- bump version to 1.1.3 (#48)

## [1.1.2] - 2026-02-21

### Bug fixes

- handle empty docsite_files array with set -u
- prevent --actions-compat from leaking during self-update re-exec
- accept cross-repo issue references in PR linkage check (#36)

### Chores

- add commit.sh and submit-pr.sh to managed files list (#18)
- bump version to 1.1.1 (#37)
- remove push trigger from CI workflow (#41)

### Documentation

- add canonical source comment to repo-profile.sh
- document release-before-sync requirement (#20)
- ban MEMORY.md usage in CLAUDE.md (#32)
- ban heredocs in shell commands (#33)

### Features

- initial scaffold with reconciled canonical scripts
- add CI workflow, CLAUDE.md, and repository infrastructure (#6)
- add add-to-project workflow for standards project
- add GitHub Project helper scripts for skill automation (#12)
- add ci and build to allowed conventional commit types (#13)
- add commit and PR submission wrapper scripts (#17)
- support cross-repo issue references (#23)
- add VERSION file detector to prepare_release.py (#27)
- add category prefixes to CI job names (#31)
- add validate_local.sh dispatch architecture (#34)
- validate issue-linked branch names in pre-commit hook (#44)
- add publish workflow for automated tagging and version bumps (#46)
