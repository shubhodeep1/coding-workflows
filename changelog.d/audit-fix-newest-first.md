<!-- changelog: changed -->
- **Audit fix plans are filed newest report first, and the open backlog caps filing.** Refs #10602 (issue #11929).

  - `scripts/issue_pr_audit_act.py` walks the audit reports newest first (plans keep their order inside a report); older reports are still filed on later runs. A plan whose title matches one in an older report is filed once, from the newest report, and the older one is `exists` in the same run.
  - New `ISSUE_PR_AUDIT_ACT_MAX_OPEN` (default 10, 0-100, 0 = no limit): each run files at most the limit minus the open `ai:audit-fix` issues, counted from the listing the run already reads (no extra API call). An unknown count keeps the `ISSUE_PR_AUDIT_ACT_MAX_ISSUES` cap alone; plans past the limit are `capped`. Log: `ISSUE_PR_AUDIT_ACT op=backlog open= limit= cap=`.
