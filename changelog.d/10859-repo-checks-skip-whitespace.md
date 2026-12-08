<!-- changelog: fixed -->
- **python-mongo-repo-checks `skip_tests` entries are now trimmed like `custom_tests` commands.**
  - The rendered `tests/40_repo_checks.sh` strips leading and trailing whitespace from each `SKIP_TESTS_JSON` (and plain `SKIP_TESTS`) entry, as it already did for commands, so a command and a skip entry that differ only in surrounding whitespace now match. Whitespace inside an entry is still compared exactly. The node-runtime family already behaved this way.
  - Behaviour change: such a command is now skipped instead of running.

Refs #10859.
