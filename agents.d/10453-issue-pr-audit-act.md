<!-- agents: section="Stable log prefixes (contractual)" -->
- `ISSUE_PR_AUDIT_REPO` (`scripts/issue_pr_audit.py classify`, #10153): `repo=<owner/repo|private:<hash>> items=<n> flagged=<n> blocked=<n> outcome=<ok|read_failed> [trackers=<n>]`; `trackers=` (open tracker items skipped, #10454) is appended only to the `outcome=ok` line.
LOG_PREFIX.name=ISSUE_PR_AUDIT_REPO
