<!-- changelog: fixed -->
- **`UNBLOCK_FIXUP_HEAD_ROUTING_ENABLED` now works as a repository variable.** Issue #10427 (Refs #10383, Refs #10391): `unblock_judge.yml` passes it to the judge step (default `true`), so setting it to `false` turns fix-up head routing off without a code change.

What this means for consumer repos: after the next `@stable` sync, setting the repository variable `UNBLOCK_FIXUP_HEAD_ROUTING_ENABLED=false` turns unblock fix-up head routing off; leaving it unset keeps it on.
