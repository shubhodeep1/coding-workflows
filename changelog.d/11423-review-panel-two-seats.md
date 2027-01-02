<!-- changelog: changed -->
- **The review autofix panel now has two reviewers, Opus 5.5 and GPT-6 Luna.** The Sonnet 5.5 trial seat and GLM 5.3 Flash are off the default `REVIEWER_MODELS` list.

The change follows a measurement of 240 sampled `internal-review.yml` runs from 2026-12-25 to 2027-01-01, the week after the four-seat panel reached `@stable` in v1.49.0. Opus was credited with 70 of the 77 must-fix findings, and Luna with the other 7. Sonnet caught no must-fix finding Opus missed, and 26 of its 312 runs failed with malformed output. GLM found no must-fix finding that Opus and Luna both missed, was the slowest seat, and cost $79.62 on OpenRouter over six days. `.github/workflows/review_autofix.yml` and `.github/workflows/opencode-live-smoke.yml` carry the new list.

| The numbers that matter | Value |
| --- | --- |
| Default reviewer seats | 4 → 2 |
| Must-fix findings credited to Opus or Luna in the sample | 77 of 77 |
| GLM OpenRouter spend, 2026-12-26 to 2026-12-31 | $79.62 |
| Sonnet runs that failed with malformed output | 26 of 312 |

What this means for consumer repos: each review round runs two reviewers instead of four, with no GLM spend. Risk-tier `lite` and the no-PR light profile now run the whole panel. The review convergence rule needs at least three reviewers in a round, so with two seats it does not apply (`REVIEW_CONVERGENCE ... applied=0 reason=panel_too_small`): a finding only one reviewer raises keeps blocking, on documentation files too, and NIT-only findings are no longer made advisory. The list is set in the workflow, not a repository variable, so restoring a seat takes a workflow change; the GLM failback chain and the Sonnet pool path stay in place for that.
