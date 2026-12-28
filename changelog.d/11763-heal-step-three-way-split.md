<!-- changelog: changed -->
- **The CI heal test step is split three ways across three jobs.** Budget-watch issue #11763.

  - `tests-heal-plan-and-validation` took 23m39s of its 30 minutes (run 51187438743), 23m12s of it in "Workflow failure heal contract and driver tests". No job had that much headroom, so the step's de-duplicated test functions are now split three ways (part p keeps `NR % 3 == p % 3`) after the full collection and per-module empty checks.
  - The kept step keeps its name and job and runs part 1. The new steps "Workflow failure heal contract and driver tests (moved part 2)" and "(moved part 3)" run in `orchestrate-poll` groups 2 and 0. They reuse the kept step's body through a YAML alias, which keeps `ci.yml` under its 430,000-byte contract-test ceiling, and differ only in their `CI_HEAL_PART` env value.
  - In a held delta run (`tests-main-delta` succeeded with `full_required == 'false'`), `CI_HEAL_RUN_ALL_PARTS` makes the kept step run every part, so no heal test is skipped, unless `orchestrate-poll` is also a delta owner (its groups 2 and 0 then run parts 2 and 3, so nothing runs twice). The count line says `heal part all of 3` when every part ran. No `timeout-minutes`, job name or matrix leg changed.
  - `HealThreeWaySplit11763ContractTest` in `tests/test_ci_poll_test_sharding.py` pins the split: one shared body, each step's `CI_HEAL_PART`, the part guards, and that the three selectors cover every function exactly once.

What this means for consumer repos: nothing to do (source-repo CI only).
