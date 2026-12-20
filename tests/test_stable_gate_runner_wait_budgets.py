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


# --- Runner-aware completion clock in the dispatch watcher (issue #11042) ---
#
# Gate run 48441509263 (2026-12-10): the validate child got its runner 25m43s
# after dispatch, the 1800 s watch (counted from dispatch) ran out while it was
# still running, and the gate cancelled itself as a runner wait. The watcher
# now counts the completion watch from the child's runner, bounded by
# --max-runner-wait-secs. These tests drive the real watcher on a virtual clock.

# Virtual clock: `date +%s` is STUB_CLOCK_BASE plus the offset in FAKE_GH_DIR/clock;
# every other `date` call goes to the real one. `sleep` advances the offset.
CLOCK_DATE = """#!/usr/bin/env bash
if [ "$#" -eq 1 ] && [ "$1" = "+%s" ]; then
	echo "$(( STUB_CLOCK_BASE + $(cat "${FAKE_GH_DIR}/clock") ))"
	exit 0
fi
exec "${STUB_REAL_DATE}" "$@"
"""
CLOCK_SLEEP = """#!/usr/bin/env bash
echo "$(( $(cat "${FAKE_GH_DIR}/clock") + ${1%.*} ))" > "${FAKE_GH_DIR}/clock"
"""
# Child run 4242: queued for CHILD_QUEUE_SECS after `gh workflow run` (-1 =
# never gets a runner), then in_progress for CHILD_RUN_SECS, then success. The
# gate run (owner/gate #9999) has no jobs, so the gate stop goes ahead.
CLOCK_GH = r"""#!/usr/bin/env python3
import json, os, subprocess, sys, time
root = os.environ["FAKE_GH_DIR"]
args = sys.argv[1:]
with open(os.path.join(root, "calls.log"), "a") as fh:
    fh.write(" ".join(args) + "\n")
now = int(open(os.path.join(root, "clock")).read().strip() or 0)
dispatched_file = os.path.join(root, "dispatched")
if args[:2] == ["workflow", "run"]:
    open(dispatched_file, "w").write(str(now))
    sys.exit(0)
jq = None
path = ""
i = 1
while i < len(args):
    if args[i] == "--jq":
        jq = args[i + 1]; i += 2; continue
    if args[i] in ("-X", "-f", "-F"):
        i += 2; continue
    if not args[i].startswith("-") and not path:
        path = args[i]
    i += 1
base = int(os.environ["STUB_CLOCK_BASE"])
queue = int(os.environ["CHILD_QUEUE_SECS"])
run = int(os.environ["CHILD_RUN_SECS"])
dispatched = int(open(dispatched_file).read()) if os.path.exists(dispatched_file) else None
iso = lambda off: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(base + off))
status, conclusion = "queued", None
if dispatched is not None and queue >= 0 and now - dispatched >= queue:
    status = "in_progress" if now - dispatched < queue + run else "completed"
    conclusion = "success" if status == "completed" else None
if status == "queued":
    child_jobs = [{"id": 1, "status": "queued", "runner_name": None, "conclusion": None, "steps": []}]
else:
    child_jobs = [{"id": 1, "status": status, "runner_name": "GitHub Actions 7", "conclusion": conclusion,
        "steps": [{"name": "Set up job", "started_at": iso(dispatched + queue), "conclusion": conclusion}]}]
if path.endswith("/cancel"):
    body = {}
elif "/actions/runs/9999/jobs" in path:
    body = {"total_count": 0, "jobs": []}
elif path.endswith("runs?event=workflow_dispatch&per_page=1"):
    body = {"workflow_runs": []}
elif "runs?event=workflow_dispatch&" in path:
    body = {"workflow_runs": [] if dispatched is None else [{"id": 4242, "created_at": iso(dispatched)}]}
elif "/actions/runs/4242/jobs" in path:
    body = {"total_count": len(child_jobs), "jobs": child_jobs}
elif path.endswith("/actions/runs/4242"):
    body = {"id": 4242, "status": status, "conclusion": conclusion}
else:
    sys.stderr.write("HTTP 404: Not Found\n"); sys.exit(1)
text = json.dumps(body)
if jq:
    sys.stdout.write(subprocess.run(["jq", "-r", jq], input=text, capture_output=True, text=True, check=True).stdout)
else:
    sys.stdout.write(text + "\n")
"""


def _watch(queue: int, run: int, extra_args: list[str] | None = None, env: dict[str, str] | None = None,
		poll: int = 20) -> tuple[int, str, str, list[str], int]:
	"""Runs the validate dispatch's watcher call; returns rc, stdout+stderr, outputs, gh calls, virtual secs."""
	real_date = subprocess.run(["bash", "-c", "command -v date"], capture_output=True, text=True, check=True).stdout.strip()
	with tempfile.TemporaryDirectory() as temp:
		root = Path(temp)
		bin_dir = root / "bin"
		bin_dir.mkdir()
		for name, body in (("gh", CLOCK_GH), ("date", CLOCK_DATE), ("sleep", CLOCK_SLEEP)):
			(bin_dir / name).write_text(body, encoding="utf-8")
			(bin_dir / name).chmod(0o755)
		(root / "clock").write_text("0", encoding="utf-8")
		(root / "calls.log").write_text("", encoding="utf-8")
		run_env = {key: value for key, value in os.environ.items() if not key.startswith(("GH_READ", "DISPATCH_", "GITHUB_"))}
		run_env.update({"PATH": f"{bin_dir}:{run_env.get('PATH', '/usr/bin:/bin')}", "FAKE_GH_DIR": temp,
			"STUB_CLOCK_BASE": str(NOW), "STUB_REAL_DATE": real_date, "CHILD_QUEUE_SECS": str(queue),
			"CHILD_RUN_SECS": str(run), "GITHUB_OUTPUT": str(root / "output"), "GITHUB_REPOSITORY": "owner/gate",
			"GITHUB_RUN_ID": "9999", "DISPATCH_WATCH_STOP_RELEASE_GATE": "true", "TZ": "UTC"})
		run_env.update(env or {})
		args = ["bash", str(WATCHER), "--repo", "owner/repo", "--workflow", "internal-validate.yml", "--display-name", "validate",
			"--registration-timeout-secs", "1800", "--registration-poll-interval-secs", "5",
			"--completion-timeout-secs", "1800", "--completion-poll-interval-secs", str(poll),
			"--allowed-conclusions", "success,failure", *(extra_args if extra_args is not None else ["--max-runner-wait-secs", "3600"])]
		result = subprocess.run(args, cwd=REPO_ROOT, env=run_env, capture_output=True, text=True, timeout=300, check=False)
		output = (root / "output").read_text(encoding="utf-8") if (root / "output").exists() else ""
		calls = (root / "calls.log").read_text(encoding="utf-8").splitlines()
		elapsed = int((root / "clock").read_text(encoding="utf-8").strip())
		return result.returncode, result.stdout + result.stderr, output, calls, elapsed


def test_validate_child_late_runner_finishes_without_gate_stop() -> None:
	# Queued 1543 s (the 25m43s of 2026-12-10), runs 300 s, finishes success.
	rc, out, output, calls, _ = _watch(1543, 300)
	assert rc == 0, out
	assert "workflow_conclusion=success" in output.splitlines(), output
	started = re.search(r"^DISPATCH_WATCH_RUNNER_CLOCK outcome=started run=4242 waited_secs=(\d+) credit_secs=(\d+) cap_secs=3600$", out, re.M)
	assert started and started.group(1) == started.group(2) and 1543 <= int(started.group(1)) <= 1563, out
	assert "RELEASE_GATE_RUNNER_WAIT" not in out and "DISPATCH_WATCH_RESULT" not in out, out
	assert not [c for c in calls if "/cancel" in c], calls


def test_validate_child_late_runner_with_clock_off_replays_the_incident() -> None:
	rc, out, output, calls, _ = _watch(1543, 300, env={"DISPATCH_WATCH_RUNNER_CLOCK_ENABLED": "false"})
	assert rc == 1, out
	assert "DISPATCH_WATCH_RUNNER_CLOCK" not in out, out
	assert "DISPATCH_WATCH_RESULT outcome=runner_wait run=4242 reason=late_assigned" in out, out
	assert "RELEASE_GATE_RUNNER_WAIT outcome=cancel_requested gate_run=9999 watched_run=4242 reason=late_assigned display_name=validate" in out, out
	assert "watch_result=runner_wait" in output.splitlines(), output


def test_validate_child_never_assigned_still_stops_gate_as_runner_wait() -> None:
	rc, out, output, calls, elapsed = _watch(-1, 0, poll=60)
	assert rc == 1, out
	assert re.search(r"^DISPATCH_WATCH_RUNNER_CLOCK outcome=cap_reached run=4242 waited_secs=\d+ cap_secs=3600$", out, re.M), out
	assert "outcome=started" not in out, out
	assert "DISPATCH_WATCH_RESULT outcome=runner_wait run=4242 reason=never_assigned" in out, out
	assert "RELEASE_GATE_RUNNER_WAIT outcome=cancel_requested gate_run=9999 watched_run=4242 reason=never_assigned display_name=validate" in out, out
	assert "watch_result=runner_wait" in output.splitlines(), output
	assert out.rstrip().splitlines()[-1] == "::error::validate run #4242 timed out", out
	assert elapsed >= 1800 + 3600, elapsed
	assert "api -X POST repos/owner/repo/actions/runs/4242/cancel" in calls, calls


def test_runner_after_the_cap_keeps_the_capped_credit() -> None:
	# Runner at 4000 s (past the 3600 s cap), done at 4300 s: within 1800 + 3600.
	rc, out, output, _, _ = _watch(4000, 300, poll=60)
	assert rc == 0, out
	assert re.search(r"^DISPATCH_WATCH_RUNNER_CLOCK outcome=started run=4242 waited_secs=\d+ credit_secs=3600 cap_secs=3600$", out, re.M), out
	assert "workflow_conclusion=success" in output.splitlines(), output


def test_runner_after_the_cap_that_overruns_is_still_a_runner_wait() -> None:
	# Runner at 4000 s (past the 3600 s cap), still running at 1800 + 3600: the
	# queue wait beyond the cap caused the overrun, so it is a runner wait, not ran_early.
	rc, out, output, calls, _ = _watch(4000, 2000, poll=60)
	assert rc == 1, out
	assert "DISPATCH_WATCH_RESULT outcome=runner_wait run=4242 reason=late_assigned" in out, out
	assert "reason=ran_early" not in out, out
	assert "RELEASE_GATE_RUNNER_WAIT outcome=cancel_requested gate_run=9999 watched_run=4242 reason=late_assigned display_name=validate" in out, out
	assert "watch_result=runner_wait" in output.splitlines(), output
	assert "api -X POST repos/owner/repo/actions/runs/4242/cancel" in calls, calls


def test_runner_clock_flag_validation() -> None:
	rc, out, _, calls, _ = _watch(0, 60, extra_args=["--max-runner-wait-secs", "abc"])
	assert rc == 2 and "max runner wait must be an integer" in out, out
	assert calls == [], calls
	rc, out, _, _, _ = _watch(0, 60, extra_args=["--max-runner-wait-secs", "99999"])
	assert rc == 0 and "::warning::--max-runner-wait-secs is above 10800; using 10800" in out, out
	assert "cap_secs=10800" in out, out
	rc, out, _, _, _ = _watch(0, 60, env={"DISPATCH_WATCH_RUNNER_CLOCK_ENABLED": "maybe"})
	assert rc == 0 and "::warning::DISPATCH_WATCH_RUNNER_CLOCK_ENABLED is neither true nor false; treating it as false" in out, out
	assert "DISPATCH_WATCH_RUNNER_CLOCK " not in out and "maybe" not in out, out
	# Without the flag the watcher behaves as before.
	rc, out, _, _, _ = _watch(0, 60, extra_args=[])
	assert rc == 0 and "DISPATCH_WATCH_RUNNER_CLOCK" not in out, out


# (job, step name, step id, cap secs, step timeout minutes or None, job timeout minutes, marker)
RUNNER_CLOCK_STEPS = (
	("validate-standalone-test", "Dispatch internal-validate.yml standalone", "dispatch", 3600, 117, 139,
		"RUNNER_WAIT_ONLY: validate run got no runner"),
	("orchestrate-decompose-test", "Dispatch internal-orchestrate.yml with multi-issue project", "dispatch", 3600, None, 173,
		"RUNNER_WAIT_ONLY: orchestrate decompose run got no runner"),
	("orphan-workflows-test", "Dispatch & watch — validation-refresh", "dispatch_validation_refresh", 1800, 149, 353,
		"RUNNER_WAIT_ONLY: validation-refresh run got no runner"),
	("orphan-workflows-test", "Dispatch & watch — update_workflows (allow_workflow_edits=false)", "dispatch_update_workflows", 1800, 67, 353,
		"RUNNER_WAIT_ONLY: update_workflows run got no runner"),
	("orphan-workflows-test", "Dispatch & watch — internal-memory-maintenance", "dispatch_memory_maintenance", 1800, 97, 353,
		"RUNNER_WAIT_ONLY: memory-maintenance run got no runner"),
)


def test_gate_dispatch_steps_wire_runner_clock_and_markers() -> None:
	text = _workflow()
	env_block = text[text.index("\nenv:\n"):text.index("\njobs:\n")]
	assert "  DISPATCH_WATCH_RUNNER_CLOCK_ENABLED: ${{ vars.DISPATCH_WATCH_RUNNER_CLOCK_ENABLED || 'true' }}\n" in env_block
	watcher = WATCHER.read_text(encoding="utf-8")
	assert "\t\t--max-runner-wait-secs)\n" in watcher
	guard = "if grep -q -- '--max-runner-wait-secs)' ./scripts/dispatch_and_watch_workflow_run.sh; then\n"
	for job, name, step_id, cap, step_minutes, job_minutes, marker in RUNNER_CLOCK_STEPS:
		body = _job(text, job)
		assert int(re.search(r"^    timeout-minutes: (\d+)$", body, re.M).group(1)) == job_minutes <= 360, job
		start = body.index(f"      - name: {name}\n")
		end = body.index("\n      - name: ", start + 1)
		step = body[start:end]
		assert f"        id: {step_id}\n" in step, name
		limit = re.search(r"^        timeout-minutes: (\d+)$", step, re.M)
		assert (int(limit.group(1)) if limit else None) == step_minutes, name
		assert guard in step and f"            DW_RUNNER_WAIT_ARGS=(--max-runner-wait-secs {cap})\n" in step, name
		assert '            "${DW_RUNNER_WAIT_ARGS[@]}" \\\n' in step, name
		after = body[end + 1:]
		nxt = after[: after.index("\n      - name: ", 1)] if "\n      - name: " in after[1:] else after
		assert nxt.startswith(f'      - name: "{marker}"\n'), (name, nxt[:120])
		assert f"        if: steps.{step_id}.outputs.watch_result == 'runner_wait'\n" in nxt, name
		assert "exit 1" in nxt, name
	# The snapshot-only dispatch never waits for completion, so a runner wait cannot fail it.
	assert "--max-runner-wait-secs" not in _job(text, "workflow-log-analysis-test")
