<!-- changelog: changed -->
- **Pinned promote cycles now run the proving and verifying projects at the same time.** Refs #11254, Refs #11209, Refs #11160 (issue #11259, plan `docs/plans/shorten-promote-cycle-plan.md` phase P1).

  - The orchestrator poller dispatches the verifying run on the first tick after a pinned proving project is bound, instead of after the proving merge (`COMPREHENSIVE_VERIFICATION_DISPATCHED ... mode=concurrent`). `scripts/apply_analysis_on_main.sh` gains `APPLY_ANALYSIS_CONCURRENT` (default `false`), which adds the marker line `apply-analysis-concurrent: true` and concurrent wording to the pinned role prose.
  - The second project to reach ready-to-merge promotes the frozen candidate. The first records `ready_first` (`COMPREHENSIVE_PROMOTION_READY_FIRST`) and merges with the freeze kept. A sibling that ended without merging defers the promotion as `sibling_failed` and releases the freeze; a sibling that cannot be read holds the merge up to `COMPREHENSIVE_PROMOTION_HOLD_MAX_SECS`.
  - Switch: `PROMOTE_CYCLE_CONCURRENT_VERIFYING_ENABLED` (default `true`). Any other value restores the sequential dispatch on the next tick; a cycle already running concurrently still finishes under the concurrent rules. Unpinned cycles are unchanged.

What this means for consumer repos: nothing, unless the repository runs the daily promote cycle in pinned mode; then a cycle finishes roughly one project-length sooner.
