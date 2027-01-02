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
