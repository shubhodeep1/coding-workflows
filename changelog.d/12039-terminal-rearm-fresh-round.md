<!-- changelog: changed -->
- **A review re-armed on an unchanged terminal head now runs the reviewers and the editor.** Refs #12039.

  - The review gate exports `terminal_rearm_reason` (`force_review`, `final_ci_failed` or `stall_retrigger`; empty otherwise and on any skip), and the "Restore same-head partial resume state" step receives it as `AUTOFIX_GATE_TERMINAL_REARM_REASON`.
  - When the cached same-head state is terminal and a reason is set, the step records the reason in that cached marker first, then starts a fresh round (`AUTOFIX_RESUME_STATE=fresh`, round 0, nothing restored) and logs `AUTOFIX_RESUME_REARM`. A re-armed run that ends without partial finalize therefore still counts as re-armed. Partial finalize removes that head's old `round-<n>` folders when it writes the re-armed run's first marker. Resumable states restore as before.
  - `partial_finalize.json` gains `rearm_reason`, carried forward through continuation rounds, so `force-review` still gives one full review per head; `final_ci_failed` and `stall_retrigger` stay one re-arm per new marker and keep a recorded `force_review`. A marker written after the editor moved HEAD carries no `rearm_reason`.

What this means for consumer repos: nothing to do.
