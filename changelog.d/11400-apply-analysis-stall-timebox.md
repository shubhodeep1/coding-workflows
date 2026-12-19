<!-- changelog: fixed -->
- **A stalled apply-analysis project no longer blocks every later analysis doc.** Refs #11400

  - `scripts/apply_analysis_on_main.sh` checks each in-flight project for progress (a phase-label change, validation and security-pass stages included, a PR opened, a push or a merge on the tracking issue, its phase issues and its PRs; an issue that only mentions the tracking issue is not a phase issue; comments such as `ORCHESTRATOR_STATE_V2` never count). When none has progressed for `APPLY_ANALYSIS_STALL_HOURS` (default `24`, `0` turns it off), the next doc is dispatched anyway, audit docs (`analysis/issue-pr-audit-*.md`) first, with a second `APPLY_ANALYSIS_DISPATCHED reason=in_flight_stalled stalled=<n,...> idle_hours=<h>` line and one Telegram WARNING naming the stalled phase issues.
  - At most `APPLY_ANALYSIS_MAX_PROJECTS` (default `2`) projects stay open: at the bound the dispatcher skips with `APPLY_ANALYSIS_SKIPPED reason=projects_at_cap`.
  - A project that is still moving keeps the unchanged `reason=project_in_flight` skip, and a failed progress read keeps it too (`APPLY_ANALYSIS_STALL_CHECK outcome=failed reason=stall_check_failed`). The read is 1 + ceil(linked/50) batched GraphQL calls, at most 5.
  - The daily promote cycle's in-flight guard uses the same check: a stalled tracking issue is released with `PROMOTE_CYCLE_HOLD_RELEASED reason=in_flight_stalled`, and the cycle still skips `cycle_in_flight` (detail `projects_at_cap=<n>/<max>`) at the project bound.

What this means for consumer repos: nothing to configure. Both settings are script-environment overrides with defaults; set `APPLY_ANALYSIS_STALL_HOURS=0` in the script environment to restore the old wait-forever behaviour.
