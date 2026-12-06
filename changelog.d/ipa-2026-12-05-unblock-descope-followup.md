<!-- changelog: changed -->
- **A project descope by the unblock judge now files a follow-up issue for the scope it drops.** Refs #10719 (finding AUD-003; issue #10772).

  - The judge prompt asks a `descope` on an item of an orchestrator project for `dropped_scope`, a short line naming the dropped child issues and what they delivered. `scripts/unblock_ledger.py` keeps the field for `descope` (cleaned and capped), and `scripts/unblock_actions.py` adds one `Follow-up to #<item>: ...` issue after the fix-up request. Its body names the dropped scope and the descope reason and ends with `Refs #<tracking>`; auto-close keywords are removed from the model text.
  - Fail open: a project descope without `dropped_scope` keeps today's operations and logs `UNBLOCK_DESCOPE_FOLLOWUP ... outcome=skipped reason=dropped_scope_missing`; the verdict stays valid. Standalone descopes, security issues and untrusted pull requests are unchanged. No new GitHub API call.
  - Switch: `UNBLOCK_DESCOPE_FOLLOWUP_ENABLED` (default `true`; `false` keeps today's operations). It is read in the script only and not yet forwarded from a repository variable.

What this means for consumer repos: after the next `@stable` sync, scope that the unblock judge drops from an orchestrator project is recorded as an open follow-up issue instead of only a note, so the tracking issue no longer reads as fully delivered.
