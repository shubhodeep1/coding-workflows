<!-- agents: section="Stable log prefixes (contractual)" -->
- Since #11156 the `CI_SUBTEST_START`, `CI_SUBTEST_END` and `CI_SUBTEST_HEARTBEAT` lines of "Validation self-test unit tests" in `.github/workflows/ci.yml` come from the `tests-system-python (4)` matrix leg, not `tests-system-python (14)` (this supersedes the leg named by #10884). Their fields are unchanged.
