<!-- changelog: fixed -->
- **One runaway reviewer can no longer take the review runner down: each OpenRouter (OpenCode) reviewer attempt now has a memory cap.** Refs #10495, Refs #10458 (issue #10660).

  - `review / codex-agent` jobs were dying with exit 143 ("The runner has received a shutdown signal") or "The hosted runner lost communication with the server" because one `opencode` reviewer grew to 12-14 GB RSS on the 16 GB hosted runner.
  - The reviewer watchdog in `scripts/review_run_reviewers.sh` now sums the RSS of each attempt's whole process tree on every tick. An attempt that reaches `REVIEWER_MAX_RSS_MB` (default `6000`; `0` turns the cap off) is killed and logged as `REVIEWER_ATTEMPT_RESULT ... wd_reason=memory_limit ... failure_class=memory_limit`. The slot fails without a retry or failback, and the panel goes on with the remaining slots, so the review still posts a verdict. A failed RSS reading never kills (fail open).
  - `RUNNER_RESOURCE_SNAPSHOT` `top_rss` entries for a reviewer's own processes now carry the slot name, as `<comm>@<slot>:<mb>`, so the growing process can be tied to its slot. Lines without a slot label are unchanged, and the heal intake accepts the tagged form.

What this means for consumer repos: after the next `@stable` sync, OpenRouter (OpenCode) reviewer attempts are capped at 6000 MB (the Claude account-pool and ChatGPT reviewer slots are not). Set the `REVIEWER_MAX_RSS_MB` repository variable to change the cap, or to `0` to turn it off.
