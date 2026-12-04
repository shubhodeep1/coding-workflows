<!-- changelog: fixed -->
- **A pipeline PR that leaves a `.claude/` live copy behind its template is held before it merges, so `main` no longer goes red waiting for the held sync PR.** Refs #10612 (Refs #10608, #10593).

  - Before, such a PR passed PR CI and merged; the post-merge sync then held the copy-back for a person, and every push CI on `main` and every release gate failed `tests/test_claude_template_live_parity.py` until someone merged it.
  - Now the merge lease is not granted to it and the final-CI resume does not merge it. The poll tick posts a comment naming each path to copy, adds `ai:needs-human`, withdraws auto-merge and files an operator-step entry. Once a later head has matching live copies, the poller removes the label, ticks the entry and the merge path resumes. Drift already on the base does not hold a PR. Branches the post-merge sync would auto-sync (non-pipeline branches in the same repository) are not held.
  - Each decision logs `CLAUDE_LIVE_COPY_PREMERGE_HOLD pr=<n> head=<sha12> mode=<m> paths=<n> inherited=<n> outcome=held|clear|exempt|unknown|disabled|skipped reason=<token>`. `scripts/operator_step_issue.py` gains a `done` subcommand (`OPERATOR_STEP_DONE`).
  - Switch: `CLAUDE_LIVE_COPY_PREMERGE_HOLD_ENABLED` (default `true`). `false` keeps today's behaviour.

What this means for consumer repos: nothing changes unless a PR edits `workflow-templates/.claude/` files, which consumer repositories normally do not have; the check stops before any extra API call.
