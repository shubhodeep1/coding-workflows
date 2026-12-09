<!-- changelog: fixed -->
- **The plan step now enforces `PIPELINE_WIP_CAP` and the red-base hold, and held issues are released oldest first.** Refs #10924, Refs #10987 (issue #11006).

  - The default support-staging path never installed `scripts/plan_base_ci_gate.sh`, so "Auto-approve clear plan" in `plan.yml` skipped both holds without a log line. The helper is now staged into the verified plan support bundle (`scripts/stage_support_for_phase.sh plan`). The step sources it from there when no staged copy exists (`SUPPORT_SCRIPTS_VERIFY` `exact` or `ref`). A skip now logs `AI_PHASE_GATE_V1 phase=plan gate=auto_approve reason=hold_helper_unavailable outcome=skipped staged=<flag> helper=<state>`.
  - FIFO: a fresh plan is held (`PIPELINE_WIP_CAP ... reason=queue_waiting`) while older held issues still fill the free slots. The poller posts the existing hold comment once per plan, so issues it holds get a place in the queue. It posts it only for plans its later gates would approve, so a plan held for a human never blocks the queue. An issue escalated to `ai:needs-human` or carrying a stall-recovery latch label takes no queue place either. A truncated listing disables only its own part (queue or exemption), and a missing part logs a `::notice::`.
  - An issue that an open release-blocker heal issue waits on (`AI_DEPENDENCY_WAIT_V1`) is no longer held (`reason=release_blocker_dependency`).
  - All new reads fail open. They cost one GraphQL call per plan run or poller process.

What this means for consumer repos: the red-base hold (and the cap, where `PIPELINE_WIP_CAP` is set) now also runs on the plan step when the workflow support bundle is verified. A skip is visible in the plan log.
