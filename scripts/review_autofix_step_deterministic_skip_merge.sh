#!/usr/bin/env bash
# Body of the "Mark PR review-skipped, mark linked issues ready-to-merge,
# enable auto-merge" step in the deterministic-skip-merge job of
# .github/workflows/review_autofix.yml (issue #11460). Kept out of the
# workflow so the file stays under GitHub's 512,000-byte workflow limit and
# the 430,000-byte contract-test ceiling. The step keeps its name:, if: and
# env: in the workflow and sources this file in its own shell, so `exit`
# and `set -euo pipefail` act on the step shell exactly as the inline body
# did. The skip job runs no support staging: this file is loaded only from
# the SHA-verified .codex-freshness-src sparse checkout (pinned to
# review_support_sha), never from the PR-head checkout. When that checkout
# is unverified the step fails closed before this file is read.
set -euo pipefail

if [[ ! "${PR_NUMBER}" =~ ^[0-9]+$ ]]; then
  echo "::warning::Skipping deterministic-skip-merge: invalid PR number '${PR_NUMBER}'."
  exit 0
fi

# Inline retry wrapper (mirrors gh_retry pattern from
# SUPPORT_SCRIPTS_DIR/gh_helpers.sh; we avoid loading the full
# support source here to keep this job lightweight). Each attempt's
# stdout is buffered and only the successful attempt's is printed:
# gh api prints a failed response body to stdout, which would
# otherwise land in front of the real response in a
# $(gh_retry ...) capture (#5495).
gh_retry() {
  local n=0 max=4 delay=2
  local _gh_retry_inline_out _gh_retry_inline_bytes _gh_retry_inline_rc=0
  if ! _gh_retry_inline_out="$(mktemp "${TMPDIR:-/tmp}/gh_retry_stdout.XXXXXX" 2>/dev/null)"; then
    echo "::error::gh_retry: failed to create stdout temp file (mktemp failed); aborting without running: $*" >&2
    return 1
  fi
  while :; do
    if "$@" >"${_gh_retry_inline_out}"; then
      cat "${_gh_retry_inline_out}" || _gh_retry_inline_rc=$?
      rm -f "${_gh_retry_inline_out}"
      return "${_gh_retry_inline_rc}"
    fi
    n=$((n+1))
    if [ -s "${_gh_retry_inline_out}" ]; then
      _gh_retry_inline_bytes="$(wc -c <"${_gh_retry_inline_out}" 2>/dev/null | tr -d '[:space:]' || true)"
      echo "::warning::  gh_retry: dropped ${_gh_retry_inline_bytes:-?} bytes of stdout from failed attempt ${n}/${max}" >&2
    fi
    if [ "${n}" -ge "${max}" ]; then rm -f "${_gh_retry_inline_out}"; return 1; fi
    sleep "${delay}"
    delay=$((delay*2))
  done
}

# Issue #12869: wait and read again (30 s, 120 s, 420 s; at most 570 s per
# call) when the base-freshness read fails (outcome unknown), instead of
# deferring at once: a det-skip PR may never get another review run.
# Call-scoped on the four _pr_base_fresh_for_merge calls below, never
# exported, so the library's other callers do not wait.
DET_SKIP_FRESHNESS_UNKNOWN_RETRY_DELAYS="30 120 420"

ensure_label_exists() {
  local label="$1" repo="$2" color="$3" desc="$4"
  gh_retry gh label create "${label}" --repo "${repo}" --color "${color}" --description "${desc}" >/dev/null 2>&1 || true
}

# Merge-base freshness gate: a gate-observed head whose base moved
# under files this PR touches is updated from the base instead of
# auto-merged, so CI runs on the combined tree first (the
# synchronize run then re-enters this job). The helper is read
# from the verified support commit; when the checkout is missing
# or unverified the freshness gate defers (outcome=unknown) and
# the required-checks wait fails closed (auto-merge refused). `_safe_gh_jq` is the library's gh
# transport; the inline retry wrapper above serves as gh_retry.
_pr_base_fresh_for_merge() {
  PR_BASE_FRESHNESS_OUTCOME="unknown"
  PR_BASE_FRESHNESS_LAST_REASON="library_unavailable"
  echo "::warning::MERGE_BASE_FRESHNESS pr=${1:-unknown} outcome=unknown reason=library_unavailable action=defer (pr_checks_lib.sh unavailable)"
  return 1
}
_pr_wait_for_required_checks() {
  PR_CHECKS_WAIT_OUTCOME="unavailable"
  echo "::warning::pr_checks_lib.sh unavailable; refusing auto-merge for PR #${1:-unknown} (required checks cannot be verified)."
  return 1
}
# Security follow-up guard (#9671): fail closed unless the verified
# support checkout provides the library below.
det_skip_followup_merge_guard() {
  DET_SKIP_FOLLOWUP_GUARD_RESULT="unavailable"
  echo "AUTOFIX_DET_SKIP_MERGE_BOUND pr=${PR_NUMBER} head_sha=${PR_HEAD_SHA:-unknown} action=refuse reason=security_followup_guard_unavailable"
  return 1
}
# Open-PR guard (#10260): the PR must still be open, not a draft and
# at the bound head when the merge path starts and right before the
# merge call (PR #5800 was merged 22 minutes after it was closed).
# Fail closed unless the verified library below replaces the stub.
_pr_merge_open_guard() {
  PR_MERGE_OPEN_GUARD_REASON="pr_state_unavailable"
  echo "AUTOFIX_MERGE_SKIPPED pr=${1:-unknown} head_sha=${2:-unknown} reason=pr_state_unavailable"
  return 1
}
_pr_merge_open_guard_release_lease() { return 0; }
det_skip_merge_open_guard() {
  if _pr_merge_open_guard "${PR_NUMBER}" "${PR_HEAD_SHA}" "$1"; then
    return 0
  fi
  auto_merge_summary="SKIPPED (${PR_MERGE_OPEN_GUARD_REASON:-pr_state_unavailable})"
  if [ "${PR_MERGE_OPEN_GUARD_REASON:-}" = "pr_closed" ]; then
    _pr_merge_open_guard_release_lease "${PR_NUMBER}" "${PR_BASE_REF:-${PR_MERGE_OPEN_GUARD_BASE_REF:-}}" || true
  fi
  # Issue #11511: an unreadable PR state is a transient read failure
  # (e.g. GH_PAT budget at 0), and a det-skip PR may never get another
  # review run. Mark the head so the merge-train poll tick retries the
  # merge (_mt_final_ci_merge_resume). Closed, merged, draft and moved
  # heads are final answers and are never marked. The stub library
  # path has no mark function and stays fail-closed with no mark.
  if [ "${PR_MERGE_OPEN_GUARD_REASON:-}" = "pr_state_unavailable" ] \
    && type _pr_final_ci_merge_pending_mark >/dev/null 2>&1; then
    PR_FINAL_CI_MERGE_PENDING_OUTCOME=""
    _pr_final_ci_merge_pending_mark "${PR_NUMBER}" "${PR_HEAD_SHA}" open_guard_unavailable || true
    if [ "${PR_FINAL_CI_MERGE_PENDING_OUTCOME:-}" = "marked" ]; then
      auto_merge_summary="DEFERRED (PR state unreadable; head marked for the merge-train poll tick retry)"
    else
      echo "::warning::PR #${PR_NUMBER}: the PR state was unreadable and the retry marker was not written (${PR_FINAL_CI_MERGE_PENDING_OUTCOME:-unknown}); only a new review run retries the merge."
    fi
  fi
  return 1
}
freshness_helper_verified=false
if [ "${FRESHNESS_HELPER_CHECKOUT_OUTCOME:-}" = "success" ] \
  && [ -f .codex-freshness-src/scripts/pr_checks_lib.sh ] \
  && [[ "${REVIEW_SUPPORT_SHA:-}" =~ ^[0-9a-f]{40}$ ]] \
  && [ "$(git -C .codex-freshness-src rev-parse HEAD 2>/dev/null)" = "${REVIEW_SUPPORT_SHA:-}" ]; then
  _safe_gh_jq() { gh api "$@"; }
  # shellcheck disable=SC1091
  source .codex-freshness-src/scripts/pr_checks_lib.sh
  freshness_helper_verified=true
  if [ -f .codex-freshness-src/scripts/review_autofix_step_det_skip_followup_guard.sh ] \
    && [ ! -L .codex-freshness-src/scripts/review_autofix_step_det_skip_followup_guard.sh ]; then
    # shellcheck disable=SC1091
    source .codex-freshness-src/scripts/review_autofix_step_det_skip_followup_guard.sh
  fi
else
  echo "::warning::Merge-base freshness helper checkout unavailable or unverified (outcome=${FRESHNESS_HELPER_CHECKOUT_OUTCOME:-unset}); freshness gate defers and auto-merge refused (required checks cannot be verified)."
fi

# #10151: paths that authorize the head without the required-checks
# wait (which starts final CI itself) request final CI here, so the
# head still gets ci/final (docs-only when every file qualifies).
# Mirrors review_enable_auto_merge_ensure_final_ci.
deterministic_skip_ensure_final_ci()
{
  [ -n "${REVIEW_FINAL_CI_WORKFLOW:-}" ] || return 0
  if [ "${freshness_helper_verified}" != "true" ] || ! type _pr_ensure_final_ci >/dev/null 2>&1; then
    echo "::warning::REVIEW_FINAL_CI pr=${PR_NUMBER:-?} head=${PR_HEAD_SHA:-?} outcome=dispatch_failed reason=library_unavailable"
    return 0
  fi
  _pr_ensure_final_ci "${REPOSITORY}" "${PR_NUMBER}" "${PR_HEAD_SHA}" "${PR_HEAD_REF}" || true
  return 0
}

write_deterministic_skip_summary()
{
  {
    echo "## Deterministic skip gate fired"
    echo ""
    echo "- **PR:** #${PR_NUMBER}"
    echo "- **Skip reason:** \`${DET_SKIP_REASON}\`"
    echo "- **Reviewer panel + editor cycle:** SKIPPED"
    echo "- **Auto-merge:** ${auto_merge_summary}"
    echo ""
    echo "To force a full review on a future run, add the \`force-review\` label to the PR or include \`[force-review]\` in the title, then re-trigger the workflow."
  } >> "${GITHUB_STEP_SUMMARY}"
}

deterministic_skip_head_is_current()
{
  local ready_label_current_head_sha="" ready_label_closed_at=""
  if [ -z "${PR_HEAD_SHA}" ]; then
    return 1
  fi
  # The gate snapshot cannot prove freshness on paths that
  # intentionally skip gh pr merge, so those paths refresh only the
  # head SHA instead of adding another call to the normal merge path.
  # #10260: the same read also carries the state (plus closed_at and
  # merged_at for the skip line); labels need an open, non-draft PR.
  if ! ready_label_current_head_sha="$(gh_retry gh api "repos/${REPOSITORY}/pulls/${PR_NUMBER}" --jq '"\(.state // "") \(.draft // false) \(.head.sha // "") \(.closed_at // "-") \(.merged_at // "-")"' 2>/dev/null)"; then
    echo "::warning::Could not refresh the current head for PR #${PR_NUMBER}; refusing deterministic-skip merge-authorization labels."
    return 1
  fi
  case "${ready_label_current_head_sha}" in
    "open false "*)
      ready_label_current_head_sha="${ready_label_current_head_sha#open false }"
      ready_label_current_head_sha="${ready_label_current_head_sha%% *}"
      ;;
    "closed "*)
      # Last two fields: closed_at, merged_at ("-" when null).
      ready_label_closed_at="${ready_label_current_head_sha% *}"
      ready_label_closed_at="${ready_label_closed_at##* }"
      [[ "${ready_label_closed_at}" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?Z$ ]] || ready_label_closed_at="-"
      if [ "${ready_label_current_head_sha##* }" != "-" ]; then
        echo "AUTOFIX_MERGE_SKIPPED pr=${PR_NUMBER} head_sha=${PR_HEAD_SHA} reason=pr_merged"
      else
        echo "AUTOFIX_MERGE_SKIPPED pr=${PR_NUMBER} head_sha=${PR_HEAD_SHA} reason=pr_closed closed_at=${ready_label_closed_at}"
      fi
      echo "::warning::PR #${PR_NUMBER} is not an open, ready PR (closed); refusing deterministic-skip merge-authorization labels."
      return 1
      ;;
    *)
      echo "AUTOFIX_MERGE_SKIPPED pr=${PR_NUMBER} head_sha=${PR_HEAD_SHA} reason=$(case "${ready_label_current_head_sha}" in "open true "*) echo pr_draft ;; *) echo pr_state_unavailable ;; esac)"
      echo "::warning::PR #${PR_NUMBER} is not an open, ready PR (${ready_label_current_head_sha%% *}); refusing deterministic-skip merge-authorization labels."
      return 1
      ;;
  esac
  if [ -z "${ready_label_current_head_sha}" ] || [ "${ready_label_current_head_sha}" != "${PR_HEAD_SHA}" ]; then
    echo "::warning::PR #${PR_NUMBER} no longer points at gate-observed head ${PR_HEAD_SHA}; refusing deterministic-skip merge-authorization labels for current head ${ready_label_current_head_sha:-unknown}."
    return 1
  fi
  return 0
}

# Issue #12533: true while the must-fix hold stands (an open pipeline-authored
# follow-up routed to this PR's head branch) or cannot be read, including a
# missing library (fail closed). Posts the ai:must-fix-hold:v1 PR marker the
# review sweep resumes from. REVIEW_UNREACHABLE_FOLLOWUP_ENABLED=false turns
# it off (the deterministic-skip-merge job maps the repository variable).
deterministic_skip_must_fix_hold_active()
{
  local ds_mf_state="unreadable"
  DET_SKIP_MUST_FIX_HOLD_ISSUE="0"
  case "$(printf '%s' "${REVIEW_UNREACHABLE_FOLLOWUP_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')" in
    false|0|no|off) return 1 ;;
  esac
  if [ "${freshness_helper_verified}" = "true" ] && type _pr_unreachable_must_fix_hold >/dev/null 2>&1; then
    _pr_unreachable_must_fix_hold "${REPOSITORY}" "${PR_NUMBER}" >/dev/null || true
    ds_mf_state="${PR_UNREACHABLE_MUST_FIX_HOLD_RESULT:-unreadable}"
    DET_SKIP_MUST_FIX_HOLD_ISSUE="${PR_UNREACHABLE_MUST_FIX_HOLD_ISSUE:-0}"
  fi
  [ "${ds_mf_state}" = "clear" ] && return 1
  [[ "${DET_SKIP_MUST_FIX_HOLD_ISSUE}" =~ ^[0-9]+$ ]] || DET_SKIP_MUST_FIX_HOLD_ISSUE="0"
  if [[ "${PR_HEAD_SHA:-}" =~ ^[0-9a-f]{40}$ ]] && type _pr_must_fix_hold_marker_post >/dev/null 2>&1; then
    _pr_must_fix_hold_marker_post "${REPOSITORY}" "${PR_NUMBER}" "${PR_HEAD_SHA}" "${DET_SKIP_MUST_FIX_HOLD_ISSUE}" || true
  fi
  return 0
}

# Issue #12765: true while the #10057 security hold stands for the
# gate-observed head or cannot be read, including an unverified support
# checkout or a missing library (fail closed). The one reader is
# _pr_unreachable_security_hold (scripts/pr_checks_lib.sh): durable
# PR-comment records, the follow-up state and the release markers. Checked
# before the must-fix hold. REVIEW_UNREACHABLE_FOLLOWUP_ENABLED=false turns it
# off (the deterministic-skip-merge job maps the repository variable).
deterministic_skip_security_hold_active()
{
  DET_SKIP_SECURITY_HOLD_STATE="unreadable"
  DET_SKIP_SECURITY_HOLD_REASON="library_unavailable"
  case "$(printf '%s' "${REVIEW_UNREACHABLE_FOLLOWUP_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')" in
    false|0|no|off) DET_SKIP_SECURITY_HOLD_STATE="clear"; return 1 ;;
  esac
  if [ "${freshness_helper_verified}" = "true" ] && type _pr_unreachable_security_hold >/dev/null 2>&1; then
    _pr_unreachable_security_hold "${REPOSITORY}" "${PR_NUMBER}" "${PR_HEAD_SHA:-}" >/dev/null || true
    DET_SKIP_SECURITY_HOLD_STATE="${PR_UNREACHABLE_SECURITY_HOLD_RESULT:-unreadable}"
    DET_SKIP_SECURITY_HOLD_REASON="${PR_UNREACHABLE_SECURITY_HOLD_REASON:-unknown}"
    # A local security entry with no durable record holds, and this run writes
    # the missing record (issue #12765). This job restores no ledger or runtime
    # TSV today, so the writer finds no rows and posts nothing.
    if [ "${DET_SKIP_SECURITY_HOLD_REASON}" = "record_missing" ] && type _pr_security_hold_record_missing_post >/dev/null 2>&1; then
      _pr_security_hold_record_missing_post "${REPOSITORY}" "${PR_NUMBER}" >/dev/null 2>&1 || true
    fi
  fi
  [ "${DET_SKIP_SECURITY_HOLD_STATE}" != "clear" ]
}

deterministic_skip_head_ref_is_integration_pr()
{
  local deterministic_skip_pattern_match_rc
  if [ -n "${ORCH_INTEGRATION_BRANCH_PATTERN}" ]; then
    # Here-string, not a printf pipe: SIGPIPE + pipefail can read a match as no match (#11846).
    if grep -Eq -- "${ORCH_INTEGRATION_BRANCH_PATTERN}" <<<"${PR_HEAD_REF}"; then
      return 0
    else
      deterministic_skip_pattern_match_rc=$?
      if [ "${deterministic_skip_pattern_match_rc}" -gt 1 ]; then
        echo "::warning::ORCH_INTEGRATION_BRANCH_PATTERN is not a valid POSIX ERE (grep exit ${deterministic_skip_pattern_match_rc}); falling back to canonical '^orchestrator/project-([0-9]+)$' auto-merge suppressor for this run."
      fi
    fi
  else
    echo "::warning::ORCH_INTEGRATION_BRANCH_PATTERN is empty; falling back to canonical '^orchestrator/project-([0-9]+)$' auto-merge suppressor for this run."
  fi
  [[ "${PR_HEAD_REF}" =~ ^orchestrator/project-([0-9]+)$ ]]
}

# 1) Authorize auto-merge for the exact head evaluated by the gate.
# Merge-authorization labels are applied only after this succeeds, so
# a concurrent push cannot leave ai:ready-to-merge on an unreviewed head.
auto_merge_ready_labels_allowed="false"
auto_merge_summary="disabled by ENABLE_AUTO_MERGE"
if [ -z "${PR_HEAD_REF}" ]; then
  auto_merge_summary="REFUSED (gate-observed head ref unavailable)"
  echo "AUTOFIX_DET_SKIP_MERGE_BOUND pr=${PR_NUMBER} head_sha=${PR_HEAD_SHA:-unknown} action=refuse reason=head_ref_unavailable"
  echo "::warning::Gate-observed head ref is unavailable for PR #${PR_NUMBER}; refusing deterministic-skip merge authorization."
elif deterministic_skip_head_ref_is_integration_pr; then
  auto_merge_summary="SUPPRESSED (orchestrator integration PR head ref '${PR_HEAD_REF}'; orchestrator finalizes the merge)"
  echo "AUTOFIX_DET_SKIP_MERGE_BOUND pr=${PR_NUMBER} head_sha=${PR_HEAD_SHA:-unknown} action=refuse reason=orchestrator_integration_pr"
  echo "PR #${PR_NUMBER} is an orchestrator integration PR — auto-merge suppressed on the deterministic-skip path. finalize_integration_merge_if_needed owns the final merge after project completion."
elif [[ "${PR_HEAD_REF}" =~ ^auto/update-workflows-[0-9a-f]{12}(-r[2-5])?$ ]]; then
  # Consumer-updater PRs (#7004): only update_workflows.yml's verify job enables auto-merge.
  auto_merge_summary="SUPPRESSED (consumer-updater PR head ref '${PR_HEAD_REF}'; the update_workflows.yml verify job owns the merge)"
  echo "AUTOFIX_DET_SKIP_MERGE_BOUND pr=${PR_NUMBER} head_sha=${PR_HEAD_SHA:-unknown} action=refuse reason=updater_pr_verify_job_owns_merge"
elif deterministic_skip_security_hold_active; then
  # Issue #12765: no merge labels and no auto-merge while an unreachable
  # security finding holds the PR (or its state is unreadable).
  auto_merge_summary="REFUSED (unreachable security hold: ${DET_SKIP_SECURITY_HOLD_STATE}, reason ${DET_SKIP_SECURITY_HOLD_REASON})"
  echo "AUTOFIX_DET_SKIP_MERGE_BOUND pr=${PR_NUMBER} head_sha=${PR_HEAD_SHA:-unknown} action=refuse reason=unreachable_security_hold"
  echo "::warning::Deterministic-skip merge refused for PR #${PR_NUMBER}: a security finding on a file the review editor may not change holds the merge (state ${DET_SKIP_SECURITY_HOLD_STATE}, reason ${DET_SKIP_SECURITY_HOLD_REASON}). It ends when the follow-up is closed as completed and a full review of the current head no longer raises it."
elif deterministic_skip_must_fix_hold_active; then
  # Issue #12533: no merge labels and no auto-merge while a must-fix
  # follow-up routed to this PR's head branch is open (or unreadable).
  auto_merge_summary="REFUSED (must-fix follow-up issue #${DET_SKIP_MUST_FIX_HOLD_ISSUE} open, or its state could not be read)"
  echo "AUTOFIX_DET_SKIP_MERGE_BOUND pr=${PR_NUMBER} head_sha=${PR_HEAD_SHA:-unknown} action=refuse reason=unreachable_must_fix_hold"
  echo "::warning::Deterministic-skip merge refused for PR #${PR_NUMBER}: a must-fix review follow-up routed to its head branch is open (issue #${DET_SKIP_MUST_FIX_HOLD_ISSUE}; 0 = state unreadable). The merge continues once it closes."
elif [ "${ENABLE_AUTO_MERGE}" != "true" ]; then
  if deterministic_skip_head_is_current; then
    auto_merge_ready_labels_allowed="true"
    deterministic_skip_ensure_final_ci
  fi
  echo "Auto-merge disabled (ENABLE_AUTO_MERGE != true) — leaving PR for manual merge."
elif ! [[ "${PR_HEAD_SHA:-}" =~ ^[0-9a-f]{40}$ ]]; then
  auto_merge_summary="REFUSED (gate-observed head SHA unavailable or malformed)"
  echo "AUTOFIX_DET_SKIP_MERGE_BOUND pr=${PR_NUMBER} head_sha=${PR_HEAD_SHA:-unknown} action=refuse reason=head_sha_unavailable"
  echo "::warning::Gate-observed head SHA is unavailable or malformed for PR #${PR_NUMBER}. Failing closed: refusing deterministic-skip auto-merge enablement without a --match-head-commit guard."
# Here-string, not a printf pipe (#11846).
elif [ -n "${PR_HEAD_REF}" ] && <<<"${PR_HEAD_REF}" grep -Eq '^auto/forward-merge-stable-'; then
  # Mirror of the forward-merge-fallback handling in the codex-agent
  # "Enable auto-merge on PR" step. Defense in depth: a tiny
  # forward-merge fallback PR (e.g. one that just happens to fall
  # under AUTOFIX_SKIP_MAX_ADDITIONS / _DELETIONS) short-circuits
  # through this deterministic-skip-merge path before the codex-agent
  # path runs, so the same merge-commit auto-merge (or its opt-out)
  # must be applied here too — otherwise the `--squash --auto` tail
  # below would strip stable's ancestry. See the longer comment block
  # on this exact regex in the "Enable auto-merge on PR" step for the
  # full rationale (promote-main-to-stable.yml ancestry check,
  # "Create a merge commit" requirement, etc.).
  if [ "${FORWARD_MERGE_FALLBACK_AUTO_MERGE}" = "true" ]; then
    echo "Enabling auto-merge (merge commit) on forward-merge fallback PR #${PR_NUMBER} (head ref '${PR_HEAD_REF}')..."
    echo "AUTOFIX_DET_SKIP_MERGE_BOUND pr=${PR_NUMBER} head_sha=${PR_HEAD_SHA} action=merge_commit"
    if ! det_skip_merge_open_guard start; then
      # #10260: closed, draft or moved before the lease or a branch update.
      :
    elif ! PR_BASE_FRESHNESS_UNKNOWN_RETRY_DELAYS="${DET_SKIP_FRESHNESS_UNKNOWN_RETRY_DELAYS}" PR_BASE_SYNC_INLINE_CALLER=true _pr_base_fresh_for_merge "${PR_NUMBER}" "${PR_HEAD_SHA}" "" && ! { type _pr_base_sync_inline_merge >/dev/null 2>&1 && _pr_base_sync_inline_merge "${REPOSITORY}" "${PR_NUMBER}" "${PR_HEAD_SHA}" "${PR_BASE_SYNC_MERGE_SHA:-}" "${PR_BASE_FRESHNESS_BASE_REF:-${PR_BASE_REF:-}}" && PR_HEAD_SHA="${PR_BASE_SYNC_INLINE_HEAD}"; }; then
      if [ "${PR_BASE_FRESHNESS_OUTCOME:-}" = "overlap" ]; then
        auto_merge_summary="DEFERRED (base moved under this PR's files; branch update requested, the synchronize run re-validates)"
        echo "AUTOFIX_DET_SKIP_MERGE_BOUND pr=${PR_NUMBER} head_sha=${PR_HEAD_SHA} action=defer reason=base_moved_overlap"
      elif [ "${PR_BASE_FRESHNESS_OUTCOME:-}" = "lease_wait" ]; then
        auto_merge_summary="DEFERRED (waiting for the merge lease held by or queued for PR #${MERGE_LEASE_BLOCKER:-?}; the merge-train release re-dispatches this PR when the lease is granted)"
        echo "AUTOFIX_DET_SKIP_MERGE_BOUND pr=${PR_NUMBER} head_sha=${PR_HEAD_SHA} action=defer reason=merge_lease_wait"
      else
        auto_merge_summary="DEFERRED (base freshness could not be verified after retries; no branch update requested; stall recovery picks the PR up)"
        echo "AUTOFIX_DET_SKIP_MERGE_BOUND pr=${PR_NUMBER} head_sha=${PR_HEAD_SHA} action=defer reason=base_freshness_unknown"
      fi
    elif ! _pr_wait_for_required_checks "${PR_NUMBER}" "${PR_HEAD_SHA}" "${PR_BASE_REF:-}"; then
      auto_merge_summary="REFUSED (required check-runs ${PR_CHECKS_WAIT_OUTCOME:-unknown} on the gate-observed head)"
      echo "AUTOFIX_DET_SKIP_MERGE_BOUND pr=${PR_NUMBER} head_sha=${PR_HEAD_SHA} action=refuse reason=required_checks_${PR_CHECKS_WAIT_OUTCOME:-unknown}"
    elif ! det_skip_merge_open_guard pre_merge; then
      # #10260: one live read after the checks wait, before the post-wait
      # freshness/lease re-check and the merge call.
      :
    elif [ "${PR_CHECKS_WAIT_WAITED_S:-0}" -gt 0 ] 2>/dev/null && ! PR_BASE_FRESHNESS_UNKNOWN_RETRY_DELAYS="${DET_SKIP_FRESHNESS_UNKNOWN_RETRY_DELAYS}" _pr_base_fresh_for_merge "${PR_NUMBER}" "${PR_HEAD_SHA}" ""; then
      if [ "${PR_BASE_FRESHNESS_OUTCOME:-}" = "overlap" ]; then
        auto_merge_summary="DEFERRED (base moved during the checks wait; branch update requested)"
        echo "AUTOFIX_DET_SKIP_MERGE_BOUND pr=${PR_NUMBER} head_sha=${PR_HEAD_SHA} action=defer reason=base_moved_overlap"
      elif [ "${PR_BASE_FRESHNESS_OUTCOME:-}" = "lease_wait" ]; then
        auto_merge_summary="DEFERRED (waiting for the merge lease held by or queued for PR #${MERGE_LEASE_BLOCKER:-?}; the merge-train release re-dispatches this PR when the lease is granted)"
        echo "AUTOFIX_DET_SKIP_MERGE_BOUND pr=${PR_NUMBER} head_sha=${PR_HEAD_SHA} action=defer reason=merge_lease_wait"
      else
        auto_merge_summary="DEFERRED (base freshness could not be verified after retries; no branch update requested; stall recovery picks the PR up)"
        echo "AUTOFIX_DET_SKIP_MERGE_BOUND pr=${PR_NUMBER} head_sha=${PR_HEAD_SHA} action=defer reason=base_freshness_unknown"
      fi
    elif ! det_skip_followup_merge_guard; then
      auto_merge_summary="REFUSED (security follow-up guard: ${DET_SKIP_FOLLOWUP_GUARD_RESULT:-unavailable})"
    elif gh_retry gh pr merge "${PR_NUMBER}" --repo "${REPOSITORY}" --merge --auto --match-head-commit "${PR_HEAD_SHA}"; then
      auto_merge_ready_labels_allowed="true"
      auto_merge_summary="ENABLED (merge commit)"
      echo "Auto-merge (merge commit) enabled. PR will merge once all required checks pass, preserving stable's ancestry on main."
    else
      auto_merge_summary="FAILED to enable merge-commit auto-merge (see warnings above)"
      echo "::warning::Could not enable auto-merge (merge commit) on forward-merge fallback PR #${PR_NUMBER}. Check that 'Allow merge commits' and 'Allow auto-merge' are enabled in repo settings and branch protection is configured. The PR remains open for manual 'Create a merge commit'."
    fi
  else
    if deterministic_skip_head_is_current; then
      auto_merge_ready_labels_allowed="true"
      deterministic_skip_ensure_final_ci
    fi
    auto_merge_summary="SUPPRESSED (forward-merge fallback head ref '${PR_HEAD_REF}', FORWARD_MERGE_FALLBACK_AUTO_MERGE != 'true')"
    echo "PR #${PR_NUMBER} head ref '${PR_HEAD_REF}' matches forward-merge fallback pattern '^auto/forward-merge-stable-' and FORWARD_MERGE_FALLBACK_AUTO_MERGE != 'true' — auto-merge suppressed on the deterministic-skip path. Merge manually via 'Create a merge commit' (NOT squash/rebase) so stable's commits remain in main's ancestry; promote-main-to-stable.yml's pre-flight 'git merge-base --is-ancestor HEAD origin/main' check refuses otherwise."
  fi
else
  echo "Enabling auto-merge (squash) on PR #${PR_NUMBER}..."
  echo "AUTOFIX_DET_SKIP_MERGE_BOUND pr=${PR_NUMBER} head_sha=${PR_HEAD_SHA} action=squash"
  if ! det_skip_merge_open_guard start; then
    # #10260: closed, draft or moved before the lease or a branch update.
    :
  elif ! PR_BASE_FRESHNESS_UNKNOWN_RETRY_DELAYS="${DET_SKIP_FRESHNESS_UNKNOWN_RETRY_DELAYS}" PR_BASE_SYNC_INLINE_CALLER=true _pr_base_fresh_for_merge "${PR_NUMBER}" "${PR_HEAD_SHA}" "" && ! { type _pr_base_sync_inline_merge >/dev/null 2>&1 && _pr_base_sync_inline_merge "${REPOSITORY}" "${PR_NUMBER}" "${PR_HEAD_SHA}" "${PR_BASE_SYNC_MERGE_SHA:-}" "${PR_BASE_FRESHNESS_BASE_REF:-${PR_BASE_REF:-}}" && PR_HEAD_SHA="${PR_BASE_SYNC_INLINE_HEAD}"; }; then
    if [ "${PR_BASE_FRESHNESS_OUTCOME:-}" = "overlap" ]; then
      auto_merge_summary="DEFERRED (base moved under this PR's files; branch update requested, the synchronize run re-validates)"
      echo "AUTOFIX_DET_SKIP_MERGE_BOUND pr=${PR_NUMBER} head_sha=${PR_HEAD_SHA} action=defer reason=base_moved_overlap"
    elif [ "${PR_BASE_FRESHNESS_OUTCOME:-}" = "lease_wait" ]; then
      auto_merge_summary="DEFERRED (waiting for the merge lease held by or queued for PR #${MERGE_LEASE_BLOCKER:-?}; the merge-train release re-dispatches this PR when the lease is granted)"
      echo "AUTOFIX_DET_SKIP_MERGE_BOUND pr=${PR_NUMBER} head_sha=${PR_HEAD_SHA} action=defer reason=merge_lease_wait"
    else
      auto_merge_summary="DEFERRED (base freshness could not be verified after retries; no branch update requested; stall recovery picks the PR up)"
      echo "AUTOFIX_DET_SKIP_MERGE_BOUND pr=${PR_NUMBER} head_sha=${PR_HEAD_SHA} action=defer reason=base_freshness_unknown"
    fi
  elif ! _pr_wait_for_required_checks "${PR_NUMBER}" "${PR_HEAD_SHA}" "${PR_BASE_REF:-}"; then
    auto_merge_summary="REFUSED (required check-runs ${PR_CHECKS_WAIT_OUTCOME:-unknown} on the gate-observed head)"
    echo "AUTOFIX_DET_SKIP_MERGE_BOUND pr=${PR_NUMBER} head_sha=${PR_HEAD_SHA} action=refuse reason=required_checks_${PR_CHECKS_WAIT_OUTCOME:-unknown}"
  elif ! det_skip_merge_open_guard pre_merge; then
    # #10260: one live read after the checks wait, before the post-wait
    # freshness/lease re-check and the merge call.
    :
  elif [ "${PR_CHECKS_WAIT_WAITED_S:-0}" -gt 0 ] 2>/dev/null && ! PR_BASE_FRESHNESS_UNKNOWN_RETRY_DELAYS="${DET_SKIP_FRESHNESS_UNKNOWN_RETRY_DELAYS}" _pr_base_fresh_for_merge "${PR_NUMBER}" "${PR_HEAD_SHA}" ""; then
    if [ "${PR_BASE_FRESHNESS_OUTCOME:-}" = "overlap" ]; then
      auto_merge_summary="DEFERRED (base moved during the checks wait; branch update requested)"
      echo "AUTOFIX_DET_SKIP_MERGE_BOUND pr=${PR_NUMBER} head_sha=${PR_HEAD_SHA} action=defer reason=base_moved_overlap"
    elif [ "${PR_BASE_FRESHNESS_OUTCOME:-}" = "lease_wait" ]; then
      auto_merge_summary="DEFERRED (waiting for the merge lease held by or queued for PR #${MERGE_LEASE_BLOCKER:-?}; the merge-train release re-dispatches this PR when the lease is granted)"
      echo "AUTOFIX_DET_SKIP_MERGE_BOUND pr=${PR_NUMBER} head_sha=${PR_HEAD_SHA} action=defer reason=merge_lease_wait"
    else
      auto_merge_summary="DEFERRED (base freshness could not be verified after retries; no branch update requested; stall recovery picks the PR up)"
      echo "AUTOFIX_DET_SKIP_MERGE_BOUND pr=${PR_NUMBER} head_sha=${PR_HEAD_SHA} action=defer reason=base_freshness_unknown"
    fi
  elif ! det_skip_followup_merge_guard; then
    auto_merge_summary="REFUSED (security follow-up guard: ${DET_SKIP_FOLLOWUP_GUARD_RESULT:-unavailable})"
  elif gh_retry gh pr merge "${PR_NUMBER}" --repo "${REPOSITORY}" --squash --auto --match-head-commit "${PR_HEAD_SHA}"; then
    auto_merge_ready_labels_allowed="true"
    auto_merge_summary="ENABLED (squash)"
    echo "Auto-merge enabled. PR will merge once all required checks pass."
  else
    auto_merge_summary="FAILED to enable (see warnings above)"
    echo "::warning::Could not enable auto-merge on PR #${PR_NUMBER}. Check that 'Allow auto-merge' is enabled in repo settings and branch protection is configured."
  fi
fi

# A freshness-update head skipped the reviewers (#7084). When its CI
# failed, nothing else re-runs review/autofix on it (PR #7153), so
# mark the head and send the PR back to a normal review (Q103).
# #11599: a clean forward merge from stable (forward_merge_clean)
# skipped the reviewers the same way; the head-bound marker makes the
# re-dispatched gate reject it (final_ci_failed_on_head), so it gets
# the full review instead of skipping again.
if { [ "${DET_SKIP_REASON:-}" = "freshness_sync" ] || [ "${DET_SKIP_REASON:-}" = "forward_merge_clean" ]; } && [ "${PR_CHECKS_WAIT_OUTCOME:-}" = "failed" ]; then
  if [ "${freshness_helper_verified}" = "true" ] && [ -f .codex-freshness-src/scripts/review_freshness_ci_failed.sh ]; then
    bash .codex-freshness-src/scripts/review_freshness_ci_failed.sh || true
  else
    echo "::warning::review_freshness_ci_failed.sh unavailable or unverified; PR #${PR_NUMBER} keeps its failed CI until the next push."
  fi
fi

if [ "${auto_merge_ready_labels_allowed}" != "true" ]; then
  echo "Merge authorization was not established for the gate-observed head; skipping ai:review-skipped and ai:ready-to-merge labels."
  write_deterministic_skip_summary
  exit 0
fi

# 2) PR-side audit label. Color + description mirror the central
# catalog in scripts/label_helpers.sh so `ensure_label_exists`
# produces an identical label regardless of which job creates it
# first. This job intentionally does not load label_helpers.sh
# (avoids the heavyweight workflow-source checkout); the inline
# definitions must stay in lockstep with the catalog.
ensure_label_exists "ai:review-skipped" "${REPOSITORY}" "c2e0c6" "Reviewer panel + editor cycle skipped by deterministic gate (doc-only or under size threshold)"
if ! GH_RETRY_IDEMPOTENT=true gh_retry gh api -X POST "repos/${REPOSITORY}/issues/${PR_NUMBER}/labels" \
  -f "labels[]=ai:review-skipped" >/dev/null 2>&1; then
  echo "::warning::Failed to add ai:review-skipped label to PR #${PR_NUMBER}."
fi

# 3) Linked-issue resolution: GraphQL `closingIssuesReferences`
# ONLY. We deliberately do NOT fall back to the body/title regex
# used by post-merge-validate-dispatch and the codex-agent
# `Mark linked issues ready to merge` step, because the
# deterministic skip path runs on doc-only and tiny PRs whose
# body/title is the most likely place to contain incidental
# references like `issues/45` or `issue #99` (e.g. README
# examples), which would otherwise mislabel unrelated issues
# with `ai:ready-to-merge` and prematurely advance their
# orchestrator phase. Orchestrator-managed PRs always carry
# explicit closing keywords (`Fixes #N`) so GraphQL resolves
# them correctly; PRs whose linked issue depends on the regex
# heuristic will simply not advance their issue label on this
# path — they still pass through PR labeling + auto-merge,
# and the orchestrator stall cron picks up any lag.
linked_issue_query_failed="false"
if issue_numbers="$(gh_retry gh api graphql \
  -f owner="${REPOSITORY%/*}" \
  -f name="${REPOSITORY#*/}" \
  -F number="${PR_NUMBER}" \
  -f query='query($owner:String!, $name:String!, $number:Int!) { repository(owner:$owner, name:$name) { pullRequest(number:$number) { closingIssuesReferences(first: 50) { nodes { number } } } } }' \
  --jq '.data.repository.pullRequest.closingIssuesReferences.nodes // [] | map(.number) | .[]' \
  2>/dev/null)"; then
  :
else
  linked_issue_query_failed="true"
  issue_numbers=""
  echo "::warning::Unable to resolve closingIssuesReferences for PR #${PR_NUMBER} after retries; skipping linked-issue labeling because linked-issue state is unknown. PR will still be labeled ai:review-skipped and auto-merge will be enabled."
fi

if [ -n "${issue_numbers}" ]; then
  ensure_label_exists "ai:ready-to-merge" "${REPOSITORY}" "0e8a16" "PR review complete and ready to merge"
  while IFS= read -r issue_number; do
    [ -n "${issue_number}" ] || continue
    echo "Setting ai:ready-to-merge on issue #${issue_number}"
    if ! GH_RETRY_IDEMPOTENT=true gh_retry gh api -X POST "repos/${REPOSITORY}/issues/${issue_number}/labels" \
      -f "labels[]=ai:ready-to-merge" >/dev/null 2>&1; then
      echo "::warning::Failed to set ai:ready-to-merge on issue #${issue_number}."
    fi
  done <<< "${issue_numbers}"
elif [ "${linked_issue_query_failed}" != "true" ]; then
  echo "No linked issues found via closingIssuesReferences for PR #${PR_NUMBER} — skipping issue labeling. PR will still be labeled ai:review-skipped and auto-merge will be enabled."
fi

# 4) Workflow run summary
write_deterministic_skip_summary
