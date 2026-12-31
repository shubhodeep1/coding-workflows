<!-- workflow-log-analysis: window_start=2026-12-02T12:50:13Z window_end=2026-12-03T13:02:06Z run=47111141015 -->
I have enough evidence to write the report. The raw run-logs directory was not mounted, so all evidence comes from the analysis context, the log summaries, and the code on this ref.

## Executive Summary

- **Data gaps:** `shubhodeep1/coding-workflows` is **truncated**: the collector hit its page limit at 999 listed runs, so only part of its runs are covered. No repository failed collection. The full run-logs directory (`/home/runner/work/_temp/workflow-log-output`) was **not mounted**, so no deep-dive step log was read. Everything below rests on `analysis_context.json`, the `log_summary` fields and the code on this ref.
- **Already-merged fixes are not reaching the six consumer repos that use `cancel_on_pr_close` and the poller, because the stable release is stuck. Impact: high. Confidence: high.**
  - All six scheduled `AI Cancel on PR Close` runs (47108482026, 47108452646, 47108376522, 47108278791, 47108177788, 47108057473) ran at `SCRIPT_REF e6384379`. That is the current stable tag; the gate run 47108800286 dispatched `test-and-mark-stable.yml` "on stable (… tag at e6384379…)".
  - Each run still made a malformed GraphQL call (`Field must have selections`), retried it 5 times with backoff, and logged `could not resolve PR-state batch 1`.
  - The empty-batch guard and the GraphQL-error-is-permanent fix (11-28-2 R2 and G1) are already on this ref.
  - `test-and-mark-stable` has `2 failed attempt(s) so far, budget 3` on stable@97b88d7. The auto-release log line does not say which runs failed or why.
- **Failed review runs spent about $14.72 of Claude (21% of the $69.62 window total) and 2.31M OpenRouter tokens with no structured exit cause. Impact: high. Confidence: medium.**
  - 9 `Run reviewer models` failures in coding-workflows, plus 6 tele-funtoken runs cancelled at that step.
  - `scripts/review_run_reviewers.sh` has no exit trap and no exit line, so the cause cannot be attributed.
- **Heal intake spent $9.44 diagnosing a template-parity failure that has its own sync workflow. Impact: medium. Confidence: medium (the link between the runs is inferred from timing).**
  - Intake run 47108980130 started 4 s after main-push CI 47082477200 failed on `Live .claude/ copies match their templates`.
  - That failure is already handled by `sync-claude-live-copies.yml`.
- **The cancelled-CI rerun sweep was blind for all 18 PRs. Impact: medium. Confidence: medium.**
  - Sweep 47108383612 logged `action=skip reason=invalid_listing` for PRs 10595 through 10252.
  - `scripts/ci_cancelled_rerun.py::list_runs` raises `invalid_listing` for the whole listing on one unexpected row and does not log which field caused it.
- **Runner-pool saturation was the main latency signal, and its main cause is already fixed on this ref, so there is no new recommendation for it.**
  - Signals: CI runner wait p50 4,926 s; review_autofix runner wait p50 733 s; "All GitHub-hosted runners … are busy" in almost every summarised run.
  - The CI fan-out cap (`CI_SYSTEM_PYTHON_MAX_PARALLEL`, default 16, #10580 / PR #10583) merged in this window.

## Speed Optimizations

**1. Stop spending a runner slot on the no-op `heal-pr-reconcile` job (runner-slot win, not a critical-path win)**
- **Evidence:**
  - Run 47109015259 (`Internal: Cancel on PR Close`) took 741 s. About 6 m 49 s of that was queue wait, and the reconcile step ran under 1 s: `WORKFLOW_HEAL_PR_RECONCILE noop reason=no_heal_issue pr=10583 merged=true`.
  - Run 47108676424 took 393 s with an 86 s queue wait, logged the same `noop reason=no_heal_issue pr=10573`, and did two full checkouts that each fetched every tag.
  - The `cancel_on_pr_close` family had 203 runs in the window.
- **Root cause:**
  - In `.github/workflows/internal-cancel-on-pr-close.yml`, `heal-pr-reconcile` is a separate job gated only on `pull_request closed` and `WORKFLOW_HEAL_PR_RECONCILE_ENABLED`.
  - So it takes a runner slot on every PR close, even though most closed PRs have no heal issue.
  - There is no §26 comment above the job explaining why it is separate.
- **Exact change:** use the cheapest safe option.
  - (a) If the cancel job's permissions and secrets allow it, move the reconcile into the existing `cancel` job as a final step (§26 "fold before you add").
  - (b) Otherwise, add the §26 justification comment above the job and switch its checkout to `fetch-depth: 1` with no tags, unless the reconcile script needs history.
- **Estimated savings:**
  - One runner slot per closed PR (about 100+ per day across repos, an estimate).
  - 1–7 minutes of queue time per close at current saturation.
  - Removes one full tag fetch per close.
- **Risk:** low to medium. The reconcile writes with `GH_PAT`, so folding it must keep the job's `contents: read` token scope and the `heal-pr-reconcile-<pr>` concurrency group.

Finding check: new — no prior verdict for `heal-pr-reconcile` in `analysis/recommendation-processing-report.md`. The separate job is present at `.github/workflows/internal-cancel-on-pr-close.yml:19-26` (runs 47109015259, 47108676424).

*Not re-raised:*
- CI fan-out and runner-pool saturation: already fixed on this ref by the `max-parallel` cap at `ci.yml:4395` (#10580).
- Semble index caching: rejected twice (11-28-2 S1, 12-02-2 Speed 2) as unsafe pickle deserialization, and nothing in this window answers that.

## Cost Optimizations

**1. Skip the heal-intake LLM diagnosis for `.claude/` live-copy parity failures (about $9.44 per occurrence)**
- **Evidence:**
  - Main-push CI failed twice on job `tests-hooks-and-orchestrator`, step `Live .claude/ copies match their templates`: run 47082477200 (9,704 s, finished about 12:46:46) and run 47088149179 (8,580 s).
  - `Workflow Failure Heal Intake` run 47108980130 started at 12:46:50. Its trigger was `workflow_run conclusion=failure on CI (push, main)`.
  - That run made `claude_calls=2` with 6,195,258 cache-read and 1,002,610 cache-write tokens, costing **$9.44**. That is the entire Claude spend of the `workflow_failure_heal_intake` family in this window.
  - *Inference:* the intake was diagnosing run 47082477200. The timing and trigger match, but the intake log was not available to confirm it.
- **Root cause:**
  - The parity failure is deterministic. `tests/test_claude_template_live_parity.py` already prints `pending sync: <file>` for each drifted file.
  - The repair already exists: `sync-claude-live-copies.yml` opens or refreshes a sync PR on template pushes and alerts when that PR is held.
  - An LLM diagnosis adds nothing.
- **Exact change:**
  - In the intake job, before the Claude diagnosis runs, check whether the only failing step of the source run is `Live .claude/ copies match their templates`.
  - If so, log `WORKFLOW_HEAL intake outcome=skip reason=claude_live_copy_drift run=<id>` and stop.
  - Fail open: on any lookup error, run the normal diagnosis.
  - The line uses the existing `WORKFLOW_HEAL` prefix with new tokens. If it is treated as a new key, register it through an `agents.d/` fragment.
- **Estimated savings:**
  - $9.44 observed in one occurrence. The second parity failure (47088149179) finished at 13:01:59, at the edge of the window.
  - Also saves one intake runner slot (284 s, about 2 min of it queued).
- **Quality risk:** low. Parity drift still reaches a human through the sync workflow's held-PR alert, and every other failing step keeps the full diagnosis.

Finding check: new — no prior verdict on heal-intake cost or parity routing in `analysis/recommendation-processing-report.md`. The intake has only `is_deterministic_failure` (`scripts/workflow_failure_heal.py:6960`), which keys on `failure_reason`, not on the failing step (runs 47108980130, 47082477200).

**2. Failed reviewer runs: about $14.72 of Claude and 2.31M OpenRouter tokens with no attributable cause**
- **Evidence (failed `review_autofix` runs that have cost telemetry):**

  | Repo | Run | Claude cost |
  |---|---|---:|
  | coding-workflows | 47068115685 | $2.20 |
  | coding-workflows | 47056573890 | $1.64 |
  | coding-workflows | 47100646872 | $2.69 |
  | coding-workflows | 47100403721 | $3.43 |
  | coding-workflows | 47090700950 | $1.19 |
  | tele-funtoken | 47054359767 | $0.81 |
  | tele-funtoken | 47080414341 | $1.81 |
  | tele-funtoken | 47063195331 | $0.95 |

  - Total: $14.72, 21.1% of the window's $69.62 Claude spend.
  - Across all 10 failed reviewer runs with telemetry, OpenRouter total tokens were 2,310,498.
  - Every one also paid a 46–109 s Semble bootstrap.
- **Root cause:** unknown. The step emits no exit-cause line; see Reliability 2.
- **Exact change:** the exit diagnostic in Reliability 2. Once the cause classes are known, change only the dominant class.
- **Estimated savings:** if half of these failures turn out to be avoidable, about $7 per day of Claude spend (an estimate).
- **Quality risk:** none. The change is diagnostic only.

Finding check: new — no prior verdict on reviewer-step exit attribution. `scripts/review_run_reviewers.sh` has no `trap` and no exit line on this ref (runs listed above).

**Model, Semble and Serena assessment (no change proposed)**
- **Claude spend:** $69.62 total, of which review_autofix is $59.31 (85%).
- **Cache-hit rate:** overall 0.815. tele-funtoken is at 0.893; coding-workflows is at 0.592, pulled down by the failed runs above.
- **Semble is adding useful context without noise:**
  - 18 queries, 283,841 bytes, about 15.8 KB per query, about 7.1 sources per query.
  - `static_dup_bytes=0`, `echo_lines_dropped=0`, 0 runtime fallbacks.
  - 15.8 KB is roughly 4k tokens against an average of about 107k OpenRouter prompt tokens per call, so it is under 4% of the prompt.
  - Its cost is the bootstrap: about 68.7 s per review run, 20.6 min in total.
- **Serena:** disabled (`SERENA_ENABLED: false` in the run summaries). Zero queries, so it cannot be assessed.

## Reliability Improvements

**1. Stable promotion lag keeps already-fixed bugs live in six consumer repos**
- **Failure evidence:**
  - Six scheduled `AI Cancel on PR Close` runs, one per consumer repo: fun-token-multi-chain 47108482026, binance-blessings 47108452646, mongo-explorer 47108376522, multi-user-ai-agent 47108278791, bitsafe.io 47108177788, fbc_shutdown 47108057473.
  - Each logged `gh command failed after 5 attempts: gh api graphql`, with `Field must have selections … $owner declared but not used` and `could not resolve PR-state batch 1; preserving affected runs`.
  - Each spent 16–30 s in backoff.
  - All six ran at `SCRIPT_REF e6384379`.
  - The fbc_shutdown poller run 47110633211 also logged that an optional support script was missing at `e6384379`, so the "merge-train release will be skipped this tick".
  - Gate run 47108800286 logged `Retrying test-and-mark-stable.yml on stable@97b88d7…: 2 failed attempt(s) so far, budget 3` and `AUTO_RELEASE_QUEUE_CHECK … queued=19`.
- **Root cause category:** release or deployment lag.
  - The fixes are on this ref: the `grep -Eq '^[0-9]+$'` empty-input guard plus `[ "${alias_count}" -gt 0 ] || continue` at `.github/workflows/cancel_on_pr_close.yml:242-262`, and the GraphQL patterns in `_is_gh_permanent_failure` at `scripts/gh_helpers.sh:2135`.
  - Consumers only receive them when stable is promoted.
  - The retry line names neither the failed gate runs nor their conclusions, so the cause of the blocked promotion is not visible.
  - *Inference:* main-push CI was red on the `.claude/` parity step in 47082477200 and 47088149179, which may be what is failing the gate. This is unconfirmed without the gate logs.
- **Exact fix:** a diagnostic that needs no new API calls, because `tip_runs_json` is already in memory. In `scripts/auto_release_stable.sh` at line 1034, add the newest failed run on the tip to the existing retry line:
  ```bash
  last_failed_run_on_tip="$(printf '%s' "${tip_runs_json}" | jq -r --arg sha "${branch_tip}" --arg branch "${AUTO_RELEASE_STABLE_BRANCH}" '[.workflow_runs[]? | select(.status == "completed" and .head_sha == $sha and .head_branch == $branch and (.conclusion == "failure" or .conclusion == "timed_out" or .conclusion == "startup_failure"))] | sort_by(.created_at) | last | "\(.id // "none") \(.conclusion // "none")"')"
  echo "Retrying ${AUTO_RELEASE_STABLE_WORKFLOW_FILE} on ${AUTO_RELEASE_STABLE_BRANCH}@${branch_tip}: ${failed_attempts_on_tip} failed attempt(s) so far, budget ${AUTO_RELEASE_STABLE_MAX_ATTEMPTS} (last_failed_run=${last_failed_run_on_tip% *} last_conclusion=${last_failed_run_on_tip#* })."
  ```
  Then track the third-attempt run 47108874199 to a terminal state.
- **Expected impact:**
  - Once stable advances: zero malformed GraphQL calls in six repos (5 calls and 16–30 s saved per repo per scheduled tick), and merge-train release resumes in consumers.
  - The diagnostic makes the next gate failure attributable straight from the auto-release log.
- **Rollback / fail-open:** text-only change to an existing line. If the jq fails, the variable is empty and the line still prints.

Finding check: recurring — prior verdicts: 11-28-2 R2 and G1 `applied`, and 12-02-2 Reliability 1 / GH API 1 `already-implemented` ("the doc's evidence predates that merge"). This window still shows the failure in six consumer runs at `SCRIPT_REF e6384379`.

**2. Make reviewer-step failures attributable**
- **Failure evidence:**
  - review_autofix had 17 failures in 350 runs (4.86%).
  - 9 failed at `Run reviewer models` in coding-workflows: 47035252156, 47068115685, 47056573890, 47100646872, 47100403721, 47090700950, 47072199372, 47065971799, 47067991667.
  - 6 tele-funtoken runs failed with terminal step `Run reviewer models` cancelled: 47030459024, 47054359767, 46895567822, 47008877440, 47080414341, 47063195331.
  - 2 tele-funtoken runs failed after `Pre-review deterministic merge-topology gate` succeeded: 46932651984, 47059107250.
- **Root cause category:** an observability gap.
  - The underlying causes could be a timeout, cancellation, provider failure or quorum loss; they cannot be told apart.
  - `scripts/review_run_reviewers.sh` has no `trap` and no exit line; it only writes `REVIEWERS_SUCCESSFUL` to `$GITHUB_ENV`.
- **Exact fix:**
  - In `scripts/review_run_reviewers.sh`, add EXIT and TERM traps that print one line: `REVIEW_REVIEWERS_EXIT rc=<int> signal=<none|TERM> reviewers_successful=<int> elapsed_s=<int>`. Values are integers or enums only.
  - Parse the line in `scripts/collect_workflow_logs.py` into the run row.
  - Register the prefix in an `agents.d/` fragment (§25).
  - Before adding the traps, confirm no sourced helper already sets an EXIT trap.
- **Expected impact:** this is the prerequisite for removing whichever cause class drives the 17 failures and the $14.72 in wasted spend.
- **Rollback / fail-open:** the trap only prints and re-uses the original exit code, so it never changes the step's outcome.

Finding check: new — no prior verdict on reviewer-step exit attribution. No `trap` or exit line exists in `scripts/review_run_reviewers.sh` on this ref (runs listed above).

**3. Name the field behind `invalid_listing` in the cancelled-CI rerun sweep**
- **Failure evidence:**
  - `Internal: AI Review Autofix Sweep` run 47108383612, step `Re-run cancelled CI failed jobs once`.
  - All 18 PRs (10595 to 10252) logged `action=skip reason=invalid_listing run=none`, so the sweep did no rerun work in that tick.
- **Root cause category:** validation that fails closed but gives no diagnosis.
  - `list_runs` (`scripts/ci_cancelled_rerun.py:541-559`) rejects the whole listing if any one row has an unexpected `event`, `path`, `head_sha`, `display_title`, `run_attempt` or `created_at`.
  - `schedule` was accepted by 12-02-2 R2 (PR 10562), so either another field or event is tripping the check, or the sweep's main checkout predates that merge. The log cannot tell these apart.
- **Exact fix:**
  - Before each `raise ValueError("invalid_listing")` in `list_runs`, print `CI_CANCELLED_RERUN_LISTING status=<status> outcome=invalid field=<event|path|head_sha|display_title|run_attempt|created_at|shape>`.
  - Add `event=` only when the value is in a fixed allow-list; otherwise print `event=other`.
  - Register the prefix in an `agents.d/` fragment.
- **Expected impact:** turns a silent no-op sweep into a single-line diagnosis; the fix that follows can restore cancelled-CI reruns for every open PR.
- **Rollback / fail-open:** print-only change. The function still fails closed, as it does today.

Finding check: recurring — prior verdict 12-02-2 Reliability 2 `applied` (`schedule` accepted, PR 10562), yet this window still shows `invalid_listing` for every PR in 47108383612. Also cites the unprocessed `CI_CANCELLED_RERUN_LISTING` proposal at `analysis/workflow-optimization-2026-11-27.md:177`, which has no verdict.

**BREAK_GLASS / CONTEXT_BUDGET_WARN:** both are 0 in every family and run with telemetry. That shows no rubric or prompt-size pressure, but coverage is limited: 129 runs had telemetry, and several long logs were truncated by up to about 1.93M chars (47108689960).

**Semble and Serena fallbacks:**
- 32 Semble fallbacks, all `semble_contract_test_fallbacks` from CI contract tests (4 per CI run, for example 47082477200 and 47063455213). This is expected fail-open behaviour, not a broken rollout.
- 0 runtime fallbacks and 0 failed or unused bootstraps.
- No `SERENA_PROBE` lines appeared; Serena is disabled.

## AI Memory Health

No `AI_MEMORY_TELEMETRY:` lines appear in any `log_summary`, and no run row carries the `runs[].ai_memory` summary that the collector is supposed to add (11-28-2 M1). The deep-dive logs were not mounted. So retrieve hit rate, `estimated_tokens` against budget, the `keyword_method` mix, `fail_open` and `enabled:false` entries, and push-retry counts **cannot be measured** for this window.

**1. Tell "no memory telemetry emitted" apart from "not collected"**
- **Evidence:**
  - The summaries for clarify 47111153474 and orchestrate 47110416973 say no `AI_MEMORY_TELEMETRY` was visible, but also that 183k and 330k chars were truncated.
  - Every run row in `analysis_context.json` lacks an `ai_memory` key.
- **Root cause:**
  - `_copy_ai_memory` (`scripts/collect_workflow_logs.py`) adds the key only when lines are found.
  - So a missing key means any of three things: memory disabled, no lines emitted, or the log was truncated or never downloaded.
- **Exact change:** when a run's log was parsed, always write `ai_memory: {"lines": <int>, "log_truncated": <bool>}`. Keep the existing detail fields when lines are present.
- **Expected impact:** the next report can state memory hit rate, or prove memory is silent, instead of reporting a blind spot.

Finding check: recurring — 11-28-2 M1 (`runs[].ai_memory`) is `applied`, but this window's run rows still carry no memory signal and memory health cannot be assessed.

## GH API Call Audit

**Observed volume:**
- Review agent run 47108689960: `GH_PAT_BUDGET … remaining=662 used_in_job=1465 calls_in_job=43 paginated_in_job=19`, and `GH_PR_READ_CACHE hits=2 misses=4`.
- Sweep run 47108383612: `calls_in_job=82` (81 on the PAT), `remaining=2274`.
- Heal intake 47108980130: `calls_in_job=22`.
- Post-merge dispatch jobs: 0–1 calls (47109015188, 47108696795).
- PAT `remaining` ranged from 662 to 4,721 within about 5 minutes across jobs, which suggests heavy shared PAT use. `used_in_job` includes other jobs running at the same time, so it is not one job's own usage.
- No HTTP 429 or secondary rate limit appeared in any summary.
- The six malformed GraphQL retry loops are covered by Reliability 1; they need no batching change, only the stable promotion.
- `GH_API_RETRY outcome=permanent … status=404 … promote-cycle-frozen` (47109014175, 47108678374) was handled correctly with no retry.

**1. Put the existing per-job API ranking into the analysis context**
- **Evidence:** this context has no GH API call summary, so the hotspot ranking above was rebuilt by hand from 8 log summaries.
- **Root cause:**
  - `scripts/collect_workflow_logs.py` already ranks jobs by `calls_in_job` (around lines 2576-2595, `PAT_BUDGET_TOP_CONSUMERS_LIMIT=20`).
  - It renders that ranking only to markdown, not to the JSON the analyst reads.
- **Exact change:** reuse `ranked_consumers` to emit `gh_pat_budget_top_consumers: [{workflow, job, calls, paginated, pat, github_token, other, jobs}]` in the analysis-context JSON.
- **Expected impact:** §14 reviews become data-driven, with exact call-count reductions per workflow and job. No new API calls.

Finding check: new — no prior verdict on including PAT-budget consumers in the analysis context. The ranking exists only in markdown output on this ref.

*Not re-raised:* PR read-cache tuning (`GH_PR_READ_CACHE hits=2 misses=4`) was rejected in 11-28-2 because the source doc proposed no change, and this window gives no concrete fix that answers that reason.

## Prompt Cache & Memory System

- **`cache_hit_rate` by scope:**
  - Overall: 0.815, coverage 1.0.
  - tele-funtoken: 0.893 (OpenRouter cache read 23.7M against prompt 1.85M).
  - coding-workflows: 0.592.
  - Successful coding-workflows reviews: 0.48–0.89 (47036239606 0.479; 47030560841 0.652; 47108689960 0.637; 47030395773 0.889).
  - Failed coding-workflows reviewer runs: 0.0–0.31.
    - 0.0: 47056573890, 47072199372, 47065971799, 47067991667, 47090700950.
    - About 0.007–0.008: 47068115685, 47100646872.
    - 0.31: 47100403721.
    - Most of these made only 1–2 OpenRouter calls with 100k–275k prompt tokens and no cache read.
  - *Inference:* the first reviewer call in each run gets no cross-run prefix reuse, and runs that fail early never reach the cached later calls.
- **`CONTEXT_BUDGET_WARN`:** 0 everywhere, so there is no evidence that prompt growth is eroding cache value.

**1. Record cache tokens per OpenRouter phase**
- **Evidence:** the 0.0-rate runs above cannot be split by reviewer phase or slot.
- **Root cause:** the per-phase totals (`or_phases`) in `scripts/cost_audit.py:845-849` record prompt, completion, total and calls, but not `cache_read` or `cache_write`, although both are parsed on the same match (lines 824-825).
- **Exact change:** add `out["or_phases"][phase]["cache_read_tokens"] += cr` and `["cache_write_tokens"] += cw`, plus the matching aggregate at line 1138. These are additive keys.
- **Expected impact:**
  - Shows which phase has an unstable prefix.
  - Moving a 100k–275k-token first call from 0 to even 50% cache read would save roughly 50–135k prompt tokens per review run (an estimate).
- **Risk:** additive fields only; existing consumers ignore unknown keys.

Finding check: new — no prior verdict on per-phase OpenRouter cache fields. `or_phases` lacks the cache keys at `scripts/cost_audit.py:846-849` on this ref.

## Orchestrator Health

- **Poller:**
  - 638 runs, 0 failures, 96 cancelled (15%).
  - The cancelled runs are `cancelled_before_first_step` (47109677091, 47109576826, 47109271827), which is normal concurrency coalescing (§26).
  - The poll step itself took about 150–260 s in consumer runs, behind up to about 2 min of queue wait (47110687607, 47110743834).
- **Stuck or held items:**
  - tele-funtoken unblock judge run 47108139875 logged `UNBLOCK_JUDGE item=5963 … ref=GH_API_WRITE_GUARD_UPSTREAM_ISSUE_CREATE_UNSET_OPERATOR_STEP outcome=holding`. Item #5963 is waiting on an operator-only step.
  - tele-funtoken `AI Validate [tracking:5965]` failed 2 of 3 runs at `Enforce validation outcome` (46922615087, 46893478052). Those logs were not selected, so the cause is unassessed.
- **Clarify and plan loops:** the issue-scoped clarify, plan and implement runs in this window were overwhelmingly `skipped` (clarify had 107 "other" out of 121 runs), which looks like healthy gating.
- **Consumer merge-train release skipped:**
  - fbc_shutdown poller 47110633211 logged that an optional support script was not found at `SCRIPT_REF e6384379`, so the merge-train release was skipped that tick.
  - Same root cause as Reliability 1; resolving the stable promotion lag there also clears it.

Finding check: recurring — the same stable-lag root cause as Reliability 1 (prior verdicts 11-28-2 R2/G1 `applied`), seen here in consumer poller run 47110633211.

- **Indicators to track:**
  - Age of `UNBLOCK_JUDGE … outcome=holding` per item.
  - Count of `merge-train release will be skipped` notices per consumer per day.
  - The pass rate of `AI Validate [tracking:*]`.

## Pipeline Flow Bottlenecks

| Stage | Dominant overhead | Evidence |
|---|---|---|
| clarify / plan / implement | Mostly queueing | Clarify 47111153474: about 131 s of 178 s waiting for a runner. Implement p95 3,216 s, with 47052902584 at 7,260 s (logs not selected). |
| review / autofix | Compute plus failures | p50 1,129 s, p95 5,246 s, runner wait p50 733 s; 17 failures; failed-run spend $14.72. |
| final CI | Queueing (now capped) | CI p50 1,761 s, p95 9,059 s; runner wait p50 4,926 s, p95 7,323 s; main-push runs took 9,704 s and 8,580 s. |
| merge / release | Release lag | Stable tag stuck at `e6384379`; gate on its third attempt; consumers miss fixes. |
| validate | Failures | 2 of 5 runs failed (tele-funtoken tracking:5965). |

Fixes in order of end-to-end impact:

1. **Unblock stable promotion and make the gate's failures attributable** (Reliability 1). Every consumer repo depends on this ref advancing.

   Finding check: recurring — prior verdicts 11-28-2 R2/G1 `applied`; this window still shows six consumer runs at `e6384379`.

2. **Attribute and then remove reviewer-step failures** (Reliability 2). These are the largest source of repeated compute in the review loop.

   Finding check: new — no exit trap or exit line exists in `scripts/review_run_reviewers.sh`.

3. **Stop running an LLM diagnosis on deterministic parity drift** (Cost 1). It frees heal capacity for real failures.

   Finding check: new — no step-based pre-classification exists in the heal intake on this ref.

## Per-Repo Breakdown

### shubhodeep1/coding-workflows
- **Runs:** 999 (truncated); 401 success, 13 failure, 37 cancelled, 548 other.
- **Duration:** p50 9 s, p95 4,440 s.
- **Cost:** Claude $37.34, OpenRouter 9.61M total tokens, cache hit rate 0.592.
- **Top bottlenecks:** CI queueing, already addressed by #10580; review compute (runs up to 11,306 s, 47030560841).
- **Top failure modes:**
  - 9 reviewer-step failures.
  - 2 main-push parity failures (47082477200, 47088149179).
  - 2 system-python shard failures (47069733512 shard 4; 47053051779 shard 26).
- **Highest-cost drivers:** review_autofix; heal intake ($9.44, 47108980130).
- **Prioritized actions:**
  1. Reviewer exit diagnostic (Reliability 2).
     Finding check: new — no exit trap in `scripts/review_run_reviewers.sh`.
  2. Auto-release retry diagnostic and unblocking the stable gate (Reliability 1).
     Finding check: recurring — 11-28-2 R2/G1 `applied`; the stable tag is still `e6384379` (47108800286).
  3. Heal-intake parity skip (Cost 1).
     Finding check: new — no step-based routing in the intake (47108980130).

### shubhodeep1/tele-funtoken-msg-scoring
- **Runs:** 749; 390 success, 11 failure, 31 cancelled.
- **Duration:** p95 2,335 s.
- **Cost:** Claude $32.28, cache hit rate 0.893 (best in the window).
- **Top failure modes:**
  - 6 reviewer runs cancelled at `Run reviewer models`.
  - 2 review runs that failed after a successful merge-topology gate.
  - 2 validate failures on tracking:5965.
  - 1 deploy-monitor failure (47030468172, logs not selected).
- **Bottleneck:** a full-history checkout dominates the deploy monitor (about 2 min against 2 s of script, run 47109893243).
- **Prioritized actions:**
  1. Reviewer exit diagnostic (Reliability 2).
     Finding check: new — same as above (47054359767, 47080414341, 47063195331).
  2. Auto-release diagnostic so the consumer stable ref advances (Reliability 1).
     Finding check: recurring — prior verdicts `applied`; consumers are still pinned at `e6384379`.
  3. No third action is supported by this window's evidence.

### shubhodeep1/fun-token-multi-chain
- **Runs:** 230; 1 failure (Dependency Audit Gate 46888123878; recommendations for this repo were rejected earlier as outside this repository).
- **Bottleneck:** GraphQL retry loop in 47108482026.
- **Prioritized action:** promote stable (Reliability 1).
  Finding check: recurring — 11-28-2 R2/G1 `applied`; this repo still runs `e6384379` (47108482026).

### shubhodeep1/binance-blessings
- **Runs:** 143; 0 failures.
- **Bottleneck:** about 86 s queue plus about 30 s of retries in 47108452646.
- **Prioritized action:** promote stable (Reliability 1).
  Finding check: recurring — same verdicts; run 47108452646.

### shubhodeep1/mongo-explorer
- **Runs:** 125; 0 failures.
- **Bottleneck:** GraphQL retry loop (47108376522); review run at 4,366 s (47020954893).
- **Prioritized action:** promote stable (Reliability 1).
  Finding check: recurring — same verdicts; run 47108376522.

### shubhodeep1/multi-user-ai-agent
- **Runs:** 134; 0 failures.
- **Bottleneck:** about 2 m 11 s queue and about 16 s of backoff (47108278791).
- **Prioritized action:** promote stable (Reliability 1).
  Finding check: recurring — same verdicts; run 47108278791.

### shubhodeep1/bitsafe.io
- **Runs:** 134; 0 failures.
- **Bottleneck:** about 2 m 23 s queue plus a GraphQL retry loop (47108177788).
- **Prioritized action:** promote stable (Reliability 1).
  Finding check: recurring — same verdicts; run 47108177788.

### shubhodeep1/fbc_shutdown
- **Runs:** 135; 0 failures.
- **Bottlenecks:** GraphQL retry loop (47108057473); merge-train release skipped because a support script is missing at `e6384379` (47110633211).
- **Prioritized action:** promote stable (Reliability 1).
  Finding check: recurring — same verdicts; runs 47108057473 and 47110633211.

## Metrics Appendix

**Runs and outcomes**

| Scope | Runs | Success | Failure | Cancelled | Other | p50 (s) | p95 (s) |
|---|---:|---:|---:|---:|---:|---:|---:|
| All | 2,649 | 1,612 | 25 (0.94%; 1.53% of conclusive) | 114 | 898 | 257 | 3,157 |
| review_autofix | 350 | 333 | 17 (4.86%) | 0 | 0 | 1,129.5 | 5,246 |
| ci | 82 | 66 | 4 (4.88%) | 12 | 0 | 1,761.5 | 9,058.7 |
| validate | 5 | 3 | 2 (40%) | 0 | 0 | 3,311 | 4,271.8 |
| orchestrate_poll | 638 | 542 | 0 | 96 | 0 | 747.5 | 2,375.6 |
| cancel_on_pr_close | 203 | 203 | 0 | 0 | 0 | 344 | 1,409 |

**Runner wait** (`runner_wait_seconds_max`): ci p50 4,926 s, p95 7,323 s; review_autofix 733 s / 1,456 s; validate 7 s / 509 s; orchestrate_poll 0 s / 0 s.

**Review-telemetry metrics**

| Metric | Value |
|---|---|
| cache_hit_rate (coverage) | 0.81456 (1.0) |
| wall_clock_p50_ms / p99_ms | 58,000 / 10,642,640 |
| break_glass_count | 0 |
| context_budget_warn_count | 0 |
| Runs with log telemetry | 129 |

**Token totals**

| Source | Calls | Input / prompt | Output | Cache write | Cache read | Cost |
|---|---:|---:|---:|---:|---:|---:|
| Claude | 44 | 456 | 260,175 | 7,589,756 | 42,830,407 | $69.62 (review_autofix $59.31; heal intake $9.44; orchestrate $0.87) |
| OpenRouter | 53 (all with usage available) | 5,675,878 | 436,952 | 989,233 | 29,276,956 | total tokens 36,378,699 |
| Codex | 0 | — | — | — | — | — |

**GH API summary** (from log summaries only; no aggregate in the context)

| Run | Workflow / job | calls_in_job | paginated | PAT remaining |
|---|---|---:|---:|---:|
| 47108689960 | review_autofix / codex-agent | 43 | 19 | 662 |
| 47108383612 | review_autofix_sweep / sweep | 82 | 17 | 2,274 |
| 47108980130 | heal intake / intake | 22 | 2 | 4,679 |
| 47108696795 | post-merge-validate-dispatch | 1 | 0 | 4,721 |
| 47109015188 | post-merge-validate-dispatch | 0 | 0 | 1,686 |

- 429s or secondary rate limits: 0 observed.
- Malformed GraphQL: 6 repos × 5 attempts = 30 wasted calls.

**Semble and Serena**

| Metric | Value |
|---|---|
| Semble queries / bytes | 18 / 283,841 (about 15,769 B per query) |
| Semble bootstraps (failed / unused) | 18 (0 / 0); 1,236,401 ms total, about 68.7 s each |
| Semble sources / static dup bytes / echo lines dropped | 127 / 0 / 0 |
| Semble fallbacks (contract-test / runtime) | 32 (32 / 0), all in the ci family |
| Serena queries / response bytes / tool calls / ms | 0 / 0 / 0 / 0 |
| Serena fallbacks | 0 |

**MCP availability by target**

| Server | probe_ok | probe_failed | probe_skipped |
|---|---:|---:|---:|
| serena (all targets; `SERENA_ENABLED=false`) | 0 | 0 | 0 |

Other MCP servers observed: none.

**Findings check**

| Status | Count |
|---|---:|
| new | 5 |
| recurring | 3 |
| reopened | 0 |
| unverified | 0 |
| dropped: already fixed on this ref | 1 (CI system-python fan-out cap, `ci.yml:4395`, #10580) |
| dropped: previously decided | 3 (Semble index cache: 11-28-2 S1 / 12-02-2 Speed 2 rejected; fun-token dependency audit: 12-02-2 Reliability 4 rejected; PR read-cache tuning: 11-28-2 rejected) |

**Data gaps**
- `coding-workflows` is truncated by the page limit.
- The run-logs directory was not mounted, so no deep-dive step logs were read.
- About 7% of successful runs were sampled (`success_sample_rate 0.07`).
- No `AI_MEMORY_TELEMETRY` was available.
- No GH API aggregate is in the context.
- Logs for the validate failures (46922615087, 46893478052), the deploy-monitor failure (47030468172) and the implement outlier (47052902584) were not selected.
- `analysis/recommendation-processing-report.md` was readable (verdicts through 12-02-2).

**Next collection steps**
- Mount the run-logs directory.
- Select the gate failures on `test-and-mark-stable` for stable@97b88d7.
- Select one `Run reviewer models` failure per repo for a deep dive.

<!-- reviewer-findings-table v1 -->
## Reviewer Findings

Counts come from REVIEWER_FINDINGS lines in 3 of 350 review runs in the window; lines are read only from the capped sample of run logs this analysis downloaded, which favours failed and slow runs, so this is a sample, not every review run; 'lone' depends on the consolidator's merge of duplicate findings; runs reporting outcome=unavailable: 1.

Percentages (of lone findings) are shown only for reviewers with at least 20 lone findings in the window; below that, only the counts are shown.

| Reviewer | Runs | Findings raised | Lone | Lone rejected | Lone accepted |
|---|---|---|---|---|---|
| `anthropic/claude-sonnet-5.5` | 2 | 1 | 0 | 0 | 0 |
| `google/gemini-3.1-flash-lite` | 2 | 2 | 0 | 0 | 0 |
| `minimax/minimax-m3` | 2 | 2 | 0 | 0 | 0 |
| `z-ai/glm-5.3-flash` | 2 | 2 | 0 | 0 | 0 |
