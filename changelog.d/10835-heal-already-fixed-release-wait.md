<!-- changelog: changed -->
- **A consumer item whose failure is already fixed on `stable` now waits for the wrapper sync instead of escalating to `ai:needs-human`.** Refs #10803, Refs #10796 (issue #10835).

  - When the workflow failure heal verifies an `already-fixed` claim for a consumer plan or implement item and the consumer's `ai-<phase>.yml` wrapper pin does not contain the fix, the intake parks the item in `ai:waiting-on-dependency` with a trusted release wait that records the fix commit. It never adds `ai:needs-human`, and clears it only when standalone stall exhaustion added it for the same phase.
  - The poller's "Resume dependency waits" step resumes the item once the wrapper pin contains the fix: `/approved` (after the `ai:implementing` -> `ai:awaiting-approval` swap) for an implement item, `/answer` for a plan item. The existing `DEPENDENCY_WAIT_ESCALATE_DAYS` escalation still applies.
  - Standalone stall recovery skips an item whose newest trusted wait is such a pending heal wait (`STALL_SKIP reason=heal_release_wait_pending`).
  - Fail open: an unreadable wrapper pin or compare parks nothing and leaves today's behaviour.
  - Safety: the park reads the consumer's own `DEPENDENCY_WAIT_RESUME_ENABLED` variable, binds to the diagnosed run's phase and runs, skips heal targets other than `stable`, and declines when the plan changed since the last approval. A human latch added during the wait holds the resume, and the stall-recovery skip ends on switch-off, a manual `/approved` or `/answer`, or after `DEPENDENCY_WAIT_ESCALATE_DAYS`.

What this means for consumer repos: nothing to configure. After the next wrapper sync, items like these resume on their own once a later sync brings the fix; `DEPENDENCY_WAIT_RESUME_ENABLED=false` turns the park and the resume off.
