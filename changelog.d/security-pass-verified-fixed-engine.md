<!-- changelog: changed -->
- **The security audit now reports which prior findings it verified as fixed.** Refs #11872 (issue #11874).

  - In findings-json mode, when `SECURITY_AUDIT_PRIOR_FINDINGS` supplies at least one prior finding, `scripts/security_audit.sh` adds a top-level `verified_fixed_finding_ids` array (sorted, without duplicates) to the `SECURITY_AUDIT_FINDINGS_OUT` JSON and logs `security-audit: verified-fixed=<n> of prior-findings=<m>`. The `schema_version` stays `security_audit_findings.v1`.
  - The rule is conservative: a prior id counts as fixed only when the model's raw output did not re-emit it. An id the model re-emitted is never counted as fixed, even when a post-filter (waiver, exclusion, confidence, scope, invalid/duplicate, upstream-managed) dropped it. Prior entries without a string id are never reported.
  - Output without prior findings, the weekly `issues` mode and the `security-audit.yml` path are unchanged byte for byte. `SECURITY_AUDIT_LINE_OWNERSHIP=off` still reports the list.
