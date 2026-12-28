<!-- changelog: fixed -->
- A `SETUP REQUIRED:` block whose only items are placeholders such as `- None.`, `- N/A` or `- No setup required.` no longer posts a `setup-<issue>` operator step; such a run now logs `SETUP_OPERATOR_STEP ... outcome=none reason=block_without_bullets`, and a placeholder beside a real item is dropped while the real item is kept (#12221).

What this means for consumer repos: nothing to do.
