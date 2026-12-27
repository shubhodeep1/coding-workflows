<!-- agents: section="Workflow file size limit" -->
- `ci.yml` step scripts, third batch (#11952): two partial moves with the
  #11186/#11334 pattern (`bash scripts/<name>.sh` from the job's own
  checkout, no resolving wrapper or bootstrap entry). The lines that name a
  step's test module stay inline, because `tests/test_ci_wires_every_test_file.py`
  and the sharding tests' module dicts read the workflow text.
  - "Release CI gate tests (stubbed gh; both release workflows)" still runs
    `tests/test_release_ci_gate.py`, then `scripts/ci_release_ci_gate_stub_cases.sh`
    (the stubbed-gh cases and the release-job ordering check).
  - Both orchestrate-poll test steps keep their shard spawn and reap loops
    and end with `CI_POLL_SHARD_JUDGE_SHARDS="${shards}" bash scripts/ci_poll_shard_judge.sh`.
    The judge has no default shard count: a missing or invalid value exits 1,
    so a mis-wired call cannot judge too few shards and pass.
  - `tests/test_ci_poll_test_sharding.py` reads both steps through
    `expand_ci_poll_shard_judge_11952`, which splices the script text after
    its `# --- shard judge (moved verbatim from ci.yml, #11952) ---` marker
    back in place of the call line (the ci.yml counterpart of
    `expanded_review_autofix_text()`). The release workflows keep their own
    inline judge copies.
  - Still inline: "Require every CI job to succeed" (the `lint` job has no
    checkout in normal runs) and the pytest-list steps.
