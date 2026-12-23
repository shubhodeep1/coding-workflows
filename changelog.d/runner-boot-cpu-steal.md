<!-- changelog: added -->
- **Droplet job reports now show how much CPU the host took away.** Each `job_resources` line in the runner scaler's log gains `steal_pct` (CPU time DigitalOcean's host gave to other machines) and `cpu` (the CPU model).

On 2026-12-23 one final CI run on droplets took a median of 43 minutes per System-Python shard, against 19 to 22 minutes for eight other runs that day, and tests failed on their time limits. The report could not tell a slow host from slow tests.

`cpu_avg_cores` and `cpu_p95_cores` keep their meaning and still include stolen time, so `steal_pct` overlaps them: subtract it to see what the job itself used. `cpu=unknown` means `/proc/cpuinfo` had no `model name` line.
