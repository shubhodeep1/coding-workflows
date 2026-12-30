<!-- changelog: fixed -->
- **A passed project validation is now credited to the commit it tested when the poller merged the default branch right before starting it.** Projects no longer repeat a full validation after every pass while the default branch keeps moving.

When a validation passed but the integration branch had moved meanwhile, the orchestrator poller started a new run for the new head. Right before that start it merges the default branch into the integration branch, but it recorded the head it had read before the merge. The next pass was then compared with the wrong commit and thrown away as "Integration head moved during validation". In tele-funtoken-msg-scoring project #7234 this discarded a pass of the branch's current head on 2026-12-30, after a run of 3,932 seconds. The poller now records the head after its own merge.

What this means for operators: a project that posts "Runtime validation passed" goes on to its final merge, unless a new commit really landed during the run.
