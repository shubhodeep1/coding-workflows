<!-- changelog: Changed -->
- **Review job log now shows why the review sandbox could not be prepared.** Refs #11688

  - When `Run reviewer models` fails, a new failure-only step prints a filtered, command-neutralised tail (at most 20 matching lines per file, 500 characters per line) of the reviewer and summariser side logs, so a `sandbox_prepare_failed` / `sandbox_unavailable` cause from `review_untrusted_sandbox.sh` appears in the job log. When nothing matches, it names the likely silent causes (empty image id, prepare timeout, workspace snapshot failure).
  - Isolation is unchanged: the summariser still refuses to run on the host, and the step never changes the job result or the failure fingerprint.
