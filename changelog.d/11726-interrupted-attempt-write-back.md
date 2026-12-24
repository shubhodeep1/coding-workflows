<!-- changelog: fixed -->
- **An implement attempt that hits its time limit now keeps its sandbox edits for the salvage and the retry.** Refs #11724 (issue #11726).

  - `scripts/codex_stall_guard.sh` now waits `CODEX_STALL_KILL_GRACE_SECONDS` minus 5 s (at least 1 s; 25 s at the default 30 s) after forwarding SIGTERM or SIGINT before it SIGKILLs the child, instead of 0.5 s, so the isolated sandbox can stop its container and copy the workspace back. A child that ignores the signal is still killed once that wait runs out. Under callers that wrap the guard in a fixed `timeout --kill-after=30s` this holds only while the grace is 35 s or less; above that the guard prints a `::notice::` naming the limit.
  - `scripts/codex_thread_reuse.sh` sets `timeout --kill-after` to that grace plus 15 s (default 45 s, was 5 s), and the Claude wrapper now waits for `claude_run` to finish after SIGTERM, so `timeout` returns only after the write-back.

What this means for consumer repos: nothing to do. `CODEX_STALL_KILL_GRACE_SECONDS` now also sets the forwarded-signal grace and the outer `--kill-after`.
