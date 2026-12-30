<!-- workflow-log-analysis: window_start=2026-12-08T03:47:49Z window_end=2026-12-08T14:38:39Z run=48081102517 -->
## Executive Summary

- **Data gaps (read first).** shubhodeep1/coding-workflows is **truncated**: it hit the 1,000-run page limit (`coverage.repositories_truncated`), so only part of its runs are listed. No repository failed. The run-logs directory `/home/runner/work/_temp/workflow-log-output` does not exist in this sandbox, so I could not read any deep-dive log. The log archive for fun-token-multi-chain run 48070565880 failed to download (`stream error … CANCEL`). Everything below comes from `analysis_context.json` run rows, `log_summary` fields and the current repository code. Confidence: high.
- **Reliability 1 (recurring): a fix merged on main has not reached consumers.** In 4 consumer repos, the scheduled close cleanup still sends the empty `repository{}` GraphQL query and retries it 5 times. Runs: mongo-explorer 48081835709, multi-user-ai-agent 48081618762, bitsafe.io 48081564605, fbc_shutdown 48081389052, all with `SCRIPT_REF d13f098…` (v1.47.9). Both fixes are already on main: the empty-batch guard (`cancel_on_pr_close.yml:254`, `:274`) and the permanent GraphQL error classification (`gh_helpers.sh:2335`). Their changelog fragments are still unassembled in `changelog.d/`. Estimated impact: about 5 wasted GraphQL calls and about 30 s of backoff per tick per affected repo, roughly 480 calls a day (inference). Confidence: high on the behaviour, medium on why stable has not advanced.
- **Reliability 2 (reopened): review failures cannot be classified.** 13 review_autofix runs failed at `review / codex-agent` › `Run reviewer models`, across 5 repos, totalling 33,380 s of runtime. Two of them had already spent $3.10 on Claude (48059353131 $1.74, 48068301486 $1.37). The reviewer already logs `REVIEWER_ATTEMPT_RESULT … failure_class=` (`review_run_reviewers.sh:4406`), but the collector never parses it. Confidence: high on the gap.
- **Speed 1: account runner-queue saturation dominates wall time.** p50/p95 runner wait: security_dependency_audit 2,449/3,393 s, ci 687/6,325 s, review_autofix 132/1,951 s. Scheduled consumer jobs that do 1–12 s of work waited 9.5–16 min between 14:20 and 14:40. The safest slot reduction is to fold the consumer `security-hold-sweep` job into `provider-outage-resume`, which saves up to 24 jobs a day per enabled consumer. Confidence: medium.
- **Reliability 4: failure log slots go to repeat failures.** Error deep-dives are picked purely by recency (`collect_workflow_logs.py:1814`, `:1851`). 6 of the 15 failure slots went to identical Copilot reviewer failures, while 11 of the 13 review_autofix failures and 11 of the 12 dependency-audit failures got no log. Deduping by failure signature would roughly double the distinct failures with evidence. Confidence: high.
- **AI Memory (recurring): collected telemetry is dropped before analysis.** `_normalized_run_view` (`analyze_workflow_logs.py:228-264`) still does not copy `ai_memory` or `resolver_terminal`, so memory health is blank again in this window. Confidence: high.

## Speed Optimizations

**S1. Fold `security-hold-sweep` into `provider-outage-resume` in the consumer `ai-review.yml` (critical-path relief for the shared runner pool; micro win per run)**
- **Evidence:**
  - Scheduled AI Review ticks queued far longer than they worked:
    - fun-token-multi-chain 48080283389: about 16 min wait.
    - multi-user-ai-agent 48080849890: 13.5 min.
    - fbc_shutdown 48080841530: 12.7 min, step about 3 s.
    - tele-funtoken 48080247870: 12m43s, about 7 s of work.
    - binance-blessings 48080601484: 9.5 min, step 0.6 s.
  - mongo-explorer 48080575581: `security-hold-sweep` waited another **2m05s** for a second runner after the probe job, then worked 4.3 s.
- **Root cause:** `workflow-templates/ai-review.yml:97-196` runs two sequential jobs (`needs: provider-outage-resume`) with identical `permissions:` blocks (`actions: write, contents: read, pull-requests: read, issues: write`). Both check out `coding-workflows@stable`.
- **Exact change:**
  - Move the sweep's run step into `provider-outage-resume` and reuse its checkout.
  - Widen the job-level `if:` so the sweep still runs when the outage probe is disabled.
  - Secrets stay step-scoped, as they are today.
  - Update the tests that cite the job id: `tests/test_review_security_hold_sweep.py:97,344,352`, `tests/test_review_autofix_provider_outage_contract.py:166` and `tests/test_update_workflows_guardrails.py:394`.
  ```yaml
  provider-outage-resume:
    if: ${{ github.event_name == 'schedule' && (vars.PROVIDER_OUTAGE_RESUME_ENABLED != 'false' || vars.SINGLE_ISSUE_SECURITY_PASS_ENABLED == 'true') }}
    # permissions / concurrency / outputs unchanged
    steps:
      - name: Check out trusted provider-outage support   # unchanged
      - name: Provider outage probe and resume
        id: provider_outage
        if: vars.PROVIDER_OUTAGE_RESUME_ENABLED != 'false'
        # env/run unchanged
      - name: Re-dispatch stale security holds
        if: vars.SINGLE_ISSUE_SECURITY_PASS_ENABLED == 'true' && steps.provider_outage.outputs.paused != 'true'
        env:   # copied verbatim from the former security-hold-sweep job
          GH_TOKEN: ${{ github.token }}
          SECURITY_HOLD_FINDING_AUTHOR_TOKEN: ${{ secrets.GH_PAT }}
          SECURITY_HOLD_SWEEP_TOKEN_MODE: actions_token
          # ...
        run: PYTHONDONTWRITEBYTECODE=1 python3 .provider-outage-support/scripts/review_security_hold_sweep.py
  ```
- **Estimated savings:**
  - One runner job and one queue wait per tick in each consumer with `SINGLE_ISSUE_SECURITY_PASS_ENABLED=true`, i.e. 24 jobs a day per such repo.
  - 2–3 min of latency per tick where the second job queues (as in 48080575581).
  - Jobs per scheduled event go from 3 to 2 (non-retryable-backfill stays separate because of its OIDC identity).
- **Risk:** low to medium.
  - The 2026-11-27 doc's isolation reason (`github.token` scoping) no longer applies: both jobs already hold the same job-token permissions, and `GH_PAT` is step env in both.
  - A sweep failure now marks the combined job failed. The `paused` output is still set before the sweep runs.
  - Rollback: restore the job.
- Finding check: new — no verdict in `analysis/recommendation-processing-report.md`. The same change was proposed as S2 in `analysis/workflow-optimization-2026-12-04-2.md`, which has not been processed yet.

**S2. Trial a lower `CI_SYSTEM_PYTHON_MAX_PARALLEL` (critical path for review/poll, small cost to full CI)**
- **Evidence:**
  - ci runner wait p50 687 s / p95 6,325 s (15 runs).
  - CI wall times far exceed any job timeout (every job is at most 30 min): 48047409545 `CI [pr:10911] [delta]` took 12,278 s, 48040856399 10,099 s, 48025209333 9,519 s, 48043712216 8,804 s.
  - review_autofix runner wait p95 1,951 s.
- **Root cause (inference):** account-wide concurrency saturation (§26). The `tests-system-python` matrix still takes up to 16 slots per full run (`ci.yml:3351`).
- **Exact change:** set the repo variable `CI_SYSTEM_PYTHON_MAX_PARALLEL=12` for 48 h. Compare `runner_wait_seconds_max` / `_sum` for review_autofix and orchestrate_poll against this window, then keep or revert. No code change.
- **Estimated savings:** if the review runner-wait p95 drops by about 25%, roughly 8 min per affected review run (inference). Full CI runs may gain one extra shard wave of +5–10 min, but they are queue-bound already.
- **Risk:** low. It is a variable flip and reversible, and per-leg timeouts are unaffected.
- Finding check: new — no prior verdict on the cap value. Proposed as S1 in the unprocessed `workflow-optimization-2026-12-04-2.md`. "Runner-queue logging" (report line 1856) is a different change.

## Cost Optimizations

**C1. Stop paying for review runs that later fail in `Run reviewer models` (depends on R2)**
- **Evidence:**
  - Of the 6 runs with Claude telemetry ($21.88 total), the two failed runs spent $3.10 (14%): tele-funtoken 48059353131 ($1.74, 992,723 cache-read tokens) and binance-blessings 48068301486 ($1.37).
  - Failed tele run 47984313394 ran 6,941 s with `claude_calls=0`, after one Semble query (35,090 B).
  - Across 13 failures in 5 repos, 33,380 s of runner time produced no review.
- **Root cause:** unknown, because the failure class is never surfaced (see R2). Without it, a deterministic class such as `provider_request_invalid` or `empty_structured_output` cannot be routed to the existing non-retryable path. Repeat attempts on the same head pay the prompt cost again.
- **Exact change:** apply R2 first. Then, for classes R2 shows to be deterministic, route through the existing non-retryable backfill or fingerprint path. That routing is not specified here.
- **Estimated savings:** if half the failures are deterministic repeats, about $1.5–3 per 10 h window from the sampled telemetry. Coverage is only 6 Claude-bearing runs out of 365 review runs, so the true figure is likely larger (inference).
- **Quality risk:** none for the collector step.
- Finding check: reopened — see R2 (report line 1574 rejected collector-side work as "measurement-only … with no failure behind it"; this window has 13 unexplained failures and $3.10 of observed spend behind it).

**Semble / Serena / budget assessment (no change recommended):**
- **Semble:**
  - 7 `SEMBLE_QUERY` calls returned 289,754 B (41.4 KB each) and 55 sources (7.9 per query).
  - `static_dup_bytes_total=0` and `echo_lines_dropped=0`.
  - 7 bootstraps took 148,230 ms in total (21.2 s each), with 0 failed, 0 unused and 0 runtime fallbacks.
  - At about 4 B/token, roughly 10k tokens per query against about 115k OpenRouter prompt tokens per call (inference). That is a small, non-duplicated addition, so it is reducing exploration rather than adding noise.
  - Restoring a cached index stays rejected on §6 grounds (report lines 2297, 2327).
- **Serena:** 0 queries, 0 fallbacks and 0 probes, so there is no signal.
- **Budget:** `context_budget_warn_count=0` and `break_glass_count=0` in every run, so there is no prompt-size pressure. `retries=0` on every row.

## Reliability Improvements

**R1. Consumers still run the pre-fix close cleanup: promote stable and make the consumer ref visible (recurring)**
- **Failure evidence:**
  - Affected runs: mongo-explorer 48081835709, multi-user-ai-agent 48081618762, bitsafe.io 48081564605, fbc_shutdown 48081389052.
  - Every one logged `gh command failed after 5 attempts: gh api graphql (flags: -f)` with backoff of 8 s, then 16 s, and then "Field must have selections (field 'repository' …)" and "Variable $owner is declared … but not used".
  - The runs then warned "could not resolve PR-state batch 1" and dropped 694 B of stdout.
  - All of them ran `cancel_on_pr_close.yml@d13f098…`.
- **Root cause category:** release lag, not code. On this ref:
  - `_cpr_fetch_pr_state_batches` returns before any GraphQL call when no numeric PR is present (`cancel_on_pr_close.yml:254-257`), and skips empty batches (`:274`).
  - `_is_gh_permanent_failure` treats both error strings as permanent (`scripts/gh_helpers.sh:2335`).
  - Their fragments, `changelog.d/wfopt-2026-11-28-2-cancel-empty-pr-batch.md` and `…-graphql-permanent-errors.md`, are still unassembled. That is consistent with stable (v1.47.9) predating them (inference).
- **Exact fix:**
  1. Read the latest `PROMOTE_CYCLE_SKIPPED reason=` / `PROMOTE_CYCLE_FAILED reason=` (`scripts/promote_main_cycle.sh:457,466`) and `PROMOTE_SKIPPED reason=` (`promote-main-to-stable.yml:317,325`) lines, and clear whatever blocker they name.
  2. Diagnostic addition, with no new API calls: have the collector record the consumer's script ref from the env dump it already downloads, and have the analyzer carry it, so that reports can say "fixed on main, consumer on an older ref":
  ```python
  # scripts/collect_workflow_logs.py (log parse)
  SCRIPT_REF_LINE = re.compile(r"\bSCRIPT_REF:\s*([0-9a-f]{40})\b")
  # first match -> row["script_ref"]
  # scripts/analyze_workflow_logs.py::_normalized_run_view
  ref = run.get("script_ref")
  if isinstance(ref, str) and re.fullmatch(r"[0-9a-f]{40}", ref):
      view["script_ref"] = ref
  ```
- **Expected impact:** removes about 5 failed GraphQL calls, about 30 s and one false warning per tick in each affected consumer. The empty batch means there were no PR-linked runs to cancel, so no cancellations were missed. Future recurrences of merged fixes become attributable.
- **Fail-open:** a missing ref leaves the field out.
- Finding check: recurring — R2 and G1 of 11-28-2 were recorded `applied` (report lines 2304, 2309) and Reliability 1 of 12-02-2 `already-implemented` (line 2330). This window still shows the exact pre-fix behaviour in 4 consumers on `d13f098`.

**R2. Parse `REVIEWER_ATTEMPT_RESULT` into run rows (reopened)**
- **Failure evidence:** 13 review_autofix failures, all at `review / codex-agent` › `Run reviewer models`:
  - tele-funtoken (6): 47984313394, 48033772385, 48059353131, 48006781750, 48038495384, 48033764618
  - fun-token-multi-chain (3): 48039040892, 48043569016, 48024536983
  - binance-blessings (2): 47992629436, 48068301486
  - bitsafe.io (1): 47990613007
  - mongo-explorer (1): 48000494003

  None of them carries a failure class.
- **Root cause category:** an observability gap. `scripts/review_run_reviewers.sh:4406` prints `REVIEWER_ATTEMPT_RESULT pass= slot= attempt= model= exit_code= duration_secs= wd_reason= stall_state= failure_class= output_bytes=`. A grep finds 0 occurrences in `scripts/collect_workflow_logs.py`, and only `ci_cancelled_rerun.py:2275` reads it (for `memory_limit`).
- **Exact fix:** add a line regex in the collector. Store `reviewer_attempts: {"<failure_class>": n, "by_model": {...}}` on the run row, validating values as `[a-z_]+` or model slugs (untrusted log text). Carry the field in `_normalized_run_view`.
- **Expected reliability impact:** every one of these failures becomes classifiable. This is a prerequisite for C1 and for any non-retryable routing.
- **Fail-open:** if the line is missing, the field is omitted.
- Finding check: reopened — report line 1574 rejected "collector-side work" with "no failure behind" it. This window has 13 unexplained failures (33,380 s, $3.10 observed spend). Also proposed in the unprocessed 12-04-2 R2 and 12-08 Reliability 2.

**R3. Emit per-shard completion lines in the CI heal test step**
- **Failure evidence:** coding-workflows CI 48040856399 (10,099 s) and `CI [pr:10932] [delta]` 48040530645 (7,009 s) both failed at `tests-heal-plan-and-validation` › `Workflow failure heal contract and driver tests`, 2 minutes apart.
- **Root cause category:** cannot be told apart from the available telemetry. It could be a test regression, or the step hitting the job's 30-min timeout. The job comments show the heal step at 18m53s of a 30 min budget (`ci.yml:1657-1662`), and say "step timings could not be read" three times (#9045, #10200, #10400). Shard results are printed only after every shard is reaped (`ci.yml:1803-1826`), so a timeout leaves no per-shard evidence.
- **Exact fix:** in the shard subshell (`ci.yml:1793-1799`), print one line as each shard finishes:
  ```bash
  (
    shard_start="$(date +%s)"
    mapfile -t shard_tests < "/tmp/heal_shard_${shard}.txt"
    set +e
    PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q -p no:cacheprovider \
      "${shard_tests[@]}" > "/tmp/heal_shard_${shard}.log" 2>&1
    shard_rc="$?"
    echo "${shard_rc}" > "/tmp/heal_shard_${shard}.rc"
    echo "HEAL_SHARD_DONE shard=${shard} tests=${#shard_tests[@]} rc=${shard_rc} elapsed_s=$(( $(date +%s) - shard_start ))"
  ) &
  ```
  Register the prefix through an `agents.d/<id>-heal-shard-done.md` fragment under "Stable log prefixes (contractual)" (§25).
- **Expected impact:**
  - A missing `HEAL_SHARD_DONE` means a timeout; a line with `rc!=0` means a test failure.
  - Budget-watch gets the per-shard timings it lacked, which is the precondition the comments name before sharding further.
- **Rollback:** delete the echo. Behaviour is unchanged.
- Finding check: new — no prior verdict. `CI_SUBTEST_SLOW` (report line 2298) covers only `tests/test_security_audit_workflow_contract.py`.

**R4. Pick error deep-dives by distinct failure signature, not pure recency**
- **Failure evidence:**
  - `categories["errors"] = error_runs[:max_log_runs]`, where `error_runs = _sort_runs_by_created_desc(...)` (`scripts/collect_workflow_logs.py:1814,1851`).
  - This window's 15 most recent failures include 6 identical Copilot runs (48056791447, 48053752058, 48052420047, 48051757082, 48050242753, 48049920135; same job and step).
  - Meanwhile 11 of the 13 review_autofix failures and 11 of the 12 Dependency Audit failures (the 12th, 48070565880, failed to download) had `log_download_status=not_selected`.
- **Root cause category:** the collector's selection policy.
- **Exact fix:** take one run per `(repository, workflow_family, failure_point.job_name, failure_point.step_name)` first, newest first, with `duration_seconds == 0` rows last. Then fill the remaining slots by recency.
  ```python
  seen, first_pass, rest = set(), [], []
  for run in error_runs:
      fp = run.get("failure_point") or {}
      sig = (run.get("repository"), run.get("workflow_family"), fp.get("job_name"), fp.get("step_name"))
      (rest if sig in seen or _to_int(run.get("duration_seconds"), 0) == 0 else first_pass).append(run)
      seen.add(sig)
  error_runs = first_pass + rest
  ```
- **Expected impact:** in this window, 6 Copilot slots collapse to 1. That frees 5 slots for review_autofix, Dependency Audit and Solana CI signatures, so distinct failures with logs go from about 8 to about 13. There are no new API calls.
- **Fail-open:** this only reorders the selection.
- Finding check: new — no verdict in the processing report. A related zero-second-first proposal is in the unprocessed 12-08 Reliability 1.

**R5. Consumer-local gate failures (no in-repo fix possible)**
- **Evidence:**
  - binance-blessings `Secret Scan` › `gitleaks` › `Scan Git history`: 48059325757, 48068299920, 48055081970 (3 of 24 secret_scan runs, all in binance).
  - fun-token-multi-chain:
    - `Solana OFT CI` › `Install solana/ dependencies`: 47986880114, 47989391304, 47997392759, 48005622588.
    - `CI Reproducible Validation` › `Enforce compile and test success`: 48072201499, 48024535267.
    - `Security CodeQL JS-TS` › `Enforce CodeQL severity gate`: 48072201534, 48024535539.
  - multi-user-ai-agent: `npm Audit Gate` 47991206850 and `Finalize Project 26` › `Verify Phase 3 parity` 47991206776.
  - tele-funtoken: ruff S110/S112 gate 48004921947.
- **Root cause category:** unknown. None of these workflows exist in `workflow-templates/` or `.github/workflows/`.
- **Exact fix:** none from this repository. With R4 in place, the next window should capture one log per signature.
- Finding check: unverified — the consumer repositories' workflow code cannot be read from this checkout, and no deep-dive logs were mounted.

**BREAK_GLASS / CONTEXT_BUDGET_WARN / MCP fallbacks:**
- Both counts are 0 everywhere.
- `SEMBLE_FALLBACK`: 20, all `contract_test`, 4 in each of 5 coding-workflows CI runs: 48047409545, 48040856399, 48025209333, 48043712216, 48036646639. `semble_runtime_fallbacks=0`, so this is healthy test-only fail-open, not a masked broken rollout.
- `SERENA_PROBE`: 0 ok, 0 failed, 0 skipped.

## AI Memory Health

No `AI_MEMORY_TELEMETRY:` lines and no `ai_memory` run-row fields appear in this window. The `log_summary` for fun-token 48080283389 states "no … `AI_MEMORY_TELEMETRY` … lines", and the poll summary 48079928434 says the same for its visible text. As a result, `retrieve` hit rate, `estimated_tokens` against budget, the `keyword_method` mix, and `fail_open: true` / `enabled: false` counts cannot be computed.

**M1. Carry `ai_memory` and `resolver_terminal` through `_normalized_run_view`**
- **Evidence:** `scripts/analyze_workflow_logs.py:228-264` copies `log_summary`, `cost_telemetry`, `reviewer_findings` and the diagnostic status fields, but not `ai_memory` (collected by `_copy_ai_memory`, 11-28-2 M1) or `resolver_terminal`. Even runs whose logs were parsed (for example 48045610546, 47994765140) show no memory field.
- **Exact change:**
  ```python
  for _field in ("ai_memory", "resolver_terminal"):
      _val = run.get(_field)
      if isinstance(_val, (dict, list)) and _val:
          view[_field] = _val  # already bounded/sanitized by the collector
  ```
- **Expected impact:** AI Memory Health and resolver exit classes become reportable from the next window. There are no new API calls.
- Finding check: recurring — 11-28-2 M1 (`runs[].ai_memory`) was recorded `applied` (report line 2308), but this window still delivers no memory data to the analysis. The analyzer drop is also noted in the unprocessed 12-08 Reliability 3.

## GH API Call Audit

| Workflow / step | Pattern | Volume (this window) | Recommendation |
|---|---|---|---|
| Consumer `AI Cancel on PR Close` › `cancel-active-runs` (scheduled) | Malformed empty-batch GraphQL retried 5× with backoff | 4 of 5 summarized consumer ticks: 48081835709, 48081618762, 48081564605, 48081389052. Estimated about 5 × 4 repos × 24 ticks ≈ 480 failed calls a day (inference) | R1 (stable promotion). On main the call is skipped entirely, and the error is now permanent, so it is not retried. |
| Same workflow, merge train | `file_list_fetches=0`, `active_listing_calls=0` | `elapsed_ms` 557–6,788 | Healthy, no change. |
| Collector log downloads | Archive stream cancel | 1 error (48070565880) | No change. The collector records it as `diagnostic_failure_reason`. |
| Collector error deep-dives | Spent on duplicate signatures | 6 of 15 slots on identical Copilot failures | R4. Saves about 5 downloads per window, with better coverage. |

- No HTTP 429 or secondary rate limit appears in any `log_summary`.
- tele-funtoken `AI Auto-Heal Trusted Dispatch` 48080569551 makes one call per source (16 sources at about 0.25–0.3 s each). That workflow and its `AUTO_HEAL_RECONCILE` emitter are not in this repository, so no in-repo batching change is possible.
- The §14 batching registry (`_fetch_candidate_issue_details_graphql`, `_fetch_linked_pr_status_graphql`) has no counter-evidence this window.
- Finding check (cancel cleanup row): recurring — see R1.
- Finding check (deep-dive row): new — see R4.

## Prompt Cache & Memory System

- **Fleet cache rate.** `cache_hit_rate` = 0.717, with coverage 1.0. That is OpenRouter only: 3,694,741 read / (1,153,445 prompt + 3,694,741 read + 304,207 write).
- **Per repo (OpenRouter):** tele-funtoken 0.790, coding-workflows 0.650, fun-token-multi-chain 0.402.
- **fun-token 0.402 is structural, not fragmentation.** 47982865670 made only 2 OpenRouter calls with `or_cache_write_tokens=0`, so the first call cannot hit. Its Claude-side read share is 2,638,187 / (2,638,187 + 577,344) ≈ 0.82.
- **Claude side.** 18 calls, $21.88, 8,440,115 cache read, 2,414,982 cache write, 136 input and 43,765 output tokens. Read share ≈ 0.778.
- **Highest write share:** coding-workflows `AI Review & Autofix [pr:10911]` 48045610546, with 599,516 writes against 853,190 reads over 4 calls ($5.10). The cause (prefix churn versus first-round writes) is not visible without logs.
- **Why no extra cache logging:** prefix bytes are already logged, and extra cache logging was rejected (report line 1574), so it is not raised again.
- **Budget pressure:** `CONTEXT_BUDGET_WARN` = 0, so prompt growth is not eroding cache value.
- **Memory retrieval:** no data reaches the analysis (see M1).
- No new cache recommendation passes the findings check this window.

## Orchestrator Health

- **Poller.** orchestrate_poll ran 363 times: 276 succeeded and 87 were cancelled.
  - The cancelled runs were all `cancelled_before_first_step`, with a runner-wait p50 of 0 s.
  - Examples: 48083572668, 48082487463, 48081205827 (717 s queued) and 48079738992.
  - This is the concurrency group replacing a pending run (dropped; report line 1287).
  - Bitsafe poll 48079928434 queued 12.5 min, and showed `SEMBLE_AVAILABLE=false` with lazy bootstrap.
- **Phase gates.** Most clarify/plan/implement runs ended `skipped` (normal trigger filtering, dropped; report line 1857):
  - clarify: 32 of 227 succeeded, 195 skipped.
  - plan: 27 of 190 succeeded, 163 skipped.
  - implement: 21 of 189 succeeded, 2 failed, 166 skipped.
  - orchestrate_clarify_respond: 2 of 192 succeeded.
- **Implement failures:**
  - coding-workflows 48014479495 (issue 10910) at `Preflight destructive-commit guard`, after 3,059 s.
  - fun-token 48022601715 (issue 1051) at `Run Codex implementation`, after 1,012 s.
  - No logs were available to tell guard-correct from guard-false-positive.
- **Downstream health:**
  - validate: 5 of 5 succeeded. Example 48079931651, which queued 14m20s and staged `SUPPORT_REF source=promote_candidate sha=f40b89e…`.
  - unblock_judge_dispatch: 17 of 17.
  - promote_candidate_follow: 14 of 14.
- **Heal backlog indicator.** tele-funtoken 48080569551 shows `AUTO_HEAL_RECONCILE … listed=16 in_progress=16`, with 15 sources at `reason=human_review`. That is operator-pending work, not a pipeline fault.
- **Indicators to track:**
  - Consumer `script_ref` age versus main (R1).
  - `PROMOTE_CYCLE_SKIPPED reason=` frequency.
  - `AUTO_HEAL_RECONCILE in_progress` with `reason=human_review` count.
  - Poll `cancelled_before_first_step` share (currently 24%).
- No orchestrator recommendation passes the findings check this window.

## Pipeline Flow Bottlenecks

1. **Queueing dominates every phase.**
   - Scheduled consumer jobs: 9.5–16 min of wait for 1–12 s of work, between 14:14 and 14:40.
   - CI: p95 runner wait 6,325 s.
   - review_autofix: p50 job duration 2,150 s, p95 runner wait 1,951 s.
   - Security Dependency Audit: p50 wait 2,449 s.
   - Most of the CI wall time (9,519–12,278 s) is not compute, because no job may exceed 30 min (inference).
   - Fixes ordered by end-to-end impact: S2 (frees slots on the critical review path), then S1 (removes hourly slot demand).
   - Finding check: new — see S1 and S2.
2. **Review/autofix retry overhead.** 13 failed reviews (33,380 s) cannot be told apart, so repeats cannot be suppressed. The fix is R2, then C1 routing.
   - Finding check: reopened — see R2.
3. **CI gate failures on coding-workflows.**
   - Heal shard step failures, 48040856399 and 48040530645, are not attributable as timeout or test failure. The fix is R3.
   - `CI quick` › `Inventory parity (quick)` failed fast (48051738845 at 260 s, 48041743379 at 153 s). The fail-early ordering is already in place (report lines 749–751, 1633), so this is the gate working (dropped: already fixed).
   - Finding check: new — see R3.
4. **Merge/conflict overhead.** No conflict-resolver or `RESOLVER_TERMINAL` data reaches the analysis, because the analyzer drops `resolver_terminal`. The fix is M1.
   - Finding check: recurring — see M1.

## Per-Repo Breakdown

### shubhodeep1/coding-workflows (truncated: page limit reached)
- **Bottlenecks:**
  - CI runs of 7,009–12,278 s (48047409545, 48040856399, 48025209333) with p95 runner wait 6,325 s.
  - Review & Autofix runs of 3,700–7,614 s.
- **Failure modes:**
  - 28 of 28 Copilot reviewer runs failed. This was decided earlier and is dropped.
  - 2 heal-step CI failures.
  - 2 `Inventory parity (quick)` failures.
  - 1 implement destructive-commit guard failure.
- **Cost:** $5.10 for PR 10911 round 3 (48045610546). OpenRouter cache_hit 0.650.
- **Top actions:**
  1. R3 heal shard lines. Finding check: new — no prior verdict; `CI_SUBTEST_SLOW` covers a different test.
  2. S2 `CI_SYSTEM_PYTHON_MAX_PARALLEL=12` trial. Finding check: new — unprocessed 12-04-2 S1.
  3. R4 signature-based deep-dive selection. Finding check: new — no prior verdict.

### shubhodeep1/tele-funtoken-msg-scoring
- **Bottlenecks:** AI Review runs of 3,872–6,941 s. The scheduled tick queued 12m43s (48080247870).
- **Failure modes:** 6 review failures at `Run reviewer models`, and the ruff S110/S112 gate (48004921947).
- **Cost:** $10.08 over 9 Claude calls, the highest of any repo. Largest run 47994765140 at $5.97. OpenRouter cache_hit 0.790.
- **Top actions:**
  1. R2. Finding check: reopened — report line 1574 rejection answered by 6 failures here.
  2. S1. Finding check: new — unprocessed 12-04-2 S2.
  3. M1. Finding check: recurring — M1 applied (line 2308), yet no memory data reaches the analysis.

### shubhodeep1/fun-token-multi-chain
- **Bottlenecks:** Security Dependency Audit runner wait p50 2,449 s. The scheduled AI Review queued about 16 min (48080283389).
- **Failure modes:**
  - 12 of 14 Dependency Audit runs failed (dropped as previously decided, report line 2333).
  - Solana OFT dependency install failed 4 times.
  - CodeQL gate 2, Reproducible CI 2, review 3, implement 1.
- **Cost:** $5.33 (47982865670). OpenRouter cache_hit 0.402, which is structural (see Prompt Cache).
- **Top actions:**
  1. R2. Finding check: reopened — 3 review failures here.
  2. S1. Finding check: new — unprocessed 12-04-2 S2.
  3. R5 consumer gates. Finding check: unverified — consumer workflow code is not readable here.

### shubhodeep1/binance-blessings
- **Bottlenecks:** the scheduled tick queued 9.5 min (48080601484).
- **Failure modes:** 2 review failures (47992629436; 48068301486 at $1.37) and 3 gitleaks failures.
- **Top actions:**
  1. R2. Finding check: reopened — 48068301486 spent $1.37, then failed unclassified.
  2. S1. Finding check: new — unprocessed 12-04-2 S2.
  3. R5 gitleaks. Finding check: unverified — the consumer workflow is not readable.

### shubhodeep1/mongo-explorer
- **Bottlenecks:** `security-hold-sweep` waited a second time for a runner, 2m05s (48080575581). The cancel tick queued about 11 min (48081835709).
- **Failure modes:**
  - 6 zero-second `tier1-*` runs (dropped as previously decided, report line 2306).
  - 1 review failure (48000494003).
- **Top actions:**
  1. R1. Finding check: recurring — the empty-batch guard was applied (line 2304), yet 48081835709 still shows it on `d13f098`.
  2. S1. Finding check: new — unprocessed 12-04-2 S2.
  3. R2. Finding check: reopened — 1 unclassified review failure here.

### shubhodeep1/multi-user-ai-agent
- **Bottlenecks:** cancel tick queued about 13 min (48081618762). AI Review tick queued 13.5 min (48080849890).
- **Failure modes:** npm Audit Gate (47991206850) and Finalize Project 26 parity (47991206776).
- **Top actions:**
  1. R1. Finding check: recurring — line 2304 applied, still seen in 48081618762.
  2. S1. Finding check: new — unprocessed 12-04-2 S2.
  3. R5. Finding check: unverified — the consumer workflow code is not readable.

### shubhodeep1/fbc_shutdown
- **Bottlenecks:** cancel tick queued about 11 min (48081389052). AI Review tick 12.7 min (48080841530).
- **Failure modes:** all 12 failures are zero-second `tier1-*` runs (dropped as previously decided, line 2306).
- **Top actions** (only two pass the check):
  1. R1. Finding check: recurring — line 2304 applied, still seen in 48081389052.
  2. S1. Finding check: new — unprocessed 12-04-2 S2.

### shubhodeep1/bitsafe.io
- **Bottlenecks:** cancel tick queued about 10.6 min (48081564605). Poll queued 12.5 min (48079928434).
- **Failure modes:** 1 review failure, 47990613007 (5,097 s).
- **Top actions:**
  1. R1. Finding check: recurring — line 2304 applied, still seen in 48081564605.
  2. R2. Finding check: reopened — 1 unclassified review failure here.
  3. S1. Finding check: new — unprocessed 12-04-2 S2.

## Metrics Appendix

**Run counts and durations**

| Repository | Runs | Success | Failure | Cancelled | Other / skipped | Fail rate | p50 s | p95 s |
|---|---|---|---|---|---|---|---|---|
| coding-workflows (truncated) | 1,000 | 402 | 33 | 21 | 544 | 3.3% | 9 | 4,158 |
| tele-funtoken-msg-scoring | 863 | 318 | 7 | 34 | 504 | 0.8% | 8 | 2,517 |
| fun-token-multi-chain | 702 | 282 | 24 | 17 | 379 | 3.4% | 9 | 2,849 |
| binance-blessings | 404 | 166 | 5 | 25 | 208 | 1.2% | 10 | 1,789 |
| fbc_shutdown | 97 | 69 | 12 | 3 | 13 | 12.4% | 339 | 2,005 |
| bitsafe.io | 89 | 68 | 1 | 5 | 15 | 1.1% | 668 | 2,339 |
| mongo-explorer | 87 | 66 | 7 | 5 | 9 | 8.0% | 548 | 2,055 |
| multi-user-ai-agent | 80 | 65 | 2 | 5 | 8 | 2.5% | 824 | 2,065 |
| **Total** | **3,322** | **1,436** | **91** | **115** | **1,680** | **2.7%** | **11** | **2,913** |

**Failures by family**

| Family | Failures |
|---|---|
| copilot_pull_request_reviewer | 28 of 28 |
| tier1_* (6 families) | 18 |
| review_autofix | 13 of 365 |
| security_dependency_audit | 12 of 14 |
| ci | 10 of 126 |
| secret_scan | 3 |
| security_codeql | 2 |
| implement | 2 |
| lint_exception_handling, npm_audit_gate, finalize_project_26 | 1 each |

**Runner wait (s)**

| Family | p50 | p95 | Runs |
|---|---|---|---|
| security_dependency_audit | 2,449 | 3,393 | 12 |
| npm_audit_gate | 1,244 | 1,244 | 1 |
| finalize_project_26 | 1,172 | 1,172 | 1 |
| lint_exception_handling | 871 | 871 | 1 |
| ci | 687 | 6,325 | 15 |
| implement | 421 | 842 | 2 |
| secret_scan | 251 | 1,566 | 3 |
| review_autofix | 132 | 1,951 | 18 |
| copilot_pull_request_reviewer | 111 | 324 | 28 |
| security_codeql | 55 | 1,184 | 2 |
| orchestrate_poll | 0 | 0 | 87 |

**Token, cache and review telemetry** (129 runs with log telemetry)

| Metric | Value |
|---|---|
| Claude calls / cost | 18 / $21.883723 |
| Claude input / output / cache write / cache read | 136 / 43,765 / 2,414,982 / 8,440,115 |
| OpenRouter calls (usage available / unavailable) | 10 (10 / 0) |
| OpenRouter prompt / completion / total | 1,153,445 / 30,931 / 5,183,324 |
| OpenRouter cache write / read | 304,207 / 3,694,741 |
| Codex tokens / calls | 0 / 0 |
| `cache_hit_rate` (OpenRouter) / coverage | 0.717092 / 1.0 |
| Claude-side read share (computed) | 0.778 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` | 8,000 / 9,936,600 |
| `break_glass_count` / `context_budget_warn_count` | 0 / 0 |
| Reviewer findings | 4 reviewers over 365 review runs. Only `z-ai/glm-5.3-flash` raised a finding (1 raised, 1 lone, accepted; PR 6149 round 4). `claude-opus-5.5`, `claude-sonnet-5.5` and `gpt-6-luna` raised 0. |

**Semble per run**

| Repo / run | Bytes | Sources | Bootstrap ms |
|---|---|---|---|
| tele 47984313394 | 35,090 | 12 | 26,192 |
| tele 48059353131 | 37,293 | 6 | 19,762 |
| tele 47982483854 | 33,453 | 9 | 27,555 |
| tele 47994765140 | 62,139 | 7 | 22,557 |
| fun-token 47982865670 | 39,765 | 7 | 14,948 |
| binance 48068301486 | 50,926 | 8 | 21,050 |
| coding-workflows 48045610546 | 31,088 | 6 | 16,166 |
| **Total** | **289,754** (7 queries, 41.4 KB each) | **55** | **148,230** (7 bootstraps, 0 failed, 0 unused) |

- `static_dup_bytes_total` = 0 and `echo_lines_dropped` = 0.
- Semble fallbacks: 20 in total, 20 contract-test and 0 runtime.

**Serena and other MCP servers**

| Metric | Value |
|---|---|
| Serena query calls / response bytes / tool calls / ms | 0 / 0 / 0 / 0 |
| Serena fallbacks | 0 |
| Serena per-target availability (`probe_ok` / `probe_failed` / `probe_skipped`) | No targets observed: 0 / 0 / 0 |
| Other MCP servers observed | none |

**GH API summary**

| Signal | Value |
|---|---|
| Failed GraphQL in consumer close cleanup | 5 attempts × 4 observed consumer ticks = 20 calls in the sampled ticks |
| Merge-train listing calls | 0 |
| 429 / secondary rate-limit events | 0 observed |
| Collector log download errors | 1 |

**Findings check**

| Status | Count | Items |
|---|---|---|
| new | 4 | S1, S2, R3, R4 |
| recurring | 2 | R1, M1 |
| reopened | 1 | R2 (C1 shares it) |
| unverified | 1 | R5 |
| dropped: already fixed on this ref | 2 | Semble contract-test/runtime split (`cost_audit.py`); inventory-parity fail-fast ordering |
| dropped: previously decided | 7 | Copilot reviewer failures (lines 548, 2337); fun-token dependency audit (2333); tier1 consumer workflows (2306); skipped-run volume (1857); poll pre-step cancellations (1287); Semble index cache (2297, 2327); runner-queue logging (1856) |

**Data gaps**
- The run-logs directory `/home/runner/work/_temp/workflow-log-output` does not exist in this sandbox, so no step log, `errors/`, `slow/` or `recent/` evidence could be read.
- coding-workflows is truncated at the page limit.
- Claude telemetry covers only 6 of 365 review runs (`success_sample_rate` 0.07).
- `analysis/recommendation-processing-report.md` was readable. Its latest entry is `issue-pr-audit-2026-12-05`. The workflow-optimization docs dated 12-04-2, 12-06, 12-06-2 and 12-08 have no verdicts yet, so findings they share are marked `new` or cite the earlier verdicts.

<!-- reviewer-findings-table v1 -->
## Reviewer Findings

Counts come from REVIEWER_FINDINGS lines in 4 of 365 review runs in the window; lines are read only from the capped sample of run logs this analysis downloaded, which favours failed and slow runs, so this is a sample, not every review run; 'lone' depends on the consolidator's merge of duplicate findings; runs reporting outcome=unavailable: 0.

Percentages (of lone findings) are shown only for reviewers with at least 20 lone findings in the window; below that, only the counts are shown.

| Reviewer | Runs | Findings raised | Lone | Lone rejected | Lone accepted |
|---|---|---|---|---|---|
| `anthropic/claude-opus-5.5` | 1 | 0 | 0 | 0 | 0 |
| `anthropic/claude-sonnet-5.5` | 3 | 0 | 0 | 0 | 0 |
| `openai/gpt-6-luna` | 1 | 0 | 0 | 0 | 0 |
| `z-ai/glm-5.3-flash` | 4 | 1 | 1 | 0 | 1 |
