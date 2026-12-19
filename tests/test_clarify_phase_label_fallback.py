#!/usr/bin/env python3
"""The clarify phase label add falls back to gh issue edit and fails closed.

Issue #11453 (run 50094051533): the "Set clarification phase label" step's
REST labels POST failed on all 5 gh_retry attempts with
``unexpected end of JSON input`` and the step exited 1. The step now retries
the add once through ``gh issue edit --add-label`` and still fails when both
paths fail, because later steps rely on ``ai:clarification``. gh_retry also
names the empty-error-body case once on its final failure.
"""

from __future__ import annotations

import os
import re
import subprocess
import textwrap
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
CLARIFY_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "clarify.yml"
GH_HELPERS = REPO_ROOT / "scripts" / "gh_helpers.sh"

STEP_NAME = "Set clarification phase label"
REST_CALL = "api -X POST repos/consumer/repo/issues/5/labels -f labels[]=ai:clarification"
EDIT_CALL = "issue edit 5 --repo consumer/repo --add-label ai:clarification"
FALLBACK_WARNING = (
	"::warning::Adding ai:clarification to issue #5 through the REST labels endpoint failed; "
	"retrying through gh issue edit."
)
FALLBACK_NOTICE = "::notice::ai:clarification added to issue #5 through the gh issue edit fallback"
FALLBACK_ERROR = (
	"::error::Could not add ai:clarification to issue #5 through the REST labels endpoint or gh issue edit"
)
EMPTY_BODY_HINT = (
	"::warning::  gh_retry: gh could not parse an empty error response "
	"(unexpected end of JSON input); GitHub likely returned an HTTP error status with no body"
)

# Fake gh for the step: logs argv, fails the REST POST or the issue edit on demand.
STEP_FAKE_GH = r"""#!/usr/bin/env bash
printf '%s\n' "$*" >> "${FAKE_GH_LOG}"
if [ "$1 $2 $3 $4" = "api -X POST repos/consumer/repo/issues/5/labels" ] && [ "${FAKE_REST_FAIL:-0}" = "1" ]; then
	echo "unexpected end of JSON input" >&2
	exit 1
fi
if [ "$1 $2" = "issue edit" ] && [ "${FAKE_EDIT_FAIL:-0}" = "1" ]; then
	echo "GraphQL: something went wrong" >&2
	exit 1
fi
exit 0
"""

# Fake gh for gh_retry: serves stderr from $FAKE_GH_STDERR and exits 1.
RETRY_FAKE_GH = r"""#!/usr/bin/env bash
cat "${FAKE_GH_STDERR}" >&2
exit 1
"""


def _step_run_body(event_name: str) -> str:
	wf = CLARIFY_WORKFLOW.read_text(encoding="utf-8")
	start = wf.index(f"      - name: {STEP_NAME}\n")
	end = wf.find("\n      - name:", start + 1)
	step = wf[start:] if end == -1 else wf[start:end]
	lines = step.splitlines()
	run_idx = next(i for i, line in enumerate(lines) if line.strip() == "run: |")
	body = textwrap.dedent("\n".join(lines[run_idx + 1:])) + "\n"

	def _sub(match: re.Match[str]) -> str:
		text = match.group(0)
		if "github.repository" in text:
			return "consumer/repo"
		if "github.event_name" in text:
			return event_name
		return "a" * 40

	return re.sub(r"\$\{\{[^}]*\}\}", _sub, body)


def _run_step(tmp_path: Path, rest_fail: bool, edit_fail: bool) -> tuple[int, str, list[str]]:
	body = _step_run_body("issues")
	scripts = tmp_path / "scripts"
	scripts.mkdir()
	(scripts / "gh_helpers.sh").write_text('gh_retry() { "$@"; }\n', encoding="utf-8")
	(scripts / "label_helpers.sh").write_text("ensure_label_exists() { :; }\n", encoding="utf-8")
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir()
	fake = bin_dir / "gh"
	fake.write_text(STEP_FAKE_GH, encoding="utf-8")
	fake.chmod(0o755)
	log = tmp_path / "gh.log"
	log.write_text("", encoding="utf-8")
	env = {
		"PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}",
		"ISSUE_NUMBER": "5",
		"FAKE_GH_LOG": str(log),
		"FAKE_REST_FAIL": "1" if rest_fail else "0",
		"FAKE_EDIT_FAIL": "1" if edit_fail else "0",
	}
	res = subprocess.run(
		["bash", "-c", body], env=env, cwd=tmp_path, capture_output=True, text=True, timeout=60,
	)
	return res.returncode, res.stdout + res.stderr, log.read_text(encoding="utf-8").splitlines()


def test_rest_label_failure_falls_back_to_issue_edit(tmp_path: Path) -> None:
	rc, out, calls = _run_step(tmp_path, rest_fail=True, edit_fail=False)
	assert rc == 0, out
	assert REST_CALL in calls, calls
	assert EDIT_CALL in calls, calls
	assert calls.index(EDIT_CALL) > calls.index(REST_CALL), calls
	assert FALLBACK_WARNING in out, out
	assert FALLBACK_NOTICE in out, out
	assert FALLBACK_ERROR not in out, out


def test_both_label_paths_failing_still_fails_the_step(tmp_path: Path) -> None:
	rc, out, calls = _run_step(tmp_path, rest_fail=True, edit_fail=True)
	assert rc != 0, out
	assert REST_CALL in calls, calls
	assert EDIT_CALL in calls, calls
	assert FALLBACK_WARNING in out, out
	assert FALLBACK_ERROR in out, out
	assert FALLBACK_NOTICE not in out, out


def test_rest_label_success_makes_no_fallback_call(tmp_path: Path) -> None:
	rc, out, calls = _run_step(tmp_path, rest_fail=False, edit_fail=False)
	assert rc == 0, out
	assert REST_CALL in calls, calls
	assert not any(c.startswith("issue edit") for c in calls), calls
	assert FALLBACK_WARNING not in out, out
	assert FALLBACK_NOTICE not in out, out


def _run_gh_retry(tmp_path: Path, stderr_text: str) -> subprocess.CompletedProcess[str]:
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir()
	fake = bin_dir / "gh"
	fake.write_text(RETRY_FAKE_GH, encoding="utf-8")
	fake.chmod(0o755)
	stderr_file = tmp_path / "fake_stderr"
	stderr_file.write_text(stderr_text, encoding="utf-8")
	tmpdir = tmp_path / "tmpdir"
	tmpdir.mkdir()
	env = {
		key: value
		for key, value in os.environ.items()
		if key not in {
			"TG_BOT_SECRET", "TG_ADMIN_CHAT_ID", "TG_CHAT_ID", "GH_RETRY_IDEMPOTENT",
			"AI_COMMENT_SIGNING_SECRET",
		}
	}
	env.update(
		{
			"PATH": f"{bin_dir}{os.pathsep}{env.get('PATH', '')}",
			"FAKE_GH_STDERR": str(stderr_file),
			"TMPDIR": str(tmpdir),
			"GH_RATE_LIMIT_BREAKER_FILE": str(tmp_path / "breaker"),
			"GH_RETRY_MAX_ATTEMPTS": "1",
			"PYTHONDONTWRITEBYTECODE": "1",
		}
	)
	script = (
		"set -uo pipefail\n"
		f"source '{GH_HELPERS}'\n"
		"sleep() { :; }\n"
		"gh_retry gh api repos/o/r/issues/1/labels\n"
	)
	return subprocess.run(
		["bash", "-c", script], env=env, capture_output=True, text=True,
		errors="replace", cwd=tmp_path, timeout=60,
	)


def test_gh_retry_names_empty_error_body(tmp_path: Path) -> None:
	empty_dir = tmp_path / "empty"
	empty_dir.mkdir()
	res = _run_gh_retry(empty_dir, "unexpected end of JSON input\n")
	assert res.returncode == 1, res.stderr
	assert "::error::gh command failed after 1 attempts" in res.stderr, res.stderr
	assert res.stderr.count(EMPTY_BODY_HINT) == 1, res.stderr
	assert res.stdout == "", res.stdout

	other_dir = tmp_path / "other"
	other_dir.mkdir()
	res = _run_gh_retry(other_dir, "gh: HTTP 502: Bad Gateway\n")
	assert res.returncode == 1, res.stderr
	assert "::error::gh command failed after 1 attempts" in res.stderr, res.stderr
	assert "gh could not parse an empty error response" not in res.stderr, res.stderr
