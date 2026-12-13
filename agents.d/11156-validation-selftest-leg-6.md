<!-- agents: section="Stable log prefixes (contractual)" -->
- Since the #11156 repair the `CI_SUBTEST_START`, `CI_SUBTEST_END` and `CI_SUBTEST_HEARTBEAT` lines of "Validation self-test unit tests" in `.github/workflows/ci.yml` come from the `tests-system-python (6)` matrix leg, not `tests-system-python (4)` (this supersedes the leg named by the #11156 leg-4 fragment). Their fields are unchanged.
