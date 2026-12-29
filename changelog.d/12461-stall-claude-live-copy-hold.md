<!-- changelog: fixed -->
- **Stall recovery no longer judges or re-triggers review on a PR held by the `.claude` live-copy release.** The live-copy pre-merge hold parks a PR with `ai:needs-human` and a per-head marker comment, and only a person can clear it. Stall recovery did not see that hold: it asked the stall judge, turned `escalate_human` back into `retrigger_review`, and each re-trigger produced a new head that needed its own review and final CI (#12219, #12285, #12304). The shared owner-hold check in `scripts/orchestrate_poll_process.sh` now recognises the hold (open PR, `ai:needs-human`, trusted marker for the current head), so the judge call and every re-trigger, close and reissue path stop with `STALL_SKIP ... reason=pr_ai_hold detail=claude_live_copy_hold` and no attempt is counted. A push or the person's release resumes normal recovery on the next tick.

| The numbers that matter | Value |
| --- | --- |
| Extra API calls | 0 outside the sync repository or without `ai:needs-human`; otherwise 1 paginated PR-comments read per PR head per poller run |
| Failed read | fails open (today's behaviour), not cached |

What this means for operators: watch for `STALL_CLAUDE_LIVE_HOLD pr=<n> head=<sha12> outcome=held` in poller logs; the existing operator step from the hold is still the action to take.
