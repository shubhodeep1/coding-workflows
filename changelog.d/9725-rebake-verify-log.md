<!-- changelog: changed -->
- **Runner image rebake: a failed verification now says which check failed.** Refs #9725. The verify droplet stays on after a failed check but nothing could reach it, so runs ended `verify_failed` with no reason. It now gets the rebake's one-off SSH key in `/root/.ssh/authorized_keys2` (the image check still covers `authorized_keys`), and `tools/runner_scaler/bootstrap/rebake.sh` prints its last `RUNNER_BOOT` lines as `REBAKE verify_log ...` before deleting it.

What this means for consumer repos: nothing to change.
