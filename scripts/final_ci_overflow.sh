#!/usr/bin/env bash
# `final_ci_overflow.sh <pr> <head sha> [log prefix]`: may this coding-workflows
# final-CI dispatch ask for runner-scaler droplets? GitHub-hosted runners
# first, droplets as overflow: exit 0 (droplets) only while the runner
# scaler's GET /ci-overflow reports that coding-workflows' oldest non-matrix
# CI job has waited at least CI_OVERFLOW_MINUTES (default 15) for a
# GitHub-hosted runner; exit 1 (GitHub-hosted) otherwise. CI_OVERFLOW_MINUTES=0
# always allows droplets, with no read (it logs overflow=droplets
# reason=threshold_zero). A value that is not 0-9999 warns and uses 15. An
# unknown reading (the
# scaler unreachable, a malformed body, or a reading older than 15 min) keeps
# the run on GitHub-hosted runners, which need no scaler. Prints one
# "<prefix> pr=… head=… overflow=…" line (prefix default REVIEW_FINAL_CI).
# Callers have already limited this to same-repository heads of ci.yml.
set -u
fco_pr="${1:-}" fco_sha="${2:-}" fco_prefix="${3:-REVIEW_FINAL_CI}"
fco_min="${CI_OVERFLOW_MINUTES:-15}"
fco_url="${RUNNER_SCALER_CI_OVERFLOW_URL:-https://runner-scaler-wlmas.ondigitalocean.app/ci-overflow}"
# Decimal only: a leading zero must not be read as octal (08/09 would be an
# arithmetic error, 010 would mean 8), and the length bound keeps the
# multiplication below from overflowing.
if ! [[ "${fco_min}" =~ ^[0-9]{1,4}$ ]]; then
	echo "::warning::CI_OVERFLOW_MINUTES must be an integer from 0 to 9999; using 15."
	fco_min=15
fi
fco_min=$((10#${fco_min}))
if [ "${fco_min}" -eq 0 ]; then
	echo "${fco_prefix} pr=${fco_pr} head=${fco_sha} overflow=droplets reason=threshold_zero threshold_min=0"
	exit 0
fi
fco_body="$(curl -fsS --max-time 5 "${fco_url}" 2>/dev/null || true)"
fco_wait="$(printf '%s' "${fco_body}" | jq -r 'if type == "object" and (.hosted_oldest_queued_seconds | type) == "number" then (.hosted_oldest_queued_seconds | floor | tostring) else "" end' 2>/dev/null | tail -n1)"
fco_age="$(printf '%s' "${fco_body}" | jq -r 'if type == "object" and (.age_seconds | type) == "number" then (.age_seconds | floor | tostring) else "" end' 2>/dev/null | tail -n1)"
# At most 9 digits: a wider number would make the integer tests below error
# out instead of comparing, so it counts as an unknown reading.
if ! [[ "${fco_wait}" =~ ^[0-9]{1,9}$ ]] || ! [[ "${fco_age}" =~ ^[0-9]{1,9}$ ]] || [ "${fco_age}" -gt 900 ]; then
	echo "${fco_prefix} pr=${fco_pr} head=${fco_sha} overflow=hosted reason=signal_unknown"
	exit 1
fi
if [ "${fco_wait}" -ge $((fco_min * 60)) ]; then
	echo "${fco_prefix} pr=${fco_pr} head=${fco_sha} overflow=droplets hosted_wait_s=${fco_wait} threshold_min=${fco_min}"
	exit 0
fi
echo "${fco_prefix} pr=${fco_pr} head=${fco_sha} overflow=hosted hosted_wait_s=${fco_wait} threshold_min=${fco_min}"
exit 1
