<!-- changelog: fixed -->
- **The self-hosted CI backstop no longer cancels a healthy final CI run.** It now leaves a cancelled run alone while another final CI run of the same pull request is still live on the same commit, and after that run has passed.

Two final CI runs can be dispatched in the same second. GitHub then cancels one of them, and that can be the newer one. The backstop only looked for a newer run, so it re-ran the cancelled one, and the re-run cancelled the live run through the shared `ci-final-pr-<n>` group. On PR #12815 this threw away 16 finished jobs. The skip is logged as `CI_SELF_HOSTED_BACKSTOP run=<id> outcome=skipped reason=active_run_on_head` while the other run is live, and `reason=passed_run_on_head` once it has passed.

What this means for maintainers: a final CI run that is already making progress finishes, and the merge does not wait for a second full run.
