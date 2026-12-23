<!-- changelog: fixed -->
- **A short GitHub API limit no longer makes a pipeline step give up for the rest of the hour.** `gh_api_retry` now checks how many calls are left before it treats a 403 as a used-up hourly quota.

GitHub also answers "rate limit" for short-term limits, while most of the hourly quota is still free. The helper read every such answer as the hourly limit, planned to wait for the hourly reset, found that longer than its 600-second cap and gave up on the first attempt. This stopped the implement run of the release smoke test on 2026-12-23 and failed that release. The helper now waits 60 seconds and tries again, up to its usual 5 attempts. A quota that really is used up is handled as before.

| The numbers that matter | Value |
| --- | --- |
| Calls left when run 51370685825 gave up | about 3,640 of 5,000 |
| Wait it planned | 1,408 s |
| Wait now | 60 s |

What this means for operators: `GH_API_RETRY ... kind=primary` in a log now means the hourly quota was at zero, or that it could not be read. Short limits show as `kind=secondary`.
