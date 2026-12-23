<!-- changelog: fixed -->
- **Implement now waits for a GitHub rate-limit reset before reading the issue comments, instead of failing after about 30 seconds.** In `.github/workflows/implement.yml`, the `Fetch issue comments` step raises `gh_api_retry`'s rate-limit wait cap for this one read only, to at most one hour (`GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS=3600` set just before the call). Every other call keeps the helper's 600-second cap. When the helper still gives up on a primary rate limit (exit code 75 with `GH_API_RETRY_LAST_KIND=primary`: the reset is past the cap, or, rarely, the helper used all its attempts with every wait inside the cap), the step's outer loop stops and does not make the same read four more times. A secondary rate limit that outlasts the helper's own attempts, transient errors and the retries for an approval comment that is not visible yet still get the outer retries as before.

Implement run 51346213521 gave up on a reset 1504 seconds away. That failed the e2e smoke test's Phase 3b in release gate run 51341789738 (#11812).

The e2e smoke test's Phase 3b poller still reports a stall after `PHASE_TIMEOUT` (30 minutes by default) with no state change, so the release gate is healed only for resets less than about 30 minutes away.

What this means for consumers: an implement run that hits an exhausted API quota can hold its runner for up to one hour waiting for the reset, where it used to fail. There is nothing to configure.
