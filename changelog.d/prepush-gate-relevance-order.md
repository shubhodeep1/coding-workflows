<!-- changelog: changed -->
- **The pre-push test gate runs the tests most relevant to the current round first.** Refs #7137 (issue #11935).

  - `scripts/prepush_test_gate_run.sh` now also writes the worktree's diff against `HEAD` (what this round changed: staged and unstaged edits of tracked files, plus the paths of new untracked files) and passes it to the gate module as `--round-diff-file`, next to the existing `--diff-file`. The file is left out when nothing changed against `HEAD`, when it is over 4 MiB, or when the module has no such option.
  - The module ranks each selected test file: 0 for a test file changed in this round or matched by name to a changed file, 1 for a file that names a function changed in this round (language keywords such as `import`, and hunk headers of data and doc files such as YAML or Markdown, never count), 2 for the rest. Done-check targets still run first and tests selected only through a test helper still run last. No test is added or dropped, and each rank keeps the old alphabetical order. Without the option the order is unchanged.
  - `result.json` gains `not_run` (units the spent budget never started) and, when ranked, `unfinished_ranks`. The summary names both. The final `PREPUSH_TEST_GATE phase=review|resolver|heal` and `phase=implement` lines end with ` selected=<n> ran=<n> not_run=<n|unknown>`; the existing fields are unchanged.
  - Pushing on `unverified`, the 15-minute budget and the shard count are unchanged.

What this means for consumer repos: nothing to do. The live copy `.claude/hooks/prepush_affected_tests.py` follows the template at the next workflow sync.
