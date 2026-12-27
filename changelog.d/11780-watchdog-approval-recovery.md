<!-- changelog: fixed -->
- **An approved plan is no longer dropped without a trace.** Refs #10796 (issue #11780).

  - The plan workflow adds `ai:awaiting-approval` and confirms it before it removes `ai:planning`, and posts no automatic `/approved` while that label is missing after one repair, so a plan can no longer leave its issue with no phase label (#11076).
  - The pipeline watchdog has two new kinds. Kind 8 puts `ai:awaiting-approval` back on a trusted issue that has a plan but no phase label (`PIPELINE_WATCHDOG_NO_PHASE_MINUTES`, default 120). Kind 9 repeats a trusted `/approved` that is newer than the issue's plan but never started an implementation (#11279, #11207), at most `PIPELINE_WATCHDOG_ROUTE_ATTEMPTS_MAX` times, then sends the existing heal report (`PIPELINE_WATCHDOG_APPROVAL_UNUSED_MINUTES`, default 360). It never creates an approval of its own, and it leaves alone items on a stop label, a plan hold, `ai:owner-approval-required` or a refusal only the owner can clear.

What this means for consumer repos: nothing to do; set `PIPELINE_WATCHDOG_NO_PHASE_MINUTES=0` or `PIPELINE_WATCHDOG_APPROVAL_UNUSED_MINUTES=0` to turn a kind off.
