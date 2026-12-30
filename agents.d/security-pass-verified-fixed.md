<!-- agents: section="Stable log prefixes (contractual)" -->
- `SECURITY_PASS_VERIFIED_FIXED` (`scripts/orchestrate_poll_process.sh`, Refs #11872): `tracking_issue=<N> ids=<comma list>`, informational, once per audit after the head recheck when the engine reports verified-fixed prior finding ids (`run_security_pass_inline`); ids sanitized to `[A-Za-z0-9._:-]` (others become `_`). No state write, comment or API call.
LOG_PREFIX.name=SECURITY_PASS_VERIFIED_FIXED
