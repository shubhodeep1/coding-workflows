<!-- agents: section="Workflow file size limit" -->
- `ci.yml` step scripts, fourth batch (#12414; `ci.yml` 404,446 bytes before
  the batch, 372,910 after): the sharding
  tails of seven steps moved verbatim into scripts the step **sources** as
  its last line (`source scripts/<name>.sh`), run from the job's own
  checkout with no resolving wrapper or bootstrap entry.
  - Steps: "Workflow failure heal contract and driver tests" (the
    `&heal_contract_driver_run` anchor, so moved parts 2 and 3 source it
    too; `scripts/ci_heal_contract_shards.sh`), "Validation self-test unit
    tests" (`scripts/ci_validation_selftest_lanes.sh`), "Promote cycle and
    blocked-verdict unit tests" (`scripts/ci_promote_cycle_blocked_verdict_shards.sh`)
    and "Promote cycle unit tests (moved part 1)" to "(moved part 4)"
    (`scripts/ci_promote_cycle_part1_shards.sh`,
    `scripts/ci_promote_cycle_part2_shards.sh`,
    `scripts/ci_promote_cycle_part3_shards.sh`,
    `scripts/ci_promote_cycle_part4_shards.sh`).
  - Why `source`, not `bash`: the tails read bash arrays set inline
    (`heal_all_modules`, `vst_commands`, `pc_modules`, `pcm_modules`), and an
    array cannot cross a process boundary. The module lists, shard counts
    and comments stay inline because `tests/test_ci_wires_every_test_file.py`
    reads module paths from the workflow text. Sourcing also keeps the
    tails' `exit`, `trap` and `set` behaviour exactly as inline.
  - Each script has a comment header, `set -euo pipefail`, then the marker
    `# --- moved verbatim from ci.yml (#12414) ---`; everything after the
    marker is the step text with the 10-space block indent removed.
  - Tests read ci.yml through `expanded_ci_text()` in
    `tests/review_autofix_step_scripts.py` (the ci.yml counterpart of
    `expanded_review_autofix_text()`), which replaces each line matching
    a `source` line for a `ci_*.sh` step script with the script text after the
    marker, re-indented; the result equals ci.yml before the move.
    `tests/test_ci_poll_test_sharding.py` reads ci.yml only that way.
