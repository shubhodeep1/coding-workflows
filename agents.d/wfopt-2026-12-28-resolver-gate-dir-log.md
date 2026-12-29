<!-- agents: section="Pre-push affected-test gate" -->
- Resolver gate directory: when the conflict resolver's gate cannot create `${RUNTIME_DIR}/prepush_gate_resolver`, it logs `PREPUSH_TEST_GATE phase=resolver outcome=skipped reason=gate_dir` and records `unverified`, the same as the `step_budget` exit; the commit still follows.
