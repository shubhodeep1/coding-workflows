<!-- changelog: fixed -->
- **The workflow integrity check retries a dropped download of the pull request's own commits.** One failed `git fetch` of the consumer repository no longer ends the check with `reason=head_fetch_failed`.

The step "Read consumer workflow trees (data only)" in `workflow_integrity.yml` fetched the head, merge base and base commits once and discarded git's error. It now tries up to 3 times, waiting 5 s and 15 s, after a transport failure, logs `WORKFLOW_INTEGRITY_RETRY call=consumer_fetch attempt=<n>`, and writes git's error text to the job log. A missing commit or an authentication failure still fails at once, and a fetch that fails every attempt ends with the same reason or fallback as before, so the check is no easier to pass.

What this means for consumer repos: nothing to do.
