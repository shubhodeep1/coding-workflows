<!-- changelog: added -->
- **README documents the read-only GitHub App token and its rollout.** Refs #12405 (Phase 3, step 11 of `docs/plans/github-app-read-allowance-plan.md`). The `#### Variables` table now lists `GH_APP_READ_ENABLED` and `GH_RETRY_READ_ROUTING_ENABLED` (both default `false`), and a new `#### Read-only GitHub App token` subsection explains where the App key lives (only in the broker Worker), which repositories a token covers, why a missing App, broker or token never fails a job, which log lines to watch, and the rollout order. Creating the App, setting the Worker secret, deploying the broker and turning either switch on each need the owner's go.

What this means for operators: nothing changes until the owner turns a switch on.
