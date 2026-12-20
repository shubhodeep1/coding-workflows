# Shorten the main-to-stable promote cycle without weakening real-run proof

## Summary

Cut a full promote cycle from 50–65 hours to about a day by running the
proving and verifying projects at the same time on the pinned candidate,
starting a cycle as soon as its blocker clears, letting the release gate reuse
the cycle's own smoke-gate pass on the same commit, and giving clean
forward-merge PRs a CI-only path. Every commit that reaches `stable` is still
exercised by two real orchestrator projects and a passing release gate on that
exact commit.

## Context

The daily promote cycle (`.github/workflows/promote-main-to-stable.yml`,
`scripts/promote_main_cycle.sh`, README 12f) freezes a candidate on the
`promote-candidate` branch, runs a `gate_only` smoke gate on it, dispatches a
PROVING apply-analysis project, dispatches a VERIFYING project once the
proving project merges (`handle_comprehensive_release_callback_if_needed`,
`scripts/orchestrate_poll_process.sh`), and promotes the candidate at the
verifying run's ready-to-merge point
(`comprehensive_promotion_gate_before_final_merge`) through a full
`test-and-mark-stable.yml` run on `stable`.

Measured (investigation of 2026-12-13, run and issue timestamps):

| Cycle | Start blocked | Smoke gate | Proving | Verifying | Result |
| --- | --- | --- | --- | --- | --- |
| Nov 8 (#9033 / #9058) | — | ~1 h | 10.7 h | 4.7 h | promoted, ~19 h total |
| Dec 4 (#10679 / #10719) | 15.5 h (smoke gate failed `47237174709`) | 3 h 10 (`47373255811`) | 26 h 34 | 35 h 20 | abandoned, freeze deleted at 48 h (`47672258862`) |
| Dec 11 (#11160 / #11209) | ~20 h (`base_not_ancestor`, `48681307493`) | 1 h 50 (`48872277382`) | 22 h 07 | ~26 h 30 | abandoned, freeze deleted at 48 h (`49165282705`) |

Between the Dec 4 and Dec 11 cycles a new cycle could not start for 4.5 days
(`base_not_ancestor` twice, smoke-gate timeout `47966939488`, runner-wait skip,
gate cancel `48441509263`, `gate_busy`). Forward-merge PRs from `stable` took
1.2 to 29 hours to land on `main` (#10836, #11089, #11095), and the cycle
cannot start until they do.

In pinned mode (`docs/completed/pin-promote-cycle-to-candidate-plan.md`,
Q1/Q2) every pipeline run in this repository uses the candidate's code, so
the verifying project already exercises the same code the proving project
does. Running them one after the other adds a second sample, not new
coverage, and costs the whole proving duration (22–27 h) on the critical
path.

The full release gate on `stable` runs the same test jobs on the same commit
as the cycle's `gate_only` smoke gate (`test-and-mark-stable.yml`: `gate_only`
skips only the `release` job and later), and took 1 h 38 to 3 h 29 per
release (`48787318635`).

Out of scope here and tracked elsewhere: the 48-hour freeze limit (#11242),
superseded integration CI (#11239), review rounds converging sooner (#10856),
delta CI fallback (#11094), final-CI re-runs (#10925), the asynchronous gate
wait (#11043).

Owner decisions (2026-12-14): Q1 A (freeze limit fixed by code, #11242; no
variable stopgap), Q2 A (concurrent proving and verifying), Q3 C (no project
size limit), Q4 A (start the cycle as soon as its blocker clears), Q5 A
(release gate reuses the smoke gate's pass, at most 72 h old), Q6 A
(forward-merge fast path), Q7 A (smoke gate in parallel, wave overlap and
per-wave integration review are deferred), Q8 A (this plan PR; Q1 is #11242).
Assumed and not overridden: Q9 A (the second project to reach ready-to-merge
promotes), Q10 A (concurrent mode for pinned cycles only), Q11 A (new switches
on at merge), Q12 A (an early-ended project loses the cycle label and finishes
as a normal project), Q13 A (gate reuse only for poller-driven promotions).

## Goals

- G1. In a pinned cycle, the verifying project is dispatched within one poller
  tick after the proving project's tracking issue is bound, not after the
  proving project merges.
- G2. A pinned cycle promotes only when **both** projects have reached their
  ready-to-merge point with the pin intact; a failed or abandoned sibling means
  no promotion.
- G3. A new cycle is dispatched within one poller tick (plus the existing
  runner-wait check) after the previous cycle's last labelled tracking issue
  closes, or after `main` gets a new code commit following a failed smoke gate,
  instead of waiting for the next 00:00 tick.
- G4. When a pinned cycle's freeze is released before promotion, the poller
  ends the cycle on the next tick (comment, label removed, freeze state
  recorded), so the next cycle is not held by `cycle_in_flight`.
- G5. A poller-driven release runs no test job again when a successful cycle
  smoke gate ran on the exact release commit at most
  `RELEASE_GATE_REUSE_MAX_AGE_HOURS` (72) hours earlier with every test job
  `success`; otherwise the full gate runs as today.
- G6. An `auto/forward-merge-stable-*` PR whose head is exactly the clean merge
  of `stable` into `main` takes the deterministic review skip (no AI review
  rounds); final CI is still required before merge.

## Non-goals

- Changing the freeze age logic (#11242).
- Limiting the size or wave count of cycle projects (owner Q3 C).
- Running the smoke gate in parallel with the proving run, starting the next
  wave during the hold between waves, or reviewing the integration PR after each
  wave (owner Q7 A).
- Any change to the unpinned cycle path: it keeps the sequential verifying run,
  because there the verifying run must cover the proving merge.
- Stable patch releases from `auto-release-stable.yml`: they keep the full
  gate.

## Constraints

- §6: no identifier is renamed or removed. New switches, outputs, log keys and
  workflow inputs are added beside the existing ones. Step names cited by the
  poller (for example "Retry a promote cycle skipped for a long runner wait")
  stay as they are.
- §4: every new variable has a default and is read as
  `${{ vars.X || '<default>' }}`.
- §15: no per-iteration API calls. Each new read is listed per phase with its
  count and fail behaviour; all reads fail closed for promotion and release
  decisions and fail open (do nothing new) for start and skip decisions.
- §27: `test-and-mark-stable.yml` is 418,094 bytes, `review_autofix.yml`
  399,389 bytes. New logic goes into `scripts/`; the workflows get only `if:`
  terms, env lines and one-line step bodies.
- §33: no new jobs, workflows, matrix legs or schedules. All work is folded into
  existing jobs (listed per phase). Jobs per triggering event are unchanged.
- §19: plan and PR bodies use `Refs`, never auto-close keywords, for #11209,
  #11160 and #11242.
- §20 / §30: each phase adds one `changelog.d/` and one `agents.d/` fragment;
  README 12f is updated where behaviour changes.
- Security: release and promotion decisions trust only data read from the
  GitHub API for this repository (run, job and ref reads), never PR text or
  comment bodies other than trusted marker comments (existing
  `COMPREHENSIVE_CYCLE_MARKER_TRUSTED_ASSOCIATIONS` check).

## Approach

Four independent changes, one PR each:

1. **Concurrent verifying run (P1).** For a pinned cycle, the poller dispatches
   the verifying run as soon as the proving project exists, through the
   existing `dispatch_comprehensive_verification_run` with the proving issue as
   the in-flight exclusion. The promotion gate runs at the ready-to-merge point
   of whichever project gets there **second**: the first one merges normally
   and records that it is ready; the second checks that the sibling merged,
   checks the pin as today, and promotes while holding its own final merge, as
   the verifying run does today. A sibling that ended without merging means no
   promotion and the freeze is released.
2. **Event-driven cycle start (P2).** The existing poller retry check
   (`promote_cycle_retry_check`) gains two retry reasons, `cycle_ended` and
   `gate_failed_main_moved`, under the existing
   `PROMOTE_CYCLE_GATE_CANCEL_RETRY_MAX` cap. The poller ends a pinned cycle
   whose freeze is gone on the next tick instead of at the ready-to-merge
   point.
3. **Release gate reuses the smoke gate (P3).** The promote job asks
   `test-and-mark-stable.yml` to reuse a matching cycle gate. A new script in
   the existing `source` job verifies the earlier run through the API and sets
   an output; the test jobs skip on it, and `validate` accepts the skip only
   when that output is true.
4. **Forward-merge fast path (P4).** A new `forward_merge_clean` candidate in
   the review gate's deterministic-skip evaluation, verified by a new
   `scripts/review_head_gate.sh forward-merge-clean` check that rebuilds the
   merge and compares trees, the same way the `freshness_sync` fast path
   (#7084) verifies its head.

Alternatives considered: dropping the verifying run (one sample only, owner
chose two concurrent samples); promoting only at the verifying run and holding
it until the proving run merges (holds a finished project for hours; the
"second to finish promotes" rule never holds a project except during the
release itself).

## Phases & Merge Strategy

Each phase is one PR, independently mergeable in any order, production-safe at
merge, and behind its own switch (default `true`, `false` restores today's
behaviour on the next run). P1 and P2 both touch
`scripts/orchestrate_poll_process.sh` and `.github/workflows/orchestrate_poll.yml`,
but different functions and steps; neither depends on the other.

### P1. Concurrent verifying run for pinned cycles

- Scope: dispatch verifying alongside proving; promotion at the second ready
  point.
- Files: `scripts/orchestrate_poll_process.sh`, `scripts/apply_analysis_on_main.sh`,
  `.github/workflows/orchestrate_poll.yml`, `tests/`, README 12f, fragments.
- Done: with the switch on, a pinned proving project bound to its marker gets a
  verifying project dispatched on the next tick; promotion happens only after
  both reach ready-to-merge; tests cover every ordering and failure listed
  under Tests. With the switch off, behaviour is byte-for-byte today's.
- Rollback: set `PROMOTE_CYCLE_CONCURRENT_VERIFYING_ENABLED=false` (a cycle
  already running concurrently still finishes under P1 rules, because the
  marker records `apply-analysis-concurrent: true`), or revert the PR.

### P2. Event-driven cycle start and early end of a released pin

- Scope: two new retry reasons; early end when the freeze is gone.
- Files: `scripts/promote_main_cycle.sh`, `.github/workflows/promote-main-to-stable.yml`,
  `scripts/orchestrate_poll_process.sh`, `.github/workflows/orchestrate_poll.yml`,
  `tests/`, README 12f, fragments.
- Done: tests show a retry dispatch for each new reason, no dispatch over the
  cap, no dispatch while a labelled tracking issue is open, and an early end
  that posts one comment and removes the label once.
- Rollback: `PROMOTE_CYCLE_EVENT_START_ENABLED=false`, or revert.

### P3. Release gate reuses the cycle's smoke gate

- Scope: new `reuse_cycle_gate` input; verification script; job conditions.
- Files: `.github/workflows/test-and-mark-stable.yml`,
  `.github/workflows/promote-main-to-stable.yml`,
  `scripts/release_gate_reuse_check.sh` [new], `tests/`, README, fragments.
- Done: a promote-job release on a commit with a matching cycle gate skips the
  test jobs and tags; any mismatch runs the full gate; the workflow stays under
  480,000 bytes.
- Rollback: `RELEASE_GATE_REUSE_SMOKE_ENABLED=false`, or revert.

### P4. CI-only path for clean forward-merge PRs

- Scope: deterministic-skip candidate `forward_merge_clean`.
- Files: `scripts/review_autofix_step_evaluate_gate.sh`, `scripts/review_head_gate.sh`,
  `.github/workflows/review_autofix.yml` (env line only), `tests/`, README,
  fragments.
- Done: a clean forward-merge PR gets `ai-review/head-gate` success without an
  AI review round and merges (merge commit) after final CI; a forward-merge PR
  with any extra change, a conflict resolution or a non-pipeline author gets the
  full review.
- Rollback: `REVIEW_FORWARD_MERGE_FAST_PATH_ENABLED=false`, or revert.

## Implementation Steps

### P1

1. `.github/workflows/orchestrate_poll.yml`: add
   `PROMOTE_CYCLE_CONCURRENT_VERIFYING_ENABLED: ${{ vars.PROMOTE_CYCLE_CONCURRENT_VERIFYING_ENABLED || 'true' }}`
   to the env block of the step that runs the managed loop (the same step that
   already receives `COMPREHENSIVE_VERIFICATION_RETRY_MAX`).
2. `scripts/apply_analysis_on_main.sh`: add `APPLY_ANALYSIS_CONCURRENT` (default
   `false`); when `true` the marker comment gains the line
   `apply-analysis-concurrent: true` and both role prose variants (proving and
   verifying, pinned) say the two projects run at the same time and the second
   to reach ready-to-merge promotes. Document the variable in the header list.
3. `scripts/orchestrate_poll_process.sh`, `comprehensive_cycle_metadata_json`:
   expose `concurrent` (boolean) from the new marker line.
4. Same file, `handle_comprehensive_release_callback_if_needed`: add a branch
   before the existing `complete` + `proving` branch. Condition: switch is
   `true`, role `proving`, `pinned == true`, callback not yet handled, and the
   project is active (any status except `complete`/failed). Action: call
   `dispatch_comprehensive_verification_run` with `APPLY_ANALYSIS_CONCURRENT=true`
   (the exclusion of the current issue is already passed). Store
   `comprehensive_release_callback = {handled: true, role: "proving",
   mode: "concurrent", verification: <outcome>, verifying_issue: <n|null>}`;
   reuse the existing RETRY / retries_exhausted handling and
   comments, with comment text "🔁 Verifying run dispatched alongside the
   proving run". Log `COMPREHENSIVE_VERIFICATION_DISPATCHED ... mode=concurrent`.
   When the proving project later completes, a handled callback with
   `mode: "concurrent"` dispatches nothing.
5. Same file, the ready-to-merge hook that calls
   `comprehensive_promotion_gate_before_final_merge` for role `verifying`: in
   concurrent mode call it for role `proving` too. New first check inside the
   gate when `concurrent == true`: find the sibling tracking issue (the other
   open or closed issue whose trusted marker has the same `smoke_sha` and the
   other role; one search by marker text, cached in state as
   `comprehensive_promotion.sibling_issue`). Sibling status:
   - merged (its integration PR merged; read from its closed state and
     `comprehensive_promotion.ready_at`/`tracking_auto_close`, or one PR read) →
     continue with the existing pinned checks and promotion dispatch;
   - still open → record `comprehensive_promotion = {status: "ready_first",
     at: <now>}` on this issue, post "⏳ Ready first; the sibling run promotes
     when it is ready", do **not** hold this merge, do **not** release the
     freeze; log `COMPREHENSIVE_PROMOTION_READY_FIRST tracking_issue= sibling=`;
   - closed without a merged integration PR, or carrying `ai:needs-human` past
     `COMPREHENSIVE_PROMOTION_HOLD_MAX_SECS` → status `deferred`, reason
     `sibling_failed`, release the freeze through
     `comprehensive_release_cycle_freeze`; log
     `COMPREHENSIVE_PROMOTION_DEFERRED reason=sibling_failed`.
   A read failure holds within `COMPREHENSIVE_PROMOTION_HOLD_MAX_SECS`
   (`reason=sibling_check_unavailable`), as the pin check does today.
6. Same file: a closed sibling whose first project recorded `ready_first` and
   whose own end was not a merge triggers the same `sibling_failed` path on the
   survivor's next ready check; make sure the freeze is released in every
   terminal state (promoted, failed, deferred, hold cap, sibling failed).
7. `cycle_in_flight` and `project_in_flight` already treat any open labelled
   issue as in flight; add a test that both open issues hold the next cycle.

### P2

1. `.github/workflows/promote-main-to-stable.yml`, `cycle` job: add marker steps
   in the existing pattern ("Record ... for the poller retry"):
   "Record cycle-in-flight skip for the poller retry" (on
   `outcome=skipped:cycle_in_flight`) and "Record smoke-gate failure for the
   poller retry" (on `PROMOTE_CYCLE_FAILED reason=smoke_gate_failed`). Add
   `PROMOTE_CYCLE_EVENT_START_ENABLED` to the cycle step env with default
   `true`.
2. `scripts/promote_main_cycle.sh`, `promote_cycle_retry_check`: two new
   reasons, both under the existing cap (`PROMOTE_CYCLE_GATE_CANCEL_RETRY_MAX`
   per 24 h and per tip) and the existing runner-wait check:
   - `cycle_ended`: newest cycle run carries the cycle-in-flight marker, **or**
     is a run that logged `PROMOTE_CYCLE_DISPATCHED` and ended at least 10
     minutes ago; and one `issues?labels=ai:comprehensive-test-pending&state=open`
     read returns no issue. Dispatch `cycle_retry=true`.
   - `gate_failed_main_moved`: newest cycle run carries the smoke-gate-failure
     marker, and one compare read (failed gate head → `main`) shows a code
     change by the existing non-code path rules. Dispatch `cycle_retry=true`.
   Log `PROMOTE_CYCLE_RETRY outcome=dispatched reason=<reason>` or
   `outcome=<cycle_open|no_code_change|read_failed|cap_reached>`. A failed read
   dispatches nothing. Update the header comment and the decision list.
3. `.github/workflows/orchestrate_poll.yml`, step "Retry a promote cycle skipped
   for a long runner wait" (name kept, §6): add
   `PROMOTE_CYCLE_EVENT_START_ENABLED` to its env and extend its comment.
4. `scripts/orchestrate_poll_process.sh`: for an open labelled tracking issue of
   a pinned cycle whose callback is not terminal, read the freeze tag once per
   tick (one `git/ref/tags/promote-cycle-frozen` read shared by all labelled
   issues in the tick). When the tag is absent, or present on another commit
   than the marker's `smoke_sha`: post "⏸️ Promotion abandoned" with reason
   `pin_released` (the existing comment text), set
   `comprehensive_promotion.status=deferred` (existing state), remove
   `ai:comprehensive-test-pending` from the issue, and log
   `COMPREHENSIVE_PROMOTION_PIN_RELEASED tracking_issue= outcome=ended_early`.
   The project keeps running as a normal project. A failed read does nothing
   this tick. Guarded by `PROMOTE_CYCLE_EVENT_START_ENABLED`.

### P3

1. `.github/workflows/test-and-mark-stable.yml`: new `workflow_dispatch` input
   `reuse_cycle_gate` (boolean, default `false`). New step in the existing
   `source` job, "Check for a reusable cycle gate", body
   `bash scripts/release_gate_reuse_check.sh` with env `REUSE_CYCLE_GATE`,
   `RELEASE_GATE_REUSE_SMOKE_ENABLED` (default `true`),
   `RELEASE_GATE_REUSE_MAX_AGE_HOURS` (default `72`), `GATE_ONLY`, `GITHUB_SHA`;
   new `source` output `gate_reused`.
2. `scripts/release_gate_reuse_check.sh` [new]: prints `gate_reused=false` and
   exits 0 unless all hold: switch on; `REUSE_CYCLE_GATE=true`; this run is not
   `gate_only`; one runs read
   `actions/workflows/test-and-mark-stable.yml/runs?head_sha=<sha>&status=success&event=workflow_dispatch&per_page=20`
   returns a run of this repository whose `display_title` starts with
   `Test & Mark Stable Release [cycle:`, `head_sha` equal to `GITHUB_SHA`,
   completed at most the age limit ago; and one jobs read of that run shows
   every test job (`e2e-smoke-test`, `validate-scripts`,
   `workflow-log-analysis-test`, `orphan-workflows-test`,
   `orchestrate-decompose-test`, `validate-standalone-test`,
   `clarify-rejects-unsolvable-test`, `e2e-alt-model-test`, `validate`)
   concluded `success`. Then prints `gate_reused=true reused_run=<id>`. Logs
   `RELEASE_GATE_REUSE outcome=<reused|disabled|not_requested|no_match|too_old|jobs_not_green|read_failed> sha= run=`.
   Any read failure means `false` (full gate). Writes a job summary line naming
   the reused run.
3. Same workflow: the eight test jobs gain
   `&& needs.source.outputs.gate_reused != 'true'` in their `if:`; `validate`'s
   condition accepts `validate-scripts` `skipped` only when
   `needs.source.outputs.gate_reused == 'true'` (the other test jobs already
   accept `skipped`). `validate`'s own CI check and the `release` job are
   unchanged. Check the file size with `wc -c` (§27).
4. `.github/workflows/promote-main-to-stable.yml`, `promote` job: pass
   `-f reuse_cycle_gate=true` to the `test-and-mark-stable.yml` dispatch only
   when `target_sha` is set (the poller-driven promotion); manual promotions
   keep the full gate.

### P4

1. `scripts/review_head_gate.sh`: new subcommand `forward-merge-clean <pr>`:
   passes only when the PR's head ref matches `^auto/forward-merge-stable-`,
   base is the default branch, the author is the pipeline login, the head commit
   has exactly two parents, parent 1 is an ancestor of the base tip, parent 2 is
   an ancestor of the `stable` branch tip, and `git merge-tree --write-tree
   <parent1> <parent2>` succeeds without conflicts and yields the head commit's
   tree. Reuses the checkout and PR snapshot the `freshness-sync` subcommand
   already uses. Logs `REVIEW_FORWARD_MERGE_FAST_PATH outcome=<eligible|...> pr=`.
2. `scripts/review_autofix_step_evaluate_gate.sh`: add
   `gate_forward_merge_fast_path` next to `gate_freshness_sync_fast_path`, with
   the same suppressors (merge conflict, single-issue security pass required,
   security pass failed, `FORCE_REVIEW`), switch
   `REVIEW_FORWARD_MERGE_FAST_PATH_ENABLED` (default `true`); on success set
   `DET_SKIP_REASON="forward_merge_clean"` and
   `SKIP_REASON="deterministic_skip_forward_merge_clean"`.
3. Make sure the deterministic-skip-merge job's merge path uses the existing
   forward-merge auto-merge route in `scripts/review_enable_auto_merge.sh`
   (merge commit, `FORWARD_MERGE_FALLBACK_AUTO_MERGE`), not squash. Add a test
   that a `forward_merge_clean` skip never squashes.
4. `.github/workflows/review_autofix.yml`: add the switch to the gate step env.

## Files & Modules

- `scripts/orchestrate_poll_process.sh` (P1, P2)
- `scripts/apply_analysis_on_main.sh` (P1)
- `scripts/promote_main_cycle.sh` (P2)
- `scripts/release_gate_reuse_check.sh` [new] (P3)
- `scripts/review_head_gate.sh` (P4)
- `scripts/review_autofix_step_evaluate_gate.sh` (P4)
- `.github/workflows/orchestrate_poll.yml` (P1, P2: env lines and comments)
- `.github/workflows/promote-main-to-stable.yml` (P2 marker steps, P3 dispatch flag)
- `.github/workflows/test-and-mark-stable.yml` (P3)
- `.github/workflows/review_autofix.yml` (P4: env line)
- `tests/test_promote_main_cycle.py`, the poller comprehensive-cycle tests,
  `tests/test_apply_analysis_on_main.py`, a new
  `tests/test_release_gate_reuse_check.py` [new], the review gate tests (P1–P4)
- `README.md` 12f and the release-gate section
- `changelog.d/<pr>-*.md` and `agents.d/<pr>-*.md`, one each per phase [new]

## Data Model / Index Changes

None. No MongoDB collection is touched.

## Tests

- P1 (unit, stubbed `gh`): concurrent dispatch on an active pinned proving
  project; no concurrent dispatch when unpinned, when the switch is off, or
  when the callback is already handled; verifying ready first then proving
  (proving promotes); proving ready first then verifying (verifying promotes);
  sibling closed unmerged (no promotion, freeze released); sibling read fails
  (hold, then hold cap); pin released before the second ready point
  (`pin_released`, unchanged); both open issues hold `cycle_in_flight`.
- P2: each new retry reason dispatches once; cap reached; open labelled issue
  blocks `cycle_ended`; non-code-only change does not trigger
  `gate_failed_main_moved`; read failures dispatch nothing; early end posts
  one comment, removes the label once, and is idempotent across ticks.
- P3: every outcome of `release_gate_reuse_check.sh`; a workflow-structure test
  that the eight test jobs carry the reuse condition, that `validate` accepts a
  skipped `validate-scripts` only under `gate_reused == 'true'`, and that the
  file is below 480,000 bytes (existing `tests/test_workflow_file_size_limit.py`).
- P4: clean forward merge eligible; extra file change, conflict-resolved tree,
  wrong head ref, wrong author, single-parent head, parent 2 not on `stable`:
  each not eligible; the skip merges with a merge commit.
- End to end: the first pinned cycle after P1 and P3 merge is watched (read
  only) and its timeline is compared with the table in Context.

## Risks & Mitigations

- Two projects at once compete for runners and review capacity, so each runs
  slower. ACCEPTED — owner Q2 A; still about 22 h faster than running them one
  after the other. Measured on the first cycle.
- Two projects' merges into `main` touch the same files. Mitigation: they do
  not affect the pinned candidate; the existing integration-sync resolver
  handles the conflict, as it does for any two projects today.
- Reusing a gate up to 72 h old misses drift in external services between the
  gate and the release. ACCEPTED — owner Q5 A; the two projects that ran in
  between are newer real-world evidence on the same commit, and any mismatch
  runs the full gate.
- A reused gate could be spoofed. Mitigation: only API-read runs of
  `test-and-mark-stable.yml` in this repository with the exact SHA, cycle title
  and all test jobs green qualify; inputs from comments are never used.
- The forward-merge fast path skips review on main for code reviewed on
  `stable`. Mitigation: the tree must equal the automatic merge, so no new
  change can ride along; conflict resolutions keep full review; final CI still
  gates the merge.
- `cycle_ended` retries could loop. Mitigation: the existing cap of
  `PROMOTE_CYCLE_GATE_CANCEL_RETRY_MAX` retries per 24 h and per tip, and the
  dispatched cycle's own guards (`no_code_changes*`).
- The early end removes the label from a running project. Mitigation: only when
  the freeze is provably gone or moved; the project continues and merges as a
  normal project.

## Rollout

Each phase ships on merge with its switch on by default (the repository's
convention for pipeline improvements, as `PROMOTE_CYCLE_PIN_ENABLED`). Each
switch set to `false` restores today's behaviour on the next run. The biggest
saving (P1) needs #11242 to have landed or a short cycle; without #11242 a
concurrent cycle is about 30 h, which already fits under the 48 h limit. No
consumer repository is affected: the promote cycle, the release gate and the
forward-merge workflow run only in this repository, and P4's change sits in
the review pipeline, where the forward-merge head ref exists only in this
repository.

## §18.E Automation

- Scripts: P3 adds `scripts/release_gate_reuse_check.sh`, called by a step of
  the existing `source` job of `test-and-mark-stable.yml` (never by hand). All
  other phases extend existing scripts.
- Entry points: P1 and P2 run in the existing orchestrator poll job
  (`.github/workflows/orchestrate_poll.yml`, its schedule) and the existing
  `cycle` job of `promote-main-to-stable.yml` (schedule and `cycle_retry`
  dispatch); P3 in `test-and-mark-stable.yml` (dispatched by the `promote`
  job); P4 in `review_autofix.yml` (pull-request events).
- Supervisor: none needed; the poller already supervises the cycle.
- DB work: none.
- Removal registry (`docs/scripts-pending-removal.md`): no entry. The new
  script is a permanent part of the release gate, not single-use or
  long-running.

## §33 Runner impact

| Event | Jobs before | Jobs after |
| --- | --- | --- |
| Poller tick | unchanged | unchanged (P1, P2 add logic and at most 3 reads to the existing job) |
| Promote cycle tick / retry | 1 `cycle` job | 1 `cycle` job; retries can come sooner, under the same cap |
| Poller-driven release | full gate (all test jobs) | `source`, `resolve-version`, `validate`, `release`, later jobs; test jobs skipped when reused |
| Forward-merge PR | AI review rounds + final CI | deterministic-skip job + final CI |

## References

- Refs #11209, Refs #11160, Refs #10719, Refs #10679 (measured cycles)
- Refs #11242 (freeze limit), #11239, #10856, #11094, #10925, #11043, #10886, #11072
- `docs/completed/pin-promote-cycle-to-candidate-plan.md`
- Runs: `48681307493`, `48872183202`, `48872277382`, `49165282705`,
  `47237174709`, `47373255811`, `47672258862`, `47966939488`, `48441509263`,
  `48787318635`
