<!-- changelog: fixed -->
- **Runner image rebake: the documented token permissions now include `image:create`.** Refs #9725. The rebake takes a snapshot of the bake droplet, which DigitalOcean refuses without `image:create` (`You are missing the required permission image:create`, after a 35-minute bake); the workflow comment and README listed only image read/delete.

What this means for consumer repos: nothing to change; only the coding-workflows `RUNNER_REBAKE_DO_TOKEN` secret needs that scope.
