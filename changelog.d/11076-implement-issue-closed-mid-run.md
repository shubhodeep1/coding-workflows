<!-- changelog: fixed -->
- **The implement run no longer opens a PR for an issue that closed during the run.** Refs #11076. `Push branch` in `.github/workflows/implement.yml` re-reads the issue just before any push; when it is now closed, the run logs `IMPLEMENT_ISSUE_CLOSED_MID_RUN issue=<N> outcome=skipped_pr`, pushes nothing, skips the PR and the attempt-journal entry, and ends successfully with no failure comment or alert. A failed read keeps the old behaviour (push and open the PR). Incident: tele-funtoken-msg-scoring issue 6349 was closed as a duplicate mid-run and still got PR 6357, which cost a review round.

What this means for consumer repos: nothing to do.
