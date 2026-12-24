<!-- changelog: fixed -->
- **The release gate now watches the child run it just started, not an older one from the run list.** `scripts/dispatch_and_watch_workflow_run.sh` takes the run id from the URL that `gh workflow run` prints.

When a release job was re-run, the script started a new child run but then looked it up in GitHub's run list. In release run 51100997092 that list lookup returned the first attempt's failed child (51108565251) instead of the new one (51232199594), so the job failed at once while the new child was still queued. The script now watches the run named in the URL and skips the lookup. When `gh` prints no run URL for the target repository, the list lookup runs as before.

What this means for operators: re-running a failed release job no longer fails on the previous attempt's result. Nothing to configure.
