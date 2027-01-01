<!-- changelog: fixed -->
- **A released `.claude` hold is now cleared even when the failure-heal report quoted it.** Before this, `/release-claude-live <sha>` could have no effect on a pull request held on its first head.

When the review loop mirrors a `.claude` file, the pull request waits for a person with `ai:needs-human`. The failure-heal intake often posts a report on that pull request a few minutes later, and the report quotes the hold comment with its hidden markers. `scripts/orchestrate_poll_process.sh` read that quote as a newer hold that the label did not belong to, so it logged `label_not_bound_to_latch` and kept the label after the release. The poller now leaves heal reports out of this check: comments that start with `<!-- workflow-failure-heal:outcome -->`, or carry it on the line right after a `**Workflow failure heal: ...**` title. Real holds are read as before.

What this means for maintainers: after you release a held head, the next poller run removes `ai:needs-human` and the pull request goes on to merge. Pull requests #12779 and #12479 needed a manual label removal because of this.
