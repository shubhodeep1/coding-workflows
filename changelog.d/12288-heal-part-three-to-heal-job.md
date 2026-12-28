<!-- changelog: changed -->
- **Heal test part 3 moved from `orchestrate-poll` group 0 to `tests-heal-plan-and-validation`.** Budget-watch issue #12288.

  - `orchestrate-poll (0)` took 22m38s of its 30 minutes (run 52137197288): 14m31s for its poll slice and 7m55s for "Workflow failure heal contract and driver tests (moved part 3)". The slice runs one matrix share and cannot move unchanged, so the part 3 step moved instead.
  - The step keeps its name, body (the `*heal_contract_driver_run` alias) and `CI_HEAL_PART: "3"`. It now runs in `tests-heal-plan-and-validation`, the job with the most headroom (6m31s in that run), right after the kept heal step, on the same Python 3.12 setup. The heal job should end near 14m26s and group 0 near 14m43s (estimates from one run).
  - Another poll group was not used: on the hosted arm only 3 of the 5 groups run at once, so groups 3 and 4 start late, and a longer late group would delay the matrix end and every job that needs `orchestrate-poll`.
  - Held delta runs: the step's `if:` is the negation of the kept step's `CI_HEAL_RUN_ALL_PARTS` expression, so when the kept step already runs every part (held delta run without `orchestrate-poll`) part 3 is skipped and does not run twice. When `orchestrate-poll` and `tests-heal-plan-and-validation` are both delta owners, group 2 runs part 2 and this step runs part 3. A held delta run that names `orchestrate-poll` but not the heal job now runs only part 2 (group 0 ran part 3 there before); this narrower coverage is accepted, as it already was for part 1, because that delta did not select the heal tests. No `timeout-minutes`, job name or matrix leg changed.
  - `HealPartThreeInHealJob12288ContractTest` in `tests/test_ci_poll_test_sharding.py` pins the move; `HEAL_11763_MOVED_PARTS` now lists only part 2, and group 0 and group 4 pin no step.

What this means for consumer repos: nothing to do (source-repo CI only).
