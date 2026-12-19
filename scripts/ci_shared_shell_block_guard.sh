#!/usr/bin/env bash
# Body of the `.github/workflows/ci.yml` static-checks step
# "Shared shell-block anti-regression checks", moved out of the workflow
# verbatim to keep ci.yml under its size budget (#11186). Reads only paths
# relative to the working directory; tests/test_ci_shared_shell_block_guard.py
# runs it against fixture trees.
set -euo pipefail

ci_guard_report_failure() {
  local ci_guard_identifier="$1"
  local ci_guard_condition="$2"
  local ci_guard_file_path="$3"
  local ci_guard_line_number="$4"
  local ci_guard_expected_policy="$5"
  local ci_guard_scanned_file_set="$6"
  printf '::error::CI_GUARD_FAILURE guard=%s check=%s file=%s line=%s expected=%s scanned_files=%s\n' \
    "${ci_guard_identifier}" \
    "${ci_guard_condition}" \
    "${ci_guard_file_path}" \
    "${ci_guard_line_number}" \
    "${ci_guard_expected_policy}" \
    "${ci_guard_scanned_file_set}"
}

ci_guard_codex_files=(
  .github/workflows/clarify.yml
  .github/workflows/plan.yml
  .github/workflows/implement.yml
  .github/workflows/review_autofix.yml
  scripts/validate_process.sh
)
ci_guard_codex_scanned="$(IFS=,; echo "${ci_guard_codex_files[*]}")"
ci_guard_failure_count=0
# Use ubiquitous grep instead of ripgrep so this gate does not
# fail on runner images that omit `rg`.
for ci_guard_file in "${ci_guard_codex_files[@]}"; do
  while IFS= read -r ci_guard_line; do
    ci_guard_report_failure \
      "codex-config-shared-helper" \
      "forbidden-inline-config-assembly" \
      "${ci_guard_file}" \
      "${ci_guard_line}" \
      "scripts/codex_helpers.sh:codex_config_assemble" \
      "${ci_guard_codex_scanned}"
    ci_guard_failure_count=$((ci_guard_failure_count + 1))
  done < <(
    grep -nE 'bash ("\$\{[^}]+\}/|scripts/)?write_codex_config\.sh|WRITE_CODEX_CONFIG=' \
      "${ci_guard_file}" | cut -d: -f1 || true
  )
done
if [ "${ci_guard_failure_count}" -ne 0 ]; then
  exit 1
fi

ci_guard_required_codex_files=(
  .github/workflows/clarify.yml
  .github/workflows/plan.yml
  .github/workflows/implement.yml
  scripts/validate_process.sh
)
ci_guard_required_codex_scanned="$(IFS=,; echo "${ci_guard_required_codex_files[*]}")"
for ci_guard_file in "${ci_guard_required_codex_files[@]}"; do
  if ! grep -q 'codex_config_assemble' "${ci_guard_file}"; then
    ci_guard_report_failure \
      "codex-config-shared-helper" \
      "required-helper-missing" \
      "${ci_guard_file}" \
      "none" \
      "codex_config_assemble" \
      "${ci_guard_required_codex_scanned}"
    exit 1
  fi
done

ci_guard_review_file=.github/workflows/review_autofix.yml
ci_guard_review_scanned="${ci_guard_review_file}"
if grep -q 'codex_config_assemble' .github/workflows/review_autofix.yml; then
  while IFS= read -r ci_guard_line; do
    ci_guard_report_failure \
      "opencode-only-review" \
      "forbidden-codex-config-assembly" \
      "${ci_guard_review_file}" \
      "${ci_guard_line}" \
      "OpenCode-only-review-without-codex_config_assemble" \
      "${ci_guard_review_scanned}"
  done < <(grep -n 'codex_config_assemble' "${ci_guard_review_file}" | cut -d: -f1 || true)
  exit 1
fi

ci_guard_memory_files=(
  .github/workflows/clarify.yml
  .github/workflows/plan.yml
  .github/workflows/implement.yml
  .github/workflows/validate.yml
  .github/workflows/review_autofix.yml
)
ci_guard_memory_scanned="$(IFS=,; echo "${ci_guard_memory_files[*]}")"
for ci_guard_file in "${ci_guard_memory_files[@]}"; do
  if ! grep -q 'memory_bootstrap' "${ci_guard_file}"; then
    ci_guard_report_failure \
      "memory-bootstrap-shared-helper" \
      "required-helper-missing" \
      "${ci_guard_file}" \
      "none" \
      "memory_bootstrap" \
      "${ci_guard_memory_scanned}"
    exit 1
  fi
done

ci_guard_telegram_files=(
  .github/workflows/clarify.yml
  .github/workflows/plan.yml
  .github/workflows/implement.yml
  .github/workflows/review_autofix.yml
)
ci_guard_telegram_scanned="$(IFS=,; echo "${ci_guard_telegram_files[*]}")"
for ci_guard_file in "${ci_guard_telegram_files[@]}"; do
  if ! grep -q 'tg_send_phase_failure' "${ci_guard_file}"; then
    ci_guard_report_failure \
      "telegram-failure-shared-helper" \
      "required-helper-missing" \
      "${ci_guard_file}" \
      "none" \
      "tg_send_phase_failure" \
      "${ci_guard_telegram_scanned}"
    exit 1
  fi
done

ci_guard_watchdog_files=(
  .github/workflows/implement.yml
  scripts/review_apply_fixes.sh
  scripts/validate_process.sh
)
ci_guard_watchdog_scanned="$(IFS=,; echo "${ci_guard_watchdog_files[*]}")"
ci_guard_failure_count=0
for ci_guard_file in "${ci_guard_watchdog_files[@]}"; do
  while IFS= read -r ci_guard_line; do
    ci_guard_report_failure \
      "watchdog-shared-helper" \
      "forbidden-inline-stall-parser" \
      "${ci_guard_file}" \
      "${ci_guard_line}" \
      "scripts/watchdog_helpers.sh" \
      "${ci_guard_watchdog_scanned}"
    ci_guard_failure_count=$((ci_guard_failure_count + 1))
  done < <(
    grep -nE 'read_codex_stall_guard_state\(\)|read_validate_codex_stall_guard_state\(\)|codex_stall_guard_kill_detected\(\)|resolve_editor_network_probe_pid\(\)|_reap_editor_fifo_holders\(\)' \
      "${ci_guard_file}" | cut -d: -f1 || true
  )
done
if [ "${ci_guard_failure_count}" -ne 0 ]; then
  exit 1
fi

for ci_guard_file in "${ci_guard_watchdog_files[@]}"; do
  if ! grep -qE 'watchdog_helpers\.sh' "${ci_guard_file}"; then
    ci_guard_report_failure \
      "watchdog-shared-helper" \
      "required-helper-missing" \
      "${ci_guard_file}" \
      "none" \
      "watchdog_helpers.sh" \
      "${ci_guard_watchdog_scanned}"
    exit 1
  fi
done
