<!-- agents: section="Workflow architecture" -->
Review convergence, documentation findings: `review_convergence_classify` in `scripts/review_issue_ledger.sh` applies its rule from round 1 to a finding whose `FILE` is a documentation path: `changelog.d/`, `agents.d/`, `docs/`, or `README.md` (awk function `is_doc_path`). Such a finding blocks only when `REVIEW_CONVERGENCE_MIN_REVIEWERS` verified reviewers support it, its lens is a security lens (or empty / `UNKNOWN_LENS`), or a `FLOOR_CRITICAL_KEYWORD` tag covers it. Otherwise it becomes `advisory-lone`: it stays in the ledger, the PR comment and the judge notes, and the editor gets an ADVISORY stub and makes no edit for it. When every finding of a round is advisory, the editor commits nothing and the head does not move. Findings on every other path (code, tests, workflows, `prompts/`, `CLAUDE.md`, `agents.md`, `codex.md`) keep `REVIEW_CONVERGENCE_FROM_ROUND` (default 3). The panel-size condition is unchanged: fewer than `REVIEW_CONVERGENCE_MIN_REVIEWERS + 1` live reviewers applies nothing.

Why: on PR #10462 (one `timeout-minutes` line) rounds 1 and 2 each pushed a commit for a changelog sentence and a test-comment typo that a single reviewer raised; each new head cost a reviewer panel, a security audit and a full CI run.

Switch: `REVIEW_CONVERGENCE_DOCS_ENABLED` (default `true`; `0`, `false`, `no`, `off` restore the earlier rounds), read only while `REVIEW_CONVERGENCE_ENABLED` is on. Log: in a round below `REVIEW_CONVERGENCE_FROM_ROUND`, `REVIEW_CONVERGENCE pr=<n> round=<n> blocking=<n> advisory_lone=<n> outcome=<approve|continue> applied=0 reason=docs_only` when the rule demoted at least one finding, and `reason=disabled_round` as before when it demoted none.

Tests: `tests/test_review_issue_ledger.py` (`test_convergence_docs_*`).

<!-- agents: section="Stable log prefixes (contractual)" -->
- `REVIEW_CONVERGENCE` also logs `reason=docs_only` (`scripts/review_issue_ledger.sh`): a round below `REVIEW_CONVERGENCE_FROM_ROUND` in which the documentation-path rule (`REVIEW_CONVERGENCE_DOCS_ENABLED`) reclassified at least one finding as `advisory-lone`; `applied` stays `0`.
