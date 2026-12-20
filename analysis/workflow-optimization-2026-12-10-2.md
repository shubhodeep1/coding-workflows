<!-- workflow-log-analysis: window_start=2026-12-10T02:13:15Z window_end=2026-12-10T07:29:40Z run=48495658686 -->
## Executive Summary

- **Gate failures at the trusted-support step are still happening (high confidence that they recur, low confidence on the cause).** 3 of the 6 `review_autofix` failures stopped at `review / gate` → `Resolve trusted review support commit`, all in `shubhodeep1/coding-workflows`: runs 48467128390 (PR 11023), 48475075591 (PR 10934) and 48475053392 (PR 10936). Each lasted 1257–1495 s, so a review cycle was lost every time. In the current step, a failed read of the main branch or the stable tag, or a jq parse error, ends the step without an `::error::` line naming the cause. Fixing that makes the remaining cause diagnosable without loosening the fail-closed gate.
- **Reviewer-panel failures cannot be classified from the analysis input (high confidence).** The other 3 failures stopped at `review / codex-agent` → `Run reviewer models`, all in `shubhodeep1/tele-funtoken-msg-scoring`: 48477148549 (5881 s), 48488142426 (1328 s) and 48485010276 (909 s). The two of them with telemetry spent $5.45 of Claude, which is 21% of the $25.68 `review_autofix` Claude spend. `REVIEWER_ATTEMPT_RESULT` carries `failure_class` and `wd_reason`, but the collector never puts it on run rows. Collecting it would classify 50% of the window's review failures.
- **Collected diagnostics are dropped before they reach the analyst (high confidence).** `_normalized_run_view` in `scripts/analyze_workflow_logs.py` (lines 228-264) forwards no `ai_memory` and no `root_failure_class`, so AI Memory Health and the review finalize reasons are blind again this window, even though the collector computes both. Forwarding them is an additive change with low risk.
- **Deep-dive slots are spent on skipped runs (high confidence).** 13 runs in `recent/` (for example 48496389663, 48496099733, 48495669368) are `skipped`, and each returned `logs: empty_log_archive`. The cause is that `select_runs_for_log_export_categories` builds `recent` from every eligible run. Excluding `skipped` runs gives those slots back to runs that have logs.
- **The hosted-runner queue is the main source of latency (high confidence; no new change proposed).** `review_autofix` waits p50 1380 s and p95 1982 s for a runner. Clarify run 48492907607 queued about 20.8 minutes. Pacing and queue-timestamp proposals were rejected before (report lines 2171, 1610, 1856), so this report repeats none of them.
- **Data gaps.** `coverage` lists no failed or truncated repositories. The run-logs folder `/home/runner/work/_temp/workflow-log-output` does not exist in this sandbox, so no step log was read directly. All evidence comes from `analysis_context` and the `log_summary` fields.

## Speed Optimizations

No change that only cuts latency passed the findings check this window. Below are the two items that remove the most wasted critical-path time, ranked by estimated latency recovered. Both are the reliability fixes described in full under Reliability Improvements.

1. **Classify reviewer-panel failures so long-running failed reviews can be bounded (critical path).**
   - **Evidence:** in `tele-funtoken-msg-scoring`, run 48477148549 spent 5881 s (98 min) before failing at `Run reviewer models` and logged no Claude or OpenRouter usage. Runs 48488142426 (1328 s) and 48485010276 (909 s) failed at the same step.
   - **Root cause:** the failure class is emitted (`REVIEWER_ATTEMPT_RESULT ... wd_reason= failure_class=`, `scripts/review_run_reviewers.sh:4406`) but never collected, so the watchdog limits (`max_wall`, `idle_timeout`) cannot be tuned from evidence.
   - **Exact change:** see Reliability item 2.
   - **Estimated time savings:** 15–98 minutes of runner time per failed review once the dominant class is fixed (inference).
   - **Implementation risk:** low.

   Finding check: new — no prior verdict covers collecting `REVIEWER_ATTEMPT_RESULT` (report lines 1561, 1835 and 1951 cover emission only), and `scripts/collect_workflow_logs.py` has no parser for it.

2. **Make trusted-support gate failures name their cause (critical path).**
   - **Evidence:** 3 gate failures at 1257–1495 s each (runs 48467128390, 48475075591, 48475053392). Each one costs a full re-dispatch, and the `review_autofix` p50 runner wait is 1380 s.
   - **Exact change:** see Reliability item 1.
   - **Estimated time savings:** about 21–25 minutes per avoided failure, after the cause is identified and fixed.
   - **Implementation risk:** low.

   Finding check: recurring — the prior verdict was already-implemented (report line 1913, `gh_api_retry`; line 2317, "cause lines"), yet this window shows 3 failures at `Resolve trusted review support commit`, and `review_autofix.yml:539-557` still has exit paths with no `::error::` line.

## Cost Optimizations

1. **Stop paying for failed reviewer panels whose cause is unknown.**
   - **Evidence:** run 48488142426 cost $3.866344 (2 Claude calls, 5,666,558 cache-read tokens, 27,414 output tokens). Run 48485010276 (PR 6272) cost $1.583627. Together that is $5.45, or 21% of the $25.684603 `review_autofix` Claude spend, and both runs ended `failure`.
   - **Root cause:** not classifiable from this input (see Reliability item 2).
   - **Exact change:** Reliability item 2 (collect `REVIEWER_ATTEMPT_RESULT` and forward it to the run view).
   - **Estimated savings:** up to about $5 per 5-hour window if the dominant class turns out to be avoidable (inference).
   - **Quality risk:** none, because the change only collects and forwards data.

   Finding check: new — no prior verdict on collector-side `REVIEWER_ATTEMPT_RESULT` parsing; `scripts/collect_workflow_logs.py` only parses `REVIEWER_FINDINGS_LINE` (line 145).

**Other cost observations (no change proposed):**
- **Claude totals:** 26 calls, $37.53, 41,594,036 cache-read tokens against 3,208,756 cache-write tokens, and 238,160 output tokens.
- **Largest single runs:**
  - Review 48475130855 (PR 6311): $10.57, 4 calls, 16.6 M cache-read tokens, cache hit 0.934.
  - Implement 48477019940 (issue 6296): $7.72, 88,138 output tokens.
  - Review 48462065656 (PR 11018): $7.04. Its 4 calls wrote 792,607 cache tokens, and its opus-5.5, glm and gpt-6-luna reviewers raised 0 findings.

  One run per reviewer model is not enough evidence to argue for a model change.
- **Semble:** 7 queries returned 248,169 bytes in total, about 35.5 KB per query, with 49 sources and `static_dup_bytes_total=0`. The 7 bootstraps took 137,205 ms (about 19.6 s each), with 0 failed and 0 unused. On the logged bytes, Semble is adding moderate, non-duplicated context, not noise.
- **Serena:** 0 queries. `SERENA_ENABLED: false` appears in `log_summary` for run 48493347057.
- **`BREAK_GLASS` and `CONTEXT_BUDGET_WARN`:** 0 each. No prompt-size pressure is visible.

## Reliability Improvements

1. **The trusted review support step should name every cause of failure (expected impact: 3 of 6 `review_autofix` failures become diagnosable).**
   - **Failure evidence:** `shubhodeep1/coding-workflows`, job `review / gate`, step `Resolve trusted review support commit`:

     | Run | PR | Duration |
     |---|---|---|
     | 48467128390 | 11023 | 1495 s |
     | 48475075591 | 10934 | 1392 s |
     | 48475053392 | 10936 | 1257 s |

     PR 11023 and PR 10934 also had successful reviews in the window (48471790147, 48457114426), so the failure is intermittent. The two 04:51 runs were created 10 s apart, so a shared transient cause is likely (inference).
   - **Root-cause category:** a transient external API or parse failure that is not diagnosable today (inference).
   - **Current code:** `.github/workflows/review_autofix.yml:539` and `:543` (stable-tag reads) and `:555` (`branches/main` read) assign `$(gh_api_retry …)` under `set -euo pipefail` with no handler. If the read gives up, or if the bootstrap fell back to plain `gh api` (warning at line 452), the step exits 1 with no `::error::` line. A jq parse error on a non-JSON payload (lines 540, 556) does the same.
   - **Exact fix:** the gate stays fail-closed and no new log prefix is added.

     ```bash
     support_main_json="$(gh_api_retry repos/shubhodeep1/coding-workflows/branches/main)" || {
       echo "::error::Review support main branch read failed (endpoint=branches/main); failing closed."
       exit 1
     }
     support_sha="$(jq -r '.commit.sha // ""' <<< "${support_main_json}" 2>/dev/null)" || support_sha=""
     # same pattern for git/ref/tags/stable and git/tags/<sha> (lines 539, 543)
     ```

   - **Expected reliability impact:** this does not fix the failure by itself. It turns the next occurrence into a named cause, so a targeted fix becomes possible.
   - **Rollback and fail-open:** the fix is message-only and every path still ends in `exit 1`. Rollback is a revert of the step.

   Finding check: recurring — prior verdicts were already-implemented (report line 1913, line 2317), but this window has 3 failures at this step and the three read sites above still exit silently.

2. **Collect `REVIEWER_ATTEMPT_RESULT` into run rows and forward it to the analysis (expected impact: the other 3 of 6 `review_autofix` failures become classifiable).**
   - **Failure evidence:** `tele-funtoken-msg-scoring`, job `review / codex-agent`, step `Run reviewer models`: runs 48477148549, 48488142426 and 48485010276.
   - **Root-cause category:** unknown. The candidates are watchdog `idle_timeout`, `max_wall` or `memory_limit`, or a provider failure class (inference).
   - **Current code:**
     - `scripts/review_run_reviewers.sh:4406` emits `REVIEWER_ATTEMPT_RESULT pass= slot= attempt= model= exit_code= duration_secs= wd_reason= stall_state= failure_class= output_bytes=`.
     - The "All reviewers failed" exit (lines 6771-6778) only greps free text.
     - `scripts/collect_workflow_logs.py` has no parser for this line.
   - **Exact fix:**
     - Add `_apply_reviewer_attempts_from_full_logs(run, full_logs)` next to `_apply_reviewer_findings_from_full_logs` (around line 2664). It should do a bounded, anchored regex `fullmatch` on the line and keep only token-shaped `failure_class` and `wd_reason` values.
     - Store `run["reviewer_attempts"] = {"attempts": n, "failed": n, "failure_class": {cls: n}, "wd_reason": {r: n}}`.
     - In `_normalized_run_view`, copy it when it is a non-empty dict.
     - No new API calls are needed, and the change can fail open to absent.
   - **Rollback and fail-open:** additive fields only; a parse error yields no field.

   Finding check: new — prior verdicts (report lines 1561, 1946, 1951) cover emission only. The collector still lacks a parser, and these 3 failures have no class in `failing_runs`.

3. **Forward collected root-cause fields into the analysis run view (expected impact: restores the AI-memory and finalize-reason signal across every deep-dived run).** The full item is under AI Memory Health.

   Finding check: recurring — M1 (`runs[].ai_memory`, report line 2308) was applied, but no run view in this window carries `ai_memory` or `root_failure_class`, because `scripts/analyze_workflow_logs.py:228-264` drops them.

**Fallback and probe counts (healthy, no action):**
- `SEMBLE_FALLBACK`: 11 in total. 8 are contract-test fallbacks in `ci`: runs 48455104749 and 48458668329 have 4 each, which is healthy. 3 are runtime fallbacks, all in implement run 48477019940 (`tele-funtoken-msg-scoring`, issue 6296), which made 0 Semble queries. That pattern suggests Semble was unavailable for that whole implement run, not a rare fail-open (inference).
- **Next collection step:** read the `reason=` field of the `SEMBLE_FALLBACK` lines in 48477019940's implement step log.
- `SERENA_FALLBACK` and `SERENA_PROBE`: 0, consistent with Serena being disabled.

## AI Memory Health

No `AI_MEMORY_TELEMETRY` data reached this analysis. No run row in `failing_runs`, `slow_runs` or `recent_runs` has an `ai_memory` field, and none of the `log_summary` texts quotes the prefix. Most say "No … AI_MEMORY_TELEMETRY … lines are visible", for example in runs 48494455626 and 48493921381. Retrieve hit rate, `estimated_tokens` against budget, the `keyword_method` mix, and `fail_open`/`enabled:false` counts therefore cannot be computed.

1. **Forward `ai_memory` and `root_failure_class` from collector rows into `_normalized_run_view`.**
   - **Evidence:**
     - The collector fills `run["ai_memory"]` (`_apply_ai_memory_from_full_logs`, `scripts/collect_workflow_logs.py:2424-2433`) and `run["root_failure_class"]` (`_apply_root_failure_class_from_full_logs`, line 2124).
     - `scripts/analyze_workflow_logs.py:_normalized_run_view` (lines 228-264) copies only the identity fields, `failure_point`, `log_summary`, `cost_telemetry`, `reviewer_findings` and `RUN_DIAGNOSTIC_STATUS_FIELDS`.
   - **Root cause:** the projection into the analysis view was never extended after M1.
   - **Exact change** (tab-indented, matching the file):

     ```python
     	root_failure_class = run.get("root_failure_class")
     	if isinstance(root_failure_class, str) and root_failure_class.strip():
     		view["root_failure_class"] = root_failure_class[:RUN_DIAGNOSTIC_FIELD_MAX_CHARS]
     	ai_memory = run.get("ai_memory")
     	if isinstance(ai_memory, dict) and ai_memory:
     		view["ai_memory"] = {
     			key: (dict(value) if isinstance(value, dict) else value)
     			for key, value in ai_memory.items()
     			if isinstance(value, (int, dict))
     		}
     ```

   - **Expected impact:** the memory-health metrics become computable for every deep-dived run, and review failures carry `finalize_reason` (for example `reviewers_failed`).
   - **Risk:** low. The fields are additive, already sanitized by the collector, and do not change the existing view keys.

   Finding check: recurring — the prior verdict on M1 was applied (report line 2308), and this window still shows no `ai_memory` in any run view because of the current `_normalized_run_view`.

## GH API Call Audit

- **Data available:** `analysis_context` has no per-run GH API call counts and no `GH_PAT_BUDGET` aggregates. The `log_summary` texts report no HTTP 429, secondary-limit or retry events in any summarized run. Examples: 48493921381, 48492761239 and 48493341196 (`workflow_integrity`), and 48492650914 (`pr_checks`).
- **Volume observed:**
  - Each `workflow_integrity` run makes one commit-status POST (`post_status`). That is 56 runs, or about 56 POSTs, in this window.
  - The review gate's trusted-support step makes 1 REST read per run on the main path (`branches/main`), and up to 2 on the stable path (`git/ref/tags/stable`, then `git/tags/<sha>`). For 162 `review_autofix` runs that is roughly 162–324 calls, which is negligible.
- **Redundancy:** no unbatched loop or repeated lookup can be evidenced from this input. No change is recommended. Earlier GH API batching items (MERGE-002, API-002) remain as recorded in the processing report.
- **Data gap:** add the job's `GH_PAT_BUDGET phase=end … used_in_job=` value to the run view, so the next audit can rank call volume by workflow. This is a collection step, not a recommendation, consistent with the prior rejections of measurement-only items.

## Prompt Cache & Memory System

- **`cache_hit_rate`:** overall 0.89419 with coverage 1.0 (usage-available rate is the same).

  | Repository | `cache_hit_rate` |
  |---|---|
  | `tele-funtoken-msg-scoring` | 0.899358 |
  | `coding-workflows` | 0.886186 |

- **Per-run spread:**

  | Run | PR / round | Cache hit | Claude cache write | Claude cache read |
  |---|---|---|---|---|
  | 48475130855 | PR 6311 | 0.934 | — | — |
  | 48462065656 | PR 11018 | 0.886 | — | — |
  | 48458970295 | PR 6289 round 0 | 0.799 | — | — |
  | 48470099904 | PR 6289 round 1 | 0.664 | 214,750 | 588,910 |

  Round 1 of PR 6289 started about 87 minutes after round 0 (02:44 to 04:11). The low hit rate fits a cache-TTL expiry between rounds, not prefix instability (inference).
- **Fragmentation:** no `CONTEXT_BUDGET_WARN` lines (0), and Semble `static_dup_bytes_total` is 0, so there is no sign of duplicated static context hurting the cache. OpenRouter cache writes were 425,932 tokens against 16,289,934 cache reads.
- **Memory retrieval effectiveness:** not measurable this window. See AI Memory Health.
- **Recommendations:** none new. Prefix reordering and fingerprinting were rejected before (report line 1927), and nothing here answers that recorded reason.

## Orchestrator Health

- **Pollers:** `orchestrate_poll` had 163 runs (137 success, 26 cancelled, 0 failures), p50 638 s, p95 1942.6 s. Per the `log_summary` texts, each consumer poll step takes about 6.8–12 minutes:

  | Repository | Run | Poll step duration |
  |---|---|---|
  | `fun-token-multi-chain` | 48494455626 | ~10 min |
  | `binance-blessings` | 48493937877 | ~10.4 min |
  | `mongo-explorer` | 48493653716 | ~12 min |
  | `fbc_shutdown` | 48493714989 | ~12 min |
  | `bitsafe.io` | 48494195630 | ~6.8 min |

  Each run's log was truncated by 413k–503k characters, so the phase breakdown is not visible. The cancelled runs match the concurrency-replacement behaviour that was already reviewed (report line 1287).
- **Orchestrate:** 4 runs, all successful. For example, 48493344853 (`fun-token-multi-chain`) took 1011 s and $3.28 over 2 Claude calls.
- **Clarify to plan hand-off:** works. Plan run 48492974273 was triggered by `/answer [auto-answered-by-clarify]` for issue #11048 and succeeded in 1149 s.
- **Clarify respond:** `orchestrate_clarify_respond` had 1 success out of 122 runs; the other 121 were skipped wrappers. No clarification loop is visible.
- **Stall and conflict-heal:** no signals in this input.
- **Recommendations:** none new. Poll no-op suppression was rejected before (report line 908).
- **Indicators to track:** poll-step minutes per repo, `POLL_PROGRESS` counts in the state-snapshot artifact, the cancelled-to-success poll ratio (26:137 this window), and the success rate of the auto-answered clarify path.

## Pipeline Flow Bottlenecks

| Stage | Evidence | Queue | Compute | Retry / failure overhead |
|---|---|---|---|---|
| clarify | 48492907607: 1300 s | ~20.8 min (07:07 to 07:27) | small | — |
| plan | 48492974273: 1149 s | ~2m20s | ~16 min | — |
| implement | 48477019940: 4757 s; family p95 2589 s | unknown | dominant | 3 Semble runtime fallbacks |
| review/autofix | p50 1677.5 s, p95 4775.6 s | p50 1380 s, p95 1982 s | dominant after queue | 6 failures (3 gate, 3 reviewer), ~2.9 h of failed runtime |
| validate | p50 848.5 s, p95 1279 s | unknown | — | 0 failures |
| CI (coding-workflows) | 48455104749: 16,201 s; 48458668329: 14,550 s | not split | not split | 5 cancelled |

- **Queueing** dominates clarify and review. Previously rejected pacing and queue-instrumentation proposals are not repeated.
- **Skipped-wrapper fan-out:** 1005 of 1755 runs (57%) are "other", mostly 0–11 s skipped runs. One issue comment produces 4–5 skipped `Internal:` wrapper runs; for example issue 10796 at 07:29:40 produced runs 48496099733, 48496099856, 48496099680 and 48496099684. A false job-level `if:` holds no runner, so no change is proposed here; this deferred item is unchanged (report line 736).

Fixes, ordered by end-to-end impact:

1. **Trusted-support gate cause lines** (Reliability item 1). This removes the most expensive loop: each failure is about 21–25 minutes plus a full re-dispatch.

   Finding check: recurring — prior already-implemented (report lines 1913, 2317), 3 failures this window, silent exit paths at `review_autofix.yml:539-557`.

2. **Reviewer attempt classification** (Reliability item 2). Bounds 15–98-minute failed reviews.

   Finding check: new — no collector parser for `REVIEWER_ATTEMPT_RESULT`; no prior verdict.

3. **Exclude `skipped` runs from the `recent/` deep-dive bucket.**
   - **Evidence:** 13 `recent_runs` rows have `log_download_status: empty_archive` and `diagnostic_failure_reason: logs: empty_log_archive`, and all are skipped 0–1 s runs. Examples: 48496389663, 48496178331, 48496099856, 48495677580, 48495669374.
   - **Root cause:** `scripts/collect_workflow_logs.py:1849` builds `recent_runs = _sort_runs_by_created_desc(eligible)` without filtering on conclusion.
   - **Exact change:**

     ```python
     recent_runs = _sort_runs_by_created_desc(
         [run for run in eligible if (run.get("conclusion") or "").lower() != "skipped"]
     )
     ```

   - **Expected impact:** up to 13 more deep-dive runs with real logs per collection, fewer empty-archive downloads, and better coverage of the evidence behind every later section.
   - **Risk:** low. `errors` and `slow` are untouched, and skipped runs keep their rows and `log_summary` eligibility.

   Finding check: new — no prior verdict on recent-bucket selection (the report's only skipped-run entry, line 2203, concerns `dispatch_decision` events), and the cause is present at `collect_workflow_logs.py:1849`.

## Per-Repo Breakdown

### shubhodeep1/tele-funtoken-msg-scoring
- **Bottlenecks:** `review_autofix` runtime. Slow successful reviews include 48459888449 (6667 s), 48475130855 (5637 s) and 48470099904 (5629 s). Single-job checks queue for runners: `workflow_integrity` 48494241817 queued about 12.9 minutes, and lint 48493925558 about 10.5 minutes.
- **Failure modes:** 3 × `Run reviewer models` (48477148549, 48488142426, 48485010276).
- **Cost drivers:**
  - Claude $26.37 over 18 calls.
  - OpenRouter: 6 calls, 11,103,497 tokens.
  - Semble: 6 queries, 210,450 bytes; 3 runtime fallbacks in implement run 48477019940.
- **Actions:**
  1. Collect and forward `REVIEWER_ATTEMPT_RESULT` (Reliability item 2).

     Finding check: new — no collector parser and no prior verdict.
  2. Forward `root_failure_class` and `ai_memory` to the run view (AI Memory Health item 1).

     Finding check: recurring — M1 applied (report line 2308), still absent from run views this window.

### shubhodeep1/coding-workflows
- **Bottlenecks:** CI wall clock (48455104749 at 16,201 s, 48458668329 at 14,550 s). Clarify queueing (48492907607, about 20.8 minutes). Nightly self-test 48456548216 was cancelled before its first step after a 1340 s runner wait.
- **Failure modes:** 3 × `Resolve trusted review support commit` (48467128390, 48475075591, 48475053392).
- **Cost drivers:** Claude $7.88 over 6 calls, of which review 48462065656 accounts for $7.04. OpenRouter: 4 calls, 7,168,631 tokens.
- **Actions:**
  1. Add cause lines to the trusted-support step (Reliability item 1).

     Finding check: recurring — prior already-implemented (report lines 1913, 2317), 3 failures this window.
  2. Exclude skipped runs from the `recent/` deep-dive bucket (Pipeline Flow item 3).

     Finding check: new — cause at `collect_workflow_logs.py:1849`; no prior verdict.
  3. Forward collected root-cause fields into the run view (AI Memory Health item 1).

     Finding check: recurring — M1 applied (report line 2308), not visible this window.

### shubhodeep1/fun-token-multi-chain
- **Bottlenecks:** `security_dependency_audit` runs take 1109–2928 s each, with a runner-wait p50 of 1172 s.
- **Failure modes:** 8 of 8 `Dependency Audit Gate (solana)` runs failed at `Enforce dependency audit gate`, and 1 `CodeQL (javascript-typescript)` run failed at `Enforce CodeQL severity gate` (48458931594). Both gates live outside this repository, so they are dropped (previously decided, report line 2333).
- **Cost drivers:** Claude $3.28 (orchestrate run 48493344853).
- **Actions:** no in-repo action this window.

### shubhodeep1/binance-blessings
- **Bottlenecks:** poller step about 10.4 minutes (48493937877) and a ~6-minute runner wait.
- **Failures and cost:** no failures, no model spend captured.
- **Actions:** none specific; benefits from the cross-repo collector fixes.

### shubhodeep1/bitsafe.io
- **Bottlenecks:** poller run 48494195630 waited about 5 minutes for a runner (about 40% of its 723 s).
- **Failures and cost:** no failures, no model spend captured.
- **Actions:** none specific.

### shubhodeep1/fbc_shutdown
- **Bottlenecks:** poller about 12 minutes (48493714989); 48495687294 queued about 2m44s.
- **Failures and cost:** no failures, no model spend captured.
- **Actions:** none specific.

### shubhodeep1/mongo-explorer
- **Bottlenecks:** poller about 12 minutes (48493653716).
- **Failures:** 27 of 27 runs succeeded.
- **Actions:** none specific.

### shubhodeep1/multi-user-ai-agent
- **Bottlenecks:** poller 48494482985 queued about 7m22s of its 629 s.
- **Failures:** 30 of 30 runs succeeded.
- **Actions:** none specific.

## Metrics Appendix

**Run counts and durations**

| Scope | Runs | Success | Failure | Cancelled | Other | p50 (s) | p95 (s) |
|---|---|---|---|---|---|---|---|
| All | 1755 | 692 | 15 | 43 | 1005 | 9 | 2298 |
| tele-funtoken-msg-scoring | 830 | 239 | 3 | 17 | 571 | 2 | 2254.95 |
| coding-workflows | 524 | 182 | 3 | 17 | 322 | 7 | 3271.75 |
| fun-token-multi-chain | 252 | 125 | 9 | 6 | 112 | 139.5 | 1572 |
| binance-blessings | 31 | 30 | 0 | 1 | 0 | 525 | 1589.5 |
| bitsafe.io | 30 | 29 | 0 | 1 | 0 | 336.5 | 1305.85 |
| fbc_shutdown | 31 | 30 | 0 | 1 | 0 | 233 | 1038.5 |
| mongo-explorer | 27 | 27 | 0 | 0 | 0 | 470 | 1104.7 |
| multi-user-ai-agent | 30 | 30 | 0 | 0 | 0 | 332.5 | 1488.35 |
| review_autofix | 162 | 154 | 6 | 2 | 0 | 1677.5 | 4775.6 |
| security_dependency_audit | 8 | 0 | 8 | 0 | 0 | 1643.5 | 2782.4 |
| orchestrate_poll | 163 | 137 | 0 | 26 | 0 | 638 | 1942.6 |
| ci | 41 | 36 | 0 | 5 | 0 | 717 | 5218 |

The success rate over completed (non-"other") runs is 92.3%; the failure rate is 0.85% of all runs.

**Runner wait by family (s)**

| Family | p50 | p95 | Runs |
|---|---|---|---|
| review_autofix | 1380 | 1982 | 7 |
| security_dependency_audit | 1172 | 2493 | 8 |
| nightly_validation_selftest | 1340 | 1340 | 1 |
| security_codeql | 1071 | 1071 | 1 |
| issue_pr_status | 240 | 400 | 2 |
| cancel_on_pr_close | 78 | 487 | 2 |
| orchestrate_poll | 0 | 0 | 26 |
| workflow_integrity | 0 | 0 | 3 |

**Tokens, cost and review telemetry**

| Metric | Value |
|---|---|
| Claude calls / cost | 26 / $37.527922 |
| Claude input / output tokens | 510 / 238,160 |
| Claude cache write / read tokens | 3,208,756 / 41,594,036 |
| OpenRouter calls (usage available / unavailable) | 10 (10 / 0) |
| OpenRouter prompt / completion / total tokens | 1,501,656 / 54,606 / 18,272,128 |
| OpenRouter cache write / read tokens | 425,932 / 16,289,934 |
| Codex calls / tokens | 0 / 0 |
| `cache_hit_rate` (coverage) | 0.89419 (1.0) |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` | 10,000 / 13,098,440 (123 samples) |
| review_autofix `wall_clock_p50_ms` / `wall_clock_p99_ms` | 4,718,000 / 6,666,660 |
| `break_glass_count` / `context_budget_warn_count` | 0 / 0 |
| Failed-review Claude spend | $5.45 (48488142426, 48485010276) |
| Reviewer-findings coverage | 4 of 162 review runs had lines; glm-5.3-flash had 2 lone findings, both rejected |

**GH API**

| Signal | Value |
|---|---|
| Per-run call counts | not in input (data gap) |
| 429 / secondary-limit events in `log_summary` | 0 |
| workflow_integrity status POSTs | 1 per run (56 runs) |

**Semble / Serena / MCP**

| Metric | Value |
|---|---|
| Semble queries / bytes / average per query | 7 / 248,169 / ~35.5 KB |
| Semble sources / `static_dup_bytes` / echo lines dropped | 49 / 0 / 0 |
| Semble bootstraps (failed / unused) / total ms | 7 (0 / 0) / 137,205 |
| Semble fallbacks (contract-test / runtime) | 11 (8 / 3) |
| Serena queries / response bytes / tool calls / fallbacks | 0 / 0 / 0 / 0 |

| Target | probe_ok | probe_failed | probe_skipped |
|---|---|---|---|
| Serena (all targets) | 0 | 0 | 0 |
| Semble (bootstrap-based) | 7 bootstraps ok | 0 failed | 0 unused |

Other MCP servers observed: none.

**Findings check**

| Status | Count |
|---|---|
| new | 2 (reviewer-attempt collection; skipped-run deep-dive exclusion) |
| recurring | 2 (trusted-support cause lines; `ai_memory` / `root_failure_class` forwarding) |
| reopened | 0 |
| unverified | 0 |
| dropped: already fixed on this ref | 1 (Semble contract-test vs runtime split, `scripts/cost_audit.py`) |
| dropped: previously decided | 6 (fun-token dependency-audit gate, line 2333; fun-token CodeQL gate, out-of-repo precedent at line 2333; review-dispatch pacing, line 2171; poller no-op suppression, line 908; cancellation diagnostics, line 1287; prompt-prefix reordering and logging, line 1927) |

**Data gaps**
- The run-logs directory `/home/runner/work/_temp/workflow-log-output` was absent, so no `summary.json`, `errors/`, `slow/` or `recent/` step log was read.
- 13 `recent/` slots were skipped runs with empty archives.
- Poller `log_summary` inputs were truncated by 413k–503k characters per run.
- No `AI_MEMORY_TELEMETRY`, GH API call counts or `root_failure_class` were present in the run views.
- `analysis/recommendation-processing-report.md` was read without problems.

<!-- reviewer-findings-table v1 -->
## Reviewer Findings

Counts come from REVIEWER_FINDINGS lines in 4 of 162 review runs in the window; lines are read only from the capped sample of run logs this analysis downloaded, which favours failed and slow runs, so this is a sample, not every review run; 'lone' depends on the consolidator's merge of duplicate findings; runs reporting outcome=unavailable: 0.

Percentages (of lone findings) are shown only for reviewers with at least 20 lone findings in the window; below that, only the counts are shown.

| Reviewer | Runs | Findings raised | Lone | Lone rejected | Lone accepted |
|---|---|---|---|---|---|
| `anthropic/claude-opus-5.5` | 1 | 0 | 0 | 0 | 0 |
| `anthropic/claude-sonnet-5.5` | 3 | 7 | 0 | 0 | 0 |
| `openai/gpt-6-luna` | 1 | 0 | 0 | 0 | 0 |
| `z-ai/glm-5.3-flash` | 4 | 9 | 2 | 2 | 0 |
