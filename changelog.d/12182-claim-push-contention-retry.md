<!-- changelog: fixed -->
- **A burst of writes to the shared `ai-memory` branch no longer fails the slash-command claim step.** (issue #12182).

  - `memory_processed_command_claim` in `scripts/memory_helpers.sh` now re-invokes the claim CLI, on a fresh clone of the current branch tip, when it fails only because the push lost to concurrent writers (push retries used up, or the rebase or fetch failed while retrying the push). It waits `base + RANDOM % (base + 1)` seconds between attempts.
  - Two optional job-environment settings control it: `AI_MEMORY_CLAIM_ATTEMPTS` (total invocations, default `3`, at most `5`) and `AI_MEMORY_CLAIM_RETRY_DELAY_SECONDS` (base pause, default `30`, at most `300`).
  - The claim still fails closed: credential (`error_class=auth`, or `could not read Username` / `Authentication failed` from the retry fetch), repository-ruleset (`GH013`) and declined pre-receive hook rejections, validation and clone failures are not retried, and when every attempt loses the step fails with the CLI's exit code as before. Each re-run re-checks the claim file, so a command another run claimed meanwhile is still skipped. A claim that succeeds on a retry also writes a separate `AI_MEMORY_TELEMETRY` line with `op` `processed-command-claim-retry` and `claim_attempts`, and a claim that fails writes one `processed-command-claim` line with `ok` `false` and `claim_attempts`.

What this means for consumer repos: nothing to do; the retry arrives with the next workflow sync.
