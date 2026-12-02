<!-- changelog: changed -->
- **A documentation wording fix that only one reviewer asks for no longer moves a pull request's head.** The finding is recorded as advisory and the review goes on without a commit.

Every new head costs a reviewer panel, a security audit and a full `CI` run. On PR #10462, a one-line `timeout-minutes` change, review rounds 1 and 2 each pushed a commit for a changelog sentence and a test-comment typo raised by a single reviewer. The review convergence rule already treats such lone findings as advisory, but only from round 3. `scripts/review_issue_ledger.sh` now applies it from round 1 to findings on documentation paths: `changelog.d/`, `agents.d/`, `docs/` and `README.md`. A documentation finding still blocks when two reviewers raise it, when it carries a security lens, or when a critical floor tag covers it.

| The numbers that matter | Value |
| --- | --- |
| Switch | `REVIEW_CONVERGENCE_DOCS_ENABLED`, default `true` |
| First round the rule covers documentation paths | 1 (was 3) |
| First round the rule covers every other path | `REVIEW_CONVERGENCE_FROM_ROUND`, default 3 (unchanged) |
| Reviewers needed for a documentation finding to block | `REVIEW_CONVERGENCE_MIN_REVIEWERS`, default 2 |

What this means for operators: advisory findings still appear in the review comment and the ledger, so nothing is hidden; they just do not start another round. The log shows `REVIEW_CONVERGENCE ... applied=0 reason=docs_only` for an early round in which the rule demoted a finding. Set `REVIEW_CONVERGENCE_DOCS_ENABLED=false` to go back.

### For contributors

Code, tests, workflows, `prompts/` and instruction files (`CLAUDE.md`, `agents.md`, `codex.md`) are not documentation paths here and keep the round-3 rule. A comment-only fix inside a code file is not covered. Tests: `tests/test_review_issue_ledger.py`.
