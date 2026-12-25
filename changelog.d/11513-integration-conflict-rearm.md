<!-- changelog: added -->
- **Integration conflicts held on `pr_mergeable` are retried, and append-only conflicts no longer need the model.** Refs #11513, Refs #11273, Refs #11258

  - While a project failed by the integration lifetime cap is held on its integration PR merging without conflicts, each unblock judge run re-arms the integration conflict resolver (one review dispatch) once the default branch has moved to a new head. Each head gets at most `INTEGRATION_CONFLICT_REARM_PER_HEAD` (default 2) attempts; the head the resolver already failed on gets none. The budget is a marker line inside the hold comment, written before the dispatch. New log line: `INTEGRATION_CONFLICT_REARM`.
  - Before the model runs, the conflict resolver's prepare step resolves documents and test files whose conflict hunks are only appends: a strict prefix extension keeps the longer side, and an empty base keeps the default branch's lines then the PR's. Any other hunk leaves the file to the model unchanged. A fully resolved conflict that touched a test file runs the pre-push test gate first and hands the test file back to the model unless it passes. New log line: `CONFLICT_RESOLVER_ADDITIVE_PREPASS`.

What this means for consumer repos: both are on after the next `@stable` sync. `INTEGRATION_CONFLICT_REARM_ENABLED=false` and `CONFLICT_ADDITIVE_PREPASS_ENABLED=false` turn them off.
