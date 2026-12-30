#!/usr/bin/env python3
"""The `/approved` claim step gets a push budget that outlasts a commit burst (issue #10744).

Run 47612066469 lost an implement run: the fail-closed "Claim /approved
command" step gave up after the default 16 ai-memory push attempts while
other runs kept landing commits on the shared ref. The step now sets
`AI_MEMORY_PUSH_RETRIES` itself. These tests pin that value and show, with
a simulated clock and the real backoff, that 16 attempts lose a 150 s burst
while the shipped budget survives it.
"""

from __future__ import annotations

import contextlib
import importlib.util
import sys
import tempfile
from pathlib import Path

import yaml


REPO_ROOT = Path(__file__).resolve().parent.parent
MODULE_PATH = REPO_ROOT / "scripts" / "ai_memory_lib.py"
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "implement.yml"
CLAIM_STEP_NAME = "Claim /approved command"
MIN_CLAIM_PUSH_RETRIES = 40

if str(REPO_ROOT) not in sys.path:
	sys.path.insert(0, str(REPO_ROOT))

spec = importlib.util.spec_from_file_location("ai_memory_lib", MODULE_PATH)
assert spec is not None and spec.loader is not None
ai_memory_lib = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = ai_memory_lib
spec.loader.exec_module(ai_memory_lib)


NON_FAST_FORWARD_STDERR = (
	"To https://github.com/o/r.git\n"
	" ! [rejected]        HEAD -> ai-memory (fetch first)\n"
	"error: failed to push some refs to 'https://github.com/o/r.git'\n"
)
PERMANENT_AUTH_STDERR = (
	"fatal: could not read Username for 'https://github.com': terminal prompts disabled\n"
)


class _FakeProc:
	"""Minimal stand-in for subprocess.CompletedProcess used by _run_git."""

	def __init__(self, returncode: int = 0, stdout: str = "", stderr: str = "") -> None:
		self.returncode = returncode
		self.stdout = stdout
		self.stderr = stderr


@contextlib.contextmanager
def _patched_module_attrs(module, **replacements):
	originals = {name: getattr(module, name) for name in replacements}
	try:
		for name, value in replacements.items():
			setattr(module, name, value)
		yield
	finally:
		for name, value in originals.items():
			setattr(module, name, value)


def _claim_step() -> dict:
	workflow = yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))
	matches = []
	for job in (workflow.get("jobs") or {}).values():
		for step in job.get("steps") or []:
			if isinstance(step, dict) and step.get("name") == CLAIM_STEP_NAME:
				matches.append(step)
	assert len(matches) == 1, f"expected exactly one {CLAIM_STEP_NAME!r} step, found {len(matches)}"
	return matches[0]


def _shipped_claim_budget() -> int:
	value = str(_claim_step()["env"]["AI_MEMORY_PUSH_RETRIES"])
	assert value.isdigit(), value
	return int(value)


def _run_burst(
	push_retries: int,
	*,
	burst_seconds: float = 150.0,
	push_cost_seconds: float = 1.0,
	stderr: str = NON_FAST_FORWARD_STDERR,
	jitter_fraction: float = 0.5,
):
	"""Drive persist_memory_operation against a ref that rejects pushes for burst_seconds."""

	clock = [0.0]
	push_count = [0]

	def fake_clone(_repo_root, _memory_branch):
		return Path(tempfile.mkdtemp(prefix="ai-memory-claim-burst-"))

	def fake_run_git(cwd, args, check: bool = True, **_kwargs):  # noqa: ANN001 - test stub
		op = args[0] if args else ""
		if op == "diff":
			return _FakeProc(returncode=1)
		if op == "rev-parse":
			return _FakeProc(returncode=0, stdout="0123456789abcdef\n")
		if op == "push":
			push_count[0] += 1
			clock[0] += push_cost_seconds
			if clock[0] < burst_seconds:
				return _FakeProc(returncode=1, stderr=stderr)
			return _FakeProc(returncode=0)
		return _FakeProc(returncode=0)

	def fake_sleep(seconds: float) -> None:
		clock[0] += seconds

	with _patched_module_attrs(
		ai_memory_lib,
		_clone_for_memory_branch=fake_clone,
		_run_git=fake_run_git,
	), _patched_module_attrs(
		ai_memory_lib.time,
		sleep=fake_sleep,
		monotonic=lambda: clock[0],
	), _patched_module_attrs(
		ai_memory_lib.random,
		uniform=lambda a, b: a + (b - a) * jitter_fraction,
	):
		try:
			result = ai_memory_lib.persist_memory_operation(
				REPO_ROOT,
				memory_branch="ai-memory",
				memory_root_relative="ai-memory",
				push_retries=push_retries,
				commit_message="ai-memory: claim burst test",
				operation=lambda _clone_dir: {"value": 1},
			)
			return result, None, push_count[0]
		except ai_memory_lib.MemoryGitError as exc:
			return None, exc, push_count[0]


def test_claim_step_sets_push_retry_budget() -> None:
	step = _claim_step()
	env = step.get("env") or {}
	assert "AI_MEMORY_PUSH_RETRIES" in env, "claim step must set AI_MEMORY_PUSH_RETRIES"
	assert _shipped_claim_budget() >= MIN_CLAIM_PUSH_RETRIES
	for key in ("GH_TOKEN", "AI_COMMENT_SIGNING_SECRET", "AI_COMMENT_JOB_TOKEN"):
		assert key in env, key


def test_simulated_burst_exhausts_default_budget() -> None:
	result, exc, pushes = _run_burst(16)
	assert result is None
	assert isinstance(exc, ai_memory_lib.MemoryGitError)
	assert pushes == 16
	assert str(exc).startswith("Failed to push memory branch after 16 attempts")


def test_simulated_burst_survived_with_claim_budget() -> None:
	budget = _shipped_claim_budget()
	result, exc, pushes = _run_burst(budget)
	assert exc is None, exc
	assert result["did_push"] is True
	assert 17 <= result["push_attempts"] <= budget
	assert pushes == result["push_attempts"]
	assert result["push_retry_reasons"]
	assert all(reason == "non_fast_forward" for reason in result["push_retry_reasons"])


def test_low_jitter_burst_can_still_exhaust_claim_budget() -> None:
	# The budget is an attempt count, not a wall-clock floor: with every
	# full-jitter draw at a quarter of its range the 39 sleeps total ~72 s,
	# so 40 attempts end inside a 150 s burst. This pins the residual risk
	# the workflow comment documents; a time floor in ai_memory_lib.py
	# (outside heal #10744's scope) would turn this into a survival case.
	# Pinned to the documented minimum, not the shipped value, so raising
	# AI_MEMORY_PUSH_RETRIES (about 53+ outlasts this burst) does not fail CI.
	budget = MIN_CLAIM_PUSH_RETRIES
	result, exc, pushes = _run_burst(budget, jitter_fraction=0.25)
	assert result is None
	assert isinstance(exc, ai_memory_lib.MemoryGitError)
	assert pushes == budget
	assert str(exc).startswith(f"Failed to push memory branch after {budget} attempts")


def test_permanent_auth_failure_still_stops_at_first_attempt() -> None:
	result, exc, pushes = _run_burst(_shipped_claim_budget(), stderr=PERMANENT_AUTH_STDERR)
	assert result is None
	assert isinstance(exc, ai_memory_lib.MemoryGitError)
	assert pushes == 1
	assert "error_class=auth attempts=1" in str(exc)


def main() -> int:
	tests = [
		test_claim_step_sets_push_retry_budget,
		test_simulated_burst_exhausts_default_budget,
		test_simulated_burst_survived_with_claim_budget,
		test_low_jitter_burst_can_still_exhaust_claim_budget,
		test_permanent_auth_failure_still_stops_at_first_attempt,
	]
	for test in tests:
		test()
		print(f"PASS {test.__name__}")
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
