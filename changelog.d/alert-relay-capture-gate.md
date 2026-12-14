<!-- changelog: security -->
- **Alert relay captures only allow-listed bots, chats and sources.** Refs #10895, Refs #10898 (issue #10943).

  - `tools/alert-relay/` writes an inbox record only when the bot id is in the new `ALERT_CAPTURE_ALLOWLIST` Worker secret, Telegram's answer names that bot (`result.from.id`) and one of its allow-listed chats (`result.chat.id`), and the `X-Alert-Source` repository is both listed for the bot (`@registry` means `SELF_REPO` plus `consumer_repos.json`) and in the registry. A missing or invalid allow-list captures nothing. `SELF_REPO` no longer bypasses the check.
  - The `AlertBuffer` Durable Object accepts at most `CAPTURE_PER_BOT_PER_MIN` (default 30) records per bot per minute and holds at most `BOT_QUOTA_BYTES` (default 524288) per bot, dropping only the over-quota bot's oldest records; the global 2 MB cap stays as a backstop. Forwarding to Telegram and the answer to senders are unchanged.

What this means for consumer repos: nothing. The relay is not deployed yet; activation sets `ALERT_CAPTURE_ALLOWLIST` alongside `INBOX_GITHUB_TOKEN`.
