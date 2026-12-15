<!-- changelog: added -->
- **Agent web egress, phase 3: OpenCode `webfetch` through the web-broker.** Refs #10805 (plan `docs/plans/agent-web-egress-self-learning-allowlist-plan.md`).

  - `scripts/write_opencode_config.sh` takes an optional `--web-fetch on|off` (default `off`). With `on`, only `webfetch` in the reviewer `permission` and `tools` maps becomes `allow` / `true`; `websearch` stays denied and the writer config does not change. The default output is byte-identical to before.
  - The OpenCode path of `scripts/review_untrusted_sandbox.sh` starts the host web-broker (`scripts/web_egress_launch.sh`) when `WEB_EGRESS_FETCH_ENABLED` (default `true`) is `true`, `claude_engine.py web-fetch-allowed --role` allows the role, and the broker comes up. It then allows `webfetch` in reviewer-shaped configs, mounts the broker socket, starts the in-container bridge on port 3129 and collects records on exit. Otherwise it logs `WEB_EGRESS outcome=skipped reason=<token> role=<role>`, forces `webfetch` to deny and runs as before. If the in-container bridge does not come up, it logs `reason=bridge_unavailable role=<role>` and runs with `webfetch` denied and no proxy. `--network none` stays.
  - `scripts/review_run_reviewers.sh` panel reviewers run OpenCode on the host, so they keep fetch off and log `WEB_EGRESS outcome=skipped reason=unsandboxed_host_run role=PANEL_REVIEWER` (or `reason=disabled`).

What this means for consumer repos: nothing to do. Set `WEB_EGRESS_FETCH_ENABLED=false` to turn agent web fetch off.
