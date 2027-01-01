#!/usr/bin/env bash
#
# workflow_failure_heal_intake.sh
#
# Driven by the Workflow Failure Heal Intake workflow
# (.github/workflows/workflow-failure-heal-intake.yml) in coding-workflows.
# Invoked once per report: a `repository_dispatch` (event `workflow-failure-heal`)
# sent by scripts/workflow_failure_heal_report.sh from a consumer (or from this
# repo's own internal wrapper), by workflow_failure_heal_autofix_report.sh from a
# failed review/autofix run, or by workflow_failure_heal_phase_report.sh from a
# failed clarify / plan / implement run (`phase_failure`), a failed release /
# promotion `workflow_run`, or a manual `workflow_dispatch` re-run. It:
#
#   1. Validates the payload and verifies phase, autofix and release run
#      provenance before reading their logs (label escalations are excluded)
#      (the body, comments, and logs stay untrusted data for the model; an
#      `autofix_failure` report carries its own evidence text), then applies the skip gates:
#      kill switch, unregistered source repo, smoke-test fixture, self run,
#      downstream release-gate failure already reported by the gate itself.
#      A verified autofix_failure with a non-retryable reason
#      (NON_RETRYABLE_FAILURE_REASONS) stops here: one diagnosis comment on the
#      PR, ai:needs-human, a WARNING, `skip reason=non_retryable_<suffix>`.
#   2. Fetches the failed jobs + a filtered tail of their logs for the linked
#      runs (bounded: WORKFLOW_HEAL_MAX_RUNS runs, WORKFLOW_HEAL_MAX_FAILED_JOBS
#      jobs per run, WORKFLOW_HEAL_MAX_RUN_LOG_BYTES per job).
#      Runs those logs link to (same repository only, #8248) are read before
#      the heal-scope freeze (the run and its jobs) and rendered after it as
#      diagnosis evidence: WORKFLOW_HEAL_MAX_LINKED_RUNS runs (default 4, 0
#      turns it off), each with a step timeline and the log of its longest
#      step (WORKFLOW_HEAL_LINKED_RUN_LOG_BYTES, default 30000). For a release
#      or promotion workflow_run report of this repository they also feed the
#      frozen scope (#8360): each linked run's workflow file, the reusable
#      workflows it calls (one hop) and the scripts its failed or longest step
#      runs, read from the scope-commit tree, never from the diagnosis.
#      WORKFLOW_HEAL_SCOPE_LINKED_WORKFLOWS_ENABLED=false (default true)
#      turns that scope part off and leaves the frozen inputs as before.
#      Linked-run scope (P1, Refs #12667): for any report of this repository,
#      a linked run whose id a failed job's own log names, that is this
#      repository's, ended failure / cancelled / timed_out, was created inside
#      that job's [started_at, completed_at] window and has the parent run's
#      triggering actor also adds its workflow files, its `runs=` ref (3 refs
#      at most, parent runs first) and, through the script closure, the
#      scripts of its failing step. `heal-scope linked-scope` decides from the
#      cached run and jobs JSON only (no API call) and writes
#      ${RUNTIME_DIR}/linked_scope.json (0444) before the freeze, with one
#      `WORKFLOW_HEAL linked_run_scope run=<id> outcome=added|rejected
#      reason=<token> paths=<n>` line per linked run.
#      WORKFLOW_HEAL_LINKED_RUN_SCOPE_ENABLED: unset, empty or "true" is on;
#      "false" is off; any other value is off with one ::warning::.
#      After the scope freeze, WORKFLOW_HEAL_EVIDENCE_PACK_ENABLED=true
#      (default false) renders an `## Evidence pack` for the issue body: the
#      failed runs' step timelines and the linked runs' timelines with their
#      head refs, from JSON already saved (no API call), capped at
#      WORKFLOW_HEAL_EVIDENCE_PACK_MAX_BYTES (default 12000). For a
#      workflow_run report the same switch adds the runs started for up to 2
#      issues the failed jobs' logs name, and (self repo only) the commits on
#      the default branch that are not on the heal issue's target branch (the
#      failed run's branch), at most 5 extra GitHub GETs (#8475).
#      WORKFLOW_HEAL_CODE_REF_ROUTING_ENABLED=true (default false, P6 step 1,
#      Refs #8434) routes a workflow-defect / inconclusive heal of this
#      repository's workflow_run report to the branch the failing child run's
#      code came from (a linked or issue-linked run on another branch whose
#      workflow is in the frozen scope), writes `- **Code ran from:**
#      <branch>@<sha>` in the body, and logs `code_ref outcome=... reason=...`;
#      0 extra GETs with evidence-pack data, otherwise at most 3.
#   3. Fingerprints the failure (workflow + failing step + normalised error
#      signature) and applies the dedup / lineage / budget decision against the
#      open + closed `ai:workflow-heal` issues (see workflow_failure_heal.py):
#      duplicate -> occurrence comment (an `autofix_failure` report also
#      matches an open heal issue filed from the same pull request, a
#      `phase_failure` report one filed from the same issue, and
#      continues the lineage of a closed one or of the heal issue its
#      `ai/issue-<N>` head branch fixes); lineage cap -> escalate;
#      budget cap -> alert; otherwise continue.
#   4. Checks out the coding-workflows source at the release SHA the failing run
#      used, fetches the branch progress since that SHA (one compare call) and
#      the earlier heal issues of the same fingerprint / lineage (from the list
#      already fetched in step 3), runs the diagnosis model (codex /
#      MODEL_EDITOR) with prompts/mode-workflow-failure-heal.txt, and reads its
#      classification. An `already-fixed` answer must cite a commit that landed
#      after the failing SHA, or it is downgraded to `inconclusive`.
#   5. Routes the outcome:
#        workflow-defect, inconclusive -> issue in coding-workflows
#          (label ai:workflow-heal, `Target branch: stable` so the fix is a
#          hotfix on the stable line; a failed release run targets the branch it
#          failed on, except the pipeline-only promote-candidate mirror, which
#          routes to the default branch it follows; a failed review/autofix run on a pull request in this
#          repo targets that pull request's head branch only when the run
#          staged the PR's own scripts (script_ref == head SHA), falling back
#          to stable when the branch no longer exists; otherwise the run hit
#          the shared workflow support and the issue carries no Target
#          branch, so the fix ships on the default branch)
#        consumer-app-defect           -> issue in the source repository
#        consumer-config               -> Telegram ERROR + comment, no issue
#        transient                     -> Telegram DEBUG + comment, no issue
#        already-fixed (verified)      -> Telegram DEBUG + comment, no issue
#        pr-self-inflicted             -> diagnosis comment on the pull request,
#          no issue (the crash is in a file the PR itself changed)
#        base-self-inflicted           -> issue in coding-workflows targeting the
#          PR's base branch, with orchestrator lineage lines when that base is
#          orchestrator/project-<N> (the crash is in a file the base branch
#          changed relative to main and the PR did not)
#      The two self-inflicted tokens apply only to review/autofix reports from
#      this repository with a crash file; the intake computes the ownership
#      (PR diff from the report, base diff from its own `git diff`) before the
#      model runs and routes a token the ownership does not back, or any token
#      while WORKFLOW_HEAL_SELF_INFLICTED_ROUTING_ENABLED=false, as
#      workflow-defect.
#      A `validation_failure` report (a consumer's runtime validation failed
#      in the harness this repository ships; plan
#      docs/plans/validation-failure-harness-routing-plan.md, Phase 1) never
#      opens an issue in the source repository:
#        workflow-defect, inconclusive -> issue here (`opened`)
#        open heal issue with the same fingerprint -> occurrence (`duplicate`)
#        already-fixed (verified)      -> no issue (`already-fixed`)
#        consumer-app-defect, consumer-config, transient, pr-self-inflicted,
#        base-self-inflicted           -> no issue in either repo (`bounced`)
#        budget, lineage cap, switch or scope-guard stop -> `skipped`
#      Once its provenance is verified, every outcome ends in exactly one
#      comment on the consumer tracking issue whose last line is
#      `<!-- workflow-failure-heal:validation-route:v1 fp= outcome= issue= classification= run= -->`.
#      §15 API audit for this kind: one run GET and one jobs GET (provenance,
#      reused by the log collection), the job log reads, the self-repo heal
#      issue list only (dedup is per fingerprint across consumers, so the
#      source repository's list is not read), one comment POST on the
#      tracking issue, and on a duplicate one occurrence POST.
#      Duplicate-issue gate (docs/plans/issue-dedup-gate-plan.md, Phase 2,
#      Refs #10644): after the scope guard permits creation and before the
#      create, scripts/issue_dedup_gate.py `check --creator heal_intake` is
#      asked whether the failure already has an open issue or PR, or a merged
#      fix (ISSUE_DEDUP_GATE_ENABLED / ISSUE_DEDUP_GATE_HEAL_INTAKE_ENABLED,
#      default on; off runs nothing and the create is unchanged):
#        create                        -> issue as above
#        duplicate (gate)              -> occurrence comment on the target
#          (`issue-dedup-gate:occurrence:v1` marker, once per key + run) and
#          the source / routing comment (`duplicate`), no issue
#        already-fixed (gate)          -> source / routing comment
#          (`already-fixed`) + Telegram DEBUG, no issue
#        previous fix did not hold / hold expired -> issue with a note line
#        held                          -> signed held:v1 comment on the heal
#          queue issue (scripts/workflow_failure_heal_queue.sh held-upsert),
#          source comment `held`, no issue; the hourly recovery-scan job
#          replays it (held-replay) until a final decision. validation_failure
#          and identity-bound kinds are never held: they are opened unchecked.
#      A missing gate script, a failed run or unusable output means create.
#      Every gate path logs one `dedup_gate creator=heal_intake` line.
#
# The opened issue is a normal issue, so the existing clarify -> plan ->
# implement -> review pipeline picks it up. This script never pushes code.
# All stable log lines are prefixed WORKFLOW_HEAL.
#
# Required env (set by the workflow):
#   GITHUB_REPOSITORY            owner/repo of coding-workflows (the intake repo)
#   GH_TOKEN                     GitHub token (GH_PAT) with repo scope on this
#                                repo and every registered consumer
#   WORKFLOW_HEAL_PAYLOAD_FILE   raw payload JSON file
#   RUNTIME_DIR                  scratch dir for intermediate files
#
# Optional env (have defaults):
#   WORKFLOW_HEAL_ENABLED                 "false" to disable; default on
#   WORKFLOW_HEAL_MAX_LINEAGE_DEPTH       max heal generations per fingerprint (default 3)
#   WORKFLOW_HEAL_MAX_OPEN_ISSUES         max open ai:workflow-heal issues (default 10)
#   WORKFLOW_HEAL_MAX_ISSUES_PER_DAY      max ai:workflow-heal issues opened per UTC day (default 20)
#   WORKFLOW_HEAL_STALE_HOLD_HOURS        default 24 (#11463): an open heal issue still in ai:awaiting-approval
#                                         whose plan approval has been held (WIP-cap or counterfactual hold
#                                         marker) for this many hours leaves the max-open count; `0` or a
#                                         non-numeric value uses the default
#   WORKFLOW_HEAL_MAX_OPEN_ISSUES_HARD    hard cap on every open heal issue, held or not (#11463); default
#                                         2 x WORKFLOW_HEAL_MAX_OPEN_ISSUES, raised to it when lower
#   WORKFLOW_HEAL_TARGET_BRANCH           branch heal fixes target (default stable)
#   WORKFLOW_HEAL_RELEASE_BLOCKER_DEFAULT_BRANCH_REASONS  default stable_release_stale (#11984):
#                                         release-blocker reasons whose reporter runs only on the
#                                         default branch; their heal is diagnosed against and filed for
#                                         the default branch. 'none' or empty keeps every reason on the
#                                         blocked branch (the workflow turns an empty repository variable
#                                         into the default, so there only 'none' turns it off)
#   HEAL_STALE_TARGET_QUIET_HOURS         default 72: before the budget check, an open pipeline-authored
#                                         heal issue scoped to one issue / PR (`source=<repo>#<N>`) whose
#                                         target is closed or merged and whose newest occurrence is older
#                                         than this many hours is closed as not_planned (#11369); `0` turns
#                                         it off; a non-numeric value uses the default
#   WORKFLOW_HEAL_MAX_RUNS                failed runs inspected per report (default 3)
#   WORKFLOW_HEAL_MAX_FAILED_JOBS         failed jobs inspected per run (default 3)
#   WORKFLOW_HEAL_MAX_RUN_LOG_BYTES       filtered log bytes kept per job (default 60000)
#   WORKFLOW_HEAL_LOG_TAIL_LINES          log tail lines kept per job (default 400)
#   WORKFLOW_HEAL_SCOPE_LINKED_WORKFLOWS_ENABLED  default "true": a release or promotion
#                                         workflow_run report's linked runs add their workflow,
#                                         called workflows and step scripts to the frozen scope
#                                         (#8360); "false" (any case) turns that off
#   HEAL_SCOPE_STEP_SCRIPTS_ENABLED       default "true": a report of this repository adds the
#                                         scripts/<name>.(sh|py) and prompts/<name>.txt files its
#                                         verified run's failed (else longest) step names to the
#                                         frozen self-repo scope, at most 4 (AUD-003); "false"
#                                         (any case) turns that off
#   HEAL_SCOPE_STEP_HELPERS_ENABLED       default "true": a consumer report whose failed step
#                                         runs this repository's reusable workflow adds that
#                                         step's scripts and the helpers they name (one hop,
#                                         log-named helpers first) to the same 4 step-script
#                                         slots (AUD-001, #12103); "false" (any case) turns that off
#   HEAL_SCOPE_HARNESS_TEMPLATES_ENABLED  default "true": a diagnosis_harness validation_failure
#                                         report's harness family joins the frozen scope inputs,
#                                         and the renderer lists that family's templates plus
#                                         workflow-templates/validation-harness/_shared/ as exact
#                                         paths within the 20-path cap, behind the subject reserve (issue #12802);
#                                         "false" (any case) turns that off
#   WORKFLOW_HEAL_OCCURRENCE_THROTTLE_SECS  default 86400: a release_blocker report that
#                                         duplicates an open heal issue posts no occurrence
#                                         comment and sends no alert when the pipeline account
#                                         recorded one on that issue within this many seconds
#                                         (other kinds are never throttled); a missing, zero or
#                                         non-numeric value uses the default
#   WORKFLOW_HEAL_EVIDENCE_PACK_ENABLED   default "false": only "true" adds the `## Evidence pack`
#                                         (failed-run and linked-run step timelines) to the issue body
#   WORKFLOW_HEAL_EVIDENCE_PACK_MAX_BYTES evidence pack byte cap (default 12000, clamped 1024-20000)
#   WORKFLOW_HEAL_REPRODUCE_ENABLED       default "false": only "true" re-runs the extracted failing
#                                         tests (scripts/heal_reproduce.sh) at the failing SHA against
#                                         the workflow's last green SHA and adds `## Reproduction`
#   WORKFLOW_HEAL_REPRODUCE_TIMEOUT_MINUTES reproduction wall time (default 10; the intake clamps 1-20)
#   WORKFLOW_HEAL_REPRODUCE_SCRIPT        reproduction helper (default: heal_reproduce.sh next to this script; tests)
#   WORKFLOW_HEAL_TREND_ENABLED           default "false": only "true" adds `## Run-time trend` (per-UTC-day
#                                         n / median / p90 of the last 7 days of successful runs) to
#                                         stall / timeout heal issues
#                                         and `## Suspect commits` (commits since the workflow's last
#                                         green run, their pipeline files, first-slow-day commits)
#   WORKFLOW_HEAL_TREND_REGRESSION_RATIO  latest-day median / earlier median that counts as a
#                                         regression (default 1.5; outside 1.0 < r <= 10 gives 1.5)
#   WORKFLOW_HEAL_SUSPECT_SCOPE_ENABLED   default "false": only "true" adds the files changed since the
#                                         failing workflow's last green run (GitHub compare files[], at
#                                         most 8, pipeline roots only) to the frozen heal scope (P4)
#   WORKFLOW_HEAL_CAUSE_GROUPING_ENABLED  default "false": only "true" adds the `cause=` header line
#                                         (workflow, failing step, error class) to new heal issues and
#                                         records a report with no fingerprint match but a cause match
#                                         on a recent open heal issue as an occurrence there (P5 / D3)
#   WORKFLOW_HEAL_CAUSE_GROUPING_DAYS     cause match window in days (default 3; the helper clamps 1-30)
#   WORKFLOW_HEAL_RED_MAIN_GROUPING_ENABLED default "true": only "false" turns it off. A failed push or
#                                         scheduled CI run on the default branch records on the open heal issue whose
#                                         `red-main-group=` header matches (workflow, failing job, branch)
#                                         before any fingerprint match; new red-main heals carry it (#9823)
#   WORKFLOW_HEAL_RED_MAIN_TEST_GROUPING_ENABLED default "true": only "false" turns it off. With red-main
#                                         grouping on, also keys a red-main run on (smallest failing
#                                         pytest node id, branch) as `red-main-test-group=` (also for the
#                                         scheduled nightly self-test, #12803) and strips a ` (N)` matrix
#                                         suffix from the job key (#11925)
#   WORKFLOW_HEAL_CONSUMER_REGISTRY       consumer registry (default .github/ai/consumer_repos.json)
#   WORKFLOW_HEAL_PY                      path of workflow_failure_heal.py
#   WORKFLOW_HEAL_PROMPT_FILE             diagnosis prompt (default prompts/mode-workflow-failure-heal.txt)
#   WORKFLOW_HEAL_SOURCE_CHECKOUT         "false" to skip the release-SHA worktree (tests)
#   WORKFLOW_HEAL_DEFAULT_BRANCH          default branch a CI `workflow_run` report must
#                                         come from (default: the intake event's
#                                         repository.default_branch; empty rejects CI runs)
#   WORKFLOW_HEAL_SELF_INFLICTED_ROUTING_ENABLED  "false" routes pr-/base-self-inflicted
#                                         as workflow-defect and adds no ownership facts (default true)
#   WORKFLOW_HEAL_SCOPE_MARKER_GUARD_ENABLED  "false" (exact value) files workflow-defect /
#                                         inconclusive / base-self-inflicted / consumer-app-defect
#                                         heal issues even when the
#                                         intake-rendered scope marker is missing or invalid; default
#                                         true refuses to file them (skip reason=scope_marker_unresolved,
#                                         CRITICAL). A report that claimed no run at all (a
#                                         label-only report, or an engine_fallback report whose
#                                         reporter_run is missing or did not verify) can never get a
#                                         scope, so it skips quietly instead
#                                         (skip reason=scope_unavailable_no_runs, exit 0, no alert)
#   WORKFLOW_HEAL_REQUIRE_REPORT_AUTH     "true" skips repository_dispatch reports without an
#                                         OIDC identity; default "false" (transition mode: they
#                                         are accepted after the binding checks). A report that
#                                         carries an identity is always verified (issue #6559).
#   WORKFLOW_HEAL_REPORT_MAX_AGE_SECONDS  max age of the identity's iat (default 3600), plus
#                                         HEAL_INTAKE_QUEUE_WAITED_SECONDS (set by the queue step)
#                                         or, when larger, the time since this run attempt
#                                         started (runner wait included; one run read): for an
#                                         engine_fallback report up front, for an identity only
#                                         after it first failed as identity_stale
#   WORKFLOW_HEAL_REPORT_ORIGIN           repository_dispatch | workflow_run | workflow_dispatch |
#                                         recovery_scan (default GITHUB_EVENT_NAME, else
#                                         repository_dispatch). recovery_scan is set only by
#                                         scripts/workflow_failure_heal_recovery_scan.sh and is
#                                         accepted only on a `schedule` event (#7333)
#   WORKFLOW_HEAL_RECOVERY_SCAN_EXPECTED_FP     recovery_scan only: the markerless heal issue's
#                                         `fp` marker; the recomputed fingerprint must equal it
#                                         (default empty, which rejects a recovery_scan report)
#   WORKFLOW_HEAL_RECOVERY_SCAN_EXPECTED_ISSUE  recovery_scan only: that heal issue's number in
#                                         this repository (default empty, which rejects)
#                                         rescope_scan (P3, Refs #12667) is set only by the same
#                                         scan for a held heal issue whose scope verifies; it is
#                                         accepted only on a `schedule` event, for a workflow_run
#                                         report, with HEAL_SCOPE_RECOVERY_ENABLED and
#                                         HEAL_SCOPE_RESCOPE_ENABLED on, and reuses the two
#                                         EXPECTED_* values above (else reason=rescope_scan_invalid)
#   HEAL_SCOPE_RESCOPE_ENABLED            default on (P3). Unset, empty or "true" (any letter
#                                         case) accepts rescope_scan; "false" rejects it, and
#                                         any other value also rejects it with a warning
#   HEAL_RESCOPE_PRIORITY_PATHS_FILE      rescope_scan only (default empty, which rejects): a
#                                         regular, non-symlink file of at most 64 KiB holding a
#                                         JSON array of 1-50 strings, the held plan's denied
#                                         paths; they go first in the re-rendered scope, which
#                                         keeps only paths its own derivation produced
#   WORKFLOW_HEAL_REPORT_IDENTITY_FILE    0600 file holding the report's OIDC token
#                                         (default ${RUNTIME_DIR}/report_identity.jwt)
#   WORKFLOW_HEAL_REPORT_IDENTITY_STATE   present | absent | malformed (default absent),
#                                         set by the workflow's materialize step
#   ISSUE_DEDUP_GATE_SCRIPT               duplicate-issue gate CLI (default
#                                         scripts/issue_dedup_gate.py; a test hook)
#   ISSUE_DEDUP_GATE_HELD_KEY, ISSUE_DEDUP_GATE_HELD_FIRST_AT
#                                         set only by the queue script's held-replay
#                                         from a verified held marker (default empty)
#   WORKFLOW_HEAL_OIDC_JWKS_FILE          test hook: read the JWKS from this file instead of
#                                         fetching it (default empty)
#   HEAL_INTAKE_SCOPE_GUARD_ENABLED       default "true": issue creation is enabled, and then
#                                         only after the composed body's
#                                         ai:workflow-heal-scope:v1 marker verifies; a missing
#                                         or invalid marker logs ::error:: reason=scope_marker_unverified,
#                                         sends a CRITICAL alert and exits nonzero, except for a
#                                         report that claimed no run (skip
#                                         reason=scope_unavailable_no_runs, exit 0, no alert).
#                                         Unset, empty or "true" (any letter case) is on; any other
#                                         value, such as "false", is off: the intake composes the heal
#                                         issue, logs `skip reason=scope_guard_disabled` and creates
#                                         no issue or outcome comment (SELF_REPO heal labels are
#                                         still ensured). Exception:
#                                         a heal-scope recovery replacement (see
#                                         HEAL_SCOPE_RECOVERY_ENABLED) is still verified and
#                                         created while this gate is off.
#   HEAL_SCOPE_RECOVERY_ENABLED           default on (#7191, #7323). Unset, empty or "true"
#                                         (any letter case) lets a verified-identity report
#                                         replace an open, pipeline-authored heal issue that has
#                                         no scope marker (heal-scope status `missing`) instead
#                                         of recording a duplicate; "false" turns off recovery
#                                         only, and any other value also turns it off with a
#                                         warning. Recovery does not need
#                                         HEAL_INTAKE_SCOPE_GUARD_ENABLED: the replacement is
#                                         created only after its scope marker passes the same
#                                         `heal-scope verify` check. The original gets one
#                                         recovery-marker comment and is closed as "not
#                                         planned"; its body is never copied or edited.
#   MODEL_EDITOR                          diagnosis model (default openai/gpt-6-sol)
#   MODEL_VERBOSITY                       codex verbosity (default low)

set -euo pipefail

log()
{
	echo "WORKFLOW_HEAL $*"
}

# _heal_issue_create_detail <stderr_file> <title> <body_file>: the log fields
# for a failed `gh issue create`, so the reason GitHub gave is visible (run
# 41071146143 logged only issue_create_failed). Prints
# `detail=<last 300 bytes of stderr, one line> title_bytes=<n> body_bytes=<n>`.
# gh_retry writes its own notices first and gh's error last, hence the tail.
# The sizes (bytes, never fewer than characters) show whether a title or body
# could be over GitHub's limits without logging either.
_heal_issue_create_detail()
{
	local err_file="$1" title="$2" body_file="$3" detail="" body_bytes="unknown"
	if [ -s "${err_file}" ]; then
		detail="$(tail -c 300 "${err_file}" | tr -d '\r' | tr '\n\t' '  ' | tr -cd '[:print:]' | sed -E -e 's/::[a-z]+:://g' -e 's/^ +//' -e 's/ +$//' -e 's/ +/ /g')"
	fi
	[ -f "${body_file}" ] && body_bytes="$(wc -c < "${body_file}" 2>/dev/null | tr -d '[:space:]')"
	printf 'detail=%s title_bytes=%s body_bytes=%s' "${detail:-none}" "$(printf '%s' "${title}" | wc -c | tr -d '[:space:]')" "${body_bytes:-unknown}"
}

# --- Helpers (fail open if unavailable) ------------------------------------

source scripts/gh_helpers.sh 2>/dev/null || true
type gh_retry >/dev/null 2>&1 || gh_retry() { "$@"; }
type gh_api_json_to_file >/dev/null 2>&1 || gh_api_json_to_file()
{
	local _gh_api_json_outfile="$1"
	shift
	"$@" > "${_gh_api_json_outfile}"
}
# This job runs in the public coding-workflows repository, but its alerts carry
# consumer data (repository names, issue URLs, diagnosis excerpts). Keep them
# off the public alert inbox branch: Telegram only (scripts/alert_inbox_capture.sh).
export ALERT_INBOX_CAPTURE_OPT_OUT="true"
source scripts/tg_helpers.sh 2>/dev/null || true
type tg_send_msg >/dev/null 2>&1 || tg_send_msg() { :; }
source scripts/label_helpers.sh 2>/dev/null || true
type ensure_label_exists >/dev/null 2>&1 || ensure_label_exists() { :; }

# --- Config ----------------------------------------------------------------

ENABLED="${WORKFLOW_HEAL_ENABLED:-true}"
SELF_REPO="${GITHUB_REPOSITORY:?GITHUB_REPOSITORY is required}"
PAYLOAD_RAW_FILE="${WORKFLOW_HEAL_PAYLOAD_FILE:?WORKFLOW_HEAL_PAYLOAD_FILE is required}"
RUNTIME_DIR="${RUNTIME_DIR:-/tmp/workflow-heal-intake-${GITHUB_RUN_ID:-local}}"
mkdir -p "${RUNTIME_DIR}"
HEAL_PY="${WORKFLOW_HEAL_PY:-scripts/workflow_failure_heal.py}"
PROMPT_FILE_SRC="${WORKFLOW_HEAL_PROMPT_FILE:-prompts/mode-workflow-failure-heal.txt}"
REGISTRY_FILE="${WORKFLOW_HEAL_CONSUMER_REGISTRY:-.github/ai/consumer_repos.json}"
TARGET_BRANCH_DEFAULT="${WORKFLOW_HEAL_TARGET_BRANCH:-stable}"
# The promote-cycle mirror of main (scripts/promote_candidate_follow.sh). Its
# ruleset lets only the pipeline update it, so a PR based on it can never merge
# (PR #8221 for heal issue #8217): a release run that failed on it routes its
# fix to the default branch, which the mirror then follows.
HEAL_PIPELINE_MIRROR_BRANCH="promote-candidate"
SOURCE_CHECKOUT="${WORKFLOW_HEAL_SOURCE_CHECKOUT:-true}"
SELF_INFLICTED_ROUTING_ENABLED="${WORKFLOW_HEAL_SELF_INFLICTED_ROUTING_ENABLED:-true}"
# Only the exact value "false" disables the pre-filing scope-marker check, so
# a typo keeps the guard on (fail closed).
SCOPE_MARKER_GUARD_ENABLED="${WORKFLOW_HEAL_SCOPE_MARKER_GUARD_ENABLED:-true}"
# Heal issue creation gate (#6871): on by default; any value other than unset,
# empty or "true" turns it off. See _heal_intake_scope_guard_permits_create.
SCOPE_GUARD_ENABLED="${HEAL_INTAKE_SCOPE_GUARD_ENABLED:-true}"
# Heal-scope recovery (#7191, #7323): on by default; "false" turns it off and
# any other value also turns it off with a warning (the value is not echoed).
# See _heal_scope_recovery_evaluate.
SCOPE_RECOVERY_SWITCH="${HEAL_SCOPE_RECOVERY_ENABLED-}"
case "${SCOPE_RECOVERY_SWITCH,,}" in
	''|true) SCOPE_RECOVERY_ENABLED="true" ;;
	false) SCOPE_RECOVERY_ENABLED="false" ;;
	*)
		SCOPE_RECOVERY_ENABLED="false"
		echo "::warning::WORKFLOW_HEAL heal_scope_recovery outcome=skip reason=invalid_switch" >&2
		;;
esac
unset SCOPE_RECOVERY_SWITCH
# Heal plan-hold rescope (P3, Refs #12667): on by default; "false" turns it off
# and any other value also turns it off with a warning (the value is not
# echoed). See _heal_scope_rescope_evaluate.
SCOPE_RESCOPE_SWITCH="${HEAL_SCOPE_RESCOPE_ENABLED-}"
case "${SCOPE_RESCOPE_SWITCH,,}" in
	''|true) SCOPE_RESCOPE_ENABLED="true" ;;
	false) SCOPE_RESCOPE_ENABLED="false" ;;
	*)
		SCOPE_RESCOPE_ENABLED="false"
		echo "::warning::WORKFLOW_HEAL heal_rescope outcome=skip reason=invalid_switch" >&2
		;;
esac
unset SCOPE_RESCOPE_SWITCH
# Linked-run scope (P1, Refs #12667): on by default; "false" turns it off and
# any other value also turns it off with a warning (the value is not echoed).
# See _heal_scope_linked_run_scope.
LINKED_RUN_SCOPE_SWITCH="${WORKFLOW_HEAL_LINKED_RUN_SCOPE_ENABLED-}"
case "${LINKED_RUN_SCOPE_SWITCH,,}" in
	''|true) LINKED_RUN_SCOPE_ENABLED="true" ;;
	false) LINKED_RUN_SCOPE_ENABLED="false" ;;
	*)
		LINKED_RUN_SCOPE_ENABLED="false"
		echo "::warning::WORKFLOW_HEAL linked_run_scope outcome=skip reason=invalid_switch" >&2
		;;
esac
unset LINKED_RUN_SCOPE_SWITCH
# Re-issue lineage (Q147): on by default; "false" turns it off and any other
# value also turns it off with a warning. See _heal_reissue_lookup.
REISSUE_DEDUPE_SWITCH="${HEAL_REISSUE_DEDUPE_ENABLED-}"
case "${REISSUE_DEDUPE_SWITCH,,}" in
	''|true) REISSUE_DEDUPE_ENABLED="true" ;;
	false) REISSUE_DEDUPE_ENABLED="false" ;;
	*)
		REISSUE_DEDUPE_ENABLED="false"
		echo "::warning::WORKFLOW_HEAL reissue_lookup outcome=skip reason=invalid_switch" >&2
		;;
esac
unset REISSUE_DEDUPE_SWITCH
# Superseded-by-merged-fix skip (#11559): on by default; "false" turns it off
# and any other value also turns it off with a warning. See
# _heal_superseded_fix_check.
SUPERSEDED_FIX_SKIP_SWITCH="${HEAL_SUPERSEDED_FIX_SKIP_ENABLED-}"
case "${SUPERSEDED_FIX_SKIP_SWITCH,,}" in
	''|true) SUPERSEDED_FIX_SKIP_ENABLED="true" ;;
	false) SUPERSEDED_FIX_SKIP_ENABLED="false" ;;
	*)
		SUPERSEDED_FIX_SKIP_ENABLED="false"
		echo "::warning::WORKFLOW_HEAL superseded_fix outcome=skip reason=invalid_switch" >&2
		;;
esac
unset SUPERSEDED_FIX_SKIP_SWITCH
# Occurrence counter comment: on by default; "false" turns it off (every repeat
# report is its own comment again) and any other value also turns it off with
# a warning. See _heal_record_occurrence.
OCCURRENCE_IN_PLACE_SWITCH="${HEAL_OCCURRENCE_IN_PLACE_ENABLED-}"
case "${OCCURRENCE_IN_PLACE_SWITCH,,}" in
	''|true) OCCURRENCE_IN_PLACE_ENABLED="true" ;;
	false) OCCURRENCE_IN_PLACE_ENABLED="false" ;;
	*)
		OCCURRENCE_IN_PLACE_ENABLED="false"
		echo "::warning::WORKFLOW_HEAL occurrence_update outcome=skip reason=invalid_switch" >&2
		;;
esac
unset OCCURRENCE_IN_PLACE_SWITCH
# Heal-of-heal dedupe: on by default; "false" turns it off (a heal issue's own
# failed phase run continues the lineage as before) and any other value also
# turns it off with a warning. See budget_decision(report_issue=...).
HEAL_SOURCE_DEDUPE_SWITCH="${HEAL_SOURCE_DEDUPE_ENABLED-}"
case "${HEAL_SOURCE_DEDUPE_SWITCH,,}" in
	''|true) HEAL_SOURCE_DEDUPE_ON="true" ;;
	false) HEAL_SOURCE_DEDUPE_ON="false" ;;
	*)
		HEAL_SOURCE_DEDUPE_ON="false"
		echo "::warning::WORKFLOW_HEAL heal_source_dedupe outcome=skip reason=invalid_switch" >&2
		;;
esac
unset HEAL_SOURCE_DEDUPE_SWITCH
HEAL_LABEL="ai:workflow-heal"
ESCALATED_LABEL="ai:workflow-heal-escalated"
# Issue #11428: a heal issue for a failed CI run on the default branch also
# gets ai:priority (exempt from the pipeline WIP cap, #11390). The decision is
# `heal-priority` in workflow_failure_heal.py (_heal_priority_decide below);
# every path that runs before it, or where it fails, sees `none`.
HEAL_PRIORITY_LABEL="ai:priority"
HEAL_PRIORITY="none"
HEAL_PRIORITY_REASON="not_evaluated"
RUN_URL="${GITHUB_SERVER_URL:-https://github.com}/${SELF_REPO}/actions/runs/${GITHUB_RUN_ID:-0}"
export PYTHONDONTWRITEBYTECODE=1

_positive_or_default()
{
	local value="${1:-}" fallback="$2"
	case "${value}" in
		''|*[!0-9]*) printf '%s' "${fallback}" ;;
		*) printf '%s' "${value}" ;;
	esac
}
MAX_DEPTH="$(_positive_or_default "${WORKFLOW_HEAL_MAX_LINEAGE_DEPTH:-}" 3)"
MAX_OPEN="$(_positive_or_default "${WORKFLOW_HEAL_MAX_OPEN_ISSUES:-}" 10)"
MAX_PER_DAY="$(_positive_or_default "${WORKFLOW_HEAL_MAX_ISSUES_PER_DAY:-}" 20)"
# Held heal issues and the hard cap (#11463): see _heal_annotate_budget_holds.
STALE_HOLD_HOURS="$(_positive_or_default "${WORKFLOW_HEAL_STALE_HOLD_HOURS:-}" 24)"
# More than 6 digits means "never stale" (the Python side clamps to 876000 too);
# bash arithmetic on a longer digit string could wrap.
# Leading zeros are stripped first, so `0000024` means 24 and `0000000` the default.
STALE_HOLD_HOURS="${STALE_HOLD_HOURS#"${STALE_HOLD_HOURS%%[!0]*}"}"
[ -n "${STALE_HOLD_HOURS}" ] || STALE_HOLD_HOURS=24
[ "${#STALE_HOLD_HOURS}" -le 6 ] || STALE_HOLD_HOURS=876000
[ "$((10#${STALE_HOLD_HOURS}))" -ge 1 ] 2>/dev/null || STALE_HOLD_HOURS=24
MAX_OPEN_HARD="$(_positive_or_default "${WORKFLOW_HEAL_MAX_OPEN_ISSUES_HARD:-}" "$((10#${MAX_OPEN} * 2))")"
# Same normalisation: an all-zero value is the default, more than 6 digits a large cap (no wrap).
MAX_OPEN_HARD="${MAX_OPEN_HARD#"${MAX_OPEN_HARD%%[!0]*}"}"
[ -n "${MAX_OPEN_HARD}" ] || MAX_OPEN_HARD="$((10#${MAX_OPEN} * 2))"
[ "${#MAX_OPEN_HARD}" -le 6 ] || MAX_OPEN_HARD=999999
[ "$((10#${MAX_OPEN_HARD}))" -ge "$((10#${MAX_OPEN}))" ] 2>/dev/null || MAX_OPEN_HARD="${MAX_OPEN}"
MAX_RUNS="$(_positive_or_default "${WORKFLOW_HEAL_MAX_RUNS:-}" 3)"
MAX_FAILED_JOBS="$(_positive_or_default "${WORKFLOW_HEAL_MAX_FAILED_JOBS:-}" 3)"
# Release-gate runner wait (issue #10037): "<run_id>:<job_id>" of every read
# job whose raw log carries a RELEASE_GATE_RUNNER_WAIT cancel_requested /
# stop_failed line on one of the gate's watch steps.
HEAL_RUNNER_WAIT_MATCHED=""
# Release CI gate superseded (issue #11519): "<run_id>:<job_id>" of every read
# job whose raw log carries a RELEASE_CI_GATE outcome=fail reason=ci_cancelled
# ... superseded=true line on one of the two CI gate steps.
HEAL_CI_SUPERSEDED_MATCHED=""
MAX_LOG_BYTES="$(_positive_or_default "${WORKFLOW_HEAL_MAX_RUN_LOG_BYTES:-}" 60000)"
LOG_TAIL_LINES="$(_positive_or_default "${WORKFLOW_HEAL_LOG_TAIL_LINES:-}" 400)"
# Linked runs (#8248): runs the failed-job logs link to. 0 turns it off.
MAX_LINKED_RUNS="$(_positive_or_default "${WORKFLOW_HEAL_MAX_LINKED_RUNS:-}" 4)"
LINKED_RUN_LOG_BYTES="$(_positive_or_default "${WORKFLOW_HEAL_LINKED_RUN_LOG_BYTES:-}" 30000)"
# Linked-run scope paths (#8360): only the literal 'false' turns them off.
SCOPE_LINKED_WORKFLOWS_ENABLED="${WORKFLOW_HEAL_SCOPE_LINKED_WORKFLOWS_ENABLED:-true}"
# Evidence pack (P1): only the literal 'true' turns it on.
EVIDENCE_PACK_ENABLED="${WORKFLOW_HEAL_EVIDENCE_PACK_ENABLED:-false}"
EVIDENCE_PACK_MAX_BYTES="$(_positive_or_default "${WORKFLOW_HEAL_EVIDENCE_PACK_MAX_BYTES:-}" 12000)"
EVIDENCE_PACK_FILE=""
# Reproduction (P2 step 4): only the literal 'true' turns it on.
REPRODUCE_ENABLED="${WORKFLOW_HEAL_REPRODUCE_ENABLED:-false}"
REPRODUCE_TIMEOUT_MINUTES="$(_positive_or_default "${WORKFLOW_HEAL_REPRODUCE_TIMEOUT_MINUTES:-}" 10)"
REPRODUCTION_FILE=""
REPRO_STATUS=""
# Run-time trend (P3): only the literal 'true' turns it on.
TREND_ENABLED="${WORKFLOW_HEAL_TREND_ENABLED:-false}"
TREND_RATIO="${WORKFLOW_HEAL_TREND_REGRESSION_RATIO:-1.5}"
TREND_FILE=""
# Cause grouping (P5 / D3): only the literal 'true' turns it on.
CAUSE_GROUPING_ENABLED="${WORKFLOW_HEAL_CAUSE_GROUPING_ENABLED:-false}"
CAUSE_GROUPING_DAYS="$(_positive_or_default "${WORKFLOW_HEAL_CAUSE_GROUPING_DAYS:-}" 3)"
CAUSE_KEY=""
CAUSE_SHAPE=""
# Red-main grouping (#9823): on by default; only "false" (any case) turns it off.
RED_MAIN_GROUPING_ENABLED="${WORKFLOW_HEAL_RED_MAIN_GROUPING_ENABLED:-true}"
if [ "${RED_MAIN_GROUPING_ENABLED,,}" = "false" ]; then
	RED_MAIN_GROUPING_ENABLED="false"
else
	RED_MAIN_GROUPING_ENABLED="true"
fi
RED_MAIN_GROUP_KEY=""
# Red-main test grouping (#11925): on by default; only "false" (any case) turns it off.
RED_MAIN_TEST_GROUPING_ENABLED="${WORKFLOW_HEAL_RED_MAIN_TEST_GROUPING_ENABLED:-true}"
if [ "${RED_MAIN_TEST_GROUPING_ENABLED,,}" = "false" ]; then
	RED_MAIN_TEST_GROUPING_ENABLED="false"
else
	RED_MAIN_TEST_GROUPING_ENABLED="true"
fi
RED_MAIN_TEST_GROUP_KEY=""
# Suspect commits (P3 steps 4 and 5): same switch. The compare files JSON is
# the handoff for the later suspect-scope phase; the last-green cache lets the
# suspect step reuse the reproduction step's lookup instead of a second call.
SUSPECT_COMMITS_FILE=""
SUSPECT_COMPARE_FILES_FILE=""
HEAL_LAST_GREEN_CACHE_FILE="${RUNTIME_DIR}/last_green_run.json"
# Suspect-commit scope (P4, Refs #8434): only the literal 'true' turns it on.
# The handoff carries its last-green lookup and compare to the suspect step.
SUSPECT_SCOPE_ENABLED="${WORKFLOW_HEAL_SUSPECT_SCOPE_ENABLED:-false}"
SUSPECT_SCOPE_PATHS_JSON='[]'
SUSPECT_SCOPE_HANDOFF_FILE="${RUNTIME_DIR}/suspect_scope/handoff.json"
# Code-ref routing (P6 step 1, Refs #8434): only the literal 'true' turns it on.
CODE_REF_ROUTING_ENABLED="${WORKFLOW_HEAL_CODE_REF_ROUTING_ENABLED:-false}"
CODE_REF_LINE=""
CODE_REF_OUTCOME="skipped"
CODE_REF_REASON="disabled"
CODE_REF_PRIOR_TARGET=""
CODE_REF_PRIOR_SOURCE=""
REPORT_MAX_AGE="$(_positive_or_default "${WORKFLOW_HEAL_REPORT_MAX_AGE_SECONDS:-}" 3600)"
# Release-blocker occurrence throttle (stuck-states P4): seconds between two
# recorded occurrences of one open release_blocker heal issue.
OCCURRENCE_THROTTLE_SECS="$(_positive_or_default "${WORKFLOW_HEAL_OCCURRENCE_THROTTLE_SECS:-}" 86400)"
[[ "${OCCURRENCE_THROTTLE_SECS}" =~ ^[1-9][0-9]{0,9}$ ]] || OCCURRENCE_THROTTLE_SECS=86400
# Time this run spent in the heal intake queue (scripts/workflow_failure_heal_queue.sh)
# does not count against the report: the age limit applies at arrival.
QUEUE_WAITED_SECONDS="$(_positive_or_default "${HEAL_INTAKE_QUEUE_WAITED_SECONDS:-}" 0)"
# 10#: a digit string with a leading zero ("0900") must not be read as octal.
REPORT_MAX_AGE=$((10#${REPORT_MAX_AGE} + 10#${QUEUE_WAITED_SECONDS}))
REQUIRE_REPORT_AUTH="${WORKFLOW_HEAL_REQUIRE_REPORT_AUTH:-false}"
case "${REQUIRE_REPORT_AUTH,,}" in
	true|false) REQUIRE_REPORT_AUTH="${REQUIRE_REPORT_AUTH,,}" ;;
	*)
		log "warn invalid_require_report_auth value=$(printf '%s' "${REQUIRE_REPORT_AUTH}" | tr -cd 'A-Za-z0-9_.-' | head -c 40); using false"
		REQUIRE_REPORT_AUTH="false"
		;;
esac
REPORT_ORIGIN="${WORKFLOW_HEAL_REPORT_ORIGIN:-${GITHUB_EVENT_NAME:-repository_dispatch}}"
case "${REPORT_ORIGIN}" in
	repository_dispatch|workflow_run|workflow_dispatch|recovery_scan|rescope_scan) ;;
	# Unknown origins take the strictest path.
	*) REPORT_ORIGIN="repository_dispatch" ;;
esac
REPORT_IDENTITY_FILE="${WORKFLOW_HEAL_REPORT_IDENTITY_FILE:-${RUNTIME_DIR}/report_identity.jwt}"
REPORT_IDENTITY_STATE="${WORKFLOW_HEAL_REPORT_IDENTITY_STATE:-absent}"
case "${REPORT_IDENTITY_STATE}" in
	present|absent|malformed) ;;
	*) REPORT_IDENTITY_STATE="malformed" ;;
esac
OIDC_JWKS_FILE_OVERRIDE="${WORKFLOW_HEAL_OIDC_JWKS_FILE:-}"

# --- Gates -----------------------------------------------------------------

if [ "${ENABLED,,}" = "false" ]; then
	log "skip reason=disabled (WORKFLOW_HEAL_ENABLED=false)"
	exit 0
fi
if [ ! -f "${HEAL_PY}" ]; then
	log "error heal_helper_missing path=${HEAL_PY}"
	exit 1
fi

# Synced-file security findings (HEAL_SYNCED_SECURITY_FINDING_ENABLED): on when
# unset, empty or "true" (any letter case); "false" turns the kind off, and any
# other value also turns it off with a warning.
RAW_SOURCE_KIND="$(jq -r 'if type == "object" then (.source_kind // "") else "" end' "${PAYLOAD_RAW_FILE}" 2>/dev/null || echo "")"
if [ "${RAW_SOURCE_KIND}" = "synced_security_finding" ]; then
	SYNCED_SECURITY_SWITCH="${HEAL_SYNCED_SECURITY_FINDING_ENABLED:-true}"
	case "${SYNCED_SECURITY_SWITCH,,}" in
		true) ;;
		false)
			log "skip reason=synced_security_finding_disabled"
			exit 0
			;;
		*)
			log "warn invalid_switch name=HEAL_SYNCED_SECURITY_FINDING_ENABLED"
			log "skip reason=synced_security_finding_disabled"
			exit 0
			;;
	esac
	unset SYNCED_SECURITY_SWITCH
fi
# Hourly alert triage reports (HEAL_ALERT_TRIAGE_KIND_ENABLED, #9394 phase 2):
# same switch semantics as HEAL_SYNCED_SECURITY_FINDING_ENABLED above.
if [ "${RAW_SOURCE_KIND}" = "alert_triage" ]; then
	ALERT_TRIAGE_KIND_SWITCH="${HEAL_ALERT_TRIAGE_KIND_ENABLED:-true}"
	case "${ALERT_TRIAGE_KIND_SWITCH,,}" in
		true) ;;
		false)
			log "skip reason=alert_triage_disabled"
			exit 0
			;;
		*)
			log "warn invalid_switch name=HEAL_ALERT_TRIAGE_KIND_ENABLED"
			log "skip reason=alert_triage_disabled"
			exit 0
			;;
	esac
	unset ALERT_TRIAGE_KIND_SWITCH
fi

PAYLOAD_FILE="${RUNTIME_DIR}/payload.json"
if ! python3 "${HEAL_PY}" validate-payload --payload-json "${PAYLOAD_RAW_FILE}" > "${PAYLOAD_FILE}" 2> "${RUNTIME_DIR}/payload_error.txt"; then
	PAYLOAD_ERROR="$(head -c 300 "${RUNTIME_DIR}/payload_error.txt" 2>/dev/null | tr '\n' ' ' || true)"
	log "skip reason=invalid_payload detail=${PAYLOAD_ERROR}"
	tg_send_msg "Workflow failure heal intake received an invalid payload and skipped it: ${PAYLOAD_ERROR}"$'\n'"Run: ${RUN_URL}" "WARNING" >/dev/null 2>&1 || true
	exit 0
fi

_pf()
{
	jq -r "$1" "${PAYLOAD_FILE}"
}
SOURCE_REPO="$(_pf '.source_repo')"
# The inbox opt-out above covers reports about consumer repositories. A report
# whose source is this public repository carries only this repository's data,
# so its alerts are captured as before (alert_inbox_mode reads the variable on
# every call). The invalid-payload alert above, sent before the source is
# known, stays opted out. An alert_triage report always names this repository
# as its source and carries the alerting repository in alert_source_repo
# (scripts/alert_triage.py build_heal_payload); it is cleared only when that is
# this repository too, so the clear never depends on the store-side guard alone.
if [ "${SOURCE_REPO,,}" = "${SELF_REPO,,}" ]; then
	_heal_alert_source_repo="$(_pf '.alert_source_repo // ""')"
	if [ "$(_pf '.source_kind')" != "alert_triage" ] || [ "${_heal_alert_source_repo,,}" = "${SELF_REPO,,}" ]; then
		unset ALERT_INBOX_CAPTURE_OPT_OUT
	fi
	unset _heal_alert_source_repo
fi
SOURCE_KIND="$(_pf '.source_kind')"
ISSUE_NUMBER="$(_pf '.issue_number // ""')"
ISSUE_TITLE="$(_pf '.issue_title // ""')"
ISSUE_URL="$(_pf '.issue_url // ""')"
LABEL="$(_pf '.label // ""')"
WRAPPER_SHA="$(_pf '.wrapper_sha // ""')"
HEAD_SHA="$(_pf '.head_sha // ""')"
HEAD_BRANCH="$(_pf '.head_branch // ""')"
PAYLOAD_WORKFLOW_NAME="$(_pf '.workflow_name // ""')"
SOURCE_GEN="$(_pf '.source_gen // ""')"
SOURCE_ROOT="$(_pf '.source_root // ""')"
FAILURE_REASON="$(_pf '.failure_reason // ""')"
FAILURE_STREAK="$(_pf '.failure_streak // ""')"
if [ "${FAILURE_REASON}" = "claude_capacity" ]; then
	# A Claude pool capacity wait is a repo-wide pause, not a defect (#7370).
	log "skip reason=claude_capacity"
	exit 0
fi
PAYLOAD_FAILURE_FINGERPRINT="$(_pf '.failure_fingerprint // ""')"
FAILURE_EVIDENCE_FILE="${RUNTIME_DIR}/failure_evidence.txt"
_pf '.failure_evidence // ""' > "${FAILURE_EVIDENCE_FILE}"
PAYLOAD_BASE_BRANCH="$(_pf '.base_branch // ""')"
PAYLOAD_SCRIPT_REF="$(_pf '.script_ref // ""')"
PAYLOAD_CRASH_FILE="$(_pf '.crash_file // ""')"
# release_blocker fields (validated by validate-payload; empty for other kinds).
BLOCKER_REASON="$(_pf '.blocker_reason // ""')"
BLOCKER_AGE_SECS="$(_pf '.blocker_age_secs // ""')"
BLOCKER_AGE_TEXT="an unknown time"
if [[ "${BLOCKER_AGE_SECS}" =~ ^[0-9]{1,10}$ ]]; then
	BLOCKER_AGE_TEXT="$(( 10#${BLOCKER_AGE_SECS} / 3600 ))h"
fi
# Release-blocker reasons whose reporter runs only on the default branch
# (#11984): `stable_release_stale` comes from the default-branch copy of
# scripts/auto_release_stable.sh, so a heal planned against the held-back
# branch cannot find the cited code. Such a report is diagnosed against, and
# filed for, the default branch. Unset uses the default list; an empty value
# or `none` keeps every reason on the blocked branch. The workflow replaces an
# empty repository variable with the default, so from there only `none` is off.
HEAL_RB_DEFAULT_BRANCH_REASONS_RAW="${WORKFLOW_HEAL_RELEASE_BLOCKER_DEFAULT_BRANCH_REASONS-stable_release_stale}"
HEAL_RB_REPORTER_ON_DEFAULT=false
HEAL_RB_DEFAULT_BRANCH=""
if [ "${SOURCE_KIND}" = "release_blocker" ] && [ -n "${BLOCKER_REASON}" ]; then
	# Split on commas and whitespace without pathname expansion.
	heal_rb_reason_tokens=()
	IFS=$', \t' read -r -a heal_rb_reason_tokens <<< "$(printf '%s' "${HEAL_RB_DEFAULT_BRANCH_REASONS_RAW}" | tr '\n\r' '  ')" || true
	for heal_rb_reason_token in "${heal_rb_reason_tokens[@]}"; do
		[ -n "${heal_rb_reason_token}" ] || continue
		[ "${heal_rb_reason_token}" = "none" ] && continue
		if ! [[ "${heal_rb_reason_token}" =~ ^[a-z_:]{1,80}$ ]]; then
			log "warn release_blocker_default_branch_reasons_invalid_token token=$(printf '%s' "${heal_rb_reason_token}" | tr -cd 'A-Za-z0-9_:.-' | head -c 80)"
			continue
		fi
		if [ "${heal_rb_reason_token}" = "${BLOCKER_REASON}" ]; then
			HEAL_RB_REPORTER_ON_DEFAULT=true
		fi
	done
	unset heal_rb_reason_token heal_rb_reason_tokens
	if [ "${HEAL_RB_REPORTER_ON_DEFAULT}" = true ]; then
		# Same resolution as the wrapper-pin retarget (no API call): the
		# provenance block never runs for release_blocker reports.
		HEAL_RB_DEFAULT_BRANCH="${PROVENANCE_DEFAULT_BRANCH:-${WORKFLOW_HEAL_DEFAULT_BRANCH:-}}"
		if [ -z "${HEAL_RB_DEFAULT_BRANCH}" ] && [ -n "${GITHUB_EVENT_PATH:-}" ] && [ -f "${GITHUB_EVENT_PATH}" ] && [ -r "${GITHUB_EVENT_PATH}" ]; then
			HEAL_RB_DEFAULT_BRANCH="$(jq -r '.repository.default_branch // ""' "${GITHUB_EVENT_PATH}" 2>/dev/null || true)"
		fi
		HEAL_RB_DEFAULT_BRANCH="$(printf '%s' "${HEAL_RB_DEFAULT_BRANCH}" | tr -cd 'A-Za-z0-9._/-' | head -c 255)"
		HEAL_RB_DEFAULT_BRANCH="${HEAL_RB_DEFAULT_BRANCH:-main}"
	fi
fi

# --- Report authentication (issue #6559) -------------------------------------
#
# repository_dispatch: a report carrying an OIDC identity is always verified
# (RS256 against GitHub's JWKS; issuer, audience, iat freshness, repository ==
# source_repo, this repo's reusable reporter workflow, reporter run). Without
# one it is accepted only after the binding checks below, or skipped when
# WORKFLOW_HEAL_REQUIRE_REPORT_AUTH=true. workflow_run payloads are built here
# from GitHub's own event (`event`); manual workflow_dispatch re-runs always
# take the binding checks (`manual`). Every rejection fails closed: WARNING,
# exit 0, no issue or comment written. The token is never logged.

_report_auth_reject()
{
	local reject_reason="${1:-verification_failed}"
	rm -f "${REPORT_IDENTITY_FILE}" 2>/dev/null || true
	log "report_auth=rejected reason=${reject_reason} source=${SOURCE_REPO} kind=${SOURCE_KIND} issue=${ISSUE_NUMBER:-none}"
	tg_send_msg "Workflow failure heal intake rejected a report claiming to come from ${SOURCE_REPO} (reason ${reject_reason}); nothing was filed."$'\n'"Run: ${RUN_URL}" "WARNING" >/dev/null 2>&1 || true
	exit 0
}

# Runner wait. The intake job can wait for a GitHub-hosted runner long after
# the dispatch arrived: on 2026-11-13 runs 43439048054, 43496779526 and
# 43498856864 started 1h54m to 3h25m after they were queued. The age limit
# applies at arrival, so the credit is the time since this run attempt started
# (GitHub's run_started_at, which covers the runner wait and the heal queue
# wait) when that exceeds the queue wait already added above. A re-run attempt
# starts its own clock, so a replayed report gains nothing.
# Only an engine_fallback report reads it here, for the reporting-run age
# check (verify-engine-reporter-run --max-age). A report that carries an
# identity is credited by the identity_stale retry below (PR #9516), which
# reads the run only when the first verification failed as stale; reading it
# here as well cost a second GET of the same run (§15) and credited the same
# wait twice.
# CLAUDE.md §15 audit: no earlier call in this script or the workflow's earlier
# steps reads this run, so this is one GET per engine_fallback
# repository_dispatch report. A failed read or an unparseable time keeps the
# queue-only credit; the result is clamped to GitHub's 24-hour queue limit.
RUN_ATTEMPT_ELAPSED_SECONDS=""
if [ "${REPORT_ORIGIN}" = "repository_dispatch" ] && [ "${SOURCE_KIND}" = "engine_fallback" ] \
	&& [[ "${GITHUB_RUN_ID:-}" =~ ^[1-9][0-9]{0,19}$ ]]; then
	run_attempt_number="${GITHUB_RUN_ATTEMPT:-1}"
	[[ "${run_attempt_number}" =~ ^[1-9][0-9]{0,5}$ ]] || run_attempt_number=1
	RUN_ATTEMPT_STARTED_AT="$(gh_retry gh api --method GET "repos/${SELF_REPO}/actions/runs/${GITHUB_RUN_ID}/attempts/${run_attempt_number}" --jq '.run_started_at // ""' 2>/dev/null | tr -d '[:space:]' || true)"
	if [[ "${RUN_ATTEMPT_STARTED_AT}" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]]; then
		run_attempt_started_epoch="$(date -u -d "${RUN_ATTEMPT_STARTED_AT}" +%s 2>/dev/null || true)"
		if [[ "${run_attempt_started_epoch}" =~ ^[0-9]+$ ]]; then
			RUN_ATTEMPT_ELAPSED_SECONDS=$(( $(date -u +%s) - run_attempt_started_epoch ))
			[ "${RUN_ATTEMPT_ELAPSED_SECONDS}" -ge 0 ] || RUN_ATTEMPT_ELAPSED_SECONDS=0
			[ "${RUN_ATTEMPT_ELAPSED_SECONDS}" -le 86400 ] || RUN_ATTEMPT_ELAPSED_SECONDS=86400
		fi
	fi
	if [[ "${RUN_ATTEMPT_ELAPSED_SECONDS}" =~ ^[0-9]+$ ]]; then
		# not_needed: the queue wait already credited covers this attempt's
		# elapsed time, so max_age is unchanged (the label must not say applied).
		run_attempt_credit_outcome="not_needed"
		if [ "${RUN_ATTEMPT_ELAPSED_SECONDS}" -gt "$((10#${QUEUE_WAITED_SECONDS}))" ]; then
			REPORT_MAX_AGE=$((REPORT_MAX_AGE + RUN_ATTEMPT_ELAPSED_SECONDS - 10#${QUEUE_WAITED_SECONDS}))
			run_attempt_credit_outcome="applied"
		fi
		log "report_age_credit outcome=${run_attempt_credit_outcome} attempt_elapsed_seconds=${RUN_ATTEMPT_ELAPSED_SECONDS} queue_waited_seconds=$((10#${QUEUE_WAITED_SECONDS})) max_age=${REPORT_MAX_AGE}"
	else
		log "report_age_credit outcome=unavailable queue_waited_seconds=$((10#${QUEUE_WAITED_SECONDS})) max_age=${REPORT_MAX_AGE}"
	fi
fi

REPORT_AUTH=""
# recovery_scan (#7333): the hourly scan rebuilt this autofix_failure report
# from a pipeline-authored, never-edited markerless heal issue. It is not a new
# failure report: REPORT_AUTH=reconstructed is accepted only by
# _heal_scope_recovery_evaluate, the fingerprint and the duplicate decision
# must equal the scan's expected values, and nothing is posted on the source.
# The two expected values come only from the scan's environment, never from
# the payload; a schedule event cannot be produced by a dispatch.
RECOVERY_SCAN_EXPECTED_FP="${WORKFLOW_HEAL_RECOVERY_SCAN_EXPECTED_FP:-}"
RECOVERY_SCAN_EXPECTED_ISSUE="${WORKFLOW_HEAL_RECOVERY_SCAN_EXPECTED_ISSUE:-}"
# rescope_scan (P3): set only by the origin gate below; HEAL_RESCOPE_ACTIVE only
# by _heal_scope_rescope_evaluate.
HEAL_RESCOPE_ORIGIN="false"
HEAL_RESCOPE_ACTIVE="false"
HEAL_RESCOPE_PRIORITY_COPY="${RUNTIME_DIR}/rescope_priority_paths.json"
case "${REPORT_ORIGIN}" in
	recovery_scan)
		if [ "${GITHUB_EVENT_NAME:-}" != "schedule" ] || [ "${SCOPE_RECOVERY_ENABLED}" != "true" ] \
			|| ! [[ "${RECOVERY_SCAN_EXPECTED_FP}" =~ ^[0-9a-f]{64}$ ]] \
			|| ! [[ "${RECOVERY_SCAN_EXPECTED_ISSUE}" =~ ^[1-9][0-9]*$ ]] \
			|| [ "${SOURCE_KIND}" != "autofix_failure" ]; then
			_report_auth_reject "recovery_scan_invalid"
		fi
		REPORT_AUTH="reconstructed"
		;;
	rescope_scan)
		# Heal plan-hold rescope (P3, Refs #12667): the scan rebuilt this
		# workflow_run report from the run read through the API for a held,
		# scope-verified heal issue. The same reconstructed rules apply (the
		# fingerprint and the duplicate decision must equal the scan's values),
		# and only _heal_scope_rescope_evaluate may turn it into a replacement.
		if [ "${GITHUB_EVENT_NAME:-}" != "schedule" ] || [ "${SCOPE_RECOVERY_ENABLED}" != "true" ] \
			|| [ "${SCOPE_RESCOPE_ENABLED}" != "true" ] \
			|| ! [[ "${RECOVERY_SCAN_EXPECTED_FP}" =~ ^[0-9a-f]{64}$ ]] \
			|| ! [[ "${RECOVERY_SCAN_EXPECTED_ISSUE}" =~ ^[1-9][0-9]*$ ]] \
			|| [ "${SOURCE_KIND}" != "workflow_run" ]; then
			_report_auth_reject "rescope_scan_invalid"
		fi
		# The held paths: a bounded JSON array of strings, copied before use.
		HEAL_RESCOPE_PRIORITY_SOURCE="${HEAL_RESCOPE_PRIORITY_PATHS_FILE:-}"
		if [ -z "${HEAL_RESCOPE_PRIORITY_SOURCE}" ] || [ -L "${HEAL_RESCOPE_PRIORITY_SOURCE}" ] || [ ! -f "${HEAL_RESCOPE_PRIORITY_SOURCE}" ] \
			|| [ "$(wc -c < "${HEAL_RESCOPE_PRIORITY_SOURCE}" 2>/dev/null || echo 65537)" -gt 65536 ] \
			|| ! jq -c 'if type == "array" and length > 0 and length <= 50 and all(.[]; type == "string" and length > 0 and length <= 400) then . else error("invalid") end' \
				"${HEAL_RESCOPE_PRIORITY_SOURCE}" > "${HEAL_RESCOPE_PRIORITY_COPY}" 2>/dev/null; then
			rm -f "${HEAL_RESCOPE_PRIORITY_COPY}"
			_report_auth_reject "rescope_scan_invalid"
		fi
		REPORT_AUTH="reconstructed"
		HEAL_RESCOPE_ORIGIN="true"
		;;
	workflow_run)
		REPORT_AUTH="event"
		;;
	workflow_dispatch)
		REPORT_AUTH="manual"
		;;
	*)
		case "${REPORT_IDENTITY_STATE}" in
			malformed)
				_report_auth_reject "identity_malformed"
				;;
			present)
				if [ ! -s "${REPORT_IDENTITY_FILE}" ]; then
					_report_auth_reject "identity_missing"
				fi
				JWKS_FILE="${RUNTIME_DIR}/github_oidc_jwks.json"
				if [ -n "${OIDC_JWKS_FILE_OVERRIDE}" ]; then
					cp "${OIDC_JWKS_FILE_OVERRIDE}" "${JWKS_FILE}" 2>/dev/null || : > "${JWKS_FILE}"
				elif ! curl -sS --fail --max-time 30 --retry 2 --max-filesize 65536 \
					"https://token.actions.githubusercontent.com/.well-known/jwks" -o "${JWKS_FILE}" 2>/dev/null; then
					: > "${JWKS_FILE}"
				fi
				if ! jq -e '.keys | type == "array"' "${JWKS_FILE}" >/dev/null 2>&1; then
					_report_auth_reject "jwks_unavailable"
				fi
				VERIFY_FILE="${RUNTIME_DIR}/report_identity_verify.json"
				if ! python3 "${HEAL_PY}" verify-report-identity --token-file "${REPORT_IDENTITY_FILE}" --jwks-json "${JWKS_FILE}" \
					--payload-json "${PAYLOAD_FILE}" --self-repo "${SELF_REPO}" --max-age "${REPORT_MAX_AGE}" > "${VERIFY_FILE}" 2>/dev/null; then
					IDENTITY_REJECT_REASON="$(jq -r '.reason // "verification_failed"' "${VERIFY_FILE}" 2>/dev/null | tr -cd 'a-z0-9_' | head -c 60 || echo verification_failed)"
					# The age limit applies at arrival, and the heal-queue credit
					# above covers only the queue. A job can also wait hours for a
					# runner before its first step (about 3h50m for six reports
					# on 2026-11-14, all rejected identity_stale). On a stale
					# rejection, credit the wait since this attempt started
					# (run_started_at, set by GitHub when the dispatch arrived;
					# a re-run resets it, so an old report is not revived) and
					# verify once more. CLAUDE.md §15 audit: no earlier call in
					# this script or the queue step reads this run, and the read
					# is made only on this path. Fails closed: when the read fails
					# the rejection stands.
					# Skipped when the report_age_credit block above already
					# measured this attempt's elapsed time (an engine_fallback
					# report that also carries an identity): REPORT_MAX_AGE then
					# carries that wait, and adding the arrival wait again would
					# credit the same runner wait twice and accept a report that
					# was already stale on arrival.
					if [ "${IDENTITY_REJECT_REASON}" = "identity_stale" ] && ! [[ "${RUN_ATTEMPT_ELAPSED_SECONDS}" =~ ^[0-9]+$ ]]; then
						INTAKE_SELF_RUN_FILE="${RUNTIME_DIR}/intake_self_run.json"
						INTAKE_ARRIVAL_WAITED_SECONDS=0
						if [[ "${GITHUB_RUN_ID:-}" =~ ^[1-9][0-9]{0,19}$ ]] \
							&& gh_api_json_to_file "${INTAKE_SELF_RUN_FILE}" gh api --method GET "repos/${SELF_REPO}/actions/runs/${GITHUB_RUN_ID}" 2>/dev/null; then
							INTAKE_RUN_STARTED_AT="$(jq -r '.run_started_at // ""' "${INTAKE_SELF_RUN_FILE}" 2>/dev/null || true)"
							INTAKE_RUN_STARTED_EPOCH="$(date -u -d "${INTAKE_RUN_STARTED_AT}" +%s 2>/dev/null || true)"
							if [[ "${INTAKE_RUN_STARTED_AT}" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:]{8}Z$ ]] && [[ "${INTAKE_RUN_STARTED_EPOCH}" =~ ^[0-9]+$ ]]; then
								INTAKE_ARRIVAL_WAITED_SECONDS=$(( $(date -u +%s) - INTAKE_RUN_STARTED_EPOCH ))
								[ "${INTAKE_ARRIVAL_WAITED_SECONDS}" -ge 0 ] || INTAKE_ARRIVAL_WAITED_SECONDS=0
								[ "${INTAKE_ARRIVAL_WAITED_SECONDS}" -le 86400 ] || INTAKE_ARRIVAL_WAITED_SECONDS=86400
							fi
						fi
						log "report_identity_age_credit arrival_waited_seconds=${INTAKE_ARRIVAL_WAITED_SECONDS} queue_waited_seconds=${QUEUE_WAITED_SECONDS} source=${SOURCE_REPO} kind=${SOURCE_KIND} issue=${ISSUE_NUMBER:-none}"
						# The queue wait is part of the arrival wait, so the larger one is credited.
						if [ "${INTAKE_ARRIVAL_WAITED_SECONDS}" -gt "$((10#${QUEUE_WAITED_SECONDS}))" ]; then
							REPORT_MAX_AGE=$(( REPORT_MAX_AGE - 10#${QUEUE_WAITED_SECONDS} + INTAKE_ARRIVAL_WAITED_SECONDS ))
							if python3 "${HEAL_PY}" verify-report-identity --token-file "${REPORT_IDENTITY_FILE}" --jwks-json "${JWKS_FILE}" \
								--payload-json "${PAYLOAD_FILE}" --self-repo "${SELF_REPO}" --max-age "${REPORT_MAX_AGE}" > "${VERIFY_FILE}" 2>/dev/null; then
								IDENTITY_REJECT_REASON=""
							else
								IDENTITY_REJECT_REASON="$(jq -r '.reason // "verification_failed"' "${VERIFY_FILE}" 2>/dev/null | tr -cd 'a-z0-9_' | head -c 60 || echo verification_failed)"
							fi
						fi
					fi
					if [ -n "${IDENTITY_REJECT_REASON}" ]; then
						_report_auth_reject "${IDENTITY_REJECT_REASON}"
					fi
				fi
				REPORT_AUTH="verified"
				;;
			*)
				# Every repository_dispatch report, phase_failure included (its
				# heal-report job is granted id-token: write), needs a verified
				# identity when enforcement is on (issue #6834).
				if [ "${REQUIRE_REPORT_AUTH}" = "true" ]; then
					_report_auth_reject "unauthenticated_report"
				fi
				REPORT_AUTH="absent"
				;;
		esac
		;;
esac
# A synced_security_finding report needs a verified identity whatever
# WORKFLOW_HEAL_REQUIRE_REPORT_AUTH says, and its release SHA must be the ref
# the consumer's security-audit.yml ran at. A synced_check_failure report
# (issue #8265) is held to the same rule against check_failure_triage.yml.
if [ "${SOURCE_KIND}" = "synced_security_finding" ] || [ "${SOURCE_KIND}" = "synced_check_failure" ]; then
	if [ "${REPORT_AUTH}" != "verified" ]; then
		_report_auth_reject "identity_required"
	fi
	SYNCED_SECURITY_WORKFLOW_REF="$(jq -r '.claims.job_workflow_ref // ""' "${VERIFY_FILE}" 2>/dev/null || echo "")"
	if [ -z "${WRAPPER_SHA}" ] || [ "${SYNCED_SECURITY_WORKFLOW_REF##*@}" != "${WRAPPER_SHA}" ]; then
		_report_auth_reject "release_mismatch"
	fi
fi
# An unblock_harness report (#10642) names no escalation label, so binding has
# no label proof for it: it needs a verified identity (bound to the consumer's
# unblock_judge.yml run) whatever WORKFLOW_HEAL_REQUIRE_REPORT_AUTH says.
if [ "${SOURCE_KIND}" = "unblock_harness" ] && [ "${REPORT_AUTH}" != "verified" ]; then
	_report_auth_reject "unblock_harness_identity_required"
fi
# A pipeline_stall report (#10796 kind 7, #11201) names no escalation label and
# no failed run either, so binding has no label or run proof for it: it needs a
# verified identity (bound to the consumer's orchestrate_poll.yml run)
# whatever WORKFLOW_HEAL_REQUIRE_REPORT_AUTH says. `reconstructed` is accepted
# to match bind_report_claims in scripts/workflow_failure_heal.py; the recovery
# scan reconstructs only autofix_failure reports today, so it does not occur.
# The verified reporter run id scopes the heal below; a malformed one is not a
# rejection here, the scope step skips with a logged reason instead.
PIPELINE_STALL_REPORTER_RUN_ID=""
if [ "${SOURCE_KIND}" = "pipeline_stall" ]; then
	if [ "${REPORT_AUTH}" != "verified" ] && [ "${REPORT_AUTH}" != "reconstructed" ]; then
		_report_auth_reject "pipeline_stall_identity_required"
	fi
	if [ "${REPORT_AUTH}" = "verified" ]; then
		PIPELINE_STALL_REPORTER_RUN_ID="$(jq -r '.claims.run_id // ""' "${VERIFY_FILE}" 2>/dev/null || echo "")"
		[[ "${PIPELINE_STALL_REPORTER_RUN_ID}" =~ ^[1-9][0-9]{0,19}$ ]] || PIPELINE_STALL_REPORTER_RUN_ID=""
	fi
fi
# An alert_triage report (#9394 phase 2) comes only from this repository's own
# alert-triage.yml run: the source must be this repository and the report must
# carry a verified OIDC identity (verify-report-identity binds it to
# <self>/.github/workflows/alert-triage.yml@ and the reporting run), whatever
# WORKFLOW_HEAL_REQUIRE_REPORT_AUTH says. Manual, event and binding-only
# acceptance are refused (WARNING, exit 0, nothing filed).
ALERT_TRIAGE_REPORTER_RUN_ID=""
if [ "${SOURCE_KIND}" = "alert_triage" ]; then
	if [ "${SOURCE_REPO}" != "${SELF_REPO}" ]; then
		log "skip reason=alert_triage_not_self source=${SOURCE_REPO}"
		exit 0
	fi
	if [ "${REPORT_AUTH}" != "verified" ]; then
		_report_auth_reject "alert_triage_identity_required"
	fi
	ALERT_TRIAGE_REPORTER_RUN_ID="$(jq -r '.claims.run_id // ""' "${VERIFY_FILE}" 2>/dev/null || echo "")"
	[[ "${ALERT_TRIAGE_REPORTER_RUN_ID}" =~ ^[1-9][0-9]{0,19}$ ]] || _report_auth_reject "alert_triage_identity_required"
fi
rm -f "${REPORT_IDENTITY_FILE}" 2>/dev/null || true

SKIP_REASON="$(python3 "${HEAL_PY}" skip-reason --payload-json "${PAYLOAD_FILE}" --registry-json "${REGISTRY_FILE}" --self-repo "${SELF_REPO}" 2>/dev/null || echo "")"
# A host-only autofix_failure report (#6745) is not skipped here while the
# non-retryable routing below is on: it must pass binding and provenance first,
# then gets the PR diagnosis (#6756). Every path that does not diagnose it
# still ends in this skip reason after provenance, so no heal issue is filed.
NON_RETRYABLE_ROUTING_ENABLED="${WORKFLOW_HEAL_NON_RETRYABLE_ROUTING_ENABLED:-true}"
HOST_ONLY_DEFERRED=false
if [ "${SKIP_REASON}" = "host_only_conflict_manual_merge" ] && [ "${SOURCE_KIND}" = "autofix_failure" ] && [ "${NON_RETRYABLE_ROUTING_ENABLED,,}" != "false" ]; then
	HOST_ONLY_DEFERRED=true
	SKIP_REASON="$(python3 "${HEAL_PY}" skip-reason --payload-json "${PAYLOAD_FILE}" --registry-json "${REGISTRY_FILE}" --self-repo "${SELF_REPO}" --defer-host-only-autofix 2>/dev/null || echo "host_only_conflict_manual_merge")"
fi
if [ -n "${SKIP_REASON}" ]; then
	log "skip reason=${SKIP_REASON} source=${SOURCE_REPO} kind=${SOURCE_KIND} issue=${ISSUE_NUMBER:-none}"
	if [ "${SKIP_REASON}" = "unregistered_source_repo" ]; then
		# At most one WARNING per source repo per UTC day. The workflow looks up
		# an actions/cache marker keyed by repo and day before this step and
		# passes the hit as WORKFLOW_HEAL_UNREGISTERED_WARNED_TODAY; anything
		# but "true" (miss, lookup failure, local run) sends the WARNING (fail
		# open). After a WARNING the marker file and step output tell the
		# workflow's save step to store the marker. No GitHub API call.
		unregistered_alert_text="Workflow failure heal intake ignored a report from unregistered repository ${SOURCE_REPO} (add it to .github/ai/consumer_repos.json to opt in)."$'\n'"Run: ${RUN_URL}"
		if [ "${WORKFLOW_HEAL_UNREGISTERED_WARNED_TODAY:-false}" = "true" ]; then
			log "unregistered_source_repo_alert level=DEBUG reason=already_warned_today source=${SOURCE_REPO}"
			tg_send_msg "${unregistered_alert_text}" "DEBUG" >/dev/null 2>&1 || true
		else
			log "unregistered_source_repo_alert level=WARNING source=${SOURCE_REPO}"
			# tg_send_msg returns 0 even when nothing was delivered (curl failure,
			# Telegram error, missing credentials, level filtered); the printed
			# message_id is the only delivery signal. Mark today as warned only
			# when Telegram accepted the WARNING, so a failed send is retried by
			# the next report instead of downgrading the rest of the day to DEBUG.
			unregistered_alert_msg_id="$(tg_send_msg "${unregistered_alert_text}" "WARNING" 2>/dev/null || true)"
			if [ -n "${unregistered_alert_msg_id}" ]; then
				# The cache path must be the same in every run (actions/cache versions
				# entries by path), so it is not under the per-run RUNTIME_DIR.
				unregistered_marker_path="${WORKFLOW_HEAL_UNREGISTERED_MARKER:-${RUNTIME_DIR}/heal_unregistered_warned}"
				# Never follow a pre-existing file or symlink at the fixed path.
				rm -f -- "${unregistered_marker_path}" 2>/dev/null || true
				if printf '%s\n' "${SOURCE_REPO}" > "${unregistered_marker_path}" 2>/dev/null; then
					echo "heal_unregistered_warned=true" >> "${GITHUB_OUTPUT:-/dev/null}" 2>/dev/null || true
				fi
			else
				log "unregistered_source_repo_alert marker=skipped reason=not_delivered source=${SOURCE_REPO}"
			fi
		fi
	fi
	exit 0
fi

# coding-workflows files its own audit findings in-repo.
if [ "${SOURCE_KIND}" = "synced_security_finding" ] && [ "${SOURCE_REPO}" = "${SELF_REPO}" ]; then
	log "skip reason=synced_security_self_repo source=${SOURCE_REPO}"
	exit 0
fi
if [ "${SOURCE_KIND}" = "synced_check_failure" ] && [ "${SOURCE_REPO}" = "${SELF_REPO}" ]; then
	log "skip reason=synced_check_self_repo source=${SOURCE_REPO}"
	exit 0
fi

SOURCE_LABEL="${SOURCE_REPO}#${ISSUE_NUMBER:-run}"

# --- Claim binding (issue #6559) -----------------------------------------------
#
# The claimed issue / PR must exist in source_repo (and carry the claimed
# label); every claimed run must belong to source_repo and have failed (the
# reporter's own verified run may still be in progress). CLAUDE.md §14 audit:
# the intake read no issue or pull request object before this, and the jobs
# reads below are the same per-run reads the log collection used to make, done
# once here and reused there.
LOG_DIR="${RUNTIME_DIR}/logs"
JOBS_DIR="${RUNTIME_DIR}/jobs"
mkdir -p "${LOG_DIR}" "${JOBS_DIR}"
if [ "${REPORT_AUTH}" != "event" ]; then
	BIND_ISSUE_FILE="${RUNTIME_DIR}/bind_issue.json"
	BIND_PULL_FILE="${RUNTIME_DIR}/bind_pull.json"
	BIND_ARGS=(--payload-json "${PAYLOAD_FILE}" --jobs-dir "${JOBS_DIR}")
	if [ "${SOURCE_KIND}" = "issue" ] || [ "${SOURCE_KIND}" = "pull_request" ] || [ "${SOURCE_KIND}" = "unblock_harness" ]; then
		if [[ "${ISSUE_NUMBER}" =~ ^[0-9]+$ ]] && gh_api_json_to_file "${BIND_ISSUE_FILE}" gh api "repos/${SOURCE_REPO}/issues/${ISSUE_NUMBER}" 2>/dev/null; then
			BIND_ARGS+=(--issue-json "${BIND_ISSUE_FILE}")
			# An unblock_harness report (#10642) names no label, so there is none to check.
			if [ "${SOURCE_KIND}" != "unblock_harness" ] && ! jq -e --arg l "${LABEL}" '[.labels[]? | if type == "object" then .name else . end] | index($l) != null' "${BIND_ISSUE_FILE}" >/dev/null 2>&1; then
				# The label may have been removed since the report; its
				# labeled event still proves the escalation happened.
				BIND_EVENTS_FILE="${RUNTIME_DIR}/bind_events.json"
				if gh_retry gh api --method GET --paginate "repos/${SOURCE_REPO}/issues/${ISSUE_NUMBER}/events" -F per_page=100 \
					--jq '.[] | select(.event == "labeled") | .label.name // ""' > "${BIND_EVENTS_FILE}" 2>/dev/null; then
					if grep -qxF -- "${LABEL}" "${BIND_EVENTS_FILE}"; then
						BIND_ARGS+=(--labeled-event-found)
					fi
				else
					_report_auth_reject "label_unverifiable"
				fi
			fi
		else
			_report_auth_reject "issue_not_found"
		fi
	elif [ "${SOURCE_KIND}" = "autofix_failure" ]; then
		if [[ "${ISSUE_NUMBER}" =~ ^[0-9]+$ ]] && gh_api_json_to_file "${BIND_PULL_FILE}" gh api "repos/${SOURCE_REPO}/pulls/${ISSUE_NUMBER}" 2>/dev/null; then
			BIND_ARGS+=(--pull-json "${BIND_PULL_FILE}")
			BIND_PR_HEAD="$(jq -r '.head.sha // ""' "${BIND_PULL_FILE}" 2>/dev/null | tr '[:upper:]' '[:lower:]' || echo "")"
			if [ -n "${HEAD_SHA}" ] && [[ "${BIND_PR_HEAD}" =~ ^[0-9a-f]{40}$ ]] && [ "${HEAD_SHA}" != "${BIND_PR_HEAD}" ]; then
				# The PR head moved after the failure: the reported head must
				# still be an ancestor of it.
				BIND_COMPARE_FILE="${RUNTIME_DIR}/bind_compare.json"
				if gh_api_json_to_file "${BIND_COMPARE_FILE}" gh api --method GET "repos/${SOURCE_REPO}/compare/${HEAD_SHA}...${BIND_PR_HEAD}" 2>/dev/null \
					&& jq -e '.status == "ahead" or .status == "identical"' "${BIND_COMPARE_FILE}" >/dev/null 2>&1; then
					BIND_ARGS+=(--head-ancestor)
				fi
			fi
		else
			_report_auth_reject "pull_request_not_found"
		fi
	fi
	BIND_RUN_COUNT=0
	# Only label-escalation and release_blocker reports bind their runs here;
	# phase, autofix and workflow_run reports have their runs bound by the
	# provenance gate below, which keeps the current run first and reads no
	# earlier run it rejects. A release_blocker's claimed gate runs must belong
	# to this repository and have failed (bind-report: no_bound_runs otherwise).
	BIND_RUNS_HERE=false
	if [ "${SOURCE_KIND}" = "issue" ] || [ "${SOURCE_KIND}" = "pull_request" ] || [ "${SOURCE_KIND}" = "release_blocker" ] \
		|| [ "${SOURCE_KIND}" = "unblock_harness" ]; then
		BIND_RUNS_HERE=true
	fi
	while [ "${BIND_RUNS_HERE}" = "true" ] && IFS= read -r bind_run_id; do
		[[ "${bind_run_id}" =~ ^[0-9]+$ ]] || continue
		BIND_RUN_COUNT=$((BIND_RUN_COUNT + 1))
		[ "${BIND_RUN_COUNT}" -le "${MAX_RUNS}" ] || break
		BIND_JOBS_FILE="${JOBS_DIR}/${bind_run_id}.json"
		if ! gh_api_json_to_file "${BIND_JOBS_FILE}" gh api --method GET "repos/${SOURCE_REPO}/actions/runs/${bind_run_id}/jobs" -F per_page=100 2>/dev/null \
			|| ! jq -e '.jobs | type == "array"' "${BIND_JOBS_FILE}" >/dev/null 2>&1; then
			rm -f "${BIND_JOBS_FILE}"
		fi
	done < <(jq -r '.run_refs[].run_id' "${PAYLOAD_FILE}")
	if [ "${REPORT_AUTH}" = "verified" ]; then
		# Only a verified report's own run (bound to its token) may still be
		# in progress.
		BIND_REPORTER_RUN_ID="$(jq -r '.claims.run_id // ""' "${VERIFY_FILE}" 2>/dev/null || echo "")"
		if [[ "${BIND_REPORTER_RUN_ID}" =~ ^[0-9]+$ ]]; then
			BIND_ARGS+=(--reporter-run-id "${BIND_REPORTER_RUN_ID}")
		fi
		# A verified reporter built the comments excerpt from GitHub; an
		# unauthenticated one may have made it up, so binding clears it.
		BIND_ARGS+=(--trusted-excerpts)
	elif [ "${REPORT_AUTH}" = "reconstructed" ]; then
		# The recovery scan built the excerpts from GitHub reads; no reporter
		# run is bound, so every claimed run must be a completed failure.
		BIND_ARGS+=(--trusted-excerpts)
	fi
	BIND_RESULT_FILE="${RUNTIME_DIR}/bind_result.json"
	if ! python3 "${HEAL_PY}" bind-report "${BIND_ARGS[@]}" > "${BIND_RESULT_FILE}" 2>/dev/null; then
		_report_auth_reject "$(jq -r '.reason // "binding_failed"' "${BIND_RESULT_FILE}" 2>/dev/null | tr -cd 'a-z0-9_' | head -c 60 || echo binding_failed)"
	fi
	# The fetched issue / PR replaces the report's title, URL and body excerpt.
	if ! jq --slurpfile bind "${BIND_RESULT_FILE}" '.run_refs = $bind[0].run_refs | . + ($bind[0].overrides // {})' "${PAYLOAD_FILE}" > "${PAYLOAD_FILE}.tmp" \
		|| ! mv "${PAYLOAD_FILE}.tmp" "${PAYLOAD_FILE}"; then
		_report_auth_reject "binding_failed"
	fi
	ISSUE_TITLE="$(_pf '.issue_title // ""')"
	ISSUE_URL="$(_pf '.issue_url // ""')"
	log "report_auth=${REPORT_AUTH} reason=bound source=${SOURCE_REPO} kind=${SOURCE_KIND} issue=${ISSUE_NUMBER:-none} runs_kept=$(jq -r '.run_refs | length' "${BIND_RESULT_FILE}") runs_dropped=$(jq -r '.dropped | length' "${BIND_RESULT_FILE}")"
	if [ "${REPORT_AUTH}" = "absent" ]; then
		# DEBUG: the report is processed normally and the daily wrapper sync
		# (update_workflows.yml) brings the consumer's wrappers up to date.
		tg_send_msg "Workflow failure heal accepted an unauthenticated report from ${SOURCE_REPO} after binding checks; sync its @stable workflow wrappers so reports carry an identity."$'\n'"Run: ${RUN_URL}" "DEBUG" >/dev/null 2>&1 || true
	fi
else
	log "report_auth=event reason=workflow_run_event source=${SOURCE_REPO} kind=${SOURCE_KIND}"
fi

log "received source=${SOURCE_REPO} kind=${SOURCE_KIND} issue=${ISSUE_NUMBER:-none} label=${LABEL:-none} workflow=${PAYLOAD_WORKFLOW_NAME:-none}"

# --- Shared intake helpers ---------------------------------------------------
# Defined here, ahead of their first caller: the synced_security_finding branch
# below runs them before the linear path that also uses them.

# The ai:workflow-heal issues of one repository (any state), one record per
# issue tagged with its repository, for the dedup / lineage / budget decision.
# `labels` (names only, #11428) comes from the same paginated response, so the
# occurrence path can tell whether a heal issue already has ai:priority
# without another per-issue read (§14).
_heal_fetch_issue_list()
{
	local list_repo="$1" list_out="$2"
	gh_retry gh api --method GET --paginate "repos/${list_repo}/issues" -F state=all -F labels="${HEAL_LABEL}" -F per_page=100 \
		--jq '.[] | {number, state, state_reason, title, body: (.body // ""), author: (.user.login // ""), created_at, closed_at, html_url, pull_request: (.pull_request != null), labels: [(.labels // [])[] | .name? // empty]}' 2>/dev/null \
		| jq -s --arg repository "${list_repo}" 'map(. + {repository: $repository})' > "${list_out}" 2>/dev/null
}

# Login of the account this intake posts comments as (the GH_TOKEN account).
# An earlier /user result of this run is reused (PROVENANCE_LOGIN,
# PHASE_COMMENT_AUTHOR, HEAL_TRUSTED_AUTHOR); otherwise one /user read, kept
# for the rest of the run. Sets HEAL_OCCURRENCE_LOGIN (empty when it cannot be
# read); called directly, not in `$(...)`, so the value is kept.
HEAL_OCCURRENCE_LOGIN=""
_heal_occurrence_login()
{
	if [ -z "${HEAL_OCCURRENCE_LOGIN}" ]; then
		HEAL_OCCURRENCE_LOGIN="${PROVENANCE_LOGIN:-${PHASE_COMMENT_AUTHOR:-${HEAL_TRUSTED_AUTHOR:-}}}"
	fi
	if [ -z "${HEAL_OCCURRENCE_LOGIN}" ]; then
		HEAL_OCCURRENCE_LOGIN="$(gh_retry gh api --method GET user --jq '.login // empty' 2>/dev/null || true)"
	fi
	return 0
}

# --- Held heal issues and dropped reports (#11463) ---------------------------
# _heal_annotate_budget_holds <issues_file>
#   Marks the open heal issues whose plan approval is held (the WIP-cap hold
#   `<!-- ai:pipeline-wip-cap-hold:v1 -->` or the counterfactual hold
#   `ai:heal-counterfactual-hold:v1`, posted by a trusted author after the
#   newest trusted plan comment and not followed by a trusted `/approved`) with
#   `budget_hold: {kind, since}` (workflow_failure_heal.py budget-hold-annotate).
#   The budget then leaves an issue held for STALE_HOLD_HOURS out of the
#   max-open count; the hard cap MAX_OPEN_HARD still counts it.
#   §14 audit: the REST heal-issue list (_heal_fetch_issue_list) carries no
#   comments and the intake keeps no comment snapshot of the open heal issues,
#   so this adds ONE aliased GraphQL read per repository in the list (at most
#   HEAL_BUDGET_HOLD_MAX_ISSUES issues, newest 40 comments each), and only when
#   the open count has reached MAX_OPEN: below it the soft cap cannot refuse
#   (or, once, for a report refused below it, see HEAL_BUDGET_HOLDS_READ_FOR).
#   Read-only, one attempt, called directly (as the stale-target sweep does):
#   `gh api graphql` exits non-zero on a response with `errors`, which is not
#   used anyway. Fails open: any failure leaves the file unchanged and the
#   budget counts exactly as before (`budget_holds outcome=read_failed`).
HEAL_BUDGET_HOLD_MAX_ISSUES=50
# Issues file the hold read last ran for. _heal_trace_dropped_report forces the
# read (second argument `force`) for a refusal below MAX_OPEN
# (max_issues_per_day), so its "oldest held" target tier still sees the holds.
HEAL_BUDGET_HOLDS_READ_FOR=""
_heal_annotate_budget_holds()
{
	local bh_issues="$1" bh_force="${2:-}" bh_dir="${RUNTIME_DIR}/budget_holds" bh_open=0 bh_repo="" bh_number="" bh_count=0 bh_seq=0
	local bh_query="" bh_resp="" bh_out="" bh_stats="" bh_held=0 bh_read_ok=""
	local -a bh_repos=() bh_numbers=()
	bh_open="$(jq -r '[.[] | select(type == "object" and (.pull_request != true) and (((.state // "") | ascii_downcase) == "open"))] | length' "${bh_issues}" 2>/dev/null || echo 0)"
	[[ "${bh_open}" =~ ^[0-9]+$ ]] || bh_open=0
	if [ "${bh_open}" -lt "${MAX_OPEN}" ] && [ "${bh_force}" != "force" ]; then
		return 0
	fi
	HEAL_BUDGET_HOLDS_READ_FOR="${bh_issues}"
	if ! mkdir -p "${bh_dir}" 2>/dev/null; then
		log "budget_holds outcome=skipped reason=workspace_failed repo=none held=0"
		return 0
	fi
	mapfile -t bh_repos < <(jq -r '[.[] | select(type == "object") | (.repository // empty) | strings] | unique | .[]' "${bh_issues}" 2>/dev/null || true)
	for bh_repo in "${bh_repos[@]}"; do
		[[ "${bh_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || continue
		bh_seq=$((bh_seq + 1))
		mapfile -t bh_numbers < <(jq -r --arg repo "${bh_repo}" '[.[] | select(type == "object" and (.repository // "") == $repo and (.pull_request != true)
			and (((.state // "") | ascii_downcase) == "open")
			and any((.labels // [])[]?; (if type == "object" then (.name // "") else . end) == "ai:awaiting-approval")) | .number | tostring] | .[]' "${bh_issues}" 2>/dev/null || true)
		bh_query="${bh_dir}/query_${bh_seq}.graphql"
		bh_count=0
		{
			printf '%s' 'query HealBudgetHolds($owner: String!, $name: String!) { repository(owner: $owner, name: $name) {'
			for bh_number in "${bh_numbers[@]}"; do
				[[ "${bh_number}" =~ ^[1-9][0-9]{0,9}$ ]] || continue
				[ "${bh_count}" -lt "${HEAL_BUDGET_HOLD_MAX_ISSUES}" ] || break
				bh_count=$((bh_count + 1))
				printf ' i%s: issue(number: %s) { comments(last: 40) { nodes { databaseId createdAt body authorAssociation author { __typename login } } } }' "${bh_number}" "${bh_number}"
			done
			printf '%s\n' ' } }'
		} > "${bh_query}"
		if [ "${bh_count}" -eq 0 ]; then
			log "budget_holds outcome=skipped reason=none_awaiting_approval repo=${bh_repo} held=0"
			continue
		fi
		_heal_occurrence_login
		bh_resp="${bh_dir}/response_${bh_seq}.json"
		bh_out="${bh_dir}/issues_${bh_seq}.json"
		bh_stats="${bh_dir}/stats_${bh_seq}.json"
		# gh-loop-ok: one batched read per repository in the heal list (the intake repo and at most the source repo)
		gh api graphql -F query=@"${bh_query}" -f owner="${bh_repo%%/*}" -f name="${bh_repo#*/}" > "${bh_resp}" 2>/dev/null || true
		# Slurped: jq 1.6 `-e` exits 0 on an empty file, and a body written twice is refused.
		if ! jq -s -e 'length == 1 and (.[0].data | type == "object")' "${bh_resp}" >/dev/null 2>&1; then
			log "budget_holds outcome=read_failed reason=graphql_failed repo=${bh_repo} held=0"
			continue
		fi
		if ! python3 "${HEAL_PY}" budget-hold-annotate --issues-json "${bh_issues}" --graphql-json "${bh_resp}" --repo "${bh_repo}" \
			--pipeline-login "${HEAL_OCCURRENCE_LOGIN}" > "${bh_out}" 2> "${bh_stats}" \
			|| ! jq -e 'type == "array"' "${bh_out}" >/dev/null 2>&1; then
			log "budget_holds outcome=read_failed reason=helper_failed repo=${bh_repo} held=0"
			continue
		fi
		bh_read_ok="$(tail -n 1 "${bh_stats}" 2>/dev/null | jq -r '.read_ok // false' 2>/dev/null || echo false)"
		bh_held="$(tail -n 1 "${bh_stats}" 2>/dev/null | jq -r '.held // 0' 2>/dev/null || echo 0)"
		[[ "${bh_held}" =~ ^[0-9]+$ ]] || bh_held=0
		if [ "${bh_read_ok}" != "true" ]; then
			log "budget_holds outcome=read_failed reason=response_invalid repo=${bh_repo} held=0"
			continue
		fi
		cat "${bh_out}" > "${bh_issues}"
		log "budget_holds outcome=ok repo=${bh_repo} held=${bh_held} queried=${bh_count}"
	done
	return 0
}

# _heal_trace_dropped_report <issues_file> <decision_file> <key> <workflow_path> <workflow_name> <source_label>
#   A report the budget refused (`budget_exhausted`, any reason) leaves one
#   comment on an open heal issue (workflow_failure_heal.py
#   dropped-report-target: same workflow, else the oldest held issue, else the
#   oldest open heal issue), so it is never only in Telegram. The comment
#   carries `<!-- ai:heal-dropped-report:v1 key=<key> -->`; a trusted comment
#   that already has it (a retried run) means no second post.
#   §14 audit: only refused reports pay for this, one paginated comments GET on
#   the target (no earlier read of that issue's comments exists in the intake)
#   and one write: a PATCH appending to the newest dropped-report comment this
#   account wrote there (one comment per target, so the plan comment stays in
#   the hold read's window), else a POST; plus the forced hold read above when
#   it has not run for this issues file. A failed read still posts (`dedup=unverified`: a trace beats
#   a possible duplicate). Always returns 0; logs
#   `dropped_report outcome=posted|duplicate|no_target|failed`.
_heal_trace_dropped_report()
{
	local dr_issues="$1" dr_decision="$2" dr_key="$3" dr_path="$4" dr_name="$5" dr_label="$6"
	local dr_dir="${RUNTIME_DIR}/dropped_report" dr_target="" dr_issue="" dr_repo="" dr_match="" dr_reason="" dr_comments="" dr_body=""
	local dr_dedup="checked" dr_safe_label="" dr_edit_id="" dr_combined=""
	dr_reason="$(jq -r '.reason // "unknown"' "${dr_decision}" 2>/dev/null | tr -cd 'a-z_' | head -c 40 || true)"
	[ -n "${dr_reason}" ] || dr_reason="unknown"
	dr_safe_label="$(printf '%s' "${dr_label:-unknown}" | tr -c 'A-Za-z0-9_.:/#-' '_' | head -c 160)"
	dr_key="$(printf '%s' "${dr_key}" | tr -cd 'A-Za-z0-9_.:/#-' | head -c 200)"
	[ -n "${dr_key}" ] || dr_key="unknown"
	mkdir -p "${dr_dir}" 2>/dev/null || true
	if [ "${HEAL_BUDGET_HOLDS_READ_FOR}" != "${dr_issues}" ]; then
		_heal_annotate_budget_holds "${dr_issues}" force || true
	fi
	dr_target="$(python3 "${HEAL_PY}" dropped-report-target --issues-json "${dr_issues}" --workflow-path "${dr_path}" --workflow-name "${dr_name}" 2>/dev/null || true)"
	dr_issue="$(jq -r '.issue // "" | tostring' <<< "${dr_target}" 2>/dev/null || true)"
	dr_repo="$(jq -r '.repo // ""' <<< "${dr_target}" 2>/dev/null || true)"
	dr_match="$(jq -r '.match // "no_target"' <<< "${dr_target}" 2>/dev/null | tr -cd 'a-z_' | head -c 20 || true)"
	[ -n "${dr_repo}" ] || dr_repo="${SELF_REPO}"
	if ! [[ "${dr_issue}" =~ ^[1-9][0-9]{0,9}$ ]] || ! [[ "${dr_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]]; then
		log "dropped_report outcome=no_target issue=none repo=none match=${dr_match:-no_target} reason=${dr_reason} source=${dr_safe_label}"
		return 0
	fi
	_heal_occurrence_login
	dr_comments="${dr_dir}/comments_${dr_issue}.jsonl"
	if gh_retry gh api --method GET --paginate "repos/${dr_repo}/issues/${dr_issue}/comments" -F per_page=100 \
		--jq '.[] | {id, author: (.user.login // ""), author_association, body: (.body // "")}' > "${dr_comments}" 2>/dev/null; then
		if jq -s -e --arg marker "<!-- ${HEAL_DROPPED_REPORT_MARKER_TAG} key=${dr_key} " --arg login "${HEAL_OCCURRENCE_LOGIN}" \
			'any(.[]; type == "object"
				and ((.author // "") as $a | (($login != "" and $a == $login) or ($a | endswith("[bot]")) or ((.author_association // "") | IN("OWNER", "MEMBER", "COLLABORATOR"))))
				and ((.body // "") | contains($marker)))' "${dr_comments}" >/dev/null 2>&1; then
			log "dropped_report outcome=duplicate issue=${dr_issue} repo=${dr_repo} match=${dr_match} reason=${dr_reason} source=${dr_safe_label}"
			return 0
		fi
		# One dropped-report comment per target: append to the newest one this
		# account wrote, so a refusal streak does not push the plan comment out
		# of the hold read's comments(last: 40) window.
		dr_edit_id="$(jq -s -r --arg tag "<!-- ${HEAL_DROPPED_REPORT_MARKER_TAG} key=" --arg login "${HEAL_OCCURRENCE_LOGIN}" \
			'[.[] | select(type == "object" and $login != "" and (.author // "") == $login and (.id | type) == "number"
				and ((.body // "") | contains($tag)) and ((.body // "") | length) < 50000)] | last | .id // empty' "${dr_comments}" 2>/dev/null || true)"
		[[ "${dr_edit_id}" =~ ^[1-9][0-9]{0,19}$ ]] || dr_edit_id=""
	else
		dr_dedup="unverified"
	fi
	dr_body="${dr_dir}/comment_${dr_issue}.md"
	if ! python3 "${HEAL_PY}" compose-dropped-report --payload-json "${PAYLOAD_FILE:-}" --key "${dr_key}" --reason "${dr_reason}" \
		--source-label "${dr_label}" --workflow-name "${dr_name}" --fingerprint "${FP:-}" --decision-json "${dr_decision}" \
		--intake-run-url "${RUN_URL}" > "${dr_body}" 2>/dev/null || [ ! -s "${dr_body}" ]; then
		log "warn dropped_report outcome=failed issue=${dr_issue} repo=${dr_repo} match=${dr_match} reason=${dr_reason} source=${dr_safe_label} detail=compose_failed"
		return 0
	fi
	if [ -n "${dr_edit_id}" ]; then
		dr_combined="${dr_dir}/comment_${dr_issue}_combined.md"
		# A failed append (read, size cap or PATCH) falls back to a new comment.
		if jq -s -r --argjson id "${dr_edit_id}" '[.[] | select(type == "object" and .id == $id)] | last | .body // empty' "${dr_comments}" > "${dr_combined}" 2>/dev/null \
			&& [ -s "${dr_combined}" ] && printf '\n---\n\n' >> "${dr_combined}" && cat "${dr_body}" >> "${dr_combined}" \
			&& [ "$(wc -c < "${dr_combined}")" -le 60000 ] \
			&& gh_retry gh api --method PATCH "repos/${dr_repo}/issues/comments/${dr_edit_id}" -F body=@"${dr_combined}" >/dev/null 2>&1; then
			log "dropped_report outcome=posted issue=${dr_issue} repo=${dr_repo} match=${dr_match} reason=${dr_reason} source=${dr_safe_label} dedup=${dr_dedup} mode=appended comment=${dr_edit_id}"
			return 0
		fi
	fi
	if gh_retry gh api "repos/${dr_repo}/issues/${dr_issue}/comments" -F body=@"${dr_body}" >/dev/null 2>&1; then
		log "dropped_report outcome=posted issue=${dr_issue} repo=${dr_repo} match=${dr_match} reason=${dr_reason} source=${dr_safe_label} dedup=${dr_dedup}"
	else
		log "warn dropped_report outcome=failed issue=${dr_issue} repo=${dr_repo} match=${dr_match} reason=${dr_reason} source=${dr_safe_label} detail=post_failed"
	fi
	return 0
}
HEAL_DROPPED_REPORT_MARKER_TAG="ai:heal-dropped-report:v1"

# Record one repeat report on an existing heal issue.
#   _heal_record_occurrence <repo> <issue> <occurrence file> [<comments json>]
# With HEAL_OCCURRENCE_IN_PLACE_ENABLED on (default) the issue keeps ONE
# occurrence comment: the newest counter comment this account wrote is edited
# to carry the new count and the newest reports (workflow_failure_heal.py
# merge-occurrence); the first repeat posts that comment. An edit starts no
# `issue_comment` wrapper run (they trigger on `created`), where every new
# comment started four (#9200: 271 occurrence comments in two days).
# The poller's stale auto-close reads only an issue's newest 20 comments, so a
# counter with HEAL_OCCURRENCE_REPOST_AFTER (15) or more newer comments after
# it is posted again as a new comment and the old one is deleted; the counter
# then stays inside that window.
# §15 audit: the heal issue list carries no comments. A caller that read
# this issue's comments just before (projection `{id, author, created_at,
# body}`) may pass that file as the 4th argument; no caller does today: the
# heal-scope recovery read predates the diagnosis and lacks `created_at`, so
# merging into it would widen the race below and lose `first=`. So this adds
# one paginated comments GET per repeat report, then one PATCH (or the one
# POST there was before, and one DELETE on a re-post). The account login reuses an earlier /user result.
# Fail open: with the switch off, an unknown login, or a failed list or merge,
# the report is posted as its own comment exactly as before; a failed edit
# posts the merged body as a new comment, which the next repeat then edits.
# Not locked: two intakes that handle the same issue at the same moment both
# read count N, and the later write replaces the earlier one, so that report's
# entry and one count are lost. Accepted: the reports are still in each
# intake run's own log, and a lock would cost every repeat a second write.
# Returns the POST / PATCH status; logs `occurrence_update outcome=...`.
# Issue #11705: an optional 5th argument `true` (the heal issue is classified
# inconclusive) stamps the repeat-alert marker into the counter head
# (merge-occurrence --repeat-alert) and sets HEAL_OCCURRENCE_REPEAT_ALERT_PRIOR
# to `true` / `false` (whether a trusted comment already recorded it); every
# fallback path leaves it `unknown`, so the alert fails open.
HEAL_OCCURRENCE_REPOST_AFTER=15
HEAL_OCCURRENCE_REPEAT_ALERT_PRIOR="unknown"
_heal_record_occurrence()
{
	local occ_repo="$1" occ_issue="$2" occ_file="$3" occ_cached_comments="${4:-}" occ_repeat_alert="${5:-false}"
	local occ_comments="${occ_file}.comments.json" occ_merged="${occ_file}.merged.md" occ_meta="" occ_comment_id="" occ_count="" occ_newer="" occ_login=""
	local occ_merge_extra=()
	HEAL_OCCURRENCE_REPEAT_ALERT_PRIOR="unknown"
	[ "${occ_repeat_alert}" != "true" ] || occ_merge_extra=(--repeat-alert)
	if [ "${OCCURRENCE_IN_PLACE_ENABLED}" = "true" ] && [[ "${occ_issue}" =~ ^[0-9]+$ ]]; then
		_heal_occurrence_login
		occ_login="${HEAL_OCCURRENCE_LOGIN}"
	fi
	if [ -z "${occ_login}" ]; then
		[ "${OCCURRENCE_IN_PLACE_ENABLED}" != "true" ] || log "occurrence_update outcome=fallback reason=login_unavailable issue=${occ_issue} repo=${occ_repo}"
		gh_retry gh api "repos/${occ_repo}/issues/${occ_issue}/comments" -F body=@"${occ_file}" >/dev/null 2>&1
		return $?
	fi
	if [ -n "${occ_cached_comments}" ] && jq -e 'type == "array"' "${occ_cached_comments}" >/dev/null 2>&1; then
		occ_comments="${occ_cached_comments}"
	elif ! gh_retry gh api --method GET --paginate "repos/${occ_repo}/issues/${occ_issue}/comments" -F per_page=100 \
		--jq '.[] | {id, author: (.user.login // ""), created_at, body: (.body // "")}' 2>/dev/null | jq -s '.' > "${occ_comments}" 2>/dev/null \
		|| ! jq -e 'type == "array"' "${occ_comments}" >/dev/null 2>&1; then
		occ_comments=""
	fi
	if [ -z "${occ_comments}" ] || ! occ_meta="$(python3 "${HEAL_PY}" merge-occurrence --comments-json "${occ_comments}" --occurrence-file "${occ_file}" \
		--trusted-login "${occ_login}" --body-out "${occ_merged}" "${occ_merge_extra[@]}" 2>/dev/null)"; then
		log "occurrence_update outcome=fallback reason=merge_unavailable issue=${occ_issue} repo=${occ_repo}"
		gh_retry gh api "repos/${occ_repo}/issues/${occ_issue}/comments" -F body=@"${occ_file}" >/dev/null 2>&1
		return $?
	fi
	case "$(jq -r '.repeat_alert_recorded | tostring' <<< "${occ_meta}" 2>/dev/null || true)" in
		true) HEAL_OCCURRENCE_REPEAT_ALERT_PRIOR="true" ;;
		false) HEAL_OCCURRENCE_REPEAT_ALERT_PRIOR="false" ;;
	esac
	occ_comment_id="$(jq -r '.comment_id // empty' <<< "${occ_meta}" 2>/dev/null || true)"
	occ_count="$(jq -r '.count // empty' <<< "${occ_meta}" 2>/dev/null || true)"
	occ_newer="$(jq -r '.newer_comments // 0' <<< "${occ_meta}" 2>/dev/null || echo 0)"
	[[ "${occ_newer}" =~ ^[0-9]+$ ]] || occ_newer=0
	if [[ "${occ_comment_id}" =~ ^[0-9]+$ ]] && [ "${occ_newer}" -lt "${HEAL_OCCURRENCE_REPOST_AFTER}" ]; then
		if gh_retry gh api --method PATCH "repos/${occ_repo}/issues/comments/${occ_comment_id}" -F body=@"${occ_merged}" >/dev/null 2>&1; then
			log "occurrence_update outcome=edited issue=${occ_issue} repo=${occ_repo} comment=${occ_comment_id} count=${occ_count:-unknown}"
			return 0
		fi
		log "occurrence_update outcome=fallback reason=edit_failed issue=${occ_issue} repo=${occ_repo} comment=${occ_comment_id}"
		occ_comment_id=""
	fi
	if gh_retry gh api "repos/${occ_repo}/issues/${occ_issue}/comments" -F body=@"${occ_merged}" >/dev/null 2>&1; then
		if [[ "${occ_comment_id}" =~ ^[0-9]+$ ]]; then
			# Re-post: the buried counter is replaced by the one just posted.
			gh_retry gh api --method DELETE "repos/${occ_repo}/issues/comments/${occ_comment_id}" >/dev/null 2>&1 \
				|| log "warn occurrence_old_counter_delete_failed issue=${occ_issue} repo=${occ_repo} comment=${occ_comment_id}"
			log "occurrence_update outcome=reposted issue=${occ_issue} repo=${occ_repo} replaced=${occ_comment_id} newer_comments=${occ_newer} count=${occ_count:-unknown}"
		else
			log "occurrence_update outcome=created issue=${occ_issue} repo=${occ_repo} count=${occ_count:-unknown}"
		fi
		return 0
	fi
	# Issue #11705: no write landed, so this report recorded no marker; report a
	# not-yet-recorded prior state as unreadable (`unknown`, the alert fails
	# open) rather than the pre-write `false`, which would log `marker=recorded`.
	# A `true` read from a trusted counter comment stays `true`: that marker is
	# still on the issue, so the alert was already sent (no second ERROR).
	[ "${HEAL_OCCURRENCE_REPEAT_ALERT_PRIOR}" = "true" ] || HEAL_OCCURRENCE_REPEAT_ALERT_PRIOR="unknown"
	return 1
}

# --- Repeat on an inconclusive heal issue (#11705) ---------------------------
# On 2026-12-22 a failure workflow heal classified `inconclusive` (#11688) was
# reported again and every layer alerted at DEBUG, each relying on another to
# page. A repeat report on a heal issue whose intake-recorded classification is
# `inconclusive` now sends ONE ERROR alert per heal issue; every other repeat
# keeps DEBUG. "Sent" is the repeat-alert marker in the occurrence comment the
# same report writes (merge-occurrence --repeat-alert, or the marker line before
# the duplicate-issue gate's occurrence marker), so it costs no extra write.
# The classification comes from the heal issue list this run already fetched
# (ISSUES_FILE): no API call. An unreadable marker sends the alert (fail open).
# release_blocker repeats keep their WARNING and throttle and never come here.
#   _heal_repeat_alert_prepare <repo> <issue>
# Sets HEAL_REPEAT_ALERT_ELIGIBLE (true only for an inconclusive listed heal
# issue) and HEAL_REPEAT_ALERT_FIRST_ITEM (its `<repo>#<n>` source, or empty).
# HEAL_REPEAT_ALERT_SKIP_REASON (reset here) names why a caller turned an
# eligible issue off (`same_run`: a gate re-run of the same run); the DEBUG
# log uses it instead of `not_inconclusive`.
HEAL_REPEAT_ALERT_ELIGIBLE="false"
HEAL_REPEAT_ALERT_FIRST_ITEM=""
HEAL_REPEAT_ALERT_SKIP_REASON=""
_heal_repeat_alert_prepare()
{
	local ra_repo="$1" ra_issue="$2" ra_entry="${RUNTIME_DIR}/repeat_alert_issue.json" ra_context=""
	HEAL_REPEAT_ALERT_ELIGIBLE="false"
	HEAL_REPEAT_ALERT_FIRST_ITEM=""
	HEAL_REPEAT_ALERT_SKIP_REASON=""
	[[ "${ra_issue}" =~ ^[1-9][0-9]{0,19}$ ]] || return 0
	{ [ -n "${ISSUES_FILE:-}" ] && [ -s "${ISSUES_FILE}" ]; } || return 0
	jq -e --argjson n "${ra_issue}" --arg r "${ra_repo,,}" \
		'[.[] | select(.number == $n and ((.repository // "") | ascii_downcase) == $r and (.pull_request != true))] | first | objects' \
		"${ISSUES_FILE}" > "${ra_entry}" 2>/dev/null || return 0
	ra_context="$(python3 "${HEAL_PY}" repeat-alert-context --issue-json "${ra_entry}" 2>/dev/null)" || return 0
	[ "$(jq -r '.classification // ""' <<< "${ra_context}" 2>/dev/null || true)" = "inconclusive" ] || return 0
	HEAL_REPEAT_ALERT_ELIGIBLE="true"
	HEAL_REPEAT_ALERT_FIRST_ITEM="$(jq -r '.first_item // ""' <<< "${ra_context}" 2>/dev/null | tr -cd 'A-Za-z0-9_./#-' || true)"
	return 0
}

#   _heal_repeat_alert_send <repo> <issue> <issue url> <prior: true|false|unknown> <debug text>
# Eligible and no marker recorded before (`false`, or `unknown` when it could
# not be read): one ERROR alert naming the workflow, the failure reason, the
# affected items, the heal issue and the failed run. Otherwise the unchanged
# DEBUG text. Logs `repeat_inconclusive_alert ...`; delivery is judged by the
# message id tg_send_msg prints. An undelivered ERROR is not retried: the marker
# was already written with the occurrence (plan D5).
_heal_repeat_alert_send()
{
	local ra_repo="$1" ra_issue="$2" ra_issue_url="$3" ra_prior="$4" ra_debug_text="$5"
	local ra_failed_run="" ra_items="" ra_msg_id="" ra_delivered="false" ra_marker="unreadable" ra_text=""
	if [ "${HEAL_REPEAT_ALERT_ELIGIBLE}" != "true" ] || [ "${ra_prior}" = "true" ]; then
		if [ "${HEAL_REPEAT_ALERT_ELIGIBLE}" = "true" ]; then
			log "repeat_inconclusive_alert issue=${ra_issue} repo=${ra_repo} level=DEBUG reason=already_sent"
		else
			log "repeat_inconclusive_alert issue=${ra_issue} repo=${ra_repo} level=DEBUG reason=${HEAL_REPEAT_ALERT_SKIP_REASON:-not_inconclusive}"
		fi
		tg_send_msg "${ra_debug_text}" "DEBUG" >/dev/null 2>&1 || true
		return 0
	fi
	[ "${ra_prior}" != "false" ] || ra_marker="recorded"
	ra_failed_run="$(jq -r '(.run_refs // [])[0].url // ""' "${PAYLOAD_FILE}" 2>/dev/null || true)"
	[[ "${ra_failed_run}" =~ ^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/actions/runs/[0-9]+(/attempts/[0-9]+)?$ ]] || ra_failed_run="none"
	ra_items="${HEAL_REPEAT_ALERT_FIRST_ITEM}"
	if [ -z "${ra_items}" ]; then
		ra_items="${SOURCE_LABEL}"
	elif [ "${ra_items,,}" != "${SOURCE_LABEL,,}" ]; then
		ra_items="${ra_items}, ${SOURCE_LABEL}"
	fi
	ra_text="Workflow failure heal: a failure the diagnosis could not explain (inconclusive) was reported again; a human should look at this."
	ra_text+=$'\n'"Workflow: ${FIRST_WORKFLOW_NAME:-unknown}"
	ra_text+=$'\n'"Reason: ${FAILURE_REASON:-unknown}"
	ra_text+=$'\n'"Affected: ${ra_items}"
	ra_text+=$'\n'"Heal issue: ${ra_issue_url:-${ra_repo}#${ra_issue}}"
	ra_text+=$'\n'"Failed run: ${ra_failed_run}"
	ra_text+=$'\n'"Run: ${RUN_URL}"
	ra_msg_id="$(tg_send_msg "${ra_text}" "ERROR" 2>/dev/null || true)"
	[ -z "${ra_msg_id}" ] || ra_delivered="true"
	log "repeat_inconclusive_alert issue=${ra_issue} repo=${ra_repo} level=ERROR marker=${ra_marker} delivered=${ra_delivered}"
	return 0
}

# HEAL_INTAKE_SCOPE_GUARD_ENABLED (#6871): on when unset, empty or "true"
# (any letter case); any other value is off.
_heal_intake_scope_guard_is_on()
{
	[ "${SCOPE_GUARD_ENABLED,,}" = "true" ]
}

_git_fetch_diagnosis_ref()
{
	local diagnosis_ref="$1"
	local diagnosis_auth_header=""
	if [ -n "${GH_TOKEN:-}" ]; then
		diagnosis_auth_header="AUTHORIZATION: basic $(printf 'x-access-token:%s' "${GH_TOKEN}" | base64 | tr -d '\n')"
		GIT_CONFIG_COUNT=1 \
			GIT_CONFIG_KEY_0="http.https://github.com/.extraheader" \
			GIT_CONFIG_VALUE_0="${diagnosis_auth_header}" \
			git fetch --quiet --depth 1 origin "${diagnosis_ref}" >/dev/null 2>&1
	else
		git fetch --quiet --depth 1 origin "${diagnosis_ref}" >/dev/null 2>&1
	fi
}


# A report that claimed no run (a label-only report, an engine_fallback report
# whose reporter_run is missing or did not verify) has no verified run to bound
# a heal scope with, so its scope can never resolve.
# Refusing it is expected, not an intake defect: skip with a log line and
# exit 0 instead of a CRITICAL alert and a failed run. A report that claimed
# runs keeps the CRITICAL refusal, because there an unresolved scope is a fault.
# The raw report is checked too: validate-payload drops malformed or foreign
# refs, and a report whose claimed runs were all dropped is a fault, not a
# run-less report. A heal-scope recovery replacement keeps its documented
# CRITICAL refusal (#7323). A missing jq or unreadable payload prints
# "unknown", which is not "0", so the report keeps the refusal (fail closed).
# A synced_security_finding report carries no run_refs by design but has a
# verified reporter run, so an unverified scope there is a fault: it must not
# exit the whole intake in the middle of its fingerprint-group loop. The same
# holds for an engine_fallback report whose reporter_run verified
# (ENGINE_REPORTER_RUN_REF, set before the scope inputs are frozen), and for a
# release_blocker report whose reporter_run verified (RELEASE_BLOCKER_REPORTER_RUN_REF).
_heal_report_claimed_no_runs()
{
	[ "${SOURCE_KIND:-}" != "synced_security_finding" ] \
		&& [ "${SOURCE_KIND:-}" != "synced_check_failure" ] \
		&& [ -z "${ENGINE_REPORTER_RUN_REF:-}" ] \
		&& [ -z "${RELEASE_BLOCKER_REPORTER_RUN_REF:-}" ] \
		&& [ -z "${ALERT_TRIAGE_SCOPE_PATH:-}" ] \
		&& [ -z "${PIPELINE_STALL_SCOPE_RUN_REF:-}" ] \
		&& [ "${HEAL_SCOPE_RECOVERY_ACTIVE:-}" != "true" ] \
		&& [ "$(jq -r '(.run_refs // []) | if type == "array" then length else -1 end' "${PAYLOAD_FILE}" 2>/dev/null || echo unknown)" = "0" ] \
		&& [ "$(jq -r '(.run_refs // []) | if type == "array" then length else -1 end' "${PAYLOAD_RAW_FILE}" 2>/dev/null || echo unknown)" = "0" ]
}

_heal_skip_scope_unavailable()
{
	VALIDATION_ROUTE_SKIP_REASON="scope_unavailable_no_runs"
	log "skip reason=scope_unavailable_no_runs stage=$1 fp=${FP} classification=${CLASSIFICATION} source=${SOURCE_LABEL}"
	if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
		echo "Workflow failure heal filed no issue for ${SOURCE_LABEL}: the report names no failed run, so no heal scope can be set." >> "${GITHUB_STEP_SUMMARY}" 2>/dev/null || true
	fi
	exit 0
}

# Gate in front of the only heal issue-create call (#6871). With
# HEAL_INTAKE_SCOPE_GUARD_ENABLED off it ends the intake with
# exit 0 before the issue-create writes, so no heal issue, target-repo label,
# outcome comment or "created" alert happens (the ai:workflow-heal /
# ai:workflow-heal-escalated labels in SELF_REPO are still ensured earlier,
# as for every report). With it on it re-verifies the composed body's
# ai:workflow-heal-scope:v1 marker through the same `heal-scope verify` the
# implement preflight uses (author / label / edit checks are satisfied
# synthetically: the issue does not exist yet, so only the marker shape is
# checked) and refuses creation, fail closed, on anything but `verified`.
# Heal-scope recovery (#7323): while a recovery replacement is being created
# (HEAL_SCOPE_RECOVERY_ACTIVE=true, set only by _heal_scope_recovery_evaluate)
# the guard-off branch does not exit; it runs the same verify check, so the
# replacement is filed only with a verified scope marker. Every other intake
# path with the guard off still ends with exit 0.
_heal_intake_scope_guard_permits_create()
{
	local scope_guard_repo="$1" scope_guard_body_file="$2" scope_guard_labels="$3" scope_guard_target_branch="${4:-}"
	local scope_guard_input="${RUNTIME_DIR}/scope_guard_input.json" scope_guard_status=""
	if ! _heal_intake_scope_guard_is_on && [ "${HEAL_SCOPE_RECOVERY_ACTIVE}" = "true" ]; then
		log "scope_guard outcome=recovery_only repo=${scope_guard_repo} issue=${HEAL_SCOPE_RECOVERY_ISSUE} fp=${FP} source=${SOURCE_LABEL}"
	elif ! _heal_intake_scope_guard_is_on; then
		VALIDATION_ROUTE_SKIP_REASON="scope_guard_disabled"
		log "skip reason=scope_guard_disabled repo=${scope_guard_repo} labels=${scope_guard_labels} target_branch=${scope_guard_target_branch:-default} target_branch_source=${TARGET_BRANCH_SOURCE:-none} classification=${CLASSIFICATION} fp=${FP} source=${SOURCE_LABEL}"
		if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
			echo "Workflow failure heal composed a heal issue for ${SOURCE_LABEL} but did not create it: HEAL_INTAKE_SCOPE_GUARD_ENABLED is off." >> "${GITHUB_STEP_SUMMARY}" 2>/dev/null || true
		fi
		exit 0
	fi
	if [ ! -s "${scope_guard_body_file}" ]; then
		# Name the cause: a missing/empty composed body is not a marker problem.
		scope_guard_status="body_missing"
	# `$lbl`, not `$label`: jq 1.6 rejects the keyword `label` as a variable
	# name (a compile error that read as status=unavailable and refused every
	# create); jq 1.7+ accepts both, so the input JSON is unchanged.
	elif jq -n --rawfile body "${scope_guard_body_file}" --arg lbl "${HEAL_LABEL}" \
		'{body: $body, author_login: "heal-intake-precreate", pipeline_login: "heal-intake-precreate", labels: [$lbl], last_edited_at: null}' \
		> "${scope_guard_input}" 2>/dev/null; then
		scope_guard_status="$(PYTHONDONTWRITEBYTECODE=1 python3 "${HEAL_PY}" heal-scope verify --input-json "${scope_guard_input}" 2>/dev/null \
			| jq -r '.status // empty' 2>/dev/null || true)"
	fi
	rm -f "${scope_guard_input}"
	if [ "${scope_guard_status}" = "verified" ]; then
		log "scope_guard outcome=verified repo=${scope_guard_repo} fp=${FP} source=${SOURCE_LABEL}"
		return 0
	fi
	if _heal_report_claimed_no_runs; then
		_heal_skip_scope_unavailable scope_guard
	fi
	scope_guard_status="$(printf '%s' "${scope_guard_status:-unavailable}" | tr -cd 'a-z_' | head -c 40)"
	[ -n "${scope_guard_status}" ] || scope_guard_status="unavailable"
	echo "::error::WORKFLOW_HEAL error reason=scope_marker_unverified status=${scope_guard_status} repo=${scope_guard_repo} fp=${FP} source=${SOURCE_LABEL}" >&2
	VALIDATION_ROUTE_SKIP_REASON="scope_marker_unverified"
	log "error reason=scope_marker_unverified status=${scope_guard_status} repo=${scope_guard_repo} fp=${FP} source=${SOURCE_LABEL}"
	tg_send_msg "Workflow failure heal refused to open an issue in ${scope_guard_repo} for ${SOURCE_LABEL}: the scope marker could not be verified (${scope_guard_status})."$'\n'"Run: ${RUN_URL}" "CRITICAL" >/dev/null 2>&1 || true
	return 1
}

# --- Shared release checks for pointer-only synced reports -------------------
#
# synced_security_finding and synced_check_failure reports name a consumer's
# release SHA (bound to the verified identity above). Writes into <dir>:
# release_compare.json, managed_digests.json, audit_gate_contract.json and
# retired_paths.txt, and sets SYNCED_REPORTER_RUN. Any failure rejects the
# report (_report_auth_reject exits).
_synced_release_prepare()
{
	local sr_dir="$1"
	mkdir -p "${sr_dir}"
	SYNCED_REPORTER_RUN="$(jq -r '.claims.run_id // ""' "${VERIFY_FILE}" 2>/dev/null || echo "")"
	[[ "${SYNCED_REPORTER_RUN}" =~ ^[1-9][0-9]*$ ]] || _report_auth_reject "reporter_run_unbound"

	# The release tree the consumer synced from.
	if ! git cat-file -e "${WRAPPER_SHA}^{commit}" 2>/dev/null; then
		_git_fetch_diagnosis_ref "${WRAPPER_SHA}" || true
	fi
	git cat-file -e "${WRAPPER_SHA}^{commit}" 2>/dev/null || _report_auth_reject "release_unavailable"
	# CLAUDE.md §14 audit: no other intake call proves that the release SHA is
	# on `stable` (a fetch by SHA can return a fork-network commit whose tree
	# would forge the managed-paths list). One call per report, not per finding.
	if ! gh_api_json_to_file "${sr_dir}/release_compare.json" gh api --method GET "repos/${SELF_REPO}/compare/${WRAPPER_SHA}...stable" 2>/dev/null; then
		_report_auth_reject "release_unavailable"
	fi
	jq -e '.status == "ahead" or .status == "identical"' "${sr_dir}/release_compare.json" >/dev/null 2>&1 || _report_auth_reject "release_not_on_stable"
	if ! timeout 120 env -i PATH="${PATH}" HOME="${HOME:-/tmp}" PYTHONDONTWRITEBYTECODE=1 \
		python3 -I -B "$(dirname "${HEAL_PY}")/build_sync_manifest.py" managed-digests --repo-root . --commit "${WRAPPER_SHA}" > "${sr_dir}/managed_digests.json" 2>/dev/null \
		|| ! jq -e 'type == "object" and length > 0' "${sr_dir}/managed_digests.json" >/dev/null 2>&1; then
		_report_auth_reject "release_unavailable"
	fi
	if ! git show "${WRAPPER_SHA}:workflow-templates/audit-gate/contract.json" > "${sr_dir}/audit_gate_contract.json" 2>/dev/null \
		|| ! jq -e 'type == "object"' "${sr_dir}/audit_gate_contract.json" >/dev/null 2>&1; then
		printf '{}' > "${sr_dir}/audit_gate_contract.json"
	fi
	# Retired files are managed paths (the consumer's sync deletes byte-identical
	# copies), but coding-workflows no longer ships them, so a finding on one has
	# no source to fix. Their consumer paths come from the release's own list
	# and from HEAD's (a file retired after the consumer's pin has no source at
	# HEAD either); an absent or unreadable list means no file is retired.
	{ git show "${WRAPPER_SHA}:workflow-templates/retired_files.txt" 2>/dev/null || true
		git show "HEAD:workflow-templates/retired_files.txt" 2>/dev/null || true; } \
		| awk '$1 != "" && substr($1, 1, 1) != "#" { print $1 }' > "${sr_dir}/retired_paths.txt" 2>/dev/null || : > "${sr_dir}/retired_paths.txt"
}

# --- Synced-file security findings (synced_security_finding) ----------------
#
# A consumer security audit reports high / critical findings on files the
# @stable sync manages (docs/plans/synced-file-security-findings-heal-intake-plan.md,
# Phase 1). The report names no run, so no log is read and no diagnosis model
# runs (as for engine_fallback). The release SHA was bound to the verified
# identity above; here it must be on `stable`, and every finding's file must be
# a managed path of that release (build_sync_manifest.py managed-digests, run
# from this trusted checkout on the fetched release tree). Findings are grouped
# by fingerprint (path | category | line bucket) and each group takes the
# existing dedupe / occurrence / budget / open path. Only validated fields
# (file, line, category, severity, confidence, finding id, consumer) are
# published (Q245). Counts in the summary line: findings are findings,
# opened / occurrences / skipped are fingerprint groups.
_synced_security_finding_intake()
{
	local ss_dir="${RUNTIME_DIR}/synced_security"
	local ss_bucket="${HEAL_SYNCED_SECURITY_LINE_BUCKET:-25}"
	local ss_findings=0 ss_opened=0 ss_occurrences=0 ss_skipped=0 ss_failed=0 ss_attention=0
	local ss_reporter_run="" ss_digests="" ss_contract="" ss_groups="" ss_issues=""
	local ss_path_check="" ss_count=0 ss_index=0 ss_links="" ss_action="" ss_reason="" ss_level="DEBUG"
	local ss_group="" ss_decision="" ss_existing="" ss_prior="" ss_gen="" ss_root="" ss_label=""
	local ss_scope="" ss_scope_input="" ss_scope_status="" ss_title="" ss_body="" ss_url="" ss_number=""
	local ss_retired="" ss_group_file="" ss_scope_json="" ss_scope_rc=0
	mkdir -p "${ss_dir}"
	HEAL_SCOPE_RECOVERY_ACTIVE="false"
	CLASSIFICATION="workflow-defect"
	FP="none"
	ss_findings="$(jq -r '.findings | length' "${PAYLOAD_FILE}" 2>/dev/null || echo 0)"
	_synced_release_prepare "${ss_dir}"
	ss_reporter_run="${SYNCED_REPORTER_RUN}"
	ss_digests="${ss_dir}/managed_digests.json"
	ss_contract="${ss_dir}/audit_gate_contract.json"
	ss_retired="${ss_dir}/retired_paths.txt"
	if ! ss_path_check="$(python3 "${HEAL_PY}" synced-security-check-paths --payload-json "${PAYLOAD_FILE}" --managed-digests-json "${ss_digests}" 2>/dev/null)"; then
		ss_reason="$(jq -r '.reason // "unmanaged_path"' <<< "${ss_path_check}" 2>/dev/null | tr -cd 'a-z_' | head -c 40 || true)"
		_report_auth_reject "${ss_reason:-unmanaged_path}"
	fi

	ss_groups="${ss_dir}/groups.json"
	if ! HEAL_SYNCED_SECURITY_LINE_BUCKET="${ss_bucket}" python3 "${HEAL_PY}" synced-security-groups --payload-json "${PAYLOAD_FILE}" \
		--audit-gate-contract-json "${ss_contract}" > "${ss_groups}"; then
		log "error synced_security_groups_failed source=${SOURCE_REPO}"
		exit 1
	fi

	# The issue lives in this repository, so only its heal list is read.
	ss_issues="${ss_dir}/heal_issues.json"
	if ! _heal_fetch_issue_list "${SELF_REPO}" "${ss_issues}"; then
		log "error heal_issue_list_failed"
		tg_send_msg "Workflow failure heal intake could not list ${HEAL_LABEL} issues; synced-file security report from ${SOURCE_REPO} not processed."$'\n'"Run: ${RUN_URL}" "ERROR" >/dev/null 2>&1 || true
		exit 1
	fi
	jq -e 'type == "array"' "${ss_issues}" >/dev/null 2>&1 || printf '[]' > "${ss_issues}"

	ss_count="$(jq -r 'length' "${ss_groups}")"
	ss_index=0
	while [ "${ss_index}" -lt "${ss_count}" ]; do
		ss_group="${ss_dir}/group_${ss_index}.json"
		jq ".[${ss_index}]" "${ss_groups}" > "${ss_group}"
		ss_index=$((ss_index + 1))
		FP="$(jq -r '.fingerprint' "${ss_group}")"
		ss_group_file="$(jq -r '.file // empty' "${ss_group}")"
		if [ -z "${ss_group_file}" ]; then
			log "warn empty_group_file fp=${FP} source=${SOURCE_REPO}"
			ss_skipped=$((ss_skipped + 1))
			continue
		fi
		if [ -s "${ss_retired}" ] && grep -Fxq -- "${ss_group_file}" "${ss_retired}"; then
			# Not an attention case: the consumer's next sync removes the file.
			log "skip reason=retired_file file=${ss_group_file} fp=${FP} source=${SOURCE_REPO}"
			ss_skipped=$((ss_skipped + 1))
			continue
		fi
		ss_decision="${ss_dir}/decision_${ss_index}.json"
		# Held heal issues (#11463): checked before every group, not once before
		# the loop, because issues opened by earlier groups can bring the count to
		# MAX_OPEN; the read then runs once and later groups reuse its annotations.
		[ "${HEAL_BUDGET_HOLDS_READ_FOR}" = "${ss_issues}" ] || _heal_annotate_budget_holds "${ss_issues}" || true
		python3 "${HEAL_PY}" budget --issues-json "${ss_issues}" --fingerprint "${FP}" --preferred-repo "${SELF_REPO}" \
			--max-depth "${MAX_DEPTH}" --max-open "${MAX_OPEN}" --max-per-day "${MAX_PER_DAY}" \
			--max-open-hard "${MAX_OPEN_HARD}" --stale-hold-hours "${STALE_HOLD_HOURS}" > "${ss_decision}" \
			|| { log "error budget_failed fp=${FP} source=${SOURCE_REPO}"; ss_skipped=$((ss_skipped + 1)); ss_failed=1; continue; }
		ss_action="$(jq -r '.action' "${ss_decision}")"
		ss_gen="$(jq -r '.gen // 1' "${ss_decision}")"
		ss_root="$(jq -r '.root // ""' "${ss_decision}")"
		case "${ss_action}" in
			duplicate)
				ss_existing="$(jq -r '.existing_issue // ""' "${ss_decision}")"
				python3 "${HEAL_PY}" compose-synced-security-occurrence --payload-json "${PAYLOAD_FILE}" --group-json "${ss_group}" \
					--intake-run-url "${RUN_URL}" > "${ss_dir}/occurrence_${ss_index}.md" \
					|| { log "error occurrence_compose_failed fp=${FP} source=${SOURCE_REPO}"; ss_skipped=$((ss_skipped + 1)); ss_failed=1; continue; }
				if [[ "${ss_existing}" =~ ^[0-9]+$ ]] && _heal_record_occurrence "${SELF_REPO}" "${ss_existing}" "${ss_dir}/occurrence_${ss_index}.md"; then
					log "duplicate fp=${FP} existing_issue=${ss_existing} occurrence=recorded source=${SOURCE_REPO}"
					ss_occurrences=$((ss_occurrences + 1))
					ss_links="${ss_links}"$'\n'"- occurrence on #${ss_existing}"
				else
					log "warn occurrence_comment_failed fp=${FP} existing_issue=${ss_existing:-none} source=${SOURCE_REPO}"
					ss_skipped=$((ss_skipped + 1))
					# A lost occurrence is not retried, so the summary alert goes out at WARNING.
					ss_attention=1
				fi
				;;
			escalate)
				ss_prior="$(jq -r '.prior_issue // ""' "${ss_decision}")"
				ss_label="none"
				if [[ "${ss_prior}" =~ ^[0-9]+$ ]]; then
					ss_label="applied"
					gh_retry gh issue edit "${ss_prior}" --repo "${SELF_REPO}" --add-label "${ESCALATED_LABEL}" >/dev/null 2>&1 || ss_label="failed"
				fi
				log "escalate reason=lineage_cap fp=${FP} gen=${ss_gen} prior_issue=${ss_prior:-none} label=${ss_label} source=${SOURCE_REPO}"
				ss_skipped=$((ss_skipped + 1))
				ss_attention=1
				;;
			budget_exhausted)
				log "skip reason=budget_exhausted detail=$(jq -r '.reason // "unknown"' "${ss_decision}" | tr -cd 'a-z_') fp=${FP} stale_held=$(jq -r '.stale_held // 0' "${ss_decision}" | tr -cd '0-9') hard=$(jq -r '.max_open_hard // ""' "${ss_decision}" | tr -cd '0-9') source=${SOURCE_REPO}"
				_heal_trace_dropped_report "${ss_issues}" "${ss_decision}" "${SOURCE_REPO}:${ss_reporter_run:-none}:${FP:0:16}" "" "" "${SOURCE_REPO} synced_security_finding" || true
				ss_skipped=$((ss_skipped + 1))
				ss_attention=1
				;;
			open)
				ss_scope="${ss_dir}/scope_marker_${ss_index}.txt"
				ss_scope_input="${ss_dir}/scope_input_${ss_index}.json"
				: > "${ss_scope}"
				jq --arg run "${SOURCE_REPO}:${ss_reporter_run}" \
					'{crash_file: null, workflow_paths: .source_paths, changed_files: [], runs: [$run], failing_tests: {names: [], files: [], pairs: []}}' \
					"${ss_group}" > "${ss_scope_input}"
				python3 "${HEAL_PY}" heal-scope render --input-json "${ss_scope_input}" --checkout . --ref HEAD > "${ss_scope}" 2>/dev/null || : > "${ss_scope}"
				# check-marker prints its JSON and exits non-zero for a non-valid
				# marker, so read .status from the captured output (not a pipeline,
				# whose `|| echo` would append a second value under pipefail).
				ss_scope_json=""
				ss_scope_rc=0
				ss_scope_json="$(python3 "${HEAL_PY}" heal-scope check-marker --marker-file "${ss_scope}" 2>/dev/null)" || ss_scope_rc=$?
				ss_scope_status="$(jq -r '.status // "unknown"' <<< "${ss_scope_json}" 2>/dev/null || echo unknown)"
				[[ "${ss_scope_status}" =~ ^[a-z_]{1,20}$ ]] || ss_scope_status="unknown"
				if [ "${ss_scope_rc}" -ne 0 ] && [ "${ss_scope_status}" = "valid" ]; then
					ss_scope_status="unknown"
				fi
				if [ "${ss_scope_status}" != "valid" ]; then
					log "skip reason=scope_unresolved fp=${FP} status=$(printf '%s' "${ss_scope_status}" | tr -cd 'a-z_' | head -c 20) source=${SOURCE_REPO}"
					ss_skipped=$((ss_skipped + 1))
					ss_attention=1
					continue
				fi
				if ! _heal_intake_scope_guard_is_on; then
					log "skip reason=scope_guard_disabled fp=${FP} source=${SOURCE_REPO}"
					ss_skipped=$((ss_skipped + 1))
					ss_attention=1
					continue
				fi
				ss_title="${ss_dir}/issue_title_${ss_index}.txt"
				ss_body="${ss_dir}/issue_body_${ss_index}.md"
				if ! python3 "${HEAL_PY}" compose-synced-security-issue --payload-json "${PAYLOAD_FILE}" --group-json "${ss_group}" \
					--scope-marker-file "${ss_scope}" --gen "${ss_gen}" --root "${ss_root}" --max-depth "${MAX_DEPTH}" \
					--intake-run-url "${RUN_URL}" --title-out "${ss_title}" --body-out "${ss_body}"; then
					log "error issue_compose_failed fp=${FP} source=${SOURCE_REPO}"
					ss_skipped=$((ss_skipped + 1))
					ss_failed=1
					continue
				fi
				if ! _heal_intake_scope_guard_permits_create "${SELF_REPO}" "${ss_body}" "${HEAL_LABEL}" ""; then
					ss_skipped=$((ss_skipped + 1))
					ss_failed=1
					continue
				fi
				ss_url="$(gh_retry gh issue create --repo "${SELF_REPO}" --title "$(head -1 "${ss_title}")" --body-file "${ss_body}" --label "${HEAL_LABEL}" 2>"${RUNTIME_DIR}/issue_create_error.txt" || echo '')"
				ss_url="${ss_url%%[[:space:]]*}"
				if [ -z "${ss_url}" ]; then
					log "error issue_create_failed fp=${FP} source=${SOURCE_REPO} $(_heal_issue_create_detail "${RUNTIME_DIR}/issue_create_error.txt" "$(head -1 "${ss_title}")" "${ss_body}")"
					ss_skipped=$((ss_skipped + 1))
					ss_failed=1
					continue
				fi
				ss_number=""
				if [[ "${ss_url}" =~ /issues/([1-9][0-9]*)$ ]]; then
					ss_number="${BASH_REMATCH[1]}"
				fi
				log "opened issue=${ss_url} fp=${FP} gen=${ss_gen} source=${SOURCE_REPO}"
				ss_opened=$((ss_opened + 1))
				ss_links="${ss_links}"$'\n'"- opened ${ss_url}"
				# Later groups' dedupe and budgets see the new issue.
				if [ -n "${ss_number}" ]; then
					jq --argjson number "${ss_number}" --rawfile body "${ss_body}" --arg url "${ss_url}" --arg repository "${SELF_REPO}" \
						--arg created "$(date -u +%Y-%m-%dT%H:%M:%SZ)" --arg title "$(head -1 "${ss_title}")" \
						'. + [{number: $number, state: "open", state_reason: null, title: $title, body: $body, author: "", created_at: $created, closed_at: null, html_url: $url, pull_request: false, repository: $repository}]' \
						"${ss_issues}" > "${ss_issues}.tmp" && mv "${ss_issues}.tmp" "${ss_issues}"
				fi
				;;
			*)
				log "error unknown_decision action=$(printf '%s' "${ss_action}" | tr -cd 'a-z_') fp=${FP}"
				ss_skipped=$((ss_skipped + 1))
				ss_failed=1
				;;
		esac
	done

	log "received kind=synced_security_finding findings=${ss_findings} opened=${ss_opened} occurrences=${ss_occurrences} skipped=${ss_skipped}"
	if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
		{
			echo "Workflow failure heal: synced-file security report from \`${SOURCE_REPO}\`: findings=${ss_findings} opened=${ss_opened} occurrences=${ss_occurrences} skipped=${ss_skipped}."
			if [ -n "${ss_links}" ]; then printf '%s\n' "${ss_links}"; fi
		} >> "${GITHUB_STEP_SUMMARY}" 2>/dev/null || true
	fi
	if [ "${ss_attention}" -ne 0 ] || [ "${ss_failed}" -ne 0 ]; then
		ss_level="WARNING"
	fi
	tg_send_msg "Workflow failure heal: synced-file security report from ${SOURCE_REPO}: findings=${ss_findings} opened=${ss_opened} occurrences=${ss_occurrences} skipped=${ss_skipped}.${ss_links}"$'\n'"Run: ${RUN_URL}" "${ss_level}" >/dev/null 2>&1 || true
	[ "${ss_failed}" -eq 0 ]
}

# --- Synced-file check failures (synced_check_failure, issue #8265) ----------
#
# A consumer's check-failure triage traced a failing check to files the
# @stable sync manages and the consumer has not modified. Pointers only (no
# log read, no diagnosis model): the release must be on `stable`, every path a
# managed path of that release. One fingerprint over the sorted paths, so the
# same defect from several PRs or consumers becomes one issue with occurrence
# comments. A path whose template source changed between the release and
# `stable` is skipped: the consumer's next sync brings the change.
_synced_check_failure_intake()
{
	local sc_dir="${RUNTIME_DIR}/synced_check"
	local sc_paths=0 sc_outcome="skipped" sc_reason="" sc_level="DEBUG" sc_link="" sc_check=""
	local sc_sources="" sc_decision="" sc_action="" sc_gen="" sc_root="" sc_existing="" sc_prior="" sc_label=""
	local sc_scope="" sc_scope_input="" sc_scope_json="" sc_scope_rc=0 sc_scope_status="" sc_title="" sc_body="" sc_url=""
	local sc_issues="" sc_files_count="" sc_path=""
	mkdir -p "${sc_dir}"
	HEAL_SCOPE_RECOVERY_ACTIVE="false"
	CLASSIFICATION="workflow-defect"
	FP="none"
	sc_paths="$(jq -r '.paths | length' "${PAYLOAD_FILE}" 2>/dev/null || echo 0)"
	_synced_release_prepare "${sc_dir}"
	if ! sc_check="$(python3 "${HEAL_PY}" synced-check-check-paths --payload-json "${PAYLOAD_FILE}" --managed-digests-json "${sc_dir}/managed_digests.json" 2>/dev/null)"; then
		sc_reason="$(jq -r '.reason // "unmanaged_path"' <<< "${sc_check}" 2>/dev/null | tr -cd 'a-z_' | head -c 40 || true)"
		_report_auth_reject "${sc_reason:-unmanaged_path}"
	fi
	FP="$(python3 "${HEAL_PY}" synced-check-fingerprint --payload-json "${PAYLOAD_FILE}" 2>/dev/null | tr -cd '0-9a-f' | head -c 64)"
	if [ "${#FP}" -ne 64 ]; then
		log "error synced_check_fingerprint_failed source=${SOURCE_REPO}"
		exit 1
	fi
	sc_sources="${sc_dir}/sources.json"
	python3 "${HEAL_PY}" synced-check-sources --payload-json "${PAYLOAD_FILE}" --audit-gate-contract-json "${sc_dir}/audit_gate_contract.json" > "${sc_sources}" 2>/dev/null \
		|| printf '[]' > "${sc_sources}"

	while IFS= read -r sc_path; do
		[ -n "${sc_path}" ] || continue
		if [ -s "${sc_dir}/retired_paths.txt" ] && grep -Fxq -- "${sc_path}" "${sc_dir}/retired_paths.txt"; then
			log "skip reason=retired_file file=${sc_path} fp=${FP} source=${SOURCE_REPO}"
			sc_reason="retired_file"
			break
		fi
	done < <(jq -r '.paths[]' "${PAYLOAD_FILE}")
	if [ -z "${sc_reason}" ]; then
		# The compare response lists at most 300 files; a full page is unknown.
		sc_files_count="$(jq -r '(.files // []) | length' "${sc_dir}/release_compare.json" 2>/dev/null || echo 300)"
		if [[ "${sc_files_count}" =~ ^[0-9]+$ ]] && [ "${sc_files_count}" -lt 300 ] \
			&& jq -e --slurpfile sources "${sc_sources}" '[(.files // [])[] | .filename] as $changed | any($sources[0][]; . as $s | $changed | index($s) != null)' \
				"${sc_dir}/release_compare.json" >/dev/null 2>&1; then
			log "skip reason=release_superseded fp=${FP} source=${SOURCE_REPO}"
			sc_reason="release_superseded"
		fi
	fi

	if [ -z "${sc_reason}" ]; then
		sc_issues="${sc_dir}/heal_issues.json"
		if ! _heal_fetch_issue_list "${SELF_REPO}" "${sc_issues}"; then
			log "error heal_issue_list_failed"
			tg_send_msg "Workflow failure heal intake could not list ${HEAL_LABEL} issues; synced-file check failure from ${SOURCE_REPO} not processed."$'\n'"Run: ${RUN_URL}" "ERROR" >/dev/null 2>&1 || true
			exit 1
		fi
		jq -e 'type == "array"' "${sc_issues}" >/dev/null 2>&1 || printf '[]' > "${sc_issues}"
		_heal_annotate_budget_holds "${sc_issues}" || true
		sc_decision="${sc_dir}/decision.json"
		if ! python3 "${HEAL_PY}" budget --issues-json "${sc_issues}" --fingerprint "${FP}" --preferred-repo "${SELF_REPO}" \
			--max-depth "${MAX_DEPTH}" --max-open "${MAX_OPEN}" --max-per-day "${MAX_PER_DAY}" \
			--max-open-hard "${MAX_OPEN_HARD}" --stale-hold-hours "${STALE_HOLD_HOURS}" > "${sc_decision}"; then
			log "error budget_failed fp=${FP} source=${SOURCE_REPO}"
			exit 1
		fi
		sc_action="$(jq -r '.action' "${sc_decision}")"
		sc_gen="$(jq -r '.gen // 1' "${sc_decision}")"
		sc_root="$(jq -r '.root // ""' "${sc_decision}")"
		case "${sc_action}" in
			duplicate)
				sc_existing="$(jq -r '.existing_issue // ""' "${sc_decision}")"
				if ! python3 "${HEAL_PY}" compose-synced-check-occurrence --payload-json "${PAYLOAD_FILE}" --intake-run-url "${RUN_URL}" > "${sc_dir}/occurrence.md"; then
					log "error occurrence_compose_failed fp=${FP} source=${SOURCE_REPO}"
					exit 1
				fi
				if [[ "${sc_existing}" =~ ^[0-9]+$ ]] && _heal_record_occurrence "${SELF_REPO}" "${sc_existing}" "${sc_dir}/occurrence.md"; then
					log "duplicate fp=${FP} existing_issue=${sc_existing} occurrence=recorded source=${SOURCE_REPO}"
					sc_outcome="occurrence"
					sc_link="occurrence on #${sc_existing}"
				else
					log "warn occurrence_comment_failed fp=${FP} existing_issue=${sc_existing:-none} source=${SOURCE_REPO}"
					sc_reason="occurrence_comment_failed"
					sc_level="WARNING"
				fi
				;;
			escalate)
				sc_prior="$(jq -r '.prior_issue // ""' "${sc_decision}")"
				sc_label="none"
				if [[ "${sc_prior}" =~ ^[0-9]+$ ]]; then
					sc_label="applied"
					gh_retry gh issue edit "${sc_prior}" --repo "${SELF_REPO}" --add-label "${ESCALATED_LABEL}" >/dev/null 2>&1 || sc_label="failed"
				fi
				log "escalate reason=lineage_cap fp=${FP} gen=${sc_gen} prior_issue=${sc_prior:-none} label=${sc_label} source=${SOURCE_REPO}"
				sc_reason="lineage_cap"
				sc_level="WARNING"
				;;
			budget_exhausted)
				log "skip reason=budget_exhausted detail=$(jq -r '.reason // "unknown"' "${sc_decision}" | tr -cd 'a-z_') fp=${FP} stale_held=$(jq -r '.stale_held // 0' "${sc_decision}" | tr -cd '0-9') hard=$(jq -r '.max_open_hard // ""' "${sc_decision}" | tr -cd '0-9') source=${SOURCE_REPO}"
				_heal_trace_dropped_report "${sc_issues}" "${sc_decision}" "${SOURCE_REPO}:${SYNCED_REPORTER_RUN:-none}:${FP:0:16}" "" "" "${SOURCE_REPO} synced_check_failure" || true
				sc_reason="budget_exhausted"
				sc_level="WARNING"
				;;
			open)
				sc_scope="${sc_dir}/scope_marker.txt"
				sc_scope_input="${sc_dir}/scope_input.json"
				: > "${sc_scope}"
				jq -n --arg run "${SOURCE_REPO}:${SYNCED_REPORTER_RUN}" --slurpfile sources "${sc_sources}" \
					'{crash_file: null, workflow_paths: $sources[0], changed_files: [], runs: [$run], failing_tests: {names: [], files: [], pairs: []}}' \
					> "${sc_scope_input}"
				python3 "${HEAL_PY}" heal-scope render --input-json "${sc_scope_input}" --checkout . --ref HEAD > "${sc_scope}" 2>/dev/null || : > "${sc_scope}"
				sc_scope_json=""
				sc_scope_rc=0
				sc_scope_json="$(python3 "${HEAL_PY}" heal-scope check-marker --marker-file "${sc_scope}" 2>/dev/null)" || sc_scope_rc=$?
				sc_scope_status="$(jq -r '.status // "unknown"' <<< "${sc_scope_json}" 2>/dev/null || echo unknown)"
				[[ "${sc_scope_status}" =~ ^[a-z_]{1,20}$ ]] || sc_scope_status="unknown"
				if [ "${sc_scope_rc}" -ne 0 ] && [ "${sc_scope_status}" = "valid" ]; then
					sc_scope_status="unknown"
				fi
				if [ "${sc_scope_status}" != "valid" ]; then
					log "skip reason=scope_unresolved fp=${FP} status=${sc_scope_status} source=${SOURCE_REPO}"
					sc_reason="scope_unresolved"
					sc_level="WARNING"
				elif ! _heal_intake_scope_guard_is_on; then
					log "skip reason=scope_guard_disabled fp=${FP} source=${SOURCE_REPO}"
					sc_reason="scope_guard_disabled"
					sc_level="WARNING"
				else
					sc_title="${sc_dir}/issue_title.txt"
					sc_body="${sc_dir}/issue_body.md"
					if ! python3 "${HEAL_PY}" compose-synced-check-issue --payload-json "${PAYLOAD_FILE}" --scope-marker-file "${sc_scope}" \
						--audit-gate-contract-json "${sc_dir}/audit_gate_contract.json" --gen "${sc_gen}" --root "${sc_root}" \
						--max-depth "${MAX_DEPTH}" --intake-run-url "${RUN_URL}" --title-out "${sc_title}" --body-out "${sc_body}"; then
						log "error issue_compose_failed fp=${FP} source=${SOURCE_REPO}"
						exit 1
					fi
					if ! _heal_intake_scope_guard_permits_create "${SELF_REPO}" "${sc_body}" "${HEAL_LABEL}" ""; then
						exit 1
					fi
					sc_url="$(gh_retry gh issue create --repo "${SELF_REPO}" --title "$(head -1 "${sc_title}")" --body-file "${sc_body}" --label "${HEAL_LABEL}" 2>"${RUNTIME_DIR}/issue_create_error.txt" || echo '')"
					sc_url="${sc_url%%[[:space:]]*}"
					if [ -z "${sc_url}" ]; then
						log "error issue_create_failed fp=${FP} source=${SOURCE_REPO} $(_heal_issue_create_detail "${RUNTIME_DIR}/issue_create_error.txt" "$(head -1 "${sc_title}")" "${sc_body}")"
						exit 1
					fi
					log "opened issue=${sc_url} fp=${FP} gen=${sc_gen} source=${SOURCE_REPO}"
					sc_outcome="opened"
					sc_link="opened ${sc_url}"
				fi
				;;
			*)
				log "error unknown_decision action=$(printf '%s' "${sc_action}" | tr -cd 'a-z_') fp=${FP}"
				exit 1
				;;
		esac
	fi

	log "received kind=synced_check_failure paths=${sc_paths} outcome=${sc_outcome}${sc_reason:+ reason=${sc_reason}} fp=${FP}"
	if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
		echo "Workflow failure heal: synced-file check failure from \`${SOURCE_REPO}\`: paths=${sc_paths} outcome=${sc_outcome}${sc_reason:+ (${sc_reason})}${sc_link:+ - ${sc_link}}." >> "${GITHUB_STEP_SUMMARY}" 2>/dev/null || true
	fi
	tg_send_msg "Workflow failure heal: synced-file check failure from ${SOURCE_REPO}: paths=${sc_paths} outcome=${sc_outcome}${sc_reason:+ (${sc_reason})}${sc_link:+ - ${sc_link}}."$'\n'"Run: ${RUN_URL}" "${sc_level}" >/dev/null 2>&1 || true
	return 0
}

if [ "${SOURCE_KIND}" = "synced_security_finding" ]; then
	# A plain call keeps `set -e` active inside the function; a failed group
	# makes it return 1, which ends the run red.
	_synced_security_finding_intake
	exit 0
fi
if [ "${SOURCE_KIND}" = "synced_check_failure" ]; then
	_synced_check_failure_intake
	exit 0
fi

# --- Provenance (before any log read) --------------------------------------

PENDING_CURRENT_RUN=""
if [[ "${SOURCE_KIND}" == "phase_failure" || "${SOURCE_KIND}" == "autofix_failure" || "${SOURCE_KIND}" == "workflow_run" ]]; then
	PROVENANCE_DIR="${RUNTIME_DIR}/provenance"
	mkdir -p "${PROVENANCE_DIR}"
	PROVENANCE_RUNS="${PROVENANCE_DIR}/runs.json"
	PROVENANCE_COMMENTS=""
	PROVENANCE_RESULT="${PROVENANCE_DIR}/result.json"
	PROVENANCE_LOGIN=""
	printf '{}\n' > "${PROVENANCE_RUNS}"
	# §14 API audit: the existing actions/runs/{id}/jobs call returns no run
	# repository, workflow path, conclusion or PR association, and no issue/PR
	# comments were read here before. At most one /user read, three run GETs,
	# and one paginated comment read; failures reject rather than bypass this gate.
	# The default branch a CI run must come from is read from the intake's own
	# event file (always this repository), so it costs no GitHub call; empty
	# rejects CI runs (fail closed) and leaves release runs unaffected.
	PROVENANCE_DEFAULT_BRANCH="${WORKFLOW_HEAL_DEFAULT_BRANCH:-}"
	if [ -z "${PROVENANCE_DEFAULT_BRANCH}" ] && [ -n "${GITHUB_EVENT_PATH:-}" ] && [ -f "${GITHUB_EVENT_PATH}" ] && [ -r "${GITHUB_EVENT_PATH}" ]; then
		PROVENANCE_DEFAULT_BRANCH="$(jq -r '.repository.default_branch // ""' "${GITHUB_EVENT_PATH}" 2>/dev/null || true)"
	fi
	PROVENANCE_DEFAULT_BRANCH="$(printf '%s' "${PROVENANCE_DEFAULT_BRANCH}" | tr -cd 'A-Za-z0-9._/-' | head -c 255)"
	if [ "${SOURCE_KIND}" = "workflow_run" ] && [ -z "${PROVENANCE_DEFAULT_BRANCH}" ]; then
		# Lets operators tell "default branch unknown" apart from "run not on the
		# default branch"; both still reject CI runs as ci_not_default_branch_push.
		log "provenance_default_branch_unavailable source=${SOURCE_REPO} kind=${SOURCE_KIND} effect=ci_runs_rejected"
	fi
	if [ "${SOURCE_KIND}" != "workflow_run" ]; then
		if [ "${SOURCE_KIND}" != "phase_failure" ] || [ "${SOURCE_REPO,,}" = "${SELF_REPO,,}" ]; then
			PROVENANCE_LOGIN="$(gh_retry gh api --method GET user --jq .login 2>/dev/null || true)"
		fi
		PROVENANCE_COMMENTS="${PROVENANCE_DIR}/comments.json"
		if ! gh_retry gh api --method GET --paginate "repos/${SOURCE_REPO}/issues/${ISSUE_NUMBER}/comments" -F per_page=100 \
			--jq '.[] | {id, body: (.body // ""), user: (.user // {}), author_association: (.author_association // "")}' 2>/dev/null \
			| jq -s '.' > "${PROVENANCE_COMMENTS}" 2>/dev/null \
			|| ! jq -e 'type == "array"' "${PROVENANCE_COMMENTS}" >/dev/null 2>&1; then
			PROVENANCE_COMMENTS=""
		fi
	fi
	while IFS= read -r provenance_run_id; do
		PROVENANCE_RUN_FILE="${PROVENANCE_DIR}/run-${provenance_run_id}.json"
		if gh_api_json_to_file "${PROVENANCE_RUN_FILE}" gh api --method GET "repos/${SOURCE_REPO}/actions/runs/${provenance_run_id}" 2>/dev/null \
			&& jq -e 'type == "object"' "${PROVENANCE_RUN_FILE}" >/dev/null 2>&1; then
			jq --arg id "${provenance_run_id}" --slurpfile run "${PROVENANCE_RUN_FILE}" '. + {($id): $run[0]}' "${PROVENANCE_RUNS}" > "${PROVENANCE_RUNS}.tmp" \
				&& mv "${PROVENANCE_RUNS}.tmp" "${PROVENANCE_RUNS}"
		fi
	done < <(jq -r '.run_refs[].run_id' "${PAYLOAD_FILE}")
	if ! python3 "${HEAL_PY}" verify-run-provenance --payload-json "${PAYLOAD_FILE}" --runs-json "${PROVENANCE_RUNS}" \
		--comments-json "${PROVENANCE_COMMENTS}" --trusted-login "${PROVENANCE_LOGIN}" --self-repo "${SELF_REPO}" \
		--default-branch "${PROVENANCE_DEFAULT_BRANCH}" > "${PROVENANCE_RESULT}" 2>/dev/null \
		|| ! jq -e 'type == "object" and (.status == "ok" or .status == "rejected") and (.run_refs | type == "array") and (.rejections | type == "array")' "${PROVENANCE_RESULT}" >/dev/null 2>&1; then
		printf '{"status":"rejected","reason":"verifier_error","rejections":[]}\n' > "${PROVENANCE_RESULT}"
	fi
	while IFS=$'\t' read -r provenance_run_id provenance_reason; do
		log "provenance_rejected source=${SOURCE_REPO} kind=${SOURCE_KIND} issue=${ISSUE_NUMBER:-none} run_id=${provenance_run_id} reason=${provenance_reason}"
	done < <(jq -r '.rejections[] | [.run_id, .reason] | @tsv' "${PROVENANCE_RESULT}")
	if [ "$(jq -r '.status' "${PROVENANCE_RESULT}")" != "ok" ]; then
		PROVENANCE_REASON="$(jq -r '.reason // "verifier_error"' "${PROVENANCE_RESULT}")"
		log "skip reason=provenance_rejected source=${SOURCE_REPO} kind=${SOURCE_KIND} issue=${ISSUE_NUMBER:-none} detail=${PROVENANCE_REASON}"
		# Expected, correct rejections go out at DEBUG: a CI run that is not a
		# default-branch push (a PR branch), and a cited run that finished
		# without failing (current_run_rejected:not_failed, or no_verified_runs
		# where every rejection is not_failed). Everything else stays WARNING.
		PROVENANCE_ALERT_LEVEL="WARNING"
		if jq -e '(.reason == "current_run_rejected:ci_not_default_branch_push")
			or (.reason == "current_run_rejected:not_failed")
			or (.reason == "no_verified_runs" and (.rejections | length) > 0 and all(.rejections[]; .reason == "not_failed"))' \
			"${PROVENANCE_RESULT}" >/dev/null 2>&1; then
			PROVENANCE_ALERT_LEVEL="DEBUG"
		fi
		log "provenance_rejected_alert level=${PROVENANCE_ALERT_LEVEL} source=${SOURCE_REPO} kind=${SOURCE_KIND} detail=${PROVENANCE_REASON}"
		tg_send_msg "Workflow failure heal rejected run provenance for ${SOURCE_REPO} (${SOURCE_KIND}, issue ${ISSUE_NUMBER:-none}, reason ${PROVENANCE_REASON})."$'\n'"Run: ${RUN_URL}" "${PROVENANCE_ALERT_LEVEL}" >/dev/null 2>&1 || true
		exit 0
	fi
	PENDING_CURRENT_RUN="$(jq -r '.pending_current_run // ""' "${PROVENANCE_RESULT}")"
	if ! jq --slurpfile result "${PROVENANCE_RESULT}" '.run_refs = $result[0].run_refs' "${PAYLOAD_FILE}" > "${PAYLOAD_FILE}.tmp" \
		|| ! mv "${PAYLOAD_FILE}.tmp" "${PAYLOAD_FILE}"; then
		log "skip reason=provenance_rejected source=${SOURCE_REPO} kind=${SOURCE_KIND} issue=${ISSUE_NUMBER:-none} detail=verifier_error"
		exit 0
	fi
	log "provenance_verified source=${SOURCE_REPO} kind=${SOURCE_KIND} issue=${ISSUE_NUMBER:-none} runs=$(jq '.run_refs | length' "${PAYLOAD_FILE}")"
fi

# --- Runtime validation failures: routing marker -----------------------------
#
# A validation_failure report (plan docs/plans/validation-failure-harness-routing-plan.md,
# Phase 1) ends, once its provenance is verified, in exactly one comment on
# the consumer tracking issue whose last line is the routing marker below.
# _validation_route_post writes that comment; _comment_on_source calls it for
# this kind, the duplicate and bounce paths call it directly, and the EXIT
# trap armed below posts `outcome=skipped` for every other exit (budget,
# lineage cap, scope guard, capacity wait, intake error). Nothing is posted
# before provenance is verified: ISSUE_NUMBER is untrusted until then.
VALIDATION_ROUTE_ARMED=false
VALIDATION_ROUTE_POSTED=false
VALIDATION_ROUTE_OUTCOME=""
VALIDATION_ROUTE_ISSUE=""
VALIDATION_ROUTE_SKIP_REASON=""
VALIDATION_ROUTE_RUN_ID=""
VALIDATION_ROUTE_FP=""

# Prints the marker; every field is re-checked here. Returns 1 (nothing
# printed) when the fingerprint or run id is not well formed.
_validation_route_marker()
{
	local marker_outcome="$1" marker_issue="$2" marker_classification="$3"
	if ! [[ "${VALIDATION_ROUTE_FP}" =~ ^[0-9a-f]{64}$ ]] || ! [[ "${VALIDATION_ROUTE_RUN_ID}" =~ ^[1-9][0-9]*$ ]]; then
		return 1
	fi
	case "${marker_outcome}" in
		opened|duplicate|already-fixed|bounced|skipped) ;;
		*) return 1 ;;
	esac
	[[ "${marker_issue}" =~ ^[1-9][0-9]*$ ]] || marker_issue="none"
	[[ "${marker_classification}" =~ ^[a-z-]{1,40}$ ]] || marker_classification="none"
	printf '<!-- workflow-failure-heal:validation-route:v1 fp=%s outcome=%s issue=%s classification=%s run=%s -->\n' \
		"${VALIDATION_ROUTE_FP}" "${marker_outcome}" "${marker_issue}" "${marker_classification}" "${VALIDATION_ROUTE_RUN_ID}"
}

# The outcome of this run: an explicit one, else `opened` once a heal issue
# exists, `already-fixed` for a verified already-fixed verdict, else `skipped`.
_validation_route_outcome()
{
	if [ -n "${VALIDATION_ROUTE_OUTCOME}" ]; then
		printf '%s' "${VALIDATION_ROUTE_OUTCOME}"
	elif [ -n "${NEW_ISSUE_URL:-}" ]; then
		printf 'opened'
	elif [ "${CLASSIFICATION:-}" = "already-fixed" ]; then
		printf 'already-fixed'
	else
		printf 'skipped'
	fi
}

# Posts body_file plus the marker as one comment on the tracking issue. Posts
# at most once per run: POSTED is set before the POST, so a failed POST is not
# retried as a second comment.
_validation_route_post()
{
	local route_body="$1" route_outcome route_issue="" route_classification route_marker route_state="failed"
	if [ "${VALIDATION_ROUTE_POSTED}" = "true" ]; then
		log "warn validation_route_already_posted source=${SOURCE_LABEL}"
		return 0
	fi
	if ! [[ "${ISSUE_NUMBER:-}" =~ ^[1-9][0-9]*$ ]]; then
		log "warn validation_route_issue_invalid source=${SOURCE_LABEL}"
		return 0
	fi
	route_outcome="$(_validation_route_outcome)"
	if [ "${route_outcome}" = "opened" ]; then
		route_issue="${NEW_ISSUE_URL:-}"
		route_issue="${route_issue%%[[:space:]]*}"
		route_issue="${route_issue##*/}"
	elif [ "${route_outcome}" = "duplicate" ]; then
		route_issue="${VALIDATION_ROUTE_ISSUE}"
	fi
	[[ "${route_issue}" =~ ^[1-9][0-9]*$ ]] || route_issue="none"
	route_classification="${CLASSIFICATION:-none}"
	if ! route_marker="$(_validation_route_marker "${route_outcome}" "${route_issue}" "${route_classification}")"; then
		log "warn validation_route_marker_invalid source=${SOURCE_LABEL} outcome=${route_outcome}"
		return 0
	fi
	[[ "${route_classification}" =~ ^[a-z-]{1,40}$ ]] || route_classification="none"
	VALIDATION_ROUTE_POSTED=true
	# The body may quote model-written diagnosis text; drop any line that
	# looks like a routing marker so only the marker appended below remains.
	local route_grep_rc=0
	grep -v 'workflow-failure-heal:validation-route' "${route_body}" > "${route_body}.tmp" 2>/dev/null || route_grep_rc=$?
	# A grep error (rc >= 2) leaves the body unfiltered: post the marker alone.
	if [ "${route_grep_rc}" -le 1 ]; then mv "${route_body}.tmp" "${route_body}"; else rm -f "${route_body}.tmp"; : > "${route_body}"; fi
	{ echo; echo "${route_marker}"; } >> "${route_body}"
	if gh_retry gh api "repos/${SOURCE_REPO}/issues/${ISSUE_NUMBER}/comments" -F body=@"${route_body}" >/dev/null 2>&1; then
		route_state="posted"
	fi
	# The comment is not retried (a lost response could double it); surface a
	# failed post so the missing routing marker is visible in the run.
	[ "${route_state}" = "posted" ] || echo "::warning::WORKFLOW_HEAL validation_route_comment_failed fp=${VALIDATION_ROUTE_FP} source=${SOURCE_LABEL}"
	log "received kind=validation_failure outcome=${route_outcome} fp=${VALIDATION_ROUTE_FP} issue=${route_issue} classification=${route_classification} comment=${route_state} source=${SOURCE_LABEL}"
}

# compose-issue and compose-occurrence re-validate their payload, and a
# validation_failure report carries only VALIDATION_FAILURE_PAYLOAD_KEYS
# (scripts/workflow_failure_heal.py), while PAYLOAD_FILE holds the normalized
# report with the common fields added. Prints the file to compose from: a copy
# of PAYLOAD_FILE limited to those keys for this kind, PAYLOAD_FILE otherwise.
_compose_payload_file()
{
	if [ "${SOURCE_KIND:-}" != "validation_failure" ]; then
		printf '%s' "${PAYLOAD_FILE}"
		return 0
	fi
	local compose_file="${RUNTIME_DIR}/payload_compose.json"
	jq '{schema_version, source_repo, source_kind, issue_number, run_refs, wrapper_sha, validation_stage, validation_reason, validation_signature, failure_reason, failure_streak, workflow_name, reporter_run_url, reported_at, harness_family}
		| with_entries(select(.value != null))' "${PAYLOAD_FILE}" > "${compose_file}" || return 1
	printf '%s' "${compose_file}"
}

# EXIT trap: an exit that posted no routing comment yet posts `skipped`
# (with the reason the exit path recorded) and keeps the exit code.
_validation_route_exit()
{
	local route_rc=$?
	trap - EXIT
	set +e
	if [ "${VALIDATION_ROUTE_ARMED}" = "true" ] && [ "${VALIDATION_ROUTE_POSTED}" != "true" ]; then
		local route_reason="${VALIDATION_ROUTE_SKIP_REASON}"
		if [ -z "${route_reason}" ]; then
			if [ "${route_rc}" -ne 0 ]; then route_reason="intake_error"; else route_reason="unspecified"; fi
		fi
		route_reason="$(printf '%s' "${route_reason}" | tr -cd 'a-z0-9_' | head -c 60)"
		local route_body="${RUNTIME_DIR}/validation_route_comment.md"
		{
			echo "<!-- workflow-failure-heal:outcome -->"
			echo "Workflow failure heal did not file this runtime-validation report (\`${route_reason:-unspecified}\`)."
			echo
			echo "Heal intake run: ${RUN_URL}"
		} > "${route_body}"
		VALIDATION_ROUTE_OUTCOME="skipped"
		_validation_route_post "${route_body}"
	fi
	exit "${route_rc}"
}

# --- Runtime validation failures: provenance (before any log read) ------------
#
# verify-phase-provenance checks a validation_failure report against GitHub's
# own run and jobs: same repository, a dispatched run of the consumer's
# validation wrapper, failed (or still running with a failed job other than
# the reporter), and `[tracking:<issue>]` in its title. No comment is read.
# §15 API audit: claim binding and the generic provenance gate read no run for
# this kind, so this is one run GET and one jobs GET; the log collection
# below reuses both. Every failure rejects the report (fail closed, WARNING).
if [ "${SOURCE_KIND}" = "validation_failure" ]; then
	PROVENANCE_DIR="${RUNTIME_DIR}/provenance"
	mkdir -p "${PROVENANCE_DIR}"
	VALIDATION_RUN_ID="$(_pf '.run_refs[0].run_id // ""')"
	VALIDATION_PROVENANCE_FILE="${RUNTIME_DIR}/validation_provenance.json"
	if ! [[ "${VALIDATION_RUN_ID}" =~ ^[1-9][0-9]*$ ]]; then
		printf '{"verified":false,"reason":"run_id_invalid"}\n' > "${VALIDATION_PROVENANCE_FILE}"
	else
		VALIDATION_RUN_FILE="${PROVENANCE_DIR}/run-${VALIDATION_RUN_ID}.json"
		VALIDATION_JOBS_FILE="${JOBS_DIR}/${VALIDATION_RUN_ID}.json"
		if ! gh_api_json_to_file "${VALIDATION_RUN_FILE}" gh api --method GET "repos/${SOURCE_REPO}/actions/runs/${VALIDATION_RUN_ID}" 2>/dev/null \
			|| ! jq -e 'type == "object"' "${VALIDATION_RUN_FILE}" >/dev/null 2>&1; then
			rm -f "${VALIDATION_RUN_FILE}"
		fi
		if ! gh_api_json_to_file "${VALIDATION_JOBS_FILE}" gh api --method GET "repos/${SOURCE_REPO}/actions/runs/${VALIDATION_RUN_ID}/jobs" -F per_page=100 2>/dev/null \
			|| ! jq -e '.jobs | type == "array"' "${VALIDATION_JOBS_FILE}" >/dev/null 2>&1; then
			rm -f "${VALIDATION_JOBS_FILE}"
		fi
		if ! python3 "${HEAL_PY}" verify-phase-provenance --payload-json "${PAYLOAD_FILE}" \
			--run-json "${VALIDATION_RUN_FILE}" --jobs-json "${VALIDATION_JOBS_FILE}" \
			--comments-json "" --self-repo "${SELF_REPO}" --comment-author "" > "${VALIDATION_PROVENANCE_FILE}" 2>/dev/null \
			|| ! jq -e 'type == "object" and (.verified | type == "boolean") and (.reason | type == "string")' "${VALIDATION_PROVENANCE_FILE}" >/dev/null 2>&1; then
			printf '{"verified":false,"reason":"verifier_error"}\n' > "${VALIDATION_PROVENANCE_FILE}"
		fi
	fi
	if ! jq -e '.verified == true and .reason == "ok"' "${VALIDATION_PROVENANCE_FILE}" >/dev/null 2>&1; then
		VALIDATION_PROVENANCE_REASON="$(jq -r '.reason' "${VALIDATION_PROVENANCE_FILE}" | tr -cd 'a-z0-9_' | head -c 60)"
		log "provenance_rejected source=${SOURCE_REPO} kind=${SOURCE_KIND} issue=${ISSUE_NUMBER:-none} run_id=${VALIDATION_RUN_ID:-none} reason=${VALIDATION_PROVENANCE_REASON}"
		log "skip reason=provenance_rejected source=${SOURCE_REPO} kind=${SOURCE_KIND} issue=${ISSUE_NUMBER:-none} detail=${VALIDATION_PROVENANCE_REASON}"
		tg_send_msg "Workflow failure heal rejected run provenance for ${SOURCE_REPO} (${SOURCE_KIND}, issue ${ISSUE_NUMBER:-none}, reason ${VALIDATION_PROVENANCE_REASON})."$'\n'"Run: ${RUN_URL}" "WARNING" >/dev/null 2>&1 || true
		exit 0
	fi
	# The reporter dispatches from the validate run itself, so the run is
	# normally still in progress; verify-run below accepts only this run so.
	if [ "$(jq -r '.status // ""' "${VALIDATION_RUN_FILE}")" != "completed" ]; then
		PENDING_CURRENT_RUN="${VALIDATION_RUN_ID}"
	fi
	log "provenance_verified source=${SOURCE_REPO} kind=${SOURCE_KIND} issue=${ISSUE_NUMBER:-none} runs=1"
	# The fingerprint comes from validated payload fields only (no log), so it
	# is known before any exit the trap may report.
	VALIDATION_SIGNATURE_FILE="${RUNTIME_DIR}/validation_signature.txt"
	_pf '.validation_signature // ""' > "${VALIDATION_SIGNATURE_FILE}"
	VALIDATION_ROUTE_FP="$(python3 "${HEAL_PY}" validation-failure-fingerprint --stage "$(_pf '.validation_stage // ""')" \
		--reason "$(_pf '.validation_reason // ""')" --signature-file "${VALIDATION_SIGNATURE_FILE}" --source-repo "${SOURCE_REPO}" 2>/dev/null || true)"
	[[ "${VALIDATION_ROUTE_FP}" =~ ^[0-9a-f]{64}$ ]] || { log "warn validation_fingerprint_helper_failed source=${SOURCE_LABEL}"; VALIDATION_ROUTE_FP=""; }
	VALIDATION_ROUTE_RUN_ID="${VALIDATION_RUN_ID}"
	VALIDATION_ROUTE_ARMED=true
	trap '_validation_route_exit' EXIT
fi

# --- Non-retryable review/autofix failures (after provenance) --------------
#
# A verified autofix_failure whose reason is in NON_RETRYABLE_FAILURE_REASONS
# (scripts/workflow_failure_heal.py; directly, or as the repeated reason of an
# identical_failure_cap report, read from the trusted account's own failure
# markers) cannot be fixed by another run or by a heal issue: the resolver
# sandbox refuses host-executed paths by design (#6750 / PR #6535). Post one
# diagnosis on the PR (marker ai:workflow-heal-non-retryable:v1, keyed on
# pr / head / reason), label it ai:needs-human, send a WARNING, and stop.
# §14 API audit: reuses the comment snapshot and login the provenance gate
# already read; no new GET. A duplicate report makes no API call unless the
# PR read by claim binding lacks ai:needs-human (one label add).
# Fail open: a helper error falls through to the existing heal path (or, for
# a deferred host-only report, to the #6745 skip right after this block).
# _non_retryable_route_apply: the PR-side handling of a routed report (the
# diagnosis comment, ai:needs-human, the WARNING; pr/head/reason dedup).
# Returns 0 when the report was handled (the caller stops), 1 when it does not
# route. Reads the helper result in NON_RETRYABLE_FILE.
NON_RETRYABLE_RECOVERY_DEFERRED=false
NON_RETRYABLE_RECOVERY_DONE=false
_non_retryable_route_apply()
{
	[ -s "${NON_RETRYABLE_FILE:-}" ] || return 1
	[ "$(jq -r '.route' "${NON_RETRYABLE_FILE}" 2>/dev/null || echo false)" = "true" ] || return 1
	NON_RETRYABLE_REASON="$(jq -r '.reason' "${NON_RETRYABLE_FILE}")"
	NON_RETRYABLE_SUFFIX="$(jq -r '.suffix' "${NON_RETRYABLE_FILE}")"
	NON_RETRYABLE_PATH_COUNT="$(jq -r '.paths | length' "${NON_RETRYABLE_FILE}")"
	NON_RETRYABLE_PATHS="$(jq -r '.paths | join(", ")' "${NON_RETRYABLE_FILE}")"
	if [ "${NON_RETRYABLE_REASON}" = "conflict_resolver_sandbox_support_missing" ]; then
		NON_RETRYABLE_ACTION="workflow support lacks the conflict resolver's sandbox files; a maintainer must fix workflow support (or merge the conflict by hand)"
	elif [ "${NON_RETRYABLE_REASON}" = "review_editor_sandbox_path_excluded" ]; then
		NON_RETRYABLE_ACTION="the fix needs a path the review editor sandbox does not admit; make that change by hand"
	elif [ -n "${NON_RETRYABLE_PATHS}" ]; then
		NON_RETRYABLE_ACTION="${NON_RETRYABLE_PATHS} need a manual merge"
	else
		NON_RETRYABLE_ACTION="the conflicted path(s) need a manual merge"
	fi
	if [ "$(jq -r '.already_diagnosed' "${NON_RETRYABLE_FILE}")" = "true" ]; then
		# The diagnosis is already posted. Re-add ai:needs-human only when
		# the PR read by claim binding shows it missing (a failed label
		# write earlier); otherwise this costs no API call.
		NON_RETRYABLE_DUP_LABEL="present"
		if [ -f "${BIND_PULL_FILE:-}" ] && jq -e '.labels | type == "array"' "${BIND_PULL_FILE}" >/dev/null 2>&1 \
			&& ! jq -e '[.labels[]? | if type == "object" then .name else . end] | index("ai:needs-human") != null' "${BIND_PULL_FILE}" >/dev/null 2>&1; then
			ensure_label_exists "ai:needs-human" "${SOURCE_REPO}" || true
			if gh_retry gh issue edit "${ISSUE_NUMBER}" --repo "${SOURCE_REPO}" --add-label "ai:needs-human" >/dev/null 2>&1; then
				NON_RETRYABLE_DUP_LABEL="reapplied"
			else
				NON_RETRYABLE_DUP_LABEL="failed"
			fi
		fi
		log "skip reason=non_retryable_${NON_RETRYABLE_SUFFIX} outcome=duplicate source=${SOURCE_LABEL} pr=${ISSUE_NUMBER} head=${HEAD_SHA} label=${NON_RETRYABLE_DUP_LABEL}"
		return 0
	fi
	NON_RETRYABLE_COMMENT_FILE="${RUNTIME_DIR}/non_retryable_comment.md"
	jq -r '.comment' "${NON_RETRYABLE_FILE}" > "${NON_RETRYABLE_COMMENT_FILE}"
	# The comment goes first: its marker is what stops the label event
	# below from producing another heal report.
	if ! gh_retry gh api "repos/${SOURCE_REPO}/issues/${ISSUE_NUMBER}/comments" -F body=@"${NON_RETRYABLE_COMMENT_FILE}" >/dev/null 2>&1; then
		log "error non_retryable_comment_failed source=${SOURCE_LABEL} pr=${ISSUE_NUMBER} head=${HEAD_SHA} reason=${NON_RETRYABLE_REASON}"
		tg_send_msg "Workflow failure heal could not post the non-retryable diagnosis (${NON_RETRYABLE_REASON}) on ${SOURCE_LABEL}; no heal issue was opened and the next report retries."$'\n'"Run: ${RUN_URL}" "WARNING" >/dev/null 2>&1 || true
		return 0
	fi
	ensure_label_exists "ai:needs-human" "${SOURCE_REPO}" || true
	NON_RETRYABLE_LABEL_STATUS="ai:needs-human applied"
	NON_RETRYABLE_LABEL_TOKEN="applied"
	if ! gh_retry gh issue edit "${ISSUE_NUMBER}" --repo "${SOURCE_REPO}" --add-label "ai:needs-human" >/dev/null 2>&1; then
		log "warn non_retryable_label_failed source=${SOURCE_LABEL} pr=${ISSUE_NUMBER}"
		NON_RETRYABLE_LABEL_STATUS="adding ai:needs-human FAILED (the next report for this head retries it)"
		NON_RETRYABLE_LABEL_TOKEN="failed"
	fi
	tg_send_msg "Workflow failure heal: non-retryable review/autofix failure (${NON_RETRYABLE_REASON}) on ${SOURCE_LABEL}: ${NON_RETRYABLE_ACTION}. Diagnosis posted, ${NON_RETRYABLE_LABEL_STATUS}; no heal issue opened."$'\n'"Source: ${ISSUE_URL:-${SOURCE_REPO}}"$'\n'"Run: ${RUN_URL}" "WARNING" >/dev/null 2>&1 || true
	log "skip reason=non_retryable_${NON_RETRYABLE_SUFFIX} outcome=diagnosed source=${SOURCE_LABEL} pr=${ISSUE_NUMBER} head=${HEAD_SHA} paths=${NON_RETRYABLE_PATH_COUNT} label=${NON_RETRYABLE_LABEL_TOKEN}"
	return 0
}

# Q3 (#7333): a verified sandbox report deferred for heal-scope recovery gets
# the unchanged PR-side handling after recovery, on every exit path (the scope
# guard's refusal included); the exit code is kept.
_non_retryable_recovery_deferred_exit()
{
	local deferred_rc=$?
	trap - EXIT
	if [ "${NON_RETRYABLE_RECOVERY_DONE}" != "true" ]; then
		NON_RETRYABLE_RECOVERY_DONE=true
		set +e
		_non_retryable_route_apply || true
	fi
	exit "${deferred_rc}"
}

if [ "${REPORT_AUTH}" = "reconstructed" ]; then
	# A recovery-scan replay is not a new failure report: it must not re-add
	# ai:needs-human to a PR a person has cleared (#7333).
	log "non_retryable outcome=skip reason=reconstructed source=${SOURCE_LABEL}"
elif [ "${SOURCE_KIND}" = "autofix_failure" ] && [ "${NON_RETRYABLE_ROUTING_ENABLED,,}" != "false" ] \
	&& [ -n "${PROVENANCE_COMMENTS:-}" ] && [ -n "${PROVENANCE_LOGIN:-}" ]; then
	NON_RETRYABLE_FILE="${RUNTIME_DIR}/non_retryable_route.json"
	NON_RETRYABLE_ERR_FILE="${RUNTIME_DIR}/non_retryable_route.err"
	if python3 "${HEAL_PY}" non-retryable-route --payload-json "${PAYLOAD_FILE}" --comments-json "${PROVENANCE_COMMENTS}" \
		--trusted-login "${PROVENANCE_LOGIN}" --intake-run-url "${RUN_URL}" > "${NON_RETRYABLE_FILE}" 2> "${NON_RETRYABLE_ERR_FILE}" \
		&& jq -e 'type == "object" and (.route | type == "boolean") and (.already_diagnosed | type == "boolean") and (.comment | type == "string")' "${NON_RETRYABLE_FILE}" >/dev/null 2>&1; then
		NON_RETRYABLE_ROUTE_REASON="$(jq -r 'if .route == true then .reason else "" end' "${NON_RETRYABLE_FILE}")"
		# Gap 2 (#7333): a verified report with one of the two sandbox reasons
		# first gets the heal-scope recovery check (a matching markerless heal
		# issue is replaced); the host-only stop keeps its routing.
		if [ "${REPORT_AUTH}" = "verified" ] && [ "${SCOPE_RECOVERY_ENABLED}" = "true" ] \
			&& { [ "${NON_RETRYABLE_ROUTE_REASON}" = "conflict_resolver_sandbox_path_unsupported" ] \
				|| [ "${NON_RETRYABLE_ROUTE_REASON}" = "conflict_resolver_sandbox_support_missing" ]; }; then
			NON_RETRYABLE_RECOVERY_DEFERRED=true
			trap '_non_retryable_recovery_deferred_exit' EXIT
			log "non_retryable outcome=deferred reason=heal_scope_recovery route_reason=${NON_RETRYABLE_ROUTE_REASON} source=${SOURCE_LABEL} pr=${ISSUE_NUMBER} head=${HEAD_SHA}"
		elif _non_retryable_route_apply; then
			exit 0
		fi
	else
		log "warn non_retryable_route_unavailable source=${SOURCE_LABEL} detail=$(head -c 200 "${NON_RETRYABLE_ERR_FILE}" 2>/dev/null | tr -c 'A-Za-z0-9_.:=-' ' ' | tr -s ' ' || true)"
	fi
fi
if [ "${HOST_ONLY_DEFERRED}" = "true" ]; then
	# Not diagnosed (no trusted comment snapshot or login, a helper error, or a
	# cap report whose trusted markers do not name the host-only reason): keep
	# #6745's outcome, a manual merge and no heal issue.
	log "skip reason=host_only_conflict_manual_merge source=${SOURCE_REPO} kind=${SOURCE_KIND} issue=${ISSUE_NUMBER:-none} stage=after_provenance"
	exit 0
fi

# --- Collect failed jobs + logs --------------------------------------------

SUMMARIES_FILE="${RUNTIME_DIR}/run_summaries.json"
printf '[]' > "${SUMMARIES_FILE}"
LOG_FILES=()
# Job logs actually fetched (placeholders for unreadable logs do not count).
READ_JOB_LOG_COUNT=0
RUN_COUNT=0
# Runs whose every failed job lost its do-runner droplet (DigitalOcean runners
# plan, goal G6); they are left out of the evidence below.
RUNNER_LOST_RUN_COUNT=0
RUNNER_LOST_DIR="${RUNTIME_DIR}/runner-lost"

while IFS=$'\t' read -r run_id run_url; do
	[ -n "${run_id}" ] || continue
	[[ "${run_id}" =~ ^[0-9]+$ ]] || continue
	RUN_COUNT=$((RUN_COUNT + 1))
	if [ "${RUN_COUNT}" -gt "${MAX_RUNS}" ]; then
		break
	fi
	RUN_INFO_FILE="${LOG_DIR}/run-${run_id}-info.json"
	# Reuse the run already read by the provenance gate (§14); only label
	# escalation reports, which skip that gate, read the run here.
	run_info_ready=false
	if [ -n "${PROVENANCE_DIR:-}" ] && [ -s "${PROVENANCE_DIR}/run-${run_id}.json" ] && cp "${PROVENANCE_DIR}/run-${run_id}.json" "${RUN_INFO_FILE}"; then
		run_info_ready=true
	elif gh_api_json_to_file "${RUN_INFO_FILE}" gh api --method GET "repos/${SOURCE_REPO}/actions/runs/${run_id}"; then
		run_info_ready=true
	fi
	verify_pending_args=()
	if [ -n "${PENDING_CURRENT_RUN}" ] && [ "${run_id}" = "${PENDING_CURRENT_RUN}" ]; then
		verify_pending_args=(--allow-pending)
	fi
	# A review dispatched for the PR runs on the default branch, so its head is
	# not the PR head; verify-run binds it by its `[pr:N]` title instead.
	verify_pr_args=()
	if [ "${SOURCE_KIND}" = autofix_failure ] && [[ "${ISSUE_NUMBER}" =~ ^[1-9][0-9]*$ ]]; then
		verify_pr_args=(--pr-number "${ISSUE_NUMBER}")
	fi
	# A self-dispatched review_autofix.yml run has no `[pr:N]` title either; the
	# provenance gate binds it by a trusted failure marker that names this run
	# and the PR head (marker_head_run_ids).
	if [ "${SOURCE_KIND}" = autofix_failure ] && [ -s "${PROVENANCE_RESULT:-}" ] \
		&& jq -e --arg id "${run_id}" '(.marker_head_run_ids // []) | index($id) != null' "${PROVENANCE_RESULT}" >/dev/null 2>&1; then
		verify_pr_args+=(--marker-head-bound)
	fi
	if [ "${run_info_ready}" != true ] \
		|| ! python3 "${HEAL_PY}" verify-run --run-json "${RUN_INFO_FILE}" --repo "${SOURCE_REPO}" --target-repo "${SELF_REPO}" --kind "${SOURCE_KIND}" "${verify_pending_args[@]}" "${verify_pr_args[@]}" \
			--head-sha "$({ [ "${SOURCE_KIND}" = autofix_failure ] || [ "${SOURCE_KIND}" = workflow_run ]; } && printf '%s' "${HEAD_SHA}" || true)" > "${RUN_INFO_FILE}.verified" 2> "${RUN_INFO_FILE}.verify_error" \
		|| ! jq -e --argjson id "${run_id}" '.run_id == $id' "${RUN_INFO_FILE}.verified" >/dev/null; then
		log "run_ref_rejected run=${run_id} reason=unverified detail=$(tail -n 1 "${RUN_INFO_FILE}.verify_error" 2>/dev/null | head -c 120 | tr -d '\r\n' | tr -c 'A-Za-z0-9_.:-' '_' || true)"
		continue
	fi
	JOBS_FILE="${LOG_DIR}/run-${run_id}-jobs.json"
	if [ -s "${JOBS_DIR}/${run_id}.json" ]; then
		# Already read (and bound) above.
		cp "${JOBS_DIR}/${run_id}.json" "${JOBS_FILE}"
	elif ! gh_api_json_to_file "${JOBS_FILE}" gh api --method GET "repos/${SOURCE_REPO}/actions/runs/${run_id}/jobs" -F per_page=100; then
		log "warn jobs_fetch_failed source=${SOURCE_REPO} run=${run_id}"
		if { [ "${SOURCE_KIND}" = "phase_failure" ] || [ "${SOURCE_KIND}" = "validation_failure" ]; } && [ "${RUN_COUNT}" -eq 1 ]; then
			log "provenance_rejected source=${SOURCE_REPO} kind=${SOURCE_KIND} issue=${ISSUE_NUMBER:-none} run_id=${run_id} reason=current_run_jobs_unavailable"
			VALIDATION_ROUTE_SKIP_REASON="current_run_jobs_unavailable"
			log "skip reason=provenance_rejected source=${SOURCE_REPO} kind=${SOURCE_KIND} issue=${ISSUE_NUMBER:-none} detail=current_run_jobs_unavailable"
			exit 0
		fi
		continue
	fi
	if ! jq -e '.jobs | type == "array"' "${JOBS_FILE}" >/dev/null 2>&1; then
		log "warn jobs_fetch_invalid source=${SOURCE_REPO} run=${run_id}"
		if { [ "${SOURCE_KIND}" = "phase_failure" ] || [ "${SOURCE_KIND}" = "validation_failure" ]; } && [ "${RUN_COUNT}" -eq 1 ]; then
			log "provenance_rejected source=${SOURCE_REPO} kind=${SOURCE_KIND} issue=${ISSUE_NUMBER:-none} run_id=${run_id} reason=current_run_jobs_unavailable"
			VALIDATION_ROUTE_SKIP_REASON="current_run_jobs_unavailable"
			log "skip reason=provenance_rejected source=${SOURCE_REPO} kind=${SOURCE_KIND} issue=${ISSUE_NUMBER:-none} detail=current_run_jobs_unavailable"
			exit 0
		fi
		continue
	fi
	if { [ "${SOURCE_KIND}" = "phase_failure" ] || [ "${SOURCE_KIND}" = "validation_failure" ]; } && [ "${RUN_COUNT}" -eq 1 ] \
		&& ! jq -e 'any(.jobs[]; (.conclusion == "failure" or .conclusion == "timed_out")
			and (.name | type == "string") and .name != "heal-report"
			and (.name | endswith("/ heal-report") | not))' "${JOBS_FILE}" >/dev/null 2>&1; then
		log "provenance_rejected source=${SOURCE_REPO} kind=${SOURCE_KIND} issue=${ISSUE_NUMBER:-none} run_id=${run_id} reason=current_run_no_failed_job"
		VALIDATION_ROUTE_SKIP_REASON="current_run_no_failed_job"
		log "skip reason=provenance_rejected source=${SOURCE_REPO} kind=${SOURCE_KIND} issue=${ISSUE_NUMBER:-none} detail=current_run_no_failed_job"
		exit 0
	fi
	# Lost DigitalOcean runner (docs/plans/digitalocean-runners-for-consumer-pipelines-plan.md,
	# goal G6): when every failed job of this run ran on a do-runner droplet and
	# GitHub annotated it as a lost runner, the runner scaler re-runs the job, so
	# this run is no code evidence. CLAUDE.md §15 audit: the jobs response above
	# carries labels but no annotations, and no earlier intake call reads check-run
	# annotations, so one annotations read per candidate job is added, at most
	# RUNNER_LOST_MAX_JOBS (10) per run and only for runs whose every failed job
	# ran on do-runner (none for a consumer that never set PIPELINE_RUNS_ON). Any
	# read failure leaves that job without evidence, so the run is reported as
	# before (fail-open towards filing).
	# Only a first attempt is checked: the scaler re-runs a lost job once, so a
	# re-run that lost its droplet again (a job that kills its runner) is reported.
	runner_lost_job_ids=""
	if [ "$(jq -r '.run_attempt // 1' "${RUN_INFO_FILE}" 2>/dev/null || echo 1)" = "1" ]; then
		runner_lost_job_ids="$(python3 "${HEAL_PY}" runner-lost-candidates --jobs-json "${JOBS_FILE}" 2>/dev/null || true)"
	fi
	if [ -n "${runner_lost_job_ids}" ]; then
		run_lost_dir="${RUNNER_LOST_DIR}/run-${run_id}"
		mkdir -p "${run_lost_dir}"
		while IFS= read -r lost_job_id; do
			[[ "${lost_job_id}" =~ ^[0-9]+$ ]] || continue
			# One attempt per read, so the bound above is a request count: a failed
			# read already reports the run. An Actions job's check-run id is its job
			# id; runner-lost-candidates drops a job whose check_run_url says otherwise.
			GH_RETRY_MAX_ATTEMPTS=1 gh_api_json_to_file "${run_lost_dir}/${lost_job_id}.json" gh api --method GET "repos/${SOURCE_REPO}/check-runs/${lost_job_id}/annotations" -F per_page=100 2>/dev/null \
				|| rm -f "${run_lost_dir}/${lost_job_id}.json"
		done <<< "${runner_lost_job_ids}"
		if [ "$(python3 "${HEAL_PY}" runner-lost --jobs-json "${JOBS_FILE}" --annotations-dir "${run_lost_dir}" 2>/dev/null || echo false)" = "true" ]; then
			RUNNER_LOST_RUN_COUNT=$((RUNNER_LOST_RUN_COUNT + 1))
			log "runner_lost outcome=skipped run=${run_id} source=${SOURCE_REPO}"
			continue
		fi
		log "runner_lost outcome=not_runner_lost run=${run_id} source=${SOURCE_REPO}"
	fi
	SELECTED_JOBS_FILE="${LOG_DIR}/run-${run_id}-selected.json"
	python3 "${HEAL_PY}" select-evidence-jobs --jobs-json "${JOBS_FILE}" --kind "${SOURCE_KIND}" --limit "${MAX_FAILED_JOBS}" > "${SELECTED_JOBS_FILE}"
	JOB_COUNT=0
	while IFS=$'\t' read -r job_id job_name workflow_name failing_step selection; do
		[ -n "${job_id}" ] || continue
		[[ "${job_id}" =~ ^[0-9]+$ ]] || continue
		JOB_COUNT=$((JOB_COUNT + 1))
		if [ "${JOB_COUNT}" -gt "${MAX_FAILED_JOBS}" ]; then
			break
		fi
		RAW_LOG="${LOG_DIR}/run-${run_id}-job-${job_id}.raw"
		FILTERED_LOG="${LOG_DIR}/run-${run_id}-job-${job_id}.txt"
		job_last_snapshot=""
		# Job logs carry ANSI colour codes; without --allow-escape-sequences gh
		# refuses the body ("the response contains terminal escape sequences")
		# even when stdout is a file, and every job read as "(job log
		# unavailable)": no error signature, no downstream-gate dedup.
		# gh_retry buffers stdout in an unredacted temp file. Fetch directly:
		# the pipe redacts bytes before the first filesystem write.
		if gh api --allow-escape-sequences "repos/${SOURCE_REPO}/actions/jobs/${job_id}/logs" 2>/dev/null \
			| python3 "${HEAL_PY}" redact-stream > "${RAW_LOG}" && [ -s "${RAW_LOG}" ]; then
			if ! python3 "${HEAL_PY}" filter-log --log-file "${RAW_LOG}" --max-lines "${LOG_TAIL_LINES}" --max-bytes "${MAX_LOG_BYTES}" > "${FILTERED_LOG}"; then
				log "warn job_log_filter_failed source=${SOURCE_REPO} run=${run_id} job=${job_id}"
				: > "${FILTERED_LOG}"
			else
				# A log whose filtering failed was emptied above and is not readable evidence.
				READ_JOB_LOG_COUNT=$((READ_JOB_LOG_COUNT + 1))
			fi
			# Issue #10037: the marker must start a log line (after the runner
			# timestamp) and the failing step must be a gate watch step (every
			# step of test-and-mark-stable.yml that runs
			# dispatch_and_watch_workflow_run.sh, plus Phase 4 and the alt-model
			# wait (dispatch_and_watch_workflow_run.sh --alt-model-runner-wait); exact names), so
			# text echoed from a model or an issue cannot suppress a report.
			# The watch step must also be the job's only failed step (read from
			# the run's jobs file already on disk): a real failure in a later
			# always() step of the same job (soft-error analyser, cleanup) is
			# filed as before. An unreadable jobs file never matches (fail closed).
			if [ "${SOURCE_KIND}" = "workflow_run" ] \
				&& grep -qE '^[^ ]+ RELEASE_GATE_RUNNER_WAIT outcome=(cancel_requested|stop_failed) ' "${RAW_LOG}" 2>/dev/null \
				&& [ "$(jq -r --arg jid "${job_id}" --arg step "${failing_step}" '[.jobs[]? | select((.id | tostring) == $jid) | .steps[]? | select(.conclusion == "failure" or .conclusion == "timed_out") | (.name // "")] | if length == 1 and .[0] == $step then "only" else "other" end' "${JOBS_FILE}" 2>/dev/null || echo other)" = "only" ]; then
				case "${failing_step}" in
					"Phase 4: Wait for review & autofix to complete"|"Dispatch & watch — "*|"Dispatch internal-orchestrate.yml with multi-issue project"|"Dispatch internal-validate.yml standalone"|"Wait for clarify→plan→implement (alt-model)")
						HEAL_RUNNER_WAIT_MATCHED="${HEAL_RUNNER_WAIT_MATCHED} ${run_id}:${job_id}"
						;;
				esac
			fi
			# Issue #11519: the CI gate failed only because the tested commit's
			# CI run was cancelled and stable has since moved on. Same guards as
			# #10037: the marker starts a line (after the runner timestamp), it is
			# the log's only RELEASE_CI_GATE outcome=fail line, the failing step
			# is one of the two CI gate steps (exact names) and is the job's only
			# failed step. Anything else files as before.
			if [ "${SOURCE_KIND}" = "workflow_run" ] \
				&& grep -qE '^[^ ]+ RELEASE_CI_GATE repo=[^ ]+ sha=[^ ]+ outcome=fail reason=ci_cancelled .* superseded=true( |$)' "${RAW_LOG}" 2>/dev/null \
				&& [ "$(grep -E '^[^ ]+ (::error::|##\[error\])?RELEASE_CI_GATE .* outcome=fail ' "${RAW_LOG}" 2>/dev/null | grep -cvE ' outcome=fail reason=ci_cancelled .* superseded=true( |$)' || true)" = "0" ] \
				&& [ "$(jq -r --arg jid "${job_id}" --arg step "${failing_step}" '[.jobs[]? | select((.id | tostring) == $jid) | .steps[]? | select(.conclusion == "failure" or .conclusion == "timed_out") | (.name // "")] | if length == 1 and .[0] == $step then "only" else "other" end' "${JOBS_FILE}" 2>/dev/null || echo other)" = "only" ]; then
				# In the release job the earlier "Require successful CI lint check-run"
				# step (STABLE_RELEASE_CI_GATE) fails first on a cancelled CI run, so in
				# practice only the validate job's step matches; the release-job name
				# is a defensive entry and release-job failures still file.
				case "${failing_step}" in
					"Verify CI passed on source branch"|"Require CI / lint success on the tested commit")
						HEAL_CI_SUPERSEDED_MATCHED="${HEAL_CI_SUPERSEDED_MATCHED} ${run_id}:${job_id}"
						;;
				esac
			fi
			# Issue #10495: a job whose log names a lost runner carries the last
			# RUNNER_RESOURCE_SNAPSHOT line (or none) into the heal issue. Read
			# from RAW_LOG (the tail filter can cut it) before it is removed; no
			# API call. Empty for every other job, so their issues are unchanged.
			job_last_snapshot="$(python3 "${HEAL_PY}" runner-resource-snapshot --log-file "${RAW_LOG}" 2>/dev/null || true)"
			if [ -n "${job_last_snapshot}" ]; then
				log "runner_lost_snapshot source=${SOURCE_REPO} run=${run_id} job=${job_id} last_snapshot=${job_last_snapshot}"
			fi
			rm -f "${RAW_LOG}"
			if [ "${SOURCE_KIND}" = "phase_failure" ] && [ "${RUN_COUNT}" -eq 1 ] && [ -s "${FILTERED_LOG}" ]; then
				LOG_FILES+=("${FILTERED_LOG}")
			fi
		else
			log "warn job_log_fetch_failed source=${SOURCE_REPO} run=${run_id} job=${job_id}"
			printf '(job log unavailable)\n' > "${FILTERED_LOG}"
		fi
		if [ "${SOURCE_KIND}" != "phase_failure" ]; then
			LOG_FILES+=("${FILTERED_LOG}")
		fi
		jq --arg run_id "${run_id}" --arg url "${run_url}" --arg job_id "${job_id}" --arg job_name "${job_name}" --arg selection "${selection}" \
			--arg workflow_name "${workflow_name}" --arg failing_step "${failing_step}" --arg log_file "${FILTERED_LOG}" \
			--arg last_snapshot "${job_last_snapshot}" \
			'. + [{run_id: $run_id, url: $url, job_id: $job_id, job_name: $job_name, workflow_name: $workflow_name, failing_step: $failing_step, log_file: $log_file, selection: $selection} + (if $last_snapshot != "" then {last_snapshot: $last_snapshot} else {} end)]' \
			"${SUMMARIES_FILE}" > "${SUMMARIES_FILE}.tmp" && mv "${SUMMARIES_FILE}.tmp" "${SUMMARIES_FILE}"
	done < <(jq -r '.[] | [(.id|tostring), (.name // ""), (.workflow_name // ""), ((.steps // []) | map(select((.conclusion // "") | IN("failure","timed_out","cancelled"))) | first | .name // ""), .selection]
		| map(gsub("[\\t\\n\\r]"; " ")) | @tsv' "${SELECTED_JOBS_FILE}")
done < <(jq -r '.run_refs[] | [.run_id, .url] | @tsv' "${PAYLOAD_FILE}")

# Every examined run lost its do-runner droplet: an
# infrastructure failure the runner scaler handles, not a heal case. A run
# dropped for any other reason (unverified, jobs unreadable) keeps the report
# on the normal path (fail-open towards filing). That includes a claimed run of
# an issue / pull_request report dropped at binding because its jobs could not
# be read (`run_not_in_source_repo`): it never reaches the loop, so it is added
# to the counted total here. The total is deliberately not capped at MAX_RUNS:
# a claimed run past that cap (dropped at binding as `run_not_in_source_repo`
# because binding never read its jobs, or counted by the loop just before its
# `break`) was never examined, so it must keep the total above the lost count
# and the report on the normal path.
RUNNER_LOST_BIND_DROPPED=0
if [ -s "${BIND_RESULT_FILE:-}" ]; then
	RUNNER_LOST_BIND_DROPPED="$(jq '[.dropped[]? | select(.reason == "run_not_in_source_repo")] | length' "${BIND_RESULT_FILE}" 2>/dev/null || echo 1)"
	[[ "${RUNNER_LOST_BIND_DROPPED}" =~ ^[0-9]+$ ]] || RUNNER_LOST_BIND_DROPPED=1
fi
RUNNER_LOST_EXAMINED_RUNS=$((RUN_COUNT + RUNNER_LOST_BIND_DROPPED))
if [ "${RUNNER_LOST_RUN_COUNT}" -gt 0 ] && [ "${RUNNER_LOST_RUN_COUNT}" -eq "${RUNNER_LOST_EXAMINED_RUNS}" ] \
	&& [ "$(jq 'length' "${SUMMARIES_FILE}" 2>/dev/null || echo 0)" = "0" ]; then
	VALIDATION_ROUTE_SKIP_REASON="runner_lost"
	log "skip reason=runner_lost source=${SOURCE_REPO} kind=${SOURCE_KIND} issue=${ISSUE_NUMBER:-none} runs=${RUNNER_LOST_RUN_COUNT}"
	exit 0
fi

if { [ "${SOURCE_KIND}" = "phase_failure" ] || [ "${SOURCE_KIND}" = "validation_failure" ]; } && [ -n "${PENDING_CURRENT_RUN}" ] \
	&& ! jq -e --arg run_id "${PENDING_CURRENT_RUN}" 'any(.[]; .run_id == $run_id)' "${SUMMARIES_FILE}" >/dev/null 2>&1; then
	log "provenance_rejected source=${SOURCE_REPO} kind=${SOURCE_KIND} issue=${ISSUE_NUMBER:-none} run_id=${PENDING_CURRENT_RUN} reason=current_run_no_failed_job"
	VALIDATION_ROUTE_SKIP_REASON="current_run_no_failed_job"
	log "skip reason=provenance_rejected source=${SOURCE_REPO} kind=${SOURCE_KIND} issue=${ISSUE_NUMBER:-none} detail=current_run_no_failed_job"
	exit 0
fi

SUMMARY_COUNT="$(jq 'length' "${SUMMARIES_FILE}")"
FIRST_WORKFLOW_NAME="$(jq -r 'map(select(.workflow_name != "")) | first | .workflow_name // ""' "${SUMMARIES_FILE}")"
FIRST_FAILING_STEP="$(jq -r 'map(select(.failing_step != "")) | first | .failing_step // ""' "${SUMMARIES_FILE}")"
if [ "${SOURCE_KIND}" = "phase_failure" ]; then
	# Earlier streak runs provide diagnostic context, not the current run's identity.
	PHASE_FAILED_RUN_ID="$(jq -r '.run_refs[0].run_id' "${PAYLOAD_FILE}")"
	FIRST_WORKFLOW_NAME="$(jq -r --arg current "${PHASE_FAILED_RUN_ID}" 'map(select(.run_id == $current and .workflow_name != "")) | first | .workflow_name // ""' "${SUMMARIES_FILE}")"
	FIRST_FAILING_STEP="$(jq -r --arg current "${PHASE_FAILED_RUN_ID}" 'map(select(.run_id == $current and .failing_step != "")) | first | .failing_step // ""' "${SUMMARIES_FILE}")"
fi
[ -n "${FIRST_WORKFLOW_NAME}" ] || FIRST_WORKFLOW_NAME="${PAYLOAD_WORKFLOW_NAME}"
if [ -z "${FIRST_WORKFLOW_NAME}" ]; then
	FIRST_WORKFLOW_NAME="label:${LABEL:-unknown}"
fi

if [ "${SOURCE_KIND}" = "phase_failure" ]; then
	PHASE_RUN_ID="$(_pf '.run_refs[0].run_id // ""')"
	PHASE_RUN_FILE="${PROVENANCE_DIR}/run-${PHASE_RUN_ID}.json"
	PHASE_JOBS_FILE="${LOG_DIR}/run-${PHASE_RUN_ID}-jobs.json"
	PHASE_COMMENTS_FILE="${PROVENANCE_COMMENTS}"
	PHASE_PROVENANCE_FILE="${RUNTIME_DIR}/phase_provenance.json"
	# Reuse the run, comment and account snapshots already checked before log reads.
	PHASE_COMMENT_AUTHOR="${PROVENANCE_LOGIN}"
	if ! python3 "${HEAL_PY}" verify-phase-provenance --payload-json "${PAYLOAD_FILE}" \
		--run-json "${PHASE_RUN_FILE}" --jobs-json "${PHASE_JOBS_FILE}" \
		--comments-json "${PHASE_COMMENTS_FILE}" --self-repo "${SELF_REPO}" \
		--comment-author "${PHASE_COMMENT_AUTHOR}" > "${PHASE_PROVENANCE_FILE}" \
		|| ! jq -e 'type == "object" and (.verified | type == "boolean") and (.reason | type == "string")' "${PHASE_PROVENANCE_FILE}" >/dev/null 2>&1; then
		printf '{"verified":false,"reason":"verifier_error"}\n' > "${PHASE_PROVENANCE_FILE}"
	fi
	if ! jq -e '.verified == true and .reason == "ok"' "${PHASE_PROVENANCE_FILE}" >/dev/null 2>&1; then
		PHASE_PROVENANCE_REASON="$(jq -r '.reason' "${PHASE_PROVENANCE_FILE}")"
		log "skip reason=phase_report_unverified detail=${PHASE_PROVENANCE_REASON} outcome=skip source=${SOURCE_REPO} issue=${ISSUE_NUMBER} run=${PHASE_RUN_ID}"
		tg_send_msg "Workflow failure heal intake dropped a phase_failure report for ${SOURCE_REPO}#${ISSUE_NUMBER}: run ${PHASE_RUN_ID} could not be verified (${PHASE_PROVENANCE_REASON})."$'\n'"Run: ${RUN_URL}" "WARNING" >/dev/null 2>&1 || true
		exit 0
	fi
	log "phase_report_verified source=${SOURCE_REPO} issue=${ISSUE_NUMBER} run=${PHASE_RUN_ID}"
fi

# A failed promote / auto-release run whose only failure is "the smoke gate
# failed" duplicates the gate run's own report; the gate run carries the logs.
if [ "${SOURCE_KIND}" = "workflow_run" ] && [ "${#LOG_FILES[@]}" -gt 0 ]; then
	case "${PAYLOAD_WORKFLOW_NAME}" in
		"Promote main to stable"|"Auto release stable")
			if grep -qE 'PROMOTE_CYCLE_FAILED reason=smoke_gate_(failed|timeout)' "${LOG_FILES[@]}" 2>/dev/null; then
				log "skip reason=downstream_gate_failure workflow=${PAYLOAD_WORKFLOW_NAME}"
				exit 0
			fi
			;;
	esac
fi

# A release gate run whose only failed jobs are watch steps that ended as a
# runner wait (issue #10037, G4): the gate tried to stop itself because a
# child run waited for a runner, not because a test failed. Every failed job
# of the current run (same filter as the provenance check) must have been
# read and carry the marker on a watch step; any other mix files as before.
if [ "${SOURCE_KIND}" = "workflow_run" ] && [ -n "${HEAL_RUNNER_WAIT_MATCHED}" ]; then
	case "${PAYLOAD_WORKFLOW_NAME}" in
		"Test & Mark Stable Release"|"Test & Mark Stable Release "*)
			HEAL_RUNNER_WAIT_RUN_ID="$(jq -r '.run_refs[0].run_id // "" | tostring' "${PAYLOAD_FILE}" 2>/dev/null || echo "")"
			HEAL_RUNNER_WAIT_JOBS_FILE="${LOG_DIR}/run-${HEAL_RUNNER_WAIT_RUN_ID}-jobs.json"
			HEAL_RUNNER_WAIT_FAILED_IDS=""
			if [[ "${HEAL_RUNNER_WAIT_RUN_ID}" =~ ^[0-9]+$ ]] && [ -s "${HEAL_RUNNER_WAIT_JOBS_FILE}" ]; then
				HEAL_RUNNER_WAIT_FAILED_IDS="$(jq -r '[.jobs[]? | select((.conclusion == "failure" or .conclusion == "timed_out")
					and (.name | type == "string") and .name != "heal-report"
					and (.name | endswith("/ heal-report") | not)) | (.id | tostring)] | join(" ")' "${HEAL_RUNNER_WAIT_JOBS_FILE}" 2>/dev/null || echo "")"
			fi
			if [ -n "${HEAL_RUNNER_WAIT_FAILED_IDS}" ]; then
				HEAL_RUNNER_WAIT_ALL=true
				HEAL_RUNNER_WAIT_COUNT=0
				for heal_runner_wait_job in ${HEAL_RUNNER_WAIT_FAILED_IDS}; do
					HEAL_RUNNER_WAIT_COUNT=$((HEAL_RUNNER_WAIT_COUNT + 1))
					case " ${HEAL_RUNNER_WAIT_MATCHED} " in
						*" ${HEAL_RUNNER_WAIT_RUN_ID}:${heal_runner_wait_job} "*) ;;
						*) HEAL_RUNNER_WAIT_ALL=false ;;
					esac
				done
				if [ "${HEAL_RUNNER_WAIT_ALL}" = true ] && [ "${HEAL_RUNNER_WAIT_COUNT}" -le "${MAX_FAILED_JOBS}" ]; then
					log "skip reason=release_gate_runner_wait run=${HEAL_RUNNER_WAIT_RUN_ID} jobs=${HEAL_RUNNER_WAIT_COUNT}"
					exit 0
				fi
			fi
			;;
	esac
fi

# A release gate run whose only failed jobs are CI gate steps that logged
# reason=ci_cancelled superseded=true (issue #11519): the tested stable
# commit's CI run was cancelled by a newer push and the next scheduled gate
# tests the new tip, so there is no failing test to heal. Every failed job of
# the current run must have been read and matched; any other mix files as
# before. Mark Stable Release is not covered and still files.
if [ "${SOURCE_KIND}" = "workflow_run" ] && [ -n "${HEAL_CI_SUPERSEDED_MATCHED}" ]; then
	case "${PAYLOAD_WORKFLOW_NAME}" in
		"Test & Mark Stable Release"|"Test & Mark Stable Release "*)
			HEAL_CI_SUPERSEDED_RUN_ID="$(jq -r '.run_refs[0].run_id // "" | tostring' "${PAYLOAD_FILE}" 2>/dev/null || echo "")"
			HEAL_CI_SUPERSEDED_JOBS_FILE="${LOG_DIR}/run-${HEAL_CI_SUPERSEDED_RUN_ID}-jobs.json"
			HEAL_CI_SUPERSEDED_FAILED_IDS=""
			if [[ "${HEAL_CI_SUPERSEDED_RUN_ID}" =~ ^[0-9]+$ ]] && [ -s "${HEAL_CI_SUPERSEDED_JOBS_FILE}" ]; then
				HEAL_CI_SUPERSEDED_FAILED_IDS="$(jq -r '[.jobs[]? | select((.conclusion == "failure" or .conclusion == "timed_out")
					and (.name | type == "string") and .name != "heal-report"
					and (.name | endswith("/ heal-report") | not)) | (.id | tostring)] | join(" ")' "${HEAL_CI_SUPERSEDED_JOBS_FILE}" 2>/dev/null || echo "")"
			fi
			if [ -n "${HEAL_CI_SUPERSEDED_FAILED_IDS}" ]; then
				HEAL_CI_SUPERSEDED_ALL=true
				HEAL_CI_SUPERSEDED_COUNT=0
				for heal_ci_superseded_job in ${HEAL_CI_SUPERSEDED_FAILED_IDS}; do
					HEAL_CI_SUPERSEDED_COUNT=$((HEAL_CI_SUPERSEDED_COUNT + 1))
					case " ${HEAL_CI_SUPERSEDED_MATCHED} " in
						*" ${HEAL_CI_SUPERSEDED_RUN_ID}:${heal_ci_superseded_job} "*) ;;
						*) HEAL_CI_SUPERSEDED_ALL=false ;;
					esac
				done
				if [ "${HEAL_CI_SUPERSEDED_ALL}" = true ] && [ "${HEAL_CI_SUPERSEDED_COUNT}" -le "${MAX_FAILED_JOBS}" ]; then
					log "skip reason=release_gate_ci_superseded run=${HEAL_CI_SUPERSEDED_RUN_ID} jobs=${HEAL_CI_SUPERSEDED_COUNT}"
					exit 0
				fi
			fi
			;;
	esac
fi

# A release / default-branch run of this repository that failed only because
# the model provider was unavailable (evidence in its logs confirmed by a live
# probe, scripts/provider_outage.py) is recorded on the repo-wide provider
# outage tracker instead of filing a heal issue; the scheduled sweep reports
# or (opt-in, PROVIDER_OUTAGE_RELEASE_RERUN_ENABLED) re-runs it on recovery
# (issue #6633). Fail-open: without the helper the run is triaged as before.
PROVIDER_OUTAGE_PY="$(dirname "${HEAL_PY}")/provider_outage.py"
# Only stable-release / promotion runs (RELEASE_WORKFLOW_NAMES) go to the
# tracker; CI and scheduled-check runs keep the normal triage path.
OUTAGE_RELEASE_RUN="$(PYTHONDONTWRITEBYTECODE=1 python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import workflow_failure_heal as h; print("true" if sys.argv[2] in h.RELEASE_WORKFLOW_NAMES else "false")' "$(dirname "${HEAL_PY}")" "${PAYLOAD_WORKFLOW_NAME:-}" 2>/dev/null || echo false)"
if [ "${SOURCE_KIND}" = "workflow_run" ] && [ "${SOURCE_REPO}" = "${SELF_REPO}" ] && [ "${OUTAGE_RELEASE_RUN}" = "true" ] && [ "${#LOG_FILES[@]}" -gt 0 ] && [ -f "${PROVIDER_OUTAGE_PY}" ]; then
	OUTAGE_ARGS=()
	for f in "${LOG_FILES[@]}"; do
		OUTAGE_ARGS+=(--log-file "${f}")
	done
	OUTAGE_CLASS="$(PYTHONDONTWRITEBYTECODE=1 python3 "${PROVIDER_OUTAGE_PY}" classify "${OUTAGE_ARGS[@]}" 2>/dev/null | head -n 1 || true)"
	if [[ "${OUTAGE_CLASS}" == reason=provider_unavailable* ]]; then
		OUTAGE_STATUS="$(printf '%s\n' "${OUTAGE_CLASS}" | sed -n 's/.* status=\([a-z0-9_]*\).*/\1/p')"
		OUTAGE_RUN_ID="$(jq -r '.run_refs[0].run_id // ""' "${PAYLOAD_FILE}" 2>/dev/null || true)"
		OUTAGE_WORKFLOW="$(printf '%s' "${PAYLOAD_WORKFLOW_NAME:-unknown}" | tr -c 'A-Za-z0-9_.-' '_' | cut -c1-80)"
		OUTAGE_ALERT_FILE="$(mktemp)"
		OUTAGE_OPEN="$(PYTHONDONTWRITEBYTECODE=1 python3 "${PROVIDER_OUTAGE_PY}" open --repo "${SELF_REPO}" --kind outage --provider openrouter \
			--status "${OUTAGE_STATUS:-unknown}" --release-run "${OUTAGE_RUN_ID}" --release-workflow "${OUTAGE_WORKFLOW}" --alert-out "${OUTAGE_ALERT_FILE}" 2>/dev/null | tail -n 1 || true)"
		if [ -s "${OUTAGE_ALERT_FILE}" ]; then
			tg_send_msg "$(cat "${OUTAGE_ALERT_FILE}")" "CRITICAL" >/dev/null 2>&1 || true
		fi
		rm -f -- "${OUTAGE_ALERT_FILE}"
		log "skip reason=provider_unavailable workflow=${OUTAGE_WORKFLOW} run=${OUTAGE_RUN_ID:-none} status=${OUTAGE_STATUS:-unknown} ${OUTAGE_OPEN}"
		exit 0
	fi
fi

# --- Fingerprint -------------------------------------------------------------

if [ "${SOURCE_KIND}" = "engine_fallback" ]; then
	# A refused AI engine fallback (plan item 3e): one heal issue per engine
	# role and reason, across runs, workflows and repos. The values were
	# validated by validate-payload; no log was read. These three inputs give
	# the same hash as `workflow_failure_heal.py engine-fallback-fingerprint`.
	ENGINE_ROLE="$(_pf '.engine_role // ""')"
	ENGINE_REASON="$(_pf '.engine_reason // ""')"
	FIRST_WORKFLOW_NAME="ai-engine-fallback"
	FIRST_FAILING_STEP="${ENGINE_ROLE}"
	SIGNATURE="${ENGINE_REASON}"
elif [ "${SOURCE_KIND}" = "unblock_harness" ]; then
	# The unblock judge's harness report for an item with no accepted label
	# (#10642): one heal issue per source repo, item and harness change text
	# (harness_change_sha, computed by validate-payload, case- and
	# whitespace-folded), so a repeat lands on the same issue as an occurrence.
	UNBLOCK_HARNESS_CHANGE_SHA="$(_pf '.harness_change_sha // ""')"
	[[ "${UNBLOCK_HARNESS_CHANGE_SHA}" =~ ^[0-9a-f]{64}$ ]] || UNBLOCK_HARNESS_CHANGE_SHA="none"
	FIRST_WORKFLOW_NAME="unblock-harness"
	FIRST_FAILING_STEP="item:${SOURCE_REPO}#${ISSUE_NUMBER:-none}"
	SIGNATURE="unblock-harness:${UNBLOCK_HARNESS_CHANGE_SHA}"
elif [ "${SOURCE_KIND}" = "pipeline_stall" ]; then
	# A pipeline watchdog stall report (#10796 kind 7, #11201): one heal issue
	# per watchdog kind, reason and phase, across every repository and item.
	# The values were validated by validate-payload (tokens only); the FP is
	# replaced below by the payload's pipeline_stall_fingerprint.
	FIRST_WORKFLOW_NAME="pipeline-watchdog"
	FIRST_FAILING_STEP="stall:$(_pf '.stall_kind // ""'):$(_pf '.stall_reason // ""'):$(_pf '.stall_phase // ""')"
	SIGNATURE="pipeline-stall:$(_pf '.pipeline_stall_fingerprint // ""')"
elif [ "${SOURCE_KIND}" = "release_blocker" ] && [ "${READ_JOB_LOG_COUNT}" -eq 0 ]; then
	# A release-health blocker without a readable failed gate log (D2 of the
	# stuck-states P4 plan): key on the producer and the validated reason only.
	# The evidence is producer text that changes between ticks (ages, run ids),
	# so it never enters the fingerprint; the same reason on another SHA joins
	# the same issue. A blocker whose bound gate runs gave readable logs takes
	# the log-signature branch below and lands on the gate failure's own issue.
	BLOCKER_REASON="$(_pf '.blocker_reason // ""')"
	FIRST_WORKFLOW_NAME="${PAYLOAD_WORKFLOW_NAME}"
	FIRST_FAILING_STEP="blocker:${BLOCKER_REASON}"
	SIGNATURE="release-blocker:${BLOCKER_REASON}"
elif [ "${SOURCE_KIND}" = "validation_failure" ]; then
	# A harness-owned runtime validation failure: one heal issue per stage,
	# reason and normalised error signature, across consumers (Q14). The
	# values were validated by validate-payload (fixed vocabulary plus the
	# neutralised signature); the job logs still go to the model below. These
	# three inputs give the same hash as `validation-failure-fingerprint`.
	VALIDATION_STAGE="$(_pf '.validation_stage // ""')"
	VALIDATION_REASON="$(_pf '.validation_reason // ""')"
	VALIDATION_SIGNATURE="$(_pf '.validation_signature // ""')"
	FIRST_WORKFLOW_NAME="validation-harness"
	FIRST_FAILING_STEP="${VALIDATION_STAGE}:${VALIDATION_REASON}"
	SIGNATURE="${VALIDATION_SIGNATURE}"
elif [ "${SOURCE_KIND}" = "alert_triage" ]; then
	# An hourly alert triage report (#9394 phase 2): one heal issue per alert
	# group fingerprint (validated 64-hex). These three inputs give the same
	# hash as heal_fp() in scripts/alert_triage.py, so its already_tracked
	# check finds the issue this opens.
	FIRST_WORKFLOW_NAME="${PAYLOAD_WORKFLOW_NAME}"
	FIRST_FAILING_STEP="alert_triage"
	SIGNATURE="alert-triage:${PAYLOAD_FAILURE_FINGERPRINT}"
elif [ "${SOURCE_KIND}" = "autofix_failure" ]; then
	# The review job's log ends the same way for every failure class
	# ("Process completed with exit code 1"), so the reporter's own reason and
	# evidence identify the failure; the job logs still go to the model below.
	[ -n "${PAYLOAD_WORKFLOW_NAME}" ] && FIRST_WORKFLOW_NAME="${PAYLOAD_WORKFLOW_NAME}"
	FIRST_FAILING_STEP="autofix:${FAILURE_REASON:-unknown}"
	# The reporter's own header lines are not evidence: its `flags:` line
	# matched the signature patterns on every report, so unrelated failures
	# shared one fingerprint and lineage (PR #5892 escalated at generation 4).
	# An identical_failure_cap report's evidence is the gate's marker data,
	# which matches no signature pattern, so every cap report would share
	# `no-error-lines`; its validated failure_fingerprint (the repeated
	# failure's review-side fp) names the failure instead.
	if [ "${FAILURE_REASON}" = "identical_failure_cap" ] && [[ "${PAYLOAD_FAILURE_FINGERPRINT}" =~ ^[0-9a-f]{64}$ ]]; then
		SIGNATURE="autofix-fp:${PAYLOAD_FAILURE_FINGERPRINT}"
	elif [ -s "${FAILURE_EVIDENCE_FILE}" ]; then
		SIGNATURE="$(python3 "${HEAL_PY}" error-signature --strip-autofix-header --log-file "${FAILURE_EVIDENCE_FILE}" 2>/dev/null || echo "no-error-lines")"
	else
		SIGNATURE="autofix:${FAILURE_REASON:-unknown}"
	fi
# An issue / PR report whose linked runs' logs were all unreadable carries only
# "(job log unavailable)" placeholders, whose `no-error-lines` signature is the
# same for every item; key it on the escalated item like a run-less report.
elif [ "${#LOG_FILES[@]}" -gt 0 ] && { [ "${READ_JOB_LOG_COUNT}" -gt 0 ] \
	|| { [ "${SOURCE_KIND}" != "issue" ] && [ "${SOURCE_KIND}" != "pull_request" ]; }; }; then
	SIG_ARGS=()
	for f in "${LOG_FILES[@]}"; do
		SIG_ARGS+=(--log-file "${f}")
	done
	SIGNATURE="$(python3 "${HEAL_PY}" error-signature "${SIG_ARGS[@]}" 2>/dev/null || echo "no-error-lines")"
elif [ "${SOURCE_KIND}" = "phase_failure" ]; then
	# The failed run's logs could not be read: key on the phase instead of
	# the (absent) escalation label.
	SIGNATURE="phase:${FAILURE_REASON:-unknown}"
else
	# No run (or no readable run log) to read: key on the escalated item as well as the label. A bare
	# `label:<label>` signature gave every run-less report of that label, in
	# every repository, one fingerprint and one lineage, so three unrelated
	# harness fixes capped binance-blessings#249's first report at
	# generation 4.
	SIGNATURE="label:${LABEL:-unknown}|source:${SOURCE_REPO}#${ISSUE_NUMBER:-none}"
fi
FP="$(python3 "${HEAL_PY}" fingerprint --workflow-name "${FIRST_WORKFLOW_NAME}" --failing-step "${FIRST_FAILING_STEP}" --signature "${SIGNATURE}")"
if [ "${SOURCE_KIND}" = "validation_failure" ]; then
	# The helper's value (computed after provenance) is authoritative; it has
	# the same formula, so a mismatch means the payload changed underneath.
	if [ -n "${VALIDATION_ROUTE_FP}" ]; then
		[ "${VALIDATION_ROUTE_FP}" = "${FP}" ] || log "warn validation_fingerprint_mismatch generic=${FP} helper=${VALIDATION_ROUTE_FP}"
		FP="${VALIDATION_ROUTE_FP}"
	else
		VALIDATION_ROUTE_FP="${FP}"
	fi
fi
if [ "${SOURCE_KIND}" = "pipeline_stall" ]; then
	# #11201: dedup on the normalised payload's pipeline_stall_fingerprint
	# (sha256 over kind, reason and phase; no repository, no item), so one
	# root cause maps to one heal issue across all consumers.
	PIPELINE_STALL_PAYLOAD_FP="$(_pf '.pipeline_stall_fingerprint // ""')"
	if [[ "${PIPELINE_STALL_PAYLOAD_FP}" =~ ^[0-9a-f]{64}$ ]]; then
		FP="${PIPELINE_STALL_PAYLOAD_FP}"
		log "pipeline_stall_fp outcome=payload fp=${FP}"
	else
		log "warn pipeline_stall_fp_missing generic=${FP}"
	fi
fi
log "fingerprint fp=${FP} workflow=${FIRST_WORKFLOW_NAME} step=${FIRST_FAILING_STEP:-none} runs=${SUMMARY_COUNT}"
if [ "${REPORT_AUTH}" = "reconstructed" ] && [ "${FP}" != "${RECOVERY_SCAN_EXPECTED_FP}" ]; then
	log "heal_scope_recovery outcome=skip reason=fingerprint_mismatch issue=${RECOVERY_SCAN_EXPECTED_ISSUE} fp=${FP} expected_fp=${RECOVERY_SCAN_EXPECTED_FP}"
	exit 0
fi

# --- Cause grouping (P5 / D3) -----------------------------------------------
# Behind WORKFLOW_HEAL_CAUSE_GROUPING_ENABLED (only the literal 'true'): a
# secondary key over (workflow name, failing step, error class) so a report
# whose signature differs by one error line joins a recent open heal issue of
# the same cause (#8376 / #8391). Only workflow_run and phase_failure reports
# whose signature came from real error lines are eligible. All inputs are
# local files already saved (signature, the current run's jobs JSON, the job
# logs): no API call. A helper failure leaves grouping off for this report.
_heal_cause_key()
{
	[ "${CAUSE_GROUPING_ENABLED}" = true ] || return 0
	local cause_dir="${RUNTIME_DIR}/cause" cause_json="" cause_conclusion="failure" cause_run_id="" cause_tests=""
	if [ "${SOURCE_KIND}" != "workflow_run" ] && [ "${SOURCE_KIND}" != "phase_failure" ]; then
		log "cause outcome=skipped reason=ineligible_kind"
		return 0
	fi
	if [ "${REPORT_AUTH}" = "reconstructed" ]; then
		log "cause outcome=skipped reason=reconstructed"
		return 0
	fi
	if [ -z "${FIRST_FAILING_STEP:-}" ]; then
		log "cause outcome=skipped reason=no_step"
		return 0
	fi
	case "${SIGNATURE:-}" in
		""|no-error-lines|phase:*|label:*)
			log "cause outcome=skipped reason=no_signature"
			return 0
			;;
	esac
	rm -rf "${cause_dir}"
	mkdir -p "${cause_dir}" || return 1
	printf '%s' "${SIGNATURE}" > "${cause_dir}/signature.txt" || return 1
	# Same conclusion rule as the run-time trend: the current run (run_refs[0]) only.
	cause_run_id="$(jq -r '.run_refs[0].run_id // "" | tostring' "${PAYLOAD_FILE}" 2>/dev/null || true)"
	if [[ "${cause_run_id}" =~ ^[0-9]+$ ]] && [ -s "${LOG_DIR}/run-${cause_run_id}-jobs.json" ] \
		&& jq -e '[(if type == "object" then (.jobs // []) else . end)[]? | objects | .conclusion?] | any(. == "timed_out")' \
			"${LOG_DIR}/run-${cause_run_id}-jobs.json" >/dev/null 2>&1; then
		cause_conclusion="timed_out"
	fi
	# Same local extraction as FAILING_TESTS_JSON below (reads job logs only).
	cause_tests="$(python3 "${HEAL_PY}" heal-scope failing-tests --log-files "${LOG_DIR}"/run-*-job-*.txt 2>/dev/null || echo '{"names":[],"files":[]}')"
	printf '%s' "${cause_tests}" > "${cause_dir}/failing_tests.json" || return 1
	if ! cause_json="$(python3 "${HEAL_PY}" cause-key --workflow-name "${FIRST_WORKFLOW_NAME}" --failing-step "${FIRST_FAILING_STEP}" \
		--signature-file "${cause_dir}/signature.txt" --job-conclusion "${cause_conclusion}" \
		--failing-tests-json "${cause_dir}/failing_tests.json" 2>/dev/null)" \
		|| ! jq -e '(.cause | type == "string" and test("^[0-9a-f]{64}$")) and (.shape | type == "string" and test("^[a-z_]{1,20}$"))' <<< "${cause_json}" >/dev/null 2>&1; then
		log "cause outcome=skipped reason=helper_failed"
		return 0
	fi
	CAUSE_KEY="$(jq -r '.cause' <<< "${cause_json}")"
	CAUSE_SHAPE="$(jq -r '.shape' <<< "${cause_json}")"
	log "cause outcome=ok shape=${CAUSE_SHAPE} cause=${CAUSE_KEY}"
	return 0
}
_heal_cause_key || { CAUSE_KEY=""; CAUSE_SHAPE=""; log "cause outcome=skipped reason=helper_failed"; }

# --- Red-main grouping (#9823, plan Phase 2) ----------------------------------
# Behind WORKFLOW_HEAL_RED_MAIN_GROUPING_ENABLED (default true): a failed push
# or scheduled CI run on the default branch gets a key over (workflow name, failing job,
# branch), so every red-main run failing in the same job records on one open
# heal issue whatever its error text. The run facts (event, head branch,
# workflow path) come from the provenance-verified run object saved above and
# the failing job from the jobs listing (SUMMARIES_FILE): local files only, no
# API call. Any failure leaves grouping off for this report (fail open).
# Red-main test grouping (#11925, WORKFLOW_HEAL_RED_MAIN_TEST_GROUPING_ENABLED,
# default true) adds a second key over (smallest failing pytest node id of the
# failing run's own job logs, branch), also for the scheduled nightly self-test
# (#12803: that run gets only this key, never the job key), and strips a ` (N)`
# matrix suffix from the job key; the logs are already on disk (no API call).
# Which runs are eligible is decided by the helper (reason / test_reason).
_heal_red_main_group_key()
{
	local red_main_run_id="" red_main_run_json="" red_main_event="" red_main_branch="" red_main_path=""
	local red_main_job="" red_main_workflow="" red_main_json="" red_main_reason=""
	local red_main_test_reason="" red_main_tests_file=""
	local -a red_main_test_args=()
	# Logged first, so a run skipped below still names the test-key switch state.
	if [ "${RED_MAIN_GROUPING_ENABLED}" != "true" ] || [ "${RED_MAIN_TEST_GROUPING_ENABLED}" != "true" ]; then
		log "red_main_test_group key= outcome=skipped reason=disabled"
	fi
	if [ "${RED_MAIN_GROUPING_ENABLED}" != "true" ]; then
		log "red_main_group key= outcome=skipped reason=disabled"
		return 0
	fi
	if [ "${SOURCE_KIND}" != "workflow_run" ]; then
		log "red_main_group key= outcome=skipped reason=ineligible_kind"
		if [ "${RED_MAIN_TEST_GROUPING_ENABLED}" = "true" ]; then log "red_main_test_group key= outcome=skipped reason=ineligible_kind"; fi
		return 0
	fi
	if [ "${REPORT_AUTH}" = "reconstructed" ]; then
		log "red_main_group key= outcome=skipped reason=reconstructed"
		if [ "${RED_MAIN_TEST_GROUPING_ENABLED}" = "true" ]; then log "red_main_test_group key= outcome=skipped reason=reconstructed"; fi
		return 0
	fi
	red_main_run_id="$(jq -r '.run_refs[0].run_id // "" | tostring' "${PAYLOAD_FILE}" 2>/dev/null || true)"
	if ! [[ "${red_main_run_id}" =~ ^[0-9]+$ ]] || [ -z "${PROVENANCE_RUNS:-}" ] || [ ! -s "${PROVENANCE_RUNS}" ]; then
		log "red_main_group key= outcome=skipped reason=no_verified_run"
		if [ "${RED_MAIN_TEST_GROUPING_ENABLED}" = "true" ]; then log "red_main_test_group key= outcome=skipped reason=no_verified_run"; fi
		return 0
	fi
	red_main_run_json="$(jq -c --arg id "${red_main_run_id}" '.[$id] // empty | objects' "${PROVENANCE_RUNS}" 2>/dev/null || true)"
	if [ -z "${red_main_run_json}" ]; then
		log "red_main_group key= outcome=skipped reason=no_verified_run"
		if [ "${RED_MAIN_TEST_GROUPING_ENABLED}" = "true" ]; then log "red_main_test_group key= outcome=skipped reason=no_verified_run"; fi
		return 0
	fi
	red_main_event="$(jq -r '.event // "" | tostring' <<< "${red_main_run_json}" 2>/dev/null || true)"
	red_main_branch="$(jq -r '.head_branch // "" | tostring' <<< "${red_main_run_json}" 2>/dev/null || true)"
	red_main_path="$(jq -r '.path // "" | tostring' <<< "${red_main_run_json}" 2>/dev/null || true)"
	red_main_job="$(jq -r --arg id "${red_main_run_id}" 'map(select((.run_id | tostring) == $id and (.job_name // "") != "")) | first | .job_name // ""' "${SUMMARIES_FILE}" 2>/dev/null || true)"
	red_main_workflow="$(jq -r --arg id "${red_main_run_id}" 'map(select((.run_id | tostring) == $id and (.workflow_name // "") != "")) | first | .workflow_name // ""' "${SUMMARIES_FILE}" 2>/dev/null || true)"
	[ -n "${red_main_workflow}" ] || red_main_workflow="${FIRST_WORKFLOW_NAME:-}"
	if [ "${RED_MAIN_TEST_GROUPING_ENABLED}" = "true" ]; then
		# Only the failing run's own job logs (already downloaded); an empty
		# file reads as unreadable and leaves the test key off (fail open).
		red_main_tests_file="${RUNTIME_DIR}/red_main_failing_tests.json"
		python3 "${HEAL_PY}" heal-scope failing-tests --log-files "${LOG_DIR}"/run-"${red_main_run_id}"-job-*.txt \
			> "${red_main_tests_file}" 2>/dev/null || : > "${red_main_tests_file}"
		red_main_test_args=(--failing-tests-json "${red_main_tests_file}" --test-grouping true)
	fi
	if ! red_main_json="$(python3 "${HEAL_PY}" red-main-group-key --workflow-name "${red_main_workflow}" --failing-job "${red_main_job}" \
		--branch "${red_main_branch}" --default-branch "${PROVENANCE_DEFAULT_BRANCH:-}" --event "${red_main_event}" \
		--workflow-path "${red_main_path}" "${red_main_test_args[@]}" 2>/dev/null)" \
		|| ! jq -e '(.key | type == "string" and test("^([0-9a-f]{64})?$")) and (.reason | type == "string" and test("^[a-z_]{1,40}$"))' <<< "${red_main_json}" >/dev/null 2>&1; then
		log "red_main_group key= outcome=skipped reason=helper_failed"
		if [ "${RED_MAIN_TEST_GROUPING_ENABLED}" = "true" ]; then
			log "red_main_test_group key= outcome=skipped reason=helper_failed"
		fi
		return 0
	fi
	red_main_reason="$(jq -r '.reason' <<< "${red_main_json}")"
	RED_MAIN_GROUP_KEY="$(jq -r '.key' <<< "${red_main_json}")"
	if [ -z "${RED_MAIN_GROUP_KEY}" ]; then
		log "red_main_group key= outcome=skipped reason=${red_main_reason}"
	fi
	if [ "${RED_MAIN_TEST_GROUPING_ENABLED}" != "true" ]; then
		return 0
	fi
	if ! jq -e '(.test_key | type == "string" and test("^([0-9a-f]{64})?$")) and (.test_reason | type == "string" and test("^[a-z_]{1,40}$"))' <<< "${red_main_json}" >/dev/null 2>&1; then
		log "red_main_test_group key= outcome=skipped reason=helper_failed"
		return 0
	fi
	red_main_test_reason="$(jq -r '.test_reason' <<< "${red_main_json}")"
	RED_MAIN_TEST_GROUP_KEY="$(jq -r '.test_key' <<< "${red_main_json}")"
	if [ -n "${RED_MAIN_TEST_GROUP_KEY}" ]; then
		log "red_main_test_group key=${RED_MAIN_TEST_GROUP_KEY} outcome=ok reason=ok"
	else
		log "red_main_test_group key= outcome=skipped reason=${red_main_test_reason}"
	fi
	return 0
}
_heal_red_main_group_key || { RED_MAIN_GROUP_KEY=""; RED_MAIN_TEST_GROUP_KEY=""; log "red_main_group key= outcome=skipped reason=helper_failed"; }

# --- Dedup / lineage / budget ----------------------------------------------

# A deferred non-retryable report (#7333) whose heal-issue list cannot be read
# skips recovery (the hourly recovery scan retries it) and ends with today's
# PR-side outcome through the EXIT trap, instead of a red run.
_heal_issue_list_failed_deferred_exit()
{
	[ "${NON_RETRYABLE_RECOVERY_DEFERRED}" = "true" ] || return 0
	log "heal_scope_recovery outcome=skip reason=heal_issue_list_failed source=${SOURCE_LABEL} fp=${FP}"
	exit 0
}

SELF_ISSUES_FILE="${RUNTIME_DIR}/heal_issues_self.json"
SOURCE_ISSUES_FILE="${RUNTIME_DIR}/heal_issues_source.json"
ISSUES_FILE="${RUNTIME_DIR}/heal_issues.json"
if ! _heal_fetch_issue_list "${SELF_REPO}" "${SELF_ISSUES_FILE}"; then
	_heal_issue_list_failed_deferred_exit
	log "error heal_issue_list_failed"
	tg_send_msg "Workflow failure heal intake could not list ${HEAL_LABEL} issues; report from ${SOURCE_LABEL} not processed."$'\n'"Run: ${RUN_URL}" "ERROR" >/dev/null 2>&1 || true
	exit 1
fi
# The upstream list cannot see consumer-owned heal issues. Fetch the source
# repository once so deduplication, lineage, and volume budgets cover both
# repositories that can own the issue produced by this intake. A
# validation_failure report never files in the source repository and is
# deduplicated per fingerprint across consumers (Q14), so its source list is
# not read.
if [ "${SOURCE_REPO}" != "${SELF_REPO}" ] && [ "${SOURCE_KIND}" != "validation_failure" ]; then
	if ! _heal_fetch_issue_list "${SOURCE_REPO}" "${SOURCE_ISSUES_FILE}"; then
		_heal_issue_list_failed_deferred_exit
		log "error heal_issue_list_failed repo=${SOURCE_REPO}"
		tg_send_msg "Workflow failure heal intake could not list ${HEAL_LABEL} issues in ${SOURCE_REPO}; report from ${SOURCE_LABEL} not processed."$'\n'"Run: ${RUN_URL}" "ERROR" >/dev/null 2>&1 || true
		exit 1
	fi
else
	printf '[]' > "${SOURCE_ISSUES_FILE}"
fi
jq -s 'add // []' "${SELF_ISSUES_FILE}" "${SOURCE_ISSUES_FILE}" > "${ISSUES_FILE}"
jq -e 'type == "array"' "${ISSUES_FILE}" >/dev/null 2>&1 || printf '[]' > "${ISSUES_FILE}"

# Issue #11428: does this report's heal issue get ai:priority? Only a
# workflow_run report from this repository for a CI workflow
# (MAIN_CI_WORKFLOW_NAMES) on the default branch does. The decision is the
# pure `heal-priority` helper: local inputs only, no GitHub call. Any helper
# failure or malformed output fails closed to `none`.
# The head branch and workflow name come from GitHub's data for the
# provenance-verified run (PROVENANCE_RUNS, and the jobs listing in
# SUMMARIES_FILE), as _heal_red_main_group_key reads them, never from the
# payload: provenance does not check the payload's head_branch or
# workflow_name against the run. No verified run leaves both empty, which the
# helper turns into `none` (fail closed).
_heal_priority_decide()
{
	local heal_priority_json="" priority_run_id="" priority_run_json="" priority_branch="" priority_workflow=""
	HEAL_PRIORITY="none"
	HEAL_PRIORITY_REASON="helper_failed"
	if [ "${SOURCE_KIND}" = "workflow_run" ]; then
		priority_run_id="$(jq -r '.run_refs[0].run_id // "" | tostring' "${PAYLOAD_FILE}" 2>/dev/null || true)"
		if [[ "${priority_run_id}" =~ ^[0-9]+$ ]] && [ -n "${PROVENANCE_RUNS:-}" ] && [ -s "${PROVENANCE_RUNS}" ]; then
			priority_run_json="$(jq -c --arg id "${priority_run_id}" '.[$id] // empty | objects' "${PROVENANCE_RUNS}" 2>/dev/null || true)"
		fi
		if [ -n "${priority_run_json}" ]; then
			priority_branch="$(jq -r '.head_branch // "" | tostring' <<< "${priority_run_json}" 2>/dev/null || true)"
			priority_workflow="$(jq -r --arg id "${priority_run_id}" 'map(select((.run_id | tostring) == $id and (.workflow_name // "") != "")) | first | .workflow_name // ""' "${SUMMARIES_FILE}" 2>/dev/null || true)"
			[ -n "${priority_workflow}" ] || priority_workflow="$(jq -r '.name // "" | tostring' <<< "${priority_run_json}" 2>/dev/null || true)"
		fi
	fi
	if heal_priority_json="$(python3 "${HEAL_PY}" heal-priority --source-kind "${SOURCE_KIND}" \
		--workflow-name "${priority_workflow}" --head-branch "${priority_branch}" \
		--default-branch "${PROVENANCE_DEFAULT_BRANCH:-}" --source-repo "${SOURCE_REPO}" --self-repo "${SELF_REPO}" 2>/dev/null)" \
		&& jq -e '(.priority == "default_branch_ci" or .priority == "none") and (.reason | type == "string" and test("^[a-z_]{1,40}$"))' <<< "${heal_priority_json}" >/dev/null 2>&1; then
		HEAL_PRIORITY="$(jq -r '.priority' <<< "${heal_priority_json}")"
		HEAL_PRIORITY_REASON="$(jq -r '.reason' <<< "${heal_priority_json}")"
	fi
	log "heal_priority priority=${HEAL_PRIORITY} reason=${HEAL_PRIORITY_REASON} source=${SOURCE_LABEL} fp=${FP}"
	return 0
}
_heal_priority_decide || { HEAL_PRIORITY="none"; HEAL_PRIORITY_REASON="helper_failed"; }

# Issue #11428: when this report (HEAL_PRIORITY=default_branch_ci) records
# another occurrence on an existing heal issue, through the fingerprint/cause
# `duplicate` arm or the duplicate-issue gate's `comment_existing` arm, add
# ai:priority if the issue lacks it. Only an issue in the ai:workflow-heal list
# already read (ISSUES_FILE) is touched, so a gate target that is a pull
# request or a non-heal issue is never relabeled; its labels come from that
# same read (no new read, §14), as name strings or {name} objects. A failed
# write only warns; the next occurrence retries.
_heal_priority_label_existing()
{
	local priority_repo="$1" priority_number="$2" priority_via="$3" priority_present=""
	[ "${HEAL_PRIORITY}" = "default_branch_ci" ] || return 0
	[[ "${priority_number}" =~ ^[1-9][0-9]*$ ]] || return 0
	priority_present="$(jq -r --argjson n "${priority_number}" --arg r "${priority_repo,,}" --arg l "${HEAL_PRIORITY_LABEL}" \
		'[.[] | select(.number == $n and ((.repository // "") | ascii_downcase) == $r and (.pull_request != true))]
		| if length == 0 then "unlisted" else (first | (.labels // []) | map(if type == "object" then .name else . end) | if index($l) != null then "true" else "false" end) end' \
		"${ISSUES_FILE}" 2>/dev/null || echo unlisted)"
	case "${priority_present}" in
		true)
			log "heal_priority_label outcome=already_present priority=${HEAL_PRIORITY} issue=${priority_number} repo=${priority_repo} via=${priority_via}"
			;;
		false)
			if ensure_label_exists "${HEAL_PRIORITY_LABEL}" "${priority_repo}" >/dev/null 2>&1 \
				&& gh_retry gh issue edit "${priority_number}" --repo "${priority_repo}" --add-label "${HEAL_PRIORITY_LABEL}" >/dev/null 2>&1; then
				log "heal_priority_label outcome=added priority=${HEAL_PRIORITY} issue=${priority_number} repo=${priority_repo} via=${priority_via}"
			else
				log "warn heal_priority_label outcome=failed priority=${HEAL_PRIORITY} issue=${priority_number} repo=${priority_repo} via=${priority_via}"
			fi
			;;
		*)
			log "heal_priority_label outcome=skipped reason=not_heal_issue priority=${HEAL_PRIORITY} issue=${priority_number} repo=${priority_repo} via=${priority_via}"
			;;
	esac
	return 0
}

HEAL_TRUSTED_AUTHOR=""
if [[ "${SOURCE_GEN}" =~ ^[0-9]+$ ]]; then
	HEAL_TRUSTED_AUTHOR="${PHASE_COMMENT_AUTHOR:-}"
	if [ -z "${HEAL_TRUSTED_AUTHOR}" ]; then
		# §14 audit: heal issue lists identify issue authors, not the token's
		# account; the only other /user read is for self-repo phase reports.
		HEAL_TRUSTED_AUTHOR="$(gh_retry gh api --method GET user --jq '.login // empty' 2>/dev/null || true)"
	fi
	if [ -z "${HEAL_TRUSTED_AUTHOR}" ]; then
		log "warn heal_identity_unavailable source=${SOURCE_LABEL}"
	fi
fi
# --- Stale per-target heal retirement (issue #11369) ------------------------
# Before the budget check, close (not_planned) open heal issues scoped to ONE
# issue or pull request (header `source=<owner/repo>#<N>`, pipeline-authored)
# whose target has closed or merged and whose newest occurrence is older than
# HEAL_STALE_TARGET_QUIET_HOURS (default 72; `0` turns the sweep off). Such an
# issue only holds a max_open_issues slot (#11285's report was skipped with
# ten heal issues open, several for merged PRs). Never retired: run-sourced
# heals (release runs, red-main, release blockers), red-main-group heals,
# `Release blocker:` titles, `ai:implementing` issues, issues with an open
# `ai/issue-<N>` fix PR, heal port issues, validation-harness heals (shared
# across consumers by fingerprint), the report's own issue, and the issue
# this report itself matches (fp, source or cause). The rules are workflow_failure_heal.py
# stale-target-retire; this function only reads and writes.
# CLAUDE.md §14 audit: the heal-issue list above (ISSUES_FILE) carries no
# comments, no target state and no fix-PR data, and no other call of this
# run reads them, so the sweep adds ONE batched GraphQL read (aliases for at
# most 20 candidates and their distinct targets), made only when the free
# pre-filter finds a candidate; plus one PATCH and one comment POST per
# retired issue. The login reuses an earlier /user result
# (_heal_occurrence_login), read only when a candidate needs it.
# Fail open: any helper, login, GraphQL or parse failure logs
# `stale_target_sweep outcome=skipped` and the budget runs exactly as before.
# Intakes run one at a time (report queue), and the GraphQL read re-checks the
# heal issue's state and labels right before the close.
STALE_TARGET_QUIET_HOURS="$(_positive_or_default "${HEAL_STALE_TARGET_QUIET_HOURS:-}" 72)"
_heal_retire_stale_targets()
{
	local st_issues="$1" st_dir="${RUNTIME_DIR}/stale_target_retire"
	local st_cand="${st_dir}/candidates.json" st_query="${st_dir}/query.graphql" st_resp="${st_dir}/response.json"
	local st_decision="${st_dir}/decision.json" st_retired_file="${st_dir}/retired.jsonl" st_patched="${st_dir}/issues_patched.json"
	local st_login="" st_source="" st_count=0 st_retired=0 st_kept=0 st_reason="" st_entry="" st_repo="" st_number=""
	local st_target="" st_last="" st_comment_file="" st_now=""
	local -a st_args=()
	if [ "${STALE_TARGET_QUIET_HOURS}" = "0" ]; then
		log "stale_target_sweep outcome=disabled reason=quiet_hours_zero candidates=0 retired=0 kept=0"
		return 0
	fi
	if ! mkdir -p "${st_dir}" 2>/dev/null; then
		log "stale_target_sweep outcome=skipped reason=workspace_failed candidates=0 retired=0 kept=0"
		return 0
	fi
	[[ "${ISSUE_NUMBER}" =~ ^[0-9]+$ ]] && st_source="${SOURCE_REPO}#${ISSUE_NUMBER}"
	st_args=(stale-target-retire --stage candidates --issues-json "${st_issues}" --quiet-hours "${STALE_TARGET_QUIET_HOURS}"
		--exclude-fp "${FP}" --exclude-source "${st_source}" --exclude-cause "${CAUSE_KEY}" --exclude-red-main-group "${RED_MAIN_GROUP_KEY}"
		--exclude-issue "${st_source}")
	st_login="${HEAL_OCCURRENCE_LOGIN:-${PROVENANCE_LOGIN:-${PHASE_COMMENT_AUTHOR:-${HEAL_TRUSTED_AUTHOR:-}}}}"
	if ! python3 "${HEAL_PY}" "${st_args[@]}" --pipeline-login "${st_login}" > "${st_cand}" 2>/dev/null \
		|| ! jq -s -e 'length == 1 and (.[0] | (.status == "candidates" or .status == "none") and (.candidates | type == "array"))' "${st_cand}" >/dev/null 2>&1; then
		log "stale_target_sweep outcome=skipped reason=helper_failed candidates=0 retired=0 kept=0"
		return 0
	fi
	# A login is read only when an issue passes every rule but the author check.
	if jq -e '.reason == "identity_unavailable" and ((.unfiltered // 0) > 0)' "${st_cand}" >/dev/null 2>&1; then
		_heal_occurrence_login
		st_login="${HEAL_OCCURRENCE_LOGIN}"
		if [ -z "${st_login}" ]; then
			log "stale_target_sweep outcome=skipped reason=identity_unavailable candidates=0 retired=0 kept=0"
			return 0
		fi
		if ! python3 "${HEAL_PY}" "${st_args[@]}" --pipeline-login "${st_login}" > "${st_cand}" 2>/dev/null \
			|| ! jq -s -e 'length == 1 and (.[0] | (.status == "candidates" or .status == "none") and (.candidates | type == "array"))' "${st_cand}" >/dev/null 2>&1; then
			log "stale_target_sweep outcome=skipped reason=helper_failed candidates=0 retired=0 kept=0"
			return 0
		fi
	fi
	st_count="$(jq -r '.candidates | length' "${st_cand}" 2>/dev/null || echo 0)"
	[[ "${st_count}" =~ ^[0-9]+$ ]] || st_count=0
	if [ "${st_count}" = "0" ]; then
		st_reason="$(jq -r '.reason // "no_candidates"' "${st_cand}" 2>/dev/null | tr -cd 'a-z_' | head -c 40)"
		log "stale_target_sweep outcome=none reason=${st_reason:-no_candidates} candidates=0 retired=0 kept=0"
		return 0
	fi
	if ! python3 "${HEAL_PY}" stale-target-retire --stage query --candidates-json "${st_cand}" > "${st_query}" 2>/dev/null || [ ! -s "${st_query}" ]; then
		log "stale_target_sweep outcome=skipped reason=helper_failed candidates=${st_count} retired=0 kept=0"
		return 0
	fi
	# Read-only query, one attempt, called directly: gh_api_json_to_file retries
	# a non-zero exit and then empties the file, but `gh api graphql` exits
	# non-zero for a response with an `errors` array next to partial `data`,
	# which is still used here (the missing aliases are kept). A failed read
	# skips the sweep; the next intake tries again.
	gh api graphql -F query=@"${st_query}" > "${st_resp}" 2>/dev/null || true
	# Slurped: jq 1.6 `-e` exits 0 on an empty file, and a body written twice is refused.
	if ! jq -s -e 'length == 1 and (.[0].data | type == "object")' "${st_resp}" >/dev/null 2>&1; then
		log "stale_target_sweep outcome=skipped reason=graphql_failed candidates=${st_count} retired=0 kept=0"
		return 0
	fi
	if ! python3 "${HEAL_PY}" stale-target-retire --stage decide --candidates-json "${st_cand}" --graphql-json "${st_resp}" \
		--quiet-hours "${STALE_TARGET_QUIET_HOURS}" > "${st_decision}" 2>/dev/null \
		|| ! jq -s -e 'length == 1 and (.[0] | (.retire | type == "array") and (.kept | type == "array"))' "${st_decision}" >/dev/null 2>&1; then
		log "stale_target_sweep outcome=skipped reason=decide_failed candidates=${st_count} retired=0 kept=0"
		return 0
	fi
	st_kept="$(jq -r '.kept | length' "${st_decision}" 2>/dev/null || echo 0)"
	: > "${st_retired_file}"
	while IFS= read -r st_entry; do
		[ -n "${st_entry}" ] || continue
		st_repo="$(jq -r '.repo // ""' <<< "${st_entry}" 2>/dev/null || true)"
		st_number="$(jq -r '.number // "" | tostring' <<< "${st_entry}" 2>/dev/null || true)"
		st_target="$(jq -r '.target // ""' <<< "${st_entry}" 2>/dev/null || true)"
		st_last="$(jq -r '.last_occurrence // ""' <<< "${st_entry}" 2>/dev/null || true)"
		if ! [[ "${st_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || ! [[ "${st_number}" =~ ^[1-9][0-9]{0,9}$ ]] \
			|| ! [[ "${st_target}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+#[1-9][0-9]{0,9}$ ]] \
			|| ! [[ "${st_last}" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]]; then
			log "warn stale_target_entry_invalid"
			st_kept=$((st_kept + 1))
			continue
		fi
		# Close first, then comment: a failed close leaves no comment behind for
		# the next intake to repeat.
		if ! gh_retry gh api --method PATCH "repos/${st_repo}/issues/${st_number}" -f state=closed -f state_reason=not_planned >/dev/null 2>&1; then
			log "warn stale_target_close_failed issue=${st_number} repo=${st_repo} target=${st_target}"
			st_kept=$((st_kept + 1))
			continue
		fi
		st_comment_file="${st_dir}/comment_${st_number}.md"
		if python3 "${HEAL_PY}" stale-target-retire --stage comment --entry-json <(printf '%s' "${st_entry}") \
			--quiet-hours "${STALE_TARGET_QUIET_HOURS}" > "${st_comment_file}" 2>/dev/null && [ -s "${st_comment_file}" ]; then
			if ! gh_retry gh api "repos/${st_repo}/issues/${st_number}/comments" -F body=@"${st_comment_file}" >/dev/null 2>&1; then
				log "warn stale_target_comment_failed issue=${st_number} repo=${st_repo}"
			fi
		else
			log "warn stale_target_comment_failed issue=${st_number} repo=${st_repo} reason=helper_failed"
		fi
		echo "WORKFLOW_HEAL_STALE_RETIRED issue=${st_number} target=${st_target} last_occurrence=${st_last} repo=${st_repo}"
		jq -cn --arg repo "${st_repo}" --argjson number "${st_number}" '{repo: $repo, number: $number}' >> "${st_retired_file}" 2>/dev/null || true
		st_retired=$((st_retired + 1))
	done < <(jq -c '.retire[]' "${st_decision}" 2>/dev/null || true)
	# The budget below counts the freed slots: the retired issues are closed in
	# the list it reads.
	if [ "${st_retired}" -gt 0 ]; then
		st_now="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
		if jq --slurpfile retired "${st_retired_file}" --arg now "${st_now}" \
			'map(. as $issue | if (($retired | map(select((.repo | ascii_downcase) == (($issue.repository // "") | ascii_downcase) and .number == $issue.number)) | length) > 0) and ($issue.pull_request != true)
				then . + {state: "closed", state_reason: "not_planned", closed_at: $now} else . end)' \
			"${st_issues}" > "${st_patched}" 2>/dev/null && jq -e 'type == "array"' "${st_patched}" >/dev/null 2>&1; then
			cat "${st_patched}" > "${st_issues}"
		else
			log "warn stale_target_issue_list_patch_failed"
		fi
		log "stale_target_sweep outcome=retired reason=target_closed_quiet candidates=${st_count} retired=${st_retired} kept=${st_kept}"
	else
		log "stale_target_sweep outcome=none reason=all_kept candidates=${st_count} retired=0 kept=${st_kept}"
	fi
	return 0
}
_heal_retire_stale_targets "${ISSUES_FILE}" || log "stale_target_sweep outcome=skipped reason=helper_failed candidates=0 retired=0 kept=0"
# Held heal issues (#11463): after the sweep, so issues it closed are not read.
_heal_annotate_budget_holds "${ISSUES_FILE}" || true

BUDGET_ARGS=(--issues-json "${ISSUES_FILE}" --fingerprint "${FP}" --preferred-repo "${SOURCE_REPO}" --max-depth "${MAX_DEPTH}" --max-open "${MAX_OPEN}" --max-per-day "${MAX_PER_DAY}"
	--max-open-hard "${MAX_OPEN_HARD}" --stale-hold-hours "${STALE_HOLD_HOURS}")
if [[ "${SOURCE_GEN}" =~ ^[0-9]+$ ]]; then
	BUDGET_ARGS+=(--source-gen "${SOURCE_GEN}" --source-root "${SOURCE_ROOT}")
	if [[ "${ISSUE_NUMBER}" =~ ^[0-9]+$ ]]; then
		BUDGET_ARGS+=(--source-issue "${SOURCE_REPO}#${ISSUE_NUMBER}" --trusted-author "${HEAL_TRUSTED_AUTHOR}")
	fi
fi
# A review/autofix report is keyed on its pull request as well as its
# fingerprint: the evidence (and so the fingerprint) differs run to run, which
# let one PR open a new heal issue on every failed run. The PR's head branch
# links the heal issue it fixes (ai/issue-<N>), so a heal fix PR whose own
# review fails continues that issue's lineage and reaches the cap. A
# clarify / plan / implement report is keyed on its issue the same way (it has
# no head branch; a heal issue's own failed run carries its gen / root markers
# as source_gen / source_root instead).
if { [ "${SOURCE_KIND}" = "autofix_failure" ] || [ "${SOURCE_KIND}" = "phase_failure" ]; } && [[ "${ISSUE_NUMBER}" =~ ^[0-9]+$ ]]; then
	BUDGET_ARGS+=(--source-key "${SOURCE_REPO}#${ISSUE_NUMBER}" --source-head-branch "${HEAD_BRANCH}")
fi
# Heal-of-heal dedupe: a heal issue's own failed clarify / plan / implement run
# is recorded on that heal issue as an occurrence, never filed as a new heal
# issue for the heal issue. It is not diagnosed and not escalated here: only a
# run that fails with the issue's own fingerprint (or its own cause, inside the
# cause-grouping window) is escalated (below), and
# stall recovery's budgets bound the retries. The budget checks the number
# against the GitHub heal-issue list, not against the report's labels.
if [ "${HEAL_SOURCE_DEDUPE_ON}" = "true" ] && [ "${SOURCE_KIND}" = "phase_failure" ] && [[ "${ISSUE_NUMBER}" =~ ^[0-9]+$ ]]; then
	BUDGET_ARGS+=(--report-issue "${SOURCE_REPO}#${ISSUE_NUMBER}")
fi
# Cause grouping (P5 / D3): set only with the switch on and an eligible report.
if [ -n "${CAUSE_KEY}" ]; then
	BUDGET_ARGS+=(--cause "${CAUSE_KEY}" --cause-window-days "${CAUSE_GROUPING_DAYS}")
fi
# Red-main grouping (#9823): set only with the switch on and a red-main run.
if [ -n "${RED_MAIN_GROUP_KEY}" ]; then
	BUDGET_ARGS+=(--red-main-group "${RED_MAIN_GROUP_KEY}")
fi
# Red-main test grouping (#11925): set only with both switches on and a node id.
if [ -n "${RED_MAIN_TEST_GROUP_KEY}" ]; then
	BUDGET_ARGS+=(--red-main-test-group "${RED_MAIN_TEST_GROUP_KEY}")
fi
DECISION_FILE="${RUNTIME_DIR}/decision.json"
python3 "${HEAL_PY}" budget "${BUDGET_ARGS[@]}" > "${DECISION_FILE}"

# --- Re-issue lineage (Q147) -------------------------------------------------
# The unblock judge re-issues a blocked heal issue as an ordinary, unlabelled
# issue (no heal markers) and closes the original, so the list above cannot
# see that the lineage is still being worked on: a later report from the same
# failure opened a new generation (#7082 next to #7059). When the budget found
# a closed heal issue of this lineage and no open duplicate, look for an open
# re-issue of it and record the report there instead.
# §14 audit: no call above returns issues outside the ai:workflow-heal label,
# so this adds one search read per repository that can own the heal issue (at
# most two), and only for a report whose lineage has a closed heal issue. A
# failed read keeps the first decision (fail open: today's behaviour).
_heal_reissue_lookup()
{
	[ "${REISSUE_DEDUPE_ENABLED}" = "true" ] || return 0
	# A recovery replay must match its own issue; it never looks elsewhere.
	if [ "${REPORT_AUTH}" = "reconstructed" ]; then
		return 0
	fi
	# A cause match (P5 / D3) ranks below a re-issue of this lineage, so the
	# lookup still runs for it, exactly when it would run with the switch off.
	[ "$(jq -r '.action // ""' "${DECISION_FILE}")" != "duplicate" ] || [ "$(jq -r '.match // ""' "${DECISION_FILE}")" = "cause" ] || return 0
	[ "$(jq -r '.lineage_source // "none"' "${DECISION_FILE}")" != "none" ] || return 0
	local reissues_file="${RUNTIME_DIR}/heal_reissues.json" reissue_decision="${RUNTIME_DIR}/decision_reissue.json"
	local reissue_repo reissue_part reissue_index=0 reissue_repos=("${SELF_REPO}")
	# A validation_failure heal issue lives only in this repository.
	[ "${SOURCE_REPO}" = "${SELF_REPO}" ] || [ "${SOURCE_KIND}" = "validation_failure" ] || reissue_repos+=("${SOURCE_REPO}")
	local reissue_parts=()
	for reissue_repo in "${reissue_repos[@]}"; do
		reissue_part="${RUNTIME_DIR}/heal_reissues_${reissue_index}.json"
		reissue_index=$((reissue_index + 1))
		if ! gh_retry gh api --method GET search/issues -f q="repo:${reissue_repo} is:issue in:body \"Re-issued by the unblock judge from\"" \
			-f sort=created -f order=desc -f per_page=100 \
			--jq '[.items[]? | {number, state, title, body: (.body // ""), author: (.user.login // ""), html_url, pull_request: (.pull_request != null)}]' 2>/dev/null \
			| jq --arg repository "${reissue_repo}" 'map(. + {repository: $repository})' > "${reissue_part}" 2>/dev/null \
			|| ! jq -e 'type == "array"' "${reissue_part}" >/dev/null 2>&1; then
			log "reissue_lookup outcome=skip reason=search_failed repo=${reissue_repo} fp=${FP}"
			return 0
		fi
		reissue_parts+=("${reissue_part}")
	done
	jq -s 'add // []' "${reissue_parts[@]}" > "${reissues_file}"
	if ! python3 "${HEAL_PY}" budget "${BUDGET_ARGS[@]}" --reissues-json "${reissues_file}" > "${reissue_decision}" 2>/dev/null \
		|| ! jq -e '.action | type == "string"' "${reissue_decision}" >/dev/null 2>&1; then
		log "reissue_lookup outcome=skip reason=budget_failed fp=${FP}"
		return 0
	fi
	if [ "$(jq -r '.match // ""' "${reissue_decision}")" != "reissue" ]; then
		log "reissue_lookup outcome=none candidates=$(jq 'length' "${reissues_file}") fp=${FP}"
		return 0
	fi
	mv "${reissue_decision}" "${DECISION_FILE}"
	log "reissue_lookup outcome=found existing_issue=$(jq -r '.existing_issue' "${DECISION_FILE}") existing_repo=$(jq -r '.existing_repo // ""' "${DECISION_FILE}") reissue_of=$(jq -r '.reissue_of' "${DECISION_FILE}") fp=${FP}"
}
_heal_reissue_lookup

ACTION="$(jq -r '.action' "${DECISION_FILE}")"
GEN="$(jq -r '.gen // 1' "${DECISION_FILE}")"
ROOT="$(jq -r '.root // ""' "${DECISION_FILE}")"
[ -n "${ROOT}" ] || ROOT="${FP}"
LINEAGE_IGNORED_REASON="$(jq -r '.lineage_ignored_reason // "none"' "${DECISION_FILE}")"
log "lineage source=$(jq -r '.lineage_source // "none"' "${DECISION_FILE}") reason=${LINEAGE_IGNORED_REASON} source_gen=${SOURCE_GEN:-none} gen=${GEN}"
if [ "${REPORT_AUTH}" = "reconstructed" ] && { [ "${ACTION}" != "duplicate" ] \
	|| [ "$(jq -r '.existing_issue // ""' "${DECISION_FILE}")" != "${RECOVERY_SCAN_EXPECTED_ISSUE}" ] \
	|| [ "$(jq -r --arg self "${SELF_REPO}" '(.existing_repo // "") | if . == "" then $self else . end' "${DECISION_FILE}")" != "${SELF_REPO}" ]; }; then
	log "heal_scope_recovery outcome=skip reason=decision_mismatch issue=${RECOVERY_SCAN_EXPECTED_ISSUE} action=${ACTION} fp=${FP}"
	exit 0
fi
case "${LINEAGE_IGNORED_REASON}" in
	untrusted_author|not_heal_issue|gen_mismatch|root_mismatch)
		tg_send_msg "Workflow failure heal ignored an unverified lineage marker from ${SOURCE_LABEL} (${LINEAGE_IGNORED_REASON}). Run: ${RUN_URL}" "WARNING" >/dev/null 2>&1 || true
		;;
esac

ensure_label_exists "${HEAL_LABEL}" "${SELF_REPO}" || true
ensure_label_exists "${ESCALATED_LABEL}" "${SELF_REPO}" || true

# --- Heal-scope recovery (#7191) --------------------------------------------
# A pipeline-authored heal issue filed without an ai:workflow-heal-scope:v1
# marker (#7082) is refused by the implement preflight, and retrying cannot
# make its body verifiable. With HEAL_SCOPE_RECOVERY_ENABLED on (the default),
# a report whose OIDC identity verified may replace it: a duplicate decision is
# turned into an open, so the new issue goes through the normal scope freeze,
# diagnosis, scope render and the scope guard, which runs its unchanged
# `heal-scope verify` check for this path even while
# HEAL_INTAKE_SCOPE_GUARD_ENABLED is off (#7323). The
# original body is never an input; its markers are left out of the lineage by
# re-running the budget without it. Once the replacement exists, the original
# gets one recovery-marker comment and is closed as "not planned".
# §14 audit: the heal issue list carries no comments and no token identity, so
# this path adds at most one /user read (when no earlier /user result exists)
# and one paginated comments read, the latter only after the local
# scope-status and issue-author checks passed.
HEAL_SCOPE_RECOVERY_ACTIVE="false"
HEAL_SCOPE_RECOVERY_ISSUE=""
HEAL_SCOPE_RECOVERY_REPO=""
HEAL_SCOPE_RECOVERY_URL=""

_heal_scope_recovery_evaluate()
{
	[ "${SCOPE_RECOVERY_ENABLED,,}" = "true" ] || return 0
	[ "${ACTION}" = "duplicate" ] || return 0
	# A re-issue is not a heal issue; it has no scope marker to recover (Q147).
	[ "$(jq -r '.match // ""' "${DECISION_FILE}")" != "reissue" ] || return 0
	# A cause match (P5 / D3) is another fingerprint's heal issue; this report
	# never replaces or recovers it.
	[ "$(jq -r '.match // ""' "${DECISION_FILE}")" != "cause" ] || return 0
	# A heal issue's own failed run (heal-of-heal dedupe) is recorded, not replaced.
	[ "$(jq -r '.match // ""' "${DECISION_FILE}")" != "heal_source" ] || return 0
	# A red-main group match (#9823) may be another fingerprint's heal issue;
	# this report never replaces or recovers it.
	[ "$(jq -r '.match // ""' "${DECISION_FILE}")" != "red_main_group" ] || return 0
	local recovery_issue recovery_repo recovery_url recovery_login
	local recovery_record="${RUNTIME_DIR}/heal_scope_recovery_issue.json"
	local recovery_comments="${RUNTIME_DIR}/heal_scope_recovery_comments.json"
	local recovery_check="${RUNTIME_DIR}/heal_scope_recovery_check.json"
	local recovery_issues="${RUNTIME_DIR}/heal_issues_recovery.json"
	local recovery_decision="${RUNTIME_DIR}/decision_recovery.json"
	local recovery_reason recovery_action recovery_replaced recovery_replaced_repo recovery_close
	recovery_issue="$(jq -r '.existing_issue // ""' "${DECISION_FILE}")"
	recovery_repo="$(jq -r '.existing_repo // ""' "${DECISION_FILE}")"
	[ -n "${recovery_repo}" ] || recovery_repo="${SELF_REPO}"
	recovery_url="$(jq -r '.existing_url // ""' "${DECISION_FILE}")"
	if [ "${REPORT_AUTH}" != "verified" ] && [ "${REPORT_AUTH}" != "reconstructed" ]; then
		log "heal_scope_recovery outcome=skip reason=report_unauthenticated report_auth=${REPORT_AUTH:-none} issue=${recovery_issue} repo=${recovery_repo} fp=${FP}"
		return 0
	fi
	if ! [[ "${recovery_issue}" =~ ^[1-9][0-9]*$ ]] || ! [[ "${recovery_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]]; then
		log "heal_scope_recovery outcome=skip reason=issue_invalid fp=${FP}"
		return 0
	fi
	# A heal issue whose own phase run failed keeps the existing
	# heal_issue_failed_itself escalation below (assumption: only phase reports
	# have that path, so only they are excluded here).
	if [ "${SOURCE_KIND}" = "phase_failure" ] && [ "${recovery_issue}" = "${ISSUE_NUMBER:-}" ] && [ "${recovery_repo}" = "${SOURCE_REPO}" ]; then
		log "heal_scope_recovery outcome=skip reason=own_issue_report issue=${recovery_issue} repo=${recovery_repo} fp=${FP}"
		return 0
	fi
	if ! jq -e --argjson n "${recovery_issue}" --arg r "${recovery_repo}" \
		'[.[] | select(.number == $n and (.repository // "") == $r)] | first | type == "object"' "${ISSUES_FILE}" >/dev/null 2>&1; then
		log "heal_scope_recovery outcome=skip reason=issue_record_missing issue=${recovery_issue} repo=${recovery_repo} fp=${FP}"
		return 0
	fi
	jq --argjson n "${recovery_issue}" --arg r "${recovery_repo}" \
		'[.[] | select(.number == $n and (.repository // "") == $r)] | first' "${ISSUES_FILE}" > "${recovery_record}"
	# Every candidate below is a /user result for the intake's own token.
	recovery_login="${PROVENANCE_LOGIN:-}"
	[ -n "${recovery_login}" ] || recovery_login="${HEAL_TRUSTED_AUTHOR:-}"
	if [ -z "${recovery_login}" ]; then
		recovery_login="$(gh_retry gh api --method GET user --jq '.login // empty' 2>/dev/null || true)"
	fi
	if [ -z "${recovery_login}" ]; then
		log "heal_scope_recovery outcome=skip reason=identity_unavailable issue=${recovery_issue} repo=${recovery_repo} fp=${FP}"
		return 0
	fi
	# Local pre-check (scope status, issue author) before the comments read.
	if ! python3 "${HEAL_PY}" heal-scope-recovery check --issue-json "${recovery_record}" \
		--pipeline-login "${recovery_login}" > "${recovery_check}" 2>/dev/null; then
		log "heal_scope_recovery outcome=skip reason=check_failed issue=${recovery_issue} repo=${recovery_repo} fp=${FP}"
		return 0
	fi
	if [ "$(jq -r '.eligible // false' "${recovery_check}")" != "true" ]; then
		recovery_reason="$(jq -r '.reason // "unknown"' "${recovery_check}" | tr -cd 'a-z_' | head -c 40)"
		log "heal_scope_recovery outcome=skip reason=${recovery_reason:-unknown} issue=${recovery_issue} repo=${recovery_repo} fp=${FP}"
		return 0
	fi
	if ! gh_retry gh api --method GET --paginate "repos/${recovery_repo}/issues/${recovery_issue}/comments" -F per_page=100 \
		--jq '.[] | {id, body: (.body // ""), user: (.user // {})}' 2>/dev/null \
		| jq -s '.' > "${recovery_comments}" 2>/dev/null \
		|| ! jq -e 'type == "array"' "${recovery_comments}" >/dev/null 2>&1; then
		log "heal_scope_recovery outcome=skip reason=comments_unavailable issue=${recovery_issue} repo=${recovery_repo} fp=${FP}"
		return 0
	fi
	if ! python3 "${HEAL_PY}" heal-scope-recovery check --issue-json "${recovery_record}" \
		--comments-json "${recovery_comments}" --pipeline-login "${recovery_login}" > "${recovery_check}" 2>/dev/null; then
		log "heal_scope_recovery outcome=skip reason=check_failed issue=${recovery_issue} repo=${recovery_repo} fp=${FP}"
		return 0
	fi
	recovery_reason="$(jq -r '.reason // "unknown"' "${recovery_check}" | tr -cd 'a-z_' | head -c 40)"
	if [ "${recovery_reason}" = "already_replaced" ]; then
		recovery_replaced="$(jq -r '.replaced_by // ""' "${recovery_check}")"
		recovery_replaced_repo="$(jq -r '.replaced_repo // ""' "${recovery_check}")"
		if [[ "${recovery_replaced}" =~ ^[1-9][0-9]*$ ]] && [[ "${recovery_replaced_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]]; then
			# Record this report on the replacement, and retry the close a
			# failed finalize left open.
			jq --argjson n "${recovery_replaced}" --arg r "${recovery_replaced_repo}" --argjson from "${recovery_issue}" --arg from_repo "${recovery_repo}" \
				'.existing_issue = $n | .existing_repo = $r | .existing_url = ("https://github.com/" + $r + "/issues/" + ($n | tostring)) | .redirected_from = {issue: $from, repo: $from_repo}' \
				"${DECISION_FILE}" > "${DECISION_FILE}.recovery" && mv "${DECISION_FILE}.recovery" "${DECISION_FILE}"
			recovery_close="failed"
			if gh_retry gh issue close "${recovery_issue}" --repo "${recovery_repo}" --reason "not planned" >/dev/null 2>&1; then
				recovery_close="done"
			fi
			log "heal_scope_recovery outcome=redirect issue=${recovery_issue} repo=${recovery_repo} replaced_by=${recovery_replaced} replaced_repo=${recovery_replaced_repo} close=${recovery_close} fp=${FP}"
			if [ "${recovery_close}" != "done" ]; then
				tg_send_msg "Workflow failure heal could not close ${recovery_url:-https://github.com/${recovery_repo}/issues/${recovery_issue}}, already replaced by https://github.com/${recovery_replaced_repo}/issues/${recovery_replaced}. Close it by hand if it is still open."$'\n'"Run: ${RUN_URL}" "WARNING" >/dev/null 2>&1 || true
			fi
		else
			log "heal_scope_recovery outcome=skip reason=marker_invalid issue=${recovery_issue} repo=${recovery_repo} fp=${FP}"
		fi
		return 0
	fi
	if [ "$(jq -r '.eligible // false' "${recovery_check}")" != "true" ]; then
		log "heal_scope_recovery outcome=skip reason=${recovery_reason:-unknown} issue=${recovery_issue} repo=${recovery_repo} fp=${FP}"
		return 0
	fi
	# Re-run the budget without the original, so its unverified markers add
	# nothing to the lineage and every cap (including an already open
	# replacement for this fingerprint) still applies.
	jq --argjson n "${recovery_issue}" --arg r "${recovery_repo}" \
		'[.[] | select((.number == $n and (.repository // "") == $r) | not)]' "${ISSUES_FILE}" > "${recovery_issues}"
	local recovery_budget_args=() recovery_arg_index=0
	while [ "${recovery_arg_index}" -lt "${#BUDGET_ARGS[@]}" ]; do
		if [ "${BUDGET_ARGS[${recovery_arg_index}]}" = "--issues-json" ]; then
			recovery_budget_args+=(--issues-json "${recovery_issues}")
			recovery_arg_index=$((recovery_arg_index + 2))
			continue
		fi
		# Cause grouping (P5 / D3) is not one of the caps the re-run keeps: an
		# unrelated same-cause heal issue must not block the replacement.
		case "${BUDGET_ARGS[${recovery_arg_index}]}" in
			--cause|--cause-window-days)
				recovery_arg_index=$((recovery_arg_index + 2))
				continue
				;;
			# Red-main grouping (#9823) is not a cap either: another open
			# red-main heal issue must not block the replacement.
			--red-main-group)
				recovery_arg_index=$((recovery_arg_index + 2))
				continue
				;;
			# Red-main test grouping (#11925): the same, for the test key.
			--red-main-test-group)
				recovery_arg_index=$((recovery_arg_index + 2))
				continue
				;;
			# Heal-of-heal dedupe is not a cap either: another open heal issue
			# whose own run failed must not turn the replacement into a
			# `match: heal_source` duplicate.
			--report-issue)
				recovery_arg_index=$((recovery_arg_index + 2))
				continue
				;;
		esac
		recovery_budget_args+=("${BUDGET_ARGS[${recovery_arg_index}]}")
		recovery_arg_index=$((recovery_arg_index + 1))
	done
	if ! python3 "${HEAL_PY}" budget "${recovery_budget_args[@]}" > "${recovery_decision}" 2>/dev/null; then
		log "heal_scope_recovery outcome=skip reason=budget_failed issue=${recovery_issue} repo=${recovery_repo} fp=${FP}"
		return 0
	fi
	recovery_action="$(jq -r '.action // "unknown"' "${recovery_decision}" | tr -cd 'a-z_' | head -c 40)"
	if [ "${recovery_action}" != "open" ]; then
		log "heal_scope_recovery outcome=skip reason=budget_${recovery_action:-unknown} issue=${recovery_issue} repo=${recovery_repo} fp=${FP}"
		return 0
	fi
	DECISION_FILE="${recovery_decision}"
	ACTION="open"
	GEN="$(jq -r '.gen // 1' "${DECISION_FILE}")"
	ROOT="$(jq -r '.root // ""' "${DECISION_FILE}")"
	[ -n "${ROOT}" ] || ROOT="${FP}"
	HEAL_SCOPE_RECOVERY_ACTIVE="true"
	HEAL_SCOPE_RECOVERY_ISSUE="${recovery_issue}"
	HEAL_SCOPE_RECOVERY_REPO="${recovery_repo}"
	HEAL_SCOPE_RECOVERY_URL="${recovery_url:-https://github.com/${recovery_repo}/issues/${recovery_issue}}"
	log "heal_scope_recovery outcome=eligible issue=${recovery_issue} repo=${recovery_repo} fp=${FP} gen=${GEN}"
	return 0
}

# --- Heal plan-hold rescope (P3, Refs #12667) ---------------------------------
# A rescope_scan replay (HEAL_RESCOPE_ORIGIN=true) of a held heal issue whose
# scope verifies. On eligibility the duplicate decision becomes an open, like
# heal-scope recovery: the budget re-runs without the original and the
# HEAL_SCOPE_RECOVERY_* state is set, so the existing replacement helpers
# (scope guard, dedup-gate exemption, _heal_scope_recovery_finalize) accept it;
# _open_issue then files the replacement only when every held path is in the
# re-rendered scope. Every skip logs `heal_rescope issue=<n> outcome=skip
# reason=<token>` and exits 0 (the scan records the attempt).
# §14 audit: the heal issue list carries no body edit history, no comments and
# no token identity, so this adds one GraphQL issue read (with its edit
# history), one paginated comments read and, only when no earlier /user result
# exists, one /user read.

# The budget re-run without the original. A copy of the argument filter in
# _heal_scope_recovery_evaluate (kept in step by a contract test), so the
# recovery path stays unchanged: --issues-json is swapped, and the cause,
# red-main and heal-of-heal keys, which are not caps, are dropped.
_heal_scope_rescope_budget()
{
	local rescope_issues="$1" rescope_decision="$2"
	local rescope_budget_args=() rescope_arg_index=0
	while [ "${rescope_arg_index}" -lt "${#BUDGET_ARGS[@]}" ]; do
		if [ "${BUDGET_ARGS[${rescope_arg_index}]}" = "--issues-json" ]; then
			rescope_budget_args+=(--issues-json "${rescope_issues}")
			rescope_arg_index=$((rescope_arg_index + 2))
			continue
		fi
		case "${BUDGET_ARGS[${rescope_arg_index}]}" in
			--cause|--cause-window-days)
				rescope_arg_index=$((rescope_arg_index + 2))
				continue
				;;
			--red-main-group)
				rescope_arg_index=$((rescope_arg_index + 2))
				continue
				;;
			--red-main-test-group)
				rescope_arg_index=$((rescope_arg_index + 2))
				continue
				;;
			--report-issue)
				rescope_arg_index=$((rescope_arg_index + 2))
				continue
				;;
		esac
		rescope_budget_args+=("${BUDGET_ARGS[${rescope_arg_index}]}")
		rescope_arg_index=$((rescope_arg_index + 1))
	done
	python3 "${HEAL_PY}" budget "${rescope_budget_args[@]}" > "${rescope_decision}" 2>/dev/null
}

_heal_rescope_skip()
{
	log "heal_rescope issue=${RECOVERY_SCAN_EXPECTED_ISSUE} outcome=skip reason=$1 fp=${FP}"
	exit 0
}

_heal_scope_rescope_evaluate()
{
	local rescope_issue rescope_repo rescope_url rescope_login rescope_reason rescope_action
	local rescope_query="${RUNTIME_DIR}/heal_rescope_issue_query.graphql"
	local rescope_raw="${RUNTIME_DIR}/heal_rescope_issue_raw.json"
	local rescope_record="${RUNTIME_DIR}/heal_rescope_issue.json"
	local rescope_comments="${RUNTIME_DIR}/heal_rescope_comments.json"
	local rescope_check="${RUNTIME_DIR}/heal_rescope_check.json"
	local rescope_issues="${RUNTIME_DIR}/heal_issues_rescope.json"
	local rescope_decision="${RUNTIME_DIR}/decision_rescope.json"
	local rescope_node="${RUNTIME_DIR}/heal_rescope_node.json"
	local rescope_recheck="${RUNTIME_DIR}/heal_rescope_recheck.jsonl"
	local rescope_max_attempts="${HEAL_SCOPE_RECOVERY_SCAN_MAX_ATTEMPTS:-3}"
	if [ "${SCOPE_RECOVERY_ENABLED,,}" != "true" ] || [ "${SCOPE_RESCOPE_ENABLED,,}" != "true" ]; then
		_heal_rescope_skip "rescope_disabled"
	fi
	[ "${ACTION}" = "duplicate" ] || _heal_rescope_skip "decision_mismatch"
	# The same match preconditions as _heal_scope_recovery_evaluate: only a
	# fingerprint match on the issue itself may be replaced.
	case "$(jq -r '.match // ""' "${DECISION_FILE}")" in
		reissue|cause|heal_source|red_main_group) _heal_rescope_skip "decision_mismatch" ;;
	esac
	rescope_issue="$(jq -r '.existing_issue // ""' "${DECISION_FILE}")"
	rescope_repo="$(jq -r '.existing_repo // ""' "${DECISION_FILE}")"
	[ -n "${rescope_repo}" ] || rescope_repo="${SELF_REPO}"
	rescope_url="$(jq -r '.existing_url // ""' "${DECISION_FILE}")"
	if ! [[ "${rescope_issue}" =~ ^[1-9][0-9]*$ ]] || [ "${rescope_issue}" != "${RECOVERY_SCAN_EXPECTED_ISSUE}" ] || [ "${rescope_repo}" != "${SELF_REPO}" ]; then
		_heal_rescope_skip "decision_mismatch"
	fi
	if ! jq -e --argjson n "${rescope_issue}" --arg r "${rescope_repo}" \
		'[.[] | select(.number == $n and (.repository // "") == $r)] | first | type == "object"' "${ISSUES_FILE}" >/dev/null 2>&1; then
		_heal_rescope_skip "issue_record_missing"
	fi
	# Every candidate below is a /user result for the intake's own token.
	rescope_login="${PROVENANCE_LOGIN:-}"
	[ -n "${rescope_login}" ] || rescope_login="${HEAL_TRUSTED_AUTHOR:-}"
	if [ -z "${rescope_login}" ]; then
		rescope_login="$(gh_retry gh api --method GET user --jq '.login // empty' 2>/dev/null || true)"
	fi
	[ -n "${rescope_login}" ] || _heal_rescope_skip "identity_unavailable"
	# shellcheck disable=SC2016  # GraphQL variables, not shell expansions.
	printf '%s\n' 'query HealRescopeIssue($owner:String!,$name:String!,$number:Int!){repository(owner:$owner,name:$name){issue(number:$number){state body lastEditedAt author{login} labels(first:100){nodes{name}} userContentEdits(first:100){totalCount pageInfo{hasNextPage} nodes{editor{login} deletedAt diff}} timelineItems(itemTypes:[CROSS_REFERENCED_EVENT],last:20){totalCount nodes{... on CrossReferencedEvent{source{... on PullRequest{state}}}}}}}}' > "${rescope_query}"
	if ! gh_retry gh api graphql -F query=@"${rescope_query}" -f owner="${rescope_repo%%/*}" -f name="${rescope_repo#*/}" -F number="${rescope_issue}" > "${rescope_raw}" 2>/dev/null \
		|| ! jq -e '(.data.repository.issue | type == "object") and ((.errors // []) | length == 0)' "${rescope_raw}" >/dev/null 2>&1; then
		_heal_rescope_skip "issue_unavailable"
	fi
	jq --argjson n "${rescope_issue}" '.data.repository.issue as $i | {number: $n, state: ($i.state // ""), body: ($i.body // ""),
		author: ($i.author.login // ""), last_edited_at: $i.lastEditedAt, labels: [($i.labels.nodes // [])[] | .name? | strings],
		edits: $i.userContentEdits.nodes, edits_total: $i.userContentEdits.totalCount, edits_has_next_page: $i.userContentEdits.pageInfo.hasNextPage, timeline_items: $i.timelineItems}' \
		"${rescope_raw}" > "${rescope_record}"
	if ! gh_retry gh api --method GET --paginate "repos/${rescope_repo}/issues/${rescope_issue}/comments" -F per_page=100 \
		--jq '.[] | {id, body: (.body // ""), user: (.user // {}), created_at}' 2>/dev/null \
		| jq -s '.' > "${rescope_comments}" 2>/dev/null \
		|| ! jq -e 'type == "array"' "${rescope_comments}" >/dev/null 2>&1; then
		_heal_rescope_skip "comments_unavailable"
	fi
	if ! python3 "${HEAL_PY}" heal-scope-rescope check --issue-json "${rescope_record}" --comments-json "${rescope_comments}" \
		--pipeline-login "${rescope_login}" > "${rescope_check}" 2>/dev/null; then
		_heal_rescope_skip "check_failed"
	fi
	if [ "$(jq -r '.eligible // false' "${rescope_check}")" != "true" ]; then
		rescope_reason="$(jq -r '.reason // "unknown"' "${rescope_check}" | tr -cd 'a-z_' | head -c 40)"
		_heal_rescope_skip "${rescope_reason:-unknown}"
	fi
	# The scan listed this issue from a snapshot taken before the intake ran:
	# re-run the same candidate filter over the fresh comments, so a newer plan
	# comment, a rescope marker posted meanwhile or other held paths skip it.
	# The fresh cross-reference timeline goes in too, so a pull request opened
	# after listing (or a missing or cut timeline) also skips it (fail closed).
	[[ "${rescope_max_attempts}" =~ ^[1-9][0-9]{0,2}$ ]] || rescope_max_attempts=3
	if ! jq -n --slurpfile rescope_rec "${rescope_record}" --slurpfile rescope_c "${rescope_comments}" \
		'[{number: $rescope_rec[0].number, state: "OPEN", body: $rescope_rec[0].body, author: {login: $rescope_rec[0].author},
		comments: {nodes: [$rescope_c[0][] | {body: (.body // ""), author: {login: (.user.login // "")}, createdAt: .created_at, databaseId: .id}]},
		timelineItems: ($rescope_rec[0].timeline_items // null)}]' > "${rescope_node}" 2>/dev/null; then
		_heal_rescope_skip "check_failed"
	fi
	python3 "${HEAL_PY}" heal-scope rescope-candidates --nodes "${rescope_node}" --login "${rescope_login}" \
		--max-attempts "${rescope_max_attempts}" > "${rescope_recheck}" 2>/dev/null || _heal_rescope_skip "check_failed"
	if ! jq -e -s --argjson n "${rescope_issue}" --slurpfile rescope_p "${HEAL_RESCOPE_PRIORITY_COPY}" \
		'any(.[]; .number == $n and ((.paths_b64 | @base64d | fromjson | unique) == ($rescope_p[0] | unique)))' "${rescope_recheck}" >/dev/null 2>&1; then
		_heal_rescope_skip "hold_superseded"
	fi
	jq --argjson n "${rescope_issue}" --arg r "${rescope_repo}" \
		'[.[] | select((.number == $n and (.repository // "") == $r) | not)]' "${ISSUES_FILE}" > "${rescope_issues}"
	_heal_scope_rescope_budget "${rescope_issues}" "${rescope_decision}" || _heal_rescope_skip "budget_failed"
	rescope_action="$(jq -r '.action // "unknown"' "${rescope_decision}" | tr -cd 'a-z_' | head -c 40)"
	[ "${rescope_action}" = "open" ] || _heal_rescope_skip "budget_${rescope_action:-unknown}"
	DECISION_FILE="${rescope_decision}"
	ACTION="open"
	GEN="$(jq -r '.gen // 1' "${DECISION_FILE}")"
	ROOT="$(jq -r '.root // ""' "${DECISION_FILE}")"
	[ -n "${ROOT}" ] || ROOT="${FP}"
	HEAL_SCOPE_RECOVERY_ACTIVE="true"
	HEAL_SCOPE_RECOVERY_ISSUE="${rescope_issue}"
	HEAL_SCOPE_RECOVERY_REPO="${rescope_repo}"
	HEAL_SCOPE_RECOVERY_URL="${rescope_url:-https://github.com/${rescope_repo}/issues/${rescope_issue}}"
	HEAL_RESCOPE_ACTIVE="true"
	log "heal_rescope issue=${rescope_issue} outcome=eligible reason=check_passed fp=${FP} gen=${GEN}"
	return 0
}

if [ "${HEAL_RESCOPE_ORIGIN}" = "true" ]; then
	_heal_scope_rescope_evaluate
fi
_heal_scope_recovery_evaluate

if [ "${NON_RETRYABLE_RECOVERY_DEFERRED}" = "true" ] && [ "${HEAL_SCOPE_RECOVERY_ACTIVE}" != "true" ]; then
	# No eligible markerless heal issue: the EXIT trap applies today's PR-side
	# outcome; no occurrence, escalation or heal issue (#7333).
	log "heal_scope_recovery outcome=skip reason=not_eligible_non_retryable source=${SOURCE_LABEL} action=${ACTION} fp=${FP}"
	exit 0
fi
if [ "${REPORT_AUTH}" = "reconstructed" ] && { [ "${HEAL_SCOPE_RECOVERY_ACTIVE}" != "true" ] \
	|| [ "${HEAL_SCOPE_RECOVERY_ISSUE}" != "${RECOVERY_SCAN_EXPECTED_ISSUE}" ] || [ "${HEAL_SCOPE_RECOVERY_REPO}" != "${SELF_REPO}" ]; }; then
	# The scan records no occurrence: only a recovery may follow a replay.
	log "heal_scope_recovery outcome=skip reason=not_recovered issue=${RECOVERY_SCAN_EXPECTED_ISSUE} fp=${FP}"
	exit 0
fi

# Red-main grouping (#9823): log the final decision, after the re-issue lookup
# and scope recovery could rewrite DECISION_FILE, so `outcome=` names what this
# run does (a re-issue match is `action=duplicate`, logged as other_match).
if [ -n "${RED_MAIN_GROUP_KEY}" ]; then
	red_main_decision_match="$(jq -r '.match // ""' "${DECISION_FILE}" 2>/dev/null || true)"
	red_main_decision_action="$(jq -r '.action // ""' "${DECISION_FILE}" 2>/dev/null || true)"
	if [ "${red_main_decision_match}" = "red_main_group" ]; then
		log "red_main_group key=${RED_MAIN_GROUP_KEY} outcome=duplicate reason=open_group_heal"
		# Red-main test grouping (#11925): the open heal matched on the test key.
		if [ -n "${RED_MAIN_TEST_GROUP_KEY}" ] && [ "$(jq -r '.red_main_group_via // ""' "${DECISION_FILE}" 2>/dev/null || true)" = "test" ]; then
			log "red_main_test_group key=${RED_MAIN_TEST_GROUP_KEY} outcome=duplicate reason=open_test_group_heal"
		fi
	elif [ "${red_main_decision_match}" = "fingerprint" ]; then
		# Same fingerprint: recorded by the fingerprint match (scope recovery applies).
		log "red_main_group key=${RED_MAIN_GROUP_KEY} outcome=duplicate reason=fingerprint_match"
	elif [ "${red_main_decision_action}" = "duplicate" ]; then
		# Recorded on another heal issue (source, heal_source, reissue or cause match).
		log "red_main_group key=${RED_MAIN_GROUP_KEY} outcome=duplicate reason=other_match"
	elif [ "${red_main_decision_action}" = "open" ] && [ "${HEAL_SCOPE_RECOVERY_ACTIVE}" = "true" ]; then
		# Scope recovery turned a duplicate into an open: a replacement issue.
		log "red_main_group key=${RED_MAIN_GROUP_KEY} outcome=new reason=scope_recovery"
	elif [ "${red_main_decision_action}" = "open" ]; then
		log "red_main_group key=${RED_MAIN_GROUP_KEY} outcome=new reason=no_open_group_heal"
	else
		# escalate / budget_exhausted / unreadable decision: no new issue here.
		log "red_main_group key=${RED_MAIN_GROUP_KEY} outcome=skipped reason=budget_decision"
	fi
elif [ -n "${RED_MAIN_TEST_GROUP_KEY}" ]; then
	# Red-main test grouping (#11925): no job key (e.g. no_job), so only the test
	# key could match; log that dedupe so it stays visible to log analysis.
	if [ "$(jq -r '.match // ""' "${DECISION_FILE}" 2>/dev/null || true)" = "red_main_group" ]; then
		log "red_main_test_group key=${RED_MAIN_TEST_GROUP_KEY} outcome=duplicate reason=open_test_group_heal"
	fi
fi

# Cause-match occurrence inputs (P5 / D3): the signature, the error class and,
# with the evidence pack on, a pack rendered from the failed-run JSON already
# saved (--failed-run only: no linked runs, no _heal_fetch_evidence_pack_api,
# no API call). Fills CAUSE_OCCURRENCE_ARGS; a failed render adds no pack.
_heal_cause_occurrence_args()
{
	local cause_dir="${RUNTIME_DIR}/cause" cause_pack="${RUNTIME_DIR}/cause/evidence_pack.md" cause_run_id="" cause_seen_ids=" "
	local -a cause_pack_args=() cause_parent_logs=()
	CAUSE_OCCURRENCE_ARGS=()
	mkdir -p "${cause_dir}" || return 1
	printf '%s' "${SIGNATURE:-}" > "${cause_dir}/occurrence_signature.txt" || return 1
	CAUSE_OCCURRENCE_ARGS=(--signature-file "${cause_dir}/occurrence_signature.txt" --cause-shape "${CAUSE_SHAPE}")
	[ "${EVIDENCE_PACK_ENABLED}" = true ] || return 0
	: > "${cause_pack}"
	if [ -s "${SUMMARIES_FILE:-}" ]; then
		while IFS= read -r cause_run_id; do
			[[ "${cause_run_id}" =~ ^[0-9]+$ ]] || continue
			case "${cause_seen_ids}" in *" ${cause_run_id} "*) continue ;; esac
			cause_seen_ids="${cause_seen_ids}${cause_run_id} "
			if [ -s "${LOG_DIR}/run-${cause_run_id}-info.json" ] && [ -s "${LOG_DIR}/run-${cause_run_id}-jobs.json" ]; then
				cause_pack_args+=(--failed-run "${LOG_DIR}/run-${cause_run_id}-info.json" "${LOG_DIR}/run-${cause_run_id}-jobs.json")
			fi
		done < <(jq -r '.[] | (.run_id // empty) | tostring' "${SUMMARIES_FILE}" 2>/dev/null)
		mapfile -t cause_parent_logs < <(jq -r '.[] | .log_file // empty' "${SUMMARIES_FILE}" 2>/dev/null)
	fi
	if [ "${#cause_pack_args[@]}" -eq 0 ]; then
		log "evidence_pack outcome=skipped bytes=0 reason=no_data"
		return 0
	fi
	if ! python3 "${HEAL_PY}" evidence-pack "${cause_pack_args[@]}" --repo "${SOURCE_REPO}" \
		--max-bytes "${EVIDENCE_PACK_MAX_BYTES}" --out "${cause_pack}" --stall-hint-files "${cause_parent_logs[@]}" >/dev/null 2>&1; then
		: > "${cause_pack}"
		log "evidence_pack outcome=partial bytes=0 reason=helper_failed"
		return 0
	fi
	if [ -s "${cause_pack}" ]; then
		CAUSE_OCCURRENCE_ARGS+=(--evidence-pack-file "${cause_pack}")
	fi
	return 0
}

# Superseded by a merged fix (#11559). A default-branch run can sit queued for
# hours and fail on a SHA that a merged heal fix already superseded (heal
# #11557 was filed for a scheduled CI run on a SHA older than fix #11503).
# When the verified run is on the default branch and its SHA is behind the
# tip, a closed heal issue of the same failure (fingerprint or lineage root),
# written by this pipeline's account, whose ai/issue-<N> PR merged into the
# default branch after the failing SHA's commit time ends the report with
# `skip reason=superseded_by_merged_fix`; the next run on the tip decides.
# The skip is final, not transient, for the recovery scan. Every doubt logs
# `superseded_fix outcome=file reason=<token>` and the report goes on as
# before (fail open). Called for ACTION=open after the branch-progress
# compare, and for ACTION=escalate through _heal_superseded_fix_escalate_check
# before any escalation side effect (label, CRITICAL alert).
_heal_superseded_fix_check()
{
	local sf_run_id="" sf_run_file="${RUNTIME_DIR}/superseded_fix_run.json"
	local sf_candidate_file="${RUNTIME_DIR}/superseded_fix_candidate.json"
	local sf_pulls_file="${RUNTIME_DIR}/superseded_fix_pulls.json"
	local sf_verdict_file="${RUNTIME_DIR}/superseded_fix_verdict.json"
	local sf_reason="" sf_issue="" sf_issues="" sf_fix_pr="" sf_fix_issue="" sf_failed_sha="" sf_tip_sha="" sf_login=""
	local sf_query="" sf_alias_n="" sf_alias_i=0
	if [ "${SUPERSEDED_FIX_SKIP_ENABLED}" != "true" ]; then
		log "superseded_fix outcome=file reason=disabled fp=${FP}"
		return 0
	fi
	if [ "${SOURCE_KIND}" != "workflow_run" ] || [ "${SOURCE_REPO}" != "${SELF_REPO}" ]; then
		log "superseded_fix outcome=file reason=not_self_workflow_run fp=${FP}"
		return 0
	fi
	if [ "${HEAL_SCOPE_RECOVERY_ACTIVE:-false}" = "true" ]; then
		log "superseded_fix outcome=file reason=scope_recovery fp=${FP}"
		return 0
	fi
	# The run identity is GitHub's data for the provenance-verified run, as
	# _heal_red_main_group_key reads it, never the payload.
	sf_run_id="$(jq -r '.run_refs[0].run_id // "" | tostring' "${PAYLOAD_FILE}" 2>/dev/null || true)"
	if ! [[ "${sf_run_id}" =~ ^[0-9]+$ ]] || [ -z "${PROVENANCE_RUNS:-}" ] || [ ! -s "${PROVENANCE_RUNS}" ] \
		|| ! jq -e --arg id "${sf_run_id}" '.[$id] | objects' "${PROVENANCE_RUNS}" > "${sf_run_file}" 2>/dev/null; then
		log "superseded_fix outcome=file reason=no_verified_run fp=${FP}"
		return 0
	fi
	# The candidate heal must be written by this pipeline's account. On the
	# workflow_run path PROVENANCE_LOGIN and HEAL_TRUSTED_AUTHOR are empty, so
	# the login is resolved (cached, at most one /user read) once a first,
	# author-agnostic pass (pure, no API call) finds a candidate at all; the
	# second pass applies the author rule. Without a login the author rule
	# cannot hold and the heal is filed (fail closed).
	local sf_pass
	for sf_pass in any_author trusted_author; do
		if [ "${sf_pass}" = "trusted_author" ]; then
			_heal_occurrence_login
			sf_login="${PROVENANCE_LOGIN:-${HEAL_OCCURRENCE_LOGIN:-${HEAL_TRUSTED_AUTHOR:-}}}"
			if [ -z "${sf_login}" ]; then
				log "superseded_fix outcome=file reason=identity_unavailable fp=${FP}"
				return 0
			fi
		fi
		if ! python3 "${HEAL_PY}" superseded-fix-candidate --issues-json "${ISSUES_FILE}" --fingerprint "${FP}" --root "${ROOT}" \
			--repo "${SELF_REPO}" --default-branch "${PROVENANCE_DEFAULT_BRANCH:-}" --run-json "${sf_run_file}" \
			--progress-json "${PROGRESS_FILE}" --compare-json "${PROGRESS_COMPARE_FILE}" \
			--trusted-author "${sf_login}" > "${sf_candidate_file}" 2>/dev/null \
			|| ! jq -e '(.reason | type == "string" and test("^[a-z_]{1,40}$"))' "${sf_candidate_file}" >/dev/null 2>&1; then
			log "superseded_fix outcome=file reason=helper_failed fp=${FP}"
			return 0
		fi
		if ! jq -e '.ok == true and (.issue | type == "number")' "${sf_candidate_file}" >/dev/null 2>&1; then
			log "superseded_fix outcome=file reason=$(jq -r '.reason' "${sf_candidate_file}") fp=${FP}"
			return 0
		fi
	done
	sf_issue="$(jq -r '.issue | floor | tostring' "${sf_candidate_file}" 2>/dev/null || true)"
	sf_issues="$(jq -r '[(.issues // [.issue])[] | select(type == "number") | floor | tostring] | .[:5] | join(" ")' "${sf_candidate_file}" 2>/dev/null || true)"
	if ! [[ "${sf_issue}" =~ ^[1-9][0-9]*$ ]] || ! [[ "${sf_issues}" =~ ^[1-9][0-9]*(\ [1-9][0-9]*)*$ ]]; then
		log "superseded_fix outcome=file reason=helper_failed fp=${FP}"
		return 0
	fi
	# CLAUDE.md §14 audit: the heal issue list (_heal_fetch_issue_list) carries
	# no linked-PR data, and the run, jobs and compare reads carry no PR data,
	# so this read of the candidates' merged fix PRs is new. It is ONE batched
	# GraphQL call (one alias per candidate issue, at most 5, numbers validated
	# above), one attempt, no retry loop; a failure files the heal as before.
	# Full new cost of the check: this GraphQL read, plus at most one cached
	# GET /user from _heal_occurrence_login above (PROVENANCE_LOGIN is empty
	# on the workflow_run path), plus, on the escalate path only, the compare
	# GET in _heal_superseded_fix_escalate_check.
	# Output: the projected list {number, merged_at, merge_commit_sha,
	# head_ref, head_repo, base_ref} that superseded-fix-verdict reads.
	sf_query='query($owner: String!, $name: String!, $base: String!) { repository(owner: $owner, name: $name) {'
	for sf_alias_n in ${sf_issues}; do
		sf_query+=" c${sf_alias_i}: pullRequests(headRefName: \"ai/issue-${sf_alias_n}\", baseRefName: \$base, states: [MERGED], first: 5) { nodes { number mergedAt mergeCommit { oid } headRefName headRepository { nameWithOwner } baseRefName } }"
		sf_alias_i=$((sf_alias_i + 1))
	done
	sf_query+=' } }'
	if ! GH_RETRY_MAX_ATTEMPTS=1 gh_api_json_to_file "${sf_pulls_file}" gh api graphql \
		-f query="${sf_query}" -f owner="${SELF_REPO%%/*}" -f name="${SELF_REPO#*/}" -f base="${PROVENANCE_DEFAULT_BRANCH}" \
		--jq '[(.data.repository // {}) | to_entries[] | (.value.nodes // [])[] | {number, merged_at: .mergedAt, merge_commit_sha: (.mergeCommit.oid // ""), head_ref: .headRefName, head_repo: (.headRepository.nameWithOwner // ""), base_ref: .baseRefName}]' 2>/dev/null \
		|| ! jq -e 'type == "array"' "${sf_pulls_file}" >/dev/null 2>&1; then
		log "superseded_fix outcome=file reason=pr_lookup_failed fix_issue=${sf_issue} fp=${FP}"
		return 0
	fi
	if ! python3 "${HEAL_PY}" superseded-fix-verdict --candidate-json "${sf_candidate_file}" --pulls-json "${sf_pulls_file}" \
		--repo "${SELF_REPO}" --default-branch "${PROVENANCE_DEFAULT_BRANCH}" --progress-json "${PROGRESS_FILE}" > "${sf_verdict_file}" 2>/dev/null \
		|| ! jq -e '(.reason | type == "string" and test("^[a-z_]{1,40}$")) and (.fix_pr == null or (.fix_pr | type == "number"))' "${sf_verdict_file}" >/dev/null 2>&1; then
		log "superseded_fix outcome=file reason=helper_failed fix_issue=${sf_issue} fp=${FP}"
		return 0
	fi
	sf_reason="$(jq -r '.reason' "${sf_verdict_file}")"
	sf_fix_pr="$(jq -r 'if .fix_pr == null then "none" else (.fix_pr | floor | tostring) end' "${sf_verdict_file}" 2>/dev/null || echo none)"
	sf_fix_issue="$(jq -r 'if (.fix_issue | type) == "number" then (.fix_issue | floor | tostring) else "" end' "${sf_verdict_file}" 2>/dev/null || true)"
	[[ "${sf_fix_issue}" =~ ^[1-9][0-9]*$ ]] || sf_fix_issue="${sf_issue}"
	if ! jq -e '.superseded == true' "${sf_verdict_file}" >/dev/null 2>&1 || ! [[ "${sf_fix_pr}" =~ ^[1-9][0-9]*$ ]]; then
		log "superseded_fix outcome=file reason=${sf_reason} fix_issue=${sf_fix_issue} fix_pr=${sf_fix_pr} fp=${FP}"
		return 0
	fi
	sf_failed_sha="$(jq -r '.failed_sha // ""' "${sf_candidate_file}" | tr -cd '0-9a-f' | cut -c1-12)"
	sf_tip_sha="$(jq -r '.tip_sha // ""' "${sf_candidate_file}" | tr -cd '0-9a-f' | cut -c1-12)"
	log "skip reason=superseded_by_merged_fix fix_pr=${sf_fix_pr} fix_issue=${sf_fix_issue} failed_sha=${sf_failed_sha} tip=${sf_tip_sha} source=${SOURCE_LABEL} fp=${FP}"
	exit 0
}

# ACTION=escalate (#11559): the closed same-failure heal that makes a stale run
# superseded also raises the lineage generation, so at the lineage cap the
# check must run before the escalation label and CRITICAL alert. The escalate
# arm exits before the branch-progress block below, so this fetches the same
# compare/<failed_sha>...<branch> the open path reads (the open path's compare
# never runs on this path, so no report makes it twice). Cheap gates first
# (payload, scope recovery, the payload's run in the verified-run file), so a report the check would
# refuse without an API call makes no compare call either; the check itself
# re-validates everything against the verified run.
_heal_superseded_fix_escalate_check()
{
	local sf_progress_reason=""
	if [ "${SUPERSEDED_FIX_SKIP_ENABLED}" != "true" ] || [ "${SOURCE_KIND}" != "workflow_run" ] || [ "${SOURCE_REPO}" != "${SELF_REPO}" ] \
		|| [ -z "${HEAD_SHA}" ] || [ -z "${PROVENANCE_DEFAULT_BRANCH:-}" ] || [ "${HEAD_BRANCH}" != "${PROVENANCE_DEFAULT_BRANCH}" ] \
		|| [ "${HEAL_SCOPE_RECOVERY_ACTIVE:-false}" = "true" ] || [ -z "${PROVENANCE_RUNS:-}" ] || [ ! -s "${PROVENANCE_RUNS}" ]; then
		return 0
	fi
	# PROVENANCE_RUNS is seeded with {} (never empty), so also require the
	# payload's run in it, as _heal_superseded_fix_check does (no_verified_run).
	if ! jq -e --arg id "$(jq -r '.run_refs[0].run_id // "" | tostring' "${PAYLOAD_FILE}" 2>/dev/null || true)" '.[$id] | objects' "${PROVENANCE_RUNS}" >/dev/null 2>&1; then
		return 0
	fi
	PROGRESS_COMPARE_FILE="${RUNTIME_DIR}/branch_compare.json"
	PROGRESS_FILE="${RUNTIME_DIR}/branch_progress.json"
	: > "${PROGRESS_COMPARE_FILE}"
	gh_api_json_to_file "${PROGRESS_COMPARE_FILE}" gh api --method GET "repos/${SELF_REPO}/compare/${HEAD_SHA}...${HEAD_BRANCH}" 2>/dev/null || sf_progress_reason="compare_fetch_failed"
	if ! python3 "${HEAL_PY}" branch-progress --compare-json "${PROGRESS_COMPARE_FILE}" --failed-sha "${HEAD_SHA}" --branch "${HEAD_BRANCH}" --reason "${sf_progress_reason}" > "${PROGRESS_FILE}" 2>/dev/null \
		|| ! jq -e 'type == "object"' "${PROGRESS_FILE}" >/dev/null 2>&1; then
		printf '{"available": false, "reason": "branch_progress_failed"}\n' > "${PROGRESS_FILE}"
	fi
	_heal_superseded_fix_check
}

case "${ACTION}" in
	duplicate)
		EXISTING="$(jq -r '.existing_issue' "${DECISION_FILE}")"
		EXISTING_URL="$(jq -r '.existing_url // ""' "${DECISION_FILE}")"
		EXISTING_REPO="$(jq -r '.existing_repo // ""' "${DECISION_FILE}")"
		[ -n "${EXISTING_REPO}" ] || EXISTING_REPO="${SELF_REPO}"
		DUPLICATE_MATCH="$(jq -r '.match // "fingerprint"' "${DECISION_FILE}")"
		if [ "${SOURCE_KIND}" = "release_blocker" ]; then
			# Occurrence throttle (stuck-states P4, D3): a blocker re-reports
			# every producer tick while it persists, so at most one occurrence
			# comment (and one alert) per OCCURRENCE_THROTTLE_SECS. Only the
			# pipeline account's occurrence_at markers count. §14 audit: no
			# earlier call in this run read the duplicate issue's comments (the
			# issue list carries bodies only); this is one `since`-bounded read
			# per release_blocker duplicate. A failed read fails open (posts).
			BLOCKER_THROTTLE_COMMENTS="${RUNTIME_DIR}/occurrence_throttle_comments.json"
			BLOCKER_THROTTLE_RESULT="${RUNTIME_DIR}/occurrence_throttle.json"
			BLOCKER_THROTTLE_LOGIN="${PROVENANCE_LOGIN:-}"
			[ -n "${BLOCKER_THROTTLE_LOGIN}" ] || BLOCKER_THROTTLE_LOGIN="${HEAL_TRUSTED_AUTHOR:-}"
			if [ -z "${BLOCKER_THROTTLE_LOGIN}" ]; then
				BLOCKER_THROTTLE_LOGIN="$(gh_retry gh api --method GET user --jq '.login // empty' 2>/dev/null || true)"
			fi
			[ -n "${BLOCKER_THROTTLE_LOGIN}" ] || log "warn occurrence_throttle_login_unavailable existing_issue=${EXISTING} existing_repo=${EXISTING_REPO} fp=${FP}"
			# The duplicate's list entry (already fetched for the budget): a
			# release_blocker issue the pipeline filed opens the window itself.
			BLOCKER_THROTTLE_ISSUE="${RUNTIME_DIR}/occurrence_throttle_issue.json"
			jq --argjson n "${EXISTING:-0}" --arg r "${EXISTING_REPO}" \
				'[.[] | select(.number == $n and (.repository // "") == $r)] | first // {}' "${ISSUES_FILE}" > "${BLOCKER_THROTTLE_ISSUE}" 2>/dev/null \
				|| printf '{}\n' > "${BLOCKER_THROTTLE_ISSUE}" || true
			BLOCKER_THROTTLE_SINCE="$(date -u -d "@$(( $(date -u +%s) - OCCURRENCE_THROTTLE_SECS ))" +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || true)"
			if [[ "${EXISTING}" =~ ^[1-9][0-9]*$ ]] && [ -n "${BLOCKER_THROTTLE_SINCE}" ] \
				&& gh_retry gh api --method GET --paginate "repos/${EXISTING_REPO}/issues/${EXISTING}/comments" -F since="${BLOCKER_THROTTLE_SINCE}" -F per_page=100 \
					--jq '.[] | {body: (.body // ""), user: (.user // {})}' 2>/dev/null \
				| jq -s '.' > "${BLOCKER_THROTTLE_COMMENTS}" 2>/dev/null \
				&& python3 "${HEAL_PY}" occurrence-throttle --comments-json "${BLOCKER_THROTTLE_COMMENTS}" \
					--throttle-secs "${OCCURRENCE_THROTTLE_SECS}" --trusted-login "${BLOCKER_THROTTLE_LOGIN}" --issue-json "${BLOCKER_THROTTLE_ISSUE}" > "${BLOCKER_THROTTLE_RESULT}" 2>/dev/null \
				&& jq -e '.throttled | type == "boolean"' "${BLOCKER_THROTTLE_RESULT}" >/dev/null 2>&1; then
				if [ "$(jq -r '.throttled' "${BLOCKER_THROTTLE_RESULT}")" = "true" ]; then
					log "duplicate_throttled existing_issue=${EXISTING} existing_repo=${EXISTING_REPO} fp=${FP} age=$(jq -r '.age_secs // ""' "${BLOCKER_THROTTLE_RESULT}" | tr -cd '0-9') throttle=${OCCURRENCE_THROTTLE_SECS} source=${SOURCE_LABEL}"
					exit 0
				fi
			else
				log "warn occurrence_throttle_unavailable existing_issue=${EXISTING} existing_repo=${EXISTING_REPO} fp=${FP}"
				# The filed-issue window needs no comment read: check it alone.
				if printf '[]\n' > "${BLOCKER_THROTTLE_COMMENTS}" 2>/dev/null \
					&& python3 "${HEAL_PY}" occurrence-throttle --comments-json "${BLOCKER_THROTTLE_COMMENTS}" --throttle-secs "${OCCURRENCE_THROTTLE_SECS}" \
						--trusted-login "${BLOCKER_THROTTLE_LOGIN}" --issue-json "${BLOCKER_THROTTLE_ISSUE}" > "${BLOCKER_THROTTLE_RESULT}" 2>/dev/null \
					&& [ "$(jq -r '.throttled' "${BLOCKER_THROTTLE_RESULT}" 2>/dev/null)" = "true" ]; then
					log "duplicate_throttled existing_issue=${EXISTING} existing_repo=${EXISTING_REPO} fp=${FP} age=$(jq -r '.age_secs // ""' "${BLOCKER_THROTTLE_RESULT}" | tr -cd '0-9') throttle=${OCCURRENCE_THROTTLE_SECS} source=${SOURCE_LABEL}"
					exit 0
				fi
			fi
		fi
		OCCURRENCE_FILE="${RUNTIME_DIR}/occurrence.md"
		CAUSE_OCCURRENCE_ARGS=()
		if [ "${DUPLICATE_MATCH}" = "cause" ]; then
			_heal_cause_occurrence_args || CAUSE_OCCURRENCE_ARGS=()
		fi
		python3 "${HEAL_PY}" compose-occurrence --payload-json "$(_compose_payload_file)" --intake-run-url "${RUN_URL}" "${CAUSE_OCCURRENCE_ARGS[@]}" > "${OCCURRENCE_FILE}"
		# Issue #11705: a repeat on an inconclusive heal issue alerts once at
		# ERROR (release_blocker keeps its WARNING and throttle).
		HEAL_REPEAT_ALERT_ELIGIBLE="false"
		[ "${SOURCE_KIND}" = "release_blocker" ] || _heal_repeat_alert_prepare "${EXISTING_REPO}" "${EXISTING}"
		if _heal_record_occurrence "${EXISTING_REPO}" "${EXISTING}" "${OCCURRENCE_FILE}" "" "${HEAL_REPEAT_ALERT_ELIGIBLE}"; then
			DUPLICATE_OCCURRENCE_STATE="posted"
			if [ "${DUPLICATE_MATCH}" = "cause" ]; then
				log "duplicate reason=cause_match existing_issue=${EXISTING} existing_repo=${EXISTING_REPO} fp=${FP} cause=${CAUSE_KEY} shape=${CAUSE_SHAPE} source=${SOURCE_LABEL}"
			else
				log "duplicate existing_issue=${EXISTING} existing_repo=${EXISTING_REPO} fp=${FP} source=${SOURCE_LABEL} match=${DUPLICATE_MATCH}"
			fi
		else
			DUPLICATE_OCCURRENCE_STATE="failed"
			log "warn duplicate_comment_failed existing_issue=${EXISTING} existing_repo=${EXISTING_REPO} fp=${FP}"
		fi
		# Issue #11428: a red default-branch CI heal issue lacking ai:priority
		# gets it on this occurrence (no-op unless HEAL_PRIORITY=default_branch_ci).
		_heal_priority_label_existing "${EXISTING_REPO}" "${EXISTING}" duplicate
		if [ "${SOURCE_KIND}" = "phase_failure" ] && { [ "${DUPLICATE_MATCH}" = "fingerprint" ] || [ "${DUPLICATE_MATCH}" = "cause" ]; } && [ "${EXISTING}" = "${ISSUE_NUMBER}" ] && [ "${EXISTING_REPO}" = "${SOURCE_REPO}" ]; then
			# The heal issue's own clarify / plan / implement run failed the way
			# the issue was filed for: the pipeline cannot run the fix, and every
			# retry would only add another occurrence here. Hand it to a human.
			# The CRITICAL alert fires only on the first escalation (issue
			# #9248; #9200 alerted four times): the validated report payload
			# carries this issue's own labels, so when it already shows the
			# escalated label the alert is replaced by a stable
			# `escalate_repeat ... alert=suppressed` line. The check cannot tell
			# which path set the label, and it is suppressed whenever the label
			# is present. Post-merge verification
			# (workflow_failure_heal_verify.sh) and the `escalate)` lineage-cap
			# branch below each sent their own CRITICAL alert. The synced-file
			# security and synced-check lineage caps (above) send only a
			# WARNING summary, so a self-failure of an issue they escalated
			# never gets a CRITICAL; that gap is accepted. A missing or unreadable label list
			# fails open (alert sent). Two intakes racing on the same issue may
			# both alert; that is accepted.
			HEAL_SELF_ESCALATED="$(jq -r --arg l "${ESCALATED_LABEL}" '[.labels[]? | if type == "object" then .name else . end] | index($l) != null' "${PAYLOAD_FILE}" 2>/dev/null || echo false)"
			# validate-payload iterates whatever `labels` holds, so a reported
			# object such as {"ai:workflow-heal-escalated": true} would survive
			# as its keys. Only a label array in the raw report counts as
			# readable; any other shape fails open (alert sent).
			HEAL_SELF_LABELS_SHAPE="$(jq -r 'if type == "object" then ((.labels | type) == "array") else false end' "${PAYLOAD_RAW_FILE}" 2>/dev/null || echo false)"
			# Record when the shape check overturns a suppression, so the CRITICAL
			# alert that follows can be told apart from a first escalation.
			[ "${HEAL_SELF_LABELS_SHAPE}" = "true" ] || [ "${HEAL_SELF_ESCALATED}" != "true" ] || log "warn heal_self_labels_unreadable issue=${EXISTING} repo=${EXISTING_REPO}"
			[ "${HEAL_SELF_LABELS_SHAPE}" = "true" ] || HEAL_SELF_ESCALATED=false
			ensure_label_exists "${ESCALATED_LABEL}" "${EXISTING_REPO}" || true
			gh_retry gh issue edit "${EXISTING}" --repo "${EXISTING_REPO}" --add-label "${ESCALATED_LABEL}" >/dev/null 2>&1 || log "warn escalation_label_failed issue=${EXISTING} repo=${EXISTING_REPO}"
			log "escalate reason=heal_issue_failed_itself issue=${EXISTING} repo=${EXISTING_REPO} fp=${FP} failure=${FAILURE_REASON}"
			if [ "${HEAL_SELF_ESCALATED}" != "true" ]; then
				tg_send_msg "Workflow failure heal: heal issue ${EXISTING_URL:-${EXISTING_REPO}#${EXISTING}} failed its own ${FAILURE_REASON%_failed} run with the failure it was filed for, so the pipeline cannot fix it; a human should look at this."$'\n'"Run: ${RUN_URL}" "CRITICAL" >/dev/null 2>&1 || true
			else
				log "escalate_repeat reason=heal_issue_failed_itself issue=${EXISTING} repo=${EXISTING_REPO} fp=${FP} failure=${FAILURE_REASON} alert=suppressed"
			fi
			exit 0
		fi
		if [ "${SOURCE_KIND}" = "validation_failure" ]; then
			VALIDATION_ROUTE_OUTCOME="duplicate"
			VALIDATION_ROUTE_ISSUE="${EXISTING}"
			{
				echo "<!-- workflow-failure-heal:outcome -->"
				if [ "${DUPLICATE_OCCURRENCE_STATE}" = "posted" ]; then
					echo "Workflow failure heal: this runtime-validation failure matches open heal issue ${EXISTING_URL:-${EXISTING_REPO}#${EXISTING}}; it was recorded there as another occurrence."
				else
					echo "Workflow failure heal: this runtime-validation failure matches open heal issue ${EXISTING_URL:-${EXISTING_REPO}#${EXISTING}}, but recording the occurrence there failed."
				fi
				echo
				echo "Heal intake run: ${RUN_URL}"
			} > "${RUNTIME_DIR}/validation_route_comment.md"
			_validation_route_post "${RUNTIME_DIR}/validation_route_comment.md"
		fi
		if [ "${SOURCE_KIND}" = "release_blocker" ]; then
			BLOCKER_OCCURRENCE_NOTE=""
			[ "${DUPLICATE_OCCURRENCE_STATE}" = "posted" ] || BLOCKER_OCCURRENCE_NOTE=" (occurrence comment failed; not throttled)"
			tg_send_msg "Release blocker still present after ${BLOCKER_AGE_TEXT}: ${BLOCKER_REASON:-unknown} (${EXISTING_URL:-${EXISTING_REPO}#${EXISTING}})${BLOCKER_OCCURRENCE_NOTE}"$'\n'"Run: ${RUN_URL}" "WARNING" >/dev/null 2>&1 || true
			exit 0
		fi
		_heal_repeat_alert_send "${EXISTING_REPO}" "${EXISTING}" "${EXISTING_URL}" "${HEAL_OCCURRENCE_REPEAT_ALERT_PRIOR}" \
			"Workflow failure heal: ${SOURCE_LABEL} matches open heal issue ${EXISTING_URL:-#${EXISTING}} (recorded as another occurrence)."
		exit 0
		;;
	escalate)
		_heal_superseded_fix_escalate_check || log "superseded_fix outcome=file reason=helper_failed fp=${FP}"
		PRIOR_ISSUE="$(jq -r '.prior_issue // ""' "${DECISION_FILE}")"
		PRIOR_REPO="$(jq -r '.prior_repo // ""' "${DECISION_FILE}")"
		[ -n "${PRIOR_REPO}" ] || PRIOR_REPO="${SELF_REPO}"
		if [[ "${PRIOR_ISSUE}" =~ ^[0-9]+$ ]]; then
			ensure_label_exists "${ESCALATED_LABEL}" "${PRIOR_REPO}" || true
			gh_retry gh issue edit "${PRIOR_ISSUE}" --repo "${PRIOR_REPO}" --add-label "${ESCALATED_LABEL}" >/dev/null 2>&1 || log "warn escalation_label_failed issue=${PRIOR_ISSUE} repo=${PRIOR_REPO}"
		elif [[ "${ISSUE_NUMBER}" =~ ^[0-9]+$ ]] && [ -n "${SOURCE_REPO}" ] && [ "${SOURCE_KIND}" != "validation_failure" ]; then
			# No prior heal issue to mark: label the failure report itself so
			# the unblock scan (replace-claude-sessions plan Phase 7) picks the
			# stopped chain up instead of it ending in a Telegram alert only.
			ensure_label_exists "${ESCALATED_LABEL}" "${SOURCE_REPO}" || true
			gh_retry gh issue edit "${ISSUE_NUMBER}" --repo "${SOURCE_REPO}" --add-label "${ESCALATED_LABEL}" >/dev/null 2>&1 || log "warn escalation_label_failed issue=${ISSUE_NUMBER} repo=${SOURCE_REPO}"
		fi
		VALIDATION_ROUTE_SKIP_REASON="lineage_cap"
		log "escalate reason=lineage_cap gen=${GEN} max=${MAX_DEPTH} root=${ROOT} fp=${FP} source=${SOURCE_LABEL} prior_issue=${PRIOR_ISSUE:-none} prior_repo=${PRIOR_REPO}"
		tg_send_msg "Workflow failure heal hit the lineage cap (generation ${GEN} > ${MAX_DEPTH}) for ${SOURCE_LABEL} (workflow '${FIRST_WORKFLOW_NAME}'). The auto-heal chain has been stopped; a human should look at this."$'\n'"Source: ${ISSUE_URL:-${SOURCE_REPO}}"$'\n'"Run: ${RUN_URL}" "CRITICAL" >/dev/null 2>&1 || true
		exit 0
		;;
	budget_exhausted)
		REASON="$(jq -r '.reason // "budget"' "${DECISION_FILE}")"
		VALIDATION_ROUTE_SKIP_REASON="budget_exhausted"
		log "skip reason=budget_exhausted detail=${REASON} open=$(jq -r '.open_count' "${DECISION_FILE}") today=$(jq -r '.today_count' "${DECISION_FILE}") stale_held=$(jq -r '.stale_held // 0' "${DECISION_FILE}" | tr -cd '0-9') hard=$(jq -r '.max_open_hard // ""' "${DECISION_FILE}" | tr -cd '0-9') source=${SOURCE_LABEL}"
		# A dropped report leaves a trace on GitHub (#11463), keyed on the first
		# verified run and its attempt so a retried intake does not post twice.
		DROPPED_RUN_ID="$(jq -rs '[.[] | .run_id | numbers] | first // "none" | tostring' "${LOG_DIR}"/*.verified 2>/dev/null | tr -cd '0-9a-z' | head -c 20 || true)"
		[ -n "${DROPPED_RUN_ID}" ] || DROPPED_RUN_ID="none"
		DROPPED_RUN_ATTEMPT=1
		if [[ "${DROPPED_RUN_ID}" =~ ^[0-9]+$ ]]; then
			DROPPED_RUN_ATTEMPT="$(jq -r '.run_attempt // 1 | tostring' "${LOG_DIR}/run-${DROPPED_RUN_ID}-info.json" 2>/dev/null | tr -cd '0-9' | head -c 6 || true)"
			[[ "${DROPPED_RUN_ATTEMPT}" =~ ^[1-9][0-9]*$ ]] || DROPPED_RUN_ATTEMPT=1
		fi
		DROPPED_WORKFLOW_PATH=""
		if [ "${SOURCE_KIND}" = "workflow_run" ]; then
			DROPPED_WORKFLOW_PATH="$(jq -rs '[.[] | .path | strings | select(. != "")] | first // ""' "${LOG_DIR}"/*.verified 2>/dev/null || true)"
		fi
		_heal_trace_dropped_report "${ISSUES_FILE}" "${DECISION_FILE}" "${SOURCE_REPO}:${DROPPED_RUN_ID}:${DROPPED_RUN_ATTEMPT}:${FP:0:16}" \
			"${DROPPED_WORKFLOW_PATH}" "${FIRST_WORKFLOW_NAME}" "${SOURCE_LABEL}" || true
		tg_send_msg "Workflow failure heal budget exhausted (${REASON}); report from ${SOURCE_LABEL} (workflow '${FIRST_WORKFLOW_NAME}') was NOT filed. Close or resolve open ${HEAL_LABEL} issues to resume."$'\n'"Source: ${ISSUE_URL:-${SOURCE_REPO}}"$'\n'"Run: ${RUN_URL}" "WARNING" >/dev/null 2>&1 || true
		exit 0
		;;
	open)
		;;
	*)
		log "error unknown_budget_action action=${ACTION}"
		exit 1
		;;
esac

# --- Source checkout at the release SHA the failing run used ---------------

DIAG_SHA="${WRAPPER_SHA}"
if [ "${SOURCE_KIND}" = "workflow_run" ]; then
	DIAG_SHA="${HEAD_SHA}"
fi
HEAL_SOURCE_DIR="${RUNTIME_DIR}/heal_src"
HEAL_SOURCE_NOTE="unavailable (diagnose against the working directory)"
if [ "${SOURCE_CHECKOUT,,}" != "false" ] && git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
	DIAG_REF="${DIAG_SHA}"
	if [ -z "${DIAG_REF}" ]; then
		DIAG_REF="${TARGET_BRANCH_DEFAULT}"
		[ "${SOURCE_KIND}" != "workflow_run" ] && [ "${SOURCE_KIND}" != "release_blocker" ] || DIAG_REF="${HEAD_BRANCH:-${TARGET_BRANCH_DEFAULT}}"
		# #11984: a reporter that runs only on the default branch is read there.
		[ "${HEAL_RB_REPORTER_ON_DEFAULT}" != true ] || DIAG_REF="${HEAL_RB_DEFAULT_BRANCH}"
	fi
	if _git_fetch_diagnosis_ref "${DIAG_REF}" \
		&& git worktree add --quiet --detach "${HEAL_SOURCE_DIR}" FETCH_HEAD >/dev/null 2>&1; then
		HEAL_SOURCE_NOTE="${HEAL_SOURCE_DIR} (coding-workflows at ${DIAG_REF})"
		log "source_checkout ref=${DIAG_REF} path=${HEAL_SOURCE_DIR}"
	else
		log "warn source_checkout_failed ref=${DIAG_REF}; diagnosing against the working directory"
	fi
fi

# --- "Is this already fixed?" context ---------------------------------------
#
# Branch progress: one `GET repos/<self>/compare/<failing sha>...<branch>` call.
# CLAUDE.md §15 audit: the jobs, job-log, heal-issue-list and branch-existence
# calls in this script carry no commit history, so none of them can say whether
# the branch moved past the code that failed. Reference per report kind: a
# release run or a review/autofix run in this repo -> its head SHA vs its
# branch; a consumer report -> its wrapper release pin vs the heal target
# branch. Fail open: without a usable response the model is told progress is
# unavailable, and an `already-fixed` answer is then downgraded.
#
# Earlier heals: rendered from ${ISSUES_FILE} (already fetched for the budget
# decision), so no extra API call.

PROGRESS_SHA=""
PROGRESS_BRANCH=""
if [ "${SOURCE_KIND}" = "workflow_run" ] || { [ "${SOURCE_KIND}" = "autofix_failure" ] && [ "${SOURCE_REPO}" = "${SELF_REPO}" ]; }; then
	PROGRESS_SHA="${HEAD_SHA}"
	PROGRESS_BRANCH="${HEAD_BRANCH}"
elif [ -n "${WRAPPER_SHA}" ]; then
	PROGRESS_SHA="${WRAPPER_SHA}"
	PROGRESS_BRANCH="${TARGET_BRANCH_DEFAULT}"
fi
PROGRESS_COMPARE_FILE="${RUNTIME_DIR}/branch_compare.json"
PROGRESS_FILE="${RUNTIME_DIR}/branch_progress.json"
PROGRESS_REASON=""
: > "${PROGRESS_COMPARE_FILE}"
if [ -z "${PROGRESS_SHA}" ] || [ -z "${PROGRESS_BRANCH}" ]; then
	PROGRESS_REASON="no_reference_sha"
elif ! gh_api_json_to_file "${PROGRESS_COMPARE_FILE}" gh api --method GET "repos/${SELF_REPO}/compare/${PROGRESS_SHA}...${PROGRESS_BRANCH}" 2>/dev/null; then
	PROGRESS_REASON="compare_fetch_failed"
fi
if ! python3 "${HEAL_PY}" branch-progress --compare-json "${PROGRESS_COMPARE_FILE}" --failed-sha "${PROGRESS_SHA:-none}" --branch "${PROGRESS_BRANCH:-none}" --reason "${PROGRESS_REASON}" > "${PROGRESS_FILE}" 2>/dev/null \
	|| ! jq -e 'type == "object"' "${PROGRESS_FILE}" >/dev/null 2>&1; then
	printf '{"available": false, "reason": "branch_progress_failed"}\n' > "${PROGRESS_FILE}"
fi
log "branch_progress available=$(jq -r '.available' "${PROGRESS_FILE}") branch=${PROGRESS_BRANCH:-none} sha=${PROGRESS_SHA:-none} ahead_by=$(jq -r '.ahead_by // "none"' "${PROGRESS_FILE}") reason=$(jq -r '.reason // "none"' "${PROGRESS_FILE}")"
# ACTION=open: superseded-by-merged-fix check (#11559, defined above the
# budget case).
_heal_superseded_fix_check || log "superseded_fix outcome=file reason=helper_failed fp=${FP}"
# Branch tip checkout (git fetch, no API call) so the model can diff the code
# that failed against the code that runs now; the working directory is the
# intake's own checkout, which is not the progress branch for every report.
HEAL_BRANCH_TIP_DIR="${RUNTIME_DIR}/heal_branch_tip"
HEAL_BRANCH_TIP_NOTE="unavailable"
PROGRESS_TIP_SHA="$(jq -r 'if .available == true and (.ahead_by // 0) > 0 then .tip_sha else "" end' "${PROGRESS_FILE}" 2>/dev/null || echo "")"
if [ -n "${PROGRESS_TIP_SHA}" ] && [ "${SOURCE_CHECKOUT,,}" != "false" ] && git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
	if _git_fetch_diagnosis_ref "${PROGRESS_TIP_SHA}" \
		&& git worktree add --quiet --detach "${HEAL_BRANCH_TIP_DIR}" FETCH_HEAD >/dev/null 2>&1; then
		HEAL_BRANCH_TIP_NOTE="${HEAL_BRANCH_TIP_DIR} (coding-workflows ${PROGRESS_BRANCH} at ${PROGRESS_TIP_SHA})"
		log "branch_tip_checkout ref=${PROGRESS_TIP_SHA} branch=${PROGRESS_BRANCH} path=${HEAL_BRANCH_TIP_DIR}"
	else
		log "warn branch_tip_checkout_failed ref=${PROGRESS_TIP_SHA} branch=${PROGRESS_BRANCH}"
	fi
fi
LINEAGE_FILE="${RUNTIME_DIR}/heal_lineage.txt"
python3 "${HEAL_PY}" lineage-context --issues-json "${ISSUES_FILE}" --fingerprint "${FP}" --root "${ROOT}" > "${LINEAGE_FILE}" 2>/dev/null \
	|| printf '(earlier heal issues unavailable)\n' > "${LINEAGE_FILE}"

# --- Crash ownership (self-repo review/autofix failures) -------------------

# Who changed the file the review/autofix run crashed in: the PR itself (its
# changed files travel in the report), its base branch relative to main (the
# intake's own `git diff` on two depth-1 fetches, no GitHub API call), or
# neither. The facts go to the model; the routing below only honours a
# self-inflicted token the facts back. Fail open: any git failure -> none.
_git_fetch_ownership_refs()
{
	local ownership_auth_header=""
	if [ -n "${GH_TOKEN:-}" ]; then
		ownership_auth_header="AUTHORIZATION: basic $(printf 'x-access-token:%s' "${GH_TOKEN}" | base64 | tr -d '\n')"
		GIT_CONFIG_COUNT=1 \
			GIT_CONFIG_KEY_0="http.https://github.com/.extraheader" \
			GIT_CONFIG_VALUE_0="${ownership_auth_header}" \
		git fetch --quiet --depth "${HEAL_OWNERSHIP_FETCH_DEPTH:-1}" origin "$@" >/dev/null 2>&1
	else
		git fetch --quiet --depth "${HEAL_OWNERSHIP_FETCH_DEPTH:-1}" origin "$@" >/dev/null 2>&1
	fi
}

CRASH_OWNERSHIP="none"
OWNERSHIP_FACTS_FILE=""
PIPELINE_OWNERSHIP_FILES=""
if [ "${SELF_INFLICTED_ROUTING_ENABLED,,}" != "false" ] \
	&& [ "${SOURCE_KIND}" = "autofix_failure" ] \
	&& [ "${SOURCE_REPO}" = "${SELF_REPO}" ] \
	&& [ -n "${PAYLOAD_CRASH_FILE}" ]; then
	BASE_CHANGED_FILES_FILE="${RUNTIME_DIR}/base_changed_files.txt"
	: > "${BASE_CHANGED_FILES_FILE}"
	OWNERSHIP_BASE_NOTE="not compared"
	if [ -z "${PAYLOAD_BASE_BRANCH}" ] || [ "${PAYLOAD_BASE_BRANCH}" = "main" ]; then
		# A PR against main has no base-branch changes to own the crash.
		OWNERSHIP_BASE_NOTE="base is main"
	elif [ "${PAYLOAD_BASE_BRANCH}" = "${TARGET_BRANCH_DEFAULT}" ]; then
		# Never route a heal fix to the stable line through this path.
		OWNERSHIP_BASE_NOTE="base is ${TARGET_BRANCH_DEFAULT}; not compared"
	elif ! git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
		log "warn crash_ownership_base_diff_failed reason=no_git_checkout base=${PAYLOAD_BASE_BRANCH}"
		OWNERSHIP_BASE_NOTE="unavailable (no git checkout)"
	elif _git_fetch_ownership_refs "+refs/heads/main:refs/remotes/origin/main" "+refs/heads/${PAYLOAD_BASE_BRANCH}:refs/remotes/origin/${PAYLOAD_BASE_BRANCH}" \
		&& git diff --name-only "refs/remotes/origin/main" "refs/remotes/origin/${PAYLOAD_BASE_BRANCH}" > "${BASE_CHANGED_FILES_FILE}" 2>/dev/null; then
		OWNERSHIP_BASE_NOTE="$(wc -l < "${BASE_CHANGED_FILES_FILE}" | tr -d ' ') file(s) differ between main and ${PAYLOAD_BASE_BRANCH}"
	else
		log "warn crash_ownership_base_diff_failed reason=fetch_or_diff_failed base=${PAYLOAD_BASE_BRANCH}"
		: > "${BASE_CHANGED_FILES_FILE}"
		OWNERSHIP_BASE_NOTE="unavailable (fetch or diff failed)"
	fi
	CRASH_OWNERSHIP="$(python3 "${HEAL_PY}" classify-crash-ownership --payload-json "${PAYLOAD_FILE}" --base-changed-files "${BASE_CHANGED_FILES_FILE}" 2>/dev/null || echo none)"
	case "${CRASH_OWNERSHIP}" in
		pr|base|none) ;;
		*) CRASH_OWNERSHIP="none" ;;
	esac
	CRASH_FILE_IN_PR_DIFF="no"
	if jq -e --arg f "${PAYLOAD_CRASH_FILE}" '(.changed_files // []) | index($f) != null' "${PAYLOAD_FILE}" >/dev/null 2>&1; then
		CRASH_FILE_IN_PR_DIFF="yes"
	fi
	OWNERSHIP_FACTS_FILE="${RUNTIME_DIR}/ownership_facts.md"
	{
		echo "## Ownership facts"
		echo
		echo "- Crash file: ${PAYLOAD_CRASH_FILE}"
		echo "- Ownership: ${CRASH_OWNERSHIP}"
		echo "- Pull request head: ${HEAD_BRANCH:-unknown} @ ${HEAD_SHA:-unknown}"
		echo "- Pull request base: ${PAYLOAD_BASE_BRANCH:-unknown} (${OWNERSHIP_BASE_NOTE})"
		echo "- Script ref the run staged: ${PAYLOAD_SCRIPT_REF:-unknown}"
		echo "- Crash file in the pull request diff: ${CRASH_FILE_IN_PR_DIFF}"
	} > "${OWNERSHIP_FACTS_FILE}"
	log "crash_ownership=${CRASH_OWNERSHIP} crash_file=${PAYLOAD_CRASH_FILE} base=${PAYLOAD_BASE_BRANCH:-unknown} source=${SOURCE_LABEL}"
elif [ "${SELF_INFLICTED_ROUTING_ENABLED,,}" != "false" ] \
	&& [ "${SOURCE_KIND}" = "autofix_failure" ] \
	&& [ "${SOURCE_REPO}" = "${SELF_REPO}" ]; then
	# No crash file: some self-inflicted failures never name one (PR #4376's
	# sandbox made every model process exit with systemd status 226 before it
	# wrote anything). Second basis: the run staged the PR head's own scripts
	# and the PR changes pipeline files. Only `pr` is derived here; base
	# ownership still needs a crash file. Fail open: helper error -> none.
	PIPELINE_OWNERSHIP_OUTPUT="$(python3 "${HEAL_PY}" classify-pipeline-ownership --payload-json "${PAYLOAD_FILE}" 2>/dev/null || echo none)"
	PIPELINE_OWNERSHIP="$(head -n 1 <<<"${PIPELINE_OWNERSHIP_OUTPUT}")"
	if [ "${PIPELINE_OWNERSHIP}" = "pr" ]; then
		CRASH_OWNERSHIP="pr"
		PIPELINE_OWNERSHIP_FILES="$(printf '%s\n' "${PIPELINE_OWNERSHIP_OUTPUT}" | tail -n +2)"
		OWNERSHIP_FACTS_FILE="${RUNTIME_DIR}/ownership_facts.md"
		{
			echo "## Ownership facts"
			echo
			echo "- Crash file: none (the evidence names no file)"
			echo "- Ownership: pr"
			echo "- Ownership basis: pipeline files (the run staged the pull request head's own scripts, and the pull request changes files the review/autofix pipeline executes)"
			echo "- Pull request head: ${HEAD_BRANCH:-unknown} @ ${HEAD_SHA:-unknown}"
			echo "- Pull request base: ${PAYLOAD_BASE_BRANCH:-unknown}"
			echo "- Script ref the run staged: ${PAYLOAD_SCRIPT_REF:-unknown}"
			echo "- Pipeline files the pull request changes:"
			printf '%s\n' "${PIPELINE_OWNERSHIP_FILES}" | sed 's/^/  - /'
		} > "${OWNERSHIP_FACTS_FILE}"
		log "crash_ownership=pr crash_file=none basis=pipeline_files files=$(printf '%s\n' "${PIPELINE_OWNERSHIP_FILES}" | wc -l | tr -d ' ') base=${PAYLOAD_BASE_BRANCH:-unknown} source=${SOURCE_LABEL}"
	fi
fi

# --- Engine fallback reporting run -------------------------------------------
#
# An engine_fallback report names no failed run (run_refs stays empty, no log
# is read), so its heal scope is the reporting run plus the fixed engine
# support paths (ENGINE_FALLBACK_SCOPE_PATHS). The run comes from the report,
# which usually carries no OIDC identity, so it is bound here to GitHub's run
# object first (verify-engine-reporter-run): same repository, same workflow
# name, the claimed attempt, still running or finished within
# WORKFLOW_HEAL_REPORT_MAX_AGE_SECONDS. A report without a run, or one that
# does not bind, keeps the run-less outcome (skip reason=scope_unavailable_no_runs).
# CLAUDE.md §15 audit: no earlier call in this script reads the reporting run
# (claim binding and provenance read only run_refs, which this kind leaves
# empty), so this is one GET per engine_fallback report, and only on the
# `open` decision: duplicates, escalations and budget stops never reach it.
ENGINE_REPORTER_RUN_REF=""
ENGINE_SCOPE_RUNS_JSON='[]'
ENGINE_SCOPE_PATHS_JSON='[]'
if [ "${SOURCE_KIND}" = "engine_fallback" ]; then
	ENGINE_REPORTER_RUN_ID="$(_pf '.reporter_run.run_id // ""')"
	if [[ "${ENGINE_REPORTER_RUN_ID}" =~ ^[1-9][0-9]{0,19}$ ]]; then
		ENGINE_REPORTER_RUN_FILE="${RUNTIME_DIR}/engine_reporter_run.json"
		ENGINE_REPORTER_RUN_RESULT="${RUNTIME_DIR}/engine_reporter_run_result.json"
		if ! gh_api_json_to_file "${ENGINE_REPORTER_RUN_FILE}" gh api --method GET "repos/${SOURCE_REPO}/actions/runs/${ENGINE_REPORTER_RUN_ID}" 2>/dev/null \
			|| ! jq -e 'type == "object"' "${ENGINE_REPORTER_RUN_FILE}" >/dev/null 2>&1; then
			printf '{}\n' > "${ENGINE_REPORTER_RUN_FILE}" || true
		fi
		if python3 "${HEAL_PY}" verify-engine-reporter-run --payload-json "${PAYLOAD_FILE}" --run-json "${ENGINE_REPORTER_RUN_FILE}" \
			--max-age "${REPORT_MAX_AGE}" > "${ENGINE_REPORTER_RUN_RESULT}" 2>/dev/null \
			&& jq -e '.ok == true and (.run_ref | type == "string") and (.scope_paths | type == "array")' "${ENGINE_REPORTER_RUN_RESULT}" >/dev/null 2>&1; then
			ENGINE_REPORTER_RUN_REF="$(jq -r '.run_ref' "${ENGINE_REPORTER_RUN_RESULT}")"
			ENGINE_SCOPE_RUNS_JSON="$(jq -c '[.run_ref]' "${ENGINE_REPORTER_RUN_RESULT}")"
			ENGINE_SCOPE_PATHS_JSON="$(jq -c '.scope_paths' "${ENGINE_REPORTER_RUN_RESULT}")"
			log "engine_reporter_run outcome=verified run=${ENGINE_REPORTER_RUN_REF} attempt=$(jq -r '.run_attempt // "1"' "${ENGINE_REPORTER_RUN_RESULT}" | tr -cd '0-9') fp=${FP} source=${SOURCE_LABEL}"
		else
			ENGINE_REPORTER_RUN_REJECT="$(jq -r '.reason // ""' "${ENGINE_REPORTER_RUN_RESULT}" 2>/dev/null | tr -cd 'a-z0-9_' | head -c 40 || true)"
			log "engine_reporter_run outcome=rejected reason=${ENGINE_REPORTER_RUN_REJECT:-verifier_error} run_id=${ENGINE_REPORTER_RUN_ID} fp=${FP} source=${SOURCE_LABEL}"
		fi
	else
		log "engine_reporter_run outcome=absent fp=${FP} source=${SOURCE_LABEL}"
	fi
fi

# An alert_triage report (#9394 phase 2) names no failed run either. Its scope
# is the host-resolved alert_workflow_path (validated by validate-payload and
# present as a regular file in this checkout) plus the verified reporting run
# of this repository's alert-triage.yml (from the OIDC claims). The triage
# diagnosis never reaches these inputs. Without a resolvable path the report
# stays run-less and is skipped before the diagnosis below.
ALERT_TRIAGE_SCOPE_PATH=""
ALERT_TRIAGE_SCOPE_PATHS_JSON='[]'
ALERT_TRIAGE_SCOPE_RUNS_JSON='[]'
if [ "${SOURCE_KIND}" = "alert_triage" ]; then
	ALERT_TRIAGE_PATH_CANDIDATE="$(_pf '.alert_workflow_path // ""')"
	if [[ "${ALERT_TRIAGE_PATH_CANDIDATE}" =~ ^\.github/workflows/[A-Za-z0-9._-]{1,100}\.ya?ml$ ]] \
		&& [ -f "${ALERT_TRIAGE_PATH_CANDIDATE}" ] && [ ! -L "${ALERT_TRIAGE_PATH_CANDIDATE}" ] \
		&& [[ "${ALERT_TRIAGE_REPORTER_RUN_ID}" =~ ^[1-9][0-9]{0,19}$ ]]; then
		ALERT_TRIAGE_SCOPE_PATH="${ALERT_TRIAGE_PATH_CANDIDATE}"
		ALERT_TRIAGE_SCOPE_PATHS_JSON="$(jq -cn --arg p "${ALERT_TRIAGE_SCOPE_PATH}" '[$p]')"
		ALERT_TRIAGE_SCOPE_RUNS_JSON="$(jq -cn --arg r "${SOURCE_REPO}:${ALERT_TRIAGE_REPORTER_RUN_ID}" '[$r]')"
		# The scope freeze below takes these through its engine_runs /
		# engine_paths inputs, which stay [] for every kind but engine_fallback
		# and alert_triage, so the freeze program is unchanged.
		ENGINE_SCOPE_RUNS_JSON="${ALERT_TRIAGE_SCOPE_RUNS_JSON}"
		ENGINE_SCOPE_PATHS_JSON="${ALERT_TRIAGE_SCOPE_PATHS_JSON}"
		log "alert_triage_scope outcome=resolved path=${ALERT_TRIAGE_SCOPE_PATH} run=${SOURCE_REPO}:${ALERT_TRIAGE_REPORTER_RUN_ID} fp=${FP}"
	else
		log "alert_triage_scope outcome=unresolved fp=${FP}"
	fi
fi

# A pipeline_stall report (#10796 kind 7, #11201) names no failed run either.
# Its scope is the verified reporting run of the consumer's orchestrate_poll.yml
# (from the OIDC claims, never from the payload) plus a fixed list of the
# watchdog-owned paths; neither the report nor the diagnosis can widen it.
# Without a verified run id the report stays run-less and is skipped before
# the diagnosis below.
PIPELINE_STALL_SCOPE_RUN_REF=""
PIPELINE_STALL_SCOPE_PATHS_JSON='["scripts/orchestrate_poll_process.sh","scripts/pipeline_watchdog.py",".github/workflows/orchestrate_poll.yml","scripts/unblock_judge.sh","scripts/unblock_ledger.py",".github/workflows/unblock_judge.yml"]'
if [ "${SOURCE_KIND}" = "pipeline_stall" ]; then
	if [[ "${PIPELINE_STALL_REPORTER_RUN_ID}" =~ ^[1-9][0-9]{0,19}$ ]]; then
		PIPELINE_STALL_SCOPE_RUN_REF="${SOURCE_REPO}:${PIPELINE_STALL_REPORTER_RUN_ID}"
		# Same freeze inputs as alert_triage above, so the freeze program is unchanged.
		ENGINE_SCOPE_RUNS_JSON="$(jq -cn --arg r "${PIPELINE_STALL_SCOPE_RUN_REF}" '[$r]')"
		ENGINE_SCOPE_PATHS_JSON="${PIPELINE_STALL_SCOPE_PATHS_JSON}"
		log "pipeline_stall_scope outcome=resolved run=${PIPELINE_STALL_SCOPE_RUN_REF} fp=${FP}"
	else
		log "pipeline_stall_scope outcome=unresolved fp=${FP}"
	fi
fi

# An engine_fallback report whose reporting run is absent or did not bind
# names no run, so it can never get a heal scope. With the creation gate on,
# every classification then ends without an issue: the scope guards skip it
# as scope_unavailable_no_runs, and already-fixed / transient / consumer-config
# open none. Skip it before the WORKFLOW_HEAL diagnosis instead of after it.
# Nothing is filed, so no duplicate marker stops a repeat: on 2026-10-21/22,
# 104 such reports each ran a full Opus diagnosis (~$3 each) for nothing.
# With the gate off the intake keeps its compose-only path unchanged.
if [ "${SOURCE_KIND}" = "engine_fallback" ] && _heal_intake_scope_guard_is_on && _heal_report_claimed_no_runs; then
	CLASSIFICATION="none"
	_heal_skip_scope_unavailable pre_diagnosis
fi
# Same pre-diagnosis skip for an alert_triage report without a resolvable
# workflow path (#9394 phase 2): it can never get a heal scope either.
if [ "${SOURCE_KIND}" = "alert_triage" ] && _heal_intake_scope_guard_is_on && _heal_report_claimed_no_runs; then
	CLASSIFICATION="none"
	_heal_skip_scope_unavailable pre_diagnosis
fi
# Same pre-diagnosis skip for a pipeline_stall report without a verified
# reporting run (#11201): it can never get a heal scope either.
if [ "${SOURCE_KIND}" = "pipeline_stall" ] && _heal_intake_scope_guard_is_on && _heal_report_claimed_no_runs; then
	CLASSIFICATION="none"
	_heal_skip_scope_unavailable pre_diagnosis
fi

# Release-blocker reporting run (stuck-states P4, D1): a release_blocker report
# that claims no failed gate run names its producing run in reporter_run; the
# intake binds it to GitHub's run object (repository, producer workflow path,
# display name, attempt, freshness) and uses the producer's fixed paths
# (RELEASE_BLOCKER_PRODUCER_SCOPE_PATHS) as the heal scope, as for
# engine_fallback above. §14 audit: no earlier call read this run (the claim
# binding reads only claimed gate runs' jobs), so this is one GET per
# release_blocker report, and only on the `open` decision.
RELEASE_BLOCKER_REPORTER_RUN_REF=""
RELEASE_BLOCKER_SCOPE_RUNS_JSON='[]'
RELEASE_BLOCKER_SCOPE_PATHS_JSON='[]'
if [ "${SOURCE_KIND}" = "release_blocker" ]; then
	RELEASE_BLOCKER_REPORTER_RUN_ID="$(_pf '.reporter_run.run_id // ""')"
	if [[ "${RELEASE_BLOCKER_REPORTER_RUN_ID}" =~ ^[1-9][0-9]{0,19}$ ]]; then
		RELEASE_BLOCKER_REPORTER_RUN_FILE="${RUNTIME_DIR}/release_blocker_reporter_run.json"
		RELEASE_BLOCKER_REPORTER_RUN_RESULT="${RUNTIME_DIR}/release_blocker_reporter_run_result.json"
		if ! gh_api_json_to_file "${RELEASE_BLOCKER_REPORTER_RUN_FILE}" gh api --method GET "repos/${SOURCE_REPO}/actions/runs/${RELEASE_BLOCKER_REPORTER_RUN_ID}" 2>/dev/null \
			|| ! jq -e 'type == "object"' "${RELEASE_BLOCKER_REPORTER_RUN_FILE}" >/dev/null 2>&1; then
			printf '{}\n' > "${RELEASE_BLOCKER_REPORTER_RUN_FILE}" || true
		fi
		if python3 "${HEAL_PY}" verify-release-blocker-reporter-run --payload-json "${PAYLOAD_FILE}" --run-json "${RELEASE_BLOCKER_REPORTER_RUN_FILE}" \
			--max-age "${REPORT_MAX_AGE}" > "${RELEASE_BLOCKER_REPORTER_RUN_RESULT}" 2>/dev/null \
			&& jq -e '.ok == true and (.run_ref | type == "string") and (.scope_paths | type == "array")' "${RELEASE_BLOCKER_REPORTER_RUN_RESULT}" >/dev/null 2>&1; then
			RELEASE_BLOCKER_REPORTER_RUN_REF="$(jq -r '.run_ref' "${RELEASE_BLOCKER_REPORTER_RUN_RESULT}")"
			RELEASE_BLOCKER_SCOPE_RUNS_JSON="$(jq -c '[.run_ref]' "${RELEASE_BLOCKER_REPORTER_RUN_RESULT}")"
			RELEASE_BLOCKER_SCOPE_PATHS_JSON="$(jq -c '.scope_paths' "${RELEASE_BLOCKER_REPORTER_RUN_RESULT}")"
			log "release_blocker_reporter_run outcome=verified run=${RELEASE_BLOCKER_REPORTER_RUN_REF} producer=$(jq -r '.producer // ""' "${RELEASE_BLOCKER_REPORTER_RUN_RESULT}" | tr -cd 'A-Za-z0-9._-') fp=${FP} source=${SOURCE_LABEL}"
		else
			RELEASE_BLOCKER_REPORTER_RUN_REJECT="$(jq -r '.reason // ""' "${RELEASE_BLOCKER_REPORTER_RUN_RESULT}" 2>/dev/null | tr -cd 'a-z0-9_' | head -c 40 || true)"
			log "release_blocker_reporter_run outcome=rejected reason=${RELEASE_BLOCKER_REPORTER_RUN_REJECT:-verifier_error} run_id=${RELEASE_BLOCKER_REPORTER_RUN_ID} fp=${FP} source=${SOURCE_LABEL}"
		fi
	else
		log "release_blocker_reporter_run outcome=absent fp=${FP} source=${SOURCE_LABEL}"
	fi
	if _heal_intake_scope_guard_is_on && _heal_report_claimed_no_runs; then
		# Not silent: a blocker nobody hears about is the stuck state this
		# report exists to remove. Nothing is filed; the next tick retries.
		tg_send_msg "Release blocker report for ${BLOCKER_REASON:-unknown} could not be filed: no verifiable reporter run"$'\n'"Run: ${RUN_URL}" "WARNING" >/dev/null 2>&1 || true
		CLASSIFICATION="none"
		_heal_skip_scope_unavailable pre_diagnosis
	fi
fi

# _heal_release_blocker_gate_run_evidence (issue #10992)
#   A promote-cycle release blocker (cycle_stale, cycle_gate_unavailable,
#   cycle_held_untrusted_marker) whose producer evidence carries a whole
#   `gate_run=<id> gate_run_key=<last_run|run>` line gets the named gate run's
#   name, status, conclusion and times, plus each failed or cancelled job's
#   failed steps and queue delay (at most 20 jobs), in
#   RELEASE_BLOCKER_GATE_RUN_FILE. The diagnosis prompt and the issue body
#   show it, so the heal plan can verify or refute the cause instead of
#   answering UNVERIFIED (logs_unavailable). Every other report kind and
#   reason leaves the file empty and makes no call.
#   Fail open: a missing id or a failed read writes
#   `gate_run_evidence=unavailable reason=<token>` and the issue is filed as
#   today. Logs exactly one `release_blocker_gate_run outcome=<fetched|
#   unavailable> run=<id|none> reason=<token|none>` line when it applies.
#   Always returns 0.
RELEASE_BLOCKER_GATE_RUN_FILE="${RUNTIME_DIR}/release_blocker_gate_run.txt"
: > "${RELEASE_BLOCKER_GATE_RUN_FILE}" 2>/dev/null || true
_heal_release_blocker_gate_run_evidence()
{
	local gate_sel="" gate_id="" gate_key="" gate_reason=""
	local gate_run_json="${RUNTIME_DIR}/release_blocker_gate_run.json"
	local gate_jobs_json="${RUNTIME_DIR}/release_blocker_gate_run_jobs.json"
	[ "${SOURCE_KIND}" = "release_blocker" ] || return 0
	gate_sel="$(python3 "${HEAL_PY}" release-blocker-gate-run --payload-json "${PAYLOAD_FILE}" 2>/dev/null | head -n 1 || true)"
	# Empty: not a promote-cycle reason, so the issue is unchanged.
	[ -n "${gate_sel}" ] || return 0
	read -r gate_id gate_key _ <<< "${gate_sel}" || true
	if ! [[ "${gate_id}" =~ ^[1-9][0-9]{0,19}$ ]] || ! [[ "${gate_key}" =~ ^(last_run|run)$ ]]; then
		gate_reason="no_gate_run_id"
	else
		# §14 (unattended instructions) / CLAUDE.md §15 audit: at most 2 GETs per
		# release-blocker filing (the gate run, then its jobs), a single attempt
		# each, and none for any other heal kind or reason. No earlier intake call
		# reads this run: the reporter-run GET above reads the reporting run, and
		# the claim binding reads only run_refs, which promote-cycle reports leave
		# empty. This point is reached only on the `open` decision.
		if ! GH_RETRY_MAX_ATTEMPTS=1 gh_api_json_to_file "${gate_run_json}" gh api --method GET "repos/${SOURCE_REPO}/actions/runs/${gate_id}" 2>/dev/null; then
			gate_reason="run_unreadable"
		elif ! jq -e --arg id "${gate_id}" 'type == "object" and ((.id | tostring) == $id) and (.repository.full_name | type == "string")' "${gate_run_json}" >/dev/null 2>&1; then
			# Identity before the jobs read.
			gate_reason="run_malformed"
		elif ! jq -e --arg repo "${SOURCE_REPO}" '(.repository.full_name | ascii_downcase) == ($repo | ascii_downcase)' "${gate_run_json}" >/dev/null 2>&1; then
			gate_reason="other_repository"
		elif ! GH_RETRY_MAX_ATTEMPTS=1 gh_api_json_to_file "${gate_jobs_json}" gh api --method GET "repos/${SOURCE_REPO}/actions/runs/${gate_id}/jobs" -F per_page=100 2>/dev/null; then
			gate_reason="jobs_unreadable"
		fi
	fi
	if [ -n "${gate_reason}" ]; then
		python3 "${HEAL_PY}" render-gate-run-evidence --gate-run-id "${gate_id:-none}" --repo "${SOURCE_REPO}" \
			--unavailable-reason "${gate_reason}" > "${RELEASE_BLOCKER_GATE_RUN_FILE}" 2>/dev/null \
			|| printf 'gate_run_evidence=unavailable reason=%s\n' "${gate_reason}" > "${RELEASE_BLOCKER_GATE_RUN_FILE}" || true
		[[ "${gate_id}" =~ ^[1-9][0-9]{0,19}$ ]] || gate_id="none"
		log "release_blocker_gate_run outcome=unavailable run=${gate_id} reason=${gate_reason} fp=${FP} source=${SOURCE_LABEL}"
		return 0
	fi
	if ! python3 "${HEAL_PY}" render-gate-run-evidence --gate-run-id "${gate_id}" --gate-run-key "${gate_key}" --repo "${SOURCE_REPO}" \
		--run-json "${gate_run_json}" --jobs-json "${gate_jobs_json}" > "${RELEASE_BLOCKER_GATE_RUN_FILE}" 2>/dev/null \
		|| ! [ -s "${RELEASE_BLOCKER_GATE_RUN_FILE}" ]; then
		printf 'gate_run_evidence=unavailable reason=render_failed\n' > "${RELEASE_BLOCKER_GATE_RUN_FILE}" || true
		log "release_blocker_gate_run outcome=unavailable run=${gate_id} reason=render_failed fp=${FP} source=${SOURCE_LABEL}"
		return 0
	fi
	if grep -q '^gate_run_evidence=ok ' "${RELEASE_BLOCKER_GATE_RUN_FILE}" 2>/dev/null; then
		log "release_blocker_gate_run outcome=fetched run=${gate_id} reason=none fp=${FP} source=${SOURCE_LABEL}"
	else
		gate_reason="$(sed -n 's/^gate_run_evidence=unavailable reason=\([A-Za-z0-9_.-]*\).*/\1/p' "${RELEASE_BLOCKER_GATE_RUN_FILE}" 2>/dev/null | head -n 1 || true)"
		log "release_blocker_gate_run outcome=unavailable run=${gate_id} reason=${gate_reason:-render_failed} fp=${FP} source=${SOURCE_LABEL}"
	fi
	return 0
}
_heal_release_blocker_gate_run_evidence || log "warn release_blocker_gate_run_failed"

# Freeze the heal-scope inputs before the diagnosis prompt assembles any
# untrusted evidence (#6463): only validated report fields, authenticated run metadata
# and the ownership facts computed above. _open_issue reads this snapshot,
# never the diagnosis, so neither evidence nor a model verdict can widen it.
# self_workflows has three authenticated inputs: the verified runs' own and
# referenced workflow paths, the engine_fallback support paths, and (#8360,
# release and promotion sources only) the linked runs' workflow and script
# paths from API metadata and the scope-commit tree (_heal_scope_linked_paths
# below). An empty linked list leaves the snapshot byte-identical. Suspect-commit
# files (P4, _heal_scope_suspect_paths below) are a separate `suspect_files`
# key, present only when non-empty, so the switch off leaves it byte-identical.
SCOPE_INPUTS_FROZEN="${RUNTIME_DIR}/scope_inputs_frozen.json"
# Failing tests reported by the verified runs' own job logs (Q37: A): the
# render step resolves them to test files and the subjects they cover at the
# scope commit, so a CI heal may fix the code a test exercises instead of
# being confined to tests/**. Logs are run metadata, not diagnosis output.
FAILING_TESTS_JSON="$(python3 "${HEAL_PY}" heal-scope failing-tests --log-files "${LOG_DIR}"/run-*-job-*.txt 2>/dev/null || echo '{"names":[],"files":[]}')"
jq -e 'type == "object" and (.names | type == "array") and (.files | type == "array")' <<< "${FAILING_TESTS_JSON}" >/dev/null 2>&1 || FAILING_TESTS_JSON='{"names":[],"files":[]}'
# Slurp the verified run records through one jq filter. A failed jq call
# yields `[]` in place of its output: with no *.verified file (a report that
# names no run) jq still prints `[]` for the empty slurp and then exits 2 on
# the unmatched glob, so appending a fallback would leave two JSON documents
# for --argjson and the freeze would always fail.
_heal_slurp_verified_runs()
{
	local slurp_filter="$1" slurped_json=""
	slurped_json="$(jq -s "${slurp_filter}" "${LOG_DIR}"/*.verified 2>/dev/null)" || slurped_json='[]'
	printf '%s\n' "${slurped_json}"
}
# --- Linked runs: fetch half (#8248, #8360) ---------------------------------

# _heal_fetch_linked_runs
#   Selects the same-repository `actions/runs/<id>` links found in the failed
#   jobs' filtered logs (runs already in run_refs excluded, at most
#   MAX_LINKED_RUNS, newest mention last), then reads each run, checks its
#   identity and reads its jobs, before the heal-scope freeze. The files stay
#   under ${RUNTIME_DIR}/linked_runs/ (never ${LOG_DIR}) and the ids that passed
#   go to fetched_ids.txt, which _heal_scope_linked_paths and the render half
#   (_heal_collect_linked_runs, after the freeze) reuse, so no read repeats.
#   API budget (CLAUDE.md §15): the run and jobs reads are two of the 3 REST
#   calls per linked run; each makes a single attempt (GH_RETRY_MAX_ATTEMPTS=1).
#   Fails open: a failed, malformed or foreign read logs
#   `warn linked_run_skipped run=<id> reason=<token>` and the run is skipped.
#   Defaults keep the freeze block runnable on its own (_run_scope_freeze in
#   tests/test_workflow_failure_heal_scope_tests.py); the real intake sets every
#   variable before this point, so production behaviour is unchanged (#8377).
_heal_fetch_linked_runs()
{
	local linked_dir="${RUNTIME_DIR}/linked_runs"
	local fetched_ids_file="${RUNTIME_DIR}/linked_runs/fetched_ids.txt"
	local exclude_ids="" linked_json="" linked_id="" linked_run_file="" linked_jobs_file=""
	local -a parent_logs=()
	# A stale id list from an earlier call must never be reused.
	rm -f "${fetched_ids_file}"
	[ "${MAX_LINKED_RUNS:-0}" -gt 0 ] 2>/dev/null || return 0
	[ -s "${SUMMARIES_FILE:-}" ] || return 0
	mapfile -t parent_logs < <(jq -r '.[] | .log_file // empty' "${SUMMARIES_FILE:-}" 2>/dev/null)
	[ "${#parent_logs[@]}" -gt 0 ] || return 0
	exclude_ids="$(jq -r '[.run_refs[]?.run_id | tostring] | join(",")' "${PAYLOAD_FILE:-}" 2>/dev/null || true)"
	# --summaries-json (Refs #12667) only adds each entry's `parents` (the failed
	# jobs whose own log names the run); selection, order and cap are unchanged.
	linked_json="$(python3 "${HEAL_PY}" linked-runs --log-files "${parent_logs[@]}" --repo "${SOURCE_REPO}" \
		--exclude-run-ids "${exclude_ids}" --limit "${MAX_LINKED_RUNS:-0}" --summaries-json "${SUMMARIES_FILE:-}" 2>/dev/null)" || return 1
	jq -e 'type == "array" and length > 0' <<< "${linked_json}" >/dev/null 2>&1 || return 0
	mkdir -p "${linked_dir}" || return 1
	# Parent log map for _heal_scope_linked_run_scope; a failure leaves no map,
	# which only means no linked-run scope.
	rm -f "${linked_dir}/parent_log_map.json"
	jq -c '[.[] | {key: (.run_id | tostring), value: (.parents // [])}] | from_entries' <<< "${linked_json}" > "${linked_dir}/parent_log_map.json" 2>/dev/null \
		|| rm -f "${linked_dir}/parent_log_map.json"
	: > "${fetched_ids_file}" || return 1
	while IFS= read -r linked_id; do
		[[ "${linked_id}" =~ ^[0-9]+$ ]] || continue
		linked_run_file="${linked_dir}/run-${linked_id}.json"
		linked_jobs_file="${linked_dir}/run-${linked_id}-jobs.json"
		if ! GH_RETRY_MAX_ATTEMPTS=1 gh_api_json_to_file "${linked_run_file}" gh api --method GET "repos/${SOURCE_REPO}/actions/runs/${linked_id}" 2>/dev/null; then
			log "warn linked_run_skipped run=${linked_id} reason=run_unreadable"
			continue
		fi
		# Identity before the jobs read: the run must be this repository's.
		if ! jq -e --arg id "${linked_id}" 'type == "object" and ((.id | tostring) == $id) and (.repository.full_name | type == "string")' "${linked_run_file}" >/dev/null 2>&1; then
			log "warn linked_run_skipped run=${linked_id} reason=run_malformed"
			continue
		fi
		if ! jq -e --arg repo "${SOURCE_REPO}" '(.repository.full_name | ascii_downcase) == ($repo | ascii_downcase)' "${linked_run_file}" >/dev/null 2>&1; then
			log "warn linked_run_skipped run=${linked_id} reason=other_repository"
			continue
		fi
		if ! GH_RETRY_MAX_ATTEMPTS=1 gh_api_json_to_file "${linked_jobs_file}" gh api --method GET "repos/${SOURCE_REPO}/actions/runs/${linked_id}/jobs" -F per_page=100 2>/dev/null; then
			log "warn linked_run_skipped run=${linked_id} reason=jobs_unreadable"
			continue
		fi
		printf '%s\n' "${linked_id}" >> "${fetched_ids_file}"
	done < <(jq -r '.[].run_id' <<< "${linked_json}")
	return 0
}
_heal_fetch_linked_runs || log "warn linked_runs_failed"

# _heal_scope_linked_paths (#8360)
#   Sets LINKED_SCOPE_PATHS_JSON, the scope paths the linked runs add, and logs
#   exactly one `scope_linked outcome=<added|none|disabled|skipped> paths=<n>
#   runs=<n>` line. Only a workflow_run report of this repository whose
#   verified run is a release or promotion workflow (RELEASE_WORKFLOW_FILES)
#   qualifies; `heal-scope linked-workflow-paths` takes each cached run's
#   workflow file (API `.path`), the reusable workflows it calls (one hop) and
#   the scripts its failed or longest step runs, from the tree at HEAD_SHA (the
#   commit _open_issue renders the scope against), at most
#   HEAL_SCOPE_LINKED_PATHS_MAX (12). The freeze below then keeps only as many
#   as fit in the 12 explicit slots ahead of the 8-subject reserve that the
#   source workflow, engine and crash paths leave free (#6907/#6916). No REST
#   call: a missing HEAD_SHA commit gets the same git fetch _open_issue makes.
#   Fails open: any failure leaves `[]`, today's scope.
#   WORKFLOW_HEAL_SCOPE_LINKED_WORKFLOWS_ENABLED=false skips the helper.
#   Defaults keep the freeze block runnable on its own (_run_scope_freeze); the
#   real intake sets every variable it reads. An unset SOURCE_KIND or SELF_REPO
#   only fails the eligibility check, so it never widens the scope (#8377).
LINKED_SCOPE_PATHS_JSON='[]'
_heal_scope_linked_paths()
{
	local linked_dir="${RUNTIME_DIR}/linked_runs"
	local fetched_ids_file="${RUNTIME_DIR}/linked_runs/fetched_ids.txt"
	local linked_id="" scope_linked_out="" scope_linked_outcome="skipped" scope_linked_paths='[]' scope_linked_runs=0
	local scope_linked_sources='[]' scope_linked_count=0
	local scope_linked_switch="${SCOPE_LINKED_WORKFLOWS_ENABLED:-true}" scope_linked_self_repo="${SELF_REPO:-}"
	local scope_linked_source_kind="${SOURCE_KIND:-}"
	local -a scope_linked_pairs=() scope_linked_source_paths=()
	LINKED_SCOPE_PATHS_JSON='[]'
	if [ -s "${fetched_ids_file}" ]; then
		while IFS= read -r linked_id; do
			[[ "${linked_id}" =~ ^[0-9]+$ ]] || continue
			scope_linked_pairs+=(--run-json "${linked_dir}/run-${linked_id}.json" --jobs-json "${linked_dir}/run-${linked_id}-jobs.json")
			scope_linked_runs=$((scope_linked_runs + 1))
		done < "${fetched_ids_file}"
	fi
	if [ "${scope_linked_switch,,}" = "false" ]; then
		scope_linked_outcome="disabled"
	elif [ "${scope_linked_source_kind}" = workflow_run ] && [ -n "${scope_linked_self_repo}" ] && [ "${SOURCE_REPO,,}" = "${scope_linked_self_repo,,}" ] && [[ "${HEAD_SHA:-}" =~ ^[0-9a-f]{40}$ ]]; then
		if ! git rev-parse --verify --quiet "${HEAD_SHA}^{commit}" >/dev/null 2>&1; then
			_git_fetch_ownership_refs "${HEAD_SHA}" || true
		fi
		if git rev-parse --verify --quiet "${HEAD_SHA}^{commit}" >/dev/null 2>&1; then
			scope_linked_sources="$(_heal_slurp_verified_runs '[.[] | .path | select(type == "string" and . != "")] | unique')"
			mapfile -t scope_linked_source_paths < <(jq -r '.[]? | strings' <<< "${scope_linked_sources}" 2>/dev/null)
			if scope_linked_out="$(python3 "${HEAL_PY}" heal-scope linked-workflow-paths --checkout . --ref "${HEAD_SHA}" \
				--repo "${SOURCE_REPO}" --self-repo "${scope_linked_self_repo}" --source-kind "${scope_linked_source_kind}" --source-repo "${SOURCE_REPO}" \
				--enabled "${scope_linked_switch}" --source-workflow-paths "${scope_linked_source_paths[@]}" "${scope_linked_pairs[@]}" 2>/dev/null)" \
				&& jq -e '(.paths | type == "array") and all(.paths[]; type == "string") and (.outcome | type == "string")' <<< "${scope_linked_out}" >/dev/null 2>&1; then
				scope_linked_outcome="$(jq -r '.outcome' <<< "${scope_linked_out}" | tr -cd 'a-z' | head -c 20)"
				case "${scope_linked_outcome}" in
					added|none|skipped|disabled) scope_linked_paths="$(jq -c '.paths' <<< "${scope_linked_out}")" ;;
					*) scope_linked_outcome="skipped" ;;
				esac
			fi
		fi
	fi
	scope_linked_count="$(jq 'length' <<< "${scope_linked_paths}" 2>/dev/null || echo 0)"
	LINKED_SCOPE_PATHS_JSON="${scope_linked_paths}"
	log "scope_linked outcome=${scope_linked_outcome} paths=${scope_linked_count} runs=${scope_linked_runs}"
	return 0
}
_heal_scope_linked_paths || { LINKED_SCOPE_PATHS_JSON='[]'; log "scope_linked outcome=skipped paths=0 runs=0"; }
jq -e 'type == "array" and all(.[]; type == "string")' <<< "${LINKED_SCOPE_PATHS_JSON}" >/dev/null 2>&1 || LINKED_SCOPE_PATHS_JSON='[]'

# _heal_scope_linked_run_scope (P1, Refs #12667)
#   Sets LINKED_RUN_SCOPE_WORKFLOWS_JSON and LINKED_RUN_SCOPE_RUNS_JSON from the
#   linked runs that pass every provenance rule of `heal-scope linked-scope`
#   (named in a failed job's own log, this repository's run, conclusion
#   failure / cancelled / timed_out, created inside that job's window, same
#   triggering actor as the parent, self-repo heal). Reads only the cached
#   files: ${RUNTIME_DIR}/linked_runs/ (fetched_ids.txt, parent_log_map.json,
#   run-<id>.json, -jobs.json) and the run loop's ${LOG_DIR}/run-<id>-info.json
#   and -jobs.json copies. No gh or API call (CLAUDE.md §14). The run room is 3
#   minus the unique parent, engine and blocker refs, so runs= never exceeds
#   what _heal_scope_marker_shape_ok accepts; a run that does not fit is logged
#   `reason=run_cap` by the helper and left out with its paths. Only with the
#   switch on, a self-repo report and at least one qualifying run, it writes
#   ${RUNTIME_DIR}/linked_scope.json (0444), which the script closure reads as
#   extra seeds. A stale file is always removed first. Fails open: any failure
#   leaves both lists `[]` and no file, today's scope. Defaults keep the freeze
#   block runnable on its own (_run_scope_freeze, #8377).
LINKED_RUN_SCOPE_WORKFLOWS_JSON='[]'
LINKED_RUN_SCOPE_RUNS_JSON='[]'
LINKED_RUN_SCOPE_FILE="${RUNTIME_DIR}/linked_scope.json"
_heal_scope_linked_run_scope()
{
	local linked_run_scope_dir="${RUNTIME_DIR}/linked_runs"
	local linked_run_scope_switch="${LINKED_RUN_SCOPE_ENABLED:-true}" linked_run_scope_self_repo="${SELF_REPO:-}"
	local linked_run_scope_source_repo="${SOURCE_REPO:-}"
	local linked_run_scope_verified="" linked_run_scope_run_id="" linked_run_scope_parent_refs='[]' linked_run_scope_room=0
	local linked_run_scope_out=""
	local -a linked_run_scope_pairs=()
	LINKED_RUN_SCOPE_WORKFLOWS_JSON='[]'
	LINKED_RUN_SCOPE_RUNS_JSON='[]'
	LINKED_RUN_SCOPE_FILE="${RUNTIME_DIR}/linked_scope.json"
	rm -f "${LINKED_RUN_SCOPE_FILE}"
	[ -s "${linked_run_scope_dir}/fetched_ids.txt" ] || return 0
	[ -s "${linked_run_scope_dir}/parent_log_map.json" ] || return 0
	for linked_run_scope_verified in "${LOG_DIR:-}"/*.verified; do
		[ -f "${linked_run_scope_verified}" ] || continue
		linked_run_scope_run_id="$(jq -r '(.run_id // "") | tostring' "${linked_run_scope_verified}" 2>/dev/null || true)"
		[[ "${linked_run_scope_run_id}" =~ ^[1-9][0-9]{0,19}$ ]] || continue
		if [ -s "${LOG_DIR:-}/run-${linked_run_scope_run_id}-info.json" ] && [ -s "${LOG_DIR:-}/run-${linked_run_scope_run_id}-jobs.json" ]; then
			linked_run_scope_pairs+=(--parent-run-json "${LOG_DIR:-}/run-${linked_run_scope_run_id}-info.json" --parent-jobs-json "${LOG_DIR:-}/run-${linked_run_scope_run_id}-jobs.json")
		fi
	done
	# The same parent refs the freeze writes to runs=.
	linked_run_scope_parent_refs="$(jq -cn --argjson runs "$(_heal_slurp_verified_runs '[.[] | select(.run_id != null) | "'"${linked_run_scope_source_repo}"'" + ":" + (.run_id | tostring)] | unique')" \
		--argjson engine_runs "${ENGINE_SCOPE_RUNS_JSON:-[]}" --argjson blocker_runs "${RELEASE_BLOCKER_SCOPE_RUNS_JSON:-[]}" \
		'($runs + $engine_runs + $blocker_runs) | unique' 2>/dev/null)" || linked_run_scope_parent_refs=''
	jq -e 'type == "array"' <<< "${linked_run_scope_parent_refs}" >/dev/null 2>&1 || return 0
	linked_run_scope_room="$(jq -r '[3 - length, 0] | max' <<< "${linked_run_scope_parent_refs}" 2>/dev/null || echo 0)"
	[[ "${linked_run_scope_room}" =~ ^[0-3]$ ]] || linked_run_scope_room=0
	# stderr reaches the job log: one `linked_run_scope` line per linked run.
	linked_run_scope_out="$(python3 "${HEAL_PY:-}" heal-scope linked-scope --linked-dir "${linked_run_scope_dir}" \
		--parent-log-map "${linked_run_scope_dir}/parent_log_map.json" --repo "${linked_run_scope_source_repo}" \
		--self-repo "${linked_run_scope_self_repo}" --enabled "${linked_run_scope_switch}" --max-runs "${linked_run_scope_room}" \
		"${linked_run_scope_pairs[@]}")" || return 0
	[ "${linked_run_scope_switch}" = "true" ] || return 0
	[ -n "${linked_run_scope_self_repo}" ] && [ "${linked_run_scope_source_repo,,}" = "${linked_run_scope_self_repo,,}" ] || return 0
	jq -e --argjson room "${linked_run_scope_room}" '.schema == "heal_linked_scope.v1" and (.runs | type == "array") and (.runs | length) > 0 and (.runs | length) <= $room
		and all(.runs[]; (.ref | type == "string" and test("^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+:[1-9][0-9]*$")) and (.workflow_paths | type == "array") and all(.workflow_paths[]; type == "string"))' \
		<<< "${linked_run_scope_out}" >/dev/null 2>&1 || return 0
	printf '%s\n' "${linked_run_scope_out}" > "${LINKED_RUN_SCOPE_FILE}" && chmod 0444 "${LINKED_RUN_SCOPE_FILE}" || { rm -f "${LINKED_RUN_SCOPE_FILE}"; return 0; }
	LINKED_RUN_SCOPE_WORKFLOWS_JSON="$(jq -c '[.runs[].workflow_paths[]] | reduce .[] as $p ([]; if index([$p]) then . else . + [$p] end)' <<< "${linked_run_scope_out}" 2>/dev/null || echo '[]')"
	LINKED_RUN_SCOPE_RUNS_JSON="$(jq -c '[.runs[].ref]' <<< "${linked_run_scope_out}" 2>/dev/null || echo '[]')"
	return 0
}
_heal_scope_linked_run_scope || { LINKED_RUN_SCOPE_WORKFLOWS_JSON='[]'; LINKED_RUN_SCOPE_RUNS_JSON='[]'; rm -f "${RUNTIME_DIR}/linked_scope.json"; }
jq -e 'type == "array" and all(.[]; type == "string")' <<< "${LINKED_RUN_SCOPE_WORKFLOWS_JSON:-[]}" >/dev/null 2>&1 || LINKED_RUN_SCOPE_WORKFLOWS_JSON='[]'
jq -e 'type == "array" and length <= 3 and all(.[]; type == "string")' <<< "${LINKED_RUN_SCOPE_RUNS_JSON:-[]}" >/dev/null 2>&1 || LINKED_RUN_SCOPE_RUNS_JSON='[]'

# _heal_scope_suspect_paths (P4 of the heal evidence plan, Refs #8434)
#   Behind WORKFLOW_HEAL_SUSPECT_SCOPE_ENABLED (only the literal 'true'), sets
#   SUSPECT_SCOPE_PATHS_JSON to files changed between the failing workflow's
#   last green run and HEAD_SHA, through `workflow_failure_heal.py
#   suspect-scope`. They come from the GitHub compare files[] (authenticated
#   API metadata, never logs or the diagnosis): only `filename` (never
#   `previous_filename`), no `removed` row, _safe_heal_path, under scripts/,
#   .github/workflows/, workflow-templates/ or prompts/, never under a
#   top-level .github/ai/ or .claude/ (workflow-templates/.claude/... is under
#   workflow-templates/ and allowed: the prefixes are anchored at the repo
#   root), a regular file at HEAD_SHA, at most 8 ranked by `changes`. HEAD_SHA
#   is the commit _open_issue renders a workflow_run scope against; other
#   source kinds render at WRAPPER_SHA, the default branch or
#   PAYLOAD_SCRIPT_REF, where render_heal_scope_marker drops a suspect path
#   missing at that ref (the scope can only shrink, never widen). The freeze below stores them as
#   the separate `suspect_files` key; render_heal_scope_marker ranks them after
#   the 8-subject reserve and before changed_files, under the unchanged 20 cap.
#   Only a report of this repository whose verified run at HEAD_SHA has a
#   same-repository head qualifies: a fork's compare range must never pick the
#   pipeline files a healer may edit.
#   Batching contract (CLAUDE.md §14): 0 REST calls when P3's compare files
#   (SUSPECT_COMPARE_FILES_FILE) are present; otherwise at most 2 single-attempt
#   GETs inside the helper (the last-green lookup and one compare). P3's suspect
#   step runs after the freeze, so today the helper makes the 2 calls and writes
#   SUSPECT_SCOPE_HANDOFF_FILE, which _heal_build_suspect_commits reuses instead
#   of repeating them. Logs exactly one
#   `suspect_scope outcome=<added|none|partial|skipped> reason=<token> paths=<n> calls=<n> source=<p3|fetched|none>`
#   line when switched on, and nothing (no call, no file, no line) when off.
#   Fails open: any failure leaves `[]`, today's scope. Defaults keep the
#   freeze block runnable on its own (_run_scope_freeze, #8377).
SUSPECT_SCOPE_PATHS_JSON='[]'
_heal_scope_suspect_skip()
{
	log "suspect_scope outcome=skipped reason=$1 paths=0 calls=0 source=none"
}
_heal_scope_suspect_paths()
{
	local suspect_scope_switch="${SUSPECT_SCOPE_ENABLED:-false}"
	local suspect_scope_dir="${RUNTIME_DIR}/suspect_scope"
	local suspect_scope_handoff="${SUSPECT_SCOPE_HANDOFF_FILE:-${RUNTIME_DIR}/suspect_scope/handoff.json}"
	local suspect_scope_self_repo="${SELF_REPO:-}" suspect_scope_source_repo="${SOURCE_REPO:-}" suspect_scope_sha="${HEAD_SHA:-}"
	local suspect_scope_run_id="" suspect_scope_info="" suspect_scope_workflow_id="" suspect_scope_before="" suspect_scope_branch=""
	local suspect_scope_out="" suspect_scope_outcome="" suspect_scope_reason="" suspect_scope_calls="" suspect_scope_source=""
	local suspect_scope_paths='[]' suspect_scope_count=0
	local -a suspect_scope_args=()
	SUSPECT_SCOPE_PATHS_JSON='[]'
	[ "${suspect_scope_switch}" = true ] || return 0
	rm -rf "${suspect_scope_dir}"
	rm -f "${suspect_scope_handoff}"
	if [ -z "${suspect_scope_self_repo}" ] || [ "${suspect_scope_source_repo,,}" != "${suspect_scope_self_repo,,}" ]; then
		_heal_scope_suspect_skip consumer_report
		return 0
	fi
	if ! [[ "${suspect_scope_sha}" =~ ^[0-9a-f]{40}$ ]]; then
		_heal_scope_suspect_skip invalid_input
		return 0
	fi
	# The verified run at HEAD_SHA (saved run JSON, no call), selected the same
	# way as _heal_build_suspect_commits.
	if [ -s "${SUMMARIES_FILE:-}" ]; then
		while IFS= read -r suspect_scope_run_id; do
			[[ "${suspect_scope_run_id}" =~ ^[0-9]+$ ]] || continue
			[ -s "${LOG_DIR:-}/run-${suspect_scope_run_id}-info.json" ] || continue
			if jq -e --arg sha "${suspect_scope_sha}" '.head_sha == $sha' "${LOG_DIR:-}/run-${suspect_scope_run_id}-info.json" >/dev/null 2>&1; then
				suspect_scope_info="${LOG_DIR:-}/run-${suspect_scope_run_id}-info.json"
				break
			fi
		done < <(jq -r '.[] | (.run_id // empty) | tostring' "${SUMMARIES_FILE}" 2>/dev/null)
	fi
	if [ -z "${suspect_scope_info}" ]; then
		_heal_scope_suspect_skip run_unavailable
		return 0
	fi
	if ! jq -e --arg repo "${suspect_scope_source_repo}" '((.head_repository.full_name // "") | ascii_downcase) == ($repo | ascii_downcase)' "${suspect_scope_info}" >/dev/null 2>&1; then
		_heal_scope_suspect_skip foreign_head
		return 0
	fi
	if ! git rev-parse --verify --quiet "${suspect_scope_sha}^{commit}" >/dev/null 2>&1 && declare -F _git_fetch_ownership_refs >/dev/null 2>&1; then
		_git_fetch_ownership_refs "${suspect_scope_sha}" || true
	fi
	if ! git rev-parse --verify --quiet "${suspect_scope_sha}^{commit}" >/dev/null 2>&1; then
		_heal_scope_suspect_skip scope_commit_unavailable
		return 0
	fi
	suspect_scope_workflow_id="$(jq -r '(.workflow_id // "") | tostring' "${suspect_scope_info}" 2>/dev/null || true)"
	suspect_scope_before="$(jq -r '.created_at // ""' "${suspect_scope_info}" 2>/dev/null || true)"
	[[ "${suspect_scope_workflow_id}" =~ ^[1-9][0-9]{0,19}$ ]] || suspect_scope_workflow_id=""
	[[ "${suspect_scope_before}" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?Z$ ]] || suspect_scope_before=""
	# Reject a branch name outside the accepted set instead of stripping it.
	if [[ "${HEAD_BRANCH:-}" =~ ^[A-Za-z0-9._/-]{1,255}$ ]]; then
		suspect_scope_branch="${HEAD_BRANCH}"
	fi
	if [ -n "${SUSPECT_COMPARE_FILES_FILE:-}" ] && [ -s "${SUSPECT_COMPARE_FILES_FILE}" ]; then
		suspect_scope_args+=(--compare-files-json "${SUSPECT_COMPARE_FILES_FILE}")
	fi
	mkdir -p "${suspect_scope_dir}" "$(dirname "${suspect_scope_handoff}")" || return 1
	if ! suspect_scope_out="$(GH_RETRY_MAX_ATTEMPTS=1 python3 "${HEAL_PY}" suspect-scope --repo "${suspect_scope_source_repo}" \
		--failing-sha "${suspect_scope_sha}" --workflow-id "${suspect_scope_workflow_id}" --branch "${suspect_scope_branch}" \
		--before "${suspect_scope_before}" --checkout . --ref "${suspect_scope_sha}" \
		--paths-out "${suspect_scope_dir}/paths.json" --handoff-out "${suspect_scope_handoff}" "${suspect_scope_args[@]}" 2>/dev/null)" \
		|| ! jq -e 'type == "object" and (.outcome | type == "string")' <<< "${suspect_scope_out}" >/dev/null 2>&1; then
		rm -f "${suspect_scope_handoff}"
		log "suspect_scope outcome=partial reason=helper_failed paths=0 calls=0 source=none"
		return 0
	fi
	suspect_scope_outcome="$(jq -r '.outcome' <<< "${suspect_scope_out}" | tr -cd 'a-z' | head -c 20 || true)"
	case "${suspect_scope_outcome}" in added|none|partial|skipped) ;; *) suspect_scope_outcome="partial" ;; esac
	suspect_scope_reason="$(jq -r '.reason // ""' <<< "${suspect_scope_out}" | tr -cd 'a-z_' | head -c 40 || true)"
	[ -n "${suspect_scope_reason}" ] || suspect_scope_reason="malformed"
	suspect_scope_calls="$(jq -r '(.calls // 0) | tostring' <<< "${suspect_scope_out}" 2>/dev/null | tr -cd '0-9' | head -c 3 || true)"
	if [ "${suspect_scope_reason}" = helper_failed ]; then
		# Keep the helper's call count: GETs made before a failed output write still count.
		rm -f "${suspect_scope_handoff}"
		log "suspect_scope outcome=partial reason=helper_failed paths=0 calls=${suspect_scope_calls:-0} source=none"
		return 0
	fi
	suspect_scope_source="$(jq -r '.source // ""' <<< "${suspect_scope_out}" 2>/dev/null | tr -cd 'a-z0-9' | head -c 10 || true)"
	case "${suspect_scope_source}" in p3|fetched|none) ;; *) suspect_scope_source="none" ;; esac
	if ! suspect_scope_paths="$(jq -c 'if type == "array" and length <= 8 and all(.[]; type == "string") then . else error("invalid") end' "${suspect_scope_dir}/paths.json" 2>/dev/null)" \
		|| [ -z "${suspect_scope_paths}" ]; then
		suspect_scope_paths='[]'
		if [ "${suspect_scope_outcome}" = added ]; then
			suspect_scope_outcome="partial"
			suspect_scope_reason="malformed"
		fi
	fi
	suspect_scope_count="$(jq 'length' <<< "${suspect_scope_paths}" 2>/dev/null || echo 0)"
	SUSPECT_SCOPE_PATHS_JSON="${suspect_scope_paths}"
	log "suspect_scope outcome=${suspect_scope_outcome} reason=${suspect_scope_reason} paths=${suspect_scope_count} calls=${suspect_scope_calls:-0} source=${suspect_scope_source}"
	return 0
}
_heal_scope_suspect_paths || { SUSPECT_SCOPE_PATHS_JSON='[]'; log "suspect_scope outcome=partial reason=helper_failed paths=0 calls=0 source=none"; }
jq -e 'type == "array" and length <= 8 and all(.[]; type == "string")' <<< "${SUSPECT_SCOPE_PATHS_JSON:-[]}" >/dev/null 2>&1 || SUSPECT_SCOPE_PATHS_JSON='[]'

# _heal_scope_source_step_scripts (AUD-003, Refs #11209)
#   Sets STEP_SCRIPTS_SCOPE_JSON to the scripts/<name>.(sh|py) and
#   prompts/<name>.txt files the failing source run's own step runs, so a
#   failing review/autofix, resolver or pre-push step widens the frozen scope to
#   the files it actually runs instead of holding planning at
#   heal_scope_plan_out_of_scope. Only a report of this repository qualifies
#   (the step scripts join self_workflows only). `heal-scope step-scripts`
#   reuses the #8360 helpers: the verified run's first failed step (else its
#   longest), matched by exact name in the run's workflow and its one-hop
#   `uses:` callee, read from the tree at the ref _open_issue renders the scope
#   against, resolved to a commit. Every path must pass _safe_heal_path and be a
#   regular file there; at most HEAL_SCOPE_STEP_SCRIPTS_MAX (4). The run and
#   jobs JSON are the files the run loop already cached (${LOG_DIR}/run-<id>-
#   info.json and -jobs.json): no gh or API call (CLAUDE.md §14); a missing
#   commit gets the same git fetch _open_issue makes. Prints exactly one
#   `HEAL_SCOPE_STEP_SCRIPTS outcome=<added|none|disabled> count=<n>` line to
#   stdout (count is before the freeze trims for room). Fails open: any failure
#   leaves `[]`, today's scope. HEAL_SCOPE_STEP_SCRIPTS_ENABLED=false (any case)
#   turns it off. Defaults keep the freeze block runnable on its own
#   (_run_scope_freeze, #8377).
#   Consumer step helpers (AUD-001, #12103): with HEAL_SCOPE_STEP_HELPERS_ENABLED
#   on (default "true"; "false", any case, turns it off) a consumer report also
#   qualifies: the failed step is matched in this repository's reusable workflow
#   from the cached run's referenced_workflows (never the consumer's wrapper), and
#   the helpers its scripts name (one hop) fill the same 4 slots. The cached,
#   filtered job logs (${LOG_DIR}/run-<id>-job-<job>.txt) only rank the trusted
#   candidates; no gh or API call. Logs one `WORKFLOW_HEAL scope_step_helpers
#   added=<n> skipped=<reason>` line for a consumer report only.
#   Script closure (P2, #12242): with WORKFLOW_HEAL_SCRIPT_CLOSURE_ENABLED on
#   (default "true"; unset, empty or "true", any case, is on; "false" is off; any
#   other value is off with one ::warning::) a self-repo report's step scripts
#   also lead to the top-level scripts they source, run or import, breadth-first
#   to depth 3 with at most 200 `git show` reads at the same scope commit, in the
#   same Python call. Only runs that are not pull-request runs, whose head is not
#   a fork and whose head branch is the default branch, stable or
#   promote-candidate seed it. Sets CLOSURE_SCOPE_JSON (at most 20 paths) and
#   CLOSURE_SCOPE_RESERVE (WORKFLOW_HEAL_SCRIPT_CLOSURE_RESERVE, default 10,
#   clamped to 0-20; a non-number is 10 with one ::warning::), and logs one
#   `WORKFLOW_HEAL scope_closure outcome=<added|none|disabled|skipped> count=<n>
#   reads=<n> reason=<token>` line for a self-repo report. No gh or API call.
STEP_SCRIPTS_SCOPE_JSON='[]'
CLOSURE_SCOPE_JSON='[]'
CLOSURE_SCOPE_RESERVE=10
_heal_scope_source_step_scripts()
{
	local step_scripts_switch="${HEAL_SCOPE_STEP_SCRIPTS_ENABLED:-true}"
	local step_scripts_self_repo="${SELF_REPO:-}" step_scripts_source_repo="${SOURCE_REPO:-}"
	local step_scripts_ref="" step_scripts_rev="" step_scripts_sha="" step_scripts_verified="" step_scripts_run_id=""
	local step_scripts_out="" step_scripts_outcome="none" step_scripts_paths='[]' step_scripts_count=0
	local -a step_scripts_pairs=()
	local step_helpers_switch="${HEAL_SCOPE_STEP_HELPERS_ENABLED:-true}" step_helpers_consumer=false
	local step_helpers_log="" step_helpers_added=0 step_helpers_skipped="none"
	local -a step_helpers_logs=() step_helpers_args=()
	local script_closure_switch="${WORKFLOW_HEAL_SCRIPT_CLOSURE_ENABLED:-true}"
	local script_closure_reserve="${WORKFLOW_HEAL_SCRIPT_CLOSURE_RESERVE:-10}"
	local script_closure_on=true script_closure_self=false script_closure_paths='[]' script_closure_count=0
	local script_closure_reads=0 script_closure_reason="none" script_closure_outcome="none"
	local script_closure_default_branch="${PROVENANCE_DEFAULT_BRANCH:-${WORKFLOW_HEAL_DEFAULT_BRANCH:-}}"
	# The closure applies to self-repo reports only, so only they warn about its settings.
	local script_closure_warn=false
	if [ -n "${step_scripts_self_repo}" ] && [ "${step_scripts_source_repo,,}" = "${step_scripts_self_repo,,}" ]; then script_closure_warn=true; fi
	STEP_SCRIPTS_SCOPE_JSON='[]'
	CLOSURE_SCOPE_JSON='[]'
	CLOSURE_SCOPE_RESERVE=10
	if [ "${step_scripts_switch,,}" = "false" ]; then
		echo "HEAL_SCOPE_STEP_SCRIPTS outcome=disabled count=0"
		return 0
	fi
	# Script closure (#12242): the helper carries its own defaults (CLAUDE.md §8).
	case "${script_closure_switch,,}" in
		true) ;;
		false) script_closure_on=false ;;
		*)
			script_closure_on=false
			[ "${script_closure_warn}" != true ] || echo "::warning::WORKFLOW_HEAL scope_closure outcome=disabled reason=invalid_switch: WORKFLOW_HEAL_SCRIPT_CLOSURE_ENABLED is neither true nor false, so the script closure is off." >&2
			;;
	esac
	if ! [[ "${script_closure_reserve}" =~ ^[0-9]{1,3}$ ]]; then
		[ "${script_closure_warn}" != true ] || [ "${script_closure_on}" != true ] || echo "::warning::WORKFLOW_HEAL scope_closure reason=invalid_reserve: WORKFLOW_HEAL_SCRIPT_CLOSURE_RESERVE is not a whole number from 0 to 20, so 10 is used." >&2
		script_closure_reserve=10
	fi
	script_closure_reserve=$((10#${script_closure_reserve}))
	[ "${script_closure_reserve}" -gt 20 ] && script_closure_reserve=20
	CLOSURE_SCOPE_RESERVE="${script_closure_reserve}"
	script_closure_default_branch="$(printf '%s' "${script_closure_default_branch}" | tr -cd 'A-Za-z0-9._/-' | head -c 255)"
	if [ -z "${step_scripts_self_repo}" ] || [ -z "${step_scripts_source_repo}" ]; then
		echo "HEAL_SCOPE_STEP_SCRIPTS outcome=none count=0"
		return 0
	fi
	if [ "${step_scripts_source_repo,,}" != "${step_scripts_self_repo,,}" ]; then
		# AUD-001: a consumer report qualifies only with the step-helpers switch on.
		if [ "${step_helpers_switch,,}" = "false" ]; then
			echo "HEAL_SCOPE_STEP_SCRIPTS outcome=none count=0"
			log "scope_step_helpers added=0 skipped=disabled" || true
			return 0
		fi
		step_helpers_consumer=true
	else
		script_closure_self=true
	fi
	# The verified runs' cached run and jobs JSON; none means no ref fetch either.
	for step_scripts_verified in "${LOG_DIR:-}"/*.verified; do
		[ -f "${step_scripts_verified}" ] || continue
		step_scripts_run_id="$(jq -r '(.run_id // "") | tostring' "${step_scripts_verified}" 2>/dev/null || true)"
		[[ "${step_scripts_run_id}" =~ ^[1-9][0-9]{0,19}$ ]] || continue
		if [ -s "${LOG_DIR:-}/run-${step_scripts_run_id}-info.json" ] && [ -s "${LOG_DIR:-}/run-${step_scripts_run_id}-jobs.json" ]; then
			step_scripts_pairs+=(--run-json "${LOG_DIR:-}/run-${step_scripts_run_id}-info.json" --jobs-json "${LOG_DIR:-}/run-${step_scripts_run_id}-jobs.json")
			# AUD-001: the run's filtered job logs already on disk rank helpers only.
			if [ "${step_helpers_consumer}" = true ]; then
				for step_helpers_log in "${LOG_DIR:-}/run-${step_scripts_run_id}-job-"*.txt; do
					if [ -f "${step_helpers_log}" ] && [ ! -L "${step_helpers_log}" ]; then
						step_helpers_logs+=("${step_helpers_log}")
					fi
				done
			fi
		fi
	done
	if [ "${#step_scripts_pairs[@]}" -eq 0 ]; then
		echo "HEAL_SCOPE_STEP_SCRIPTS outcome=none count=0"
		if [ "${step_helpers_consumer}" = true ]; then log "scope_step_helpers added=0 skipped=no_cached_run" || true; fi
		if [ "${script_closure_self}" = true ]; then log "scope_closure outcome=$([ "${script_closure_on}" = true ] && echo none || echo disabled) count=0 reads=0 reason=$([ "${script_closure_on}" = true ] && echo no_cached_run || echo disabled)" || true; fi
		return 0
	fi
	# The same ref choice as _open_issue's checkout_ref (the scope commit).
	step_scripts_ref="${WRAPPER_SHA:-${TARGET_BRANCH_DEFAULT:-stable}}"
	if [ "${SOURCE_KIND:-}" = workflow_run ]; then step_scripts_ref="${HEAD_SHA:-${TARGET_BRANCH_DEFAULT:-stable}}"; fi
	if [ "${SOURCE_KIND:-}" = autofix_failure ] && [ -n "${PAYLOAD_SCRIPT_REF:-}" ]; then step_scripts_ref="${PAYLOAD_SCRIPT_REF}"; fi
	if [[ "${step_scripts_ref}" =~ ^[0-9a-f]{40}$ ]]; then
		step_scripts_rev="${step_scripts_ref}"
		if ! git rev-parse --verify --quiet "${step_scripts_rev}^{commit}" >/dev/null 2>&1 && declare -F _git_fetch_ownership_refs >/dev/null 2>&1; then
			_git_fetch_ownership_refs "${step_scripts_rev}" || true
		fi
	elif [[ "${step_scripts_ref}" =~ ^[A-Za-z0-9._/-]+$ ]] && git check-ref-format --branch "${step_scripts_ref}" >/dev/null 2>&1; then
		step_scripts_rev="refs/remotes/origin/${step_scripts_ref}"
		if declare -F _git_fetch_ownership_refs >/dev/null 2>&1; then
			_git_fetch_ownership_refs "+refs/heads/${step_scripts_ref}:refs/remotes/origin/${step_scripts_ref}" || true
		fi
	fi
	if [ -n "${step_scripts_rev}" ]; then
		step_scripts_sha="$(git rev-parse --verify --quiet "${step_scripts_rev}^{commit}" 2>/dev/null || true)"
	fi
	if ! [[ "${step_scripts_sha}" =~ ^[0-9a-f]{40}$ ]]; then
		echo "HEAL_SCOPE_STEP_SCRIPTS outcome=none count=0"
		if [ "${step_helpers_consumer}" = true ]; then log "scope_step_helpers added=0 skipped=ref_unresolved" || true; fi
		if [ "${script_closure_self}" = true ]; then log "scope_closure outcome=$([ "${script_closure_on}" = true ] && echo none || echo disabled) count=0 reads=0 reason=$([ "${script_closure_on}" = true ] && echo ref_unresolved || echo disabled)" || true; fi
		return 0
	fi
	step_helpers_args=(--helpers-enabled "${step_helpers_switch}")
	# Script closure (#12242): self-repo reports only; the Python side ignores it for a consumer.
	if [ "${script_closure_self}" = true ] && [ "${script_closure_on}" = true ]; then
		step_helpers_args+=(--closure-enabled true --default-branch "${script_closure_default_branch}")
		# Linked-run scope (Refs #12667): qualifying linked runs seed the same walk.
		if [ -f "${RUNTIME_DIR:-}/linked_scope.json" ] && [ ! -L "${RUNTIME_DIR:-}/linked_scope.json" ] && [ -s "${RUNTIME_DIR:-}/linked_scope.json" ]; then
			# --closure-known-json: the #8360 linked paths go last before the closure cap (dedupe, not removal).
			step_helpers_args+=(--linked-scope-json "${RUNTIME_DIR:-}/linked_scope.json" --linked-dir "${RUNTIME_DIR:-}/linked_runs" --closure-known-json "${LINKED_SCOPE_PATHS_JSON:-[]}")
		fi
	fi
	if [ "${#step_helpers_logs[@]}" -gt 0 ]; then
		step_helpers_args+=(--log-files "${step_helpers_logs[@]}")
	fi
	if [ "${#step_scripts_pairs[@]}" -gt 0 ] \
		&& step_scripts_out="$(python3 "${HEAL_PY:-}" heal-scope step-scripts --checkout . --ref "${step_scripts_sha}" \
			--self-repo "${step_scripts_self_repo}" --source-repo "${step_scripts_source_repo}" --enabled "${step_scripts_switch}" \
			"${step_scripts_pairs[@]}" "${step_helpers_args[@]}" 2>/dev/null)" \
		&& jq -e '(.outcome | type == "string") and (.paths | type == "array") and (.paths | length) <= 4 and all(.paths[]; type == "string")' <<< "${step_scripts_out}" >/dev/null 2>&1; then
		step_scripts_paths="$(jq -c '.paths' <<< "${step_scripts_out}" 2>/dev/null || echo '[]')"
		if [ "${script_closure_self}" = true ] && [ "${script_closure_on}" = true ]; then
			script_closure_paths="$(jq -c '(.closure // []) | if type == "array" and length <= 20 and all(.[]; type == "string") then . else [] end' <<< "${step_scripts_out}" 2>/dev/null || echo '[]')"
			script_closure_reads="$(jq -r '(.closure_reads // 0) | tostring' <<< "${step_scripts_out}" 2>/dev/null || true)"
			script_closure_reason="$(jq -r '(.closure_skipped // "none") | tostring' <<< "${step_scripts_out}" 2>/dev/null || true)"
			if ! [[ "${script_closure_reads}" =~ ^[0-9]+$ ]] || ! [[ "${script_closure_reason}" =~ ^[a-z_]+$ ]]; then
				script_closure_paths='[]'
				script_closure_reads=0
				script_closure_reason="helper_failed"
			fi
			# Linked closure seeds the helper skipped (Refs #12667); malformed entries are dropped.
			jq -r '(.linked_seeds.skipped // []) | if type == "array" then .[] else empty end | select(type == "object")
				| [((.run_id // "") | tostring), ((.reason // "") | tostring)] | @tsv' <<< "${step_scripts_out}" 2>/dev/null \
				| while IFS=$'\t' read -r script_closure_seed_run script_closure_seed_reason; do
					[[ "${script_closure_seed_run}" =~ ^[0-9]+$ ]] && [[ "${script_closure_seed_reason}" =~ ^[a-z_]+$ ]] || continue
					log "scope_closure_seed_skipped run=${script_closure_seed_run} reason=${script_closure_seed_reason}" || true
				done
		fi
		if [ "${step_helpers_consumer}" = true ]; then
			step_helpers_added="$(jq -r '(.helpers_added // 0) | tostring' <<< "${step_scripts_out}" 2>/dev/null || true)"
			step_helpers_skipped="$(jq -r '(.helpers_skipped // "none") | tostring' <<< "${step_scripts_out}" 2>/dev/null || true)"
			if ! [[ "${step_helpers_added}" =~ ^[0-9]+$ ]] || ! [[ "${step_helpers_skipped}" =~ ^[a-z_]+$ ]]; then
				step_helpers_added=0
				step_helpers_skipped="helper_failed"
			fi
		fi
	else
		# Diagnostic only (WORKFLOW_HEAL log line, stdout like the suspect_scope one): tells a broken helper from an empty result;
		# the contractual HEAL_SCOPE_STEP_SCRIPTS line below is unchanged.
		log "step_scripts outcome=partial reason=helper_failed" || true
		step_helpers_added=0
		step_helpers_skipped="helper_failed"
		script_closure_reason="helper_failed"
	fi
	if [ "${step_helpers_consumer}" = true ]; then
		log "scope_step_helpers added=${step_helpers_added} skipped=${step_helpers_skipped}" || true
	fi
	step_scripts_count="$(jq 'length' <<< "${step_scripts_paths}" 2>/dev/null || echo 0)"
	[[ "${step_scripts_count}" =~ ^[0-9]+$ ]] || { step_scripts_paths='[]'; step_scripts_count=0; }
	[ "${step_scripts_count}" -gt 0 ] && step_scripts_outcome="added"
	STEP_SCRIPTS_SCOPE_JSON="${step_scripts_paths}"
	echo "HEAL_SCOPE_STEP_SCRIPTS outcome=${step_scripts_outcome} count=${step_scripts_count}"
	if [ "${script_closure_self}" = true ]; then
		if [ "${script_closure_on}" != true ]; then
			script_closure_outcome="disabled"
			script_closure_reason="disabled"
		else
			script_closure_count="$(jq 'length' <<< "${script_closure_paths}" 2>/dev/null || echo 0)"
			[[ "${script_closure_count}" =~ ^[0-9]+$ ]] || { script_closure_paths='[]'; script_closure_count=0; }
			if [ "${script_closure_count}" -gt 0 ]; then
				script_closure_outcome="added"
			else
				case "${script_closure_reason}" in
					pr_scope|branch_untrusted|run_info_unavailable) script_closure_outcome="skipped" ;;
					*) script_closure_outcome="none" ;;
				esac
			fi
			CLOSURE_SCOPE_JSON="${script_closure_paths}"
		fi
		log "scope_closure outcome=${script_closure_outcome} count=${script_closure_count} reads=${script_closure_reads} reason=${script_closure_reason}" || true
	fi
	return 0
}
_heal_scope_source_step_scripts || { STEP_SCRIPTS_SCOPE_JSON='[]'; CLOSURE_SCOPE_JSON='[]'; echo "HEAL_SCOPE_STEP_SCRIPTS outcome=none count=0"; }
jq -e 'type == "array" and length <= 4 and all(.[]; type == "string")' <<< "${STEP_SCRIPTS_SCOPE_JSON:-[]}" >/dev/null 2>&1 || STEP_SCRIPTS_SCOPE_JSON='[]'
# Script closure (#12242): the same revalidation; a bad value adds no closure path.
jq -e 'type == "array" and length <= 20 and all(.[]; type == "string")' <<< "${CLOSURE_SCOPE_JSON:-[]}" >/dev/null 2>&1 || CLOSURE_SCOPE_JSON='[]'
if ! [[ "${CLOSURE_SCOPE_RESERVE:-}" =~ ^[0-9]{1,2}$ ]] || [ "$((10#${CLOSURE_SCOPE_RESERVE}))" -gt 20 ]; then CLOSURE_SCOPE_RESERVE=10; fi
CLOSURE_SCOPE_RESERVE="$((10#${CLOSURE_SCOPE_RESERVE}))"

# Harness family (issue #12802): a diagnosis_harness validation_failure report
# may name the harness family the validate run rendered (already checked
# against VALIDATION_HARNESS_FAMILIES by validate-payload). It is frozen here,
# before the diagnosis, so a verdict cannot add or change it; `heal-scope
# render` lists that family's templates and the _shared ones at the scope
# commit, inside the 20-path cap and behind the subject reserve.
# HEAL_SCOPE_HARNESS_TEMPLATES_ENABLED=false (any case) turns it off, and the
# snapshot is then byte-identical.
HARNESS_FAMILY_SCOPE=""
if [ "${SOURCE_KIND:-}" = "validation_failure" ] && [ "${VALIDATION_REASON:-}" = "diagnosis_harness" ]; then
	if [ "$(printf '%s' "${HEAL_SCOPE_HARNESS_TEMPLATES_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')" = "false" ]; then
		log "scope_harness_family family=none outcome=disabled"
	else
		HARNESS_FAMILY_SCOPE="$(_pf '.harness_family // ""' 2>/dev/null | tr -cd 'a-z0-9-' | head -c 40 || true)"
		log "scope_harness_family family=${HARNESS_FAMILY_SCOPE:-none} outcome=frozen"
	fi
else
	log "scope_harness_family family=none outcome=not_applicable"
fi

# In the freeze program below, 20 is the explicit-path cap of render_heal_scope_marker
# and 8 is HEAL_SCOPE_SUBJECT_RESERVE (scripts/workflow_failure_heal.py); change them
# together. The suspect_files `[:8]` (and the `length <= 8` checks above) is
# HEAL_SUSPECT_SCOPE_MAX in the same file; change it with them. test_linked_paths_at_the_cap_leave_the_subject_reserve_in_the_marker pins it.
# The step_scripts `4` (and the `length <= 4` checks above) is HEAL_SCOPE_STEP_SCRIPTS_MAX
# in the same file; step scripts take their slots out of $linked_room, ahead of the
# linked paths, so the subject reserve and the 20 cap still hold.
# The closure_paths `[:20]` (and the `length <= 20` checks above) is
# HEAL_SCOPE_CLOSURE_MAX_PATHS (#12242); closure_paths and closure_reserve are
# written only when the closure is non-empty, so with the switch off or an empty
# closure the snapshot is byte-identical. The renderer applies the reserve.
# linked_workflows / linked_runs (Refs #12667) are the qualifying linked runs'
# workflow paths and refs (_heal_scope_linked_run_scope), written only when
# non-empty, so with the switch off or nothing linked the snapshot is
# byte-identical. linked_runs repeats the 3-ref cap after the parent refs; the
# self-repo render input appends both, the consumer render input never reads them.
# linked_workflows take what is left of $linked_room after the step scripts and
# the #8360 linked paths, so the subject reserve and the 20 cap still hold.
jq -n --arg crash "${PAYLOAD_CRASH_FILE}" \
	--argjson failing_tests "${FAILING_TESTS_JSON}" \
	--argjson engine_runs "${ENGINE_SCOPE_RUNS_JSON:-[]}" \
	--argjson engine_paths "${ENGINE_SCOPE_PATHS_JSON:-[]}" \
	--argjson blocker_runs "${RELEASE_BLOCKER_SCOPE_RUNS_JSON:-[]}" \
	--argjson blocker_paths "${RELEASE_BLOCKER_SCOPE_PATHS_JSON:-[]}" \
	--argjson linked_paths "${LINKED_SCOPE_PATHS_JSON:-[]}" \
	--argjson suspect_files "${SUSPECT_SCOPE_PATHS_JSON:-[]}" \
	--argjson step_scripts "${STEP_SCRIPTS_SCOPE_JSON:-[]}" \
	--argjson closure_paths "${CLOSURE_SCOPE_JSON:-[]}" \
	--argjson closure_reserve "${CLOSURE_SCOPE_RESERVE:-10}" \
	--argjson linked_workflows "${LINKED_RUN_SCOPE_WORKFLOWS_JSON:-[]}" \
	--argjson linked_runs "${LINKED_RUN_SCOPE_RUNS_JSON:-[]}" \
	--arg harness_family "${HARNESS_FAMILY_SCOPE}" \
	--argjson runs "$(_heal_slurp_verified_runs '[.[] | select(.run_id != null) | "'"${SOURCE_REPO}"'" + ":" + (.run_id | tostring)] | unique')" \
	--argjson self_workflows "$(_heal_slurp_verified_runs '[.[] | .referenced_paths[]?] | unique')" \
	--argjson consumer_workflows "$(_heal_slurp_verified_runs '[.[] | .path | select(type == "string" and . != "")] | unique')" \
	--argjson changed "$(if [ "${CRASH_OWNERSHIP}" = pr ]; then jq '.changed_files // []' "${PAYLOAD_FILE}"; elif [ "${CRASH_OWNERSHIP}" = base ]; then jq -R -s 'split("\n") | map(select(. != ""))' "${BASE_CHANGED_FILES_FILE}"; else echo '[]'; fi)" \
	'($self_workflows + $engine_paths + $blocker_paths) as $base
	| ([20 - 8 - ($base | unique | length) - (if $crash != "" and ($base | any(. == $crash) | not) then 1 else 0 end), 0] | max) as $linked_room
	| ((($ARGS.named.step_scripts // []) - $base - [$crash])[: ([$linked_room, 4] | min)]) as $step_kept
	| ([$linked_room - ($step_kept | length), 0] | max) as $linked_room
	| ($linked_paths - $step_kept) as $linked_paths
	| (if ($step_kept | length) > 0 then {step_scripts: $step_kept} else {} end)
	+ ((($ARGS.named.closure_paths // []) - $base - [$crash] - $step_kept)[:20] as $cp | if ($cp | length) > 0 then {closure_paths: $cp, closure_reserve: ($ARGS.named.closure_reserve // 10)} else {} end)
	+ (($ARGS.named.suspect_files // [])[:8] as $sf | if ($sf | length) > 0 then {suspect_files: $sf} else {} end)
	+ (($ARGS.named.harness_family // "") as $hf | if $hf != "" then {harness_family: $hf} else {} end)
	+ ((($runs + $engine_runs + $blocker_runs) | unique) as $parent_runs
		| (($base + (($linked_paths - $base)[:$linked_room])) as $self_kept
			| ([$linked_room - (($self_kept | length) - ($base | length)), 0] | max) as $lw_room
			| ((($ARGS.named.linked_workflows // []) - $self_kept - [$crash] - $step_kept)[:$lw_room]) as $lw
			| if ($lw | length) > 0 then {linked_workflows: $lw} else {} end)
		+ (((($ARGS.named.linked_runs // []) - $parent_runs)[: ([3 - ($parent_runs | length), 0] | max)]) as $lr | if ($lr | length) > 0 then {linked_runs: $lr} else {} end))
	+ {crash_file: $crash, runs: (($runs + $engine_runs + $blocker_runs) | unique), self_workflows: ($base + (($linked_paths - $base)[:$linked_room])), consumer_workflows: $consumer_workflows, changed_files: $changed, failing_tests: $failing_tests}' > "${SCOPE_INPUTS_FROZEN}" \
	&& jq -e '(.runs | type == "array") and (.changed_files | type == "array") and (.self_workflows | type == "array") and (.consumer_workflows | type == "array")' "${SCOPE_INPUTS_FROZEN}" >/dev/null 2>&1 \
	&& chmod 0444 "${SCOPE_INPUTS_FROZEN}" || { rm -f "${SCOPE_INPUTS_FROZEN}"; log "warn scope_inputs_freeze_failed"; }

# --- Linked runs: render half (evidence only, #8248) ------------------------

# _heal_collect_linked_runs
#   Renders the step timelines of the linked runs _heal_fetch_linked_runs read
#   before the freeze (ids in ${RUNTIME_DIR}/linked_runs/fetched_ids.txt, run
#   and jobs JSON cached beside them) plus the filtered log window of each
#   run's longest step to ${RUNTIME_DIR}/linked_run_timelines.txt. Files live
#   under ${RUNTIME_DIR}/linked_runs/, never ${LOG_DIR}. Nothing here feeds the
#   scope marker, the ownership inputs or the fingerprint; only the pre-freeze
#   _heal_scope_linked_paths adds linked paths to the scope (#8360).
#   API budget (CLAUDE.md §15): unchanged at most 3 REST calls per linked run,
#   split across the two halves (the run and its jobs before the freeze, one
#   job log here), so at most 3 x WORKFLOW_HEAL_MAX_LINKED_RUNS per intake, and
#   none when no linked run is found. Each read makes a single attempt
#   (GH_RETRY_MAX_ATTEMPTS=1, no retry), so the cap counts HTTP requests, not
#   logical reads. No existing call returns these runs: run_refs and the
#   provenance reads cover only reported runs.
#   Fails open: a failed timeline or log logs
#   `warn linked_run_skipped run=<id> reason=<token>` and the run is skipped.
_heal_collect_linked_runs()
{
	local linked_dir="${RUNTIME_DIR}/linked_runs"
	local out_file="${RUNTIME_DIR}/linked_run_timelines.txt"
	local fetched_ids_file="${RUNTIME_DIR}/linked_runs/fetched_ids.txt"
	local linked_id="" linked_run_file="" linked_jobs_file=""
	local timeline_json="" timeline_reason="" longest_job="" longest_start="" longest_end=""
	local linked_raw="" linked_window="" linked_filtered=""
	local -a parent_logs=()
	: > "${out_file}"
	[ "${MAX_LINKED_RUNS:-0}" -gt 0 ] 2>/dev/null || return 0
	[ -s "${fetched_ids_file}" ] || return 0
	[ -s "${SUMMARIES_FILE:-}" ] || return 0
	# The parent logs again, for the stall-window hints of the timelines.
	mapfile -t parent_logs < <(jq -r '.[] | .log_file // empty' "${SUMMARIES_FILE:-}" 2>/dev/null)
	[ "${#parent_logs[@]}" -gt 0 ] || return 0
	while IFS= read -r linked_id; do
		[[ "${linked_id}" =~ ^[0-9]+$ ]] || continue
		linked_run_file="${linked_dir}/run-${linked_id}.json"
		linked_jobs_file="${linked_dir}/run-${linked_id}-jobs.json"
		if ! timeline_json="$(python3 "${HEAL_PY}" linked-run-timeline --run-json "${linked_run_file}" --jobs-json "${linked_jobs_file}" \
			--repo "${SOURCE_REPO}" --run-id "${linked_id}" --stall-hint-files "${parent_logs[@]}" 2>/dev/null)" \
			|| ! jq -e 'type == "object" and (.ok | type == "boolean")' <<< "${timeline_json}" >/dev/null 2>&1; then
			log "warn linked_run_skipped run=${linked_id} reason=timeline_failed"
			continue
		fi
		if [ "$(jq -r '.ok' <<< "${timeline_json}")" != true ]; then
			timeline_reason="$(jq -r '.reason // "timeline_failed"' <<< "${timeline_json}" | tr -cd 'a-z_' | head -c 40)"
			log "warn linked_run_skipped run=${linked_id} reason=${timeline_reason:-timeline_failed}"
			continue
		fi
		if ! jq -r '.text // ""' <<< "${timeline_json}" | python3 "${HEAL_PY}" redact-stream >> "${out_file}"; then
			log "warn linked_run_skipped run=${linked_id} reason=timeline_failed"
			continue
		fi
		longest_job="$(jq -r '.longest.job_id // empty' <<< "${timeline_json}")"
		longest_start="$(jq -r '.longest.start // empty' <<< "${timeline_json}")"
		longest_end="$(jq -r '.longest.end // empty' <<< "${timeline_json}")"
		if [[ "${longest_job}" =~ ^[0-9]+$ ]]; then
			linked_raw="${linked_dir}/run-${linked_id}-job-${longest_job}.raw"
			linked_window="${linked_dir}/run-${linked_id}-job-${longest_job}.window"
			linked_filtered="${linked_dir}/run-${linked_id}-job-${longest_job}.txt"
			echo "--- log of job ${longest_job} (window of its longest step: ${longest_start} -> ${longest_end}) ---" >> "${out_file}"
			# Same direct, redact-before-disk fetch as the failed-job loop above.
			if gh api --allow-escape-sequences "repos/${SOURCE_REPO}/actions/jobs/${longest_job}/logs" 2>/dev/null \
				| python3 "${HEAL_PY}" redact-stream > "${linked_raw}" && [ -s "${linked_raw}" ] \
				&& python3 "${HEAL_PY}" log-window --log-file "${linked_raw}" --start "${longest_start}" --end "${longest_end}" > "${linked_window}" 2>/dev/null \
				&& python3 "${HEAL_PY}" filter-log --log-file "${linked_window}" --max-lines "${LOG_TAIL_LINES}" --max-bytes "${LINKED_RUN_LOG_BYTES}" > "${linked_filtered}" 2>/dev/null; then
				cat "${linked_filtered}" >> "${out_file}"
			else
				log "warn linked_run_skipped run=${linked_id} reason=log_unavailable"
				echo "(job log unavailable)" >> "${out_file}"
			fi
			rm -f "${linked_raw}" "${linked_window}"
		fi
		echo >> "${out_file}"
	done < "${fetched_ids_file}"
	return 0
}
_heal_collect_linked_runs || log "warn linked_runs_failed"

# --- Evidence pack (P1, evidence only) --------------------------------------

# _heal_fetch_evidence_pack_api (#8475, P1 steps 2 and 3)
#   Called only from _heal_build_evidence_pack, after its switch-off return, so
#   with WORKFLOW_HEAL_EVIDENCE_PACK_ENABLED off it makes no call. Runs for a
#   workflow_run report only. `workflow_failure_heal.py evidence-pack-requests`
#   parses the failed jobs' filtered logs (same-repo `issues/<n>` URLs and
#   `issue #<n>`, at most 2) and the saved jobs JSON (the failed jobs'
#   started_at..completed_at window); the shell never parses log text. It then
#   appends `evidence-pack` arguments to the caller's `pack_api_args` array.
#   Batching contract (CLAUDE.md §14): at most 5 GitHub REST GETs per report,
#   each a single attempt (GH_RETRY_MAX_ATTEMPTS=1) counted in GH_PAT_BUDGET:
#     - repos/<source>/issues/<n> (title), at most 2;
#     - repos/<source>/actions/runs?created=<window>&per_page=100&page=<p>,
#       shared by every issue, page 2 only when page 1 is full and
#       total_count > 100;
#     - repos/<self>/compare/<target>...<PROVENANCE_DEFAULT_BRANCH>, where
#       <target> is the heal issue's target (the failed run's HEAD_BRANCH, the
#       promote-candidate mirror mapped to the default branch, else
#       TARGET_BRANCH_DEFAULT); self-repo reports only, skipped quietly when
#       either branch is empty or invalid, or the two are equal.
#   Audited: none of the intake's earlier reads (run/jobs GETs, the linked-run
#   reads, the failed-sha...branch compare of the branch-progress block)
#   returns an issue title, a time-windowed runs list or a target...default
#   compare. No issue is read when no failed-job window exists.
#   Fails open: a failed read adds a `--pack-reason <token>` (issue_unreadable,
#   runs_unreadable, compare_unreadable, job_window_unavailable,
#   requests_failed) that the single `evidence_pack` log line reports; it
#   never returns non-zero. The files stay under ${RUNTIME_DIR}/evidence_pack_api/
#   and feed nothing but the pack.
_heal_fetch_evidence_pack_api()
{
	local api_dir="${RUNTIME_DIR}/evidence_pack_api"
	local requests_json="" requests_reason="" requests_window="" request_run_id="" issue_number="" issue_file=""
	local runs_page="" runs_file="" divergence_file="" divergence_target="" divergence_default=""
	local titles_read=0
	local -a request_logs=() request_jobs_files=() request_issue_numbers=()
	[ "${SOURCE_KIND:-}" = workflow_run ] || return 0
	[ -s "${SUMMARIES_FILE:-}" ] || return 0
	# Stale responses from an earlier call must never be reused; the directory
	# is this function's own scratch space under RUNTIME_DIR.
	rm -rf "${api_dir}"
	mkdir -p "${api_dir}" || return 0
	mapfile -t request_logs < <(jq -r '.[] | .log_file // empty' "${SUMMARIES_FILE}" 2>/dev/null)
	while IFS= read -r request_run_id; do
		[[ "${request_run_id}" =~ ^[0-9]+$ ]] || continue
		if [ -s "${LOG_DIR}/run-${request_run_id}-jobs.json" ]; then
			request_jobs_files+=("${LOG_DIR}/run-${request_run_id}-jobs.json")
		fi
	done < <(jq -r '.[] | (.run_id // empty) | tostring' "${SUMMARIES_FILE}" 2>/dev/null)
	if ! requests_json="$(python3 "${HEAL_PY}" evidence-pack-requests --repo "${SOURCE_REPO}" \
		--log-files "${request_logs[@]}" --jobs-json "${request_jobs_files[@]}" 2>/dev/null)" \
		|| ! jq -e 'type == "object" and (.issues | type == "array")' <<< "${requests_json}" >/dev/null 2>&1; then
		pack_api_args+=(--pack-reason requests_failed)
		requests_json='{"issues":[],"created":"","reason":""}'
	fi
	requests_reason="$(jq -r '.reason // ""' <<< "${requests_json}" 2>/dev/null | tr -cd 'a-z_' | head -c 40 || true)"
	[ -z "${requests_reason}" ] || pack_api_args+=(--pack-reason "${requests_reason}")
	requests_window="$(jq -r '.created // ""' <<< "${requests_json}" 2>/dev/null || true)"
	[[ "${requests_window}" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z\.\.[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]] || requests_window=""
	mapfile -t request_issue_numbers < <(jq -r '.issues[]? | tostring' <<< "${requests_json}" 2>/dev/null | head -n 2)
	if [ -n "${requests_window}" ]; then
		for issue_number in "${request_issue_numbers[@]}"; do
			[[ "${issue_number}" =~ ^[1-9][0-9]{0,9}$ ]] || continue
			issue_file="${api_dir}/issue-${issue_number}.json"
			if GH_RETRY_MAX_ATTEMPTS=1 gh_api_json_to_file "${issue_file}" gh api --method GET "repos/${SOURCE_REPO}/issues/${issue_number}" 2>/dev/null \
				&& jq -e --argjson n "${issue_number}" 'type == "object" and .number == $n and (.title | type == "string")' "${issue_file}" >/dev/null 2>&1; then
				pack_api_args+=(--issue-runs "${issue_number}" "${issue_file}")
				titles_read=$((titles_read + 1))
			else
				pack_api_args+=(--pack-reason issue_unreadable)
			fi
		done
	fi
	if [ "${titles_read}" -gt 0 ]; then
		for runs_page in 1 2; do
			runs_file="${api_dir}/runs-page-${runs_page}.json"
			if ! GH_RETRY_MAX_ATTEMPTS=1 gh_api_json_to_file "${runs_file}" gh api --method GET "repos/${SOURCE_REPO}/actions/runs" \
				-f "created=${requests_window}" -F per_page=100 -F "page=${runs_page}" 2>/dev/null \
				|| ! jq -e 'type == "object" and (.workflow_runs | type == "array")' "${runs_file}" >/dev/null 2>&1; then
				pack_api_args+=(--pack-reason runs_unreadable)
				break
			fi
			pack_api_args+=(--issue-runs-page "${runs_file}")
			# Page 2 only when page 1 is full and the window holds more runs.
			jq -e '(.total_count | type == "number") and .total_count > 100 and (.workflow_runs | length) >= 100' "${runs_file}" >/dev/null 2>&1 || break
		done
	fi
	# The heal issue's own target, as the Route block below sets it for a
	# workflow_run report: the failed run's branch, with the promote-candidate
	# mirror retargeted to the default branch. A main-targeted heal skips the
	# compare (target == default). The Route block's branch-exists fallback is
	# not applied here: a run branch deleted since the run makes the compare
	# 404, which fails open as reason=compare_unreadable.
	divergence_target="${TARGET_BRANCH_DEFAULT:-}"
	[ -z "${HEAD_BRANCH:-}" ] || divergence_target="${HEAD_BRANCH}"
	[ "${divergence_target}" != "${HEAL_PIPELINE_MIRROR_BRANCH}" ] || divergence_target="${PROVENANCE_DEFAULT_BRANCH:-main}"
	divergence_default="${PROVENANCE_DEFAULT_BRANCH:-}"
	if [ "${SOURCE_REPO,,}" = "${SELF_REPO,,}" ] && [ -n "${divergence_target}" ] && [ -n "${divergence_default}" ] \
		&& [[ "${divergence_target}" != *..* ]] && [[ "${divergence_default}" != *..* ]] \
		&& [[ "${divergence_target}" =~ ^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$ ]] && [[ "${divergence_default}" =~ ^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$ ]] \
		&& [ "${divergence_target}" != "${divergence_default}" ]; then
		divergence_file="${api_dir}/divergence.json"
		if GH_RETRY_MAX_ATTEMPTS=1 gh_api_json_to_file "${divergence_file}" gh api --method GET "repos/${SELF_REPO}/compare/${divergence_target}...${divergence_default}" 2>/dev/null; then
			pack_api_args+=(--divergence-compare "${divergence_file}" --divergence-target "${divergence_target}" --divergence-default "${divergence_default}")
		else
			pack_api_args+=(--pack-reason compare_unreadable)
		fi
	fi
	return 0
}

# _heal_build_evidence_pack
#   Renders ${RUNTIME_DIR}/evidence_pack.md for the heal issue body through
#   `workflow_failure_heal.py evidence-pack`: the step timeline of each
#   reported run (${LOG_DIR}/run-<id>-info.json + run-<id>-jobs.json) and of
#   each linked run (${RUNTIME_DIR}/linked_runs/run-<id>.json + -jobs.json)
#   with head_sha / head_branch. Runs after SCOPE_INPUTS_FROZEN is written and
#   read-only; nothing reads the pack into the scope, the marker or the
#   fingerprint, and the diagnosis prompt does not see it.
#   Batching contract (CLAUDE.md §14): 0 GitHub API calls. Input is the run and
#   jobs JSON the reported-run loop and _heal_fetch_linked_runs already saved;
#   a run without both files is left out. Since #8475 the builder also calls
#   _heal_fetch_evidence_pack_api (switch on, workflow_run only), which makes
#   at most 5 GitHub GETs (see its batching contract above); the timelines
#   still make none. Output is the pack file plus one
#   `evidence_pack outcome=ok|partial|skipped bytes=<n> [reason=<token>] [truncated=true]` line.
#   Fails open: a helper failure empties the pack and the issue is composed
#   exactly as with the switch off.
_heal_build_evidence_pack()
{
	local linked_dir="${RUNTIME_DIR}/linked_runs"
	local fetched_ids_file="${RUNTIME_DIR}/linked_runs/fetched_ids.txt"
	local pack_json="" pack_outcome="" pack_reason="" pack_bytes="" pack_run_id="" pack_seen_ids=" " pack_truncated="" pack_neutralized=""
	local -a pack_args=() pack_parent_logs=() pack_api_args=()
	EVIDENCE_PACK_FILE="${RUNTIME_DIR}/evidence_pack.md"
	: > "${EVIDENCE_PACK_FILE}"
	if [ "${EVIDENCE_PACK_ENABLED}" != true ]; then
		log "evidence_pack outcome=skipped bytes=0 reason=disabled"
		return 0
	fi
	if [ -s "${SUMMARIES_FILE:-}" ]; then
		while IFS= read -r pack_run_id; do
			[[ "${pack_run_id}" =~ ^[0-9]+$ ]] || continue
			case "${pack_seen_ids}" in *" ${pack_run_id} "*) continue ;; esac
			pack_seen_ids="${pack_seen_ids}${pack_run_id} "
			if [ -s "${LOG_DIR}/run-${pack_run_id}-info.json" ] && [ -s "${LOG_DIR}/run-${pack_run_id}-jobs.json" ]; then
				pack_args+=(--failed-run "${LOG_DIR}/run-${pack_run_id}-info.json" "${LOG_DIR}/run-${pack_run_id}-jobs.json")
			fi
		done < <(jq -r '.[] | (.run_id // empty) | tostring' "${SUMMARIES_FILE}" 2>/dev/null)
		# The parent logs, for the stall-window hints ([LONG] marks).
		mapfile -t pack_parent_logs < <(jq -r '.[] | .log_file // empty' "${SUMMARIES_FILE}" 2>/dev/null)
	fi
	if [ -s "${fetched_ids_file}" ]; then
		while IFS= read -r pack_run_id; do
			[[ "${pack_run_id}" =~ ^[0-9]+$ ]] || continue
			if [ -s "${linked_dir}/run-${pack_run_id}.json" ] && [ -s "${linked_dir}/run-${pack_run_id}-jobs.json" ]; then
				pack_args+=(--linked-run "${linked_dir}/run-${pack_run_id}.json" "${linked_dir}/run-${pack_run_id}-jobs.json")
			fi
		done < "${fetched_ids_file}"
	fi
	# Issue-linked runs and branch divergence (#8475); fills pack_api_args and fails open.
	_heal_fetch_evidence_pack_api || true
	pack_args+=("${pack_api_args[@]}")
	if [ "${#pack_args[@]}" -eq 0 ]; then
		log "evidence_pack outcome=skipped bytes=0 reason=no_data"
		return 0
	fi
	if ! pack_json="$(python3 "${HEAL_PY}" evidence-pack "${pack_args[@]}" --repo "${SOURCE_REPO}" \
		--max-bytes "${EVIDENCE_PACK_MAX_BYTES}" --out "${EVIDENCE_PACK_FILE}" --stall-hint-files "${pack_parent_logs[@]}" 2>/dev/null)" \
		|| ! jq -e 'type == "object" and (.outcome | type == "string")' <<< "${pack_json}" >/dev/null 2>&1; then
		: > "${EVIDENCE_PACK_FILE}"
		log "evidence_pack outcome=partial bytes=0 reason=helper_failed"
		return 0
	fi
	pack_outcome="$(jq -r '.outcome' <<< "${pack_json}" | tr -cd 'a-z_' | head -c 40)"
	case "${pack_outcome}" in ok|partial|skipped) ;; *) pack_outcome="partial" ;; esac
	pack_reason="$(jq -r '.reason // ""' <<< "${pack_json}" | tr -cd 'a-z_' | head -c 40)"
	pack_bytes="$(jq -r '(.bytes // 0) | tostring' <<< "${pack_json}" 2>/dev/null || true)"
	[[ "${pack_bytes}" =~ ^[0-9]+$ ]] || pack_bytes=0
	pack_truncated=""
	if [ "${pack_reason}" != truncated ] && [ "$(jq -r '.truncated == true' <<< "${pack_json}" 2>/dev/null)" = true ]; then
		pack_truncated=" truncated=true"
	fi
	log "evidence_pack outcome=${pack_outcome} bytes=${pack_bytes}${pack_reason:+ reason=${pack_reason}}${pack_truncated}"
	pack_neutralized="$(jq -r '(.neutralized // 0) | tostring' <<< "${pack_json}" 2>/dev/null || true)"
	if [[ "${pack_neutralized}" =~ ^[0-9]+$ ]] && [ "${pack_neutralized}" -gt 0 ]; then
		log "neutralized count=${pack_neutralized} source=evidence_pack"
	fi
	return 0
}
_heal_build_evidence_pack || { : > "${RUNTIME_DIR}/evidence_pack.md"; log "evidence_pack outcome=partial bytes=0 reason=helper_failed"; }

# --- Reproduction (P2 step 4, evidence only) --------------------------------

# _heal_write_unverified_reproduction OUT TESTS_FILE REASON
#   Writes a heal_repro.v1 result in which the run and every listed test are
#   unverified/<REASON> (failing_at = HEAD_SHA), for the paths that never ran
#   the helper or got no result from it.
_heal_write_unverified_reproduction()
{
	local out="$1" tests_file="$2" reason="$3"
	jq -n --arg reason "${reason}" --arg failing_at "${HEAD_SHA:-}" --rawfile tests "${tests_file}" \
		'{schema: "heal_repro.v1", status: "unverified", reason: $reason, failing_at: $failing_at, passing_at: "",
		  tests: ($tests | split("\n") | map(select(length > 0)) | map({test: ., status: "unverified", reason: $reason}))}' \
		> "${out}"
}

# _heal_run_reproduction
#   Behind WORKFLOW_HEAL_REPRODUCE_ENABLED (only the literal 'true'), re-runs
#   the failing tests `heal-scope failing-tests` extracted (FAILING_TESTS_JSON)
#   through scripts/heal_reproduce.sh at HEAD_SHA against the last green SHA of
#   the same workflow on the same branch, and leaves a normalized heal_repro.v1
#   result in REPRODUCTION_FILE and its status in REPRO_STATUS. Runs after the
#   scope freeze; nothing here feeds the scope, the marker or the fingerprint.
#   Applies to self-repo workflow_run reports with a 40-hex HEAD_SHA only (the
#   checkout holds this repository's tests), and only when at least one
#   file-qualified test (`tests/<path>.py[::name]`) was extracted.
#   Batching contract (CLAUDE.md §14): at most 1 GitHub REST GET per report,
#   `workflow_failure_heal.py last-green-run` (repos/<self>/actions/workflows/<id>/runs?
#   status=success&branch=<b>&per_page=1, single attempt), counted in
#   GH_PAT_BUDGET; none with the switch off, for other reports, or with no
#   tests. The workflow id and the failing run's created_at come from the
#   saved ${LOG_DIR}/run-<id>-info.json.
#   Fails open: no baseline (`last-green-run` reason not ok) gives
#   unverified/no_baseline; a missing helper, no result file or the outer
#   timeout give unverified/helper_missing|helper_failed|timeout. One log line:
#   `reproduction outcome=<status|skipped> reason=<token> tests=<n> [baseline=<reason>]`.
#   The helper runs from this script's own directory (never from the failing
#   SHA's tree), without the GitHub, Telegram or model credentials.
_heal_run_reproduction()
{
	local repro_dir="${RUNTIME_DIR}/reproduction"
	local repro_tests_file="${RUNTIME_DIR}/reproduction/tests.txt"
	local repro_raw_file="${RUNTIME_DIR}/reproduction/result.json"
	local repro_result_file="${RUNTIME_DIR}/reproduction/normalized.json"
	local repro_count_json="" repro_count=0 repro_run_id="" repro_info_file="" repro_workflow_id="" repro_before=""
	local repro_green_json="" repro_green_reason="" repro_green_sha="" repro_summary="" repro_reason="" repro_tests=0
	local repro_wall=10 repro_rc=0 heal_script_dir_repro="" repro_helper=""
	REPRODUCTION_FILE=""
	REPRO_STATUS=""
	if [ "${REPRODUCE_ENABLED}" != true ]; then
		log "reproduction outcome=skipped reason=disabled tests=0"
		return 0
	fi
	if [ "${SOURCE_KIND:-}" != workflow_run ] || [ "${SOURCE_REPO,,}" != "${SELF_REPO,,}" ] || [[ ! "${HEAD_SHA:-}" =~ ^[0-9a-f]{40}$ ]]; then
		log "reproduction outcome=skipped reason=not_applicable tests=0"
		return 0
	fi
	rm -rf "${repro_dir}"
	mkdir -p "${repro_dir}" || return 1
	printf '%s' "${FAILING_TESTS_JSON:-}" > "${repro_dir}/failing_tests.json" || return 1
	repro_count_json="$(python3 "${HEAL_PY}" reproduction-tests --failing-tests-json "${repro_dir}/failing_tests.json" --out "${repro_tests_file}" 2>/dev/null)" || repro_count_json=""
	repro_count="$(jq -r '(.count // 0) | tostring' <<< "${repro_count_json}" 2>/dev/null || true)"
	[[ "${repro_count}" =~ ^[0-9]+$ ]] || repro_count=0
	if [ "${repro_count}" -eq 0 ] || [ ! -s "${repro_tests_file}" ]; then
		log "reproduction outcome=skipped reason=no_tests tests=0"
		return 0
	fi
	# The reported run at HEAD_SHA: its workflow id and creation time (saved run JSON, no call).
	if [ -s "${SUMMARIES_FILE:-}" ]; then
		while IFS= read -r repro_run_id; do
			[[ "${repro_run_id}" =~ ^[0-9]+$ ]] || continue
			repro_info_file="${LOG_DIR}/run-${repro_run_id}-info.json"
			[ -s "${repro_info_file}" ] || continue
			if jq -e --arg sha "${HEAD_SHA}" '.head_sha == $sha' "${repro_info_file}" >/dev/null 2>&1; then
				repro_workflow_id="$(jq -r '(.workflow_id // "") | tostring' "${repro_info_file}" 2>/dev/null || true)"
				repro_before="$(jq -r '.created_at // ""' "${repro_info_file}" 2>/dev/null || true)"
				break
			fi
		done < <(jq -r '.[] | (.run_id // empty) | tostring' "${SUMMARIES_FILE}" 2>/dev/null)
	fi
	[[ "${repro_workflow_id}" =~ ^[1-9][0-9]{0,19}$ ]] || repro_workflow_id=""
	[[ "${repro_before}" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?Z$ ]] || repro_before=""
	# The handoff stores the branch validated as _heal_scope_suspect_paths does (empty otherwise).
	local repro_handoff_branch=""
	[[ "${HEAD_BRANCH:-}" =~ ^[A-Za-z0-9._/-]{1,255}$ ]] && repro_handoff_branch="${HEAD_BRANCH}"
	if [ -n "${repro_workflow_id}" ] && [ -n "${repro_before}" ] && [ -s "${SUSPECT_SCOPE_HANDOFF_FILE:-}" ] \
		&& jq -e --arg repo "${SELF_REPO,,}" --arg workflow_id "${repro_workflow_id}" --arg branch "${repro_handoff_branch}" --arg sha "${HEAD_SHA}" \
			'((.repo // "") | ascii_downcase) == $repo and .workflow_id == $workflow_id and .branch == $branch and .failing_sha == $sha and (.last_green | type == "object")' \
			"${SUSPECT_SCOPE_HANDOFF_FILE}" >/dev/null 2>&1; then
		# Reuse the suspect-scope step's last-green lookup (P4 handoff, same keys): no call.
		repro_green_json="$(jq -c '.last_green' "${SUSPECT_SCOPE_HANDOFF_FILE}" 2>/dev/null || true)"
		repro_green_reason="$(jq -r '.reason // ""' <<< "${repro_green_json}" 2>/dev/null | tr -cd 'a-z_' | head -c 40 || true)"
		repro_green_sha="$(jq -r '.head_sha // ""' <<< "${repro_green_json}" 2>/dev/null || true)"
		[ -n "${repro_green_reason}" ] || repro_green_reason="request_failed"
	elif [ -n "${repro_workflow_id}" ] && [ -n "${repro_before}" ]; then
		repro_green_json="$(python3 "${HEAL_PY}" last-green-run --repo "${SELF_REPO}" --workflow-id "${repro_workflow_id}" \
			--branch "${HEAD_BRANCH:-}" --failing-sha "${HEAD_SHA}" --before "${repro_before}" 2>/dev/null)" || repro_green_json=""
		# The cache only serves the suspect-commits step, so it is written only behind its switch.
		# It keys on the raw HEAD_BRANCH to match its reader in _heal_build_suspect_commits; only the P4 handoff keys on the validated branch.
		if [ "${TREND_ENABLED}" = true ]; then
			jq -n --arg repo "${SELF_REPO}" --arg workflow_id "${repro_workflow_id}" --arg branch "${HEAD_BRANCH:-}" --arg failing_sha "${HEAD_SHA}" --arg result "${repro_green_json}" \
				'{repo: $repo, workflow_id: $workflow_id, branch: $branch, failing_sha: $failing_sha, result: (($result | fromjson?) // null)}' > "${HEAL_LAST_GREEN_CACHE_FILE}" 2>/dev/null || true
		fi
		repro_green_reason="$(jq -r '.reason // ""' <<< "${repro_green_json}" 2>/dev/null | tr -cd 'a-z_' | head -c 40 || true)"
		repro_green_sha="$(jq -r '.head_sha // ""' <<< "${repro_green_json}" 2>/dev/null || true)"
		[ -n "${repro_green_reason}" ] || repro_green_reason="request_failed"
	else
		repro_green_reason="run_unavailable"
	fi
	[[ "${repro_green_sha}" =~ ^[0-9a-f]{40}$ ]] || repro_green_sha=""
	if [ "${repro_green_reason}" != ok ] || [ -z "${repro_green_sha}" ]; then
		_heal_write_unverified_reproduction "${repro_raw_file}" "${repro_tests_file}" no_baseline || true
	else
		heal_script_dir_repro="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
		repro_helper="${WORKFLOW_HEAL_REPRODUCE_SCRIPT:-${heal_script_dir_repro}/heal_reproduce.sh}"
		if [ ! -f "${repro_helper}" ] || [ -L "${repro_helper}" ]; then
			_heal_write_unverified_reproduction "${repro_raw_file}" "${repro_tests_file}" helper_missing || true
		else
			# The intake caps the wall at 20 minutes (the helper allows 1-60) so the
			# intake job's timeout covers it; the outer guard sits 5 minutes above
			# it so the helper's cleanup normally runs first.
			if [[ "${REPRODUCE_TIMEOUT_MINUTES}" =~ ^[0-9]{1,4}$ ]]; then
				repro_wall=$((10#${REPRODUCE_TIMEOUT_MINUTES}))
			else
				repro_wall=20
			fi
			[ "${repro_wall}" -ge 1 ] || repro_wall=1
			[ "${repro_wall}" -le 20 ] || repro_wall=20
			rm -f "${repro_raw_file}"
			repro_rc=0
			timeout --kill-after=30s "$((repro_wall * 60 + 300))" \
				env -u GH_TOKEN -u GITHUB_TOKEN -u TG_BOT_SECRET -u TG_ADMIN_CHAT_ID -u TG_CHAT_ID -u OPENROUTER_API_KEY \
				-u WORKFLOW_HEAL_REPRODUCE_TIMEOUT_SECS \
				GIT_TERMINAL_PROMPT=0 WORKFLOW_HEAL_REPRODUCE_TIMEOUT_MINUTES="${repro_wall}" \
				bash "${repro_helper}" --tests-file "${repro_tests_file}" \
				--sha "${HEAD_SHA}" --baseline "${repro_green_sha}" --out "${repro_raw_file}" < /dev/null 1>&2 || repro_rc=$?
			if [ "${repro_rc}" -eq 124 ] || [ "${repro_rc}" -eq 137 ]; then
				_heal_write_unverified_reproduction "${repro_raw_file}" "${repro_tests_file}" timeout || true
			elif [ ! -s "${repro_raw_file}" ]; then
				_heal_write_unverified_reproduction "${repro_raw_file}" "${repro_tests_file}" helper_failed || true
			fi
		fi
	fi
	repro_summary="$(python3 "${HEAL_PY}" reproduction-normalize --result-file "${repro_raw_file}" --tests-file "${repro_tests_file}" --out "${repro_result_file}" 2>/dev/null)" || repro_summary=""
	[ -s "${repro_result_file}" ] || return 1
	REPRODUCTION_FILE="${repro_result_file}"
	REPRO_STATUS="$(jq -r '.status // ""' <<< "${repro_summary}" 2>/dev/null | tr -cd 'a-z_' | head -c 20 || true)"
	case "${REPRO_STATUS}" in reproduced|not_reproduced|unverified) ;; *) REPRO_STATUS="unverified" ;; esac
	repro_reason="$(jq -r '.reason // ""' <<< "${repro_summary}" 2>/dev/null | tr -cd 'a-z0-9_:.-' | head -c 64 || true)"
	[ -n "${repro_reason}" ] || repro_reason="result_invalid"
	repro_tests="$(jq -r '(.tests // 0) | tostring' <<< "${repro_summary}" 2>/dev/null || true)"
	[[ "${repro_tests}" =~ ^[0-9]+$ ]] || repro_tests=0
	log "reproduction outcome=${REPRO_STATUS} reason=${repro_reason} tests=${repro_tests} baseline=${repro_green_reason}"
	return 0
}
_heal_run_reproduction || { REPRODUCTION_FILE=""; REPRO_STATUS=""; log "reproduction outcome=skipped reason=helper_failed tests=0"; }

# --- Run-time trend (P3 steps 2, 3 and 5, evidence only) ---------------------

# _heal_build_run_time_trend
#   Behind WORKFLOW_HEAL_TREND_ENABLED (only the literal 'true'), renders the
#   `## Run-time trend` section into TREND_FILE through
#   `workflow_failure_heal.py run-time-trend`, which classifies the failure
#   shape first (classify_failure_shape) and trends stall / timeout shapes
#   only. Runs after the scope freeze; nothing here feeds the scope, the
#   marker, the fingerprint or the diagnosis prompt. With the switch off it
#   returns at once: no file, no call and no log line, so the run is
#   byte-identical to one without the step.
#   Inputs (all already saved, no call): SIGNATURE, the current run's (run_refs[0])
#   jobs conclusions (`timed_out` when any of its jobs timed out), FAILING_TESTS_JSON, the
#   reported runs' ${LOG_DIR}/run-<id>-info.json, the linked runs'
#   ${RUNTIME_DIR}/linked_runs/run-<id>.json and, when the evidence pack ran,
#   ${RUNTIME_DIR}/evidence_pack_api/issue-<n>.json + runs-page-<n>.json.
#   Batching contract (CLAUDE.md §14): at most 6 single-attempt GitHub REST GETs
#   per report, 2 pages for each of at most 3 workflows,
#   repos/<repo>/actions/workflows/<file|id>/runs?status=success&branch=<b>&event=<e>&created=>=<now-7d>&per_page=100&page=<n>,
#   counted in GH_PAT_BUDGET; none with the switch off or for other shapes.
#   No existing intake read lists a workflow's successful runs over 7 days
#   (last-green-run reads one run; the evidence-pack runs pages cover only the
#   failed job's window).
#   Fails open: one log line
#   `trend outcome=<ok|partial|skipped> reason=<token> shape=<shape> workflows=<n> pages=<n> regression=<true|false> history=<complete|truncated>`;
#   a helper failure logs `trend outcome=partial reason=helper_failed` and the
#   issue is composed without the section.
_heal_build_run_time_trend()
{
	local trend_dir="${RUNTIME_DIR}/trend"
	local linked_dir="${RUNTIME_DIR}/linked_runs"
	local fetched_ids_file="${RUNTIME_DIR}/linked_runs/fetched_ids.txt"
	local trend_api_dir="${RUNTIME_DIR}/evidence_pack_api"
	local trend_json="" trend_outcome="" trend_reason="" trend_shape="" trend_workflows="" trend_pages="" trend_regression="" trend_history=""
	local trend_run_id="" trend_seen_ids=" " trend_conclusion="failure" trend_api_file="" trend_issue_number=""
	local -a trend_args=()
	local trend_current_run_id=""
	TREND_FILE=""
	[ "${TREND_ENABLED}" = true ] || return 0
	# The shape follows the current failing run only (run_refs[0]); earlier
	# streak runs are context and must not turn a test failure into a timeout.
	trend_current_run_id="$(jq -r '.run_refs[0].run_id // "" | tostring' "${PAYLOAD_FILE}" 2>/dev/null || true)"
	rm -rf "${trend_dir}"
	mkdir -p "${trend_dir}" || return 1
	printf '%s' "${SIGNATURE:-}" > "${trend_dir}/signature.txt" || return 1
	printf '%s' "${FAILING_TESTS_JSON:-}" > "${trend_dir}/failing_tests.json" || return 1
	if [ -s "${SUMMARIES_FILE:-}" ]; then
		while IFS= read -r trend_run_id; do
			[[ "${trend_run_id}" =~ ^[0-9]+$ ]] || continue
			case "${trend_seen_ids}" in *" ${trend_run_id} "*) continue ;; esac
			trend_seen_ids="${trend_seen_ids}${trend_run_id} "
			if [ -s "${LOG_DIR}/run-${trend_run_id}-info.json" ]; then
				trend_args+=(--failed-run "${LOG_DIR}/run-${trend_run_id}-info.json")
			fi
			if [ "${trend_run_id}" = "${trend_current_run_id}" ] && [ -s "${LOG_DIR}/run-${trend_run_id}-jobs.json" ] \
				&& jq -e '[(if type == "object" then (.jobs // []) else . end)[]? | objects | .conclusion?] | any(. == "timed_out")' \
					"${LOG_DIR}/run-${trend_run_id}-jobs.json" >/dev/null 2>&1; then
				trend_conclusion="timed_out"
			fi
		done < <(jq -r '.[] | (.run_id // empty) | tostring' "${SUMMARIES_FILE}" 2>/dev/null)
	fi
	if [ -s "${fetched_ids_file}" ]; then
		while IFS= read -r trend_run_id; do
			[[ "${trend_run_id}" =~ ^[0-9]+$ ]] || continue
			if [ -s "${linked_dir}/run-${trend_run_id}.json" ]; then
				trend_args+=(--linked-run "${linked_dir}/run-${trend_run_id}.json")
			fi
		done < "${fetched_ids_file}"
	fi
	# Issue-linked runs exist only when this run's evidence pack fetched them.
	if [ "${EVIDENCE_PACK_ENABLED:-false}" = true ] && [ -d "${trend_api_dir}" ]; then
		for trend_api_file in "${trend_api_dir}"/issue-*.json; do
			[ -s "${trend_api_file}" ] || continue
			trend_issue_number="${trend_api_file##*/issue-}"
			trend_issue_number="${trend_issue_number%.json}"
			[[ "${trend_issue_number}" =~ ^[1-9][0-9]{0,9}$ ]] || continue
			trend_args+=(--issue-runs "${trend_issue_number}" "${trend_api_file}")
		done
		for trend_api_file in "${trend_api_dir}/runs-page-1.json" "${trend_api_dir}/runs-page-2.json"; do
			[ -s "${trend_api_file}" ] || continue
			trend_args+=(--issue-runs-page "${trend_api_file}")
		done
	fi
	if ! trend_json="$(GH_RETRY_MAX_ATTEMPTS=1 python3 "${HEAL_PY}" run-time-trend --repo "${SOURCE_REPO}" \
		--signature-file "${trend_dir}/signature.txt" --job-conclusion "${trend_conclusion}" \
		--failing-tests-json "${trend_dir}/failing_tests.json" --ratio "${TREND_RATIO}" \
		--out "${trend_dir}/trend.md" "${trend_args[@]}" 2>/dev/null)" \
		|| ! jq -e 'type == "object" and (.outcome | type == "string")' <<< "${trend_json}" >/dev/null 2>&1; then
		log "trend outcome=partial reason=helper_failed"
		return 0
	fi
	trend_outcome="$(jq -r '.outcome' <<< "${trend_json}" | tr -cd 'a-z_' | head -c 20)"
	case "${trend_outcome}" in ok|partial|skipped) ;; *) trend_outcome="partial" ;; esac
	trend_reason="$(jq -r '.reason // ""' <<< "${trend_json}" | tr -cd 'a-z_' | head -c 40)"
	[ -n "${trend_reason}" ] || trend_reason="malformed"
	trend_shape="$(jq -r '.shape // ""' <<< "${trend_json}" | tr -cd 'a-z_' | head -c 20)"
	trend_workflows="$(jq -r '(.workflows // 0) | tostring' <<< "${trend_json}" 2>/dev/null || true)"
	[[ "${trend_workflows}" =~ ^[0-9]{1,3}$ ]] || trend_workflows=0
	trend_pages="$(jq -r '(.pages // 0) | tostring' <<< "${trend_json}" 2>/dev/null || true)"
	[[ "${trend_pages}" =~ ^[0-9]{1,3}$ ]] || trend_pages=0
	trend_regression="false"
	[ "$(jq -r '.regression == true' <<< "${trend_json}" 2>/dev/null)" != true ] || trend_regression="true"
	trend_history="complete"
	[ "$(jq -r '.history == "truncated"' <<< "${trend_json}" 2>/dev/null)" != true ] || trend_history="truncated"
	log "trend outcome=${trend_outcome} reason=${trend_reason} shape=${trend_shape:-unknown} workflows=${trend_workflows} pages=${trend_pages} regression=${trend_regression} history=${trend_history}"
	printf '%s' "${trend_json}" > "${trend_dir}/summary.json" 2>/dev/null || true
	if [ "${trend_outcome}" != skipped ] && [ -s "${trend_dir}/trend.md" ]; then
		TREND_FILE="${trend_dir}/trend.md"
	fi
	return 0
}
_heal_build_run_time_trend || { TREND_FILE=""; log "trend outcome=partial reason=helper_failed"; }

# --- Suspect commits (P3 steps 4 and 5, evidence only) ----------------------
#
# _heal_build_suspect_commits
#   Behind WORKFLOW_HEAL_TREND_ENABLED (only the literal 'true'), renders the
#   `## Suspect commits` section into SUSPECT_COMMITS_FILE through
#   `workflow_failure_heal.py suspect-commits` for the shapes the trend step
#   classified as stall / timeout (read from ${RUNTIME_DIR}/trend/summary.json,
#   no recomputation). Evidence only: nothing here feeds the scope, the marker
#   or the fingerprint. The parsed compare files[] land in
#   SUSPECT_COMPARE_FILES_FILE for the later suspect-scope phase.
#   Batching contract (CLAUDE.md §14): at most 3 single-attempt REST GETs per
#   report, all inside the helper: the last-green lookup only when the
#   reproduction step did not already make it for the same repo, workflow,
#   branch and failing SHA (HEAL_LAST_GREEN_CACHE_FILE), one
#   repos/<repo>/compare/<green>...<failing>, and one
#   repos/<repo>/commits?sha=<default>&since=&until=&per_page=50 only when the
#   trend line says regression=true. With the trend's at most 6 page reads,
#   P3 makes at most 9 calls per report, counted in GH_PAT_BUDGET. None with
#   the switch off or for other shapes.
#   Fails open with one log line:
#   `suspect_commits outcome=<ok|partial|skipped> reason=<token> commits=<n> files=<n> slow_day_commits=<n> calls=<n> last_green=<cached|fetched|none>`;
#   a helper failure logs `suspect_commits outcome=partial reason=helper_failed`.
_heal_build_suspect_commits()
{
	local suspect_dir="${RUNTIME_DIR}/suspect_commits"
	local suspect_summary_file="${RUNTIME_DIR}/trend/summary.json"
	local suspect_json="" suspect_shape="" suspect_run_id="" suspect_info_file="" suspect_workflow_id="" suspect_before=""
	local suspect_branch="" suspect_default_branch="" suspect_trend_file="" suspect_outcome="" suspect_reason=""
	local suspect_commits_n="" suspect_files_n="" suspect_slow_n="" suspect_calls="" suspect_last_green=""
	local -a suspect_args=()
	[ "${TREND_ENABLED}" = true ] || return 0
	SUSPECT_COMMITS_FILE=""
	SUSPECT_COMPARE_FILES_FILE=""
	if [ -s "${suspect_summary_file}" ]; then
		suspect_shape="$(jq -r '.shape // ""' "${suspect_summary_file}" 2>/dev/null | tr -cd 'a-z_' | head -c 20 || true)"
	fi
	[ -n "${suspect_shape}" ] || suspect_shape="unknown"
	case "${suspect_shape}" in
		stall|timeout) ;;
		*)
			log "suspect_commits outcome=skipped reason=shape_${suspect_shape} commits=0 files=0 slow_day_commits=0 calls=0 last_green=none"
			return 0
			;;
	esac
	rm -rf "${suspect_dir}"
	mkdir -p "${suspect_dir}" || return 1
	# The reported run at HEAD_SHA: its workflow id and creation time (saved run
	# JSON, no call), selected the same way as _heal_run_reproduction.
	if [ -s "${SUMMARIES_FILE:-}" ] && [[ "${HEAD_SHA:-}" =~ ^[0-9a-f]{40}$ ]]; then
		while IFS= read -r suspect_run_id; do
			[[ "${suspect_run_id}" =~ ^[0-9]+$ ]] || continue
			suspect_info_file="${LOG_DIR}/run-${suspect_run_id}-info.json"
			[ -s "${suspect_info_file}" ] || continue
			if jq -e --arg sha "${HEAD_SHA}" '.head_sha == $sha' "${suspect_info_file}" >/dev/null 2>&1; then
				suspect_workflow_id="$(jq -r '(.workflow_id // "") | tostring' "${suspect_info_file}" 2>/dev/null || true)"
				suspect_before="$(jq -r '.created_at // ""' "${suspect_info_file}" 2>/dev/null || true)"
				break
			fi
		done < <(jq -r '.[] | (.run_id // empty) | tostring' "${SUMMARIES_FILE}" 2>/dev/null)
	fi
	[[ "${suspect_workflow_id}" =~ ^[1-9][0-9]{0,19}$ ]] || suspect_workflow_id=""
	[[ "${suspect_before}" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?Z$ ]] || suspect_before=""
	# Reject a branch name outside the accepted set instead of stripping it, so a
	# changed name never selects another branch's last green run.
	suspect_branch=""
	if [[ "${HEAD_BRANCH:-}" =~ ^[A-Za-z0-9._/-]{1,255}$ ]]; then
		suspect_branch="${HEAD_BRANCH}"
	fi
	# PROVENANCE_DEFAULT_BRANCH is this repository's default branch: pass it only
	# when SOURCE_REPO is this repository (as the reproduction and divergence
	# steps do); otherwise the helper leaves out `sha`, so GitHub lists the
	# source repository's own default branch.
	if [ "${SOURCE_REPO,,}" = "${SELF_REPO,,}" ]; then
		suspect_default_branch="$(printf '%s' "${PROVENANCE_DEFAULT_BRANCH:-}" | tr -cd 'A-Za-z0-9._/-' | head -c 255)"
	fi
	# Reuse the reproduction step's last-green lookup only when every key matches.
	if [ -n "${suspect_workflow_id}" ] && [ -s "${HEAL_LAST_GREEN_CACHE_FILE}" ] \
		&& jq -e --arg repo "${SOURCE_REPO,,}" --arg workflow_id "${suspect_workflow_id}" --arg branch "${HEAD_BRANCH:-}" --arg sha "${HEAD_SHA:-}" \
			'((.repo // "") | ascii_downcase) == $repo and .workflow_id == $workflow_id and .branch == $branch and .failing_sha == $sha and (.result | type == "object")' \
			"${HEAL_LAST_GREEN_CACHE_FILE}" >/dev/null 2>&1 \
		&& jq -c '.result' "${HEAL_LAST_GREEN_CACHE_FILE}" > "${suspect_dir}/last_green.json" 2>/dev/null; then
		suspect_args+=(--last-green-json "${suspect_dir}/last_green.json")
	fi
	# Reuse the suspect-scope step's last-green lookup and compare (P4 handoff)
	# only when every key matches; the helper uses the compare only when its
	# green and failing SHAs match the baseline it resolves.
	if [ -n "${suspect_workflow_id}" ] && [ -s "${SUSPECT_SCOPE_HANDOFF_FILE:-}" ] \
		&& jq -e --arg repo "${SOURCE_REPO,,}" --arg workflow_id "${suspect_workflow_id}" --arg branch "${suspect_branch}" --arg sha "${HEAD_SHA:-}" \
			'((.repo // "") | ascii_downcase) == $repo and .workflow_id == $workflow_id and .branch == $branch and .failing_sha == $sha and (.last_green | type == "object") and (.compare | type == "object")' \
			"${SUSPECT_SCOPE_HANDOFF_FILE}" >/dev/null 2>&1; then
		# The handoff's baseline replaces the reproduction cache's, so the baseline
		# and the cached compare always come from the same lookup (a cached failed
		# reproduction lookup would otherwise end P3 at no_last_green).
		if jq -c '.last_green' "${SUSPECT_SCOPE_HANDOFF_FILE}" > "${suspect_dir}/last_green.json" 2>/dev/null \
			&& [[ " ${suspect_args[*]} " != *" --last-green-json "* ]]; then
			suspect_args+=(--last-green-json "${suspect_dir}/last_green.json")
		fi
		if jq -c '{green_sha, failing_sha, compare}' "${SUSPECT_SCOPE_HANDOFF_FILE}" > "${suspect_dir}/compare_cache.json" 2>/dev/null; then
			suspect_args+=(--compare-json "${suspect_dir}/compare_cache.json")
		fi
	fi
	suspect_trend_file="${RUNTIME_DIR}/trend/trend.md"
	if [ -s "${suspect_trend_file}" ]; then
		suspect_args+=(--trend-file "${suspect_trend_file}")
	fi
	if ! suspect_json="$(GH_RETRY_MAX_ATTEMPTS=1 python3 "${HEAL_PY}" suspect-commits --repo "${SOURCE_REPO}" \
		--failing-sha "${HEAD_SHA:-}" --workflow-id "${suspect_workflow_id}" --branch "${suspect_branch}" \
		--before "${suspect_before}" --default-branch "${suspect_default_branch}" \
		--out "${suspect_dir}/section.md" --files-out "${suspect_dir}/compare_files.json" "${suspect_args[@]}" 2>/dev/null)" \
		|| ! jq -e 'type == "object" and (.outcome | type == "string")' <<< "${suspect_json}" >/dev/null 2>&1; then
		log "suspect_commits outcome=partial reason=helper_failed"
		return 0
	fi
	suspect_outcome="$(jq -r '.outcome' <<< "${suspect_json}" | tr -cd 'a-z_' | head -c 20)"
	case "${suspect_outcome}" in ok|partial|skipped) ;; *) suspect_outcome="partial" ;; esac
	suspect_reason="$(jq -r '.reason // ""' <<< "${suspect_json}" | tr -cd 'a-z_' | head -c 40)"
	[ -n "${suspect_reason}" ] || suspect_reason="malformed"
	if [ "${suspect_reason}" = helper_failed ]; then
		# The helper could not write its outputs: log the short form and attach nothing.
		log "suspect_commits outcome=partial reason=helper_failed"
		return 0
	fi
	suspect_commits_n="$(jq -r '(.commits // 0) | tostring' <<< "${suspect_json}" 2>/dev/null | tr -cd '0-9' | head -c 3 || true)"
	suspect_files_n="$(jq -r '(.pipeline_files // 0) | tostring' <<< "${suspect_json}" 2>/dev/null | tr -cd '0-9' | head -c 3 || true)"
	suspect_slow_n="$(jq -r '(.slow_day_commits // 0) | tostring' <<< "${suspect_json}" 2>/dev/null | tr -cd '0-9' | head -c 3 || true)"
	suspect_calls="$(jq -r '(.calls // 0) | tostring' <<< "${suspect_json}" 2>/dev/null | tr -cd '0-9' | head -c 3 || true)"
	suspect_last_green="$(jq -r '.last_green // ""' <<< "${suspect_json}" 2>/dev/null | tr -cd 'a-z' | head -c 10 || true)"
	case "${suspect_last_green}" in cached|fetched|none) ;; *) suspect_last_green="none" ;; esac
	log "suspect_commits outcome=${suspect_outcome} reason=${suspect_reason} commits=${suspect_commits_n:-0} files=${suspect_files_n:-0} slow_day_commits=${suspect_slow_n:-0} calls=${suspect_calls:-0} last_green=${suspect_last_green}"
	if [ "${suspect_outcome}" != skipped ] && [ -s "${suspect_dir}/section.md" ]; then
		SUSPECT_COMMITS_FILE="${suspect_dir}/section.md"
	fi
	if [ -s "${suspect_dir}/compare_files.json" ]; then
		SUSPECT_COMPARE_FILES_FILE="${suspect_dir}/compare_files.json"
	fi
	return 0
}
_heal_build_suspect_commits || { SUSPECT_COMMITS_FILE=""; log "suspect_commits outcome=partial reason=helper_failed"; }

# --- Code-ref routing (P6 step 1, Refs #8434) --------------------------------

# _heal_code_ref_route
#   With WORKFLOW_HEAL_CODE_REF_ROUTING_ENABLED=true, runs inside the Route
#   block's workflow-defect / inconclusive arm after today's target is chosen
#   and before _open_issue renders the routing header. `code-ref` (pure
#   Python) picks the failing child run: the last eligible run the failed logs
#   link to (${RUNTIME_DIR}/linked_runs/, already read by
#   _heal_fetch_linked_runs), else the newest eligible issue-linked run of the
#   evidence pack's reads (${RUNTIME_DIR}/evidence_pack_api/, P1). When its
#   branch differs from the failed run's branch and the current target, its
#   workflow is in the frozen `self_workflows` scope and the routing probe
#   (validate_heal_issue_body_routing) accepts it, TARGET_BRANCH becomes that
#   branch (TARGET_BRANCH_SOURCE=code_ref); the Route block's branch-exists
#   check restores the prior target when it is missing. Sets CODE_REF_LINE
#   (`<branch>@<sha>`, or the payload's script_ref when no child qualifies),
#   CODE_REF_OUTCOME and CODE_REF_REASON. Only this repository's workflow_run
#   reports (and, for the line only, autofix_failure reports with a
#   script_ref) qualify. A helper failure keeps today's target.
_heal_code_ref_route()
{
	local code_ref_dir="${RUNTIME_DIR}/code_ref"
	local code_ref_json="" code_ref_requests_json="" code_ref_id="" code_ref_exclude_ids="" code_ref_api_dir=""
	local code_ref_branch="" code_ref_retarget="" code_ref_outcome="" code_ref_reason=""
	local -a code_ref_logs=() code_ref_extra_args=()
	[ "${CODE_REF_ROUTING_ENABLED}" = true ] || return 0
	CODE_REF_LINE=""
	if [ "${SOURCE_REPO,,}" != "${SELF_REPO,,}" ] \
		|| { [ "${SOURCE_KIND:-}" != workflow_run ] && { [ "${SOURCE_KIND:-}" != autofix_failure ] || [ -z "${PAYLOAD_SCRIPT_REF:-}" ]; }; }; then
		CODE_REF_OUTCOME=skipped
		CODE_REF_REASON=not_eligible
		return 0
	fi
	# Stale responses from an earlier call must never be reused; the directory
	# is this function's own scratch space under RUNTIME_DIR.
	rm -rf "${code_ref_dir}"
	if [ "${SOURCE_KIND}" = workflow_run ] && [ -s "${SUMMARIES_FILE:-}" ]; then
		mapfile -t code_ref_logs < <(jq -r '.[] | .log_file // empty' "${SUMMARIES_FILE}" 2>/dev/null)
		code_ref_exclude_ids="$(jq -r '[.run_refs[]?.run_id | tostring] | join(",")' "${PAYLOAD_FILE:-}" 2>/dev/null || true)"
	fi
	if [ "${EVIDENCE_PACK_ENABLED}" = true ]; then
		# P1 data: issue-linked runs from the evidence pack's reads; no GET here.
		code_ref_api_dir="${RUNTIME_DIR}/evidence_pack_api"
	elif [ "${#code_ref_logs[@]}" -gt 0 ]; then
		# API budget (CLAUDE.md §14): audited reads first. _heal_fetch_linked_runs
		# already saved ${RUNTIME_DIR}/linked_runs/run-<id>.json for the linked
		# runs it read, and `code-ref-requests` leaves those out; the P1 runs
		# listing (_heal_fetch_evidence_pack_api) is not read with the pack off,
		# and adding it would exceed this step's budget. What remains is one
		# single-attempt `GET actions/runs/<id>` per uncached log-linked run, at
		# most 3 (CODE_REF_MAX_LOOKUPS).
		code_ref_requests_json="$(python3 "${HEAL_PY}" code-ref-requests --log-files "${code_ref_logs[@]}" --repo "${SOURCE_REPO}" \
			--exclude-run-ids "${code_ref_exclude_ids}" --linked-dir "${RUNTIME_DIR}/linked_runs" 2>/dev/null)" || code_ref_requests_json='[]'
		jq -e 'type == "array"' <<< "${code_ref_requests_json}" >/dev/null 2>&1 || code_ref_requests_json='[]'
		mkdir -p "${code_ref_dir}" || { CODE_REF_OUTCOME=partial; CODE_REF_REASON=helper_failed; return 0; }
		while IFS= read -r code_ref_id; do
			[[ "${code_ref_id}" =~ ^[0-9]+$ ]] || continue
			if ! GH_RETRY_MAX_ATTEMPTS=1 gh_api_json_to_file "${code_ref_dir}/run-${code_ref_id}.json" gh api --method GET "repos/${SOURCE_REPO}/actions/runs/${code_ref_id}" 2>/dev/null; then
				rm -f "${code_ref_dir}/run-${code_ref_id}.json"
				code_ref_extra_args=(--lookup-failed)
				continue
			fi
			# Same identity and repository checks as _heal_fetch_linked_runs.
			if ! jq -e --arg id "${code_ref_id}" --arg repo "${SOURCE_REPO}" \
				'type == "object" and ((.id | tostring) == $id) and (.repository.full_name | type == "string") and ((.repository.full_name | ascii_downcase) == ($repo | ascii_downcase))' \
				"${code_ref_dir}/run-${code_ref_id}.json" >/dev/null 2>&1; then
				rm -f "${code_ref_dir}/run-${code_ref_id}.json"
				code_ref_extra_args=(--lookup-failed)
			fi
		done < <(jq -r '.[:3][] | tostring' <<< "${code_ref_requests_json}" 2>/dev/null)
	fi
	if ! code_ref_json="$(python3 "${HEAL_PY}" code-ref --repo "${SOURCE_REPO}" \
		--failed-head-branch "${HEAD_BRANCH:-}" --current-target "${TARGET_BRANCH:-}" --integration-branch "" \
		--scope-json "${SCOPE_INPUTS_FROZEN:-}" --log-files "${code_ref_logs[@]}" --exclude-run-ids "${code_ref_exclude_ids}" \
		--linked-dir "${RUNTIME_DIR}/linked_runs" --fetched-dir "${code_ref_dir}" --evidence-api-dir "${code_ref_api_dir}" \
		--script-ref "${PAYLOAD_SCRIPT_REF:-}" --mirror-branch "${HEAL_PIPELINE_MIRROR_BRANCH}" "${code_ref_extra_args[@]}" 2>/dev/null)" \
		|| ! jq -e 'type == "object" and (.outcome | type == "string") and (.reason | type == "string")' <<< "${code_ref_json}" >/dev/null 2>&1; then
		CODE_REF_OUTCOME=partial
		CODE_REF_REASON=helper_failed
		return 0
	fi
	code_ref_outcome="$(jq -r '.outcome' <<< "${code_ref_json}" 2>/dev/null | tr -cd 'a-z_' | head -c 20 || true)"
	code_ref_reason="$(jq -r '.reason' <<< "${code_ref_json}" 2>/dev/null | tr -cd 'a-z_' | head -c 40 || true)"
	CODE_REF_OUTCOME="${code_ref_outcome:-partial}"
	CODE_REF_REASON="${code_ref_reason:-helper_failed}"
	# compose-issue validates the line again; the filter keeps it one token.
	CODE_REF_LINE="$(jq -r '.line // ""' <<< "${code_ref_json}" 2>/dev/null | tr -cd 'A-Za-z0-9._/@-' | head -c 260 || true)"
	code_ref_retarget="$(jq -r 'if .retarget == true then "true" else "false" end' <<< "${code_ref_json}" 2>/dev/null || echo false)"
	if [ "${code_ref_retarget}" = true ] && [ "${SOURCE_KIND}" = workflow_run ]; then
		code_ref_branch="$(jq -r '.branch // ""' <<< "${code_ref_json}" 2>/dev/null | tr -cd 'A-Za-z0-9._/-' | head -c 200 || true)"
		if [[ "${code_ref_branch}" =~ ^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$ ]] && [[ "${code_ref_branch}" != *..* ]] && [ "${code_ref_branch}" != "${TARGET_BRANCH}" ]; then
			CODE_REF_PRIOR_TARGET="${TARGET_BRANCH}"
			CODE_REF_PRIOR_SOURCE="${TARGET_BRANCH_SOURCE}"
			log "target_branch_retarget from=${TARGET_BRANCH:-default} to=${code_ref_branch} reason=code_ref"
			TARGET_BRANCH="${code_ref_branch}"
			TARGET_BRANCH_SOURCE=code_ref
		fi
	fi
	return 0
}

# --- Run the diagnosis model -----------------------------------------------

PROMPT_FILE="${RUNTIME_DIR}/codex_prompt.txt"
DIAG_FILE="${RUNTIME_DIR}/diagnosis.md"
DIAGNOSIS_FALLBACK_REASON="produced no output"
: > "${DIAG_FILE}"
# Which agents.md context the prompt carries (index|excerpt|absent); logged
# after the prompt is built and used to include agents.md in the snapshot.
heal_agents_context_mode=absent

{
	echo "=== SYSTEM INSTRUCTIONS ==="
	cat unattended_system_instructions.md 2>/dev/null || true
	echo
	if [ -f agents.md ]; then
		echo "=== REPO ARCHITECTURE (coding-workflows) ==="
		# An index, never the whole file: agents.md passed 2.6 MB and every
		# diagnosis was refused with "Prompt is too long" (run 51892280758).
		# The model reads the sections it needs from the working tree: the
		# isolated run below adds agents.md with --include, because the
		# read-only snapshot skips files over 2 MiB.
		heal_agents_index_file="${RUNTIME_DIR}/heal_agents_index.txt"
		rm -f -- "${heal_agents_index_file}"
		if bash scripts/build_static_context.sh agents-index "${heal_agents_index_file}" agents.md >/dev/null 2>&1 \
			&& [ -s "${heal_agents_index_file}" ]; then
			cat "${heal_agents_index_file}"
			heal_agents_context_mode=index
		else
			# At most 100000 bytes, cut at the last whole line (never mid UTF-8).
			LC_ALL=C awk '{ n += length($0) + 1; if (n > 100000) exit; print }' agents.md || true
			heal_agents_context_mode=excerpt
			printf '\n[... agents.md cut at 100000 bytes; read the rest from agents.md in the working tree ...]\n'
		fi
		echo
	fi
	if [ -f scripts/render_prompt.sh ]; then
		bash scripts/render_prompt.sh "${PROMPT_FILE_SRC}" 2>/dev/null || cat "${PROMPT_FILE_SRC}"
	else
		cat "${PROMPT_FILE_SRC}" 2>/dev/null || true
	fi
	echo
	echo "=== FAILURE CONTEXT ==="
	echo "HEAL_SOURCE_DIR: ${HEAL_SOURCE_NOTE}"
	echo "HEAL_BRANCH_TIP_DIR: ${HEAL_BRANCH_TIP_NOTE}"
	echo "Source repository: ${SOURCE_REPO}"
	echo "Report kind: ${SOURCE_KIND}"
	if [ "${SOURCE_KIND}" = "autofix_failure" ]; then
		echo "Failed review/autofix run on pull request #${ISSUE_NUMBER} -- ${ISSUE_TITLE}"
		echo "URL: ${ISSUE_URL}"
		echo "Workflow: ${PAYLOAD_WORKFLOW_NAME}"
		echo "Failure reason: ${FAILURE_REASON}"
		echo "Consecutive failed review runs on this PR: ${FAILURE_STREAK:-1}"
		echo "PR labels: $(_pf '.labels | join(", ")')"
	elif [ "${SOURCE_KIND}" = "phase_failure" ]; then
		echo "Failed ${FAILURE_REASON%_failed} run on issue #${ISSUE_NUMBER} -- ${ISSUE_TITLE}"
		echo "URL: ${ISSUE_URL}"
		echo "Workflow: ${PAYLOAD_WORKFLOW_NAME}"
		echo "Failure reason: ${FAILURE_REASON}"
		echo "Consecutive failed ${FAILURE_REASON%_failed} runs on this issue: ${FAILURE_STREAK:-1}"
		echo "Issue labels: $(_pf '.labels | join(", ")')"
	elif [ "${SOURCE_KIND}" = "validation_failure" ]; then
		echo "Failed runtime validation run for tracking issue #${ISSUE_NUMBER}, owned by the validation harness this repository ships"
		echo "Workflow: ${PAYLOAD_WORKFLOW_NAME}"
		echo "Validation stage: ${VALIDATION_STAGE:-unknown}  reason: ${VALIDATION_REASON:-unknown}"
		echo "Error signature (normalised, UNTRUSTED): ${VALIDATION_SIGNATURE:-none}"
	elif [ "${SOURCE_KIND}" = "engine_fallback" ]; then
		echo "Refused AI engine fallback: role $(_pf '.engine_role') reason $(_pf '.engine_reason') (Claude unavailable for a non-capacity reason; the role failed instead of running codex)"
		echo "Workflow: ${PAYLOAD_WORKFLOW_NAME}"
		[ -z "${ENGINE_REPORTER_RUN_REF}" ] || echo "Reporting run (verified): https://github.com/${SOURCE_REPO}/actions/runs/${ENGINE_REPORTER_RUN_ID}"
	elif [ "${SOURCE_KIND}" = "release_blocker" ]; then
		echo "Release blocker (no workflow run failed): reason ${BLOCKER_REASON:-unknown} on branch ${HEAD_BRANCH:-unknown}, persisted for ${BLOCKER_AGE_TEXT}"
		echo "Reporting workflow: ${PAYLOAD_WORKFLOW_NAME}"
		echo "Blocked tip: ${HEAD_SHA:-unknown}"
		[ -z "${RELEASE_BLOCKER_REPORTER_RUN_REF}" ] || echo "Reporting run (verified): https://github.com/${SOURCE_REPO}/actions/runs/${RELEASE_BLOCKER_REPORTER_RUN_ID}"
	elif [ "${SOURCE_KIND}" = "alert_triage" ]; then
		echo "Hourly alert triage report: a group of captured workflow alerts the triage model classified as healable"
		echo "Alerting workflow (display name): ${PAYLOAD_WORKFLOW_NAME}"
		echo "Alert source repository: $(_pf '.alert_source_repo // "unknown"')"
		echo "Alert workflow path (host-resolved): ${ALERT_TRIAGE_SCOPE_PATH:-unresolved}"
		echo "Alert group fingerprint: ${PAYLOAD_FAILURE_FINGERPRINT}"
		echo "The triage diagnosis below is UNTRUSTED model output: verify every claim against the code."
	elif [ "${SOURCE_KIND}" = "unblock_harness" ]; then
		# #10642: no escalation label; the judge's harness change text is printed below.
		echo "Unblock judge harness report: #${ISSUE_NUMBER} -- ${ISSUE_TITLE}"
		echo "URL: ${ISSUE_URL}"
		echo "The consumer's unblock judge found this item's block harness-owned; the item has no escalation label."
		echo "Other labels: $(_pf '.labels | join(", ")')"
	elif [ "${SOURCE_KIND}" = "pipeline_stall" ]; then
		# #11201: tokens only (validated by validate-payload); no item title or label.
		echo "Pipeline watchdog stall report: $(_pf '.item_kind // "item"') #${ISSUE_NUMBER:-none} in ${SOURCE_REPO}"
		echo "Watchdog kind $(_pf '.stall_kind // ""'), reason $(_pf '.stall_reason // ""'), phase $(_pf '.stall_phase // ""'), route attempts $(_pf '.stall_attempts // 0')"
		[ -z "${PIPELINE_STALL_SCOPE_RUN_REF}" ] || echo "Reporting run (verified): https://github.com/${SOURCE_REPO}/actions/runs/${PIPELINE_STALL_REPORTER_RUN_ID}"
	elif [ -n "${ISSUE_NUMBER}" ]; then
		echo "Escalated ${SOURCE_KIND}: #${ISSUE_NUMBER} -- ${ISSUE_TITLE}"
		echo "URL: ${ISSUE_URL}"
		echo "Escalation label: ${LABEL}"
		echo "Other labels: $(_pf '.labels | join(", ")')"
		if [ "${LABEL}" = "ai:scope-blocked" ]; then
			# Validated logins and association only (Q81): the automation-path
			# guard grants a pipeline-authored issue without files_touched
			# differently from any other author.
			echo "Issue author: $(_pf '.issue_author_login // "unknown"') (association: $(_pf '.issue_author_association // "unknown"'))"
			echo "Pipeline account (the reporter's identity): $(_pf '.reporter_pipeline_login // "unknown"')"
		fi
	else
		echo "Failed workflow: ${PAYLOAD_WORKFLOW_NAME} (conclusion: $(_pf '.conclusion // "unknown"'))"
		echo "Branch: ${HEAD_BRANCH:-unknown}  Head SHA: ${HEAD_SHA:-unknown}"
	fi
	[ -z "${WRAPPER_SHA}" ] || echo "Consumer wrapper release pin: ${WRAPPER_SHA}"
	echo
	if [ -n "${ISSUE_NUMBER}" ]; then
		echo "--- Issue / PR body excerpt (UNTRUSTED) ---"
		_pf '.issue_excerpt'
		echo
		echo "--- Latest comments excerpt (UNTRUSTED) ---"
		_pf '.comments_excerpt'
		echo
	fi
	if [ "${SOURCE_KIND}" = "autofix_failure" ] || [ "${SOURCE_KIND}" = "engine_fallback" ] || [ "${SOURCE_KIND}" = "alert_triage" ] \
		|| [ "${SOURCE_KIND}" = "unblock_harness" ] || [ "${SOURCE_KIND}" = "pipeline_stall" ]; then
		echo "--- Failure evidence from the reporting run (UNTRUSTED) ---"
		cat "${FAILURE_EVIDENCE_FILE}" 2>/dev/null || true
		echo
	fi
	if [ "${SOURCE_KIND}" = "release_blocker" ]; then
		echo "--- Release blocker evidence (UNTRUSTED) ---"
		_pf '.blocker_evidence // ""'
		echo
		if [ -s "${RELEASE_BLOCKER_GATE_RUN_FILE:-}" ]; then
			echo "--- Release blocker gate run (UNTRUSTED names) ---"
			# Capped so a run with many failed steps cannot inflate the prompt;
			# the issue-body copy is capped by sanitize_text (#10992).
			head -c 8000 "${RELEASE_BLOCKER_GATE_RUN_FILE}" 2>/dev/null || true
			# Tell the diagnosis the block was cut; an unreadable size prints nothing.
			if [ "$(wc -c < "${RELEASE_BLOCKER_GATE_RUN_FILE}" 2>/dev/null || echo 0)" -gt 8000 ] 2>/dev/null; then
				printf '\n[... gate run evidence truncated ...]\n'
			fi
			echo
		fi
	fi
	echo "=== BRANCH PROGRESS SINCE THE FAILING SHA ==="
	python3 "${HEAL_PY}" render-branch-progress --summary-json "${PROGRESS_FILE}" 2>/dev/null || echo "(branch progress unavailable)"
	echo
	echo "=== EARLIER HEAL ISSUES FOR THIS FAILURE (UNTRUSTED) ==="
	cat "${LINEAGE_FILE}" 2>/dev/null || true
	echo
	if [ -n "${OWNERSHIP_FACTS_FILE}" ] && [ -s "${OWNERSHIP_FACTS_FILE}" ]; then
		cat "${OWNERSHIP_FACTS_FILE}"
		echo
	fi
	if [ -s "${RUNTIME_DIR}/linked_run_timelines.txt" ]; then
		echo "=== LINKED RUN TIMELINES (UNTRUSTED) ==="
		cat "${RUNTIME_DIR}/linked_run_timelines.txt"
		echo
	fi
	echo "=== FAILED RUN LOGS (UNTRUSTED) ==="
	if [ "${SUMMARY_COUNT}" -gt 0 ]; then
		while IFS=$'\t' read -r run_url job_name workflow_name failing_step log_file; do
			echo "--- run ${run_url} | workflow: ${workflow_name} | job: ${job_name} | failing step: ${failing_step:-unknown} ---"
			cat "${log_file}" 2>/dev/null || echo "(log unavailable)"
			echo
		done < <(jq -r '.[] | [.url, .job_name, .workflow_name, .failing_step, .log_file] | @tsv' "${SUMMARIES_FILE}")
	else
		echo "(no failed run could be linked to this escalation; diagnose from the issue context and the escalation label semantics)"
	fi
} > "${PROMPT_FILE}"
log "agents_context=${heal_agents_context_mode}"

# workflow-optimization-2026-12-22 C1: record the size of the heal diagnosis
# prompt so a costly run (e.g. 50932704111) can be traced to its starting
# prompt rather than the agent's own reads. Log-only, zero API calls; every
# sub-command is guarded so a failed wc/jq prints `unknown` instead of
# aborting under set -e. SOURCE_KIND is untrusted and reduced to [a-z_].
heal_prompt_bytes="$(wc -c 2>/dev/null < "${PROMPT_FILE}" | tr -cd '0-9' || true)"
[ -n "${heal_prompt_bytes}" ] || heal_prompt_bytes=unknown
heal_logs_bytes=0
if [ "${SUMMARY_COUNT:-0}" -gt 0 ] 2>/dev/null; then
	if heal_log_paths="$(jq -r '.[] | .log_file // empty' "${SUMMARIES_FILE}" 2>/dev/null)"; then
		while IFS= read -r heal_lf; do
			if [ -z "${heal_lf}" ] || [ ! -f "${heal_lf}" ]; then
				continue
			fi
			heal_lf_bytes="$(wc -c 2>/dev/null < "${heal_lf}" | tr -cd '0-9' || true)"
			if [ -z "${heal_lf_bytes}" ]; then
				heal_logs_bytes=unknown
				break
			fi
			heal_logs_bytes=$(( heal_logs_bytes + heal_lf_bytes ))
		done <<< "${heal_log_paths}"
	else
		heal_logs_bytes=unknown
	fi
fi
heal_runs_token="$(printf '%s' "${SUMMARY_COUNT:-}" | tr -cd '0-9' || true)"
[ -n "${heal_runs_token}" ] || heal_runs_token=unknown
heal_kind_token="$(printf '%s' "${SOURCE_KIND:-}" | tr -cd 'a-z_' || true)"
[ -n "${heal_kind_token}" ] || heal_kind_token=unknown
log "prompt_bytes=${heal_prompt_bytes} logs_bytes=${heal_logs_bytes} runs=${heal_runs_token} kind=${heal_kind_token}"

# The failed-run logs, issue and comment excerpts are untrusted, so the
# agent runs in the credential-free, network-isolated container
# (scripts/codex_isolated_exec.sh, read-only): beyond the env -u below it
# never holds the OpenRouter key or a checkout's .git. The two source
# worktrees the prompt names are mounted read-only at their own paths.
heal_isolated_args=(run --mode read-only)
for heal_include_dir in "${HEAL_SOURCE_DIR}" "${HEAL_BRANCH_TIP_DIR}"; do
	if [ -d "${heal_include_dir}" ]; then
		heal_isolated_args+=(--include "${heal_include_dir}")
	fi
done
# agents.md is over the read-only snapshot's 2 MiB per-file cap, so the index
# in the prompt would name a file the model cannot open. An include inside the
# workdir is copied into the snapshot at the same path (include cap 256 MiB),
# and it is the same file the index was built from, so line numbers match.
if [ "${heal_agents_context_mode}" != "absent" ] && [ -f agents.md ] && [ ! -L agents.md ]; then
	heal_isolated_args+=(--include "${PWD}/agents.md")
fi
# The WORKFLOW_HEAL role picks its engine with claude_run_selected from this
# script's own (trusted) directory: on codex, or when Claude is unavailable
# (exit 75), it runs the unchanged isolated codex command below; the Claude
# engine runs in the same credential-free container with the source worktrees
# mounted read-only (AI_ENGINE_INCLUDE_PATHS). Without the engine helper the
# codex command runs as before.
heal_script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
heal_codex_cmd=(bash "${heal_script_dir}/codex_isolated_exec.sh" "${heal_isolated_args[@]}" --
	--ask-for-approval never
	-c model_verbosity="${MODEL_VERBOSITY:-low}"
	-c include_apply_patch_tool=false
	-c 'shell_environment_policy.ignore_default_excludes=false'
	-c 'shell_environment_policy.filters.OPENROUTER_API_KEY="exclude"'
	exec --skip-git-repo-check
	--model "${MODEL_EDITOR:-openai/gpt-6-sol}"
	--sandbox read-only)
heal_engine_helper="${heal_script_dir}/ai_engine.sh"
heal_include_paths=""
heal_include_newline=$'\n'
for heal_include_dir in "${HEAL_SOURCE_DIR}" "${HEAL_BRANCH_TIP_DIR}"; do
	if [ -d "${heal_include_dir}" ]; then
		heal_include_paths="${heal_include_paths:+${heal_include_paths}${heal_include_newline}}${heal_include_dir}"
	fi
done
if [ "${heal_agents_context_mode}" != "absent" ] && [ -f agents.md ] && [ ! -L agents.md ]; then
	heal_include_paths="${heal_include_paths:+${heal_include_paths}${heal_include_newline}}${PWD}/agents.md"
fi
heal_engine_ready=false
if [ -f "${heal_engine_helper}" ] && [ ! -L "${heal_engine_helper}" ] \
	&& bash -c 'source "$0" >/dev/null 2>&1 && declare -F claude_run_selected >/dev/null' "${heal_engine_helper}" 2>/dev/null; then
	heal_engine_ready=true
fi
if command -v codex >/dev/null 2>&1; then
	heal_model_rc=0
	if [ "${heal_engine_ready}" = "true" ]; then
		env -u GH_TOKEN -u GITHUB_TOKEN -u TG_BOT_SECRET -u TG_ADMIN_CHAT_ID -u TG_CHAT_ID \
			AI_ENGINE_INCLUDE_PATHS="${heal_include_paths}" \
			AI_ENGINE_MODEL_HINT="${MODEL_EDITOR:-}" AI_ENGINE_EFFORT_HINT="${MODEL_REASONING_EFFORT:-}" \
			bash -c 'source "$0"; claude_run_selected "$@"' "${heal_engine_helper}" \
			WORKFLOW_HEAL "${PROMPT_FILE}" "${DIAG_FILE}" "${PWD}" --codex-stdio -- "${heal_codex_cmd[@]}" \
			2> >(tee -a "${RUNTIME_DIR}/codex_log.txt" >&2) || heal_model_rc=$?
	else
		echo "AI_ENGINE_FALLBACK role=WORKFLOW_HEAL reason=engine_support_missing" >&2
		env -u GH_TOKEN -u GITHUB_TOKEN -u TG_BOT_SECRET -u TG_ADMIN_CHAT_ID -u TG_CHAT_ID \
			"${heal_codex_cmd[@]}" \
			< "${PROMPT_FILE}" \
			> "${DIAG_FILE}" 2> >(tee -a "${RUNTIME_DIR}/codex_log.txt" >&2) || heal_model_rc=$?
	fi
	if [ "${heal_model_rc}" -eq 0 ]; then
		:
	elif [ "${heal_model_rc}" -eq 80 ]; then
		# Claude capacity wait (issue #7370): no codex diagnosis and no issue
		# filed; the run is recorded for the capacity-resume pass to re-run.
		VALIDATION_ROUTE_SKIP_REASON="claude_capacity_wait"
		log "skip reason=claude_capacity_wait"
		exit 0
	else
		log "warn codex_exec_nonzero"
		DIAGNOSIS_FALLBACK_REASON="failed (codex exited non-zero)"
		: > "${DIAG_FILE}"
	fi
else
	log "warn codex_unavailable; filing raw context only"
	DIAGNOSIS_FALLBACK_REASON="could not run (codex unavailable)"
fi

# Set when the intake wrote the fallback diagnosis below (model failed,
# unavailable or silent); the single-failure inconclusive gate (#11918) never
# suppresses such a report. DIAGNOSIS_FALLBACK_REASON is always non-empty, so
# it cannot tell the two cases apart.
HEAL_DIAGNOSIS_FALLBACK_USED="false"
if [ ! -s "${DIAG_FILE}" ]; then
	HEAL_DIAGNOSIS_FALLBACK_USED="true"
	{
		echo "## Classification"
		echo
		echo "inconclusive"
		echo
		echo "## Summary"
		echo
		echo "Automated diagnosis ${DIAGNOSIS_FALLBACK_REASON}. The raw failure context is included below for follow-up."
		echo
		echo "## Evidence"
		echo
		echo '```'
		if [ "${#LOG_FILES[@]}" -gt 0 ]; then
			head -200 "${LOG_FILES[0]}" 2>/dev/null || echo "(context unavailable)"
		else
			echo "(no failed run logs were linked)"
		fi
		echo '```'
	} > "${DIAG_FILE}"
fi

CLASSIFICATION="$(python3 "${HEAL_PY}" parse-classification --diagnosis-file "${DIAG_FILE}" 2>/dev/null || echo "inconclusive")"
# The model's own verdict, before the intake remaps below; the single-failure
# inconclusive gate (#11918) only gates an `inconclusive` the model gave itself.
MODEL_CLASSIFICATION="${CLASSIFICATION}"
log "classification=${CLASSIFICATION} source=${SOURCE_LABEL} fp=${FP} gen=${GEN}"

# A pipeline watchdog stall report (#10796 kind 7, #11201) is always filed as
# `inconclusive`: the watchdog saw an item stop moving after its routes ran out,
# not a failed run, so the cause is unknown until someone reads the history.
# This runs before the already-fixed and transient handling, so neither can
# suppress the issue; the diagnosis text is kept for the follow-up.
if [ "${SOURCE_KIND}" = "pipeline_stall" ] && [ "${CLASSIFICATION}" != "inconclusive" ]; then
	log "classification_remapped from=${CLASSIFICATION} to=inconclusive reason=pipeline_stall source=${SOURCE_LABEL} fp=${FP} gen=${GEN}"
	PIPELINE_STALL_DIAG_CLASSIFICATION="${CLASSIFICATION}"
	CLASSIFICATION="inconclusive"
	{
		echo "> **Heal intake note:** the diagnosis below classified this pipeline watchdog stall as \`${PIPELINE_STALL_DIAG_CLASSIFICATION}\`. A stall report carries no failed run, so it is always filed as \`inconclusive\`. Confirm the cause from the route history and the watchdog lines before planning a fix."
		echo
		cat "${DIAG_FILE}"
	} > "${DIAG_FILE}.tmp" && mv "${DIAG_FILE}.tmp" "${DIAG_FILE}"
fi

# An `already-fixed` answer suppresses the issue, so it has to be checkable:
# the `## Fixed by` section must cite a commit that landed on the branch after
# the failing SHA. Anything less is filed as `inconclusive`, with a note.
ALREADY_FIXED_COMMITS=""
if [ "${CLASSIFICATION}" = "already-fixed" ]; then
	ALREADY_FIXED_CHECK_FILE="${RUNTIME_DIR}/already_fixed_check.json"
	python3 "${HEAL_PY}" check-already-fixed --diagnosis-file "${DIAG_FILE}" --summary-json "${PROGRESS_FILE}" > "${ALREADY_FIXED_CHECK_FILE}" 2>/dev/null \
		|| printf '{"ok": false, "reason": "check_failed", "commits": []}\n' > "${ALREADY_FIXED_CHECK_FILE}"
	if jq -e '.ok == true' "${ALREADY_FIXED_CHECK_FILE}" >/dev/null 2>&1; then
		ALREADY_FIXED_COMMITS="$(jq -r '[.commits[] | .[0:12]] | join(",")' "${ALREADY_FIXED_CHECK_FILE}")"
		log "already_fixed_verified commits=${ALREADY_FIXED_COMMITS} branch=${PROGRESS_BRANCH} source=${SOURCE_LABEL} fp=${FP}"
	else
		ALREADY_FIXED_REJECT_REASON="$(jq -r '.reason // "check_failed"' "${ALREADY_FIXED_CHECK_FILE}" 2>/dev/null || echo check_failed)"
		log "warn already_fixed_unverified reason=${ALREADY_FIXED_REJECT_REASON} source=${SOURCE_LABEL} fp=${FP}; filing as inconclusive"
		CLASSIFICATION="inconclusive"
		{
			echo "> **Heal intake note:** the diagnosis below classified this failure as \`already-fixed\`, but the claim could not be verified (\`${ALREADY_FIXED_REJECT_REASON}\`): it must cite, under \`## Fixed by\`, a commit that landed on the branch after the failing SHA. It was filed as \`inconclusive\` instead. Confirm whether the failure still reproduces on the current branch before planning a fix."
			echo
			cat "${DIAG_FILE}"
		} > "${DIAG_FILE}.tmp" && mv "${DIAG_FILE}.tmp" "${DIAG_FILE}"
	fi
fi

# A deterministic failure (the identical-failure cap tripped, or an earlier
# heal of this lineage merged a fix and it came back) is never `transient`:
# a re-run cannot clear it, and a `transient` verdict opens no issue. File it
# as `inconclusive` with a note instead (PR #4443: six identical failures,
# then a generation-2 heal that only added a retry).
if [ "${CLASSIFICATION}" = "transient" ] \
	&& [ "$(python3 "${HEAL_PY}" is-deterministic --payload-json "${PAYLOAD_FILE}" --gen "${GEN}" 2>/dev/null || echo false)" = "true" ]; then
	log "classification_remapped from=transient to=inconclusive reason=deterministic_failure source=${SOURCE_LABEL} fp=${FP} gen=${GEN}"
	CLASSIFICATION="inconclusive"
	{
		echo "> **Heal intake note:** the diagnosis below classified this failure as \`transient\`, but it is deterministic (the same fingerprint repeated, or it came back after an earlier heal of this lineage). A re-run cannot clear it, so it was filed as \`inconclusive\`. Find the deterministic cause; a retry is not an accepted fix."
		echo
		cat "${DIAG_FILE}"
	} > "${DIAG_FILE}.tmp" && mv "${DIAG_FILE}.tmp" "${DIAG_FILE}"
fi

# Reproduction (P2 step 4): a failure the intake reproduced in the gate sandbox
# (it fails at the failing SHA and passes at the last green SHA) is not
# `transient`. Only `reproduced` changes the classification; every other
# reproduction status is shown in the issue body and changes nothing.
if [ "${CLASSIFICATION}" = "transient" ] && [ "${REPRODUCE_ENABLED:-false}" = true ] && [ "${REPRO_STATUS:-}" = "reproduced" ]; then
	log "classification_remapped from=transient to=inconclusive reason=reproduced source=${SOURCE_LABEL} fp=${FP} gen=${GEN}"
	CLASSIFICATION="inconclusive"
	{
		echo "> **Heal intake note:** the diagnosis below classified this failure as \`transient\`, but the heal intake reproduced it: the failing tests fail at the failing SHA and pass at the last green SHA (see \`## Reproduction\`). A re-run cannot clear it, so it was filed as \`inconclusive\`. Find the deterministic cause; a retry is not an accepted fix."
		echo
		cat "${DIAG_FILE}"
	} > "${DIAG_FILE}.tmp" && mv "${DIAG_FILE}.tmp" "${DIAG_FILE}"
fi

# Single-failure inconclusive gate (issue #11918): a phase_failure report the
# diagnosis model itself classified `inconclusive` on its first failure opens
# no heal issue (#10053: held UNVERIFIED, expired unfixed). The first report
# leaves a per-fingerprint marker in the rolling actions/cache map the workflow
# restores before this step (WORKFLOW_HEAL_INCONCLUSIVE_SEEN_FILE) and saves
# after it; a second report of the same fingerprint inside the window, a streak
# of 2 or more, a lineage generation of 2 or more, heal-scope recovery, the
# intake's fallback diagnosis, every intake remap, and any unknown input (a
# missing lookup, an unreadable marker, a helper or write failure) file the
# report as before. The skip is final (not in the recovery scan's transient
# list). WORKFLOW_HEAL_INCONCLUSIVE_SINGLE_GATE_ENABLED=false restores filing.
INCONCLUSIVE_SINGLE_GATE_ENABLED="${WORKFLOW_HEAL_INCONCLUSIVE_SINGLE_GATE_ENABLED:-true}"
if [ "${SOURCE_KIND:-}" = "phase_failure" ] && [ "${CLASSIFICATION:-}" = "inconclusive" ]; then
	inconclusive_single_out="${RUNTIME_DIR:-/tmp}/inconclusive_single.json"
	if ! python3 "${HEAL_PY}" inconclusive-single-gate \
		--enabled "${INCONCLUSIVE_SINGLE_GATE_ENABLED}" \
		--source-kind "${SOURCE_KIND:-}" \
		--model-classification "${MODEL_CLASSIFICATION:-}" \
		--final-classification "${CLASSIFICATION:-}" \
		--diagnosis-fallback "${HEAL_DIAGNOSIS_FALLBACK_USED:-false}" \
		--diagnosis-file "${DIAG_FILE:-}" \
		--failure-streak "${FAILURE_STREAK:-}" \
		--gen "${GEN:-}" \
		--scope-recovery "${HEAL_SCOPE_RECOVERY_ACTIVE:-false}" \
		--action "${ACTION:-}" \
		--fingerprint "${FP:-}" \
		--seen-file "${WORKFLOW_HEAL_INCONCLUSIVE_SEEN_FILE:-${RUNTIME_DIR:-/tmp}/heal_inconclusive_seen.json}" \
		--seen-lookup "${WORKFLOW_HEAL_INCONCLUSIVE_SEEN_LOOKUP:-unavailable}" \
		--window-days "${WORKFLOW_HEAL_INCONCLUSIVE_SINGLE_WINDOW_DAYS:-7}" \
		> "${inconclusive_single_out}" 2>/dev/null; then
		printf '{"decision":"file","reason":"helper_failed","marker":"none"}\n' > "${inconclusive_single_out}" 2>/dev/null || true
	fi
	inconclusive_single_decision="$(jq -r '.decision // "file"' "${inconclusive_single_out}" 2>/dev/null || echo file)"
	inconclusive_single_reason="$(jq -r '.reason // "helper_failed"' "${inconclusive_single_out}" 2>/dev/null | tr -cd 'a-z_' | head -c 40 || true)"
	inconclusive_single_marker="$(jq -r '.marker // "none"' "${inconclusive_single_out}" 2>/dev/null | tr -cd 'a-z' | head -c 20 || true)"
	inconclusive_single_window="$(jq -r '.window_days // 7' "${inconclusive_single_out}" 2>/dev/null | tr -cd '0-9' | head -c 3 || true)"
	[ -n "${inconclusive_single_reason}" ] || inconclusive_single_reason="helper_failed"
	if [ "${inconclusive_single_decision}" = "skip" ]; then
		if printf 'heal_inconclusive_seen_updated=true\n' >> "${GITHUB_OUTPUT:-/dev/null}" 2>/dev/null; then
			log "skip reason=inconclusive_single source=${SOURCE_LABEL:-unknown} issue=${ISSUE_NUMBER:-none} streak=${FAILURE_STREAK:-none} gen=${GEN:-none} window_days=${inconclusive_single_window:-7} fp=${FP:-none}"
			tg_send_msg "Workflow failure heal: single inconclusive ${SOURCE_KIND} failure from ${SOURCE_LABEL:-unknown} (streak ${FAILURE_STREAK:-none}); no issue opened until the same fingerprint repeats within ${inconclusive_single_window:-7} days."$'\n'"Run: ${RUN_URL:-}" "DEBUG" >/dev/null 2>&1 || true
			exit 0
		fi
		inconclusive_single_reason="output_failed"
	fi
	log "inconclusive_single outcome=file reason=${inconclusive_single_reason} marker=${inconclusive_single_marker:-none} fp=${FP:-none}"
fi

# A validation_failure report never opens an issue in the source repository,
# and a verdict that the failure is not a harness defect opens none here
# either: it is bounced back to the consumer with the diagnosis. This runs
# before the self-inflicted remap below, which would turn pr-/base-self-inflicted
# into workflow-defect (an issue here); the consumer-app-defect route below
# would open an issue in the consumer.
# It also runs after the deterministic remap above, on purpose: a
# `transient` verdict for a deterministic failure (gen > 1: an earlier heal
# of this harness fingerprint merged a fix and the failure came back) is
# already `inconclusive` here and opens a heal issue (`opened`), not a bounce.
# A re-run cannot clear such a failure, so bouncing it would hide a harness
# regression (PR #4443). Only a first-generation `transient` is bounced.
if [ "${SOURCE_KIND:-}" = "validation_failure" ]; then
	case "${CLASSIFICATION}" in
		consumer-app-defect|consumer-config|transient|pr-self-inflicted|base-self-inflicted)
			VALIDATION_ROUTE_OUTCOME="bounced"
			{
				echo "<!-- workflow-failure-heal:outcome -->"
				echo "Workflow failure heal classified this runtime-validation failure as \`${CLASSIFICATION}\` (not a harness defect); no heal issue was opened in either repository."
				echo
				echo "<details><summary>Automated diagnosis</summary>"
				echo
				cat "${DIAG_FILE}"
				echo
				echo "</details>"
				echo
				echo "Heal intake run: ${RUN_URL}"
			} > "${RUNTIME_DIR}/validation_route_comment.md"
			_validation_route_post "${RUNTIME_DIR}/validation_route_comment.md"
			log "no_issue classification=${CLASSIFICATION} kind=validation_failure outcome=bounced source=${SOURCE_LABEL} fp=${FP}"
			tg_send_msg "Workflow failure heal: runtime-validation failure from ${SOURCE_LABEL} classified as ${CLASSIFICATION} (not a harness defect); bounced to the consumer, no issue opened."$'\n'"Run: ${RUN_URL}" "DEBUG" >/dev/null 2>&1 || true
			exit 0
			;;
	esac
fi

# A self-inflicted token is routed as such only when the ownership computed
# above backs it (a crash file in the PR or base diff, or, with no crash file,
# pipeline files the PR changes); otherwise (routing disabled, consumer report,
# ownership none or the other side) it takes today's workflow-defect route.
case "${CLASSIFICATION}" in
	pr-self-inflicted|base-self-inflicted)
		SELF_INFLICTED_EXPECTED="pr"
		[ "${CLASSIFICATION}" = "pr-self-inflicted" ] || SELF_INFLICTED_EXPECTED="base"
		SELF_INFLICTED_REMAP_REASON=""
		if [ "${SELF_INFLICTED_ROUTING_ENABLED,,}" = "false" ]; then
			SELF_INFLICTED_REMAP_REASON="routing_disabled"
		elif [ "${CRASH_OWNERSHIP}" != "${SELF_INFLICTED_EXPECTED}" ]; then
			SELF_INFLICTED_REMAP_REASON="ownership_${CRASH_OWNERSHIP}"
		fi
		if [ -n "${SELF_INFLICTED_REMAP_REASON}" ]; then
			log "classification_remapped from=${CLASSIFICATION} to=workflow-defect reason=${SELF_INFLICTED_REMAP_REASON} source=${SOURCE_LABEL} fp=${FP}"
			CLASSIFICATION="workflow-defect"
		fi
		;;
esac

# An engine_fallback scope names only coding-workflows engine support code
# (ENGINE_FALLBACK_SCOPE_PATHS), never consumer files, and the refusal is
# decided by that harness code. The report has no issue_number, so a
# consumer-app-defect verdict would already file in this repository; the remap
# makes the issue a workflow-defect so it carries the default heal target
# branch (TARGET_BRANCH_DEFAULT, `stable`) and workflow-defect wording, instead
# of no Target branch.
if [ "${SOURCE_KIND}" = "engine_fallback" ] && [ "${CLASSIFICATION}" = "consumer-app-defect" ]; then
	log "classification_remapped from=consumer-app-defect to=workflow-defect reason=engine_fallback_harness_scope source=${SOURCE_LABEL} fp=${FP}"
	CLASSIFICATION="workflow-defect"
fi

# --- Route -----------------------------------------------------------------

_branch_exists()
{
	local repo="$1" branch="$2"
	local encoded_branch=""
	encoded_branch="$(printf '%s' "${branch}" | jq -sRr @uri)"
	[ -n "${encoded_branch}" ] || return 1
	gh_retry gh api "repos/${repo}/branches/${encoded_branch}" >/dev/null 2>&1
}

_comment_on_source()
{
	local body_file="$1"
	[ -n "${ISSUE_NUMBER}" ] || return 0
	if [ "${VALIDATION_ROUTE_ARMED}" = "true" ]; then
		# validation_failure: the one routing comment, marker last.
		_validation_route_post "${body_file}"
		return 0
	fi
	if [ "${REPORT_AUTH}" = "reconstructed" ]; then
		# A recovery-scan replay never posts on the source PR (#7333).
		log "source_comment=skipped_reconstructed source=${SOURCE_LABEL}"
		return 0
	fi
	gh_retry gh api "repos/${SOURCE_REPO}/issues/${ISSUE_NUMBER}/comments" -F body=@"${body_file}" >/dev/null 2>&1 \
		|| log "warn source_comment_failed source=${SOURCE_LABEL}"
}

# Fetch the consumer commit a heal issue will be implemented against (the
# failing head when known, else its default branch) into a private bare repo.
# No credential prompt; any failure leaves the consumer scope unresolved.
_git_fetch_consumer_scope_ref()
{
	local consumer_repo="$1" scope_dir="$2" consumer_ref="HEAD" consumer_auth_header=""
	[[ "${consumer_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || return 1
	if [[ "${HEAD_SHA:-}" =~ ^[0-9a-f]{40}$ ]]; then consumer_ref="${HEAD_SHA}"; fi
	rm -rf -- "${scope_dir}"
	GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null git init --bare -q "${scope_dir}" >/dev/null 2>&1 || return 1
	if [ -n "${GH_TOKEN:-}" ]; then
		consumer_auth_header="AUTHORIZATION: basic $(printf 'x-access-token:%s' "${GH_TOKEN}" | base64 | tr -d '\n')"
	fi
	GIT_TERMINAL_PROMPT=0 GIT_ASKPASS=/bin/true GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null \
		GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0="http.https://github.com/.extraheader" GIT_CONFIG_VALUE_0="${consumer_auth_header}" \
		timeout 120 git --git-dir "${scope_dir}" fetch --quiet --depth 1 "https://github.com/${consumer_repo}.git" "${consumer_ref}" >/dev/null 2>&1
}

# Runs only after the replacement issue exists (#7191). Points the original at
# it with a recovery marker comment, then closes the original as "not planned"
# (attempted even when the comment fails, so it stops matching new reports).
# Never fails the intake: the replacement is already filed.
_heal_scope_recovery_finalize()
{
	local finalize_repo="$1" finalize_url="${2%%[[:space:]]*}" finalize_number="" finalize_marker=""
	local finalize_comment="${RUNTIME_DIR}/heal_scope_recovery_comment.md"
	local finalize_comment_state="failed" finalize_close_state="failed"
	if [[ "${finalize_url}" =~ /issues/([1-9][0-9]*)$ ]]; then
		finalize_number="${BASH_REMATCH[1]}"
	fi
	if [ -n "${finalize_number}" ]; then
		finalize_marker="$(python3 "${HEAL_PY}" heal-scope-recovery marker --replaced-by "${finalize_number}" --repo "${finalize_repo}" 2>/dev/null || true)"
	fi
	if [ -n "${finalize_marker}" ] && [ "${HEAL_RESCOPE_ACTIVE:-false}" = "true" ]; then
		# Heal plan-hold rescope (P3): the rescope marker second to last, the
		# recovery marker last (heal_scope_recovery_check reads the last line).
		local finalize_run_id="${GITHUB_RUN_ID:-0}" finalize_rescope_marker=""
		[[ "${finalize_run_id}" =~ ^[0-9]{1,20}$ ]] || finalize_run_id=0
		finalize_rescope_marker="$(python3 "${HEAL_PY}" heal-scope-rescope marker --outcome replaced --reason denied_covered \
			--paths-file "${HEAL_RESCOPE_PRIORITY_COPY}" --run-id "${finalize_run_id}" 2>/dev/null || true)"
		{
			echo "Workflow failure heal re-issued this held heal issue as ${finalize_url}: its plan was held because it changes files outside this issue's frozen scope, and the scope rendered again from the verified run now includes every one of them. This issue is closed as not planned."
			echo
			echo "Heal intake run: ${RUN_URL}"
			echo
			if [ -n "${finalize_rescope_marker}" ]; then
				echo "${finalize_rescope_marker}"
			fi
			echo "${finalize_marker}"
		} > "${finalize_comment}"
	elif [ -n "${finalize_marker}" ]; then
		{
			echo "Workflow failure heal replaced this issue with ${finalize_url}: this issue has no verifiable \`ai:workflow-heal-scope:v1\` marker, so the implement step cannot run it. The replacement was filed from an authenticated failure report with a freshly rendered scope."
			echo
			echo "Heal intake run: ${RUN_URL}"
			echo
			echo "${finalize_marker}"
		} > "${finalize_comment}"
	fi
	if [ -n "${finalize_marker}" ]; then
		if gh_retry gh api "repos/${HEAL_SCOPE_RECOVERY_REPO}/issues/${HEAL_SCOPE_RECOVERY_ISSUE}/comments" -F body=@"${finalize_comment}" >/dev/null 2>&1; then
			finalize_comment_state="posted"
		fi
	fi
	if gh_retry gh issue close "${HEAL_SCOPE_RECOVERY_ISSUE}" --repo "${HEAL_SCOPE_RECOVERY_REPO}" --reason "not planned" >/dev/null 2>&1; then
		finalize_close_state="done"
	fi
	log "heal_scope_recovery outcome=replaced issue=${HEAL_SCOPE_RECOVERY_ISSUE} repo=${HEAL_SCOPE_RECOVERY_REPO} replacement=${finalize_number:-unknown} replacement_repo=${finalize_repo} comment=${finalize_comment_state} close=${finalize_close_state} fp=${FP}"
	if [ "${HEAL_RESCOPE_ACTIVE:-false}" = "true" ]; then
		log "heal_rescope issue=${HEAL_SCOPE_RECOVERY_ISSUE} outcome=replaced reason=denied_covered replacement=${finalize_number:-unknown} comment=${finalize_comment_state} close=${finalize_close_state} fp=${FP}"
	fi
	if [ "${finalize_comment_state}" != "posted" ] || [ "${finalize_close_state}" != "done" ]; then
		local finalize_reason_text="no scope marker"
		[ "${HEAL_RESCOPE_ACTIVE:-false}" != "true" ] || finalize_reason_text="plan held, re-issued with a wider scope"
		tg_send_msg "Workflow failure heal replaced ${HEAL_SCOPE_RECOVERY_URL} (${finalize_reason_text}) with ${finalize_url}, but could not finish on the original (comment=${finalize_comment_state}, close=${finalize_close_state}). Close it by hand if it is still open."$'\n'"Run: ${RUN_URL}" "WARNING" >/dev/null 2>&1 || true
	fi
	return 0
}

# --- Duplicate-issue gate (issue-dedup-gate Phase 2, Refs #10644) ------------
#
# Called by _open_issue after the scope guard permits creation and before the
# labels and the create (the guard's rule: nothing below it runs otherwise).
# With either switch off it returns at once: no gate run, no API call, no body
# change. Otherwise it returns 0 to create (possibly with a note appended to
# the body), or posts its comments and exits 0 like the duplicate path above,
# so _open_issue's callers never see a non-create. It never fails the intake:
# a missing gate script, a failed run or unusable output means create.
# §14: the candidate reuses ${ISSUES_FILE} (no new list call); the gate's own
# reads are its Phase 1 budget; comment_existing adds one comments GET and one
# POST on the target; hold adds the queue script's comments GET and one POST
# or PATCH (no queue lookup: the acquire step exports HEAL_INTAKE_QUEUE_ISSUE).
HEAL_DEDUP_GATE_SCRIPT="${ISSUE_DEDUP_GATE_SCRIPT:-scripts/issue_dedup_gate.py}"
HEAL_DEDUP_GATE_QUEUE_SCRIPT="scripts/workflow_failure_heal_queue.sh"
HEAL_DEDUP_GATE_DECISION=""
HEAL_DEDUP_GATE_OUTCOME=""
HEAL_DEDUP_GATE_TARGET_URL=""
HEAL_DEDUP_GATE_NOTE=""
HEAL_DEDUP_GATE_VERDICT=""
HEAL_DEDUP_GATE_CONFIDENCE=""
HEAL_DEDUP_GATE_REASON=""

# Same rule as env_switch in the gate script: unset, empty or "true" (any
# letter case) is on; any other value is off.
_heal_dedup_gate_switch_on()
{
	local switch_value="${1:-}"
	switch_value="${switch_value#"${switch_value%%[![:space:]]*}"}"
	switch_value="${switch_value%"${switch_value##*[![:space:]]}"}"
	[ -z "${switch_value}" ] || [ "${switch_value,,}" = "true" ]
}

_heal_dedup_gate_enabled()
{
	_heal_dedup_gate_switch_on "${ISSUE_DEDUP_GATE_ENABLED:-}" && _heal_dedup_gate_switch_on "${ISSUE_DEDUP_GATE_HEAL_INTAKE_ENABLED:-}"
}

_heal_dedup_gate_log()
{
	log "dedup_gate creator=heal_intake fp=${FP} decision=$1 outcome=$2 target=${HEAL_DEDUP_GATE_TARGET_URL:-none}${3:+ $3}"
}

# The failing SHA the gate compares a fix against, in the repository the issue
# would be filed in: for this repository the `Code ran from` SHA, else the
# coding-workflows ref the failing run used (PROGRESS_SHA), else the report's
# head SHA when the report is from this repository; for a consumer repository
# the report's head SHA when the report is from it. Prints nothing (rc 1)
# without a usable SHA.
_heal_dedup_gate_failing_sha()
{
	local sha_repo="$1" gate_sha=""
	if [ "${sha_repo}" = "${SELF_REPO}" ]; then
		if [ -n "${CODE_REF_LINE:-}" ]; then gate_sha="${CODE_REF_LINE##*@}"; fi
		[[ "${gate_sha}" =~ ^[0-9a-f]{7,40}$ ]] || gate_sha="${PROGRESS_SHA:-}"
		if ! [[ "${gate_sha}" =~ ^[0-9a-f]{7,40}$ ]] && [ "${SOURCE_REPO}" = "${SELF_REPO}" ]; then gate_sha="${HEAD_SHA:-}"; fi
	elif [ "${SOURCE_REPO}" = "${sha_repo}" ]; then
		gate_sha="${HEAD_SHA:-}"
	fi
	[[ "${gate_sha}" =~ ^[0-9a-f]{7,40}$ ]] || return 1
	printf '%s' "${gate_sha}"
}

# _heal_dedup_gate_run_id_matches <repo> <out_file> (#10928)
#   Writes to <out_file> the open issues of <repo>, any label, whose title or
#   body names the failed run id, so the gate sees an issue such as #10910
#   (ai:engine-claude, naming gate run 47966939488) that the heal issue list
#   (ai:workflow-heal only) misses. Run ids searched, at most 2: the reported
#   run (run_refs[0]) and, for a release or promotion workflow_run report of
#   this repository (OUTAGE_RELEASE_RUN), the last (newest) already-fetched
#   linked run whose workflow file is test-and-mark-stable.yml (no extra API call).
#   Entries keep the existing_issues keys plus `source: "run_id_search"`; a
#   hit is kept only when open, not a pull request, naming the id as a whole
#   number in its title or body (`in:title,body` keeps comment-only hits from
#   using the 10 result slots; the filter re-checks it), and not
#   the report's own source issue. At most 10 per run id.
#   API budget (CLAUDE.md §14): one `search/issues` call per run id, per_page=10.
#   Fails open: a failed search adds nothing; the function always writes a JSON
#   array and returns 0. Logs one `dedup_gate_run_id_search outcome=<added|
#   none|failed|skipped> runs=<n> matches=<n>` line.
_heal_dedup_gate_run_id_matches()
{
	local rid_repo="$1" rid_out="$2" rid_reported="" rid_gate="" rid_linked_id="" rid_id="" rid_part="" rid_failed=0 rid_count=0
	local rid_fetched_ids="${RUNTIME_DIR}/linked_runs/fetched_ids.txt"
	local -a rid_ids=() rid_args=()
	printf '[]\n' > "${rid_out}" 2>/dev/null || return 0
	rid_reported="$(jq -r '.run_refs[0].run_id // "" | tostring' "${PAYLOAD_FILE}" 2>/dev/null || echo "")"
	[[ "${rid_reported}" =~ ^[0-9]{1,20}$ ]] && rid_ids+=("${rid_reported}")
	if [ "${SOURCE_KIND:-}" = "workflow_run" ] && [ "${SOURCE_REPO,,}" = "${SELF_REPO,,}" ] && [ "${OUTAGE_RELEASE_RUN:-false}" = "true" ] && [ -s "${rid_fetched_ids}" ]; then
		while IFS= read -r rid_linked_id; do
			[[ "${rid_linked_id}" =~ ^[0-9]{1,20}$ ]] || continue
			if jq -e '(.path // "") | type == "string" and ((sub("@.*$"; "") | split("/") | last) == "test-and-mark-stable.yml")' \
				"${RUNTIME_DIR}/linked_runs/run-${rid_linked_id}.json" >/dev/null 2>&1; then
				# No break: fetched_ids.txt lists the newest mention last
				# (select_linked_runs), so the last match is the newest gate run.
				rid_gate="${rid_linked_id}"
			fi
		done < "${rid_fetched_ids}"
		[ -z "${rid_gate}" ] || [ "${rid_gate}" = "${rid_reported}" ] || rid_ids+=("${rid_gate}")
	fi
	if ! [[ "${rid_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || [ "${#rid_ids[@]}" -eq 0 ]; then
		log "dedup_gate_run_id_search outcome=skipped runs=0 matches=0"
		return 0
	fi
	for rid_id in "${rid_ids[@]}"; do
		rid_part="${rid_out}.run-${rid_id}.json"
		# §14 audit: the two existing reads cannot answer this. The heal issue
		# list (_heal_fetch_issue_list / ISSUES_FILE) holds only ai:workflow-heal
		# issues, and the re-issue lookup (_heal_reissue_lookup) searches a fixed
		# `in:body "Re-issued by the unblock judge from"` query. One call per run
		# id, at most 2 per gate check, 10 results each.
		if ! gh_retry gh api --method GET search/issues -f q="repo:${rid_repo} in:title,body is:issue is:open \"${rid_id}\"" -f per_page=10 \
			--jq '[.items[]? | {number, title, state, state_reason, created_at, closed_at, body: (.body // ""), pull_request: (.pull_request != null)}]' \
			> "${rid_part}" 2>/dev/null || ! jq -e 'type == "array"' "${rid_part}" >/dev/null 2>&1; then
			log "dedup_gate_run_id_search outcome=failed run=${rid_id}"
			rid_failed=$((rid_failed + 1))
			rm -f "${rid_part}"
			continue
		fi
		rid_args+=("${rid_id}" "${rid_part}")
	done
	if [ "${#rid_args[@]}" -gt 0 ]; then
		rid_count="$(python3 -I -B -c '
import json, re, sys
repo, source_repo, source_issue, out_path = sys.argv[1:5]
pairs = sys.argv[5:]
skip = set()
if repo.lower() == source_repo.lower() and re.fullmatch(r"[1-9][0-9]{0,9}", source_issue):
	skip.add(int(source_issue))
keys = ("number", "title", "state", "state_reason", "created_at", "closed_at", "pull_request")
matches, seen = [], set()
for index in range(0, len(pairs) - 1, 2):
	run_id, part_path = pairs[index], pairs[index + 1]
	try:
		with open(part_path, encoding="utf-8") as handle:
			items = json.load(handle)
	except (OSError, ValueError):
		continue
	pattern = re.compile(r"(?<![0-9])" + re.escape(run_id) + r"(?![0-9])")
	kept = 0
	for item in items if isinstance(items, list) else []:
		if kept >= 10:
			break
		if not isinstance(item, dict):
			continue
		number = item.get("number")
		if not isinstance(number, int) or isinstance(number, bool) or number <= 0 or number in seen or number in skip:
			continue
		if item.get("state") != "open" or item.get("pull_request") is not False:
			continue
		title = item.get("title") if isinstance(item.get("title"), str) else ""
		body = item.get("body") if isinstance(item.get("body"), str) else ""
		if not (pattern.search(title) or pattern.search(body)):
			continue
		seen.add(number)
		kept += 1
		entry = {name: item.get(name) for name in keys}
		entry["source"] = "run_id_search"
		matches.append(entry)
with open(out_path, "w", encoding="utf-8") as handle:
	json.dump(matches, handle, ensure_ascii=False)
print(len(matches))
' "${rid_repo}" "${SOURCE_REPO:-}" "${ISSUE_NUMBER:-}" "${rid_out}" "${rid_args[@]}" 2>/dev/null)" || { printf '[]\n' > "${rid_out}"; rid_count=0; rid_failed=$((rid_failed + 1)); log "dedup_gate_run_id_search outcome=failed step=aggregate"; }
	fi
	for rid_id in "${rid_ids[@]}"; do rm -f "${rid_out}.run-${rid_id}.json"; done
	[[ "${rid_count}" =~ ^[0-9]+$ ]] || rid_count=0
	if [ "${rid_count}" -gt 0 ]; then
		log "dedup_gate_run_id_search outcome=added runs=${#rid_ids[@]} matches=${rid_count}"
	elif [ "${rid_failed}" -gt 0 ]; then
		log "dedup_gate_run_id_search outcome=failed runs=${#rid_ids[@]} matches=0"
	else
		log "dedup_gate_run_id_search outcome=none runs=${#rid_ids[@]} matches=0"
	fi
	return 0
}

# Writes the one-candidate input of `issue_dedup_gate.py check`. The heal
# issue list is the one already fetched (ISSUES_FILE), filtered to the target
# repository. The open issues of any label that name the failed run id
# (_heal_dedup_gate_run_id_matches, #10928) go first, then the heal issues
# newest first, without repeats; entries are dropped from the end (oldest heal
# issues first, run-id matches last) until the candidate is at most 30000
# bytes (the gate refuses one over 32768). first_held_at is set only on a
# held-replay of this fingerprint (the env comes from a verified held marker).
_heal_dedup_gate_candidate()
{
	local cand_repo="$1" cand_title="$2" cand_body_file="$3" cand_sha="$4" cand_out="$5" cand_rc=0
	_heal_dedup_gate_run_id_matches "${cand_repo}" "${cand_out}.run_id_matches.json" || true
	python3 -I -B -c '
import json, re, sys
repo, title, body_path, sha, issues_path, summaries_path, out_path, key, held_key, held_at, matches_path = sys.argv[1:12]
with open(body_path, encoding="utf-8", errors="replace") as handle:
	body_bytes = handle.read().encode("utf-8")
body = body_bytes[:12000].decode("utf-8", "ignore")
if len(body_bytes) > 12000:
	print(f"WORKFLOW_HEAL dedup_gate candidate_truncated key={key} bytes={len(body_bytes)} kept=12000", file=sys.stderr)
def load(path):
	try:
		with open(path, encoding="utf-8") as handle:
			return json.load(handle)
	except (OSError, ValueError):
		return []
run_url = ""
summaries = load(summaries_path)
for item in summaries if isinstance(summaries, list) else []:
	url = item.get("url") if isinstance(item, dict) else None
	if isinstance(url, str) and re.match(r"^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/actions/runs/[0-9]+", url):
		run_url = url
		break
issues = load(issues_path)
existing = []
for item in issues if isinstance(issues, list) else []:
	if not isinstance(item, dict) or str(item.get("repository", "")).lower() != repo.lower():
		continue
	existing.append({name: item.get(name) for name in ("number", "title", "state", "state_reason", "created_at", "closed_at", "pull_request")})
loaded_matches = load(matches_path)
matches = [entry for entry in (loaded_matches if isinstance(loaded_matches, list) else [])
	if isinstance(entry, dict) and isinstance(entry.get("number"), int) and not isinstance(entry.get("number"), bool)]
match_numbers = {entry["number"] for entry in matches}
existing = [entry for entry in existing if entry.get("number") not in match_numbers]
existing.sort(key=lambda entry: str(entry.get("created_at") or ""), reverse=True)
candidate = {"key": key, "title": title, "body": body, "repo": repo, "failing_sha": sha, "failing_run_url": run_url, "existing_issues": (matches + existing)[:100]}
if held_key == key and re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z$", held_at):
	candidate["first_held_at"] = held_at
while len(json.dumps(candidate, ensure_ascii=False).encode("utf-8")) > 30000 and candidate["existing_issues"]:
	candidate["existing_issues"].pop()
with open(out_path, "w", encoding="utf-8") as handle:
	json.dump([candidate], handle, ensure_ascii=False)
' "${cand_repo}" "${cand_title}" "${cand_body_file}" "${cand_sha}" "${ISSUES_FILE:-/dev/null}" "${SUMMARIES_FILE:-/dev/null}" "${cand_out}" "${FP}" \
		"${ISSUE_DEDUP_GATE_HELD_KEY:-}" "${ISSUE_DEDUP_GATE_HELD_FIRST_AT:-}" "${cand_out}.run_id_matches.json" 2>"${cand_out}.stderr" || cand_rc=$?
	grep -E '^WORKFLOW_HEAL dedup_gate candidate_truncated ' "${cand_out}.stderr" 2>/dev/null || true
	rm -f "${cand_out}.stderr" "${cand_out}.run_id_matches.json"
	return "${cand_rc}"
}

# Runs the gate and sets HEAL_DEDUP_GATE_*. The output is untrusted: only a
# known decision with a well-formed URL and note is used, anything else is
# `create` with outcome gate_output_invalid. The gate's stdout (its
# `ISSUE_DEDUP_GATE` lines) goes to the job log; its stderr to a private file.
_heal_dedup_gate_check()
{
	local check_repo="$1" check_title="$2" check_body_file="$3" check_sha="$4"
	local gate_dir="${RUNTIME_DIR}/dedup_gate" gate_rc=0 gate_timeout gate_parsed=""
	HEAL_DEDUP_GATE_DECISION="create"
	HEAL_DEDUP_GATE_OUTCOME="gate_output_invalid"
	HEAL_DEDUP_GATE_TARGET_URL=""
	HEAL_DEDUP_GATE_NOTE=""
	HEAL_DEDUP_GATE_VERDICT=""
	HEAL_DEDUP_GATE_CONFIDENCE=""
	HEAL_DEDUP_GATE_REASON=""
	mkdir -p "${gate_dir}" && chmod 700 "${gate_dir}" 2>/dev/null || true
	rm -f "${gate_dir}/decisions.json"
	if ! _heal_dedup_gate_candidate "${check_repo}" "${check_title}" "${check_body_file}" "${check_sha}" "${gate_dir}/candidates.json"; then
		HEAL_DEDUP_GATE_OUTCOME="candidate_failed"
		return 0
	fi
	gate_timeout="$(_positive_or_default "${ISSUE_DEDUP_GATE_TIMEOUT_SECONDS:-}" 600)"
	gate_timeout=$((10#${gate_timeout}))
	[ "${gate_timeout}" -ge 60 ] || gate_timeout=60
	# The intake job timeout holds 12 minutes for the gate (600 s + the outer
	# guard), so a larger value is cut there; a gate cut short means create.
	[ "${gate_timeout}" -le 600 ] || gate_timeout=600
	CLAUDE_ENGINE_SUPPORT_DIR="${CLAUDE_ENGINE_SUPPORT_DIR:-$(pwd -P)}" timeout "$((gate_timeout + 120))" \
		python3 -I -B "${HEAL_DEDUP_GATE_SCRIPT}" check --creator heal_intake --candidates "${gate_dir}/candidates.json" \
		--context-dir "${gate_dir}/context" --out "${gate_dir}/decisions.json" --target-repository "${check_repo}" \
		2>"${gate_dir}/gate_stderr.txt" || gate_rc=$?
	if [ "${gate_rc}" -ne 0 ]; then
		HEAL_DEDUP_GATE_OUTCOME="gate_failed_rc_${gate_rc}"
		return 0
	fi
	gate_parsed="$(python3 -I -B -c '
import json, re, sys
out_path, key = sys.argv[1:3]
try:
	with open(out_path, encoding="utf-8") as handle:
		data = json.load(handle)
except (OSError, ValueError):
	sys.exit(1)
entry = next((item for item in data if isinstance(item, dict) and item.get("key") == key), None) if isinstance(data, list) else None
if entry is None:
	sys.exit(1)
decision, url, note = entry.get("decision"), entry.get("target_url") or "", entry.get("note") or ""
if decision not in ("create", "comment_existing", "skip_pending_deploy", "create_with_previous_fix", "hold", "create_hold_expired"):
	sys.exit(1)
if not isinstance(url, str) or not isinstance(note, str):
	sys.exit(1)
url_re = re.compile(r"^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/(issues/[1-9][0-9]*|pull/[1-9][0-9]*|commit/[0-9a-f]{7,40})$")
note_re = re.compile(r"^- \*\*(Previous fix did not hold|Duplicate gate):\*\* [^\x00-\x1f\x7f<>]{1,300}$")
if (url or decision in ("comment_existing", "skip_pending_deploy", "create_with_previous_fix")) and not url_re.match(url):
	sys.exit(1)
if (note or decision in ("create_with_previous_fix", "create_hold_expired")) and not note_re.match(note):
	sys.exit(1)
def word(value, allowed):
	return value if value in allowed else ""
reason = entry.get("reason") if isinstance(entry.get("reason"), str) else ""
reason = re.sub(r"[\x00-\x1f\x7f<>]", " ", reason)[:400]
print(json.dumps({"decision": decision, "target_url": url, "note": note,
	"verdict": word(entry.get("verdict"), ("new", "duplicate", "already_fixed")),
	"confidence": word(entry.get("confidence"), ("high", "medium", "low")), "reason": reason}))
' "${gate_dir}/decisions.json" "${FP}" 2>/dev/null)" || gate_parsed=""
	if [ -z "${gate_parsed}" ]; then
		return 0
	fi
	HEAL_DEDUP_GATE_DECISION="$(jq -r '.decision' <<< "${gate_parsed}")"
	HEAL_DEDUP_GATE_TARGET_URL="$(jq -r '.target_url' <<< "${gate_parsed}")"
	HEAL_DEDUP_GATE_NOTE="$(jq -r '.note' <<< "${gate_parsed}")"
	HEAL_DEDUP_GATE_VERDICT="$(jq -r '.verdict' <<< "${gate_parsed}")"
	HEAL_DEDUP_GATE_CONFIDENCE="$(jq -r '.confidence' <<< "${gate_parsed}")"
	HEAL_DEDUP_GATE_REASON="$(jq -r '.reason' <<< "${gate_parsed}")"
	HEAL_DEDUP_GATE_OUTCOME="ok"
}

# One occurrence comment on the gate's target: the unchanged compose-occurrence
# text, a gate line, and the occurrence marker (the format of occurrence_marker()
# in scripts/issue_dedup_gate.py) as the last line. A comment of this key and
# run already on the target means nothing is posted. Sets
# HEAL_DEDUP_GATE_OCCURRENCE_STATE (posted | already_posted | failed).
# Issue #11705: when the target is an inconclusive heal issue
# (HEAL_REPEAT_ALERT_ELIGIBLE, from _heal_repeat_alert_prepare), the same
# comments read tells whether a pipeline-account comment already records the
# repeat alert; HEAL_DEDUP_GATE_REPEAT_ALERT_PRIOR is `true` / `false`, or
# `unknown` when the read or the account login failed (the alert then fails
# open). Unless already recorded, the marker line goes right before the
# occurrence marker. The login is the cached _heal_occurrence_login (at most one
# GET /user per run, only on this path).
HEAL_DEDUP_GATE_OCCURRENCE_STATE=""
HEAL_DEDUP_GATE_REPEAT_ALERT_PRIOR="unknown"
_heal_dedup_gate_occurrence()
{
	local occ_repo="$1" occ_number="$2" occ_marker="" occ_dedupe="checked" occ_read_ok="false" occ_recorded=""
	local occ_file="${RUNTIME_DIR}/dedup_gate/occurrence.md" occ_comments="${RUNTIME_DIR}/dedup_gate/target_comments.ndjson"
	HEAL_DEDUP_GATE_OCCURRENCE_STATE="failed"
	HEAL_DEDUP_GATE_REPEAT_ALERT_PRIOR="unknown"
	if [[ "${GITHUB_RUN_ID:-}" =~ ^[0-9]{1,20}$ ]]; then
		occ_marker="<!-- issue-dedup-gate:occurrence:v1 creator=heal_intake key=${FP} run=${GITHUB_RUN_ID} -->"
	fi
	if [ -n "${occ_marker}" ]; then
		if gh_retry gh api --method GET --paginate "repos/${occ_repo}/issues/${occ_number}/comments" -F per_page=100 --jq '.[] | {id, author: (.user.login // ""), body}' > "${occ_comments}" 2>/dev/null; then
			occ_read_ok="true"
			if grep -qF -- "${occ_marker}" "${occ_comments}"; then
				HEAL_DEDUP_GATE_OCCURRENCE_STATE="already_posted"
				log "dedup_gate_occurrence outcome=already_posted target=${occ_repo}#${occ_number} fp=${FP}"
				return 0
			fi
		else
			# A duplicate comment is harmless; a lost report is not.
			occ_dedupe="unavailable"
		fi
	fi
	if [ "${HEAL_REPEAT_ALERT_ELIGIBLE}" = "true" ] && [ "${occ_read_ok}" = "true" ]; then
		# GitHub API audit (#11705): the comments come from the read above (now
		# with the author). The trusted login has no source on this path when
		# PROVENANCE_LOGIN, PHASE_COMMENT_AUTHOR and HEAL_TRUSTED_AUTHOR are all
		# empty, so _heal_occurrence_login may make its cached GET /user (at most
		# one per run, only for an eligible target). Without it the marker could
		# never be trusted and every repeat would page.
		_heal_occurrence_login
		if [ -n "${HEAL_OCCURRENCE_LOGIN}" ] && jq -s '.' "${occ_comments}" > "${occ_comments}.json" 2>/dev/null; then
			occ_recorded="$(python3 "${HEAL_PY}" repeat-alert-check --comments-json "${occ_comments}.json" --trusted-login "${HEAL_OCCURRENCE_LOGIN}" 2>/dev/null \
				| jq -r '.recorded | tostring' 2>/dev/null || true)"
			case "${occ_recorded}" in
				true) HEAL_DEDUP_GATE_REPEAT_ALERT_PRIOR="true" ;;
				false) HEAL_DEDUP_GATE_REPEAT_ALERT_PRIOR="false" ;;
			esac
		fi
	fi
	if ! python3 "${HEAL_PY}" compose-occurrence --payload-json "$(_compose_payload_file)" --intake-run-url "${RUN_URL}" > "${occ_file}" 2>/dev/null; then
		: > "${occ_file}"
	fi
	{
		echo
		echo "- **Duplicate gate:** ${HEAL_DEDUP_GATE_VERDICT:-duplicate} (${HEAL_DEDUP_GATE_CONFIDENCE:-unknown}): ${HEAL_DEDUP_GATE_REASON:-no reason given}"
		if [ -n "${occ_marker}" ]; then
			echo
			if [ "${HEAL_REPEAT_ALERT_ELIGIBLE}" = "true" ] && [ "${HEAL_DEDUP_GATE_REPEAT_ALERT_PRIOR}" != "true" ]; then
				echo "<!-- workflow-failure-heal:repeat-alert:v1 -->"
			fi
			echo "${occ_marker}"
		fi
	} >> "${occ_file}"
	if gh_retry gh api "repos/${occ_repo}/issues/${occ_number}/comments" -F body=@"${occ_file}" >/dev/null 2>&1; then
		HEAL_DEDUP_GATE_OCCURRENCE_STATE="posted"
	fi
	log "dedup_gate_occurrence outcome=${HEAL_DEDUP_GATE_OCCURRENCE_STATE} occurrence_dedupe=${occ_dedupe} target=${occ_repo}#${occ_number} fp=${FP}"
}

# The decision handling; see the block comment above HEAL_DEDUP_GATE_SCRIPT.
_heal_dedup_gate_apply()
{
	local gate_repo="$1" gate_title="$2" gate_body_file="$3" gate_sha="" gate_number="" gate_target_repo=""
	local gate_comment="${RUNTIME_DIR}/dedup_gate_source_comment.md"
	_heal_dedup_gate_enabled || return 0
	HEAL_DEDUP_GATE_TARGET_URL=""
	if [ "${HEAL_SCOPE_RECOVERY_ACTIVE}" = "true" ]; then
		# A heal-scope recovery replacement is deliberate; the gate would point
		# it at the issue it replaces.
		_heal_dedup_gate_log create skipped "reason=heal_scope_recovery"
		return 0
	fi
	if ! gate_sha="$(_heal_dedup_gate_failing_sha "${gate_repo}")"; then
		_heal_dedup_gate_log create skipped "reason=no_failing_sha"
		return 0
	fi
	if [ ! -f "${HEAL_DEDUP_GATE_SCRIPT}" ]; then
		_heal_dedup_gate_log create gate_absent
		return 0
	fi
	_heal_dedup_gate_check "${gate_repo}" "${gate_title}" "${gate_body_file}" "${gate_sha}"
	case "${HEAL_DEDUP_GATE_DECISION}" in
		create_with_previous_fix|create_hold_expired)
			printf '\n%s\n' "${HEAL_DEDUP_GATE_NOTE}" >> "${gate_body_file}"
			_heal_dedup_gate_log "${HEAL_DEDUP_GATE_DECISION}" "${HEAL_DEDUP_GATE_OUTCOME}"
			return 0
			;;
		comment_existing)
			if [[ "${HEAL_DEDUP_GATE_TARGET_URL}" =~ ^https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/(issues|pull)/([1-9][0-9]*)$ ]]; then
				gate_target_repo="${BASH_REMATCH[1]}"
				gate_number="${BASH_REMATCH[3]}"
			fi
			if [ -z "${gate_number}" ] || [ "${gate_target_repo,,}" != "${gate_repo,,}" ]; then
				# GH_PAT never writes to a repository other than the one the
				# issue would have been filed in.
				_heal_dedup_gate_log create target_repo_mismatch
				return 0
			fi
			# Issue #11705: a gate match on an inconclusive heal issue alerts once at
			# ERROR (release_blocker keeps its own alerts).
			HEAL_REPEAT_ALERT_ELIGIBLE="false"
			[ "${SOURCE_KIND}" = "release_blocker" ] || _heal_repeat_alert_prepare "${gate_repo}" "${gate_number}"
			_heal_dedup_gate_occurrence "${gate_repo}" "${gate_number}"
			if [ "${HEAL_DEDUP_GATE_OCCURRENCE_STATE}" = "failed" ]; then
				# Keep the failure on record rather than losing it (a report with
				# no source issue would leave no trace, and a held-report replay
				# would delete its held comment), as check-failure triage does.
				_heal_dedup_gate_log create occurrence_failed
				return 0
			fi
			# Issue #11428: the occurrence is on record, so a red default-branch
			# CI report gives the target ai:priority too, but only when the
			# target is a listed heal issue (never a pull request).
			_heal_priority_label_existing "${gate_repo}" "${gate_number}" dedup_gate
			if [ "${SOURCE_KIND}" = "validation_failure" ]; then
				VALIDATION_ROUTE_OUTCOME="duplicate"
				VALIDATION_ROUTE_ISSUE="${gate_number}"
			fi
			{
				echo "<!-- workflow-failure-heal:outcome -->"
				echo "Workflow failure heal: the duplicate-issue gate matched this failure to ${HEAL_DEDUP_GATE_TARGET_URL}; it was recorded there as another occurrence. No new issue was opened."
				echo
				echo "Heal intake run: ${RUN_URL}"
			} > "${gate_comment}"
			_comment_on_source "${gate_comment}"
			_heal_dedup_gate_log comment_existing "${HEAL_DEDUP_GATE_OUTCOME}" "occurrence=${HEAL_DEDUP_GATE_OCCURRENCE_STATE}"
			# A re-run of the same run (already_posted) is no new repeat: DEBUG only.
			if [ "${HEAL_DEDUP_GATE_OCCURRENCE_STATE}" = "already_posted" ] && [ "${HEAL_REPEAT_ALERT_ELIGIBLE}" = "true" ]; then
				HEAL_REPEAT_ALERT_ELIGIBLE="false"
				HEAL_REPEAT_ALERT_SKIP_REASON="same_run"
			fi
			_heal_repeat_alert_send "${gate_repo}" "${gate_number}" "${HEAL_DEDUP_GATE_TARGET_URL}" "${HEAL_DEDUP_GATE_REPEAT_ALERT_PRIOR}" \
				"Workflow failure heal: ${SOURCE_LABEL} matches ${HEAL_DEDUP_GATE_TARGET_URL} (duplicate-issue gate; recorded as another occurrence)."
			exit 0
			;;
		skip_pending_deploy)
			if [ "${SOURCE_KIND}" = "validation_failure" ]; then
				VALIDATION_ROUTE_OUTCOME="already-fixed"
			fi
			{
				echo "<!-- workflow-failure-heal:outcome -->"
				echo "Workflow failure heal: the duplicate-issue gate found this failure already fixed by ${HEAL_DEDUP_GATE_TARGET_URL}, which is not yet in the failing SHA \`${gate_sha}\`; the next deploy picks the fix up. No fix issue was opened."
				echo
				echo "Heal intake run: ${RUN_URL}"
			} > "${gate_comment}"
			_comment_on_source "${gate_comment}"
			_heal_dedup_gate_log skip_pending_deploy "${HEAL_DEDUP_GATE_OUTCOME}"
			if [ "${SOURCE_KIND}" = "release_blocker" ]; then
				tg_send_msg "Release blocker ${BLOCKER_REASON:-unknown} on ${HEAD_BRANCH:-unknown} is already fixed by ${HEAL_DEDUP_GATE_TARGET_URL} (not yet in ${gate_sha}); no issue opened."$'\n'"Run: ${RUN_URL}" "WARNING" >/dev/null 2>&1 || true
			else
				tg_send_msg "Workflow failure heal: ${SOURCE_LABEL} (workflow '${FIRST_WORKFLOW_NAME}') is already fixed by ${HEAL_DEDUP_GATE_TARGET_URL} (not yet in ${gate_sha}); no issue opened."$'\n'"Source: ${ISSUE_URL:-${SOURCE_REPO}}"$'\n'"Run: ${RUN_URL}" "DEBUG" >/dev/null 2>&1 || true
			fi
			exit 0
			;;
		hold)
			case "${SOURCE_KIND}" in
				validation_failure|alert_triage|synced_security_finding|synced_check_failure)
					# Never held: the validation-route marker has no `held`
					# outcome, and these other kinds need a verified identity a
					# held-replay (manual origin) cannot give, so they are
					# opened unchecked instead of being lost.
					HEAL_DEDUP_GATE_NOTE="- **Duplicate gate:** unavailable for 0h; opened unchecked."
					printf '\n%s\n' "${HEAL_DEDUP_GATE_NOTE}" >> "${gate_body_file}"
					_heal_dedup_gate_log create hold_not_replayable
					return 0
					;;
			esac
			if [ "${gate_repo,,}" != "${SELF_REPO,,}" ]; then
				# Never held either: the held comment carries the raw report and
				# lives on this repository's queue issue, so a consumer
				# repository's report would be published here. Opened unchecked.
				HEAL_DEDUP_GATE_NOTE="- **Duplicate gate:** unavailable for 0h; opened unchecked."
				printf '\n%s\n' "${HEAL_DEDUP_GATE_NOTE}" >> "${gate_body_file}"
				_heal_dedup_gate_log create hold_not_replayable "reason=consumer_repository"
				return 0
			fi
			local gate_queue_switch="${HEAL_INTAKE_QUEUE_ENABLED:-true}"
			if [ "${gate_queue_switch,,}" = "false" ]; then
				# Never held with the report queue off: held-replay runs only
				# inside a queue ticket, so nothing would replay or expire the
				# hold. Opened unchecked instead of being parked indefinitely.
				HEAL_DEDUP_GATE_NOTE="- **Duplicate gate:** unavailable for 0h; opened unchecked."
				printf '\n%s\n' "${HEAL_DEDUP_GATE_NOTE}" >> "${gate_body_file}"
				_heal_dedup_gate_log create hold_not_replayable "reason=queue_disabled"
				return 0
			fi
			if [ -f "${HEAL_DEDUP_GATE_QUEUE_SCRIPT}" ] \
				&& bash "${HEAL_DEDUP_GATE_QUEUE_SCRIPT}" held-upsert --key "${FP}" --payload-file "${PAYLOAD_RAW_FILE}"; then
				if [ "${ISSUE_DEDUP_GATE_HELD_KEY:-}" != "${FP}" ]; then
					{
						echo "<!-- workflow-failure-heal:outcome -->"
						echo "Workflow failure heal: the duplicate-issue gate is unavailable, so this report is held and replayed hourly for up to $(printf '%s' "${ISSUE_DEDUP_GATE_MAX_HOLD_HOURS:-6}" | tr -cd '0-9.' | head -c 6)h, then opened unchecked. No issue was opened yet."
						echo
						echo "Heal intake run: ${RUN_URL}"
					} > "${gate_comment}"
					_comment_on_source "${gate_comment}"
				fi
				_heal_dedup_gate_log hold held
				exit 0
			fi
			HEAL_DEDUP_GATE_NOTE="- **Duplicate gate:** unavailable for 0h; opened unchecked."
			printf '\n%s\n' "${HEAL_DEDUP_GATE_NOTE}" >> "${gate_body_file}"
			_heal_dedup_gate_log create hold_write_failed
			return 0
			;;
	esac
	_heal_dedup_gate_log create "${HEAL_DEDUP_GATE_OUTCOME}"
	return 0
}

# Heal plan-hold rescope (P3, Refs #12667): called by _open_issue after the
# scope render and the marker guard. Returns 0 when every held path is in the
# rendered marker (exact membership; a glob or directory is always outside).
# Otherwise a person decides: one needs_human comment (the outside paths, the
# ai:heal-rescope:v1 marker last) on the held issue, one WARNING, exit 0 with
# nothing filed. An unusable marker or helper result skips (exit 0); the scan
# records that attempt.
_heal_rescope_apply_coverage()
{
	local rescope_marker_file="$1" rescope_covers="${RUNTIME_DIR}/heal_rescope_covers.json"
	local rescope_comment="${RUNTIME_DIR}/heal_rescope_needs_human.md" rescope_marker="" rescope_outside_count=0
	local rescope_original="${RUNTIME_DIR}/heal_rescope_original_marker.txt" rescope_lost_count=0 rescope_reason_token="outside_scope"
	local rescope_run_id="${GITHUB_RUN_ID:-0}"
	[[ "${rescope_run_id}" =~ ^[0-9]{1,20}$ ]] || rescope_run_id=0
	# The held issue's verified marker (heal-scope-rescope check): every explicit
	# path it lists must stay, so promoting the held paths never drops one.
	jq -r '.marker // ""' "${RUNTIME_DIR}/heal_rescope_check.json" > "${rescope_original}" 2>/dev/null || : > "${rescope_original}"
	# A markerless extraction (jq -r prints a bare newline) is emptied so the -s check skips.
	grep -q 'ai:workflow-heal-scope:v1' "${rescope_original}" 2>/dev/null || : > "${rescope_original}"
	if [ ! -s "${rescope_marker_file}" ] || [ ! -s "${rescope_original}" ] || ! python3 "${HEAL_PY}" heal-scope-rescope covers --marker-file "${rescope_marker_file}" \
		--paths-file "${HEAL_RESCOPE_PRIORITY_COPY}" --original-marker-file "${rescope_original}" > "${rescope_covers}" 2>/dev/null \
		|| ! jq -e '(.covered | type == "boolean") and (.outside | type == "array") and (.lost | type == "array")' "${rescope_covers}" >/dev/null 2>&1; then
		_heal_rescope_skip "scope_unresolved"
	fi
	if [ "$(jq -r '.covered' "${rescope_covers}")" = "true" ]; then
		log "heal_rescope issue=${HEAL_SCOPE_RECOVERY_ISSUE} outcome=covered reason=denied_covered fp=${FP}"
		return 0
	fi
	rescope_outside_count="$(jq -r '.outside | length' "${rescope_covers}")"
	rescope_lost_count="$(jq -r '.lost | length' "${rescope_covers}")"
	[ "${rescope_outside_count}" != "0" ] || rescope_reason_token="scope_lost"
	rescope_marker="$(python3 "${HEAL_PY}" heal-scope-rescope marker --outcome needs_human --reason "${rescope_reason_token}" \
		--paths-file "${HEAL_RESCOPE_PRIORITY_COPY}" --run-id "${rescope_run_id}" 2>/dev/null || true)"
	if [ -z "${rescope_marker}" ]; then
		_heal_rescope_skip "marker_unavailable"
	fi
	{
		echo "Workflow failure heal could not re-issue this held heal issue with a wider scope: the scope rendered again from the verified run does not include every path the held plan changes, or no longer lists every path of this issue's scope. A maintainer decides whether those paths belong to this fix."
		echo
		if [ "${rescope_outside_count}" != "0" ]; then
			echo "Paths outside the re-rendered scope:"
			echo
			# Only path-shaped strings are quoted; anything else is counted, not shown.
			jq -r '.outside[] | if test("^[A-Za-z0-9._/*?\\[\\]-]{1,400}$") then "- `" + . + "`" else "- (a path with unsupported characters)" end' "${rescope_covers}"
		fi
		if [ "${rescope_lost_count}" != "0" ]; then
			[ "${rescope_outside_count}" = "0" ] || echo
			echo "Paths of this issue's scope that the re-rendered scope no longer lists:"
			echo
			jq -r '.lost[] | if test("^[A-Za-z0-9._/*?\\[\\]-]{1,400}$") then "- `" + . + "`" else "- (a path with unsupported characters)" end' "${rescope_covers}"
		fi
		echo
		echo "Heal intake run: ${RUN_URL}"
		echo
		echo "${rescope_marker}"
	} > "${rescope_comment}"
	if ! gh_retry gh api "repos/${HEAL_SCOPE_RECOVERY_REPO}/issues/${HEAL_SCOPE_RECOVERY_ISSUE}/comments" -F body=@"${rescope_comment}" >/dev/null 2>&1; then
		_heal_rescope_skip "needs_human_comment_failed"
	fi
	local rescope_tg_cause="changes ${rescope_outside_count} path(s) outside its re-rendered scope (${rescope_lost_count} scope path(s) dropped)"
	[ "${rescope_reason_token}" != "scope_lost" ] || rescope_tg_cause="would lose ${rescope_lost_count} path(s) of its scope in the re-rendered scope"
	tg_send_msg "Workflow failure heal: held heal issue ${HEAL_SCOPE_RECOVERY_URL} ${rescope_tg_cause}, so it was not re-issued; a maintainer decides."$'\n'"Run: ${RUN_URL}" "WARNING" >/dev/null 2>&1 || true
	log "heal_rescope issue=${HEAL_SCOPE_RECOVERY_ISSUE} outcome=needs_human reason=${rescope_reason_token} outside=${rescope_outside_count} lost=${rescope_lost_count} fp=${FP}"
	exit 0
}

_open_issue()
{
	local repo="$1" target_branch="$2" integration_branch="${3:-}"
	local title_file="${RUNTIME_DIR}/issue_title.txt" body_file="${RUNTIME_DIR}/issue_body.md"
	local label_args=(--label "${HEAL_LABEL}")
	local scope_marker_file="${RUNTIME_DIR}/scope_marker.txt"
	: > "${scope_marker_file}"
	# Scope is derived only from validated report fields and authenticated run
	# metadata. The diagnosis and its files_touched prose are never inputs.
	# This selection is fixed by the validated report, not the diagnosis's
	# classification or target branch: a model verdict cannot expand scope.
	local checkout_ref="${WRAPPER_SHA:-${TARGET_BRANCH_DEFAULT}}"
	if [ "${SOURCE_KIND}" = workflow_run ]; then checkout_ref="${HEAD_SHA:-${TARGET_BRANCH_DEFAULT}}"; fi
	if [ "${SOURCE_KIND}" = autofix_failure ] && [ -n "${PAYLOAD_SCRIPT_REF}" ]; then checkout_ref="${PAYLOAD_SCRIPT_REF}"; fi
	local scope_ref=""
	if [[ "${checkout_ref}" =~ ^[0-9a-f]{40}$ ]]; then
		_git_fetch_ownership_refs "${checkout_ref}" || true
		scope_ref="${checkout_ref}"
	elif [[ "${checkout_ref}" =~ ^[A-Za-z0-9._/-]+$ ]] && git check-ref-format --branch "${checkout_ref}" >/dev/null 2>&1; then
		_git_fetch_ownership_refs "+refs/heads/${checkout_ref}:refs/remotes/origin/${checkout_ref}" || true
		scope_ref="refs/remotes/origin/${checkout_ref}"
	fi
	local scope_checkout="." scope_workflows_key=self_workflows
	if [ "${repo}" != "${SELF_REPO}" ]; then
		# The issue is implemented in the consumer checkout, so its scope must be
		# checked against the consumer's own tree, never coding-workflows'. Only
		# the run's own workflow path applies there (referenced_paths name
		# coding-workflows files). An unreadable consumer tree leaves the scope
		# unresolved, which implement refuses at ai:needs-human (fail closed).
		scope_checkout="${RUNTIME_DIR}/consumer-scope.git"
		scope_workflows_key=consumer_workflows
		scope_ref=""
		if _git_fetch_consumer_scope_ref "${repo}" "${scope_checkout}"; then
			scope_ref="$(git --git-dir "${scope_checkout}" rev-parse --verify 'FETCH_HEAD^{commit}' 2>/dev/null || true)"
		fi
	fi
	# A missing pre-diagnosis snapshot leaves the scope unresolved (fail closed).
	if [ -n "${scope_ref}" ] && [ -s "${SCOPE_INPUTS_FROZEN:-}" ] && git -C "${scope_checkout}" rev-parse --verify "${scope_ref}^{commit}" >/dev/null 2>&1; then
		# suspect_files (P4), step_scripts (AUD-003) and closure_paths (#12242) feed a self-repo scope only; a consumer scope never gets them.
		# harness_family (#12802) also feeds a self-repo scope only; the renderer adds that family's template paths.
		# linked_workflows / linked_runs (Refs #12667) join a self-repo scope only.
		jq --arg key "${scope_workflows_key}" '{crash_file: .crash_file, runs: .runs, workflow_paths: .[$key], changed_files: .changed_files, failing_tests: (.failing_tests // {names: [], files: []})}
			+ (if $key == "self_workflows" and (((.linked_workflows // []) | length) > 0 or ((.linked_runs // []) | length) > 0)
				then {workflow_paths: (.self_workflows + (((.linked_workflows // []) - .self_workflows) | reduce .[] as $p ([]; if index([$p]) then . else . + [$p] end))),
					runs: (.runs + ((.linked_runs // []) - .runs))} else {} end)
			+ (if $key == "self_workflows" and ((.suspect_files // []) | length) > 0 then {suspect_files: .suspect_files} else {} end)
			+ (if $key == "self_workflows" and ((.step_scripts // []) | length) > 0 then {step_scripts: .step_scripts} else {} end)
			+ (if $key == "self_workflows" and ((.closure_paths // []) | length) > 0 then {closure_paths: .closure_paths, closure_reserve: (.closure_reserve // 0)} else {} end)
			+ (if $key == "self_workflows" and ((.harness_family // "") != "") then {harness_family: .harness_family} else {} end)' \
			"${SCOPE_INPUTS_FROZEN}" > "${RUNTIME_DIR}/scope_inputs.json"
		# Heal plan-hold rescope (P3): the held paths go first; render keeps only
		# paths the derivation above produced, so they never widen the scope.
		if [ "${HEAL_RESCOPE_ACTIVE:-false}" = "true" ] && [ "${scope_workflows_key}" = self_workflows ]; then
			jq --slurpfile rescope_priority "${HEAL_RESCOPE_PRIORITY_COPY}" '. + {priority_paths: $rescope_priority[0]}' \
				"${RUNTIME_DIR}/scope_inputs.json" > "${RUNTIME_DIR}/scope_inputs.json.rescope" \
				&& mv "${RUNTIME_DIR}/scope_inputs.json.rescope" "${RUNTIME_DIR}/scope_inputs.json"
		fi
		python3 "${HEAL_PY}" heal-scope render --input-json "${RUNTIME_DIR}/scope_inputs.json" --checkout "${scope_checkout}" --ref "${scope_ref}" > "${scope_marker_file}" || : > "${scope_marker_file}"
	fi
	log "scope paths=$(grep -o 'paths=[^ ]*' "${scope_marker_file}" | tr ',' '\n' | wc -l | tr -d ' ') runs=${SUMMARY_COUNT} outcome=$([ -s "${scope_marker_file}" ] && grep -q '<!--' "${scope_marker_file}" && echo written || echo unresolved)"
	# Fail closed on an unresolved scope (#7059): an issue the heal implementer
	# must fix is refused by implement preflight without a valid intake-authored
	# marker (#6866 was filed with an empty one). consumer-app-defect issues carry
	# the same heal label and preflight, so they are checked too. Check it with the same parser
	# implement uses before filing; nothing is persisted before this point, so
	# the next report of this fingerprint retries.
	if [ "${SCOPE_MARKER_GUARD_ENABLED}" != "false" ]; then
		case "${CLASSIFICATION}" in
			workflow-defect|inconclusive|base-self-inflicted|consumer-app-defect)
				local scope_check_json="" scope_check_status="unknown" scope_check_rc=0
				scope_check_json="$(python3 "${HEAL_PY}" heal-scope check-marker --marker-file "${scope_marker_file}" 2>/dev/null)" || scope_check_rc=$?
				scope_check_status="$(jq -r '.status // "unknown"' <<< "${scope_check_json}" 2>/dev/null || echo unknown)"
				[[ "${scope_check_status}" =~ ^[a-z_]{1,20}$ ]] || scope_check_status="unknown"
				if [ "${scope_check_rc}" -ne 0 ] || [ "${scope_check_status}" != "valid" ]; then
					[ "${scope_check_status}" != "valid" ] || scope_check_status="unknown"
					if _heal_report_claimed_no_runs; then
						_heal_skip_scope_unavailable marker_guard
					fi
					VALIDATION_ROUTE_SKIP_REASON="scope_marker_unresolved"
					log "skip reason=scope_marker_unresolved fp=${FP} classification=${CLASSIFICATION} status=${scope_check_status} source=${SOURCE_LABEL}"
					tg_send_msg "Workflow failure heal refused to file an issue without a valid intake-authored scope marker (intake defect, status ${scope_check_status}) for ${SOURCE_LABEL} (classification ${CLASSIFICATION}, fingerprint ${FP})."$'\n'"Run: ${RUN_URL}" "CRITICAL" >/dev/null 2>&1 || true
					return 1
				fi
				;;
		esac
	fi
	if [ "${HEAL_RESCOPE_ACTIVE:-false}" = "true" ]; then
		_heal_rescope_apply_coverage "${scope_marker_file}"
	fi
	rm -f "${title_file}" "${body_file}"
	local compose_payload_file
	compose_payload_file="$(_compose_payload_file)" || compose_payload_file="${PAYLOAD_FILE}"
	# Issue #8808: a run-sourced issue names its failing workflow file (the
	# verified run's `.path`, no API call) for the poller's stale auto-close.
	# compose-issue drops an invalid path; any error composes as before.
	local heal_workflow_path=""
	if [ "${SOURCE_KIND}" = "workflow_run" ]; then
		heal_workflow_path="$(_heal_slurp_verified_runs '[.[] | .path | strings | select(. != "")] | first // ""' | jq -r '. // ""' 2>/dev/null)" || heal_workflow_path=""
	fi
	# Evidence pack (P1): passed only when it is on and has text, so a
	# switch-off body is byte-identical. compose-issue validates it with the body.
	local -a evidence_pack_args=()
	if [ "${EVIDENCE_PACK_ENABLED}" = true ] && [ -s "${EVIDENCE_PACK_FILE:-}" ]; then
		evidence_pack_args=(--evidence-pack-file "${EVIDENCE_PACK_FILE}")
	fi
	# Reproduction (P2 step 4): same rule, so a switch-off body is byte-identical.
	local -a reproduction_args=()
	if [ "${REPRODUCE_ENABLED}" = true ] && [ -s "${REPRODUCTION_FILE:-}" ]; then
		reproduction_args=(--reproduction-file "${REPRODUCTION_FILE}" --reproduction-tests-file "${RUNTIME_DIR}/reproduction/tests.txt")
	fi
	# Run-time trend (P3): same rule, so a switch-off body is byte-identical.
	local -a trend_args=()
	if [ "${TREND_ENABLED}" = true ] && [ -s "${TREND_FILE:-}" ]; then
		trend_args=(--trend-file "${TREND_FILE}")
	fi
	# Suspect commits (P3 steps 4 and 5): same rule, so a switch-off body is byte-identical.
	local -a suspect_commits_args=()
	if [ "${TREND_ENABLED}" = true ] && [ -s "${SUSPECT_COMMITS_FILE:-}" ]; then
		suspect_commits_args=(--suspect-commits-file "${SUSPECT_COMMITS_FILE}")
	fi
	# Gate-run evidence (#10992): only when the intake wrote a block, so every
	# other kind's body is byte-identical.
	local -a gate_run_args=()
	if [ "${SOURCE_KIND}" = "release_blocker" ] && [ -s "${RELEASE_BLOCKER_GATE_RUN_FILE:-}" ]; then
		gate_run_args=(--gate-run-evidence-file "${RELEASE_BLOCKER_GATE_RUN_FILE}")
	fi
	# Cause grouping (P5 / D3): the sixth header line, only with the switch on
	# and a computed key, so a switch-off body is byte-identical.
	local -a cause_args=()
	if [ "${CAUSE_GROUPING_ENABLED}" = true ] && [ -n "${CAUSE_KEY}" ]; then
		cause_args=(--cause "${CAUSE_KEY}")
	fi
	# Red-main grouping (#9823): the red-main-group header line, only with the
	# switch on and a computed key, so a switch-off body is byte-identical.
	if [ "${RED_MAIN_GROUPING_ENABLED}" = true ] && [ -n "${RED_MAIN_GROUP_KEY}" ]; then
		cause_args+=(--red-main-group "${RED_MAIN_GROUP_KEY}")
	fi
	# Red-main test grouping (#11925): the red-main-test-group header line, only
	# with both switches on and a computed key.
	if [ "${RED_MAIN_GROUPING_ENABLED}" = true ] && [ "${RED_MAIN_TEST_GROUPING_ENABLED}" = true ] && [ -n "${RED_MAIN_TEST_GROUP_KEY}" ]; then
		cause_args+=(--red-main-test-group "${RED_MAIN_TEST_GROUP_KEY}")
	fi
	# Code-ref routing (P6 step 1): the `Code ran from` line, only with the
	# switch on and a line, so a switch-off body is byte-identical.
	local -a code_ref_args=()
	if [ "${CODE_REF_ROUTING_ENABLED}" = true ] && [ -n "${CODE_REF_LINE}" ]; then
		code_ref_args=(--code-ran-from "${CODE_REF_LINE}")
	fi
	if ! python3 "${HEAL_PY}" compose-issue \
		--payload-json "${compose_payload_file}" \
		--diagnosis-file "${DIAG_FILE}" \
		--run-summaries-json "${SUMMARIES_FILE}" \
		--fingerprint "${FP}" \
		--gen "${GEN}" \
		--root "${ROOT}" \
		--classification "${CLASSIFICATION}" \
		--target-branch "${target_branch}" \
		--integration-branch "${integration_branch}" \
		--scope-marker-file "${scope_marker_file}" \
		--workflow-path "${heal_workflow_path}" \
		--max-depth "${MAX_DEPTH}" \
		--intake-run-url "${RUN_URL}" \
		--title-out "${title_file}" \
		--body-out "${body_file}" "${gate_run_args[@]}" "${cause_args[@]}" "${code_ref_args[@]}" "${evidence_pack_args[@]}" "${reproduction_args[@]}" "${trend_args[@]}" "${suspect_commits_args[@]}"; then
		log "error issue_compose_failed repo=${repo} fp=${FP} source=${SOURCE_LABEL}"
		tg_send_msg "Workflow failure heal FAILED to compose a safe issue in ${repo} for ${SOURCE_LABEL} (workflow '${FIRST_WORKFLOW_NAME}')."$'\n'"Run: ${RUN_URL}" "CRITICAL" >/dev/null 2>&1 || true
		return 1
	fi
	if [ "${HEAL_RESCOPE_ACTIVE:-false}" = "true" ]; then
		# Appended after compose-issue validated the body: its routing guards
		# refuse any `Re-issued from #` in composed text. No closing keyword.
		printf '\nRe-issued from #%s (heal rescope)\n' "${HEAL_SCOPE_RECOVERY_ISSUE}" >> "${body_file}"
	fi
	local title
	title="$(head -1 "${title_file}")"
	local issue_label_names="${HEAL_LABEL}"
	if [[ "${integration_branch}" =~ ^orchestrator/project-[0-9]+$ ]]; then
		# Same lineage convention as the review-blocked judge's
		# merge_with_followup issues: the orchestrator treats it as a child.
		label_args+=(--label "ai:orchestrator-managed")
		issue_label_names="${issue_label_names},ai:orchestrator-managed"
	fi
	if [ "${SOURCE_KIND}" = "alert_triage" ]; then
		# Hourly alert triage (#9394 phase 2) finds its issues by this label.
		label_args+=(--label "ai:alert-triage")
		issue_label_names="${issue_label_names},ai:alert-triage"
	fi
	if [ "${HEAL_PRIORITY}" = "default_branch_ci" ]; then
		# Issue #11428: red default-branch CI; ai:priority exempts the heal
		# issue from the pipeline WIP cap. issue_label_names is only logged by
		# the scope guard, which still checks the body against [HEAL_LABEL].
		label_args+=(--label "${HEAL_PRIORITY_LABEL}")
		issue_label_names="${issue_label_names},${HEAL_PRIORITY_LABEL}"
	fi
	# Nothing below this gate may run unless it permits creation (#6871).
	_heal_intake_scope_guard_permits_create "${repo}" "${body_file}" "${issue_label_names}" "${target_branch}" || return 1
	# Duplicate-issue gate (issue-dedup-gate Phase 2): returns to create
	# (maybe with a note on the body) or exits 0 after its comments.
	_heal_dedup_gate_apply "${repo}" "${title}" "${body_file}"
	if [ "${repo}" != "${SELF_REPO}" ]; then
		ensure_label_exists "${HEAL_LABEL}" "${repo}" || true
	fi
	if [[ "${integration_branch}" =~ ^orchestrator/project-[0-9]+$ ]]; then
		ensure_label_exists "ai:orchestrator-managed" "${repo}" || true
	fi
	if [ "${SOURCE_KIND}" = "alert_triage" ]; then
		ensure_label_exists "ai:alert-triage" "${repo}" || true
	fi
	if [ "${HEAL_PRIORITY}" = "default_branch_ci" ] && ! ensure_label_exists "${HEAL_PRIORITY_LABEL}" "${repo}"; then
		# Filing the heal issue matters more than its priority: gh issue create
		# fails on a missing label, so drop it; the next occurrence retries.
		local priority_kept_args=() priority_arg_idx
		for (( priority_arg_idx = 0; priority_arg_idx < ${#label_args[@]}; priority_arg_idx += 2 )); do
			[ "${label_args[priority_arg_idx + 1]}" = "${HEAL_PRIORITY_LABEL}" ] && continue
			priority_kept_args+=("${label_args[priority_arg_idx]}" "${label_args[priority_arg_idx + 1]}")
		done
		label_args=("${priority_kept_args[@]}")
		log "warn heal_priority_label outcome=label_unavailable priority=${HEAL_PRIORITY} repo=${repo} fp=${FP}"
	fi
	local issue_url issue_create_err="${RUNTIME_DIR}/issue_create_error.txt"
	issue_url="$(gh_retry gh issue create --repo "${repo}" --title "${title}" --body-file "${body_file}" "${label_args[@]}" 2>"${issue_create_err}" || echo '')"
	if [ -z "${issue_url}" ]; then
		log "error issue_create_failed repo=${repo} fp=${FP} source=${SOURCE_LABEL} $(_heal_issue_create_detail "${issue_create_err}" "${title}" "${body_file}")"
		tg_send_msg "Workflow failure heal FAILED to open an issue in ${repo} for ${SOURCE_LABEL} (workflow '${FIRST_WORKFLOW_NAME}')."$'\n'"Run: ${RUN_URL}" "CRITICAL" >/dev/null 2>&1 || true
		return 1
	fi
	NEW_ISSUE_URL="${issue_url}"
	if [ "${HEAL_PRIORITY}" = "default_branch_ci" ] && grep -Fxq -- "${HEAL_PRIORITY_LABEL}" <<<"$(printf '%s\n' "${label_args[@]}")"; then
		log "heal_priority_label outcome=applied_at_create priority=${HEAL_PRIORITY} repo=${repo} issue_url=${issue_url}"
	fi
	if [ "${HEAL_SCOPE_RECOVERY_ACTIVE}" = "true" ]; then
		_heal_scope_recovery_finalize "${repo}" "${issue_url}"
	fi
	return 0
}

NEW_ISSUE_URL=""
case "${CLASSIFICATION}" in
	workflow-defect|inconclusive)
		TARGET_BRANCH="${TARGET_BRANCH_DEFAULT}"
		TARGET_BRANCH_SOURCE="default"
		if [ "${SOURCE_KIND}" = "release_blocker" ] && [ -n "${HEAD_BRANCH}" ]; then
			# The held-back branch (validated: stable or main); the
			# _branch_exists fallback below still applies.
			TARGET_BRANCH="${HEAD_BRANCH}"
			TARGET_BRANCH_SOURCE=release_blocker_branch
			# #11984: the reporter of a listed reason runs only on the default
			# branch, so the fix belongs there; the body keeps the blocked
			# branch as data (`Blocked branch:`).
			if [ "${HEAL_RB_REPORTER_ON_DEFAULT}" = true ] && [ -n "${HEAL_RB_DEFAULT_BRANCH}" ] && [ "${HEAL_RB_DEFAULT_BRANCH}" != "${HEAD_BRANCH}" ]; then
				log "target_branch_retarget from=${HEAD_BRANCH} to=${HEAL_RB_DEFAULT_BRANCH} reason=release_blocker_reporter_on_default blocker=${BLOCKER_REASON}"
				TARGET_BRANCH="${HEAL_RB_DEFAULT_BRANCH}"
				TARGET_BRANCH_SOURCE=release_blocker_reporter_on_default
			fi
		elif [ "${SOURCE_KIND}" = "workflow_run" ] && [ -n "${HEAD_BRANCH}" ]; then
			TARGET_BRANCH="${HEAD_BRANCH}"
			TARGET_BRANCH_SOURCE="failed_run_branch"
			if [ "${HEAD_BRANCH}" = "${HEAL_PIPELINE_MIRROR_BRANCH}" ] && [ "${SOURCE_REPO}" = "${SELF_REPO}" ]; then
				# PROVENANCE_DEFAULT_BRANCH is resolved (no API call) for every
				# workflow_run report; `main` covers an unreadable event file.
				HEAL_MIRROR_RETARGET_BRANCH="${PROVENANCE_DEFAULT_BRANCH:-main}"
				log "target_branch_retarget from=${TARGET_BRANCH} to=${HEAL_MIRROR_RETARGET_BRANCH} reason=pipeline_mirror_branch"
				TARGET_BRANCH="${HEAL_MIRROR_RETARGET_BRANCH}"
				TARGET_BRANCH_SOURCE=pipeline_mirror_branch
			fi
		elif [ "${SOURCE_KIND}" = "autofix_failure" ] && [ "${SOURCE_REPO}" = "${SELF_REPO}" ]; then
			# A review/autofix run in this repo normally executes the verified
			# workflow-support commit (main's shared scripts), not the pull
			# request's own copies: PR-head scripts are review data. A defect in
			# that shared code must be fixed on the default branch; aiming the
			# fix at the blocked PR's head branch strands it there (issue #6623
			# was filed against ai/issue-5152 and could not be planned). Only a
			# run that provably staged the PR head's own scripts (script_ref
			# equal to the PR head SHA) routes the fix to that head branch.
			# A verified support ref on stable (or a SHA on main) redirects the
			# fix to that branch (`support_ref`). Otherwise no Target-branch
			# header is written and the issue follows the default branch
			# (`shared_workflow`), instead of guessing a branch from untrusted
			# report prose.
			if [ -n "${HEAD_BRANCH}" ] && [[ "${PAYLOAD_SCRIPT_REF}" =~ ^[0-9a-f]{40}$ ]] && [ "${PAYLOAD_SCRIPT_REF}" = "${HEAD_SHA}" ]; then
				TARGET_BRANCH="${HEAD_BRANCH}"
				TARGET_BRANCH_SOURCE="source_pr_head"
			elif [ "${PAYLOAD_SCRIPT_REF}" = stable ]; then
				TARGET_BRANCH=stable
				TARGET_BRANCH_SOURCE=support_ref
			elif [[ "${PAYLOAD_SCRIPT_REF}" =~ ^[0-9a-f]{40}$ ]] && [ "${PAYLOAD_SCRIPT_REF}" != "${HEAD_SHA}" ] \
				&& HEAL_OWNERSHIP_FETCH_DEPTH=1024 _git_fetch_ownership_refs "+refs/heads/main:refs/remotes/origin/main" \
				&& git merge-base --is-ancestor "${PAYLOAD_SCRIPT_REF}" refs/remotes/origin/main 2>/dev/null; then
				TARGET_BRANCH=main
				TARGET_BRANCH_SOURCE=support_ref
			else
				TARGET_BRANCH=""
				TARGET_BRANCH_SOURCE="shared_workflow"
			fi
		fi
		# A consumer pinned to a release commit that the default heal target
		# (stable) does not contain ran code only the default branch has: this
		# repository's own projects validate on main. A stable hotfix then has
		# nothing to edit and the plan blocks (#6902 -> #7063). The branch-progress
		# compare above (`compare/<pin>...<target>`, no extra API call) already
		# says whether the target contains the pin: `ahead`/`identical` do,
		# `behind`/`diverged` do not. An unavailable compare keeps the target.
		if [ "${TARGET_BRANCH_SOURCE}" = default ] && [ -n "${WRAPPER_SHA}" ] \
			&& [ "${PROGRESS_SHA}" = "${WRAPPER_SHA}" ] && [ "${PROGRESS_BRANCH}" = "${TARGET_BRANCH}" ]; then
			HEAL_PIN_STATUS="$(jq -r 'if .available == true then (.status // "") else "" end' "${PROGRESS_FILE}" 2>/dev/null || true)"
			case "${HEAL_PIN_STATUS}" in
				behind|diverged)
					# The provenance block only resolves the default branch for
					# phase/autofix/workflow_run reports; consumer issue and PR
					# reports skip it, so resolve it here the same way (no API call).
					HEAL_RETARGET_BRANCH="${PROVENANCE_DEFAULT_BRANCH:-${WORKFLOW_HEAL_DEFAULT_BRANCH:-}}"
					if [ -z "${HEAL_RETARGET_BRANCH}" ] && [ -n "${GITHUB_EVENT_PATH:-}" ] && [ -f "${GITHUB_EVENT_PATH}" ] && [ -r "${GITHUB_EVENT_PATH}" ]; then
						HEAL_RETARGET_BRANCH="$(jq -r '.repository.default_branch // ""' "${GITHUB_EVENT_PATH}" 2>/dev/null || true)"
					fi
					HEAL_RETARGET_BRANCH="$(printf '%s' "${HEAL_RETARGET_BRANCH}" | tr -cd 'A-Za-z0-9._/-' | head -c 255)"
					HEAL_RETARGET_BRANCH="${HEAL_RETARGET_BRANCH:-main}"
					log "target_branch_retarget from=${TARGET_BRANCH} to=${HEAL_RETARGET_BRANCH} reason=wrapper_pin_not_on_target pin=${WRAPPER_SHA} compare_status=${HEAL_PIN_STATUS}"
					TARGET_BRANCH="${HEAL_RETARGET_BRANCH}"
					TARGET_BRANCH_SOURCE=wrapper_pin_not_on_target
					;;
			esac
		fi
		# Code-ref routing (P6 step 1): a no-op unless the switch is on.
		_heal_code_ref_route || { CODE_REF_OUTCOME=partial; CODE_REF_REASON=helper_failed; }
		if [ -n "${TARGET_BRANCH}" ] && ! _branch_exists "${SELF_REPO}" "${TARGET_BRANCH}"; then
			if [ "${TARGET_BRANCH_SOURCE}" = "source_pr_head" ]; then
				log "warn source_pr_branch_missing branch=${TARGET_BRANCH}; falling back to ${TARGET_BRANCH_DEFAULT}"
				TARGET_BRANCH="${TARGET_BRANCH_DEFAULT}"
				TARGET_BRANCH_SOURCE="default"
				if ! _branch_exists "${SELF_REPO}" "${TARGET_BRANCH}"; then
					log "warn target_branch_missing branch=${TARGET_BRANCH}; issue will target the default branch"
					TARGET_BRANCH=""
				fi
			elif [ "${TARGET_BRANCH_SOURCE}" = "code_ref" ]; then
				# Fail closed to the target chosen before code-ref routing.
				log "warn code_ref_branch_missing branch=${TARGET_BRANCH}; falling back to ${CODE_REF_PRIOR_TARGET:-default}"
				CODE_REF_OUTCOME=partial
				CODE_REF_REASON=branch_missing
				TARGET_BRANCH="${CODE_REF_PRIOR_TARGET}"
				TARGET_BRANCH_SOURCE="${CODE_REF_PRIOR_SOURCE}"
				if [ -n "${TARGET_BRANCH}" ] && ! _branch_exists "${SELF_REPO}" "${TARGET_BRANCH}"; then
					log "warn target_branch_missing branch=${TARGET_BRANCH}; issue will target the default branch"
					TARGET_BRANCH=""
				fi
			else
				log "warn target_branch_missing branch=${TARGET_BRANCH}; issue will target the default branch"
				TARGET_BRANCH=""
			fi
		fi
		[ "${CODE_REF_ROUTING_ENABLED}" != true ] || log "code_ref outcome=${CODE_REF_OUTCOME} reason=${CODE_REF_REASON}"
		_open_issue "${SELF_REPO}" "${TARGET_BRANCH}" || exit 1
		log "created issue=${NEW_ISSUE_URL} repo=${SELF_REPO} classification=${CLASSIFICATION} target_branch=${TARGET_BRANCH:-default} fp=${FP} gen=${GEN} root=${ROOT} source=${SOURCE_LABEL} target_branch_source=${TARGET_BRANCH_SOURCE}"
		HOTFIX_NOTE=""
		if [ -n "${TARGET_BRANCH}" ] && [ "${TARGET_BRANCH_SOURCE}" = "source_pr_head" ]; then
			HOTFIX_NOTE=" on this pull request's own branch \`${TARGET_BRANCH}\`"
		elif [ -n "${TARGET_BRANCH}" ]; then
			HOTFIX_NOTE=" as a hotfix on \`${TARGET_BRANCH}\`"
		elif [ "${TARGET_BRANCH_SOURCE}" = "shared_workflow" ]; then
			HOTFIX_NOTE=" on the default branch, because the failing code is the shared workflow support this pull request's review ran, not this pull request's own changes"
		fi
		{
			echo "<!-- workflow-failure-heal:outcome -->"
			echo "Workflow failure heal opened ${NEW_ISSUE_URL} in \`${SELF_REPO}\` (classification \`${CLASSIFICATION}\`, generation ${GEN}/${MAX_DEPTH}). The fix will ship through the normal pipeline${HOTFIX_NOTE}."
		} > "${RUNTIME_DIR}/source_comment.md"
		_comment_on_source "${RUNTIME_DIR}/source_comment.md"
		if [ "${SOURCE_KIND}" = "release_blocker" ]; then
			tg_send_msg "Release blocker filed: ${BLOCKER_REASON:-unknown} on ${HEAD_BRANCH:-unknown} (${NEW_ISSUE_URL})"$'\n'"Run: ${RUN_URL}" "WARNING" >/dev/null 2>&1 || true
		else
			tg_send_msg "Workflow failure heal opened ${NEW_ISSUE_URL} for ${SOURCE_LABEL} (workflow '${FIRST_WORKFLOW_NAME}', classification ${CLASSIFICATION}, generation ${GEN}/${MAX_DEPTH}). The pipeline will pick it up." "DEBUG" >/dev/null 2>&1 || true
		fi
		;;
	consumer-app-defect)
		if [ -z "${ISSUE_NUMBER}" ]; then
			# A release run has no consumer; keep the diagnosis in this repo.
			HEAL_CONSUMER_APP_TARGET_BRANCH="${HEAD_BRANCH:-}"
			HEAL_CONSUMER_APP_TARGET_BRANCH_SOURCE="failed_run_branch"
			if [ "${SOURCE_KIND}" = "workflow_run" ] && [ "${HEAD_BRANCH:-}" = "${HEAL_PIPELINE_MIRROR_BRANCH}" ] && [ "${SOURCE_REPO}" = "${SELF_REPO}" ]; then
				# Same pipeline-only mirror rule as the workflow-defect arm.
				HEAL_CONSUMER_APP_TARGET_BRANCH="${PROVENANCE_DEFAULT_BRANCH:-main}"
				HEAL_CONSUMER_APP_TARGET_BRANCH_SOURCE="pipeline_mirror_branch"
				log "target_branch_retarget from=${HEAD_BRANCH} to=${HEAL_CONSUMER_APP_TARGET_BRANCH} reason=pipeline_mirror_branch"
			fi
			# #11984: same default-branch rule as the workflow-defect arm for a
			# listed release-blocker reason (no new API call here, like the
			# pipeline_mirror_branch retarget above).
			if [ "${SOURCE_KIND}" = "release_blocker" ] && [ "${HEAL_RB_REPORTER_ON_DEFAULT}" = true ] && [ -n "${HEAL_RB_DEFAULT_BRANCH}" ] && [ "${HEAL_RB_DEFAULT_BRANCH}" != "${HEAD_BRANCH:-}" ]; then
				log "target_branch_retarget from=${HEAD_BRANCH} to=${HEAL_RB_DEFAULT_BRANCH} reason=release_blocker_reporter_on_default blocker=${BLOCKER_REASON}"
				HEAL_CONSUMER_APP_TARGET_BRANCH="${HEAL_RB_DEFAULT_BRANCH}"
				HEAL_CONSUMER_APP_TARGET_BRANCH_SOURCE=release_blocker_reporter_on_default
			fi
			[ -n "${HEAL_CONSUMER_APP_TARGET_BRANCH}" ] || HEAL_CONSUMER_APP_TARGET_BRANCH_SOURCE="default"
			# The scope guard's skip line (guard off) reads the shared globals.
			TARGET_BRANCH="${HEAL_CONSUMER_APP_TARGET_BRANCH}"
			TARGET_BRANCH_SOURCE="${HEAL_CONSUMER_APP_TARGET_BRANCH_SOURCE}"
			_open_issue "${SELF_REPO}" "${HEAL_CONSUMER_APP_TARGET_BRANCH}" || exit 1
			log "created issue=${NEW_ISSUE_URL} repo=${SELF_REPO} classification=${CLASSIFICATION} fp=${FP} source=${SOURCE_LABEL} target_branch=${HEAL_CONSUMER_APP_TARGET_BRANCH:-default} target_branch_source=${HEAL_CONSUMER_APP_TARGET_BRANCH_SOURCE}"
		else
			_open_issue "${SOURCE_REPO}" "" || exit 1
			log "created issue=${NEW_ISSUE_URL} repo=${SOURCE_REPO} classification=${CLASSIFICATION} fp=${FP} source=${SOURCE_LABEL}"
			{
				echo "<!-- workflow-failure-heal:outcome -->"
				echo "Workflow failure heal classified this as a defect in this repository and opened ${NEW_ISSUE_URL} for the pipeline to fix."
			} > "${RUNTIME_DIR}/source_comment.md"
			_comment_on_source "${RUNTIME_DIR}/source_comment.md"
		fi
		if [ "${SOURCE_KIND}" = "release_blocker" ]; then
			tg_send_msg "Release blocker filed: ${BLOCKER_REASON:-unknown} on ${HEAD_BRANCH:-unknown} (${NEW_ISSUE_URL})"$'\n'"Run: ${RUN_URL}" "WARNING" >/dev/null 2>&1 || true
		else
			tg_send_msg "Workflow failure heal opened ${NEW_ISSUE_URL} (consumer-side defect) for ${SOURCE_LABEL} (workflow '${FIRST_WORKFLOW_NAME}')." "DEBUG" >/dev/null 2>&1 || true
		fi
		;;
	pr-self-inflicted)
		# The crash is in a file this PR changed: the fix belongs in the PR
		# itself, so the diagnosis goes to the PR (for the review-blocked
		# judge and the author) and no heal issue is opened.
		{
			echo "**Workflow failure heal: this failure is caused by this pull request's own changes**"
			echo "<!-- workflow-failure-heal:outcome -->"
			echo
			if [ -n "${PAYLOAD_CRASH_FILE}" ]; then
				echo "The review/autofix run crashed in \`${PAYLOAD_CRASH_FILE}\`, which this pull request changes (classification \`${CLASSIFICATION}\`). Fix it on this branch; no heal issue was opened."
			else
				echo "The review/autofix run executed this pull request's own scripts and failed without naming a file. This pull request changes pipeline files it runs (classification \`${CLASSIFICATION}\`): $(printf '%s\n' "${PIPELINE_OWNERSHIP_FILES}" | sed 's/.*/`&`/' | paste -sd ',' - | sed 's/,/, /g'). Fix it on this branch; no heal issue was opened."
			fi
			echo
			cat "${DIAG_FILE}"
			echo
			echo "Heal intake run: ${RUN_URL}"
		} > "${RUNTIME_DIR}/source_comment.md"
		_comment_on_source "${RUNTIME_DIR}/source_comment.md"
		log "no_issue classification=${CLASSIFICATION} source=${SOURCE_LABEL} fp=${FP} crash_file=${PAYLOAD_CRASH_FILE}"
		tg_send_msg "Workflow failure heal: ${SOURCE_LABEL} fails in ${PAYLOAD_CRASH_FILE:-pipeline files}, which the pull request itself changes; diagnosis posted on the PR, no issue opened."$'\n'"Source: ${ISSUE_URL:-${SOURCE_REPO}}" "DEBUG" >/dev/null 2>&1 || true
		;;
	base-self-inflicted)
		# The crash is in a file the PR's base branch changed relative to main
		# and the PR did not: the fix belongs on that base branch. The branch
		# was just fetched by the ownership check, so it exists.
		_open_issue "${SELF_REPO}" "${PAYLOAD_BASE_BRANCH}" "${PAYLOAD_BASE_BRANCH}" || exit 1
		log "created issue=${NEW_ISSUE_URL} repo=${SELF_REPO} classification=${CLASSIFICATION} target_branch=${PAYLOAD_BASE_BRANCH} fp=${FP} gen=${GEN} root=${ROOT} source=${SOURCE_LABEL} target_branch_source=base_branch crash_file=${PAYLOAD_CRASH_FILE}"
		{
			echo "<!-- workflow-failure-heal:outcome -->"
			echo "Workflow failure heal opened ${NEW_ISSUE_URL} in \`${SELF_REPO}\` (classification \`${CLASSIFICATION}\`, generation ${GEN}/${MAX_DEPTH}). The run crashed in \`${PAYLOAD_CRASH_FILE}\`, which the base branch \`${PAYLOAD_BASE_BRANCH}\` changed and this pull request did not; the fix will ship through the normal pipeline on \`${PAYLOAD_BASE_BRANCH}\`."
		} > "${RUNTIME_DIR}/source_comment.md"
		_comment_on_source "${RUNTIME_DIR}/source_comment.md"
		tg_send_msg "Workflow failure heal opened ${NEW_ISSUE_URL} on base branch ${PAYLOAD_BASE_BRANCH} for ${SOURCE_LABEL} (crash in ${PAYLOAD_CRASH_FILE}, classification ${CLASSIFICATION}, generation ${GEN}/${MAX_DEPTH})." "DEBUG" >/dev/null 2>&1 || true
		;;
	consumer-config|transient)
		{
			echo "<!-- workflow-failure-heal:outcome -->"
			echo "Workflow failure heal classified this escalation as \`${CLASSIFICATION}\`; no fix issue was opened."
			echo
			echo "<details><summary>Automated diagnosis</summary>"
			echo
			cat "${DIAG_FILE}"
			echo
			echo "</details>"
			echo
			echo "Heal intake run: ${RUN_URL}"
		} > "${RUNTIME_DIR}/source_comment.md"
		_comment_on_source "${RUNTIME_DIR}/source_comment.md"
		SUMMARY_LINE="$(sed -n '/^## Summary/,/^## /p' "${DIAG_FILE}" | sed '1d;/^## /d' | tr '\n' ' ' | head -c 400)"
		log "no_issue classification=${CLASSIFICATION} source=${SOURCE_LABEL} fp=${FP}"
		if [ "${SOURCE_KIND}" = "release_blocker" ]; then
			# A blocker that files no issue still reaches a person (WARNING).
			tg_send_msg "Release blocker ${BLOCKER_REASON:-unknown} on ${HEAD_BRANCH:-unknown} classified ${CLASSIFICATION}, no issue opened. ${SUMMARY_LINE}"$'\n'"Run: ${RUN_URL}" "WARNING" >/dev/null 2>&1 || true
		elif [ "${CLASSIFICATION}" = "consumer-config" ]; then
			tg_send_msg "Workflow failure heal: ${SOURCE_LABEL} needs an operator (repository configuration), no code fix applies. ${SUMMARY_LINE}"$'\n'"Source: ${ISSUE_URL:-${SOURCE_REPO}}"$'\n'"Run: ${RUN_URL}" "ERROR" >/dev/null 2>&1 || true
		else
			tg_send_msg "Workflow failure heal: ${SOURCE_LABEL} looks transient, no issue opened. ${SUMMARY_LINE}"$'\n'"Source: ${ISSUE_URL:-${SOURCE_REPO}}" "DEBUG" >/dev/null 2>&1 || true
		fi
		;;
	already-fixed)
		{
			echo "<!-- workflow-failure-heal:outcome -->"
			echo "Workflow failure heal classified this failure as \`already-fixed\`: \`${PROGRESS_BRANCH}\` gained commit(s) ${ALREADY_FIXED_COMMITS//,/, } after the failing SHA \`${PROGRESS_SHA}\`, and the diagnosis attributes the fix to them. No fix issue was opened."
			if [ "${PROGRESS_SHA}" = "${WRAPPER_SHA}" ] && [ -n "${WRAPPER_SHA}" ]; then
				echo
				echo "This repository's workflow wrappers are pinned to the older release; the next wrapper sync to \`${PROGRESS_BRANCH}\` picks up the fix."
			fi
			echo
			echo "<details><summary>Automated diagnosis</summary>"
			echo
			# #10835: defang dependency-wait marker tokens in the model's text, so
			# this trusted comment never carries a wait marker the poller reads.
			sed 's/AI_DEPENDENCY_WAIT/AI-DEPENDENCY-WAIT/g' "${DIAG_FILE}"
			echo
			echo "</details>"
			echo
			echo "Heal intake run: ${RUN_URL}"
		} > "${RUNTIME_DIR}/source_comment.md"
		_comment_on_source "${RUNTIME_DIR}/source_comment.md"
		# #10835: park the consumer item in ai:waiting-on-dependency while its
		# wrapper pin lacks the fix, so stall recovery stops re-approving a run
		# that cannot pass before the next wrapper sync; the poller's "Resume
		# dependency waits" scan replies /approved (or /answer) once the pin
		# contains the fix. Fail open: any skip or helper failure is logged and
		# the intake carries on exactly as before.
		ALREADY_FIXED_NEWEST="$(jq -r '.newest_commit // ""' "${ALREADY_FIXED_CHECK_FILE:-/dev/null}" 2>/dev/null || echo "")"
		ALREADY_FIXED_PARK_HELPER="$(dirname "${HEAL_PY}")/dependency_wait_resume.py"
		ALREADY_FIXED_PARK_SKIP=""
		# The phase of the diagnosed run (consumer wrapper names, see
		# workflow-templates/ai-implement.yml / ai-plan.yml): the helper parks
		# only when the item's live labels still match it.
		ALREADY_FIXED_PARK_PHASE=""
		# Run ids of the diagnosed failure: the helper clears a stall-exhaustion
		# or breaker ai:needs-human only when that comment lists one of them.
		ALREADY_FIXED_PARK_RUN_IDS=""
		if [ "${SOURCE_KIND}" = "phase_failure" ]; then
			# verify-phase-provenance already bound failure_reason and the current
			# run (run_refs[0]) to the consumer's wrapper path: use those, never a
			# display name, and only the current run (the one diagnosed).
			case "${FAILURE_REASON:-}" in
				implement_failed) ALREADY_FIXED_PARK_PHASE="implement" ;;
				plan_failed) ALREADY_FIXED_PARK_PHASE="plan" ;;
			esac
			ALREADY_FIXED_PARK_RUN_IDS="${PHASE_RUN_ID:-}"
		else
			case "${PAYLOAD_WORKFLOW_NAME:-}" in
				"AI Implement") ALREADY_FIXED_PARK_PHASE="implement" ;;
				"AI Plan") ALREADY_FIXED_PARK_PHASE="plan" ;;
			esac
			if [ -z "${ALREADY_FIXED_PARK_PHASE}" ]; then
				case "${FIRST_WORKFLOW_NAME:-}" in
					"AI Implement") ALREADY_FIXED_PARK_PHASE="implement" ;;
					"AI Plan") ALREADY_FIXED_PARK_PHASE="plan" ;;
				esac
			fi
			# Only the runs whose logs fed the diagnosis (rejected and runner-lost
			# runs never reach the summaries), not every payload run reference.
			ALREADY_FIXED_PARK_RUN_IDS="$(jq -r '[.[]?.run_id | tostring | select(test("^[1-9][0-9]{0,19}$"))] | unique | .[:20] | join(",")' "${SUMMARIES_FILE:-/dev/null}" 2>/dev/null || echo "")"
		fi
		[[ "${ALREADY_FIXED_PARK_RUN_IDS}" =~ ^[0-9,]{0,500}$ ]] || ALREADY_FIXED_PARK_RUN_IDS=""
		if [ "${SOURCE_REPO}" = "${SELF_REPO}" ]; then
			ALREADY_FIXED_PARK_SKIP="self_repo"
		elif [ "${SOURCE_KIND}" = "release_blocker" ]; then
			ALREADY_FIXED_PARK_SKIP="release_blocker"
		elif ! [[ "${ISSUE_NUMBER:-}" =~ ^[1-9][0-9]{0,9}$ ]]; then
			ALREADY_FIXED_PARK_SKIP="no_issue_number"
		elif ! [[ "${WRAPPER_SHA:-}" =~ ^[0-9a-f]{40}$ ]] || [ "${PROGRESS_SHA}" != "${WRAPPER_SHA}" ]; then
			ALREADY_FIXED_PARK_SKIP="no_wrapper_pin"
		elif [ "${PROGRESS_BRANCH}" != "stable" ]; then
			# The park waits for a wrapper sync to stable; a fix found on another
			# heal target branch (WORKFLOW_HEAL_TARGET_BRANCH) is not on stable.
			ALREADY_FIXED_PARK_SKIP="target_not_stable"
		elif [ -z "${ALREADY_FIXED_PARK_PHASE}" ]; then
			ALREADY_FIXED_PARK_SKIP="phase_unknown"
		elif [ "${REPORT_AUTH}" = "reconstructed" ]; then
			ALREADY_FIXED_PARK_SKIP="reconstructed"
		elif [ "${VALIDATION_ROUTE_ARMED}" = "true" ]; then
			ALREADY_FIXED_PARK_SKIP="validation_route"
		elif ! [[ "${ALREADY_FIXED_NEWEST}" =~ ^[0-9a-f]{40}$ ]]; then
			ALREADY_FIXED_PARK_SKIP="fix_unknown"
		elif [ ! -f "${ALREADY_FIXED_PARK_HELPER}" ] || [ -L "${ALREADY_FIXED_PARK_HELPER}" ]; then
			ALREADY_FIXED_PARK_SKIP="helper_missing"
		fi
		if [ -n "${ALREADY_FIXED_PARK_SKIP}" ]; then
			log "already_fixed_park status=skipped reason=${ALREADY_FIXED_PARK_SKIP} source=${SOURCE_LABEL} fp=${FP}"
		else
			ALREADY_FIXED_PARK_OUT="$(PYTHONDONTWRITEBYTECODE=1 python3 -I -B "${ALREADY_FIXED_PARK_HELPER}" park-release-fix \
				--repo "${SOURCE_REPO}" --issue-number "${ISSUE_NUMBER}" --fix-sha "${ALREADY_FIXED_NEWEST}" --run-url "${RUN_URL}" \
				--failed-phase "${ALREADY_FIXED_PARK_PHASE}" --run-ids "${ALREADY_FIXED_PARK_RUN_IDS}" \
				2>"${RUNTIME_DIR}/already_fixed_park.err" | tail -n 1 || true)"
			ALREADY_FIXED_PARK_STATUS="$(printf '%s' "${ALREADY_FIXED_PARK_OUT}" | jq -r '.status // "error"' 2>/dev/null || echo error)"
			[[ "${ALREADY_FIXED_PARK_STATUS}" =~ ^[a-z_]{1,32}$ ]] || ALREADY_FIXED_PARK_STATUS="error"
			# The helper's own DEPENDENCY_WAIT_PARK line (sanitized tokens only).
			grep -E '^DEPENDENCY_WAIT_PARK ' "${RUNTIME_DIR}/already_fixed_park.err" 2>/dev/null | head -n 5 || true
			log "already_fixed_park status=${ALREADY_FIXED_PARK_STATUS} fix=${ALREADY_FIXED_NEWEST:0:12} source=${SOURCE_LABEL} fp=${FP}"
		fi
		SUMMARY_LINE="$(sed -n '/^## Summary/,/^## /p' "${DIAG_FILE}" | sed '1d;/^## /d' | tr '\n' ' ' | head -c 400)"
		log "no_issue classification=${CLASSIFICATION} fixed_by=${ALREADY_FIXED_COMMITS} branch=${PROGRESS_BRANCH} source=${SOURCE_LABEL} fp=${FP}"
		if [ "${SOURCE_KIND}" = "release_blocker" ]; then
			# A blocker that files no issue still reaches a person (WARNING).
			tg_send_msg "Release blocker ${BLOCKER_REASON:-unknown} on ${HEAD_BRANCH:-unknown} classified already-fixed on ${PROGRESS_BRANCH} by ${ALREADY_FIXED_COMMITS}, no issue opened. ${SUMMARY_LINE}"$'\n'"Run: ${RUN_URL}" "WARNING" >/dev/null 2>&1 || true
		else
			tg_send_msg "Workflow failure heal: ${SOURCE_LABEL} (workflow '${FIRST_WORKFLOW_NAME}') is already fixed on ${PROGRESS_BRANCH} by ${ALREADY_FIXED_COMMITS}; no issue opened. ${SUMMARY_LINE}"$'\n'"Source: ${ISSUE_URL:-${SOURCE_REPO}}"$'\n'"Run: ${RUN_URL}" "DEBUG" >/dev/null 2>&1 || true
		fi
		;;
	*)
		log "error unknown_classification value=${CLASSIFICATION}"
		exit 1
		;;
esac

# Recovery was active but this classification opened no replacement (#7191):
# record the report on the original as the duplicate path would have.
if [ "${HEAL_SCOPE_RECOVERY_ACTIVE}" = "true" ] && [ -z "${NEW_ISSUE_URL}" ]; then
	RECOVERY_OCCURRENCE_FILE="${RUNTIME_DIR}/occurrence_recovery.md"
	RECOVERY_OCCURRENCE_STATE="failed"
	if [ "${REPORT_AUTH}" = "reconstructed" ]; then
		# A scan replay is not a new occurrence (#7333).
		RECOVERY_OCCURRENCE_STATE="skipped_reconstructed"
	elif python3 "${HEAL_PY}" compose-occurrence --payload-json "$(_compose_payload_file)" --intake-run-url "${RUN_URL}" > "${RECOVERY_OCCURRENCE_FILE}" \
		&& _heal_record_occurrence "${HEAL_SCOPE_RECOVERY_REPO}" "${HEAL_SCOPE_RECOVERY_ISSUE}" "${RECOVERY_OCCURRENCE_FILE}"; then
		# No cached comments: the recovery read predates the diagnosis (minutes)
		# and carries no `created_at`, so the counter merge reads them afresh.
		RECOVERY_OCCURRENCE_STATE="posted"
	fi
	log "heal_scope_recovery outcome=no_replacement reason=classification_$(printf '%s' "${CLASSIFICATION}" | tr -cd 'a-z-' | tr '-' '_') issue=${HEAL_SCOPE_RECOVERY_ISSUE} repo=${HEAL_SCOPE_RECOVERY_REPO} occurrence=${RECOVERY_OCCURRENCE_STATE} fp=${FP}"
fi
