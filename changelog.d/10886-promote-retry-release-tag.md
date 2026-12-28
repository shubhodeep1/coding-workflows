<!-- changelog: fixed -->
- **A promote cycle that starts before the last release is merged back into `main` is now retried the same day.** Before, it lost a full day.

After a release, the merge back into `main` can take a few hours. `Promote main to stable` skips with `base_not_ancestor` until it lands. The hourly poller retried that skip only when the script stopped at its stable branch check. Right after a release the script stops earlier, at the release tag check, which left no marker, so the poller logged `PROMOTE_CYCLE_RETRY outcome=not_runner_wait` until the next daily run. Both checks now leave the marker. The poller still starts a cycle only once `stable` is an ancestor of `main`, and at most `PROMOTE_CYCLE_GATE_CANCEL_RETRY_MAX` times a day.

What this means for operators: nothing to do. On 27 December this skip at 00:21 UTC held the next release for a day, although the merge landed at 01:40 UTC.
