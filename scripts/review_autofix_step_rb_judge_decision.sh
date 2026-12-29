#!/usr/bin/env bash
# Body of the "Review-blocked judge decision" step in
# .github/workflows/review_autofix.yml, moved out of the workflow to keep it
# at or under 380,000 bytes, well under the 430,000-byte contract-test
# ceiling and GitHub's 512,000-byte workflow file limit (#12447). The step
# sources this file in its own shell, so the step's id:, if: and env: stay in
# the workflow; edit those there.
set -euo pipefail
# Graceful-degradation wrapper.  The judge has two recognised
# failure modes:
#   exit 2 — transient bash syntax error from runner FS races;
#            retry once after a short pause.
#   exit !=0,!=2 — anything else (timeout, OpenRouter 5xx,
#            JSON schema reject).  Previously this propagated
#            and failed the whole job, leaving the linked
#            issue stranded with no terminal label.  Instead,
#            emit rb_judge_status=failed so the next step can
#            still apply ai:review-blocked (which the stall
#            poller's dispatch_rb_judge rung can recover from
#            on a later cycle).
_judge_exit=0
# Judge output is also kept so a failure is named an outage only
# on provider-error evidence plus a failing probe (issue #6633).
rb_judge_log="${RUNTIME_DIR:-/tmp}/rb_judge_output.log"
{ bash "${SUPPORT_SCRIPTS_DIR}/review_rb_judge.sh" 2>&1 | { tee -a "${rb_judge_log}" || true; }; } || _judge_exit=$?
if [ "${_judge_exit}" -eq 2 ]; then
  echo "::warning::review_rb_judge.sh exited 2 (syntax error) — retrying once after 5 s"
  sleep 5
  _judge_exit=0
  { bash "${SUPPORT_SCRIPTS_DIR}/review_rb_judge.sh" 2>&1 | { tee -a "${rb_judge_log}" || true; }; } || _judge_exit=$?
fi
if [ "${_judge_exit}" -eq 42 ]; then
  echo "::error::Security-pass extension marker was not published; refusing the deferred push of the judge fix."
  exit 1
fi
# The judge also reports a failed model call as exit 0 with
# judge_skip_reason=llm_failed / json_parse_failed (issue #6633).
rb_judge_skip_reason=""
if [ "${_judge_exit}" -eq 0 ] && [ -f "${GITHUB_OUTPUT:-}" ]; then
  rb_judge_skip_reason="$(grep -E '^judge_skip_reason=' "${GITHUB_OUTPUT}" | tail -n 1 | cut -d= -f2- || true)"
fi
if [ "${_judge_exit}" -ne 0 ]; then
  echo "::warning::review_rb_judge.sh exited ${_judge_exit} — degrading to ai:review-blocked recovery path"
  echo "rb_judge_status=failed" >> "$GITHUB_OUTPUT"
  echo "rb_judge_exit_code=${_judge_exit}" >> "$GITHUB_OUTPUT"
else
  echo "rb_judge_status=ok" >> "$GITHUB_OUTPUT"
fi
# Issue #6633: a failed judge during a provider outage still gets
# the label below, marked so the outage resume can remove it.
if { [ "${_judge_exit}" -ne 0 ] || [ "${rb_judge_skip_reason}" = "llm_failed" ] || [ "${rb_judge_skip_reason}" = "json_parse_failed" ]; } \
  && [ -f "${SUPPORT_SCRIPTS_DIR}/provider_outage.py" ] && [ -f "${rb_judge_log}" ]; then
  # Issue #12038: the pool step's reason file lets a Claude key
  # broker outage (broker_unavailable_000/429/5xx) classify too.
  rb_judge_outage_class="$(PYTHONDONTWRITEBYTECODE=1 python3 "${SUPPORT_SCRIPTS_DIR}/provider_outage.py" classify --probe-cache "${RUNTIME_DIR:-/tmp}/provider_outage_probe.json" --pool-reason-file "${CLAUDE_POOL_REASON_FILE:-${RUNNER_TEMP:-/tmp}/claude-pool-reason}" --log-file "${rb_judge_log}" 2>/dev/null | head -n 1 || true)"
  if [[ "${rb_judge_outage_class}" == reason=provider_unavailable* ]]; then
    # The status reaches the tracker alert (issue #6633).
    rb_judge_outage_status="$(printf '%s\n' "${rb_judge_outage_class}" | sed -n 's/.* status=\([a-z0-9_]*\).*/\1/p' | head -n 1)"
    rb_judge_outage_provider="$(printf '%s\n' "${rb_judge_outage_class}" | sed -n 's/.* provider=\([a-z0-9_-]*\).*/\1/p' | head -n 1)"
    [[ "${rb_judge_outage_provider}" =~ ^[a-z0-9_-]{1,40}$ ]] || rb_judge_outage_provider="openrouter"
    { echo "rb_judge_provider_unavailable=true"; echo "rb_judge_provider_status=${rb_judge_outage_status:-unknown}"; echo "rb_judge_provider=${rb_judge_outage_provider}"; } >> "$GITHUB_OUTPUT"
  fi
fi
