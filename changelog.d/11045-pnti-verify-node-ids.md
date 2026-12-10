<!-- changelog: fixed -->
- **The nothing-to-implement verifier runs the named tests instead of whole large test files.** Refs #10343, Refs #10015 (issue #11045).

  - `acceptance_check.py verify-targets` replaces a whole-file target with the node ids the plan's `ACCEPTANCE: test` lines or the issue body name (`tests/x.py::test_a`, or a bare `test_a` on a line that names the file and no other test file). Names from the issue body are used only when the file's AST (read with `ast.parse`, never imported) has that function or `Class::method`; with more than 20 names, or more than 30 targets in total, the file stays whole.
  - The new `--max-file-tests N` flag skips an unnamed whole-file target with more than `N` top-level tests and lists it under the new `skipped_large` key, next to the new `targets` key (`file|node|none`).
  - `scripts/plan_nothing_to_implement_verify.sh` passes `PLAN_NOTHING_TO_IMPLEMENT_VERIFY_MAX_FILE_TESTS` (default 300, 0 turns the cap off) and runs the gate with `PLAN_NOTHING_TO_IMPLEMENT_VERIFY_TIMEOUT_SECS` (default 600, 5..3600; the outer kill is the value plus 300 s). A pass with a skipped file ends `outcome=blocked reason=partial detail=unverified_large_file` and the note names the skipped files; when every target was skipped, the run ends `reason=timeout detail=unverified_large_file` with the usual `(timeout)` note. The issue is never closed on a partial run.
  - The `PLAN_NOTHING_TO_IMPLEMENT` log line gains `targets=` and `skipped_large=` after `tests=`.

What this means for consumer repos: a nothing-to-implement block whose tests live in a very large file now verifies the named tests within the budget and closes the issue; no setting is required.
