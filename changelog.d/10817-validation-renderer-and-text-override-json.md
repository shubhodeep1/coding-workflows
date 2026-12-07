<!-- changelog: fixed -->
- **Consumer validation runs no longer pair new templates with an old renderer, and repo-check text overrides with quotes now work.** Refs #10812, Refs #10817.

  - `scripts/stage_workflow_support.sh` now stages a consumer's `scripts/render_validation_templates.py` from the same support ref as its validation-harness templates instead of keeping the consumer's own copy. A consumer whose renderer predated #10812 failed with "No filter named 'validate_env_literal'". The log shows `VALIDATE_CONSUMER_RENDERER` and, when a different local copy was replaced, `VALIDATE_CONSUMER_RENDERER_OVERRIDE`. A symlinked renderer path fails closed. A support ref without a renderer keeps the old behaviour.
  - `python-mongo-repo-checks` `tests/40_repo_checks.sh.j2` now JSON-encodes a `CUSTOM_TESTS` / `SKIP_TESTS` text override. Before, an override such as `pytest -k "not slow"` became invalid JSON and the script stopped before any check ran. The value is still one command (or one skip entry), and a non-empty `*_JSON` value still wins.

What this means for consumer repos: a local `scripts/render_validation_templates.py` is replaced by the release copy during validation staging; remove a symlink at that path if the staging step reports one.
