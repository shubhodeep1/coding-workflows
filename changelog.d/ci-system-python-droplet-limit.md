<!-- changelog: fixed -->
- **`tests-system-python` gets 120 minutes on droplets instead of 90.** In the first full droplet run with the longer limits (run 50984268828), leg 4 passed after 86 minutes; it takes 19 to 22 minutes on GitHub-hosted runners. Hosted runs keep 30 minutes, and the other droplet limits are unchanged.

What this means for consumer repos: nothing changes; `ci.yml` is not shipped to consumers.
