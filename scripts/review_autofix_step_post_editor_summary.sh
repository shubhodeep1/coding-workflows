#!/usr/bin/env bash
# Body of the "Post editor summary comment" step in
# .github/workflows/review_autofix.yml, moved out of the workflow to keep it
# under GitHub's 512,000-byte workflow file limit (a larger file never
# starts runs). The step sources this file in its own shell, so the step's
# if:, env: and continue-on-error: stay in the workflow; edit those there.
# GitHub does not substitute workflow expressions in a sourced script, so the
# step passes github.server_url, github.repository and github.run_id in as
# AUTOFIX_STEP_SERVER_URL, AUTOFIX_STEP_REPOSITORY and AUTOFIX_STEP_RUN_ID;
# they default to the runner's GITHUB_* values when unset.
set -euo pipefail
AUTOFIX_STEP_SERVER_URL="${AUTOFIX_STEP_SERVER_URL:-${GITHUB_SERVER_URL:-https://github.com}}"
AUTOFIX_STEP_REPOSITORY="${AUTOFIX_STEP_REPOSITORY:-${GITHUB_REPOSITORY:-}}"
AUTOFIX_STEP_RUN_ID="${AUTOFIX_STEP_RUN_ID:-${GITHUB_RUN_ID:-}}"
source "${SUPPORT_SCRIPTS_DIR}/gh_helpers.sh" 2>/dev/null || true
type gh_retry >/dev/null 2>&1 || gh_retry() { "$@"; }

# Issue #12533: true while the must-fix hold stands or cannot be read (fail
# closed). Sources pr_checks_lib.sh only on this path. A support directory
# without pr_checks_lib.sh (a staging fault: it is a required bootstrap
# script) warns and does not hold here, because every merge path that acts
# on the clean marker needs that library too and defers without it (the
# freshness gate's library_unavailable).
clean_marker_must_fix_hold_active()
{
  local cm_state="unreadable"
  case "$(printf '%s' "${REVIEW_UNREACHABLE_FOLLOWUP_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')" in
    false|0|no|off) return 1 ;;
  esac
  if ! type _pr_unreachable_must_fix_hold >/dev/null 2>&1; then
    if [ ! -f "${SUPPORT_SCRIPTS_DIR:-}/pr_checks_lib.sh" ]; then
      echo "::warning::pr_checks_lib.sh is not staged; the must-fix hold is not checked for the clean marker (the merge paths defer without the library)."
      return 1
    fi
    # shellcheck source=/dev/null
    source "${SUPPORT_SCRIPTS_DIR}/pr_checks_lib.sh" >/dev/null 2>&1 || true
  fi
  if type _pr_unreachable_must_fix_hold >/dev/null 2>&1; then
    _pr_unreachable_must_fix_hold "${AUTOFIX_STEP_REPOSITORY:-${GITHUB_REPOSITORY:-}}" "${PR_NUMBER:-}" >/dev/null || true
    cm_state="${PR_UNREACHABLE_MUST_FIX_HOLD_RESULT:-unreadable}"
  fi
  [ "${cm_state}" != "clear" ]
}

# Issue #12765: loads pr_checks_lib.sh for the durable security hold
# (_pr_unreachable_security_hold, _pr_security_hold_release_post) when it is
# not loaded yet. Returns 1 when the library is not staged.
security_hold_lib_loaded()
{
  if ! type _pr_unreachable_security_hold >/dev/null 2>&1 && [ -f "${SUPPORT_SCRIPTS_DIR:-}/pr_checks_lib.sh" ]; then
    # shellcheck source=/dev/null
    source "${SUPPORT_SCRIPTS_DIR}/pr_checks_lib.sh" >/dev/null 2>&1 || true
  fi
  type _pr_unreachable_security_hold >/dev/null 2>&1
}

# Issue #12765: true while the durable security hold stands for $1 (the
# clean-marker head) or cannot be read (fail closed), so a restored ledger
# that lost the entry cannot let a clean marker land. A support directory
# without pr_checks_lib.sh warns and does not hold here, for the same reason
# as clean_marker_must_fix_hold_active: every merge path that acts on the
# clean marker needs that library and fails closed without it.
clean_marker_security_hold_active()
{
  case "$(printf '%s' "${REVIEW_UNREACHABLE_FOLLOWUP_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')" in
    false|0|no|off) return 1 ;;
  esac
  if ! security_hold_lib_loaded; then
    echo "::warning::pr_checks_lib.sh is not staged; the durable security hold is not checked for the clean marker (the merge paths hold without the library)."
    return 1
  fi
  _pr_unreachable_security_hold "${AUTOFIX_STEP_REPOSITORY:-${GITHUB_REPOSITORY:-}}" "${PR_NUMBER:-}" "${1:-}" >/dev/null || true
  [ "${PR_UNREACHABLE_SECURITY_HOLD_RESULT:-unreadable}" != "clear" ]
}

# Empty-editor-output short-circuit.
#
# If the editor produced no structured summary AND no file
# changes were committed, this run has nothing meaningful to
# report — the synthetic fallback summary (below) would be a
# false positive that masks a codex crash/timeout/empty-prompt.
# Post a distinct, retry-friendly comment, signal the
# failure handlers to NOT apply ai:review-blocked for this
# specific cause, and fail the step so the stall poller can
# retry the review later instead of poisoning the linked
# issue with an unrecoverable label.
if [ ! -s "${EDITOR_SUMMARY_FILE}" ] && [ ! -s "${COMMITTED_FILES_FILE:-/dev/null}" ]; then
  echo "::warning::Editor produced no summary and no committed changes — treating as retryable no-op."
  RUN_URL="${AUTOFIX_STEP_SERVER_URL}/${AUTOFIX_STEP_REPOSITORY}/actions/runs/${AUTOFIX_STEP_RUN_ID}"
  # A failed reviewer step skips the editor, so its empty output is
  # only the symptom (PR #4323: every reviewer slot and the
  # summariser exited 226 and the run was reported as
  # editor_empty_noop). Name the earliest failing phase and keep the
  # slot / summariser exit codes as evidence; the retry handling
  # below is unchanged.
  autofix_empty_failure_reason="editor_empty_noop"
  noop_explanation="The editor stage completed without a structured summary and without committing any file changes. This typically indicates a transient agent crash, timeout, or empty prompt rather than a reviewable defect in the PR."
  if [ "${REVIEWERS_STEP_OUTCOME:-}" = "failure" ]; then
    autofix_empty_failure_reason="reviewers_failed"
    noop_explanation="The reviewer stage failed, so the editor never ran and no file changes were committed. The reviewer and summariser exit codes are in the workflow run log."
    echo "AUTOFIX_REVIEWERS_FAILED=true" >> "$GITHUB_ENV"
    if [ -n "${AUTOFIX_FAILURE_HEAL_PY:-}" ] && [ -f "${AUTOFIX_FAILURE_HEAL_PY}" ] && [ -n "${RUNTIME_DIR:-}" ]; then
      reviewers_failure_log_args=()
      # reviewers_stage_stderr.txt (issue #9533) is the reviewer step's own
      # stderr, teed by the workflow, so a shell crash before any slot log
      # exists (e.g. `render_prompt.sh: line 306: ...`) is evidence too. It
      # goes in as --stage-stderr-file, the only source of a plain ERROR line
      # (slot logs hold raw model-CLI stderr and review prose).
      for reviewers_failure_log in "${PREVIOUS_REVIEWS_DIR:-/nonexistent}"/*.log "${RUNTIME_DIR}"/summariser_*.log; do
        [ -f "${reviewers_failure_log}" ] && reviewers_failure_log_args+=(--log-file "${reviewers_failure_log}")
      done
      [ -f "${RUNTIME_DIR}/reviewers_stage_stderr.txt" ] && reviewers_failure_log_args+=(--stage-stderr-file "${RUNTIME_DIR}/reviewers_stage_stderr.txt")
      PYTHONDONTWRITEBYTECODE=1 python3 "${AUTOFIX_FAILURE_HEAL_PY}" reviewer-failure-evidence "${reviewers_failure_log_args[@]}" \
        > "${RUNTIME_DIR}/reviewers_failure_evidence.txt" 2>/dev/null || : > "${RUNTIME_DIR}/reviewers_failure_evidence.txt"
      echo "AUTOFIX_REVIEWERS_FAILED reason=reviewers_failed $(grep -m1 '^dominant_rc=' "${RUNTIME_DIR}/reviewers_failure_evidence.txt" 2>/dev/null || echo dominant_rc=unknown)"
      reviewers_failed_headline="$(PYTHONDONTWRITEBYTECODE=1 python3 "${AUTOFIX_FAILURE_HEAL_PY}" failure-headline \
        --evidence-file "${RUNTIME_DIR}/reviewers_failure_evidence.txt" 2>/dev/null | sed -n 's/^first_error=//p' | head -n 1 || true)"
    fi
  elif [ "${SANDBOX_PREPARE_STEP_OUTCOME:-}" = "failure" ]; then
    # The review sandbox could not be prepared (PR #6645: Docker
    # Hub answered 500/504 on the base image), so the editor never
    # ran. Name that phase and keep its last error line as evidence.
    autofix_empty_failure_reason="sandbox_prepare_failed"
    echo "AUTOFIX_SANDBOX_PREPARE_FAILED=true" >> "$GITHUB_ENV"
    if [ -n "${RUNTIME_DIR:-}" ] && [ -d "${RUNTIME_DIR}" ]; then
      sandbox_prepare_last_error="$(grep -E '^(#[0-9]+ )?(::error::|ERROR:? )' "${RUNTIME_DIR}/sandbox_prepare_stderr.txt" 2>/dev/null | tail -n 1 | sed -E 's/^#[0-9]+ //; s/^::error:://; s/^ERROR:? //' | tr -d '\r' | cut -c1-300 || true)"
      {
        echo "sandbox_prepare_failed=true"
        grep -E '^REVIEW_SANDBOX_BUILD .*outcome=fail' "${RUNTIME_DIR}/sandbox_prepare_stderr.txt" 2>/dev/null | tail -n 1 || true
        if [ -n "${sandbox_prepare_last_error}" ]; then
          printf '::error::Review sandbox prepare failed: %s\n' "${sandbox_prepare_last_error}"
        else
          echo "::error::Review sandbox prepare failed"
        fi
      } > "${RUNTIME_DIR}/sandbox_prepare_failure_evidence.txt"
    fi
    sandbox_prepare_headline=""
    if [ -n "${AUTOFIX_FAILURE_HEAL_PY:-}" ] && [ -f "${AUTOFIX_FAILURE_HEAL_PY}" ]; then
      sandbox_prepare_headline="$(PYTHONDONTWRITEBYTECODE=1 python3 "${AUTOFIX_FAILURE_HEAL_PY}" failure-headline \
        --evidence-file "${RUNTIME_DIR:-}/sandbox_prepare_failure_evidence.txt" 2>/dev/null | sed -n 's/^first_error=//p' | head -n 1 || true)"
    fi
    noop_explanation="The review sandbox could not be prepared (step \"Install project dependencies\"), so the editor never ran and no file changes were committed. ${sandbox_prepare_headline:-The prepare error is in the workflow run log.}"
    echo "AUTOFIX_SANDBOX_PREPARE_FAILED reason=sandbox_prepare_failed error_present=$([ -n "${sandbox_prepare_headline}" ] && echo 1 || echo 0)"
  fi
  # Model-provider outage (issue #6633): a live probe confirms the
  # log evidence, so the reason is provider_unavailable (no cap
  # count, no label, one repo-wide tracker). Fail-open.
  if [ -n "${RUNTIME_DIR:-}" ] && [ -f "${SUPPORT_SCRIPTS_DIR:-}/provider_outage.py" ]; then
    provider_outage_log_args=()
    for provider_outage_log in "${PREVIOUS_REVIEWS_DIR:-/nonexistent}"/*.log "${RUNTIME_DIR}"/summariser_*.log "${RUNTIME_DIR}/reviewers_failure_evidence.txt" "${RUNTIME_DIR}/editor_stage_stderr.txt" "${RUNTIME_DIR}/collect_metadata_stderr.txt" "${RUNTIME_DIR}/resolver_stage_stderr.txt"; do
      [ -f "${provider_outage_log}" ] && provider_outage_log_args+=(--log-file "${provider_outage_log}")
    done
    if [ "${#provider_outage_log_args[@]}" -gt 0 ]; then
      provider_outage_class="$(PYTHONDONTWRITEBYTECODE=1 python3 "${SUPPORT_SCRIPTS_DIR}/provider_outage.py" classify --probe-cache "${RUNTIME_DIR}/provider_outage_probe.json" "${provider_outage_log_args[@]}" 2>/dev/null | head -n 1 || true)"
      if [[ "${provider_outage_class}" == reason=provider_unavailable* ]]; then
        provider_outage_status="$(printf '%s\n' "${provider_outage_class}" | sed -n 's/.* status=\([a-z0-9_]*\).*/\1/p' | head -n 1)"
        autofix_empty_failure_reason="provider_unavailable"
        noop_explanation="The model provider failed (status ${provider_outage_status:-unknown}, confirmed by a live probe). This is a repo-wide outage tracked on the ai:provider-outage issue, not a defect in this PR, and it does not count toward the identical-failure cap; review resumes automatically when the provider recovers."
        { echo "AUTOFIX_FAILURE_REASON=provider_unavailable"; echo "AUTOFIX_PROVIDER_STATUS=${provider_outage_status:-unknown}"; } >> "$GITHUB_ENV"
      fi
    fi
  fi
  # review-autofix-failure:v1 marker for the gate's identical-failure
  # fingerprint cap. Same evidence files and reason precedence as
  # "Assemble failure evidence", so every failure comment of one run
  # carries one fingerprint. Empty when the helper is unavailable.
  AUTOFIX_FAILURE_MARKER_SUFFIX=""
  autofix_failure_marker_line=""
  autofix_failure_fp=""
  if [ -n "${AUTOFIX_FAILURE_HEAL_PY:-}" ] && [ -f "${AUTOFIX_FAILURE_HEAL_PY}" ]; then
    # One helper run yields both marker= and fp= (issue #9533 compares fp=).
    autofix_failure_fingerprint_out="$(PYTHONDONTWRITEBYTECODE=1 python3 "${AUTOFIX_FAILURE_HEAL_PY}" autofix-failure-fingerprint \
      --failure-reason "${autofix_empty_failure_reason}" \
      --summary-line-file "${RUNTIME_DIR:-}/review_autofix_run_summary_line.txt" \
      --evidence-file "${RUNTIME_DIR:-}/reviewers_failure_evidence.txt" \
      --evidence-file "${RUNTIME_DIR:-}/sandbox_prepare_failure_evidence.txt" \
      --evidence-file "${RUNTIME_DIR:-}/editor_stage_stderr.txt" \
      --evidence-file "${RUNTIME_DIR:-}/collect_metadata_stderr.txt" \
      --evidence-file "${RUNTIME_DIR:-}/resolver_stage_stderr.txt" \
      --evidence-file "${RUNTIME_DIR:-}/review_autofix_run_summary_line.txt" \
      --head-sha "${AUTOFIX_FAILURE_HEAD_SHA:-}" \
      --support-sha "${REVIEW_SUPPORT_SHA:-}" \
      --run-id "${GITHUB_RUN_ID:-}" 2>/dev/null || true)"
    autofix_failure_marker_line="$(printf '%s\n' "${autofix_failure_fingerprint_out}" | sed -n 's/^marker=//p' | head -n 1 || true)"
    autofix_failure_fp="$(printf '%s\n' "${autofix_failure_fingerprint_out}" | sed -n 's/^fp=//p' | head -n 1 || true)"
    if [ -n "${autofix_failure_marker_line}" ]; then
      AUTOFIX_FAILURE_MARKER_SUFFIX=$'\n\n'"${autofix_failure_marker_line}"
    fi
  fi
  # Repeated reviewer failure (issue #9533). The gate already counted the
  # trusted same-head review-autofix-failure:v1 markers (GATE_FINGERPRINT_CAP_*).
  # When this run's reviewers_failed fingerprint matches them and this marker
  # reaches REVIEW_FAILURE_FINGERPRINT_MAX_IDENTICAL_REVIEWERS_FAILED (default
  # 2), the crash is deterministic: post no "will retry" comment and leave
  # AUTOFIX_EDITOR_EMPTY_NOOP unset, so the workflow-failure steps label
  # ai:review-blocked and post one comment naming the fingerprint and the
  # first error. Any missing or invalid value keeps the retry (fail open).
  reviewers_failed_repeat_max="${REVIEW_FAILURE_FINGERPRINT_MAX_IDENTICAL_REVIEWERS_FAILED:-2}"
  case "${reviewers_failed_repeat_max}" in
    ''|*[!0-9]*|0) reviewers_failed_repeat_max=2 ;;
  esac
  reviewers_failed_prior_count="${GATE_FINGERPRINT_CAP_COUNT:-0}"
  [[ "${reviewers_failed_prior_count}" =~ ^[0-9]{1,6}$ ]] || reviewers_failed_prior_count=0
  # No fallback to this run's head: an unset gate head fails the same-head
  # check and keeps the retry.
  reviewers_failed_gate_head="$(printf '%s' "${GATE_HEAD_SHA_FOR_FINGERPRINT:-}" | tr 'A-F' 'a-f')"
  reviewers_failed_this_head="$(printf '%s' "${AUTOFIX_FAILURE_HEAD_SHA:-}" | tr 'A-F' 'a-f')"
  if [ "${autofix_empty_failure_reason}" = "reviewers_failed" ] \
    && [ "${REVIEW_FAILURE_FINGERPRINT_CAP_ENABLED:-true}" != "false" ] \
    && [ "${GATE_FINGERPRINT_CAP_REASON:-}" = "reviewers_failed" ] \
    && [[ "${autofix_failure_fp}" =~ ^[0-9a-f]{64}$ ]] \
    && [ "${GATE_FINGERPRINT_CAP_FP:-}" = "${autofix_failure_fp}" ] \
    && [ "${reviewers_failed_prior_count}" -ge 1 ] \
    && [[ "${reviewers_failed_this_head}" =~ ^[0-9a-f]{40}$ ]] \
    && [ "${reviewers_failed_gate_head}" = "${reviewers_failed_this_head}" ] \
    && [ "$((reviewers_failed_prior_count + 1))" -ge "${reviewers_failed_repeat_max}" ]; then
    reviewers_failed_repeat_pr="${PR_NUMBER:-}"
    [[ "${reviewers_failed_repeat_pr}" =~ ^[0-9]+$ ]] || reviewers_failed_repeat_pr="unknown"
    echo "AUTOFIX_REVIEWERS_FAILED_REPEATED pr=${reviewers_failed_repeat_pr} head=${reviewers_failed_this_head} fp=${autofix_failure_fp} count=$((reviewers_failed_prior_count + 1)) max=${reviewers_failed_repeat_max}"
    {
      echo "AUTOFIX_REVIEWERS_FAILED_REPEATED=true"
      echo "AUTOFIX_REVIEWERS_FAILED_REPEATED_COUNT=$((reviewers_failed_prior_count + 1))"
      echo "AUTOFIX_REVIEWERS_FAILED_REPEATED_FP=${autofix_failure_fp}"
    } >> "$GITHUB_ENV"
    exit 1
  fi
  # Issue-less PRs (issue #9487): the standalone stall poller follows only
  # labelled issues, so for a PR whose LINKED_ISSUES_JSON (exported by the
  # "Collect PR metadata" step) is exactly an empty array the retry comes
  # from the poller's issue-less review retry pass. Unset, unparseable or
  # non-empty values keep the legacy sentence.
  issueless_retry_note="The stall poller will retry the review on a subsequent cycle."
  if [ -n "${LINKED_ISSUES_JSON:-}" ] \
    && printf '%s' "${LINKED_ISSUES_JSON}" | jq -e 'type == "array" and length == 0' >/dev/null 2>&1; then
    issueless_retry_note="This PR has no linked issue, so the orchestrator poller's issue-less review retry pass re-dispatches this review once, after a newer review-support (\`@stable\`) release is pinned."
  fi
  NOOP_BODY="$(cat <<EOF
**AI review/autofix produced no output — will retry**

${noop_explanation} No \`ai:review-blocked\` label is being applied for this run.

[View workflow run](${RUN_URL}) for details. ${issueless_retry_note}
EOF
)"
  if [ -n "${reviewers_failed_headline:-}" ]; then
    NOOP_BODY+=$'\n\n'"**First error:** \`${reviewers_failed_headline//\`/\'}\`"
  fi
  if [ "${autofix_empty_failure_reason}" = "provider_unavailable" ]; then
    NOOP_BODY="${NOOP_BODY/produced no output — will retry/paused — model provider unavailable}"
  fi
  # Issue #12765: this branch exits before the carry block further down, so
  # a security-hold record whose own POST failed rides on this comment
  # instead (same guard; the failure marker stays last).
  if [ -n "${RUNTIME_DIR:-}" ] && [ -e "${RUNTIME_DIR}/review_security_hold_record_failed" ] \
    && [ -f "${RUNTIME_DIR}/review_security_hold_record_pending.md" ] && [ ! -L "${RUNTIME_DIR}/review_security_hold_record_pending.md" ] \
    && [ -s "${RUNTIME_DIR}/review_security_hold_record_pending.md" ]; then
    NOOP_BODY+=$'\n\n'"$(head -c 20000 "${RUNTIME_DIR}/review_security_hold_record_pending.md")"
    echo "UNREACHABLE_SECURITY_HOLD op=record pr=${PR_NUMBER:-?} entries=$(grep -c '^<!-- ai:security-hold:v1 ' "${RUNTIME_DIR}/review_security_hold_record_pending.md" || true) outcome=carried"
  fi
  NOOP_BODY+="${AUTOFIX_FAILURE_MARKER_SUFFIX}"
  if ! gh_retry gh api "repos/${AUTOFIX_STEP_REPOSITORY}/issues/${PR_NUMBER}/comments" -f body="${NOOP_BODY}" >/dev/null 2>&1; then
    # Issue #12765: this comment was the only carrier of a security-hold
    # record whose own POST failed; make the lost record visible (the
    # pending file stays in place, this job's flag still holds the merge).
    if [ -n "${RUNTIME_DIR:-}" ] && [ -e "${RUNTIME_DIR}/review_security_hold_record_failed" ] \
      && [ -s "${RUNTIME_DIR}/review_security_hold_record_pending.md" ]; then
      echo "::error::UNREACHABLE_SECURITY_HOLD op=record pr=${PR_NUMBER:-?} outcome=carry_failed"
    fi
  fi
  echo "AUTOFIX_EDITOR_EMPTY_NOOP=true" >> "$GITHUB_ENV"
  exit 1
fi

# Records whether the editor wrote a real summary, before the synthetic
# fallback below fills the file in (#8321: the sandbox-excluded escalation
# reads only a real summary).
editor_summary_is_real=0
[ -s "${EDITOR_SUMMARY_FILE}" ] && editor_summary_is_real=1

if [ ! -s "${EDITOR_SUMMARY_FILE}" ]; then
  cat > "${EDITOR_SUMMARY_FILE}" <<'__EDITOR_SUMMARY__'
Changes made:
- none (no editor summary output was generated)

Already satisfied (suggested but already present):
- none (no editor summary output was generated)

Ignored suggestions (with short reason):
- no summary available from editor stage

Reviewer files processed:
- none (no editor summary output was generated)

Review file issue audit:
- none (no editor summary output was generated)

Regression fingerprint:
- unavailable (editor fallback)

Runtime failure path:
- unavailable (editor fallback)
__EDITOR_SUMMARY__
fi

{
  echo "AI autofix editor summary"
  echo
  cat "${EDITOR_SUMMARY_FILE}"
  echo
  echo "Files changed / commit status:"
  if [ -s "${COMMITTED_FILES_FILE}" ]; then
    cat "${COMMITTED_FILES_FILE}"
  else
    echo "- none"
  fi
  echo
} > "${PR_EDITOR_COMMENT_FILE}"

# Review convergence rule (issue #10056). Findings the ledger stage marked
# advisory-lone (one reviewer, no FLOOR_CRITICAL_KEYWORD tag, not a security
# lens, from round REVIEW_CONVERGENCE_FROM_ROUND on) did not block this round;
# list them here so they are never dropped silently. Rides on this step's
# existing comment (no extra API call). Every field is re-sanitised: no
# control characters, backticks, @, < or >, [ ] ( ) (no markdown links),
# no URL scheme or # (no autolinks or cross-references), and the summary is
# capped. A same-head resume restores the stubbed review_issues.txt without
# the advisory TSV, so the rows are then rebuilt from its
# `=== ADVISORY ISSUE` stubs. REVIEW_CONVERGENCE_ENABLED off (0|false|no|off,
# parsed as in review_issue_ledger.sh) renders nothing.
review_convergence_comment_file="${RUNTIME_DIR:-}/review_convergence_advisory.txt"
review_convergence_comment_stub_tsv=""
if [ -n "${RUNTIME_DIR:-}" ] && printf '%s' "${REVIEW_CONVERGENCE_ENABLED:-true}" | grep -qixE '0|false|no|off'; then
  review_convergence_comment_file=""
fi
review_convergence_comment_issues="${RUNTIME_DIR:-}/review_issues.txt"
if [ -n "${RUNTIME_DIR:-}" ] && [ -n "${review_convergence_comment_file}" ] \
  && ! { [ -f "${review_convergence_comment_file}" ] && [ ! -L "${review_convergence_comment_file}" ] && [ -s "${review_convergence_comment_file}" ]; } \
  && [ -f "${review_convergence_comment_issues}" ] && [ ! -L "${review_convergence_comment_issues}" ] \
  && grep -qs '^=== ADVISORY ISSUE ' "${review_convergence_comment_issues}" \
  && review_convergence_comment_stub_tsv="$(mktemp 2>/dev/null)"; then
  LC_ALL=C awk '
    function val(l,    v) {
      v = substr(l, index(l, ":") + 1)
      gsub(/\t/, " ", v)
      sub(/^[[:space:]]+/, "", v)
      sub(/[[:space:]]+$/, "", v)
      return v
    }
    /^=== ADVISORY ISSUE .* ===$/ {
      in_b = 1
      id = $0
      sub(/^=== ADVISORY ISSUE /, "", id)
      sub(/ ===$/, "", id)
      gsub(/\t/, " ", id)
      f = ""; ln = ""; lens = ""; sev = ""; rv = ""; rd = ""; sm = ""
      next
    }
    in_b && /^=== END ADVISORY ISSUE / {
      printf "%s\t%s:%s\t%s\t%s\t%s\t%s\t%s\n", id, (f == "" ? "unknown" : f), (ln == "" ? "unknown" : ln), (lens == "" ? "UNKNOWN_LENS" : lens), (sev == "" ? "unknown" : sev), (rv == "" ? "none" : rv), (rd == "" ? "unknown" : rd), (sm == "" ? "no summary" : sm)
      in_b = 0
      next
    }
    in_b && /^FILE:/ { f = val($0); next }
    in_b && /^LINES:/ { ln = val($0); next }
    in_b && /^LENS:/ { lens = val($0); next }
    in_b && /^SEVERITY:/ { sev = val($0); next }
    in_b && /^CONVERGENCE_REVIEWERS:/ { rv = val($0); next }
    in_b && /^CONVERGENCE_ROUND:/ { rd = val($0); next }
    in_b && /^SUMMARY:/ { sm = val($0); next }
  ' "${review_convergence_comment_issues}" > "${review_convergence_comment_stub_tsv}" 2>/dev/null \
    || : > "${review_convergence_comment_stub_tsv}"
  review_convergence_comment_file="${review_convergence_comment_stub_tsv}"
fi
if [ -n "${RUNTIME_DIR:-}" ] && [ -n "${review_convergence_comment_file}" ] && [ -f "${review_convergence_comment_file}" ] && [ ! -L "${review_convergence_comment_file}" ] \
  && [ -s "${review_convergence_comment_file}" ]; then
  review_convergence_comment_bullets="$(LC_ALL=C awk -F '\t' '
    function clean(s, maxlen) {
      gsub(/[[:cntrl:]]/, " ", s)
      gsub(/[`@<>]/, "", s)
      gsub(/[\[\]()]/, "", s)
      gsub(/[A-Za-z][A-Za-z0-9+.-]*:\/\//, "", s)
      gsub(/#/, "", s)
      gsub(/[[:space:]]+/, " ", s)
      sub(/^ /, "", s)
      sub(/ $/, "", s)
      if (maxlen > 0 && length(s) > maxlen) {
        s = substr(s, 1, maxlen)
        sub(/[\300-\377][\200-\277]*$/, "", s)
      }
      return s
    }
    NF >= 7 {
      total++
    }
    NF >= 7 && n < 50 {
      n++
      printf "- `%s` (%s, %s) — raised by %s in round %s: %s\n", clean($2, 300), clean($3, 80), clean($4, 20), clean($5, 200), clean($6, 6), clean($7, 200)
    }
    END {
      # The list is capped at 50 rows; say how many more there are so none
      # is dropped silently.
      if (total > n) {
        printf "- ... and %d more not shown here (see the review ledger)\n", total - n
      }
    }
  ' "${review_convergence_comment_file}" 2>/dev/null || true)"
  if [ -n "${review_convergence_comment_bullets}" ]; then
    {
      echo "### Not blocking (one reviewer)"
      echo
      echo "From this review round on, a finding raised by only one reviewer (no critical floor tag, not a security finding) does not start another fix round. It is recorded in the review ledger and passed to the review-blocked judge."
      echo
      printf '%s\n' "${review_convergence_comment_bullets}"
      echo
    } >> "${PR_EDITOR_COMMENT_FILE}"
  fi
fi
if [ -n "${review_convergence_comment_stub_tsv}" ]; then
  rm -f "${review_convergence_comment_stub_tsv}"
fi

type gh_retry >/dev/null 2>&1 || gh_retry() { "$@"; }

# Sandbox-excluded escalation (#8321). PR #8250 was re-reviewed 29 times on
# unchanged heads because the editor declined its only fix as
# "sandbox-excluded path" and the run still ended as a success, so nothing
# counted it. When the editor's real summary reports "Change status:
# not-edited", nothing was committed, and at least one "Ignored suggestions"
# bullet ends with the fixed reason "sandbox-excluded path" (the wording the
# editor prompt in review_apply_fixes.sh pins), the posted summary ends with a
# review-autofix-failure:v1 marker for the non-retryable reason
# review_editor_sandbox_path_excluded. The gate's identical-failure cap then
# stops the head on the next dispatch; a new push resets it. The marker rides
# on this step's existing comment (no extra API call). Only the integer count
# is logged, never summary text. Fail-open: no helper or no marker leaves the
# run as it was, and the step's exit status is unchanged.
# "Nothing committed" needs positive evidence: the commit step writes "- none"
# or a "- commit skipped (...)" marker line when it committed nothing, and one
# "- <path>" line per committed file otherwise. An unset or missing file is
# unknown, so no marker is written (fail closed toward not capping).
# Only a top-level bullet (at most one leading space, no tab) is a declined
# finding; an indented sub-bullet is the editor's explanation under one. PRs
# #9453 and #9390 were capped and labelled ai:needs-human because a sub-bullet
# explaining a sandbox-only test failure ended with "a sandbox-excluded path"
# while the editor declined no fix for that reason. review_apply_fixes.sh's
# claimed-changes filter likewise treats indented bullets as nested.
#
# Issue #12205: the commit step may mirror template edits to their live
# `.claude/` copies (${RUNTIME_DIR}/review_claude_twin_mirrored.txt,
# REVIEW_CLAUDE_TWIN_MIRRORED_COUNT), including edits the implementation
# commit brought in while the editor changed nothing. A commit holding only
# mirrored pairs (every committed path is a mirrored live path or its
# `workflow-templates/` template) counts as nothing committed by the editor,
# and its marker names the mirror commit (REVIEW_CLAUDE_TWIN_COMMITTED_HEAD).
# A declined "sandbox-excluded path" bullet whose `.claude/` paths (with or
# without the `workflow-templates/` prefix) were all mirrored in this round
# is covered and not counted; any other declined finding still writes the
# marker. Only covered bullets: no marker, logged as
# outcome=suppressed_mirrored. An unreadable list covers nothing (today's
# behaviour).
#
# Stale bullets (#12218, 2026-12-26). PR #12177 (run 52006960415) had zero
# findings and an empty consensus ledger, yet the editor listed two old
# accepted-residual ledger entries, already fixed on the branch, as
# "CONSOLIDATOR_OVERRIDDEN: iss_<hash> ... (sandbox-excluded path)"; the
# marker then parked a clean head with ai:needs-human. A bullet now counts
# only when it declines a finding open in this run, judged from the run's own
# data, never from the bullet's wording:
#   - open blocks in ${RUNTIME_DIR}/review_issues.txt: `=== ISSUE <id> ===`
#     (security-hold blocks included), `=== ISSUE PASSTHROUGH <n> ===`,
#     `=== ADVISORY ISSUE <id> ===` and `=== UNREACHABLE ISSUE <id> ===`
#     (its LEDGER_ISSUE_ID: is open); `=== RESIDUAL ISSUE <id> ===` is not
#     open (its LEDGER_ISSUE_ID: is stale);
#   - ${RUNTIME_DIR}/ledger_status.txt rows (issue_id<TAB>status<TAB>...):
#     NEW, PERSISTING, RESURGENT are open; FIXED and accepted-residual are
#     stale. An `unreachable` row may be carried over from an earlier round
#     with no block in this run (review_issue_ledger.sh writes a stub only for
#     a current-round block), so it counts only when this run has a
#     security-hold block (`UNREACHABLE: security-hold` in an open ISSUE
#     block); a current UNREACHABLE stub's LEDGER_ISSUE_ID is open as above.
# Every id a bullet names is checked (the leading `- ISSUE 001, ISSUE 003:`
# list and `CONSOLIDATOR_OVERRIDDEN: <id>`); the bullet counts when any id
# counts. A numeric id counts only when an open block has it. An `iss_` id
# counts only when it is open (an open ledger_status.txt row or an UNREACHABLE
# stub's LEDGER_ISSUE_ID), or when ledger_status.txt is missing or unreadable.
# A `CONSOLIDATOR_OVERRIDDEN:` word that is not an id shape is skipped. A
# bullet with no id (or `no-issue-id`), or whose token is not a
# known id shape (prose such as `- Issue needs ...`), counts only when this
# run has an open block. When review_issues.txt is missing,
# unreadable or a symlink, every bullet counts as before (#8321 protection
# against endless re-reviews). Bullets left out are logged as stale=<n>; when
# all are left out, the line says outcome=no_open_finding and no marker is
# written, so the clean marker below can still land.
sandbox_excluded_marker_suffix=""
sandbox_excluded_nothing_committed=0
sandbox_excluded_mirror_only_commit=0
sandbox_excluded_mirrored_list=""
sandbox_excluded_mirrored_count="${REVIEW_CLAUDE_TWIN_MIRRORED_COUNT:-0}"
case "${sandbox_excluded_mirrored_count}" in
  ''|*[!0-9]*) sandbox_excluded_mirrored_count=0 ;;
esac
if [ "${sandbox_excluded_mirrored_count}" -gt 0 ] && [ -n "${RUNTIME_DIR:-}" ] \
  && [ -f "${RUNTIME_DIR}/review_claude_twin_mirrored.txt" ] && [ ! -L "${RUNTIME_DIR}/review_claude_twin_mirrored.txt" ] \
  && [ -r "${RUNTIME_DIR}/review_claude_twin_mirrored.txt" ]; then
  sandbox_excluded_mirrored_list="${RUNTIME_DIR}/review_claude_twin_mirrored.txt"
fi
# Issue #12798: follow-class `.claude/` live copies (commands/ and docs/ `.md`
# files not in claude_template_divergence.json) that lag their template in this
# PR (${RUNTIME_DIR}/review_claude_follow_paths.txt, exported by the commit step
# as REVIEW_CLAUDE_FOLLOW_PATHS_FILE) follow after the merge, so a declined
# "sandbox-excluded path" bullet naming only mirrored or follow paths is
# covered too (outcome=suppressed_follow, follow_covered=<n>). Same checks as
# the mirrored list: a regular, readable file under RUNTIME_DIR, not a symlink;
# anything else covers nothing (today's behaviour).
sandbox_excluded_follow_list=""
if [ -n "${REVIEW_CLAUDE_FOLLOW_PATHS_FILE:-}" ] && [ -n "${RUNTIME_DIR:-}" ] \
  && [[ "${REVIEW_CLAUDE_FOLLOW_PATHS_FILE}" == "${RUNTIME_DIR}/"* ]] && [[ "${REVIEW_CLAUDE_FOLLOW_PATHS_FILE}" != *..* ]] \
  && [ -f "${REVIEW_CLAUDE_FOLLOW_PATHS_FILE}" ] && [ ! -L "${REVIEW_CLAUDE_FOLLOW_PATHS_FILE}" ] && [ -r "${REVIEW_CLAUDE_FOLLOW_PATHS_FILE}" ]; then
  sandbox_excluded_follow_list="${REVIEW_CLAUDE_FOLLOW_PATHS_FILE}"
fi
if [ -n "${COMMITTED_FILES_FILE:-}" ] && [ -f "${COMMITTED_FILES_FILE}" ] && [ -r "${COMMITTED_FILES_FILE}" ] \
  && ! grep -q -v -E '^[[:space:]]*$|^- none$|^- none \(edits withheld for safety: .*\)$|^- commit skipped \(.*\)$' "${COMMITTED_FILES_FILE}"; then
  sandbox_excluded_nothing_committed=1
fi
if [ "${DID_COMMIT:-}" = "true" ] && [ -n "${sandbox_excluded_mirrored_list}" ] \
  && [ -n "${COMMITTED_FILES_FILE:-}" ] && [ -f "${COMMITTED_FILES_FILE}" ] && [ ! -L "${COMMITTED_FILES_FILE}" ] && [ -r "${COMMITTED_FILES_FILE}" ]; then
  sandbox_excluded_mirror_only_commit="$(awk -v mirrored="${sandbox_excluded_mirrored_list}" '
    BEGIN {
      while ((getline line < mirrored) > 0) {
        if (line ~ /^\.claude\/[A-Za-z0-9._\/-]+$/) set[line] = 1
      }
      close(mirrored)
      ok = 1
      paths = 0
    }
    /^[ \t]*$/ { next }
    {
      if (substr($0, 1, 2) != "- ") { ok = 0; next }
      p = substr($0, 3)
      if (p in set) { paths++; next }
      if (substr(p, 1, 19) == "workflow-templates/" && (substr(p, 20) in set)) { paths++; next }
      ok = 0
    }
    END { print ((ok && paths > 0) ? 1 : 0) }
  ' "${COMMITTED_FILES_FILE}" 2>/dev/null || echo 0)"
  [ "${sandbox_excluded_mirror_only_commit}" = "1" ] || sandbox_excluded_mirror_only_commit=0
fi
# The commit step's own flag wins over the file text: a committed path that
# prints like a placeholder line never counts as nothing committed.
if [ "${DID_COMMIT:-}" = "true" ]; then
  sandbox_excluded_nothing_committed=0
fi
# Issue #12205: a commit of mirrored pairs only is not an editor change.
if [ "${sandbox_excluded_mirror_only_commit}" = "1" ]; then
  sandbox_excluded_nothing_committed=1
fi
if [ "${editor_summary_is_real}" = "1" ] && [ "${sandbox_excluded_nothing_committed}" = "1" ]; then
  sandbox_excluded_issues_file="${RUNTIME_DIR:-}/review_issues.txt"
  sandbox_excluded_ledger_file="${RUNTIME_DIR:-}/ledger_status.txt"
  sandbox_excluded_issues_ok=0
  sandbox_excluded_ledger_ok=0
  if [ -n "${RUNTIME_DIR:-}" ] && [ -f "${sandbox_excluded_issues_file}" ] && [ ! -L "${sandbox_excluded_issues_file}" ] && [ -r "${sandbox_excluded_issues_file}" ]; then
    sandbox_excluded_issues_ok=1
  fi
  if [ -n "${RUNTIME_DIR:-}" ] && [ -f "${sandbox_excluded_ledger_file}" ] && [ ! -L "${sandbox_excluded_ledger_file}" ] && [ -r "${sandbox_excluded_ledger_file}" ]; then
    sandbox_excluded_ledger_ok=1
  fi
  # Paths go through the environment (awk -v would expand backslashes).
  # LC_ALL=C keeps substr() byte-based for the em dash check.
  sandbox_excluded_counts="$(tr -d '\r' < "${EDITOR_SUMMARY_FILE}" | sandbox_excluded_issues_file="${sandbox_excluded_issues_file}" sandbox_excluded_ledger_file="${sandbox_excluded_ledger_file}" sandbox_excluded_mirrored_list="${sandbox_excluded_mirrored_list}" sandbox_excluded_follow_list="${sandbox_excluded_follow_list}" LC_ALL=C awk \
    -v issues_ok="${sandbox_excluded_issues_ok}" -v ledger_ok="${sandbox_excluded_ledger_ok}" '
    function trim_ws(v) {
      sub(/^[ \t]+/, "", v)
      sub(/[ \t]+$/, "", v)
      return v
    }
    function norm_id(v) {
      v = tolower(trim_ws(v))
      if (v ~ /^[0-9]+$/) {
        sub(/^0+/, "", v)
        if (v == "") v = "0"
      }
      return v
    }
    function header_id(v, prefix) {
      sub(prefix, "", v)
      sub(/ ===$/, "", v)
      return norm_id(v)
    }
    # Returns the token matched by re after prefix_re, or "" when re does not
    # match or the token is not followed by ":", blank, an em dash, a markdown
    # wrapper, "." "," ")" or the end of the bullet.
    function id_after(v, re, prefix_re,    tok, rest) {
      if (!match(v, re)) return ""
      tok = substr(v, RSTART, RLENGTH)
      rest = substr(v, RSTART + RLENGTH)
      sub(prefix_re, "", tok)
      if (rest != "" && rest !~ /^[: \t*`.,)]/ && substr(rest, 1, 3) != "\342\200\224") return ""
      return tok
    }
    # v is the lowercased bullet. Returns 1 when any id the bullet names
    # counts (the editor prompt allows "- ISSUE 001, ISSUE 003: ..."), 0 when
    # every named id is stale; a bullet with no id uses the no-id rule.
    function bullet_counts(v,    id, n, rest, tok, after) {
      n = 0
      id = id_after(v, "consolidator_overridden:[ \t]*[*`]*[0-9a-z_-]+", "^consolidator_overridden:[ \t]*[*`]*")
      # The token is matched anywhere in the bullet, so only a known id shape
      # (numeric, iss_, or an open id) is judged; a prose word such as
      # "guidance" is skipped and leaves the leading id list to decide.
      if (id != "" && id != "no-issue-id") {
        id = norm_id(id)
        if (id ~ /^[0-9]+$/ || id ~ /^iss_/ || (id in open_ids)) {
          n++
          if (counts(id)) return 1
        }
      }
      # Leading id list: "- ISSUE 001, ISSUE PASSTHROUGH 002 and ISSUE 3: ...".
      rest = v
      sub(/^ ?-[ \t]+/, "", rest)
      while (match(rest, /^[*`]*issue[ \t]+(passthrough[ \t]+)?[*`]*[0-9a-z_-]+/)) {
        tok = substr(rest, RSTART, RLENGTH)
        after = substr(rest, RSTART + RLENGTH)
        if (after != "" && after !~ /^[: \t*`.,)\/&]/ && substr(after, 1, 3) != "\342\200\224") break
        sub(/^[*`]*issue[ \t]+(passthrough[ \t]+)?[*`]*/, "", tok)
        if (tok != "passthrough" && tok != "no-issue-id") {
          n++
          if (counts(norm_id(tok))) return 1
        }
        if (!match(after, /^[*`]*[ \t]*(,|&|\/|and[ \t])[ \t]*(and[ \t]+)?/)) break
        rest = substr(after, RLENGTH + 1)
      }
      if (n == 0) return counts("-")
      return 0
    }
    # 1 when the id declines a finding open in this run (or the run data
    # cannot tell), 0 when it is stale. "-" means no id. Only a numeric block
    # id is judged stale by being absent; a token that is not a known id
    # shape (prose such as "- Issue needs ...") falls back to the no-id rule.
    function counts(id) {
      if (issues_ok != 1) return 1
      if (id == "-") return (open_blocks > 0)
      if (id in open_ids) return 1
      # Carried-over unreachable ledger row with no stub in this run. Only a
      # current security-hold block can stand for it; an unrelated advisory,
      # passthrough or plain block does not make it a finding of this run.
      if (id in ledger_unreachable_ids) return (hold_blocks > 0)
      # A readable ledger_status.txt has a row for every current and
      # carried-over entry (review_issue_ledger.sh), so an iss_ id that is not
      # open there is not a finding of this run.
      if (id ~ /^iss_/) {
        if (ledger_ok != 1) return 1
        return 0
      }
      if (id ~ /^[0-9]+$/) return 0
      return (open_blocks > 0)
    }
    BEGIN {
      section = ""; status = ""; count = 0; covered = 0; stale = 0; trail = "[] \t.\"\047`)*]+$"
      mirrored = ENVIRON["sandbox_excluded_mirrored_list"]
      if (mirrored != "") {
        while ((getline line < mirrored) > 0) {
          if (line ~ /^\.claude\/[A-Za-z0-9._\/-]+$/) set[line] = 1
        }
        close(mirrored)
      }
      follow_covered = 0
      followed = ENVIRON["sandbox_excluded_follow_list"]
      if (followed != "") {
        while ((getline line < followed) > 0) {
          if (line ~ /^\.claude\/[A-Za-z0-9._\/-]+$/) fset[line] = 1
        }
        close(followed)
      }
      open_blocks = 0
      hold_blocks = 0
      if (issues_ok == 1) {
        issues_path = ENVIRON["sandbox_excluded_issues_file"]
        blk = ""
        while ((getline line < issues_path) > 0) {
          sub(/\r$/, "", line)
          hid = ""
          if (line ~ /^=== END /) {
            blk = ""
          } else if (line ~ /^=== ISSUE PASSTHROUGH .* ===$/) {
            hid = header_id(line, "^=== ISSUE PASSTHROUGH "); blk = "open"
          } else if (line ~ /^=== ADVISORY ISSUE .* ===$/) {
            hid = header_id(line, "^=== ADVISORY ISSUE "); blk = "open"
          } else if (line ~ /^=== UNREACHABLE ISSUE .* ===$/) {
            hid = header_id(line, "^=== UNREACHABLE ISSUE "); blk = "unreachable"
          } else if (line ~ /^=== RESIDUAL ISSUE .* ===$/) {
            blk = "residual"
          } else if (line ~ /^=== ISSUE .* ===$/) {
            hid = header_id(line, "^=== ISSUE "); blk = "open"
          } else if (blk == "open" && line ~ /^UNREACHABLE:[ \t]*security-hold[ \t]*$/) {
            hold_blocks++
          } else if (line ~ /^LEDGER_ISSUE_ID:/) {
            lid = line
            sub(/^LEDGER_ISSUE_ID:/, "", lid)
            lid = norm_id(lid)
            if (lid != "" && blk == "unreachable") open_ids[lid] = 1
            else if (lid != "" && blk == "residual") stale_ids[lid] = 1
          }
          if (hid != "") {
            open_ids[hid] = 1
            open_blocks++
          }
        }
        close(issues_path)
      }
      if (issues_ok == 1 && ledger_ok == 1) {
        ledger_path = ENVIRON["sandbox_excluded_ledger_file"]
        while ((getline line < ledger_path) > 0) {
          sub(/\r$/, "", line)
          if (split(line, cols, "\t") < 2) continue
          lid = norm_id(cols[1])
          st = tolower(trim_ws(cols[2]))
          if (lid == "") continue
          if (st == "new" || st == "persisting" || st == "resurgent") open_ids[lid] = 1
          else if (st == "unreachable") ledger_unreachable_ids[lid] = 1
          else if (st == "fixed" || st == "accepted-residual") stale_ids[lid] = 1
        }
        close(ledger_path)
      }
    }
    /^(Changes made|Change status|Already satisfied \(suggested but already present\)|Ignored suggestions \(with short reason\)|Reviewer files processed|Review file issue audit|PR comment audit|Regression fingerprint|Runtime failure path):[ \t]*$/ {
      section = $0
      sub(/:[ \t]*$/, "", section)
      next
    }
    section == "Change status" && status == "" && /^[ \t]*-[ \t]+/ {
      value = $0
      sub(/^[ \t]*-[ \t]+/, "", value)
      sub(/[ \t]+$/, "", value)
      status = tolower(value)
      next
    }
    section == "Ignored suggestions (with short reason)" && /^ ?-[ \t]+/ {
      value = tolower($0)
      sub(trail, "", value)
      if (value ~ /sandbox-excluded path$/) {
        # Issue #12205: covered when every `.claude/` path it names was mirrored.
        rest = $0
        names = 0
        all = 1
        via_follow = 0
        while (match(rest, /(workflow-templates\/)?\.claude\/[A-Za-z0-9._\/-]+/)) {
          p = substr(rest, RSTART, RLENGTH)
          rest = substr(rest, RSTART + RLENGTH)
          sub(/^workflow-templates\//, "", p)
          sub(/[.]+$/, "", p)
          names++
          if (p in set) continue
          if (p in fset) { via_follow = 1; continue }
          all = 0
        }
        if (names > 0 && all) { covered++; if (via_follow) follow_covered++ }
        else if (bullet_counts(value)) count++
        else stale++
      }
    }
    END { print (status == "not-edited" ? count " " covered " " stale " " follow_covered : "0 0 0 0") }
  ' 2>/dev/null || echo "0 0 0")"
  sandbox_excluded_findings=""
  sandbox_excluded_covered=""
  sandbox_excluded_stale=""
  sandbox_excluded_follow_covered=""
  read -r sandbox_excluded_findings sandbox_excluded_covered sandbox_excluded_stale sandbox_excluded_follow_covered _ <<< "${sandbox_excluded_counts}" || true
  case "${sandbox_excluded_follow_covered}" in
    ''|*[!0-9]*) sandbox_excluded_follow_covered=0 ;;
  esac
  case "${sandbox_excluded_findings}" in
    ''|*[!0-9]*) sandbox_excluded_findings=0 ;;
  esac
  case "${sandbox_excluded_covered}" in
    ''|*[!0-9]*) sandbox_excluded_covered=0 ;;
  esac
  # The marker names the head the next dispatch reviews: the mirror commit
  # when only mirrored pairs were committed (#12205), else the reviewed head.
  sandbox_excluded_marker_head="${AUTOFIX_FAILURE_HEAD_SHA:-}"
  if [ "${sandbox_excluded_mirror_only_commit}" = "1" ]; then
    sandbox_excluded_committed_head="$(printf '%s' "${REVIEW_CLAUDE_TWIN_COMMITTED_HEAD:-}" | tr 'A-F' 'a-f')"
    if [[ "${sandbox_excluded_committed_head}" =~ ^[0-9a-f]{40}$ ]]; then
      sandbox_excluded_marker_head="${sandbox_excluded_committed_head}"
    fi
  fi
  case "${sandbox_excluded_stale}" in
    ''|*[!0-9]*) sandbox_excluded_stale=0 ;;
  esac
  sandbox_excluded_head="$(printf '%s' "${sandbox_excluded_marker_head}" | tr 'A-F' 'a-f')"
  [[ "${sandbox_excluded_head}" =~ ^[0-9a-f]{40}$ ]] || sandbox_excluded_head="unknown"
  sandbox_excluded_pr="${PR_NUMBER:-}"
  [[ "${sandbox_excluded_pr}" =~ ^[0-9]+$ ]] || sandbox_excluded_pr="unknown"
  if [ "${sandbox_excluded_findings}" -eq 0 ] && [ "${sandbox_excluded_follow_covered}" -gt 0 ]; then
    echo "AUTOFIX_SANDBOX_EXCLUDED_ESCALATION pr=${sandbox_excluded_pr} head=${sandbox_excluded_head} findings=0 mirrored_covered=$((sandbox_excluded_covered - sandbox_excluded_follow_covered)) follow_covered=${sandbox_excluded_follow_covered} outcome=suppressed_follow"
  elif [ "${sandbox_excluded_findings}" -eq 0 ] && [ "${sandbox_excluded_covered}" -gt 0 ]; then
    echo "AUTOFIX_SANDBOX_EXCLUDED_ESCALATION pr=${sandbox_excluded_pr} head=${sandbox_excluded_head} findings=0 mirrored_covered=${sandbox_excluded_covered} outcome=suppressed_mirrored"
  elif [ "${sandbox_excluded_findings}" -eq 0 ] && [ "${sandbox_excluded_stale}" -gt 0 ]; then
    echo "AUTOFIX_SANDBOX_EXCLUDED_ESCALATION pr=${sandbox_excluded_pr} head=${sandbox_excluded_head} findings=0 outcome=no_open_finding stale=${sandbox_excluded_stale}"
  fi
  if [ "${sandbox_excluded_findings}" -gt 0 ]; then
    sandbox_excluded_outcome="marker_unavailable"
    sandbox_excluded_reason=" reason=helper_missing"
    if [ -n "${AUTOFIX_FAILURE_HEAL_PY:-}" ] && [ -f "${AUTOFIX_FAILURE_HEAL_PY}" ]; then
      sandbox_excluded_reason=" reason=no_marker"
      sandbox_excluded_marker_line="$(PYTHONDONTWRITEBYTECODE=1 python3 "${AUTOFIX_FAILURE_HEAL_PY}" autofix-failure-fingerprint \
        --failure-reason review_editor_sandbox_path_excluded \
        --head-sha "${sandbox_excluded_marker_head}" \
        --support-sha "${REVIEW_SUPPORT_SHA:-}" \
        --run-id "${GITHUB_RUN_ID:-}" 2>/dev/null | sed -n 's/^marker=//p' | head -n 1 || true)"
      if [ -n "${sandbox_excluded_marker_line}" ]; then
        sandbox_excluded_marker_suffix=$'\n\n'"${sandbox_excluded_marker_line}"
        sandbox_excluded_outcome="marker"
        sandbox_excluded_reason=""
      fi
    fi
    echo "AUTOFIX_SANDBOX_EXCLUDED_ESCALATION pr=${sandbox_excluded_pr} head=${sandbox_excluded_head} findings=${sandbox_excluded_findings} outcome=${sandbox_excluded_outcome}${sandbox_excluded_reason} stale=${sandbox_excluded_stale}"

    # .gitleaksignore fingerprint suggestion (#9659). The editor never writes
    # .gitleaksignore (a sandbox-excluded root dotfile), so when a
    # sandbox-excluded finding names it, the gitleaks "Fingerprint:" lines of
    # the failed checks' log_tail blocks in PR_CHECK_RUNS_CONTEXT_FILE are
    # offered as a ready-to-paste block in this step's existing comment (no
    # extra API call), ahead of the trailing markers. log_tail is untrusted:
    # a line is used only when it fully matches the gitleaks fingerprint
    # shape, carries no backtick, angle bracket or control character, and
    # names a commit that exists and is an ancestor of the validated PR head.
    # At most 10 lines. Only the count is logged, never the lines. Fail-open:
    # any error logs outcome=none count=0 and leaves the step's status alone.
    # Log key: REVIEW_EDITOR_GITLEAKS_SUGGESTION pr=<n|unknown> outcome=suggested|none count=<k> missing=<m>
    gitleaks_suggest_named="$(tr -d '\r' < "${EDITOR_SUMMARY_FILE}" | awk '
      BEGIN { section = ""; found = 0; trail = "[] \t.\"\047`)*]+$" }
      /^(Changes made|Change status|Already satisfied \(suggested but already present\)|Ignored suggestions \(with short reason\)|Reviewer files processed|Review file issue audit|PR comment audit|Regression fingerprint|Runtime failure path):[ \t]*$/ {
        section = $0
        sub(/:[ \t]*$/, "", section)
        next
      }
      section == "Ignored suggestions (with short reason)" && /^[ \t]*-[ \t]+/ {
        value = tolower($0)
        sub(trail, "", value)
        if (value ~ /sandbox-excluded path$/ && index(value, ".gitleaksignore") > 0) found = 1
      }
      END { print found }
    ' 2>/dev/null || echo 0)"
    if [ "${gitleaks_suggest_named}" = "1" ]; then
      _review_editor_gitleaks_suggestion()
      {
        local gitleaks_suggest_head gitleaks_suggest_repo gitleaks_suggest_candidate gitleaks_suggest_sha
        # Candidates whose commit is absent from the shallow checkout
        # (fetch-depth 100) are dropped, never fetched; missing=<k> tells that
        # apart from "no gitleaks output" in the log line.
        local gitleaks_suggest_missing=0
        local -a gitleaks_suggest_lines=()
        gitleaks_suggest_head="$(printf '%s' "${AUTOFIX_FAILURE_HEAD_SHA:-}" | tr 'A-F' 'a-f')"
        gitleaks_suggest_repo="${GITHUB_WORKSPACE:-$PWD}"
        if [[ "${gitleaks_suggest_head}" =~ ^[0-9a-f]{40}$ ]] && [ -n "${PR_CHECK_RUNS_CONTEXT_FILE:-}" ] \
          && [ -f "${PR_CHECK_RUNS_CONTEXT_FILE}" ] && [ ! -L "${PR_CHECK_RUNS_CONTEXT_FILE}" ]; then
          while IFS= read -r gitleaks_suggest_candidate; do
            [[ "${gitleaks_suggest_candidate}" =~ ^[0-9a-f]{40}: ]] || continue
            gitleaks_suggest_sha="${gitleaks_suggest_candidate%%:*}"
            # The 10-line cap bounds only the suggestion: later candidates are
            # still counted toward missing= (the extractor emits at most 200).
            if ! git -C "${gitleaks_suggest_repo}" cat-file -e "${gitleaks_suggest_sha}^{commit}" >/dev/null 2>&1; then
              gitleaks_suggest_missing=$((gitleaks_suggest_missing + 1))
            elif [ "${#gitleaks_suggest_lines[@]}" -lt 10 ] && git -C "${gitleaks_suggest_repo}" merge-base --is-ancestor "${gitleaks_suggest_sha}" "${gitleaks_suggest_head}" >/dev/null 2>&1; then
              gitleaks_suggest_lines+=("${gitleaks_suggest_candidate}")
            fi
          done < <(PYTHONDONTWRITEBYTECODE=1 python3 -I -B -c '
import re, sys
FP = r"[0-9a-f]{40}:[^:\n]+:[A-Za-z0-9_.-]+:[0-9]+"
START = re.compile(r"^failed\[[0-9]+\]\.log_tail \([0-9]+ chars\):$")
HEADER = re.compile(r"^(failed|incomplete)\[[0-9]+\]\.")
ANSI = re.compile(r"\x1b\[[0-9;]*m")
STAMP = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+Z[ \t]+")
LINE = re.compile(r"Fingerprint:[ \t]+(" + FP + r")[ \t]*")
with open(sys.argv[1], "rb") as fh:
	text = fh.read(4 * 1024 * 1024).decode("utf-8", errors="replace")
seen = []
in_tail = False
for raw in text.split("\n"):
	line = raw.replace("\r", "")
	if START.match(line):
		in_tail = True
		continue
	if HEADER.match(line):
		in_tail = False
		continue
	if not in_tail:
		continue
	line = STAMP.sub("", ANSI.sub("", line), count=1)
	match = LINE.fullmatch(line)
	if not match:
		continue
	fp = match.group(1)
	if len(fp) > 400 or any(ch in fp for ch in "`<>") or not fp.isprintable():
		continue
	if fp not in seen:
		seen.append(fp)
	if len(seen) >= 200:
		break
for fp in seen:
	print(fp)
' "${PR_CHECK_RUNS_CONTEXT_FILE}" 2>/dev/null || true)
        fi
        if [ "${#gitleaks_suggest_lines[@]}" -gt 0 ] && {
          printf '\n%s\n\n' "### Suggested \`.gitleaksignore\` lines (not applied)"
          printf '%s\n\n' "The editor declined a finding on \`.gitleaksignore\`, a sandbox-excluded path the autofix editor never writes. The failed checks' gitleaks output names the fingerprints below, each for a commit in this pull request's history. Adding them suppresses a gitleaks secret finding, so a human or the main-branch pipeline must decide whether each one is a false positive before pasting it into \`.gitleaksignore\`."
          printf '%s\n' '```text'
          printf '%s\n' "${gitleaks_suggest_lines[@]}"
          printf '%s\n' '```'
        } >> "${PR_EDITOR_COMMENT_FILE}"; then
          echo "REVIEW_EDITOR_GITLEAKS_SUGGESTION pr=${sandbox_excluded_pr} outcome=suggested count=${#gitleaks_suggest_lines[@]} missing=${gitleaks_suggest_missing}"
        else
          echo "REVIEW_EDITOR_GITLEAKS_SUGGESTION pr=${sandbox_excluded_pr} outcome=none count=0 missing=${gitleaks_suggest_missing}"
        fi
        return 0
      }
      _review_editor_gitleaks_suggestion || echo "REVIEW_EDITOR_GITLEAKS_SUGGESTION pr=${sandbox_excluded_pr} outcome=none count=0 missing=0"
    fi
  fi
fi

# Claude twin parity withhold (issue #10386). review_commit_changes.sh
# restored template edits whose live .claude/ twin the review sandbox cannot
# follow (REVIEW_CLAUDE_TWIN_WITHHELD_COUNT, one path per line in
# ${RUNTIME_DIR}/review_claude_twin_withheld.txt). List them in the comment and
# append the existing review_editor_sandbox_path_excluded marker so the next
# dispatch's identical-failure cap orders the fix-up in this round. The marker
# names the head this run's commit lands when it committed other edits, else
# the reviewed head. At most one sandbox marker per comment.
claude_twin_section=""
claude_twin_marker_suffix=""
claude_twin_count="${REVIEW_CLAUDE_TWIN_WITHHELD_COUNT:-0}"
case "${claude_twin_count}" in
  ''|*[!0-9]*) claude_twin_count=0 ;;
esac
claude_twin_file="${RUNTIME_DIR:-}/review_claude_twin_withheld.txt"
# The marker follows the authoritative count; listing a path is display only,
# so a path the filters below drop (or a missing list file) never drops it.
if [ "${claude_twin_count}" -gt 0 ]; then
  claude_twin_lines=""
  claude_twin_listed=0
  [ -n "${RUNTIME_DIR:-}" ] && [ -f "${claude_twin_file}" ] && [ ! -L "${claude_twin_file}" ] || claude_twin_file="/dev/null"
  while IFS= read -r claude_twin_path; do
    [ "${claude_twin_listed}" -lt 20 ] || break
    case "${claude_twin_path}" in
      workflow-templates/.claude/?*) ;;
      *) continue ;;
    esac
    case "${claude_twin_path}" in
      ..|../*|*/../*|*/..|*'`'*|*'\'*) continue ;;
    esac
    if printf '%s' "${claude_twin_path}" | LC_ALL=C grep -q '[^[:print:]]'; then
      continue
    fi
    claude_twin_lines+=$'\n'"- \`${claude_twin_path}\` → \`.claude/${claude_twin_path#workflow-templates/.claude/}\`"
    claude_twin_listed=$((claude_twin_listed + 1))
  done < <(head -n 200 "${claude_twin_file}" 2>/dev/null || true)
  if [ "${claude_twin_count}" -gt "${claude_twin_listed}" ]; then
    claude_twin_lines+=$'\n'"- ... and $((claude_twin_count - claude_twin_listed)) more withheld path(s) not listed (see the REVIEW_CLAUDE_TWIN_PARITY phase=commit log lines)"
  fi
  claude_twin_section=$'\n\n'"Withheld template edits (live twin cannot follow from the review sandbox):${claude_twin_lines}"$'\n\n'"The review editor cannot write \`.claude/**\`, so these template edits were restored to the reviewed head to keep each twin pair identical; sync the live twin by hand or through a fix-up."
  claude_twin_head="$(printf '%s' "${AUTOFIX_FAILURE_HEAD_SHA:-}" | tr 'A-F' 'a-f')"
  claude_twin_committed_head="$(printf '%s' "${REVIEW_CLAUDE_TWIN_COMMITTED_HEAD:-}" | tr 'A-F' 'a-f')"
  if [ "${DID_COMMIT:-}" = "true" ] && [[ "${claude_twin_committed_head}" =~ ^[0-9a-f]{40}$ ]]; then
    claude_twin_head="${claude_twin_committed_head}"
  fi
  [[ "${claude_twin_head}" =~ ^[0-9a-f]{40}$ ]] || claude_twin_head=""
  claude_twin_outcome="marker_unavailable"
  if [ -n "${sandbox_excluded_marker_suffix}" ]; then
    claude_twin_outcome="already_marked"
  elif [ -n "${claude_twin_head}" ] && [ -n "${AUTOFIX_FAILURE_HEAL_PY:-}" ] && [ -f "${AUTOFIX_FAILURE_HEAL_PY}" ]; then
    claude_twin_marker_line="$(PYTHONDONTWRITEBYTECODE=1 python3 "${AUTOFIX_FAILURE_HEAL_PY}" autofix-failure-fingerprint \
      --failure-reason review_editor_sandbox_path_excluded \
      --head-sha "${claude_twin_head}" \
      --support-sha "${REVIEW_SUPPORT_SHA:-}" \
      --run-id "${GITHUB_RUN_ID:-}" 2>/dev/null | sed -n 's/^marker=//p' | head -n 1 || true)"
    if [ -n "${claude_twin_marker_line}" ]; then
      claude_twin_marker_suffix=$'\n\n'"${claude_twin_marker_line}"
      claude_twin_outcome="marker"
    fi
  fi
  claude_twin_pr="${PR_NUMBER:-}"
  [[ "${claude_twin_pr}" =~ ^[0-9]+$ ]] || claude_twin_pr="unknown"
  echo "REVIEW_CLAUDE_TWIN_PARITY phase=summary pr=${claude_twin_pr} head=${claude_twin_head:-unknown} withheld=${claude_twin_count} listed=${claude_twin_listed} outcome=${claude_twin_outcome}"
fi

# Claude twin mirror (issue #11344). review_commit_changes.sh copied these
# template edits byte-for-byte to their live `.claude/` twins
# (REVIEW_CLAUDE_TWIN_MIRRORED_COUNT, one live path per line in
# ${RUNTIME_DIR}/review_claude_twin_mirrored.txt). List them as changes made;
# this is not a sandbox-excluded finding, so no marker is added here. The
# `.claude` live-copy pre-merge hold keeps the merge for a person.
claude_twin_mirror_section=""
claude_twin_mirror_count="${REVIEW_CLAUDE_TWIN_MIRRORED_COUNT:-0}"
case "${claude_twin_mirror_count}" in
  ''|*[!0-9]*) claude_twin_mirror_count=0 ;;
esac
claude_twin_mirror_file="${RUNTIME_DIR:-}/review_claude_twin_mirrored.txt"
if [ "${claude_twin_mirror_count}" -gt 0 ]; then
  claude_twin_mirror_lines=""
  claude_twin_mirror_listed=0
  [ -n "${RUNTIME_DIR:-}" ] && [ -f "${claude_twin_mirror_file}" ] && [ ! -L "${claude_twin_mirror_file}" ] || claude_twin_mirror_file="/dev/null"
  while IFS= read -r claude_twin_mirror_path; do
    [ "${claude_twin_mirror_listed}" -lt 20 ] || break
    case "${claude_twin_mirror_path}" in
      .claude/?*) ;;
      *) continue ;;
    esac
    case "${claude_twin_mirror_path}" in
      *..*|*'`'*|*'\'*) continue ;;
    esac
    if printf '%s' "${claude_twin_mirror_path}" | LC_ALL=C grep -q '[^[:print:]]'; then
      continue
    fi
    claude_twin_mirror_lines+=$'\n'"- \`workflow-templates/${claude_twin_mirror_path}\` (mirrored to the live copy \`${claude_twin_mirror_path}\`)"
    claude_twin_mirror_listed=$((claude_twin_mirror_listed + 1))
  done < <(head -n 200 "${claude_twin_mirror_file}" 2>/dev/null || true)
  if [ "${claude_twin_mirror_count}" -gt "${claude_twin_mirror_listed}" ]; then
    claude_twin_mirror_lines+=$'\n'"- ... and $((claude_twin_mirror_count - claude_twin_mirror_listed)) more mirrored path(s) not listed (see the REVIEW_CLAUDE_TWIN_PARITY phase=commit log lines)"
  fi
  claude_twin_mirror_section=$'\n\n'"Changes made (template edits mirrored to the live copy):${claude_twin_mirror_lines}"$'\n\n'"The commit copied each template byte-for-byte to its \`.claude/\` live copy (no model wrote the live file). The merge waits for a person to release the \`.claude\` live-copy hold on this head (an approving review, or a \`/release-claude-live <sha>\` comment)."
  claude_twin_mirror_pr="${PR_NUMBER:-}"
  [[ "${claude_twin_mirror_pr}" =~ ^[0-9]+$ ]] || claude_twin_mirror_pr="unknown"
  echo "REVIEW_CLAUDE_TWIN_PARITY phase=summary pr=${claude_twin_mirror_pr} mirrored=${claude_twin_mirror_count} listed=${claude_twin_mirror_listed} outcome=mirrored"
fi

# Clean same-head marker (#8952). A full review whose real editor summary
# reports "Change status: not-edited", with positive evidence that nothing was
# committed and no sandbox-excluded finding, ends its summary comment with
# `<!-- review-autofix-clean:v1 head=<sha> base=<sha> support=<sha|none>
# run=<id> -->` as the last line. The review gate
# (review_autofix_step_evaluate_gate.sh) then skips another full review of the
# same head, base and review-support SHA. The fallback summary, a commit, a
# sandbox-excluded finding (a failure path even without its marker), or a
# missing head / base / run id writes no marker, so today's behaviour holds.
# AUTOFIX_CLEAN_MARKER_BASE_SHA defaults to empty (no marker): an older
# workflow that does not pass the gate's base_sha degrades safely.
clean_marker_suffix=""
clean_marker_reason="none"
clean_marker_head="$(printf '%s' "${AUTOFIX_FAILURE_HEAD_SHA:-}" | tr 'A-F' 'a-f')"
clean_marker_base="$(printf '%s' "${AUTOFIX_CLEAN_MARKER_BASE_SHA:-}" | tr 'A-F' 'a-f')"
clean_marker_status=""
if [ "${editor_summary_is_real}" = "1" ]; then
  clean_marker_status="$(tr -d '\r' < "${EDITOR_SUMMARY_FILE}" | awk '
    BEGIN { section = ""; status = "" }
    /^(Changes made|Change status|Already satisfied \(suggested but already present\)|Ignored suggestions \(with short reason\)|Reviewer files processed|Review file issue audit|PR comment audit|Regression fingerprint|Runtime failure path):[ \t]*$/ {
      section = $0
      sub(/:[ \t]*$/, "", section)
      next
    }
    section == "Change status" && status == "" && /^[ \t]*-[ \t]+/ {
      value = $0
      sub(/^[ \t]*-[ \t]+/, "", value)
      sub(/[ \t]+$/, "", value)
      status = tolower(value)
    }
    END { print status }
  ' 2>/dev/null || true)"
fi
# Issue #12765: post the security-hold release that
# review_security_hold_release_decide (scripts/review_apply_fixes.sh) chose,
# only for a real editor summary, no commit (a commit moves the head, so the
# reviewed head is not the PR's head any more), no partial finalize (the
# soft-deadline, refusal and recoverable-failure paths write a synthetic
# summary) and the same head.
security_hold_release_file="${RUNTIME_DIR:-}/review_security_hold_release.tsv"
if [ -n "${RUNTIME_DIR:-}" ] && [ -f "${security_hold_release_file}" ] && [ ! -L "${security_hold_release_file}" ] && [ -s "${security_hold_release_file}" ]; then
  security_hold_release_head="$(awk -F '\t' 'NR == 1 { print $2 }' "${security_hold_release_file}" 2>/dev/null | tr 'A-F' 'a-f')"
  if [ "${editor_summary_is_real}" != "1" ] || [ "${DID_COMMIT:-}" = "true" ] \
    || [ "${AUTOFIX_PARTIAL_FINALIZE_REQUESTED:-false}" = "true" ] \
    || ! [[ "${clean_marker_head}" =~ ^[0-9a-f]{40}$ ]] || [ "${security_hold_release_head}" != "${clean_marker_head}" ]; then
    echo "UNREACHABLE_SECURITY_HOLD op=release pr=${PR_NUMBER:-?} head=${security_hold_release_head:-unknown} entries=0 outcome=skipped"
  elif security_hold_lib_loaded && type _pr_security_hold_release_post >/dev/null 2>&1; then
    _pr_security_hold_release_post "${AUTOFIX_STEP_REPOSITORY:-${GITHUB_REPOSITORY:-}}" "${PR_NUMBER:-}" "${clean_marker_head}" "${AUTOFIX_STEP_RUN_ID:-}" "${security_hold_release_file}" \
      || echo "::warning::Could not post the security-hold release for PR #${PR_NUMBER:-?}; the PR stays held until the next full review of this head."
  else
    echo "UNREACHABLE_SECURITY_HOLD op=release pr=${PR_NUMBER:-?} head=${clean_marker_head} entries=0 outcome=skipped"
  fi
fi
if [ "${editor_summary_is_real}" != "1" ]; then
  clean_marker_reason="fallback"
elif [ -n "${claude_twin_section}" ]; then
  # Issue #10386: a withheld twin-parity edit is a sandbox-excluded finding,
  # with or without its marker.
  clean_marker_reason="sandbox_excluded"
elif [ "${clean_marker_status}" != "not-edited" ]; then
  clean_marker_reason="not_not_edited"
elif [ "${sandbox_excluded_nothing_committed}" != "1" ] || [ "${DID_COMMIT:-}" = "true" ]; then
  clean_marker_reason="committed"
elif [ -n "${sandbox_excluded_marker_suffix}" ] || [ "${sandbox_excluded_findings:-0}" != "0" ]; then
  clean_marker_reason="sandbox_excluded"
elif [ -n "${RUNTIME_DIR:-}" ] && [ -s "${RUNTIME_DIR}/review_unreachable_all.tsv" ] \
  && { grep -qixE 'false|0|no|off' <<<"${REVIEW_UNREACHABLE_FOLLOWUP_ENABLED:-true}" || ! security_hold_lib_loaded; } \
  && awk -F '\t' '$5 == "true" { found = 1 } END { exit !found }' "${RUNTIME_DIR}/review_unreachable_all.tsv" 2>/dev/null; then
  # Issue #10057: an unreachable security finding (ledger UNREACHABLE_SECURITY
  # true, kept across rounds even when no reviewer re-raises it) keeps the PR
  # blocked, so the head is never marked clean while it stands.
  clean_marker_reason="unreachable_security_hold"
elif [[ "${clean_marker_head}" =~ ^[0-9a-f]{40}$ ]] && clean_marker_security_hold_active "${clean_marker_head}"; then
  # Issue #12765: the durable record (PR comments) holds even when the
  # restored ledger has no security entry; unreadable holds too.
  clean_marker_reason="unreachable_security_hold"
  # The raw TSV check above is only the fallback for a missing
  # pr_checks_lib.sh (or the switch off): here a valid release lifts the
  # sticky entry, while a re-raise (re-posted record) or a TSV entry with no
  # record still holds.
elif ! [[ "${clean_marker_head}" =~ ^[0-9a-f]{40}$ ]]; then
  clean_marker_reason="head_unavailable"
elif ! [[ "${clean_marker_base}" =~ ^[0-9a-f]{40}$ ]]; then
  clean_marker_reason="base_unavailable"
elif ! [[ "${AUTOFIX_STEP_RUN_ID:-}" =~ ^[0-9]+$ ]]; then
  clean_marker_reason="run_unavailable"
elif clean_marker_must_fix_hold_active; then
  # Issue #12533: an open must-fix follow-up routed to this PR's head branch
  # holds the merge; a clean marker would let the same-head skip merge the
  # PR on the next run. Checked last, so the issue list is read only when
  # the marker would otherwise be written; unreadable holds (fail closed).
  clean_marker_reason="unreachable_must_fix_hold"
else
  clean_marker_support="$(printf '%s' "${REVIEW_SUPPORT_SHA:-}" | tr 'A-F' 'a-f')"
  [[ "${clean_marker_support}" =~ ^[0-9a-f]{40}$ ]] || clean_marker_support="none"
  clean_marker_suffix=$'\n\n'"<!-- review-autofix-clean:v1 head=${clean_marker_head} base=${clean_marker_base} support=${clean_marker_support} run=${AUTOFIX_STEP_RUN_ID} -->"
fi
clean_marker_pr="${PR_NUMBER:-}"
[[ "${clean_marker_pr}" =~ ^[0-9]+$ ]] || clean_marker_pr="unknown"
[[ "${clean_marker_head}" =~ ^[0-9a-f]{40}$ ]] || clean_marker_head="unknown"
echo "AUTOFIX_CLEAN_SAME_HEAD_MARKER outcome=$([ -n "${clean_marker_suffix}" ] && echo written || echo not_written) reason=${clean_marker_reason} pr=${clean_marker_pr} head=${clean_marker_head}"

# Stale ai:review-blocked clear (#9369 / #9716). The identical-failure cap job
# in review_autofix.yml adds ai:review-blocked to a PR with no linked issue,
# and nothing removed it after a later clean review (PR #9218 and PR #9229
# kept it after the harness was fixed). Once this run has posted its clean
# marker, the label is removed when the newest own-line
# `<!-- review-autofix-failure-cap:v1 head=<sha> ... [support=<sha>] -->`
# marker on the PR is stale for the clean head / support, says it labelled
# "this pull request (no linked issue found)", and was posted by the GH_PAT
# login (the cap job's own trust rule). No cap marker, a matching head and
# support, a cap that labelled linked issues, or an untrusted author keeps the
# label. Labels and comments come from the run's metadata snapshot
# (PR_PAYLOAD_FILE, PR_ISSUE_COMMENTS_FILE); one fallback read runs only when
# a snapshot file is missing or unreadable. New calls (GET /user, one DELETE)
# happen only on the stale path. Linked issues are untouched. Every exit logs
# one REVIEW_BLOCKED_STALE_CLEAR line with validated SHAs and fixed tokens
# only; the function always returns 0 and never fails the step.
review_blocked_stale_clear_log()
{
  # Reads the caller's rb_stale_* locals (bash locals are dynamically scoped).
  echo "REVIEW_BLOCKED_STALE_CLEAR pr=${rb_stale_pr_log} outcome=$1 reason=$2 cap_head=${rb_stale_cap_head_log} cap_support=${rb_stale_cap_support_log} clean_head=${rb_stale_clean_head} clean_support=${rb_stale_clean_support}"
}

# Classifies one cap-marker row against the clean head / support. Prints
# cap_head_mismatch or cap_support_mismatch when the marker is stale and
# labelled the PR itself, else same_head_same_support or cap_not_pr_label.
# Reads the caller's rb_stale_clean_* locals. A cap with no support= counts as
# a different support only when the clean support is a SHA (the cap job's own
# matching rule).
review_blocked_stale_clear_row_reason()
{
  local rb_row_head="$1" rb_row_support="$2" rb_row_pr_label="$3" rb_row_stale=""
  if [ "${rb_row_head}" != "${rb_stale_clean_head}" ]; then
    rb_row_stale="cap_head_mismatch"
  elif [[ "${rb_stale_clean_support}" =~ ^[0-9a-f]{40}$ ]] && [ "${rb_row_support}" != "${rb_stale_clean_support}" ]; then
    rb_row_stale="cap_support_mismatch"
  else
    echo "same_head_same_support"
    return 0
  fi
  # With a linked issue the cap labels the issue, never the PR, so a PR label
  # next to such a marker came from another path: leave it.
  if [ "${rb_row_pr_label}" != "true" ]; then
    echo "cap_not_pr_label"
    return 0
  fi
  echo "${rb_row_stale}"
}

review_blocked_stale_clear_after_clean()
{
  local rb_stale_pr="${PR_NUMBER:-}" rb_stale_repo="${AUTOFIX_STEP_REPOSITORY:-}"
  local rb_stale_pr_log="unknown" rb_stale_cap_head_log="none" rb_stale_cap_support_log="none"
  local rb_stale_clean_head="${clean_marker_head:-unknown}" rb_stale_clean_support="${clean_marker_support:-none}"
  local rb_stale_labels="" rb_stale_comments_raw="" rb_stale_selected="" rb_stale_reason=""
  local rb_stale_cap_head="" rb_stale_cap_support="" rb_stale_cap_pr_label=""
  local rb_stale_login="" rb_stale_del_err="" rb_stale_del_first=""
  local rb_stale_row="" rb_stale_row_login="" rb_stale_row_head="" rb_stale_row_support="" rb_stale_row_pr_label=""
  local rb_stale_row_reason="" rb_stale_any_removable="" rb_stale_trusted_row=""
  # Lists every comment with an own-line cap marker, the same own-line shape
  # the cap job matches, newest (highest id) first; output is one row per
  # marker comment of unit-separator (0x1f) joined fields, or nothing. A
  # whitespace IFS such as tab would collapse an empty login or support field.
  # shellcheck disable=SC2016
  local rb_stale_select_jq='if type != "array" then error("not an array") else
    [ .[] | select(type == "object") | (.body // "" | tostring) as $b
      | [ $b | capture("(^|\n)<!-- review-autofix-failure-cap:v1 head=(?<h>[0-9a-f]{40})(?<f>( [^ >\n]+)*) -->[ \r]*(\n|$)"; "g") ] as $m
      | select($m | length > 0)
      | { id: (.id | if type == "number" then . else (tostring | tonumber? // 0) end),
          login: (.user.login // "" | tostring | gsub("[[:cntrl:]]"; "")),
          head: $m[-1].h,
          support: ($m[-1].f | split(" ") | map(select(startswith("support="))) | last // "" | ltrimstr("support=") | gsub("[[:cntrl:]]"; "")),
          pr_label: ($b | contains("this pull request (no linked issue found)")) } ]
    | sort_by(.id) | reverse | .[] | [.login, .head, .support, (.pr_label | tostring)] | join("\u001f") end'

  [[ "${rb_stale_pr}" =~ ^[0-9]+$ ]] && rb_stale_pr_log="${rb_stale_pr}"
  if ! [[ "${rb_stale_pr}" =~ ^[0-9]+$ ]]; then
    review_blocked_stale_clear_log kept pr_unavailable
    return 0
  fi
  if ! [[ "${rb_stale_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]]; then
    review_blocked_stale_clear_log kept repo_unavailable
    return 0
  fi

  # 1. Is the label on the PR? Snapshot first, one fallback read otherwise.
  if [ -n "${PR_PAYLOAD_FILE:-}" ] && [ -r "${PR_PAYLOAD_FILE}" ] \
    && rb_stale_labels="$(jq -r 'if type == "object" then (.labels[]?.name // empty) else error("not an object") end' "${PR_PAYLOAD_FILE}" 2>/dev/null)"; then
    :
  elif rb_stale_labels="$(gh_retry gh api "repos/${rb_stale_repo}/pulls/${rb_stale_pr}" --jq '.labels[]?.name' 2>/dev/null)"; then
    :
  else
    review_blocked_stale_clear_log kept snapshot_unavailable
    return 0
  fi
  if ! grep -qxF 'ai:review-blocked' <<<"${rb_stale_labels}"; then
    review_blocked_stale_clear_log kept label_absent
    return 0
  fi

  # 2. Own-line cap markers, from the snapshot or one fallback read.
  if [ -n "${PR_ISSUE_COMMENTS_FILE:-}" ] && [ -r "${PR_ISSUE_COMMENTS_FILE}" ] \
    && rb_stale_selected="$(jq -r "${rb_stale_select_jq}" "${PR_ISSUE_COMMENTS_FILE}" 2>/dev/null)"; then
    :
  elif rb_stale_comments_raw="$(gh_retry gh api --paginate "repos/${rb_stale_repo}/issues/${rb_stale_pr}/comments?per_page=100" 2>/dev/null)" \
    && rb_stale_selected="$(printf '%s' "${rb_stale_comments_raw}" | jq -s 'add // []' 2>/dev/null | jq -r "${rb_stale_select_jq}" 2>/dev/null)"; then
    :
  else
    review_blocked_stale_clear_log kept snapshot_unavailable
    return 0
  fi
  rb_stale_selected="$(printf '%s\n' "${rb_stale_selected}" | grep -v '^$' || true)"
  if [ -z "${rb_stale_selected}" ]; then
    review_blocked_stale_clear_log kept no_cap_marker
    return 0
  fi
  # The log reports the newest marker until a trusted one is selected.
  IFS=$'\x1f' read -r _ rb_stale_cap_head rb_stale_cap_support rb_stale_cap_pr_label <<< "$(printf '%s\n' "${rb_stale_selected}" | head -n 1)" || true
  rb_stale_cap_support="$(printf '%s' "${rb_stale_cap_support}" | tr 'A-F' 'a-f')"
  [[ "${rb_stale_cap_head}" =~ ^[0-9a-f]{40}$ ]] && rb_stale_cap_head_log="${rb_stale_cap_head}"
  [[ "${rb_stale_cap_support}" =~ ^[0-9a-f]{40}$ ]] && rb_stale_cap_support_log="${rb_stale_cap_support}"

  # 3. When no marker from any author is stale and labelled the PR, nothing
  # can be removed whoever is trusted: keep the label with the newest marker's
  # reason and skip the trust lookup (no new call off the stale path).
  while IFS=$'\x1f' read -r rb_stale_row_login rb_stale_row_head rb_stale_row_support rb_stale_row_pr_label; do
    rb_stale_row_support="$(printf '%s' "${rb_stale_row_support}" | tr 'A-F' 'a-f')"
    rb_stale_row_reason="$(review_blocked_stale_clear_row_reason "${rb_stale_row_head}" "${rb_stale_row_support}" "${rb_stale_row_pr_label}")"
    case "${rb_stale_row_reason}" in
      cap_head_mismatch|cap_support_mismatch) rb_stale_any_removable="true"; break ;;
    esac
  done <<< "${rb_stale_selected}"
  if [ "${rb_stale_any_removable}" != "true" ]; then
    review_blocked_stale_clear_log kept "$(review_blocked_stale_clear_row_reason "${rb_stale_cap_head}" "${rb_stale_cap_support}" "${rb_stale_cap_pr_label}")"
    return 0
  fi

  # 4. Trusted author. The PR payload and comments in the metadata snapshot
  # (and their fallback reads above) do not expose the identity authenticated
  # by GH_PAT, so this lookup cannot be merged into an existing call (§14). It
  # runs once, only when some marker is stale (same lookup as the gate in
  # review_autofix_step_evaluate_gate.sh).
  if ! rb_stale_login="$(GH_RETRY_IDEMPOTENT=true gh_retry gh api user --jq '.login // ""' 2>/dev/null)"; then
    rb_stale_login=""
  fi
  rb_stale_login="$(printf '%s' "${rb_stale_login}" | head -n 1 | tr -d '\r')"
  if [ -z "${rb_stale_login}" ]; then
    review_blocked_stale_clear_log kept marker_author_unavailable
    return 0
  fi
  # The newest trusted marker decides (trust first, then newest, as the cap
  # job and the evaluate gate match markers), so a newer marker from another
  # author cannot shadow the trusted one.
  while IFS= read -r rb_stale_row; do
    IFS=$'\x1f' read -r rb_stale_row_login _ <<< "${rb_stale_row}" || true
    if [ -n "${rb_stale_row_login}" ] && [ "${rb_stale_row_login,,}" = "${rb_stale_login,,}" ]; then
      rb_stale_trusted_row="${rb_stale_row}"
      break
    fi
  done <<< "${rb_stale_selected}"
  if [ -z "${rb_stale_trusted_row}" ]; then
    review_blocked_stale_clear_log kept untrusted_cap_author
    return 0
  fi
  IFS=$'\x1f' read -r _ rb_stale_cap_head rb_stale_cap_support rb_stale_cap_pr_label <<< "${rb_stale_trusted_row}" || true
  rb_stale_cap_support="$(printf '%s' "${rb_stale_cap_support}" | tr 'A-F' 'a-f')"
  rb_stale_cap_head_log="none" rb_stale_cap_support_log="none"
  [[ "${rb_stale_cap_head}" =~ ^[0-9a-f]{40}$ ]] && rb_stale_cap_head_log="${rb_stale_cap_head}"
  [[ "${rb_stale_cap_support}" =~ ^[0-9a-f]{40}$ ]] && rb_stale_cap_support_log="${rb_stale_cap_support}"

  # 5. Is the newest trusted marker stale and did it label this PR?
  rb_stale_reason="$(review_blocked_stale_clear_row_reason "${rb_stale_cap_head}" "${rb_stale_cap_support}" "${rb_stale_cap_pr_label}")"
  case "${rb_stale_reason}" in
    cap_head_mismatch|cap_support_mismatch) ;;
    *)
      review_blocked_stale_clear_log kept "${rb_stale_reason}"
      return 0
      ;;
  esac

  # 6. Remove the label from the PR only. A 404 means it is already gone.
  if rb_stale_del_err="$(GH_RETRY_IDEMPOTENT=true gh_retry gh api -X DELETE \
    "repos/${rb_stale_repo}/issues/${rb_stale_pr}/labels/ai%3Areview-blocked" </dev/null 2>&1 >/dev/null)"; then
    review_blocked_stale_clear_log removed "${rb_stale_reason}"
    return 0
  fi
  if printf '%s' "${rb_stale_del_err}" | grep -qE 'HTTP 404'; then
    review_blocked_stale_clear_log removed "${rb_stale_reason}"
    return 0
  fi
  # gh_retry's last stderr line is its own `::warning::  stderr: <excerpt>`
  # wrapper around gh's error; keep only the excerpt.
  rb_stale_del_first="$(printf '%s\n' "${rb_stale_del_err}" | tr -d '\r' | awk 'NF { l = $0 } END { sub(/^::warning::[ \t]*stderr: /, "", l); print substr(l, 1, 200) }' || true)"
  echo "::warning::Could not remove stale ai:review-blocked from PR #${rb_stale_pr}: ${rb_stale_del_first//::/: :}"
  review_blocked_stale_clear_log error delete_failed
  return 0
}

# Issue #10057: list findings on paths the editor cannot change (written by
# review_apply_fixes.sh) under their own heading. Same comment, no extra API
# call; it goes before the trailing markers so the clean marker stays last.
unreachable_summary_section=""
if [ -n "${RUNTIME_DIR:-}" ] && [ -s "${RUNTIME_DIR}/review_unreachable_summary.md" ]; then
  unreachable_summary_section=$'\n\n'"$(head -c 20000 "${RUNTIME_DIR}/review_unreachable_summary.md")"
fi
# Issue #12765: the security-hold record POST failed earlier in this job
# (_pr_security_hold_record_post in scripts/pr_checks_lib.sh). Carry the
# record lines in this comment, so the hold is durable for the poller and
# later runs too, not only through this job's local flag. Same comment, no
# extra API call.
if [ -n "${RUNTIME_DIR:-}" ] && [ -e "${RUNTIME_DIR}/review_security_hold_record_failed" ] \
  && [ -f "${RUNTIME_DIR}/review_security_hold_record_pending.md" ] && [ ! -L "${RUNTIME_DIR}/review_security_hold_record_pending.md" ] \
  && [ -s "${RUNTIME_DIR}/review_security_hold_record_pending.md" ]; then
  unreachable_summary_section="${unreachable_summary_section}"$'\n\n'"$(head -c 20000 "${RUNTIME_DIR}/review_security_hold_record_pending.md")"
  echo "UNREACHABLE_SECURITY_HOLD op=record pr=${PR_NUMBER:-?} entries=$(grep -c '^<!-- ai:security-hold:v1 ' "${RUNTIME_DIR}/review_security_hold_record_pending.md" || true) outcome=carried"
fi

if gh_retry gh api repos/${AUTOFIX_STEP_REPOSITORY}/issues/"${PR_NUMBER}"/comments -f body="$(cat "${PR_EDITOR_COMMENT_FILE}")${unreachable_summary_section}${claude_twin_mirror_section}${claude_twin_section}${sandbox_excluded_marker_suffix}${claude_twin_marker_suffix}${clean_marker_suffix}" >/dev/null; then
  echo "Posted editor summary comment."
  # Signal to the failure-comment step (line ~3269) that the
  # editor summary already landed on the PR thread. The generic
  # "AI review/autofix failed" body speculates about editor /
  # dependency / infra failure modes and would contradict the
  # success-looking summary above when the editor in fact ran
  # to completion and a later step (push, conflict resolver,
  # auto-merge config, telemetry) is what actually failed.
  # Set only on a successful post; on retry exhaustion the
  # editor summary is not visible to the reader, so the
  # generic body is the right thing to post. See PR #1476
  # follow-up for the contradictory-comment regression this
  # signal resolves.
  echo "EDITOR_SUMMARY_POSTED=true" >> "$GITHUB_ENV"
  # Only after the clean marker is actually on the PR (#9369 / #9716).
  if [ -n "${clean_marker_suffix}" ]; then
    review_blocked_stale_clear_after_clean || true
  fi
else
  echo "::warning::Unable to post editor summary comment after retries."
fi
