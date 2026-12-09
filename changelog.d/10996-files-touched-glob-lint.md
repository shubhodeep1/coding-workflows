<!-- changelog: added -->
- **Clarify now warns when `files_touched` grants automation paths through a glob, instead of the author finding out at the plan hold.** Refs #10924, Refs #10930, Refs #10987 (issue #10996).

  - New `scripts/files_touched_scope_guard.py --lint-grant --issue-body-file <f>` mode prints one `SCOPE_GRANT_GLOB path=<entry> prefix=<prefix>` line per `files_touched` entry that is a glob over an automation prefix (`.github`, `.claude`, `scripts`, `prompts`, `workflow-templates`), including a wildcard first segment such as `**`. It reuses the existing parser, makes no API calls and always exits 0.
  - Clarify's "Fetch issue comments" step (after "Fetch issue metadata" writes the issue body) runs the lint and posts one advisory comment per issue body revision (marker `<!-- ai:files-touched-glob-lint:v1 issue=<n> body=<sha16> -->`, deduped against trusted comments). Clarification continues as normal; nothing is blocked.
  - Plan's `path_not_granted` hold comment adds an "Issue was filed with glob grants: ..." line when the lint matches.
  - What a glob grants is unchanged: automation paths still need exact grants.
  - Rollback: set the repository variable `FILES_TOUCHED_GLOB_LINT_ENABLED=false` (default `true`).

What this means for consumer repos: an issue whose `files_touched` uses `scripts/**` or `.github/**` gets an early advisory comment at clarify time; no gate changes.
