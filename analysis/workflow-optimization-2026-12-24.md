<!-- workflow-log-analysis: window_start=2026-12-23T19:27:28Z window_end=2026-12-24T00:34:38Z run=51474205513 -->
## Executive Summary

- **Data gap:** the run-logs directory (`/home/runner/work/_temp/workflow-log-output`) is not mounted in this sandbox. Everything below comes from `analysis_context.json` (run rows, `cost_telemetry`, `ai_memory`, `resolver_terminal`, `log_summary`) and the current repository code. Coverage shows no failed or truncated repositories (`repositories_failed: []`, `repositories_truncated: []`).
- **Stable is frozen far behind main, and that is why fixes don't reach consumers.** Impact: high. Confidence: medium; the root cause of the TG failures is an inference.
  - Promote cycle run 51471785050 logged `PROMOTE_CYCLE_PENDING_FIXES count=123` and "compare payload truncated: 300 files, 360 commits" since stable 194b604.
  - Consumer pollers run `SCRIPT_REF 194b6045`. The consumer caller uses `tg_group_pool.yml@stable` (fixture in `tests/test_activation_cross_repo.py:59`).
  - In shubhodeep1/tele-funtoken-msg-scoring, `AI TG Group Pool` failed 5 of 5 runs (100%) at "Verify trusted Telegram group pool support". The fixes for this (tag-peel #11620, reason tokens PR 11694/11777) are on main only.
  - Fix: add a stable-lag line and warning to the promote cycle, and get the candidate promoted. This report's emitter-side fixes also only reach consumers after promotion.
- **One failed conflict-resolver run was 23% of the window's Claude spend.** Run 51436257749 (tele-funtoken, `AI Review [pr:6915]`) spent $6.35 of $27.35, with 2 attempts, `exit_class=provenance` and a 2,220 s step. Fix: add a `RESOLVER_PROVENANCE_RETRY outcome=` line so `RESOLVER_PROVENANCE_RETRY_MAX` (0..1) can be tuned from data. Potential saving: about $3 per provenance-terminal run. Confidence: low-medium.
- **AI-memory force-tick fail-open has no reason.** 20 `force-tick-get`/`force-tick-put` fail-opens across 4 tele-funtoken runs, and no other op failed open. Fix: add a fixed `reason` token to each fail-open telemetry JSON in `scripts/memory_helpers.sh`. Impact: diagnostic. Confidence: high.
- **Wall-clock time is not explained by model time.** Validate run 51437344994 had a 3,731 s job with 37.8 s of Claude time. Implement run 51427670588 took 9,623 s with 9.1 s of Claude time. Fix: the collector records `slowest_step` from job JSON it has already fetched. Impact: targets about 1 to 2.5 hours per slow run. Confidence: medium.
- **The CI failing-test field misses the poll suite.** CI run 51426914225 failed in `orchestrate-poll (3)` with no `failure_point.failing_test`. The poll runner prints `  FAIL  <name>:` and a summary line, not pytest `FAILED tests/...`. Fix: parse the summary line into `failing_test_case`. Confidence: high.
- **Two smaller diagnostics.**
  - `Unblock judge #11846` (run 51422940411) failed with no structured reason. Fix: add an `UNBLOCK_SUPPORT_RESOLVE` reason line. Confidence: medium.
  - 10 implement Semble `binary-unavailable` runtime fallbacks can't be tied to a target. Fix: surface `semble_targets` in the run view. Confidence: medium.

## Speed Optimizations

**S1. Collector `slowest_step` for slow and failed runs.** This is a critical-path enabler, not a micro-optimization.
- **Evidence:**
  - tele-funtoken validate run 51437344994: job `validate / validate` took 3,731 s. Claude took 37.8 s (`claude_duration_ms=37766`, 10 turns). The failing step "Enforce validation outcome" took 0 s.
  - Successful validate runs 51457486902 (3,558 s) and 51438137694 (3,191 s) have `claude_calls=0`.
  - coding-workflows implement run 51427670588 took 9,623 s with one SUMMARISER call of 9.1 s.
  - The validate family p50 is 3,374.5 s.
- **Root cause:** `failure_point` records only the failing step (`scripts/collect_workflow_logs.py:1651-1685`). The step that actually used the time is never named. Successful runs have no step data at all.
- **Exact change:** in `compute_run_metrics()`, for runs whose jobs JSON is already fetched (the same source as `runner_wait_seconds_*` and `runner_slots_by_family`), add `slowest_step: {job, step, seconds}`. Use `_step_duration_seconds()`, and pass it through `scripts/analyze_workflow_logs.py`. No new API calls.
- **Estimated savings:** this is diagnostic. It points at about 3,200 to 3,700 s per validate run and up to about 9,600 s per slow implement run. The next window can then size a real fix. Inference: "Run validation process" or a wait step is the likely culprit.
- **Risk:** low. It is collector-only and fails open.

Finding check: new — no prior verdict for a step-level time breakdown. The 12-14 R5 row (applied) added only failing-step duration. Evidence: runs 51437344994 and 51427670588.

Dropped by the findings check (counted in the Appendix):
- CI runner wait (p50 711 s, p95 3,639 s, 6 runs) and CI re-sharding: decided at report lines 2445 and 2460.
- Semble bootstrap latency (average 59.4 s, 5 bootstraps) and an index cache: decided at line 2445.
- Release-gate leg timeout from issue #11878: already fixed by #11819 in `.github/workflows/test-and-mark-stable.yml:1913-1922`.

## Cost Optimizations

**C1. Provenance retry outcome line, so `RESOLVER_PROVENANCE_RETRY_MAX` can be tuned.**
- **Evidence:**
  - Run 51436257749, `resolver_terminal`: `attempts=2 exit_class=provenance fp_violations=0 markers=0 integration_sync=true pr=6915 rc=1`.
  - `CONFLICT_RESOLVER:success:result_success: 2`, $6.347, 10.5M cache-read tokens, 85,158 output tokens, 90 turns.
  - Step "Run Codex resolver, validate, stage, commit" took 2,220 s.
- **Root cause:** `RESOLVER_PROVENANCE_RETRY_MAX` defaults to 1 (`scripts/review_conflict_resolve.sh:791-801`), so every provenance failure buys a second full attempt. Nothing logs whether the retry ever recovers. Today only `RESOLVER_PROVENANCE_COMBINED` and `RESOLVER_PROVENANCE_PARK` exist (lines 4119-4307).
- **Exact change:** after the retry's provenance verification, emit `RESOLVER_PROVENANCE_RETRY attempt=<n> outcome=recovered|repeat regions=<n> integration_sync=<bool>`. Use fixed tokens only and make no API call. After two weeks of data, set `RESOLVER_PROVENANCE_RETRY_MAX=0` for integration-sync PRs if `recovered` stays near 0.
- **Estimated savings:** about $3 and about 18 minutes per provenance-terminal run, which is half of this run.
- **Quality risk:** none from the line itself. The later knob change must be gated on the recovery data.

Finding check: recurring — the 12-21 C1 verdict says "applied via R2", which added only `head=`/`base=` on `RESOLVER_TERMINAL` (PR 11698). Run 51436257749 still shows a two-attempt provenance terminal costing $6.35.

**Model-spend picture (no change proposed):**
- Claude: $27.35 over 32 calls. By family:

| Family | Spend |
|---|---|
| review_autofix | $13.70 |
| implement | $5.33 |
| orchestrate_poll | $2.42 |
| clarify | $1.63 |
| plan | $1.13 |
| validate | $1.06 |
| clarify_respond | $1.03 |
| orchestrate | $0.96 |
| security_audit | $0.10 |

- OpenRouter: 8 calls, 2.32M total tokens, all in review run 51467562994.
- Codex: 0 calls.
- `BREAK_GLASS`: 0. `CONTEXT_BUDGET_WARN`: 0. There is no prompt-size pressure.

**Semble value:**
- 5 queries returned 112,081 bytes from 28 sources, with `static_dup_bytes=0`. That is about 4 KB per source with no duplicated static context, so Semble adds targeted context rather than noise.
- The cost is time: 297 s of bootstrap for 5 queries (59 to 97 s each; for example 96.9 s for one 10.6 KB query in poll run 51439934812).
- The cache remedy was decided previously (dropped).

**Serena:** 0 queries and 2 `disabled` fallbacks (validate run 51437344994). It is neither adding work nor replacing it.

## Reliability Improvements

**R1. Surface stable lag in the promote cycle and treat promotion as the fix path for consumer failures.**
- **Evidence:**
  - TG pool failures: 51429023653, 51440422699, 51451602983, 51462035855, 51474354206. All 5 failed at "Verify trusted Telegram group pool support", hourly, in 11 to 39 s each.
  - Consumer pollers (binance 51469397504, bitsafe 51469827459, fbc 51469256489, fun-token 51470152785, mongo 51471927757, multi-user 51470386865) all run `SCRIPT_REF 194b6045ffb308f625bf1008aca09f8d7300ebf1`.
  - Promote cycle 51471785050: `PROMOTE_CYCLE_PENDING_FIXES count=123`, 360 commits behind. Operator steps: `unverified=1, no_source_sha=13, human_steps=6` ticked none.
  - Follower 51473785073: `outcome=frozen`.
- **Root cause (inference):** the caller pins `tg_group_pool.yml@stable`, so it runs stable's copy. On main the resolve step peels annotated tags (`.github/workflows/tg_group_pool.yml:150-165`, #11620). Stable predates that fix, so `HEAD != support_sha` fails verification. The reason tokens (lines 191-206) are also main-only, which explains why no `TG_GROUP_POOL_SUPPORT_VERIFY` line identifies the failure.
- **Exact change:** in `scripts/promote_main_cycle.sh`, beside `PROMOTE_CYCLE_PENDING_FIXES` (line 961), emit `PROMOTE_CYCLE_STABLE_LAG stable=<sha7> commits_behind=<n> age_h=<n>`. Take the values from the compare response it already fetches (`total_commits`, and `base_commit.commit.committer.date`). Emit `::warning::` when `age_h` exceeds `PROMOTE_STABLE_LAG_WARN_HOURS` (default 72, per §8). This adds 0 API calls.
- **Expected impact:** promotion lag becomes visible as one measured signal. Promoting candidate 8281ab0d should end the 100% TG failure rate (inference) and ship 123 pending fixes to 7 repositories.
- **Fail-open:** log and warning only, with no gating.

Finding check: recurring — 12-21 R1 and 12-22 R3 (TG reason tokens, PR 11694/11777) are recorded as applied, and the 12-21 doc marks #11620 as fixed on the ref. TG pool still fails 5 of 5 in this window because consumers run the frozen stable copy. No prior verdict exists on stable lag itself.

**R2. Add a fixed `reason` to force-tick memory fail-open telemetry.**
- **Evidence:** fail-opens per tele-funtoken run:

| Run | Workflow | fail-opens | Split |
|---|---|---|---|
| 51437344994 | validate | 4 | get 2, put 2 |
| 51457486902 | validate | 4 | get 2, put 2 |
| 51438137694 | validate | 4 | get 2, put 2 |
| 51436257749 | review | 8 | get 4, put 4 |

  No other op failed open, and no `fail_open_stderr_categories` were collected.
- **Root cause:** each failure branch of `memory_force_tick_get` and `memory_force_tick_put` (`scripts/memory_helpers.sh:858-1059`) emits the same `{"op":"force-tick-get","ok":false,"fail_open":true,...}` payload. The cause (remote URL, clone, decode, ensure-branch, stage, push, unknown argument) is only in `_memory_warn` stderr text.
- **Exact change:** add a fixed token per branch, for example:
  ```bash
  _memory_telemetry '{"op":"force-tick-get","ok":false,"fail_open":true,"source":"shell","reason":"clone"}' >&2
  ```
  Use `remote_url`, `clone`, `decode`, `ensure_branch`, `stage`, `push` and `unknown_arg`. Add `reason` to the collector's `fail_open_ops` breakdown.
- **Expected impact:** these opaque fail-opens (20 in this window) become classified, so we can tell a masked broken rollout from a transient failure.
- **Fail-open:** unchanged, because the field is additive.

Finding check: recurring — 12-14 M1 (`fail_open_ops` / `fail_open_stderr_categories`, PR 11619) is applied. This window still shows 20 fail-opens with no category.

**R3. Structured reason line in the unblock-judge support resolve.**
- **Evidence:** run 51422940411, `Unblock judge #11846`. The job took 4 s and the failing step "Resolve trusted unblock support commit" took 0 s. That is 1 of 12 runs in the family (8.3%).
- **Root cause:** `.github/workflows/unblock_judge.yml:63-95` has four or more distinct exits (identity not approved, main not confirmed protected, stable tag unavailable, annotated tag unavailable). They print only `::error::` text, so the collector cannot classify them.
- **Exact change:** before each `::error::`, print `UNBLOCK_SUPPORT_RESOLVE outcome=fail reason=identity|main_unprotected|stable_tag_unavailable|annotated_tag_unavailable|not_commit`. Use fixed tokens with no ref or SHA, mirroring #11776. Print `outcome=ok` on success. No API change.
- **Expected impact:** the next occurrence is classified on first read. This caller is coding-workflows itself, so the line ships without waiting for promotion.
- **Rollback:** delete the echo lines.

Finding check: new — no prior verdict on `unblock_judge.yml` diagnostics. Evidence: run 51422940411.

**R4. Parse the poll runner's failure summary into `failure_point.failing_test_case`.**
- **Evidence:** CI run 51426914225 (`CI [pr:11794]`) failed in `orchestrate-poll (3)` / "Orchestrate poll process unit tests" at 887 s of a 912 s job. `failure_point` has no `failing_test`.
- **Root cause:** `CI_PYTEST_FAILED_LINE_RE` and `CI_TRACEBACK_TEST_FRAME_RE` (`scripts/collect_workflow_logs.py:154-163`) expect pytest output. The poll suite runs `python3 tests/test_orchestrate_poll_process.py`, which prints `  FAIL  <name>:` and the out-of-group summary `orchestrate-poll shard N exit R failed tests: a, b` (`.github/workflows/ci.yml:2654-2698`). Even a matched path would always be the same file.
- **Exact change:** in `_ci_failing_test_from_full_logs`, add a regex for `^orchestrate-poll shard \d+ exit \d+ failed tests: ([A-Za-z0-9_]{1,120})`. Store the first name as `failing_test_case`, validated against `[A-Za-z0-9_]`.
- **Expected impact:** every orchestrate-poll CI failure names its test (orchestrate-poll is the CI critical path).
- **Fail-open:** if nothing matches, the field is absent.

Finding check: recurring — 12-22 R4 (`failing_test`, PR 11748) is applied, but CI failure 51426914225 in this window has no value because the format differs.

**Not recommended:**
- CI run 51441735944 (`CI [pr:11860] [delta]`) failed "Checkout repository" after 23 s. `tests-main-delta` checks out `refs/pull/11860/merge` (`ci.yml:6129-6134`). A missing merge ref on an unmergeable PR is an inference only. With one occurrence and no logs, there is no recommendation.
- Validate 51437344994 `needs_fixes` (self-heal 0/2) is correct gating. Tracking 6911 validated green in run 51457486902 later.
- Semble: 36 contract-test fallbacks (CI, reason `unknown`) are synthetic noise and are already separated as `semble_contract_test_fallbacks`. The 10 runtime fallbacks are covered in the Prompt Cache section.

## AI Memory Health

`AI_MEMORY_TELEMETRY`, aggregated from the run rows' `ai_memory` (raw lines were unavailable because the logs directory is missing):

| Run | Repo / workflow | retrieve | hits | est. tokens | keyword_method | fail_open | push_retries_max |
|---|---|---|---|---|---|---|---|
| 51427670588 | coding-workflows implement 11846 | 1 | 1 | 1,578 | plain | 0 | 0 |
| 51460131933 | coding-workflows implement 11869 | 1 | 1 | 1,599 | plain | 0 | 1 (`non_fast_forward`) |
| 51436257749 | tele review pr:6915 | 1 | 0 | 323 | llm | 8 (force-tick) | 0 |
| 51437428976 | tele review pr:6849 | 1 | 0 | 323 | llm | 0 | 0 |
| 51437344994 / 51457486902 / 51438137694 | tele validate | 0 | — | — | — | 4 each (force-tick) | 0 |
| 51439934812 | tele orchestrate_poll | 0 | — | — | — | 0 | 0 |

- **Retrieves:** hit rate 2/4 (50%). Average `estimated_tokens` is 956. The retrieval budget is not in the rows. Methods: `plain` 2, `llm` 2, `none` 0.
- **Zero-record retrieves:** both are tele-funtoken reviews using `llm` keywords and returning 323 tokens. This is likely an empty or no-match corpus for those PRs (inference).
- **Disabled and unavailable:** `enabled:false` 0, `unavailable` 0.
- **Push retries:** max 1, with one `non_fast_forward`. That is healthy.
- **Fail-open:** every fail-open (20 in total) is a force-tick op. Fix proposed in R2.

## GH API Call Audit

- **Measured hotspot:** Review Autofix Sweep run 51468942402 logged `GH_PAT_BUDGET phase=end remaining=4200 used_in_job=13 calls_in_job=42 paginated_in_job=15` (`calls_by_token=pat:35,github_token:7`).
  - Per-step calls: `sweep_enumerate:16, sweep_final_ci:13, sweep_ci_cancelled_rerun:7, sweep_nonretryable_backfill:3, sweep_security_holds:2`.
  - It dispatched nothing (`candidates=8`, all skipped).
  - 42 calls per sweep with 4,200 remaining is well inside budget.
- **Other observed calls:** workflow integrity run 51472477719 made 1 commit-status POST. The unblock judge resolve makes up to 3 `gh api` reads per run. No HTTP 429 or secondary rate limit appears in any `log_summary`.
- **No batching recommendation this window:** one sweep sample is not enough to show per-item redundancy in `sweep_final_ci`.
- **§14 cross-check of this report's proposals:**
  - R1 reuses the promote cycle's compare payload (0 new calls).
  - S1 and R4 are collector-only, reading data already fetched (0 new calls).
  - R2, R3 and C1 make no API calls.

## Prompt Cache & Memory System

- **Overall:** `claude_cache_hit_rate` is 0.915 (26.53M read, 2.48M write). OpenRouter `cache_hit_rate` is 0.705 at coverage 1.0 (1.62M read, 0.32M write, 8 calls, review run 51467562994).
- **Healthy multi-turn families:**

| Family | Claude cache hit rate |
|---|---|
| implement | 0.963 |
| review_autofix | 0.910 |
| conflict resolver (run 51436257749) | 0.971 |
| security_audit | 0.891 |
| validate | 0.851 |

- **Fragmentation in short calls:**

| Family / run | Hit rate | Cache write | Cache read | Calls / turns |
|---|---|---|---|---|
| orchestrate 51473391762 | 0.242 | 111,348 | 35,474 | 2 / 2 |
| plan 51472010030 | 0.612 | 131,884 | 207,884 | — / 4 |
| clarify_respond 51471165026 | 0.741 | — | — | — |

  Calls with one or two turns pay the cache-write premium on a prefix that is seldom re-read. No change is proposed: the logs that would show prefix structure are unavailable, and prompt-cache instrumentation was rejected earlier (dropped as previously decided).
- **`CONTEXT_BUDGET_WARN`:** 0. Prompt growth is not eroding cache value.

**P1. Surface Semble fallback targets in the run view.**
- **Evidence:** 10 runtime `SEMBLE_FALLBACK reason=binary-unavailable` in implement runs: 6 in run 51427670588 and 4 in run 51460131933. `semble_fallbacks_excluding_disabled=10`, so `cause` is not `disabled`.
- **Root cause:** `scripts/cost_audit.py` already computes per-run `semble_targets`, but `scripts/analyze_workflow_logs.py:290-293` copies only `semble_fallback_reasons`. Repeated fallbacks can't be tied to a target, which is what proves whether the 12-11 `semble_should_query` gate covers every call site.
- **Exact change:** copy a bounded `semble_fallback_targets` map ({target: count}, same sanitizer and cap) into the run view.
- **Impact:** the next window can confirm or deny a missed gate site. Gating it would save repeated lazy-bootstrap probes per implement run.

Finding check: recurring — the 12-11 C2 row (the `semble_should_query` gate plus `cause=`, PR 11173) is applied, yet 6 and 4 runtime fallbacks per implement run persist.

## Orchestrator Health

- **Clarify loop for issue #11878 (coding-workflows):**
  - clarify 51470435829 (292 s, 00:10)
  - clarify_respond 51471165026 (406 s, auto-answer "Q1: A — close as not planned")
  - plan 51472010030 (498 s, 00:20)
  - Each comment also fanned out 4 or 5 skipped sibling runs, for example at 00:21:31, 00:27:06 and 00:33:38.
  - The issue's subject (release-gate leg at 45m14s) is already fixed by #11819. Whether planning should run after a "close" answer can't be verified without logs. This is an observation, not a recommendation.
- **Integration sync:** tele-funtoken PR 6915 reached the provenance terminal and was parked (run 51436257749). The cost signal is covered in C1.
- **Validate loop:** tracking 6911 went from `needs_fixes` (51437344994, cycle 1, self-heal 0/2) to green (51457486902) in about 2 hours. That is healthy.
- **Sweep:** all 8 candidates were held. Holds: `PRIORITY_LANE_HOLD pr=11798 age_min=60`, `VERDICT_WAIT_SKIP` for 11798 and 11794 (`final_ci_merge_pending`), and `skipped_merge_lease_wait=1`. Two wedged runs (47900176961, 47900652161, about 388 h) are correctly ignored. The opt-in reaper exists in `scripts/review_autofix_sweep_reaper.sh`.
- **Release health (main concern):** stable is frozen with 123 pending fixes. Operator-step issue 10858 has 25 keys unverified with `secret=absent`. This is R1.
- **Indicators to track:**
  - `PROMOTE_CYCLE_STABLE_LAG age_h` (new, R1)
  - `PROMOTE_CYCLE_PENDING_FIXES count`
  - `RESOLVER_TERMINAL exit_class=provenance` count per PR, using `head=`/`base=` for repeats
  - `RESOLVER_PROVENANCE_RETRY outcome` ratio (C1)
  - `VERDICT_WAIT_SKIP` / `PRIORITY_LANE_HOLD` age

## Pipeline Flow Bottlenecks

Ordered by end-to-end impact:

1. **Release propagation (stable to consumers):** 360 commits and 123 fixes are blocked. Every consumer-side fix, including the TG pool and the R2 emitter change, waits on it. This is R1.
2. **Compute in validate and implement:** validate p50 3,374.5 s and p95 3,790 s. Slow implement runs took 9,623 s (51427670588) and 4,951 s (51460131933). Model time explains under 1% of the validate job. S1 identifies the step.
3. **Queueing:**
   - CI runner wait p50 711 s and p95 3,639 s (6 runs, 232 jobs, 147,117 slot-seconds). Slow CI runs took 4,539 to 9,074 s (for example 51430718583).
   - Hosted-runner saturation ("All GitHub-hosted runners with label [ubuntu-26.04] are busy") added 109 s, 160 s, about 130 s and 33 s to small jobs: pr-checks 51474094296 and 51472894496, cancel-on-pr-close 51473781335, promote follower 51473785073.
   - review_autofix runner wait p50 61 s, p95 309 s.
   - No new recommendation: CI queue and sharding were decided earlier, and pr-checks is already one folded job (`pr-checks.yml:176-190`).
4. **Review and merge/conflict:** review_autofix p50 204.5 s and p95 2,923 s. The conflict resolver took 2,220 s on a run that parked (C1).
5. **Retry overhead:** `retries=0` on every run. There were 57 cancellations, which are normal replacements of pending runs by concurrency groups.

## Per-Repo Breakdown

### shubhodeep1/coding-workflows
- **Volume:** 895 runs: 292 success, 3 failures (0.34%), 40 cancelled, 560 skipped or other. p50 7 s, p95 1,769 s.
- **Bottlenecks:** CI runner wait and duration (up to 9,074 s), slow implement runs (9,623 s), review p95 about 3,000 s.
- **Failures:** CI poll unit test (51426914225), delta checkout (51441735944), unblock judge (51422940411).
- **Cost:** $17.53 of Claude, mostly review_autofix.
- **Actions:**
  1. R1: stable-lag line in the promote cycle.
     Finding check: recurring — TG fixes are recorded as applied but don't ship because stable is frozen (run 51471785050: 123 pending).
  2. R4: poll-suite failing test case.
     Finding check: recurring — 12-22 R4 applied; run 51426914225 has no value.
  3. R3: unblock-judge reason line.
     Finding check: new — no prior verdict; run 51422940411.

### shubhodeep1/tele-funtoken-msg-scoring
- **Volume:** 323 runs: 134 success, 7 failures (2.17%), 14 cancelled. p50 11 s, p95 1,257 s.
- **Failures:** TG pool 5 of 5. Validate `needs_fixes` (a correct gate). Resolver provenance terminal on PR 6915.
- **Cost:** $7.41, of which $6.35 is run 51436257749.
- **Actions:**
  1. R1 (promotion unblocks the TG pool).
     Finding check: recurring — 5 of 5 failures at the verify step despite PR 11694/11777 and #11620.
  2. C1: provenance retry outcome line.
     Finding check: recurring — the 12-21 C1 verdict (applied via R2), still $6.35 in this window.
  3. R2: force-tick fail-open reason.
     Finding check: recurring — M1 applied; 20 fail-opens with no category.

### shubhodeep1/binance-blessings
- **Volume:** 135 runs, 0 failures, 3 cancelled. p50 11 s, p95 1,314 s.
- **Bottlenecks:** AI Review runs up to 2,413 s (51466178683). Poller runs of 598 to 1,487 s at `SCRIPT_REF 194b6045`.
- **Action:** R1, because the consumer runs the stable copy.
  Finding check: recurring — evidence as in R1 (poller 51469397504 pins 194b6045).
- No other action is supported by evidence.

### shubhodeep1/fun-token-multi-chain
- **Volume:** 29 runs, 0 failures. p50 446 s, p95 722 s.
- **Cost:** $2.42 Claude in poller run 51470152785 (796 s, cache hit 0.914).
- **Action:** R1.
  Finding check: recurring — the poller pins 194b6045 (run 51470152785).
- No other action is supported.

### shubhodeep1/mongo-explorer
- **Volume:** 27 runs, 0 failures. p50 148 s, p95 593 s. No model spend.
- **Action:** R1.
  Finding check: recurring — the poller 51471927757 pins 194b6045.
- No other action is supported.

### shubhodeep1/multi-user-ai-agent
- **Volume:** 27 runs, 0 failures. p50 265 s, p95 708 s. The poller waited about 100 s for a do-runner (51470386865).
- **Action:** R1.
  Finding check: recurring — the poller 51470386865 pins 194b6045.
- No other action is supported.

### shubhodeep1/fbc_shutdown
- **Volume:** 27 runs, 0 failures. p50 144 s, p95 217 s. About 75 s of runner pickup in 51469256489.
- **Action:** R1.
  Finding check: recurring — the poller 51469256489 pins 194b6045.
- No other action is supported.

### shubhodeep1/bitsafe.io
- **Volume:** 27 runs, 0 failures. p50 245 s, p95 682 s.
- **Action:** R1.
  Finding check: recurring — the poller 51469827459 pins 194b6045.
- No other action is supported.

## Metrics Appendix

**Runs and durations**

| Scope | Runs | Success | Failure | Cancelled | Other / skipped | p50 s | p95 s |
|---|---|---|---|---|---|---|---|
| All | 1,490 | 631 | 10 (0.67%; 1.56% of concluded) | 57 | 792 | 10 | 1,401 |
| coding-workflows | 895 | 292 | 3 | 40 | 560 | 7 | 1,769 |
| tele-funtoken-msg-scoring | 323 | 134 | 7 | 14 | 168 | 11 | 1,257 |
| binance-blessings | 135 | 68 | 0 | 3 | 64 | 11 | 1,314 |
| fun-token-multi-chain | 29 | 29 | 0 | 0 | 0 | 446 | 722 |
| mongo-explorer | 27 | 27 | 0 | 0 | 0 | 148 | 593 |
| multi-user-ai-agent | 27 | 27 | 0 | 0 | 0 | 265 | 708 |
| fbc_shutdown | 27 | 27 | 0 | 0 | 0 | 144 | 217 |
| bitsafe.io | 27 | 27 | 0 | 0 | 0 | 245 | 682 |

**Selected families**

| Family | Runs | Fail | p50 s | p95 s | Runner wait p50 / p95 s |
|---|---|---|---|---|---|
| ci | 49 | 2 | 574 | 5,030 | 711 / 3,639 |
| review_autofix | 156 | 1 | 204.5 | 2,923 | 61 / 309 |
| validate | 4 | 1 | 3,374.5 | 3,790 | 97 / 97 |
| orchestrate_poll | 167 | 0 | 443 | 1,925 | 0 / 0 |
| tg_group_pool | 5 | 5 | 14 | 34 | 1 / 27 |
| unblock_judge_dispatch | 12 | 1 | 80.5 | 170.5 | 190 / 190 |
| workflow_failure_heal | 193 | 0 | 1 | 10 | n/a (192 skipped) |

**Review telemetry and tokens**

| Metric | Value |
|---|---|
| `cache_hit_rate` (OpenRouter, coverage 1.0) | 0.705 |
| `claude_cache_hit_rate` | 0.915 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` | 10,500 / 8,217,020 |
| `break_glass_count` / `context_budget_warn_count` | 0 / 0 |
| Claude calls / turns / cost | 32 / 305 / $27.35 |
| Claude input / output / cache read / cache write | 476 / 212,946 / 26,534,305 / 2,476,550 |
| OpenRouter calls / prompt / completion / total | 8 / 355,190 / 24,930 / 2,316,944 |
| OpenRouter cache read / write | 1,615,180 / 321,644 |
| Codex calls / tokens | 0 / 0 |

**GH API**

| Source | Calls | Notes |
|---|---|---|
| Sweep 51468942402 | 42 (pat 35, github_token 7), 15 paginated / 18 pages | remaining 4,200; top step `sweep_enumerate` 16 |
| Integrity 51472477719 | 1 POST | commit status |
| 429 / secondary rate limit | 0 observed | across all `log_summary` rows |

**Semble / Serena**

| Metric | Value |
|---|---|
| Semble queries / bytes / sources / static_dup_bytes | 5 / 112,081 / 28 / 0 |
| Semble bootstraps / failed / unused / total ms | 5 / 0 / 0 / 297,145 |
| Semble fallbacks (contract-test / runtime) | 46 (36 `unknown` in CI / 10 `binary-unavailable` in implement) |
| Serena queries / response bytes / tool calls | 0 / 0 / 0 |
| Serena fallbacks | 2 (`disabled`, validate 51437344994) |

Semble activity by workflow:

| Workflow (run) | Queries | Bytes | Sources | Bootstrap ms |
|---|---|---|---|---|
| tele validate 51437344994 | 1 | 9,217 | 3 | 59,217 |
| tele review 51436257749 | 1 | 24,595 | 2 | 79,313 |
| tele poller 51439934812 | 1 | 10,609 | 3 | 96,879 |
| cw review 51467562994 | 2 | 67,660 | 20 | 61,736 |

MCP availability by target (Serena probes):

| Target | probe_ok | probe_failed | probe_skipped |
|---|---|---|---|
| (none observed) | 0 | 0 | 0 |

Other MCP servers observed: none.

**Findings check**

| Status | Count |
|---|---|
| new | 2 (S1, R3) |
| recurring | 5 (R1, R2, R4, C1, P1) |
| reopened | 0 |
| unverified | 0 |
| dropped: already fixed on this ref | 4 (release-gate leg timeout #11819; Semble contract-test/runtime split; pr-checks fold; wedged-run guard and opt-in reaper) |
| dropped: previously decided | 6 (CI queue and sharding, lines 2445/2460; Semble bootstrap/index cache, 2445; poller `SEMBLE_AVAILABLE=false`, 2216; skipped-run decision events, 1862/2208; prompt-cache/memory instrumentation, 2287; cancellation provenance, 1292/1750) |

**Data gaps**
- `/home/runner/work/_temp/workflow-log-output` is missing from the sandbox. No `errors/`, `slow/` or `recent/` step logs or raw telemetry lines could be read.
- `success_sample_rate` is 0.07. Many `log_summary` rows note heavy truncation (up to about 2.0M characters in 51467562994).
- The retrieval token budget is not in the rows.
- No `TG_GROUP_POOL_SUPPORT_VERIFY` line exists in the evidence. This is consistent with consumers running stable's copy (inference).
- `analysis/recommendation-processing-report.md` was readable.

<!-- reviewer-findings-table v1 -->
## Reviewer Findings

Counts come from REVIEWER_FINDINGS lines in 0 of 156 review runs in the window; lines are read only from the capped sample of run logs this analysis downloaded, which favours failed and slow runs, so this is a sample, not every review run; 'lone' depends on the consolidator's merge of duplicate findings; runs reporting outcome=unavailable: 0.

Percentages (of lone findings) are shown only for reviewers with at least 20 lone findings in the window; below that, only the counts are shown.

| Reviewer | Runs | Findings raised | Lone | Lone rejected | Lone accepted |
|---|---|---|---|---|---|
| No REVIEWER_FINDINGS lines in the window | - | - | - | - | - |
