<!-- changelog: fixed -->
- **A dropped connection during the merge conflict check no longer throws away a finished review.** The "Detect merge conflicts" step of `review_autofix.yml` now tries its base-branch fetch up to three times.

This step runs after the reviewers and the editor. On PR #12313 one lost connection to GitHub there ended the run with exit code 128, so the pull request and its issue were marked `ai:review-blocked` although the review had finished and its fix was committed. The step now waits 10 and then 20 seconds between tries and prints a warning for each failed one. If all three fail, the step still fails with git's own exit code.

What this means for operators: a short network fault no longer blocks a reviewed pull request or opens a workflow heal issue.
