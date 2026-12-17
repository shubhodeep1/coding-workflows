<!-- changelog: added -->
- **`scripts/cost_audit.py` now reports Claude turns, Claude run time and a Claude cache hit rate.** Refs #11160 (issue #11162).

  - Each Claude stream-json `result` event adds its `num_turns` and `duration_ms` to the new `claude_num_turns` and `claude_duration_ms` counters (missing, negative or non-finite values count as 0). This lets the report tell turn inflation from context inflation (workflow-optimization-2026-12-11, finding C1).
  - The new `claude_cache_hit_rate` is `cache_read / (input + cache_write + cache_read)` over the Claude usage totals, and is null with no Claude tokens. It is computed from summed tokens in `parse_log`, `build_run_cost_telemetry`, `aggregate_run_cost_telemetry` and the per-workflow and per-run `--json` report entries, and is the new last column of the markdown summary table (finding P1). `cache_hit_rate` is unchanged and stays OpenRouter-only.

What this means for consumer repos: report-only; the new fields show up in cost-audit output after the next `@stable` sync.
