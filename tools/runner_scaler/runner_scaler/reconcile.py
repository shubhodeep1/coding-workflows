"""Level-triggered reconcile: droplets follow queued `do-runner` jobs (plan goals G3–G7).

Each pass recomputes everything from the current state instead of reacting to
single events:

* demand: the queued `do-runner` job ids per repository. Webhooks keep it
  current between passes; a full scan of queued and in-progress runs replaces
  it every RUNNER_SCALER_FULL_SCAN_SECONDS, so a missed or undelivered webhook
  heals itself.
* supply: the repository's droplets that are still booting plus its runners
  that are online and idle. A droplet is booting from its creation until its
  runner is first seen online (or picks up a job); GitHub lists a just-in-time
  runner as `offline` from the moment it is generated, so a listed-but-offline
  runner that never came online is still booting, not registered.
* the pass creates min(demand - supply, cap - live droplets) droplets (none
  while the circuit breaker is open), and destroys droplets whose job
  completed, that powered off, that never came online, that stayed idle with
  no demand, or that outlived RUNNER_SCALER_MAX_LIFETIME_MINUTES.

Size labels (RUNNER_SCALER_SIZE_LABELS): each extra label is its own pool per
repository, keyed `<repo>#<label>` (the `label` pool keeps the plain repository
key), with its own demand and supply and droplets of its own size, tagged
`gh-runner-label-<label>`; the caps count every pool, and the warm pool serves
only `label`.

Because the pass compares state, a duplicate, replayed or reordered webhook,
a restart, or an API error in one pass can only delay a droplet, never add an
extra one. API calls per pass (CLAUDE.md §15): 1 DigitalOcean list, 1 runners
list per allowlisted repository (up to 3 pages), and, on full-scan passes only,
2 run lists plus at most RUNNER_SCALER_SCAN_MAX_RUNS jobs reads per status per
repository; plus at most PENDING_RERUNS_PER_PASS re-run attempts, each pending
job at most once per PENDING_RERUN_RETRY_SECONDS (a rerouted CI run at most once
per CI_REROUTE_RETRY_SECONDS).

Self-hosted final CI (issue #11421, owner decision Q152 A). With
RUNNER_SCALER_CI_REPO set, the scaler also serves coding-workflows' per-run
`do-runner-ci-<run id>` labels. Before any droplet, a run is validated once
(one get_run and one get_pull, cached for the run's life): ci.yml, a
workflow_dispatch final-CI run (`CI [pr:<n>]`) at attempt 1 whose label names
the run itself, of an open same-repository PR whose head branch is the run's.
A run is admitted the first time it is seen only while the breaker is closed,
the droplet list succeeded and the CI cap has room for CI_RUN_RESERVED_JOBS
(its later waves) beyond what the other admitted runs reserve;
otherwise, or when a job of an admitted run waits
RUNNER_SCALER_CI_QUEUE_FALLBACK_MINUTES with no droplet booting for its run,
the run is rerouted: cancelled, then (once completed) its failed jobs re-run,
which ci.yml sends to GitHub-hosted runners (attempt 2), but only while the
run is still attempt 1, cancelled, and its head is the open PR's head. The re-run is retried
like a lost-runner re-run, for at most CI_REROUTE_MAX_SECONDS. A CI run's
droplets are named `do-runner-ci-<run id>-<hex>`, use
RUNNER_SCALER_CI_DROPLET_SIZE and the `ci` boot profile, and count against
both RUNNER_SCALER_MAX_DROPLETS and the CI cap; CI demand never raises the
consumer queue alerts. All CI state is in memory: a restart re-validates runs
and recomputes timeouts from job created_at, and loses partial
ci_run_summary sums.

CI boot isolation (issue #11568). A CI droplet's boot outcome never feeds the
shared circuit breaker, in either direction, so a CI-only image gap cannot
stop consumer droplets. A CI boot failure reroutes its run at once, unless
another droplet of that run has booted; a
`ci_parity_*` boot report reroutes it as soon as the report arrives, so no
replacement droplet is created for its other queued jobs. After
RUNNER_SCALER_CI_BOOT_FAILURE_LIMIT CI boot failures in a row, new CI runs are
rerouted at admission (`ci_boot_failing`) for RUNNER_SCALER_CI_BOOT_PAUSE_MINUTES
and `ci_boot_paused` is alerted once; an admitted run creates no replacement
droplet during the pause. After the pause one run is admitted as a
trial, and any CI boot success resets the count. A restart resets it too.
"""

from __future__ import annotations

import errno
import hashlib
import hmac
import ipaddress
import re
import secrets
import socket
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable

from . import rerun
from .api import ApiError, RateLimited
from .breaker import CLOSED, HALF_OPEN, CircuitBreaker
from .config import Config, repo_slug
from .log import LogFn, log as default_log

DROPLET_TAG = "gh-runner"
REPO_TAG_PREFIX = "gh-runner-repo-"
# A droplet for a RUNNER_SCALER_SIZE_LABELS label carries this tag plus the label.
LABEL_TAG_PREFIX = "gh-runner-label-"
JIT_PLACEHOLDER = "__RUNNER_JIT_CONFIG__"
JIT_RE = re.compile(r"^[A-Za-z0-9+/=]{100,60000}$")
# The droplet posts why it powered off (failed self-check, or the runner process
# exited) to POST <public URL>/boot-report before it shuts down, so a boot
# failure has a reason even though the droplet, and its console, are destroyed.
# Each droplet gets its own token, HMAC-SHA256(webhook secret, "boot-report:" +
# droplet name): it can only report for itself and holds no scaler credential.
BOOT_REPORT_URL_PLACEHOLDER = "__BOOT_REPORT_URL__"
BOOT_REPORT_TOKEN_PLACEHOLDER = "__BOOT_REPORT_TOKEN__"
BOOT_REPORT_PATH = "/boot-report"
BOOT_REPORT_URL_RE = re.compile(r"^https://[A-Za-z0-9.-]{1,253}(?::[0-9]{1,5})?/boot-report$")
BOOT_REPORT_TOKEN_RE = re.compile(r"^[0-9a-f]{64}$")
BOOT_REPORT_RESULTS = ("boot_failed", "runner_exited")
BOOT_REPORT_REASON_RE = re.compile(r"^[a-z0-9_]{1,64}$")
JOB_LOG_TAIL_CHARS = 4000
# Issue #11969: a droplet that never registers and sends no boot report gets one
# TCP connect to its public IPv4 address before it is destroyed, so its boot line
# says whether it had a network (reachable=). Port 22 is sshd on the stock image;
# runner-boot.sh sets up no firewall on the guest. But the deployed cloud firewall
# `gh-runner-no-inbound` (tag `gh-runner`, DROPLET_TAG) has no inbound rules and
# drops the SYN, so under it every probe times out as `no` whatever the droplet's
# state. That is why RUNNER_SCALER_BOOT_PROBE_ENABLED defaults to false: turn it
# on only after an inbound TCP 22 rule for the scaler's egress address is added.
# Even then `no` is evidence, not proof, of a dead network; only `yes` or
# `refused` proves the network is up.
BOOT_PROBE_PORT = 22
# Probes per reconcile pass, so a mass failure holds a pass up by at most
# BOOT_PROBE_MAX_PER_PASS x RUNNER_SCALER_BOOT_PROBE_TIMEOUT_SECONDS.
BOOT_PROBE_MAX_PER_PASS = 5
BOOT_PROBE_RESULTS = ("yes", "refused", "no", "unreachable", "error")
JOB_RESOURCE_KEYS = ("job", "secs", "samples", "mem_start_mb", "mem_peak_mb", "cpu_avg_cores", "cpu_p95_cores", "nproc", "disk_used_gb", "mem_total_mb", "oom_kills", "steal_pct", "swapped_out_mb", "cpu")
# A ci.yml job id, as the job name runner-boot.sh reports starts (a matrix
# job's " (N)" suffix becomes "__N_"); only such a name enters the 8 GB list.
CI_JOB_ID_RE = re.compile(r"^([a-z0-9][a-z0-9-]{0,59})(?:__.*)?$")
CI_8GB_LIST_MAX = 30
JOB_LOG_TAIL_PART_CHARS = 190
MAX_BOOT_REPORTS = 200
MAX_USER_DATA_BYTES = 64 * 1024
ORPHAN_RUNNER_DELETES_PER_PASS = 10
DELETED_MEMORY_SECONDS = 600
MAX_COMPLETIONS = 1000
# A job a webhook reported this recently survives a full scan that does not list
# it yet (the runs listing can lag the webhook).
SCAN_GRACE_SECONDS = 60
# Consecutive failed DigitalOcean droplet lists before a do_api_error page.
DO_LIST_FAILURES_BEFORE_ALERT = 3
# One refused runner delete is usually a short GitHub outage; the next pass
# (~15 s) retries it, so only a droplet refused this often in a row alerts.
DESTROY_HELD_FAILURES_BEFORE_ALERT = 3
# Overdue queued jobs re-read per repository per pass before a queued_without_supply page.
STALE_CHECKS_PER_PASS = 5
# DigitalOcean's refusal (HTTP 422) while a region has no capacity for a size.
SIZE_SOLD_OUT = "size is not available"
# While short of capacity DigitalOcean also accepts creates whose droplet then
# never shows up, or disappears, in its list (34 of 435 in one hour on 2026-12-29).
# One missing from the list this long gets a replacement, in the fallback region
# if there is one. A normal create is listed within seconds.
UNLISTED_SECONDS = 60
# A replacement not needed within this time no longer goes to the fallback region.
VANISHED_CREDIT_SECONDS = 600
# A job re-read by _oldest_still_queued is not re-read again for this long, so
# an overdue queue costs at most 12 get_job calls an hour per job.
STALE_CHECK_RETRY_SECONDS = 300
# A job a webhook reported as started or completed is kept out of the queue for
# this long, so a full scan that read it as queued just before it started cannot
# put it back.
STARTED_MEMORY_SECONDS = 600
# GitHub re-runs a job only once its run has completed, so a lost-runner re-run
# waits until then: it is retried for at most this long (the longest job
# timeout is 240 minutes), each job at most once per PENDING_RERUN_RETRY_SECONDS
# and at most PENDING_RERUNS_PER_PASS per pass, so a mass droplet loss costs at
# most 12 calls an hour per pending job instead of one per pass (CLAUDE.md §15).
PENDING_RERUN_MAX_SECONDS = 6 * 3600
PENDING_RERUNS_PER_PASS = 10
PENDING_RERUN_RETRY_SECONDS = 300
# A transient failure (transport, 5xx, rate limit) of the annotations read puts
# the completion back for the next pass, at most this many reads per job, so one
# bad response cannot lose a lost-runner re-run.
ANNOTATION_READ_ATTEMPTS = 5
# A list_run_jobs page holds at most this many jobs (github_app.list_run_jobs).
RUN_JOBS_PAGE_SIZE = 100
# A healthy pass must complete at least this often; a full-scan pass over 7
# repositories can take several minutes when the APIs are slow.
MIN_HEALTH_WINDOW_SECONDS = 900
# Self-hosted final CI of coding-workflows (issue #11421).
PROFILE_PLACEHOLDER = "__RUNNER_PROFILE__"
PROFILES = ("consumer", "ci", "ci-4gb")
CI_LABEL_PREFIX = "do-runner-ci-"
# A CI job asks for `do-runner-ci-<run id>`, or `do-runner-ci-<run id>-4gb`
# for a job measured to fit a 4 GB droplet (RUNNER_SCALER_CI_SMALL_DROPLET_SIZE,
# boot profile ci-4gb). The droplet name carries the size key the same way.
CI_SMALL_SIZE_KEY = "4gb"
CI_LABEL_RE = re.compile(r"^do-runner-ci-([1-9][0-9]{0,19})(?:-(4gb))?$")
CI_DROPLET_PREFIX = "do-runner-ci-"
CI_DROPLET_RE = re.compile(r"^do-runner-ci-([1-9][0-9]{0,19})-(?:(4gb)-)?[0-9a-f]{1,32}$")
CI_WORKFLOW_PATH = ".github/workflows/ci.yml"
CI_WORKFLOW_FILE = "ci.yml"
CI_RUN_TITLE_RE = re.compile(r"^CI \[pr:([1-9][0-9]{0,9})\]( \[delta\]| \[sync-quick\])?$")
REVIEW_RUN_TITLE_RE = re.compile(r"^Internal: AI Review & Autofix \[pr:([1-9][0-9]{0,9})\]$")
# The coding-workflows workflows whose runs may ask for a do-runner-ci label,
# with the events each may come from. Every run is still validated against the
# API (head repository and PR head both coding-workflows, attempt 1).
#   final:  ci.yml final-CI dispatch (issue #11421)
#   quick:  ci_pr_quick.yml per-push static checks of a same-repository PR
#   review: internal-review.yml's review agent (codex-agent) of a same-repository PR
CI_RUN_KINDS: dict[str, tuple[str, tuple[str, ...]]] = {
	CI_WORKFLOW_PATH: ("final", ("workflow_dispatch",)),
	".github/workflows/ci_pr_quick.yml": ("quick", ("pull_request",)),
	".github/workflows/internal-review.yml": ("review", ("pull_request", "workflow_dispatch")),
}
CI_SCAN_WORKFLOW_FILES = tuple(path.rsplit("/", 1)[1] for path in CI_RUN_KINDS)
# Every other coding-workflows workflow is an "internal" run: its jobs ask for
# a do-runner-ci label only while the repository variable the scaler keeps
# (RUNNER_SCALER_CI_OVERFLOW_VARIABLE) says GitHub-hosted runners are backed
# up. Any event may start one; the run is still validated against the API
# (head repository coding-workflows, attempt 1), so a fork's run never gets
# a droplet. These workflows must keep working when the droplets do not and
# never get one: the runner checks, the image builds and the rollback.
CI_INTERNAL_KIND = "internal"
CI_INTERNAL_EXCLUDED = frozenset({
	"runner-env-gap-check.yml",
	"runner-image-rebake.yml",
	"runner-scaler-health-probe.yml",
	"publish-sandbox-images.yml",
	"rollback-stable.yml",
})
# A ci.yml push run of an integration branch (orchestrator/project-<n>). Its jobs
# ask for a do-runner-ci label only while the overflow variable is true, like an
# internal run's, but it is a full CI run, so it reserves the cap room of one.
# It may have no PR yet, so none is read: a fork cannot push to this repository,
# and the head repository check still applies.
CI_INTEGRATION_KIND = "integration"
CI_INTEGRATION_BRANCH_RE = re.compile(r"^orchestrator/project-[1-9][0-9]{0,9}$")
# ci.yml routes every push whose branch starts with this prefix (GitHub
# expressions have no regex); a branch CI_INTEGRATION_BRANCH_RE does not admit
# is rejected and handed back to GitHub-hosted runners (_ci_validate_run).
CI_INTEGRATION_BRANCH_PREFIX = "orchestrator/project-"
CI_INTERNAL_PATH_RE = re.compile(r"^\.github/workflows/([A-Za-z0-9_.-]+\.ya?ml)$")
# Overflow hysteresis: the variable turns on once the oldest non-matrix
# GitHub-hosted job of coding-workflows, or final-CI matrix shard whose matrix
# has a free slot (ci_matrix_waiting_since), has waited this long, and off again
# only below CI_OVERFLOW_OFF_SECONDS, so it does not flap every scan.
CI_OVERFLOW_ON_SECONDS = 900
CI_OVERFLOW_OFF_SECONDS = 300
# A queued job older than this is a stuck run record GitHub never cleared
# (runs that stayed queued for months), not a wait for a runner: it must not
# hold the overflow on forever.
CI_HOSTED_STALE_SECONDS = 6 * 3600
# A queued job never changes runner, so a final-CI run dispatched to
# GitHub-hosted runners before the overflow turned on stays in that queue.
# While the overflow is on, such a run is started again on droplets when one of
# its jobs has waited CI_OVERFLOW_ON_SECONDS (or, while the hosted wait is still
# CI_OVERFLOW_ON_SECONDS or more, one of its queued jobs was created after the
# overflow turned on) and at most CI_MOVE_MAX_STARTED_JOBS of its jobs outside
# CI_FIRST_STAGE_JOBS have started (little work is lost). The
# new run's concurrency group cancels the old one; GitHub can leave that cancel
# hanging on a queued job, so the old run is force-cancelled after
# CI_MOVE_FORCE_CANCEL_SECONDS. Each PR head is moved at most once. A run sent
# back only because the CI cap was full qualifies too, as attempt 2.
CI_MOVE_MAX_STARTED_JOBS = 3
# ci.yml's first stage: the test jobs are created only after tests-main-delta
# ends, and static-checks runs beside it. Neither counts as started; a run where
# one of them failed is not moved (it fails anyway).
CI_FIRST_STAGE_JOBS = frozenset({"tests-main-delta", "static-checks"})
CI_MOVE_PER_SCAN = 2
CI_MOVE_FORCE_CANCEL_SECONDS = 60
CI_MOVE_GIVE_UP_SECONDS = 1800
CI_MOVED_HEADS_MAX = 500
CI_MOVE_REF_RE = re.compile(r"^(?!-)(?!.*\.\.)[A-Za-z0-9._/-]+$")
CI_SELF_HOSTED_VARIABLE = "CI_SELF_HOSTED_ENABLED"
# ci.yml's jobs that always run on GitHub-hosted runners.
CI_HOSTED_ONLY_JOBS = frozenset({"lint", "budget-watch", "final-ci-failed"})
# GitHub sometimes leaves a queued job unassigned while idle runners of its
# label sit online (TFMS poll, 2026-12-20: 15 min). Once the oldest queued job
# of a pool has waited this long with only idle supply, one fresh droplet is
# booted anyway (a new runner registering gets the job assigned), at most once
# per IDLE_STALL_SECONDS per pool.
IDLE_STALL_SECONDS = 300
# A rerouted run's failed-jobs re-run is retried (every CI_REROUTE_RETRY_SECONDS)
# for at most this long; the review sweep backstop finishes a later one.
CI_REROUTE_MAX_SECONDS = 1800
# The cancelled run is checked this often. Until its re-run starts it reads as
# failed: at 300 s the pipeline took PR #12376's merge slot after 43 s.
CI_REROUTE_RETRY_SECONDS = 30
# A failed try on a completed run (PR or push-run read failed, re-run refused)
# costs up to 3 calls (get_run, get_pull or latest_push_run_id, rerun_failed_jobs),
# often against a rate limit, so it waits this long instead: at most
# PENDING_RERUNS_PER_PASS entries a pass, each for CI_REROUTE_MAX_SECONDS.
CI_REROUTE_FAILED_RETRY_SECONDS = 120
# A cancelled run still starts its `if: always()` jobs. One that asks for a droplet
# never gets it, as the run is rerouted, so the run would never complete: runs
# 52295365626 and 52296072608 (2026-12-28) waited over 20 min. After this long such
# a run is force-cancelled, which ends those jobs too.
CI_REROUTE_FORCE_CANCEL_SECONDS = 60
CI_RUN_CACHE_MAX = 200
# A run with no queued job and no droplet for this long is forgotten.
CI_RUN_FORGET_SECONDS = 3600
# ci_run_summary waits this long after a run's last job or droplet, so the gap
# between static-checks and the jobs that need it does not end the summary.
CI_RUN_SUMMARY_QUIET_SECONDS = 900
# Admission reserves this many CI droplets per admitted run (a full final CI
# runs about 44 routed jobs at once, most of them queued only after
# tests-main-delta), so a run that cannot fit its later waves is rerouted at
# admission instead of being cancelled mid-run. With the default CI cap of 90
# two runs fit at once (owner decision Q156 A); the reservation is clamped to
# the CI cap. An admitted run keeps its reservation while it has queued jobs
# or live droplets, and for CI_RUN_RESERVE_GAP_SECONDS after its last activity
# (the gap between a run's waves). Each droplet created for the run uses up part
# of it (single-use droplets), so a run on its last jobs holds almost nothing.
# Only confirmed creates count (state "reserve_used"), less droplets that failed
# to boot for a run that keeps running, whose jobs need a replacement.
CI_RUN_RESERVED_JOBS = 44
# Quick and review runs route one job each.
CI_RUN_KIND_RESERVE = {"final": CI_RUN_RESERVED_JOBS, "quick": 1, "review": 1, CI_INTERNAL_KIND: 2, CI_INTEGRATION_KIND: CI_RUN_RESERVED_JOBS}
CI_RUN_RESERVE_GAP_SECONDS = 300
# A run that ended early (a failed first wave) still has idle droplets for some
# minutes and would keep its room. Before a full run is held or rerouted for the cap,
# the runs with unused room are read, each at most this often.
CI_RESERVE_CHECK_SECONDS = 60
# A full CI run the CI cap has no room for waits CI_CAP_HOLD_MIN_SECONDS for
# room instead of going to GitHub-hosted runners, and up to CI_CAP_HOLD_SECONDS
# while those are busy: the
# overflow is on, or another full run was sent there for the cap within
# CI_CAP_HOLD_AFTER_REROUTE_SECONDS (one full run fills the account's hosted job
# limit; on 2026-12-28 four sent there within 10 min waited over an hour).
# Hold plus droplet boot must stay under RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES (30):
# a release is skipped while any job has been queued that long.
CI_CAP_HOLD_SECONDS = 1200
CI_CAP_HOLD_AFTER_REROUTE_SECONDS = 2700
# Even with GitHub-hosted runners idle it waits this long first: on 2026-12-28
# a held run got its droplets after 2.5 min, while one sent to idle hosted runners
# half a minute earlier still had 20 of its 44 jobs queued 21 min later.
CI_CAP_HOLD_MIN_SECONDS = 600
# CI droplet boot failures never feed the shared breaker (a CI-only image gap
# such as a missing tool-cache Node must not stop the consumers' droplets).
# Each one reroutes its run to GitHub-hosted runners; after this many in a row
# new CI runs are rerouted at admission for CI_BOOT_PAUSE_SECONDS, then one run
# is admitted as a trial (a CI boot success resets the count).
CI_BOOT_FAILURE_LIMIT = 2
CI_BOOT_PAUSE_SECONDS = 1800


def ci_label_run(labels: Any) -> int | None:
	"""The run id a job's single `do-runner-ci-<run id>` label names, else None."""
	if not isinstance(labels, list) or len(labels) != 1 or not isinstance(labels[0], str):
		return None
	match = CI_LABEL_RE.match(labels[0])
	return int(match.group(1)) if match else None


def ci_label_size(labels: Any) -> str:
	"""The size key of a job's do-runner-ci label: "4gb", or "" for the CI droplet size."""
	if not isinstance(labels, list) or len(labels) != 1 or not isinstance(labels[0], str):
		return ""
	match = CI_LABEL_RE.match(labels[0])
	return (match.group(2) or "") if match else ""


MATRIX_JOB_NAME_RE = re.compile(r" \([^()]*\)$")
# ci.yml's matrix jobs on GitHub-hosted runners and how many of each may run at
# once (their max-parallel; tests-system-python takes the repository variable
# CI_SYSTEM_PYTHON_MAX_PARALLEL, 8 today). A number above the real limit reads
# a shard held by its own limit as a wait for a runner; one below only hides
# some waits. Matrix jobs not listed here never count.
CI_MATRIX_MAX_PARALLEL = {"orchestrate-poll": 3, "tests-system-python": 8, "tests-sandbox-python": 2, "tests-main-delta-shards": 8}


def ci_run_kind(run: dict[str, Any]) -> tuple[str, tuple[str, ...]] | None:
	"""(kind, allowed events) for a run of a workflow that may use do-runner-ci labels.

	An internal run's events are () meaning any event (ci_run_event_ok).
	"""
	path = str(run.get("path") or "").split("@", 1)[0]
	if path == CI_WORKFLOW_PATH and run.get("event") == "push" and CI_INTEGRATION_BRANCH_RE.fullmatch(str(run.get("head_branch") or "")):
		return (CI_INTEGRATION_KIND, ("push",))
	kind = CI_RUN_KINDS.get(path)
	if kind is not None:
		return kind
	match = CI_INTERNAL_PATH_RE.match(path)
	if match and match.group(1) not in CI_INTERNAL_EXCLUDED and match.group(1) != CI_WORKFLOW_FILE:
		return (CI_INTERNAL_KIND, ())
	return None


def ci_run_superseded_by(run_id: int, state: dict[str, Any], newer_id: int, newer_state: dict[str, Any]) -> bool:
	"""Whether GitHub cancels final CI run ``run_id`` because of the newer one.

	ci.yml keeps one final CI run per PR (concurrency group ``ci-final-pr-<n>``,
	cancel-in-progress). The old run is still tracked for some seconds after its
	replacement starts, but it has no later waves to hold CI cap room for. Its
	live droplets still count against the cap.
	"""
	return (
		run_id < newer_id
		and state.get("kind") == "final" and newer_state.get("kind") == "final"
		and state.get("pr") is not None and state.get("pr") == newer_state.get("pr")
	)


def ci_superseded_runs(ci_runs: dict[int, dict[str, Any]]) -> set[int]:
	"""Tracked final CI runs that a newer tracked final run of the same PR replaced."""
	newest: dict[Any, int] = {}
	for run_id, state in ci_runs.items():
		if state.get("kind") == "final" and state.get("pr") is not None:
			newest[state["pr"]] = max(run_id, newest.get(state["pr"], 0))
	return {
		run_id for run_id, state in ci_runs.items()
		if ci_run_superseded_by(run_id, state, newest.get(state.get("pr"), 0), {"kind": "final", "pr": state.get("pr")})
	}


def ci_run_routed_integration_push(run: dict[str, Any]) -> bool:
	"""True for a ci.yml push run whose branch ci.yml's droplet route matches.

	ci.yml routes on the orchestrator/project- prefix and GitHub's startsWith
	ignores case, so this also covers names CI_INTEGRATION_BRANCH_RE does not
	admit; ci_run_kind gives the integration kind only for admitted names.
	"""
	return str(run.get("path") or "").split("@", 1)[0] == CI_WORKFLOW_PATH and run.get("event") == "push" and str(run.get("head_branch") or "").lower().startswith(CI_INTEGRATION_BRANCH_PREFIX)


def ci_run_event_ok(kind: tuple[str, tuple[str, ...]], event: Any) -> bool:
	return kind[0] == CI_INTERNAL_KIND or event in kind[1]


def ci_run_pr(run: dict[str, Any], kind: str) -> int | None:
	"""The PR a run belongs to: from the run title of a dispatch, else the run's pull_requests."""
	if kind in (CI_INTERNAL_KIND, CI_INTEGRATION_KIND):
		return None
	if run.get("event") == "workflow_dispatch":
		title_re = CI_RUN_TITLE_RE if kind == "final" else REVIEW_RUN_TITLE_RE
		match = title_re.match(str(run.get("display_title") or ""))
		return int(match.group(1)) if match else None
	pulls = run.get("pull_requests")
	if isinstance(pulls, list) and pulls and isinstance(pulls[0], dict) and isinstance(pulls[0].get("number"), int):
		return int(pulls[0]["number"])
	return None


def ci_run_is_review_dispatch(run: dict[str, Any]) -> bool:
	"""A workflow_dispatch run of internal-review.yml.

	Its sweep dispatches from the default branch only (issue #4618), so the
	run's head_branch and head_sha are the default branch's, never the PR's:
	the PR comes from the run title. Its dispatch concurrency group is per PR
	with cancel-in-progress false, so an attempt 2 cancels no other run.
	"""
	kind = ci_run_kind(run)
	return kind is not None and kind[0] == "review" and run.get("event") == "workflow_dispatch"


def ci_move_oldest_wait(run: dict[str, Any], jobs: list[dict[str, Any]], now: float, cap_rerouted: bool = False) -> int:
	"""Seconds the oldest movable job of a barely begun hosted final-CI run has waited, else 0.

	Only an attempt-1 dispatch qualifies: a re-run attempt is hosted on purpose
	(the droplets' own fallback). A run with a do-runner-ci job is on droplets.
	The exception is `cap_rerouted`: attempt 2 of a run this process sent back
	only because the CI cap was full. Droplets work, so it may return once there
	is room; a finished job may still carry attempt 1's droplet label.
	"""
	kind = ci_run_kind(run)
	title = CI_RUN_TITLE_RE.match(str(run.get("display_title") or ""))
	if kind is None or kind[0] != "final" or title is None or run.get("event") != "workflow_dispatch" or run.get("run_attempt") != (2 if cap_rerouted else 1):
		return 0
	if len(jobs) >= RUN_JOBS_PAGE_SIZE or any(ci_label_run(job.get("labels")) is not None and not (cap_rerouted and job.get("status") == "completed") for job in jobs):
		return 0
	started = [job for job in jobs if job.get("status") in ("in_progress", "completed") and job.get("conclusion") != "skipped"]
	if any(job.get("name") in CI_FIRST_STAGE_JOBS and job.get("conclusion") not in (None, "success") for job in started):
		return 0
	if sum(job.get("name") not in CI_FIRST_STAGE_JOBS for job in started) > CI_MOVE_MAX_STARTED_JOBS:
		return 0
	waiting: dict[str, float] = {}
	for job in jobs:
		name = str(job.get("name") or "")
		created = _epoch(job.get("created_at"))
		# A matrix job can wait behind its own max-parallel with runners free.
		if job.get("status") == "queued" and created is not None and name not in CI_HOSTED_ONLY_JOBS and not MATRIX_JOB_NAME_RE.search(name):
			waiting[name] = created
	# A docs-only run has a full run's title but only static-checks to do;
	# started again it would run the whole suite.
	if not waiting or (not title.group(2) and set(waiting) == {"static-checks"}):
		return 0
	wait = int(now - min(waiting.values()))
	return wait if wait < CI_HOSTED_STALE_SECONDS else 0


def ci_move_newest_created(jobs: list[dict[str, Any]]) -> float | None:
	"""Creation time of the newest queued job ci_move_oldest_wait measures, else None.

	A first-stage job queued from before the overflow must not hide the second
	stage created during it, so the created-during-overflow test uses this.
	"""
	newest: float | None = None
	for job in jobs:
		name = str(job.get("name") or "")
		created = _epoch(job.get("created_at"))
		if job.get("status") == "queued" and created is not None and name not in CI_HOSTED_ONLY_JOBS and not MATRIX_JOB_NAME_RE.search(name):
			newest = created if newest is None else max(newest, created)
	return newest


def _epoch(value: Any) -> float | None:
	if not isinstance(value, str) or not value:
		return None
	try:
		return datetime.strptime(value[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
	except ValueError:
		return None


def ci_matrix_waiting_since(jobs: list[dict[str, Any]], label_prefix: str, now: float | None = None) -> float | None:
	"""When the longest-waiting hosted matrix shard of a ci.yml run could first have started.

	A queued shard waits for a runner only while fewer of its siblings run than
	max-parallel allows, so the wait counts from the last moment they filled
	that limit, or from the shard's creation. None: no shard waits for a runner.
	With `now`, a matrix whose computed wait start is older than
	CI_HOSTED_STALE_SECONDS is skipped per matrix, so one stuck matrix cannot
	hide a fresh wait in another matrix of the same run. The test runs on that
	start, not on shard creation: a shard held by its own max-parallel for
	hours waits for a runner only from the moment a sibling frees a slot.
	"""
	oldest: float | None = None
	for name, limit in CI_MATRIX_MAX_PARALLEL.items():
		created: list[float] = []
		changes: list[tuple[float, int]] = []
		for job in jobs:
			if not str(job.get("name") or "").startswith(f"{name} ("):
				continue
			if job.get("status") == "queued":
				labels = job.get("labels")
				first = _epoch(job.get("created_at"))
				if first is not None and isinstance(labels, list) and labels and not any(str(label).startswith(label_prefix) for label in labels):
					created.append(first)
				continue
			started = _epoch(job.get("started_at"))
			if started is None or job.get("conclusion") == "skipped":
				continue
			changes.append((started, 1))
			ended = _epoch(job.get("completed_at"))
			if ended is not None:
				changes.append((max(ended, started), -1))
		if not created:
			continue
		since, running = min(created), 0
		# At the same second a finish sorts first: the slot was free in between.
		for at, change in sorted(changes):
			if change < 0 and running >= limit:
				since = max(since, at)
			running += change
		if running < limit and (now is None or now - since < CI_HOSTED_STALE_SECONDS) and (oldest is None or since < oldest):
			oldest = since
	return oldest


def validate_user_data_template(template: str) -> None:
	if template.count(JIT_PLACEHOLDER) != 1:
		raise ValueError("boot script must contain the JIT placeholder exactly once")
	for placeholder in (BOOT_REPORT_URL_PLACEHOLDER, BOOT_REPORT_TOKEN_PLACEHOLDER, PROFILE_PLACEHOLDER):
		if template.count(placeholder) != 1:
			raise ValueError(f"boot script must contain {placeholder} exactly once")
	if not template.startswith("#!"):
		raise ValueError("boot script must start with a shebang")


def boot_report_token(secret: str, droplet: str) -> str:
	return hmac.new(secret.encode("utf-8"), f"boot-report:{droplet}".encode("utf-8"), hashlib.sha256).hexdigest()


def render_user_data(template: str, jit_config: str, *, report_url: str = "", report_token: str = "", profile: str = "consumer") -> str:
	"""Fill the boot script's placeholders; an empty report URL or token turns boot reports off."""
	if profile not in PROFILES:
		raise ValueError("boot profile must be consumer, ci or ci-4gb")
	if not JIT_RE.match(jit_config):
		raise ValueError("JIT config is not base64")
	if report_url and not BOOT_REPORT_URL_RE.match(report_url):
		raise ValueError("boot report URL is not an https /boot-report URL")
	if report_token and not BOOT_REPORT_TOKEN_RE.match(report_token):
		raise ValueError("boot report token is not 64 hex characters")
	if not (report_url and report_token):
		report_url = report_token = ""
	user_data = template.replace(JIT_PLACEHOLDER, jit_config, 1)
	user_data = user_data.replace(BOOT_REPORT_URL_PLACEHOLDER, report_url, 1).replace(BOOT_REPORT_TOKEN_PLACEHOLDER, report_token, 1)
	user_data = user_data.replace(PROFILE_PLACEHOLDER, profile, 1)
	if len(user_data.encode("utf-8")) > MAX_USER_DATA_BYTES:
		raise ValueError("user data exceeds 64 KiB")
	return user_data


def tcp_probe(address: str, port: int, timeout: float) -> str:
	"""One TCP connect, closed at once; a fixed token (BOOT_PROBE_RESULTS), never raises for network errors."""
	try:
		connection = socket.create_connection((address, port), timeout=timeout)
	except ConnectionRefusedError:
		return "refused"
	except (socket.timeout, TimeoutError):
		return "no"
	except OSError as exc:
		if exc.errno in (errno.EHOSTUNREACH, errno.ENETUNREACH):
			return "unreachable"
		return "error"
	try:
		connection.close()
	except OSError:
		pass
	return "yes"


def _droplet_public_ipv4(droplet: dict[str, Any]) -> str:
	"""The droplet's first globally routable public IPv4 address from its listing; else "".

	Private, loopback, link-local and reserved addresses are refused, so a bad
	listing cannot point the probe at the platform's internal network.
	"""
	networks = droplet.get("networks")
	entries = networks.get("v4") if isinstance(networks, dict) else None
	if not isinstance(entries, list):
		return ""
	for entry in entries:
		if not isinstance(entry, dict) or entry.get("type") != "public":
			continue
		raw = entry.get("ip_address")
		if not isinstance(raw, str):
			continue
		try:
			address = ipaddress.IPv4Address(raw.strip())
		except ValueError:
			continue
		if address.is_global:
			return str(address)
	return ""


def _droplet_image(droplet: dict[str, Any], fallback: str) -> str:
	"""The image id (or slug) the droplet's listing names; `fallback` (RUNNER_SCALER_IMAGE) otherwise."""
	image = droplet.get("image")
	if isinstance(image, dict):
		image_id = image.get("id")
		if isinstance(image_id, int) and not isinstance(image_id, bool):
			return str(image_id)
		slug = image.get("slug")
		if isinstance(slug, str) and re.match(r"^[A-Za-z0-9._-]{1,100}$", slug):
			return slug
	return fallback


class Scaler:
	def __init__(
		self,
		*,
		config: Config,
		github: Any,
		do: Any,
		breaker: CircuitBreaker,
		alerter: Any,
		user_data_template: str,
		clock: Callable[[], float] = time.time,
		log: LogFn = default_log,
		new_suffix: Callable[[], str] = lambda: secrets.token_hex(4),
		probe: Callable[[str, int, float], str] = tcp_probe,
	):
		validate_user_data_template(user_data_template)
		# Issue #11969: the register_timeout network check (tests inject a fake).
		self.boot_probe = probe
		self.boot_probes_this_pass = 0
		self.config = config
		self.github = github
		self.do = do
		self.breaker = breaker
		self.alerter = alerter
		self.user_data_template = user_data_template
		self.clock = clock
		# Idle spares older than this process were booted by an earlier deploy's
		# runner-boot.sh, so a launcher fix would wait up to warm_max_age for
		# them; they are replaced instead (warm_stale).
		self.process_started = self.clock()
		# Idle droplets whose GitHub runner is already deleted (name -> reason):
		# they can take no job, so a failed droplet delete is simply retried.
		self.retired: dict[str, str] = {}
		# Idle droplet -> refused runner deletes in a row (_retire_idle).
		self.destroy_held_failures: dict[str, int] = {}
		self.log = log
		self.new_suffix = new_suffix
		self.ci_repo = config.ci_repo
		if self.ci_repo and repo_slug(self.ci_repo) in {repo_slug(repo) for repo in config.repos}:
			# Droplets are attributed by their repository tag slug, so a consumer
			# with the same slug would mix the two fleets: serve no CI instead.
			self.log("config_invalid", key="RUNNER_SCALER_CI_REPO", reason="slug_collision", using="skipped")
			self.ci_repo = ""
		# Every repository the scaler lists runners and droplets for.
		self.served_repos = tuple(config.repos) + ((self.ci_repo,) if self.ci_repo else ())
		self.repo_by_slug = {repo_slug(repo): repo for repo in self.served_repos}
		self.repo_by_lower = {repo.lower(): repo for repo in self.served_repos}
		self.size_by_label = dict(config.size_labels)
		self.labels = (config.label, *self.size_by_label)
		# Demand and supply are counted per pool: a served repository, or
		# `<consumer repo>#<size label>` (RUNNER_SCALER_SIZE_LABELS).
		self.pools = tuple(self.served_repos) + tuple(f"{repo}#{label}" for repo in config.repos for label in self.size_by_label)
		# Pools the warm pool serves: every consumer pool, base and size label
		# (not CI, which has its own admission).
		self.warm_pools = tuple(config.repos) + tuple(f"{repo}#{label}" for repo in config.repos for label in self.size_by_label)
		self._lock = threading.Lock()
		# Guarded by _lock (written by the webhook threads), keyed by pool.
		self.queued: dict[str, dict[int, float]] = {pool: {} for pool in self.pools}
		self.completions: list[tuple[str, dict[str, Any]]] = []
		self.webhook_seen: dict[int, float] = {}
		self.started: dict[int, float] = {}
		self.do_list_failures = 0
		self.runner_seen: set[str] = set()
		self.boot_reports: dict[str, dict[str, Any]] = {}
		# CI demand (issue #11421): run id -> queued job id -> first seen.
		self.ci_queued: dict[int, dict[int, float]] = {}
		# Reconcile-loop state.
		# CI run id -> verdict, PR, admission, reroute and droplet statistics.
		self.ci_runs: dict[int, dict[str, Any]] = {}
		# GitHub-hosted backlog of the CI repository, for GET /ci-overflow: the
		# created time of its oldest queued hosted job, or for a final-CI matrix
		# shard the last moment its matrix filled max-parallel
		# (ci_matrix_waiting_since), at the last CI scan (None: nothing
		# queued), and when that scan ran (0: never).
		self.ci_hosted_oldest: float | None = None
		self.ci_hosted_checked_at = 0.0
		# Whether that scan read every run and job page (0: truncated, the oldest
		# queued hosted job may sit in an unread run).
		self.ci_hosted_complete = False
		# The overflow variable's value as last written or read (None: unknown,
		# read once before the first write).
		self.ci_overflow_on: bool | None = None
		# When the overflow turned on, or this process first saw it on (None: off).
		self.ci_overflow_since: float | None = None
		# (PR, head sha) of each final-CI run moved to droplets, oldest first.
		self.ci_moved_heads: dict[tuple[int, str], float] = {}
		# Runs sent back to GitHub-hosted runners because the CI cap was full:
		# run id -> when. Their attempt 2 may move to droplets once there is room.
		# Not kept over a restart: such a run then stays hosted.
		self.ci_cap_reroutes: dict[int, float] = {}
		# Replaced hosted runs not seen completed yet: run id -> moved at, last try.
		self.ci_moved_runs: dict[int, tuple[float, float]] = {}
		# Stuck hosted runs a move refused for good (closed PR, fork or superseded
		# head, ...): run id -> when, so each costs one get_pull, not one per scan.
		self.ci_move_skipped_runs: dict[int, float] = {}
		# Live CI droplets per run as listed at the start of the pass, for the
		# move's cap check (the same count admission uses).
		self.ci_move_live: dict[int, int] = {}
		# Job ids a 4 GB CI droplet ran out of memory on, waiting for the next
		# pass to add them to the 8 GB list variable (config.ci_8gb_jobs_variable).
		self.ci_8gb_pending: set[str] = set()
		self.idle_stall_at: dict[str, float] = {}
		# Size key ("4gb" or "") of each queued CI job's label.
		self.ci_job_size: dict[int, str] = {}
		self.pending_ci_reroutes: dict[tuple[str, int], float] = {}
		self.ci_reroute_last_try: dict[tuple[str, int], float] = {}
		self.ci_reroute_deferred_logged: set[tuple[str, int]] = set()
		# Reroutes whose cancel failed (not 409): retried by the pending loop.
		self.ci_cancel_pending: set[tuple[str, int]] = set()
		# CI boot gate (issue #11568): CI boot failures in a row, the end of the
		# admission pause they trigger, and the run admitted as the trial after it.
		self.ci_boot_failures = 0
		self.ci_boot_paused_until = 0.0
		self.ci_boot_trial_run: int | None = None
		self.created: dict[str, tuple[float, str]] = {}
		# (size, region) of each droplet in self.created; "" is the main region.
		self.created_in: dict[str, tuple[str, str]] = {}
		# Droplets in self.created the list lacks: when that was first seen, and
		# those missing for UNLISTED_SECONDS.
		self.unlisted_since: dict[str, float] = {}
		self.vanished: set[str] = set()
		# Per size, (when, droplet, reason) of each main-region droplet that vanished or
		# is slow to boot, without a replacement yet.
		self.vanished_credits: dict[str, list[tuple[float, str, str]]] = {}
		# Droplets that already gave a credit, slow boot (_credit_slow_boot) or vanish
		# (_track_vanished): one credit per droplet, whatever the reason.
		self.slow_credited: set[str] = set()
		# Region of the create_droplet call last made ("" is the main region), so an
		# ambiguous create records where it was sent.
		self.last_create_region = ""
		self.online_seen: set[str] = set()
		self.counted: set[str] = set()
		# Overdue job id -> when _oldest_still_queued last re-read it, so a stuck
		# repository costs at most one get_job per job per queue_alert_minutes.
		self.stale_checked: dict[int, float] = {}
		self.idle_since: dict[str, float] = {}
		self.deleted: dict[int, float] = {}
		self.pending_reruns: dict[tuple[str, int], float] = {}
		self.rerun_deferred_logged: set[tuple[str, int]] = set()
		self.rerun_last_try: dict[tuple[str, int], float] = {}
		self.annotation_attempts: dict[int, int] = {}
		self.stale_checked: dict[int, float] = {}
		# Warm pool: job id -> (repo, first seen queued), guarded by _lock, and the
		# last per-repository targets (kept while the window holds no jobs).
		self.demand_seen: dict[int, tuple[str, float]] = {}
		self.warm_last: dict[str, int] = {}
		self.last_full_scan = 0.0
		self.last_pass_completed = clock()

	# --- webhook side (fast, in-memory only) -------------------------------

	def _repo(self, payload: dict[str, Any]) -> str | None:
		repository = payload.get("repository")
		name = repository.get("full_name") if isinstance(repository, dict) else None
		return self.repo_by_lower.get(str(name or "").lower())

	def _job_label(self, job: Any) -> str | None:
		"""The served label a job asks for (exactly one label), else None."""
		labels = job.get("labels") if isinstance(job, dict) else None
		if isinstance(labels, list) and len(labels) == 1 and labels[0] in self.labels:
			return str(labels[0])
		return None

	def _pool(self, repo: str, label: str) -> str:
		return repo if label == self.config.label else f"{repo}#{label}"

	@staticmethod
	def _pool_repo(pool: str) -> str:
		return pool.split("#", 1)[0]

	def _pool_label(self, pool: str) -> str:
		return pool.split("#", 1)[1] if "#" in pool else self.config.label

	def handle_event(self, event: str, payload: Any) -> str:
		"""Record one webhook delivery; the next reconcile pass acts on it."""
		if event == "ping":
			return "ping"
		if event != "workflow_job" or not isinstance(payload, dict):
			return "ignored_event"
		repo = self._repo(payload)
		if repo is None:
			return "ignored_repo"
		job = payload.get("workflow_job")
		if self.ci_repo and repo == self.ci_repo:
			return self._handle_ci_event(payload, job)
		label = self._job_label(job)
		if label is None or not isinstance(job.get("id"), int):
			# A size-like label the scaler does not serve (not yet in
			# RUNNER_SCALER_SIZE_LABELS, or its entry was rejected): its job waits in
			# GitHub's queue with no droplet, so say so instead of dropping it silently.
			asked = job.get("labels") if isinstance(job, dict) else None
			if label is None and payload.get("action") == "queued" and isinstance(asked, list) and len(asked) == 1 and isinstance(asked[0], str) and asked[0].startswith(f"{self.config.label}-") and not asked[0].startswith(f"{self.config.label}-ci-"):
				self.log("skipped", reason="label_not_served", repo=repo, label=asked[0][:60], job=job.get("id"))
			return "ignored_label"
		pool = self._pool(repo, label)
		job_id = int(job["id"])
		action = str(payload.get("action") or "")
		now = self.clock()
		with self._lock:
			if action == "queued":
				if job_id not in self.started:
					self.queued[pool].setdefault(job_id, _epoch(job.get("created_at")) or now)
					self.webhook_seen[job_id] = now
					# Every consumer pool (base and size label) feeds the warm pool,
					# so each size keeps spares in proportion to its own demand.
					self.demand_seen.setdefault(job_id, (pool, now))
			elif action in ("in_progress", "waiting", "completed"):
				# `waiting` is a job held by an environment protection rule (GitHub
				# changelog 2022-11-22), not one waiting for a runner: it is not demand
				# yet. It stays out of `started`, so the `queued` event GitHub sends once
				# the rule clears adds it back.
				self.queued[pool].pop(job_id, None)
				self.webhook_seen.pop(job_id, None)
				if action != "waiting":
					self.started[job_id] = now
				if action == "in_progress" and job.get("runner_name"):
					self.runner_seen.add(str(job["runner_name"]))
				if action == "completed" and len(self.completions) < MAX_COMPLETIONS:
					self.completions.append((repo, job))
			else:
				return "ignored_action"
		return action

	def _handle_ci_event(self, payload: dict[str, Any], job: Any) -> str:
		"""Record one coding-workflows final-CI job event (issue #11421); validation happens in the pass."""
		if not isinstance(job, dict) or not isinstance(job.get("id"), int):
			return "ignored_label"
		run_id = ci_label_run(job.get("labels"))
		if run_id is None:
			return "ignored_label"
		if job.get("run_id") != run_id:
			# The label must name the job's own run: a label copied from another
			# (live) run gets no droplet.
			self.log("skipped", reason="ci_job_rejected", run=job.get("run_id"), detail="label_run_mismatch")
			return "ignored_label"
		job_id = int(job["id"])
		action = str(payload.get("action") or "")
		now = self.clock()
		with self._lock:
			if action == "queued":
				if job_id not in self.started:
					self.ci_queued.setdefault(run_id, {}).setdefault(job_id, _epoch(job.get("created_at")) or now)
					self.webhook_seen[job_id] = now
					self.ci_job_size[job_id] = ci_label_size(job.get("labels"))
			elif action in ("in_progress", "waiting", "completed"):
				jobs = self.ci_queued.get(run_id)
				if jobs is not None:
					jobs.pop(job_id, None)
					if not jobs:
						self.ci_queued.pop(run_id, None)
				self.webhook_seen.pop(job_id, None)
				self.ci_job_size.pop(job_id, None)
				if action != "waiting":
					self.started[job_id] = now
				if action == "in_progress" and job.get("runner_name"):
					self.runner_seen.add(str(job["runner_name"]))
				if action == "completed" and len(self.completions) < MAX_COMPLETIONS:
					self.completions.append((self.ci_repo, job))
			else:
				return "ignored_action"
		return action

	def handle_boot_report(self, droplet: str, token: str, payload: Any) -> tuple[int, str]:
		"""Record why a droplet is powering off (POST /boot-report); the boot verdict uses it."""
		secret = self.config.webhook_secret
		if not secret:
			self.log("boot_report_rejected", reason="no_secret")
			return 401, "rejected"
		if not droplet.startswith(f"{self.config.label}-") or len(droplet) > 100 or not re.fullmatch(r"[a-z0-9-]+", droplet):
			self.log("boot_report_rejected", reason="bad_droplet", droplet=droplet[:100] or None)
			return 401, "rejected"
		if not hmac.compare_digest(boot_report_token(secret, droplet).encode("ascii"), token.encode("utf-8", "replace")):
			self.log("boot_report_rejected", reason="bad_token", droplet=droplet)
			return 401, "rejected"
		if not isinstance(payload, dict) or payload.get("result") not in BOOT_REPORT_RESULTS:
			self.log("boot_report_rejected", reason="bad_payload", droplet=droplet)
			return 400, "invalid report"
		reason = str(payload.get("reason") or "")
		if not BOOT_REPORT_REASON_RE.match(reason):
			reason = "unknown"
		exit_code = payload.get("exit_code")
		exit_code = exit_code if isinstance(exit_code, int) and not isinstance(exit_code, bool) else None
		diag = " ".join(str(payload.get("diag") or "").split())[-1500:]
		report = {"result": str(payload["result"]), "reason": reason, "exit_code": exit_code, "diag": diag}
		# job_resources and job_log_unuploaded follow the runner_exited report and
		# are logged whole below: they must not replace the exit reason in the store.
		# git_stall arrives while the job still runs.
		if reason not in ("job_resources", "job_log_unuploaded", "git_stall"):
			with self._lock:
				if droplet not in self.boot_reports and len(self.boot_reports) >= MAX_BOOT_REPORTS:
					self.boot_reports.pop(next(iter(self.boot_reports)))
				self.boot_reports[droplet] = report
		self.log("boot_report", droplet=droplet, result=report["result"], reason=reason, exit_code=exit_code, diag=diag[-200:] or None)
		if reason == "job_resources":
			# key=value usage of the job a droplet ran (runner-boot.sh
			# job_resources_report), logged for per-job droplet sizing.
			fields = {key: value for key, _, value in (item.partition("=") for item in diag.split()) if key in JOB_RESOURCE_KEYS}
			self.log("job_resources", droplet=droplet, **fields)
			self._ci_note_oom(droplet, fields)
		if reason == "git_stall":
			# A stalled git download the droplet ended (runner-boot.sh watch_git_stalls).
			# Its first lines (wait state, socket) are the evidence: not the 1500-character tail.
			stall = " ".join(str(payload.get("diag") or "").split())[-JOB_LOG_TAIL_CHARS:]
			for index in range(0, len(stall), JOB_LOG_TAIL_PART_CHARS):
				self.log("git_stall", droplet=droplet, part=index // JOB_LOG_TAIL_PART_CHARS + 1, text=stall[index:index + JOB_LOG_TAIL_PART_CHARS])
		if reason == "job_log_unuploaded":
			# The only copy of a cancelled job's last output and process snapshot
			# (runner-boot.sh): log all of it, in parts the log's 200-character
			# field limit keeps whole.
			full = " ".join(str(payload.get("diag") or "").split())[-JOB_LOG_TAIL_CHARS:]
			for index in range(0, len(full), JOB_LOG_TAIL_PART_CHARS):
				self.log("job_log_tail", droplet=droplet, part=index // JOB_LOG_TAIL_PART_CHARS + 1, text=full[index:index + JOB_LOG_TAIL_PART_CHARS])
		return 202, "recorded"

	@staticmethod
	def _boot_detail(report: dict[str, Any] | None) -> str:
		if not report:
			return "no boot report"
		detail = f"{report['result']} {report['reason']}"
		if report["exit_code"] is not None:
			detail += f" exit_code={report['exit_code']}"
		if report["diag"]:
			detail += f": …{report['diag'][-300:]}"
		return detail

	# --- reconcile pass ------------------------------------------------------

	def healthy(self) -> bool:
		window = max(3 * self.config.reconcile_seconds, MIN_HEALTH_WINDOW_SECONDS)
		return self.clock() - self.last_pass_completed <= window

	def reconcile(self) -> dict[str, int]:
		summary = {"created": 0, "destroyed": 0, "reruns": 0}
		self.boot_probes_this_pass = 0
		now = self.clock()
		if not self.config.active:
			self.last_pass_completed = now
			return summary
		with self._lock:
			completions, self.completions = self.completions, []
			self.started = {job_id: when for job_id, when in self.started.items() if now - when < STARTED_MEMORY_SECONDS}
		self.deleted = {key: when for key, when in self.deleted.items() if now - when < DELETED_MEMORY_SECONDS}
		try:
			droplets = [item for item in self.do.list_droplets(tag=DROPLET_TAG) if int(item.get("id") or 0) not in self.deleted]
		except ApiError as exc:
			self.do_list_failures += 1
			self.log("skipped", reason="do_list_failed", status=exc.status, consecutive=self.do_list_failures)
			# One failed list is a network blip the next pass (~15 s) retries; page
			# only once it persists.
			if self.do_list_failures >= DO_LIST_FAILURES_BEFORE_ALERT:
				self.alerter.alert("do_api_error", f"DigitalOcean droplet list failed {self.do_list_failures} passes in a row (last HTTP {exc.status}); no droplet created or destroyed meanwhile.")
			with self._lock:
				self.completions = completions + self.completions
			if self.ci_repo:
				self._ci_on_list_failure(now)
				# A re-run needs only GitHub calls, so a DigitalOcean outage does not
				# keep rerouted runs cancelled (and read as failed).
				self._process_pending_ci_reroutes(now, summary)
			self.last_pass_completed = now
			return summary
		self.do_list_failures = 0
		if self.ci_repo:
			ci_move_live: dict[int, int] = {}
			ci_move_listed: set[str] = set()
			for droplet in droplets:
				ci_move_name = str(droplet.get("name") or "")
				ci_move_listed.add(ci_move_name)
				ci_droplet_run = self._ci_droplet_run(ci_move_name)
				# Counted as the lifecycle pass below counts alive_names: an off or
				# expired droplet is destroyed this pass and holds no cap room.
				if ci_droplet_run is not None and self._droplet_repo(droplet) == self.ci_repo and str(droplet.get("status") or "") != "off" and now - (_epoch(droplet.get("created_at")) or now) <= self.config.max_lifetime_minutes * 60:
					ci_move_live[ci_droplet_run] = ci_move_live.get(ci_droplet_run, 0) + 1
			# A create the tag listing does not show yet still holds its cap slot.
			for ci_move_name, (ci_move_created_at, ci_move_pool) in self.created.items():
				ci_droplet_run = self._ci_droplet_run(ci_move_name)
				if ci_droplet_run is not None and ci_move_name not in ci_move_listed and self._pool_repo(ci_move_pool) == self.ci_repo and now - ci_move_created_at < self.config.register_timeout_seconds:
					ci_move_live[ci_droplet_run] = ci_move_live.get(ci_droplet_run, 0) + 1
			self.ci_move_live = ci_move_live
		completed_names = self._process_completions(completions)
		self._process_pending_reruns(now, summary)
		self._process_pending_ci_reroutes(now, summary)
		self._ci_finish_moved_runs(now)
		if now - self.last_full_scan >= self.config.full_scan_seconds:
			self._full_scan(now)
		runners_by_repo: dict[str, dict[str, dict[str, Any]] | None] = {}
		for repo in self.served_repos:
			try:
				runners_by_repo[repo] = {str(item.get("name")): item for item in self.github.list_runners(repo)}
			except ApiError as exc:
				runners_by_repo[repo] = None
				self.log("skipped", reason="rate_limited" if isinstance(exc, RateLimited) else "runners_list_failed", repo=repo, status=exc.status)
		booting = {pool: 0 for pool in self.pools}
		idle = {pool: 0 for pool in self.pools}
		alive_names: set[str] = set()
		with self._lock:
			queued = {pool: dict(jobs) for pool, jobs in self.queued.items()}
			runner_seen = set(self.runner_seen)
			for pool, jobs in queued.items():
				if pool in self.warm_pools:
					for job_id in jobs:
						self.demand_seen.setdefault(job_id, (pool, now))
		# Busy runners show where the work is now, even right after a restart,
		# when the job history is still empty. A size-label runner counts for
		# its own `<repo>#<size label>` warm pool.
		# Matched on `<label>-<repo slug>-`, the full name prefix _create gives a
		# size-label droplet, so a size label cannot swallow base runner names.
		busy: dict[str, int] = {}
		for repo, runners in runners_by_repo.items():
			for name, item in (runners or {}).items():
				if not item.get("busy"):
					continue
				pool = next((f"{repo}#{label}" for label in self.size_by_label if name.startswith(f"{label}-{repo_slug(repo)}-")), repo)
				if pool in self.warm_pools:
					busy[pool] = busy.get(pool, 0) + 1
		targets = self._warm_targets(now, busy)
		warm_kept = {pool: 0 for pool in self.warm_pools}
		trial_in_flight = False
		listed_names = {str(droplet.get("name") or "") for droplet in droplets}
		# Before the listed loop's _slow_boot, so a vanished droplet listed again
		# counts as supply in this pass.
		self._track_vanished(listed_names, now)
		# A retired droplet that left the listing another way needs no retry.
		for gone in [item for item in self.retired if item not in listed_names]:
			self.retired.pop(gone, None)
		for gone in [item for item in self.destroy_held_failures if item not in listed_names]:
			self.destroy_held_failures.pop(gone, None)
		for droplet in droplets:
			name = str(droplet.get("name") or "")
			repo = self._droplet_repo(droplet)
			pool = self._droplet_pool(droplet, repo)
			runners = runners_by_repo.get(repo) if repo else None
			runner = (runners or {}).get(name)
			if runner is not None and runner.get("status") == "online":
				self.online_seen.add(name)
			# `ran`: the runner came online or picked up a job at some point. A JIT
			# runner is listed as offline from creation, so a listed runner alone
			# proves nothing.
			ran = name in self.online_seen or name in runner_seen
			age = now - (_epoch(droplet.get("created_at")) or now)
			status = str(droplet.get("status") or "")
			if name in completed_names:
				self._destroy(droplet, "job_completed", summary, alive_names)
				continue
			if name in self.retired:
				self._destroy(droplet, self.retired[name], summary, alive_names)
				continue
			if status == "off":
				if ran:
					self._destroy(droplet, "job_done_powered_off", summary, alive_names)
				elif name in self.created and runner is not None and runner.get("status") == "offline":
					# Still registered and never connected: the self-check powered it off.
					self._boot_outcome(name, False, "boot_failed", droplet=droplet)
					self._destroy(droplet, "boot_failed", summary, alive_names)
				else:
					# The runner is gone (GitHub removes an ephemeral runner after its
					# job), or the droplet is not ours: no boot verdict. With its runner
					# list unread, a droplet of ours that never ran may have failed its
					# boot, so it keeps an unused fallback credit for its replacement.
					self._destroy(droplet, "powered_off", summary, alive_names, keep_credit=name in self.created and runners is None)
				continue
			if age > self.config.max_lifetime_minutes * 60:
				self._destroy(droplet, "max_lifetime", summary, alive_names)
				continue
			if repo is None or pool is None or runners is None:
				# Unknown repository or its runner list failed: only the lifetime
				# rule applies this pass; the droplet still counts against the cap.
				alive_names.add(name)
				continue
			if not ran:
				limit = self.config.register_timeout_seconds
				if name in self.created:
					limit = min(limit, self.config.boot_timeout_seconds)
				if age > limit:
					if name not in self.created and runner is None:
						# Inherited from before a restart, so `ran` (in memory) is
						# unknown. Its JIT runner was listed from the moment it was
						# generated; gone now means GitHub removed it after its job,
						# and the droplet is between job end and power-off.
						self._destroy(droplet, "runner_gone", summary, alive_names)
						continue
					if name in self.created:
						self._boot_outcome(name, False, "register_timeout", droplet=droplet)
					self._destroy(droplet, "register_timeout", summary, alive_names)
					continue
				# About 1-2% of droplets never boot (issue #11969). Past the slow
				# end of a normal boot this one stops counting as supply, so a
				# replacement starts beside it; it is still used if it comes online.
				if not self._slow_boot(name, now):
					booting[pool] += 1
				else:
					self._credit_slow_boot(name, now)
				alive_names.add(name)
				# A CI droplet's boot never resolves the consumer trial (issue #11568).
				if name in self.created and self.breaker.state == HALF_OPEN and self._ci_boot_run(name) is None:
					trial_in_flight = True
				continue
			if name in self.created:
				self._boot_outcome(name, True, "registered", droplet=droplet)
				if name in self.slow_credited:
					self._drop_credit({name})
					self.slow_credited.discard(name)
			elif self._ci_droplet_run(name) is not None:
				# Inherited from before a restart: no boot verdict, but its run has a
				# booted droplet, so a later CI boot failure must not reroute the run.
				self._ci_state(self._ci_droplet_run(name), now)["booted"] = True
			alive_names.add(name)
			if runner is not None and runner.get("status") == "online" and not runner.get("busy"):
				if not queued.get(pool) and warm_kept.get(pool, 0) < targets.get(pool, 0):
					# warm_recycled: replaced by a fresh one below, so a job never lands
					# on a droplet near max_lifetime. One retire attempt per pass, so a
					# refused runner delete costs one call and one destroy_held line.
					warm_reason = "warm_recycled" if age > self.config.warm_max_age_minutes * 60 else ("warm_stale" if now - age < self.process_started else "")
					if warm_reason and self._retire_idle(droplet, repo, runner, warm_reason, summary, alive_names):
						continue
					warm_kept[pool] = warm_kept.get(pool, 0) + 1
					self.idle_since.pop(name, None)
					idle[pool] += 1
					continue
				if not queued.get(pool):
					first_idle = self.idle_since.setdefault(name, now)
					if now - first_idle > self.config.register_timeout_seconds:
						if self._retire_idle(droplet, repo, runner, "idle", summary, alive_names):
							continue
				else:
					self.idle_since.pop(name, None)
				idle[pool] += 1
			else:
				self.idle_since.pop(name, None)
				# Busy (or not online): like a 422, restart the refused-delete count.
				self.destroy_held_failures.pop(name, None)
		# Droplets this process created that the tag listing does not show yet
		# (DigitalOcean's list can lag a create): booting supply, and their JIT
		# runners are not orphans.
		for name, (created_at, pool) in list(self.created.items()):
			if name in listed_names:
				continue
			if now - created_at < self.config.register_timeout_seconds:
				alive_names.add(name)
				# Past the spare age it is no supply either (issue #11969), as when listed.
				if not self._slow_boot(name, now):
					booting[pool] = booting.get(pool, 0) + 1
				if self.breaker.state == HALF_OPEN and self._ci_boot_run(name) is None:
					trial_in_flight = True
			else:
				self.created.pop(name, None)
				self.log("create_lost", droplet=name, repo=self._pool_repo(pool))
		self._delete_orphan_runners(runners_by_repo, alive_names)
		live_by_repo: dict[str, int] = {}
		for droplet in droplets:
			name = str(droplet.get("name") or "")
			repo = self._droplet_repo(droplet)
			if repo and name in alive_names:
				live_by_repo[repo] = live_by_repo.get(repo, 0) + 1
		for name, (_created_at, pool) in self.created.items():
			if name in alive_names and name not in listed_names:
				live_by_repo[self._pool_repo(pool)] = live_by_repo.get(self._pool_repo(pool), 0) + 1
		created_before = summary["created"]
		allowed_left = self._create_for_demand(queued, booting, idle, runners_by_repo, len(alive_names), trial_in_flight, now, summary, live_by_repo, targets)
		if self.ci_repo:
			name_repo = {str(droplet.get("name") or ""): self._droplet_repo(droplet) for droplet in droplets}
			for name, (_created_at, pool) in self.created.items():
				name_repo.setdefault(name, self._pool_repo(pool))
			self._reconcile_ci(
				now, summary, alive_names, name_repo, runner_seen, runners_by_repo.get(self.ci_repo),
				allowed_left, len(alive_names) + summary["created"] - created_before,
			)
			self._ci_apply_8gb_escalations()
		self.last_pass_completed = self.clock()
		return summary

	def _droplet_repo(self, droplet: dict[str, Any]) -> str | None:
		for tag in droplet.get("tags") or []:
			if isinstance(tag, str) and tag.startswith(REPO_TAG_PREFIX):
				return self.repo_by_slug.get(tag[len(REPO_TAG_PREFIX):])
		return None

	def _droplet_pool(self, droplet: dict[str, Any], repo: str | None) -> str | None:
		"""The pool a droplet serves: its repository, plus its size label if tagged with one."""
		if repo is None:
			return None
		for tag in droplet.get("tags") or []:
			if isinstance(tag, str) and tag.startswith(LABEL_TAG_PREFIX):
				label = tag[len(LABEL_TAG_PREFIX):]
				# A label no longer configured: no pool serves it, so only the
				# lifetime rule applies (it counts against the cap until then).
				return self._pool(repo, label) if label in self.size_by_label else None
		return repo

	def _track_vanished(self, listed_names: set[str], now: float) -> None:
		"""Find own droplets DigitalOcean accepted but no longer (or never) lists.

		They stop counting as supply (_slow_boot) but keep their cap slot until
		create_lost, so one that shows up after all is used and never duplicated
		beyond its one replacement.
		"""
		missing = {name for name in self.created if name not in listed_names}
		self.unlisted_since = {name: self.unlisted_since.get(name, now) for name in missing}
		self.created_in = {name: where for name, where in self.created_in.items() if name in self.created}
		self.slow_credited &= set(self.created)
		# A vanished droplet listed again needs no replacement: drop its unused credit.
		returned = {name for name in self.vanished if name in listed_names}
		if returned:
			# A droplet whose credit was still unused may earn one again (still slow);
			# one whose credit a replacement used keeps its mark, so it gets no second.
			unused = {credit[1] for entries in self.vanished_credits.values() for credit in entries} & returned
			self._drop_credit(returned)
			self.slow_credited -= unused
		self.vanished &= missing
		for name, since in self.unlisted_since.items():
			if name in self.vanished or now - since < UNLISTED_SECONDS:
				continue
			self.vanished.add(name)
			size, region = self.created_in.get(name, ("", ""))
			self.log("droplet_vanished", droplet=name, repo=self._pool_repo(self.created[name][1]), size=size or None, region=region or None)
			if size and not region and self._fallback_region() and name not in self.slow_credited:
				self.slow_credited.add(name)
				self.vanished_credits.setdefault(size, []).append((now, name, "vanished"))

	def _credit_slow_boot(self, name: str, now: float) -> None:
		"""Send the replacement of a slow main-region droplet to the fallback region, once.

		Slow boots come in batches when the main region's hosts are overloaded, so a
		replacement there is likely to be slow too.
		"""
		self.slow_credited &= set(self.created)
		size, region = self.created_in.get(name, ("", ""))
		if name in self.slow_credited or not size or region or not self._fallback_region():
			return
		self.slow_credited.add(name)
		self.vanished_credits.setdefault(size, []).append((now, name, "slow_boot"))

	def _drop_credit(self, names: set[str]) -> None:
		"""These droplets need no replacement after all: drop their unused credits."""
		self.vanished_credits = {size: [credit for credit in entries if credit[1] not in names] for size, entries in self.vanished_credits.items()}

	def _fallback_region(self) -> str:
		"""The usable fallback region, or "" when there is none."""
		fallback = self.config.fallback_region
		return fallback if fallback != self.config.region and self.config.fallback_vpc_uuid else ""

	def _slow_boot(self, name: str, now: float) -> bool:
		"""A droplet this process created is past the slow end of a normal boot, or vanished."""
		if name in self.vanished:
			return True
		# A spare age at or above the boot or register timeout is inert (config_invalid),
		# also for a created droplet the listing does not show yet.
		if self.config.boot_spare_seconds >= min(self.config.boot_timeout_seconds, self.config.register_timeout_seconds):
			return False
		created = self.created.get(name)
		return created is not None and now - created[0] > self.config.boot_spare_seconds

	def _boot_outcome(self, name: str, success: bool, reason: str, droplet: dict[str, Any] | None = None) -> None:
		if name in self.counted:
			return
		self.counted.add(name)
		# Read and consume the report in one critical section, so a report stored
		# by the HTTP thread cannot land between a read and the pop and be lost.
		with self._lock:
			report = self.boot_reports.pop(name, None)
		detail = None if success else self._boot_detail(report)
		fields: dict[str, Any] = {"result": "ok" if success else "failed", "reason": reason, "droplet": name}
		if not success:
			fields["reported"] = f"{report['result']}:{report['reason']}" if report else "none"
			if report and report["exit_code"] is not None:
				fields["exit_code"] = report["exit_code"]
		# Issue #11969: appended after the fields above (their names and order are
		# contractual), so a per-image failure rate comes from boot lines alone.
		listed = droplet or {}
		fields["image"] = _droplet_image(listed, self.config.image)
		if not success:
			fields["droplet_status"] = str(listed.get("status") or "unknown")
		if not success and reason == "register_timeout":
			if report:
				fields["reachable"] = "skipped"
				fields["probe_skip"] = "reported"
			else:
				reachable, probe_skip = self._boot_probe(listed)
				fields["reachable"] = reachable
				if probe_skip:
					fields["probe_skip"] = probe_skip
		self.log("boot", **fields)
		ci_run = self._ci_droplet_run(name)
		if success and ci_run is not None and name in self.created:
			state = self.ci_runs.setdefault(ci_run, {"first_seen": self.clock()})
			state.setdefault("boot_seconds", []).append(max(0.0, self.clock() - self.created[name][0]))
		ci_boot_run = self._ci_boot_run(name)
		if ci_boot_run is not None:
			# Issue #11568: a CI boot outcome stays out of the shared breaker, so a
			# CI-only image gap never stops consumer droplets.
			self._ci_boot_outcome(name, ci_boot_run, success, report, detail)
			return
		if self.breaker.record(success):
			self.log("breaker_open", reason=reason)
			self.alerter.alert("breaker_open", f"circuit breaker opened after droplet boot failures (last: {reason}; droplet {name} reported: {detail}); no droplet is created until a trial boot succeeds. Rollback: unset PIPELINE_RUNS_ON on the consumers.")

	def _boot_probe(self, droplet: dict[str, Any]) -> tuple[str, str]:
		"""(reachable, probe_skip) for an unreported register_timeout; fails open, never raises.

		The caller destroys the droplet right after, whatever this returns.
		"""
		if not self.config.boot_probe_enabled:
			return "skipped", "disabled"
		if self.boot_probes_this_pass >= BOOT_PROBE_MAX_PER_PASS:
			return "skipped", "pass_cap"
		address = _droplet_public_ipv4(droplet)
		if not address:
			return "skipped", "no_address"
		self.boot_probes_this_pass += 1
		try:
			result = self.boot_probe(address, BOOT_PROBE_PORT, float(self.config.boot_probe_timeout_seconds))
		except Exception:  # noqa: BLE001 - a diagnostic must never block the destroy
			return "error", ""
		return (result if result in BOOT_PROBE_RESULTS else "error"), ""

	def _retire_idle(self, droplet: dict[str, Any], repo: str, runner: dict[str, Any], reason: str, summary: dict[str, int], alive_names: set[str]) -> bool:
		"""Destroy an idle droplet; False if it stays and still counts as idle.

		The runner list is seconds old, so GitHub may have handed the runner a job
		since. Its runner is deleted first: GitHub answers 422 for a busy one, and
		a deleted one gets no job. One API call, which the orphan cleanup made
		later before.
		"""
		name = str(droplet.get("name") or "")
		if self.config.dry_run:
			self._destroy(droplet, reason, summary, alive_names)
			return True
		runner_id = runner.get("id")
		if not isinstance(runner_id, int):
			# Same guard as the orphan cleanup: keep it idle, never abort the pass.
			alive_names.add(name)
			return False
		try:
			self.github.delete_runner(repo, runner_id)
		except ApiError as exc:
			if exc.status != 404:
				self.log("destroy_held", reason=reason, droplet=name, status=exc.status)
				alive_names.add(name)
				if exc.status == 422:
					self.destroy_held_failures.pop(name, None)
					self.idle_since.pop(name, None)
					return True
				failures = self.destroy_held_failures.get(name, 0) + 1
				self.destroy_held_failures[name] = failures
				if failures >= DESTROY_HELD_FAILURES_BEFORE_ALERT:
					self.alerter.alert("destroy_held", f"runner delete refused {failures} times in a row (last HTTP {exc.status}); idle droplets are kept until it succeeds.")
				return False
		self.destroy_held_failures.pop(name, None)
		self.retired[name] = reason
		self._destroy(droplet, reason, summary, alive_names)
		return True

	def _destroy(self, droplet: dict[str, Any], reason: str, summary: dict[str, int], alive_names: set[str], *, keep_credit: bool = False) -> None:
		droplet_id = int(droplet.get("id") or 0)
		name = str(droplet.get("name") or "")
		if self.config.dry_run:
			self.log("dry_run", action="destroy", reason=reason, droplet=name)
			alive_names.add(name)
			return
		try:
			self.do.delete_droplet(droplet_id)
		except ApiError as exc:
			if exc.status != 404:
				# Still running: it counts against the cap until a later pass deletes it.
				alive_names.add(name)
				self.log("destroy_failed", reason=reason, droplet=name, status=exc.status)
				self.alerter.alert("destroy_failed", f"droplet delete failed (HTTP {exc.status}); it is retried every pass and counts against the cap.")
				return
		self.deleted[droplet_id] = self.clock()
		if name in self.slow_credited and not keep_credit and reason in ("job_completed", "job_done_powered_off", "powered_off"):
			# It ran or is gone without a boot failure: its unused credit replaces nothing.
			# A boot failure or timeout keeps it for the replacement.
			self._drop_credit({name})
			self.slow_credited.discard(name)
		ci_run = self._ci_droplet_run(name)
		if ci_run is not None:
			born = self.created[name][0] if name in self.created else _epoch(droplet.get("created_at"))
			state = self.ci_runs.setdefault(ci_run, {"first_seen": self.clock()})
			state["destroyed"] = state.get("destroyed", 0) + 1
			if born is not None:
				state["droplet_seconds"] = state.get("droplet_seconds", 0.0) + max(0.0, self.clock() - born)
			state["last_activity"] = self.clock()
		self.created.pop(name, None)
		self.idle_since.pop(name, None)
		self.retired.pop(name, None)
		boot_counted = name in self.counted
		self.counted.discard(name)
		self.online_seen.discard(name)
		with self._lock:
			self.runner_seen.discard(name)
			if boot_counted:
				# A normal job end also posts runner_exited after the boot verdict;
				# drop it so it does not crowd failure reports out of the bounded store.
				self.boot_reports.pop(name, None)
		summary["destroyed"] += 1
		self.log("destroyed", reason=reason, droplet=name)

	def _process_completions(self, completions: list[tuple[str, dict[str, Any]]]) -> set[str]:
		names: set[str] = set()
		retry_later: list[tuple[str, dict[str, Any]]] = []
		for repo, job in completions:
			runner_name = str(job.get("runner_name") or "")
			if runner_name:
				names.add(runner_name)
			label = self._job_label(job) or self.config.label
			if not (self.config.rerun_enabled and rerun.needs_annotations(job, label=label)):
				continue
			job_id = int(job["id"])
			try:
				annotations = self.github.job_annotations(repo, job_id)
			except ApiError as exc:
				attempts = self.annotation_attempts.get(job_id, 0) + 1
				transient = isinstance(exc, RateLimited) or exc.status == 0 or exc.status >= 500
				if transient and attempts < ANNOTATION_READ_ATTEMPTS:
					self.annotation_attempts[job_id] = attempts
					self.log("rerun_deferred", reason="annotations_failed", repo=repo, job=job_id, status=exc.status, attempt=attempts)
					retry_later.append((repo, job))
					continue
				self.annotation_attempts.pop(job_id, None)
				self.log("rerun_skipped", reason="annotations_failed", repo=repo, job=job_id, status=exc.status)
				continue
			self.annotation_attempts.pop(job_id, None)
			decision = rerun.decide(job, label=label, annotations=annotations)
			if decision == rerun.GIVEN_UP:
				self.log("rerun_skipped", reason="attempt_limit", repo=repo, job=job_id, attempt=job.get("run_attempt"))
				self.alerter.alert(f"rerun_given_up:{repo}", f"{repo} job {job_id} lost its droplet again at attempt {job.get('run_attempt')}; not re-run.")
			elif decision == rerun.RERUN:
				self.pending_reruns.setdefault((repo, job_id), self.clock())
		if retry_later:
			with self._lock:
				self.completions = (retry_later + self.completions)[:MAX_COMPLETIONS]
		return names

	def _process_pending_reruns(self, now: float, summary: dict[str, int]) -> None:
		"""Re-run lost-runner jobs; GitHub accepts a re-run only after the run completed."""
		due = [(key, first) for key, first in self.pending_reruns.items() if now - self.rerun_last_try.get(key, float("-inf")) >= PENDING_RERUN_RETRY_SECONDS]
		for (repo, job_id), first in due[:PENDING_RERUNS_PER_PASS]:
			if self.config.dry_run:
				self.log("dry_run", action="rerun", repo=repo, job=job_id)
				del self.pending_reruns[(repo, job_id)]
				continue
			self.rerun_last_try[(repo, job_id)] = now
			try:
				self.github.rerun_job(repo, job_id)
			except ApiError as exc:
				if now - first > PENDING_RERUN_MAX_SECONDS:
					del self.pending_reruns[(repo, job_id)]
					self.rerun_deferred_logged.discard((repo, job_id))
					self.rerun_last_try.pop((repo, job_id), None)
					self.log("rerun_skipped", reason="rerun_window_expired", repo=repo, job=job_id, status=exc.status)
					self.alerter.alert(f"rerun_given_up:{repo}", f"{repo} job {job_id} lost its droplet and could not be re-run within {PENDING_RERUN_MAX_SECONDS // 3600} h (HTTP {exc.status}).")
				elif (repo, job_id) not in self.rerun_deferred_logged:
					self.rerun_deferred_logged.add((repo, job_id))
					self.log("rerun_deferred", reason="run_not_completed", repo=repo, job=job_id, status=exc.status)
				continue
			del self.pending_reruns[(repo, job_id)]
			self.rerun_deferred_logged.discard((repo, job_id))
			self.rerun_last_try.pop((repo, job_id), None)
			summary["reruns"] += 1
			self.log("rerun", reason="runner_lost", repo=repo, job=job_id)

	def _full_scan(self, now: float) -> None:
		for repo in self.config.repos:
			found_by_pool: dict[str, dict[int, float]] = {self._pool(repo, label): {} for label in self.labels}
			complete = True
			for status in ("queued", "in_progress"):
				try:
					runs = self.github.list_runs(repo, status=status, per_page=self.config.scan_max_runs)
				except ApiError as exc:
					complete = False
					self.log("scan_incomplete", repo=repo, status_filter=status, http=exc.status)
					break
				if len(runs) >= self.config.scan_max_runs:
					# A full page may hide older runs: a partial scan only adds jobs.
					complete = False
					self.log("scan_incomplete", repo=repo, status_filter=status, reason="page_full")
				for run in runs[: self.config.scan_max_runs]:
					try:
						jobs = self.github.list_run_jobs(repo, int(run.get("id") or 0))
					except ApiError as exc:
						complete = False
						self.log("scan_incomplete", repo=repo, run=run.get("id"), http=exc.status)
						continue
					if len(jobs) >= RUN_JOBS_PAGE_SIZE:
						complete = False
					for job in jobs:
						label = self._job_label(job)
						if job.get("status") == "queued" and label is not None and isinstance(job.get("id"), int):
							found_by_pool[self._pool(repo, label)][int(job["id"])] = _epoch(job.get("created_at")) or now
			with self._lock:
				for pool, found in found_by_pool.items():
					# A job that started while the scan read it as queued stays out.
					found = {job_id: first_seen for job_id, first_seen in found.items() if job_id not in self.started}
					known = self.queued.get(pool, {})
					if complete:
						fresh = {job_id: first_seen for job_id, first_seen in known.items() if job_id not in found and self.webhook_seen.get(job_id, 0.0) >= now - SCAN_GRACE_SECONDS}
						self.queued[pool] = {job_id: known.get(job_id, first_seen) for job_id, first_seen in found.items()} | fresh
						for job_id in set(known) - set(self.queued[pool]):
							self.webhook_seen.pop(job_id, None)
					else:
						# A partial scan may only add jobs, never drop them.
						for job_id, first_seen in found.items():
							known.setdefault(job_id, first_seen)
						self.queued[pool] = known
		if self.ci_repo:
			self._full_scan_ci(now)
		self.last_full_scan = now

	def _delete_orphan_runners(self, runners_by_repo: dict[str, dict[str, dict[str, Any]] | None], alive_names: set[str]) -> None:
		budget = ORPHAN_RUNNER_DELETES_PER_PASS
		prefix = f"{self.config.label}-"
		for repo, runners in runners_by_repo.items():
			for name, runner in (runners or {}).items():
				if budget <= 0:
					return
				if not name.startswith(prefix) or name in alive_names or name in self.created or runner.get("status") != "offline" or not isinstance(runner.get("id"), int):
					continue
				budget -= 1
				if self.config.dry_run:
					self.log("dry_run", action="delete_runner", repo=repo, runner=name)
					continue
				try:
					self.github.delete_runner(repo, int(runner["id"]))
					self.log("runner_deleted", reason="orphan", repo=repo, runner=name)
				except ApiError as exc:
					self.log("runner_delete_failed", repo=repo, runner=name, status=exc.status)

	def _create_for_demand(self, queued: dict[str, dict[int, float]], booting: dict[str, int], idle: dict[str, int], runners_by_repo: dict[str, Any], live: int, trial_in_flight: bool, now: float, summary: dict[str, int], live_by_repo: dict[str, int] | None = None, targets: dict[str, int] | None = None) -> int | None:
		"""Create consumer droplets (queued jobs, then the warm pool); returns the breaker allowance left for CI (None: no limit)."""
		allowed = self.breaker.creates_allowed(trial_in_flight=trial_in_flight)
		capacity = max(0, self.config.max_droplets - live)
		made: dict[str, int] = {}
		repo_left: dict[str, int | None] = {}
		order = sorted(self.pools, key=lambda pool: min(queued.get(pool, {}).values(), default=now))
		for pool in order:
			demand = len(queued.get(pool, {}))
			if demand == 0:
				continue
			repo = self._pool_repo(pool)
			want = demand - booting[pool] - idle[pool]
			oldest_queued = min(queued[pool].values())
			if want <= 0 and booting[pool] == 0 and idle[pool] > 0 and now - oldest_queued > IDLE_STALL_SECONDS and now - self.idle_stall_at.get(pool, float("-inf")) > IDLE_STALL_SECONDS:
				self.idle_stall_at[pool] = now
				self.log("idle_stall", repo=repo, pool=pool, queued_seconds=int(now - oldest_queued), idle=idle[pool])
				want = 1
			created_here = 0
			per_repo = self.config.max_droplets_per_repo
			if repo in repo_left:
				repo_capacity = repo_left[repo]
			else:
				repo_capacity = max(0, per_repo - (live_by_repo or {}).get(repo, 0)) if per_repo else None
			if want > 0 and runners_by_repo.get(repo) is None:
				self.log("skipped", reason="runners_unknown", repo=repo, wanted=want)
				want = 0
			if want > 0 and allowed == 0:
				self.log("skipped", reason="breaker_open", repo=repo, wanted=want)
				want = 0
			while want > 0 and capacity > 0 and (allowed is None or allowed > 0) and (repo_capacity is None or repo_capacity > 0):
				tracked_before = len(self.created)
				if not self._create(pool, now):
					if len(self.created) > tracked_before:
						# Ambiguous create (no response): the droplet may exist, so it
						# holds a cap slot and the half-open trial for the rest of the pass.
						capacity -= 1
						if repo_capacity is not None:
							repo_capacity -= 1
						if allowed is not None:
							allowed -= 1
						# It is booting supply (as the next pass counts it), so the
						# queued_without_supply check below must not page for it.
						booting[pool] += 1
						# It covers one job, so the cap_reached check below only counts
						# jobs the cap really leaves without a droplet.
						want -= 1
					break
				want -= 1
				capacity -= 1
				if repo_capacity is not None:
					repo_capacity -= 1
				created_here += 1
				summary["created"] += 1
				if allowed is not None:
					allowed -= 1
			made[pool] = created_here
			repo_left[repo] = repo_capacity
			if want > 0 and repo_capacity == 0 and capacity > 0:
				self.log("skipped", reason="repo_cap_reached", repo=repo, wanted=want, cap=per_repo)
				self.alerter.alert(f"repo_cap_reached:{repo}", f"{repo} reached its cap of {per_repo} droplets; its do-runner jobs wait in GitHub's queue.")
			if want > 0 and capacity == 0:
				self.log("skipped", reason="cap_reached", repo=repo, wanted=want, cap=self.config.max_droplets)
				self.alerter.alert("cap_reached", f"droplet cap of {self.config.max_droplets} reached; do-runner jobs wait in GitHub's queue.")
			oldest = min(queued.get(pool, {}).values(), default=now)
			if booting[pool] == 0 and created_here == 0 and repo_capacity != 0 and now - oldest > self.config.queue_alert_minutes * 60:
				oldest = self._oldest_still_queued(pool, queued.get(pool, {}), now)
			if booting[pool] == 0 and created_here == 0 and repo_capacity != 0 and now - oldest > self.config.queue_alert_minutes * 60:
				self.alerter.alert(f"queued_without_supply:{pool}", f"{repo} has {self._pool_label(pool)} jobs queued for {int((now - oldest) // 60)} min with no droplet booting for them (a boot older than RUNNER_SCALER_BOOT_SPARE_SECONDS does not count). Rollback: unset PIPELINE_RUNS_ON on {repo}.")

		# Warm pool, after every queued job had its turn: top each repository up
		# to its target of spare (booting or idle, not needed by a queued job)
		# droplets with what the caps and the breaker leave. No alerts: a short
		# pool only means the next job waits for a boot.
		for pool in self.warm_pools:
			repo = self._pool_repo(pool)
			target = (targets or {}).get(pool, 0)
			if target <= 0 or runners_by_repo.get(repo) is None:
				continue
			spare = booting[pool] + idle[pool] + made.get(pool, 0) - len(queued.get(pool, {}))
			want = target - max(0, spare)
			per_repo = self.config.max_droplets_per_repo
			if repo in repo_left:
				repo_capacity = repo_left[repo]
			else:
				repo_capacity = max(0, per_repo - (live_by_repo or {}).get(repo, 0)) if per_repo else None
			while want > 0 and capacity > 0 and (allowed is None or allowed > 0) and (repo_capacity is None or repo_capacity > 0):
				tracked_before = len(self.created)
				ok = self._create(pool, now, warm=True)
				if ok or len(self.created) > tracked_before:
					capacity -= 1
					if repo_capacity is not None:
						repo_capacity -= 1
					if allowed is not None:
						allowed -= 1
				if not ok:
					break
				want -= 1
				summary["created"] += 1
			# Size-label pools share their repository's cap.
			repo_left[repo] = repo_capacity
		return allowed

	def _warm_targets(self, now: float, busy: dict[str, int] | None = None) -> dict[str, int]:
		"""Per-pool warm droplets (a consumer repository, or `<repo>#<size label>`):
		warm_pool split by each pool's share of do-runner jobs first seen queued in the last warm_window_minutes
		plus its runners busy now (largest remainder). An empty window keeps the last split, so a quiet
		spell does not drain the pool."""
		pool = self._warm_pool_size(now)
		if pool <= 0:
			return {}
		window = max(self.config.warm_window_minutes, self.config.warm_rate_window_minutes) * 60
		with self._lock:
			for job_id, (_repo, seen) in list(self.demand_seen.items()):
				if now - seen > window:
					del self.demand_seen[job_id]
			counts: dict[str, int] = {}
			for repo, _seen in self.demand_seen.values():
				counts[repo] = counts.get(repo, 0) + 1
		for repo, n in (busy or {}).items():
			if n > 0:
				counts[repo] = counts.get(repo, 0) + n
		if not counts:
			if sum(self.warm_last.values()) != pool:
				self.warm_last = self._split(pool, {repo: 1 for repo in self.warm_last}) if self.warm_last else {}
			return dict(self.warm_last)
		targets = self._split(pool, counts)
		if targets != self.warm_last:
			self.log("warm_targets", pool=pool, targets=",".join(f"{repo}:{n}" for repo, n in sorted(targets.items())))
		self.warm_last = targets
		return dict(targets)

	@staticmethod
	def _split(pool: int, counts: dict[str, int]) -> dict[str, int]:
		"""pool split by counts, largest remainder; repositories at 0 dropped."""
		total = sum(counts.values())
		if pool <= 0 or total <= 0:
			return {}
		quotas = {repo: pool * count / total for repo, count in counts.items()}
		targets = {repo: int(quota) for repo, quota in quotas.items()}
		rest = pool - sum(targets.values())
		for repo in sorted(quotas, key=lambda r: (-(quotas[r] - targets[r]), -counts[r], r))[:rest]:
			targets[repo] += 1
		return {repo: n for repo, n in targets.items() if n > 0}

	def _warm_pool_size(self, now: float) -> int:
		"""warm_pool, or with warm_pool_max above it, the jobs expected to arrive
		while a droplet boots (arrivals over warm_rate_window_minutes x
		warm_boot_minutes x warm_headroom_percent), clamped to
		[warm_pool, warm_pool_max]."""
		floor, ceiling = self.config.warm_pool, self.config.warm_pool_max
		if ceiling <= floor:
			return floor
		window = self.config.warm_rate_window_minutes * 60
		with self._lock:
			arrivals = sum(1 for _repo, seen in self.demand_seen.values() if now - seen <= window)
		expected = arrivals * self.config.warm_boot_minutes * self.config.warm_headroom_percent
		size = -(-expected // (self.config.warm_rate_window_minutes * 100))
		return max(floor, min(ceiling, size))

	def _oldest_still_queued(self, pool: str, jobs: dict[int, float], now: float) -> float:
		"""Re-read the overdue jobs before paging; drop the ones that already started.

		A job's in_progress/completed webhook can miss this process (it went to the
		instance a deploy was replacing) while the startup scan, reading GitHub a
		moment late, still lists it as queued: a ghost the next full scan would
		drop. A lookup that fails keeps the job, so a real outage still pages.
		"""
		repo = self._pool_repo(pool)
		threshold = now - self.config.queue_alert_minutes * 60
		oldest = now
		checked = 0
		rate_limited = False
		for checked_id, checked_at in list(self.stale_checked.items()):
			if now - checked_at >= STALE_CHECK_RETRY_SECONDS:
				del self.stale_checked[checked_id]
		for job_id, first_seen in sorted(jobs.items(), key=lambda item: item[1]):
			if first_seen >= threshold or checked >= STALE_CHECKS_PER_PASS or rate_limited or job_id in self.stale_checked:
				oldest = min(oldest, first_seen)
				continue
			checked += 1
			self.stale_checked[job_id] = now
			try:
				status = str(self.github.get_job(repo, job_id).get("status") or "")
			except RateLimited as exc:
				# Stop for this pass: more lookups would only spend the budget the
				# runner lists need. The job counts as still queued, so it pages.
				self.log("stale_check_failed", repo=repo, job=job_id, status=exc.status, reason="rate_limited")
				rate_limited = True
				oldest = min(oldest, first_seen)
				continue
			except ApiError as exc:
				self.log("stale_check_failed", repo=repo, job=job_id, status=exc.status)
				status = "queued"
			if status in ("in_progress", "completed"):
				with self._lock:
					self.queued.get(pool, {}).pop(job_id, None)
					self.webhook_seen.pop(job_id, None)
					self.started[job_id] = now
				self.log("stale_dropped", repo=repo, job=job_id, job_status=status)
				continue
			oldest = min(oldest, first_seen)
		return oldest

	def _create_droplet_in_a_region(self, *, repo: str, name: str, size: str, tags: list[str], user_data: str) -> str:
		"""Create the droplet and return the fallback region's slug, or "" for the main region.

		The fallback region is used after a refusal because the size is sold out,
		and once for each droplet of this size that vanished from the main region
		(_track_vanished) or is slow to boot there (_credit_slow_boot).
		Any other error, a transport failure included, is raised: DigitalOcean may
		have accepted that create, and a second one would be a duplicate.
		"""
		spec = {"name": name, "size": size, "image": self.config.image, "tags": tags, "user_data": user_data, "ssh_keys": self.config.ssh_keys}
		fallback = self._fallback_region()
		self.last_create_region = ""
		credits = [credit for credit in self.vanished_credits.pop(size, []) if self.clock() - credit[0] < VANISHED_CREDIT_SECONDS]
		if credits and fallback:
			self.vanished_credits[size] = credits[1:]
			# No refused=: the main region refused nothing here.
			self.log("region_fallback", reason=credits[0][2], repo=repo, droplet=name, size=size, region=fallback)
			try:
				self.last_create_region = fallback
				self.do.create_droplet(region=fallback, vpc_uuid=self.config.fallback_vpc_uuid, **spec)
				return fallback
			except ApiError as exc:
				# A transient error (429, a 403 RateLimited, 5xx) keeps the credit for
				# the next try. A transport failure (status 0) uses it up: the fallback
				# may have accepted that create. Any other status (422, other 4xx) is a
				# definite refusal: the main region is tried at once, with no duplicate risk.
				if isinstance(exc, RateLimited) or exc.status == 429 or exc.status >= 500:
					self.vanished_credits.setdefault(size, []).insert(0, credits[0])
					raise
				if not exc.status:
					raise
				self.log("region_fallback_refused", reason=credits[0][2], repo=repo, droplet=name, size=size, region=fallback, status=exc.status)
				# Refused there: the main region gets its normal try, without the fallback.
				fallback = ""
		try:
			self.last_create_region = ""
			self.do.create_droplet(region=self.config.region, vpc_uuid=self.config.vpc_uuid, **spec)
			return ""
		except ApiError as exc:
			if exc.status != 422 or SIZE_SOLD_OUT not in exc.message.lower() or not fallback:
				raise
			self.log("region_fallback", repo=repo, droplet=name, size=size, region=fallback, refused=self.config.region)
		self.last_create_region = fallback
		self.do.create_droplet(region=fallback, vpc_uuid=self.config.fallback_vpc_uuid, **spec)
		return fallback

	def _create(self, pool: str, now: float, warm: bool = False, *, ci_run: int | None = None, ci_size: str = "") -> bool:
		repo = self._pool_repo(pool)
		slug = repo_slug(repo)
		if ci_run is not None and ci_size == CI_SMALL_SIZE_KEY:
			# A CI job measured to fit 4 GB: the run's own -4gb label.
			name = f"{CI_DROPLET_PREFIX}{ci_run}-{CI_SMALL_SIZE_KEY}-{self.new_suffix()}"
			label, size, profile = f"{CI_LABEL_PREFIX}{ci_run}-{CI_SMALL_SIZE_KEY}", self.config.ci_small_droplet_size, "ci-4gb"
		elif ci_run is not None:
			# A coding-workflows final-CI droplet (issue #11421): the run's own label.
			name = f"{CI_DROPLET_PREFIX}{ci_run}-{self.new_suffix()}"
			label, size, profile = f"{CI_LABEL_PREFIX}{ci_run}", self.config.ci_droplet_size, "ci"
		else:
			label = self._pool_label(pool)
			size, profile = self.size_by_label.get(label, self.config.droplet_size), "consumer"
			name = f"{label}-{slug}-{self.new_suffix()}"
		if self.config.dry_run:
			self.log("dry_run", action="create", repo=repo, droplet=name)
			return True
		try:
			runner_id, jit_config = self.github.generate_jit_config(repo, name=name, label=label)
		except ApiError as exc:
			self.log("create_failed", reason="jit_config_failed", repo=repo, status=exc.status)
			return False
		try:
			report_url = f"{self.config.public_url}{BOOT_REPORT_PATH}" if self.config.public_url and self.config.webhook_secret else ""
			user_data = render_user_data(
				self.user_data_template,
				jit_config,
				report_url=report_url,
				report_token=boot_report_token(self.config.webhook_secret, name) if report_url else "",
				profile=profile,
			)
			region = self._create_droplet_in_a_region(
				repo=repo,
				name=name,
				size=size,
				tags=[DROPLET_TAG, f"{REPO_TAG_PREFIX}{slug}"] + ([f"{LABEL_TAG_PREFIX}{label}"] if label in self.size_by_label else []),
				user_data=user_data,
			)
		except (ApiError, ValueError) as exc:
			status = exc.status if isinstance(exc, ApiError) else 0
			if isinstance(exc, ApiError) and status == 0:
				# Transport failure: DigitalOcean may have accepted the create. Keep the
				# JIT runner and count the droplet as booting; if the tag listing never
				# shows it, it is dropped as create_lost after the register timeout and
				# its offline runner is then deleted as an orphan.
				self.created[name] = (now, pool)
				# The region the create was sent to: if a main-region droplet never
				# shows up its replacement may go to the fallback region.
				self.created_in[name] = (size, self.last_create_region)
				self.log("create_failed", reason="droplet_create_ambiguous", repo=repo, droplet=name, status=status)
				self.alerter.alert("do_api_error", f"droplet create for {repo} got no response; counted as booting until it shows up or times out.")
				return False
			detail = exc.message if isinstance(exc, ApiError) else type(exc).__name__
			self.log("create_failed", reason="droplet_create_failed", repo=repo, droplet=name, status=status, detail=detail)
			self.alerter.alert("do_api_error", f"droplet create failed for {repo} (HTTP {status}: {detail}).")
			try:
				self.github.delete_runner(repo, runner_id)
			except ApiError:
				pass
			return False
		self.created[name] = (now, pool)
		self.created_in[name] = (size, region)
		if warm:
			self.log("created", repo=repo, droplet=name, size=size, warm=1, label=label if label in self.size_by_label else None, region=region or None)
		else:
			self.log("created", repo=repo, droplet=name, size=size, label=label if label in self.size_by_label else None, region=region or None)
		return True

	# --- self-hosted final CI of coding-workflows (issue #11421) ---------------

	def ci_overflow_status(self) -> dict[str, Any]:
		"""GET /ci-overflow: how long the CI repository's oldest GitHub-hosted job has been queued.

		The final-CI dispatcher asks for droplets only while this passes its
		threshold (GitHub-hosted runners first, droplets as overflow).
		age_seconds is how old the reading is (-1: no scan yet); a caller
		treats a stale reading as unknown.
		"""
		now = self.clock()
		oldest = self.ci_hosted_oldest
		checked = self.ci_hosted_checked_at
		return {
			"hosted_oldest_queued_seconds": int(max(0.0, now - oldest)) if oldest is not None and checked else 0,
			"age_seconds": int(now - checked) if checked else -1,
			"overflow": bool(self.ci_overflow_on),
			"ci_repo": self.ci_repo,
			"complete": int(self.ci_hosted_complete) if checked else 0,
		}

	def _ci_droplet_run(self, name: str) -> int | None:
		if not self.ci_repo:
			return None
		match = CI_DROPLET_RE.match(name)
		return int(match.group(1)) if match else None

	def _ci_boot_run(self, name: str) -> int | None:
		"""The CI run a droplet this process created for the CI repository serves, else None.

		The created pool must be the CI repository: a consumer repository whose
		slug looks like `ci-<digits>` makes names that match CI_DROPLET_RE, and
		its boots must still feed the breaker.
		"""
		run_id = self._ci_droplet_run(name)
		created = self.created.get(name)
		if run_id is None or created is None or self._pool_repo(created[1]) != self.ci_repo:
			return None
		return run_id

	def _ci_boot_outcome(self, name: str, run_id: int, success: bool, report: dict[str, Any] | None, detail: str | None) -> None:
		"""Drive the CI boot gate (issue #11568): reroute on failure, pause CI admission after the limit."""
		now = self.clock()
		if success:
			if self.ci_boot_paused_until or self.ci_boot_trial_run is not None or self.ci_boot_failures >= self.config.ci_boot_failure_limit:
				self.log("ci_boot_resumed", run=run_id, failures=self.ci_boot_failures)
			self.ci_boot_failures = 0
			self.ci_boot_paused_until = 0.0
			self.ci_boot_trial_run = None
			return
		self.ci_boot_failures += 1
		reported = str(report["reason"]) if report else "none"
		# A run with a booted droplet (one this process saw register, or one
		# inherited from before a restart that registered) keeps running: one
		# failed boot must not cancel jobs already running on healthy droplets.
		# Its queued job waits for a replacement, which _reconcile_ci holds back
		# during an active pause (queue_timeout reroutes it once overdue).
		run_state = self.ci_runs.get(run_id) or {}
		reroute_reason = "ci_parity_failed" if reported.startswith("ci_parity_") else "boot_failed"
		# Issue #11969: a spare started beside this slow boot (created for the run
		# after this droplet passed the spare age) whose own boot has no verdict
		# yet keeps the run; a droplet created alongside it does not, and a parity
		# failure still reroutes. If the spare fails too, its outcome reroutes:
		# one hold per run, so a spare's own spare never holds it again, and the
		# spare must have the failed droplet's size to take its job.
		failed_created_at = self.created.get(name, (now, ""))[0]
		failed_size = self._ci_droplet_size(name)
		spare_pending = reroute_reason == "boot_failed" and run_id in self.ci_runs and not run_state.get("spare_hold_used") and any(
			other != name and other not in self.counted and self._ci_boot_run(other) == run_id
			and self._ci_droplet_size(other) == failed_size
			and other_created_at > failed_created_at + self.config.boot_spare_seconds
			for other, (other_created_at, _other_pool) in self.created.items()
		)
		if spare_pending and not (run_state.get("boot_seconds") or run_state.get("booted")):
			run_state["spare_hold_used"] = True
		if not (run_state.get("boot_seconds") or run_state.get("booted") or spare_pending):
			with self._lock:
				queued_jobs = len(self.ci_queued.get(run_id, {}))
			self._ci_reroute(run_id, reroute_reason, queued_jobs, now)
		elif run_state.get("reserve_used"):
			# The failed droplet ran no job: its job's replacement uses up the reservation instead.
			run_state["reserve_used"] -= 1
		if self.ci_boot_failures < self.config.ci_boot_failure_limit or now < self.ci_boot_paused_until:
			# Below the limit, or already paused: count only (one alert per pause).
			return
		pause = self.config.ci_boot_pause_minutes
		self.ci_boot_paused_until = now + pause * 60
		self.ci_boot_trial_run = None
		self.log("ci_boot_paused", failures=self.ci_boot_failures, pause_minutes=pause, reason=reported)
		self.alerter.alert("ci_boot_paused", f"{self.ci_boot_failures} CI droplet boots failed in a row (droplet {name} reported: {detail}); new final-CI runs go to GitHub-hosted runners for {pause} min, then one trial run is admitted. Consumer droplets are unaffected.")

	def _ci_boot_gate_blocks(self, run_id: int, now: float) -> bool:
		"""True while CI admission is paused, or another trial run is still in flight after the pause."""
		if now < self.ci_boot_paused_until:
			return True
		if self.ci_boot_failures < self.config.ci_boot_failure_limit:
			return False
		trial = self.ci_boot_trial_run
		if trial is not None and trial != run_id:
			trial_state = self.ci_runs.get(trial)
			if trial_state is not None and not trial_state.get("rerouted"):
				return True
			# A trial rerouted early (a ci_parity_* report) still blocks until its
			# droplets' boot verdicts are counted, so no second trial boots on an
			# image that just failed. Destroyed droplets leave self.created.
			if any(self._ci_boot_run(name) == trial and name not in self.counted for name in self.created):
				return True
		# The caller claims the trial slot (ci_boot_trial) only once the run is admitted.
		return False

	def _ci_reroute_on_parity_reports(self, now: float, name_repo: dict[str, str | None] | None = None) -> None:
		"""Reroute a run as soon as one of its droplets reports `ci_parity_*` (issue #11568).

		The report is read, not consumed: _boot_outcome still takes it when the
		droplet powers off, for the `boot` line and the failure count.
		A droplet this process created maps to its run through _ci_boot_run. One
		inherited from before a restart maps through its repository tag
		(name_repo), but only to a run this process has validated and admitted,
		so a run already rerouted before the restart (attempt 2 on hosted
		runners) is never cancelled. Its boot still never feeds any count.
		"""
		with self._lock:
			names = [name for name, report in self.boot_reports.items() if str(report.get("reason") or "").startswith("ci_parity_")]
		for name in names:
			run_id = self._ci_boot_run(name)
			if run_id is None and name not in self.created and (name_repo or {}).get(name) == self.ci_repo:
				inherited_run = self._ci_droplet_run(name)
				if inherited_run is not None and (self.ci_runs.get(inherited_run) or {}).get("admitted"):
					run_id = inherited_run
			if run_id is None or (self.ci_runs.get(run_id) or {}).get("rerouted"):
				continue
			with self._lock:
				queued_jobs = len(self.ci_queued.get(run_id, {}))
			self._ci_reroute(run_id, "ci_parity_failed", queued_jobs, now)

	@staticmethod
	def _ci_droplet_size(name: str) -> str:
		match = CI_DROPLET_RE.match(name)
		return (match.group(2) or "") if match else ""

	def _ci_state(self, run_id: int, now: float) -> dict[str, Any]:
		return self.ci_runs.setdefault(run_id, {"first_seen": now, "last_activity": now})

	@staticmethod
	def _ci_run_problem(run: dict[str, Any], run_id: int, ci_repo: str) -> str:
		if run.get("id") != run_id:
			return "run_id_mismatch"
		kind = ci_run_kind(run)
		if kind is None:
			return "wrong_path"
		if not ci_run_event_ok(kind, run.get("event")):
			return "wrong_event"
		if run.get("run_attempt") != 1:
			return "rerun_attempt"
		head_repository = run.get("head_repository")
		head_name = head_repository.get("full_name") if isinstance(head_repository, dict) else None
		if not isinstance(head_name, str) or head_name.lower() != ci_repo.lower():
			return "head_repository"
		if kind[0] not in (CI_INTERNAL_KIND, CI_INTEGRATION_KIND) and ci_run_pr(run, kind[0]) is None:
			return "not_final_ci" if kind[0] == "final" else "no_pull"
		if not isinstance(run.get("head_branch"), str) or not run["head_branch"]:
			return "head_branch_missing"
		return ""

	@staticmethod
	def _ci_pull_problem(pull: dict[str, Any], run: dict[str, Any], ci_repo: str) -> str:
		if pull.get("state") != "open":
			return "pr_not_open"
		head = pull.get("head")
		head_repo = head.get("repo") if isinstance(head, dict) else None
		head_name = head_repo.get("full_name") if isinstance(head_repo, dict) else None
		if not isinstance(head_name, str) or head_name.lower() != ci_repo.lower():
			# A fork PR's merge ref never reaches a droplet.
			return "fork_head"
		# A review dispatch runs on the default branch (ci_run_is_review_dispatch).
		if not ci_run_is_review_dispatch(run) and head.get("ref") != run.get("head_branch"):
			return "head_ref_mismatch"
		return ""

	def _ci_validate_run(self, run_id: int, now: float) -> str | None:
		""""ok", "rejected", or None when a read failed (retried next pass, not cached).

		API calls (CLAUDE.md §15): one get_run and one get_pull per run, cached
		in ci_runs for the run's life.
		"""
		state = self.ci_runs.get(run_id)
		if state and state.get("verdict"):
			return str(state["verdict"])
		try:
			run = self.github.get_run(self.ci_repo, run_id)
		except ApiError as exc:
			state = self._ci_state(run_id, now)
			if not state.get("read_failed_logged"):
				state["read_failed_logged"] = True
				self.log("skipped", reason="ci_job_rejected", run=run_id, detail="run_read_failed", status=exc.status)
			return None
		detail = self._ci_run_problem(run, run_id, self.ci_repo)
		pr_number = None
		kind = ""
		if not detail and ci_run_kind(run)[0] in (CI_INTERNAL_KIND, CI_INTEGRATION_KIND):
			# No PR to read: the head repository check above is the fork guard.
			kind = ci_run_kind(run)[0]
		elif not detail:
			kind = ci_run_kind(run)[0]
			pr_number = ci_run_pr(run, kind)
			try:
				pull = self.github.get_pull(self.ci_repo, pr_number)
			except ApiError as exc:
				state = self._ci_state(run_id, now)
				if not state.get("read_failed_logged"):
					state["read_failed_logged"] = True
					self.log("skipped", reason="ci_job_rejected", run=run_id, detail="pr_read_failed", status=exc.status)
				return None
			detail = self._ci_pull_problem(pull, run, self.ci_repo)
		state = self._ci_state(run_id, now)
		if detail:
			state["verdict"] = "rejected"
			self.log("skipped", reason="ci_job_rejected", run=run_id, detail=detail)
			# A quick or review run of this repository whose PR does not qualify
			# (a dispatch for a fork PR, a closed PR) goes to GitHub-hosted
			# runners instead of waiting forever for a label nobody serves.
			if pr_number is not None and kind in ("quick", "review") and detail in ("fork_head", "pr_not_open", "head_ref_mismatch"):
				state["pr"] = pr_number
				state["kind"] = kind
				state["reroute_rejected"] = True
			# An internal run that does not qualify (a fork's run, a re-run
			# attempt) goes to GitHub-hosted runners too.
			run_kind = ci_run_kind(run) if detail != "run_id_mismatch" else None
			if run_kind is not None and run_kind[0] in (CI_INTERNAL_KIND, CI_INTEGRATION_KIND):
				state["kind"] = run_kind[0]
				state["reroute_rejected"] = True
				# A re-run attempt is cancelled here too: the pending reroute must
				# re-run that attempt, not drop it as already re-run.
				if isinstance(run.get("run_attempt"), int):
					state["reroute_attempt"] = run["run_attempt"]
			elif detail != "run_id_mismatch" and ci_run_routed_integration_push(run):
				# ci.yml routed a push of a hand-made orchestrator/project-* name the
				# scaler does not admit: re-run it hosted, like an integration run.
				# GitHub's startsWith ignores case, so this prefix test does too.
				state["kind"] = CI_INTEGRATION_KIND
				state["reroute_rejected"] = True
				if isinstance(run.get("run_attempt"), int):
					state["reroute_attempt"] = run["run_attempt"]
			return "rejected"
		state["verdict"] = "ok"
		state["pr"] = pr_number
		state["kind"] = kind
		return "ok"

	def _ci_release_finished_runs(self, run_id: int, queued: dict[int, dict[int, float]], now: float, ci_live: dict[int, int] | None = None) -> bool:
		"""Give up the unused cap room of admitted full runs that completed; True when any did.

		Only runs the admission `reserved` sum counts (not superseded, with a live
		droplet or recent activity) are read, so True means `reserved` shrank.
		API: one get_run per such run, at most once per CI_RESERVE_CHECK_SECONDS;
		a failed read keeps the room, and a rate limit stops the reads.
		"""
		released = False
		live = ci_live or {}
		superseded = ci_superseded_runs(self.ci_runs)
		for other, state in list(self.ci_runs.items()):
			if other == run_id or not state.get("admitted") or state.get("rerouted") or state.get("finished") or queued.get(other):
				continue
			if other in superseded or not (live.get(other) or now - state.get("last_activity", 0.0) < CI_RUN_RESERVE_GAP_SECONDS):
				continue
			reserve = min(CI_RUN_KIND_RESERVE.get(str(state.get("kind")), CI_RUN_RESERVED_JOBS), self.config.ci_cap)
			unused = reserve - max(live.get(other, 0), state.get("reserve_used", 0))
			if reserve <= CI_RUN_KIND_RESERVE[CI_INTERNAL_KIND] or unused <= 0 or now - state.get("reserve_checked", float("-inf")) < CI_RESERVE_CHECK_SECONDS:
				continue
			state["reserve_checked"] = now
			try:
				run = self.github.get_run(self.ci_repo, other)
			except RateLimited:
				break
			except ApiError:
				continue
			if run.get("id") == other and run.get("status") == "completed":
				state["finished"] = True
				released = True
				self.log("ci_reserve_released", run=other, unused=unused)
		return released

	def _ci_cap_hold(self, run_id: int, need: int, oldest: float, now: float) -> bool:
		"""Whether a run without cap room waits for droplets (no API calls)."""
		full_kinds = ("final", CI_INTEGRATION_KIND)
		state = self.ci_runs[run_id]
		if state.get("kind") not in full_kinds or need > self.config.ci_cap or now - oldest > CI_CAP_HOLD_SECONDS:
			return False
		if now - oldest > CI_CAP_HOLD_MIN_SECONDS and not self.ci_overflow_on and not any(
			now - at <= CI_CAP_HOLD_AFTER_REROUTE_SECONDS and (self.ci_runs.get(other) or {}).get("kind") in full_kinds
			for other, at in self.ci_cap_reroutes.items()
		):
			return False
		if not state.get("cap_held"):
			state["cap_held"] = True
			self.log("ci_cap_held", run=run_id, pr=state.get("pr"), needed=need)
		return True

	def _ci_reroute(self, run_id: int, reason: str, queued_jobs: int, now: float) -> None:
		"""Cancel the run; its failed-jobs re-run (attempt 2) runs on GitHub-hosted runners."""
		state = self._ci_state(run_id, now)
		if state.get("rerouted"):
			return
		state["rerouted"] = True
		state["last_activity"] = now
		with self._lock:
			self.ci_queued.pop(run_id, None)
		self.log("ci_rerouted", run=run_id, reason=reason, queued_jobs=queued_jobs)
		if reason == "ci_cap":
			self.ci_cap_reroutes[run_id] = now
			while len(self.ci_cap_reroutes) > CI_MOVED_HEADS_MAX:
				del self.ci_cap_reroutes[next(iter(self.ci_cap_reroutes))]
		if self.config.dry_run:
			self.log("dry_run", action="ci_reroute", run=run_id)
			return
		key = (self.ci_repo, run_id)
		self.pending_ci_reroutes.setdefault(key, now)
		try:
			self.github.cancel_run(self.ci_repo, run_id)
		except ApiError as exc:
			# Already completed (409) still needs its re-run. Any other failure
			# leaves the run active, where GitHub refuses the re-run: the pending
			# loop retries the cancel on the next pass.
			self.log("ci_reroute_cancel_failed", run=run_id, status=exc.status)
			if exc.status != 409:
				self.ci_cancel_pending.add(key)
				return
		# The run completes only after its hosted jobs (lint) finish, so the
		# first re-run attempt waits one retry interval.
		self.ci_reroute_last_try[key] = now

	def _ci_reroute_drop(self, key: tuple[str, int]) -> None:
		self.pending_ci_reroutes.pop(key, None)
		self.ci_reroute_deferred_logged.discard(key)
		self.ci_reroute_last_try.pop(key, None)
		self.ci_cancel_pending.discard(key)

	def _ci_reroute_defer(self, key: tuple[str, int], first: float, now: float, status: Any, reason: str) -> None:
		repo, run_id = key
		if now - first > CI_REROUTE_MAX_SECONDS:
			self._ci_reroute_drop(key)
			self.log("ci_reroute_given_up", repo=repo, run=run_id, status=status if status is not None else "-")
			# The review sweep backstop covers dispatched final CI only, not a push run.
			retry_note = "re-run it by hand or push to the branch again" if (self.ci_runs.get(run_id) or {}).get("kind") == CI_INTEGRATION_KIND else "the review sweep backstop retries it"
			self.alerter.alert(f"rerun_given_up:{repo}", f"{repo} CI run {run_id} was cancelled for GitHub-hosted runners but its failed jobs could not be re-run within {CI_REROUTE_MAX_SECONDS // 60} min ({reason}); {retry_note}.")
		elif key not in self.ci_reroute_deferred_logged:
			self.ci_reroute_deferred_logged.add(key)
			self.log("rerun_deferred", reason=reason, repo=repo, run=run_id, status=status if status is not None else "-")

	def _ci_reroute_stale(self, repo: str, run_id: int, run: dict[str, Any]) -> str | None:
		"""Why a completed rerouted run must not be re-run ("" to re-run it, None when the read failed).

		The run's final-CI concurrency group cancels in progress, so an
		attempt 2 of a superseded head (or of a closed PR) would cancel the
		current head's final CI. One get_pull per check; an integration push
		run instead makes one latest_push_run_id call (its group is per branch).
		"""
		if run.get("conclusion") != "cancelled":
			return "not_cancelled"
		if ci_run_is_review_dispatch(run):
			# Its head is the default branch's and its concurrency group is per PR
			# without cancel-in-progress: the re-run supersedes nothing, so a
			# review dispatch (also one for a fork or closed PR) always re-runs.
			return ""
		state = self.ci_runs.get(run_id) or {}
		kind = ci_run_kind(run)
		if state.get("kind") == CI_INTERNAL_KIND or (kind is not None and kind[0] == CI_INTERNAL_KIND):
			# An internal run has no PR head to go stale: re-run it.
			return ""
		if state.get("kind") == CI_INTEGRATION_KIND or (kind is not None and kind[0] == CI_INTEGRATION_KIND) or ci_run_routed_integration_push(run):
			# Its concurrency group is per branch and cancels in progress, so a
			# re-run of an older push would cancel the newer push's run.
			try:
				newest = self.github.latest_push_run_id(repo, CI_WORKFLOW_FILE, str(run.get("head_branch")))
			except ApiError:
				return None
			return "superseded_head" if newest is not None and newest != run.get("id") else ""
		pr_number = state.get("pr")
		if not isinstance(pr_number, int):
			pr_number = ci_run_pr(run, kind[0]) if kind else None
			if pr_number is None:
				return "not_final_ci"
		# The PR and kind resolved here, so a reroute that stored neither
		# (validation_unavailable) is covered as well as ci_superseded_runs' runs.
		stale_run_state = {"kind": state.get("kind") or (kind[0] if kind else None), "pr": pr_number}
		if any(ci_run_superseded_by(run_id, stale_run_state, other, other_state) for other, other_state in self.ci_runs.items()):
			# A newer final run of this PR exists, also on the same head: it is
			# running, or has its own pending re-run. This re-run would cancel it.
			return "superseded_run"
		try:
			pull = self.github.get_pull(repo, pr_number)
		except ApiError:
			return None
		if pull.get("state") != "open":
			return "pr_not_open"
		head = pull.get("head")
		head_sha = head.get("sha") if isinstance(head, dict) else None
		if not isinstance(head_sha, str) or not head_sha or head_sha != run.get("head_sha"):
			return "superseded_head"
		return ""

	def _process_pending_ci_reroutes(self, now: float, summary: dict[str, int]) -> None:
		"""Send each rerouted run's failed-jobs re-run once it completed; first re-check the run.

		API calls per due entry: one get_run, plus one cancel_run while a
		failed cancel is pending, or the calls of _ci_reroute_force_cancel, or one get_pull and one rerun_failed_jobs
		once the run completed.
		"""
		due = [(key, first) for key, first in self.pending_ci_reroutes.items() if now - self.ci_reroute_last_try.get(key, float("-inf")) >= CI_REROUTE_RETRY_SECONDS]
		# Least recently tried first: the first PENDING_RERUNS_PER_PASS entries are
		# due again every pass, and without this the rest would never get a turn.
		due.sort(key=lambda item: self.ci_reroute_last_try.get(item[0], float("-inf")))
		for (repo, run_id), first in due[:PENDING_RERUNS_PER_PASS]:
			key = (repo, run_id)
			self.ci_reroute_last_try[key] = now
			try:
				run = self.github.get_run(repo, run_id)
			except ApiError as exc:
				self._ci_reroute_defer(key, first, now, exc.status, "run_read_failed")
				continue
			# The attempt the scaler cancelled: 1, or the attempt of a rejected
			# internal re-run (_ci_validate_run).
			if run.get("run_attempt") != (self.ci_runs.get(run_id) or {}).get("reroute_attempt", 1):
				# Someone else (the review sweep, a manual re-run) already re-ran it.
				self._ci_reroute_drop(key)
				self.log("ci_reroute_skipped", repo=repo, run=run_id, reason="already_rerun")
				continue
			run_state = self.ci_runs.get(run_id)
			if run_state is not None and not run_state.get("kind") and ci_run_routed_integration_push(run):
				# A validation_unavailable reroute stored no kind; the give-up alert
				# in _ci_reroute_defer reads it to name the right recovery path.
				# A routed name the scaler does not admit counts too (not only
				# CI_INTEGRATION_BRANCH_RE), or _ci_reroute_stale drops it as not_final_ci.
				run_state["kind"] = CI_INTEGRATION_KIND
			if run.get("status") != "completed":
				if key in self.ci_cancel_pending:
					try:
						self.github.cancel_run(repo, run_id)
						self.ci_cancel_pending.discard(key)
					except ApiError as exc:
						self.log("ci_reroute_cancel_failed", run=run_id, status=exc.status)
				elif now - first >= CI_REROUTE_FORCE_CANCEL_SECONDS:
					self._ci_reroute_force_cancel(repo, run_id)
				self._ci_reroute_defer(key, first, now, None, "run_not_completed")
				continue
			self.ci_cancel_pending.discard(key)
			stale = self._ci_reroute_stale(repo, run_id, run)
			if stale is None:
				# An integration push run reads its branch's newest push run, not a PR.
				integration_read = (self.ci_runs.get(run_id) or {}).get("kind") == CI_INTEGRATION_KIND or ci_run_routed_integration_push(run)
				# Set before _ci_reroute_defer, which drops the key once given up.
				self.ci_reroute_last_try[key] = now + CI_REROUTE_FAILED_RETRY_SECONDS - CI_REROUTE_RETRY_SECONDS
				self._ci_reroute_defer(key, first, now, None, "push_run_read_failed" if integration_read else "pr_read_failed")
				continue
			if stale:
				self._ci_reroute_drop(key)
				self.log("ci_reroute_skipped", repo=repo, run=run_id, reason=stale)
				continue
			try:
				self.github.rerun_failed_jobs(repo, run_id)
			except ApiError as exc:
				self.ci_reroute_last_try[key] = now + CI_REROUTE_FAILED_RETRY_SECONDS - CI_REROUTE_RETRY_SECONDS
				self._ci_reroute_defer(key, first, now, exc.status, "rerun_refused")
				continue
			self._ci_reroute_drop(key)
			summary["reruns"] += 1
			self.log("rerun", reason="ci_rerouted", repo=repo, run=run_id)

	def _ci_reroute_force_cancel(self, repo: str, run_id: int) -> None:
		"""Force-cancel a cancelled run whose only open jobs wait for a droplet; once per run.

		API: one list_run_jobs, plus one force_cancel_run when it applies.
		"""
		state = self.ci_runs.get(run_id)
		if state is None or state.get("reroute_forced"):
			return
		try:
			open_jobs = [job for job in self.github.list_run_jobs(repo, run_id) if job.get("status") != "completed"]
			if not open_jobs or any(job.get("status") != "queued" or ci_label_run(job.get("labels")) != run_id for job in open_jobs):
				return
			self.github.force_cancel_run(repo, run_id)
		except ApiError as exc:
			self.log("ci_reroute_cancel_failed", run=run_id, status=exc.status)
			return
		state["reroute_forced"] = True
		self.log("ci_reroute_force_cancelled", run=run_id, queued_jobs=len(open_jobs))

	def _ci_on_list_failure(self, now: float) -> None:
		"""Droplet list failed: reroute validated CI runs that are overdue, and those not yet admitted once the failure persists."""
		with self._lock:
			queued = {run_id: dict(jobs) for run_id, jobs in self.ci_queued.items() if jobs}
		fallback = self.config.ci_queue_fallback_minutes * 60
		for run_id, jobs in queued.items():
			state = self.ci_runs.get(run_id) or {}
			if state.get("rerouted"):
				continue
			if self._ci_validate_run(run_id, now) != "ok":
				continue
			state = self.ci_runs[run_id]
			overdue = now - min(jobs.values()) > fallback
			# One failed list is usually a network blip that the next pass (~15 s)
			# gets past, so a waiting run keeps its place until it persists.
			if overdue or (not state.get("admitted") and self.do_list_failures >= DO_LIST_FAILURES_BEFORE_ALERT):
				self._ci_reroute(run_id, "do_api_error", len(jobs), now)

	def _full_scan_ci(self, now: float) -> None:
		"""Rebuild CI demand from ci.yml's queued and in-progress runs (scan_max_runs each)."""
		found: dict[int, dict[int, float]] = {}
		# Labelled jobs of internal runs seen only in the repository-wide
		# listing (one page per status, often full): added, never dropped.
		found_extra: dict[int, dict[int, float]] = {}
		complete = True
		# Whether the repository-wide passes read every run: a full or failed
		# page there leaves internal runs unread (their known jobs are kept, and
		# the hosted reading is reported incomplete).
		extra_complete = True
		hosted_oldest: float | None = None
		stuck: list[tuple[int, dict[str, Any]]] = []
		misrouted: list[tuple[int, dict[str, Any]]] = []
		# PR -> newest final-CI run with a droplet job: a move made before a
		# restart (the once-per-head mark is in memory) is not made again.
		droplet_final_runs: dict[int, int] = {}
		# A failed read leaves the hosted backlog unknown: the last reading is
		# kept (its age_seconds grows) rather than served as a fresh zero.
		hosted_read_failed = False
		scanned: set[int] = set()
		passes = [(status, workflow) for workflow in CI_SCAN_WORKFLOW_FILES for status in ("queued", "in_progress")]
		# The repository-wide pass: every other workflow's runs, for the hosted
		# backlog and for internal runs' labelled jobs (webhooks are the main path).
		passes += [("queued", ""), ("in_progress", "")]
		for status, workflow in passes:
			try:
				runs = self.github.list_runs(self.ci_repo, status=status, per_page=self.config.scan_max_runs, workflow=workflow)
			except ApiError as exc:
				hosted_read_failed = True
				self.log("scan_incomplete", repo=self.ci_repo, status_filter=status, workflow=workflow, http=exc.status)
				if workflow:
					complete = False
					break
				extra_complete = False
				continue
			if len(runs) >= self.config.scan_max_runs:
				if workflow:
					complete = False
				else:
					extra_complete = False
				self.log("scan_incomplete", repo=self.ci_repo, status_filter=status, workflow=workflow, reason="page_full")
			for run in runs[: self.config.scan_max_runs]:
				run_id = int(run.get("id") or 0)
				if not run_id or run_id in scanned:
					continue
				scanned.add(run_id)
				# Every run counts for the hosted backlog (GET /ci-overflow);
				# only an attempt-1 run of a workflow ci_run_kind names, from one
				# of its kind's events, may carry a do-runner-ci label (Q154 B).
				kind = ci_run_kind(run)
				labelled = kind is not None and run.get("run_attempt") == 1 and ci_run_event_ok(kind, run.get("event"))
				try:
					jobs = self.github.list_run_jobs(self.ci_repo, run_id)
				except ApiError as exc:
					if workflow:
						complete = False
					else:
						extra_complete = False
					hosted_read_failed = True
					self.log("scan_incomplete", repo=self.ci_repo, run=run.get("id"), workflow=workflow, http=exc.status)
					continue
				if len(jobs) >= RUN_JOBS_PAGE_SIZE:
					if workflow:
						complete = False
					else:
						extra_complete = False
				cap_rerouted = run_id in self.ci_cap_reroutes and run.get("run_attempt") == 2
				move_wait = ci_move_oldest_wait(run, jobs, now, cap_rerouted)
				# Jobs created on hosted runners while the overflow was already on
				# join a queue known to be slow (a run dispatched without the
				# overflow check, or the second stage of an earlier run), so they
				# do not wait out the 15 min while the queue is still that slow.
				# Any such job counts: a first-stage job queued from before the
				# overflow must not hide a second stage created during it.
				move_newest = ci_move_newest_created(jobs) if self.ci_overflow_since is not None and 0 < move_wait < CI_OVERFLOW_ON_SECONDS else None
				late = self.ci_overflow_since is not None and move_newest is not None and move_newest > self.ci_overflow_since
				if move_wait >= CI_OVERFLOW_ON_SECONDS:
					stuck.append((move_wait, run))
				elif late and move_wait > 0:
					misrouted.append((move_wait, run))
				move_title = CI_RUN_TITLE_RE.match(str(run.get("display_title") or ""))
				if move_title and kind is not None and kind[0] == "final" and not cap_rerouted and any(ci_label_run(job.get("labels")) == run_id for job in jobs):
					droplet_final_runs[int(move_title.group(1))] = max(run_id, droplet_final_runs.get(int(move_title.group(1)), 0))
				for job in jobs:
					labels = job.get("labels")
					# A matrix job ("name (shard)") can sit queued behind its own
					# max-parallel with runners free, so this loop measures only
					# non-matrix jobs; final-CI shards are measured below, only
					# while their matrix has a free slot.
					if job.get("status") == "queued" and isinstance(labels, list) and labels and not any(str(label).startswith(self.config.label) for label in labels) and not MATRIX_JOB_NAME_RE.search(str(job.get("name") or "")):
						created = _epoch(job.get("created_at"))
						if created is not None and now - created < CI_HOSTED_STALE_SECONDS and (hosted_oldest is None or created < hosted_oldest):
							hosted_oldest = created
				if kind is not None and kind[0] in ("final", CI_INTEGRATION_KIND) and len(jobs) < RUN_JOBS_PAGE_SIZE:
					# Shards count only while their matrix has a free slot. A full
					# jobs page may miss running siblings and make a matrix look
					# less full than it is, so it adds no shard wait (complete=0).
					shard_since = ci_matrix_waiting_since(jobs, self.config.label, now)
					if shard_since is not None and now - shard_since < CI_HOSTED_STALE_SECONDS and (hosted_oldest is None or shard_since < hosted_oldest):
						hosted_oldest = shard_since
				if not labelled:
					continue
				for job in jobs:
					if job.get("status") == "queued" and isinstance(job.get("id"), int) and ci_label_run(job.get("labels")) == run_id:
						(found if workflow else found_extra).setdefault(run_id, {})[int(job["id"])] = _epoch(job.get("created_at")) or now
						self.ci_job_size[int(job["id"])] = ci_label_size(job.get("labels"))
		if not hosted_read_failed:
			self.ci_hosted_oldest = hosted_oldest
			self.ci_hosted_checked_at = now
			self.ci_hosted_complete = complete and extra_complete
		hosted_wait = int(now - hosted_oldest) if hosted_oldest is not None else 0
		self.log("ci_hosted_backlog", oldest_queued_seconds=hosted_wait, complete=int(complete and extra_complete))
		if not hosted_read_failed:
			self._ci_update_overflow(hosted_wait)
			movable = []
			for wait, run in stuck + (misrouted if hosted_wait >= CI_OVERFLOW_ON_SECONDS else []):
				move_title = CI_RUN_TITLE_RE.match(str(run.get("display_title") or ""))
				if not move_title or droplet_final_runs.get(int(move_title.group(1)), 0) <= int(run.get("id") or 0):
					movable.append((wait, run))
			stuck = movable
			self._ci_move_stuck_runs(stuck, now)
		with self._lock:
			found = {run_id: {job_id: first for job_id, first in jobs.items() if job_id not in self.started} for run_id, jobs in found.items()}
			found_extra = {run_id: {job_id: first for job_id, first in jobs.items() if job_id not in self.started} for run_id, jobs in found_extra.items()}
			known = self.ci_queued
			if complete:
				rebuilt: dict[int, dict[int, float]] = {}
				for run_id, jobs in found.items():
					rebuilt[run_id] = {job_id: known.get(run_id, {}).get(job_id, first) for job_id, first in jobs.items()}
				for run_id, jobs in known.items():
					# Only the workflow-filtered passes cover final, integration, quick and review
					# runs; a run of any other (or not yet validated) kind is covered
					# only by a complete repository-wide listing.
					unscanned = not extra_complete and (self.ci_runs.get(run_id) or {}).get("kind") not in ("final", "quick", "review", CI_INTEGRATION_KIND)
					for job_id, first in jobs.items():
						if job_id in rebuilt.get(run_id, {}):
							continue
						if unscanned or job_id in found_extra.get(run_id, {}) or self.webhook_seen.get(job_id, 0.0) >= now - SCAN_GRACE_SECONDS:
							rebuilt.setdefault(run_id, {})[job_id] = first
						elif job_id not in rebuilt.get(run_id, {}):
							self.webhook_seen.pop(job_id, None)
				self.ci_queued = {run_id: jobs for run_id, jobs in rebuilt.items() if jobs}
			else:
				for run_id, jobs in found.items():
					for job_id, first in jobs.items():
						known.setdefault(run_id, {}).setdefault(job_id, first)
			for run_id, jobs in found_extra.items():
				for job_id, first in jobs.items():
					self.ci_queued.setdefault(run_id, {}).setdefault(job_id, first)

	def _ci_note_oom(self, droplet: str, fields: dict[str, str]) -> None:
		"""A 4 GB CI droplet whose job the kernel OOM-killed in: queue the job id for 8 GB."""
		if not self.config.ci_8gb_jobs_variable or self._ci_droplet_run(droplet) is None or self._ci_droplet_size(droplet) != CI_SMALL_SIZE_KEY:
			return
		# A consumer repository whose slug looks like `ci-<digits>-4gb` makes names
		# CI_DROPLET_RE matches (see _ci_boot_run): only a CI-pool droplet counts.
		# A droplet created before a restart is not in self.created, so its name
		# must also not be one a served consumer repository's slug could make.
		with self._lock:
			created = self.created.get(droplet)
		if created is not None and self._pool_repo(created[1]) != self.ci_repo:
			return
		if created is None and any(droplet.startswith(f"{label}-{repo_slug(repo)}-") for repo in self.config.repos for label in self.labels):
			return
		kills = fields.get("oom_kills", "0")
		if not re.fullmatch(r"[0-9]{1,9}", kills) or int(kills) == 0:
			return
		match = CI_JOB_ID_RE.match(fields.get("job", ""))
		if not match:
			self.log("ci_4gb_oom", droplet=droplet, job=fields.get("job", "")[:80] or None, oom_kills=int(kills), escalated=0)
			return
		with self._lock:
			self.ci_8gb_pending.add(match.group(1))
		self.log("ci_4gb_oom", droplet=droplet, job=match.group(1), oom_kills=int(kills), mem_peak_mb=fields.get("mem_peak_mb"), escalated=1)

	def _ci_apply_8gb_escalations(self) -> None:
		"""Add the OOM-killed 4 GB job ids to the CI repository's 8 GB list variable.

		ci.yml's 4 GB jobs ask for the full-size label while their id is in it.
		One read and one write per pass with new ids; a failure keeps them for the next pass.
		"""
		name = self.config.ci_8gb_jobs_variable
		with self._lock:
			pending = set(self.ci_8gb_pending)
		if not pending or not name or not self.ci_repo:
			return
		if self.config.dry_run:
			self.log("dry_run", action="ci_8gb_jobs", jobs=",".join(sorted(pending)))
			with self._lock:
				self.ci_8gb_pending -= pending
			return
		try:
			current = self.github.get_variable(self.ci_repo, name)
		except ApiError as exc:
			if exc.status != 404:
				self.log("ci_8gb_jobs_variable_failed", action="read", status=exc.status)
				return
			current = ""
		listed = [item for item in (part.strip() for part in current.split(",")) if item]
		added = sorted(pending - set(listed))
		if added:
			value = ",".join((listed + added)[-CI_8GB_LIST_MAX:])
			try:
				self.github.set_variable(self.ci_repo, name, value)
			except ApiError as exc:
				self.log("ci_8gb_jobs_variable_failed", action="write", status=exc.status)
				return
			self.log("ci_8gb_jobs", added=",".join(added), value=value)
		with self._lock:
			self.ci_8gb_pending -= pending

	def _ci_update_overflow(self, hosted_wait: int) -> None:
		"""Keep the CI repository's overflow variable in step with the hosted backlog.

		"true" once the oldest non-matrix GitHub-hosted job, or final-CI matrix
		shard whose matrix has a free slot, has waited
		CI_OVERFLOW_ON_SECONDS, "false" again below CI_OVERFLOW_OFF_SECONDS
		(between the two the value stays). API calls: one read of the variable
		before the first write, then one write per change.
		"""
		name = self.config.ci_overflow_variable
		if not name or not self.ci_repo:
			return
		if self.ci_overflow_on is None:
			try:
				self.ci_overflow_on = self.github.get_variable(self.ci_repo, name) == "true"
			except ApiError as exc:
				if exc.status != 404:
					self.log("ci_overflow_variable_failed", action="read", status=exc.status)
					return
				self.ci_overflow_on = False
			if self.ci_overflow_on:
				self.ci_overflow_since = self.clock()
		want = self.ci_overflow_on
		if hosted_wait >= CI_OVERFLOW_ON_SECONDS:
			want = True
		elif hosted_wait < CI_OVERFLOW_OFF_SECONDS:
			want = False
		if want == self.ci_overflow_on:
			return
		if self.config.dry_run:
			self.log("dry_run", action="ci_overflow", value=str(want).lower())
			return
		try:
			self.github.set_variable(self.ci_repo, name, "true" if want else "false")
		except ApiError as exc:
			# Without the App's "Variables: write" the workflows keep their
			# GitHub-hosted runners; logged each scan until fixed.
			self.log("ci_overflow_variable_failed", action="write", status=exc.status, value=str(want).lower())
			return
		self.ci_overflow_on = want
		self.ci_overflow_since = self.clock() if want else None
		self.log("ci_overflow", value=str(want).lower(), hosted_wait_s=hosted_wait)

	def _ci_move_stuck_runs(self, stuck: list[tuple[int, dict[str, Any]]], now: float) -> None:
		"""Start each stuck hosted final-CI run again on droplets, longest wait first.

		API calls (CLAUDE.md §15), only when a run qualifies: one variable read
		per scan, then one get_pull per candidate run (a run refused for good is
		remembered and not read again) and one dispatch per moved run, at most
		CI_MOVE_PER_SCAN runs per scan.
		"""
		if not stuck or not self.config.ci_move_stuck_runs or not self.ci_overflow_on:
			return
		todo = []
		for wait, run in sorted(stuck, key=lambda item: -item[0]):
			title = CI_RUN_TITLE_RE.match(str(run.get("display_title") or ""))
			if title and (int(title.group(1)), str(run.get("head_sha"))) not in self.ci_moved_heads and int(run.get("id") or 0) not in self.ci_move_skipped_runs:
				todo.append((wait, run, int(title.group(1)), title.group(2) or ""))
		if not todo:
			return
		# A new run that finds no room is sent back to the end of the hosted queue.
		if self.breaker.state != CLOSED or self.ci_boot_failures:
			self.log("ci_move_held", reason="droplets_failing", runs=len(todo))
			return
		# The admission rule of _reconcile_ci: live CI droplets of every kind and
		# the cap room admitted runs still hold for their later waves.
		ci_cap, live = self.config.ci_cap, self.ci_move_live
		with self._lock:
			queued_runs = {run_id for run_id, jobs in self.ci_queued.items() if jobs}
		# Each stuck run is a newer final CI run of its PR, so the
		# ci-final-pr-<n> group has cancelled that PR's older final run: as in
		# admission, the older run holds no room (its live droplets still count).
		ci_move_candidates = [(int(run.get("id") or 0), {"kind": "final", "pr": pr_number}) for _wait, run, pr_number, _mode in todo]
		superseded = ci_superseded_runs(self.ci_runs)
		# A queued run _ci_cap_hold keeps waiting for room is not admitted yet, but
		# admission (later in this pass, oldest run first) gives it the room
		# first: count it as admission would, or a moved run finds no room.
		reserved = sum(
			max(0, min(CI_RUN_KIND_RESERVE.get(str(state.get("kind")), CI_RUN_RESERVED_JOBS), ci_cap) - max(live.get(run_id, 0), state.get("reserve_used", 0)))
			for run_id, state in self.ci_runs.items()
			if (state.get("admitted") or (state.get("cap_held") and run_id in queued_runs)) and not state.get("rerouted") and not state.get("finished") and (run_id in queued_runs or live.get(run_id) or now - state.get("last_activity", 0.0) < CI_RUN_RESERVE_GAP_SECONDS)
			and run_id not in superseded and not any(ci_run_superseded_by(run_id, state, newer_id, newer_state) for newer_id, newer_state in ci_move_candidates)
		)
		# A full run's reserve, clamped to the cap as admission's reserve_of does.
		ci_move_full_run = min(CI_RUN_RESERVED_JOBS, ci_cap)
		room = min(CI_MOVE_PER_SCAN, (max(0, ci_cap - sum(live.values())) - reserved) // ci_move_full_run) if ci_move_full_run > 0 else 0
		if room <= 0:
			self.log("ci_move_held", reason="ci_cap", runs=len(todo))
			return
		try:
			enabled = self.github.get_variable(self.ci_repo, CI_SELF_HOSTED_VARIABLE) == "true"
		except ApiError as exc:
			if exc.status != 404:
				self.log("ci_move_failed", action="read_variable", status=exc.status)
				return
			enabled = False
		if not enabled:
			self.log("ci_move_held", reason="self_hosted_off", runs=len(todo))
			return
		for wait, run, pr_number, mode in todo:
			if room <= 0:
				break
			run_id, sha, ref = int(run.get("id") or 0), str(run.get("head_sha")), str(run.get("head_branch") or "")
			if (pr_number, sha) in self.ci_moved_heads:
				continue
			cap_rerouted = run_id in self.ci_cap_reroutes and run.get("run_attempt") == 2
			problem = self._ci_run_problem({**run, "run_attempt": 1} if cap_rerouted else run, run_id, self.ci_repo)
			if not problem and not CI_MOVE_REF_RE.match(ref):
				problem = "head_branch_invalid"
			if not problem:
				try:
					pull = self.github.get_pull(self.ci_repo, pr_number)
				except ApiError as exc:
					self.log("ci_move_failed", action="read_pr", run=run_id, pr=pr_number, status=exc.status)
					if isinstance(exc, RateLimited) or exc.status == 403:
						# Like the dispatch below: GitHub refuses the next reads too.
						break
					continue
				problem = self._ci_pull_problem(pull, run, self.ci_repo)
				if not problem and pull["head"].get("sha") != sha:
					problem = "superseded_head"
			if problem:
				self.log("ci_move_skipped", run=run_id, pr=pr_number, reason=problem)
				self.ci_move_skipped_runs[run_id] = now
				while len(self.ci_move_skipped_runs) > CI_MOVED_HEADS_MAX:
					del self.ci_move_skipped_runs[next(iter(self.ci_move_skipped_runs))]
				continue
			room -= 1
			if self.config.dry_run:
				self.log("dry_run", action="ci_move", run=run_id, pr=pr_number)
				continue
			inputs = {"pr_number": str(pr_number), "head_sha": sha, "self_hosted": "true"}
			if mode == " [delta]":
				inputs["pr_delta"] = "true"
			elif mode == " [sync-quick]":
				inputs["sync_quick"] = "true"
			# Recorded before the call: a lost success response must not start a second run.
			key = (pr_number, sha)
			self.ci_moved_heads[key] = now
			while len(self.ci_moved_heads) > CI_MOVED_HEADS_MAX:
				del self.ci_moved_heads[next(iter(self.ci_moved_heads))]
			try:
				self.github.dispatch_workflow(self.ci_repo, CI_WORKFLOW_FILE, ref=ref, inputs=inputs)
			except ApiError as exc:
				self.log("ci_move_failed", action="dispatch", run=run_id, pr=pr_number, status=exc.status)
				if isinstance(exc, RateLimited) or 400 <= exc.status < 500:
					# A 4xx is a refusal: nothing started, so the next scan tries again.
					# Status 0 or 5xx may hide an accepted dispatch and keeps the mark.
					del self.ci_moved_heads[key]
				if not isinstance(exc, RateLimited) and exc.status == 422:
					# Refused for good (e.g. the branch's ci.yml lacks the inputs):
					# remembered, so not tried again first on every scan until the
					# stale cutoff, and its slot goes to the next run.
					room += 1
					self.log("ci_move_skipped", run=run_id, pr=pr_number, reason="dispatch_refused")
					self.ci_move_skipped_runs[run_id] = now
					while len(self.ci_move_skipped_runs) > CI_MOVED_HEADS_MAX:
						del self.ci_move_skipped_runs[next(iter(self.ci_move_skipped_runs))]
				elif isinstance(exc, RateLimited) or exc.status == 403:
					# A rate limit or a plain 403 (secondary rate limit, missing
					# "Actions: write") refuses the next candidates too: stop this
					# scan; the next scan derives them again. Any other refusal keeps
					# its slot used, so a scan stays within CI_MOVE_PER_SCAN dispatches.
					break
				continue
			# Timed from the dispatch, not the pass start (a long scan comes first).
			moved_at = self.clock()
			self.ci_moved_runs[run_id] = (moved_at, moved_at)
			# rule: which move rule fired (stuck runs have waited CI_OVERFLOW_ON_SECONDS).
			self.log("ci_moved", run=run_id, pr=pr_number, waited_s=wait, mode=mode.strip(" []") or "full", rule="stuck" if wait >= CI_OVERFLOW_ON_SECONDS else "created_during_overflow", attempt=run.get("run_attempt"))

	def _ci_finish_moved_runs(self, now: float) -> None:
		"""Force-cancel a replaced hosted run that its concurrency group did not end.

		API calls: one get_run per replaced run and CI_MOVE_FORCE_CANCEL_SECONDS,
		plus one force-cancel while it is not completed.
		"""
		for run_id, (moved_at, tried_at) in list(self.ci_moved_runs.items()):
			if now - tried_at < CI_MOVE_FORCE_CANCEL_SECONDS:
				continue
			if now - moved_at > CI_MOVE_GIVE_UP_SECONDS:
				del self.ci_moved_runs[run_id]
				self.log("ci_move_given_up", run=run_id)
				self.alerter.alert(f"ci_move_given_up:{run_id}", f"{self.ci_repo} CI run {run_id} was started again on droplets but the old run could not be cancelled within {CI_MOVE_GIVE_UP_SECONDS // 60} min; the new run waits behind it. Force-cancel the old run by hand.")
				continue
			self.ci_moved_runs[run_id] = (moved_at, now)
			try:
				if self.github.get_run(self.ci_repo, run_id).get("status") == "completed":
					del self.ci_moved_runs[run_id]
					continue
				self.github.force_cancel_run(self.ci_repo, run_id)
				self.log("ci_move_force_cancelled", run=run_id)
			except ApiError as exc:
				if exc.status == 404:
					# The old run is gone: nothing left to cancel.
					del self.ci_moved_runs[run_id]
					self.log("ci_move_failed", action="force_cancel", run=run_id, status=exc.status, reason="run_gone")
					continue
				self.log("ci_move_failed", action="force_cancel", run=run_id, status=exc.status)

	def _reconcile_ci(self, now: float, summary: dict[str, int], alive_names: set[str], name_repo: dict[str, str | None], runner_seen: set[str], ci_runners: dict[str, dict[str, Any]] | None, allowed: int | None, live_total: int) -> None:
		"""Validate, admit, supply and time out CI runs; consumer alerts never see CI demand."""
		self._ci_reroute_on_parity_reports(now, name_repo)
		runners_known = ci_runners is not None
		ci_live: dict[int, int] = {}
		# Supply per (run, size key): booting droplets, and online runners not yet
		# busy (supply for a queued job whose in_progress event has not arrived
		# yet, the consumer path's idle term). A 4 GB runner only takes -4gb jobs.
		supply_by_size: dict[tuple[int, str], int] = {}
		# Droplets whose boot is slow: no supply, so a replacement starts beside
		# them, but they still hold the queue_timeout reroute as before.
		slow_by_size: dict[tuple[int, str], int] = {}
		for name in alive_names:
			run_id = self._ci_droplet_run(name)
			if run_id is None or name_repo.get(name) != self.ci_repo:
				continue
			ci_live[run_id] = ci_live.get(run_id, 0) + 1
			size_key = (run_id, self._ci_droplet_size(name))
			if name not in self.online_seen and name not in runner_seen:
				if self._slow_boot(name, now):
					slow_by_size[size_key] = slow_by_size.get(size_key, 0) + 1
					continue
				supply_by_size[size_key] = supply_by_size.get(size_key, 0) + 1
				continue
			runner = (ci_runners or {}).get(name)
			if runner is not None and runner.get("status") == "online" and not runner.get("busy"):
				supply_by_size[size_key] = supply_by_size.get(size_key, 0) + 1
		with self._lock:
			for run_id in [run_id for run_id, state in self.ci_runs.items() if state.get("rerouted")]:
				self.ci_queued.pop(run_id, None)
			queued = {run_id: dict(jobs) for run_id, jobs in self.ci_queued.items() if jobs}
		ci_cap = self.config.ci_cap
		ci_remaining = max(0, ci_cap - sum(ci_live.values()))
		capacity = max(0, self.config.max_droplets - live_total)
		fallback = self.config.ci_queue_fallback_minutes * 60
		outstanding = 0
		# Room held this pass for runs whose ci_cap check waits on the runner list;
		# they are neither admitted (reserved) nor creating (outstanding).
		deferred_room = 0
		def reserve_of(state: dict[str, Any]) -> int:
			return min(CI_RUN_KIND_RESERVE.get(str(state.get("kind")), CI_RUN_RESERVED_JOBS), ci_cap)
		for run_id, jobs in sorted(queued.items(), key=lambda item: min(item[1].values())):
			oldest = min(jobs.values())
			overdue = now - oldest > fallback
			verdict = self._ci_validate_run(run_id, now)
			if verdict == "rejected":
				if self.ci_runs.get(run_id, {}).get("reroute_rejected"):
					self._ci_reroute(run_id, "rejected", len(jobs), now)
				continue
			if verdict is None:
				if overdue:
					self._ci_reroute(run_id, "validation_unavailable", len(jobs), now)
				continue
			state = self.ci_runs[run_id]
			state["last_activity"] = now
			if not state.get("admitted"):
				reason = ""
				# Cap room the other admitted runs still hold for their later waves.
				# A replaced run of any PR has none: GitHub cancelled it.
				superseded = ci_superseded_runs(self.ci_runs)
				reserved = sum(
					max(0, reserve_of(other_state) - max(ci_live.get(other, 0), other_state.get("reserve_used", 0))) for other, other_state in self.ci_runs.items()
					if other != run_id and other_state.get("admitted") and not other_state.get("rerouted") and not other_state.get("finished")
					and other not in superseded
					and (queued.get(other) or ci_live.get(other) or now - other_state.get("last_activity", 0.0) < CI_RUN_RESERVE_GAP_SECONDS)
				)
				# Droplets the run got before a restart already hold its room: count
				# them for it, and only the busy ones as needed beside its queue.
				own_live = ci_live.get(run_id, 0)
				# A slow droplet takes no queued job (a replacement starts beside it).
				own_busy = max(0, own_live - sum(count for key, count in supply_by_size.items() if key[0] == run_id))
				if allowed is not None:
					reason = "breaker_open"
				elif self._ci_boot_gate_blocks(run_id, now):
					reason = "ci_boot_failing"
				elif own_live and not runners_known:
					# Unknown runner state would show every droplet as free room;
					# decide ci_cap on a later pass (no create runs this pass anyway).
					# Hold the room it needs beyond its droplets so a later run of this
					# pass cannot take it. Busy droplets are unknown, so count them all
					# as busy (an upper bound): max(jobs + own_live, reserve) - own_live.
					deferred_room += max(len(jobs), reserve_of(state) - own_live)
					self.log("skipped", reason="runners_unknown", repo=self.ci_repo, run=run_id, wanted=len(jobs))
					continue
				elif ci_remaining + own_live - max(reserved, outstanding) - deferred_room < max(len(jobs) + own_busy, reserve_of(state)):
					if not runners_known and deferred_room and not overdue and ci_remaining + own_live - max(reserved, outstanding) >= max(len(jobs) + own_busy, reserve_of(state)):
						# Only the room held for a deferred run blocks it, and no create
						# runs this pass: decide on a later pass instead of rerouting.
						# An overdue run is not deferred: it goes on to the ci_cap decision
						# now, however long the outage, and so to hosted runners unless
						# _ci_cap_hold keeps it waiting (at most CI_CAP_HOLD_SECONDS).
						deferred_room += max(len(jobs), reserve_of(state) - own_live)
						self.log("skipped", reason="runners_unknown", repo=self.ci_repo, run=run_id, wanted=len(jobs))
						continue
					# Released room helps only while `reserved` is the larger room term.
					if reserved > outstanding and self._ci_release_finished_runs(run_id, queued, now, ci_live):
						# A finished run's room came free: decide with it on the next pass,
						# and keep a later run of this pass from taking it.
						deferred_room += max(len(jobs), reserve_of(state) - own_live)
						continue
					if self._ci_cap_hold(run_id, max(len(jobs) + own_busy, reserve_of(state)), oldest, now):
						continue
					reason = "ci_cap"
				if reason:
					self._ci_reroute(run_id, reason, len(jobs), now)
					continue
				if self.ci_boot_failures >= self.config.ci_boot_failure_limit and self.ci_boot_trial_run != run_id:
					# After a CI boot pause the first admitted run is the trial (issue #11568).
					self.ci_boot_trial_run = run_id
					self.log("ci_boot_trial", run=run_id, failures=self.ci_boot_failures)
				state["admitted"] = True
				self.log("ci_admitted", run=run_id, pr=state.get("pr"), queued_jobs=len(jobs))
			# Sweep again before any create for this run (issue #11568): an
			# inherited droplet's parity report maps only to an admitted run, and
			# the webhook thread may have stored a report since the pass began
			# (e.g. during an earlier run's creates). Rerouting is idempotent.
			self._ci_reroute_on_parity_reports(now, name_repo)
			if state.get("rerouted"):
				continue
			# Wanted droplets per size key: each size's queued jobs less its own supply.
			with self._lock:
				job_sizes = [self.ci_job_size.get(job_id, "") for job_id in jobs]
			wants = {size: max(0, job_sizes.count(size) - supply_by_size.get((run_id, size), 0)) for size in sorted(set(job_sizes))}
			want = sum(wants.values())
			# Size keys a droplet was created (or ambiguously created) for this pass.
			created_sizes: set[str] = set()
			if want > 0 and not runners_known:
				self.log("skipped", reason="runners_unknown", repo=self.ci_repo, run=run_id, wanted=want)
				want = 0
			# An admitted run (CI boot failures never reach the breaker) creates no
			# replacement during an active CI boot pause; queue_timeout below then
			# reroutes it once overdue instead of churning droplets until max_lifetime.
			if now < self.ci_boot_paused_until:
				# Logged once per run and pause, so a later queue_timeout reroute
				# can be traced back to the pause.
				if want > 0 and state.get("pause_hold_logged_at") != self.ci_boot_paused_until:
					state["pause_hold_logged_at"] = self.ci_boot_paused_until
					self.log("skipped", reason="ci_boot_paused", repo=self.ci_repo, run=run_id, wanted=want)
				want = 0
			while want > 0 and capacity > 0 and ci_remaining > 0 and (allowed is None or allowed > 0):
				# A report can arrive while the previous _create waits on the APIs.
				self._ci_reroute_on_parity_reports(now, name_repo)
				if state.get("rerouted"):
					break
				tracked_before = len(self.created)
				ci_size = next((size for size, count in wants.items() if count > 0), "")
				wants[ci_size] = wants.get(ci_size, 0) - 1
				ok = self._create(self.ci_repo, now, ci_run=run_id, ci_size=ci_size)
				if not ok and len(self.created) == tracked_before:
					break
				# Created, or an ambiguous create that holds a slot (as for consumers).
				want -= 1
				capacity -= 1
				ci_remaining -= 1
				created_sizes.add(ci_size)
				if allowed is not None:
					allowed -= 1
				# An ambiguous create counts too: its droplet-seconds reach ci_run_summary.
				state["droplets"] = state.get("droplets", 0) + 1
				state.pop("summarized", None)
				if ok:
					summary["created"] += 1
					# Only a confirmed create uses up the run's later-wave reservation.
					state["reserve_used"] = state.get("reserve_used", 0) + 1
				else:
					break
			if state.get("rerouted"):
				continue
			outstanding += max(0, want)
			# Per size key, as `wants` above: a booting or idle droplet of the other
			# size, or one created for it this pass, can never take an overdue job,
			# so it does not hold the fallback.
			starved = any(
				now - first > fallback and supply_by_size.get((run_id, size), 0) + slow_by_size.get((run_id, size), 0) == 0 and size not in created_sizes
				for first, size in zip(jobs.values(), job_sizes)
			)
			if overdue and starved:
				self._ci_reroute(run_id, "queue_timeout", len(jobs), now)
		self._ci_summaries_and_prune(now, queued, ci_live)

	def _ci_summaries_and_prune(self, now: float, queued: dict[int, dict[int, float]], ci_live: dict[int, int]) -> None:
		# A queued CI job whose events were missed (and that no partial scan
		# drops) is forgotten after the droplet lifetime: no job waits that long.
		stale_before = now - self.config.max_lifetime_minutes * 60
		with self._lock:
			for run_id in list(self.ci_queued):
				jobs = {job_id: first for job_id, first in self.ci_queued[run_id].items() if first >= stale_before}
				if jobs:
					self.ci_queued[run_id] = jobs
				else:
					del self.ci_queued[run_id]
			queued_ids = {job_id for jobs in self.ci_queued.values() for job_id in jobs}
			for job_id in [job_id for job_id in self.ci_job_size if job_id not in queued_ids]:
				del self.ci_job_size[job_id]
		for run_id, state in list(self.ci_runs.items()):
			if queued.get(run_id) or ci_live.get(run_id):
				state["last_activity"] = now
				continue
			quiet = now - state.get("last_activity", state.get("first_seen", now))
			if state.get("droplets") and not state.get("summarized") and quiet >= CI_RUN_SUMMARY_QUIET_SECONDS:
				state["summarized"] = True
				boots = sorted(state.get("boot_seconds", []))
				self.log(
					"ci_run_summary", run=run_id, droplets=state["droplets"],
					droplet_seconds=int(state.get("droplet_seconds", 0.0)),
					boot_p50_s=int(boots[(len(boots) - 1) // 2]) if boots else 0,
					rerouted=1 if state.get("rerouted") else 0,
				)
			if quiet >= CI_RUN_FORGET_SECONDS and (self.ci_repo, run_id) not in self.pending_ci_reroutes:
				del self.ci_runs[run_id]
		while len(self.ci_runs) > CI_RUN_CACHE_MAX:
			# A run with a pending reroute keeps its state (kind, reroute_attempt), as in the forget path above.
			evictable = [run_id for run_id in self.ci_runs if (self.ci_repo, run_id) not in self.pending_ci_reroutes]
			if not evictable:
				break
			oldest = min(evictable, key=lambda run_id: self.ci_runs[run_id].get("first_seen", now))
			del self.ci_runs[oldest]
