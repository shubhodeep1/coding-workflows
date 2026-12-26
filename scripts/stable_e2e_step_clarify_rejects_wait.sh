#!/usr/bin/env bash
# shellcheck shell=bash
# Body of the "Wait for clarify to flag for clarification" step (id: wait) of the clarify-rejects-unsolvable-test job in
# .github/workflows/test-and-mark-stable.yml, moved here verbatim (#11600)
# to keep that workflow 50,000+ bytes under the 430,000-byte test ceiling
# (tests/test_test_and_mark_stable_step_scripts_contract.py). The step keeps
# its name, id and env in the workflow; its run: block checks
# STABLE_E2E_STEP_SCRIPTS_VERIFIED and sources a github.sha-pinned copy of
# this file from RUNNER_TEMP, so exit/GITHUB_OUTPUT act on the step. The
# relative scripts/ sources below resolve in the job's main checkout, as before.
declare -F gh_api_retry >/dev/null || source scripts/gh_helpers.sh  # #10225: rate-limit-aware reads
set -euo pipefail
# Issue #10910: runner-queue time does not count against the 1500 s;
# at the deadline the helper extends it while the clarify job waits
# for a runner, or sets it to started_at + 1500. A missing helper or
# a failed read keeps the fixed deadline (fail open).
CNW_HELPER=0
if [ -f scripts/test_and_mark_stable_clarify_negative_wait.sh ] && source scripts/test_and_mark_stable_clarify_negative_wait.sh; then
  CNW_HELPER=1
fi
DEADLINE=$(( $(date +%s) + 1500 ))
OUTCOME=""
# Race-resistance: clarify may transit through `ai:planning`
# briefly during a multi-cycle clarification before settling on
# `ai:awaiting-clarification`. Require any planning/approval
# label to persist for two consecutive polls AND ≥45s before
# treating it as terminal "false positive". Rejection labels
# are always terminal — once they appear the orchestrator does
# not regress to planning, so single observation is sufficient.
PLANNING_FIRST_SEEN=0
PLANNING_PERSIST_REQUIRED_SECS=45
# `ai:clarification` is applied at the start of every clarify
# run (see clarify.yml:399) and removed when the workflow
# transitions to ai:planning ("no questions needed" path,
# clarify.yml:416 / 1042). Treating a single observation as
# terminal would falsely pass when clarify swaps to planning
# within seconds, so require the label to persist
# CLARIFY_PERSIST_REQUIRED_SECS while no planning/approval
# label has appeared. Dedicated terminal labels
# (ai:awaiting-clarification, ai:clarify-failed, ai:rejected,
# ai:clarification-needed) and the bot question comment marker
# remain immediate-terminal — they are not part of the
# in-flight transient state machine.
CLARIFY_FIRST_SEEN=0
CLARIFY_PERSIST_REQUIRED_SECS=60
# #11059: a poll whose reads took >= CLARIFY_NEG_SLOW_POLL_SECS (a
# rate-limit reset wait) extends the deadline, up to
# CLARIFY_NEG_CREDIT_MAX_SECS in total. Past the deadline the loop
# keeps going only while a confirmation timer started before it is
# running. No new poll starts at or after CLARIFY_NEG_HARD_DEADLINE;
# a poll already running can overrun it by its own reads (one
# rate-limit reset wait at most, held by the job timeout). The 15 s
# margin is enough for any read time: a poll whose check falls
# short of the 60 s ended before FIRST_SEEN + 60 <= DEADLINE_NOW +
# 59, so the next poll starts 15 s later, before the ceiling.
# A sighting counts as "before the deadline" by the start time of
# the poll that made it (CLARIFY_NEG_*_SEEN_AT), because its reads
# can end past the deadline; the ceiling then stretches to
# FIRST_SEEN + the confirmation + 16 s (1 s over the sleep, for
# whole-second rounding), so it is extended by that one poll's
# read time at most. The stretch is capped at
# CLARIFY_NEG_STRETCH_MAX (hard deadline + CLARIFY_NEG_SLOW_POLL_SECS),
# so a label first seen at about CLARIFY_NEG_HARD_DEADLINE or later
# cannot be confirmed and the step fails. That covers a sighting
# read that sat in an uncredited 600 s rate-limit reset wait (credit
# used up); a shorter uncredited sighting read (up to about 75 s
# past the fully credited deadline) can still be confirmed.
CLARIFY_NEG_CREDIT_SECS=0
CLARIFY_NEG_CLARIFY_SEEN_AT=0
CLARIFY_NEG_PLANNING_SEEN_AT=0
CLARIFY_NEG_CREDIT_MAX_SECS=600
CLARIFY_NEG_SLOW_POLL_SECS=60
CLARIFY_NEG_CAPPED_QUEUED_SECS=""
while :; do
  CLARIFY_NEG_HARD_DEADLINE=$(( DEADLINE + CLARIFY_NEG_CREDIT_MAX_SECS + CLARIFY_PERSIST_REQUIRED_SECS + 15 ))
  CLARIFY_NEG_STRETCH_MAX=$(( CLARIFY_NEG_HARD_DEADLINE + CLARIFY_NEG_SLOW_POLL_SECS ))
  CLARIFY_NEG_NOW=$(date +%s)
  CLARIFY_NEG_CEILING_NOW=${CLARIFY_NEG_HARD_DEADLINE}
  [ "${CLARIFY_FIRST_SEEN}" = "0" ] || [ $(( CLARIFY_FIRST_SEEN + CLARIFY_PERSIST_REQUIRED_SECS + 16 )) -le "${CLARIFY_NEG_CEILING_NOW}" ] || CLARIFY_NEG_CEILING_NOW=$(( CLARIFY_FIRST_SEEN + CLARIFY_PERSIST_REQUIRED_SECS + 16 ))
  [ "${PLANNING_FIRST_SEEN}" = "0" ] || [ $(( PLANNING_FIRST_SEEN + PLANNING_PERSIST_REQUIRED_SECS + 16 )) -le "${CLARIFY_NEG_CEILING_NOW}" ] || CLARIFY_NEG_CEILING_NOW=$(( PLANNING_FIRST_SEEN + PLANNING_PERSIST_REQUIRED_SECS + 16 ))
  [ "${CLARIFY_NEG_CEILING_NOW}" -le "${CLARIFY_NEG_STRETCH_MAX}" ] || CLARIFY_NEG_CEILING_NOW=${CLARIFY_NEG_STRETCH_MAX}
  if [ "${CLARIFY_NEG_NOW}" -ge "${CLARIFY_NEG_CEILING_NOW}" ]; then
    # #10910: a slow poll can jump past the ceiling without ever
    # reaching the deadline check below. With no confirmation
    # pending, fall through so clarify_negative_wait_extend still
    # decides (runner wait, started budget) before the step gives up.
    [ "${CNW_HELPER}" = "1" ] && [ "${CLARIFY_FIRST_SEEN}" = "0" ] && [ "${PLANNING_FIRST_SEEN}" = "0" ] || break
  fi
  CLARIFY_NEG_DEADLINE_NOW=$(( DEADLINE + CLARIFY_NEG_CREDIT_SECS ))
  if [ "${CLARIFY_NEG_NOW}" -ge "${CLARIFY_NEG_DEADLINE_NOW}" ]; then
    if { [ "${CLARIFY_FIRST_SEEN}" != "0" ] && [ "${CLARIFY_NEG_CLARIFY_SEEN_AT}" -lt "${CLARIFY_NEG_DEADLINE_NOW}" ]; } \
      || { [ "${PLANNING_FIRST_SEEN}" != "0" ] && [ "${CLARIFY_NEG_PLANNING_SEEN_AT}" -lt "${CLARIFY_NEG_DEADLINE_NOW}" ]; }; then
      :
    else
      [ "${CNW_HELPER}" = "1" ] || break
      CNW_RC=0
      clarify_negative_wait_extend || CNW_RC=$?
      if [ "${CNW_RC}" = "3" ]; then
        # Runner wait, not a clarify failure: the marked step below
        # fails the job so the gate's runner-wait stop can tell.
        echo "CLARIFY_NEGATIVE_WAIT outcome=runner_wait_cap queued_secs=${CNW_QUEUED_SECS} cap_secs=${CNW_MAX_RUNNER_WAIT}"
        echo "runner_wait=true" >> "$GITHUB_OUTPUT"
        echo "runner_wait_secs=${CNW_QUEUED_SECS}" >> "$GITHUB_OUTPUT"
        exit 0
      fi
      [ "${CNW_RC}" = "0" ] || break
      # The helper's own reads can wait out a rate-limit reset: take a
      # fresh clock reading so the cap check below and this poll's
      # credit are measured from after them.
      CLARIFY_NEG_NOW=$(date +%s)
      # A slow read that spans the runner-wait cap can return after the
      # job started late; keep the started budget inside the window
      # timeout-minutes holds (issue time + cap + 60 s + 1,500 s). A
      # cut means the job queued past the cap, so a wait that then ends
      # without a verdict is reported as a runner wait (see below).
      if [[ "${CREATED_AFTER_EPOCH:-}" =~ ^[0-9]+$ ]]; then
        CLARIFY_NEG_DEADLINE_CAP=$(( CREATED_AFTER_EPOCH + CNW_MAX_RUNNER_WAIT + 60 + CNW_BUDGET_SECS ))
        if [ "${DEADLINE}" -gt "${CLARIFY_NEG_DEADLINE_CAP}" ]; then
          CLARIFY_NEG_CAPPED_QUEUED_SECS=$(( DEADLINE - CNW_BUDGET_SECS - CREATED_AFTER_EPOCH ))
          DEADLINE=${CLARIFY_NEG_DEADLINE_CAP}
          echo "CLARIFY_NEGATIVE_WAIT outcome=started_budget_capped queued_secs=${CLARIFY_NEG_CAPPED_QUEUED_SECS} remaining_secs=$(( DEADLINE > CLARIFY_NEG_NOW ? DEADLINE - CLARIFY_NEG_NOW : 0 ))"
        fi
        [ "${CLARIFY_NEG_NOW}" -lt "${DEADLINE}" ] || break
      fi
      # The helper set a new DEADLINE (runner-wait step or
      # started_at + 1500): credit earned against the old one must
      # not extend it again (only later slow polls earn credit).
      CLARIFY_NEG_CREDIT_SECS=0
    fi
  fi
  # A failed label read (retries exhausted) leaves the confirmation
  # timers as they are instead of treating the labels as gone.
  CLARIFY_NEG_LABELS_OK=1
  LABELS=$(gh_api_retry "repos/${TEST_REPO}/issues/${ISSUE_NUMBER}" \
    --jq '[.labels[].name] | join(",")' 2>/dev/null) || { LABELS=""; CLARIFY_NEG_LABELS_OK=0; }
  if [ "${CLARIFY_NEG_LABELS_OK}" = "1" ]; then
    echo "  labels: ${LABELS:-none}"
  else
    echo "  label read failed; keeping the confirmation timers as they are"
  fi
  # Definitively-terminal rejection labels — single observation
  # suffices. Anchored against the comma-separated label list
  # so they don't accidentally substring-match `ai:clarification`.
  if echo ",${LABELS}," | grep -qE ',(ai:awaiting-clarification|ai:clarify-failed|ai:rejected|ai:clarification-needed),'; then
    OUTCOME="rejected"
    break
  fi
  # Bot comment-based rejection signal: clarify posts a comment
  # when it asks for clarification; look for the canonical
  # marker so we still pass even if labels were never applied.
  BODY=$(gh_api_retry "repos/${TEST_REPO}/issues/${ISSUE_NUMBER}/comments?per_page=20" \
    --jq '[.[] | select(.user.type == "Bot" or (.user.login | endswith("[bot]"))) | .body] | join("\n")' 2>/dev/null) || BODY=""
  if echo "${BODY}" | grep -qiE 'NEEDS_CLARIFICATION|clarification.*(needed|required)|cannot proceed without'; then
    OUTCOME="rejected"
    break
  fi
  # #11059: a poll whose reads took >= CLARIFY_NEG_SLOW_POLL_SECS
  # (measured from CLARIFY_NEG_NOW, so after any helper reads) sat
  # in a rate-limit reset wait; credit that time to the deadline,
  # up to CLARIFY_NEG_CREDIT_MAX_SECS in total.
  CLARIFY_NEG_ELAPSED=$(( $(date +%s) - CLARIFY_NEG_NOW ))
  if [ "${CLARIFY_NEG_ELAPSED}" -ge "${CLARIFY_NEG_SLOW_POLL_SECS}" ] && [ "${CLARIFY_NEG_CREDIT_SECS}" -lt "${CLARIFY_NEG_CREDIT_MAX_SECS}" ]; then
    CLARIFY_NEG_CREDIT_ADD=$(( CLARIFY_NEG_CREDIT_MAX_SECS - CLARIFY_NEG_CREDIT_SECS ))
    [ "${CLARIFY_NEG_ELAPSED}" -ge "${CLARIFY_NEG_CREDIT_ADD}" ] || CLARIFY_NEG_CREDIT_ADD=${CLARIFY_NEG_ELAPSED}
    CLARIFY_NEG_CREDIT_SECS=$(( CLARIFY_NEG_CREDIT_SECS + CLARIFY_NEG_CREDIT_ADD ))
    echo "  poll reads took ${CLARIFY_NEG_ELAPSED}s: deadline extended by ${CLARIFY_NEG_CREDIT_ADD}s (credit ${CLARIFY_NEG_CREDIT_SECS}/${CLARIFY_NEG_CREDIT_MAX_SECS}s)"
  fi
  HAS_CLARIFICATION=0
  HAS_PLANNING=0
  echo ",${LABELS}," | grep -qE ',ai:clarification,' && HAS_CLARIFICATION=1
  echo ",${LABELS}," | grep -qE ',(ai:planning|ai:awaiting-approval),' && HAS_PLANNING=1
  # `ai:clarification` only counts as rejection if it persists
  # ≥CLARIFY_PERSIST_REQUIRED_SECS without a planning/approval
  # label appearing. If planning ever shows up the timer is
  # reset and the planning-persistence check below takes over.
  if [ "${HAS_CLARIFICATION}" = "1" ] && [ "${HAS_PLANNING}" = "0" ]; then
    if [ "${CLARIFY_FIRST_SEEN}" = "0" ]; then
      CLARIFY_FIRST_SEEN=$(date +%s)
      CLARIFY_NEG_CLARIFY_SEEN_AT=${CLARIFY_NEG_NOW}
      echo "  ⏳ saw ai:clarification — waiting ${CLARIFY_PERSIST_REQUIRED_SECS}s to confirm it persists without ai:planning"
    elif [ $(( $(date +%s) - CLARIFY_FIRST_SEEN )) -ge "${CLARIFY_PERSIST_REQUIRED_SECS}" ]; then
      OUTCOME="rejected"
      break
    fi
  else
    if [ "${CLARIFY_FIRST_SEEN}" != "0" ] && [ "${CLARIFY_NEG_LABELS_OK}" = "1" ]; then
      echo "  ↻ ai:clarification cleared (or planning appeared) — resetting clarification timer"
      CLARIFY_FIRST_SEEN=0
    fi
  fi
  # Tentative false-positive: only commit to this verdict if
  # the planning label persists across ≥45s of polling.
  if [ "${HAS_PLANNING}" = "1" ]; then
    if [ "${PLANNING_FIRST_SEEN}" = "0" ]; then
      PLANNING_FIRST_SEEN=$(date +%s)
      CLARIFY_NEG_PLANNING_SEEN_AT=${CLARIFY_NEG_NOW}
      echo "  ⚠ saw planning/approval label — waiting ${PLANNING_PERSIST_REQUIRED_SECS}s to confirm it persists"
    elif [ $(( $(date +%s) - PLANNING_FIRST_SEEN )) -ge "${PLANNING_PERSIST_REQUIRED_SECS}" ]; then
      OUTCOME="false_positive"
      break
    fi
  else
    # Label dropped — reset persistence timer.
    if [ "${PLANNING_FIRST_SEEN}" != "0" ] && [ "${CLARIFY_NEG_LABELS_OK}" = "1" ]; then
      echo "  ↻ planning/approval label cleared — resetting persistence timer"
      PLANNING_FIRST_SEEN=0
    fi
  fi
  sleep 15
done
if [ "${OUTCOME}" = "rejected" ]; then
  echo "✓ Clarify correctly rejected the under-specified task"
  exit 0
fi
if [ "${OUTCOME}" = "false_positive" ]; then
  echo "::error::Clarify advanced an under-specified issue to planning — rejection path is broken"
  exit 1
fi
if [ "${CLARIFY_FIRST_SEEN}" != "0" ]; then
  echo "  ai:clarification was still awaiting its ${CLARIFY_PERSIST_REQUIRED_SECS}s confirmation when the wait ended"
fi
if [ "${PLANNING_FIRST_SEEN}" != "0" ]; then
  echo "  a planning/approval label was still awaiting its ${PLANNING_PERSIST_REQUIRED_SECS}s confirmation when the wait ended"
fi
# #11059: "did not act" only when no candidate label was pending; a
# pending confirmation cut off by the hard ceiling still fails.
if [ "${CLARIFY_FIRST_SEEN}" != "0" ] || [ "${PLANNING_FIRST_SEEN}" != "0" ]; then
  echo "::error::Clarify applied a label but its confirmation could not finish before the hard ceiling"
  exit 1
fi
# The started budget was cut because the clarify job got its runner
# past the cap: report the runner wait like the rc=3 branch does, so
# the gate's runner-wait stop classifies it the same way.
if [[ "${CLARIFY_NEG_CAPPED_QUEUED_SECS}" =~ ^[0-9]+$ ]]; then
  echo "CLARIFY_NEGATIVE_WAIT outcome=runner_wait_cap queued_secs=${CLARIFY_NEG_CAPPED_QUEUED_SECS} cap_secs=${CNW_MAX_RUNNER_WAIT}"
  echo "runner_wait=true" >> "$GITHUB_OUTPUT"
  echo "runner_wait_secs=${CLARIFY_NEG_CAPPED_QUEUED_SECS}" >> "$GITHUB_OUTPUT"
  exit 0
fi
echo "::error::Clarify did not act on the under-specified issue within timeout"
exit 1
