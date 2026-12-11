<!-- agents: section="Stable log prefixes (contractual)" -->
- `CI_SUBTEST_SLOW` (`tests/test_security_audit_workflow_contract.py` `main()`, run as `py:` in lane 0 of the `static-checks` step "Validation self-test unit tests" in `.github/workflows/ci.yml`: `case=<test function name>[:<parametrize index>] elapsed_ms=<int>`; up to 25 cases of at least 1000 ms, slowest first (ties by name), printed when `main()` ends whether it passes or fails; the name is sanitised to `[A-Za-z0-9_.:-]` and capped at 120 characters, and never carries parametrize values; a timing error never changes the exit code; the pytest path prints nothing).
- `CI_SUBTEST_SLOW_EMIT_FAILED` (`tests/test_security_audit_workflow_contract.py` `_emit_ci_subtest_slow()`: bare token, no fields, printed to stderr when formatting or printing the `CI_SUBTEST_SLOW` lines raises; the remaining slow-case lines are dropped and the exit code is unchanged).
LOG_PREFIX.name=CI_SUBTEST_SLOW
LOG_PREFIX.name=CI_SUBTEST_SLOW_EMIT_FAILED
