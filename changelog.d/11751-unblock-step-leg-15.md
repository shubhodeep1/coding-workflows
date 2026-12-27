<!-- changelog: fixed -->
- **CI: the unblock judge, scan and orphan fix-up close step runs on `tests-system-python` leg 15 instead of leg 11.** Refs #11751.

  - Budget-watch run 51110805685: `tests-system-python (11)` took 24m37s of its 30-minute `timeout-minutes` (shard 19m18s, the unblock step 5m01s). Leg 15 took 13m14s in that run (16m46s of headroom).
  - Projection from that one run, not a measurement: leg 11 about 19m36s and leg 15 about 18m15s, both under budget-watch's 22m30s warning line.
  - Why leg 15: it stays in the same job on the same `/usr/bin/python3` with no new setup step. Moving the step back to orchestrate-poll would undo #10956, legs 1, 2 and 12 carry #10662 steps, leg 6 already runs a #10956 step, and other legs were not in the measured headroom table. Leg 15 also runs promote-cycle part 2 (#10894) and two #10432 steps, so the #10956 and #10894 per-leg caps each count only their own moved steps there, and a new contract test pins leg 15 to exactly those four guarded steps.
  - Job names, step names, step bodies, `timeout-minutes` and the matrix are unchanged; only the step's `if:` guard moved.
  - To revert: put `11` back in the step's guard in `.github/workflows/ci.yml` and in `MOVED_POLL_GROUP_FOUR_10956_STEPS` in `tests/test_ci_poll_test_sharding.py`.

What this means for consumer repos: nothing to do; this only changes coding-workflows' own CI.
