<!-- changelog: fixed -->
- **The unblock judge no longer files a fix-up that planning cannot route for a pull request with an unverified head.** Refs #11921.

  - When the judge has no verified state or default branch for a standalone, trusted pull request whose head is not `ai/issue-<n>` (for example `claude/...`), `fixup_head_route` (`scripts/unblock_actions.py`) now refuses the head with reason `head_unverified_unroutable`. A `descope` or `operator_step` verdict is then recorded as a `close` with `terminal_reason: fixup_head_unroutable` and the pull request is parked in the needs-human digest, through the existing #10383 parking path, instead of a line-less fix-up being filed on the default branch.
  - A missing head and an `ai/issue-<n>` head keep today's fix-up; a self-hosted runtime fix-up still goes to the default branch.
  - New off switch `UNBLOCK_FIXUP_UNVERIFIED_HEAD_PARK_ENABLED` (default `true`), forwarded by `.github/workflows/unblock_judge.yml`.

What this means for consumer repos: nothing to do; set the repository variable `UNBLOCK_FIXUP_UNVERIFIED_HEAD_PARK_ENABLED=false` to restore the previous fix-up.
