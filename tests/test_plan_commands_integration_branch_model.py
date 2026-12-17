"""Contract for /write-plan, /implement-plan-ai and /apply-analysis (issue #10988):
the command text describes the orchestrator's integration-branch delivery model.
Phase PRs merge into `orchestrator/project-<N>`; one final PR carries the project
to the default branch, and that merge is the production release. No command may
claim that each phase lands directly in production."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
# PR-time drift tolerance shared with tests/test_claude_template_live_parity.py:
# a PR may change only the workflow-templates/ copy until the post-merge sync.
_drift_spec = importlib.util.spec_from_file_location("claude_template_drift", ROOT / "tests" / "claude_template_drift.py")
assert _drift_spec is not None and _drift_spec.loader is not None
claude_template_drift = importlib.util.module_from_spec(_drift_spec)
_drift_spec.loader.exec_module(claude_template_drift)
LIVE = ROOT / ".claude" / "commands"
TEMPLATE = ROOT / "workflow-templates" / ".claude" / "commands"
NAMES = ("write-plan", "implement-plan-ai", "apply-analysis")
PAIRS = [(LIVE / f"{name}.md", TEMPLATE / f"{name}.md") for name in NAMES]
ALL_FILES = [path for pair in PAIRS for path in pair]
WRITE_PLAN_FILES = [LIVE / "write-plan.md", TEMPLATE / "write-plan.md"]

PRODUCTION_DIRECT_PHRASES = ("lands directly in production", "lands in production directly", "ships each phase as its own PR")
PER_PHASE_PRODUCTION_SAFE_PHRASES = (
	"independently-mergeable",
	"independently mergeable",
	"Independently mergeable",
	"Independently-mergeable",
	"Production-safe at merge",
	"production-safe at merge time",
)


def _normalised(path: Path) -> str:
	return " ".join(path.read_text(encoding="utf-8").split())


@pytest.mark.parametrize("live,template", PAIRS, ids=NAMES)
def test_six_files_are_template_parity_pairs(live, template):
	if f"commands/{live.name}" in claude_template_drift.pending_template_paths(ROOT):
		pytest.skip(f"pending post-merge sync: commands/{live.name}")
	assert live.read_bytes() == template.read_bytes(), (live, template)


@pytest.mark.parametrize("path", ALL_FILES, ids=[str(p.relative_to(ROOT)) for p in ALL_FILES])
def test_no_production_direct_claim_without_integration_branch(path):
	for sentence in re.split(r"(?<=[.!?])\s+", _normalised(path)):
		if any(phrase in sentence for phrase in PRODUCTION_DIRECT_PHRASES):
			assert "integration branch" in sentence, f"{path.relative_to(ROOT)}: {sentence}"


@pytest.mark.parametrize("path", ALL_FILES, ids=[str(p.relative_to(ROOT)) for p in ALL_FILES])
def test_no_per_phase_production_safe_requirement(path):
	text = _normalised(path)
	for phrase in PER_PHASE_PRODUCTION_SAFE_PHRASES:
		assert phrase not in text, f"{path.relative_to(ROOT)} still contains {phrase!r}"


@pytest.mark.parametrize("path", WRITE_PLAN_FILES, ids=[str(p.relative_to(ROOT)) for p in WRITE_PLAN_FILES])
def test_write_plan_describes_integration_branch_model(path):
	text = _normalised(path)
	# The heading is part of the plan contract (tests/test_plan_autopilot.py,
	# scripts/plan_autopilot.py and the #phases--merge-strategy anchors).
	assert "Phases & Merge Strategy" in text
	for phrase in ("integration branch", "final PR", "Prefer independent phases"):
		assert phrase in text, f"{path.relative_to(ROOT)} is missing {phrase!r}"
