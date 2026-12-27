<!-- changelog: added -->
- **The daily issue/PR audit flags an issue closed after only a partial delivery.** (issue #12101, AUD-003)

  - New tier-1 waste signal `partial_delivery_closed` in `scripts/issue_pr_audit.py`: an issue closed `completed` while a merged pull request by a trusted author (OWNER, MEMBER, COLLABORATOR or the pipeline login) in the same run's window names it in its `ai:partial-delivery:v1` marker. A pull request with more than one marker line counts as a full delivery, as in `scripts/partial_delivery.py`.
  - Closes made by a pull request and the `ai:merged` label are not exempt, so the case that was classified clean before (issue #10660, PR #10661) now reaches deep review.
  - No new GitHub API calls: the marker is read from the bodies the window listing already holds. Redacted (private) repositories get no signal, so body-derived facts stay out of the public report.

What this means for consumer repos: nothing to do.
