<!-- changelog: changed -->
- **Heal test part 2 moves out of `orchestrate-poll` group 2.** Budget-watch issue #12287.

  - `orchestrate-poll (2)` took 24m55s of its 30 minutes (run 52128088343): 16m51s in "Orchestrate poll process unit tests" and 7m52s in "Workflow failure heal contract and driver tests (moved part 2)".
  - The poll slice cannot move unchanged, so the heal part 2 step moved, with the same name, body (the shared `*heal_contract_driver_run` alias) and `CI_HEAL_PART: "2"` env, to the end of `tests-system-python`, guarded to leg 14. Leg 14 took 9m02s in that run, the most headroom of any job, so it should end near 17 minutes. Group 2 should end near 17 minutes and now pins no step. These are estimates from that one run. Under the weighted shard split (#12256) leg 14's `pinned_seconds` entry in `tests/ci_system_python_leg_load.json` stays 23 until budget-watch's measured table lands in a table-only pull request, so until then leg 14 may reach about 22 minutes, still under the 22m30s warning line.
  - The step did not go back to `tests-heal-plan-and-validation`. That job has run part 3 since #12288, so adding part 2 would put about 23 minutes of heal tests back in it, the load #11763 split up. Like the other steps moved there from the heal job (#10628), part 2 now runs on the runner's `/usr/bin/python3` venv. Parts 1 and 3 still run on Python 3.12.
  - The kept step's `CI_HEAL_RUN_ALL_PARTS` expression is unchanged. `tests-system-python` runs in every held delta run that names `orchestrate-poll` (#11659), which is exactly when the kept step leaves part 2 to another step, so no heal test is dropped.
  - No `timeout-minutes`, job name, step name or matrix leg changed. `HealPartTwoOnSystemPythonLeg12287ContractTest` and `HealThreeWaySplit11763ContractTest` in `tests/test_ci_poll_test_sharding.py` pin the placement, the unchanged body and env, and the held-delta coverage.

What this means for consumer repos: nothing to do (source-repo CI only).
