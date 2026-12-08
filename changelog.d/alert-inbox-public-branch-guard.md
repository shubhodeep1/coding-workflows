<!-- changelog: security -->
- **The alert inbox no longer stores consumer alerts on its public branch.** The intake now writes only alerts raised in coding-workflows itself; a valid alert from any consumer is dropped before anything is written.

coding-workflows is public and every repository in `.github/ai/consumer_repos.json` is private. With `capture_enabled: true` on its way to `@stable`, each consumer's pipeline alerts (repository names, issue and PR titles, error text) would have been committed to the public `ai/alert-inbox` branch. `scripts/alert_inbox_store.sh`, run by `.github/workflows/alert-inbox-intake.yml` from `main` whatever release a consumer runs, now validates the record as before and then, for any `source_repo` other than coding-workflows, logs `ALERT_INBOX store outcome=skipped reason=source_not_self` and exits 0 with no API call and no Telegram notice. The log line names neither the repository nor the message. Records from unregistered repositories are still rejected as `source_repo_not_allowed`.

| The numbers that matter | Value |
| --- | --- |
| Private consumers whose alerts were headed for the public branch | 7 |
| Records on `ai/alert-inbox` from a consumer before this change | 0 |

What this means for operators: consumer alerts keep reaching Telegram exactly as today, because `route_warning_error_to_inbox` is still `false`. Leave it off until consumer alerts have a private inbox; with routing on, a consumer's WARNING and ERROR alerts would go to the inbox only and then be dropped here.
