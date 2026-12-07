<!-- changelog: changed -->
- **Consumer validation runs now stage the template renderer from the same support ref as the templates.** Refs #10876 (issue #10878).

  - `scripts/stage_workflow_support.sh` copied the validation-harness templates from the support ref but kept a consumer's committed `scripts/render_validation_templates.py`, so a template using a newer filter (`validate_env_plain_default`, `validate_env_literal`, `shell_quote`) failed with "No filter named ..." against an older renderer. Consumer runs without an explicit target now take the renderer from the support ref (falling back to main, like the templates) and log `VALIDATE_CONSUMER_RENDERER` / `VALIDATE_CONSUMER_RENDERER_OVERRIDE`. The committed copy is kept when the ref has no renderer or the destination path is unsafe.

What this means for consumer repos: a committed `scripts/render_validation_templates.py` is replaced by the support-ref copy during validate runs. Set `VALIDATE_CONSUMER_RENDERER_FROM_SUPPORT_REF_ENABLED=false` in the job environment to keep a customised renderer.
