<!-- agents: section="Workflow file size limit" -->
- `ci.yml` step scripts (#11186): `ci.yml` reached 408,314 bytes, so four
  self-contained step bodies moved out verbatim into `ci_*.sh` files under
  `scripts/` that the step runs from the job's own checkout with a one-line
  `run: bash scripts/<name>.sh` (the pattern `ci_final_merge_ref_fresh.sh`
  and `ci_main_delta.sh` already used): `ci_shallow_fetch_base.sh` (the
  three identical "Fetch base commits for the shallow checkout (...)"
  steps), `ci_shared_shell_block_guard.sh`, `ci_install_actionlint.sh` and
  `ci_sandbox_python_tests.sh`. `ci.yml` stages no support bundle, so there
  is no resolving wrapper, `REQUIRED_BOOTSTRAP_SCRIPTS` entry or step-script
  registry. Each step keeps its `name:`, `id:`, `if:`, `env:` and
  `continue-on-error:`; `${{ }}` values reach the script only through
  `env:`. Each script sets `set -euo pipefail` itself, since `bash <file>`
  does not inherit the step shell's `-e`. Tests read the script file and pin
  the step's one-line `run:`. `tests/test_workflow_file_size_limit.py` also
  fails when `ci.yml` reaches `WORKFLOW_TEST_CEILING_BYTES` (430,000, from
  `scripts/ci_budget_watch.py`).
