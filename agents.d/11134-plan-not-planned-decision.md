<!-- agents: section="Workflow architecture" -->
- **Answered no-work decisions close as not planned (issue #11134).** When a resolved clarification answer chose an option that builds nothing, the planner emits one line `PLAN_OUTCOME: not_planned question=Q<n> option=<L> reason=<one line>`, plus `PLAN_SELF_CHECK: BLOCKER: answered decision is to build nothing; close as not planned` and `STATUS: NOT_CLEAR` (rule in `prompts/mode-plan.txt`, its template and the inline task in `scripts/run_plan_codex.sh`). `plan.yml` "Close answered not-planned decision" (`id: not_planned_decision`, switch `PLAN_NOT_PLANNED_DECISION_CLOSE_ENABLED`, default `true`) runs after "Verify nothing-to-implement block", only on a blocked, non-`WAITING:` plan. It runs `scripts/plan_superseded_merged_pr.py not-planned` from the verified support checkout only. The helper makes no API calls. It reads the fence-stripped output and fails closed (outcome `plan`) unless all of these hold:
  - there is exactly one valid marker;
  - the issue is open and carries no `ai:orchestrator-tracking`, `ai:merged` or `ai:closed`;
  - the latest `/answer` is by OWNER/MEMBER/COLLABORATOR or the pipeline login;
  - the newest trusted `<!-- ai:clarification-questions -->` comment before that answer has the option;
  - the answer's pick for that question equals the marker's letter;
  - an automatic answer (any `[...]` token on its `/answer` line) picked the RECOMMENDED option;
  - the option text contains `not planned`, `not_planned`, `build nothing` or `no work`.

  On success the step writes, in order:
  1. one comment ending in `<!-- ai:plan-not-planned:v1 question=Q<n> option=<L> -->`, deduped on the pipeline login;
  2. the label `ai:not-planned-decision`;
  3. a close with reason `not planned`;
  4. `ai:closed`, removing the phase labels.

  It then sets `outcome=closed`, and "Handle blocked planning output" skips. A refusal or failure sets `outcome=skipped|failed` and `note=...`, which the blocked comment appends. In `scripts/orchestrate_lib.py` `cmd_check_wave_status`, an item closed `not_planned` with `ai:closed` and `ai:not-planned-decision` and no blocking failure label sets the per-issue `closed_as_not_planned_decision` and does not set `any_failed_blocking`. `any_failed` and every gate it feeds are unchanged, and every other `not_planned` close stays blocking. The poller's completion-status comment lists such items under "Wave issues closed as not planned by an answered decision", sends no Telegram alert for them, and the wave-judge prompt gets one `NOTE: #<n> was closed as not planned by an answered no-work clarification decision ...` line per item. Tests: `tests/test_plan_superseded_merged_pr.py`, `tests/test_plan_superseded_merged_pr_workflow.py`, `tests/test_orchestrate_lib.py`, `tests/test_orchestrate_poll_process.py::test_completion_status_not_planned_decision_does_not_stall`.

<!-- agents: section="Stable log prefixes (contractual)" -->
- `COMPLETION_NOT_PLANNED_DECISION` — `scripts/orchestrate_poll_process.sh`, completion-status block: `COMPLETION_NOT_PLANNED_DECISION tracking_issue=<n> items=<n,...>`, emitted when `any_failed` is true, `any_failed_blocking` is false and at least one wave item was closed as not planned by an answered decision (`ai:not-planned-decision`). No alert is sent. The existing `PLAN_SUPERSEDED_MERGED_PR` prefix gains `outcome=not_planned` (`.github/workflows/plan.yml` "Close answered not-planned decision": `issue=<n> question=Q<n> option=<L> source=auto|human outcome=not_planned label=applied|failed close=done|failed|skipped comment=posted|present`) and the helper line `PLAN_SUPERSEDED_MERGED_PR not-planned outcome=<..> reason=<..> question=<..> option=<..> source=<..>`. Issue #11134.
LOG_PREFIX.name=COMPLETION_NOT_PLANNED_DECISION
