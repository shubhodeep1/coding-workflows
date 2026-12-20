<!-- changelog: fixed -->
- **The single-issue security pass now retries its fresh PR-comments read before it holds a merge.** A single failed GitHub read no longer leaves an approved PR stuck as `markers_unverifiable`.

Before it dispatches an audit, the gate in `scripts/review_single_issue_security_pass.sh` reads the PR comments once more, fresh. On 2026-12-14 that one read failed silently for PR #11139, on the review-blocked judge's last retry. The judge had approved the merge, but nothing re-ran the review, so the PR stayed held and raised a CRITICAL alert. The read now makes up to 3 attempts and logs why each failed attempt failed. It holds `markers_unverifiable` only when all three fail.

| The numbers that matter | Value |
| --- | --- |
| Attempts | 3 |
| Delay between attempts | 3s, then 6s |
| New log line | `SINGLE_ISSUE_SECURITY_PASS mode=gate pr=<n> outcome=fresh_read_retry attempt=<k> of=3 error="<first stderr line, URLs removed>"` |

What this means for operators: a brief GitHub API error during review no longer needs a person to unstick the PR. When the hold does fire, the `fresh_read_retry` lines show the HTTP error behind it.
