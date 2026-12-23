<!-- changelog: added -->
- **Droplet job reports now show how much CPU the host took away.** Each `job_resources` line in the runner scaler's log gains `steal_pct` (CPU time DigitalOcean's host gave to other machines) and `cpu` (the CPU model).

On 2026-12-23 one final CI run on droplets took a median of 43 minutes per System-Python shard, against 19 to 22 minutes for eight other runs that day, and tests failed on their time limits. The report could not tell a slow host from slow tests.
