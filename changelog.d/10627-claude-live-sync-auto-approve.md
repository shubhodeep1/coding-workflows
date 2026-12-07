<!-- changelog: changed -->
- **Held `.claude/` live-copy syncs now go live without a person when they are safe.** Refs #10627.

  - A `.claude/` template change that came from a pipeline branch used to wait on a draft PR (`ai/sync-claude-live-copies-held`) until the owner reviewed it, which kept `main`'s parity test red for hours. Now every held path first goes through deterministic tripwires (no AI): it must be an edit of an existing file under `hooks/` or `commands/`, and the lines it adds must not open the network, launch a process, read a credential-shaped environment variable, dump the environment, write files, add an import or carry an encoded payload. When every path passes, one AI security review in a credential-free, network-isolated container decides. Only a strict `approve` puts the change on the auto-merge-eligible sync PR, with a PR comment recording the result; anything else keeps the held draft and sends one Telegram warning with the reason.
  - Switch: `CLAUDE_LIVE_SYNC_AUTO_APPROVE_ENABLED` (default `true`; `false` keeps every held sync for a person). Model: `CLAUDE_LIVE_SYNC_REVIEW_MODEL` (default `WORKFLOW_EDITOR_MODEL`, then `openai/gpt-6-sol`).

What this means for consumer repos: nothing changes; the sync workflow runs only in coding-workflows.
