<!-- changelog: fixed -->
- **The daily issue/PR audit now flags a pull request merged while labelled `ai:acceptance-unmet`.**

The tier-1 rule `failure_label_at_close` only matches labels ending in `-failed`, so a PR that merged with unmet acceptance checks was reported only when an unrelated signal fired, and PR #11875 was sampled clean. A new `merged_acceptance_unmet` signal now flags a merged PR that had `ai:acceptance-unmet` at close. The close-time labels are rebuilt from label events, so a label removed before the merge does not count and one removed after the merge does. Closed-unmerged PRs and issues are not flagged by it, and `failure_label_at_close` is unchanged.

What this means for operators: nothing to do. Such merges now show up in the audit report as tier-1 signals.
