<!-- changelog: changed -->
- **The heal intake's duplicate-issue gate now also sees open issues of any label that name the failed run.** Refs #10644, Refs #10910.

  - On 2026-12-08 the intake filed #10922 and #10923 for gate run 47966939488 although #10910 (`ai:engine-claude`) already named that run: the gate's candidate listed only `ai:workflow-heal` issues. `scripts/workflow_failure_heal_intake.sh` now searches the target repository for open issues whose title or body names the reported run id (and, for a release or promotion run, the release gate run it already fetched), at most 2 searches of 10 results each, and lists them first in the candidate's `existing_issues`. The report's own source issue, closed issues, pull requests and comment-only matches are left out.
  - A failed search adds nothing (fail open). The gate still decides and re-verifies the target. The 30,000-byte candidate cap is unchanged; heal issues are dropped before run-id matches. New log line: `WORKFLOW_HEAL dedup_gate_run_id_search outcome=<added|none|failed|skipped> runs=<n> matches=<n>`.

What this means for consumer repos: nothing to change; heal reports filed for consumer repositories get the same search in the repository the issue would be opened in.

Refs #10928
