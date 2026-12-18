<!-- changelog: changed -->
- **The review panel gains a second Claude seat, Sonnet 5.5, on the Claude account pool.** `REVIEWER_MODELS` in `.github/workflows/review_autofix.yml` is now `anthropic/claude-opus-5.5`, `z-ai/glm-5.3-flash`, `openai/gpt-6-luna` and `anthropic/claude-sonnet-5.5`. The autofix editor now also starts each finding bullet in its summary with the finding id.

Full-tier and standard-tier reviews (standard draws four seats, capped at the panel size) now run four reviewers instead of three, and the lite tier draws its single reviewer from four seats. The Sonnet seat runs `claude-sonnet-5-5` through the same read-only `prepare-ephemeral claude` sandbox as the Opus seat (engine role `PANEL_REVIEWER`, utility capacity tier) and never uses OpenRouter. Its model equals `REVIEWER_POOL_FALLBACK_MODEL`, so it gets one attempt; a pool outage skips it (`skipped_pool`). The seat is listed last, so selections made by roster position (the opt-in risk-tier `lite` pair, the no-PR light profile's first three) keep Opus, GLM and Luna. On a PR labelled `ai:engine-claude` each Claude seat now keeps its own model (the label used to put every Claude role on Opus), and when a Claude seat is the sole reviewer and fails, it is retried once on `openai/gpt-6-luna` like a skipped or overflowing one. The seat is a trial: the panel keeps GLM and Luna so the same PRs show how Opus and Sonnet together compare with the OpenRouter seats, before any of them is removed.

The editor prompt in `scripts/review_apply_fixes.sh` now asks every bullet under "Changes made:", "Already satisfied" and "Ignored suggestions" that concerns a consolidated finding to start with `ISSUE <id>:`. `scripts/review_findings_record.py` already reads those ids. In a sample of 103 review rounds (Dec 12-16), 125 of 219 findings had editor disposition `unknown` because the bullets cited no id, so `REVIEWER_FINDINGS lone_accepted` and the Reviewer Findings table in the workflow-optimization reports undercounted accepted findings.

| The numbers that matter | Value |
| --- | --- |
| Panel seats | 3 to 4 |
| Claude pool reviewer runs per review round | 1 to 2 (two passes each) |
| Claude pool accounts seen in the sample | 12-13, no `skipped_pool` in 206 Opus runs |
| Findings with unknown editor disposition before | 125 of 219 |

What this means for operators and consumer repos: after the next `@stable` sync every review round makes one more Claude pool call per pass, on Sonnet, so the pool's utility gate is reached a little sooner on busy days. OpenRouter spend is unchanged. `REVIEWER_FINDINGS` lines and the reviewer findings record now carry `anthropic/claude-sonnet-5.5` as its own reviewer, and the accepted counts become meaningful.
