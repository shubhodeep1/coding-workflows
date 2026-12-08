<!-- changelog: fixed -->
- **A trusted `/approved` on an issue with no phase label now restores `ai:awaiting-approval` and implements, instead of skipping without a trace.** Refs #10910, Refs #10930 (issue #10935).

  - The implement "Precheck approval phase label" step restores the label and continues only when all of these hold: the `/approved` came from a person (user type `User`, association OWNER, MEMBER or COLLABORATOR, not `[auto-approved-by-plan]`); the issue has no pipeline phase label; it has none of `ai:scope-blocked`, `ai:destructive-blocked`, `ai:needs-human`, `ai:blocked`, `ai:orchestrator-tracking`, `ai:claude-capacity-wait`, `ai:merge-lease-wait`, `ai:split-to-project`; and a trusted implementation plan comment (same predicate as "Extract plan") exists at or before the approval. Any other case skips as before; an issue with no phase label also gets an `AI_PHASE_GATE_V1 ... gate=no_phase_restore ... outcome=skip` line and a warning that names the recovery.
  - The `ai:scope-blocked` guard comment now says that removing the label leaves no phase label, and that `ai:awaiting-approval` must be added back before `/approved` unless a trusted plan is already on the issue.
  - Rollback: set the repository variable `IMPLEMENT_NO_PHASE_APPROVAL_RESTORE_ENABLED=false` (default `true`).

What this means for consumer repos: a maintainer who clears a guard label and posts `/approved` gets an implementation run instead of a silent green skip. Nothing changes for issues that carry any phase or stop label.
