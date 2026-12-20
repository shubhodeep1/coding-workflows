<!-- changelog: fixed -->
- **Runner scaler droplets let jobs recreate a deleted tool cache.** Refs #11412. The review job's free-disk-space step deletes `/opt/hostedtoolcache` with sudo; on droplets the runner user could not recreate it under root-owned `/opt`, so `setup-node` failed with `EACCES`, the Claude CLI was never installed and every Claude-engine review editor exited 76. Every boot now gives the runner group write access to the tool cache's parent (sticky, so nothing else there can be removed), and the self-check fails the boot with `tool_cache_parent_unwritable` otherwise.

What this means for consumer repos: Claude-engine review roles work again on `do-runner` droplets; nothing to change.
