<!-- changelog: changed -->
- **A push to `main` with a large delta selection runs the selected tests as shards instead of the full suite.**

Most real merges selected more than `MAIN_PUSH_DELTA_MAX_TEST_FILES` (60) test files (a `README.md` change alone selects 81), so the delta suite on `main` fell back to the full suite (`reason=over_cap`, 46 jobs) on three of its first four pushes. A selection of 61 to `MAIN_PUSH_DELTA_SHARD_MAX_TEST_FILES` (default 240) files now runs in the new matrix job `tests-main-delta-shards`: ceil(files / `MAIN_PUSH_DELTA_SHARD_TEST_FILES`, default 30) legs, clamped to 2-8, each running its round-robin slice, so the recorded 90, 125 and 227-file pushes run as 3, 5 and 8 shards. Every selected file runs in exactly one shard, a red or timed-out shard turns `lint` red, and a selection above the upper bound, or any other existing fallback reason, still runs the full suite. The select log line says `reason=selected_sharded ... shards=<n>`.

| The numbers that matter | Value |
| --- | --- |
| Jobs per push to `main` with 61-240 selected files | 46 before, at most 11 after (`static-checks`, `tests-main-delta`, up to 8 shard legs, `lint`; plus the advisory `budget-watch`) |
| New API calls | none |

Rollback: set the repository variable `MAIN_PUSH_DELTA_SHARD_MAX_TEST_FILES` at or below `MAIN_PUSH_DELTA_MAX_TEST_FILES` (sharding off, `over_cap` as before).
