<!-- changelog: added -->
- **Alert triage recognises fleet outages and can roll back stable or hotfix it.** Refs #9394 (plan `docs/plans/alert-triage-auto-heal-plan.md`, Phase 6, decisions Q12-Q15).

  - An alert that at least `ALERT_TRIAGE_FLEET_MIN_REPOS` (default `3`) consumer repositories report within `ALERT_TRIAGE_FLEET_WINDOW_MINUTES` (default `120`) is a fleet group, classified by the host before any model call: `release_regression` only when every report runs the current stable release, the first report is after that release was published and nothing failed on the previous release; otherwise `fleet_environmental`. Log prefix `ALERT_TRIAGE_FLEET`.
  - `release_regression` dispatches `rollback-stable.yml` only with `ALERT_TRIAGE_AUTO_ROLLBACK_ENABLED=true` (default `false`), at most once per 24 hours and never under an active or unreadable stable hold; otherwise it escalates.
  - `fleet_environmental` dispatches `alert-self-fix.yml` with the new `stable_hotfix` input only with `ALERT_TRIAGE_STABLE_HOTFIX_ENABLED=true` (default `false`), once per 24 hours per outage, and sends one fleet-outage notice. The fix lands on `main` first (or reuses a commit already merged there), is cherry-picked onto `stable` as a PR labelled `ai:stable-hotfix` (a conflict escalates), and once that PR merges the hourly triage run dispatches the full `test-and-mark-stable.yml` gate on `stable`; a failed gate escalates.

What this means for consumer repos: nothing changes until an operator turns on one of the two new switches.
