<!-- agents: section="Stable log prefixes (contractual)" -->
- Since #10301 the `CI_SUBTEST_START`, `CI_SUBTEST_END` and `CI_SUBTEST_HEARTBEAT` lines of "Validation self-test unit tests" in `.github/workflows/ci.yml` come from the `orchestrate-poll (0)` matrix leg, not `static-checks`. Their fields are unchanged.
