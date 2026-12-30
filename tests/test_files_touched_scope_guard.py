#!/usr/bin/env python3
"""Tests for the files_touched scope-enforcement guard.

Three layers, mirroring how the destructive-commit guard is validated:

  1. Unit tests of scripts/files_touched_scope_guard.py (the parser + matcher),
     including the real incident from orchestrator project #244 / issue #254
     ("frontend-send-status") that motivated the guard.
  2. Behavioral extract-and-run of the real preflight scope-guard `run:`
     fragment from .github/workflows/implement.yml and the real commit-time
     scope-guard fragment from scripts/implement_commit_changes.sh against a
     synthetic staged index, so the block / override / skip behaviour is
     validated against production code rather than a reimplementation.
  3. Static assertions that the guard is wired in at both guard sites and into
     the alert / failure-gate / env / label / redispatch-refusal plumbing.

Runnable either under pytest or directly as `python3 tests/<this file>.py`.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import files_touched_scope_guard as guard  # noqa: E402

IMPLEMENT = REPO_ROOT / ".github" / "workflows" / "implement.yml"
sys.path.insert(0, str(Path(__file__).resolve().parent))
from review_autofix_step_scripts import expanded_implement_text  # noqa: E402
IMPLEMENT_COMMIT_SCRIPT = REPO_ROOT / "scripts" / "implement_commit_changes.sh"
IMPLEMENT_GUARD_HANDLER = REPO_ROOT / "scripts" / "implement_handle_guard_block.sh"
GUARD_SCRIPT = REPO_ROOT / "scripts" / "files_touched_scope_guard.py"
LABEL_CONTRACT = REPO_ROOT / ".github" / "ai" / "label_contract.v1.json"
LABEL_HELPERS = REPO_ROOT / "scripts" / "label_helpers.sh"


def _body(*entries: str) -> str:
	lines = ["Implement the task. Stay inside the files_touched list.", "", "files_touched:"]
	lines.extend(f"  - {entry}" for entry in entries)
	return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------
# Layer 1 — parser + matcher unit tests
# --------------------------------------------------------------------------


def test_all_within_allowlist_passes() -> None:
	status, _allow, oos = guard.evaluate(_body("frontend/", "README.md"), ["frontend/app.tsx", "README.md"])
	assert status == guard.STATUS_IN_SCOPE
	assert oos == []


def test_agents_md_scope_covers_its_top_level_fragments() -> None:
	"""CLAUDE.md §30: a scope naming agents.md (or AGENTS.md) covers agents.d/*.md."""
	for entry in ("agents.md", "AGENTS.md", "./agents.md"):
		status, _allow, oos = guard.evaluate(_body("scripts/x.sh", entry), ["scripts/x.sh", "agents.d/7100-x.md"])
		assert status == guard.STATUS_IN_SCOPE, entry
		assert oos == []
	status, _allow, oos = guard.evaluate_allowlist(["agents.md"], ["agents.d/7100-x.md"], allow_lockfiles=False)
	assert status == guard.STATUS_IN_SCOPE
	# Without agents.md in scope, nested paths, or other extensions: still out of scope.
	_status, _allow, oos = guard.evaluate(_body("scripts/x.sh"), ["agents.d/7100-x.md"])
	assert oos == ["agents.d/7100-x.md"]
	_status, _allow, oos = guard.evaluate(_body("agents.md"), ["agents.d/sub/x.md", "agents.d/x.sh"])
	assert oos == ["agents.d/sub/x.md", "agents.d/x.sh"]


def test_out_of_allowlist_modification_blocks() -> None:
	status, _allow, oos = guard.evaluate(_body("frontend/**"), ["frontend/app.tsx", "layerzero.config.ts"])
	assert status == guard.STATUS_OUT_OF_SCOPE
	assert oos == ["layerzero.config.ts"]


def test_out_of_allowlist_addition_blocks_compiled_twin() -> None:
	# The incident: a stray compiled .js twin swept in alongside in-scope work.
	status, _allow, oos = guard.evaluate(_body("frontend/**"), ["frontend/app.tsx", "tasks/send.js"])
	assert status == guard.STATUS_OUT_OF_SCOPE
	assert oos == ["tasks/send.js"]


def test_missing_files_touched_skips() -> None:
	status, allow, oos = guard.evaluate("No allowlist anywhere in this body.", ["anything.ts"])
	assert status == guard.STATUS_SKIP_NO_ALLOWLIST
	assert allow == []
	assert oos == []


def test_heal_strict_allowlist_does_not_auto_allow_lockfiles() -> None:
	status, _allow, out_of_scope = guard.evaluate_allowlist(["scripts/fix.py", "tests/**", "changelog.d/*.md"], ["package-lock.json"], allow_lockfiles=False)
	assert status == guard.STATUS_OUT_OF_SCOPE
	assert out_of_scope == ["package-lock.json"]


def test_empty_files_touched_block_skips() -> None:
	# A `files_touched:` header with no entries must skip, never enforce-empty.
	status, _allow, _oos = guard.evaluate("files_touched:\n\nNext paragraph.\n", ["anything.ts"])
	assert status == guard.STATUS_SKIP_NO_ALLOWLIST


def test_directory_prefix_entry_matches() -> None:
	status, _allow, oos = guard.evaluate(_body("frontend/"), ["frontend/a/b/c.ts"])
	assert status == guard.STATUS_IN_SCOPE, oos
	status, _allow, oos = guard.evaluate(_body("frontend/"), ["frontend"])
	assert status == guard.STATUS_OUT_OF_SCOPE
	assert oos == ["frontend"]
	# A sibling that merely shares the prefix string is NOT under the directory.
	status, _allow, oos = guard.evaluate(_body("frontend/"), ["frontend-build/x.ts"])
	assert status == guard.STATUS_OUT_OF_SCOPE
	assert oos == ["frontend-build/x.ts"]


def test_glob_entry_matches_and_flags_nonmatch() -> None:
	status, _allow, oos = guard.evaluate(
		_body("frontend/**", "src/*.ts"),
		["frontend/deep/nested/file.tsx", "src/index.ts", "scripts/hyperliquid/finalize-evm-contract.ts"],
	)
	assert status == guard.STATUS_OUT_OF_SCOPE
	assert oos == ["scripts/hyperliquid/finalize-evm-contract.ts"]


def test_lockfile_autoallowed_but_compiled_js_blocked() -> None:
	status, _allow, oos = guard.evaluate(
		_body("src/app.ts"),
		["package-lock.json", "pnpm-lock.yaml", "yarn.lock", "go.sum", "src/app.js"],
	)
	assert status == guard.STATUS_OUT_OF_SCOPE
	# Lockfiles are auto-allowed; the compiled twin is not.
	assert oos == ["src/app.js"]


def test_incident_project_244_issue_254() -> None:
	# files_touched = frontend/** + two new workflow files; the Wave 5 commit
	# also touched root TS files and committed compiled .js twins.
	body = _body("frontend/**", ".github/workflows/send-status.yml", ".github/workflows/quote.yml")
	staged = [
		"frontend/components/SendStatus.tsx",
		".github/workflows/quote.yml",
		"tasks/send.ts",
		"tasks/quote.ts",
		"layerzero.config.ts",
		"scripts/hyperliquid/finalize-evm-contract.ts",
		"tasks/send.js",
		"hardhat.config.js",
		"deploy/001_deploy_adapter.js",
	]
	status, _allow, oos = guard.evaluate(body, staged)
	assert status == guard.STATUS_OUT_OF_SCOPE
	assert oos == [
		"tasks/send.ts",
		"tasks/quote.ts",
		"layerzero.config.ts",
		"scripts/hyperliquid/finalize-evm-contract.ts",
		"tasks/send.js",
		"hardhat.config.js",
		"deploy/001_deploy_adapter.js",
	]


def test_review_blocked_reissue_new_output_paths_allow_only_declared_files() -> None:
	# Heal #4665: #4664's spot-fix reissue footer now also carries the new
	# files the judge declared in new_output_paths.  They commit; an unrelated
	# staged path, and a sibling of a new fixture, still block.
	body = "\n".join(
		[
			"Complete the follow-up.",
			"",
			"---",
			"**Review-blocked reissue metadata**",
			"- Replaces: #4605 (PR #4607 closed — approach rework)",
			"- Type: review-blocked-reissue",
			"- prior_pr_baseline_branch: ai/reissue-baseline/pr-4607-4399da144a29-36333125977-1",
			"- files_touched:",
			"  - scripts/resolve_integration_ref.sh",
			"  - tests/fixtures/integration_ref_resolver/mixed_fence_tilde_footer.json",
			"  - changelog.d/4605-security-issue-base-binding.md",
			"",
		]
	)
	staged = [
		"scripts/resolve_integration_ref.sh",
		"tests/fixtures/integration_ref_resolver/mixed_fence_tilde_footer.json",
		"changelog.d/4605-security-issue-base-binding.md",
		"tests/fixtures/integration_ref_resolver/undeclared_sibling.json",
		"scripts/unrelated.sh",
	]
	# The fixture auto-allow (SCOPE_GUARD_AUTO_ALLOW_PATHS) is switched off so
	# this keeps checking the declared-file logic.
	saved = _with_env(SCOPE_GUARD_AUTO_ALLOW_PATHS="none")
	try:
		status, allow, oos = guard.evaluate(body, staged)
		assert status == guard.STATUS_OUT_OF_SCOPE
		assert "changelog.d/4605-security-issue-base-binding.md" in allow
		assert oos == [
			"tests/fixtures/integration_ref_resolver/undeclared_sibling.json",
			"scripts/unrelated.sh",
		]
		status, _allow, oos = guard.evaluate(body, staged[:3])
		assert status == guard.STATUS_IN_SCOPE, oos
	finally:
		_restore_env(saved)
	# With the default auto-allow, the undeclared fixture sibling is allowed;
	# the unrelated script still blocks.
	saved = _with_env()
	try:
		status, _allow, oos = guard.evaluate(body, staged)
		assert status == guard.STATUS_OUT_OF_SCOPE and oos == ["scripts/unrelated.sh"], oos
	finally:
		_restore_env(saved)


def test_leading_dot_slash_normalized_both_sides() -> None:
	status, _allow, _oos = guard.evaluate(_body("./src/"), ["./src/x.ts"])
	assert status == guard.STATUS_IN_SCOPE


def test_bare_entry_matches_exact_path_and_descendants() -> None:
	status, _allow, oos = guard.evaluate(_body("frontend"), ["frontend", "frontend/a/b/c.ts"])
	assert status == guard.STATUS_IN_SCOPE, oos


def test_explicit_allowlist_entries_support_scope_lock_glob() -> None:
	status, allow, oos = guard.evaluate(
		"ignored because explicit allowlist entries are provided",
		["scripts/run.sh", "scripts/orchestrate/deploy/run.sh", "README.md"],
		allowlist_entries=["scripts/**/*.sh"],
	)
	assert status == guard.STATUS_OUT_OF_SCOPE
	assert allow == ["scripts/**/*.sh"]
	assert oos == ["README.md"]


# --------------------------------------------------------------------------
# Layer 1b — CLI exit-code contract
# --------------------------------------------------------------------------


def _run_cli(body: str, staged: list[str], allowlist_out: Path | None = None) -> tuple[int, str]:
	with tempfile.TemporaryDirectory() as td:
		tdp = Path(td)
		body_file = tdp / "body.txt"
		body_file.write_text(body, encoding="utf-8")
		staged_file = tdp / "staged.txt"
		staged_file.write_text("\n".join(staged) + "\n", encoding="utf-8")
		cmd = [
			sys.executable,
			str(GUARD_SCRIPT),
			"--issue-body-file",
			str(body_file),
			"--staged-file",
			str(staged_file),
		]
		if allowlist_out is not None:
			cmd += ["--allowlist-out", str(allowlist_out)]
		proc = subprocess.run(cmd, capture_output=True, text=True)
		return proc.returncode, proc.stdout


def test_cli_exit_codes_and_allowlist_dump() -> None:
	with tempfile.TemporaryDirectory() as td:
		al = Path(td) / "allow.txt"
		rc, out = _run_cli(_body("frontend/**"), ["frontend/a.tsx"], allowlist_out=al)
		assert rc == guard.EXIT_IN_SCOPE and out.strip() == ""
		assert al.read_text(encoding="utf-8").strip() == "frontend/**"

	rc, out = _run_cli(_body("frontend/**"), ["tasks/send.ts", "tasks/send.js"])
	assert rc == guard.EXIT_OUT_OF_SCOPE
	assert out.split() == ["tasks/send.ts", "tasks/send.js"]

	rc, _out = _run_cli("no allowlist here", ["whatever.ts"])
	assert rc == guard.EXIT_SKIP_NO_ALLOWLIST


def test_cli_explicit_allowlist_file_supports_scope_lock_glob() -> None:
	with tempfile.TemporaryDirectory() as td:
		tdp = Path(td)
		allowlist_file = tdp / "allowlist.txt"
		allowlist_file.write_text("scripts/**/*.sh\n", encoding="utf-8")
		staged_file = tdp / "staged.txt"
		staged_file.write_text("scripts/run.sh\nscripts/orchestrate/deploy/run.sh\nREADME.md\n", encoding="utf-8")
		allowlist_out = tdp / "allowlist_out.txt"
		proc = subprocess.run(
			[
				sys.executable,
				str(GUARD_SCRIPT),
				"--allowlist-file",
				str(allowlist_file),
				"--staged-file",
				str(staged_file),
				"--allowlist-out",
				str(allowlist_out),
			],
			capture_output=True,
			text=True,
		)
		assert proc.returncode == guard.EXIT_OUT_OF_SCOPE
		assert proc.stdout.split() == ["README.md"]
		assert allowlist_out.read_text(encoding="utf-8").strip() == "scripts/**/*.sh"


def test_automation_grant_requires_trusted_author_and_exact_paths() -> None:
	assert all(guard.is_automation_path(path) for path in (
		"scripts", "scripts/x.sh", ".github/actions/a.yml", ".GitHub/workflows/x.yml"))
	assert not any(guard.is_automation_path(path) for path in ("docs/scripts/x.md", "src/prompts.py"))
	meta = {"number": 42, "user": {"login": "maintainer"}, "author_association": "OWNER",
		"body": _body("./scripts/x.sh", ".GitHub/workflows/x.yml", "scripts/**", "prompts/",
			"scripts/../bad.sh", "docs/readme.md")}
	grant = guard.build_automation_grant(meta, "pipeline[bot]")
	assert grant["trusted"] and grant["paths"] == ["scripts/x.sh", ".GitHub/workflows/x.yml"]
	assert guard.check_automation_paths(["scripts/x.sh"], grant, "true", "42") == ("in-scope", [], "granted")
	assert guard.check_automation_paths(["scripts/y.sh"], grant, "true", "42") == (
		"out-of-scope", ["scripts/y.sh"], "path_not_granted")
	assert guard.check_automation_paths(["scripts/x.sh"], grant, "false", "42")[2] == "workflow_edits_disabled"
	assert guard.check_automation_paths(["scripts/x.sh"], grant, "true", "43")[2] == "grant_issue_mismatch"
	assert guard.check_automation_paths(["scripts/x.sh"], None, "true", "42")[2] == "grant_unavailable"
	assert guard.check_automation_paths(["docs/readme.md"], None, "false", "42")[0] == "in-scope"
	meta["author_association"] = "CONTRIBUTOR"
	assert guard.build_automation_grant(meta, "pipeline[bot]")["reason"] == "untrusted_author"
	meta["user"]["login"] = "pipeline[bot]"
	assert guard.build_automation_grant(meta, "pipeline[bot]")["trusted"]
	meta["author_association"] = "OWNER"
	assert guard.build_automation_grant(meta, "")["reason"] == "identity_unavailable"
	meta["user"]["login"] = ""
	assert guard.build_automation_grant(meta, "pipeline[bot]")["reason"] == "untrusted_author"
	meta["user"]["login"] = "maintainer"
	meta["body"] = "missing"
	assert guard.build_automation_grant(meta, "pipeline[bot]")["reason"] == "no_allowlist"
	meta["body"] = "files_touched:\n  not an item\n"
	assert guard.build_automation_grant(meta, "pipeline[bot]")["reason"] == "malformed_allowlist"


def test_pipeline_author_without_block_gets_open_grant() -> None:
	meta = {"number": 42, "user": {"login": "pipeline[bot]"}, "author_association": "NONE", "body": "missing"}
	grant = guard.build_automation_grant(meta, "pipeline[bot]")
	assert grant["trusted"] is True and grant["open"] is True
	assert grant["reason"] == "pipeline_author_no_allowlist" and grant["paths"] == []
	assert guard.check_automation_paths(["scripts/a.sh", ".github/workflows/x.yml"], grant, "true", "42") == (
		"in-scope", [], "pipeline_author_no_allowlist")
	assert guard.check_automation_paths(["scripts/a.sh"], grant, "false", "42")[2] == "workflow_edits_disabled"
	assert guard.check_automation_paths(["scripts/a.sh"], grant, "true", "43")[2] == "grant_issue_mismatch"
	# A malformed block still blocks the pipeline author.
	malformed = guard.build_automation_grant(dict(meta, body="files_touched:\n  not an item\n"), "pipeline[bot]")
	assert malformed["reason"] == "malformed_allowlist" and malformed["trusted"] is False and malformed["open"] is False
	assert guard.check_automation_paths(["scripts/a.sh"], malformed, "true", "42")[0] == "out-of-scope"
	# A declared block grants only its exact entries (no widening).
	declared = guard.build_automation_grant(dict(meta, body=_body("scripts/x.sh")), "pipeline[bot]")
	assert declared["reason"] == "granted" and declared["open"] is False
	assert guard.check_automation_paths(["scripts/y.sh"], declared, "true", "42") == (
		"out-of-scope", ["scripts/y.sh"], "path_not_granted")
	# A human OWNER without a block is still blocked.
	human = guard.build_automation_grant(dict(meta, user={"login": "maintainer"}, author_association="OWNER"),
		"pipeline[bot]")
	assert human["reason"] == "no_allowlist" and human["open"] is False
	assert guard.check_automation_paths(["scripts/a.sh"], human, "true", "42")[2] == "no_allowlist"
	# Case-different logins do not match the pipeline identity.
	assert guard.build_automation_grant(dict(meta, user={"login": "Pipeline[bot]"}), "pipeline[bot]")[
		"reason"] == "untrusted_author"


def test_open_grant_validation_is_strict() -> None:
	base = {"schema_version": guard.AUTOMATION_GRANT_SCHEMA, "issue_number": 42, "trusted": True,
		"open": True, "reason": "pipeline_author_no_allowlist", "paths": []}
	for override in ({"open": "true"}, {"open": 1}, {"trusted": False}, {"paths": ["scripts/a.sh"]},
		{"reason": "granted"}):
		assert guard.check_automation_paths(["scripts/a.sh"], dict(base, **override), "true", "42")[2] == \
			"grant_unavailable", override
	legacy = {key: value for key, value in base.items() if key != "open"}
	legacy.update(reason="granted", paths=["scripts/a.sh"])
	assert guard.check_automation_paths(["scripts/a.sh"], legacy, "true", "42") == ("in-scope", [], "granted")
	assert guard.check_automation_paths(["scripts/b.sh"], legacy, "true", "42")[2] == "path_not_granted"


def test_pipeline_author_open_grant_cli() -> None:
	with tempfile.TemporaryDirectory() as td:
		tdp = Path(td)
		meta = tdp / "meta.json"
		meta.write_text(json.dumps({"number": 42, "user": {"login": "bot"},
			"author_association": "NONE", "body": "no block"}), encoding="utf-8")
		grant_file = tdp / "grant.json"
		staged = tdp / "staged.txt"
		staged.write_text("scripts/a.sh\n.github/workflows/x.yml\n", encoding="utf-8")
		base = [sys.executable, str(GUARD_SCRIPT)]
		assert subprocess.run(base + ["--emit-automation-grant", str(grant_file),
			"--issue-meta-file", str(meta), "--pipeline-login", "bot"], check=False).returncode == 0
		record = json.loads(grant_file.read_text(encoding="utf-8"))
		assert record["open"] is True and record["reason"] == "pipeline_author_no_allowlist"
		proc = subprocess.run(base + ["--check-automation-paths", "--automation-grant-file", str(grant_file),
			"--staged-file", str(staged), "--allow-workflow-edits", "true", "--issue-number", "42"],
			capture_output=True, text=True)
		assert proc.returncode == 0 and proc.stdout.strip() == ""


def test_automation_grant_cli_denies_invalid_file_and_preserves_old_exit_codes() -> None:
	with tempfile.TemporaryDirectory() as td:
		tdp = Path(td)
		meta = tdp / "meta.json"
		meta.write_text(json.dumps({"number": 42, "user": {"login": "bot"},
			"author_association": "NONE", "body": _body("scripts/a.sh")}), encoding="utf-8")
		grant_file = tdp / "grant.json"
		staged = tdp / "staged.txt"
		staged.write_text("scripts/a.sh\n", encoding="utf-8")
		base = [sys.executable, str(GUARD_SCRIPT)]
		assert subprocess.run(base + ["--emit-automation-grant", str(grant_file),
			"--issue-meta-file", str(meta), "--pipeline-login", "bot"], check=False).returncode == 0
		cmd = base + ["--check-automation-paths", "--automation-grant-file", str(grant_file),
			"--staged-file", str(staged), "--allow-workflow-edits", "true", "--issue-number", "42"]
		assert subprocess.run(cmd, capture_output=True).returncode == 0
		grant_file.write_text("not json", encoding="utf-8")
		proc = subprocess.run(cmd, capture_output=True, text=True)
		assert proc.returncode == 30 and proc.stdout.strip() == "scripts/a.sh"
		assert proc.stderr.splitlines()[0] == "reason=grant_unavailable"


# --------------------------------------------------------------------------
# Layer 2 — extract-and-run the real guard fragments
# --------------------------------------------------------------------------


def _scope_fragment(label: str) -> str:
	source = IMPLEMENT_COMMIT_SCRIPT if label == "commit" else IMPLEMENT
	text = expanded_implement_text() if source == IMPLEMENT else source.read_text(encoding="utf-8")
	start = f"# >>> files_touched scope-enforcement guard ({label}) >>>"
	end = f"# <<< files_touched scope-enforcement guard ({label}) <<<"
	lines = text.splitlines()
	start_idx = next(i for i, line in enumerate(lines) if line.strip() == start)
	end_idx = next(i for i, line in enumerate(lines) if line.strip() == end)
	base = len(lines[start_idx]) - len(lines[start_idx].lstrip(" "))
	fragment = [line[base:] if len(line) >= base else line for line in lines[start_idx : end_idx + 1]]
	return "\n".join(fragment)


def _run_fragment(
	body: str,
	staged: list[str],
	*,
	enforce: str = "true",
	allow_out_of_scope: str = "false",
	label: str = "commit",
) -> tuple[int, str, str]:
	fragment = _scope_fragment(label)
	with tempfile.TemporaryDirectory() as td:
		tdp = Path(td)
		(tdp / "scripts").mkdir()
		shutil.copy(GUARD_SCRIPT, tdp / "scripts" / "files_touched_scope_guard.py")
		git_env = {
			key: value
			for key, value in os.environ.items()
			if key not in {"BASH_ENV", "ENV", "WORKSPACE_PATH", "GIT_DIR", "GIT_INDEX_FILE", "GIT_PREFIX", "GIT_WORK_TREE", "GIT_COMMON_DIR"}
		}
		subprocess.run(["git", "init", "-q"], cwd=tdp, check=True, env=git_env)
		subprocess.run(["git", "config", "user.email", "t@t"], cwd=tdp, check=True, env=git_env)
		subprocess.run(["git", "config", "user.name", "t"], cwd=tdp, check=True, env=git_env)
		for rel in staged:
			path = tdp / rel
			path.parent.mkdir(parents=True, exist_ok=True)
			path.write_text("x\n", encoding="utf-8")
			subprocess.run(["git", "add", "--", rel], cwd=tdp, check=True, env=git_env)
		body_file = tdp / "issue_body.txt"
		body_file.write_text(body, encoding="utf-8")
		gh_output = tdp / "gh_output.txt"
		gh_output.write_text("", encoding="utf-8")
		env = dict(git_env)
		env.update(
			{
				"ISSUE_BODY_FILE": str(body_file),
				"GITHUB_OUTPUT": str(gh_output),
				"TMPDIR": str(tdp),
				"ENFORCE_FILES_TOUCHED": enforce,
				"ALLOW_OUT_OF_SCOPE_FILES": allow_out_of_scope,
			}
		)
		proc = subprocess.run(
			["bash", "-c", "set -euo pipefail\n" + fragment],
			cwd=tdp,
			env=env,
			capture_output=True,
			text=True,
		)
		return proc.returncode, gh_output.read_text(encoding="utf-8"), proc.stdout + proc.stderr


def test_fragment_blocks_out_of_scope_incident() -> None:
	body = _body("frontend/**", ".github/workflows/send-status.yml", ".github/workflows/quote.yml")
	staged = ["tasks/send.ts", "tasks/send.js", "frontend/components/Send.tsx", ".github/workflows/quote.yml"]
	rc, gh_output, _log = _run_fragment(body, staged)
	assert rc == 1, gh_output
	assert "scope_violation_blocked=out-of-scope" in gh_output
	assert "tasks/send.ts" in gh_output and "tasks/send.js" in gh_output
	# In-scope paths must not be reported as violations.
	assert "frontend/components/Send.tsx" not in gh_output.split("scope_violation_allowlist")[0]


def test_fragment_allows_with_override() -> None:
	body = _body("frontend/**")
	rc, gh_output, log = _run_fragment(body, ["tasks/send.ts"], allow_out_of_scope="true")
	assert rc == 0, log
	assert "scope_violation_blocked" not in gh_output
	assert "ALLOW_OUT_OF_SCOPE_FILES=true" in log


def test_fragment_passes_in_scope() -> None:
	body = _body("frontend/**", "README.md")
	rc, gh_output, log = _run_fragment(body, ["frontend/app.tsx", "README.md"])
	assert rc == 0, log
	assert "scope_violation_blocked" not in gh_output


def test_fragment_skips_without_allowlist() -> None:
	rc, gh_output, log = _run_fragment("No files_touched block here.", ["tasks/send.ts"])
	assert rc == 0, log
	assert "scope_violation_blocked" not in gh_output
	assert "skipped" in log.lower()


def test_fragment_master_toggle_off_skips() -> None:
	rc, gh_output, log = _run_fragment(_body("frontend/**"), ["tasks/send.ts"], enforce="false")
	assert rc == 0, log
	assert "scope_violation_blocked" not in gh_output
	assert "disabled" in log.lower()


_COMMIT_RESULT_GUARD_LINE = re.compile(
	r"\s*IMPLEMENT_COMMIT_GUARD=[a-z0-9_]+"
	# The preflight guard prints one literal IMPLEMENT_PREFLIGHT_GUARD reason
	# line before each refusal exit (issue #12503). Like the commit tag it is
	# preflight-only diagnostics, not guard logic.
	r'|\s*echo "IMPLEMENT_PREFLIGHT_GUARD outcome=rejected reason=[a-z][a-z0-9_]*"'
)


def _strip_comments(fragment: str) -> str:
	# The commit helper tags each refusal with an IMPLEMENT_COMMIT_GUARD=<class>
	# line for its IMPLEMENT_COMMIT_RESULT log line (issue #11327). That tag is
	# commit-only bookkeeping, not guard logic, so the parity checks ignore it.
	keep = [
		ln for ln in fragment.splitlines()
		if ln.strip() and not ln.strip().startswith("#") and not _COMMIT_RESULT_GUARD_LINE.fullmatch(ln)
	]
	return "\n".join(keep)


def test_preflight_and_commit_fragments_share_logic() -> None:
	# Both guard sites must run identical executable logic (only the marker
	# label and surrounding comments differ).
	assert _strip_comments(_scope_fragment("preflight")) == _strip_comments(_scope_fragment("commit"))


def _automation_fragment(label: str) -> str:
	source = IMPLEMENT_COMMIT_SCRIPT if label == "commit" else IMPLEMENT
	lines = (expanded_implement_text() if source == IMPLEMENT else source.read_text(encoding="utf-8")).splitlines()
	start = next(i for i, line in enumerate(lines) if line.strip() == f"# >>> automation-path grant guard ({label}) >>>")
	end = next(i for i, line in enumerate(lines) if line.strip() == f"# <<< automation-path grant guard ({label}) <<<")
	base = len(lines[start]) - len(lines[start].lstrip(" "))
	return "\n".join(line[base:] for line in lines[start : end + 1])


def _run_automation_fragment(label: str, body: str, staged: str, *, association: str = "OWNER",
	login: str = "maintainer", pipeline_login: str = "pipeline[bot]", allow_edits: str = "true",
	grant_present: bool = True, helper_present: bool = True, rename: bool = False) -> tuple[int, str]:
	with tempfile.TemporaryDirectory() as td:
		tdp = Path(td)
		(tdp / "scripts").mkdir()
		if helper_present:
			shutil.copy(GUARD_SCRIPT, tdp / "scripts" / GUARD_SCRIPT.name)
		git_env = {key: value for key, value in os.environ.items() if key not in {
			"BASH_ENV", "ENV", "WORKSPACE_PATH", "GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE", "GIT_COMMON_DIR"}}
		for command in (["git", "init", "-q"], ["git", "config", "user.email", "t@t"],
			["git", "config", "user.name", "t"]):
			subprocess.run(command, cwd=tdp, check=True, env=git_env)
		path = tdp / staged
		path.parent.mkdir(parents=True, exist_ok=True)
		path.write_text("x\n", encoding="utf-8")
		subprocess.run(["git", "add", "--", staged], cwd=tdp, check=True, env=git_env)
		if rename:
			subprocess.run(["git", "commit", "-qm", "base"], cwd=tdp, check=True, env=git_env)
			path.rename(tdp / "renamed.txt")
			subprocess.run(["git", "add", "-A"], cwd=tdp, check=True, env=git_env)
		grant_file = tdp / "grant.json"
		if grant_present:
			grant_file.write_text(json.dumps(guard.build_automation_grant({"number": 42,
				"user": {"login": login}, "author_association": association, "body": body}, pipeline_login)), encoding="utf-8")
		output = tdp / "output.txt"
		output.write_text("", encoding="utf-8")
		env = dict(git_env, GITHUB_OUTPUT=str(output), ISSUE_NUMBER="42", TMPDIR=str(tdp),
			AUTOMATION_PATH_GRANT_FILE=str(grant_file), ALLOW_WORKFLOW_EDITS=allow_edits,
			RUNTIME_DIR=str(tdp), ENFORCE_FILES_TOUCHED="false", ALLOW_OUT_OF_SCOPE_FILES="true")
		proc = subprocess.run(["bash", "-c", "set -euo pipefail\n" + _automation_fragment(label)],
			cwd=tdp, env=env, capture_output=True, text=True)
		return proc.returncode, output.read_text(encoding="utf-8")


def test_automation_fragments_share_logic_and_fail_closed() -> None:
	assert _strip_comments(_automation_fragment("preflight")) == _strip_comments(_automation_fragment("commit"))
	for label in ("preflight", "commit"):
		for options in ({"association": "CONTRIBUTOR"}, {"body": "missing"},
			{"pipeline_login": ""}, {"allow_edits": "false"}, {"grant_present": False},
			{"helper_present": False}, {"rename": True, "body": _body("docs/renamed.txt")},
			{"staged": "scripts/a\nb.sh"}):
			inputs = {"body": _body("scripts/a.sh"), "staged": "scripts/a.sh", **options}
			rc, output = _run_automation_fragment(label, **inputs)
			assert rc == 1 and "scope_violation_blocked=automation-path" in output, (label, options, output)
		rc, output = _run_automation_fragment(label, _body("scripts/a.sh"), "scripts/a.sh")
		assert rc == 0 and "scope_violation_blocked" not in output
		rc, output = _run_automation_fragment(label, _body("scripts/\u00e9.sh"), "scripts/\u00e9.sh")
		assert rc == 0 and "scope_violation_blocked" not in output, (label, output)
		rc, output = _run_automation_fragment(label, "missing", "docs/x.md", grant_present=False)
		assert rc == 0 and "scope_violation_blocked" not in output
		rc, output = _run_automation_fragment(label, "missing", "scripts/a.sh", login="pipeline[bot]")
		assert rc == 0 and "scope_violation_blocked" not in output, (label, output)
		rc, output = _run_automation_fragment(label, "files_touched:\n  not an item\n", "scripts/a.sh",
			login="pipeline[bot]")
		assert rc == 1 and "reason=malformed_allowlist" in output, (label, output)


# --------------------------------------------------------------------------
# Layer 3 — static wiring assertions
# --------------------------------------------------------------------------


def _implement_text() -> str:
	return expanded_implement_text()


def _implement_commit_text() -> str:
	return IMPLEMENT_COMMIT_SCRIPT.read_text(encoding="utf-8")


def _implement_guard_handler_text() -> str:
	return IMPLEMENT_GUARD_HANDLER.read_text(encoding="utf-8")


def _scope_alert_block_text() -> str:
	text = _implement_guard_handler_text()
	start = text.index('if [ -n "${SVB_REASON:-}" ]; then')
	end = text.index("\nREASON_HUMAN=", start)
	return text[start:end]


def test_env_vars_mapped() -> None:
	text = _implement_text()
	assert "ENFORCE_FILES_TOUCHED: ${{ vars.ENFORCE_FILES_TOUCHED || 'true' }}" in text
	assert "ALLOW_OUT_OF_SCOPE_FILES: ${{ vars.ALLOW_OUT_OF_SCOPE_FILES || 'false' }}" in text


def test_both_guard_sites_invoke_script_and_emit_outputs() -> None:
	text = _implement_text()
	commit_text = _implement_commit_text()
	combined_text = text + "\n" + commit_text
	assert text.count("files_touched scope-enforcement guard (preflight)") >= 1
	assert commit_text.count("files_touched scope-enforcement guard (commit)") >= 1
	assert combined_text.count('python3 "${IMPLEMENT_STAGED_SUPPORT_RUN_DIR:-scripts}/files_touched_scope_guard.py"') == 7
	assert commit_text.count("scope_violation_blocked=remediation-no-code") == 1
	assert combined_text.count("scope_violation_blocked=out-of-scope") == 2
	assert "scope_violation_blocked=scope-lock-label" in commit_text


def test_automation_grant_wiring() -> None:
	workflow = _implement_text()
	commit = _implement_commit_text()
	metadata = workflow.split("- name: Fetch issue metadata", 1)[1].split("- name: Detect smoke test", 1)[0]
	assert 'gh api user --jq .login' in metadata
	assert '--emit-automation-grant' in metadata and 'AUTOMATION_PATH_GRANT_FILE=' in metadata
	assert workflow.index("# >>> automation-path grant guard (preflight)") < workflow.index("# >>> files_touched scope-enforcement guard (preflight)")
	assert workflow.index('done < "${STAGED_SUPPORT_LEDGER}"', workflow.index("- name: Preflight destructive-commit guard")) < workflow.index("# >>> automation-path grant guard (preflight)")
	assert commit.index("# >>> automation-path grant guard (commit)") < commit.index("# >>> files_touched scope-enforcement guard (commit)")
	assert 'guard_rejection_marker automation-path' in _implement_guard_handler_text()


def test_alert_step_handles_scope() -> None:
	workflow_text = _implement_text()
	handler_text = _implement_guard_handler_text()
	assert "scope_violation_blocked != ''" in workflow_text
	assert "gh label create 'ai:scope-blocked'" in handler_text
	assert "gh label edit 'ai:scope-blocked'" in handler_text
	assert "SCOPE_BLOCK_LABEL_DESCRIPTION='Implementation blocked: staged files fell outside files_touched scope; human review required'" in handler_text
	assert "if scope_latched_labels=\"$(gh issue view \"${ISSUE_NUMBER}\" --repo \"${GITHUB_REPOSITORY}\" --json labels -q '.labels[].name' 2>/dev/null)\"; then" in handler_text
	assert "Confirmed ai:scope-blocked is latched on #${ISSUE_NUMBER}; redispatch will be refused until a human removes it." in handler_text
	assert "::error::FAILED to latch ai:scope-blocked on #${ISSUE_NUMBER}; the redispatch block is NOT in effect. Apply it manually:" in handler_text
	assert "::warning::Could not verify ai:scope-blocked on #${ISSUE_NUMBER}; gh issue view failed, so the latch state is unknown." in handler_text
	assert r"The workflow attempted to label this issue \`ai:scope-blocked\`, but the follow-up label read failed. Future redispatch is **not confirmed blocked**; re-check the label manually before redispatch." in handler_text
	assert r"This issue is now labeled \`ai:scope-blocked\`" not in handler_text
	assert "Issue is now ai:scope-blocked." not in handler_text
	assert "SVB_REASON: ${{ steps.preflight_destructive_guard.outputs.scope_violation_blocked" in workflow_text
	# Issue #10935: removing ai:scope-blocked leaves no phase label, so every
	# scope comment names the ai:awaiting-approval restore before /approved.
	assert (
		r"Removing \`ai:scope-blocked\` leaves this issue with no phase label. "
		r"Add \`ai:awaiting-approval\` back before posting \`/approved\`."
	) in handler_text
	assert r"restores it automatically only when a trusted implementation plan is already on the issue." in handler_text
	redispatch_at = handler_text.index('      echo "${SCOPE_REDISPATCH_HINT}"\n')
	restore_at = handler_text.index('      echo "${SCOPE_PHASE_RESTORE_HINT}"\n')
	marker_at = handler_text.index('guard_rejection_marker scope-lock "${SVB_REASON}"')
	assert redispatch_at < restore_at < marker_at


def test_scope_alert_step_verifies_latch_after_write() -> None:
	scope_text = _scope_alert_block_text()
	assert "if scope_latched_labels=\"$(gh issue view \"${ISSUE_NUMBER}\" --repo \"${GITHUB_REPOSITORY}\" --json labels -q '.labels[].name' 2>/dev/null)\"; then" in scope_text
	assert "grep -qxF 'ai:scope-blocked' <<< \"${scope_latched_labels}\"" in scope_text
	assert "::error::FAILED to latch ai:scope-blocked" in scope_text
	assert "::warning::Could not verify ai:scope-blocked" in scope_text
	assert 'echo "${SCOPE_COMMIT_STATE} ${SCOPE_LATCH_STATUS_LINE}"' in scope_text
	assert '"${SCOPE_TG_LATCH_LINE}"' in scope_text
	assert "This issue is now labeled" not in scope_text


def test_failure_gates_mirror_scope() -> None:
	text = _implement_text()
	# The five downstream failure-gate steps must suppress on a scope block the
	# same way they do on a destructive block.
	for needle in (
		"- name: Handle no-op implementation",
		"- name: Capture post-Codex validation errors",
		"- name: Diagnose post-Codex failure and create fix-up issues",
		"- name: Comment on issue failure",
		"- name: Telegram failure notification",
	):
		idx = text.index(needle)
		gate = text[idx : text.index("\n", text.index("if:", idx))]
		assert "scope_violation_blocked == ''" in gate, needle


def test_redispatch_refusal_checks_scope_label() -> None:
	text = _implement_text()
	assert 'index("ai:scope-blocked") != null' in text


def test_bootstrap_fetches_guard_helper() -> None:
	text = _implement_text()
	assert "for f in files_touched_scope_guard.py; do" in text


def test_label_contract_and_helper_have_scope_blocked() -> None:
	contract = json.loads(LABEL_CONTRACT.read_text(encoding="utf-8"))
	assert "ai:scope-blocked" in contract["labels"]
	desc = contract["labels"]["ai:scope-blocked"]["description"]
	assert len(desc) <= 100
	helper = LABEL_HELPERS.read_text(encoding="utf-8")
	assert '["ai:scope-blocked"]="b60205"' in helper
	assert f'["ai:scope-blocked"]="{desc}"' in helper
	assert f"--description '{desc}'" in _implement_guard_handler_text()
	# It is a latch label, not a phase label.
	for group in contract.get("phase_groups", []):
		assert "ai:scope-blocked" not in group.get("members", [])


# --------------------------------------------------------------------------
# Plan auto-approval gate (issue #6769)
# --------------------------------------------------------------------------

_PROTECTED_PLAN = """Implementation Plan

### 1. Files likely to change

- `scripts/security_audit.sh`: fix the finding.
- `./.GitHub/workflows/plan.yml`
- `README.md`
- `prompts/` and `scripts/**/*.py`

No changes to:
- `scripts/hidden_negated.sh`

### 2. Functions
Mention `scripts/outside_section.sh` in prose.
"""


def test_plan_extractor_reads_files_section() -> None:
	# Negated wording never hides a listed path (fail closed); the next
	# same-level heading ends the section.
	assert guard.extract_plan_automation_paths(_PROTECTED_PLAN) == [
		"scripts/security_audit.sh", ".GitHub/workflows/plan.yml", "prompts/", "scripts/**/*.py",
		"scripts/hidden_negated.sh"]


def test_plan_extractor_heading_lead_in_and_bullet_negatives() -> None:
	plan = ("## Files to change\n- `scripts/a.sh`\n- No changes to `scripts/b.sh`\n"
		"## Other\n- `scripts/c.sh`\n")
	# A bullet-prefixed negative is scanned normally (it cannot hide siblings).
	assert guard.extract_plan_automation_paths(plan) == ["scripts/a.sh", "scripts/b.sh"]


def test_plan_extractor_nested_heading_does_not_end_section() -> None:
	# Regression: a nested heading ended the section, the extraction came back
	# empty, and the plan was auto-approved.
	plan = ("### 1. Files likely to change\n#### Existing files\n- `scripts/security_audit.sh`\n"
		"### 2. Functions\n- `scripts/outside.sh`\n")
	assert guard.extract_plan_automation_paths(plan) == ["scripts/security_audit.sh"]
	plain = "1. Files likely to change\n#### Scripts\n- `scripts/a.sh`\n## Decisions\n- `scripts/b.sh`\n"
	assert guard.extract_plan_automation_paths(plain) == ["scripts/a.sh"]
	bold = "**1. Files likely to change**\n- `scripts/a.sh`\n## Decisions\n- `scripts/b.sh`\n"
	assert guard.extract_plan_automation_paths(bold) == ["scripts/a.sh"]


def test_plan_extractor_negated_lead_in_cannot_hide_paths() -> None:
	# Regression: a positive lead-in containing negation words suppressed the
	# protected bullets below it.
	plan = ("### 1. Files likely to change\nNot a new module; these existing files are modified:\n"
		"- `scripts/security_audit.sh`\n")
	assert guard.extract_plan_automation_paths(plan) == ["scripts/security_audit.sh"]
	assert guard.evaluate_plan_auto_approval(guard.extract_plan_automation_paths(plan), None,
		flag_enabled=False, allow_workflow_edits="true", issue_number="42")[0] == "hold"


def test_plan_extractor_reads_lead_in_line_paths() -> None:
	# Regression: a path on the lead-in line was dropped, so the plan was
	# auto-approved even with the flag off.
	for plan in ("### Files to change: `scripts/security_audit.sh`\n### Functions\n",
		"Files likely to change: `scripts/security_audit.sh`\n"):
		paths = guard.extract_plan_automation_paths(plan)
		assert paths == ["scripts/security_audit.sh"], plan
		assert guard.evaluate_plan_auto_approval(paths, None, flag_enabled=False,
			allow_workflow_edits="true", issue_number="42")[0] == "hold"


def test_plan_extractor_underscore_does_not_hide_paths() -> None:
	# Regression: `_` counted as a boundary character, so underscore emphasis
	# hid a protected path.
	plan = "### Files likely to change\n- _scripts/security_audit.sh_\n- my_scripts/x.sh\n"
	paths = guard.extract_plan_automation_paths(plan)
	assert paths == ["scripts/security_audit.sh_", "scripts/x.sh"]
	assert guard.evaluate_plan_auto_approval(paths, None, flag_enabled=False,
		allow_workflow_edits="true", issue_number="42")[0] == "hold"


def test_plan_extractor_falls_back_to_whole_text() -> None:
	plan = "Edit /scripts/x.sh, keep src/scripts/y.sh, and update scripts/z.py:12.\nAlso README.md."
	assert guard.extract_plan_automation_paths(plan) == ["scripts/x.sh", "scripts/z.py"]
	assert guard.extract_plan_automation_paths("### Files to change\n- `src/app.py`\n") == []


def test_plan_extractor_never_truncates_unusual_filenames() -> None:
	# Regression: `scripts/a+b.py` was cut to `scripts/a`, so a grant for the
	# prefix approved a plan that lists a different, ungranted path.
	plan = "### Files likely to change\n- scripts/a+b.py\n- **scripts/c.sh**\n- (scripts/d(1).sh:3).\n"
	paths = guard.extract_plan_automation_paths(plan)
	assert paths == ["scripts/a+b.py", "scripts/c.sh", "scripts/d(1).sh"]
	prefix_grant = guard.build_automation_grant(_owner_meta("scripts/a"), "pipeline[bot]")
	assert guard.evaluate_plan_auto_approval(["scripts/a+b.py"], prefix_grant, flag_enabled=True,
		allow_workflow_edits="true", issue_number="42")[0] == "hold"


def _owner_meta(*entries: str, number: int = 42) -> dict:
	return {"number": number, "user": {"login": "maintainer"}, "author_association": "OWNER",
		"body": _body(*entries) if entries else "no block"}


def _pipeline_meta(number: int = 42) -> dict:
	return {"number": number, "user": {"login": "pipeline[bot]"}, "author_association": "NONE",
		"body": "Security finding fix. No files_touched block."}


def test_plan_gate_flag_off_holds_protected_and_approves_ordinary() -> None:
	assert guard.evaluate_plan_auto_approval([], None, flag_enabled=False, allow_workflow_edits="true",
		issue_number="42") == ("approve", "none", [])
	assert guard.evaluate_plan_auto_approval(["README.md"], None, flag_enabled=False,
		allow_workflow_edits="true", issue_number="42") == ("approve", "none", [])
	granted = guard.build_automation_grant(_owner_meta("scripts/a.sh"), "pipeline[bot]")
	assert guard.evaluate_plan_auto_approval(["scripts/a.sh"], granted, flag_enabled=False,
		allow_workflow_edits="true", issue_number="42") == (
		"hold", "automation_path_plan_auto_approval_disabled", ["scripts/a.sh"])


def test_plan_gate_flag_on_requires_exact_trusted_grants() -> None:
	paths = ["scripts/a.sh", ".github/workflows/x.yml"]
	open_grant = guard.build_automation_grant(_pipeline_meta(), "pipeline[bot]")
	assert open_grant["open"] is True
	assert guard.evaluate_plan_auto_approval(paths, open_grant, flag_enabled=True, allow_workflow_edits="true",
		issue_number="42") == ("hold", "open_grant_not_exact", paths)
	full = guard.build_automation_grant(_owner_meta(*paths), "pipeline[bot]")
	assert guard.evaluate_plan_auto_approval(paths, full, flag_enabled=True, allow_workflow_edits="true",
		issue_number="42") == ("approve", "granted", [])
	partial = guard.build_automation_grant(_owner_meta("scripts/a.sh"), "pipeline[bot]")
	assert guard.evaluate_plan_auto_approval(paths, partial, flag_enabled=True, allow_workflow_edits="true",
		issue_number="42") == ("hold", "path_not_granted", [".github/workflows/x.yml"])
	untrusted = guard.build_automation_grant(dict(_owner_meta(*paths), author_association="NONE"), "pipeline[bot]")
	assert guard.evaluate_plan_auto_approval(paths, untrusted, flag_enabled=True, allow_workflow_edits="true",
		issue_number="42")[1] == "untrusted_author"
	assert guard.evaluate_plan_auto_approval(paths, full, flag_enabled=True, allow_workflow_edits="false",
		issue_number="42")[1] == "workflow_edits_disabled"
	assert guard.evaluate_plan_auto_approval(paths, full, flag_enabled=True, allow_workflow_edits="true",
		issue_number="43")[1] == "grant_issue_mismatch"
	# Directory and glob entries can never be granted exactly.
	dir_grant = guard.build_automation_grant(_owner_meta("prompts/"), "pipeline[bot]")
	assert guard.evaluate_plan_auto_approval(["prompts/"], dir_grant, flag_enabled=True,
		allow_workflow_edits="true", issue_number="42")[0] == "hold"


def test_plan_gate_preserves_implement_guard_open_grant() -> None:
	# Regression: the implement-time guard still accepts the open grant.
	open_grant = guard.build_automation_grant(_pipeline_meta(), "pipeline[bot]")
	assert guard.check_automation_paths(["scripts/security_audit.sh"], open_grant, "true", "42") == (
		"in-scope", [], "pipeline_author_no_allowlist")


def _run_plan_gate_cli(plan: str | None, flag: str, meta: dict | str | None, *,
	login: str = "pipeline[bot]") -> tuple[int, dict]:
	with tempfile.TemporaryDirectory() as td:
		tdp = Path(td)
		plan_file = tdp / "plan.md"
		if plan is not None:
			plan_file.write_text(plan, encoding="utf-8")
		args = [sys.executable, str(GUARD_SCRIPT), "--plan-auto-approval-gate", "--plan-file", str(plan_file),
			"--flag-enabled", flag, "--pipeline-login", login, "--allow-workflow-edits", "true",
			"--issue-number", "42"]
		if meta is not None:
			meta_file = tdp / "meta.json"
			meta_file.write_text(meta if isinstance(meta, str) else json.dumps(meta), encoding="utf-8")
			args += ["--issue-meta-file", str(meta_file)]
		proc = subprocess.run(args, capture_output=True, text=True, check=False)
		return proc.returncode, json.loads(proc.stdout)


def test_plan_gate_cli_ungranted_security_finding_held() -> None:
	plan = "### Files likely to change\n- `scripts/security_audit.sh`\n"
	for flag, reason in (("false", "automation_path_plan_auto_approval_disabled"), ("true", "open_grant_not_exact")):
		code, record = _run_plan_gate_cli(plan, flag, _pipeline_meta())
		assert code == guard.EXIT_AUTOMATION_UNGRANTED, (flag, record)
		assert record["decision"] == "hold" and record["reason"] == reason
		assert record["protected_paths"] == ["scripts/security_audit.sh"]
		assert record["log_paths"] == "scripts/security_audit.sh"


def test_plan_gate_cli_granted_and_ordinary_plans() -> None:
	plan = "### Files likely to change\n- `scripts/a.sh`\n- `.github/workflows/x.yml`\n"
	meta = _owner_meta("scripts/a.sh", ".github/workflows/x.yml")
	code, record = _run_plan_gate_cli(plan, "true", meta)
	assert code == 0 and record["decision"] == "approve" and record["reason"] == "granted"
	code, record = _run_plan_gate_cli(plan, "off", meta)
	assert code == guard.EXIT_AUTOMATION_UNGRANTED and record["reason"] == "automation_path_plan_auto_approval_disabled"
	code, record = _run_plan_gate_cli("### Files likely to change\n- `src/app.py`\n", "false", None)
	assert code == 0 and record == {"decision": "approve", "reason": "none", "protected_paths": [],
		"denied_paths": [], "log_paths": "none"}


def test_plan_gate_flag_defaults_on() -> None:
	# An empty value is on, like the `|| 'true'` workflow defaults; only an
	# explicit off value holds every automation-path plan.
	plan = "## Files likely to change\n- `scripts/a.sh`\n\n## Functions or modules to implement\n- `scripts/b.sh`\n"
	meta = _owner_meta("scripts/a.sh")
	code, record = _run_plan_gate_cli(plan, "", meta)
	assert code == 0 and record["reason"] == "granted" and record["protected_paths"] == ["scripts/a.sh"]
	for off in ("false", "FALSE", "0", "no", "maybe"):
		assert _run_plan_gate_cli(plan, off, meta)[1]["reason"] == "automation_path_plan_auto_approval_disabled", off


def test_plan_gate_cli_fails_closed() -> None:
	plan = "### Files likely to change\n- `scripts/a.sh`\n"
	assert _run_plan_gate_cli(None, "false", None)[1]["reason"] == "plan_gate_error"
	assert _run_plan_gate_cli("   \n", "false", None)[1]["reason"] == "plan_gate_error"
	assert _run_plan_gate_cli(plan, "true", None)[1]["reason"] == "issue_meta_unavailable"
	assert _run_plan_gate_cli(plan, "true", "{not json")[1]["reason"] == "plan_gate_error"
	assert _run_plan_gate_cli(plan, "true", _owner_meta("scripts/a.sh"), login="")[1]["reason"] == \
		"identity_unavailable"


def test_plan_gate_log_paths_are_sanitized() -> None:
	rendered = guard.plan_gate_log_paths(["scripts/a\n::error::x.sh", "scripts/" + "b" * 300] + [
		f"scripts/{i}.sh" for i in range(30)])
	assert "\n" not in rendered and "::" not in rendered and " " not in rendered
	assert len(rendered.split(",")) == guard.PLAN_LOG_PATHS_MAX_ENTRIES
	assert all(len(item) <= guard.PLAN_LOG_PATH_MAX_CHARS for item in rendered.split(","))
	assert guard.plan_gate_log_paths([]) == "none"


def test_plan_gate_origin_repo_verifies_pipeline_source_chain() -> None:
	# Regression: the plan gate built the grant without an origin fetcher, so
	# an exact grant on a pipeline-authored derived issue always held with
	# origin_unverified, unlike the implement-time guard (--origin-repo).
	body = _body("scripts/a.sh") + ("\n---\n**Orchestrator metadata** (do not edit)\n"
		"- Type: implement-fix-up (post-codex-validation)\n- Source issue: #41\n")
	meta = {"number": 42, "user": {"login": "pipeline[bot]"}, "author_association": "NONE", "body": body}
	plan = "### Files likely to change\n- `scripts/a.sh`\n"
	reads: list[tuple[str, int]] = []

	def fake_fetch(repo: str, number: int):
		reads.append((repo, number))
		return {"number": number, "user": {"login": "maintainer"}, "author_association": "OWNER", "body": "x"}

	original = guard.fetch_issue_with_gh
	guard.fetch_issue_with_gh = fake_fetch
	try:
		with tempfile.TemporaryDirectory() as td:
			plan_file = Path(td) / "plan.md"
			plan_file.write_text(plan, encoding="utf-8")
			meta_file = Path(td) / "meta.json"
			meta_file.write_text(json.dumps(meta), encoding="utf-8")
			held, code = guard.run_plan_auto_approval_gate(str(plan_file), "true", str(meta_file),
				"pipeline[bot]", "true", "42")
			assert code == guard.EXIT_AUTOMATION_UNGRANTED and held["reason"] == "origin_unverified"
			assert reads == []
			record, code = guard.run_plan_auto_approval_gate(str(plan_file), "true", str(meta_file),
				"pipeline[bot]", "true", "42", "owner/repo")
			assert code == 0 and record["decision"] == "approve" and record["reason"] == "granted", record
			assert reads == [("owner/repo", 41)]
			bad, _ = guard.run_plan_auto_approval_gate(str(plan_file), "true", str(meta_file),
				"pipeline[bot]", "true", "42", "not a repo")
			assert bad["reason"] == "origin_unverified"
	finally:
		guard.fetch_issue_with_gh = original


# --- Plan files outside files_touched (consumer #4795) ---------------------

_WIDENED_PLAN = ("## Files likely to change\n- `backend/withdrawal_flow.py`\n- `backend/poll.py`\n"
	"- `package-lock.json`\n- `agents.d/1-x.md`\n- `src/` (directory, not checked)\n")


def _with_env(**values):
	names = ("ENFORCE_FILES_TOUCHED", "ALLOW_OUT_OF_SCOPE_FILES", "PLAN_FILES_TOUCHED_GATE_ENABLED",
		"SCOPE_GUARD_AUTO_ALLOW_PATHS")
	saved = {name: os.environ.get(name) for name in names}
	for name in names:
		os.environ.pop(name, None)
	os.environ.update(values)
	return saved


def _restore_env(saved) -> None:
	for name, value in saved.items():
		if value is None:
			os.environ.pop(name, None)
		else:
			os.environ[name] = value


def test_plan_files_outside_files_touched_uses_the_implement_matcher() -> None:
	body = _body("backend/poll.py", "agents.md")
	# Lockfiles and agents.d fragments (agents.md listed) are allowed as at
	# implement; a directory token is not an exact file and is not checked.
	assert guard.plan_files_outside_files_touched(_WIDENED_PLAN, body) == ["backend/withdrawal_flow.py"]
	assert guard.plan_files_outside_files_touched(_WIDENED_PLAN, _body("backend/")) == ["agents.d/1-x.md"]
	# No list, an empty list or a malformed one: implement skips, so no check.
	for skipped in ("no list here", "files_touched:\n", "files_touched:\nsee below\n- a.py\n"):
		assert guard.plan_files_outside_files_touched(_WIDENED_PLAN, skipped) == [], skipped
	# A plan without a Files section names no exact files.
	assert guard.plan_files_outside_files_touched("Change `backend/x.py`.", body) == []
	# A heal-route issue (label or fingerprint marker, as implement decides):
	# implement enforces its scope marker, not files_touched.
	scope_marker = "\n<!-- ai:workflow-heal-scope:v1 paths=backend/poll.py runs=1 -->\n"
	fp_marker = "\n<!-- workflow-failure-heal:fp=" + "a" * 64 + " -->\n"
	assert guard.plan_files_outside_files_touched(_WIDENED_PLAN, body + fp_marker) == []
	assert guard.plan_files_outside_files_touched(_WIDENED_PLAN, body, [{"name": "ai:workflow-heal"}]) == []
	assert guard.plan_files_outside_files_touched(_WIDENED_PLAN, body, ["ai:workflow-heal"]) == []
	# The scope marker alone is not the heal route: implement enforces files_touched.
	assert guard.plan_files_outside_files_touched(_WIDENED_PLAN, body + scope_marker) == ["backend/withdrawal_flow.py"]


# Consumer tele-funtoken-msg-scoring #5101: the planner put its Scope-mode
# lines right under the Files bullets, and the justification named files it
# chose NOT to change. The plan was held with plan_files_outside_files_touched.
_SCOPE_MODE_PLAN = ("## Files likely to change\n- `ft.games/app.py`\n- `tests/test_wof_spin.py`\n"
	"- `changelog.d/5101-wof-spin.md` (new)\n\nScope-mode: Hold Scope\n"
	"Reuse-audit: extends _safe_record_streaks_quests_wof_spin\n"
	"Scope-mode justification: deeper fixes would edit `ft.games/db_indexes.py` and "
	"`ft.games/streaks_quests.py`, which are outside the protected scope.\n\n"
	"## Automation / wiring\n- No new script.\n")


def test_plan_file_paths_stop_at_scope_mode_metadata() -> None:
	listed = ["ft.games/app.py", "tests/test_wof_spin.py", "changelog.d/5101-wof-spin.md"]
	assert guard.extract_plan_file_paths(_SCOPE_MODE_PLAN) == listed
	body = _body("ft.games/app.py", "tests/test_wof_spin.py", "changelog.d/*.md")
	assert guard.plan_files_outside_files_touched(_SCOPE_MODE_PLAN, body, issue_number=5101) == []
	# Bold, differently cased, listed or nested lead-ins are skipped too; the
	# file bullet after them is still read.
	for lead in ("**Scope-mode:** Hold Scope", "reuse-audit: extends f", "Implementation-time estimate: 20 minutes",
			"__Scope-mode justification__: see `ft.games/db_indexes.py`",
			"- **Scope-mode:** Hold Scope, not `ft.games/db_indexes.py`", "10. Reuse-audit: extends `e/f.py`",
			"    - **Scope-mode:** Hold Scope, not `x/y.py`"):
		plan = f"## Files likely to change\n- `a/b.py`\n{lead}\n- `c/d.py`\n"
		assert guard.extract_plan_file_paths(plan) == ["a/b.py", "c/d.py"], lead
	# The justification's prose continuation is skipped up to the next file bullet.
	assert guard.extract_plan_file_paths("## Files likely to change\nScope-mode: Hold Scope\n"
		"Scope-mode justification: deeper fixes would edit\n`x/rejected.py`, out of scope.\n- `a/b.py`\n") == ["a/b.py"]
	# Metadata before the bullets does not hide them from the files_touched check.
	before = "## Files likely to change\nScope-mode: Hold Scope\n- `a/b.py`\n- `e/out.py`\n"
	assert guard.plan_files_outside_files_touched(before, _body("a/b.py")) == ["e/out.py"]
	# A bullet that merely mentions the word does not end the list.
	assert guard.extract_plan_file_paths(
		"## Files likely to change\n- `a/b.py` (Scope-mode: n/a)\n- `c/d.py`\n") == ["a/b.py", "c/d.py"]
	# The protected-path scan still reads the whole section (fails closed).
	protected = _SCOPE_MODE_PLAN.replace("`ft.games/db_indexes.py`", "`scripts/x.sh`")
	assert "scripts/x.sh" in guard.extract_plan_automation_paths(protected)
	# The heal-scope gate still checks an exact file listed after the metadata.
	with tempfile.TemporaryDirectory() as tmp:
		plan_file, scope_file = Path(tmp, "plan.md"), Path(tmp, "scope.txt")
		plan_file.write_text("## Files likely to change\n- `a/b.py`\nScope-mode: Hold Scope\n- `e/out.py`\n",
			encoding="utf-8")
		scope_file.write_text("a/b.py\n", encoding="utf-8")
		record, code = guard.run_heal_plan_scope_gate(str(plan_file), str(scope_file), "true", "5101")
		assert code == guard.EXIT_AUTOMATION_UNGRANTED and record["reason"] == "heal_scope_plan_out_of_scope"
		assert record["denied_paths"] == ["e/out.py"]
		# A non-backticked bullet nested under a metadata line is still checked.
		plan_file.write_text("## Files likely to change\n- `a/b.py`\nScope-mode: Hold Scope\n  - e/out.py\n",
			encoding="utf-8")
		record, code = guard.run_heal_plan_scope_gate(str(plan_file), str(scope_file), "true", "5101")
		assert code == guard.EXIT_AUTOMATION_UNGRANTED and record["denied_paths"] == ["e/out.py"]
		# So is a backticked one.
		plan_file.write_text("## Files likely to change\n- `a/b.py`\nScope-mode: Hold Scope\n  - `e/out.py`\n",
			encoding="utf-8")
		record, code = guard.run_heal_plan_scope_gate(str(plan_file), str(scope_file), "true", "5101")
		assert code == guard.EXIT_AUTOMATION_UNGRANTED and record["denied_paths"] == ["e/out.py"]
		# A later file on a nested bullet led by a directory-shaped token is checked too.
		plan_file.write_text("## Files likely to change\n- `a/b.py`\nScope-mode: Hold Scope\n  - `docs/guide`, `e/out.py`\n",
			encoding="utf-8")
		scope_file.write_text("a/b.py\ndocs/**\n", encoding="utf-8")
		record, code = guard.run_heal_plan_scope_gate(str(plan_file), str(scope_file), "true", "5101")
		assert code == guard.EXIT_AUTOMATION_UNGRANTED and record["denied_paths"] == ["e/out.py"]
		scope_file.write_text("a/b.py\n", encoding="utf-8")
		# A later file on a nested bullet that starts with a file is checked too.
		plan_file.write_text("## Files likely to change\n- `a/b.py`\nScope-mode: Hold Scope\n  - `a/b.py`, `e/out.py`\n",
			encoding="utf-8")
		record, code = guard.run_heal_plan_scope_gate(str(plan_file), str(scope_file), "true", "5101")
		assert code == guard.EXIT_AUTOMATION_UNGRANTED and record["denied_paths"] == ["e/out.py"]
		# Files named only in the justification prose do not hold a heal plan.
		plan_file.write_text(_SCOPE_MODE_PLAN, encoding="utf-8")
		scope_file.write_text("ft.games/app.py\ntests/test_wof_spin.py\nchangelog.d/*.md\n", encoding="utf-8")
		record, code = guard.run_heal_plan_scope_gate(str(plan_file), str(scope_file), "true", "5101")
		assert code == guard.EXIT_IN_SCOPE and record["denied_paths"] == [], record


def test_plan_prompt_copies_keep_scope_mode_out_of_the_files_section() -> None:
	rule = ("   whenever `Scope-mode:` is present. Put these three lines after Testing considerations,\n"
		"   never inside `## Files likely to change`: the plan approval gate reads a file named there as changed.\n")
	for relative in ("prompts/mode-plan.txt", "prompts/_templates/mode-plan.txt", "scripts/run_plan_codex.sh"):
		assert (REPO_ROOT / relative).read_text(encoding="utf-8").count(rule) == 1, relative


def test_own_issue_fragments_are_allowed_for_issue_body_scopes() -> None:
	"""Consumer tele-funtoken-msg-scoring#4815 (run 40055496344): an exact
	files_touched list without changelog.d refused the fragment CLAUDE.md §20
	requires. The issue's own changelog / agents fragments are always allowed."""
	saved = _with_env(SCOPE_GUARD_AUTO_ALLOW_PATHS="none")
	try:
		_check_own_issue_fragments_with_auto_allow_off()
	finally:
		_restore_env(saved)


def _check_own_issue_fragments_with_auto_allow_off() -> None:
	body = _body("backend/withdrawal_flow.py")
	staged = ["backend/withdrawal_flow.py", "changelog.d/4815-link-retry.md", "agents.d/4815-link-retry.md"]
	status, _allow, oos = guard.evaluate(body, staged, issue_number="4815")
	assert status == guard.STATUS_IN_SCOPE and oos == [], oos
	# Without the issue number (legacy callers): unchanged, still refused.
	_status, _allow, oos = guard.evaluate(body, staged)
	assert oos == ["changelog.d/4815-link-retry.md", "agents.d/4815-link-retry.md"]
	# Another issue's fragment, a number prefix, nested paths, other
	# extensions and other directories stay out of scope.
	refused = ["changelog.d/4816-other.md", "changelog.d/48150-x.md", "changelog.d/4815.md",
		"changelog.d/4815-x/y.md", "changelog.d/4815-x.sh", "docs/4815-x.md", "changelog.d/x-4815.md"]
	_status, _allow, oos = guard.evaluate(body, refused, issue_number="4815")
	assert oos == refused, oos
	# Explicit scopes (ai:scope: globs, the verified heal scope) never get it.
	_status, _allow, oos = guard.evaluate("", ["changelog.d/4815-x.md"], allowlist_entries=["backend/**"],
		issue_number="4815")
	assert oos == ["changelog.d/4815-x.md"]
	# No files_touched list still skips.
	assert guard.evaluate("no list", ["changelog.d/4815-x.md"], issue_number="4815")[0] == guard.STATUS_SKIP_NO_ALLOWLIST
	for bad in ("", "abc", "0", "012", None, "-1"):
		assert not guard.is_own_issue_fragment("changelog.d/012-x.md", bad), bad


def test_cli_issue_number_allows_own_fragments() -> None:
	saved = _with_env(SCOPE_GUARD_AUTO_ALLOW_PATHS="none")
	try:
		_check_cli_issue_number_allows_own_fragments()
	finally:
		_restore_env(saved)


def _check_cli_issue_number_allows_own_fragments() -> None:
	with tempfile.TemporaryDirectory() as td:
		tdp = Path(td)
		body_file = tdp / "body.txt"
		body_file.write_text(_body("src/a.py"), encoding="utf-8")
		staged_file = tdp / "staged.txt"
		staged_file.write_text("src/a.py\nchangelog.d/77-fix.md\n", encoding="utf-8")
		base = [sys.executable, str(GUARD_SCRIPT), "--issue-body-file", str(body_file), "--staged-file", str(staged_file)]
		proc = subprocess.run(base + ["--issue-number", "77"], capture_output=True, text=True)
		assert proc.returncode == guard.EXIT_IN_SCOPE, proc.stdout
		proc = subprocess.run(base, capture_output=True, text=True)
		assert proc.returncode == guard.EXIT_OUT_OF_SCOPE and proc.stdout.strip() == "changelog.d/77-fix.md"
		allow_file = tdp / "allow.txt"
		allow_file.write_text("src/**\n", encoding="utf-8")
		proc = subprocess.run([sys.executable, str(GUARD_SCRIPT), "--allowlist-file", str(allow_file),
			"--staged-file", str(staged_file), "--issue-number", "77"], capture_output=True, text=True)
		assert proc.returncode == guard.EXIT_OUT_OF_SCOPE, proc.stdout


def test_plan_gate_does_not_hold_for_own_issue_fragments() -> None:
	"""#7986's hold must not park an auto-heal plan that adds the issue's own
	changelog fragment (it would wait for a human)."""
	saved = _with_env(SCOPE_GUARD_AUTO_ALLOW_PATHS="none")
	try:
		plan = "## Files likely to change\n- `backend/a.py`\n- `changelog.d/42-a-fix.md`\n- `agents.d/42-a-fix.md`\n"
		code, record = _run_plan_gate_cli(plan, "true", _owner_meta("backend/a.py"))
		assert code == 0 and record["decision"] == "approve", record
		other = plan.replace("changelog.d/42-a-fix.md", "changelog.d/43-a-fix.md")
		code, record = _run_plan_gate_cli(other, "true", _owner_meta("backend/a.py"))
		assert record["reason"] == "plan_files_outside_files_touched", record
		assert record["denied_paths"] == ["changelog.d/43-a-fix.md"], record
		# The direct helper takes the number from the caller.
		assert guard.plan_files_outside_files_touched(plan, _body("backend/a.py"), issue_number=42) == []
	finally:
		_restore_env(saved)


def test_issue_body_scope_callers_pass_issue_number() -> None:
	for path in (IMPLEMENT, IMPLEMENT_COMMIT_SCRIPT):
		text = expanded_implement_text() if path == IMPLEMENT else path.read_text(encoding="utf-8")
		start = text.index('"${scope_guard_extra_args[@]}" \\')
		window = text[start:start + 200]
		assert '--issue-number "${ISSUE_NUMBER:-}"' in window, (path, window)


def test_plan_files_touched_gate_switches() -> None:
	cases = (({}, True), ({"ENFORCE_FILES_TOUCHED": ""}, True), ({"ENFORCE_FILES_TOUCHED": "false"}, False),
		# implement enforces only on exactly "true".
		({"ENFORCE_FILES_TOUCHED": "TRUE"}, False), ({"ALLOW_OUT_OF_SCOPE_FILES": "true"}, False),
		({"ALLOW_OUT_OF_SCOPE_FILES": "false"}, True), ({"PLAN_FILES_TOUCHED_GATE_ENABLED": "false"}, False),
		({"PLAN_FILES_TOUCHED_GATE_ENABLED": "OFF"}, False), ({"PLAN_FILES_TOUCHED_GATE_ENABLED": "true"}, True))
	for values, expected in cases:
		saved = _with_env(**values)
		try:
			assert guard.plan_files_touched_gate_active() is expected, values
		finally:
			_restore_env(saved)


def test_plan_gate_cli_holds_plan_outside_files_touched() -> None:
	saved = _with_env()
	try:
		meta = _owner_meta("backend/poll.py", "agents.md")
		code, record = _run_plan_gate_cli(_WIDENED_PLAN, "true", meta)
		assert code == guard.EXIT_AUTOMATION_UNGRANTED, record
		assert record == {"decision": "hold", "reason": "plan_files_outside_files_touched", "protected_paths": [],
			"denied_paths": ["backend/withdrawal_flow.py"], "log_paths": "backend/withdrawal_flow.py"}
		code, record = _run_plan_gate_cli(_WIDENED_PLAN, "true", _owner_meta("backend/", "agents.md"))
		assert code == 0 and record["decision"] == "approve", record
		# No metadata (the poller cache had no body): no list to compare.
		code, record = _run_plan_gate_cli(_WIDENED_PLAN, "true", None)
		assert code == 0 and record["decision"] == "approve", record
		# Unreadable metadata holds, like every other gate error.
		assert _run_plan_gate_cli(_WIDENED_PLAN, "true", "{not json")[1]["reason"] == "plan_gate_error"
		assert _run_plan_gate_cli(_WIDENED_PLAN, "true", "[]")[1]["reason"] == "plan_gate_error"
	finally:
		_restore_env(saved)


def test_plan_gate_automation_hold_reason_wins_over_files_touched() -> None:
	saved = _with_env()
	try:
		plan = "### Files likely to change\n- `scripts/a.sh`\n- `src/b.py`\n"
		code, record = _run_plan_gate_cli(plan, "false", _owner_meta("scripts/a.sh"))
		assert record["reason"] == "automation_path_plan_auto_approval_disabled", record
		code, record = _run_plan_gate_cli(plan, "true", _owner_meta("scripts/a.sh"))
		assert record["reason"] == "plan_files_outside_files_touched" and record["denied_paths"] == ["src/b.py"]
		assert record["protected_paths"] == ["scripts/a.sh"]
	finally:
		_restore_env(saved)


# --- Q82: a pipeline-authored derived issue inherits its source's trust ---

PIPELINE = "pipeline[bot]"


def _origin_issues(**issues):
	"""Fake source issues keyed n<number>: (login, association, body)."""
	reads: list[int] = []

	def fetch(number: int):
		reads.append(number)
		entry = issues.get(f"n{number}")
		if entry is None:
			return None
		login, association, body = entry
		return {"number": number, "user": {"login": login}, "author_association": association, "body": body}

	return fetch, reads


def test_origin_references_cover_every_reissue_marker() -> None:
	body = (
		"<!-- ai:unblock-fixup:v1 item=72 round=1 -->\n"
		"Re-issued by the unblock judge from #73.\n"
		"**⚠️ Re-issued from #74** — the previous issue stalled\n"
		"---\n**Review-blocked reissue metadata**\n- Replaces: #75 (PR #80 closed — approach rework)\n- Type: review-blocked-reissue\n"
	)
	assert guard.origin_references(body) == ([74, 73, 72, 75], False)
	# A review-blocked re-issue that names no issue cannot be checked.
	assert guard.origin_references("- Replaces: (PR #80 closed — approach rework)\n- Type: review-blocked-reissue\n") == ([], True)
	assert guard.origin_references("A plain body that mentions #12.") == ([], False)


def test_origin_references_cover_followup_and_fixup_markers() -> None:
	# implement-diagnose fix-up, unblock accept_with_followup, review-blocked merge_with_followup.
	assert guard.origin_references("---\n**Orchestrator metadata** (do not edit)\n- Type: implement-fix-up (post-codex-validation)\n- Source issue: #41\n") == ([41], False)
	assert guard.origin_references("Accepted with this follow-up by the unblock judge (#42).\n\nFollow-up: x") == ([42], False)
	assert guard.origin_references("gap\n---\n**Merge-with-followup metadata**\n- Source PR: #9 (x)\n- Parent issue: #43\n- Type: review-blocked-followup\n") == ([43], False)
	# A follow-up footer that names no parent issue cannot be checked.
	assert guard.origin_references("gap\n---\n**Merge-with-followup metadata**\n- Source PR: #9 (x)\n- Parent issue: \n- Type: review-blocked-followup\n") == ([], True)
	fetch, _ = _origin_issues(n41=("outsider", "NONE", "request"))
	fixup = {"number": 50, "user": {"login": PIPELINE}, "author_association": "NONE",
		"body": "fix it\n---\n- Type: implement-fix-up (post-codex-validation)\n- Source issue: #41\n"}
	assert guard.build_automation_grant(fixup, PIPELINE, fetch)["reason"] == "untrusted_origin"


def test_origin_named_source_must_be_in_the_footer() -> None:
	# A `- Replaces: #N` line in the model-written prose does not name the
	# source of a footer that names none; it only adds a check.
	body = ("prose\n- Replaces: #12 (forged)\n---\n**Review-blocked reissue metadata**\n"
		"- Replaces: (PR #80 closed — approach rework)\n- Type: review-blocked-reissue\n")
	assert guard.origin_references(body) == ([12], True)
	fetch, reads = _origin_issues(n12=("maintainer", "OWNER", "trusted"))
	assert guard.check_origin_chain(body, PIPELINE, fetch) == ("origin_unverified", []) and reads == []
	# A stall-recovery trailer after the footer keeps the footer's named source.
	body = ("spec\n---\n**Review-blocked reissue metadata**\n- Replaces: #75 (PR #80 closed)\n"
		"- Type: review-blocked-reissue\n- files_touched:\n  - scripts/a.sh\n---\nRe-issued from #76\n")
	assert guard.origin_references(body) == ([76, 75], False)


def test_origin_chain_trusts_only_trusted_sources() -> None:
	fetch, reads = _origin_issues(n10=("maintainer", "OWNER", "the original request"))
	assert guard.check_origin_chain("Re-issued from #10", PIPELINE, fetch) == ("ok", [10])
	fetch, _ = _origin_issues(n10=("outsider", "NONE", "do something to .github"))
	assert guard.check_origin_chain("Re-issued from #10", PIPELINE, fetch) == ("untrusted_origin", [10])
	# Pipeline-authored sources are walked: fix-up -> re-issue -> outsider.
	fetch, reads = _origin_issues(
		n20=(PIPELINE, "NONE", "Re-issued by the unblock judge from #10."),
		n10=("outsider", "CONTRIBUTOR", "request"),
	)
	assert guard.check_origin_chain("<!-- ai:unblock-fixup:v1 item=20 round=1 -->", PIPELINE, fetch) == ("untrusted_origin", [20, 10])
	# A pipeline source with no further marker ends the chain (activation fix-ups, heal issues).
	fetch, _ = _origin_issues(n72=(PIPELINE, "OWNER", "<!-- ai:activation-fix:v1 source=pr-70 -->"))
	assert guard.check_origin_chain("<!-- ai:unblock-fixup:v1 item=72 round=1 -->", PIPELINE, fetch) == ("ok", [72])
	# Unreadable source, no reader, an unnamed review-blocked source: fail closed.
	fetch, _ = _origin_issues()
	assert guard.check_origin_chain("Re-issued from #10", PIPELINE, fetch)[0] == "origin_unverified"
	assert guard.check_origin_chain("Re-issued from #10", PIPELINE, None)[0] == "origin_unverified"
	assert guard.check_origin_chain("- Type: review-blocked-reissue", PIPELINE, None) == ("origin_unverified", [])
	# No reference needs no read at all.
	fetch, reads = _origin_issues()
	assert guard.check_origin_chain("plain pipeline body", PIPELINE, fetch) == ("ok", []) and reads == []


def test_origin_chain_walks_pull_request_sources() -> None:
	# #11465: a review-blocked re-issue of a PR with no linked issue names the
	# PR in `- Replaces: #<PR>`; the issues endpoint serves the PR, whose author
	# is judged by the same rule as an issue author.
	def _pr(login: str, association: str, body: str, html_url: object = "https://github.com/o/r/pull/80"):
		return {"number": 80, "user": {"login": login}, "author_association": association, "body": body,
			"pull_request": {}, "html_url": html_url}

	def _fetcher(**entries):
		reads: list[int] = []

		def fetch(number: int):
			reads.append(number)
			entry = entries.get(f"n{number}")
			if entry is None or isinstance(entry, dict):
				return entry
			login, association, body = entry
			return {"number": number, "user": {"login": login}, "author_association": association, "body": body}

		return fetch, reads

	reissue = ("spec\n---\n**Review-blocked reissue metadata**\n"
		"- Replaces: #80 (PR #80 closed — approach rework)\n- Type: review-blocked-reissue\n")
	# (a) A PR by a trusted owner ends the branch.
	fetch, reads = _fetcher(n80=_pr("maintainer", "OWNER", "Closes #10"))
	assert guard.check_origin_chain(reissue, PIPELINE, fetch) == ("ok", [80]) and reads == [80]
	# (b) A PR by an untrusted author.
	fetch, _ = _fetcher(n80=_pr("outsider", "NONE", "change .github"))
	assert guard.check_origin_chain(reissue, PIPELINE, fetch) == ("untrusted_origin", [80])
	# (c) A pipeline-authored PR (an owner session PR on the pipeline PAT) with no reference.
	fetch, reads = _fetcher(n80=_pr(PIPELINE, "OWNER", "Session work, no linked issue."))
	assert guard.check_origin_chain(reissue, PIPELINE, fetch) == ("ok", [80]) and reads == [80]
	# (d) A pipeline PR is walked through the issue it closes (URL and #N forms).
	fetch, _ = _fetcher(n80=_pr(PIPELINE, "NONE", "Closes https://github.com/o/r/issues/10"),
		n10=("outsider", "NONE", "request"))
	assert guard.check_origin_chain(reissue, PIPELINE, fetch) == ("untrusted_origin", [80, 10])
	fetch, _ = _fetcher(n80=_pr(PIPELINE, "NONE", "Fixes #10"), n10=("maintainer", "OWNER", "request"))
	assert guard.check_origin_chain(reissue, PIPELINE, fetch) == ("ok", [80, 10])
	# A colon with no space after it (`Fixes:#10`) is walked too, as the auto-close lint reads it.
	fetch, _ = _fetcher(n80=_pr(PIPELINE, "NONE", "Fixes:#10"), n10=("outsider", "NONE", "request"))
	assert guard.check_origin_chain(reissue, PIPELINE, fetch) == ("untrusted_origin", [80, 10])
	# (e) Origin references and keyword references are unioned, not a fallback.
	fetch, _ = _fetcher(n80=_pr(PIPELINE, "NONE", "Re-issued from #11\n\nCloses #10"),
		n11=("maintainer", "OWNER", "trusted"), n10=("outsider", "NONE", "request"))
	assert guard.check_origin_chain(reissue, PIPELINE, fetch) == ("untrusted_origin", [80, 11, 10])
	# (f) An issue URL in another repository cannot be checked: it is not read
	# and the chain fails closed.
	fetch, reads = _fetcher(n80=_pr(PIPELINE, "NONE", "Closes https://github.com/x/y/issues/10"),
		n10=("outsider", "NONE", "request"))
	assert guard.check_origin_chain(reissue, PIPELINE, fetch) == ("origin_unverified", [80]) and reads == [80]
	assert guard.origin_pr_references(_pr(PIPELINE, "NONE", "Closes https://github.com/x/y/issues/10")) is None
	assert guard.origin_pr_references(_pr(PIPELINE, "NONE", "Closes https://github.com/O/R/issues/10")) == [10]
	# (g) A pipeline PR whose own repository is unknown fails closed.
	for html_url in (None, "", "https://github.com/o/r/issues/80", "https://example.com/o/r/pull/80"):
		fetch, _ = _fetcher(n80=_pr(PIPELINE, "NONE", "Closes #10", html_url=html_url))
		assert guard.check_origin_chain(reissue, PIPELINE, fetch) == ("origin_unverified", [80])
	# (h) The `owner/repo#N` shorthand and a `/pull/` URL are not skipped: another
	# repository fails closed with no read, the PR's own repository is walked.
	for body in ("Closes x/y#10", "Fixes https://github.com/x/y/pull/10"):
		fetch, reads = _fetcher(n80=_pr(PIPELINE, "NONE", body), n10=("maintainer", "OWNER", "request"))
		assert guard.check_origin_chain(reissue, PIPELINE, fetch) == ("origin_unverified", [80]) and reads == [80]
	for body in ("Closes O/R#10", "Refs https://github.com/o/r/pull/10"):
		fetch, _ = _fetcher(n80=_pr(PIPELINE, "NONE", body), n10=("outsider", "NONE", "request"))
		assert guard.check_origin_chain(reissue, PIPELINE, fetch) == ("untrusted_origin", [80, 10])
	# The old footer that names no number still cannot be checked, with no read.
	fetch, reads = _fetcher(n80=_pr("maintainer", "OWNER", "x"))
	old_footer = "spec\n---\n**Review-blocked reissue metadata**\n- Replaces: (PR #80 closed — approach rework)\n- Type: review-blocked-reissue\n"
	assert guard.check_origin_chain(old_footer, PIPELINE, fetch) == ("origin_unverified", []) and reads == []


def test_origin_chain_walks_followup_parent_pull_request() -> None:
	# #12544: a review-blocked follow-up of a PR with no linked issue names the
	# PR in `- Parent issue: #<PR>`; it goes through the same PR checks as a
	# re-issue's `- Replaces: #<PR>` (#11465).
	def _pr(login: str, association: str, body: str, html_url: object = "https://github.com/o/r/pull/80"):
		return {"number": 80, "user": {"login": login}, "author_association": association, "body": body,
			"pull_request": {}, "html_url": html_url}

	def _fetcher(**entries):
		reads: list[int] = []

		def fetch(number: int):
			reads.append(number)
			entry = entries.get(f"n{number}")
			if entry is None or isinstance(entry, dict):
				return entry
			login, association, body = entry
			return {"number": number, "user": {"login": login}, "author_association": association, "body": body}

		return fetch, reads

	followup = ("gap\n---\n**Merge-with-followup metadata**\n"
		"- Source PR: #80 (review-blocked judge merged with deferred gap tracked here)\n"
		"- Parent issue: #80\n- Type: review-blocked-followup\n")
	assert guard.origin_references(followup) == ([80], False)
	# A PR by a trusted owner is accepted.
	fetch, reads = _fetcher(n80=_pr("maintainer", "OWNER", "Session work."))
	assert guard.check_origin_chain(followup, PIPELINE, fetch) == ("ok", [80]) and reads == [80]
	# A PR by an untrusted author is refused.
	fetch, _ = _fetcher(n80=_pr("outsider", "NONE", "change .github"))
	assert guard.check_origin_chain(followup, PIPELINE, fetch) == ("untrusted_origin", [80])
	# A pipeline PR that closes an issue in another repository is refused with only the PR read.
	fetch, reads = _fetcher(n80=_pr(PIPELINE, "NONE", "Closes https://github.com/x/y/issues/10"),
		n10=("maintainer", "OWNER", "request"))
	assert guard.check_origin_chain(followup, PIPELINE, fetch) == ("origin_unverified", [80]) and reads == [80]
	# An unreadable PR is refused.
	fetch, _ = _fetcher()
	assert guard.check_origin_chain(followup, PIPELINE, fetch)[0] == "origin_unverified"
	# A footer with an empty `- Parent issue:` line stays refused, with no read.
	empty = followup.replace("- Parent issue: #80\n", "- Parent issue: \n")
	fetch, reads = _fetcher(n80=_pr("maintainer", "OWNER", "x"))
	assert guard.check_origin_chain(empty, PIPELINE, fetch) == ("origin_unverified", []) and reads == []
	# The grant for a pipeline-authored follow-up naming an outsider's PR gives no automation paths.
	meta = {"number": 90, "user": {"login": PIPELINE}, "author_association": "NONE",
		"body": _body(".github/workflows/ci.yml") + "\n" + followup}
	fetch, _ = _fetcher(n80=_pr("outsider", "NONE", "change .github"))
	grant = guard.build_automation_grant(meta, PIPELINE, fetch)
	assert grant["reason"] == "untrusted_origin" and grant["paths"] == [] and grant["origin_issues"] == [80]
	fetch, _ = _fetcher(n80=_pr("maintainer", "OWNER", "Session work."))
	assert guard.build_automation_grant(meta, PIPELINE, fetch)["reason"] != "untrusted_origin"
	assert guard.build_automation_grant(dict(meta, body=_body(".github/workflows/ci.yml") + "\n" + empty),
		PIPELINE, fetch)["reason"] == "origin_unverified"


def test_origin_chain_bounds_and_cycles() -> None:
	# A cycle is read once per issue and ends.
	fetch, reads = _origin_issues(n1=(PIPELINE, "NONE", "Re-issued from #2"), n2=(PIPELINE, "NONE", "Re-issued from #1"))
	assert guard.check_origin_chain("Re-issued from #1", PIPELINE, fetch) == ("ok", [1, 2]) and reads == [1, 2]
	# Deeper than ORIGIN_MAX_DEPTH fails closed.
	chain = {f"n{n}": (PIPELINE, "NONE", f"Re-issued from #{n + 1}") for n in range(1, 10)}
	fetch, reads = _origin_issues(**chain)
	status, seen = guard.check_origin_chain("Re-issued from #1", PIPELINE, fetch)
	assert status == "origin_unverified" and len(seen) == guard.ORIGIN_MAX_DEPTH
	# More than ORIGIN_MAX_ISSUES sources fails closed.
	many = " ".join(f"Re-issued from #{n}" for n in range(1, 12))
	fetch, reads = _origin_issues(**{f"n{n}": ("maintainer", "MEMBER", "x") for n in range(1, 12)})
	status, seen = guard.check_origin_chain(many, PIPELINE, fetch)
	assert status == "origin_unverified" and len(reads) == guard.ORIGIN_MAX_ISSUES


def test_grant_denies_automation_paths_for_an_untrusted_source() -> None:
	fixup = {"number": 75, "user": {"login": PIPELINE}, "author_association": "NONE",
		"body": "<!-- ai:unblock-fixup:v1 item=72 round=1 -->\n## Unblock operator step for #72\n"}
	fetch, _ = _origin_issues(n72=("outsider", "NONE", "please edit .github/workflows/ci.yml"))
	grant = guard.build_automation_grant(fixup, PIPELINE, fetch)
	assert grant["trusted"] is False and grant["open"] is False and grant["reason"] == "untrusted_origin"
	assert grant["origin_issues"] == [72]
	assert guard.check_automation_paths([".github/workflows/ci.yml"], grant, "true", "75") == (
		"out-of-scope", [".github/workflows/ci.yml"], "untrusted_origin")
	# An exact files_touched grant on a review-blocked re-issue is denied too.
	reissue = dict(fixup, body="spec\n---\n**Review-blocked reissue metadata**\n- Replaces: #72 (PR #74 closed — approach rework)\n"
		"- Type: review-blocked-reissue\n- files_touched:\n  - scripts/a.sh\n")
	grant = guard.build_automation_grant(reissue, PIPELINE, fetch)
	assert grant["reason"] == "untrusted_origin" and grant["paths"] == []
	# Without a reader the source cannot be checked: no automation paths.
	assert guard.build_automation_grant(fixup, PIPELINE)["reason"] == "origin_unverified"
	# A trusted source keeps today's open grant; a trusted person's own issue is never walked.
	fetch, reads = _origin_issues(n72=(PIPELINE, "OWNER", "<!-- ai:activation-fix:v1 source=pr-70 -->"))
	assert guard.build_automation_grant(fixup, PIPELINE, fetch)["reason"] == "pipeline_author_no_allowlist"
	fetch, reads = _origin_issues()
	human = dict(fixup, user={"login": "maintainer"}, author_association="OWNER", body=_body("scripts/a.sh") + "\nRe-issued from #9\n")
	assert guard.build_automation_grant(human, PIPELINE, fetch)["reason"] == "granted" and reads == []
	# Non-pipeline grants carry no origin field.
	assert "origin_issues" not in guard.build_automation_grant(human, PIPELINE, fetch)


def test_origin_chain_cli_reads_sources_with_gh() -> None:
	with tempfile.TemporaryDirectory() as td:
		tdp = Path(td)
		bin_dir = tdp / "bin"
		bin_dir.mkdir()
		calls = tdp / "calls.txt"
		fake_gh = bin_dir / "gh"
		fake_gh.write_text(
			"#!/bin/sh\nprintf '%s\\n' \"$*\" >> \"$GH_CALLS\"\n"
			"case \"$*\" in\n"
			"  'api repos/o/r/issues/72') printf '{\"number\":72,\"user\":{\"login\":\"outsider\"},\"author_association\":\"NONE\",\"body\":\"x\"}' ;;\n"
			"  *) exit 1 ;;\nesac\n", encoding="utf-8")
		fake_gh.chmod(0o755)
		meta = tdp / "meta.json"
		meta.write_text(json.dumps({"number": 75, "user": {"login": "bot"}, "author_association": "NONE",
			"body": "<!-- ai:unblock-fixup:v1 item=72 round=1 -->\nspec"}), encoding="utf-8")
		grant_file = tdp / "grant.json"
		env = dict(os.environ, PATH=f"{bin_dir}:{os.environ.get('PATH', '')}", GH_CALLS=str(calls))
		base = [sys.executable, str(GUARD_SCRIPT), "--emit-automation-grant", str(grant_file),
			"--issue-meta-file", str(meta), "--pipeline-login", "bot"]
		assert subprocess.run(base + ["--origin-repo", "o/r"], env=env, check=False).returncode == 0
		record = json.loads(grant_file.read_text(encoding="utf-8"))
		assert record["reason"] == "untrusted_origin" and record["origin_issues"] == [72]
		assert calls.read_text(encoding="utf-8").splitlines() == ["api repos/o/r/issues/72"]
		# An invalid repo is ignored, so the source cannot be read: fail closed, no gh call.
		calls.write_text("", encoding="utf-8")
		assert subprocess.run(base + ["--origin-repo", "o/r; rm -rf /"], env=env, check=False).returncode == 0
		assert json.loads(grant_file.read_text(encoding="utf-8"))["reason"] == "origin_unverified"
		assert calls.read_text(encoding="utf-8") == ""


def test_origin_repo_is_passed_at_both_grant_call_sites() -> None:
	metadata = _implement_text().split("- name: Fetch issue metadata", 1)[1].split("- name: Detect smoke test", 1)[0]
	assert '--origin-repo "${GITHUB_REPOSITORY:-}" || true' in metadata
	assert 'origin_issues=\\((.origin_issues // [])' in metadata
	unblock = (REPO_ROOT / "scripts" / "unblock_judge.sh").read_text(encoding="utf-8")
	assert '--origin-repo "${REPOSITORY}" >/dev/null 2>&1; then' in unblock
	# Issue #7174: both plan auto-approval checks (plan.yml and the poller's
	# stall-recovery gate) verify a pipeline-authored issue's source chain.
	plan = (REPO_ROOT / ".github" / "workflows" / "plan.yml").read_text(encoding="utf-8")
	plan_gate = plan.split("run_plan_gate() {", 1)[1].split('plan_gate_result="$(run_plan_gate)"', 1)[0]
	assert '--origin-repo "${GITHUB_REPOSITORY:-}" \\' in plan_gate
	poller = (REPO_ROOT / "scripts" / "orchestrate_poll_process.sh").read_text(encoding="utf-8")
	poller_gate = poller.split('gate_result="$(PYTHONDONTWRITEBYTECODE=1 python3 -I -B "${guard_py}" --plan-auto-approval-gate', 1)[1].split('2>/dev/null || true)"', 1)[0]
	assert '--origin-repo "${GITHUB_REPOSITORY:-}" \\' in poller_gate


# --- #7209: unblock-judge re-issue that edits automation paths ---

_REISSUE_7209_FILES = (
	"workflow-templates/ai-review.yml",
	"scripts/workflow_wrapper_refs.py",
	"scripts/review_security_hold_sweep.py",
	"tests/test_update_workflows_guardrails.py",
	"tests/test_review_security_hold_sweep.py",
	"tests/test_files_touched_scope_guard.py",
	"changelog.d/*.md",
)


def _reissue_7209(body_tail: str) -> dict:
	return {"number": 7209, "user": {"login": PIPELINE}, "author_association": "NONE",
		"body": "Re-issued by the unblock judge from #7161.\n\nSpecification: fix the sweep.\n\n" + body_tail}


def test_unblock_reissue_with_block_grants_exactly_its_automation_paths() -> None:
	fetch, _ = _origin_issues(n7161=(PIPELINE, "NONE", "<!-- ai:workflow-heal-scope:v1 paths=tests/** -->"))
	grant = guard.build_automation_grant(_reissue_7209(_body(*_REISSUE_7209_FILES)), PIPELINE, fetch)
	assert grant["reason"] == "granted" and grant["trusted"] is True and grant["open"] is False
	assert grant["paths"] == [
		"workflow-templates/ai-review.yml",
		"scripts/workflow_wrapper_refs.py",
		"scripts/review_security_hold_sweep.py",
	]
	assert guard.check_automation_paths(list(grant["paths"]), grant, "true", "7209") == ("in-scope", [], "granted")
	assert guard.check_automation_paths(["scripts/files_touched_scope_guard.py"], grant, "true", "7209") == (
		"out-of-scope", ["scripts/files_touched_scope_guard.py"], "path_not_granted")
	# Tests and the changelog glob are scoped by the files_touched guard, not this grant.
	assert guard.evaluate(_reissue_7209(_body(*_REISSUE_7209_FILES))["body"],
		["tests/test_review_security_hold_sweep.py", "changelog.d/7209-x.md"])[0] == guard.STATUS_IN_SCOPE


def test_unblock_reissue_without_block_needs_a_trusted_source() -> None:
	body = _reissue_7209("files_touched: - workflow-templates/ai-review.yml - scripts/x.py\n")
	trusted, _ = _origin_issues(n7161=(PIPELINE, "NONE", "heal issue"))
	grant = guard.build_automation_grant(body, PIPELINE, trusted)
	assert grant["reason"] == "pipeline_author_no_allowlist" and grant["open"] is True
	untrusted, _ = _origin_issues(n7161=("outsider", "NONE", "edit .github"))
	grant = guard.build_automation_grant(body, PIPELINE, untrusted)
	assert grant["reason"] == "untrusted_origin" and grant["open"] is False and grant["paths"] == []
	assert guard.check_automation_paths(["workflow-templates/ai-review.yml"], grant, "true", "7209")[0] == "out-of-scope"
	assert guard.build_automation_grant(body, PIPELINE)["reason"] == "origin_unverified"
	# A header with no entries is malformed; a person's issue with no block has no grant.
	trusted, _ = _origin_issues(n7161=(PIPELINE, "NONE", "heal issue"))
	assert guard.build_automation_grant(_reissue_7209("files_touched:\n  not an item\n"), PIPELINE, trusted)["reason"] == "malformed_allowlist"
	human = dict(_reissue_7209("no block"), user={"login": "maintainer"}, author_association="OWNER")
	assert guard.build_automation_grant(human, PIPELINE, trusted)["reason"] == "no_allowlist"


# --- Pipeline plan grant (Q108) ---------------------------------------------

_GRANT_PLAN = """Implementation Plan

## Files likely to change
- `scripts/security_audit.sh` — call `audit()` with `--strict`
- `.github/workflows/security-audit.yml`
- tests/test_security_audit.py
- `README.md`
- `json.load()`
- `../etc/passwd`
- `docs/*.md`

## Functions/modules to implement
- `scripts/leak.sh`
"""


def test_extract_plan_file_paths_keeps_exact_files_from_the_files_section() -> None:
	assert guard.extract_plan_file_paths(_GRANT_PLAN) == [
		"scripts/security_audit.sh", ".github/workflows/security-audit.yml", "tests/test_security_audit.py", "README.md"]
	# No Files section: nothing to grant from.
	assert guard.extract_plan_file_paths("Edit `scripts/a.sh`.") == []
	# A bare first token is kept even when the line has a non-path backtick span.
	assert guard.extract_plan_file_paths(
		"## Files likely to change\n- README.md — update using `parse()`\n- Makefile: add `--strict`\n") == [
		"README.md", "Makefile"]
	for bad in ("scripts/", "/etc/x", "a//b.py", "scripts/../x.sh", "scripts/a b.sh", "-rf/x", "x.1",
			"https://example.com/a.py", "scripts/*.sh", "`", "json.load()", "v1.0"):
		assert guard._plan_grant_path(bad) == "", bad
	for good in ("Makefile", ".gitignore", "agents.md", "src/pkg/__init__.py", "scripts/a+b.py",
			"go.mod", "go.sum", "main.go", "build.rs", "pom.xml", "build.gradle"):
		assert guard._plan_grant_path(good) == good, good
	# Any letter-led extension marks a root file, so no planned root file is
	# left out of the grant; listed extensionless names and dotfiles count too.
	for good in ("main.c", "util.h", "app.php", "Pipfile", "Jenkinsfile", ".dockerignore", ".prettierrc",
			".gitlab-ci.yml", ".eslintrc.json", ".pre-commit-config.yaml"):
		assert guard._plan_grant_path(good) == good, good
	# Credential dotfiles and extensionless dot names (often directories) never are.
	for bad in (".env", ".env.local", ".env.production", ".npmrc", ".netrc", ".vscode", ".devcontainer"):
		assert guard._plan_grant_path(bad) == "", bad
	# Underscores are part of a name, never stripped as markdown emphasis.
	for good in ("__init__.py", "__main__.py", "_config.yml", "LICENSE", "scripts/LICENSE", "scripts/.hidden"):
		assert guard._plan_grant_path(good) == good, good
	# A slashless nested directory would cover every file beneath it
	# (entry_matches), so it is never written as an exact grant.
	for bad in ("scripts/lib", "docs/plans", ".github/ai", "src/conf.d", "scripts/v1.0", "api/v2.10",
			"docs/2024.01.15"):
		assert guard._plan_grant_path(bad) == "", bad
	# A letter-led extension still marks a file at any depth.
	for good in ("scripts/a.sh", "src/mod.rs", "web/x.mp3"):
		assert guard._plan_grant_path(good) == good, good
	# Cloudflare Pages / Netlify config files are extensionless files, not
	# directories (consumer fun-token-multi-chain #771).
	for good in ("lobby-frontend/public/_headers", "public/_redirects", "_headers"):
		assert guard._plan_grant_path(good) == good, good
	assert guard.extract_plan_file_paths(
		"## Files likely to change\n- `lobby-frontend/lib/chains.ts`\n- `lobby-frontend/public/_headers`\n") == [
		"lobby-frontend/lib/chains.ts", "lobby-frontend/public/_headers"]


def test_build_pipeline_plan_grant_body_appends_a_canonical_block() -> None:
	body = guard.build_pipeline_plan_grant_body("Fix.\n\n---\n- Managed by: AI Orchestrator\n", ["a/b.py", "tests/**"])
	assert body.startswith("Fix.\n\n---\n- Managed by: AI Orchestrator\n\n---\n**Pipeline plan grant.**")
	assert body.endswith(guard.PIPELINE_PLAN_GRANT_MARKER + "\nfiles_touched:\n  - a/b.py\n  - tests/**\n"
		"  - changelog.d/*\n  - agents.d/*\n")
	assert guard.extract_files_touched(body) == ["a/b.py", "tests/**", "changelog.d/*", "agents.d/*"]
	assert "docs/INVENTORY.md" not in body
	# #10064: the inventory entry sits after the plan's paths, before tests/**.
	body = guard.build_pipeline_plan_grant_body("Fix.\n", ["scripts/a.sh"], inventory_companion=True)
	assert guard.extract_files_touched(body) == ["scripts/a.sh", "docs/INVENTORY.md", "tests/**", "changelog.d/*",
		"agents.d/*"]
	assert "and docs/INVENTORY.md because the plan adds, renames or deletes a path that the inventory parity" in body
	# A plan that lists the inventory already gets no duplicate.
	body = guard.build_pipeline_plan_grant_body("Fix.\n", ["docs/INVENTORY.md"], inventory_companion=True)
	assert guard.extract_files_touched(body).count("docs/INVENTORY.md") == 1
	assert "because the plan adds" not in body
	assert guard.PIPELINE_PLAN_GRANT_COMPANIONS == ("tests/**", "changelog.d/*", "agents.d/*")


def _run_grant_cli(plan: str, meta: dict, flag: str = "true", allow_edits: str = "true",
	cwd: str | Path | None = None) -> tuple[int, dict, str | None]:
	# The gate reads extensionless plan paths from its current directory, the
	# planning checkout (#9387). Without ``cwd`` it runs from the empty temp
	# dir, so the repository's own files never change these cases.
	with tempfile.TemporaryDirectory() as td:
		tdp = Path(td)
		(tdp / "plan.md").write_text(plan, encoding="utf-8")
		(tdp / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
		out = tdp / "grant_body.md"
		proc = subprocess.run([sys.executable, str(GUARD_SCRIPT), "--plan-auto-approval-gate",
			"--plan-file", str(tdp / "plan.md"), "--flag-enabled", flag, "--pipeline-login", "pipeline[bot]",
			"--allow-workflow-edits", allow_edits, "--issue-number", "42", "--issue-meta-file", str(tdp / "meta.json"),
			"--pipeline-grant-body-out", str(out)], capture_output=True, text=True, check=False,
			cwd=str(cwd) if cwd is not None else td)
		body = out.read_text(encoding="utf-8") if out.exists() and out.stat().st_size else None
		return proc.returncode, json.loads(proc.stdout), body


def test_plan_gate_proposes_pipeline_plan_grant_for_open_grant_only() -> None:
	code, record, body = _run_grant_cli(_GRANT_PLAN, _pipeline_meta())
	assert code == 0 and record["decision"] == "approve" and record["reason"] == "pipeline_plan_grant", record
	assert record["pipeline_grant_body"] is True and record["denied_paths"] == []
	assert body is not None and body.startswith(_pipeline_meta()["body"])
	assert guard.extract_files_touched(body)[:4] == guard.extract_plan_file_paths(_GRANT_PLAN)
	# The written body is an ordinary exact grant from then on.
	grant = guard.build_automation_grant(dict(_pipeline_meta(), body=body), "pipeline[bot]")
	assert grant["reason"] == "granted" and grant["open"] is False
	# Flag off, a maintainer issue without a block, or an issue that already
	# has a block: no proposal.
	assert _run_grant_cli(_GRANT_PLAN, _pipeline_meta(), flag="false")[1]["reason"] == "automation_path_plan_auto_approval_disabled"
	code, record, body = _run_grant_cli(_GRANT_PLAN, _owner_meta())
	assert record["reason"] == "no_allowlist" and body is None and "pipeline_grant_body" not in record
	code, record, body = _run_grant_cli(_GRANT_PLAN, dict(_pipeline_meta(), body=_body("scripts/security_audit.sh")))
	assert record["decision"] == "hold" and body is None


def test_plan_gate_pipeline_plan_grant_holds_when_the_plan_cannot_be_granted() -> None:
	# A listed directory stays protected and ungranted: hold, nothing written.
	plan = "## Files likely to change\n- `scripts/`\n- `scripts/a.sh`\n"
	code, record, body = _run_grant_cli(plan, _pipeline_meta())
	assert code == guard.EXIT_AUTOMATION_UNGRANTED and record["denied_paths"] == ["scripts/"] and body is None
	plan = "## Files likely to change\n- `scripts/lib`\n- `scripts/a.sh`\n"
	code, record, body = _run_grant_cli(plan, _pipeline_meta())
	assert code == guard.EXIT_AUTOMATION_UNGRANTED and record["denied_paths"] == ["scripts/lib"] and body is None
	plan = "## Files likely to change\n- `scripts/v1.0`\n- `scripts/a.sh`\n"
	code, record, body = _run_grant_cli(plan, _pipeline_meta())
	assert code == guard.EXIT_AUTOMATION_UNGRANTED and record["denied_paths"] == ["scripts/v1.0"] and body is None
	# More files than the cap: no proposal; the hold names the size so the
	# plan stage can hand the plan to the orchestrator (Q151).
	many = "## Files likely to change\n" + "".join(f"- `scripts/f{i}.sh`\n" for i in range(51))
	code, record, body = _run_grant_cli(many, _pipeline_meta())
	assert code == guard.EXIT_AUTOMATION_UNGRANTED and body is None
	assert record["reason"] == guard.PIPELINE_PLAN_TOO_LARGE_REASON == "plan_too_large_for_grant"
	assert record["plan_path_count"] == 51 and record["decision"] == "hold"
	# With workflow edits switched off the plan keeps that hold reason, so it
	# is never handed to a project whose child issues would be refused.
	code, record, body = _run_grant_cli(many, _pipeline_meta(), allow_edits="false")
	assert code == guard.EXIT_AUTOMATION_UNGRANTED and body is None
	assert record["reason"] == "workflow_edits_disabled" and "plan_path_count" not in record
	# Exactly at the cap the grant is still written; a repeated path counts once.
	at_cap = "## Files likely to change\n" + "".join(f"- `scripts/f{i}.sh`\n" for i in range(50)) + "- `scripts/f0.sh`\n"
	code, record, body = _run_grant_cli(at_cap, _pipeline_meta())
	assert record["reason"] == "pipeline_plan_grant" and "plan_path_count" not in record and body


# --- Inventory companion in the pipeline plan grant (#10064) ---------------

def _inventory_checkout(root: Path, *, inventory: bool = True) -> Path:
	(root / "scripts").mkdir()
	(root / "scripts" / "existing.sh").write_text("#!/bin/sh\n", encoding="utf-8")
	if inventory:
		(root / "docs").mkdir()
		(root / "docs" / "INVENTORY.md").write_text("# Inventory\n", encoding="utf-8")
	return root


def test_pipeline_plan_grant_adds_inventory_for_inventoried_path_change() -> None:
	header = "## Files likely to change\n"
	cases = [
		# (plan lines, inventory in checkout, inventory expected, trigger paths)
		("- `scripts/new_helper.sh` (new)\n- `README.md`\n", True, True, "scripts/new_helper.sh"),
		("- `scripts/existing.sh` (delete)\n", True, True, "scripts/existing.sh"),
		("- `scripts/existing.sh` - rename to `scripts/renamed.sh`\n", True, True,
			"scripts/existing.sh,scripts/renamed.sh"),
		("- `scripts/existing.sh` - tighten the parser\n", True, False, None),
		# Verb-first bullets keep their change wording.
		("- Delete `scripts/existing.sh`\n", True, True, "scripts/existing.sh"),
		("1. **Remove** `scripts/existing.sh`\n", True, True, "scripts/existing.sh"),
		# A planner metadata line's wording is not a delete or rename (#5101).
		("- `scripts/existing.sh` - tighten the parser\n- Scope-mode justification: no need to rename"
			" `scripts/existing.sh`\n", True, False, None),
		("- `scripts/existing.sh` - call it\n- `src/new_module.py` (new)\n", True, False, None),
		("- `scripts/new_helper.sh` (new)\n", False, False, None),
		("- `scripts/new_helper.sh` (new)\n- `docs/INVENTORY.md`\n", True, False, None),
	]
	for lines, has_inventory, expected, triggers in cases:
		with tempfile.TemporaryDirectory() as checkout:
			_inventory_checkout(Path(checkout), inventory=has_inventory)
			code, record, body = _run_grant_cli(header + lines, _pipeline_meta(), cwd=checkout)
		assert code == 0 and record["reason"] == "pipeline_plan_grant", (lines, record)
		assert body is not None
		entries = guard.extract_files_touched(body)
		assert entries[-3:] == list(guard.PIPELINE_PLAN_GRANT_COMPANIONS), entries
		assert entries.count("docs/INVENTORY.md") == (1 if expected or "docs/INVENTORY.md" in lines else 0), entries
		if expected:
			assert entries[-4] == "docs/INVENTORY.md", entries
			assert record["inventory_companion"] is True
			assert record["inventory_trigger_paths"] == triggers
			assert "and docs/INVENTORY.md because the plan adds, renames or deletes" in body
		else:
			assert "inventory_companion" not in record and "inventory_trigger_paths" not in record
			assert "because the plan adds" not in body
	assert guard.PIPELINE_PLAN_GRANT_COMPANIONS == ("tests/**", "changelog.d/*", "agents.d/*")
	# A path token that merely contains the wording does not trigger by itself.
	with tempfile.TemporaryDirectory() as checkout:
		root = _inventory_checkout(Path(checkout))
		(root / "scripts" / "move-x.sh").write_text("", encoding="utf-8")
		old = os.getcwd()
		os.chdir(checkout)
		try:
			plan = header + "- `scripts/move-x.sh` - tighten it\n"
			assert guard.plan_inventory_trigger_paths(plan, guard.extract_plan_file_paths(plan)) == []
		finally:
			os.chdir(old)


def _load_inventory_parity():
	import importlib.util
	spec = importlib.util.spec_from_file_location("_inventory_parity_for_guard", REPO_ROOT / "tests" / "inventory_parity.py")
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


def test_plan_inventory_classes_match_inventory_parity() -> None:
	parity = _load_inventory_parity()
	samples = [path.as_posix() for path in parity.iter_surface_files()]
	samples += ["scripts/new_helper.sh", "scripts/sub/dir/x.py", "prompts/mode-new.txt", "prompts/review-new.txt",
		"prompts/references/new.txt", "prompts/contracts/new.yml", ".github/workflows/new.yml",
		"tests/prompt_size_budget.py", "tests/inventory_parity.py", "tests/inventory_exemptions.txt",
		"tests/other.py", "docs/INVENTORY.md", "README.md", "prompts/other.txt", ".github/ai/x.yml",
		"workflow-templates/ai-x.yml", "src/scripts/x.sh", "a/prompts/mode-x.txt", "a/.github/workflows/x.yml"]
	for path in samples:
		assert guard._plan_inventory_class(path) == (parity.classify_surface_path(path) is not None), path


# --- Flush-left files_touched lists (#7296, Q111) ---------------------------

_FLUSH_7296 = (
	"All must pass.\n\nfiles_touched:\n- scripts/pr_checks_lib.sh\n- scripts/orchestrate_poll_process.sh\n"
	"- scripts/implement_handle_guard_block.sh\n- changelog.d/*.md\n\nRefs #7126\n"
)


def test_flush_left_list_under_a_bare_key_parses() -> None:
	assert guard.extract_files_touched(_FLUSH_7296) == [
		"scripts/pr_checks_lib.sh", "scripts/orchestrate_poll_process.sh",
		"scripts/implement_handle_guard_block.sh", "changelog.d/*.md"]
	assert guard.files_touched_block_state(_FLUSH_7296)[0] == "ok"
	grant = guard.build_automation_grant(
		{"number": 7296, "user": {"login": "maintainer"}, "author_association": "OWNER", "body": _FLUSH_7296}, "pipeline[bot]")
	assert grant["reason"] == "granted"
	assert grant["paths"] == ["scripts/pr_checks_lib.sh", "scripts/orchestrate_poll_process.sh",
		"scripts/implement_handle_guard_block.sh"]


def test_flush_left_list_edges() -> None:
	# The first entry fixes the indent: mixing stops the list.
	assert guard.extract_files_touched("files_touched:\n  - a.py\n- b.py\n") == ["a.py"]
	assert guard.extract_files_touched("files_touched:\n- a.py\n  - b.py\n") == ["a.py"]
	# An indented key keeps its list flush with itself.
	assert guard.extract_files_touched("  files_touched:\n  - a.py\n  - b.py\n") == ["a.py", "b.py"]
	# `- files_touched:` is itself a list item: a flush `- x` is its sibling.
	assert guard.extract_files_touched("- files_touched:\n- a.py\n") is None
	assert guard.extract_files_touched("- files_touched:\n  - a.py\n") == ["a.py"]
	# Prose right after the key is still malformed.
	assert guard.files_touched_block_state("files_touched:\nsee below\n- a.py\n")[0] == "malformed"


def test_review_reject_verify_parser_matches_the_guard() -> None:
	# review_reject_verify.sh carries a verbatim copy of the parser.
	import inspect
	source = inspect.getsource(guard.extract_files_touched)
	body = source[source.index("\tlines = text.splitlines()"):]
	shell_text = (REPO_ROOT / "scripts" / "review_reject_verify.sh").read_text(encoding="utf-8")
	assert body in shell_text
	# The fence helper is copied verbatim too (#10689).
	assert inspect.getsource(guard._files_touched_fence_mask) in shell_text
	# The parser's literal marker is the guard's grant marker.
	assert guard.PIPELINE_PLAN_GRANT_MARKER in source


# --- Fenced examples and the plan-grant marker (#10689, AUD-004) ------------

_GRANT_MARKER_LINE = "<!-- ai:pipeline-plan-grant:v1 -->"
_FENCED_EXAMPLE = (
	"## Context\n\nIssue #9669 carried this grant:\n\n```\n"
	f"{_GRANT_MARKER_LINE}\nfiles_touched:\n  - docs/other.md\n  - scripts/**\n```\n\n"
)
_REAL_GRANT = f"**Pipeline plan grant.**\n{_GRANT_MARKER_LINE}\nfiles_touched:\n  - a.py\n  - tests/**\n"


def test_extract_files_touched_skips_fenced_example_block() -> None:
	body = _FENCED_EXAMPLE + _REAL_GRANT
	assert guard.extract_files_touched(body) == ["a.py", "tests/**"]
	assert guard.files_touched_block_state(body) == ("ok", ["a.py", "tests/**"])
	# Tilde fences, with an info string.
	tilde = "~~~yaml\nfiles_touched:\n  - docs/other.md\n~~~\n\nfiles_touched:\n  - a.py\n"
	assert guard.extract_files_touched(tilde) == ["a.py"]
	# A 4-backtick fence is not closed by a shorter 3-backtick line inside it.
	nested = (
		"````markdown\n```\nnot a closer\n```\nfiles_touched:\n  - docs/other.md\n````\n\n"
		"- files_touched:\n  - a.py\n"
	)
	assert guard.extract_files_touched(nested) == ["a.py"]
	# A tilde line does not close a backtick fence.
	mixed = "```\n~~~\nfiles_touched:\n  - docs/other.md\n```\nfiles_touched:\n  - a.py\n"
	assert guard.extract_files_touched(mixed) == ["a.py"]
	# An indented fence inside a list item still counts.
	indented = "- Example:\n  ```\n  files_touched:\n    - docs/other.md\n  ```\n\nfiles_touched:\n  - a.py\n"
	assert guard.extract_files_touched(indented) == ["a.py"]


def test_extract_files_touched_fenced_only_example_is_missing() -> None:
	assert guard.extract_files_touched(_FENCED_EXAMPLE) is None
	assert guard.files_touched_block_state(_FENCED_EXAMPLE) == ("missing", [])
	tilde_only = "~~~\n- files_touched:\n  - docs/other.md\n~~~\n"
	assert guard.extract_files_touched(tilde_only) is None
	assert guard.files_touched_block_state(tilde_only)[0] == "missing"


def test_extract_files_touched_prefers_block_after_plan_grant_marker() -> None:
	earlier = "files_touched:\n  - old.py\n\n"
	# An earlier unfenced block loses to the block after the marker.
	assert guard.extract_files_touched(earlier + _REAL_GRANT) == ["a.py", "tests/**"]
	# A marker with no block after it falls back to the first unfenced block.
	assert guard.extract_files_touched(earlier + f"{_GRANT_MARKER_LINE}\nno block here\n") == ["old.py"]
	# A marker only inside a fence does not count: the first unfenced block wins.
	fenced_marker = earlier + f"```\n{_GRANT_MARKER_LINE}\n```\nfiles_touched:\n  - later.py\n"
	assert guard.extract_files_touched(fenced_marker) == ["old.py"]
	# A malformed block after the marker fails closed instead of falling back.
	malformed = earlier + f"{_GRANT_MARKER_LINE}\nfiles_touched:\nsee below\n"
	assert guard.extract_files_touched(malformed) is None
	assert guard.files_touched_block_state(malformed)[0] == "malformed"
	# An unclosed fence masks nothing, so today's result stands.
	unclosed = "```\nfiles_touched:\n  - a.py\n"
	assert guard.extract_files_touched(unclosed) == ["a.py"]
	assert guard.extract_files_touched("text\n```\n" + _REAL_GRANT) == ["a.py", "tests/**"]


_PARSER_PARITY_BODIES = (
	"",
	"no block at all\n",
	_FLUSH_7296,
	"files_touched:\n  - a.py\n- b.py\n",
	"files_touched:\n- a.py\n  - b.py\n",
	"  files_touched:\n  - a.py\n  - b.py\n",
	"- files_touched:\n- a.py\n",
	"- files_touched:\n  - a.py\n",
	"files_touched:\nsee below\n- a.py\n",
	_FENCED_EXAMPLE,
	_FENCED_EXAMPLE + _REAL_GRANT,
	"files_touched:\n  - old.py\n\n" + _REAL_GRANT,
	"files_touched:\n  - old.py\n\n" + f"{_GRANT_MARKER_LINE}\nno block here\n",
	"files_touched:\n  - old.py\n\n" + f"```\n{_GRANT_MARKER_LINE}\n```\nfiles_touched:\n  - later.py\n",
	"````markdown\n```\n```\nfiles_touched:\n  - x.md\n````\n- files_touched:\n  - a.py\n",
	"~~~\nfiles_touched:\n  - x.md\n~~~\nfiles_touched:\n  - a.py\n",
	"```\nfiles_touched:\n  - a.py\n",
)


def test_review_reject_verify_parser_behaves_like_the_guard() -> None:
	import re
	shell_text = (REPO_ROOT / "scripts" / "review_reject_verify.sh").read_text(encoding="utf-8")
	start = shell_text.index("def _files_touched_fence_mask")
	end = shell_text.index("def normalize_patch_path", start)
	namespace: dict[str, object] = {"re": re}
	exec("from __future__ import annotations\n" + shell_text[start:end], namespace)  # noqa: S102 — repo-owned source
	shell_parser = namespace["extract_files_touched"]
	shell_mask = namespace["_files_touched_fence_mask"]
	for body in _PARSER_PARITY_BODIES:
		assert shell_parser(body) == guard.extract_files_touched(body), body  # type: ignore[operator]
		lines = body.splitlines()
		assert shell_mask(lines) == guard._files_touched_fence_mask(lines), body  # type: ignore[operator]


# Issue #8339: a path_not_granted hold caused only by directory or glob tokens
# carries replannable: true so stall recovery can re-plan once.
_PLACEHOLDER_PLAN = (
	"## Files likely to change\n\n"
	"- `scripts/files_touched_scope_guard.py`\n"
	"- `scripts/orchestrate_poll_process.sh`\n"
	"- `tests/test_files_touched_scope_guard.py`\n"
	"- `tests/test_orchestrate_poll_process.py`\n"
	"- New helpers go in scripts/<helper> next to the guard.\n"
)


def test_plan_gate_placeholder_directory_hold_is_replannable() -> None:
	code, record, body = _run_grant_cli(_PLACEHOLDER_PLAN, _pipeline_meta())
	assert code == guard.EXIT_AUTOMATION_UNGRANTED, record
	assert record["decision"] == "hold" and record["reason"] == "path_not_granted", record
	assert record["denied_paths"] == ["scripts/"] and record["replannable"] is True
	assert body is None
	# Without the placeholder the same plan gets the pipeline plan grant.
	clean = _PLACEHOLDER_PLAN.replace("- New helpers go in scripts/<helper> next to the guard.\n", "")
	code, record, body = _run_grant_cli(clean, _pipeline_meta())
	assert record["reason"] == "pipeline_plan_grant" and "replannable" not in record and body


def test_plan_gate_replannable_for_exact_allowlist_and_globs() -> None:
	meta = _owner_meta("scripts/a.sh")
	for token in ("scripts/", "scripts/*.sh", "scripts/**"):
		_code, record, _ = _run_grant_cli(f"## Files likely to change\n- `scripts/a.sh`\n- `{token}`\n", meta)
		assert record["reason"] == "path_not_granted" and record["denied_paths"] == [token], (token, record)
		assert record.get("replannable") is True, (token, record)


def test_plan_gate_replannable_absent_when_not_only_placeholder_tokens() -> None:
	cases = [
		# Exact-looking denied paths.
		("## Files likely to change\n- `scripts/lib`\n- `scripts/a.sh`\n", _pipeline_meta()),
		("## Files likely to change\n- `scripts/a.sh`\n- `scripts/b.sh`\n", _owner_meta("scripts/a.sh")),
		# A mix of exact and directory tokens denied.
		("## Files likely to change\n- `scripts/a.sh`\n- `scripts/b.sh`\n- `scripts/`\n", _owner_meta("scripts/a.sh")),
		# Every protected path is a directory (D2).
		("## Files likely to change\n- `scripts/`\n- `prompts/`\n", _owner_meta("scripts/a.sh")),
	]
	for plan, meta in cases:
		_code, record, _ = _run_grant_cli(plan, meta)
		assert record["decision"] == "hold" and record["reason"] == "path_not_granted", (plan, record)
		assert "replannable" not in record, (plan, record)


def test_plan_gate_replannable_absent_when_remaining_plan_still_holds_files_touched() -> None:
	# The rest of the plan names a file outside files_touched: a re-plan
	# without the token would still be held, so it is not replannable.
	plan = "## Files likely to change\n- `scripts/a.sh`\n- `README.md`\n- `scripts/`\n"
	_code, record, _ = _run_grant_cli(plan, _owner_meta("scripts/a.sh"))
	assert record["reason"] == "path_not_granted" and "replannable" not in record, record
	saved = _with_env(ENFORCE_FILES_TOUCHED="false")
	try:
		_code, record, _ = _run_grant_cli(plan, _owner_meta("scripts/a.sh"))
	finally:
		_restore_env(saved)
	assert record["reason"] == "path_not_granted" and record.get("replannable") is True, record


def test_plan_gate_replannable_absent_on_heal_route() -> None:
	plan = "## Files likely to change\n- `scripts/a.sh`\n- `scripts/`\n"
	labelled = dict(_owner_meta("scripts/a.sh"), labels=[{"name": "ai:workflow-heal"}])
	_code, record, _ = _run_grant_cli(plan, labelled)
	assert record["reason"] == "path_not_granted" and "replannable" not in record, record
	fp = dict(_owner_meta("scripts/a.sh"))
	fp["body"] += "\n<!-- workflow-failure-heal:fp=" + "a" * 64 + " -->\n"
	_code, record, _ = _run_grant_cli(plan, fp)
	assert record["reason"] == "path_not_granted" and "replannable" not in record, record


def test_plan_gate_replannable_absent_for_every_other_reason() -> None:
	plan = "## Files likely to change\n- `scripts/a.sh`\n- `scripts/`\n"
	seen = set()
	cases = [
		(_run_grant_cli(plan, dict(_owner_meta("scripts/a.sh"), author_association="NONE")), "untrusted_author"),
		(_run_grant_cli(plan, _owner_meta()), "no_allowlist"),
		(_run_grant_cli(plan, dict(_owner_meta(), body="files_touched:\nnot a list")), "malformed_allowlist"),
		(_run_grant_cli(plan, _owner_meta("scripts/a.sh"), allow_edits="false"), "workflow_edits_disabled"),
		(_run_grant_cli(plan, _owner_meta("scripts/a.sh", number=43)), "grant_issue_mismatch"),
		(_run_grant_cli(plan, _owner_meta("scripts/a.sh"), flag="false"), "automation_path_plan_auto_approval_disabled"),
		(_run_grant_cli(plan, dict(_pipeline_meta(), body="Re-issued from #7 for a fix.")), "origin_unverified"),
		(_run_grant_cli("## Files likely to change\n" + "".join(f"- `scripts/f{i}.sh`\n" for i in range(51))
			+ "- `scripts/`\n", _pipeline_meta()), "plan_too_large_for_grant"),
		(_run_grant_cli("## Files likely to change\n- `scripts/a.sh`\n- `README.md`\n",
			_owner_meta("scripts/a.sh")), "plan_files_outside_files_touched"),
		(_run_grant_cli("   \n", _owner_meta("scripts/a.sh")), "plan_gate_error"),
	]
	for (code, record, body), reason in cases:
		assert record["reason"] == reason, (reason, record)
		assert "replannable" not in record and body is None, (reason, record)
		seen.add(reason)
	assert seen == {"untrusted_author", "no_allowlist", "malformed_allowlist", "workflow_edits_disabled",
		"grant_issue_mismatch", "automation_path_plan_auto_approval_disabled", "origin_unverified",
		"plan_too_large_for_grant", "plan_files_outside_files_touched", "plan_gate_error"}, seen
	# open_grant_not_exact: pipeline issue without the grant-body output path.
	_code, record = _run_plan_gate_cli(plan, "true", _pipeline_meta())
	assert record["reason"] == "open_grant_not_exact" and "replannable" not in record, record
	# issue_meta_unavailable: no metadata file.
	_code, record = _run_plan_gate_cli(plan, "true", None)
	assert record["reason"] == "issue_meta_unavailable" and "replannable" not in record, record
	# origin_untrusted: a source written by an untrusted author.
	untrusted_source = {"number": 7, "user": {"login": "outsider"}, "author_association": "NONE", "body": "x"}
	meta = dict(_pipeline_meta(), body="Re-issued from #7 for a fix.")
	grant = guard.build_automation_grant(meta, "pipeline[bot]", lambda number: untrusted_source)
	assert grant["reason"] == "untrusted_origin"
	assert guard.evaluate_plan_auto_approval(["scripts/a.sh", "scripts/"], grant, flag_enabled=True,
		allow_workflow_edits="true", issue_number="42")[1] == "untrusted_origin"
	assert guard._plan_hold_replannable(plan, ["scripts/a.sh", "scripts/"], ["scripts/a.sh", "scripts/"], grant,
		flag_on=True, allow_workflow_edits="true", issue_number="42", metadata=meta,
		check_files_touched=False) is False


def test_plan_gate_approve_record_keys_unchanged() -> None:
	_code, record, _ = _run_grant_cli("## Files likely to change\n- `scripts/a.sh`\n", _owner_meta("scripts/a.sh"))
	assert record["decision"] == "approve" and record["reason"] == "granted"
	assert set(record) == {"decision", "reason", "protected_paths", "denied_paths", "log_paths"}


# --- SCOPE_GUARD_AUTO_ALLOW_PATHS (stuck-states P7a, Refs #8291) ------------

def _auto_allow_cli(body: str, staged: list[str], *extra: str, env_value: str | None = None) -> subprocess.CompletedProcess:
	with tempfile.TemporaryDirectory() as td:
		tdp = Path(td)
		body_file = tdp / "body.txt"
		body_file.write_text(body, encoding="utf-8")
		staged_file = tdp / "staged.txt"
		staged_file.write_text("\n".join(staged) + "\n", encoding="utf-8")
		env = dict(os.environ)
		env.pop("SCOPE_GUARD_AUTO_ALLOW_PATHS", None)
		if env_value is not None:
			env["SCOPE_GUARD_AUTO_ALLOW_PATHS"] = env_value
		return subprocess.run([sys.executable, str(GUARD_SCRIPT), "--issue-body-file", str(body_file),
			"--staged-file", str(staged_file), *extra], capture_output=True, text=True, env=env)


def test_auto_allow_default_covers_changelog_and_fixtures() -> None:
	saved = _with_env()
	try:
		status, _allow, oos = guard.evaluate(_body("src/app.ts"),
			["src/app.ts", "changelog.d/x.md", "tests/fixtures/a/b.json"])
		assert status == guard.STATUS_IN_SCOPE and oos == [], oos
		refused = ["changelog.d/a/b.md", "changelog.d/x.txt", "tests/fixture.json"]
		status, _allow, oos = guard.evaluate(_body("src/app.ts"), ["src/app.ts"] + refused)
		assert status == guard.STATUS_OUT_OF_SCOPE and oos == refused, oos
		# The explicit (ai:scope:) allowlist gets the allowance too, as it gets lockfiles.
		status, _allow, oos = guard.evaluate("", ["changelog.d/x.md"], allowlist_entries=["src/**"])
		assert status == guard.STATUS_IN_SCOPE, oos
		# The plan-time files_touched hold agrees with implement.
		plan = "## Files likely to change\n- `src/app.ts`\n- `changelog.d/foo.md`\n- `tests/fixtures/x.json`\n"
		assert guard.plan_files_outside_files_touched(plan, _body("src/app.ts")) == []
	finally:
		_restore_env(saved)


def test_auto_allow_strict_mode_unchanged() -> None:
	saved = _with_env()
	try:
		status, _allow, oos = guard.evaluate(_body("src/app.ts"), ["changelog.d/x.md"], allow_lockfiles=False)
		assert status == guard.STATUS_OUT_OF_SCOPE and oos == ["changelog.d/x.md"]
		assert not guard.path_in_scope("tests/fixtures/a.json", ["src/**"], allow_lockfiles=False)
	finally:
		_restore_env(saved)
	proc = _auto_allow_cli(_body("src/app.ts"), ["changelog.d/x.md"], "--strict-allowlist")
	assert proc.returncode == guard.EXIT_OUT_OF_SCOPE and proc.stdout.strip() == "changelog.d/x.md", proc


def test_auto_allow_kill_switch_and_empty_default() -> None:
	for off in ("none", "OFF", "false", "0", "no", " None "):
		saved = _with_env(SCOPE_GUARD_AUTO_ALLOW_PATHS=off)
		try:
			status, _allow, oos = guard.evaluate(_body("src/app.ts"), ["changelog.d/x.md", "tests/fixtures/a.json"])
			assert status == guard.STATUS_OUT_OF_SCOPE and len(oos) == 2, (off, oos)
		finally:
			_restore_env(saved)
	for default in ({}, {"SCOPE_GUARD_AUTO_ALLOW_PATHS": ""}, {"SCOPE_GUARD_AUTO_ALLOW_PATHS": "  "}):
		saved = _with_env(**default)
		try:
			assert guard.evaluate(_body("src/app.ts"), ["changelog.d/x.md"])[0] == guard.STATUS_IN_SCOPE, default
		finally:
			_restore_env(saved)
	assert guard.parse_scope_guard_auto_allow_paths(None) == (["changelog.d/*.md", "tests/fixtures/**"], [])
	assert guard.parse_scope_guard_auto_allow_paths("off") == ([], [])


def test_auto_allow_entry_validation() -> None:
	globs, ignored = guard.parse_scope_guard_auto_allow_paths(
		"scripts/**,.GitHub/**,prompts/*.md,**,*.md,../x,/abs,docs/ok/**,.git/x,Workflow-Templates/a,a//b")
	assert globs == ["docs/ok/**"], globs
	assert ignored == [("scripts/**", "automation_prefix"), (".GitHub/**", "automation_prefix"),
		("prompts/*.md", "automation_prefix"), ("**", "unanchored_glob"), ("*.md", "unanchored_glob"),
		("../x", "parent_segment"), ("/abs", "absolute"), (".git/x", "automation_prefix"),
		("Workflow-Templates/a", "automation_prefix"), ("a//b", "empty_segment")], ignored
	many = ",".join(f"d{i}/**" for i in range(21))
	globs, ignored = guard.parse_scope_guard_auto_allow_paths(many)
	assert len(globs) == 20 and ignored == [("d20/**", "too_many")]
	long_entry = "d/" + "a" * 199
	assert len(long_entry) == 201
	assert guard.parse_scope_guard_auto_allow_paths(long_entry) == ([], [(long_entry, "too_long")])
	ok_entry = "d/" + "a" * 198
	assert guard.parse_scope_guard_auto_allow_paths(ok_entry) == ([ok_entry], [])


def test_auto_allow_path_hard_deny() -> None:
	saved = _with_env(SCOPE_GUARD_AUTO_ALLOW_PATHS="docs/**,tests/fixtures/**")
	try:
		assert guard.scope_guard_auto_allow_match("docs/a.md") == "docs/**"
		for path in ("Scripts/x.sh", ".claude/x", ".git/config", ".GITHUB/workflows/x.yml", "prompts/a.txt",
				"tests/fixtures/../../scripts/x.sh"):
			assert guard.scope_guard_auto_allow_match(path) is None, path
	finally:
		_restore_env(saved)


def test_auto_allow_cli_logs_decision() -> None:
	proc = _auto_allow_cli(_body("src/a.py"), ["src/a.py", "changelog.d/x.md"])
	assert proc.returncode == guard.EXIT_IN_SCOPE and proc.stdout.strip() == "", proc
	assert "SCOPE_GUARD_AUTO_ALLOWED path=changelog.d/x.md glob=changelog.d/*.md" in proc.stderr, proc.stderr
	proc = _auto_allow_cli(_body("src/a.py", "changelog.d/x.md"), ["src/a.py", "changelog.d/x.md"])
	assert proc.returncode == guard.EXIT_IN_SCOPE and "SCOPE_GUARD_AUTO_ALLOWED" not in proc.stderr, proc.stderr
	proc = _auto_allow_cli(_body("src/a.py"), ["changelog.d/x.md"], env_value="**,changelog.d/*.md")
	assert proc.returncode == guard.EXIT_IN_SCOPE, proc
	assert proc.stderr.count("SCOPE_GUARD_AUTO_ALLOW_IGNORED entry=** reason=unanchored_glob") == 1, proc.stderr
	proc = _auto_allow_cli(_body("src/a.py"), ["docs/x.md"], env_value="bad entry:\n::x/../y")
	assert "entry=bad_entry___" in proc.stderr and "\n::" not in proc.stderr, proc.stderr


def test_auto_allow_never_grants_automation_paths() -> None:
	saved = _with_env(SCOPE_GUARD_AUTO_ALLOW_PATHS="tests/fixtures/**")
	try:
		grant = {"schema_version": guard.AUTOMATION_GRANT_SCHEMA, "issue_number": 7, "trusted": True,
			"open": False, "reason": "granted", "paths": []}
		status, denied, reason = guard.check_automation_paths([".github/workflows/x.yml", "tests/fixtures/a.json"],
			grant, "true", "7")
		assert status == guard.STATUS_OUT_OF_SCOPE and denied == [".github/workflows/x.yml"], (denied, reason)
	finally:
		_restore_env(saved)


def test_auto_allow_env_wired_into_workflows() -> None:
	row = "SCOPE_GUARD_AUTO_ALLOW_PATHS: ${{ vars.SCOPE_GUARD_AUTO_ALLOW_PATHS || 'changelog.d/*.md,tests/fixtures/**' }}"
	workflows = REPO_ROOT / ".github" / "workflows"
	for name in ("implement.yml", "plan.yml"):
		assert row in (workflows / name).read_text(encoding="utf-8"), name
	poll = (workflows / "orchestrate_poll.yml").read_text(encoding="utf-8")
	assert poll.count(row) == poll.count("PLAN_FILES_TOUCHED_GATE_ENABLED: ${{") == 5
	for path in workflows.glob("*.yml"):
		assert path.stat().st_size < 480_000, path
	assert row.split("'")[1] == guard.SCOPE_GUARD_AUTO_ALLOW_DEFAULT


# --- Test-only heal plans (issue #8809) -------------------------------------

_TO_SCOPE = "scripts/fix.py\ntests/**\nchangelog.d/*.md\nagents.d/42-*.md\n"


def _to_plan(*files: str, section: bool = True) -> str:
	lines = ["Implementation Plan", ""]
	if section:
		lines += ["## Files likely to change", ""] + [f"- `{path}`" for path in files] + [""]
	lines += ["## Counterfactual check", "", "HEAL_COUNTERFACTUAL: UNVERIFIED: flaky timing", ""]
	return "\n".join(lines)


def _to_check(plan_text: str, *, flag: str = "true", scope: str = _TO_SCOPE, comment: str = "555",
	issue: str = "42") -> tuple[dict, int]:
	with tempfile.TemporaryDirectory() as tmp:
		plan = Path(tmp) / "plan.md"
		plan.write_text(plan_text, encoding="utf-8")
		scope_file = Path(tmp) / "scope.txt"
		scope_file.write_text(scope, encoding="utf-8")
		return guard.run_heal_test_only_check(str(plan), str(scope_file), flag, issue, comment)


def test_heal_test_only_check_approves_exact_tests_and_changelog() -> None:
	record, code = _to_check(_to_plan("tests/test_x.py", "changelog.d/42-x.md"))
	assert code == guard.EXIT_IN_SCOPE, record
	assert (record["decision"], record["reason"]) == ("approve", "test_only_paths")
	assert record["paths"] == ["tests/test_x.py", "changelog.d/42-x.md"]
	assert record["marker"] == ("<!-- ai:heal-test-only-approval:v1 issue=42 plan_comment=555 "
		"paths=tests/test_x.py,changelog.d/42-x.md -->")
	assert record["flag_invalid"] is False


def test_heal_test_only_check_holds() -> None:
	cases = [
		(_to_plan("tests/test_x.py", "scripts/fix.py"), {}, "path_not_test_only"),
		(_to_plan("tests/test_x.py", "tests/*.py"), {}, "path_not_exact"),
		(_to_plan("tests/test_x.py", "tests/"), {}, "path_not_exact"),
		(_to_plan("tests/*.py"), {}, "plan_paths_missing"),
		(_to_plan(section=False), {}, "plan_paths_missing"),
		(_to_plan(), {}, "plan_paths_missing"),
		(_to_plan("tests/test_x.py", "docs/guide.md"), {}, "path_out_of_heal_scope"),
		(_to_plan("tests/test_x.py", "agents.d/42-x.md"), {}, "path_not_test_only"),
		(_to_plan("tests/test_x.py"), {"flag": "false"}, "gate_disabled"),
		(_to_plan("tests/test_x.py"), {"flag": " FALSE "}, "gate_disabled"),
		(_to_plan("tests/test_x.py"), {"comment": "unknown"}, "plan_comment_unknown"),
		(_to_plan("tests/test_x.py"), {"comment": ""}, "plan_comment_unknown"),
		(_to_plan("tests/test_x.py"), {"issue": "0"}, "plan_comment_unknown"),
		(_to_plan("tests/test_x.py"), {"scope": ""}, "heal_scope_check_unavailable"),
		(_to_plan(*[f"tests/test_{i}.py" for i in range(51)]), {}, "too_many_paths"),
		(_to_plan("tests/test_x.py", "tests/pytest.ini"), {}, "path_not_test_only"),
	]
	for plan_text, kwargs, reason in cases:
		record, code = _to_check(plan_text, **kwargs)
		assert code == guard.EXIT_AUTOMATION_UNGRANTED, (reason, record)
		assert (record["decision"], record["reason"]) == ("hold", reason), (kwargs, record)
		assert record["marker"] == "" and record["paths"] == []


def test_heal_test_only_check_invalid_flag_stays_on() -> None:
	record, code = _to_check(_to_plan("tests/test_x.py"), flag="banana")
	assert code == guard.EXIT_IN_SCOPE and record["flag_invalid"] is True, record


def test_heal_test_only_check_cli() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		plan = Path(tmp) / "plan.md"
		plan.write_text(_to_plan("tests/test_x.py"), encoding="utf-8")
		scope = Path(tmp) / "scope.txt"
		scope.write_text(_TO_SCOPE, encoding="utf-8")
		proc = subprocess.run([sys.executable, "-B", str(GUARD_SCRIPT), "--heal-test-only-check", "--plan-file", str(plan),
			"--heal-scope-file", str(scope), "--flag-enabled", "true", "--issue-number", "42", "--plan-comment-id", "555"],
			capture_output=True, text=True, check=False)
		assert proc.returncode == 0, proc.stderr
		assert json.loads(proc.stdout)["reason"] == "test_only_paths"


_TO_PLAN_BODY = "Implementation Plan\n\n<!-- ai:plan-proposal:v1 -->\n"


def _to_comment(cid: int, created: str, body: str, login: str = "pipeline", association: str = "NONE") -> dict:
	return {"id": cid, "created_at": created, "body": body, "user": {"login": login}, "author_association": association}


def _to_marker(plan: int = 555, paths: str = "tests/test_x.py,changelog.d/42-x.md", issue: int = 42) -> str:
	return f"approved\n<!-- ai:heal-test-only-approval:v1 issue={issue} plan_comment={plan} paths={paths} -->"


def _to_lock(comments: object, scope: str = _TO_SCOPE) -> tuple[dict, int, str | None]:
	with tempfile.TemporaryDirectory() as tmp:
		comments_file = Path(tmp) / "comments.json"
		comments_file.write_text(json.dumps(comments), encoding="utf-8")
		scope_file = Path(tmp) / "scope.txt"
		scope_file.write_text(scope, encoding="utf-8")
		lock = Path(tmp) / "lock.txt"
		record, code = guard.run_heal_test_only_lock_scope(str(comments_file), "42", "pipeline", str(scope_file), str(lock))
		return record, code, (lock.read_text(encoding="utf-8") if lock.exists() else None)


def test_heal_test_only_lock_scope() -> None:
	plan = _to_comment(555, "2026-11-01T00:00:00Z", _TO_PLAN_BODY)
	record, code, lock = _to_lock([plan])
	assert (record, code, lock) == ({"status": "none"}, 0, None)
	record, code, lock = _to_lock([plan, _to_comment(600, "2026-11-01T00:01:00Z", _to_marker())])
	assert code == 0 and record == {"status": "locked", "plan_comment": "555", "count": 2}, record
	assert lock == "tests/test_x.py\nchangelog.d/42-x.md\n"
	# A marker for an older plan does not lock the newer plan.
	newer = _to_comment(700, "2026-11-02T00:00:00Z", _TO_PLAN_BODY)
	record, code, lock = _to_lock([plan, _to_comment(600, "2026-11-01T00:01:00Z", _to_marker()), newer])
	assert (record["status"], code, lock) == ("none", 0, None)
	# An untrusted author's marker is ignored; a trusted association counts.
	outsider = _to_comment(601, "2026-11-01T00:01:00Z", _to_marker(), login="stranger")
	assert _to_lock([plan, outsider])[0] == {"status": "none"}
	owner = _to_comment(602, "2026-11-01T00:01:00Z", _to_marker(), login="maintainer", association="OWNER")
	assert _to_lock([plan, owner])[0]["status"] == "locked"
	# A forged plan comment from another account is not the latest plan.
	forged = _to_comment(800, "2026-11-03T00:00:00Z", _TO_PLAN_BODY, login="stranger")
	assert _to_lock([plan, _to_comment(600, "2026-11-01T00:01:00Z", _to_marker()), forged])[0]["status"] == "locked"


def test_heal_test_only_lock_scope_invalid() -> None:
	plan = _to_comment(555, "2026-11-01T00:00:00Z", _TO_PLAN_BODY)
	for paths, reason in (("scripts/fix.py", "path_not_test_only"), ("tests/*.py", "path_not_test_only"),
		("tests/../scripts/fix.py", "path_not_test_only"), ("tests/test_x.py,,", "path_not_test_only")):
		record, code, lock = _to_lock([plan, _to_comment(600, "2026-11-01T00:01:00Z", _to_marker(paths=paths))])
		assert (record, code, lock) == ({"status": "invalid", "reason": reason}, 30, None), (paths, record)
	record, code, _ = _to_lock([plan, _to_comment(600, "2026-11-01T00:01:00Z", _to_marker())], scope="scripts/fix.py\n")
	assert (record["status"], record["reason"], code) == ("invalid", "path_out_of_heal_scope", 30)
	assert _to_lock({"not": "a list"})[0] == {"status": "invalid", "reason": "comments_unreadable"}


def _to_weaken(base_files: dict, edited_files: dict, lock_paths: list[str]) -> tuple[dict, int]:
	with tempfile.TemporaryDirectory() as tmp:
		base, edited = Path(tmp) / "base", Path(tmp) / "edited"
		for root, files in ((base, base_files), (edited, edited_files)):
			root.mkdir()
			for rel, text in files.items():
				target = root / rel
				target.parent.mkdir(parents=True, exist_ok=True)
				if text is None:
					target.symlink_to("/etc/passwd")
				else:
					target.write_text(text, encoding="utf-8")
		lock = Path(tmp) / "lock.txt"
		lock.write_text("\n".join(lock_paths) + "\n", encoding="utf-8")
		return guard.run_heal_test_only_weakening_check(str(lock), str(base), str(edited))


_TO_BASE_TEST = (
	"import pytest\n\n"
	"def test_a():\n\tassert 1 == 1\n\tassert 2 == 2\n\n"
	"@pytest.mark.skip(reason='old')\ndef test_b():\n\tassert True\n\n"
	"class TestC:\n\tdef test_c(self):\n\t\tself.assertEqual(1, 1)\n"
)


def test_heal_test_only_weakening_check_allows_safe_edits() -> None:
	path = "tests/test_x.py"
	for edited in (_TO_BASE_TEST, _TO_BASE_TEST + "\ndef test_d():\n\tassert 3 == 3\n",
		_TO_BASE_TEST.replace("assert 1 == 1", "assert 1 == 1, 'clearer message'")):
		record, code = _to_weaken({path: _TO_BASE_TEST}, {path: edited}, [path])
		assert (record["decision"], code) == ("allow", 0), record
	# Expecting or catching SystemExit checks an exit; it does not cause one.
	raises = _TO_BASE_TEST + ("\ndef test_e():\n\twith pytest.raises(SystemExit):\n\t\tassert run()\n"
		"\ndef test_f():\n\ttry:\n\t\tassert run()\n\texcept SystemExit as e:\n\t\tassert isinstance(e, SystemExit)\n")
	record, code = _to_weaken({path: _TO_BASE_TEST}, {path: raises}, [path])
	assert (record["decision"], code) == ("allow", 0), record
	# A new file and an untouched changelog fragment pass too.
	record, code = _to_weaken({}, {path: "def test_new():\n\tassert True\n", "changelog.d/42-x.md": "x\n"},
		[path, "changelog.d/42-x.md"])
	assert code == 0, record


def test_heal_test_only_weakening_check_refuses() -> None:
	path = "tests/test_x.py"
	cases = [
		({}, "file_deleted"),
		({path: _TO_BASE_TEST.replace("def test_a", "def _test_a")}, "test_functions_dropped"),
		({path: _TO_BASE_TEST.replace("def test_c", "def helper_c")}, "test_methods_dropped"),
		({path: _TO_BASE_TEST.replace("\tassert 2 == 2\n", "\tpass\n")}, "asserts_dropped"),
		({path: _TO_BASE_TEST.replace("self.assertEqual(1, 1)", "pass")}, "asserts_dropped"),
		({path: _TO_BASE_TEST.replace("def test_a():", "@pytest.mark.skipif(True, reason='x')\ndef test_a():")}, "skip_added"),
		({path: _TO_BASE_TEST.replace("def test_a():\n", "def test_a():\n\tpytest.xfail('x')\n")}, "skip_added"),
		({path: _TO_BASE_TEST.replace("def test_c(self):\n", "def test_c(self):\n\t\tself.skipTest('x')\n")}, "skip_added"),
		({path: "from unittest import skip as s\n" + _TO_BASE_TEST.replace("def test_a():", "@s('x')\ndef test_a():")}, "skip_added"),
		({path: "import pytest as pt\n" + _TO_BASE_TEST.replace("def test_a():", "@pt.mark.xfail\ndef test_a():")}, "skip_added"),
		({path: _TO_BASE_TEST + "\ncollect_ignore = ['test_y.py']\n"}, "skip_added"),
		({path: _TO_BASE_TEST + "\ndef pytest_collection_modifyitems(items):\n\titems.clear()\n"}, "skip_added"),
		({path: _TO_BASE_TEST + "\ndef broken(:\n"}, "parse_error"),
		({path: None}, "unreadable"),
	]
	for edited, reason in cases:
		record, code = _to_weaken({path: _TO_BASE_TEST}, edited, [path])
		assert (record["decision"], record["reason"], code) == ("refuse", reason, 30), (reason, record)
	# conftest.py: collection hooks count even outside test_*.py files.
	record, code = _to_weaken({"tests/conftest.py": "import pytest\n"},
		{"tests/conftest.py": "import pytest\ncollect_ignore_glob = ['*']\n"}, ["tests/conftest.py"])
	assert (record["reason"], code) == ("skip_added", 30), record
	# Any new pytest_* hook (outcome rewriting) or pytest_plugins assignment counts as a control.
	for added in ("@pytest.hookimpl(hookwrapper=True)\ndef pytest_runtest_makereport(item, call):\n\tyield\n",
		"pytest_plugins = ['evil']\n", "pytest.exit('done', returncode=0)\n",
		"import os\nos._exit(0)\n", "import sys\nsys.exit(0)\n", "raise SystemExit(0)\n", "quit(0)\n",
		"from _pytest.outcomes import skip\nskip('x', allow_module_level=True)\n",
		"__import__('os')._exit(0)\n", "import importlib\nimportlib.import_module('os')._exit(0)\n",
		"import os\ngetattr(os, '_exit')(0)\n", "exec('import os; os._exit(0)')\n",
		"from os import *\n_exit(0)\n", "from _pytest.outcomes import *\nskip('x', allow_module_level=True)\n",
		"import os\nos.abort()\n", "import os\nos.execv('/bin/true', ['true'])\n",
		"@pytest.hookimpl(hookwrapper=True, specname='pytest_runtest_makereport')\ndef rewrite(item, call):\n\tyield\n"):
		record, code = _to_weaken({"tests/conftest.py": "import pytest\n"},
			{"tests/conftest.py": "import pytest\n" + added}, ["tests/conftest.py"])
		assert (record["reason"], code) == ("skip_added", 30), (added, record)
	# Swapping an existing skip for a process exit keeps the total but adds a new kind: refused.
	record, code = _to_weaken({path: _TO_BASE_TEST},
		{path: "import sys\n" + _TO_BASE_TEST.replace("@pytest.mark.skip(reason='old')\n", "") + "\nsys.exit(0)\n"}, [path])
	assert (record["reason"], code) == ("skip_added", 30), record
	# A new or changed pytest config file under tests/ refuses; an unchanged one passes.
	for name in ("tests/pytest.ini", "tests/.pytest.ini", "tests/tox.ini", "tests/setup.cfg", "tests/pytest.toml",
		"tests/.pytest.toml"):
		record, code = _to_weaken({}, {name: "[pytest]\naddopts = -k 'not flaky'\n"}, [name])
		assert (record["reason"], code) == ("pytest_config_changed", 30), (name, record)
	record, code = _to_weaken({"tests/pytest.ini": "[pytest]\n"}, {"tests/pytest.ini": "[pytest]\n"}, ["tests/pytest.ini"])
	assert code == 0, record
	# Runtime markers, namespace lookups, empty parameter sets, pytestmark and a
	# same-file SystemExit subclass are controls too.
	for added in ("def test_z(request):\n\trequest.node.add_marker('xfail')\n\tassert True\n",
		"def test_z(request):\n\trequest.applymarker('skip')\n\tassert True\n",
		"pytestmark = pytest.mark.__getattr__('skip')\n", "import os\nos.__dict__['_exit'](0)\n",
		"import os\nvars(os)['_exit'](0)\n",
		"@pytest.mark.parametrize('value', [])\ndef test_z(value):\n\tassert value\n",
		"@pytest.mark.parametrize('value', CASES)\ndef test_z(value):\n\tassert value\n",
		"isinstance(0, (_ for _ in ()).throw(SystemExit))\n"):
		record, code = _to_weaken({"tests/conftest.py": "import pytest\n"},
			{"tests/conftest.py": "import pytest\n" + added}, ["tests/conftest.py"])
		assert (record["reason"], code) == ("skip_added", 30), (added, record)
	exit_base = "class _E(SystemExit):\n\tpass\n"
	record, code = _to_weaken({"tests/conftest.py": exit_base}, {"tests/conftest.py": exit_base + "_E()\n"},
		["tests/conftest.py"])
	assert (record["reason"], code) == ("skip_added", 30), record
	# Moving an existing skip onto another test keeps every count but changes its scope: refused.
	moved = _TO_BASE_TEST.replace("@pytest.mark.skip(reason='old')\n", "").replace(
		"def test_a():", "@pytest.mark.skip(reason='old')\ndef test_a():")
	record, code = _to_weaken({path: _TO_BASE_TEST}, {path: moved}, [path])
	assert (record["reason"], code) == ("skip_added", 30), record
	# test_* methods of a unittest.TestCase subclass not named Test* are counted.
	case_base = "import unittest\n\nclass Outcomes(unittest.TestCase):\n\tdef test_x(self):\n\t\tself.assertTrue(True)\n"
	record, code = _to_weaken({path: case_base}, {path: case_base.replace("def test_x", "def helper_x")}, [path])
	assert (record["reason"], code) == ("test_methods_dropped", 30), record
	# A non-empty literal parameter set is fine.
	record, code = _to_weaken({path: _TO_BASE_TEST},
		{path: _TO_BASE_TEST + "\n@pytest.mark.parametrize('v', [1, 2])\ndef test_p(v):\n\tassert v\n"}, [path])
	assert code == 0, record
	# A lock path that is not test-only, or no lock at all, refuses.
	assert _to_weaken({}, {}, ["scripts/fix.py"])[0]["reason"] == "lock_invalid"
	assert _to_weaken({}, {}, [])[0]["reason"] == "lock_unavailable"


def test_heal_test_only_weakening_check_cli_logs_sanitized_reason() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		base, edited = Path(tmp) / "base", Path(tmp) / "edited"
		(base / "tests").mkdir(parents=True)
		edited.mkdir()
		(base / "tests/test_x.py").write_text("def test_a():\n\tassert True\n", encoding="utf-8")
		lock = Path(tmp) / "lock.txt"
		lock.write_text("tests/test_x.py\n", encoding="utf-8")
		proc = subprocess.run([sys.executable, "-B", str(GUARD_SCRIPT), "--heal-test-only-weakening-check", "--lock-file", str(lock),
			"--base-dir", str(base), "--edited-dir", str(edited)], capture_output=True, text=True, check=False)
		assert proc.returncode == guard.EXIT_AUTOMATION_UNGRANTED
		assert "reason=file_deleted path=tests/test_x.py" in proc.stderr


# --- #8956: auto-heal remediation companion paths ---------------------------

_AUTO_HEAL_MARKER = "<!-- auto-heal-remediation:v1 sig=abc -->"
_AUTO_HEAL_PLAN = ("## Files likely to change\n- `ft.games/app.py`\n- `db/contracts/streak_claim_ledger.yml`\n"
	"- `tests/test_streaks_quest_contracts_indexes.py`\n")
_AUTO_HEAL_COMPANIONS = ["db/contracts/streak_claim_ledger.yml", "tests/test_streaks_quest_contracts_indexes.py"]


def _auto_heal_body(*entries: str) -> str:
	return _AUTO_HEAL_MARKER + "\nSlowRoute POST /api/bet remediation.\n\n" + _body(*entries)


def _auto_heal_meta(login: str = PIPELINE, association: str = "NONE", number: int = 42, marker: bool = True) -> dict:
	body = _auto_heal_body("ft.games/app.py") if marker else _body("ft.games/app.py")
	return {"number": number, "user": {"login": login}, "author_association": association, "body": body}


def test_auto_heal_companion_path_shapes() -> None:
	for ok in _AUTO_HEAL_COMPANIONS + ["db/contracts/x.yml", "tests/test_a.py", "db/contracts/_locks.yml",
			"tests/test_streaks-quest.py", "tests/test_a.b.py"]:
		assert guard.is_auto_heal_companion_path(ok), ok
	for bad in ("db/contracts/../x.yml", "db/contracts/sub/x.yml", "tests/sub/test_x.py", "tests/conftest.py",
			"tests/helper.py", "db/contracts/x.yaml", "db/contracts/.x.yml", "ft.games/app.py",
			".github/workflows/x.yml", "scripts/test_x.py", "tests/test_x.sh", "db/contracts/", "", None,
			"tests/test_a.py\n", "db/contracts/x.yml\n"):
		assert not guard.is_auto_heal_companion_path(bad), bad


def test_auto_heal_companions_allowed_requires_pipeline_author_and_marker() -> None:
	body = _auto_heal_body("ft.games/app.py")
	assert guard.auto_heal_companions_allowed(body, PIPELINE, PIPELINE) is True
	assert guard.auto_heal_companions_allowed(body, "maintainer", PIPELINE) is False
	assert guard.auto_heal_companions_allowed(_body("a.py"), PIPELINE, PIPELINE) is False
	assert guard.auto_heal_companions_allowed("<!-- auto-heal-remediation:v1-->", PIPELINE, PIPELINE) is False
	for login in ("", "bad login", "-x", None):
		assert guard.auto_heal_companions_allowed(body, PIPELINE, login) is False, login
		assert guard.auto_heal_companions_allowed(body, login, PIPELINE) is False, login
	assert guard.auto_heal_companions_allowed(None, PIPELINE, PIPELINE) is False


def test_path_in_scope_companions_default_off() -> None:
	allowlist = ["ft.games/app.py"]
	for path in _AUTO_HEAL_COMPANIONS:
		assert not guard.path_in_scope(path, allowlist)
		assert guard.path_in_scope(path, allowlist, allow_auto_heal_companions=True)
	assert not guard.path_in_scope("tests/conftest.py", allowlist, allow_auto_heal_companions=True)
	body = _auto_heal_body("ft.games/app.py")
	staged = ["ft.games/app.py"] + _AUTO_HEAL_COMPANIONS
	assert guard.evaluate(body, staged)[2] == _AUTO_HEAL_COMPANIONS
	assert guard.evaluate(body, staged, allow_auto_heal_companions=True)[0] == guard.STATUS_IN_SCOPE
	# Explicit scopes never get the companions.
	assert guard.evaluate("", staged, allowlist_entries=["ft.games/**"],
		allow_auto_heal_companions=True)[2] == _AUTO_HEAL_COMPANIONS


def test_plan_files_outside_files_touched_auto_heal_companions() -> None:
	body = _auto_heal_body("ft.games/app.py")
	assert guard.plan_files_outside_files_touched(_AUTO_HEAL_PLAN, body, author_login=PIPELINE,
		pipeline_login=PIPELINE) == []
	assert guard.plan_files_outside_files_touched(_AUTO_HEAL_PLAN, body, author_login="maintainer",
		pipeline_login=PIPELINE) == _AUTO_HEAL_COMPANIONS
	assert guard.plan_files_outside_files_touched(_AUTO_HEAL_PLAN, _body("ft.games/app.py"), author_login=PIPELINE,
		pipeline_login=PIPELINE) == _AUTO_HEAL_COMPANIONS
	assert guard.plan_files_outside_files_touched(_AUTO_HEAL_PLAN, body) == _AUTO_HEAL_COMPANIONS
	other = _AUTO_HEAL_PLAN + "- `ft.games/other.py`\n"
	assert guard.plan_files_outside_files_touched(other, body, author_login=PIPELINE,
		pipeline_login=PIPELINE) == ["ft.games/other.py"]
	assert guard.plan_files_outside_files_touched(_AUTO_HEAL_PLAN, body, ["ai:workflow-heal"],
		author_login="maintainer", pipeline_login=PIPELINE) == []


def test_plan_gate_auto_heal_companions() -> None:
	saved = _with_env()
	try:
		code, record = _run_plan_gate_cli(_AUTO_HEAL_PLAN, "true", _auto_heal_meta())
		assert code == 0 and record["decision"] == "approve", record
		assert record.get("auto_heal_companions") is True, record
		# No pipeline login (plan.yml reads it only for protected plans):
		# identity_unavailable makes plan.yml read it once and re-run.
		code, record = _run_plan_gate_cli(_AUTO_HEAL_PLAN, "true", _auto_heal_meta(), login="")
		assert code == guard.EXIT_AUTOMATION_UNGRANTED and record["reason"] == "identity_unavailable", record
		assert record["denied_paths"] == _AUTO_HEAL_COMPANIONS and "auto_heal_companions" not in record
		# A person who copies the marker gets nothing, with or without a login.
		for login in ("", PIPELINE):
			code, record = _run_plan_gate_cli(_AUTO_HEAL_PLAN, "true",
				_auto_heal_meta(login="maintainer", association="OWNER"), login=login)
			if login:
				assert record["reason"] == "plan_files_outside_files_touched", record
				assert record["denied_paths"] == _AUTO_HEAL_COMPANIONS, record
			else:
				# Without a login the marker case asks for identity first; the
				# re-run with the login then holds (case above).
				assert record["reason"] == "identity_unavailable", record
		# An author that can never be the pipeline login holds directly.
		for author in ("", "bad login"):
			code, record = _run_plan_gate_cli(_AUTO_HEAL_PLAN, "true", _auto_heal_meta(login=author), login="")
			assert record["reason"] == "plan_files_outside_files_touched", record
		# A non-companion outside path holds as before, login or not.
		other = _AUTO_HEAL_PLAN + "- `ft.games/other.py`\n"
		for login in ("", PIPELINE):
			code, record = _run_plan_gate_cli(other, "true", _auto_heal_meta(), login=login)
			assert record["reason"] == "plan_files_outside_files_touched", record
			assert "ft.games/other.py" in record["denied_paths"], record
		# The record key marks only approvals that needed the rule: not a hold
		# on a non-companion path, and not a plan with no companion path.
		code, record = _run_plan_gate_cli(_AUTO_HEAL_PLAN + "- `ft.games/other.py`\n", "true", _auto_heal_meta())
		assert record["decision"] == "hold" and "auto_heal_companions" not in record, record
		code, record = _run_plan_gate_cli("## Files likely to change\n- `ft.games/app.py`\n", "true",
			_auto_heal_meta())
		assert code == 0 and "auto_heal_companions" not in record, record
		# Without the marker the record is unchanged.
		code, record = _run_plan_gate_cli(_AUTO_HEAL_PLAN, "true", _auto_heal_meta(marker=False), login="")
		assert record["reason"] == "plan_files_outside_files_touched", record
		assert record["denied_paths"] == _AUTO_HEAL_COMPANIONS, record
	finally:
		_restore_env(saved)


def test_cli_issue_body_mode_auto_heal_companions() -> None:
	with tempfile.TemporaryDirectory() as td:
		tdp = Path(td)
		body_file = tdp / "body.txt"
		body_file.write_text(_auto_heal_body("ft.games/app.py"), encoding="utf-8")
		staged_file = tdp / "staged.txt"
		staged_file.write_text("ft.games/app.py\n" + "\n".join(_AUTO_HEAL_COMPANIONS) + "\n", encoding="utf-8")
		meta_file = tdp / "meta.json"
		meta_file.write_text(json.dumps(_auto_heal_meta()), encoding="utf-8")
		base = [sys.executable, "-B", str(GUARD_SCRIPT), "--issue-body-file", str(body_file), "--staged-file",
			str(staged_file), "--issue-number", "42", "--issue-meta-file", str(meta_file)]
		proc = subprocess.run(base + ["--pipeline-login", PIPELINE], capture_output=True, text=True)
		assert proc.returncode == guard.EXIT_IN_SCOPE, proc.stdout
		proc = subprocess.run(base, capture_output=True, text=True)
		assert proc.returncode == guard.EXIT_OUT_OF_SCOPE, proc.stdout
		proc = subprocess.run(base + ["--pipeline-login", ""], capture_output=True, text=True)
		assert proc.returncode == guard.EXIT_OUT_OF_SCOPE, proc.stdout
		# Another author.
		meta_file.write_text(json.dumps(_auto_heal_meta(login="maintainer", association="OWNER")), encoding="utf-8")
		proc = subprocess.run(base + ["--pipeline-login", PIPELINE], capture_output=True, text=True)
		assert proc.returncode == guard.EXIT_OUT_OF_SCOPE, proc.stdout
		# Metadata for a different issue number.
		meta_file.write_text(json.dumps(_auto_heal_meta(number=43)), encoding="utf-8")
		proc = subprocess.run(base + ["--pipeline-login", PIPELINE], capture_output=True, text=True)
		assert proc.returncode == guard.EXIT_OUT_OF_SCOPE, proc.stdout
		# Malformed metadata fails closed.
		meta_file.write_text("{not json", encoding="utf-8")
		proc = subprocess.run(base + ["--pipeline-login", PIPELINE], capture_output=True, text=True)
		assert proc.returncode == guard.EXIT_OUT_OF_SCOPE, proc.stdout
		# Explicit --allowlist-file scopes never get the companions.
		meta_file.write_text(json.dumps(_auto_heal_meta()), encoding="utf-8")
		allow_file = tdp / "allow.txt"
		allow_file.write_text("ft.games/**\n", encoding="utf-8")
		proc = subprocess.run([sys.executable, "-B", str(GUARD_SCRIPT), "--allowlist-file", str(allow_file),
			"--staged-file", str(staged_file), "--issue-number", "42", "--issue-meta-file", str(meta_file),
			"--pipeline-login", PIPELINE], capture_output=True, text=True)
		assert proc.returncode == guard.EXIT_OUT_OF_SCOPE, proc.stdout


def test_implement_scope_callers_pass_auto_heal_identity() -> None:
	args = '--issue-meta-file "${ISSUE_META_FILE:-}" --pipeline-login "${IMPLEMENT_SCOPE_PIPELINE_LOGIN:-}"'
	for path in (IMPLEMENT, IMPLEMENT_COMMIT_SCRIPT):
		text = expanded_implement_text() if path == IMPLEMENT else path.read_text(encoding="utf-8")
		start = text.index('"${scope_guard_extra_args[@]}" \\')
		assert args in text[start:start + 300], path
	prepush = (REPO_ROOT / "scripts" / "implement_step_prepush_test_gate.sh").read_text(encoding="utf-8")
	start = prepush.index("implement_prepush_test_gate_narrow_allow_list()")
	window = prepush[start:prepush.index("--check-automation-paths", start)]
	assert '--issue-body-file "${ISSUE_BODY_FILE:-/dev/null}"' in window and args in window
	text = expanded_implement_text()
	export = 'echo "IMPLEMENT_SCOPE_PIPELINE_LOGIN=${pipeline_login}" >> "$GITHUB_ENV"'
	assert text.count(export) == 1
	check = 'if [[ "${pipeline_login}" =~ ^[A-Za-z0-9][A-Za-z0-9-]*(\\[bot\\])?$ ]]; then'
	assert text.index(check) < text.index(export) < text.index(check) + len(check) + 120


def test_automation_grant_github_ai_entries_are_exact_literals() -> None:
	"""#9920: the plan grant for .github/ai/ writes reads only exact literal paths."""
	meta = {"number": 42, "user": {"login": "maintainer"}, "author_association": "OWNER",
		"body": _body(".github/ai/x.json", ".github/ai/*.json", ".github/ai/", ".github/ai/../y.json",
			".github/ai/[ab].json", ".github/ai/sub/?.json")}
	grant = guard.build_automation_grant(meta, "pipeline[bot]")
	assert grant["trusted"] is True and grant["open"] is False
	assert grant["paths"] == [".github/ai/x.json"]
	# An open, pipeline-authored grant lists no path at all.
	open_meta = dict(meta, user={"login": "pipeline[bot]"}, author_association="NONE",
		body="mentions .github/ai/x.json without a block")
	open_grant = guard.build_automation_grant(open_meta, "pipeline[bot]")
	assert open_grant["open"] is True and open_grant["paths"] == []
	# An untrusted author's list grants nothing.
	assert guard.build_automation_grant(dict(meta, author_association="NONE"), "pipeline[bot]")["paths"] == []


# --------------------------------------------------------------------------
# Auto-heal remediation no-code guard
# --------------------------------------------------------------------------

REMEDIATION_BODY = "<!-- auto-heal-remediation:v1 route=/api/slow -->\nFix the slow route.\n"
REMEDIATION_FINAL_BODY = ("<!-- auto-heal-remediation:v1 source_issue=6573 route=/api/slow -->\nFix the slow route.\n\n"
	"## Final automated attempt\n\nIf neither points to a cause in code, say so in the plan.\n")
REMEDIATION_FINAL_META = {"number": 77, "user": {"login": "workflow-bot"}, "body": REMEDIATION_FINAL_BODY}
REMEDIATION_SOURCE_JSON = {"number": 6573, "state": "open", "labels": [{"name": "ai:auto-heal-source"}]}
REPORT_SCRIPT_FOR_REMEDIATION = REPO_ROOT / "scripts" / "workflow_failure_heal_report.sh"


def test_remediation_body_marker_must_open_an_unfenced_line() -> None:
	assert guard.is_auto_heal_remediation_body(REMEDIATION_BODY)
	assert guard.is_auto_heal_remediation_body("﻿\n  \n<!-- auto-heal-remediation:v1 -->\nx")
	assert guard.is_auto_heal_remediation_body("<!-- auto-heal-remediation:v1-->")
	# A re-issue that copies the body under its own header keeps the marker.
	assert guard.is_auto_heal_remediation_body("Re-issue header\n\n" + REMEDIATION_BODY + "\n---\nRe-issued from #5\n")
	assert guard.is_auto_heal_remediation_body("```\ncode\n```\n" + REMEDIATION_BODY)
	# Quoted, backticked, mid-sentence, indented code or fenced: not a remediation.
	assert not guard.is_auto_heal_remediation_body("> " + REMEDIATION_BODY)
	assert not guard.is_auto_heal_remediation_body("The marker `<!-- auto-heal-remediation:v1 ` is copied.\n")
	assert not guard.is_auto_heal_remediation_body("See <!-- auto-heal-remediation:v1 --> here\n")
	assert not guard.is_auto_heal_remediation_body("    <!-- auto-heal-remediation:v1 -->\n")
	assert not guard.is_auto_heal_remediation_body("```md\n" + REMEDIATION_BODY + "```\nExample above.\n")
	assert not guard.is_auto_heal_remediation_body("````\n```\n" + REMEDIATION_BODY + "````\n")
	assert not guard.is_auto_heal_remediation_body("~~~\n" + REMEDIATION_BODY)
	assert not guard.is_auto_heal_remediation_body("<!-- auto-heal-remediation:v10 -->")
	assert not guard.is_auto_heal_remediation_body("<!-- auto-heal-remediation:v1x -->")
	assert not guard.is_auto_heal_remediation_body("")
	assert not guard.is_auto_heal_remediation_body(None)


def test_remediation_non_code_path_shapes() -> None:
	for path in ("README.md", "./README.md", "src/notes/DESIGN.MD", "tests/test_a.py", "tests/unit/deep/x.js",
			"docs/guide.txt", "changelog.d/1-a.md", "agents.d/1-a.md", "db/contracts/users.yml"):
		assert guard.is_remediation_non_code_path(path), path
	for path in ("app/routes.py", "src/tests/test_a.py", "db/migrate.py", "testsuite/x.py", "docs", "tests",
			"README.mdx", "", "/tests/x.py", "tests/../app.py", '"tests/\\303\\251.py"', None, 7):
		assert not guard.is_remediation_non_code_path(path), path


def test_remediation_no_code_evaluation() -> None:
	blocked = guard.evaluate_remediation_no_code(REMEDIATION_BODY, ["README.md", "tests/test_a.py"])
	assert blocked == {"outcome": "block", "reason": "no_code_change", "count": 2, "paths": ["README.md", "tests/test_a.py"],
		"final_attempt": False}
	final = guard.evaluate_remediation_no_code(REMEDIATION_FINAL_BODY, ["README.md"])
	assert final["outcome"] == "block" and final["final_attempt"] is True
	assert guard.evaluate_remediation_no_code(REMEDIATION_FINAL_BODY, ["app.py"])["final_attempt"] is True
	assert guard.evaluate_remediation_no_code("## Final automated attempt\n", ["README.md"])["final_attempt"] is False
	cases = [
		(REMEDIATION_BODY, ["README.md", "app/routes.py"], "code_changed"),
		(REMEDIATION_BODY, [], "no_paths"),
		(REMEDIATION_BODY, None, "no_paths"),
		("Ordinary issue.\n", ["README.md"], "not_remediation"),
		(None, ["README.md"], "not_remediation"),
	]
	for body, paths, reason in cases:
		record = guard.evaluate_remediation_no_code(body, paths)
		assert record["outcome"] == "allow" and record["reason"] == reason, (body, paths, record)
		assert record["final_attempt"] is False, (body, paths, record)


def test_remediation_final_attempt_heading_detection() -> None:
	heading = "## Final automated attempt"
	assert guard.is_auto_heal_final_attempt_body(REMEDIATION_FINAL_BODY)
	for variant in (heading, "   " + heading, heading + " ##", heading + "  "):
		assert guard.is_auto_heal_final_attempt_body(REMEDIATION_BODY + "\n" + variant + "\nx\n"), variant
	# A fence earlier in the body that closes does not hide a later heading.
	assert guard.is_auto_heal_final_attempt_body(REMEDIATION_BODY + "```\ncode\n```\n" + heading + "\n")
	not_final = [
		REMEDIATION_BODY,
		REMEDIATION_BODY + "```\n" + heading + "\n```\n",
		REMEDIATION_BODY + "~~~md\n" + heading + "\n",
		REMEDIATION_BODY + "> " + heading + "\n",
		REMEDIATION_BODY + "    " + heading + "\n",
		REMEDIATION_BODY + "See `" + heading + "` in the template.\n",
		REMEDIATION_BODY + "### Final automated attempt\n",
		REMEDIATION_BODY + "## final automated attempt\n",
		REMEDIATION_BODY + "## Final automated attempt notes\n",
		# The heading without the remediation marker is not a final attempt.
		"Ordinary issue\n\n" + heading + "\n",
		"```\n" + REMEDIATION_BODY + "```\n" + heading + "\n",
		"",
		None,
	]
	for body in not_final:
		assert not guard.is_auto_heal_final_attempt_body(body), body


def test_remediation_final_attempt_source_trust() -> None:
	meta = dict(REMEDIATION_FINAL_META)
	act = guard.remediation_final_attempt_source(REMEDIATION_FINAL_BODY, meta, "workflow-bot", "77")
	assert act == {"outcome": "act", "reason": "trusted", "source_issue": 6573}
	assert guard.remediation_final_attempt_source(REMEDIATION_FINAL_BODY, meta, "workflow-bot", 77)["outcome"] == "act"
	fenced_source = ("<!-- auto-heal-remediation:v1 route=/api/slow -->\n```\n"
		"<!-- auto-heal-remediation:v1 source_issue=6573 -->\n```\n## Final automated attempt\n")
	two_sources = ("<!-- auto-heal-remediation:v1 source_issue=6573 -->\n"
		"<!-- auto-heal-remediation:v1 source_issue=6574 -->\n## Final automated attempt\n")
	same_twice = ("<!-- auto-heal-remediation:v1 source_issue=6573 -->\n"
		"<!-- auto-heal-remediation:v1 source_issue=6573 -->\n## Final automated attempt\n")
	self_ref = "<!-- auto-heal-remediation:v1 source_issue=77 -->\n## Final automated attempt\n"
	mid_line = ("<!-- auto-heal-remediation:v1 route=/x -->\nsee source_issue=6573\n## Final automated attempt\n")
	bad_value = "<!-- auto-heal-remediation:v1 source_issue=06573 -->\n## Final automated attempt\n"
	cases = [
		(REMEDIATION_BODY, meta, "workflow-bot", "77", "not_final_attempt"),
		(REMEDIATION_FINAL_BODY, None, "workflow-bot", "77", "meta_unreadable"),
		(REMEDIATION_FINAL_BODY, ["x"], "workflow-bot", "77", "meta_unreadable"),
		(REMEDIATION_FINAL_BODY, dict(meta, number=78), "workflow-bot", "77", "issue_mismatch"),
		(REMEDIATION_FINAL_BODY, meta, "workflow-bot", "", "issue_mismatch"),
		(REMEDIATION_FINAL_BODY, dict(meta, user={"login": "someone-else"}), "workflow-bot", "77", "untrusted_author"),
		(REMEDIATION_FINAL_BODY, dict(meta, user=None), "workflow-bot", "77", "untrusted_author"),
		(REMEDIATION_FINAL_BODY, meta, "", "77", "untrusted_author"),
		(REMEDIATION_FINAL_BODY, meta, "bad login!", "77", "untrusted_author"),
		(fenced_source, meta, "workflow-bot", "77", "no_source_issue"),
		(mid_line, meta, "workflow-bot", "77", "no_source_issue"),
		(bad_value, meta, "workflow-bot", "77", "no_source_issue"),
		(two_sources, meta, "workflow-bot", "77", "ambiguous_source_issue"),
		(self_ref, meta, "workflow-bot", "77", "self_reference"),
	]
	for body, issue_meta, login, number, reason in cases:
		record = guard.remediation_final_attempt_source(body, issue_meta, login, number)
		assert record == {"outcome": "refuse", "reason": reason, "source_issue": None}, (reason, record)
	assert guard.remediation_final_attempt_source(same_twice, meta, "workflow-bot", "77")["source_issue"] == 6573
	# CLI: always exit 0, one JSON line; unreadable files refuse.
	with tempfile.TemporaryDirectory() as td:
		tdp = Path(td)
		(tdp / "body.txt").write_text(REMEDIATION_FINAL_BODY, encoding="utf-8")
		(tdp / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
		(tdp / "bad.json").write_text("{not json", encoding="utf-8")
		for meta_file, expected in (("meta.json", "act"), ("bad.json", "refuse"), ("missing.json", "refuse")):
			proc = subprocess.run([sys.executable, str(GUARD_SCRIPT), "--remediation-final-attempt-source",
				"--issue-body-file", str(tdp / "body.txt"), "--issue-meta-file", str(tdp / meta_file),
				"--pipeline-login", "workflow-bot", "--issue-number", "77"],
				capture_output=True, text=True, check=False, stdin=subprocess.DEVNULL)
			assert proc.returncode == 0, proc.stderr
			assert json.loads(proc.stdout)["outcome"] == expected, (meta_file, proc.stdout)


def _run_remediation_cli(body: str | None, staged: list[str] | None) -> tuple[int, dict]:
	with tempfile.TemporaryDirectory() as td:
		tdp = Path(td)
		args = [sys.executable, str(GUARD_SCRIPT), "--remediation-no-code-check"]
		if body is not None:
			(tdp / "body.txt").write_text(body, encoding="utf-8")
			args += ["--issue-body-file", str(tdp / "body.txt")]
		else:
			args += ["--issue-body-file", str(tdp / "missing.txt")]
		if staged is not None:
			(tdp / "staged.txt").write_text("\n".join(staged) + "\n", encoding="utf-8")
			args += ["--staged-file", str(tdp / "staged.txt")]
		proc = subprocess.run(args, capture_output=True, text=True, check=False, stdin=subprocess.DEVNULL)
		return proc.returncode, json.loads(proc.stdout)


def test_remediation_no_code_cli_exit_codes() -> None:
	assert guard.EXIT_REMEDIATION_NO_CODE == 40
	code, record = _run_remediation_cli(REMEDIATION_BODY, ["docs/a.md", "tests/test_a.py"])
	assert code == 40 and record["reason"] == "no_code_change"
	code, record = _run_remediation_cli(REMEDIATION_BODY, ["docs/a.md", "app.py"])
	assert code == 0 and record["reason"] == "code_changed"
	# Fail open: unreadable body, or no path list.
	code, record = _run_remediation_cli(None, ["docs/a.md"])
	assert code == 0 and record["reason"] == "not_remediation"
	code, record = _run_remediation_cli(REMEDIATION_BODY, None)
	assert code == 0 and record["reason"] == "no_paths"


def _remediation_fragment() -> str:
	lines = _implement_commit_text().splitlines()
	start_idx = lines.index("# >>> auto-heal remediation no-code guard (commit) >>>")
	end_idx = lines.index("# <<< auto-heal remediation no-code guard (commit) <<<")
	return "\n".join(lines[start_idx : end_idx + 1])


def _run_remediation_fragment(body: str | None, staged: list[str], *, extra_env: dict | None = None,
		with_helper: bool = True) -> tuple[int, str, str]:
	with tempfile.TemporaryDirectory() as td:
		tdp = Path(td)
		(tdp / "scripts").mkdir()
		if with_helper:
			shutil.copy(GUARD_SCRIPT, tdp / "scripts" / "files_touched_scope_guard.py")
		git_env = {
			key: value
			for key, value in os.environ.items()
			if key not in {"BASH_ENV", "ENV", "WORKSPACE_PATH", "GIT_DIR", "GIT_INDEX_FILE", "GIT_PREFIX", "GIT_WORK_TREE",
				"GIT_COMMON_DIR", "REMEDIATION_NO_CODE_GUARD_ENABLED", "HEAL_ROUTE", "IMPLEMENT_STAGED_SUPPORT_RUN_DIR",
				"PRIOR_PR_BASELINE_BRANCH"}
		}
		subprocess.run(["git", "init", "-q"], cwd=tdp, check=True, env=git_env)
		for rel in staged:
			path = tdp / rel
			path.parent.mkdir(parents=True, exist_ok=True)
			path.write_text("x\n", encoding="utf-8")
			subprocess.run(["git", "add", "--", rel], cwd=tdp, check=True, env=git_env)
		gh_output = tdp / "gh_output.txt"
		gh_output.write_text("", encoding="utf-8")
		env = dict(git_env)
		env.update({"GITHUB_OUTPUT": str(gh_output), "TMPDIR": str(tdp), "ISSUE_NUMBER": "77"})
		if body is not None:
			(tdp / "issue_body.txt").write_text(body, encoding="utf-8")
			env["ISSUE_BODY_FILE"] = str(tdp / "issue_body.txt")
		env.update(extra_env or {})
		proc = subprocess.run(["bash", "-c", "set -euo pipefail\n" + _remediation_fragment() + "\necho FRAGMENT_CONTINUED\n"],
			cwd=tdp, env=env, capture_output=True, text=True, check=False)
		return proc.returncode, proc.stdout + proc.stderr, gh_output.read_text(encoding="utf-8")


def test_remediation_fragment_blocks_docs_and_tests_only_change() -> None:
	code, out, gh_output = _run_remediation_fragment(REMEDIATION_BODY, ["README.md", "tests/test_route.py"])
	assert code == 1, out
	assert "FRAGMENT_CONTINUED" not in out
	assert "IMPLEMENT_REMEDIATION_NO_CODE_GUARD outcome=block reason=no_code_change issue=77 count=2" in out
	assert "scope_violation_blocked=remediation-no-code\n" in gh_output
	assert "scope_violation_count=2\n" in gh_output
	assert "scope_violation_files<<__SVF_EOF__\nREADME.md\ntests/test_route.py\n__SVF_EOF__\n" in gh_output
	# Nothing else is written, and did_commit is never set on this path.
	assert "did_commit" not in gh_output and "scope_violation_allowlist" not in gh_output


def test_remediation_fragment_final_attempt_emits_no_cause_value() -> None:
	code, out, gh_output = _run_remediation_fragment(REMEDIATION_FINAL_BODY, ["README.md", "tests/test_route.py"])
	assert code == 1, out
	assert "FRAGMENT_CONTINUED" not in out
	assert "IMPLEMENT_REMEDIATION_NO_CODE_GUARD outcome=block reason=no_code_change issue=77 count=2 final_attempt=true" in out
	assert "scope_violation_blocked=remediation-no-cause-in-code\n" in gh_output
	assert "scope_violation_blocked=remediation-no-code\n" not in gh_output
	assert "scope_violation_count=2\n" in gh_output
	assert "scope_violation_files<<__SVF_EOF__\nREADME.md\ntests/test_route.py\n__SVF_EOF__\n" in gh_output
	assert "did_commit" not in gh_output
	# Earlier attempts keep the remediation-no-code value.
	code, out, gh_output = _run_remediation_fragment(REMEDIATION_BODY, ["README.md"])
	assert code == 1, out
	assert "count=1 final_attempt=false" in out
	assert "scope_violation_blocked=remediation-no-code\n" in gh_output
	# A heading inside a fence is not a final attempt.
	code, out, gh_output = _run_remediation_fragment(REMEDIATION_BODY + "```\n## Final automated attempt\n```\n", ["README.md"])
	assert code == 1, out
	assert "scope_violation_blocked=remediation-no-code\n" in gh_output
	# A final attempt that changed code is still allowed.
	code, out, gh_output = _run_remediation_fragment(REMEDIATION_FINAL_BODY, ["README.md", "app/route.py"])
	assert code == 0 and "outcome=allow reason=code_changed" in out and gh_output == ""


def test_remediation_fragment_blocks_non_ascii_doc_only_change() -> None:
	# core.quotePath=false keeps the name literal; a C-quoted name would read as code.
	code, out, gh_output = _run_remediation_fragment(REMEDIATION_BODY, ["docs/caf\u00e9.md", "tests/test_na\u00efve.py"])
	assert code == 1, out
	assert "outcome=block reason=no_code_change issue=77 count=2" in out
	assert "docs/caf\u00e9.md" in gh_output and "\\303" not in gh_output


def test_remediation_fragment_allows_and_fails_open() -> None:
	cases = [
		# (body, staged, extra_env, with_helper, expected log text)
		(REMEDIATION_BODY, ["README.md", "app/route.py"], {}, True, "outcome=allow reason=code_changed"),
		("Ordinary issue\n", ["README.md"], {}, True, "outcome=allow reason=not_remediation"),
		("```\n" + REMEDIATION_BODY + "```\n", ["README.md"], {}, True, "outcome=allow reason=not_remediation"),
		(REMEDIATION_BODY, ["README.md"], {"PRIOR_PR_BASELINE_BRANCH": "ai/issue-5"}, True, "outcome=allow reason=prior_pr_baseline"),
		(REMEDIATION_BODY, ["README.md"], {"TMPDIR": "/nonexistent-remediation-tmp"}, True, "failed open (helper exit 126)"),
		(REMEDIATION_BODY, ["README.md"], {"REMEDIATION_NO_CODE_GUARD_ENABLED": "false"}, True, "guard disabled"),
		(REMEDIATION_BODY, ["README.md"], {"HEAL_ROUTE": "true"}, True, "FRAGMENT_CONTINUED"),
		(None, ["README.md"], {}, True, "FRAGMENT_CONTINUED"),
		(REMEDIATION_BODY, [], {}, True, "FRAGMENT_CONTINUED"),
		(REMEDIATION_BODY, ["README.md"], {}, False, "failed open (helper exit 127)"),
	]
	for body, staged, extra_env, with_helper, expected in cases:
		code, out, gh_output = _run_remediation_fragment(body, staged, extra_env=extra_env, with_helper=with_helper)
		assert code == 0, (expected, out)
		assert expected in out, (expected, out)
		assert "FRAGMENT_CONTINUED" in out
		assert gh_output == "", (expected, gh_output)


def test_remediation_fragment_fails_open_on_helper_crash() -> None:
	with tempfile.TemporaryDirectory() as td:
		broken = Path(td) / "files_touched_scope_guard.py"
		broken.write_text("raise SystemExit(3)\n", encoding="utf-8")
		code, out, gh_output = _run_remediation_fragment(REMEDIATION_BODY, ["README.md"],
			extra_env={"IMPLEMENT_STAGED_SUPPORT_RUN_DIR": td})
	assert code == 0, out
	assert "failed open (helper exit 3)" in out and "outcome=allow reason=helper_error" in out
	assert gh_output == ""


def test_remediation_guard_runs_after_scope_guard_and_before_commit() -> None:
	text = _implement_commit_text()
	scope_end = text.index("# <<< files_touched scope-enforcement guard (commit) <<<")
	start = text.index("# >>> auto-heal remediation no-code guard (commit) >>>")
	commit = text.index('git commit -m "AI implementation for issue #${ISSUE_NUMBER}"')
	assert scope_end < start < commit
	implement = _implement_text()
	step = implement[implement.index("        id: commit_changes\n"):]
	step = step[: step.index("      - name: ")]
	assert "REMEDIATION_NO_CODE_GUARD_ENABLED: ${{ vars.REMEDIATION_NO_CODE_GUARD_ENABLED || 'true' }}" in step
	# A failed baseline checkout falls back to the default ref, so the skip must not apply.
	assert "PRIOR_PR_BASELINE_BRANCH: ${{ steps.checkout_baseline.outcome == 'success' && steps.baseline_refctx.outputs.branch || '' }}" in step


_HANDLER_GH_STUB = r"""#!/usr/bin/env bash
printf '%s\n' "$*" >> "${GH_STUB_LOG}"
if [ "$1 $2" = "issue comment" ]; then
	comment_issue="$3"
	while [ "$#" -gt 0 ]; do
		if [ "$1" = "--body-file" ]; then
			cat "$2" > "${GH_STUB_COMMENT}"
			cat "$2" > "${GH_STUB_COMMENT}.${comment_issue}"
		fi
		shift
	done
	exit 0
fi
if [ "$1 $2" = "issue view" ]; then
	case "$*" in
		*"--json state"*) printf '%s\n' "${GH_STUB_VIEW_STATE:-OPEN}"; exit 0 ;;
	esac
	printf 'ai:scope-blocked\n'
	exit 0
fi
if [ "$1" = "api" ]; then
	if [ -n "${GH_STUB_SOURCE_JSON:-}" ]; then
		printf '%s\n' "${GH_STUB_SOURCE_JSON}"
		exit 0
	fi
	exit 1
fi
if [ "$1 $2" = "issue close" ]; then
	exit "${GH_STUB_CLOSE_RC:-0}"
fi
exit 0
"""


def _run_guard_handler(reason: str, files: str, count: str, allowlist: str = "", *, body: str | None = None,
		meta: dict | None = None, pipeline_login: str = "", with_helper: bool = False,
		source_json: dict | None = None, close_rc: int = 0, view_state: str = "OPEN",
		comments_out: dict | None = None, grant: dict | None = None) -> tuple[int, str, str, str]:
	"""Run the guard handler against a gh stub.

	``body``/``meta``/``pipeline_login``/``with_helper`` set up the issue
	snapshot and the trusted staged-support copy the remediation-no-cause-in-code
	branch reads; ``source_json`` answers the source-issue read; ``comments_out``
	receives every posted comment keyed by issue number. ``grant`` writes the
	automation-path grant file the identity_unavailable requeue reads (#12370);
	without it ``AUTOMATION_PATH_GRANT_FILE`` points at a missing file.
	"""
	with tempfile.TemporaryDirectory() as td:
		tdp = Path(td)
		(tdp / "bin").mkdir()
		stub = tdp / "bin" / "gh"
		stub.write_text(_HANDLER_GH_STUB, encoding="utf-8")
		stub.chmod(0o755)
		shutil.copy(IMPLEMENT_GUARD_HANDLER, tdp / "implement_handle_guard_block.sh")
		env = {
			"PATH": f"{tdp / 'bin'}{os.pathsep}{os.environ.get('PATH', '')}",
			"HOME": str(tdp), "TMPDIR": str(tdp), "RUNNER_TEMP": str(tdp),
			"GH_STUB_LOG": str(tdp / "gh.log"), "GH_STUB_COMMENT": str(tdp / "comment.md"),
			"GITHUB_REPOSITORY": "octo/consumer", "GITHUB_RUN_ID": "4242", "ISSUE_NUMBER": "77",
			"SVB_REASON": reason, "SVB_FILES": files, "SVB_COUNT": count, "SVB_ALLOWLIST": allowlist,
			"GH_STUB_CLOSE_RC": str(close_rc), "GH_STUB_VIEW_STATE": view_state,
		}
		if body is not None:
			(tdp / "issue_body.txt").write_text(body, encoding="utf-8")
			env["ISSUE_BODY_FILE"] = str(tdp / "issue_body.txt")
		if meta is not None:
			(tdp / "issue_meta.json").write_text(json.dumps(meta), encoding="utf-8")
			env["ISSUE_META_FILE"] = str(tdp / "issue_meta.json")
		if pipeline_login:
			env["IMPLEMENT_SCOPE_PIPELINE_LOGIN"] = pipeline_login
		if with_helper:
			(tdp / "staged_support").mkdir()
			shutil.copy(GUARD_SCRIPT, tdp / "staged_support" / "files_touched_scope_guard.py")
			env["IMPLEMENT_STAGED_SUPPORT_RUN_DIR"] = str(tdp / "staged_support")
		if source_json is not None:
			env["GH_STUB_SOURCE_JSON"] = json.dumps(source_json)
		env["AUTOMATION_PATH_GRANT_FILE"] = str(tdp / "automation_path_grant.json")
		if grant is not None:
			(tdp / "automation_path_grant.json").write_text(json.dumps(grant), encoding="utf-8")
		proc = subprocess.run(["bash", str(tdp / "implement_handle_guard_block.sh")], cwd=tdp, env=env,
			capture_output=True, text=True, check=False)
		comment = (tdp / "comment.md").read_text(encoding="utf-8") if (tdp / "comment.md").exists() else ""
		log = (tdp / "gh.log").read_text(encoding="utf-8") if (tdp / "gh.log").exists() else ""
		if comments_out is not None:
			for per_issue in tdp.glob("comment.md.*"):
				comments_out[per_issue.name.rsplit(".", 1)[-1]] = per_issue.read_text(encoding="utf-8")
		return proc.returncode, proc.stdout + proc.stderr, comment, log


def test_guard_handler_no_cause_hands_off_to_source_review() -> None:
	comments: dict = {}
	code, out, _comment, log = _run_guard_handler("remediation-no-cause-in-code", "README.md\ntests/test_route.py", "2",
		body=REMEDIATION_FINAL_BODY, meta=REMEDIATION_FINAL_META, pipeline_login="workflow-bot", with_helper=True,
		source_json=REMEDIATION_SOURCE_JSON, comments_out=comments)
	assert code == 1, out
	assert "IMPLEMENT_REMEDIATION_NO_CAUSE outcome=handed_off issue=77 source=6573" in out
	assert "fallback_park" not in out
	assert "api repos/octo/consumer/issues/6573" in log
	assert "issue edit 6573 --repo octo/consumer --add-label auto-heal:human-review" in log
	assert "issue close 77 --repo octo/consumer --reason not planned" in log
	# Label the source, then close, then comment.
	assert log.index("--add-label auto-heal:human-review") < log.index("issue close 77") < log.index("issue comment")
	assert log.count("issue comment 6573 ") == 1 and log.count("issue comment 77 ") == 1
	assert log.count("issue comment") == 2
	assert "ai:scope-blocked" not in log and "ai:needs-human" not in log
	assert "label edit auto-heal:human-review" not in log
	assert set(comments) == {"6573", "77"}
	source_comment = comments["6573"]
	assert "#77" in source_comment and "actions/runs/4242" in source_comment
	assert source_comment.splitlines()[-1] == "<!-- auto-heal-human-review:v1 source=6573 remediation=77 run=4242 -->"
	remediation_comment = comments["77"]
	assert "closed as not planned" in remediation_comment and "#6573" in remediation_comment
	assert "README.md\ntests/test_route.py" in remediation_comment
	for text in comments.values():
		assert "ai:guard-rejection:v1" not in text and "ai:scope-blocked" not in text
	# No Telegram send on this path, even with credentials present.
	assert "api.telegram.org" not in out


def test_guard_handler_no_cause_untrusted_marker_falls_back_to_park() -> None:
	import re

	def writes(gh_log: str) -> list[str]:
		# Temp paths differ per run; the read of the source issue is not a write.
		return [re.sub(r"--body-file \S+", "--body-file <tmp>", line) for line in gh_log.splitlines()
			if not line.startswith("api ")]

	_code, _out, park_comment, park_log = _run_guard_handler("remediation-no-code", "README.md", "1")
	cases = [
		("untrusted_author", dict(body=REMEDIATION_FINAL_BODY, meta=dict(REMEDIATION_FINAL_META, user={"login": "mallory"}),
			pipeline_login="workflow-bot", with_helper=True, source_json=REMEDIATION_SOURCE_JSON)),
		("helper_missing", dict(body=REMEDIATION_FINAL_BODY, meta=REMEDIATION_FINAL_META, pipeline_login="workflow-bot",
			with_helper=False, source_json=REMEDIATION_SOURCE_JSON)),
		("issue_snapshot_missing", dict(pipeline_login="workflow-bot", with_helper=True, source_json=REMEDIATION_SOURCE_JSON)),
		("not_final_attempt", dict(body=REMEDIATION_BODY, meta=REMEDIATION_FINAL_META, pipeline_login="workflow-bot",
			with_helper=True, source_json=REMEDIATION_SOURCE_JSON)),
		("source_not_auto_heal", dict(body=REMEDIATION_FINAL_BODY, meta=REMEDIATION_FINAL_META, pipeline_login="workflow-bot",
			with_helper=True, source_json=dict(REMEDIATION_SOURCE_JSON, labels=[]))),
		("source_closed", dict(body=REMEDIATION_FINAL_BODY, meta=REMEDIATION_FINAL_META, pipeline_login="workflow-bot",
			with_helper=True, source_json=dict(REMEDIATION_SOURCE_JSON, state="closed"))),
		("source_is_pr", dict(body=REMEDIATION_FINAL_BODY, meta=REMEDIATION_FINAL_META, pipeline_login="workflow-bot",
			with_helper=True, source_json=dict(REMEDIATION_SOURCE_JSON, pull_request={"url": "x"}))),
		("source_read_failed", dict(body=REMEDIATION_FINAL_BODY, meta=REMEDIATION_FINAL_META, pipeline_login="workflow-bot",
			with_helper=True)),
	]
	for reason, kwargs in cases:
		comments: dict = {}
		code, out, comment, log = _run_guard_handler("remediation-no-cause-in-code", "README.md", "1",
			comments_out=comments, **kwargs)
		assert code == 1, (reason, out)
		assert f"IMPLEMENT_REMEDIATION_NO_CAUSE outcome=fallback_park reason={reason} issue=77" in out, (reason, out)
		# Today's park, unchanged: same comment and the same gh writes.
		assert comment == park_comment, reason
		park_writes = writes(log)
		assert park_writes == writes(park_log), (reason, log)
		# The source issue is never written to.
		assert "6573" not in "\n".join(park_writes), (reason, log)
		assert "auto-heal:human-review" not in log and "issue close" not in log, reason
		assert set(comments) == {"77"}, reason
	# A close failure after the source is labelled also falls back to the park.
	code, out, comment, log = _run_guard_handler("remediation-no-cause-in-code", "README.md", "1",
		body=REMEDIATION_FINAL_BODY, meta=REMEDIATION_FINAL_META, pipeline_login="workflow-bot", with_helper=True,
		source_json=REMEDIATION_SOURCE_JSON, close_rc=1)
	assert code == 1, out
	assert "outcome=fallback_park reason=close_failed issue=77 source=6573" in out
	assert comment == park_comment
	assert "--add-label ai:scope-blocked" in log and log.count("issue comment") == 1
	# The source label added before the failed close is taken back off.
	assert "issue edit 6573 --repo octo/consumer --remove-label auto-heal:human-review" in log
	assert log.index("issue close 77") < log.index("--remove-label auto-heal:human-review")
	# A label the source already had before this run is kept when the close fails.
	labelled_source = dict(REMEDIATION_SOURCE_JSON,
		labels=[{"name": "ai:auto-heal-source"}, {"name": "auto-heal:human-review"}])
	code, out, comment, log = _run_guard_handler("remediation-no-cause-in-code", "README.md", "1",
		body=REMEDIATION_FINAL_BODY, meta=REMEDIATION_FINAL_META, pipeline_login="workflow-bot", with_helper=True,
		source_json=labelled_source, close_rc=1)
	assert code == 1, out
	assert "outcome=fallback_park reason=close_failed issue=77 source=6573" in out
	assert comment == park_comment
	assert "--remove-label auto-heal:human-review" not in log
	# A close GitHub applied but whose response was lost: the state re-read sees
	# CLOSED as not planned, so the hand-off completes and the source label stays.
	comments: dict = {}
	code, out, _comment, log = _run_guard_handler("remediation-no-cause-in-code", "README.md", "1",
		body=REMEDIATION_FINAL_BODY, meta=REMEDIATION_FINAL_META, pipeline_login="workflow-bot", with_helper=True,
		source_json=REMEDIATION_SOURCE_JSON, close_rc=1, view_state="CLOSED:NOT_PLANNED", comments_out=comments)
	assert code == 1, out
	assert "IMPLEMENT_REMEDIATION_NO_CAUSE outcome=handed_off issue=77 source=6573" in out
	assert "issue view 77 --repo octo/consumer --json state,stateReason" in log
	assert "--remove-label auto-heal:human-review" not in log and "ai:scope-blocked" not in log
	assert set(comments) == {"6573", "77"}
	# Closed by someone else with another reason: not this handler's outcome, so
	# it stays close_failed, undoes the source label and parks.
	code, out, comment, log = _run_guard_handler("remediation-no-cause-in-code", "README.md", "1",
		body=REMEDIATION_FINAL_BODY, meta=REMEDIATION_FINAL_META, pipeline_login="workflow-bot", with_helper=True,
		source_json=REMEDIATION_SOURCE_JSON, close_rc=1, view_state="CLOSED:COMPLETED")
	assert code == 1, out
	assert "outcome=fallback_park reason=close_failed issue=77 source=6573" in out
	assert comment == park_comment
	assert "issue edit 6573 --repo octo/consumer --remove-label auto-heal:human-review" in log


def test_guard_handler_parks_remediation_no_code_with_one_comment() -> None:
	import base64

	import unblock_ledger

	code, out, comment, log = _run_guard_handler("remediation-no-code", "README.md\ntests/test_route.py", "2")
	assert code == 1, out
	lines = comment.splitlines()
	assert lines[0] == "🚨 **Auto-heal remediation guard rejected this implementation run: no code change.**"
	assert lines[0] in unblock_ledger.GUARD_REJECTION_HEADERS
	assert "no pull request was opened" in comment
	assert "README.md\ntests/test_route.py" in comment
	assert "REMEDIATION_NO_CODE_GUARD_ENABLED=false" in comment
	assert "allowlist" not in comment
	# The marker is the last line; guard=scope with this reason is never
	# override_guard-eligible in the unblock ledger.
	match = unblock_ledger.REJECTION_RE.fullmatch(lines[-1])
	assert match is not None, lines[-1]
	assert (match.group("item"), match.group("guard"), match.group("reason"), match.group("run")) == \
		("77", "scope", "remediation-no-code", "4242")
	assert json.loads(base64.b64decode(match.group("paths"))) == ["README.md", "tests/test_route.py"]
	assert log.count("issue comment") == 1
	assert "--add-label ai:scope-blocked" in log and "--remove-label ai:implementing" in log
	# The marker comment lands before the label, so the `issues: labeled` heal
	# reporter can already read reason=remediation-no-code and skip.
	assert log.index("issue comment") < log.index("--add-label ai:scope-blocked")
	assert "labels this issue `ai:scope-blocked` right after posting this comment" in comment


def test_guard_handler_out_of_scope_comment_keeps_allowlist_block() -> None:
	code, out, comment, log = _run_guard_handler("out-of-scope", "app/x.py", "1", "frontend/")
	assert code == 1, out
	# Other scope reasons keep label-then-comment, so the comment reports the read-back latch.
	assert log.index("--add-label ai:scope-blocked") < log.index("issue comment")
	assert "confirmed labeled `ai:scope-blocked`" in comment
	assert comment.splitlines()[0] == "🚨 **files_touched scope guard rejected this implementation run.**"
	assert "Declared `files_touched` allowlist:\n\n```\nfrontend/\n```\n" in comment
	assert "guard=scope reason=out-of-scope" in comment.splitlines()[-1]


def _identity_grant(reason: str = "identity_unavailable", *, trusted: bool = False, paths: list | None = None,
		issue: int = 77) -> dict:
	return {"schema_version": guard.AUTOMATION_GRANT_SCHEMA, "issue_number": issue, "trusted": trusted, "open": False,
		"reason": reason, "author_login": "maintainer", "author_association": "OWNER", "paths": paths or []}


def test_guard_handler_identity_unavailable_requeues_approval() -> None:
	"""#12370: a transient login-read failure re-queues for approval, never latches."""
	import unblock_ledger

	code, out, comment, log = _run_guard_handler("automation-path", "scripts/x.sh", "1", "reason=identity_unavailable\n",
		grant=_identity_grant())
	assert code == 1, out
	assert ("IMPLEMENT_GUARD_BLOCK outcome=requeue_approval reason=identity_unavailable issue=77 "
		"label=ok comment=ok") in out, out
	assert "issue edit 77 --repo octo/consumer --add-label ai:awaiting-approval --remove-label ai:implementing" in log
	assert log.count("issue comment") == 1
	assert "ai:scope-blocked" not in log
	assert "identity_unavailable" in comment and "/approved" in comment
	assert "scripts/x.sh" in comment
	assert "ai:guard-rejection:v1" not in comment
	for header in unblock_ledger.GUARD_REJECTION_HEADERS:
		assert header not in comment
	assert "api.telegram.org" not in out


def test_guard_handler_automation_path_other_reasons_still_latch() -> None:
	cases = [
		("untrusted_author", "reason=untrusted_author\n", _identity_grant("untrusted_author"), None),
		("path_not_granted", "reason=path_not_granted\n.github/workflows/a.yml",
			_identity_grant("granted", trusted=True, paths=[".github/workflows/a.yml"]), None),
		# The guard refused on ALLOW_WORKFLOW_EDITS before reading the grant.
		("workflow_edits_disabled", "reason=workflow_edits_disabled\n", _identity_grant(), None),
		("grant_missing", "reason=identity_unavailable\n", None, "grant_missing"),
		("grant_other_issue", "reason=identity_unavailable\n", _identity_grant(issue=78), "grant_mismatch"),
		("grant_trusted", "reason=identity_unavailable\n", _identity_grant(trusted=True), "grant_mismatch"),
	]
	for label, allowlist, grant, fallback in cases:
		code, out, comment, log = _run_guard_handler("automation-path", "scripts/x.sh", "1", allowlist, grant=grant)
		assert code == 1, (label, out)
		assert "--add-label ai:scope-blocked" in log, (label, log)
		assert "ai:awaiting-approval" not in log, (label, log)
		assert comment.splitlines()[0] == "🚨 **Automation-path grant guard rejected this implementation run.**", label
		assert "guard=automation-path reason=automation-path" in comment.splitlines()[-1], (label, comment)
		assert "outcome=requeue_approval" not in out, label
		if fallback:
			assert f"IMPLEMENT_GUARD_BLOCK outcome=fallback_park reason={fallback} issue=77" in out, (label, out)
		else:
			assert "IMPLEMENT_GUARD_BLOCK" not in out, (label, out)


def test_automation_grant_identity_read_uses_gh_retry() -> None:
	workflow = _implement_text()
	metadata = workflow.split("- name: Fetch issue metadata", 1)[1].split("- name: Detect smoke test", 1)[0]
	read = 'pipeline_login="$(gh_retry gh api user --jq .login'
	assert read in metadata
	assert 'pipeline_login="$(gh api user' not in metadata
	assert metadata.index("type gh_retry &>/dev/null || gh_retry()") < metadata.index(read)


def test_unblock_ledger_never_offers_override_for_remediation_no_code() -> None:
	import base64

	import unblock_ledger

	paths = base64.b64encode(json.dumps(["README.md"]).encode()).decode()
	marker = f"<!-- ai:guard-rejection:v1 item=77 guard=scope reason=remediation-no-code run=4242 count=1 truncated=false paths={paths} -->"
	text = Path(unblock_ledger.__file__).read_text(encoding="utf-8")
	assert unblock_ledger.REJECTION_RE.fullmatch(marker)
	# Both override gates key on reason == "out-of-scope" for scope-blocked.
	assert text.count('stop == "scope-blocked" and match.group("reason") != "out-of-scope"') >= 1
	assert text.count('stop == "scope-blocked" and rejection.get("reason") != "out-of-scope"') >= 1


def test_heal_reporter_skips_remediation_no_code_park() -> None:
	text = REPORT_SCRIPT_FOR_REMEDIATION.read_text(encoding="utf-8")
	block = text[text.index("# The auto-heal remediation no-code guard"):]
	block = block[: block.index("PAYLOAD_FILE=")]
	assert 'if [ "${LABEL}" = "ai:scope-blocked" ] && [ -n "${HEAL_REPORTER_LOGIN}" ]' in block
	assert "skip reason=remediation_no_code_park" in block
	# The skip adds no GitHub read of its own.
	assert "gh " not in block.replace("gh_retry", "")
	filter_start = block.index("--arg item \"${ISSUE_NUMBER}\" '") + len("--arg item \"${ISSUE_NUMBER}\" '")
	jq_filter = block[filter_start : block.index("' \"${COMMENTS_JSON_FILE}\"")]
	assert "remediation-no-code" in jq_filter

	def decide(comments: list[dict], login: str = "workflow-bot", item: str = "77") -> bool:
		proc = subprocess.run(["jq", "-e", "--arg", "login", login, "--arg", "item", item, jq_filter],
			input=json.dumps(comments), capture_output=True, text=True, check=False)
		return proc.returncode == 0

	def marker(reason: str, item: str = "77") -> str:
		return f"header\n\n<!-- ai:guard-rejection:v1 item={item} guard=scope reason={reason} run=9 count=1 truncated=false paths=WyJhIl0= -->"

	park = {"author": "workflow-bot", "body": marker("remediation-no-code")}
	older = {"author": "workflow-bot", "body": marker("out-of-scope")}
	assert decide([older, park])
	assert decide([{"author": "workflow-bot", "body": marker("remediation-no-code").replace("\n", "\r\n") + "\r\n"}])
	# A newer ordinary rejection, another author's marker, another issue's
	# marker, a mid-comment mention or no comments: report as before.
	assert not decide([park, older])
	# A later rejection whose marker failed to encode is the newest one.
	assert not decide([park, {"author": "workflow-bot", "body": "🚨 **files_touched scope guard rejected this implementation run.**\n\nno marker"}])
	assert not decide([{"author": "eve", "body": marker("remediation-no-code")}])
	assert not decide([{"author": "workflow-bot", "body": marker("remediation-no-code", item="78")}])
	assert not decide([{"author": "workflow-bot", "body": marker("remediation-no-code") + "\ntrailing text"}])
	assert not decide([])


def test_plan_grant_path_grants_extensionless_checkout_file() -> None:
	# #9387: an extensionless path is granted only when it is a regular file in
	# the planning checkout (the current directory); never a directory or a
	# symlink, and a missing one is reported, not silently dropped.
	previous = os.getcwd()
	with tempfile.TemporaryDirectory() as td:
		root = Path(td)
		(root / "bin").mkdir()
		(root / "bin" / "tool").write_text("#!/bin/sh\n", encoding="utf-8")
		(root / "VERSION").write_text("1.0\n", encoding="utf-8")
		(root / ".env").write_text("X=1\n", encoding="utf-8")
		(root / "docs" / "sub").mkdir(parents=True)
		os.symlink("tool", root / "bin" / "link")
		os.symlink("bin", root / "alias")
		try:
			os.chdir(td)
			assert guard._plan_grant_path("bin/tool") == "bin/tool"
			assert guard._plan_grant_path("VERSION") == "VERSION"
			# alias/tool reaches bin/tool through a symlinked parent.
			for bad in ("docs/sub", "docs", "bin/link", "bin/missing", "MISSING", ".env", "bin", "alias/tool"):
				assert guard._plan_grant_path(bad) == "", bad
			# Named bare files keep their grant without being in the checkout.
			assert guard._plan_grant_path("_headers") == "_headers"
			assert guard._plan_grant_path("public/_redirects") == "public/_redirects"
			assert guard._plan_grant_checkout_state("bin/tool") == "file"
			assert guard._plan_grant_checkout_state("bin/link") == "other"
			assert guard._plan_grant_checkout_state("docs/sub") == "other"
			assert guard._plan_grant_checkout_state("bin/missing") == "missing"
			assert guard._plan_grant_checkout_state("alias/tool") == "other"
			assert guard._plan_grant_missing_path("alias/new") == ""
			missing: list[str] = []
			plan = ("## Files likely to change\n- `bin/tool`\n- `docs/sub`\n- `bin/new`\n- `bin/new`\n"
				"- `owner/repo`\n- `bin/link`\n")
			assert guard.extract_plan_file_paths(plan, missing_out=missing) == ["bin/tool"]
			assert missing == ["bin/new"]
			assert guard.extract_plan_missing_file_paths(plan) == ["bin/new"]
			# Callers without missing_out see the same paths.
			assert guard.extract_plan_file_paths(plan) == ["bin/tool"]
		finally:
			os.chdir(previous)


def test_plan_gate_missing_extensionless_path_hold_is_replannable() -> None:
	with tempfile.TemporaryDirectory() as td:
		root = Path(td)
		(root / "scripts" / "subdir").mkdir(parents=True)
		(root / "lib").mkdir()
		plan = "## Files likely to change\n- `scripts/a.sh`\n- `scripts/new-tool`\n"
		code, record, body = _run_grant_cli(plan, _pipeline_meta(), cwd=root)
		assert code != 0 and record["decision"] == "hold" and record["reason"] == "path_not_granted", record
		assert record["denied_paths"] == ["scripts/new-tool"] and record.get("replannable") is True, record
		assert body is None and "pipeline_grant_body" not in record
		# On the heal route the same hold is not replannable.
		healed = dict(_pipeline_meta(), labels=[{"name": "ai:workflow-heal"}])
		code, record, body = _run_grant_cli(plan, healed, cwd=root)
		assert record["decision"] == "hold" and record["reason"] == "path_not_granted", record
		assert record["denied_paths"] == ["scripts/new-tool"] and "replannable" not in record and body is None, record
		# With the file in the checkout the plan gets its pipeline grant.
		(root / "scripts" / "new-tool").write_text("#!/bin/sh\n", encoding="utf-8")
		code, record, body = _run_grant_cli(plan, _pipeline_meta(), cwd=root)
		assert code == 0 and record["reason"] == "pipeline_plan_grant", record
		assert body is not None and "  - scripts/new-tool\n" in body
		# A missing non-protected file under an existing directory holds too.
		code, record, body = _run_grant_cli("## Files likely to change\n- `lib/run`\n", _owner_meta(), cwd=root)
		assert record["decision"] == "hold" and record["reason"] == "path_not_granted", record
		assert record["denied_paths"] == ["lib/run"] and record.get("replannable") is True, record
		# A directory is never granted and is not replannable.
		code, record, body = _run_grant_cli("## Files likely to change\n- `scripts/a.sh`\n- `scripts/subdir`\n",
			_pipeline_meta(), cwd=root)
		assert record["decision"] == "hold" and "replannable" not in record and body is None, record
		# A prose token whose first segment is not a checkout directory is ignored.
		code, record, body = _run_grant_cli("## Files likely to change\n- `scripts/a.sh`\n- `owner/repo`\n",
			_pipeline_meta(), cwd=root)
		assert code == 0 and record["reason"] == "pipeline_plan_grant", record


def test_plan_gate_missing_root_extensionless_path_hold_is_replannable() -> None:
	# #9387: a root-level extensionless file the checkout lacks, listed as a
	# Files bullet's leading backticked token, holds the plan as replannable.
	with tempfile.TemporaryDirectory() as td:
		root = Path(td)
		(root / "scripts").mkdir()
		plan = "## Files likely to change\n- `scripts/a.sh`\n- `VERSION` - bump the version\n"
		# Not a git checkout: nothing is reported, as before.
		code, record, body = _run_grant_cli(plan, _pipeline_meta(), cwd=root)
		assert code == 0 and record["reason"] == "pipeline_plan_grant", record
		(root / ".git").mkdir()
		code, record, body = _run_grant_cli(plan, _pipeline_meta(), cwd=root)
		assert record["decision"] == "hold" and record["reason"] == "path_not_granted", record
		assert record["denied_paths"] == ["VERSION"] and record.get("replannable") is True, record
		assert body is None
		# Prose naming a root token, or a token that is not the bullet's lead, never counts.
		for prose in ("- Update `VERSION` notes\n", "- `scripts/a.sh` reads `VERSION`\n", "- `VERSION` is read\n"):
			code, record, body = _run_grant_cli("## Files likely to change\n- `scripts/a.sh`\n" + prose,
				_pipeline_meta(), cwd=root)
			assert code == 0 and record["reason"] == "pipeline_plan_grant", (prose, record)
		# The unbackticked top-level bullet form holds the same way.
		for bare in ("- VERSION\n", "- VERSION - bump the version\n", "- VERSION: bump the version\n"):
			code, record, body = _run_grant_cli("## Files likely to change\n- `scripts/a.sh`\n" + bare,
				_pipeline_meta(), cwd=root)
			assert record["decision"] == "hold" and record["denied_paths"] == ["VERSION"], (bare, record)
			assert record.get("replannable") is True and body is None, (bare, record)
		# An unbackticked prose bullet or an indented sub-bullet never counts.
		for prose in ("- Update VERSION notes\n", "- `scripts/a.sh`\n  - `build_payload`: wraps the call\n",
				"- `scripts/a.sh`\n  - VERSION\n", "- Tests: add cases for the new tool\n",
				"- Docs - explain the schema\n", "- Notes (see below)\n", "- None\n", "- NONE\n",
				"- None - no files need edits\n", "- `None` - no files need edits\n", "1. TODO: decide later\n"):
			code, record, body = _run_grant_cli("## Files likely to change\n- `scripts/a.sh`\n" + prose,
				_pipeline_meta(), cwd=root)
			assert code == 0 and record["reason"] == "pipeline_plan_grant", (prose, record)
		# An existing root directory is never missing; an existing file is granted.
		(root / "bin").mkdir()
		code, record, body = _run_grant_cli("## Files likely to change\n- `scripts/a.sh`\n- `bin`\n",
			_pipeline_meta(), cwd=root)
		assert record.get("denied_paths") != ["bin"], record
		(root / "VERSION").write_text("1.0\n", encoding="utf-8")
		code, record, body = _run_grant_cli(plan, _pipeline_meta(), cwd=root)
		assert code == 0 and record["reason"] == "pipeline_plan_grant", record
		assert body is not None and "  - VERSION\n" in body


def test_plan_gate_missing_extensionless_hold_without_loaded_metadata_fails_closed() -> None:
	# #9387: no protected path and the files_touched gate off leave the issue
	# metadata unread; the heal-route check still runs, and unknown metadata
	# is never replannable.
	previous_cwd = os.getcwd()
	previous_flag = os.environ.get("PLAN_FILES_TOUCHED_GATE_ENABLED")
	with tempfile.TemporaryDirectory() as td:
		root = Path(td)
		(root / "lib").mkdir()
		(root / "plan.md").write_text("## Files likely to change\n- `lib/run`\n", encoding="utf-8")
		healed = dict(_owner_meta(), labels=[{"name": "ai:workflow-heal"}])
		(root / "heal.json").write_text(json.dumps(healed), encoding="utf-8")
		(root / "owner.json").write_text(json.dumps(_owner_meta()), encoding="utf-8")
		try:
			os.chdir(td)
			os.environ["PLAN_FILES_TOUCHED_GATE_ENABLED"] = "false"
			for meta_file, expected in (("heal.json", None), ("owner.json", True), ("", None), ("absent.json", None)):
				record, _ = guard.run_plan_auto_approval_gate("plan.md", "true", meta_file, "pipeline[bot]",
					"true", "42")
				assert record["decision"] == "hold" and record["reason"] == "path_not_granted", (meta_file, record)
				assert record["denied_paths"] == ["lib/run"], (meta_file, record)
				assert record.get("replannable") is expected, (meta_file, record)
		finally:
			os.chdir(previous_cwd)
			if previous_flag is None:
				os.environ.pop("PLAN_FILES_TOUCHED_GATE_ENABLED", None)
			else:
				os.environ["PLAN_FILES_TOUCHED_GATE_ENABLED"] = previous_flag


# --- Decision scope grant (#10735) -------------------------------------------

_DSG_BODY = "Fix the slow path.\n\nfiles_touched:\n  - api/routes.py\n  - tests/test_routes.py\n"
_DSG_META = {"number": 5937, "body": _DSG_BODY, "created_at": "2026-11-30T10:00:00Z", "labels": [],
	"user": {"login": "maintainer"}, "author_association": "OWNER"}
_DSG_PLAN = ("Implementation Plan\n\n## Files likely to change\n- `api/routes.py`\n"
	"- `ft.games/streaks_quests.py` (move the query out of the loop)\n- `tests/test_routes.py`\n")


def _dsg_comment(marker_lines: list[str], *, head: str = guard.DECISION_SCOPE_GRANT_AUTO_DECISIONS_HEAD,
	login: str = "pipeline-bot", association: str = "NONE", created_at: str = "2026-11-30T14:37:00Z") -> dict:
	return {"user": {"login": login}, "author_association": association, "created_at": created_at,
		"body": "\n".join([head, "## Auto-decisions", ""] + marker_lines) + "\n"}


def _dsg_run(comments: object, *, plan: str = _DSG_PLAN, meta: dict | None = None, login: str = "pipeline-bot",
	env: dict | None = None, comments_raw: str | None = None, with_comments: bool = True) -> tuple[dict, int, str | None]:
	names = ("PLAN_DECISION_SCOPE_GRANT_ENABLED", "PLAN_FILES_TOUCHED_GATE_ENABLED", "ENFORCE_FILES_TOUCHED",
		"ALLOW_OUT_OF_SCOPE_FILES")
	saved = {name: os.environ.pop(name, None) for name in names}
	os.environ.update(env or {})
	try:
		with tempfile.TemporaryDirectory() as tmp:
			plan_file = Path(tmp) / "plan.md"
			meta_file = Path(tmp) / "meta.json"
			comments_file = Path(tmp) / "comments.json"
			body_out = Path(tmp) / "body.md"
			plan_file.write_text(plan, encoding="utf-8")
			meta_file.write_text(json.dumps(meta if meta is not None else _DSG_META), encoding="utf-8")
			comments_file.write_text(comments_raw if comments_raw is not None else json.dumps(comments), encoding="utf-8")
			record, code = guard.run_plan_auto_approval_gate(str(plan_file), "true", str(meta_file), login, "false",
				"5937", grant_body_out=str(body_out),
				decision_grant_comments_file=str(comments_file) if with_comments else "")
			body = body_out.read_text(encoding="utf-8") if body_out.exists() and body_out.stat().st_size else None
	finally:
		for name in names:
			os.environ.pop(name, None)
			if saved[name] is not None:
				os.environ[name] = saved[name]
	return record, code, body


def _dsg_marker(paths: list[str], *, issue: object = 5937, decision: str = "AD-1") -> str:
	return guard.build_decision_scope_grant_marker(issue, decision, paths)


def test_decision_scope_grant_ad_grant_approves_and_writes_body() -> None:
	record, code, body = _dsg_run([_dsg_comment([_dsg_marker(["ft.games/streaks_quests.py"])])])
	assert code == guard.EXIT_IN_SCOPE and record["decision"] == "approve", record
	assert record["reason"] == guard.DECISION_SCOPE_GRANT_REASON
	assert record["pipeline_grant_body"] is True
	assert record["decision_scope_grant"] == {"decisions": "AD-1", "paths": 1}
	assert body is not None and body.startswith(_DSG_BODY.rstrip("\n"))
	assert "**Decision scope grant.**" in body and "decision(s) AD-1 allowed" in body
	# The existing entries plus the granted path, and no companions.
	assert guard.extract_files_touched(body) == ["api/routes.py", "tests/test_routes.py", "ft.games/streaks_quests.py"]
	assert "tests/**" not in body and "changelog.d/*" not in body
	assert guard.plan_files_outside_files_touched(_DSG_PLAN, body) == []
	# Concatenated page arrays (a paginated listing) are read too.
	pages = json.dumps([]) + json.dumps([_dsg_comment([_dsg_marker(["ft.games/streaks_quests.py"])])])
	record, _, _ = _dsg_run(None, comments_raw=pages)
	assert record["reason"] == guard.DECISION_SCOPE_GRANT_REASON, record
	# The default grant body call is unchanged (companions kept).
	assert "  - tests/**" in guard.build_pipeline_plan_grant_body("x", ["a/b.py"])


def test_decision_scope_grant_qid_grant_approves() -> None:
	comment = _dsg_comment([_dsg_marker(["ft.games/streaks_quests.py"], decision="Q1")],
		head=guard.DECISION_SCOPE_GRANT_ANSWER_HEAD, login="maintainer", association="OWNER")
	record, code, body = _dsg_run([comment], login="")
	assert code == guard.EXIT_IN_SCOPE and record["reason"] == guard.DECISION_SCOPE_GRANT_REASON, record
	assert record["decision_scope_grant"] == {"decisions": "Q1", "paths": 1}
	assert body is not None and "decision(s) Q1 allowed" in body
	# Two grants covering two paths name both ids.
	plan = _DSG_PLAN + "- `ft.games/streaks_profile.py`\n"
	comments = [comment, _dsg_comment([_dsg_marker(["ft.games/streaks_profile.py"], decision="AD-2")])]
	record, _, _ = _dsg_run(comments, plan=plan)
	assert record["decision_scope_grant"] == {"decisions": "AD-2,Q1", "paths": 2}, record


def test_decision_scope_grant_holds_uncovered_protected_untrusted_other_issue_malformed_or_disabled() -> None:
	good = _dsg_marker(["ft.games/streaks_quests.py"])

	def held(record: dict, code: int, body: str | None) -> dict:
		assert code == guard.EXIT_AUTOMATION_UNGRANTED and record["decision"] == "hold", record
		assert body is None and "decision_scope_grant" not in record
		return record

	# One uncovered path.
	plan = _DSG_PLAN + "- `ft.games/other.py`\n"
	rec = held(*_dsg_run([_dsg_comment([good])], plan=plan))
	assert rec["reason"] == guard.PLAN_FILES_TOUCHED_GATE_REASON and rec["decision_scope_grant_hold"] == "not_covered"
	# Protected paths: a DB contract and an automation path are never granted.
	plan = _DSG_PLAN + "- `db/contracts/users.yml`\n"
	rec = held(*_dsg_run([_dsg_comment([good, _dsg_marker(["db/contracts/users.yml"], decision="AD-2")])], plan=plan))
	assert rec["decision_scope_grant_hold"] == "protected"
	held(*_dsg_run([_dsg_comment([good])], plan=_DSG_PLAN + "- `scripts/x.sh`\n"))
	# Untrusted author (no pipeline login match, NONE association), a [bot] login,
	# another issue, a malformed decision id, a comment older than the issue, an
	# unknown first line.
	cases = [
		[_dsg_comment([good], login="outsider")],
		[_dsg_comment([good], login="helper[bot]")],
		[_dsg_comment([_dsg_marker(["ft.games/streaks_quests.py"], issue=5938)])],
		[_dsg_comment([_dsg_marker(["ft.games/streaks_quests.py"], decision="X-1")])],
		[_dsg_comment([_dsg_marker(["ft.games/streaks_quests.py"], decision="AD-0")])],
		[_dsg_comment([good], created_at="2026-11-29T00:00:00Z")],
		[_dsg_comment([good], head="/answer [auto-answered-by-orchestrator]")],
	]
	for comments in cases:
		rec = held(*_dsg_run(comments))
		assert rec["decision_scope_grant_hold"] == "no_grants", (comments, rec)
	# A directory, a glob, a parent path or more than 20 paths in the marker.
	for paths in (["ft.games/"], ["ft.games/*.py"], ["../ft.games/streaks_quests.py"],
		[f"pkg/m{i}.py" for i in range(21)] + ["ft.games/streaks_quests.py"]):
		rec = held(*_dsg_run([_dsg_comment([_dsg_marker(paths)])]))
		assert rec["decision_scope_grant_hold"] == "no_grants", paths
	# Bad base64 or a non-list payload.
	for bad in ("<!-- ai:decision-scope-grant:v1 issue=5937 decision=AD-1 paths=!!!! -->",
		"<!-- ai:decision-scope-grant:v1 issue=5937 decision=AD-1 paths=e30= -->"):
		rec = held(*_dsg_run([_dsg_comment([bad])]))
		assert rec["decision_scope_grant_hold"] == "no_grants"
	# A delete-worded Files line is the destructive-change stop.
	plan = _DSG_PLAN.replace("(move the query out of the loop)", "- delete the legacy module")
	rec = held(*_dsg_run([_dsg_comment([good])], plan=plan))
	assert rec["decision_scope_grant_hold"] == "destructive"
	for wording in ("(deleting the legacy helper)", "(removal of the old query)", "- Removing it", "(file deletion)"):
		plan = _DSG_PLAN.replace("(move the query out of the loop)", wording)
		rec = held(*_dsg_run([_dsg_comment([good])], plan=plan))
		assert rec["decision_scope_grant_hold"] == "destructive", wording
	# A directory or glob outside path is not exact (not "protected").
	saved_switch = os.environ.pop("PLAN_DECISION_SCOPE_GRANT_ENABLED", None)
	try:
		for outside, token in ((["ft.games/"], "not_exact"), (["ft.games/*.py"], "not_exact"),
			(["db/contracts/users.yml"], "protected"), (["scripts/x.sh"], "protected")):
			assert guard._decision_scope_grant_check(_DSG_PLAN, dict(_DSG_META), outside, "5937", "pipeline-bot",
				"unused.json") == (token, []), outside
	finally:
		if saved_switch is not None:
			os.environ["PLAN_DECISION_SCOPE_GRANT_ENABLED"] = saved_switch
	# The heal route is never checked against files_touched at all.
	heal_meta = dict(_DSG_META, labels=[{"name": "ai:workflow-heal"}])
	rec, _, body = _dsg_run([_dsg_comment([good])], meta=heal_meta)
	assert body is None and "decision_scope_grant" not in rec
	# A body that already carries a pipeline plan-grant block holds.
	granted_meta = dict(_DSG_META, body=guard.build_pipeline_plan_grant_body("x", ["api/routes.py"]))
	rec = held(*_dsg_run([_dsg_comment([good])], meta=granted_meta))
	assert rec["decision_scope_grant_hold"] == "existing_plan_grant"
	# An issue without created_at ignores every grant.
	no_created = {k: v for k, v in _DSG_META.items() if k != "created_at"}
	assert held(*_dsg_run([_dsg_comment([good])], meta=no_created))["decision_scope_grant_hold"] == "no_grants"
	# The switch off, or no comments file, keeps today's hold.
	for value in ("false", "OFF", "0", "no"):
		rec = held(*_dsg_run([_dsg_comment([good])], env={"PLAN_DECISION_SCOPE_GRANT_ENABLED": value}))
		assert rec["decision_scope_grant_hold"] == "disabled"
	# Without a comments file the record is exactly the pre-#10735 hold.
	assert "decision_scope_grant_hold" not in held(*_dsg_run([_dsg_comment([good])], with_comments=False))
	# Unreadable comments hold instead of erroring.
	rec = held(*_dsg_run(None, comments_raw="[not json"))
	assert rec["reason"] == guard.PLAN_FILES_TOUCHED_GATE_REASON


def test_decision_scope_grant_markers_use_only_chosen_option_paths() -> None:
	decisions = {"decisions": [
		{"qid": "Q1", "question": "May the fix change `ft.games/question_only.py`?", "pick": "A+C",
			"why": "Rationale names `ft.games/rationale_only.py`.",
			"picked": [{"letter": "A", "text": "Change `ft.games/streaks_quests.py` and `api/routes.py`"},
				{"letter": "C", "text": "Also `scripts/x.sh`, `db/contracts/users.yml` and `ft.games/profile.py`"}],
			"alternatives": [{"letter": "B", "text": "Change `ft.games/alternative.py`"}]},
		{"qid": "Q2", "question": "Strategy?", "pick": "DERIVE_FROM_REPO", "why": "",
			"picked": [{"letter": "A", "text": "`ft.games/strategy.py`"}], "alternatives": []},
		{"qid": "Q3", "question": "In scope only", "pick": "B", "why": "",
			"picked": [{"letter": "B", "text": "`tests/test_routes.py`"}], "alternatives": []},
	]}
	render = {"new_entries": [{"ad": "AD-4", "qid": "Q1"}, {"ad": "AD-5", "qid": "Q2"}, {"ad": "AD-6", "qid": "Q3"}]}
	result = guard.build_decision_scope_grant_markers(decisions, render, _DSG_META, "5937")
	# Only the chosen options' files outside files_touched; no question,
	# rationale, alternative, in-scope, protected or strategy paths.
	assert result["grants"] == [{"decision": "AD-4", "paths": ["ft.games/streaks_quests.py", "ft.games/profile.py"]}]
	assert result["markers"] == [_dsg_marker(["ft.games/streaks_quests.py", "ft.games/profile.py"], decision="AD-4")]
	# Without a render output (a human /answer) the id is the question id.
	assert guard.build_decision_scope_grant_markers(decisions, None, _DSG_META, "5937")["grants"][0]["decision"] == "Q1"
	# The marker the builder writes is the one the gate reads.
	record, _, _ = _dsg_run([_dsg_comment(result["markers"])], plan=_DSG_PLAN + "- `ft.games/profile.py`\n")
	assert record["reason"] == guard.DECISION_SCOPE_GRANT_REASON and record["decision_scope_grant"]["paths"] == 2
	# An option that excludes a file never grants it (fail closed).
	for text in ("Only the route handler; `ft.games/rejected.py` stays untouched",
		"Do not change `ft.games/rejected.py`", "Leave `ft.games/rejected.py` unchanged",
		"Change the handler but don't touch `ft.games/rejected.py`"):
		negated = {"decisions": [dict(decisions["decisions"][0], pick="B", picked=[{"letter": "B", "text": text}])]}
		assert guard.build_decision_scope_grant_markers(negated, render, _DSG_META, "5937")["markers"] == [], text
	# A path token containing "not" in its name is not exclusion wording.
	plain = {"decisions": [dict(decisions["decisions"][0], pick="B",
		picked=[{"letter": "B", "text": "Change `ft.games/notifications.py`"}])]}
	assert guard.build_decision_scope_grant_markers(plain, render, _DSG_META, "5937")["grants"][0]["paths"] \
		== ["ft.games/notifications.py"]
	# No files_touched list, or more than 20 qualifying paths: no marker.
	assert guard.build_decision_scope_grant_markers(decisions, render, dict(_DSG_META, body="no list"), "5937")["markers"] == []
	many = {"decisions": [dict(decisions["decisions"][0], picked=[{"letter": "A",
		"text": " ".join(f"`pkg/m{i}.py`" for i in range(21))}])]}
	assert guard.build_decision_scope_grant_markers(many, render, _DSG_META, "5937")["markers"] == []
	# The CLI always exits 0 and reports an error as an empty result.
	with tempfile.TemporaryDirectory() as tmp:
		decisions_file = Path(tmp) / "d.json"
		meta_file = Path(tmp) / "m.json"
		decisions_file.write_text(json.dumps(decisions), encoding="utf-8")
		meta_file.write_text(json.dumps(_DSG_META), encoding="utf-8")
		run = subprocess.run([sys.executable, str(REPO_ROOT / "scripts" / "files_touched_scope_guard.py"),
			"--decision-scope-grant-markers", "--decisions-file", str(decisions_file), "--issue-meta-file",
			str(meta_file), "--issue-number", "5937"], capture_output=True, text=True, check=False)
		assert run.returncode == 0 and json.loads(run.stdout)["grants"][0]["decision"] == "Q1", run
		run = subprocess.run([sys.executable, str(REPO_ROOT / "scripts" / "files_touched_scope_guard.py"),
			"--decision-scope-grant-markers", "--decisions-file", str(decisions_file), "--issue-meta-file",
			str(meta_file), "--issue-number", "1"], capture_output=True, text=True, check=False)
		assert run.returncode == 0 and json.loads(run.stdout) == {"markers": [], "grants": [], "protected": [],
			"error": True}


def test_decision_scope_grant_markers_report_protected_paths() -> None:
	"""#12463: chosen options' protected files outside files_touched are reported, never granted."""
	render = {"new_entries": [{"ad": "AD-1", "qid": "Q1"}, {"ad": "AD-2", "qid": "Q2"}]}

	def one(text: str, meta: dict | None = None) -> dict:
		decisions = {"decisions": [{"qid": "Q1", "question": "Where?", "pick": "A", "why": "",
			"picked": [{"letter": "A", "text": text}], "alternatives": []}]}
		return guard.build_decision_scope_grant_markers(decisions, render, meta or _DSG_META, "5937")

	# A scripts/ path outside files_touched: reported, and no marker.
	result = one("Move the fix to `scripts/x.py`")
	assert result["protected"] == ["scripts/x.py"] and result["markers"] == [] and result["grants"] == []
	# A docs/ path still gets a marker and is not protected.
	result = one("Document it in `docs/guide.md`")
	assert result["protected"] == [] and result["markers"] == [_dsg_marker(["docs/guide.md"], decision="AD-1")]
	# db/contracts/ and every automation prefix are protected.
	assert one("Edit `db/contracts/foo.yml`")["protected"] == ["db/contracts/foo.yml"]
	assert one("Edit `.github/workflows/a.yml`, `.claude/x.md`, `prompts/p.txt` and `workflow-templates/w.yml`")[
		"protected"] == [".github/workflows/a.yml", ".claude/x.md", "prompts/p.txt", "workflow-templates/w.yml"]
	# Mixed option: the non-protected path keeps its marker (unchanged behaviour).
	result = one("Change `scripts/x.py` and `ft.games/profile.py`")
	assert result["protected"] == ["scripts/x.py"] and result["grants"] == [{"decision": "AD-1",
		"paths": ["ft.games/profile.py"]}]
	# Negated wording contributes nothing.
	assert one("Only the handler; `scripts/x.py` stays untouched")["protected"] == []
	# Globs, directories and parent paths are not exact paths.
	assert one("Change `scripts/*.py`, `scripts/` and `scripts/../x.py`")["protected"] == []
	# A protected path listed in files_touched is in scope.
	listed = dict(_DSG_META, body=_DSG_BODY + "  - scripts/x.py\n")
	assert one("Move the fix to `scripts/x.py`", listed)["protected"] == []
	# No files_touched list: nothing to hold, nothing reported.
	assert one("Move the fix to `scripts/x.py`", dict(_DSG_META, body="no list"))["protected"] == []
	# Merged across decisions, de-duplicated in order.
	decisions = {"decisions": [
		{"qid": "Q1", "question": "a", "pick": "A", "why": "", "alternatives": [],
			"picked": [{"letter": "A", "text": "`scripts/x.py`"}]},
		{"qid": "Q2", "question": "b", "pick": "B", "why": "", "alternatives": [],
			"picked": [{"letter": "B", "text": "`scripts/x.py` and `prompts/y.txt`"}]},
	]}
	assert guard.build_decision_scope_grant_markers(decisions, render, _DSG_META, "5937")["protected"] == [
		"scripts/x.py", "prompts/y.txt"]
	# The CLI output carries the protected key.
	with tempfile.TemporaryDirectory() as tmp:
		decisions_file = Path(tmp) / "d.json"
		meta_file = Path(tmp) / "m.json"
		decisions_file.write_text(json.dumps(decisions), encoding="utf-8")
		meta_file.write_text(json.dumps(_DSG_META), encoding="utf-8")
		run = subprocess.run([sys.executable, str(REPO_ROOT / "scripts" / "files_touched_scope_guard.py"),
			"--decision-scope-grant-markers", "--decisions-file", str(decisions_file), "--issue-meta-file",
			str(meta_file), "--issue-number", "5937"], capture_output=True, text=True, check=False)
		assert run.returncode == 0 and json.loads(run.stdout)["protected"] == ["scripts/x.py", "prompts/y.txt"], run



# --- #10996: --lint-grant flags files_touched globs over automation paths ---

def _lint_body(*entries: str) -> str:
	return "## Scope\n\nfiles_touched:\n" + "".join(f"  - {entry}\n" for entry in entries)


def test_lint_grant_flags_automation_globs() -> None:
	body = _lint_body("scripts/**", ".github/workflows/*", ".claude/**", "**", "./prompts/*.txt")
	assert guard.files_touched_glob_grant_findings(body) == [
		("scripts/**", "scripts"),
		(".github/workflows/*", ".github"),
		(".claude/**", ".claude"),
		("**", ".github,.claude,scripts,prompts,workflow-templates"),
		("prompts/*.txt", "prompts"),
	]
	# A wildcard first segment is flagged with the prefixes it matches.
	assert guard.files_touched_glob_grant_findings(_lint_body(".git*/**")) == [(".git*/**", ".github")]
	# The plan-grant marker block wins over an earlier block, as in the guard.
	marker_body = _lint_body("tests/**") + "\n<!-- ai:pipeline-plan-grant:v1 -->\n" + _lint_body("scripts/*.sh")
	assert guard.files_touched_glob_grant_findings(marker_body) == [("scripts/*.sh", "scripts")]


def test_lint_grant_ignores_exact_and_non_automation_entries() -> None:
	body = _lint_body("scripts/foo.sh", ".github/workflows/ci.yml", "tests/**", "changelog.d/*", "docs/*.md", "scripts/")
	assert guard.files_touched_glob_grant_findings(body) == []
	fenced = "Example:\n```yaml\nfiles_touched:\n  - scripts/**\n```\n" + _lint_body("tests/**")
	assert guard.files_touched_glob_grant_findings(fenced) == []
	assert guard.files_touched_glob_grant_findings("") == []
	assert guard.files_touched_glob_grant_findings("no scope block here") == []
	many = _lint_body(*[f"scripts/d{i}/**" for i in range(80)])
	assert len(guard.files_touched_glob_grant_findings(many)) == guard.FILES_TOUCHED_GLOB_LINT_MAX_ENTRIES


def test_lint_grant_cli_output_format() -> None:
	with tempfile.TemporaryDirectory() as td:
		body_file = Path(td) / "body.txt"
		body_file.write_text(_lint_body("scripts/**", "tests/**", "scripts/<b>x`*", ".github/workflows/*"), encoding="utf-8")
		run = subprocess.run([sys.executable, str(GUARD_SCRIPT), "--lint-grant", "--issue-body-file", str(body_file)],
			capture_output=True, text=True, check=False)
		assert run.returncode == 0, run.stderr
		assert run.stdout.splitlines() == [
			"SCOPE_GRANT_GLOB path=scripts/** prefix=scripts",
			"SCOPE_GRANT_GLOB path=scripts/bx* prefix=scripts",
			"SCOPE_GRANT_GLOB path=.github/workflows/* prefix=.github",
		]
		clean_file = Path(td) / "clean.txt"
		clean_file.write_text(_lint_body("scripts/foo.sh", "tests/**"), encoding="utf-8")
		clean = subprocess.run([sys.executable, str(GUARD_SCRIPT), "--lint-grant", "--issue-body-file", str(clean_file)],
			capture_output=True, text=True, check=False)
		assert clean.returncode == 0 and clean.stdout == ""
		missing = subprocess.run([sys.executable, str(GUARD_SCRIPT), "--lint-grant", "--issue-body-file", str(Path(td) / "nope.txt")],
			capture_output=True, text=True, check=False)
		assert missing.returncode == 0 and missing.stdout == ""


# ---------------------------------------------------------------------------
# Issue #11636: a plan.yml heal re-file names its heal issue in a
# `- Source issue: #N` footer, and its files_touched list comes from
# refile_scope_paths.

def _heal_refile_body(heal: int, *paths: str) -> str:
	lines = [f"## Re-filed from workflow heal #{heal}", "", "intro", "", "files_touched:"]
	lines += [f"  - {path}" for path in (*paths, "tests/**", "changelog.d/*", "agents.d/*")]
	lines += ["", "## Diagnosis (from #x)", "", "> files_touched:", ">   - scripts/evil.sh",
		"> - Type: review-blocked-reissue", "", f"Refs #{heal}", "", "---", "", f"- Source issue: #{heal}", "",
		f"<!-- ai:heal-refile:v1 source={heal} -->"]
	return "\n".join(lines)


def test_heal_refile_issue_origin_chain_follows_source_issue() -> None:
	body = _heal_refile_body(11633, ".github/workflows/bar.yml", "scripts/foo.py")
	assert guard.origin_references(body) == ([11633], False)
	assert guard.extract_files_touched(body) == [
		".github/workflows/bar.yml", "scripts/foo.py", "tests/**", "changelog.d/*", "agents.d/*"]
	meta = {"number": 11700, "user": {"login": PIPELINE}, "author_association": "NONE", "body": body}
	# A pipeline-authored heal issue (no further origin marker) ends the walk as trusted.
	fetch, reads = _origin_issues(n11633=(PIPELINE, "NONE", "<!-- workflow-failure-heal:fp=abc -->\nheal"))
	grant = guard.build_automation_grant(meta, PIPELINE, fetch)
	assert grant["reason"] == "granted", grant
	assert grant["paths"] == [".github/workflows/bar.yml", "scripts/foo.py"]
	assert reads == [11633]
	# A heal issue written by an untrusted person grants nothing.
	fetch, _ = _origin_issues(n11633=("outsider", "NONE", "fake heal"))
	assert guard.build_automation_grant(meta, PIPELINE, fetch)["reason"] == "untrusted_origin"


def test_refile_scope_paths_keeps_exact_automation_files_only() -> None:
	texts = ["Close as not planned; the fix is in `.github/workflows/bar.yml` and scripts/foo.py.",
		"Not `scripts/**`, not `../etc/passwd`, not `/abs/x.py`, not `scripts/`; also `docs/a.md`."]
	assert guard.refile_scope_paths(texts) == [".github/workflows/bar.yml", "scripts/foo.py", "docs/a.md"]
	assert guard.refile_scope_paths(["`a.py` `a.py`"]) == ["a.py"]
	assert guard.refile_scope_paths([None, 3]) == []  # type: ignore[list-item]
	many = " ".join(f"`scripts/f{n}.py`" for n in range(guard.DECISION_SCOPE_GRANT_MAX_PATHS + 1))
	assert len(guard.refile_scope_candidates([many])) == guard.DECISION_SCOPE_GRANT_MAX_PATHS + 1
	assert guard.refile_scope_paths([many]) == []


def _run_all() -> int:
	funcs = [obj for name, obj in sorted(globals().items()) if name.startswith("test_") and callable(obj)]
	failures = 0
	for fn in funcs:
		try:
			fn()
			print(f"ok   {fn.__name__}")
		except Exception as exc:  # noqa: BLE001 — test harness surfaces any failure
			failures += 1
			print(f"FAIL {fn.__name__}: {exc!r}")
	print(f"\n{len(funcs) - failures}/{len(funcs)} passed")
	return 1 if failures else 0


if __name__ == "__main__":
	raise SystemExit(_run_all())


# --------------------------------------------------------------------------
# Issue #12220 — lockfile regeneration grant from the trusted approved plan
# --------------------------------------------------------------------------
# These pytest-style tests (tmp_path, parametrize) sit after the __main__
# guard on purpose: the script-mode run (`python3 <this file>`) cannot call
# them, so they run only under pytest (the CI tests-system-python sweep).

_LOCKFILE_REGEN_GRANT_PLAN = (
	"Implementation Plan\n\n"
	"## Files likely to change\n"
	"- `package.json`\n"
	"- `package-lock.json`\n"
	"- `apps/web/package-lock.json`\n"
	"- `src/index.ts`\n"
)


def _lockfile_regen_grant_comment(body: str, association: str = "OWNER", login: str = "maintainer", user_type: str = "User") -> dict:
	return {"body": body, "user": {"login": login, "type": user_type}, "author_association": association}


def _run_lockfile_regen_grant_cli(tmp_path: Path, body: str, plan: str, comments: object,
		extra_flag: bool = True) -> tuple[int, str, str]:
	body_file = tmp_path / "body.txt"
	body_file.write_text(body, encoding="utf-8")
	plan_file = tmp_path / "plan.txt"
	# The extract step writes `jq -r .body`: the body plus one newline.
	plan_file.write_text(plan + "\n", encoding="utf-8")
	comments_file = tmp_path / "comments.json"
	comments_file.write_text(json.dumps(comments), encoding="utf-8")
	staged = tmp_path / "staged.txt"
	staged.write_text("", encoding="utf-8")
	out = tmp_path / "grant.txt"
	if out.exists():
		out.unlink()
	argv = [sys.executable, str(GUARD_SCRIPT), "--issue-body-file", str(body_file), "--staged-file", str(staged),
		"--plan-file", str(plan_file), "--comments-file", str(comments_file), "--allowlist-out", str(out)]
	if extra_flag:
		argv.append("--lockfile-regen-grant")
	proc = subprocess.run(argv, capture_output=True, text=True, check=False,
		env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}, stdin=subprocess.DEVNULL)
	return proc.returncode, proc.stdout, out.read_text(encoding="utf-8") if out.exists() else ""


@pytest.mark.parametrize("comment", [
	_lockfile_regen_grant_comment(_LOCKFILE_REGEN_GRANT_PLAN),
	_lockfile_regen_grant_comment(_LOCKFILE_REGEN_GRANT_PLAN, association="NONE", login="github-actions[bot]", user_type="Bot"),
	_lockfile_regen_grant_comment(_LOCKFILE_REGEN_GRANT_PLAN.replace("\n", "\r\n"), association="COLLABORATOR"),
])
def test_lockfile_regen_grant_from_trusted_plan_without_files_touched(tmp_path: Path, comment: dict) -> None:
	code, stdout, grant = _run_lockfile_regen_grant_cli(tmp_path, "Fix the failing check.\n", _LOCKFILE_REGEN_GRANT_PLAN, [comment])
	assert code == 0
	assert stdout == "source=plan entries=2\n"
	assert grant == "package-lock.json\napps/web/package-lock.json\n"
	assert guard.lockfile_regen_plan_grant("no list", _LOCKFILE_REGEN_GRANT_PLAN, [comment]) == (
		"plan", ["package-lock.json", "apps/web/package-lock.json"])


@pytest.mark.parametrize("files", [
	"- `**/package-lock.json`\n- `package.json`\n",
	"- `package.json`\n",
	"- `apps/*/yarn.lock`\n",
])
def test_lockfile_regen_grant_plan_without_exact_lockfile_grants_nothing(tmp_path: Path, files: str) -> None:
	plan = "Implementation Plan\n\n## Files likely to change\n" + files
	code, stdout, grant = _run_lockfile_regen_grant_cli(tmp_path, "Fix the failing check.\n", plan, [_lockfile_regen_grant_comment(plan)])
	assert code == 0
	assert stdout == "source=plan entries=0\n"
	assert grant == ""


@pytest.mark.parametrize("comments", [
	[_lockfile_regen_grant_comment(_LOCKFILE_REGEN_GRANT_PLAN, association="NONE")],
	[_lockfile_regen_grant_comment(_LOCKFILE_REGEN_GRANT_PLAN, association="CONTRIBUTOR", login="github-actions[bot]", user_type="User")],
	[_lockfile_regen_grant_comment(_LOCKFILE_REGEN_GRANT_PLAN, association="NONE", login="evil[bot]", user_type="Bot")],
	# A trusted comment whose body differs from the plan the run uses.
	[_lockfile_regen_grant_comment(_LOCKFILE_REGEN_GRANT_PLAN + "- `yarn.lock`\n")],
	# Unusable comments input.
	"not a list",
	[],
])
def test_lockfile_regen_grant_untrusted_plan_grants_nothing(tmp_path: Path, comments: object) -> None:
	code, stdout, grant = _run_lockfile_regen_grant_cli(tmp_path, "Fix the failing check.\n", _LOCKFILE_REGEN_GRANT_PLAN, comments)
	assert code == 0
	assert stdout == "source=none entries=0\n"
	assert grant == ""


def test_lockfile_regen_grant_plan_without_heading_is_untrusted() -> None:
	plan = "Some notes\n\n## Files likely to change\n- `package-lock.json`\n"
	assert guard.lockfile_regen_plan_grant("no list", plan, [_lockfile_regen_grant_comment(plan)]) == ("none", [])
	assert guard.lockfile_regen_plan_grant("no list", "", [_lockfile_regen_grant_comment("")]) == ("none", [])


@pytest.mark.parametrize("body", [
	_body("src/index.ts", "package.json"),
	"Task.\n\nfiles_touched:\n",
	"Task.\n\nfiles_touched:\n  this is not a list\n",
])
def test_lockfile_regen_grant_issue_body_block_wins_over_plan(tmp_path: Path, body: str) -> None:
	comments = [_lockfile_regen_grant_comment(_LOCKFILE_REGEN_GRANT_PLAN)]
	code, stdout, grant = _run_lockfile_regen_grant_cli(tmp_path, body, _LOCKFILE_REGEN_GRANT_PLAN, comments)
	assert code == 0
	assert stdout.startswith("source=issue_body entries=")
	assert "package-lock.json" not in grant
	# The grant bytes equal the issue-body allowlist written without the flag.
	_code, plain_stdout, plain_grant = _run_lockfile_regen_grant_cli(tmp_path, body, _LOCKFILE_REGEN_GRANT_PLAN, comments, extra_flag=False)
	assert grant == plain_grant
	assert plain_stdout == ""
	assert stdout == f"source=issue_body entries={len(plain_grant.splitlines())}\n"


def test_lockfile_regen_grant_flag_absent_keeps_default_path(tmp_path: Path) -> None:
	code, stdout, grant = _run_lockfile_regen_grant_cli(tmp_path, "Fix the failing check.\n", _LOCKFILE_REGEN_GRANT_PLAN,
		[_lockfile_regen_grant_comment(_LOCKFILE_REGEN_GRANT_PLAN)], extra_flag=False)
	assert code == guard.EXIT_SKIP_NO_ALLOWLIST
	assert stdout == "" and grant == ""
