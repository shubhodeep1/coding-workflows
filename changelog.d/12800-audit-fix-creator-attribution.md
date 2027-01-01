<!-- changelog: fixed -->
- **The daily issue/PR audit no longer credits its own fix issues to a person.** An issue whose body starts with the `ai:audit-fix:v1` marker, filed by a trusted author, is now credited to the `issue-pr-audit-fix` automation and counted as `issue_pr_audit_fix_issue_clean` instead of `human_issue_clean`.

Until now the audit recognised the marker only to track its own fix plans, so the report showed these issues as "creating automation: none (person)" and their waste signals were counted against a person. The marker still counts only on an issue (never a pull request), only as a whole line and only for the pipeline login or an OWNER, MEMBER or COLLABORATOR author; it is not read for a redacted repository. Refs #12800.
