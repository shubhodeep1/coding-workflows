<!-- changelog: fixed -->
- **Implement now waits for a GitHub rate-limit reset before reading the issue comments, instead of failing after about 30 seconds.** In `.github/workflows/implement.yml`, the `Fetch issue comments` step raises `gh_api_retry`'s rate-limit wait cap for this one read only, to at most one hour (`GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS=3600` set just before the call). Every other call keeps the helper's 600-second cap. When the helper still gives up on a rate limit (exit code 75), the step's outer loop stops and does not make the same read four more times. Transient errors and the retries for an approval comment that is not visible yet work as before.

Implement run 51346213521 gave up on a reset 1504 seconds away. That failed the e2e smoke test's Phase 3b in release gate run 51341789738 (#11812).

What this means for consumers: an implement run that hits an exhausted API quota can hold its runner for up to one hour waiting for the reset, where it used to fail. There is nothing to configure.
