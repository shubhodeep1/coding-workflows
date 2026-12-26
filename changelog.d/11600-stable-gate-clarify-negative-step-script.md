<!-- changelog: changed -->
- **The release gate's clarify negative-test wait body moved to a step script.** Refs #11600.

  - The `clarify-rejects-unsolvable-test` job's "Wait for clarify to flag for clarification" step (`id: wait`) now sources `scripts/stable_e2e_step_clarify_rejects_wait.sh`, moved verbatim, from a `github.sha`-pinned copy in `RUNNER_TEMP`. The job gained its own "Checkout release-gate step scripts" and "Verify release-gate step scripts" steps, which run before the test issue is created; an unverified or missing script fails the step closed.
  - `.github/workflows/test-and-mark-stable.yml` drops from 389,049 to 376,248 bytes, more than 50,000 bytes under the 430,000-byte test ceiling. The step keeps its name, id, env and outputs.

What this means for consumer repos: nothing to do.
