<!-- changelog: fixed -->
- **The release gate no longer fails in Phase 6 when GitHub rate-limits one read of the run list.**

`Test & Mark Stable Release` starts a poller run in its review-blocked phase and then has 90 seconds to find that run. On 2026-12-28 the run started, but one list read waited 210 seconds for GitHub's rate limit, so the window was over and the release was blocked (run 52194351475). The phase now takes the run from the link that `gh workflow run` prints. When there is no link it still reads the list, and time spent in a failed read no longer counts against the window.

| The numbers that matter | Value |
| --- | --- |
| Registration window | 90 seconds (unchanged) |
| Longest extension for failed reads | 10 minutes |

What this means for operators: a short GitHub rate limit in this phase no longer costs a full release gate run.
