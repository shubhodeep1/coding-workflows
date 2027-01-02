#!/usr/bin/env bash
# Body of the "Evaluate review gate" step (id: evaluate) in the gate job of
# .github/workflows/review_autofix.yml, moved out of the workflow to keep it
# under GitHub's 512,000-byte workflow file limit (a larger file never
# starts runs). The step sources this file in its own shell, so the step's
# id:, env: and outputs stay in the workflow; edit those there.
# The gate job runs before support staging: this script is loaded only from
# the SHA-verified .codex-head-gate-src sparse checkout (pinned to
# review_support_sha), never from a PR-head copy or SUPPORT_SCRIPTS_DIR.
set -euo pipefail
# Signed job-token comments (run-volume plan item 15): route this script's
# gh comment calls through the shim even when no earlier step loaded it.
[ -z "${BASH_SOURCE[0]:-}" ] || AI_COMMENT_SIG_ACTIVATE_ONLY=1 source "$(dirname "${BASH_SOURCE[0]}")/gh_helpers.sh" >/dev/null 2>&1 || true

SHOULD_RUN="true"
POST_MERGE_DISPATCH="false"
SKIP_REASON=""
GATE_SKIP_RECORDED="false"
# The skip-AI marker counts only when intentional (issue #4985): in
# the PR title, or on a body line that holds nothing but the marker
# (up to 3 leading spaces) outside a ``` / ~~~ fenced block. A
# quoted, backticked or mid-sentence mention is reviewed. A fence
# opens on any line starting with 3+ backticks or tildes and closes
# only on a line of up to 3 spaces, then a run of the same
# character at least as long as the opener, then only blanks, so
# a ``` line inside a ```` fence stays inside it (issue #5377); an
# unclosed fence runs to the end of the body. Keep this
# program identical to review_autofix_sweep.yml's copy
# (tests/test_skip_ai_marker_rule.py runs both). It reads its
# whole input, so pipefail never sees a SIGPIPE from printf.
SKIP_AI_BODY_AWK='{ sub(/\r$/, "") } fl > 0 { if ($0 ~ /^ ? ? ?(```+|~~~+)[ \t]*$/) { r = $0; sub(/^ */, "", r); sub(/[ \t]*$/, "", r); if (substr(r, 1, 1) == fc && length(r) >= fl) fl = 0 } next } match($0, /^[ \t]*(```+|~~~+)/) { r = substr($0, RSTART, RLENGTH); sub(/^[ \t]*/, "", r); fc = substr(r, 1, 1); fl = length(r); next } /^ ? ? ?\[skip ai\][ \t]*$/ { found = 1 } END { exit found ? 0 : 1 }'
POST_MERGE_PR_TEXT_JSON='{"title":"","body":""}'
POST_MERGE_LINKED_ISSUES_JSON='[]'
POST_MERGE_VALIDATE_CONTEXT_DEFINITELY_EMPTY="false"
FORCE_FULL_REVIEW_TIER="false"

pr_state=""
pr_merged="false"
pr_head_ref=""
pr_base_ref=""
pr_head_repo=""
pr_auto_merge_enabled=""
pr_labels=""
pr_additions=""
pr_deletions=""
pr_changed_files=""
# Login of the PR's author, from the same PR read (generated chore skip).
pr_author_login=""
pr_mergeable=""
pr_mergeable_state=""
pr_head_sha_gate=""
pr_head_repo_gate=""
# Draft flag from the same PR read (#10489 activation-log fast path). Only
# the JSON literal false counts as not a draft; anything else stays "true".
# The PR-read filter keeps a boolean as is: jq's `//` would turn false into
# null and mark every PR as a draft.
pr_draft_gate="true"
review_checkout_sha=""
pr_base_ref_gate=""
# Base commit SHA from the same PR read; feeds the clean same-head skip and
# the gate output base_sha (#8952). Empty unless 40 lower-case hex.
pr_base_sha_gate=""
pr_base_retargeted="false"
pr_updated_at_gate=""
pr_title_cached="${PR_TITLE:-}"
pr_body_cached="${PR_BODY:-}"
# Issue #10031: when the PR read gives up on a GH_PAT primary rate limit
# (rc=75), leave a job-token marker comment so the orchestrator poller's
# run_review_gate_rate_limit_requeue_pass re-dispatches the review after the
# reset. The job token has its own rate budget, and signing is turned off for
# this post so the marker stays a plain github-actions comment (the poller
# trusts only that author). GET /rate_limit does not count against the limit.
# Fails open: the caller still logs AUTOFIX_GATE_PR_READ_FAILED and exits 1.
_gate_write_rate_limit_marker()
{
  local _rl_pr="${PR_NUMBER:-}" _rl_run="${GITHUB_RUN_ID:-}" _rl_head="${PR_HEAD_SHA:-}" _rl_now _rl_reset="" _rl_body
  [[ "${_rl_run}" =~ ^[1-9][0-9]*$ ]] || _rl_run="unknown"
  _rl_head="$(printf '%s' "${_rl_head}" | tr 'A-F' 'a-f')"
  [[ "${_rl_head}" =~ ^[0-9a-f]{40}$ ]] || _rl_head="unknown"
  if ! [[ "${_rl_pr}" =~ ^[1-9][0-9]*$ ]] || [ "${_rl_run}" = "unknown" ]; then
    echo "REVIEW_GATE_RATE_LIMIT_MARKER pr=${_rl_pr:-unknown} run=${_rl_run} outcome=skipped reason=invalid_input"
    return 0
  fi
  if [ -z "${AI_COMMENT_JOB_TOKEN:-}" ]; then
    echo "REVIEW_GATE_RATE_LIMIT_MARKER pr=${_rl_pr} run=${_rl_run} outcome=skipped reason=no_job_token"
    return 0
  fi
  _rl_now="$(date -u +%s)"
  _rl_reset="$(gh api rate_limit --jq '.resources.core.reset' 2>/dev/null || true)"
  if ! [[ "${_rl_reset}" =~ ^[1-9][0-9]{9}$ ]] || [ "${_rl_reset}" -gt $((_rl_now + 3900)) ]; then
    _rl_reset=$((_rl_now + 3600))
  fi
  _rl_body="The AI review gate could not read this pull request because the GitHub API rate limit was reached; the orchestrator poller re-dispatches the review after the limit resets.

<!-- ai:review-gate-rate-limited:v1 head=${_rl_head} reset=${_rl_reset} run=${_rl_run} -->"
  if AI_COMMENT_SIGNING_POST=false GH_TOKEN="${AI_COMMENT_JOB_TOKEN}" gh api -X POST "repos/${REPOSITORY}/issues/${_rl_pr}/comments" \
    -f body="${_rl_body}" >/dev/null 2>&1; then
    echo "REVIEW_GATE_RATE_LIMIT_MARKER pr=${_rl_pr} run=${_rl_run} head=${_rl_head} reset=${_rl_reset} outcome=written"
  else
    echo "REVIEW_GATE_RATE_LIMIT_MARKER pr=${_rl_pr} run=${_rl_run} head=${_rl_head} reset=${_rl_reset} outcome=write_failed"
  fi
  return 0
}
if [[ "${PR_NUMBER}" =~ ^[0-9]+$ ]]; then
  : # fall through to existing PR-API fetch below
elif [ "${FORCE_CLAUDE_BRANCH_REVIEW:-false}" = "true" ] && [ -n "${HEAD_REF_OVERRIDE:-}" ]; then
  # No-PR claude-branch review path: caller (push to claude/** with
  # no open PR — see internal-review.yml resolve job) supplied the
  # head ref directly. Treat as an open synthetic PR for gating
  # purposes and leave PR-shaped fields empty; downstream editor /
  # commit / auto-merge steps still require a real PR number and are
  # skipped by the no-PR review-only mode below.
  pr_head_ref="${HEAD_REF_OVERRIDE}"
  pr_state="open"
  echo "AUTOFIX_GATE_NO_PR_FALLBACK head_ref=${pr_head_ref} reason=force_claude_branch_review_push"
else
  SHOULD_RUN="false"
  SKIP_REASON="invalid_pr_number"
  echo "::warning::PR_NUMBER '${PR_NUMBER}' is not numeric; skipping review run."
fi
if [[ "${PR_NUMBER}" =~ ^[0-9]+$ ]]; then
  # CLAUDE.md §15: extend the existing PR fetch to also return
  # labels (force-review override check below), per-PR
  # additions/deletions totals (deterministic-skip size check), and
  # mergeable/mergeable_state (deterministic-skip conflict
  # suppression below), and changed_files (to verify the paginated
  # path list before either skip branch can run).
  source "${GH_API_RETRY_HELPERS:-/dev/null}" 2>/dev/null || true
  type gh_api_retry >/dev/null 2>&1 || gh_api_retry() { while [ "${1:-}" = --idempotent ] || [ "${1:-}" = --optional ]; do shift; done; gh api "$@"; }
  # Classified retry (issue #6634): a 404 keeps the pr_state_unknown
  # skip below; an exhausted transient error or a rate limit fails the
  # gate loudly instead of silently skipping the review. A permanent
  # error other than 404 (exit 2, e.g. a non-limit 403) fails too; the
  # helper's GH_API_RETRY stderr line carries the status.
  _pr_gate_rc=0
  _pr_gate_err="$(mktemp "${RUNNER_TEMP:-/tmp}/pr_gate_err.XXXXXX")"
  _pr_gate="$(gh_api_retry "repos/${REPOSITORY}/pulls/${PR_NUMBER}" \
    --jq '{state: (.state // ""), merged: (.merged // false), head_ref: (.head.ref // ""), base_ref: (.base.ref // ""), base_sha: (.base.sha // ""), head_repo: (.head.repo.full_name // ""), draft: (.draft | if type == "boolean" then . else null end), head_sha: (.head.sha // ""), auto_merge_enabled: (if has("auto_merge") then (.auto_merge != null) else null end), updated_at: (.updated_at // ""), labels: ((.labels // []) | map(.name)), additions: (.additions // 0), deletions: (.deletions // 0), changed_files: .changed_files, mergeable: (if (.mergeable == null) then "" else (.mergeable | tostring) end), mergeable_state: (.mergeable_state // ""), title: (.title // ""), body: (.body // ""), author: (.user.login // "")}' 2>"${_pr_gate_err}")" || _pr_gate_rc=$?
  cat "${_pr_gate_err}" >&2 2>/dev/null || true
  _pr_gate_not_found=false
  if grep -q 'GH_API_RETRY outcome=permanent .*status=404 ' "${_pr_gate_err}" 2>/dev/null; then _pr_gate_not_found=true; fi
  rm -f "${_pr_gate_err}"
  if [ "${_pr_gate_rc}" -eq 75 ] \
    || { [ "${_pr_gate_rc}" -eq 1 ] && declare -F _gh_api_classify >/dev/null; } \
    || { [ "${_pr_gate_rc}" -eq 2 ] && declare -F _gh_api_classify >/dev/null && [ "${_pr_gate_not_found}" != "true" ]; }; then
    if [ "${_pr_gate_rc}" -eq 75 ]; then
      _gate_write_rate_limit_marker || true
    fi
    echo "::error::AUTOFIX_GATE_PR_READ_FAILED pr=${PR_NUMBER} rc=${_pr_gate_rc}"
    exit 1
  fi
  if [ "${_pr_gate_rc}" -eq 0 ]; then
    pr_state="$(printf '%s' "${_pr_gate}" | jq -r '.state // ""' 2>/dev/null || echo "")"
    pr_merged="$(printf '%s' "${_pr_gate}" | jq -r 'if (.merged // false) then "true" else "false" end' 2>/dev/null || echo "false")"
    pr_head_ref="$(printf '%s' "${_pr_gate}" | jq -r '.head_ref // ""' 2>/dev/null || echo "")"
    pr_base_ref="$(printf '%s' "${_pr_gate}" | jq -r '.base_ref // ""' 2>/dev/null || echo "")"
    pr_head_repo="$(printf '%s' "${_pr_gate}" | jq -r '.head_repo // ""' 2>/dev/null || echo "")"
    pr_head_sha_gate="$(printf '%s' "${_pr_gate}" | jq -r '.head_sha // ""' 2>/dev/null || echo "")"
    pr_auto_merge_enabled="$(printf '%s' "${_pr_gate}" | jq -r 'if .auto_merge_enabled == null then "" else (.auto_merge_enabled | tostring) end' 2>/dev/null || echo "")"
    pr_head_repo_gate="${pr_head_repo}"
    pr_draft_gate="$(printf '%s' "${_pr_gate}" | jq -r 'if .draft == false then "false" else "true" end' 2>/dev/null || echo "true")"
    pr_base_ref_gate="$(printf '%s' "${_pr_gate}" | jq -r '.base_ref // ""' 2>/dev/null || echo "")"
    pr_base_sha_gate="$(printf '%s' "${_pr_gate}" | jq -r '.base_sha // ""' 2>/dev/null | tr 'A-F' 'a-f' || echo "")"
    [[ "${pr_base_sha_gate}" =~ ^[0-9a-f]{40}$ ]] || pr_base_sha_gate=""
    pr_updated_at_gate="$(printf '%s' "${_pr_gate}" | jq -r '.updated_at // ""' 2>/dev/null || echo "")"
    pr_labels="$(printf '%s' "${_pr_gate}" | jq -r '(.labels // []) | join(",")' 2>/dev/null || echo "")"
    pr_additions="$(printf '%s' "${_pr_gate}" | jq -r '.additions // 0' 2>/dev/null || echo "")"
    pr_deletions="$(printf '%s' "${_pr_gate}" | jq -r '.deletions // 0' 2>/dev/null || echo "")"
    pr_changed_files="$(printf '%s' "${_pr_gate}" | jq -r '.changed_files | if type == "number" and . == floor then tostring else "" end' 2>/dev/null || echo "")"
    pr_author_login="$(printf '%s' "${_pr_gate}" | jq -r '.author // ""' 2>/dev/null || echo "")"
    pr_mergeable="$(printf '%s' "${_pr_gate}" | jq -r '.mergeable // ""' 2>/dev/null || echo "")"
    pr_mergeable_state="$(printf '%s' "${_pr_gate}" | jq -r '.mergeable_state // ""' 2>/dev/null || echo "")"
    if [ -z "$(printf '%s' "${pr_title_cached}" | tr -d '[:space:]')" ]; then
      pr_title_cached="$(printf '%s' "${_pr_gate}" | jq -r '.title // ""' 2>/dev/null || echo "")"
    fi
    if [ -z "$(printf '%s' "${pr_body_cached}" | tr -d '[:space:]')" ]; then
      pr_body_cached="$(printf '%s' "${_pr_gate}" | jq -r '.body // ""' 2>/dev/null || echo "")"
    fi
    # Withdraw an enrolled head before the rest of gate evaluation,
    # reusing this PR read rather than fetching the PR a second time.
    if [ "${HEAD_GATE_HELPER_VERIFIED:-false}" = "true" ] && [ "${EVENT_NAME}" = "pull_request" ] \
      && { [ "${EVENT_ACTION}" = "opened" ] || [ "${EVENT_ACTION}" = "synchronize" ]; }; then
      PR_EVENT_HEAD_SHA="${PR_HEAD_SHA:-}" GATE_HEAD_SHA="${pr_head_sha_gate}" \
        GATE_AUTO_MERGE_ENABLED="${pr_auto_merge_enabled}" DETERMINISTIC_SKIP=false \
        bash .codex-head-gate-src/scripts/review_head_gate.sh gate
      echo "HEAD_GATE_EARLY_DONE=true" >> "${GITHUB_ENV}"
    fi
  fi
fi

# Port P6: retarget an open stacked PR whose base already merged
# (scripts/retarget_merged_base.sh; no API call when the base is the
# default branch, fail-open otherwise).
if [ "${RETARGET_HELPER_VERIFIED:-false}" = "true" ] && [ "${pr_state}" = "open" ] \
  && [[ "${PR_NUMBER}" =~ ^[0-9]+$ ]] && [ -n "${pr_base_ref_gate}" ] && [ -n "${RETARGET_DEFAULT_BRANCH:-}" ]; then
  retargeted_base="$(bash .codex-retarget-src/scripts/retarget_merged_base.sh pr "${REPOSITORY}" "${PR_NUMBER}" "${pr_base_ref_gate}" "${RETARGET_DEFAULT_BRANCH}")" || retargeted_base=""
  if [ -n "${retargeted_base}" ] && [ "${retargeted_base}" != "${pr_base_ref_gate}" ]; then
    pr_base_ref_gate="${retargeted_base}"
    pr_base_retargeted="true"
    # The head is unchanged, but the old-base mergeability and diff
    # no longer authorize any same-head or deterministic skip.
    pr_mergeable=""
    pr_mergeable_state=""
    pr_base_sha_gate=""
  fi
fi

if [[ "${PR_NUMBER}" =~ ^[0-9]+$ ]] && [ -z "${pr_state}" ]; then
  SHOULD_RUN="false"
  SKIP_REASON="pr_state_unknown"
  echo "::warning::Unable to determine PR state for #${PR_NUMBER}; skipping review run."
elif [ "${pr_state}" = "closed" ]; then
  SHOULD_RUN="false"
  SKIP_REASON="pr_closed"
  if [ "${pr_merged}" = "true" ]; then
    POST_MERGE_DISPATCH="true"
  fi
elif [ "${PR_IS_DRAFT}" = "true" ] || [ "${PR_SKIP_AI}" = "true" ]; then
  SHOULD_RUN="false"
  SKIP_REASON="draft_or_skip_ai"
elif [[ "${PR_TITLE}" == *"[skip ai]"* ]] \
  || printf '%s\n' "${PR_BODY}" | awk "${SKIP_AI_BODY_AWK}"; then
  SHOULD_RUN="false"
  SKIP_REASON="skip_ai_marker"
fi

# A PR checkout must never fall back to the dispatching commit. The
# authenticated PR response is also the only source of the SHA for
# workflow_dispatch / workflow_call; fork heads are not safe to run
# beside review-job credentials, including in deterministic skip.
if [[ "${PR_NUMBER}" =~ ^[0-9]+$ ]] && [ "${pr_state}" = "open" ]; then
  if [ "${pr_head_repo_gate}" = "${REPOSITORY}" ] && [[ "${pr_head_sha_gate}" =~ ^[0-9a-f]{40}$ ]]; then
    review_checkout_sha="${pr_head_sha_gate}"
  else
    SHOULD_RUN="false"
    SKIP_REASON="review_checkout_unverified"
    echo "::warning::PR #${PR_NUMBER} head repo or SHA is unverified; skipping review and deterministic merge."
  fi
fi

# Issue #12620: do not start a review on a project's final pull request while
# runtime validation of the same integration branch runs. Any push from the
# review loop (or the conflict resolver it routes) moves the head, and the
# poller then discards the pass (VALIDATION_HEAD_BINDING outcome=moved) and
# validates again, about 75 minutes each time. Applies only to an open,
# same-repo PR whose head matches ORCH_INTEGRATION_BRANCH_PATTERN and ends in
# -<tracking issue>; any other head returns 1 with no log and no API call.
# Returns 0 (skip the review) only when tracking issue <n> carries
# ai:validating AND a validate run marked [tracking:<n>] is queued or running
# and younger than 6 h (the hosted-job limit, so a wedged run cannot freeze
# reviews forever). Every unreadable answer reviews as today (fail open).
# The skip writes no comment, label or status: the PR keeps the review state
# it had, and the review sweep / poller stall recovery starts the review
# again after validation ends. Switch: VALIDATION_HEAD_FREEZE_ENABLED
# (default true; false restores today's behaviour).
# Logs: VALIDATION_HEAD_FREEZE side=review tracking=<n> outcome=<hold|proceed>
#   reason=<disabled|post_sync_test_repair|force_rb_judge|labels_unreadable|
#   not_validating|validation_running|no_live_run|runs_unreadable>
# §14 audit: the gate's PR read carries the PR's labels, not the tracking
# issue's; the marker-comment and /files reads carry neither the tracking
# issue's labels nor validate-run state. So this makes 1-3 new single-attempt
# reads (issue labels, then the validate workflow listing and the
# internal-validate.yml fallback, the same pair the poller's
# validation_runs_listing_cached reads), only for integration heads.
gate_validation_head_freeze()
{
  local vhf_pattern="${ORCH_INTEGRATION_BRANCH_PATTERN:-^orchestrator/project-}"
  local vhf_n="" vhf_labels="" vhf_wf="" vhf_body="" vhf_live="" vhf_parsed=0 vhf_now
  local vhf_wf_primary="${VALIDATE_WORKFLOW_NAME:-ai-validate.yml}"
  local -a vhf_wfs=()
  [[ "${PR_NUMBER:-}" =~ ^[0-9]+$ ]] || return 1
  [ "${pr_state}" = "open" ] || return 1
  [ "${SHOULD_RUN}" = "true" ] || return 1
  { [ -n "${pr_head_repo_gate}" ] && [ "${pr_head_repo_gate}" = "${REPOSITORY:-}" ]; } || return 1
  [[ "${pr_head_ref}" =~ ${vhf_pattern} ]] || return 1
  [[ "${pr_head_ref}" =~ -([1-9][0-9]{0,9})$ ]] || return 1
  vhf_n="${BASH_REMATCH[1]}"
  if [ "${VALIDATION_HEAD_FREEZE_ENABLED:-true}" = "false" ]; then
    echo "VALIDATION_HEAD_FREEZE side=review tracking=${vhf_n} outcome=proceed reason=disabled"
    return 1
  fi
  # The poller dispatches the post-sync test repair once per head
  # (integration_test_repair_sha) and the rb judge on its own schedule, often
  # in the same tick as validation: skipping either would lose it (same
  # exemption as the clean-same-head precheck). A push from it is still never
  # credited (VALIDATION_HEAD_BINDING).
  if [ "${POST_SYNC_TEST_REPAIR:-false}" = "true" ]; then
    echo "VALIDATION_HEAD_FREEZE side=review tracking=${vhf_n} outcome=proceed reason=post_sync_test_repair"
    return 1
  fi
  if [ "${FORCE_RB_JUDGE:-false}" = "true" ]; then
    echo "VALIDATION_HEAD_FREEZE side=review tracking=${vhf_n} outcome=proceed reason=force_rb_judge"
    return 1
  fi
  if ! vhf_labels="$(gh api "repos/${REPOSITORY}/issues/${vhf_n}" --jq '[.labels[]?.name | strings] | join(",")' 2>/dev/null)"; then
    echo "VALIDATION_HEAD_FREEZE side=review tracking=${vhf_n} outcome=proceed reason=labels_unreadable"
    return 1
  fi
  case ",${vhf_labels}," in
    *",ai:validating,"*) ;;
    *)
      echo "VALIDATION_HEAD_FREEZE side=review tracking=${vhf_n} outcome=proceed reason=not_validating"
      return 1
      ;;
  esac
  [[ "${vhf_wf_primary}" =~ ^[A-Za-z0-9._-]+\.ya?ml$ ]] || vhf_wf_primary="ai-validate.yml"
  vhf_wfs=("${vhf_wf_primary}")
  [ "${vhf_wf_primary}" = "internal-validate.yml" ] || vhf_wfs+=("internal-validate.yml")
  vhf_now="$(date -u +%s)"
  for vhf_wf in "${vhf_wfs[@]}"; do
    # A 404 (the workflow does not exist here) is unreadable for that
    # workflow only.
    vhf_body="$(gh api "repos/${REPOSITORY}/actions/workflows/${vhf_wf}/runs?per_page=100" 2>/dev/null)" || continue
    vhf_live="$(printf '%s' "${vhf_body}" | jq -r --arg marker "[tracking:${vhf_n}]" --argjson now "${vhf_now}" '
      if (.workflow_runs | type) != "array" then "unparsed" else
        [.workflow_runs[] | objects
          | select((.status // "") | tostring | IN("queued", "in_progress", "waiting", "requested", "pending"))
          | select((.display_title // "") | tostring | contains($marker))
          | select(((.created_at // "") | tostring | (try (sub("\\.[0-9]+Z$"; "Z") | fromdateiso8601) catch null)) as $c
              | $c != null and ($now - $c) < 21600)]
        | length | tostring
      end' 2>/dev/null || echo "unparsed")"
    case "${vhf_live}" in
      ''|*[!0-9]*) continue ;;
    esac
    vhf_parsed=$((vhf_parsed + 1))
    if [ "${vhf_live}" -gt 0 ]; then
      echo "VALIDATION_HEAD_FREEZE side=review tracking=${vhf_n} outcome=hold reason=validation_running"
      return 0
    fi
  done
  if [ "${vhf_parsed}" -gt 0 ]; then
    echo "VALIDATION_HEAD_FREEZE side=review tracking=${vhf_n} outcome=proceed reason=no_live_run"
  else
    echo "VALIDATION_HEAD_FREEZE side=review tracking=${vhf_n} outcome=proceed reason=runs_unreadable"
  fi
  return 1
}
if gate_validation_head_freeze; then
  SHOULD_RUN="false"
  SKIP_REASON="validation_head_freeze"
fi

# post-merge-validate-dispatch runs in a separate job and cannot
# read the codex-agent runtime files. Hand off compact caches via
# gate outputs so the merged-PR path can reuse the already fetched
# PR text and linked-issue labels before any live fallback.
if [ "${POST_MERGE_DISPATCH}" = "true" ] && [[ "${PR_NUMBER}" =~ ^[0-9]+$ ]]; then
  post_merge_linked_issues_cache_known="false"
  POST_MERGE_PR_TEXT_JSON="$(jq -cn --arg title "${pr_title_cached}" --arg body "${pr_body_cached}" '{title: $title, body: $body}')"
  if _post_merge_linked="$(gh api graphql \
    -f owner="${REPOSITORY%/*}" \
    -f name="${REPOSITORY#*/}" \
    -F number="${PR_NUMBER}" \
    -f query='query($owner:String!, $name:String!, $number:Int!) { repository(owner:$owner, name:$name) { pullRequest(number:$number) { closingIssuesReferences(first: 50) { nodes { number labels(first: 100) { nodes { name } } } } } } }' \
    --jq '.data.repository.pullRequest.closingIssuesReferences.nodes // [] | map({number: .number, labels: ((.labels.nodes // []) | map(.name))})' \
    2>/dev/null)"; then
    POST_MERGE_LINKED_ISSUES_JSON="$(printf '%s' "${_post_merge_linked}" | jq -c '.' 2>/dev/null || echo '[]')"
    post_merge_linked_issues_cache_known="true"
  else
    echo "::warning::Failed to cache linked issue labels for merged PR #${PR_NUMBER}; post-merge validation will fall back to live lookups."
  fi
  if [ "${post_merge_linked_issues_cache_known}" = "true" ] \
    && [ "${POST_MERGE_LINKED_ISSUES_JSON}" = "[]" ] \
    && [ -z "$(printf '%s%s' "${pr_title_cached}" "${pr_body_cached}" | tr -d '[:space:]')" ]; then
    POST_MERGE_VALIDATE_CONTEXT_DEFINITELY_EMPTY="true"
  fi
fi

# No-PR claude-branch reviewer-comment mode:
# Pushes to claude/** with no open PR have no PR thread to update
# and no PR number for the editor / commit / auto-merge loop. Keep
# that synthetic no-PR route as reviewer-comment-only, but do NOT
# special-case PR-backed claude/** branches here. Once a claude/**
# branch has a PR, it takes the normal PR review path.
CLAUDE_BRANCH_REVIEW="false"
if [ "${SHOULD_RUN}" = "true" ] \
  && [ "${FORCE_CLAUDE_BRANCH_REVIEW:-false}" = "true" ] \
  && [ -z "${PR_NUMBER:-}" ] \
  && [ -n "${pr_head_ref}" ]; then
  case "${pr_head_ref}" in
    claude/*)
      CLAUDE_BRANCH_REVIEW="true"
      echo "AUTOFIX_GATE_CLAUDE_BRANCH_REVIEW_NO_PR pr=${PR_NUMBER:-none} head_ref=${pr_head_ref} — running reviewer panel + commit-comment path because no PR exists."
      ;;
  esac
fi

# Self-triggered autofix skip:
# When a pull_request.synchronize event was fired by the autofix's
# own [ai-autofix] commit push (GitHub-attributed .author.login or
# .committer.login equals AUTOFIX_BOT_LOGIN, default "codex"), the
# follow-up "verification" run re-executes the full reviewer panel + editor
# pass on the tree that was just committed. In the common case
# every reviewer finding has already been applied or classified in
# the preceding fix run, so this pass returns Change status:
# not-edited and contributes no new work — it is pure cost
# (~7 LLM calls per follow-up run). Skipping it cuts ~50% of
# autofix LLM spend per fix cycle.
#
# Safety boundary:
#   * Only synchronize events are eligible. workflow_dispatch (the
#     post-commit fallback, EDITOR_CHANGES_LOST re-dispatch,
#     orchestrator conflict-dispatch in _dispatch_review_for_conflicts,
#     and manual re-runs) always runs.
#   * pull_request.opened / reopened / ready_for_review always run.
#   * Only the [ai-autofix] prefix is skipped; [ai-merge-resolve]
#     commits still run the verification pass so post-resolution
#     reviewer coverage is preserved (conflict-resolved code is
#     higher-risk than a vanilla autofix edit).
#   * Identity guard is based on GitHub-attributed identity:
#     .author.login or .committer.login on the commit API response
#     must equal AUTOFIX_BOT_LOGIN (default "codex"). These fields
#     are resolved server-side by GitHub from the push credentials
#     and are NOT user-controlled — unlike .commit.author.email,
#     which is spoofable. If both logins are empty (e.g. an
#     unauthenticated mirror push or a commit whose author email
#     is not linked to any GitHub account), the gate fails open
#     and runs review normally.
#
# Safety net:
#   If a [ai-autofix] commit is incomplete or regresses the tree,
#   the orchestrator stall cron (internal-orchestrate-poll.yml
#   every 30 min) re-kicks autofix via workflow_dispatch, which
#   bypasses this skip. Worst-case window: ~30 min.
#
# Opt-IN to the synchronize-self-skip: set repository variable
# AUTOFIX_SKIP_SELF_TRIGGERED=true. Default is now `false` so that
# autofix runs continuously on every push (including its own
# [ai-autofix] verification reruns), matching the new
# `internal-review-autofix-sweep` cron behaviour. Flip the var to
# `true` to restore the prior LLM-cost-saving skip.
# Override bot login: set repository variable AUTOFIX_BOT_LOGIN.
if [ "${SHOULD_RUN}" = "true" ] \
  && [ "${EVENT_NAME}" = "pull_request" ] \
  && [ "${EVENT_ACTION}" = "synchronize" ] \
  && [ "${AUTOFIX_SKIP_SELF_TRIGGERED:-false}" = "true" ] \
  && [ -n "${PR_HEAD_SHA}" ]; then
  head_meta=""
  if ! head_meta="$(gh api "repos/${REPOSITORY}/commits/${PR_HEAD_SHA}" \
    --jq '[(.commit.message // "" | split("\n")[0]), (.author.login // ""), (.committer.login // "")] | @tsv' \
    2>/dev/null)"; then
    # Fail open — API error falls through to normal run so the
    # cycle is never silently broken.
    echo "AUTOFIX_GATE_SKIP_QUERY_FAILED pr=${PR_NUMBER:-?} head_sha=${PR_HEAD_SHA} reason=api_error"
    head_meta=""
  fi
  if [ -n "${head_meta}" ]; then
    head_msg_line="$(printf '%s' "${head_meta}" | cut -f1)"
    head_author_login="$(printf '%s' "${head_meta}" | cut -f2)"
    head_committer_login="$(printf '%s' "${head_meta}" | cut -f3)"
    bot_login="${AUTOFIX_BOT_LOGIN:-codex}"
    case "${head_msg_line}" in
      "[ai-autofix]"*)
        if [ -n "${bot_login}" ] \
          && { [ "${head_author_login,,}" = "${bot_login,,}" ] \
            || [ "${head_committer_login,,}" = "${bot_login,,}" ]; }; then
          SHOULD_RUN="false"
          SKIP_REASON="self_triggered_autofix"
          GATE_SKIP_RECORDED="true"
          echo "AUTOFIX_GATE_SKIP reason=self_triggered_autofix pr=${PR_NUMBER} head_sha=${PR_HEAD_SHA} head_prefix=[ai-autofix] author_login=${head_author_login} committer_login=${head_committer_login} bot_login=${bot_login}"
        else
          echo "AUTOFIX_GATE_NO_SKIP_IDENTITY pr=${PR_NUMBER} head_sha=${PR_HEAD_SHA} head_prefix=[ai-autofix] author_login=${head_author_login} committer_login=${head_committer_login} bot_login=${bot_login}"
        fi
        ;;
    esac
  fi
fi

# ----- PR comments shared by the terminal same-head skip and the
# identical-failure fingerprint cap (CLAUDE.md §15) -----
# Both checks authenticate workflow-owned PR-comment markers against
# the login GH_PAT posts as, and both read the PR's issue comments.
# gate_fetch_marker_comments issues the `gh api user` lookup and the
# paginated comments call at most once per gate evaluation, on first
# use, so enabling both checks still costs one comments call. The
# file keeps only the comments either parser reads: the
# REVIEW_AUTOFIX_PARTIAL_V1 markers (verbatim), and the failure /
# cap markers, failure comment texts and editor summaries the cap
# scan reads (other bodies clipped to their first and last 2000
# characters; both markers sit at the ends of their comments), plus
# the review-autofix-clean:v1 editor summaries and the
# ai:final-ci-failed:v1 hand-back comments (scripts/review_final_ci_failed.sh,
# posted by github-actions[bot]; both same-head skips read them), and the
# ai:final-ci-repair:v1 markers (the final-CI repair caps), and the
# ai:merge-resolve markers (the resolution-only review), and the
# ai:stall-retrigger-review:v1 markers (posted by the orchestrator's stall
# recovery retrigger_review with the GH_PAT login; the terminal same-head
# skip reads them, issue #11457), and the ai:security-hold-dispatch:v1
# markers (posted by scripts/review_security_hold_sweep.py; both same-head
# skips read them, issue #12765). Every other non-Bot
# comment is kept as a slim activity record ({id, author_login,
# author_type, author_association, created_at, body: "",
# activity_only: true}, no body text) in the same call and in the
# same order, for the clean same-head skip (#8952); every marker
# reader keys on body text, so an empty body matches none of them.
# gate_marker_fetch_state: pending | ok | marker_author_unavailable
# | api_error.
gate_marker_fetch_state="pending"
gate_marker_author_login=""
gate_marker_comments_file="${RUNNER_TEMP:-/tmp}/review_gate_marker_comments.json"
gate_fetch_marker_comments()
{
  if [ "${gate_marker_fetch_state}" != "pending" ]; then
    return 0
  fi
  # The existing PR and comments calls do not expose the identity
  # authenticated by GH_PAT, so this lookup cannot be merged into
  # either response. Resolve it once for this gate evaluation.
  if ! gate_marker_author_login="$(gh api user --jq '.login // ""' 2>/dev/null)"; then
    gate_marker_author_login=""
  fi
  if [ -z "${gate_marker_author_login}" ]; then
    gate_marker_fetch_state="marker_author_unavailable"
    return 0
  fi
  # $b is a jq variable, not a shell expansion.
  # shellcheck disable=SC2016
  if gh api --paginate -X GET "repos/${REPOSITORY}/issues/${PR_NUMBER}/comments" \
    -f per_page=100 \
    --jq '[.[] | (.body // "") as $b | ((select(($b | contains("<!-- REVIEW_AUTOFIX_PARTIAL_V1 -->")) or ($b | contains("<!-- ai:stall-retrigger-review:v1 ")) or ($b | contains("review-autofix-failure")) or ($b | contains("AI review/autofix")) or ($b | contains("AI autofix editor summary")) or ($b | contains("Editor changes lost")) or ($b | contains("Editor no-op suspicious")) or ($b | contains("<!-- ai:claude-fixer-review-skipped:")) or ($b | contains("<!-- ai:merge-base-sync:v1 ")) or ($b | contains("<!-- ai:merge-resolve ")) or ($b | contains("<!-- ai:security-hold-dispatch:v1 ")) or ($b | contains("<!-- review-autofix-clean:v1 ")) or ($b | contains("<!-- ai:single-issue-security-pass:v1 ")) or ($b | contains("<!-- ai:freshness-ci-failed:v1 ")) or ($b | contains("<!-- ai:final-ci-failed:v1 ")) or ($b | contains("<!-- ai:final-ci-repair:v1 ")) or ($b | contains("<!-- ai:final-ci-repair-request:v1 "))) | {id: .id, author_login: (.user.login // ""), author_type: (.user.type // ""), author_association: (.author_association // ""), created_at: (.created_at // ""), body: (if (($b | contains("<!-- REVIEW_AUTOFIX_PARTIAL_V1 -->")) or (($b | length) <= 4000)) then $b else ($b[0:2000] + "\n[... clipped ...]\n" + $b[-2000:]) end)}) // (select((.user.type // "") != "Bot") | {id: .id, author_login: (.user.login // ""), author_type: (.user.type // ""), author_association: (.author_association // ""), created_at: (.created_at // ""), body: "", activity_only: true}))]' \
    2>/dev/null | jq -c -s 'add // []' > "${gate_marker_comments_file}" 2>/dev/null \
    && [ -s "${gate_marker_comments_file}" ]; then
    gate_marker_fetch_state="ok"
  else
    gate_marker_fetch_state="api_error"
  fi
}

# ----- Terminal same-head re-arm reason (issue #12039) -----
# gate_terminal_rearm_reason FORCE TERMINAL FINAL_CI_FAILED STALL_RETRIGGER [SECURITY_HOLD_RESUME]
# prints the reason a terminal head is let through for one more review, or
# nothing: force_review when the force-review override fired (the gate never
# reads comments on that path, so the restore step checks the cached state),
# else final_ci_failed, else stall_retrigger, else security_hold_resume
# (issue #12765) when the marker parser did not report the head terminal. Same order as terminal_no_skip_reason below. The
# value leaves the gate as terminal_rearm_reason, so the "Restore same-head
# partial resume state" step starts a fresh round instead of restoring the
# cached terminal state.
gate_terminal_rearm_reason()
{
  if [ "${1:-}" = "true" ]; then
    printf '%s' "force_review"
  elif [ "${2:-}" != "true" ] && [ "${3:-}" = "true" ]; then
    printf '%s' "final_ci_failed"
  elif [ "${2:-}" != "true" ] && [ "${4:-}" = "true" ]; then
    printf '%s' "stall_retrigger"
  elif [ "${2:-}" != "true" ] && [ "${5:-}" = "true" ]; then
    printf '%s' "security_hold_resume"
  fi
  return 0
}
TERMINAL_REARM_REASON=""

# ----- Null mergeable re-read (issue #12223) -----
# Right after the base branch moves GitHub answers mergeable=null while it
# recomputes the value, and both same-head skips below treat that like a
# conflict (run 52004563729: mergeable=unknown mergeable_state=unknown), so a
# clean, unchanged head got a full paid review after almost every merge.
# When the first read returned null, read the PR again up to two more times,
# 5 seconds apart, before the same-head checks. A known `false` or a `dirty`
# state is never retried, a retargeted base keeps its deliberately cleared
# value, and the answer is used only while the head and base SHAs still
# match the first read. A failed read, a moved head/base or a value still
# null after the second re-read keeps today's mergeable_not_true answer.
# Runs only when one same-head check could still use the value (the clean
# skip's or the terminal skip's prechecks), so AUTOFIX_SKIP_CLEAN_SAME_HEAD=
# false on a non-dispatch event also turns this re-read off.
# Logs one AUTOFIX_GATE_MERGEABLE_RETRY line per re-read sequence.
# Cost (CLAUDE.md §14): the first GET /pulls/{n} above is the read that
# returned null; at most two more reads of the same endpoint, only then.
# Every variable below carries a `:-` default: tests run this block with
# `set -u` on its own (tests/test_skip_ai_marker_rule.py).
if [ "${SHOULD_RUN:-}" = "true" ] && [[ "${PR_NUMBER:-}" =~ ^[0-9]+$ ]] && [ "${pr_state:-}" = "open" ] \
  && [ -z "${pr_mergeable:-}" ] && [ "${pr_mergeable_state:-}" != "dirty" ] \
  && [ "${pr_base_retargeted:-}" != "true" ] \
  && [[ "${pr_head_sha_gate:-}" =~ ^[0-9a-f]{40}$ ]] && [[ "${pr_base_sha_gate:-}" =~ ^[0-9a-f]{40}$ ]]; then
  gate_mergeable_retry_useful="false"
  if [ "${AUTOFIX_SKIP_CLEAN_SAME_HEAD:-true}" != "false" ] && [ "${FORCE_RB_JUDGE:-false}" != "true" ] \
    && [ "${POST_SYNC_TEST_REPAIR:-false}" != "true" ] \
    && ! { [ "${EVENT_NAME:-}" = "pull_request" ] && [ "${EVENT_ACTION:-}" = "reopened" ]; } \
    && ! { [ "${EVENT_NAME:-}" = "pull_request" ] && [ "${EVENT_ACTION:-}" = "synchronize" ]; } \
    && ! { [ "${EVENT_NAME:-}" = "pull_request" ] && [ "${EVENT_ACTION:-}" = "opened" ]; }; then
    # A synchronize event brings a new head and an opened PR has no
    # comments yet, so neither has a clean marker for its head and the
    # re-read could not lead to a skip there (CLAUDE.md §14). This
    # assumes a first delivery: a manual re-run of an earlier `opened`
    # or `synchronize` run keeps that action, so on that rare path a
    # null value keeps today's mergeable_not_true answer and the review
    # runs (fail open toward review, as before issue #12223).
    gate_mergeable_retry_useful="true"
  elif [ "${EVENT_NAME:-}" = "workflow_dispatch" ] && [ "${AUTOFIX_SKIP_TERMINAL_SAME_HEAD:-true}" != "false" ] \
    && [ "${FORCE_RB_JUDGE:-false}" != "true" ]; then
    gate_mergeable_retry_useful="true"
  fi
  if [ "${gate_mergeable_retry_useful}" = "true" ]; then
    gate_mergeable_retry_reads=0
    gate_mergeable_retry_outcome="still_unknown"
    while [ "${gate_mergeable_retry_reads}" -lt 2 ]; do
      sleep 5
      gate_mergeable_retry_reads=$((gate_mergeable_retry_reads + 1))
      gate_mergeable_retry_json=""
      if ! gate_mergeable_retry_json="$(gh_api_retry --idempotent --optional "repos/${REPOSITORY:-}/pulls/${PR_NUMBER}" \
        --jq '{head_sha: (.head.sha // ""), base_sha: (.base.sha // ""), mergeable: (if (.mergeable == null) then "" else (.mergeable | tostring) end), mergeable_state: (.mergeable_state // "")}')" \
        || [ -z "${gate_mergeable_retry_json}" ]; then
        # Never exit here (unlike the first PR read): the first read
        # already succeeded, so keep its answer and run the review.
        gate_mergeable_retry_outcome="read_failed"
        break
      fi
      gate_mergeable_retry_head="$(printf '%s' "${gate_mergeable_retry_json}" | jq -r '.head_sha // ""' 2>/dev/null | tr 'A-F' 'a-f' || echo "")"
      gate_mergeable_retry_base="$(printf '%s' "${gate_mergeable_retry_json}" | jq -r '.base_sha // ""' 2>/dev/null | tr 'A-F' 'a-f' || echo "")"
      if [ "${gate_mergeable_retry_head}" != "${pr_head_sha_gate}" ] || [ "${gate_mergeable_retry_base}" != "${pr_base_sha_gate}" ]; then
        gate_mergeable_retry_outcome="head_moved"
        break
      fi
      gate_mergeable_retry_value="$(printf '%s' "${gate_mergeable_retry_json}" | jq -r '.mergeable // ""' 2>/dev/null || echo "")"
      if [ "${gate_mergeable_retry_value}" = "true" ] || [ "${gate_mergeable_retry_value}" = "false" ]; then
        pr_mergeable="${gate_mergeable_retry_value}"
        pr_mergeable_state="$(printf '%s' "${gate_mergeable_retry_json}" | jq -r '.mergeable_state // ""' 2>/dev/null || echo "")"
        gate_mergeable_retry_outcome="known"
        break
      fi
    done
    gate_mergeable_retry_state_log="$(printf '%s' "${pr_mergeable_state:-}" | tr -cd 'a-z_')"
    echo "AUTOFIX_GATE_MERGEABLE_RETRY pr=${PR_NUMBER} head_sha=${pr_head_sha_gate} reads=${gate_mergeable_retry_reads} mergeable=${pr_mergeable:-unknown} mergeable_state=${gate_mergeable_retry_state_log:-unknown} outcome=${gate_mergeable_retry_outcome}"
  fi
fi

# ----- Terminal same-head skip (workflow_dispatch only) -----
# The partial-finalize path caps same-head resume rounds at
# REVIEW_MAX_RESUME_ROUNDS and marks the cycle terminal
# (`resume_state=no_progress` or `round_budget_exhausted`,
# `resume_should_continue=false`) in the machine-readable block of
# its `<!-- REVIEW_AUTOFIX_PARTIAL_V1 -->` PR comment, keyed on
# `head_sha=`. Nothing else in the run can make progress on that
# head, yet the review_autofix_sweep cron re-dispatches every open
# PR every 30 minutes: after PR #4077 went terminal on 0d30bc69
# (2026-09-12T15:55Z) the sweep dispatched ~25 more same-head runs
# over the next 12.5 hours, each restoring the cached terminal
# state and exiting neutral after ~6 minutes of runner setup.
# Skip those dispatches here, before the codex-agent job starts.
#
# Scope and fail-open rules:
#   * workflow_dispatch only. pull_request events either carry a
#     new head (the marker no longer matches) or are the
#     opened/reopened/ready_for_review events that are never
#     skipped; leaving them untouched keeps this guard narrow. A
#     reusable workflow retains its caller's `github` context, so
#     the sweep's internal-review.yml dispatch reaches this block
#     with EVENT_NAME=workflow_dispatch.
#   * force_rb_judge dispatches (stall poller) bypass the skip.
#   * `[force-review]` in the title or the `force-review` label
#     bypasses the skip, mirroring the deterministic-skip override.
#   * Only a PR GitHub reports as mergeable=true is skipped: a
#     conflicted (or not-yet-computed) PR stays on codex-agent so
#     the "Detect merge conflicts" step + resolver can still run
#     on the same head.
#   * A comments API failure or an unparseable marker logs
#     AUTOFIX_GATE_TERMINAL_SAME_HEAD_QUERY_FAILED and runs normally.
#   * vars.AUTOFIX_SKIP_TERMINAL_SAME_HEAD=false disables the check.
#   * A final-CI hand-back marker (`ai:final-ci-failed:v1`, or the
#     review-blocked judge's `ai:final-ci-repair-request:v1` from #10063;
#     pipeline login or github-actions[bot]) for the head at or after the
#     newest terminal marker re-arms one review
#     (AUTOFIX_GATE_NO_SKIP_TERMINAL_SAME_HEAD ... reason=final_ci_failed).
#   * A stall-recovery retrigger marker (`ai:stall-retrigger-review:v1`,
#     posted by the orchestrator's retrigger_review with the pipeline login
#     only, issue #11457) for the head at or after the newest terminal
#     marker, with no pipeline review output after it, re-arms one review
#     (AUTOFIX_GATE_NO_SKIP_TERMINAL_SAME_HEAD ... reason=stall_retrigger).
#     It rides in the same comments read, so it costs no API call; the
#     sweep's own dispatches stay skipped.
# Cost (CLAUDE.md §15): head_sha rides on the existing /pulls fetch
# above. The authenticated marker author cannot be derived from that
# response or the comments response, so eligible dispatches issue one
# GET /user plus one paginated GET /issues/{n}/comments, shared with
# the fingerprint cap below through gate_fetch_marker_comments.
if [ "${SHOULD_RUN}" = "true" ] \
  && [ "${EVENT_NAME}" = "workflow_dispatch" ] \
  && [ "${pr_base_retargeted}" != "true" ] \
  && [ "${AUTOFIX_SKIP_TERMINAL_SAME_HEAD:-true}" != "false" ] \
  && [ "${FORCE_RB_JUDGE:-false}" != "true" ] \
  && [[ "${PR_NUMBER}" =~ ^[0-9]+$ ]]; then
  terminal_force_review="false"
  if printf '%s' "${pr_title_cached}" | grep -Fq "[force-review]"; then
    terminal_force_review="true"
  fi
  case ",${pr_labels}," in
    *,force-review,*) terminal_force_review="true" ;;
  esac
  if [ "${terminal_force_review}" = "true" ]; then
    echo "AUTOFIX_GATE_TERMINAL_SAME_HEAD_OVERRIDE pr=${PR_NUMBER} head_sha=${pr_head_sha_gate:-unknown} reason=force_review_marker"
    TERMINAL_REARM_REASON="$(gate_terminal_rearm_reason true "" "" "")"
  elif [ "${pr_mergeable}" != "true" ]; then
    echo "AUTOFIX_GATE_TERMINAL_SAME_HEAD_UNCHECKED pr=${PR_NUMBER} head_sha=${pr_head_sha_gate:-unknown} reason=mergeable_not_true mergeable=${pr_mergeable:-unknown} mergeable_state=${pr_mergeable_state:-unknown}"
  elif [ -z "${pr_head_sha_gate}" ]; then
    echo "AUTOFIX_GATE_TERMINAL_SAME_HEAD_UNCHECKED pr=${PR_NUMBER} head_sha=unknown reason=head_sha_unavailable"
  else
    gate_fetch_marker_comments
    terminal_marker_author_login="${gate_marker_author_login}"
    if [ -z "${terminal_marker_author_login}" ]; then
      echo "AUTOFIX_GATE_TERMINAL_SAME_HEAD_QUERY_FAILED pr=${PR_NUMBER} head_sha=${pr_head_sha_gate} reason=marker_author_unavailable"
    else
      # Keep only the partial-finalize marker comments (id, author,
      # created_at, body) so the parser below can authenticate the
      # workflow-owned state.
      partial_marker_comments_json=""
      if [ "${gate_marker_fetch_state}" = "ok" ]; then
        if ! partial_marker_comments_json="$(jq -c '[.[] | select((.body // "") | contains("<!-- REVIEW_AUTOFIX_PARTIAL_V1 -->"))]' "${gate_marker_comments_file}" 2>/dev/null)"; then
          partial_marker_comments_json=""
        fi
      fi
      # Final-CI hand-back markers (docs/plans/final-ci-failure-ci-fix-plan.md
      # Phase 1): one newer than the terminal marker re-arms the review.
      terminal_final_ci_comments_json="[]"
      if [ -n "${partial_marker_comments_json}" ]; then
        if ! terminal_final_ci_comments_json="$(jq -c --arg login "${terminal_marker_author_login}" '[.[] | select(((.body // "") | contains("<!-- ai:stall-retrigger-review:v1 ")) or ((.body // "") | contains("<!-- ai:final-ci-failed:v1 ")) or ((.body // "") | contains("<!-- ai:final-ci-repair-request:v1 ")) or ((((.author_login // "") | ascii_downcase) == ($login | ascii_downcase)) and ((.body // "") | test("review-autofix-failure:v1|AI review/autofix|Editor changes lost|Editor no-op suspicious"))))]' "${gate_marker_comments_file}" 2>/dev/null)"; then
          partial_marker_comments_json=""
        fi
      fi
      # Issue #12765: the security-hold sweep's dispatch markers, plus the
      # pipeline review output (editor summary, failure / partial / no-op
      # comments) that ends their one re-armed review. A failed filter leaves
      # [] (no re-arm: the head stays skipped, as before).
      terminal_security_hold_comments_json="[]"
      if [ -n "${partial_marker_comments_json}" ]; then
        if ! terminal_security_hold_comments_json="$(jq -c --arg login "${terminal_marker_author_login}" '[.[] | select(((.body // "") | contains("<!-- ai:security-hold-dispatch:v1 ")) or ((((.author_login // "") | ascii_downcase) == ($login | ascii_downcase)) and ((.body // "") | test("review-autofix-failure:v1|AI review/autofix|AI autofix editor summary|Editor changes lost|Editor no-op suspicious|REVIEW_AUTOFIX_PARTIAL_V1"))))]' "${gate_marker_comments_file}" 2>/dev/null)"; then
          terminal_security_hold_comments_json="[]"
        fi
      fi
      if [ -z "${partial_marker_comments_json}" ]; then
        echo "AUTOFIX_GATE_TERMINAL_SAME_HEAD_QUERY_FAILED pr=${PR_NUMBER} head_sha=${pr_head_sha_gate} reason=api_error"
      else
        terminal_decision=""
        if ! terminal_decision="$(PARTIAL_MARKER_COMMENTS_JSON="${partial_marker_comments_json}" FINAL_CI_FAILED_MARKER_COMMENTS_JSON="${terminal_final_ci_comments_json}" GATE_PR_NUMBER="${PR_NUMBER}" SECURITY_HOLD_DISPATCH_COMMENTS_JSON="${terminal_security_hold_comments_json}" GATE_HEAD_SHA="${pr_head_sha_gate}" GATE_BASE_REF="${pr_base_ref_gate}" GATE_BASE_UPDATED_AT="${pr_updated_at_gate}" GATE_BOT_LOGIN="${AUTOFIX_BOT_LOGIN:-codex}" GATE_MARKER_AUTHOR_LOGIN="${terminal_marker_author_login}" python3 - <<'PY'
import json
import os
import re

# Decide whether the newest REVIEW_AUTOFIX_PARTIAL_V1 marker for the
# current head SHA says the same-head resume cycle is terminal.
# Output is KEY=VALUE lines consumed by the shell below; every value
# is reduced to [A-Za-z0-9_.-] so it is safe inside a log line.
head_sha = (os.environ.get("GATE_HEAD_SHA") or "").strip().lower()
base_ref = (os.environ.get("GATE_BASE_REF") or "").strip()
base_updated_at = (os.environ.get("GATE_BASE_UPDATED_AT") or "").strip()
bot_login = (os.environ.get("GATE_BOT_LOGIN") or "").strip().lower()
marker_author_login = (os.environ.get("GATE_MARKER_AUTHOR_LOGIN") or "").strip().lower()
try:
    comments = json.loads(os.environ.get("PARTIAL_MARKER_COMMENTS_JSON") or "[]")
except (TypeError, ValueError):
    raise SystemExit(2)
if not isinstance(comments, list):
    raise SystemExit(2)

field_re = re.compile(r"^\s*([a-z_]+)=(.*?)\s*$")

def marker_fields(body: object) -> dict[str, str]:
    fields: dict[str, str] = {}
    in_block = False
    for line in str(body or "").splitlines():
        if line.strip().startswith("```"):
            in_block = not in_block
            continue
        if not in_block:
            continue
        match = field_re.match(line)
        if match:
            fields.setdefault(match.group(1), match.group(2).strip())
    return fields

def clean(value: object) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "", str(value or "")) or "unknown"

latest_key = None
latest_fields: dict[str, str] = {}
latest_id = ""
matching = 0
untrusted_markers = 0
commit_bot_markers = 0
for comment in comments:
    if not isinstance(comment, dict):
        continue
    fields = marker_fields(comment.get("body"))
    if fields.get("partial_finalize") != "true":
        continue
    if not head_sha or fields.get("head_sha", "").strip().lower() != head_sha:
        continue
    marker_base = fields.get("base_ref", "")
    if marker_base and marker_base != base_ref:
        continue
    # A legacy marker has no base identity; a PR update timestamp
    # cannot prove whether it was posted before a base change.
    if not marker_base:
        continue
    author_login = str(comment.get("author_login") or "").strip().lower()
    if not marker_author_login or author_login != marker_author_login:
        untrusted_markers += 1
        if bot_login and author_login == bot_login:
            commit_bot_markers += 1
        continue
    matching += 1
    try:
        comment_id = int(comment.get("id") or 0)
    except (TypeError, ValueError):
        comment_id = 0
    key = (str(comment.get("created_at") or ""), comment_id)
    if latest_key is None or key > latest_key:
        latest_key = key
        latest_fields = fields
        latest_id = str(comment_id)

terminal = "false"
if matching and latest_fields.get("resume_should_continue", "").strip().lower() == "false":
    terminal = "true"

# A final-CI hand-back for this head (scripts/review_final_ci_failed.sh,
# posted by github-actions[bot] or the GH_PAT login) at or after the
# terminal marker means CI failed after that cycle ended: run one review.
# Bounded to one: that review ends with a newer partial marker or a
# failure comment from the GH_PAT login after the hand-back, and either
# stops the re-arm.
final_ci_failed = "false"
pr_number = (os.environ.get("GATE_PR_NUMBER") or "").strip()
try:
    final_ci_comments = json.loads(os.environ.get("FINAL_CI_FAILED_MARKER_COMMENTS_JSON") or "[]")
except (TypeError, ValueError):
    final_ci_comments = []
if terminal == "true" and latest_key is not None and re.fullmatch(r"[1-9][0-9]*", pr_number) \
        and re.fullmatch(r"[0-9a-f]{40}", head_sha) and isinstance(final_ci_comments, list):
    # The review-blocked judge's final-CI repair request (issue #10063) for
    # this head re-arms the same way: the judge saw red required checks.
    final_ci_re = re.compile(
        "<!-- ai:(?:final-ci-failed|final-ci-repair-request):v1 pr=" + re.escape(pr_number) + " head=" + re.escape(head_sha) + r" -->\s*$"
    )
    final_at = ""
    review_output_at = ""
    for comment in final_ci_comments:
        if not isinstance(comment, dict) or not isinstance(comment.get("body"), str):
            continue
        author_login = str(comment.get("author_login") or "").strip().lower()
        created_at = str(comment.get("created_at") or "")
        if "<!-- ai:stall-retrigger-review:v1 " in comment["body"]:
            # A stall-recovery retrigger marker (issue #11457) is neither a
            # hand-back nor review output; the block below reads it.
            continue
        if final_ci_re.search(comment["body"]):
            if (marker_author_login and author_login == marker_author_login) \
                    or (author_login == "github-actions[bot]" and str(comment.get("author_type") or "") == "Bot"):
                final_at = max(final_at, created_at)
        elif marker_author_login and author_login == marker_author_login:
            # A pipeline failure / no-op comment: a review ran.
            review_output_at = max(review_output_at, created_at)
    if final_at and final_at >= latest_key[0] and not review_output_at > final_at:
        final_ci_failed = "true"
        terminal = "false"

# A stall-recovery retrigger marker for this head (issue #11457, posted by
# the orchestrator's retrigger_review with the GH_PAT login only) at or
# after the terminal marker is a one-off decision that a new round should
# run: run one review. Bounded to one: that review ends with a newer partial
# marker or a GH_PAT-login review/failure comment after the marker, and
# either stops the re-arm. Kept separate from the final-CI block above.
stall_retrigger = "false"
if terminal == "true" and latest_key is not None and re.fullmatch(r"[1-9][0-9]*", pr_number) \
        and re.fullmatch(r"[0-9a-f]{40}", head_sha) and isinstance(final_ci_comments, list) \
        and marker_author_login:
    stall_re = re.compile(
        "<!-- ai:stall-retrigger-review:v1 pr=" + re.escape(pr_number) + " head=" + re.escape(head_sha) + r" -->\s*$"
    )
    stall_at = ""
    stall_review_output_at = ""
    for comment in final_ci_comments:
        if not isinstance(comment, dict) or not isinstance(comment.get("body"), str):
            continue
        author_login = str(comment.get("author_login") or "").strip().lower()
        if author_login != marker_author_login:
            continue
        created_at = str(comment.get("created_at") or "")
        body = comment["body"]
        if stall_re.search(body):
            stall_at = max(stall_at, created_at)
        elif "<!-- ai:stall-retrigger-review:v1 " in body or "<!-- ai:final-ci-" in body:
            # Other stall markers and final-CI hand-backs are not review output.
            continue
        else:
            # A pipeline review / failure / no-op comment: a review ran.
            stall_review_output_at = max(stall_review_output_at, created_at)
    if stall_at and stall_at >= latest_key[0] and not stall_review_output_at > stall_at:
        stall_retrigger = "true"
        terminal = "false"

# Issue #12765: the security-hold sweep dispatches one normal review of this
# head once the hold's follow-up closed as completed (last non-empty line
# `<!-- ai:security-hold-dispatch:v1 head=<sha> followup=<n> tracker=<n>
# attempt=<k> -->`, by the pipeline login or github-actions[bot] with author
# type Bot: the sweep's two token modes). Only a full review can write the
# security-hold release, so a dispatch marker at or after the terminal marker
# with no pipeline review output after it runs one review. Bounded to one:
# that review ends with a newer partial marker, an editor summary or a
# failure comment from the pipeline login, and the sweep posts at most three
# dispatch markers per head.
security_hold_resume = "false"
try:
    security_hold_comments = json.loads(os.environ.get("SECURITY_HOLD_DISPATCH_COMMENTS_JSON") or "[]")
except (TypeError, ValueError):
    security_hold_comments = []
if terminal == "true" and latest_key is not None and re.fullmatch(r"[0-9a-f]{40}", head_sha) \
        and isinstance(security_hold_comments, list) and marker_author_login:
    dispatch_re = re.compile(
        "<!-- ai:security-hold-dispatch:v1 head=" + re.escape(head_sha) + r" followup=(?:0|[1-9][0-9]{0,9}) tracker=(?:0|[1-9][0-9]{0,9}) attempt=[1-9] -->"
    )
    dispatch_at = ""
    dispatch_review_output_at = ""
    for comment in security_hold_comments:
        if not isinstance(comment, dict) or not isinstance(comment.get("body"), str):
            continue
        author_login = str(comment.get("author_login") or "").strip().lower()
        created_at = str(comment.get("created_at") or "")
        body = comment["body"]
        lines = [line.strip() for line in body.splitlines() if line.strip()]
        if "<!-- ai:security-hold-dispatch:v1 " in body:
            trusted = author_login == marker_author_login \
                or (author_login == "github-actions[bot]" and str(comment.get("author_type") or "") == "Bot")
            if trusted and lines and dispatch_re.fullmatch(lines[-1]):
                dispatch_at = max(dispatch_at, created_at)
        elif author_login == marker_author_login:
            dispatch_review_output_at = max(dispatch_review_output_at, created_at)
    if dispatch_at and dispatch_at >= latest_key[0] and not dispatch_review_output_at > dispatch_at:
        security_hold_resume = "true"
        terminal = "false"
print(f"terminal={terminal}")
print(f"final_ci_failed={final_ci_failed}")
print(f"stall_retrigger={stall_retrigger}")
print(f"security_hold_resume={security_hold_resume}")
print(f"matching_markers={matching}")
print(f"untrusted_markers={untrusted_markers}")
print(f"commit_bot_markers={commit_bot_markers}")
print(f"resume_state={clean(latest_fields.get('resume_state'))}")
print(f"resume_round={clean(latest_fields.get('resume_round'))}")
print(f"resume_round_limit={clean(latest_fields.get('resume_round_limit'))}")
print(f"marker_comment_id={clean(latest_id)}")
PY
        )"; then
          terminal_decision=""
        fi
        if [ -z "${terminal_decision}" ]; then
          echo "AUTOFIX_GATE_TERMINAL_SAME_HEAD_QUERY_FAILED pr=${PR_NUMBER} head_sha=${pr_head_sha_gate} reason=parse_error"
        else
          terminal_same_head="$(printf '%s\n' "${terminal_decision}" | awk -F= '$1 == "terminal" { print $2 }' | tail -n 1)"
          terminal_matching_markers="$(printf '%s\n' "${terminal_decision}" | awk -F= '$1 == "matching_markers" { print $2 }' | tail -n 1)"
          terminal_untrusted_markers="$(printf '%s\n' "${terminal_decision}" | awk -F= '$1 == "untrusted_markers" { print $2 }' | tail -n 1)"
          terminal_commit_bot_markers="$(printf '%s\n' "${terminal_decision}" | awk -F= '$1 == "commit_bot_markers" { print $2 }' | tail -n 1)"
          terminal_resume_state="$(printf '%s\n' "${terminal_decision}" | awk -F= '$1 == "resume_state" { print $2 }' | tail -n 1)"
          terminal_resume_round="$(printf '%s\n' "${terminal_decision}" | awk -F= '$1 == "resume_round" { print $2 }' | tail -n 1)"
          terminal_resume_round_limit="$(printf '%s\n' "${terminal_decision}" | awk -F= '$1 == "resume_round_limit" { print $2 }' | tail -n 1)"
          terminal_marker_comment_id="$(printf '%s\n' "${terminal_decision}" | awk -F= '$1 == "marker_comment_id" { print $2 }' | tail -n 1)"
          terminal_final_ci_failed="$(printf '%s\n' "${terminal_decision}" | awk -F= '$1 == "final_ci_failed" { print $2 }' | tail -n 1)"
          terminal_stall_retrigger="$(printf '%s\n' "${terminal_decision}" | awk -F= '$1 == "stall_retrigger" { print $2 }' | tail -n 1)"
          terminal_security_hold_resume="$(printf '%s\n' "${terminal_decision}" | awk -F= '$1 == "security_hold_resume" { print $2 }' | tail -n 1)"
          terminal_no_skip_reason=""
          if [ "${terminal_final_ci_failed}" = "true" ]; then
            terminal_no_skip_reason=" reason=final_ci_failed"
          elif [ "${terminal_stall_retrigger}" = "true" ]; then
            terminal_no_skip_reason=" reason=stall_retrigger"
          elif [ "${terminal_security_hold_resume}" = "true" ]; then
            terminal_no_skip_reason=" reason=security_hold_resume"
          fi
          TERMINAL_REARM_REASON="$(gate_terminal_rearm_reason false "${terminal_same_head}" "${terminal_final_ci_failed}" "${terminal_stall_retrigger}" "${terminal_security_hold_resume}")"
          if [ "${terminal_same_head}" = "true" ]; then
            SHOULD_RUN="false"
            SKIP_REASON="terminal_same_head"
            GATE_SKIP_RECORDED="true"
            echo "AUTOFIX_GATE_SKIP reason=terminal_same_head pr=${PR_NUMBER} head_sha=${pr_head_sha_gate} resume_state=${terminal_resume_state} resume_round=${terminal_resume_round} resume_round_limit=${terminal_resume_round_limit} marker_comment_id=${terminal_marker_comment_id} mergeable=${pr_mergeable}"
          elif [ "${terminal_matching_markers:-0}" != "0" ] || [ "${terminal_untrusted_markers:-0}" != "0" ]; then
            echo "AUTOFIX_GATE_NO_SKIP_TERMINAL_SAME_HEAD pr=${PR_NUMBER} head_sha=${pr_head_sha_gate} resume_state=${terminal_resume_state} resume_round=${terminal_resume_round} resume_round_limit=${terminal_resume_round_limit} matching_markers=${terminal_matching_markers:-0} untrusted_markers=${terminal_untrusted_markers:-0} commit_bot_markers=${terminal_commit_bot_markers:-0} marker_author_login=${terminal_marker_author_login}${terminal_no_skip_reason}"
          fi
        fi
      fi
    fi
  fi
fi

# ----- Clean security pass route (issue #10516) -----
# The clean single-issue security pass
# re-dispatches this workflow "to merge this head". When the newest trusted
# pass marker for the head is status=clean, no trusted findings / failed
# marker for it is newer than the clean review marker, and every other
# invalidator of the clean same-head skip below still lets the head skip,
# the run does not re-run the
# panel and editor: it logs AUTOFIX_GATE_CLEAN_SAME_HEAD_CHECK outcome=skip
# reason=security_pass_clean_same_head and goes to deterministic-skip-merge
# (deterministic_skip=true, with the security-pass skip output on). That job's pass
# re-reads the clean marker, returns hold=false without starting another
# audit, posts ai-review/head-gate success and merges. A route block from
# gate_security_pass_clean_route_block keeps today's full review. Switch
# REVIEW_SKIP_PANEL_AFTER_CLEAN_SECURITY_PASS_ENABLED (default true): only
# empty or true routes; false restores the re-arm; any other value warns and
# counts as off.
#
# Issue #11104: a clean-reviewed head whose security pass never posted a
# result (the pass held on a rate-limited read, PR #11095) skipped every
# later review while ai-review/head-gate stayed pending. When no trusted
# pass marker (any status) for the head is newer than the clean review
# marker, the head is eligible for the pass (gate_security_pass_clean_route_block
# is not security_pass_not_eligible) and its newest ai-review/head-gate
# status is not a pipeline-login success, the clean skip is re-armed: with
# no route block the head goes to deterministic-skip-merge (skip_reason
# security_pass_missing_same_head, det_skip_security_pass=true; the skip
# job's pass starts or reads the audit), otherwise the full review runs.
# Switch CLEAN_SAME_HEAD_SECURITY_PASS_REQUIRED_ENABLED (default true): only
# empty or true re-arms; false restores the plain skip; any other value
# warns and counts as off.
clean_same_head_security_pass_route="false"
clean_same_head_security_pass_missing_route="false"
gate_clean_security_pass_required_switch="$(printf '%s' "${CLEAN_SAME_HEAD_SECURITY_PASS_REQUIRED_ENABLED:-true}" | tr -d '[:space:]' | tr '[:upper:]' '[:lower:]')"
case "${gate_clean_security_pass_required_switch}" in
  ''|true) gate_clean_security_pass_required_switch="true" ;;
  false) ;;
  *)
    echo "::warning::CLEAN_SAME_HEAD_SECURITY_PASS_REQUIRED_ENABLED has an unrecognised value; a clean-reviewed head with no security-pass result keeps the clean same-head skip. Use true or false."
    gate_clean_security_pass_required_switch="false"
    ;;
esac
gate_security_pass_clean_skip_switch="$(printf '%s' "${REVIEW_SKIP_PANEL_AFTER_CLEAN_SECURITY_PASS_ENABLED:-true}" | tr -d '[:space:]' | tr '[:upper:]' '[:lower:]')"
case "${gate_security_pass_clean_skip_switch}" in
  ''|true) gate_security_pass_clean_skip_switch="true" ;;
  false) ;;
  *)
    echo "::warning::REVIEW_SKIP_PANEL_AFTER_CLEAN_SECURITY_PASS_ENABLED has an unrecognised value; a clean security pass re-arms the review as before. Use true or false."
    gate_security_pass_clean_skip_switch="false"
    ;;
esac
# Prints the first reason the clean-security-pass route cannot take the
# deterministic-skip merge, or nothing. Reads only variables the gate
# already holds (no API call, CLAUDE.md §14). Same tests as
# gate_freshness_sync_fast_path and gate_final_ci_now_green_merge_route; the
# skip job must be able to re-run the pass, or the head keeps the review.
# Succeeds when the head is eligible for the single-issue security pass
# (the same test the route block below prints security_pass_not_eligible
# for). Issue #11104 checks it before any other route block, so a head that
# never gets a pass keeps the clean same-head skip whatever its labels.
gate_security_pass_head_eligible()
{
  [ "${SINGLE_ISSUE_SECURITY_PASS_ENABLED:-false}" != "false" ] \
    && [ -n "${DEFAULT_BRANCH:-}" ] && [ "${pr_base_ref:-}" = "${DEFAULT_BRANCH}" ] \
    && [ "${pr_head_repo:-}" = "${REPOSITORY:-}" ] \
    && ! [[ "${pr_head_ref:-}" =~ ${ORCH_INTEGRATION_BRANCH_PATTERN:-^orchestrator/project-} ]] \
    && [[ ",${pr_labels:-}," != *,e2e-smoke-test,* ]]
}
# Issue #11104: succeeds when the PR has ai:security-pass-failed (the head's
# pass is exhausted and holds without posting a marker). Kept outside the
# clean same-head block, whose code reads no labels (#8952).
gate_security_pass_exhausted_label()
{
  [[ ",${pr_labels:-}," == *,ai:security-pass-failed,* ]]
}
gate_security_pass_clean_route_block()
{
  # pr_title_cached, not raw PR_TITLE: the clean security pass dispatches
  # with only pr_number, so PR_TITLE is empty on this path (line 465 alike).
  if printf '%s' "${pr_title_cached:-}" | grep -Fq "[force-review]" || [[ ",${pr_labels:-}," == *,force-review,* ]]; then
    echo "force_review"
  # claude_branch_review and conflict mirror gate_final_ci_now_green_merge_route;
  # defensive only, the clean same-head check needs a PR number and mergeable=true.
  elif [ "${CLAUDE_BRANCH_REVIEW:-false}" = "true" ]; then
    echo "claude_branch_review"
  elif [ "${pr_mergeable:-}" = "false" ] || [ "${pr_mergeable_state:-}" = "dirty" ]; then
    echo "conflict"
  elif [ "${pr_head_ref:-}" = "ai-sync/stable" ]; then
    # The #7128 managed sync check is not reached on this path.
    echo "workflow_sync_head"
  elif ! gate_security_pass_head_eligible; then
    echo "security_pass_not_eligible"
  elif [ "${AUTOFIX_SKIP_RUNS_SECURITY_PASS:-false}" != "true" ]; then
    echo "skip_job_pass_off"
  elif [[ ",${pr_labels:-}," == *,ai:security-pass-failed,* ]]; then
    echo "security_pass_failed"
  fi
}

# ----- Same review code across support SHAs (issue #12223) -----
# The clean marker below stores support=<REVIEW_SUPPORT_SHA>. In
# coding-workflows that SHA is the tip of main, so every merge changed it and
# a clean, unchanged head got a full paid review again (40 support_changed
# runs of 13-61 minutes each in a day; #12143 and #12119 three times each),
# although only about 5 of 31 merges touched review code. When the marker
# for the current head and base differs only in support, the gate compares
# the two support commits (one GET compare) and keeps the marker when no
# changed file belongs to the review code.
#
# The review-code list lives here, next to the gate, in one place:
#   gate_review_code_scripts   every scripts/ file the review job stages
#     (stage_workflow_support.sh REQUIRED/MAIN_PRIMARY/OPTIONAL bootstrap
#     lists and its literal `for f in ...` staging loops), names in
#     review_autofix.yml (sparse checkouts included), or
#     names through .codex-workflow-src/.codex-head-gate-src from a listed
#     script; plus stage_workflow_support.sh itself.
#   gate_post_verdict_scripts  staged or named scripts that act only after
#     the verdict (final-CI freshness job, post-merge validate dispatch).
#     review_merge_train.sh (pre-review gate) and ci_cancelled_rerun.py
#     (read by the rb judge) stay review code. Any other top-level
#     scripts/ file counts as review code too, so the list only has to
#     name the non-review exceptions to save a review.
# tests/test_review_autofix_clean_same_head_gate.py fails when the review
# workflow stages or names a script neither list classifies. Plain
# assignments with no env read: these are not settings.
gate_review_code_scripts="
acceptance_check.py activation_cross_repo.py ai_engine.sh ai_engine_fallback_report.sh ai_memory.py ai_memory_lib.py
alert_inbox_capture.sh assemble_agents.py assemble_prompt.sh attempt_journal.py
build_semble_wrapper.sh build_static_context.sh build_sync_manifest.py chatgpt_codex_relay.py
check_external_branch_advance.sh check_resolver_diff.sh check_workflow_script_refs.py
ci_cancelled_rerun.py ci_docs_only_paths.sh ci_final_status.sh clarify_openrouter_broker.py
claude_anthropic_relay.py claude_engine.py claude_live_sync_auto_approve.py
claude_settings.json.tmpl codex_heartbeat.sh
codex_helpers.sh codex_model_catalog.json codex_stall_guard.sh codex_thread_reuse.sh
collect_pr_check_runs_context.py comment_signature.py cost_audit.py dependency_registry_proxy.py
detect_editor_changes_lost.sh emit_event.sh files_touched_scope_guard.py
generate_symbol_diff_summary.py gh_api_retry.py gh_app_read_token.sh gh_helpers.sh git_ref_health_check.sh
emit_event.py implement_staged_support_workspace.sh implement_step_prepush_test_gate.sh install_semble.sh
mcp_handshake_probe.py serena_stats_emit.py setup_serena.sh
label_helpers.sh ledger_emit_substate.sh lint_pr_body_auto_close.py load_workflow_overlay.py
memory_helpers.sh memory_injection_patterns.py merge_controller.py merge_controller_act.sh
nag_reminder.sh opencode_helpers.sh
openrouter_prompt_cache.py operator_step_issue.py consumer_activation_gates.py orchestrate_force_tick.sh
orchestrate_poll_process.sh orchestrate_state_v2.py partial_delivery.py post_review_comment.sh
pr_checks_lib.sh prepush_test_gate_run.sh provider_outage.py render_prompt.py render_prompt.sh
retarget_merged_base.sh review_agents_md_materiality.sh review_apply_fixes.sh
review_autofix_step_apply_fixes_editor.sh review_autofix_step_assemble_failure_evidence.sh
review_autofix_step_changes_lost_redispatch.sh review_autofix_step_checkout_pr_head_branch.sh
review_autofix_step_claude_capacity_wait.sh
review_autofix_step_claude_live_premerge_check.sh review_autofix_step_claude_pool_capacity.sh
review_autofix_step_count_iterations.sh review_autofix_step_det_skip_followup_guard.sh
review_autofix_step_detect_merge_conflicts.sh review_autofix_step_detect_smoke_test.sh
review_autofix_step_deterministic_skip_merge.sh
review_autofix_step_deterministic_skip_security_pass.sh
review_autofix_step_editor_noop_disposition.sh
review_autofix_step_editor_noop_suspicious_warning.sh
review_autofix_step_editor_uncommitted_changes.sh review_autofix_step_evaluate_gate.sh
review_autofix_step_failure_comment.sh review_autofix_step_fingerprint_cap_block.sh
review_autofix_step_fingerprint_cap_check_run.sh review_autofix_step_generate_diff_context.sh
review_autofix_step_init_runtime_workspace.sh review_autofix_step_iteration_summary.sh
review_autofix_step_mark_ready_to_merge.sh review_autofix_step_mark_review_blocked_exhaustion.sh
review_autofix_step_mark_review_blocked_workflow_failure.sh
review_autofix_step_merge_topology_gate.sh review_autofix_step_partial_finalize.sh
review_autofix_step_partial_finalize_safety.sh review_autofix_step_post_commit_retrigger.sh
review_autofix_step_post_editor_summary.sh review_autofix_step_post_review_blocked_comment.sh
review_autofix_step_preflight_required_files.sh review_autofix_step_prepush_test_gate.sh
review_autofix_step_provider_outage_record.sh review_autofix_step_push_pending_commits.sh
review_autofix_step_resolve_ai_engine.sh review_autofix_step_restore_partial_resume.sh
review_autofix_step_stage_codex_logs.sh review_autofix_step_static_context.sh
review_autofix_step_cache_linked_issues.sh review_autofix_step_conflict_resolver_commit.sh
review_autofix_step_detect_break_glass.sh review_autofix_step_editor_changes_lost_warning.sh
review_autofix_step_mark_outage_review_blocked.sh review_autofix_step_materiality_advisory.sh
review_autofix_step_rb_judge_decision.sh review_autofix_step_record_reviewer_consensus.sh
review_autofix_step_reviewer_memory_context.sh review_autofix_step_sandbox_prepare_evidence.sh
review_autofix_step_slop_scan_findings.sh review_autofix_step_stage_ledger_cache_save.sh
review_autofix_step_stage_ledger_partial_cache_save.sh
review_autofix_step_telegram_rb_judge_decision.sh review_collect_pr_metadata.sh
review_commit_changes.sh review_conflict_prepare.sh review_conflict_resolve.sh
review_consolidate.sh review_enable_auto_merge.sh review_filter_uninteresting_files.sh
review_findings_record.py review_floor_rules.sh review_freshness_ci_failed.sh
review_head_gate.sh review_issue_ledger.sh review_merge_train.sh review_parse_consolidator.sh
review_rb_judge.sh review_rb_judge_security_pass.sh review_reject_verify.sh
review_resolve_review_threads.sh review_resolve_review_threads_plan.py
review_run_judge_interim.sh review_run_reviewers.sh review_single_issue_security_pass.sh
review_sweep_round_cap.sh review_synthesise_smoke.sh review_untrusted_sandbox.sh
review_untrusted_workspace.py review_workflow_pin_facts.py review_workflow_sync_skip.sh
reviewer_failback_chains.json
sandbox_image.sh security_dependency.py security_pass_skip.py semble_helpers.sh
slop_scan_local.py stage_workflow_support.sh summarize_reviewer_consensus.sh
sync_claude_live_copies.py sync_contract_list_union.py targeted_file_context.py tg_helpers.sh
transcript_archive.sh truncate_to_utf8_byte_cap.py unblock_actions.py unblock_judge.sh
validate_changed_files_syntax.sh validate_editor_audit.sh verify_integration_fingerprints.py
watchdog_helpers.sh web_egress_config.py web_egress_launch.sh workflow_failure_heal.py
workflow_failure_heal_autofix_report.sh workspace_init.sh workspace_safety_check.sh
write_codex_config.sh write_guard.sh write_opencode_config.sh
activation_cross_repo.py review_workflow_pin_facts.py
"
gate_post_verdict_scripts="final_ci_overflow.sh ci_sync_quick.sh review_autofix_step_post_merge_validate_dispatch.sh"

# gate_support_compare_classify <compare-json-file>: prints same_code,
# changed or error. Any doubt is `changed` or `error`, and both run the
# review: a malformed body is error; a status other than ahead (behind,
# diverged, identical, a support rollback), 300 or more files (the list may
# be cut), an unsafe path, a review-code path or an unknown path is changed.
gate_support_compare_classify()
{
  GATE_SUPPORT_COMPARE_FILE="${1:-}" GATE_REVIEW_CODE_SCRIPTS="${gate_review_code_scripts}" \
    GATE_POST_VERDICT_SCRIPTS="${gate_post_verdict_scripts}" python3 - <<'PY'
import json
import os
import re

review_scripts = set((os.environ.get("GATE_REVIEW_CODE_SCRIPTS") or "").split())
post_scripts = set((os.environ.get("GATE_POST_VERDICT_SCRIPTS") or "").split())
try:
    with open(os.environ.get("GATE_SUPPORT_COMPARE_FILE") or "", encoding="utf-8") as handle:
        data = json.load(handle)
except (OSError, TypeError, ValueError):
    data = None

REVIEW_FILES = {
    ".github/workflows/review_autofix.yml",
    ".github/workflows/internal-review.yml",
    "unattended_system_instructions.md",
    "agents.md",
    "probably_unnecessary_but_read_if_stuck.md",
}
REVIEW_PREFIXES = ("prompts/", "ai-memory/schemas/", "ai-memory/config/", "workflow-templates/")
NON_REVIEW_FILES = {"README.md", "CHANGELOG.md"}
NON_REVIEW_PREFIXES = ("tests/", "docs/", "changelog.d/", "agents.d/", "analysis/")


def is_review_code(path: str) -> bool:
    if not path or path.startswith("/") or ".." in path.split("/") or any(ord(ch) < 32 or ord(ch) == 127 for ch in path):
        return True
    if path in REVIEW_FILES or path.startswith(REVIEW_PREFIXES):
        return True
    if re.fullmatch(r"\.github/ai/web_egress_[^/]*\.json", path):
        return True
    if path.startswith("scripts/") and "/" not in path[len("scripts/"):]:
        name = path[len("scripts/"):]
        if not name or name in review_scripts:
            return True
        # Only the listed post-verdict scripts are non-review; an unlisted
        # top-level script counts as review code (issue #12223: any path
        # the list does not know counts as review code).
        return name not in post_scripts
    if path in NON_REVIEW_FILES or path.startswith(NON_REVIEW_PREFIXES):
        return False
    if re.fullmatch(r"\.github/workflows/[^/]+\.ya?ml", path):
        return False
    # Unknown path: counts as review code.
    return True


def decide() -> str:
    if not review_scripts or not isinstance(data, dict):
        return "error"
    status = data.get("status")
    files = data.get("files")
    if not isinstance(status, str) or not isinstance(files, list):
        return "error"
    if status != "ahead":
        return "changed"
    if len(files) >= 300:
        return "changed"
    for entry in files:
        if not isinstance(entry, dict):
            return "error"
        filename = entry.get("filename")
        previous = entry.get("previous_filename") or ""
        if not isinstance(filename, str) or not isinstance(previous, str):
            return "error"
        if is_review_code(filename) or (previous and is_review_code(previous)):
            return "changed"
    return "same_code"


print(decide())
PY
}

# gate_support_compare <old-support> <new-support>: one GET compare in
# coding-workflows, where REVIEW_SUPPORT_SHA always comes from (as the
# support checkouts in review_autofix.yml). The first page lists up to 300
# changed files for the whole comparison; per_page only limits commits.
# Prints same_code, changed or error; a failed read (rate limit and the
# open-breaker rc 75 included) or a malformed SHA is error.
# Cost (CLAUDE.md §14): no other gate read covers the support repository;
# this runs only for a marker that differs from the head in support alone.
gate_support_compare()
{
  local _old="${1:-}" _new="${2:-}" _json="" _file="" _token=""
  if ! [[ "${_old}" =~ ^[0-9a-f]{40}$ ]] || ! [[ "${_new}" =~ ^[0-9a-f]{40}$ ]]; then
    printf '%s' "error"
    return 0
  fi
  if ! _json="$(gh_api_retry --idempotent --optional "repos/shubhodeep1/coding-workflows/compare/${_old}...${_new}?per_page=1" \
    --jq '{status: (.status // ""), files: (if ((.files | type) == "array") then [.files[] | {filename: (.filename // ""), previous_filename: (.previous_filename // "")}] else null end)}')" \
    || [ -z "${_json}" ]; then
    printf '%s' "error"
    return 0
  fi
  _file="$(mktemp "${RUNNER_TEMP:-/tmp}/support_compare.XXXXXX")" || { printf '%s' "error"; return 0; }
  printf '%s' "${_json}" > "${_file}"
  _token="$(gate_support_compare_classify "${_file}" 2>/dev/null)" || _token=""
  rm -f "${_file}"
  case "${_token}" in
    same_code|changed|error) ;;
    *) _token="error" ;;
  esac
  printf '%s' "${_token}"
}

# gate_clean_run_parser [same-code-support]: the clean marker parser below.
# The optional argument (issue #12223) is a marker support SHA whose compare
# to the current support changed no review code.
gate_clean_run_parser()
{
  CLEAN_MARKER_COMMENTS_FILE="${gate_marker_comments_file}" GATE_HEAD_SHA="${pr_head_sha_gate}" GATE_BASE_SHA="${pr_base_sha_gate}" GATE_SUPPORT_SHA="${REVIEW_SUPPORT_SHA:-}" GATE_SUPPORT_SAME_CODE_SHA="${1:-}" GATE_PR_NUMBER="${PR_NUMBER}" GATE_MARKER_AUTHOR_LOGIN="${gate_marker_author_login}" GATE_SECURITY_PASS_CLEAN_SKIP="${gate_security_pass_clean_skip_switch}" python3 - <<'PY'
# Decide whether the newest trusted review-autofix-clean:v1 marker lets the
# gate skip a repeat review of the current head (issue #8952).
# Output is KEY=VALUE lines consumed by the shell below; every value is
# reduced to a safe character set so it can go into a log line.
import json
import os
import re

head_sha = (os.environ.get("GATE_HEAD_SHA") or "").strip().lower()
base_sha = (os.environ.get("GATE_BASE_SHA") or "").strip().lower()
support_sha = (os.environ.get("GATE_SUPPORT_SHA") or "").strip().lower()
same_code_support = (os.environ.get("GATE_SUPPORT_SAME_CODE_SHA") or "").strip().lower()
pr_number = (os.environ.get("GATE_PR_NUMBER") or "").strip()
marker_author = (os.environ.get("GATE_MARKER_AUTHOR_LOGIN") or "").strip().lower()
try:
    with open(os.environ.get("CLEAN_MARKER_COMMENTS_FILE") or "", encoding="utf-8") as handle:
        comments = json.load(handle)
except (OSError, TypeError, ValueError):
    raise SystemExit(2)
if not isinstance(comments, list) or not marker_author or not re.fullmatch(r"[0-9a-f]{40}", head_sha):
    raise SystemExit(2)

CLEAN_TOKEN = "<!-- review-autofix-clean:v1 "
CLEAN_RE = re.compile(r"^<!-- review-autofix-clean:v1 head=([0-9a-f]{40}) base=([0-9a-f]{40}) support=([0-9a-f]{40}|none) run=([0-9]+) -->$")
SUMMARY_PREFIX = "AI autofix editor summary"
# Text of every workflow failure / partial / no-op comment the gate fetch
# keeps; any of them newer than the clean marker re-arms the review.
FAILURE_TOKENS = (
    "review-autofix-failure:v1",
    "<!-- REVIEW_AUTOFIX_PARTIAL_V1 -->",
    "AI review/autofix",
    "Editor changes lost",
    "Editor no-op suspicious",
)
# A single-issue security-pass result for this head re-dispatches the review
# with only pr_number (scripts/review_single_issue_security_pass.sh); that run
# must merge or start the next cycle, so a newer result re-arms the review.
# Exception (issue #10516, switch GATE_SECURITY_PASS_CLEAN_SKIP from
# REVIEW_SKIP_PANEL_AFTER_CLEAN_SECURITY_PASS_ENABLED): when the newest
# trusted pass marker for this head is status=clean and no trusted
# findings / failed marker for it is newer than the clean review marker, the
# head stays a candidate with security_pass_clean=true and the shell routes
# it to the deterministic-skip merge instead of re-running the panel.
security_pass_re = re.compile(
    r"<!-- ai:single-issue-security-pass:v1 status=(?:clean|findings|failed) head=" + re.escape(head_sha) + r" cycle=[1-9][0-9]* -->\s*$"
)
security_pass_status_re = re.compile(
    r"<!-- ai:single-issue-security-pass:v1 status=(pending|clean|findings|failed) head=" + re.escape(head_sha) + r" cycle=[1-9][0-9]* -->\s*$"
)
security_pass_clean_skip = (os.environ.get("GATE_SECURITY_PASS_CLEAN_SKIP") or "").strip().lower() == "true"
TIME_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}")
freshness_re = re.compile(
    "<!-- ai:freshness-ci-failed:v1 pr=" + re.escape(pr_number) + " head=" + re.escape(head_sha) + r" -->\s*$"
)
# Final-CI hand-back (scripts/review_final_ci_failed.sh, posted by
# github-actions[bot] through the CI run's token): when it is at or after the
# clean marker, the approved head failed its final CI and needs one review.
# A review after it posts a newer clean marker, so this cannot loop.
final_ci_re = re.compile(
    "<!-- ai:final-ci-failed:v1 pr=" + re.escape(pr_number) + " head=" + re.escape(head_sha) + r" -->\s*$"
)

# The review-blocked judge's final-CI repair request (issue #10063): the
# judge found red required checks on this head and dispatched a run for the
# final-CI repair, which must not be skipped as clean.
final_ci_request_re = re.compile(
    "<!-- ai:final-ci-repair-request:v1 pr=" + re.escape(pr_number) + " head=" + re.escape(head_sha) + r" -->\s*$"
)

# Issue #12765: the security-hold sweep's dispatch marker for this head (last
# non-empty line; pipeline login or github-actions[bot] with author type Bot,
# its two token modes). Only a full review can write the security-hold
# release, so one newer than the clean marker, with no pipeline editor
# summary or failure comment after it, runs one review.
security_hold_dispatch_re = re.compile(
    "<!-- ai:security-hold-dispatch:v1 head=" + re.escape(head_sha) + r" followup=(?:0|[1-9][0-9]{0,9}) tracker=(?:0|[1-9][0-9]{0,9}) attempt=[1-9] -->"
)

def security_hold_resume_pending(newer_comments: list) -> bool:
    dispatch_at = ""
    output_at = ""
    for c in newer_comments:
        body = c.get("body")
        if not isinstance(body, str):
            continue
        author = str(c.get("author_login") or "").strip().lower()
        if "<!-- ai:security-hold-dispatch:v1 " in body:
            if final_ci_trusted(c) and security_hold_dispatch_re.fullmatch(last_line(body)):
                dispatch_at = max(dispatch_at, str(c.get("created_at") or ""))
        elif author == marker_author and (body.startswith(SUMMARY_PREFIX) or any(token in body for token in FAILURE_TOKENS)):
            output_at = max(output_at, str(c.get("created_at") or ""))
    return bool(dispatch_at) and not output_at > dispatch_at

def final_ci_trusted(comment: dict) -> bool:
    author = str(comment.get("author_login") or "").strip().lower()
    return author == marker_author or (author == "github-actions[bot]" and str(comment.get("author_type") or "") == "Bot")

def clean(value: object, pattern: str = r"[^A-Za-z0-9_.-]") -> str:
    return re.sub(pattern, "", str(value or "")) or "unknown"

def sort_key(comment: dict) -> tuple[str, int]:
    try:
        comment_id = int(comment.get("id") or 0)
    except (TypeError, ValueError):
        comment_id = 0
    return (str(comment.get("created_at") or ""), comment_id)

def last_line(body: str) -> str:
    lines = [line.rstrip("\r") for line in body.splitlines() if line.strip()]
    return lines[-1].strip() if lines else ""

records = [c for c in comments if isinstance(c, dict)]
latest = None
latest_fields = None
# Issue #11452: the second-newest trusted clean marker for this head; a
# failed check that completed before it was already seen by the review that
# wrote the newest marker, so it does not re-arm again.
prev = None
matching = 0
untrusted = 0
malformed = 0
for comment in records:
    body = comment.get("body")
    if not isinstance(body, str) or CLEAN_TOKEN not in body:
        continue
    author = str(comment.get("author_login") or "").strip().lower()
    if author != marker_author:
        untrusted += 1
        continue
    match = CLEAN_RE.fullmatch(last_line(body)) if body.startswith(SUMMARY_PREFIX) else None
    if match is None:
        malformed += 1
        continue
    if match.group(1) != head_sha:
        continue
    matching += 1
    if latest is None or sort_key(comment) > sort_key(latest):
        prev = latest
        latest = comment
        latest_fields = match
    elif prev is None or sort_key(comment) > sort_key(prev):
        prev = comment

decision = "no_skip"
reason = ""
security_pass_clean = False
security_pass_newer_any = False
if latest is None:
    reason = "no_marker"
elif latest_fields.group(2) != base_sha:
    reason = "base_moved"
elif latest_fields.group(3) != (support_sha if re.fullmatch(r"[0-9a-f]{40}", support_sha) else ("none" if not support_sha else "invalid")) and not (
    re.fullmatch(r"[0-9a-f]{40}", same_code_support) and latest_fields.group(3) == same_code_support
):
    # `support=none` matches only an empty current support SHA. Issue
    # #12223: the shell passes GATE_SUPPORT_SAME_CODE_SHA only after a
    # compare of the marker's support commit to the current one changed no
    # review code, so that marker counts as current.
    reason = "support_changed"
else:
    latest_key = sort_key(latest)
    trusted = [c for c in records if str(c.get("author_login") or "").strip().lower() == marker_author]
    newer = [c for c in records if c is not latest and sort_key(c) >= latest_key]
    # Issue #11104: any trusted pass marker (pending, clean, findings or
    # failed) for this head at or after the clean marker; without one the
    # shell may re-arm the head for its security pass.
    security_pass_newer_any = any(
        isinstance(c.get("body"), str) and security_pass_status_re.search(c["body"])
        for c in newer
        if str(c.get("author_login") or "").strip().lower() == marker_author
    )
    if security_pass_clean_skip:
        # Trusted pass markers for this head, last line only (issue #10516).
        pass_markers = []
        for c in trusted:
            body = c.get("body")
            match = security_pass_status_re.search(body) if isinstance(body, str) else None
            if match is not None:
                pass_markers.append((c, match.group(1)))
        newest_pass = max(pass_markers, key=lambda item: sort_key(item[0]), default=None)
        newer_ids = {id(c) for c in newer}
        newer_statuses = {status for c, status in pass_markers if id(c) in newer_ids}
        security_pass_clean = (
            newest_pass is not None
            and newest_pass[1] == "clean"
            and "clean" in newer_statuses
            and not (newer_statuses & {"findings", "failed"})
        )
    if not TIME_RE.match(str(latest.get("created_at") or "")) or any(
        not TIME_RE.match(str(c.get("created_at") or "")) for c in records if c is not latest
    ):
        # Without every comment time the order against the marker is
        # unknown; fail open toward review (issue #8952).
        reason = "comment_time_unavailable"
    elif any(isinstance(c.get("body"), str) and freshness_re.search(c["body"]) for c in trusted):
        reason = "freshness_ci_failed"
    elif any(isinstance(c.get("body"), str) and final_ci_re.search(c["body"]) and final_ci_trusted(c) for c in newer):
        reason = "final_ci_failed"
    elif any(isinstance(c.get("body"), str) and final_ci_request_re.search(c["body"]) and final_ci_trusted(c) for c in newer):
        reason = "final_ci_repair_request"
    elif security_hold_resume_pending(newer):
        reason = "security_hold_resume"
    elif not security_pass_clean and any(
        isinstance(c.get("body"), str) and security_pass_re.search(c["body"])
        for c in newer
        if str(c.get("author_login") or "").strip().lower() == marker_author
    ):
        reason = "newer_security_pass_result"
    elif any(
        isinstance(c.get("body"), str) and any(token in c["body"] for token in FAILURE_TOKENS)
        for c in newer
        if str(c.get("author_login") or "").strip().lower() == marker_author
    ):
        reason = "newer_failure_marker"
    elif any(
        str(c.get("author_login") or "").strip().lower() != marker_author and str(c.get("author_type") or "") != "Bot"
        for c in newer
    ):
        reason = "newer_human_comment"
    else:
        decision = "candidate"
        reason = "none"

print(f"decision={decision}")
print(f"reason={clean(reason)}")
print(f"marker_run={clean(latest_fields.group(4) if latest_fields else '')}")
print(f"marker_support={re.sub(r'[^0-9a-fnoe]', '', latest_fields.group(3) if latest_fields else '')}")
print(f"marker_comment_id={clean(latest.get('id') if latest else '')}")
print(f"marker_created_at={clean(latest.get('created_at') if latest else '', r'[^0-9TZ:-]')}")
print(f"prev_marker_created_at={clean(prev.get('created_at') if prev else '', r'[^0-9TZ:-]')}")
print(f"matching_markers={matching}")
print(f"untrusted_markers={untrusted}")
print(f"malformed_markers={malformed}")
print(f"security_pass_clean={'true' if security_pass_clean and decision == 'candidate' else 'false'}")
print(f"security_pass_newer_any={'true' if security_pass_newer_any else 'false'}")
PY
}

# ----- Clean same-head skip (issue #8952) -----
# A full review whose editor ended with "Change status: not-edited" and
# committed nothing ends its "AI autofix editor summary" comment with
# `<!-- review-autofix-clean:v1 head=<sha> base=<sha> support=<sha|none>
# run=<id> -->` (scripts/review_autofix_step_post_editor_summary.sh).
# Another run on the same head, base and review-support SHA would only
# repeat that clean review: seven e2e smoke PRs got 68-113 identical
# full reviews each (2026-11-05..07 Claude pool audit). Skip it here.
#
# Every event with a numeric PR is eligible except pull_request
# `reopened` (an explicit human re-engagement). `[force-review]` and the
# `force-review` label force one full review per head; they do not
# bypass this skip once that head has a clean marker (issue #8952,
# decision Q8: A). Invalidators: a different head or base SHA, a
# different support SHA unless one compare of the two support commits
# changed no review code (issue #12223, `support_compare=same_code`; see
# the section above), mergeable != true after the null re-read above,
# force_rb_judge, a post_sync_test_repair
# dispatch, a retargeted base, a comment with no valid created_at, a
# trusted freshness-ci-failed marker for the head, a newer trusted
# single-issue security-pass result (clean/findings/failed) for the head
# (a clean result re-arms only with
# REVIEW_SKIP_PANEL_AFTER_CLEAN_SECURITY_PASS_ENABLED=false, see the
# clean security pass route above),
# a clean marker with no newer trusted security-pass marker for a
# pass-eligible head whose ai-review/head-gate is not a pipeline success
# (issue #11104, CLEAN_SAME_HEAD_SECURITY_PASS_REQUIRED_ENABLED; see the
# clean security pass route above),
# a final-CI hand-back marker for the head (pipeline login or
# github-actions[bot]) at or after the clean marker, the review-blocked
# judge's final-CI repair request for the head at or after it (#10063),
# a newer trusted failure / partial comment, a newer non-pipeline non-Bot
# comment, a newer non-pipeline non-Bot submitted review, or a non-review
# check run on the head that failed no earlier than
# CLEAN_SAME_HEAD_FAILED_CHECK_GRACE_MINUTES (default 60) before the clean
# marker (issue #11452). Every lookup or parse failure
# logs AUTOFIX_GATE_CLEAN_SAME_HEAD_CHECK outcome=error and runs the
# review (fail open toward review). vars.AUTOFIX_SKIP_CLEAN_SAME_HEAD=
# false disables it.
# Cost (CLAUDE.md §15): the comments are the shared
# gate_fetch_marker_comments read; one paginated GET
# /pulls/{n}/reviews only when a trusted clean marker survives every
# comment-based invalidator; one GET /commits/{sha}/statuses only when, in
# addition, no security-pass marker is newer and the head is eligible for
# the pass (issue #11104); one GET /commits/{sha}/check-runs only when
# the candidate also survived the reviews read (issue #11452); one GET
# /repos/shubhodeep1/coding-workflows/compare/{old}...{new} only when the
# newest trusted marker for the head and base differs in support alone
# (issue #12223). When that compare ran, every later CHECK / SKIP line of
# this block ends with ` support_compare=<same_code|changed|error>`.
if [ "${SHOULD_RUN}" = "true" ] && [[ "${PR_NUMBER}" =~ ^[0-9]+$ ]]; then
  clean_head_log="${pr_head_sha_gate:-unknown}"
  clean_precheck=""
  if [ "${AUTOFIX_SKIP_CLEAN_SAME_HEAD:-true}" = "false" ]; then
    clean_precheck="disabled"
  elif [ "${FORCE_RB_JUDGE:-false}" = "true" ]; then
    clean_precheck="force_rb_judge"
  elif [ "${POST_SYNC_TEST_REPAIR:-false}" = "true" ]; then
    # The poller dispatches the integration test repair once per head
    # (integration_test_repair_sha); skipping it would lose the repair.
    clean_precheck="post_sync_test_repair"
  elif [ "${pr_base_retargeted}" = "true" ]; then
    clean_precheck="base_retargeted"
  # No provider-outage precheck (deliberate, #8952): a resume dispatch
  # carries only pr_number. A provider_unavailable failure marker newer
  # than the clean marker re-arms through newer_failure_marker; a
  # label-marker resume on a clean head would only repeat a clean review,
  # because the review-blocked judge is reachable there only through
  # force_rb_judge, which is checked above.
  elif [ "${EVENT_NAME:-}" = "pull_request" ] && [ "${EVENT_ACTION:-}" = "reopened" ]; then
    clean_precheck="reopened"
  elif [ "${pr_mergeable}" != "true" ]; then
    clean_precheck="mergeable_not_true"
  elif ! [[ "${pr_head_sha_gate}" =~ ^[0-9a-f]{40}$ ]]; then
    clean_precheck="head_sha_unavailable"
  elif ! [[ "${pr_base_sha_gate}" =~ ^[0-9a-f]{40}$ ]]; then
    clean_precheck="base_sha_unavailable"
  fi
  if [ -n "${clean_precheck}" ]; then
    echo "AUTOFIX_GATE_CLEAN_SAME_HEAD_CHECK outcome=no_skip reason=${clean_precheck} pr=${PR_NUMBER} head_sha=${clean_head_log}"
  else
    gate_fetch_marker_comments
    if [ "${gate_marker_fetch_state}" = "marker_author_unavailable" ] || [ -z "${gate_marker_author_login}" ]; then
      echo "AUTOFIX_GATE_CLEAN_SAME_HEAD_CHECK outcome=error reason=marker_author_unavailable pr=${PR_NUMBER} head_sha=${clean_head_log}"
    elif [ "${gate_marker_fetch_state}" != "ok" ]; then
      echo "AUTOFIX_GATE_CLEAN_SAME_HEAD_CHECK outcome=error reason=comments_api_error pr=${PR_NUMBER} head_sha=${clean_head_log}"
    else
      clean_decision=""
      clean_field() { printf '%s\n' "${clean_decision}" | awk -F= -v k="$1" '$1 == k { v = substr($0, length(k) + 2) } END { print v }'; }
      if ! clean_decision="$(gate_clean_run_parser)"; then
        clean_decision=""
      fi
      # Issue #12223: a marker that differs from the current head and base
      # only in its support SHA still counts when a compare of the two
      # support commits changed no review code. Every later invalidator then
      # runs as for an identical support SHA.
      clean_support_compare_suffix=""
      if [ "$(clean_field decision)" = "no_skip" ] && [ "$(clean_field reason)" = "support_changed" ]; then
        clean_marker_support="$(clean_field marker_support)"
        clean_current_support="$(printf '%s' "${REVIEW_SUPPORT_SHA:-}" | tr 'A-F' 'a-f' | tr -d '[:space:]')"
        if [[ "${clean_marker_support}" =~ ^[0-9a-f]{40}$ ]] && [[ "${clean_current_support}" =~ ^[0-9a-f]{40}$ ]] \
          && [ "${clean_marker_support}" != "${clean_current_support}" ]; then
          clean_support_compare="$(gate_support_compare "${clean_marker_support}" "${clean_current_support}")"
          clean_support_compare_suffix=" support_compare=${clean_support_compare}"
          if [ "${clean_support_compare}" = "same_code" ]; then
            if ! clean_decision="$(gate_clean_run_parser "${clean_marker_support}")"; then
              clean_decision=""
            fi
          fi
        fi
      fi
      clean_outcome="$(clean_field decision)"
      if [ -z "${clean_decision}" ] || { [ "${clean_outcome}" != "candidate" ] && [ "${clean_outcome}" != "no_skip" ]; }; then
        echo "AUTOFIX_GATE_CLEAN_SAME_HEAD_CHECK outcome=error reason=parse_error pr=${PR_NUMBER} head_sha=${clean_head_log}${clean_support_compare_suffix}"
      else
        clean_reason="$(clean_field reason)"
        clean_marker_run="$(clean_field marker_run)"
        clean_marker_comment_id="$(clean_field marker_comment_id)"
        clean_marker_created_at="$(clean_field marker_created_at)"
        clean_counts="matching_markers=$(clean_field matching_markers) untrusted_markers=$(clean_field untrusted_markers) malformed_markers=$(clean_field malformed_markers)"
        clean_reviews_error=""
        if [ "${clean_outcome}" = "candidate" ]; then
          # The gate has no other pull-request reviews read, and no existing
          # call returns reviews, so this one is added. It runs only when a
          # trusted clean marker for the current head, base and support SHA
          # survived every comment-based invalidator above (rare): at most
          # one paginated GET /pulls/{n}/reviews per gate run (CLAUDE.md
          # §15). A failure keeps the normal review (fail open).
          clean_reviews_json=""
          if ! [[ "${clean_marker_created_at}" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2} ]]; then
            # Without the marker time no review can be ordered against it.
            clean_reviews_error="marker_time_unavailable"
          elif ! clean_reviews_json="$(gh api --paginate -X GET "repos/${REPOSITORY}/pulls/${PR_NUMBER}/reviews" -f per_page=100 \
            --jq '[.[] | {id: .id, author_login: (.user.login // ""), author_type: (.user.type // ""), submitted_at: (.submitted_at // ""), state: (.state // "")}]' \
            2>/dev/null | jq -c -s 'add // []' 2>/dev/null)" || [ -z "${clean_reviews_json}" ]; then
            clean_reviews_error="reviews_api_error"
          elif ! clean_newer_reviews="$(printf '%s' "${clean_reviews_json}" | jq -r --arg login "${gate_marker_author_login}" --arg since "${clean_marker_created_at}" '
              if type != "array" then error("bad") else
                [ .[] | select(type == "object")
                  | select(((.submitted_at // "") | length) > 0 and (.submitted_at >= $since))
                  | select(((.author_login // "") | ascii_downcase) != ($login | ascii_downcase) and (.author_type // "") != "Bot") ]
                | length end' 2>/dev/null)" || ! [[ "${clean_newer_reviews}" =~ ^[0-9]+$ ]]; then
            clean_reviews_error="reviews_api_error"
          elif [ "${clean_newer_reviews}" -gt 0 ]; then
            clean_outcome="no_skip"
            clean_reason="newer_review"
          fi
          if [ -z "${clean_reviews_error}" ] && [ "${clean_outcome}" = "candidate" ]; then
            # Issue #11452: a non-review check run (CodeQL, build, tests) that
            # failed on this head around or after the clean review re-arms the
            # full review. That review's check-runs context
            # (collect_pr_check_runs_context.py) hands the failure and its log
            # tail to the reviewers and the editor as a top-priority finding;
            # skipping left fun-token-multi-chain PR #1154 red forever.
            # Only conclusion=failure counts (cancelled / timed-out runs need
            # no edit), and only a run that completed no earlier than
            # CLEAN_SAME_HEAD_FAILED_CHECK_GRACE_MINUTES (default 60, 0-1440)
            # before the clean marker: a clean marker is written only after a
            # real not-edited editor summary, whose check-runs context already
            # held every failure older than that, so re-arming on it would
            # bring back the #8952 repeat-review loop. A failure that completed
            # before the previous clean marker for this head is skipped too:
            # the review that wrote the newest marker started after that
            # marker and saw it, so a re-armed review that ends clean does not
            # re-open the window for the same failure. One failure therefore
            # re-arms at most one review, or two when it completed after the
            # newest clean marker (no state records which run re-armed).
            # Cost (CLAUDE.md §14): the gate's other reads on this path are the
            # shared marker-comments read, /pulls/{n}/reviews and
            # /commits/{sha}/statuses; none returns check runs, so one
            # paginated GET /commits/{sha}/check-runs is added (one page for
            # up to 100 runs), only for a candidate that survived every
            # invalidator and the reviews read. A failed read or malformed
            # body runs the review (fail open toward review).
            clean_failed_grace="${CLEAN_SAME_HEAD_FAILED_CHECK_GRACE_MINUTES:-60}"
            if ! [[ "${clean_failed_grace}" =~ ^[0-9]{1,4}$ ]] || [ "$((10#${clean_failed_grace}))" -gt 1440 ]; then
              clean_failed_grace="60"
            fi
            clean_failed_grace="$((10#${clean_failed_grace}))"
            clean_failed_checks_json=""
            clean_failed_selected=""
            # --paginate: a head with more than 100 check runs would otherwise
            # hide a failure on a later page and keep the skip silently.
            if ! clean_failed_checks_json="$(gh api --paginate "repos/${REPOSITORY}/commits/${pr_head_sha_gate}/check-runs?filter=latest&per_page=100" \
              --jq 'if (.check_runs | type) != "array" then error("bad") else .check_runs end' 2>/dev/null \
              | jq -c -s 'if length == 0 or any(.[]; type != "array") then error("bad") else
                [ add | .[] | select(type == "object" and ((.name // null) | type) == "string")
                  | select(.name | startswith("review / ") | not) ]
                | group_by(.name) | map(max_by([(.id // 0), (.started_at // "")]))
                | map(select(.status == "completed" and .conclusion == "failure"))
                | map({name: .name, completed_at: ((.completed_at // "") | tostring)}) end' 2>/dev/null)" \
              || [ -z "${clean_failed_checks_json}" ]; then
              clean_reviews_error="check_runs_api_error"
            elif ! clean_failed_selected="$(printf '%s' "${clean_failed_checks_json}" | jq -c --arg since "${clean_marker_created_at}" --arg prev "$(clean_field prev_marker_created_at)" --argjson grace "$((clean_failed_grace * 60))" '
                def epoch: (tostring | sub("\\.[0-9]+"; "") | try fromdateiso8601 catch null);
                ($since | epoch) as $marker
                | ($prev | epoch) as $before
                | if type != "array" or $marker == null then error("bad") else
                  [ .[] | select(type == "object") | (.completed_at | epoch) as $done
                    | select($done != null and $done >= ($marker - $grace) and ($before == null or $done > $before)) ] end' 2>/dev/null)" \
              || [ -z "${clean_failed_selected}" ]; then
              clean_reviews_error="check_runs_api_error"
            else
              clean_failed_count="$(printf '%s' "${clean_failed_selected}" | jq -r 'length' 2>/dev/null || echo 0)"
              if [[ "${clean_failed_count}" =~ ^[0-9]+$ ]] && [ "${clean_failed_count}" -gt 0 ]; then
                clean_failed_name="$(printf '%s' "${clean_failed_selected}" | jq -r '.[0].name // ""' 2>/dev/null | head -n 1 | tr ' ' '_' | tr -cd 'A-Za-z0-9._/()-' | cut -c1-100)"
                clean_failed_done="$(printf '%s' "${clean_failed_selected}" | jq -r '.[0].completed_at // ""' 2>/dev/null | head -n 1 | tr -cd '0-9TZ:.-' | cut -c1-40)"
                clean_outcome="no_skip"
                clean_reason="failed_head_check"
                echo "AUTOFIX_GATE_FAILED_HEAD_CHECK pr=${PR_NUMBER} head_sha=${clean_head_log} name=${clean_failed_name:-unknown} conclusion=failure completed_at=${clean_failed_done:-unknown} count=${clean_failed_count}"
              fi
            fi
          fi
        fi
        if [ -n "${clean_reviews_error}" ]; then
          echo "AUTOFIX_GATE_CLEAN_SAME_HEAD_CHECK outcome=error reason=${clean_reviews_error} pr=${PR_NUMBER} head_sha=${clean_head_log}${clean_support_compare_suffix}"
        elif [ "${clean_outcome}" = "candidate" ] && [ "$(clean_field security_pass_clean)" = "true" ]; then
          # Issue #10516: the clean security pass re-dispatched this run to
          # merge the head; route it to deterministic-skip-merge (applied
          # after the deterministic-skip initialisation below).
          clean_route_block="$(gate_security_pass_clean_route_block)"
          if [ -n "${clean_route_block}" ]; then
            echo "AUTOFIX_GATE_CLEAN_SAME_HEAD_CHECK outcome=no_skip reason=newer_security_pass_result pr=${PR_NUMBER} head_sha=${clean_head_log} ${clean_counts} route_block=${clean_route_block}${clean_support_compare_suffix}"
          else
            SHOULD_RUN="false"
            SKIP_REASON="security_pass_clean_same_head"
            GATE_SKIP_RECORDED="true"
            clean_same_head_security_pass_route="true"
            echo "AUTOFIX_GATE_CLEAN_SAME_HEAD_CHECK outcome=skip reason=security_pass_clean_same_head pr=${PR_NUMBER} head_sha=${pr_head_sha_gate} marker_run=${clean_marker_run} marker_comment_id=${clean_marker_comment_id} ${clean_counts}${clean_support_compare_suffix}"
            echo "AUTOFIX_GATE_SKIP reason=security_pass_clean_same_head pr=${PR_NUMBER} head_sha=${pr_head_sha_gate} marker_run=${clean_marker_run} marker_comment_id=${clean_marker_comment_id}${clean_support_compare_suffix}"
          fi
        elif [ "${clean_outcome}" = "candidate" ]; then
          # Issue #11104: a clean head whose security pass never posted a
          # result. "keep" leaves today's clean skip; "rearm" routes to the
          # deterministic-skip merge; "review" runs the full review.
          clean_missing_action="keep"
          clean_missing_head_gate=""
          clean_missing_route_block=""
          if [ "${gate_clean_security_pass_required_switch}" = "true" ] && [ "$(clean_field security_pass_newer_any)" != "true" ]; then
            # An exhausted pass (ai:security-pass-failed) holds without ever
            # posting a marker, so re-arming it would run the full review on
            # every dispatch (the #8952 loop): it keeps the plain clean skip,
            # with no read, as the poller skips it (security_pass_failed_label).
            if gate_security_pass_head_eligible && ! gate_security_pass_exhausted_label; then
              clean_missing_route_block="$(gate_security_pass_clean_route_block)"
              # The gate has no other statuses read on this path (the final-CI
              # statuses read runs later and only for a hand-back marker). It
              # runs only when a trusted clean marker survived every
              # invalidator, no security-pass marker is newer and the head is
              # eligible for the pass: at most one GET per gate run (CLAUDE.md
              # §14). A failed read counts as not success (fail open toward
              # the pass / review).
              clean_missing_status=""
              if clean_missing_status="$(gh api "repos/${REPOSITORY}/commits/${pr_head_sha_gate}/statuses?per_page=100" \
                --jq '([.[] | select(.context == "ai-review/head-gate")][0] // {}) | "\(.state // "none") \(.creator.login // "-")"' 2>/dev/null)"; then
                clean_missing_head_gate="$(printf '%s' "${clean_missing_status%% *}" | tr -cd 'a-z_')"
                [ -n "${clean_missing_head_gate}" ] || clean_missing_head_gate="unreadable"
              else
                clean_missing_head_gate="unreadable"
              fi
              clean_missing_creator="$(printf '%s' "${clean_missing_status#* }" | tr -d '[:space:]')"
              if [ "${clean_missing_head_gate}" = "success" ] \
                && [ "$(printf '%s' "${clean_missing_creator}" | tr '[:upper:]' '[:lower:]')" = "$(printf '%s' "${gate_marker_author_login}" | tr '[:upper:]' '[:lower:]')" ]; then
                clean_missing_action="keep"
              elif [ -n "${clean_missing_route_block}" ]; then
                clean_missing_action="review"
              else
                clean_missing_action="rearm"
              fi
            fi
          fi
          if [ "${clean_missing_action}" = "review" ]; then
            echo "AUTOFIX_GATE_CLEAN_SAME_HEAD_CHECK outcome=no_skip reason=security_pass_missing pr=${PR_NUMBER} head_sha=${clean_head_log} head_gate=${clean_missing_head_gate} ${clean_counts} route_block=${clean_missing_route_block}${clean_support_compare_suffix}"
          elif [ "${clean_missing_action}" = "rearm" ]; then
            SHOULD_RUN="false"
            SKIP_REASON="security_pass_missing_same_head"
            GATE_SKIP_RECORDED="true"
            clean_same_head_security_pass_missing_route="true"
            echo "AUTOFIX_GATE_CLEAN_SAME_HEAD_CHECK outcome=rearm reason=security_pass_missing pr=${PR_NUMBER} head_sha=${pr_head_sha_gate} marker_run=${clean_marker_run} marker_comment_id=${clean_marker_comment_id} head_gate=${clean_missing_head_gate} ${clean_counts}${clean_support_compare_suffix}"
            echo "AUTOFIX_GATE_SKIP reason=security_pass_missing_same_head pr=${PR_NUMBER} head_sha=${pr_head_sha_gate} marker_run=${clean_marker_run} marker_comment_id=${clean_marker_comment_id}${clean_support_compare_suffix}"
          else
            SHOULD_RUN="false"
            SKIP_REASON="clean_same_head"
            GATE_SKIP_RECORDED="true"
            echo "AUTOFIX_GATE_SKIP reason=clean_same_head pr=${PR_NUMBER} head_sha=${pr_head_sha_gate} marker_run=${clean_marker_run} marker_comment_id=${clean_marker_comment_id}${clean_support_compare_suffix}"
          fi
        else
          echo "AUTOFIX_GATE_CLEAN_SAME_HEAD_CHECK outcome=no_skip reason=${clean_reason} pr=${PR_NUMBER} head_sha=${clean_head_log} ${clean_counts}${clean_support_compare_suffix}"
        fi
      fi
    fi
  fi
fi

# ----- Identical-failure fingerprint cap -----
# Every failure comment the codex-agent job posts ends with a
# `<!-- review-autofix-failure:v1 head=<sha> reason=<r> fp=<sha256>
# degraded=<0|1> run=<id> -->` marker (fp = the failure reason plus
# the normalised error signature of the failing stage's stderr).
# When the trailing markers for the current head written by the
# GH_PAT identity share one fingerprint REVIEW_FAILURE_FINGERPRINT_MAX_IDENTICAL
# (default 3) times, the failure is deterministic: another run on
# this head spends reviewer and editor models to fail the same way
# (PR #4259: seven identical editor failures on one head, about 75
# minutes each). Stop here instead and hand the PR to the sibling
# fingerprint-cap-block job, which labels the linked issues (or the
# PR) ai:review-blocked, posts one cap comment and reports the
# failure to workflow failure heal. A push (new head) resets the
# count by construction. A reason the helper reports as
# non_retryable=true (NON_RETRYABLE_FAILURE_REASONS) trips the cap on
# its first marker (PR #6438: ~28 identical resolver runs). It is
# re-armed once per verified support SHA not yet recorded as support=
# on a trusted marker for the head (#6911, rearm=true from the helper).
#
# Scope and fail-open rules:
#   * Every event (pull_request and workflow_dispatch) of a PR with
#     a known head SHA, once every earlier gate passed.
#   * force_rb_judge dispatches (stall poller) bypass the cap: the
#     review-blocked judge is the cap's intended consumer.
#   * A missing helper, a comments / identity lookup failure, or a
#     parse failure logs AUTOFIX_FINGERPRINT_CAP_QUERY_FAILED and
#     keeps the normal gate result.
#   * vars.REVIEW_FAILURE_FINGERPRINT_CAP_ENABLED=false disables it.
# Cost (CLAUDE.md §15): the comments are the ones
# gate_fetch_marker_comments already fetched for the terminal
# same-head skip, or one GET /user plus one paginated GET
# /issues/{n}/comments when that skip did not run.
FINGERPRINT_CAP="false"
FINGERPRINT_CAP_FP=""
FINGERPRINT_CAP_REASON=""
FINGERPRINT_CAP_COUNT="0"
FINGERPRINT_CAP_ALREADY_APPLIED="false"
FINGERPRINT_CAP_NON_RETRYABLE="false"
FINGERPRINT_CAP_MAX="${REVIEW_FAILURE_FINGERPRINT_MAX_IDENTICAL:-3}"
FORCE_RB_JUDGE_CONFLICT_SKIP="false"
case "${FINGERPRINT_CAP_MAX}" in
  ''|*[!0-9]*|0) FINGERPRINT_CAP_MAX=3 ;;
esac
# Issue #9533: a reviewer-stage crash (reason=reviewers_failed) that repeats
# with the same fingerprint on the same head is deterministic, so it trips the
# cap at REVIEW_FAILURE_FINGERPRINT_MAX_IDENTICAL_REVIEWERS_FAILED (default 2)
# instead of the global default. Every other reason keeps FINGERPRINT_CAP_MAX.
FINGERPRINT_CAP_REVIEWERS_FAILED_MAX="${REVIEW_FAILURE_FINGERPRINT_MAX_IDENTICAL_REVIEWERS_FAILED:-2}"
case "${FINGERPRINT_CAP_REVIEWERS_FAILED_MAX}" in
  ''|*[!0-9]*|0) FINGERPRINT_CAP_REVIEWERS_FAILED_MAX=2 ;;
esac
if [ "${SHOULD_RUN}" = "true" ] \
  && [ "${pr_base_retargeted}" != "true" ] \
  && { [ "${REVIEW_FAILURE_FINGERPRINT_CAP_ENABLED:-true}" != "false" ] || [ "${FORCE_RB_JUDGE:-false}" = "true" ]; } \
  && [ "${FINGERPRINT_CAP_SUPPORT_VERIFIED:-false}" = "true" ] \
  && [[ "${PR_NUMBER}" =~ ^[0-9]+$ ]]; then
  # force_rb_judge runs enter even with the cap disabled: they never
  # evaluate the cap, only the conflict skip below. Its host-only outcome
  # (#6743) has its own kill switch; the #10387 same-head count/reason
  # forwarding and the provenance-park skip run whatever that switch says.
  fingerprint_cap_helper=""
  for fingerprint_cap_candidate in .codex-workflow-src/scripts/workflow_failure_heal.py; do
    if [ -f "${fingerprint_cap_candidate}" ] && grep -q 'autofix-identical-failure-count' "${fingerprint_cap_candidate}"; then
      fingerprint_cap_helper="${fingerprint_cap_candidate}"
      break
    fi
  done
  if [ "${FORCE_RB_JUDGE:-false}" = "true" ]; then
    echo "AUTOFIX_FINGERPRINT cap=bypassed pr=${PR_NUMBER} head=${pr_head_sha_gate:-unknown} reason=force_rb_judge"
    # Issue #6743 (#6733): the newest trusted same-head marker with
    # reason conflict_resolver_sandbox_path_host_only means the
    # resolver will refuse again; skip it so the judge can run.
    # Anything unverifiable keeps the conflict steps.
    frj_skip_reason=""
    frj_marker_reason="none"
    if ! [[ "${pr_head_sha_gate}" =~ ^[0-9a-f]{40}$ ]]; then
      frj_skip_reason="head_sha_unavailable"
    elif [ -z "${fingerprint_cap_helper}" ]; then
      frj_skip_reason="helper_missing"
    else
      gate_fetch_marker_comments
      if [ "${gate_marker_fetch_state}" != "ok" ]; then
        frj_skip_reason="${gate_marker_fetch_state}"
      else
        frj_decision="$(PYTHONDONTWRITEBYTECODE=1 python3 "${fingerprint_cap_helper}" autofix-identical-failure-count \
          --comments-json "${gate_marker_comments_file}" \
          --head-sha "${pr_head_sha_gate}" \
          --author-login "${gate_marker_author_login}" \
          --support-sha "${REVIEW_SUPPORT_SHA:-}" 2>/dev/null)" || frj_decision=""
        frj_count="$(printf '%s\n' "${frj_decision}" | awk -F= '$1 == "count" { print $2 }' | tail -n 1)"
        frj_marker_reason="$(printf '%s\n' "${frj_decision}" | awk -F= '$1 == "reason" { print $2 }' | tail -n 1)"
        frj_newest_reason="$(printf '%s\n' "${frj_decision}" | awk -F= '$1 == "newest_reason" { print $2 }' | tail -n 1)"
        # Issue #10387: the cap is bypassed here, but the resolver still
        # reads the same-head count and reason (fingerprint_cap_count /
        # fingerprint_cap_reason) to park a combined-resolution head whose
        # pre-push gate is unverified a second time. Same fields the cap
        # branch below exports; the fingerprint-cap job stays gated on
        # fingerprint_cap, which this does not set. No extra API call.
        if [[ "${frj_count}" =~ ^[0-9]+$ ]]; then
          FINGERPRINT_CAP_COUNT="${frj_count}"
          # Only a reason token reaches the gate output; malformed or empty
          # helper output leaves it empty (the resolver's first-failure path).
          FINGERPRINT_CAP_REASON=""
          if [[ "${frj_marker_reason}" =~ ^[a-z][a-z0-9_]{0,80}$ ]]; then
            FINGERPRINT_CAP_REASON="${frj_marker_reason}"
          fi
        fi
        [ -n "${frj_marker_reason}" ] || frj_marker_reason="none"
        if ! [[ "${frj_count}" =~ ^[0-9]+$ ]]; then
          frj_skip_reason="parse_error"
        elif [ "${frj_count}" -eq 0 ]; then
          frj_skip_reason="no_trusted_marker"
        elif [ "${frj_marker_reason}" = "conflict_resolver_provenance_rejected" ] \
          && [ "${frj_newest_reason}" = "conflict_resolver_provenance_rejected" ]; then
          # Issue #10387: the resolver parked this head on a provenance
          # failure; a stall-poller dispatch must not call its model again.
          frj_skip_reason="provenance_rejected_marker"
          FORCE_RB_JUDGE_CONFLICT_SKIP="true"
        elif [ "${frj_marker_reason}" != "conflict_resolver_sandbox_path_host_only" ]; then
          frj_skip_reason="reason_mismatch"
        elif [ "${frj_newest_reason}" != "conflict_resolver_sandbox_path_host_only" ]; then
          # A newer trusted marker (e.g. provider_unavailable, which
          # the counter passes over) has another reason.
          frj_skip_reason="newest_reason_mismatch"
          frj_marker_reason="${frj_newest_reason:-none}"
        elif [ "${REVIEW_FORCE_RB_JUDGE_HOST_ONLY_SKIP_ENABLED:-true}" = "false" ]; then
          # Issue #10387: the #6743 switch turns off only this host-only
          # outcome, not the lookup above that the resolver's park needs.
          frj_skip_reason="disabled"
        else
          frj_skip_reason="host_only_marker"
          FORCE_RB_JUDGE_CONFLICT_SKIP="true"
        fi
      fi
    fi
    echo "AUTOFIX_FORCE_RB_JUDGE_CONFLICT_SKIP pr=${PR_NUMBER} head=${pr_head_sha_gate:-unknown} outcome=$([ "${FORCE_RB_JUDGE_CONFLICT_SKIP}" = "true" ] && echo skip || echo run) reason=${frj_skip_reason} marker_reason=${frj_marker_reason}"
  elif ! [[ "${pr_head_sha_gate}" =~ ^[0-9a-f]{40}$ ]]; then
    echo "AUTOFIX_FINGERPRINT_CAP_QUERY_FAILED pr=${PR_NUMBER} head=unknown reason=head_sha_unavailable"
  elif [ -z "${fingerprint_cap_helper}" ]; then
    echo "AUTOFIX_FINGERPRINT_CAP_QUERY_FAILED pr=${PR_NUMBER} head=${pr_head_sha_gate} reason=helper_missing"
  else
    gate_fetch_marker_comments
    if [ "${gate_marker_fetch_state}" != "ok" ]; then
      echo "AUTOFIX_FINGERPRINT_CAP_QUERY_FAILED pr=${PR_NUMBER} head=${pr_head_sha_gate} reason=${gate_marker_fetch_state}"
    else
      fingerprint_cap_decision=""
      fingerprint_cap_extra_args=()
      if grep -q 'current-support-sha' "${fingerprint_cap_helper}"; then
        fingerprint_cap_extra_args=(--current-support-sha "${FINGERPRINT_CAP_SUPPORT_SHA:-}")
      fi
      if ! fingerprint_cap_decision="$(PYTHONDONTWRITEBYTECODE=1 python3 "${fingerprint_cap_helper}" autofix-identical-failure-count \
        --comments-json "${gate_marker_comments_file}" \
        --head-sha "${pr_head_sha_gate}" \
        --author-login "${gate_marker_author_login}" \
        --support-sha "${REVIEW_SUPPORT_SHA:-}" "${fingerprint_cap_extra_args[@]}" 2>/dev/null)"; then
        fingerprint_cap_decision=""
      fi
      fingerprint_cap_count="$(printf '%s\n' "${fingerprint_cap_decision}" | awk -F= '$1 == "count" { print $2 }' | tail -n 1)"
      if ! [[ "${fingerprint_cap_count}" =~ ^[0-9]+$ ]]; then
        echo "AUTOFIX_FINGERPRINT_CAP_QUERY_FAILED pr=${PR_NUMBER} head=${pr_head_sha_gate} reason=parse_error"
      else
        FINGERPRINT_CAP_COUNT="${fingerprint_cap_count}"
        FINGERPRINT_CAP_FP="$(printf '%s\n' "${fingerprint_cap_decision}" | awk -F= '$1 == "fp" { print $2 }' | tail -n 1)"
        FINGERPRINT_CAP_REASON="$(printf '%s\n' "${fingerprint_cap_decision}" | awk -F= '$1 == "reason" { print $2 }' | tail -n 1)"
        if [ "${FINGERPRINT_CAP_REASON}" = "reviewers_failed" ]; then
          FINGERPRINT_CAP_MAX="${FINGERPRINT_CAP_REVIEWERS_FAILED_MAX}"
        fi
        if [ "$(printf '%s\n' "${fingerprint_cap_decision}" | awk -F= '$1 == "cap_applied" { print $2 }' | tail -n 1)" = "true" ]; then
          FINGERPRINT_CAP_ALREADY_APPLIED="true"
          echo "AUTOFIX_FINGERPRINT_CAP_ALREADY_APPLIED pr=${PR_NUMBER} head=${pr_head_sha_gate} fp=${FINGERPRINT_CAP_FP} count=${FINGERPRINT_CAP_COUNT}"
        fi
        if [ "${FINGERPRINT_CAP_COUNT}" -ge 1 ] && [ "$(printf '%s\n' "${fingerprint_cap_decision}" | awk -F= '$1 == "non_retryable" { print $2 }' | tail -n 1)" = "true" ]; then
          FINGERPRINT_CAP_NON_RETRYABLE="true"
        fi
        fingerprint_cap_rearm="$(printf '%s\n' "${fingerprint_cap_decision}" | awk -F= '$1 == "rearm" { print $2 }' | tail -n 1)"
        fingerprint_cap_prior_support="$(printf '%s\n' "${fingerprint_cap_decision}" | awk -F= '$1 == "prior_support" { print $2 }' | tail -n 1)"
        if [ "${FINGERPRINT_CAP_NON_RETRYABLE}" = "true" ] && [ "${fingerprint_cap_rearm}" = "true" ] \
          && [[ "${FINGERPRINT_CAP_SUPPORT_SHA:-}" =~ ^[0-9a-f]{40}$ ]]; then
          echo "AUTOFIX_FINGERPRINT_CAP_REARMED pr=${PR_NUMBER} head=${pr_head_sha_gate} fp=${FINGERPRINT_CAP_FP} reason=${FINGERPRINT_CAP_REASON} prior_support=${fingerprint_cap_prior_support:-none} support=${FINGERPRINT_CAP_SUPPORT_SHA}"
        elif [ "${FINGERPRINT_CAP_COUNT}" -ge "${FINGERPRINT_CAP_MAX}" ] || [ "${FINGERPRINT_CAP_NON_RETRYABLE}" = "true" ]; then
          FINGERPRINT_CAP="true"
          SHOULD_RUN="false"
          SKIP_REASON="fingerprint_cap"
          echo "AUTOFIX_FINGERPRINT_CAP_TRIPPED pr=${PR_NUMBER} head=${pr_head_sha_gate} fp=${FINGERPRINT_CAP_FP} reason=${FINGERPRINT_CAP_REASON} count=${FINGERPRINT_CAP_COUNT} max=${FINGERPRINT_CAP_MAX} already_applied=${FINGERPRINT_CAP_ALREADY_APPLIED} non_retryable=${FINGERPRINT_CAP_NON_RETRYABLE} support=${REVIEW_SUPPORT_SHA:-none}"
        else
          echo "AUTOFIX_FINGERPRINT cap=not_tripped pr=${PR_NUMBER} head=${pr_head_sha_gate} fp=${FINGERPRINT_CAP_FP:-none} reason=${FINGERPRINT_CAP_REASON:-none} count=${FINGERPRINT_CAP_COUNT} max=${FINGERPRINT_CAP_MAX} support=${REVIEW_SUPPORT_SHA:-none}"
        fi
      fi
    fi
  fi
fi

# One paginated /pulls/{n}/files read per gate run, shared by the consumer
# sync check and the deterministic skip below (CLAUDE.md §15). The result is
# cached, including a failed read (empty), so neither caller fetches twice.
gate_pr_files_fetched="false"
gate_pr_files_cache=""
gate_fetch_pr_files()
{
  if [ "${gate_pr_files_fetched}" != "true" ]; then
    gate_pr_files_fetched="true"
    # `--paginate --jq '[…]'` emits one JSON array per page. Without
    # `jq -s 'add // []'` the concatenated output is not one document.
    # pipefail propagates fetch failures; callers' length checks reject
    # partial pagination results.
    if ! gate_pr_files_cache="$(gh api --paginate "repos/${REPOSITORY}/pulls/${PR_NUMBER}/files" --jq '[.[] | {filename: .filename, previous_filename: .previous_filename, status: .status}]' 2>/dev/null | jq -s 'add // []' 2>/dev/null)"; then
      gate_pr_files_cache=""
    fi
  fi
  pr_files_json="${gate_pr_files_cache}"
}
# true when an ai-sync/stable head did not qualify for the managed sync
# skip; such a PR must not take the deterministic skip either (#7128).
workflow_sync_head_unmanaged="false"

# Consumer sync PRs (#7128): the consumer updater delivers verified
# upstream changes through a pull request from ai-sync/stable and merges it
# itself. When every changed path (rename sources included) is in the signed
# sync allowlist derived from the verified head-gate support checkout, the
# reviewer panel is skipped. The skip grants no authority: it sets no label,
# posts no comment or status and never merges. DETERMINISTIC_SKIP stays false
# here, so the deterministic-skip-merge job never runs for it. A force-review
# marker, an unverified helper, or a missing, partial or capped file list keeps
# the normal review.
if [ "${SHOULD_RUN}" = "true" ] && [[ "${PR_NUMBER}" =~ ^[0-9]+$ ]] \
  && [ "${pr_head_ref}" = "ai-sync/stable" ] \
  && [ "${pr_head_repo}" = "${REPOSITORY}" ]; then
  workflow_sync_reason=""
  workflow_sync_files="0"
  workflow_sync_helper=".codex-head-gate-src/scripts/review_workflow_sync_skip.sh"
  workflow_sync_force_review="false"
  if printf '%s' "${PR_TITLE:-}" | grep -Fq "[force-review]"; then
    workflow_sync_force_review="true"
  fi
  case ",${pr_labels}," in
    *,force-review,*) workflow_sync_force_review="true" ;;
  esac
  if [ "${workflow_sync_force_review}" = "true" ]; then
    workflow_sync_reason="force_review"
  elif ! [ "${HEAD_GATE_HELPER_VERIFIED:-false}" = "true" ] || [ ! -f "${workflow_sync_helper}" ]; then
    workflow_sync_reason="helper_unverified"
  elif ! [[ "${pr_changed_files}" =~ ^[1-9][0-9]*$ ]]; then
    workflow_sync_reason="changed_files_unknown"
  else
    workflow_sync_paths_file="$(mktemp)"
    # One paginated read; the list must be complete (count equal to the
    # PR's changed_files, below GitHub's 3000-file cap) and free of control
    # characters, since the helper reads one path per line.
    gate_fetch_pr_files
    if [ -n "${pr_files_json}" ] && printf '%s' "${pr_files_json}" \
      | jq -er --argjson n "${pr_changed_files}" '
          def ok_path: type == "string" and length > 0 and (test("[[:cntrl:]]") | not);
          if type == "array" and length == $n and length < 3000
            and all(.[]; type == "object" and (.filename | ok_path)
              and (.previous_filename == null or (.previous_filename | ok_path)))
          then .[] | .filename, (.previous_filename // empty)
          else error("incomplete") end' > "${workflow_sync_paths_file}" 2>/dev/null; then
      workflow_sync_files="$(grep -c . "${workflow_sync_paths_file}" || true)"
      if workflow_sync_check="$(bash "${workflow_sync_helper}" check "${pr_head_ref}" "${workflow_sync_paths_file}" ".codex-head-gate-src" 2>/dev/null)"; then
        SHOULD_RUN="false"
        SKIP_REASON="workflow_sync_managed"
        GATE_SKIP_RECORDED="true"
        workflow_sync_reason="managed_paths_only"
        echo "AUTOFIX_GATE_WORKFLOW_SYNC_SKIP pr=${PR_NUMBER} head_ref=${pr_head_ref} outcome=skipped files=${workflow_sync_files} reason=${workflow_sync_reason}"
      else
        workflow_sync_reason="${workflow_sync_check#review reason=}"
        [ -n "${workflow_sync_reason}" ] || workflow_sync_reason="path_check_failed"
      fi
    else
      workflow_sync_reason="files_unavailable"
    fi
    rm -f "${workflow_sync_paths_file}"
  fi
  if [ "${SHOULD_RUN}" = "true" ]; then
    workflow_sync_head_unmanaged="true"
    echo "AUTOFIX_GATE_WORKFLOW_SYNC_SKIP pr=${PR_NUMBER} head_ref=${pr_head_ref} outcome=review files=${workflow_sync_files} reason=${workflow_sync_reason}"
  fi
fi

# Deterministic pre-review skip (last gate check):
# If all earlier gates have passed (SHOULD_RUN still true) and the
# PR qualifies as doc-only or under the size threshold, flip
# SHOULD_RUN to false and route the PR to the
# `deterministic-skip-merge` sibling job, which preserves the
# ai:ready-to-merge + auto-merge tail of the normal review path.
# See header env-block comment for full semantics.
DETERMINISTIC_SKIP="false"
DET_SKIP_REASON=""
# Set when an eligible PR takes the skip with AUTOFIX_SKIP_RUNS_SECURITY_PASS
# on; the skip job then runs the single-issue security pass (#8333).
DET_SKIP_SECURITY_PASS_REQUIRED="false"
# Issue #10516: a clean security pass on a clean-reviewed head goes to the
# deterministic-skip merge; the skip job re-runs the pass (hold=false on the
# clean marker, no new audit) before it posts the head gate and merges.
if [ "${clean_same_head_security_pass_route}" = "true" ]; then
  DETERMINISTIC_SKIP="true"
  DET_SKIP_REASON="security_pass_clean_same_head"
  DET_SKIP_SECURITY_PASS_REQUIRED="true"
fi
# Issue #11104: a clean-reviewed head with no security-pass result goes to
# the same merge; the skip job's pass finds no marker and starts the audit
# (or holds) before any head-gate success.
if [ "${clean_same_head_security_pass_missing_route}" = "true" ]; then
  DETERMINISTIC_SKIP="true"
  DET_SKIP_REASON="security_pass_missing_same_head"
  DET_SKIP_SECURITY_PASS_REQUIRED="true"
fi
if [ "${SHOULD_RUN}" = "true" ] && [[ "${PR_NUMBER}" =~ ^[0-9]+$ ]]; then
  FORCE_REVIEW="false"
  if [ "${pr_base_retargeted}" = "true" ]; then
    FORCE_REVIEW="true"
    echo "AUTOFIX_GATE_DET_SKIP_OVERRIDE pr=${PR_NUMBER} reason=base_retargeted"
  fi
  if printf "%s" "${PR_TITLE}" | grep -Fq "[force-review]"; then
    FORCE_REVIEW="true"
  fi
  if [ -n "${pr_labels}" ]; then
    case ",${pr_labels}," in
      *,force-review,*) FORCE_REVIEW="true" ;;
    esac
  fi
  FORCE_FULL_REVIEW_TIER="${FORCE_REVIEW}"

  # Freshness-update fast path (#7084, Q60): see
  # scripts/review_head_gate.sh freshness-sync. Reuses the marker
  # comments read above; a missing helper or comments read keeps
  # the normal review.
  gate_freshness_sync_fast_path()
  {
    [ "${MERGE_BASE_SYNC_FAST_PATH_ENABLED:-true}" != "false" ] || return 1
    [ "${HEAD_GATE_HELPER_VERIFIED:-false}" = "true" ] || return 1
    [[ "${pr_head_sha_gate}" =~ ^[0-9a-f]{40}$ ]] || return 1
    # Same suppressors as the doc-only / small-diff skip: the skip
    # job runs no conflict resolver, and it runs the single-issue
    # security pass only with AUTOFIX_SKIP_RUNS_SECURITY_PASS=true
    # (#8333); the updated head has no audit of its own.
    if [ "${pr_mergeable}" = "false" ] || [ "${pr_mergeable_state}" = "dirty" ]; then
      echo "AUTOFIX_GATE_DET_SKIP_SUPPRESSED reason=merge_conflict pr=${PR_NUMBER} mergeable=${pr_mergeable:-unknown} mergeable_state=${pr_mergeable_state:-unknown} candidate=freshness_sync"
      return 1
    fi
    if [ "${SINGLE_ISSUE_SECURITY_PASS_ENABLED:-false}" != "false" ] \
      && [ -n "${DEFAULT_BRANCH:-}" ] && [ "${pr_base_ref}" = "${DEFAULT_BRANCH}" ] \
      && [ "${pr_head_repo}" = "${REPOSITORY}" ] \
      && ! [[ "${pr_head_ref}" =~ ${ORCH_INTEGRATION_BRANCH_PATTERN:-^orchestrator/project-} ]] \
      && [[ ",${pr_labels}," != *,e2e-smoke-test,* ]]; then
      # #8333: with AUTOFIX_SKIP_RUNS_SECURITY_PASS=true the skip job
      # runs the pass itself; anything else keeps today's suppression.
      if [ "${AUTOFIX_SKIP_RUNS_SECURITY_PASS:-false}" != "true" ]; then
        echo "AUTOFIX_GATE_DET_SKIP_SUPPRESSED reason=single_issue_security_pass pr=${PR_NUMBER} candidate=freshness_sync"
        return 1
      fi
      # An exhausted pass goes to codex-agent's review-blocked judge.
      if [[ ",${pr_labels}," == *,ai:security-pass-failed,* ]]; then
        echo "AUTOFIX_GATE_DET_SKIP_SUPPRESSED reason=security_pass_failed pr=${PR_NUMBER} candidate=freshness_sync"
        return 1
      fi
      DET_SKIP_SECURITY_PASS_REQUIRED="true"
    fi
    gate_fetch_marker_comments
    [ "${gate_marker_fetch_state}" = "ok" ] || return 1
    bash .codex-head-gate-src/scripts/review_head_gate.sh freshness-sync "${REPOSITORY}" "${PR_NUMBER}" \
      "${pr_head_sha_gate}" "${pr_base_ref_gate:-${pr_base_ref:-}}" "${gate_marker_author_login}" "${gate_marker_comments_file}"
  }
  # Forward-merge fast path (#11599, docs/plans/shorten-promote-cycle-plan.md
  # P4, Q6 A): a pipeline-authored auto/forward-merge-stable-* PR whose head is
  # Git's clean automatic merge of the base with `stable` carries only code
  # already reviewed there, so it skips the reviewers and goes to
  # deterministic-skip-merge (merge commit, CI wait). Every check lives in
  # scripts/review_head_gate.sh forward-merge-clean; any other PR returns
  # here with no log line, API call or git work. Same suppressors as
  # gate_freshness_sync_fast_path; the security-pass flag is set only after
  # the helper says eligible, so a failed candidate leaks no state.
  # gate_forward_merge_rejected records a forward-merge head the fast path
  # evaluated with the switch on and did not find eligible: the docs-only /
  # small-diff skip below is suppressed for it, so an extra change, a
  # hand-resolved tree or a non-pipeline author gets the full review (plan
  # P4 Done criterion). With the switch off it stays false (today's path).
  gate_forward_merge_rejected="false"
  gate_forward_merge_fast_path()
  {
    local fm_switch="" fm_security_pass_required="false"
    [[ "${pr_head_ref}" =~ ^auto/forward-merge-stable- ]] || return 1
    # Default inside the script (§8): a PR-head copy works under main's YAML.
    # Only true (any case) or empty turns it on; this switch guards a review
    # bypass, so false and any other value turn it off (fail closed).
    fm_switch="$(printf '%s' "${REVIEW_FORWARD_MERGE_FAST_PATH_ENABLED:-true}" | tr -d '[:space:]' | tr '[:upper:]' '[:lower:]')"
    case "${fm_switch}" in
      ""|true) ;;
      false)
        echo "REVIEW_FORWARD_MERGE_FAST_PATH outcome=disabled pr=${PR_NUMBER} head=${pr_head_sha_gate:-?}"
        return 1
        ;;
      *)
        echo "::warning::REVIEW_FORWARD_MERGE_FAST_PATH_ENABLED has an unknown value; the forward-merge fast path stays off."
        echo "REVIEW_FORWARD_MERGE_FAST_PATH outcome=disabled pr=${PR_NUMBER} head=${pr_head_sha_gate:-?}"
        return 1
        ;;
    esac
    gate_forward_merge_rejected="true"
    if [ "${HEAD_GATE_HELPER_VERIFIED:-false}" != "true" ]; then
      echo "REVIEW_FORWARD_MERGE_FAST_PATH outcome=helper_unavailable pr=${PR_NUMBER} head=${pr_head_sha_gate:-?}"
      return 1
    fi
    if ! [[ "${pr_head_sha_gate}" =~ ^[0-9a-f]{40}$ ]]; then
      echo "REVIEW_FORWARD_MERGE_FAST_PATH outcome=head_unavailable pr=${PR_NUMBER} head=?"
      return 1
    fi
    if [ "${pr_mergeable}" = "false" ] || [ "${pr_mergeable_state}" = "dirty" ]; then
      echo "AUTOFIX_GATE_DET_SKIP_SUPPRESSED reason=merge_conflict pr=${PR_NUMBER} mergeable=${pr_mergeable:-unknown} mergeable_state=${pr_mergeable_state:-unknown} candidate=forward_merge_clean"
      return 1
    fi
    if [ "${SINGLE_ISSUE_SECURITY_PASS_ENABLED:-false}" != "false" ] \
      && [ -n "${DEFAULT_BRANCH:-}" ] && [ "${pr_base_ref}" = "${DEFAULT_BRANCH}" ] \
      && [ "${pr_head_repo}" = "${REPOSITORY}" ] \
      && ! [[ "${pr_head_ref}" =~ ${ORCH_INTEGRATION_BRANCH_PATTERN:-^orchestrator/project-} ]] \
      && [[ ",${pr_labels}," != *,e2e-smoke-test,* ]]; then
      if [ "${AUTOFIX_SKIP_RUNS_SECURITY_PASS:-false}" != "true" ]; then
        echo "AUTOFIX_GATE_DET_SKIP_SUPPRESSED reason=single_issue_security_pass pr=${PR_NUMBER} candidate=forward_merge_clean"
        return 1
      fi
      if [[ ",${pr_labels}," == *,ai:security-pass-failed,* ]]; then
        echo "AUTOFIX_GATE_DET_SKIP_SUPPRESSED reason=security_pass_failed pr=${PR_NUMBER} candidate=forward_merge_clean"
        return 1
      fi
      fm_security_pass_required="true"
    fi
    gate_fetch_marker_comments
    if [ "${gate_marker_fetch_state}" != "ok" ]; then
      echo "REVIEW_FORWARD_MERGE_FAST_PATH outcome=comments_unavailable pr=${PR_NUMBER} head=${pr_head_sha_gate} state=${gate_marker_fetch_state}"
      return 1
    fi
    bash .codex-head-gate-src/scripts/review_head_gate.sh forward-merge-clean "${REPOSITORY}" "${PR_NUMBER}" \
      "${pr_head_sha_gate}" "${pr_head_ref}" "${pr_head_repo}" "${pr_base_ref_gate:-${pr_base_ref:-}}" "${DEFAULT_BRANCH:-}" \
      "${pr_author_login}" "${gate_marker_author_login}" "${gate_marker_comments_file}" || return 1
    gate_forward_merge_rejected="false"
    if [ "${fm_security_pass_required}" = "true" ]; then
      DET_SKIP_SECURITY_PASS_REQUIRED="true"
    fi
    return 0
  }
  # Merge-lease Phase 4 (inline update-and-merge): the job that updated the
  # branch names its run in the freshness marker (inline_run=<id>) and merges
  # the update head itself. While that run is live, this push-triggered run
  # leaves the head to it. Only `pull_request` events: the owner's own
  # hand-off dispatch (workflow_dispatch) must never exit here. Returns 0
  # only for a live owner; anything else (switch off, no field, completed
  # run, failed read) keeps the freshness fast path.
  gate_lease_inline_owner_active()
  {
    local inline_owner_run="" inline_owner_status=""
    case "$(printf '%s' "${MERGE_LEASE_INLINE_SYNC_ENABLED:-true}" | tr -d '[:space:]' | tr '[:upper:]' '[:lower:]')" in
      true|1|yes|on) ;;
      *) return 1 ;;
    esac
    [ "${EVENT_NAME:-}" = "pull_request" ] || return 1
    [ "${gate_marker_fetch_state}" = "ok" ] || return 1
    inline_owner_run="$(bash .codex-head-gate-src/scripts/review_head_gate.sh freshness-sync-inline-run "${PR_NUMBER}" \
      "${pr_head_sha_gate}" "${gate_marker_author_login}" "${gate_marker_comments_file}" 2>/dev/null || true)"
    [[ "${inline_owner_run}" =~ ^[1-9][0-9]{0,19}$ ]] || return 1
    # No existing read has another run's status (the gate reads only this
    # PR, its comments and its checks); this GET is made only when the
    # trusted freshness marker for this head carries inline_run.
    if ! inline_owner_status="$(gh api "repos/${REPOSITORY}/actions/runs/${inline_owner_run}" --jq '.status // ""' 2>/dev/null)"; then
      echo "AUTOFIX_GATE_DET_SKIP_EVAL pr=${PR_NUMBER} skip=false reason=lease_inline_owner_read_failed run=${inline_owner_run}"
      return 1
    fi
    # Only a completed run (or an empty answer, read as a failed read) gives
    # up the head; every other run status (queued, in_progress, requested,
    # waiting, pending) is a live owner, so a status GitHub adds later fails
    # toward the single owner.
    case "${inline_owner_status}" in
      completed) return 1 ;;
      "")
        echo "AUTOFIX_GATE_DET_SKIP_EVAL pr=${PR_NUMBER} skip=false reason=lease_inline_owner_read_failed run=${inline_owner_run}"
        return 1
        ;;
    esac
    # The owner run's status decides, never the PR's auto-merge flag: that
    # flag was read before the early head-gate call withdrew it and cannot
    # tell an enrollment left over from before the update (the common case;
    # the owner enables auto-merge only after its checks wait) from one the
    # owner made. A live owner keeps the head (single owner). When an
    # enrollment was withdrawn on synchronize, say so: if the owner had
    # already enabled it, the merge is left to the next review run on this
    # head, as for a late `pending` after the owner's second success. The
    # early call withdraws only with REVIEW_STALE_AUTO_MERGE_WITHDRAW_ENABLED
    # not `false` (scripts/review_head_gate.sh), so the line names a
    # withdrawal only when one was made.
    if [ "${pr_auto_merge_enabled:-}" = "true" ] && [ "${EVENT_ACTION:-}" = "synchronize" ] \
      && [ "${REVIEW_STALE_AUTO_MERGE_WITHDRAW_ENABLED:-true}" != "false" ]; then
      echo "AUTOFIX_GATE_DET_SKIP_EVAL pr=${PR_NUMBER} skip=true reason=lease_inline_owner_auto_merge_withdrawn run=${inline_owner_run}"
    fi
    return 0
  }
  if [ "${FORCE_REVIEW}" = "true" ]; then
    echo "AUTOFIX_GATE_DET_SKIP_OVERRIDE pr=${PR_NUMBER} reason=force_review_marker"
  elif gate_freshness_sync_fast_path; then
    if gate_lease_inline_owner_active; then
      # The owner job merges this head; this run does nothing (no skip job).
      SHOULD_RUN="false"
      SKIP_REASON="lease_inline_owner_active"
      DET_SKIP_SECURITY_PASS_REQUIRED="false"
      echo "AUTOFIX_GATE_DET_SKIP_EVAL pr=${PR_NUMBER} skip=true reason=lease_inline_owner head=${pr_head_sha_gate}"
    else
      DETERMINISTIC_SKIP="true"
      DET_SKIP_REASON="freshness_sync"
      SHOULD_RUN="false"
      SKIP_REASON="deterministic_skip_freshness_sync"
      echo "AUTOFIX_GATE_DET_SKIP_EVAL pr=${PR_NUMBER} skip=true reason=freshness_sync head=${pr_head_sha_gate}"
    fi
  elif gate_forward_merge_fast_path; then
    # #11599: deterministic-skip-merge routes auto/forward-merge-stable-*
    # heads to a merge commit (never squash) after the required-checks wait.
    DETERMINISTIC_SKIP="true"
    DET_SKIP_REASON="forward_merge_clean"
    SHOULD_RUN="false"
    SKIP_REASON="deterministic_skip_forward_merge_clean"
    echo "AUTOFIX_GATE_DET_SKIP_EVAL pr=${PR_NUMBER} skip=true reason=forward_merge_clean head=${pr_head_sha_gate}"
  else
    # Size check uses the .additions/.deletions totals already
    # returned by the PR-state fetch above (no extra API call).
    # Bash arithmetic test fails open ("not small") if either
    # value is non-numeric.
    SMALL_DIFF="false"
    max_add="${AUTOFIX_SKIP_MAX_ADDITIONS:-10}"
    max_del="${AUTOFIX_SKIP_MAX_DELETIONS:-10}"
    if [ -n "${pr_additions}" ] && [ -n "${pr_deletions}" ] \
      && [ "${pr_additions}" -le "${max_add}" ] 2>/dev/null \
      && [ "${pr_deletions}" -le "${max_del}" ] 2>/dev/null; then
      SMALL_DIFF="true"
    fi

    # Even a size-qualified PR needs path evidence: a two-line
    # instruction change must never bypass review. Fetch once for
    # both branches and reuse the same list for materiality.
    DOC_ONLY="false"
    file_count=""
    pr_files_json=""
    FILES_SKIP_SUPPRESSED="false"
    PROTECTED_SKIP_SUPPRESSED="false"
    # A generator's head ref (see "Generated chore PRs" below) needs the
    # file list too, whatever the size and doc-only settings are.
    generated_chore_ref_kind=""
    if [ "${AUTOFIX_SKIP_GENERATED_CHORE:-true}" != "false" ]; then
      if [[ "${pr_head_ref}" =~ ^auto/validation-selftest-status-[0-9]+-[0-9]+$ ]]; then
        generated_chore_ref_kind="validation_selftest_status"
      elif [[ "${pr_head_ref}" =~ ^auto/workflow-log-analysis-report-[0-9]+-[0-9]+$ ]]; then
        generated_chore_ref_kind="workflow_log_analysis_report"
      elif [[ "${pr_head_ref}" =~ ^auto/issue-pr-audit-report-[0-9]+-[0-9]+$ ]]; then
        # Daily issue/PR audit report (#10153): the report, purged old
        # reports and the audit cursor file only.
        generated_chore_ref_kind="issue_pr_audit_report"
      fi
    fi
    if [ "${SMALL_DIFF}" = "true" ] || [ "${AUTOFIX_SKIP_DOC_ONLY:-true}" != "false" ] || [ -n "${generated_chore_ref_kind}" ]; then
      # Shared, cached read (gate_fetch_pr_files above).
      gate_fetch_pr_files
      # Missing, malformed, partial, or capped API evidence never
      # authorizes a skip. Validate rename sources and destinations.
      if [[ "${pr_changed_files}" =~ ^[1-9][0-9]*$ ]] \
        && [ -n "${pr_files_json}" ] \
        && printf '%s' "${pr_files_json}" | jq -e --argjson expected "${pr_changed_files}" '
          def valid_path:
            type == "string" and length > 0 and
            (startswith("/") | not) and (contains("\\") | not) and
            (test("[[:cntrl:]]") | not) and
            (split("/") | all(. != "" and . != "." and . != ".."));
          type == "array" and length > 0 and length < 3000 and
          length == $expected and length == ([.[].filename] | unique | length) and
          all(.[]; type == "object" and (.filename | valid_path) and
            (.previous_filename == null or (.previous_filename | valid_path)) and
            (.status | type == "string" and length > 0) and
            (.status != "renamed" or (.previous_filename | valid_path)))
        ' >/dev/null 2>&1; then
        file_count="${pr_changed_files}"
        if [ "${AUTOFIX_SKIP_DOC_ONLY:-true}" != "false" ]; then
          DOC_ONLY="true"
          while IFS= read -r fname; do
            base="${fname##*/}"
            lc_fname="${fname,,}"
            lc_base="${base,,}"
            case "${lc_fname}" in
              docs/*) continue ;;
            esac
            case "${lc_base}" in
              *.md|*.txt|*.rst) continue ;;
            esac
            # LICENSE / CHANGELOG: case-insensitive prefix on
            # basename — matches GitHub's own license/changelog
            # detection (recognises license.txt, Changelog.md,
            # LICENCE, etc.).
            case "${lc_base}" in
              license*|changelog*) continue ;;
            esac
            DOC_ONLY="false"
            break
          done < <(printf '%s' "${pr_files_json}" | jq -r '.[].filename' 2>/dev/null || true)
        fi
        while IFS= read -r fname; do
          lc_fname="${fname,,}"
          lc_base="${lc_fname##*/}"
          case "${lc_base}" in
            agents.md|claude.md|unattended_system_instructions.md)
              PROTECTED_SKIP_SUPPRESSED="true" ;;
          esac
          case "${lc_fname}" in
            .github/*|.claude/*|scripts/*|prompts/*|workflow-templates/*|validation/*|ai-memory/*|db/contracts/*)
              PROTECTED_SKIP_SUPPRESSED="true" ;;
          esac
          # Filenames are PR-controlled: executable build/test
          # entry points and configuration must not take either
          # deterministic skip route, even under docs/ or after
          # a rename away from a protected name.
          case "${lc_base}" in
            dockerfile|dockerfile.*|dockerfile-*|*.dockerfile|*.dockerfile.*|*.dockerfile-*|containerfile|containerfile.*|containerfile-*|*.containerfile|*.containerfile.*|*.containerfile-*|.dockerignore|.containerignore|compose.yml|compose.yaml|compose.*.yml|compose.*.yaml|compose-*.yml|compose-*.yaml|docker-compose.yml|docker-compose.yaml|docker-compose.*.yml|docker-compose.*.yaml|docker-compose-*.yml|docker-compose-*.yaml|makefile|makefile.*|gnumakefile|gnumakefile.*|justfile|justfile.*|taskfile|taskfile.*|rakefile|rakefile.*|jenkinsfile|jenkinsfile.*|cmakelists.txt|meson.build|meson_options.txt|pom.xml|build.xml|build.gradle*|settings.gradle*|gradlew|gradlew.bat|gulpfile.*|gruntfile.*|package.json|build|build.bazel|workspace|workspace.bazel|module.bazel|*.bazel|*.bzl|*.mk|*.cmake|*.gradle|*.gradle.kts|requirements*.txt|constraints*.txt|go.mod|go.sum|pipfile|pipfile.lock|*.lock|*.lockb|config|*.config|*.config.*|*.conf|*.ini|*.toml|*.yaml|*.yml|*.json|*.jsonc|*.properties|*.xml|*.tf|*.hcl|.*rc|.*rc.*|.env|.env.*|*.sh|*.bash|*.zsh|*.ps1|*.cmd|*.bat)
              PROTECTED_SKIP_SUPPRESSED="true" ;;
          esac
          # Root build, dependency and lint configuration already
          # recognized by the materiality classifier.
          if [ "${lc_fname}" = "${lc_base}" ]; then
            case "${lc_base}" in
              package.json|pyproject.toml|cargo.toml|go.mod|go.work|makefile|.editorconfig|turbo.json|pytest.ini|tox.ini|noxfile.py|*.config.js|*.config.cjs|*.config.mjs|*.config.ts|package-lock.json|bun.lock|bun.lockb|yarn.lock|pnpm-lock.yaml|cargo.lock|poetry.lock|uv.lock|go.sum|pipfile|pipfile.lock|requirements*.txt|constraints*.txt|.eslintrc*|eslint.config.*|.prettierrc*|.stylelintrc*|stylelint.config.*|ruff.toml|.ruff.toml|.flake8|pylintrc|biome.json|biome.jsonc)
                PROTECTED_SKIP_SUPPRESSED="true" ;;
            esac
          fi
        done < <(printf '%s' "${pr_files_json}" | jq -r '.[] | .filename, (.previous_filename // empty)' 2>/dev/null)
      else
        FILES_SKIP_SUPPRESSED="true"
        echo "AUTOFIX_GATE_DET_SKIP_FILES_UNAVAILABLE pr=${PR_NUMBER} — /files missing, invalid, truncated, or inconsistent with changed_files; running review."
      fi
    fi

    candidate_skip="false"
    candidate_skip_reason=""
    if [ "${DOC_ONLY}" = "true" ]; then
      candidate_skip="true"
      candidate_skip_reason="docs_only"
    elif [ "${SMALL_DIFF}" = "true" ]; then
      candidate_skip="true"
      candidate_skip_reason="small_diff"
    fi

    # Generated chore PRs: the nightly validation self-test status
    # (nightly-validation-selftest.yml) and the workflow log analysis report
    # (scripts/workflow_log_analysis_deliver_report.sh) reach the default
    # branch through a pull request only because that branch requires status
    # checks. The status file is `*.json`, so the protected-path rule kept a
    # two-line generated change on the full reviewer path (PR #9570: ten
    # dispatched review rounds in 26 hours, one of them a 59-minute
    # codex-agent job), and the report took the docs-only skip but then
    # waited on security-audit cycles of a generated document (PR #9636).
    # A PR qualifies only when all of these hold; anything else, including a
    # hand-written PR with the same title, is reviewed as before:
    #   - same-repository head into the default branch;
    #   - the head ref is the generator's own branch name;
    #   - the validated /files list holds nothing but the generator's file(s),
    #     with no rename;
    #   - the PR's author is the pipeline login (the GH_PAT identity);
    #   - the PR does not carry ai:security-pass-failed (a PR audited before
    #     this exemption existed keeps that hold and its review-blocked judge).
    # The skip then needs neither the protected-path exemption nor the
    # single-issue security pass. `[force-review]` / the force-review label,
    # a merge conflict, a failed freshness or final CI marker and the
    # materiality check still send it to review. No extra API call: the
    # author comes from the PR read above, the file list and the pipeline
    # login from the cached reads this block already makes for a candidate.
    # AUTOFIX_SKIP_GENERATED_CHORE=false turns the exemption off.
    GENERATED_CHORE="false"
    generated_chore_kind=""
    if [ -n "${generated_chore_ref_kind}" ] \
      && [ "${FILES_SKIP_SUPPRESSED}" != "true" ] && [ -n "${file_count}" ] \
      && [ -n "${DEFAULT_BRANCH:-}" ] && [ "${pr_base_ref}" = "${DEFAULT_BRANCH}" ] \
      && [ -n "${pr_head_repo}" ] && [ "${pr_head_repo}" = "${REPOSITORY}" ] \
      && [[ ",${pr_labels}," != *,ai:security-pass-failed,* ]]; then
      if [ "${generated_chore_ref_kind}" = "validation_selftest_status" ]; then
        if printf '%s' "${pr_files_json}" | jq -e '
          length == 1 and .[0].filename == "analysis/validation-selftest-status.json"
          and (.[0].status == "modified" or .[0].status == "added")
          and .[0].previous_filename == null' >/dev/null 2>&1; then
          generated_chore_kind="validation_selftest_status"
        fi
      elif [ "${generated_chore_ref_kind}" = "workflow_log_analysis_report" ]; then
        if printf '%s' "${pr_files_json}" | jq -e '
          length > 0 and all(.[];
            (.filename | test("^analysis/workflow-optimization-[0-9]{4}-[0-9]{2}-[0-9]{2}(-[0-9]+)?\\.md$"))
            and (.status == "added" or .status == "modified" or .status == "removed")
            and .previous_filename == null)' >/dev/null 2>&1; then
          generated_chore_kind="workflow_log_analysis_report"
        fi
      elif [ "${generated_chore_ref_kind}" = "issue_pr_audit_report" ]; then
        # The cursor file may be added or modified, never removed.
        if printf '%s' "${pr_files_json}" | jq -e '
          length > 0 and all(.[];
            (((.filename | test("^analysis/issue-pr-audit-[0-9]{4}-[0-9]{2}-[0-9]{2}(-[0-9]+)?\\.md$"))
              and (.status == "added" or .status == "modified" or .status == "removed"))
            or (.filename == "analysis/issue_pr_audit_state.json"
              and (.status == "added" or .status == "modified")))
            and .previous_filename == null)' >/dev/null 2>&1; then
          generated_chore_kind="issue_pr_audit_report"
        fi
      fi
      if [ -n "${generated_chore_kind}" ]; then
        gate_fetch_marker_comments
        if [ -z "${gate_marker_author_login}" ]; then
          echo "AUTOFIX_GATE_GENERATED_CHORE pr=${PR_NUMBER} kind=${generated_chore_kind} outcome=review reason=pipeline_login_unavailable"
        elif [ -z "${pr_author_login}" ] || [ "${pr_author_login}" != "${gate_marker_author_login}" ]; then
          echo "AUTOFIX_GATE_GENERATED_CHORE pr=${PR_NUMBER} kind=${generated_chore_kind} outcome=review reason=author_not_pipeline"
        else
          GENERATED_CHORE="true"
          candidate_skip="true"
          candidate_skip_reason="generated_chore"
          PROTECTED_SKIP_SUPPRESSED="false"
          echo "AUTOFIX_GATE_GENERATED_CHORE pr=${PR_NUMBER} kind=${generated_chore_kind} outcome=skip_candidate files=${file_count}"
        fi
      fi
    fi

    if [ "${candidate_skip}" = "true" ] && [ "${PROTECTED_SKIP_SUPPRESSED}" = "true" ]; then
      echo "AUTOFIX_GATE_DET_SKIP_SUPPRESSED reason=protected_path pr=${PR_NUMBER} candidate=${candidate_skip_reason}"
    fi

    MATERIALITY_SKIP_SUPPRESSED="false"
    case "$(printf '%s' "${AGENTS_MD_MATERIALITY_ENABLED:-0}" | tr '[:upper:]' '[:lower:]')" in
      1|true|yes|on)
        # Keep medium/high material PRs on the codex-agent path so
        # the advisory comment is still reachable when the diff
        # would otherwise short-circuit through deterministic skip.
        # This lightweight gate only has /pulls/{n}/files path data,
        # so it suppresses skip on the path-glob signals that are
        # visible here and fails open for helper-only signals such as
        # repo-verified new top-level directories.
        if [ "${candidate_skip}" = "true" ]; then
          if [ "${FILES_SKIP_SUPPRESSED}" != "true" ]; then
            # Mirror the helper's visible path rules here so the gate
            # only suppresses deterministic skip when the helper would
            # later classify the diff medium/high from PR file paths
            # alone. Repo-verified signals such as new top-level
            # directories remain helper-only and intentionally fail
            # open on the gate path.
            if gate_materiality_json="$(PR_FILES_JSON="${pr_files_json}" python3 - <<'PY'
import json
import os
import sys
from pathlib import PurePosixPath


ROOT_HIGH_PATHS = {"package.json", "pyproject.toml", "Cargo.toml", "go.mod"}
HIGH_BUILD_TEST_BASENAMES = {
    "pytest.ini",
    "tox.ini",
    "noxfile.py",
    "jest.config.js",
    "jest.config.cjs",
    "jest.config.mjs",
    "jest.config.ts",
    "vitest.config.js",
    "vitest.config.cjs",
    "vitest.config.mjs",
    "vitest.config.ts",
    "playwright.config.js",
    "playwright.config.cjs",
    "playwright.config.mjs",
    "playwright.config.ts",
    "cypress.config.js",
    "cypress.config.cjs",
    "cypress.config.mjs",
    "cypress.config.ts",
    "webpack.config.js",
    "webpack.config.cjs",
    "webpack.config.mjs",
    "webpack.config.ts",
    "vite.config.js",
    "vite.config.cjs",
    "vite.config.mjs",
    "vite.config.ts",
    "turbo.json",
    "go.work",
}
MEDIUM_DEPENDENCY_BASENAMES = {
    "package-lock.json",
    "bun.lock",
    "bun.lockb",
    "yarn.lock",
    "pnpm-lock.yaml",
    "Cargo.lock",
    "poetry.lock",
    "uv.lock",
    "go.sum",
    "Pipfile",
    "Pipfile.lock",
}
MEDIUM_LINT_BASENAMES = {
    ".eslintrc",
    ".eslintrc.json",
    ".eslintrc.js",
    ".eslintrc.cjs",
    ".eslintrc.yaml",
    ".eslintrc.yml",
    "eslint.config.js",
    "eslint.config.cjs",
    "eslint.config.mjs",
    "eslint.config.ts",
    ".prettierrc",
    ".prettierrc.json",
    ".prettierrc.js",
    ".prettierrc.cjs",
    ".stylelintrc",
    ".stylelintrc.json",
    ".stylelintrc.js",
    "stylelint.config.js",
    "stylelint.config.cjs",
    "stylelint.config.mjs",
    "stylelint.config.ts",
    "ruff.toml",
    ".ruff.toml",
    ".flake8",
    "pylintrc",
    "biome.json",
    "biome.jsonc",
}
CLIENT_WRAPPER_BASENAMES = {
    "client.py",
    "client.ts",
    "client.js",
    "client.tsx",
    "client.jsx",
    "client.go",
    "client.rb",
    "client.java",
}
CLIENT_WRAPPER_TOKENS = (
    "api_client",
    "api-client",
    "http_client",
    "http-client",
    "github_client",
    "github-client",
    "rest_client",
    "rest-client",
    "sdk_client",
    "sdk-client",
)


def looks_like_client_wrapper(path: str) -> bool:
    pure = PurePosixPath(path)
    basename = pure.name.lower()
    if basename in CLIENT_WRAPPER_BASENAMES:
        parent_parts = [part.lower() for part in pure.parts[:-1]]
        if any(part in {"api", "apis", "client", "clients", "http", "sdk"} for part in parent_parts):
            return True
    if any(token in basename for token in CLIENT_WRAPPER_TOKENS):
        return True
    return False


def classify_path(path: str) -> str:
    pure = PurePosixPath(path)
    basename = pure.name
    if path in ROOT_HIGH_PATHS:
        return "high"
    if path.startswith(".github/workflows/"):
        return "high"
    if "/" not in path and basename in HIGH_BUILD_TEST_BASENAMES:
        return "high"
    if basename in MEDIUM_DEPENDENCY_BASENAMES or (basename.startswith("requirements") and basename.endswith(".txt")) or (basename.startswith("constraints") and basename.endswith(".txt")):
        return "medium"
    if basename in MEDIUM_LINT_BASENAMES:
        return "medium"
    if looks_like_client_wrapper(path):
        return "medium"
    return "low"


payload = os.environ.get("PR_FILES_JSON", "")
entries = json.loads(payload) if payload else json.load(sys.stdin)
paths = []
seen = set()
for entry in entries:
    path = str((entry or {}).get("filename") or "").strip()
    if not path or path in seen:
        continue
    seen.add(path)
    paths.append(path)

materiality = "low"
for path in paths:
    severity = classify_path(path)
    if severity == "high":
        materiality = "high"
        break
    if severity == "medium":
        materiality = "medium"

print(json.dumps({
    # CLAUDE.md §30: an agents.d/*.md fragment documents agents.md.
    "agents_md_changed": "agents.md" in seen or any(
        gate_fragment.startswith("agents.d/") and gate_fragment.endswith(".md") and gate_fragment.count("/") == 1 for gate_fragment in seen
    ),
    "materiality": materiality,
}))
PY
            )"; then
              gate_materiality="$(printf '%s' "${gate_materiality_json}" | jq -r '.materiality // "low"' 2>/dev/null || echo low)"
              gate_agents_changed="$(printf '%s' "${gate_materiality_json}" | jq -r 'if (.agents_md_changed // false) then "true" else "false" end' 2>/dev/null || echo false)"
              if [ "${gate_agents_changed}" != "true" ] && { [ "${gate_materiality}" = "high" ] || [ "${gate_materiality}" = "medium" ]; }; then
                MATERIALITY_SKIP_SUPPRESSED="true"
                echo "AUTOFIX_GATE_DET_SKIP_SUPPRESSED reason=agents_md_materiality pr=${PR_NUMBER} materiality=${gate_materiality} candidate=${candidate_skip_reason}"
              fi
            else
              echo "AUTOFIX_GATE_MATERIALITY_FILES_UNAVAILABLE pr=${PR_NUMBER} candidate=${candidate_skip_reason} — classifier unavailable, keeping deterministic skip fail-open."
            fi
          else
            echo "AUTOFIX_GATE_MATERIALITY_FILES_UNAVAILABLE pr=${PR_NUMBER} candidate=${candidate_skip_reason} — /files fetch failed or empty, keeping deterministic skip fail-open."
          fi
        fi
        ;;
    esac

    # Conflict suppression. The skip path runs no merge-conflict
    # resolution — the codex-agent job's "Detect merge conflicts"
    # step and the resolver behind it are the only entry point, and
    # deterministic skip bypasses that job entirely. So the cheapest
    # PRs, whose only conflict is typically a shared doc, used to
    # stall until the orchestrator stall-recovery cron re-dispatched
    # them with a force-review override. Keeping a conflicted PR on
    # the codex-agent path resolves it in the same run instead.
    #
    # Reviewer spend stays at its floor: review_run_reviewers.sh
    # already drops doc-only and <=lite-LOC diffs to the lite tier,
    # which is every PR that could have qualified for this skip.
    #
    # Fails open in both directions that matter: `mergeable` is
    # computed asynchronously by GitHub and is null on a freshly
    # pushed PR, and an API failure leaves both fields empty — in
    # either case the skip stands, which is exactly today's
    # behaviour. Only an explicit `mergeable=false` (or the
    # unambiguous `mergeable_state=dirty`) suppresses it.
    CONFLICT_SKIP_SUPPRESSED="false"
    if [ "${candidate_skip}" = "true" ] \
      && [ "${AUTOFIX_SKIP_SUPPRESS_ON_CONFLICT:-true}" != "false" ]; then
      if [ "${pr_mergeable}" = "false" ] || [ "${pr_mergeable_state}" = "dirty" ]; then
        CONFLICT_SKIP_SUPPRESSED="true"
        echo "AUTOFIX_GATE_DET_SKIP_SUPPRESSED reason=merge_conflict pr=${PR_NUMBER} mergeable=${pr_mergeable:-unknown} mergeable_state=${pr_mergeable_state:-unknown} candidate=${candidate_skip_reason}"
      fi
    fi

    # Eligible default-branch PRs need the single-issue pass before
    # auto-merge, including tiny and documentation-only diffs. With
    # AUTOFIX_SKIP_RUNS_SECURITY_PASS=true (#8333) the sibling skip job
    # runs the pass and merges only on hold=false; a PR labelled
    # ai:security-pass-failed stays on codex-agent for the review-blocked
    # judge. Otherwise the skip job does not run the pass, so the PR is
    # kept on the codex-agent path as before.
    # A generated chore PR (above) carries no code to audit: it neither
    # needs the pass nor is held on the codex-agent path for it.
    SECURITY_PASS_SKIP_SUPPRESSED="false"
    if [ "${candidate_skip}" = "true" ] && [ "${GENERATED_CHORE}" != "true" ] && [ "${SINGLE_ISSUE_SECURITY_PASS_ENABLED:-false}" != "false" ] \
      && [ -n "${DEFAULT_BRANCH:-}" ] && [ "${pr_base_ref}" = "${DEFAULT_BRANCH}" ] \
      && [ "${pr_head_repo}" = "${REPOSITORY}" ] \
      && ! [[ "${pr_head_ref}" =~ ${ORCH_INTEGRATION_BRANCH_PATTERN:-^orchestrator/project-} ]] \
      && [[ ",${pr_labels}," != *,e2e-smoke-test,* ]]; then
      if [ "${AUTOFIX_SKIP_RUNS_SECURITY_PASS:-false}" != "true" ]; then
        SECURITY_PASS_SKIP_SUPPRESSED="true"
        echo "AUTOFIX_GATE_DET_SKIP_SUPPRESSED reason=single_issue_security_pass pr=${PR_NUMBER} candidate=${candidate_skip_reason}"
      elif [[ ",${pr_labels}," == *,ai:security-pass-failed,* ]]; then
        SECURITY_PASS_SKIP_SUPPRESSED="true"
        echo "AUTOFIX_GATE_DET_SKIP_SUPPRESSED reason=security_pass_failed pr=${PR_NUMBER} candidate=${candidate_skip_reason}"
      else
        DET_SKIP_SECURITY_PASS_REQUIRED="true"
      fi
    fi

    # CI already failed on this head after a freshness update
    # (scripts/review_freshness_ci_failed.sh, Q103): a docs-only or
    # small-diff skip would refuse the merge again with nothing to
    # re-run review. Reuses the marker comments the freshness fast
    # path already read; no extra API call. The fetch is cached, so
    # calling it here only reads when no earlier gate check did. An
    # unreadable comment list cannot rule the marker out, and only
    # the freshness_sync route re-dispatches on failed CI, so it
    # keeps the normal review instead of a skip.
    FRESHNESS_CI_FAILED_SKIP_SUPPRESSED="false"
    if [ "${candidate_skip}" = "true" ]; then
      gate_fetch_marker_comments
    fi
    if [ "${candidate_skip}" = "true" ] && [ "${gate_marker_fetch_state}" != "ok" ]; then
      FRESHNESS_CI_FAILED_SKIP_SUPPRESSED="true"
      echo "AUTOFIX_GATE_DET_SKIP_SUPPRESSED reason=freshness_ci_failed_unverifiable pr=${PR_NUMBER} candidate=${candidate_skip_reason} detail=comments_${gate_marker_fetch_state}"
    elif [ "${candidate_skip}" = "true" ] && [ "${gate_marker_fetch_state}" = "ok" ] \
      && [[ "${pr_head_sha_gate}" =~ ^[0-9a-f]{40}$ ]] \
      && jq -e --arg login "${gate_marker_author_login}" --arg pr "${PR_NUMBER}" --arg head "${pr_head_sha_gate}" '
        [ .[]? | select(type == "object" and (.author_login // "") == $login)
          | (.body // "") | select(type == "string")
          | test("<!-- ai:freshness-ci-failed:v1 pr=" + $pr + " head=" + $head + " -->\\s*$") ] | any' \
        "${gate_marker_comments_file}" >/dev/null 2>&1; then
      FRESHNESS_CI_FAILED_SKIP_SUPPRESSED="true"
      echo "AUTOFIX_GATE_DET_SKIP_SUPPRESSED reason=freshness_ci_failed pr=${PR_NUMBER} candidate=${candidate_skip_reason}"
    elif [ "${candidate_skip}" = "true" ] && [ "${gate_marker_fetch_state}" = "ok" ] \
      && [[ "${pr_head_sha_gate}" =~ ^[0-9a-f]{40}$ ]] \
      && jq -e --arg login "${gate_marker_author_login}" --arg pr "${PR_NUMBER}" --arg head "${pr_head_sha_gate}" '
        [ .[]? | select(type == "object")
          | select(((.author_login // "") | ascii_downcase) == ($login | ascii_downcase)
            or ((.author_login // "") == "github-actions[bot]" and (.author_type // "") == "Bot"))
          | (.body // "") | select(type == "string")
          | test("<!-- ai:(final-ci-failed|final-ci-repair-request):v1 pr=" + $pr + " head=" + $head + " -->\\s*$") ] | any' \
        "${gate_marker_comments_file}" >/dev/null 2>&1; then
      # Final-CI hand-back for this head (final-ci-failure-ci-fix plan,
      # Phase 1): same reasoning as the freshness marker. The review that
      # runs posts a newer clean marker, so the clean same-head skip above
      # ends the repeat.
      FRESHNESS_CI_FAILED_SKIP_SUPPRESSED="true"
      echo "AUTOFIX_GATE_DET_SKIP_SUPPRESSED reason=final_ci_failed pr=${PR_NUMBER} candidate=${candidate_skip_reason}"
    fi

    # #11599: a forward-merge head the fast path rejected with its switch on
    # (extra change, hand-resolved tree, wrong author, failed read) keeps the
    # full review instead of the docs-only / small-diff skip.
    FORWARD_MERGE_SKIP_SUPPRESSED="false"
    if [ "${candidate_skip}" = "true" ] && [ "${gate_forward_merge_rejected:-false}" = "true" ]; then
      FORWARD_MERGE_SKIP_SUPPRESSED="true"
      echo "AUTOFIX_GATE_DET_SKIP_SUPPRESSED reason=forward_merge_not_clean pr=${PR_NUMBER} candidate=${candidate_skip_reason}"
    fi

    if [ "${candidate_skip}" = "true" ] && [ "${MATERIALITY_SKIP_SUPPRESSED}" != "true" ] \
      && [ "${CONFLICT_SKIP_SUPPRESSED}" != "true" ] \
      && [ "${FORWARD_MERGE_SKIP_SUPPRESSED}" != "true" ] \
      && [ "${SECURITY_PASS_SKIP_SUPPRESSED}" != "true" ] \
      && [ "${FRESHNESS_CI_FAILED_SKIP_SUPPRESSED}" != "true" ] \
      && [ "${FILES_SKIP_SUPPRESSED}" != "true" ] \
      && [ "${PROTECTED_SKIP_SUPPRESSED}" != "true" ]; then
      DETERMINISTIC_SKIP="true"
      DET_SKIP_REASON="${candidate_skip_reason}"
      SHOULD_RUN="false"
      SKIP_REASON="deterministic_skip_${candidate_skip_reason}"
    fi

    echo "AUTOFIX_GATE_DET_SKIP_EVAL pr=${PR_NUMBER} files=${file_count:-unavailable} additions=${pr_additions:-?} deletions=${pr_deletions:-?} max_add=${max_add} max_del=${max_del} doc_only=${DOC_ONLY} small_diff=${SMALL_DIFF} skip=${DETERMINISTIC_SKIP} reason=${DET_SKIP_REASON} materiality_suppressed=${MATERIALITY_SKIP_SUPPRESSED} conflict_suppressed=${CONFLICT_SKIP_SUPPRESSED} files_suppressed=${FILES_SKIP_SUPPRESSED} protected_suppressed=${PROTECTED_SKIP_SUPPRESSED}"
  fi
fi

# An ai-sync/stable PR that failed the managed sync check (an off-allowlist
# path, force-review, an unverified helper or an incomplete file list) gets
# the normal review: the deterministic skip would route it to
# deterministic-skip-merge, which the sync check exists to prevent (#7128).
if [ "${workflow_sync_head_unmanaged}" = "true" ] && [ "${DETERMINISTIC_SKIP}" = "true" ]; then
  echo "AUTOFIX_GATE_DET_SKIP_SUPPRESSED reason=workflow_sync_unmanaged pr=${PR_NUMBER} prior_det_skip_reason=${DET_SKIP_REASON}"
  DETERMINISTIC_SKIP="false"
  DET_SKIP_REASON=""
  SHOULD_RUN="true"
  SKIP_REASON=""
fi

# The no-PR claude-branch reviewer-comment route and the deterministic
# doc-only / small-diff skip path are mutually exclusive: without a
# PR, there is nowhere to apply deterministic skip labeling /
# auto-merge. PR-backed claude/** branches are not in this mode and
# follow the same deterministic-skip behavior as other PRs.
if [ "${CLAUDE_BRANCH_REVIEW}" = "true" ] && [ "${DETERMINISTIC_SKIP}" = "true" ]; then
  echo "AUTOFIX_GATE_DET_SKIP_SUPPRESSED reason=claude_branch_review pr=${PR_NUMBER} prior_det_skip_reason=${DET_SKIP_REASON}"
  DETERMINISTIC_SKIP="false"
  DET_SKIP_REASON=""
fi

# Say why (issue #4985, CLAUDE.md §8): exactly one searchable line
# per skip, retaining earlier more detailed lines unchanged.
if [ "${SHOULD_RUN}" != "true" ] && [ "${GATE_SKIP_RECORDED}" != "true" ]; then
  echo "AUTOFIX_GATE_SKIP reason=${SKIP_REASON:-unknown} pr=${PR_NUMBER:-none} head_sha=${pr_head_sha_gate:-${PR_HEAD_SHA:-unknown}}"
fi
# A PR-backed claude/* head skipped on purpose gets one PR comment
# per head, so whoever waits on that PR sees the skip instead of
# waiting for a review that never comes. Only
# skip_ai_marker, and draft_or_skip_ai when the PR is not a draft
# (pr_skip_ai=true): GitHub already shows a draft, and
# ready_for_review starts its review. No label: ai:review-skipped
# means the deterministic doc-only / size skip
# (.github/ai/label_contract.v1.json). Deduped against the workflow
# account's own marker through gate_fetch_marker_comments (shared
# with the marker checks above, CLAUDE.md §15), plus one POST.
# Every failure only warns; the gate outcome never changes.
if [ "${SHOULD_RUN}" != "true" ] && [ "${pr_state}" = "open" ] \
  && [[ "${PR_NUMBER}" =~ ^[0-9]+$ ]] && [[ "${pr_head_sha_gate}" =~ ^[0-9a-f]{40}$ ]] \
  && [[ "${pr_head_ref}" == claude/* ]] \
  && { [ "${SKIP_REASON}" = "skip_ai_marker" ] \
    || { [ "${SKIP_REASON}" = "draft_or_skip_ai" ] && [ "${PR_IS_DRAFT}" != "true" ]; }; }; then
  gate_fetch_marker_comments
  if [ "${gate_marker_fetch_state}" != "ok" ]; then
    echo "::warning::AUTOFIX_GATE_SKIP_NOTICE pr=${PR_NUMBER} head_sha=${pr_head_sha_gate} reason=${SKIP_REASON} posted=false detail=comments_${gate_marker_fetch_state}"
  elif jq -e --arg head "${pr_head_sha_gate}" --arg author "${gate_marker_author_login}" '
      any(.[]; .author_login == $author and
        ((.body // "") | split("\n") | map(select(length > 0)) |
          (.[-1] // "") as $last |
          ($last | test("^<!-- ai:claude-fixer-review-skipped:v1 reason=(skip_ai_marker|draft_or_skip_ai) head=" + $head + " -->$")) and
          (.[0] == ("## Review skipped: `" + ($last | sub("^.* reason="; "") | sub(" head=.*$"; "")) + "`"))))
    ' "${gate_marker_comments_file}" >/dev/null 2>&1; then
    echo "AUTOFIX_GATE_SKIP_NOTICE pr=${PR_NUMBER} head_sha=${pr_head_sha_gate} reason=${SKIP_REASON} posted=false detail=already_posted"
  else
    skip_notice_body_file="${RUNNER_TEMP:-/tmp}/review_gate_skip_notice.md"
    skip_notice_payload_file="${RUNNER_TEMP:-/tmp}/review_gate_skip_notice.json"
    {
      echo "## Review skipped: \`${SKIP_REASON}\`"
      echo
      echo "The review gate skipped head \`${pr_head_sha_gate}\`, so the reviewer panel did not run and no hand-off or auto-merge follows for this head ([workflow run](${GITHUB_SERVER_URL:-https://github.com}/${REPOSITORY}/actions/runs/${GITHUB_RUN_ID:-0}))."
      echo
      if [ "${SKIP_REASON}" = "skip_ai_marker" ]; then
        echo "Why: the PR title contains the skip-AI marker \`[skip ai]\`, or a line of the description holds only that marker. A mention in backticks, in a code block, or mid-sentence does not count."
      else
        echo "Why: the calling workflow passed \`pr_skip_ai=true\`."
      fi
      echo
      echo "To review this head anyway: remove the marker (or the \`pr_skip_ai\` input) and push a new commit, or dispatch the review workflow for this PR (\`internal-review.yml\` here, \`ai-review.yml\` in a consumer repo, with \`pr_number=${PR_NUMBER}\`). A dispatched run does not read the PR text."
      echo
      echo "<!-- ai:claude-fixer-review-skipped:v1 reason=${SKIP_REASON} head=${pr_head_sha_gate} -->"
    } > "${skip_notice_body_file}"
    # The earlier PR fetch established this head for the gate, not
    # for the comment POST: a push may have moved it in between.
    # This read cannot reuse the earlier snapshot; on failure or
    # a moved head, do not publish stale review-skip evidence.
    if ! skip_notice_live_head="$(gh api "repos/${REPOSITORY}/pulls/${PR_NUMBER}" --jq 'if .state == "open" then .head.sha // "" else "" end' 2>/dev/null)" \
      || [ "${skip_notice_live_head}" != "${pr_head_sha_gate}" ]; then
      echo "::warning::AUTOFIX_GATE_SKIP_NOTICE pr=${PR_NUMBER} head_sha=${pr_head_sha_gate} reason=${SKIP_REASON} posted=false detail=head_moved_or_unavailable"
    elif jq -n --rawfile body "${skip_notice_body_file}" '{body: $body}' > "${skip_notice_payload_file}" 2>/dev/null \
      && gh api -X POST "repos/${REPOSITORY}/issues/${PR_NUMBER}/comments" --input "${skip_notice_payload_file}" >/dev/null 2>&1; then
      echo "AUTOFIX_GATE_SKIP_NOTICE pr=${PR_NUMBER} head_sha=${pr_head_sha_gate} reason=${SKIP_REASON} posted=true"
    else
      echo "::warning::AUTOFIX_GATE_SKIP_NOTICE pr=${PR_NUMBER} head_sha=${pr_head_sha_gate} reason=${SKIP_REASON} posted=false detail=post_failed"
    fi
  fi
fi

# ----- Final-CI now-green merge route (issue #10183) -----
# Called only from the final_ci_now_green branch below (SHOULD_RUN already
# false, no repair). Routes the approved head to the deterministic-skip-merge
# job, which runs the base-freshness check (branch update and final CI when
# the base moved), the merge lease, the required-checks wait and the squash
# auto-merge. The det-skip suppressors above only ran for a doc-only /
# small-diff candidate, so each block is recomputed here; the first match
# keeps the #10023 ending. Switch FINAL_CI_NOW_GREEN_MERGE_ENABLED (default
# true): only empty or true routes; any other value warns and counts as off.
# Reads only variables the gate already holds (no API call, CLAUDE.md §14).
# Log: FINAL_CI_NOW_GREEN_MERGE pr=<n> head=<sha> outcome=routed|not_routed ...
gate_final_ci_now_green_merge_route()
{
  local final_ci_now_green_merge_switch final_ci_now_green_merge_block="" final_ci_now_green_merge_detail=""
  final_ci_now_green_merge_switch="$(printf '%s' "${FINAL_CI_NOW_GREEN_MERGE_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')"
  case "${final_ci_now_green_merge_switch}" in
    ''|true) ;;
    false) final_ci_now_green_merge_block="disabled" ;;
    *)
      echo "::warning::FINAL_CI_NOW_GREEN_MERGE_ENABLED has an unrecognised value; the run ends as before. Use true or false."
      final_ci_now_green_merge_block="disabled"
      ;;
  esac
  if [ -z "${final_ci_now_green_merge_block}" ] && [ "${FORCE_REVIEW:-false}" = "true" ]; then
    final_ci_now_green_merge_block="force_review"
  fi
  if [ -z "${final_ci_now_green_merge_block}" ] && [ "${CLAUDE_BRANCH_REVIEW:-false}" = "true" ]; then
    final_ci_now_green_merge_block="claude_branch_review"
  fi
  if [ -z "${final_ci_now_green_merge_block}" ] && [ "${workflow_sync_head_unmanaged:-false}" = "true" ]; then
    final_ci_now_green_merge_block="workflow_sync_unmanaged"
  fi
  # Same conflict test as gate_freshness_sync_fast_path: the skip job runs no
  # conflict resolver. A null/empty mergeable (not computed yet) fails open.
  if [ -z "${final_ci_now_green_merge_block}" ] \
    && { [ "${pr_mergeable:-}" = "false" ] || [ "${pr_mergeable_state:-}" = "dirty" ]; }; then
    final_ci_now_green_merge_block="conflict"
  fi
  # Same single-issue security pass eligibility as gate_freshness_sync_fast_path
  # (#8333): the skip job runs the pass only with AUTOFIX_SKIP_RUNS_SECURITY_PASS.
  # A generated chore PR is exempt, as on the doc-only / small-diff path: it
  # carries no code to audit (GENERATED_CHORE is unset outside the candidate
  # block, hence the default).
  if [ -z "${final_ci_now_green_merge_block}" ] \
    && [ "${GENERATED_CHORE:-false}" != "true" ] \
    && [ "${SINGLE_ISSUE_SECURITY_PASS_ENABLED:-false}" != "false" ] \
    && [ -n "${DEFAULT_BRANCH:-}" ] && [ "${pr_base_ref:-}" = "${DEFAULT_BRANCH}" ] \
    && [ "${pr_head_repo:-}" = "${REPOSITORY:-}" ] \
    && ! [[ "${pr_head_ref:-}" =~ ${ORCH_INTEGRATION_BRANCH_PATTERN:-^orchestrator/project-} ]] \
    && [[ ",${pr_labels:-}," != *,e2e-smoke-test,* ]]; then
    if [ "${AUTOFIX_SKIP_RUNS_SECURITY_PASS:-false}" != "true" ]; then
      final_ci_now_green_merge_block="security_pass"
      final_ci_now_green_merge_detail=" detail=skip_job_pass_off"
    elif [[ ",${pr_labels:-}," == *,ai:security-pass-failed,* ]]; then
      final_ci_now_green_merge_block="security_pass"
      final_ci_now_green_merge_detail=" detail=security_pass_failed"
    else
      DET_SKIP_SECURITY_PASS_REQUIRED="true"
    fi
  fi
  if [ -n "${final_ci_now_green_merge_block}" ]; then
    echo "FINAL_CI_NOW_GREEN_MERGE pr=${PR_NUMBER} head=${pr_head_sha_gate} outcome=not_routed reason=${final_ci_now_green_merge_block}${final_ci_now_green_merge_detail}"
    return 1
  fi
  # gate_freshness_sync_fast_path sets DET_SKIP_SECURITY_PASS_REQUIRED before
  # its helper decides and leaves it set when the helper fails; a generated
  # chore needs no pass, so clear that stale value. A non-chore keeps it.
  if [ "${GENERATED_CHORE:-false}" = "true" ]; then
    DET_SKIP_SECURITY_PASS_REQUIRED="false"
  fi
  DETERMINISTIC_SKIP="true"
  DET_SKIP_REASON="final_ci_now_green"
  echo "FINAL_CI_NOW_GREEN_MERGE pr=${PR_NUMBER} head=${pr_head_sha_gate} outcome=routed det_skip_reason=final_ci_now_green"
  return 0
}

# ----- Final-CI repair (docs/plans/final-ci-failure-ci-fix-plan.md Phase 2) -----
# A run that will review an approved head whose final CI failed runs the
# CI-fix path (review_autofix.yml "Integration post-sync test repair" with
# FINAL_CI_REPAIR=true) instead of the reviewer panel. Output
# final_ci_repair=true only when every condition holds:
#   * FINAL_CI_REPAIR_ENABLED (repo variable, default true) is on;
#   * a trusted hand-back marker names the current head (GH_PAT login or
#     github-actions[bot], as in the same-head skips): ai:final-ci-failed:v1,
#     ai:freshness-ci-failed:v1 (a base-update head, issue #10063), or the
#     review-blocked judge's ai:final-ci-repair-request:v1 (#10063; it also
#     replaces the head-gate condition below and the already_reviewed check,
#     logged as approval=judge). An orchestrator/project-* BASE qualifies, and
#     used-up MAX_AUTOFIX_ITERATIONS / MAX_REVIEW_BLOCKED_RETRIES budgets are
#     not read here; for the first two markers,
#     no GH_PAT-login review output (clean marker, partial marker, failure,
#     changes-lost or no-op comment) is newer than it, so only the
#     hand-back's first review repairs;
#   * the head is not orchestrator/project-* (post_sync_test_repair keeps it);
#   * no trusted ai:final-ci-repair:v1 marker has from=<head> (one attempt
#     per head; a fallback posts repair=none) and fewer than 2 distinct heads
#     were repaired (repair=<sha>) on the PR (Q7: A); a cap logs
#     FINAL_CI_REPAIR ... outcome=skipped reason=head_cap|pr_cap;
#   * the head's newest ai-review/head-gate status is success and was posted
#     by the GH_PAT login;
#   * the head's newest ci/final status by github-actions[bot] is not a
#     success newer than the ai:final-ci-failed:v1 marker (issue #10023).
#     When it is, the run ends here (should_run=false,
#     skip_reason=final_ci_now_green; FINAL_CI_REPAIR ... outcome=skipped
#     reason=final_ci_now_green): the failed attempt turned green, so the
#     marker counts as answered and the approved head is left as it is.
#     With FINAL_CI_NOW_GREEN_MERGE_ENABLED on (default true, issue #10183)
#     the run is also routed to the deterministic-skip-merge job
#     (deterministic_skip=true, det_skip_reason=final_ci_now_green), so the
#     base-freshness check, final CI, merge lease and merge still run; see
#     gate_final_ci_now_green_merge_route for the blocks that keep the
#     old ending.
# final_ci_repair_attempt carries the repair's ordinal (1 or 2) for its
# marker. API cost (CLAUDE.md §15): the comments come from the shared
# gate_fetch_marker_comments read; one GET commits/<head>/statuses runs only
# when every comment-based condition holds (no other gate call reads commit
# statuses); the ci/final check reuses that same single read. Any read or
# parse failure keeps the full review (or the repair, for the ci/final check).
FINAL_CI_REPAIR="false"
FINAL_CI_REPAIR_ATTEMPT=""
final_ci_repair_switch="$(printf '%s' "${FINAL_CI_REPAIR_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')"
if [ "${SHOULD_RUN}" = "true" ] && [ "${final_ci_repair_switch}" != "false" ] \
  && [[ "${PR_NUMBER}" =~ ^[1-9][0-9]*$ ]] && [[ "${pr_head_sha_gate}" =~ ^[0-9a-f]{40}$ ]]; then
  if [ -n "${final_ci_repair_switch}" ] && [ "${final_ci_repair_switch}" != "true" ]; then
    echo "::warning::FINAL_CI_REPAIR_ENABLED has an unrecognised value; the final-CI repair is off. Use true or false."
  else
    gate_fetch_marker_comments
    final_ci_repair_decision=""
    if [ "${gate_marker_fetch_state}" = "ok" ] && [ -n "${gate_marker_author_login}" ]; then
      final_ci_repair_decision="$(FINAL_CI_REPAIR_COMMENTS_FILE="${gate_marker_comments_file}" GATE_HEAD_SHA="${pr_head_sha_gate}" GATE_HEAD_REF="${pr_head_ref}" GATE_PR_NUMBER="${PR_NUMBER}" GATE_MARKER_AUTHOR_LOGIN="${gate_marker_author_login}" python3 - 2>/dev/null <<'PY' || true
# Final-CI repair decision from the shared marker comments (see above).
# Prints `decision=<repair|none|skipped> reason=<token> attempt=<k>`; the
# repair decision also carries `marker_at=<ISO time of the newest marker>`.
import json
import os
import re

head = (os.environ.get("GATE_HEAD_SHA") or "").strip().lower()
head_ref = os.environ.get("GATE_HEAD_REF") or ""
pr = (os.environ.get("GATE_PR_NUMBER") or "").strip()
login = (os.environ.get("GATE_MARKER_AUTHOR_LOGIN") or "").strip().lower()
with open(os.environ["FINAL_CI_REPAIR_COMMENTS_FILE"], encoding="utf-8") as handle:
    comments = json.load(handle)
if not isinstance(comments, list) or not login or not re.fullmatch(r"[0-9a-f]{40}", head) or not re.fullmatch(r"[1-9][0-9]*", pr):
    raise SystemExit(2)
# Hand-back markers for this head (issue #10063 adds the last two):
#   final     ai:final-ci-failed:v1 (scripts/review_final_ci_failed.sh)
#   freshness ai:freshness-ci-failed:v1 (scripts/review_freshness_ci_failed.sh,
#             a base-update head whose CI failed)
#   judge     ai:final-ci-repair-request:v1 (scripts/review_rb_judge.sh, the
#             judge's merge met red required checks; it also stands for the
#             head-gate approval and is not subject to already_reviewed: the
#             judge posts it after the round's outputs, and head_cap plus the
#             judge's one request per head bound it)
marker_res = (
    ("final", re.compile("<!-- ai:final-ci-failed:v1 pr=" + re.escape(pr) + " head=" + re.escape(head) + r" -->\s*$")),
    ("freshness", re.compile("<!-- ai:freshness-ci-failed:v1 pr=" + re.escape(pr) + " head=" + re.escape(head) + r" -->\s*$")),
    ("judge", re.compile("<!-- ai:final-ci-repair-request:v1 pr=" + re.escape(pr) + " head=" + re.escape(head) + r" -->\s*$")),
)
# repair=none records a fallback (no repair pushed): it uses up the head's
# one attempt but not one of the PR's two repairs. repair=infrastructure
# (issue #12882) records a fallback whose test container was killed before
# the named tests ran: it uses up neither. Its writer posts it at most once
# per head; a second kill on that head posts repair=none.
repair_re = re.compile(r"<!-- ai:final-ci-repair:v1 pr=" + re.escape(pr) + r" from=([0-9a-f]{40}) repair=([0-9a-f]{40}|none|infrastructure) attempt=([1-9][0-9]*) -->\s*$")
# A GH_PAT-login comment with one of these ends a review round (a provider
# pause notice does not: no review ran).
OUTPUT_TOKENS = ("<!-- review-autofix-clean:v1 ", "<!-- REVIEW_AUTOFIX_PARTIAL_V1 -->", "review-autofix-failure:v1",
    "Editor changes lost", "Editor no-op suspicious")

def author(comment: dict) -> str:
    return str(comment.get("author_login") or "").strip().lower()

final_at = ""
final_kind = ""
judge_request = False
output_at = ""
tried = set()
repaired = set()
for comment in comments:
    if not isinstance(comment, dict) or not isinstance(comment.get("body"), str):
        continue
    body = comment["body"]
    created_at = str(comment.get("created_at") or "")
    if author(comment) == login or (author(comment) == "github-actions[bot]" and str(comment.get("author_type") or "") == "Bot"):
        for kind, marker_re in marker_res:
            if marker_re.search(body):
                if kind == "judge":
                    judge_request = True
                if not final_at or created_at >= final_at:
                    final_kind = kind
                final_at = max(final_at, created_at)
    if author(comment) != login:
        continue
    match = repair_re.search(body)
    if match:
        # Distinct heads: a retried marker POST must not count twice. An
        # infrastructure fallback counts as neither tried nor repaired.
        if match.group(2) != "infrastructure":
            tried.add(match.group(1))
        if match.group(2) not in ("none", "infrastructure"):
            repaired.add(match.group(1))
    elif any(token in body for token in OUTPUT_TOKENS):
        output_at = max(output_at, created_at)

marker = "judge" if judge_request else (final_kind or "none")
approval = "judge" if judge_request else "head_gate"
if not final_at:
    print("decision=none reason=no_final_ci_marker marker=none approval=none attempt=0")
elif head_ref.startswith("orchestrator/project-"):
    print(f"decision=none reason=orchestrator_head marker={marker} approval={approval} attempt=0")
elif output_at > final_at and not judge_request:
    print(f"decision=none reason=already_reviewed marker={marker} approval={approval} attempt=0")
elif head in tried:
    print(f"decision=skipped reason=head_cap marker={marker} approval={approval} attempt={len(repaired)}")
elif len(repaired) >= 2:
    print(f"decision=skipped reason=pr_cap marker={marker} approval={approval} attempt={len(repaired)}")
else:
    # marker_at (issue #10023) sits before attempt= so the attempt parser,
    # anchored at the end of the line, is unchanged.
    print(f"decision=repair reason=none marker={marker} approval={approval} marker_at={final_at} attempt={len(repaired) + 1}")
PY
)"
    fi
    final_ci_repair_outcome="$(printf '%s' "${final_ci_repair_decision}" | sed -n 's/^decision=\([a-z]*\) .*/\1/p')"
    final_ci_repair_reason="$(printf '%s' "${final_ci_repair_decision}" | sed -n 's/.* reason=\([a-z_]*\) .*/\1/p')"
    final_ci_repair_count="$(printf '%s' "${final_ci_repair_decision}" | sed -n 's/.* attempt=\([0-9]*\)$/\1/p')"
    final_ci_repair_marker="$(printf '%s' "${final_ci_repair_decision}" | sed -n 's/.* marker=\([a-z_]*\) .*/\1/p')"
    final_ci_repair_approval="$(printf '%s' "${final_ci_repair_decision}" | sed -n 's/.* approval=\([a-z_]*\) .*/\1/p')"
    final_ci_repair_marker_at="$(printf '%s' "${final_ci_repair_decision}" | sed -n 's/.* marker_at=\([^ ]*\) .*/\1/p')"
    [[ "${final_ci_repair_marker_at}" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]] || final_ci_repair_marker_at=""
    case "${final_ci_repair_outcome}" in
      repair)
        final_ci_head_gate=""
        if [ "${final_ci_repair_approval}" = "judge" ]; then
          # The review-blocked judge approved this exact head (#10063): its
          # trusted repair request replaces the head-gate status read.
          FINAL_CI_REPAIR="true"
          FINAL_CI_REPAIR_ATTEMPT="${final_ci_repair_count}"
          echo "FINAL_CI_REPAIR pr=${PR_NUMBER} head=${pr_head_sha_gate} outcome=selected attempt=${final_ci_repair_count} marker=${final_ci_repair_marker:-judge} approval=judge"
        else
          # One read: the newest ai-review/head-gate (state, creator) and the
          # newest ci/final posted by github-actions[bot] (state, created_at;
          # scripts/ci_final_status.sh posts it with github.token).
          if ! final_ci_head_gate="$(gh api "repos/${REPOSITORY}/commits/${pr_head_sha_gate}/statuses?per_page=100" \
            --jq '([.[] | select(.context == "ai-review/head-gate")][0] // {}) as $g | ([.[] | select(.context == "ci/final" and (.creator.login // "") == "github-actions[bot]")][0] // {}) as $f | "\($g.state // "none") \($g.creator.login // "-") \($f.state // "none") \($f.created_at // "-")"' 2>/dev/null)"; then
            final_ci_head_gate=""
          fi
          final_ci_status_state="none" final_ci_status_at="-"
          read -r final_ci_head_gate_state final_ci_head_gate_creator final_ci_status_state final_ci_status_at <<< "${final_ci_head_gate:-unreadable - none -}"
          [[ "${final_ci_status_at:-}" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]] || final_ci_status_at=""
          if [ "${final_ci_head_gate_state}" = "success" ] \
            && [ "$(printf '%s' "${final_ci_head_gate_creator}" | tr '[:upper:]' '[:lower:]')" = "$(printf '%s' "${gate_marker_author_login}" | tr '[:upper:]' '[:lower:]')" ] \
            && [ "${final_ci_status_state}" = "success" ] && [ -n "${final_ci_status_at}" ] && [ -n "${final_ci_repair_marker_at}" ] \
            && [[ "${final_ci_status_at}" > "${final_ci_repair_marker_at}" ]]; then
            # Issue #10023 (G1/G2): the failed attempt turned green after the
            # hand-back (e.g. the sweep's cancelled-job re-run passed). The
            # marker counts as answered: no repair, no reviewer panel, and the
            # approved head is left as it is.
            SHOULD_RUN="false"
            SKIP_REASON="final_ci_now_green"
            echo "FINAL_CI_REPAIR pr=${PR_NUMBER} head=${pr_head_sha_gate} outcome=skipped reason=final_ci_now_green"
            # The catch-all AUTOFIX_GATE_SKIP logger ran earlier, while
            # SHOULD_RUN was still true, so it printed nothing for this skip.
            # This echo is the only searchable line for it (issue #4985); no
            # GATE_SKIP_RECORDED is set because nothing reads it after that point.
            echo "AUTOFIX_GATE_SKIP reason=final_ci_now_green pr=${PR_NUMBER} head_sha=${pr_head_sha_gate}"
            # Issue #10183: send the approved head to the merge path. The
            # result never changes SHOULD_RUN (no repair, no panel either way).
            gate_final_ci_now_green_merge_route || true
          elif [ "${final_ci_head_gate_state}" = "success" ] \
            && [ "$(printf '%s' "${final_ci_head_gate_creator}" | tr '[:upper:]' '[:lower:]')" = "$(printf '%s' "${gate_marker_author_login}" | tr '[:upper:]' '[:lower:]')" ]; then
            FINAL_CI_REPAIR="true"
            FINAL_CI_REPAIR_ATTEMPT="${final_ci_repair_count}"
            echo "FINAL_CI_REPAIR pr=${PR_NUMBER} head=${pr_head_sha_gate} outcome=selected attempt=${final_ci_repair_count} marker=${final_ci_repair_marker:-final} approval=head_gate"
          else
            echo "FINAL_CI_REPAIR pr=${PR_NUMBER} head=${pr_head_sha_gate} outcome=skipped reason=head_gate_not_success state=${final_ci_head_gate_state}"
          fi
        fi
        ;;
      skipped)
        echo "FINAL_CI_REPAIR pr=${PR_NUMBER} head=${pr_head_sha_gate} outcome=skipped reason=${final_ci_repair_reason} repairs=${final_ci_repair_count}"
        ;;
      none)
        if [ "${final_ci_repair_reason}" != "no_final_ci_marker" ]; then
          echo "FINAL_CI_REPAIR pr=${PR_NUMBER} head=${pr_head_sha_gate} outcome=skipped reason=${final_ci_repair_reason}"
        fi
        ;;
      *)
        echo "FINAL_CI_REPAIR pr=${PR_NUMBER} head=${pr_head_sha_gate} outcome=error reason=marker_check_failed detail=comments_${gate_marker_fetch_state}"
        ;;
    esac
  fi
fi

# ----- Security-hold resume review runs in full (issue #12765) -----
# Only a full review (no delta base, no resolution-only remerge diff) may
# write the security-hold release (review_security_hold_release_decide in
# scripts/review_apply_fixes.sh), so the review the security-hold sweep
# dispatched is never narrowed to a final-CI repair delta or a merge-resolve
# remerge diff. Active when the terminal skip re-armed for
# security_hold_resume, or the shared marker comments hold a trusted
# `<!-- ai:security-hold-dispatch:v1 head=<this head> ... -->` (last
# non-empty line; pipeline login, or github-actions[bot] with author type Bot)
# with no pipeline review output (editor summary, partial, failure or no-op
# comment) after it. Runs only where the two delta blocks below could apply,
# so it adds no API call (the marker comments are shared). A failed check
# leaves the delta outputs as before (the hold stays, fail closed).
GATE_SECURITY_HOLD_RESUME="false"
if [ "${SHOULD_RUN}" = "true" ] && [ "${FINAL_CI_REPAIR}" != "true" ] \
  && [ "${HEAD_GATE_HELPER_VERIFIED:-false}" = "true" ] \
  && [[ "${PR_NUMBER}" =~ ^[1-9][0-9]*$ ]] && [[ "${pr_head_sha_gate}" =~ ^[0-9a-f]{40}$ ]]; then
  if [ "${TERMINAL_REARM_REASON:-}" = "security_hold_resume" ]; then
    GATE_SECURITY_HOLD_RESUME="true"
  else
    gate_fetch_marker_comments
    if [ "${gate_marker_fetch_state}" = "ok" ] && [ -n "${gate_marker_author_login}" ] \
      && grep -Fq "ai:security-hold-dispatch:v1 head=${pr_head_sha_gate} " "${gate_marker_comments_file}" 2>/dev/null; then
      if [ "$(GATE_SH_HEAD="${pr_head_sha_gate}" GATE_SH_LOGIN="${gate_marker_author_login}" python3 - "${gate_marker_comments_file}" <<'PY' 2>/dev/null
import json
import os
import re
import sys

head = os.environ.get("GATE_SH_HEAD", "")
login = os.environ.get("GATE_SH_LOGIN", "").strip().lower()
try:
    with open(sys.argv[1], encoding="utf-8") as fh:
        comments = json.load(fh)
except (OSError, ValueError):
    comments = []
dispatch_re = re.compile(
    "<!-- ai:security-hold-dispatch:v1 head=" + re.escape(head) + r" followup=(?:0|[1-9][0-9]{0,9}) tracker=(?:0|[1-9][0-9]{0,9}) attempt=[1-9] -->"
)
output_re = re.compile(r"review-autofix-failure:v1|AI review/autofix|AI autofix editor summary|Editor changes lost|Editor no-op suspicious|REVIEW_AUTOFIX_PARTIAL_V1")
dispatch_at = ""
output_at = ""
for comment in comments if isinstance(comments, list) else []:
    if not isinstance(comment, dict) or not isinstance(comment.get("body"), str):
        continue
    author = str(comment.get("author_login") or "").strip().lower()
    created_at = str(comment.get("created_at") or "")
    body = comment["body"]
    if "<!-- ai:security-hold-dispatch:v1 " in body:
        lines = [line.strip() for line in body.splitlines() if line.strip()]
        trusted = (login and author == login) or (author == "github-actions[bot]" and str(comment.get("author_type") or "") == "Bot")
        if trusted and lines and dispatch_re.fullmatch(lines[-1]):
            dispatch_at = max(dispatch_at, created_at)
    elif login and author == login and output_re.search(body):
        output_at = max(output_at, created_at)
print("true" if dispatch_at and not output_at > dispatch_at else "false")
PY
)" = "true" ]; then
        GATE_SECURITY_HOLD_RESUME="true"
      fi
    fi
  fi
  if [ "${GATE_SECURITY_HOLD_RESUME}" = "true" ]; then
    echo "UNREACHABLE_SECURITY_HOLD op=gate_full_review pr=${PR_NUMBER} head=${pr_head_sha_gate} reason=security_hold_resume"
  fi
fi

# ----- Final-CI repair delta review (docs/plans/final-ci-failure-ci-fix-plan.md Phase 3) -----
# A head that is a verified final-CI repair commit (review_head_gate.sh
# final-ci-repair: trusted marker with repair=<head>, single parent `from`,
# pipeline committer, `from` approved by a pipeline head-gate success) is
# reviewed on its own diff: output review_diff_base_sha=<from>, which the
# "Generate diff context" step uses for the reviewer diff and file list.
# The panel, editor and head-gate posting are unchanged (Q8: A).
# Switch: FINAL_CI_REPAIR_DELTA_REVIEW_ENABLED (default true). Cost
# (CLAUDE.md §15): the shared marker comments; the helper's two reads run
# only when a trusted repair marker names the current head. Anything else
# leaves the output empty (full merge-base review).
REVIEW_DIFF_BASE_SHA=""
final_ci_delta_switch="$(printf '%s' "${FINAL_CI_REPAIR_DELTA_REVIEW_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')"
case "${final_ci_delta_switch}" in
  ''|true) final_ci_delta_switch=true ;;
  false) ;;
  *) echo "::warning::FINAL_CI_REPAIR_DELTA_REVIEW_ENABLED has an unrecognised value; repair heads are reviewed in full. Use true or false." ;;
esac
if [ "${SHOULD_RUN}" = "true" ] && [ "${FINAL_CI_REPAIR}" != "true" ] \
  && [ "${final_ci_delta_switch}" = "true" ] && [ "${GATE_SECURITY_HOLD_RESUME:-false}" != "true" ] \
  && [ "${HEAD_GATE_HELPER_VERIFIED:-false}" = "true" ] \
  && [[ "${PR_NUMBER}" =~ ^[1-9][0-9]*$ ]] && [[ "${pr_head_sha_gate}" =~ ^[0-9a-f]{40}$ ]]; then
  gate_fetch_marker_comments
  if [ "${gate_marker_fetch_state}" = "ok" ] && [ -n "${gate_marker_author_login}" ] \
    && grep -Fq "repair=${pr_head_sha_gate} " "${gate_marker_comments_file}" 2>/dev/null; then
    final_ci_delta_out="$(bash .codex-head-gate-src/scripts/review_head_gate.sh final-ci-repair "${REPOSITORY}" "${PR_NUMBER}" \
      "${pr_head_sha_gate}" "${gate_marker_author_login}" "${gate_marker_comments_file}" 2>/dev/null || true)"
    printf '%s\n' "${final_ci_delta_out}" | grep '^REVIEW_HEAD_GATE ' || true
    final_ci_delta_from="$(printf '%s\n' "${final_ci_delta_out}" | sed -n 's/^final_ci_repair_from=\([0-9a-f]\{40\}\)$/\1/p' | tail -n 1)"
    if [[ "${final_ci_delta_from}" =~ ^[0-9a-f]{40}$ ]]; then
      REVIEW_DIFF_BASE_SHA="${final_ci_delta_from}"
    fi
  fi
fi

# ----- Resolution-only review (docs/plans/merge-lease-short-critical-section-plan.md Phase 3, D4) -----
# A head that is a verified [ai-merge-resolve] commit on an approved head
# (review_head_gate.sh merge-resolve: trusted ai:merge-resolve marker with
# resolve=<head>, parents [from, base], pipeline identity, `from` approved by
# a pipeline head-gate success, base parent on the base branch) is reviewed
# on its resolution: output review_remerge_head=<head>, which the "Generate
# diff context" step turns into `git show --remerge-diff` for the reviewers'
# primary diff. The panel, editor and head-gate posting are unchanged.
# Switch: MERGE_RESOLVE_DELTA_REVIEW_ENABLED (default true). The output line
# is written only when set, so with the switch off the outputs equal today's.
# Cost (CLAUDE.md §15): the shared marker comments; the helper's reads run
# only when a trusted marker names the current head.
REVIEW_REMERGE_HEAD=""
merge_resolve_delta_switch="$(printf '%s' "${MERGE_RESOLVE_DELTA_REVIEW_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')"
case "${merge_resolve_delta_switch}" in
  ''|true) merge_resolve_delta_switch=true ;;
  false) ;;
  *) echo "::warning::MERGE_RESOLVE_DELTA_REVIEW_ENABLED has an unrecognised value; resolution heads are reviewed in full. Use true or false." ;;
esac
if [ "${SHOULD_RUN}" = "true" ] && [ "${FINAL_CI_REPAIR}" != "true" ] && [ -z "${REVIEW_DIFF_BASE_SHA}" ] \
  && [ "${merge_resolve_delta_switch}" = "true" ] && [ "${GATE_SECURITY_HOLD_RESUME:-false}" != "true" ] \
  && [ "${HEAD_GATE_HELPER_VERIFIED:-false}" = "true" ] \
  && [[ "${PR_NUMBER}" =~ ^[1-9][0-9]*$ ]] && [[ "${pr_head_sha_gate}" =~ ^[0-9a-f]{40}$ ]]; then
  gate_fetch_marker_comments
  if [ "${gate_marker_fetch_state}" = "ok" ] && [ -n "${gate_marker_author_login}" ] \
    && grep -Fq "resolve=${pr_head_sha_gate} " "${gate_marker_comments_file}" 2>/dev/null; then
    merge_resolve_out="$(bash .codex-head-gate-src/scripts/review_head_gate.sh merge-resolve "${REPOSITORY}" "${PR_NUMBER}" \
      "${pr_head_sha_gate}" "${pr_base_ref_gate:-${pr_base_ref:-}}" "${gate_marker_author_login}" "${gate_marker_comments_file}" 2>/dev/null || true)"
    printf '%s\n' "${merge_resolve_out}" | grep '^REVIEW_HEAD_GATE ' || true
    merge_resolve_from="$(printf '%s\n' "${merge_resolve_out}" | sed -n 's/^merge_resolve_from=\([0-9a-f]\{40\}\)$/\1/p' | tail -n 1)"
    if [[ "${merge_resolve_from}" =~ ^[0-9a-f]{40}$ ]]; then
      REVIEW_REMERGE_HEAD="${pr_head_sha_gate}"
    fi
  fi
fi

echo "should_run=${SHOULD_RUN}" >> "${GITHUB_OUTPUT}"
# ----- Activation-log fast path input (#10489) -----
# Hand the PR facts this script already holds (the PR read above and the
# cached /files list) to review_head_gate.sh activation_log_fast_path through
# a JSON file under RUNNER_TEMP; the helper makes every check and fails
# closed. No API call here (CLAUDE.md §14): an uncached /files list is
# written as null (reason=files_unavailable in the helper). Nothing is
# written unless the verified helper runs, the PR is open, the switch
# REVIEW_ACTIVATION_LOG_FAST_PATH_ENABLED (default true) is on, the
# fingerprint cap did not fire, and the gate would review or skip the head.
activation_log_input_path=""
activation_log_switch="$(printf '%s' "${REVIEW_ACTIVATION_LOG_FAST_PATH_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')"
if [ "${HEAD_GATE_HELPER_VERIFIED:-false}" = "true" ] && [[ "${PR_NUMBER:-}" =~ ^[1-9][0-9]*$ ]] \
  && [ "${pr_state:-}" = "open" ] && [ "${activation_log_switch}" != "false" ] \
  && [ "${FINGERPRINT_CAP:-}" != "true" ] \
  && { [ "${SHOULD_RUN:-}" = "true" ] || [ "${DETERMINISTIC_SKIP:-}" = "true" ]; } \
  && [ -n "${RUNNER_TEMP:-}" ] && [ -d "${RUNNER_TEMP}" ]; then
  activation_log_files_arg="null"
  if [ "${gate_pr_files_fetched:-}" = "true" ] && [ -n "${gate_pr_files_cache:-}" ] \
    && printf '%s' "${gate_pr_files_cache:-}" | jq -e 'type == "array"' >/dev/null 2>&1; then
    activation_log_files_arg="${gate_pr_files_cache:-}"
  fi
  activation_log_force_title="false"
  if printf '%s' "${pr_title_cached:-}" | grep -Fq "[force-review]"; then
    activation_log_force_title="true"
  fi
  activation_log_input_path="${RUNNER_TEMP}/review_gate_activation_log_${GITHUB_RUN_ID:-0}_${GITHUB_RUN_ATTEMPT:-0}.json"
  if ! printf '%s' "${activation_log_files_arg}" | jq -c \
    --arg pr "${PR_NUMBER:-}" --arg state "${pr_state:-}" --arg draft "${pr_draft_gate:-true}" \
    --arg base_ref "${pr_base_ref:-}" --arg default_branch "${DEFAULT_BRANCH:-}" \
    --arg base_retargeted "${pr_base_retargeted:-}" --arg head_repo "${pr_head_repo_gate:-}" \
    --arg repo "${REPOSITORY:-}" --arg head_sha "${pr_head_sha_gate:-}" \
    --arg changed_files "${pr_changed_files:-}" --arg labels "${pr_labels:-}" \
    --arg mergeable "${pr_mergeable:-}" --arg mergeable_state "${pr_mergeable_state:-}" \
    --arg force_title "${activation_log_force_title}" '
      {pr: ($pr | tonumber), state: $state, draft: ($draft != "false"),
        base_ref: $base_ref, default_branch: $default_branch, base_retargeted: $base_retargeted,
        head_repo: $head_repo, repo: $repo, head_sha: $head_sha,
        changed_files: (if ($changed_files | test("^[0-9]+$")) then ($changed_files | tonumber) else null end),
        labels: ($labels | split(",") | map(select(. != ""))),
        mergeable: $mergeable, mergeable_state: $mergeable_state,
        force_review_title: ($force_title == "true"), files: .}' \
    > "${activation_log_input_path}" 2>/dev/null; then
    rm -f -- "${activation_log_input_path}" 2>/dev/null || true
    activation_log_input_path=""
  fi
fi
echo "activation_log_input_file=${activation_log_input_path}" >> "${GITHUB_OUTPUT}"
echo "post_merge_dispatch=${POST_MERGE_DISPATCH}" >> "${GITHUB_OUTPUT}"
echo "skip_reason=${SKIP_REASON}" >> "${GITHUB_OUTPUT}"
# Issue #12039: a later skip must not hand a re-arm reason to codex-agent.
if [ "${SHOULD_RUN}" != "true" ]; then
  TERMINAL_REARM_REASON=""
fi
echo "terminal_rearm_reason=${TERMINAL_REARM_REASON}" >> "${GITHUB_OUTPUT}"
echo "deterministic_skip=${DETERMINISTIC_SKIP}" >> "${GITHUB_OUTPUT}"
echo "det_skip_reason=${DET_SKIP_REASON}" >> "${GITHUB_OUTPUT}"
echo "claude_branch_review=${CLAUDE_BRANCH_REVIEW}" >> "${GITHUB_OUTPUT}"
echo "force_full_review_tier=${FORCE_FULL_REVIEW_TIER}" >> "${GITHUB_OUTPUT}"
# Propagate head ref so downstream jobs (deterministic-skip-merge)
# can apply the same head-ref-keyed auto-merge suppressors without
# repeating the /pulls/{n} fetch above (§15 API hygiene). May be
# empty on the invalid-PR-number branch; deterministic-skip-merge
# refuses merge authorization when the head ref is unavailable.
echo "head_ref=${pr_head_ref}" >> "${GITHUB_OUTPUT}"
# Bind downstream deterministic-skip merge authorization to the
# exact head evaluated by this gate. Consumers fail closed when the
# authenticated PR metadata did not provide a head SHA.
echo "head_sha=${pr_head_sha_gate}" >> "${GITHUB_OUTPUT}"
echo "auto_merge_enabled=${pr_auto_merge_enabled}" >> "${GITHUB_OUTPUT}"
echo "review_checkout_sha=${review_checkout_sha}" >> "${GITHUB_OUTPUT}"
echo "retargeted_base_ref=${pr_base_ref_gate}" >> "${GITHUB_OUTPUT}"
echo "retargeted_base_updated_at=${pr_updated_at_gate}" >> "${GITHUB_OUTPUT}"
echo "base_retargeted=${pr_base_retargeted}" >> "${GITHUB_OUTPUT}"
echo "base_sha=${pr_base_sha_gate}" >> "${GITHUB_OUTPUT}"
echo "final_ci_repair=${FINAL_CI_REPAIR}" >> "${GITHUB_OUTPUT}"
echo "final_ci_repair_attempt=${FINAL_CI_REPAIR_ATTEMPT}" >> "${GITHUB_OUTPUT}"
echo "review_diff_base_sha=${REVIEW_DIFF_BASE_SHA}" >> "${GITHUB_OUTPUT}"
if [ -n "${REVIEW_REMERGE_HEAD}" ]; then
  echo "review_remerge_head=${REVIEW_REMERGE_HEAD}" >> "${GITHUB_OUTPUT}"
fi
printf 'post_merge_pr_text_json=%s\n' "${POST_MERGE_PR_TEXT_JSON}" >> "${GITHUB_OUTPUT}"
printf 'post_merge_linked_issues_json=%s\n' "${POST_MERGE_LINKED_ISSUES_JSON}" >> "${GITHUB_OUTPUT}"
echo "post_merge_validate_context_definitely_empty=${POST_MERGE_VALIDATE_CONTEXT_DEFINITELY_EMPTY}" >> "${GITHUB_OUTPUT}"
echo "fingerprint_cap=${FINGERPRINT_CAP}" >> "${GITHUB_OUTPUT}"
echo "fingerprint_cap_fp=${FINGERPRINT_CAP_FP}" >> "${GITHUB_OUTPUT}"
echo "fingerprint_cap_reason=${FINGERPRINT_CAP_REASON}" >> "${GITHUB_OUTPUT}"
echo "fingerprint_cap_count=${FINGERPRINT_CAP_COUNT}" >> "${GITHUB_OUTPUT}"
echo "fingerprint_cap_max=${FINGERPRINT_CAP_MAX}" >> "${GITHUB_OUTPUT}"
echo "fingerprint_cap_already_applied=${FINGERPRINT_CAP_ALREADY_APPLIED}" >> "${GITHUB_OUTPUT}"
echo "fingerprint_cap_non_retryable=${FINGERPRINT_CAP_NON_RETRYABLE}" >> "${GITHUB_OUTPUT}"
echo "fingerprint_cap_marker_author_login=${gate_marker_author_login}" >> "${GITHUB_OUTPUT}"
echo "force_rb_judge_conflict_skip=${FORCE_RB_JUDGE_CONFLICT_SKIP}" >> "${GITHUB_OUTPUT}"
# Skip-path security pass (#8333). Written only with the switch on, so a
# run with AUTOFIX_SKIP_RUNS_SECURITY_PASS unset or false keeps today's
# outputs. The PR payload is the subset of /pulls/{n} the pass reads, built
# from the PR read above (no extra API call).
if [ "${AUTOFIX_SKIP_RUNS_SECURITY_PASS:-false}" = "true" ]; then
  DET_SKIP_SECURITY_PASS="false"
  DET_SKIP_SECURITY_PASS_PR_JSON=""
  if [ "${DETERMINISTIC_SKIP}" = "true" ] && [ "${DET_SKIP_SECURITY_PASS_REQUIRED}" = "true" ]; then
    DET_SKIP_SECURITY_PASS="true"
    DET_SKIP_SECURITY_PASS_PR_JSON="$(jq -cn \
      --arg state "${pr_state}" --arg base "${pr_base_ref}" --arg head_ref "${pr_head_ref}" \
      --arg head_sha "${pr_head_sha_gate}" --arg head_repo "${pr_head_repo}" --arg labels "${pr_labels}" \
      '{state: $state, base: {ref: $base}, head: {ref: $head_ref, sha: $head_sha, repo: {full_name: $head_repo}}, labels: ($labels | split(",") | map(select(length > 0) | {name: .}))}')"
    echo "AUTOFIX_GATE_DET_SKIP_SECURITY_PASS pr=${PR_NUMBER} candidate=${DET_SKIP_REASON} route=skip_job"
  fi
  echo "det_skip_security_pass=${DET_SKIP_SECURITY_PASS}" >> "${GITHUB_OUTPUT}"
  printf 'det_skip_security_pass_pr_json=%s\n' "${DET_SKIP_SECURITY_PASS_PR_JSON}" >> "${GITHUB_OUTPUT}"
fi
