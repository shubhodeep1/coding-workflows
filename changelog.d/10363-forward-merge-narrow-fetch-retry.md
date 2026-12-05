<!-- changelog: fixed -->
- **The stable-to-main forward-merge no longer times out in its checkout, and a missed forward-merge is retried.** Issue #10363.

  - `forward-merge-stable-to-main.yml` used to check out every branch and tag with full history under a 5-minute limit; that checkout took 4 min 43 s and three of four runs on 2026-11-29 were cancelled inside it, leaving the `v1.47.7` changelog commit on `stable` but not on `main`, so the promote cycle skipped with `base_not_ancestor`. The job now checks out `main` at depth 1 without tags, fetches the full history of `main` and `stable` only (with the existing 3-attempt retry), refuses to continue on a still-shallow history, and has a 15-minute limit.
  - `auto-release-stable.yml` now re-dispatches `forward-merge-stable-to-main.yml` on `main` when `stable` is not in `main`, no forward-merge run is active and no open forward-merge pull request carries the `stable` tip. It logs `AUTO_RELEASE_FORWARD_MERGE_RETRY outcome=...` and never changes the release decision. Switch: `AUTO_RELEASE_FORWARD_MERGE_RETRY_ENABLED` (default `true`).
  - `lint-plan-archival.yml` no longer fetches full history; it fetches the pull request's base and head commits at depth 1.

What this means for consumer repos: nothing changes in consumer workflows; the forward-merge and auto-release workflows run only in coding-workflows. The new repository variable `AUTO_RELEASE_FORWARD_MERGE_RETRY_ENABLED` can be set to `false` to turn the retry off.
