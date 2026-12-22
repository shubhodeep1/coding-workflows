<!-- changelog: changed -->
- Workflow log analysis: each run row's `cost_telemetry` now carries the per-run `semble_fallback_reasons` counts, and the analysis run view keeps them after re-sanitizing (reason names follow the parser's own rules, at most 32 keys, non-negative integer counts capped at 1,000,000). The report can now show why runtime Semble fallbacks happened. (#11742)
