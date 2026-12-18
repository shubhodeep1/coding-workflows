<!-- changelog: fixed -->
- **Test & Mark Stable's Cancel-PR phase now waits on the cancel run of its own PR.** A busy day no longer makes it time out while that run is still working.

Phase 7 closes the smoke-test PR and waits for `internal-cancel-on-pr-close` to finish. Before this fix it followed the newest `pull_request` run of that workflow, which can belong to any other PR closing at the same time. It also kept the 10-minute budget clock started by an earlier candidate. Test & Mark Stable run 50297419672 switched between four other PRs' runs and failed 19 seconds after the run it was watching started. Now a `pull_request` run counts only when its `head_branch` is the PR branch, and a change of candidate restarts the budget clock.

What this means for operators: a release gate no longer fails Cancel-PR with `timeout` because other PRs closed while it waited. A real cancel-on-close failure still fails the phase.
