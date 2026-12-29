<!-- changelog: changed -->
- **`review_autofix.yml` is back well under its size limit.** The workflow had grown to 402,751 bytes, close to the 430,000-byte ceiling its contract tests enforce. Thirteen of its largest step bodies (the conflict-resolver commit, the review-blocked judge decision, the materiality advisory, the ledger cache stage-out steps and others) now live in `scripts/review_autofix_step_*.sh`, loaded the same way as the earlier moved steps: only from the verified support bundle or the SHA-checked `.codex-workflow-src`. The steps keep their names, conditions and environment, and behave as before.

| The numbers that matter | Value |
| --- | --- |
| `review_autofix.yml` before | 402,751 bytes |
| `review_autofix.yml` after | 376,150 bytes |
| Test ceiling / GitHub limit | 430,000 / 512,000 bytes, unchanged |

What this means for operators: nothing to do; review runs work as before, and changes to the workflow have room to grow again.
