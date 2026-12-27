<!-- changelog: fixed -->
- **The CI budget watcher no longer reopens a workflow-size issue from a commit older than its fix.** A workflow file over the size warning used to get a new `ai:ci-budget` issue even when the run measured a commit from before the fix that closed the last issue.

Issue #10409 closed at 19:38 UTC when its fix merged. At 20:33 UTC, `scripts/ci_budget_watch.py` opened #10499 with the same 404,795 bytes, from a run on an older commit, and planning then found nothing to implement (Refs #10409, Refs #10499). The watcher now dates a size finding by the checked-out commit's committer time and logs `action=stale_measurement` when the last issue for the same file was closed as completed more than 15 minutes after that commit. A run on a newer commit that is still over the warning opens an issue right away.

What this means for operators: fewer duplicate size issues after a workflow split merges. No variable changes.

### For contributors

A size finding with no open issue now reads the closed `ai:ci-budget` listing, the same single read job-duration findings use. When the commit time cannot be read, nothing changes: no listing is read and the issue is opened.
