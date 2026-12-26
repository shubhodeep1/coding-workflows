<!-- changelog: fixed -->
- **The issue/PR audit credits marker-identified pipeline issues to the automation that filed them.** Refs #11924.

  - `creating_automation()` (`scripts/issue_pr_audit.py`) now matches whole-line body markers after branch, orchestrator and heal attribution: `AI_REVIEW_UNREACHABLE_FOLLOWUP pr=` (`review-unreachable-followup`), `ai:unblock-fixup:v1` (`unblock-judge`), `check-failure-triage:fp=` (`check-triage`), `ai:ci-budget:v1` (`ci-budget-watch`) and `ai:security-finding:` (`security-audit`). These issues no longer count as created by a person or under `human_issue_clean`.
  - A marker counts only on an issue whose author is the pipeline login or has an `OWNER`/`MEMBER`/`COLLABORATOR` association, because body text is untrusted. Pull requests keep their branch-based attribution.
  - Newly attributed issues can now get the `fast_close` and `noop` waste signals, so flagged counts may rise slightly on the first audit run after this change.
