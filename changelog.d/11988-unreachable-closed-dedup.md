<!-- changelog: fixed -->
- **Review findings already filed in a closed follow-up issue are no longer filed again.** When the review ledger has lost the follow-up number and no open follow-up matches, the review editor stage now also searches the PR's closed follow-ups by title. Findings whose ledger id was already filed there by the pipeline are skipped and recorded against that closed issue. Only the remaining findings, if any, open a new follow-up.
  - The `REVIEW_UNREACHABLE` log line gains `skipped_already_filed=<n>` and the outcome `already_filed`.
  - A failed search still creates the follow-up with every finding, so no finding is lost.
  - Off switch: `REVIEW_UNREACHABLE_FOLLOWUP_CLOSED_DEDUP_ENABLED=false` in the job environment (default `true`).

What this means for consumer repos: nothing to do.

Refs #11988
