<!-- changelog: fixed -->
- **A CI run stops reserving droplets it has already used.** The runner scaler kept 44 CI slots for every admitted final-CI run until the run fully ended. On 2026-12-22 four nearly finished runs held 176 of the 200 slots, and two new runs were sent back to GitHub-hosted runners (`ci_rerouted reason=ci_cap`) with few droplets in use. Each droplet created for a run now uses up part of its reservation. The cap is unchanged.

What this means for consumer repos: nothing changes.
