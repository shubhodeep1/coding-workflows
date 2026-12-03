<!-- changelog: changed -->
- **The non-retryable backfill skip line now names the failure class.** Refs #10290 (issue #10294). Each `WORKFLOW_HEAL_NON_RETRYABLE_BACKFILL pr=<n> outcome=skip reason=<reason>` line now ends with ` failure=<class>` (for example `failure=timeout` on a `reason=retryable` skip), or ` failure=none` when the selector found no class or the value fails the allowlist. Existing tokens keep their order; no new API calls.

What this means for consumer repos: log-only; after the next `@stable` sync the backfill job's skip lines show which failure class kept a PR out of the backfill.
