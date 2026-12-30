#!/usr/bin/env bash
# Body of the "Show review sandbox prepare-failure evidence (failure only)" step in
# .github/workflows/review_autofix.yml, moved out of the workflow to keep it
# at or under 380,000 bytes, well under the 430,000-byte contract-test
# ceiling and GitHub's 512,000-byte workflow file limit (#12447). The step
# sources this file in its own shell, so the step's id:, if: and env: stay in
# the workflow; edit those there.
set -euo pipefail
set -uo pipefail
sbx_diag_token="$(od -An -N16 -tx1 /dev/urandom 2>/dev/null | tr -d ' \n' || true)"
[[ "${sbx_diag_token}" =~ ^[0-9a-f]{32}$ ]] || sbx_diag_token=""
sbx_diag_files=()
if [ -n "${RUNTIME_DIR:-}" ] && [ -d "${RUNTIME_DIR}" ]; then sbx_diag_files+=("${RUNTIME_DIR}"/summariser_*.log); fi
if [ -n "${PREVIOUS_REVIEWS_DIR:-}" ] && [ -d "${PREVIOUS_REVIEWS_DIR}" ]; then sbx_diag_files+=("${PREVIOUS_REVIEWS_DIR}"/*.log); fi
sbx_diag_lines=""
sbx_diag_seen=0
# sbx_diag_cause: a shown line names a prepare cause (an ::error::Review /
# Invalid review line, a failed REVIEW_SANDBOX_BUILD, or a Docker daemon /
# disk error), not only the AI_ENGINE_FALLBACK / REVIEW_UTILITY_ISOLATION
# status lines. sbx_diag_sandbox: a scanned log records a sandbox prepare
# failure, so the silent-cause hint is only printed for those runs.
sbx_diag_cause=0
sbx_diag_sandbox=0
sbx_diag_docker_re='Cannot connect to the Docker daemon|permission denied while trying to connect to the Docker daemon|[Nn]o space left on device'
for sbx_diag_file in ${sbx_diag_files[@]+"${sbx_diag_files[@]}"}; do
  { [ -f "${sbx_diag_file}" ] && [ -s "${sbx_diag_file}" ]; } || continue
  sbx_diag_seen=$((sbx_diag_seen + 1))
  [ "${sbx_diag_seen}" -le 40 ] || break
  if grep -qaE 'sandbox_prepare_failed|sandbox_unavailable|review sandbox could not be prepared' "${sbx_diag_file}" 2>/dev/null; then sbx_diag_sandbox=1; fi
  sbx_diag_name="$(basename "${sbx_diag_file}" | tr -cd 'A-Za-z0-9._-')"
  sbx_diag_match="$({ grep -aE "::(error|warning)::|Review (isolation requires|isolation support missing|ephemeral workspace mismatch|workspace path rejected|Claude support missing|sandbox)|Invalid review|prepare-ephemeral|REVIEW_SANDBOX_BUILD|REVIEW_UTILITY_ISOLATION|AI_ENGINE_FALLBACK|${sbx_diag_docker_re}" "${sbx_diag_file}" 2>/dev/null || true; } | tail -n 20 | tr -d '\000-\010\013-\037\177' | cut -c1-500 | sed -e 's/##\[/##\\[/g' -e "s/^/${sbx_diag_name:-log}: /" || true)"
  [ -n "${sbx_diag_match}" ] || continue
  sbx_diag_lines+="${sbx_diag_match}"$'\n'
  if grep -qaE "::error::(Review |Invalid review)|REVIEW_SANDBOX_BUILD .*outcome=fail|${sbx_diag_docker_re}" <<< "${sbx_diag_match}"; then sbx_diag_cause=1; fi
done
sbx_diag_hint="likely silent causes: a prepare timeout (the caller's timeout kills prepare-ephemeral before it logs a cause), a workspace snapshot failure, or Docker build/pull output without an error annotation (see the full per-reviewer logs artifact)."
# Sandbox attribution only when a scanned log records a sandbox prepare
# failure; otherwise the matched lines get a neutral group title.
sbx_diag_title="Reviewer side-log evidence (no review sandbox prepare failure recorded)"
[ "${sbx_diag_sandbox}" -eq 0 ] || sbx_diag_title="Review sandbox prepare-failure evidence"
if [ -n "${sbx_diag_lines}" ] && [ -n "${sbx_diag_token}" ]; then
  echo "::group::${sbx_diag_title}"
  echo "::stop-commands::${sbx_diag_token}"
  printf '%s' "${sbx_diag_lines}"
  echo "::${sbx_diag_token}::"
  echo "::endgroup::"
elif [ -n "${sbx_diag_lines}" ]; then
  echo "Reviewer side-log evidence lines were found but are not printed: no stop-commands token could be generated to neutralise them."
else
  echo "No review sandbox prepare-failure cause was found in the reviewer or summariser logs."
fi
if [ "${sbx_diag_cause}" -eq 0 ] && [ "${sbx_diag_sandbox}" -eq 1 ]; then
  echo "The logs record a review sandbox prepare failure but no line names its cause; ${sbx_diag_hint}"
fi
exit 0
