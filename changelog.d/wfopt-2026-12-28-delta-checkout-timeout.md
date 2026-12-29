<!-- changelog: changed -->
- **A test now pins the 5-minute limit on the `tests-main-delta` checkout step in CI.** Refs #12360 (workflow-optimization report 2026-12-28, finding S1). Run 52168288080 spent 3,598 s cloning in this step until the job timeout cancelled it. The limit itself came with #12302. There is nothing to configure.
