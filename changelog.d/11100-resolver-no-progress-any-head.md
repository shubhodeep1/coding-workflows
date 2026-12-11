<!-- changelog: fixed -->
- **The merge-conflict resolver now stops early on every head when an attempt changes nothing.** Refs #11096. Refs #11095. Refs #11089. (issue #11100)

  - `scripts/review_conflict_resolve.sh` compares the files that still hold conflict markers, with their blob hashes, between consecutive validation-failed attempts. When they are identical (the engine left the conflicted files as they were), the retry loop stops with `RESOLVER_TERMINAL exit_class=no_progress` instead of spending the whole attempt cap. Before, this stop only ran on integration-sync heads with fingerprint violations, so forward-merge PRs from `stable` into `main` used every attempt and the nightly promote cycle skipped (run 48681307493).
  - Each unchanged file is logged as one `RESOLVER_NO_PROGRESS_FILE attempt=<n> prev_attempt=<n-1> path=<p|redacted> blob=<sha|absent|unknown> kind=<kind>` line (first 50 files, then one `truncated=<n>` line).
  - `prompts/conflict-resolver.txt` now tells the model to resolve a conflicted file larger than about 100 KB one conflict hunk at a time with offset reads and targeted edits, and never to rewrite the whole file.

What this means for consumer repos: a conflict-resolver run whose second attempt leaves the same conflicted content exits after 2 attempts with `no_progress`; the `CONFLICT_RESOLVED=false` outcome and exhaustion error text are unchanged.
