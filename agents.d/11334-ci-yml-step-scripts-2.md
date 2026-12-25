<!-- agents: section="Workflow file size limit" -->
- `ci.yml` step scripts, second batch (#11334): seven more self-contained
  step bodies moved out verbatim with the #11186 pattern (one-line
  `run: bash scripts/<name>.sh`, no resolving wrapper or bootstrap entry):
  `ci_agents_md_direct_edit_check.sh`, `ci_actionlint_workflows.sh`,
  `ci_python_syntax_check.sh`, `ci_shellcheck_scripts.sh`,
  `ci_ai_label_sync_smoke.sh`, and `ci_prepare_template_live_copies.sh`
  (shared by the two identical "Prepare template-only PR live copies for
  ..." steps). `tests/test_ci_yml_step_scripts.py` pins each step's
  one-line `run:`, its `if:` and `env:`, and the scripts' shebang,
  `set -euo pipefail` and lack of `${{`. Tests that read a moved body read
  the script file instead. Pytest-list steps stay inline because
  `tests/test_ci_wires_every_test_file.py`, the sharding tests and
  `scripts/ci_cancelled_rerun.py` read their text.
