#!/usr/bin/env bash
# Body of the "Run Codex resolver, validate, stage, commit" step in
# .github/workflows/review_autofix.yml, moved out of the workflow to keep it
# at or under 380,000 bytes, well under the 430,000-byte contract-test
# ceiling and GitHub's 512,000-byte workflow file limit (#12447). The step
# sources this file in its own shell, so the step's id:, if: and env: stay in
# the workflow; edit those there.
set -euo pipefail
echo "RESOLVER_ACTUATION_REQUIRED=true" >> "$GITHUB_ENV"
if [ -f "${SUPPORT_SCRIPTS_DIR}/label_helpers.sh" ]; then
  source "${SUPPORT_SCRIPTS_DIR}/label_helpers.sh" 2>/dev/null || true
  ensure_label_exists "ai:resolver-escalated" "${GITHUB_REPOSITORY}" || true
fi
# Parse guard for the staged resolver helper. Runtime support
# files now stage out of tree even on the workflow source
# repo, so merge-replay markers in the PR worktree no longer
# poison SUPPORT_SCRIPTS_DIR. Keep the fallback below as
# defence in depth in case the staged resolver copy is ever
# truncated or otherwise unparsable.
# The .codex-workflow-src/ checkout (pinned to SCRIPT_REF) is
# untouched by merge replay, so it remains a clean fallback
# source when the staged script fails `bash -n`.
RESOLVER_SCRIPT="${SUPPORT_SCRIPTS_DIR}/review_conflict_resolve.sh"
# Capture bash -n stderr (instead of redirecting to /dev/null)
# and surface a sanitized copy in every fallback annotation so
# operators debugging a workflow run can tell an unresolved-
# merge-marker failure apart from a truncated file, a missing
# dependency reference, or any other parse-time issue without
# having to re-run the job locally.  Multi-line stderr is
# preserved by URL-encoding newlines as `%0A` (the workflow-
# command-encoding spec for annotation messages) instead of
# collapsing to a single line, so a multi-line `bash -n`
# diagnostic — e.g. several syntax errors on different lines
# of the same script — renders with its original line breaks
# in the annotation body.  `%` and `\r` are still escaped to
# match the "Detect merge conflicts" step's sanitisation.
#
# Probe a candidate resolver path and echo one of:
#   ok | missing | parse_fail:<sanitized annotation-safe stderr>
# The state string is embedded verbatim in the
# warning/error annotation below so the triple-failure path
# (in-tree corrupted AND both fallbacks unavailable or
# unparseable) reports each fallback's distinct state +
# captured stderr — addresses #2466 review feedback that
# the prior implementation suppressed fallback stderr and
# conflated missing-file with parse-failure under a single
# "unavailable/unparseable" label.
_probe_resolver() {
  local path="$1" err
  if [ ! -f "${path}" ]; then
    printf '%s\n' "missing"
    return
  fi
  # `bash -n` writes diagnostics to stderr only; merge them
  # into the command substitution with `2>&1` so the err= capture
  # actually receives them.  Keep the probe to `2>&1` only:
  # `bash -n` is stderr-only here, so extra stdout redirection is
  # unnecessary and would only make the capture semantics harder
  # to reason about.
  if err="$(bash -n "${path}" 2>&1)"; then
    printf '%s\n' "ok"
  else
    err="$(printf '%s' "${err}" | sed 's/%/%25/g; s/\r/%0D/g' | awk 'BEGIN{ORS=""} NR>1{print "%0A"} {print}')"
    printf 'parse_fail:%s\n' "${err:-<no stderr captured>}"
  fi
}
_primary_state="$(_probe_resolver "${RESOLVER_SCRIPT}")"
if [ "${_primary_state}" != "ok" ]; then
  _fb1="${GITHUB_WORKSPACE}/.codex-workflow-src/scripts/review_conflict_resolve.sh"
  _fb1_state="$(_probe_resolver "${_fb1}")"
  if [ "${_fb1_state}" = "ok" ]; then
    echo "::warning::Resolver entry-point check: ${RESOLVER_SCRIPT}=${_primary_state} (likely unresolved conflict markers from the merge replay); falling back to ${_fb1} (SCRIPT_REF=${SCRIPT_REF:-unknown})."
    RESOLVER_SCRIPT="${_fb1}"
  else
    echo "::error::Resolver entry-point check: ${RESOLVER_SCRIPT}=${_primary_state}; ${_fb1}=${_fb1_state}. No clean trusted resolver entry-point available."
    exit 2
  fi
fi
# stderr is also kept for "Assemble failure evidence", so a resolver
# failure is fingerprinted and named in the failure comment.
# Issue #12589: capture the resolver's exit code instead of letting set -e
# end the step, so a PR that closed while the resolver ran can exit cleanly
# (consumer review runs 52663077941 and 52670267039 went red with
# root_failure_class=pr_closed). The stderr tee is unchanged.
review_conflict_resolve_rc=0
bash "${RESOLVER_SCRIPT}" 2> >(tee -a "${RUNTIME_DIR}/resolver_stage_stderr.txt" >&2) || review_conflict_resolve_rc=$?
if [ "${review_conflict_resolve_rc}" -eq 0 ]; then
  exit 0
fi
# Failure path only: read the PR state once. Every earlier PR-state read in
# this job (the "Check PR state" step and the checkout step's
# review_head_checkout_read_pr_state) is a snapshot taken before the resolver
# ran, so only a fresh read shows a close that happened during the resolver
# (§14: one call, at most once per step, never on success). Only an exact
# CLOSED or MERGED skips; OPEN, empty or unknown output, a failed or
# rate-limited read and missing inputs all keep the resolver's exit code
# (fail closed) and print nothing new, so an open PR behaves as before.
review_conflict_resolve_pr_state=""
if [[ "${PR_NUMBER:-}" =~ ^[0-9]+$ ]] \
  && [[ "${GITHUB_REPOSITORY:-}" =~ ^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$ ]] \
  && [ -n "${GH_TOKEN:-}" ]; then
  if ! declare -F gh_retry >/dev/null 2>&1 && [ -f "${SUPPORT_SCRIPTS_DIR:-}/gh_helpers.sh" ]; then
    source "${SUPPORT_SCRIPTS_DIR}/gh_helpers.sh" 2>/dev/null || true
  fi
  if declare -F gh_retry >/dev/null 2>&1; then
    # A rate-limit wait over 60 s returns 75 at once (a read failure), so no
    # single rate-limit wait can eat the rest of the step after a long
    # resolver run. This caps only rate-limit waits: other transient errors
    # keep gh_retry's usual attempts and backoff, and the step's
    # timeout-minutes remains the outer bound. gh_retry's stderr diagnostics
    # stay in the step log (only stdout is captured as the state).
    review_conflict_resolve_pr_state="$(GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS="${GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS:-60}" gh_retry gh pr view "${PR_NUMBER}" --repo "${GITHUB_REPOSITORY}" --json state --jq .state || true)"
  fi
fi
case "${review_conflict_resolve_pr_state}" in
  CLOSED|MERGED)
    echo "::warning::PR #${PR_NUMBER} is ${review_conflict_resolve_pr_state} after the conflict resolver failed (rc=${review_conflict_resolve_rc}); setting PR_CLOSED to skip downstream work."
    echo "REVIEW_CONFLICT_RESOLVE outcome=skipped_closed pr=${PR_NUMBER} rc=${review_conflict_resolve_rc}"
    echo "PR_CLOSED=true" >> "$GITHUB_ENV"
    exit 0
    ;;
esac
exit "${review_conflict_resolve_rc}"
