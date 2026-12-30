<!-- changelog: fixed -->
- The unblock judge's cancel path now reads each fix-up issue through `gh_retry`, so a transient GitHub error (5xx, connection reset) is retried up to `GH_RETRY_MAX_ATTEMPTS` instead of ending the cancel with `read_failed`. A 404 (deleted or transferred fix-up) is still tried once and skipped, and a persistent failure still ends with `read_failed`. No new settings or log lines.

Refs #12591
