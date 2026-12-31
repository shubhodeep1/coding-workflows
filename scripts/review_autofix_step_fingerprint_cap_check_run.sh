#!/usr/bin/env bash
# Body of the "Report fingerprint-cap skip as neutral check" step in the gate
# job of .github/workflows/review_autofix.yml (issue #10754, AD-1 option A).
# When the gate skips a review for `fingerprint_cap`, every agent job is
# skipped and `review / codex-agent` still reads `success`, so the PR looks
# reviewed while nothing can change its head. This posts one separate
# `ai-review/fingerprint-cap` check run with conclusion `neutral` on the PR
# head so dashboards and the stall ladder see the PR as stopped. The
# codex-agent job and its conclusion are not touched.
#
# One REST call (POST repos/<repo>/check-runs), only on a fingerprint_cap
# skip. It needs the job token (GH_TOKEN=github.token) with `checks: write`,
# granted by the caller wrapper; the Checks API refuses personal access
# tokens. Fail open: a missing permission, a failed call or invalid input
# logs one line and exits 0, so the run and codex-agent are unchanged.
#
# The step sources this file only from the SHA-verified .codex-head-gate-src
# sparse checkout (HEAD_GATE_HELPER_VERIFIED=true).
#
# Env: REVIEW_FINGERPRINT_CAP_CHECK_RUN_ENABLED (default true; `false` skips
# the call), GH_TOKEN, REPOSITORY, PR_NUMBER, PR_HEAD_SHA,
# FINGERPRINT_CAP_REASON, FINGERPRINT_CAP_FP, FINGERPRINT_CAP_NON_RETRYABLE,
# RUN_URL.
# Log: REVIEW_FINGERPRINT_CAP_CHECK outcome=posted|disabled|skip|permission_missing|failed pr= head= [reason=]
set -euo pipefail
REVIEW_FINGERPRINT_CAP_CHECK_RUN_ENABLED="${REVIEW_FINGERPRINT_CAP_CHECK_RUN_ENABLED:-true}"
fpcap_pr="$(printf '%s' "${PR_NUMBER:-}" | tr -cd '0-9' | cut -c1-12)"
fpcap_head="${PR_HEAD_SHA:-}"
fpcap_head12="$(printf '%s' "${fpcap_head}" | tr -cd '0-9a-f' | cut -c1-12)"
fpcap_reason="$(printf '%s' "${FINGERPRINT_CAP_REASON:-}" | tr -cd 'a-z0-9_' | cut -c1-80)"
fpcap_fp="$(printf '%s' "${FINGERPRINT_CAP_FP:-}" | tr -cd '0-9a-f' | cut -c1-12)"
fpcap_non_retryable="false"
[ "${FINGERPRINT_CAP_NON_RETRYABLE:-}" = "true" ] && fpcap_non_retryable="true"
if [ "${REVIEW_FINGERPRINT_CAP_CHECK_RUN_ENABLED}" = "false" ]; then
  echo "REVIEW_FINGERPRINT_CAP_CHECK outcome=disabled pr=${fpcap_pr:-unknown} head=${fpcap_head12:-unknown}"
  exit 0
fi
if ! [[ "${fpcap_head}" =~ ^[0-9a-f]{40}$ ]] || ! [[ "${REPOSITORY:-}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]]; then
  echo "::warning::REVIEW_FINGERPRINT_CAP_CHECK outcome=skip reason=invalid_input pr=${fpcap_pr:-unknown} head=${fpcap_head12:-unknown}"
  exit 0
fi
fpcap_summary="The review gate skipped this review: the identical-failure cap is set on head ${fpcap_head12} (reason: ${fpcap_reason:-unknown}, non_retryable: ${fpcap_non_retryable}, fingerprint: ${fpcap_fp:-unknown}). No agent job ran, so the review / codex-agent success does not mean the head was reviewed. A push (new head) resets the cap."
fpcap_args=(api -X POST "repos/${REPOSITORY}/check-runs"
  -f "name=ai-review/fingerprint-cap"
  -f "head_sha=${fpcap_head}"
  -f "status=completed"
  -f "conclusion=neutral"
  -f "output[title]=Review skipped: identical-failure cap"
  -f "output[summary]=${fpcap_summary}")
if [[ "${RUN_URL:-}" =~ ^https://[A-Za-z0-9./_-]+$ ]]; then
  fpcap_args+=(-f "details_url=${RUN_URL}")
fi
fpcap_rc=0
fpcap_out="$(gh "${fpcap_args[@]}" 2>&1)" || fpcap_rc=$?
if [ "${fpcap_rc}" -eq 0 ]; then
  echo "REVIEW_FINGERPRINT_CAP_CHECK outcome=posted pr=${fpcap_pr:-unknown} head=${fpcap_head12} reason=${fpcap_reason:-unknown}"
elif printf '%s' "${fpcap_out}" | grep -qiE 'HTTP 403|Resource not accessible by integration'; then
  echo "::warning::REVIEW_FINGERPRINT_CAP_CHECK outcome=permission_missing pr=${fpcap_pr:-unknown} head=${fpcap_head12} (the caller wrapper needs 'checks: write')"
else
  echo "::warning::REVIEW_FINGERPRINT_CAP_CHECK outcome=failed pr=${fpcap_pr:-unknown} head=${fpcap_head12} rc=${fpcap_rc}"
fi
exit 0
