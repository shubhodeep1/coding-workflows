<!-- changelog: changed -->
- **A final CI run stuck in the GitHub-hosted queue moves to droplets by itself.** While the droplet overflow is on, the runner scaler starts such a run again with `self_hosted=true` once a job has waited 15 minutes and at most 3 of its jobs have started, then clears the old run.

A queued job never changes runner, so a run dispatched just before the overflow turned on used to wait out the whole backlog. On 2026-12-23 the final CI of #11756 had 43 jobs queued on GitHub-hosted runners until it was restarted on droplets by hand.

What this means for operators: nothing to set. Look for `outcome=ci_moved` in the scaler log. `RUNNER_SCALER_CI_MOVE_STUCK_RUNS=false` on the scaler app turns it off.
