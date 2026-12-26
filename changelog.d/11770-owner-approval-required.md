<!-- changelog: added -->
- **New label `ai:owner-approval-required`: automation never approves the plan.** Refs #11767 (issue #11770).

  - `plan.yml` ("Auto-approve clear plan") checks the label first, before every other hold, from the issue it already read: no `/approved`, no grant write, no plan split, no work-in-progress queue marker. It logs `AI_PHASE_GATE_V1 phase=plan gate=auto_approve reason=owner_approval_required outcome=defer`, and the "Plan awaiting approval" alert goes out at CRITICAL.
  - The poller never posts `/approved` for a labelled issue: `_plan_auto_approval_gate` holds it first (work-in-progress cap release, managed and standalone stall recovery), the standalone stall loop and managed stall detection skip it at `ai:awaiting-approval`, and the staged-support `ai:needs-human` latch release skips it. Labelled plans take no place in the work-in-progress approval queue.
  - The unblock judge resets the stage label but posts no `/approved` for a labelled issue; it sends a WARNING instead.
  - `implement.yml` starts a labelled issue only for the owner's own `/approved` (author association `OWNER`, no automation marker, `[auto-` opening or poller footer), or for a retrigger after the owner approved the newest plan. Anything else skips with `reason=owner_approval_required` and the issue stays at `ai:awaiting-approval`.
  - The consumer template's signed approval job (`sign-automated-approval` in `workflow-templates/ai-plan.yml`) does not read the label yet and can still post its signed `/approved [auto-approved-by-plan]`; `implement.yml` refuses it, so implementation does not start.
  - The label is not an escalation label, so it does not trigger the workflow-failure heal intake (unlike holding an issue with `ai:needs-human`).

What this means for consumer repos: nothing to do. Add `ai:owner-approval-required` to an issue whose plan only the owner may approve; without the label nothing changes.
