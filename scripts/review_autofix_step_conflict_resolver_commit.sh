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
bash "${RESOLVER_SCRIPT}" 2> >(tee -a "${RUNTIME_DIR}/resolver_stage_stderr.txt" >&2)
