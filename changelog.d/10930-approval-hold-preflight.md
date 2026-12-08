<!-- changelog: changed -->
- **Implement stops before the agent when `/approved` lands on an automation-path plan hold whose exact paths are still not granted.** Issue #10930.

  - A new `implement.yml` step, "Approval automation-path hold preflight", runs right after the `/approved` claim. It reads the trusted `ai:automation-path-plan-hold:v1` markers posted after the newest trusted plan and asks the commit guard (`files_touched_scope_guard.py --check-automation-paths`) about their exact paths, using the grant file the job already wrote. If the guard would refuse, the run posts one comment listing the `files_touched` lines to add, returns the issue to `ai:awaiting-approval` and adds no `ai:scope-blocked`. Logs `IMPLEMENT_APPROVAL_HOLD_PREFLIGHT`.
  - The commit-time guard is unchanged, the step never widens a grant, and every error (a missing or unreadable grant included) lets the run continue as before. With `ALLOW_WORKFLOW_EDITS` off, held `.github/workflows/` paths are not checked, since the commit path discards those edits. `IMPLEMENT_APPROVAL_HOLD_PREFLIGHT_ENABLED=false` turns it off.

What this means for consumer repos: a hand `/approved` on a plan whose automation paths are still missing from `files_touched` gets an immediate comment instead of a full implement run that ends in `ai:scope-blocked`. Refs #10910.
