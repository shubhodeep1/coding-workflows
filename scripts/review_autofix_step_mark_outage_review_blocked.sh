#!/usr/bin/env bash
# Body of the "Mark outage-caused review-blocked labels (autofix exhaustion)" step in
# .github/workflows/review_autofix.yml, moved out of the workflow to keep it
# at or under 380,000 bytes, well under the 430,000-byte contract-test
# ceiling and GitHub's 512,000-byte workflow file limit (#12447). The step
# sources this file in its own shell, so the step's id:, if: and env: stay in
# the workflow; edit those there.
set -euo pipefail
set -uo pipefail
helper="${SUPPORT_SCRIPTS_DIR:-}/provider_outage.py"
[ -f "${helper}" ] || { echo "PROVIDER_OUTAGE op=mark_label outcome=skip reason=helper_missing"; exit 0; }
outage_status="${RB_JUDGE_PROVIDER_STATUS:-unknown}"
[[ "${outage_status}" =~ ^[a-z0-9_]{1,20}$ ]] || outage_status="unknown"
outage_provider="${RB_JUDGE_PROVIDER:-openrouter}"
[[ "${outage_provider}" =~ ^[a-z0-9_-]{1,40}$ ]] || outage_provider="openrouter"
# Issue #12038: a broker outage alerts at WARNING; its 24 h cap escalates.
outage_level="CRITICAL"
[ "${outage_provider}" != "claude-broker" ] || outage_level="WARNING"
if [ "${REVIEW_BLOCKED_LABELLED_RESOLVED:-}" = "true" ]; then
  # Issue #7099: mark exactly the issues the label step labelled.
  items="$(printf '%s' "${REVIEW_BLOCKED_LABELLED_ISSUES:-}" | tr ',' '\n')"
else
  echo "PROVIDER_OUTAGE op=mark_label outcome=fallback reason=labelled_set_unavailable"
  items="$(printf '%s' "${LINKED_ISSUES_JSON:-[]}" | jq -r '.[].number' 2>/dev/null || true)"
  [ -n "${items}" ] || items="$(printf '%s' "${LINKED_ISSUE_FALLBACK_NUMBERS_JSON:-[]}" | jq -r '.[]' 2>/dev/null || true)"
  [ -n "${items}" ] || items="${PR_NUMBER}"
fi
while IFS= read -r item; do
  [[ "${item}" =~ ^[0-9]+$ ]] || continue
  PYTHONDONTWRITEBYTECODE=1 python3 "${helper}" mark-label --repo "${REPOSITORY}" --item "${item}" --pr "${PR_NUMBER}" --head "${AUTOFIX_FAILURE_HEAD_SHA:-}" --run "${GITHUB_RUN_ID:-}" --provider "${outage_provider}" || true
done <<< "${items}"
alert_file="$(mktemp)"
PYTHONDONTWRITEBYTECODE=1 python3 "${helper}" open --repo "${REPOSITORY}" --kind outage --provider "${outage_provider}" --status "${outage_status}" --alert-out "${alert_file}" || true
if [ -s "${alert_file}" ] && [ -f "${SUPPORT_SCRIPTS_DIR}/tg_helpers.sh" ]; then
  source "${SUPPORT_SCRIPTS_DIR}/tg_helpers.sh"
  tg_send_msg "$(cat "${alert_file}")" "${outage_level}" >/dev/null || true
fi
rm -f -- "${alert_file}"
