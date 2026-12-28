<!-- changelog: fixed -->
- **Stall recovery no longer auto-approves a workflow-heal plan that the plan workflow held as outside the heal scope.** `plan.yml` checks a heal plan against the heal scope marker and, when the plan reaches outside it, posts an `ai:automation-path-plan-hold:v1` hold with a `heal_scope_*` reason. The poller's own approval check did not look at that hold, so once a work-in-progress slot freed up, standalone stall recovery posted `/approved`, and the implement run did all its work before the commit guard refused it with `out_of_heal_scope` (#11118 and #11841 were each closed and re-filed by hand). `_plan_auto_approval_gate` in `scripts/orchestrate_poll_process.sh` now holds such an issue right after the owner-approval check, while a trusted heal-scope hold is newer than its newest trusted plan, and logs `STALL_SKIP issue=<n> reason=heal_scope_hold`. The skip does not count as a recovery attempt. Once per hold comment it posts a comment with the `<!-- ai:heal-scope-hold-approval-skip:v1 issue=<n> hold=<id> -->` marker and sends one Telegram WARNING asking a person to re-file the heal, ask for a narrower plan with `/reclarify`, or reply `/approved`. A newer plan clears the hold. These issues also no longer take a place in the work-in-progress approval queue (`scripts/plan_base_ci_gate.sh`), so they cannot hold other plans back.

| The numbers that matter | Value |
| --- | --- |
| Wasted implement runs in the audit window | 2 |
| New GitHub reads | 0 |
| New writes | at most 1 comment per hold |

What this means for operators: the guard is on by default. Set the repository variable `STALL_APPROVE_HEAL_SCOPE_HOLD_GUARD_ENABLED=false` to restore the previous behaviour in both the poller and the plan workflow. A human `/approved` is not affected.
