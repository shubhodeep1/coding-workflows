<!-- changelog: fixed -->
- **One dropped connection while fetching the release no longer stops a consumer's wrapper update.** (issue #12280).

  - In `update_workflows.yml`, the `verify` job's tag `ls-remote`, release `clone` and tag `fetch` now get up to 3 attempts, with waits of 5 s and 15 s, when git fails with a transport error (TLS handshake, RPC failure, early EOF). A repeated clone first removes the partial clone directory. Each repeated call logs `UPDATER_PR_VERIFY_RETRY call=<ls_remote|clone|fetch> attempt=<n>`.
  - In `workflow_integrity.yml`, the "Fetch pinned coding-workflows release" step's `clone` and commit `fetch` get the same retry and log `WORKFLOW_INTEGRITY_RETRY call=<clone|fetch> attempt=<n>`.
  - A missing tag or commit, an authentication or permission failure (bad credentials, HTTP 401 or 403, repository not found), an `ls-remote` that succeeds with no matching tag, a SHA mismatch and every manifest or attestation check still fail at once, with the same reasons as before (`release_tag_missing`, `release_clone_failed`, `release_commit_missing`, `release_sha_mismatch`).

What this means for consumer repos: nothing to do; the retries arrive with the next workflow sync.
