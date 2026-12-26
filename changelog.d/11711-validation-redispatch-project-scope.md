<!-- changelog: fixed -->
- **Another project's validation run no longer holds back a stale re-dispatch.** Refs #11711, #11710, #11510.

  - The stale re-dispatch check in `dispatch_validation_if_needed` now waits only for an active run of the same project (`[tracking:<n>]` in the run title) or an active run with no marker. Another project's run, or a standalone `[tracking:0]` run, no longer blocks it. A skip logs `VALIDATION_REDISPATCH_SKIP reason=<own_run_active|unmarked_run_active> blocking_run=<id>`.
  - The poller reads the validation workflow's runs once per tick (`per_page=100`, at most 2 reads) instead of the 5 newest runs per stale project, so an older active run of the same project is no longer missed.
  - New repository variable `MAX_CONCURRENT_VALIDATION_PROJECTS` (default `3`, integer 1-100) bounds how many projects validate at once; at the bound, dispatch waits (`VALIDATION_CONCURRENCY outcome=bound_reached`). Each tick processes the `ai:validating` project that has waited longest first (`VALIDATION_WAIT_ORDER`). Wedged queued runs never count.

What this means for consumer repos: nothing to do; set `MAX_CONCURRENT_VALIDATION_PROJECTS` to change how many projects may validate at the same time.
