<!-- agents: section="Test-suite git environment isolation" -->
- `tests/conftest.py` also gives every test its own rate-limit breaker file:
  the function-scoped fixture `_isolate_gh_rate_limit_breaker_file` sets
  `GH_RATE_LIMIT_BREAKER_FILE` to a per-test path under the pytest temp
  directory and restores the previous value afterwards.
  `scripts/gh_api_retry.py` and `scripts/gh_helpers.sh` default that file to
  the machine-wide `/tmp/.gh_rate_limit_circuit_breaker`, and while it holds
  a future reset for a bucket every optional API call is skipped. A test that
  simulated a rate limit without naming its own breaker file therefore
  switched off the optional calls of later tests in the same CI job.
  Incident: `tests/test_review_prepush_test_gate.py::test_acceptance_fetch_reads_the_newest_trusted_plan_comment`
  failed with `assert 'none' == 'valid'` in CI run 46626326329
  (`tests-system-python (5)`, 2026-12-01, project #10290's final PR #10295)
  and in run 46788698933 (`tests-system-python (8)`, 2026-12-02, PR #10462),
  and passed every time it ran alone. Writing `core <future epoch>` to the
  breaker file reproduces the failure. A test that sets the variable itself
  keeps its own value; a test that builds a subprocess environment from
  scratch (not from `os.environ`) must still set it.
  `tests/test_pytest_rate_limit_breaker_isolation.py` pins the contract.
