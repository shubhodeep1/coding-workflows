<!-- workflow-log-analysis: window_start=2026-12-16T05:40:10Z window_end=2026-12-16T11:41:11Z run=49783277435 -->
## Executive Summary

The window covers about 6 hours on 2026-12-16 (05:44–11:41 UTC) across 8 repositories. There were 1,299 runs: 641 succeeded, 20 failed (1.5%), 27 were cancelled and 611 skipped or other. Coverage reports no `repositories_failed` and no `repositories_truncated`. **Data gap:** the full run-logs directory (`/home/runner/work/_temp/workflow-log-output`) was not mounted in this sandbox, so every claim below rests on `analysis_context.json` (run rows, `log_summary`, cost telemetry) and on the current code.

- **Slow successful runs can't be broken down, because the collector only fetches jobs for failed and cancelled runs.** `scripts/collect_workflow_logs.py:3227` gates `list_jobs_for_run` on `conclusion in {"failure","cancelled"}`. So the slowest family, coding-workflows `Internal: AI Review & Autofix` (49737804497 5,549 s, 49744016712 5,445 s, 49766759765 5,212 s, review_autofix p95 4,342 s), has no runner-wait, slot or step timing. Fix: also fetch jobs for the bounded `slow` set. Impact: unblocks every speed finding for review_autofix, about +20 jobs calls per collection. Confidence: high.
- **The merge-lease tick re-reads a listing it already has, once per base.** `_merge_lease_read` (`scripts/pr_checks_lib.sh:5430`) calls `git/matching-refs` for each base, even though the tick already holds the full prefix listing (`scripts/review_merge_train.sh:2543-2549`). In tele-funtoken, 49785268694 spent `elapsed_ms=14257` walking 10+ `orchestrator/project-*` bases, all `outcome=no_waiter reason=lease_free`. Impact: one fewer REST call per base per tick (≥10 per tick in tele-funtoken) and about 5–10 s less merge-train time. Confidence: medium.
- **5 of the 6 CI failures are the same step.** `CI quick` → `quick / static-checks` → `Drift check (generated docs)` failed in coding-workflows runs 49741740353, 49753447252, 49768932463, 49777922438 and 49784920530. No agent push path runs `make generate` (repo-wide search: only `ci.yml:307` runs `make generate-check`). Impact: removes about 5 CI-quick reruns plus their autofix rounds per window. Confidence: medium. Which file drifted could not be confirmed without the logs.
- **The final-CI merge wait checks pending runs before a known failure.** At `scripts/pr_checks_lib.sh:2537-2541`, pending CI runs produce `timeout` before the named required check's `failure` is read (line 2554). PR #11004 (run 49785800408) logged `pending=10, ci_check=lint ci_state=failure` → `FINAL_CI_MERGE_RESUME outcome=waiting`, and the sweep then skipped it with `VERDICT_WAIT_SKIP reason=final_ci_merge_pending`. Impact: lower stall time for red PRs once a guarded fail-fast exists. Confidence: medium.
- **Claude spend is concentrated but not attributable to a role.** review_autofix is $16.68 of $18.35 (91%). A single run, 49768932496, cost $11.78 over 8 calls and 110 turns. `scripts/cost_audit.py` has no role dimension, although `CLAUDE_POOL run role=…` lines already exist. Impact: makes model and turn tuning possible for about 90% of spend. Confidence: high on the gap, low on the size of the saving.
- **Skipped runs waste `recent/` log-export slots.** 14 of the `recent` rows are tele-funtoken `skipped` runs with `log_download_status=empty_archive`, because `_eligible_runs_for_log_selection` does not exclude `skipped`. Impact: those log-archive calls go away and the slots go to real runs. Confidence: high.

## Speed Optimizations

**S1. Fetch the jobs payload for the slow-run set as well as failed and cancelled runs (critical-path enabler)**
- **Evidence:** review_autofix has p50 569 s and p95 4,342 s, and wall-clock p50/p99 of 4,423,000 / 5,542,760 ms (7 samples). The slow set is dominated by coding-workflows `Internal: AI Review & Autofix`: 49737804497 5,549 s, 49744016712 5,445 s, 49766759765 5,212 s, 49768932496 4,423 s and 49740831341 4,419 s, all `jobs_fetch_status=not_required`. `runner_wait_by_family.review_autofix` has only 1 run, with a 0 s wait. In 49768932496 the Claude time was 1,046,618 ms of a 4,423 s run (about 24%). The other roughly 76% (queue, CI waits, check-run polling or editor) can't be identified.
- **Root cause:** `scripts/collect_workflow_logs.py:3227` gates the jobs fetch on failure or cancelled. The `_runner_slot_seconds_from_jobs` docstring (line 1121-1123) says the data "covers those runs only".
- **Exact change:** after `select_runs_for_log_export_categories` runs, also call `list_jobs_for_run` for runs in `categories["slow"]` whose conclusion is `success`. Cap this with a new `--slow-success-jobs-max` (default 20). Reuse the existing jobs-fetch error handling, which fails open with `jobs_fetch_status="failure"`. Additionally, emit `slowest_step_name` / `slowest_step_seconds` from the same payload. That needs no extra call, and the step timestamps are already read at lines 1420/1453.
- **Estimated savings:** none directly. This is the prerequisite for the first data-backed cut to review_autofix's p95 of 4,342 s. Cost is at most 20 extra REST calls per collection.
- **Risk:** low. The change is additive, applies only to the collector, and fails open.

Finding check: new — the 11-28-2 F1 (runner_wait) and 12-11 S1 (slot-seconds) verdicts (report lines 2314, 2389) are applied but limited to failed and cancelled runs. Line 2389 reopened the earlier rejection of job-timestamp fields (line 1241) because the report now uses the data. Extending the fetch scope has no prior verdict.

**S2. Seed `_merge_lease_read` from the tick's refs listing (micro, but it runs every scheduled tick in 8 repos)**
- **Evidence:** in tele-funtoken run 49785268694, `MERGE_TRAIN_RELEASE_SUMMARY … elapsed_ms=14257`. The log summary describes "~1.1s per base walking roughly 10+ bases (11:25:40–11:25:50) and released nothing". In coding-workflows, 49785800408 has `elapsed_ms=51961`.
- **Root cause:** the tick already holds the full `git/matching-refs/<prefix>` array (`review_merge_train.sh:2543-2549`, seeded by the #11106 idle probe). It then calls `_merge_lease_read`, which issues a fresh `git/matching-refs/<lease_ref>` (`pr_checks_lib.sh:5430`) plus a `git/commits/<sha>` read for every base.
- **Exact change (sketch):**
  ```bash
  # pr_checks_lib.sh: optional 2nd arg = refs JSON array already read by the caller
  if [ -n "${2:-}" ] && jq -e 'type == "array"' >/dev/null 2>&1 <<< "$2"; then
  	lease_refs_json="$2"
  else
  	lease_refs_json="$(gh_retry _safe_gh_jq "repos/${lease_repo}/git/matching-refs/${lease_ref}" 2>/dev/null)" || return 1
  fi
  ```
  The tick then calls `_merge_lease_read "${tick_base}" "${tick_refs_json}"`. All other callers stay unchanged.
- **Estimated savings:** one REST read and about 0.5 s per base per tick that runs. In tele-funtoken that is ≥10 calls and about 5 s per tick.
- **Risk:** low. The listing is at most one tick old, which is exactly the window the tick already acts on. Write paths still use compare-and-swap on `MERGE_LEASE_SHA` (`PATCH … force=false`, line 5794), so a stale seed loses the race safely.

Finding check: new — the #11106 idle probe and rotation (report line 2412) are applied, but the per-base re-read inside a tick that does run has no prior verdict.

## Cost Optimizations

**C1. Attribute Claude cost and turns to the `CLAUDE_POOL run role=` that produced them**
- **Evidence:** Claude total is $18.351698 over 20 calls and 177 turns. review_autofix accounts for $16.683159, 12 calls and 151 turns. coding-workflows 49768932496 alone cost $11.779168, with 8 calls, 110 turns, 1,090,206 cache-write tokens and a 0.904 hit rate. tele-funtoken 49733951723 cost $4.903991 over 41 turns. The logs already carry role lines, for example `CLAUDE_POOL run role=UNBLOCK_JUDGE account=TEAM6 outcome=success` in 49785070573.
- **Root cause:** `scripts/cost_audit.py` parses Claude `"type":"result"` events (line 121/953) but has no role dimension (no matches for `role` or `CLAUDE_POOL`). The report therefore can't say whether reviewers, the editor or resume rounds (`REVIEW_MAX_RESUME_ROUNDS: 3`) drive the 110 turns.
- **Exact change:** in the per-log parse, remember the most recent `CLAUDE_POOL run role=<R>` token and add each following result event's cost, turns and cache tokens to `claude_cost_by_role[R]`. Aggregate it like `claude_models`. This is parsing only, with no new emission. Unattributed events go under `unknown`.
- **Estimated savings:** none directly. It targets about 90% of Claude spend for the next tuning round.
- **Quality risk:** none, since it changes reporting only.

Finding check: new — the processing report has no entry for per-role cost attribution. C1/P1 of 12-11 (turns and cache rate, line 2391-2392) are applied and are prerequisites.

**Semble / Serena assessment (no separate change).** Semble ran 8 queries for 182,695 logged bytes (about 22.8 KB per query), with 45 sources, `static_dup_bytes=0` and `echo_lines_dropped=0`. That means it adds targeted context with no duplication. The review runs (2 queries, 72,997 bytes) sit next to a 0.90 Claude cache hit rate, so the Semble context is not fragmenting the cache. Bootstraps took 372,543 ms over 5 runs (about 74.5 s each), with 0 unused and 0 failed. tele-funtoken `orchestrate_poll` pays 91–98 s of bootstrap per run (49731222553, 49729135628, 49744480841) for 2 queries. The fix for that, an index cache, was rejected earlier as unsafe deserialization. Serena is disabled (`SERENA_ENABLED: false` in 49787446982), and every Serena counter is 0.

## Reliability Improvements

**R1. Regenerate the docs before the autofix push when a commit adds or removes files**
- **Evidence:** 5 of the 6 `ci` failures are `CI quick` → `quick / static-checks` → `Drift check (generated docs)`: 49741740353 (294 s), 49753447252 (362 s), 49768932463 (196 s), 49777922438 (206 s) and 49784920530 (371 s). That puts ci at a 11.8% failure rate (6/51).
- **Root cause category:** a deterministic generated-artefact drift in agent-authored PRs (this is an inference). `make generate-check` (`ci.yml:304-307`) runs `update_repo_tree.py --check`, whose output goes into the `## Repo-tree (auto-generated)` block of `agents.md`, and `generate_codex_model_reference.py --check`. No script or workflow in the agent push paths runs `make generate`. CLAUDE.md §25.B says `make generate` is the one sanctioned direct editor of the TREE block. The diagnostic output is already sufficient: both checkers print a unified diff and `::error::FAIL: <file> is out of date; run make generate` (`update_repo_tree.py:288-299`, `generate_codex_model_reference.py:228-230`). The next run with mounted logs should confirm which file drifted.
- **Exact fix:** in `scripts/review_autofix_step_push_pending_commits.sh`, before the pre-push stale-base gate, behind a new `AUTOFIX_GENERATE_DOCS_ENABLED` (default `true`):
  1. Run `make generate-check`.
  2. Only on a non-zero exit, run `make generate`, `git add` only the files it changed, and commit `[ai-generate] make generate`.
  3. Log `AUTOFIX_GENERATE_DOCS pr=<n> outcome=clean|regenerated|failed`.
  
  Apply the same pattern to the implement push path. Its exact location was not verified in this rollout.
- **Expected impact:** removes about 5 CI-quick failures per 6-hour window, plus the autofix or check-triage rounds each one triggers.
- **Rollback / fail-open:** any `make generate` error logs `outcome=failed` and the push continues unchanged, which is today's behaviour. Setting the variable to `false` turns it off. `check_agents_md_direct_edits.py` already exempts lines inside the generated spans (lines 106-113).

Finding check: new — the processing report has no entry for repo-tree or drift-check regeneration.

**R2. Record which attempt the failed required check belongs to when the pending-runs timeout wins, then fail fast on a current-attempt failure**
- **Evidence:** in coding-workflows 49785800408 (`Internal: Cancel on PR Close`, schedule), the log shows `AUTOFIX_AUTO_MERGE_CHECKS … waited_s=0` for PR 11004 with `pending=10, ci_check=lint ci_state=failure`, followed by `FINAL_CI_MERGE_RESUME outcome=waiting`. In sweep 49786372596, PRs 11205, 11142 and 11004 get `VERDICT_WAIT_SKIP source=sweep reason=final_ci_merge_pending`. So a PR whose required check already failed sits in a merge-pending wait that the repair sweep skips.
- **Root cause category:** ordering in the state machine. `pr_checks_lib.sh:2537-2541` returns `timeout reason=ci_run_pending`, and marks merge-pending when `max_minutes>0`, before reaching the named-check `failure)` branch at line 2554.
- **Exact fix (in two steps, the first diagnostic):**
  1. Add `ci_check_run_id=` and `ci_check_attempt=` for the named check, plus the newest pending run's id, to the line-2539 `AUTOFIX_AUTO_MERGE_CHECKS` line. These come from data `_pr_head_ci_runs_pending` already holds, so no API call is added. This tells apart a stale failure that a pending rerun will replace from a failure in the newest attempt.
  2. Once that is confirmed, when the failed check's run is the newest run for the head, return `outcome=failed` (the existing line-2556 path) instead of `timeout`.
- **Expected impact:** red PRs go back to repair instead of waiting through `merge_lease_wait` and `final_ci_merge_pending` cycles (17 of 30 sweep candidates were lease-wait skips in 49786372596).
- **Fail-open:** step 1 is log-only. Step 2 falls back to today's `timeout` whenever the run identity is missing.

Finding check: new — the processing report's lease entries (AUD-001 rotation and green un-park, lines 2412-2413) cover lease starvation, not this check-ordering path.

`BREAK_GLASS` and `CONTEXT_BUDGET_WARN`: 0 and 0 across all 125 wall-clock samples, so there is no rubric or prompt-size pressure. The 16 `SEMBLE_FALLBACK` events are all contract-test events (CI runs 49732236383, 49729411928, 49729086229 and 49732909005, 4 each), with 0 runtime fallbacks. That is healthy fail-open behaviour, not a broken rollout. There are no Serena probes.

## AI Memory Health

`AI_MEMORY_TELEMETRY` summaries exist for 6 slow-set runs plus one `log_summary`:
- **Retrieve:** 3 calls with 2 hits (67%). 49744016712 returned 1,377 tokens and 49768932496 returned 1,398 tokens. tele-funtoken AI Review 49733951723 returned **0 records** (195 tokens). `keyword_method` was `llm` in 3 of 3 calls, `plain` and `none` in 0.
- **Health flags:** `fail_open` 0, `disabled` 0, `unavailable` 0. `push_retries_max` is 1 (49744016712). Implement 49785273242 logged `record-run-event` with `push_attempts: 1` and `push_retry_reasons: []`.
- **Polling runs:** 49731222553, 49729135628 and 49744480841 logged 2 ops each and no retrieve.

**M1. Carry `token_budget` into the run-row memory summary**
- **Evidence:** `scripts/ai_memory.py:339` emits `token_budget` on retrieve. The collector sums only `estimated_tokens` (`collect_workflow_logs.py:2571`), so this report can't compare average tokens with the budget, which the section requires.
- **Exact change:** add `retrieve_budget_sum` next to `retrieve_tokens_sum` in the summary builder, and add it to `AI_MEMORY_SUMMARY_INT_KEYS` so `_cached_ai_memory` validates it. This is parsing only.
- **Impact:** a budget-utilisation figure in the next report, and the ability to tell an empty corpus from an over-tight budget for zero-hit retrieves like 49733951723.

Finding check: new — M1 of 11-28-2 (line 2310) added the summary but not the budget field.

## GH API Call Audit

| Workflow / step | Observed | Assessment |
|---|---|---|
| tele-funtoken `AI Cancel on PR Close` → merge-train release (49785268694) | 10+ bases, each needing a `matching-refs` read plus a `git/commits` read, `elapsed_ms=14257`, `file_list_fetches=0` | Per-item read inside a loop that already has a prefetched listing (G1) |
| coding-workflows `Internal: Cancel on PR Close` (49785800408) | `file_list_fetches=6 file_list_cache_hits=0 elapsed_ms=51961` | Reasonable for 4–5 PRs being merge-checked |
| coding-workflows review sweep (49786372596) | `GH_PAT_BUDGET … remaining=4029 used_in_job=16 calls_in_job=39 paginated_in_job=13`, top step `__run_3:19` | Healthy |
| Other repos' cancel runs (49785781828, 49785742792, 49785620339, 49785512871, 49785283695) | `file_list_fetches=0 active_listing_calls=0`, `elapsed_ms` 689–2,408 | Healthy |
| Collector (`workflow_log_analysis`) | 14 empty-archive downloads for skipped runs; 3 HTTP 404 `missing_log_archive` (tele-funtoken 49784226899, 49773421610, 49762603691) | Wasted downloads (G2); the 404s are expired archives |

No 429s or secondary rate limits appear in any summary.

**G1. Reuse the tick's lease-refs listing in `_merge_lease_read`.** This is the same change as S2. Expected reduction: ≥10 REST calls per running tick in tele-funtoken, about 1 per base elsewhere. It follows §14's "cycle-local caches are first-class" rule.

Finding check: new — same evidence and absence of a prior verdict as S2.

**G2. Exclude `conclusion == "skipped"` from the log-export selection**
- **Evidence:** 14 `recent` rows are tele-funtoken skipped runs, 1–10 s long, with `diagnostic_failure_reason: logs: empty_log_archive`. Examples: 49788332855, 49788332898, 49788332722, 49788269223, 49788259276, 49788248486, 49788220400, 49788210736, 49788197968, 49788162210, 49787839081, 49787550847, 49787550953 and 49787550757.
- **Root cause:** `_eligible_runs_for_log_selection` (`collect_workflow_logs.py:1801-1814`) filters only on trust. `recent_runs = _sort_runs_by_created_desc(eligible)` (line 1978) therefore includes skipped runs.
- **Exact change:** add `and (run.get("conclusion") or "").lower() != "skipped"` to the eligibility filter.
- **Impact:** about 14 fewer log-archive API calls per collection in this window, and those `recent/` slots go to runs that executed.

Finding check: reopened — the prior entry at report line 1742 rejected "skipped-run notes" as measurement-only. This change removes API calls and recovers deep-dive coverage, which answers that reason.

## Prompt Cache & Memory System

- **Claude:** `claude_cache_hit_rate` is 0.900841 overall: read 15,716,167 and write 1,729,688 tokens. By family: review_autofix 0.90654, implement 0.832575, unblock_judge 0.80235, clarify 0.681317.
- **OpenRouter:** `cache_hit_rate_usage_available` is 0.826265 with coverage 0.875: 7 calls had usage, and 1 (coding-workflows) did not. The top-level `cache_hit_rate` is null even though tele-funtoken reports 0.839914 at coverage 1.0. That is probably because the coding-workflows coverage is below 1 (inference).
- **Cache pressure:** no `CONTEXT_BUDGET_WARN`, so prompt growth is not eroding the cache.
- **Weak spot:** clarify's 0.68 comes from short sessions: 2 calls and 8 turns that wrote 55,648 tokens to cache and read 118,988 (49785940808). That is a cache-write overhead on single-use prompts, not fragmentation.
- **Recommendation:** no separate cache change this window. C1's per-role attribution is the prerequisite for finding which role's cache writes (1.09 M tokens in 49768932496) are avoidable. Memory retrieval is covered by M1.

## Orchestrator Health

- **Merge flow:** in sweep 49786372596, `AUTOFIX_SWEEP_END dispatched=1 … candidates=30 skipped_merge_lease_wait=17 skipped_verdict_wait=4 skipped_round_cap=1 skipped_approved_final_ci_failed=1`. In 49785800408, PR 11189 got `MERGE_LEASE … outcome=wait reason=holder_shares_paths holder=11205 blocker=11236 holders=2` with `soft_overlap=README.md`. PR 11139 has `REVIEW_SWEEP_ROUND_CAP outcome=already_escalated rounds=10`.
- **Judge:** 49785070573 returned `verdict=reissue round=1 outcome=acted` for #6747. tele-funtoken auto-heal reconcile closed #6752 as a duplicate (`page_perf_duplicate holder=6319`).
- **Main pain point:** red-but-waiting PRs. See R2, which is the smallest safe mitigation.
- **Indicators to track per window:**
  - `skipped_merge_lease_wait / candidates` (57% this window)
  - the count of `MERGE_LEASE_QUEUE_STARVED` lines (the line from the 12-12 rotation work)
  - `AUTOFIX_AUTO_MERGE_CHECKS outcome=timeout` lines with `ci_state=failure`
  - `REVIEW_SWEEP_ROUND_CAP outcome=already_escalated`

Finding check (R2 restated): new — see R2.

## Pipeline Flow Bottlenecks

| Stage | Queueing | Compute | Retry / merge overhead |
|---|---|---|---|
| clarify → plan → implement | Queueing is most of the time: clarify 49785752454 waited 6 m 55 s of 449 s; implement 49785273242 waited 174 s of 1,027 s | implement step about 14 min | none seen |
| review / autofix | Unknown for successful runs (S1) | Claude about 1,047 s of 4,423 s in 49768932496 | lease and final-CI waits (R2) |
| CI | `ci` runner-wait p50 162 s, **p95 12,038 s**; 49732236383 ran 14,549 s with job timeouts ≤ 30 min | about 70 min of slot time per run (42,254 s over 10 runs) | 5 drift-check failures (R1) |
| scheduled housekeeping | cancel-on-close runs are 72–95% queue (49785829262, 49785800408 4 m 33 s, 49785283695) | seconds | none |

Ordered by end-to-end impact:
1. **R1**, which removes a deterministic CI-quick failure loop.
2. **R2**, which shortens red-PR stalls.
3. **S1**, which makes the review_autofix critical path measurable.
4. **S2/G1**, a micro-optimization to the merge train.

Runner-pool saturation is visible here, for example the runner-scaler probe 49785951858 queued 3 m 11 s for 6 s of work. It is not re-recommended, because the same observation was decided at report line 2423.

## Per-Repo Breakdown

### shubhodeep1/coding-workflows
- **Runs:** 699 runs, 17 failures (2.4%), 22 cancelled, p50/p95 9 s / 2,938 s.
- **Bottlenecks:** CI queueing (wait p95 12,038 s) and review_autofix runs of 2,200–5,549 s.
- **Failures:** Drift check (5), Copilot reviewer (11, not in this repo's control), static-checks checkout (49762667918; no logs available).
- **Cost:** $11.78 Claude in review 49768932496.

Prioritized actions:
1. R1, regenerate docs before the autofix push. Finding check: new — no prior verdict; `make generate` is absent from agent paths.
2. R2, check-attempt identity and then a guarded fail-fast. Finding check: new — no prior verdict for `pr_checks_lib.sh:2537-2541`.
3. C1, Claude cost by role. Finding check: new — no prior verdict for role attribution.

### shubhodeep1/tele-funtoken-msg-scoring
- **Runs:** 277 runs, 0 failures, 5 cancelled, 174 other (mostly skipped wrapper fan-out).
- **Bottlenecks:** merge-train scan of 14,257 ms; poller Semble bootstrap of 91–98 s per run.
- **Cost:** $6.57 Claude, OpenRouter 6.38 M total tokens, cache hit 0.84.

Prioritized actions:
1. S2/G1, seed `_merge_lease_read`. Finding check: new — no prior verdict on the per-base re-read.
2. G2, exclude skipped runs from log export (14 of its runs affected). Finding check: reopened — line 1742 rejected this as measurement-only; it now removes API calls.
3. M1, carry `token_budget` for the zero-hit retrieve in 49733951723. Finding check: new — no prior verdict on the budget field.

### shubhodeep1/fun-token-multi-chain
- **Runs:** 138 runs, 3 failures, all `Security Dependency Audit` → `Dependency Audit Gate (frontend)` (49737830848, 49731372744, 49755286496).
- No in-repo action. The dependency audit was decided earlier as outside this repository (report lines 2335, 2403), so it is not re-raised.

### shubhodeep1/binance-blessings
- 42 runs, 0 failures, p95 1,016 s. No repo-specific action is warranted this window; the shared S2 applies to its cancel-on-close tick (`elapsed_ms=2408`, 49785781828). Finding check: new — same as S2.

### shubhodeep1/mongo-explorer
- 36 runs, 0 failures. The poller (49787160358) queued about 99 s of 233 s. No repo-specific action; its `SEMBLE_AVAILABLE: false` under lazy mode was decided earlier.

### shubhodeep1/multi-user-ai-agent
- 35 runs, 0 failures, p95 473 s. No action warranted.

### shubhodeep1/fbc_shutdown
- 36 runs, 0 failures. The poller (49786528892) queued 2 m 4 s. No action warranted.

### shubhodeep1/bitsafe.io
- 36 runs, 0 failures. The poller (49786615514) queued 2 m 7 s of 381 s. No action warranted.

## Metrics Appendix

**Runs**

| Repo | Runs | Success | Fail (rate) | Cancelled | Other | p50 / p95 (s) |
|---|---|---|---|---|---|---|
| coding-workflows | 699 | 282 | 17 (2.4%) | 22 | 378 | 9 / 2,937.9 |
| tele-funtoken-msg-scoring | 277 | 98 | 0 | 5 | 174 | 8 / 1,416.4 |
| fun-token-multi-chain | 138 | 79 | 3 (2.2%) | 0 | 56 | 156.5 / 1,114.75 |
| binance-blessings | 42 | 39 | 0 | 0 | 3 | 605.5 / 1,015.7 |
| bitsafe.io | 36 | 36 | 0 | 0 | 0 | 337 / 399.75 |
| fbc_shutdown | 36 | 36 | 0 | 0 | 0 | 245.5 / 443 |
| mongo-explorer | 36 | 36 | 0 | 0 | 0 | 269 / 469.5 |
| multi-user-ai-agent | 35 | 35 | 0 | 0 | 0 | 360 / 472.7 |
| **Total** | 1,299 | 641 | 20 (1.5%) | 27 | 611 | 68 / 1,715 |

Failures by family: copilot_pull_request_reviewer 11/11, ci 6/51, security_dependency_audit 3/3.

**Runner wait and slots** (failed and cancelled runs only)

| Family | Runner wait p50 / p95 (s) | Slot-seconds / runs |
|---|---|---|
| ci | 162 / 12,038 | 42,254 / 10 |
| copilot_pull_request_reviewer | 271 / 1,040 | 366 / 11 |
| security_dependency_audit | 1,079 / 1,602 | 1,274 / 3 |
| orchestrate_poll | 0 / 0 | 8,659 / 12 |

**Tokens and cost**

| Metric | Value |
|---|---|
| Claude calls / turns / duration | 20 / 177 / 1,386,082 ms |
| Claude input / output / cache write / cache read | 242 / 108,977 / 1,729,688 / 15,716,167 |
| `claude_cost_usd` (review_autofix / implement / clarify / unblock_judge) | 18.351698 (16.683 / 0.906 / 0.529 / 0.234) |
| `or_calls` (usage available / unavailable) | 8 (7 / 1) |
| OR prompt / completion / cache read / cache write / total | 726,708 / 44,806 / 6,587,873 / 658,495 / 8,017,882 |
| `codex_calls` / `codex_tokens_used` | 0 / 0 |
| `cache_hit_rate` (top level / tele-funtoken) | null / 0.839914 |
| `cache_hit_rate_usage_available` / coverage | 0.826265 / 0.875 |
| `claude_cache_hit_rate` | 0.900841 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` (125 samples) | 8,000 / 14,060,240 |
| `break_glass_count` / `context_budget_warn_count` | 0 / 0 |

**GH API:** no 429s. Sweep `GH_PAT_BUDGET remaining=4029 used_in_job=16 calls_in_job=39`. Merge-train `elapsed_ms` ranges from 689 to 51,961. The collector logged 3 HTTP 404 log archives and 14 empty archives.

**Semble / Serena**

| Metric | Value |
|---|---|
| `semble_query_calls` / `semble_query_bytes` | 8 / 182,695 (about 22.8 KB per query); tele-funtoken 7 / 145,467, coding-workflows 1 / 37,228 |
| `semble_sources_total` / `static_dup_bytes` / `echo_lines_dropped` | 45 / 0 / 0 |
| `semble_bootstraps` / failed / unused / total ms | 5 / 0 / 0 / 372,543 |
| `semble_fallbacks` (contract-test / runtime) | 16 (16 / 0), all in coding-workflows CI |
| Serena query / fallback / response bytes / tool calls / ms | 0 / 0 / 0 / 0 / 0 |

| MCP target | probe_ok | probe_failed | probe_skipped |
|---|---|---|---|
| Serena (all targets) | 0 | 0 | 0 |

Other MCP servers observed: none.

**AI memory:** 3 retrieves, 2 hits (67%), 2,970 tokens total, `keyword_method` llm 3 / plain 0 / none 0, fail_open 0, disabled 0, push_retries_max 1.

**Findings check**

| Status | Count |
|---|---|
| new | 6 (S1, S2/G1, C1, R1, R2, M1) |
| recurring | 0 |
| reopened | 1 (G2) |
| unverified | 0 |
| dropped: already fixed on this ref | 2 (Semble contract-test fallback classification; unlinked zombie queued runs 34748435167 / 34748435180 / 32215723558, a known GitHub 409 wedge with an opt-in reaper in `review_autofix_sweep.yml:265-274`) |
| dropped: previously decided | 5 (Copilot reviewer failures, lines 550/2339; fun-token dependency audit, 2335/2403; poller `SEMBLE_AVAILABLE=false` under lazy mode, 2213; Semble index cache, 2329; runner saturation, 2423) |

**Data gaps**
- The run-logs directory was not mounted, so no step-level logs were read. That leaves 49762667918's `static-checks / Checkout repository` failure (1,218 s) undiagnosed, and the drift-check target file unconfirmed.
- Jobs data exists only for failed and cancelled runs (S1).
- `analysis/recommendation-processing-report.md` was readable through its 2026-12-13 entries.

<!-- reviewer-findings-table v1 -->
## Reviewer Findings

Counts come from REVIEWER_FINDINGS lines in 2 of 131 review runs in the window; lines are read only from the capped sample of run logs this analysis downloaded, which favours failed and slow runs, so this is a sample, not every review run; 'lone' depends on the consolidator's merge of duplicate findings; runs reporting outcome=unavailable: 0.

Percentages (of lone findings) are shown only for reviewers with at least 20 lone findings in the window; below that, only the counts are shown.

| Reviewer | Runs | Findings raised | Lone | Lone rejected | Lone accepted |
|---|---|---|---|---|---|
| `anthropic/claude-opus-5.5` | 2 | 5 | 0 | 0 | 0 |
| `openai/gpt-6-luna` | 2 | 4 | 0 | 0 | 0 |
| `z-ai/glm-5.3-flash` | 2 | 5 | 0 | 0 | 0 |
