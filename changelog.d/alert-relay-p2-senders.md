<!-- changelog: changed -->
- **Telegram alerts go through the alert relay first.** Refs #10945, Refs #10895.

  - `tg_helpers.sh` (`tg_send_msg`, `tg_send_msg_direct`, `tg_send_report_msg`), the `gh_helpers.sh` rate-limit alert, the runner scaler and the inline Telegram sends in `implement_handle_guard_block.sh`, `update_workflows.yml`, `implement.yml`, `validation-refresh.yml`, `test-and-mark-stable.yml`, `issue_pr_status.yml` and `check_failure_triage.yml` now POST to `ALERT_RELAY_URL` (default `https://alert-relay.shubhodeep.workers.dev`, https only, 5 s timeout) with `X-Alert-Source`, `X-Alert-Level` and `X-Alert-Run-Url`. A reply carrying `X-Alert-Relay: 1` is final; a failure, timeout or missing header sends the same message straight to api.telegram.org, so alerts keep arriving while the relay is not deployed.
  - New optional repo variable `ALERT_RELAY_URL`; set it to `off` to send straight to Telegram from the six workflows listed above. Other workflows that source `tg_helpers.sh` without mapping the variable keep the relay default, and the runner scaler reads `ALERT_RELAY_URL` from its own process environment.

What this means for consumer repos: nothing to do. Until the relay is deployed each send costs at most 5 s more before the direct send; set `ALERT_RELAY_URL=off` to skip the relay in the listed workflows.
