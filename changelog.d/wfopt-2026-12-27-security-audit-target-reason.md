<!-- changelog: changed -->
- Security audit: the "Resolve audit target" step now names the check that failed before its unchanged `::error::Security audit branch or checkout path is invalid.` line, as `SECURITY_AUDIT_TARGET outcome=invalid reason=<token>` with `default_branch_missing`, `default_branch_invalid`, `ref_invalid` or `checkout_path_exists`. The single combined error gave no clue in bitsafe.io run 52054308197. The exit code is unchanged, and no branch or ref value is logged.

Refs #12504
