<!-- changelog: changed -->
- **Delta CI shard legs now run each test file on four pytest-xdist workers.** Refs #12144, #11937 (issue #12259).

  - `ci_main_delta_run_tests` in `scripts/ci_main_delta.sh` used to run each shard-leg file serially on one of the runner's four cores, so a slow file such as `tests/test_ci_poll_test_sharding.py` could use up the leg's 600-second window while every test passed.
  - On a shard leg each per-file pytest call now adds `-n 4 --basetemp=<per-leg /tmp/mdXXXXXX>`. The directory is unique to the leg and is removed when the leg ends. One call per file, the deadline, and the `shard_file_secs` and `shard_timed_out_file` notes stay as they were.
  - A file `ci.yml` runs as `python3 <file>` goes through pytest too, when its only `__main__` block holds nothing but `unittest.main()` and it defines no `load_tests`. Pytest exit 5 (nothing collected) fails such a file, as running it as a script does. Any other `main` still runs as a script.
  - The `tests-main-delta-shards` job installs `pytest-xdist`. When it does not import, or `PYTEST_DISABLE_PLUGIN_AUTOLOAD` is set, the leg runs serially as before and logs `reason=shard_xdist_missing` once. A failed basetemp logs `reason=shard_basetemp_failed` and also runs serially. The non-shard `run-tests` path, window, weights and shard limits are unchanged. No new setting, job or API call; rollback is a revert.
