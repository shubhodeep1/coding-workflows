<!-- changelog: fixed -->
- **The Drift Audit no longer raises a WARNING for review runs that failed at startup.** A run that ends in `startup_failure` starts no job and has no log, so it now counts as having no log to scan, the same as a cancelled or skipped run, instead of as missing log coverage.

  On 2026-12-08 the audit sent "Partial log coverage: fetched 83, missing 1" at WARNING. It had found no drift, and the one missing run (47899774140) was an AI Review & Autofix run that ended in `startup_failure`. `scripts/drift_audit.sh` now includes `startup_failure` in `UNSCANNABLE_CONCLUSIONS`, so such runs show up in the `unscannable=` count of the `DRIFT_AUDIT_COVERAGE` line and leave the coverage verdict `full`. If a log can still be fetched, it is scanned as before.

What this means for operators: a "Partial log coverage" WARNING again means a log that should exist could not be fetched. Startup failures are still reported by the workflow-failure heal intake and check triage.
