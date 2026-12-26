<!-- changelog: fixed -->
- **Promote-cycle part 3 is split by module: its smaller module now runs as part 4 on `tests-release-and-log-analysis`.** Refs #11761.

  - Budget-watch run 51166988081: `tests-promote-stall-and-review` took 19m55s of its then 20-minute limit, and "Promote cycle unit tests (moved part 3)" took 15m49s of that. No job had room for the whole step with a margin.
  - Part 3 now runs only `tests/test_orchestrate_poll_promote_cycle.py` (81 test functions). `tests/test_promote_candidate_follow.py` (46) runs in the new step "Promote cycle unit tests (moved part 4)". That step is the last one in `tests-release-and-log-analysis`, which has no matrix and took 4m37s of its 20 minutes in that run. Part 4 has no guard, and its body is part 3's body with its own module list, `/tmp/promote_cycle_part4_*` stem and "part 4" label.
  - The split follows test-function counts, not measured per-module times. It is projected at about 14 minutes for `tests-promote-stall-and-review` and about 10m20s for `tests-release-and-log-analysis`. The next budget-watch warning on either job is the trigger to swap the two modules.
  - No job name, job id, existing step name or `timeout-minutes` changes. `PromotePartFourMoved11761ContractTest` and the extended `MOVED_PROMOTE_10894_STEPS` registry in `tests/test_ci_poll_test_sharding.py` pin the placement, and check that each module runs in exactly one step.
  - To revert, put `tests/test_promote_candidate_follow.py` back in part 3's `pcm_modules`, delete the part-4 step, and revert the registry entry.
