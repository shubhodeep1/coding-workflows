<!-- changelog: fixed -->
- **The review-blocked judge no longer approves a head when its fix pass changes nothing.** Refs shubhodeep1/tele-funtoken-msg-scoring#5923 (issue #10738).

  - When the judge decided `fix` and its fix pass changed no file, it used to post a green `ai-review/head-gate` and add `ai:ready-to-merge`, leaving the blocker it had named in place. Now it reruns the fix pass once in the same run with the remaining BLOCKER / CRITICAL / HIGH items as the explicit target (`RB_JUDGE_FIX_NO_CHANGE_RETRIES`, default `1`, range 0..3). If that still changes nothing, it sets the head gate to `failure` ("judge fix produced no changes"), records the round with a hidden marker comment that counts against `MAX_REVIEW_BLOCKED_RETRIES`, and hands the PR back to the review-blocked retry path; once the budget is used up the PR gets `ai:needs-human` for the unblock judge.
  - "No changes, so merge" stays only when the remaining-issues summary shows nothing blocking (empty, `None`, or only MEDIUM / LOW / NIT). Security-exhaustion mode is unchanged.

What this means for consumer repos: after the next `@stable` sync, a judge fix that produces no changes leaves the PR blocked with a failing head gate instead of approving it. Set the repository variable `RB_JUDGE_FIX_NO_CHANGE_RETRIES=0` to skip the in-run retry.
