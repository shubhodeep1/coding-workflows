<!-- changelog: changed -->
- **Heal test part 3 moved from `orchestrate-poll` group 0 to group 4.** Budget-watch issue #12288.

  - `orchestrate-poll (0)` took 22m38s of its 30 minutes (run 52137197288): 14m31s for its poll slice and 7m55s for "Workflow failure heal contract and driver tests (moved part 3)". The slice runs one matrix share and cannot move unchanged, so the part 3 step moved instead.
  - The step keeps its name, body (the `*heal_contract_driver_run` alias) and `CI_HEAL_PART: "3"`; only its guard changed from `strategy.job-index == 0` to `strategy.job-index == 4`. Group 4 ran only its 10m21s slice in that run, on the same Python 3.12 setup, so group 4 should end near 18m16s and group 0 near 14m43s (estimates from one run).
  - `tests-heal-plan-and-validation` was not used: #12287 moves a heal step into that job.
  - Held delta runs behave as before: the heal job runs every part unless `orchestrate-poll` is also a delta owner, in which case groups 2 and 4 run parts 2 and 3. No `timeout-minutes`, job name or matrix leg changed.
  - `HealPartThreeInGroupFour12288ContractTest` in `tests/test_ci_poll_test_sharding.py` pins the move; `LAST_GROUP_PINNED_STEPS` now lists the part 3 step.

What this means for consumer repos: nothing to do (source-repo CI only).
