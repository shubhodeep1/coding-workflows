<!-- changelog: fixed -->
- **The release-gate hold on the merge-lease tick's full final CI now states its limit** (Refs #10266, Refs #10339).

Activation checks of PR #10272 confirmed that the merge-lease tick can hold a new full final CI for a running release gate only on ticks that already listed active runs. The common healthy-holder tick and a free lease with an empty merge-train queue make no such listing, so they still log `RELEASE_GATE_FINAL_CI_HOLD outcome=runs_unread` and dispatch as before. No other listing from the same tick exists to reuse, and holding these ticks would add an API call per tick, which issue #10266 rules out. A test now pins this behaviour.

What this means for consumer repos: nothing changes in consumer workflows.
