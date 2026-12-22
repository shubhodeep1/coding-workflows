<!-- changelog: added -->
- **The duplicate-issue gate (`issue_dedup_gate.yml`) now runs `mode: dedup_and_enrich`.** The mode was reserved for tele-funtoken-msg-scoring's auto-heal enrichment plan, which calls this workflow `issue_precreate_gate.yml`. It runs in the same job and the same Opus run as `dedup`: the verdict comes first, and each output object gains `enrichment`, an object kept only on a `new` verdict of a candidate whose `enrich` flag is absent or true.

The caller owns every enrichment field: it passes its field contract as the new optional input `enrichment_schema` (`{"context_fields": [...], "fields": {name: {"type", "max_length", "required"}}}`), and the gate checks the model's enrichment against it. An enrichment that does not match is dropped to `null` and the verdict is kept; an empty or invalid schema turns enrichment off without failing the job. Each case logs `ISSUE_DEDUP_GATE op=enrichment`.

What this means for callers: `mode: dedup` callers see no change (same prompt, output and log lines). The `bridge_targets` input and `bridge_requests` relay of the enrichment plan are deferred to a later change.
