<!-- changelog: fixed -->
- **The daily web egress review retries its branch push after a dropped connection.** Refs #12108.

  - `scripts/web_egress_allowlist_review.py deliver` now makes up to 3 push attempts when the push output shows a connection error (TLS handshake, unexpected disconnect, early EOF, could not resolve host, RPC failed, promisor fetch failure, HTTP 5xx), waiting 5 s and then 15 s, always inside the existing 420 s deliver deadline with 60 s left for the push and the delivery helper.
  - Refusals (`GH013`, `GH006`, protected branch, repository rule, 401, 403, authentication or permission errors) are never retried.
  - Each retry logs `WEB_EGRESS_REVIEW outcome=push_retry attempt=<n>/3 class=network|server_error wait=<s>`; a retry that no longer fits the deadline logs `outcome=push_retry_stopped reason=deadline`. The final failure still logs `outcome=push_refused reason=push_failed`, and after a final connection error the run branch is deleted on a best-effort basis.

What this means for consumer repos: nothing to do.
