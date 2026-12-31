#!/usr/bin/env bash
# Body of the `.github/workflows/ci.yml` tests-release-and-log-analysis step
# "AI label sync dry-run smoke", moved out of the workflow verbatim to keep
# ci.yml under its size budget (#11334). GH_TOKEN comes from the step env:;
# GITHUB_REPOSITORY from the runner. Only label-contract defects fail it (see the
# comment above the step). tests/test_ci_yml_step_scripts.py pins it.
set -euo pipefail
RESULT_JSON="/tmp/ai-label-sync-dry-run.json"
PYTHONDONTWRITEBYTECODE=1 python3 scripts/ai_labels.py sync-labels \
  --contract-file .github/ai/label_contract.v1.json \
  --repo "${GITHUB_REPOSITORY}" \
  --dry-run > "${RESULT_JSON}" || SYNC_RC=$?
python3 - <<'PY' "${RESULT_JSON}" "${SYNC_RC:-0}"
import json
import sys
from pathlib import Path

# sync-labels exits 1 when every label errored (for example a token
# or rate-limit failure); that alone is not fatal here. Any other
# exit code, or no parseable JSON, still fails the step.
sync_rc = int(sys.argv[2])
if sync_rc not in (0, 1):
    print(f"::error::AI label sync dry-run exited {sync_rc}")
    sys.exit(1)
try:
    payload = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
except (OSError, ValueError) as exc:
    print(f"::error::AI label sync dry-run produced no JSON result (exit {sync_rc}): {type(exc).__name__}")
    sys.exit(1)
assert set(payload) == {"created", "updated", "unchanged", "deleted", "errors"}
assert isinstance(payload["errors"], list)
validation_failures = [
    error
    for error in payload["errors"]
    if isinstance(error, dict)
    and (
        error.get("action") == "validate"
        or "100-character limit" in str(error.get("message", ""))
    )
]
if validation_failures:
    # Collapse CR/LF and other whitespace so a label name cannot start a new workflow command.
    failing_labels = sorted({" ".join(str(error.get("label", "<unknown>")).split()) for error in validation_failures})
    print(
        "::error::AI label sync dry-run: label contract validation errors for: "
        + ", ".join(failing_labels)
    )
    sys.exit(1)
PY
