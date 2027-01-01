#!/usr/bin/env bash
# Delta suite for a push to main (issue #10156; owner decision Q201 A).
#
# A push to main runs static-checks, ci.yml's tests-main-delta job (this
# script) and `lint`; the seven gated test jobs are skipped. The full suite
# runs on main from ci.yml's `schedule` trigger every 6 hours, and in the same
# push run whenever this script cannot vouch for its selection.
# Issue #10927: a push to an orchestrator/project-* branch runs the same way
# (unless INTEGRATION_PUSH_DELTA_CI_ENABLED=false in ci.yml), with
# CI_MAIN_DELTA_BRANCH set to the pushed branch, so the base is that branch's
# last green push run. The branch has no scheduled runs; a first push
# (no_green_base) or a rebuilt branch (base_not_ancestor) runs the full suite.
#
#   ci_main_delta.sh select
#       Run by tests-main-delta (step id main_delta_select) on a full-history
#       checkout of the pushed commit. Makes one API read,
#       `actions/workflows/ci.yml/runs?branch=<branch>&status=completed&per_page=30`,
#       keeps the push and schedule runs of .github/workflows/ci.yml on the
#       branch (cancelled and skipped runs report nothing and are dropped) and
#       takes the head of the one that finished last as the base when it
#       succeeded and no red run outranks it (rule below). So the
#       range covers every push since main's last green run, including a push
#       whose waiting run `ci-push-main` replaced. Then
#       `git diff --name-status -M <base> <head>` feeds
#       workflow-templates/.claude/hooks/prepush_affected_tests.py select, and
#       the selected test files plus the CI-structure tests
#       (CI_SYNC_QUICK_WIRING_PATHS in scripts/ci_sync_quick.sh) are written
#       to the list file. Writes `full_required=false` to GITHUB_OUTPUT then.
#       Whenever the selection cannot be trusted it writes
#       `full_required=true` instead and exits 0, so the seven gated jobs run
#       in this run (their `if:` reads the job output); reasons:
#       invalid_input, head_mismatch, read_failed, invalid_response,
#       no_green_base, base_red (the run that finished last failed, or a red
#       run has no green run started after it finished), base_not_ancestor, diff_failed,
#       selector_failed, selection_invalid (also a missing or null
#       `affected_tests`), over_cap, sharded_test_selected,
#       wiring_list_missing (the CI-structure list could not be loaded),
#       list_write_failed. It never counts an unknown selection as passed.
#       A selection above MAIN_PUSH_DELTA_MAX_TEST_FILES but not above
#       MAIN_PUSH_DELTA_SHARD_MAX_TEST_FILES is sharded instead (issue #10316):
#       `shard_count` = ceil(tests / MAIN_PUSH_DELTA_SHARD_TEST_FILES) clamped
#       to 2..CI_MAIN_DELTA_MAX_SHARDS, `shard_indexes` = [0..N-1] and
#       `shard_tests` = the whole list as compact JSON; ci.yml's
#       tests-main-delta-shards job runs one `run-shard` leg per index. An
#       unsharded selection writes shard_count=0, shard_indexes=[] and
#       shard_tests=[]. Every full-suite reason above still applies first.
#       An upper bound at or below the cap turns sharding off (over_cap).
#       Issue #11601 (shard legs timed out on main): a sharded selection
#       also has a weight, the sum of its files' test definition counts
#       (ci_main_delta_test_weight, read with grep only, at least 1 per
#       file; the CI-structure tests count too, because they join
#       shard_tests). `shard_count` is then
#       max(ceil(tests / MAIN_PUSH_DELTA_SHARD_TEST_FILES), ceil(weight /
#       MAIN_PUSH_DELTA_SHARD_TEST_WEIGHT)); when the weighted count is above
#       CI_MAIN_DELTA_MAX_SHARDS the full suite runs (over_cap).
#       Issue #11937 (leg 7/8 timed out under a 600-definition budget): the
#       weighted count divides by the leg weight, MAIN_PUSH_DELTA_SHARD_TEST_WEIGHT
#       x (100 - MAIN_PUSH_DELTA_SHARD_WEIGHT_HEADROOM_PCT) / 100 (default
#       600 x 75% = 450, at least 1), because a leg also spends its 600 s on
#       python/pytest start-up and collection and on subprocess-heavy tests
#       that a definition count under-reports. Headroom 0 gives back the
#       issue #11601 weighted shard count; the per-leg ceiling below still
#       applies (with a ceiling of MAIN_PUSH_DELTA_SHARD_TEST_WEIGHT). A
#       `.py` file's weight also counts each
#       `@pytest.mark.parametrize(` / `@parametrize(` line once (a
#       parametrized test has at least two cases). The
#       `shard_tests` order is weight balanced (ci_main_delta_balance_shards):
#       the round-robin slice of run-shard gives each leg a similar weight.
#       The list file keeps the selection order.
#       Issue #11937: the leg weight is also a per-leg ceiling. After
#       balancing, a leg above it whose files each fit it raises
#       shard_count by one (note shard_leg_over_weight) and the selection is
#       balanced again. When no leg can be added (CI_MAIN_DELTA_MAX_SHARDS
#       legs, or one leg per file), the balanced layout is kept if every such
#       leg is still within MAIN_PUSH_DELTA_SHARD_TEST_WEIGHT, the budget
#       before headroom (note shard_leg_over_weight_kept); otherwise the full
#       suite runs (note shard_leg_over_cap, then over_cap). A leg whose
#       heaviest file is above the leg weight but within
#       MAIN_PUSH_DELTA_SHARD_TEST_WEIGHT takes part once its load is above
#       MAIN_PUSH_DELTA_SHARD_TEST_WEIGHT (it can never be kept).
#       Issue #12155 (a 25-definition file ran 336 s and timed its leg
#       out): a test file may state its measured cost in one comment line
#       within its first 40 lines, `# ci-delta-weight: <seconds>`
#       (ci_main_delta_weight_comment, read with head/grep only). Its weight
#       is the larger of that value and the definition count, so the
#       comment can raise a weight but never lower it. Values 1..600 count;
#       anything else (0, 601, text, a sign, a leading zero, empty) is
#       ignored and `select` notes it once per weighed file of a sharded
#       selection (weight_comment_invalid; an unsharded selection weighs
#       nothing, so the value has no effect there and is not noted).
#       `.py` and `.sh` files both use `#`
#       comments, so both honour it; a matching line inside a docstring in
#       the first 40 lines also counts (grep cannot tell).
#       Known limit: a single file heavier than the leg weight (files are
#       never split) still leaves its leg above it (above the leg weight
#       only, unless that file alone is above
#       MAIN_PUSH_DELTA_SHARD_TEST_WEIGHT), and
#       a parametrized test counts its definition plus one per parametrize
#       decorator, however many cases it expands to.
#       The base is the run that finished last (`updated_at`, then
#       `created_at`): push and scheduled runs overlap, so a later-created
#       delta push that finished first cannot hide a red scheduled run. A red
#       run also stays the result until a green run started after it finished
#       (`run_started_at`, else `created_at`, >= its `updated_at`; a re-run,
#       `run_attempt` > 1, counts from `created_at`, because a partial re-run
#       gets a new start time but reuses the first attempt's delta selection
#       and never runs the full suite): a delta push
#       that chose its base before the red run finished cannot vouch for the
#       tree it found broken, while any run started later (including a push
#       queued behind it in `ci-push-<ref>`) saw base_red and ran the full
#       suite. A neutral or empty conclusion never keeps an earlier red
#       base red, and is never a green base itself. The
#       runs read is tried up to 3 times before read_failed; the last failure
#       logs a category (auth, not_found or other), never gh's stderr.
#       A failed GITHUB_OUTPUT write fails the step (exit 1), so `lint` never
#       reads a missing output as "delta sufficient".
#   ci_main_delta.sh run-tests
#       Step id main_delta_run, only after `select` wrote full_required=false.
#       Re-reads and re-checks the list, then runs, under one shared deadline
#       anchored to the job's start (issue #10737): the test window is
#       min(CI_MAIN_DELTA_TEST_TIMEOUT_SECS, default 600,
#       CI_MAIN_DELTA_JOB_BUDGET_SECS, default 840, minus the seconds the job
#       has already used), so a slow checkout shortens the window and the
#       timeout fallback ends the job under budget-watch's 15-minute warning
#       (0.75 x the 20-minute timeout). The job's age comes from
#       CI_MAIN_DELTA_JOB_STARTED_EPOCH when set and valid, else from the
#       `etimes` of the `Runner.Worker` ancestor process (no API call); when
#       neither is known the window is the step cap alone, as before
#       (note job_start_unknown). A window of 0 or less times out at once:
#         - files ci.yml itself runs as `python3 <file>` the same way;
#         - the other tests/test_*.py files in one pytest call (pytest exit 5,
#           nothing collected, counts as a pass);
#         - tests/test_*.sh files with bash.
#       A tests/ file that is neither a test_* file nor run by ci.yml is a
#       helper and is skipped (the tests that import it are selected on
#       their own). The selector's `functions` narrowing is ignored, so whole
#       files run. Timeout (exit 124, also a window of 0 or less): writes
#       full_required=true and exits 0
#       (reason tests_timed_out). A failure exits 1. A pass exits 0. Nothing
#       from the selector JSON is ever executed as a command.
#   ci_main_delta.sh run-shard
#       Step id main_delta_shard_run of tests-main-delta-shards (issue
#       #10316). Reads CI_MAIN_DELTA_SHARD_INDEX, CI_MAIN_DELTA_SHARD_COUNT
#       (2..CI_MAIN_DELTA_MAX_SHARDS) and CI_MAIN_DELTA_SHARD_TESTS_JSON (a
#       non-empty JSON array of tests/ paths), re-checks every path, writes
#       the entries at positions where position % count == index (round
#       robin, so every file lands in exactly one shard) to the list file and
#       runs them as `run-tests` does, except that each pytest file runs in
#       its own pytest call under the same deadline (issue #11937), so a
#       timeout names the file whose call returned 124 (note
#       shard_timed_out_file) and every file logs its seconds (note
#       shard_file_secs). If a file ends at the deadline second, the next
#       file is not started and the note names the file that used up the
#       window (the last one started). Each per-file pytest call pays python
#       start-up, plugin loading and tests/conftest.py import again; that
#       cost comes out of the same MAIN_PUSH_DELTA_SHARD_WEIGHT_HEADROOM_PCT
#       headroom. Issue #12259 (a slow file used up a leg's window on one of
#       four cores): when pytest-xdist imports (and
#       PYTEST_DISABLE_PLUGIN_AUTOLOAD is empty) each per-file pytest call
#       runs on four workers, `-n 4 --basetemp=<per-leg mktemp /tmp/mdXXXXXX>`
#       (a short path, like the System-Python test shard's /tmp/pt, but
#       unique, because pytest empties its basetemp at session start; the
#       directory is removed when the leg ends). Worker start-up comes out of
#       the same headroom. A file ci.yml runs as `python3 <file>` goes
#       through pytest too when its basename is test_*.py, its only
#       `if __name__ == "__main__":` block holds nothing but
#       `unittest.main()` and it defines no `load_tests`
#       (ci_main_delta_unittest_main_only; pytest collects the same
#       TestCases); for such a file pytest exit 5 (nothing collected) fails
#       the leg, as `python3 <file>` does. It counts under `pytest=` in the
#       start line. Any other main keeps running as a script. Without xdist
#       the leg runs serially as before and notes shard_xdist_missing once.
#       The non-shard `run-tests` path never uses xdist. `select` orders the list so that this
#       round robin balances the test weight across legs (issue #11601);
#       every leg reads the same JSON, so every leg computes the same split. Invalid input exits 1 (reason
#       shard_input_invalid). A shard cannot start the full suite: a timeout
#       exits 1 (reason shard_timed_out) and writes no step output. A shard
#       keeps the per-step deadline (CI_MAIN_DELTA_TEST_TIMEOUT_SECS from the
#       step start, no job anchor): anchoring would turn a slow checkout into
#       a red leg instead of a full-suite fallback.
#   ci_main_delta.sh run-worker-tests
#       Step id main_delta_worker of tests-main-delta (issue #11094), only
#       after `select` wrote full_required=false and worker_tests=true. Reads
#       CI_MAIN_DELTA_WORKER_TOOLS (comma list), re-checks every name against
#       CI_MAIN_DELTA_WORKER_TOOL_ALLOWLIST and requires
#       tools/<tool>/package.json to be a regular file (else exit 1, reason
#       worker_input_invalid), then runs `npm ci --no-audit --no-fund` and
#       `npx vitest run` in each tool folder, the same commands as the
#       Worker steps of tests-release-and-log-analysis. A failure exits 1
#       (reason worker_tests_failed).
#
# Issue #11094 (lease-holder delta CI fell back to the full suite every time):
#   - A selected `tools/<tool>/test/*.test.ts` path whose <tool> is on
#     CI_MAIN_DELTA_WORKER_TOOL_ALLOWLIST is a Worker test, not
#     selection_invalid: `select` writes worker_tests=true and
#     worker_tools=<comma list> (else false / none) and the delta job runs
#     those vitest suites. Any other path outside tests/ (including a tool
#     not on the allowlist) is still selection_invalid (fail closed).
#   - A selected file of CI_MAIN_DELTA_SHARDED_TESTS leaves the delta list and
#     its owner job (CI_MAIN_DELTA_SHARDED_TEST_JOBS, the ci.yml job that
#     already splits that file) runs instead: `select` writes
#     delta_owner_jobs=,<job>,<job>, (commas at both ends, so ci.yml's
#     contains() matches whole job ids) or `none`. `lint` requires every
#     listed owner job to succeed. MAIN_PUSH_DELTA_SHARDED_FILES_ENABLED=false
#     restores the sharded_test_selected fallback. The three new outputs are
#     written before full_required, which stays last.
#   - Every full-suite decision and every held selection also logs
#     `CI_MAIN_DELTA_SUMMARY outcome=delta|full reason=<token>` to stdout and
#     to GITHUB_STEP_SUMMARY (a failed summary write is ignored).
#
# Env (every one has a default):
#   GH_TOKEN                        job token (actions: read), for `select`.
#   CI_MAIN_DELTA_REPOSITORY        owner/repo (default GITHUB_REPOSITORY).
#   CI_MAIN_DELTA_HEAD_SHA          the pushed commit (default GITHUB_SHA).
#   CI_MAIN_DELTA_BRANCH            default main; the pushed branch on an
#                                   orchestrator/project-* push (issue
#                                   #10927). Validated (no `..`, no leading
#                                   `-`), `/` URL-encoded as %2F in the read.
#   CI_MAIN_DELTA_PR_MODE           "true" for a PR delta final CI (owner
#                                   decision Q12 A): HEAD must be a two-parent
#                                   merge whose second parent is
#                                   CI_MAIN_DELTA_HEAD_SHA (else full_required,
#                                   reason pr_head_mismatch); the base is its
#                                   first parent and no runs are read, so
#                                   read_failed, no_green_base, base_red and
#                                   base_not_ancestor cannot occur. Default
#                                   false (a push run on main, as before).
#   MAIN_PUSH_DELTA_MAX_TEST_FILES  selected test files above which the
#                                   selection is sharded, or the full suite
#                                   runs (default 60, 1-10000).
#   MAIN_PUSH_DELTA_SHARD_MAX_TEST_FILES
#                                   selected test files above which the full
#                                   suite runs instead of shards (default
#                                   240, 1-10000; at or below the cap turns
#                                   sharding off).
#   MAIN_PUSH_DELTA_SHARD_TEST_FILES
#                                   selected test files per shard (default
#                                   30, 1-10000).
#   MAIN_PUSH_DELTA_SHARD_TEST_WEIGHT
#                                   test definitions per shard (issue
#                                   #11601; default 600, 1-100000): `def
#                                   test_` lines of a .py file, `test_*()`
#                                   functions of a .sh file, at least 1 per
#                                   file. A sharded selection needing more
#                                   than CI_MAIN_DELTA_MAX_SHARDS shards of
#                                   this weight runs the full suite.
#   MAIN_PUSH_DELTA_SHARD_WEIGHT_HEADROOM_PCT
#                                   share of the per-shard weight kept free
#                                   for start-up and slow tests (issue
#                                   #11937; default 25, 0-90; invalid falls
#                                   back to 25 with a note). 0 restores the
#                                   issue #11601 weighted shard count; the
#                                   per-leg ceiling still applies.
#   CI_MAIN_DELTA_SHARD_INDEX / CI_MAIN_DELTA_SHARD_COUNT /
#   CI_MAIN_DELTA_SHARD_TESTS_JSON  run-shard inputs (no defaults needed:
#                                   empty or invalid fails the leg).
#   MAIN_PUSH_DELTA_SHARDED_FILES_ENABLED
#                                   default true; only the literal `false`
#                                   makes a selected sharded file run the full
#                                   suite (sharded_test_selected) again
#                                   instead of routing it to its owner job.
#   CI_MAIN_DELTA_ROUTING_SUPPORTED default false; ci.yml's select step sets
#                                   the literal `true`. Anything else keeps the
#                                   selection_invalid (Worker test) and
#                                   sharded_test_selected fallbacks, for a
#                                   ci.yml without the issue #11094 wiring.
#   CI_MAIN_DELTA_WORKER_TOOLS      run-worker-tests input (comma list; empty
#                                   or invalid fails the step).
#   GITHUB_STEP_SUMMARY             job summary for CI_MAIN_DELTA_SUMMARY
#                                   (default /dev/null).
#   CI_MAIN_DELTA_TESTS_FILE        list file (default
#                                   ${RUNNER_TEMP:-/tmp}/ci-main-delta-tests.txt).
#   CI_MAIN_DELTA_TEST_TIMEOUT_SECS run-tests deadline (default 600, 60-1080).
#   CI_MAIN_DELTA_JOB_BUDGET_SECS   job seconds the run-tests deadline may
#                                   reach, counted from job start (default
#                                   840, 300-1080; invalid falls back to 840).
#   CI_MAIN_DELTA_JOB_STARTED_EPOCH optional job start epoch (default empty:
#                                   read the Runner.Worker ancestor's age).
#   GITHUB_OUTPUT                   step outputs (default /dev/null).
#
# Log (stable prefix CI_MAIN_DELTA; one terminal line per subcommand):
#   CI_MAIN_DELTA mode=select|run_tests|run_shard outcome=ok|full_required|fail reason=<token> base=<sha12|none> head=<sha12|none> changed=<n> tests=<n>
#   CI_MAIN_DELTA mode=select outcome=ok reason=selected_sharded base=... head=... changed=<n> tests=<n> shards=<n>
#     (run-shard: `mode=run_shard outcome=fail reason=shard_input_invalid`,
#     `mode=run_shard outcome=fail reason=list_write_failed`,
#     `mode=run_tests outcome=fail reason=shard_timed_out`)
#   CI_MAIN_DELTA mode=output outcome=fail reason=output_write_failed base=... head=... changed=<n> tests=<n>
#     (a failed GITHUB_OUTPUT write; the step exits 1)
#   A held `select` line (outcome=ok) ends with ` worker_tests=<n> owner_jobs=<n>`
#     (issue #11094; after ` shards=<n>` when sharded).
#   CI_MAIN_DELTA mode=run_worker_tests outcome=ok|fail reason=worker_tests_passed|worker_tests_failed|worker_input_invalid base=... head=... changed=<n> tests=<n> [tools=<n>]
#   CI_MAIN_DELTA_SUMMARY outcome=delta|full reason=<token>
#     (issue #11094; also appended to GITHUB_STEP_SUMMARY)
# Notes (not terminal): `mode=select outcome=note reason=cap_invalid_default cap=60`,
#   `mode=select outcome=note reason=shard_cap_invalid_default shard_cap=240`,
#   `mode=select outcome=note reason=shard_files_invalid_default shard_files=30`,
#   `mode=select outcome=note reason=shard_weight_invalid_default shard_weight=600`,
#   `mode=select outcome=note reason=shard_headroom_invalid_default headroom_pct=25` (issue #11937),
#   `mode=select outcome=note reason=shard_weight_over_cap weight=<n> shard_weight=<n> shards_needed=<n> leg_weight=<n>`,
#   `mode=select outcome=note reason=shard_weight weight=<n> shard_weight=<n> shard_weights=<n,n,...> leg_weight=<n> headroom_pct=<n>`
#   (issue #11601; the last one just before a `selected_sharded` line;
#   issue #11937 appended the leg_weight and headroom_pct fields),
#   `mode=select outcome=note reason=shard_balance_failed shards=<n> tests=<n>`
#   (issue #11601; just before a `list_write_failed` full-suite line),
#   `mode=select outcome=note reason=shard_leg_over_weight shards=<n> leg_load=<n> leg_weight=<n>`
#   (issue #11937; one per added leg),
#   `mode=select outcome=note reason=shard_leg_over_cap shards=<n> leg_load=<n> leg_weight=<n>`
#   (issue #11937; just before an `over_cap` full-suite line),
#   `mode=select outcome=note reason=shard_leg_over_weight_kept shards=<n> leg_load=<n> leg_weight=<n>`
#   (issue #11937; no leg can be added and every leg is within
#   MAIN_PUSH_DELTA_SHARD_TEST_WEIGHT, so the balanced layout is kept),
#   `mode=select outcome=note reason=shard_leg_top_over_budget leg=<i> leg_load=<n> top=<n> shard_weight=<n>`
#   (issue #11937; one per final leg whose heaviest file alone is above
#   MAIN_PUSH_DELTA_SHARD_TEST_WEIGHT, so the ceiling left it alone),
#   `mode=select outcome=note reason=read_failed_category category=auth|not_found|other`,
#   `mode=run_tests outcome=note reason=job_budget_invalid_default job_budget=840`,
#   `mode=run_tests outcome=note reason=job_start_invalid`,
#   `mode=run_tests outcome=note reason=job_start_unknown`,
#   `mode=run_tests outcome=start reason=selected script=<n> pytest=<n> shell=<n>`
#   (a shard leg appends ` shard=<i>/<n>`), then always
#   ` job_elapsed=<n|unknown|none> window=<n>` (none: a shard leg),
#   `mode=run_tests outcome=note reason=shard_file_secs path=<file> secs=<n> rc=<n>`
#   (issue #11937; a shard leg only, after each file),
#   `mode=run_tests outcome=note reason=shard_timed_out_file path=<file>`
#   (issue #11937; just before a `shard_timed_out` terminal line),
#   `mode=select outcome=note reason=weight_comment_invalid path=<file>`
#   (issue #12155; a `# ci-delta-weight:` value outside 1..600, once per
#   weighed file of a sharded selection; the raw value is never logged),
#   `mode=run_tests outcome=note reason=shard_file_underweight path=<file> secs=<n> weight=<n>`
#   (issue #12155; a shard leg only, right after a file's `shard_file_secs`
#   note, when the file took over 120 s and more than twice its weight).
#   `mode=run_tests outcome=note reason=shard_xdist_missing`
#   (issue #12259; a shard leg only, once, when pytest-xdist does not import
#   or PYTEST_DISABLE_PLUGIN_AUTOLOAD is set: the leg runs serially),
#   `mode=run_tests outcome=note reason=shard_basetemp_failed`
#   (issue #12259; a shard leg only, once, when the per-leg basetemp could
#   not be created: the leg runs serially).
# Logs hold SHAs, counts, reason tokens and (issue #11937) tests/ paths that
# ci_main_delta_path_ok accepts only.

set -uo pipefail

CI_MAIN_DELTA_SCRIPT_DIR="$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
CI_MAIN_DELTA_WORKFLOW_PATH=".github/workflows/ci.yml"
CI_MAIN_DELTA_SELECTOR="workflow-templates/.claude/hooks/prepush_affected_tests.py"
# Most shard legs one push may start (issue #10316); equal to the
# `max-parallel` of ci.yml's tests-main-delta-shards job
# (tests/test_ci_main_delta.py pins both).
CI_MAIN_DELTA_MAX_SHARDS=8
# Test files ci.yml splits across matrix legs, or across local shards as a
# single module (heal_module, mt_module): one serial run cannot fit them in
# the delta deadline, so selecting one runs the full suite at once instead of
# timing out first (tests/test_ci_poll_test_sharding.py pins the
# orchestrate-poll split). Group-sharded module sets (pc, wg1, wg2, ub) are
# split for their combined time, not per module, and stay runnable here.
CI_MAIN_DELTA_SHARDED_TESTS=(
	"tests/test_orchestrate_poll_process.py"
	"tests/test_workflow_failure_heal.py"
	"tests/test_review_merge_train.py"
)
# Issue #11094: the ci.yml job that already splits each file above, in the
# same order. A selected sharded file runs there instead of the full suite
# (MAIN_PUSH_DELTA_SHARDED_FILES_ENABLED, default true).
# tests/test_ci_main_delta.py pins that each job names its file.
CI_MAIN_DELTA_SHARDED_TEST_JOBS=(
	"orchestrate-poll"
	"tests-heal-plan-and-validation"
	"tests-system-python"
)
# Issue #11094: tool folders whose vitest suites tests-release-and-log-analysis
# runs ("<tool> Worker tests (vitest)", working-directory tools/<tool>). A
# selected tools/<tool>/test/*.test.ts of these runs in tests-main-delta; any
# other tool stays selection_invalid. A different name from the
# CI_MAIN_DELTA_WORKER_TOOLS env input of run-worker-tests on purpose.
CI_MAIN_DELTA_WORKER_TOOL_ALLOWLIST=(
	"claude-pool-broker"
	"alert-relay"
)

# Same list as tests-sync-quick: the tests that pin ci.yml's structure. The
# file only defines functions and the array when sourced (BASH_SOURCE guard).
CI_SYNC_QUICK_WIRING_PATHS=()
# shellcheck source=ci_sync_quick.sh
source "${CI_MAIN_DELTA_SCRIPT_DIR}/ci_sync_quick.sh" >/dev/null 2>&1 || true

CI_MAIN_DELTA_BASE="none"
CI_MAIN_DELTA_HEAD="none"
CI_MAIN_DELTA_CHANGED=0
CI_MAIN_DELTA_TESTS=0
# Issue #11601: set by ci_main_delta_balance_shards.
CI_MAIN_DELTA_BALANCED_TESTS=()
CI_MAIN_DELTA_SHARD_WEIGHTS=""
# Issue #11937: set by ci_main_delta_balance_shards (heaviest file per shard).
CI_MAIN_DELTA_SHARD_TOP_WEIGHTS=""

# A failed write exits the script with 1: the step fails, tests-main-delta
# fails and `lint` rejects the run. Returning success instead would leave the
# job output at its "false" rendering, which `lint` accepts as delta passed.
ci_main_delta_output()
{
	if ! printf '%s=%s\n' "$1" "$2" >> "${GITHUB_OUTPUT:-/dev/null}" 2>/dev/null; then
		echo "CI_MAIN_DELTA mode=output outcome=fail reason=output_write_failed base=${CI_MAIN_DELTA_BASE:0:12} head=${CI_MAIN_DELTA_HEAD:0:12} changed=${CI_MAIN_DELTA_CHANGED} tests=${CI_MAIN_DELTA_TESTS}"
		echo "::error::Could not write the ${1} step output; failing the delta job."
		exit 1
	fi
}

ci_main_delta_log()
{
	local log_mode="$1" log_outcome="$2" log_reason="$3" log_suffix="${4:-}"
	echo "CI_MAIN_DELTA mode=${log_mode} outcome=${log_outcome} reason=${log_reason} base=${CI_MAIN_DELTA_BASE:0:12} head=${CI_MAIN_DELTA_HEAD:0:12} changed=${CI_MAIN_DELTA_CHANGED} tests=${CI_MAIN_DELTA_TESTS}${log_suffix:+ ${log_suffix}}"
}

# `ci_main_delta_full <mode> <reason>`: the selection cannot be trusted, so the
# full suite runs in this run. Exits the step green; `lint` then requires
# every gated job to succeed.
ci_main_delta_full()
{
	ci_main_delta_output full_required true
	ci_main_delta_log "$1" full_required "$2"
	ci_main_delta_summary full "$2"
	echo "::notice::Delta suite not used ($2); the full test suite runs in this run."
	return 0
}

# `ci_main_delta_summary <delta|full> <reason>` (issue #11094): one countable
# line per decision, in the log and in the job summary. Visibility only, so a
# failed summary write is ignored (fail open).
ci_main_delta_summary()
{
	local summary_line="CI_MAIN_DELTA_SUMMARY outcome=$1 reason=$2"
	echo "${summary_line}"
	printf '%s\n' "${summary_line}" 2>/dev/null >> "${GITHUB_STEP_SUMMARY:-/dev/null}" || true
	return 0
}

# `ci_main_delta_worker_tool <path>`: prints <tool> for an allowlisted
# `tools/<tool>/test/<name>.test.ts` path with no `..` segment; else 1.
ci_main_delta_worker_tool()
{
	local candidate="$1" worker_tool_name="" listed
	[[ "${candidate}" =~ ^tools/([A-Za-z0-9_-]+)/test/[A-Za-z0-9_./-]+\.test\.ts$ ]] || return 1
	worker_tool_name="${BASH_REMATCH[1]}"
	[[ "${candidate}" == *..* ]] && return 1
	for listed in "${CI_MAIN_DELTA_WORKER_TOOL_ALLOWLIST[@]}"; do
		if [ "${worker_tool_name}" = "${listed}" ]; then
			printf '%s' "${worker_tool_name}"
			return 0
		fi
	done
	return 1
}

# `ci_main_delta_sharded_job <path>`: prints the owner job of a
# CI_MAIN_DELTA_SHARDED_TESTS entry; 1 for any other path or a missing job.
ci_main_delta_sharded_job()
{
	local candidate="$1" sharded_idx
	for sharded_idx in "${!CI_MAIN_DELTA_SHARDED_TESTS[@]}"; do
		if [ "${candidate}" = "${CI_MAIN_DELTA_SHARDED_TESTS[${sharded_idx}]}" ]; then
			[ -n "${CI_MAIN_DELTA_SHARDED_TEST_JOBS[${sharded_idx}]:-}" ] || return 1
			printf '%s' "${CI_MAIN_DELTA_SHARDED_TEST_JOBS[${sharded_idx}]}"
			return 0
		fi
	done
	return 1
}

ci_main_delta_tests_file()
{
	printf '%s' "${CI_MAIN_DELTA_TESTS_FILE:-${RUNNER_TEMP:-${TMPDIR:-/tmp}}/ci-main-delta-tests.txt}"
}

# A selected path is usable only as a regular file under tests/ with a .py or
# .sh suffix and no `..` segment.
ci_main_delta_path_ok()
{
	local candidate="$1"
	[[ "${candidate}" =~ ^tests/[A-Za-z0-9_./-]+\.(py|sh)$ ]] || return 1
	[[ "${candidate}" == *..* ]] && return 1
	return 0
}

ci_main_delta_is_sharded()
{
	local candidate="$1" listed
	for listed in "${CI_MAIN_DELTA_SHARDED_TESTS[@]}"; do
		[ "${candidate}" = "${listed}" ] && return 0
	done
	return 1
}

# `ci_main_delta_weight_comment <path>` (issue #12155): reads a test file's
# declared cost, one `# ci-delta-weight: <seconds>` line within its first 40
# lines (and its first 64 KiB, so one huge line is never read whole). Only
# head and grep read the file; a symlink or non-regular path is skipped.
# Prints the value and returns 0 when it is 1..600 (no sign, no leading
# zero); prints nothing and returns 1 when there is no such line, 2 when the
# value is anything else. Never logs: callers name only the path.
ci_main_delta_weight_comment()
{
	local comment_path="$1" comment_line="" comment_value=""
	{ [ -f "${comment_path}" ] && [ ! -L "${comment_path}" ]; } || return 1
	comment_line="$(head -c 65536 -- "${comment_path}" 2>/dev/null | head -n 40 2>/dev/null \
		| grep -m1 -E '^#[[:space:]]*ci-delta-weight:' 2>/dev/null || true)"
	[ -n "${comment_line}" ] || return 1
	comment_value="${comment_line#*ci-delta-weight:}"
	comment_value="${comment_value//$'\r'/}"
	comment_value="${comment_value#"${comment_value%%[![:space:]]*}"}"
	comment_value="${comment_value%"${comment_value##*[![:space:]]}"}"
	if [[ "${comment_value}" =~ ^[1-9][0-9]{0,2}$ ]] && [ "$((10#${comment_value}))" -le 600 ]; then
		printf '%s' "$((10#${comment_value}))"
		return 0
	fi
	return 2
}

# `ci_main_delta_test_weight <path>` (issue #11601): prints the test
# definitions in a checked-out test file, at least 1. Counts lines with grep
# only (nothing is imported or executed); a symlink or non-regular path
# weighs 1, so it never follows a link or blocks on a FIFO. Issue #11937: a
# `.py` file adds one per `@pytest.mark.parametrize(` / `@parametrize(`
# line, the smallest extra weight a parametrized test (2+ cases) is sure to
# have. Issue #12155: a valid `# ci-delta-weight: <1..600>` line within the
# first 40 lines (ci_main_delta_weight_comment) raises the weight to that
# value when it is larger; it never lowers it. Stdout stays one number.
ci_main_delta_test_weight()
{
	local candidate="$1" weight_count=0 weight_param_count=0 weight_comment_value=""
	if [ -f "${candidate}" ] && [ ! -L "${candidate}" ]; then
		case "${candidate}" in
			*.py)
				weight_count="$(grep -Ec '^[[:space:]]*(async[[:space:]]+)?def[[:space:]]+test_' -- "${candidate}" 2>/dev/null || true)"
				weight_param_count="$(grep -Ec '^[[:space:]]*@(pytest\.mark\.)?parametrize\(' -- "${candidate}" 2>/dev/null || true)"
				if [[ "${weight_count}" =~ ^[0-9]{1,9}$ ]] && [[ "${weight_param_count}" =~ ^[0-9]{1,9}$ ]]; then
					weight_count=$(( 10#${weight_count} + 10#${weight_param_count} ))
				fi
				;;
			*.sh)
				weight_count="$(grep -Ec '^[[:space:]]*(function[[:space:]]+)?test_[A-Za-z0-9_]*[[:space:]]*\(\)' -- "${candidate}" 2>/dev/null || true)"
				;;
		esac
	fi
	{ [[ "${weight_count}" =~ ^[0-9]{1,9}$ ]] && [ "$((10#${weight_count}))" -ge 1 ]; } || weight_count=1
	# Issue #12155: the larger of the definition count and the declared cost.
	if weight_comment_value="$(ci_main_delta_weight_comment "${candidate}")" \
		&& [[ "${weight_comment_value}" =~ ^[0-9]{1,3}$ ]] \
		&& [ "$((10#${weight_comment_value}))" -gt "$((10#${weight_count}))" ]; then
		weight_count="${weight_comment_value}"
	fi
	printf '%s' "$((10#${weight_count}))"
}

# `ci_main_delta_balance_shards <count> <path>...` (issue #11601): sets
# CI_MAIN_DELTA_BALANCED_TESTS to the paths reordered so that run-shard's
# round robin (position % count == index) gives each leg a similar weight,
# and CI_MAIN_DELTA_SHARD_WEIGHTS to the per-shard weights (comma list).
# Deterministic: weight descending, then path ascending (LC_ALL=C); each
# shard keeps the file count round robin gives it, and each file goes to
# the least-loaded shard with a free slot (lowest index on a tie). Returns 1
# on bad input; the caller then runs the full suite. Issue #11937: also sets
# CI_MAIN_DELTA_SHARD_TOP_WEIGHTS to each shard's heaviest file weight (comma
# list; 0 for an empty shard), its first pick in weight-descending order.
ci_main_delta_balance_shards()
{
	local balance_count="$1" balance_total balance_path balance_weight balance_line
	local balance_i balance_pick balance_max_slots balance_pos
	local -a balance_sorted=() balance_quota=() balance_filled=() balance_load=() balance_slots=() balance_top=()
	shift
	CI_MAIN_DELTA_BALANCED_TESTS=()
	CI_MAIN_DELTA_SHARD_WEIGHTS=""
	CI_MAIN_DELTA_SHARD_TOP_WEIGHTS=""
	balance_total="$#"
	{ [[ "${balance_count}" =~ ^[0-9]$ ]] && [ "${balance_count}" -ge 1 ] && [ "${balance_total}" -ge 1 ]; } || return 1
	mapfile -t balance_sorted < <(
		for balance_path in "$@"; do
			printf '%s\t%s\n' "$(ci_main_delta_test_weight "${balance_path}")" "${balance_path}"
		done | LC_ALL=C sort -t "$(printf '\t')" -k1,1nr -k2,2
	)
	[ "${#balance_sorted[@]}" -eq "${balance_total}" ] || return 1
	balance_max_slots=$(( (balance_total + balance_count - 1) / balance_count ))
	for (( balance_i = 0; balance_i < balance_count; balance_i++ )); do
		balance_quota[balance_i]=$(( balance_total / balance_count + (balance_i < balance_total % balance_count ? 1 : 0) ))
		balance_filled[balance_i]=0
		balance_load[balance_i]=0
		balance_top[balance_i]=0
	done
	for balance_line in "${balance_sorted[@]}"; do
		balance_weight="${balance_line%%$'\t'*}"
		balance_path="${balance_line#*$'\t'}"
		[[ "${balance_weight}" =~ ^[0-9]+$ ]] && [ -n "${balance_path}" ] || return 1
		balance_pick=-1
		for (( balance_i = 0; balance_i < balance_count; balance_i++ )); do
			[ "${balance_filled[balance_i]}" -lt "${balance_quota[balance_i]}" ] || continue
			if [ "${balance_pick}" -lt 0 ] || [ "${balance_load[balance_i]}" -lt "${balance_load[balance_pick]}" ]; then
				balance_pick="${balance_i}"
			fi
		done
		[ "${balance_pick}" -ge 0 ] || return 1
		balance_slots[balance_pick * balance_max_slots + balance_filled[balance_pick]]="${balance_path}"
		[ "${balance_filled[balance_pick]}" -gt 0 ] || balance_top[balance_pick]="${balance_weight}"
		balance_filled[balance_pick]=$(( balance_filled[balance_pick] + 1 ))
		balance_load[balance_pick]=$(( balance_load[balance_pick] + balance_weight ))
	done
	# Position p of the output is slot (p % count, p / count): exactly the
	# file run-shard's round robin hands to leg p % count.
	for (( balance_pos = 0; balance_pos < balance_total; balance_pos++ )); do
		balance_path="${balance_slots[(balance_pos % balance_count) * balance_max_slots + balance_pos / balance_count]:-}"
		[ -n "${balance_path}" ] || return 1
		CI_MAIN_DELTA_BALANCED_TESTS+=("${balance_path}")
	done
	CI_MAIN_DELTA_SHARD_WEIGHTS="$(IFS=','; printf '%s' "${balance_load[*]}")"
	CI_MAIN_DELTA_SHARD_TOP_WEIGHTS="$(IFS=','; printf '%s' "${balance_top[*]}")"
	return 0
}

ci_main_delta_select()
{
	local repo="${CI_MAIN_DELTA_REPOSITORY:-${GITHUB_REPOSITORY:-}}"
	local head_sha="${CI_MAIN_DELTA_HEAD_SHA:-${GITHUB_SHA:-}}"
	local branch="${CI_MAIN_DELTA_BRANCH:-main}"
	local cap="${MAIN_PUSH_DELTA_MAX_TEST_FILES:-60}"
	local shard_cap="${MAIN_PUSH_DELTA_SHARD_MAX_TEST_FILES:-240}"
	local shard_files="${MAIN_PUSH_DELTA_SHARD_TEST_FILES:-30}"
	local shard_count=0 shard_indexes="[]" shard_tests="[]"
	# Issue #11601: test definitions per shard leg.
	local shard_weight="${MAIN_PUSH_DELTA_SHARD_TEST_WEIGHT:-600}"
	# Issue #11937: share of shard_weight kept free for start-up and slow tests.
	local shard_headroom="${MAIN_PUSH_DELTA_SHARD_WEIGHT_HEADROOM_PCT:-25}" leg_weight=0
	local total_weight=0 weight_shards=0 weighted_path select_comment_rc=0
	# Issue #11937: per-leg ceiling check after balancing.
	local leg_over_load=0 leg_index=0 leg_over_within_budget=true
	local -a leg_loads=() leg_tops=()
	local runs="" verdict="" verdict_kind="" base_sha="" work_dir="" local_head="" merge_second="" merge_extra=""
	local changed_file selection_file selected_file list_file selected_path
	# Issue #11094: Worker tests and owner jobs of sharded files.
	local sharded_files_enabled="${MAIN_PUSH_DELTA_SHARDED_FILES_ENABLED:-true}"
	# Capability marker: only a ci.yml whose select step sets it to the
	# literal `true` has the main_delta_worker step, the owner-job `if:` arms
	# and lint's delta_owner_jobs check. PR-delta final CI runs the head
	# branch's ci.yml with the merge ref's script, so an older ci.yml (no
	# marker) keeps the selection_invalid / sharded_test_selected fallbacks
	# instead of dropping tests that it would then run nowhere (fail closed).
	local routing_supported="${CI_MAIN_DELTA_ROUTING_SUPPORTED:-false}"
	local worker_tool="" worker_test_count=0 worker_tools_value="none" owner_job="" owner_jobs_value="none"
	local -a selected=() worker_tools=() owner_jobs=() unsharded_selected=()
	local -A seen=() worker_tool_seen=() owner_job_seen=()

	if ! [[ "${cap}" =~ ^[0-9]{1,5}$ ]] || [ "$((10#${cap}))" -lt 1 ] || [ "$((10#${cap}))" -gt 10000 ]; then
		echo "CI_MAIN_DELTA mode=select outcome=note reason=cap_invalid_default cap=60"
		cap=60
	fi
	cap=$((10#${cap}))
	if ! [[ "${shard_cap}" =~ ^[0-9]{1,5}$ ]] || [ "$((10#${shard_cap}))" -lt 1 ] || [ "$((10#${shard_cap}))" -gt 10000 ]; then
		echo "CI_MAIN_DELTA mode=select outcome=note reason=shard_cap_invalid_default shard_cap=240"
		shard_cap=240
	fi
	shard_cap=$((10#${shard_cap}))
	if ! [[ "${shard_files}" =~ ^[0-9]{1,5}$ ]] || [ "$((10#${shard_files}))" -lt 1 ] || [ "$((10#${shard_files}))" -gt 10000 ]; then
		echo "CI_MAIN_DELTA mode=select outcome=note reason=shard_files_invalid_default shard_files=30"
		shard_files=30
	fi
	shard_files=$((10#${shard_files}))
	if ! [[ "${shard_weight}" =~ ^[0-9]{1,6}$ ]] || [ "$((10#${shard_weight}))" -lt 1 ] || [ "$((10#${shard_weight}))" -gt 100000 ]; then
		echo "CI_MAIN_DELTA mode=select outcome=note reason=shard_weight_invalid_default shard_weight=600"
		shard_weight=600
	fi
	shard_weight=$((10#${shard_weight}))
	if ! [[ "${shard_headroom}" =~ ^[0-9]{1,2}$ ]] || [ "$((10#${shard_headroom}))" -gt 90 ]; then
		echo "CI_MAIN_DELTA mode=select outcome=note reason=shard_headroom_invalid_default headroom_pct=25"
		shard_headroom=25
	fi
	shard_headroom=$((10#${shard_headroom}))
	leg_weight=$(( shard_weight * (100 - shard_headroom) / 100 ))
	[ "${leg_weight}" -ge 1 ] || leg_weight=1
	[[ "${head_sha}" =~ ^[0-9a-f]{40}$ ]] && CI_MAIN_DELTA_HEAD="${head_sha}"
	if ! [[ "${repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || [[ "${repo}" == *..* ]] \
		|| ! [[ "${head_sha}" =~ ^[0-9a-f]{40}$ ]] \
		|| ! [[ "${branch}" =~ ^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$ ]] || [[ "${branch}" == *..* ]]; then
		ci_main_delta_full select invalid_input
		return 0
	fi
	local_head="$(git rev-parse --verify --quiet 'HEAD^{commit}' 2>/dev/null || true)"
	# PR delta final CI (Q12 A): HEAD is the PR's merge ref. Its second parent
	# must be the head this run certifies; its first parent (the base tip) is
	# the base, so the diff is exactly what the PR changes. No runs read.
	local pr_mode="${CI_MAIN_DELTA_PR_MODE:-false}" merge_parents=""
	if [ "${pr_mode}" = "true" ]; then
		merge_parents="$(git rev-list --parents -n 1 "${local_head:-HEAD}" 2>/dev/null || true)"
		read -r _ base_sha merge_second merge_extra <<< "${merge_parents}"
		if ! [[ "${local_head}" =~ ^[0-9a-f]{40}$ ]] || ! [[ "${base_sha:-}" =~ ^[0-9a-f]{40}$ ]] \
			|| [ "${merge_second:-}" != "${head_sha}" ] || [ -n "${merge_extra:-}" ]; then
			ci_main_delta_full select pr_head_mismatch
			return 0
		fi
		CI_MAIN_DELTA_HEAD="${head_sha}"
		CI_MAIN_DELTA_BASE="${base_sha}"
		head_sha="${local_head}"
	elif [ "${local_head}" != "${head_sha}" ]; then
		ci_main_delta_full select head_mismatch
		return 0
	fi

	if [ "${pr_mode}" != "true" ]; then
		# Up to 3 tries, 2s apart, for a transient error; then the full suite.
		# gh's stderr goes to a private file only to name a category on the last
		# failure (a missing `actions: read` must not look like a flaky API).
		local read_attempt=1 read_err_file="" read_category="other"
		# Issue #10927: `orchestrator/project-N` must reach the query string as
		# one value; the branch was validated above, so `/` is the only
		# character that needs encoding.
		local branch_query="${branch//\//%2F}"
		read_err_file="$(mktemp "${TMPDIR:-/tmp}/ci_main_delta_read.XXXXXX" 2>/dev/null || true)"
		until runs="$(gh api "repos/${repo}/actions/workflows/ci.yml/runs?branch=${branch_query}&status=completed&per_page=30" 2>"${read_err_file:-/dev/null}")"; do
			if [ "${read_attempt}" -ge 3 ]; then
				if [ -n "${read_err_file}" ] && grep -Eqi 'HTTP 40[13]|bad credentials|resource not accessible' "${read_err_file}" 2>/dev/null; then
					read_category=auth
				elif [ -n "${read_err_file}" ] && grep -Eqi 'HTTP 404|not found' "${read_err_file}" 2>/dev/null; then
					read_category=not_found
				fi
				[ -z "${read_err_file}" ] || rm -f "${read_err_file}"
				echo "CI_MAIN_DELTA mode=select outcome=note reason=read_failed_category category=${read_category}"
				ci_main_delta_full select read_failed
				return 0
			fi
			read_attempt=$((read_attempt + 1))
			sleep 2
		done
		[ -z "${read_err_file}" ] || rm -f "${read_err_file}"
		verdict="$(printf '%s' "${runs}" | jq -r --arg branch "${branch}" --arg path "${CI_MAIN_DELTA_WORKFLOW_PATH}" '
			if (type == "object" and (.workflow_runs | type) == "array") then
				[.workflow_runs[] | select(type == "object")
					| select((.event // "") | IN("push", "schedule"))
					| select((.head_branch // "") == $branch)
					| select(((.path // "") | tostring | split("@") | .[0]) == $path)
					| select((.status // "") == "completed")
					| select((.head_sha // "") | tostring | test("^[0-9a-f]{40}$"))
					| select((.conclusion // "") | IN("cancelled", "skipped") | not)]
				| sort_by([(.updated_at // .created_at // ""), (.created_at // "")]) as $done
				| ([$done[] | select((.conclusion // "") | IN("success", "neutral", "") | not)] | last) as $red
				| if ($done | length) == 0 then "none"
				  elif $red != null and ([$done[] | select((.conclusion // "") == "success"
				      and ((if ((.run_attempt // 1) | type == "number" and . <= 1) then (.run_started_at // .created_at // "") else (.created_at // "") end) >= ($red.updated_at // $red.created_at // "")))] | length) == 0
				  then "red \($red.head_sha)"
				  elif ($done | last | .conclusion // "") == "success" then "green \($done | last | .head_sha)"
				  else "red \($done | last | .head_sha)" end
			else "invalid" end' 2>/dev/null | tail -n1)"
		verdict_kind="${verdict%% *}"
		case "${verdict_kind}" in
			green) ;;
			red)
				ci_main_delta_full select base_red
				return 0
				;;
			none)
				ci_main_delta_full select no_green_base
				return 0
				;;
			*)
				ci_main_delta_full select invalid_response
				return 0
				;;
		esac
		base_sha="${verdict#* }"
		if ! [[ "${base_sha}" =~ ^[0-9a-f]{40}$ ]]; then
			ci_main_delta_full select invalid_response
			return 0
		fi
		CI_MAIN_DELTA_BASE="${base_sha}"
		if ! git merge-base --is-ancestor "${base_sha}" "${head_sha}" >/dev/null 2>&1; then
			ci_main_delta_full select base_not_ancestor
			return 0
		fi
	fi

	work_dir="$(mktemp -d "${TMPDIR:-/tmp}/ci_main_delta.XXXXXX" 2>/dev/null || true)"
	if [ -z "${work_dir}" ] || [ ! -d "${work_dir}" ]; then
		ci_main_delta_full select diff_failed
		return 0
	fi
	changed_file="${work_dir}/changed.txt"
	selection_file="${work_dir}/selection.json"
	selected_file="${work_dir}/selected.txt"
	if ! git diff --name-status -M "${base_sha}" "${head_sha}" > "${changed_file}" 2>/dev/null; then
		rm -rf "${work_dir}"
		ci_main_delta_full select diff_failed
		return 0
	fi
	CI_MAIN_DELTA_CHANGED="$(grep -c . "${changed_file}" 2>/dev/null || true)"
	[[ "${CI_MAIN_DELTA_CHANGED}" =~ ^[0-9]+$ ]] || CI_MAIN_DELTA_CHANGED=0

	if [ "${CI_MAIN_DELTA_CHANGED}" -gt 0 ]; then
		if [ ! -f "${CI_MAIN_DELTA_SELECTOR}" ] \
			|| ! PYTHONDONTWRITEBYTECODE=1 python3 "${CI_MAIN_DELTA_SELECTOR}" select --repo-root . \
				--changed-files-file "${changed_file}" --out "${selection_file}" >/dev/null 2>&1 \
			|| ! jq -e 'type == "object"' "${selection_file}" >/dev/null 2>&1; then
			rm -rf "${work_dir}"
			ci_main_delta_full select selector_failed
			return 0
		fi
		# One path per line, or the single word `invalid` for any malformed
		# entry (not a list, not an object, a path that is not a string).
		if ! jq -r '
			.affected_tests as $a
			| if ($a | type) != "array" then "invalid"
			  elif any($a[]; (type != "object") or ((.path | type) != "string") or ((.path | test("[\\n\\r]")))) then "invalid"
			  else $a[] | .path end' "${selection_file}" > "${selected_file}" 2>/dev/null; then
			rm -rf "${work_dir}"
			ci_main_delta_full select selector_failed
			return 0
		fi
		if grep -qx "invalid" "${selected_file}"; then
			rm -rf "${work_dir}"
			ci_main_delta_full select selection_invalid
			return 0
		fi
		while IFS= read -r selected_path; do
			[ -n "${selected_path}" ] || continue
			if ! ci_main_delta_path_ok "${selected_path}"; then
				# Issue #11094: an allowlisted Worker vitest file runs in this
				# job (run-worker-tests); anything else stays fail closed.
				if [ "${routing_supported}" != "true" ] || ! worker_tool="$(ci_main_delta_worker_tool "${selected_path}")"; then
					rm -rf "${work_dir}"
					ci_main_delta_full select selection_invalid
					return 0
				fi
				[ -f "${selected_path}" ] && [ ! -L "${selected_path}" ] || continue
				[ -z "${seen[${selected_path}]:-}" ] || continue
				seen["${selected_path}"]=1
				worker_test_count=$((worker_test_count + 1))
				[ -z "${worker_tool_seen[${worker_tool}]:-}" ] || continue
				worker_tool_seen["${worker_tool}"]=1
				worker_tools+=("${worker_tool}")
				continue
			fi
			# A test the range deleted no longer exists: nothing to run.
			[ -f "${selected_path}" ] && [ ! -L "${selected_path}" ] || continue
			[ -z "${seen[${selected_path}]:-}" ] || continue
			seen["${selected_path}"]=1
			selected+=("${selected_path}")
		done < "${selected_file}"
	fi
	rm -rf "${work_dir}"
	# Issue #11094: a sharded file leaves the list and its owner job runs it,
	# split the way the full suite splits it. Switched off (literal `false`)
	# the file stays and the sharded_test_selected check below applies.
	if [ "${sharded_files_enabled}" != "false" ] && [ "${routing_supported}" = "true" ]; then
		unsharded_selected=()
		for selected_path in "${selected[@]}"; do
			if owner_job="$(ci_main_delta_sharded_job "${selected_path}")"; then
				if [ -z "${owner_job_seen[${owner_job}]:-}" ]; then
					owner_job_seen["${owner_job}"]=1
					owner_jobs+=("${owner_job}")
				fi
				continue
			fi
			unsharded_selected+=("${selected_path}")
		done
		selected=("${unsharded_selected[@]}")
	fi
	CI_MAIN_DELTA_TESTS="${#selected[@]}"
	if [ "${CI_MAIN_DELTA_TESTS}" -gt "${cap}" ]; then
		# Issue #10316: between the cap and the shard upper bound the
		# selection runs as shards; above it (or with sharding off, an upper
		# bound at or below the cap) the full suite runs as before.
		if [ "${shard_cap}" -le "${cap}" ] || [ "${CI_MAIN_DELTA_TESTS}" -gt "${shard_cap}" ]; then
			ci_main_delta_full select over_cap
			return 0
		fi
		shard_count=$(( (CI_MAIN_DELTA_TESTS + shard_files - 1) / shard_files ))
		[ "${shard_count}" -ge 2 ] || shard_count=2
		[ "${shard_count}" -le "${CI_MAIN_DELTA_MAX_SHARDS}" ] || shard_count="${CI_MAIN_DELTA_MAX_SHARDS}"
	fi
	for selected_path in "${selected[@]}"; do
		if ci_main_delta_is_sharded "${selected_path}"; then
			ci_main_delta_full select sharded_test_selected
			return 0
		fi
	done
	if [ "${#CI_SYNC_QUICK_WIRING_PATHS[@]}" -eq 0 ]; then
		ci_main_delta_full select wiring_list_missing
		return 0
	fi
	for selected_path in "${CI_SYNC_QUICK_WIRING_PATHS[@]}"; do
		case "${selected_path}" in
			tests/test_*.py) ;;
			*) continue ;;
		esac
		[ -f "${selected_path}" ] && [ -z "${seen[${selected_path}]:-}" ] || continue
		seen["${selected_path}"]=1
		selected+=("${selected_path}")
	done
	# Issue #11601: a shard leg's run time follows its test definitions, not
	# its file count. The weighted count can only raise shard_count; above
	# CI_MAIN_DELTA_MAX_SHARDS the full suite runs, because a shard cannot
	# fall back to it after a timeout.
	# Issue #11937: divide by leg_weight, not shard_weight. A leg also spends
	# its 600 s on python/pytest start-up and collection and on
	# subprocess-heavy tests that a definition count under-reports, so
	# MAIN_PUSH_DELTA_SHARD_WEIGHT_HEADROOM_PCT (default 25) of the budget
	# stays free. Headroom 0 gives back the issue #11601 weighted count; the
	# per-leg ceiling after balancing still applies.
	if [ "${shard_count}" -gt 0 ]; then
		for weighted_path in "${selected[@]}"; do
			total_weight=$(( total_weight + $(ci_main_delta_test_weight "${weighted_path}") ))
			# Issue #12155: each selected file is weighed once here, so an
			# invalid `# ci-delta-weight:` value is noted once (path only).
			select_comment_rc=0
			ci_main_delta_weight_comment "${weighted_path}" >/dev/null || select_comment_rc=$?
			if [ "${select_comment_rc}" -eq 2 ] && ci_main_delta_path_ok "${weighted_path}"; then
				echo "CI_MAIN_DELTA mode=select outcome=note reason=weight_comment_invalid path=${weighted_path}"
			fi
		done
		weight_shards=$(( (total_weight + leg_weight - 1) / leg_weight ))
		if [ "${weight_shards}" -gt "${CI_MAIN_DELTA_MAX_SHARDS}" ]; then
			echo "CI_MAIN_DELTA mode=select outcome=note reason=shard_weight_over_cap weight=${total_weight} shard_weight=${shard_weight} shards_needed=${weight_shards} leg_weight=${leg_weight}"
			ci_main_delta_full select over_cap
			return 0
		fi
		[ "${weight_shards}" -le "${shard_count}" ] || shard_count="${weight_shards}"
	fi
	list_file="$(ci_main_delta_tests_file)"
	if ! { [ "${#selected[@]}" -eq 0 ] || printf '%s\n' "${selected[@]}"; } > "${list_file}" 2>/dev/null; then
		ci_main_delta_full select list_write_failed
		return 0
	fi
	if [ "${shard_count}" -gt 0 ]; then
		# Issue #11601: shard_tests carries the weight-balanced order; the
		# list file above keeps the selection order.
		# A balancer failure keeps the existing list_write_failed terminal
		# reason (no new terminal reason); the note before it names the cause.
		# Issue #11937: leg_weight is also a per-leg ceiling. While a balanced
		# leg whose files each fit leg_weight is still above it, add a leg and
		# balance again. When no leg can be added (CI_MAIN_DELTA_MAX_SHARDS,
		# or one leg per file), keep the layout if every such leg is within
		# shard_weight (the budget before headroom: the headroom is spent,
		# not exceeded); otherwise the full suite runs (over_cap). Without
		# that, a leg whose top file is just under leg_weight plus the filler
		# its round-robin quota forces on it would go to the full suite while
		# a leg with a heavier top file stays sharded. A leg whose heaviest
		# file is above leg_weight but within shard_weight is checked too once
		# its load is above shard_weight (a leg is added; at the limit the full
		# suite runs), so filler stacked on such a file is bounded. Only a leg
		# whose heaviest file alone is above shard_weight keeps the #11601
		# known limit (files are never split).
		while :; do
			if ! ci_main_delta_balance_shards "${shard_count}" "${selected[@]}" \
				|| [ "${#CI_MAIN_DELTA_BALANCED_TESTS[@]}" -ne "${#selected[@]}" ]; then
				echo "CI_MAIN_DELTA mode=select outcome=note reason=shard_balance_failed shards=${shard_count} tests=${#selected[@]}"
				ci_main_delta_full select list_write_failed
				return 0
			fi
			leg_over_load=0
			leg_over_within_budget=true
			IFS=',' read -r -a leg_loads <<< "${CI_MAIN_DELTA_SHARD_WEIGHTS}"
			IFS=',' read -r -a leg_tops <<< "${CI_MAIN_DELTA_SHARD_TOP_WEIGHTS}"
			for (( leg_index = 0; leg_index < ${#leg_loads[@]}; leg_index++ )); do
				# A leg whose top file is above leg_weight but within
				# shard_weight counts once its load is above shard_weight.
				if [ "${leg_loads[leg_index]}" -gt "${leg_weight}" ] \
					&& { [ "${leg_tops[leg_index]:-0}" -le "${leg_weight}" ] \
						|| { [ "${leg_loads[leg_index]}" -gt "${shard_weight}" ] && [ "${leg_tops[leg_index]:-0}" -le "${shard_weight}" ]; }; } \
					&& [ "${leg_loads[leg_index]}" -gt "${leg_over_load}" ]; then
					leg_over_load="${leg_loads[leg_index]}"
				fi
			done
			[ "${leg_over_load}" -gt 0 ] || break
			# leg_over_load is the heaviest over-weight leg, so one test covers all.
			[ "${leg_over_load}" -le "${shard_weight}" ] || leg_over_within_budget=false
			if [ "${shard_count}" -ge "${CI_MAIN_DELTA_MAX_SHARDS}" ] || [ "${shard_count}" -ge "${#selected[@]}" ]; then
				if [ "${leg_over_within_budget}" = "true" ]; then
					echo "CI_MAIN_DELTA mode=select outcome=note reason=shard_leg_over_weight_kept shards=${shard_count} leg_load=${leg_over_load} leg_weight=${leg_weight}"
					break
				fi
				echo "CI_MAIN_DELTA mode=select outcome=note reason=shard_leg_over_cap shards=${shard_count} leg_load=${leg_over_load} leg_weight=${leg_weight}"
				ci_main_delta_full select over_cap
				return 0
			fi
			echo "CI_MAIN_DELTA mode=select outcome=note reason=shard_leg_over_weight shards=${shard_count} leg_load=${leg_over_load} leg_weight=${leg_weight}"
			shard_count=$(( shard_count + 1 ))
		done
		# Reviewer hardening: name each final leg the ceiling left alone because
		# its heaviest file alone is above shard_weight (files are never split).
		for (( leg_index = 0; leg_index < ${#leg_loads[@]}; leg_index++ )); do
			[ "${leg_tops[leg_index]:-0}" -gt "${shard_weight}" ] || continue
			echo "CI_MAIN_DELTA mode=select outcome=note reason=shard_leg_top_over_budget leg=${leg_index} leg_load=${leg_loads[leg_index]} top=${leg_tops[leg_index]} shard_weight=${shard_weight}"
		done
		if ! shard_tests="$(jq -nc '$ARGS.positional' --args "${CI_MAIN_DELTA_BALANCED_TESTS[@]}" 2>/dev/null)" \
			|| ! shard_indexes="$(jq -nc --argjson n "${shard_count}" '[range(0; $n)]' 2>/dev/null)" \
			|| [ -z "${shard_tests}" ] || [ -z "${shard_indexes}" ]; then
			ci_main_delta_full select list_write_failed
			return 0
		fi
	fi
	if [ "${#worker_tools[@]}" -gt 0 ]; then
		worker_tools_value="$(IFS=','; printf '%s' "${worker_tools[*]}")"
	fi
	if [ "${#owner_jobs[@]}" -gt 0 ]; then
		owner_jobs_value=",$(IFS=','; printf '%s' "${owner_jobs[*]}"),"
	fi
	ci_main_delta_output shard_count "${shard_count}"
	ci_main_delta_output shard_indexes "${shard_indexes}"
	ci_main_delta_output shard_tests "${shard_tests}"
	ci_main_delta_output worker_tests "$([ "${#worker_tools[@]}" -gt 0 ] && echo true || echo false)"
	ci_main_delta_output worker_tools "${worker_tools_value}"
	ci_main_delta_output delta_owner_jobs "${owner_jobs_value}"
	ci_main_delta_output full_required false
	local select_suffix="worker_tests=${worker_test_count} owner_jobs=${#owner_jobs[@]}" select_reason="selected"
	if [ "${shard_count}" -gt 0 ]; then
		select_reason="selected_sharded"
		echo "CI_MAIN_DELTA mode=select outcome=note reason=shard_weight weight=${total_weight} shard_weight=${shard_weight} shard_weights=${CI_MAIN_DELTA_SHARD_WEIGHTS:-none} leg_weight=${leg_weight} headroom_pct=${shard_headroom}"
		ci_main_delta_log select ok selected_sharded "shards=${shard_count} ${select_suffix}"
		echo "::notice::Delta selection of ${CI_MAIN_DELTA_TESTS} test files runs as ${shard_count} shards."
	elif [ "${CI_MAIN_DELTA_CHANGED}" -eq 0 ]; then
		select_reason="no_changes"
		ci_main_delta_log select ok no_changes "${select_suffix}"
	else
		ci_main_delta_log select ok selected "${select_suffix}"
	fi
	if [ "${#owner_jobs[@]}" -gt 0 ]; then
		echo "::notice::Delta selection routes its sharded test files to ${owner_jobs[*]} (the jobs that already split them)."
	fi
	ci_main_delta_summary delta "${select_reason}"
	return 0
}

# `ci_main_delta_ci_runs_as_script <path>`: 0 when ci.yml runs the file as
# `python3 <path>` (a unittest main or a plain script), so it runs the same way.
ci_main_delta_ci_runs_as_script()
{
	grep -Eq "python3 $(printf '%s' "$1" | sed 's/[.[\*^$()+?{|]/\\&/g')([[:space:]]|\$)" "${CI_MAIN_DELTA_WORKFLOW_PATH}" 2>/dev/null
}

# `ci_main_delta_unittest_main_only <path>` (issue #12259): 0 when a test
# file's only `if __name__ == "__main__":` block holds nothing but
# `unittest.main()` (comments and blank lines aside), no module-level code
# follows it, and the file defines no `load_tests` (pytest ignores that
# protocol and would collect a different set). Then pytest collects the same
# TestCases `python3 <file>` runs. Anything else (arguments to main, another
# statement, two blocks) returns 1 and the file keeps running as a script.
# Reads the text with grep and awk only; nothing from the file is executed.
ci_main_delta_unittest_main_only()
{
	local main_only_path="$1"
	{ [ -f "${main_only_path}" ] && [ ! -L "${main_only_path}" ]; } || return 1
	[[ "$(basename -- "${main_only_path}")" == test_*.py ]] || return 1
	if grep -Eq '^def[[:space:]]+load_tests[[:space:]]*\(' -- "${main_only_path}" 2>/dev/null; then
		return 1
	fi
	LC_ALL=C awk '
		BEGIN { guards = 0; in_block = 0; body = 0; bad = 0 }
		{ sub(/\r$/, "") }
		/^if[[:space:]]+__name__[[:space:]]*==[[:space:]]*["\047]__main__["\047][[:space:]]*:[[:space:]]*(#.*)?$/ { guards++; in_block = 1; next }
		in_block == 0 { next }
		/^[[:space:]]*$/ { next }
		/^[[:space:]]*#/ { next }
		/^[^[:space:]]/ { bad = 1; next }
		/^[[:space:]]+unittest\.main\(\)[[:space:]]*(#.*)?$/ { body++; next }
		{ bad = 1 }
		END { exit ((guards == 1 && body == 1 && bad == 0) ? 0 : 1) }
	' < "${main_only_path}" 2>/dev/null
}

# `ci_main_delta_shard_xdist_ready` (issue #12259): 0 when a shard leg can
# pass `-n 4` to pytest: plugin autoload is on and pytest-xdist imports.
# Run once per leg, outside the test deadline.
ci_main_delta_shard_xdist_ready()
{
	[ -z "${PYTEST_DISABLE_PLUGIN_AUTOLOAD:-}" ] || return 1
	PYTHONDONTWRITEBYTECODE=1 python3 -c 'import xdist' >/dev/null 2>&1
}

# `ci_main_delta_shard_xdist_cleanup <dir>` (issue #12259): removes the
# per-leg basetemp ci_main_delta_run_tests created with mktemp. Only a path
# of that exact shape is ever removed; anything else is left alone.
ci_main_delta_shard_xdist_cleanup()
{
	local cleanup_dir="${1:-}"
	[ -n "${cleanup_dir}" ] || return 0
	[[ "${cleanup_dir}" =~ ^/tmp/md[A-Za-z0-9]{6}$ ]] || return 0
	[ -d "${cleanup_dir}" ] && [ ! -L "${cleanup_dir}" ] || return 0
	rm -rf -- "${cleanup_dir}" 2>/dev/null || true
	return 0
}

# `ci_main_delta_timed <deadline epoch> <command...>`: runs the command with
# the time left; returns 124 when none is left or the command timed out.
ci_main_delta_timed()
{
	local deadline="$1" remaining
	shift
	remaining=$(( deadline - $(date -u +%s) ))
	[ "${remaining}" -gt 0 ] || return 124
	PYTHONDONTWRITEBYTECODE=1 timeout "${remaining}s" "$@"
}

# `ci_main_delta_job_budget_secs`: sets CI_MAIN_DELTA_JOB_BUDGET_EFFECTIVE
# from CI_MAIN_DELTA_JOB_BUDGET_SECS (default 840 = 14 minutes, one under
# budget-watch's 15-minute warning for the 20-minute job; 300-1080).
ci_main_delta_job_budget_secs()
{
	local budget_raw="${CI_MAIN_DELTA_JOB_BUDGET_SECS:-}"
	CI_MAIN_DELTA_JOB_BUDGET_EFFECTIVE=840
	[ -n "${budget_raw}" ] || return 0
	if [[ "${budget_raw}" =~ ^[0-9]{3,4}$ ]] && [ "$((10#${budget_raw}))" -ge 300 ] && [ "$((10#${budget_raw}))" -le 1080 ]; then
		CI_MAIN_DELTA_JOB_BUDGET_EFFECTIVE=$((10#${budget_raw}))
	else
		echo "CI_MAIN_DELTA mode=run_tests outcome=note reason=job_budget_invalid_default job_budget=840"
	fi
	return 0
}

# `ci_main_delta_job_elapsed_secs`: sets CI_MAIN_DELTA_JOB_ELAPSED to the
# seconds the job has run, or `unknown`; never fails. First source wins:
# CI_MAIN_DELTA_JOB_STARTED_EPOCH (0..21600 s ago), then the `etimes` of the
# `Runner.Worker` ancestor (the runner starts it once per job, before "Set up
# job"). `ps` is looked up on PATH; its output is only compared or parsed as
# digits, never executed or logged.
ci_main_delta_job_elapsed_secs()
{
	local started_raw="${CI_MAIN_DELTA_JOB_STARTED_EPOCH:-}" now_epoch probe_pid probe_comm probe_etimes probe_depth=0
	CI_MAIN_DELTA_JOB_ELAPSED="unknown"
	now_epoch="$(date -u +%s)"
	if [ -n "${started_raw}" ]; then
		if [[ "${started_raw}" =~ ^[0-9]{1,12}$ ]] && [ $(( now_epoch - 10#${started_raw} )) -ge 0 ] \
			&& [ $(( now_epoch - 10#${started_raw} )) -le 21600 ]; then
			CI_MAIN_DELTA_JOB_ELAPSED=$(( now_epoch - 10#${started_raw} ))
			return 0
		fi
		echo "CI_MAIN_DELTA mode=run_tests outcome=note reason=job_start_invalid"
	fi
	probe_pid="$$"
	while [ "${probe_depth}" -lt 32 ]; do
		probe_comm="$(ps -o comm= -p "${probe_pid}" 2>/dev/null)" || return 0
		probe_comm="${probe_comm//[[:space:]]/}"
		if [ "${probe_comm}" = "Runner.Worker" ]; then
			probe_etimes="$(ps -o etimes= -p "${probe_pid}" 2>/dev/null)" || return 0
			probe_etimes="${probe_etimes//[[:space:]]/}"
			if [[ "${probe_etimes}" =~ ^[0-9]{1,6}$ ]] && [ "$((10#${probe_etimes}))" -le 21600 ]; then
				CI_MAIN_DELTA_JOB_ELAPSED=$((10#${probe_etimes}))
			fi
			return 0
		fi
		probe_pid="$(ps -o ppid= -p "${probe_pid}" 2>/dev/null)" || return 0
		probe_pid="${probe_pid//[[:space:]]/}"
		{ [[ "${probe_pid}" =~ ^[0-9]{1,10}$ ]] && [ "$((10#${probe_pid}))" -gt 1 ]; } || return 0
		probe_depth=$((probe_depth + 1))
	done
	return 0
}

# `ci_main_delta_shard_file_note <path> <start epoch> <rc>` (issue #11937):
# one `shard_file_secs` note per file a shard leg ran; only a path that
# ci_main_delta_path_ok accepts reaches the log. Issue #12155: a file that
# took over 120 s and more than twice its weight also gets a
# `shard_file_underweight` note (fixed thresholds, not settings), so the next
# under-weighed file shows up before it times out a leg.
ci_main_delta_shard_file_note()
{
	local note_path="$1" note_started="$2" note_rc="$3" note_secs note_weight
	ci_main_delta_path_ok "${note_path}" || return 0
	note_secs=$(( $(date -u +%s) - note_started ))
	[ "${note_secs}" -ge 0 ] || note_secs=0
	echo "CI_MAIN_DELTA mode=run_tests outcome=note reason=shard_file_secs path=${note_path} secs=${note_secs} rc=${note_rc}"
	if [ "${note_secs}" -gt 120 ]; then
		note_weight="$(ci_main_delta_test_weight "${note_path}")"
		[[ "${note_weight}" =~ ^[0-9]{1,9}$ ]] || note_weight=1
		if [ "${note_secs}" -gt $(( 2 * 10#${note_weight} )) ]; then
			echo "CI_MAIN_DELTA mode=run_tests outcome=note reason=shard_file_underweight path=${note_path} secs=${note_secs} weight=$((10#${note_weight}))"
		fi
	fi
	return 0
}

# `ci_main_delta_run_tests [<index>/<count>]`: with the shard label (from
# run-shard only) a timeout fails the leg and no step output is written,
# because a shard job cannot start the full suite (issue #10316).
ci_main_delta_run_tests()
{
	local shard_label="${1:-}"
	local list_file listed_path deadline limit rc=0 step_rc=0 timed_out=false
	local test_window job_elapsed_label="none"
	# Issue #11937: the shard-leg file whose call returned 124, and the last
	# file whose call started (named instead when the deadline passed before
	# the next call could start).
	local shard_timed_out_path="" shard_file_started=0 shard_last_path=""
	# Issue #12259: four pytest-xdist workers per file on a shard leg.
	local shard_xdist=false shard_xdist_basetemp=""
	local -a script_tests=() pytest_tests=() shell_tests=() shard_pytest_extra=()
	local -A seen=() shard_from_script=()
	CI_MAIN_DELTA_HEAD="${CI_MAIN_DELTA_HEAD_SHA:-${GITHUB_SHA:-none}}"
	[[ "${CI_MAIN_DELTA_HEAD}" =~ ^[0-9a-f]{40}$ ]] || CI_MAIN_DELTA_HEAD="none"
	list_file="$(ci_main_delta_tests_file)"
	if [ ! -f "${list_file}" ]; then
		ci_main_delta_log run_tests fail list_missing
		return 1
	fi
	# Issue #12798: follow-class `.claude` live copies (commands/ and docs/
	# `.md` files not in claude_template_divergence.json) follow their template
	# after the merge, so a selected parity test would see their pending sync.
	# Prepare only that class in this job's own checkout, with no history
	# (CLAUDE_LIVE_PREPARE_SCOPE=follow); hook and settings drift still fails.
	# A failed preparation leaves the checkout as it is (the test decides).
	if grep -Fxq 'tests/test_claude_template_live_parity.py' "${list_file}" 2>/dev/null \
		&& [ -f scripts/ci_prepare_template_live_copies.sh ] && [ ! -L scripts/ci_prepare_template_live_copies.sh ]; then
		if CLAUDE_LIVE_PREPARE_SCOPE=follow PYTHONDONTWRITEBYTECODE=1 bash scripts/ci_prepare_template_live_copies.sh; then
			echo "CI_MAIN_DELTA mode=run_tests outcome=note reason=claude_follow_prepared"
		else
			echo "CI_MAIN_DELTA mode=run_tests outcome=note reason=claude_follow_prepare_failed"
		fi
	fi
	# Issue #12259: shard legs only. Without xdist, or without a basetemp,
	# the leg runs exactly as before after one note.
	if [ -n "${shard_label}" ]; then
		if ! ci_main_delta_shard_xdist_ready; then
			echo "CI_MAIN_DELTA mode=run_tests outcome=note reason=shard_xdist_missing"
		elif shard_xdist_basetemp="$(mktemp -d /tmp/mdXXXXXX 2>/dev/null)" \
			&& [[ "${shard_xdist_basetemp}" =~ ^/tmp/md[A-Za-z0-9]{6}$ ]] && [ -d "${shard_xdist_basetemp}" ]; then
			shard_xdist=true
			shard_pytest_extra=(-n 4 "--basetemp=${shard_xdist_basetemp}")
		else
			shard_xdist_basetemp=""
			echo "CI_MAIN_DELTA mode=run_tests outcome=note reason=shard_basetemp_failed"
		fi
	fi
	while IFS= read -r listed_path || [ -n "${listed_path}" ]; do
		[ -n "${listed_path}" ] || continue
		if ! ci_main_delta_path_ok "${listed_path}"; then
			ci_main_delta_shard_xdist_cleanup "${shard_xdist_basetemp}"
			ci_main_delta_log run_tests fail list_invalid
			return 1
		fi
		[ -f "${listed_path}" ] && [ ! -L "${listed_path}" ] && [ -z "${seen[${listed_path}]:-}" ] || continue
		seen["${listed_path}"]=1
		case "${listed_path}" in
			*.py)
				if ci_main_delta_ci_runs_as_script "${listed_path}"; then
					if [ "${shard_xdist}" = "true" ] && ci_main_delta_unittest_main_only "${listed_path}"; then
						pytest_tests+=("${listed_path}")
						shard_from_script["${listed_path}"]=1
					else
						script_tests+=("${listed_path}")
					fi
				elif [[ "$(basename -- "${listed_path}")" == test_*.py ]]; then
					pytest_tests+=("${listed_path}")
				fi
				;;
			*.sh)
				if [[ "$(basename -- "${listed_path}")" == test_*.sh ]] || grep -Fq "bash ${listed_path}" "${CI_MAIN_DELTA_WORKFLOW_PATH}" 2>/dev/null; then
					shell_tests+=("${listed_path}")
				fi
				;;
		esac
	done < "${list_file}"
	CI_MAIN_DELTA_TESTS=$(( ${#script_tests[@]} + ${#pytest_tests[@]} + ${#shell_tests[@]} ))
	limit="${CI_MAIN_DELTA_TEST_TIMEOUT_SECS:-600}"
	{ [[ "${limit}" =~ ^[0-9]{2,4}$ ]] && [ "$((10#${limit}))" -ge 60 ] && [ "$((10#${limit}))" -le 1080 ]; } || limit=600
	test_window=$((10#${limit}))
	# Issue #10737: count the job's elapsed time (checkout can take 5+
	# minutes) so the fallback ends the job under budget-watch's warning. A
	# shard leg keeps the per-step deadline: its timeout fails the leg
	# instead of falling back to the full suite.
	if [ -z "${shard_label}" ]; then
		ci_main_delta_job_budget_secs
		ci_main_delta_job_elapsed_secs
		job_elapsed_label="${CI_MAIN_DELTA_JOB_ELAPSED}"
		if [ "${CI_MAIN_DELTA_JOB_ELAPSED}" = "unknown" ]; then
			echo "CI_MAIN_DELTA mode=run_tests outcome=note reason=job_start_unknown"
		elif [ $(( CI_MAIN_DELTA_JOB_BUDGET_EFFECTIVE - CI_MAIN_DELTA_JOB_ELAPSED )) -lt "${test_window}" ]; then
			test_window=$(( CI_MAIN_DELTA_JOB_BUDGET_EFFECTIVE - CI_MAIN_DELTA_JOB_ELAPSED ))
		fi
	fi
	# A window of 0 or less makes ci_main_delta_timed return 124 before any
	# command starts: the existing tests_timed_out fallback.
	deadline=$(( $(date -u +%s) + test_window ))
	echo "CI_MAIN_DELTA mode=run_tests outcome=start reason=selected script=${#script_tests[@]} pytest=${#pytest_tests[@]} shell=${#shell_tests[@]}${shard_label:+ shard=${shard_label}} job_elapsed=${job_elapsed_label} window=$(( test_window > 0 ? test_window : 0 ))"

	for listed_path in "${script_tests[@]}"; do
		shard_file_started="$(date -u +%s)"
		if [ -n "${shard_label}" ] && [ "${shard_file_started}" -ge "${deadline}" ]; then
			timed_out=true; shard_timed_out_path="${shard_last_path}"; break
		fi
		shard_last_path="${listed_path}"
		ci_main_delta_timed "${deadline}" python3 "${listed_path}"
		step_rc=$?
		[ -z "${shard_label}" ] || ci_main_delta_shard_file_note "${listed_path}" "${shard_file_started}" "${step_rc}"
		[ "${step_rc}" -eq 124 ] && { timed_out=true; shard_timed_out_path="${listed_path}"; break; }
		[ "${step_rc}" -eq 0 ] || rc=1
	done
	if [ "${timed_out}" != "true" ] && [ "${#pytest_tests[@]}" -gt 0 ]; then
		if [ -n "${shard_label}" ]; then
			# Issue #11937: one pytest call per file on a shard leg, under the
			# same deadline, so a timeout names the file that was running.
			for listed_path in "${pytest_tests[@]}"; do
				shard_file_started="$(date -u +%s)"
				if [ "${shard_file_started}" -ge "${deadline}" ]; then
					timed_out=true; shard_timed_out_path="${shard_last_path}"; break
				fi
				shard_last_path="${listed_path}"
				ci_main_delta_timed "${deadline}" python3 -m pytest -q -p no:cacheprovider "${shard_pytest_extra[@]}" "${listed_path}"
				step_rc=$?
				ci_main_delta_shard_file_note "${listed_path}" "${shard_file_started}" "${step_rc}"
				if [ "${step_rc}" -eq 124 ]; then
					timed_out=true
					shard_timed_out_path="${listed_path}"
					break
				elif [ "${step_rc}" -ne 0 ] && [ "${step_rc}" -ne 5 ]; then
					rc=1
				elif [ "${step_rc}" -eq 5 ] && [ -n "${shard_from_script[${listed_path}]:-}" ]; then
					# Issue #12259: `python3 <file>` fails when no test runs, so
					# a moved script-type file that collects nothing fails too.
					rc=1
				fi
			done
		else
			ci_main_delta_timed "${deadline}" python3 -m pytest -q -p no:cacheprovider "${pytest_tests[@]}"
			step_rc=$?
			if [ "${step_rc}" -eq 124 ]; then
				timed_out=true
			elif [ "${step_rc}" -ne 0 ] && [ "${step_rc}" -ne 5 ]; then
				rc=1
			fi
		fi
	fi
	if [ "${timed_out}" != "true" ]; then
		for listed_path in "${shell_tests[@]}"; do
			shard_file_started="$(date -u +%s)"
			if [ -n "${shard_label}" ] && [ "${shard_file_started}" -ge "${deadline}" ]; then
				timed_out=true; shard_timed_out_path="${shard_last_path}"; break
			fi
			shard_last_path="${listed_path}"
			ci_main_delta_timed "${deadline}" bash "${listed_path}"
			step_rc=$?
			[ -z "${shard_label}" ] || ci_main_delta_shard_file_note "${listed_path}" "${shard_file_started}" "${step_rc}"
			[ "${step_rc}" -eq 124 ] && { timed_out=true; shard_timed_out_path="${listed_path}"; break; }
			[ "${step_rc}" -eq 0 ] || rc=1
		done
	fi
	ci_main_delta_shard_xdist_cleanup "${shard_xdist_basetemp}"
	if [ -n "${shard_label}" ]; then
		if [ "${timed_out}" = "true" ]; then
			if [ -n "${shard_timed_out_path}" ] && ci_main_delta_path_ok "${shard_timed_out_path}"; then
				echo "CI_MAIN_DELTA mode=run_tests outcome=note reason=shard_timed_out_file path=${shard_timed_out_path}"
			fi
			ci_main_delta_log run_tests fail shard_timed_out
			echo "::error::Delta test shard ${shard_label} ran out of time."
			return 1
		fi
		if [ "${rc}" -ne 0 ]; then
			ci_main_delta_log run_tests fail tests_failed
			echo "::error::Delta test shard ${shard_label} failed on main."
			return 1
		fi
		ci_main_delta_log run_tests ok tests_passed
		return 0
	fi
	if [ "${timed_out}" = "true" ]; then
		ci_main_delta_output full_required true
		ci_main_delta_log run_tests full_required tests_timed_out
		ci_main_delta_summary full tests_timed_out
		echo "::notice::The delta tests ran out of time; the full test suite runs in this run."
		return 0
	fi
	if [ "${rc}" -ne 0 ]; then
		ci_main_delta_output full_required false
		ci_main_delta_log run_tests fail tests_failed
		echo "::error::Delta tests failed on main."
		return 1
	fi
	ci_main_delta_output full_required false
	ci_main_delta_log run_tests ok tests_passed
	return 0
}

ci_main_delta_shard_invalid()
{
	ci_main_delta_log run_shard fail shard_input_invalid
	echo "::error::Delta test shard input is invalid; failing the shard."
	return 1
}

# `run-shard`: one leg of tests-main-delta-shards (issue #10316). Input comes
# only from env (job outputs of tests-main-delta in the same run); every
# path is re-checked and only ever passed as an argument.
ci_main_delta_run_shard()
{
	local shard_index="${CI_MAIN_DELTA_SHARD_INDEX:-}" shard_count="${CI_MAIN_DELTA_SHARD_COUNT:-}"
	local shard_json="${CI_MAIN_DELTA_SHARD_TESTS_JSON:-}"
	local shard_entries="" shard_path list_file shard_position=0
	local -a shard_slice=()
	CI_MAIN_DELTA_HEAD="${CI_MAIN_DELTA_HEAD_SHA:-${GITHUB_SHA:-none}}"
	[[ "${CI_MAIN_DELTA_HEAD}" =~ ^[0-9a-f]{40}$ ]] || CI_MAIN_DELTA_HEAD="none"
	if ! [[ "${shard_count}" =~ ^[0-9]$ ]] || [ "${shard_count}" -lt 2 ] || [ "${shard_count}" -gt "${CI_MAIN_DELTA_MAX_SHARDS}" ] \
		|| ! [[ "${shard_index}" =~ ^[0-9]$ ]] || [ "${shard_index}" -ge "${shard_count}" ]; then
		ci_main_delta_shard_invalid
		return 1
	fi
	if ! printf '%s' "${shard_json}" | jq -e 'type == "array" and length > 0 and all(.[]; type == "string" and (test("[\\n\\r]") | not))' >/dev/null 2>&1 \
		|| ! shard_entries="$(printf '%s' "${shard_json}" | jq -r '.[]' 2>/dev/null)"; then
		ci_main_delta_shard_invalid
		return 1
	fi
	while IFS= read -r shard_path; do
		if ! ci_main_delta_path_ok "${shard_path}"; then
			ci_main_delta_shard_invalid
			return 1
		fi
		[ $(( shard_position % shard_count )) -eq "${shard_index}" ] && shard_slice+=("${shard_path}")
		shard_position=$((shard_position + 1))
	done <<< "${shard_entries}"
	CI_MAIN_DELTA_TESTS="${#shard_slice[@]}"
	list_file="$(ci_main_delta_tests_file)"
	if ! { [ "${#shard_slice[@]}" -eq 0 ] || printf '%s\n' "${shard_slice[@]}"; } > "${list_file}" 2>/dev/null; then
		ci_main_delta_log run_shard fail list_write_failed
		return 1
	fi
	ci_main_delta_run_tests "${shard_index}/${shard_count}"
}

ci_main_delta_worker_invalid()
{
	ci_main_delta_log run_worker_tests fail worker_input_invalid
	echo "::error::Delta Worker test input is invalid; failing the delta job."
	return 1
}

# `run-worker-tests` (issue #11094): the vitest suites of the allowlisted
# tools `select` named. Only allowlisted folder names reach a command; the
# commands are the ones tests-release-and-log-analysis runs.
ci_main_delta_run_worker_tests()
{
	local worker_tools_raw="${CI_MAIN_DELTA_WORKER_TOOLS:-}" worker_name listed worker_listed worker_rc=0
	local -a worker_tokens=() worker_run_tools=()
	local -A worker_run_seen=()
	CI_MAIN_DELTA_HEAD="${CI_MAIN_DELTA_HEAD_SHA:-${GITHUB_SHA:-none}}"
	[[ "${CI_MAIN_DELTA_HEAD}" =~ ^[0-9a-f]{40}$ ]] || CI_MAIN_DELTA_HEAD="none"
	if ! [[ "${worker_tools_raw}" =~ ^[A-Za-z0-9_-]+(,[A-Za-z0-9_-]+)*$ ]]; then
		ci_main_delta_worker_invalid
		return 1
	fi
	IFS=',' read -r -a worker_tokens <<< "${worker_tools_raw}"
	for worker_name in "${worker_tokens[@]}"; do
		worker_listed=false
		for listed in "${CI_MAIN_DELTA_WORKER_TOOL_ALLOWLIST[@]}"; do
			[ "${worker_name}" = "${listed}" ] && worker_listed=true
		done
		if [ "${worker_listed}" != "true" ] || [ ! -f "tools/${worker_name}/package.json" ] || [ -L "tools/${worker_name}/package.json" ]; then
			ci_main_delta_worker_invalid
			return 1
		fi
		[ -z "${worker_run_seen[${worker_name}]:-}" ] || continue
		worker_run_seen["${worker_name}"]=1
		worker_run_tools+=("${worker_name}")
	done
	CI_MAIN_DELTA_TESTS="${#worker_run_tools[@]}"
	for worker_name in "${worker_run_tools[@]}"; do
		echo "CI_MAIN_DELTA mode=run_worker_tests outcome=start reason=selected tool=${worker_name}"
		if ! ( cd -- "tools/${worker_name}" && npm ci --no-audit --no-fund && npx vitest run ); then
			echo "::error::Delta Worker tests failed for tools/${worker_name}."
			worker_rc=1
		fi
	done
	if [ "${worker_rc}" -ne 0 ]; then
		ci_main_delta_log run_worker_tests fail worker_tests_failed
		return 1
	fi
	ci_main_delta_log run_worker_tests ok worker_tests_passed "tools=${#worker_run_tools[@]}"
	return 0
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
	case "${1:-}" in
		select) ci_main_delta_select ;;
		run-tests) ci_main_delta_run_tests ;;
		run-shard) ci_main_delta_run_shard ;;
		run-worker-tests) ci_main_delta_run_worker_tests ;;
		*)
			echo "usage: ci_main_delta.sh select | run-tests | run-shard | run-worker-tests" >&2
			exit 2
			;;
	esac
fi
