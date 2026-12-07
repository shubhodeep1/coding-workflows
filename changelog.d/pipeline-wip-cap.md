<!-- changelog: added -->
- **The pipeline now caps how many of its pull requests are in review and CI at once.** When the cap is reached, a finished plan waits at `ai:awaiting-approval` and starts as soon as a slot is free.

Until now nothing limited work in flight. On 2026-12-02 coding-workflows had 27 open pipeline pull requests, each costing a reviewer panel, a security audit and a full `CI` run per head, on a pool of about 40 concurrent jobs, so every pull request waited on every other one. `plan.yml`'s "Auto-approve clear plan" step and the poller's stall-recovery approval now count the open `ai/issue-<N>` pull requests plus the `ai:implementing` issues that have no pull request yet, and hold the automatic `/approved` while that count is at or above `PIPELINE_WIP_CAP`. A held issue gets one comment, stays at `ai:awaiting-approval`, and is approved by the poller's existing stall recovery on a later tick. Heal issues for a red default branch, the heal route and release-cycle issues (`ai:comprehensive-test-pending`) are never held, and a human `/approved` always starts at once.

| The numbers that matter | Value |
| --- | --- |
| `PIPELINE_WIP_CAP` default in coding-workflows | `5` |
| `PIPELINE_WIP_CAP` default in every other repository | `0` (off) |
| Runner pool the default was sized for | about 40 concurrent jobs |
| Cost of one pull request head | about 10.5 runner-hours over about 1.75 hours |
| Extra API reads per approval or per poller process | 1, or 2 when under the cap |
| Longest wait after a slot frees | `STALL_THRESHOLD_AWAITING_APPROVAL_MINUTES` (default 60) plus one poller tick |

What this means for operators: in coding-workflows new work queues at the plan stage instead of piling into review and CI. Set the repository variable `PIPELINE_WIP_CAP` to tune it, or to `0` to turn it off. Consumer repositories see no change until they set the variable; `PIPELINE_WIP_CAP_EXEMPT_LABELS` adds labels that are never held.

### For contributors

The check lives in `scripts/plan_base_ci_gate.sh` next to the red-base hold and is sourced under the same trust rule, so no workflow job or staging step was added. Every read fails open. The log line is `PIPELINE_WIP_CAP outcome=<held|pass|skipped> issue= in_flight= cap= reason=`. Tests are in `tests/test_plan_base_ci_gate.py`.
