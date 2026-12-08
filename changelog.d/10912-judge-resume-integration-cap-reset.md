<!-- changelog: changed -->
- **`/judge_resume --reset-recovery` and `--force` now clear the integration resolver's lifetime dispatch cap.** Refs #10453 (issue #10912).

  - When a project failed because the integration resolver hit `INTEGRATION_CONFLICT_LIFETIME_MAX` (`integration_sync_last_error` reads `lifetime dispatch cap (N) reached`), `--reset-recovery` or `--force` now also reset `integration_conflict_total_dispatches`, `integration_conflict_unresolved_ticks` and the resolver cooldown clock `integration_conflict_dispatch_ts` to 0 and set `integration_sync_status` to `conflict`, so the next conflicted sync sends the resolver again. The resume comment's `Counter handling:` line shows `integration_conflict_total_dispatches: reset (N -> 0)`, and the poller logs `JUDGE_RESUME_INTEGRATION_CAP_RESET ... outcome=reset|disabled|write_failed`. The cap still applies after the reset.
  - Switch: `JUDGE_RESUME_INTEGRATION_CAP_RESET_ENABLED` (default `true`). Set it to `false` to keep the counters on resume; any value other than `true` or `false` also turns it off and logs a warning.

What this means for consumer repos: after the next `@stable` sync, a project stopped by the integration lifetime dispatch cap can be resumed with `/judge_resume --reset-recovery` without waiting for a mergeable final PR. Set the repository variable to `false` to keep the old behaviour.
