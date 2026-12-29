#!/usr/bin/env bash
# Body of the implement.yml step "Approval automation-path hold preflight"
# (issue #10930, incident #10910), moved here verbatim so the step body no
# longer counts against the implement.yml size guard (the expanded text that
# tests/test_heal_isolated_editor.py measures). The step runs this file with a
# plain bash call from the trusted pre-editor copy in
# IMPLEMENT_STAGED_SUPPORT_RUN_DIR (never a workspace copy); a missing or
# symlinked copy makes the step log `skipped helper_unavailable` and continue.
#
# Environment (all set by implement.yml): ISSUE_NUMBER, APPROVAL_COMMENT_ID,
# ISSUE_COMMENTS_FILE, AUTOMATION_PATH_GRANT_FILE (or RUNTIME_DIR),
# ALLOW_WORKFLOW_EDITS, HEAL_ROUTE, GITHUB_REPOSITORY, GITHUB_ENV,
# IMPLEMENT_STAGED_SUPPORT_RUN_DIR, SUPPORT_SCRIPTS_DIR, GH_TOKEN and the
# comment-signing variables, IMPLEMENT_APPROVAL_HOLD_PREFLIGHT_ENABLED
# (default true). It can only refuse earlier: it never writes a grant, and
# every error fails open to the unchanged commit-time guard.
set -euo pipefail
source "${SUPPORT_SCRIPTS_DIR:-scripts}/gh_helpers.sh" 2>/dev/null || true
type gh_retry &>/dev/null || gh_retry() { "$@"; }
hold_issue="$(printf '%s' "${ISSUE_NUMBER:-}" | tr -cd '0-9')"
hold_log() { echo "IMPLEMENT_APPROVAL_HOLD_PREFLIGHT outcome=$1 issue=${hold_issue:-none} reason=$2 paths=$3"; }
hold_switch="$(printf '%s' "${IMPLEMENT_APPROVAL_HOLD_PREFLIGHT_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')"
case "${hold_switch}" in
  false|0|no|off) hold_log skipped disabled 0; exit 0 ;;
esac
if [ "${HEAL_ROUTE:-false}" = "true" ]; then
  # Heal issues are scoped by their heal scope marker, not files_touched.
  hold_log skipped heal_route 0
  exit 0
fi
if [ -z "${hold_issue}" ]; then
  hold_log none no_hold 0
  exit 0
fi
# trusted / event_key / is_plan / hold_marker are copied word for
# word from plan.yml "Auto-approve clear plan"; only trusted authors'
# markers for this issue, posted after the newest trusted plan at or
# before the approval, count. heal_scope_* holds are skipped.
hold_json="$(jq -c --arg issue "${hold_issue}" --arg approval "${APPROVAL_COMMENT_ID:-}" '
  def trusted: ((.user.login // "" | test("\\[bot\\]$")) or ((.author_association // "") | IN("OWNER", "MEMBER", "COLLABORATOR")));
  def event_key: [(.created_at // ""), ((.id // .databaseId // 0) | tonumber? // 0)];
  def is_plan: ((.body // "") | test("(^|\n)\\s*implementation\\s+plan\\b"; "i"));
  def hold_marker: ((.body // "") | (capture("<!-- ai:automation-path-plan-hold:v1 issue=(?<issue>[0-9]+) reason=(?<reason>[a-z_]+) source=(?<source>[a-z]+) paths=(?<paths>[A-Za-z0-9+/=]*) -->") // null));
  def decode_paths: ((try (@base64d | fromjson) catch null)
    | if type == "array" and all(.[]; type == "string") then . else null end);
  def exact_path: (length > 0 and length <= 512 and (test("[[:cntrl:]]") | not)
    and (startswith("/") | not) and (endswith("/") | not) and (test("[*?\\[]") | not)
    and (split("/") | all(. != "." and . != "..")));
  ([.[] | select(((.id // "") | tostring) == $approval) | event_key] | first) as $ak
  | ([.[] | select(trusted and is_plan) | select($ak == null or (event_key <= $ak))] | max_by(event_key)) as $plan
  | [.[] | select(trusted) | . as $c | hold_marker as $m
      | select($m != null and $m.issue == $issue and ($plan == null or (($c | event_key) > ($plan | event_key))))
      | select($m.reason | startswith("heal_scope_") | not)
      | ($m.paths | decode_paths)]
  | ([.[] | select(. != null) | .[]] | unique) as $paths
  | {markers: length, unreadable: (map(select(. == null)) | length), paths: $paths,
      exact: [$paths[] | select(exact_path)]}
' "${ISSUE_COMMENTS_FILE:-/nonexistent}" 2>/dev/null)" || hold_json=""
hold_markers="$(printf '%s' "${hold_json}" | jq -r '.markers // 0' 2>/dev/null)" || hold_markers=0
if [ -z "${hold_json}" ] || ! [[ "${hold_markers}" =~ ^[0-9]+$ ]] || [ "${hold_markers}" -eq 0 ]; then
  hold_log none no_hold 0
  exit 0
fi
if [ "$(printf '%s' "${hold_json}" | jq -r '.unreadable')" = "${hold_markers}" ]; then
  hold_log skipped marker_unreadable 0
  exit 0
fi
hold_exact_filter='.exact[]'
if [ "${ALLOW_WORKFLOW_EDITS:-false}" != "true" ]; then
  # "Protect workflow files from implementation edits" discards
  # .github/workflows edits before the commit guard runs, so that
  # guard never refuses them; leave them out here as well.
  hold_exact_filter='.exact[] | select(startswith(".github/workflows/") | not)'
fi
if [ "${GITHUB_REPOSITORY:-}" != "shubhodeep1/coding-workflows" ]; then
  # Consumer repos: scripts/implement_commit_changes.sh never stages
  # prompts/, .github/prompts/, .github/scripts/ or the fetched helpers
  # listed in scripts/.gitignore (all of scripts/ without that file),
  # so the commit guard never refuses them; leave them out here too.
  hold_skip_json='["prompts",".github/prompts",".github/scripts","scripts"]'
  if [ -f scripts/.gitignore ] && [ ! -L scripts/.gitignore ]; then
    hold_skip_json="$(jq -R -s -c '["prompts", ".github/prompts", ".github/scripts"]
      + [split("\n")[] | select(length > 0 and (startswith("#") | not)) | "scripts/" + rtrimstr("/")]' \
      scripts/.gitignore 2>/dev/null)" || hold_skip_json=""
    [ -n "${hold_skip_json}" ] || hold_skip_json='["prompts",".github/prompts",".github/scripts","scripts"]'
  fi
  hold_exact_filter="${hold_exact_filter} | select(. as \$p | ${hold_skip_json} | any(. as \$e | \$p == \$e or (\$p | startswith(\$e + \"/\"))) | not)"
fi
hold_exact_count="$(printf '%s' "${hold_json}" | jq -r "[${hold_exact_filter}] | length")"
if [ "${hold_exact_count}" -eq 0 ]; then
  # Directory and glob entries can never be granted through
  # files_touched; the hold comment says to reply /approved for them.
  hold_log skipped no_exact_paths 0
  exit 0
fi
hold_helper="${IMPLEMENT_STAGED_SUPPORT_RUN_DIR:-scripts}/files_touched_scope_guard.py"
if [ ! -f "${hold_helper}" ] || [ -L "${hold_helper}" ]; then
  hold_log skipped helper_unavailable "${hold_exact_count}"
  exit 0
fi
hold_staged_file="$(mktemp "${TMPDIR:-/tmp}/implement-hold-staged.XXXXXX")"
hold_error_file="$(mktemp "${TMPDIR:-/tmp}/implement-hold-error.XXXXXX")"
trap 'rm -f "${hold_staged_file}" "${hold_error_file}"' EXIT
printf '%s' "${hold_json}" | jq -r "${hold_exact_filter}" > "${hold_staged_file}"
hold_rc=0
# Same arguments as the commit-time guard in
# scripts/implement_commit_changes.sh; secrets are not passed in.
hold_denied="$(env -u GH_TOKEN -u AI_COMMENT_SIGNING_SECRET -u AI_COMMENT_JOB_TOKEN PYTHONDONTWRITEBYTECODE=1 \
  python3 -I -B "${hold_helper}" \
  --check-automation-paths --staged-file "${hold_staged_file}" \
  --automation-grant-file "${AUTOMATION_PATH_GRANT_FILE:-${RUNTIME_DIR:-/nonexistent}/automation_path_grant.json}" \
  --allow-workflow-edits "${ALLOW_WORKFLOW_EDITS:-false}" --issue-number "${hold_issue}" \
  2> "${hold_error_file}")" || hold_rc=$?
if [ "${hold_rc}" -eq 0 ]; then
  hold_log cleared granted "${hold_exact_count}"
  exit 0
fi
if [ "${hold_rc}" -ne 30 ] || [ -z "$(printf '%s' "${hold_denied}" | tr -d '[:space:]')" ]; then
  hold_log skipped helper_failed "${hold_exact_count}"
  exit 0
fi
hold_reason="$(grep -m1 '^reason=' "${hold_error_file}" | cut -d= -f2 | tr -cd 'a-z_' || true)"
[ -n "${hold_reason}" ] || hold_reason="guard_refused"
case "${hold_reason}" in
  grant_unavailable|grant_error|grant_issue_mismatch|identity_unavailable)
    # A missing or unreadable grant (the --emit-automation-grant
    # fallback record has issue_number null, so it reads as
    # grant_issue_mismatch) or a failed pipeline-login read is an
    # error, not a decision: fail open and let the commit guard decide.
    hold_log skipped helper_failed "${hold_exact_count}"
    exit 0 ;;
esac
hold_denied_json="$(printf '%s\n' "${hold_denied}" | jq -R -s -c 'split("\n") | map(select(length > 0))')"
hold_count="$(printf '%s' "${hold_denied_json}" | jq -r 'length')"
hold_body="$(jq -rn --argjson paths "${hold_denied_json}" --arg issue "${hold_issue}" \
  --arg reason "${hold_reason}" --arg approval "$(printf '%s' "${APPROVAL_COMMENT_ID:-}" | tr -cd '0-9')" '
    # Keep @ and + (the guard _PLAN_GRANT_SEGMENT_RE accepts them) so the
    # listed lines match the denied paths exactly; both are inert here.
    ($paths | map(gsub("[^A-Za-z0-9._/@+-]"; ""))) as $safe
    | ([range(0; $paths | length) | ($paths[.] | length) - ($safe[.] | length)] | add // 0) as $dropped
    | [
        "**Implementation not started: the automation-path hold on this plan is still open.**",
        "",
        "Reason: `\($reason)`",
        "",
        (if ($reason | IN("path_not_granted", "no_allowlist", "malformed_allowlist"))
          then "Add these exact lines to the `files_touched` list in the issue body (an OWNER, MEMBER or COLLABORATOR must author the issue), then reply `/approved` again."
          else "The implement automation-path guard would refuse these files, so the run stopped before the agent." end),
        # Static text only (#11465): say which footer line an origin_unverified
        # issue is missing; nothing from the untrusted issue body reaches it.
        (if $reason == "origin_unverified" then
          "",
          "The source of this pipeline-written issue could not be verified. A review-blocked re-issue must name the issue or PR it replaces in its \"Review-blocked reissue metadata\" footer with the line `- Replaces: #<issue or PR number>`; a review-blocked follow-up needs `- Parent issue: #<n>`. A footer without that number keeps this hold for good: `/approved` alone does not clear it, and a trusted OWNER, MEMBER or COLLABORATOR can file the remaining work as a new issue. If the footer names a source that could not be read (for example a temporary GitHub API failure), reply `/approved` again to retry the check."
          else empty end),
        "",
        "```",
        ($safe[:50] | map("- " + .) | join("\n")),
        "```",
        (if ($paths | length) > 50 then "... and \(($paths | length) - 50) more" else empty end),
        (if $dropped > 0 then "_(\($dropped) unsafe character(s) removed for display)_" else empty end),
        "",
        "<!-- ai:approval-hold-preflight:v1 issue=\($issue) approval=\(if $approval == "" then "none" else $approval end) paths=\($paths | length) -->"
      ] | join("\n")
  ')"
if ! gh_retry gh api "repos/${GITHUB_REPOSITORY}/issues/${hold_issue}/comments" -f body="${hold_body}" >/dev/null 2>&1; then
  echo "::warning::Could not post the approval hold preflight comment for issue #${hold_issue}."
fi
echo "SKIP_IMPLEMENT=true" >> "$GITHUB_ENV"
echo "RESTORE_AWAITING_APPROVAL_ON_SKIP=true" >> "$GITHUB_ENV"
echo "AI_PHASE_GATE_V1 phase=implement gate=approval_hold_preflight reason=${hold_reason} outcome=skip issue=${hold_issue}"
hold_log refused "${hold_reason}" "${hold_count}"
