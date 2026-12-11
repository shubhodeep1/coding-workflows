<!-- changelog: added -->
- **Planning closes an issue as not planned when its answered clarification decision is to build nothing.** Refs shubhodeep1/tele-funtoken-msg-scoring#6428 (issue #11134).

  - The planner emits `PLAN_OUTCOME: not_planned question=Q<n> option=<L> reason=...` for such a decision. The new `plan.yml` step "Close answered not-planned decision" checks it against the trusted thread. Then it comments, adds `ai:not-planned-decision`, closes the issue as not planned and adds `ai:closed`, instead of blocking with `ai:blocked`. An automatic answer qualifies only when it picked the clarify step's RECOMMENDED option. Any refusal keeps the blocked path and is named in the blocked comment.
  - The orchestrator poller counts a wave item closed this way as finished, not failed: no `failed` completion status, no CRITICAL page, and the wave judge is told not to re-create it. Every other `not_planned` close still blocks.
  - New repository variable `PLAN_NOT_PLANNED_DECISION_CLOSE_ENABLED` (default `true`).

What this means for consumer repos: an issue whose answered decision is "build nothing, close as not planned" now closes itself instead of waiting for a person. Set `PLAN_NOT_PLANNED_DECISION_CLOSE_ENABLED=false` to keep the old blocked behaviour.
