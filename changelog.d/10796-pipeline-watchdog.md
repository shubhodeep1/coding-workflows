<!-- changelog: added -->
- **State-based pipeline watchdog: items the pipeline should move but does not are now caught without a block label.** Refs #10796

  - Each poll tick (full and idle), `scripts/pipeline_watchdog.py` classifies every open issue and pull request by who it waits on: the pipeline, a person, a release or time. Trackers, orchestrator-managed items, E2E fixtures, drafts, `[skip ai]` titles and items with a run in progress never count.
  - Pipeline-owned stalls go into existing recovery only. An issue that never entered the pipeline is enrolled in the standalone `no_labels` ladder (trusted authors, created in the last 72 hours). A dedicated-handler phase past its budget, an auto-merge PR blocked on a failed or missing required check, and a PR capped by the review fingerprint cap go to the unblock judge through a trusted routing marker and the new `watchdog-stall` stop. An auto-merge PR whose branch is behind gets the conflict sweep's guarded update-branch call. A failed phase run that left no label gets the phase's existing failure label.
  - A stall that survives two routed attempts, or a standalone stall ladder that ends in `escalate_human`, sends one `pipeline_stall` heal report (a new heal-intake source kind keyed on kind, reason and phase only).
  - Person and release waits are listed in the step summary and in the watchdog state file, and are never acted on.
  - An item held by the daily audit (`ai:audit-hold:v1` with no `state=`) is listed as waiting and never routed, and no stall report is sent for an item an open `ai:audit-fix` issue already covers.
  - New log lines: `PIPELINE_WATCHDOG` (one per tick) and `PIPELINE_WATCHDOG_ROUTE` (one per routed item).

What this means for consumer repos: the watchdog is on after the next `@stable` sync, capped at 5 routing writes per tick. `PIPELINE_WATCHDOG_ENABLED=false` turns it off, and `PIPELINE_WATCHDOG_DRY_RUN=true` keeps detection without routing.
