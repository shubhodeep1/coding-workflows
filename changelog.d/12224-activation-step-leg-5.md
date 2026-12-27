<!-- changelog: fixed -->
- **CI: the activation verification step runs on `tests-system-python` leg 5 instead of leg 19.** Refs #12224.

  - Budget-watch run 52032081944: `tests-system-python (19)` took 26m27s of its 30-minute `timeout-minutes` (shard 13m20s, offloaded orchestrate-poll tests 6m09s, "Activation verification tests (port P4)" 5m49s). Leg 5 took 8m53s in that run (21m07s of headroom).
  - Projection from that one run, not a measurement: leg 19 about 20m38s and leg 5 about 14m42s, both under budget-watch's 22m30s warning line.
  - Why leg 5: it has the most headroom of the legs that can take a #10703 step. Legs 0, 1, 12, 27 and 29 carry #10628 or #10662 steps, leg 14 is pinned exactly by the #11156 and #10884 tests, leg 6 is a #10956 leg and leg 20 already runs a #10703 step. Leg 5 also runs two #10432 steps, so the #10703 per-leg cap no longer counts them there, and a new contract test pins leg 5 to exactly those two steps plus the activation step.
  - Job names, step names, step bodies, `timeout-minutes`, the matrix and leg 19's orchestrate-poll offload share are unchanged; only the step's `if:` guard moved.
  - To revert: put `19` back in the step's guard in `.github/workflows/ci.yml` and in `MOVED_RELEASE_10703_STEPS` (via `SYSTEM_PYTHON_12224_TARGET_LEG`) in `tests/test_ci_poll_test_sharding.py`.

What this means for consumer repos: nothing to do; this only changes coding-workflows' own CI.
