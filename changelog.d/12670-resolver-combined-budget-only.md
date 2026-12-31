<!-- changelog: changed -->
- **The conflict resolver no longer parks a combined resolution only because the pre-push test gate ran out of time.** When the gate ends `unverified` and every unfinished unit simply timed out, with no failure, no unfinished test the pull request directly touches, no unfinished static or registry check and at least one passed test, the combined-resolution gate now accepts it like a passing gate.

On hub-script changes the gate selects 77 to 180 test files and its 15-minute budget runs out, so the resolver retried, parked and opened a heal issue even when no test failed (PR #12173, heal #12281). The fresh provenance re-check still runs, and the accepted head logs `RESOLVER_PROVENANCE_COMBINED outcome=accepted ... reason=prepush_budget_only selected=<n> not_run=<n>`. Any other unverified result, or a result file that cannot be read, keeps the retry-then-park path.

What this means for operators: set the repository variable `RESOLVER_COMBINED_ACCEPT_BUDGET_UNVERIFIED` to `false` to restore the previous behaviour. Final CI on the combined tree still runs the full suite before merge.
