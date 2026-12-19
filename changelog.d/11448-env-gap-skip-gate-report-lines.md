<!-- changelog: fixed -->
- **Runner Env Gap Check no longer reports a droplet gap for test failures quoted in a PR body.**

`tools/runner_scaler/env_gap_check.py` matched `ModuleNotFoundError` inside the pre-push test gate's list of inherited failures, which jobs echo from the PR body, and raised a "DO runner environment gap" alert for a test that fails the same way on every runner (Runner Env Gap Check run 50066746710). Lines that quote a merge-base result are now skipped, as echoed script and env lines already were. A real `ModuleNotFoundError` from the job still counts.

What this means for operators: fewer false "DO runner environment gap" Telegram alerts; a module_not_found alert now points at the runner, not at a repository's own failing tests.
