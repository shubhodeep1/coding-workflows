<!-- changelog: fixed -->
- **Poller tests no longer reach GitHub through the fake git and hang CI at the 180s harness timeout.** Refs #11504

  - The fake `git` in `tests/test_orchestrate_poll_process.py` counted `--quiet` as a refspec, so activation verify's `git fetch --quiet origin main` and the final-merge heal probe's `git fetch --no-tags --quiet origin ...` fell through to a real fetch of the sandbox's `https://github.com/...` origin with no timeout. A pass-through `fetch`, `pull`, `push` or `ls-remote` to a network remote now fails fast with exit 128, prints `POLLER_TEST_NETWORK_GIT_BLOCKED` and is recorded under `git_network_blocked_calls`; local-path and `file://` remotes still use real git.
  - A poller test that still times out now names its stuck step: the failure keeps its `poller did not exit within Ns; process group killed` first line and adds a `POLLER_TEST_STALL elapsed_sec=.. timeout_sec=.. step=.. procs=..` line, the poller's process tree and its last 20 stderr lines.
  - `test_security_pass_audit_input_rejection_is_not_reported_as_engine_outage` runs the full poller for one phase of each family instead of all seven, and checks every phase's classification and comment text directly, cutting it from about 143s to about 36s. `POLLER_SUBPROCESS_TIMEOUT_SEC` stays at 180s and no test is skipped.
  - Consumer repos see no change: this touches tests only.
