<!-- changelog: fixed -->
- **The pre-push test gate runs only the affected functions of a large test file again, and its callers leave enough time for the run to finish.** The pipeline's gate wrapper gave the gate module the list of changed files but not the diff, so the module never learned which functions changed and ran large test files whole.

`scripts/prepush_test_gate_run.sh` now writes the change's `git diff -U0` against the merge-base (tracked files only) to a read-only input and passes it with the new `--diff-file` option. The module reads the changed function names from it when the change comes as a file list. A missing, unreadable or over-4-MiB file is logged as a warning and selection is as before. Heal reproduction runs (`--tests-only`) do not get the diff.

The wrapper's time limit is now `timeout * 60 + 240` seconds, so the 90-second merge-base re-run and container start-up fit inside it. The implement step, the review-autofix step and the conflict resolver reserve `timeout * 60 + 300` seconds per gate run, and the step-budget fit uses the same margin, so a 53-minute timeout is lowered to at most 50 minutes.
