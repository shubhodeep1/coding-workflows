#!/usr/bin/env python3
"""Contract: the 11 persistence switches (P1-P11, issue #8427) default on.

Issue #11298 flipped every default from `false` to `true` in the reusable
workflows and the scripts they call, so consumers get the features on their
next `@stable` sync. Each switch stays: setting the repository variable to
exactly `false` turns that phase off, as the default did before.
"""

from __future__ import annotations

import importlib
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
SCRIPTS = REPO_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

SWITCHES = tuple(
	f"PERSIST_{name}_ENABLED"
	for name in (
		"JOURNAL",
		"ACCEPTANCE",
		"REPAIR_LOOP",
		"EVIDENCE_PACK",
		"POSTMERGE_VERIFY",
		"BUDGET",
		"ORCH_CONTEXT",
		"ORCH_FAILURE_GROUPING",
		"ORCH_WAVE_CHECK",
		"ORCH_REDECOMPOSE",
		"EVIDENCE_BROKER",
	)
)
NAMES = "|".join(SWITCHES)
FALSE_FALLBACKS = (
	re.compile(r"vars\.(%s)\s*\|\|\s*'false'" % NAMES),
	re.compile(r"\$\{(%s):-false\}" % NAMES),
	re.compile(r"""os\.environ\.get\(\s*["'](%s)["']\s*,\s*["']false["']""" % NAMES),
	re.compile(r"""_flag\(\s*["'](%s)["']\s*\)""" % NAMES),
	re.compile(r"vars\.(%s)\s*==\s*'true'" % NAMES),
)
ENV_LINE = re.compile(r"^\s*(%s):\s*(.*)$" % NAMES)


def _sources() -> list[Path]:
	files = sorted(WORKFLOWS.glob("*.yml"))
	files += sorted(p for p in SCRIPTS.iterdir() if p.is_file() and p.suffix in (".sh", ".py"))
	return files


def test_no_false_fallback_remains() -> None:
	hits = []
	for path in _sources():
		for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
			if any(pattern.search(line) for pattern in FALSE_FALLBACKS):
				hits.append(f"{path.relative_to(REPO_ROOT)}:{number}: {line.strip()[:160]}")
	assert not hits, "\n".join(hits)


def test_every_workflow_env_line_defaults_on() -> None:
	seen: set[str] = set()
	for path in sorted(WORKFLOWS.glob("*.yml")):
		for line in path.read_text(encoding="utf-8").splitlines():
			match = ENV_LINE.match(line)
			if not match:
				continue
			name, value = match.groups()
			seen.add(name)
			assert value.strip() == "${{ vars.%s || 'true' }}" % name, (path.name, line)
	assert seen == set(SWITCHES)


def test_issue_pr_status_arm_step_opts_out_only_on_false() -> None:
	text = (WORKFLOWS / "issue_pr_status.yml").read_text(encoding="utf-8")
	assert "vars.PERSIST_POSTMERGE_VERIFY_ENABLED != 'false'" in text
	assert "vars.PERSIST_POSTMERGE_VERIFY_ENABLED == 'true'" not in text


@pytest.mark.parametrize(("value", "expected"), [(None, "true"), ("", "true"), ("true", "true"), ("false", "false")])
def test_workflow_expression_semantics(value: str | None, expected: str) -> None:
	"""`vars.X || 'true'`: GitHub returns the variable when it is non-empty."""
	assert (value or "true") == expected


@pytest.mark.parametrize("value", [None, "", "false", "true"])
def test_shell_fallback_semantics(value: str | None) -> None:
	env = {"PATH": "/usr/bin:/bin"}
	if value is not None:
		env["PERSIST_JOURNAL_ENABLED"] = value
	proc = subprocess.run(
		["bash", "-c", 'if [ "${PERSIST_JOURNAL_ENABLED:-true}" = "true" ]; then echo on; else echo off; fi'],
		env=env, capture_output=True, text=True, timeout=30, check=True,
	)
	assert proc.stdout.strip() == ("off" if value == "false" else "on")


HELPERS = (
	("attempt_journal", "enabled", "PERSIST_JOURNAL_ENABLED"),
	("evidence_pack", "enabled", "PERSIST_EVIDENCE_PACK_ENABLED"),
	("evidence_broker", "enabled", "PERSIST_EVIDENCE_BROKER_ENABLED"),
	("persist_budget", "enabled", "PERSIST_BUDGET_ENABLED"),
	("persist_postmerge_verify", "enabled", "PERSIST_POSTMERGE_VERIFY_ENABLED"),
	("persist_orchestrator", "enabled", "PERSIST_ORCH_CONTEXT_ENABLED"),
	("persist_orchestrator", "group_enabled", "PERSIST_ORCH_FAILURE_GROUPING_ENABLED"),
	("persist_orchestrator", "wave_check_enabled", "PERSIST_ORCH_WAVE_CHECK_ENABLED"),
	("persist_orchestrator", "redecompose_enabled", "PERSIST_ORCH_REDECOMPOSE_ENABLED"),
)


@pytest.mark.parametrize(("module", "func", "name"), HELPERS, ids=[f"{m}.{f}" for m, f, _ in HELPERS])
def test_python_helpers_unset_or_empty_on_false_off(monkeypatch, module: str, func: str, name: str) -> None:
	fn = getattr(importlib.import_module(module), func)
	monkeypatch.delenv(name, raising=False)
	assert fn() is True
	monkeypatch.setenv(name, "")
	assert fn() is True
	monkeypatch.setenv(name, "true")
	assert fn() is True
	monkeypatch.setenv(name, "false")
	assert fn() is False


def test_activation_gates_no_longer_list_the_switches_as_default_off() -> None:
	import json

	data = json.loads((REPO_ROOT / ".github" / "ai" / "consumer_activation_gates.json").read_text(encoding="utf-8"))
	listed = {entry["variable"] for entry in data["not_consumer_opt_in"]}
	assert not listed & set(SWITCHES)


def test_p9_no_checks_wait_env_is_declared_with_a_default() -> None:
	text = (WORKFLOWS / "orchestrate_poll.yml").read_text(encoding="utf-8")
	line = "  PERSIST_ORCH_WAVE_CHECK_NO_CHECKS_WAIT_MINUTES: ${{ vars.PERSIST_ORCH_WAVE_CHECK_NO_CHECKS_WAIT_MINUTES || '15' }}\n"
	assert text.count(line) == 1
	assert text.index("  PERSIST_ORCH_WAVE_CHECK_MAX_WAIT_MINUTES:") < text.index(line)
