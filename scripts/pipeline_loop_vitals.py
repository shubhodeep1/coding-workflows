#!/usr/bin/env python3
"""One log line with the review/CI loop's vital signs.

Run by scripts/review_final_ci_sweep.sh at the end of each review sweep tick
(.github/workflows/review_autofix_sweep.yml, every 30 minutes), from the data
that tick already holds plus three reads of its own. It changes nothing and
never fails the step: any error prints the line with `unknown` fields, or
nothing at all, and exits 0.

    pipeline_loop_vitals.py --repo <owner/repo> --listing-file <ci runs json>
        --snapshot-file <open PRs json> [--review-workflow internal-review.yml]

Line (stable prefix PIPELINE_LOOP_VITALS, fixed keys in this order):

    PIPELINE_LOOP_VITALS window_minutes=<n> in_flight=<n> cap=<n> waiting=<n|unknown>
      oldest_wait_minutes=<n|na|unknown> full_ci_runs=<n> quick_ci_runs=<n>
      final_ci_failed=<n> review_runs=<n|n+|unknown> merged=<n|unknown>
      full_ci_per_merged=<x.y|na|unknown> review_runs_per_merged=<x.y|x.y+|na|unknown>

  window_minutes          how far back the counts reach: PIPELINE_LOOP_VITALS_WINDOW_HOURS
                          (default 6, 1-48), or less when the newest 100 runs
                          of the CI workflow do not go back that far.
  in_flight / cap         open pull requests whose head is `ai/issue-<N>` in
                          this repository (drafts are not in the snapshot),
                          against PIPELINE_WIP_CAP (scripts/plan_base_ci_gate.sh;
                          0 = off).
  waiting                 open issues labelled ai:awaiting-approval;
  oldest_wait_minutes     minutes since the least recently updated one changed.
  full_ci_runs            final CI runs (`CI [pr:<n>]`, workflow_dispatch)
                          created in the window; quick_ci_runs the
                          `[sync-quick]` ones; final_ci_failed those of
                          either kind that finished with conclusion failure.
  review_runs             runs of the review workflow created in the window.
                          `100+` (and a `+` on its ratio) means the newest 100
                          runs all fall inside the window, so the real count
                          is at least that.
  merged                  pipeline pull requests merged in the window.
  *_per_merged            the two run counts divided by `merged` (one decimal;
                          `na` when nothing merged).

Baseline (2026-12-02, 6.2 hours, before the work-in-progress cap): 27 in
flight, 20 full CI runs, 125 review runs.

API reads (§15): the CI runs listing and the open pull requests come from the
sweep (files, no call). This script adds three per tick: the
ai:awaiting-approval issues, the review workflow's newest 100 runs, and the
100 most recently updated closed pull requests. Nothing in the sweep already
reads those. Switch: PIPELINE_LOOP_VITALS_ENABLED (default true; false, 0, no
or off prints nothing and makes no call).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

PREFIX = "PIPELINE_LOOP_VITALS"
SOURCE_REPO = "shubhodeep1/coding-workflows"
SOURCE_REPO_DEFAULT_CAP = 10
PIPELINE_HEAD_RE = re.compile(r"ai/issue-[1-9][0-9]{0,9}\Z")
FINAL_CI_TITLE_RE = re.compile(r"CI \[pr:[1-9][0-9]*\]( \[sync-quick\])?\Z")
REPO_RE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")
WORKFLOW_RE = re.compile(r"[A-Za-z0-9._-]+\.ya?ml\Z")


def enabled(raw: str | None) -> bool:
	return (raw if raw is not None else "true").strip().lower() not in ("false", "0", "no", "off")


def window_hours(raw: str | None) -> int:
	value = (raw or "").strip()
	if re.fullmatch(r"[0-9]{1,2}", value) and 1 <= int(value) <= 48:
		return int(value)
	return 6


def wip_cap(raw: str | None, repo: str) -> int:
	"""Same reading as pipeline_wip_cap_value in scripts/plan_base_ci_gate.sh."""
	value = (raw or "").strip()
	if value == "":
		return SOURCE_REPO_DEFAULT_CAP if repo == SOURCE_REPO else 0
	if re.fullmatch(r"[0-9]{1,4}", value):
		return int(value)
	return 0


def epoch(value: object) -> int | None:
	if not isinstance(value, str) or not value:
		return None
	try:
		return int(datetime.strptime(value[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).timestamp())
	except ValueError:
		return None


def read_json(path: str) -> object:
	try:
		return json.loads(Path(path).read_text(encoding="utf-8"))
	except (OSError, ValueError):
		return None


def gh_json(endpoint: str, fields: list[str]) -> object:
	"""One `gh api -X GET` read; None on any failure."""
	command = ["gh", "api", "-X", "GET", endpoint]
	for field in fields:
		command += ["-f", field]
	try:
		result = subprocess.run(command, capture_output=True, text=True, timeout=30, check=False)
	except (OSError, subprocess.TimeoutExpired):
		return None
	if result.returncode != 0:
		return None
	try:
		return json.loads(result.stdout)
	except ValueError:
		return None


def ratio(count: int, merged: int | None) -> str:
	if merged is None:
		return "unknown"
	if merged == 0:
		return "na"
	return f"{count / merged:.1f}"


def vitals(repo: str, listing: object, snapshot: object, now: int, hours: int, cap: int, review_workflow: str) -> str | None:
	runs = listing.get("workflow_runs") if isinstance(listing, dict) else None
	if not isinstance(runs, list) or not isinstance(snapshot, list):
		return None
	runs = [run for run in runs if isinstance(run, dict)]
	created = [value for value in (epoch(run.get("created_at")) for run in runs) if value is not None]
	window = hours * 3600
	if len(runs) >= 100 and created:
		# The listing is a full page: it may not reach back the whole window.
		window = max(60, min(window, now - min(created)))
	since = now - window

	def in_window(value: object) -> bool:
		moment = epoch(value)
		return moment is not None and since <= moment <= now + 300

	in_flight = sum(1 for pull in snapshot if isinstance(pull, dict)
		and isinstance(pull.get("head_ref"), str) and PIPELINE_HEAD_RE.match(pull["head_ref"])
		and str(pull.get("head_repo") or "").lower() == repo.lower())

	full_ci = quick_ci = failed = 0
	for run in runs:
		title = run.get("display_title")
		if run.get("event") != "workflow_dispatch" or not isinstance(title, str) or not FINAL_CI_TITLE_RE.match(title):
			continue
		if not in_window(run.get("created_at")):
			continue
		if title.endswith(" [sync-quick]"):
			quick_ci += 1
		else:
			full_ci += 1
		if run.get("status") == "completed" and run.get("conclusion") == "failure":
			failed += 1

	waiting: int | None = None
	oldest_wait = "unknown"
	issues = gh_json(f"repos/{repo}/issues", ["state=open", "labels=ai:awaiting-approval", "sort=updated", "direction=asc", "per_page=100"])
	if isinstance(issues, list):
		held = [issue for issue in issues if isinstance(issue, dict) and "pull_request" not in issue]
		waiting = len(held)
		oldest_wait = "na"
		stamps = [value for value in (epoch(issue.get("updated_at")) for issue in held) if value is not None]
		if stamps:
			oldest_wait = str(max(0, (now - min(stamps)) // 60))

	review_runs: int | None = None
	review_more = ""
	reviews = gh_json(f"repos/{repo}/actions/workflows/{review_workflow}/runs", ["per_page=100"])
	if isinstance(reviews, dict) and isinstance(reviews.get("workflow_runs"), list):
		page = [run for run in reviews["workflow_runs"] if isinstance(run, dict)]
		review_runs = sum(1 for run in page if in_window(run.get("created_at")))
		# A full page that lies wholly inside the window is a lower bound.
		if len(page) >= 100 and review_runs == len(page):
			review_more = "+"

	merged: int | None = None
	closed = gh_json(f"repos/{repo}/pulls", ["state=closed", "sort=updated", "direction=desc", "per_page=100"])
	if isinstance(closed, list):
		merged = sum(1 for pull in closed if isinstance(pull, dict) and in_window(pull.get("merged_at"))
			and isinstance(pull.get("head"), dict) and isinstance(pull["head"].get("ref"), str)
			and PIPELINE_HEAD_RE.match(pull["head"]["ref"]))

	return (f"{PREFIX} window_minutes={window // 60} in_flight={in_flight} cap={cap}"
		f" waiting={'unknown' if waiting is None else waiting} oldest_wait_minutes={oldest_wait}"
		f" full_ci_runs={full_ci} quick_ci_runs={quick_ci} final_ci_failed={failed}"
		f" review_runs={'unknown' if review_runs is None else str(review_runs) + review_more}"
		f" merged={'unknown' if merged is None else merged}"
		f" full_ci_per_merged={ratio(full_ci, merged)}"
		f" review_runs_per_merged={'unknown' if review_runs is None else ratio(review_runs, merged) + (review_more if merged else '')}")


def main(argv: list[str]) -> int:
	parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
	parser.add_argument("--repo", required=True)
	parser.add_argument("--listing-file", required=True)
	parser.add_argument("--snapshot-file", required=True)
	parser.add_argument("--review-workflow", default="internal-review.yml")
	parser.add_argument("--now", default="")
	try:
		args = parser.parse_args(argv)
	except SystemExit:
		return 0
	if not enabled(os.environ.get("PIPELINE_LOOP_VITALS_ENABLED")):
		return 0
	if not REPO_RE.match(args.repo) or ".." in args.repo or not WORKFLOW_RE.match(args.review_workflow) or ".." in args.review_workflow:
		return 0
	now = int(args.now) if re.fullmatch(r"[1-9][0-9]{0,11}", args.now) else int(datetime.now(timezone.utc).timestamp())
	try:
		line = vitals(args.repo, read_json(args.listing_file), read_json(args.snapshot_file), now,
			window_hours(os.environ.get("PIPELINE_LOOP_VITALS_WINDOW_HOURS")),
			wip_cap(os.environ.get("PIPELINE_WIP_CAP"), args.repo), args.review_workflow)
	except Exception:  # noqa: BLE001 - telemetry must never fail the sweep step.
		return 0
	if line:
		print(line)
	return 0


if __name__ == "__main__":
	raise SystemExit(main(sys.argv[1:]))
