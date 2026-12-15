<!-- changelog: changed -->
- **Pipeline alerts are no longer copied to the public `ai/alert-inbox` branch; the alert relay captures them into the private inbox instead.** `.github/ai/alert_inbox.json` now ships `"relay_capture": true`.

The alert relay Worker (`tools/alert-relay`, plan `docs/plans/telegram-alert-relay-private-inbox-plan.md`) began capturing on 2026-12-15. Every Telegram alert sent through it by a registered source is written to the private repository `shubhodeep1/alert-inbox` as an `alert_inbox.v2` record. With the switch on, `alert_inbox_mode` returns `off`, so `tg_send_msg` stops sending a second copy of each coding-workflows alert to the public intake (`alert-inbox-intake.yml`). Telegram delivery is unchanged. If the relay is unreachable, senders fall back to `api.telegram.org`, and that alert is not captured. The relay also does not capture alerts Telegram rejects, alerts from sources not on its capture allowlist, or alerts it drops at the per-bot quota or buffer cap; the dispatch capture no longer records any of these.

| The numbers that matter | Value |
| --- | --- |
| Switch | `relay_capture` in `.github/ai/alert_inbox.json` |
| Inbox | `shubhodeep1/alert-inbox`, schema `alert_inbox.v2` |
| Rollback | set `relay_capture` back to `false` |
| `ALERT_RELAY_URL=off` | senders that receive it send straight to Telegram; while `relay_capture` is `true` their alerts are not captured, so also set `relay_capture` back to `false` (senders it does not reach keep relaying and are still captured) |

What this means for operators: alerts from coding-workflows, the consumer repositories and the production apps that use the shared pipeline bot all land in one private inbox. The public `ai/alert-inbox` branch stops receiving new records once this change is in a `@stable` release.
