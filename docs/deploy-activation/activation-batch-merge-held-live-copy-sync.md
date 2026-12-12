# Deploy-Activation Log — batch: merge the held .claude live-copy sync (pre-push hook)

- Reference: https://github.com/shubhodeep1/coding-workflows/issues/10041 (operator-steps issue), shared step "Merge the held .claude live-copy sync PR"
  (+ secondary refs, each "Activation of PR #N" in shubhodeep1/coding-workflows: #10574, #10575, #10633; held sync PR #10593)
- Deploy target: shubhodeep1/coding-workflows
- How it runs: `.claude/hooks/prepush_affected_tests.py` is the live pre-push hook in interactive sessions of this repo; `.github/workflows/sync-claude-live-copies.yml` (push to main touching `workflow-templates/.claude/**`) keeps it in step with the template, holding pipeline-branch changes on draft PRs from `ai/sync-claude-live-copies-held`
- Status: LIVE
- Last updated: 2026-12-07
- Last note: Live hook on main is byte-identical to the template (same mode); no later held PR exists; the step is ticked for all three entries.
- Human-steps issue: https://github.com/shubhodeep1/coding-workflows/issues/10041 — keys pr-10574, pr-10575, pr-10633

## Scope

Only the shared step "merge the held live-copy sync" for each entry. The
entries' other steps, if any, belong to their own sessions.

## Runbook
1. [x] Verify `.claude/hooks/prepush_affected_tests.py` on main is byte-identical to `workflow-templates/.claude/hooks/prepush_affected_tests.py`, same mode — covers pr-10574 «Merge the held .claude live-copy sync for prepush_affected_tests.py», pr-10575 «Merge the held live-copy sync PR so this repo's hook gets the owner check», pr-10633 «Live .claude copy update is held for human approval (pipeline-branch provenance)» — done 2026-12-07: on main 8093ce91da03 both paths are `100755 blob 6cb2882b448b`; live copy has `MAX_STAMP_BYTES` (line 86), the `O_NOFOLLOW` read (line 1519) and the owner check without the `index and` clause (line 1527)
2. [x] Check for a later held sync PR on `ai/sync-claude-live-copies-held` — done 2026-12-07: PRs from that branch are #10593 (merged 2026-12-04), #8404 (merged), #6819 (closed); none open. Branch tip 56678794 is #10593's merged head
3. [x] Tick the step in each entry of issue #10041 — done 2026-12-07: entries were signed github-actions[bot] comments (7374817745, 7385290103, 7402822587), so ticked copies were posted as new comments 7470968773, 7470969593, 7470970370; each re-read and matches the intended body byte for byte
4. [x] Verify LIVE — done 2026-12-07: same evidence as step 1; nothing waits on a person

## Notes
- PR #10593 was the held sync for 151a63b1bd5e (PR #10574); its later refreshes carried #10575 and #10633. After it merged, PR #10252 (2026-12-04) changed both copies together, so main's live copy and template are equal at blob 6cb2882b448b.
- The held branch still exists, but its content is older than main's (blob d408514a11b5). Nothing on it needs merging.
