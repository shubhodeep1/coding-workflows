#!/usr/bin/env bash
# Shard judge for the orchestrate-poll test steps in ci.yml (#11952, ci.yml
# size budget): "Orchestrate poll process unit tests" (orchestrate-poll) and
# "Orchestrate poll process offloaded unit tests" (tests-system-python) both
# call it after every shard subprocess is reaped. It reads the
# /tmp/poll_shard_<n>.{txt,log,rc} files those steps leave, prints each shard
# log in a group, repeats failing tests after the last group and exits 1 when
# any shard failed. The release workflows keep their own inline copies.
set -euo pipefail

# The caller passes its shard count. No default: judging fewer shards than
# ran would pass a step whose other shards failed, so fail closed instead.
shards="${CI_POLL_SHARD_JUDGE_SHARDS:-}"
# The callers validate with `[ "${shards}" -ge 1 ]`, which also accepts
# surrounding whitespace and a leading "+"; accept those too so a count the
# caller ran with is never rejected here, then canonicalise it below.
shards="${shards#"${shards%%[![:space:]]*}"}"
shards="${shards%"${shards##*[![:space:]]}"}"
shards="${shards#+}"
case "${shards}" in
  ''|*[!0-9]*) shards_valid=0 ;;
  *) shards_valid=1 ;;
esac
if [ "${shards_valid}" -ne 1 ] || [ "${shards}" -lt 1 ]; then
  echo "::error::CI_POLL_SHARD_JUDGE_SHARDS='${shards}' is not a positive integer; cannot judge orchestrate-poll shards."
  exit 1
fi
shards="$((10#${shards}))"

# --- shard judge (moved verbatim from ci.yml, #11952) ---
shard_failures=0
shard_failure_lines=()
# One line per failed shard, printed after the loop (outside every
# ::group::) so the failing test names reach the log tail and the
# job annotations (#6889). Only names matching [A-Za-z0-9_] are
# printed, so test output cannot inject workflow commands here.
shard_failure_summaries=()
failed_shard_ids=()
for shard in $(seq 0 "$((shards - 1))"); do
  [ -s "/tmp/poll_shard_${shard}.txt" ] || continue
  # A shard with tests but no log died before its runner started, so
  # its tests never ran: count it as failed instead of skipping it.
  if [ ! -f "/tmp/poll_shard_${shard}.log" ]; then
    echo "::error::orchestrate-poll shard ${shard} produced no log; its tests did not run"
    shard_failures=$((shard_failures + 1))
    shard_failure_lines+=("shard ${shard}: no log recorded, its tests did not run")
    shard_failure_summaries+=("orchestrate-poll shard ${shard} exit none failed tests: no log (tests did not run)")
    failed_shard_ids+=("${shard}")
    continue
  fi
  echo "::group::orchestrate-poll shard ${shard} ($(wc -l < "/tmp/poll_shard_${shard}.txt" | tr -d '[:space:]') tests)"
  cat "/tmp/poll_shard_${shard}.log"
  echo "::endgroup::"
  # A missing .rc means the subshell died before recording one; treat
  # that as a failure rather than silently passing the shard.
  shard_rc="$(cat "/tmp/poll_shard_${shard}.rc" 2>/dev/null || echo 1)"
  case "${shard_rc}" in
    ''|*[!0-9]*) shard_rc=1 ;;
  esac
  if [ "${shard_rc}" -ne 0 ]; then
    echo "::error::orchestrate-poll shard ${shard} failed (exit ${shard_rc})"
    # Name the failing tests in annotations (#6885): the per-shard
    # log above sits inside a ::group:: that triage cannot read.
    # Match the runner's exact "  FAIL  <name>: ..." prefix, cap at
    # 20 lines, and escape workflow-command data. Without a FAIL
    # line (interrupted shard), print the log tail with a prefix so
    # log text can never start a workflow command.
    mapfile -t shard_fail_lines < <(grep -a -E '^  FAIL  ' "/tmp/poll_shard_${shard}.log" | head -n 20 || true)
    if [ "${#shard_fail_lines[@]}" -gt 0 ]; then
      for shard_fail_line in "${shard_fail_lines[@]}"; do
        shard_fail_line="${shard_fail_line//%/%25}"
        shard_fail_line="${shard_fail_line//$'\r'/%0D}"
        shard_fail_line="${shard_fail_line//$'\n'/%0A}"
        echo "::error::orchestrate-poll shard ${shard}: ${shard_fail_line#  }"
      done
    else
      echo "::error::orchestrate-poll shard ${shard} had no FAIL line; last log lines follow"
      while IFS= read -r shard_tail_line || [ -n "${shard_tail_line}" ]; do
        echo "orchestrate-poll shard ${shard} | ${shard_tail_line}"
      done < <(tail -n 20 "/tmp/poll_shard_${shard}.log" || true)
    fi
    shard_failures=$((shard_failures + 1))
    # Prefer the runner's FAIL line (it carries the exception); fall back
    # to its "complete" fail events; else say no failure was recorded.
    # Every match is kept so the "... and <k> more" count below is exact.
    # `-a`: a NUL byte in the log must not turn the matches into grep's
    # "Binary file ... matches" line.
    mapfile -t shard_fail_matches < <(grep -a -E '^[[:space:]]*FAIL[[:space:]]' "/tmp/poll_shard_${shard}.log" 2>/dev/null || true)
    if [ "${#shard_fail_matches[@]}" -eq 0 ]; then
      mapfile -t shard_fail_matches < <(grep -a -E '^TEST_CASE_EVENT: .*"event":"complete"' "/tmp/poll_shard_${shard}.log" 2>/dev/null | grep -a -F '"status":"fail"' || true)
    fi
    if [ "${#shard_fail_matches[@]}" -eq 0 ]; then
      shard_failure_lines+=("shard ${shard}: exit ${shard_rc}, no FAIL line recorded (runner likely died)")
    else
      for shard_fail_match in "${shard_fail_matches[@]}"; do
        shard_failure_lines+=("shard ${shard}: ${shard_fail_match#"${shard_fail_match%%[![:space:]]*}"}")
      done
    fi
    # `|| true`: under pipefail a grep with no match would abort the
    # step before the tally below.
    shard_failed_names="$(grep -a -E '^  FAIL  [A-Za-z0-9_]+:' "/tmp/poll_shard_${shard}.log" \
      | sed -E 's/^  FAIL  ([A-Za-z0-9_]+):.*/\1/' | awk '!seen[$0]++' || true)"
    if [ -z "${shard_failed_names}" ]; then
      shard_failed_list="no FAIL lines (process failure)"
    else
      shard_failed_count="$(printf '%s\n' "${shard_failed_names}" | wc -l | tr -d '[:space:]')"
      # Here-string: `printf | head` can end with SIGPIPE (exit 141) once head
      # has its 20 lines, and pipefail then aborts the step before the tally.
      shard_failed_list="$(head -n 20 <<<"${shard_failed_names}" | paste -sd ',' - | sed 's/,/, /g')"
      if [ "${shard_failed_count}" -gt 20 ]; then
        shard_failed_list="${shard_failed_list} (+$((shard_failed_count - 20)) more)"
      fi
    fi
    shard_failure_summaries+=("orchestrate-poll shard ${shard} exit ${shard_rc} failed tests: ${shard_failed_list}")
    failed_shard_ids+=("${shard}")
  fi
done
if [ "${shard_failures}" -ne 0 ]; then
  # Issue #6946 (triage of PR #6940): each shard log above sits in a
  # collapsed group, so the log tail showed only the last shard's
  # passing summary and never the failing test. Repeat each failed
  # shard's FAIL lines and log tail here, after the last group.
  # Copied log lines are prefixed so they cannot act as workflow
  # commands; the annotation carries only [A-Za-z0-9_] test names.
  echo "orchestrate-poll failed-shard summary (full shard logs are in the groups above):"
  for failed_shard in "${failed_shard_ids[@]}"; do
    failed_shard_log="/tmp/poll_shard_${failed_shard}.log"
    if [ ! -f "${failed_shard_log}" ]; then
      echo "  shard ${failed_shard}: no log; its tests did not run"
      continue
    fi
    failed_test_names="$({ grep -a -m 10 -E '^  FAIL  [A-Za-z0-9_]+:' "${failed_shard_log}" || true; } \
      | sed -E 's/^  FAIL  ([A-Za-z0-9_]+):.*/\1/' | tr '\n' ' ')"
    if [ -n "${failed_test_names// /}" ]; then
      echo "::error::orchestrate-poll shard ${failed_shard} failing tests: ${failed_test_names% }"
    fi
    echo "  shard ${failed_shard}: FAIL lines (first 50):"
    { grep -a -m 50 -E '^  FAIL  ' "${failed_shard_log}" || true; } | sed 's/^/    | /'
    echo "  shard ${failed_shard}: last 20 log lines:"
    tail -n 20 "${failed_shard_log}" | sed 's/^/    | /'
  done
  # At most 20 annotations; CR removed, cut to 400 characters, then "%"
  # escaped so a test message cannot break the annotation syntax.
  shard_failure_shown=0
  for shard_failure_line in "${shard_failure_lines[@]}"; do
    if [ "${shard_failure_shown}" -ge 20 ]; then
      break
    fi
    shard_failure_line="${shard_failure_line//$'\r'/}"
    shard_failure_line="${shard_failure_line:0:400}"
    shard_failure_line="${shard_failure_line//\%/%25}"
    echo "::error::orchestrate-poll failing test: ${shard_failure_line}"
    shard_failure_shown=$((shard_failure_shown + 1))
  done
  if [ "${#shard_failure_lines[@]}" -gt 20 ]; then
    echo "::error::orchestrate-poll failing test: ... and $(( ${#shard_failure_lines[@]} - 20 )) more (see the shard groups above)"
  fi
  for shard_failure_summary in "${shard_failure_summaries[@]}"; do
    echo "::error::${shard_failure_summary}"
  done
  echo "::error::${shard_failures} orchestrate-poll shard(s) failed."
  exit 1
fi
