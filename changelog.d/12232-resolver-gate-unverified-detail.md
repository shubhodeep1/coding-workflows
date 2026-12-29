<!-- changelog: fixed -->
- **The conflict resolver now logs why its pre-push test gate result was unverified.** (issue #12232).

  - After the existing `PREPUSH_TEST_GATE phase=resolver outcome=...` line, `scripts/review_conflict_resolve.sh` reads the newest gate `result.json` and, only when the result is unverified (or lists unverified units), prints one `PREPUSH_TEST_GATE phase=resolver_detail status=... unverified=N not_run=N|unknown selected=N|unknown elapsed_secs=N|unknown unverified_reasons=...` line and up to 50 `PREPUSH_TEST_GATE phase=unverified item=... reason=...` lines, then one `phase=unverified outcome=truncated omitted=N` line for the rest.
  - The file is read only when it is a regular, non-symlink file of at most 1 MiB. Values are untrusted test output: control characters are dropped, the legacy `##[` workflow-command syntax becomes `#_[`, whitespace becomes `_`, values are cut to 200 characters, reason tokens are filtered to `[a-z_]` and cut to 64 characters, and a count that is not a finite, non-negative number prints as `unknown`. Any read or parse error prints nothing.
  - The gate verdict, the combined-resolution guard and every existing log line are unchanged; pass, fail and skipped results that list no unverified units print no new lines.

What this means for consumer repos: nothing to do.
