<!-- changelog: changed -->
- **Alert inbox capture is on.** `tg_send_msg` now copies WARNING, ERROR and CRITICAL alerts into the `ai/alert-inbox` branch, and still sends them to Telegram as before.

`.github/ai/alert_inbox.json` now ships `"capture_enabled": true`. `route_warning_error_to_inbox` stays `false`, so every alert still reaches Telegram. This is rollout step 2 of `docs/plans/alert-triage-auto-heal-plan.md`. Consumer repositories start capturing after the next `@stable` release. The hourly `alert-triage.yml` job (enabled with `ALERT_TRIAGE_ENABLED=true`, still in dry run) reads the inbox and logs `ALERT_TRIAGE` decisions without acting on them.

| The numbers that matter | Value |
| --- | --- |
| `capture_enabled` | `true` (was `false`) |
| `route_warning_error_to_inbox` | `false` (unchanged) |
| Triage schedule | `17 * * * *` |

What this means for operators: Telegram alerts are unchanged. The inbox branch starts filling, so the triage job has real input to review in dry run. To roll back, set `capture_enabled` back to `false` and release.
