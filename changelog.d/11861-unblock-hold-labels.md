<!-- changelog: fixed -->
- **The unblock judge's own-PR hand-back reads the repository's merge-lease hold labels.** `unblock_judge.yml` now forwards `MERGE_LEASE_HOLD_LABELS` (same default as the merge-train steps), so the #11787 hand-back keeps a hold while the PR carries a configured hold label, including a custom `ai:` one, and no longer keeps it for any label outside the `ai:` namespace. The `hold_labels_unknown` fail-closed path stays for direct script runs without the variable. No new API calls, scripts or jobs. Refs #11787 (issue #11861).

What this means for consumer repos: nothing to do; the repository variable `MERGE_LEASE_HOLD_LABELS`, if set, now also applies to the unblock judge.
