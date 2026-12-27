#!/usr/bin/env python3
"""Issue #11711: the stale validation re-dispatch check is project-scoped.

has_active_validation_run used to count every active run of the validation
workflow in the repository, from any project, and read only the 5 newest runs.
A project whose own run had ended waited until no other project validated
(poller run 50980044466, project 6772). These tests run the poller's helpers
against a mocked run listing.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
POLLER = REPO_ROOT / "scripts" / "orchestrate_poll_process.sh"
GH_HELPERS = REPO_ROOT / "scripts" / "gh_helpers.sh"
HELPERS = (
	"validation_runs_listing_cached",
	"has_active_validation_run",
	"validation_concurrency_can_dispatch",
	"validation_order_tracking_issues_by_wait",
)

pytestmark = pytest.mark.skipif(shutil.which("jq") is None, reason="jq is required")


def _poller() -> str:
	return POLLER.read_text(encoding="utf-8")


def _function(name: str) -> str:
	text = _poller()
	start = text.index(f"{name}() {{\n")
	return text[start:text.index("\n}\n", start) + 3]


def _stale_block() -> str:
	"""The stale branch's active-run check inside dispatch_validation_if_needed."""
	text = _poller()
	start = text.index('    validation_active_blocked="false"\n')
	marker = text.index("VALIDATION_REDISPATCH_SKIP reason=", start)
	end = text.index("    fi\n", marker) + len("    fi\n")
	return text[start:end]


def _iso(hours: float) -> str:
	return (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _run_obj(run_id: int, status: str, hours: float, tracking: int | None, conclusion: str | None = None) -> dict:
	title = "Validate" + (f" [tracking:{tracking}]" if tracking is not None else "")
	return {
		"id": run_id,
		"status": status,
		"conclusion": conclusion,
		"created_at": _iso(hours),
		"updated_at": _iso(max(hours - 0.5, 0)),
		"path": ".github/workflows/internal-validate.yml",
		"display_title": title,
	}


def _run(tmp_path: Path, runs: list[dict], body: str, env_extra: dict[str, str] | None = None,
		primary_runs: list[dict] | None = None, primary_missing: bool = True) -> subprocess.CompletedProcess[str]:
	(tmp_path / "fallback.json").write_text(json.dumps({"workflow_runs": runs}), encoding="utf-8")
	(tmp_path / "primary.json").write_text(json.dumps({"workflow_runs": primary_runs or []}), encoding="utf-8")
	(tmp_path / "urls.log").write_text("", encoding="utf-8")
	helpers = "".join(_function(name) for name in HELPERS)
	script = (
		f'set -euo pipefail\nsource "{GH_HELPERS}"\n'
		'_safe_gh_jq() { printf "%s\\n" "$1" >> "$URLS_LOG"; case "$1" in '
		'*internal-validate.yml*) cat "$FALLBACK";; '
		'*) if [ "$PRIMARY_MISSING" = "true" ]; then return 1; fi; cat "$PRIMARY";; esac; }\n'
		f"{helpers}\n{body}\n"
	)
	env = {k: v for k, v in os.environ.items()
		if k not in ("ZOMBIE_RUN_MAX_QUEUED_HOURS", "BASH_ENV", "ENV", "MAX_CONCURRENT_VALIDATION_PROJECTS", "TRACKING_NUM")}
	env.update({
		"FALLBACK": str(tmp_path / "fallback.json"),
		"PRIMARY": str(tmp_path / "primary.json"),
		"URLS_LOG": str(tmp_path / "urls.log"),
		"PRIMARY_MISSING": "true" if primary_missing else "false",
		"GITHUB_REPOSITORY": "octo/example",
		"VALIDATE_WORKFLOW_NAME": "ai-validate.yml",
	})
	env.update(env_extra or {})
	return subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, timeout=60, cwd=tmp_path)


STALE = (
	"stale_check() {\n  local validation_cycle=4 validation_active_blocked\n"
	+ "__BLOCK__"
	+ "  echo NOSKIP\n}\nstale_check\n"
)


def _stale(tmp_path: Path, runs: list[dict], tracking: str = "6772", **kw) -> subprocess.CompletedProcess[str]:
	body = f"TRACKING_NUM={tracking}\n" + STALE.replace("__BLOCK__", _stale_block())
	return _run(tmp_path, runs, body, **kw)


def test_other_project_active_run_does_not_block_stale_redispatch(tmp_path: Path) -> None:
	runs = [_run_obj(901, "in_progress", 3, 6790), _run_obj(902, "queued", 1, 6797)]
	result = _run(tmp_path, runs, 'rc=0; has_active_validation_run 6772 || rc=$?; echo "rc=${rc}"')
	assert "rc=1" in result.stdout, result.stdout + result.stderr
	result = _stale(tmp_path, runs)
	assert "NOSKIP" in result.stdout, result.stdout + result.stderr
	assert "VALIDATION_REDISPATCH_SKIP" not in result.stdout
	# The legacy no-argument call still sees any active run.
	result = _run(tmp_path, runs, 'rc=0; has_active_validation_run || rc=$?; echo "rc=${rc} ${VALIDATION_ACTIVE_BLOCKER_REASON}"')
	assert "rc=0 run_active" in result.stdout, result.stdout + result.stderr


def test_own_project_active_run_blocks_with_reason(tmp_path: Path) -> None:
	runs = [_run_obj(901, "in_progress", 1, 6790), _run_obj(903, "in_progress", 2, 6772)]
	result = _stale(tmp_path, runs)
	assert "NOSKIP" not in result.stdout, result.stdout + result.stderr
	assert "Validation workflow still has active runs despite stale threshold. Skipping redispatch." in result.stdout
	assert "VALIDATION_REDISPATCH_SKIP reason=own_run_active issue=6772 cycle=4 blocking_run=903" in result.stdout


def test_unmarked_active_run_blocks(tmp_path: Path) -> None:
	runs = [_run_obj(901, "in_progress", 1, 6790), _run_obj(904, "queued", 2, None)]
	result = _stale(tmp_path, runs)
	assert "VALIDATION_REDISPATCH_SKIP reason=unmarked_run_active issue=6772 cycle=4 blocking_run=904" in result.stdout, result.stdout + result.stderr


def test_standalone_tracking_zero_run_does_not_block(tmp_path: Path) -> None:
	result = _stale(tmp_path, [_run_obj(905, "in_progress", 1, 0)])
	assert "NOSKIP" in result.stdout, result.stdout + result.stderr


def test_wedged_queued_own_run_does_not_block(tmp_path: Path) -> None:
	runs = [_run_obj(43095142301, "queued", 25, 6772)]
	result = _run(tmp_path, runs, 'rc=0; has_active_validation_run 6772 || rc=$?; echo "rc=${rc}"')
	assert "rc=1" in result.stdout, result.stdout + result.stderr
	assert ("ZOMBIE_RUN_IGNORED run=43095142301 workflow=.github/workflows/internal-validate.yml age_h=25 "
		"guard=poll_validate_active") in result.stderr


def test_own_active_run_older_than_five_newer_runs_is_found(tmp_path: Path) -> None:
	runs = [_run_obj(1000 + i, "completed", 0.1 * (i + 1), 7000 + i, "success") for i in range(7)]
	runs.append(_run_obj(950, "in_progress", 2, 6772))
	result = _run(tmp_path, runs, 'rc=0; has_active_validation_run 6772 || rc=$?; echo "rc=${rc} ${VALIDATION_ACTIVE_BLOCKER_RUN_ID} ${VALIDATION_ACTIVE_BLOCKER_REASON}"')
	assert "rc=0 950 own_run_active" in result.stdout, result.stdout + result.stderr
	urls = (tmp_path / "urls.log").read_text(encoding="utf-8").split()
	assert urls and all(url.endswith("runs?per_page=100") for url in urls), urls


def test_listing_read_once_per_tick(tmp_path: Path) -> None:
	runs = [_run_obj(901, "in_progress", 1, 6790)]
	body = (
		"has_active_validation_run 6772 || true\n"
		"has_active_validation_run 6790 || true\n"
		"TRACKING_NUM=6772 validation_concurrency_can_dispatch 1 || true\n"
	)
	result = _run(tmp_path, runs, body, primary_missing=False, primary_runs=[_run_obj(901, "in_progress", 1, 6790)])
	assert result.returncode == 0, result.stderr
	urls = (tmp_path / "urls.log").read_text(encoding="utf-8").split()
	assert len(urls) == 2, urls
	assert sum("internal-validate.yml" in u for u in urls) == 1
	assert sum("ai-validate.yml" in u for u in urls) == 1


def test_listing_unavailable_fails_open(tmp_path: Path) -> None:
	body = (
		'_safe_gh_jq() { return 1; }\n'
		'rc=0; has_active_validation_run 6772 || rc=$?; echo "rc=${rc} ${VALIDATION_ACTIVE_BLOCKER_REASON}"\n'
		'TRACKING_NUM=6772; rc=0; validation_concurrency_can_dispatch 2 || rc=$?; echo "crc=${rc}"\n'
	)
	result = _run(tmp_path, [], body)
	assert "rc=1 listing_unavailable" in result.stdout, result.stdout + result.stderr
	assert "VALIDATION_CONCURRENCY outcome=listing_unavailable issue=6772 cycle=2 bound=3" in result.stdout
	assert "crc=0" in result.stdout


def test_listing_unavailable_still_counts_projects_dispatched_this_tick(tmp_path: Path) -> None:
	check = (
		'_safe_gh_jq() { return 1; }\n'
		'TRACKING_NUM=6772; rc=0; validation_concurrency_can_dispatch 5 || rc=$?; echo "rc=${rc}"\n'
	)
	result = _run(tmp_path, [], '_VALIDATION_DISPATCHED_THIS_TICK=" 6790 6797 6790 6772 0"\n' + check)
	assert "rc=0" in result.stdout, result.stdout + result.stderr
	assert "VALIDATION_CONCURRENCY outcome=listing_unavailable issue=6772 cycle=5 bound=3" in result.stdout
	result = _run(tmp_path, [], '_VALIDATION_DISPATCHED_THIS_TICK=" 6790 6797 6811"\n' + check)
	assert "rc=1" in result.stdout, result.stdout + result.stderr
	assert ("VALIDATION_CONCURRENCY outcome=bound_reached issue=6772 cycle=5 active_projects=3 bound=3 "
		"blocking_runs=- blocking_projects=6790,6797,6811 reason=listing_unavailable") in result.stdout, result.stdout


def test_unavailable_listing_is_retried_once_per_tick(tmp_path: Path) -> None:
	runs = [_run_obj(903, "in_progress", 1, 6772)]
	body = (
		'_safe_gh_jq_real="$(declare -f _safe_gh_jq)"\n'
		'_vt_fail=1\n'
		'eval "${_safe_gh_jq_real/_safe_gh_jq/_safe_gh_jq_inner}"\n'
		'_safe_gh_jq() { if [ "${_vt_fail}" = "1" ]; then printf "%s\\n" "$1" >> "$URLS_LOG"; return 1; fi; _safe_gh_jq_inner "$@"; }\n'
		'rc=0; has_active_validation_run 6772 || rc=$?; echo "first=${rc}"\n'
		'_vt_fail=0\n'
		'rc=0; has_active_validation_run 6772 || rc=$?; echo "second=${rc} ${VALIDATION_ACTIVE_BLOCKER_REASON}"\n'
		'_vt_fail=1\n'
		'has_active_validation_run 6772 || true\n'
	)
	result = _run(tmp_path, runs, body)
	assert "first=1" in result.stdout, result.stdout + result.stderr
	assert "second=0 own_run_active" in result.stdout, result.stdout + result.stderr
	# The memoized ok listing is not read again.
	urls = (tmp_path / "urls.log").read_text(encoding="utf-8").split()
	assert len(urls) == 4, urls


def test_full_page_also_reads_active_runs(tmp_path: Path) -> None:
	runs = [_run_obj(2000 + i, "completed", 0.01 * (i + 1), 8000 + i, "success") for i in range(100)]
	body = 'rc=0; has_active_validation_run 6772 || rc=$?; echo "rc=${rc}"\n'
	result = _run(tmp_path, runs, body)
	urls = (tmp_path / "urls.log").read_text(encoding="utf-8").split()
	assert any(u.endswith("runs?status=in_progress&per_page=100") for u in urls), urls
	assert any(u.endswith("runs?status=queued&per_page=100") for u in urls), urls
	assert "rc=1" in result.stdout, result.stdout + result.stderr


def test_concurrency_bound_reached_blocks_and_allows_under_bound(tmp_path: Path) -> None:
	check = 'TRACKING_NUM=6772; rc=0; validation_concurrency_can_dispatch 4 || rc=$?; echo "rc=${rc}"\n'
	three = [_run_obj(901, "in_progress", 1, 6790), _run_obj(906, "queued", 0.5, 6790),
		_run_obj(902, "in_progress", 2, 6797), _run_obj(904, "queued", 2, None)]
	result = _run(tmp_path, three, check)
	assert "rc=1" in result.stdout, result.stdout + result.stderr
	assert "VALIDATION_CONCURRENCY outcome=bound_reached issue=6772 cycle=4 active_projects=3 bound=3 blocking_runs=" in result.stdout
	line = next(ln for ln in result.stdout.splitlines() if "outcome=bound_reached" in ln)
	assert set(line.split("blocking_runs=")[1].split(" ")[0].split(",")) == {"906", "902", "904"}
	assert set(line.split("blocking_projects=")[1].split(",")) == {"6790", "6797"}
	# Two foreign projects (own run, wedged run and completed run ignored): allowed.
	two = [_run_obj(901, "in_progress", 1, 6790), _run_obj(902, "in_progress", 2, 6797),
		_run_obj(903, "in_progress", 2, 6772), _run_obj(907, "queued", 30, 6800),
		_run_obj(908, "completed", 1, 6801, "success")]
	result = _run(tmp_path, two, check)
	assert "rc=0" in result.stdout and "outcome=allowed issue=6772 cycle=4 active_projects=2 bound=3" in result.stdout, result.stdout
	# A project dispatched earlier in this tick counts; one already listed does not twice.
	result = _run(tmp_path, two, '_VALIDATION_DISPATCHED_THIS_TICK=" 6790 6772"\n' + check)
	assert "rc=0" in result.stdout and "active_projects=2" in result.stdout, result.stdout
	result = _run(tmp_path, two, '_VALIDATION_DISPATCHED_THIS_TICK=" 6811"\n' + check)
	assert "rc=1" in result.stdout and "active_projects=3" in result.stdout, result.stdout
	# A same-tick dispatch has no run id yet; it is named as a blocking project.
	line = next(ln for ln in result.stdout.splitlines() if "outcome=bound_reached" in ln)
	assert set(line.split("blocking_projects=")[1].split(",")) == {"6790", "6797", "6811"}, line
	# The bound is configurable; an invalid value falls back to 3.
	result = _run(tmp_path, two, check, {"MAX_CONCURRENT_VALIDATION_PROJECTS": "2"})
	assert "rc=1" in result.stdout and "bound=2" in result.stdout, result.stdout
	for bad in ("0", "abc", "101"):
		result = _run(tmp_path, two, check, {"MAX_CONCURRENT_VALIDATION_PROJECTS": bad})
		assert "rc=0" in result.stdout and "bound=3" in result.stdout, (bad, result.stdout)
		assert "MAX_CONCURRENT_VALIDATION_PROJECTS must be an integer 1-100; defaulting to 3" in result.stdout


def _issue(number: int, validating: bool) -> dict:
	labels = [{"name": "ai:orchestrator-tracking"}] + ([{"name": "ai:validating"}] if validating else [])
	return {"number": number, "title": f"Project {number}", "labels": labels}


def test_wait_order_puts_longest_waiting_first_and_keeps_other_positions(tmp_path: Path) -> None:
	issues = [_issue(10, True), _issue(11, False), _issue(12, True), _issue(13, False), _issue(14, True), _issue(15, True)]
	runs = [
		_run_obj(901, "in_progress", 1, 10),             # active -> last
		_run_obj(902, "completed", 3, 12, "cancelled"),  # ended ~2.5h ago
		_run_obj(903, "completed", 10, 14, "failure"),   # ended ~9.5h ago -> waited longest -> first
		_run_obj(904, "queued", 30, 15),                 # wedged -> ignored -> never ran -> after ended runs
	]
	body = (
		f"TRACKING_ISSUES='{json.dumps(issues)}'\n"
		"validation_order_tracking_issues_by_wait\n"
		"printf 'ORDER=%s\\n' \"$(printf '%s' \"$TRACKING_ISSUES\" | jq -c '[.[].number]')\"\n"
	)
	result = _run(tmp_path, runs, body)
	assert "VALIDATION_WAIT_ORDER reordered=true order=14,12,15,10" in result.stdout, result.stdout + result.stderr
	assert "ORDER=[14,11,12,13,15,10]" in result.stdout, result.stdout
	# Fewer than two validating projects: no API call, no change.
	body = f"TRACKING_ISSUES='{json.dumps([_issue(10, True), _issue(11, False)])}'\nvalidation_order_tracking_issues_by_wait\n"
	result = _run(tmp_path, runs, body)
	assert "VALIDATION_WAIT_ORDER" not in result.stdout
	assert (tmp_path / "urls.log").read_text(encoding="utf-8") == ""


def test_stale_branch_and_bound_are_wired_in_dispatch() -> None:
	body = _function("dispatch_validation_if_needed")
	assert 'has_active_validation_run "${TRACKING_NUM:-}"' in body
	assert "elif has_active_validation_run; then" in body
	bound = body.index('validation_concurrency_can_dispatch "${validation_cycle}"')
	assert bound < body.index('phase_cap_can_dispatch "ai:validating"')
	assert "VALIDATION_DISPATCH_CAP outcome=concurrency_bound_blocked" in body
	# The redispatch line is printed only after both gates allowed the dispatch.
	assert body.index("Redispatching...") > body.index('phase_cap_can_dispatch "ai:validating"')
	assert '_VALIDATION_DISPATCHED_THIS_TICK+=" ${TRACKING_NUM}"' in body
	text = _poller()
	assert text.index("validation_order_tracking_issues_by_wait || true") < text.index("for ((tidx=0; tidx<COUNT; tidx++)); do")
	assert 'MAX_CONCURRENT_VALIDATION_PROJECTS="${MAX_CONCURRENT_VALIDATION_PROJECTS:-3}"' in text
	workflow = (REPO_ROOT / ".github" / "workflows" / "orchestrate_poll.yml").read_text(encoding="utf-8")
	assert workflow.count("MAX_CONCURRENT_VALIDATION_PROJECTS: ${{ vars.MAX_CONCURRENT_VALIDATION_PROJECTS || '3' }}") == 2
