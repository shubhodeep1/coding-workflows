<!-- changelog: fixed -->
- **The unrouted-reply detector no longer flags a blocked issue whose run is still waiting for a runner.** Refs #10343, Refs #6630 (issue #11041).

  - Before posting its `ai:reclarify-unrouted:v1` advice, `detect_unrouted_blocked_comments` in `scripts/orchestrate_poll_process.sh` now checks each flagged issue for a run that is `queued`, `in_progress`, `waiting`, `requested` or `pending` and whose title ends in `[issue:<n>]`. It reads `actions/runs?event=issue_comment&created=>=<reply time>`, page 1 and then up to 3 pages in total. When it finds such a run, it skips the issue for this tick and logs `RECLARIFY_UNROUTED issue=<n> comment=<id> outcome=skip reason=run_pending run=<id>`. It posts no comment and sends no WARNING alert, and the next tick checks again.
  - If the lookup fails, the detector flags the issue as it did before and logs `reason=run_lookup_failed outcome=lookup_failed_flagging`.
  - A reply whose first line is `/answer` or `/approved` now gets reason `command_unrouted`, not `no_command`. The advice names the command and says to post `/reclarify` only if no `[issue:<n>]` run started, or the run finished without moving the issue out of `ai:blocked`. Each item from `classify_unrouted_blocked_issues` in `scripts/orchestrate_lib.py` now also has `command` and `created_at` fields.
  - The new switch `RECLARIFY_UNROUTED_PENDING_RUN_CHECK` defaults to `true`. Setting it to `false` (any case) turns the check off and restores the old behaviour.

What this means for consumer repos: when runners are backed up, a reply on a blocked issue no longer gets a false "unrouted" comment and alert, so nobody is told to post a `/reclarify` that would start a second, competing run.
