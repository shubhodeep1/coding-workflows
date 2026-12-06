<!-- agents: section="Interactive slash-command model selection" -->
- Held `.claude/` live-copy syncs are auto-approved when safe (issue #10627).
  With `CLAUDE_LIVE_SYNC_AUTO_APPROVE_ENABLED` unset, empty or `true`,
  `scripts/sync_claude_live_copies.py sync` runs the deterministic tripwires
  of `scripts/claude_live_sync_auto_approve.py` on every held path (added lines
  only, fail closed; protected/ineligible paths, added or removed files, mode
  changes, symlinks, unparseable or oversized diffs, network, process,
  credential env, env dump, file write, new import, obfuscation; a push that
  also changed the helper, the sync script, the prompt, the workflow or the
  reviewer harness (`codex_isolated_exec.sh`, its workspace helper and broker,
  `write_codex_config.sh`, the model catalog, `install-codex`) holds as
  `gate_changed_in_push`; a command file's `allowed-tools:`/`hooks:`
  frontmatter line holds as `protected_path`). The verdict reply must be the
  one JSON object and nothing else; a held alert carries the reviewer's
  reasons and the first added lines of the diff. A hit publishes today's held draft with an
  `Auto-approval:` line. When every path passes, `sync` publishes nothing and
  writes a hash-bound review bundle (`claude_live_sync_review.v1`) under
  `CLAUDE_LIVE_SYNC_REVIEW_DIR` plus the step output `review_pending=true`.
  The workflow's step "AI security review of held .claude sync" (no GitHub or
  Telegram secret) runs `claude_live_sync_auto_approve.py review`: Codex in the
  read-only `codex_isolated_exec.sh` container with
  `prompts/mode-claude-live-sync-review.txt`, model
  `CLAUDE_LIVE_SYNC_REVIEW_MODEL` (then `WORKFLOW_EDITOR_MODEL`). The step
  "Publish reviewed .claude sync" runs `sync_claude_live_copies.py sync-finish`:
  it re-checks the bundle against the checkout (`bundle_mismatch` holds),
  accepts only one JSON object with exactly `verdict` and non-empty `reasons`,
  and on `approve` puts every path on `ai/sync-claude-live-copies` with one
  `<!-- claude-live-sync-auto-approve:v1 -->` PR comment (at most one extra
  REST call; no new GraphQL). Anything else publishes the held draft; all or
  nothing across held paths. New step outputs `held_detail` and
  `auto_approved`; the Telegram alert also fires when `sync-finish` did not
  succeed. The helper's `evaluate_paths`, `build_review_prompt` and
  `parse_review_reply` are the shared API for the pre-merge drift hold (#10612).

<!-- agents: section="Stable log prefixes (contractual)" -->
- `CLAUDE_LIVE_SYNC_AUTO_APPROVE` — auto-approval of held `.claude/` live-copy syncs (issue #10627; `scripts/claude_live_sync_auto_approve.py`, `scripts/sync_claude_live_copies.py`). Formats: `CLAUDE_LIVE_SYNC_AUTO_APPROVE path=.claude/<p> tripwire=pass|<rule> review=approve|hold|error|skipped outcome=approved|held`; `CLAUDE_LIVE_SYNC_AUTO_APPROVE skip reason=disabled|invalid_switch`; `CLAUDE_LIVE_SYNC_AUTO_APPROVE review_pending paths=<n> authorized=<n>`; `CLAUDE_LIVE_SYNC_AUTO_APPROVE review engine_rc=<n>`; `CLAUDE_LIVE_SYNC_AUTO_APPROVE comment pr=<n> outcome=posted|failed`; `CLAUDE_LIVE_SYNC_AUTO_APPROVE error reason=review_dir_symlink|review_dir_overlaps_checkout|review_dir_unavailable|review_bundle_write_failed`.
LOG_PREFIX.name=CLAUDE_LIVE_SYNC_AUTO_APPROVE
