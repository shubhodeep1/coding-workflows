<!-- changelog: fixed -->
- **A retried implementation now clears the `ai:implementation-failed` label.** Before, an issue whose retry started, or even succeeded, kept the failure label next to `ai:implementing` or `ai:done`. The pipeline watchdog then went on timing the old failure, sent the issue to the unblock judge and filed a heal issue, although the pull request was open and moving (#11616, #12211).

`implement.yml` now removes the label in two places:

- **When the retry starts:** the edit that moves the issue to `ai:implementing` also removes the label. It does this only when the issue has the label. If that edit fails, the workflow runs the usual phase edit again without it, and logs a warning.
- **When the PR is created:** a separate, best-effort call removes the label after `ai:done` is set. It is skipped when the issue snapshot the job already read shows no failure label. It can never undo the `ai:done` change.

A later failure still adds the label again, so the watchdog starts a fresh episode. Nothing changes for issues that never failed: they get the same calls as before.
