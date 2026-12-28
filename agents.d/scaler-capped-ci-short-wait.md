<!-- agents: section="Workflow architecture" -->
- **A capped full CI run always waits `CI_CAP_HOLD_MIN_SECONDS` first.** `_ci_cap_hold` (`tools/runner_scaler/runner_scaler/reconcile.py`) holds a final or integration run without cap room for 600 s from its oldest queued job even when GitHub-hosted runners look idle. After that the conditions of the longer hold (`CI_CAP_HOLD_SECONDS`) decide.
