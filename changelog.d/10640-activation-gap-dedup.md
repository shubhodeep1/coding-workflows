<!-- changelog: changed -->
- **Activation verification opens one fix issue per open gap, not one per merged PR.** Issue #10640.

  - Before the model call, `scripts/activation_verify.sh` lists the open activation-fix issues once and passes their gap titles to the model (`open_activation_fix_gaps`), so it can reuse an already-tracked gap's exact title.
  - Each code gap gets keys (a hash of its title, plus each `*_OPERATOR_STEP` placeholder it names, or else each runbook path). A runbook path alone never holds a gap, because unrelated gaps often cite the same runbook. A new fix issue records them on a hidden second line `<!-- ai:activation-gaps:v1 keys=... -->`; the first line is unchanged. Older fix issues have their keys rebuilt from their own entries.
  - A gap an open fix issue already holds goes into no new issue. The holder gets one "Also found after PR #M" comment (posted once per source), and the verdict comment says "already tracked in #N". When every gap is held, nothing is created (`ACTIVATION_VERIFY ... outcome=fix_issue_reused reason=gap_already_open issue=<n>`).
  - Switch: `ACTIVATION_GAP_DEDUP_ENABLED` (default `true`). `false`, or a failed open-issue lookup, keeps the per-source behaviour.

What this means for consumer repos: after the next `@stable` sync, a gap that stays open across a series of merged PRs keeps one activation-fix issue, with an "also found after" note per later PR, instead of a new issue each time. Set the repository variable `ACTIVATION_GAP_DEDUP_ENABLED=false` to go back to one fix issue per merged PR. Existing duplicate issues are not closed automatically.
