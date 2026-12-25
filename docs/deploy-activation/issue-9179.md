# Deploy-Activation Log — Unblock fix-up #9179 (admit the ChatGPT pool config to the review sandbox)

- Reference: #9179 (unblock-judge fix-up for PR #9112, closed as completed)   (+ PR #9180, project #8969, human-steps issue #6211)
- Deploy target: shubhodeep1/coding-workflows
- How it runs: pull_request review (`scripts/review_untrusted_workspace.py` admission rule, on by default via `REVIEW_SANDBOX_ADMIT_CHATGPT_POOL_CONFIG_ENABLED`)
- Status: LIVE
- Last updated: 2026-12-07
- Last note: Only step verified done and ticked in closed tracker #6211 (comment 6784806122).
- Human-steps issue: https://github.com/shubhodeep1/coding-workflows/issues/6211 (closed tracker) — keys unblock-fixup-9179

## Runbook
1. [x] Clear the needs-human block on fix-up #9179 — covers unblock-fixup-9179 «Unblock fix-up #9179 is blocked (needs-human)» on closed tracker #6211 — done 2026-12-07: already resolved, verified. PR #9180 merged 2026-11-13T03:46Z (merge commit e38e4ff); #9179 lost `ai:needs-human` 2026-11-13T03:46Z and closed as completed 2026-11-13T04:02Z. main has `CHATGPT_POOL_CONFIG_PATH` / `REVIEW_SANDBOX_ADMIT_CHATGPT_POOL_CONFIG_ENABLED` in `scripts/review_untrusted_workspace.py:139-162` and `.github/ai/chatgpt_pool.json` in the admitted lists of `scripts/review_apply_fixes.sh`. Ticked in place in the owner's entry comment 6784806122 on #6211 (only that line changed, re-read and verified).

## Notes
- 2026-12-07: the open tracker #10041 has no entry for key unblock-fixup-9179, so the #6211 comment is the authoritative one.
- 2026-12-07: PR #9112 (the item this fix-up unblocked) was closed unmerged. `.github/ai/chatgpt_pool.json` reached main through #8971 instead, so nothing is left for #9112. Activation of the reviewer trial itself is tracked in `issue-8969.md`.
