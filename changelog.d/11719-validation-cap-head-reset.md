<!-- changelog: fixed -->
- **A fix merged into the integration branch is validated without `/revalidate`.** The validation dispatch cap (`MAX_VALIDATION_DISPATCHES_PER_CYCLE`) counted verdict-less runs per cycle whatever commit they tested, so after three cancelled runs a merged fix was never validated and the project was parked with `ai:harness-broken`.

  - The poller now stores the integration branch head of each validation dispatch (`validation_last_dispatch_head_sha`). When the live head differs at the cap check, the per-cycle count restarts at 1 for the new head, and the change is logged as `VALIDATION_DISPATCH_HEAD outcome=reset`.
  - Head restarts are bounded by the new poller setting `MAX_VALIDATION_HEAD_RESETS_PER_CYCLE` (default `3`; `0` turns restarts off), so one cycle runs at most 12 verdict-less validations with the defaults.
  - Three verdict-less runs on the same commit still park the project. An unreadable head, or state written before this change, keeps the old cap. The cap message now names the integration head.

What this means for consumer repos: nothing to do. Projects already parked need one `/revalidate`.

Refs #11719
