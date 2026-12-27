<!-- changelog: changed -->
- **The pre-push test gate runs only the relevant tests of a large test file that the change edits.** Refs #12155, #12170 (issue #12238).

  - Before, a pull request that edited a test file with more than `PREPUSH_TEST_GATE_LARGE_FILE_TESTS` (default 50) test functions ran the whole file. A file like `tests/test_orchestrate_poll_process.py` always ran out of the 15-minute budget, so the result was `unverified` and automatic conflict resolution and CI repair refused the change.
  - The gate now compares the parsed merge-base copy of such a file with the current copy. It keeps the test functions the change adds or edits, the tests that use a changed helper (also through other helpers, or by a fixture's `name=` alias), every test of a test class whose setup or helpers changed and of its subclasses, and the tests that mention a changed file or function. Tests the change adds are left out of the merge-base re-run, so a failing new test counts as caused by the change.
  - The whole file still runs when module-level code changed, an autouse fixture changed, a changed test class is not named `Test*` or holds a nested class, a test name appears twice, the merge-base copy cannot be read or parsed, the file was added or renamed, or nothing would be kept.
  - `result.json` gains an optional `subsets` list (`path`, `run`, `total`, `reason`), and the summary adds `- Ran as a subset: <n> test file(s) (the full files run in final CI)` and a `### Ran as a subset` section with `<run> of <total> test functions` per file that ran to a result. Results without a subset are unchanged.
  - The budget, the shard count, the variable names and the refusal of `unverified` results are unchanged.

What this means for consumer repos: nothing to do. The live copy `.claude/hooks/prepush_affected_tests.py` follows the template at the next workflow sync.
