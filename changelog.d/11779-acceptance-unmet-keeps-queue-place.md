<!-- changelog: changed -->
- **An approved PR with `ai:acceptance-unmet` now keeps its merge-queue place.** The merge-lease tick used to hand any waiter carrying the advisory `ai:acceptance-unmet` label back to review, even though review had already approved that exact head. The review ended clean on the same head, the lease gate queued the PR again, and the loop repeated for hours until the stall judge parked the issue for a person (#12144, #12149). A labelled waiter is now classified by its real reason, like any other: it gets its final CI started, or is handed back for a conflict or a failed `ci/final`. The `outcome=handed_back reason=acceptance_unmet route=review` line is no longer logged.

What this means for operators: nothing to set.
