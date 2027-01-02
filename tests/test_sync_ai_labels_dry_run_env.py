#!/usr/bin/env python3
"""Contract: sync_ai_labels.yml reads ``inputs.dry_run`` only through ``env:``.

Every ``${{ }}`` value used in a ``run:`` body must be bound through the step's
``env:`` block instead of being interpolated into the shell (CONSIST-002,
workflow log analysis 2027-01-02).
"""

from __future__ import annotations

import re
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "sync_ai_labels.yml"
DRY_RUN_EXPR_RE = re.compile(r"\$\{\{\s*inputs\.dry_run\s*\}\}")
SYNC_STEP_NAME = "Sync AI labels from contract"
SYNC_IF_LINE = '          if [ "${DRY_RUN:-false}" = "true" ]; then'


def _optional_yaml():
	"""Return the PyYAML module, or None where it is not installed.

	CI installs PyYAML and runs the parsed-structure assertions; the offline
	pre-push gate container has no PyYAML, so the tests fall back to text
	checks on the same contract instead of erroring.
	"""
	try:
		import yaml
	except ImportError:  # pragma: no cover - CI installs PyYAML
		return None
	return yaml


def _assert_lines_in_order(text: str, expected_lines: list[str]) -> None:
	lines = text.splitlines()
	position = 0
	for expected in expected_lines:
		try:
			position = lines.index(expected, position) + 1
		except ValueError:
			raise AssertionError(f"missing line (in order): {expected!r}") from None


def _steps(yaml_module) -> list[dict]:
	data = yaml_module.safe_load(WORKFLOW.read_text(encoding="utf-8"))
	steps: list[dict] = []
	for job in (data.get("jobs") or {}).values():
		for step in job.get("steps") or []:
			if isinstance(step, dict):
				steps.append(step)
	assert steps, "expected sync_ai_labels.yml to define job steps"
	return steps


def _run_blocks_text(text: str) -> list[str]:
	"""Return the body of every ``run: |`` block (text fallback, no PyYAML)."""
	lines = text.splitlines()
	blocks: list[str] = []
	index = 0
	while index < len(lines):
		line = lines[index]
		stripped = line.lstrip(" ")
		if stripped.startswith("run: |") or stripped.startswith("- run: |"):
			key_indent = len(line) - len(stripped)
			if stripped.startswith("- "):
				key_indent += 2
			body: list[str] = []
			index += 1
			while index < len(lines):
				current = lines[index]
				current_stripped = current.lstrip(" ")
				if current_stripped and len(current) - len(current_stripped) <= key_indent:
					break
				body.append(current)
				index += 1
			blocks.append("\n".join(body))
			continue
		index += 1
	return blocks


def test_no_run_body_interpolates_dry_run_input() -> None:
	yaml = _optional_yaml()
	if yaml is None:
		bodies = _run_blocks_text(WORKFLOW.read_text(encoding="utf-8"))
		assert bodies, "expected run: | blocks in sync_ai_labels.yml"
		for body in bodies:
			assert not DRY_RUN_EXPR_RE.search(body), body
		return
	for step in _steps(yaml):
		run = step.get("run")
		if isinstance(run, str):
			assert not DRY_RUN_EXPR_RE.search(run), (
				f"step {step.get('name')!r} interpolates inputs.dry_run into run:"
			)


def test_steps_reading_dry_run_bind_it_in_env() -> None:
	text = WORKFLOW.read_text(encoding="utf-8")
	yaml = _optional_yaml()
	if yaml is None:
		_assert_lines_in_order(
			text,
			[
				f"      - name: {SYNC_STEP_NAME}",
				"        env:",
				"          DRY_RUN: ${{ inputs.dry_run }}",
				"        run: |",
				SYNC_IF_LINE,
			],
		)
		return
	readers = []
	for step in _steps(yaml):
		run = step.get("run")
		if isinstance(run, str) and "DRY_RUN" in run:
			readers.append(step)
			env = step.get("env") or {}
			assert env.get("DRY_RUN") == "${{ inputs.dry_run }}", (
				f"step {step.get('name')!r} reads DRY_RUN without binding it in env:"
			)
	sync_steps = [step for step in readers if step.get("name") == SYNC_STEP_NAME]
	assert len(sync_steps) == 1, "the sync step must read DRY_RUN"
	assert '"${DRY_RUN:-false}" = "true"' in sync_steps[0]["run"]
