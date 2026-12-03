<!-- changelog: added -->
- **Heartbeat wrappers now log the runner's memory and CPU state, and lost-runner heal issues show the last reading.** Refs #10458 (issue #10495).

  - `scripts/codex_heartbeat.sh` and `scripts/codex_stall_guard.sh` print a `RUNNER_RESOURCE_SNAPSHOT:` line right after every `CODEX_HEARTBEAT` line: total and available memory, swap in use, memory pressure (`avg10`), 1-minute load, CPU count, free disk and the five largest processes by RSS, all read from `/proc` without starting a process. When the wrapper is signalled it prints one more line with `reason=signal signum=<n>` before forwarding the signal. Nothing is printed when `/proc` cannot be read, and exit codes and the child's output files do not change.
  - When the workflow failure heal intake files a job whose log shows a lost runner (`The runner has received a shutdown signal`, `The hosted runner lost communication with the server`, or the self-hosted wording), the heal issue body shows the last valid snapshot line (or `none`) and the intake logs `WORKFLOW_HEAL runner_lost_snapshot ... last_snapshot=<line|none>`. No extra API call: the job log is the one already downloaded.
  - No new setting: the line follows `CODEX_HEARTBEAT_ENABLED` and `CODEX_HEARTBEAT_INTERVAL_SECS`.

What this means for consumer repos: after the next `@stable` sync, wrapped model steps log one extra line per heartbeat. Nothing to configure.
