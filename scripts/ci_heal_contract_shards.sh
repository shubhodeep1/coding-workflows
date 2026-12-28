#!/usr/bin/env bash
# Tail of the ci.yml step "Workflow failure heal contract and driver tests" (job tests-heal-plan-and-validation),
# moved verbatim for the ci.yml size budget (#12414; budget-watch issue,
# 402,774 bytes against the 430,000-byte contract-test ceiling).
#
# The step SOURCES this file (`source scripts/ci_heal_contract_shards.sh`) as its
# last line, so it runs in the step shell: exit, trap and set behave as
# they did inline. The module list stays inline in ci.yml because
# tests/test_ci_wires_every_test_file.py reads the paths from the workflow
# text, and a bash array cannot cross a `bash <file>` process boundary.
# Set inline by the step before it sources this file:
#   heal_shards (shard count) and heal_all_modules (module array), plus env
#   CI_HEAL_PART and CI_HEAL_RUN_ALL_PARTS. The step body is the YAML anchor
#   &heal_contract_driver_run, so the moved parts 2 and 3 (aliases) source
#   this script too.
#
# Everything below the marker is the step text with the YAML block
# indentation removed; tests/review_autofix_step_scripts.py
# (expanded_ci_text) splices it back in for the contract tests.
# shellcheck disable=SC2154
set -euo pipefail
# Sourced-only: run directly, the inline arrays above are unset.
[[ "${BASH_SOURCE[0]}" != "$0" ]] || { echo "::error::source this file from its ci.yml step; do not execute it" >&2; exit 2; }

# --- moved verbatim from ci.yml (#12414) ---
rm -f /tmp/heal_collect.log /tmp/heal_tests.txt /tmp/heal_part_tests.txt /tmp/heal_shard_*.txt /tmp/heal_shard_*.log /tmp/heal_shard_*.rc
# Keep the raw collect output so a collection error prints its traceback.
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest --collect-only -q -p no:cacheprovider "${heal_all_modules[@]}" \
  > /tmp/heal_collect.log 2>&1 \
  || { cat /tmp/heal_collect.log; echo "::error::Test collection failed for the workflow failure heal modules."; exit 1; }
# Keep only IDs that start with "<module>::" (anchored, so the main
# module's prefix does not match its _queue or _verify siblings), then
# group parametrized cases under their test function. A listed module
# that collects nothing would drop out silently, so it fails the step.
: > /tmp/heal_tests.txt
heal_empty_modules=()
for heal_listed_module in "${heal_all_modules[@]}"; do
  heal_listed_ids="$(awk -v m="${heal_listed_module}::" 'index($0, m) == 1' /tmp/heal_collect.log \
    | sed 's/\[.*$//' | awk '!seen[$0]++')"
  if [ -z "${heal_listed_ids}" ]; then
    heal_empty_modules+=("${heal_listed_module}")
    continue
  fi
  printf '%s\n' "${heal_listed_ids}" >> /tmp/heal_tests.txt
done
if [ "${#heal_empty_modules[@]}" -gt 0 ]; then
  for heal_listed_module in "${heal_empty_modules[@]}"; do
    echo "::error::No tests collected from ${heal_listed_module}."
  done
  exit 1
fi
heal_test_count="$(wc -l < /tmp/heal_tests.txt | tr -d '[:space:]')"
if ! [ "${heal_test_count}" -ge 1 ] 2>/dev/null; then
  echo "::error::No tests collected from the workflow failure heal modules."
  exit 1
fi
echo "heal modules: ${heal_test_count} test functions from ${#heal_all_modules[@]} modules across ${heal_shards} shards"
# Part selection (#11763). A bad part number would silently skip a
# third of the functions, so it fails instead of falling back.
heal_parts=3
heal_part="${CI_HEAL_PART:-}"
if ! [ "${heal_part}" -ge 1 ] 2>/dev/null || [ "${heal_part}" -gt "${heal_parts}" ]; then
  echo "::error::Invalid workflow failure heal part '${heal_part}' of '${heal_parts}'."
  exit 1
fi
heal_part_label="${heal_part}"
if [ "${CI_HEAL_RUN_ALL_PARTS:-false}" = "true" ]; then
  echo "heal parts: all ${heal_parts} parts run in this step (held delta run)"
  heal_part_label="all"
else
  awk -v n="${heal_part}" -v total="${heal_parts}" 'NR % total == n % total' \
    /tmp/heal_tests.txt > /tmp/heal_part_tests.txt
  mv /tmp/heal_part_tests.txt /tmp/heal_tests.txt
fi
heal_part_count="$(wc -l < /tmp/heal_tests.txt | tr -d '[:space:]')"
if ! [ "${heal_part_count}" -ge 1 ] 2>/dev/null; then
  echo "::error::No tests selected for workflow failure heal part ${heal_part_label}."
  exit 1
fi
echo "heal part ${heal_part_label} of ${heal_parts}: ${heal_part_count} test functions"
heal_shard_pids=()
for shard in $(seq 0 "$((heal_shards - 1))"); do
  awk -v n="${shard}" -v total="${heal_shards}" 'NR % total == n' \
    /tmp/heal_tests.txt > "/tmp/heal_shard_${shard}.txt"
  [ -s "/tmp/heal_shard_${shard}.txt" ] || continue
  (
    mapfile -t shard_tests < "/tmp/heal_shard_${shard}.txt"
    set +e
    PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q -p no:cacheprovider \
      "${shard_tests[@]}" > "/tmp/heal_shard_${shard}.log" 2>&1
    echo "$?" > "/tmp/heal_shard_${shard}.rc"
  ) &
  heal_shard_pids+=("$!")
done
# Reap every shard before judging any, so none is left orphaned.
for shard_pid in "${heal_shard_pids[@]}"; do
  wait "${shard_pid}" || true
done
heal_failed_shards=()
for shard in $(seq 0 "$((heal_shards - 1))"); do
  [ -s "/tmp/heal_shard_${shard}.txt" ] || continue
  echo "::group::workflow failure heal modules shard ${shard}"
  { cat "/tmp/heal_shard_${shard}.log" 2>/dev/null || true; } | sed 's/^/| /'
  echo "::endgroup::"
  shard_rc="$(cat "/tmp/heal_shard_${shard}.rc" 2>/dev/null || true)"
  if [ "${shard_rc}" != "0" ]; then
    heal_failed_shards+=("${shard}")
  fi
done
# Repeat failing shards' tails outside the collapsed groups. Each line
# gets a "| " prefix so log text cannot act as a workflow command.
for shard in "${heal_failed_shards[@]}"; do
  echo "--- workflow failure heal modules shard ${shard} failed; last 40 log lines:"
  { tail -n 40 "/tmp/heal_shard_${shard}.log" 2>/dev/null || true; } | sed 's/^/| /'
done
if [ "${#heal_failed_shards[@]}" -gt 0 ]; then
  echo "::error::workflow failure heal modules shards failed: ${heal_failed_shards[*]}"
  exit 1
fi
