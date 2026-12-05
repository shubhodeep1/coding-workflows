<!-- changelog: changed -->
- **The pipeline plan grant now lists `docs/INVENTORY.md` when the plan adds, renames or deletes an inventoried path.** Refs #10064, Refs #9669 (issue #10647).

  - When a pipeline-authored issue without `files_touched` gets its grant written from the approved plan (Q108), `scripts/files_touched_scope_guard.py` also lists `docs/INVENTORY.md` when the planning checkout has that file and the plan adds, renames or deletes a path in a class that `tests/inventory_parity.py` checks (phase prompts, workflows, `scripts/`, prompt references, audit-gate assets). A path missing from the checkout counts as added; a Files line that says delete, remove, rename or move counts as a delete or rename source. The entry sits between the plan's paths and `tests/**`, and the explanatory sentence says why. `PIPELINE_PLAN_GRANT_COMPANIONS` is unchanged.
  - Both callers (`plan.yml` "Auto-approve clear plan" and the poller's `_plan_auto_approval_gate`) log one `PIPELINE_PLAN_GRANT_INVENTORY` line after a successful write.

What this means for consumer repos: nothing changes unless the repository has a `docs/INVENTORY.md`; then the pipeline's own grant also covers it when the plan changes an inventoried path.
