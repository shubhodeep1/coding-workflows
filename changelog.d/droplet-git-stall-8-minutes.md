<!-- changelog: fixed -->
- **Droplets end a hung git download after 8 idle minutes instead of 16.** On 29 December a poll job's history fetch, which normally takes 1 minute, hung until its step's 15-minute limit. Both safeguards, 16 idle passes and git's 900 s low-speed limit, came too late for the step's own retry. Takes effect when the runner scaler is redeployed.
