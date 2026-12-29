#!/usr/bin/env bash
# Tail of the ci.yml step "Validation self-test unit tests" (job tests-system-python),
# moved verbatim for the ci.yml size budget (#12414; budget-watch issue,
# 402,774 bytes against the 430,000-byte contract-test ceiling).
#
# The step SOURCES this file (`source scripts/ci_validation_selftest_lanes.sh`) as its
# last line, so it runs in the step shell: exit, trap and set behave as
# they did inline. The module list stays inline in ci.yml because
# tests/test_ci_wires_every_test_file.py reads the paths from the workflow
# text, and a bash array cannot cross a `bash <file>` process boundary.
# Set inline by the step before it sources this file:
#   vst_commands (kind:path array), vst_lanes and vst_lane0_path. The EXIT
#   trap this body sets lands in the step shell, as it did inline.
#
# Everything below the marker is the step text with the YAML block
# indentation removed; tests/review_autofix_step_scripts.py
# (expanded_ci_text) splices it back in for the contract tests.
# shellcheck disable=SC2154
set -euo pipefail
# Sourced-only: run directly, the inline arrays above are unset.
[[ "${BASH_SOURCE[0]}" != "$0" ]] || { echo "::error::source this file from its ci.yml step; do not execute it" >&2; exit 2; }

# --- moved verbatim from ci.yml (#12414) ---
rm -f /tmp/validation_selftest_step_*.log /tmp/validation_selftest_step_*.rc \
  /tmp/validation_selftest_step_*.start_ms /tmp/validation_selftest_step_*.end_ms
# Bash's own clock first: on ubuntu-26.04 runners `date +%s%3N` (Rust
# coreutils) gave readings that went backwards within a run, which
# printed negative elapsed_ms. `date` stays as the fallback for bash < 5.
vst_now_ms() { if [[ "${EPOCHREALTIME:-}" =~ ^([0-9]+)[.,]([0-9]{6})$ ]]; then printf '%s\n' "$(( 10#${BASH_REMATCH[1]} * 1000 + 10#${BASH_REMATCH[2]} / 1000 ))"; else date +%s%3N; fi; }
vst_step_start_ms="$(vst_now_ms || true)"
case "${vst_step_start_ms}" in
  ''|*[!0-9]*)
    vst_step_start_ms=0
    echo "::warning::CI_SUBTEST clock unavailable; heartbeat elapsed_ms values will read 0" ;;
esac
# Lane 0 runs the security-audit contract module alone; the others go
# round-robin, in list order, to lanes 1 .. vst_lanes-1.
vst_lane_of=()
vst_rr=0
for vst_i in "${!vst_commands[@]}"; do
  if [ "${vst_commands[${vst_i}]#*:}" = "${vst_lane0_path}" ]; then
    vst_lane_of[${vst_i}]=0
  else
    vst_lane_of[${vst_i}]="$(( 1 + vst_rr % (vst_lanes - 1) ))"
    vst_rr="$(( vst_rr + 1 ))"
  fi
done
vst_pids=()
for (( vst_lane = 0; vst_lane < vst_lanes; vst_lane++ )); do
  (
    set +e
    for vst_i in "${!vst_commands[@]}"; do
      [ "${vst_lane_of[${vst_i}]}" = "${vst_lane}" ] || continue
      vst_kind="${vst_commands[${vst_i}]%%:*}"
      vst_path="${vst_commands[${vst_i}]#*:}"
      vst_stem="/tmp/validation_selftest_step_${vst_i}"
      echo "CI_SUBTEST_START subtest=${vst_path}"
      vst_now_ms > "${vst_stem}.start_ms"
      # An unknown kind fails closed instead of skipping the module.
      case "${vst_kind}" in
        py) PYTHONDONTWRITEBYTECODE=1 python3 "${vst_path}" > "${vst_stem}.log" 2>&1 ;;
        pytest) PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q -p no:cacheprovider "${vst_path}" > "${vst_stem}.log" 2>&1 ;;
        *) echo "unknown command kind: ${vst_kind}" > "${vst_stem}.log"; false ;;
      esac
      vst_rc="$?"
      vst_now_ms > "${vst_stem}.end_ms"
      # Written last: the heartbeat treats a command with an rc file as finished.
      echo "${vst_rc}" > "${vst_stem}.rc"
    done
  ) &
  vst_pids+=("$!")
done
# Heartbeat while lanes run. sleep gets its own /dev/null fds so an
# orphaned sleep cannot hold the step's output pipe open.
(
  while sleep 30 </dev/null >/dev/null 2>&1; do
    vst_running=()
    vst_pending=0
    for vst_i in "${!vst_commands[@]}"; do
      [ ! -e "/tmp/validation_selftest_step_${vst_i}.rc" ] || continue
      vst_pending="$(( vst_pending + 1 ))"
      [ ! -e "/tmp/validation_selftest_step_${vst_i}.start_ms" ] || vst_running+=("${vst_commands[${vst_i}]#*:}")
    done
    [ "${vst_pending}" -gt 0 ] || break
    vst_beat_ms="$(vst_now_ms || true)"
    vst_beat_elapsed_ms=0
    case "${vst_beat_ms}" in
      ''|*[!0-9]*) ;;
      *) [ "${vst_step_start_ms}" = "0" ] || vst_beat_elapsed_ms="$((10#${vst_beat_ms} - 10#${vst_step_start_ms}))" ;;
    esac
    # A clock that steps backwards reads as 0, never a negative value.
    [ "${vst_beat_elapsed_ms}" -ge 0 ] || vst_beat_elapsed_ms=0
    vst_running_csv="$(IFS=,; echo "${vst_running[*]}")"
    echo "CI_SUBTEST_HEARTBEAT running=${vst_running_csv:-none} elapsed_ms=${vst_beat_elapsed_ms}"
  done
) &
vst_heartbeat_pid="$!"
# The trap never calls exit, so the step keeps its own exit status.
trap 'kill "${vst_heartbeat_pid}" 2>/dev/null || true; wait "${vst_heartbeat_pid}" 2>/dev/null || true' EXIT
# Reap every lane before judging any command, so none is left orphaned.
for vst_pid in "${vst_pids[@]}"; do
  wait "${vst_pid}" || true
done
vst_failed=()
vst_failed_ids=()
for vst_i in "${!vst_commands[@]}"; do
  vst_path="${vst_commands[${vst_i}]#*:}"
  vst_stem="/tmp/validation_selftest_step_${vst_i}"
  # A missing or non-numeric exit code counts as a failure.
  vst_rc="$(cat "${vst_stem}.rc" 2>/dev/null || echo 1)"
  case "${vst_rc}" in
    ''|*[!0-9]*) vst_rc=1 ;;
  esac
  # Timing is telemetry only: a missing or non-numeric start time gives 0;
  # a missing or non-numeric end time is replaced by the current clock.
  vst_start_ms="$(cat "${vst_stem}.start_ms" 2>/dev/null || true)"
  vst_end_ms="$(cat "${vst_stem}.end_ms" 2>/dev/null || true)"
  case "${vst_end_ms}" in
    ''|*[!0-9]*) vst_end_ms="$(vst_now_ms || true)" ;;
  esac
  vst_elapsed_ms=0
  case "${vst_start_ms}:${vst_end_ms}" in
    :*|*:|*[!0-9:]*) ;;
    *) vst_elapsed_ms="$((10#${vst_end_ms} - 10#${vst_start_ms}))" ;;
  esac
  # As in the heartbeat, a clock that steps backwards reads as 0.
  [ "${vst_elapsed_ms}" -ge 0 ] || vst_elapsed_ms=0
  echo "CI_SUBTEST_END subtest=${vst_path} elapsed_ms=${vst_elapsed_ms} rc=${vst_rc}"
  echo "::group::validation self-test module ${vst_path}"
  # "| " prefix: PR-controlled test output cannot act as a workflow command.
  { cat "${vst_stem}.log" 2>/dev/null || true; } | sed 's/^/| /'
  echo "::endgroup::"
  if [ "${vst_rc}" != "0" ]; then
    vst_failed+=("${vst_path}")
    vst_failed_ids+=("${vst_i}")
  fi
done
# Repeat failing modules' tails outside the collapsed groups. Each line
# gets a "| " prefix so log text cannot act as a workflow command.
for vst_j in "${!vst_failed[@]}"; do
  echo "--- validation self-test module ${vst_failed[${vst_j}]} failed; last 40 log lines:"
  { tail -n 40 "/tmp/validation_selftest_step_${vst_failed_ids[${vst_j}]}.log" 2>/dev/null || true; } | sed 's/^/| /'
done
if [ "${#vst_failed[@]}" -gt 0 ]; then
  echo "::error::validation self-test modules failed: ${vst_failed[*]}"
  exit 1
fi
