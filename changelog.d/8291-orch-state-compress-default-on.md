<!-- changelog: changed -->
- **Orchestrator state comments are now compressed by default.** `ORCH_STATE_COMPRESS` defaults to `true` in `orchestrate.yml` and in both poller steps of `orchestrate_poll.yml`.

A project's tracking issue stores its state as a chain of `ORCHESTRATOR_STATE_V2` comments. With compression on, each new chain is zlib-compressed before it is base64-encoded, so a large state needs far fewer comments and fewer API writes per poll. Readers have accepted both forms since #9695, and that reader reached `stable` in v1.47.7 (#9918), so every consumer pin can read the new chains. Existing uncompressed chains stay readable; only chains written from now on change. Refs #8291.

| The numbers that matter | Value |
| --- | --- |
| Tracking issue #8291, compact state | 472 KB |
| Same state compressed, then base64 | 84 KB, then 112 KB |
| Comments per state write | 2 instead of 12 |
| First release whose readers inflate compressed chains | v1.47.7 |

What this means for operators: nothing to do. To keep uncompressed chains in one repository, set the repository variable `ORCH_STATE_COMPRESS` to `false`; do that in any repository that pins a release older than v1.47.7, because a reader that cannot inflate a chain sees no valid state and rebuilds the tracking state.

### For contributors

The script default is unchanged: `scripts/orchestrate_state_v2.py pack` compresses only with `--compress` or `ORCH_STATE_COMPRESS=true`, and `--no-compress` still wins. `tests/test_orchestrate_state_v2_compression.py` now pins the workflow default at all three sites.
