<!-- changelog: changed -->
- **The unblock judge no longer closes a nothing-to-implement issue blind when its verify failed.** Refs #10719 (finding AUD-001; issue #10728).

  - On the no-wait path (no fix-up wait, or a wait that ended before the block), `scripts/unblock_judge.sh` now reads the `Verify: ` note of the newest trusted "Planning blocked" comment. A `failed` or `timeout` note, with or without a detail, gets a normal judge round instead of a close, logged as `UNBLOCK_JUDGE ... fixup=none op=nothing_to_implement outcome=skip reason=verify_failed`.
  - Unchanged: the `env_red` and `no_tests` notes, the pass note and blocks with no `Verify: ` line still close; the fix-up wait close, the verified close and the orchestrator close are unchanged. No new GitHub API call.
  - Switch: `UNBLOCK_NOTHING_TO_IMPLEMENT_FAILED_VERIFY_HOLD_ENABLED` (default `true`; `false` restores the old close). It is read in the script only and not yet forwarded from a repository variable.

What this means for consumer repos: after the next `@stable` sync, a nothing-to-implement issue whose plan-run verify found failing or timed-out tests is judged by the unblock judge instead of being closed as completed.
