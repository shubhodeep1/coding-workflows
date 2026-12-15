<!-- changelog: fixed -->
- **The plan step's red-base approval hold and work-in-progress cap now run on the default unified support staging path.** Refs #11294
  - `scripts/stage_support_for_phase.sh` stages `plan_base_ci_gate.sh` as an optional plan helper, and "Stage workflow support files" sets `PLAN_BASE_CI_GATE_STAGED` from whether the verified bundle holds a regular, non-symlink copy.
  - "Auto-approve clear plan" sources the helper from `${SUPPORT_SCRIPTS_DIR}` (only when `SUPPORT_SCRIPTS_VERIFY` is `exact` or `ref`) on the unified path and from the legacy staged `scripts/` copy otherwise, never from a checkout copy or a symlink.
  - A skipped hold is no longer silent: it logs `AI_PHASE_GATE_V1 phase=plan gate=auto_approve reason=hold_helper_unavailable outcome=skipped staged=<flag> helper=<state>`, plus a `::warning::` while `RED_BASE_APPROVAL_HOLD_ENABLED` is not an off value (`false`, `0`, `no`, `off`).
