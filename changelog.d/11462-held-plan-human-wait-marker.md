<!-- changelog: fixed -->
- **A plan that waited days for approval no longer runs out of its 48-hour work limit minutes after its pull request opens.** The orchestrate poller now saves the waiting marker while it holds a plan.

The persistence limit (`PERSIST_MAX_HOURS`, default 48) leaves out the time an issue waits on a person and restarts when that wait ends. For a standalone plan held past its stall threshold, for example by `PIPELINE_WIP_CAP`, the poller worked out the marker on every tick but never saved it. When the owner approved such a plan between two ticks, the limit counted every waiting day and the issue was labelled `ai:needs-human`, which also stopped its reviewed pull request from merging. `scripts/orchestrate_poll_process.sh` now writes the marker once per hold.

What this means for operators: approving an old plan by hand gives it a full 48-hour window. No setting changes.
