#!/usr/bin/env bash
# Body of the `.github/workflows/ci.yml` static-checks step "Python syntax
# check", moved out of the workflow verbatim to keep ci.yml under its size
# budget (#11334). It reads no env values. tests/test_ci_yml_step_scripts.py
# pins it.
set -euo pipefail
python3 -m py_compile scripts/emit_event.py
python3 -m py_compile scripts/ai_memory.py
python3 -m py_compile scripts/ai_memory_lib.py
python3 -m py_compile scripts/ai_context_utils.py
python3 -m py_compile scripts/issue_attachment_bundle.py
python3 -m py_compile scripts/generate_symbol_diff_summary.py
python3 -m py_compile scripts/orchestrate_lib.py
python3 -m py_compile scripts/task_state.py
python3 -m py_compile scripts/ai_labels.py
python3 -m py_compile scripts/collect_workflow_logs.py
python3 -m py_compile scripts/analyze_workflow_logs.py
python3 -m py_compile scripts/render_scenario_trace.py
python3 -m py_compile scripts/workflow_retro.py
python3 -m py_compile scripts/semantic_cache.py
python3 -m py_compile scripts/check_workflow_script_refs.py
python3 -m py_compile scripts/workflow_failure_heal.py
# Phase 4b smoke-test fixture (only run from
# test-and-mark-stable.yml). py_compile catches syntax-level
# breakage (parse errors, indentation) early in CI; it does
# NOT exercise imports, so import-time errors (e.g. missing
# pytest at runtime) still surface only when Phase 4b
# actually runs the test on the smoke runner.
python3 -m py_compile tests/test_e2e_editor_smoke_canary.py
