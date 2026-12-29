<!-- changelog: fixed -->
- **A review's push is now retried after a dropped TLS connection.** The "Push all pending commits" step of `review_autofix.yml` treated `GnuTLS, handshake failed` as a permanent error, so one short network drop threw away a finished editor round and marked the pull request `ai:review-blocked` (PR #12430, run 52377935630).

The step now counts a failed or cut TLS handshake, `Failed to connect`, `Connection timed out` and `Recv failure` as network errors. They get the existing retries: at most 2, after 5 and 10 seconds, with a check whether the push had already landed. Certificate errors and repository-rule rejections still fail at once. `AUTOFIX_PUSH_TRANSIENT_RETRY_ENABLED=false` still turns the retries off.

What this means for operators: fewer pull requests stop on `ai:review-blocked` because of the network, and a retry shows as `AUTOFIX_PUSH_TRANSIENT_RETRY ... class=network`.
