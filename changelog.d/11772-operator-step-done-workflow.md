<!-- changelog: added -->
- **Dispatch-only workflow that marks named operator-step entries done.** Refs #11183 (issue #11772).

  - New `.github/workflows/operator-step-done.yml` (`workflow_dispatch` only) runs the new `scripts/operator_step_issue.py done-batch` subcommand with `GH_PAT` and `AI_COMMENT_SIGNING_SECRET`, so the daily activation audit can tick entries the pipeline posted with a signed comment, in this repository or a registered consumer.
  - The whole list (1 to 50 `{repo, key, head, reason}` objects) is validated before any API call; an entry whose signature does not verify is never ticked and turns the run red (exit 2). How `done`, `resolve` and `tick` decide is unchanged.
  - New log prefix `OPERATOR_STEP_DONE_BATCH`.

What this means for consumer repos: nothing to do; the workflow runs only in coding-workflows and is not synced to consumers.
