<!-- changelog: fixed -->
- **The daily promote cycle pins its candidate again.** Since 2026-11-21 every cycle ran unpinned, because the pin pre-flight rejected `internal-sync-ai-labels.yml`, so any code merged into `main` during a cycle deferred the promotion.

`scripts/promote_main_cycle.sh` pins a cycle only when every `.github/workflows/internal-*.yml` names `@promote-candidate`. PR #8307 added `internal-sync-ai-labels.yml`, which calls `./.github/workflows/sync_ai_labels.yml` on purpose and never names that ref, and from then on every cycle logged `PROMOTE_CYCLE_PIN outcome=skipped reason=wrappers_not_pinned`. An unpinned cycle promotes only if no code commit lands on `main` between its smoke gate and its verifying run, which takes hours, so a passing smoke gate ended in `COMPREHENSIVE_PROMOTION_DEFERRED`. The pre-flight now accepts a wrapper whose reusable-workflow calls are all local, and names any wrapper it rejects on stderr.

| The numbers that matter | Value |
| --- | --- |
| Cycle job logs from 2026-11-26 to 2026-11-28 with `reason=wrappers_not_pinned` | 8 of 8 read |
| Wrappers in `.github/workflows/internal-*.yml` | 14 (13 pinned, 1 local caller) |
| Code PRs merged into `main` within 3 hours of the 2026-11-28 17:43 UTC smoke commit | 2 (#10163, #10110) |
| New env vars or log prefixes | 0 |

What this means for operators: the next promote cycle should log `PROMOTE_CYCLE_PIN outcome=frozen candidate=<sha>` and run its smoke gate on `promote-candidate`, and merges into `main` during the cycle ride the next cycle instead of deferring this one. If a cycle logs `reason=wrappers_not_pinned` again, the cycle job's stderr carries `pin_preflight: wrapper without @promote-candidate: <path>`.

### For contributors

A wrapper is exempt only when it has one or more `uses:` lines that name a `.github/workflows/` file and every one of them starts with `./`. A wrapper with a call at another ref, or with no reusable-workflow call at all, still keeps the cycle unpinned; this now includes a wrapper that names `@promote-candidate` on one call and another ref on a second call, which the old check accepted. `test_real_wrappers_and_support_pass_the_pin_preflight` in `tests/test_promote_main_cycle.py` runs the pre-flight against the repository's own workflow files, so a new wrapper that it rejects fails CI.
