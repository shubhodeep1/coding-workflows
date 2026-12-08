<!-- agents: section="Cloudflare resources" -->
| Resource | Type | ID / name | Credential | Notes |
|---|---|---|---|---|
| alert-relay | worker | `alert-relay` (workers.dev only) | FT_GAMES_CF | Telegram alert relay and private alert inbox (#10896, plan Phase 1). Source `tools/alert-relay/`; Durable Object binding `ALERT_BUFFER` (class `AlertBuffer`, SQLite migration tag `v1`); secret `INBOX_GITHUB_TOKEN` (fine-grained, contents read/write on `shubhodeep1/alert-inbox` only) set with `wrangler secret put`. Not deployed by the PR that adds it; deploying and setting the secret is an operator step. |

<!-- agents: section="Stable log prefixes (contractual)" -->
- `ALERT_RELAY` alert relay Worker (#10896, `tools/alert-relay/src/index.ts`, `tools/alert-relay/src/buffer.ts`). Formats: `ALERT_RELAY forward status=<n>` (Telegram's status, or 502/504 on a network error/timeout), `ALERT_RELAY capture outcome=queued|skipped reason=<token>` (`queued` adds `source=<owner/repo> bot_id=<digits>`; skip reasons `telegram_not_ok`, `source_missing`, `source_invalid`, `inbox_unconfigured`, `registry_unavailable`, `source_unregistered`, `text_missing`, `buffer_unavailable`, `buffer_error`, `error`), `ALERT_RELAY flush outcome=written|retry|failed records=<n>` (`failed` adds `reason=not_fast_forward|http_<status>|invalid_response|config_invalid|error`) and `ALERT_RELAY buffer outcome=dropped records=<n> reason=over_cap`. Lines never carry the bot token, URL path, chat id, message text, request body, inbox paths or the `INBOX_GITHUB_TOKEN`.
LOG_PREFIX.name=ALERT_RELAY
