<!-- changelog: fixed -->
- **A merge-lease holder that waited on an earlier holder is re-dispatched by the next merge-lease tick once that holder has left.** Refs #10522 (issue #10571).

  - Before, such a holder got no wait label, so only the 30-minute review sweep retried it while it kept its lease slot and held back every queued PR that shared a path with it (PR #10522 kept its slot 1 h 32 min after its blocker merged).
  - The multi-holder tick now re-dispatches the review of a kept holder whose head-gate is green, that has nothing running in the tick's run listing, and that no earlier holder blocks any more, at most once per PR head per hold (recorded as a `redispatch=` line in the lease record). The tick marks a holder it sees waiting on an earlier holder once per hold (`redispatch=<pr>:waited`) and makes its one run listing only for such a holder, so a tick with only healthy holders still makes none. Each decision logs `MERGE_LEASE_HOLDER_REDISPATCH pr=<n> base=<b> head=<sha> outcome=dispatched|skipped reason=<token> blocker=<n|->`.
  - Switch: `MERGE_LEASE_HOLDER_REDISPATCH_ENABLED` (default `true`). Any other value keeps today's behaviour.

What this means for consumer repos: after the next `@stable` sync, PRs held back by an earlier lease holder are re-dispatched by the first poll tick after that holder has left and nothing runs for them (for example once their final CI is done), instead of waiting for the review sweep. Set the repository variable to `false` to keep the old behaviour.
