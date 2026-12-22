<!-- changelog: changed -->
- **The conflict resolver's `RESOLVER_TERMINAL` line now names the head and base commits.** Refs #11680.

  - `scripts/review_conflict_resolve.sh` appends `head=<12 hex|unknown> base=<12 hex|unknown>` after `integration_sync=`. `head` is the PR head and `base` is `MERGE_HEAD` (else `origin/<BASE_BRANCH>`), read once at resolver start. Earlier keys keep their names and order.
  - `scripts/collect_workflow_logs.py` stores the two values only when they are 12 lowercase hex characters or `unknown`; older lines still parse.
  - This shows from logs alone whether repeated `exit_class=provenance` failures ran on the same head and base or on a new base each time.

What this means for consumer repos: two extra tokens on an existing log line; no configuration or behaviour change.
