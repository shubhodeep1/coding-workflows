#!/usr/bin/env bash
# Body of the "Detect merge conflicts" step in
# .github/workflows/review_autofix.yml, moved out of the workflow to keep it
# under GitHub's 512,000-byte workflow file limit (a larger file never
# starts runs). The step sources this file in its own shell, so the step's
# if:, env: and continue-on-error: stay in the workflow; edit those there.
set -euo pipefail
# Print-only ERR trap (#12378): names the line of the unguarded command that
# aborts this step. It never exits or returns, so the exit status is unchanged.
trap '_mdr_rc=$?; echo "MERGE_DETECT_RESULT outcome=error rc=${_mdr_rc} line=${LINENO}"' ERR

echo "Checking for merge conflicts"
echo "MERGE_CONFLICT=false" >> "$GITHUB_ENV"
echo "CONFLICT_RESOLVED=false" >> "$GITHUB_ENV"
echo "MERGE_CRISS_CROSS_CLEAN=false" >> "$GITHUB_ENV"

# Consumer-updater PRs (#7004): the updater rebuilds its own branch, and a
# review push could not land anyway ("Push all pending commits" skips these
# branches), so do not spend a resolver run on a conflicted updater PR.
if [[ "${TARGET_BRANCH:-}" =~ ^auto/update-workflows-[0-9a-f]{12}(-r[2-5])?$ ]]; then
  echo "AUTOFIX_MERGE_CONFLICT_SKIPPED pr=${PR_NUMBER:-unknown} reason=updater_pr_verify_job_owns_branch pre_review_resolve=${AUTOFIX_PRE_REVIEW_RESOLVE:-false}"
  # The pre-review gate already found a content conflict and skipped review:
  # say so instead of ending green with no trace of the unreviewed PR.
  if [ "${AUTOFIX_PRE_REVIEW_RESOLVE:-false}" = "true" ]; then
    echo "::warning::Consumer-updater PR #${PR_NUMBER:-unknown} conflicts with its base; review and conflict resolution were skipped. The next updater run rebuilds the branch, or a human must resolve it."
  fi
  return 0 2>/dev/null || exit 0
fi

# git merge requires a clean working tree.  Save untracked dirs
# (like scripts/, prompts/) so they survive into the
# conflict-resolver step instead of being destroyed by git clean.
UNTRACKED_BACKUP="$(mktemp -d)"
for d in scripts prompts; do
  if [ -d "${d}" ]; then
    cp -a "${d}" "${UNTRACKED_BACKUP}/${d}"
  fi
done
# Explicitly remove known CI-generated files before reset/clean.
# In consumer repos these files are fetched at runtime (untracked);
# git reset --hard does not remove untracked files, so they linger
# and cause "Untracked working tree file would be overwritten" when
# git merge later tries to write the same path from origin/BASE_BRANCH.
# In the source repo these files are tracked, so git reset --hard HEAD
# will restore them after this removal — no data loss occurs.
rm -f scripts/ai_memory.py scripts/ai_memory_lib.py scripts/memory_helpers.sh scripts/openrouter_prompt_cache.py scripts/cost_audit.py scripts/codex_heartbeat.sh scripts/review_run_reviewers.sh scripts/review_apply_fixes.sh scripts/review_rb_judge.sh scripts/pr_checks_lib.sh scripts/summarize_reviewer_consensus.sh scripts/check_external_branch_advance.sh 2>/dev/null || true
# Keep the review-issue ledger (.ai/review_issue_ledger, .ai/review_runtime
# and a REVIEW_LEDGER_PATH override) that "Stage restored review-issue ledger
# into workspace" restored from the actions cache. On partial-finalize runs
# the ledger is staged for the cache save only after this step, and the
# review-blocked judge reads it for unresolved security holds after this step
# too. The paths are gitignored and never tracked, so the merge simulation is
# unaffected. Absolute paths and paths containing ".." are not excluded.
_review_ledger_clean_excludes=()
# Normalise the override in this order: collapse repeated "/", collapse
# interior "/./", strip every leading "./" and a trailing "/". Then escape
# the gitignore metacharacters (\ * ? [) so the exclude matches only that
# literal path, and anchor it at the repository root so same-named files
# elsewhere are cleaned.
_review_ledger_override="${REVIEW_LEDGER_PATH:-}"
while [[ "${_review_ledger_override}" == *//* ]]; do _review_ledger_override="${_review_ledger_override//\/\//\/}"; done
while [[ "${_review_ledger_override}" == */./* ]]; do _review_ledger_override="${_review_ledger_override//\/.\//\/}"; done
while [[ "${_review_ledger_override}" == ./* ]]; do _review_ledger_override="${_review_ledger_override#./}"; done
_review_ledger_override="${_review_ledger_override%/}"
case "${_review_ledger_override}" in
  ""|/*|*..*) ;;
  *) _review_ledger_clean_excludes=(-e "/$(printf '%s' "${_review_ledger_override}" | sed 's/[\\*?[]/\\&/g')") ;;
esac
git reset --hard HEAD
# Use -ffdx: double-force clears nested git repos (-ff), and -x also
# removes files matching .gitignore so nothing
# ignored can survive to block the upcoming merge simulation.
git clean -ffdx -e .codex-workflow-src -e .codex-workflow-src-main -e .ai/review_issue_ledger -e .ai/review_runtime ${_review_ledger_clean_excludes[@]+"${_review_ledger_clean_excludes[@]}"}

# The scripts may have been removed during artifact cleanup in the
# commit step (caller repos delete fetched scripts before committing)
# or wiped by git clean -ffdx above.
# Re-stage any missing scripts from checked-out support source.
for f in gh_helpers.sh pr_checks_lib.sh git_ref_health_check.sh tg_helpers.sh label_helpers.sh cost_audit.py codex_helpers.sh codex_heartbeat.sh review_run_reviewers.sh review_apply_fixes.sh review_rb_judge.sh check_workflow_script_refs.py check_resolver_diff.sh summarize_reviewer_consensus.sh watchdog_helpers.sh check_external_branch_advance.sh workspace_safety_check.sh; do
  if [ ! -f "${SUPPORT_SCRIPTS_DIR}/${f}" ]; then
    mkdir -p "${SUPPORT_SCRIPTS_DIR}"
    src="${GITHUB_WORKSPACE}/.codex-workflow-src/scripts/${f}"
    if [ ! -f "${src}" ] && [ -f "${GITHUB_WORKSPACE}/.codex-workflow-src-main/scripts/${f}" ]; then
      src="${GITHUB_WORKSPACE}/.codex-workflow-src-main/scripts/${f}"
    fi
    if [ ! -f "${src}" ]; then
      echo "::warning::${f} not found in checked-out support source; downstream steps that need it will fail with a specific error."
      rm -f "${SUPPORT_SCRIPTS_DIR}/${f}"
      continue
    fi
    install -m 0755 "${src}" "${SUPPORT_SCRIPTS_DIR}/${f}"
  fi
done
bash "${SUPPORT_SCRIPTS_DIR}/git_ref_health_check.sh" repair
# Guarded base fetch, up to three tries. This fetch runs after the review and
# the editor, so one dropped connection here failed the whole finished run and
# marked the PR review-blocked (PR #12313, run 52199404477). A stacked PR's
# base branch can also be deleted while the review runs (its own PR merged and
# the head was auto-deleted, #12499, fun-token-multi-chain#1200, run
# 52516736439). Only a base that is provably missing on origin skips detection,
# without further tries; three other failures still fail the step with git's
# own exit code, so real conflicts are never hidden behind an unrelated error.
_detect_base_fetch_stderr_file="$(mktemp)"
_base_fetch_try=1
while true; do
  _base_fetch_rc=0
  # Line of the fetch below, for the explicit-exit MERGE_DETECT_RESULT line.
  _base_fetch_line=$((LINENO + 1))
  git fetch --no-tags --prune origin "+refs/heads/${BASE_BRANCH}:refs/remotes/origin/${BASE_BRANCH}" 2>"${_detect_base_fetch_stderr_file}" || _base_fetch_rc=$?
  _detect_base_fetch_stderr="$(cat "${_detect_base_fetch_stderr_file}")"
  if [ -n "${_detect_base_fetch_stderr}" ]; then
    printf '%s\n' "${_detect_base_fetch_stderr}" >&2
  fi
  if [ "${_base_fetch_rc}" -eq 0 ]; then
    rm -f "${_detect_base_fetch_stderr_file}"
    break
  fi
  _detect_base_missing=false
  # An empty BASE_BRANCH makes an invalid refspec; never treat it as missing.
  if [ -n "${BASE_BRANCH:-}" ]; then
    # Here-string, not `printf | grep -q`: under pipefail an early-exiting
    # grep -q can turn a match into a SIGPIPE false negative.
    if grep -qiF "couldn't find remote ref" <<<"${_detect_base_fetch_stderr}"; then
      _detect_base_missing=true
    elif [ "${_base_fetch_try}" -ge 3 ]; then
      _detect_base_ls_remote_rc=0
      git ls-remote --exit-code --heads origin "refs/heads/${BASE_BRANCH}" >/dev/null 2>&1 || _detect_base_ls_remote_rc=$?
      # Exit 2 is "no matching ref"; anything else (128 for network or auth
      # trouble) is not proof the branch is gone, so it fails closed below.
      if [ "${_detect_base_ls_remote_rc}" -eq 2 ]; then
        _detect_base_missing=true
      fi
    fi
  fi
  if [ "${_detect_base_missing}" != "true" ] && [ "${_base_fetch_try}" -lt 3 ]; then
    echo "::warning::git fetch of the base branch failed (try ${_base_fetch_try}/3, exit code ${_base_fetch_rc}) during the merge conflict check; retrying."
    sleep "$((_base_fetch_try * 10))"
    _base_fetch_try=$((_base_fetch_try + 1))
    continue
  fi
  # Restore the staged dirs wiped by the git clean above on both exit paths,
  # so later steps (success or failure path) still have scripts/ and prompts/.
  for d in scripts prompts; do
    if [ -d "${UNTRACKED_BACKUP}/${d}" ]; then
      cp -a "${UNTRACKED_BACKUP}/${d}" .
    fi
  done
  rm -rf "${UNTRACKED_BACKUP}"
  rm -f "${_detect_base_fetch_stderr_file}"
  _detect_base_branch_annot="$(printf '%s' "${BASE_BRANCH:-}" | sed 's/%/%25/g; s/\r/%0D/g')"
  if [ "${_detect_base_missing}" = "true" ]; then
    # MERGE_CONFLICT=false was already written at the top of this script.
    echo "AUTOFIX_MERGE_CONFLICT_SKIPPED pr=${PR_NUMBER:-unknown} reason=base_branch_missing base_branch=${BASE_BRANCH}"
    echo "::warning::Base branch origin/${_detect_base_branch_annot} no longer exists (it was deleted or the PR was retargeted); merge conflict detection was skipped. The next review run uses the PR's current base."
    exit 0
  fi
  _detect_base_fetch_stderr_oneline="$(printf '%s' "${_detect_base_fetch_stderr}" | tr '\n' ' ' | sed 's/[[:space:]]\+/ /g; s/^ //; s/ $//; s/%/%25/g; s/\r/%0D/g')"
  _detect_base_fetch_stderr_oneline="${_detect_base_fetch_stderr_oneline:-<git fetch produced no stderr>}"
  echo "::error::git fetch of the base branch failed ${_base_fetch_try} times during the merge conflict check (last exit code ${_base_fetch_rc})."
  echo "::error::git fetch of origin/${_detect_base_branch_annot} failed (exit ${_base_fetch_rc}) during merge conflict detection. git stderr: ${_detect_base_fetch_stderr_oneline}"
  # An explicit exit does not fire the ERR trap; print the same line here.
  echo "MERGE_DETECT_RESULT outcome=error rc=${_base_fetch_rc} line=${_base_fetch_line}"
  exit "${_base_fetch_rc}"
done

# Ensure the merge-base between HEAD and origin/<base> is reachable
# in the local clone before invoking `git merge --no-commit` below.
# The codex-agent's "Checkout repo" step uses fetch-depth: 100 to
# bound clone size on history-heavy consumer repos.  On long-running
# PRs (e.g. orchestrator integration branches that have lived through
# many base-branch advances) the merge-base may sit deeper than the
# shallow boundary.  Without this guard, `git merge origin/<base>`
# would fail with "refusing to merge unrelated histories" — which
# the existing handler below would surface as a (misleading)
# force-push / orphan-root error requiring manual repair.  Deepen
# iteratively, falling back to --unshallow as a last resort.
# Fail-open: if the deepen path fails, the merge precheck below
# will still run and its existing error handling will catch it.
#
# Refspec discipline: every `git fetch` here passes explicit
# refspecs limited to BASE_BRANCH + (when known) TARGET_BRANCH.
# Without them, `git fetch ... origin` defers to the default
# `remote.origin.fetch = +refs/heads/*:refs/remotes/origin/*`
# and would pull every remote branch on each deepen call —
# undoing the fetch-depth: 100 budget this PR is trying to
# enforce.  Either side of the merge-base reaching its full
# ancestor is sufficient for git merge-base to resolve, so
# deepening just these two refs is enough.
if [ -f "$(git rev-parse --git-dir)/shallow" ]; then
  _merge_base_refspecs=("+refs/heads/${BASE_BRANCH}:refs/remotes/origin/${BASE_BRANCH}")
  if [ -n "${TARGET_BRANCH:-}" ]; then
    _merge_base_refspecs+=("+refs/heads/${TARGET_BRANCH}:refs/remotes/origin/${TARGET_BRANCH}")
  fi
  _merge_base_deepen_iter=0
  while [ "${_merge_base_deepen_iter}" -lt 4 ]; do
    if git merge-base "origin/${BASE_BRANCH}" HEAD >/dev/null 2>&1; then
      break
    fi
    _merge_base_deepen_iter=$((_merge_base_deepen_iter + 1))
    echo "merge-base origin/${BASE_BRANCH}…HEAD unreachable in shallow clone — deepening (attempt ${_merge_base_deepen_iter}/4) on refs: ${_merge_base_refspecs[*]}."
    if ! git fetch --no-tags --prune --deepen=200 origin "${_merge_base_refspecs[@]}" 2>/dev/null; then
      echo "::warning::git fetch --deepen=200 origin ${_merge_base_refspecs[*]} failed during merge-base deepen-on-miss; falling back to --unshallow on the same refs."
      git fetch --no-tags --prune --unshallow origin "${_merge_base_refspecs[@]}" 2>/dev/null || true
      break
    fi
  done
  if ! git merge-base "origin/${BASE_BRANCH}" HEAD >/dev/null 2>&1; then
    echo "::warning::merge-base origin/${BASE_BRANCH}…HEAD still unreachable after deepen attempts; trying final --unshallow on refs: ${_merge_base_refspecs[*]}."
    git fetch --no-tags --prune --unshallow origin "${_merge_base_refspecs[@]}" 2>/dev/null || true
  fi
fi

# Ensure committer identity is available — git merge (even with
# --no-commit) requires it when recording a merge result.  Earlier
# steps may set this, but after git clean / reset it can be lost if
# the runner has no global git config.
git config user.name  "codex-bot"        2>/dev/null || true
git config user.email "codex-bot@users.noreply.invalid" 2>/dev/null || true

# Move untracked content out of the working tree so it doesn't
# collide with files coming from origin/BASE_BRANCH during the
# merge simulation.  "git merge" refuses to proceed when untracked
# files would be overwritten by the merge result.
#
# IMPORTANT: tracked files MUST remain in the working tree so that
# the index and working tree agree when git merge is invoked.
# Moving tracked files out of the tree causes
# "Entry … not uptodate. Cannot merge." errors and prevents
# git merge --abort from resetting cleanly afterward.
MERGE_STASH="$(mktemp -d)"
for d in scripts prompts ai-memory .codex-workflow-src .codex-workflow-src-main; do
  if [ -d "${d}" ]; then
    if git ls-files -- "${d}/" 2>/dev/null | grep -q .; then
      # Directory contains tracked files — move only the untracked
      # files individually so tracked files stay in place and the
      # index remains consistent with the working tree.
      # Preserve full relative-path structure to avoid collisions
      # between files with identical names in different subdirs.
      while IFS= read -r f; do
        [ -n "${f}" ] && [ -e "${f}" ] && {
          mkdir -p "${MERGE_STASH}/$(dirname "${f}")"
          mv "${f}" "${MERGE_STASH}/${f}"
        }
      done < <(git ls-files --others -- "${d}/")
    else
      # Directory is entirely untracked — safe to move as a whole.
      mv "${d}" "${MERGE_STASH}/${d}"
    fi
  fi
done

# Safety net: clean any remaining untracked files (including
# .gitignore'd ones) that the MERGE_STASH loop may have missed.
# git merge refuses to proceed when an untracked working-tree file
# would be overwritten; this ensures the tree is fully clean before
# the merge simulation.  Tracked files are never removed by git clean.
git clean -ffdx -e .codex-workflow-src -e .codex-workflow-src-main -e .ai/review_issue_ledger -e .ai/review_runtime ${_review_ledger_clean_excludes[@]+"${_review_ledger_clean_excludes[@]}"} 2>/dev/null || true

# Guardrail diagnostics: emit working tree state before merge so any
# future untracked-file collision is immediately obvious in CI logs.
echo "=== pre-merge working tree state ==="
git status --porcelain 2>/dev/null || true
_pre_merge_untracked="$(git ls-files --others --exclude-standard 2>/dev/null || true)"
if [ -n "${_pre_merge_untracked}" ]; then
  echo "untracked files:"
  head -20 <<<"${_pre_merge_untracked}"
fi
echo "====================================="

merge_exit=0
merge_promisor_fetch_failure_seen=false
merge_promisor_initial_stderr=""
merge_promisor_retry_stderr_matches=false
# Capture git merge stderr so the failure annotation can surface
# the real cause (e.g. "refusing to merge unrelated histories",
# "Untracked working tree file … would be overwritten by merge").
# The previous implementation hard-coded "untracked files or a
# corrupted working tree" in the ::error:: annotation, which was
# misleading whenever git's actual complaint was something else.
MERGE_STDERR_FILE="$(mktemp)"
trap 'rm -f "${MERGE_STDERR_FILE}"' EXIT
git merge --no-commit --no-ff "origin/${BASE_BRANCH}" 2> "${MERGE_STDERR_FILE}" || merge_exit=$?
# Echo captured stderr so it remains visible in the raw step log
# even when we wrap it in an annotation below.
if [ -s "${MERGE_STDERR_FILE}" ]; then
  sed 's/^/git merge stderr: /' "${MERGE_STDERR_FILE}"
fi
if grep -qiE 'promisor remote|not our ref|could not fetch|fetch-pack|remote error: upload-pack' "${MERGE_STDERR_FILE}" 2>/dev/null; then
  merge_promisor_fetch_failure_seen=true
  merge_promisor_initial_stderr="$(tr '\n' ' ' < "${MERGE_STDERR_FILE}" 2>/dev/null | sed 's/[[:space:]]\+/ /g; s/^ //; s/ $//')"
  merge_promisor_initial_stderr="${merge_promisor_initial_stderr:-<git merge produced no stderr>}"
fi

# Blobless partial clone recovery (the codex-agent checkout uses
# `filter: blob:none`): the 3-way merge lazy-fetches blob content
# from the promisor remote, and that batched on-demand fetch fails
# hard (exit 128) when any single OID in the batch is unreachable
# server-side ("not our ref" / "could not fetch ... from promisor
# remote") — even though the merge itself is well-formed. On that
# signature, drop the partial filter, refetch the merge inputs so
# every blob is materialised locally, and retry the merge once.
# Without this the step misreads an infrastructure fetch failure as
# a merge outcome: it emits a hard ::error:: on an otherwise green
# run and sets MERGE_CONFLICT=true, firing the Codex resolver on a
# PR that may have no conflict at all — exactly the cascade this
# step's header comment warns about.
#
# Mirrors the pre-review merge-topology gate above and the merge
# replay in scripts/review_conflict_prepare.sh; the refspec list is
# rebuilt here rather than reusing _merge_base_refspecs, which is
# only defined inside the shallow-clone branch above and would be
# unset under `set -u` on a full clone.
if [ "${merge_exit}" -ne 0 ] && [ ! -f "$(git rev-parse --git-dir)/MERGE_HEAD" ] \
   && [ "${merge_promisor_fetch_failure_seen}" = "true" ]; then
  echo "::warning::Merge precheck hit a partial-clone promisor fetch failure; backfilling blobs and retrying the merge once."
  git reset --hard HEAD >/dev/null 2>&1 || true
  git config --unset-all remote.origin.partialclonefilter 2>/dev/null || true
  _merge_backfill_refspecs=("+refs/heads/${BASE_BRANCH}:refs/remotes/origin/${BASE_BRANCH}")
  if [ -n "${TARGET_BRANCH:-}" ]; then
    _merge_backfill_refspecs+=("+refs/heads/${TARGET_BRANCH}:refs/remotes/origin/${TARGET_BRANCH}")
  fi
  _merge_refetch_rc=0
  _merge_refetch_stderr="$(git fetch --no-tags --prune --refetch origin "${_merge_backfill_refspecs[@]}" 2>&1 >/dev/null)" || _merge_refetch_rc=$?
  if [ "${_merge_refetch_rc}" -ne 0 ]; then
    _merge_refetch_stderr="$(printf '%s' "${_merge_refetch_stderr}" | tr '\n' ' ' | sed 's/[[:space:]]\+/ /g; s/^ //; s/ $//')"
    _merge_refetch_stderr="${_merge_refetch_stderr:-<git fetch produced no stderr>}"
    echo "::warning::blob-backfill refetch failed during merge precheck; retrying the merge anyway. git fetch stderr: ${_merge_refetch_stderr}"
  fi
  merge_exit=0
  merge_promisor_retry_stderr_matches=false
  : > "${MERGE_STDERR_FILE}"
  git merge --no-commit --no-ff "origin/${BASE_BRANCH}" 2> "${MERGE_STDERR_FILE}" || merge_exit=$?
  if [ -s "${MERGE_STDERR_FILE}" ]; then
    sed 's/^/git merge stderr (after blob backfill): /' "${MERGE_STDERR_FILE}"
  fi
  if grep -qiE 'promisor remote|not our ref|could not fetch|fetch-pack|remote error: upload-pack' "${MERGE_STDERR_FILE}" 2>/dev/null; then
    merge_promisor_retry_stderr_matches=true
  fi
fi

# Restore the stashed dirs so later steps have them available.
for d in scripts prompts ai-memory .codex-workflow-src .codex-workflow-src-main; do
  if [ -d "${MERGE_STASH}/${d}" ]; then
    # Use cp + rm instead of mv to handle the case where the merge
    # already created the directory (e.g. scripts/ from main).
    cp -a "${MERGE_STASH}/${d}/." "${d}/" 2>/dev/null || cp -a "${MERGE_STASH}/${d}" "${d}"
  fi
done
rm -rf "${MERGE_STASH}"

# If the merge command itself failed (e.g. missing identity, corrupt
# refs, or untracked file collision) WITHOUT producing unmerged index
# entries, we must not silently report "no conflicts".  Treat an
# unexpected merge failure as a conflict so the resolver step can
# attempt a proper merge.
if [ -z "$(git ls-files --unmerged)" ]; then
  if [ "${merge_exit}" -ne 0 ] && [ ! -f "$(git rev-parse --git-dir)/MERGE_HEAD" ]; then
    # Flatten the captured stderr onto a single line for the
    # annotation (::error:: notations cannot span newlines).
    _merge_stderr_oneline="$(tr '\n' ' ' < "${MERGE_STDERR_FILE}" 2>/dev/null | sed 's/[[:space:]]\+/ /g; s/^ //; s/ $//')"
    _merge_stderr_oneline="${_merge_stderr_oneline:-<git merge produced no stderr>}"
    _merge_classifier_stderr_oneline="${_merge_stderr_oneline}"
    if [ "${merge_promisor_fetch_failure_seen}" = "true" ] && [ -n "${merge_promisor_initial_stderr}" ] \
       && [ "${merge_promisor_initial_stderr}" != "${_merge_stderr_oneline}" ]; then
      _merge_stderr_oneline="${_merge_stderr_oneline} | initial promisor stderr: ${merge_promisor_initial_stderr}"
    fi
    _merge_stderr_oneline="$(printf '%s' "${_merge_stderr_oneline}" | sed 's/%/%25/g; s/\r/%0D/g')"
    if grep -qi 'refusing to merge unrelated histories' "${MERGE_STDERR_FILE}" 2>/dev/null; then
      _head_sha="$(git rev-parse --short HEAD 2>/dev/null || echo unknown)"
      _base_sha="$(git rev-parse --short "origin/${BASE_BRANCH}" 2>/dev/null || echo unknown)"
      echo "::error::Merge precheck failed (exit ${merge_exit}): HEAD (${_head_sha}) and origin/${BASE_BRANCH} (${_base_sha}) have no common ancestor. This PR's branch was likely force-pushed to an orphan root, or ${BASE_BRANCH} was force-pushed since this branch diverged. Manual repair required: rebase the PR branch onto a current ${BASE_BRANCH} ancestor, or recreate the branch from ${BASE_BRANCH} and re-apply the changes. git stderr: ${_merge_stderr_oneline}"
    elif [ "${merge_exit}" -eq 128 ]; then
      if [ "${merge_promisor_retry_stderr_matches}" = "true" ] \
         || { [ "${merge_promisor_fetch_failure_seen}" = "true" ] \
              && [ "${_merge_classifier_stderr_oneline}" = "<git merge produced no stderr>" ]; }; then
        # A partial-clone promisor fetch failure that survived the
        # blob-backfill retry above is an infrastructure error, not
        # a merge outcome. Use the retry probe's own promisor
        # signature when it is still present; fall back to the
        # initial probe only when the retry produced no stderr at
        # all. Any other retry-side exit-128 cause keeps the hard
        # error path below. Downgrade to a ::warning:: so the run's
        # annotations stay honest, and fail OPEN into the resolver
        # path with MERGE_CONFLICT=true:
        # scripts/review_conflict_prepare.sh runs its own merge
        # replay with its own blob backfill and clears
        # MERGE_CONFLICT when that replay finds nothing to resolve.
        echo "::warning::Merge precheck: exit 128 from a partial-clone promisor fetch failure that survived the blob-backfill retry. Failing open to the conflict-resolver path, which re-runs the merge with its own backfill. git stderr: ${_merge_stderr_oneline}"
      else
        echo "::error::Merge precheck failed (exit 128): git merge aborted before entering merge state. See pre-merge diagnostics above. git stderr: ${_merge_stderr_oneline}"
      fi
    else
      echo "::warning::git merge exited ${merge_exit} without entering merge state — treating as conflict. git stderr: ${_merge_stderr_oneline}"
    fi
    rm -f "${MERGE_STDERR_FILE}"
    echo "Merge conflict detected (merge command failed)"
    echo "MERGE_CONFLICT=true" >> "$GITHUB_ENV"
    for d in scripts prompts; do
      if [ -d "${UNTRACKED_BACKUP}/${d}" ]; then
        cp -a "${UNTRACKED_BACKUP}/${d}" .
      fi
    done
    rm -rf "${UNTRACKED_BACKUP}"
    exit 0
  fi
  # Criss-cross history (PR #8170): when HEAD and origin/<base> have more
  # than one merge base, git's merge folds them into a virtual base and can
  # merge cleanly while GitHub, which merges from a single base, reports the
  # PR as conflicting (mergeable_state=dirty). Nothing here pushed a merge
  # commit, so the PR stayed dirty forever: the judge could never merge it
  # and the poller's conflict sweep re-dispatched no-op runs. Probe each
  # merge base on its own; if any of them conflicts, hand the clean merge to
  # review_conflict_prepare.sh, which commits it (no model run) so the PR
  # head contains origin/<base> and GitHub's mergeability becomes trivial.
  # Fail open: a probe error (old git without --merge-base, a blobless fetch
  # failure) keeps the previous "no conflicts" outcome.
  if [ -f "$(git rev-parse --git-dir)/MERGE_HEAD" ]; then
    _criss_cross_bases="$(git merge-base --all HEAD "origin/${BASE_BRANCH}" 2>/dev/null || true)"
    _criss_cross_base_count="$(printf '%s\n' "${_criss_cross_bases}" | sed '/^$/d' | wc -l | tr -d '[:space:]')"
    if [ "${_criss_cross_base_count:-0}" -gt 1 ]; then
      _criss_cross_conflict_base=""
      _criss_cross_probe_rc=0
      while IFS= read -r _criss_cross_base; do
        [ -n "${_criss_cross_base}" ] || continue
        _criss_cross_rc=0
        git merge-tree --write-tree --name-only --merge-base="${_criss_cross_base}" HEAD "origin/${BASE_BRANCH}" >/dev/null 2>&1 || _criss_cross_rc=$?
        if [ "${_criss_cross_rc}" -eq 1 ]; then
          _criss_cross_conflict_base="${_criss_cross_base}"
          break
        elif [ "${_criss_cross_rc}" -ne 0 ]; then
          _criss_cross_probe_rc="${_criss_cross_rc}"
        fi
      done <<< "${_criss_cross_bases}"
      if [ -n "${_criss_cross_conflict_base}" ]; then
        echo "AUTOFIX_MERGE_CRISS_CROSS pr=${PR_NUMBER:-unknown} outcome=route_clean_merge bases=${_criss_cross_base_count} conflict_base=${_criss_cross_conflict_base:0:12}"
        echo "::warning::HEAD and origin/${BASE_BRANCH} have ${_criss_cross_base_count} merge bases. git merges them cleanly, but a single-base merge from ${_criss_cross_conflict_base:0:12} conflicts, so GitHub reports this PR as conflicting. Committing the clean merge so the PR becomes mergeable."
        echo "MERGE_CONFLICT=true" >> "$GITHUB_ENV"
        echo "MERGE_CRISS_CROSS_CLEAN=true" >> "$GITHUB_ENV"
        git merge --abort || true
        git reset --hard HEAD || true
        for d in scripts prompts; do
          if [ -d "${UNTRACKED_BACKUP}/${d}" ]; then
            cp -a "${UNTRACKED_BACKUP}/${d}" .
          fi
        done
        rm -rf "${UNTRACKED_BACKUP}"
        rm -f "${MERGE_STDERR_FILE}"
        exit 0
      fi
      if [ "${_criss_cross_probe_rc}" -ne 0 ]; then
        echo "AUTOFIX_MERGE_CRISS_CROSS pr=${PR_NUMBER:-unknown} outcome=probe_failed bases=${_criss_cross_base_count} rc=${_criss_cross_probe_rc}"
      else
        echo "AUTOFIX_MERGE_CRISS_CROSS pr=${PR_NUMBER:-unknown} outcome=no_single_base_conflict bases=${_criss_cross_base_count}"
      fi
    fi
  fi
  echo "No merge conflicts detected"
  # Only abort if a merge is actually in progress (MERGE_HEAD exists).
  # When the branch is already up-to-date, git merge succeeds immediately
  # without entering merge state, so there is nothing to abort.
  # Cleanup is best-effort: merge --abort and reset can fail when
  # the index is in an inconsistent state.  Use || true so cleanup
  # never hard-fails the job.
  if [ -f "$(git rev-parse --git-dir)/MERGE_HEAD" ]; then
    git merge --abort || true
  fi
  git reset --hard HEAD || true
  git clean -fd -e .ai/review_issue_ledger -e .ai/review_runtime ${_review_ledger_clean_excludes[@]+"${_review_ledger_clean_excludes[@]}"} || true
  rm -rf "${UNTRACKED_BACKUP}"
  rm -f "${MERGE_STDERR_FILE}"
  exit 0
else
  echo "Merge conflict detected"
  echo "MERGE_CONFLICT=true" >> "$GITHUB_ENV"
  # Conflict path is non-fatal: abort the simulated merge so the
  # working tree is clean for the conflict-resolver step, then
  # restore env dirs and exit 0.  The job must not fail here —
  # human review or the resolver step handles the actual conflict.
  # Cleanup is best-effort; || true prevents exit 128 from a
  # failed abort/reset from surfacing as a job failure.
  if [ -f "$(git rev-parse --git-dir)/MERGE_HEAD" ]; then
    git merge --abort || true
  fi
  # Restore untracked dirs so the conflict resolver's codex exec
  # has its full environment (scripts/, prompts/).
  for d in scripts prompts; do
    if [ -d "${UNTRACKED_BACKUP}/${d}" ]; then
      cp -a "${UNTRACKED_BACKUP}/${d}" .
    fi
  done
fi
rm -rf "${UNTRACKED_BACKUP}"
rm -f "${MERGE_STDERR_FILE}"
