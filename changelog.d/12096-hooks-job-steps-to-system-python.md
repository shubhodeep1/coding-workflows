<!-- changelog: changed -->
- **CI: two slow steps leave `tests-hooks-and-orchestrator` for one `tests-system-python` leg each.** (issue #12096)

  - `tests-hooks-and-orchestrator` took 15m01s of its 20-minute limit in run 51888896347. Its two slowest steps now run once per CI run, after the shard, on one `tests-system-python` leg each: "Pre-push affected-test gate tests" (3m33s in that run) on leg 17, and "Clarify loop guard unit tests" (2m27s) on leg 24.
  - Step names and bodies are unchanged; each step only gained a one-leg `if: strategy.job-index == <leg>` guard. No `timeout-minutes` changed, and no job or matrix leg was added.
  - `MovedHooks12096StepsContractTest` in `tests/test_ci_poll_test_sharding.py` pins the move; the older #9046, #9391, #9639 and #9895 contracts read the step's current owner through the new registry.

What this means for consumer repos: nothing to do; this changes only coding-workflows' own CI.
