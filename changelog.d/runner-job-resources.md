<!-- changelog: added -->
- **Runner scaler: each droplet reports the memory and CPU its job used.** While the job runs, `runner-boot.sh` samples memory in use and CPU busy every 5 seconds. At exit it sends a `job_resources` boot report for the job named in run.sh's `Running job:` line: duration, starting and peak memory, average and 95th-percentile CPU cores, and disk used. The scaler logs it as `outcome=job_resources`. A warm spare's idle wait before its job is left out. The data shows which jobs would fit a smaller, cheaper droplet size.

What this means for consumer repos: nothing to change.
