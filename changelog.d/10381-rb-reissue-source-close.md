<!-- changelog: fixed -->
- **A review-blocked "close and reissue" now closes the original standalone issue once the replacement exists.** Refs #9678, Refs #9889 (issue #10381).

  - Before, the review workflow's review-blocked judge closed the PR, labelled the linked issue `ai:closed` and opened a replacement issue, but left the original issue open for good. Now it closes each standalone linked issue as "not planned", with a comment naming the closed PR and the replacement, only after the replacement issue was created. If the replacement could not be created, the original stays open as before. Issues that belong to an orchestrator wave (`ai:orchestrator-managed` / `ai:orchestrator-tracking`) stay open and remain with the poller, so wave accounting and replacement adoption are unchanged.
  - Backstop: the poller's close sweep now also closes an open `ai:closed` issue that has no open linked PR, no active pipeline run and a replacement issue (from the review-blocked judge) that cross-references it. It runs on every tick, including idle ticks. Switch: `CLOSE_SWEEP_REISSUED_AI_CLOSED_ENABLED` (default `true`; set it to `false` in the poll step's environment to turn the backstop off).

What this means for consumer repos: after the next `@stable` sync, issues replaced by the review-blocked judge no longer stay open with `ai:closed`; existing ones are closed by the next poller tick.
