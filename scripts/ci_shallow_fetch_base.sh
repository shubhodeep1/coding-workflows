#!/usr/bin/env bash
# Body of the three `.github/workflows/ci.yml` steps
#   "Fetch base commits for the shallow checkout (hooks and orchestrator)"
#   "Fetch base commits for the shallow checkout (release and log analysis)"
#   "Fetch base commits for the shallow checkout (system Python)"
# moved out of the workflow verbatim to keep ci.yml under its size budget
# (#11186). The step's env: passes PR_BASE_SHA, PUSH_BEFORE_SHA,
# FINAL_CI_PR_NUMBER and GH_TOKEN; tests/test_ci_shallow_checkout_contract.py
# runs this file against a local bare origin.
set -euo pipefail
# The checkout above is depth 1 (cut-ci-runner-time Phase 1). Two readers
# need more than the checked-out commit: tests/claude_template_drift.py
# diffs `base...HEAD`, which needs the merge-base, and the Prepare step's
# sync runs a per-path `git log` and `merge-base --is-ancestor`. So this
# step fetches a 200-commit window of HEAD and main plus the base (or push
# before) commit, and unshallows those two refs only when the merge-base
# is deeper. A missing commit fails the job; it never skips the parity or
# drift tests.
retry_delay="${SHALLOW_FETCH_RETRY_DELAY_SECONDS:-5}"
case "${retry_delay}" in
  ''|*[!0-9]*) retry_delay=5 ;;
esac
shallow_fetch() {
  local attempt
  for attempt in 1 2 3; do
    if git fetch --no-tags --quiet "$@"; then
      return 0
    fi
    if [ "${attempt}" -lt 3 ]; then
      sleep "$(( attempt * retry_delay ))"
    fi
  done
  return 1
}
event="${GITHUB_EVENT_NAME:-}"
head_commit="${GITHUB_SHA}"
head_fetch=("${head_commit}")
final_ci=false
if [ "${event}" = "workflow_dispatch" ] && [ -n "${FINAL_CI_PR_NUMBER:-}" ]; then
  # Final-CI dispatch run (Phase 4): the checkout is the PR's merge
  # ref, so HEAD is GitHub's test merge and its first parent is the
  # base tip, exactly what a pull_request run's base.sha names. The
  # base is resolved below and exported for the later steps.
  if ! [[ "${FINAL_CI_PR_NUMBER}" =~ ^[1-9][0-9]*$ ]]; then
    echo "::error::Shallow checkout: final-CI pr_number is not a pull request number."
    exit 1
  fi
  final_ci=true
  event="pull_request"
  head_commit="$(git rev-parse HEAD)"
  head_fetch=("${head_commit}")
  if [ "${CI_FINAL_MERGE_REF_LOCAL_MERGE:-}" = "${head_commit}" ]; then
    # scripts/ci_final_merge_ref_fresh.sh built this merge locally;
    # origin has only its parents, which carry the same history.
    head_fetch=("$(git rev-parse "${head_commit}^1")" "${GITHUB_SHA}")
  fi
fi
case "${GITHUB_REF:-}" in
  refs/heads/orchestrator/project-*) project_push=true ;;
  *) project_push=false ;;
esac
if [ "${event}" != "pull_request" ] && [ "${project_push}" != "true" ]; then
  # Pushes to main and stable read no base: the Prepare steps are off and
  # CLAUDE_PARITY_PR_BASE_SHA is empty.
  echo "Shallow checkout: ${event:-unknown} on ${GITHUB_REF:-unknown} reads no base commit; nothing to fetch."
  exit 0
fi
main_refspec="+refs/heads/main:refs/remotes/origin/main"
if ! shallow_fetch --depth=200 origin "${head_fetch[@]}" "${main_refspec}"; then
  echo "::error::Shallow checkout: could not fetch history for ${head_commit} and main from origin."
  exit 1
fi
base="${PR_BASE_SHA:-${PUSH_BEFORE_SHA:-}}"
if [ "${final_ci}" = "true" ]; then
  # The run's check-runs attach to GITHUB_SHA (the dispatched branch
  # tip), so the merge ref must merge exactly that head: a stale
  # merge ref would report another head's results on this one.
  merged_head="$(git rev-parse --verify --quiet "${head_commit}^2" || true)"
  if [ "${merged_head}" != "${GITHUB_SHA}" ]; then
    echo "::error::Shallow checkout: refs/pull/${FINAL_CI_PR_NUMBER}/merge merges ${merged_head:-no second parent}, not the dispatched head ${GITHUB_SHA}; this run cannot report on that head."
    exit 1
  fi
  base="$(git rev-parse --verify --quiet "${head_commit}^1" || true)"
  # One read for the base branch name (the Prepare step skips PRs
  # into stable, as pull_request runs do); a failed read only warns.
  final_base_ref="$(gh api "repos/${GITHUB_REPOSITORY}/pulls/${FINAL_CI_PR_NUMBER}" --jq '.base.ref // ""' 2>/dev/null || true)"
  if ! [[ "${final_base_ref}" =~ ^[A-Za-z0-9._/-]+$ ]]; then
    echo "::warning::Shallow checkout: could not read the base branch of PR #${FINAL_CI_PR_NUMBER}; the template-parity Prepare step runs as for a non-stable base."
    final_base_ref=""
  fi
  {
    echo "CI_FINAL_PR_BASE_SHA=${base}"
    echo "CI_FINAL_PR_BASE_REF=${final_base_ref}"
  } >> "${GITHUB_ENV}"
fi
shown_base="${base:-empty}"
base_usable=false
if [[ "${base}" =~ ^[0-9a-f]{40}$ ]]; then
  if [ -n "${base//0/}" ]; then
    if git cat-file -e "${base}^{commit}" 2>/dev/null || shallow_fetch --depth=1 origin "${base}"; then
      base_usable=true
    fi
  fi
elif [ -n "${base}" ]; then
  shown_base="invalid"
fi
if [ "${base_usable}" != "true" ]; then
  if [ "${event}" = "pull_request" ]; then
    echo "::error::Shallow checkout: the pull request base ${shown_base} is not a commit origin can serve; parity and drift tests cannot run."
    exit 1
  fi
  echo "::warning::Shallow checkout: push before=${shown_base} is not a reachable commit; the Prepare step falls back to the merge-base with main."
  base=""
fi
history_ready() {
  if [ -z "${base}" ]; then
    git merge-base HEAD origin/main >/dev/null 2>&1
  elif [ "${event}" = "pull_request" ]; then
    git merge-base "${base}" HEAD >/dev/null 2>&1
  fi
}
if ! history_ready; then
  if [ "$(git rev-parse --is-shallow-repository)" = "true" ]; then
    echo "Shallow checkout: the merge-base is deeper than the 200-commit window; unshallowing ${head_commit} and main."
    if ! shallow_fetch --unshallow origin "${head_fetch[@]}" "${main_refspec}"; then
      echo "::error::Shallow checkout: could not unshallow ${head_commit} and main from origin."
      exit 1
    fi
  fi
  if ! history_ready; then
    echo "::error::Shallow checkout: no common history between ${base:-HEAD} and HEAD/main after unshallow; parity and drift tests cannot run."
    exit 1
  fi
fi
echo "Shallow checkout: history ready for ${head_commit} (base=${base:-none})."
