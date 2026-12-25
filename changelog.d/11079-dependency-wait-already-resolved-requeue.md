<!-- changelog: fixed -->
- **A `WAITING:` dependency that is already resolved now moves the item on instead of blocking it.** Refs #11079

  - When clarify or plan answers `WAITING:` and `dependency_wait_resume.py park` finds the target already done (PR merged, issue closed with `ai:merged`, release contains the PR, or a target closed without merging), the handler step now runs the new `requeue-resolved` subcommand instead of posting "human input required" and adding `ai:blocked`.
  - `requeue-resolved` re-reads the target, removes the stage labels and posts the poller's own resume command: `ai:blocked` plus `/answer [auto-answered-by-poller]`, or in plan only, `/reclarify` for a target closed without merging. A clarify-phase target closed without merging keeps the `ai:blocked` path, because a `/reclarify` would cancel the running clarify job.
  - A trusted `AI_DEPENDENCY_WAIT_ALREADY_RESOLVED_V1` marker bounds the requeue to once per (issue, phase, target) and three per (issue, phase). A repeat goes to `ai:blocked` with `reason=already_resolved_repeat`; any read or write failure goes there with `requeue=<status>`. Every other park status is unchanged.
  - New log line: `DEPENDENCY_WAIT_ALREADY_RESOLVED`.

What this means for consumer repos: after the next `@stable` sync, follow-ups filed against a PR that merges just before clarify or plan reads it no longer need a person. `DEPENDENCY_WAIT_RESUME_ENABLED=false` still turns all dependency-wait behaviour off.
