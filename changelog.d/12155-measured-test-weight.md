<!-- changelog: fixed -->
- **A slow test file no longer times out a delta CI shard because it counted as a light one.** A test file can now state its measured cost, and the shard balancer gives it a leg of its own share.

`scripts/ci_main_delta.sh` weighs each selected test file by its number of test definitions, about one unit per second of a shard's 600-second window. Files whose tests each start a whole script ran far longer than that: on #12155, `tests/test_heal_intake_dedup_gate.py` (25 definitions) ran 336 seconds and its shard timed out with every test green.

A test file may now carry one comment line within its first 40 lines, `# ci-delta-weight: <seconds>`. Its weight is the larger of that value and its definition count, so the line can raise a weight but never lower it. Values from 1 to 600 count; anything else is ignored and noted. `tests/test_heal_intake_dedup_gate.py` declares 400 and `tests/test_workflow_failure_heal_scope_tests.py` declares 160. A shard leg now also logs a note for a file that took over 120 seconds and more than twice its weight, so the next such file shows up before it times out. The 600-second window, the leg weight, the headroom and the limit of 8 shards are unchanged; a run that selects a slow file can get one more shard leg within that limit.

What this means for consumer repos: nothing to do.
