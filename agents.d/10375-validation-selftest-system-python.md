<!-- agents: section="Stable log prefixes (contractual)" -->
- Since #10375 the `CI_SUBTEST_START`, `CI_SUBTEST_END` and `CI_SUBTEST_HEARTBEAT` lines of "Validation self-test unit tests" in `.github/workflows/ci.yml` come from the `tests-system-python (0)` matrix leg, not `orchestrate-poll (0)`. Their fields are unchanged.
