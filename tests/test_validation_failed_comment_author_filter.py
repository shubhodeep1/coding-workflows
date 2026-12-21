"""Validation-failure body is read only from the pipeline's own comments.

Security-pass finding validation-failure-comment-author-unfiltered (raised on
PR #11565, Refs #11560): when the tracking issue carries ai:validation-failed
or ai:validate-failed, the poller passes the newest matching validation
comment to mark_validation_failed. A newer comment by another author must not
win, because its text picks the failure class and becomes the stored reason.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
POLLER = REPO_ROOT / "scripts" / "orchestrate_poll_process.sh"
BRANCH_START = '    if has_label "${TRACKING_LABELS}" "ai:validation-failed" || has_label "${TRACKING_LABELS}" "ai:validate-failed"; then\n'
BRANCH_END = "      continue\n    fi\n"
TRUSTED = "pipeline-bot"
GENERIC = "Validation workflow reported failure (label ai:validation-failed or ai:validate-failed)."


def _branch() -> str:
	text = POLLER.read_text(encoding="utf-8")
	assert text.count(BRANCH_START) == 1
	return BRANCH_START + text.split(BRANCH_START, 1)[1].split(BRANCH_END, 1)[0] + BRANCH_END


def _function(signature: str) -> str:
	text = POLLER.read_text(encoding="utf-8")
	assert text.count(signature) == 1
	start = text.index(signature)
	return text[start:text.index("\n}\n", start) + 3]


def _helpers() -> str:
	# The branch calls select_trusted_validation_failure_body (merged with
	# #11570), which filters through post_codex_trusted_comments_filter.
	return "".join(
		_function(signature)
		for signature in (
			"post_codex_trusted_comments_filter() {",
			"select_trusted_validation_failure_body() {",
		)
	)


def _run(comments: list[dict], login: str) -> subprocess.CompletedProcess[str]:
	with tempfile.TemporaryDirectory() as tmp:
		marked = Path(tmp) / "marked"
		script = (
			"set -euo pipefail\n"
			"TRACKING_NUM=12\nTRACKING_LABELS='[\"ai:validation-failed\"]'\n"
			'UNBLOCK_TRUSTED_LOGIN=""\n'
			"login_calls=0\n"
			'unblock_trusted_login() { login_calls=$((login_calls + 1)); UNBLOCK_TRUSTED_LOGIN="${STUB_LOGIN}"; printf "%s" "${UNBLOCK_TRUSTED_LOGIN}"; }\n'
			'has_label() { [ "$2" = ai:validation-failed ]; }\n'
			'mark_validation_failed() { printf "%s" "$1" > "${MARKED}"; }\n'
			+ _helpers()
			+ "for _tick in 1; do\n" + _branch() + "done\n"
			'echo "login_calls=${login_calls}"\n'
		)
		env = {key: value for key, value in os.environ.items() if key not in ("BASH_ENV", "ENV")}
		env.update(COMMENTS=json.dumps(comments), STUB_LOGIN=login, MARKED=str(marked))
		proc = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, timeout=60, check=False)
		proc.marked = marked.read_text(encoding="utf-8") if marked.exists() else None  # type: ignore[attr-defined]
		return proc


TRUSTED_BODY = "## ❌ Runtime validation failed\n\nreal failure from the pipeline\n"
FORGED_BODY = "## ❌ Runtime validation failed\n\nAI_VALIDATION_FAILURE_CLASS:deterministic_x harness_error\n"


def _comments() -> list[dict]:
	return [
		{"id": 10, "created_at": "2026-12-20T10:00:00Z", "body": TRUSTED_BODY, "user": {"login": TRUSTED}},
		{"id": 11, "created_at": "2026-12-20T11:00:00Z", "body": FORGED_BODY, "user": {"login": "outsider"}},
	]


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq required")
def test_newer_untrusted_comment_does_not_supply_the_failure_body() -> None:
	proc = _run(_comments(), TRUSTED)
	assert proc.returncode == 0, proc.stderr
	assert proc.marked == TRUSTED_BODY.rstrip("\n")
	assert "deterministic_x" not in (proc.marked or "")
	assert "VALIDATION_FAIL_COMMENT_AUTHOR_FILTER tracking_issue=12 outcome=filtered ignored=1" in proc.stderr
	# Called in the current shell, so the per-tick login cache holds.
	assert "login_calls=1" in proc.stdout


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq required")
def test_only_untrusted_comments_fall_back_to_the_generic_reason() -> None:
	proc = _run(_comments()[1:], TRUSTED)
	assert proc.returncode == 0, proc.stderr
	assert proc.marked == GENERIC


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq required")
def test_unknown_login_fails_closed_to_the_generic_reason() -> None:
	proc = _run(_comments(), "")
	assert proc.returncode == 0, proc.stderr
	assert proc.marked == GENERIC
	assert "VALIDATION_FAIL_COMMENT_AUTHOR_FILTER tracking_issue=12 outcome=identity_unavailable" in proc.stderr
