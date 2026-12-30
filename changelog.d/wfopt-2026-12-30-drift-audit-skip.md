<!-- changelog: changed -->
- **The daily drift audit no longer takes a runner when it is switched off.** `.github/workflows/drift-audit.yml` now skips its `drift-audit` job at the job level unless the repository variable `DRIFT_AUDIT_ENABLED` is `true`, `1`, `yes` or `on` (any letter case), the same values `scripts/drift_audit.sh` accepts. Before, a default install started the job every day only for the script to log `skipping.` and exit. A run with the switch off now shows the job as skipped. The step-level switch and the script's own check are unchanged, and there is nothing to configure.

Refs #12592
