<!-- changelog: fixed -->
- **The review loop now copies a `.claude/` template change from the implementation commit to the live copy.** A pull request like #12177 no longer stops on `review_editor_sandbox_path_excluded` just because its live `.claude/` copy was not updated yet.

The implementer cannot write `.claude/`, so a template change in the implementation commit left the live copy behind. The review editor then declined the live copy as "sandbox-excluded path", and the round ended with `ai:needs-human` before the security pass ran. The commit step of `review_autofix.yml` now copies such a template to its live copy, using the same mirror #11344 added for the editor's own template edits (`scripts/sync_claude_live_copies.py review-implementer-mirror`). It does this only when the pull request left the live copy untouched and the two copies were identical at the merge base and on the base branch. It also runs when the editor changed nothing. The commit carries the `AI-Claude-Live-Mirror` trailers, so the pre-merge `.claude` live-copy hold still waits for a person to release the head.

In the editor summary step, a declined "sandbox-excluded path" finding no longer writes the failure marker when the round mirrored every `.claude/` path it names. Any other declined finding still writes it.

What this means for consumer repos: nothing changes unless the `.claude` live-copy pre-merge hold covers the repository (by default only coding-workflows).

### For contributors

There are no new switches. `REVIEW_CLAUDE_TWIN_MIRROR_ENABLED=false` or `REVIEW_CLAUDE_TWIN_PARITY_GUARD_ENABLED=false` turns the new copy off. A helper error mirrors nothing and logs `REVIEW_CLAUDE_TWIN_PARITY phase=implementer_mirror outcome=error reason=helper_error`. A round where only mirrored paths were declined logs `AUTOFIX_SANDBOX_EXCLUDED_ESCALATION ... outcome=suppressed_mirrored`.
