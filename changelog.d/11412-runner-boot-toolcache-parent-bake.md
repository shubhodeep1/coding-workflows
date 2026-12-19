<!-- changelog: fixed -->
- **Runner image rebake: baked images pass verification again.** Refs #11412. The step that lets the runner user recreate `/opt/hostedtoolcache` ran in `configure_runner_env`, which the bake and its verification never call, so the bake's own self-check failed with `tool_cache_parent_unwritable`, the droplet powered off like a finished bake, and three rebakes on 2026-12-17/18 ended in `verify_failed`. `tools/runner_scaler/bootstrap/runner-boot.sh` now does it in `create_runner_user`, which every boot path runs before the self-check.

What this means for consumer repos: nothing to change; droplets boot from the baked image again (about 1 minute instead of about 4).
