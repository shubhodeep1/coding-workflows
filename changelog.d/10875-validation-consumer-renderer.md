<!-- changelog: fixed -->
- **Consumer validation runs render templates with the renderer from the same support ref.**
  - `validate.yml` now stages `scripts/render_validation_templates.py` from the pinned support checkout its validation-harness templates come from, instead of keeping the consumer's own older copy. A template that used a newer filter no longer fails with "No filter named 'validate_env_literal'".
  - A support tree without a renderer keeps the earlier rule: the consumer's regular-file copy, or main's renderer when the consumer has none, as before.
  - A symlinked or non-file renderer path in the consumer checkout now fails the staging step closed, including when the support tree has no renderer.

What this means for consumer repos: a committed `scripts/render_validation_templates.py` is replaced during validation runs (logged as `VALIDATE_CONSUMER_RENDERER_OVERRIDE`); remove any `scripts` symlink or non-file renderer path from the checkout. The staging helper runs from the commit your `validate.yml` wrapper pins, so these changes, the path check included, take effect only once that pin includes this change.

Refs #10812, Refs #10817, Refs #10875.
