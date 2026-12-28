<!-- changelog: fixed -->
- **One failing test on a red `main` opens one heal issue, whichever CI job ran it.** (issue #11925)

  - Red-main heal grouping keyed only on the first failing CI job, so the same test failing in `tests-main-delta` and in a `tests-system-python (N)` shard opened two heal issues (#10335 and #10340).
  - The heal intake now also keys a red-main run on (workflow, smallest failing pytest node id, `tests/<file>.py[::<Class>]::test_<name>`, in the failing run's own job logs, branch), writes it as a `<!-- workflow-failure-heal:red-main-test-group=<key> -->` header line after the `red-main-group` line, and records a run whose job key or test key matches an open heal issue there (`match: red_main_group`, new `red_main_group_via: job|test`). A trailing ` (N)` matrix suffix is stripped from the job key. A matrix-shard red-main heal issue already open when this ships (or when the switch is turned off) keeps its earlier job key, so one more heal issue can open for that shard until it closes.
  - No new API call: the failing tests come from the job logs the intake already downloads. A run with no failing-test line keeps only the job key.
  - New switch `WORKFLOW_HEAL_RED_MAIN_TEST_GROUPING_ENABLED` (default `true`); `false` restores the previous keys, decisions and issue bodies.

What this means for consumer repos: nothing to do; set the repository variable `WORKFLOW_HEAL_RED_MAIN_TEST_GROUPING_ENABLED=false` to turn it off.
