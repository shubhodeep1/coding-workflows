<!-- changelog: fixed -->
- **A `stable_release_stale` release-blocker heal targets the default branch.** (issue #11984)

  - Only the default-branch copy of `scripts/auto_release_stable.sh` reports `stable_release_stale`, so a heal planned against `stable` could not find the code it cited and planning blocked (#10324). `scripts/workflow_failure_heal_intake.sh` now diagnoses a listed release-blocker reason against the default branch and files its heal issue with `Target branch:` set to that branch, logging `target_branch_retarget ... reason=release_blocker_reporter_on_default`. Other reasons, including `last_gate_failed`, still target the blocked branch.
  - The retarget applies whether the diagnosis classifies the report as a workflow defect, inconclusive or a consumer-app defect; the issue body still names the held-back branch as `Blocked branch:`.
  - Repository variable `WORKFLOW_HEAL_RELEASE_BLOCKER_DEFAULT_BRANCH_REASONS` (default `stable_release_stale`) lists the reasons; `none` restores the previous routing (an empty repository variable is replaced by the default).
