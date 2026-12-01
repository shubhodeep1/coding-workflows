# Deploy-Activation Log — Hourly alert triage and auto-heal (project #9394)

- Reference: #9394   (+ batched broker-redeploy step of PRs #6648, #9451, #9995, #10174)
- Deploy target: shubhodeep1/coding-workflows
- How it runs: cron `17 * * * *` from default branch (`.github/workflows/alert-triage.yml`), gated by `vars.ALERT_TRIAGE_ENABLED`; daily watchdog in `workflow-log-analysis.yml`; capture via `tg_send_msg` when `.github/ai/alert_inbox.json` `capture_enabled` is true
- Status: IN_PROGRESS
- Last updated: 2026-12-01
- Last note: 2026-12-01: ALERT_TRIAGE_ENABLED=true set (dry run), capture PR #10482 open for the owner to merge. Broker redeploy is prepared (dry run and vitest passed at 58389fe) and waits for main CI and the owner's deploy go.
- Human-steps issue: https://github.com/shubhodeep1/coding-workflows/issues/10041 — keys project-9394, pr-9995, pr-10174; https://github.com/shubhodeep1/coding-workflows/issues/6211 (closed tracker) — keys pr-6648, pr-9451

## Runbook
1. [ ] Redeploy `claude-pool-broker` (FT_GAMES_CF) from the verified, protected `main` tip — covers project-9394 «claude-pool-broker Worker not yet redeployed with the new allowlist entries»; pr-9995 «Deploy the claude-pool-broker Worker from the merge commit»; pr-10174 «Redeploy the claude-pool-broker Worker from main so the all-branches SHA check goes live»; pr-6648 «Redeploy the Claude pool broker» (closed tracker #6211); pr-9451 «Redeploy claude-pool-broker so the cs_investigate.yml allowlist entry takes effect» (closed tracker #6211)
2. [ ] Open a PR setting `capture_enabled: true` in `.github/ai/alert_inbox.json` (read at `scripts/alert_inbox_capture.sh:82-105`, default false); owner merges — covers project-9394 «Alert inbox capture ships disabled» (the later `route_warning_error_to_inbox` flip is part of that step too) — 2026-12-01: PR https://github.com/shubhodeep1/coding-workflows/pull/10482 opened, waiting for the owner to merge it and for an `@stable` release
3. [ ] Set repo var `ALERT_TRIAGE_ENABLED=true` (read at `.github/workflows/alert-triage.yml:79`, unset = skipped); review dry-run `ALERT_TRIAGE` decisions from a few hourly runs; then `ALERT_TRIAGE_DRY_RUN=false` (default true) — covers project-9394 «Hourly triage job and watchdog gated off by ALERT_TRIAGE_ENABLED» — 2026-12-01: `ALERT_TRIAGE_ENABLED=true` set and read back; dry-run flip pending review of hourly runs once the inbox has records
4. [ ] Owner chooses which of `ALERT_TRIAGE_SELF_FIX_ENABLED`, `ALERT_TRIAGE_BREAK_GLASS_ENABLED`, `ALERT_TRIAGE_AUTO_ROLLBACK_ENABLED`, `ALERT_TRIAGE_STABLE_HOTFIX_ENABLED` to set to true (all default false) — covers project-9394 «Self-fix, break-glass and fleet routes gated off by default»
5. [ ] Verify LIVE

## Notes
- 2026-12-01 planning reads: the live Worker script was last uploaded 2026-11-26T06:12Z. Later versions are hourly `triggered_by: secret` redeploys of the same code. The live bundle already contains `cs_investigate.yml`, `workflow-sha-cache` and `workflow_sha_compare` (#9451 and #9995 are live; observability is enabled). It lacks `alert-triage.yml`, `alert-self-fix.yml` and `workflow_sha_check_all_branches` (#10174 and #9394 are not live).
- Secrets `GH_PAT`, `OPENROUTER_API_KEY`, `TG_BOT_SECRET` and var `TG_ADMIN_CHAT_ID` are present; no `ALERT_TRIAGE_*` var is set.
- Entry comments for project-9394, pr-9995 and pr-10174 are signed `github-actions[bot]` comments (as=shubhodeep1), so ticks go in new comments. pr-6648 and pr-9451 are plain owner comments on closed tracker #6211. Per the activation routine's instructions for this batch, those are edited in place there (only the matching line).
- 2026-12-01 broker preflight at 58389fef70cd087227a3d6e27e3348d02ff9bc7f (main is protected): a clean detached worktree; `npm ci --ignore-scripts` with no credentials; `wrangler deploy --dry-run` (offline, no credentials, Node 26) bundles 42.75 KiB with the expected bindings; `vitest run` 167/167 passed. The new bundle contains `alert-triage.yml`, `alert-self-fix.yml` and `workflow_sha_check_all_branches`. GitHub check-runs on that SHA were still queued (runner backlog), so the deploy waits for them.
- Local pytest of `tests/test_tg_helpers_alert_inbox.py` fails 18 tests on this Mac on unchanged main too (environment); #10482 adds no failures.
