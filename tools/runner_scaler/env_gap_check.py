"""Find environment gaps between do-runner droplets and GitHub-hosted runners.

A droplet that lacks something a GitHub-hosted runner has does not always fail
the job: coding-workflows#11377 (tool-cache Python could not start under
`env -i`) left every job green while every isolated Claude judge was deferred.
So this reads the logs of recent do-runner jobs for failure markers that mean
"the machine is missing something", and for each (repository, workflow, job)
with a marker reads the most recent GitHub-hosted log of the same job. A marker
present on the droplet and absent on the hosted runner is reported as a
droplet-only gap; one present on both is ordinary job noise.

Usage: python3 env_gap_check.py --repos o/a,o/b [--since-minutes 70]
       [--max-jobs-per-repo 8] [--output summary.json]
Needs GH_TOKEN (or GITHUB_TOKEN) with actions:read on the repositories.
Exit codes (and the outcome= value main() logs):
  2 (outcome=gaps)  at least one droplet-only gap; a gap is reported and
                    alerted on even when part of the scan also failed.
  1 (outcome=error) no gap and the check itself failed: a repository's run
                    listing failed (repos_failed > 0), or nothing was checked
                    (no repository listed, or droplet jobs were found and none
                    of their logs could be read).
  0 (outcome=clean or outcome=partial) no gap and no failure; partial means some
                    reads failed (a quiet hour with one per-run listing error,
                    or read errors while other jobs were scanned).
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

API = "https://api.github.com"
DO_LABEL = "do-runner"
# Runner scaler size labels (RUNNER_SCALER_SIZE_LABELS, e.g. `do-runner-4gb`) are
# droplets too; the per-run final-CI labels `do-runner-ci-<run>` are not consumer jobs.
DO_SIZE_LABEL_RE = re.compile(r"^do-runner-(?!ci-)[a-z0-9][a-z0-9-]{0,40}$")

# name -> pattern. Each names a missing or broken piece of the machine, not a
# failing test or a model answer.
MARKERS: dict[str, re.Pattern[str]] = {
	name: re.compile(pattern)
	for name, pattern in {
		"shared_library_missing": r"error while loading shared libraries",
		"relay_unavailable": r"reason=relay_unavailable",
		"judge_isolation_deferred": r"JUDGE_ISOLATION\b.*outcome=deferred",
		"all_accounts_failed": r"fallback_reason=all_accounts_failed",
		"eacces": r"\bEACCES\b",
		"command_not_found": r"(?:: command not found\b|: not found$)",
		"exit_127": r"(?:exit code 127\b|\brc=127\b|exit status 127\b)",
		"docker_daemon_unreachable": r"Cannot connect to the Docker daemon",
		"disk_full": r"No space left on device",
		"dns_failure": r"(?:Temporary failure in name resolution|Could not resolve host)",
		"sudo_failed": r"sudo: .*(?:password is required|Authentication token|a terminal is required)",
		"module_not_found": r"ModuleNotFoundError: No module named",
		"permission_denied": r"\bPermission denied\b",
	}.items()
}
# Lines GitHub echoes from a step's own script (cyan) or env block: they
# contain marker text without anything having happened.
ECHO_LINE = re.compile(r"\x1b\[36;1m|^\S+\s{3}[A-Z_][A-Z0-9_]*: ")
# Lines of the pre-push test gate's report (a PR body echoed into the log)
# that quote a test failure seen on the merge-base: they name an error the
# repository's tests hit, not one the runner's environment caused, and the
# same text appears on any runner that reads the PR body.
REPORTED_TEST_LINE = re.compile(r"\(merge-base: `")
# One-line JSON result of a memory-branch write. It carries the saved record,
# which quotes reviewer findings, so an error named there is text under review
# (binance-blessings run 51738273273), not one this runner hit.
MEMORY_RESULT_LINE = re.compile(r"^(?:\S+Z )?\{.*\"operation_result\": ")
TIMESTAMP = re.compile(r"^\d{4}-\d\d-\d\dT[\d:.]+Z ")


class Client:
	def __init__(self, token: str) -> None:
		self.token = token
		self.calls = 0

	def get_json(self, path: str) -> dict:
		request = urllib.request.Request(f"{API}{path}", headers=self._headers())
		with self._open(urllib.request.build_opener(), request, 30) as response:
			return json.load(response)

	def _open(self, opener, request, timeout: int):
		# GitHub's secondary rate limit answers 403/429 with Retry-After; wait
		# and retry rather than report a gap-free scan.
		# One retry per request for a transient 5xx or connection error, whichever
		# attempt it lands on (also after a rate-limit wait).
		retried = False
		for attempt in range(4):
			# api_calls counts GitHub API requests only, not signed blob-storage log downloads.
			if request.full_url.startswith(API):
				self.calls += 1
			time.sleep(0.25)
			try:
				return opener.open(request, timeout=timeout)
			except urllib.error.HTTPError as error:
				if error.code not in (403, 429, 500, 502, 503, 504) or attempt == 3:
					raise
				if error.code == 403 and "rate limit" not in error.read().decode("utf-8", "replace").lower():
					raise
				if error.code >= 500:
					# Transient server error: short backoff, then retry.
					wait = 5 * (attempt + 1)
					print(f"ENV_GAP_CHECK retry code={error.code} wait={wait}s", file=sys.stderr)
					time.sleep(wait)
					continue
				try:
					wait = int(error.headers.get("Retry-After") or 60 * (attempt + 1))
				except ValueError:  # an HTTP-date Retry-After
					wait = 60 * (attempt + 1)
				print(f"ENV_GAP_CHECK rate_limited wait={wait}s", file=sys.stderr)
				time.sleep(min(wait, 300))
			except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException):
				# One retry for a connection error or timeout. urllib wraps only
				# send-time errors in URLError; a timeout or reset while awaiting the
				# response headers surfaces as a raw OSError/HTTPException subclass.
				if retried or attempt == 3:
					raise
				retried = True
				time.sleep(2)
		raise AssertionError("unreachable")

	def job_log(self, repo: str, job_id: int) -> str:
		# The API answers with a redirect to signed blob storage, which must not
		# receive the token.
		request = urllib.request.Request(f"{API}/repos/{repo}/actions/jobs/{job_id}/logs", headers=self._headers())
		opener = urllib.request.build_opener(_NoRedirect)
		try:
			with self._open(opener, request, 30) as response:
				return response.read().decode("utf-8", "replace")
		except urllib.error.HTTPError as error:
			location = error.headers.get("Location") if error.code in (301, 302, 303, 307, 308) else None
			if not location:
				raise
		# Same retries as the API call; a plain Request carries no token.
		with self._open(urllib.request.build_opener(), urllib.request.Request(location), 60) as response:
			return response.read().decode("utf-8", "replace")

	def _headers(self) -> dict[str, str]:
		return {
			"Authorization": f"Bearer {self.token}",
			"Accept": "application/vnd.github+json",
			"X-GitHub-Api-Version": "2022-11-28",
			"User-Agent": "runner-env-gap-check",
		}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
	def redirect_request(self, *args, **kwargs):  # noqa: ANN002, ANN003
		return None


def markers_in(log: str) -> dict[str, str]:
	"""Marker name -> first matching line (trimmed), skipping echoed script lines."""
	found: dict[str, str] = {}
	for raw in log.splitlines():
		if ECHO_LINE.search(raw) or REPORTED_TEST_LINE.search(raw) or MEMORY_RESULT_LINE.search(raw.lstrip("\ufeff")):
			continue
		line = TIMESTAMP.sub("", raw.lstrip("﻿")).strip()
		for name, pattern in MARKERS.items():
			if name not in found and pattern.search(line):
				found[name] = line[:300]
	return found


def is_droplet(job: dict) -> bool:
	labels = job.get("labels") or []
	if DO_LABEL in labels:
		return True
	return len(labels) == 1 and isinstance(labels[0], str) and bool(DO_SIZE_LABEL_RE.match(labels[0]))


def recent_droplet_jobs(client: Client, repo: str, since: datetime, max_jobs: int, errors: list[str] | None = None, run_jobs_cache: dict | None = None) -> list[dict]:
	"""Newest completed do-runner job, and newest failed one, per (workflow, job
	name); failed jobs first.

	errors (optional): when given, a failed jobs listing for one run is recorded
	there and that run is skipped, instead of failing the whole repository; the
	top-level runs listing still raises, and so does a repository in which every
	in-window run's jobs listing failed (nothing was checked, so it must not read
	as a quiet hour).

	run_jobs_cache (optional): the per-pass cache hosted_baseline reads, keyed by
	(repo, run id). A run's jobs listing is stored there only when the read
	succeeded and the run is completed (an in-progress run's jobs still change),
	so the baseline lookup does not read the same listing again.
	"""
	created_after = (since - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
	runs = client.get_json(f"/repos/{repo}/actions/runs?per_page=100&created=>={created_after}").get("workflow_runs", [])
	picked: dict[tuple[int, str], dict] = {}
	picked_failed: dict[tuple[int, str], dict] = {}
	runs_tried = 0
	errors_before = len(errors) if errors is not None else 0
	for run in runs:
		# A run last updated before the window holds no job that completed in it.
		if run.get("updated_at") and _parse(run["updated_at"]) < since:
			continue
		runs_tried += 1
		try:
			run_jobs = client.get_json(f"/repos/{repo}/actions/runs/{run['id']}/jobs?per_page=100").get("jobs", [])
		except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as error:
			if errors is None:
				raise
			errors.append(f"{repo} run {run['id']}: jobs list failed: {error}")
			continue
		if run_jobs_cache is not None and run.get("status") == "completed":
			run_jobs_cache[(repo, run["id"])] = run_jobs
		for job in run_jobs:
			# Skipped and cancelled-before-start jobs have no log.
			if not is_droplet(job) or job.get("status") != "completed" or not job.get("completed_at"):
				continue
			if job.get("conclusion") not in ("success", "failure") or not job.get("runner_name"):
				continue
			if _parse(job["completed_at"]) < since:
				continue
			job["_workflow_id"] = run["workflow_id"]
			job["_workflow_name"] = run.get("name", "")
			key = (run["workflow_id"], job["name"])
			# Keep the newest job as well as the newest failed one: an older
			# failure must not hide a newer green job that shows a droplet-only
			# marker (#11377 left every job green).
			current = picked.get(key)
			if current is None or _parse(job["completed_at"]) > _parse(current["completed_at"]):
				picked[key] = job
			if job.get("conclusion") == "failure":
				current = picked_failed.get(key)
				if current is None or _parse(job["completed_at"]) > _parse(current["completed_at"]):
					picked_failed[key] = job
	if errors is not None and runs_tried and len(errors) - errors_before == runs_tried:
		raise OSError(f"all {runs_tried} run job listing(s) failed")
	unique = {job["id"]: job for job in list(picked.values()) + list(picked_failed.values())}
	newest_first = sorted(unique.values(), key=lambda j: j["completed_at"], reverse=True)
	failed = [j for j in newest_first if j.get("conclusion") == "failure"]
	green = [j for j in newest_first if j.get("conclusion") != "failure"]
	# Failed jobs first, then the most recent green ones, but green jobs keep at
	# least half the cap: with max_jobs or more failing keys a failure-first cut
	# would drop every green job, the #11377 case (green job, droplet-only marker).
	green_slots = min(len(green), max(max_jobs - len(failed), max_jobs // 2))
	return failed[: max_jobs - green_slots] + green[:green_slots]


# Newest completed runs walked per baseline lookup. Every jobs listing read is
# cached for the pass (run_jobs_cache; the window scan also seeds it with the
# completed runs it read), so the cap bounds GH_PAT calls on the budget every
# other pipeline job shares.
HOSTED_BASELINE_MAX_RUNS = 10
# (days back, runs walked): once a consumer routes a workflow to droplets, its
# newest runs hold no hosted job, so the lookup also walks the newest runs
# created before these cut-offs (from before the switch) instead of reporting
# every marker as droplet-only. Adds at most 2 + 10 calls.
HOSTED_BASELINE_OLDER_WINDOWS = ((7, 5), (30, 5))


def hosted_baseline(client: Client, repo: str, workflow_id: int, job_name: str, run_jobs_cache: dict | None = None) -> dict | None:
	"""The newest completed GitHub-hosted job with this name in this workflow.

	Walks the newest HOSTED_BASELINE_MAX_RUNS completed runs, then the newest
	runs before each HOSTED_BASELINE_OLDER_WINDOWS cut-off: at most 3 + 20 calls.
	A run's jobs listing already in run_jobs_cache (keyed by (repo, run id)) is
	not read again.
	"""
	now = datetime.now(timezone.utc)
	windows = [("", HOSTED_BASELINE_MAX_RUNS)] + [
		(f"&created=<={(now - timedelta(days=days)).strftime('%Y-%m-%d')}", limit) for days, limit in HOSTED_BASELINE_OLDER_WINDOWS
	]
	seen: set = set()
	for created_filter, limit in windows:
		runs = client.get_json(f"/repos/{repo}/actions/workflows/{workflow_id}/runs?per_page={limit}&status=completed{created_filter}").get("workflow_runs", [])
		job = _hosted_job_in_runs(client, repo, job_name, [run for run in runs[:limit] if run["id"] not in seen], run_jobs_cache)
		if job is not None:
			return job
		seen.update(run["id"] for run in runs[:limit])
	return None


def _hosted_job_in_runs(client: Client, repo: str, job_name: str, runs: list, run_jobs_cache: dict | None) -> dict | None:
	for run in runs:
		key = (repo, run["id"])
		if run_jobs_cache is not None and key in run_jobs_cache:
			run_jobs = run_jobs_cache[key]
		else:
			run_jobs = client.get_json(f"/repos/{repo}/actions/runs/{run['id']}/jobs?per_page=100").get("jobs", [])
			if run_jobs_cache is not None:
				run_jobs_cache[key] = run_jobs
		for job in run_jobs:
			if job["name"] == job_name and not is_droplet(job) and job.get("conclusion") in ("success", "failure") and job.get("runner_name"):
				return job
	return None


def check(client: Client, repos: list[str], since: datetime, max_jobs: int) -> dict:
	gaps: list[dict] = []
	shared: list[dict] = []
	errors: list[str] = []
	# Count of repositories whose job listing failed (an int: main() and the
	# tests read it as a count). Their names go to repos_failed_names.
	repos_failed: int = 0
	# Repositories whose job listing failed: their jobs were never looked at,
	# so a run with any of these has incomplete coverage and is not clean.
	repos_failed_names: list[str] = []
	# Droplet jobs whose own log could not be read: also incomplete coverage.
	logs_failed: list[str] = []
	scanned = 0
	# (repo, workflow id, job name) -> (baseline job, baseline markers); a
	# successful lookup (None included) is reused, a failed one is retried.
	baseline_cache: dict[tuple[str, int, str], tuple[dict | None, dict | None]] = {}
	# Jobs listings read for baselines, shared by every marker job of a pass.
	# The window scan also seeds it, with completed runs only.
	run_jobs_cache: dict = {}
	# Repositories that listed, and droplet jobs found: a scan in which some
	# repository listed and nothing failed to read is partial, not failed.
	repos_listed = 0
	jobs_found = 0
	for repo in repos:
		try:
			jobs = recent_droplet_jobs(client, repo, since, max_jobs, errors, run_jobs_cache)
		except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as error:
			errors.append(f"{repo}: list failed: {error}")
			repos_failed += 1
			repos_failed_names.append(repo)
			continue
		repos_listed += 1
		jobs_found += len(jobs)
		for job in jobs:
			try:
				found = markers_in(client.job_log(repo, job["id"]))
			except urllib.error.HTTPError as error:
				if error.code == 404:  # log expired or never uploaded
					# Not checked, not an error: must not make a partial scan read as failed.
					jobs_found -= 1
					continue
				errors.append(f"{repo} job {job['id']}: log failed: {error}")
				logs_failed.append(f"{repo} job {job['id']}")
				continue
			except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as error:
				errors.append(f"{repo} job {job['id']}: log failed: {error}")
				logs_failed.append(f"{repo} job {job['id']}")
				continue
			scanned += 1
			if not found:
				continue
			cache_key = (repo, job["_workflow_id"], job["name"])
			try:
				if cache_key in baseline_cache:
					baseline_job, baseline = baseline_cache[cache_key]
				else:
					baseline_job = hosted_baseline(client, repo, job["_workflow_id"], job["name"], run_jobs_cache)
					baseline = markers_in(client.job_log(repo, baseline_job["id"])) if baseline_job else None
					baseline_cache[cache_key] = (baseline_job, baseline)
			except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as error:
				errors.append(f"{repo} job {job['id']}: baseline failed: {error}")
				baseline_job, baseline = None, None
			for name, line in sorted(found.items()):
				entry = {
					"repo": repo,
					"workflow": job["_workflow_name"],
					"job": job["name"],
					"marker": name,
					"line": line,
					"droplet_job": job["html_url"],
					"runner": job.get("runner_name"),
					"hosted_job": baseline_job["html_url"] if baseline_job else None,
				}
				# No hosted history to compare with counts as a gap: better a
				# question than a silent miss.
				(shared if baseline is not None and name in baseline else gaps).append(entry)
	return {
		"since": since.strftime("%Y-%m-%dT%H:%M:%SZ"),
		"jobs_scanned": scanned,
		"repos_listed": repos_listed,
		"jobs_found": jobs_found,
		"api_calls": client.calls,
		"gaps": gaps,
		"shared": shared,
		"errors": errors,
		"repos_failed": repos_failed,
		"repos_failed_names": repos_failed_names,
		"logs_failed": logs_failed,
	}


def telegram_text(summary: dict) -> str:
	lines = [f"DO runner environment gap: {len(summary['gaps'])} marker(s) on droplets that the GitHub-hosted run of the same job does not show."]
	for gap in summary["gaps"][:8]:
		lines.append(f"- {gap['repo']} / {gap['workflow']} / {gap['job']}: {gap['marker']}: {gap['line'][:160]}")
		lines.append(f"  droplet: {gap['droplet_job']}")
		lines.append(f"  hosted: {gap['hosted_job'] or 'none found'}")
	# repos_failed is an int count; the names live in repos_failed_names. Fall
	# back to the count for a summary without names, and never join a non-list.
	failed_names = summary.get("repos_failed_names")
	if isinstance(failed_names, list) and failed_names:
		lines.append("Not scanned (listing failed): " + ", ".join(str(name) for name in failed_names[:8]))
	elif summary.get("repos_failed"):
		lines.append(f"Not scanned (listing failed): {summary['repos_failed']} repository(ies)")
	if summary.get("logs_failed"):
		lines.append("Not scanned (log read failed): " + ", ".join(summary["logs_failed"][:8]))
	lines.append("Likely fix: tools/runner_scaler/bootstrap/runner-boot.sh.")
	return "\n".join(lines)


def _parse(value: str) -> datetime:
	return datetime.fromisoformat(value.replace("Z", "+00:00"))


def main(argv: list[str] | None = None) -> int:
	parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
	parser.add_argument("--repos", required=True, help="comma-separated owner/name list")
	parser.add_argument("--since-minutes", type=int, default=70)
	parser.add_argument("--max-jobs-per-repo", type=int, default=8)
	parser.add_argument("--output", help="write the JSON summary here")
	parser.add_argument("--telegram-output", help="write an alert body here when there are gaps")
	args = parser.parse_args(argv)
	token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
	if not token:
		print("ENV_GAP_CHECK outcome=error reason=no_token", file=sys.stderr)
		return 1
	repos = [repo.strip() for repo in args.repos.split(",") if repo.strip()]
	since = datetime.now(timezone.utc) - timedelta(minutes=args.since_minutes)
	summary = check(Client(token), repos, since, args.max_jobs_per_repo)
	if args.output:
		with open(args.output, "w", encoding="utf-8") as handle:
			json.dump(summary, handle, indent=2)
	for gap in summary["gaps"]:
		print(f"ENV_GAP_CHECK gap repo={gap['repo']} job={gap['job']!r} marker={gap['marker']} droplet_job={gap['droplet_job']} hosted_job={gap['hosted_job']}")
	# A repository whose run listing failed was not checked at all, so the run
	# fails (and alerts) even when other repositories scanned clean. Other read
	# errors fail the run only when nothing was checked: no repository listed,
	# or droplet jobs were found and none of their logs could be read. A quiet
	# hour (no droplet jobs) with one per-run listing error, or read errors with
	# some jobs scanned, report outcome=partial.
	failed = bool(summary.get("repos_failed")) or (
		bool(summary["errors"]) and not summary["jobs_scanned"]
		and (not summary.get("repos_listed") or bool(summary.get("jobs_found")))
	)
	outcome = "gaps" if summary["gaps"] else ("error" if failed else ("partial" if summary["errors"] else "clean"))
	print(
		f"ENV_GAP_CHECK outcome={outcome} gaps={len(summary['gaps'])} "
		f"shared={len(summary['shared'])} jobs={summary['jobs_scanned']} errors={len(summary['errors'])} api_calls={summary['api_calls']}"
	)
	for error in summary["errors"]:
		print(f"ENV_GAP_CHECK error {error}", file=sys.stderr)
	if summary["errors"] and not failed:
		# Partial scan: the exit code stays as before (a transient single-job
		# error must not page), but the run shows an annotation so a consumer
		# whose reads keep failing does not look checked.
		print(f"::warning::Runner env gap check skipped part of the scan ({len(summary['errors'])} error(s)); see ENV_GAP_CHECK error lines.")
	if summary["gaps"] and args.telegram_output:
		with open(args.telegram_output, "w", encoding="utf-8") as handle:
			handle.write(telegram_text(summary))
	if summary["gaps"]:
		return 2
	return 1 if failed else 0


if __name__ == "__main__":
	sys.exit(main())
