<!-- changelog: changed -->
- **A duplicate review finding on a file the autofix editor cannot change no longer opens its own follow-up issue.** Refs #11993

  - A non-security finding the review consolidator classified `duplicate-of:<NNN>` on such a file is now recorded `accepted-residual` and listed under "Author-side notes" in the editor-summary comment (with the suffix "duplicate of review finding NNN") when its parent finding of the same round is carried elsewhere: in the editor input, held for security, or in the unreachable follow-up issue.
  - A parent that is missing, ambiguous, CI-exempt, itself an author-side note or itself a duplicate keeps today's follow-up. Security findings and findings already recorded `unreachable` are unchanged.
  - The `REVIEW_UNREACHABLE` log line gains `duplicate=<n>` on both the enabled and disabled lines.
  - Off switch `REVIEW_UNREACHABLE_SKIP_DUPLICATE` (default `true`, job environment only); `false` restores the earlier behaviour for fresh findings.

What this means for consumer repos: nothing to do.
