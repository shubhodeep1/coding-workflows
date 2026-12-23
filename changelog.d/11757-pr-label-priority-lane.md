<!-- changelog: fixed -->
- **A priority label on the PR itself now counts in the priority lane and the merge train, as it already does in the merge-lease queue.** Refs #11739 #10048 #6570 #11108 (issue #11757).

  - Before, the priority lane and the merge train gave priority only to an `ai/issue-<M>` head whose linked issue carries a `MERGE_TRAIN_PRIORITY_LABELS` label. A PR with any other head name, such as `ai/validation-refresh-light-clone`, was deferred (`PRIORITY_LANE pr=<n> outcome=deferred reason=priority_run_queued`) even with `ai:priority` on it, and nothing logged that the label was ignored.
  - A same-repository PR that carries one of those labels itself is now priority when GitHub's `headRefName` equals the listed head. It logs `PRIORITY_LANE pr=<n> outcome=first reason=verified_label`, is not held back while another priority run waits, and passes non-priority blockers in the merge train. A fork head never gets priority this way; an unknown fork state or a head-name mismatch gives none. A title, body or branch name alone still never gives priority.
  - The labels come from the sweep's existing head-gate GraphQL query and the merge train's existing metadata query. No new API calls, variables or jobs; log tokens are unchanged.

What this means for consumer repos: nothing to configure; the change arrives with the next wrapper sync.
