#!/usr/bin/env bash
# Tail of the ci.yml step "Promote cycle unit tests (moved part 3)" (job tests-promote-stall-and-review),
# moved verbatim for the ci.yml size budget (#12414; budget-watch issue,
# 402,774 bytes against the 430,000-byte contract-test ceiling).
#
# The step SOURCES this file (`source scripts/ci_promote_cycle_part3_shards.sh`) as its
# last line, so it runs in the step shell: exit, trap and set behave as
# they did inline. The module list stays inline in ci.yml because
# tests/test_ci_wires_every_test_file.py reads the paths from the workflow
# text, and a bash array cannot cross a `bash <file>` process boundary.
# Set inline by the step before it sources this file:
#   pcm_shards (shard count) and pcm_modules (module array).
#
# Everything below the marker is the step text with the YAML block
# indentation removed; tests/review_autofix_step_scripts.py
# (expanded_ci_text) splices it back in for the contract tests.
# shellcheck disable=SC2154
set -euo pipefail
# Sourced-only: run directly, the inline arrays above are unset.
[[ "${BASH_SOURCE[0]}" != "$0" ]] || { echo "::error::source this file from its ci.yml step; do not execute it" >&2; exit 2; }

# --- moved verbatim from ci.yml (#12414) ---
rm -f /tmp/promote_cycle_part3_collect.log /tmp/promote_cycle_part3_tests.txt \
  /tmp/promote_cycle_part3_shard_*.txt /tmp/promote_cycle_part3_shard_*.log /tmp/promote_cycle_part3_shard_*.rc
# Keep the raw collect output so a collection error prints its traceback.
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest --collect-only -q -p no:cacheprovider "${pcm_modules[@]}" \
  > /tmp/promote_cycle_part3_collect.log 2>&1 \
  || { sed 's/^/| /' /tmp/promote_cycle_part3_collect.log; echo "::error::Test collection failed for the promote-cycle part 3 modules."; exit 1; }
: > /tmp/promote_cycle_part3_tests.txt
for pcm_module in "${pcm_modules[@]}"; do
  pcm_module_count="$({ grep -F "${pcm_module}::" /tmp/promote_cycle_part3_collect.log || true; } \
    | sed 's/\[.*$//' | awk '!seen[$0]++' | tee -a /tmp/promote_cycle_part3_tests.txt | wc -l | tr -d '[:space:]')"
  # A module that drops out of collection must not pass silently.
  if ! [ "${pcm_module_count}" -ge 1 ] 2>/dev/null; then
    echo "::error::No tests collected from ${pcm_module}."
    exit 1
  fi
done
pcm_test_count="$(wc -l < /tmp/promote_cycle_part3_tests.txt | tr -d '[:space:]')"
if ! [ "${pcm_test_count}" -ge 1 ] 2>/dev/null; then
  echo "::error::No tests collected from the promote-cycle part 3 modules."
  exit 1
fi
echo "promote-cycle part 3 modules: ${pcm_test_count} test functions across ${pcm_shards} shards"
pcm_pids=()
for pcm_shard in $(seq 0 "$((pcm_shards - 1))"); do
  awk -v n="${pcm_shard}" -v total="${pcm_shards}" 'NR % total == n' \
    /tmp/promote_cycle_part3_tests.txt > "/tmp/promote_cycle_part3_shard_${pcm_shard}.txt"
  [ -s "/tmp/promote_cycle_part3_shard_${pcm_shard}.txt" ] || continue
  (
    mapfile -t pcm_shard_tests < "/tmp/promote_cycle_part3_shard_${pcm_shard}.txt"
    set +e
    PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q -p no:cacheprovider \
      "${pcm_shard_tests[@]}" > "/tmp/promote_cycle_part3_shard_${pcm_shard}.log" 2>&1
    echo "$?" > "/tmp/promote_cycle_part3_shard_${pcm_shard}.rc"
  ) &
  pcm_pids+=("$!")
done
# Reap every process before judging any, so none is left orphaned.
for pcm_pid in "${pcm_pids[@]}"; do
  wait "${pcm_pid}" || true
done
pcm_failed=()
for pcm_shard in $(seq 0 "$((pcm_shards - 1))"); do
  [ -s "/tmp/promote_cycle_part3_shard_${pcm_shard}.txt" ] || continue
  pcm_stem="/tmp/promote_cycle_part3_shard_${pcm_shard}"
  echo "::group::promote-cycle part 3 step shard ${pcm_shard}"
  # Prefix every line so log text cannot act as a workflow command.
  { cat "${pcm_stem}.log" 2>/dev/null || true; } | sed 's/^/| /'
  echo "::endgroup::"
  # A missing or non-numeric exit code counts as a failure.
  pcm_rc="$(cat "${pcm_stem}.rc" 2>/dev/null || echo 1)"
  case "${pcm_rc}" in
    ''|*[!0-9]*) pcm_rc=1 ;;
  esac
  if [ "${pcm_rc}" != "0" ]; then
    pcm_failed+=("${pcm_shard}")
  fi
done
# Repeat failing shards' tails outside the collapsed groups. Each line
# gets a "| " prefix so log text cannot act as a workflow command.
for pcm_shard in "${pcm_failed[@]}"; do
  echo "--- promote-cycle part 3 step shard ${pcm_shard} failed; last 40 log lines:"
  { tail -n 40 "/tmp/promote_cycle_part3_shard_${pcm_shard}.log" 2>/dev/null || true; } | sed 's/^/| /'
done
if [ "${#pcm_failed[@]}" -gt 0 ]; then
  echo "::error::promote-cycle part 3 step shards failed: ${pcm_failed[*]}"
  exit 1
fi
