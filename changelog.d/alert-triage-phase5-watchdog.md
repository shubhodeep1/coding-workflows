<!-- changelog: added -->
- **A daily watchdog pages when the hourly alert triage stops working.** Refs #9394 (plan `docs/plans/alert-triage-auto-heal-plan.md`, Phase 5, decision Q11).

  - New step "Alert triage watchdog" in `workflow-log-analysis.yml` job `collect-logs`, after the stage switch steps (daily `0 6 * * *` and dispatch; no new job) runs `scripts/alert_triage_watchdog.sh`.
  - With `ALERT_TRIAGE_ENABLED=true` and `alert-triage.yml` present, it makes one runs-list call and one fetch of `ai/alert-inbox`, and sends one direct Telegram ERROR (not captured to the inbox) when the last successful triage run, or the oldest unprocessed inbox record, is older than `ALERT_TRIAGE_WATCHDOG_STALE_HOURS` (default `3`), or none of the 5 newest runs succeeded.
  - A read failure is logged and never pages by itself (when the other check is stale, the message says the read failed); the step fails open. Log prefix `ALERT_TRIAGE_WATCHDOG`.

What this means for consumer repos: nothing changes unless `ALERT_TRIAGE_ENABLED=true` and `alert-triage.yml` exists.
