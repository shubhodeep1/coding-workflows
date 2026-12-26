<!-- changelog: fixed -->
- **A failure workflow heal could not explain now pages when it happens again.** Refs #11688 (issue #11705).

  - On 2026-12-22, review runs that crossed the 64 MiB snapshot limit failed again and again, and no alert reached the owner. Workflow heal had classified the failure `inconclusive` (#11688) and recorded each repeat at DEBUG, while the review workflow's own alert was DEBUG on the assumption that heal would page.
  - A repeat report on a heal issue classified `inconclusive` now sends one Telegram ERROR per heal issue. It names the workflow, the failure reason, the affected items, the heal issue and the failed run. This applies on both the duplicate path and the duplicate-issue gate path. Later repeats stay DEBUG, and so does a repeat on a diagnosed heal issue.
  - The "sent" record is a marker line in the occurrence comment the report already writes, so this adds no extra comment. When that marker cannot be read, the ERROR is sent anyway. Log line: `WORKFLOW_HEAL repeat_inconclusive_alert`.
