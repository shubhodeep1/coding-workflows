<!-- changelog: added -->
- **The conflict resolver now logs why a rejected combined resolution retried or parked.** Refs #11632, Refs #11582.

  - When a combined resolution's pre-push gate is `unverified`, `scripts/review_conflict_resolve.sh` prints `RESOLVER_PROVENANCE_COMBINED_PRIOR reason=<reason|none> count=<n>`: the same-head prior-failure reason and count the retry-vs-park decision reads. The decision itself is unchanged.
  - The reason is allow-listed (`^[a-z][a-z0-9_]{0,80}$`) and logged as `none` otherwise.
  - The root cause of the repeated `unverified` gate on #11582 (`jinja2` missing from the review gate image) is still pending.

What this means for consumer repos: one extra log line in review/autofix runs; no behaviour change.
