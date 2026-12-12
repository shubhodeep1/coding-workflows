<!-- changelog: fixed -->
- **A dependency that merged no longer sends its waiting issue back to clarify.** When an issue parked in `ai:waiting-on-dependency` waits on another issue, the poller now gives that issue up to 60 minutes after it closes as completed to receive `ai:merged` before treating it as closed without merging.

The poller step "Resume dependency waits" (`scripts/dependency_wait_resume.py`) used to check the target issue on the first tick after it closed. A PR merge closes its issue a few minutes before the post-merge step adds `ai:merged`, so a merged dependency could read as "closed without merging" and the waiting issue got `/reclarify` instead of `/answer`. On 2026-12-09 #10910 closed at 03:23:59, got `ai:merged` at 03:30:41, and #10924 was sent to `/reclarify` at 03:24:07. Targets closed as not planned or duplicate still go to `/reclarify` straight away.

| The numbers that matter | Value |
| --- | --- |
| Settle window after `closedAt` | 60 minutes (`MERGED_LABEL_SETTLE_MINUTES`) |
| Extra API calls | 0 (fields added to the existing aliased query) |

What this means for operators: an issue that waits on another issue resumes with `/answer` when that issue's PR merges, instead of re-running clarify.
