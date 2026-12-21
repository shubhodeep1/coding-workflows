<!-- changelog: changed -->
- **Poller judges: a failed sandbox preparation now shows its error in the poll log.** Refs #11560

  - When `prepare-ephemeral` fails for a poller judge (`WAVE_JUDGE`, `STALL_JUDGE`, `INTEGRATION_JUDGE`, `SECURITY_JUDGE`, `RB_JUDGE`), the poll job log now prints `RB_JUDGE_PREPARE_STDERR role=<role> lines=<n>`, then a `::group::` with the helper's last 20 stderr lines. Each line is capped at 400 characters, stripped of non-printable bytes, has `##[` escaped and is prefixed `| `, so no line can act as a workflow command.
  - Unchanged: the `::warning::... (reason=sandbox_prepare_failed)` line, the `sandbox_prepare_failed` reason file, exit code 77, and the content of the judge's log file (the helper's stderr is still appended to it).

What this means for consumer repos: the error shows in the poll log after the next `@stable` sync; no configuration is needed.
