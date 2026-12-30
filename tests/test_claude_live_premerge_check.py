"""The pre-merge `.claude` live-copy check step (issue #12257).

scripts/review_autofix_step_claude_live_premerge_check.sh runs in the review
job between "Single-issue security pass" and "Enable auto-merge on PR". On a
head held as review_mirror_commit with a clean security audit it runs the
post-merge tripwires and AI review, posts one signed record per head and
re-evaluates the hold. These tests run the real step body against a fake
trusted checkout (every helper it calls is a stub that logs its calls), and
pin the workflow wiring and the bootstrap registry.
"""

from __future__ import annotations

import json
import os
import subprocess
import textwrap
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
STEP = REPO_ROOT / "scripts" / "review_autofix_step_claude_live_premerge_check.sh"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "review_autofix.yml"
STAGE = REPO_ROOT / "scripts" / "stage_workflow_support.sh"
HEAD = "a" * 40
STEP_NAME = "Pre-merge .claude live-copy check"

FAKE_LIB = textwrap.dedent(
	r'''
	_fake_log() { printf '%s\n' "$*" >> "${FAKE_DIR}/calls.log"; }
	_claude_live_copy_premerge_hold() {
		local n
		n="$(cat "${FAKE_DIR}/hold_count" 2>/dev/null || echo 0)"; n=$((n + 1)); echo "${n}" > "${FAKE_DIR}/hold_count"
		_fake_log "hold $*"
		CLAUDE_LIVE_COPY_HOLD_BASE="main"
		if [ "${n}" -gt 1 ] && [ -n "${FAKE_HOLD_AFTER:-}" ]; then
			CLAUDE_LIVE_COPY_HOLD_OUTCOME="clear"; CLAUDE_LIVE_COPY_HOLD_REASON="${FAKE_HOLD_AFTER}"; CLAUDE_LIVE_COPY_HOLD_MIRROR="true"
			return 0
		fi
		case "${FAKE_HOLD:-mirror}" in
			mirror)
				CLAUDE_LIVE_COPY_HOLD_OUTCOME="held"; CLAUDE_LIVE_COPY_HOLD_REASON="review_mirror_commit"; CLAUDE_LIVE_COPY_HOLD_MIRROR="true"
				_CLAUDE_LIVE_COPY_MIRROR_COMMENTS='[]'; _CLAUDE_LIVE_COPY_MIRROR_COMMENTS_KEY="$2:$3"
				return 1 ;;
			drift)
				CLAUDE_LIVE_COPY_HOLD_OUTCOME="held"; CLAUDE_LIVE_COPY_HOLD_REASON="template_ahead_of_live_copy"; CLAUDE_LIVE_COPY_HOLD_MIRROR="false"
				return 1 ;;
			*)
				CLAUDE_LIVE_COPY_HOLD_OUTCOME="clear"; CLAUDE_LIVE_COPY_HOLD_REASON="no_template_change"; CLAUDE_LIVE_COPY_HOLD_MIRROR="false"
				return 0 ;;
		esac
	}
	_claude_live_copy_auto_check_git() {
		_fake_log "fetch $*"
		CLAUDE_LIVE_COPY_AUTO_GIT_DIR="$(mktemp -d "${RUNNER_TEMP}/fake-git.XXXXXX")"
		CLAUDE_LIVE_COPY_AUTO_BASE_SHA="b$(printf 'b%.0s' $(seq 1 39))"
		return 0
	}
	_claude_live_copy_hold_cache_drop() { _fake_log "drop $*"; }
	'''
).lstrip()

FAKE_SYNC = textwrap.dedent(
	r'''
	#!/usr/bin/env python3
	import json, os, sys
	d = os.environ["FAKE_DIR"]
	args = sys.argv[1:]
	with open(os.path.join(d, "calls.log"), "a") as fh:
		fh.write("sync " + os.path.abspath(__file__) + " " + " ".join(args) + "\n")
	command = args[0]
	def value(flag):
		return args[args.index(flag) + 1]
	if command == "premerge-auto-find":
		print(json.dumps({"outcome": os.environ.get("FAKE_FIND", "none"), "verdicts": ["hold"]}))
	elif command == "premerge-auto-check":
		outcome = os.environ.get("FAKE_CHECK", "review_pending")
		if outcome == "review_pending":
			os.makedirs(os.path.join(value("--review-dir"), "bundle"), exist_ok=True)
		print(json.dumps({"outcome": outcome, "reason": "network", "path": "hooks/guard.py"}))
	elif command == "premerge-auto-record":
		open(value("--body-file"), "w").write("<!-- ai:claude-live-premerge-check:v1 record -->\n")
		print(json.dumps({"outcome": "record", "verdict": os.environ.get("FAKE_VERDICT", "approve"), "reason": os.environ.get("FAKE_REASON", "approved")}))
	'''
).lstrip()

FAKE_REVIEW = textwrap.dedent(
	r'''
	#!/usr/bin/env python3
	import json, os, sys
	# env -i drops FAKE_DIR, so the test writes its directory in here.
	d = "@FAKE_DIR@"
	assert os.path.isdir(os.path.join(sys.argv[sys.argv.index("--dir") + 1], "bundle"))
	json.dump(dict(os.environ), open(os.path.join(d, "review_env.json"), "w"))
	open(os.path.join(d, "review_calls.log"), "a").write(os.path.abspath(__file__) + "\n")
	'''
).lstrip()

FAKE_CONFIG = textwrap.dedent(
	r'''
	#!/usr/bin/env bash
	while [ "$#" -gt 0 ]; do
		case "$1" in --config-path) mkdir -p "$(dirname "$2")"; echo 'model = "x"' > "$2"; shift 2 ;; *) shift ;; esac
	done
	'''
).lstrip()

FAKE_GH = textwrap.dedent(
	r'''
	#!/usr/bin/env bash
	printf 'gh %s\n' "$*" >> "${FAKE_DIR}/calls.log"
	[ -z "${FAKE_GH_FAIL:-}" ] || exit 1
	echo '[]'
	'''
).lstrip()


def _git(root: Path, *args: str) -> str:
	env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
	env.update({"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})
	return subprocess.run(
		["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args],
		cwd=root, capture_output=True, text=True, check=True, env=env,
	).stdout.strip()


def _trusted_checkout(workspace: Path, fake_dir: Path) -> str:
	src = workspace / ".codex-workflow-src"
	(src / "scripts").mkdir(parents=True)
	(src / "prompts").mkdir()
	files = {
		"scripts/gh_helpers.sh": 'gh_retry() { "$@"; }\n',
		"scripts/pr_checks_lib.sh": FAKE_LIB,
		"scripts/sync_claude_live_copies.py": FAKE_SYNC,
		"scripts/claude_live_sync_auto_approve.py": FAKE_REVIEW.replace("@FAKE_DIR@", str(fake_dir)),
		"scripts/comment_signature.py": "",
		"scripts/codex_isolated_exec.sh": "",
		"scripts/write_codex_config.sh": FAKE_CONFIG,
		"scripts/codex_model_catalog.json": "{}\n",
		"prompts/mode-claude-live-sync-review.txt": "prompt\n",
	}
	for relative, text in files.items():
		(src / relative).write_text(text, encoding="utf-8")
	_git(workspace, "init", "-q", str(src))
	_git(src, "add", "-A")
	_git(src, "commit", "-q", "-m", "trusted")
	return _git(src, "rev-parse", "HEAD")


def _run(tmp_path: Path, *, security: str = "clean", env_extra: dict | None = None, script_ref: str | None = None) -> dict:
	workspace = tmp_path / "ws"
	workspace.mkdir()
	fake_dir = tmp_path / "fake"
	fake_dir.mkdir()
	sha = _trusted_checkout(workspace, fake_dir)
	support = tmp_path / "support"
	support.mkdir()
	(support / "review_single_issue_security_pass.sh").write_text(
		f'[ "$1" = status ] && echo "SINGLE_ISSUE_SECURITY_PASS_STATE={security}"\n', encoding="utf-8",
	)
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir()
	(bin_dir / "gh").write_text(FAKE_GH, encoding="utf-8")
	(bin_dir / "docker").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
	for name in ("gh", "docker"):
		(bin_dir / name).chmod(0o755)
	runner_temp = tmp_path / "runner"
	runner_temp.mkdir()
	env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
	env.update({
		"PATH": f"{bin_dir}:{os.environ['PATH']}", "FAKE_DIR": str(fake_dir), "GITHUB_WORKSPACE": str(workspace),
		"SCRIPT_REF": script_ref or sha, "REVIEW_SUPPORT_SOURCE_VERIFIED_SHA": script_ref or sha,
		"SUPPORT_SCRIPTS_DIR": str(support), "RUNNER_TEMP": str(runner_temp), "PR_NUMBER": "7", "INITIAL_HEAD_SHA": HEAD,
		"REPOSITORY": "o/r", "DEFAULT_BRANCH": "main", "AI_COMMENT_SIGNING_SECRET": "signing-secret",
		"AI_COMMENT_JOB_TOKEN": "job-token", "GH_TOKEN": "gh-token", "GH_READ_TOKEN": "read-token", "GITHUB_TOKEN": "gh-token-2",
		"TG_BOT_SECRET": "tg-secret", "TG_ADMIN_CHAT_ID": "tg-chat", "OPENROUTER_API_KEY": "broker-key",
		"PYTHONDONTWRITEBYTECODE": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
		# The review job exports these (step "Activate workspace shell context").
		"GIT_DIR": str(tmp_path / "elsewhere" / ".git"), "GIT_WORK_TREE": str(tmp_path / "elsewhere"),
	})
	env.pop("CLAUDE_LIVE_SYNC_AUTO_APPROVE_ENABLED", None)
	env.update(env_extra or {})
	proc = subprocess.run(
		["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", f"source {str(STEP)!r}; echo STEP_DONE"],
		capture_output=True, text=True, env=env, timeout=120, check=False,
	)
	calls_path = fake_dir / "calls.log"
	calls = calls_path.read_text(encoding="utf-8").splitlines() if calls_path.exists() else []
	review_env = None
	review_calls: list[str] = []
	if (fake_dir / "review_env.json").exists():
		review_env = json.loads((fake_dir / "review_env.json").read_text(encoding="utf-8"))
	if (fake_dir / "review_calls.log").exists():
		review_calls = (fake_dir / "review_calls.log").read_text(encoding="utf-8").splitlines()
	return {"proc": proc, "calls": calls, "review_env": review_env, "review_calls": review_calls, "workspace": workspace, "runner_temp": runner_temp}


def _outcome(result: dict) -> str:
	lines = [line for line in result["proc"].stderr.splitlines() if line.startswith("CLAUDE_LIVE_SYNC_AUTO_APPROVE phase=premerge")]
	assert lines, result["proc"].stderr
	return lines[-1]


def test_clean_mirror_head_is_reviewed_once_recorded_and_released(tmp_path: Path) -> None:
	result = _run(tmp_path, env_extra={"FAKE_HOLD_AFTER": "mirror_released_auto_check"})
	assert result["proc"].returncode == 0 and "STEP_DONE" in result["proc"].stdout, result["proc"].stderr
	assert _outcome(result) == f"CLAUDE_LIVE_SYNC_AUTO_APPROVE phase=premerge pr=7 head={HEAD} outcome=approved reason=mirror_released_auto_check"
	assert len(result["review_calls"]) == 1
	posts = [call for call in result["calls"] if call.startswith("gh api -X POST repos/o/r/issues/7/comments")]
	assert len(posts) == 1 and "ai:claude-live-premerge-check:v1" in posts[0]
	assert [call.split()[0] for call in result["calls"] if not call.startswith("sync")] == ["hold", "fetch", "gh", "drop", "hold"]
	# Nothing is left behind in RUNNER_TEMP.
	assert not list(result["runner_temp"].glob("claude-live-premerge.*")) and not list(result["runner_temp"].glob("fake-git.*"))


def test_review_environment_holds_no_github_signing_or_telegram_secret(tmp_path: Path) -> None:
	result = _run(tmp_path)
	review_env = result["review_env"]
	assert review_env is not None, result["proc"].stderr
	assert review_env["OPENROUTER_API_KEY"] == "broker-key"
	for key in review_env:
		assert not key.startswith(("GH_", "GITHUB_TOKEN", "AI_COMMENT_", "TG_")), key
	assert not {"gh-token", "gh-token-2", "read-token", "job-token", "signing-secret", "tg-secret", "tg-chat"} & set(review_env.values())


def test_every_script_runs_from_the_trusted_checkout(tmp_path: Path) -> None:
	result = _run(tmp_path)
	trusted = str(result["workspace"] / ".codex-workflow-src" / "scripts")
	sync_calls = [call for call in result["calls"] if call.startswith("sync ")]
	assert {call.split()[2] for call in sync_calls} == {"premerge-auto-find", "premerge-auto-check", "premerge-auto-record"}
	assert all(call.split()[1].startswith(trusted) for call in sync_calls)
	assert result["review_calls"] and all(path.startswith(trusted) for path in result["review_calls"])


def test_unverified_checkout_or_missing_secret_stops_before_any_call(tmp_path: Path) -> None:
	cases = (
		({"script_ref": "f" * 40}, "outcome=held reason=trusted_checkout_unverified"),
		({"env_extra": {"AI_COMMENT_SIGNING_SECRET": ""}}, "outcome=held reason=signing_secret_unset"),
		({"env_extra": {"CLAUDE_LIVE_SYNC_AUTO_APPROVE_ENABLED": "false"}}, "outcome=skipped reason=disabled"),
		({"env_extra": {"INITIAL_HEAD_SHA": HEAD[:12]}}, "outcome=held reason=invalid_input"),
	)
	for index, (kwargs, expected) in enumerate(cases):
		case = tmp_path / f"case{index}"
		case.mkdir()
		result = _run(case, **kwargs)
		assert expected in _outcome(result), (expected, result["proc"].stderr)
		assert result["calls"] == [] and result["review_calls"] == []


def test_skips_without_a_mirror_hold_or_a_clean_audit(tmp_path: Path) -> None:
	cases = (
		({"env_extra": {"FAKE_HOLD": "clear"}}, "outcome=skipped reason=not_mirror_held"),
		({"env_extra": {"FAKE_HOLD": "drift"}}, "outcome=skipped reason=not_mirror_held"),
		({"security": "pending"}, "outcome=held reason=security_pass_not_clean state=pending"),
		({"security": "skip"}, "outcome=held reason=security_pass_not_clean state=skip"),
	)
	for index, (kwargs, expected) in enumerate(cases):
		case = tmp_path / f"case{index}"
		case.mkdir()
		result = _run(case, **kwargs)
		assert expected in _outcome(result), (expected, result["proc"].stderr)
		assert result["review_calls"] == []
		assert not any(call.startswith("gh api -X POST") for call in result["calls"])
		assert not any(call.startswith("fetch") for call in result["calls"])


def test_a_head_that_already_has_a_record_is_not_reviewed_again(tmp_path: Path) -> None:
	result = _run(tmp_path, env_extra={"FAKE_FIND": "found"})
	assert "outcome=held reason=already_checked verdicts=hold" in _outcome(result)
	assert result["review_calls"] == []
	assert not any(call.startswith(("gh api -X POST", "fetch")) for call in result["calls"])


def test_tripwire_hold_is_recorded_without_a_review(tmp_path: Path) -> None:
	result = _run(tmp_path, env_extra={"FAKE_CHECK": "held", "FAKE_VERDICT": "hold", "FAKE_REASON": "network"})
	assert result["review_calls"] == []
	assert sum(1 for call in result["calls"] if call.startswith("gh api -X POST")) == 1
	assert "outcome=held reason=network" in _outcome(result)


def test_missing_review_prerequisite_records_nothing(tmp_path: Path) -> None:
	result = _run(tmp_path, env_extra={"OPENROUTER_API_KEY": ""})
	assert "outcome=held reason=review_unavailable" in _outcome(result)
	assert not any(call.startswith("gh api -X POST") for call in result["calls"])


def test_failed_post_leaves_the_hold(tmp_path: Path) -> None:
	result = _run(tmp_path, env_extra={"FAKE_GH_FAIL": "1"})
	assert "outcome=held reason=record_post_failed" in _outcome(result)
	assert not any(call.startswith("drop") for call in result["calls"])


def _steps() -> list[dict]:
	workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
	for job in workflow["jobs"].values():
		names = [step.get("name") for step in job.get("steps", [])]
		if STEP_NAME in names:
			return job["steps"]
	raise AssertionError("step not found")


def test_workflow_step_sits_between_the_security_pass_and_auto_merge() -> None:
	steps = _steps()
	names = [step.get("name") for step in steps]
	index = names.index(STEP_NAME)
	assert names[index - 1] == "Single-issue security pass"
	assert names[index + 1] == "Enable auto-merge on PR"
	step, auto_merge = steps[index], steps[index + 1]
	assert step["id"] == "claude_live_premerge_check"
	assert step["continue-on-error"] is True
	assert step["if"] == auto_merge["if"]
	assert "steps.single_issue_security_pass.outputs.hold != 'true'" in step["if"]
	env = step["env"]
	assert env["CLAUDE_LIVE_SYNC_AUTO_APPROVE_ENABLED"] == "${{ vars.CLAUDE_LIVE_SYNC_AUTO_APPROVE_ENABLED || 'true' }}"
	assert env["CLAUDE_LIVE_SYNC_REVIEW_MODEL"] == "${{ vars.CLAUDE_LIVE_SYNC_REVIEW_MODEL || vars.WORKFLOW_EDITOR_MODEL || 'openai/gpt-6-sol' }}"
	for key in ("AI_COMMENT_SIGNING_SECRET", "AI_COMMENT_JOB_TOKEN", "GH_TOKEN", "REPOSITORY", "DEFAULT_BRANCH", "INITIAL_HEAD_SHA",
			"CLAUDE_LIVE_COPY_PREMERGE_HOLD_ENABLED", "SINGLE_ISSUE_SECURITY_PASS_ENABLED", "OPENROUTER_API_KEY"):
		assert key in env, key
	assert "review_autofix_step_claude_live_premerge_check.sh" in step["run"]
	assert 'source "${REVIEW_AUTOFIX_STEP_SCRIPT}"' in step["run"]


def test_step_script_is_a_required_bootstrap_script_and_helpers_are_staged() -> None:
	text = STAGE.read_text(encoding="utf-8")
	required = text.split('REQUIRED_BOOTSTRAP_SCRIPTS="', 1)[1].split('"', 1)[0].split()
	assert "review_autofix_step_claude_live_premerge_check.sh" in required
	assert 'OPTIONAL_BOOTSTRAP_SCRIPTS="${OPTIONAL_BOOTSTRAP_SCRIPTS} claude_live_sync_auto_approve.py comment_signature.py"' in text
