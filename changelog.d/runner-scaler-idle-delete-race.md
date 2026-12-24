<!-- changelog: fixed -->
- **The runner scaler no longer deletes an idle droplet that has just been given a job.** It now deletes the GitHub runner first. GitHub refuses that while the runner has a job, and the droplet is then kept.
- **The runner scaler re-runs a job whose runner was lost even when GitHub leaves out the runner's name.**

The runner list is a few seconds old when an idle droplet is removed. On 2026-12-24 a review job in a consumer repository lost its runner half a second after it started, with "The self-hosted runner lost communication with the server".

What this means for operators: nothing to set. `outcome=destroy_held status=422` in the scaler log marks a droplet kept this way.
