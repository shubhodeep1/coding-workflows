<!-- changelog: changed -->
- The hourly runner env gap check (`tools/runner_scaler/env_gap_check.py`, run by `.github/workflows/runner-env-gap-check.yml`) no longer reads the same completed run's jobs listing twice in one pass: the window scan now seeds the per-pass `run_jobs_cache` that the GitHub-hosted baseline lookup already used, with completed runs whose listing read succeeded only (an in-progress run or a failed read is read again). This is REUSE-001 from the 2026-12-31 workflow optimisation report, after run 52888313858 spent 116 api_calls. The `api_calls=` log key is unchanged apart from its value, and no environment variable is added.

What this means for consumer repos: nothing to do.
