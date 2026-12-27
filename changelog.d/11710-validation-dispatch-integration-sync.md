<!-- changelog: fixed -->
- **A fix merged to the default branch now reaches a project that is already in validation.** Refs #11628 (issue #11710).

  - The poller merges the default branch into the project's integration branch right before every validation dispatch: the first dispatch of a cycle, a re-dispatch after a run without a verdict, `/revalidate`, and the stale-pin and harness recovery paths. Before, the per-tick sync skipped projects in `validating`, `validation-fixing` and `validation-failed`, so each retry tested the same stale branch.
  - The merge is skipped when the branch already contains the default branch head (read from the compare call the tick already made) and while a validation run for the project is still active, so the validated commit never moves mid-run.
  - A merge conflict holds the dispatch, without spending a validation attempt, until the existing conflict healing resolves it. A transient merge error dispatches as before and logs only the HTTP code.
  - New `INTEGRATION_SYNC_THROTTLE` outcomes with `boundary=validation-<cycle>-<dispatch>`, and `VALIDATION_DISPATCH_CAP outcome=sync_conflict_hold`.

What this means for consumer repos: nothing to do.
