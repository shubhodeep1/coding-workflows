#!/usr/bin/env bash
# Body of the `.github/workflows/ci.yml` static-checks step "ShellCheck static
# analysis", moved out of the workflow verbatim to keep ci.yml under its size
# budget (#11334). It reads no env values; this file is itself one of the
# scripts/*.sh files it checks. tests/test_ci_yml_step_scripts.py pins it.
set -euo pipefail
# Issue #6680: ShellCheck 0.9.x (the runner image's copy) always runs
# its dataflow analysis, which takes the runner down on
# scripts/orchestrate_poll_process.sh. ShellCheck 0.10+ honours that
# file's `# shellcheck extended-analysis=false` directive, so pin it.
# A failed install keeps the runner's copy with a warning.
sc=shellcheck
if python3 -m pip install --quiet 'shellcheck-py==0.10.0.1'; then
  sc_dir="$(python3 -c 'import sysconfig; print(sysconfig.get_path("scripts"))')" || sc_dir=""
  if [ -x "${sc_dir}/shellcheck" ]; then
    sc="${sc_dir}/shellcheck"
  else
    echo "::warning::ShellCheck 0.10.0.1 installed but ${sc_dir:-<unknown>}/shellcheck is missing; using $(command -v shellcheck || echo 'no shellcheck')."
  fi
else
  echo "::warning::Could not install ShellCheck 0.10.0.1; using $(command -v shellcheck || echo 'no shellcheck')."
fi
"${sc}" --version
for f in scripts/*.sh .claude/hooks/*.sh workflow-templates/.claude/hooks/*.sh; do
  "${sc}" --severity=error "$f" && echo "OK: $f" || { echo "FAIL: $f"; exit 1; }
done
