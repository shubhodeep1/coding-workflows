#!/usr/bin/env bash
# review_commit_changes.sh — stage + commit editor output in review_autofix.yml.
#
# Extracted from the "Commit changes" step of review_autofix.yml because a
# single `run:` block exceeded GitHub Actions' 21,000-char template-expression
# limit (the limit applies per-`run:` block because each block is compiled as
# an expression template). Keeping the logic in a file lets it grow without
# re-approaching the limit.
#
# Inputs (environment):
#   CAN_PUSH                          "true" if the branch is writable; other values short-circuit.
#   COMMITTED_FILES_FILE              Path where a per-line list of committed paths is written.
#   IS_WORKFLOW_SOURCE_REPO           "true" on the coding-workflows repo itself.
#   ALLOW_WORKFLOW_EDITS              "true" to allow editor changes under .github/workflows.
#   AUTOFIX_PARTIAL_FINALIZE_VALIDATION_TAIL_CAN_COMPLETE
#                                    "false" to suppress commit/push because the
#                                    existing validation tail cannot finish safely.
#   AUTOFIX_PARTIAL_FINALIZE_WITHHELD_REASON
#                                    Machine-readable reason for the findings-only
#                                    partial-finalize fallback.
#   WRITE_GUARDS_ENABLED              "true" to enforce write-guard policy; false logs a bypass and continues.
#   RUNTIME_DIR                       Ephemeral per-run directory.
#   PRE_EDITOR_STATE_FILE             Optional snapshot of pre-editor tree state.
#   PRE_EDITOR_DIFF_BASELINE_FILE     Optional pre-editor baseline diff file.
#   PRE_EDITOR_UNTRACKED_FILE         Optional sorted NUL-delimited list of paths
#                                     that were untracked before the editor ran
#                                     (both repo kinds). Consumer repos use it to keep
#                                     editor-created files and remove only
#                                     pre-existing strays; absent → legacy
#                                     delete-all-new-files behaviour.
#   REVIEW_REMOVED_NEW_FILES_FILE     Optional output path (default
#                                     ${RUNTIME_DIR}/review_removed_new_files.txt)
#                                     listing "<path>\t<reason>" for every new
#                                     file the consumer cleanup removed; exported
#                                     to $GITHUB_ENV for the changes-lost comment.
#   LAST_RUN_DIFF_FILE                Diff from previous autofix iteration.
#   EDITOR_SUMMARY_FILE               Editor-produced summary (used by overlap validation).
#   REVIEW_LEDGER_PATH                Path to review-issue ledger (defaults to .ai/review_issue_ledger/pr-${PR_NUMBER}.txt). Gitignored; persisted across autofix iterations via actions/cache in review_autofix.yml.
#   GH_PAT                            GitHub token used to rewrite the origin remote URL.
#   GITHUB_REPOSITORY                 owner/repo slug (auto-set by GitHub Actions).
#
# Outputs:
#   $GITHUB_ENV:     DID_COMMIT, LEDGER_ONLY_COMMIT, LEDGER_ONLY_COMMIT_STRICT.
#   $GITHUB_OUTPUT:  did_commit, ledger_only_commit, ledger_only_commit_strict.
#
#   LEDGER_ONLY_COMMIT signals "this commit should NOT trigger an rb_judge
#   rerun" and is `true` for BOTH (a) the commit's only tracked path is the
#   review-issue ledger, AND (b) the editor's per-file audit reports the
#   autofix loop has converged (applied=0, already_applied≥1).  Existing
#   consumers (auto-merge, retrigger-guard, continuation-dispatch skip) read
#   this flag.
#
#   LEDGER_ONLY_COMMIT_STRICT signals ONLY (a) — the commit's tracked paths
#   equal the ledger path.  Callers that need to know "did the editor's
#   productive edits actually land?" (the EDITOR_CHANGES_LOST detector in
#   review_autofix.yml) MUST read this strict flag; reading
#   LEDGER_ONLY_COMMIT causes a false positive when the audit-convergence
#   branch fires on a commit that DID land real source-file edits
#   (bitsafe.io PR #177 / run 25653654000).
#   ${COMMITTED_FILES_FILE}:  one "- <path>" line per committed file, or a single marker line.
#
# Failure modes:
#   - Exits non-zero on untracked-removal failure or overlap-validation block.
#   - Exits 0 (no-op) when CAN_PUSH != "true" or nothing is staged.

set -euo pipefail

_review_commit_script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${_review_commit_script_dir}/write_guard.sh"

if [ -z "${COMMITTED_FILES_FILE:-}" ]; then
  if [ -n "${RUNTIME_DIR:-}" ] && [ -d "${RUNTIME_DIR}" ]; then
    COMMITTED_FILES_FILE="${RUNTIME_DIR}/committed_files.txt"
    echo "::warning::COMMITTED_FILES_FILE was unset; defaulting to ${COMMITTED_FILES_FILE}."
  else
    echo "::error::COMMITTED_FILES_FILE is required when RUNTIME_DIR is unavailable."
    exit 1
  fi
fi

# Diagnostic: working tree state at the start of this step.
# Pairs with the "checkpoint=editor_exit" group emitted at the
# end of review_apply_fixes.sh.  If editor_exit shows edits but
# commit_step_start shows a clean tree, the reversion happens
# at the step boundary (runner transition) and no logic inside
# this step can recover.  See PR #1255.
echo "::group::Working tree state (checkpoint=commit_step_start)"
printf 'timestamp=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
_cp_status="$(git status --porcelain 2>/dev/null || true)"
if [ -n "${_cp_status}" ]; then
  printf '%s\n' "${_cp_status}" | head -n 40 || true
  _cp_status_lines="$(printf '%s\n' "${_cp_status}" | wc -l | tr -d '[:space:]' || echo 0)"
  [ "${_cp_status_lines:-0}" -gt 40 ] && echo "[truncated: ${_cp_status_lines} total porcelain lines]"
else
  echo "(clean)"
fi
echo "--- git diff --stat HEAD ---"
_cp_diffstat="$(git diff --stat HEAD 2>/dev/null || true)"
if [ -n "${_cp_diffstat}" ]; then
  printf '%s\n' "${_cp_diffstat}" | head -n 40 || true
  _cp_diffstat_lines="$(printf '%s\n' "${_cp_diffstat}" | wc -l | tr -d '[:space:]' || echo 0)"
  [ "${_cp_diffstat_lines:-0}" -gt 40 ] && echo "[truncated: ${_cp_diffstat_lines} total diffstat lines]"
fi
echo "::endgroup::"

echo "DID_COMMIT=false" >> "$GITHUB_ENV"
echo "did_commit=false" >> "$GITHUB_OUTPUT"
echo "LEDGER_ONLY_COMMIT=false" >> "$GITHUB_ENV"
echo "ledger_only_commit=false" >> "$GITHUB_OUTPUT"
echo "LEDGER_ONLY_COMMIT_STRICT=false" >> "$GITHUB_ENV"
echo "ledger_only_commit_strict=false" >> "$GITHUB_OUTPUT"

if [ "${CAN_PUSH:-false}" != "true" ]; then
  echo "Skipping commit/push: branch is not writable from this workflow."
  echo "- commit skipped (branch is not writable from this workflow)" > "${COMMITTED_FILES_FILE}"
  exit 0
fi

# Consumer-updater PRs (update_workflows.yml pull-request delivery, #7004):
# only the updater writes their branch and only its verify job may merge them.
# An editor commit would land an unverified head under that job's auto-merge.
if [[ "${TARGET_BRANCH:-}" =~ ^auto/update-workflows-[0-9a-f]{12}(-r[2-5])?$ ]]; then
  echo "AUTOFIX_COMMIT_SKIPPED pr=${PR_NUMBER:-unknown} reason=updater_pr_verify_job_owns_branch"
  # Discard the withheld edits and tell the editor-changes-lost detector they
  # were withheld on purpose (otherwise every run is reported as lost edits).
  git reset --hard HEAD >/dev/null 2>&1 || true
  git clean -ffd -e .ai -e .serena -e scripts -e prompts -e .github/ai -e .github/scripts \
    -e .github/prompts -e .codex-workflow-src -e .codex-workflow-src-main >/dev/null 2>&1 || true
  echo "AUTOFIX_UPDATER_COMMIT_WITHHELD=true" >> "$GITHUB_ENV"
  echo "- commit skipped (consumer-updater branch; only the updater writes it)" > "${COMMITTED_FILES_FILE}"
  exit 0
fi

if [ "${AUTOFIX_PARTIAL_FINALIZE_REQUESTED:-false}" = "true" ] && [ "${AUTOFIX_PARTIAL_FINALIZE_VALIDATION_TAIL_CAN_COMPLETE:-true}" != "true" ]; then
  withheld_reason="${AUTOFIX_PARTIAL_FINALIZE_WITHHELD_REASON:-validation_tail_incomplete}"
  echo "Partial finalize findings-only fallback: discarding local edits before commit (${withheld_reason})."
  git reset --hard HEAD >/dev/null 2>&1 || true
  # Keep this list aligned with any persisted review/runtime directories that
  # must survive a findings-only partial-finalize cleanup.
  git clean -ffdx \
    -e .ai \
    -e .serena \
    -e scripts \
    -e prompts \
    -e .github/ai \
    -e .github/scripts \
    -e .github/prompts \
    -e .codex-workflow-src \
    -e .codex-workflow-src-main >/dev/null 2>&1 || true
  echo "- none (edits withheld for safety: ${withheld_reason})" > "${COMMITTED_FILES_FILE}"
  exit 0
fi

rm -f "${COMMITTED_FILES_FILE}"

# --- Claude twin parity guard (issue #10386) begin ---
# The review editor may edit workflow-templates/.claude/<rel> but never its
# live twin .claude/<rel> (the sandbox excludes .claude/**). On PR #10252 the
# editor's first-round template edit left the pair different, the parity test
# went red in the final CI, and no later round could fix it. Before staging,
# restore to the reviewed head (HEAD) every template whose pair was identical
# there, whose live twin the PR changed, and which the edit now leaves
# different (sync_claude_live_copies.py review-guard). The editor's other
# edits are kept; the post-summary step reports the withheld paths through the
# review_editor_sandbox_path_excluded marker. A missing helper, base or any
# helper error pushes as before. REVIEW_CLAUDE_TWIN_PARITY_GUARD_ENABLED=false
# (default true) restores today's behaviour.
#
# Issue #11344: with REVIEW_CLAUDE_TWIN_MIRROR_ENABLED (default true) the
# guard mirrors each listed template edit byte-for-byte (exec bit included)
# to its live twin `.claude/<rel>` and stages both, instead of withholding
# it. A deterministic copy, not the model, writes the live file. It mirrors
# only where the `.claude` live-copy pre-merge hold covers this repository
# (CLAUDE_LIVE_COPY_PREMERGE_HOLD_ENABLED on, GITHUB_REPOSITORY matching
# CLAUDE_LIVE_COPY_PREMERGE_HOLD_REPOSITORY, MERGE_LEASE_ENABLED on), so a
# person still releases every mirrored live change: the commit carries one
# `AI-Claude-Live-Mirror: .claude/<rel>` trailer per mirrored path and the
# hold (sync_claude_live_copies.py premerge-hold) holds the PR on it.
# Otherwise (reason mirror_hold_unavailable), for a path outside
# ^[A-Za-z0-9._/-]{1,200}$ or with `..` (mirror_path_unsupported), a
# deleted, symlinked or non-regular template or live copy, a symlinked
# parent, or any copy/stage/verify error (mirror_failed, live copy restored)
# the edit is withheld as before. Mirrored live paths are listed in
# ${RUNTIME_DIR}/review_claude_twin_mirrored.txt; while mirroring is active
# the staged write-guard check admits exactly those `.claude/` paths
# (WRITE_GUARD_REVIEW_CLAUDE_LIVE_ALLOW_FILE).
#
# Issue #11999: the sandbox exclusion is not a guarantee that the live twin is
# clean. In run 51743366668 the editor/repair turn edited a twin pair together
# (live `.claude/docs/...` and its template), review-guard did not list it
# (the pair was not left different), the live path was staged, the write
# guard blocked it as claude_live_not_mirrored and the `exit 1` dropped every
# other editor edit (editor_changes_lost). So, while mirroring is active (the
# only case the allow-list is set), every dirty live `.claude/<rel>` path the
# mirror did not write is restored to HEAD before staging, together with its
# dirty template, and reported as withheld (`outcome=withheld_path`,
# `reason=live_edit_not_mirrored` when no earlier reason is set). An
# untracked live file is removed only when the pre-editor untracked snapshot
# exists and does not list it (the editor created it); otherwise it is left
# to the write guard, which stays the backstop. A failed restore or removal
# fails the step closed below (summary `outcome=error`, `reason=restore_failed`
# when no earlier reason is set). This pass is controlled by
# REVIEW_CLAUDE_TWIN_MIRROR_ENABLED (and the pre-merge hold conditions), not
# by REVIEW_CLAUDE_TWIN_PARITY_GUARD_ENABLED: it runs whenever the live
# allow-list is set, which that switch has never turned off.
#
# Issue #12205: the review-guard pass sees only the editor's edits in this
# round, so a template change the implementation commit brought in (PR #12177)
# left the live copy behind, the editor declined it as "sandbox-excluded path"
# and the round ended review_editor_sandbox_path_excluded. While mirroring is
# active (and the guard resolved its base and helper), the step also mirrors,
# through review_twin_mirror_one, every pair `sync_claude_live_copies.py
# review-implementer-mirror` lists: the PR changed the template but not the
# live copy, the pair was identical at the merge base and is identical, with
# the same live entry, at the PR base SHA and at origin/${GITHUB_BASE_REF}
# when that resolves. It runs in a round where the editor changed nothing too
# (the mirror alone makes a commit, with the usual trailers, so the pre-merge
# hold still waits for a person). Pairs that already differed are left alone.
# Any failure (helper error, invalid path, mirror failure) mirrors nothing for
# that pair and keeps the guard's reason; one
# `REVIEW_CLAUDE_TWIN_PARITY phase=implementer_mirror` line reports the pass.
REVIEW_CLAUDE_TWIN_WITHHELD_COUNT=0
REVIEW_CLAUDE_TWIN_MIRRORED_COUNT=0
review_twin_withheld_file="${RUNTIME_DIR:-${TMPDIR:-/tmp}}/review_claude_twin_withheld.txt"
review_twin_mirrored_file="${RUNTIME_DIR:-${TMPDIR:-/tmp}}/review_claude_twin_mirrored.txt"
review_twin_live_allow_file=""
review_twin_pr="${PR_NUMBER:-}"
[[ "${review_twin_pr}" =~ ^[0-9]+$ ]] || review_twin_pr="unknown"
review_twin_outcome="skipped"
review_twin_reason="none"
rm -f -- "${review_twin_withheld_file}" "${review_twin_mirrored_file}" 2>/dev/null || true
review_twin_switch="${REVIEW_CLAUDE_TWIN_PARITY_GUARD_ENABLED:-true}"
review_twin_flag_off()
{
  case "$(printf '%s' "${1:-}" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')" in
    false|0|no|off) return 0 ;;
  esac
  return 1
}
review_twin_mirror_switch="${REVIEW_CLAUDE_TWIN_MIRROR_ENABLED:-true}"
review_twin_mirror_active="false"
if ! review_twin_flag_off "${review_twin_mirror_switch}"; then
  review_twin_mirror_active="unavailable"
  review_twin_hold_repo="${CLAUDE_LIVE_COPY_PREMERGE_HOLD_REPOSITORY:-shubhodeep1/coding-workflows}"
  if ! review_twin_flag_off "${CLAUDE_LIVE_COPY_PREMERGE_HOLD_ENABLED:-true}" \
    && ! review_twin_flag_off "${MERGE_LEASE_ENABLED:-true}" \
    && [ -n "${GITHUB_REPOSITORY:-}" ] \
    && { [ "${review_twin_hold_repo}" = "*" ] || [ "${review_twin_hold_repo,,}" = "${GITHUB_REPOSITORY,,}" ]; }; then
    review_twin_mirror_active="true"
  fi
fi
# `review_twin_mirror_one <template path>`: 0 when the template was copied to
# its live twin and both are staged with identical bytes and exec bit; 1
# otherwise (nothing mirrored; a live copy written before a failure is
# restored to HEAD, and a failed restore counts in review_twin_restore_failed).
# `review_twin_owner_x <file>`: prints `x` when the owner exec bit is set.
review_twin_owner_x()
{
  if [ -n "$(find "$1" -prune -perm -u=x -print 2>/dev/null)" ]; then
    printf 'x'
  else
    printf '-'
  fi
}
review_twin_mirror_one()
{
  local mirror_template="$1" mirror_rel mirror_live mirror_dir mirror_part mirror_tmp=""
  mirror_rel="${mirror_template#workflow-templates/.claude/}"
  mirror_live=".claude/${mirror_rel}"
  if ! [[ "${mirror_rel}" =~ ^[A-Za-z0-9._/-]{1,200}$ ]] || [[ "${mirror_rel}" == *..* ]]; then
    review_twin_reason="mirror_path_unsupported"
    return 1
  fi
  if [ ! -f "${mirror_template}" ] || [ -L "${mirror_template}" ] || [ ! -f "${mirror_live}" ] || [ -L "${mirror_live}" ]; then
    review_twin_reason="mirror_path_unsupported"
    return 1
  fi
  mirror_dir="$(dirname -- "${mirror_live}")"
  mirror_part="${mirror_dir}"
  while [ -n "${mirror_part}" ] && [ "${mirror_part}" != "." ] && [ "${mirror_part}" != "/" ]; do
    if [ -L "${mirror_part}" ] || [ ! -d "${mirror_part}" ]; then
      review_twin_reason="mirror_path_unsupported"
      return 1
    fi
    mirror_part="$(dirname -- "${mirror_part}")"
  done
  # The exec bit is read from the mode (owner x, as git records it), not with
  # `[ -x ]`, whose access() check is false on a noexec mount.
  local mirror_template_x
  mirror_template_x="$(review_twin_owner_x "${mirror_template}")"
  if mirror_tmp="$(mktemp "${mirror_dir}/.review-twin-mirror.XXXXXX" 2>/dev/null)" \
    && cat -- "${mirror_template}" > "${mirror_tmp}" \
    && if [ "${mirror_template_x}" = "x" ]; then chmod 0755 -- "${mirror_tmp}"; else chmod 0644 -- "${mirror_tmp}"; fi \
    && mv -f -- "${mirror_tmp}" "${mirror_live}" \
    && GIT_LITERAL_PATHSPECS=1 git add -- "${mirror_template}" "${mirror_live}" >/dev/null 2>&1 \
    && cmp -s -- "${mirror_template}" "${mirror_live}" \
    && [ "$(review_twin_owner_x "${mirror_live}")" = "${mirror_template_x}" ]; then
    return 0
  fi
  [ -z "${mirror_tmp}" ] || rm -f -- "${mirror_tmp}" 2>/dev/null || true
  review_twin_reason="mirror_failed"
  if ! GIT_LITERAL_PATHSPECS=1 git restore --source=HEAD --staged --worktree -- "${mirror_live}" >/dev/null 2>&1; then
    review_twin_restore_failed=$((${review_twin_restore_failed:-0} + 1))
    echo "REVIEW_CLAUDE_TWIN_PARITY phase=commit pr=${review_twin_pr} outcome=restore_failed path=${mirror_live}"
  fi
  return 1
}
# Issue #11999: `review_twin_withhold_unmirrored_one <path>` puts one dirty
# path back to the reviewed head. 0: withheld (restored from HEAD, or an
# editor-created untracked/staged-new file removed); 2: left alone (not at
# HEAD and the pre-editor untracked snapshot is missing or lists it); 1:
# failed (counted in review_twin_restore_failed, which fails the step closed).
review_twin_withhold_unmirrored_one()
{
  local withhold_path="$1"
  if git cat-file -e "HEAD:${withhold_path}" 2>/dev/null; then
    if GIT_LITERAL_PATHSPECS=1 git restore --source=HEAD --staged --worktree -- "${withhold_path}" >/dev/null 2>&1; then
      return 0
    fi
  else
    if [ ! -f "${PRE_EDITOR_UNTRACKED_FILE:-/nonexistent}" ] \
      || grep -zqxF -- "${withhold_path}" "${PRE_EDITOR_UNTRACKED_FILE}"; then
      return 2
    fi
    if GIT_LITERAL_PATHSPECS=1 git rm -q --cached --ignore-unmatch -- "${withhold_path}" >/dev/null 2>&1 \
      && rm -f -- "${withhold_path}"; then
      return 0
    fi
  fi
  review_twin_restore_failed=$((${review_twin_restore_failed:-0} + 1))
  [ "${review_twin_reason}" != "none" ] || review_twin_reason="restore_failed"
  echo "REVIEW_CLAUDE_TWIN_PARITY phase=commit pr=${review_twin_pr} outcome=restore_failed path=$(printf '%q' "${withhold_path}")"
  return 1
}
review_twin_base="$(printf '%s' "${REVIEW_TWIN_PARITY_BASE_SHA:-}" | tr -d '[:space:]' | tr 'A-F' 'a-f')"
if ! [[ "${review_twin_base}" =~ ^[0-9a-f]{40}$ ]]; then
  review_twin_base=""
  if [ -n "${GITHUB_BASE_REF:-}" ] && git check-ref-format --branch "${GITHUB_BASE_REF}" >/dev/null 2>&1; then
    review_twin_base="$(git merge-base HEAD "origin/${GITHUB_BASE_REF}" 2>/dev/null || true)"
    [[ "${review_twin_base}" =~ ^[0-9a-f]{40}$ ]] || review_twin_base=""
  fi
fi
review_twin_head="$(git rev-parse --verify -q HEAD 2>/dev/null || true)"
# Only the trusted support copy, never the PR worktree's scripts/.
review_twin_helper=""
for review_twin_candidate in "${_review_commit_script_dir}/sync_claude_live_copies.py" \
  "${GITHUB_WORKSPACE:-}/.codex-workflow-src/scripts/sync_claude_live_copies.py"; do
  if [[ "${review_twin_candidate}" == /* ]] && [ -f "${review_twin_candidate}" ] && [ ! -L "${review_twin_candidate}" ]; then
    review_twin_helper="${review_twin_candidate}"
    break
  fi
done
review_twin_restore_failed=0
# --- Claude live follow-after-merge (issue #12798) begin ---
# `.md` files under `.claude/commands/` and `.claude/docs/` that are not in
# .github/ai/claude_template_divergence.json follow their template after the
# merge (sync-claude-live-copies.yml). Before the twin guard, the trusted
# helper's `follow-normalize` keeps a follow-class edit on the template and
# puts the live half back to its merge-base content (move, never drop), and
# lists on stdout: `admit .claude/<rel>` (a divergent live edit, kept and
# trailered so the pre-merge hold waits for a person), `mirror
# workflow-templates/.claude/<rel>` (a guarded pair the editor edited alike:
# the live half is rewritten by review_twin_mirror_one, trailer and hold stay)
# and `restored .claude/<rel>` (a live copy put back that now differs from the
# reviewed head, admitted without a trailer). Active only with
# CLAUDE_LIVE_FOLLOW_AFTER_MERGE_ENABLED (default true) where the pre-merge
# hold covers this repository; a helper error logs `CLAUDE_LIVE_FOLLOW
# phase=review outcome=error` and today's flow runs unchanged.
review_follow_active="false"
review_follow_ran="false"
review_follow_admitted_file="${RUNTIME_DIR:-${TMPDIR:-/tmp}}/review_claude_live_admitted.txt"
review_follow_restored_file="${RUNTIME_DIR:-${TMPDIR:-/tmp}}/review_claude_follow_restored.txt"
review_follow_paths_file="${RUNTIME_DIR:-${TMPDIR:-/tmp}}/review_claude_follow_paths.txt"
review_follow_allow_file="${RUNTIME_DIR:-${TMPDIR:-/tmp}}/review_claude_live_allow.txt"
rm -f -- "${review_follow_admitted_file}" "${review_follow_restored_file}" "${review_follow_paths_file}" "${review_follow_allow_file}" 2>/dev/null || true
review_follow_hold_repo="${CLAUDE_LIVE_COPY_PREMERGE_HOLD_REPOSITORY:-shubhodeep1/coding-workflows}"
if ! review_twin_flag_off "${CLAUDE_LIVE_FOLLOW_AFTER_MERGE_ENABLED:-true}" \
  && ! review_twin_flag_off "${CLAUDE_LIVE_COPY_PREMERGE_HOLD_ENABLED:-true}" \
  && [ -n "${GITHUB_REPOSITORY:-}" ] \
  && { [ "${review_follow_hold_repo}" = "*" ] || [ "${review_follow_hold_repo,,}" = "${GITHUB_REPOSITORY,,}" ]; }; then
  review_follow_active="true"
fi
# `review_follow_valid_rel <rel>`: 0 for a pair-relative path the helper may name.
review_follow_valid_rel()
{
  [[ "$1" =~ ^[A-Za-z0-9._/-]{1,200}$ ]] || return 1
  case "/$1/" in
    */../*|*/./*|*//*) return 1 ;;
  esac
  return 0
}
if [ "${review_follow_active}" = "true" ]; then
  if [ -z "${review_twin_base}" ] || ! [[ "${review_twin_head}" =~ ^[0-9a-f]{40}$ ]]; then
    echo "CLAUDE_LIVE_FOLLOW phase=review outcome=skipped moved=0 restored=0 kept=0 reason=base_unavailable"
  elif [ -z "${review_twin_helper}" ]; then
    echo "CLAUDE_LIVE_FOLLOW phase=review outcome=skipped moved=0 restored=0 kept=0 reason=helper_absent"
  else
    review_follow_out_file="$(mktemp "${TMPDIR:-/tmp}/review-claude-follow.XXXXXX" 2>/dev/null || true)"
    if [ -z "${review_follow_out_file}" ]; then
      echo "CLAUDE_LIVE_FOLLOW phase=review outcome=error moved=0 restored=0 kept=0 reason=tmpfile_error"
    elif PYTHONDONTWRITEBYTECODE=1 PYTHONSAFEPATH=1 python3 -I -B "${review_twin_helper}" --root "$(pwd -P)" follow-normalize \
      --phase review --base "${review_twin_base}" --reviewed-head "${review_twin_head}" \
      --head-ref "${HEAD_REF:-${PR_HEAD_REF:-${GITHUB_HEAD_REF:-}}}" --head-repo "${PR_HEAD_REPO:-}" \
      --repository "${GITHUB_REPOSITORY}" --paths-out "${review_follow_paths_file}" > "${review_follow_out_file}"; then
      review_follow_ran="true"
      : > "${review_follow_admitted_file}" 2>/dev/null || true
      : > "${review_follow_restored_file}" 2>/dev/null || true
      while IFS=' ' read -r review_follow_action review_follow_path; do
        [ -n "${review_follow_action}" ] || continue
        case "${review_follow_action}:${review_follow_path}" in
          admit:.claude/*|restored:.claude/*)
            if ! review_follow_valid_rel "${review_follow_path#.claude/}"; then
              echo "CLAUDE_LIVE_FOLLOW phase=review action=invalid_path path=$(printf '%q' "${review_follow_path}")"
              continue
            fi
            if [ "${review_follow_action}" = "admit" ]; then
              printf '%s\n' "${review_follow_path}" >> "${review_follow_admitted_file}"
            else
              printf '%s\n' "${review_follow_path}" >> "${review_follow_restored_file}"
            fi
            ;;
          mirror:workflow-templates/.claude/*)
            review_follow_rel="${review_follow_path#workflow-templates/.claude/}"
            if ! review_follow_valid_rel "${review_follow_rel}"; then
              echo "CLAUDE_LIVE_FOLLOW phase=review action=invalid_path path=$(printf '%q' "${review_follow_path}")"
              continue
            fi
            # Mirroring writes a live copy, so only where the pre-merge hold
            # covers it (review_twin_mirror_active); otherwise today's rule.
            [ "${review_twin_mirror_active}" = "true" ] || continue
            if GIT_LITERAL_PATHSPECS=1 git restore --source=HEAD --staged --worktree -- ".claude/${review_follow_rel}" >/dev/null 2>&1 \
              && review_twin_mirror_one "${review_follow_path}"; then
              printf '%s\n' ".claude/${review_follow_rel}" >> "${review_twin_mirrored_file}"
              REVIEW_CLAUDE_TWIN_MIRRORED_COUNT=$((REVIEW_CLAUDE_TWIN_MIRRORED_COUNT + 1))
              echo "REVIEW_CLAUDE_TWIN_PARITY phase=commit pr=${review_twin_pr} outcome=mirrored_path path=.claude/${review_follow_rel} source=guarded_alike"
            fi
            ;;
          *)
            echo "CLAUDE_LIVE_FOLLOW phase=review action=invalid_line action_token=$(printf '%q' "${review_follow_action}")"
            ;;
        esac
      done < "${review_follow_out_file}"
      if [ -f "${review_follow_paths_file}" ] && [ ! -L "${review_follow_paths_file}" ] && [ -n "${GITHUB_ENV:-}" ]; then
        echo "REVIEW_CLAUDE_FOLLOW_PATHS_FILE=${review_follow_paths_file}" >> "$GITHUB_ENV"
      fi
    else
      echo "CLAUDE_LIVE_FOLLOW phase=review outcome=error moved=0 restored=0 kept=0 reason=helper_error"
    fi
    [ -z "${review_follow_out_file}" ] || rm -f "${review_follow_out_file}"
  fi
fi
review_follow_skip_args=()
if [ "${review_follow_ran}" = "true" ]; then
  review_follow_skip_args=(--skip-follow-class)
fi
# --- Claude live follow-after-merge (issue #12798) end ---
if [ "${review_twin_switch,,}" = "false" ]; then
  review_twin_reason="switch_off"
else
  if [ -z "${review_twin_base}" ] || ! [[ "${review_twin_head}" =~ ^[0-9a-f]{40}$ ]]; then
    review_twin_reason="base_unavailable"
  elif [ -z "${review_twin_helper}" ]; then
    review_twin_reason="helper_absent"
  else
    review_twin_out_file="$(mktemp "${TMPDIR:-/tmp}/review-claude-twin.XXXXXX" 2>/dev/null || true)"
    review_twin_restore_failed="${review_twin_restore_failed:-0}"
    if [ -z "${review_twin_out_file}" ]; then
      review_twin_outcome="error"
      review_twin_reason="tmpfile_error"
    elif PYTHONDONTWRITEBYTECODE=1 PYTHONSAFEPATH=1 python3 -I -B "${review_twin_helper}" --root "$(pwd -P)" review-guard \
      --reviewed-head "${review_twin_head}" --base "${review_twin_base}" ${review_follow_skip_args[@]+"${review_follow_skip_args[@]}"} > "${review_twin_out_file}"; then
      review_twin_outcome="clean"
      # review_twin_reason is sticky on purpose: the final line reports any
      # per-path problem even when other paths were withheld.
      while IFS= read -r review_twin_path; do
        [ -n "${review_twin_path}" ] || continue
        review_twin_path_ok="true"
        case "${review_twin_path}" in
          workflow-templates/.claude/?*) ;;
          *) review_twin_path_ok="false" ;;
        esac
        # `..` only as a path component, matching _review_guard_valid_path in
        # sync_claude_live_copies.py (a name such as a..b.md is valid). A
        # backslash is printable ASCII the helper accepts, and the literal
        # pathspec restores it, so it is not rejected here either: a listed
        # path the shell skipped would be committed with a withheld count of 0.
        case "${review_twin_path}" in
          ..|../*|*/../*|*/..|/*) review_twin_path_ok="false" ;;
        esac
        if printf '%s' "${review_twin_path}" | LC_ALL=C grep -q '[^[:print:]]'; then
          review_twin_path_ok="false"
        fi
        if [ "${review_twin_path_ok}" != "true" ]; then
          review_twin_reason="invalid_path"
          echo "REVIEW_CLAUDE_TWIN_PARITY phase=commit pr=${review_twin_pr} outcome=invalid_path path=$(printf '%q' "${review_twin_path}")"
          continue
        fi
        if [ "${review_twin_mirror_active}" = "true" ]; then
          if review_twin_mirror_one "${review_twin_path}"; then
            printf '%s\n' ".claude/${review_twin_path#workflow-templates/.claude/}" >> "${review_twin_mirrored_file}"
            REVIEW_CLAUDE_TWIN_MIRRORED_COUNT=$((REVIEW_CLAUDE_TWIN_MIRRORED_COUNT + 1))
            echo "REVIEW_CLAUDE_TWIN_PARITY phase=commit pr=${review_twin_pr} outcome=mirrored_path path=.claude/${review_twin_path#workflow-templates/.claude/}"
            continue
          fi
        elif [ "${review_twin_mirror_active}" = "unavailable" ]; then
          review_twin_reason="mirror_hold_unavailable"
        fi
        if GIT_LITERAL_PATHSPECS=1 git restore --source=HEAD --staged --worktree -- "${review_twin_path}" >/dev/null 2>&1; then
          printf '%s\n' "${review_twin_path}" >> "${review_twin_withheld_file}"
          REVIEW_CLAUDE_TWIN_WITHHELD_COUNT=$((REVIEW_CLAUDE_TWIN_WITHHELD_COUNT + 1))
          echo "REVIEW_CLAUDE_TWIN_PARITY phase=commit pr=${review_twin_pr} outcome=withheld_path path=${review_twin_path}"
        else
          review_twin_reason="restore_failed"
          review_twin_restore_failed=$((review_twin_restore_failed + 1))
          echo "REVIEW_CLAUDE_TWIN_PARITY phase=commit pr=${review_twin_pr} outcome=restore_failed path=${review_twin_path}"
        fi
      done < "${review_twin_out_file}"
      if [ "${REVIEW_CLAUDE_TWIN_WITHHELD_COUNT}" -gt 0 ]; then
        review_twin_outcome="withheld"
      elif [ "${review_twin_reason}" != "none" ]; then
        review_twin_outcome="error"
      elif [ "${REVIEW_CLAUDE_TWIN_MIRRORED_COUNT}" -gt 0 ]; then
        review_twin_outcome="mirrored"
      fi
    else
      review_twin_outcome="error"
      review_twin_reason="helper_error"
    fi
    [ -z "${review_twin_out_file}" ] || rm -f "${review_twin_out_file}"
    # Issue #12205: mirror template edits the implementation commit brought in
    # (the pair listed by `review-implementer-mirror`). Any failure mirrors
    # nothing for that pair (the template is already committed, so nothing is
    # withheld) and keeps the guard's own reason on the summary line.
    if [ "${review_twin_mirror_active}" = "true" ]; then
      review_twin_impl_saved_reason="${review_twin_reason}"
      review_twin_impl_restore_failed_before="${review_twin_restore_failed:-0}"
      review_twin_impl_outcome="none"
      review_twin_impl_reason="none"
      review_twin_impl_listed=0
      review_twin_impl_mirrored=0
      review_twin_impl_args=(--reviewed-head "${review_twin_head}" --base "${review_twin_base}" ${review_follow_skip_args[@]+"${review_follow_skip_args[@]}"})
      if [ -n "${GITHUB_BASE_REF:-}" ] && git check-ref-format --branch "${GITHUB_BASE_REF}" >/dev/null 2>&1; then
        review_twin_base_tip="$(git rev-parse --verify -q "origin/${GITHUB_BASE_REF}^{commit}" 2>/dev/null || true)"
        if [[ "${review_twin_base_tip}" =~ ^[0-9a-f]{40}$ ]]; then
          review_twin_impl_args+=(--base-tip "${review_twin_base_tip}")
        fi
      fi
      review_twin_impl_out_file="$(mktemp "${TMPDIR:-/tmp}/review-claude-twin-impl.XXXXXX" 2>/dev/null || true)"
      if [ -z "${review_twin_impl_out_file}" ]; then
        review_twin_impl_outcome="error"
        review_twin_impl_reason="tmpfile_error"
      elif PYTHONDONTWRITEBYTECODE=1 PYTHONSAFEPATH=1 python3 -I -B "${review_twin_helper}" --root "$(pwd -P)" review-implementer-mirror \
        "${review_twin_impl_args[@]}" > "${review_twin_impl_out_file}"; then
        while IFS= read -r review_twin_impl_path; do
          [ -n "${review_twin_impl_path}" ] || continue
          review_twin_impl_listed=$((review_twin_impl_listed + 1))
          review_twin_impl_ok="true"
          case "${review_twin_impl_path}" in
            workflow-templates/.claude/?*) ;;
            *) review_twin_impl_ok="false" ;;
          esac
          case "${review_twin_impl_path}" in
            ..|../*|*/../*|*/..|/*) review_twin_impl_ok="false" ;;
          esac
          if printf '%s' "${review_twin_impl_path}" | LC_ALL=C grep -q '[^[:print:]]'; then
            review_twin_impl_ok="false"
          fi
          if [ "${review_twin_impl_ok}" != "true" ]; then
            review_twin_impl_reason="invalid_path"
            echo "REVIEW_CLAUDE_TWIN_PARITY phase=implementer_mirror pr=${review_twin_pr} outcome=invalid_path path=$(printf '%q' "${review_twin_impl_path}")"
            continue
          fi
          review_twin_impl_live=".claude/${review_twin_impl_path#workflow-templates/.claude/}"
          if { [ -f "${review_twin_mirrored_file}" ] && grep -Fxq -- "${review_twin_impl_live}" "${review_twin_mirrored_file}"; } \
            || { [ -f "${review_twin_withheld_file}" ] && grep -Fxq -- "${review_twin_impl_path}" "${review_twin_withheld_file}"; }; then
            continue
          fi
          review_twin_reason="none"
          if review_twin_mirror_one "${review_twin_impl_path}"; then
            printf '%s\n' "${review_twin_impl_live}" >> "${review_twin_mirrored_file}"
            REVIEW_CLAUDE_TWIN_MIRRORED_COUNT=$((REVIEW_CLAUDE_TWIN_MIRRORED_COUNT + 1))
            review_twin_impl_mirrored=$((review_twin_impl_mirrored + 1))
            echo "REVIEW_CLAUDE_TWIN_PARITY phase=commit pr=${review_twin_pr} outcome=mirrored_path path=${review_twin_impl_live} source=implementer"
          else
            review_twin_impl_reason="${review_twin_reason}"
          fi
        done < "${review_twin_impl_out_file}"
        if [ "${review_twin_impl_mirrored}" -gt 0 ]; then
          review_twin_impl_outcome="mirrored"
        elif [ "${review_twin_impl_reason}" != "none" ]; then
          review_twin_impl_outcome="error"
        fi
      else
        review_twin_impl_outcome="error"
        review_twin_impl_reason="helper_error"
      fi
      [ -z "${review_twin_impl_out_file}" ] || rm -f "${review_twin_impl_out_file}"
      review_twin_reason="${review_twin_impl_saved_reason}"
      # A failed restore here fails the step closed below: the commit summary
      # must read as an error (the #11999 baseline is taken after this pass).
      if [ "${review_twin_restore_failed:-0}" -gt "${review_twin_impl_restore_failed_before}" ]; then
        review_twin_outcome="error"
        [ "${review_twin_reason}" != "none" ] || review_twin_reason="restore_failed"
      fi
      echo "REVIEW_CLAUDE_TWIN_PARITY phase=implementer_mirror pr=${review_twin_pr} outcome=${review_twin_impl_outcome} listed=${review_twin_impl_listed} mirrored=${review_twin_impl_mirrored} reason=${review_twin_impl_reason}"
      if [ "${review_twin_impl_mirrored}" -gt 0 ] && [ "${review_twin_outcome}" = "clean" ]; then
        review_twin_outcome="mirrored"
      fi
    fi
  fi
fi
# Issue #11999: while mirroring is active, withhold every dirty live
# `.claude/<rel>` path the mirror did not write (and its dirty template), so
# the staged write guard below has no unmirrored live path left to block.
# Runs whatever the review-guard result was (the allow-list is set anyway).
if [ "${review_twin_mirror_active}" = "true" ]; then
  review_twin_unmirrored_withheld=0
  review_twin_unmirrored_invalid=0
  review_twin_unmirrored_failed_before="${review_twin_restore_failed:-0}"
  review_twin_record_unmirrored()
  {
    printf '%s\n' "$1" >> "${review_twin_withheld_file}" 2>/dev/null || true
    REVIEW_CLAUDE_TWIN_WITHHELD_COUNT=$((REVIEW_CLAUDE_TWIN_WITHHELD_COUNT + 1))
    review_twin_unmirrored_withheld=$((review_twin_unmirrored_withheld + 1))
    echo "REVIEW_CLAUDE_TWIN_PARITY phase=commit pr=${review_twin_pr} outcome=withheld_path path=$1"
  }
  while IFS= read -r -d '' review_twin_live_path; do
    case "${review_twin_live_path}" in
      .claude/?*) ;;
      *) continue ;;
    esac
    # Validate before the list lookup: a name with a newline would turn the
    # fixed-string pattern into several patterns.
    review_twin_live_ok="true"
    case "${review_twin_live_path}" in
      */../*|*/..) review_twin_live_ok="false" ;;
    esac
    if printf '%s' "${review_twin_live_path}" | LC_ALL=C grep -q '[^[:print:]]'; then
      review_twin_live_ok="false"
    fi
    if [ "${review_twin_live_ok}" != "true" ]; then
      review_twin_reason="invalid_path"
      review_twin_unmirrored_invalid=$((review_twin_unmirrored_invalid + 1))
      echo "REVIEW_CLAUDE_TWIN_PARITY phase=commit pr=${review_twin_pr} outcome=invalid_path path=$(printf '%q' "${review_twin_live_path}")"
      continue
    fi
    if [ -f "${review_twin_mirrored_file}" ] && grep -Fxq -- "${review_twin_live_path}" "${review_twin_mirrored_file}"; then
      continue
    fi
    # Issue #12798: admitted divergent live edits and follow-restored live
    # copies are deliberate; the write-guard allow list below admits them.
    if [ "${review_follow_ran}" = "true" ] && {
      { [ -f "${review_follow_admitted_file}" ] && grep -Fxq -- "${review_twin_live_path}" "${review_follow_admitted_file}"; } \
        || { [ -f "${review_follow_restored_file}" ] && grep -Fxq -- "${review_twin_live_path}" "${review_follow_restored_file}"; }
    }; then
      continue
    fi
    review_twin_unmirrored_rc=0
    review_twin_withhold_unmirrored_one "${review_twin_live_path}" || review_twin_unmirrored_rc=$?
    [ "${review_twin_unmirrored_rc}" -eq 0 ] || continue
    review_twin_record_unmirrored "${review_twin_live_path}"
    review_twin_live_template="workflow-templates/${review_twin_live_path}"
    if [ -n "$(GIT_LITERAL_PATHSPECS=1 git status --porcelain --no-renames --untracked-files=all -- "${review_twin_live_template}" 2>/dev/null)" ]; then
      review_twin_unmirrored_rc=0
      review_twin_withhold_unmirrored_one "${review_twin_live_template}" || review_twin_unmirrored_rc=$?
      if [ "${review_twin_unmirrored_rc}" -eq 0 ]; then
        review_twin_record_unmirrored "${review_twin_live_template}"
      fi
    fi
  done < <(
    {
      git diff --no-renames --name-only -z HEAD -- .claude 2>/dev/null || true
      git ls-files --others --exclude-standard -z -- .claude 2>/dev/null || true
    } | sort -zu
  )
  if [ "${review_twin_unmirrored_withheld}" -gt 0 ]; then
    [ "${review_twin_outcome}" = "error" ] || review_twin_outcome="withheld"
    [ "${review_twin_reason}" != "none" ] || review_twin_reason="live_edit_not_mirrored"
  elif [ "${review_twin_unmirrored_invalid}" -gt 0 ] && [ "${review_twin_outcome}" != "withheld" ]; then
    review_twin_outcome="error"
  fi
  # A failed restore or removal fails the step closed below, so the summary
  # line must not read as a clean, mirrored or withheld pass.
  if [ "${review_twin_restore_failed:-0}" -gt "${review_twin_unmirrored_failed_before}" ]; then
    review_twin_outcome="error"
  fi
fi
echo "REVIEW_CLAUDE_TWIN_PARITY phase=commit pr=${review_twin_pr} outcome=${review_twin_outcome} withheld=${REVIEW_CLAUDE_TWIN_WITHHELD_COUNT} mirrored=${REVIEW_CLAUDE_TWIN_MIRRORED_COUNT} reason=${review_twin_reason}"
echo "REVIEW_CLAUDE_TWIN_WITHHELD_COUNT=${REVIEW_CLAUDE_TWIN_WITHHELD_COUNT}" >> "$GITHUB_ENV"
echo "REVIEW_CLAUDE_TWIN_MIRRORED_COUNT=${REVIEW_CLAUDE_TWIN_MIRRORED_COUNT}" >> "$GITHUB_ENV"
# Issue #11344: only where mirroring is active, the staged write-guard check
# below admits no `.claude/` path but the mirrored ones (an empty list admits
# none). Elsewhere the write guard behaves as before.
if [ "${review_twin_mirror_active}" = "true" ]; then
  if [ "${review_follow_ran}" = "true" ]; then
    # Issue #12798: mirrored, admitted and follow-restored live paths.
    if cat -- "${review_twin_mirrored_file}" "${review_follow_admitted_file}" "${review_follow_restored_file}" 2>/dev/null \
      | sed '/^$/d' | sort -u > "${review_follow_allow_file}" 2>/dev/null \
      || [ -f "${review_follow_allow_file}" ]; then
      review_twin_live_allow_file="${review_follow_allow_file}"
    else
      review_twin_live_allow_file="${review_follow_allow_file}.unavailable"
    fi
  elif [ -f "${review_twin_mirrored_file}" ] || : > "${review_twin_mirrored_file}" 2>/dev/null; then
    review_twin_live_allow_file="${review_twin_mirrored_file}"
  else
    # Unwritable runtime dir: a path the guard cannot read blocks every
    # `.claude/` path (fail closed).
    review_twin_live_allow_file="${review_twin_mirrored_file}.unavailable"
  fi
fi
# The helper decided these edits must not be pushed, but they could not be
# restored: fail closed rather than stage and push the drift (git restore of a
# path present at HEAD should never fail, so this is not a fail-open case).
if [ "${review_twin_restore_failed:-0}" -gt 0 ]; then
  echo "::error::Claude twin parity guard could not restore ${review_twin_restore_failed} path(s) (template edits that would leave a twin pair different, or unmirrored live .claude/ edits and their templates, including editor-created live files it could not remove); not committing."
  exit 1
fi
# --- Claude twin parity guard (issue #10386) end ---

# Drop unchanged bootstrap-owned Serena runtime state before any
# untracked-file cleanup or staging. If the repo already owned the
# Serena project config, or Codex mutated it away from the bootstrap
# hash, leave the tree on disk and let the staging guards below exclude
# it from commits without deleting repo-owned content. Defense-in-depth:
# if the preexisting detector ever misclassifies the tree, never delete a
# tracked `.serena/` subtree.
if [ "${SERENA_PROJECT_PREEXISTED:-false}" != "true" ] && [ -n "${SERENA_PROJECT_BOOTSTRAP_HASH:-}" ] && [ -f .serena/project.yml ]; then
  current_serena_project_hash="$(sha256sum .serena/project.yml 2>/dev/null | awk '{print $1}' || true)"
  if [ -n "${current_serena_project_hash}" ] && [ "${current_serena_project_hash}" = "${SERENA_PROJECT_BOOTSTRAP_HASH}" ]; then
    if ! git ls-files --error-unmatch -- .serena >/dev/null 2>&1; then
      rm -rf .serena
    fi
  fi
fi

# On the workflow source repo the editor is legitimately allowed
# to create new files (e.g. new workflow-templates/** assets,
# tests, prompts).  The IS_WORKFLOW_SOURCE_REPO=true branch of
# the staging logic below reconciles against PRE_EDITOR_STATE_FILE
# and will only stage paths the editor actually touched, so a
# blanket rm here would delete the editor's legitimate new files
# before that reconciliation runs (observed in PR #1330 where
# newly-created template files were deleted here, producing
# "Editor claimed changes but no commit was produced").
NEW_FILES_BEFORE_COMMIT_FILE="$(mktemp)"
git ls-files --others --exclude-standard -z > "${NEW_FILES_BEFORE_COMMIT_FILE}"
if [ -s "${NEW_FILES_BEFORE_COMMIT_FILE}" ]; then
  if [ "${IS_WORKFLOW_SOURCE_REPO:-false}" = "true" ]; then
    echo "Preserving newly created files in workflow source repo:"
    while IFS= read -r -d '' created_file; do
      [ -n "${created_file}" ] || continue
      echo "- ${created_file}"
    done < "${NEW_FILES_BEFORE_COMMIT_FILE}"
  else
    # Consumer repos: reconcile newly created files against the
    # pre-editor untracked snapshot (PRE_EDITOR_UNTRACKED_FILE, written
    # by the "Apply fixes with editor model" step) instead of deleting
    # every one of them.  The old blanket rm ("editor may not create new
    # files") deleted legitimate review output — a `db/contracts/*.yml`
    # collection contract, a regression test, a changelog fragment — that
    # the reviewer consensus had explicitly demanded.  The tree was then
    # clean at commit time, EDITOR_CHANGES_LOST fired, the re-dispatch
    # produced the same file and the same deletion, and once the retry
    # budget ran out auto-merge was blocked with the PR looking green
    # (tele-funtoken-msg-scoring#4287, runs 34196277121 / 34198075113;
    # the changelog.d carve-out below was the same failure fixed
    # narrowly for #3763).  Now:
    #   - a path that was already untracked BEFORE the editor ran is a
    #     stray/runtime leftover and is removed as before;
    #   - a pipeline-owned artifact path is removed even when new, since
    #     the workflow itself writes those during the editor phase;
    #   - anything else the editor created is preserved and picked up by
    #     the consumer untracked-files `git add` pass below (still subject
    #     to the write guard and the protected-path resets).
    # Without the snapshot (older wrapper, runtime dir missing) the
    # legacy delete-all behaviour is kept so the guard never fails open.
    # Every removed path is recorded in REVIEW_REMOVED_NEW_FILES_FILE so
    # the EDITOR_CHANGES_LOST comment can name what was dropped and why.
    REVIEW_REMOVED_NEW_FILES_FILE="${REVIEW_REMOVED_NEW_FILES_FILE:-${RUNTIME_DIR:-${TMPDIR:-/tmp}}/review_removed_new_files.txt}"
    : > "${REVIEW_REMOVED_NEW_FILES_FILE}" 2>/dev/null || REVIEW_REMOVED_NEW_FILES_FILE=""
    if [ -n "${REVIEW_REMOVED_NEW_FILES_FILE}" ] && [ -n "${GITHUB_ENV:-}" ]; then
      echo "REVIEW_REMOVED_NEW_FILES_FILE=${REVIEW_REMOVED_NEW_FILES_FILE}" >> "$GITHUB_ENV"
    fi
    pre_editor_untracked_available=false
    if [ -f "${PRE_EDITOR_UNTRACKED_FILE:-/nonexistent}" ]; then
      pre_editor_untracked_available=true
      echo "Reconciling newly created files before commit against the pre-editor untracked snapshot:"
    else
      echo "Removing newly created files before commit (pre-editor untracked snapshot unavailable; legacy policy: editor-created files are not kept):"
    fi
    while IFS= read -r -d '' created_file; do
      [ -n "${created_file}" ] || continue
      # Preserve infrastructure dirs needed by the conflict resolver step.
      # They are cleaned up after conflict resolution (or are harmless
      # untracked files if no conflicts exist).
      case "${created_file}" in
        .serena|.serena/*) continue ;;
        scripts/*|prompts/*) continue ;;
        changelog.d/*.md)
          if [[ "${created_file#changelog.d/}" != */* ]]; then
            # Editor-created changelog fragments are a legitimate review
            # fix, not a stray artifact: CLAUDE.md §20 requires one
            # top-level fragment per behaviour-changing PR, reviewers flag its
            # absence, and nothing in the pipeline machinery writes into
            # changelog.d/.  Deleting the fragment here left the tree
            # clean at commit time and fired a false EDITOR_CHANGES_LOST
            # dead end on every fragment-only review round
            # (tele-funtoken-msg-scoring#3763, review run 32732281452).
            # The consumer-repo staging below picks the file up via its
            # untracked-files `git add` pass.
            echo "Preserving editor-created changelog fragment: ${created_file}"
            continue
          fi ;;
        agents.d/*.md)
          if [[ "${created_file#agents.d/}" != */* ]]; then
            # Same for agents.d/ fragments (CLAUDE.md §30): the editor
            # documents agents.md through a top-level fragment, and nothing
            # in the pipeline machinery writes into agents.d/.
            echo "Preserving editor-created agents.md fragment: ${created_file}"
            continue
          fi ;;
      esac
      removal_reason=""
      # Pipeline-owned paths: the workflow writes these into the worktree
      # during the review/editor phases (runtime markers, slop-scan
      # findings, fetched support files), so "new since the snapshot" is
      # not evidence the editor created them.  Keep this list aligned with
      # the artifact cleanup and staging exclusions further down.
      case "${created_file}" in
        .ai|.ai/*|.github/ai|.github/ai/*|.github/prompts|.github/prompts/*|.github/scripts|.github/scripts/*|ai-memory|ai-memory/*|.codex-workflow-src|.codex-workflow-src/*|.codex-workflow-src-main|.codex-workflow-src-main/*|node_modules|node_modules/*|*/node_modules|*/node_modules/*|pre_assembled_static.txt|unattended_system_instructions.md|ai_pipeline.md|agents.md)
          removal_reason="pipeline artifact" ;;
      esac
      # Issue #9920 (plan Phase 5 / R3): a `.github/ai/<file>` the PR's linked
      # issue grants exactly through its trusted files_touched list
      # (review_untrusted_sandbox.sh wrote REVIEW_GITHUB_AI_GRANT_PATHS_FILE
      # under runner temp) is not a pipeline artifact. It still goes through
      # the pre-editor untracked check below. Switch
      # GITHUB_AI_PLAN_GRANT_WRITE_ENABLED (unset/empty/true = on).
      if [ "${removal_reason}" = "pipeline artifact" ]; then
        case "${created_file}" in
          .github/ai/*/*) ;;
          .github/ai/?*)
            review_github_ai_grant_switch="${GITHUB_AI_PLAN_GRANT_WRITE_ENABLED-}"
            case "${review_github_ai_grant_switch,,}" in
              ''|true)
                if [ -n "${REVIEW_GITHUB_AI_GRANT_PATHS_FILE:-}" ] && [ -f "${REVIEW_GITHUB_AI_GRANT_PATHS_FILE}" ] \
                  && [ ! -L "${REVIEW_GITHUB_AI_GRANT_PATHS_FILE}" ] \
                  && [ -f "${created_file}" ] && [ ! -L "${created_file}" ] \
                  && jq -r '.[]? | strings' "${REVIEW_GITHUB_AI_GRANT_PATHS_FILE}" 2>/dev/null | grep -Fxq -- "${created_file}"; then
                  echo "REVIEW_GITHUB_AI_GRANT phase=commit outcome=kept path=$(printf '%s' "${created_file}" | tr -cd '[:print:]' | cut -c1-200)"
                  removal_reason=""
                fi
                ;;
            esac
            ;;
        esac
      fi
      if [ -z "${removal_reason}" ]; then
        if [ "${pre_editor_untracked_available}" = true ]; then
          if grep -zqxF -- "${created_file}" "${PRE_EDITOR_UNTRACKED_FILE}"; then
            removal_reason="untracked before the editor ran"
          else
            echo "Preserving editor-created file: ${created_file}"
            continue
          fi
        else
          removal_reason="legacy policy (no pre-editor snapshot)"
        fi
      fi
      echo "- ${created_file} (${removal_reason})"
      if [ -n "${REVIEW_REMOVED_NEW_FILES_FILE}" ]; then
        printf '%s\t%s\n' "${created_file}" "${removal_reason}" >> "${REVIEW_REMOVED_NEW_FILES_FILE}" 2>/dev/null || true
      fi
      if ! rm -rf -- "${created_file}"; then
        echo "Failed to remove newly created path: ${created_file}"
        rm -f "${NEW_FILES_BEFORE_COMMIT_FILE}"
        exit 1
      fi
    done < "${NEW_FILES_BEFORE_COMMIT_FILE}"
  fi
fi
rm -f "${NEW_FILES_BEFORE_COMMIT_FILE}"

REVIEW_WRITE_GUARD_PRESTAGE_FILE="$(mktemp "${TMPDIR:-/tmp}/review-write-guard-prestage.XXXXXX")"
{
  git diff --name-only --diff-filter=ACMRD HEAD || true
  git ls-files --others --exclude-standard || true
} | sed '/^$/d' | sort -u > "${REVIEW_WRITE_GUARD_PRESTAGE_FILE}"
if ! write_guard_check review_editor "${REVIEW_WRITE_GUARD_PRESTAGE_FILE}"; then
  rm -f "${REVIEW_WRITE_GUARD_PRESTAGE_FILE}"
  exit 1
fi
rm -f "${REVIEW_WRITE_GUARD_PRESTAGE_FILE}"

if [ "${ALLOW_WORKFLOW_EDITS:-false}" != "true" ] && [ -n "$(git status --porcelain .github/workflows)" ]; then
  echo "Workflow edits are not allowed; discarding .github/workflows changes."
  git restore --source=HEAD --staged --worktree -- .github/workflows || true
  git clean -f -d -- .github/workflows || true
fi

# Remove workflow-generated/fetched artifacts so they are never
# committed to caller repos.  Skip when running on coding-workflows
# itself — these files are actual source code there, not artifacts.
# NOTE: scripts/ and prompts/ are preserved here for the conflict
# resolver step (codex exec needs the model catalog) and for later
# notification steps (Telegram, labeling).
# They are cleaned up in the final "Cleanup temporary artifacts" step.
if [ "${IS_WORKFLOW_SOURCE_REPO:-false}" != "true" ]; then
  for _artifact in pre_assembled_static.txt unattended_system_instructions.md ai_pipeline.md agents.md; do
    if git ls-files --error-unmatch -- "${_artifact}" >/dev/null 2>&1; then
      echo "Preserving repo-tracked path during artifact cleanup: ${_artifact}"
      if [ "${_artifact}" = "pre_assembled_static.txt" ]; then
        git restore --source=HEAD --worktree -- "${_artifact}"
      fi
      continue
    fi
    rm -f -- "${_artifact}"
  done
  unset _artifact
fi

# The commit author names the engine that wrote the edits: claude-bot when
# the editor ran on Claude (and did not fall back to OpenCode), codex-bot
# otherwise. Both emails are on the reserved .invalid domain so GitHub links
# the commit to no account.
if [ "${AI_ENGINE_RESOLVED_REVIEW_EDITOR:-codex}" = "claude" ] \
  && [ "${REVIEW_EDITOR_ENGINE_FELL_BACK:-false}" != "true" ]; then
  git config user.name "claude-bot"
  git config user.email "claude-bot@users.noreply.invalid"
else
  git config user.name "codex-bot"
  git config user.email "codex-bot@users.noreply.invalid"
fi
echo "AI_COMMIT_IDENTITY role=REVIEW_EDITOR engine=${AI_ENGINE_RESOLVED_REVIEW_EDITOR:-codex} fell_back=${REVIEW_EDITOR_ENGINE_FELL_BACK:-false} name=$(git config user.name)"
git rm -r --cached node_modules 2>/dev/null || true

# Diagnostic: working tree state immediately before the
# touched-file comparison loop.  If commit_step_start showed
# edits but pre_touched_loop shows a clean tree, the reversion
# happens inside this step (untracked cleanup, protected-path
# reset, artifact rm, or similar).  See PR #1255.
echo "::group::Working tree state (checkpoint=pre_touched_loop)"
printf 'timestamp=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
_cp_status="$(git status --porcelain 2>/dev/null || true)"
if [ -n "${_cp_status}" ]; then
  printf '%s\n' "${_cp_status}" | head -n 40 || true
  _cp_status_lines="$(printf '%s\n' "${_cp_status}" | wc -l | tr -d '[:space:]' || echo 0)"
  [ "${_cp_status_lines:-0}" -gt 40 ] && echo "[truncated: ${_cp_status_lines} total porcelain lines]"
else
  echo "(clean)"
fi
echo "--- git diff --stat HEAD ---"
_cp_diffstat="$(git diff --stat HEAD 2>/dev/null || true)"
if [ -n "${_cp_diffstat}" ]; then
  printf '%s\n' "${_cp_diffstat}" | head -n 40 || true
  _cp_diffstat_lines="$(printf '%s\n' "${_cp_diffstat}" | wc -l | tr -d '[:space:]' || echo 0)"
  [ "${_cp_diffstat_lines:-0}" -gt 40 ] && echo "[truncated: ${_cp_diffstat_lines} total diffstat lines]"
fi
echo "::endgroup::"

if [ "${IS_WORKFLOW_SOURCE_REPO:-false}" = "true" ]; then
  # On the workflow source repo, commit ONLY files the editor
  # actually wrote to.  Compared to the old pathspec-exclusion list,
  # this lets any script — including former "canonical helpers"
  # (memory_helpers.sh, review_run_reviewers.sh, etc.) — be modified
  # when legitimate, while still blocking files that git merge,
  # reviewer side-effects, or anything else happened to auto-stage
  # with content the editor never touched.
  CODEX_TOUCHED_FILE="${RUNTIME_DIR}/codex_touched_autofix.txt"
  : > "${CODEX_TOUCHED_FILE}"
  if [ -f "${PRE_EDITOR_STATE_FILE:-/nonexistent}" ]; then
    PRE_UNTRACKED_LIST="$(mktemp)"
    POST_UNTRACKED_LIST="$(mktemp)"
    while IFS=$'\t' read -r diff_kind diff_a diff_b diff_c; do
      case "${diff_kind}" in
        T)
          old_sha="${diff_a}"
          old_exec="${diff_b}"
          diff_path="${diff_c}"
          [ -z "${diff_path}" ] && continue
          if [ ! -e "${diff_path}" ] && [ ! -L "${diff_path}" ]; then
            printf '%s\n' "${diff_path}" >> "${CODEX_TOUCHED_FILE}"
            continue
          fi
          # A symlink is compared by its link text, matching the snapshot, so a
          # link whose target file changed is not reported as touched.
          if [ -L "${diff_path}" ]; then
            new_sha="$(printf '%s' "$(readlink -- "${diff_path}")" | git hash-object --stdin 2>/dev/null || true)"
            new_exec=0
          else
            new_sha="$(git hash-object -- "${diff_path}" 2>/dev/null || true)"
            if [ -x "${diff_path}" ]; then
              new_exec=1
            else
              new_exec=0
            fi
          fi
          if { [ -n "${new_sha}" ] && [ "${new_sha}" != "${old_sha}" ]; } || [ "${new_exec}" != "${old_exec}" ]; then
            printf '%s\n' "${diff_path}" >> "${CODEX_TOUCHED_FILE}"
          fi
          ;;
        U)
          printf '%s\n' "${diff_a}" >> "${PRE_UNTRACKED_LIST}"
          ;;
      esac
    done < "${PRE_EDITOR_STATE_FILE}"
    git ls-files --others --exclude-standard > "${POST_UNTRACKED_LIST}" || true
    # Also capture new files the editor already staged (status `A `):
    # `git ls-files --others` excludes cached/staged paths, so without
    # this second source, newly-created-but-staged files are invisible
    # to the touched-file detector and get wiped by `git read-tree HEAD`
    # below, producing a no-op commit and a false "Editor changes lost"
    # alert (see run 24608448620 / PR #1330).
    git diff --cached --diff-filter=A --name-only HEAD >> "${POST_UNTRACKED_LIST}" 2>/dev/null || true
    sort -o "${PRE_UNTRACKED_LIST}" "${PRE_UNTRACKED_LIST}"
    sort -o "${POST_UNTRACKED_LIST}" "${POST_UNTRACKED_LIST}"
    comm -13 "${PRE_UNTRACKED_LIST}" "${POST_UNTRACKED_LIST}" >> "${CODEX_TOUCHED_FILE}"
    rm -f "${PRE_UNTRACKED_LIST}" "${POST_UNTRACKED_LIST}"
    # Safety union: never silently drop a file that is genuinely
    # modified vs HEAD on disk at commit time.  The SHA-based
    # loop above can miss such files when the pre-editor snapshot
    # SHA happens to equal the post-editor SHA (e.g. the file was
    # already in its edited state at snapshot time, or the
    # workflow-support overlay perturbed pre-SHAs for unrelated
    # files).  Missing a real edit surfaces as EDITOR_CHANGES_LOST
    # even though the edit is on disk (see run 24604441953 where
    # a script edit was modified but dropped).
    # Exclude paths that were already dirty before the editor run
    # (e.g. support-script overlay mode-bit flips) so this union
    # cannot stage workflow bootstrap side-effects as editor output.
    if [ -f "${PRE_EDITOR_DIFF_BASELINE_FILE:-/nonexistent}" ]; then
      CURRENT_DIFF_LIST="$(mktemp "${RUNTIME_DIR}/current_diff.XXXXXX" 2>/dev/null || echo "${RUNTIME_DIR}/current_diff.$$")"
      git diff --name-only HEAD | sort -u > "${CURRENT_DIFF_LIST}" || true
      comm -13 "${PRE_EDITOR_DIFF_BASELINE_FILE}" "${CURRENT_DIFF_LIST}" >> "${CODEX_TOUCHED_FILE}" || true
      rm -f "${CURRENT_DIFF_LIST}"
    else
      git diff --name-only HEAD >> "${CODEX_TOUCHED_FILE}" || true
    fi
  else
    echo "::warning::pre-editor snapshot missing; falling back to git diff HEAD."
    git diff --name-only HEAD >> "${CODEX_TOUCHED_FILE}" || true
    git ls-files --others --exclude-standard >> "${CODEX_TOUCHED_FILE}" || true
  fi
  # Issue #11344: the mirror wrote these live copies (and their templates),
  # so they are editor output even when the snapshot diff missed them.
  if [ "${REVIEW_CLAUDE_TWIN_MIRRORED_COUNT:-0}" -gt 0 ] && [ -f "${review_twin_mirrored_file}" ]; then
    while IFS= read -r review_twin_touched_live; do
      [ -n "${review_twin_touched_live}" ] || continue
      printf '%s\n' "${review_twin_touched_live}" "workflow-templates/${review_twin_touched_live}" >> "${CODEX_TOUCHED_FILE}"
    done < "${review_twin_mirrored_file}"
  fi
  # Issue #12798: follow-normalize wrote or admitted these live copies.
  if [ "${review_follow_ran}" = "true" ]; then
    for review_follow_touched_list in "${review_follow_admitted_file}" "${review_follow_restored_file}"; do
      [ -f "${review_follow_touched_list}" ] || continue
      sed '/^$/d' "${review_follow_touched_list}" >> "${CODEX_TOUCHED_FILE}" || true
    done
  fi
  sort -u -o "${CODEX_TOUCHED_FILE}" "${CODEX_TOUCHED_FILE}"
  touched_count="$(wc -l < "${CODEX_TOUCHED_FILE}" | tr -d '[:space:]')"
  echo "Editor-touched files (${touched_count}):"
  sed 's/^/ - /' "${CODEX_TOUCHED_FILE}" || true
  # Rebuild the index so it contains HEAD + only editor-touched
  # files.  This discards any path that entered the index for
  # other reasons (reviewer artifacts, lingering merge state from
  # earlier retries, etc.).
  git read-tree HEAD
  git rm -r --cached --ignore-unmatch -- node_modules 2>/dev/null || true
  while IFS= read -r touched_path; do
    [ -z "${touched_path}" ] && continue
    case "${touched_path}" in
      node_modules|node_modules/*|*/node_modules|*/node_modules/*|.ai/.workspace_source_manifest.txt) continue ;;
    esac
    if [ -e "${touched_path}" ]; then
      git add -- "${touched_path}" 2>/dev/null || true
    else
      git rm -q -- "${touched_path}" 2>/dev/null || true
    fi
  done < "${CODEX_TOUCHED_FILE}"
  rm -f "${CODEX_TOUCHED_FILE}"
else
  # Build per-file exclusions from scripts/.gitignore when present.
  # If it is absent, keep exclusions empty so consumer-owned scripts/
  # changes are still staged.
  _ra_script_excludes=()
  if [ -f scripts/.gitignore ]; then
    while IFS= read -r _ign_entry; do
      [[ -z "${_ign_entry}" || "${_ign_entry}" == \#* ]] && continue
      _ra_script_excludes+=(":!scripts/${_ign_entry}")
    done < scripts/.gitignore
  fi
  git add -u -- ':!node_modules' "${_ra_script_excludes[@]}" ':!prompts' ':!ai-memory' ':!.codex-workflow-src' ':!.codex-workflow-src-main' ':!.github/prompts' ':!.github/scripts' ':!.ai/.workspace_source_manifest.txt'
  git ls-files --others --exclude-standard -z -- ':!node_modules' "${_ra_script_excludes[@]}" ':!prompts' ':!ai-memory' ':!.serena' ':!.serena/**' ':!.codex-workflow-src' ':!.codex-workflow-src-main' ':!.github/ai' ':!.github/prompts' ':!.github/scripts' ':!.ai/.workspace_source_manifest.txt' | xargs -0 -r git add --
  # Issue #9920: the pass above keeps ':!.github/ai'; stage only the exact
  # plan-granted `.github/ai/<file>` paths (regular files, no symlinks).
  review_github_ai_grant_switch="${GITHUB_AI_PLAN_GRANT_WRITE_ENABLED-}"
  case "${review_github_ai_grant_switch,,}" in
    ''|true)
      if [ -n "${REVIEW_GITHUB_AI_GRANT_PATHS_FILE:-}" ] && [ -f "${REVIEW_GITHUB_AI_GRANT_PATHS_FILE}" ] && [ ! -L "${REVIEW_GITHUB_AI_GRANT_PATHS_FILE}" ]; then
        while IFS= read -r review_github_ai_grant_path; do
          case "${review_github_ai_grant_path}" in
            .github/ai/*/*|*'*'*|*'?'*|*'['*|*..*|*/|*'\'*|*$'\r'*) continue ;;
            .github/ai/?*) ;;
            *) continue ;;
          esac
          [ -f "${review_github_ai_grant_path}" ] && [ ! -L "${review_github_ai_grant_path}" ] || continue
          [ -n "$(git ls-files --others --exclude-standard -- "${review_github_ai_grant_path}" 2>/dev/null)" ] || continue
          git add -- "${review_github_ai_grant_path}"
          echo "REVIEW_GITHUB_AI_GRANT phase=commit outcome=staged path=$(printf '%s' "${review_github_ai_grant_path}" | tr -cd '[:print:]' | cut -c1-200)"
        done < <(jq -r '.[]? | strings | select(test("[\\r\\n]") | not)' "${REVIEW_GITHUB_AI_GRANT_PATHS_FILE}" 2>/dev/null || true)
      fi
      ;;
  esac
fi

echo "Staged files before commit:"
STAGED_FILES="$(git diff --cached --name-only || true)"
printf '%s\n' "${STAGED_FILES}" | sed '/^$/d; s/^/ - /' || true
# Soft guardrail: if workflow runtime/helper artifacts leaked into
# the staging area (e.g. the editor wrote to a protected path, or
# the consumer branch has leaked tracked copies from an older run),
# unstage them and continue.  A previous hard `exit 1` here silently
# threw away reviewer+editor work on what is usually a recoverable
# condition.
PROTECTED_LEAKED=false
if [ "${IS_WORKFLOW_SOURCE_REPO:-false}" != "true" ] && grep -Eq '^\.github/(prompts|scripts)/' <<<"${STAGED_FILES}"; then
  echo "::warning::.github/prompts or .github/scripts was staged in consumer repo; unstaging protected paths and continuing."
  git reset -q HEAD -- '.github/prompts' '.github/scripts' 2>/dev/null || true
  PROTECTED_LEAKED=true
fi
if [ "${IS_WORKFLOW_SOURCE_REPO:-false}" != "true" ] && grep -Eq '^(prompts/|\.github/scripts/|\.github/prompts/|ai-memory/|\.codex-workflow-src/|\.codex-workflow-src-main/)' <<<"${STAGED_FILES}"; then
  echo "::warning::workflow runtime/helper artifacts were staged in consumer repo; unstaging protected paths and continuing."
  git reset -q HEAD -- 'prompts' '.github/scripts' '.github/prompts' 'ai-memory' '.codex-workflow-src' '.codex-workflow-src-main' 2>/dev/null || true
  PROTECTED_LEAKED=true
fi
if [ "${PROTECTED_LEAKED}" = "true" ]; then
  STAGED_FILES="$(git diff --cached --name-only || true)"
  echo "Staged files after protected-path reset:"
  printf '%s\n' "${STAGED_FILES}" | sed '/^$/d; s/^/ - /' || true
fi

REVIEW_WRITE_GUARD_STAGED_FILE="$(mktemp "${TMPDIR:-/tmp}/review-write-guard-staged.XXXXXX")"
printf '%s\n' "${STAGED_FILES}" | sed '/^$/d' > "${REVIEW_WRITE_GUARD_STAGED_FILE}"
# Issue #11344: write_guard_check reads this shell variable (empty = no
# `.claude/` restriction, today's behaviour).
WRITE_GUARD_REVIEW_CLAUDE_LIVE_ALLOW_FILE="${review_twin_live_allow_file}"
if ! write_guard_check review_editor "${REVIEW_WRITE_GUARD_STAGED_FILE}"; then
  rm -f "${REVIEW_WRITE_GUARD_STAGED_FILE}"
  exit 1
fi
WRITE_GUARD_REVIEW_CLAUDE_LIVE_ALLOW_FILE=""
rm -f "${REVIEW_WRITE_GUARD_STAGED_FILE}"

if git diff --cached --quiet; then
  echo "No repository changes to commit."
  if [ "${REVIEW_CLAUDE_TWIN_WITHHELD_COUNT:-0}" -gt 0 ]; then
    # Issue #10386: only twin-parity-withheld template edits were left.
    echo "- none (edits withheld for safety: claude_twin_parity)" > "${COMMITTED_FILES_FILE}"
  else
    echo "- none" > "${COMMITTED_FILES_FILE}"
  fi
else
  OVERLAP_REPORT_FILE="$(mktemp)"
  OVERLAP_VALIDATION_STDERR_FILE="$(mktemp)"
  set +e
  PYTHONSAFEPATH=1 PYTHONDONTWRITEBYTECODE=1 python3 - "${LAST_RUN_DIFF_FILE}" "${OVERLAP_REPORT_FILE}" 2>"${OVERLAP_VALIDATION_STDERR_FILE}" <<'PY'
import re
import subprocess
import sys
from collections import defaultdict

last_run_diff_path = sys.argv[1]
overlap_report_path = sys.argv[2]

hunk_re = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
file_re = re.compile(r"^\+\+\+ b/(.+)$")
staged_cmd = ["git", "diff", "--cached", "--unified=0", "--no-color"]
staged_diff = subprocess.run(staged_cmd, check=True, capture_output=True, text=True).stdout.splitlines()

def parse_ranges(lines, use_side):
    ranges = defaultdict(list)
    current_file = None
    for line in lines:
        file_match = file_re.match(line)
        if file_match:
            current_file = file_match.group(1)
            continue
        hunk_match = hunk_re.match(line)
        if not hunk_match or current_file is None:
            continue
        if use_side == "new":
            start = int(hunk_match.group(3))
            count = int(hunk_match.group(4) or "1")
        else:
            start = int(hunk_match.group(1))
            count = int(hunk_match.group(2) or "1")
        if count <= 0:
            continue
        end = start + count - 1
        ranges[current_file].append((start, end))
    return ranges

with open(last_run_diff_path, "r", encoding="utf-8", errors="replace") as fh:
    last_run_lines = fh.read().splitlines()

last_run_ranges = parse_ranges(last_run_lines, "new")
staged_ranges = parse_ranges(staged_diff, "old")

# Workflow-generated artifacts that are removed before commit should
# never trigger the oscillation guard.
EXCLUDED_FILES = {"pre_assembled_static.txt"}

# Non-code files where "Runtime failure path" is semantically
# meaningless — documentation, configs, licences, etc.
_NON_CODE_EXTS = {
    ".md", ".txt", ".rst", ".adoc",
    ".json", ".yaml", ".yml", ".toml",
    ".csv", ".tsv",
    ".lock",
}
_NON_CODE_BASENAMES = {"LICENSE", "LICENSE.txt", "NOTICE"}

def _is_non_code(path: str) -> bool:
    import os as _os
    basename = _os.path.basename(path)
    if basename in _NON_CODE_BASENAMES:
        return True
    _, ext = _os.path.splitext(basename)
    return ext.lower() in _NON_CODE_EXTS

overlaps = []
for file_path, staged_file_ranges in staged_ranges.items():
    if file_path in EXCLUDED_FILES:
        continue
    if _is_non_code(file_path):
        continue
    previous_ranges = last_run_ranges.get(file_path, [])
    if not previous_ranges:
        continue
    for staged_start, staged_end in staged_file_ranges:
        for previous_start, previous_end in previous_ranges:
            if staged_start <= previous_end and previous_start <= staged_end:
                overlaps.append(
                    f"{file_path}:{staged_start}-{staged_end} overlaps {previous_start}-{previous_end}"
                )
                break

with open(overlap_report_path, "w", encoding="utf-8") as out:
    for item in overlaps:
        out.write(item + "\n")

print(f"OVERLAP_COUNT={len(overlaps)}")
PY
  overlap_validation_exit_code="$?"
  set -e
  if [ "${overlap_validation_exit_code}" -eq 0 ]; then
    overlap_count="$(wc -l < "${OVERLAP_REPORT_FILE}" | tr -d '[:space:]')"
    if [ "${overlap_count}" -gt 0 ]; then
      echo "Detected staged edits overlapping hunks from the previous AI autofix run:"
      cat "${OVERLAP_REPORT_FILE}"
      _has_regression=false
      _has_runtime=false
      _is_fallback=false
      grep -qi 'Regression fingerprint:' "${EDITOR_SUMMARY_FILE}" && _has_regression=true || true
      grep -qi 'Runtime failure path:' "${EDITOR_SUMMARY_FILE}" && _has_runtime=true || true
      grep -Eqi 'editor failed before producing a validated summary|unavailable \(editor fallback\)' "${EDITOR_SUMMARY_FILE}" && _is_fallback=true || true
      if [ "${_has_regression}" != "true" ] || [ "${_has_runtime}" != "true" ]; then
        if [ "${_is_fallback}" = "true" ]; then
          echo "Overlap detected, but editor ran in fallback mode; allowing commit without strict metadata enforcement."
        else
          echo "Blocking commit: overlapping hunks require both 'Regression fingerprint:' and 'Runtime failure path:' in editor summary."
          rm -f "${OVERLAP_REPORT_FILE}" "${OVERLAP_VALIDATION_STDERR_FILE}"
          exit 1
        fi
      else
        echo "Overlap validation passed using editor summary metadata."
      fi
    fi
  else
    echo "Overlap validation script failed unexpectedly (exit ${overlap_validation_exit_code})."
    if [ -s "${OVERLAP_VALIDATION_STDERR_FILE}" ]; then
      echo "---- overlap validation stderr ----"
      cat "${OVERLAP_VALIDATION_STDERR_FILE}"
      echo "---- end overlap validation stderr ----"
    fi
    overlap_count="$(wc -l < "${OVERLAP_REPORT_FILE}" | tr -d '[:space:]' || echo "0")"
    if [ "${overlap_count}" -gt 0 ]; then
      echo "Blocking commit because overlap validation failed and overlap report is non-empty."
      rm -f "${OVERLAP_REPORT_FILE}" "${OVERLAP_VALIDATION_STDERR_FILE}"
      exit 1
    fi
    echo "Continuing because overlap report is empty (treating as OVERLAP_COUNT=0 fallback)."
  fi
  rm -f "${OVERLAP_REPORT_FILE}" "${OVERLAP_VALIDATION_STDERR_FILE}"

  # Issue #11344: one `AI-Claude-Live-Mirror: .claude/<rel>` trailer per
  # mirrored live copy staged in this commit; the `.claude` live-copy
  # pre-merge hold reads them and waits for a person to release the head.
  review_twin_trailers=""
  # Issue #12798: admitted divergent live edits get the same trailer (the
  # pre-merge hold waits for a person); follow-restored paths get none.
  review_twin_trailer_sources=()
  if [ "${REVIEW_CLAUDE_TWIN_MIRRORED_COUNT:-0}" -gt 0 ] && [ -f "${review_twin_mirrored_file}" ]; then
    review_twin_trailer_sources+=("${review_twin_mirrored_file}")
  fi
  if [ "${review_follow_ran:-false}" = "true" ] && [ -s "${review_follow_admitted_file}" ]; then
    review_twin_trailer_sources+=("${review_follow_admitted_file}")
  fi
  if [ "${#review_twin_trailer_sources[@]}" -gt 0 ]; then
    review_twin_staged_now="$(git diff --cached --name-only 2>/dev/null || true)"
    while IFS= read -r review_twin_trailer_path; do
      [ -n "${review_twin_trailer_path}" ] || continue
      if grep -Fxq -- "${review_twin_trailer_path}" <<< "${review_twin_staged_now}"; then
        review_twin_trailers+="AI-Claude-Live-Mirror: ${review_twin_trailer_path}"$'\n'
      fi
    done < <(cat -- "${review_twin_trailer_sources[@]}" | awk 'NF && !seen[$0]++')
  fi
  if [ -n "${review_twin_trailers}" ]; then
    git commit -m "[ai-autofix] apply PR fixes" -m "${review_twin_trailers%$'\n'}"
  else
    git commit -m "[ai-autofix] apply PR fixes"
  fi
  if [ "${REVIEW_CLAUDE_TWIN_WITHHELD_COUNT:-0}" -gt 0 ] || [ "${REVIEW_CLAUDE_TWIN_MIRRORED_COUNT:-0}" -gt 0 ]; then
    # Issue #10386: the post-summary marker names the head this push lands.
    echo "REVIEW_CLAUDE_TWIN_COMMITTED_HEAD=$(git rev-parse HEAD)" >> "$GITHUB_ENV"
  fi
  {
    git diff-tree --no-commit-id --name-only -r -z HEAD \
      | while IFS= read -r -d '' changed_file; do
          printf -- '- %s\n' "${changed_file}"
        done
  } > "${COMMITTED_FILES_FILE}"
  git remote set-url origin "https://x-access-token:${GH_PAT}@github.com/${GITHUB_REPOSITORY}"
  # NOTE: do NOT push here. The push is deferred to the final
  # "Push all pending commits" step so that conflict resolution,
  # labeling, and auto-merge complete before the synchronize event
  # fires.  Pushing here causes a concurrency self-cancel race
  # that kills all subsequent steps.
  echo "DID_COMMIT=true" >> "$GITHUB_ENV"
  echo "did_commit=true" >> "$GITHUB_OUTPUT"

  # Attempt journal (issue #8428, P1): only with PERSIST_JOURNAL_ENABLED=true
  # (default true since #11298), record this review round after the editor commit, with
  # the committed files and deletions and the pre-push gate's final result.
  # The helper comes only from the trusted support copy, never from the PR
  # checkout. Fail-open: never affects the commit.
  if [ "${PERSIST_JOURNAL_ENABLED:-true}" = "true" ]; then
    _review_journal_helper=""
    for _review_journal_candidate in "${SUPPORT_SCRIPTS_DIR:-}/attempt_journal.py" \
      "${GITHUB_WORKSPACE:-.}/.codex-workflow-src/scripts/attempt_journal.py"; do
      if [[ "${_review_journal_candidate}" == /* ]] && [ -f "${_review_journal_candidate}" ] && [ ! -L "${_review_journal_candidate}" ]; then
        _review_journal_helper="${_review_journal_candidate}"
        break
      fi
    done
    _review_journal_gate=""
    # The newest run wins: the repair loop (issue #8427, P3) can leave its
    # final result in run3..run6 (same order as implement.yml's journal step).
    for _review_journal_candidate in "${RUNTIME_DIR:-}"/prepush_gate/run{6,5,4,3,2,1}/result.json; do
      if [ -n "${RUNTIME_DIR:-}" ] && [ -f "${_review_journal_candidate}" ]; then
        _review_journal_gate="${_review_journal_candidate}"
        break
      fi
    done
    if [ -n "${_review_journal_helper}" ] && [ -n "${RUNTIME_DIR:-}" ]; then
      git diff --name-only HEAD~1 HEAD > "${RUNTIME_DIR}/attempt_journal_review_files.txt" 2>/dev/null || true
      GH_TOKEN="${GH_TOKEN:-${GH_PAT:-}}" PYTHONDONTWRITEBYTECODE=1 python3 -B "${_review_journal_helper}" append \
        --repo "${GITHUB_REPOSITORY}" --pr "${PR_NUMBER:-}" --head-ref "${HEAD_REF:-${PR_HEAD_REF:-${TARGET_BRANCH:-${GITHUB_HEAD_REF:-}}}}" \
        --stage review --outcome ok --approach inherit --deletions-from-commit \
        --files-file "${RUNTIME_DIR}/attempt_journal_review_files.txt" \
        ${_review_journal_gate:+--gate-result "${_review_journal_gate}"} || true
    else
      echo "PERSIST journal outcome=skipped reason=helper_absent stage=review" >&2
    fi
  fi

  # Detect ledger-only commits: the autofix bookkeeping ledger
  # (REVIEW_LEDGER_PATH, default .ai/review_issue_ledger/pr-<PR_NUMBER>.txt)
  # is updated by scripts/review_issue_ledger.sh on every review pass
  # regardless of whether the editor actually edited any repo file.
  # With the default path gitignored and persisted via actions/cache,
  # the ledger itself is never staged, so in the default configuration
  # this detector will not fire. Consumers that override
  # REVIEW_LEDGER_PATH to a tracked path still need the detection:
  # when the commit's only tracked path is the ledger, the editor
  # made no productive change and downstream "clean review" gates
  # (auto-merge, ready-to-merge label, telegram success) should
  # still fire. The safety gates (EDITOR_CHANGES_LOST,
  # EDITOR_NOOP_SUSPICIOUS) also need to run so the no-op claim is
  # still verified. See PR #1472 for the bug this addresses: the
  # self-triggered-autofix gate skip (PR #1459) short-circuits the
  # synchronize re-run that would otherwise enable auto-merge, so
  # auto-merge must be enabled in THIS run for ledger-only commits.
  # Normalize both sides of the path comparison so equivalent
  # relative-path spellings match. `git diff-tree --name-only`
  # emits canonical relative paths (no ./ prefix, no repeated
  # slashes, no trailing slash), but a consumer that sets
  # REVIEW_LEDGER_PATH to e.g. ./.ai/review_issue_ledger/pr-123.txt
  # or .ai//review_issue_ledger/pr-123.txt would otherwise silently
  # fail to match and leave the PR stuck in the auto-merge
  # state this step is designed to resolve. See PR #1476.
  normalize_rel_path() {
    printf '%s\n' "$1" | sed -e 's#^\(\./\)\+##' -e 's#//*#/#g' -e 's#/$##'
  }
  SAFE_PR_NUMBER="${PR_NUMBER:-0}"
  SAFE_PR_NUMBER="${SAFE_PR_NUMBER//[^0-9]/}"
  : "${SAFE_PR_NUMBER:=0}"
  LEDGER_PATH_FOR_DETECTOR="${REVIEW_LEDGER_PATH:-.ai/review_issue_ledger/pr-${SAFE_PR_NUMBER}.txt}"
  NORMALIZED_LEDGER_PATH_FOR_DETECTOR="$(normalize_rel_path "${LEDGER_PATH_FOR_DETECTOR}")"
  COMMIT_PATHS_RAW="$(git diff-tree --no-commit-id --name-only -r HEAD 2>/dev/null || true)"
  COMMIT_PATH_COUNT="$(printf '%s\n' "${COMMIT_PATHS_RAW}" | sed '/^$/d' | wc -l | tr -d '[:space:]')"
  SINGLE_COMMIT_PATH="$(printf '%s\n' "${COMMIT_PATHS_RAW}" | sed '/^$/d')"
  NORMALIZED_SINGLE_COMMIT_PATH="$(normalize_rel_path "${SINGLE_COMMIT_PATH}")"
  if [ "${COMMIT_PATH_COUNT}" = "1" ] && [ "${NORMALIZED_SINGLE_COMMIT_PATH}" = "${NORMALIZED_LEDGER_PATH_FOR_DETECTOR}" ]; then
    echo "Commit contains only the review-issue ledger (${LEDGER_PATH_FOR_DETECTOR}); marking as editor no-op for downstream clean-review gates."
    echo "LEDGER_ONLY_COMMIT=true" >> "$GITHUB_ENV"
    echo "ledger_only_commit=true" >> "$GITHUB_OUTPUT"
    echo "LEDGER_ONLY_COMMIT_STRICT=true" >> "$GITHUB_ENV"
    echo "ledger_only_commit_strict=true" >> "$GITHUB_OUTPUT"
  else
    # Audit-driven convergence detector.  When every per-file audit entry
    # in the editor summary reports `issues applied: 0` AND the cumulative
    # `issues already applied` is ≥1, the editor's own bookkeeping says
    # "nothing new to do" — every reviewer finding was already satisfied
    # in a prior iteration.  Treat that as ledger-only-equivalent so the
    # autofix loop converges (skip rb_judge, fall through to auto-merge)
    # even when an unrelated file (e.g. the editor noting a follow-up
    # one-liner) sneaked into the commit.  Without this, the path-only
    # heuristic above fails open and the loop forces an rb_judge call
    # against a converged tree.
    #
    # Disable by setting AUTOFIX_AUDIT_CONVERGENCE_ENABLED=false.
    _audit_convergence_applies=false
    if [ "${AUTOFIX_AUDIT_CONVERGENCE_ENABLED:-true}" = "true" ] \
        && [ -n "${EDITOR_SUMMARY_FILE:-}" ] \
        && [ -s "${EDITOR_SUMMARY_FILE}" ]; then
      # Sum the per-file audit counters.  Lines look like
      #   "- … total issues listed: N, issues applied: A, issues already applied: AA, issues ignored: I"
      # The same regex anchors the existing arithmetic-mismatch check at
      # review_autofix.yml:3055-3079, so use the same tolerant matching.
      # The short labels the Claude editor writes ("total N; applied A;
      # already applied AA; ignored I", PR #6605) are accepted as aliases,
      # matching scripts/validate_editor_audit.sh: a short label is a whole
      # word separated from its number by a space, ":" or "=".
      _audit_total_applied=0
      _audit_total_already=0
      _audit_total_lines=0
      while IFS= read -r _audit_line; do
        [ -n "${_audit_line}" ] || continue
        _t="$(printf '%s' "${_audit_line}" | grep -ioP 'total issues listed[^0-9]*\K[0-9]+' \
          || printf '%s' "${_audit_line}" | grep -ioP '(?<![a-z0-9_])total[ \t:=]+\K[0-9]+' | head -n 1 \
          || true)"
        [ -n "${_t}" ] || continue
        _a="$(printf '%s' "${_audit_line}" | grep -ioP '(?<!already )issues applied[^0-9]*\K[0-9]+' \
          || printf '%s' "${_audit_line}" | grep -ioP '(?<![a-z0-9_])(?<!already )applied[ \t:=]+\K[0-9]+' | head -n 1 \
          || echo 0)"
        _aa="$(printf '%s' "${_audit_line}" | grep -ioP 'issues already applied[^0-9]*\K[0-9]+' \
          || printf '%s' "${_audit_line}" | grep -ioP '(?<![a-z0-9_])already applied[ \t:=]+\K[0-9]+' | head -n 1 \
          || echo 0)"
        _audit_total_lines=$((_audit_total_lines + 1))
        _audit_total_applied=$((_audit_total_applied + ${_a:-0}))
        _audit_total_already=$((_audit_total_already + ${_aa:-0}))
      done < "${EDITOR_SUMMARY_FILE}"

      if [ "${_audit_total_lines}" -gt 0 ] \
          && [ "${_audit_total_applied}" -eq 0 ] \
          && [ "${_audit_total_already}" -ge 1 ]; then
        _audit_convergence_applies=true
        echo "Audit convergence detected: ${_audit_total_lines} reviewer file(s), applied=${_audit_total_applied}, already_applied=${_audit_total_already}. Treating as ledger-only-equivalent so the autofix loop converges."
      fi
    fi

    if [ "${_audit_convergence_applies}" = "true" ]; then
      echo "LEDGER_ONLY_COMMIT=true" >> "$GITHUB_ENV"
      echo "ledger_only_commit=true" >> "$GITHUB_OUTPUT"
      # Strict flag stays false: audit convergence is NOT the same as
      # "only the ledger was committed".  Callers that gate on whether
      # the editor's productive edits actually landed (the
      # EDITOR_CHANGES_LOST detector in review_autofix.yml) MUST read
      # the strict flag to avoid a false positive on commits that
      # contain real source-file diffs alongside a converged audit
      # (bitsafe.io PR #177 / run 25653654000).
      echo "LEDGER_ONLY_COMMIT_STRICT=false" >> "$GITHUB_ENV"
      echo "ledger_only_commit_strict=false" >> "$GITHUB_OUTPUT"
    else
      echo "LEDGER_ONLY_COMMIT=false" >> "$GITHUB_ENV"
      echo "ledger_only_commit=false" >> "$GITHUB_OUTPUT"
      echo "LEDGER_ONLY_COMMIT_STRICT=false" >> "$GITHUB_ENV"
      echo "ledger_only_commit_strict=false" >> "$GITHUB_OUTPUT"
    fi
  fi
fi
