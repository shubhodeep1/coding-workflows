<!-- changelog: fixed -->
- **The CI budget watch opens an issue for a matrix leg while another leg's issue is open.** Refs #11709 (Refs #11501, #11708).

  - All legs of a matrix job share one `ai:ci-budget` marker, so an open issue for `tests-system-python (16)` hid `tests-system-python (5)`, which reached its 30-minute limit 8 times in 19 hours with every finding logged `action=exists`.
  - `scripts/ci_budget_watch.py` now reads the open issue's leg the way the re-file cooldown reads a closed one (#11121). When every open issue with the marker names another leg, it logs `CI_BUDGET_ISSUE ... action=exists_bypass reason=other_leg open_issue=<n> job="<job>"` and opens the issue. An unreadable leg, the same leg, or a job without a matrix still logs `action=exists`.
  - At most one new issue is opened per marker per run (`action=exists reason=opened_this_run`). No extra API call. A job cancelled at its limit after running steps is reported, as before.

What this means for consumer repos: nothing to configure; `budget-watch` runs only in this repository.
