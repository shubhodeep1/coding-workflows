<!-- changelog: added -->
- `scripts/cost_audit.py` now reports why Semble was unavailable. The new
  `semble_fallback_causes` map counts runtime `SEMBLE_FALLBACK` lines with
  `reason=binary-unavailable` by their `cause=` value (for example
  `eager_not_ready`, `prior_bootstrap_failed` or `disabled`). It appears in
  per-run telemetry, the per-workflow aggregate, the `--json` report and one
  Markdown line per workflow, and `scripts/analyze_workflow_logs.py` passes it
  through after sanitizing it. Contract-test lines, other reasons and lines
  without `cause=` are not counted; invalid causes become `unknown`, and the
  map has the same 32-key cap and `other` overflow key as
  `semble_fallback_reasons`, whose keys are unchanged. Refs #11898.
