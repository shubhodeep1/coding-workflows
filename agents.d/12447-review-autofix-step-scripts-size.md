<!-- agents: section="Workflow file size limit" -->
- `review_autofix.yml` step scripts, #12447 batch (402,751 bytes before,
  376,150 after; 50,000+ under the 430,000-byte test ceiling). Thirteen
  `codex-agent` step bodies moved into new `review_autofix_step_<slug>.sh`
  files under `scripts/`, behind the standard resolving wrapper, with `REQUIRED_BOOTSTRAP_SCRIPTS`,
  `REVIEW_AUTOFIX_STEP_SCRIPTS` and `docs/INVENTORY.md` entries:
  - fail closed (`::error::`): "Telegram editor-changes-lost warning",
    "Run Codex resolver, validate, stage, commit", "Review-blocked judge
    decision", "Show review sandbox prepare-failure evidence (failure only)",
    "Record reviewer consensus candidate in memory (fail-open)", "Detect
    review-blocked break-glass override", "Retrieve reviewer memory context
    (fail-open)", "Mark outage-caused review-blocked labels (autofix
    exhaustion)", "Collect local slop-scan findings";
  - fail open (`always()` steps, `::warning::`): "Post AI Materiality
    Advisory comment", "Cache linked issues references", "Stage review-issue
    ledger for cache save", "Stage review-issue ledger for partial finalize
    cache save".
  - Shell options: bodies that ran without `-u`/`pipefail` (the `set +e`
    bodies and the editor-changes-lost body) open with `set -euo pipefail`
    then `set +u +o pipefail`, so the options match the step's `bash -e`.
  - `${{ github.repository }}`, `${{ github.server_url }}` and
    `${{ github.run_id }}` became `${GITHUB_REPOSITORY}`,
    `${GITHUB_SERVER_URL}` and `${GITHUB_RUN_ID}`. The two ledger stage-out
    steps read the workspace path from the step env entry
    `REVIEW_LEDGER_STAGE_OUT_WORKSPACE_PATH`
    (`${{ steps.workspace_state.outputs.workspace_path }}`); the stage-in
    step stays inline.
  - Deliberately inline: the gate job's "Resolve trusted review support
    commit" (runs before any verified script checkout), "Stage workflow
    support files" (the staging step itself), "Capture runtime context"
    (pinned inline by `test_capture_runtime_context_stays_inline`), "Build
    semble index" (cross-workflow parity tests) and "Run reviewer models".
