<!-- changelog: fixed -->
- **The daily issue/PR audit attributes more pipeline producers and stops flagging activation-log PRs as duplicates.** Refs #12099 (audit AUD-005).

  - `creating_automation` (`scripts/issue_pr_audit.py`) now names CI budget watch issues (`ci-budget-watch`), review-loop follow-ups (`review-unreachable-followup`), unblock-judge follow-ups and fix-ups (`unblock-judge`) and eager orchestrator PRs on `orchestrator/project-<n>` heads (`orchestrator`), instead of attributing them to a person. Body markers count only for a trusted author (owner, member, collaborator or the pipeline login).
  - `duplicate_title` no longer flags two `chore: activation log updates` PRs (`FIXED_SESSION_TITLES`) on known, different head refs; against another PR in the window, the same head, an unknown head, or any other shared title is still flagged. Against items known only from the state (title hash only, no head or PR flag), the fixed title is never flagged.
  - In a redacted (private) repository the new body markers are not read, so they add no `noop`/`fast_close` signal and no producer clean category to the public report.
  - `fast_close` now skips delivered issues (`ai:merged`, or a validated tracking issue), the same exemption `noop` already had, so a producer issue the merged-PR sweep closes is not counted as waste.

What this means for consumer repos: nothing to do; the change only affects the advisory audit report.
