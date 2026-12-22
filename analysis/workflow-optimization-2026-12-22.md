<!-- workflow-log-analysis: window_start=2026-12-21T18:41:23Z window_end=2026-12-22T00:27:01Z run=50935042725 -->
## Executive Summary

- **Data gaps (read first).** Coverage is complete: `repositories_failed` and `repositories_truncated` are both empty, so all 8 repositories are fully listed. The run-logs directory `/home/runner/work/_temp/workflow-log-output` is not mounted in this sandbox, so no deep-dive log could be read. Step-level evidence comes from `analysis_context.json` rows and their `log_summary` fields, plus the current code on this ref. The processing report was readable, but its newest processed sources are `workflow-optimization-2026-12-11` and `issue-pr-audit-2026-12-12`. The 12-08 and 12-17 to 12-21 reports have no verdicts yet. Confidence: high.
- **R1: almost half the failure log slots went to runs that have no log.** 18 of 33 failures (55%) are 0-second, job-less `tier1_*` runs in mongo-explorer (12) and fbc_shutdown (6). Eight of them were picked for log download and all eight returned HTTP 404. Meanwhile six failures that actually ran got no log:
  - review 50898489978
  - CI 50893699039
  - update-workflows 50898393355
  - npm audit 50898488929
  - tg pool 50890116141 and 50878899877

  The cause is that the collector orders failures by recency alone (`collect_workflow_logs.py:1836-1842`, `:1943-1949`). Sorting job-less 0-second failures last (a stable sort) would give logs to all six and avoid 6 of the 8 wasted API calls in this window. Confidence: high.
- **C1: one heal-intake run cost $17.86, 71% of all Claude spend in this window.** That is run 50932704111: 2 calls, 20 turns, 1,918,394 cache-write tokens and about 482k prompt tokens per turn. A plan turn averaged about 91k. Nothing in the log records how large the heal prompt is, so the cost cannot be traced to a section of the prompt. Logging `WORKFLOW_HEAL prompt_bytes=…` once per run would close that gap. Confidence: medium (one run).
- **R3 / O1: tele-funtoken keeps failing on fixes that are merged on main but not yet released to `@stable`.**
  - `AI TG Group Pool` failed 5 of 5 runs this window, once an hour from 19:18 to 23:18, at `Verify trusted Telegram group pool support`.
  - Three `AI Validate` runs were cancelled at about 185 minutes (11,104–11,105 s), using 33,301 runner slot-seconds.
  - The fix fragments `changelog.d/11620-…` and `11536-…` are still unfolded on this ref. The promote cycle (50933820124) reports the candidate 291 commits ahead of stable `c4f9904`.
  - R3 adds a reason token to the combined tg verify check. O1 logs which merged fixes are still waiting for release.
  - Confidence: high on the failure streak; medium that release lag is the whole cause.
- **R2: fbc_shutdown is one release behind the other consumers.** Its `AI Update Workflows` run 50898393355 failed at `Fetch latest workflow templates from coding-workflows@stable`, a step with no retry and no reason code (`update_workflows.yml:117-127`). Its pollers still run `8ff526dd` (50931174280, 50928338827, 50925822031) while the other five consumers run `c4f9904`. Confidence: medium.
- **R4: two main-branch CI failures can't be traced to a test file.** Both (50900454136, 50893140470) stopped at `Clarify loop guard unit tests`, a step that runs 23 separate test commands (`ci.yml:975-997`). Their log archives downloaded fine, so the earlier "no archive" reason for rejecting this does not apply here. Adding a `failing_test` field in the collector (no `ci.yml` edit) would name the file. Confidence: medium.

## Speed Optimizations

No speed recommendation passes the findings check this window.

**Where the time goes:**
- **CI holds 83.5% of sampled runner slot-seconds** (222,475 of 266,415). The 9 CI runs averaged about 36 jobs each, with runner wait p50 5,131 s and p95 6,109 s. CI wall clock p50 is 7,141,000 ms against a run-duration p50 of 527 s. Queueing, not test compute, dominates (an inference from those two numbers).
- **Validate** used 33,301 slot-seconds in 3 tele-funtoken runs. All three were cancelled at the 185-minute mark: 50873045825, 50884336883 and 50899918964. The fix (#11536, a 150-minute step deadline) is on main and not yet released, so this is handled under O1 rather than as a speed item.
- **tele-funtoken pollers** waited 16 minutes (50928320301) and 11 minutes (50925848162) for a `do-runner` runner, then ran for 18–20 minutes. Four poll ticks were cancelled before their first step after 874–895 s (50881179262, 50900979237, 50915116124, 50889696779), so the 15-minute cadence is coalescing into roughly 30-minute effective ticks (an inference).

**Dropped (previously decided), counted in the Metrics Appendix:**
- CI re-sharding: report line 2004 ("No slow case is named"). This window names no slow case either.
- Per-phase poller timing: report lines 1339, 1430 and 1576 (measurement-only).
- Semble index cache restore: line 2299 (unsafe deserialization).

## Cost Optimizations

**C1. Log how large the heal-intake diagnosis prompt is, so its cache-write cost can be attributed** (largest spend this window)
- **Evidence.** Run 50932704111 is coding-workflows `Workflow Failure Heal Intake` (239 s, `repository_dispatch`, heal issue 7964).
  - It made 2 Claude calls over 20 turns for $17.855418.
  - Tokens: 7,727,364 cache-read and 1,918,394 cache-write, so `claude_cache_hit_rate` was 0.801.
  - Window share: 71.2% of the $25.08 Claude total and 74.4% of all cache-write tokens (2,578,126).
  - Average prompt per turn was about 482k tokens (cache read + write + input over 20 turns). Other families:

    | Family | Prompt tokens per turn | Cost per call |
    |---|---|---|
    | heal intake | ~482k | $8.93 |
    | plan | ~91k | $1.33 |
    | clarify | ~73k | $0.64 |
    | fun-token poller | ~44.5k | $1.15 |
    | clarify_respond | ~41k | $0.50 |

- **Root cause (cannot be attributed yet).** The prompt is assembled in `scripts/workflow_failure_heal_intake.sh:5202-5341`. It concatenates, in order:
  - `unattended_system_instructions.md`
  - the agents file
  - the rendered mode prompt
  - the failure context
  - the lineage, ownership and linked-timeline files
  - failed-run logs, up to `WORKFLOW_HEAL_MAX_RUNS=3` runs × `WORKFLOW_HEAL_MAX_RUN_LOG_BYTES=60000` per job (`:432`, `:442`)

  It then calls the model (`:5383-5391`). No line records the prompt size or the size of each section. `CONTEXT_BUDGET_WARN` did not fire, because about 482k tokens is under 0.7 of a 1M window.

  Two explanations fit the numbers, and the logs cannot separate them (inference): the starting prompt is large, or the agent's read-only file reads grow the context across turns.
- **Exact change.** Add one line right after `} > "${PROMPT_FILE}"` (`:5341`). It reuses the existing `WORKFLOW_HEAL` prefix from `log()` (`:280-283`), so no new log prefix needs registering. It makes zero API calls and does not change the prompt.
  ```bash
  # Refs workflow-optimization-2026-12-22 C1: size of the diagnosis prompt, so a
  # high-cost heal intake can be attributed to its own prompt vs agent tool reads.
  heal_prompt_bytes="$(wc -c < "${PROMPT_FILE}" 2>/dev/null | tr -cd '0-9')"
  heal_logs_bytes=0
  if [ "${SUMMARY_COUNT:-0}" -gt 0 ] 2>/dev/null; then
  	heal_logs_bytes="$(jq -r '.[].log_file' "${SUMMARIES_FILE}" 2>/dev/null | while IFS= read -r heal_lf; do [ -f "${heal_lf}" ] && wc -c < "${heal_lf}"; done | awk '{s+=$1} END {print s+0}')"
  fi
  log "prompt_bytes=${heal_prompt_bytes:-unknown} logs_bytes=${heal_logs_bytes:-unknown} runs=${SUMMARY_COUNT:-0} kind=${SOURCE_KIND:-unknown}"
  ```
  Every new identifier (`heal_prompt_bytes`, `heal_logs_bytes`, `heal_lf`) uses the script's existing `heal_` naming family.
- **Estimated savings.** None directly. The line tells you which lever to pull next (cap the starting prompt, or cap the agent's reads). At about $9 per call, holding heal calls near plan-level context would save roughly $7 per heal intake (inference).
- **Quality risk.** None; the change is log-only. If `wc` or `jq` fails, the line prints `unknown` and the run continues.

Finding check: new — the processing report has no verdict on heal-intake cost or prompt size. The prompt is still assembled at `workflow_failure_heal_intake.sh:5202-5341` with no size line.

**Other cost signals (no change recommended):**
- **Semble.** All activity was in tele-funtoken pollers: 10 queries, 115,810 bytes (about 11.6 KB per query), 20 sources, `static_dup_bytes=0`, `echo_lines_dropped=0`. Semble is not adding duplicate context.
  - Two consecutive pollers logged exactly 46,324 bytes from 4 queries each (50928320301, 50925848162). The same queries are probably returning unchanged content every tick (inference).
  - Bootstrap took 478,080 ms over 5 bootstraps, about 95.6 s each, with 0 failed and 0 unused. That is up from about 53.1 s (12-17) and 79.6 s (12-18).
  - Two bootstraps per poller run means two jobs, because within a job the state file in `semble_helpers.sh:179-200` and `:257-331` already reuses the index.
  - The only faster option, a cross-run index cache, was rejected at line 2299, so this is dropped.
- **Serena.** 0 queries, 0 fallbacks and 0 probes. Inactive.
- **Avoidable reruns.** Only CI 50897931430 (`run_attempt=2`, 1,456 s, success).
- **Budget signals.** `BREAK_GLASS` = 0 and `CONTEXT_BUDGET_WARN` = 0 in every family.

## Reliability Improvements

**R1. Move zero-second, job-less failures to the end of log selection** (largest gain in coverage)
- **Failure evidence.**
  - 18 of 33 failures are 0-second `tier1_*` runs with no job: 6 families × 3 runs, 12 in mongo-explorer and 6 in fbc_shutdown.
  - Eight were picked for download and all returned `gh: Not Found (HTTP 404)`: fbc_shutdown 50934175979, 50934174410, 50934172808, 50934170838, 50934169054 and 50934166851, plus mongo-explorer 50898882718 and 50898879530.
  - Six failures that did run were `not_selected`:

    | Run | Repo | Workflow | Step | Duration |
    |---|---|---|---|---|
    | 50898489978 | multi-user-ai-agent | AI Review | `review / codex-agent` › `Checkout PR head branch` | 362 s |
    | 50893699039 | coding-workflows | CI [pr:11656] [delta] | `tests-main-delta` › `Checkout repository` | 354 s |
    | 50898393355 | fbc_shutdown | AI Update Workflows | template fetch | 171 s |
    | 50898488929 | multi-user-ai-agent | npm Audit Gate | — | 146 s |
    | 50890116141 | tele-funtoken-msg-scoring | AI TG Group Pool | — | 16 s |
    | 50878899877 | tele-funtoken-msg-scoring | AI TG Group Pool | — | 13 s |

  - Run 50898489978 would already have been classified if its log had been read: the step prints `REVIEW_HEAD_CHECKOUT stage=… git_exit_class=…` (`review_autofix_step_checkout_pr_head_branch.sh:15-28`, `:153`).
- **Root cause category.** Log-selection policy. `select_notable_runs_for_logs` (`collect_workflow_logs.py:1836-1842`) and `select_runs_for_log_export_categories` (`:1943-1949`) rank failures only by `_sort_runs_by_created_desc` (`:1781-1790`). The 00:21Z tier1 burst therefore outranks every earlier failure that ran.
- **Exact fix.** Add a stable secondary class using fields already on the row (`duration_seconds`, `failure_point`, and `observed_job_conclusions` from `_normalize_job_conclusions`, `:1068-1077`). Python's `sorted` is stable, so recency order is kept inside each class.
  ```python
  def _is_jobless_zero_second_failure(run: dict[str, Any]) -> bool:
      # Refs workflow-optimization-2026-12-22 R1: a 0-second run with no job has no
      # log archive (HTTP 404); keep it selectable, but behind failures that ran.
      failure_point = run.get("failure_point") if isinstance(run.get("failure_point"), dict) else {}
      return (
          _to_int(run.get("duration_seconds"), 0) <= 0
          and not failure_point.get("job_name")
          and not run.get("observed_job_conclusions")
      )

  # in both selectors, replace the failure ordering with:
  failed_runs = sorted(_sort_runs_by_created_desc([...same filter...]), key=_is_jobless_zero_second_failure)
  ```
  The name `_is_jobless_zero_second_failure` does not exist anywhere in the collector today.
- **Expected impact.** In this window, all 6 failures that ran would have received logs, and 6 of the 8 404 GETs would not have been made. The 12-08 window had the same pattern: 8 of about 15 slots went to 404s.
- **Rollback / fail-open.** The change only reorders runs. If no failure that ran is waiting, job-less runs still take the free slots, so behaviour is unchanged. Reverting is one line in each selector.

Finding check: new — this was raised as 12-08 R1, but `workflow-optimization-2026-12-08.md` is not in the processing report's list of processed sources, so it has no verdict. The related line 1541 ("Rel 4 (zero-second failures): already-implemented — in part") covers how 404s are classified, not how runs are ordered. The ordering cause is still at `collect_workflow_logs.py:1836-1842` and `:1943-1949`.

**R2. Retry the upstream template fetch in `update_workflows.yml` and log why it failed**
- **Failure evidence.**
  - fbc_shutdown `AI Update Workflows` 50898393355 failed at `update / update-wrappers` › `Fetch latest workflow templates from coding-workflows@stable` (171 s, `not_selected`).
  - fbc_shutdown pollers still run `SCRIPT_REF 8ff526dd…` (50931174280, 50928338827, 50925822031). The other five consumers' pollers run `c4f9904…`.
  - The integrity run 50934179168 had to push `auto/restore-managed-workflows` with all 19 managed wrappers listed under `CHANGED`.
  - The same 26-minute span also had CI 50893699039 fail at `Checkout repository` (20:37Z) and review 50898489978 fail at `Checkout PR head branch` (21:03Z). That suggests a transient git-transport blip (inference).
- **Root cause category.** A transient-failure path with no retry and no reason code. The fetch step (`update_workflows.yml:97-152`) runs `upstream_git clone` (`:117-120`), `upstream_git fetch … refs/tags/stable` (`:125`) and `checkout` (`:127`) once each under `set -euo pipefail`. Any network error ends the job with no classification.

  By contrast, the next step already has `reject()` → `failure_reason_code` and `SYNC_MANIFEST outcome=rejected reason=` (`:178-182`), and the review checkout retries 4 times with 2/4/8/16 s backoff (`review_autofix_step_checkout_pr_head_branch.sh:247-273`).
- **Exact fix.**
  - Wrap the clone and the fetch in a 4-attempt loop with 2, 4 and 8 s backoff. Before each clone retry, remove `${TMPDIR}/upstream`; that directory is the step's own fresh `mktemp -d` and holds nothing else.
  - On success, emit `UPDATE_WORKFLOWS_FETCH outcome=ok attempts=<n>`.
  - On final failure, write `failure_reason_code=fetch_<clone|fetch|checkout>` to `$GITHUB_OUTPUT`, then `echo "::error::UPDATE_WORKFLOWS_FETCH outcome=failed stage=<stage> attempts=<n>"` and `exit 1`.
  - Do not add stderr text to the line; tokens only, the same rule as the `REVIEW_HEAD_CHECKOUT` classifier.
  - Register the new prefix in an `agents.d/` fragment under "Stable log prefixes (contractual)" (§25).
- **Expected impact.** A blip of a minute or so no longer strands a consumer on an older release until the integrity restore catches it. A real failure (auth, a missing tag) becomes identifiable from the run row.
- **Rollback / fail-open.** The step stays fail-closed, and the fetched SHA and manifest verification are unchanged. Consumers pin this file by SHA (`:159`), so the change ships with the next release.

Finding check: new — no prior verdict covers fetch retry or classification in this step. The only related verdict, SEC-003 at line 2234, is about the token in the clone URL. The single-attempt calls are still at `update_workflows.yml:117-127`.

**R3. Give each check in `Verify trusted Telegram group pool support` its own reason token**
- **Failure evidence.** tele-funtoken `AI TG Group Pool` failed 5 of 5 runs, hourly, at `model / analyze` › `Verify trusted Telegram group pool support`, each in 12–16 s: 50878899877, 50890116141, 50901424807, 50912800445 and 50923618895. The streak continues the 31-of-31 failures in the 12-21 window, even though tele-funtoken pollers now run `c4f9904` rather than `8ff526dd`.
- **Root cause category.** An unattributable fail-closed check. `tg_group_pool.yml:188-193` prints one `::error::` for three different conditions: SHA format, a checkout HEAD mismatch, and a missing `scripts/tg_group_pool.sh`. Two explanations fit:
  - The #11620 tag-peel fix is not in `c4f9904` (its fragment is still unfolded on this ref).
  - It is in `c4f9904`, and a different check is failing.

  The current line cannot tell these apart.
- **Exact fix.** Split the condition into three `if`/`elif` branches. Each prints `TG_GROUP_POOL_SUPPORT_VERIFY outcome=fail reason=sha_format|head_mismatch|script_missing` before the unchanged `::error::` line and `exit 1`.
- **Expected impact.** The first failing run after a release shows which check broke, so diagnosis no longer depends on recognising a 30-plus-run streak.
- **Rollback / fail-open.** The step stays fail-closed; only the log text changes.

Finding check: new — same as 12-21 R1 and 12-20-2 R2, neither of which has a verdict in the processing report. The combined condition is still at `tg_group_pool.yml:188-193`.

**R4. Name the first failing test file for multi-file CI steps in the collector (no `ci.yml` change)**
- **Failure evidence.**
  - coding-workflows `CI` 50900454136 (10,879 s) and 50893140470 (6,401 s) both failed at `tests-hooks-and-orchestrator` › `Clarify loop guard unit tests`. Both have `log_download_status=success`.
  - That step runs 23 `python3`/`pytest` commands in sequence (`ci.yml:975-997`), so `failure_point.step_name` cannot say which file failed.
  - CI [pr:11653] [delta] 50884739849 (`Run the delta test shard`) has the same gap.
- **Root cause category.** Missing attribution in collector output. `root_failure_class` parses review-autofix `finalize_reason` only (`collect_workflow_logs.py:2217-2264`). It also never reaches the analysis view: `_normalized_run_view` passes through `resolver_terminal` and `validation_summary` (`analyze_workflow_logs.py:263-288`) but not `root_failure_class` or `symptom_step`.
- **Exact fix.**
  - At the two places that already call `_apply_root_failure_class_from_full_logs` on downloaded logs (`:2853`, `:3408`), for `workflow_family == "ci"` failures, scan the log whose step name matches `failure_point.step_name`.
  - Take the first `FAILED (tests/…\.py)` pytest line. If there is none, take the last `File "…/(tests/[A-Za-z0-9_/]+\.py)"` traceback frame.
  - Accept the result only if it matches `^tests/[A-Za-z0-9_/]{1,120}\.py$`, and store it as `failure_point.failing_test`.
  - Pass `failing_test` and `root_failure_class` through `_normalized_run_view`.
  - Fail open to `None` on any error.
- **Expected impact.** Repeated red-main failures like these two become attributable to a test file from the run row. No CI time, API calls or hot workflow files are touched.
- **Rollback / fail-open.** The field is additive and readers that don't know it ignore it.

Finding check: reopened — "CI first-failing-test logging" was rejected at line 2285 (repeated at 2339 and 2403) because "the data gap was the absent log archive" and the change "would edit the hot `ci.yml`". Here both archives downloaded and the failing file is still unattributable, and the fix is collector-only. The `root_failure_class` pass-through gap stands even though line 1377 records the collector part as applied.

**BREAK_GLASS / CONTEXT_BUDGET_WARN.** 0 and 0 in every workflow, so there is no rubric or prompt-size pressure.

**MCP fail-open.**
- Semble had 32 fallbacks, all contract-test lines inside 8 CI runs (4 each, for example 50900454136, 50898643745, 50875702135). These are healthy synthetic events, and the split is already implemented (lines 1840 and 2249). There were 0 runtime fallbacks and 0 failed bootstraps.
- Serena had 0 probe failures and 0 fallbacks.

## AI Memory Health

- `AI_MEMORY_TELEMETRY` summaries appear on 2 run rows, both tele-funtoken pollers: 50928320301 and 50878345593. Each has `ops=2`, `retrieve=0`, `fail_open=0`, `disabled=0`, `unavailable=0` and `push_retries_max=0`.
- Retrieve hit rate is not applicable (0 retrieves). There is no `keyword_method` data (llm 0, plain 0, none 0) and no estimated-token data.
- No retrieve returned 0 records, and no `fail_open: true` or `enabled: false` entries appear.
- Every other sampled AI run (clarify, plan, clarify_respond, heal intake) has no memory row in the context. The `log_summary` fields for those runs say the middle of each log was truncated (300k–930k characters), so the lines may have been emitted but not captured.
- No recommendation. Memory instrumentation proposals were rejected at report line 2287, and this window shows no defect. Indicator to watch: `retrieve` count per clarify/plan run once logs are mounted.

## GH API Call Audit

- **Collector.** 8 log-archive GETs returned 404 on job-less tier1 runs. R1 would avoid 6 of them in this window.
- **Review autofix sweep.**
  - 50930794432: `calls_in_job=35` (pat 28, github_token 7), `paginated_pages=17`, `remaining=4462`. Hot spot `__run_3:16`.
  - 50925676948: `calls_in_job=39` (pat 32), `remaining=4720`. Hot spot `__run_3:20`.
  - Both are bounded: `candidates=11`, `dispatched=0`, `failures=0`.
- **Runner Env Gap Check** 50927685053: `api_calls=94` for 18 jobs in 7 repos over `SINCE_MINUTES: 70`. That is bounded and has no 429s. Without the per-step split, no batching gap can be shown.
- **Workflow Integrity** (fbc_shutdown 50934172499 and 50934179168): one commit-status POST per PR-mode run, skipped in push mode.
- **Rate limits.** No 429 or secondary-rate-limit events in any `log_summary`. The lowest `remaining` was 4,462 (50930794432).
- No per-item loop without a cache was observed (§14). There is no new batching recommendation beyond R1.

Finding check: new — same as R1 (counted once).

## Prompt Cache & Memory System

- **Claude.** `claude_cache_hit_rate` was 0.821: 11,863,584 read against 2,578,126 write and 144 input tokens over 10 calls and 98 turns, for $25.08. That is below the last three windows (0.906, 0.958 and 0.892).

  | Family | Claude cache hit rate |
  |---|---|
  | plan | 0.887 |
  | orchestrate_poll (fun-token) | 0.864 |
  | clarify | 0.860 |
  | workflow_failure_heal_intake | 0.801 |
  | orchestrate_clarify_respond | 0.740 |

  Excluding the heal intake, the rate would be (4,136,220 / 4,795,952) = 0.862. One heal run accounts for most of the drop.
- **OpenRouter/Codex.** `cache_hit_rate` is null and its coverage is null (`or_calls=0`, `codex_calls=0`), even though `MODEL_EDITOR: openai/gpt-6-sol` is configured. Every AI phase ran on Claude under `AI_ENGINE_FALLBACK_POLICY: capacity`.
- **Fragmentation.** The clarify_respond run (50932625052, 10 turns) wrote 105,830 tokens to cache for 301,030 read. Its prefix starts cold. With 2 calls, this is too small a sample to act on.
- **Budget pressure.** `CONTEXT_BUDGET_WARN` = 0, so prompt growth is not eroding cache value relative to the threshold. The heal intake's roughly 482k-token turns are the outlier; see C1.
- No separate recommendation. C1 is the lever, and prompt-cache instrumentation was rejected at line 2287.

Finding check: new — same as C1 (counted once).

## Orchestrator Health

**O1. Log which merged fixes are still waiting for `@stable` when the promote cycle pins or dispatches its gate**
- **Evidence.**
  - Promote cycle 50933820124 logged `PROMOTE_CYCLE_RUNNER_WAIT_CHECK outcome=bound_reached last_run=49429137004 last_age_hours=167`, `PROMOTE_CYCLE_PIN outcome=frozen candidate=01e54848…` and `PROMOTE_CYCLE_GATE_STARTED … pinned=true`.
  - Its compare against stable `c4f9904` was truncated at "300 files, 291 commits".
  - In the same window, tele-funtoken repeated failures whose fixes are merged but unreleased: tg pool 5 of 5 (R3), and validate cancelled at about 185 minutes three times (50873045825, 50884336883, 50899918964). If #11536 were live, its 150-minute `VALIDATION_STEP_DEADLINE_MINUTES` would end these runs as `harness_deadline` first.
  - `changelog.d/11536-validation-step-deadline.md` and `11620-tg-group-pool-stable-tag-peel.md` (both `<!-- changelog: fixed -->`) are still unfolded on this ref.
- **Root cause category.** Release lag is not visible. The streaks look like new defects, when they are known fixes waiting for release.
- **Exact fix.** Next to the existing `PROMOTE_CYCLE_PIN outcome=frozen` and `PROMOTE_CYCLE_GATE_STARTED` lines (`scripts/promote_main_cycle.sh:113`, `:141-144`), emit `PROMOTE_CYCLE_PENDING_FIXES count=<n> refs=<#ids>`. Build it from the `changelog.d/*.md` files in the checkout the job already has whose first line is `<!-- changelog: fixed -->`. This needs zero API calls. If the directory listing fails, print `count=unknown`. Register the prefix in an `agents.d/` fragment.
- **Expected impact.** About 8 failed or cancelled tele-funtoken runs in this window, and 38 a day in 12-21, become identifiable as "fix pending release" within one tick.
- **Rollback / fail-open.** Log-only; release cadence and policy do not change.

Finding check: new — this is the same intent as 12-21 R3 (`AUTO_RELEASE_PENDING_FIXES`), which has no verdict. Neither prefix exists on this ref.

**Other indicators (no new action):**
- **Merge train.** `AUTOFIX_SWEEP_END dispatched=0 … candidates=11 skipped_merge_lease_wait=8 skipped_verdict_wait=1 skipped_approved_final_ci_failed=1` (50930794432), with `PRIORITY_LANE_HOLD pr=11395 age_min=88` and `VERDICT_WAIT_SKIP pr=11395 reason=final_ci_merge_pending`. Eight PRs wait behind PR 11395's final CI: `CI [pr:11395] [delta]` 50915517143 ran 6,841 s, and `CI [pr:11395]` 50896374603 was cancelled at 6,159 s.
- **Wedged queued runs.** `AUTOFIX_SWEEP_STALE_QUEUED` and `ZOMBIE_RUN_IGNORED` for internal-review runs 41814678900 (68,490 min queued), 47900176961 and 47900652161. They are already excluded by the zombie guard, so they are dropped as already handled.
- **Unblock judge.** All three cases are healthy: item 11632 is waiting on fixup 11645 (50930075500), 957 is holding with `hold=item_closed ref=945` (50933233253), and 940 succeeded (50927229479). All 13 pool accounts were `allowed`, with the highest `seven_day` at 0.49.
- **Clarify loop for issue 11659** (`ai:ci-budget`). The flow clarify → auto-answer → plan completed in about 15 minutes (50931942531 → 50932625052 → 50933588772). Each comment event also spawned three or four skipped internal runs, 17 in 20 minutes. An issue-comment router was rejected at line 2390, so this is dropped.
- **Indicators to track:**
  - `PROMOTE_CYCLE_PENDING_FIXES count`
  - `skipped_merge_lease_wait / candidates`
  - `tg_group_pool` failure rate after the next stable tag
  - validate runs over 9,000 s

## Pipeline Flow Bottlenecks

Ordered by end-to-end impact:

1. **validate → orchestrate (tele-funtoken).** Each tracking issue lost about 3 hours to a hang the 150-minute deadline would cut. The fix is merged but unreleased, which is O1's territory. This is compute plus timeout, not queueing.
2. **review/autofix → merge.** Review itself is fast (review_autofix wall clock p50 123,000 ms, success 98 of 102), but merge serialises behind final CI: 8 of 11 sweep candidates were held on the merge lease. Final CI is dominated by queueing, with CI runner wait p50 5,131 s against a run-duration p50 of 527 s. Re-sharding is previously decided, so there is no new lever here.
3. **orchestrate_poll (tele-funtoken).** Waits of 11–16 minutes for a `do-runner` runner, then 18–20-minute runs that include about 3 minutes of Semble bootstrap. The result is coalesced ticks (4 cancelled before their first step). This is a queueing plus compute mix, and per-phase timing was rejected, so no new lever.
4. **clarify → plan → implement (coding-workflows #11659).** Healthy: about 4.4 min, 7.2 min and 8.5 min of compute, no failures, and negligible hosted-runner queue (about 1 s for clarify).
5. **Retry / merge-conflict overhead.** One CI rerun (50897931430). No resolver terminals appear in this window's rows.

Failure triage across every stage depends on R1 (log coverage) and R4 (test attribution).

## Per-Repo Breakdown

### shubhodeep1/coding-workflows
- **Runs.** 506 runs: 4 failed (0.79%), 21 cancelled. p50 10 s, p95 1,946 s.
- **Bottleneck.** CI queue: about 36 jobs per run, with 222,475 slot-seconds across 9 runs.
- **Failures.** CI `Clarify loop guard unit tests` ×2, the delta shard 50884739849, and `Checkout repository` 50893699039.
- **Cost.** Heal intake $17.86, plan $2.65, clarify $1.27, clarify_respond $1.00.
- **Actions:**
  1. C1: log the heal prompt size. Finding check: new — same as C1 (counted once).
  2. R4: attribute failing CI test files. Finding check: reopened — same as R4 (counted once).
  3. R1: log-selection order. Finding check: new — same as R1 (counted once).

### shubhodeep1/tele-funtoken-msg-scoring
- **Runs.** 116 runs: 5 failed (4.3%, all tg pool), 9 cancelled (3 validate at 185 min, plus poller ticks). p95 1,845.5 s.
- **Bottleneck.** `do-runner` queue for pollers (11–16 min) and Semble bootstrap at about 95.6 s each.
- **Actions:**
  1. R3: tg verify reason token. Finding check: new — same as R3 (counted once).
  2. O1: pending-fixes line. Finding check: new — same as O1 (counted once).
  3. R1: so tg failures get logs (50890116141 and 50878899877 were not selected). Finding check: new — same as R1 (counted once).

### shubhodeep1/fun-token-multi-chain
- **Runs.** 58 runs: 1 failed (50898977272, `Dependency Audit Gate (price-keeper)` › `Enforce dependency audit gate`, 344 s). This is consumer-local, and the fun-token dependency audit was previously decided (line 2403).
- **Cost.** A poller with 2 Claude calls for $2.30, cache hit 0.864. The run is not among the listed rows.
- **Actions:**
  1. R1, the shared fix. Finding check: new — same as R1 (counted once).

### shubhodeep1/multi-user-ai-agent
- **Runs.** 52 runs: 4 failed.
  - Review checkout 50898489978, not selected.
  - npm audit 50899006287 and 50898488929 (`Run npm run audit:ci`).
  - `Finalize Project 26` › `Verify Phase 3 parity` 50899006379.
  - The npm audit and finalize failures are consumer-local.
- **Actions:**
  1. R1: gives 50898489978 a log, where its `REVIEW_HEAD_CHECKOUT … git_exit_class=` line would classify the failure. Finding check: new — same as R1 (counted once).

### shubhodeep1/mongo-explorer
- **Runs.** 61 runs: 12 failed (19.7%), all 0-second job-less `tier1_*` runs in two bursts (21:03:10–14Z and 21:05:13–18Z). The tier1 workflows are consumer-local; the consumer part was rejected at line 2308.
- **Actions:**
  1. R1, which stops these bursts from taking log slots. Finding check: new — same as R1 (counted once).

### shubhodeep1/fbc_shutdown
- **Runs.** 49 runs: 7 failed. 6 are tier1 404s at 00:21:31–34Z, coinciding with the integrity restore push. The seventh is the update-workflows fetch 50898393355. Pollers are still on `8ff526dd`.
- **Cost (consumer-local).** `Automated Claude PR Review` 50934171739 cost $0.373 with `num_turns: 0`.
- **Actions:**
  1. R2: retry and classify the template fetch. Finding check: new — same as R2 (counted once).
  2. R1, the shared fix. Finding check: new — same as R1 (counted once).

### shubhodeep1/bitsafe.io
- 50 runs, 0 failed. p50 245 s, p95 312.1 s. Pollers start promptly on `do-runner`. No action warranted.

### shubhodeep1/binance-blessings
- 80 runs, 0 failed. p50 48.5 s, p95 666.7 s. Pollers run 485–510 s. No action warranted.

## Metrics Appendix

**Runs.** The window runs from 2026-12-21T18:41Z to 2026-12-22T00:28Z. No repository was truncated.

| Repo | Runs | Success | Fail (rate) | Cancelled | Other | p50 / p95 (s) |
|---|---|---|---|---|---|---|
| coding-workflows | 506 | 213 | 4 (0.79%) | 21 | 268 | 10 / 1,946.25 |
| tele-funtoken-msg-scoring | 116 | 82 | 5 (4.3%) | 9 | 20 | 84.5 / 1,845.5 |
| binance-blessings | 80 | 54 | 0 | 0 | 26 | 48.5 / 666.7 |
| mongo-explorer | 61 | 42 | 12 (19.7%) | 0 | 7 | 145 / 218 |
| fun-token-multi-chain | 58 | 49 | 1 (1.7%) | 0 | 8 | 166.5 / 583.05 |
| multi-user-ai-agent | 52 | 42 | 4 (7.7%) | 0 | 6 | 229.5 / 304.6 |
| bitsafe.io | 50 | 43 | 0 | 0 | 7 | 245 / 312.1 |
| fbc_shutdown | 49 | 37 | 7 (14.3%) | 0 | 5 | 136 / 254.6 |
| **Total** | 972 | 562 | 33 (3.4%; 5.3% excluding other) | 30 | 347 | 69 / 1,415 |

**Failures by family:**

| Family | Failed / runs | Note |
|---|---|---|
| `tier1_*` | 18/18 | 0 s, job-less |
| `tg_group_pool` | 5/5 | |
| `ci` | 4/36 | plus 9 cancelled |
| `npm_audit_gate` | 2/2 | |
| `finalize_project_26` | 1/1 | |
| `security_dependency_audit` | 1/1 | |
| `update_workflows` | 1/8 | |
| `review_autofix` | 1/102 | |
| `validate` | 0/4 | plus 3 cancelled at about 11,104 s |

**Runner slots and wait:**

| Family | Runs | Jobs | Slot-seconds | Wait p50 / p95 (s) |
|---|---|---|---|---|
| ci | 9 | 321 | 222,475 | 5,131 / 6,109 |
| validate | 3 | 6 | 33,301 | 1 / 1 |
| orchestrate_poll | 17 | 51 | 9,447 | 0 / 0 |
| review_autofix | 2 | 17 | 476 | 86 / 283 |
| security_dependency_audit | 1 | 9 | 434 | 219 |
| update_workflows | 1 | 2 | 132 | 37 |
| tg_group_pool | 5 | 10 | 53 | 1 / 2 |
| finalize_project_26 | 1 | 1 | 52 | 197 |
| npm_audit_gate | 2 | 2 | 45 | 120 / 227 |

**Tokens, cache and telemetry:**

| Metric | Value |
|---|---|
| `or_calls` (usage available / unavailable) | 0 (0 / 0) |
| OpenRouter prompt / completion / total | 0 / 0 / 0 |
| `cache_hit_rate` / coverage | null / null |
| Claude calls / turns / cost | 10 / 98 / $25.084518 |
| Claude input / output / cache read / cache write | 144 / 73,524 / 11,863,584 / 2,578,126 |
| `claude_cache_hit_rate` | 0.821472 |
| By family (calls, cost, hit rate) | heal intake 2, $17.855, 0.801; plan 2, $2.650, 0.887; poller 2, $2.304, 0.864; clarify 2, $1.272, 0.860; clarify_respond 2, $1.003, 0.740 |
| `codex_calls` / `codex_tokens_used` | 0 / 0 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` (all, 111 samples) | 51,000 / 10,667,400 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` (ci, 10 samples) | 7,141,000 / 11,020,050 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` (orchestrate_poll, 23 samples) | 301,000 / 2,120,760 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` (review_autofix, 2 samples) | 123,000 / 196,500 |
| `break_glass_count` / `context_budget_warn_count` | 0 / 0 |
| Reviewer findings | 102 review runs; 0 with lines; 0 unavailable |

**GH API:**

| Signal | Value |
|---|---|
| Sweep 50930794432 | `calls_in_job=35`, `remaining=4462`, top `__run_3:16` |
| Sweep 50925676948 | `calls_in_job=39`, `remaining=4720`, top `__run_3:20` |
| Env gap check 50927685053 | `api_calls=94` (18 jobs, 7 repos) |
| Collector log-archive 404s | 8 (all job-less tier1 runs) |
| 429 / secondary limits | 0 |

**Semble, Serena and MCP:**

| Metric | Value |
|---|---|
| `semble_query_calls` / `semble_query_bytes` | 10 / 115,810 (about 11.6 KB per query), all from tele-funtoken pollers |
| `semble_sources_total` / `static_dup_bytes` / `echo_lines_dropped` | 20 / 0 / 0 |
| `semble_bootstraps` / failed / unused / total ms | 5 / 0 / 0 / 478,080 (about 95.6 s each) |
| `semble_fallbacks` (contract-test / runtime) | 32 (32 / 0), 4 in each of 8 CI runs |
| Serena query / fallback / response bytes / tool calls | 0 / 0 / 0 / 0 |

| MCP target | probe_ok | probe_failed | probe_skipped |
|---|---|---|---|
| Serena (all targets) | 0 | 0 | 0 |

Other MCP servers observed: none.

**Findings check:**

| Status | Count | Items |
|---|---|---|
| new | 5 | R1, R2, R3, C1, O1 |
| recurring | 0 | — |
| reopened | 1 | R4 |
| unverified | 0 | — |
| dropped: already fixed on this ref | 3 | Semble contract-test vs runtime split (lines 1840, 2249); review head checkout retry and `REVIEW_HEAD_CHECKOUT` classification (`review_autofix_step_checkout_pr_head_branch.sh:247-273`); wedged queued runs already excluded by the `ZOMBIE_RUN_IGNORED` guard |
| dropped: previously decided | 7 | CI re-sharding (2004); poller per-phase timing (1339/1430/1576); Semble index cache restore (2299); issue-comment router for skipped fan-out (2390); memory/prompt-cache instrumentation (2287); poller `SEMBLE_AVAILABLE=false` under lazy mode (2213); consumer-local workflows such as tier1 and the fun-token dependency audit (2308, 2403) |

**Data gaps:**
- The run-logs directory is not mounted, so no step logs or excerpts were read.
- The processing report is readable, but the 12-08 and 12-17 to 12-21 reports are unprocessed. Overlapping items are cited as "no verdict".
- Whether stable `c4f9904` contains #11620 or #11536 could not be checked from this checkout. That conclusion is an inference from the unfolded fragments and the 291-commit compare.
- Next collection step: mount the run-logs directory so R1–R4 can be checked against the actual step text.

<!-- reviewer-findings-table v1 -->
## Reviewer Findings

Counts come from REVIEWER_FINDINGS lines in 0 of 102 review runs in the window; lines are read only from the capped sample of run logs this analysis downloaded, which favours failed and slow runs, so this is a sample, not every review run; 'lone' depends on the consolidator's merge of duplicate findings; runs reporting outcome=unavailable: 0.

Percentages (of lone findings) are shown only for reviewers with at least 20 lone findings in the window; below that, only the counts are shown.

| Reviewer | Runs | Findings raised | Lone | Lone rejected | Lone accepted |
|---|---|---|---|---|---|
| No REVIEWER_FINDINGS lines in the window | - | - | - | - | - |
