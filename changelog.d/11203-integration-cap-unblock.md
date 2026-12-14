<!-- changelog: fixed -->
- **A project the integration lifetime cap ended is no longer left waiting on a placeholder operator step.** Refs #11273, Refs #11203, Refs #10892.

  - The unblock judge now decides such a project itself, without the model: when the integration PR merges without conflicts it records a `retry_budget` round and posts `/judge_resume --reset-recovery`; while it still conflicts it holds the project on the new `pr_mergeable` hold, whose text names the conflicting files and the exact merge; with no open integration PR it parks the project in the needs-human digest with that text.
  - The poller records the conflicting files at the cap (`integration_sync_conflict_files`) and names them in the "Integration self-healing capped" comment, and a `/judge_resume --reset-recovery` that reset the integration conflict counters now says `integration_conflicts: cleared` in its summary.
