<!-- agents: section="Pre-push affected-test gate" -->
**Remediation no-code precheck (issue #12875).** Before the image build and the first container run, `implement_prepush_test_gate_remediation_precheck` in `scripts/implement_step_prepush_test_gate.sh` skips the implement gate with `PREPUSH_TEST_GATE phase=implement outcome=skipped reason=remediation_no_code_pending` (status 0, no summary file, like `reason=no_changes`) only when every condition holds, checked in this order:
- `REMEDIATION_NO_CODE_GUARD_ENABLED` is `true` (default `true` in the script; the gate step forwards the same expression as `Commit changes`).
- `PRIOR_PR_BASELINE_BRANCH` is empty (same expression as `Commit changes`).
- `HEAL_ROUTE` is not `true`.
- `ISSUE_BODY_FILE` is a regular, non-symlink file.
- The trusted `files_touched_scope_guard.py` comes from `IMPLEMENT_STAGED_SUPPORT_RUN_DIR`, else from `.codex-workflow-src/scripts/` copied to `${RUNTIME_DIR}/prepush_gate_support/`; the PR checkout's copy is never used.
- `--remediation-no-code-check` exits 40 over `${RUNTIME_DIR}/prepush_gate_remediation_paths.txt`: the gate's changed-path list plus `git -c core.quotePath=false diff --name-only --no-renames HEAD` (captured inside the staged-support restore window), so a rename that moves code away still counts as code.
- The trusted module's `select` over that list, followed by `git diff --name-status --no-renames HEAD` plus untracked files as `A\t<path>` (captured in the same window, so a new file counts as added, as in the gate run), leaves `affected_tests`, `companion_files`, `registry_checks` and `static_checks` all empty (embedded helper mode `selection_empty`; a missing or non-list key is `invalid` and fails open).
- With `PERSIST_REPAIR_LOOP_ENABLED=true`, the plan done-check adds no tests.

Exit 0, a non-empty selection, done-check tests or an unmet switch run the gate silently. Errors run the gate and log `outcome=info reason=remediation_precheck_fail_open detail=<helper_missing|copy_failed|list_failed|helper_exit_N|selection_failed>`. The commit-step remediation no-code guard in `scripts/implement_commit_changes.sh` is unchanged and stays authoritative.
