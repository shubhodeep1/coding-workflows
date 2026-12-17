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
Exit codes: 0 no droplet-only gap, 2 at least one, 1 the check itself failed.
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
				# One retry for a transient server error, so a blip does not page.
				if error.code in (500, 502, 503, 504) and not retried and attempt < 3:
					retried = True
					time.sleep(2)
					continue
				if error.code not in (403, 429) or attempt == 3:
					raise
				if error.code == 403 and "rate limit" not in error.read().decode("utf-8", "replace").lower():
					raise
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
		if ECHO_LINE.search(raw):
			continue
		line = TIMESTAMP.sub("", raw.lstrip("﻿")).strip()
		for name, pattern in MARKERS.items():
			if name not in found and pattern.search(line):
				found[name] = line[:300]
	return found


def is_droplet(job: dict) -> bool:
	return DO_LABEL in (job.get("labels") or [])


def recent_droplet_jobs(client: Client, repo: str, since: datetime, max_jobs: int, run_jobs_cache: dict | None = None) -> list[dict]:
	"""Newest completed do-runner job per (workflow, job name); failed jobs first.

	Each run's jobs listing is stored in run_jobs_cache (keyed by (repo, run id),
	as copies, before the job dicts are annotated) so hosted_baseline() does not
	read it again.
	"""
	created_after = (since - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
	runs = client.get_json(f"/repos/{repo}/actions/runs?per_page=100&created=>={created_after}").get("workflow_runs", [])
	picked: dict[tuple[int, str], dict] = {}
	for run in runs:
		# A run last updated before the window holds no job that completed in it.
		if run.get("updated_at") and _parse(run["updated_at"]) < since:
			continue
		run_jobs = client.get_json(f"/repos/{repo}/actions/runs/{run['id']}/jobs?per_page=100").get("jobs", [])
		if run_jobs_cache is not None:
			run_jobs_cache[(repo, run["id"])] = [dict(item) for item in run_jobs]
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
			current = picked.get(key)
			if current is None or (job.get("conclusion") == "failure") > (current.get("conclusion") == "failure"):
				picked[key] = job
	# Failed jobs first, then the most recent.
	jobs = sorted(picked.values(), key=lambda j: j["completed_at"], reverse=True)
	jobs.sort(key=lambda j: j.get("conclusion") != "failure")
	return jobs[:max_jobs]


# Newest completed runs walked per baseline lookup. Every jobs listing read is
# cached for the pass (run_jobs_cache), so the cap bounds GH_PAT calls on the
# budget every other pipeline job shares.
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
	# Repositories whose job listing failed: their jobs were never looked at,
	# so a run with any of these has incomplete coverage and is not clean.
	repos_failed: list[str] = []
	# Droplet jobs whose own log could not be read: also incomplete coverage.
	logs_failed: list[str] = []
	baseline_cache: dict = {}
	scanned = 0
	# Jobs listings read for baselines, shared by every marker job of a pass.
	run_jobs_cache: dict = {}
	# Repositories that listed, and droplet jobs found: a scan in which some
	# repository listed and nothing failed to read is partial, not failed.
	repos_listed = 0
	jobs_found = 0
	for repo in repos:
		try:
			jobs = recent_droplet_jobs(client, repo, since, max_jobs, run_jobs_cache)
		except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as error:
			errors.append(f"{repo}: list failed: {error}")
			repos_failed.append(repo)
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
			try:
				baseline_job = hosted_baseline(client, repo, job["_workflow_id"], job["name"], run_jobs_cache)
				baseline = markers_in(client.job_log(repo, baseline_job["id"])) if baseline_job else None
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
		"logs_failed": logs_failed,
	}


def telegram_text(summary: dict) -> str:
	lines = [f"DO runner environment gap: {len(summary['gaps'])} marker(s) on droplets that the GitHub-hosted run of the same job does not show."]
	for gap in summary["gaps"][:8]:
		lines.append(f"- {gap['repo']} / {gap['workflow']} / {gap['job']}: {gap['marker']}: {gap['line'][:160]}")
		lines.append(f"  droplet: {gap['droplet_job']}")
		lines.append(f"  hosted: {gap['hosted_job'] or 'none found'}")
	if summary.get("repos_failed"):
		lines.append("Not scanned (listing failed): " + ", ".join(summary["repos_failed"]))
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
	# A repository whose listing failed was not scanned at all; that is a
	# failed check even when other repositories scanned clean.
	failed = bool(summary["repos_failed"]) or bool(summary["logs_failed"]) or (bool(summary["errors"]) and not summary["jobs_scanned"])
	outcome = "gaps" if summary["gaps"] else ("error" if failed else "clean")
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
