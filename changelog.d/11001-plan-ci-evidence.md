<!-- changelog: added -->
- **Planning reads the failing CI evidence an issue names instead of blocking for a person.** Refs #11001.

  - Before, a plan that needed facts only a CI job log or a report artifact held (for example the audit finding keys of a failing `Dependency Audit Gate` job) stopped with "Planning blocked: human input required", because the planner works offline. Now a new "Fetch planning CI evidence" step reads the evidence before the planner runs, when the issue body names a run or job URL of the same repository, or a workflow file plus a branch. It attaches the newest failed run's failed jobs (at most 3), their failed steps, the last 200 lines of each log (64 KiB in total), the run's artifact list and small JSON audit/report artifacts, all redacted and fenced as untrusted data. The planner is told these facts are no reason to ask a person.
  - It makes at most 1 runs listing, 1 jobs listing, 3 log reads, 1 artifacts listing and 2 artifact downloads, and only when the issue names CI evidence. Any API failure is logged as `PLAN_CI_EVIDENCE ... outcome=unavailable` and planning goes on as before.
  - Switch: `PLAN_CI_EVIDENCE_ENABLED` (default `true`; `false` turns the step off).

What this means for consumer repos: after the next `@stable` sync, plans for issues that name a failing CI run, job, or workflow and branch get that run's evidence. Set `PLAN_CI_EVIDENCE_ENABLED=false` to turn it off.
