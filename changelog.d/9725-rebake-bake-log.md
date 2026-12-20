<!-- changelog: changed -->
- **Runner image rebake: the run log now shows the bake droplet's boot steps, so a failed bake says why.** Refs #9725. A bake that fails also powers off, so the run only reported `outcome=failed reason=verify_failed` with no cause (2026-12-18, run 50198393678). `tools/runner_scaler/bootstrap/rebake.sh` now streams the bake droplet's `RUNNER_BOOT` lines into the run log as `REBAKE bake_log ...` over the SSH session it already opens to send the preloaded repositories.

What this means for consumer repos: nothing to change.
