#!/usr/bin/env bash
# Tail of the ci.yml step "Promote cycle and blocked-verdict unit tests" (job tests-promote-stall-and-review),
# moved verbatim for the ci.yml size budget (#12414; budget-watch issue,
# 402,774 bytes against the 430,000-byte contract-test ceiling).
#
# The step SOURCES this file (`source scripts/ci_promote_cycle_blocked_verdict_shards.sh`) as its
# last line, so it runs in the step shell: exit, trap and set behave as
# they did inline. The module list stays inline in ci.yml because
# tests/test_ci_wires_every_test_file.py reads the paths from the workflow
# text, and a bash array cannot cross a `bash <file>` process boundary.
# Set inline by the step before it sources this file:
#   pc_shards (shard count) and pc_modules (module array).
#
# Everything below the marker is the step text with the YAML block
# indentation removed; tests/review_autofix_step_scripts.py
# (expanded_ci_text) splices it back in for the contract tests.
# shellcheck disable=SC2154
set -euo pipefail
# Sourced-only: run directly, the inline arrays above are unset.
[[ "${BASH_SOURCE[0]}" != "$0" ]] || { echo "::error::source this file from its ci.yml step; do not execute it" >&2; exit 2; }

# --- moved verbatim from ci.yml (#12414) ---
rm -f /tmp/promote_cycle_collect.log /tmp/promote_cycle_tests.txt \
  /tmp/promote_cycle_shard_*.txt /tmp/promote_cycle_shard_*.log /tmp/promote_cycle_shard_*.rc
# Keep the raw collect output so a collection error prints its traceback.
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest --collect-only -q -p no:cacheprovider "${pc_modules[@]}" \
  > /tmp/promote_cycle_collect.log 2>&1 \
  || { sed 's/^/| /' /tmp/promote_cycle_collect.log; echo "::error::Test collection failed for the promote-cycle modules."; exit 1; }
: > /tmp/promote_cycle_tests.txt
for pc_module in "${pc_modules[@]}"; do
  pc_module_count="$({ grep -F "${pc_module}::" /tmp/promote_cycle_collect.log || true; } \
    | sed 's/\[.*$//' | awk '!seen[$0]++' | tee -a /tmp/promote_cycle_tests.txt | wc -l | tr -d '[:space:]')"
  # A module that drops out of collection must not pass silently.
  if ! [ "${pc_module_count}" -ge 1 ] 2>/dev/null; then
    echo "::error::No tests collected from ${pc_module}."
    exit 1
  fi
done
pc_test_count="$(wc -l < /tmp/promote_cycle_tests.txt | tr -d '[:space:]')"
if ! [ "${pc_test_count}" -ge 1 ] 2>/dev/null; then
  echo "::error::No tests collected from the promote-cycle modules."
  exit 1
fi
echo "promote-cycle modules: ${pc_test_count} test functions across ${pc_shards} shards"
pc_pids=()
for pc_shard in $(seq 0 "$((pc_shards - 1))"); do
  awk -v n="${pc_shard}" -v total="${pc_shards}" 'NR % total == n' \
    /tmp/promote_cycle_tests.txt > "/tmp/promote_cycle_shard_${pc_shard}.txt"
  [ -s "/tmp/promote_cycle_shard_${pc_shard}.txt" ] || continue
  (
    mapfile -t pc_shard_tests < "/tmp/promote_cycle_shard_${pc_shard}.txt"
    set +e
    PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q -p no:cacheprovider \
      "${pc_shard_tests[@]}" > "/tmp/promote_cycle_shard_${pc_shard}.log" 2>&1
    echo "$?" > "/tmp/promote_cycle_shard_${pc_shard}.rc"
  ) &
  pc_pids+=("$!")
done
# Reap every process before judging any, so none is left orphaned.
for pc_pid in "${pc_pids[@]}"; do
  wait "${pc_pid}" || true
done
pc_failed=()
for pc_shard in $(seq 0 "$((pc_shards - 1))"); do
  [ -s "/tmp/promote_cycle_shard_${pc_shard}.txt" ] || continue
  pc_stem="/tmp/promote_cycle_shard_${pc_shard}"
  echo "::group::promote-cycle step shard ${pc_shard}"
  # Prefix every line so log text cannot act as a workflow command.
  { cat "${pc_stem}.log" 2>/dev/null || true; } | sed 's/^/| /'
  echo "::endgroup::"
  # A missing or non-numeric exit code counts as a failure.
  pc_rc="$(cat "${pc_stem}.rc" 2>/dev/null || echo 1)"
  case "${pc_rc}" in
    ''|*[!0-9]*) pc_rc=1 ;;
  esac
  if [ "${pc_rc}" != "0" ]; then
    pc_failed+=("${pc_shard}")
  fi
done
# Repeat failing shards' tails outside the collapsed groups. Each line
# gets a "| " prefix so log text cannot act as a workflow command.
for pc_shard in "${pc_failed[@]}"; do
  echo "--- promote-cycle step shard ${pc_shard} failed; last 40 log lines:"
  { tail -n 40 "/tmp/promote_cycle_shard_${pc_shard}.log" 2>/dev/null || true; } | sed 's/^/| /'
done
if [ "${#pc_failed[@]}" -gt 0 ]; then
  echo "::error::promote-cycle step shards failed: ${pc_failed[*]}"
  exit 1
fi
