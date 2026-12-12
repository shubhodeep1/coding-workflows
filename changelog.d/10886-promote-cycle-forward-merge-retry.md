<!-- changelog: added -->
- **The daily promote cycle is retried the same day once the forward-merge PR lands.**
  - When the cycle skips with `base_not_ancestor` because the `stable` branch holds a commit `main` lacks (`ref=heads/stable`), the cycle job now runs the marker step "Record forward-merge-pending skip for the poller retry" (`PROMOTE_CYCLE_RETRY_MARKER cause=forward_merge_pending`).
  - The orchestrator poller's existing retry step resolves the `heads/stable` branch tip (not the release tag of the same name) and reads `compare/main...<branch sha>` (two REST reads, only for a due candidate with that marker), and dispatches `cycle_retry=true` once the `stable` branch is `behind` or `identical` to `main` again, logged as `PROMOTE_CYCLE_RETRY outcome=dispatched ... reason=forward_merge_landed`. Before that it logs `outcome=forward_merge_pending ... status=<status>`; a failed read logs `outcome=read_failed lookup=branch` or `lookup=compare` and dispatches nothing.
  - These retries keep the existing gates (no active cycle run, a skip 60 minutes to 24 hours old, the runner-wait check) and count under the existing `PROMOTE_CYCLE_GATE_CANCEL_RETRY_MAX` cap.
  - New switch `PROMOTE_CYCLE_FORWARD_MERGE_RETRY_ENABLED` (default `true`); `false` restores the previous behaviour.

What this means for consumer repos: nothing changes; the promote cycle runs in coding-workflows only.

Refs #10886, Refs #10874, Refs #10527.
