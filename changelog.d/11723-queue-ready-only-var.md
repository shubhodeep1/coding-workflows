<!-- changelog: changed -->
- **The not-ready hand-back switch can be set from a repository variable.** Issue #11723 (follow-up to #11420).

  - `MERGE_LEASE_QUEUE_READY_ONLY_ENABLED` is now passed from the repository variable of the same name (default `true`) at every merge-lease tick site in `orchestrate_poll.yml`, `cancel_on_pr_close.yml` and `review_autofix.yml`. Before, only the helper's built-in default applied, so a repository variable did not reach it.
  - Runtime behaviour does not change while the variable is unset.

What this means for consumer repos: nothing to do; set the repository variable `MERGE_LEASE_QUEUE_READY_ONLY_ENABLED=false` to keep not-ready waiters in the merge-lease queue as before #11420.
