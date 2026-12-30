<!-- changelog: fixed -->
- **The daily issue/PR audit no longer holds an item for itself.** When the audit names the blocked item as its own fix issue, it now skips the hold.

An audit hold ends when its fix issue merges, and the unblock judge skips a held item until then. On 2026-12-30 the audit held issue #12281 for the fix issue #12281, so the hold could never be met. The step "Hold and resume audited items" now refuses such a hold and logs `ISSUE_PR_AUDIT_HOLD ... outcome=skipped reason=fix_is_item`. The item stays with the unblock judge.

What this means for operators: a blocked item is no longer taken out of automatic recovery by a hold that points at itself.
