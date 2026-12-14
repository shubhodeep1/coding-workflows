<!-- changelog: fixed -->
- **The stable -> main forward-merge no longer pushes past a merge-lease holder that changes the same files.** Refs #10867 (issue #11027).

  - Before, `forward-merge-stable-to-main.yml` pushed its merge commit straight to `main`. On 2026-12-09 that push changed `.github/workflows/implement.yml` while lease holder PR #10867, which changes the same file, had a green final CI; #10867 was updated from `main` again and its final CI restarted while about 10 PRs waited on the lease.
  - A new step reads the `main` merge lease and compares each live holder's paths with the files the forward-merge would change (worked out locally). On overlap the direct push is skipped and the existing fallback opens or reuses an `auto/forward-merge-stable-*` PR, which already gets lease priority and merges right after the holder. Each run logs `FORWARD_MERGE_LEASE_CHECK outcome=push_direct|deferred_to_pr|read_failed|disabled holders=<n> overlap=<n> stable=<tip12>`.
  - A deferral is alerted at WARNING with its own reason, not as an ERROR branch-protection rejection.
  - A failed lease read pushes directly as before. Switch: `FORWARD_MERGE_LEASE_AWARE` (default `true`); any other value keeps today's behaviour. `MERGE_LEASE_ENABLED=false` also skips the check.

What this means for consumer repos: nothing; the forward-merge workflow runs only in the workflow source repository.
