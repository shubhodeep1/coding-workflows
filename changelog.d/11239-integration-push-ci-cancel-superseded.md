<!-- changelog: changed -->
- **A newer push to an `orchestrator/project-*` branch now cancels the running CI push run for the superseded head.** Refs #11220, Refs #11209 (issue #11239).

  - `.github/workflows/ci.yml`'s workflow-level `cancel-in-progress` is now true for a push whose ref starts with `refs/heads/orchestrator/project-`. The group stays `ci-push-<ref>`, so the new head's run starts at once instead of waiting for the old run to finish; each autofix round on an integration PR no longer adds up to one full CI run of dead time.
  - Pushes to `main` and `stable` behave as before: the running push run always finishes, because check-failure triage, the triage resolution gate and heal-stale read it.
  - New repository variable `INTEGRATION_PUSH_CI_CANCEL_SUPERSEDED` (default `true`). Set it to `false` to restore the old behaviour (rollback).
  - No reader opens an issue for the cancelled superseded run: the rerun sweep skips it as `superseded_head`, heal intake reads only failed default-branch runs, and the other base and delta readers drop `cancelled`.

What this means for consumer repos: nothing changes; `ci.yml` is coding-workflows only.
