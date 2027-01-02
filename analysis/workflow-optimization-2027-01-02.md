<!-- workflow-log-analysis: window_start=2027-01-01T18:40:52Z window_end=2027-01-02T07:55:23Z run=53268271193 -->
## Executive Summary

**Data gaps:** `shubhodeep1/coding-workflows` is **truncated**: the page limit was reached, so only 999 of its runs are listed. No repository failed collection. The full run-logs directory (`/home/runner/work/_temp/workflow-log-output`) was **not mounted** in this sandbox. All evidence therefore comes from `analysis_context.json`: run rows, `log_summary` fields and the collector's parsed fields.

- **Bug: event-driven force-ticks never reach the poller in consumer repos (Reliability R1).**
  - `scripts/orchestrate_force_tick.sh:420` defaults to `internal-orchestrate-poll.yml`. Consumer repos ship `ai-orchestrate-poll.yml`, as the comment at `orchestrate_poll.yml:3488-3490` says.
  - The implement, validate and review_autofix callers never set `ORCHESTRATE_POLL_WORKFLOW_FILE`.
  - Evidence: tele-funtoken implement run 53267620122 logged "Failed to dispatch internal-orchestrate-poll.yml for tracking issue #7348; cron remains the fallback."
  - Impact: up to one cron interval (about 13 min, inferred) lost at every implement, validate or review transition across the 7 consumer repos. Confidence: high.
- **The pre-push gate's repair loop always skips the re-run when the repair editor uses its full time bound (Speed S1 / Reliability R2).**
  - Review run 53225549209 and implement run 53215981997 show the same timing: `elapsed=2101`, `run1=998/997`, `repair=1102/1103`, `run2=0`, against a 900 s test timeout.
  - The editor timeout is `3300 − elapsed − run_wall`, which here is 1102 s. After it, the re-run check compares `2101 + 1200 > 3300` and misses by 1 s.
  - Impact: about 18 min of repair work per affected run ends unverified or reverted. Confidence: high for the arithmetic; medium for which of the two outcomes happened, because the collector does not record the repair outcome.
- **A paid plan audit was thrown away with no visible reason (Reliability R3 / Cost C1).**
  - binance-blessings poller run 53204476609 spent $2.42 (44 turns) on `Run plan audit`, then failed in `Apply plan audit changes` within 0 s.
  - `plan_autopilot.py cmd_apply` logs `PLAN_AUTOPILOT outcome=error reason=…`, but the collector does not parse that prefix.
  - Impact: the failure cause becomes diagnosable; repeat waste unknown. Confidence: medium.
- **Semble lazy bootstrap failed 2 of 2 times and spent 27.7 s of runner time (Reliability R4).**
  - The newly added `stage=` token now shows `install_unavailable` (review run 53225549209, 9.5 s).
  - That token covers four different exit paths in `install_semble.sh`, so the next fix cannot be chosen yet.
  - Impact: diagnostic only; this is a prerequisite for removing the roughly 10–18 s cost per bootstrap. Confidence: high.
- **Memory retrieve takes 34.5–37.4 s, of which only 0.9–4.1 s is selection (AI Memory Health M1).**
  - The unmeasured 30–36 s is attributed (by inference) to `read_memory_root_from_branch`. Adding a read-phase timing field identifies the largest untimed memory cost.
  - Confidence: medium.

## Speed Optimizations

**S1 (critical path). Leave a post-repair margin so the pre-push re-run actually fits.**
- **Evidence:**
  - coding-workflows review_autofix run 53225549209 (6650 s): `prepush_elapsed_secs=2101`, `run1=998`, `repair=1102`, `run2=0`, `timeout=900`, `hit_timeout=true`.
  - coding-workflows implement run 53215981997 (5414 s): `elapsed=2101`, `run1=997`, `repair=1103`, `run2=0`.
- **Root cause:**
  - `scripts/implement_step_prepush_test_gate.sh:715` and `scripts/review_autofix_step_prepush_test_gate.sh:1120` set `editor_timeout = step_budget − elapsed − run_wall`, with `step_budget=3300` and `run_wall = 900 + 300`.
  - After the editor runs, the cleanup, stray-revert, symlink-restore and syntax checks add at least 1 s.
  - The re-run checks (`implement…:1088`, `review…:1389`) then see `elapsed + run_wall > step_budget`, so the re-run is always skipped when the editor uses its whole bound.
  - Inference: repair time equal to the computed bound (1102 s) means the editor ran to its timeout.
- **Exact change:** in both scripts, subtract a post-repair margin from `editor_timeout`. Add a new env var with a default (§8), for example `PREPUSH_REPAIR_POST_MARGIN_SECS` (default `60`, validated as an integer from 0 to 600). In the implement script:
  ```bash
  post_margin="${PREPUSH_REPAIR_POST_MARGIN_SECS:-60}"
  [[ "${post_margin}" =~ ^[0-9]{1,3}$ ]] && [ "${post_margin}" -le 600 ] || post_margin=60
  editor_timeout=$(( ${step_budget:-3300} - (SECONDS - ${gate_started:-${SECONDS}}) - ${run_wall:-1020} - post_margin ))
  ```
  Do the same in the review_autofix script using the `rpg_*` variables. The existing `< 300` check then skips repair cleanly when nothing fits.
- **Estimated savings:** each affected run turns about 1100 s of unverified or reverted repair into a verified outcome, at the cost of one extra test run of about 1000 s. That avoids a downstream CI fail → review → autofix loop, typically 40–70 min of review_autofix (p95 3022 s). In this window, 2 runs were affected.
- **Risk:** low. The editor gets 60 s less, and the step's kill guard is unchanged.

Finding check: new — runs 53225549209/53215981997; the ledger (2026-12-31-2 Speed 1) applied only the timing fields, and the 2027-01-01 entry rejected "implement gate duration and repair loop" because that doc proposed no change.

**S2 (micro). Time the memory-branch read in `retrieve` telemetry.**
- **Evidence:**
  - Run 53225549209: `retrieve_duration_ms_max=34525`, `retrieve_select_duration_ms_max=4058` (llm keywords).
  - Run 53215981997: 37392 vs 874 (plain keywords).
- **Root cause:** `cmd_retrieve` in `scripts/ai_memory.py:217-373` times the whole command and the `retrieve_memory_context` call, but not `read_memory_root_from_branch` (line 257). That read holds about 30–36 s (inference).
- **Exact change:** record `read_started = time.monotonic()` before line 257 and emit `read_duration_ms=` on both the success and `git_error` telemetry paths. Add `retrieve_read_duration_ms_max` to `AI_MEMORY_SUMMARY_INT_KEYS` in `scripts/collect_workflow_logs.py`.
- **Estimated savings:** none directly. It identifies a cost of about 35 s per memory-using phase for a later shallow or sparse-read fix.
- **Risk:** very low; the change is telemetry only.

Finding check: new — ledger rows PR 12207 / 12399 / 12410 added only `duration_ms` and `select_duration_ms`; there is no verdict on read-phase timing.

## Cost Optimizations

**C1. Stop losing paid plan-audit output without a recorded cause.**
- **Evidence:** binance-blessings run 53204476609, `poll / plan_autopilot`. `Run plan audit` took 332 s and cost $2.42 (3,975,194 cache-read tokens, 25,489 output tokens). `Apply plan audit changes` then failed with a step duration of 0 s.
- **Root cause:** `scripts/plan_autopilot.py:2785-2792` prints `PLAN_AUTOPILOT outcome=error reason=<token> stage=apply`, but no collector or analyzer parses `PLAN_AUTOPILOT`. Exceptions other than `ApplyError`/`ReadError` produce no structured line at all.
- **Exact change:** see Reliability R3.
- **Estimated savings:** $2.42 per failed audit in this window. The repeat rate is unknown until the reason is captured.
- **Quality risk:** none.

Finding check: new — the ledger's only plan_autopilot row is `PLAN_AUTOPILOT_AUDIT_SIZE` (PR 12067); it has no verdict on apply failures.

**Model, cache and other cost signals (no new recommendation):**
- Claude spent $30.49 over 27 calls with a 0.9415 cache hit rate. review_autofix is the largest driver: run 53225549209 cost $11.04 across 119 turns, plus 10.89M OpenRouter tokens.
- Clarify's cache hit rate is 0.245 (327,670 write vs 106,422 read tokens, $2.68 over 6 calls). The clarify prompt-cache layout was previously decided, so it is dropped.
- Semble made 0 queries (0 logged bytes). Its only runner cost is the 27.7 s of failed bootstraps, addressed under R4.
- Serena made 0 calls; both fallbacks were `reason=disabled`, so it adds no noise.
- There were no `BREAK_GLASS` or `CONTEXT_BUDGET_WARN` lines.
- In the review panel, the lone findings from openai/gpt-6-luna and z-ai/glm-5.3-flash (1 each) were both rejected. gpt-6-luna also hit `memory_limit` once. This is a single run, so the evidence is too thin to act on.

## Reliability Improvements

**R1. Resolve the correct poller workflow name for force-ticks in consumer repos.**
- **Failure evidence:** tele-funtoken implement run 53267620122 (`AI Implement [issue:7392]`) warned "Failed to dispatch internal-orchestrate-poll.yml for tracking issue #7348; cron remains the fallback." Root-cause category: configuration default.
- **Root cause:**
  - `scripts/orchestrate_force_tick.sh:420` sets `poll_workflow="${ORCHESTRATE_POLL_WORKFLOW_FILE:-internal-orchestrate-poll.yml}"`.
  - The only caller that sets the variable is `orchestrate_poll.yml:3497`, which derives it from `github.workflow_ref`.
  - The callers in `implement.yml:5795`, `validate.yml:2145` and `review_autofix.yml:1188/4557/5038` use the default. That file does not exist in consumer repos, whose poller template is `workflow-templates/ai-orchestrate-poll.yml`.
  - Stderr is discarded (`>/dev/null 2>&1`, line 425), so the 404 is invisible.
- **Exact fix:** keep the variable name (§10).
  ```bash
  poll_workflow="${ORCHESTRATE_POLL_WORKFLOW_FILE:-internal-orchestrate-poll.yml}"
  dispatch_err="$(mktemp)"
  if GH_TOKEN="${GH_PAT:-${GH_TOKEN:-}}" gh workflow run "${poll_workflow}" --repo "${REPOSITORY}" >/dev/null 2>"${dispatch_err}"; then
  	dispatch_status="sent"
  elif [ -z "${ORCHESTRATE_POLL_WORKFLOW_FILE:-}" ] && grep -qi 'not found\|404' "${dispatch_err}" \
  	&& GH_TOKEN="${GH_PAT:-${GH_TOKEN:-}}" gh workflow run ai-orchestrate-poll.yml --repo "${REPOSITORY}" >/dev/null 2>"${dispatch_err}"; then
  	# Consumer repos ship ai-orchestrate-poll.yml (orchestrate_poll.yml:3488-3490).
  	poll_workflow="ai-orchestrate-poll.yml"; dispatch_status="sent"
  fi
  ```
  - Emit `FORCE_TICK_DISPATCH outcome=sent|failed workflow=<file> reason=none|not_found|forbidden|other`, classified from the captured stderr; never echo the raw stderr.
  - Register the new prefix in an `agents.d/` fragment (§25).
- **Expected impact:** event-driven pickup works again in 7 consumer repos. The poller then runs seconds after a phase ends, instead of at the next cron tick (about 13 min, inferred from 465 poll runs across 8 repos in about 13 h).
- **Rollback / fail-open:** the fallback fires only when the variable is unset and the first dispatch 404s, costing one extra API call on that path. Cron remains the fallback, and failures stay warnings.

Finding check: new — the ledger has no verdict on force-tick workflow-name resolution; PR-era entries cover only force-tick hooks and memory telemetry.

**R2. Record the pre-push repair outcome in the collector.**
- **Failure evidence:** same two runs as S1. `run2_secs=0` can mean "re-run skipped because of the step budget" or "editor exited non-zero, changes reverted". The run rows cannot tell these apart. Root-cause category: observability gap.
- **Exact fix:** in `scripts/collect_workflow_logs.py`, next to `PREPUSH_GATE_TIMING_REPAIR_TURNS_RE` (line 433), extract the final line's `repair=` token into a closed set, `prepush_repair_outcome`:
  - `not_needed`
  - `ran`
  - `ran_rerun_skipped_budget`
  - `skipped_editor_rc`
  - `skipped_budget`
  - `reverted_syntax`
  - `report_mode`
  - `other`

  Add it to `PREPUSH_GATE_TIMING_RUN_FIELDS`. Both gates already print `repair=` on the final line (`implement…:1119`).
- **Expected impact:** confirms S1's effect in the next window. It also separates editor timeouts from budget skips.
- **Fail-open:** an unknown token maps to `other`; parse errors return `None`, as they do today.

Finding check: new — the collector rows PR 12732 parse only the five `*_secs` integers and `ran_x<N>`.

**R3. Capture `PLAN_AUTOPILOT` error reasons in the run row.**
- **Failure evidence:** run 53204476609, failure point `Apply plan audit changes`. Root-cause category: unknown, which is why this fix is needed.
- **Exact fix:**
  1. In `scripts/collect_workflow_logs.py`, parse the last `PLAN_AUTOPILOT outcome=error reason=<[a-z_]{1,40}> stage=<[a-z_]{1,20}>` line into `plan_autopilot_error: {stage, reason}`, and pass it through `scripts/analyze_workflow_logs.py`.
  2. In `cmd_apply` (`scripts/plan_autopilot.py:2785`), add `except Exception as exc: log_line("error", "unexpected_" + type(exc).__name__.lower()[:30], stage="apply"); raise`. The exit code and traceback are unchanged, so this is not suppression.
- **Expected impact:** every failed apply gets a reason token.
- **Fail-open:** parser misses leave the field absent.

Finding check: new — no prior verdict on plan-autopilot apply failures.

**R4. Split Semble's `install_unavailable` stage into its real causes.**
- **Failure evidence:**
  - review_autofix run 53225549209: `semble_bootstrap_failed_stages={install_unavailable:1}`, 9,493 ms, target `reviewer-context`.
  - tele-funtoken validate run 53260674742: lazy bootstrap failed in 18,202 ms, target `validate-diagnose-context`, stage not reported. Inference: that consumer runs stable, which may predate PR 12720.
  - Bootstraps succeeded 0 of 2 times (100% failed).
- **Classification:** runtime fallback (`semble_runtime_fallbacks=2`), not probe availability. The 24 `contract-test` fallbacks in CI are healthy test traffic. A 100% runtime failure rate with no queries means the rollout is broken but masked by fail-open behaviour.
- **Root cause:** `install_semble.sh` calls `mark_unavailable` after any of four paths: neutral-cwd failure (line 214), missing python or pip failure (`attempt_pip_install` lines 166/201), or a pin mismatch after install (line 234). All of them exit 0, and `semble_helpers.sh:359` maps all of them to `install_unavailable`.
- **Exact fix:**
  - `mark_unavailable <reason>` writes `unavailable <reason>` to `SEMBLE_INSTALL_RESULT_FILE`; the reader's `= "available"` compare stays false. It also logs `SEMBLE_INSTALL outcome=unavailable reason=neutral_cwd|python_missing|tmp_unavailable|pip_failed|pin_mismatch`.
  - `semble_helpers.sh` appends `install_reason=` when `fail_stage=install_unavailable`.
  - `scripts/cost_audit.py` aggregates `semble_install_unavailable_reasons`.
- **Expected impact:** selects the real fix (install versus PATH/pin) for a cost of 10–18 s per bootstrap.
- **Fail-open:** unchanged; callers still fall back.

Finding check: reopened — the ledger 2027-01-01 rejected Reliability 2 because "the fix is next-window data analysis… stage= diagnostics already applied (PR 12720)". That data now exists (`stage=install_unavailable`, run 53225549209) and shows the stage is ambiguous across four exits.

**Other signals, no action:**
- tele-funtoken validate 53260674742 failed `Enforce validation outcome` as designed (`raw_status=needs_fixes`, `fix_issues=1`). Fix-up implement 53267620122 then succeeded in 858 s.
- fun-token `update_workflows` 53200644185 failed `Fail when auto-merge could not be enabled`. That step already prints `UPDATER_PR_VERIFY … reason=auto_merge_failed` and names the likely causes, which are consumer repository settings.
- coding-workflows CI 53254512823 and 53248259119 (attempt 2) both failed `tests/test_merge_lease.py` in shard 9. This is deterministic (same test on the retry), not flaky, and is PR-scoped to PR 12889.

## AI Memory Health

- **Retrieve:** 2 operations, both hits (100%).
  - Keyword method: 1 `llm` (run 53225549209) and 1 `plain` (run 53215981997); none `none`.
  - Estimated tokens: 1,390 and 1,597. `token_budget` was not in the row.
  - Records considered: 657 and 659. `retrieve_miss_no_eligible=0`.
  - Latency is dominated by the untimed branch read; see S2.
- **Fail-open:** 4 events, all in tele-funtoken implement run 53267620122 (`force-tick-get` ×2, `force-tick-put` ×2, `stderr_category=clone_failed`, `clone_detail=other`). They led to the warning "force-tick memory claim failed; dispatching without persisted cooldown claim."
  - The finer classifier (auth patterns, `ref`, `local_fs`) is already on this ref (PR 12859), so no recommendation.
  - Inference: this consumer runs stable `7d628ef`, 76 commits behind main per run 53268160745, so it still reports `other`.
  - Next collection step: recheck `fail_open_clone_details` after the next stable promotion.
- **Other:** `enabled:false` 0; push retries max 1 (`non_fast_forward`; memory push contention was previously decided); no `unavailable` retrieves.
- **S2 (timing for the retrieve branch read)** is the one memory recommendation.

Finding check: new — see S2; the force-tick clone classifier was dropped as already fixed on this ref (PR 12859).

## GH API Call Audit

**G1. The failed force-tick dispatch costs one wasted call per transition, and the fix adds at most one fallback call.** Consumer implement, validate and review runs each issue a `workflow_dispatch` that 404s (run 53267620122). The R1 fix turns that wasted call into a successful one. It also removes the cron poll's catch-up work, because the event-driven tick then handles the issue (inference).

Finding check: new — same evidence as R1.

**Observations, no new change:**
- **Poller PAT budget is working as designed.**
  - Calls per poll: multi-user-ai-agent 98 and 103 (runs 53268479515 and 53268111866; `process_tracking` 82 and 86), tele-funtoken 55 (`process_tracking` 38), other consumers 21–23 (`unblock_scan` 5).
  - Remaining budget went down to 692. This is below `POLL_OPTIONAL_PAT_FLOOR=1500`, so `gh_poll_optional_step_gate` (`scripts/gh_helpers.sh:1565`) defers optional steps. The 1000 reserve is a band above the floor (lines 1573-1577), not an absolute limit, so the summaries' "below reserve" reading is a misread.
  - `process_tracking` volume was previously decided, so it is dropped.
- **Env gap check:** run 53267686834 made 204 calls across 7 repos to scan 31 jobs. The seeded jobs cache is already applied (PR 12712, ledger 2026-12-31 REUSE-001).
- **No rate limiting:** no 429s or secondary-limit events appear in any summary.

## Prompt Cache & Memory System

- **Overall:** `cache_hit_rate` is 0.944 (OpenRouter, coverage 1.0, but only 4 calls in one run). Claude-wide it is 0.9415 (38.4M read vs 2.39M write tokens).
- **By family:** plan 0.965, implement 0.957, review_autofix 0.950, validate 0.909, security_audit 0.708, orchestrate 0.616, clarify 0.245. Clarify's low rate reflects 6 cold one-turn calls, each writing about 109k tokens (runs 53268304215 and 53268273773).
- **Fragmentation:** the clarify prompt-cache layout was previously decided, so it is dropped. No `CONTEXT_BUDGET_WARN` pressure (0).
- **Memory retrieval:** effective (2 of 2 hits). It is slow mainly because of the branch read (S2).
- No new cache recommendation is supported by this window.

## Orchestrator Health

**O1. Restore event-driven poll wake-ups in consumers (R1).**
- Observable flow: tracking #7348 went from validate 53260674742 (`needs_fixes`) to fix-up implement 53267620122 (success at about 07:56). Its force-tick failed, so the next wave waits for cron.
- Indicators to track after the fix:
  - The ratio of `FORCE_TICK_DISPATCH outcome=sent` to `failed`, per repo.
  - The lag from implement PR creation to the next `orchestrate_poll` start.

Finding check: new — same evidence as R1.

**Other health signals, no new change:**
- multi-user-ai-agent issue 491 was auto-answered (`/answer [auto-answered-by-orchestrator]`), and plan 53267591229 then succeeded ($4.15, 529 s). The clarify → plan flow is healthy.
- binance plan-autopilot apply failed (R3).
- Promote cycle 53268160745: candidate `19c196e` frozen, 37 pending fixes, stable 76 commits and 10 h behind. Promote/stable lag was previously decided, so it is dropped.
- Merge lease: PR 12889 held it for 529 s with failing `lint` and 0 waiters (run 53267889552). No starvation.

## Pipeline Flow Bottlenecks

1. **Compute on the review/implement path (largest).**
   - Review 53225549209 took 6650 s, of which the pre-push gate took 2101 s. Implement 53215981997 took 5414 s, of which the gate took 2101 s.
   - S1 and R2 address the gate's repair/re-run waste.
   - Finding check: new — S1 evidence.
2. **Queueing.**
   - CI runner wait: p50 150 s, p95 2617 s.
   - Clarify E2E runs waited 74–164 s on `ubuntu-latest` (runs 53268786689, 53268304215). The runner-scaler probe waited 5.5 min (run 53268479944).
   - Previously decided (CI/hosted-runner queue), so it is dropped. No new recommendation.
3. **Phase handoff latency: cron-only wake-ups in consumers (R1).**
   - Finding check: new — run 53267620122.
4. **Retry overhead.** CI 53248259119 attempt 2 re-failed the same test. One instance is not enough to justify a change.
5. **Validate compute.** Validate 53260674742's harness took 3102 of 3579 s, 25% of its deadline. This is expected.

## Per-Repo Breakdown

### shubhodeep1/coding-workflows
- **Runs:** 999 (truncated). 467 success, 2 failed, 24 cancelled; p50 9 s, p95 2338 s.
- **Cost:** $19.52 Claude and 10.9M OpenRouter tokens.
- **Bottlenecks:** CI runner slots (362,293 slot-s over 13 runs), and pre-push gate repair waste.
- **Failures:** `tests/test_merge_lease.py` on PR 12889.
- **Prioritized actions:**
  1. S1, the pre-push post-repair margin. Finding check: new — runs 53225549209/53215981997.
  2. R2, the collector's `prepush_repair_outcome`. Finding check: new — same runs.
  3. R4, Semble install reason tokens. Finding check: reopened — run 53225549209 `stage=install_unavailable`; answers the 2027-01-01 rejection.

### shubhodeep1/tele-funtoken-msg-scoring
- **Runs:** 909. 401 success, 3 failed, 15 cancelled; p95 1916 s; $4.40 Claude.
- **Failures:** the validate fail was by design; the consumer lint repo-tests step #7265 was previously decided.
- **Prioritized actions:**
  1. R1, the force-tick workflow name. Finding check: new — run 53267620122.
  2. R4, the Semble reason token. Finding check: reopened — validate 53260674742 spent 18.2 s on a failed bootstrap.
  3. Only two evidence-backed actions.

### shubhodeep1/binance-blessings
- **Runs:** 173. 119 success, 1 failed; $2.42, all in the failed audit.
- **Prioritized actions:**
  1. R3 / C1, `PLAN_AUTOPILOT` reason capture. Finding check: new — run 53204476609.
  2. R1. Finding check: new — a consumer with the same default; direct evidence is in tele-funtoken run 53267620122.

### shubhodeep1/multi-user-ai-agent
- **Runs:** 713. 290 success, 0 failed, 2 cancelled; $4.15 on plan.
- **Other:** poller PAT usage was the heaviest (up to 103 calls per poll). It was deferred as designed.
- **Prioritized actions:**
  1. R1. Finding check: new — consumer default; evidence in run 53267620122.

### shubhodeep1/fun-token-multi-chain
- **Runs:** 304. 196 success, 1 failed (`update_workflows` auto-merge; a consumer setting, already alerted).
- **Prioritized actions:**
  1. R1. Finding check: new — consumer default; evidence in run 53267620122.

### shubhodeep1/mongo-explorer, shubhodeep1/fbc_shutdown, shubhodeep1/bitsafe.io
- **Runs:** 96, 98 and 97 respectively, with 0 failures; p95 276–403 s.
- **Prioritized action, same for all three:**
  1. R1. Finding check: new — consumer default; evidence in run 53267620122.

## Metrics Appendix

**Runs and outcomes** (summary; `other` is mostly skipped runs)

| Scope | Runs | Success | Failure | Cancelled | Other | Fail rate (of success+failure) | p50 s | p95 s |
|---|---|---|---|---|---|---|---|---|
| All | 3389 | 1742 | 7 | 41 | 1599 | 0.40% | 11 | 1338 |
| coding-workflows (truncated) | 999 | 467 | 2 | 24 | 506 | 0.43% | 9 | 2338 |
| tele-funtoken-msg-scoring | 909 | 401 | 3 | 15 | 490 | 0.74% | 9 | 1916 |
| multi-user-ai-agent | 713 | 290 | 0 | 2 | 421 | 0% | 8 | 417 |
| fun-token-multi-chain | 304 | 196 | 1 | 0 | 107 | 0.51% | 74.5 | 501 |
| binance-blessings | 173 | 119 | 1 | 0 | 53 | 0.83% | 110 | 530 |
| fbc_shutdown | 98 | 90 | 0 | 0 | 8 | 0% | 130 | 403 |
| bitsafe.io | 97 | 90 | 0 | 0 | 7 | 0% | 152 | 351 |
| mongo-explorer | 96 | 89 | 0 | 0 | 7 | 0% | 132.5 | 276 |

**Tokens, cost and review telemetry**

| Metric | Value |
|---|---|
| Claude calls / cost | 27 / $30.49 |
| Claude input / output / cache-read / cache-write tokens | 596 / 245,751 / 38,406,409 / 2,385,136 |
| `claude_cache_hit_rate` | 0.9415 |
| OpenRouter calls / prompt / completion / cache-read / cache-write / total tokens | 4 / 286,686 / 56,598 / 10,230,383 / 315,906 / 10,889,573 |
| `cache_hit_rate` (coverage) | 0.944 (1.0, 1 run) |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` | 6,000 / 6,713,240 (113 samples) |
| `break_glass_count` / `context_budget_warn_count` | 0 / 0 |
| Codex calls | 0 (the pre-push repair engine's token usage is not captured: data gap) |

**Pre-push gate timing**

| Run | elapsed | run1 | repair | run2 | timeout | hit_timeout |
|---|---|---|---|---|---|---|
| 53225549209 (review) | 2101 | 998 | 1102 | 0 | 900 | true |
| 53215981997 (implement) | 2101 | 997 | 1103 | 0 | 900 | true |

**Runner wait by family:** CI p50/p95 150/2617 s; review_autofix 120 s; update_workflows 97 s; lint_exception_handling 2/151 s; orchestrate_poll 0/2 s.

**GH API**

| Source | Calls | Hot-spot | Remaining |
|---|---|---|---|
| multi-user poll 53268479515 | 98 | process_tracking 82 | 692 |
| multi-user poll 53268111866 | 103 | process_tracking 86 | 1040 |
| tele-funtoken poll 53268015920 | 55 | process_tracking 38 | 4014 |
| other consumer polls | 21–23 | unblock_scan 5 | 1155–1505 |
| env gap check 53267686834 | 204 | 7 repos / 31 jobs | n/a |

No 429 or secondary-limit events were seen.

**Semble / Serena / MCP**

| Metric | Value |
|---|---|
| Semble queries / logged bytes / sources / static_dup_bytes | 0 / 0 / 0 / 0 |
| Semble fallbacks | 26 (contract-test 24; lazy-bootstrap-failed 2) |
| Semble bootstraps / failed / unused / total ms | 2 / 2 / 2 / 27,695 (stage `install_unavailable` ×1) |
| Serena queries / response bytes / tool calls | 0 / 0 / 0 |
| Serena fallbacks | 2 (`disabled`) |
| MCP availability, Serena | probe_ok 0 / probe_failed 0 / probe_skipped 0 |
| Other MCP servers observed | none |

**AI memory:** 2 retrieves, 2 hits, keyword method llm 1 / plain 1 / none 0; tokens 1,390 and 1,597; fail-open 4 (`force-tick` `clone_failed`, `other`); push retries max 1.

**Reviewer findings:** 1 run, 4 reviewers, 13 findings raised, 2 lone findings (both rejected), 0 unavailable.

**Findings check**

| Status | Count |
|---|---|
| new | 5 (force-tick workflow name; pre-push post-repair margin; `prepush_repair_outcome`; `PLAN_AUTOPILOT` reason capture; retrieve read timing) |
| recurring | 0 |
| reopened | 1 (Semble install reason tokens) |
| unverified | 0 |
| dropped: already fixed on this ref | 1 (force-tick clone classifier, PR 12859) |
| dropped: previously decided | 10 (CI runner queue and re-sharding; hosted-runner queue at clarify/E2E fan-out; skipped-run fan-out; poller `process_tracking`; clarify prompt-cache layout; consumer lint repo-tests #7265; poller `SEMBLE_AVAILABLE=false` under lazy mode; promote/stable lag; memory push contention; reviewer prompt growth) |

**Data gaps**
- The run-logs directory was not mounted, so no step-level excerpts were read.
- coding-workflows is truncated by the page limit.
- Most `log_summary` entries note heavy log truncation (up to 1.3M characters), which hides token and telemetry lines.
- The repair engine's token usage is not in `cost_telemetry`.
- The processing report was readable.

<!-- reviewer-findings-table v1 -->
## Reviewer Findings

Counts come from REVIEWER_FINDINGS lines in 1 of 363 review runs in the window; lines are read only from the capped sample of run logs this analysis downloaded, which favours failed and slow runs, so this is a sample, not every review run; 'lone' depends on the consolidator's merge of duplicate findings; runs reporting outcome=unavailable: 0.

Percentages (of lone findings) are shown only for reviewers with at least 20 lone findings in the window; below that, only the counts are shown.

| Reviewer | Runs | Findings raised | Lone | Lone rejected | Lone accepted |
|---|---|---|---|---|---|
| `anthropic/claude-opus-5.5` | 1 | 3 | 0 | 0 | 0 |
| `anthropic/claude-sonnet-5.5` | 1 | 3 | 0 | 0 | 0 |
| `openai/gpt-6-luna` | 1 | 3 | 1 | 1 | 0 |
| `z-ai/glm-5.3-flash` | 1 | 4 | 1 | 1 | 0 |

## Deep Audit — Workflows & Scripts (2027-01-02)

Scope of this pass: depth over breadth. I read these files line by line: `scripts/gh_helpers.sh` (the retry, JSON and curl helpers, lines 2805–2935 and 4292–4773), `scripts/orchestrate_force_tick.sh`, `scripts/unblock_judge.sh` (the hold, close, ops and cancel paths), `scripts/tg_helpers.sh` (lines 15–40 and 590–760), `scripts/workflow_failure_heal_intake.sh` (lines 340–420, 1105–1195 and 3455–3485), `scripts/dispatch_and_watch_workflow_run.sh` (lines 1290–1429), `.github/workflows/implement.yml` (lines 1–200, 250–467, 2497–2540, 2770–2920 and 5064–5292), `.github/workflows/test-and-mark-stable.yml` (lines 3150–3700), `.github/workflows/sync_ai_labels.yml` (all of it), `.github/workflows/workflow-log-analysis.yml` (lines 100–150 and 960–1010), `.github/workflows/orchestrate_poll.yml` (lines 4040–4121) and the memory-maintenance wrapper and reusable workflow. The other workflows got grep-level checks only: untrusted-input interpolation, `${{ }}` in `run:` bodies, `CODEX_VERSION`, `concurrency:` and schedules.

Overlap with the report above: the force-tick workflow-name default (`orchestrate_force_tick.sh:420`) and its discarded stderr (`:425`) are already covered by **R1** / **G1**, so they are not raised again. BUG-003 below may be related to **R3** / **C1**. API-006 touches the same script as R1 but concerns a different code path.

### Section 1: Bug & Correctness Sweep

- **BUG-001** — `scripts/gh_helpers.sh:4606-4680` (`gh_api_json_to_file`)
  - **Severity:** Medium · **Category:** `bug`
  - **Description:** Unlike `gh_retry` (line 4382) and `gh_retry_to_file` (lines 4519-4527), the non-zero-exit branch (lines 4647-4668) never calls `_is_gh_permanent_failure`. A 404, 401, 422 or GraphQL schema error is retried up to `GH_RETRY_MAX_ATTEMPTS` (default 5) times, with 1+2+4+8 = 15 s of sleep and 5 API calls, before it fails.
    - The helper's own doc comment at lines 2896-2898 names only `gh_retry` and `gh_retry_to_file` as checking for permanent failures.
    - Affected callers that do not pin `GH_RETRY_MAX_ATTEMPTS=1`:
      - `scripts/workflow_failure_heal_intake.sh:1119`: the `issue_not_found` reject path, so every bogus report pays the full retry cost.
      - `workflow_failure_heal_intake.sh:1139`, `:1146`, `:1171`, `:2598` and `:2629`.
      - `scripts/workflow_failure_heal_report.sh:110` and `:258`.
      - `scripts/check_failure_triage.sh:2157` and `:2349`.
      - `scripts/release_gate_reuse_check.sh:112` and `:159`.
  - **Recommended fix:** in the `else` branch at line 4647, after `stderr_content=$(cat …)`, insert the same block `gh_retry_to_file` uses at lines 4519-4527: a warning with `_gh_actions_escape "$(_gh_final_stderr_excerpt …)"`, `rm -f "${stderr_file}"`, `: > "${outfile}"`, `return 1`. Also update the comment at lines 2896-2898.

- **BUG-002** — `scripts/gh_helpers.sh:4704-4773` (`curl_gh_api`)
  - **Severity:** Medium · **Category:** `bug`
  - **Description:** Every non-2xx status that is not a rate limit falls into the backoff branch (lines 4752-4759) and is retried 5 times: 400, 401, 404 and 422 alike. The helper also has no equivalent of `gh_retry`'s "Q2=A" unsafe-POST gate (lines 4294-4304), so a `-X POST` passed through it would be repeated.
    - Today's callers are GETs only: `scripts/tg_helpers.sh:613`, `:676`, `:726` and `:733`.
    - The `/user` caller already works around the problem by capping attempts at 2 (`tg_helpers.sh:606-609`: "A 403 from /user is permanent for installation tokens").
  - **Recommended fix:**
    - Classify on `http_code` before backing off: `case "${http_code}" in 400|401|404|422) rm -f …; return 1 ;; esac`. This matches the `_is_gh_permanent_failure` set at line 2906.
    - Set `max_attempts=1` when the arguments contain `-X POST`, `--request POST`, `-d` or `--data` and no leading `--idempotent`, mirroring `gh_retry`.

- **BUG-003** — `.github/workflows/workflow-log-analysis.yml:124` and `.github/workflows/orchestrate_poll.yml:4069`
  - **Severity:** Medium · **Category:** `bug`
  - **Description:** These are the only two places that default `CODEX_VERSION` to `'v0.114.0'`. Every other workflow, and `scripts/codex_isolated_exec.sh:308,695`, uses `v0.171.0`.
    - In `collect-logs`, the stale default feeds `install-codex` (`workflow-log-analysis.yml:627-629`) and the isolated run in `scripts/issue_pr_audit_run.sh:202`.
    - In the poller's `Run plan audit` step it feeds `plan_autopilot.py:2276`, which calls `codex_isolated_exec.sh run`. That script builds its image with `--build-arg CODEX_VERSION=${CODEX_VERSION}` (lines 695-696), so the audit sandbox gets a Codex CLI 57 minor versions older than the rest of the pipeline.
    - Whether this contributed to the failed apply in run 53204476609 (report R3/C1) is an inference only. [NEEDS VERIFICATION]
  - **Recommended fix:** change both defaults to `${{ vars.CODEX_VERSION || 'v0.171.0' }}`. Add a CI assertion, next to `tests/test_workflow_file_size_limit.py`, that every `CODEX_VERSION` / `CLARIFY_CODEX_VERSION` default in `.github/workflows/*.yml` equals the `ARG CODEX_VERSION=` default in `scripts/codex_isolated_exec.sh:308`.

- **BUG-004** — `.github/workflows/implement.yml:2913-2918`
  - **Severity:** Low · **Category:** `bug`
  - **Description:** The phase-transition edit (`--add-label 'ai:implementing' --remove-label 'ai:awaiting-approval'`) is wrapped in `>/dev/null 2>&1 || true` with no log line, on both the fallback path (line 2914) and the common path (line 2918).
    - If it fails, the issue keeps `ai:awaiting-approval` and lacks `ai:implementing` while the run continues.
    - The duplicate-run guard in the precheck (lines 336-339) keys on `ai:implementing`. A later `/approved` therefore passes it and starts a second implement run once the concurrency slot (lines 178-180) frees.
    - The failure is also invisible in logs.
  - **Recommended fix:** on both paths, replace `|| true` with `|| echo "::warning::Could not move issue #${ISSUE_NUMBER} to ai:implementing; a later /approved can start a duplicate run."`, reusing the warning style at line 2912. Also emit `AI_PHASE_GATE_V1 phase=implement gate=phase_transition outcome=warn issue=${ISSUE_NUMBER}` so the collector can count it.

- **BUG-005** — `scripts/orchestrate_force_tick.sh:395-417`
  - **Severity:** Low · **Category:** `bug`
  - **Description:** When `memory_force_tick_put` exits non-zero, line 400 warns "memory claim failed unexpectedly". Execution then falls through to the `claim_stored != "true"` branch, which warns again at line 416 ("memory claim failed"). One failure produces two warnings, and the collector's fail-open counts in the report's AI Memory Health section may double-count it (inference).
  - **Recommended fix:** set a local `claim_failed=true` at line 400, and skip the line-416 warning when it is already set.

- **BUG-006** — `scripts/tg_helpers.sh:726-736` (`_tg_newest_comments_json`)
  - **Severity:** Low · **Category:** `bug`
  - **Description:** Both `curl_gh_api` calls omit `--max-time`. The sibling calls at lines 613 and 676 pass `--max-time 30`, and the comment at lines 674-675 explains why: "so a stalled read cannot hold cleanup until the job timeout". A stalled read here blocks the Telegram step for up to 5 attempts with no time bound.
  - **Recommended fix:** add `--max-time 30` to both calls at lines 726 and 733.

- **SEC-001** — `.github/workflows/implement.yml:5192-5194`; `.github/workflows/test-and-mark-stable.yml:3372-3374` and `3465-3467`
  - **Severity:** Low · **Category:** `security`
  - **Description:** Raw `gh` stderr is printed unescaped:
    - `cat "${RUNTIME_DIR}/created_pr_url.err"` in implement.yml.
    - `sed 's/^/  /' "${TRACKING_ERR_FILE}"` / `"${CHILDREN_ERR_FILE}"` in test-and-mark-stable.yml.

    GitHub error bodies can echo request content, and a line starting with `::` is parsed as a workflow command. The helpers already solved this for their own output (`_gh_actions_escape` and `_gh_final_stderr_excerpt` at `gh_helpers.sh:2827-2870`, the SEC-001 follow-up to #8095). The two-space `sed` prefix may already neutralise command parsing. [NEEDS VERIFICATION]
  - **Recommended fix:** print `echo "::warning::  stderr: $(_gh_actions_escape "$(_gh_final_stderr_excerpt "${file}")")"` instead. `gh_helpers.sh` is already sourced in all three steps (implement.yml:5074; test-and-mark-stable.yml:3230).

- **SEC-002** — `scripts/tg_helpers.sh:614`, `677`, `727` and `734`
  - **Severity:** Low · **Category:** `security`
  - **Description:** The GitHub token is passed on curl's command line (`-H "Authorization: token ${GH_TOKEN}"`). On a shared self-hosted runner (`do-runner`, selected in many `runs-on:` expressions, e.g. `sync_ai_labels.yml:42`), any process under the same UID can read it from `/proc/<pid>/cmdline` while curl runs. `gh` reads `GH_TOKEN` from the environment and avoids this. [NEEDS VERIFICATION] whether do-runner jobs share a UID with other workloads.
  - **Recommended fix:** pass the header through a file descriptor: `-H @<(printf 'Authorization: token %s' "${GH_TOKEN}")` (curl ≥ 7.55 supports `-H @file`). Keep the header text out of logs.

### Section 2: GitHub API Call Redundancy Audit

- **API-001** — `.github/workflows/test-and-mark-stable.yml:3293-3316`, plus the same block at the `DW_TIMEOUT_CANCEL=` lines 2780, 2918, 3030 and 3813
  - **Severity:** Medium · **Category:** `api-redundancy`
  - **Description:** After a completion-watch timeout, `scripts/dispatch_and_watch_workflow_run.sh` already reads the watched run's jobs (line 1343, `dispatch_watch_read_watched_jobs`) and cancels the run under the same `DISPATCH_WATCH_CANCEL_ON_TIMEOUT` switch (lines 1389-1417; the comment at line 1393 calls the workflow copy its "twin").
    - Each workflow step then parses the `::error::… run #N timed out` line and repeats both calls: a jobs read at line 3296 and a cancel POST at line 3311.
    - Current: 2 jobs reads + 2 cancel POSTs per timed-out dispatch, in 5 steps. Proposed: 1 + 1.
    - Caveat: the job checks out scripts at `ref: main` (line 3191). If a workflow ever runs with an older watcher copy that lacks the in-script cancel, the duplicate is its only cancel. The guard comment at line 3266 suggests that compatibility is deliberately maintained. [NEEDS VERIFICATION]
  - **Recommended fix:** split the finding in two halves, and do not apply the removal as a single change.
    - **Jobs-read half:** apply REUSE-003 (API Call Consolidation section). It reads `jobs=` and `queued_without_runner=` from the watcher's `DISPATCH_WATCH_RESULT` line (script line 1386), keeps the `::warning::Timed-out child run #… jobs=… queued_without_runner=…` text byte-identical, and falls back to the current read when the line is missing.
    - **Cancel half: `RISKY_SKIP`, manual design review required.** Keep the workflow-side cancel (line 3311 and its four twins). `tests/test_test_and_mark_stable_dispatch_watch_timeout_cancel.py:396-407` pins two cancels plus the warning line. The `--max-runner-wait-secs` guard at line 3266 shows that older watcher copies are still supported, and for those copies the workflow cancel is the only one, so removing it can orphan a timed-out child (#9532).

- **API-002** — `scripts/unblock_judge.sh:2694-2708` (`unblock_run_ops`, `add_labels`)
  - **Severity:** Low · **Category:** `api-batching`
  - **Description:** The loop makes one `gh api -X POST …/issues/${issue}/labels -f "labels[]=${label}"` per label, with a per-label `ensure_label_exists`. The latter is cached per process through `_AI_LABEL_ENSURED_CACHE` (`scripts/label_helpers.sh:207-231`).
    - Current: N POSTs per `add_labels` op. Proposed: 1.
  - **Recommended fix:**
    1. Collect the labels that pass the `close_failed` and `ai:unblock-closed` filters into an array.
    2. Run `unblock_project_terminal_recheck add_labels` once if `ai:unblock-closed` is in the array.
    3. Issue one POST with repeated `-f "labels[]=…"` arguments. The idempotent label POST in `label_helpers.sh:270` / `:307` already takes multiple labels.
    4. Log the failure once with `labels=<csv>`.

- **API-003** — `scripts/unblock_judge.sh:2165-2192` (`unblock_heal_already_fixed`)
  - **Severity:** Low · **Category:** `api-batching`
  - **Description:** One REST `pulls?state=closed&head=<owner>:ai/issue-<N>` read per candidate (up to 3, per the comment at line 2167), inside a `while read` loop.
    - Current: up to 3 calls. Proposed: 1.
  - **Recommended fix:** one aliased GraphQL query (`c0: repository(owner:$o,name:$r){pullRequests(headRefName:"ai/issue-N",states:MERGED,last:10){nodes{number mergedAt baseRefName headRefName mergeCommit{oid}}}}`, and so on). Extend the pattern of `_fetch_linked_pr_status_graphql` in `scripts/orchestrate_poll_process.sh` (the BATCH_HELPER registry in CLAUDE.md §15). Fail open to the current per-candidate REST loop.

- **API-004** — `scripts/unblock_judge.sh:3764-3787` (cancel-claim fix-up reads)
  - **Severity:** Low · **Category:** `api-batching`
  - **Description:** A per-fix-up `gh_retry gh api "repos/${REPOSITORY}/issues/${fixup}"` inside a `for` loop, capped at 10 (line 3761).
    - Current: up to 10 calls. Proposed: 1 GraphQL call.
    - `unblock_actions.py cancel-fixups` consumes REST-shaped issue objects (`labels[].name`, `user.login`, `state`), so a shape adapter is needed. [NEEDS VERIFICATION]
  - **Recommended fix:** an aliased `issue(number:N){number state stateReason body author{login} labels(first:50){nodes{name}}}` query, mapped to the REST keys in jq before writing `${fixup_issues}`. Fall back to the REST loop on a GraphQL error. Keep the current 404 skip: a null alias means skip.

- **API-005** — `scripts/unblock_judge.sh:667-670`, `1442-1445` and `3691-3694`
  - **Severity:** Low · **Category:** `api-redundancy`
  - **Description:** The same fallback (`gh api "repos/${REPOSITORY}" --jq '.default_branch'` when `git symbolic-ref` returns nothing) is copied into three functions. One item evaluation can call it up to 3 times when `TARGET_DIR` is detached.
    - Current: ≤ 3 calls. Proposed: ≤ 1.
  - **Recommended fix:** add a `unblock_default_branch` helper that memoises into a global such as `UNBLOCK_DEFAULT_BRANCH_CACHE` (check the name is unused first, per §10), and call it from all three sites.

- **API-006** — `scripts/orchestrate_force_tick.sh:57-67`, `103-115` and `274-296`
  - **Severity:** Low · **Category:** `api-batching`
  - **Description:** When `--tracking-issue` is absent, the script reads `pulls/<n>`, which 404s for plain issues, and then `issues/<n>` for the same number. That is 2 REST calls per phase-end tick for issue-scoped callers.
    - Current: 2. Proposed: 1.
  - **Recommended fix:** one `repository(owner,name){issueOrPullRequest(number:N){... on PullRequest{headRefName baseRefName body} ... on Issue{body}}}` query. Feed `headRefName` / `baseRefName` / `body` to the existing Python extractor at lines 69-101. Keep the REST pair as the fail-open fallback.

- **API-007** — `scripts/tg_helpers.sh:723-737` (`_tg_newest_comments_json`)
  - **Severity:** Low · **Category:** `api-batching`
  - **Description:** The function makes 2 REST calls: an issue read to get `comments`, then the last page. Its comment (lines 717-720) says the existing comments read could not be reused.
    - Current: 2. Proposed: 1 GraphQL `issue(number:N){comments(last:100){nodes{databaseId body createdAt author{login}}}}` call.
    - Callers filter on REST fields (`.id`, `.user.login`) and on the signed-comment trust logic, so an adapter is required. [NEEDS VERIFICATION]
  - **Recommended fix:** add a jq mapping to REST keys (`{id: .databaseId, body, created_at: .createdAt, user: {login: .author.login}}`). Fall back to the 2-call REST path on any GraphQL failure.

- **API-008** — `scripts/workflow_failure_heal_intake.sh:1119-1134`
  - **Severity:** Low · **Category:** `api-batching`
  - **Description:** When the claimed label is missing from the issue, the script makes a second, paginated `issues/<n>/events` read to find the `labeled` event.
    - Current: 1 + P calls (P ≥ 1 event pages). Proposed: 1.
  - **Recommended fix:** fetch the issue labels and `timelineItems(itemTypes:[LABELED_EVENT], last:100){nodes{... on LabeledEvent{label{name}}}}` in the single bind read. Keep `_report_auth_reject "label_unverifiable"` on read failure. The 404 retry cost of the current `gh_api_json_to_file` call on this path is covered by BUG-001.

### Section 3: Code Duplication & Modularization Opportunities

- **DUP-001** — `.github/workflows/test-and-mark-stable.yml`, the `DW_TIMEOUT_*` block, anchors at lines 2780, 2918, 3030, 3301 and 3813 (the full copy is lines 3286-3332)
  - **Severity:** Medium · **Category:** `duplication`
  - **Description:** About 45 lines (timeout run-id parse, jobs read, cancel-switch parse, cancel, runner-wait exit) are pasted into 5 dispatch steps, roughly 10 KB of workflow bytes. Most of it duplicates the watcher itself (API-001).
  - **Recommended fix:** do not make this depend on removing the workflow-side cancel; that half of API-001 is `RISKY_SKIP`. Move the whole block, the cancel included, into `dispatch_and_watch_workflow_run.sh` as a new mode, `--step-exit <log_file> <rc>`, alongside the existing `--cancel-issue-runs` mode at lines 975 and 1008-1011. The mode would do four things:
    - the timeout run-id parse;
    - the jobs read, or REUSE-003's log parse, keeping the `::warning::Timed-out child run #…` text byte-identical;
    - the `DW_TIMEOUT_CANCEL` / `DISPATCH_WATCH_CANCEL_ON_TIMEOUT` switch and the cancel POST, so the second cancel that `tests/test_test_and_mark_stable_dispatch_watch_timeout_cancel.py:396-407` pins stays;
    - the runner-wait exit at lines 3322-3329: print the warning and exit 0, otherwise exit `<rc>`.
    - [NEEDS VERIFICATION] The mode lives in the watcher script, so an older watcher copy would lack it. Callers must keep the `grep -q` capability guard pattern from line 3266, with the current inline block as the fallback.
    - Signature: `dispatch_watch_step_exit()` with `log_file="$1"` and `rc="$2"`.
    - Callers: the 5 steps above, each reduced to `… | tee "${DW_TIMEOUT_LOG}" || DW_TIMEOUT_RC=$?; bash ./scripts/dispatch_and_watch_workflow_run.sh --step-exit "${DW_TIMEOUT_LOG}" "${DW_TIMEOUT_RC}"`.

- **DUP-002** — `scripts/gh_helpers.sh:4329-4443` (`gh_retry`), `4504-4548` (`gh_retry_to_file`) and `4622-4671` (`gh_api_json_to_file`)
  - **Severity:** Low · **Category:** `duplication`
  - **Description:** The three retry loops are near-identical: permanent-failure check, rate-limit alert plus breaker plus wait, exponential backoff. They have already drifted apart:
    - Only `gh_retry` honours `GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS` (lines 4419-4428, 4447-4454) and `GH_RETRY_AFTER_CALL_HOOK` (line 4298).
    - Only two of the three check for permanent failures (BUG-001).
  - **Recommended fix:** extract `_gh_retry_after_failure <attempt> <max_attempts> <stderr_file> -- <cmd…>`. It returns 0 to retry, 1 for a permanent stop and 75 to give up on a rate limit, and owns the shared warnings, breaker and waits. Each wrapper keeps only its own output handling. Callers: the three functions above, with their external contract unchanged.

- **DUP-003** — `scripts/unblock_judge.sh:1582-1595`, `2009-2021`, `2090-2103` and `2180-2189`
  - **Severity:** Low · **Category:** `duplication`
  - **Description:** Four copies of the sequence "check the trusted marker in `item_comments.json` → POST comment → POST `ai:closed` → PATCH `state=closed state_reason=completed`, logging `comment_failed` / `label_failed` / `close_failed`". The fourth copy skips the label.
  - **Recommended fix:** add `unblock_close_completed <marker> <body> <log_head> <add_closed_label:true|false>` to `unblock_judge.sh`. It echoes `closed|comment_failed|label_failed|close_failed`; callers keep their own log suffixes. Its body is the current block at lines 1579-1595, parameterised.

- **DUP-004** — `.github/workflows/workflow-log-analysis.yml:965-1002`, `1626-1660`, `2987-3021` and `3661-3695`; `.github/workflows/plan.yml:157`
  - **Severity:** Low · **Category:** `duplication`
  - **Description:** The "Cache Codex CLI → Install → Persist to tool cache → Restore from cache" four-step sequence appears 4 times in one workflow, plus once in `plan.yml`. It wraps the existing composite `.github/actions/install-codex`.
  - **Recommended fix:** add optional inputs to `.github/actions/install-codex` (e.g. `cache: 'true'`, `cache_key_suffix: 'v2'`) that run `actions/cache` plus the persist and restore shell internally. Replace each four-step block with one `uses:`. This also fixes CONSIST-001.

- **DUP-005** — `Record GH_PAT budget at … start/end`, `Install gh call counter` and `Activate signed job-token comments` steps
  - **Severity:** Low · **Category:** `duplication`
  - **Description:**
    - There are 24 "end" budget steps across 9 workflows, 8 of them in `test-and-mark-stable.yml`.
    - 24 "Install gh call counter" steps.
    - The inline "start" block (e.g. lines 3162-3174) is copied once per job because no checkout exists yet.
  - **Recommended fix:** a composite action `.github/actions/gh-pat-budget` with inputs `phase` (`start|end`), `workflow` and `job`. `end` calls `gh_pat_budget` (`gh_helpers.sh:1364`); `start` keeps the checkout-free inline read. Callers: the 24 end steps and the paired start steps. This also recovers workflow bytes (EXPR-004).

- **DUP-006** — `scripts/check_failure_triage.sh:421`, `scripts/workflow_failure_heal_report.sh:56` and `scripts/workflow_failure_heal_intake.sh:366-371`
  - **Severity:** Low · **Category:** `duplication`
  - **Description:** Each script redefines `gh_api_json_to_file` as a no-validation pass-through when `gh_helpers.sh` fails to source. The fallback silently drops the JSON validation and the error-body truncation the helper guarantees (lines 4625-4628, 4678).
  - **Recommended fix:** move one fallback into a tiny shared `scripts/gh_fallbacks.sh` that validates with `jq empty` and truncates on failure. Source it after `gh_helpers.sh` in the three callers.

### Section 4: Expression Size Limit Risk Assessment

I could not measure byte counts exactly with read-only tools. The estimates below come from line counts and a manual review of line lengths; treat them as inferences.

- **EXPR-001** — `.github/workflows/implement.yml:261-456` ("Precheck approval phase label")
  - **Severity:** Medium · **Category:** `expression-limit`
  - **Description:** The body is about 195 lines, with long single-line JSON literals at lines 349-350 and long jq and hint strings at lines 442-450. Estimated 14,000–17,000 characters after YAML indentation is stripped, which leaves about 4,000–7,000 of headroom under 21,000. [NEEDS VERIFICATION]: run the guard in `tests/test_workflow_file_size_limit.py`.
    - It counts as an expression only because of 5 `${{ github.repository }}` uses (lines 276, 321, 372, 396, 408).
  - **Recommended fix:** replace those 5 with `${GITHUB_REPOSITORY}`, which is identical in a `workflow_call` job. The body then contains no `${{ }}` and drops out of the 21,000 limit entirely. If more logic is ever added, extract the no-phase restore block (lines 340-455) to `scripts/implement_precheck_no_phase_restore.sh`.

- **EXPR-002** — `.github/workflows/implement.yml:5072-5290` ("Create Pull Request")
  - **Severity:** Medium · **Category:** `expression-limit`
  - **Description:** The body is about 218 lines, including the `pr_base_handoff_if_missing` function and the recovery loop. Estimated 15,000–17,500 characters, leaving about 3,500–6,000 of headroom. [NEEDS VERIFICATION]
    - Its interpolations are all `${{ github.repository }}` (lines 5100, 5126, 5205, 5253, 5258).
    - Line 5167 in the same step already uses `${GITHUB_REPOSITORY}`, so the step is internally inconsistent.
  - **Recommended fix:** switch the 5 uses to `${GITHUB_REPOSITORY}`, making the body expression-free. Move the recovery loop (lines 5190-5280) to `scripts/implement_pr_create_recover.sh` if the step grows again.

- **EXPR-003** — `.github/workflows/implement.yml:807-1010` ("Resolve integration ref") and `549-674` ("Safety check for existing PR")
  - **Severity:** Low · **Category:** `expression-limit`
  - **Description:** These are large bodies (about 200 and 125 lines) whose only interpolations are `${{ github.repository }}` / `${{ github.sha }}` (lines 584, 839, 840, 971). Estimated 8,000–14,000 characters. I did not read them line by line. [NEEDS VERIFICATION]
  - **Recommended fix:** use `${GITHUB_REPOSITORY}` / `${GITHUB_SHA}` so both bodies leave the expression budget. The same substitution applies to `github.run_id`, `github.run_attempt`, `github.actor` and `github.server_url` across implement.yml (e.g. lines 2964-2967, 5562-5571, 6157-6164), using `GITHUB_RUN_ID`, `GITHUB_RUN_ATTEMPT`, `GITHUB_ACTOR` and `GITHUB_SERVER_URL`.

- **EXPR-004** — workflow file size: `.github/workflows/test-and-mark-stable.yml` (6,655 lines) and `.github/workflows/implement.yml` (6,471 lines)
  - **Severity:** Medium · **Category:** `expression-limit`
  - **Description:**
    - Earlier recorded sizes:
      - implement.yml: 440,172 bytes (`docs/completed/digitalocean-runners-for-consumer-pipelines-plan.md:190`).
      - test-and-mark-stable.yml: 418,094 bytes (`docs/completed/shorten-promote-cycle-plan.md:113`).
    - With today's line counts (about 68 bytes per line, inferred from the implement.yml figure), both are likely 430,000–460,000 bytes. That is inside the 480,000 guard but under §24's "aim for 50,000+ bytes of headroom". [NEEDS VERIFICATION]: run `wc -c`.
    - By line count, the next largest are `plan.yml` (6,305 lines), `ci.yml` (5,953) and `review_autofix.yml` (5,351).
  - **Recommended fix:** in test-and-mark-stable.yml, DUP-001 removes about 10 KB and DUP-005 removes several KB more. In implement.yml, move the bodies from EXPR-001/002 into `scripts/` using the `review_autofix_step_<slug>.sh` pattern in agents.md ("Workflow file size limit"). Never raise the guard.

- **Excluded (checked, not at risk):** `test-and-mark-stable.yml:3229-3474` is the largest body in that file, but it routes every value through `env:` and has no `${{ }}`, so the 21,000 limit does not apply. The same holds for `sync_ai_labels.yml:118-176` apart from the one interpolation at line 139 (CONSIST-002).

### Section 5: Cross-Cutting Concerns

- **DEAD-001** — `.github/workflows/implement.yml:2829-2842`
  - **Severity:** Low · **Category:** `dead-code`
  - **Description:**
    - The step re-fetches the issue at line 2789, exits on an empty result (lines 2790-2794) and writes the file at line 2795.
    - The REST fallback at line 2841 can therefore only run if `jq` fails on a body fetched a few lines earlier.
    - The comment at line 2829 ("Reuse the issue snapshot fetched in 'Fetch issue metadata'") is stale: the snapshot now comes from this step's own recheck.
  - **Recommended fix:** update the comment to name line 2789 as the source. Replace the REST fallback with a fail-closed `SKIP_IMPLEMENT=true` plus `AI_PHASE_GATE_V1 … reason=metadata_unparseable`; this saves 1 call on that path.

- **CONSIST-001** — `.github/workflows/workflow-log-analysis.yml:627` vs `974`, `1630`, `2991` and `3665`
  - **Severity:** Low · **Category:** `consistency`
  - **Description:** `install-codex` is pinned to `@91b30f6fba400686c5dded34423f88f1ea10e163` in the `collect-logs` job and to `@cbe65b01a1ff0890a0149a244ee46121065a0c45` in the four other jobs of the same workflow. Two action revisions run in one workflow, together with the stale version in BUG-003.
  - **Recommended fix:** pin all five to the same SHA (the newer one, after checking its changelog), or fold them together via DUP-004.

- **CONSIST-002** — `.github/workflows/sync_ai_labels.yml:139`
  - **Severity:** Low · **Category:** `consistency`
  - **Description:** `if [ "${{ inputs.dry_run }}" = "true" ]` interpolates directly into shell, while the later steps bind the same input through `env: DRY_RUN` (lines 184, 273). The input is `type: boolean` (lines 7-11 and 19-23), so it is not injectable today, but the pattern is inconsistent.
  - **Recommended fix:** add `DRY_RUN: ${{ inputs.dry_run }}` to the `sync` step's `env:` and test `"${DRY_RUN:-false}" = "true"`.

- **CONSIST-003** — `scripts/unblock_judge.sh`: raw `gh api` reads vs `gh_retry` for the same endpoint
  - **Severity:** Low · **Category:** `consistency`
  - **Description:** `repos/${REPOSITORY}/issues/<n>` is read raw at lines 1179, 1189, 1341 and 5273, but through `gh_retry` at lines 3774, 4554, 5086, 6554 and 6619. The file has 107 raw `gh api` occurrences.
    - A transient 5xx on the raw reads turns into `unknown` / skip for the whole hold evaluation.
    - The #12591 comment at lines 3767-3773 documents that `gh_retry` still surfaces `HTTP 404` to the caller's grep.
  - **Recommended fix:** route the hold-condition reads (lines 1179, 1189, 1208, 1223, 1254-1255, 1341) through `gh_retry`. Leave the writes as they are: their callers document "retried next run".

- **SHELL-001** — `scripts/tg_helpers.sh:34-36`
  - **Severity:** Low · **Category:** `shellcheck`
  - **Description:** The fallback `curl_gh_api() { curl "$@"; }` has no `--fail`, so HTTP 4xx and 5xx return 0 and error JSON is treated as data. The callers at lines 726-731 are partly protected by `jq` type checks.
  - **Recommended fix:** `curl_gh_api() { curl --fail-with-body "$@"; }`, or `-f` for older curl.

- **SHELL-002** — `.github/workflows/test-and-mark-stable.yml:3387`
  - **Severity:** Low · **Category:** `shellcheck`
  - **Description:** `for JOB_ID in ${CAP_JOB_IDS}` relies on unquoted word splitting (SC2086), which is also subject to globbing. The regex guard at line 3388 limits the impact.
  - **Recommended fix:** `mapfile -t cap_job_ids <<< "${CAP_JOB_IDS}"`, then `for JOB_ID in "${cap_job_ids[@]}"`.

- **DEBT-001** — runner concurrency: `.github/workflows/internal-memory-maintenance.yml:1-27` and `.github/workflows/memory_maintenance.yml:14-24`
  - **Severity:** Low · **Category:** `tech-debt`
  - **Description:** Neither the wrapper (scheduled with `cron: "0 3 1 * *"`, plus `workflow_dispatch` with trim and restore inputs) nor the reusable job defines `concurrency:`. A manual trim or restore dispatch that overlaps the monthly run starts two 20-minute jobs that race leased force-pushes. `scripts/ai_memory_history_trim.py:312-322` (`--force-with-lease`) keeps the data safe, but the losing run spends its runner slot for nothing.
    - Jobs per event: 1 before and 1 after. Overlapping runs go from 2 concurrent jobs to 1 running plus 1 queued.
  - **Recommended fix:** `NEEDS_VERIFICATION`; do not add a plain concurrency group. The release gate waits on this workflow: the `dispatch_memory_maintenance` step in `test-and-mark-stable.yml` (lines 2972-3014) dispatches `internal-memory-maintenance.yml` with `--registration-timeout-secs 900` and `--completion-timeout-secs 2400`.
    - `tests/test_memory_maintenance_contract_noop.py:158` budgets registration plus one child run (900 + 20 × 60 < 2400). A gate child queued behind a 20-minute maintenance run needs up to 1200 s of waiting plus 1200 s of its own run, which exceeds the 2400 s watch and fails the gate.
    - A concurrency group keeps only one pending run and cancels an older pending run when a newer one arrives, whatever `cancel-in-progress` says. A second dispatch could therefore cancel the gate's pending child.
    - Any design must keep the gate's dispatch out of the serialised group (for example, a group key that includes the run id for `workflow_dispatch` runs without `history_trim` / `history_restore`). Otherwise it must raise the gate's completion budget and the test's hierarchy together, while keeping `timeout-minutes: 97` and the §24 size limits intact.
    - Any group must keep `cancel-in-progress: false`, because the job writes state (§26).

- **DEBT-002** — `.github/workflows/internal-memory-maintenance.yml:10-18` vs `.github/workflows/memory_maintenance.yml:4-12` and `532-533`
  - **Severity:** Low · **Category:** `tech-debt`
  - **Description:** The wrapper declares `history_trim` / `history_restore` dispatch inputs but passes no `with:`. The reusable workflow declares no `workflow_call` inputs and reads `github.event.inputs.*`, which is the caller's event. This works only as an implicit contract: a consumer wrapper that omits those dispatch inputs silently loses the manual trim and restore path.
  - **Recommended fix:** declare both inputs under `workflow_call.inputs` (with defaults `false` / `''`), pass them with `with:` from the wrapper, and read `inputs.*` with a `github.event.inputs.*` fallback for older wrappers (§10 backward compatibility).

- **TODO/FIXME/HACK markers:** none found in `scripts/*.sh`, `scripts/*.py` or `.github/workflows/*.yml`. The only match is the regex literal `NONE|TBD|TODO` at `scripts/files_touched_scope_guard.py:1394-1396`, which is not a marker. No finding.

### Section 6: Summary & Severity Matrix

#### 6A. Findings Summary Table

| Severity | Count | IDs |
|---|---|---|
| Critical | 0 | — |
| High | 0 | — |
| Medium | 8 | BUG-001, BUG-002, BUG-003, API-001, DUP-001, EXPR-001, EXPR-002, EXPR-004 |
| Low | 26 | BUG-004, BUG-005, BUG-006, SEC-001, SEC-002, API-002, API-003, API-004, API-005, API-006, API-007, API-008, DUP-002, DUP-003, DUP-004, DUP-005, DUP-006, EXPR-003, DEAD-001, CONSIST-001, CONSIST-002, CONSIST-003, SHELL-001, SHELL-002, DEBT-001, DEBT-002 |

Total: 34 findings (0 Critical, 0 High, 8 Medium, 26 Low). The cancel half of API-001 and the DEBT-001 concurrency group need design review before implementation (see each entry).

#### 6B. Estimated Remediation Scope

| Category | Files Touched | Estimated Effort |
|---|---|---|
| Critical/High bug fixes | None at Critical/High. The Medium bugs touch `scripts/gh_helpers.sh`, `.github/workflows/workflow-log-analysis.yml`, `.github/workflows/orchestrate_poll.yml` and one new CI test assertion | Small |
| API call optimization | `.github/workflows/test-and-mark-stable.yml`, `scripts/unblock_judge.sh`, `scripts/orchestrate_force_tick.sh`, `scripts/tg_helpers.sh`, `scripts/workflow_failure_heal_intake.sh` | Medium |
| Code modularization | `scripts/dispatch_and_watch_workflow_run.sh`, `scripts/gh_helpers.sh`, `scripts/unblock_judge.sh`, `.github/actions/install-codex`, a new `.github/actions/gh-pat-budget`, `scripts/check_failure_triage.sh`, `scripts/workflow_failure_heal_report.sh`, `scripts/workflow_failure_heal_intake.sh`, and 9 workflows for the budget-step fold | Large |
| Expression size reduction | `.github/workflows/implement.yml` (swap `${{ github.* }}` for `GITHUB_*` env vars), `.github/workflows/test-and-mark-stable.yml` (via DUP-001 / DUP-005) | Small |
| Medium/Low fixes | `.github/workflows/implement.yml`, `.github/workflows/sync_ai_labels.yml`, `.github/workflows/workflow-log-analysis.yml`, `.github/workflows/memory_maintenance.yml`, `.github/workflows/internal-memory-maintenance.yml`, `scripts/tg_helpers.sh`, `scripts/orchestrate_force_tick.sh`, `scripts/unblock_judge.sh` | Medium |
## API Call Consolidation & Dead-Call Analysis (2027-01-02)

### Safety Tag Legend
- **`SAFE_TO_MERGE`:** static reading proves every precondition. The calls share the same endpoint or a strict subset of fields, with the same filters and auth. They are in the same function or step, with no mutation between them. Error handling and log output stay the same. The downstream implement stage may apply these without further review.
- **`NEEDS_VERIFICATION`:** the fix is probably correct, but at least one precondition could not be proven from the code alone. Do the listed verification step before implementing.
- **`RISKY_SKIP`:** the call hits a hard trigger (retry, timeout or stall-recovery path; an auth or trust-boundary check; pagination; log keys that parsers or tests grep for; or the unblock/stall-recovery judge). It is reported for visibility only and needs a manual design review before anyone touches it.

### Consolidation Candidates (MERGE-###)
No net-new findings. The existing candidates (API-002, API-003, API-004, API-006, API-007) are cross-referenced below, with the new detail the implement stage needs.

### Redundant Re-Fetch (REUSE-###)

**REUSE-001: `SAFE_TO_MERGE`. The force-tick re-reads `issues/N` for a body it already has from `pulls/N`.**
- **Files:**
  - `scripts/orchestrate_force_tick.sh:57-67` (`_force_tick_fetch_pull_request_json`)
  - `scripts/orchestrate_force_tick.sh:103-115` (`_force_tick_fetch_issue_body`)
  - call sites at `scripts/orchestrate_force_tick.sh:274-296`
- **Call count:** 2 today → 1 proposed. This is the path where `pulls/N` succeeds but neither ref nor body names a tracking issue. It is the common case for the review_autofix callers, which pass `--issue "${PR_NUMBER}"` (`review_autofix.yml:1193-1198`, `4562-4567`, `5043-5048`) on PRs not on an `orchestrator/project-*` branch.
- **Endpoints:** `GET /repos/{o}/{r}/pulls/{n}` and `GET /repos/{o}/{r}/issues/{n}` (`.body`).
- **Evidence:**
  - A successful `pulls/N` read proves N is a pull request; for a plain issue it 404s and `pr_lookup_failed=true`.
  - The issue resource of a PR has the same `.body`.
  - The PR extractor already scans that body:
    ```
    85	body_re = re.compile(r"(?:\*\*Tracking issue:\*\*|Tracking issue:)\s*#(\d+)")
    96	body = payload.get("body") or ""
    ```
  - The issue-path extractor uses the same pattern (line 51). Its only difference is `re.MULTILINE`, which changes nothing because the pattern has no `^`/`$` anchors.
  - Yet lines 286-291 still fetch `issues/N` whenever `TRACKING_ISSUE` is empty:
    ```
    286	if [ -z "${TRACKING_ISSUE}" ] && [ -n "${ISSUE_NUMBER}" ]; then
    288		if ! issue_body="$(_force_tick_fetch_issue_body "${REPOSITORY}" "${ISSUE_NUMBER}")"; then
    ```
- **Proposed fix:**
  - Append the guard after the two existing conditions on line 286: `if [ -z "${TRACKING_ISSUE}" ] && [ -n "${ISSUE_NUMBER}" ] && { [ "${pr_lookup_failed}" = "true" ] || [ -z "${pr_json:-}" ]; }; then`. Then `issues/N` is read only when the PR read failed or returned nothing.
  - Use `${pr_json:-}`. The script runs under `set -euo pipefail` (line 3), and `pr_json` is assigned only inside the first block (line 275), so a caller that passes `--tracking-issue` would otherwise abort on an unbound variable.
  - Leave the helpers, the extractors and the messages at lines 298-304 unchanged.
  - Add a one-line §15 comment: the PR body was already scanned with the same regex.
- **Safety rationale:**
  - Same number, same auth (`GH_TOKEN="${GH_PAT:-${GH_TOKEN:-}}"` on both), same top-level script flow, no mutation between the calls, no pagination, no retry loop.
  - The warning at line 300 needs both `pr_lookup_failed` and `issue_lookup_failed` to be true, and it is unreachable whenever the PR read succeeded, so log output is unchanged.
- **Downstream signal:** In `scripts/orchestrate_force_tick.sh`, skip the `_force_tick_fetch_issue_body` block (lines 286-296) when `pr_lookup_failed=false` and `pr_json` is non-empty.

**REUSE-002: `NEEDS_VERIFICATION`. The implement force-tick re-fetches an issue whose snapshot is already on disk.**
- **Files:**
  - `.github/workflows/implement.yml:5786-5800` (step "Force orchestrate poll after implementation PR")
  - `ISSUE_META_FILE` exported job-wide at `.github/workflows/implement.yml:528`
  - `scripts/orchestrate_force_tick.sh:274-296`
- **Call count:** 2 today → 0 proposed when the snapshot has a tracking line. Today the step passes only `--issue "${ISSUE_NUMBER}"`, a plain issue, so the script spends one `pulls/N` read that always 404s (line 66) and then one `issues/N` read (line 114).
- **Endpoints:** `GET /repos/{o}/{r}/pulls/{n}` (wasted 404) and `GET /repos/{o}/{r}/issues/{n}`.
- **Evidence:**
  - The job already reuses the same snapshot a few lines earlier ("Reuses the job's issue snapshot (no new read)", `implement.yml:5767-5772`).
  - It parses the tracking line from that snapshot's `.body` at `implement.yml:4820-4854`.
  - The force-tick step ignores both.
- **Proposed fix:**
  - In the step, extract the body with `jq -r '.body // ""' "${ISSUE_META_FILE}"`.
  - Apply the force-tick's own pattern (`orchestrate_force_tick.sh:51`, not the stricter label-gated one at `implement.yml:4827-4846`), so behaviour matches what the script would resolve.
  - Pass `--tracking-issue <N>` when it matches. When the file is missing or unparseable, or nothing matches, omit the flag so the script falls back to today's lookups.
  - The step is not in `test-and-mark-stable.yml`, so the §24 size limit is unaffected, but check `wc -c` on `implement.yml` (EXPR-004).
- **Safety rationale:**
  - The fetch and the use sit in different steps of one job. Label edits and PR creation happen in between (not body edits, but not provably none).
  - The staged script copy (`IMPLEMENT_STAGED_SUPPORT_RUN_DIR`) could in principle lag, so the "same function, no intervening mutation" precondition is not proven.
- **Downstream signal:** Before implementing:
  1. Confirm that every writer of `${RUNTIME_DIR}/issue_meta.json` before line 5786 stores the full issue object with `.body` (the refresh near `implement.yml:2789-2795` cited by DEAD-001).
  2. Confirm that every staged copy of `orchestrate_force_tick.sh` accepts `--tracking-issue` (it is already used by `validate.yml:2147`).
  3. Confirm that no step between 2795 and 5786 edits the issue body.

**REUSE-003: `NEEDS_VERIFICATION`. The workflow re-reads the timed-out child's jobs, which the watcher already logged (alternative fix for API-001).**
- **Files:**
  - `.github/workflows/test-and-mark-stable.yml:3296`, plus the twin blocks cited by API-001/DUP-001
  - `scripts/dispatch_and_watch_workflow_run.sh:1343-1386`
- **Call count:** 1 jobs read per timed-out dispatch in the workflow, on top of the watcher's own → 0 (read from the log).
- **Endpoint:** `GET /repos/{o}/{r}/actions/runs/{id}/jobs?per_page=100`. Both sides use the same endpoint and page size: compare `dispatch_watch_read_watched_jobs` at script lines 172/175 with workflow line 3296.
- **Evidence:**
  - The watcher computes the same two numbers. Its `queued_no_runner` test (script line 1347) matches the workflow's jq filter (line 3296).
  - It prints them on the line that the step has already captured through `tee "${DW_TIMEOUT_LOG}"` (line 3285):
    ```
    1386	echo "DISPATCH_WATCH_RESULT outcome=${WATCH_RESULT} run=${NEW_ID} reason=${WATCH_RESULT_REASON} jobs=${WATCH_JOBS_COUNT} queued_without_runner=${WATCH_JOBS_QUEUED_NO_RUNNER}"
    ```
  - The step already greps that line at line 3322.
- **Proposed fix:**
  - Set `DW_TIMEOUT_JOBS` from `sed -n 's/^DISPATCH_WATCH_RESULT .* jobs=\([0-9][0-9]*\) queued_without_runner=\([0-9][0-9]*\)$/\1 \2/p' "${DW_TIMEOUT_LOG}" | tail -n 1`.
  - Fall back to the current `timeout 20 gh api …/jobs` read only when there is no match. The watcher prints `-` when `DISPATCH_WATCH_FINAL_READ_ENABLED=false` or the read fails, and older watcher copies may not print the line.
  - Keep the `::warning::Timed-out child run #… jobs=… queued_without_runner=…` text byte-identical.
  - Unlike API-001, this keeps the warning line, which `tests/test_test_and_mark_stable_dispatch_watch_timeout_cancel.py:198` and `:403` assert on.
- **Safety rationale:**
  - This is a timeout/orphan-cleanup path (#9532).
  - The watcher's read may use the job token first (script lines 163-172, #10541) while the workflow read uses the step's token.
  - It is not yet proven that `DISPATCH_WATCH_RESULT` is always printed before the `::error::… timed out` exit on every timeout branch.
- **Downstream signal:** Verify that every watcher exit path that emits `::error::… run #N timed out` first prints `DISPATCH_WATCH_RESULT` (trace from script line 1386 to the `exit 1` pinned by the test at line 428). Then add a stub case to the test file where the result line carries `jobs=-`, and confirm that the fallback API read still fires.

### Dead Calls (DEAD-API-###)
No net-new findings. The one near-dead call already reported, the unreachable REST fallback at `implement.yml:2841`, is covered by the Deep Audit's DEAD-001 (Section 5), so it is not restated here.

### Cross-References to Deep Audit Section
- API-001: RISKY_SKIP — this is the cancel-removal half.
  - It deletes a write on the timeout/orphan-recovery path (#9532, run 43590943288).
  - `tests/test_test_and_mark_stable_dispatch_watch_timeout_cancel.py:397-407` deliberately pins two cancels.
  - The compatibility guard at `test-and-mark-stable.yml:3266-3270` shows older watcher copies are still supported.
  - The jobs-read half is handled by REUSE-003.
- API-002: RISKY_SKIP — it sits in the unblock/stall-recovery judge, and batching changes behaviour in three ways:
  - It drops the per-label log key `label=${label} outcome=failed` (`unblock_judge.sh:2707`).
  - It turns partial success into all-or-nothing: one bad label makes the whole batched POST fail with 422.
  - It moves `unblock_project_terminal_recheck` (lines 2703-2704) relative to the earlier label writes.
- API-003: RISKY_SKIP — it is in the unblock judge's heal path (`unblock_heal_already_fixed`). A merged-state filter in GraphQL (`states:MERGED,last:10`) may not match the REST `state=closed&head=` semantics, so the two must be compared field by field before any change.
- API-004: RISKY_SKIP — this is the cancel-claim path.
  - The 404 skip depends on `grep -q 'HTTP 404'` on `gh_retry` stderr (`unblock_judge.sh:3774-3777`, the #12591 comment). A GraphQL alias returns a `NOT_FOUND` error with a null node instead, and `read_failed` → `return 2` (lines 3778-3779) would need a new mapping.
  - Any change also needs a REST-shape adapter for `unblock_actions.py cancel-fixups`.
- API-005: RISKY_SKIP — it is in the unblock judge, but it is the lowest-risk item there.
  - The memoised helper must cache only values that pass `^[A-Za-z0-9._/-]{1,100}$`, never an empty result.
  - That keeps each caller's own fail-closed branch intact: `echo unknown` at line 671, the `default_branch_unknown` log at line 1447, and the check at line 3695.
- API-006: NEEDS_VERIFICATION — a GraphQL `issueOrPullRequest` adapter is still the right fix for PR-number callers.
  - With REUSE-001 and REUSE-002 applied, PR callers need at most 1 call and the implement caller usually needs 0, so the GraphQL change can drop in priority.
  - Verify that the PR extractor at lines 69-101 reads head/base refs before the body when mapping `headRefName`/`baseRefName`.
- API-007: NEEDS_VERIFICATION — the GraphQL `author.login` for a Bot is `github-actions`, without the `[bot]` suffix that REST `user.login` carries (claimed from general GitHub API knowledge, not checked in this pass).
  - The adapter must request `author{__typename login}` and append `[bot]` for `Bot`. Otherwise `tg_trusted` (the trust check behind `_tg_tracking_author_login`, lines 595-628) rejects every github-actions marker, and a new tracking comment is posted on every message, which is the #3928 failure mode (lines 714-716).
  - `comments(last:100)` returns the newest 100, a superset of the REST last page, so marker lookup is unaffected.
  - Keep the `--max-time 30` from BUG-006 on the fallback.
- API-008: RISKY_SKIP — the call uses `--paginate` (`workflow_failure_heal_intake.sh:1126`) inside the claim-binding trust check (`_report_auth_reject "label_unverifiable"`, line 1132).
  - The proposed `timelineItems(last:100)` would silently miss `labeled` events older than the last 100 and could reject valid reports.

### Summary Counts

| Tag | Count | IDs |
|---|---|---|
| SAFE_TO_MERGE | 1 | REUSE-001 |
| NEEDS_VERIFICATION | 4 | REUSE-002, REUSE-003, API-006 (cross-ref), API-007 (cross-ref) |
| RISKY_SKIP | 6 | API-001 (cross-ref, cancel half), API-002, API-003, API-004, API-005, API-008 (all cross-refs) |

### Implement-Stage Handoff
- REUSE-001: in `scripts/orchestrate_force_tick.sh`, skip the `issues/N` body read (lines 286-296) when the `pulls/N` read at lines 275-279 succeeded. This removes one REST call per review_autofix force-tick on PRs that have no tracking marker.