<!-- changelog: fixed -->
- **The promote cycle no longer marks operator steps done just because a release shipped.** An `ai:operator-step` entry is now ticked at release time only when every unticked step only waits for that release.

Before, `scripts/operator_step_issue.py tick` (run nightly by `scripts/promote_main_cycle.sh`) ticked every step of an entry once its merge commit reached `stable`. That included steps only a person can do: setting secrets, deploying Workers, turning on go-live switches. A 2026-12-12 audit found 29 such entries in coding-workflows trackers #6211 and #10041. `tick` now uses the release-only rule that `resolve` already used. That rule also now treats a `- [ ]` row the step parser cannot read (for example a title broken over two lines) as a human step, for both commands: `resolve` (run on every poller tick) skips such an entry as `OPERATOR_STEP_RESOLVE ... outcome=not_release` instead of ticking it. An entry holding a human step stays open and logs `OPERATOR_STEP_TICK key=<key> outcome=human_steps`. When every `- [ ]` row is one the parser reads, the daily observable tick (`workflow-log-analysis.yml`) checks the entry's conditions instead, failing closed. An entry with an unreadable row is never checked and stays open until someone ticks it.

| The numbers that matter | Value |
| --- | --- |
| Entries wrongly ticked before the fix | 29 (trackers #6211, #10041) |
| New `OPERATOR_STEP_TICK` outcome | `human_steps` |

What this means for operators: human steps stay visible in the operator-steps issue until someone does them and ticks them, or a check the pipeline can observe proves they are done.
