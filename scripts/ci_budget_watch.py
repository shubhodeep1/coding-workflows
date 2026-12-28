#!/usr/bin/env python3
"""Early warning for the two CI budgets this repository has hit without notice.

Runs as the `budget-watch` job of `.github/workflows/ci.yml` on pushes to the
default branch, after the test jobs. It checks:

* workflow file size: any `.github/workflows/*.yml` at or above
  CI_BUDGET_WORKFLOW_WARN_BYTES (default 400,000). The first limit such a file
  hits is the 430,000-byte contract-test ceiling (WORKFLOW_TEST_CEILING_BYTES,
  imported by the three size tests); the hard guard in
  tests/test_workflow_file_size_limit.py fails at 480,000 and GitHub stops
  starting runs above 512,000, CLAUDE.md §27 (#10166);
* CI job duration: any job of this CI run whose duration reached
  CI_BUDGET_JOB_WARN_RATIO (default 0.75) of its `timeout-minutes`. The
  duration runs from the job's first started step to its completion, so time
  spent waiting for a runner is not counted, and a job that ran no step (for
  example one cancelled while queued) is not reported (#9559);
* release-gate job duration (#10220): any job of the latest completed
  `.github/workflows/test-and-mark-stable.yml` run whose duration reached the
  same ratio of the `timeout-minutes` in that file, measured the same way.
  Its finding subject is `test-and-mark-stable.yml/<job>` so it cannot share
  a dedup marker with a `ci.yml` job of the same name. Matrix legs
  (`validate-scripts (orchestrate-poll)`) use the base job's timeout. A job
  reported under the bare id of a job that now defines `strategy.matrix` is
  never measured. Unless its conclusion is `skipped` (a post-split matrix job
  skipped at job level by a failed `needs:`, listed under its bare name), it
  comes from a run before the split and is counted as stale (`stale_jobs=N` on
  the `CI_BUDGET_GATE outcome=read` line). A job that succeeded after running
  longer than its `timeout-minutes` in this checkout ran under another revision
  of the gate file (usually stable's), so it is not measured either: it is
  counted in `stale_jobs=N` and logged with a `::notice::` (#11788). Trade-off:
  when a limit is lowered on unchanged work, such a run gives no early warning;
  a cancelled or failed job over the limit is still reported. A gate issue
  links the measured run.

For every finding it prints a `::warning::` and makes sure exactly one open
issue labelled `ai:ci-budget` exists for it (deduplicated by a hidden marker
`<!-- ai:ci-budget:v1 kind=<kind> subject=<subject> -->`). The issue is opened
with CI_BUDGET_ISSUE_TOKEN (a user PAT; default empty falls back to the job
token, which starts no `issues: opened` workflow), so the clarify -> plan ->
implement pipeline picks it up and does the split or rebalance before the
hard limit breaks CI.

Re-file cooldown: `orchestrate-poll` got a new issue three times in one week,
each a few hours after the previous one closed, for a job that sits just over
the warning ratio (15m16s of 20 minutes). When an issue for the same finding
was closed within CI_BUDGET_REFILE_COOLDOWN_DAYS (default 7; 0 turns the
cooldown off), a new one is opened only once the value reaches
CI_BUDGET_REFILE_URGENT_RATIO (default 0.9) of the limit. The `::warning::`
line is printed either way. Workflow-size findings are never held back by the
cooldown: 0.9 of the 480,000-byte guard is above the 430,000-byte test
ceiling, so a held-back size finding would let CI fail first (#10166).

Other matrix leg (#11121): matrix legs share one dedup marker (the base job
name), so the cooldown of a closed issue for `tests-system-python (24)` also
held back `tests-system-python (25)` after a budget fix moved a step onto it.
A matrix-leg issue body therefore carries a second hidden line,
`<!-- ai:ci-budget:job:v1 job=<job> -->`, after the unchanged v1 marker (jobs
without a matrix keep their body byte for byte). A closed issue opened before
this change is read from its `CI job `<job>` in `.github/workflows/` (or
`Release gate job ...`) text. During the cooldown the issue is still opened
when every closed issue in the window for the same marker names a job and
none names the finding's job; the log line is then `CI_BUDGET_ISSUE ...
action=cooldown_bypass reason=other_leg closed_issue=<n> job="<job>"`. A
closed issue whose job cannot be read keeps the cooldown. No extra API call:
the closed-issue listing already read is reused.

Open issue for another leg (#11709): an open issue with the shared marker
no longer hides another leg. `tests-system-python (5)` reached its 30-minute
limit 8 times in 19 hours while the issue for leg 16 was open, and each
finding was logged `action=exists`. The open issue's leg is read as the
cooldown reads it (the job marker directly after the issue's own v1 marker,
else exactly one job in the legacy text). When every open issue with the
marker names a readable job other than the finding's, the log line is
`CI_BUDGET_ISSUE ... action=exists_bypass reason=other_leg open_issue=<n>
job="<job>"` and the cooldown check and create follow as usual. An unreadable
leg, the same leg, a job without a matrix (its job is its base name), or a
finding with no job (workflow size) keeps `action=exists`. At most one new
issue is opened per marker per run (later legs log `action=exists
reason=opened_this_run`), so there is at most one open issue per leg. No
extra API call: the open-issue listing already read is reused. A job
cancelled at its timeout ran its steps, so it is measured and reported like
any other job.

Stale measurement (#11870): a value at or above the urgent ratio skips the
cooldown, so a release gate that started hours before the split merged opened
the issue again right after it closed. An urgent finding is therefore not filed
when an issue for the same marker and the same job was closed as completed
within the cooldown window and more than STALE_MEASUREMENT_GRACE_SECONDS (15
minutes: the issue is closed after its fix merges) after the measured run was
created: that run cannot contain the change. The ai:closed label does not
exclude an issue: issue_pr_status.yml sets it when the PR closed unmerged, but
scripts/unblock_judge.sh and scripts/plan_nothing_to_implement_verify.sh set it
on delivered or already-done closes too. Holding back an unmerged close only
delays the issue until a newer run is measured; skipping a delivered close
would file the duplicate again. A ci.yml run is dated by its
earliest job's created_at, a gate run by its own created_at. The log line is
`CI_BUDGET_ISSUE ... action=stale_measurement closed_issue=<n>
measured_at=<time> run_id=<id|none>`. A newer run measured over the limit is
filed at once, as before.

Workflow-size findings get the same check (#12097: #10499 was re-opened from
a run on a commit older than the fix that closed #10409). Such a finding with
no open issue is dated by the checkout's HEAD committer time (`git show -s
--format=%cI HEAD`, a local read) and matched on its marker alone, with the
same grace and window; it logs the same line with this run's id. When the
commit time cannot be read, the finding is dated by this run's earliest job
created_at instead (#12036, from the jobs list already read); with neither, no
closed listing is read and the issue is filed as before. Size findings stay
outside the cooldown (#10166).

API calls (CLAUDE.md §15): one `actions/runs/{run_id}/jobs` read (skipped when
no run id), one listing of the latest completed `test-and-mark-stable.yml` run
and one `actions/runs/{gate_run_id}/jobs` read for it (skipped when no repo,
when the gate workflow file is absent, or when no completed run exists; a
failed read logs `CI_BUDGET_GATE outcome=read_failed` and skips gate jobs),
one open-issue listing for the label, one label create when a
new finding needs an issue (HTTP 422 when it exists), one listing of the 50
most recently updated closed issues for the label (only when a job-duration
finding has no open issue and the cooldown is on, urgent findings included;
a workflow-size finding reads it only when it has no open issue, the cooldown
is on and the HEAD commit time was readable; still at most one listing per
run), and one create per new finding.
Fail-open: any API error is a warning; the job never fails, and a failed
closed-issue listing opens the issue as before.

Planning figures (#10433): a job-duration issue also lists the slow job's
SLOWEST_STEPS_ROWS slowest steps and the headroom (limit minus duration) of up
to HEADROOM_ROWS other jobs of the same run that have a `timeout-minutes`
(jobs that did not conclude `success` are labelled and listed after the green
ones), measured like the check itself, taken from the jobs list already read (no
extra API call). Names are escaped for markdown tables. Any error leaves the
issue text as it was before.

Runner load (#10927): once a day, in the scheduled run created in the 6 hours
from CI_RUNNER_LOAD_REPORT_HOUR_UTC (default 4, so the 04:30 run), one line

  CI_RUNNER_LOAD window_hours=24 queued=<n|unknown> in_progress=<n|unknown> holders=<n> holder_runs=<n> max_queue_wait_s=<n|none> max_queue_wait_pr=<n|none> outcome=ok|partial|read_failed

gives the repository's queued and in-progress workflow runs at report time
(the API keeps no queue history, so these two are a snapshot) and the longest
runner wait (job `started_at` minus `created_at`, now minus `created_at`
while still queued, or `completed_at` minus `created_at` for a job cancelled
before it started) of the current merge-lease holders' final-CI runs created
in the last 24 hours: `CI [pr:N]...` dispatches of ci.yml, and the push run
on an orchestrator/project-* head whose sha is a holder's lease `head=` (the
integration PR's final CI, see `_pr_ensure_final_ci` in
scripts/pr_checks_lib.sh). A lease record, or a `holder=` line, whose
`expires=` epoch has passed is not a current holder. Above
CI_RUNNER_LOAD_WARN_WAIT_MINUTES (default 60) the line is also a
`::warning::`. CI_RUNNER_LOAD_ENABLED (default true; anything but `true`
turns it off) and any other run log `CI_RUNNER_LOAD outcome=skipped
reason=disabled|not_schedule|not_daily_slot`. API reads, once a day only: two
runs listings (per_page=1, `total_count`), one merge-lease ref listing, one
orchestrator/project-* branch listing (only when a lease ref is on such a
base), at most RUNNER_LOAD_MAX_LEASE_REFS lease commit reads, one ci.yml run
listing and at most RUNNER_LOAD_MAX_HOLDER_RUNS jobs reads: at most 21.
Lease refs are never deleted (a release rewrites the record), so a lease ref
on an orchestrator/project-* base whose branch is gone (the orchestrator's
final merge deletes it) is dropped before the cap, and the rest are read
`main` and other bases first, then integration bases newest project first.
Each read is fail-open (the outcome becomes `partial`, or `read_failed` when
every read failed); a cut at either cap, or a run listing with more runs than
it returned, also makes it `partial`, and no read starts after
RUNNER_LOAD_DEADLINE_SECONDS (each one then counts as failed), so the step,
an in-flight read included, stays well inside the job's 8-minute limit.
Nothing from a lease record but its digit-only PR numbers, `expires=` epochs
and 40-hex `head=` shas is used.

Consumer limits (#11704): with `--consumer-limits` (the second, schedule-only
step of the `budget-watch` job) the checks above are skipped and two limits
that stalled shubhodeep1/tele-funtoken-msg-scoring without warning are
checked instead, for this repository and every entry of
`.github/ai/consumer_repos.json` (read with
`audit_consumer_drift.load_target_repositories`):

* review snapshot size: the default branch tree (one
  `repos/{r}/git/trees/HEAD?recursive=1` read; on HTTP 404 or 422 one
  `repos/{r}` read for `default_branch` and one tree read of that branch) is
  counted with the real `allowed()`, `MAX_FILE`, `MAX_TOTAL` and `MAX_FILES`
  of `scripts/review_untrusted_workspace.py`, imported, never copied
  (symlinks and files over `MAX_FILE` are left out, as the review sandbox's
  REVIEW_SNAPSHOT_SKIP_OVERSIZED=1 does). Kinds `review_snapshot_bytes` and
  `review_snapshot_files` warn at CI_BUDGET_REVIEW_SNAPSHOT_WARN_RATIO
  (default 0.75) of the limit. A truncated tree gives a lower bound: a finding
  when it already reaches the ratio, else `outcome=unknown reason=truncated`
  with a `::warning::`, never `ok`. `.claude/commands` and `.claude/docs`
  files are admitted only through a frozen inventory that a tree cannot
  rebuild, so each one counts when it passes `allowed(path, commands={path})`
  (the module's own inventory rule; an upper bound for those files). Tracked
  `.env.*` templates, admitted only to the review editor's opt-in snapshot
  and never to the reviewers', are not counted;
* AI Validate time (consumers only): the `validate` job (listed as
  `validate / validate`) of the latest CONSUMER_VALIDATE_RUNS completed
  `ai-validate.yml` runs whose run conclusion is not `skipped` (one listing
  of CONSUMER_VALIDATE_LISTED_RUNS runs, one jobs read per measured run),
  measured like the CI jobs above, cancelled and timed-out runs included,
  against `jobs.validate.timeout-minutes` of this checkout's
  `.github/workflows/validate.yml`, at CI_BUDGET_JOB_WARN_RATIO. Kind
  `validate_job_time`. A consumer runs the `validate.yml` of its `@stable`
  pin, whose timeout can differ from this checkout's, so a job stopped at its
  time limit is a finding whatever the ratio: GitHub reports it as
  `cancelled` with the runner's timeout annotation, so each `cancelled`
  validate job under the ratio costs one check-run annotations read, matched
  with `job_cut_off_at_timeout` of scripts/ci_cancelled_rerun.py (a
  `timed_out` conclusion counts too). The finding's `measured_at` is the
  creation time of the newest run at or over the ratio, so the
  stale-measurement guard (matching on the marker alone) keeps runs older
  than the fix from re-filing a closed issue. A finding urgent only because
  a run was stopped at its time limit is dated by the newest such run alone
  (`cut_off_measured_at`): it skips the re-file cooldown only when that run
  was created after the newest matching close, logged `CI_BUDGET_ISSUE ...
  action=cooldown_bypass reason=cut_off_after_close closed_issue=<n>
  measured_at=<time> closed_at=<time>`.

The subject of each finding is the `owner/repo`, so the existing marker,
dedup, label, cooldown and create code opens one `ai:ci-budget` issue per
repository and limit. The check acts only in the daily slot of the runner-load
line (scheduled run, CI_RUNNER_LOAD_REPORT_HOUR_UTC; the run's creation time
comes from one `repos/{repo}/actions/runs/{GITHUB_RUN_ID}` read, or the
current time when that read fails), so at most 8 tree reads
plus 4 run and jobs reads and 3 annotations reads per consumer run once a day. Consumers are read with
CI_BUDGET_CONSUMER_READ_TOKEN (default empty: each consumer logs
`outcome=skipped reason=no_token`; this repository is still read with the job
token). Fail-open: an unreadable repository logs a `::warning::` and
`outcome=unreadable`, and the next one is read; no read starts after
CONSUMER_LIMITS_DEADLINE_SECONDS. Consumer tree paths and job names are never
logged or put into an issue. Log lines:

  CI_BUDGET_CONSUMER repo=<r> limit=review_snapshot|validate_time outcome=ok|finding|unknown|unreadable|no_workflow|skipped [reason=<token>] [value=<n> limit_value=<n>]
  CI_BUDGET_CONSUMER outcome=done repos=<n> read=<n> unreadable=<n> unknown=<n> findings=<n>

tests-system-python legs (#12256). Every run that read its jobs prints, from
that jobs list alone (no API call), one row per leg: the leg's pinned work
(job duration minus the "System-Python test shard" step) and its shard step.
When every matrix leg ran its shard step and finished green it also prints the
whole table in the format of `tests/ci_system_python_leg_load.json`, ready for
a table-only pull request (scripts/ci_system_python_shard.py reads it):

  CI_SYSTEM_PYTHON_LEG_LOAD leg=<n> pinned_seconds=<p> shard_seconds=<s> job_seconds=<j> conclusion=<c>
  CI_SYSTEM_PYTHON_LEG_LOAD_TABLE outcome=complete|incomplete|no_legs missing=<csv|none> not_green=<csv|none>
  {"schema": "ci_system_python_leg_load.v1", ...}   (complete only)

A warning-level tests-system-python leg opens an issue only when the same leg
was also over the warning line in the previous completed full (scheduled) CI
run on main; a leg cut off at its timeout files at once, and a
previous run that cannot be read files as before. Its issue asks for a change
to the leg-load table, not a step move in ci.yml:

  CI_BUDGET_LEG_REPEAT job="<leg>" action=file|held reason=cut_off|repeated|single_run|previous_unreadable [detail=<r>] [previous_run=<id> previous_seconds=<s>]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

LABEL = "ai:ci-budget"
DEFAULT_WORKFLOW_WARN_BYTES = 400_000
HARD_WORKFLOW_GUARD_BYTES = 480_000
# The first size limit a workflow file hits: the contract tests
# tests/test_review_autofix_review_pipeline_contract.py,
# tests/test_implement_step_scripts_contract.py and
# tests/test_test_and_mark_stable_step_scripts_contract.py import this value,
# so the watcher and the tests cannot drift apart. DEFAULT_WORKFLOW_WARN_BYTES
# stays at least 20,000 bytes under it (#10166).
WORKFLOW_TEST_CEILING_BYTES = 430_000
DEFAULT_JOB_WARN_RATIO = 0.75
DEFAULT_REFILE_COOLDOWN_DAYS = 7
DEFAULT_REFILE_URGENT_RATIO = 0.9
# The fix's issue is closed by issue_pr_status.yml after the merge, so a run
# created up to this long before the close may already contain the fix and is
# not held back as a stale measurement (#11870).
STALE_MEASUREMENT_GRACE_SECONDS = 900
# The release gate whose jobs the budget watch also checks (#10220).
GATE_WORKFLOW = "test-and-mark-stable.yml"
# Rows of the planning figures a job-duration issue carries (#10433).
SLOWEST_STEPS_ROWS = 5
HEADROOM_ROWS = 12
# Rows of HEADROOM_ROWS kept for jobs that did not finish green, so a leg
# cancelled at its timeout is not cut by the cap in a run with many green jobs.
NON_GREEN_HEADROOM_ROWS = 4
# Daily runner-load line (#10927).
DEFAULT_RUNNER_LOAD_REPORT_HOUR_UTC = 4
DEFAULT_RUNNER_LOAD_WARN_WAIT_MINUTES = 60
RUNNER_LOAD_WINDOW_HOURS = 24
# Scheduled runs are 6 hours apart, so exactly one is created in this window.
RUNNER_LOAD_SLOT_HOURS = 6
RUNNER_LOAD_MAX_LEASE_REFS = 10
RUNNER_LOAD_MAX_HOLDER_RUNS = 6
# No runner-load read starts after this many seconds (the job has 5 minutes;
# a read already started can still take _gh's 60-second timeout).
RUNNER_LOAD_DEADLINE_SECONDS = 45
# The default MERGE_LEASE_REF_PREFIX of scripts/pr_checks_lib.sh, without `refs/`.
RUNNER_LOAD_LEASE_REF_PREFIX = "merge-lease/"
# Integration bases; the orchestrator deletes the branch when its project merges.
RUNNER_LOAD_INTEGRATION_BRANCH_PREFIX = "orchestrator/project-"
_RUNNER_LOAD_FINAL_CI_TITLE = re.compile(r"^CI \[pr:(\d{1,9})\]")
_RUNNER_LOAD_SHA = re.compile(r"^[0-9a-f]{40}$")
# Consumer limits (#11704).
DEFAULT_REVIEW_SNAPSHOT_WARN_RATIO = 0.75
# tests-system-python leg balance (#12256): the job, its shard step, the
# committed leg-load table scripts/ci_system_python_shard.py reads, the most
# jobs reads one budget-watch run spends looking for the previous full run, and
# how close to its limit a cancelled or timed-out leg must end to count as cut off.
SYSTEM_PYTHON_JOB = "tests-system-python"
SYSTEM_PYTHON_SHARD_STEP = "System-Python test shard"
SYSTEM_PYTHON_LEG_LOAD_TABLE = Path("tests") / "ci_system_python_leg_load.json"
SYSTEM_PYTHON_PREVIOUS_RUN_READS = 3
SYSTEM_PYTHON_CUT_OFF_SLACK_SECONDS = 60
_SYSTEM_PYTHON_LEG_NAME = re.compile(r"^tests-system-python \((\d{1,3})\)$")
CONSUMER_REGISTRY_RELPATH = Path(".github") / "ai" / "consumer_repos.json"
CONSUMER_VALIDATE_WORKFLOW = "ai-validate.yml"
CONSUMER_VALIDATE_RUNS = 3
# Runs listed to find CONSUMER_VALIDATE_RUNS that were not skipped (a weekly
# schedule run with the validate job off completes as `skipped`).
CONSUMER_VALIDATE_LISTED_RUNS = 10
# The consumer wrapper's job `validate` calls the reusable job `validate`.
VALIDATE_JOB_ID = "validate"
# No consumer read starts after this many seconds (the step has 3 minutes;
# a read already started can still take _gh's 60-second timeout).
CONSUMER_LIMITS_DEADLINE_SECONDS = 75
CONSUMER_SNAPSHOT_KINDS = ("review_snapshot_bytes", "review_snapshot_files")
_CONSUMER_CONCLUSIONS = frozenset({"success", "failure", "cancelled", "timed_out", "neutral"})
_CONSUMER_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_CONSUMER_BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]{1,200}$")
_BYTES_PER_MIB = 1024 * 1024


def marker(kind: str, subject: str) -> str:
	return f"<!-- ai:ci-budget:v1 kind={kind} subject={subject} -->"


# Longest job name the job marker carries or a closed issue's job is read as (#11121).
BUDGET_JOB_NAME_MAX_CHARS = 200
# Only the line `issue_body` writes, directly after a v1 marker, is read, so a
# job marker quoted on its own elsewhere in an edited body is ignored;
# `cooldown_other_leg` also anchors the pair at the finding's own v1 marker.
_BUDGET_JOB_MARKER_RE = re.compile(rf"<!-- ai:ci-budget:v1 kind=[^\r\n<>]*? -->\r?\n<!-- ai:ci-budget:job:v1 job=([^\r\n<>`]{{1,{BUDGET_JOB_NAME_MAX_CHARS}}}?) -->")
# The job named in the text every job-duration issue body has carried since
# before the job marker existed (ci.yml and release-gate wording).
_BUDGET_LEGACY_JOB_RE = re.compile(rf"(?:CI job|Release gate job) `([^`\r\n]{{1,{BUDGET_JOB_NAME_MAX_CHARS}}})` in `\.github/workflows/")


def budget_job_marker(job: Any) -> str | None:
	"""The hidden line naming a finding's exact job, or None for an unsafe name (#11121).

	Job names are workflow-author text: a line break, `<`, `>` or a backtick
	could end the HTML comment or forge another marker, so such a name (or an
	empty or over-long one) gets no marker.
	"""
	if not isinstance(job, str) or not job or len(job) > BUDGET_JOB_NAME_MAX_CHARS:
		return None
	if any(ch in job for ch in ("\r", "\n", "<", ">", "`")):
		return None
	return f"<!-- ai:ci-budget:job:v1 job={job} -->"


def _closed_issue_job(body: Any) -> str | None:
	"""The job a ci-budget issue body names: its job marker, else its legacy text, else None."""
	if not isinstance(body, str):
		return None
	match = _BUDGET_JOB_MARKER_RE.search(body) or _BUDGET_LEGACY_JOB_RE.search(body)
	return match.group(1) if match else None


def workflow_size_findings(workflows_dir: Path, warn_bytes: int) -> list[dict[str, Any]]:
	findings = []
	for path in sorted(workflows_dir.glob("*.yml")):
		size = path.stat().st_size
		if size >= warn_bytes:
			findings.append({"kind": "workflow_size", "subject": f".github/workflows/{path.name}", "value": size, "limit": HARD_WORKFLOW_GUARD_BYTES})
	return findings


_ROUTED_TIMEOUT = re.compile(r"\$\{\{ \(.+ && [0-9]{1,3}\) \|\| ([0-9]{1,3}) \}\}")


def hosted_timeout_minutes(value: Any) -> int | None:
	"""A job's `timeout-minutes` on a hosted runner.

	ci.yml's droplet-routed jobs use `${{ (<routed> && <droplet limit>) || <hosted limit> }}`.
	The runs measured here (push and schedule) are never routed.
	"""
	if isinstance(value, str):
		match = _ROUTED_TIMEOUT.fullmatch(value.strip())
		return int(match[1]) if match else None
	return value if isinstance(value, int) else None


def job_timeouts(ci_workflow: Path) -> dict[str, int]:
	"""Job id and display name -> timeout-minutes, for jobs that set one."""
	# Imported here so a missing PyYAML only skips the job-duration check
	# (main() catches the ImportError); the workflow-size check needs no YAML.
	import yaml

	data = yaml.safe_load(ci_workflow.read_text(encoding="utf-8")) or {}
	out: dict[str, int] = {}
	for job_id, job in (data.get("jobs") or {}).items():
		minutes = hosted_timeout_minutes(job.get("timeout-minutes")) if isinstance(job, dict) else None
		if minutes is None and isinstance(job, dict) and isinstance(job.get("timeout-minutes"), str):
			# A reworded routing expression would otherwise drop the job from the watch silently.
			print(f"::warning::budget-watch timeout-unparsed job={job_id}", file=sys.stderr)
		if minutes and minutes > 0:
			out[job_id] = minutes
			name = job.get("name")
			if isinstance(name, str) and name:
				out[name] = minutes
	return out


def _seconds(start: str | None, end: str | None) -> int | None:
	# A non-string value (only possible with malformed API data) would raise
	# AttributeError at `.replace` and stop the duration check for every job.
	if not isinstance(start, str) or not isinstance(end, str) or not start or not end:
		return None
	try:
		a = datetime.fromisoformat(start.replace("Z", "+00:00"))
		b = datetime.fromisoformat(end.replace("Z", "+00:00"))
		return max(0, int((b - a).total_seconds()))
	except (TypeError, ValueError):
		# TypeError: a naive time mixed with an aware one; not checked.
		return None


def _job_run_start(job: dict[str, Any]) -> str | None:
	"""When the job actually started running, excluding the wait for a runner.

	No `steps` list in the response (older data, partial responses): the job's
	own `started_at`, as before. A `steps` list: the earliest non-empty step
	`started_at`. A `steps` list in which no step started: None, because the
	job never ran (#9559: jobs cancelled while queued reported 33m49s of a
	20-minute timeout).
	"""
	steps = job.get("steps")
	if not isinstance(steps, list):
		return job.get("started_at")
	# Only non-empty string times count as a started step, so a malformed
	# (for example numeric) start is not mistaken for one.
	starts = [step.get("started_at") for step in steps if isinstance(step, dict) and isinstance(step.get("started_at"), str) and step.get("started_at")]
	if not starts:
		return None
	# Compare parsed times, not strings, so mixed offsets order correctly. Each
	# start is parsed on its own and an unparsable one is dropped, so one
	# malformed step time cannot move the start later. A naive time is taken as
	# UTC (GitHub emits `Z` times). When no start parses, the first is returned
	# and `_seconds` rejects it, so the duration is not checked.
	_parsed_starts: list[datetime] = []
	for value in starts:
		try:
			when = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
		except ValueError:
			continue
		_parsed_starts.append(when if when.tzinfo else when.replace(tzinfo=timezone.utc))
	if not _parsed_starts:
		return starts[0]
	return min(_parsed_starts).isoformat()


def job_duration_findings(jobs: list[dict[str, Any]], timeouts: dict[str, int], ratio: float, *, workflow: str = "ci.yml") -> list[dict[str, Any]]:
	"""Jobs whose duration reached ratio * timeout. Matrix jobs `name (x)` use the base name's timeout.

	The duration runs from the first started step to the job's completion; jobs
	that ran no step are not reported (they hit no timeout while running).
	For a workflow other than ci.yml the subject is `<workflow>/<base>` and the
	finding carries a `workflow` key; ci.yml findings keep the bare base name so
	existing `ai:ci-budget` markers still deduplicate.
	"""
	findings = []
	# The run's code is picked when it is created; the earliest job created_at
	# is the closest value in this jobs list, since a job behind `needs:` may
	# be created later (#11870).
	earliest_job_created = _earliest_job_created_at(jobs)
	for job in jobs:
		name = str(job.get("name") or "")
		base = name.split(" (", 1)[0]
		minutes = timeouts.get(name) or timeouts.get(base)
		if not minutes:
			continue
		if job.get("conclusion") == "skipped":
			continue
		run_start = _job_run_start(job)
		if run_start is None and isinstance(job.get("steps"), list):
			# Only a finished job is logged: a job still queued (no
			# completed_at) has not run yet rather than "ran no step".
			if job.get("completed_at"):
				# Escape workflow-command data so a name cannot end the command line.
				safe_name = name.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
				print(f"::notice::ci_budget_watch: job {safe_name} ran no step (conclusion={job.get('conclusion')}); duration not checked.")
			continue
		took = _seconds(run_start, job.get("completed_at"))
		if took is None:
			# A finished job whose start or completion time is missing or does
			# not parse is logged rather than skipped silently; a job still
			# running (no completed_at) is not.
			if job.get("completed_at"):
				unmeasured_name = name.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
				print(f"::notice::ci_budget_watch: job {unmeasured_name} has no usable start or completion time (conclusion={job.get('conclusion')}); duration not checked.")
			continue
		if took >= ratio * minutes * 60:
			if workflow == "ci.yml":
				findings.append({"kind": "job_duration", "subject": base, "value": took, "limit": minutes * 60, "job": name})
			else:
				findings.append({"kind": "job_duration", "subject": f"{workflow}/{base}", "value": took, "limit": minutes * 60, "job": name, "workflow": workflow})
			# When the measured code was picked (#11870); the gate reader
			# replaces it with the run's own created_at.
			measured_at = earliest_job_created or job.get("created_at") or run_start
			if isinstance(measured_at, str) and measured_at:
				findings[-1]["measured_at"] = measured_at
	return findings


def _escape_command_data(text: str) -> str:
	"""Escape workflow-command data so API text cannot end a `::` command line."""
	return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _escape_log_quoted_value(text: str) -> str:
	"""Escape a value logged inside `key="..."` so a `"` cannot end the field (#11144).

	`%` is encoded first (by `_escape_command_data`), so a literal `%22` in the
	value becomes `%2522` and the encoding stays reversible.
	"""
	return _escape_command_data(text).replace('"', "%22")


def _md_table_cell(text: Any) -> str:
	"""Make a job or step name safe inside a markdown table cell (#10433).

	Names are workflow-author text that ends up in an issue body the clarify
	and plan prompts read: line breaks and pipes would break the table, `<`
	could forge an `ai:ci-budget` marker, brackets could form links and `@`
	could mention a user.
	"""
	value = str(text)
	for brk in ("\r\n", "\r", "\n", "\t"):
		value = value.replace(brk, " ")
	if len(value) > 120:
		value = value[:117] + "..."
	value = value.replace("\\", "\\\\").replace("|", "\\|").replace("`", "\\`").replace("[", "\\[").replace("]", "\\]")
	value = value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
	return value.replace("@", "&#64;")


def _fmt_duration(seconds: int) -> str:
	return f"{seconds // 60}m{seconds % 60:02d}s"


def _measured_seconds(job: dict[str, Any]) -> int | None:
	"""A job's duration measured like `job_duration_findings`, printing nothing.

	None for a skipped job, a job that ran no step, and missing or unparsable
	times (including a job still running, such as `budget-watch` itself).
	"""
	if job.get("conclusion") == "skipped":
		return None
	run_start = _job_run_start(job)
	if run_start is None:
		return None
	return _seconds(run_start, job.get("completed_at"))


def _slowest_steps(job: dict[str, Any], limit: int = SLOWEST_STEPS_ROWS) -> list[dict[str, Any]]:
	"""The job's longest steps, longest first; ties keep step order."""
	steps = job.get("steps")
	if not isinstance(steps, list):
		return []
	timed: list[tuple[int, int, str]] = []
	for index, step in enumerate(steps):
		if not isinstance(step, dict):
			continue
		took = _seconds(step.get("started_at"), step.get("completed_at"))
		if took is None:
			continue
		timed.append((took, index, str(step.get("name") or "")))
	timed.sort(key=lambda item: (-item[0], item[1]))
	return [{"name": name, "seconds": took} for took, _index, name in timed[:limit]]


def _headroom_rows(jobs: list[Any], timeouts: dict[str, int], reported_name: str, limit: int = HEADROOM_ROWS) -> list[dict[str, Any]]:
	"""Other jobs of the run with a timeout, at most `limit` rows. Matrix legs use the base job's timeout.

	Green (`success`) jobs come first, most headroom first. After them come up
	to NON_GREEN_HEADROOM_ROWS other jobs (more when green rows leave room),
	each labelled with its conclusion. The ones with the least headroom are
	kept, and they are listed most headroom first.
	"""
	rows: list[dict[str, Any]] = []
	for job in jobs:
		if not isinstance(job, dict):
			continue
		name = str(job.get("name") or "")
		if not name or name == reported_name:
			continue
		minutes = timeouts.get(name) or timeouts.get(name.split(" (", 1)[0])
		if not minutes:
			continue
		took = _measured_seconds(job)
		if took is None:
			continue
		row = {"job": name, "seconds": took, "limit": minutes * 60, "headroom": max(0, minutes * 60 - took)}
		# Only a job that finished green was measured over its whole work: a
		# failed or cancelled leg may have stopped early, so its short duration
		# would show as large headroom. It is still listed (a job cancelled at
		# its timeout shows no room), labelled and after every green row, so it
		# never ranks first as the best target (#10433).
		if job.get("conclusion") != "success":
			row["conclusion"] = str(job.get("conclusion") or "unknown")
		rows.append(row)
	rows.sort(key=lambda row: ("conclusion" in row, -row["headroom"], row["job"]))
	green = [row for row in rows if "conclusion" not in row]
	not_green = [row for row in rows if "conclusion" in row]
	# Cutting the sorted list would drop every non-green row once HEADROOM_ROWS
	# green jobs exist (the normal ci.yml case). Keep up to NON_GREEN_HEADROOM_ROWS
	# of them (more when green rows leave room), preferring the least headroom
	# (a leg cancelled at its timeout), still listed after every green row.
	keep = min(len(not_green), limit, max(limit - len(green), NON_GREEN_HEADROOM_ROWS))
	kept_ids = {id(row) for row in sorted(not_green, key=lambda row: (row["headroom"], row["job"]))[:keep]}
	return green[:limit - keep] + [row for row in not_green if id(row) in kept_ids]


def _attach_planning_figures(findings: list[dict[str, Any]], jobs: list[Any], timeouts: dict[str, int]) -> None:
	"""Store the slow job's step timings and the other jobs' headroom on each job-duration finding (#10433).

	Uses only the jobs list already read (no API call). Fail-open: any error
	prints a notice and leaves the findings, and so the issue text, unchanged.
	"""
	try:
		attached: list[tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]] = []
		for finding in findings:
			if finding.get("kind") != "job_duration":
				continue
			reported = str(finding.get("job") or "")
			job = next((j for j in jobs if isinstance(j, dict) and j.get("name") == reported), None)
			steps = _slowest_steps(job) if job is not None else []
			headroom = _headroom_rows(jobs, timeouts, reported)
			attached.append((finding, steps, headroom))
		# Written only after every figure was computed, so an error leaves no
		# finding half-updated.
		for finding, steps, headroom in attached:
			if steps:
				finding["slowest_steps"] = steps
			if headroom:
				finding["headroom"] = headroom
	except Exception as exc:  # noqa: BLE001 - fail-open by contract
		print(f"::notice::ci_budget_watch: could not attach step timings or headroom ({_escape_command_data(str(exc))}); issue text unchanged.")


def _planning_figures_text(finding: dict[str, Any], figures_run: str) -> str:
	"""Markdown tables for the figures `_attach_planning_figures` stored; empty when none."""
	steps = finding.get("slowest_steps") or []
	headroom = finding.get("headroom") or []
	if not steps and not headroom:
		return ""
	parts: list[str] = []
	if steps:
		job = finding.get("job", finding.get("subject", ""))
		lines = [f"Slowest steps of {_md_table_cell(job)} in this run:", "", "| Step | Duration |", "| --- | --- |"]
		lines += [f"| {_md_table_cell(row['name'])} | {_fmt_duration(int(row['seconds']))} |" for row in steps]
		parts.append("\n".join(lines))
	if headroom:
		lines = ["Headroom in this run (other jobs with a `timeout-minutes`, green jobs first, most headroom first):", "", "| Job | Duration | Limit | Headroom |", "| --- | --- | --- | --- |"]
		lines += [
			f"| {_md_table_cell(row['job'])}{' (conclusion: ' + _md_table_cell(row['conclusion']) + ')' if row.get('conclusion') else ''} | "
			f"{_fmt_duration(int(row['seconds']))} | {int(row['limit']) // 60} min | {_fmt_duration(int(row['headroom']))} |"
			for row in headroom
		]
		parts.append("\n".join(lines))
		if any(row.get("conclusion") for row in headroom):
			# Name the green-first order only when a green row is listed.
			order_note = "it is listed after the jobs that finished green." if any(not row.get("conclusion") for row in headroom) else "no listed job finished with `success`."
			parts.append(
				"A job that did not finish with `success` may have stopped early, so its headroom is not reliable; "
				+ order_note
			)
		parts.append(
			"The steps you move must fit inside the target job's headroom with a margin; "
			f"these figures come from one run ({figures_run}) and vary from run to run."
		)
	return "\n\n".join(parts)


def _system_python_leg_index(name: Any) -> int | None:
	"""The leg index of a `tests-system-python (<n>)` job name, else None."""
	match = _SYSTEM_PYTHON_LEG_NAME.match(name) if isinstance(name, str) else None
	return int(match.group(1)) if match else None


def _system_python_shard_seconds(job: dict[str, Any]) -> int | None:
	"""Seconds the leg's shard step ran; None when it was skipped or has no usable times."""
	steps = job.get("steps")
	if not isinstance(steps, list):
		return None
	for step in steps:
		if isinstance(step, dict) and step.get("name") == SYSTEM_PYTHON_SHARD_STEP:
			if step.get("conclusion") == "skipped":
				return None
			return _seconds(step.get("started_at"), step.get("completed_at"))
	return None


def system_python_leg_loads(jobs: Any) -> dict[str, Any]:
	"""Per-leg pinned and shard seconds of tests-system-python from a jobs list (#12256).

	Only legs whose shard step ran and whose job duration is measurable get a
	row; pinned seconds are the job duration minus the shard step. No API call.
	"""
	rows: dict[int, dict[str, Any]] = {}
	for job in jobs if isinstance(jobs, list) else []:
		if not isinstance(job, dict):
			continue
		leg = _system_python_leg_index(job.get("name"))
		if leg is None:
			continue
		shard_seconds = _system_python_shard_seconds(job)
		job_seconds = _measured_seconds(job)
		if shard_seconds is None or job_seconds is None:
			continue
		rows[leg] = {
			"leg": leg,
			"pinned_seconds": max(0, job_seconds - shard_seconds),
			"shard_seconds": shard_seconds,
			"job_seconds": job_seconds,
			"conclusion": str(job.get("conclusion") or "none"),
		}
	return {"rows": rows}


def _system_python_leg_total(ci_path: Path) -> int | None:
	"""The number of entries in tests-system-python's `system-python-shard` matrix, else None."""
	import yaml

	data = yaml.safe_load(ci_path.read_text(encoding="utf-8")) or {}
	job = (data.get("jobs") or {}).get(SYSTEM_PYTHON_JOB)
	strategy = job.get("strategy") if isinstance(job, dict) else None
	matrix = strategy.get("matrix") if isinstance(strategy, dict) else None
	legs = matrix.get("system-python-shard") if isinstance(matrix, dict) else None
	return len(legs) if isinstance(legs, list) and legs else None


def _csv_or_none(values: list[int]) -> str:
	return ",".join(str(value) for value in values) if values else "none"


def report_system_python_leg_load(jobs: Any, root: Path, run_id: Any = "") -> dict[str, Any] | None:
	"""Print the measured tests-system-python leg-load rows and, when complete, the table JSON (#12256).

	Uses only the jobs list already read. Appends a markdown table to
	$GITHUB_STEP_SUMMARY when set. Fail-open: any error prints a notice and
	returns None. Returns {rows, total, missing, not_green, table_json}.
	"""
	try:
		measured = system_python_leg_loads(jobs)
		rows: dict[int, dict[str, Any]] = measured["rows"]
		total = _system_python_leg_total(root / ".github" / "workflows" / "ci.yml")
		if total is None and rows:
			total = max(rows) + 1
		for leg in sorted(rows):
			row = rows[leg]
			print(f"CI_SYSTEM_PYTHON_LEG_LOAD leg={leg} pinned_seconds={row['pinned_seconds']} shard_seconds={row['shard_seconds']} job_seconds={row['job_seconds']} conclusion={_escape_command_data(row['conclusion'])}")
		expected = list(range(total)) if total else []
		missing = [leg for leg in expected if leg not in rows]
		not_green = [leg for leg in expected if leg in rows and rows[leg]["conclusion"] != "success"]
		if not rows:
			outcome = "no_legs"
		elif missing or not_green or any(leg >= len(expected) for leg in rows):
			outcome = "incomplete"
		else:
			outcome = "complete"
		print(f"CI_SYSTEM_PYTHON_LEG_LOAD_TABLE outcome={outcome} missing={_csv_or_none(missing)} not_green={_csv_or_none(not_green)}")
		table_json = None
		if outcome == "complete":
			# Only a plain run number goes into the table text.
			source_run = str(run_id) if str(run_id).isdigit() else "unknown"
			table = {
				"schema": "ci_system_python_leg_load.v1",
				"source": f"Measured by budget-watch (scripts/ci_budget_watch.py) in CI run {source_run} (#12256).",
				"pinned_seconds": [rows[leg]["pinned_seconds"] for leg in expected],
				"shard_seconds_total": sum(rows[leg]["shard_seconds"] for leg in expected),
			}
			table_json = json.dumps(table)
			print(table_json)
		summary_path = os.environ.get("GITHUB_STEP_SUMMARY", "")
		if summary_path and rows:
			lines = ["### tests-system-python leg load (#12256)", "", f"Table: {outcome} (missing: {_csv_or_none(missing)}; not green: {_csv_or_none(not_green)})", "",
				"| Leg | Pinned | Shard | Job | Conclusion |", "| --- | --- | --- | --- | --- |"]
			lines += [f"| {leg} | {rows[leg]['pinned_seconds']}s | {rows[leg]['shard_seconds']}s | {rows[leg]['job_seconds']}s | {_md_table_cell(rows[leg]['conclusion'])} |" for leg in sorted(rows)]
			if table_json:
				lines += ["", "Copy into `tests/ci_system_python_leg_load.json` in a table-only pull request:", "", "```json", table_json, "```"]
			with open(summary_path, "a", encoding="utf-8") as summary:
				summary.write("\n".join(lines) + "\n")
		return {"rows": rows, "total": total, "missing": missing, "not_green": not_green, "table_json": table_json}
	except Exception as exc:  # noqa: BLE001 - fail-open by contract
		print(f"::notice::ci_budget_watch: could not report the tests-system-python leg load ({_escape_command_data(str(exc))}).")
		return None


def _system_python_cut_off(finding: dict[str, Any], jobs: Any) -> bool:
	"""Whether the leg was cut off by its timeout: cancelled or timed out within the slack of its limit (#12256).

	A `failure` near the limit is a test fault, not a timeout, and goes through
	the two-run rule like a green leg.
	"""
	job = next((j for j in jobs if isinstance(j, dict) and j.get("name") == finding.get("job")), None) if isinstance(jobs, list) else None
	if job is None or job.get("conclusion") not in ("cancelled", "timed_out"):
		return False
	return int(finding["value"]) >= int(finding["limit"]) - SYSTEM_PYTHON_CUT_OFF_SLACK_SECONDS


def _previous_full_run_leg_seconds(repo: str, run_id: Any, leg_name: str, limit_seconds: int, cache: dict[str, Any]) -> tuple[int | None, str, int | None]:
	"""This leg's duration in the newest earlier full CI run on main (#12256).

	Returns (seconds, reason, run_id); reason `found`, `list_failed`,
	`jobs_failed` or `no_full_run_in_window`. A full run is a completed
	scheduled run on main, older than this run, in which this leg ran its shard
	step and either finished (success or failure) or was cut off at its limit
	(cancelled or timed out within the slack). Only scheduled runs are listed:
	they always run every tests-system-python leg, while most push runs on main
	are delta runs that skip the legs and would use up the reads on a busy main.
	`cache` is shared by every leg in one budget-watch run.

	§14 audit: the only other run reads here are `actions/runs/{GITHUB_RUN_ID}/jobs`
	(this run) and the release-gate listing (another workflow); neither covers
	an earlier ci.yml run. So one runs listing and at most
	SYSTEM_PYTHON_PREVIOUS_RUN_READS jobs reads are added per budget-watch run,
	only for a warning-level tests-system-python leg that is not cut off and has
	no open issue. The newest older scheduled run normally answers with one
	jobs read; the cap only bounds a run whose leg skipped its shard step.
	"""
	if "runs" not in cache:
		cache["runs"] = None
		cache["jobs"] = {}
		cache["reads"] = 0
		try:
			current = int(str(run_id))
			listing = _gh([f"repos/{repo}/actions/workflows/ci.yml/runs?branch=main&event=schedule&status=completed&per_page=10"]) or {}
			runs = listing.get("workflow_runs") if isinstance(listing, dict) else None
			if not isinstance(runs, list):
				raise ValueError("workflow_runs is not a list")
			ids = [
				run.get("id") for run in runs
				if isinstance(run, dict) and run.get("event") == "schedule"
				and isinstance(run.get("id"), int) and not isinstance(run.get("id"), bool) and run.get("id") < current
			]
			cache["runs"] = sorted(set(ids), reverse=True)
		except Exception as exc:  # noqa: BLE001 - fail-open: file as before
			print(f"::notice::ci_budget_watch: could not list earlier ci.yml runs on main ({_escape_command_data(str(exc))}).")
	if cache["runs"] is None:
		return None, "list_failed", None
	for previous_id in cache["runs"]:
		if previous_id not in cache["jobs"]:
			if cache["reads"] >= SYSTEM_PYTHON_PREVIOUS_RUN_READS:
				break
			cache["reads"] += 1
			try:
				payload = _gh([f"repos/{repo}/actions/runs/{previous_id}/jobs?per_page=100"]) or {}
				previous_jobs = payload.get("jobs") if isinstance(payload, dict) else None
				if not isinstance(previous_jobs, list):
					raise ValueError("jobs is not a list")
				cache["jobs"][previous_id] = previous_jobs
			except Exception as exc:  # noqa: BLE001 - fail-open: file as before
				print(f"::notice::ci_budget_watch: could not read the jobs of ci.yml run {previous_id} ({_escape_command_data(str(exc))}).")
				cache["jobs"][previous_id] = None
		previous_jobs = cache["jobs"][previous_id]
		if previous_jobs is None:
			return None, "jobs_failed", previous_id
		job = next((j for j in previous_jobs if isinstance(j, dict) and j.get("name") == leg_name), None)
		if job is None or _system_python_shard_seconds(job) is None:
			continue
		took = _measured_seconds(job)
		if took is None:
			continue
		finished = job.get("conclusion") in ("success", "failure")
		cut_off = job.get("conclusion") in ("cancelled", "timed_out") and took >= limit_seconds - SYSTEM_PYTHON_CUT_OFF_SLACK_SECONDS
		if finished or cut_off:
			return took, "found", previous_id
	return None, "no_full_run_in_window", None


def _system_python_leg_load_text(finding: dict[str, Any], run_url: str) -> str:
	"""Issue task text for a tests-system-python leg with a measured leg-load row (#12256)."""
	job = finding.get("job", finding["subject"])
	row = finding["leg_load"]
	table_value = row.get("table_value")
	table_text = f"{table_value}s" if isinstance(table_value, int) and not isinstance(table_value, bool) else "unavailable (the committed table is missing or invalid)"
	text = (
		f"CI job `{job}` in `.github/workflows/ci.yml` took {finding['value'] // 60}m{finding['value'] % 60:02d}s of its "
		f"{finding['limit'] // 60}-minute `timeout-minutes`. A job that reaches its timeout is cancelled and turns CI red with no code fault.\n\n"
		f"Rebalance the legs through the leg-load table: change leg {row['leg']}'s `pinned_seconds` entry (and `shard_seconds_total`) in "
		"`tests/ci_system_python_leg_load.json` in a pull request that changes only that table; `scripts/ci_system_python_shard.py` "
		"then gives a leg with more pinned work fewer test functions. Do not move steps between legs, do not edit "
		"`.github/workflows/ci.yml` and do not raise `timeout-minutes`.\n\n"
		f"Measured row: leg {row['leg']}: pinned {row['pinned_seconds']}s, shard {row['shard_seconds']}s, job {row['job_seconds']}s, table value {table_text}."
	)
	repeat = finding.get("leg_repeat")
	if isinstance(repeat, str) and repeat:
		text += f" {repeat}"
	table_json = finding.get("leg_load_table_json")
	if isinstance(table_json, str) and table_json:
		text += "\n\nEvery leg of this run was measured and green; the whole table from this run:\n\n```json\n" + table_json + "\n```"
	# The slowest steps only: the headroom rows serve the step-move advice, which does not apply here.
	steps_text = _planning_figures_text({**finding, "headroom": []}, run_url)
	if steps_text:
		text += "\n\n" + steps_text
	return text


def _attach_system_python_leg_load(finding: dict[str, Any], report: dict[str, Any] | None, root: Path) -> None:
	"""Store the leg's measured row and the committed table value on the finding (#12256).

	Nothing is stored without a measured row, so the issue text stays as before.
	Fail-open: an error prints a notice and leaves the finding unchanged.
	"""
	try:
		leg = _system_python_leg_index(finding.get("job"))
		rows = report.get("rows") if isinstance(report, dict) else None
		if leg is None or not isinstance(rows, dict) or leg not in rows:
			return
		table_value = None
		total = report.get("total")
		if isinstance(total, int) and total > 0:
			table, _reason = _load_sibling_module("ci_system_python_shard").load_table(root / SYSTEM_PYTHON_LEG_LOAD_TABLE, total)
			if table is not None and leg < len(table["pinned_seconds"]):
				table_value = table["pinned_seconds"][leg]
		finding["leg_load"] = {**rows[leg], "table_value": table_value}
		if isinstance(report.get("table_json"), str):
			finding["leg_load_table_json"] = report["table_json"]
	except Exception as exc:  # noqa: BLE001 - fail-open by contract
		print(f"::notice::ci_budget_watch: could not attach the tests-system-python leg load ({_escape_command_data(str(exc))}); issue text unchanged.")


def _matrix_job_keys(workflow_path: Path) -> set[str]:
	"""Job ids and display names of jobs that define `strategy.matrix` (#10220)."""
	import yaml

	data = yaml.safe_load(workflow_path.read_text(encoding="utf-8")) or {}
	keys: set[str] = set()
	for job_id, job in (data.get("jobs") or {}).items():
		strategy = job.get("strategy") if isinstance(job, dict) else None
		if isinstance(strategy, dict) and strategy.get("matrix"):
			keys.add(str(job_id))
			name = job.get("name")
			if isinstance(name, str) and name:
				keys.add(name)
	return keys


def _ran_under_older_limit(job: dict[str, Any], timeouts: dict[str, int]) -> bool:
	"""Whether a job succeeded after running longer than its `timeout-minutes` here.

	GitHub cancels a job at its limit, so such a job ran under another workflow
	revision. A cancelled or failed job is never one: it may have hit the limit.
	"""
	if job.get("conclusion") != "success":
		return False
	name = str(job.get("name") or "")
	minutes = timeouts.get(name) or timeouts.get(name.split(" (", 1)[0])
	took = _seconds(_job_run_start(job), job.get("completed_at"))
	return bool(minutes) and took is not None and took > minutes * 60


def gate_job_findings(repo: str, root: Path, ratio: float) -> list[dict[str, Any]]:
	"""Duration findings for the latest completed release-gate run (#10220).

	Fail-open: a missing workflow file, no completed run or any API/parse error
	returns [] with a `CI_BUDGET_GATE outcome=...` line.
	"""
	gate_path = root / ".github" / "workflows" / GATE_WORKFLOW
	if not gate_path.is_file():
		print("CI_BUDGET_GATE outcome=no_workflow")
		return []
	try:
		# §14 audit: the only other run read here is
		# `actions/runs/{GITHUB_RUN_ID}/jobs`, which covers the current CI run;
		# no existing call returns release-gate jobs, so one runs listing and one
		# jobs read are added per budget-watch run (pushes to main only).
		runs = _gh([f"repos/{repo}/actions/workflows/{GATE_WORKFLOW}/runs?status=completed&per_page=1"]) or {}
		workflow_runs = runs.get("workflow_runs") if isinstance(runs, dict) else None
		if not isinstance(workflow_runs, list) or not workflow_runs or not isinstance(workflow_runs[0], dict):
			print("CI_BUDGET_GATE outcome=no_run")
			return []
		gate_run_id = workflow_runs[0].get("id")
		# Only a plain integer goes into the API path.
		if not isinstance(gate_run_id, int) or isinstance(gate_run_id, bool):
			raise ValueError(f"unexpected run id type {type(gate_run_id).__name__}")
		jobs_payload = _gh([f"repos/{repo}/actions/runs/{gate_run_id}/jobs?per_page=100"]) or {}
		gate_jobs = jobs_payload.get("jobs", []) if isinstance(jobs_payload, dict) else []
		if not isinstance(gate_jobs, list):
			raise ValueError("jobs is not a list")
		gate_jobs = [job for job in gate_jobs if isinstance(job, dict)]
		# A run from before a job became a matrix (for example the serial
		# `validate-scripts` measured on the push that merged #10220) reports
		# the bare job name; measuring it against the split layout would file
		# an issue asking for a split already made, so it is skipped as stale.
		matrix_keys = _matrix_job_keys(gate_path)
		measured_jobs = [job for job in gate_jobs if job.get("name") not in matrix_keys]
		# A post-split matrix job skipped at job level (a failed `needs:`) is
		# also listed under its bare name; it is left out of the measurement
		# but is not a pre-split job, so it is not counted as stale.
		stale_jobs = sum(1 for job in gate_jobs if job.get("name") in matrix_keys and job.get("conclusion") != "skipped")
		gate_job_timeouts = job_timeouts(gate_path)
		# The measured run can use an older gate file (stable's, before a split
		# on main ships): a job that succeeded after longer than its limit in
		# this checkout did not run under that limit, so its issue would ask for
		# a split already made (#11781, #11788: 67m54s of 45, run 51100997092).
		older_limit_jobs = [job for job in measured_jobs if _ran_under_older_limit(job, gate_job_timeouts)]
		measured_jobs = [job for job in measured_jobs if job not in older_limit_jobs]
		stale_jobs += len(older_limit_jobs)
		for older_job in older_limit_jobs:
			older_name = _escape_command_data(str(older_job.get("name") or ""))
			print(f"::notice::ci_budget_watch: job {older_name} succeeded after more than its timeout-minutes here; it ran under another {GATE_WORKFLOW} revision, not measured.")
		found = job_duration_findings(measured_jobs, gate_job_timeouts, ratio, workflow=GATE_WORKFLOW)
		# Only when the gate job data in hand contains steps; otherwise gate
		# issues stay unchanged (#10433). Never raises, so it cannot turn a
		# good read into read_failed.
		if any(isinstance(job.get("steps"), list) and job.get("steps") for job in measured_jobs):
			_attach_planning_figures(found, measured_jobs, gate_job_timeouts)
		gate_run_url = f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/{repo}/actions/runs/{gate_run_id}"
		for gate_finding in found:
			gate_finding["run_id"] = gate_run_id
			gate_finding["run_url"] = gate_run_url
			gate_run_created = workflow_runs[0].get("created_at")
			if isinstance(gate_run_created, str) and gate_run_created:
				gate_finding["measured_at"] = gate_run_created
	except Exception as exc:  # noqa: BLE001 - fail-open by contract
		print(f"::warning::ci_budget_watch: could not read the latest {GATE_WORKFLOW} run ({_escape_command_data(str(exc))}); gate job durations not checked.")
		print("CI_BUDGET_GATE outcome=read_failed")
		return []
	print(f"CI_BUDGET_GATE outcome=read run_id={gate_run_id} jobs={len(gate_jobs)} findings={len(found)} stale_jobs={stale_jobs}")
	return found


def _is_gate_finding(finding: dict[str, Any]) -> bool:
	workflow = finding.get("workflow")
	return isinstance(workflow, str) and bool(workflow) and workflow != "ci.yml"


def issue_title(finding: dict[str, Any]) -> str:
	if finding["kind"] == "workflow_size":
		return f"CI budget: {finding['subject']} is {finding['value']:,} bytes (guard {finding['limit']:,})"
	if finding["kind"] == "review_snapshot_bytes":
		return f"CI budget: review snapshot of {finding['subject']} is {_fmt_mib(finding['value'], 2)} MiB of its {_fmt_mib(finding['limit'])} MiB limit"
	if finding["kind"] == "review_snapshot_files":
		return f"CI budget: review snapshot of {finding['subject']} has {finding['value']:,} of its {finding['limit']:,} files"
	if finding["kind"] == "validate_job_time":
		stopped = " (a run was stopped at its time limit)" if _validate_cut_off(finding) else ""
		return f"CI budget: AI Validate in {finding['subject']} took {_fmt_duration(int(finding['value']))} of its {finding['limit'] // 60}-minute timeout{stopped}"
	if _is_gate_finding(finding):
		job = finding.get("job", finding["subject"])
		return f"CI budget: release gate job {job} ({finding['workflow']}) took {finding['value'] // 60}m{finding['value'] % 60:02d}s of its {finding['limit'] // 60}-minute timeout"
	return f"CI budget: CI job {finding['subject']} took {finding['value'] // 60}m{finding['value'] % 60:02d}s of its {finding['limit'] // 60}-minute timeout"


def _validate_cut_off(finding: dict[str, Any]) -> bool:
	"""Whether a validate-time finding has a run stopped at its time limit (#11704)."""
	return any(isinstance(row, dict) and row.get("cut_off") for row in finding.get("runs") or [])


def _fmt_mib(value: int, decimals: int | None = None) -> str:
	"""Bytes as MiB: fixed decimals, or the shortest form for a limit (64, 256)."""
	mib = int(value) / _BYTES_PER_MIB
	return f"{mib:.{decimals}f}" if decimals is not None else f"{mib:g}"


def _consumer_limit_task(finding: dict[str, Any]) -> str:
	"""Issue text for a consumer-limit finding (#11704). Only the repo name, counts and integer run ids go in."""
	repo = finding["subject"]
	lower = (
		" This is a lower bound: the tree listing was truncated, so the real value is higher."
		if finding.get("lower_bound") else ""
	)
	if finding["kind"] == "review_snapshot_bytes":
		return (
			f"The review snapshot of `{repo}`'s default branch is {_fmt_mib(finding['value'], 2)} MiB ({finding['value']:,} bytes) "
			f"of its {_fmt_mib(finding['limit'])} MiB limit (`MAX_TOTAL` in `scripts/review_untrusted_workspace.py`), counted with "
			f"that module's `allowed()` rules.{lower} Once a pull request takes it over the limit, every review of that repository "
			"fails with `reviewers_failed` (snapshot `reason=size_limit`) until a person looks.\n\n"
			"Reduce what the snapshot admits (large data or generated files the reviewers do not need), or raise the limit "
			"with tests, as PR #11700 did."
		)
	if finding["kind"] == "review_snapshot_files":
		return (
			f"The review snapshot of `{repo}`'s default branch has {finding['value']:,} files of its {finding['limit']:,}-file "
			f"limit (`MAX_FILES` in `scripts/review_untrusted_workspace.py`), counted with that module's `allowed()` rules.{lower} "
			"Once a pull request takes it over the limit, every review of that repository fails with `reviewers_failed` "
			"(snapshot `reason=size_limit`) until a person looks.\n\n"
			"Reduce what the snapshot admits, or raise the limit with tests, as PR #11700 did for the byte limit."
		)
	server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
	run_lines = [
		f"- {server}/{repo}/actions/runs/{row['id']} ({row['conclusion']}{', stopped at its time limit' if row.get('cut_off') else ''}, {_fmt_duration(int(row['seconds']))})"
		for row in finding.get("runs") or []
		if isinstance(row.get("id"), int) and not isinstance(row.get("id"), bool)
	]
	text = (
		f"The `validate` job of AI Validate in `{repo}` took {_fmt_duration(int(finding['value']))} of its "
		f"{finding['limit'] // 60}-minute timeout (`jobs.validate.timeout-minutes` in `.github/workflows/validate.yml`) "
		"in its latest completed runs. A validation that reaches its timeout is cancelled, and the pull request waits "
		"until a person looks.\n\n"
		"Shorten the validation (its tests or setup), as #11628 did. Raise the timeout only with tests and a reason."
	)
	if _validate_cut_off(finding):
		text += (
			"\n\nAt least one run was stopped at its time limit. The consumer runs the `validate.yml` of its `@stable` pin, "
			"whose timeout may be lower than this checkout's, so the real headroom is smaller than these figures suggest."
		)
	if run_lines:
		text += "\n\nMeasured runs:\n" + "\n".join(run_lines)
	return text


def issue_body(finding: dict[str, Any], run_url: str) -> str:
	if finding["kind"] == "workflow_size":
		task = (
			f"`{finding['subject']}` is {finding['value']:,} bytes. Contract tests fail at {WORKFLOW_TEST_CEILING_BYTES:,} bytes "
			"(`tests/test_review_autofix_review_pipeline_contract.py`, `tests/test_implement_step_scripts_contract.py`, "
			"`tests/test_test_and_mark_stable_step_scripts_contract.py`), `tests/test_workflow_file_size_limit.py` fails at "
			f"{HARD_WORKFLOW_GUARD_BYTES:,} bytes and GitHub stops starting runs above 512,000 bytes.\n\n"
			f"Move the largest inline `run:` bodies into `scripts/` until the file is at least 50,000 bytes under the {WORKFLOW_TEST_CEILING_BYTES:,}-byte test ceiling, "
			"following CLAUDE.md §27 and agents.md \"Workflow file size limit\" (for `review_autofix.yml`: "
			"`scripts/review_autofix_step_<slug>.sh`, the resolving wrapper, `REQUIRED_BOOTSTRAP_SCRIPTS`, "
			"`tests/review_autofix_step_scripts.py` and `docs/INVENTORY.md`). Keep every step's `name:`, `id:`, `if:`, `env:` "
			"and `continue-on-error:`, and switch tests that read moved bodies to `expanded_review_autofix_text()`. "
			"Never raise the guard."
		)
	elif finding["kind"] in CONSUMER_SNAPSHOT_KINDS or finding["kind"] == "validate_job_time":
		task = _consumer_limit_task(finding)
	elif _is_gate_finding(finding):
		job = finding.get("job", finding["subject"])
		task = (
			f"Release gate job `{job}` in `.github/workflows/{finding['workflow']}` took {finding['value'] // 60}m{finding['value'] % 60:02d}s "
			f"of its {finding['limit'] // 60}-minute `timeout-minutes` (latest completed run). A gate job that reaches its timeout "
			"is cancelled and fails the release with no code fault.\n\n"
			"Split the job's longest steps into parallel legs (a small matrix, keeping the job id and every step name) or move "
			"them, unchanged, to the gate job with the most headroom. Do not raise `timeout-minutes`."
		)
		if finding.get("run_url"):
			task += f"\n\nMeasured run: {finding['run_url']} (see its step timings)."
		gate_figures = _planning_figures_text(finding, finding.get("run_url") or run_url)
		if gate_figures:
			task += "\n\n" + gate_figures
	elif finding["kind"] == "job_duration" and finding["subject"] == SYSTEM_PYTHON_JOB and isinstance(finding.get("leg_load"), dict):
		task = _system_python_leg_load_text(finding, run_url)
	else:
		job = finding.get("job", finding["subject"])
		task = (
			f"CI job `{job}` in `.github/workflows/ci.yml` took {finding['value'] // 60}m{finding['value'] % 60:02d}s of its "
			f"{finding['limit'] // 60}-minute `timeout-minutes`. A job that reaches its timeout is cancelled and turns CI red with no code fault.\n\n"
			"Move its slowest steps (see the run's step timings) into the CI job with the most headroom, unchanged, keeping job and "
			"step names. Do not raise `timeout-minutes` and do not split tests into new required job names."
		)
		ci_figures = _planning_figures_text(finding, run_url)
		if ci_figures:
			task += "\n\n" + ci_figures
	# A matrix leg's exact job, on its own line after the unchanged v1 marker,
	# so the re-file cooldown can tell legs apart (#11121). Jobs without a
	# matrix leg (`job` equal to its base name) keep their body byte for byte;
	# their job is read from the "CI job `<job>`" text.
	job_line = ""
	if finding["kind"] == "job_duration" and isinstance(finding.get("job"), str) and " (" in finding["job"]:
		leg_marker = budget_job_marker(finding["job"])
		if leg_marker:
			job_line = leg_marker + "\n"
	return (
		f"{marker(finding['kind'], finding['subject'])}\n"
		f"{job_line}"
		"Opened automatically by the `budget-watch` job in `.github/workflows/ci.yml` "
		f"(`scripts/ci_budget_watch.py`) on {run_url}.\n\n{task}\n"
	)


def recently_closed_issue(closed_issues: list[Any], finding: dict[str, Any], *, cooldown_days: int, now: datetime) -> int | None:
	"""Number of the newest issue for this finding closed within the cooldown, else None."""
	if cooldown_days <= 0:
		return None
	wanted = marker(finding["kind"], finding["subject"])
	newest: tuple[datetime, int] | None = None
	for issue in closed_issues:
		if not isinstance(issue, dict) or issue.get("pull_request") is not None or wanted not in str(issue.get("body") or ""):
			continue
		closed_at, number = issue.get("closed_at"), issue.get("number")
		if not isinstance(closed_at, str) or not isinstance(number, int):
			continue
		try:
			when = datetime.fromisoformat(closed_at.replace("Z", "+00:00"))
		except ValueError:
			continue
		when = when if when.tzinfo else when.replace(tzinfo=timezone.utc)
		if (now - when).total_seconds() <= cooldown_days * 86400 and (newest is None or when > newest[0]):
			newest = (when, number)
	return newest[1] if newest else None


def _budget_issue_own_job(body: Any, wanted: str) -> str | None:
	"""The job an issue body names after its own marker `wanted`, else None (#11121, #11709).

	Shared by the closed-issue cooldown and the open-issue check. None for a
	body that is not a string, repeats `wanted`, or does not start with it
	(`issue_body` always writes the marker as the first line). The job marker
	counts only directly after `wanted`; otherwise the legacy text must name
	exactly one job.
	"""
	if not isinstance(body, str) or body.count(wanted) != 1 or not body.startswith(wanted):
		return None
	own_tail = body[body.find(wanted):]
	tail_match = _BUDGET_JOB_MARKER_RE.match(own_tail)
	if tail_match:
		return tail_match.group(1)
	legacy_jobs = {legacy.group(1) for legacy in _BUDGET_LEGACY_JOB_RE.finditer(own_tail)}
	return legacy_jobs.pop() if len(legacy_jobs) == 1 else None


def open_issue_other_leg(open_issues: Any, finding: dict[str, Any]) -> int | None:
	"""Highest open issue number for this marker when every such issue names another job, else None (#11709).

	Mirrors `cooldown_other_leg` for open issues. Every listed item whose body
	contains the finding's marker is looked at, except pull requests (skipped
	as in `cooldown_other_leg`). Any matching item that is not a dict, has
	no int number, has an unreadable job, or names the finding's own job keeps
	`action=exists` (None). A finding with no job (workflow size) is None.
	"""
	job = finding.get("job")
	if not isinstance(job, str) or not job or not isinstance(open_issues, list):
		return None
	wanted = marker(finding["kind"], finding["subject"])
	highest: int | None = None
	for issue in open_issues:
		if wanted not in (str(issue.get("body") or "") if isinstance(issue, dict) else str(issue)):
			continue
		if not isinstance(issue, dict):
			return None
		if issue.get("pull_request") is not None:
			continue
		number = issue.get("number")
		if not isinstance(number, int) or isinstance(number, bool):
			return None
		open_job = _budget_issue_own_job(issue.get("body"), wanted)
		if open_job is None or open_job == job:
			return None
		if highest is None or number > highest:
			highest = number
	return highest


def cooldown_other_leg(closed_issues: list[Any], finding: dict[str, Any], *, cooldown_days: int, now: datetime) -> int | None:
	"""Newest in-cooldown closed issue when all of them name another job, else None (#11121).

	Same filters and window as `recently_closed_issue`. Returns a number only
	when the finding has a job, every in-window issue for its marker names a
	readable job, and none of them is the finding's job; any other case keeps
	the cooldown (None).
	"""
	job = finding.get("job")
	if cooldown_days <= 0 or not isinstance(job, str) or not job:
		return None
	wanted = marker(finding["kind"], finding["subject"])
	newest: tuple[datetime, int] | None = None
	for issue in closed_issues:
		if not isinstance(issue, dict) or issue.get("pull_request") is not None or wanted not in str(issue.get("body") or ""):
			continue
		closed_at, number = issue.get("closed_at"), issue.get("number")
		if not isinstance(closed_at, str) or not isinstance(number, int):
			continue
		try:
			when = datetime.fromisoformat(closed_at.replace("Z", "+00:00"))
		except ValueError:
			continue
		when = when if when.tzinfo else when.replace(tzinfo=timezone.utc)
		if (now - when).total_seconds() > cooldown_days * 86400:
			continue
		# Read from this finding's own marker on, so a marker pair for another
		# finding quoted earlier in an edited body cannot decide the leg. The
		# job marker counts only directly after that marker (`.match` on the
		# tail), so a pair quoted later cannot override the legacy text. An
		# ambiguous edited body keeps the cooldown: one that repeats this
		# finding's marker, does not start with it (`issue_body` always writes
		# it as the first line, so a marker quoted later is not the issue's
		# own), or whose legacy text names more than one job.
		closed_job = _budget_issue_own_job(issue.get("body"), wanted)
		if closed_job is None or closed_job == job:
			return None
		if newest is None or when > newest[0]:
			newest = (when, number)
	return newest[1] if newest else None


def _earliest_job_created_at(jobs: Any) -> str | None:
	"""The earliest parseable job `created_at` text of a jobs list, else None (#11870, #12036).

	The run's code is picked when the run is created; a job behind `needs:` may
	be created later, so the earliest job is the closest value in the list.
	"""
	if not isinstance(jobs, list):
		return None
	return min((j.get("created_at") for j in jobs if isinstance(j, dict) and _utc_time(j.get("created_at")) is not None), key=_utc_time, default=None)


def _utc_time(value: Any) -> datetime | None:
	"""An ISO 8601 text as an aware UTC-comparable datetime, else None."""
	if not isinstance(value, str):
		return None
	try:
		when = datetime.fromisoformat(value.replace("Z", "+00:00"))
	except ValueError:
		return None
	return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


# Variables that pin git to another repository; dropped for the HEAD read (#12097).
_HEAD_COMMIT_PINNING_GIT_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES")


def _head_commit_time(root: Path) -> str | None:
	"""The committer time (ISO 8601) of HEAD in the repository at `root`, else None (#12097).

	A local read, no API call. On a push to main the checkout is the pushed
	commit (squash, merge and rebase merges all stamp the merge time as the
	committer time); on a schedule run it is main's HEAD. Only a repository at
	`root` itself is read: the repo-pinning GIT_* variables are dropped and
	GIT_CEILING_DIRECTORIES stops the search at root's parent. A commit whose
	committer date predates a fix it contains (`--committer-date-is-author-date`)
	is held back once; the next run on a newer commit files. Never raises:
	git missing, a timeout, a non-zero exit or unparsable output give None.
	"""
	try:
		resolved_root = root.resolve()
		git_env = {key: value for key, value in os.environ.items() if key not in _HEAD_COMMIT_PINNING_GIT_ENV}
		git_env["GIT_CEILING_DIRECTORIES"] = str(resolved_root.parent)
		res = subprocess.run(["git", "-C", str(resolved_root), "show", "-s", "--format=%cI", "HEAD"], capture_output=True, text=True, timeout=10, check=False, env=git_env)
	except (OSError, subprocess.SubprocessError, ValueError):
		return None
	if res.returncode != 0:
		return None
	value = (res.stdout or "").strip()
	return value if value and _utc_time(value) is not None else None


def closed_after_measurement(closed_issues: list[Any], finding: dict[str, Any], *, cooldown_days: int, now: datetime) -> int | None:
	"""Newest in-cooldown issue for this marker (and job, for job-duration findings), closed as completed after the measurement (run creation, or HEAD commit time for workflow-size findings), else None (#11870, #12097).

	Such an issue's change is not in the measured run. The close must come more
	than STALE_MEASUREMENT_GRACE_SECONDS after the measurement, because the
	issue is closed after its fix merges. Anything unclear (no measured_at,
	another or unreadable job, a close as not planned) returns None, so the
	finding is filed as before. Labels are not read: `ai:closed` marks both an
	unmerged PR close and delivered or already-done closes.

	A workflow-size finding (#12097) carries no job and its issue no job
	marker, so it matches on the marker alone; `measured_at` is then the
	checkout's HEAD committer time (`_head_commit_time`), or this run's
	earliest job created_at when that cannot be read (#12036).
	"""
	measured = _utc_time(finding.get("measured_at"))
	job = finding.get("job")
	# A consumer validate-time finding (#11704) also carries no job.
	is_size_finding = finding.get("kind") in ("workflow_size", "validate_job_time")
	if cooldown_days <= 0 or measured is None or (not is_size_finding and (not isinstance(job, str) or not job)):
		return None
	wanted = marker(finding["kind"], finding["subject"])
	newest: tuple[datetime, int] | None = None
	for issue in closed_issues:
		if not isinstance(issue, dict) or issue.get("pull_request") is not None or issue.get("state_reason") != "completed":
			continue
		body = str(issue.get("body") or "")
		when, number = _utc_time(issue.get("closed_at")), issue.get("number")
		if when is None or not isinstance(number, int) or body.count(wanted) != 1 or not body.startswith(wanted):
			continue
		if (when - measured).total_seconds() <= STALE_MEASUREMENT_GRACE_SECONDS or (now - when).total_seconds() > cooldown_days * 86400:
			continue
		if not is_size_finding and _closed_issue_job(body) != job:
			continue
		if newest is None or when > newest[0]:
			newest = (when, number)
	return newest[1] if newest else None


def _gh(args: list[str], *, data: dict[str, Any] | None = None, token: str = "") -> Any:
	cmd = ["gh", "api", *args]
	if data is not None:
		cmd += ["--input", "-"]
	env = {**os.environ, "GH_TOKEN": token} if token else None
	res = subprocess.run(cmd, input=json.dumps(data) if data is not None else None, capture_output=True, text=True, timeout=60, env=env)
	if res.returncode != 0:
		raise RuntimeError(res.stderr.strip()[:300])
	return json.loads(res.stdout or "null")


def _parse_utc(value: Any) -> datetime | None:
	if not isinstance(value, str) or not value:
		return None
	try:
		when = datetime.fromisoformat(value.replace("Z", "+00:00"))
	except ValueError:
		return None
	return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _lease_holders(message: Any, now_epoch: int | None = None) -> dict[int, str]:
	"""Holder PR -> head sha ("" when unknown) of a `state=held` merge-lease record.

	The primary's `pr=` / `head=` lines and any `holder=<pr> head=<sha> expires=<epoch>`
	lines (record format: scripts/pr_checks_lib.sh). With `now_epoch`, a holder
	whose own `holder=` line, or (without one) whose record `expires=`, is in the
	past is left out, as the lease reader in pr_checks_lib.sh does.
	"""
	if not isinstance(message, str):
		return {}
	lines = [line.strip() for line in message.splitlines()]
	if "state=held" not in lines:
		return {}

	def field(text: str, key: str, pattern: str) -> str:
		match = re.search(rf"(?:^|\s){key}=({pattern})(?:\s|$)", text)
		return match.group(1) if match else ""

	def live(expires: str) -> bool:
		# Strictly later than now, like pr_checks_lib.sh (`-gt`, awk `>`).
		return now_epoch is None or not expires or int(expires) > now_epoch

	holders: dict[int, str] = {}
	listed: set[int] = set()
	primary, primary_head, record_expires = 0, "", ""
	for line in lines:
		match = re.match(r"^holder=(\d{1,9})(?:\s|$)", line)
		if match and int(match.group(1)) > 0:
			pr = int(match.group(1))
			listed.add(pr)
			if live(field(line, "expires", r"\d{1,12}")):
				holders[pr] = field(line, "head", "[0-9a-f]{40}")
			continue
		match = re.match(r"^pr=(\d{1,9})$", line)
		if match and int(match.group(1)) > 0:
			primary = int(match.group(1))
		elif re.match(r"^head=[0-9a-f]{40}$", line):
			primary_head = line[len("head="):]
		elif re.match(r"^expires=\d{1,12}$", line):
			record_expires = line[len("expires="):]
	# The primary's own `holder=` line, when there is one, decides for it.
	if primary and primary not in listed and live(record_expires):
		holders[primary] = primary_head
	return holders


def _lease_holder_prs(message: Any, now_epoch: int | None = None) -> set[int]:
	"""PR numbers holding a merge-lease record (`state=held`): its `pr=` line and any `holder=` lines."""
	return set(_lease_holders(message, now_epoch))


def _runner_load_lease_order(item: tuple[str, str]) -> tuple[int, int, str]:
	"""Sort key of a (base, sha) lease ref: other bases (`main`) first, then integration bases newest project first."""
	base = item[0]
	match = re.fullmatch(rf"{re.escape(RUNNER_LOAD_INTEGRATION_BRANCH_PREFIX)}(\d{{1,12}})", base)
	if match:
		return (1, -int(match.group(1)), base)
	return (2 if base.startswith(RUNNER_LOAD_INTEGRATION_BRANCH_PREFIX) else 0, 0, base)


def _env_int(name: str, default: int, low: int, high: int) -> int:
	try:
		value = int(os.environ.get(name, default))
	except ValueError:
		return default
	return value if low <= value <= high else default


def runner_load_skip_reason(jobs: Any, now: datetime) -> str | None:
	"""Why this run logs no CI_RUNNER_LOAD line, or None when it reports (#10927)."""
	if os.environ.get("CI_RUNNER_LOAD_ENABLED", "true") != "true":
		return "disabled"
	return _daily_slot_skip_reason(jobs, now)


def _daily_slot_skip_reason(jobs: Any, now: datetime) -> str | None:
	"""`not_schedule` or `not_daily_slot` unless this is the day's scheduled run, else None (#10927, #11704)."""
	if os.environ.get("GITHUB_EVENT_NAME", "") != "schedule":
		return "not_schedule"
	report_hour = _env_int("CI_RUNNER_LOAD_REPORT_HOUR_UTC", DEFAULT_RUNNER_LOAD_REPORT_HOUR_UTC, 0, 23)
	# The run's creation time is the earliest job creation; without the jobs
	# list the current hour stands in for it.
	created = [when for when in (_parse_utc(job.get("created_at")) for job in (jobs or []) if isinstance(job, dict)) if when]
	run_hour = (min(created) if created else now).astimezone(timezone.utc).hour
	if (run_hour - report_hour) % 24 >= RUNNER_LOAD_SLOT_HOURS:
		return "not_daily_slot"
	return None


def runner_load_report(repo: str, jobs: Any, now: datetime | None = None) -> dict[str, Any] | None:
	"""Log the daily CI_RUNNER_LOAD line (#10927); returns its fields, or None when skipped. Never raises."""
	try:
		now = now or datetime.now(timezone.utc)
		reason = runner_load_skip_reason(jobs, now)
		if reason is not None:
			print(f"CI_RUNNER_LOAD outcome=skipped reason={reason}")
			return None
		return _runner_load_collect(repo, now)
	except Exception as exc:  # noqa: BLE001 - fail-open by contract
		print(f"::notice::ci_budget_watch: runner load not reported ({_escape_command_data(str(exc))}).")
		print("CI_RUNNER_LOAD outcome=read_failed")
		return None


def _runner_load_collect(repo: str, now: datetime) -> dict[str, Any]:
	# §14 audit: none of this script's other reads (this run's jobs, the
	# release-gate run, the ai:ci-budget issues) returns the queue counts,
	# the merge-lease records or the holders' final-CI runs, and the jobs
	# read already in main() is this run's only. These reads run once a day.
	reads_ok = 0
	reads_failed = 0
	# A cut at RUNNER_LOAD_MAX_* or a short run listing: the maximum may be low.
	truncated = False
	deadline = time.monotonic() + RUNNER_LOAD_DEADLINE_SECONDS

	def read(path: str) -> Any:
		# Past the deadline a read counts as failed (outcome `partial`).
		if time.monotonic() > deadline:
			raise TimeoutError("runner-load read deadline passed")
		return _gh([path])

	counts: dict[str, int | None] = {}
	for status in ("queued", "in_progress"):
		try:
			listing = read(f"repos/{repo}/actions/runs?status={status}&per_page=1") or {}
			total = listing.get("total_count") if isinstance(listing, dict) else None
			if not isinstance(total, int) or isinstance(total, bool) or total < 0:
				raise ValueError("no total_count")
			counts[status] = total
			reads_ok += 1
		except Exception:  # noqa: BLE001 - fail-open
			counts[status] = None
			reads_failed += 1
	holder_heads: dict[int, str] = {}
	now_epoch = int(now.timestamp())
	try:
		refs = read(f"repos/{repo}/git/matching-refs/{RUNNER_LOAD_LEASE_REF_PREFIX}") or []
		if not isinstance(refs, list):
			raise ValueError("refs is not a list")
		reads_ok += 1
		lease_refs: list[tuple[str, str]] = []
		for ref in refs:
			if not isinstance(ref, dict):
				continue
			sha = (ref.get("object") or {}).get("sha")
			if isinstance(sha, str) and _RUNNER_LOAD_SHA.match(sha):
				lease_refs.append((str(ref.get("ref") or "").removeprefix(f"refs/{RUNNER_LOAD_LEASE_REF_PREFIX}"), sha))
		# Lease refs are never deleted, so the listing grows by one ref per
		# integration branch that ever took a lease. A lease on an integration
		# base whose branch is gone (merged with --delete-branch) cannot be
		# held: one branch listing drops those before the cap. Fail-open: on a
		# failed listing every ref stays, in the same order.
		if any(base.startswith(RUNNER_LOAD_INTEGRATION_BRANCH_PREFIX) for base, _sha in lease_refs):
			try:
				branches = read(f"repos/{repo}/git/matching-refs/heads/{RUNNER_LOAD_INTEGRATION_BRANCH_PREFIX}") or []
				if not isinstance(branches, list):
					raise ValueError("branches is not a list")
				live_bases = {str(branch.get("ref") or "").removeprefix("refs/heads/") for branch in branches if isinstance(branch, dict)}
				reads_ok += 1
				lease_refs = [(base, sha) for base, sha in lease_refs if not base.startswith(RUNNER_LOAD_INTEGRATION_BRANCH_PREFIX) or base in live_bases]
			except Exception:  # noqa: BLE001 - fail-open
				reads_failed += 1
		lease_refs.sort(key=_runner_load_lease_order)
		truncated = truncated or len(lease_refs) > RUNNER_LOAD_MAX_LEASE_REFS
		for _base, sha in lease_refs[:RUNNER_LOAD_MAX_LEASE_REFS]:
			try:
				commit = read(f"repos/{repo}/git/commits/{sha}") or {}
				holder_heads.update(_lease_holders(commit.get("message") if isinstance(commit, dict) else None, now_epoch))
				reads_ok += 1
			except Exception:  # noqa: BLE001 - fail-open
				reads_failed += 1
	except Exception:  # noqa: BLE001 - fail-open
		reads_failed += 1
	holders = set(holder_heads)
	# An integration PR's final CI is the push run on its head (#10927).
	# Highest PR first, so on a shared head sha the lowest PR number wins.
	head_holder = {head: pr for pr, head in sorted(holder_heads.items(), reverse=True) if head}
	holder_runs: list[tuple[int, int]] = []
	if holders:
		since = (now - timedelta(hours=RUNNER_LOAD_WINDOW_HOURS)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
		try:
			# One listing for both kinds of final CI (dispatch and integration push).
			listing = read(f"repos/{repo}/actions/workflows/ci.yml/runs?created=%3E%3D{since}&per_page=100") or {}
			runs = listing.get("workflow_runs") if isinstance(listing, dict) else None
			if not isinstance(runs, list):
				raise ValueError("workflow_runs is not a list")
			reads_ok += 1
			total = listing.get("total_count")
			truncated = truncated or (isinstance(total, int) and not isinstance(total, bool) and total > len(runs))
			matched: list[tuple[datetime, int, int]] = []
			for run in runs:
				if not isinstance(run, dict):
					continue
				run_id = run.get("id")
				if not isinstance(run_id, int) or isinstance(run_id, bool):
					continue
				pr = 0
				match = _RUNNER_LOAD_FINAL_CI_TITLE.match(str(run.get("display_title") or ""))
				if run.get("event") == "workflow_dispatch" and match:
					pr = int(match.group(1))
				elif run.get("event") == "push" and str(run.get("head_branch") or "").startswith("orchestrator/project-"):
					pr = head_holder.get(str(run.get("head_sha") or ""), 0)
				if pr not in holders:
					continue
				matched.append((_parse_utc(run.get("created_at")) or now, run_id, pr))
			matched.sort(key=lambda item: item[0], reverse=True)
			truncated = truncated or len(matched) > RUNNER_LOAD_MAX_HOLDER_RUNS
			holder_runs = [(run_id, pr) for _created, run_id, pr in matched[:RUNNER_LOAD_MAX_HOLDER_RUNS]]
		except Exception:  # noqa: BLE001 - fail-open
			reads_failed += 1
	max_wait: int | None = None
	max_wait_pr: int | None = None
	for run_id, pr in holder_runs:
		try:
			payload = read(f"repos/{repo}/actions/runs/{run_id}/jobs?per_page=100") or {}
			run_jobs = payload.get("jobs") if isinstance(payload, dict) else None
			if not isinstance(run_jobs, list):
				raise ValueError("jobs is not a list")
			reads_ok += 1
		except Exception:  # noqa: BLE001 - fail-open
			reads_failed += 1
			continue
		for job in run_jobs:
			if not isinstance(job, dict) or job.get("conclusion") == "skipped":
				continue
			created = _parse_utc(job.get("created_at"))
			if created is None:
				continue
			started = _parse_utc(job.get("started_at"))
			if job.get("status") in ("queued", "waiting", "pending", "requested"):
				started = now
			elif started is None:
				# Cancelled while queued (ci-final-pr-<n> cancels superseded runs):
				# it waited until it completed, not until now.
				started = _parse_utc(job.get("completed_at")) if job.get("status") == "completed" else now
				if started is None:
					continue
			wait = max(0, int((started - created).total_seconds()))
			if max_wait is None or wait > max_wait:
				max_wait, max_wait_pr = wait, pr
	outcome = "read_failed" if reads_ok == 0 else ("partial" if reads_failed or truncated else "ok")

	def shown(value: int | None, missing: str) -> str:
		return missing if value is None else str(value)

	line = (
		f"CI_RUNNER_LOAD window_hours={RUNNER_LOAD_WINDOW_HOURS} queued={shown(counts.get('queued'), 'unknown')} "
		f"in_progress={shown(counts.get('in_progress'), 'unknown')} holders={len(holders)} holder_runs={len(holder_runs)} "
		f"max_queue_wait_s={shown(max_wait, 'none')} max_queue_wait_pr={shown(max_wait_pr, 'none')} outcome={outcome}"
	)
	print(line)
	warn_minutes = _env_int("CI_RUNNER_LOAD_WARN_WAIT_MINUTES", DEFAULT_RUNNER_LOAD_WARN_WAIT_MINUTES, 1, 10080)
	if max_wait is not None and max_wait > warn_minutes * 60:
		print(f"::warning::{line} (a merge-lease holder's final CI waited over {warn_minutes} minutes for a runner)")
	return {
		"queued": counts.get("queued"), "in_progress": counts.get("in_progress"), "holders": sorted(holders),
		"holder_runs": len(holder_runs), "max_queue_wait_s": max_wait, "max_queue_wait_pr": max_wait_pr, "outcome": outcome,
	}


def _load_sibling_module(name: str) -> Any:
	"""Import a module from this script's directory (scripts/), never copying its rules (#11704)."""
	import importlib

	scripts_dir = str(Path(__file__).resolve().parent)
	if scripts_dir not in sys.path:
		sys.path.insert(0, scripts_dir)
	return importlib.import_module(name)


def _consumer_line(repo: str, limit: str, outcome: str, *, reason: str | None = None, value: Any = None, limit_value: Any = None, extra: str = "") -> None:
	parts = [f"CI_BUDGET_CONSUMER repo={repo} limit={limit} outcome={outcome}"]
	if reason:
		parts.append(f"reason={reason}")
	if value is not None:
		parts.append(f"value={value}")
	if limit_value is not None:
		parts.append(f"limit_value={limit_value}")
	print(" ".join(parts) + extra)


def review_snapshot_measure(entries: Any) -> dict[str, int]:
	"""Bytes and files the review snapshot would hold, from a recursive git tree listing (#11704).

	Mirrors `snapshot()` of scripts/review_untrusted_workspace.py with its own
	`allowed()` and `MAX_FILE`: only blobs with a string path and an integer
	size count; symlinks (mode 120000) and files over MAX_FILE (left out under
	REVIEW_SNAPSHOT_SKIP_OVERSIZED=1, which the review sandbox sets) do not.
	"""
	ruw = _load_sibling_module("review_untrusted_workspace")
	total = 0
	files = 0
	for entry in entries if isinstance(entries, list) else []:
		if not isinstance(entry, dict) or entry.get("type") != "blob" or entry.get("mode") == "120000":
			continue
		path, size = entry.get("path"), entry.get("size")
		if not isinstance(path, str) or not isinstance(size, int) or isinstance(size, bool) or size < 0:
			continue
		# `.claude/commands|docs` files pass when the module's inventory rule
		# admits them (an upper bound: the real inventory needs a twin).
		if size > ruw.MAX_FILE or not ruw.allowed(path, commands={path}):
			continue
		total += size
		files += 1
	return {"bytes": total, "files": files}


def review_snapshot_findings(repo: str, tree_payload: Any, ratio: float) -> tuple[str, list[dict[str, Any]]]:
	"""Outcome and findings for one repository's review snapshot size (#11704). Logs its CI_BUDGET_CONSUMER line."""
	if not isinstance(tree_payload, dict) or not isinstance(tree_payload.get("tree"), list):
		print(f"::warning::ci_budget_watch: the tree listing of {repo} is malformed; review snapshot size unknown.")
		_consumer_line(repo, "review_snapshot", "unknown", reason="malformed")
		return "unknown", []
	try:
		ruw = _load_sibling_module("review_untrusted_workspace")
		counts = review_snapshot_measure(tree_payload["tree"])
		max_total, max_files = int(ruw.MAX_TOTAL), int(ruw.MAX_FILES)
	except Exception as exc:  # noqa: BLE001 - fail-open by contract
		print(f"::warning::ci_budget_watch: could not load the review snapshot rules ({_escape_command_data(str(exc)[:300])}); review snapshot size of {repo} unknown.")
		_consumer_line(repo, "review_snapshot", "unknown", reason="import_failed")
		return "unknown", []
	truncated = tree_payload.get("truncated") is True
	found: list[dict[str, Any]] = []
	for kind, value, limit in (("review_snapshot_bytes", counts["bytes"], max_total), ("review_snapshot_files", counts["files"], max_files)):
		if limit > 0 and value >= ratio * limit:
			snapshot_finding: dict[str, Any] = {"kind": kind, "subject": repo, "repo": repo, "value": value, "limit": limit}
			if truncated:
				snapshot_finding["lower_bound"] = True
			found.append(snapshot_finding)
	outcome = "finding" if found else ("unknown" if truncated else "ok")
	if outcome == "unknown":
		# A truncated listing is a lower bound under the ratio: never reported as fine.
		print(f"::warning::ci_budget_watch: the tree listing of {repo} was truncated; its review snapshot size is at least {counts['bytes']} bytes in {counts['files']} files, under the warning ratio, so unknown.")
	_consumer_line(repo, "review_snapshot", outcome, reason="truncated" if truncated else None, value=counts["bytes"], limit_value=max_total,
		extra=f" files={counts['files']} limit_files={max_files}")
	return outcome, found


def validate_time_findings(repo: str, runs: Any, jobs_by_run: dict[int, Any], limit_seconds: int, ratio: float, cut_off_runs: Any = None) -> tuple[str, list[dict[str, Any]]]:
	"""Outcome and findings for one consumer's AI Validate job time (#11704). Logs its CI_BUDGET_CONSUMER line.

	The `validate` job (name after its last " / ") of the latest
	CONSUMER_VALIDATE_RUNS runs, measured with `_measured_seconds`: cancelled
	and timed-out jobs count (hitting the limit shows up as a cancellation);
	skipped jobs and jobs that ran no step do not. A job stopped at its time
	limit is a finding whatever the ratio: the consumer's `@stable` pin may
	run another timeout than `limit_seconds`. GitHub reports such a job as
	`cancelled` with the runner's timeout annotation; the caller passes those
	run ids in `cut_off_runs` (a `timed_out` conclusion counts too). Such a
	row carries `cut_off: True`. `measured_at` is the newest qualifying run's
	`created_at` (for the stale-measurement guard).
	"""
	cut_off_ids = cut_off_runs if isinstance(cut_off_runs, (set, frozenset)) else set()
	measured: list[dict[str, Any]] = []
	run_created: dict[int, Any] = {}
	for run in (runs if isinstance(runs, list) else [])[:CONSUMER_VALIDATE_RUNS]:
		run_id = run.get("id") if isinstance(run, dict) else None
		if not isinstance(run_id, int) or isinstance(run_id, bool):
			continue
		run_created[run_id] = run.get("created_at")
		run_jobs = jobs_by_run.get(run_id)
		for job in run_jobs if isinstance(run_jobs, list) else []:
			if not isinstance(job, dict) or str(job.get("name") or "").rsplit(" / ", 1)[-1] != VALIDATE_JOB_ID:
				continue
			took = _measured_seconds(job)
			if took is None:
				continue
			conclusion = job.get("conclusion")
			measured_row: dict[str, Any] = {"id": run_id, "conclusion": conclusion if isinstance(conclusion, str) and conclusion in _CONSUMER_CONCLUSIONS else "other", "seconds": took}
			if conclusion == "timed_out" or run_id in cut_off_ids:
				measured_row["cut_off"] = True
			measured.append(measured_row)
	if not measured:
		_consumer_line(repo, "validate_time", "unknown", reason="no_measured_run", limit_value=limit_seconds)
		return "unknown", []
	longest = max(row["seconds"] for row in measured)
	qualifying = [row for row in measured if row["seconds"] >= ratio * limit_seconds or row.get("cut_off")]
	if qualifying:
		_consumer_line(repo, "validate_time", "finding", value=longest, limit_value=limit_seconds)
		validate_finding: dict[str, Any] = {"kind": "validate_job_time", "subject": repo, "repo": repo, "value": longest, "limit": limit_seconds, "runs": measured}
		created_times = [(when, run_created[row["id"]]) for row in qualifying for when in (_utc_time(run_created.get(row["id"])),) if when is not None]
		if created_times:
			validate_finding["measured_at"] = max(created_times)[1]
		# The newest cut-off run alone: a newer run that only reached the warn
		# ratio must not make an older cut-off run look newer than a close.
		cut_off_times = [(when, run_created[row["id"]]) for row in qualifying if row.get("cut_off") for when in (_utc_time(run_created.get(row["id"])),) if when is not None]
		if cut_off_times:
			validate_finding["cut_off_measured_at"] = max(cut_off_times)[1]
		return "finding", [validate_finding]
	_consumer_line(repo, "validate_time", "ok", value=longest, limit_value=limit_seconds)
	return "ok", []


class _ConsumerReadDeadline(Exception):
	"""No consumer-limit read starts after CONSUMER_LIMITS_DEADLINE_SECONDS."""


def _http_status_error(exc: Exception, *codes: str) -> bool:
	text = str(exc)
	return any(f"HTTP {code}" in text for code in codes)


def _consumer_tree(read: Any, repo: str, token: str) -> Any:
	"""The default branch tree: `git/trees/HEAD`, or on HTTP 404/422 the `default_branch` read from `repos/{r}`."""
	try:
		return read(f"repos/{repo}/git/trees/HEAD?recursive=1", token)
	except _ConsumerReadDeadline:
		raise
	except Exception as exc:  # only HTTP 404/422 fall back
		if not _http_status_error(exc, "404", "422"):
			raise
	meta = read(f"repos/{repo}", token)
	branch = meta.get("default_branch") if isinstance(meta, dict) else None
	if not isinstance(branch, str) or not _CONSUMER_BRANCH_RE.match(branch) or ".." in branch:
		raise ValueError("default_branch is missing or unsafe")
	return read(f"repos/{repo}/git/trees/{branch}?recursive=1", token)


def _validate_cut_off_runs(read: Any, repo: str, token: str, jobs_by_run: dict[int, Any], limit_seconds: int, ratio: float) -> set[int]:
	"""Run ids whose `validate` job was stopped at its time limit, below the ratio (#11704).

	GitHub reports a job stopped at `timeout-minutes` as `cancelled` with the
	runner's timeout annotation, so for each `cancelled` validate job under
	the ratio (a job at or over it is a finding anyway) one check-run
	annotations read decides, with `job_cut_off_at_timeout` and its
	STALE_WORKFLOW_TIMEOUT_MESSAGE from scripts/ci_cancelled_rerun.py
	(imported, never copied). At most CONSUMER_VALIDATE_RUNS reads. Fail-open:
	a failed read (or the deadline) leaves that run not cut off.
	"""
	cut_off: set[int] = set()
	candidates: list[tuple[int, dict[str, Any], int]] = []
	for run_id, run_jobs in jobs_by_run.items():
		for job in run_jobs if isinstance(run_jobs, list) else []:
			if not isinstance(job, dict) or job.get("conclusion") != "cancelled" or str(job.get("name") or "").rsplit(" / ", 1)[-1] != VALIDATE_JOB_ID:
				continue
			took = _measured_seconds(job)
			if took is None or took >= ratio * limit_seconds:
				continue
			url_match = re.search(r"/check-runs/([1-9][0-9]{0,19})\Z", str(job.get("check_run_url") or ""))
			if url_match:
				candidates.append((run_id, job, int(url_match.group(1))))
	if not candidates:
		return cut_off
	try:
		rerun_rules = _load_sibling_module("ci_cancelled_rerun")
	except Exception as exc:  # noqa: BLE001 - fail-open: no run counts as cut off
		print(f"::warning::ci_budget_watch: could not load the timeout rule of ci_cancelled_rerun.py ({_escape_command_data(str(exc)[:300])}); cancelled AI Validate runs in {repo} are measured by the ratio only.")
		return cut_off
	for run_id, job, check_run_id in candidates[:CONSUMER_VALIDATE_RUNS]:
		try:
			annotations = read(f"repos/{repo}/check-runs/{check_run_id}/annotations?per_page=100", token)
			# Same completeness rule as failure_annotations() of ci_cancelled_rerun.py:
			# a non-list, a full page or a malformed item is unreadable, not empty.
			if not isinstance(annotations, list) or len(annotations) >= 100 or any(
					not isinstance(item, dict) or not isinstance(item.get("message"), str)
					or not isinstance(item.get("annotation_level"), str) for item in annotations):
				raise ValueError("annotations_unreadable")
			failure_annotations = [item for item in annotations if item["annotation_level"] == "failure"]
			if rerun_rules.job_cut_off_at_timeout(job, failure_annotations):
				cut_off.add(run_id)
		except Exception as exc:  # noqa: BLE001 - fail-open: this run is not counted as cut off
			print(f"::warning::ci_budget_watch: could not read the annotations of a cancelled AI Validate run in {repo} (run={run_id} check_run={check_run_id}: {_escape_command_data(str(exc)[:300])}); measured by the ratio only.")
	return cut_off


def consumer_limit_findings(self_repo: str, root: Path, snapshot_ratio: float, job_ratio: float, now: datetime | None = None) -> list[dict[str, Any]]:
	"""Review snapshot size and AI Validate time findings for this repo and its consumers (#11704). Never raises."""
	try:
		return _consumer_limit_collect(self_repo, root, snapshot_ratio, job_ratio, now or datetime.now(timezone.utc))
	except Exception as exc:  # noqa: BLE001 - fail-open by contract
		print(f"::warning::ci_budget_watch: consumer limits not checked ({_escape_command_data(str(exc)[:300])}).")
		print("CI_BUDGET_CONSUMER outcome=read_failed")
		return []


def _consumer_limit_collect(self_repo: str, root: Path, snapshot_ratio: float, job_ratio: float, now: datetime) -> list[dict[str, Any]]:
	# Started before the slot read, so that read counts toward the same budget
	# and the step stays inside its 3 minutes.
	deadline = time.monotonic() + CONSUMER_LIMITS_DEADLINE_SECONDS
	# The daily slot follows the run's creation time, like the runner-load
	# line: the step starts only after the job's `needs:`, possibly hours later.
	slot_jobs: list[dict[str, Any]] | None = None
	own_run_id = os.environ.get("GITHUB_RUN_ID", "")
	if os.environ.get("GITHUB_EVENT_NAME", "") == "schedule" and own_run_id.isdigit() and _CONSUMER_REPO_RE.match(self_repo or ""):
		try:
			run_meta = _gh([f"repos/{self_repo}/actions/runs/{own_run_id}"])
			run_created_at = run_meta.get("created_at") if isinstance(run_meta, dict) else None
			if _parse_utc(run_created_at) is None:
				raise ValueError("created_at is missing")
			slot_jobs = [{"created_at": run_created_at}]
		except Exception as exc:  # noqa: BLE001 - fail-open: the current hour stands in
			print(f"::warning::ci_budget_watch: could not read this run's creation time ({_escape_command_data(str(exc)[:300])}); the consumer-limit slot uses the current hour.")
	reason = _daily_slot_skip_reason(slot_jobs, now)
	if reason is not None:
		print(f"CI_BUDGET_CONSUMER outcome=skipped reason={reason}")
		return []
	repos: list[tuple[str, bool]] = []
	if _CONSUMER_REPO_RE.match(self_repo or ""):
		repos.append((self_repo, False))
	try:
		consumer_drift = _load_sibling_module("audit_consumer_drift")
		repos += [(repo, True) for repo in consumer_drift.load_target_repositories(root / CONSUMER_REGISTRY_RELPATH) if repo != self_repo]
	except Exception as exc:  # noqa: BLE001 - fail-open: check this repository only
		print(f"::warning::ci_budget_watch: could not read {CONSUMER_REGISTRY_RELPATH} ({_escape_command_data(str(exc)[:300])}); checking this repository only.")
		print("CI_BUDGET_CONSUMER outcome=partial reason=registry_unreadable")
	limit_seconds: int | None = None
	try:
		validate_minutes = job_timeouts(root / ".github" / "workflows" / "validate.yml").get(VALIDATE_JOB_ID)
		limit_seconds = validate_minutes * 60 if validate_minutes else None
	except Exception as exc:  # noqa: BLE001 - logged per consumer as no_timeout
		print(f"::warning::ci_budget_watch: could not read the validate job timeout from validate.yml ({_escape_command_data(str(exc)[:300])}); AI Validate time not checked.")
		limit_seconds = None
	read_token = os.environ.get("CI_BUDGET_CONSUMER_READ_TOKEN", "")

	# §14 audit: no other read of this script returns another repository's
	# tree or AI Validate runs; these reads run once a day (see the docstring).
	def read(path: str, token: str) -> Any:
		if time.monotonic() > deadline:
			raise _ConsumerReadDeadline("consumer-limit read deadline passed")
		return _gh([path], token=token)

	def unreadable(repo: str, limit: str, exc: Exception) -> None:
		if isinstance(exc, _ConsumerReadDeadline):
			print(f"::warning::ci_budget_watch: the consumer-limit read deadline passed before {repo} was read.")
			_consumer_line(repo, limit, "unreadable", reason="deadline")
			return
		print(f"::warning::ci_budget_watch: could not read {repo} ({_escape_command_data(str(exc)[:300])}).")
		_consumer_line(repo, limit, "unreadable")

	findings: list[dict[str, Any]] = []
	read_ok = unreadable_repos = unknown = 0
	for repo, is_consumer in repos:
		if is_consumer and not read_token:
			print(f"CI_BUDGET_CONSUMER repo={repo} outcome=skipped reason=no_token")
			continue
		token = read_token if is_consumer else ""
		repo_failed = False
		try:
			tree = _consumer_tree(read, repo, token)
		except Exception as exc:  # noqa: BLE001 - fail-open: next limit / repository
			unreadable(repo, "review_snapshot", exc)
			repo_failed = True
		else:
			outcome, found = review_snapshot_findings(repo, tree, snapshot_ratio)
			unknown += outcome == "unknown"
			findings += found
		if is_consumer:
			if limit_seconds is None:
				_consumer_line(repo, "validate_time", "unknown", reason="no_timeout")
				unknown += 1
			else:
				listing_read = False
				try:
					listing = read(f"repos/{repo}/actions/workflows/{CONSUMER_VALIDATE_WORKFLOW}/runs?status=completed&per_page={CONSUMER_VALIDATE_LISTED_RUNS}", token)
					listing_read = True
					runs = listing.get("workflow_runs") if isinstance(listing, dict) else None
					if not isinstance(runs, list):
						raise ValueError("workflow_runs is not a list")
					runs = [run for run in runs if not (isinstance(run, dict) and run.get("conclusion") == "skipped")]
					jobs_by_run: dict[int, Any] = {}
					for run in runs[:CONSUMER_VALIDATE_RUNS]:
						run_id = run.get("id") if isinstance(run, dict) else None
						if not isinstance(run_id, int) or isinstance(run_id, bool):
							continue
						payload = read(f"repos/{repo}/actions/runs/{run_id}/jobs?per_page=100", token)
						jobs_by_run[run_id] = payload.get("jobs") if isinstance(payload, dict) else None
					cut_off_runs = _validate_cut_off_runs(read, repo, token, jobs_by_run, limit_seconds, job_ratio)
				except Exception as exc:  # noqa: BLE001 - fail-open: next repository
					if not listing_read and not isinstance(exc, _ConsumerReadDeadline) and _http_status_error(exc, "404"):
						_consumer_line(repo, "validate_time", "no_workflow")
					else:
						unreadable(repo, "validate_time", exc)
						repo_failed = True
				else:
					outcome, found = validate_time_findings(repo, runs, jobs_by_run, limit_seconds, job_ratio, cut_off_runs)
					unknown += outcome == "unknown"
					findings += found
		if repo_failed:
			unreadable_repos += 1
		else:
			read_ok += 1
	print(f"CI_BUDGET_CONSUMER outcome=done repos={len(repos)} read={read_ok} unreadable={unreadable_repos} unknown={unknown} findings={len(findings)}")
	return findings


def main(argv: list[str] | None = None) -> int:
	parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
	parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", ""))
	parser.add_argument("--run-id", default=os.environ.get("GITHUB_RUN_ID", ""))
	parser.add_argument("--root", default=".")
	parser.add_argument("--dry-run", action="store_true", help="print findings only; open no issues")
	parser.add_argument("--consumer-limits", action="store_true", help="check consumer review snapshot size and AI Validate time only (#11704)")
	args = parser.parse_args(argv)
	root = Path(args.root)
	try:
		warn_bytes = int(os.environ.get("CI_BUDGET_WORKFLOW_WARN_BYTES", DEFAULT_WORKFLOW_WARN_BYTES))
	except ValueError:
		warn_bytes = DEFAULT_WORKFLOW_WARN_BYTES
	# A threshold at or above the hard guard would only warn after CI already
	# fails, so it falls back to the default instead of silently disabling the
	# early warning.
	if not 0 < warn_bytes < HARD_WORKFLOW_GUARD_BYTES:
		print(f"::warning::ci_budget_watch: CI_BUDGET_WORKFLOW_WARN_BYTES={warn_bytes} is outside (0, {HARD_WORKFLOW_GUARD_BYTES}); using {DEFAULT_WORKFLOW_WARN_BYTES}.")
		warn_bytes = DEFAULT_WORKFLOW_WARN_BYTES
	if warn_bytes >= WORKFLOW_TEST_CEILING_BYTES:
		# Kept as configured, but named: contract tests fail before this warns (#10166).
		print(f"::warning::ci_budget_watch: CI_BUDGET_WORKFLOW_WARN_BYTES={warn_bytes} is at or above the {WORKFLOW_TEST_CEILING_BYTES:,}-byte test ceiling; the watcher warns only after contract tests fail.")
	try:
		ratio = float(os.environ.get("CI_BUDGET_JOB_WARN_RATIO", DEFAULT_JOB_WARN_RATIO))
	except ValueError:
		ratio = DEFAULT_JOB_WARN_RATIO
	# A ratio of 1 would only warn once the job already hit its timeout.
	if not 0 < ratio < 1:
		ratio = DEFAULT_JOB_WARN_RATIO
	try:
		cooldown_days = int(os.environ.get("CI_BUDGET_REFILE_COOLDOWN_DAYS", DEFAULT_REFILE_COOLDOWN_DAYS))
	except ValueError:
		cooldown_days = DEFAULT_REFILE_COOLDOWN_DAYS
	if not 0 <= cooldown_days <= 90:
		cooldown_days = DEFAULT_REFILE_COOLDOWN_DAYS
	try:
		urgent_ratio = float(os.environ.get("CI_BUDGET_REFILE_URGENT_RATIO", DEFAULT_REFILE_URGENT_RATIO))
	except ValueError:
		urgent_ratio = DEFAULT_REFILE_URGENT_RATIO
	if not 0 < urgent_ratio <= 1:
		urgent_ratio = DEFAULT_REFILE_URGENT_RATIO
	try:
		snapshot_ratio = float(os.environ.get("CI_BUDGET_REVIEW_SNAPSHOT_WARN_RATIO", DEFAULT_REVIEW_SNAPSHOT_WARN_RATIO))
	except ValueError:
		snapshot_ratio = DEFAULT_REVIEW_SNAPSHOT_WARN_RATIO
	# Like CI_BUDGET_JOB_WARN_RATIO: a ratio of 1 would only warn at the limit.
	if not 0 < snapshot_ratio < 1:
		snapshot_ratio = DEFAULT_REVIEW_SNAPSHOT_WARN_RATIO

	# --consumer-limits (#11704) runs only the consumer checks; every check
	# below is skipped, and the issue handling after them is shared.
	findings = [] if args.consumer_limits else workflow_size_findings(root / ".github" / "workflows", warn_bytes)
	jobs = None
	system_python_leg_report: dict[str, Any] | None = None
	if args.repo and args.run_id and not args.consumer_limits:
		try:
			jobs = _gh([f"repos/{args.repo}/actions/runs/{args.run_id}/jobs?per_page=100"]).get("jobs", [])
		except Exception as exc:  # noqa: BLE001 - fail-open by contract
			print(f"::warning::ci_budget_watch: could not read this run's jobs ({_escape_command_data(str(exc))}); job durations not checked.")
		if jobs is not None:
			# Separate from the jobs read so a missing PyYAML or a malformed
			# ci.yml is not reported as an API failure.
			try:
				ci_job_timeouts = job_timeouts(root / ".github" / "workflows" / "ci.yml")
				ci_duration_findings = job_duration_findings(jobs, ci_job_timeouts, ratio)
				# Step timings and other jobs' headroom from the same jobs list (#10433).
				_attach_planning_figures(ci_duration_findings, jobs, ci_job_timeouts)
				findings += ci_duration_findings
			except Exception as exc:  # noqa: BLE001 - fail-open by contract
				print(f"::warning::ci_budget_watch: could not read job timeouts from ci.yml ({_escape_command_data(str(exc))}); job durations not checked.")
			# Measured tests-system-python leg-load rows from the same jobs list (#12256).
			system_python_leg_report = report_system_python_leg_load(jobs, root, args.run_id)
	# Date workflow-size findings by this run's creation (earliest job
	# created_at, from the jobs list already read; no API call) so a run
	# created before the fix that closed the last issue for the file is not
	# filed again (#12036). The filing loop uses it only when the HEAD commit
	# time (#12097) cannot be read. Without a usable jobs list nothing is set.
	size_measured_at = _earliest_job_created_at(jobs)
	if size_measured_at:
		for size_finding in findings:
			if size_finding.get("kind") == "workflow_size":
				size_finding["measured_at"] = size_measured_at
				size_finding["run_id"] = args.run_id
	if args.repo and args.consumer_limits:
		findings += consumer_limit_findings(args.repo, root, snapshot_ratio, ratio)
	elif args.repo:
		# Independent of --run-id: the latest completed release-gate run.
		findings += gate_job_findings(args.repo, root, ratio)
		# Daily runner-load line (#10927); never raises, never opens an issue.
		runner_load_report(args.repo, jobs)

	for f in findings:
		print(f"::warning::CI_BUDGET kind={f['kind']} subject={_escape_command_data(str(f['subject']))} value={f['value']} limit={f['limit']}")
	print(f"CI_BUDGET findings={len(findings)} warn_bytes={warn_bytes} job_ratio={ratio}")
	if not findings or args.dry_run or not args.repo:
		return 0

	run_url = f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/{args.repo}/actions/runs/{args.run_id}"
	try:
		open_issues = _gh([f"repos/{args.repo}/issues?state=open&labels={LABEL}&per_page=100"]) or []
	except Exception as exc:  # noqa: BLE001
		print(f"::warning::ci_budget_watch: could not list open {LABEL} issues ({_escape_command_data(str(exc))}); not opening any.")
		return 0
	existing = "\n".join(str(issue.get("body") or "") for issue in open_issues)
	if any(marker(f["kind"], f["subject"]) not in existing for f in findings):
		# The open-issue listing filters on LABEL, so an issue whose label was
		# dropped would be invisible to the dedup and re-opened on every push.
		# Create the label first; "already exists" (HTTP 422) is the normal case.
		try:
			_gh([f"repos/{args.repo}/labels", "-X", "POST"], data={"name": LABEL, "color": "d93f0b", "description": "CI budget early warning (scripts/ci_budget_watch.py)"})
			print(f"CI_BUDGET_LABEL name={LABEL} action=created")
		except Exception as exc:  # noqa: BLE001 - fail-open; 422 means it exists
			if "already_exists" not in str(exc) and "422" not in str(exc):
				print(f"::warning::ci_budget_watch: could not ensure the {LABEL} label ({_escape_command_data(str(exc))}).")
	# Read at most once, and only when a finding has no open issue.
	closed_issues: list[Any] | None = None
	# Markers an issue was opened for in this run: at most one new issue per
	# marker per run, so a slow runner pushing every leg over budget does not
	# open one issue per leg at once (#11709).
	budget_opened_this_run: set[str] = set()

	def _budget_closed_listing() -> list[Any]:
		"""The closed-issue listing, read at most once per run; [] on failure (fail-open)."""
		nonlocal closed_issues
		if closed_issues is None:
			try:
				closed_issues = _gh([f"repos/{args.repo}/issues?state=closed&labels={LABEL}&sort=updated&direction=desc&per_page=50"]) or []
			except Exception as exc:  # noqa: BLE001 - fail-open: open the issue as before
				print(f"::warning::ci_budget_watch: could not list closed {LABEL} issues ({_escape_command_data(str(exc))}); re-file cooldown not applied, nor the workflow-size stale-measurement check.")
				closed_issues = []
		return closed_issues if isinstance(closed_issues, list) else []

	# HEAD committer time for workflow-size findings, read at most once (#12097);
	# the sentinel keeps a failed read from being retried.
	size_commit_time_unread = object()
	size_commit_time: Any = size_commit_time_unread
	# Earlier full runs read for the tests-system-python two-run rule, shared by every leg (#12256).
	system_python_previous_cache: dict[str, Any] = {}
	for f in findings:
		f_marker = marker(f["kind"], f["subject"])
		if f_marker in budget_opened_this_run:
			print(f"CI_BUDGET_ISSUE kind={f['kind']} subject={_escape_command_data(str(f['subject']))} action=exists reason=opened_this_run")
			continue
		if f_marker in existing:
			# An open issue for another matrix leg of the same job does not
			# hide this leg (#11709); reuses the open-issue listing above.
			open_other_leg = open_issue_other_leg(open_issues, f)
			if open_other_leg is None:
				print(f"CI_BUDGET_ISSUE kind={f['kind']} subject={_escape_command_data(str(f['subject']))} action=exists")
				continue
			print(f"CI_BUDGET_ISSUE kind={f['kind']} subject={_escape_command_data(str(f['subject']))} action=exists_bypass reason=other_leg open_issue={open_other_leg} job=\"{_escape_log_quoted_value(str(f.get('job')))}\"")
		# tests-system-python legs (#12256): a warning-level leg files only when
		# the same leg was over the line in the previous full run on main too;
		# a leg cut off at its timeout files at once, and an unreadable previous
		# run files as before. The issue carries the measured leg-load row.
		if f["kind"] == "job_duration" and f["subject"] == SYSTEM_PYTHON_JOB and not _is_gate_finding(f) and _system_python_leg_index(f.get("job")) is not None:
			leg_job_log = _escape_log_quoted_value(str(f.get("job")))
			if _system_python_cut_off(f, jobs):
				print(f"CI_BUDGET_LEG_REPEAT job=\"{leg_job_log}\" action=file reason=cut_off")
			else:
				previous_seconds, previous_reason, previous_run = _previous_full_run_leg_seconds(args.repo, args.run_id, str(f["job"]), int(f["limit"]), system_python_previous_cache)
				if previous_reason != "found" or previous_seconds is None:
					print(f"CI_BUDGET_LEG_REPEAT job=\"{leg_job_log}\" action=file reason=previous_unreadable detail={previous_reason}")
				elif previous_seconds >= ratio * f["limit"]:
					print(f"CI_BUDGET_LEG_REPEAT job=\"{leg_job_log}\" action=file reason=repeated previous_run={previous_run} previous_seconds={previous_seconds}")
					f["leg_repeat"] = f"The same leg took {_fmt_duration(previous_seconds)} in the previous full CI run on main (run {previous_run})."
				else:
					print(f"CI_BUDGET_LEG_REPEAT job=\"{leg_job_log}\" action=held reason=single_run previous_run={previous_run} previous_seconds={previous_seconds}")
					continue
			_attach_system_python_leg_load(f, system_python_leg_report, root)
		# A workflow-size finding measured on a commit older than the close of
		# the last issue for the same file is not filed (#12097: #10499 was
		# re-opened from a run on a commit before #10409's fix). It stays
		# outside the cooldown (#10166). When the commit time cannot be read,
		# the run's creation time stamped above (#12036) is used instead; with
		# neither, no listing is read and the issue is filed as before. The
		# commit time wins when both exist: it is never later than the run's
		# creation, so it holds back every run the creation time would.
		if f["kind"] == "workflow_size" and cooldown_days > 0:
			if size_commit_time is size_commit_time_unread:
				size_commit_time = _head_commit_time(root)
			if size_commit_time is not None:
				f["measured_at"] = size_commit_time
			if _utc_time(f.get("measured_at")) is not None:
				size_fixed_issue = closed_after_measurement(_budget_closed_listing(), f, cooldown_days=cooldown_days, now=datetime.now(timezone.utc))
				if size_fixed_issue is not None:
					print(f"CI_BUDGET_ISSUE kind={f['kind']} subject={_escape_command_data(str(f['subject']))} action=stale_measurement closed_issue={size_fixed_issue} measured_at={_escape_command_data(str(f['measured_at']))} run_id={_escape_command_data(str(f.get('run_id') or args.run_id or 'none'))}")
					continue
		# Workflow-size findings skip the cooldown: urgent_ratio * 480,000 is
		# above the 430,000-byte test ceiling, so holding one back would let
		# the contract tests fail before a new issue is opened (#10166).
		if f["kind"] != "workflow_size" and cooldown_days > 0:
			cooldown_closed = _budget_closed_listing()
			cooldown_now = datetime.now(timezone.utc)
			# A validate run stopped at its time limit (#11704) is below the warn
			# ratio by construction, so it counts as urgent: it goes through the
			# stale-measurement guard on its `measured_at`, and skips the cooldown
			# only when that run is newer than the newest close (below).
			ratio_urgent = f["value"] >= urgent_ratio * f["limit"]
			cut_off_urgent = not ratio_urgent and f["kind"] == "validate_job_time" and _validate_cut_off(f)
			is_urgent = ratio_urgent or cut_off_urgent
			if is_urgent:
				# Urgent findings skip the cooldown, unless the measured run is
				# older than the change that closed the last issue (#11870).
				# Cut-off-only urgency is dated by the newest cut-off run alone.
				stale_check_finding = {**f, "measured_at": f.get("cut_off_measured_at")} if cut_off_urgent else f
				fixed_issue = closed_after_measurement(cooldown_closed, stale_check_finding, cooldown_days=cooldown_days, now=cooldown_now)
				if fixed_issue is not None:
					print(f"CI_BUDGET_ISSUE kind={f['kind']} subject={_escape_command_data(str(f['subject']))} action=stale_measurement closed_issue={fixed_issue} measured_at={_escape_command_data(str(stale_check_finding['measured_at']))} run_id={_escape_command_data(str(f.get('run_id') or 'none'))}")
					continue
			recent = None if ratio_urgent else recently_closed_issue(cooldown_closed, f, cooldown_days=cooldown_days, now=cooldown_now)
			if recent is not None and cut_off_urgent:
				# Cut-off-only urgency skips the cooldown only when the cut-off run
				# is newer than the newest close; a not-planned close, or one after
				# the run, keeps it, so the same run cannot re-file daily.
				cut_off_measured = _utc_time(f.get("cut_off_measured_at"))
				recent_closed = next((_utc_time(issue.get("closed_at")) for issue in cooldown_closed if isinstance(issue, dict) and issue.get("number") == recent), None)
				if cut_off_measured is not None and recent_closed is not None and recent_closed < cut_off_measured:
					print(f"CI_BUDGET_ISSUE kind={f['kind']} subject={_escape_command_data(str(f['subject']))} action=cooldown_bypass reason=cut_off_after_close closed_issue={recent} measured_at={_escape_command_data(str(f.get('cut_off_measured_at')))} closed_at={recent_closed.isoformat()}")
					recent = None
			if recent is not None:
				# A closed issue for another matrix leg of the same job does not
				# hold this leg back (#11121).
				other_leg_issue = cooldown_other_leg(cooldown_closed, f, cooldown_days=cooldown_days, now=cooldown_now)
				if other_leg_issue is None:
					print(f"CI_BUDGET_ISSUE kind={f['kind']} subject={_escape_command_data(str(f['subject']))} action=cooldown closed_issue={recent} cooldown_days={cooldown_days} urgent_ratio={urgent_ratio}")
					continue
				print(f"CI_BUDGET_ISSUE kind={f['kind']} subject={_escape_command_data(str(f['subject']))} action=cooldown_bypass reason=other_leg closed_issue={other_leg_issue} job=\"{_escape_log_quoted_value(str(f.get('job')))}\"")
		try:
			# GitHub starts no workflow for an issue opened with the job token,
			# so the create uses CI_BUDGET_ISSUE_TOKEN (a user PAT) when set,
			# which lets `issues: opened` route the issue into clarify.
			created = _gh(
				[f"repos/{args.repo}/issues", "-X", "POST"],
				data={"title": issue_title(f), "body": issue_body(f, run_url), "labels": [LABEL]},
				token=os.environ.get("CI_BUDGET_ISSUE_TOKEN", ""),
			)
			print(f"CI_BUDGET_ISSUE kind={f['kind']} subject={_escape_command_data(str(f['subject']))} action=opened number={created.get('number')}")
			# Matrix jobs share a base-name subject, so later findings with the
			# same marker in this run must see the issue just opened.
			existing += "\n" + marker(f["kind"], f["subject"])
			budget_opened_this_run.add(f_marker)
		except Exception as exc:  # noqa: BLE001
			print(f"::warning::ci_budget_watch: could not open the {f['kind']} issue for {_escape_command_data(str(f['subject']))} ({_escape_command_data(str(exc))}).")
	return 0


if __name__ == "__main__":
	sys.exit(main())
