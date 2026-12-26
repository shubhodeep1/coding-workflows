<!-- changelog: fixed -->
- **The unblock scan no longer waits up to 6 hours on a hold that is already met.** Refs #10984, Refs #11447 (issue #11531).

  - When a blocked item's newest trusted unblock marker is an open `workflow_run` or `pr_on_branch` hold, the poller reads whether the condition was met: a completed run of that workflow on that branch that started after the hold was posted, or the pull request merged into that branch. A condition met after the hold's last check lifts the `UNBLOCK_JUDGE_RETRY_HOURS` gate once, and the item sorts with the delivered fix-ups (#10984). The other gates (minimum blocked time, a running or recent judge run, one dispatch per tick) still apply.
  - `scripts/unblock_scan.py` gains the `hold-refs` subcommand and the `select --hold-states-file` input. It parses holds with the ledger's own `HOLD_MARKER_RE`, `wait_for_from_ref` and `hold_ref`. Dispatch entries carry `"hold_satisfied": "<kind>"`.
  - Logs: `UNBLOCK_SCAN hold_satisfied=<n> holds=<k>`, ` hold_satisfied=<kind>` on the dispatch line, and `UNBLOCK_SCAN holds=<k> outcome=hold_states_unavailable reason=<token>` when a read fails (the retry gate then applies, as before).
  - API cost: hold pull requests ride the existing fix-up GraphQL read. Each distinct `workflow_run` ref costs one REST page of completed runs, at most 5 refs per read, and only when a candidate holds on one whose retry gate is still closed. If the batched pull request read fails, up to 3 pull requests are read alone, so one unreadable pull request does not cost the others.
  - Off switch `UNBLOCK_JUDGE_HOLD_SATISFIED_BYPASS_ENABLED` (default `true`), read from the poll job environment.

What this means for consumer repos: nothing to do. Set `UNBLOCK_JUDGE_HOLD_SATISFIED_BYPASS_ENABLED=false` in the poll job environment to turn the bypass off.
