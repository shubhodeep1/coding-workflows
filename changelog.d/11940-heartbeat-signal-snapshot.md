<!-- changelog: fixed -->
- **A runner that is shut down no longer loses its last `RUNNER_RESOURCE_SNAPSHOT` line.** `scripts/codex_heartbeat.sh` and `scripts/codex_stall_guard.sh` print that line, with `reason=signal`, when they receive a stop signal. If the signal arrived while the first periodic snapshot was still loading Python's `ascii` codec, the line was dropped without an error. Both wrappers now load the codec before they accept signals. The same gap made `tests/test_codex_heartbeat.py` fail now and then (CI run 51570292223).

What this means for operators: the memory, load and disk reading just before a runner shutdown is always in the log.
