# Merge queue controller: one owner for every approved PR until it merges

> **Refresh (plan autopilot audit, 2026-12-31).** Goals, scope and phases are
> unchanged. All three phases have shipped through the merge queue controller
> project (Refs #12239). The Context sentence "The owner approves this plan
> before anything is built" and the §6 note that no `MERGE_CONTROLLER` name is
> in use describe the repository before that project:
> - **Phase 1 is done (issue #12240).** `scripts/merge_controller.py`
>   (`snapshot`, `decide`), `_mc_tick` and the record ref
>   `refs/merge-controller/<base>` in `scripts/review_merge_train.sh`, the
>   `merge_controller.py` / `merge_controller_act.sh` helper loops in
>   `.github/workflows/orchestrate_poll.yml` and
>   `.github/workflows/cancel_on_pr_close.yml`, the
>   `OPTIONAL_BOOTSTRAP_SCRIPTS` entry in `scripts/stage_workflow_support.sh`,
>   `tests/test_merge_controller.py` and the `MERGE_CONTROLLER_MODE` row of the
>   `README.md` settings table (`shadow` in coding-workflows, `off` elsewhere).
> - **Phase 2 is done (Refs #12239, issue #12275).**
>   `review_final_ci_sweep_main` counts a head as covered only when
>   `PR_FINAL_CI_JQ_DECISION_DEF` answers `exists ...`
>   (`scripts/review_final_ci_sweep.sh`), `_mt_merge_lease_final_ci_handback_due`
>   treats `exists success|failure` as due when
>   `MT_LEASE_FINAL_CI_UNPOSTED_DUE=1` (`scripts/review_merge_train.sh`), and
>   `_pr_ensure_final_ci` takes `PR_FINAL_CI_FORCE_REASON`
>   (`scripts/pr_checks_lib.sh`).
> - **Phase 3 is done (issue #12389).** `scripts/merge_controller_act.sh`,
>   `tests/test_merge_controller_act.py`, `_mc_owns` in
>   `scripts/pr_checks_lib.sh` and the `MERGE_CONTROLLER_STANDDOWN` checks in
>   `scripts/review_merge_train.sh`, `scripts/review_final_ci_sweep.sh`,
>   `scripts/review_final_ci_failed.sh`, `scripts/review_enable_auto_merge.sh`
>   and `scripts/orchestrate_poll_process.sh`; the setting is passed in
>   `review_autofix.yml`, `review_autofix_sweep.yml`, `ci.yml` and the poller
>   steps.
> - **Still open:** Rollout steps 2-5 (the 7-day shadow period, the owner's go
>   for `MERGE_CONTROLLER_MODE=on`, the 7-day watch) and the two goals measured
>   with the controller on (stall-judge decisions and named holds). There is
>   no code work left for an orchestrator project.

## Summary

One controller decides the next step for every approved pull request in coding-workflows, on every tick, until the PR merges or the controller names who it is waiting on. It replaces about ten places that decide this today with different rules, which is why approved PRs keep falling out of the queue after each single fix.

## Context

Owner decision Q229 A (2026-12-27): redesign the merge queue as one controller instead of patching single faults. The owner approves this plan before anything is built, and separately approves switching the controller on (see [Rollout](#rollout)).

Measured on 2026-12-27, for the period since 2026-12-24:

| Measurement | Value |
| --- | --- |
| Issues that needed the stall judge | 25 |
| Stall-judge decisions on them | 59 (34 were "review again", 5 went to a person) |
| Merged `ai/issue-*` PRs, final approval to merge | median 1.1 h, 90th percentile 2.6 h, max 6.8 h |
| Scripts on the approved-to-merged path | 13 files, 26,828 lines |
| Repository settings matching the area | 76 |

A PR that stays on the path merges fast. The time is lost by PRs that leave it.

How a PR leaves it today (read at `ba93e754`):

- **State lives in five places that can disagree:** commit statuses (`ai-review/head-gate`, `ci/final`, `ai-review/final-ci-merge-pending`, `ai-review/judge-merge-pending`), labels (`ai:merge-lease-wait` and others), the `refs/merge-lease/<base>` record with its hidden skip entries, the Actions run list, and PR comments.
- **Several actors decide:** the review job (`scripts/review_enable_auto_merge.sh`), the merge-train tick (`_mt_merge_lease_tick`, `_mt_final_ci_merge_resume` in `scripts/review_merge_train.sh`), the review sweep and its final-CI step (`review_autofix_sweep.yml`, `scripts/review_final_ci_sweep.sh`), the `final-ci-failed` job (`scripts/review_final_ci_failed.sh`), and stall recovery (`_standalone_attempt_merge_required_checks` in `scripts/orchestrate_poll_process.sh`).
- **"Did final CI pass, fail or never run?"** is answered with different rules in about eight places, and "is this head approved?" in about ten. Some require the pipeline login as the status creator, some do not.
- **Some exits have no way back:** a waiter dropped for `source_issue_not_planned`, a head with a hard skip entry or `unparked_green_spent`, a head whose final CI failed after it was already marked, a merge-resume entry dropped as `open_guard_retry_expired` or `ci_cancelled_rerun_expired`.

Two concrete rule gaps, confirmed by reading the code:

1. `review_final_ci_sweep_main` counts a head as covered when any run in the listing concluded `failure`, including a `[delta]` run. The shared rule `_pr_final_ci_decision` (`PR_FINAL_CI_JQ_DECISION_DEF`) answers `dispatch delta_failed` for the same head. The sweep therefore never starts the full suite there.
2. `_mt_merge_lease_final_ci_handback_due` keeps the wait label for every `exists ...` decision. When the run has finished but its `ci/final` status was never posted, nothing posts it later and the PR waits without end.

Related items: #12222 (PR #12228), #12227 (PR #12233), #12229, #12216, #11331, #11420, #11787. They repair single faults and go ahead; this plan does not wait for them.

## Goals

- Every open PR that is approved at its current head and targets the default branch gets exactly one `MERGE_CONTROLLER` decision line per tick.
- That decision is one of a closed list, and every `wait` or `hold` names what or who it waits on.
- One rule for "approved" and one rule for "final CI state", used by the controller. Both require the trusted creator.
- With the controller on, no other actor starts CI, starts a review, removes the wait label or merges for a PR the controller owns.
- With the controller on for 7 days: at most 5 stall-judge decisions on approved PRs (59 in the 3 days measured above), and no approved PR in the same state for more than 6 hours without a named hold.
- No PR merges through the controller that the existing guards would refuse.
- One repository variable returns the queue to today's behaviour within one tick.

## Non-goals

- Consumer repositories. The code ships to them in shared scripts, but the controller stays `off` there. Turning it on for a consumer is a later owner decision.
- Removing the old deciders, their settings, labels or log lines. That is a §6 removal and needs its own ask after the controller has run cleanly.
- The review itself: reviewers, editor, judge, conflict resolver, round caps.
- The merge train's file-overlap queue before approval (`ai:merge-queued`).
- PRs whose base is not the default branch (`orchestrator/project-*`, `stable`), and fork PRs. They keep today's path.
- Changing `MERGE_LEASE_MAX_HOLDERS`, the release gate or the priority lane.
- Making the test suite faster.

## Constraints

- **§1 security.** Approval counts only when the pipeline login created the status. Merges stay bound to the reviewed head with `--match-head-commit`. Titles, labels and comments are data and are never evaluated.
- **§6 naming.** No identifier is renamed, removed or given a new meaning. New names all start with `MERGE_CONTROLLER` / `merge_controller` / `_mc_`; a search of `main` on 2026-12-27 found none in use.
- **§9 style.** Tabs in shell and Python, two spaces in YAML.
- **§15 API calls.** Facts come from the listings the tick already reads plus one batched GraphQL query for up to 25 PRs.
- **§18 automation.** Everything runs from the existing poll tick. No script needs a person.
- **§27 file size.** New logic goes into `scripts/`, not into workflow files.
- **§33 runners.** No new job, workflow or matrix leg.

### Automation summary (§18.E)

| Item | Answer |
| --- | --- |
| New or extended scripts | New `scripts/merge_controller.py` (phase 1) and `scripts/merge_controller_act.sh` (phase 3), both called from the existing `scripts/review_merge_train.sh release` |
| Entry points | `.github/workflows/orchestrate_poll.yml`, step `merge_train_release` (called from `internal-orchestrate-poll.yml`, cron `*/15`), and `.github/workflows/cancel_on_pr_close.yml`, step "Release merge-queued PRs (merge train)" (on PR close) |
| New long-running supervisor | None. The existing poll is the supervisor: a failed tick is repeated by the next one |
| Database work | None |
| Registry entry in `docs/scripts-pending-removal.md` | None needed: both scripts are permanent libraries of an existing scheduled step, not single-use or stand-alone scripts |
| Jobs per event | Poll tick, PR close and sweep: same number before and after (0 added) |

## Approach

### One decision from facts

`scripts/merge_controller.py decide` is a pure function. It takes one JSON snapshot and prints one decision per owned PR. It makes no network call, so every rule is testable with a fixture.

**Owned PR:** open, not a draft, same-repository head, base is the default branch, no `[skip ai]` in the title, and approved at the current head. Approved means the newest `ai-review/head-gate` status on that head is `success`, or, when the head-gate is absent or pending, the newest `ai-review/judge-merge-pending` status is `success`. In both cases the pipeline login must be the creator. "Newest" is the highest `(created_at, id)`.

**Final CI state** has one value per head:

| Value | Rule, first match wins |
| --- | --- |
| `passed` | `ci/final` is `success`, created by the GitHub Actions app |
| `running` | a run for this head is not finished and is younger than `MERGE_CONTROLLER_STUCK_RUN_HOURS` |
| `passed_unposted` | a full or partial run succeeded, but `ci/final` is absent |
| `failed_infra` | the newest finished full run failed and `ci_cancelled_rerun.py classify-run` calls it infrastructure |
| `failed` | the newest finished full run failed for any other reason |
| `partial_failed` | only `[delta]` or `[sync-quick]` runs failed |
| `cancelled` | runs exist, none succeeded or failed |
| `missing` | no run |
| `unknown` | a read failed |

**Decision table.** The first matching row wins.

| # | Condition | Decision | Waits on |
| --- | --- | --- | --- |
| 1 | a needed fact is `unknown` | `wait facts_unreadable` | next tick |
| 2 | a hold label (`MERGE_LEASE_HOLD_LABELS`) | `hold label:<name>` | a person |
| 3 | the linked issue was closed as not planned | `hold source_issue_not_planned` | the owner: reopen the issue or close the PR |
| 4 | the `.claude` live-copy hold applies | `hold live_copy` | a person |
| 5 | a review, judge or conflict-resolver run is active for the PR | `wait review_running` | that run |
| 6 | GitHub reports a conflict | `dispatch_review conflict` | conflict resolver |
| 7 | final CI `running` | `wait final_ci_running` | that run |
| 8 | final CI `passed_unposted` | `dispatch_final_ci unposted` | new run |
| 9 | final CI `missing`, `cancelled` or `partial_failed` | `dispatch_final_ci <state>` | new full run |
| 10 | final CI `failed_infra` | `dispatch_final_ci infra` | new run |
| 11 | final CI `failed` | `dispatch_review final_ci_failed` | the repair review |
| 12 | final CI `passed`, base moved on files the PR touches | `sync_base` | new head |
| 13 | final CI `passed`, no free merge slot, or a holder shares files | `wait slot:<holder PRs>` | those PRs |
| 14 | the release gate or priority lane holds merges | `wait release_gate` / `wait priority_lane` | that gate |
| 15 | otherwise | `merge` | nothing |

`ai:acceptance-unmet` is advisory and never appears in the table.

**Limits instead of loops.** Each action has a limit of 2 per head (`MERGE_CONTROLLER_MAX_ATTEMPTS`). When it is used up, the decision becomes `hold attempts_exhausted:<action>` and names the failed run. A new head resets the count. A `wait` older than `MERGE_CONTROLLER_STALL_HOURS` becomes `hold stalled:<reason>`. So a PR leaves the queue only by merging, closing, getting a new head, or reaching a named hold.

**Memory.** The controller decides from facts on every tick. It stores only attempt counts, the time each state began and the time of the last completed tick, in one git ref per base, `refs/merge-controller/<base>`, written with the same compare-and-swap commit as the merge lease (`_merge_lease_cas_commit`). Losing the record resets the counters and changes nothing else. The record is never read as a decision.

### Three modes

`MERGE_CONTROLLER_MODE`:

- `off`: no controller code runs. Default in consumer repositories, and for any unknown value.
- `shadow`: the controller reads facts, decides and logs. It changes nothing. Default in coding-workflows.
- `on`: the controller acts, and the other actors leave owned PRs alone. Set only after the owner's go.

### Actions reuse existing code

The act step contains no new merge logic. It calls `_pr_ensure_final_ci`, `_mt_dispatch_review`, `_pr_base_fresh_for_merge`, `_merge_lease_gate` and `_mt_merge_lease_grant_merge`. Every guard inside those functions still applies, so an action the guards refuse is logged as `outcome=refused` and counted as an attempt. The merge lease stays the lock on merging.

### Alternatives considered

- **Turn merge slots off (`MERGE_LEASE_ENABLED=false`).** Simpler, but it repeats more full test runs, and it does not remove the different rules or the exits without a way back.
- **Keep repairing single faults.** The area already has a confirmed return of a released fix (#11331, back as #12222).
- **GitHub's own merge queue.** Not considered further here: as far as known it is not offered for private repositories owned by a user account. This was not verified.
- **Rewrite everything in one step.** Rejected: it would replace 26,828 lines with no way to compare old and new on real PRs.

## Phases & Merge Strategy

Three phases, one PR each. They can merge in any order: phase 3 checks for phase 1's file and does nothing without it, and phase 2 touches only today's code.

### Phase 1: decide and log (shadow)

- **Scope:** the snapshot, the decision table, the record, and the `MERGE_CONTROLLER` log lines. No PR is changed in any mode.
- **Files:** `scripts/merge_controller.py`, `scripts/review_merge_train.sh`, the two workflows' helper lists and step `env:`, tests, docs.
- **Done when:** every fixture in the decision table passes, a test proves that `shadow` makes no write to a PR, issue or workflow, and one tick on `main` logs a decision for every approved PR. If the mode is set to `on` while phase 3 is absent, the tick logs `outcome=act_unavailable` and behaves as `shadow`.
- **Rollback:** set `MERGE_CONTROLLER_MODE=off`, or revert the PR.

### Phase 2: close the two rule gaps in today's queue

- **Scope:** the final-CI sweep uses the shared rule `_pr_final_ci_decision` for "covered", and a waiter whose run finished without posting `ci/final` is handed on. Useful even if the controller is never switched on.
- **Files:** `scripts/review_final_ci_sweep.sh`, `scripts/review_merge_train.sh`, `scripts/pr_checks_lib.sh`, tests.
- **Done when:** a head with only a failed `[delta]` run becomes a sweep candidate, and a waiter with a finished run and no `ci/final` for 30 minutes gets one new final-CI dispatch per head.
- **Rollback:** revert the PR. No stored state is involved.

### Phase 3: act, and stand the others down

- **Scope:** the act step for mode `on`, the ownership check in every other actor, the visible hold comment and the alert. Default modes do not change, so merging it changes no behaviour.
- **Files:** `scripts/merge_controller_act.sh`, `scripts/pr_checks_lib.sh`, the actor scripts listed below, the workflows that run them, tests, docs.
- **Done when:** in `off` and `shadow`, the existing queue tests pass unchanged. In `on` (tests with the fake `gh`), each decision makes exactly its one action, and each other actor logs a stand-down and makes no write for an owned PR.
- **Rollback:** set `MERGE_CONTROLLER_MODE=shadow`; the old actors resume on their next tick. Or revert the PR.

## Implementation Steps

### Phase 1

1. **Decision function.** Create `scripts/merge_controller.py` with `decide --snapshot <file> --record <file> --now <epoch>`. It prints one JSON object per owned PR: `pr`, `head`, `base`, `decision`, `reason`, `waits_on`, `final_ci`, `since`, `attempts`. Invalid input exits 2 and prints nothing.
2. **Snapshot.** Add `snapshot` to the same file. It takes the open-PR listing and the active-run listing that `_mt_release` already holds, and runs one aliased GraphQL query per 25 owned candidates for head statuses with creator, labels, `mergeable`, head SHA and linked issue state. It then reads the final-CI workflow's run list once (`per_page=100`), plus one `head_sha` read only for a head missing from that list. A failed read marks the facts `unknown`; it never falls back to per-PR retries.
3. **Record.** Add `_mc_record_read` and `_mc_record_write` to `scripts/review_merge_train.sh`, using `_merge_lease_cas_commit` on `refs/merge-controller/<base>`. On a lost compare-and-swap the tick logs `outcome=record_conflict` and skips the write. In `shadow` only `since` and the time of the last completed tick are stored.
4. **Wiring.** At the end of `_mt_release`, after `_mt_final_ci_merge_resume`, call `_mc_tick`. It must run when the lease tick was skipped as idle. Every failure logs one line and returns 0.
5. **Shadow comparison.** In `shadow`, log `MERGE_CONTROLLER_COMPARE pr= head= controller=<decision> queue=<what the tick did>` using this tick's existing `MERGE_LEASE` outcomes.
6. **Staging and settings.** Add `merge_controller.py` to the optional helper lists in `orchestrate_poll.yml` and `cancel_on_pr_close.yml`, and pass the four settings below in both steps' `env:`.
7. **Docs.** `README.md` settings table, one `agents.d/` fragment (section "Stable log prefixes (contractual)" and "Workflow architecture"), one `changelog.d/` fragment.

| Setting | Default | Meaning |
| --- | --- | --- |
| `MERGE_CONTROLLER_MODE` | `shadow` in coding-workflows, `off` elsewhere | see "Three modes" |
| `MERGE_CONTROLLER_MAX_ATTEMPTS` | `2` | times one action may run per head (1 to 5) |
| `MERGE_CONTROLLER_STALL_HOURS` | `6` | age at which a wait becomes a named hold (1 to 48) |
| `MERGE_CONTROLLER_STUCK_RUN_HOURS` | `24` | a queued run older than this does not count as running (same meaning as `ZOMBIE_RUN_MAX_QUEUED_HOURS`) |

### Phase 2

1. In `review_final_ci_sweep_main`, replace the inline `$covered` rule with the shared `PR_FINAL_CI_JQ_DECISION_DEF`: a head is covered only when the shared rule answers `exists ...`. Keep the failed-candidates list and the base sync unchanged.
2. In `_mt_merge_lease_final_ci_handback_due`, treat `exists success` and `exists failure` as due when `ci/final` is absent and the newest run finished more than 30 minutes ago. Use the run listing already read; make no new call.
3. `_pr_ensure_final_ci` answers `exists` for that head and would not dispatch. Add an optional input `PR_FINAL_CI_FORCE_REASON` (default empty = today's behaviour; accepted values `unposted` and `infra`) that makes it dispatch although a finished run exists, never while one is in flight. If phase 3 merged first, the input is already there: reuse it. Set it once for this case, recorded per head through the lease record's existing `redispatch` entries, so a run that never posts cannot start a loop.
4. Changelog and agents fragments.

### Phase 3

1. **Ownership check.** Add `_mc_owns <base_ref> <head_repo> <head_gate_state> <gate_creator>` to `scripts/pr_checks_lib.sh`. It returns 0 only when the mode is `on`, `scripts/merge_controller.py` and `scripts/merge_controller_act.sh` are both present next to the library, and the PR matches the ownership rule. It uses values the caller already has. Any doubt returns 1, so the old path continues.
2. **Act step.** Create `scripts/merge_controller_act.sh`. For each decision, first claim the attempt in the record, then call the one existing function for it, then log `MERGE_CONTROLLER_ACT pr= head= action= outcome=done|refused|failed reason=`. A lost claim means another tick is acting, so it does nothing. For table rows 8 and 10 it sets `PR_FINAL_CI_FORCE_REASON` (see phase 2, step 3); if phase 2 has not merged yet, this phase adds that input to `_pr_ensure_final_ci` as described there.
3. **Stand-down.** Each place below calls `_mc_owns` and, when it returns 0, logs `MERGE_CONTROLLER_STANDDOWN actor=<name> pr=<n>` and skips that PR:
   - waiter handling and hand-backs in `_mt_merge_lease_tick` and `_mt_merge_lease_tick_multi` (releasing closed or expired holders continues);
   - `_mt_final_ci_merge_resume`;
   - candidates and base sync in `scripts/review_final_ci_sweep.sh`;
   - the dispatch loop in `review_autofix_sweep.yml`, for approved heads;
   - the review and full-suite dispatches in `scripts/review_final_ci_failed.sh` (its failure analysis comment continues);
   - `_standalone_attempt_merge_required_checks`, `_merge_lease_waiter_recovery` and `_merge_lease_deadlock_kick`;
   - stall-recovery judge calls for the linked issue of an owned PR that is not on hold.
4. **Fast path.** `scripts/review_enable_auto_merge.sh` keeps merging a PR that is ready when its review ends. When it would refuse or defer an owned PR, it leaves the next step to the controller and writes no pending label.
5. **Visible holds.** On entering a `hold`, write or update one PR comment (marker `<!-- ai:merge-controller:v1 -->`) that names the reason, who must act and the failed run. Send one Telegram message per PR and reason, at `WARNING` for a person and `INFO` otherwise. Remove the hold text when the state changes.
6. **Settings.** Pass the four settings to `review_autofix.yml`, `review_autofix_sweep.yml`, `ci.yml` (`final-ci-failed`) and the poller step. Check `wc -c` afterwards: `ci.yml` was 394,013 bytes on 2026-12-27 and its test ceiling is 430,000.
7. Changelog and agents fragments, `README.md`.

## Files & Modules

- `scripts/merge_controller.py` [new]
- `scripts/merge_controller_act.sh` [new]
- `scripts/review_merge_train.sh`
- `scripts/review_final_ci_sweep.sh`
- `scripts/review_final_ci_failed.sh`
- `scripts/review_enable_auto_merge.sh`
- `scripts/pr_checks_lib.sh` (phases 2 and 3)
- `scripts/orchestrate_poll_process.sh`
- `scripts/stage_workflow_support.sh`
- `.github/workflows/orchestrate_poll.yml`
- `.github/workflows/cancel_on_pr_close.yml`
- `.github/workflows/review_autofix.yml`
- `.github/workflows/review_autofix_sweep.yml`
- `.github/workflows/ci.yml`
- `tests/test_merge_controller.py` [new]
- `tests/test_merge_controller_act.py` [new]
- `tests/merge_lease_fake_gh.py`
- `tests/test_merge_lease_env_contract.py`
- `tests/test_review_final_ci.py`
- `tests/test_merge_lease_ready_grant.py`
- `README.md`, plus one `agents.d/` and one `changelog.d/` fragment per phase [new]

## Tests

- **Unit, phase 1:** one fixture per row of the decision table and per final-CI value; the attempt limit; a wait turning into a hold; a status from an untrusted creator (not approved); a title or label with shell characters (only data).
- **Replay, phase 1:** fixtures from real PR states of 24 to 27 December: #12143 and #12119 (`ai:acceptance-unmet` on an approved head), #12222's loop, a cancelled final CI, a head with only a failed `[delta]` run, a finished run without `ci/final`. Each must give an action or a named hold.
- **No-write test, phase 1:** with the fake `gh`, a `shadow` tick makes no POST, PATCH, PUT or DELETE except to `git/*` for the record.
- **Unit, phase 2:** the sweep and the shared rule give the same answer for every value; the late `ci/final` case dispatches once and never twice for one head.
- **Contract, phase 3:** for each stand-down place, one test in `on` (no write) and one in `shadow` (unchanged).
- **Race, phase 3:** two ticks with the same record; exactly one acts.
- **Existing tests:** all merge-lease, merge-train, final-CI, sweep and stall-recovery tests pass unchanged in `off` and `shadow`.
- **In production:** the shadow comparison in [Rollout](#rollout).

## Risks & Mitigations

- **The controller merges something it should not.** It calls the existing guarded merge functions only, merges are bound to the reviewed head, and `ai-review/head-gate`, `ci/final` and `pr-body-lint` stay required by the branch ruleset.
- **Old and new actors both act.** Standing down and acting use the same variable and the same file check, actions are claimed first, and the merge lease still allows only its set number of holders.
- **The controller stops and nothing moves.** `_mc_owns` returns 1 when a file is missing. If the record shows no completed tick for 60 minutes, `_mc_owns` also returns 1 and the old actors resume. The record is read once per process, and a failed read returns 1.
- **A wrong rule is applied to every PR at once.** Seven days of `shadow` on real PRs come first, and the switch back takes one tick.
- **One more layer on top of 26,828 lines.** ACCEPTED: the old deciders are needed for the fallback at first. Their removal is a separate owner decision after 14 clean days in `on`.
- **More API calls.** At most 1 GraphQL query per 25 PRs, 1 run listing, and 1 read per head missing from it, per tick. With the controller `on`, the per-PR reads of the actors that stand down go away.
- **A tick is 15 minutes away.** ACCEPTED: PRs that are ready when their review ends still merge at once, and a PR close runs the same step immediately.
- **The code this describes changes before it is built.** The implementer re-checks every named function against `main`; names were read at `ba93e754`.

## Rollout

1. Phases 1 to 3 merge in any order. After phase 1 the controller runs in `shadow` in coding-workflows. Nothing changes for PRs, apart from phase 2's two repairs.
2. **Shadow period, at least 7 days.** It passes when all of these hold:
   - every approved PR has a decision on every completed tick;
   - no `merge` decision was made for a PR whose existing guards refused it at that head for a lasting reason;
   - each PR that needed a stall-judge decision has a controller action or named hold from before that decision.
3. **Switch on.** Setting `MERGE_CONTROLLER_MODE=on` in coding-workflows is a repository-variable change and needs the owner's go, asked with the shadow numbers.
4. **Watch for 7 days** against the goals. A wrong merge, or two PRs stalled without a named hold, returns the mode to `shadow`.
5. **Afterwards, as separate owner decisions:** remove the old deciders and their settings; turn the controller on in consumers listed in `.github/ai/consumer_repos.json` (§14).

coding-workflows runs its pipeline from `promote-candidate`, which follows `main` after CI, so each phase is live there within hours and needs no stable release.

## References

- Single faults in this area: #11331, #11420, #11787, #12216, #12222, #12227, #12229
- Earlier merge-lease work: #9983, #9987, #10098, #10963, #11227, #11263, #11419
- Final CI: #10489, #10712, #10925, #11092
- `README.md` settings table: `MERGE_LEASE_*`, `FINAL_CI_*`
