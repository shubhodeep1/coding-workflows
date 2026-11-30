<!-- changelog: changed -->
- **`unblock_judge.yml` now forwards the `UNBLOCK_FIXUP_HEAD_ROUTING_ENABLED` repository variable to the unblock judge (default `true`), so setting it to `false` turns off #10383's fix-up head routing.** Issue #10428 (Refs #10383). Before this, the variable had no effect and the routing stayed on by the script's default.

What this means for consumer repos: after the next `@stable` sync, setting the repository variable `UNBLOCK_FIXUP_HEAD_ROUTING_ENABLED=false` restores the old `ai/issue-<n>`-only fix-up routing; leaving it unset keeps the current behaviour.
