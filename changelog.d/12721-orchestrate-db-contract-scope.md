<!-- changelog: changed -->
- **Orchestrate now lists the database contract of every collection an issue newly reads or writes in that issue's `files_touched`.** The decomposition prompt gains a "Database contracts" rule next to the `files_touched` rule: for each issue, the planner names every collection whose documents the issue writes, or whose reads or queries it adds or changes, and lists `db/contracts/<collection>.yml` for each one that exists or that the issue creates. It checks every scope item of the issue, not only the plan's file table, and says so in the issue body when the plan forbids a contract change a scope item needs. Two parallel issues still never share a contract path; the existing `dependency_edges` rule orders them.

On 2026-12-31 a consumer project's issue omitted two contracts it needed, and planning stopped for a human because `scripts/files_touched_scope_guard.py` never adds `db/contracts/` paths to an orchestrator sub-issue's scope by itself. The scope guard is unchanged.

What this means for operators: nothing to set up. The orchestrate workflow reads the new prompt text the next time it runs.
