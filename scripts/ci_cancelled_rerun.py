#!/usr/bin/env python3
"""Recover cancelled CI from the review sweep's open, non-draft PR snapshot.

Input: CI_CANCELLED_PR_SNAPSHOT (the sweep's JSON array); output: one
CI_CANCELLED_RERUN decision per PR. Fail closed on incomplete evidence.
At most four repository-wide CI run-list GETs per tick: one bounded completed
window (`status=completed&per_page=100`) and one each for queued, in_progress,
and pending, plus one paginated open-PR listing immediately before posting.
The sweep's earlier PR snapshot cannot prove a head is still current after
the review-dispatch loop, and its run cache contains *review* workflow runs,
not CI runs. The only per-run reads classify a `failure` run that passed every
other guard as a runner shutdown (issue #7109): one attempt-1 jobs GET plus at
most MAX_FAILED_JOBS_CLASSIFIED check-run annotation GETs per classified run,
and at most MAX_FAILURE_CLASSIFICATIONS_PER_TICK classified runs per tick
(worst case 55 extra GETs per tick, none when no PR head has a failed CI run).
Eligible runs get one rerun-failed-jobs POST, with no retry or full-rerun
fallback. The bounded completed window cannot establish an absolute
once-per-head cap if an older, distinct run ID has fallen out of view.
A failed job that ran no steps and whose only failure annotations are
GitHub's "Unable to resolve action ..." text (issue #8471) is also re-run
once (reason `action_resolution`), using the same reads and no extra API
calls; CI_ACTION_RESOLUTION_RERUN_ENABLED=false turns that class off.
A failed job whose checkout step could not fetch (HTTP 408 / RPC failure,
issue #8671) and that ran nothing after checkout is re-run once too (reason
`checkout_fetch`), again with no extra API calls;
CI_CHECKOUT_FETCH_RERUN_ENABLED=false turns that class off.
A run whose only failed job is the `lint` aggregate, naming only jobs GitHub
abandoned (reported `cancelled`, with no failure annotation other than the
runner-shutdown text or "The operation was canceled.", issue #9146), is
re-run once too (reason `abandoned`). Its annotation reads for those named
jobs count against MAX_FAILED_JOBS_CLASSIFIED, so the worst cases above are
unchanged; CI_ABANDONED_JOB_RERUN_ENABLED=false turns that class off.
Final-CI runs (docs/plans/final-ci-failure-ci-fix-plan.md Phase 1): ci.yml
runs once per approved head as a `workflow_dispatch` run named
`CI [pr:<n>]`. Such a run on PR <n>'s current head is a candidate like an
associated `pull_request` run (the same listings, guards and once-per-head
cap; a `CI [pr:<n>] [sync-quick]` or manual dispatch on the head is never a
candidate, blocks while active, and as the head's newest run skips with
`not_final_ci`). A failed one is re-run only for the infra verdicts
(the four above and `budget_timeout` below); its decision line ends in
`final_ci=true`.
`classify-run --repo <o/r> --run-id <id> [--attempt <n>] [--ignore-job <name>]`
prints one run's verdict (one word) for that attempt (default 1) as its last
line and exits 0 (on `budget_timeout`
one CI_BUDGET_TIMEOUT_RERUN line comes first); scripts/review_final_ci_failed.sh uses
it from inside the run, ignoring its own in-progress `final-ci-failed` job,
and passes the run's own attempt (issue #12229).
`classify-cancelled-run --repo <o/r> --run-id <id> [--attempt <n>]
[--ignore-job <name>]` prints `run_cancelled`, `not_cancelled` or
`unverified` for one attempt of a run (default 1; issue #10131).
scripts/ci_final_status.sh uses it from the `lint` job, passing its own
GITHUB_RUN_ATTEMPT, to skip a `ci/final=failure` post for a run cancelled
as a whole. It makes one jobs GET for that attempt (a second one only when
the first read fails) plus at most MAX_FAILED_JOBS_CLASSIFIED check-run
annotation GETs, and none of those when a cancelled job never started.
Stale workflow file (issue #10093): with `--stale-workflow-head <sha>
--stale-workflow-base <ref>`, classify-run also returns
`stale_workflow_timeout` when `lint` failed only at "Require every CI job to
succeed" and every job it names was cancelled at its `timeout-minutes` limit
(the timeout annotation, no step concluded `failure`) while
`.github/workflows/ci.yml` on the head differs from the base's copy (and the
base's limit for that job is higher, when both limits parse). That costs two
contents GETs, only on this path. The verdict is not an infra verdict: the
sweep never re-runs it (the branch's old limit would apply again).
Stale workflow definition (issue #11974): with the same arguments,
classify-run returns `stale_workflow_definition` when every failed job
stopped at "Verify the final-CI merge ref is current" with the `::error::`
text scripts/ci_final_merge_ref_fresh.sh prints for a PR head whose
workflow file differs from the tested tree's copy (the `lint` aggregate at
its require step aside, nothing cancelled), and the head and base copies
of ci.yml differ (two contents GETs, only once the rest holds). At most
MAX_FAILED_JOBS_CLASSIFIED annotation GETs, and verify jobs past that limit
qualify on their failed step's name. Not an infra verdict either.
Budget timeout (issue #10440): on the same lint-only path, when every job
`lint` names was cut off at its `timeout-minutes` limit (no failed step,
nothing else red), the head and base copies of ci.yml agree on each such
job's limit (equal blobs, or both limits parse and are equal), and an open
`ai:ci-budget` issue by a Bot or OWNER/MEMBER/COLLABORATOR carries
`<!-- ai:ci-budget:v1 kind=job_duration subject=<job base name> -->` for
each, the verdict is `budget_timeout`, an infra verdict: the sweep re-runs
the failed jobs once under the same once-per-head cap. It costs one open
issues GET (memoised per tick in the sweep) and the two contents GETs above
(in the sweep only after every job matched an issue). A failed issues or
contents read, or a missing marker, keeps today's `genuine`.
CI_BUDGET_TIMEOUT_RERUN_ENABLED=false turns that class off. The sweep reads
the snapshot's optional `base_ref`; without a valid one the class is off for
that PR. The in-run deferral posts no marker, so when the sweep's own check
answers `genuine` for a final-CI run (the issue closed, the base limits
changed or a read failed since), the `final-ci-failed` job's deferral notice
(one more annotations GET) still re-runs it (`issues=none`); without the
notice the run was handed back in-run. Logs `CI_BUDGET_TIMEOUT_RERUN verdict=budget_timeout run=<id>
jobs=<names> issues=<numbers> source=classify_run|sweep [action=...]`.
Annotation, issue body and workflow file text are never logged.
Runner-loss text (issue #10458): besides the runner-shutdown annotation,
GitHub's "The hosted runner lost communication with the server" and
"The self-hosted runner lost communication with the server" (or
"The self-hosted runner: <name> lost communication with the server")
annotations count wherever the shutdown text does (runner_loss_message).
`review-runner-lost --repo <o/r>` (issue #10458) is the poller's fast path for
review runs (ai-review.yml / internal-review.yml) that lost their runner: one
runs GET per 100 runs per wrapper, at most REVIEW_RUNNER_LOST_MAX_PAGES (runs
created in the last REVIEW_RUNNER_LOST_LOOKBACK_MINUTES, a 404 counts as no
runs), one repository GET for the default branch only when a PR-named
dispatched run is listed and REVIEW_RUNNER_LOST_DEFAULT_BRANCH is empty, and
nothing else when no PR's newest review run failed; per candidate that passes
the cheap guards, one PR GET, one git commit GET for a dispatched run (or for
a pull_request run with an already re-run dispatched sibling), one
attempt-1 jobs GET, at most MAX_FAILED_JOBS_CLASSIFIED annotation GETs and one
rerun-failed-jobs POST, for at most MAX_FAILURE_CLASSIFICATIONS_PER_TICK
candidates. It prints one REVIEW_RUNNER_LOST_RERUN line per decision;
REVIEW_RUNNER_LOST_RERUN_ENABLED (default true; anything else is off) turns
it off.
`classify-review-runner-lost --repo <o/r> --run-id <id> [--attempt <n>]`
prints `runner_lost`, `genuine` or `unverified` for one attempt of a review
run (default 1) and exits 0 (issue #10712). The review sweep's final-CI
repair retry (scripts/review_sweep_head_gate.sh
review_sweep_final_ci_repair_retry) passes the newest attempt. Unlike the
poller path, a run with no failed job has its cancelled jobs judged by the
same runner-loss rule. One jobs GET plus at most MAX_FAILED_JOBS_CLASSIFIED
annotation GETs.
`infra-crash-scan --repo <o/r> --since <iso> ...` (issue #10711) counts the
review runs of a pinned promote cycle's wave PRs that died from runner
infrastructure loss (runner-loss annotations, or a reviewer's
`failure_class=memory_limit` result line in the job log) and prints one JSON
line; its API reads are listed above infra_crash_scan.
`classify-delta-own --repo <o/r> --run-id <id> --pr <n> --changed-files <n>
[--attempt <n>]` (issue #10916) prints `own_tests tests=<n>` when a failed
delta final CI run failed only on tests the pull request adds or changes, or
`not_own reason=<token>`; scripts/review_final_ci_failed.sh then hands the
head back to review instead of dispatching the full suite. At most one jobs
GET, DELTA_OWN_MAX_FAILED_JOBS (4) log GETs and DELTA_OWN_MAX_FILE_PAGES (3)
`pulls/<n>/files` pages (one when the PR has 100 files or fewer).
`classify-delta-foreign --repo <o/r> --run-id <id> --pr <n> --changed-files <n>
--base <ref> [--workflow <file>] [--attempt <n>]` (issue #10925) runs the same
analysis and, on `foreign_test`, compares the failing tests with the base's
newest finished push or scheduled run, which must be green: `rerun tests=<n>
base_run=<id>` (attempt 1) or `handback tests=<n> base_run=<id>` (attempt 2 or
later, every failing test also failed on attempt 1) when every failing test
passed there, else `full_run reason=<token>`; the other classify-delta-own
answers are printed unchanged. Extra reads: one base runs listing, one base
jobs GET, at most DELTA_FOREIGN_MAX_BASE_LOGS (4) base log GETs (none for a
full-suite base) and, on attempt 2 or later, one attempt-1 jobs GET and at
most 4 attempt-1 log GETs.
`delta-foreign-rerun --repo <o/r> --run-id <id> --pr <n>` (issue #10925,
called by _pr_final_ci_delta_foreign_rerun in scripts/pr_checks_lib.sh) sends the one
`rerun-failed-jobs` POST a deferred delta run's `final-ci-failed` notice asks
for and prints `posted`, `in_flight` or `skip reason=<token>`: one attempt-1
jobs GET, one annotations GET, the POST, and one run GET when it is refused.
"""

from __future__ import annotations

import base64
import contextlib
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path


SOURCE_REPO = "shubhodeep1/coding-workflows"
SHA_PATTERN = re.compile(r"[a-fA-F0-9]{40}\Z")
ACTIVE_STATUSES = ("queued", "in_progress", "pending")


# Issue #9473: wedged-queued run filter. A queued run older than
# ZOMBIE_RUN_MAX_QUEUED_HOURS (default 24; 0 or invalid disables) has zero
# jobs and cannot be cancelled, so it must not count as active. The shared
# predicate lives in orchestrate_lib.py, loaded from this script's own
# directory only (never the cwd or a PR checkout). If it cannot be loaded,
# every queued run stays active (pre-#9473 behaviour).
_ZOMBIE_LIB_STATE: dict = {"loaded": False, "lib": None, "hours": 0}


def _zombie_lib() -> object:
	if not _ZOMBIE_LIB_STATE["loaded"]:
		_ZOMBIE_LIB_STATE["loaded"] = True
		name = "_ci_cancelled_rerun_orchestrate_lib"
		try:
			spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name("orchestrate_lib.py"))
			if spec is None or spec.loader is None:
				return None
			module = importlib.util.module_from_spec(spec)
			sys.modules[name] = module
			spec.loader.exec_module(module)
			if callable(getattr(module, "is_wedged_queued_run", None)) and callable(getattr(module, "log_zombie_run_ignored", None)):
				_ZOMBIE_LIB_STATE["lib"] = module
				_ZOMBIE_LIB_STATE["hours"] = int(module.zombie_run_max_queued_hours())
		except Exception:
			sys.modules.pop(name, None)
			_ZOMBIE_LIB_STATE["lib"] = None
	return _ZOMBIE_LIB_STATE["lib"]


def _is_wedged_queued(run: object, now_epoch: int, guard: str) -> bool:
	"""True (and logs ZOMBIE_RUN_IGNORED once) when ``run`` is wedged."""
	lib = _zombie_lib()
	if lib is None:
		return False
	try:
		if not lib.is_wedged_queued_run(run, int(now_epoch), _ZOMBIE_LIB_STATE["hours"]):
			return False
		lib.log_zombie_run_ignored(run, guard, int(now_epoch))
		return True
	except Exception:
		return False
# Runner-shutdown classification (issue #7109). The runner writes this text as
# an `##[error]` line, which GitHub records as a failure annotation on the job.
RUNNER_SHUTDOWN_PREFIX = "The runner has received a shutdown signal"
# Lost-runner wording (issue #10458, consumer AI Review run 46582705844): a
# GitHub-hosted job whose runner stopped answering is failed by GitHub with
# only this annotation (the shutdown text, if any, stays in the log), and a
# self-hosted one with the second form (the same wording as
# scripts/workflow_failure_heal.py RUNNER_LOST_ANNOTATION_RE). Both count as
# runner-loss text wherever RUNNER_SHUTDOWN_PREFIX does (runner_loss_message).
RUNNER_LOST_HOSTED_PREFIX = "The hosted runner lost communication with the server"
# GitHub also names the runner in the hosted form ("The hosted runner: <name>
# lost communication ..."); accept that variant alongside the self-hosted one.
# Issue #11893 (consumer run 51477978830): GitHub also words a lost
# self-hosted runner without its name ("The self-hosted runner lost
# communication with the server. ..."), so the name part is optional. The
# pattern is still applied with .match, so it must start the annotation.
RUNNER_LOST_SELF_HOSTED_PATTERN = re.compile(r"The self-hosted runner(?:: .*)? lost communication with the server")
RUNNER_LOST_HOSTED_NAMED_PATTERN = re.compile(r"The hosted runner: .* lost communication with the server")
# Action-resolution classification (issues #8470 / #8471, run 41054179361):
# a job that failed before any step ran because GitHub could not resolve an
# action tag that resolved in the run's other jobs. Used with .fullmatch()
# on the stripped message, which gives the issue's ^...$ anchoring.
ACTION_RESOLUTION_MESSAGE = re.compile(
	r"Unable to resolve action `[^`]+`, unable to find version `[^`]+`"
	r"(\. Unable to resolve action `[^`]+`, unable to find version `[^`]+`)*\.?"
)
# Checkout-fetch classification (issue #8671, run 40999073395): a job whose
# `actions/checkout` step could not fetch from GitHub (HTTP 408 / RPC
# failure) before any PR step ran. Each pattern is used with .fullmatch()
# on the stripped annotation message.
CHECKOUT_FETCH_MESSAGES = (
	re.compile(r"RPC failed; HTTP (408|429|5\d\d) curl \d+ .*"),
	re.compile(r"expected 'packfile'"),
	re.compile(r"The process '/usr/bin/git' failed with exit code 128"),
	re.compile(r"fetch-pack: unexpected disconnect while reading sideband packet"),
	re.compile(r"early EOF"),
	re.compile(r"the remote end hung up unexpectedly"),
	# Issue #12041: transport drops without an HTTP status, e.g. "RPC failed;
	# curl 92 HTTP/2 stream 3 was not closed cleanly: CANCEL (err 8)" or
	# "RPC failed; curl 56 Recv failure: Connection reset by peer".
	re.compile(r"RPC failed; curl (18|56|92) .*"),
)
# At least one annotation must name the fetch failure itself; a bare git
# exit code 128 (or `early EOF`) alone does not qualify.
CHECKOUT_FETCH_STRONG = (
	CHECKOUT_FETCH_MESSAGES[0],
	CHECKOUT_FETCH_MESSAGES[3],
	CHECKOUT_FETCH_MESSAGES[5],
	CHECKOUT_FETCH_MESSAGES[6],
)
CHECKOUT_STEP_NAME = "Checkout repository"
CHECKOUT_STEP_PREFIX = "Run actions/checkout"
# ci.yml's aggregate job keeps the id `lint` (CLAUDE.md §6) and fails with
# `::error::CI jobs that did not succeed: <key>, <key>` when a needed job fails.
CI_AGGREGATE_JOB_NAME = "lint"
CI_AGGREGATE_MESSAGE = re.compile(r"CI jobs that did not succeed: (.+)\Z")
GENERIC_STEP_FAILURE = "Process completed with exit code 1."
# The only other failure annotation a real runner shutdown leaves on the job.
SHUTDOWN_COMPANION_MESSAGE = "The operation was canceled."
CHECK_RUN_URL_PATTERN = re.compile(r"/check-runs/([1-9][0-9]*)\Z")
# ci.yml's run-name for a full (or docs-only) final-CI dispatch; a sync-quick
# run carries a ` [sync-quick]` suffix and does not match.
FINAL_CI_RUN_TITLE = re.compile(r"CI \[pr:([1-9][0-9]*)\]\Z")
INFRA_VERDICTS = ("shutdown", "action_resolution", "checkout_fetch", "abandoned")
# Stale workflow file (issue #10093). The runner's timeout annotation, in both
# wordings seen ("The job has exceeded ..." and "The job running on runner
# <name> has exceeded ..."); used with .match() on the stripped message.
STALE_WORKFLOW_TIMEOUT_MESSAGE = re.compile(
	r"The job (?:running on runner .+ )?has exceeded the maximum execution time of "
)
# The aggregate step of ci.yml's `lint` job.
CI_AGGREGATE_STEP_NAME = "Require every CI job to succeed"
STALE_WORKFLOW_PATH = ".github/workflows/ci.yml"
# Deliberately not in INFRA_VERDICTS: a failed-jobs re-run would use the
# branch's old workflow file again.
STALE_WORKFLOW_VERDICT = "stale_workflow_timeout"
STALE_WORKFLOW_REF_PATTERN = re.compile(r"[A-Za-z0-9._/-]+\Z")
# Stale workflow definition (issue #11974): the final-CI verify step of
# scripts/ci_final_merge_ref_fresh.sh stopped the job because the PR head's
# workflow file differs from the copy the tested merge tree carries. Like
# STALE_WORKFLOW_VERDICT, deliberately not in INFRA_VERDICTS: re-running the
# failed jobs would reuse the branch's old ci.yml.
STALE_DEFINITION_VERDICT = "stale_workflow_definition"
# The step name of every ci.yml job that runs that script.
CI_FINAL_MERGE_REF_STEP_NAME = "Verify the final-CI merge ref is current"
# The fixed prefix of ci_final_merge_ref_definition_check's `::error::` text
# (keep in sync with scripts/ci_final_merge_ref_fresh.sh); used with .match()
# on the stripped message. Its conflict, stale and merge_failed texts differ.
# Group 1 is the head blob the step quoted (bound to the live head blob).
STALE_DEFINITION_MESSAGE = re.compile(
	r"CI_FINAL_MERGE_REF: this final CI run uses the PR head's \.github/workflows/[A-Za-z0-9._-]+\.ya?ml "
	r"\(([0-9a-f]{40}|none)\), but the tree it tests carries the base's newer copy "
	r"\((?:[0-9a-f]{40}|none)\)\."
)
# Budget timeout (issue #10440): a time-limit cut-off of a job an open
# `ai:ci-budget` job-duration issue covers (marker of scripts/ci_budget_watch.py).
BUDGET_TIMEOUT_VERDICT = "budget_timeout"
INFRA_VERDICTS = INFRA_VERDICTS + (BUDGET_TIMEOUT_VERDICT,)
CI_BUDGET_LABEL = "ai:ci-budget"
CI_BUDGET_JOB_SUBJECT_PATTERN = re.compile(r"[A-Za-z0-9_.-]+\Z")
CI_BUDGET_JOB_MARKER = re.compile(r"<!-- ai:ci-budget:v1 kind=job_duration subject=([A-Za-z0-9_.-]+) -->")
TRUSTED_BUDGET_ASSOCIATIONS = ("OWNER", "MEMBER", "COLLABORATOR")
# The in-run deferral (scripts/review_final_ci_failed.sh) posts no marker; its
# `::notice::` on the `final-ci-failed` job is the durable record the sweep
# honours when the budget issue or the base limits changed since (keep the
# text in sync with that script).
FINAL_CI_FAILED_JOB_NAME = "final-ci-failed"
BUDGET_DEFERRAL_NOTICE = ("The final CI run for PR #{number} failed only because jobs covered by an open "
	"ai:ci-budget issue hit their time limit; the review sweep re-runs its failed jobs once instead of "
	"sending the PR back to review.")
MAX_FAILED_JOBS_CLASSIFIED = 10
MAX_FAILURE_CLASSIFICATIONS_PER_TICK = 5
# Job conclusions that are not, by themselves, evidence of a real failure.
BENIGN_JOB_CONCLUSIONS = ("success", "skipped", "neutral", "cancelled", "failure")


def positive_number(value: object) -> bool:
	return type(value) is int and value > 0


def action_resolution_rerun_enabled(raw: str | None) -> bool:
	# Off switch for the action-resolution class only (issue #8471). Unset,
	# empty or any-case `true` keeps it on; `false` turns it off; any other
	# value turns it off and warns. The raw value is never echoed.
	value = (raw or "").lower()
	if value in ("", "true"):
		return True
	if value != "false":
		print("::warning::CI_ACTION_RESOLUTION_RERUN_ENABLED is not true or false; "
			"action-resolution CI re-runs are off", file=sys.stderr)
	return False


def checkout_fetch_rerun_enabled(raw: str | None) -> bool:
	# Off switch for the checkout-fetch class only (issue #8671), parsed like
	# CI_ACTION_RESOLUTION_RERUN_ENABLED. The raw value is never echoed.
	value = (raw or "").lower()
	if value in ("", "true"):
		return True
	if value != "false":
		print("::warning::CI_CHECKOUT_FETCH_RERUN_ENABLED is not true or false; "
			"checkout-fetch CI re-runs are off", file=sys.stderr)
	return False


def abandoned_job_rerun_enabled(raw: str | None) -> bool:
	# Off switch for the abandoned-job class only (issue #9146), parsed like
	# CI_CHECKOUT_FETCH_RERUN_ENABLED. The raw value is never echoed.
	value = (raw or "").lower()
	if value in ("", "true"):
		return True
	if value != "false":
		print("::warning::CI_ABANDONED_JOB_RERUN_ENABLED is not true or false; "
			"abandoned-job CI re-runs are off", file=sys.stderr)
	return False


def runner_loss_message(message: str) -> bool:
	# Issue #10458: the runner-shutdown text, or GitHub's hosted or
	# self-hosted "lost communication with the server" text.
	text = message.strip()
	return text.startswith(RUNNER_SHUTDOWN_PREFIX) or text.startswith(RUNNER_LOST_HOSTED_PREFIX) \
		or bool(RUNNER_LOST_SELF_HOSTED_PATTERN.match(text)) or bool(RUNNER_LOST_HOSTED_NAMED_PATTERN.match(text))


def budget_timeout_rerun_enabled(raw: str | None) -> bool:
	# Off switch for the budget-timeout class only (issue #10440), parsed like
	# CI_ABANDONED_JOB_RERUN_ENABLED. The raw value is never echoed.
	value = (raw or "").lower()
	if value in ("", "true"):
		return True
	if value != "false":
		print("::warning::CI_BUDGET_TIMEOUT_RERUN_ENABLED is not true or false; "
			"budget-timeout CI re-runs are off", file=sys.stderr)
	return False


def open_budget_issue_numbers(repo: str) -> dict[str, int]:
	"""Return {job subject: lowest open issue number} (issue #10440).

	One GET of the open `ai:ci-budget` issues (one page, the listing
	scripts/ci_budget_watch.py uses). Only issues opened by a Bot or an
	OWNER/MEMBER/COLLABORATOR count, and only the exact job-duration marker
	is matched. Raises ValueError("budget_issues_unreadable") on any read or
	shape error. Issue text is never logged.
	"""
	try:
		result = subprocess.run(
			["gh", "api", "-X", "GET", f"repos/{repo}/issues", "-f", "state=open",
				"-f", f"labels={CI_BUDGET_LABEL}", "-f", "per_page=100"],
			capture_output=True, text=True, timeout=30, check=False,
		)
	except (OSError, subprocess.TimeoutExpired) as exc:
		raise ValueError("budget_issues_unreadable") from exc
	if result.returncode != 0:
		raise ValueError("budget_issues_unreadable")
	try:
		payload = json.loads(result.stdout)
	except ValueError as exc:
		raise ValueError("budget_issues_unreadable") from exc
	if not isinstance(payload, list) or any(not isinstance(item, dict) for item in payload):
		raise ValueError("budget_issues_unreadable")
	subjects: dict[str, int] = {}
	for item in payload:
		if "pull_request" in item or item.get("state", "open") != "open" \
				or not positive_number(item.get("number")) or not isinstance(item.get("body"), str):
			continue
		user = item.get("user")
		if not (isinstance(user, dict) and user.get("type") == "Bot") \
				and item.get("author_association") not in TRUSTED_BUDGET_ASSOCIATIONS:
			continue
		for match in CI_BUDGET_JOB_MARKER.finditer(item["body"]):
			subject = match[1]
			if subject not in subjects or item["number"] < subjects[subject]:
				subjects[subject] = item["number"]
	return subjects


def shutdown_only_annotations(annotations: list[dict]) -> bool:
	# Q2 "medium" rule (issue #9146): every failure annotation is runner-loss
	# text (runner_loss_message, issue #10458) or the exact cancel companion;
	# none at all also counts. A timeout-minutes cancellation leaves its own
	# annotation and fails this.
	return all(runner_loss_message(item["message"])
		or item["message"].strip() == SHUTDOWN_COMPANION_MESSAGE for item in annotations)


def job_failed_at_checkout(job: dict) -> bool:
	# Fail closed on a missing or malformed `steps` list. True only when the
	# first failed step is the checkout step, only `Set up job` ran (and
	# succeeded) before it, and everything after it was skipped apart from
	# cleanup steps. The step is matched by display name only, and a
	# pull_request run uses the PR's own workflow file, so a PR could name a
	# step like this and print matching errors; the once-per-head rerun cap
	# bounds that to one extra rerun of the PR's own CI.
	steps = job.get("steps")
	if not isinstance(steps, list) or not steps \
			or any(not isinstance(step, dict) or not isinstance(step.get("name"), str) for step in steps):
		return False
	failed_index = next((index for index, step in enumerate(steps) if step.get("conclusion") == "failure"), None)
	if failed_index is None:
		return False
	name = steps[failed_index]["name"]
	if name != CHECKOUT_STEP_NAME and not name.startswith(CHECKOUT_STEP_PREFIX):
		return False
	if any(step["name"] != "Set up job" or step.get("conclusion") != "success" for step in steps[:failed_index]):
		return False
	return all(step.get("conclusion") == "skipped" or step["name"].startswith("Post ")
		or step["name"] == "Complete job" for step in steps[failed_index + 1:])


# Issue #10739 (review-dead-pr): the review wrapper's codex-agent job
# (.github/workflows/review_autofix.yml) names its checkout step
# "Checkout repo" and runs these preparation steps before it, so
# job_failed_at_checkout (built for ci.yml's layout) never matches it.
REVIEW_CHECKOUT_STEP_NAME = "Checkout repo"
# Issue #12041: "Checkout repo" is continue-on-error and this step re-runs the
# same actions/checkout once when it failed (a partial-clone checkout that
# lost its connection). _fold_review_checkout_retry treats the pair as one.
REVIEW_CHECKOUT_RETRY_STEP_NAME = "Retry checkout repo"
REVIEW_CHECKOUT_PREPARATION_STEPS = (
	"Set up job",
	"Record GH_PAT budget at codex-agent start",
	"Show disk usage (pre free-disk-space)",
	"Free disk space",
	"Show disk usage (post free-disk-space)",
)
# The same job's second checkout (actions/checkout of the workflow support
# source into .codex-workflow-src) runs after "Checkout repo" and these steps,
# still before any reviewer step, so a fetch failure there is the same
# infrastructure class.
REVIEW_SUPPORT_CHECKOUT_STEP_NAME = "Checkout workflow support source"
REVIEW_SUPPORT_CHECKOUT_PREPARATION_STEPS = (
	"Reject project OpenCode configuration before agent setup",
	"Require safe-path Python before PR-tree helpers",
	"Show disk usage (post checkout)",
	"Configure git auth for memory helper clones",
	"Resolve workflow support ref",
)


def _fold_review_checkout_retry(steps: list[dict]) -> list[dict]:
	# Issue #12041: return a copy of the steps in which a "Checkout repo" entry
	# directly followed by a "Retry checkout repo" entry is one logical
	# "Checkout repo" entry. A successful retry makes the pair a success and a
	# failed retry a failure, whatever the first attempt reported (the jobs API
	# may report a continue-on-error step as failure or success); any other
	# retry conclusion (skipped, ...) drops the retry and keeps the first entry
	# as it is. Any other layout is returned unchanged.
	folded: list[dict] = []
	index = 0
	while index < len(steps):
		step = steps[index]
		following = steps[index + 1] if index + 1 < len(steps) else None
		if step.get("name") == REVIEW_CHECKOUT_STEP_NAME and following is not None \
				and following.get("name") == REVIEW_CHECKOUT_RETRY_STEP_NAME:
			merged = dict(step)
			if following.get("conclusion") in ("success", "failure"):
				merged["conclusion"] = following.get("conclusion")
			folded.append(merged)
			index += 2
			continue
		folded.append(step)
		index += 1
	return folded


def job_failed_at_review_checkout(job: dict) -> bool:
	# Issue #10739: job_failed_at_checkout for the review job's layout. True
	# only when the first failed step is the review checkout step (or the
	# CI checkout name / `Run actions/checkout` prefix) and every step before it
	# is one of REVIEW_CHECKOUT_PREPARATION_STEPS and succeeded. The steps
	# after it are not checked: the codex-agent job runs `always()`,
	# `!cancelled()` and `failure()` bookkeeping steps ("Capture runtime
	# context", "Log token usage", failure alerts, ...) after a failed
	# checkout, and no review step can run without the checkout, so only
	# those can follow it. Their generic exit-code annotations are allowed by
	# review_checkout_fetch_annotations. Fails closed on a missing or malformed
	# `steps` list. Used only by classify_infra_crash with
	# job_infra_classes=True; ci.yml callers keep job_failed_at_checkout.
	steps = job.get("steps")
	if not isinstance(steps, list) or not steps \
			or any(not isinstance(step, dict) or not isinstance(step.get("name"), str) for step in steps):
		return False
	# Issue #12041: the checkout and its one retry count as one step.
	steps = _fold_review_checkout_retry(steps)
	failed_index = next((index for index, step in enumerate(steps) if step.get("conclusion") == "failure"), None)
	if failed_index is None:
		return False
	name = steps[failed_index]["name"]
	if name == REVIEW_SUPPORT_CHECKOUT_STEP_NAME:
		# The support-source checkout: every earlier step succeeded, "Checkout
		# repo" among them, and each is a known step that runs before it.
		allowed = REVIEW_CHECKOUT_PREPARATION_STEPS + (REVIEW_CHECKOUT_STEP_NAME,) \
			+ REVIEW_SUPPORT_CHECKOUT_PREPARATION_STEPS
		return any(step["name"] == REVIEW_CHECKOUT_STEP_NAME for step in steps[:failed_index]) \
			and not any(step["name"] not in allowed or step.get("conclusion") != "success"
				for step in steps[:failed_index])
	if name not in (REVIEW_CHECKOUT_STEP_NAME, CHECKOUT_STEP_NAME) and not name.startswith(CHECKOUT_STEP_PREFIX):
		return False
	return not any(step["name"] not in REVIEW_CHECKOUT_PREPARATION_STEPS or step.get("conclusion") != "success"
		for step in steps[:failed_index])


# Issue #10739: a bookkeeping step that fails after the review checkout
# failed adds this generic annotation to the same job.
REVIEW_CHECKOUT_TAIL_EXIT_PATTERN = re.compile(r"Process completed with exit code [0-9]{1,3}\.\Z")
# A `!cancelled()` step-script wrapper (e.g. "Post editor summary comment")
# that runs after a failed checkout finds no staged support bundle and emits
# this error; it is a consequence of the checkout failure, not a new one.
REVIEW_CHECKOUT_TAIL_STEP_SCRIPT_PATTERN = re.compile(
	r"review_autofix_step_[a-z0-9_]+\.sh not found in the staged support bundle or "
	r"\.codex-workflow-src/scripts \(SCRIPT_REF=[^)\n]*\); cannot run step '[^'\n]*'\.\Z")


def review_checkout_fetch_annotations(annotations: list[dict]) -> bool:
	# Issue #10739: checkout_fetch_annotations for the review layout. The
	# generic exit-code annotations of later bookkeeping steps are set aside;
	# so is the step-script wrappers' "not found in the staged support
	# bundle" error (the bundle cannot be staged without the checkout);
	# the rest must still prove a checkout fetch failure (at least one strong
	# message), so a job with no fetch evidence never matches.
	kept = [item for item in annotations
		if not REVIEW_CHECKOUT_TAIL_EXIT_PATTERN.fullmatch(item["message"].strip())
		and not REVIEW_CHECKOUT_TAIL_STEP_SCRIPT_PATTERN.fullmatch(item["message"].strip())]
	return checkout_fetch_annotations(kept)


def checkout_fetch_annotations(annotations: list[dict]) -> bool:
	messages = [item["message"].strip() for item in annotations]
	return bool(messages) \
		and all(any(pattern.fullmatch(message) for pattern in CHECKOUT_FETCH_MESSAGES) for message in messages) \
		and any(any(pattern.fullmatch(message) for pattern in CHECKOUT_FETCH_STRONG) for message in messages)


def _well_formed_steps(job: dict) -> list | None:
	steps = job.get("steps")
	if not isinstance(steps, list) or not steps \
			or any(not isinstance(step, dict) or not isinstance(step.get("name"), str) for step in steps):
		return None
	return steps


def job_cut_off_at_timeout(job: dict, annotations: list[dict]) -> bool:
	# Issue #10093: a cancelled job with no failed step that carries the
	# runner's timeout annotation. Other failure annotations are ignored:
	# passing tests print `##[error]` lines; step conclusions decide.
	if job.get("conclusion") != "cancelled":
		return False
	steps = _well_formed_steps(job)
	if steps is None or any(step.get("conclusion") == "failure" for step in steps):
		return False
	return any(STALE_WORKFLOW_TIMEOUT_MESSAGE.match(item["message"].strip()) for item in annotations)


def aggregate_failed_only_at_require_step(job: dict) -> bool:
	# The `lint` aggregate failed at its require step and nowhere else.
	steps = _well_formed_steps(job)
	if steps is None:
		return False
	failed = [step for step in steps if step.get("conclusion") == "failure"]
	return len(failed) == 1 and failed[0]["name"] == CI_AGGREGATE_STEP_NAME


def job_failed_only_at_merge_ref_step(job: dict) -> bool:
	# Issue #11974: the job failed at the final-CI verify step and nowhere else.
	steps = _well_formed_steps(job)
	if steps is None:
		return False
	failed = [step for step in steps if step.get("conclusion") == "failure"]
	return len(failed) == 1 and failed[0]["name"] == CI_FINAL_MERGE_REF_STEP_NAME


def stale_definition_annotations(annotations: list[dict]) -> bool:
	# Issue #11974: the stale-definition `::error::` plus, at most, the step's
	# generic exit code; any other failure annotation fails closed.
	messages = [item["message"].strip() for item in annotations]
	return any(STALE_DEFINITION_MESSAGE.match(message) for message in messages) \
		and all(STALE_DEFINITION_MESSAGE.match(message) or message == GENERIC_STEP_FAILURE for message in messages)


def stale_definition_run(jobs: list[dict], failed: list[dict], read_annotations) -> bool:
	"""Return True when every failed job stopped at the final-CI verify step
	because the PR head's workflow file is stale (issue #11974).

	Fail closed (False): a cancelled job anywhere in the run; a failed job
	that is neither a verify-step failure nor the `lint` aggregate failed only
	at its require step; no verify-step failure; an aggregate with other
	failure text, not exactly one job list, a key that names no job, or a
	non-green named job that is not a verify-step failure. At most
	MAX_FAILED_JOBS_CLASSIFIED annotation reads: every aggregate first, then
	the first remaining-budget verify jobs in listing order, each of which
	must carry the stale-definition text (stale_definition_annotations).
	Verify jobs past that budget qualify on their failed step's name alone.
	``read_annotations(job)`` returns the job's failure annotations and may
	raise (the caller answers "unverified"). Annotation text is never logged.
	"""
	if any(job["conclusion"] == "cancelled" for job in jobs):
		return False
	verify_ids = {job["id"] for job in failed if job_failed_only_at_merge_ref_step(job)}
	aggregates = [job for job in failed if job["id"] not in verify_ids]
	if not verify_ids or any(job["name"] != CI_AGGREGATE_JOB_NAME or not aggregate_failed_only_at_require_step(job)
			for job in aggregates):
		return False
	budget = MAX_FAILED_JOBS_CLASSIFIED - len(aggregates)
	if budget <= 0:
		return False
	for job in aggregates:
		messages = [item["message"].strip() for item in read_annotations(job)]
		if any(message != GENERIC_STEP_FAILURE and not CI_AGGREGATE_MESSAGE.fullmatch(message) for message in messages):
			return False
		matches = [match for match in (CI_AGGREGATE_MESSAGE.fullmatch(message) for message in messages) if match]
		if len(matches) != 1:
			return False
		keys = [key.strip() for key in matches[0][1].split(",")]
		if not keys or any(not key for key in keys):
			return False
		for key in keys:
			named = [item for item in jobs if item["name"] == key or item["name"].startswith(key + " (")]
			if not named or any(item["conclusion"] not in ("success", "skipped", "neutral")
					and item["id"] not in verify_ids for item in named):
				return False
	sample = [job for job in failed if job["id"] in verify_ids][:budget]
	return bool(sample) and all(stale_definition_annotations(read_annotations(job)) for job in sample)


def workflow_file_at_ref(repo: str, ref: str) -> tuple[str, str]:
	"""Return (blob sha, decoded text) of ci.yml at ``ref``; one contents GET.

	The text is "" when the payload is not base64. Raises
	ValueError("workflow_unreadable") on any read or shape error.
	"""
	result = subprocess.run(
		["gh", "api", "-X", "GET", f"repos/{repo}/contents/{STALE_WORKFLOW_PATH}?ref={ref}"],
		capture_output=True, text=True, timeout=30, check=False,
	)
	if result.returncode != 0:
		raise ValueError("workflow_unreadable")
	try:
		payload = json.loads(result.stdout)
	except ValueError as exc:
		raise ValueError("workflow_unreadable") from exc
	if not isinstance(payload, dict) or not isinstance(payload.get("sha"), str) \
			or not SHA_PATTERN.fullmatch(payload["sha"]):
		raise ValueError("workflow_unreadable")
	text = ""
	if payload.get("encoding") == "base64" and isinstance(payload.get("content"), str):
		try:
			text = base64.b64decode(payload["content"]).decode("utf-8")
		except (ValueError, UnicodeDecodeError):
			text = ""
	return payload["sha"], text


def job_timeout_minutes(text: str, job_key: str) -> int | None:
	# Regex-only scan of a job's own `timeout-minutes` (no YAML dependency).
	start = re.search(r"(?m)^  " + re.escape(job_key) + r":[ \t]*$", text)
	if not start:
		return None
	rest = text[start.end():]
	end = re.search(r"(?m)^  \S", rest)
	block = rest[:end.start()] if end else rest
	limit = re.search(r"(?m)^    timeout-minutes:[ \t]*([0-9]{1,3})[ \t]*$", block)
	if limit:
		return int(limit[1])
	# A droplet-routed ci.yml job: `${{ (<routed> && <droplet limit>) || <hosted limit> }}`.
	# The droplet limit is returned, so a branch whose ci.yml still has the flat
	# hosted limit reads as stale and is synced with the base.
	routed = re.search(r"(?m)^    timeout-minutes:[ \t]*\$\{\{ \(.+ && ([0-9]{1,3})\) \|\| [0-9]{1,3} \}\}[ \t]*$", block)
	return int(routed[1]) if routed else None


def workflow_pair_verdict(repo: str, head_sha: str, base_ref: str, timeout_jobs: list[dict]) -> tuple[str, bool]:
	"""Return (stale verdict, limits agree) from two contents GETs (head, then base).

	The stale verdict is stale_workflow_verdict's result. "Limits agree"
	(issue #10440) is true when the blobs are equal, or when every timeout
	job's limit parses in both copies and is the same. A read error raises
	ValueError.
	"""
	head_blob, head_text = workflow_file_at_ref(repo, head_sha)
	base_blob, base_text = workflow_file_at_ref(repo, base_ref)
	if head_blob == base_blob:
		return "genuine", True
	verdict, limits_agree = STALE_WORKFLOW_VERDICT, True
	for job in timeout_jobs:
		key = job["name"].split(" (", 1)[0]
		head_limit = job_timeout_minutes(head_text, key)
		base_limit = job_timeout_minutes(base_text, key)
		if head_limit is None or base_limit is None or head_limit != base_limit:
			limits_agree = False
		if head_limit is not None and base_limit is not None and base_limit <= head_limit:
			verdict = "genuine"
	return verdict, limits_agree


def stale_workflow_verdict(repo: str, head_sha: str, base_ref: str, timeout_jobs: list[dict]) -> str:
	# Two contents GETs (head, then base). A read error raises ValueError,
	# which the caller turns into "unverified".
	return workflow_pair_verdict(repo, head_sha, base_ref, timeout_jobs)[0]


def job_ran_no_steps(job: dict) -> bool:
	# Fail closed: a missing or malformed `steps` value is not evidence
	# that the job ran no steps, so today's `genuine` result stands.
	steps = job.get("steps")
	if not isinstance(steps, list) or any(not isinstance(step, dict) for step in steps):
		return False
	return not any(step.get("conclusion") in ("success", "failure") for step in steps)


def decision(pr: object, head: object, run: object, action: str, reason: str, final_ci: bool = False) -> None:
	# Never echo untrusted snapshot or API fields without validation.
	pr_text = str(pr) if positive_number(pr) else "none"
	head_text = head if isinstance(head, str) and SHA_PATTERN.fullmatch(head) else "none"
	run_text = str(run) if positive_number(run) else "none"
	suffix = " final_ci=true" if final_ci else ""
	print(f"CI_CANCELLED_RERUN pr={pr_text} head={head_text} run={run_text} action={action} reason={reason}{suffix}")


def list_runs(repo: str, status: str) -> list[dict]:
	# Fixed per-status reads; the review-run snapshot is not a CI snapshot.
	result = subprocess.run(
		["gh", "api", "-X", "GET", f"repos/{repo}/actions/workflows/ci.yml/runs",
			"-f", f"status={status}", "-f", "per_page=100"],
		capture_output=True, text=True, timeout=30, check=False,
	)
	if result.returncode != 0:
		raise ValueError("api_unavailable")
	try:
		payload = json.loads(result.stdout)
	except ValueError as exc:
		raise ValueError("invalid_listing") from exc
	if not isinstance(payload, dict):
		raise ValueError("invalid_listing")
	runs = payload.get("workflow_runs")
	count = payload.get("total_count")
	if not isinstance(runs, list) or type(count) is not int or count < 0:
		raise ValueError("invalid_listing")
	# Completed history is deliberately bounded; active runs must be complete
	# or we cannot establish that no other run for the head is still running.
	if len(runs) > 100 or count < len(runs) or (status != "completed" and (count != len(runs) or len(runs) == 100)) \
			or (status == "completed" and len(runs) < 100 and count != len(runs)):
		raise ValueError("listing_truncated")
	# ci.yml has a `schedule:` trigger (#10156). Scheduled runs are accepted
	# only so they do not make the whole listing invalid: associated(),
	# final_ci_associated(), dispatch_on_head() and the push and pull_request
	# checks in process() each compare run["event"] to a named event, so a
	# scheduled run is never a PR's run, its newest run, a retry or an active run.
	for run in runs:
		if not isinstance(run, dict) or not positive_number(run.get("id")) \
				or run.get("status") != status or run.get("event") not in ("pull_request", "push", "workflow_dispatch", "schedule") \
				or (run["event"] == "workflow_dispatch" and not isinstance(run.get("display_title"), str)) \
				or not isinstance(run.get("head_sha"), str) or not SHA_PATTERN.fullmatch(run["head_sha"]) \
				or not isinstance(run.get("pull_requests"), list) \
				or not isinstance(run.get("path"), str) \
				or run["path"].split("@", 1)[0] != ".github/workflows/ci.yml":
			raise ValueError("invalid_listing")
		if status == "completed":
			if not positive_number(run.get("run_attempt")) or not isinstance(run.get("conclusion"), str) \
					or not isinstance(run.get("created_at"), str):
				raise ValueError("invalid_listing")
			try:
				created_at = datetime.fromisoformat(run["created_at"].replace("Z", "+00:00"))
			except ValueError as exc:
				raise ValueError("invalid_listing") from exc
			if created_at.tzinfo is None:
				raise ValueError("invalid_listing")
	return runs


def associated(run: dict, pr_number: int, sha: str) -> bool:
	return run["event"] == "pull_request" and any(
		isinstance(item, dict) and positive_number(item.get("number")) and item["number"] == pr_number
		and isinstance(item.get("head"), dict)
		and item["head"].get("sha") == sha
		for item in run["pull_requests"]
	)


def final_ci_associated(run: dict, pr_number: int, sha: str) -> bool:
	# A full final-CI dispatch for this PR on its current head (never a
	# ` [sync-quick]` run): the run name binds the PR, head_sha the head.
	if run["event"] != "workflow_dispatch" or run["head_sha"] != sha:
		return False
	match = FINAL_CI_RUN_TITLE.fullmatch(run.get("display_title") or "")
	return bool(match) and int(match[1]) == pr_number


def dispatch_on_head(run: dict, sha: str) -> bool:
	# Any ci.yml dispatch on the head (final, sync-quick or manual) blocks a
	# re-run while active. Only this PR's own final run counts as a retry:
	# scripts/review_final_ci_failed.sh has deferred to this re-run, so an
	# unrelated re-attempted dispatch must not block it.
	return run["event"] == "workflow_dispatch" and run["head_sha"] == sha


def current_pr_heads(repo: str) -> dict[int, str]:
	# The sweep's earlier /pulls listing predates review dispatch; its
	# review-run cache has no live PR heads. Refresh once for all PRs,
	# not per PR; a failed/partial page cannot authorize a rerun.
	result = subprocess.run(
		["gh", "api", "--paginate", "--slurp", "-X", "GET",
			f"repos/{repo}/pulls?state=open&per_page=100"],
		capture_output=True, text=True, timeout=30, check=False,
	)
	if result.returncode != 0:
		raise ValueError("api_unavailable")
	try:
		pages = json.loads(result.stdout)
	except ValueError as exc:
		raise ValueError("invalid_pr_listing") from exc
	if not isinstance(pages, list) or not pages or any(not isinstance(page, list) for page in pages):
		raise ValueError("invalid_pr_listing")
	heads: dict[int, str] = {}
	for page in pages:
		for item in page:
			if not isinstance(item, dict) or not positive_number(item.get("number")) \
					or not isinstance(item.get("head"), dict) \
					or not isinstance(item["head"].get("sha"), str) \
					or not SHA_PATTERN.fullmatch(item["head"]["sha"]) \
					or type(item.get("draft")) is not bool or item["number"] in heads:
				raise ValueError("invalid_pr_listing")
			if not item["draft"]:
				heads[item["number"]] = item["head"]["sha"]
	return heads


def skip_ai_body(body: str) -> bool:
	fence = ""
	for line in body.splitlines():
		line = line.removesuffix("\r")
		if fence:
			closing = re.fullmatch(r" {0,3}(`{3,}|~{3,})[ \t]*", line)
			if closing and closing[1][0] == fence[0] and len(closing[1]) >= len(fence):
				fence = ""
			continue
		opened = re.match(r"[ \t]*(`{3,}|~{3,})", line)
		if opened:
			fence = opened[1]
		elif re.fullmatch(r" {0,3}\[skip ai\][ \t]*", line):
			return True
	return False


# Mirrored by triage_release_download_rerun_gate in scripts/check_failure_triage.sh
# (issue #9812); keep the bounds and checks of both copies in sync.
def rerun_failed_jobs(repo: str, run_id: int) -> bool:
	try:
		result = subprocess.run(
			["gh", "api", "-i", "-X", "POST", f"repos/{repo}/actions/runs/{run_id}/rerun-failed-jobs"],
			capture_output=True, text=True, timeout=30, check=False,
		)
	except (OSError, subprocess.TimeoutExpired):
		return False
	# A refused startup_failure (often no failed job exists) is not a
	# license to rerun the entire workflow. Never print the response body.
	sent = result.returncode == 0 and bool(re.match(r"HTTP/\S+ 201\b", result.stdout))
	if sent:
		# Issue #11421: the self-hosted backstop skips a run re-run this tick.
		_RERUN_SENT_RUN_IDS.add(run_id)
	return sent



# Mirrored by triage_release_download_rerun_gate in scripts/check_failure_triage.sh
# (issue #9812); keep the bounds and checks of both copies in sync.
def list_run_jobs(repo: str, run_id: int, ignore_job_names: tuple[str, ...] = (), attempt: int = 1) -> list[dict]:
	# Attempt-scoped: `already_retried` has ruled out any attempt >= 2 for the
	# sweep, which keeps the default; classify-run passes the run's attempt
	# when given one (issue #12229: a later attempt is classified on its own
	# jobs, for the stale-workflow deferral only); classify_cancelled_run
	# passes its own run's attempt (issue #10131), and classify_review_runner_lost
	# passes the newest attempt for the review sweep's final-CI repair retry
	# (classify-review-runner-lost, issue #10712).
	# Issue #10131 names `runs/<id>/jobs?filter=latest`; this attempt-scoped
	# read gives the same current-attempt jobs while the default (attempt 1)
	# keeps the sweep unchanged.
	result = subprocess.run(
		["gh", "api", "-X", "GET", f"repos/{repo}/actions/runs/{run_id}/attempts/{attempt}/jobs",
			"-f", "per_page=100"],
		capture_output=True, text=True, timeout=30, check=False,
	)
	if result.returncode != 0:
		raise ValueError("jobs_unreadable")
	try:
		payload = json.loads(result.stdout)
	except ValueError as exc:
		raise ValueError("jobs_unreadable") from exc
	if not isinstance(payload, dict):
		raise ValueError("jobs_unreadable")
	jobs = payload.get("jobs")
	count = payload.get("total_count")
	if not isinstance(jobs, list) or type(count) is not int or count != len(jobs) or len(jobs) >= 100:
		raise ValueError("jobs_unreadable")
	# classify-run reads its own run: the caller's job is still running.
	jobs = [job for job in jobs if not (isinstance(job, dict) and job.get("name") in ignore_job_names)]
	for job in jobs:
		if not isinstance(job, dict) or not positive_number(job.get("id")) \
				or not isinstance(job.get("name"), str) or job.get("status") != "completed" \
				or not isinstance(job.get("conclusion"), str) \
				or not isinstance(job.get("check_run_url"), str) \
				or not CHECK_RUN_URL_PATTERN.search(job["check_run_url"]):
			raise ValueError("jobs_unreadable")
	return jobs


# Mirrored by triage_release_download_rerun_gate in scripts/check_failure_triage.sh
# (issue #9812); keep the bounds and checks of both copies in sync.
def failure_annotations(repo: str, check_run_id: int) -> list[dict]:
	result = subprocess.run(
		["gh", "api", "-X", "GET", f"repos/{repo}/check-runs/{check_run_id}/annotations",
			"-f", "per_page=100"],
		capture_output=True, text=True, timeout=30, check=False,
	)
	if result.returncode != 0:
		raise ValueError("annotations_unreadable")
	try:
		payload = json.loads(result.stdout)
	except ValueError as exc:
		raise ValueError("annotations_unreadable") from exc
	if not isinstance(payload, list) or len(payload) >= 100 or any(
			not isinstance(item, dict) or not isinstance(item.get("message"), str)
			or not isinstance(item.get("annotation_level"), str) for item in payload):
		raise ValueError("annotations_unreadable")
	return [item for item in payload if item["annotation_level"] == "failure"]


def budget_timeout_verdict(repo: str, head_sha: str, base_ref: str, timeout_jobs: list[dict],
		limits_agree: bool | None, budget_issue_cache: dict | None, details: dict | None) -> str:
	"""Return "budget_timeout" or "genuine" for time-limit cut-offs (issue #10440).

	Fail closed to "genuine" (today's result on this path): a job base name
	outside CI_BUDGET_JOB_SUBJECT_PATTERN, an unreadable issues listing, a
	job without a matching open trusted issue, an unreadable workflow pair
	or limits that do not agree. ``limits_agree`` None means the pair has
	not been read yet; it is read only after every job matched an issue.
	"""
	subjects: list[str] = []
	for job in timeout_jobs:
		subject = job["name"].split(" (", 1)[0]
		if not CI_BUDGET_JOB_SUBJECT_PATTERN.fullmatch(subject):
			return "genuine"
		if subject not in subjects:
			subjects.append(subject)
	cache = budget_issue_cache if budget_issue_cache is not None else {}
	if repo not in cache:
		try:
			cache[repo] = open_budget_issue_numbers(repo)
		except ValueError:
			# Remembered so a sweep tick makes at most one issues read.
			cache[repo] = None
	issues = cache[repo]
	if not isinstance(issues, dict) or any(subject not in issues for subject in subjects):
		return "genuine"
	if limits_agree is None:
		try:
			limits_agree = workflow_pair_verdict(repo, head_sha, base_ref, timeout_jobs)[1]
		except (ValueError, OSError, subprocess.TimeoutExpired):
			return "genuine"
	if not limits_agree:
		return "genuine"
	if details is not None:
		details["budget_jobs"] = list(subjects)
		details["budget_issues"] = [issues[subject] for subject in subjects]
	return BUDGET_TIMEOUT_VERDICT


def budget_deferral_noticed(repo: str, check_run_id: int, pr_number: int) -> bool:
	"""True when the `final-ci-failed` check run carries the budget deferral notice.

	One annotations GET (issue #10440 review). Read and shape errors raise
	ValueError like failure_annotations. Annotation text is never logged.
	"""
	return _final_ci_notice_present(repo, check_run_id, BUDGET_DEFERRAL_NOTICE.format(number=pr_number))


def _final_ci_notice_present(repo: str, check_run_id: int, expected: str) -> bool:
	"""True when the check run carries a `notice` annotation whose text is exactly <expected>.

	One annotations GET (budget deferral, issue #10440; delta-foreign re-run,
	issue #10925). Read and shape errors raise ValueError like
	failure_annotations. Annotation text is never logged.
	"""
	result = subprocess.run(
		["gh", "api", "-X", "GET", f"repos/{repo}/check-runs/{check_run_id}/annotations",
			"-f", "per_page=100"],
		capture_output=True, text=True, timeout=30, check=False,
	)
	if result.returncode != 0:
		raise ValueError("annotations_unreadable")
	try:
		payload = json.loads(result.stdout)
	except ValueError as exc:
		raise ValueError("annotations_unreadable") from exc
	if not isinstance(payload, list) or len(payload) >= 100 or any(
			not isinstance(item, dict) or not isinstance(item.get("message"), str)
			or not isinstance(item.get("annotation_level"), str) for item in payload):
		raise ValueError("annotations_unreadable")
	return any(item["annotation_level"] == "notice" and item["message"].strip() == expected for item in payload)


def budget_timeout_log_line(run_id: int, details: dict, source: str, action: str = "") -> str:
	# Only validated base names and integers are printed (no issue text).
	jobs = [name for name in details.get("budget_jobs", []) if isinstance(name, str)
		and CI_BUDGET_JOB_SUBJECT_PATTERN.fullmatch(name)]
	issues = [str(number) for number in details.get("budget_issues", []) if positive_number(number)]
	run_text = str(run_id) if positive_number(run_id) else "none"
	suffix = f" action={action}" if action else ""
	return (f"CI_BUDGET_TIMEOUT_RERUN verdict={BUDGET_TIMEOUT_VERDICT} run={run_text} "
		f"jobs={','.join(jobs) or 'none'} issues={','.join(issues) or 'none'} source={source}{suffix}")


def classify_runner_shutdown(repo: str, run_id: int, action_resolution_enabled: bool = True,
		checkout_fetch_enabled: bool = True, abandoned_job_enabled: bool = True,
		ignore_job_names: tuple[str, ...] = (), stale_workflow_head: str = "",
		stale_workflow_base: str = "", *, stale_workflow_check: bool = True,
		budget_timeout_enabled: bool = False, budget_issue_cache: dict | None = None,
		details: dict | None = None, budget_deferral_pr: int = 0, attempt: int = 1) -> str:
	"""Return "shutdown", "action_resolution", "checkout_fetch", "abandoned",
	"stale_workflow_timeout", "stale_workflow_definition", "genuine", or
	"unverified".

	Fail closed: only a run whose every failed job was killed by a runner
	shutdown or, when enabled, failed before any step ran with only
	"Unable to resolve action" annotations (or is the `lint` aggregate
	reporting only such jobs) counts. "action_resolution" means every
	non-lint failed job is in that class; a mix with shutdown jobs is
	"shutdown". When enabled, a job whose checkout step failed to fetch
	(nothing ran after it, only fetch-error annotations, issue #8671) also
	counts; any run with such a job, mixed only with the other classes, is
	"checkout_fetch". Those classes make no extra API reads. When enabled
	and the `lint` aggregate is the only failed job, every non-success job
	it names is `cancelled` (GitHub reports an abandoned job that way,
	issue #9146) and each has only shutdown or "The operation was
	canceled." failure annotations (or none), the run is "abandoned". That
	class reads annotations for at most MAX_FAILED_JOBS_CLASSIFIED -
	len(failed) named cancelled jobs, checked before any extra read, so the
	per-run and per-tick worst cases are unchanged. Annotation text is never
	logged; it can be written by a PR's own steps.
	Only when both stale_workflow_head and stale_workflow_base are given
	(the classify-run CLI, issue #10093): on the same lint-only path, when
	every named job was cut off at its time limit (job_cut_off_at_timeout),
	no abandoned job is mixed in, every other non-green job is one of them
	and `lint` failed only at its require step, the result comes from
	stale_workflow_verdict (two contents GETs). Workflow file text is never
	logged either. stale_workflow_check=False (the sweep) keeps the head and
	base for the budget class only and never returns that verdict.
	With budget_timeout_enabled and both head and base (issue #10440), the
	same time-limit cut-offs return "budget_timeout" when the stale verdict
	does not apply (stale still wins), the head and base limits agree
	(workflow_pair_verdict) and an open trusted `ai:ci-budget` issue carries
	the job-duration marker for every cut-off job's base name
	(open_budget_issue_numbers, memoised in budget_issue_cache[repo]). The
	stale read comes first when stale checking is on; otherwise the contents
	are read only after every job matched an issue. A failed issues or
	contents read in that class, or a missing marker, returns "genuine"
	(today's result). ``details`` receives `budget_jobs` (base names) and
	`budget_issues` (numbers) on "budget_timeout".
	budget_deferral_pr (the sweep, final-CI runs only): when that class
	answers "genuine" (the issue was closed, the base limits changed or a
	read failed since), the `final-ci-failed` job's budget deferral notice
	for that PR still gives "budget_timeout" (one annotations GET), so a
	deferred run is never left without a re-run or a hand-back.
	`budget_issues` is then empty. That check also runs when the budget
	class itself is off for the sweep (switch now `false`, or no usable
	base ref): the in-run deferral already happened, so it is honoured;
	no issues or contents read is made then.
	Stale workflow definition (issue #11974): under the same stale gate
	(head and base given, stale_workflow_check on), a run whose every failed
	job stopped at "Verify the final-CI merge ref is current" with the
	stale-definition text, apart from the `lint` aggregate at its require
	step, returns "stale_workflow_definition" (stale_definition_run). That
	check runs before the failed-job limit, then confirms with two contents
	GETs that the head and base ci.yml blobs differ (equal: "unverified"), and reads
	annotations for at most MAX_FAILED_JOBS_CLASSIFIED jobs; reads are
	memoised per call, so a run that falls through to the classes above
	never reads a check run twice. Any other shape falls through unchanged.
	Accepted residual: the tested (base-side) blob the text quotes is not
	checked, because the base may have moved since the run. A PR that
	rewrites its own ci.yml can therefore still print matching text. That
	buys at most one capped base sync (FINAL_CI_SWEEP_BASE_SYNC_MAX) and a
	fresh final CI run on the new head, never a merge, secret or permission.
	"""
	stale_enabled = bool(stale_workflow_head) and bool(stale_workflow_base) and stale_workflow_check
	budget_mode = budget_timeout_enabled and bool(stale_workflow_head) and bool(stale_workflow_base)
	# A final-CI run deferred in-run is recognised by its notice even when
	# the budget class is off for the sweep now (issue #10440 review).
	deferral_mode = positive_number(budget_deferral_pr)
	timeout_mode = stale_enabled or budget_mode or deferral_mode
	# Issue #11974: one annotations GET per check run per call, shared by the
	# stale-definition check and the classes below.
	annotation_cache: dict[int, list[dict]] = {}

	def cached_job_annotations(job: dict) -> list[dict]:
		check_run_id = int(CHECK_RUN_URL_PATTERN.search(job["check_run_url"])[1])
		if check_run_id not in annotation_cache:
			annotation_cache[check_run_id] = failure_annotations(repo, check_run_id)
		return annotation_cache[check_run_id]
	try:
		# Issue #12229: the jobs of the given attempt (default 1, the sweep).
		jobs = list_run_jobs(repo, run_id, ignore_job_names, attempt=attempt)
		if any(job["conclusion"] not in BENIGN_JOB_CONCLUSIONS for job in jobs):
			return "genuine"
		failed = [job for job in jobs if job["conclusion"] == "failure"]
		# Issue #11974: checked before the failed-job limit below (a stale
		# definition fails every test job); its reads stay within that limit.
		if stale_enabled and failed and stale_definition_run(jobs, failed, cached_job_annotations):
			# The step name and `::error::` text come from the PR's own tree, so
			# confirm with two contents GETs (head, then base) that the two
			# ci.yml copies differ; equal blobs cannot be stale, and a read
			# error raises into "unverified" below.
			head_blob, _head_text = workflow_file_at_ref(repo, stale_workflow_head)
			# The head SHA is fixed for this run, so every head blob the verify
			# jobs read quoted must be the live one (the base may have moved).
			quoted_head_blobs = {match[1] for annotations in annotation_cache.values() for match in
				(STALE_DEFINITION_MESSAGE.match(item["message"].strip()) for item in annotations) if match}
			if quoted_head_blobs != {head_blob}:
				return "unverified"
			base_blob, _base_text = workflow_file_at_ref(repo, stale_workflow_base)
			return STALE_DEFINITION_VERDICT if head_blob != base_blob else "unverified"
		if not failed or len(failed) > MAX_FAILED_JOBS_CLASSIFIED:
			return "unverified"
		shutdown_ids: set[int] = set()
		action_resolution_ids: set[int] = set()
		checkout_fetch_ids: set[int] = set()
		aggregate_annotations: list[list[dict]] = []
		# Named cancelled jobs, keyed by id so matrix keys matching the same
		# job twice are read once (issue #9146). Collected only; the
		# non-empty shutdown_ids paths below ignore it.
		aggregate_cancelled: dict[int, dict] = {}
		for job in failed:
			annotations = cached_job_annotations(job)
			if job["name"] == CI_AGGREGATE_JOB_NAME:
				aggregate_annotations.append(annotations)
			elif any(runner_loss_message(item["message"]) for item in annotations) \
					and all(runner_loss_message(item["message"])
						or item["message"].strip() == SHUTDOWN_COMPANION_MESSAGE for item in annotations):
				# Any other failure annotation (a failed step's exit code, a
				# test error) means the job also failed for real.
				shutdown_ids.add(job["id"])
			elif action_resolution_enabled and job_ran_no_steps(job) and annotations \
					and all(ACTION_RESOLUTION_MESSAGE.fullmatch(item["message"].strip())
						for item in annotations):
				# Transient action resolution (issue #8471): no step ran, so no
				# PR-controlled step could have written these annotations.
				shutdown_ids.add(job["id"])
				action_resolution_ids.add(job["id"])
			elif checkout_fetch_enabled and job_failed_at_checkout(job) \
					and checkout_fetch_annotations(annotations):
				# Checkout fetch timeout (issue #8671): nothing ran after the
				# checkout step; bounded by the once-per-head rerun cap.
				shutdown_ids.add(job["id"])
				checkout_fetch_ids.add(job["id"])
			else:
				return "genuine"
		for annotations in aggregate_annotations:
			messages = [item["message"].strip() for item in annotations]
			if any(message != GENERIC_STEP_FAILURE and not CI_AGGREGATE_MESSAGE.fullmatch(message)
					for message in messages):
				return "genuine"
			matches = [CI_AGGREGATE_MESSAGE.fullmatch(message) for message in messages]
			matches = [match for match in matches if match]
			if len(matches) != 1:
				return "unverified"
			keys = [key.strip() for key in matches[0][1].split(",")]
			if not keys or any(not key for key in keys):
				return "unverified"
			for key in keys:
				# Successful or skipped matrix siblings (fail-fast: false) are not
				# what made the aggregate key fail; judge only the rest.
				named = [job for job in jobs
					if (job["name"] == key or job["name"].startswith(key + " ("))
					and job["conclusion"] not in ("success", "skipped", "neutral")]
				if not named or any(job["id"] not in shutdown_ids and job["conclusion"] != "cancelled"
						for job in named):
					return "genuine"
				for job in named:
					if job["conclusion"] == "cancelled" and job["id"] not in shutdown_ids:
						aggregate_cancelled[job["id"]] = job
		if not shutdown_ids:
			# Every failed job is the `lint` aggregate: any other failed job
			# already returned "genuine" or joined shutdown_ids.
			if not aggregate_cancelled or (not abandoned_job_enabled and not timeout_mode):
				return "unverified"
			if len(failed) + len(aggregate_cancelled) > MAX_FAILED_JOBS_CLASSIFIED:
				return "unverified"
			abandoned_count = 0
			timeout_jobs: list[dict] = []
			for job in aggregate_cancelled.values():
				annotations = cached_job_annotations(job)
				if shutdown_only_annotations(annotations):
					abandoned_count += 1
				elif timeout_mode and job_cut_off_at_timeout(job, annotations):
					timeout_jobs.append(job)
				else:
					return "genuine"
			if not timeout_jobs:
				return "abandoned" if abandoned_job_enabled else "unverified"
			# Issue #10093: only a run whose failures are all time-limit
			# cut-offs qualifies; anything mixed in keeps today's "genuine".
			timeout_ids = {job["id"] for job in timeout_jobs}
			if abandoned_count \
					or any(job["name"] != CI_AGGREGATE_JOB_NAME and job["id"] not in timeout_ids
						and job["conclusion"] not in ("success", "skipped") for job in jobs) \
					or any(not aggregate_failed_only_at_require_step(job) for job in failed):
				return "genuine"
			limits_agree: bool | None = None
			if stale_enabled:
				stale_verdict, limits_agree = workflow_pair_verdict(
					repo, stale_workflow_head, stale_workflow_base, timeout_jobs)
				if stale_verdict == STALE_WORKFLOW_VERDICT or not budget_mode:
					return stale_verdict
			budget_verdict = budget_timeout_verdict(repo, stale_workflow_head, stale_workflow_base, timeout_jobs,
				limits_agree, budget_issue_cache, details) if budget_mode else "genuine"
			if budget_verdict == "genuine" and deferral_mode:
				# The in-run classifier deferred this run with no marker: honour
				# that decision rather than strand the head (issue #10440 review).
				deferral_jobs = [job for job in jobs if job["name"] == FINAL_CI_FAILED_JOB_NAME
					and job["conclusion"] == "success"]
				if len(deferral_jobs) == 1 and budget_deferral_noticed(repo,
						int(CHECK_RUN_URL_PATTERN.search(deferral_jobs[0]["check_run_url"])[1]), budget_deferral_pr):
					if details is not None:
						subjects = [job["name"].split(" (", 1)[0] for job in timeout_jobs]
						details["budget_jobs"] = list(dict.fromkeys(subjects))
						details["budget_issues"] = []
					return BUDGET_TIMEOUT_VERDICT
			return budget_verdict
		if checkout_fetch_ids:
			return "checkout_fetch"
		return "action_resolution" if action_resolution_ids == shutdown_ids else "shutdown"
	except (ValueError, OSError, subprocess.TimeoutExpired):
		return "unverified"

# Run-level cancel annotations (issue #10131): a hand cancel and a
# `ci-final-pr-<n>` concurrency replacement (`cancel-in-progress: true` for
# workflow_dispatch in ci.yml) cancel the whole run, never one job, so
# classify_cancelled_run treats them like the cancel companion text. A
# `timeout-minutes` annotation still matches none of them.
RUN_CANCELLED_MESSAGES = (
	re.compile(r"The run was canceled by @[A-Za-z0-9][A-Za-z0-9-]*(\[bot\])?\."),
	re.compile(r"Canceling since a higher priority waiting request for '[^'\n]+' exists"),
)


# classify_cancelled_run starts no annotation read later than this many
# seconds after it began: each read may take its 30 s subprocess timeout, so
# the classifier answers "unverified" before scripts/ci_final_status.sh's
# `timeout 90` kills it (issue #10131).
CLASSIFY_CANCELLED_READ_START_LIMIT_SECONDS = 55


def run_cancel_only_annotations(annotations: list[dict]) -> bool:
	# shutdown_only_annotations, plus the run-level cancel texts above.
	return shutdown_only_annotations([item for item in annotations
		if not any(pattern.fullmatch(item["message"].strip()) for pattern in RUN_CANCELLED_MESSAGES)])


def classify_cancelled_run(repo: str, run_id: int, ignore_job_names: tuple[str, ...] = (), attempt: int = 1) -> str:
	"""Return "run_cancelled", "not_cancelled" or "unverified" (issue #10131).

	Answers whether one attempt of a run (default 1) was cancelled as a
	whole rather than cut off by a job's own `timeout-minutes`. Fail
	closed: anything unclear is "unverified", and the caller then posts
	`ci/final=failure` as before.
	- Any job with conclusion `failure` (or one outside
		BENIGN_JOB_CONCLUSIONS): "not_cancelled".
	- No `cancelled` job: "unverified".
	- A `cancelled` job that never started (no step ran and no runner was
		assigned): "run_cancelled". A job timeout cannot produce that: every
		matrix in ci.yml sets `fail-fast: false`, so a job's own timeout never
		cancels a sibling, and a job that needs a timed-out job ends `skipped`,
		not `cancelled`. No annotation is read on this path.
	- Otherwise, at most MAX_FAILED_JOBS_CLASSIFIED cancelled jobs (more is
		"unverified") have their failure annotations read once each; the first
		one with anything other than the runner-shutdown text, "The operation
		was canceled." or a run-level cancel text (RUN_CANCELLED_MESSAGES; a
		`timeout-minutes` cancellation leaves its own annotation) gives
		"not_cancelled"; if none does, "run_cancelled".
	The jobs read is tried twice (one retry after 2 s) before "unverified".
	Reuses list_run_jobs, failure_annotations and shutdown_only_annotations
	unchanged. Annotation text is never logged. No annotation read starts
	after CLASSIFY_CANCELLED_READ_START_LIMIT_SECONDS ("unverified" instead).
	"""
	started_at = time.monotonic()
	try:
		try:
			jobs = list_run_jobs(repo, run_id, ignore_job_names, attempt=attempt)
		except (ValueError, OSError, subprocess.TimeoutExpired):
			# Issue #10131 asks for the jobs read "through gh_retry". gh_retry
			# is a bash helper this Python classifier cannot call, and its
			# rate-limit wait (GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS, default 600 s)
			# cannot fit the `timeout 90` in scripts/ci_final_status.sh, so the
			# read gets one bounded retry here and then fails closed.
			time.sleep(2)
			jobs = list_run_jobs(repo, run_id, ignore_job_names, attempt=attempt)
		if any(job["conclusion"] == "failure" or job["conclusion"] not in BENIGN_JOB_CONCLUSIONS for job in jobs):
			return "not_cancelled"
		cancelled = [job for job in jobs if job["conclusion"] == "cancelled"]
		if not cancelled:
			return "unverified"
		if any(job_ran_no_steps(job) and not positive_number(job.get("runner_id")) for job in cancelled):
			return "run_cancelled"
		if len(cancelled) > MAX_FAILED_JOBS_CLASSIFIED:
			return "unverified"
		for job in cancelled:
			if time.monotonic() - started_at > CLASSIFY_CANCELLED_READ_START_LIMIT_SECONDS:
				return "unverified"
			check_run_id = int(CHECK_RUN_URL_PATTERN.search(job["check_run_url"])[1])
			if not run_cancel_only_annotations(failure_annotations(repo, check_run_id)):
				return "not_cancelled"
		return "run_cancelled"
	except (ValueError, OSError, subprocess.TimeoutExpired):
		return "unverified"


def process(prs: list, repo: str, enabled: bool, dry_run: bool, head_filter: str,
		action_resolution_enabled: bool = True, checkout_fetch_enabled: bool = True,
		abandoned_job_enabled: bool = True, budget_timeout_enabled: bool = True) -> None:
	# One malformed item makes the enumerated set incomplete: do not infer
	# that the remaining entries are the only open PRs on a shared head.
	if any(not isinstance(pr, dict) or not positive_number(pr.get("number"))
			or not isinstance(pr.get("head_sha"), str) or not SHA_PATTERN.fullmatch(pr["head_sha"])
			or not isinstance(pr.get("head_ref"), str) or not isinstance(pr.get("title"), str)
			or not isinstance(pr.get("body"), str) for pr in prs):
		for pr in prs:
			if isinstance(pr, dict):
				decision(pr.get("number"), pr.get("head_sha"), None, "skip", "invalid_snapshot")
			else:
				decision(None, None, None, "skip", "invalid_snapshot")
		return
	eligible = []
	for pr in prs:
		number, sha, ref = pr.get("number"), pr.get("head_sha"), pr.get("head_ref")
		if head_filter and head_filter not in ref:
			decision(number, sha, None, "skip", "filtered")
			continue
		if "[skip ai]" in pr["title"] or skip_ai_body(pr["body"]):
			decision(number, sha, None, "skip", "skip_ai")
			continue
		if not enabled:
			decision(number, sha, None, "skip", "disabled")
			continue
		if repo != SOURCE_REPO:
			decision(number, sha, None, "skip", "unsupported_repo")
			continue
		eligible.append(pr)

	if not eligible:
		return
	try:
		# No CI listing is shared with the review-family active-run cache.
		completed = list_runs(repo, "completed")
		active_now_epoch = int(datetime.now().timestamp())
		active = [
			run
			for status in ACTIVE_STATUSES
			for run in list_runs(repo, status)
			if not _is_wedged_queued(run, active_now_epoch, "ci_cancelled_rerun")
		]
		# Issue #11421: the self-hosted backstop reuses these listings (§14).
		_CI_BACKSTOP_LISTINGS["completed"] = completed
		_CI_BACKSTOP_LISTINGS["active"] = active
		current_heads = {} if dry_run else current_pr_heads(repo)
		if not dry_run:
			# The backstop's completed arm re-runs only a current head (issue #11421).
			_CI_BACKSTOP_LISTINGS["heads"] = current_heads
	except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
		reason = str(exc) if isinstance(exc, ValueError) else "api_unavailable"
		for pr in eligible:
			decision(pr["number"], pr["head_sha"], None, "skip", reason)
		return

	processed_heads: set[str] = set()
	classified = 0
	# One open `ai:ci-budget` issues read per tick at most (issue #10440).
	budget_issue_cache: dict = {}
	for pr in eligible:
		number, sha = pr["number"], pr["head_sha"]
		if not dry_run and current_heads.get(number) != sha:
			decision(number, sha, None, "skip", "superseded_head")
			continue
		if any(isinstance(item, dict) and positive_number(item.get("number")) and item["number"] == number
				and (not isinstance(item.get("head"), dict)
					or not isinstance(item["head"].get("sha"), str)
					or not SHA_PATTERN.fullmatch(item["head"]["sha"]))
				for run in completed if run["event"] == "pull_request" for item in run["pull_requests"]):
			decision(number, sha, None, "skip", "invalid_association")
			continue
		if sha in processed_heads:
			decision(number, sha, None, "skip", "shared_head")
			continue
		matches = [run for run in completed if associated(run, number, sha) or final_ci_associated(run, number, sha)]
		if not matches:
			decision(number, sha, None, "skip", "no_attributable_run")
			continue
		processed_heads.add(sha)
		# created_at orders distinct run IDs; run_attempt belongs to an ID,
		# not the head. A visible retry on *any* ID blocks another POST.
		newest = max((run for run in completed if associated(run, number, sha)
			or dispatch_on_head(run, sha)
			or (run["event"] == "push" and run["head_sha"] == sha
				and run.get("head_branch") == pr["head_ref"])), key=lambda run: (
			datetime.fromisoformat(run["created_at"].replace("Z", "+00:00")).timestamp(), run["id"]
		))
		run_id = newest["id"]
		final_ci = final_ci_associated(newest, number, sha)
		if any(run["run_attempt"] > 1 and (final_ci_associated(run, number, sha) or run["event"] == "push" and run["head_sha"] == sha
				and run.get("head_branch") == pr["head_ref"]
				or run["event"] == "pull_request" and any(isinstance(item, dict) and isinstance(item.get("head"), dict)
					and item["head"].get("sha") == sha for item in run["pull_requests"]))
				for run in completed):
			decision(number, sha, run_id, "skip", "already_retried", final_ci=final_ci)
		elif newest["event"] == "push" and newest.get("head_branch") != pr["head_ref"]:
			decision(number, sha, run_id, "skip", "push_run", final_ci=final_ci)
		elif newest["event"] == "workflow_dispatch" and not final_ci:
			# The head's newest run is a sync-quick, manual or other PR's
			# dispatch: an older full final run is not what CI reports now.
			decision(number, sha, run_id, "skip", "not_final_ci")
		elif newest["conclusion"] not in ("cancelled", "startup_failure", "failure"):
			decision(number, sha, run_id, "skip", "other_conclusion", final_ci=final_ci)
		elif any(associated(run, number, sha) or dispatch_on_head(run, sha)
				or (run["event"] == "push" and run["head_sha"] == sha
					and run.get("head_branch") == pr["head_ref"])
				or (run["event"] == "pull_request" and any(
					isinstance(item, dict) and item.get("number") == number
					and (not isinstance(item.get("head"), dict)
						or not isinstance(item["head"].get("sha"), str)
						or not SHA_PATTERN.fullmatch(item["head"]["sha"]))
					for item in run["pull_requests"]))
				or (run["event"] == "pull_request" and not run["pull_requests"]
					and run.get("head_branch") == pr["head_ref"])
				for run in active):
			decision(number, sha, run_id, "skip", "active_run", final_ci=final_ci)
		elif dry_run:
			decision(number, sha, run_id, "skip", "dry_run", final_ci=final_ci)
		elif newest["conclusion"] == "failure":
			# Runner-shutdown recovery (issue #7109). The completed-run,
			# active-run and open-PR listings above, and the sweep's
			# review-run cache, carry no job or annotation data, so this
			# needs its own reads. They run only for a `failure` candidate
			# that passed every other guard, capped per run and per tick.
			if classified >= MAX_FAILURE_CLASSIFICATIONS_PER_TICK:
				decision(number, sha, run_id, "skip", "runner_shutdown_unverified", final_ci=final_ci)
				continue
			classified += 1
			# Budget-timeout class (issue #10440): needs the PR's base ref
			# (optional snapshot field). The sweep never checks the stale
			# workflow class itself (stale_workflow_check=False).
			base_ref = pr.get("base_ref")
			budget_kwargs: dict = {}
			budget_details: dict = {}
			if budget_timeout_enabled and isinstance(base_ref, str) \
					and STALE_WORKFLOW_REF_PATTERN.fullmatch(base_ref) and ".." not in base_ref \
					and not base_ref.startswith("-"):
				budget_kwargs = {"stale_workflow_head": sha, "stale_workflow_base": base_ref,
					"stale_workflow_check": False, "budget_timeout_enabled": True,
					"budget_issue_cache": budget_issue_cache, "details": budget_details,
					"budget_deferral_pr": number if final_ci else 0}
			elif final_ci:
				# Budget class off for this PR (switch false or no usable
				# base_ref): still honour an in-run deferral notice, which
				# posted no hand-back marker (issue #10440 review).
				budget_kwargs = {"details": budget_details, "budget_deferral_pr": number}
			verdict = classify_runner_shutdown(repo, run_id, action_resolution_enabled=action_resolution_enabled,
				checkout_fetch_enabled=checkout_fetch_enabled, abandoned_job_enabled=abandoned_job_enabled,
				**budget_kwargs)
			if verdict == "genuine":
				decision(number, sha, run_id, "skip", "other_conclusion", final_ci=final_ci)
			elif verdict not in INFRA_VERDICTS:
				decision(number, sha, run_id, "skip", "runner_shutdown_unverified", final_ci=final_ci)
			elif rerun_failed_jobs(repo, run_id):
				decision(number, sha, run_id, "rerun",
					verdict if verdict in ("action_resolution", "checkout_fetch", "abandoned", BUDGET_TIMEOUT_VERDICT)
					else "runner_shutdown",
					final_ci=final_ci)
				if verdict == BUDGET_TIMEOUT_VERDICT:
					print(budget_timeout_log_line(run_id, budget_details, "sweep", "rerun"))
			else:
				decision(number, sha, run_id, "skip", "rerun_refused", final_ci=final_ci)
				if verdict == BUDGET_TIMEOUT_VERDICT:
					print(budget_timeout_log_line(run_id, budget_details, "sweep", "rerun_refused"))
		elif rerun_failed_jobs(repo, run_id):
			decision(number, sha, run_id, "rerun", "cancelled_ci", final_ci=final_ci)
		else:
			decision(number, sha, run_id, "skip", "rerun_refused", final_ci=final_ci)


# --- failures inherited from a red base -------------------------------------
#
# `classify-inherited` answers one question for scripts/review_final_ci_failed.sh:
# did this final CI run fail only on tests that the base branch's own CI is
# already failing on? Such a failure says nothing about the pull request, so
# the caller does not send the head back to review; the review sweep's base
# sync gives it a new final run once the base is green again.
#
# The answer is `inherited` only when every check below holds; anything
# unknown, unreadable or ambiguous answers `own`, which keeps the hand-back.
#   1. The base branch has push CI (main, stable, orchestrator/project-*) and
#      its newest finished push or scheduled run of the workflow is red, by
#      the rule the sweep uses (review_final_ci_sweep_base_ci_red): a red run
#      stays the result until a green run that started after it finished.
#   2. The run has between 1 and INHERITED_MAX_FAILED_JOBS failed jobs
#      (aggregates such as `lint` are ignored) and no cancelled or timed-out
#      job. Each failed job has exactly one failed step. Issue #11340: the cap
#      is 10 (it was 4, which handed back a red-base failure spread over
#      several `orchestrate-poll` and `tests-system-python` shards), and the
#      failed jobs plus their distinct matching base jobs stay within
#      INHERITED_MAX_LOG_READS log reads.
#   3. The red base run has at least one failed job of the same name whose
#      only failed step has the same name. A matrix leg's suffix is ignored
#      (`tests-system-python (8)` matches `tests-system-python (16)`): the
#      same test lands in different shards when the shard count or the test
#      list differs between the two runs (run 46788698933 against main's run
#      46811650319). Cancelled jobs of the base run are ignored.
#   4. Each failed job's log names at least one failing test and fewer than
#      the parser's cap (a capped list may be incomplete), and every test it
#      names is also named by the log of one of those base jobs.
# API reads: one runs listing, two jobs GETs, one log GET per failed job of
# the run and one per matching failed base job (at most
# INHERITED_MAX_LOG_READS log reads; more answer `own reason=failed_job_count`).
#
# Overlap count (issue #11340): an `own` answer may end in ` inherited=<k>`,
# the number of the run's failing tests the red base run also names (each
# test counted once, file::name pairs preferred). `base_not_red` carries
# `inherited=0`; `job_green_on_base` and `test_green_on_base` keep comparing
# the remaining failed jobs that have base matches, within the same bound,
# and keep the first such token. When the count cannot be made complete (a
# later doubt rule, an unreadable log or an incomplete test list on either
# side) the token is printed without the field. Every other `own` token has no field.
INHERITED_MAX_FAILED_JOBS = 10
INHERITED_MAX_LOG_READS = 20
INHERITED_MAX_LOG_BYTES = 64 * 1024 * 1024
INHERITED_BASE_PATTERN = re.compile(r"(?:main|stable|orchestrator/project-[A-Za-z0-9._-]+)\Z")
INHERITED_WORKFLOW_PATTERN = re.compile(r"[A-Za-z0-9._-]+\.ya?ml\Z")
INHERITED_AGGREGATE_JOBS = ("lint", "final-ci-failed", "budget-watch")
# Only lines that can carry a failing-test shape are handed to the parser.
INHERITED_LOG_LINE_HINTS = ("FAIL", "ERROR: test_", 'File "', '"status"')


def _heal_lib() -> object:
	"""scripts/workflow_failure_heal.py from this script's own directory, or None."""
	name = "_ci_cancelled_rerun_workflow_failure_heal"
	if name in sys.modules:
		return sys.modules[name]
	try:
		spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name("workflow_failure_heal.py"))
		if spec is None or spec.loader is None:
			return None
		module = importlib.util.module_from_spec(spec)
		sys.modules[name] = module
		spec.loader.exec_module(module)
	except Exception:
		sys.modules.pop(name, None)
		return None
	if not callable(getattr(module, "extract_failing_tests", None)) or type(getattr(module, "FAILING_TEST_LIMIT", None)) is not int:
		sys.modules.pop(name, None)
		return None
	return module


def _base_ci_runs(repo: str, workflow: str, base: str) -> list[dict]:
	"""The base's finished push and scheduled runs of <workflow>, oldest first.

	One runs listing (the newest 30 completed runs). Cancelled, skipped and
	neutral runs are left out. Raises ValueError when the listing cannot be read.
	"""
	result = subprocess.run(
		["gh", "api", "-X", "GET", f"repos/{repo}/actions/workflows/{workflow}/runs",
			"-f", f"branch={base}", "-f", "status=completed", "-f", "per_page=30"],
		capture_output=True, text=True, timeout=30, check=False,
	)
	if result.returncode != 0:
		raise ValueError("base_runs_unreadable")
	try:
		runs = json.loads(result.stdout).get("workflow_runs")
	except (ValueError, AttributeError) as exc:
		raise ValueError("base_runs_unreadable") from exc
	if not isinstance(runs, list):
		raise ValueError("base_runs_unreadable")
	done = [run for run in runs if isinstance(run, dict) and run.get("event") in ("push", "schedule")
		and run.get("head_branch") == base
		and run.get("conclusion") not in ("cancelled", "skipped", "neutral", "", None)]
	done.sort(key=lambda run: (str(run.get("updated_at") or run.get("created_at") or ""), str(run.get("created_at") or "")))
	return done


def newest_base_run(repo: str, workflow: str, base: str) -> dict | None:
	"""The base's newest finished push or scheduled run (the listing's run object), else None (issue #10925).

	Raises ValueError when the listing cannot be read.
	"""
	done = _base_ci_runs(repo, workflow, base)
	if not done or not positive_number(done[-1].get("id")):
		return None
	return done[-1]


def red_base_run_id(repo: str, workflow: str, base: str) -> int | None:
	"""Id of the red run that currently decides the base's CI state, else None.

	Raises ValueError when the listing cannot be read.
	"""
	done = _base_ci_runs(repo, workflow, base)
	red = next((run for run in reversed(done) if run.get("conclusion") != "success"), None)
	if red is None or not positive_number(red.get("id")):
		return None
	red_done = str(red.get("updated_at") or "")
	for run in done:
		if run.get("conclusion") != "success":
			continue
		first_attempt = type(run.get("run_attempt", 1)) is int and run.get("run_attempt", 1) <= 1
		started = str((run.get("run_started_at") or run.get("created_at") or "") if first_attempt else (run.get("created_at") or ""))
		if red_done and started >= red_done:
			return None
	return int(red["id"])


def _single_failed_step(job: dict) -> str:
	"""Name of the job's only failed step, or "" when it has none or several."""
	steps = _well_formed_steps(job)
	if steps is None:
		return ""
	failed = [step.get("name") for step in steps if step.get("conclusion") == "failure"]
	if len(failed) != 1 or not isinstance(failed[0], str):
		return ""
	return failed[0]


INHERITED_MATRIX_SUFFIX = re.compile(r"\s*\([^()]*\)\Z")


def _job_family(name: str) -> str:
	"""Job name without a trailing matrix suffix such as ` (8)`."""
	return INHERITED_MATRIX_SUFFIX.sub("", name)


def _failed_test_jobs(jobs: list[dict], strict: bool = True) -> dict[str, dict] | None:
	"""Failed jobs by name (aggregates dropped).

	With strict (the pull request's run), None when any other job was
	cancelled or timed out, or two failed jobs share a name: the run is not a
	plain test failure. Without it (the base run), such jobs are left out: a
	red base run often has cancelled jobs, and only its failed ones are compared.
	"""
	failed: dict[str, dict] = {}
	for job in jobs:
		if job["name"] in INHERITED_AGGREGATE_JOBS:
			continue
		if job["conclusion"] in ("success", "skipped", "neutral"):
			continue
		if job["conclusion"] != "failure" or job["name"] in failed:
			if strict:
				return None
			continue
		failed[job["name"]] = job
	return failed


def _job_log_text(repo: str, job_id: int) -> str:
	"""The job's raw log as text (one log GET). Raises ValueError("log_unreadable").

	Job logs carry ANSI colour codes, and the runners' gh refuses such a
	response without `--allow-escape-sequences`.
	"""
	result = subprocess.run(
		["gh", "api", f"repos/{repo}/actions/jobs/{job_id}/logs", "--allow-escape-sequences"],
		capture_output=True, timeout=60, check=False,
	)
	if result.returncode != 0 or len(result.stdout) > INHERITED_MAX_LOG_BYTES:
		raise ValueError("log_unreadable")
	return result.stdout.decode("utf-8", errors="replace")


def _job_failing_found(repo: str, job_id: int, heal: object) -> dict:
	"""extract_failing_tests result for the job's log. Raises ValueError when unreadable."""
	result = subprocess.run(
		["gh", "api", f"repos/{repo}/actions/jobs/{job_id}/logs", "--allow-escape-sequences"],
		capture_output=True, timeout=60, check=False,
	)
	if result.returncode != 0 or len(result.stdout) > INHERITED_MAX_LOG_BYTES:
		raise ValueError("log_unreadable")
	text = result.stdout.decode("utf-8", errors="replace")
	kept = "\n".join(line for line in text.split("\n") if any(hint in line for hint in INHERITED_LOG_LINE_HINTS))
	found = heal.extract_failing_tests(kept)
	return found if isinstance(found, dict) else {}


def job_failing_tests(repo: str, job_id: int, heal: object, unexplained: re.Pattern | None = None) \
		-> tuple[set[str], bool]:
	"""(failing test ids the job log names, list complete). Raises ValueError when unreadable.

	`unexplained` (classify-delta-own, issue #10916): when it matches the raw
	log, a failure the parser cannot name is present and the list is reported
	incomplete.
	"""
	text = _job_log_text(repo, job_id)
	kept = "\n".join(line for line in text.split("\n") if any(hint in line for hint in INHERITED_LOG_LINE_HINTS))
	found = heal.extract_failing_tests(kept)
	names, pairs = list(found.get("names") or []), list(found.get("pairs") or [])
	complete = len(names) < heal.FAILING_TEST_LIMIT and len(pairs) < heal.FAILING_TEST_LIMIT
	if unexplained is not None and unexplained.search(text):
		complete = False
	return set(names) | set(pairs), complete


def classify_inherited(repo: str, run_id: int, base: str, workflow: str, attempt: int = 1) -> str:
	"""`inherited base_run=<id> tests=<n>` or `own reason=<token>[ inherited=<k>]` (see the block comment above)."""
	if not INHERITED_BASE_PATTERN.match(base) or ".." in base:
		return "own reason=base_without_push_ci"
	# Issue #11340: the first job_green_on_base / test_green_on_base token; the
	# comparison goes on to count the inherited tests. A later doubt answers
	# this token without the count, as before the count existed.
	first_own_reason = ""
	try:
		base_run = red_base_run_id(repo, workflow, base)
		if base_run is None:
			return "own reason=base_not_red inherited=0"
		if base_run == run_id:
			return "own reason=same_run"
		# The caller's own job is still running; list_run_jobs rejects an unfinished job.
		failed = _failed_test_jobs(list_run_jobs(repo, run_id, ignore_job_names=("final-ci-failed",), attempt=attempt))
		if failed is None:
			return "own reason=non_test_failure"
		if not failed or len(failed) > INHERITED_MAX_FAILED_JOBS:
			return "own reason=failed_job_count"
		base_failed = _failed_test_jobs(_latest_attempt_jobs(repo, base_run), strict=False) or {}
		# Base jobs that can vouch for each failed job: same family, same failed step.
		matches: dict[str, list[dict]] = {}
		base_job_ids: set[int] = set()
		for name, job in failed.items():
			step = _single_failed_step(job)
			if not step:
				return f"own reason={first_own_reason or 'failed_step_count'}"
			matches[name] = [base_job for base_name, base_job in base_failed.items()
				if _job_family(base_name) == _job_family(name) and _single_failed_step(base_job) == step]
			if not matches[name]:
				first_own_reason = first_own_reason or "job_green_on_base"
				continue
			base_job_ids.update(int(base_job["id"]) for base_job in matches[name])
		if len(failed) + len(base_job_ids) > INHERITED_MAX_LOG_READS:
			return f"own reason={first_own_reason or 'failed_job_count'}"
		heal = _heal_lib()
		if heal is None:
			return f"own reason={first_own_reason or 'parser_unavailable'}"
		base_tests_by_job: dict[int, tuple[set[str], bool]] = {}
		total = 0
		inherited_overlap = 0
		# A base list cut at FAILING_TEST_LIMIT can only undercount the overlap,
		# so the ` inherited=<k>` field is left out (the verdict stays as is).
		overlap_complete = True
		for name, job in failed.items():
			if not matches[name]:
				continue
			tests, complete = job_failing_tests(repo, int(job["id"]), heal)
			if not tests or not complete:
				return f"own reason={first_own_reason or 'tests_unknown'}"
			base_tests: set[str] = set()
			for base_job in matches[name]:
				base_id = int(base_job["id"])
				if base_id not in base_tests_by_job:
					base_tests_by_job[base_id] = job_failing_tests(repo, base_id, heal)
				base_tests |= base_tests_by_job[base_id][0]
				overlap_complete = overlap_complete and base_tests_by_job[base_id][1]
			if not tests <= base_tests:
				first_own_reason = first_own_reason or "test_green_on_base"
			# A pytest line yields a name and a file::name pair for one test; count it once.
			shared_tests = tests & base_tests
			inherited_overlap += len({test for test in shared_tests if "::" in test}) or len(shared_tests)
			total += len({test for test in tests if "::" in test}) or len(tests)
	except (ValueError, OSError, subprocess.TimeoutExpired):
		return f"own reason={first_own_reason or 'read_failed'}"
	if first_own_reason:
		if not overlap_complete:
			return f"own reason={first_own_reason}"
		return f"own reason={first_own_reason} inherited={inherited_overlap}"
	return f"inherited base_run={base_run} tests={total}"


def _latest_attempt_jobs(repo: str, run_id: int) -> list[dict]:
	"""Jobs of the run's latest attempt (`filter=latest`), validated like list_run_jobs."""
	result = subprocess.run(
		["gh", "api", "-X", "GET", f"repos/{repo}/actions/runs/{run_id}/jobs", "-f", "filter=latest", "-f", "per_page=100"],
		capture_output=True, text=True, timeout=30, check=False,
	)
	if result.returncode != 0:
		raise ValueError("jobs_unreadable")
	try:
		jobs = json.loads(result.stdout).get("jobs")
	except (ValueError, AttributeError) as exc:
		raise ValueError("jobs_unreadable") from exc
	if not isinstance(jobs, list) or len(jobs) >= 100:
		raise ValueError("jobs_unreadable")
	for job in jobs:
		if not isinstance(job, dict) or not positive_number(job.get("id")) or not isinstance(job.get("name"), str) \
				or not isinstance(job.get("conclusion"), str):
			raise ValueError("jobs_unreadable")
	return jobs


def classify_inherited_cli(argv: list[str]) -> int:
	"""`classify-inherited --repo <o/r> --run-id <id> --base <ref> [--workflow <file>] [--attempt <n>]`.

	Prints one line, the classify_inherited verdict, and returns 0. Bad
	arguments print `own reason=invalid_input`.
	"""
	values = {"--repo": "", "--run-id": "", "--base": "", "--workflow": "ci.yml", "--attempt": "1"}
	args = list(argv)
	while args:
		flag = args.pop(0)
		if flag not in values or not args:
			print("own reason=invalid_input")
			return 0
		values[flag] = args.pop(0)
	if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", values["--repo"]) or ".." in values["--repo"] \
			or not re.fullmatch(r"[1-9][0-9]*", values["--run-id"]) \
			or not re.fullmatch(r"[1-9][0-9]{0,3}", values["--attempt"]) \
			or not INHERITED_WORKFLOW_PATTERN.match(values["--workflow"]) or ".." in values["--workflow"]:
		print("own reason=invalid_input")
		return 0
	print(classify_inherited(values["--repo"], int(values["--run-id"]), values["--base"], values["--workflow"],
		attempt=int(values["--attempt"])))
	return 0


# failing-test-files (issue #11000): the review-blocked judge's base-sync try
# names the test files that failed on a red head, so it can tell whether the
# base branch changed one of them. Bounds: at most 3 job logs
# (FAILING_TEST_FILES_MAX_JOBS) and at most 2 jobs listings, the latter only
# when no job id is given. Log text is untrusted: only paths matching
# FAILING_TEST_FILE_PATTERN (no `..`) are printed, and the caller compares
# them for exact equality with GitHub's compare file list.
FAILING_TEST_FILES_MAX_JOBS = 3
FAILING_TEST_FILES_MAX_RUNS = 2
FAILING_TEST_FILE_PATTERN = re.compile(r"tests/[A-Za-z0-9_./-]+\.py\Z")
FAILING_TEST_FILES_ID_PATTERN = re.compile(r"[1-9][0-9]{0,19}\Z")


def _failing_test_file(item: object) -> str:
	"""The `tests/...py` file part of a failing-test entry, else ""."""
	path = str(item or "").split("::", 1)[0].strip()
	if FAILING_TEST_FILE_PATTERN.match(path) and ".." not in path:
		return path
	return ""


def failing_test_files_cli(argv: list[str]) -> int:
	"""`failing-test-files --repo <o/r> [--job-id <id>]... [--run-id <id>]...`.

	Prints each distinct failing `tests/...py` file (sorted) on stdout and one
	`FAILING_TEST_FILES jobs=<n> unreadable=<n> files=<n>` line on stderr.
	With job ids, reads at most 3 of their logs; otherwise lists the latest
	attempt of at most 2 runs and reads the logs of at most 3 failed,
	non-aggregate jobs. Always returns 0; invalid input or a missing parser
	prints nothing on stdout.
	"""
	repo = ""
	job_ids: list[int] = []
	run_ids: list[int] = []
	args = list(argv)
	while args:
		flag = args.pop(0)
		if flag not in ("--repo", "--job-id", "--run-id") or not args:
			print("FAILING_TEST_FILES jobs=0 unreadable=0 files=0 reason=invalid_input", file=sys.stderr)
			return 0
		value = args.pop(0)
		if flag == "--repo":
			repo = value
			continue
		if not FAILING_TEST_FILES_ID_PATTERN.match(value):
			print("FAILING_TEST_FILES jobs=0 unreadable=0 files=0 reason=invalid_input", file=sys.stderr)
			return 0
		target = job_ids if flag == "--job-id" else run_ids
		if int(value) not in target:
			target.append(int(value))
	if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo) or ".." in repo:
		print("FAILING_TEST_FILES jobs=0 unreadable=0 files=0 reason=invalid_input", file=sys.stderr)
		return 0
	heal = _heal_lib()
	if heal is None:
		print("FAILING_TEST_FILES jobs=0 unreadable=0 files=0 reason=parser_unavailable", file=sys.stderr)
		return 0
	selected = job_ids[:FAILING_TEST_FILES_MAX_JOBS]
	unreadable = 0
	if not selected:
		for run_id in run_ids[:FAILING_TEST_FILES_MAX_RUNS]:
			try:
				failed = _failed_test_jobs(_latest_attempt_jobs(repo, run_id), strict=False) or {}
			except (ValueError, OSError, subprocess.TimeoutExpired):
				unreadable += 1
				continue
			for job in failed.values():
				if len(selected) >= FAILING_TEST_FILES_MAX_JOBS:
					break
				if int(job["id"]) not in selected:
					selected.append(int(job["id"]))
	files: set[str] = set()
	for job_id in selected:
		try:
			found = _job_failing_found(repo, job_id, heal)
		except (ValueError, OSError, subprocess.TimeoutExpired):
			unreadable += 1
			continue
		for key in ("files", "pairs"):
			for item in found.get(key) or []:
				path = _failing_test_file(item)
				if path:
					files.add(path)
	for path in sorted(files):
		print(path)
	print(f"FAILING_TEST_FILES jobs={len(selected)} unreadable={unreadable} files={len(files)}", file=sys.stderr)
	return 0


# `classify-delta-own` answers one question for scripts/review_final_ci_failed.sh
# (issue #10916): did this failed delta final CI run (`CI [pr:<n>] [delta]`)
# fail only on tests the pull request itself adds or changes? Then the full
# run would fail the same way, so the caller sends the head back to review at
# once instead of dispatching the full suite.
#
# The answer is `own_tests tests=<n>` only when every check below holds;
# anything unknown, unreadable or ambiguous answers `not_own reason=<token>`,
# which keeps today's full run.
#   1. The run has between 1 and DELTA_OWN_MAX_FAILED_JOBS failed jobs
#      (aggregates such as `lint` are ignored) and no cancelled or timed-out
#      job (`non_test_failure`, `failed_job_count`, `jobs_unreadable`).
#   2. Each failed job's log names at least one failing test and fewer than
#      the parser's cap (`no_tests`, `tests_incomplete`, `log_unreadable`); no
#      log read starts after DELTA_OWN_READ_START_LIMIT_SECONDS (`time_budget`).
#      A job that names no test and whose only failed step is not a test step
#      (no `test` in its name, or ci.yml's "Select the delta tests" step)
#      answers `non_test_failure`.
#      A log that shows a failure the parser cannot name answers
#      `tests_incomplete` (DELTA_OWN_UNEXPLAINED): a pytest `ERROR` summary or
#      collection line, a pytest summary counting errors, a delta shard that
#      ran out of time, a delta runner that also ran standalone script or
#      shell tests (scripts/ci_main_delta.sh folds their exit codes into the
#      job's without naming the failing test), or a pytest `INTERNALERROR>`
#      or `Interrupted: ` line.
#   3. The pull request's files (`pulls/<n>/files`, exactly ceil(changed/100)
#      pages, at most DELTA_OWN_MAX_FILE_PAGES) read completely
#      (`too_many_files`, `files_unreadable`), and every added or modified
#      `tests/**.py` file has a patch (`patch_unavailable`).
#   4. Every failing test is the PR's own: its bare name (after the last
#      `::`, any `[param]` removed) is defined as `def <name>(` on a `+` line
#      of that id's own file's patch (of any of those patches for an id
#      without a file), or its `file::name` id names an added test file.
#      Otherwise `foreign_test name=<first foreign id, sanitised>`.
# API reads: one jobs GET, one log GET per failed job (at most
# DELTA_OWN_MAX_FAILED_JOBS) and up to DELTA_OWN_MAX_FILE_PAGES
# `pulls/<n>/files` pages (one page when the PR has 100 files or fewer).
DELTA_OWN_MAX_FAILED_JOBS = 4
DELTA_OWN_MAX_FILE_PAGES = 3
DELTA_OWN_READ_START_LIMIT_SECONDS = 55
DELTA_OWN_DEF_PATTERN = re.compile(r"^\+[ \t]*(?:async[ \t]+)?def[ \t]+([A-Za-z_][A-Za-z0-9_]*)[ \t]*\(", re.MULTILINE)
DELTA_OWN_PARAM_SUFFIX = re.compile(r"\[.*\]\Z")
DELTA_OWN_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
DELTA_OWN_NAME_UNSAFE = re.compile(r"[^A-Za-z0-9_:./\[\]-]")
DELTA_OWN_UNEXPLAINED = re.compile(
	r"^(?:\S+Z[ \t])?ERROR[ \t]+(?:collecting[ \t]+)?tests/"
	r"|\b[1-9][0-9]* errors?\b[^\n]*\bin [0-9.]+s\b"
	r"|Delta test shard \S+ ran out of time"
	r"|CI_MAIN_DELTA mode=run_tests outcome=start [^\n]*\b(?:script=[1-9][0-9]*|shell=[1-9][0-9]*)\b"
	r"|INTERNALERROR>"
	r"|Interrupted: ",
	re.MULTILINE,
)


def _delta_own_bare_name(test_id: str) -> str:
	"""Test function name of a failing-test id (`file::Class::name[param]` -> `name`), or ""."""
	bare = DELTA_OWN_PARAM_SUFFIX.sub("", test_id.rsplit("::", 1)[-1])
	return bare if DELTA_OWN_IDENTIFIER.match(bare) else ""


def pr_test_file_changes(repo: str, pr: int, changed_files: int) -> tuple[dict[str, set[str]], set[str]]:
	"""({test file: function names defined on `+` lines of its patch}, test files the PR adds).

	Raises ValueError("too_many_files" | "files_unreadable" | "patch_unavailable").
	"""
	if changed_files > DELTA_OWN_MAX_FILE_PAGES * 100:
		raise ValueError("too_many_files")
	defined: dict[str, set[str]] = {}
	added: set[str] = set()
	seen = 0
	for page in range(1, (changed_files + 99) // 100 + 1):
		result = subprocess.run(
			["gh", "api", "-X", "GET", f"repos/{repo}/pulls/{pr}/files", "-f", "per_page=100", "-f", f"page={page}"],
			capture_output=True, text=True, timeout=30, check=False,
		)
		if result.returncode != 0:
			raise ValueError("files_unreadable")
		try:
			entries = json.loads(result.stdout)
		except ValueError as exc:
			raise ValueError("files_unreadable") from exc
		if not isinstance(entries, list):
			raise ValueError("files_unreadable")
		seen += len(entries)
		for entry in entries:
			if not isinstance(entry, dict) or not isinstance(entry.get("filename"), str):
				raise ValueError("files_unreadable")
			filename, status = entry["filename"], entry.get("status")
			if not filename.startswith("tests/") or not filename.endswith(".py") or ".." in filename \
					or status not in ("added", "modified"):
				continue
			patch = entry.get("patch")
			if not isinstance(patch, str):
				raise ValueError("patch_unavailable")
			defined.setdefault(filename, set()).update(DELTA_OWN_DEF_PATTERN.findall(patch))
			if status == "added":
				added.add(filename)
	if seen != changed_files:
		raise ValueError("files_unreadable")
	return defined, added


def _delta_own_detail(repo: str, run_id: int, pr: int, changed_files: int, attempt: int = 1) \
		-> tuple[str, dict[str, dict], dict[str, set[str]]]:
	"""(classify_delta_own verdict, failed jobs by name, failing tests by failed job name).

	The two dicts are as far as the analysis got: complete for every failed
	job whenever the verdict is `not_own reason=foreign_test ...` or
	`own_tests ...` (classify-delta-foreign, issue #10925, reuses them so the
	run's own jobs and logs are read once).
	"""
	started_at = time.monotonic()
	failed: dict[str, dict] = {}
	tests_by_name: dict[str, set[str]] = {}
	try:
		try:
			listed = _failed_test_jobs(list_run_jobs(repo, run_id, ignore_job_names=("final-ci-failed",), attempt=attempt))
		except ValueError:
			return "not_own reason=jobs_unreadable", failed, tests_by_name
		if listed is None:
			return "not_own reason=non_test_failure", failed, tests_by_name
		failed = listed
		if not failed or len(failed) > DELTA_OWN_MAX_FAILED_JOBS:
			return "not_own reason=failed_job_count", failed, tests_by_name
		heal = _heal_lib()
		if heal is None:
			return "not_own reason=parser_unavailable", failed, tests_by_name
		tests_by_job: list[set[str]] = []
		for job_name, job in failed.items():
			if time.monotonic() - started_at > DELTA_OWN_READ_START_LIMIT_SECONDS:
				return "not_own reason=time_budget", failed, tests_by_name
			try:
				tests, complete = job_failing_tests(repo, int(job["id"]), heal, unexplained=DELTA_OWN_UNEXPLAINED)
			except ValueError:
				return "not_own reason=log_unreadable", failed, tests_by_name
			if not tests:
				# A job whose only failed step is not a test step is a non-test
				# failure (lint, build, setup); a test step naming no test is `no_tests`.
				# ci.yml's "Select the delta tests" step selects but runs no tests.
				delta_own_failed_step = _single_failed_step(job).lower()
				if "test" not in delta_own_failed_step or delta_own_failed_step.startswith("select "):
					return "not_own reason=non_test_failure", failed, tests_by_name
				return "not_own reason=no_tests", failed, tests_by_name
			if not complete:
				return "not_own reason=tests_incomplete", failed, tests_by_name
			tests_by_job.append(tests)
			tests_by_name[job_name] = tests
		try:
			defined, added = pr_test_file_changes(repo, pr, changed_files)
		except ValueError as exc:
			reason = str(exc)
			if reason not in ("too_many_files", "files_unreadable", "patch_unavailable"):
				reason = "files_unreadable"
			return f"not_own reason={reason}", failed, tests_by_name
		defined_anywhere = set().union(*defined.values()) if defined else set()
		total = 0
		for tests in tests_by_job:
			# A pytest line yields `file::name` and the bare `name`; the bare id
			# is the PR's own when its pair is (a test in a file the PR adds).
			own_pair_names = {_delta_own_bare_name(test) for test in tests
				if "::" in test and test.split("::", 1)[0] in added}
			for test in sorted(tests):
				bare = _delta_own_bare_name(test)
				if "::" in test:
					# A file-qualified id is matched against its own file only.
					test_file = test.split("::", 1)[0]
					if test_file in added or (bare and bare in defined.get(test_file, ())):
						continue
				elif bare and (bare in defined_anywhere or bare in own_pair_names):
					continue
				name = DELTA_OWN_NAME_UNSAFE.sub("", test)[:120]
				return f"not_own reason=foreign_test name={name}", failed, tests_by_name
			# A pytest line yields a name and a file::name pair for one test; count it once.
			total += len({test for test in tests if "::" in test}) or len(tests)
	except (OSError, subprocess.TimeoutExpired):
		return "not_own reason=read_failed", failed, tests_by_name
	return f"own_tests tests={total}", failed, tests_by_name


def classify_delta_own(repo: str, run_id: int, pr: int, changed_files: int, attempt: int = 1) -> str:
	"""`own_tests tests=<n>` or `not_own reason=<token>` (see the block comment above)."""
	return _delta_own_detail(repo, run_id, pr, changed_files, attempt=attempt)[0]


def classify_delta_own_cli(argv: list[str]) -> int:
	"""`classify-delta-own --repo <o/r> --run-id <id> --pr <n> --changed-files <n> [--attempt <n>]`.

	Prints one line, the classify_delta_own verdict, and returns 0. Bad
	arguments print `not_own reason=invalid_input`.
	"""
	values = {"--repo": "", "--run-id": "", "--pr": "", "--changed-files": "", "--attempt": "1"}
	args = list(argv)
	while args:
		flag = args.pop(0)
		if flag not in values or not args:
			print("not_own reason=invalid_input")
			return 0
		values[flag] = args.pop(0)
	if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", values["--repo"]) or ".." in values["--repo"] \
			or not re.fullmatch(r"[1-9][0-9]*", values["--run-id"]) \
			or not re.fullmatch(r"[1-9][0-9]*", values["--pr"]) \
			or not re.fullmatch(r"[0-9]{1,5}", values["--changed-files"]) \
			or not re.fullmatch(r"[1-9][0-9]{0,3}", values["--attempt"]):
		print("not_own reason=invalid_input")
		return 0
	print(classify_delta_own(values["--repo"], int(values["--run-id"]), int(values["--pr"]),
		int(values["--changed-files"]), attempt=int(values["--attempt"])))
	return 0


# `classify-delta-foreign` (issue #10925) extends classify-delta-own for
# scripts/review_final_ci_failed.sh: a failed delta final CI run that failed
# on a test the pull request does not add or change (`foreign_test`) gets one
# re-run of its failed jobs instead of the full suite when the base branch's
# own CI ran every failing test green, and goes back to review when that
# re-run (attempt 2) fails again.
#
# It runs the classify-delta-own analysis in the same process (the run's jobs
# and logs are read once) and prints exactly one line:
#   - `own_tests tests=<n>` and every `not_own reason=<token>` other than
#     `foreign_test` verbatim (the #10916 answers, unchanged);
#   - `rerun tests=<n> base_run=<id>` on attempt 1 and
#     `handback tests=<n> base_run=<id>` on attempt 2 or later, when every
#     check below holds;
#   - otherwise `full_run reason=<token>`, which keeps today's full run.
# Checks, in order:
#   1. The base is a branch with push CI (INHERITED_BASE_PATTERN) and has a
#      finished push or scheduled run of <workflow> (`base_missing`); the
#      newest one is used, and it must have concluded `success` (`base_red`:
#      a red or missing base keeps the full run).
#   2. Full-suite base: when that run is scheduled, or no job of the delta
#      selection (DELTA_FOREIGN_DELTA_JOB_PREFIX) ran in it, or the delta job
#      asked for the full suite (`full_required=true`: every job of
#      DELTA_FOREIGN_FULL_SUITE_JOB_FAMILIES ran in the same run), it ran the
#      full suite, which runs every test file (tests/test_ci_wires_every_test_file.py).
#      Its CI pytest calls use `-q`, which names no passing test, so its green
#      result is the evidence: every non-skipped job must have succeeded
#      (`base_red_for_test`) and at least one must have run
#      (`test_not_in_base`). A `foreign_test` is defined on a line the pull
#      request does not change, so the base has it. No base log is read.
#   3. Otherwise (a push run that ran only the delta selection), each failed
#      job of the run has a non-skipped job of the same name in that base run,
#      else the non-skipped jobs of its matrix family (`_job_family`); none
#      answers `test_not_in_base`. A matched job that did not succeed answers
#      `base_red_for_test`. More than DELTA_FOREIGN_MAX_BASE_LOGS matched jobs
#      answer `test_not_in_base`.
#   4. Each matched job's log reads (`log_unreadable`); no base log read
#      starts after DELTA_FOREIGN_READ_START_LIMIT_SECONDS (`time_budget`).
#   5. Every failing test is named as passed by those logs
#      (DELTA_FOREIGN_PASS_PATTERNS: the script runner's `PASS <name>`, a JSON
#      `"status": "pass"` record, pytest or unittest verbose) and never as
#      failed (`base_red_for_test`); a test with no pass line answers
#      `test_not_in_base`. A `file::name` id needs that exact pair, or its bare
#      name passed with no pass line binding that name to another file.
#   6. On attempt 2 or later, every failing test must also have failed on
#      attempt 1 of the same run ("fails again on the same tests"); a new
#      failing test answers `tests_changed`. Attempt 1's failed jobs and logs
#      are read again for this (one jobs GET and at most
#      DELTA_OWN_MAX_FAILED_JOBS log GETs, attempt 2 or later only).
# Read errors answer `full_run reason=read_failed`.
# API reads beyond classify-delta-own: one base runs listing, one base jobs
# GET and at most DELTA_FOREIGN_MAX_BASE_LOGS base log GETs (none for a
# full-suite base), plus the attempt-1 reads of check 6.
#
# The re-run itself cannot be requested from inside the run (GitHub refuses
# to re-run a run that is still in progress, and `final-ci-failed` is part of
# it). The in-run job writes DELTA_FOREIGN_RERUN_NOTICE as a `::notice::` on
# the `final-ci-failed` job instead, and `delta-foreign-rerun` sends the
# `rerun-failed-jobs` POST from _pr_ensure_final_ci (scripts/pr_checks_lib.sh)
# once the run has finished, at the point that would otherwise dispatch the
# full run, and from the merge-lease eligibility check, so a lease holder is
# not revoked while its deferred re-run is still unsent. Keep the text in
# sync with scripts/review_final_ci_failed.sh.
DELTA_FOREIGN_MAX_BASE_LOGS = 4
DELTA_FOREIGN_DELTA_JOB_PREFIX = "tests-main-delta"
# The test jobs ci.yml gates on `needs.tests-main-delta.outputs.full_required
# == 'true'` on a push to main (check 2): when every one of them ran, the delta
# job asked for the full suite and the run is a full-suite run. A family
# missing from a run (renamed or removed) keeps the log path (the safe side).
DELTA_FOREIGN_FULL_SUITE_JOB_FAMILIES = ("tests-hooks-and-orchestrator", "tests-heal-plan-and-validation",
	"tests-promote-stall-and-review", "tests-release-and-log-analysis", "orchestrate-poll",
	"tests-system-python", "tests-sandbox-python")
DELTA_FOREIGN_READ_START_LIMIT_SECONDS = 80
DELTA_FOREIGN_RERUN_NOTICE = ("The delta final CI run for PR #{number} failed only on tests that pass on its "
	"base branch; the next final-CI check re-runs its failed jobs once instead of dispatching the full suite.")
DELTA_FOREIGN_LOG_TIMESTAMP = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+Z[ \t]?", re.MULTILINE)
# Each pattern's groups are (file or None, test name); the name drops any
# `[param]` suffix and class, like workflow_failure_heal.extract_failing_tests.
DELTA_FOREIGN_PASS_PATTERNS = (
	re.compile(r"^[ \t]*PASS[ \t]+()(test_[A-Za-z0-9_]{1,160})\b", re.MULTILINE),
	re.compile(r'"test_name"\s*:\s*"()(test_[A-Za-z0-9_]{1,160})(?:\[[^"\]]{0,200}\])?"\s*,\s*"status"\s*:\s*"pass"'),
	re.compile(r'"status"\s*:\s*"pass"\s*,\s*"test_name"\s*:\s*"()(test_[A-Za-z0-9_]{1,160})(?:\[[^"\]]{0,200}\])?"'),
	re.compile(r"^[ \t]*(tests/[A-Za-z0-9_./-]{1,200}\.py)::(?:[A-Za-z_][A-Za-z0-9_]{0,160}::)?"
		r"(test_[A-Za-z0-9_]{1,160})(?:\[[^\]\n]{0,200}\])?[ \t]+PASSED\b", re.MULTILINE),
	re.compile(r"^[ \t]*()(test_[A-Za-z0-9_]{1,160}) \([A-Za-z0-9_.]{1,300}\)(?: \.\.\.)? ok[ \t]*$", re.MULTILINE),
)


def job_test_outcomes(repo: str, job_id: int, heal: object) -> tuple[set[str], set[str], set[str]]:
	"""(passed bare names, passed `file::name` pairs, failing test ids) from one job log read.

	Raises ValueError("log_unreadable"). The log is untrusted text: it is
	only matched against the bounded patterns above and never printed.
	"""
	text = _job_log_text(repo, job_id)
	cleaned = DELTA_FOREIGN_LOG_TIMESTAMP.sub("", text)
	passed_bare: set[str] = set()
	passed_pairs: set[str] = set()
	for pattern in DELTA_FOREIGN_PASS_PATTERNS:
		for match in pattern.finditer(cleaned):
			test_file, name = match.group(1), match.group(2)
			passed_bare.add(name)
			if test_file:
				passed_pairs.add(f"{test_file}::{name}")
	kept = "\n".join(line for line in text.split("\n") if any(hint in line for hint in INHERITED_LOG_LINE_HINTS))
	found = heal.extract_failing_tests(kept)
	failed_ids = set(found.get("names") or []) | set(found.get("pairs") or [])
	return passed_bare, passed_pairs, failed_ids


def _delta_foreign_test_on_base(test: str, passed_bare: set[str], passed_pairs: set[str], failed_ids: set[str]) -> str:
	""""passed", "red" or "absent" for one failing test id against the base logs."""
	bare = _delta_own_bare_name(test)
	if not bare:
		return "absent"
	if test in failed_ids or bare in failed_ids or any(item.rsplit("::", 1)[-1] == bare for item in failed_ids):
		return "red"
	if "::" in test:
		pair = f"{test.split('::', 1)[0]}::{bare}"
		if pair in passed_pairs:
			return "passed"
		if bare in passed_bare and not any(item.rsplit("::", 1)[-1] == bare for item in passed_pairs):
			return "passed"
		return "absent"
	return "passed" if bare in passed_bare else "absent"


def _delta_foreign_attempt_one_tests(repo: str, run_id: int, heal: object, started_at: float) -> set[str] | str:
	"""Failing test ids of attempt 1 of the run (every failed job), else a `full_run` reason token.

	One jobs GET and at most DELTA_OWN_MAX_FAILED_JOBS log GETs (issue #10925,
	check 6). A failed job list the parser cannot name completely answers
	`tests_changed`, so only a fully named attempt 1 can vouch for attempt 2.
	"""
	try:
		listed = _failed_test_jobs(list_run_jobs(repo, run_id, ignore_job_names=(FINAL_CI_FAILED_JOB_NAME,), attempt=1))
	except ValueError:
		return "log_unreadable"
	if not listed or len(listed) > DELTA_OWN_MAX_FAILED_JOBS:
		return "tests_changed"
	found: set[str] = set()
	for job in listed.values():
		if time.monotonic() - started_at > DELTA_FOREIGN_READ_START_LIMIT_SECONDS:
			return "time_budget"
		try:
			tests, complete = job_failing_tests(repo, int(job["id"]), heal, unexplained=DELTA_OWN_UNEXPLAINED)
		except ValueError:
			return "log_unreadable"
		if not tests or not complete:
			return "tests_changed"
		found |= tests
	return found


def classify_delta_foreign(repo: str, run_id: int, pr: int, changed_files: int, base: str,
		workflow: str = "ci.yml", attempt: int = 1) -> str:
	"""One verdict line (see the block comment above)."""
	started_at = time.monotonic()
	verdict, failed, tests_by_name = _delta_own_detail(repo, run_id, pr, changed_files, attempt=attempt)
	if not verdict.startswith("not_own reason=foreign_test"):
		return verdict
	if not failed or set(failed) != set(tests_by_name):
		return "full_run reason=tests_incomplete"
	if not INHERITED_BASE_PATTERN.match(base) or ".." in base:
		return "full_run reason=base_missing"
	try:
		try:
			base_info = newest_base_run(repo, workflow, base)
		except ValueError:
			return "full_run reason=base_missing"
		if base_info is None or int(base_info["id"]) == run_id:
			return "full_run reason=base_missing"
		base_run = int(base_info["id"])
		# A red base keeps the full run (issue #10925: "main's run is red or missing").
		if base_info.get("conclusion") != "success":
			return "full_run reason=base_red"
		try:
			base_jobs = [job for job in _latest_attempt_jobs(repo, base_run)
				if job["name"] not in INHERITED_AGGREGATE_JOBS]
		except ValueError:
			return "full_run reason=base_missing"
		ran_jobs = [job for job in base_jobs if job["conclusion"] != "skipped"]
		heal = _heal_lib()
		if heal is None:
			return "full_run reason=read_failed"
		total = 0
		ran_families = {_job_family(job["name"]) for job in ran_jobs}
		full_suite = base_info.get("event") == "schedule" \
			or not any(job["name"].startswith(DELTA_FOREIGN_DELTA_JOB_PREFIX) for job in ran_jobs) \
			or all(family in ran_families for family in DELTA_FOREIGN_FULL_SUITE_JOB_FAMILIES)
		if full_suite:
			# Check 2: a green full-suite run vouches for every test it runs.
			if not ran_jobs:
				return "full_run reason=test_not_in_base"
			if any(job["conclusion"] != "success" for job in ran_jobs):
				return "full_run reason=base_red_for_test"
			for tests in tests_by_name.values():
				# A pytest line yields a name and a file::name pair for one test; count it once.
				total += len({test for test in tests if "::" in test}) or len(tests)
		else:
			matches: dict[str, list[dict]] = {}
			base_job_ids: list[int] = []
			for name in failed:
				# Skipped jobs are dropped first, so a skipped same-name job
				# does not hide its matrix family.
				matched = [job for job in ran_jobs if job["name"] == name] \
					or [job for job in ran_jobs if _job_family(job["name"]) == _job_family(name)]
				if not matched:
					return "full_run reason=test_not_in_base"
				if any(job["conclusion"] != "success" for job in matched):
					return "full_run reason=base_red_for_test"
				matches[name] = matched
				for job in matched:
					if int(job["id"]) not in base_job_ids:
						base_job_ids.append(int(job["id"]))
			if len(base_job_ids) > DELTA_FOREIGN_MAX_BASE_LOGS:
				return "full_run reason=test_not_in_base"
			outcomes: dict[int, tuple[set[str], set[str], set[str]]] = {}
			for name, tests in tests_by_name.items():
				passed_bare: set[str] = set()
				passed_pairs: set[str] = set()
				failed_ids: set[str] = set()
				for job in matches[name]:
					job_id = int(job["id"])
					if job_id not in outcomes:
						if time.monotonic() - started_at > DELTA_FOREIGN_READ_START_LIMIT_SECONDS:
							return "full_run reason=time_budget"
						try:
							outcomes[job_id] = job_test_outcomes(repo, job_id, heal)
						except ValueError:
							return "full_run reason=log_unreadable"
					passed_bare |= outcomes[job_id][0]
					passed_pairs |= outcomes[job_id][1]
					failed_ids |= outcomes[job_id][2]
				states = {_delta_foreign_test_on_base(test, passed_bare, passed_pairs, failed_ids) for test in tests}
				if "red" in states:
					return "full_run reason=base_red_for_test"
				if "absent" in states:
					return "full_run reason=test_not_in_base"
				# A pytest line yields a name and a file::name pair for one test; count it once.
				total += len({test for test in tests if "::" in test}) or len(tests)
		if attempt > 1:
			# Check 6: hand back only when attempt 2 fails again on tests that
			# already failed on attempt 1; anything new keeps the full run.
			first = _delta_foreign_attempt_one_tests(repo, run_id, heal, started_at)
			if isinstance(first, str):
				return f"full_run reason={first}"
			if not set().union(*tests_by_name.values()) <= first:
				return "full_run reason=tests_changed"
	except (OSError, subprocess.TimeoutExpired):
		return "full_run reason=read_failed"
	if attempt <= 1:
		return f"rerun tests={total} base_run={base_run}"
	return f"handback tests={total} base_run={base_run}"


def classify_delta_foreign_cli(argv: list[str]) -> int:
	"""`classify-delta-foreign --repo <o/r> --run-id <id> --pr <n> --changed-files <n> --base <ref>
	[--workflow <file>] [--attempt <n>]`.

	Prints one line, the classify_delta_foreign verdict, and returns 0. Bad
	arguments print `full_run reason=invalid_input`. A base ref outside
	INHERITED_BASE_PATTERN is accepted here and answers `base_missing` after
	the delta-own analysis.
	"""
	values = {"--repo": "", "--run-id": "", "--pr": "", "--changed-files": "", "--base": "",
		"--workflow": "ci.yml", "--attempt": "1"}
	args = list(argv)
	while args:
		flag = args.pop(0)
		if flag not in values or not args:
			print("full_run reason=invalid_input")
			return 0
		values[flag] = args.pop(0)
	if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", values["--repo"]) or ".." in values["--repo"] \
			or not re.fullmatch(r"[1-9][0-9]*", values["--run-id"]) \
			or not re.fullmatch(r"[1-9][0-9]*", values["--pr"]) \
			or not re.fullmatch(r"[0-9]{1,5}", values["--changed-files"]) \
			or not re.fullmatch(r"[1-9][0-9]{0,3}", values["--attempt"]) \
			or not re.fullmatch(r"[A-Za-z0-9._/-]{1,200}", values["--base"]) or values["--base"].startswith("-") \
			or not INHERITED_WORKFLOW_PATTERN.match(values["--workflow"]) or ".." in values["--workflow"]:
		print("full_run reason=invalid_input")
		return 0
	print(classify_delta_foreign(values["--repo"], int(values["--run-id"]), int(values["--pr"]),
		int(values["--changed-files"]), values["--base"], workflow=values["--workflow"],
		attempt=int(values["--attempt"])))
	return 0


def delta_foreign_rerun(repo: str, run_id: int, pr: int) -> str:
	"""`posted`, `in_flight` or `skip reason=<token>` (issue #10925).

	Sends the one `rerun-failed-jobs` POST a failed delta final CI run was
	deferred to: only when attempt 1's `final-ci-failed` job succeeded and
	carries DELTA_FOREIGN_RERUN_NOTICE for <pr>. A refused POST answers
	`in_flight` when one run GET shows the run running again or at attempt 2
	or later (another caller re-ran it), else `skip reason=refused`.
	API calls: one attempt-1 jobs GET, one annotations GET, one POST, and one
	run GET only when the POST is refused.
	"""
	try:
		try:
			jobs = list_run_jobs(repo, run_id, attempt=1)
		except ValueError:
			return "skip reason=jobs_unreadable"
		final_jobs = [job for job in jobs if job["name"] == FINAL_CI_FAILED_JOB_NAME and job["conclusion"] == "success"]
		if len(final_jobs) != 1:
			return "skip reason=no_final_ci_job"
		check_run_id = int(CHECK_RUN_URL_PATTERN.search(final_jobs[0]["check_run_url"])[1])
		try:
			noticed = _final_ci_notice_present(repo, check_run_id, DELTA_FOREIGN_RERUN_NOTICE.format(number=pr))
		except ValueError:
			return "skip reason=annotations_unreadable"
		if not noticed:
			return "skip reason=no_notice"
		if rerun_failed_jobs(repo, run_id):
			return "posted"
		result = subprocess.run(
			["gh", "api", "-X", "GET", f"repos/{repo}/actions/runs/{run_id}"],
			capture_output=True, text=True, timeout=30, check=False,
		)
		if result.returncode != 0:
			return "skip reason=refused"
		try:
			run = json.loads(result.stdout)
		except ValueError:
			return "skip reason=refused"
		if not isinstance(run, dict):
			return "skip reason=refused"
		attempt = run.get("run_attempt")
		if (isinstance(run.get("status"), str) and run["status"] != "completed") \
				or (type(attempt) is int and attempt >= 2):
			return "in_flight"
		return "skip reason=refused"
	except (OSError, subprocess.TimeoutExpired):
		return "skip reason=read_failed"


def delta_foreign_rerun_cli(argv: list[str]) -> int:
	"""`delta-foreign-rerun --repo <o/r> --run-id <id> --pr <n>`: prints the delta_foreign_rerun answer."""
	values = {"--repo": "", "--run-id": "", "--pr": ""}
	args = list(argv)
	while args:
		flag = args.pop(0)
		if flag not in values or not args:
			print("skip reason=invalid_input")
			return 0
		values[flag] = args.pop(0)
	if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", values["--repo"]) or ".." in values["--repo"] \
			or not re.fullmatch(r"[1-9][0-9]*", values["--run-id"]) \
			or not re.fullmatch(r"[1-9][0-9]*", values["--pr"]):
		print("skip reason=invalid_input")
		return 0
	print(delta_foreign_rerun(values["--repo"], int(values["--run-id"]), int(values["--pr"])))
	return 0


def _parse_classify_cli_args(argv: list[str], allow_stale: bool = False) \
		-> tuple[str, int, list[str], str, str] | None:
	"""Parse `--repo <o/r> --run-id <id> [--ignore-job <name>]...`; None when invalid.

	With allow_stale (classify-run only), also accepts
	`--stale-workflow-head <sha> --stale-workflow-base <ref>` (issue #10093).
	Returns (repo, run_id, ignore, stale_head, stale_base).
	"""
	repo, run_id, ignore = "", "", []
	stale_head, stale_base = "", ""
	stale_flags = ("--stale-workflow-head", "--stale-workflow-base") if allow_stale else ()
	args = list(argv)
	while args:
		flag = args.pop(0)
		if flag in ("--repo", "--run-id", "--ignore-job") + stale_flags and args:
			value = args.pop(0)
			if flag == "--repo":
				repo = value
			elif flag == "--run-id":
				run_id = value
			elif flag == "--stale-workflow-head":
				stale_head = value
			elif flag == "--stale-workflow-base":
				stale_base = value
			else:
				ignore.append(value)
		else:
			return None
	if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo) or ".." in repo \
			or not re.fullmatch(r"[1-9][0-9]*", run_id) \
			or any(not re.fullmatch(r"[A-Za-z0-9_. ()/-]+", name) for name in ignore) \
			or (stale_head and not re.fullmatch(r"[0-9a-f]{40}", stale_head)) \
			or (stale_base and (not STALE_WORKFLOW_REF_PATTERN.match(stale_base) or ".." in stale_base
				or stale_base.startswith("-"))):
		return None
	return repo, int(run_id), ignore, stale_head, stale_base


def classify_run_cli(argv: list[str]) -> int:
	"""`classify-run --repo <o/r> --run-id <id> [--attempt <n>] [--ignore-job <name>]...
	[--stale-workflow-head <sha> --stale-workflow-base <ref>]`.

	Prints the classify_runner_shutdown verdict for the given attempt of the
	run (default 1; issue #12229) as its last line (one word), and returns 0; on `budget_timeout` one
	CI_BUDGET_TIMEOUT_RERUN line comes first. Bad arguments print
	`unverified`. The per-cause
	switches are read from the same env vars as the sweep. API reads: one
	jobs GET plus the annotation GETs classify_runner_shutdown makes, plus
	two contents GETs on the stale-workflow path (issue #10093) when both
	--stale-workflow-* values are given, and one open `ai:ci-budget` issues
	GET on the budget-timeout path (issue #10440, CI_BUDGET_TIMEOUT_RERUN_ENABLED),
	which prints one CI_BUDGET_TIMEOUT_RERUN line before the verdict word.
	The same --stale-workflow-* values also enable the
	`stale_workflow_definition` verdict (issue #11974): two contents GETs once
	the step and annotation checks hold, its
	annotation reads stay within the existing MAX_FAILED_JOBS_CLASSIFIED limit.
	"""
	# Issue #12229: parsed like classify-cancelled-run's --attempt; a missing
	# or invalid value, or the flag given twice, prints `unverified`.
	args, attempt = list(argv), "1"
	if "--attempt" in args:
		index = args.index("--attempt")
		attempt = args[index + 1] if index + 1 < len(args) else ""
		del args[index:index + 2]
	parsed = _parse_classify_cli_args(args, allow_stale=True)
	if parsed is None or not re.fullmatch(r"[1-9][0-9]{0,3}", attempt):
		print("unverified")
		return 0
	repo, run_id, ignore, stale_head, stale_base = parsed
	details: dict = {}
	verdict = classify_runner_shutdown(repo, run_id,
		action_resolution_enabled=action_resolution_rerun_enabled(os.environ.get("CI_ACTION_RESOLUTION_RERUN_ENABLED")),
		checkout_fetch_enabled=checkout_fetch_rerun_enabled(os.environ.get("CI_CHECKOUT_FETCH_RERUN_ENABLED")),
		abandoned_job_enabled=abandoned_job_rerun_enabled(os.environ.get("CI_ABANDONED_JOB_RERUN_ENABLED")),
		ignore_job_names=tuple(ignore), stale_workflow_head=stale_head, stale_workflow_base=stale_base,
		budget_timeout_enabled=budget_timeout_rerun_enabled(os.environ.get("CI_BUDGET_TIMEOUT_RERUN_ENABLED")),
		details=details, attempt=int(attempt))
	if verdict == BUDGET_TIMEOUT_VERDICT:
		# Issue #10440: one log line before the verdict word, which stays last.
		print(budget_timeout_log_line(run_id, details, "classify_run"))
	print(verdict)
	return 0


def classify_cancelled_run_cli(argv: list[str]) -> int:
	"""`classify-cancelled-run --repo <o/r> --run-id <id> [--attempt <n>] [--ignore-job <name>]...`.

	Prints one word, the classify_cancelled_run verdict for that attempt of
	the run (default 1), and returns 0. Bad arguments print `unverified`.
	API reads: one jobs GET (two when the first fails) plus at most
	MAX_FAILED_JOBS_CLASSIFIED annotation GETs.
	"""
	args, attempt = list(argv), "1"
	if "--attempt" in args:
		index = args.index("--attempt")
		attempt = args[index + 1] if index + 1 < len(args) else ""
		del args[index:index + 2]
	parsed = _parse_classify_cli_args(args)
	if parsed is None or not re.fullmatch(r"[1-9][0-9]{0,3}", attempt):
		print("unverified")
		return 0
	repo, run_id, ignore, _stale_head, _stale_base = parsed
	print(classify_cancelled_run(repo, run_id, ignore_job_names=tuple(ignore), attempt=int(attempt)))
	return 0


def classify_review_runner_lost_cli(argv: list[str]) -> int:
	"""`classify-review-runner-lost --repo <o/r> --run-id <id> [--attempt <n>]`.

	Prints one word, the classify_review_runner_lost verdict for that attempt
	of the review run (default 1): `runner_lost`, `genuine` or `unverified`,
	and returns 0. Bad arguments print `unverified`. Called by the review
	sweep's final-CI repair retry (scripts/review_sweep_head_gate.sh
	review_sweep_final_ci_repair_retry, issue #10712). API reads: one jobs GET
	plus at most MAX_FAILED_JOBS_CLASSIFIED annotation GETs.
	"""
	args, attempt = list(argv), "1"
	if "--attempt" in args:
		index = args.index("--attempt")
		attempt = args[index + 1] if index + 1 < len(args) else ""
		del args[index:index + 2]
	if "--ignore-job" in args:
		print("unverified")
		return 0
	parsed = _parse_classify_cli_args(args)
	if parsed is None or not re.fullmatch(r"[1-9][0-9]{0,3}", attempt):
		print("unverified")
		return 0
	repo, run_id, _ignore, _stale_head, _stale_base = parsed
	print(classify_review_runner_lost(repo, run_id, attempt=int(attempt), include_cancelled_jobs=True))
	return 0


# --- Review runs that lost their runner (issue #10458) ---------------------
# The poller (scripts/orchestrate_poll_process.sh run_review_runner_lost_rerun)
# calls `review-runner-lost` once per tick, in consumer and source
# repositories alike, so unlike process() there is no SOURCE_REPO check.
# A missing wrapper answers 404 and counts as no runs (consumers have no
# internal-review.yml; coding-workflows has no ai-review.yml).
# review_autofix.yml is deliberately not listed: when a wrapper calls it, its
# jobs are jobs of the wrapper run (covered here); a direct dispatch of it
# (the poller's last-resort fallback in _dispatch_review_for_conflicts) has no
# PR run-name and no pull_request trigger, so it cannot be bound to a PR
# safely and is still recovered by the ai:done stall ladder.
REVIEW_RUNNER_LOST_WRAPPERS = ("ai-review.yml", "internal-review.yml")
# The exact dispatch run-name of each wrapper, paired with its own wrapper as
# trusted_pr_named in scripts/orchestrate_poll_process.sh pairs them (issue
# #6629); review_run_pr adds that rule's head_branch check.
REVIEW_RUNNER_LOST_RUN_TITLES = {
	"ai-review.yml": re.compile(r"AI Review \[pr:([1-9][0-9]*)\]\Z"),
	"internal-review.yml": re.compile(r"Internal: AI Review & Autofix \[pr:([1-9][0-9]*)\]\Z"),
}
REVIEW_RUNNER_LOST_LOOKBACK_MINUTES = 360
# Pages of 100 runs read per wrapper (newest first). A longer listing logs
# reason=listing_truncated; its older runs are left to the stall ladder.
REVIEW_RUNNER_LOST_MAX_PAGES = 3
# The poller kills the helper at `timeout 300`. No candidate starts and no
# POST is made after this many seconds (reason=tick_cap), so every POST has
# time to print its decision line.
REVIEW_RUNNER_LOST_DEADLINE_SECONDS = 240
REVIEW_RUNNER_LOST_REASON_PATTERN = re.compile(r"[a-z_]+\Z")
REVIEW_RUNNER_LOST_BRANCH_PATTERN = re.compile(r"[A-Za-z0-9._/-]+\Z")
# Key list_review_runs adds to each run: the wrapper whose listing returned it.
REVIEW_RUNNER_LOST_LISTED_KEY = "_review_runner_lost_wrapper"


def review_runner_lost_decision(pr: object, head: object, run: object, outcome: str, reason: str,
		wrapper: str = "") -> None:
	# Same field validation as decision(); `wrapper` is only ever a
	# REVIEW_RUNNER_LOST_WRAPPERS constant.
	pr_text = str(pr) if positive_number(pr) else "none"
	head_text = head if isinstance(head, str) and SHA_PATTERN.fullmatch(head) else "none"
	run_text = str(run) if positive_number(run) else "none"
	reason_text = reason if REVIEW_RUNNER_LOST_REASON_PATTERN.fullmatch(reason) else "invalid"
	suffix = f" wrapper={wrapper}" if wrapper in REVIEW_RUNNER_LOST_WRAPPERS else ""
	print(f"REVIEW_RUNNER_LOST_RERUN pr={pr_text} head={head_text} run={run_text} "
		f"outcome={outcome} reason={reason_text}{suffix}", flush=True)


def list_review_runs(repo: str, wrapper: str, cutoff_iso: str, max_pages: int = REVIEW_RUNNER_LOST_MAX_PAGES,
		truncated_out: list[str] | None = None) -> list[dict]:
	"""Runs GETs for ``wrapper`` (runs created at or after ``cutoff_iso``).

	Reads at most REVIEW_RUNNER_LOST_MAX_PAGES pages of 100 and stops at the
	first short page or once total_count runs are read; a longer listing logs
	one listing_truncated line and keeps the newest runs. GitHub lists runs
	newest first, so a run visible here has every newer run of the same
	workflow visible too; the newest-run rule is applied locally by
	(created_at, id). Returns [] on a 404 (the repository has no such
	wrapper). Raises ValueError on any other failure or a malformed payload.
	Each run returned carries REVIEW_RUNNER_LOST_LISTED_KEY = ``wrapper``.
	``max_pages`` (default REVIEW_RUNNER_LOST_MAX_PAGES) bounds the pages
	read. With ``truncated_out`` (issue #10739, review-dead-pr) a truncated
	listing appends ``wrapper`` to it instead of printing the
	REVIEW_RUNNER_LOST_RERUN line.
	"""
	runs: list[dict] = []
	seen: set[int] = set()
	total = 0
	for page in range(1, max_pages + 1):
		result = subprocess.run(
			["gh", "api", "-X", "GET", f"repos/{repo}/actions/workflows/{wrapper}/runs",
				"-f", f"created=>={cutoff_iso}", "-f", "per_page=100", "-f", f"page={page}"],
			capture_output=True, text=True, timeout=30, check=False,
		)
		if result.returncode != 0:
			if page == 1 and "HTTP 404" in (result.stderr or ""):
				return []
			raise ValueError("listing_unavailable")
		try:
			payload = json.loads(result.stdout)
		except ValueError as exc:
			raise ValueError("invalid_listing") from exc
		if not isinstance(payload, dict) or not isinstance(payload.get("workflow_runs"), list) \
				or len(payload["workflow_runs"]) > 100 \
				or type(payload.get("total_count")) is not int or payload["total_count"] < 0:
			raise ValueError("invalid_listing")
		page_runs = payload["workflow_runs"]
		total = payload["total_count"]
		for run in page_runs:
			if not isinstance(run, dict) or not positive_number(run.get("id")) \
					or not isinstance(run.get("status"), str) \
					or not (run.get("conclusion") is None or isinstance(run.get("conclusion"), str)) \
					or not isinstance(run.get("event"), str) \
					or not isinstance(run.get("head_sha"), str) or not SHA_PATTERN.fullmatch(run["head_sha"]) \
					or not (run.get("head_branch") is None or isinstance(run.get("head_branch"), str)) \
					or not isinstance(run.get("pull_requests"), list) \
					or not (run.get("display_title") is None or isinstance(run.get("display_title"), str)) \
					or not positive_number(run.get("run_attempt")) \
					or not isinstance(run.get("created_at"), str):
				raise ValueError("invalid_listing")
			try:
				created_at = datetime.fromisoformat(run["created_at"].replace("Z", "+00:00"))
			except ValueError as exc:
				raise ValueError("invalid_listing") from exc
			if created_at.tzinfo is None:
				raise ValueError("invalid_listing")
			# A run created between two page reads shifts the pages by one;
			# the repeated run is read once.
			if run["id"] in seen:
				continue
			seen.add(run["id"])
			run[REVIEW_RUNNER_LOST_LISTED_KEY] = wrapper
			runs.append(run)
		if len(page_runs) < 100 or len(runs) >= total:
			return runs
	if total > len(runs):
		if truncated_out is not None:
			truncated_out.append(wrapper)
		else:
			review_runner_lost_decision(None, None, None, "skipped", "listing_truncated", wrapper=wrapper)
	return runs


def review_run_dispatch_title(run: dict) -> re.Match | None:
	# The `[pr:<N>]` run-name match of a dispatched run, against the title of
	# the wrapper whose listing returned it; None for anything else.
	if run.get("event") != "workflow_dispatch":
		return None
	title = REVIEW_RUNNER_LOST_RUN_TITLES.get(run.get(REVIEW_RUNNER_LOST_LISTED_KEY) or "")
	return title.fullmatch(run.get("display_title") or "") if title is not None else None


def review_run_pr(run: dict, default_branch: str = "") -> int | None:
	"""The PR a review run belongs to, or None.

	A `pull_request` run: its single associated PR (fork PRs list none and are
	never candidates). A `workflow_dispatch` run: the number in the exact
	`[pr:<N>]` run-name of the wrapper whose listing returned it, only when
	its head_branch is null, empty or ``default_branch`` (trusted_pr_named,
	issue #6629: a branch copy of a wrapper can be dispatched under any
	run-name). An empty ``default_branch`` trusts no dispatched run.
	Anything else (a scheduled sweep, say): None.
	"""
	if run.get("event") == "pull_request":
		items = run.get("pull_requests")
		if isinstance(items, list) and len(items) == 1 and isinstance(items[0], dict) \
				and positive_number(items[0].get("number")):
			return items[0]["number"]
		return None
	match = review_run_dispatch_title(run)
	if match is None or not default_branch or run.get("head_branch") not in (None, "", default_branch):
		return None
	return int(match[1])


def review_run_head(run: dict) -> str | None:
	# The PR head a `pull_request` review run reviewed; None for a dispatched
	# run (its head_sha is the default branch's commit).
	if run.get("event") != "pull_request":
		return None
	items = run.get("pull_requests")
	if isinstance(items, list) and len(items) == 1 and isinstance(items[0], dict) \
			and isinstance(items[0].get("head"), dict) and isinstance(items[0]["head"].get("sha"), str) \
			and SHA_PATTERN.fullmatch(items[0]["head"]["sha"]):
		return items[0]["head"]["sha"]
	return None


def review_runner_lost_default_branch(repo: str) -> str:
	"""The default branch dispatched runs must come from, or "" (trust none).

	REVIEW_RUNNER_LOST_DEFAULT_BRANCH (default empty; the poller passes its
	memoized _review_run_default_branch when it has one), else one repository
	GET. Called only when the listing holds a PR-named dispatched run.
	"""
	value = os.environ.get("REVIEW_RUNNER_LOST_DEFAULT_BRANCH", "").strip()
	if not value:
		try:
			result = subprocess.run(
				["gh", "api", "-X", "GET", f"repos/{repo}", "--jq", ".default_branch"],
				capture_output=True, text=True, timeout=30, check=False,
			)
		except (OSError, subprocess.TimeoutExpired):
			return ""
		if result.returncode != 0:
			return ""
		value = result.stdout.strip()
	return value if REVIEW_RUNNER_LOST_BRANCH_PATTERN.fullmatch(value) and value != "null" else ""


def review_runner_lost_skip_prs() -> set[int]:
	"""PRs the poller dispatched a review for this tick, or an empty set.

	REVIEW_RUNNER_LOST_SKIP_PRS_FILE (default empty = none) is the poller's
	cycle-local _CONFLICT_DISPATCH_TRACKER: one PR number per line (other
	lines, such as `rb-judge:<N>`, are ignored). A run dispatched this tick
	may not be visible in the listing yet, so the PR's old failed run would
	look newest. Raises OSError when the file is set but unreadable.
	"""
	path = os.environ.get("REVIEW_RUNNER_LOST_SKIP_PRS_FILE", "").strip()
	if not path:
		return set()
	text = Path(path).read_text(encoding="utf-8", errors="replace")
	return {int(line.strip()) for line in text.splitlines() if re.fullmatch(r"[1-9][0-9]{0,9}", line.strip())}


def review_runner_lost_record_rerun(number: int) -> None:
	"""Append ``number`` to REVIEW_RUNNER_LOST_SKIP_PRS_FILE after an accepted rerun.

	Issue #10739: the dead-review pass later in the same tick reads that
	cycle-local tracker (review_runner_lost_skip_prs), so a review this pass
	just restarted is not also re-dispatched or escalated
	(dispatched_this_tick), and _dispatch_review_for_conflicts does not
	dispatch a duplicate. Best effort: an unset or missing file, or a failed
	write, changes nothing else.
	"""
	path = os.environ.get("REVIEW_RUNNER_LOST_SKIP_PRS_FILE", "").strip()
	if not path or not positive_number(number):
		return
	try:
		if not Path(path).is_file():
			return
		with open(path, "a", encoding="utf-8") as handle:
			handle.write(f"{number}\n")
	except OSError:
		return


def review_head_committed_at(repo: str, sha: str) -> datetime:
	"""One git commit GET: the committer date of ``sha``; ValueError when unreadable."""
	result = subprocess.run(
		["gh", "api", "-X", "GET", f"repos/{repo}/git/commits/{sha}", "--jq", ".committer.date"],
		capture_output=True, text=True, timeout=30, check=False,
	)
	if result.returncode != 0:
		raise ValueError("commit_unreadable")
	try:
		value = datetime.fromisoformat(result.stdout.strip().replace("Z", "+00:00"))
	except ValueError as exc:
		raise ValueError("commit_unreadable") from exc
	if value.tzinfo is None:
		raise ValueError("commit_unreadable")
	return value


def review_dispatch_head_guard(repo: str, run: dict, pr_head: str, siblings: list[dict]) -> str | None:
	"""Head guard for a dispatched candidate: a skip reason, or None.

	rerun-failed-jobs does not re-run the succeeded gate job, and codex-agent
	checks out gate's attempt-1 review_checkout_sha (review_autofix.yml), so
	a re-run reviews the head the gate saw at dispatch time. The PR head
	counts as unmoved only when its commit's committer date is not after the
	run's created_at (one git commit GET): a later date is head_moved, an
	unreadable one head_unproven. Residual risk: a commit dated before the
	dispatch but pushed after the gate read the head is not seen as a move.
	Once per head across event types: a same-head pull_request review run of
	the PR that was already re-run makes it already_retried (no API call),
	and so does another dispatched review run of the PR that was already
	re-run and was created at or after the head commit's committer date
	(it ran on this unmoved head; the stall ladder re-dispatches on the
	same head).
	"""
	if any(other["run_attempt"] > 1 and review_run_head(other) == pr_head for other in siblings):
		return "already_retried"
	try:
		committed_at = review_head_committed_at(repo, pr_head)
	except (ValueError, OSError, subprocess.TimeoutExpired):
		return "head_unproven"
	created_at = datetime.fromisoformat(run["created_at"].replace("Z", "+00:00"))
	if committed_at > created_at:
		return "head_moved"
	if review_dispatched_sibling_retried(run, pr_head, committed_at, siblings):
		return "already_retried"
	return None


def review_dispatched_sibling_retried(run: dict, head: str, committed_at: datetime, siblings: list[dict]) -> bool:
	"""True when another dispatched review run of the PR was already re-run on ``head``.

	A dispatched sibling with run_attempt > 1 counts when it was created at or
	after ``head``'s committer date, unless a pull_request review run of the
	PR on another head was created between it and ``run``: that run shows the
	head changed after the sibling ran, so its re-run was for an older head
	(no API call; the committer date alone cannot show when ``head`` was
	pushed). Used for both dispatched and pull_request candidates, so the
	once-per-head cap holds across event types (issue #10458).
	"""
	run_created = datetime.fromisoformat(run["created_at"].replace("Z", "+00:00"))
	for other in siblings:
		if other is run or other.get("event") != "workflow_dispatch" or other["run_attempt"] < 2:
			continue
		other_created = datetime.fromisoformat(other["created_at"].replace("Z", "+00:00"))
		if other_created < committed_at:
			continue
		if any(between.get("event") == "pull_request" and review_run_head(between) not in (None, head)
				and other_created < datetime.fromisoformat(between["created_at"].replace("Z", "+00:00")) < run_created
				for between in siblings):
			continue
		return True
	return False


def classify_review_runner_lost(repo: str, run_id: int, attempt: int = 1, include_cancelled_jobs: bool = False) -> str:
	"""Return "runner_lost", "genuine" or "unverified" for one attempt of a review run.

	``attempt`` defaults to 1 (the poller's review-runner-lost path); the
	review sweep's final-CI repair retry (issue #10712) passes the newest
	attempt through the classify-review-runner-lost subcommand.

	``include_cancelled_jobs`` (default False, the poller's behaviour; the
	subcommand sets it): when no job failed, the cancelled jobs are judged by
	the same rule instead, so a run that lost its runner and reports its jobs
	as cancelled can be ``runner_lost``. A manual cancel carries no
	runner-loss annotation and stays ``genuine`` (or ``unverified``).

	Fail closed: every failed job needs at least one runner-loss annotation
	(runner_loss_message) and no failure annotation other than runner-loss
	text or SHUTDOWN_COMPANION_MESSAGE. A failing step always adds its own
	"Process completed with exit code N." annotation, so a real failure is
	"genuine". One jobs GET plus at most MAX_FAILED_JOBS_CLASSIFIED
	annotation GETs. Annotation text is never logged.
	"""
	try:
		jobs = list_run_jobs(repo, run_id, attempt=attempt)
		if any(job["conclusion"] not in BENIGN_JOB_CONCLUSIONS for job in jobs):
			return "genuine"
		failed = [job for job in jobs if job["conclusion"] == "failure"]
		if not failed and include_cancelled_jobs:
			failed = [job for job in jobs if job["conclusion"] == "cancelled"]
		if not failed or len(failed) > MAX_FAILED_JOBS_CLASSIFIED:
			return "unverified"
		for job in failed:
			check_run_id = int(CHECK_RUN_URL_PATTERN.search(job["check_run_url"])[1])
			annotations = failure_annotations(repo, check_run_id)
			if not any(runner_loss_message(item["message"]) for item in annotations) \
					or not all(runner_loss_message(item["message"])
						or item["message"].strip() == SHUTDOWN_COMPANION_MESSAGE for item in annotations):
				return "genuine"
		return "runner_lost"
	except (ValueError, OSError, subprocess.TimeoutExpired):
		return "unverified"


def fetch_pr(repo: str, number: int) -> dict:
	"""One PR GET; raises ValueError("pr_unavailable") on any error or bad shape."""
	result = subprocess.run(
		["gh", "api", "-X", "GET", f"repos/{repo}/pulls/{number}"],
		capture_output=True, text=True, timeout=30, check=False,
	)
	if result.returncode != 0:
		raise ValueError("pr_unavailable")
	try:
		payload = json.loads(result.stdout)
	except ValueError as exc:
		raise ValueError("pr_unavailable") from exc
	if not isinstance(payload, dict) or payload.get("state") not in ("open", "closed") \
			or type(payload.get("draft")) is not bool \
			or not isinstance(payload.get("head"), dict) or not isinstance(payload["head"].get("sha"), str) \
			or not SHA_PATTERN.fullmatch(payload["head"]["sha"]) \
			or not isinstance(payload.get("title"), str) \
			or not (payload.get("body") is None or isinstance(payload.get("body"), str)):
		raise ValueError("pr_unavailable")
	return payload


def _review_run_order(run: dict) -> tuple[float, int]:
	return (datetime.fromisoformat(run["created_at"].replace("Z", "+00:00")).timestamp(), run["id"])


def review_runner_lost_process(repo: str, enabled: bool, dry_run: bool, now: datetime | None = None) -> None:
	"""Re-run the failed jobs of a PR's newest review run once when it lost its runner."""
	if not enabled:
		review_runner_lost_decision(None, None, None, "skipped", "disabled")
		return
	started = time.monotonic()
	cutoff = (now or datetime.now(timezone.utc)) - timedelta(minutes=REVIEW_RUNNER_LOST_LOOKBACK_MINUTES)
	cutoff_iso = cutoff.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
	runs: list[dict] = []
	listing_failed = False
	for wrapper in REVIEW_RUNNER_LOST_WRAPPERS:
		try:
			runs.extend(list_review_runs(repo, wrapper, cutoff_iso))
		except (ValueError, OSError, subprocess.TimeoutExpired):
			listing_failed = True
			review_runner_lost_decision(None, None, None, "skipped", "listing_unavailable", wrapper=wrapper)
	if listing_failed:
		# Without every listing a PR's newest review run cannot be proven, so
		# nothing is re-run this tick; the stall ladder still recovers.
		return
	# No failed run, no candidate: stop before the default-branch read so an
	# idle tick costs only the listings.
	if not any(run["status"] == "completed" and run.get("conclusion") == "failure" for run in runs):
		review_runner_lost_decision(None, None, None, "none", "no_failed_review_run")
		return
	default_branch = ""
	if any(review_run_dispatch_title(run) is not None for run in runs):
		default_branch = review_runner_lost_default_branch(repo)
		if not default_branch:
			# A PR-named dispatched run that cannot be verified may be a PR's
			# newest run; fail closed rather than re-run an older one.
			review_runner_lost_decision(None, None, None, "skipped", "default_branch_unavailable")
			return
	newest: dict[int, dict] = {}
	by_pr: dict[int, list[dict]] = {}
	for run in runs:
		number = review_run_pr(run, default_branch)
		if number is None:
			continue
		by_pr.setdefault(number, []).append(run)
		if number not in newest or _review_run_order(run) > _review_run_order(newest[number]):
			newest[number] = run
	candidates = sorted((run for number_runs in by_pr.values() for run in number_runs
		if run["status"] == "completed" and run.get("conclusion") == "failure"),
		key=_review_run_order, reverse=True)
	if not candidates:
		review_runner_lost_decision(None, None, None, "none", "no_failed_review_run")
		return
	try:
		dispatched_now = review_runner_lost_skip_prs()
	except OSError:
		review_runner_lost_decision(None, None, None, "skipped", "skip_list_unavailable")
		return
	classified = 0
	for run in candidates:
		number = review_run_pr(run, default_branch)
		head = review_run_head(run)
		run_id = run["id"]
		if newest[number] is not run:
			review_runner_lost_decision(number, head, run_id, "skipped", "newer_review_run")
			continue
		if number in dispatched_now:
			# retrigger_review dispatched a review this tick that the listing
			# may not show yet; re-running the old run would double it up.
			review_runner_lost_decision(number, head, run_id, "skipped", "dispatched_this_tick")
			continue
		# Once per run (its own attempt) and once per head: a visible
		# pull_request review run of this PR on the same head that was
		# already re-run blocks another POST (a dispatched candidate is
		# checked against the PR head in review_dispatch_head_guard).
		# The cap only sees runs in the REVIEW_RUNNER_LOST_LOOKBACK_MINUTES
		# listing (no durable per-head marker): a re-run older than that
		# window no longer blocks. A dispatched sibling's head is inferred
		# from committer dates (review_dispatched_sibling_retried), so a
		# commit pushed well after its committer date can be skipped as
		# already_retried; both fail safe to the ai:done stall ladder.
		if run["run_attempt"] > 1 or (head is not None and any(
				other["run_attempt"] > 1 and review_run_head(other) == head for other in by_pr[number])):
			review_runner_lost_decision(number, head, run_id, "skipped", "already_retried")
			continue
		if classified >= MAX_FAILURE_CLASSIFICATIONS_PER_TICK \
				or time.monotonic() - started > REVIEW_RUNNER_LOST_DEADLINE_SECONDS:
			review_runner_lost_decision(number, head, run_id, "skipped", "tick_cap")
			continue
		classified += 1
		try:
			pr_payload = fetch_pr(repo, number)
		except (ValueError, OSError, subprocess.TimeoutExpired):
			review_runner_lost_decision(number, head, run_id, "skipped", "pr_unavailable")
			continue
		pr_head = pr_payload["head"]["sha"]
		log_head: str | None = pr_head
		reason: str | None = None
		if pr_payload["state"] != "open":
			reason = "pr_closed"
		elif pr_payload["draft"]:
			reason = "draft"
		elif "[skip ai]" in pr_payload["title"] or skip_ai_body(pr_payload.get("body") or ""):
			reason = "skip_ai"
		elif run["event"] == "pull_request":
			# A pull_request run is bound to the head it reviewed (a push
			# makes a newer run); without a readable head nothing is proven.
			if head is None:
				reason, log_head = "head_unbound", None
			elif head != pr_head:
				reason, log_head = "head_moved", head
			elif any(other.get("event") == "workflow_dispatch" and other["run_attempt"] > 1
					for other in by_pr[number]):
				# Once per head across event types: a dispatched review run of
				# this PR already re-run on this head (review_run_head is None
				# for it) blocks the POST. One git commit GET, made only when
				# such a re-run dispatched sibling is listed; unreadable fails
				# safe as head_unproven.
				try:
					committed_at = review_head_committed_at(repo, head)
				except (ValueError, OSError, subprocess.TimeoutExpired):
					reason = "head_unproven"
				else:
					if review_dispatched_sibling_retried(run, head, committed_at, by_pr[number]):
						reason = "already_retried"
		else:
			reason = review_dispatch_head_guard(repo, run, pr_head, by_pr[number])
		if reason is None and dry_run:
			reason = "dry_run"
		if reason is None:
			verdict = classify_review_runner_lost(repo, run_id)
			if verdict == "genuine":
				reason = "not_runner_lost"
			elif verdict != "runner_lost":
				reason = "unverified"
			elif time.monotonic() - started > REVIEW_RUNNER_LOST_DEADLINE_SECONDS:
				reason = "tick_cap"
		if reason is not None:
			review_runner_lost_decision(number, log_head, run_id, "skipped", reason)
		elif rerun_failed_jobs(repo, run_id):
			review_runner_lost_decision(number, pr_head, run_id, "rerun", "runner_lost")
			review_runner_lost_record_rerun(number)
		else:
			review_runner_lost_decision(number, pr_head, run_id, "skipped", "rerun_refused")


def review_runner_lost_cli(argv: list[str]) -> int:
	"""`review-runner-lost --repo <o/r>`; always returns 0.

	REVIEW_RUNNER_LOST_RERUN_ENABLED (default `true`; only `true`, any case,
	keeps it on), DRY_RUN (default `false`), REVIEW_RUNNER_LOST_SKIP_PRS_FILE
	(default empty: no PR dispatched this tick) and
	REVIEW_RUNNER_LOST_DEFAULT_BRANCH (default empty: read once when needed)
	come from the environment.
	"""
	if len(argv) != 2 or argv[0] != "--repo" or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", argv[1]) \
			or ".." in argv[1]:
		review_runner_lost_decision(None, None, None, "skipped", "invalid_args")
		return 0
	enabled = os.environ.get("REVIEW_RUNNER_LOST_RERUN_ENABLED", "true").strip().lower() == "true"
	dry_run = os.environ.get("DRY_RUN", "false").strip().lower() == "true"
	try:
		review_runner_lost_process(argv[1], enabled, dry_run)
	except Exception as exc:  # noqa: BLE001 - fail open toward no re-run; the stall ladder still recovers
		review_runner_lost_decision(None, None, None, "skipped", "error")
		# Class name only (never the message, which may carry API text), so a
		# regression is visible in the job log without changing the exit code.
		print(f"::warning::review-runner-lost unexpected {type(exc).__name__}", file=sys.stderr)
	return 0


# --- Infra-crash scan for a pinned promote cycle (issue #10711) -------------
# The poller (scripts/orchestrate_poll_process.sh
# promote_cycle_infra_crash_escape) calls `infra-crash-scan` once per pinned
# `ai:comprehensive-test-pending` tracking issue per tick. It counts the review
# and final-CI (INFRA_CRASH_CI_WORKFLOWS) runs of the cycle's wave PRs (and its
# final PR) since the freeze that died from runner infrastructure loss, so the
# poller can end the pin early once PROMOTE_CYCLE_INFRA_CRASH_LIMIT is reached
# and main is ahead. Every finished attempt counts on its own
# (`<run_id>:<attempt>`): a crashed attempt whose re-run passed still counts.
#
# Final CI is a workflow_dispatch run of ci.yml on the PR's head branch, named
# `CI [pr:<n>]` (optionally ` [sync-quick]` / ` [delta]`, see ci.yml
# run-name). Such a run maps to a wave issue by its head branch (the strict
# wave-branch rule) and to the final PR only when the run-name names the final
# PR and the head branch is the integration branch (--final-branch). The
# review wrappers keep the default-branch trust rule of review_run_pr.
#
# API reads: the listings of list_review_runs for each review wrapper and each
# final-CI workflow (one runs GET per 100 runs per workflow, at most
# REVIEW_RUNNER_LOST_MAX_PAGES each, created at or after --since), one
# repository GET for the default branch only when a PR-named dispatched review
# run is listed and REVIEW_RUNNER_LOST_DEFAULT_BRANCH is empty, and per new
# attempt of a wave or final-PR run (at most MAX_FAILURE_CLASSIFICATIONS_PER_TICK
# per tick, newest first): at most one PR GET (dispatched review runs only; head
# ref, cached in pr_issue), one jobs GET for that attempt, at most
# MAX_FAILED_JOBS_CLASSIFIED annotation GETs and, for a review-wrapper run whose
# failed job ended in a signal kill or the reviewer panel's exit code 1, at most
# MAX_FAILED_JOBS_CLASSIFIED job-log GETs (the reviewer writes
# `failure_class=memory_limit` only into its log).
#
# Second caller (issue #10753): scripts/promote_candidate_follow.sh runs the
# same scan from main while a cycle is frozen (the poller then runs the frozen
# candidate's code). It runs hourly rather than every poller tick, so it
# passes --max-reads FOLLOW_CRASH_SCAN_MAX_READS (30) to classify more attempts
# per run (its scan progress carries over in PROMOTE_FOLLOW_CRASH_PROGRESS_FILE);
# without the flag the cap stays MAX_FAILURE_CLASSIFICATIONS_PER_TICK.
# Runs already in the known file cost nothing. Annotation and log text are
# never printed: only run ids, attempts, PR/issue numbers and fixed tokens.
INFRA_CRASH_MEMORY_LIMIT_PATTERN = re.compile(r"\bfailure_class=memory_limit\b")
# Optional Actions timestamp at the start of a job-log line. The reviewer and
# panel lines below must start the line (after this prefix), so a copy of them
# inside echoed reviewer stderr or model output (untrusted text, printed with a
# "  | " prefix) is never parsed as a real result.
INFRA_CRASH_LOG_LINE_PREFIX = r"\A(?:[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+Z )?"
# The reviewer's per-attempt result line (scripts/review_run_reviewers.sh
# reviewer_attempt_result_line) as it appears in a job log.
INFRA_CRASH_MEMORY_LIMIT_LOG_PATTERN = re.compile(
	INFRA_CRASH_LOG_LINE_PREFIX + r"REVIEWER_ATTEMPT_RESULT pass=\S+ slot=\S+ [^\n]*\bfailure_class=memory_limit\b")
# A step killed by a signal (137 = SIGKILL, 143 = SIGTERM).
INFRA_CRASH_SIGNAL_EXIT_PATTERN = re.compile(r"Process completed with exit code (137|143)\.\Z")
# The memory cap (#10660) kills one reviewer (watchdog exit 147) and the panel
# continues; the review step fails only when every reviewer failed, and then
# exits 1 after printing "All reviewers failed." (scripts/review_run_reviewers.sh).
# A job whose only failure is that exit-code-1 annotation counts as memory_limit
# only when its log carries that panel line and the final attempt of every
# reviewer slot (pass + slot) is `failure_class=memory_limit`; any other final
# class (timeout, empty output, ...) or a missing panel line keeps it genuine,
# so a memory line in an ordinary failure never counts.
# Only the panel's deciding pass counts: the exit-1 check reads the `review`
# pass's status files only (pass 2 in two-pass mode, the single pass
# otherwise), so a successful pass 1 (`pass=pass1 ... failure_class=ok`) does
# not veto it. Claude-pool and ChatGPT slots log no attempt-result line, only
# `REVIEWER_POOL: slot=<s> pass=<p> status=<x>` (pool_finish, chatgpt_finish);
# such a slot of the deciding pass that ended with a status the panel counts
# as a hard failure keeps the job genuine.
INFRA_CRASH_PANEL_EXIT_MESSAGE = GENERIC_STEP_FAILURE
INFRA_CRASH_PANEL_FAILED_PATTERN = re.compile(INFRA_CRASH_LOG_LINE_PREFIX + r"All reviewers failed\.\s*\Z")
INFRA_CRASH_ATTEMPT_RESULT_PATTERN = re.compile(
	INFRA_CRASH_LOG_LINE_PREFIX + r"REVIEWER_ATTEMPT_RESULT pass=(\S+) slot=(\S+) .*\bfailure_class=([a-z_]+)\b")
INFRA_CRASH_POOL_RESULT_PATTERN = re.compile(
	INFRA_CRASH_LOG_LINE_PREFIX + r"REVIEWER_POOL: slot=(\S+) pass=(\S+) status=(\S+)")
# A reviewer slot skipped for its run budget before its first attempt
# (scripts/review_run_reviewers.sh, status skipped_budget) logs no attempt
# result, only this line, which names no pass; the panel counts it as a hard
# failure, so any such line keeps a panel exit 1 genuine.
INFRA_CRASH_BUDGET_SKIP_PATTERN = re.compile(
	INFRA_CRASH_LOG_LINE_PREFIX + r"Reviewer slot \S+ \(\S+\) skipped \u2014 only [0-9]+s remain before ")
# The pass whose result decides the panel's exit (run_reviewer_pass "review").
INFRA_CRASH_PANEL_PASS = "review"
# Slot statuses the panel does not count as a hard failure
# (scripts/review_run_reviewers.sh, final "All reviewers failed." check).
INFRA_CRASH_POOL_NEUTRAL_STATUSES = frozenset({"success", "pr_closed", "skipped_unmapped", "skipped_open", "skipped_pool"})
# ANSI colour codes stripped from each log line before matching.
INFRA_CRASH_ANSI_PATTERN = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
# Job logs are streamed to a temporary file and scanned line by line, at most
# this many bytes per read, so memory stays bounded for a log of any size.
INFRA_CRASH_LOG_LINE_LIMIT = 64 * 1024
# Final-CI workflows whose wave-PR / final-PR runs also count.
INFRA_CRASH_CI_WORKFLOWS = ("ci.yml",)
# ci.yml's dispatch run-name (.github/workflows/ci.yml run-name).
INFRA_CRASH_CI_RUN_TITLE = re.compile(r"CI \[pr:([1-9][0-9]{0,9})\](?: \[(?:sync-quick|delta)\])?\Z")
INFRA_CRASH_SINCE_PATTERN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z\Z")
INFRA_CRASH_KEY_PATTERN = re.compile(r"[1-9][0-9]{0,19}:[1-9][0-9]{0,3}\Z")
# Max entries of the known file honoured (the poller caps its own lists).
INFRA_CRASH_KNOWN_MAX = 2000
# No read starts after this many seconds (classifications stop with
# "unverified", the final-CI listings are skipped past half of it): the poller
# kills the scan at `timeout 240`, and one read may take up to 30 s (60 s for a
# job log, capped by the time left).
INFRA_CRASH_DEADLINE_SECONDS = 150
# Upper bound of `infra-crash-scan --max-reads` (issue #10753).
INFRA_CRASH_MAX_READS_LIMIT = 50


def infra_crash_branch_issue(branch: object, issues: set[int]) -> int | None:
	"""The wave issue whose implementation branch ``branch`` is, or None.

	Same branch rule as the poller's issue-branch match:
	(^|/)(ai/(issue-)?|ai-(implement-)?)<n>([^0-9A-Za-z_]|$).
	"""
	if not isinstance(branch, str) or not branch:
		return None
	for number in sorted(issues):
		if re.search(r"(^|/)(ai/(issue-)?|ai-(implement-)?)" + str(number) + r"([^0-9A-Za-z_]|$)", branch):
			return number
	return None


def infra_crash_ci_dispatch_target(run: dict, issues: set[int], final_pr: int,
		final_branch: str) -> tuple[int, int | None] | None:
	"""(pr, issue) of a dispatched ci.yml final-CI run, or None.

	The run-name must be ci.yml's `CI [pr:<n>]` form. The final PR (issue
	None) needs the run-name to name ``final_pr`` and the head branch to be
	``final_branch`` (empty: the final PR's dispatched CI is not mapped here);
	any other PR needs a head branch that is a wave branch.
	"""
	if run.get("event") != "workflow_dispatch":
		return None
	match = INFRA_CRASH_CI_RUN_TITLE.fullmatch(run.get("display_title") or "")
	if match is None:
		return None
	number = int(match[1])
	branch = run.get("head_branch")
	if positive_number(final_pr) and number == final_pr:
		return (number, None) if final_branch and branch == final_branch else None
	issue = infra_crash_branch_issue(branch, issues)
	return (number, issue) if issue is not None else None


def infra_crash_job_log_memory_limit(repo: str, job_id: int, timeout_seconds: int = 60,
		require_panel_failure: bool = False, *, missing_log_unverified: bool = False) -> bool:
	"""True when the job's log shows a reviewer memory-cap kill.

	Without ``require_panel_failure``: any reviewer `REVIEWER_ATTEMPT_RESULT
	... failure_class=memory_limit` line. With it (a job that failed with the
	panel's exit code 1): the log also carries "All reviewers failed.", the
	final attempt of every reviewer slot of the deciding `review` pass is
	memory_limit, and no pool / ChatGPT slot of that pass logged a
	hard-failure `REVIEWER_POOL` status.

	One job-log GET (with --allow-escape-sequences: job logs carry ANSI colour
	codes, which gh refuses without it), streamed to a temporary file and
	scanned line by line, so memory stays bounded. A log that is gone (HTTP
	404/410) has no match; any other read failure raises ValueError (the
	caller reports "unverified" and retries next tick). The log text is never
	printed. With ``missing_log_unverified`` (issue #10739, review-dead-pr) a
	log that is gone raises ValueError too: a missing log proves neither a
	memory-cap kill nor a genuine failure, so it must not become a durable
	not_infra verdict.
	"""
	any_memory_line = False
	panel_failed = False
	final_class: dict[str, str] = {}
	pool_hard_failure = False
	with tempfile.TemporaryFile() as handle:
		result = subprocess.run(
			["gh", "api", "--allow-escape-sequences", f"repos/{repo}/actions/jobs/{job_id}/logs"],
			stdout=handle, stderr=subprocess.PIPE, timeout=max(1, min(60, timeout_seconds)), check=False,
		)
		if result.returncode != 0:
			stderr = result.stderr.decode("utf-8", "replace") if isinstance(result.stderr, bytes) else (result.stderr or "")
			if re.search(r"HTTP 4(04|10)\b", stderr):
				if missing_log_unverified:
					raise ValueError("log_missing")
				return False
			raise ValueError("log_unreadable")
		handle.seek(0)
		for raw in iter(lambda: handle.readline(INFRA_CRASH_LOG_LINE_LIMIT), b""):
			line = INFRA_CRASH_ANSI_PATTERN.sub("", raw.decode("utf-8", "replace")).rstrip("\r\n")
			if INFRA_CRASH_MEMORY_LIMIT_LOG_PATTERN.search(line):
				any_memory_line = True
			if INFRA_CRASH_PANEL_FAILED_PATTERN.search(line):
				panel_failed = True
			attempt = INFRA_CRASH_ATTEMPT_RESULT_PATTERN.search(line)
			if attempt is not None and attempt[1] == INFRA_CRASH_PANEL_PASS:
				final_class[attempt[2]] = attempt[3]
			pool = INFRA_CRASH_POOL_RESULT_PATTERN.search(line)
			if pool is not None and pool[2] == INFRA_CRASH_PANEL_PASS \
					and pool[3] not in INFRA_CRASH_POOL_NEUTRAL_STATUSES:
				pool_hard_failure = True
			if INFRA_CRASH_BUDGET_SKIP_PATTERN.search(line):
				pool_hard_failure = True
	if not require_panel_failure:
		return any_memory_line
	return panel_failed and not pool_hard_failure and bool(final_class) \
		and all(value == "memory_limit" for value in final_class.values())


def classify_infra_crash(repo: str, run_id: int, attempt: int = 1, read_logs: bool = False,
		deadline: float | None = None, *, include_cancelled_jobs: bool = False,
		job_infra_classes: bool = False, missing_log_unverified: bool = False) -> str:
	"""Return "runner_lost", "memory_limit", "genuine", "clean" or "unverified" (issue #10711),
	or, only with ``job_infra_classes=True``, "checkout_fetch" or "action_resolution",
	or, only with ``missing_log_unverified=True``, "log_missing".

	Issue #10739 (review-dead-pr) adds three keyword flags, all off by default
	so infra-crash-scan is unchanged:
	- ``include_cancelled_jobs``: when no job failed, the cancelled jobs are
		judged by the same rules (as classify_review_runner_lost does), so a run
		that concluded `cancelled` after a runner shutdown can be infra. A
		manual or concurrency cancel carries no runner-loss annotation and
		stays "genuine".
	- ``job_infra_classes``: a judged job also counts as infrastructure when
		it failed at the checkout step with only checkout-fetch annotations
		(job_failed_at_checkout + checkout_fetch_annotations, or for the
		review job's layout job_failed_at_review_checkout +
		review_checkout_fetch_annotations: verdict
		"checkout_fetch") or ran no step and every failure annotation is the
		ACTION_RESOLUTION_MESSAGE text (verdict "action_resolution"). Both use
		the job and annotation data already read (no extra API read).
	- ``missing_log_unverified``: a job log that is gone (HTTP 404/410) gives
		"log_missing" instead of "genuine" (see infra_crash_job_log_memory_limit)
		for a job with a signal exit (137/143) annotation: the kill is not
		proven to be a runner death, and the caller can end the head with one
		escalation instead of re-classifying it. A job whose only failure is the
		panel's generic exit 1 still gives "genuine" when its log is gone, and a
		job already proven "memory_limit", "checkout_fetch",
		"action_resolution" or a runner loss (in any job of the run) keeps
		that verdict. The remaining failed jobs are still
		judged after a missing log, so any genuine failure among them still
		gives "genuine". Callers that set this flag must handle "log_missing".
	Precedence: "genuine" (any job) > "memory_limit" > "checkout_fetch" /
	"action_resolution" (the first one seen) > "runner_lost" proven on a job
	> "log_missing" > "runner_lost": a class proven on any job of the run
	(a runner loss included) keeps its verdict when another job's log is
	missing.

	Reads one attempt of a run: one jobs GET plus at most
	MAX_FAILED_JOBS_CLASSIFIED annotation GETs and, with ``read_logs`` (review
	wrapper runs), at most MAX_FAILED_JOBS_CLASSIFIED job-log GETs. No read
	starts after ``deadline`` (time.monotonic()); the attempt is then
	"unverified".
	- "runner_lost": every failed job has a runner-loss annotation
		(runner_loss_message) and no failure annotation other than runner-loss
		text or SHUTDOWN_COMPANION_MESSAGE (the classify_review_runner_lost rule).
	- "memory_limit": every failed job is either lost as above or was killed
		by a memory cap: its failure annotations are only runner-loss text,
		SHUTDOWN_COMPANION_MESSAGE, a `failure_class=memory_limit` annotation, a
		signal exit (INFRA_CRASH_SIGNAL_EXIT_PATTERN) or (``read_logs``) the
		panel's INFRA_CRASH_PANEL_EXIT_MESSAGE, and it carries a
		`failure_class=memory_limit` annotation or (``read_logs``) its log
		carries the reviewer's `REVIEWER_ATTEMPT_RESULT ...
		failure_class=memory_limit` line, which scripts/review_run_reviewers.sh
		writes as plain log text. With the panel's exit code 1 the log must also
		show that every reviewer slot ended memory_limit and the panel failed
		(infra_crash_job_log_memory_limit ``require_panel_failure``).
	- "genuine": anything else, including more than MAX_FAILED_JOBS_CLASSIFIED
		failed jobs (a failed step always adds its own exit-code annotation, so
		an ordinary test failure is never counted).
	- "clean": no job of the attempt failed (for example an attempt that
		passed before a re-run, or one whose jobs were only cancelled).
	- "unverified": read errors or the deadline (retried next tick).
	Annotation and log text are never logged.
	"""
	def out_of_time() -> bool:
		return deadline is not None and time.monotonic() > deadline

	job_class = ""
	try:
		if out_of_time():
			return "unverified"
		jobs = list_run_jobs(repo, run_id, attempt=attempt)
		if any(job["conclusion"] not in BENIGN_JOB_CONCLUSIONS for job in jobs):
			return "genuine"
		failed = [job for job in jobs if job["conclusion"] == "failure"]
		if not failed and include_cancelled_jobs:
			failed = [job for job in jobs if job["conclusion"] == "cancelled"]
		if not failed:
			return "clean"
		if len(failed) > MAX_FAILED_JOBS_CLASSIFIED:
			return "genuine"
		memory_limit = False
		log_missing = False
		runner_lost_proven = False
		job_class = ""
		for job in failed:
			if out_of_time():
				return "unverified"
			check_run_id = int(CHECK_RUN_URL_PATTERN.search(job["check_run_url"])[1])
			annotations = failure_annotations(repo, check_run_id)
			messages = [item["message"].strip() for item in annotations]
			if any(runner_loss_message(text) for text in messages) \
					and all(runner_loss_message(text) or text == SHUTDOWN_COMPANION_MESSAGE for text in messages):
				runner_lost_proven = True
				continue
			if job_infra_classes:
				if (job_failed_at_checkout(job) and checkout_fetch_annotations(annotations)) \
						or (job_failed_at_review_checkout(job) and review_checkout_fetch_annotations(annotations)):
					job_class = job_class or "checkout_fetch"
					continue
				if job_ran_no_steps(job) and messages \
						and all(ACTION_RESOLUTION_MESSAGE.fullmatch(text) for text in messages):
					job_class = job_class or "action_resolution"
					continue
			# The panel's exit code 1 is allowed only for review-wrapper runs, and
			# then only with the strict log check below.
			panel_exit = read_logs and INFRA_CRASH_PANEL_EXIT_MESSAGE in messages
			if not all(runner_loss_message(text) or text == SHUTDOWN_COMPANION_MESSAGE
					or INFRA_CRASH_MEMORY_LIMIT_PATTERN.search(text)
					or INFRA_CRASH_SIGNAL_EXIT_PATTERN.fullmatch(text)
					or (panel_exit and text == INFRA_CRASH_PANEL_EXIT_MESSAGE) for text in messages):
				return "genuine"
			if not panel_exit and any(INFRA_CRASH_MEMORY_LIMIT_PATTERN.search(text) for text in messages):
				memory_limit = True
				continue
			if not read_logs or not (panel_exit or any(INFRA_CRASH_SIGNAL_EXIT_PATTERN.fullmatch(text) for text in messages)):
				return "genuine"
			if out_of_time():
				return "unverified"
			remaining = int(deadline - time.monotonic()) if deadline is not None else 60
			# A missing log is reported (log_missing) only for a job with a
			# signal exit (137/143): that is evidence of a kill. A job whose only
			# failure is the panel's generic exit 1 keeps the old meaning of a
			# missing log ("genuine"), so an ordinary review failure is never
			# escalated just because its log expired.
			signal_exit = any(INFRA_CRASH_SIGNAL_EXIT_PATTERN.fullmatch(text) for text in messages)
			try:
				log_memory_limit = infra_crash_job_log_memory_limit(repo, int(job["id"]), remaining,
					require_panel_failure=panel_exit, missing_log_unverified=missing_log_unverified and signal_exit)
			except ValueError as exc:
				if not (missing_log_unverified and str(exc) == "log_missing"):
					raise
				# Remember the missing log and keep judging the remaining failed
				# jobs: a later genuine failure must still return "genuine", so an
				# earlier job's infrastructure verdict never hides it.
				log_missing = True
				continue
			if not log_memory_limit:
				return "genuine"
			memory_limit = True
		# One rule for every proven infrastructure class: a memory-cap kill, a
		# checkout_fetch / action_resolution failure or a runner loss proven on
		# another job of the run keeps its verdict rather than becoming
		# log_missing (a missing log proves nothing either way; the dispatch
		# stays bounded by the caller's per-head cap). Only a run with no
		# proven class is log_missing.
		if memory_limit:
			return "memory_limit"
		if job_class:
			return job_class
		return "log_missing" if log_missing and not runner_lost_proven else "runner_lost"
	except ValueError:
		return "unverified"
	except (OSError, subprocess.TimeoutExpired):
		return "unverified"


def _infra_crash_known(path: str) -> tuple[set[str], dict[str, int]]:
	"""Known run keys and the PR -> issue cache from the poller's known file.

	A missing path or file means nothing is known; a malformed file raises
	ValueError (the caller reports invalid_args, so nothing is double-counted).
	"""
	if not path:
		return set(), {}
	try:
		payload = json.loads(Path(path).read_text(encoding="utf-8"))
	except FileNotFoundError:
		return set(), {}
	except (OSError, ValueError) as exc:
		raise ValueError("known_unreadable") from exc
	if not isinstance(payload, dict):
		raise ValueError("known_unreadable")
	keys = payload.get("keys", [])
	pr_issue = payload.get("pr_issue", {})
	if not isinstance(keys, list) or not isinstance(pr_issue, dict) or len(keys) > INFRA_CRASH_KNOWN_MAX \
			or len(pr_issue) > INFRA_CRASH_KNOWN_MAX:
		raise ValueError("known_unreadable")
	known = {key for key in keys if isinstance(key, str) and INFRA_CRASH_KEY_PATTERN.fullmatch(key)}
	cache = {pr: issue for pr, issue in pr_issue.items()
		if isinstance(pr, str) and re.fullmatch(r"[1-9][0-9]{0,9}", pr) and type(issue) is int and issue >= 0}
	return known, cache


def infra_crash_scan(repo: str, since_iso: str, issues: set[int], final_pr: int, known: set[str],
		pr_issue: dict[str, int], final_branch: str = "", max_reads: int = MAX_FAILURE_CLASSIFICATIONS_PER_TICK) -> dict:
	"""Scan review and final-CI run attempts since ``since_iso`` (see the block comment above).

	Returns {"outcome", "crashes", "checked", "pr_issue", "truncated"}.
	``crashes`` entries: {run_id, attempt, pr, issue, kind, created_at,
	wrapper}; ``issue`` is null for the final PR. Each finished attempt is
	read once: the latest attempt of a failed run and every earlier attempt
	of a re-run run (newest run first). ``checked`` holds the
	`<run_id>:<attempt>` keys classified "genuine" or "clean" (never read
	again). "unverified" attempts and attempts beyond the per-tick cap are
	left out, so the next tick retries them. ``pr_issue`` maps a dispatched
	review run's PR to its wave issue (0 = not a wave PR). ``truncated`` is
	true when a listing hit REVIEW_RUNNER_LOST_MAX_PAGES or a final-CI
	listing could not be read (the review-wrapper listings still count).
	A failed review-wrapper listing is "listing_unavailable". ``max_reads``
	(default MAX_FAILURE_CLASSIFICATIONS_PER_TICK, the poller's per-tick cap)
	bounds the PR and classification reads of one scan; the promote-candidate
	follower passes a larger value.
	"""
	started = time.monotonic()
	deadline = started + INFRA_CRASH_DEADLINE_SECONDS
	result: dict = {"outcome": "ok", "crashes": [], "checked": [], "pr_issue": dict(pr_issue), "truncated": False}
	runs: list[dict] = []
	listing_log = io.StringIO()
	try:
		# list_review_runs prints a REVIEW_RUNNER_LOST_RERUN line on a
		# truncated listing; keep this subcommand's stdout to one JSON line.
		with contextlib.redirect_stdout(listing_log):
			for wrapper in REVIEW_RUNNER_LOST_WRAPPERS:
				runs.extend(list_review_runs(repo, wrapper, since_iso))
	except (ValueError, OSError, subprocess.TimeoutExpired):
		result["outcome"] = "listing_unavailable"
		return result
	# A final-CI listing failure (or no time left for it) keeps the review
	# runs already read and is reported as a truncated scan.
	for workflow in INFRA_CRASH_CI_WORKFLOWS:
		if time.monotonic() - started > INFRA_CRASH_DEADLINE_SECONDS / 2:
			result["truncated"] = True
			continue
		try:
			with contextlib.redirect_stdout(listing_log):
				runs.extend(list_review_runs(repo, workflow, since_iso))
		except (ValueError, OSError, subprocess.TimeoutExpired):
			result["truncated"] = True
	if "listing_truncated" in listing_log.getvalue():
		result["truncated"] = True
	since_dt = datetime.fromisoformat(since_iso.replace("Z", "+00:00"))
	pending: list[tuple[dict, int]] = []
	seen: set[str] = set()
	for run in sorted(runs, key=_review_run_order, reverse=True):
		if datetime.fromisoformat(run["created_at"].replace("Z", "+00:00")) < since_dt:
			continue
		latest = run["run_attempt"]
		attempts = [latest] if run["status"] == "completed" and run.get("conclusion") == "failure" else []
		# Earlier attempts are finished even while a re-run is in progress; a
		# crash whose re-run passed still counts (at most 10 earlier attempts).
		attempts.extend(range(latest - 1, max(0, latest - 11), -1))
		for attempt in attempts:
			key = f"{run['id']}:{attempt}"
			if key in known or key in seen:
				continue
			seen.add(key)
			pending.append((run, attempt))
	if not pending:
		return result
	default_branch = ""
	if any(review_run_dispatch_title(run) is not None for run, _attempt in pending):
		default_branch = review_runner_lost_default_branch(repo)
	reads = 0
	mapped: dict[int, tuple[int | None, int | None]] = {}
	for run, attempt in pending:
		if reads >= max_reads or time.monotonic() > deadline:
			break
		wrapper = run.get(REVIEW_RUNNER_LOST_LISTED_KEY, "")
		if run["id"] in mapped:
			number, issue = mapped[run["id"]]
		elif wrapper in INFRA_CRASH_CI_WORKFLOWS and run.get("event") == "workflow_dispatch":
			target = infra_crash_ci_dispatch_target(run, issues, final_pr, final_branch)
			if target is None:
				continue
			number, issue = target
			mapped[run["id"]] = (number, issue)
		else:
			number = review_run_pr(run, default_branch)
			branch_issue = infra_crash_branch_issue(run.get("head_branch"), issues) \
				if run.get("event") == "pull_request" else None
			if positive_number(final_pr) and number == final_pr:
				issue = None
			elif branch_issue is not None:
				issue = branch_issue
			elif number is None:
				continue
			elif run.get("event") == "pull_request" and isinstance(run.get("head_branch"), str) and run["head_branch"]:
				# A pull_request run names its PR branch: not a wave branch, not a wave PR.
				continue
			else:
				cached = result["pr_issue"].get(str(number))
				if cached is None:
					reads += 1
					try:
						payload = fetch_pr(repo, number)
					except (ValueError, OSError, subprocess.TimeoutExpired):
						continue
					head_ref = payload["head"].get("ref")
					cached = infra_crash_branch_issue(head_ref, issues) or 0
					result["pr_issue"][str(number)] = cached
				if not cached:
					continue
				issue = cached
			mapped[run["id"]] = (number, issue)
		if reads >= max_reads or time.monotonic() > deadline:
			break
		reads += 1
		key = f"{run['id']}:{attempt}"
		verdict = classify_infra_crash(repo, run["id"], attempt, read_logs=wrapper in REVIEW_RUNNER_LOST_WRAPPERS,
			deadline=deadline)
		if verdict in ("runner_lost", "memory_limit"):
			result["crashes"].append({"run_id": run["id"], "attempt": attempt, "pr": number,
				"issue": issue, "kind": verdict, "created_at": run["created_at"], "wrapper": wrapper})
		elif verdict in ("genuine", "clean"):
			# Final verdicts of a finished attempt: never read again.
			result["checked"].append(key)
	return result


def infra_crash_scan_cli(argv: list[str]) -> int:
	"""`infra-crash-scan --repo <o/r> --since <ISO8601Z> [--issues <csv>] [--final-pr <n|0>]
	[--final-branch <integration branch>] [--known-file <path>] [--max-reads <1-50>]`; always returns 0.

	Prints exactly one JSON line: {"outcome": "ok|listing_unavailable|
	invalid_args|error", "crashes": [...], "checked": [...], "pr_issue": {...},
	"truncated": bool}. REVIEW_RUNNER_LOST_DEFAULT_BRANCH (default empty: read
	once when needed) comes from the environment. --final-branch (default
	empty) lets the final PR's dispatched ci.yml runs count. --max-reads
	(default MAX_FAILURE_CLASSIFICATIONS_PER_TICK) caps the reads of this scan.
	"""
	empty = {"crashes": [], "checked": [], "pr_issue": {}, "truncated": False}
	values = {"--repo": "", "--since": "", "--issues": "", "--final-pr": "0", "--final-branch": "", "--known-file": "",
		"--max-reads": str(MAX_FAILURE_CLASSIFICATIONS_PER_TICK)}
	args = list(argv)
	while args:
		flag = args.pop(0)
		if flag not in values or not args:
			print(json.dumps(dict(empty, outcome="invalid_args")))
			return 0
		values[flag] = args.pop(0)
	issues_text = values["--issues"]
	if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", values["--repo"]) or ".." in values["--repo"] \
			or not INFRA_CRASH_SINCE_PATTERN.fullmatch(values["--since"]) \
			or not re.fullmatch(r"(0|[1-9][0-9]{0,9})", values["--final-pr"]) \
			or (values["--final-branch"] and not REVIEW_RUNNER_LOST_BRANCH_PATTERN.fullmatch(values["--final-branch"])) \
			or (issues_text and not re.fullmatch(r"[1-9][0-9]{0,9}(,[1-9][0-9]{0,9})*", issues_text)) \
			or not re.fullmatch(r"[1-9][0-9]?", values["--max-reads"]) or int(values["--max-reads"]) > INFRA_CRASH_MAX_READS_LIMIT:
		print(json.dumps(dict(empty, outcome="invalid_args")))
		return 0
	try:
		datetime.fromisoformat(values["--since"].replace("Z", "+00:00"))
		known, pr_issue = _infra_crash_known(values["--known-file"])
	except ValueError:
		print(json.dumps(dict(empty, outcome="invalid_args")))
		return 0
	issues = {int(item) for item in issues_text.split(",") if item}
	try:
		result = infra_crash_scan(values["--repo"], values["--since"], issues, int(values["--final-pr"]),
			known, pr_issue, values["--final-branch"], max_reads=int(values["--max-reads"]))
	except Exception as exc:  # noqa: BLE001 - fail open: the poller keeps its ledger
		print(f"::warning::infra-crash-scan unexpected {type(exc).__name__}", file=sys.stderr)
		result = dict(empty, outcome="error")
	print(json.dumps(result))
	return 0


# --- Dead review of a PR no pipeline issue links to (issue #10739) ----------
# The poller (scripts/orchestrate_poll_process.sh run_review_dead_pr_retry_pass)
# calls `review-dead-pr` at most once per tick, and only when its open-PR
# GraphQL snapshot holds a candidate: an open same-repository PR whose head's
# ai-review/head-gate status is `pending`, with no ladder-linked pipeline issue
# and no capped dead-review marker for that head. This helper is read-only:
# it proves (or refuses) that the PR's newest review run for that head died on
# runner infrastructure and returns one decision per candidate; the poller does
# every write (marker comment, fresh dispatch, ai:needs-human, operator step).
#
# API reads: one list_review_runs listing per REVIEW_RUNNER_LOST_WRAPPERS entry
# (at most REVIEW_DEAD_PR_MAX_PAGES pages of 100, created at or after the
# oldest candidate's gate time minus REVIEW_RUNNER_LOST_LOOKBACK_MINUTES, but
# never before now minus REVIEW_DEAD_PR_MAX_WINDOW_HOURS, so one old PR cannot
# widen every tick's listing), one
# repository GET for the default branch only when a PR-named dispatched run is
# listed and REVIEW_RUNNER_LOST_DEFAULT_BRANCH is empty, and per classified
# candidate (at most MAX_FAILURE_CLASSIFICATIONS_PER_TICK) the reads of
# classify_infra_crash: one jobs GET for the newest attempt, at most
# MAX_FAILED_JOBS_CLASSIFIED annotation GETs and, for a signal or panel exit,
# at most MAX_FAILED_JOBS_CLASSIFIED job-log GETs. Annotation and log text are
# never printed or returned.
REVIEW_DEAD_PR_MAX_PAGES = 10
# Must equal REVIEW_DEAD_PR_RETRY_MAX_CANDIDATES in the poller (a test checks);
# a surplus candidate still gets a `candidate_cap` decision.
REVIEW_DEAD_PR_MAX_CANDIDATES = 20
REVIEW_DEAD_PR_MAX_WINDOW_HOURS = 168
REVIEW_DEAD_PR_RETRY_AFTER_DEFAULT_MINUTES = 60
# The classify_infra_crash verdicts that count as a review run dying on runner
# infrastructure. INFRA_VERDICTS' `abandoned` (ci.yml's `lint` aggregate) and
# `budget_timeout` (ai:ci-budget issues) do not apply to review runs.
REVIEW_DEAD_PR_INFRA_VERDICTS = ("runner_lost", "memory_limit", "checkout_fetch", "action_resolution")
# Run conclusions that mean no review ran at all; such a run is ignored when
# choosing the newest relevant run. A `success` run is NOT ignored: the head
# gate only turns `success` on the merge-ready paths, so a review that
# finished normally leaves the gate pending, and re-dispatching then would
# loop. Such a head is skipped (`review_finished`) with no write: a visible
# comment on every healthy head would start the comment wrappers for nothing.
REVIEW_DEAD_PR_IGNORED_CONCLUSIONS = ("skipped", "neutral")


def review_dead_pr_retry_after_minutes() -> int:
	# REVIEW_DEAD_PR_RETRY_AFTER_MINUTES (default 60), re-validated here; any
	# value other than a non-negative integer falls back to the default.
	raw = os.environ.get("REVIEW_DEAD_PR_RETRY_AFTER_MINUTES", "").strip()
	if re.fullmatch(r"[0-9]{1,6}", raw):
		return int(raw)
	return REVIEW_DEAD_PR_RETRY_AFTER_DEFAULT_MINUTES


def _review_dead_pr_iso(value: object) -> datetime | None:
	if not isinstance(value, str) or not INFRA_CRASH_SINCE_PATTERN.fullmatch(value):
		return None
	try:
		parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
	except ValueError:
		return None
	return parsed if parsed.tzinfo is not None else None


def review_dead_pr_candidate(item: object) -> dict | None:
	"""A validated candidate, or None when any field is malformed."""
	if not isinstance(item, dict):
		return None
	pr, head, gate_run = item.get("pr"), item.get("head"), item.get("gate_run")
	attempts, max_retries = item.get("attempts"), item.get("max_retries")
	# recorded_run / recorded_at (optional): the run and at= epoch of the
	# head's newest verdict= marker.
	recorded_run, recorded_at = item.get("recorded_run"), item.get("recorded_at")
	gate_created = _review_dead_pr_iso(item.get("gate_created_at"))
	if not positive_number(pr) or not isinstance(head, str) or not SHA_PATTERN.fullmatch(head) \
			or not head == head.lower() or gate_created is None \
			or not (gate_run is None or positive_number(gate_run)) \
			or not (recorded_run is None or positive_number(recorded_run)) \
			or not (recorded_at is None or (type(recorded_at) is int and recorded_at > 0)) \
			or type(attempts) is not int or attempts < 0 or type(max_retries) is not int or max_retries < 0:
		return None
	return {"pr": pr, "head": head, "gate_created": gate_created, "gate_run": gate_run,
		"recorded_run": recorded_run, "recorded_at": recorded_at, "attempts": attempts, "max_retries": max_retries}


def _review_dead_pr_out(pr: object, head: object, run: object, action: str, reason: str) -> dict:
	return {
		"pr": pr if positive_number(pr) else None,
		"head": head if isinstance(head, str) and SHA_PATTERN.fullmatch(head) else None,
		"run": run if positive_number(run) else None,
		"action": action,
		"reason": reason if REVIEW_RUNNER_LOST_REASON_PATTERN.fullmatch(reason) else "invalid",
	}


def review_dead_pr_process(repo: str, candidates: list, now: datetime | None = None) -> list[dict]:
	"""One decision per candidate: {pr, head, run, action, reason}.

	``action`` is `dispatch` (reason = the infra verdict), `capped`
	(reason cap_reached, or log_expired: the run's job log is needed and has
	expired), `record` (reason not_infra: classify_infra_crash
	judged the newest failed or cancelled run genuine or clean; the poller
	writes a verdict marker bound to that run) or `skip` (nothing is written;
	retried next tick).
	"""
	started = time.monotonic()
	now = now or datetime.now(timezone.utc)
	results: list[dict] = []
	valid: list[dict] = []
	for index, item in enumerate(candidates):
		if index >= REVIEW_DEAD_PR_MAX_CANDIDATES:
			pr = item.get("pr") if isinstance(item, dict) else None
			results.append(_review_dead_pr_out(pr, item.get("head") if isinstance(item, dict) else None,
				None, "skip", "candidate_cap"))
			continue
		candidate = review_dead_pr_candidate(item)
		if candidate is None:
			pr = item.get("pr") if isinstance(item, dict) else None
			results.append(_review_dead_pr_out(pr, None, None, "skip", "invalid_candidate"))
			continue
		valid.append(candidate)
	if not valid:
		return results

	def skip_all(reason: str) -> list[dict]:
		return results + [_review_dead_pr_out(c["pr"], c["head"], None, "skip", reason) for c in valid]

	oldest = min(candidate["gate_created"] for candidate in valid)
	cutoff = max(oldest - timedelta(minutes=REVIEW_RUNNER_LOST_LOOKBACK_MINUTES),
		now - timedelta(hours=REVIEW_DEAD_PR_MAX_WINDOW_HOURS))
	cutoff_iso = cutoff.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
	runs: list[dict] = []
	truncated: list[str] = []
	for wrapper in REVIEW_RUNNER_LOST_WRAPPERS:
		try:
			runs.extend(list_review_runs(repo, wrapper, cutoff_iso, max_pages=REVIEW_DEAD_PR_MAX_PAGES,
				truncated_out=truncated))
		except (ValueError, OSError, subprocess.TimeoutExpired):
			# Without every listing the newest review run cannot be proven.
			return skip_all("listing_unavailable")
	default_branch = ""
	if any(review_run_dispatch_title(run) is not None for run in runs):
		default_branch = review_runner_lost_default_branch(repo)
		if not default_branch:
			return skip_all("default_branch_unavailable")
	try:
		dispatched_now = review_runner_lost_skip_prs()
	except OSError:
		return skip_all("skip_list_unavailable")
	by_pr: dict[int, list[dict]] = {}
	for run in runs:
		number = review_run_pr(run, default_branch)
		if number is not None:
			by_pr.setdefault(number, []).append(run)
	# Listings are newest first, so a run a truncated wrapper did not return is
	# no newer than the oldest run it did return. A candidate's newest visible
	# run proves nothing unless it is newer than every such boundary.
	boundaries = []
	for wrapper in truncated:
		listed = [_review_run_order(run)[0] for run in runs if run.get(REVIEW_RUNNER_LOST_LISTED_KEY) == wrapper]
		boundaries.append(min(listed) if listed else float("inf"))
	retry_after = timedelta(minutes=review_dead_pr_retry_after_minutes())
	classified = 0
	for candidate in valid:
		pr, head = candidate["pr"], candidate["head"]
		if pr in dispatched_now:
			results.append(_review_dead_pr_out(pr, head, None, "skip", "dispatched_this_tick"))
			continue
		pr_runs = by_pr.get(pr, [])
		if not pr_runs and truncated:
			results.append(_review_dead_pr_out(pr, head, None, "skip", "listing_truncated"))
			continue
		relevant = [run for run in pr_runs
			if (candidate["gate_run"] is not None and run["id"] == candidate["gate_run"])
			or (run["event"] == "workflow_dispatch"
				and datetime.fromisoformat(run["created_at"].replace("Z", "+00:00")) >= candidate["gate_created"])
			or (run["event"] == "pull_request" and review_run_head(run) == head)]
		relevant = [run for run in relevant
			if not (run["status"] == "completed" and run.get("conclusion") in REVIEW_DEAD_PR_IGNORED_CONCLUSIONS)]
		if not relevant:
			# No visible run is no evidence either way: nothing is written. A gate
			# older than the window is skipped too (outside_window): a review that
			# finished normally leaves the gate pending, so an old gate with no
			# visible run proves no infrastructure death and must not escalate a
			# healthy idle PR. A review that died while the pass runs is judged
			# within the window, long before its run ages out.
			if truncated:
				results.append(_review_dead_pr_out(pr, head, None, "skip", "listing_truncated"))
			elif candidate["gate_created"] < cutoff:
				results.append(_review_dead_pr_out(pr, head, None, "skip", "outside_window"))
			else:
				results.append(_review_dead_pr_out(pr, head, None, "skip", "no_failed_review_run"))
			continue
		newest = max(relevant, key=_review_run_order)
		run_id = newest["id"]
		if any(_review_run_order(newest)[0] <= boundary for boundary in boundaries):
			results.append(_review_dead_pr_out(pr, head, run_id, "skip", "listing_truncated"))
			continue
		if candidate["recorded_run"] is not None and run_id == candidate["recorded_run"]:
			# Already judged not infra; a newer run on the same head is judged anew,
			# and so is a re-run attempt of this run (same id, later updated_at).
			recorded_end = _review_dead_pr_iso(newest.get("updated_at"))
			if candidate["recorded_at"] is None or (recorded_end is not None
					and recorded_end.timestamp() <= candidate["recorded_at"]):
				results.append(_review_dead_pr_out(pr, head, run_id, "skip", "not_infra_recorded"))
				continue
		if newest["status"] != "completed":
			results.append(_review_dead_pr_out(pr, head, run_id, "skip", "in_flight"))
			continue
		if newest.get("conclusion") not in ("failure", "cancelled"):
			results.append(_review_dead_pr_out(pr, head, run_id, "skip", "review_finished"))
			continue
		ended = _review_dead_pr_iso(newest.get("updated_at"))
		if ended is None:
			results.append(_review_dead_pr_out(pr, head, run_id, "skip", "unverified"))
			continue
		if now - ended < retry_after:
			results.append(_review_dead_pr_out(pr, head, run_id, "skip", "too_recent"))
			continue
		if classified >= MAX_FAILURE_CLASSIFICATIONS_PER_TICK \
				or time.monotonic() - started > REVIEW_RUNNER_LOST_DEADLINE_SECONDS:
			results.append(_review_dead_pr_out(pr, head, run_id, "skip", "tick_cap"))
			continue
		classified += 1
		verdict = classify_infra_crash(repo, run_id, attempt=newest["run_attempt"], read_logs=True,
			deadline=started + REVIEW_RUNNER_LOST_DEADLINE_SECONDS,
			include_cancelled_jobs=True, job_infra_classes=True, missing_log_unverified=True)
		if verdict in REVIEW_DEAD_PR_INFRA_VERDICTS:
			if candidate["attempts"] < candidate["max_retries"]:
				results.append(_review_dead_pr_out(pr, head, run_id, "dispatch", verdict))
			else:
				results.append(_review_dead_pr_out(pr, head, run_id, "capped", "cap_reached"))
		elif verdict in ("genuine", "clean"):
			results.append(_review_dead_pr_out(pr, head, run_id, "record", "not_infra"))
		elif verdict == "log_missing":
			# The run needs its job log to be judged and the log has expired: no
			# later tick can judge it either, and a missing log is no proof of a
			# runner death, so the head is escalated once (never re-dispatched).
			results.append(_review_dead_pr_out(pr, head, run_id, "capped", "log_expired"))
		else:
			results.append(_review_dead_pr_out(pr, head, run_id, "skip", "unverified"))
	return results


def review_dead_pr_cli(argv: list[str]) -> int:
	"""`review-dead-pr --repo <o/r> --candidates <path> --out <path>`; always returns 0.

	--candidates holds a JSON array of at most REVIEW_DEAD_PR_MAX_CANDIDATES
	items `{pr, head, gate_created_at, gate_run|null, recorded_run|null (optional),
	recorded_at|null (optional epoch), attempts, max_retries}`; any further item gets a `candidate_cap` skip.
	Writes the review_dead_pr_process decisions as one JSON array to --out
	(an empty array on bad arguments or any error). REVIEW_DEAD_PR_RETRY_AFTER_MINUTES
	(default 60), REVIEW_RUNNER_LOST_SKIP_PRS_FILE (default empty) and
	REVIEW_RUNNER_LOST_DEFAULT_BRANCH (default empty: read once when needed)
	come from the environment. Nothing contractual is printed: the poller owns
	the REVIEW_DEAD_PR_RETRY log prefix.
	"""
	values = {"--repo": "", "--candidates": "", "--out": ""}
	args = list(argv)
	while args:
		flag = args.pop(0)
		if flag not in values or not args:
			print("::warning::review-dead-pr invalid arguments", file=sys.stderr)
			return 0
		values[flag] = args.pop(0)
	if not values["--out"]:
		print("::warning::review-dead-pr invalid arguments", file=sys.stderr)
		return 0
	result: list[dict] = []
	try:
		if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", values["--repo"]) or ".." in values["--repo"]:
			raise ValueError("invalid_repo")
		candidates = json.loads(Path(values["--candidates"]).read_text(encoding="utf-8"))
		if not isinstance(candidates, list):
			raise ValueError("invalid_candidates")
		result = review_dead_pr_process(values["--repo"], candidates)
	except Exception as exc:  # noqa: BLE001 - fail open: no decision means no write this tick
		# Class name only (never the message, which may carry API text).
		print(f"::warning::review-dead-pr unexpected {type(exc).__name__}", file=sys.stderr)
		result = []
	Path(values["--out"]).write_text(json.dumps(result), encoding="utf-8")
	return 0



# ---------------------------------------------------------------------------
# Self-hosted final CI (issue #11421): queue timing and the backstop reroute.
#
# ci.yml routes a same-repository final CI's read-only test jobs to the
# per-run runner-scaler label do-runner-ci-<run id> (attempt 1 only). The
# scaler reroutes a run it cannot serve; this backstop covers a scaler that
# is down: a final-CI run at attempt 1 with a job queued on its
# do-runner-ci-<run id> label for more than CI_SELF_HOSTED_BACKSTOP_MINUTES
# (default 20, range 5-600), and no job running on that label, is cancelled
# and, once completed, its failed
# (cancelled) jobs are re-run. The re-run is attempt 2, which ci.yml always
# sends to GitHub-hosted runners. A cancelled attempt-1 run whose re-run never
# went out (a scaler restart, a re-run refused before the run completed) gets
# that re-run here, read from the completed listing, but only while the run's
# head is still the head of its open PR: final CI's concurrency group
# (ci-final-pr-<n>, cancel-in-progress) also cancels a superseded head's
# queued jobs, and an attempt 2 of that head would cancel the current head's
# final CI. Without a fresh open-PR head map the completed arm sends nothing.
# Each re-run is preceded by one fresh listing of the head's final CI runs
# (_ci_backstop_rerun_blocker): a newer run there, any run of the same PR that
# is still live or already passed, or no answer, blocks it.
# At most
# CI_SELF_HOSTED_BACKSTOP_MAX_RUNS runs get a jobs read per tick. Only the
# source repository runs it, and a dry run only logs.
# Log: CI_SELF_HOSTED_BACKSTOP run=<id> outcome=rerouted|rerun_sent|skipped|failed reason=<token>
CI_SELF_HOSTED_LABEL_PREFIX = "do-runner-ci-"
CI_SELF_HOSTED_BACKSTOP_MAX_RUNS = 5
CI_SELF_HOSTED_BACKSTOP_DEFAULT_MINUTES = 20
CI_SELF_HOSTED_BACKSTOP_RECENT_SECONDS = 7200
CI_SELF_HOSTED_BACKSTOP_POLLS = 6
CI_SELF_HOSTED_BACKSTOP_POLL_SECONDS = 10
CI_SELF_HOSTED_FINAL_TITLE = re.compile(r"CI \[pr:([1-9][0-9]*)\]( \[delta\]| \[sync-quick\])?\Z")
_CI_BACKSTOP_LISTINGS: dict = {}
_RERUN_SENT_RUN_IDS: set = set()


def ci_self_hosted_backstop_minutes(raw: str | None) -> int:
	value = (raw or "").strip()
	if not value:
		return CI_SELF_HOSTED_BACKSTOP_DEFAULT_MINUTES
	if not re.fullmatch(r"[0-9]{1,4}", value) or not 5 <= int(value) <= 600:
		print("::warning::CI_SELF_HOSTED_BACKSTOP_MINUTES must be a whole number from 5 to 600; "
			f"using {CI_SELF_HOSTED_BACKSTOP_DEFAULT_MINUTES}.")
		return CI_SELF_HOSTED_BACKSTOP_DEFAULT_MINUTES
	return int(value)


def _iso_epoch(value: object) -> int | None:
	if not isinstance(value, str) or not value:
		return None
	try:
		parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
	except ValueError:
		return None
	if parsed.tzinfo is None:
		return None
	return int(parsed.timestamp())


def _ci_self_hosted_label(job: dict, run_id: int) -> bool:
	# The full-size label or the run's 4 GB label (`-4gb`, requested by the
	# ci.yml jobs not listed in CW_CI_8GB_JOBS): both are droplet routes.
	labels = job.get("labels")
	base = f"{CI_SELF_HOSTED_LABEL_PREFIX}{run_id}"
	return isinstance(labels, list) and labels in ([base], [f"{base}-4gb"])


def _ci_latest_jobs_any_status(repo: str, run_id: int) -> list[dict]:
	"""Jobs of the run's latest attempt, any status (one GET; `filter=latest`)."""
	result = subprocess.run(
		["gh", "api", "-X", "GET", f"repos/{repo}/actions/runs/{run_id}/jobs", "-f", "filter=latest", "-f", "per_page=100"],
		capture_output=True, text=True, timeout=30, check=False,
	)
	if result.returncode != 0:
		raise ValueError("jobs_unreadable")
	try:
		jobs = json.loads(result.stdout).get("jobs")
	except (ValueError, AttributeError) as exc:
		raise ValueError("jobs_unreadable") from exc
	if not isinstance(jobs, list) or len(jobs) >= 100:
		raise ValueError("jobs_unreadable")
	for job in jobs:
		if not isinstance(job, dict) or not positive_number(job.get("id")) or not isinstance(job.get("name"), str) \
				or not isinstance(job.get("status"), str):
			raise ValueError("jobs_unreadable")
	return jobs


def _ci_run_state(repo: str, run_id: int) -> dict | None:
	result = subprocess.run(
		["gh", "api", "-X", "GET", f"repos/{repo}/actions/runs/{run_id}"],
		capture_output=True, text=True, timeout=30, check=False,
	)
	if result.returncode != 0:
		return None
	try:
		payload = json.loads(result.stdout)
	except ValueError:
		return None
	return payload if isinstance(payload, dict) else None


def cancel_ci_run(repo: str, run_id: int) -> bool:
	try:
		result = subprocess.run(
			["gh", "api", "-i", "-X", "POST", f"repos/{repo}/actions/runs/{run_id}/cancel"],
			capture_output=True, text=True, timeout=30, check=False,
		)
	except (OSError, subprocess.TimeoutExpired):
		return False
	# Never print the response body.
	return result.returncode == 0 and bool(re.match(r"HTTP/\S+ 202\b", result.stdout))


def _ci_backstop_log(run_id: object, outcome: str, reason: str) -> None:
	print(f"CI_SELF_HOSTED_BACKSTOP run={run_id} outcome={outcome} reason={reason}")


def _ci_backstop_recent_seconds(threshold_minutes: int) -> int:
	"""How far back the completed arm looks: at least the threshold plus one hour.

	A run becomes an active candidate only once it is threshold old, so a
	fixed 2-hour window would skip, silently and forever, a run the active arm
	cancelled under a threshold of about two hours or more (5-600 allowed).
	"""
	return max(CI_SELF_HOSTED_BACKSTOP_RECENT_SECONDS, threshold_minutes * 60 + 3600)


def _ci_backstop_final_run(run: object) -> bool:
	return isinstance(run, dict) and positive_number(run.get("id")) and run.get("event") == "workflow_dispatch" \
		and isinstance(run.get("path"), str) and run["path"].split("@", 1)[0] == ".github/workflows/ci.yml" \
		and run.get("run_attempt") == 1 \
		and isinstance(run.get("display_title"), str) and bool(CI_SELF_HOSTED_FINAL_TITLE.fullmatch(run["display_title"]))


def _ci_backstop_newer_run_on_head(run: dict, active: list, completed: list) -> bool:
	"""True when a newer final CI (any attempt) exists for the run's head.

	Final CI's concurrency group (ci-final-pr-<n>, cancel-in-progress) would
	let an attempt 2 of the older run cancel the newer one, which is what CI
	reports for the head now; process() skips the same way (its `newest`).
	"""
	head_sha = run.get("head_sha")
	if not isinstance(head_sha, str) or not head_sha:
		return False
	order = (_iso_epoch(run.get("created_at")) or 0, run["id"])
	# The group is keyed by PR number: only a newer run of the same PR can be
	# cancelled by this run's attempt 2. An unparsed own title keeps the
	# conservative any-PR match.
	own_title = CI_SELF_HOSTED_FINAL_TITLE.fullmatch(run.get("display_title") or "") \
		if isinstance(run.get("display_title"), str) else None
	for other in list(active) + list(completed):
		if not isinstance(other, dict) or other.get("id") == run["id"] or other.get("head_sha") != head_sha \
				or other.get("event") != "workflow_dispatch" or not isinstance(other.get("path"), str) \
				or other["path"].split("@", 1)[0] != ".github/workflows/ci.yml" \
				or not isinstance(other.get("display_title"), str) \
				or not CI_SELF_HOSTED_FINAL_TITLE.fullmatch(other["display_title"]) \
				or not positive_number(other.get("id")):
			continue
		if own_title is not None \
				and CI_SELF_HOSTED_FINAL_TITLE.fullmatch(other["display_title"]).group(1) != own_title.group(1):
			continue
		other_created = _iso_epoch(other.get("created_at"))
		if other_created is None:
			# Fail closed: an unordered same-PR run might be the newer one.
			return True
		if (other_created, other["id"]) > order:
			return True
	return False


def _ci_backstop_live_run_of_pr(run: dict, runs: list) -> bool:
	"""True when another final CI of the run's PR on the same head has not finished.

	A queued run older than the wedged-queue threshold (`_is_wedged_queued`,
	ZOMBIE_RUN_MAX_QUEUED_HOURS, 24 hours by default) does not count. That is
	longer than the completed arm's window, so a younger abandoned queued run
	still blocks until the cancelled run ages out of the window.
	"""
	own_title = CI_SELF_HOSTED_FINAL_TITLE.fullmatch(run["display_title"])
	now_epoch = int(time.time())
	for other in runs:
		if not isinstance(other, dict) or other.get("id") == run["id"] or other.get("status") == "completed" \
				or other.get("head_sha") != run["head_sha"] or not isinstance(other.get("display_title"), str):
			continue
		other_title = CI_SELF_HOSTED_FINAL_TITLE.fullmatch(other["display_title"])
		if other_title is not None and own_title is not None and other_title.group(1) != own_title.group(1):
			continue
		if other_title is not None and not _is_wedged_queued(other, now_epoch, "ci_self_hosted_backstop"):
			return True
	return False


def _ci_backstop_passed_run_of_pr(run: dict, runs: list) -> bool:
	"""True when another final CI of the run's PR on the same head completed with success.

	The head already has a passing final CI verdict; attempt 2 of the cancelled
	run would only put an unfinished run back on the head, and
	`_pr_final_ci_decision` (pr_checks_lib.sh) answers in_flight before success,
	so the merge would wait for it (PR #12815). Other conclusions do not count.

	Only a success that finished strictly after the cancelled run was created
	counts (the two overlapped). GitHub run timestamps have whole-second
	precision, so a same-second tie cannot be ordered and sends the re-run: an
	extra run only delays the merge, a skipped one can leave ci/final
	unposted once the run ages out of the window. An older success is what the issue #12275
	forced `unposted`/`infra` dispatch deliberately runs over; blocking that
	run's attempt 2 on it would leave ci/final unposted. A missing or
	unparsable `updated_at` or `created_at` does not count (sends the re-run).
	"""
	own_title = CI_SELF_HOSTED_FINAL_TITLE.fullmatch(run["display_title"])
	own_created = _iso_epoch(run.get("created_at"))
	if own_created is None:
		return False
	for other in runs:
		if not isinstance(other, dict) or other.get("id") == run["id"] or other.get("status") != "completed" \
				or other.get("conclusion") != "success" or other.get("head_sha") != run["head_sha"] \
				or not isinstance(other.get("display_title"), str):
			continue
		other_title = CI_SELF_HOSTED_FINAL_TITLE.fullmatch(other["display_title"])
		if other_title is None or (own_title is not None and other_title.group(1) != own_title.group(1)):
			continue
		other_finished = _iso_epoch(other.get("updated_at"))
		if other_finished is None or other_finished <= own_created:
			continue
		return True
	return False


def _ci_backstop_rerun_blocker(repo: str, run: dict) -> str:
	"""Last check before a re-run, from a fresh per-head listing: "" to send it, else the reason not to.

	The tick's listings cannot prove that no newer run exists: an active status
	whose listing failed or was truncated is left out, and a run can start after
	they were read. Sends one GET per re-run; an unreadable or incomplete
	answer blocks the re-run, and the completed arm retries on the next tick.
	"""
	try:
		result = subprocess.run(
			["gh", "api", "-X", "GET", f"repos/{repo}/actions/workflows/ci.yml/runs",
				"-f", f"head_sha={run['head_sha']}", "-f", "event=workflow_dispatch", "-f", "per_page=100"],
			capture_output=True, text=True, timeout=30, check=False,
		)
		payload = json.loads(result.stdout) if result.returncode == 0 else None
	except (ValueError, OSError, subprocess.TimeoutExpired):
		payload = None
	runs = payload.get("workflow_runs") if isinstance(payload, dict) else None
	# GitHub lists newest first, so a full page still holds every newer run. The
	# run itself must be listed: an answer without it does not cover this head.
	own = next((item for item in runs if isinstance(item, dict) and item.get("id") == run["id"]), None) \
		if isinstance(runs, list) else None
	if own is None:
		return "newer_run_unreadable"
	if own.get("run_attempt") != 1 or own.get("status") != "completed":
		# Another actor re-ran it after the tick's listings were read.
		return "already_rerun"
	if _ci_backstop_newer_run_on_head(run, runs, []):
		return "newer_run_on_head"
	# An older run of the same PR can still be live: two runs dispatched in the
	# same second leave one cancelled and one running, and either can be the
	# one that survives. Attempt 2 would cancel it (PR #12815).
	if _ci_backstop_live_run_of_pr(run, runs):
		return "active_run_on_head"
	# Once that run finishes with success the head is decided: attempt 2 would
	# only hold the merge in_flight for a second full run.
	return "passed_run_on_head" if _ci_backstop_passed_run_of_pr(run, runs) else ""


def ci_self_hosted_backstop(repo: str, active: list, completed: list, now_epoch: int, dry_run: bool,
		threshold_minutes: int, sleep=time.sleep, heads: dict | None = None) -> None:
	if repo != SOURCE_REPO:
		return
	threshold = threshold_minutes * 60
	reads = 0
	active_candidates = [
		run for run in active
		if _ci_backstop_final_run(run) and run.get("status") in ("queued", "in_progress", "pending")
		and (_iso_epoch(run.get("created_at")) or now_epoch) <= now_epoch - threshold
	]
	active_candidates.sort(key=lambda run: _iso_epoch(run.get("created_at")) or 0, reverse=True)
	for run in active_candidates:
		if reads >= CI_SELF_HOSTED_BACKSTOP_MAX_RUNS:
			_ci_backstop_log(run["id"], "skipped", "tick_cap")
			continue
		reads += 1
		run_id = run["id"]
		try:
			jobs = _ci_latest_jobs_any_status(repo, run_id)
		except (ValueError, OSError, subprocess.TimeoutExpired):
			_ci_backstop_log(run_id, "failed", "jobs_unreadable")
			continue
		stuck = [
			job for job in jobs
			if job.get("status") == "queued" and _ci_self_hosted_label(job, run_id) and job.get("run_attempt", 1) == 1
			and (_iso_epoch(job.get("created_at")) or now_epoch) <= now_epoch - threshold
		]
		if not stuck:
			continue
		if any(job.get("status") == "in_progress" and _ci_self_hosted_label(job, run_id) for job in jobs):
			# Droplets are serving this run. A matrix `max-parallel` keeps its last
			# legs queued for as long as the first ones take (over 40 minutes).
			_ci_backstop_log(run_id, "skipped", f"run_busy queued_jobs={len(stuck)}")
			continue
		if dry_run:
			_ci_backstop_log(run_id, "skipped", f"dry_run queued_jobs={len(stuck)}")
			continue
		if not cancel_ci_run(repo, run_id):
			_ci_backstop_log(run_id, "failed", "cancel_refused")
			continue
		completed_now = False
		for _ in range(CI_SELF_HOSTED_BACKSTOP_POLLS):
			sleep(CI_SELF_HOSTED_BACKSTOP_POLL_SECONDS)
			state = _ci_run_state(repo, run_id)
			if isinstance(state, dict) and state.get("status") == "completed":
				completed_now = True
				break
		# Same rule as the completed arm: re-run only the open PR's current
		# head now; without a head map the completed arm decides on a later tick.
		title = CI_SELF_HOSTED_FINAL_TITLE.fullmatch(run["display_title"])
		current_head = heads is not None and title is not None and heads.get(int(title.group(1))) == run.get("head_sha") \
			and not _ci_backstop_newer_run_on_head(run, active, completed)
		if completed_now and current_head and not _ci_backstop_rerun_blocker(repo, run) and rerun_failed_jobs(repo, run_id):
			_ci_backstop_log(run_id, "rerouted", f"queue_timeout queued_jobs={len(stuck)}")
		else:
			# The completed arm below sends the re-run on a later tick.
			_ci_backstop_log(run_id, "rerouted", f"rerun_pending queued_jobs={len(stuck)}")
	for run in completed:
		if not _ci_backstop_final_run(run) or run.get("conclusion") != "cancelled" or run["id"] in _RERUN_SENT_RUN_IDS:
			continue
		created = _iso_epoch(run.get("created_at"))
		if created is None or created < now_epoch - _ci_backstop_recent_seconds(threshold_minutes):
			continue
		if heads is None:
			_ci_backstop_log(run["id"], "skipped", "heads_unavailable")
			continue
		title = CI_SELF_HOSTED_FINAL_TITLE.fullmatch(run["display_title"])
		if title is None or heads.get(int(title.group(1))) != run.get("head_sha"):
			# A superseded head or a closed PR: its re-run would cancel the
			# current head's final CI.
			_ci_backstop_log(run["id"], "skipped", "superseded_head")
			continue
		if _ci_backstop_newer_run_on_head(run, active, completed):
			# A newer final CI on the same head (dispatched after this run was
			# cancelled): this run's attempt 2 would cancel it.
			_ci_backstop_log(run["id"], "skipped", "newer_run_on_head")
			continue
		if reads >= CI_SELF_HOSTED_BACKSTOP_MAX_RUNS:
			_ci_backstop_log(run["id"], "skipped", "tick_cap")
			continue
		reads += 1
		run_id = run["id"]
		try:
			jobs = _ci_latest_jobs_any_status(repo, run_id)
		except (ValueError, OSError, subprocess.TimeoutExpired):
			_ci_backstop_log(run_id, "failed", "jobs_unreadable")
			continue
		# Only a job cancelled while still queued on the droplet label (it ran
		# no step) proves a reroute that never got its re-run.
		unserved = [
			job for job in jobs
			if _ci_self_hosted_label(job, run_id) and job.get("conclusion") == "cancelled"
			and job.get("run_attempt", 1) == 1 and not job.get("steps")
		]
		if not unserved:
			continue
		if dry_run:
			_ci_backstop_log(run_id, "skipped", "dry_run")
			continue
		blocker = _ci_backstop_rerun_blocker(repo, run)
		if blocker:
			_ci_backstop_log(run_id, "skipped", blocker)
			continue
		if rerun_failed_jobs(repo, run_id):
			_ci_backstop_log(run_id, "rerun_sent", "cancelled_unserved")
		else:
			_ci_backstop_log(run_id, "failed", "rerun_refused")


def ci_self_hosted_backstop_main(repo: str, dry_run: bool) -> None:
	"""Run the backstop with process()'s listings, or with its own listings.

	§14: process() already listed the runs and the open-PR heads on a tick
	with an eligible PR; they are reused. Otherwise this lists the active
	statuses and the completed runs (4 GETs), plus the open-PR heads (1
	paginated GET) only when a recent cancelled final CI could need its
	re-run, or a final CI has been active for at least the threshold.
	"""
	if repo != SOURCE_REPO:
		return
	minutes = ci_self_hosted_backstop_minutes(os.environ.get("CI_SELF_HOSTED_BACKSTOP_MINUTES"))
	try:
		now_epoch = int(time.time())
		heads = _CI_BACKSTOP_LISTINGS.get("heads")
		if "active" in _CI_BACKSTOP_LISTINGS:
			active = _CI_BACKSTOP_LISTINGS["active"]
			completed = _CI_BACKSTOP_LISTINGS.get("completed") or []
		else:
			# process() listed nothing (no eligible PR, or its listing failed).
			# A failed or truncated active status (more than 100 runs) skips only
			# that status this tick, so the completed arm still runs.
			active = []
			for status in ACTIVE_STATUSES:
				try:
					# Wedged queued zombie runs are left out, as in process().
					active.extend(run for run in list_runs(repo, status)
						if not _is_wedged_queued(run, now_epoch, "ci_cancelled_rerun"))
				except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
					reason = str(exc) if isinstance(exc, ValueError) else "api_unavailable"
					_ci_backstop_log("-", "failed", f"listing_unavailable status={status} detail={reason}")
			completed = list_runs(repo, "completed")
			heads = None
			# The heads are read when either arm can re-run: a recent cancelled
			# final CI (completed arm), or a final CI active for at least the
			# threshold (the active arm re-runs a current head in the same tick).
			if not dry_run and (any(
				_ci_backstop_final_run(run) and run.get("conclusion") == "cancelled"
				and (_iso_epoch(run.get("created_at")) or 0) >= now_epoch - _ci_backstop_recent_seconds(minutes)
				for run in completed
			) or any(
				_ci_backstop_final_run(run) and run.get("status") in ("queued", "in_progress", "pending")
				and (_iso_epoch(run.get("created_at")) or now_epoch) <= now_epoch - minutes * 60
				for run in active
			)):
				try:
					heads = current_pr_heads(repo)
				except (ValueError, OSError, subprocess.TimeoutExpired):
					heads = None
		ci_self_hosted_backstop(repo, active, completed, now_epoch, dry_run, minutes, heads=heads)
	except (ValueError, OSError, subprocess.TimeoutExpired):
		_ci_backstop_log("-", "failed", "listing_unavailable")


def _percentile(values: list[int], fraction: float) -> int:
	if not values:
		return 0
	ordered = sorted(values)
	index = max(0, min(len(ordered) - 1, int(-(-fraction * len(ordered) // 1)) - 1))
	return ordered[index]


def ci_run_timing_line(run_id: int, attempt: int, event: str, requested: bool, jobs: list[dict],
		run_created: int | None) -> str:
	route = "hosted" if not requested else ("self_hosted" if attempt == 1 else "rerouted")
	waits: list[int] = []
	starts: list[int] = []
	self_hosted_jobs = 0
	lint_started: int | None = None
	counted = 0
	for job in jobs:
		started = _iso_epoch(job.get("started_at"))
		if job.get("name") == CI_AGGREGATE_JOB_NAME:
			lint_started = started
			continue
		if started is None:
			continue
		counted += 1
		labels = job.get("labels")
		if isinstance(labels, list) and any(isinstance(label, str) and label.startswith(CI_SELF_HOSTED_LABEL_PREFIX) for label in labels):
			self_hosted_jobs += 1
		created = _iso_epoch(job.get("created_at"))
		if created is not None:
			waits.append(max(0, started - created))
		starts.append(started)
	first_start = (min(starts) - run_created) if starts and run_created is not None else 0
	wall = (lint_started - run_created) if lint_started is not None and run_created is not None else 0
	return (f"CI_RUN_TIMING run={run_id} attempt={attempt} event={event} route={route} jobs={counted} "
		f"self_hosted_jobs={self_hosted_jobs} queue_wait_p50_s={_percentile(waits, 0.5)} "
		f"queue_wait_p90_s={_percentile(waits, 0.9)} queue_wait_max_s={max(waits) if waits else 0} "
		f"first_job_start_s={max(0, first_start)} wall_s={max(0, wall)}")


def ci_run_timing_cli(argv: list[str]) -> int:
	"""`ci-run-timing --repo R --run-id N --attempt N`: one CI_RUN_TIMING line, always exit 0.

	§14: no step of `lint` reads the run's jobs on the success path
	(`classify-cancelled-run` runs only for cancelled needs), so this makes one
	jobs read plus one run read for the run's created_at.
	"""
	opts: dict[str, str] = {}
	index = 0
	while index + 1 < len(argv):
		opts[argv[index]] = argv[index + 1]
		index += 2
	repo = opts.get("--repo", "")
	run_raw = opts.get("--run-id", "")
	attempt_raw = opts.get("--attempt", "")
	if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo) or not re.fullmatch(r"[1-9][0-9]{0,19}", run_raw) \
			or not re.fullmatch(r"[1-9][0-9]{0,3}", attempt_raw):
		print(f"CI_RUN_TIMING run={run_raw if re.fullmatch(r'[0-9]{1,20}', run_raw) else '-'} outcome=unavailable reason=invalid_input")
		return 0
	run_id, attempt = int(run_raw), int(attempt_raw)
	event = os.environ.get("CI_RUN_TIMING_EVENT", "")
	if not re.fullmatch(r"[a-z_]{1,40}", event):
		event = "unknown"
	requested = os.environ.get("CI_RUN_TIMING_SELF_HOSTED_REQUESTED", "false").strip().lower() == "true"
	try:
		jobs = _ci_latest_jobs_any_status(repo, run_id)
		state = _ci_run_state(repo, run_id)
	except (ValueError, OSError, subprocess.TimeoutExpired):
		print(f"CI_RUN_TIMING run={run_id} outcome=unavailable")
		return 0
	run_created = _iso_epoch(state.get("created_at")) if isinstance(state, dict) else None
	if run_created is None:
		print(f"CI_RUN_TIMING run={run_id} outcome=unavailable")
		return 0
	print(ci_run_timing_line(run_id, attempt, event, requested, jobs, run_created))
	return 0


def main() -> None:
	if sys.argv[1:2] == ["classify-run"]:
		raise SystemExit(classify_run_cli(sys.argv[2:]))
	if sys.argv[1:2] == ["review-runner-lost"]:
		raise SystemExit(review_runner_lost_cli(sys.argv[2:]))
	if sys.argv[1:2] == ["infra-crash-scan"]:
		raise SystemExit(infra_crash_scan_cli(sys.argv[2:]))
	if sys.argv[1:2] == ["classify-cancelled-run"]:
		raise SystemExit(classify_cancelled_run_cli(sys.argv[2:]))
	if sys.argv[1:2] == ["classify-review-runner-lost"]:
		raise SystemExit(classify_review_runner_lost_cli(sys.argv[2:]))
	if sys.argv[1:2] == ["classify-inherited"]:
		raise SystemExit(classify_inherited_cli(sys.argv[2:]))
	if sys.argv[1:2] == ["failing-test-files"]:
		raise SystemExit(failing_test_files_cli(sys.argv[2:]))
	if sys.argv[1:2] == ["classify-delta-own"]:
		raise SystemExit(classify_delta_own_cli(sys.argv[2:]))
	if sys.argv[1:2] == ["classify-delta-foreign"]:
		raise SystemExit(classify_delta_foreign_cli(sys.argv[2:]))
	if sys.argv[1:2] == ["delta-foreign-rerun"]:
		raise SystemExit(delta_foreign_rerun_cli(sys.argv[2:]))
	if sys.argv[1:2] == ["review-dead-pr"]:
		raise SystemExit(review_dead_pr_cli(sys.argv[2:]))
	if sys.argv[1:2] == ["ci-run-timing"]:
		raise SystemExit(ci_run_timing_cli(sys.argv[2:]))
	path = os.environ.get("CI_CANCELLED_PR_SNAPSHOT", "")
	try:
		prs = json.loads(Path(path).read_text(encoding="utf-8"))
		if not isinstance(prs, list):
			raise ValueError("invalid snapshot")
	except (OSError, ValueError):
		decision(None, None, None, "skip", "invalid_snapshot")
		return
	process(
		prs, os.environ.get("REPOSITORY", ""),
		os.environ.get("CI_CANCELLED_AUTO_RERUN_ENABLED", "true").lower() == "true",
		os.environ.get("DRY_RUN", "false").lower() == "true",
		os.environ.get("HEAD_REF_FILTER", ""),
		action_resolution_enabled=action_resolution_rerun_enabled(
			os.environ.get("CI_ACTION_RESOLUTION_RERUN_ENABLED")),
		checkout_fetch_enabled=checkout_fetch_rerun_enabled(
			os.environ.get("CI_CHECKOUT_FETCH_RERUN_ENABLED")),
		abandoned_job_enabled=abandoned_job_rerun_enabled(
			os.environ.get("CI_ABANDONED_JOB_RERUN_ENABLED")),
		budget_timeout_enabled=budget_timeout_rerun_enabled(
			os.environ.get("CI_BUDGET_TIMEOUT_RERUN_ENABLED")),
	)
	# Self-hosted final-CI backstop (issue #11421); never fails the step.
	ci_self_hosted_backstop_main(os.environ.get("REPOSITORY", ""), os.environ.get("DRY_RUN", "false").lower() == "true")


if __name__ == "__main__":
	main()
