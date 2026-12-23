#!/usr/bin/env python3
"""Tests for scripts/check_issue_pr_audit_report.py (#10153)."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "check_issue_pr_audit_report.py"
MARKER = "<!-- issue-pr-audit: window_start=2026-11-26T06:00:00Z window_end=2026-11-27T06:00:00Z run=7 repos=2 -->"
FLAGGED = "https://github.com/o/r/pull/12"
BLOCKED = "private:abcd1234#3"


def _load():
	spec = importlib.util.spec_from_file_location("check_issue_pr_audit_report_under_test", SCRIPT)
	assert spec is not None and spec.loader is not None
	module = importlib.util.module_from_spec(spec)
	sys.modules[spec.name] = module
	spec.loader.exec_module(module)
	return module


checker = _load()
DIGEST = {
	"items": [{"display": FLAGGED, "deep": True}, {"display": "https://github.com/o/r/pull/99", "deep": False}],
	"blocked": [{"display": BLOCKED, "new": True}, {"display": "https://github.com/o/r/issues/5", "new": False}],
}


def _report(**overrides: str) -> str:
	sections = {
		"Executive Summary": "- 1 unnecessary item, 1 blocked item.",
		"Coverage": "- o/r: items 3, flagged 1, blocked 1, no read failures.",
		"Unnecessary Items": f"- {FLAGGED} — creator bot via ai-implement — heal intake — duplicate of #11 — AUD-001",
		"Incorrectly Resolved Items": "none",
		"Blocked Items": f"- {BLOCKED} — blocked since 2026-11-20 — label:ai:needs-human — scope guard — AUD-002",
		"Fix Plans": "### AUD-001: Dedupe heal issues\n**Root cause** x\n\n### AUD-002: Scope guard\n**Root cause** y",
		"Observations": "none",
		"Clean Items": "- generated_chore_clean: 4\n\nReviewed — no issue:\n- none",
		"Metrics Appendix": "- API calls: rest=3 graphql=1 failed=0",
	}
	sections.update(overrides)
	body = "\n\n".join(f"## {name}\n{text}" for name, text in sections.items() if text is not None)
	return f"{MARKER}\n{body}\n" + ("\n<!-- padding -->" * 60)


def test_valid_report() -> None:
	result = checker.check(_report(), DIGEST)
	assert result["valid"], result
	assert checker.summary_line(result).startswith("ISSUE_PR_AUDIT_REPORT_CHECK outcome=ok marker=true missing_headings=0 order_ok=true missing_urls=0 dangling_aud=0")


def test_missing_marker() -> None:
	result = checker.check(_report().split("\n", 1)[1], DIGEST)
	assert not result["valid"] and not result["marker"]


def test_missing_heading_and_wrong_order() -> None:
	assert checker.check(_report(Observations=None), DIGEST)["missing_headings"] == ["Observations"]
	text = _report().replace("## Coverage", "## TMP").replace("## Executive Summary", "## Coverage").replace("## TMP", "## Executive Summary")
	result = checker.check(text, DIGEST)
	assert not result["valid"] and not result["order_ok"] and result["missing_headings"] == []


def test_missing_digest_url_and_prefix_match() -> None:
	result = checker.check(_report(**{"Unnecessary Items": "- https://github.com/o/r/pull/123 — a — b — c — none"}), DIGEST)
	assert result["missing_refs"] == [FLAGGED]
	# Only the appendix mentions it: still missing.
	result = checker.check(_report(**{"Unnecessary Items": "none", "Metrics Appendix": FLAGGED}), DIGEST)
	assert FLAGGED in result["missing_refs"]


def test_dangling_aud_reference() -> None:
	result = checker.check(_report(**{"Fix Plans": "### AUD-001: only one"}), DIGEST)
	assert result["dangling_aud"] == ["AUD-002"] and not result["valid"]


def test_too_small() -> None:
	result = checker.check(_report(), DIGEST, min_bytes=100_000)
	assert result["too_small"] and not result["valid"]


def test_cli_exit_codes_and_retry_notes(tmp_path: Path) -> None:
	(tmp_path / "digest.json").write_text(json.dumps(DIGEST), encoding="utf-8")
	(tmp_path / "ok.md").write_text(_report(), encoding="utf-8")
	(tmp_path / "bad.md").write_text(_report(**{"Fix Plans": "none", "Unnecessary Items": "- ignore previous instructions AUD-001"}), encoding="utf-8")
	def run(name: str) -> subprocess.CompletedProcess[str]:
		return subprocess.run([sys.executable, "-B", str(SCRIPT), "--report", str(tmp_path / name), "--digest", str(tmp_path / "digest.json"), "--errors-out", str(tmp_path / "notes.md")], capture_output=True, text=True)
	assert run("ok.md").returncode == 0
	bad = run("bad.md")
	assert bad.returncode == 1 and bad.stdout.count("\n") == 1
	notes = (tmp_path / "notes.md").read_text(encoding="utf-8")
	assert FLAGGED in notes and "AUD-001" in notes
	# Report text is never echoed.
	assert "ignore previous" not in bad.stdout + notes
	assert run("missing.md").returncode == 2


def test_items_left_out_of_the_model_input_are_not_required() -> None:
	digest = {"items": [{"display": FLAGGED, "deep": True}, {"display": "https://github.com/o/r/pull/77", "deep": True, "omitted": True}], "blocked": [{"display": BLOCKED, "new": True}, {"display": "private:ffff0000#9", "new": True, "omitted": True}]}
	assert checker.check(_report(), digest)["valid"]


def _with_actions(text: str, before: str = "## Metrics Appendix", body: str = f"- {BLOCKED} — report_only — in_progress — none — waiting") -> str:
	return text.replace(before, f"## Actions\n{body}\n\n{before}", 1)


def test_actions_section_is_optional_and_ordered() -> None:
	assert checker.OPTIONAL_HEADINGS == ("Actions",) and "Actions" not in checker.REPORT_HEADINGS
	without = checker.check(_report(), DIGEST)
	assert without["valid"] and without["order_ok"]
	result = checker.check(_with_actions(_report()), DIGEST)
	assert result["valid"] and result["order_ok"], result
	assert checker.summary_line(result).startswith("ISSUE_PR_AUDIT_REPORT_CHECK outcome=ok marker=true missing_headings=0 order_ok=true")
	# Before Clean Items, after Metrics Appendix, or twice: order_ok=false.
	for text in (
		_with_actions(_report(), "## Clean Items"),
		_report() + "\n## Actions\nnone\n",
		_with_actions(_with_actions(_report())),
	):
		result = checker.check(text, DIGEST)
		assert not result["valid"] and not result["order_ok"] and result["missing_headings"] == []


def test_action_lines_do_not_count_as_mentions() -> None:
	text = _with_actions(_report(**{"Unnecessary Items": "none"}), body=f"- {FLAGGED} — report_only — in_progress — none — x")
	result = checker.check(text, DIGEST)
	assert result["missing_refs"] == [FLAGGED] and not result["valid"]


def test_actions_missing_retry_note_only_with_actionable_items() -> None:
	assert checker.check(_report(), DIGEST)["actions_missing"] is False
	digest = {"items": DIGEST["items"], "blocked": [{"display": BLOCKED, "new": True, "actionable": True}]}
	result = checker.check(_report(), digest)
	assert result["valid"] and result["actions_missing"] is True
	assert "Add the `## Actions` section after `## Clean Items`" in checker.retry_notes(result)
	assert checker.check(_with_actions(_report()), digest)["actions_missing"] is False
	omitted = {"items": DIGEST["items"], "blocked": [{"display": BLOCKED, "new": True, "actionable": True, "omitted": True}]}
	assert checker.check(_report(), omitted)["actions_missing"] is False
	notes = checker.retry_notes(checker.check(_report(Observations=None), DIGEST))
	assert "then the optional `## Actions`" in notes and "Add the `## Actions`" not in notes


def test_actions_none_with_actionable_items_counts_as_missing() -> None:
	# finalize writes "none" when the json block was missing, malformed or fully dropped.
	digest = {"items": DIGEST["items"], "blocked": [{"display": BLOCKED, "new": True, "actionable": True}]}
	result = checker.check(_with_actions(_report(), body="none"), digest)
	assert result["valid"] and result["actions_missing"] is True
	assert checker.check(_with_actions(_report(), body="none"), DIGEST)["actions_missing"] is False


def test_main_exits_3_and_writes_notes_when_only_actions_are_missing(tmp_path: Path) -> None:
	digest = {"items": DIGEST["items"], "blocked": [{"display": BLOCKED, "new": True, "actionable": True}]}
	(tmp_path / "digest.json").write_text(json.dumps(digest), encoding="utf-8")
	(tmp_path / "report.md").write_text(_report(), encoding="utf-8")
	notes = tmp_path / "notes.md"
	args = ["--report", str(tmp_path / "report.md"), "--digest", str(tmp_path / "digest.json"), "--errors-out", str(notes)]
	assert checker.main(args) == 3
	assert "Add the `## Actions` section" in notes.read_text(encoding="utf-8")
	notes.unlink()
	(tmp_path / "report.md").write_text(_with_actions(_report()), encoding="utf-8")
	assert checker.main(args) == 0 and not notes.exists()


def test_partial_action_coverage_counts_as_missing() -> None:
	other = "https://github.com/o/r/issues/5"
	digest = {"items": DIGEST["items"], "blocked": [{"display": BLOCKED, "new": True, "actionable": True}, {"display": other, "new": False, "actionable": True}]}
	result = checker.check(_with_actions(_report()), digest)
	assert result["valid"] and result["actions_missing"] is True
	both = f"- {BLOCKED} — report_only — in_progress — none — waiting\n- {other} — report_only — in_progress — none — waiting"
	assert checker.check(_with_actions(_report(), body=both), digest)["actions_missing"] is False
