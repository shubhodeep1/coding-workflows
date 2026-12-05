<!-- changelog: added -->
- **A pinned promote cycle now ends its pin early when the cycle's own reviews keep dying from runner crashes and `main` already has newer code.** Refs #10679, Refs #10660, Refs #10661 (issue #10711).

  - The poller counts review runs of the cycle's wave PRs (and final-CI runs of its final PR) that died from runner infrastructure loss since the freeze (a "runner lost communication" / "shutdown signal" annotation, or `failure_class=memory_limit`). At `PROMOTE_CYCLE_INFRA_CRASH_LIMIT` such runs (default `3`; `0` turns it off), when `main` is ahead of the candidate, it deletes the `promote-cycle-frozen` tag, posts one "⚠️ Pin released early" comment, logs `PROMOTE_CYCLE_PIN_RELEASED reason=infra_crash_limit` and sends one WARNING alert. `promote-candidate` then follows `main` again on the follower's next run.
  - The old candidate is never promoted: the verifying run defers the promotion as `pin_released` (`PROMOTE_CYCLE_PROMOTION_SKIPPED reason=pin_released detail=infra_crash_escape`), the remaining wave work still finishes, and the next cycle pins a fresh candidate from `main`.

What this means for consumer repos: nothing changes unless a repository runs the pinned promote cycle; set the repository variable `PROMOTE_CYCLE_INFRA_CRASH_LIMIT=0` to keep waiting for the follower's age limit.
