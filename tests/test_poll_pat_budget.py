"""Contract tests for the poll job's GH_PAT budget controls (issue #10567).

Covers gh_poll_optional_step_gate / _gh_poll_idle_tick_index in
scripts/gh_helpers.sh (budget floor, breaker reuse, idle-tick backoff), the
workflow wiring in .github/workflows/orchestrate_poll.yml (step ids, the gate
preambles on optional steps only, the consumer-health deferral guard, the
job-level defaults) and the inline gates in scripts/orchestrate_poll_process.sh,
plus the cache-first order of the stall in-flight check.

Text-based on purpose: no PyYAML needed.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from agents_doc import changelog_fragment_or_text, fragment_or_agents_text  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
HELPERS = REPO_ROOT / "scripts" / "gh_helpers.sh"
POLLER = REPO_ROOT / "scripts" / "orchestrate_poll_process.sh"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "orchestrate_poll.yml"

OPTIONAL_STEPS = {
	# step name: (step id used by the gate, gate argument suffix)
	"Run standalone stall recovery without active projects": ("standalone_stall_recovery", " idle"),
	"Run standalone PR sweeps without active projects": ("standalone_pr_sweeps", " idle"),
	"Run daily consumer health check": ("consumer_health", ""),
	"Publish state snapshot branch": ("state_snapshot_publish", ""),
}
MANDATORY_STEPS = (
	"Release merge-queued PRs (merge train backstop)",
	"Process each tracking issue",
	"Queue a follow-up poll after progress",
	# The poller gates only run_unblock_scan in this step; its latch release
	# and post-merge verify run on every idle tick.
	"Run unblock scan without active projects",
)
STEP_IDS = {
	"Release merge-queued PRs (merge train backstop)": "merge_train_release",
	"Process each tracking issue": "process_tracking",
	"Run standalone stall recovery without active projects": "standalone_stall_recovery",
	"Run unblock scan without active projects": "unblock_scan",
	"Run standalone PR sweeps without active projects": "standalone_pr_sweeps",
	"Publish state snapshot branch": "state_snapshot_publish",
	"Queue a follow-up poll after progress": "followup_poll",
}


# ---------------------------------------------------------------------------
# Harness
# ---------------------------------------------------------------------------

def _fake_gh(tmp_path: Path, body: str) -> Path:
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir(exist_ok=True)
	gh = bin_dir / "gh"
	gh.write_text('#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> "${GH_CALLS}"\n' + body)
	gh.chmod(0o755)
	return bin_dir


def _env(tmp_path: Path, bin_dir: Path, **extra: str) -> dict[str, str]:
	env = {
		"PATH": f"{bin_dir}:/usr/bin:/bin",
		"HOME": str(tmp_path),
		"TMPDIR": str(tmp_path),
		"GH_CALLS": str(tmp_path / "gh_calls"),
		"GH_RATE_LIMIT_BREAKER_FILE": str(tmp_path / "breaker"),
		"GITHUB_OUTPUT": str(tmp_path / "github_output"),
		"GH_CALL_COUNTER_ENABLED": "false",
		# Issue #11106: the release-gate reserve band has its own tests below;
		# the floor and idle tests keep the pre-#11106 band-free behaviour.
		"POLL_RELEASE_GATE_PAT_RESERVE": "0",
	}
	env.update(extra)
	return env


def _gate(tmp_path: Path, remaining: str = "2000", args: str = "unblock_scan", pre: str = "",
		gh_rc: int = 0, **extra: str) -> subprocess.CompletedProcess[str]:
	bin_dir = _fake_gh(tmp_path, f'echo "{remaining}"\nexit {gh_rc}\n')
	script = f'source "{HELPERS}"\n{pre}\nrc=0\ngh_poll_optional_step_gate {args} || rc=$?\necho "rc=${{rc}}"\n'
	return subprocess.run(["bash", "-c", script], env=_env(tmp_path, bin_dir, **extra),
		capture_output=True, text=True, timeout=60)


def _gh_calls(tmp_path: Path) -> list[str]:
	path = tmp_path / "gh_calls"
	return path.read_text().splitlines() if path.exists() else []


# ---------------------------------------------------------------------------
# Budget floor
# ---------------------------------------------------------------------------

def test_defers_below_the_default_floor(tmp_path: Path) -> None:
	result = _gate(tmp_path, remaining="1499")
	assert "rc=1" in result.stdout, result.stderr
	assert "POLL_BUDGET_DEFER step=unblock_scan remaining=1499 floor=1500 outcome=deferred reason=floor" in result.stdout
	assert _gh_calls(tmp_path) == ["api rate_limit --jq .resources.core.remaining"]


@pytest.mark.parametrize("remaining", ["1500", "4999"])
def test_runs_at_or_above_the_floor(tmp_path: Path, remaining: str) -> None:
	result = _gate(tmp_path, remaining=remaining)
	assert "rc=0" in result.stdout, result.stderr
	assert f"POLL_BUDGET_DEFER step=unblock_scan remaining={remaining} floor=1500 outcome=run" in result.stdout


def test_floor_from_variable(tmp_path: Path) -> None:
	result = _gate(tmp_path, remaining="2500", POLL_OPTIONAL_PAT_FLOOR="3000")
	assert "rc=1" in result.stdout
	assert "remaining=2500 floor=3000 outcome=deferred reason=floor" in result.stdout


def test_floor_zero_turns_the_gate_off_without_a_read(tmp_path: Path) -> None:
	(tmp_path / "breaker").write_text(f"core {int(time.time()) + 3600}\n")
	result = _gate(tmp_path, remaining="1", POLL_OPTIONAL_PAT_FLOOR="0")
	assert "rc=0" in result.stdout, result.stderr
	assert "POLL_BUDGET_DEFER" not in result.stdout
	assert _gh_calls(tmp_path) == []


@pytest.mark.parametrize("floor", ["abc", "-5", "1.5", ""])
def test_invalid_floor_falls_back_to_1500(tmp_path: Path, floor: str) -> None:
	result = _gate(tmp_path, remaining="1400", POLL_OPTIONAL_PAT_FLOOR=floor)
	assert "rc=1" in result.stdout
	assert "floor=1500 outcome=deferred" in result.stdout


@pytest.mark.parametrize(("remaining", "gh_rc"), [("", 1), ("oops", 0), ("12x", 0)])
def test_failed_read_fails_open(tmp_path: Path, remaining: str, gh_rc: int) -> None:
	result = _gate(tmp_path, remaining=remaining, gh_rc=gh_rc)
	assert "rc=0" in result.stdout, result.stderr
	assert "POLL_BUDGET_DEFER step=unblock_scan remaining=unknown floor=1500 outcome=run" in result.stdout
	# The gate never trips the breaker.
	assert not (tmp_path / "breaker").exists()


def test_active_breaker_defers_without_a_read(tmp_path: Path) -> None:
	(tmp_path / "breaker").write_text(f"core {int(time.time()) + 3600}\n")
	result = _gate(tmp_path, remaining="4000")
	assert "rc=1" in result.stdout
	assert "POLL_BUDGET_DEFER step=unblock_scan remaining=unknown floor=1500 outcome=deferred reason=breaker" in result.stdout
	assert _gh_calls(tmp_path) == []


def test_expired_breaker_is_ignored(tmp_path: Path) -> None:
	(tmp_path / "breaker").write_text("core 1\n")
	result = _gate(tmp_path, remaining="4000")
	assert "rc=0" in result.stdout


def test_step_id_is_sanitized(tmp_path: Path) -> None:
	result = _gate(tmp_path, remaining="10", args='"bad id\\n::x"')
	assert "POLL_BUDGET_DEFER step=bad_id_n__x remaining=10" in result.stdout


# ---------------------------------------------------------------------------
# Idle-tick backoff
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(("epoch", "tick"), [("0", "0"), ("899", "0"), ("900", "1"), ("1800", "2"), ("1799999", "1999")])
def test_tick_index(tmp_path: Path, epoch: str, tick: str) -> None:
	result = subprocess.run(["bash", "-c", f'source "{HELPERS}"\n_gh_poll_idle_tick_index {epoch}'],
		env=_env(tmp_path, tmp_path), capture_output=True, text=True, timeout=60)
	assert result.returncode == 0 and result.stdout == f"{tick}\n"


@pytest.mark.parametrize("epoch", ["", "x", "-1", "1.5"])
def test_tick_index_rejects_invalid_input(tmp_path: Path, epoch: str) -> None:
	result = subprocess.run(["bash", "-c", f'source "{HELPERS}"\n_gh_poll_idle_tick_index "{epoch}"'],
		env=_env(tmp_path, tmp_path), capture_output=True, text=True, timeout=60)
	assert result.returncode == 1 and result.stdout == ""


def _stub_date(epoch: int) -> str:
	return f"date() {{ echo {epoch}; }}"


@pytest.mark.parametrize("epoch", [900, 1800, 2700])
def test_every_one_tick_is_todays_behaviour(tmp_path: Path, epoch: int) -> None:
	result = _gate(tmp_path, args="unblock_scan idle", pre=_stub_date(epoch),
		GITHUB_EVENT_NAME="schedule", POLL_IDLE_SWEEP_EVERY_N_TICKS="1")
	assert "rc=0" in result.stdout
	assert "POLL_IDLE_SWEEP" not in result.stdout


def test_every_two_ticks_runs_on_even_and_skips_odd(tmp_path: Path) -> None:
	even = _gate(tmp_path, args="unblock_scan idle", pre=_stub_date(1800),
		GITHUB_EVENT_NAME="schedule", POLL_IDLE_SWEEP_EVERY_N_TICKS="2")
	assert "rc=0" in even.stdout
	assert "POLL_IDLE_SWEEP outcome=run tick=2 every=2 step=unblock_scan" in even.stdout
	(tmp_path / "gh_calls").unlink(missing_ok=True)
	odd = _gate(tmp_path, args="unblock_scan idle", pre=_stub_date(2700),
		GITHUB_EVENT_NAME="schedule", POLL_IDLE_SWEEP_EVERY_N_TICKS="2")
	assert "rc=1" in odd.stdout
	assert "POLL_IDLE_SWEEP outcome=skip tick=3 every=2 step=unblock_scan" in odd.stdout
	# An off-tick skip needs no budget read.
	assert _gh_calls(tmp_path) == []
	assert "POLL_BUDGET_DEFER" not in odd.stdout


@pytest.mark.parametrize("event", ["workflow_dispatch", "repository_dispatch", "workflow_run", ""])
def test_non_scheduled_runs_always_act(tmp_path: Path, event: str) -> None:
	result = _gate(tmp_path, args="unblock_scan idle", pre=_stub_date(2700),
		GITHUB_EVENT_NAME=event, POLL_IDLE_SWEEP_EVERY_N_TICKS="2")
	assert "rc=0" in result.stdout
	assert "POLL_IDLE_SWEEP" not in result.stdout


def test_idle_backoff_needs_the_idle_argument(tmp_path: Path) -> None:
	result = _gate(tmp_path, args="unblock_scan", pre=_stub_date(2700),
		GITHUB_EVENT_NAME="schedule", POLL_IDLE_SWEEP_EVERY_N_TICKS="2")
	assert "rc=0" in result.stdout
	assert "POLL_IDLE_SWEEP" not in result.stdout


@pytest.mark.parametrize("every", ["0", "-2", "abc", "02x", ""])
def test_invalid_every_falls_back_to_two(tmp_path: Path, every: str) -> None:
	"""Issue #11106: the default (and the fallback) is 2, so tick 3 skips."""
	result = _gate(tmp_path, args="unblock_scan idle", pre=_stub_date(2700),
		GITHUB_EVENT_NAME="schedule", POLL_IDLE_SWEEP_EVERY_N_TICKS=every)
	assert "rc=1" in result.stdout
	assert "POLL_IDLE_SWEEP outcome=skip tick=3 every=2 step=unblock_scan" in result.stdout


def test_unset_every_defaults_to_two_on_schedule(tmp_path: Path) -> None:
	result = _gate(tmp_path, args="unblock_scan idle", pre=_stub_date(2700), GITHUB_EVENT_NAME="schedule")
	assert "rc=1" in result.stdout
	assert "POLL_IDLE_SWEEP outcome=skip tick=3 every=2 step=unblock_scan" in result.stdout
	dispatched = _gate(tmp_path, args="unblock_scan idle", pre=_stub_date(2700), GITHUB_EVENT_NAME="workflow_dispatch")
	assert "rc=0" in dispatched.stdout and "POLL_IDLE_SWEEP" not in dispatched.stdout


def test_idle_tick_is_shared_through_runner_temp(tmp_path: Path) -> None:
	"""The first idle gate of a job writes the tick to RUNNER_TEMP; later steps reuse it."""
	runner_temp = tmp_path / "runner_temp"
	runner_temp.mkdir()
	github_env = tmp_path / "github_env"
	github_env.write_text("")
	first = _gate(tmp_path, args="unblock_scan idle", pre=_stub_date(1800),
		GITHUB_EVENT_NAME="schedule", POLL_IDLE_SWEEP_EVERY_N_TICKS="2",
		RUNNER_TEMP=str(runner_temp), GITHUB_ENV=str(github_env))
	assert "rc=0" in first.stdout
	assert (runner_temp / "poll_idle_tick").read_text() == "2\n"
	# Nothing is exported to later steps' environment (steps holding GH_PAT source gh_helpers.sh).
	assert github_env.read_text() == ""
	# A later step crosses into tick 3 by the clock but keeps the job's tick from the file.
	later = _gate(tmp_path, args="standalone_pr_sweeps idle", pre=_stub_date(2700),
		GITHUB_EVENT_NAME="schedule", POLL_IDLE_SWEEP_EVERY_N_TICKS="2",
		RUNNER_TEMP=str(runner_temp), GITHUB_ENV=str(github_env))
	assert "rc=0" in later.stdout
	assert "POLL_IDLE_SWEEP outcome=run tick=2 every=2 step=standalone_pr_sweeps" in later.stdout
	assert (runner_temp / "poll_idle_tick").read_text() == "2\n"
	assert github_env.read_text() == ""


def test_idle_tick_env_value_wins_over_the_runner_temp_file(tmp_path: Path) -> None:
	runner_temp = tmp_path / "runner_temp"
	runner_temp.mkdir()
	(runner_temp / "poll_idle_tick").write_text("3\n")
	result = _gate(tmp_path, args="unblock_scan idle", pre=_stub_date(2700),
		GITHUB_EVENT_NAME="schedule", POLL_IDLE_SWEEP_EVERY_N_TICKS="2",
		RUNNER_TEMP=str(runner_temp), POLL_IDLE_TICK="2")
	assert "POLL_IDLE_SWEEP outcome=run tick=2 every=2 step=unblock_scan" in result.stdout


@pytest.mark.parametrize("content", ["", "x\n", "-1\n", "007\n"])
def test_invalid_runner_temp_tick_falls_back_to_the_clock(tmp_path: Path, content: str) -> None:
	runner_temp = tmp_path / "runner_temp"
	runner_temp.mkdir()
	(runner_temp / "poll_idle_tick").write_text(content)
	result = _gate(tmp_path, args="unblock_scan idle", pre=_stub_date(2700),
		GITHUB_EVENT_NAME="schedule", POLL_IDLE_SWEEP_EVERY_N_TICKS="2", RUNNER_TEMP=str(runner_temp))
	assert "rc=1" in result.stdout
	assert "POLL_IDLE_SWEEP outcome=skip tick=3 every=2 step=unblock_scan" in result.stdout
	assert (runner_temp / "poll_idle_tick").read_text() == "3\n"


def test_symlinked_runner_temp_tick_is_neither_read_nor_written(tmp_path: Path) -> None:
	runner_temp = tmp_path / "runner_temp"
	runner_temp.mkdir()
	target = tmp_path / "elsewhere"
	target.write_text("2\n")
	(runner_temp / "poll_idle_tick").symlink_to(target)
	result = _gate(tmp_path, args="unblock_scan idle", pre=_stub_date(2700),
		GITHUB_EVENT_NAME="schedule", POLL_IDLE_SWEEP_EVERY_N_TICKS="2", RUNNER_TEMP=str(runner_temp))
	assert "POLL_IDLE_SWEEP outcome=skip tick=3 every=2 step=unblock_scan" in result.stdout
	assert target.read_text() == "2\n"


@pytest.mark.parametrize("bad", ["", "x", "-1", "007"])
def test_invalid_shared_tick_falls_back_to_the_clock(tmp_path: Path, bad: str) -> None:
	result = _gate(tmp_path, args="unblock_scan idle", pre=_stub_date(2700),
		GITHUB_EVENT_NAME="schedule", POLL_IDLE_SWEEP_EVERY_N_TICKS="2", POLL_IDLE_TICK=bad)
	assert "rc=1" in result.stdout
	assert "POLL_IDLE_SWEEP outcome=skip tick=3 every=2 step=unblock_scan" in result.stdout


def test_gate_is_safe_under_set_euo_pipefail(tmp_path: Path) -> None:
	bin_dir = _fake_gh(tmp_path, 'echo 10\n')
	script = (
		f'set -euo pipefail\nsource "{HELPERS}"\n'
		'if gh_poll_optional_step_gate unblock_scan idle; then echo RUN; else echo SKIP; fi\n'
		'gh_poll_optional_step_gate unblock_scan || echo SKIP2\necho survived\n'
	)
	result = subprocess.run(["bash", "-c", script], env=_env(tmp_path, bin_dir), capture_output=True, text=True, timeout=60)
	assert result.returncode == 0, result.stderr
	lines = result.stdout.splitlines()
	assert [line for line in lines if not line.startswith("POLL_")] == ["SKIP", "SKIP2", "survived"]


# ---------------------------------------------------------------------------
# Workflow wiring
# ---------------------------------------------------------------------------

def _poll_job() -> str:
	text = WORKFLOW.read_text()
	start = text.index("\n  poll:\n")
	end = re.compile(r"\n  [A-Za-z0-9_-]+:\n").search(text, start + 1)
	return text[start:end.start() if end else len(text)]


def _step(name: str) -> str:
	job = _poll_job()
	key = f"\n      - name: {name}\n"
	assert job.count(key) == 1, name
	start = job.index(key) + 1
	end = job.find("\n      - name: ", start + 1)
	return job[start:end if end != -1 else len(job)]


def _run_body(step: str) -> str:
	lines = step.splitlines()
	idx = next(i for i, line in enumerate(lines) if line.startswith("        run: |"))
	body = []
	for line in lines[idx + 1:]:
		if line.strip() and not line.startswith("          "):
			break
		body.append(line[10:])
	return "\n".join(body) + "\n"


def test_job_env_defaults() -> None:
	job = _poll_job()
	env_block = job[job.index("\n    env:\n"):job.index("\n    steps:\n") + 1]
	assert "      POLL_OPTIONAL_PAT_FLOOR: ${{ vars.POLL_OPTIONAL_PAT_FLOOR || '1500' }}\n" in env_block
	# Issue #11106: default 2 (was 1).
	assert "      POLL_IDLE_SWEEP_EVERY_N_TICKS: ${{ vars.POLL_IDLE_SWEEP_EVERY_N_TICKS || '2' }}\n" in env_block
	assert "      POLL_RELEASE_GATE_PAT_RESERVE: ${{ vars.POLL_RELEASE_GATE_PAT_RESERVE || '1000' }}\n" in env_block
	assert "      GH_CALL_COUNTER_PAGES_ENABLED: ${{ vars.GH_CALL_COUNTER_PAGES_ENABLED || 'true' }}\n" in env_block
	assert "      STALL_INFLIGHT_PR_NAMED_MEMO_SECS: ${{ vars.STALL_INFLIGHT_PR_NAMED_MEMO_SECS || '120' }}\n" in env_block


@pytest.mark.parametrize(("name", "step_id"), sorted(STEP_IDS.items()))
def test_key_steps_carry_ids(name: str, step_id: str) -> None:
	assert f"\n        id: {step_id}\n" in _step(name)
	assert WORKFLOW.read_text().count(f"\n        id: {step_id}\n") == 1


@pytest.mark.parametrize(("name", "gate"), sorted(OPTIONAL_STEPS.items()))
def test_optional_steps_have_the_gate_preamble(name: str, gate: tuple[str, str]) -> None:
	step_id, suffix = gate
	body = _run_body(_step(name))
	assert "grep -q '^gh_poll_optional_step_gate()' scripts/gh_helpers.sh" in body
	assert f"( source scripts/gh_helpers.sh || exit 0; gh_poll_optional_step_gate {step_id}{suffix} )" in body
	assert body.count("gh_poll_optional_step_gate ") == 1


@pytest.mark.parametrize("name", MANDATORY_STEPS)
def test_mandatory_steps_are_never_gated(name: str) -> None:
	assert "gh_poll_optional_step_gate" not in _step(name)


def test_deferred_consumer_health_check_is_not_recorded() -> None:
	body = _run_body(_step("Run daily consumer health check"))
	assert 'echo "deferred=true" >> "${GITHUB_OUTPUT}"' in body
	record = _step("Record today's consumer health check")
	if_line = next(line for line in record.splitlines() if line.startswith("        if: "))
	assert "steps.consumer_health.outcome == 'success'" in if_line
	assert "steps.consumer_health.outputs.deferred != 'true'" in if_line


def _preamble(name: str) -> str:
	body = _run_body(_step(name))
	start = body.index("if [ -f scripts/gh_helpers.sh ] && grep -q '^gh_poll_optional_step_gate()'")
	end = body.index("\nfi\n", start) + len("\nfi\n")
	return body[start:end]


@pytest.mark.parametrize(("remaining", "deferred"), [("100", True), ("4000", False)])
@pytest.mark.parametrize("name", sorted(OPTIONAL_STEPS))
def test_preamble_skips_the_step_only_below_the_floor(tmp_path: Path, name: str, remaining: str, deferred: bool) -> None:
	bin_dir = _fake_gh(tmp_path, f'echo "{remaining}"\n')
	script = "set -euo pipefail\n" + _preamble(name) + "echo STEP_BODY_RAN\n"
	result = subprocess.run(["bash", "-e", "-c", script], cwd=REPO_ROOT, env=_env(tmp_path, bin_dir),
		capture_output=True, text=True, timeout=60)
	assert result.returncode == 0, result.stderr
	assert ("STEP_BODY_RAN" in result.stdout) is not deferred
	output = (tmp_path / "github_output")
	if name == "Run daily consumer health check" and deferred:
		assert output.read_text() == "deferred=true\n"
	else:
		assert not output.exists() or "deferred" not in output.read_text()


def test_preamble_runs_the_step_with_an_older_helper(tmp_path: Path) -> None:
	old = tmp_path / "old"
	(old / "scripts").mkdir(parents=True)
	(old / "scripts" / "gh_helpers.sh").write_text("# older support without the gate\n")
	bin_dir = _fake_gh(tmp_path, 'echo 1\n')
	script = _preamble("Run standalone PR sweeps without active projects") + "echo STEP_BODY_RAN\n"
	result = subprocess.run(["bash", "-e", "-c", script], cwd=old, env=_env(tmp_path, bin_dir),
		capture_output=True, text=True, timeout=60)
	assert result.returncode == 0 and "STEP_BODY_RAN" in result.stdout


# ---------------------------------------------------------------------------
# Poller inline gates and the cache-first stall check
# ---------------------------------------------------------------------------

def _post_loop_block() -> str:
	text = POLLER.read_text()
	start = text.index("_orch_poll_cycle_project_flush || true\n\nif [ \"${STANDALONE_PR_SWEEP_ONLY_ACTIVE}\" != \"true\" ]; then\n")
	end = text.index("\n_standalone_sweep_alert_level_apply\n", start)
	return text[start:end]


def test_poller_gates_only_the_optional_post_loop_calls() -> None:
	block = _post_loop_block()
	for step_id, call in (
		("standalone_stall_recovery", "run_standalone_stall_recovery"),
		("unblock_scan", "run_unblock_scan"),
		("close_merged_sweep", "close_merged_issues_sweep"),
	):
		guard = f"  if _poll_optional_step_allowed {step_id}; then\n"
		assert guard in block, step_id
		after = block[block.index(guard) + len(guard):]
		assert after.lstrip().startswith(call), step_id
	# Project-advancing work stays ungated.
	for call in ("run_persist_postmerge_verify", "run_review_runner_lost_rerun",
			"release_staged_support_needs_human_latches", "release_head_bound_needs_human_latches"):
		line = next(item for item in block.splitlines() if call in item and not item.lstrip().startswith("#"))
		assert line.startswith(f"  {call}"), call


def test_unblock_sweep_only_gates_only_the_scan() -> None:
	"""The idle unblock step always releases latches and runs the post-merge verify."""
	text = POLLER.read_text()
	start = text.index('if _is_truthy "${UNBLOCK_SCAN_SWEEP_ONLY:-false}"; then\n')
	block = text[start:text.index("\n  exit 0\nfi\n", start)]
	gate = block.index("gh_poll_optional_step_gate unblock_scan idle; then\n")
	assert "if ! declare -F gh_poll_optional_step_gate >/dev/null 2>&1" in block[:gate]
	assert block.index("run_unblock_scan ||") > gate
	assert block.index("release_head_bound_needs_human_latches ||") < block.index("if ! declare -F gh_poll_optional_step_gate")
	verify = next(line for line in block.splitlines() if line.lstrip().startswith("run_persist_postmerge_verify"))
	assert verify.startswith("  run_persist_postmerge_verify"), verify


def test_unblock_sweep_only_block_runs_mandatory_work_when_deferred(tmp_path: Path) -> None:
	text = POLLER.read_text()
	start = text.index('if _is_truthy "${UNBLOCK_SCAN_SWEEP_ONLY:-false}"; then\n')
	block = text[start:text.index("\n  exit 0\nfi\n", start)] + "\nfi\n"
	stubs = (
		"_is_truthy() { [ \"${1:-}\" = true ]; }\n"
		"release_head_bound_needs_human_latches() { echo LATCH; }\n"
		"run_unblock_scan() { echo SCAN; }\n"
		"prime_phase_concurrency_snapshot() { :; }\n"
		"queue_backpressure_refresh_tick_state() { :; }\n"
		"run_persist_postmerge_verify() { echo VERIFY; }\n"
	)
	bin_dir = _fake_gh(tmp_path, "echo 10\n")
	for helpers, scanned in (('source "%s"\n' % HELPERS, False), ("", True)):
		result = subprocess.run(["bash", "-c", helpers + stubs + block],
			env=_env(tmp_path, bin_dir, UNBLOCK_SCAN_SWEEP_ONLY="true"), capture_output=True, text=True, timeout=60)
		assert result.returncode == 0, result.stderr
		lines = [line for line in result.stdout.splitlines() if not line.startswith("POLL_")]
		assert lines == (["LATCH", "SCAN", "VERIFY"] if scanned else ["LATCH", "VERIFY"]), result.stdout


def test_poller_gates_the_standalone_sweep_tail() -> None:
	text = POLLER.read_text()
	apply_call = text.index("\n_standalone_sweep_alert_level_apply\n")
	tail_gate = text.rindex("_poll_optional_step_allowed standalone_pr_sweeps", 0, apply_call)
	assert apply_call - tail_gate < 200
	gate_block = text[text.rindex("\nif ", 0, tail_gate):apply_call]
	assert '"${STANDALONE_PR_SWEEP_ONLY_ACTIVE}" != "true"' in gate_block
	assert "! _poll_optional_step_allowed standalone_pr_sweeps; then\n  exit 0\nfi" in gate_block
	# Nothing outside the PR sweeps follows: the tail runs the requeue pass,
	# then the duplicate-gate pending tick (issue-dedup-gate Phase 3, which
	# runs once per tick from this tail in both modes), then restores.
	requeue_call = text.index(
		'\nrun_review_gate_rate_limit_requeue_pass || echo "REVIEW_GATE_RATE_LIMIT_REQUEUE outcome=skipped reason=error rc=$?"\n',
		apply_call,
	)
	dedup_tick_call = 'issue_dedup_gate_pending_tick || echo "ISSUE_DEDUP_GATE op=pending_tick outcome=error rc=$?"'
	assert requeue_call < text.index("\nissue_dedup_gate_pending_tick() {\n", apply_call)
	assert text.rstrip().endswith(dedup_tick_call + "\n_standalone_sweep_alert_level_restore")
	# The gate is called only in the post-loop block and before the sweep tail,
	# plus (issue #11106) once before the tracking loop for its backstop sweeps.
	calls = re.findall(r"_poll_optional_step_allowed ([a-z_]+); then", text)
	assert sorted(calls) == [
		"close_merged_sweep", "process_tracking", "standalone_pr_sweeps", "standalone_stall_recovery", "unblock_scan",
	]
	# The helper fails open when the staged gh_helpers.sh has no gate.
	start = text.index("\n_poll_optional_step_allowed() {\n")
	helper = text[start:text.index("\n}\n", start)]
	assert "if ! declare -F gh_poll_optional_step_gate >/dev/null 2>&1; then\n    return 0\n  fi" in helper
	assert 'gh_poll_optional_step_gate "$1"' in helper
	assert start < text.index("\n_orch_poll_cycle_project_flush || true\n")


def test_poller_helper_fails_open_and_defers(tmp_path: Path) -> None:
	text = POLLER.read_text()
	start = text.index("\n_poll_optional_step_allowed() {\n") + 1
	helper = text[start:text.index("\n}\n", start) + 3]
	bin_dir = _fake_gh(tmp_path, 'echo 10\n')
	no_gate = subprocess.run(["bash", "-c", helper + "_poll_optional_step_allowed unblock_scan && echo RUN"],
		env=_env(tmp_path, bin_dir), capture_output=True, text=True, timeout=60)
	assert no_gate.stdout.strip() == "RUN"
	with_gate = subprocess.run(
		["bash", "-c", f'source "{HELPERS}"\n' + helper + "_poll_optional_step_allowed unblock_scan || echo SKIP"],
		env=_env(tmp_path, bin_dir), capture_output=True, text=True, timeout=60)
	assert "POLL_BUDGET_DEFER step=unblock_scan remaining=10 floor=1500 outcome=deferred reason=floor" in with_gate.stdout
	assert with_gate.stdout.strip().endswith("SKIP")


def test_managed_stall_check_reads_the_cache_before_the_direct_listing() -> None:
	text = POLLER.read_text()
	blob = text.index('_rtr_inflight_blob="$(_load_actions_runs_cached')
	scan = text.index('_rtr_inflight_id="$(printf', blob)
	early_return = text.index('if [ -n "${_rtr_inflight_id}" ]; then', scan)
	direct = text.index('_rtr_direct_inflight_id="$(_direct_inflight_review_run_on_branch "${head_ref}" "${pr_num}")"')
	assert blob < scan < early_return < direct
	assert "return 1" in text[early_return:direct]


def test_standalone_stall_check_reads_the_cache_before_the_direct_listing() -> None:
	text = POLLER.read_text()
	scan = text.index('_std_rtr_inflight_id="$(printf')
	# The call may carry env prefixes (e.g. the #10503 _STALL_DI_RUNS_STASH_FILE
	# stash) between "$(" and the function name; match both ends on one line.
	call = re.search(
		r'_std_rtr_direct_inflight_id="\$\([^\n]*?_direct_inflight_review_run_on_branch "\$\{head_ref\}" "\$\{pr_num\}"\)"',
		text,
	)
	assert call is not None
	direct = call.start()
	elif_guard = text.index('elif [ -z "${_std_rtr_inflight_id}" ]; then', scan)
	assert scan < elif_guard < direct
	# No other branch opens between the cache-miss guard and the direct call.
	assert "\n" + " " * 12 + "elif " not in text[elif_guard + 1:direct]
	assert "\n" + " " * 12 + "else" not in text[elif_guard + 1:direct]


def test_direct_check_scopes_the_listing_memo() -> None:
	text = POLLER.read_text()
	start = text.index("\n_direct_inflight_review_run_on_branch()\n")
	end = text.index("\n}\n", start)
	body = text[start:end]
	scope = body.index('local _PNR_MEMO_SCOPE="stall_inflight"')
	assert scope < body.index('_pr_named_review_dispatch_runs "${_di_pr}"')
	assert text.count("local _PNR_MEMO_SCOPE=") == 1
	# The branch listing still comes first.
	assert body.index("gh run list") < scope


def test_new_variables_are_documented_in_readme() -> None:
	readme = (REPO_ROOT / "README.md").read_text()
	for name in ("POLL_OPTIONAL_PAT_FLOOR", "POLL_IDLE_SWEEP_EVERY_N_TICKS", "STALL_INFLIGHT_PR_NAMED_MEMO_SECS"):
		assert f"| `{name}` |" in readme, name


# ---------------------------------------------------------------------------
# Issue #11106: release-gate reserve band, process_tracking floor, wiring
# ---------------------------------------------------------------------------

def _gate_band(tmp_path: Path, remaining: str, runs_out: str = "1", runs_rc: int = 0,
		runner_temp: bool = True, reserve: str | None = None, times: int = 1) -> subprocess.CompletedProcess[str]:
	bin_dir = _fake_gh(tmp_path, (
		'case "$*" in\n'
		f'  *rate_limit*) echo "{remaining}" ;;\n'
		f'  *test-and-mark-stable.yml/runs*) echo "{runs_out}"; exit {runs_rc} ;;\n'
		'esac\n'
	))
	extra: dict[str, str] = {}
	if reserve is None:
		extra["POLL_RELEASE_GATE_PAT_RESERVE"] = ""
	else:
		extra["POLL_RELEASE_GATE_PAT_RESERVE"] = reserve
	if runner_temp:
		(tmp_path / "runner_temp").mkdir(exist_ok=True)
		extra["RUNNER_TEMP"] = str(tmp_path / "runner_temp")
	calls = "".join("rc=0\ngh_poll_optional_step_gate unblock_scan || rc=$?\necho \"rc=${rc}\"\n" for _ in range(times))
	return subprocess.run(["bash", "-c", f'source "{HELPERS}"\n{calls}'], env=_env(tmp_path, bin_dir, **extra),
		capture_output=True, text=True, timeout=60)


def _release_gate_reads(tmp_path: Path) -> list[str]:
	return [call for call in _gh_calls(tmp_path) if "test-and-mark-stable.yml/runs" in call]


def test_reserve_band_defers_while_the_release_gate_runs(tmp_path: Path) -> None:
	result = _gate_band(tmp_path, remaining="2000", runs_out="1")
	assert "rc=1" in result.stdout, result.stderr
	assert ("POLL_BUDGET_DEFER step=unblock_scan remaining=2000 floor=2500 outcome=deferred reason=release_gate"
		in result.stdout)
	reads = _release_gate_reads(tmp_path)
	assert len(reads) == 1
	assert "repos/shubhodeep1/coding-workflows/actions/workflows/test-and-mark-stable.yml/runs" in reads[0]
	assert (tmp_path / "runner_temp" / "poll_release_gate_state").read_text() == "active\n"


@pytest.mark.parametrize(("runs_out", "runs_rc", "state"), [("0", 0, "idle"), ("", 1, "unknown"), ("x", 0, "unknown")])
def test_reserve_band_runs_when_the_gate_is_idle_or_unknown(tmp_path: Path, runs_out: str, runs_rc: int, state: str) -> None:
	result = _gate_band(tmp_path, remaining="2000", runs_out=runs_out, runs_rc=runs_rc)
	assert "rc=0" in result.stdout, result.stderr
	assert "POLL_BUDGET_DEFER step=unblock_scan remaining=2000 floor=1500 outcome=run" in result.stdout
	state_file = tmp_path / "runner_temp" / "poll_release_gate_state"
	if state == "unknown":
		# A failed read is never cached, so the next in-band call retries it.
		assert not state_file.exists()
	else:
		assert state_file.read_text() == f"{state}\n"


def test_failed_release_gate_read_is_retried_by_the_next_call(tmp_path: Path) -> None:
	result = _gate_band(tmp_path, remaining="2000", runs_out="", runs_rc=1, times=2)
	assert result.stdout.count("outcome=run") == 2, result.stderr
	assert len(_release_gate_reads(tmp_path)) == 2


def test_fresh_idle_state_is_reused(tmp_path: Path) -> None:
	result = _gate_band(tmp_path, remaining="2000", runs_out="0", times=3)
	assert result.stdout.count("outcome=run") == 3, result.stderr
	assert len(_release_gate_reads(tmp_path)) == 1


def test_stale_idle_state_is_read_again(tmp_path: Path) -> None:
	"""A release gate that starts after an `idle` answer older than 300s is seen."""
	runner_temp = tmp_path / "runner_temp"
	runner_temp.mkdir()
	state_file = runner_temp / "poll_release_gate_state"
	state_file.write_text("idle\n")
	old = time.time() - 600
	os.utime(state_file, (old, old))
	result = _gate_band(tmp_path, remaining="2000", runs_out="1")
	assert "remaining=2000 floor=2500 outcome=deferred reason=release_gate" in result.stdout, result.stderr
	assert len(_release_gate_reads(tmp_path)) == 1
	assert state_file.read_text() == "active\n"


def test_reserve_band_reads_the_gate_state_once_per_job(tmp_path: Path) -> None:
	result = _gate_band(tmp_path, remaining="2000", runs_out="2", times=3)
	assert result.stdout.count("reason=release_gate") == 3
	assert len(_release_gate_reads(tmp_path)) == 1


def test_above_the_band_makes_no_release_gate_read(tmp_path: Path) -> None:
	result = _gate_band(tmp_path, remaining="2500", runs_out="1")
	assert "rc=0" in result.stdout
	assert _release_gate_reads(tmp_path) == []


@pytest.mark.parametrize("reserve", ["0"])
def test_reserve_zero_turns_the_band_off(tmp_path: Path, reserve: str) -> None:
	result = _gate_band(tmp_path, remaining="1600", runs_out="1", reserve=reserve)
	assert "rc=0" in result.stdout
	assert _release_gate_reads(tmp_path) == []


@pytest.mark.parametrize("reserve", ["abc", "-1", ""])
def test_invalid_reserve_falls_back_to_1000(tmp_path: Path, reserve: str) -> None:
	result = _gate_band(tmp_path, remaining="2400", runs_out="1", reserve=reserve)
	assert "remaining=2400 floor=2500 outcome=deferred reason=release_gate" in result.stdout


def test_reserve_band_below_the_floor_still_reports_the_floor(tmp_path: Path) -> None:
	result = _gate_band(tmp_path, remaining="1000", runs_out="1")
	assert "remaining=1000 floor=1500 outcome=deferred reason=floor" in result.stdout
	assert _release_gate_reads(tmp_path) == []


def test_symlinked_release_gate_state_is_ignored(tmp_path: Path) -> None:
	runner_temp = tmp_path / "runner_temp"
	runner_temp.mkdir()
	target = tmp_path / "elsewhere"
	target.write_text("idle\n")
	(runner_temp / "poll_release_gate_state").symlink_to(target)
	result = _gate_band(tmp_path, remaining="2000", runs_out="1")
	assert "reason=release_gate" in result.stdout
	assert target.read_text() == "idle\n"


def test_process_tracking_floor_is_one_gate_before_the_loop() -> None:
	text = POLLER.read_text()
	assert text.count("_poll_optional_step_allowed process_tracking") == 1
	gate = text.index("if ! _poll_optional_step_allowed process_tracking; then")
	count = text.index("\nCOUNT=\"$(echo \"${TRACKING_ISSUES}\" | jq 'length')\"\n")
	assert count < gate
	block = text[gate - 400:gate]
	assert 'POLL_TRACKING_BUDGET_DEFERRED="false"' in block
	assert '[ "${STANDALONE_PR_SWEEP_ONLY_ACTIVE}" != "true" ]' in block


def test_deferred_tracking_skips_only_the_backstop_sweeps() -> None:
	text = POLLER.read_text()
	orphan = text.index('echo "POLL_TRACKING_DEFER pass=orphan_rb_sweep tracking=${TRACKING_NUM:-unknown}"')
	listing = text.index('elif ! ORPHAN_RB_JSON="$(gh_retry gh issue list --repo "${GITHUB_REPOSITORY}"')
	assert orphan < listing < orphan + 400
	feature = text.index('echo "POLL_TRACKING_DEFER pass=feature_sweep tracking=${TRACKING_NUM:-unknown}"')
	scan = text.index('echo "  [feature-sweep] Scanning open ai/issue-* PRs for base-branch drift..."')
	assert feature < scan
	assert 'FEATURE_SWEEP_DONE="true"' in text[feature:scan]


def _tracking_defer_snippet(deferred: str) -> str:
	text = POLLER.read_text()
	start = text.index('  ORPHAN_RB_JSON="[]"\n  if [ "${POLL_TRACKING_BUDGET_DEFERRED:-false}" = "true" ]; then\n')
	end = text.index("\n  fi\n", text.index("elif ! ORPHAN_RB_JSON=", start)) + len("\n  fi\n")
	return f'POLL_TRACKING_BUDGET_DEFERRED={deferred}\nTRACKING_NUM=42\nGITHUB_REPOSITORY=o/r\n' + text[start:end] + 'echo "orphans=${ORPHAN_RB_JSON}"\n'


@pytest.mark.parametrize(("deferred", "listed"), [("true", False), ("false", True)])
def test_orphan_sweep_listing_runs_only_above_the_floor(tmp_path: Path, deferred: str, listed: bool) -> None:
	bin_dir = _fake_gh(tmp_path, 'echo \'[{"number":7,"body":""}]\'\n')
	script = 'gh_retry() { "$@"; }\n' + _tracking_defer_snippet(deferred)
	result = subprocess.run(["bash", "-c", script], env=_env(tmp_path, bin_dir), capture_output=True, text=True, timeout=60)
	assert result.returncode == 0, result.stderr
	assert bool(_gh_calls(tmp_path)) is listed
	if listed:
		assert 'orphans=[{"number":7,"body":""}]' in result.stdout
	else:
		assert "POLL_TRACKING_DEFER pass=orphan_rb_sweep tracking=42" in result.stdout
		assert "orphans=[]" in result.stdout


def test_merge_train_step_carries_the_idle_skip_switch() -> None:
	step = _step("Release merge-queued PRs (merge train backstop)")
	assert "          MERGE_TRAIN_IDLE_SKIP_ENABLED: ${{ vars.MERGE_TRAIN_IDLE_SKIP_ENABLED || 'true' }}\n" in step


def test_issue_11106_variables_are_documented_in_readme() -> None:
	readme = (REPO_ROOT / "README.md").read_text()
	for name in ("POLL_RELEASE_GATE_PAT_RESERVE", "MERGE_TRAIN_IDLE_SKIP_ENABLED", "GH_CALL_COUNTER_PAGES_ENABLED"):
		assert f"| `{name}` |" in readme, name


def test_issue_11106_log_prefixes_are_registered() -> None:
	fragment = fragment_or_agents_text(REPO_ROOT / "agents.d" / "11106-gh-pat-burn.md")
	for prefix in ("MERGE_TRAIN_IDLE_PROBE", "POLL_TRACKING_DEFER"):
		assert f"LOG_PREFIX.name={prefix}" in fragment, prefix


def test_log_prefixes_are_registered() -> None:
	# Fold-safe: a release fold deletes both fragments after writing them into agents.md / CHANGELOG.md.
	fragment = fragment_or_agents_text(REPO_ROOT / "agents.d" / "10567-poll-pat-budget.md")
	for prefix in ("GH_PAT_STEP_CALLS", "POLL_BUDGET_DEFER", "POLL_IDLE_SWEEP"):
		assert f"LOG_PREFIX.name={prefix}" in fragment, prefix
	assert "The poll job spends less of the shared GH_PAT budget." in changelog_fragment_or_text(REPO_ROOT / "changelog.d" / "10567-poll-pat-budget.md")
