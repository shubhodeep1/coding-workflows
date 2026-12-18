<!-- agents: section="Workflow architecture" -->
**files_touched glob-grant lint: warn at clarify time about globs over automation paths (Refs #10996).**
- A `files_touched` glob never counts as a trusted exact grant for an automation path, so a plan touching files under one holds with `path_not_granted`. The lint only reports this; it never widens what a glob grants.
- Helper: `scripts/files_touched_scope_guard.py --lint-grant --issue-body-file <f>` (`files_touched_glob_grant_findings`) flags glob entries whose first segment is an automation prefix, or is itself a wildcard matching one (`**`, `.git*/**`). Entries are reduced to `[A-Za-z0-9._/*?\[\]-]`, cut to 200 characters, at most 50. No API calls; always exit 0.
- Clarify: "Fetch issue comments" (after "Fetch issue metadata" writes `issue_body.txt`) runs the lint and posts one advisory comment carrying `<!-- ai:files-touched-glob-lint:v1 issue=<n> body=<sha256[:16]> -->`, skipped when a trusted comment (`[bot]` login or OWNER/MEMBER/COLLABORATOR) in the existing `ISSUE_ALL_COMMENTS_FILE` snapshot already has it. Fail open; the guard is an optional clarify support script (`stage_support_for_phase.sh`).
- Plan: `automation_path_plan_hold` in "Auto-approve clear plan" runs the lint on the live issue read (`CURRENT_ISSUE_JSON`) for a `path_not_granted` hold and adds an "Issue was filed with glob grants: ..." line (at most 20 entries). The hold marker and its dedupe keys are unchanged.
- Switch: `FILES_TOUCHED_GLOB_LINT_ENABLED` (default `true`; `false`, `0`, `no` or `off` turns both off).

<!-- agents: section="Stable log prefixes (contractual)" -->
- `SCOPE_GRANT_GLOB` — `files_touched_scope_guard.py --lint-grant` stdout (#10996): `SCOPE_GRANT_GLOB path=<entry> prefix=<prefix>[,<prefix>...]`, one line per glob grant over an automation prefix.
LOG_PREFIX.name=SCOPE_GRANT_GLOB
- `FILES_TOUCHED_GLOB_LINT` — files_touched glob-grant lint outcome (#10996). Clarify: `FILES_TOUCHED_GLOB_LINT phase=clarify issue=<n> outcome=posted|duplicate|post_failed entries=<k> body=<sha16>`, `outcome=clean|disabled entries=0`, `outcome=skipped reason=helper_absent|body_absent|helper_failed` (`helper_failed`: the guard exited non-zero, e.g. an older support ref without `--lint-grant`), `outcome=error[ reason=hash_failed|render_failed]`. Plan: `FILES_TOUCHED_GLOB_LINT phase=plan issue=<n> outcome=annotated|clean|disabled|skipped entries=<k>` (only on a `path_not_granted` hold; `skipped` also when the guard exits non-zero).
LOG_PREFIX.name=FILES_TOUCHED_GLOB_LINT
