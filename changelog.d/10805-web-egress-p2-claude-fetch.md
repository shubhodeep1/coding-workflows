<!-- changelog: added -->
- **Agent web egress, phase 2: Claude `WebFetch` through the host web-broker.** Refs #10805 (issue #10960, plan `docs/plans/agent-web-egress-self-learning-allowlist-plan.md`).

  - Every Claude role except `SECURITY_JUDGE`, `SECURITY_AUDIT`, `ALERT_BREAK_GLASS_REVIEWER` and `TG_GROUP_POOL` (untrusted Telegram content; its workflow keeps an agent with no network) gets the `WebFetch` tool. It reaches the web only through the phase 1 `web-broker` of `scripts/dependency_registry_proxy.py`, which admits allowlisted hosts and records every decision. The container keeps `--network none`; it reaches the broker through a bridge on `127.0.0.1:3129` that is the CLI's `HTTPS_PROXY` (loopback stays in `NO_PROXY`, so model traffic never uses the web proxy).
  - New `scripts/web_egress_launch.sh` (`web_egress_start`, `web_egress_docker_args`, `web_egress_collect`) is used by `scripts/codex_isolated_exec.sh --engine claude --claude-web-fetch`, `scripts/clarify_isolated_run.sh` and the Claude path of `scripts/review_untrusted_sandbox.sh`. Records are copied, tagged with role, engine, repo, run id, workflow, job and subject, to `${RUNNER_TEMP}/web-egress/records-<container>.jsonl`.
  - `scripts/claude_engine.py`: `settings --web-fetch` (allow rule in the `read` profile) and `web-fetch-allowed --role R`. `scripts/ai_engine.sh`: `web_egress_fetch_decide` and the `AI_ENGINE_CLAUDE_WEB_FETCH_NOTE` instructions note.
  - Fails closed: when the switch is off, the role is a security role, the proxy has no `web-broker`, the lists are missing or invalid, or the broker does not start, the run goes on exactly as before and logs `WEB_EGRESS outcome=skipped reason=<token> role=<role>`.

Rollback: set the repository variable `WEB_EGRESS_FETCH_ENABLED=false` (default `true`), or revert.

What this means for consumer repos: Claude runs staged through `ai_engine_stage_support` can fetch allowlisted documentation pages; other paths log a skip and behave as before.
