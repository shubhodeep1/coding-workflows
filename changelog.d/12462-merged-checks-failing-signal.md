<!-- changelog: added -->
- **The daily issue/PR audit flags a pull request merged with failing checks.** (issue #12462, AUD-003)

  - New tier-1 waste signal `merged_checks_failing` in `scripts/issue_pr_audit.py`: a merged pull request whose check rollup is `FAILURE` or `ERROR`. Before, such a pull request (for example PR #12401) was classified clean.
  - The rollup is read at audit time from the pull request's last commit, not at merge time. A stale superseded `[delta]` failure left on that commit while `ci/final` passed can raise a false alarm; the deep review clears it.
  - Trusted orchestrator integration pull requests (`orchestrator/project-<n>` heads by the pipeline login or an OWNER, MEMBER or COLLABORATOR) are exempt. `SUCCESS`, `PENDING`, `EXPECTED` and an unknown rollup are never flagged.
  - No new GitHub API calls: the rollup is already in the GraphQL detail.

What this means for consumer repos: nothing to do.
