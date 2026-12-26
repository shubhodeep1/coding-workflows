<!-- changelog: fixed -->
- **A validation pass is bound to the commit its run was dispatched for (issue #11892).** Refs #11719, #11710, #11801.

  - `dispatch_validation_workflow` (`scripts/orchestrate_poll_process.sh`) reads the integration head just before it starts a run and stores it as `validation_dispatched_head_sha` in tracking state (`""` when the head cannot be read or the dispatch fails). Every caller (`/revalidate`, harness bounce, stale-pin recovery, fix-up re-dispatch, final-merge auto-resume) dispatches through it.
  - `mark_validation_failed` and `mark_validation_complete` store the history entry for that SHA instead of the branch head at verdict time (new optional 7th argument `sha_override` on `append_validation_history_for_current_sha`; the six-argument form is unchanged).
  - When the head moved during the run, `mark_validation_complete` stores the pass for the tested commit only, swaps `ai:validated` for `ai:validating`, skips the security pass and final merge, and dispatches one validation for the new head in the same cycle (no failed cycle is counted). The re-dispatches are bounded per cycle by `MAX_VALIDATION_DISPATCHES_PER_CYCLE` (`validation_head_moved_redispatch`); past the bound the project goes back to the judge (`VALIDATION_DISPATCH_CAP outcome=head_moved_exhausted`). #11801 final-merge retry entries keep their own head check.
  - Projects in flight without the field keep today's behaviour. New log prefix `VALIDATION_HEAD_BINDING`.

What this means for consumer repos: nothing to do. A push to the integration branch during a validation run now gets validated before the final merge.
