<!-- agents: section="Stable log prefixes (contractual)" -->
- `PLAN_AUTO_APPROVAL` (`workflow-templates/ai-plan.yml`, job `sign-automated-approval`, step "Sign plan approval": `outcome=skip reason=credentials_unset missing=<comma list of GH_PAT|AI_PIPELINE_APPROVAL_SECRET|AI_PIPELINE_APPROVER_LOGIN>`; printed with a `::warning::` prefix only when `AI_PIPELINE_APPROVAL_SECRET` or `AI_PIPELINE_APPROVER_LOGIN` is set (a partial configuration), as a plain line when neither is set; names only, never values; the step exits 0 and posts no approval).
LOG_PREFIX.name=PLAN_AUTO_APPROVAL
