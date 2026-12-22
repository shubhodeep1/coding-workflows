<!-- changelog: Changed -->
- **Review job log now shows why the review sandbox could not be prepared.** Refs #11688

  - When `Run reviewer models` fails, a new failure-only step prints a filtered, command-neutralised tail (at most 20 matching lines per file, 500 characters per line) of the reviewer and summariser side logs, so a `sandbox_prepare_failed` / `sandbox_unavailable` cause from `review_untrusted_sandbox.sh` appears in the job log. The filter includes the `::error::Review ...` lines, the `REVIEW_SANDBOX_BUILD ... outcome=fail` line and common Docker daemon / disk errors.
  - When the logs record a sandbox prepare failure but only status lines (`AI_ENGINE_FALLBACK`, `REVIEW_UTILITY_ISOLATION`) matched, the step adds a hint naming the likely silent causes (prepare timeout, workspace snapshot failure, unannotated Docker build/pull output). A reviewers failure with no sandbox prepare failure gets no sandbox attribution, and a failed stop-commands token is reported as such instead of as "no cause found".
  - Isolation is unchanged: the summariser still refuses to run on the host, and the step never changes the job result or the failure fingerprint.
