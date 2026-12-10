<!-- changelog: added -->
- **Alert relay Worker (`tools/alert-relay/`).** Refs #10896, Refs #10895.

  - A Cloudflare Worker that forwards every Telegram `sendMessage` unchanged (adding `X-Alert-Relay: 1` to every reply except its own 502/504 when Telegram never answered, which stay unmarked so the sender sends direct; after a relay timeout a late Telegram delivery can then duplicate the alert) and, when Telegram answered 200 with `ok:true` and `X-Alert-Source` names this repository or a repository in `.github/ai/consumer_repos.json` (and the bot, its chat and the source pass the `ALERT_CAPTURE_ALLOWLIST` gate; see the capture gate entry), buffers one `alert_inbox.v2` record in the `AlertBuffer` Durable Object, which commits it to the private repository `shubhodeep1/alert-inbox`. The bot token and chat id are never stored or logged. Logs use the new `ALERT_RELAY` prefix.
  - CI runs its vitest suite in the `tests-release-and-log-analysis` job, right after the claude-pool-broker tests.

What this means for consumer repos: nothing yet. The Worker is not deployed by this change; the pipeline senders try it first (see the alert relay senders entry) and fall back to direct Telegram sends until it is live. Activation (deploy and the `INBOX_GITHUB_TOKEN` and `ALERT_CAPTURE_ALLOWLIST` secrets) is an operator step.
