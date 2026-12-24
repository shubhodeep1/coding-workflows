<!-- changelog: fixed -->
- **The poller sees running workflow runs again.** The poller's shared list of workflow runs had been empty on every tick since at least 2026-12-03, in this repository and in consumers, so every "is a run already working on this item?" guard answered "no". For example, the pipeline watchdog labelled #11943 `ai:review-autofix-failed` while its review run was still running (#11947). The cause was the size of the run rows: the 20 completed rows alone were over Linux's 128 KiB limit for one command argument, so the join failed and an empty list was recorded as a live read.

The poller now keeps only the fields its checks use (about 600 bytes per row instead of about 13 KB) and joins the lists through files. A join that still fails, or a live list with no rows, now counts as unverifiable instead of "nothing is running", and an empty cached list is no longer trusted.

What this means for operators: these holds work again while a run is active, and each one ends when the run completes or passes its cutoff:
- stall recovery skips items with a fresh run (until the run ends or passes `STALL_THRESHOLD_MINUTES` / `REVIEW_RUN_MAX_RUNTIME_MINUTES`);
- the pipeline watchdog skips items with an in-progress run or a queued run under 24 hours;
- review re-dispatch waits while a review run is in flight (bounded by `REVIEW_RUN_MAX_RUNTIME_MINUTES`);
- the check-triage close waits while a clarify run for the issue is not completed, and while the run list cannot be verified (until a tick with a verified list);
- the head-desync pass skips PRs with an active review run (until the run ends or a queued run passes `ZOMBIE_RUN_MAX_QUEUED_HOURS`);
- concurrency caps in `.github/ai/concurrency_caps.yml` now count running runs.

Queued runs older than `ZOMBIE_RUN_MAX_QUEUED_HOURS` (default 24) never hold an item; the check-triage close hold and the head-desync pass now apply that filter too.
