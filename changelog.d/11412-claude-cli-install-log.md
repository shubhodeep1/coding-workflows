<!-- changelog: fixed -->
- **Claude roles on DigitalOcean runner droplets get the Claude CLI again.** Refs #11412

  - The review job's `Free disk space` step no longer deletes the tool cache on self-hosted runners or when `PIPELINE_RUNS_ON` is `do-runner`. On a droplet that cache is `/opt/hostedtoolcache`, and deleting it made `setup-node` in `install-claude` fail with EACCES, so the review editor failed with `reason=no_credential` on every attempt. GitHub-hosted runs are unchanged.
  - `install-claude` now repairs a missing or unwritable `RUNNER_TOOL_CACHE` with non-interactive `sudo` before `setup-node`, and only reports when that is not possible.
  - New log line `CLAUDE_CLI_INSTALL`: one line when the tool cache is repaired (or cannot be), and one `::warning::` line naming the failed step when the CLI install fails.
  - New tests run the boot script's baked-snapshot and fresh-install paths and check that the runner never starts without a writable tool cache.

What this means for consumer repos: fixed after the next `@stable` sync; nothing to configure.
