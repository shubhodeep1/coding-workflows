<!-- changelog: changed -->
- **Four coding-workflows CI jobs run on 4 GB droplets.** `tests-system-python` (32 shards), `tests-hooks-and-orchestrator`, `tests-sync-quick` and `tests-main-delta-shards` ask for the run's `do-runner-ci-<run id>-4gb` label when final CI runs on droplets. The runner scaler serves that label on its CI small size (`RUNNER_SCALER_CI_SMALL_DROPLET_SIZE`, default `s-2vcpu-4gb`) with the `ci-4gb` boot profile, whose CI parity check uses 3500/2500 MB memory floors.

Measured on 8 GB CI droplets over 21-24 runs each, these jobs peaked at 1.0-2.0 GB and used about one core: 77% of CI job time. `static-checks` (3.4 GB) and the CPU-heavy jobs (`orchestrate-poll`, `tests-heal-plan-and-validation`, `tests-main-delta`, the sandbox, promote and release tests) keep the full CI droplet size. The estimated saving is about $20 a day.

What this means for operators: the scaler change is already live on the hotfix branch. If a 4 GB job runs out of memory, move it back by deleting its `-4gb` in `ci.yml` and in `CI_4GB_JOBS` (`tests/test_runner_image_pin_contract.py`).
