<!-- changelog: added -->
- **The plan autopilot now auto-decides plan-decision questions; questions about funds or trading behaviour still wait for a person.** Refs #10848.

  - The PLAN_AUDIT role marks one `(RECOMMENDED)` option per question and tags in `human_only` the questions that commit, move, seed or size funds, set trading parameters, or touch keys, wallets or accounts. A result with a question without a RECOMMENDED option, or a `human_only` ID that is not one of its questions, is refused.
  - `scripts/plan_autopilot.py decisions` posts (and later edits in place) one `<!-- ai:auto-decisions:v1 -->` comment on each `ai:plan-decision` issue with the RECOMMENDED pick of every other question, and names the human-only questions as "waiting for you". A keyword guard keeps funds, trading, key, wallet and account questions human-only even when the model does not tag them.
  - The next audit applies the plan once every question has an auto or member answer; a repository member's `Q<n>: X` reply overrides an auto pick. The status issue lists the auto-decided count and the open human-only questions per decision issue. Each plan logs one `PLAN_AUTOPILOT_AUTO_DECIDE` line.
  - New repository variable `PLAN_AUTOPILOT_AUTO_DECIDE_ENABLED` (default `true`); `false` keeps the previous behaviour exactly.

What this means for consumer repos: with the plan autopilot enabled, decision issues no longer wait for a member on questions the repository already settles; questions that move funds or set trading behaviour still do. Set `PLAN_AUTOPILOT_AUTO_DECIDE_ENABLED=false` to keep answering every question by hand.
