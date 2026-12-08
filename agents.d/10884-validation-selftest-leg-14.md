<!-- agents: section="Stable log prefixes (contractual)" -->
- Since #10884 the `CI_SUBTEST_START`, `CI_SUBTEST_END` and `CI_SUBTEST_HEARTBEAT` lines of "Validation self-test unit tests" in `.github/workflows/ci.yml` come from the `tests-system-python (14)` matrix leg, not `tests-system-python (7)`. Their fields are unchanged.
