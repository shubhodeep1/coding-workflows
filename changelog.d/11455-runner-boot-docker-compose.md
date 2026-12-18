<!-- changelog: fixed -->
- **DO runner droplets now install the Docker Compose plugin and refuse to start without it.**

The validation harness pre-flight runs `docker compose config`. Droplets installed only `docker.io` and `docker-buildx`, so `docker compose` was missing and docker read `-f` as its own flag: tele-funtoken-msg-scoring validation run 50102802108 failed with `unknown shorthand flag: 'f' in -f` on a droplet. `tools/runner_scaler/bootstrap/runner-boot.sh` now installs `docker-compose-v2`, and its self-check fails the boot with `docker_compose_missing` when `docker compose version` does not run.

What this means for operators: the scaler sends its own copy of `runner-boot.sh` as droplet user data, so the fix applies to new droplets once the scaler is redeployed from stable, and validation runs on droplets then get the same `docker compose` as GitHub-hosted runners. The package list is part of the bake fingerprint, so until the next daily image rebake every droplet boot takes the full install path (about 4 minutes instead of about 1). The rebake checks the new snapshot with the same self-check, so a snapshot without the plugin is never deployed.
