#!/usr/bin/env python3
"""Contract: every ``gh`` read of ``/actions/jobs/<id>/logs`` passes
``--allow-escape-sequences``.

A raw job log carries ANSI colour codes, and the runners' ``gh`` refuses
such a body unless the call passes ``--allow-escape-sequences``. A read
without the flag fails, and its caller treats the log as empty (issue
#12428: the release gate's review wait; ``REVIEW_FINAL_CI_DELTA_OWN ...
reason=log_unreadable`` in ``scripts/ci_cancelled_rerun.py``).

This test scans ``scripts/`` and ``.github/workflows/`` for job-log reads
and fails on any that leaves the flag out, unless the read is listed in
``EXEMPT`` with its reason.
"""
from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
FLAG = "--allow-escape-sequences"

# Requires the ``repos/`` prefix so prose (``/actions/jobs/{id}/logs``),
# docstrings (``jobs/{id}/logs``) and run-archive reads (``runs/<id>/logs``)
# are not matched. ``\S`` rather than a quote-free class, because Python
# f-strings put quotes inside braces (``{item['repo']}``).
JOB_LOG_ENDPOINT_RE = re.compile(r"repos/\S*?/actions/jobs/\S+?/logs\b")

# Lines of context either side of the matching line, for Python list calls
# split over several lines.
WINDOW_LINES = 2

# (path, line substring, reason): job-log reads that legitimately carry no
# flag on the call line.
EXEMPT: tuple[tuple[str, str, str], ...] = (
	(
		"scripts/collect_pr_check_runs_context.py",
		"https://api.github.com/repos/",
		"urllib, not gh; gh's escape-sequence refusal does not apply",
	),
	(
		"scripts/check_failure_triage.sh",
		"historical_api_get",
		"wrapper historical_api_get passes --allow-escape-sequences",
	),
	(
		"scripts/issue_pr_audit.py",
		"transport.raw(",
		"wrapper raw passes --allow-escape-sequences",
	),
)


def _scan_files() -> list[Path]:
	files: list[Path] = []
	files.extend(sorted((REPO_ROOT / "scripts").rglob("*.sh")))
	files.extend(sorted((REPO_ROOT / "scripts").rglob("*.py")))
	files.extend(sorted((REPO_ROOT / ".github" / "workflows").glob("*.yml")))
	files.extend(sorted((REPO_ROOT / ".github" / "workflows").glob("*.yaml")))
	return [f for f in files if f.is_file()]


def _statement_window(lines: list[str], idx: int, context_lines: int = WINDOW_LINES) -> str:
	start = idx
	# Shell continuation: earlier lines that end in a backslash belong to
	# the same command.
	while start > 0 and lines[start - 1].rstrip().endswith("\\"):
		start -= 1
	start = min(start, max(0, idx - context_lines))
	end = min(len(lines), idx + context_lines + 1)
	# A trailing backslash on the matching line continues the command.
	while end < len(lines) and lines[end - 1].rstrip().endswith("\\"):
		end += 1
	# Comment lines and other job-log reads in the window do not count, so a
	# comment naming the flag or a flagged neighbouring read cannot hide an
	# unflagged read.
	kept = [
		line
		for i, line in enumerate(lines[start:end], start)
		if i == idx or not (line.strip().startswith("#") or JOB_LOG_ENDPOINT_RE.search(line))
	]
	return "\n".join(kept)


def _hits(lines: list[str]) -> list[int]:
	"""Indexes of non-comment lines that name a job-log endpoint."""
	return [
		i
		for i, line in enumerate(lines)
		if JOB_LOG_ENDPOINT_RE.search(line) and not line.strip().startswith("#")
	]


def _exempt_reason(path: str, line: str) -> str | None:
	for exempt_path, substring, reason in EXEMPT:
		if path == exempt_path and substring in line:
			return reason
	return None


def _violations(path: str, lines: list[str]) -> list[str]:
	"""``path:line: text`` for each job-log read without the flag."""
	found: list[str] = []
	for idx in _hits(lines):
		if _exempt_reason(path, lines[idx]) is not None:
			continue
		# Shell and workflow reads must carry the flag in the same command
		# (the line plus its backslash continuations), so an unrelated nearby
		# line naming the flag cannot hide a bare read. Python keeps the
		# +/-WINDOW_LINES window for list calls split over several lines.
		context_lines = WINDOW_LINES if path.endswith(".py") else 0
		if FLAG in _statement_window(lines, idx, context_lines):
			continue
		found.append(f"{path}:{idx + 1}: {lines[idx].strip()}")
	return found


def _read_lines(path: Path) -> list[str]:
	return path.read_text(encoding="utf-8", errors="replace").splitlines()


def _rel(path: Path) -> str:
	return path.relative_to(REPO_ROOT).as_posix()


def test_every_gh_job_log_read_passes_escape_flag() -> None:
	found: list[str] = []
	for path in _scan_files():
		found.extend(_violations(_rel(path), _read_lines(path)))
	assert not found, "job-log reads without " + FLAG + ":\n" + "\n".join(found)


def test_exemptions_still_match() -> None:
	for exempt_path, substring, reason in EXEMPT:
		lines = _read_lines(REPO_ROOT / exempt_path)
		matched = [i for i in _hits(lines) if substring in lines[i]]
		assert matched, f"stale EXEMPT entry ({reason}): {exempt_path} no longer has {substring!r} on a job-log read"


def _block(text: str, start_marker: str, end_re: str) -> str:
	start = text.index(start_marker)
	match = re.compile(end_re, re.MULTILINE).search(text, start + len(start_marker))
	assert match is not None, start_marker
	return text[start:match.start()]


def test_wrapper_exemptions_add_flag() -> None:
	triage = (REPO_ROOT / "scripts" / "check_failure_triage.sh").read_text(encoding="utf-8")
	body = _block(triage, "historical_api_get()", r"^}")
	assert "gh api --allow-escape-sequences" in body
	audit = (REPO_ROOT / "scripts" / "issue_pr_audit.py").read_text(encoding="utf-8")
	body = _block(audit, "def raw(", r"^\s*def ")
	assert '"--allow-escape-sequences"' in body


def test_detector_flags_missing_flag() -> None:
	bare = 'gh_api_safe_quiet_print "repos/${R}/actions/jobs/${J}/logs" > f'
	assert len(_violations("scripts/x.sh", [bare])) == 1
	flagged = 'gh_api_safe_quiet_print "repos/${R}/actions/jobs/${J}/logs" --allow-escape-sequences > f'
	assert _violations("scripts/x.sh", [flagged]) == []
	continued = [
		"a=1",
		"b=2",
		"c=3",
		"if gh api --allow-escape-sequences \\",
		"  --method GET \\",
		'  "repos/${R}/actions/jobs/${J}/logs" > f; then',
	]
	assert _violations("scripts/x.sh", continued) == []
	comment = '# GET repos/{repo}/actions/jobs/{id}/logs at most 3'
	assert _violations("scripts/x.sh", [comment]) == []
	python_bare = 'raw = runner(["api", f"repos/{item[\'repo\']}/actions/jobs/{job[\'id\']}/logs"])'
	assert len(_violations("scripts/x.py", [python_bare])) == 1
	commented = ["# gh refuses such a body without --allow-escape-sequences.", bare]
	assert len(_violations("scripts/x.sh", commented)) == 1
	neighbours = [flagged, "x=1", bare]
	assert _violations("scripts/x.sh", neighbours) == [f"scripts/x.sh:3: {bare}"]
	unrelated = ['opts="--allow-escape-sequences"', bare]
	assert len(_violations("scripts/x.sh", unrelated)) == 1
	assert len(_violations(".github/workflows/x.yml", unrelated)) == 1


def test_wait_review_reads_found() -> None:
	lines = _read_lines(REPO_ROOT / "scripts" / "stable_e2e_step_wait_review.sh")
	assert len(_hits(lines)) >= 3
