<!-- changelog: fixed -->
- **The review loop keeps its issue ledger between rounds again, so it no longer opens a new "autofix editor cannot reach" issue every round.**

The pre-review merge-topology gate in `.github/workflows/review_autofix.yml` (`scripts/review_autofix_step_merge_topology_gate.sh`) ran `git clean -ffdx` right after the ledger was restored from the actions cache, and deleted `.ai/review_issue_ledger/` and `.ai/review_runtime/`. Each round then started with no prior entries. On fun-token-multi-chain PR #999 this opened four identical follow-up issues in about 70 minutes. The gate's three `git clean` calls now keep both directories. They are gitignored and never tracked, so the merge probe is unaffected.

What this means for operators: a PR's review findings are tracked across rounds again (PERSISTING / FIXED instead of always NEW). Consumer repos stop collecting duplicate "Review findings the autofix editor cannot reach - PR #N" issues once they sync the release that carries this fix.
