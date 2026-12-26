<!-- agents: section="Stable log prefixes (contractual)" -->
- `PLAN_AUTOPILOT_AUDIT_SIZE` (`scripts/plan_autopilot.py` `finish_audit`, issue #12060): one line per successful plan audit, `PLAN_AUTOPILOT_AUDIT_SIZE plans=<n|unknown> classified=<n> archived=<n> refreshed=<n>`, integers only, printed only after the result validates (never on failure, timeout or capacity wait), so the cost of each plan can be worked out from the PLAN_AUDIT engine cost.
LOG_PREFIX.name=PLAN_AUTOPILOT_AUDIT_SIZE
