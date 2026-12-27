<!-- workflow-log-analysis: window_start=2026-12-26T00:24:58Z window_end=2026-12-27T12:38:55Z run=52109732806 -->
## Executive Summary

- **Conflict-resolver loop on PR #12155 used 24% of the window's sampled Claude spend.** Four `Internal: AI Review & Autofix [pr:12155]` runs (52081151443, 52087200655, 52093738529, 52100511319) all ended `RESOLVER_TERMINAL exit_class=provenance prov_reason=prepush_retry` on the same head `b8966f190ac2`. Each run had a different base. Together they cost **$26.06** and **12,136 s** of run time, and the identical-failure cap never parked the head. Inference: the support-SHA filter in `count_identical_failures` hides earlier markers once the review support ref moves. Parking from run 2 onward would have saved about **$21 and 9,600 s** per occurrence. Confidence: medium (the step logs were not available; the evidence is the collector's `resolver_terminal` records).
- **Every force-tick in validate fails open.** All 5 tele-funtoken-msg-scoring validate runs that carry memory telemetry show `fail_open=4` (`force-tick-get` ×2, `force-tick-put` ×2). Run 52028845684 tags them `stderr_category=clone_failed`. So validate never nudges the orchestrator, and the next phase waits for the cron poller. A fixed-token `clone_detail` is the smallest next diagnostic. Impact: removes one poll interval of latency after each validate once fixed. Confidence: high for the symptom, low for the cause.
- **Validate takes about an hour, with about 2% of that in the model.** Validate has p50 3,768 s and a 36% failure rate (4 of 11). In 51983622593 the "Run validation process" step took 4,549 s against 86 s of Claude time (51991085783: 4,095 s against 49 s). I propose a collector-only per-phase split from the existing `VALIDATE_DRIVER_PROGRESS` lines. This reopens the rejected S2 (VALIDATE_STAGE) item with measured evidence. Impact: lets us target up to about 4,000 s per validate. Confidence: medium.
- **Two consumer implement runs failed at "Preflight destructive-commit guard" with no machine-readable reason.** mongo-explorer 52055742939 and fbc_shutdown 52055542720 failed within 2 minutes of each other, each after a 3-turn Claude run costing about $0.50. The guard has 9 distinct exit branches but only one fixed-token line. Adding `IMPLEMENT_PREFLIGHT_GUARD outcome=rejected reason=` lets the collector classify these. Confidence: high that the information is missing; the cause is unknown.
- **Prompt cache is healthy overall, with two outliers.** Claude cache hit is 0.926, OpenRouter `cache_hit_rate` is 0.886 (coverage 1.0), and there were 0 `BREAK_GLASS` and 0 `CONTEXT_BUDGET_WARN`. Two review runs whose findings are `consolidator_missing` have the worst cache efficiency: 52096693237 ($17.15, hit 0.78, 2.25M cache-write tokens) and 52081983537 (hit 0.575). Add the specific consolidator warning to the reviewer-findings record. Confidence: medium.
- **Data gaps.** `repositories_truncated` lists **shubhodeep1/tele-funtoken-msg-scoring** and **shubhodeep1/coding-workflows**: each hit the 1,000-run page limit, so only part of their runs are listed. `repositories_failed` is empty. The full run-logs directory `/home/runner/work/_temp/workflow-log-output` did not exist in this sandbox, so no step log was read. All evidence comes from `analysis_context.json` and the current code.

## Speed Optimizations

**S1 (critical path): split validate's ~1 h "Run validation process" step into phases, collector-side only.**
- **Evidence:** the validate family has p50 3,768 s and p95 4,465.5 s. In tele-funtoken-msg-scoring:

  | Run | Step time | Claude time |
  |---|---|---|
  | 51983622593 | 4,549 s | 86,386 ms |
  | 51991085783 | 4,095 s | 48,853 ms |
  | 52018964267 | 3,467 s | n/a |
  | 52016123106 | 3,235 s | n/a |

  The model accounts for about 1–2% of the step. Semble bootstrap adds 60–64 s per run (`semble_bootstrap_ms_total` 64,497 and 60,127) for a 6–9 KB query.
- **Root cause:** the GitHub jobs payload gives one duration for the whole step, so the remaining ~4,000 s cannot be attributed. `scripts/validate_driver.sh` `driver_progress()` (lines 192–208) already prints `VALIDATE_DRIVER_PROGRESS phase=<phase> test=<name>` at each phase and before each test.
- **Exact change:** in `scripts/collect_workflow_logs.py`, compute `validation_summary.phase_seconds` (phase → seconds) and `slowest_test` from the gaps between consecutive `VALIDATE_DRIVER_PROGRESS` lines in the validate step log. Pass both through `scripts/analyze_workflow_logs.py`. This adds no new log line. Assumption: these stderr lines reach the step log; if they only reach the refresh runner's capture, read that file instead.
- **Estimated saving:** none directly. It is the prerequisite for cutting a phase that currently hides up to ~4,000 s per validate run, across 11 runs in the window.
- **Risk:** low (collector only, fail-open on absent lines).

Finding check: reopened — prior S2 (`VALIDATE_STAGE` line) was rejected (report line 2495) because per-step durations already come from the jobs payload, the evidence had no step logs, and the line would have no reader. This window's jobs payload shows one 4,549 s step that it cannot split, Claude time is measured at 86 s, and the proposal adds no log line: it reads the existing `VALIDATE_DRIVER_PROGRESS` line.

**S2 (critical path, review/resolver): find out what the ~32 s memory `retrieve` is spending time on.**
- **Evidence:** `retrieve_duration_ms_max` is 31,098–34,967 ms in all 10 retrieves that report it, for example 52081215854 (33,232), 52096693237 (33,248) and 52098438104 (34,967, `keyword_method=plain`). The plain-keyword run is just as slow as the LLM-keyword ones. Inference: the branch read dominates, not keyword extraction.
- **Root cause:** `cmd_retrieve` in `scripts/ai_memory.py` (lines 359–373) already emits `select_duration_ms` next to `duration_ms`. The collector keeps only `retrieve_duration_ms_max` (`scripts/collect_workflow_logs.py` lines 3345–3350), so branch-read time and selection time cannot be told apart.
- **Exact change:** add `retrieve_select_duration_ms_max` to `AI_MEMORY_SUMMARY_INT_KEYS` and fill it with the same exact-`op=="retrieve"` max pattern.
- **Estimated saving:** diagnostic. If branch read is confirmed (inference), a shallow or sparse read could save about 25 s per review and resolver run (14 sampled retrieves this window).
- **Risk:** low.

Finding check: new — prior M1 (report line 2568, applied) added `select_duration_ms` emission and only the `retrieve_duration_ms_max` collector field; the select split is not collected on this ref.

The following items are not recommended because they are already decided: runner queue waits (cancel_on_pr_close p50 112 s, implement 108 s, review_autofix 81 s) and the CI orchestrate-poll unit-test shards (1,395–1,619 s in 52099263976, 52078700762 and 52093485704). Both are counted in the Metrics Appendix.

## Cost Optimizations

**C1: stop paying for repeated same-head resolver attempts.**
- **Evidence:** the 4 PR #12155 runs cost $4.83, $4.73, $5.15 and $11.35, totalling **$26.06** of the **$110.15** sampled Claude spend (23.7%), with 220 turns in 52100511319 alone.
- **Root cause, exact change and quality risk:** see R1. This finding is counted once.
- **Estimated savings:** about $21 per looping head.

Finding check: recurring — same finding as R1; prior "Speed 1 (repeat same-head fingerprint guard)" is already-implemented (report line 1533), yet 4 same-head runs happened this window.

**Model, context and Semble/Serena picture (no further item):**
- review_autofix is $91.09 of the $110.15 total. Claude input tokens are tiny (1,810) against 124.7M cache-read tokens, so prompts are almost fully cached and output (827K tokens) drives cost.
- Semble ran 12 queries for 408,772 logged bytes and 73 sources, with `static_dup_bytes_total=0`. It contributes distinct context and adds no duplicate bytes. Bootstrap time averages 38 s per query (457,893 ms total), and that cost is previously decided.
- The 9 runtime `binary-unavailable` fallbacks with `target=overflow` (fun-token-multi-chain 52054519932) are already fixed on this ref (`scripts/targeted_file_context.py` line 817, PR 12077). Consumers still run stable `6f34b6c`, and `AUTO_RELEASE_PENDING_FIXES count=57` shows the release backlog.
- Serena has 0 queries and 4 `reason=disabled` fallbacks, which is healthy for a disabled tool.
- Reviewer-panel model selection is not assessable: only 4 runs have counted findings.

## Reliability Improvements

**R1: same-head `prepush_retry` loop that the identical-failure cap does not stop (PR #12155).**
- **Failure evidence:** all four runs ended `root_failure_class=conflict_resolver_failed` in `review / codex-agent` › "Run Codex resolver, validate, stage, commit":

  | Run | Base | Step time |
  |---|---|---|
  | 52081151443 | 538e80d20654 | 2,222 s |
  | 52087200655 | 7acb92ecf03a | 2,435 s |
  | 52093738529 | 291e7d69b3a8 | 3,118 s |
  | 52100511319 | 521ac47be23e | 3,059 s |

  Every run shows `head=b8966f190ac2 attempts=2 prov_reason=prepush_retry rc=1`.
- **Root cause category:** retry-bound defect.
  - `scripts/review_conflict_resolve.sh` lines 4553–4567 treat `prepush_unverified` as retryable, unless the gate forwards `GATE_FINGERPRINT_CAP_REASON=conflict_resolver_combined_unverified` with a prior count of at least 1. In that case the head is parked.
  - The count comes from `count_identical_failures` in `scripts/workflow_failure_heal.py` (lines 6313–6451). With a `support_sha`, that function skips markers from another support version (line 6406). Its #6911 fallback (lines 6442–6451) re-reads older markers only when they are non-retryable, and `conflict_resolver_combined_unverified` is retryable.
  - Inference: main advanced between each run (4 distinct bases), which moved the promote-candidate support ref, so each run saw count 0 and retried.
- **Exact fix, in two parts:**
  - (a) Diagnostic first, no risk: add `prior_reason` and `prior_count` from the existing `RESOLVER_PROVENANCE_COMBINED_PRIOR reason= count=` line (`review_conflict_resolve.sh` line 4551) to the collector's resolver record (`scripts/collect_workflow_logs.py`, next to `RESOLVER_TERMINAL_TAIL_KEYS`). This confirms the count was 0.
  - (b) If confirmed: have `autofix-identical-failure-count` also print `any_support_count=` and `any_support_reason=` from the unfiltered call it already makes at line 6447. Have `scripts/review_autofix_step_evaluate_gate.sh` (around lines 1481–1483) forward them, and have the resolver condition at lines 4553–4554 use the larger count. This reads the existing trusted PR markers and adds no second store, which respects the earlier rejection of a ledger counter.
- **Expected impact:** park on the 2nd same-head unverified run, which would have avoided 3 of these 4 failures.
- **Rollback / fail-open:** gate the new forward behind the existing `RESOLVER_PROVENANCE_NON_RETRYABLE_ENABLED` switch. Missing helper output keeps today's first-failure path.

Finding check: recurring — prior "Speed 1 (repeat same-head fingerprint guard)" verdict already-implemented (report line 1533: support-bound markers, cap=3), but this window shows 4 failures on head `b8966f190ac2`; the `prepush_unverified` path (Refs #11632) has no prior verdict.

**R2: force-tick memory clone fails in every validate run.**
- **Failure evidence:** `fail_open=4` (`force-tick-get` 2, `force-tick-put` 2) in validate runs 51983622593, 51991085783, 51999357662, 52003672351 and 52028845684 (tele-funtoken-msg-scoring). 52028845684 has `fail_open_stderr_categories: {clone_failed: 4}`.
- **Root cause category:** unknown infrastructure fault, masked by fail-open. In `scripts/memory_helpers.sh` (lines 1020–1033 and 1142–1149), `_memory_force_tick_remote_branch_exists` succeeds (ls-remote reaches the remote), then `git clone --depth 1 --branch` fails. All stderr goes to `/dev/null`. Inference: the clone fails for a reason other than plain auth.
- **Exact fix:** send the clone's stderr to a temp file and map it to a fixed token: `auth` (Authentication failed, 401/403), `not_found`, `network` (could not resolve, timed out, early EOF), `disk` (No space left), `shallow`, otherwise `other`. Add `"clone_detail":"<token>"` to the two `clone_failed` telemetry payloads, then delete the temp file. Never print stderr.
- **Expected impact:** names the cause of 20 fail-opens per 5 runs. Once fixed, validate's force-tick works again and removes a poll-interval wait after each validate.
- **Rollback:** telemetry-only; still `return 0`.

Finding check: recurring — 12-23-3 R2 (`stderr_category`, PR 11909) is applied and 12-24 R2 (a duplicate `reason` key) was rejected (report line 2521); the fail-open still occurs on 100% of sampled validate force-ticks and `clone_detail` is new sub-classification, not a duplicate of `stderr_category`.

**R3: implement preflight guard exits with no fixed reason token.**
- **Failure evidence:** mongo-explorer 52055742939 (issue 120) and fbc_shutdown 52055542720 (issue 70) both failed at `implement / implement` › "Preflight destructive-commit guard", at 04:17 and 04:15. Each ran Claude for 3 turns at about $0.50.
- **Root cause category:** observability gap. `scripts/implement_step_preflight_destructive_guard.sh` has 9 `exit 1` branches: canonical-delete (line 183), bulk-delete (212), ledger missing (226), base missing (234), ledger invalid (245), base missing per path (255), automation path (318), heal scope empty (369), out of scope (393). Only the automation branch prints a fixed-token line.
- **Exact fix:** print `IMPLEMENT_PREFLIGHT_GUARD outcome=rejected reason=<canonical_delete|bulk_delete|ledger_missing|base_missing|ledger_invalid|automation_path|heal_scope_empty|heal_scope_error|out_of_scope>` before each exit. Map it in the collector to `root_failure_class`, the same way as the `IMPLEMENT_RUN_RESULT` mapping (PR 12198).
- **Expected impact:** 2 of 3 implement failures this window become classifiable. Two simultaneous cross-repo failures suggest a systemic cause such as a missing staged-support ledger (inference).
- **Rollback:** additive echo only.

Finding check: new — no prior verdict for a preflight reason token (report lines 1560/1762 cover only the EXPR length limit); the guard on this ref has no such line.

**R4: security-audit "Resolve audit target" combines four conditions in one error.**
- **Failure evidence:** bitsafe.io 52054308197 ("AI Security Audit (PR #645)") failed at `security-audit / security-audit` › "Resolve audit target" after 0 s, 11 s into the job.
- **Root cause category:** observability gap. `.github/workflows/security-audit.yml` lines 271–276 print one `::error::Security audit branch or checkout path is invalid.` for: empty default branch, invalid default branch, invalid target ref, and an existing `audit-data` path.
- **Exact fix:** test each condition separately and print `SECURITY_AUDIT_TARGET outcome=invalid reason=<default_branch_missing|default_branch_invalid|ref_invalid|checkout_path_exists>` before the existing error. The workflow grows by a few hundred bytes (check against §24).
- **Expected impact:** 1 of 26 security_audit runs (3.8%) becomes diagnosable.
- **Rollback:** additive.

Finding check: new — no prior verdict for this step; current code still has the combined condition.

**Other signals, not raised:**
- `BREAK_GLASS` and `CONTEXT_BUDGET_WARN`: 0 across all 134 telemetry runs, so there is no rubric or prompt-size pressure.
- Semble fallbacks: the 24 contract-test fallbacks are expected. The 9 runtime fallbacks are fixed on this ref.
- Serena probe ok/failed/skipped: 0/0/0, with no rollout masking.
- `tests/test_ci_budget_watch.py` failures (52093485704, 52099263976) are specific to PR #12147. CI working as intended.

## AI Memory Health

- **Retrieves:** 14 unique sampled runs. 13 had `records_selected > 0`, a **93% hit rate**. The miss is 52014474983 (tele-funtoken AI Review, 307 tokens, 0 hits).
- **Keyword method:** `llm` 10, `plain` 4, `none` 0.
- **Estimated tokens:** 15,356 in total, about 1,097 per retrieve. Review and resolver runs sit around 1,380–1,400 per retrieve; consumer implement runs are 56–454. `token_budget` is not in the collector summary, so the share of budget used is unknown.
- **Latency:** 31–35 s per retrieve (see S2).
- **Fail-open:** 20 entries, all `force-tick-get`/`force-tick-put` in validate (see R2). There are no `enabled:false` and no `unavailable` entries.
- **Push retries:** `push_retries_max=3` in 52100511319, 52087200655, 52085673790 and 52081983537. Across 8 runs there were 23 retries, all `non_fast_forward`. This is ordinary contention on the shared memory branch, and every push eventually landed.

Recommendation: see R2 (force-tick `clone_detail`) and S2 (select-duration split).

Finding check: recurring — the R2 cross-reference above (prior 12-23-3 R2 applied, fail-open persists).

## GH API Call Audit

| Workflow / run | calls_in_job | Top step hot-spot | remaining |
|---|---|---|---|
| coding-workflows poller 52108624385 | 273 | `process_tracking:195`, `merge_train_release:58` | 4,759 |
| coding-workflows sweep 52108951525 | 136 | `sweep_final_ci:104`, `sweep_enumerate:16` | 4,853 |
| tele-funtoken poller 52107526000 | 62 | `process_tracking:45` | 4,828 |
| fun-token poller 52107605602 | 58 | `process_tracking:41` | 3,583 |
| binance poller 52107533705 | 47 | `standalone_stall_recovery:17` | 4,955 |
| mongo/bitsafe/fbc pollers | 41–42 | `standalone_stall_recovery:16` | 4,813–4,830 |

No HTTP 429 or secondary rate-limit events appear in any summary. Every token ends the job above `POLL_OPTIONAL_PAT_FLOOR=1500`.

**G1: attribute the sweep's 104 `sweep_final_ci` calls by pass.**
- **Evidence:** 52108951525 logged `AUTOFIX_SWEEP_END dispatched=0 ... candidates=28 skipped_merge_lease_wait=21`. The final-CI step still made 104 of the job's 136 calls.
- **Root cause:** `scripts/review_final_ci_sweep.sh` runs two capped passes:
  - the no-run pass: status read plus ensure, at most 10 heads;
  - the base-sync pass: about 7 reads per head, at most 10 heads (header lines 24–31 and 103–113).
  
  Its two summaries, `REVIEW_FINAL_CI_SWEEP outcome=done` (line 658) and `REVIEW_FINAL_CI_SWEEP_BASE_SYNC outcome=done` (line 742), report `checked=` but not calls, so we cannot tell whether merge-lease-waiting heads spend the base-sync reads (inference).
- **Exact change:** add `api_calls=<delta>` to both summary lines, taken from the existing `gh-call-counter` (read the counter before and after each pass).
- **Estimated reduction:** if lease-waiting heads are confirmed in the base-sync pass, skipping them first could save up to about 70 calls per tick (inference).
- **Rate-limit risk reduction:** low today; there is plenty of headroom.

Finding check: new — no prior verdict on final-CI sweep pass attribution; the summaries on this ref carry no call count.

The poller's `process_tracking` burst of 195 calls is already decided: `POLL_TICK_SUMMARY` / O2 was rejected at report line 2551, so it is not raised. The `GH_API_RETRY outcome=permanent status=404` on `git/ref/tags/promote-cycle-frozen` (52107741228, 52107534720) is the expected not-frozen probe.

## Prompt Cache & Memory System

- **Cache hit rates:** window `cache_hit_rate` is 0.886 (OpenRouter usage-available, coverage 1.0). `claude_cache_hit_rate` is 0.926 (124.7M cache-read against 9.94M cache-write tokens). By family: plan 0.910, implement 0.948, validate 0.908, review_autofix 0.925. Clarify is lowest at 0.852 (52107879795: 206K writes against 1.19M reads).
- **Outliers:** two review rounds whose reviewer-findings record is `unavailable` with `reason=consolidator_missing`:
  - 52096693237: PR 12252, round 2, 12 Claude calls, cache hit 0.78, 2,248,138 write tokens, $17.15 (the most expensive single run in the window);
  - 52081983537: PR 12235, round 4, cache hit 0.575 / Claude 0.663, 640,677 writes against 1,259,141 reads.
  
  Counted runs in the same window run at 0.83–0.95.

**P1: record which consolidator warning made the findings unavailable.**
- **Evidence:** 2 of 6 review runs with findings lines report `consolidator_missing` (8 unavailable lines), and they are the two worst-cache review runs.
- **Root cause:** `compute_reviewer_findings` in `scripts/review_findings_record.py` (lines 680–690) collapses six distinct warnings into one reason: `issues_file_missing`, `issues_file_no_blocks`, `issues_file_refused`, `issues_file_oversized`, `consolidator_parse_failed`, `issues_truncated`. So a parse failure, a refused file and a truncation look the same.
- **Exact change:** set `result["detail"] = ",".join(sorted(missing_warnings))`. The value can only contain tokens from that fixed set. Emit it on the `REVIEWER_FINDINGS outcome=unavailable` line as `detail=`.
- **Estimated impact:** shows whether consolidator failure is what drives the extra editor calls and the 2.25M-token cache rewrite. Fixing that cause could save about $10 per affected round (inference from the $17.15 against $4–7 for counted rounds).
- **Risk:** low (fixed token set).

Finding check: new — no prior verdict for `consolidator_missing` detail in the processing report; current code returns only the collapsed reason.

No `CONTEXT_BUDGET_WARN` pressure was seen (count 0). Prompt-cache layout and instrumentation were decided earlier (report lines 874 and 2287) and are not raised.

## Orchestrator Health

- **Force-tick path is broken in validate** (R2). After each validate run the orchestrator moves on only at the next poller tick.
- **Validate result flips between pass and fail** on the same tracking issue:
  - [tracking:7102]: fail 51983622593, pass 51999357662, fail 52016123106, pass 52031204732 and 52044082317;
  - [tracking:7093]: fail 51991085783, pass 52003672351, fail 52018964267, pass 52028845684.
  
  Each cycle costs about an hour (`self_heal_attempt 0/2`, `fix_issues=1`). This could be a nondeterministic validation or a fix-and-revalidate cycle (inference). S1's phase split is the prerequisite for telling which. The "validate `needs_fixes` gating" idea was decided earlier (report line 2527).
- **Release backlog:** `AUTO_RELEASE_PENDING_FIXES count=57` (52109157022). Every consumer poller runs `SCRIPT_REF 6f34b6c` (v1.50.0), so fixes such as PR 12077 have not reached consumers. Promotion is an operational action that was decided earlier (report line 2520).
- **Merge lease:** in 52108951525, 21 of 28 sweep candidates were in `merge_lease_wait` and PR 12170 sits in `FINAL_CI_MERGE_RESUME outcome=waiting reason=required_checks_timeout` on a failing `lint`.
- **Indicators to track:**
  - `RESOLVER_TERMINAL prov_reason=prepush_retry` count per head (target ≤ 2);
  - force-tick `fail_open` per validate (target 0);
  - `skipped_merge_lease_wait / candidates` in the sweep;
  - `AUTO_RELEASE_PENDING_FIXES count`.

Recommendations: R1 and R2 above.

Finding check: recurring — the R1 cross-reference (prior same-head guard already-implemented at report line 1533, loop observed again).

## Pipeline Flow Bottlenecks

| Stage | Dominant overhead | Evidence |
|---|---|---|
| clarify / plan | compute + queue | plan 52107066848: 694 s total, ~85 s runner wait (`ubuntu-latest` busy), ~10 min plan step |
| implement | queue + guard failures | runner wait p50 108 s; 2 preflight-guard failures (R3) |
| review/autofix | **retry** (resolver loop) + compute | 12,136 s of failed runs on PR #12155; p95 2,795.8 s; runner wait p50 81 s |
| CI | compute | orchestrate-poll unit-test shards 1,395–1,619 s; slowest CI run 52083114194 took 7,199 s |
| validate | **compute** (non-model) | p50 3,768 s, model time ≤ 86 s |
| merge | merge/conflict queue | 21 of 28 sweep candidates in `merge_lease_wait` |

Ordered by end-to-end impact:
1. R1, which removes the retry loop: about 9,600 s per looping head.
2. S1, which attributes about 4,000 s per validate.
3. R2, which restores event-driven advance after validate.

Runner queueing (cancel_on_pr_close p50 112 s, p95 138 s) and CI re-sharding were decided earlier and are not raised.

Finding check: reopened — the S1 cross-reference (prior S2 rejected at report line 2495, answered with measured evidence that the single 4,549 s step cannot be split).

## Per-Repo Breakdown

### shubhodeep1/coding-workflows (truncated: 1,000 runs listed)
- **Bottlenecks:** CI runs up to 7,199 s (52083114194), with orchestrate-poll unit-test shards as the slowest step. Review/autofix p95 2,149.8 s for the repo.
- **Failures:** 4 resolver `prepush_retry` failures on PR #12155. Two PR-specific `test_ci_budget_watch.py` failures (PR #12147). 52083271160 failed "Verify the final-CI merge ref is current".
- **Cost:** $86.55 Claude plus 24.6M OpenRouter tokens.
- **Actions:**
  1. R1, park same-head `prepush_retry`.
     Finding check: recurring — prior same-head guard already-implemented (report line 1533); 4 runs on head `b8966f190ac2`.
  2. P1, `consolidator_missing` detail.
     Finding check: new — no prior verdict; 52096693237 and 52081983537 affected.
  3. G1, sweep pass call attribution.
     Finding check: new — 52108951525 `sweep_final_ci:104`, no prior verdict.

### shubhodeep1/tele-funtoken-msg-scoring (truncated: 1,000 runs listed)
- **Bottlenecks:** validate p50 about 1 h. The poller is long (52107526000: 1,006 s).
- **Failures:** 4 validate `needs_fixes` failures. 52045672010 failed "Verify head-gate helper identity" (logs not selected).
- **Cost:** $18.61 Claude. Highest single run: 52014474983 at $15.94.
- **Actions:**
  1. S1, validate phase split.
     Finding check: reopened — prior S2 rejected (report line 2495); 4,549 s step against 86 s of model time.
  2. R2, force-tick `clone_detail`.
     Finding check: recurring — 12-23-3 R2 applied; `clone_failed` ×4 in 52028845684.
  3. S2, retrieve select-duration split.
     Finding check: new — M1 applied without the select field in the collector.

### shubhodeep1/fun-token-multi-chain
- **Failures:** implement 52054519932 failed at "Run Codex implementation" with 9 Semble `binary-unavailable` fallbacks (`target=overflow`), already fixed on this ref. Services, Frontend and dependency-audit CI install failures at 11:53 are consumer-owned.
- **Cost:** $3.97.
- **Actions:** none beyond the cross-repo items. The overflow fallback is dropped as already fixed on this ref.
  Finding check: new — R3's preflight-reason token also classifies future consumer implement guard failures (no prior verdict).

### shubhodeep1/mongo-explorer
- **Failures:** implement 52055742939 at the preflight guard. 12 zero-second tier1 runs are consumer-owned and were decided earlier.
- **Actions:**
  1. R3, `IMPLEMENT_PREFLIGHT_GUARD reason=`.
     Finding check: new — no prior verdict; 52055742939 failed with no reason token.

### shubhodeep1/fbc_shutdown
- **Failures:** implement 52055542720 at the preflight guard, 2 Qodo failures, and 12 zero-second tier1 runs (consumer-owned).
- **Actions:**
  1. R3.
     Finding check: new — 52055542720 failed with no reason token; no prior verdict.

### shubhodeep1/bitsafe.io
- **Failures:** security audit 52054308197 at "Resolve audit target", and 2 consumer CI "Run test" failures.
- **Actions:**
  1. R4, split the target-resolution reasons.
     Finding check: new — no prior verdict; combined error at `security-audit.yml` lines 271–276.

### shubhodeep1/multi-user-ai-agent
- **Failures:** 4 npm Audit Gate and 2 Finalize Project 26 "Verify Phase 3 parity" failures. Both are consumer-owned and were decided earlier.
- **Actions:** none in this repository's scope (dropped as previously decided).

### shubhodeep1/binance-blessings
- **Health:** 0 failures in 601 runs. The poller's top hot-spot is `standalone_stall_recovery:17`, with no rate-limit pressure (remaining 4,955).
- **Actions:** none.

## Metrics Appendix

**Run outcomes**

| Repo | Runs | Success | Failure | Fail rate | p50 s | p95 s |
|---|---|---|---|---|---|---|
| coding-workflows* | 1,000 | 339 | 8 | 0.8% | 2 | 2,149.8 |
| tele-funtoken-msg-scoring* | 1,000 | 438 | 5 | 0.5% | 10 | 1,497.3 |
| binance-blessings | 601 | 348 | 0 | 0.0% | 20 | 1,194 |
| fun-token-multi-chain | 408 | 263 | 5 | 1.2% | 110 | 1,030.1 |
| bitsafe.io | 360 | 264 | 3 | 0.8% | 139 | 452.4 |
| multi-user-ai-agent | 353 | 260 | 7 | 2.0% | 129 | 843 |
| fbc_shutdown | 314 | 253 | 15 | 4.8% | 135 | 295.7 |
| mongo-explorer | 313 | 247 | 13 | 4.2% | 134 | 339.2 |
| **All** | **4,349** | **2,412** | **56** | **1.3%** | **22** | **1,156** |

\*truncated by the page limit.

**Cost and cache (sampled runs with telemetry: 134)**

| Metric | Value |
|---|---|
| Claude calls / turns | 70 / 1,138 |
| Claude cost | $110.15 |
| Claude input / output tokens | 1,810 / 826,969 |
| Claude cache read / write | 124,744,725 / 9,941,607 |
| `claude_cache_hit_rate` | 0.926 |
| OpenRouter calls | 25 (usage unavailable: 0) |
| OpenRouter prompt / completion / total | 2,555,670 / 311,718 / 47,196,033 |
| OpenRouter cache read / write | 41,541,252 / 2,787,536 |
| `cache_hit_rate` (coverage) | 0.886 (1.0) |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` | 48,000 / 5,319,980 |
| `break_glass_count` / `context_budget_warn_count` | 0 / 0 |
| Codex calls | 0 |

**Semble / Serena / MCP**

| Metric | Value |
|---|---|
| Semble queries / logged bytes / sources | 12 / 408,772 / 73 |
| Semble `static_dup_bytes_total` | 0 |
| Semble bootstraps / failed / unused / total ms | 12 / 0 / 0 / 457,893 |
| Semble fallbacks (contract-test / runtime) | 33 (24 / 9; runtime reason `binary-unavailable`, target `overflow`) |
| Serena queries / response bytes / tool calls | 0 / 0 / 0 |
| Serena fallbacks | 4 (`disabled`) |
| Serena probe_ok / probe_failed / probe_skipped | 0 / 0 / 0 |
| Other MCP servers observed | none |

**GH API (from log summaries)**

| Run | calls | paginated | remaining |
|---|---|---|---|
| 52108624385 poller (coding-workflows) | 273 | 23 | 4,759 |
| 52108951525 sweep | 136 | 33 | 4,853 |
| Consumer pollers (8 runs) | 20–62 | 3–6 | 3,583–4,955 |

No 429s observed.

**AI memory (14 sampled retrieves):** hit 93%; llm 10 / plain 4; average 1,097 estimated tokens; duration 31–35 s; 20 fail-open entries (all force-tick in validate); 23 `non_fast_forward` push retries (max 3 per run).

**Reviewer findings (4 counted runs, 2 unavailable)**

| Reviewer | Raised | Lone | Lone accepted / rejected |
|---|---|---|---|
| anthropic/claude-opus-5.5 | 18 | 0 | 0 / 0 |
| anthropic/claude-sonnet-5.5 | 20 | 1 | 1 / 0 |
| openai/gpt-6-luna | 19 | 2 | 0 / 2 |
| z-ai/glm-5.3-flash | 21 | 1 | 1 / 0 |

**Findings check**

| Status | Count |
|---|---|
| new | 5 (R3, R4, S2, P1, G1) |
| recurring | 2 (R1/C1, R2) |
| reopened | 1 (S1) |
| unverified | 0 |
| dropped: already fixed on this ref | 1 (Semble `target=overflow` runtime fallbacks, PR 12077) |
| dropped: previously decided | 8 (tier1 consumer zero-second runs; consumer npm/dependency audit and Finalize Project 26; CI runner queue and re-sharding; Semble bootstrap/index cache; poller `SEMBLE_AVAILABLE=false`; issue-comment fan-out skipped runs; auto-heal reconcile starvation; promote/stable lag as an operational action) |

**Data gaps**
- The run-logs directory `/home/runner/work/_temp/workflow-log-output` was absent, so no step-level log was read and every claim rests on `analysis_context.json` plus the current code.
- coding-workflows and tele-funtoken-msg-scoring hit the 1,000-run page limit.
- The success sample rate is 0.07.
- `token_budget` is not in the memory summary.
- The `RESOLVER_PROVENANCE_COMBINED_PRIOR` values for PR #12155 are not visible; R1(a) collects them.
- The processing report was readable.

<!-- reviewer-findings-table v1 -->
## Reviewer Findings

Counts come from REVIEWER_FINDINGS lines in 6 of 467 review runs in the window; lines are read only from the capped sample of run logs this analysis downloaded, which favours failed and slow runs, so this is a sample, not every review run; 'lone' depends on the consolidator's merge of duplicate findings; runs reporting outcome=unavailable: 2.

Percentages (of lone findings) are shown only for reviewers with at least 20 lone findings in the window; below that, only the counts are shown.

| Reviewer | Runs | Findings raised | Lone | Lone rejected | Lone accepted |
|---|---|---|---|---|---|
| `anthropic/claude-opus-5.5` | 4 | 18 | 0 | 0 | 0 |
| `anthropic/claude-sonnet-5.5` | 4 | 20 | 1 | 0 | 1 |
| `openai/gpt-6-luna` | 4 | 19 | 2 | 2 | 0 |
| `z-ai/glm-5.3-flash` | 4 | 21 | 1 | 0 | 1 |
