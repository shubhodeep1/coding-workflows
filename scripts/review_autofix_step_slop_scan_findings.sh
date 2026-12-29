#!/usr/bin/env bash
# Body of the "Collect local slop-scan findings" step in
# .github/workflows/review_autofix.yml, moved out of the workflow to keep it
# at or under 380,000 bytes, well under the 430,000-byte contract-test
# ceiling and GitHub's 512,000-byte workflow file limit (#12447). The step
# sources this file in its own shell, so the step's id:, if: and env: stay in
# the workflow; edit those there.
set -euo pipefail

write_slop_scan_sentinel() {
  local status="$1"
  cat > "${SLOP_SCAN_FINDINGS_FILE}" <<EOF
{
  "schema_version": 1,
  "collection_status": "${status}",
  "scanned_files": [],
  "findings": [],
  "suppressed_findings": []
}
EOF
}

mkdir -p "$(dirname "${SLOP_SCAN_FINDINGS_FILE}")"

case "$(printf '%s' "${SLOP_SCAN_ENABLED:-true}" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')" in
  1|true|yes|on)
    ;;
  *)
    write_slop_scan_sentinel "disabled"
    exit 0
    ;;
esac

slop_scan_script=""
# One trusted candidate path today; the loop shape is kept from the inline step (#12447).
# shellcheck disable=SC2066
for candidate in \
  "${GITHUB_WORKSPACE}/.codex-workflow-src/scripts/slop_scan_local.py"
do
  if [ -f "${candidate}" ]; then
    slop_scan_script="${candidate}"
    break
  fi
done

if [ -z "${slop_scan_script}" ]; then
  echo "::warning::slop_scan_local.py was not available in the workflow support checkout; continuing without slop-scan findings."
  write_slop_scan_sentinel "scan_error"
  exit 0
fi

if ! PYTHONDONTWRITEBYTECODE=1 python3 "${slop_scan_script}" \
  --changed-files "${PR_CHANGED_FILES_FILE}" \
  --repo-root "${GITHUB_WORKSPACE}" \
  --output "${SLOP_SCAN_FINDINGS_FILE}"; then
  echo "::warning::slop_scan_local.py failed; continuing without blocking review."
  write_slop_scan_sentinel "scan_error"
  exit 0
fi

if [ ! -s "${SLOP_SCAN_FINDINGS_FILE}" ]; then
  echo "::warning::slop_scan_local.py wrote no findings artifact; continuing without blocking review."
  write_slop_scan_sentinel "scan_error"
fi
