#!/usr/bin/env python3
"""implement.yml "Approval automation-path hold preflight" (issue #10930).

A `/approved` that lands on an open `ai:automation-path-plan-hold:v1` marker
used to run the whole agent turn before the commit-time automation-path guard
refused (incident #10910). The step now asks the guard's own
`--check-automation-paths` first, with the grant file the job already wrote,
and stops before the agent when a held exact path is still not granted: one
comment, SKIP_IMPLEMENT + RESTORE_AWAITING_APPROVAL_ON_SKIP, no
`ai:scope-blocked`. Every other case keeps today's flow.
"""

from __future__ import annotations

import base64
import importlib.util
import json
import os
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

try:
	import yaml
except ModuleNotFoundError:
	# The credential-free pre-push gate image has no PyYAML; the helpers then
	# read the workflow text instead.
	yaml = None

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "implement.yml"
SCRIPTS = ROOT / "scripts"
STEP_NAME = "Approval automation-path hold preflight"
PREFLIGHT_SCRIPT = "implement_approval_hold_preflight.sh"
ISSUE = 10930
APPROVAL_ID = 9000
LOG_PREFIX = "IMPLEMENT_APPROVAL_HOLD_PREFLIGHT "
SELF_REPO = "shubhodeep1/coding-workflows"

pytestmark = pytest.mark.skipif(shutil.which("jq") is None, reason="jq is not installed")


def _guard_constants() -> tuple[str, str]:
	spec = importlib.util.spec_from_file_location("_ftsg_10930", SCRIPTS / "files_touched_scope_guard.py")
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module.AUTOMATION_GRANT_SCHEMA, module.PIPELINE_AUTHOR_OPEN_REASON


AUTOMATION_GRANT_SCHEMA, PIPELINE_AUTHOR_OPEN_REASON = _guard_constants()


def _indent_of(line: str) -> int:
	return len(line) - len(line.lstrip(" "))


def _step_names_from_text(text: str) -> list[str]:
	return [line.strip()[len("- name: "):] for line in text.splitlines() if line.strip().startswith("- name: ")]


def _step_from_text(text: str, key: str) -> list[str]:
	lines = text.splitlines()
	found: list[str] = []
	for i, line in enumerate(lines):
		if line.strip() != f"- name: {STEP_NAME}":
			continue
		item_indent = _indent_of(line)
		key_indent = item_indent + 2
		j = i + 1
		while j < len(lines) and (not lines[j].strip() or _indent_of(lines[j]) > item_indent):
			stripped = lines[j].strip()
			if _indent_of(lines[j]) == key_indent and key == "run" and stripped.startswith("run: |"):
				body: list[str] = []
				k = j + 1
				while k < len(lines) and (not lines[k].strip() or _indent_of(lines[k]) > key_indent):
					body.append(lines[k])
					k += 1
				while body and not body[-1].strip():
					body.pop()
				found.append(textwrap.dedent("\n".join(body)) + "\n")
				break
			if _indent_of(lines[j]) == key_indent and key == "if" and stripped.startswith("if: "):
				found.append(stripped[len("if: "):])
				break
			j += 1
	return found


def _steps_yaml() -> list[list[dict]]:
	data = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
	return [job.get("steps") or [] for job in (data.get("jobs") or {}).values()]


def _step_value(key: str) -> str:
	if yaml is None:
		values = _step_from_text(WORKFLOW.read_text(encoding="utf-8"), key)
	else:
		values = [step.get(key, "") for steps in _steps_yaml() for step in steps if step.get("name") == STEP_NAME]
	assert len(values) == 1, f"expected exactly one step named {STEP_NAME!r}, found {len(values)}"
	return values[0]


def _step_run() -> str:
	run = _step_value("run")
	assert "${{" not in run
	return run


def _comment(cid: int, ts: str, body: str, login: str = "shubhodeep1", assoc: str = "OWNER") -> dict:
	return {"id": cid, "created_at": ts, "body": body, "user": {"login": login, "type": "User"}, "author_association": assoc}


def _plan(cid: int = 10, ts: str = "2026-12-08T07:00:00Z") -> dict:
	return _comment(cid, ts, "Implementation Plan\n\nDo the thing.\n\n<!-- ai:plan-proposal:v1 -->")


def _hold_body(paths: object, reason: str = "path_not_granted", issue: int = ISSUE, raw_b64: str | None = None) -> str:
	b64 = raw_b64 if raw_b64 is not None else base64.b64encode(json.dumps(paths).encode()).decode()
	return (
		"**Automatic approval withheld: the plan lists automation paths without a trusted exact grant.**\n\n"
		f"<!-- ai:automation-path-plan-hold:v1 issue={issue} reason={reason} source=plan paths={b64} -->"
	)


def _hold(paths: object, cid: int = 20, ts: str = "2026-12-08T07:01:00Z", login: str = "ai-bot[bot]",
	assoc: str = "NONE", **kwargs) -> dict:
	return _comment(cid, ts, _hold_body(paths, **kwargs), login=login, assoc=assoc)


def _approval(ts: str = "2026-12-08T07:52:00Z") -> dict:
	return _comment(APPROVAL_ID, ts, "/approved")


def _grant(paths: list[str], open_grant: bool = False) -> dict:
	return {
		"schema_version": AUTOMATION_GRANT_SCHEMA,
		"issue_number": ISSUE,
		"trusted": True,
		"open": open_grant,
		"reason": PIPELINE_AUTHOR_OPEN_REASON if open_grant else "granted",
		"author_login": "shubhodeep1",
		"author_association": "OWNER",
		"paths": [] if open_grant else paths,
	}


def _run(tmp_path: Path, comments: list[dict], grant: dict | None, extra_env: dict | None = None,
	gh_rc: int = 0) -> tuple[subprocess.CompletedProcess, str, list[list[str]]]:
	stub_dir = tmp_path / "bin"
	stub_dir.mkdir(exist_ok=True)
	gh_log = tmp_path / "gh.log"
	stub = stub_dir / "gh"
	stub.write_text(
		"#!/usr/bin/env python3\n"
		"import json, os, sys\n"
		"with open(os.environ['GH_STUB_LOG'], 'a', encoding='utf-8') as handle:\n"
		"    handle.write(json.dumps(sys.argv[1:]) + '\\n')\n"
		"sys.exit(int(os.environ.get('GH_STUB_RC', '0')))\n",
		encoding="utf-8",
	)
	stub.chmod(0o755)
	comments_file = tmp_path / "comments.json"
	comments_file.write_text(json.dumps(comments), encoding="utf-8")
	grant_file = tmp_path / "automation_path_grant.json"
	if grant is not None:
		grant_file.write_text(json.dumps(grant) + "\n", encoding="utf-8")
	github_env = tmp_path / "github_env"
	github_env.write_text("", encoding="utf-8")
	env = {key: value for key, value in os.environ.items() if key not in {
		"HEAL_ROUTE", "IMPLEMENT_APPROVAL_HOLD_PREFLIGHT_ENABLED", "AI_COMMENT_SIGNING_SECRET", "GH_TOKEN",
		"ALLOW_WORKFLOW_EDITS", "RUNTIME_DIR",
	}}
	env.update({
		"PATH": f"{stub_dir}{os.pathsep}{env.get('PATH', '')}",
		"GH_STUB_LOG": str(gh_log),
		"GH_STUB_RC": str(gh_rc),
		"GITHUB_ENV": str(github_env),
		"GITHUB_REPOSITORY": SELF_REPO,
		"ISSUE_NUMBER": str(ISSUE),
		"APPROVAL_COMMENT_ID": str(APPROVAL_ID),
		"ISSUE_COMMENTS_FILE": str(comments_file),
		"AUTOMATION_PATH_GRANT_FILE": str(grant_file),
		"ALLOW_WORKFLOW_EDITS": "true",
		"SUPPORT_SCRIPTS_DIR": str(SCRIPTS),
		"IMPLEMENT_STAGED_SUPPORT_RUN_DIR": str(SCRIPTS),
		"TMPDIR": str(tmp_path),
		"GH_RETRY_MAX_ATTEMPTS": "1",
	})
	env.update(extra_env or {})
	result = subprocess.run(
		["bash", "-c", _step_run()], env=env, cwd=tmp_path, capture_output=True, text=True, timeout=120, check=False,
	)
	calls = [json.loads(line) for line in gh_log.read_text(encoding="utf-8").splitlines()] if gh_log.exists() else []
	return result, github_env.read_text(encoding="utf-8"), calls


def _log_lines(result: subprocess.CompletedProcess) -> list[str]:
	return [line for line in result.stdout.splitlines() if line.startswith(LOG_PREFIX)]


def _assert_outcome(result: subprocess.CompletedProcess, line: str) -> None:
	assert result.returncode == 0, result.stdout + result.stderr
	assert _log_lines(result) == [line], result.stdout + result.stderr


def _comment_bodies(calls: list[list[str]], repo: str = SELF_REPO) -> list[str]:
	bodies = []
	for call in calls:
		if call[:2] == ["api", f"repos/{repo}/issues/{ISSUE}/comments"]:
			idx = call.index("-f")
			assert call[idx + 1].startswith("body=")
			bodies.append(call[idx + 1][len("body="):])
	return bodies


def _assert_unchanged(github_env: str, calls: list[list[str]]) -> None:
	assert github_env == ""
	assert calls == []


def test_hold_with_ungranted_path_refuses_before_agent(tmp_path: Path) -> None:
	comments = [_plan(), _hold(["scripts/x.sh", ".github/workflows/y.yml"]), _approval()]
	result, github_env, calls = _run(tmp_path, comments, _grant(["scripts/x.sh"]))
	_assert_outcome(result, f"IMPLEMENT_APPROVAL_HOLD_PREFLIGHT outcome=refused issue={ISSUE} reason=path_not_granted paths=1")
	assert f"AI_PHASE_GATE_V1 phase=implement gate=approval_hold_preflight reason=path_not_granted outcome=skip issue={ISSUE}" in result.stdout
	assert "SKIP_IMPLEMENT=true" in github_env.splitlines()
	assert "RESTORE_AWAITING_APPROVAL_ON_SKIP=true" in github_env.splitlines()
	bodies = _comment_bodies(calls)
	assert len(calls) == 1 and len(bodies) == 1
	body = bodies[0]
	assert "- .github/workflows/y.yml" in body
	assert "- scripts/x.sh" not in body
	assert "files_touched" in body
	assert body.rstrip().endswith(f"<!-- ai:approval-hold-preflight:v1 issue={ISSUE} approval={APPROVAL_ID} paths=1 -->")
	assert not body.lstrip().lower().startswith("/approved")
	assert "ai:scope-blocked" not in json.dumps(calls)


def test_hold_paths_now_granted_continues(tmp_path: Path) -> None:
	comments = [_plan(), _hold(["scripts/x.sh", ".github/workflows/y.yml"]), _approval()]
	result, github_env, calls = _run(tmp_path, comments, _grant(["scripts/x.sh", ".github/workflows/y.yml"]))
	_assert_outcome(result, f"IMPLEMENT_APPROVAL_HOLD_PREFLIGHT outcome=cleared issue={ISSUE} reason=granted paths=2")
	_assert_unchanged(github_env, calls)


def test_open_pipeline_grant_clears(tmp_path: Path) -> None:
	comments = [_plan(), _hold(["scripts/x.sh"]), _approval()]
	result, github_env, calls = _run(tmp_path, comments, _grant([], open_grant=True))
	_assert_outcome(result, f"IMPLEMENT_APPROVAL_HOLD_PREFLIGHT outcome=cleared issue={ISSUE} reason=granted paths=1")
	_assert_unchanged(github_env, calls)


def test_no_hold_marker_is_unchanged(tmp_path: Path) -> None:
	result, github_env, calls = _run(tmp_path, [_plan(), _approval()], _grant([]))
	_assert_outcome(result, f"IMPLEMENT_APPROVAL_HOLD_PREFLIGHT outcome=none issue={ISSUE} reason=no_hold paths=0")
	_assert_unchanged(github_env, calls)


def test_untrusted_hold_marker_is_ignored(tmp_path: Path) -> None:
	comments = [_plan(), _hold([".github/workflows/y.yml"], login="stranger", assoc="NONE"), _approval()]
	result, github_env, calls = _run(tmp_path, comments, _grant([]))
	_assert_outcome(result, f"IMPLEMENT_APPROVAL_HOLD_PREFLIGHT outcome=none issue={ISSUE} reason=no_hold paths=0")
	_assert_unchanged(github_env, calls)


def test_hold_before_newest_plan_is_ignored(tmp_path: Path) -> None:
	comments = [_plan(10, "2026-12-08T06:00:00Z"), _hold([".github/workflows/y.yml"], ts="2026-12-08T06:01:00Z"),
		_plan(30, "2026-12-08T07:30:00Z"), _approval()]
	result, github_env, calls = _run(tmp_path, comments, _grant([]))
	_assert_outcome(result, f"IMPLEMENT_APPROVAL_HOLD_PREFLIGHT outcome=none issue={ISSUE} reason=no_hold paths=0")
	_assert_unchanged(github_env, calls)


def test_hold_for_other_issue_is_ignored(tmp_path: Path) -> None:
	comments = [_plan(), _hold([".github/workflows/y.yml"], issue=1), _approval()]
	result, github_env, calls = _run(tmp_path, comments, _grant([]))
	_assert_outcome(result, f"IMPLEMENT_APPROVAL_HOLD_PREFLIGHT outcome=none issue={ISSUE} reason=no_hold paths=0")
	_assert_unchanged(github_env, calls)


def test_glob_or_directory_only_paths_skip(tmp_path: Path) -> None:
	comments = [_plan(), _hold(["scripts/**", ".github/workflows/", "scripts/../x.sh"]), _approval()]
	result, github_env, calls = _run(tmp_path, comments, _grant([]))
	_assert_outcome(result, f"IMPLEMENT_APPROVAL_HOLD_PREFLIGHT outcome=skipped issue={ISSUE} reason=no_exact_paths paths=0")
	_assert_unchanged(github_env, calls)


def test_heal_route_skips(tmp_path: Path) -> None:
	comments = [_plan(), _hold([".github/workflows/y.yml"]), _approval()]
	result, github_env, calls = _run(tmp_path, comments, _grant([]), {"HEAL_ROUTE": "true"})
	_assert_outcome(result, f"IMPLEMENT_APPROVAL_HOLD_PREFLIGHT outcome=skipped issue={ISSUE} reason=heal_route paths=0")
	_assert_unchanged(github_env, calls)


def test_heal_scope_hold_reason_is_skipped(tmp_path: Path) -> None:
	comments = [_plan(), _hold([".github/workflows/y.yml"], reason="heal_scope_plan_out_of_scope"), _approval()]
	result, github_env, calls = _run(tmp_path, comments, _grant([]))
	_assert_outcome(result, f"IMPLEMENT_APPROVAL_HOLD_PREFLIGHT outcome=none issue={ISSUE} reason=no_hold paths=0")
	_assert_unchanged(github_env, calls)


def test_unreadable_marker_skips(tmp_path: Path) -> None:
	comments = [_plan(), _hold(None, raw_b64="bm90LWpzb24="), _approval()]
	result, github_env, calls = _run(tmp_path, comments, _grant([]))
	_assert_outcome(result, f"IMPLEMENT_APPROVAL_HOLD_PREFLIGHT outcome=skipped issue={ISSUE} reason=marker_unreadable paths=0")
	_assert_unchanged(github_env, calls)


def test_missing_helper_does_not_refuse(tmp_path: Path) -> None:
	# No trusted copy of the preflight script: the step itself fails open.
	comments = [_plan(), _hold([".github/workflows/y.yml"]), _approval()]
	result, github_env, calls = _run(tmp_path, comments, _grant([]),
		{"IMPLEMENT_STAGED_SUPPORT_RUN_DIR": str(tmp_path / "missing")})
	_assert_outcome(result, f"IMPLEMENT_APPROVAL_HOLD_PREFLIGHT outcome=skipped issue={ISSUE} reason=helper_unavailable paths=0")
	_assert_unchanged(github_env, calls)


def test_symlinked_preflight_script_is_not_run(tmp_path: Path) -> None:
	staged = tmp_path / "staged"
	staged.mkdir()
	(staged / PREFLIGHT_SCRIPT).symlink_to(SCRIPTS / PREFLIGHT_SCRIPT)
	comments = [_plan(), _hold([".github/workflows/y.yml"]), _approval()]
	result, github_env, calls = _run(tmp_path, comments, _grant([]), {"IMPLEMENT_STAGED_SUPPORT_RUN_DIR": str(staged)})
	_assert_outcome(result, f"IMPLEMENT_APPROVAL_HOLD_PREFLIGHT outcome=skipped issue={ISSUE} reason=helper_unavailable paths=0")
	_assert_unchanged(github_env, calls)


def test_missing_scope_guard_does_not_refuse(tmp_path: Path) -> None:
	# The preflight script is staged but the scope guard beside it is not.
	staged = tmp_path / "staged"
	staged.mkdir()
	shutil.copy2(SCRIPTS / PREFLIGHT_SCRIPT, staged / PREFLIGHT_SCRIPT)
	comments = [_plan(), _hold([".github/workflows/y.yml"]), _approval()]
	result, github_env, calls = _run(tmp_path, comments, _grant([]), {"IMPLEMENT_STAGED_SUPPORT_RUN_DIR": str(staged)})
	_assert_outcome(result, f"IMPLEMENT_APPROVAL_HOLD_PREFLIGHT outcome=skipped issue={ISSUE} reason=helper_unavailable paths=1")
	_assert_unchanged(github_env, calls)


def test_switch_off_disables(tmp_path: Path) -> None:
	comments = [_plan(), _hold([".github/workflows/y.yml"]), _approval()]
	result, github_env, calls = _run(tmp_path, comments, _grant([]), {"IMPLEMENT_APPROVAL_HOLD_PREFLIGHT_ENABLED": "FALSE"})
	_assert_outcome(result, f"IMPLEMENT_APPROVAL_HOLD_PREFLIGHT outcome=skipped issue={ISSUE} reason=disabled paths=0")
	_assert_unchanged(github_env, calls)


def test_workflow_edits_disabled_refuses_with_generic_wording(tmp_path: Path) -> None:
	comments = [_plan(), _hold(["scripts/x.sh"]), _approval()]
	result, github_env, calls = _run(tmp_path, comments, _grant(["scripts/x.sh"]), {"ALLOW_WORKFLOW_EDITS": "false"})
	_assert_outcome(result, f"IMPLEMENT_APPROVAL_HOLD_PREFLIGHT outcome=refused issue={ISSUE} reason=workflow_edits_disabled paths=1")
	assert "SKIP_IMPLEMENT=true" in github_env.splitlines()
	bodies = _comment_bodies(calls)
	assert len(bodies) == 1
	assert "would refuse these files" in bodies[0]
	assert "Add these exact lines" not in bodies[0]


def test_workflow_only_hold_with_workflow_edits_disabled_skips(tmp_path: Path) -> None:
	# The commit path discards .github/workflows edits when ALLOW_WORKFLOW_EDITS
	# is off, so the commit guard never refuses them; the preflight must not.
	comments = [_plan(), _hold([".github/workflows/y.yml"]), _approval()]
	result, github_env, calls = _run(tmp_path, comments, _grant([]), {"ALLOW_WORKFLOW_EDITS": "false"})
	_assert_outcome(result, f"IMPLEMENT_APPROVAL_HOLD_PREFLIGHT outcome=skipped issue={ISSUE} reason=no_exact_paths paths=0")
	_assert_unchanged(github_env, calls)


def test_mixed_hold_with_workflow_edits_disabled_checks_only_non_workflow_paths(tmp_path: Path) -> None:
	comments = [_plan(), _hold(["scripts/x.sh", ".github/workflows/y.yml"]), _approval()]
	result, github_env, calls = _run(tmp_path, comments, _grant(["scripts/x.sh"]), {"ALLOW_WORKFLOW_EDITS": "false"})
	_assert_outcome(result, f"IMPLEMENT_APPROVAL_HOLD_PREFLIGHT outcome=refused issue={ISSUE} reason=workflow_edits_disabled paths=1")
	body = _comment_bodies(calls)[0]
	assert "- scripts/x.sh" in body
	assert ".github/workflows/y.yml" not in body


def test_missing_grant_file_fails_open(tmp_path: Path) -> None:
	comments = [_plan(), _hold([".github/workflows/y.yml"]), _approval()]
	result, github_env, calls = _run(tmp_path, comments, None)
	_assert_outcome(result, f"IMPLEMENT_APPROVAL_HOLD_PREFLIGHT outcome=skipped issue={ISSUE} reason=helper_failed paths=1")
	_assert_unchanged(github_env, calls)


def test_grant_error_fallback_record_fails_open(tmp_path: Path) -> None:
	# The --emit-automation-grant fallback record (issue_number null) reads as
	# grant_issue_mismatch in the guard; it is an error, not a decision.
	fallback = {"schema_version": AUTOMATION_GRANT_SCHEMA, "issue_number": None, "trusted": False, "open": False,
		"reason": "grant_error", "author_login": "", "author_association": "", "paths": []}
	comments = [_plan(), _hold([".github/workflows/y.yml"]), _approval()]
	result, github_env, calls = _run(tmp_path, comments, fallback)
	_assert_outcome(result, f"IMPLEMENT_APPROVAL_HOLD_PREFLIGHT outcome=skipped issue={ISSUE} reason=helper_failed paths=1")
	_assert_unchanged(github_env, calls)


def test_identity_unavailable_grant_fails_open(tmp_path: Path) -> None:
	grant = dict(_grant([]), trusted=False, reason="identity_unavailable")
	comments = [_plan(), _hold([".github/workflows/y.yml"]), _approval()]
	result, github_env, calls = _run(tmp_path, comments, grant)
	_assert_outcome(result, f"IMPLEMENT_APPROVAL_HOLD_PREFLIGHT outcome=skipped issue={ISSUE} reason=helper_failed paths=1")
	_assert_unchanged(github_env, calls)


def test_consumer_template_paths_are_left_out(tmp_path: Path) -> None:
	# Consumer commits never stage prompts/, .github/prompts/, .github/scripts/
	# or (without scripts/.gitignore) scripts/, so the commit guard never refuses them.
	comments = [_plan(), _hold(["prompts/mode-x.txt", ".github/prompts/a.txt", ".github/scripts/b.sh", "scripts/c.sh"]),
		_approval()]
	result, github_env, calls = _run(tmp_path, comments, _grant([]), {"GITHUB_REPOSITORY": "owner/repo"})
	_assert_outcome(result, f"IMPLEMENT_APPROVAL_HOLD_PREFLIGHT outcome=skipped issue={ISSUE} reason=no_exact_paths paths=0")
	_assert_unchanged(github_env, calls)


def test_consumer_fetched_helpers_left_out_own_scripts_checked(tmp_path: Path) -> None:
	(tmp_path / "scripts").mkdir()
	(tmp_path / "scripts" / ".gitignore").write_text("# Auto-generated\nx.sh\n__pycache__/\n.gitignore\n", encoding="utf-8")
	comments = [_plan(), _hold(["scripts/x.sh", "scripts/__pycache__/m.pyc", "scripts/own.sh", ".github/workflows/y.yml"]),
		_approval()]
	result, github_env, calls = _run(tmp_path, comments, _grant([".github/workflows/y.yml"]), {"GITHUB_REPOSITORY": "owner/repo"})
	_assert_outcome(result, f"IMPLEMENT_APPROVAL_HOLD_PREFLIGHT outcome=refused issue={ISSUE} reason=path_not_granted paths=1")
	body = _comment_bodies(calls, "owner/repo")[0]
	assert "- scripts/own.sh" in body
	assert "scripts/x.sh" not in body
	assert "__pycache__" not in body


def test_origin_unverified_hold_names_missing_footer_line(tmp_path: Path) -> None:
	# #11465: a pipeline-written issue whose source cannot be verified stays
	# held; the comment says which footer line is missing.
	footer_line = "`- Replaces: #<issue or PR number>`"
	grant = dict(_grant([]), trusted=False, reason="origin_unverified")
	comments = [_plan(), _hold([".github/workflows/y.yml"], reason="origin_unverified"), _approval()]
	result, github_env, calls = _run(tmp_path, comments, grant)
	_assert_outcome(result, f"IMPLEMENT_APPROVAL_HOLD_PREFLIGHT outcome=refused issue={ISSUE} reason=origin_unverified paths=1")
	assert "SKIP_IMPLEMENT=true" in github_env.splitlines()
	body = _comment_bodies(calls)[0]
	assert "Reason: `origin_unverified`" in body
	assert footer_line in body
	assert "- Parent issue: #<n>" in body
	assert body.rstrip().endswith(f"<!-- ai:approval-hold-preflight:v1 issue={ISSUE} approval={APPROVAL_ID} paths=1 -->")
	assert body.count("<!--") == 1
	# Other reasons do not carry the footer sentence.
	other = tmp_path / "other"
	other.mkdir()
	result, _, calls = _run(other, [_plan(), _hold([".github/workflows/y.yml"]), _approval()], _grant([]))
	_assert_outcome(result, f"IMPLEMENT_APPROVAL_HOLD_PREFLIGHT outcome=refused issue={ISSUE} reason=path_not_granted paths=1")
	assert footer_line not in _comment_bodies(calls)[0]


def test_failed_comment_post_still_skips(tmp_path: Path) -> None:
	comments = [_plan(), _hold([".github/workflows/y.yml"]), _approval()]
	result, github_env, calls = _run(tmp_path, comments, _grant([]), gh_rc=1)
	_assert_outcome(result, f"IMPLEMENT_APPROVAL_HOLD_PREFLIGHT outcome=refused issue={ISSUE} reason=path_not_granted paths=1")
	assert "::warning::Could not post the approval hold preflight comment" in result.stdout
	assert "SKIP_IMPLEMENT=true" in github_env.splitlines()
	assert "RESTORE_AWAITING_APPROVAL_ON_SKIP=true" in github_env.splitlines()
	assert len(calls) == 1


def test_hostile_path_characters_are_removed_from_comment(tmp_path: Path) -> None:
	hostile = "scripts/a`b<!--x-->$(id).sh"
	comments = [_plan(), _hold([hostile]), _approval()]
	result, github_env, calls = _run(tmp_path, comments, _grant([]))
	_assert_outcome(result, f"IMPLEMENT_APPROVAL_HOLD_PREFLIGHT outcome=refused issue={ISSUE} reason=path_not_granted paths=1")
	body = _comment_bodies(calls)[0]
	assert "- scripts/ab--x--id.sh" in body
	assert "<!--x" not in body
	assert "$(id)" not in body
	assert "unsafe character(s) removed for display" in body
	assert body.count("<!--") == 1


def test_plus_and_at_path_characters_are_kept_in_comment(tmp_path: Path) -> None:
	# The guard grants paths with @ and + (_PLAN_GRANT_SEGMENT_RE), so the listed
	# files_touched line must equal the denied path.
	denied = "scripts/a+b@c.py"
	comments = [_plan(), _hold([denied]), _approval()]
	result, github_env, calls = _run(tmp_path, comments, _grant([]))
	_assert_outcome(result, f"IMPLEMENT_APPROVAL_HOLD_PREFLIGHT outcome=refused issue={ISSUE} reason=path_not_granted paths=1")
	body = _comment_bodies(calls)[0]
	assert f"- {denied}\n" in body
	assert "unsafe character(s) removed for display" not in body
	assert body.count("<!--") == 1


def test_step_sits_between_claim_and_override() -> None:
	if yaml is None:
		names = _step_names_from_text(WORKFLOW.read_text(encoding="utf-8"))
	else:
		names = next(
			[step.get("name") for step in steps]
			for steps in _steps_yaml()
			if any(step.get("name") == STEP_NAME for step in steps)
		)
	idx = names.index(STEP_NAME)
	assert names[idx - 1] == "Claim /approved command"
	assert names[idx + 1] == "Unblock judge bulk-delete override"
	assert _step_value("if") == "env.SKIP_IMPLEMENT != 'true'"
	run = _step_run()
	# The body lives in scripts/ (size guard) and runs only from the trusted
	# staged copy, never through the re-inlined IMPLEMENT_STEP_SCRIPT wrapper.
	assert f'"${{IMPLEMENT_STAGED_SUPPORT_RUN_DIR:-}}/{PREFLIGHT_SCRIPT}"' in run
	assert '[ -L "${hold_preflight_script}" ]' in run
	assert "IMPLEMENT_STEP_SCRIPT=" not in run
	body = (SCRIPTS / PREFLIGHT_SCRIPT).read_text(encoding="utf-8")
	assert "--check-automation-paths" in body
	assert "ai:scope-blocked" not in run + body
	assert os.access(SCRIPTS / PREFLIGHT_SCRIPT, os.X_OK)


def test_preflight_script_is_staged_as_optional_support() -> None:
	stager = (SCRIPTS / "stage_support_for_phase.sh").read_text(encoding="utf-8")
	listing = subprocess.run(["bash", str(SCRIPTS / "stage_support_for_phase.sh"), "implement", "--list"],
		capture_output=True, text=True, timeout=60, check=True).stdout.split()
	assert PREFLIGHT_SCRIPT in listing
	implement_case = stager.split("\timplement)\n", 1)[1]
	assert PREFLIGHT_SCRIPT in implement_case.split("stage_support_optional_scripts=(", 1)[1].split(")", 1)[0]
	assert PREFLIGHT_SCRIPT not in implement_case.split("stage_support_required_scripts=(", 1)[1].split(")", 1)[0]
	workflow = WORKFLOW.read_text(encoding="utf-8")
	assert f"for f in {PREFLIGHT_SCRIPT}; do" in workflow
