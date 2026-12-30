<!-- workflow-log-analysis: window_start=2026-12-04T16:28:12Z window_end=2026-12-06T09:23:29Z run=47632555231 -->
## Executive Summary

- **Data gaps (read first).** Two repositories were truncated, so only part of their runs is listed (`page_limit_reached: true`): `shubhodeep1/tele-funtoken-msg-scoring` (1,000 runs) and `shubhodeep1/coding-workflows` (999 runs). No repository failed collection. The run-logs folder `/home/runner/work/_temp/workflow-log-output` was not mounted in this sandbox (the directory does not exist). Everything below rests on `analysis_context.json` rows, the `log_summary` text and the current repository code. `insufficient_data` is false.
- **Failed review runs cost 18.6 h of runner time and none is attributed (high impact, medium confidence on cause).** All 25 `review_autofix` failures fall into two patterns:
  - 18 runs failed in "Run reviewer models": 15 in coding-workflows (28,688 s) and 3 in tele-funtoken, where the step was `cancelled` (10,377 s).
  - 7 tele-funtoken runs ended with a *successful* "Pre-review deterministic merge-topology gate" as the last finished step (27,715 s).
  - **Likely cause (inference):** the five-reviewer panel used too much memory. PR #10755's body, quoted in the `log_summary` of 47630501464, says `opencode` RSS reached 11–12.8 GB of 16 GB, causing exit 143 or "runner lost communication".
  - The panel trim is already on this ref (`review_autofix.yml:162-165`). The refs that actually run are older: `promote-candidate` 8bc59810 for internal reviews and e6384379 for consumers.
  - **Actions:** R2 (parse `REVIEWER_ATTEMPT_RESULT`) and R3 (name the unfinished step) make the next window attributable.
- **The collector spent 12 of its 15 `errors/` log slots on mongo-explorer Tier 1 runs that have no log archive (high confidence).** The six `tier1-*.yml` workflows failed in 0 s in three bursts on 2026-12-06 (05:22, 08:13 and 08:56 UTC), 18 failures in all.
  - The errors export takes the newest 15 failures (`select_runs_for_log_export_categories`, `scripts/collect_workflow_logs.py:1814-1851`), and 12 of them returned 404.
  - As a result, 15 "Run reviewer models" failures, the CI plumbing-test failure (47594154633) and the implement claim failure (47612066469) got no logs.
  - R1 demotes zero-second failures and adds no API calls.
- **The release path is stalled, and one alert was not recorded in the alert inbox (medium impact, medium confidence).**
  - Stable is 6.9 days stale (`RELEASE_BLOCKER_REPORTED … age=592690`, 47630537232).
  - `promote-candidate` is frozen (`PROMOTE_CANDIDATE_FOLLOW outcome=frozen`, 47632424432) at a candidate that lacks hotfix #10755.
  - Forward-merge hit a conflict and opened fallback PR #10756.
  - That run's alert step logged `ALERT_INBOX capture outcome=failed reason=no_token`, so no inbox record was created.
  - **Actions:** O1 adds the freeze age and tag type to the frozen line. R4 is a one-line env fix.
- **Runner queueing still dominates short jobs, and the queue metric understates it for pollers (medium confidence).**
  - Example waits from `log_summary`: 47632271494 CI quick waited about 4 m 43 s; 47630537232 auto-release about 8 m 17 s; 47631767796 review about 5 m 13 s; 47632134069 integrity about 6.5 min.
  - `runner_wait_by_family.orchestrate_poll` reports p50 = p95 = 0 s over 48 runs. 48 is exactly that family's `cancelled_count`, which points to never-started jobs measuring 0.
  - **Actions:** F1 fixes the metric. S1 is the capped-matrix trial.
- **Claude spend was $51.89 over 23 calls and cannot be split by phase (medium confidence).**
  - One heal-intake run (47631300918) cost $10.16, 20% of the window.
  - Three tele-funtoken review runs each paid about $3.8–4.0 for one Claude call with fewer than 810 output tokens and about 480k cache-write tokens.
  - C1 copies the per-phase OpenRouter and per-model Claude breakdowns that `cost_audit.py` already computes onto the run rows.

## Speed Optimizations

**S1. Measured trial of the CI matrix cap to relieve the shared runner pool (critical path; low confidence)**
- **Evidence:** in `log_summary` lines, almost every short job waits longer for a runner than it works:
  - 47632271494 CI quick: about 283 s wait, about 170 s of work.
  - 47630537232 auto-release: 8 m 17 s wait for about 14 s of script.
  - 47630501464 `post-merge-validate-dispatch`: about 8.5 min wait.
  - 47630815939 review sweep: about 5 m 38 s.
  - 47632134069 integrity: about 6.5 min wait for about 10 s of steps.
  - 47631767796 review gate: about 5 m 13 s.
  - `runner_wait_by_family`: review_autofix p50 139 s / p95 377 s (25 runs); ci p95 2,795 s (4 runs).
- **Root cause:** a full `tests-system-python` run still takes up to 16 concurrent slots on the account-wide pool (`max-parallel: ${{ fromJSON(vars.CI_SYSTEM_PYTHON_MAX_PARALLEL || '16') }}`, `.github/workflows/ci.yml:3344`).
- **Exact change:** no code change. After F1 lands so the measurement is trustworthy, run a 48 h trial with the repo variable `CI_SYSTEM_PYTHON_MAX_PARALLEL=12`. Compare `runner_wait_seconds_max` for `review_autofix`, `pr_checks` and `orchestrate_poll`, then keep or revert.
- **Estimated savings:** about 1–3 min per short job if p50 wait drops by about 25% (inference). A full CI run gains about one extra shard wave.
- **Risk:** low, because the change is a reversible variable.
- **Note:** review wait already fell from p50 550 s / p95 1,564 s (2026-12-04-2 report) to 139 s / 377 s, so this is now a smaller win.
- Finding check: new — `analysis/workflow-optimization-2026-12-04-2.md` S1 has no verdict in `analysis/recommendation-processing-report.md`, and `ci.yml:3344` still defaults to 16.

The fix with the largest latency payoff in this window is the reviewer-panel trim reaching the running refs (failed review runs consumed 18.6 h). The trim is already on this ref, so it is not re-recommended (see Pipeline Flow Bottlenecks and the Metrics Appendix dropped count).

## Cost Optimizations

**C1. Copy per-phase OpenRouter and per-model Claude usage onto run rows (attribution prerequisite; no new API calls)**
- **Evidence:**
  - Heal intake 47631300918 cost $10.16 in 2 Claude calls (9.72M cache-read, 976,900 cache-write and 20,070 output tokens). That is 20% of the window's $51.89.
  - tele-funtoken's Claude spend was $13.45 over 5 calls, with cache writes at 45% of cached tokens (1.62M write vs 1.97M read). coding-workflows' share is 6.5%.
  - Three single-call tele-funtoken review runs show the same shape:

    | Run | Claude cost | Cache-write tokens | Output tokens |
    |---|---|---|---|
    | 47482204166 | $3.96 | 480,264 | 784 |
    | 47482156952 | $3.84 | 465,977 | 782 |
    | 47466955197 | $4.00 | 485,489 | 802 |

  - OpenRouter cache hits vary within the same workflow: 47482204166 and 47482156952 show `cache_hit_rate` 0.0 on about 148k prompt tokens, while 47466955197 shows 0.873.
- **Root cause:** `parse_log` in `scripts/cost_audit.py` already builds `or_phases` (per-phase prompt, completion and calls, line 845) and `claude_models` (line 869). `RUN_COST_TELEMETRY_FIELDS` (`scripts/cost_audit.py:209-256`) copies neither onto run rows, and the Claude result JSON carries no stage tag. So no report can say which phase made a $4 call with fewer than 1k output tokens.
- **Exact change:** add bounded, sanitised `or_phases` (top 8 phases by tokens; keys matching `[a-z0-9_-]{1,40}`) and `claude_models` (top 4 models) to the run-row telemetry. Add a Claude per-step bucket keyed by the step name the collector already derives (`_extract_step_name`), so that Claude cost is attributed to the step log it came from.
- **Estimated savings:** none directly. It makes it possible to target the $10 heal intake and the about $4 single-call reviews; capping one of them would save about $10–25 per day (inference).
- **Quality risk:** none, because the change only affects telemetry.
- Finding check: new — C1 steps 1–2 in the 11-28-2 ledger (report lines 2300-2301) cover the scalar `claude_*` fields and synthetic resolver lines, not per-phase/per-model breakdowns. No verdict exists for this.

**Semble and Serena assessment (no change recommended).**
- **Semble:**
  - 7 `SEMBLE_QUERY` calls returned 111,401 bytes (about 15.9 KB each) with 49 sources (7 per query).
  - `static_dup_bytes_total` and `semble_echo_lines_dropped` were both 0, so there is no noisy duplicate context.
  - Against the OpenRouter prompt volume (1.78M uncached prompt tokens plus 20.9M cache-read tokens), Semble adds a small, non-duplicated context share, so it neither shrinks nor bloats prompts materially.
  - 7 bootstraps took 536,684 ms (76.7 s each); tele-funtoken averaged 92.9 s. Restoring a cached index was rejected on §6 grounds (report lines 2297 and 2327), so it is not re-raised.
- **Serena:** `SERENA_ENABLED: false`, with 0 queries, fallbacks and probes.

## Reliability Improvements

**R1. Stop zero-second, archive-less failures from crowding out log slots (largest coverage gain; collector-only)**
- **Failure evidence:**
  - `errors[]` holds 12 `missing_log_archive` 404s: mongo-explorer 47630494099–47630498969 (08:56 burst) and 47626759506–47626763757 (08:13 burst). All have `duration_seconds: 0` and `failure_point.job_name: null`.
  - The newest-15 failures are 47630823154, 6 Tier 1 runs, 47628550452, 47627106983 and 6 more Tier 1 runs. So 12 of 15 slots returned 404.
  - Left without logs: 15 coding-workflows "Run reviewer models" failures, 47594154633 (CI plumbing contract test), 47612066469 (implement "Claim /approved command") and 47605829743 (CI quick parity).
- **Root cause category:** observability; selection ordering.
  - `select_runs_for_log_export_categories` takes `error_runs[:max_log_runs]` newest first (`scripts/collect_workflow_logs.py:1814-1851`).
  - `select_notable_runs_for_logs` does the same for its failed bucket (`:1707-1713`).
  - `--max-log-runs` defaults to 15 (`:631`).
- **Exact fix:** order failures so that zero-second runs come last, and keep at most one per (repository, family):
  ```python
  def _is_zero_second_failure(run):
      # 0-s failures (no job ran) have no log archive (HTTP 404); keep one representative.
      return _to_int(run.get("duration_seconds"), -1) == 0

  def _prioritise_failures(runs):
      primary = [r for r in runs if not _is_zero_second_failure(r)]
      seen, reps = set(), []
      for r in runs:
          if _is_zero_second_failure(r):
              key = (str(r.get("repository")), str(r.get("workflow_family")))
              if key not in seen:
                  seen.add(key)
                  reps.append(r)
      return primary + reps
  ```
  Apply it to `error_runs` and `failed_runs` after `_sort_runs_by_created_desc`.
- **Expected impact:** about 11 more of the 15 slots go to real failures each window. The mongo-explorer Tier 1 signal is still counted in the run rows.
- **Fail-open:** unchanged, because rows without a duration keep today's order.
- Finding check: new — the 2026-09-23-3 verdict "Rel 4 (zero-second failures): already-implemented — in part" (report line 1539) covers 404 classification, not slot selection. The 11-24 report's selection-dedup action has no verdict, and the cause is present at `collect_workflow_logs.py:1814-1851`.

**R2. Parse `REVIEWER_ATTEMPT_RESULT` failure classes into run rows**
- **Failure evidence:** the 18 failures in "Run reviewer models" carry no failure class:
  - coding-workflows: 47620844037, 47593571861, 47618748087, 47612539823, 47618750532, 47617757036, 47625039209, 47611542144, 47616707134, 47628550452, 47591180149, 47608072689, 47620371941, 47617594903, 47618745701.
  - tele-funtoken (step `cancelled`): 47627106983, 47610792084, 47622047830.
  - Concurrent failures: 47618745701, 47618748087 and 47618750532 were all created at 06:36:20–23 for PRs #10736, #10733 and #10732.
  - PR #10736 failed twice (47611542144, 47618745701).
  - The telemetry-bearing failures cost $3.84 of Claude spend plus 100,948 OpenRouter tokens.
- **Root cause category:** observability gap.
  - `scripts/review_run_reviewers.sh:4406` emits `REVIEWER_ATTEMPT_RESULT … wd_reason= … failure_class=`, including `memory_limit` (#10660, `:4325`).
  - `scripts/collect_workflow_logs.py` has no parser for that line (grep confirms).
- **Exact fix:** add an anchored line regex for `REVIEWER_ATTEMPT_RESULT`. Store `reviewer_attempts: {failure_class: n, by_model: {slug: {failure_class: n}}}` on the run row. Validate classes as `[a-z_]+` and models as catalogue slugs, and drop the field for untrusted-origin rows, as is done for `ai_memory`.
- **Expected impact:** this confirms or refutes the memory-limit inference for 18 of the 25 review failures. It also lets a deterministic class be routed by the existing non-retryable path.
- **Fail-open:** if the line is absent, the field is omitted.
- Finding check: reopened — the 2026-09-25 batch (report line 1574) rejected collector-side work as "measurement-only proposals with no failure behind them". This window has 18 reviewer-step failures (38,065 s), which answers that reason.

**R3. Name the step that was still running when a job failed after a successful last step**
- **Failure evidence:**
  - 7 tele-funtoken runs show `terminal_step: "Pre-review deterministic merge-topology gate"` with `terminal_step_conclusion: "success"`: 47477470428, 47613199670, 47612813064, 47488941468, 47606840160, 47616483984 and 47600562122.
  - They total 27,715 s. The two with parsed telemetry show 0 Claude and 0 OpenRouter calls.
- **Root cause category:** observability. `_terminal_step_of_job` skips steps whose conclusion is null (`scripts/collect_workflow_logs.py:1291-1320`).
  - An inference: the next step, "Run reviewer models" (`review_autofix.yml:3378`), started and never concluded, which is what a runner lost to memory pressure looks like.
- **Exact fix:** in `extract_failure_point` (`:1342-1348`), when the job concluded `failure` and the terminal conclusion is `success`, also record:
  - `unfinished_step`: the first later step whose `status != "completed"` or whose conclusion is null.
  - `job_gap_secs`: `job.completed_at` minus that step's `started_at`.
  
  Both come from the jobs payload already fetched.
- **Expected impact:** 7 of the 25 review failures (28%) become attributable.
- **Fail-open:** missing timestamps give `None`.
- Finding check: new — this extends the applied 12-02-2 Reliability 3 (report line 2332), which only covers finished steps. The 12-04-2 R1 has no verdict, and the cause is present at `:1291-1320`.

**R4. Give the forward-merge fallback alert a token so the alert inbox records it**
- **Failure evidence:** 47630530827 (`FORWARD_MERGE_FALLBACK outcome=open_new`, fallback PR #10756) logged `ALERT_INBOX capture outcome=failed reason=no_token` in "Telegram alert — fallback PR opened".
- **Root cause category:** configuration.
  - `alert_inbox_capture` reads `GH_TOKEN` (`scripts/alert_inbox_capture.sh:138-152`).
  - That step's env (`.github/workflows/forward-merge-stable-to-main.yml:441-446`) has no `GH_TOKEN`.
  - The sibling `failure()` alert in the same file passes one (`:543`).
  - Telegram probably still went out, because route mode falls back to Telegram when capture fails (`scripts/tg_helpers.sh:185-189`), but the alert-triage inbox never got the record.
- **Exact fix:**
  ```yaml
      - name: Telegram alert — fallback PR opened
        if: steps.fallback.outputs.pr_url != ''
        env:
          TG_BOT_SECRET: ${{ secrets.TG_BOT_SECRET }}
          TG_ADMIN_CHAT_ID: ${{ vars.TG_ADMIN_CHAT_ID || '' }}
          ALERT_MSG_LEVEL: ${{ vars.ALERT_MSG_LEVEL || 'WARNING' }}
          GH_TOKEN: ${{ secrets.GH_PAT || github.token }}
          PR_URL: ${{ steps.fallback.outputs.pr_url }}
          REASON: ${{ steps.fallback.outputs.reason }}
  ```
- **Expected impact:** "bug fix stuck on stable" alerts reach `alert_inbox_intake` → `alert_triage`.
- **Rollback:** remove the line. Capture stays best-effort (`|| true`, `tg_helpers.sh:182`).
- Finding check: new — no prior verdict. The only forward-merge alert entry (report line 627) concerns `set -uo pipefail` hardening.

**R5. Record Semble fallback reasons on run rows (low priority)**
- **Evidence:** implement 47612733899 (5,798 s, $4.38) logged 3 `semble_runtime_fallbacks` with 0 bootstraps and 0 queries. Semble therefore contributed nothing to that run.
  - The other 24 `SEMBLE_FALLBACK` lines are `contract_test` (4 each in CI 47589534751, 47600815260, 47594923502, 47609786609, 47599730613 and nightly 47597745320). Those are healthy fail-open behaviour in tests, not a masked broken rollout.
- **Root cause:** the lines carry `reason=` (`binary-unavailable`, `index-unavailable`, `lazy-bootstrap-failed`, …; `scripts/semble_helpers.sh:240-393`), but the run row keeps only counts.
- **Exact fix:** add a bounded `semble_fallback_reasons` dict (reason token `[a-z-]+`, at most 8 keys) next to `semble_runtime_fallbacks` in `parse_log`.
- **Impact:** tells an availability gap in the implement image apart from a runtime query failure.
- **Fail-open:** if the field is missing, it is omitted.
- Finding check: new — the 09-25 rejection of "Semble probe separation" (report line 1574) concerns probe lines, not runtime fallback reasons.

**BREAK_GLASS / CONTEXT_BUDGET_WARN / Serena:** `break_glass_count` and `context_budget_warn_count` are 0 in every run, so there is no rubric or prompt-size pressure. `SERENA_PROBE` counts are 0 ok, 0 failed and 0 skipped; Serena is disabled.

## AI Memory Health

No `AI_MEMORY_TELEMETRY:` lines appear in any `log_summary`, and no run row carries `ai_memory`. So the `retrieve` hit rate, `estimated_tokens` against budget, the `keyword_method` mix, `fail_open` and `enabled:false` counts, and push retries cannot be computed. The likely reason is heavy truncation:
- 47632137553 (plan) lost about 986,969 chars.
- 47631802324 (clarify) lost about 398,394 chars.
- The run-logs folder was not mounted.

**M1. Verify emission in the next mounted collection**
- In the next mounted collection, grep `errors/` and `recent/` for `AI_MEMORY_TELEMETRY` in plan 47632137553, clarify 47631802324 and implement 47612733899, and confirm that `runs[].ai_memory` (`_copy_ai_memory`) is populated.
- Impact: this closes a three-report-long blind spot.
- Finding check: unverified — the run-logs folder `/home/runner/work/_temp/workflow-log-output` could not be read in this sandbox.

## GH API Call Audit

- **No HTTP 429 or secondary rate limit** appears in any `log_summary`.
- **PAT budget (`GH_PAT_BUDGET phase=end`):**

  | Run | Workflow / job | calls_in_job | remaining |
  |---|---|---|---|
  | 47631300918 | heal intake | 27 (`intake_run:22`) | 2,788 |
  | 47630501464 | review_autofix `post-merge-validate-dispatch` | 1 | 2,788 |
  | 47630815939 | review sweep | 30 (13 paginated; `__run_3:14`) | 3,035 |
  | 47630494849 | mongo-explorer `post-merge-validate-dispatch` | — (`used_in_job=4`) | 3,212 |
  | 47630603661 | review_autofix `codex-agent` | 12 (9 paginated) | 4,804 |

  The lowest remaining budget is 2,788, so 44% headroom remains.
- **`GH_PR_READ_CACHE hits=1 misses=3`** (47630603661): the misses are probably distinct reads, so there is no batching gap (inference).
- **Sweep 47630815939:** evaluated 12 candidates and dispatched 0, at about 2.5 calls per candidate. That is consistent with the §14 snapshot design.
- **No change recommended.** No call pattern in this window violates §14 or shows per-item loops over a prefetched cache.

## Prompt Cache & Memory System

- **`cache_hit_rate`:**

  | Scope | `cache_hit_rate` |
  |---|---|
  | Window | 0.892 |
  | coding-workflows | 0.905 |
  | tele-funtoken | 0.7035 |
  | `review_autofix` family | 0.892 |

  Coverage is 1.0. Claude cache read/write was 45.56M / 4.63M tokens; OpenRouter cache read/write was 20.94M / 0.75M.
- **Fragmentation signals:**
  - Zero-hit OpenRouter calls in 47628550452 (98,480 prompt tokens, failed run), 47482204166 (148,781) and 47482156952 (147,065). A sibling tele-funtoken run, 47466955197, read 1.07M cached tokens.
  - Because the same workflow alternates between 0.0 and 0.87, the miss is phase-specific, not a global unstable prefix (inference).
  - The tele-funtoken Claude calls are write-heavy (45% writes), which suggests each run creates its prefix from cold.
- **`CONTEXT_BUDGET_WARN`:** 0 in every run, so there is no prompt-growth pressure.
- **Recommendation:** C1 (per-phase and per-model breakdown on run rows) is the prerequisite for finding which phase misses its cache. No separate change is proposed.
  - Finding check: new — same item as C1; no prior verdict on per-phase rows.

## Orchestrator Health

**O1. Make the frozen promote cycle observable (diagnostic logging)**
- **Evidence:**
  - 47632424432 logged `PROMOTE_CANDIDATE_FOLLOW outcome=frozen protected=true`.
  - Internal clarify, plan and review run from `promote-candidate` 8bc59810 (47631802324, 47632137553, 47630603661, 47631767796).
  - Per the 47630501464 summary, 8bc59810 lacks hotfix #10755, "so its promotion will defer (`stable_not_ancestor`)".
  - Auto-release logged `RELEASE_BLOCKER_REPORTED reason=stable_release_stale age=592690` and `AUTO_RELEASE_READY_PR_CHECK outcome=bound_reached pr=10639 ready_age_hours=36 max=6` (47630537232).
  - The 5-reviewer panel was still running in 47620345453 and 47614682057 (`reviewer_findings` show minimax-m3, gemini-3.1-flash-lite and gpt-6-luna).
- **Root cause:** in `scripts/promote_candidate_follow.sh:224-227`, a lightweight, unparsable, fresh or future freeze tag all collapse to `ACTION=frozen`. The emitted line says nothing about which case applies. A lightweight tag never ages out under `PROMOTE_CYCLE_FREEZE_MAX_SECS=172800`.
- **Exact change:** append `tag_type=<tag|commit>`, `frozen_at=<epoch|unknown>` and `freeze_age_secs=<n|unknown>` to the `follow_emit frozen` call. These are already-computed `TAG_TYPE`, `FROZEN_AT` and `NOW` values, so the change adds no API call.
- **Impact:** operators and the heal intake can tell "fresh freeze" apart from "a freeze that will never age out" while a hotfix waits.
- **Risk:** none, because the change is log-only.
- Finding check: new — the 12-04-2 O1 has no verdict, and `promote_candidate_follow.sh:226` still sets only `ACTION=frozen`.

**Other indicators (no change proposed):**
- **Forward-merge:** `FORWARD_MERGE_FALLBACK outcome=open_new` (47630530827, PR #10756). The conflicts are in `.github/workflows/review_autofix.yml`, `.github/workflows/opencode-live-smoke.yml` and `tests/test_review_autofix_review_pipeline_contract.py`, the same files the panel trim touches. Its review 47630603661 succeeded in 1,461 s. Track `FORWARD_MERGE_FALLBACK` count and PR age.
- **Clarify loop:** issue #10758 went clarify (240 s) → auto-answered → plan (577 s) in about 14 min, with no loop. Each comment starts 4 wrappers and 3 of them skip; 20 wrapper runs for #10758 did 2 units of work. The single-router fix is a stated non-goal (`docs/plans/reduce-actions-run-volume-plan.md:43`), so it is not raised.
- **Sweep:** `AUTOFIX_SWEEP_END dispatched=0 skipped_active=7 skipped_merge_queued=1 skipped_priority_lane=2 skipped_verdict_wait=2 failures=0` (47630815939) is healthy backpressure.
- **Auto-heal:** `AUTO_HEAL_RECONCILE … in_progress=4` (tele-funtoken 47632609139). Sources 6065, 6064, 6063 and 6047 are all `reason=human_review`. Track their age.
- **Implement:** 47612066469 failed at "Claim /approved command" (548 s, issue #10739). There are no logs because of the R1 slot starvation.
- **Merge-train notice:** consumer poller summaries for bitsafe.io (47632311956) and binance-blessings (47630945053) say the "Optional support script … not found; merge-train release will be skipped this tick" notice was printed. Other summaries say it is only echoed script text. Unverified without the mounted logs.

## Pipeline Flow Bottlenecks

Ordered by end-to-end impact:

1. **Retry and failure overhead (review/autofix):**
   - 25 failed review runs used 66,780 s (18.6 h).
   - The fix (panel trim) is on this ref but not on the refs that run (consumers at e6384379, internal reviews at 8bc59810). It is blocked behind the frozen promote cycle and the 6.9-day stale stable.
   - Indicator for next window: "Run reviewer models" failures after the next `@stable` sync. Test-and-mark-stable 47631300199 was dispatched at 09:06.
   - Actions: R2, R3, O1.
2. **Queueing:**
   - review_autofix runner wait p50 139 s / p95 377 s; ci p95 2,795 s.
   - Short jobs wait 40–500 s for under 15 s of work: provider-outage probes 47632475871 (114 s), 47632520260 (53 s); pr-body-lint 47632271381 (136 s); integrity 47632132188 (4 m 43 s).
   - The family metric understates the queue for pollers. See F1, then S1.
3. **Merge and conflict:**
   - Forward-merge conflict (PR #10756).
   - PR 10639 ready for 36 h against a 6 h bound.
   - Stable stale for 592,690 s. See O1.
4. **Compute:**
   - The longest successful runs are push CI 47589534751 (9,523 s), 47604065379 (6,766 s) and 47600815260 (6,042 s), plus implement 47612733899 (5,798 s).
   - The queue vs compute split for these is unknown because successful runs have no jobs payload.

**F1. Stop never-started jobs from reporting 0 s runner wait**
- **Evidence:**
  - `runner_wait_by_family.orchestrate_poll` reports p50 0 / p95 0 over 48 runs, and the family's `cancelled_count` is 48.
  - Cancelled poller 47631896578 (`cancelled_before_first_step`) lasted 669 s.
  - Successful pollers' `log_summary` text shows 4–223 s waits (47632311956 about 3 m 43 s; 47631058171 about 173 s).
- **Root cause:** `_runner_wait_from_jobs` (`scripts/collect_workflow_logs.py:1020-1050`) computes `started_at - created_at` for every job. A job that was cancelled while queued never got a runner, so its `started_at` is not a pickup time. Because only failed and cancelled runs have a jobs payload (`:1577-1578`), these artefacts dominate a family's stats.
- **Exact fix:**
  ```python
  for job in jobs or []:
      if not isinstance(job, dict):
          continue
      if _job_never_ran_a_step(job):
          # Never picked up by a runner: started_at is not a pickup time.
          # Record queued-then-ended time separately.
          queued_only.append(_secs(job.get("created_at"), job.get("completed_at")))
          continue
      ...
  ```
  Emit `runner_queue_cancelled_seconds_max` alongside the existing fields, and keep the existing field names (§10).
- **Impact:** the S1 trial and §26 queue tracking get a truthful baseline.
- **Fail-open:** unparsable timestamps are skipped, as today.
- Finding check: new — F1 of 11-28-2 (report line 2312) was applied and added the metric. This is a separate defect in it (never-started jobs), which has no verdict.

## Per-Repo Breakdown

### shubhodeep1/coding-workflows (truncated: only part of its runs listed)
- **Runs:** 999 runs, 420 succeeded, 19 failed (1.9%), 33 cancelled, 527 skipped/other. p50 10 s, p95 2,332 s.
- **Bottlenecks:** runner queue on short jobs (CI quick 47632271494, about 4 m 43 s; auto-release 47630537232, 8 m 17 s). Push CI runs take up to 9,523 s (47589534751).
- **Failure modes:**
  - 15× "Run reviewer models".
  - CI plumbing contract test 47594154633.
  - 2× CI quick "Inventory parity (quick)" (47630823154, 47605829743). These are deterministic gates, so no action.
  - Implement claim 47612066469.
- **Cost drivers:** Claude $38.44 over 18 calls (heal intake 47631300918 $10.16; reviews 47614682057 $9.82 and 47620345453 $8.18). 22.2M OpenRouter tokens; cache hit rate 0.905.
- **Top actions:**
  1. Parse reviewer attempt classes (R2). Finding check: reopened — report line 1574 rejected collector work as having no failure behind it; this window has 15 such failures here.
  2. Fallback-alert token (R4). Finding check: new — `forward-merge-stable-to-main.yml:441-446` lacks `GH_TOKEN`; no prior verdict.
  3. Frozen-cycle diagnostic fields (O1). Finding check: new — `promote_candidate_follow.sh:226`; the 12-04-2 O1 has no verdict.

### shubhodeep1/tele-funtoken-msg-scoring (truncated: only part of its runs listed)
- **Runs:** 1,000 runs, 577 succeeded, 10 failed (1.0%), 8 cancelled. p50 38 s, p95 1,473 s.
- **Bottlenecks:** review runs of 2,128–6,420 s (47482204166, 47466955197). Integrity 47632134069 waited about 6.5 min.
- **Failure modes:** 7 gate-terminal review failures (27,715 s) and 3 "Run reviewer models" cancellations (47627106983, 47610792084, 47622047830).
- **Cost drivers:** Claude $13.45 over 5 calls, write-heavy (45%); single calls cost about $3.8–4.0 with fewer than 810 output tokens. Cache hit rate 0.7035.
- **Top actions:**
  1. Unfinished-step attribution (R3). Finding check: new — `collect_workflow_logs.py:1291-1320`; extends applied report line 2332.
  2. Per-phase and per-model cost rows (C1). Finding check: new — `RUN_COST_TELEMETRY_FIELDS` (`cost_audit.py:209-256`) lacks them.
  3. Reviewer attempt classes (R2). Finding check: reopened — report line 1574; 3 failures here.

### shubhodeep1/mongo-explorer
- **Runs:** 334 runs, 263 succeeded, 18 failed (5.4%), 2 cancelled. p50 123.5 s, p95 929 s.
- **Failure modes:** all 18 are 0-second `tier1-*.yml` failures (6 families × bursts at 05:22, 08:13 and 08:56). They appear to fire with pushes, for example the 08:56 burst lines up with integrity push 47630500498 and the PR #99 close (inference). Fixing the consumer workflows was rejected as outside this repository (report line 2306), so it is not re-raised.
- **Cost drivers:** none (no AI telemetry).
- **Top actions:**
  1. Demote zero-second failures in log selection (R1). Finding check: new — `collect_workflow_logs.py:1814-1851`; report line 1539 covers classification only.

### shubhodeep1/binance-blessings
- **Runs:** 351 runs, 292 succeeded, 0 failed, 2 cancelled. p50 275 s, p95 1,153 s. Poller 47632262717 waited about 2 m 34 s.
- No failures, so there are no prioritized actions.

### shubhodeep1/bitsafe.io
- **Runs:** 245 runs, 242 succeeded, 0 failed, 3 cancelled. p50 206 s, p95 1,031 s. Poller 47632311956 waited about 3 m 43 s.
- No prioritized actions.

### shubhodeep1/fbc_shutdown
- **Runs:** 246 runs, 244 succeeded, 0 failed, 2 cancelled. p50 139 s, p95 743 s. `TG_CHAT_ID` is empty in the provider-outage step (47632765958). That is consumer configuration and outside this repository.
- No prioritized actions.

### shubhodeep1/fun-token-multi-chain
- **Runs:** 267 runs, 264 succeeded, 0 failed, 3 cancelled. p50 262 s, p95 957 s.
- No prioritized actions.

### shubhodeep1/multi-user-ai-agent
- **Runs:** 247 runs, 244 succeeded, 0 failed, 3 cancelled. p50 212 s, p95 982 s. Poller 47631193523 waited about 3 min.
- No prioritized actions.

## Metrics Appendix

**Data gaps:**
- tele-funtoken-msg-scoring and coding-workflows are truncated (`page_limit_reached`). No repository failed.
- The run-logs folder was not mounted.
- 12 log archives returned 404 (mongo-explorer Tier 1).
- Most `log_summary` texts are truncated (95k–1.22M chars).
- `analysis/recommendation-processing-report.md` was readable. The 11-24, 12-04 and 12-04-2 optimization reports have no verdicts yet.

**Run counts and durations**

| Repo | Runs | Success | Failure | Fail rate | Cancelled | Other | p50 s | p95 s |
|---|---|---|---|---|---|---|---|---|
| coding-workflows* | 999 | 420 | 19 | 1.90% | 33 | 527 | 10 | 2,332 |
| tele-funtoken-msg-scoring* | 1,000 | 577 | 10 | 1.00% | 8 | 405 | 38 | 1,473 |
| mongo-explorer | 334 | 263 | 18 | 5.39% | 2 | 51 | 123.5 | 929 |
| binance-blessings | 351 | 292 | 0 | 0% | 2 | 57 | 275 | 1,153 |
| fun-token-multi-chain | 267 | 264 | 0 | 0% | 3 | 0 | 262 | 957 |
| multi-user-ai-agent | 247 | 244 | 0 | 0% | 3 | 0 | 212 | 982 |
| fbc_shutdown | 246 | 244 | 0 | 0% | 2 | 0 | 139 | 743 |
| bitsafe.io | 245 | 242 | 0 | 0% | 3 | 0 | 206 | 1,031 |
| **Total** | 3,689 | 2,546 | 47 | 1.27% | 56 | 1,040 | 130 | 1,256 |

\* truncated

**Failures by pattern**

| Pattern | Runs | Wall time (s) |
|---|---|---|
| "Run reviewer models", coding-workflows | 15 | 28,688 |
| Gate-terminal (step after the gate never concluded), tele-funtoken | 7 | 27,715 |
| "Run reviewer models" cancelled, tele-funtoken | 3 | 10,377 |
| mongo-explorer `tier1-*` (0 s) | 18 | 0 |
| CI (plumbing test 1, Inventory parity quick 2) | 3 | 5,020 |
| Implement "Claim /approved command" | 1 | 548 |

**Cost and cache telemetry (window)**

| Metric | Value |
|---|---|
| Claude calls / cost | 23 / $51.89 (review_autofix $33.65; heal intake $10.16; implement $4.38; plan $2.51; clarify $1.19) |
| Claude input / output / cache read / cache write tokens | 508 / 286,844 / 45,560,410 / 4,630,013 |
| OpenRouter calls / total / prompt / completion tokens | 23 / 23,736,403 / 1,781,571 / 265,457 |
| OpenRouter cache read / write tokens | 20,936,095 / 753,280 |
| `cache_hit_rate` (coverage) | 0.892 (1.0); coding-workflows 0.905; tele-funtoken 0.7035 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` | 121,000 / 6,731,400 (111 samples) |
| `break_glass_count` / `context_budget_warn_count` | 0 / 0 |
| Codex calls / tokens | 0 / 0 |

**Runner wait (`runner_wait_by_family`; failed and cancelled runs only, see F1)**

| Family | p50 s | p95 s | Runs |
|---|---|---|---|
| review_autofix | 139 | 377 | 25 |
| ci | 17 | 2,795 | 4 |
| implement | 184 | 184 | 1 |
| orchestrate_poll | 0 | 0 | 48 (equals `cancelled_count`; artefact) |
| workflow_integrity | 0 | 0 | 4 |

**GH API**

| Run | calls_in_job | remaining | Hot step |
|---|---|---|---|
| 47631300918 heal intake | 27 | 2,788 | `intake_run:22` |
| 47630815939 sweep | 30 (13 paginated) | 3,035 | `__run_3:14` |
| 47630603661 codex-agent | 12 (9 paginated) | 4,804 | — |
| 47630501464 post-merge dispatch | 1 | 2,788 | — |

There were 0 HTTP 429 / secondary rate-limit events.

**Semble / Serena / MCP**

| Metric | Value |
|---|---|
| `SEMBLE_QUERY` calls / bytes / rate | 7 / 111,401 / 15,914 B per query |
| Semble sources / `static_dup_bytes` / echo dropped | 49 / 0 / 0 |
| `SEMBLE_BOOTSTRAP` count / total ms / failed / unused | 7 / 536,684 (76.7 s avg; tele-funtoken 92.9 s) / 0 / 0 |
| `SEMBLE_FALLBACK` total / contract_test / runtime | 27 / 24 / 3 (implement 47612733899) |
| `SERENA_QUERY` calls / response bytes / tool calls / ms | 0 / 0 / 0 / 0 |
| `SERENA_FALLBACK` | 0 |

| MCP target | probe_ok | probe_failed | probe_skipped |
|---|---|---|---|
| Serena (all targets) | 0 | 0 | 0 |
| Semble (no probe lines; availability from bootstrap) | n/a | n/a | n/a |

Other MCP servers observed: none.

**Reviewer findings (2 runs with lines, PRs #10751 and #10745)**

| Reviewer | Raised | Shared | Lone | Lone rejected |
|---|---|---|---|---|
| minimax/minimax-m3 | 20 | 19 | 1 | 1 |
| google/gemini-3.1-flash-lite | 18 | 18 | 0 | 0 |
| z-ai/glm-5.3-flash | 18 | 18 | 0 | 0 |
| anthropic/claude-sonnet-5.5 | 16 | 15 | 1 | 0 |
| openai/gpt-6-luna | 9 | 9 | 0 | 0 |

**Findings check**

| Status | Count | Items |
|---|---|---|
| new | 8 | S1, C1 (also cited in Prompt Cache), R1, R3, R4, R5, O1, F1 |
| recurring | 0 | — |
| reopened | 1 | R2 |
| unverified | 1 | M1 |
| dropped: already fixed on this ref | 2 | Drop minimax-m3 / gemini-3.1-flash-lite from the panel (`review_autofix.yml:162-165`); path-filter integrity pushes (`ai-workflow-integrity.yml:31-33`) |
| dropped: previously decided | 3 | Fix mongo-explorer `tier1-*` workflows (report line 2306, rejected: outside repo); cache the Semble index (report lines 2297 and 2327, §6); single `issue_comment` router (non-goal, `docs/plans/reduce-actions-run-volume-plan.md:43`) |

<!-- reviewer-findings-table v1 -->
## Reviewer Findings

Counts come from REVIEWER_FINDINGS lines in 2 of 474 review runs in the window; lines are read only from the capped sample of run logs this analysis downloaded, which favours failed and slow runs, so this is a sample, not every review run; 'lone' depends on the consolidator's merge of duplicate findings; runs reporting outcome=unavailable: 0.

Percentages (of lone findings) are shown only for reviewers with at least 20 lone findings in the window; below that, only the counts are shown.

| Reviewer | Runs | Findings raised | Lone | Lone rejected | Lone accepted |
|---|---|---|---|---|---|
| `anthropic/claude-sonnet-5.5` | 2 | 16 | 1 | 0 | 0 |
| `google/gemini-3.1-flash-lite` | 2 | 18 | 0 | 0 | 0 |
| `minimax/minimax-m3` | 2 | 20 | 1 | 1 | 0 |
| `openai/gpt-6-luna` | 2 | 9 | 0 | 0 | 0 |
| `z-ai/glm-5.3-flash` | 2 | 18 | 0 | 0 | 0 |
