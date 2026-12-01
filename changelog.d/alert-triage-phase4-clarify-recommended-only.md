<!-- changelog: changed -->
- **Clarify questions on `ai:alert-triage` issues are always answered with their RECOMMENDED options and never page the operator.** Refs #9394 (plan `docs/plans/alert-triage-auto-heal-plan.md`, Phase 4, decision Q10; issue #10285).

  - `clarify.yml`'s "Standalone auto-decide" step does not delegate an `ai:alert-triage` issue to the clarify-respond worker. It posts the RECOMMENDED picks through `scripts/orchestrate_parse_and_post_answer.sh` with Telegram silenced, so the loop guard still applies `ai:blocked` and comments but sends no WARNING. Log: `STANDALONE_AUTO_DECIDE issue=<n> outcome=recommended_only reason=alert_triage_recommended_only`.
  - `clarify.yml`'s "Clarification required" Telegram alert is skipped for these issues (`AI_PHASE_GATE_V1 phase=clarify gate=tg_alert reason=alert_triage_recommended_only outcome=skip`), including when a question has no RECOMMENDED option; the triage job's 24-hour stuck-issue escalation is the backstop. A human `/reclarify` still pages.
  - `orchestrate_clarify_respond.yml`'s standalone gate skips these issues (`gate=standalone reason=alert_triage_recommended_only`), so only one answer is posted.
  - The label is read from the issue data both workflows already fetch; no GitHub API call is added.

What this means for consumer repos: nothing changes until an issue carries the `ai:alert-triage` label. Every other issue keeps today's behaviour.
