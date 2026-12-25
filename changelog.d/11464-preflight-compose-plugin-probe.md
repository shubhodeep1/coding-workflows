<!-- changelog: fixed -->
- **Validation pre-flight now reports a missing `docker compose` plugin as a runner fault, not a YAML indentation error.** Refs #11464, Refs #11455

  - `run_preflight_checks()` in `scripts/validate_process.sh` runs `docker compose version` once before `docker compose -f validation/docker-compose.test.yml config --quiet`. When the probe fails, the pre-flight log gets `Pre-flight: docker compose plugin not available on this runner` plus docker's own output, and the job log gets an `::error::` line naming the plugin and the runner (`RUNNER_NAME`).
  - The failure class is `non_lint`, so render recovery logs `skipping deterministic rerender` instead of spending about 10 minutes on a template rerender that cannot fix a runner setup fault.
  - A real `config` failure with the plugin present keeps the existing YAML/schema message and class `lint`.

What this means for consumer repos: a validation run on a runner without the compose plugin now fails fast with the real cause. Fix the runner image (see #11455) and rerun.
