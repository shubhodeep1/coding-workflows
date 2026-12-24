#!/usr/bin/env bash
# Body of the `.github/workflows/ci.yml` static-checks step
# "agents.md direct-edit check (CLAUDE.md §30)", moved out of the workflow
# verbatim to keep ci.yml under its size budget (#11334). FINAL_CI_PR_NUMBER and
# GH_TOKEN come from the step env:; GITHUB_SHA and GITHUB_REPOSITORY from the
# runner; CI_FINAL_MERGE_REF_LOCAL_MERGE from GITHUB_ENV (written by
# scripts/ci_final_merge_ref_fresh.sh). tests/test_check_agents_md_direct_edits.py,
# tests/test_ci_final_merge_ref_fresh.py and tests/test_ci_yml_step_scripts.py pin it.
set -euo pipefail
head_commit="${GITHUB_SHA}"
head_fetch=("${head_commit}")
if [ -n "${FINAL_CI_PR_NUMBER:-}" ]; then
  # Final-CI dispatch run (cut-ci-runner-time Phase 4): HEAD is the
  # PR's merge ref, and the pull_request skips above are applied from
  # the PR's metadata (one read; a failed read fails the step).
  if ! [[ "${FINAL_CI_PR_NUMBER}" =~ ^[1-9][0-9]*$ ]]; then
    echo "::error::final-CI pr_number is not a pull request number."
    exit 1
  fi
  pr_meta="$(gh api "repos/${GITHUB_REPOSITORY}/pulls/${FINAL_CI_PR_NUMBER}" --jq '[(.head.repo.full_name // ""), (.base.ref // ""), (.head.ref // ""), (.base.repo.default_branch // "")] | join(" ")')"
  read -r pr_head_repo pr_base_ref pr_head_ref pr_default_branch <<< "${pr_meta}"
  if [ "${pr_head_repo:-}" = "${GITHUB_REPOSITORY}" ] && [ -n "${pr_base_ref:-}" ] && [ "${pr_base_ref}" = "${pr_default_branch:-}" ]; then
    case "${pr_head_ref:-}" in
      orchestrator/project-*|auto/forward-merge-stable-*)
        echo "agents.md direct-edit check: PR #${FINAL_CI_PR_NUMBER} (${pr_head_ref}) is skipped, as on pull_request runs."
        exit 0
        ;;
    esac
  fi
  head_commit="$(git rev-parse HEAD)"
  head_fetch=("${head_commit}")
  if [ "${CI_FINAL_MERGE_REF_LOCAL_MERGE:-}" = "${head_commit}" ]; then
    # Built locally by scripts/ci_final_merge_ref_fresh.sh: origin
    # has only its parents.
    head_fetch=("$(git rev-parse "${head_commit}^1")" "${GITHUB_SHA}")
  fi
fi
git fetch --no-tags --depth=2 origin "${head_fetch[@]}"
PYTHONDONTWRITEBYTECODE=1 python3 scripts/check_agents_md_direct_edits.py \
  --base "$(git rev-parse "${head_commit}^1")" --head "${head_commit}"
