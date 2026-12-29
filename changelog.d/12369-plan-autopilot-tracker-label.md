<!-- changelog: fixed -->
- **The daily issue/PR audit no longer reports the plan-autopilot status issue as blocked.**

The `plan_autopilot` job keeps one "Plan autopilot status" issue (label `ai:plan-autopilot`) open on purpose in each repository. After 24 hours without an update the audit counted it as `stalled_pipeline:ai:plan-autopilot` and listed it as an actionable blocked item. `ai:plan-autopilot` is now one of the default tracker labels, so the audit counts that issue as a tracker. Issues labelled `ai:plan-decision`, which wait on a person's answer, are still reported when they stall. Setting `ISSUE_PR_AUDIT_TRACKER_LABELS=none` turns the exclusion off as before.

What this means for operators: no more operator steps or holds for the plan-autopilot status issue.
