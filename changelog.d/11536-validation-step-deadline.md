<!-- changelog: fixed -->
- **Hung validation runs now stop at a step deadline and say which phase they were in.** Refs #11536

  - `Run validation process` runs `scripts/validate_process.sh` under a wall-clock deadline (`VALIDATION_STEP_DEADLINE_MINUTES`, default 150) below the 180-minute job limit, so the status, artifact and summary steps still run. A run stopped there reports `raw_status=harness_deadline` with `deadline_phase`.
  - `validate_process.sh` writes a breadcrumb per phase (`validation_phase.json` and a `VALIDATION_PHASE` log line), and Phase 3 adds a total cap next to its idle watchdog.
  - The rootless dockerd output is kept in `validation_harness_dockerd.log`, and its tail is printed when the daemon does not start in time.
  - The poller routes `harness_deadline` like `harness_error`, and posts one comment naming the phase when a validation run ends `cancelled` without a verdict, or `failure` after being killed at the deadline. A hard-killed run also reaches the heal intake. The heal intake counts deadline hangs under their own stage, `deadline`.

What this means for consumer repos: the change arrives with the next `@stable` release. Passing runs are unchanged below the deadline; set `VALIDATION_STEP_DEADLINE_MINUTES` (30 to 155) to move it.
