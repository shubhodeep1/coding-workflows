<!-- changelog: fixed -->
- **A dropped connection during a partial-clone checkout no longer fails the run.** (issue #12041).

  - The review job's "Checkout repo" step (`filter: blob:none`) is retried once by a new "Retry checkout repo" step that runs only when the first attempt failed; a permanent failure such as a missing ref still fails the job. The `fingerprint-cap-block` job's sparse "Checkout workflow support source" step gets the same single retry.
  - The raw-git partial clones in `update_workflows.yml` (template fetch and `verify` job) and `workflow_integrity.yml` retry their `checkout` / `sparse-checkout` once. The `UPDATE_WORKFLOWS_FETCH outcome=ok` line gains `checkout_attempts=<n>`.
  - `scripts/ci_cancelled_rerun.py` treats the checkout and its retry as one step, so review-dead-pr re-dispatch of checkout fetch failures keeps working.

What this means for consumer repos: nothing to do; the retries arrive with the next workflow sync.
