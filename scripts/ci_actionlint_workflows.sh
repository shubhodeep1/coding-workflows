#!/usr/bin/env bash
# Body of the `.github/workflows/ci.yml` static-checks step
# "Actionlint — reusable workflows and consumer templates", moved out of the
# workflow verbatim to keep ci.yml under its size budget (#11334). actionlint is
# on PATH from the earlier "Install actionlint" step
# (scripts/ci_install_actionlint.sh). tests/test_ci_yml_step_scripts.py pins it.
set -euo pipefail
# Lint every workflow file in this repo and every consumer template.
# The internal-*.yml wrappers pin `uses:` to @main, so a PR that
# breaks a reusable workflow body or a template schema will fail
# this gate before it lands and starts breaking in-flight
# orchestrator runs on feature branches.
#
# `-shellcheck=` disables actionlint's shellcheck integration over
# inline `run:` blocks. Shell script static analysis is already
# covered by the standalone `ShellCheck static analysis` step
# further down in this job, which runs shellcheck on every
# `scripts/*.sh` file. Enabling it here would surface ~30
# pre-existing style/info/warning findings in unrelated reusable
# workflow `run:` blocks that are out of scope for this gate.
shopt -s nullglob
files=(.github/workflows/*.yml workflow-templates/*.yml)
if [ "${#files[@]}" -eq 0 ]; then
  echo "::warning::No workflow files matched — skipping actionlint"
  exit 0
fi
actionlint -shellcheck= "${files[@]}"
