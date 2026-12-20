<!-- changelog: fixed -->
- **The orchestrator poller now receives the repository variable `CLEAN_SAME_HEAD_SECURITY_PASS_REQUIRED_ENABLED` (default `true`), so setting it to `false` stops both the review gate's re-arm and the poller's `security_pass_held` retry.** Before, `orchestrate_poll.yml` did not forward the variable, so `false` turned off only the gate. Refs #11221
