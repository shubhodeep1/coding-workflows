<!-- changelog: fixed -->
- **DO runner droplets now install the Docker Compose plugin and refuse to start without it.**

The validation harness pre-flight runs `docker compose config`. Droplets installed only `docker.io` and `docker-buildx`, so `docker compose` was missing and docker read `-f` as its own flag: tele-funtoken-msg-scoring validation run 50102802108 failed with `unknown shorthand flag: 'f' in -f` on a droplet. `tools/runner_scaler/bootstrap/runner-boot.sh` now installs `docker-compose-v2`, and its self-check fails the boot with `docker_compose_missing` when `docker compose version` does not run.

What this means for operators: after the next droplet image rebake, validation runs on droplets get the same `docker compose` as GitHub-hosted runners; a droplet that still lacks it powers off at boot instead of failing a validation run.
