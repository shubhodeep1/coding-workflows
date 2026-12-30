#!/usr/bin/env python3
"""Contract tests for the files_touched glob-grant lint (#10996).

A `files_touched` glob over an automation path (`scripts/**`, `.github/**`)
never counts as a trusted exact grant, so the plan stage holds the plan with
`path_not_granted`. These tests lock the two places that warn about it:

  * clarify's `Fetch issue comments` step runs
    `files_touched_scope_guard.py --lint-grant` on the issue body that
    `Fetch issue metadata` wrote and posts one advisory comment per issue body
    revision (marker `ai:files-touched-glob-lint:v1`), deduped against the
    trusted comments of the existing snapshot;
  * plan's `Auto-approve clear plan` hold comment names the glob grants when
    the gate holds with `path_not_granted`.

Both run the real workflow `run:` text against stubs, so the behaviour is
checked against production code rather than a reimplementation.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

import pytest
import yaml


REPO_ROOT = Path(__file__).resolve().parent.parent
CLARIFY_WF = REPO_ROOT / ".github" / "workflows" / "clarify.yml"
PLAN_WF = REPO_ROOT / ".github" / "workflows" / "plan.yml"
STAGE_HELPER = REPO_ROOT / "scripts" / "stage_support_for_phase.sh"
LINT_START = "# #10996: files_touched glob-grant advisory."
MARKER_PREFIX = "<!-- ai:files-touched-glob-lint:v1 issue="
GLOB_BODY = "## Scope\n\nfiles_touched:\n  - scripts/**\n  - tests/**\n  - .github/workflows/*\n"


def _step(path: Path, name: str) -> dict:
	workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
	for job in workflow["jobs"].values():
		for step in job.get("steps", []):
			if step.get("name") == name:
				return step
	raise AssertionError(f"missing step {name!r} in {path.name}")


def _require_tools() -> None:
	for tool in ("bash", "jq", "sha256sum"):
		if shutil.which(tool) is None:
			pytest.skip(f"{tool} is not available")


def _clarify_lint_block() -> str:
	run = _step(CLARIFY_WF, "Fetch issue comments")["run"]
	start = run.index(LINT_START)
	return run[start:].replace("${{ github.repository }}", "owner/repo")


def _run_clarify_lint(tmp: Path, body: str, comments: list, *, enabled: str = "true",
		support_dir: Path | None = None) -> tuple[subprocess.CompletedProcess, str | None]:
	(tmp / "issue_body.txt").write_text(body, encoding="utf-8")
	(tmp / "comments.json").write_text(json.dumps(comments), encoding="utf-8")
	posted = tmp / "posted.txt"
	if posted.exists():
		posted.unlink()
	script = (
		"set -euo pipefail\n"
		"gh_retry() { for a in \"$@\"; do case \"$a\" in body=*) printf '%s' \"${a#body=}\" > \"${POSTED_FILE}\";; esac; done; }\n"
		+ _clarify_lint_block()
	)
	env = dict(os.environ)
	env.update({
		"ISSUE_NUMBER": "42",
		"RUNTIME_DIR": str(tmp),
		"ISSUE_ALL_COMMENTS_FILE": str(tmp / "comments.json"),
		"SUPPORT_SCRIPTS_DIR": str(support_dir or (REPO_ROOT / "scripts")),
		"FILES_TOUCHED_GLOB_LINT_ENABLED": enabled,
		"POSTED_FILE": str(posted),
		"PYTHONDONTWRITEBYTECODE": "1",
	})
	run = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, check=False)
	return run, (posted.read_text(encoding="utf-8") if posted.exists() else None)


def test_clarify_step_runs_lint_with_default_on_switch() -> None:
	step = _step(CLARIFY_WF, "Fetch issue comments")
	assert step["env"]["FILES_TOUCHED_GLOB_LINT_ENABLED"] == "${{ vars.FILES_TOUCHED_GLOB_LINT_ENABLED || 'true' }}"
	block = _clarify_lint_block()
	assert '"${SUPPORT_SCRIPTS_DIR:-scripts}/files_touched_scope_guard.py"' in block
	assert '--lint-grant --issue-body-file "${glob_lint_body_file}"' in block
	assert 'glob_lint_body_file="${RUNTIME_DIR}/issue_body.txt"' in block
	assert "<!-- ai:files-touched-glob-lint:v1 issue=${ISSUE_NUMBER} body=${glob_lint_sha} -->" in block
	assert '"${glob_lint_dedupe_filter}" "${ISSUE_ALL_COMMENTS_FILE}"' in block
	# The dedupe check runs before the post and the block can never fail the step.
	assert block.index("glob_lint_dedupe_filter}") < block.index("gh_retry gh api")
	assert ') || echo "::warning::FILES_TOUCHED_GLOB_LINT phase=clarify' in block


def test_clarify_lint_posts_once_per_body_revision() -> None:
	_require_tools()
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		run, posted = _run_clarify_lint(tmp, GLOB_BODY, [])
		assert run.returncode == 0, run.stderr
		assert "outcome=posted entries=2" in run.stdout
		assert posted is not None
		assert "- `scripts/**` (prefix `scripts`)" in posted
		assert "- `.github/workflows/*` (prefix `.github`)" in posted
		assert "tests/**" not in posted
		assert "blocks nothing" in posted
		marker = posted.strip().splitlines()[-1]
		assert marker.startswith(MARKER_PREFIX + "42 body=") and marker.endswith(" -->")

		# A trusted comment with the same marker: duplicate, nothing posted.
		for trusted in ({"user": {"login": "app[bot]"}, "author_association": "NONE"},
				{"user": {"login": "maint"}, "author_association": "MEMBER"}):
			run, again = _run_clarify_lint(tmp, GLOB_BODY, [dict(trusted, body=posted)])
			assert run.returncode == 0 and "outcome=duplicate" in run.stdout and again is None

		# An untrusted copy of the marker does not suppress the advisory.
		run, again = _run_clarify_lint(tmp, GLOB_BODY, [{"user": {"login": "drive-by"}, "author_association": "NONE", "body": posted}])
		assert "outcome=posted" in run.stdout and again == posted

		# A new body revision gets a new marker, so it posts again.
		run, revised = _run_clarify_lint(tmp, GLOB_BODY + "\nedited\n",
			[{"user": {"login": "app[bot]"}, "author_association": "NONE", "body": posted}])
		assert "outcome=posted" in run.stdout and revised is not None
		assert revised.strip().splitlines()[-1] != marker


def test_clarify_lint_clean_disabled_and_helper_absent() -> None:
	_require_tools()
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		run, posted = _run_clarify_lint(tmp, "files_touched:\n  - scripts/foo.sh\n  - tests/**\n", [])
		assert run.returncode == 0 and "outcome=clean entries=0" in run.stdout and posted is None
		run, posted = _run_clarify_lint(tmp, GLOB_BODY, [], enabled="False")
		assert run.returncode == 0 and "outcome=disabled" in run.stdout and posted is None
		empty_support = tmp / "support"
		empty_support.mkdir()
		run, posted = _run_clarify_lint(tmp, GLOB_BODY, [], support_dir=empty_support)
		assert run.returncode == 0 and "reason=helper_absent" in run.stdout and posted is None
		# An older guard without --lint-grant exits 2: skipped, never clean.
		old_support = tmp / "old_support"
		old_support.mkdir()
		(old_support / "files_touched_scope_guard.py").write_text("import sys\nsys.exit(2)\n", encoding="utf-8")
		run, posted = _run_clarify_lint(tmp, GLOB_BODY, [], support_dir=old_support)
		assert run.returncode == 0 and "reason=helper_failed" in run.stdout and "outcome=clean" not in run.stdout and posted is None


def test_clarify_stages_guard_as_optional_helper() -> None:
	listing = subprocess.run(["bash", str(STAGE_HELPER), "clarify", "--list"], capture_output=True, text=True, check=False)
	assert listing.returncode == 0, listing.stderr
	assert "files_touched_scope_guard.py" in listing.stdout.split()
	stage_run = _step(CLARIFY_WF, "Stage workflow support files")["run"]
	assert "for f in files_touched_scope_guard.py; do" in stage_run


def _plan_hold_program() -> str:
	run = _step(PLAN_WF, "Auto-approve clear plan")["run"]
	head = '--argjson glob "${glob_lint_json}" \''
	start = run.index(head) + len(head)
	end = run.index("' 2>/dev/null)\"; then", start)
	return run[start:end]


def _render_hold(reason: str, glob: list[str]) -> str:
	paths = ["scripts/a.sh", "scripts/b.sh"]
	run = subprocess.run(
		["jq", "-rn", "--argjson", "paths", json.dumps(paths), "--arg", "issue", "42", "--arg", "reason", reason,
			"--arg", "detail", reason, "--arg", "source", "plan", "--arg", "b64", "", "--arg", "heal", "false",
			"--argjson", "glob", json.dumps(glob), _plan_hold_program()],
		capture_output=True, text=True, check=False)
	assert run.returncode == 0, run.stderr
	return run.stdout


def test_plan_hold_names_glob_grants_only_for_path_not_granted() -> None:
	_require_tools()
	step = _step(PLAN_WF, "Auto-approve clear plan")
	assert step["env"]["FILES_TOUCHED_GLOB_LINT_ENABLED"] == "${{ vars.FILES_TOUCHED_GLOB_LINT_ENABLED || 'true' }}"
	run = step["run"]
	assert '--lint-grant --issue-body-file "${glob_lint_body_file}"' in run
	assert 'if [ "${AUTOMATION_PATH_GATE_REASON}" = "path_not_granted" ]; then' in run
	assert "printf '%s' \"${CURRENT_ISSUE_JSON:-}\" | jq -r '.body // \"\"'" in run
	held = _render_hold("path_not_granted", ["scripts/**", ".github/<x>*"])
	assert "Issue was filed with glob grants: `scripts/**`, `.github/x*`." in held
	assert "<!-- ai:automation-path-plan-hold:v1 issue=42 reason=path_not_granted source=plan paths= -->" in held
	assert "glob grants" not in _render_hold("path_not_granted", [])
	assert "glob grants" not in _render_hold("plan_gate_error", ["scripts/**"])
