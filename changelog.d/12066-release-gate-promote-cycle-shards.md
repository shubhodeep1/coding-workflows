<!-- changelog: fixed -->
- **The release gate's `validate-scripts (unit-tests, 2)` leg runs the promote-cycle poller tests as parallel local shards.** (issue #12066)

  - Run 51869967899 had that leg at 36m49s of its 45-minute limit, most of it in `tests/test_orchestrate_poll_promote_cycle.py`. `scripts/release_gate_validate_scripts_leg.sh` now runs each entry listed in `release_gate_unit_tests_sharded_files` as `RELEASE_GATE_PYTEST_SHARDS` (default `4`, clamped to 1-8) parallel pytest processes on the same runner, with a check that every collected test lands in exactly one shard. The entry text, its leg, the job id, step names and `timeout-minutes` are unchanged, and no runner is added.
  - New log prefix `RELEASE_GATE_PYTEST_SHARDS`; set the repository variable `RELEASE_GATE_PYTEST_SHARDS=1` to restore the serial run.

What this means for consumer repos: nothing to do; this only changes coding-workflows' own release gate.
