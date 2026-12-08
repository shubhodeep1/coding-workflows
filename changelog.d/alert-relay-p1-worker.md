<!-- changelog: added -->
- **Alert relay Worker (`tools/alert-relay/`).** Refs #10896, Refs #10895.

  - A Cloudflare Worker that forwards every Telegram `sendMessage` unchanged (adding `X-Alert-Relay: 1`) and, when Telegram answered 200 with `ok:true` and `X-Alert-Source` names this repository or a repository in `.github/ai/consumer_repos.json`, buffers one `alert_inbox.v2` record in the `AlertBuffer` Durable Object, which commits it to the private repository `shubhodeep1/alert-inbox`. The bot token and chat id are never stored or logged. Logs use the new `ALERT_RELAY` prefix.
  - CI runs its vitest suite in the `tests-release-and-log-analysis` job, right after the claude-pool-broker tests.

What this means for consumer repos: nothing yet. The Worker is not deployed by this change and no sender uses it; activation (deploy and the `INBOX_GITHUB_TOKEN` secret) is an operator step.
