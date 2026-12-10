<!-- changelog: fixed -->
- **python-mongo-repo-checks plain `CUSTOM_TESTS` / `SKIP_TESTS` values no longer break on tabs or quotes.**
  - The rendered `tests/40_repo_checks.sh` now hands each plain value to its in-container decoder as one string (an env var) instead of splicing it into a JSON literal.
  - Tab padding is trimmed like space padding, and double quotes or backslashes in a plain value no longer abort the run with `invalid ..._JSON`.
  - Explicit `CUSTOM_TESTS_JSON` / `SKIP_TESTS_JSON` values still take precedence.

Refs #10864.
