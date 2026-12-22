<!-- changelog: fixed -->
- **A red integration branch after a main sync now gets a repair, and final CI counts failures inherited from a red base.** Issue #11340. Refs #10453, #11296, #11297.

  - The orchestrator poll now reads the newest completed push CI run of each project's `orchestrator/project-<N>` branch. When it failed on the branch's current head and that head is a `chore: sync <default> into` or `[ai-merge-resolve]` commit, the poller dispatches the existing post-sync repair once for that head, posts a tracking comment with the `ai:integration-ci-red:v1` marker, and sends one alert. While that head stays red, stall recovery holds escalation, reissue and review retriggers for the project's phases (`STALL_SKIP reason=integration_base_red`). Log: `INTEGRATION_CI_RED`. Switch: `INTEGRATION_CI_RED_REPAIR_ENABLED` (default on).
  - The inherited-failure classifier (`ci_cancelled_rerun.py classify-inherited`) now compares up to 10 failed jobs within 20 log reads (it stopped at 4 jobs), so a red-base failure spread over several shards is deferred instead of being sent back to review. Its time limit is 160 s.
  - A final-CI hand-back comment now carries `inherited=<k>`, the number of failing tests the base's red run also names, on a line before the unchanged `ai:final-ci-failed:v1` marker. The line is left out when the count is unknown.

What this means for consumer repos: nothing to do. Both parts run only where the orchestrator poll and the final-CI job already run.
