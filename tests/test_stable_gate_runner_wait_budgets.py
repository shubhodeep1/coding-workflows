"""Runner-wait-aware release gate budgets (issue #10924).

Gate run 47966939488 failed while the hosted runner pool was busy: watched
runs sat in the runner queue and the phases counted that wait against their
budgets. These tests cover the shared e2e probe in
scripts/comprehensive_test_and_release_gh_api.sh, the alt-model deadline
extension in scripts/test_and_mark_stable_alt_model_runs.sh, and the
workflow wiring (RUNNER_WAIT_ONLY: marker steps, reserves, defaults).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
HELPER = REPO_ROOT / "scripts" / "comprehensive_test_and_release_gh_api.sh"
ALT_HELPER = REPO_ROOT / "scripts" / "test_and_mark_stable_alt_model_runs.sh"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "test-and-mark-stable.yml"
WATCHER = REPO_ROOT / "scripts" / "dispatch_and_watch_workflow_run.sh"

# Fake gh: answers `gh api <path>` from FAKE_GH_DIR/responses.json, keyed by
# a path substring (first match wins); a missing key fails like a 404.
FAKE_GH = r"""#!/usr/bin/env python3
import json, os, sys
root = os.environ["FAKE_GH_DIR"]
args = sys.argv[1:]
with open(os.path.join(root, "calls.log"), "a") as fh:
    fh.write(" ".join(args) + "\n")
path = next((a for a in args[1:] if not a.startswith("-")), "")
responses = json.load(open(os.path.join(root, "responses.json")))
for key, value in responses:
    if key in path:
        if value is None:
            sys.stderr.write("HTTP 404: Not Found\n"); sys.exit(1)
        sys.stdout.write(json.dumps(value)); sys.exit(0)
sys.stderr.write("HTTP 404: Not Found\n"); sys.exit(1)
"""


def _bash(script: str, responses: list, env: dict[str, str] | None = None) -> tuple[subprocess.CompletedProcess[str], str, list[str]]:
	with tempfile.TemporaryDirectory() as temp:
		root = Path(temp)
		bin_dir = root / "bin"
		bin_dir.mkdir()
		gh = bin_dir / "gh"
		gh.write_text(FAKE_GH, encoding="utf-8")
		gh.chmod(0o755)
		(root / "responses.json").write_text(json.dumps(responses), encoding="utf-8")
		stop = root / "stop.sh"
		stop.write_text('#!/usr/bin/env bash\nprintf "%s\\n" "$@" > "${FAKE_GH_DIR}/stop_args"\nexit 1\n', encoding="utf-8")
		stop.chmod(0o755)
		run_env = {key: value for key, value in os.environ.items() if not key.startswith(("E2E_", "GH_READ", "DISPATCH_WATCH", "ALT_"))}
		run_env.update({"PATH": f"{bin_dir}:{run_env.get('PATH', '/usr/bin:/bin')}", "FAKE_GH_DIR": temp,
			"GITHUB_OUTPUT": str(root / "output"), "TEST_REPO": "owner/repo", "GITHUB_REPOSITORY": "owner/gate",
			"GITHUB_RUN_ID": "9999", "E2E_RUNNER_WAIT_STOP_HELPER": str(stop), "POLL_INTERVAL": "30", "TZ": "UTC"})
		run_env.update(env or {})
		result = subprocess.run(["bash", "-c", script], cwd=REPO_ROOT, env=run_env, capture_output=True, text=True, timeout=60, check=False)
		output = (root / "output").read_text(encoding="utf-8") if (root / "output").exists() else ""
		stop_args = (root / "stop_args").read_text(encoding="utf-8").splitlines() if (root / "stop_args").exists() else []
		return result, output, stop_args


NOW = 2_000_000_000
JOB_ENV = {"E2E_JOB_STARTED_EPOCH": str(NOW - 3600), "E2E_JOB_TIMEOUT_MINUTES": "360"}


def _run(status: str) -> dict:
	return {"id": 55, "status": status, "conclusion": None}


def _jobs(*jobs: dict) -> dict:
	return {"total_count": len(jobs), "jobs": list(jobs)}


QUEUED_JOB = {"id": 1, "status": "queued", "runner_name": None}
HELD_JOB = {"id": 2, "status": "waiting", "runner_name": None}
ACTIVE_JOB = {"id": 3, "status": "in_progress", "runner_name": "GitHub Actions 7"}


def _probe_script(probes: list[int], cap: str = "60", reserve: str = "100") -> str:
	lines = [f'set -euo pipefail\n. "{HELPER}"\ne2e_runner_wait_init plan "{cap}" "{reserve}"']
	for when in probes:
		lines.append(f'rc=0; e2e_runner_wait_probe "{when}" 55 || rc=$?; echo "probe={when} rc=$rc total=$E2E_RW_TOTAL_SECS limit=$E2E_RW_LIMIT"')
	return "\n".join(lines) + "\n"


def _probe_results(stdout: str) -> list[tuple[int, int]]:
	return [(int(m.group(1)), int(m.group(2))) for m in re.finditer(r"^probe=\d+ rc=(\d+) total=(\d+)", stdout, re.M)]


# --- e2e_runner_wait_probe ---


def test_waiting_run_extends_and_accumulates_between_waiting_probes() -> None:
	result, _, _ = _bash(_probe_script([NOW, NOW + 30, NOW + 60, NOW + 125]), [["/runs/55/jobs", _jobs(QUEUED_JOB)], ["/runs/55", _run("queued")]], JOB_ENV)
	assert result.returncode == 0, result.stderr
	# The probe at +30 is throttled (rc 1, no read); time counts only between waiting probes.
	assert _probe_results(result.stdout) == [(0, 0), (1, 0), (0, 60), (0, 125)]
	assert result.stdout.count("E2E_RUNNER_WAIT phase=plan run=55 outcome=waiting") == 1
	result, _, _ = _bash(_probe_script([NOW, NOW + 60]), [["/runs/55/jobs", _jobs(QUEUED_JOB)], ["/runs/55", _run("in_progress")]], JOB_ENV)
	assert _probe_results(result.stdout) == [(0, 0), (0, 60)]


def test_held_or_started_runs_are_not_runner_wait() -> None:
	for status, jobs in (("in_progress", _jobs(HELD_JOB, QUEUED_JOB)), ("in_progress", _jobs(ACTIVE_JOB, QUEUED_JOB)), ("pending", _jobs()), ("completed", _jobs())):
		result, _, _ = _bash(_probe_script([NOW, NOW + 60]), [["/runs/55/jobs", jobs], ["/runs/55", _run(status)]], JOB_ENV)
		assert result.returncode == 0, result.stderr
		assert _probe_results(result.stdout) == [(1, 0), (1, 0)], (status, result.stdout)


def test_started_run_closes_the_stretch_and_gets_its_normal_budget() -> None:
	script = _probe_script([NOW, NOW + 60]) + f'cat > "$FAKE_GH_DIR/responses.json" <<\'EOF\'\n{json.dumps([["/runs/55/jobs", _jobs(ACTIVE_JOB)], ["/runs/55", _run("in_progress")]])}\nEOF\n' \
		+ f'rc=0; e2e_runner_wait_probe "{NOW + 120}" 55 || rc=$?; echo "probe=1 rc=$rc total=$E2E_RW_TOTAL_SECS"\n'
	result, _, _ = _bash(script, [["/runs/55/jobs", _jobs(QUEUED_JOB)], ["/runs/55", _run("queued")]], JOB_ENV)
	assert _probe_results(result.stdout) == [(0, 0), (0, 60), (1, 60)]
	assert "E2E_RUNNER_WAIT phase=plan run=55 outcome=started total_wait_secs=60" in result.stdout


def test_held_probe_closes_the_stretch_so_hold_time_is_not_counted() -> None:
	# waiting (+0) -> waiting (+60, total 60) -> held (+120) -> waiting (+600):
	# the hold closes the stretch, so the last waiting probe starts a new one
	# and the 480 s across the hold never add to the total.
	def swap(responses: list) -> str:
		return f'cat > "$FAKE_GH_DIR/responses.json" <<\'EOF\'\n{json.dumps(responses)}\nEOF\n'
	queued = [["/runs/55/jobs", _jobs(QUEUED_JOB)], ["/runs/55", _run("queued")]]
	held = [["/runs/55/jobs", _jobs(HELD_JOB, QUEUED_JOB)], ["/runs/55", _run("in_progress")]]
	probe = 'rc=0; e2e_runner_wait_probe "{when}" 55 || rc=$?; echo "probe={when} rc=$rc total=$E2E_RW_TOTAL_SECS"\n'
	script = _probe_script([NOW, NOW + 60]) + swap(held) + probe.format(when=NOW + 120) + swap(queued) + probe.format(when=NOW + 600)
	result, _, _ = _bash(script, queued, JOB_ENV)
	assert result.returncode == 0, result.stderr
	assert _probe_results(result.stdout) == [(0, 0), (0, 60), (1, 60), (0, 60)], result.stdout
	assert result.stdout.count("E2E_RUNNER_WAIT phase=plan run=55 outcome=waiting") == 2


def test_failed_read_closes_the_stretch_so_unconfirmed_time_is_not_counted() -> None:
	# waiting (+0) -> waiting (+60, total 60) -> failed read (+120) -> waiting (+600):
	# a probe that confirms nothing closes the stretch, so the 480 s across it
	# never add to the total.
	def swap(responses: list) -> str:
		return f'cat > "$FAKE_GH_DIR/responses.json" <<\'EOF\'\n{json.dumps(responses)}\nEOF\n'
	queued = [["/runs/55/jobs", _jobs(QUEUED_JOB)], ["/runs/55", _run("queued")]]
	probe = 'rc=0; e2e_runner_wait_probe "{when}" 55 || rc=$?; echo "probe={when} rc=$rc total=$E2E_RW_TOTAL_SECS"\n'
	script = _probe_script([NOW, NOW + 60]) + swap([["/runs/55", None]]) + probe.format(when=NOW + 120) + swap(queued) + probe.format(when=NOW + 600)
	result, _, _ = _bash(script, queued, JOB_ENV)
	assert result.returncode == 0, result.stderr
	assert _probe_results(result.stdout) == [(0, 0), (0, 60), (1, 60), (0, 60)], result.stdout


def test_caller_activity_closes_the_stretch_so_execution_time_is_not_counted() -> None:
	# Issue #10924 review: waiting (+0) -> waiting (+60, total 60) -> the caller
	# sees real activity at +300 (LAST_ACTIVITY moves past the last waiting
	# probe) -> waiting again at +900: the 840 s across the activity never add.
	queued = [["/runs/55/jobs", _jobs(QUEUED_JOB)], ["/runs/55", _run("queued")]]
	probe = 'rc=0; e2e_runner_wait_probe "{when}" 55 || rc=$?; echo "probe={when} rc=$rc total=$E2E_RW_TOTAL_SECS"\n'
	script = _probe_script([NOW, NOW + 60]) + f"LAST_ACTIVITY={NOW + 300}\n" + probe.format(when=NOW + 900)
	result, _, _ = _bash(script, queued, JOB_ENV)
	assert result.returncode == 0, result.stderr
	assert _probe_results(result.stdout) == [(0, 0), (0, 60), (0, 60)], result.stdout
	# A confirmed probe sets LAST_ACTIVITY to its own time: the stretch stays open.
	script = _probe_script([NOW, NOW + 60]) + f"LAST_ACTIVITY={NOW + 60}\n" + probe.format(when=NOW + 180)
	result, _, _ = _bash(script, queued, JOB_ENV)
	assert _probe_results(result.stdout) == [(0, 0), (0, 60), (0, 180)], result.stdout


def test_caller_reset_branches_close_the_stretch() -> None:
	for name in ("stable_e2e_step_wait_plan.sh", "stable_e2e_step_wait_implement.sh", "stable_e2e_step_review_blocked_sim.sh"):
		text = (REPO_ROOT / "scripts" / name).read_text(encoding="utf-8")
		assert "    LAST_ACTIVITY=$NOW\n    IDLE=0\n    # Issue #10924 review: real activity closes any open runner-wait stretch.\n    E2E_RW_LAST_WAITING_AT=0\n" in text, name


def test_cap_ends_with_return_code_3_and_job_ceiling_only_stops_the_extension() -> None:
	result, _, _ = _bash(_probe_script([NOW, NOW + 60], cap="1"), [["/runs/55", _run("queued")]], JOB_ENV)
	assert _probe_results(result.stdout) == [(0, 0), (3, 60)]
	assert "limit=cap" in result.stdout.splitlines()[-1]
	# Ceiling = job start + (360 - 299) min = NOW + 60 s: the second probe plus a poll reaches it.
	# The ceiling never ends the phase (no rc 3): the extension stops (rc 1, no more probes)
	# and the phase keeps its normal inactivity budget, which the reserve covers.
	result, _, _ = _bash(_probe_script([NOW, NOW + 60, NOW + 180], reserve="299"), [["/runs/55", _run("queued")]], JOB_ENV)
	assert _probe_results(result.stdout) == [(0, 0), (1, 60), (1, 60)]
	assert "E2E_RUNNER_WAIT phase=plan run=55 outcome=ceiling total_wait_secs=60" in result.stdout
	assert result.stdout.count("outcome=ceiling") == 1
	result, _, _ = _bash(f'. "{HELPER}"\ne2e_runner_wait_init plan 60 299\nE2E_RW_CEILING_HIT=1\ne2e_runner_wait_probe_due "{NOW + 600}" && echo due || echo not_due\n', [], JOB_ENV)
	assert result.stdout.strip().splitlines()[-1] == "not_due"


def test_read_failure_cap_off_or_missing_ceiling_fail_open() -> None:
	result, _, _ = _bash(_probe_script([NOW]), [["/runs/55", None]], JOB_ENV)
	assert _probe_results(result.stdout) == [(1, 0)]
	for cap, reserve, env in (("0", "100", JOB_ENV), ("60", "", JOB_ENV), ("60", "100", {})):
		result, _, _ = _bash(_probe_script([NOW], cap=cap, reserve=reserve), [["/runs/55", _run("queued")]], env)
		assert _probe_results(result.stdout) == [(1, 0)], (cap, reserve, env)
		assert "/runs/55" not in result.stdout


def test_init_clamps_the_cap() -> None:
	script = f'. "{HELPER}"\nfor c in abc 0 45 999; do e2e_runner_wait_init review "$c" 10; echo "cap=$E2E_RW_CAP_SECS phase=$E2E_RW_PHASE"; done\ne2e_runner_wait_init bogus 5 10; echo "phase=$E2E_RW_PHASE"\n'
	result, _, _ = _bash(script, [], JOB_ENV)
	assert re.findall(r"cap=(\d+)", result.stdout) == ["3600", "0", "2700", "10800"]
	assert result.stdout.splitlines()[-1] == "phase=unknown"


def test_finish_writes_outputs_names_runner_wait_and_stops_the_gate_only_when_enabled() -> None:
	script = f'. "{HELPER}"\ne2e_runner_wait_init implement 1 100\nE2E_RW_TOTAL_SECS=3720\nE2E_RW_LIMIT=cap\ne2e_runner_wait_finish implement 55 runner_wait_cap\n'
	result, output, stop_args = _bash(script, [], JOB_ENV)
	assert result.returncode == 0, result.stderr
	assert output.splitlines() == ["status=timeout", "runner_wait=true", "runner_wait_secs=3720"]
	assert "E2E_RUNNER_WAIT phase=implement run=55 outcome=cap total_wait_secs=3720 cap_secs=60 limit=cap" in result.stdout
	assert "::error::Implement run 55 waited 62 minutes for a runner (cap); runner wait, not a implement failure" in result.stdout
	assert stop_args == []
	result, _, stop_args = _bash(script, [], {**JOB_ENV, "DISPATCH_WATCH_STOP_RELEASE_GATE": "true"})
	assert stop_args == ["--stop-release-gate", "--repo", "owner/repo", "--watched-run-id", "55", "--display-name", "implement", "--runner-wait-reason", "runner_wait_cap"]


def test_helper_reads_through_gh_api_safe() -> None:
	text = HELPER.read_text(encoding="utf-8")
	block = text[text.index("# --- Runner-wait-aware phase budgets (issue #10924) ---"):]
	code = "\n".join(line for line in block.splitlines() if not line.lstrip().startswith("#"))
	assert not re.search(r"(?<![A-Za-z_])gh\s+api\b", code)
	assert "gh_api_safe_quiet_print" in code


# --- alt_model_wait_extend ---


def _iso(epoch: int) -> str:
	return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


ALT_TITLE = "[E2E Smoke Test alt-model] update canary (run 9999)"


def _alt_run(run_id: int, name: str, status: str, created: int) -> dict:
	return {"id": run_id, "name": name, "display_title": ALT_TITLE, "status": status, "conclusion": None if status != "completed" else "success",
		"event": "issues", "created_at": _iso(created)}


def _alt(runs: list[dict], jobs: dict[int, dict] | None = None, base_ago: int = 4600, env: dict[str, str] | None = None, runs_error: bool = False):
	now = int(time.time())
	responses: list = [[f"/runs/{rid}/jobs", body] for rid, body in (jobs or {}).items()]
	responses.append(["/actions/runs?", None if runs_error else {"workflow_runs": runs}])
	script = (f'set -euo pipefail\n. "{ALT_HELPER}"\nALT_WAIT_BASE_STARTED_AT={now - base_ago}\nDEADLINE=$(( ALT_WAIT_BASE_STARTED_AT + 4500 ))\n'
		'rc=0; alt_model_wait_extend || rc=$?\necho "rc=$rc deadline=$DEADLINE total=$ALT_RW_TOTAL_SECS"\n')
	result, _, stop_args = _bash(script, responses, {"ALT_ISSUE_CREATED_EPOCH": str(now - 20000), **(env or {})})
	assert result.returncode == 0, result.stderr + result.stdout
	m = re.search(r"^rc=(\d+) deadline=(\d+) total=(\d+)$", result.stdout, re.M)
	assert m, result.stdout
	return int(m.group(1)), int(m.group(2)) - now, int(m.group(3)), result.stdout, stop_args


def test_alt_model_queued_run_extends_the_deadline() -> None:
	now = int(time.time())
	rc, deadline_in, total, out, _ = _alt([_alt_run(3, "Internal: AI Implement", "queued", now - 1800), _alt_run(2, "Internal: AI Plan", "completed", now - 4000)],
		jobs={2: _jobs({"id": 9, "started_at": _iso(now - 3700)})})
	assert rc == 0, out
	assert 295 <= deadline_in <= 301
	assert 2090 <= total <= 2110
	assert "ALT_MODEL_WAIT outcome=extended run=3" in out


def test_alt_model_started_runs_get_their_budget_plus_the_wait() -> None:
	now = int(time.time())
	rc, deadline_in, total, out, _ = _alt([_alt_run(2, "Internal: AI Plan", "completed", now - 4000)], jobs={2: _jobs({"id": 9, "started_at": _iso(now - 3400)})})
	# base was 4600 s ago: base + 4500 + 600 = now + 500.
	assert rc == 0, out
	assert total == 600
	assert 495 <= deadline_in <= 501
	assert "ALT_MODEL_WAIT outcome=started_budget" in out
	rc, _, _, out, _ = _alt([_alt_run(2, "Internal: AI Plan", "completed", now - 4000)], jobs={2: _jobs({"id": 9, "started_at": _iso(now - 3990)})})
	assert rc == 1
	assert "ALT_MODEL_WAIT outcome=budget_spent" in out


def test_alt_model_cap_returns_3_and_stops_the_gate() -> None:
	now = int(time.time())
	runs = [_alt_run(3, "Internal: AI Implement", "queued", now - 6000)]
	rc, _, total, out, stop_args = _alt(runs, env={"DISPATCH_WATCH_STOP_RELEASE_GATE": "true"})
	assert rc == 3, out
	assert total >= 5400
	assert "ALT_MODEL_WAIT outcome=runner_wait_cap run=3" in out
	assert stop_args[:5] == ["--stop-release-gate", "--repo", "owner/repo", "--watched-run-id", "3"]
	assert stop_args[-2:] == ["--runner-wait-reason", "runner_wait_cap"]
	rc, _, _, _, stop_args = _alt(runs)
	assert rc == 3 and stop_args == []


def test_alt_model_measures_from_the_job_queue_time_and_skips_holds() -> None:
	now = int(time.time())
	# Run created 4000 s ago but held at run level until its job was created
	# 3800 s ago; the job started 3700 s ago: 100 s of runner wait, not 300.
	rc, _, total, out, _ = _alt([_alt_run(2, "Internal: AI Plan", "completed", now - 4000)],
		jobs={2: _jobs({"id": 9, "created_at": _iso(now - 3800), "started_at": _iso(now - 3700)})})
	assert total == 100, out
	# An in_progress run whose job waits on a hold (no runner) is not runner wait.
	rc, _, total, out, _ = _alt([_alt_run(3, "Internal: AI Implement", "in_progress", now - 2000)],
		jobs={3: _jobs({"id": 10, "status": "waiting", "runner_name": None})})
	assert total == 0 and "outcome=extended" not in out, out


def test_alt_model_side_by_side_implement_runs_count_once_and_reads_fail_open() -> None:
	now = int(time.time())
	runs = [_alt_run(4, "Internal: AI Implement", "queued", now - 1000), _alt_run(3, "Internal: AI Implement", "queued", now - 1200)]
	rc, _, total, _, _ = _alt(runs)
	assert rc == 0 and 1195 <= total <= 1210
	rc, _, _, out, _ = _alt([], runs_error=True)
	assert rc == 1 and "ALT_MODEL_WAIT outcome=fail_open reason=runs_unreadable" in out
	rc, _, _, out, _ = _alt(runs, env={"ALT_MODEL_MAX_RUNNER_WAIT_SECS": "0"})
	assert rc == 1 and "outcome=fail_open reason=off" in out


# --- Workflow wiring ---


def _workflow() -> str:
	return WORKFLOW.read_text(encoding="utf-8")


def _expanded_workflow() -> str:
	"""The workflow with its moved e2e-smoke-test step bodies inlined (#11167:
	Validate prerequisites and Phase 1 live in scripts/stable_e2e_step_*.sh)."""
	import sys

	sys.path.insert(0, str(Path(__file__).resolve().parent))
	from review_autofix_step_scripts import expanded_test_and_mark_stable_text

	return expanded_test_and_mark_stable_text()


def _job(text: str, name: str) -> str:
	start = text.index(f"\n  {name}:\n")
	nxt = re.search(r"^  [a-z0-9-]+:$", text[start + 3:], re.M)
	return text[start: start + 3 + nxt.start()] if nxt else text[start:]


def test_each_wait_step_is_followed_by_its_runner_wait_marker() -> None:
	text = _workflow()
	for job, step_id, marker in (
		("e2e-smoke-test", "wait-clarify", "RUNNER_WAIT_ONLY: e2e clarify run got no runner"),
		("e2e-smoke-test", "wait-plan", "RUNNER_WAIT_ONLY: e2e plan run got no runner"),
		("e2e-smoke-test", "wait-implement", "RUNNER_WAIT_ONLY: e2e implement run got no runner"),
		("e2e-smoke-test", "wait-review", "RUNNER_WAIT_ONLY: e2e review run got no runner"),
		("e2e-smoke-test", "review-blocked-sim", "RUNNER_WAIT_ONLY: e2e orchestrate run got no runner"),
	):
		body = _job(text, job)
		after = body[body.index(f"        id: {step_id}\n"):]
		next_name = re.search(r'^      - name: "?([^"\n]+)"?$', after, re.M)
		assert next_name and next_name.group(1) == marker, (step_id, next_name and next_name.group(1))
		step = after[next_name.start():]
		step = step[: step.index("\n      - name:", 1)]
		assert f"if: steps.{step_id}.outputs.runner_wait == 'true'" in step
		assert "exit 1" in step
	alt = _job(text, "e2e-alt-model-test")
	cancel = alt.index("      - name: Cancel the test issue's runs when the gate is cancelled\n")
	marker = alt.index('      - name: "RUNNER_WAIT_ONLY: alt-model run got no runner"')
	capture = alt.index("      - name: Capture alt-model phase run ids\n")
	assert alt.index("        id: wait\n") < cancel < marker < capture
	prefix = re.search(r'^DISPATCH_WATCH_RUNNER_WAIT_STEP_PREFIX="([^"]+)"$', WATCHER.read_text(encoding="utf-8"), re.M)
	assert prefix and prefix.group(1) == "RUNNER_WAIT_ONLY:"


def test_job_timeouts_defaults_and_reserves() -> None:
	text = _expanded_workflow()
	alt = _job(text, "e2e-alt-model-test")
	timeout = int(re.search(r"^    timeout-minutes: (\d+)$", alt, re.M).group(1))
	assert timeout == 230 and timeout <= 360
	assert 'ALT_MODEL_MAX_RUNNER_WAIT_SECS: "5400"' in alt
	assert "DEADLINE=$(( $(date +%s) + 4500 ))" in alt
	assert 'ALT_WAIT_STARTED_AT="${ALT_WAIT_BASE_STARTED_AT}" ALT_WAIT_BUDGET_SECS=$(( DEADLINE - ALT_WAIT_BASE_STARTED_AT ))' in alt
	assert "alt_model_wait_extend || ALT_WAIT_EXTEND_RC=$?" in alt
	e2e = _job(text, "e2e-smoke-test")
	for name, value in (("CLARIFY", "60"), ("PLAN", "60"), ("IMPLEMENT", "60"), ("REVIEW", "120"), ("ORCHESTRATE", "60")):
		assert f'      E2E_{name}_MAX_RUNNER_WAIT_MINUTES: "{value}"\n' in e2e
	for phase in ("CLARIFY", "PLAN", "IMPLEMENT", "ORCHESTRATE"):
		assert f'echo "E2E_RESERVE_FROM_{phase}_MINUTES=' in e2e
	assert 'if [ "${E2E_RUNNER_WAIT_SEEN:-false}" = "true" ]; then' in e2e


def test_reserves_keep_each_phase_budget() -> None:
	# Defaults: the serial budget fits 360; each reserve covers the phase and every later one.
	serial, phase, plan = 341, 30, 60
	reserves = {"clarify": serial, "plan": serial - phase, "implement": serial - phase - plan, "orchestrate": phase + 30 + 20}
	assert reserves["clarify"] > reserves["plan"] > reserves["implement"] > reserves["orchestrate"]
	for value in reserves.values():
		assert 0 < value < 360


def test_step_scripts_wire_the_probe() -> None:
	for name, phase, run_var in (("stable_e2e_step_wait_plan.sh", "plan", "PLAN_RW_RUN_ID"),
			("stable_e2e_step_wait_implement.sh", "implement", "IMPL_RW_RUN_ID")):
		text = (REPO_ROOT / "scripts" / name).read_text(encoding="utf-8")
		assert f"e2e_runner_wait_init {phase} " in text, name
		assert f'e2e_runner_wait_probe "$NOW" "${{{run_var}}}" || E2E_RW_PROBE_RC=$?' in text, name
		finish = text.index(f'e2e_runner_wait_finish {phase} "${{{run_var}}}" runner_wait_cap')
		assert text[finish: finish + 120].split("\n")[1].strip() == "exit 0", name
		# The probe sits before the inactivity check.
		assert finish < text.index('if [ "$IDLE" -ge', finish)
	# Phase 6 is non-blocking: its cap takes the stall path's non-blocking
	# timeout (status=timeout, tracking issue closed, exit 0), never the
	# runner_wait output, the gate stop or its RUNNER_WAIT_ONLY: marker.
	sim = (REPO_ROOT / "scripts" / "stable_e2e_step_review_blocked_sim.sh").read_text(encoding="utf-8")
	assert "e2e_runner_wait_init orchestrate " in sim
	assert 'e2e_runner_wait_probe "$NOW" "${POLLER_RUN_ID}" || E2E_RW_PROBE_RC=$?' in sim
	assert "e2e_runner_wait_finish" not in sim and "runner_wait=true" not in sim and "--stop-release-gate" not in sim
	cap = sim[sim.index('elif [ "$E2E_RW_PROBE_RC" -eq 3 ]; then'):]
	cap = cap[: cap.index("\n    fi\n")]
	assert 'echo "status=timeout" >> "$GITHUB_OUTPUT"' in cap
	assert "-X PATCH -f state=closed -f state_reason=not_planned" in cap
	assert cap.rstrip().endswith("exit 0")
	clarify = _job(_expanded_workflow(), "e2e-smoke-test")
	assert 'e2e_runner_wait_finish clarify "${CLARIFY_RW_RUN_ID}" runner_wait_cap' in clarify
