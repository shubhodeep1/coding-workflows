<!-- changelog: fixed -->
- **A merge-lease holder that waited on an earlier holder is re-dispatched by the next merge-lease tick once that holder has left.** Refs #10522 (issue #10571).

  - Before, such a holder got no wait label, so only the 30-minute review sweep retried it while it kept its lease slot and held back every queued PR that shared a path with it (PR #10522 kept its slot 1 h 32 min after its blocker merged).
  - The multi-holder tick now re-dispatches the review of a kept holder whose head-gate is green, that has nothing running in the tick's existing run listing (the tick adds no listing of its own; on a tick without one the review sweep still retries), and that no earlier holder blocks any more, at most once per PR head per hold (recorded as a `redispatch=` line in the lease record). Each decision logs `MERGE_LEASE_HOLDER_REDISPATCH pr=<n> base=<b> head=<sha> outcome=dispatched|skipped reason=<token> blocker=<n|->`.
  - Switch: `MERGE_LEASE_HOLDER_REDISPATCH_ENABLED` (default `true`). Any other value keeps today's behaviour.

What this means for consumer repos: after the next `@stable` sync, PRs held back by an earlier lease holder are re-dispatched by the first poll tick after that holder leaves that already lists active runs (for example while merge-queued PRs wait on the base), instead of waiting for the review sweep; on other ticks the sweep still retries them. Set the repository variable to `false` to keep the old behaviour.
