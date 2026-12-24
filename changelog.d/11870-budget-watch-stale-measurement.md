<!-- changelog: fixed -->
- **The CI budget watcher no longer reopens an issue from a run older than its fix.** A job at 90% of its time limit or more used to get a new `ai:ci-budget` issue even when the measured run had started before the last fix merged.

On 2026-12-23, issue #11819 closed at 22:45 UTC when its fix merged. At 22:58 UTC, `scripts/ci_budget_watch.py` opened #11870 for the same job, `validate-scripts (unit-tests, 1)`, from a release gate that started at 19:14 UTC. Planning then stopped, because the work was already done, and sent two CRITICAL alerts. The watcher now logs `action=stale_measurement` in that case and waits for a newer run. If a newer run is still over the limit, it opens an issue right away.

What this means for operators: fewer blocked duplicate issues after a CI split merges. No variable changes.

### For contributors

An urgent finding now costs one extra read, the closed `ai:ci-budget` listing that non-urgent findings already use. Unclear cases (no run time, another matrix leg, an issue closed as not planned) still open an issue. An issue closed as completed holds the finding whatever its labels, because `ai:closed` also marks delivered closes.
