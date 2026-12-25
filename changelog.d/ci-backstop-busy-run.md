<!-- changelog: fixed -->
- **The review sweep no longer cancels a final CI run that droplets are still working on.** `orchestrate-poll` runs three of its five matrix legs at a time, so on droplets the last two wait 36 to 43 minutes. The backstop read that wait as a runner scaler that is down and cancelled run 51033115392 with 39 jobs in progress. It now skips a run while one of its jobs is running on a droplet (`outcome=skipped reason=run_busy`).

What this means for consumer repos: nothing changes; the backstop runs only in coding-workflows.
