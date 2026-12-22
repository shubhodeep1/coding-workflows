<!-- changelog: fixed -->
- **Pre-push gate images now install `python3-jinja2`.** The review, conflict-resolver and implement gate images add it next to `python3-yaml` and `python3-jsonschema`, so the family and template tests (which import `scripts/render_validation_templates.py`) stop failing with `Missing dependency 'jinja2'` and `conflict_resolver_combined_unverified` stops firing for that reason. Refs #11632

What this means for consumer repos: the gate images are rebuilt on the next `@stable` sync. There is no new switch to set; `GATE_IMAGE_JINJA2_ENABLED` is reserved as the documented off-switch name and is not read at runtime.
