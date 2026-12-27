"""The review editor workspace admits tracked, clean env templates (#11542).

scripts/review_untrusted_workspace.py hid every `.env*` path, so a review
finding on a committed `lobby-frontend/.env.example` could never be fixed by
the autofix editor (fun-token-multi-chain#1169). A tracked file named exactly
`.env.example`, `.env.sample` or `.env.template` (the shared allow-list in
codex_isolated_workspace.py) now enters the snapshot when its content holds no
credential shape, and every edit is re-checked before the host is written.
Real env files (`.env`, `.env.local`) and untracked templates stay hidden.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "scripts"
SWITCH = "CODEX_ENV_TEMPLATE_WRITE_ENABLED"
# Only the editor's `prepare` snapshot opts in (review_autofix.yml).
OPT_IN = "REVIEW_SNAPSHOT_ADMIT_ENV_TEMPLATES"


def _env(switch=None, admit=True):
	env = {key: value for key, value in os.environ.items() if key not in ("GITHUB_WORKSPACE", "GIT_DIR", "GIT_WORK_TREE", SWITCH, OPT_IN)}
	env["PYTHONDONTWRITEBYTECODE"] = "1"
	if switch is not None:
		env[SWITCH] = switch
	if admit:
		env[OPT_IN] = "true"
	return env


def _git(repo, *args):
	subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True,
		env={**_env(), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})


def _write(path, text):
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(text, encoding="utf-8")


def _helper_dir(tmp_path, with_sibling=True):
	"""A trusted copy of the helper, as the workflows stage it."""
	helpers = tmp_path / "helpers"
	helpers.mkdir()
	shutil.copy2(SCRIPTS / "review_untrusted_workspace.py", helpers / "review_untrusted_workspace.py")
	if with_sibling:
		shutil.copy2(SCRIPTS / "codex_isolated_workspace.py", helpers / "codex_isolated_workspace.py")
	return helpers / "review_untrusted_workspace.py"


def _repo(tmp_path, extra=None):
	host = tmp_path / "host"
	host.mkdir()
	_git(host, "init", "-q")
	_write(host / "src" / "app.py", "print('app')\n")
	_write(host / "lobby-frontend" / ".env.example", "NEXT_PUBLIC_FOO=\n")
	_write(host / "lobby-frontend" / ".env", "SECRET=1\n")
	_write(host / "lobby-frontend" / ".env.local", "SECRET=2\n")
	for name, text in (extra or {}).items():
		_write(host / name, text)
	_git(host, "add", "-A", "-f")
	_git(host, "-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-q", "-m", "init")
	# Never committed: stays hidden.
	_write(host / "web" / ".env.example", "A=\n")
	return host


def _run(helper, *args, switch=None, isolated=False, admit=True):
	command = [sys.executable] + (["-I", "-B"] if isolated else []) + [str(helper), *map(str, args)]
	return subprocess.run(command, capture_output=True, text=True, env=_env(switch, admit), check=False)


def _snapshot(tmp_path, helper, host, switch=None, admit=True):
	workspace = tmp_path / "source"
	manifest = tmp_path / "baseline.json"
	result = _run(helper, "snapshot", host, workspace, manifest, switch=switch, admit=admit)
	assert result.returncode == 0, result.stderr
	return workspace, manifest, result.stderr


def _github_token():
	return "ghp_" + "a" * 36


def _aws_key():
	return "AKIA" + "B" * 16


def test_tracked_env_template_is_editable_in_review_workspace(tmp_path):
	helper = _helper_dir(tmp_path)
	host = _repo(tmp_path)
	workspace, manifest, stderr = _snapshot(tmp_path, helper, host)
	assert (workspace / "lobby-frontend" / ".env.example").read_text() == "NEXT_PUBLIC_FOO=\n"
	assert "REVIEW_ISOLATION_ENV_TEMPLATE phase=snapshot outcome=admitted paths=1" in stderr
	updated = "NEXT_PUBLIC_FOO=\nNEXT_PUBLIC_LOBBY_SPONSORED_GAMEPLAY=false\n"
	(workspace / "lobby-frontend" / ".env.example").write_text(updated)
	result = _run(helper, "transfer", host, workspace, manifest)
	assert result.returncode == 0, result.stderr
	assert (host / "lobby-frontend" / ".env.example").read_text() == updated


def test_untracked_and_real_env_files_stay_hidden(tmp_path):
	helper = _helper_dir(tmp_path)
	host = _repo(tmp_path)
	workspace, _manifest, _stderr = _snapshot(tmp_path, helper, host)
	for hidden in ("lobby-frontend/.env", "lobby-frontend/.env.local", "web/.env.example"):
		assert not (workspace / hidden).exists(), hidden


def test_new_env_template_is_rejected(tmp_path):
	helper = _helper_dir(tmp_path)
	host = _repo(tmp_path)
	workspace, manifest, _stderr = _snapshot(tmp_path, helper, host)
	_write(workspace / "src" / ".env.sample", "A=\n")
	_write(workspace / "src" / "app.py", "changed\n")
	result = _run(helper, "transfer", host, workspace, manifest)
	# A new template is not admitted: it is never transferred.
	assert not (host / "src" / ".env.sample").exists()
	assert result.returncode == 0, result.stderr
	_write(workspace / ".env.template", "A=\n")
	result = _run(helper, "transfer", host, workspace, manifest)
	assert result.returncode == 1
	assert "reason=unsafe_result_path" in result.stderr
	assert not (host / ".env.template").exists()


def test_tracked_template_with_credential_is_not_admitted(tmp_path):
	helper = _helper_dir(tmp_path)
	token = _github_token()
	host = _repo(tmp_path, {"pkg/.env.sample": f"TOKEN={token}\n"})
	workspace, _manifest, stderr = _snapshot(tmp_path, helper, host)
	assert not (workspace / "pkg" / ".env.sample").exists()
	assert "phase=snapshot outcome=hidden reason=env_template_credential path=pkg/.env.sample" in stderr
	assert token not in stderr


def test_edit_adding_a_credential_is_rejected(tmp_path):
	helper = _helper_dir(tmp_path)
	host = _repo(tmp_path)
	workspace, manifest, _stderr = _snapshot(tmp_path, helper, host)
	key = _aws_key()
	(workspace / "lobby-frontend" / ".env.example").write_text(f"NEXT_PUBLIC_FOO=\nAWS_ACCESS_KEY_ID={key}\n")
	(workspace / "src" / "app.py").write_text("changed\n")
	result = _run(helper, "transfer", host, workspace, manifest)
	assert result.returncode == 1
	assert "reason=env_template_rejected" in result.stderr
	# The refusal line goes to stderr (in the editor sandbox, stdout is the
	# editor output file); review_apply_fixes.sh replays it to the job log
	# and drops it before its one-line ::error:: check.
	assert result.stderr.strip().splitlines() == [
		"REVIEW_ISOLATION_ENV_TEMPLATE phase=transfer outcome=rejected reason=env_template_credential path=lobby-frontend/.env.example",
		"::error::Review isolation snapshot or transfer rejected (ValueError) reason=env_template_rejected",
	]
	assert result.stdout == ""
	assert key not in result.stderr and key not in result.stdout
	assert (host / "lobby-frontend" / ".env.example").read_text() == "NEXT_PUBLIC_FOO=\n"
	assert (host / "src" / "app.py").read_text() == "print('app')\n"


def test_editor_reachable_reports_tracked_env_template_reachable(tmp_path):
	helper = _helper_dir(tmp_path)
	host = _repo(tmp_path)
	paths = tmp_path / "paths.txt"
	paths.write_text("lobby-frontend/.env.example\nlobby-frontend/.env\nweb/.env.example\n")
	report = tmp_path / "report.txt"
	result = _run(helper, "editor-reachable", host, paths, report, isolated=True)
	assert result.returncode == 0, result.stderr
	lines = report.read_text().splitlines()
	assert "reachable\tlobby-frontend/.env.example" in lines
	assert "unreachable\texcluded_component\tlobby-frontend/.env" in lines
	assert "unreachable\texcluded_component\tweb/.env.example" in lines


def test_helper_without_sibling_keeps_templates_hidden(tmp_path):
	helper = _helper_dir(tmp_path, with_sibling=False)
	host = _repo(tmp_path)
	workspace, _manifest, stderr = _snapshot(tmp_path, helper, host)
	assert not (workspace / "lobby-frontend" / ".env.example").exists()
	assert "REVIEW_ISOLATION_ENV_TEMPLATE outcome=disabled reason=helper_unavailable" in stderr


def test_switch_off_keeps_templates_hidden(tmp_path):
	helper = _helper_dir(tmp_path)
	host = _repo(tmp_path)
	workspace, manifest, _stderr = _snapshot(tmp_path, helper, host, switch="false")
	assert not (workspace / "lobby-frontend" / ".env.example").exists()
	assert json.loads((tmp_path / "baseline.json.env_templates.json").read_text()) == []
	paths = tmp_path / "paths.txt"
	paths.write_text("lobby-frontend/.env.example\n")
	report = tmp_path / "report.txt"
	result = _run(helper, "editor-reachable", host, paths, report, switch="false")
	assert result.returncode == 0, result.stderr
	assert report.read_text().splitlines() == ["unreachable\texcluded_component\tlobby-frontend/.env.example"]


def test_check_paths_still_rejects_env_templates(tmp_path):
	helper = _helper_dir(tmp_path)
	host = _repo(tmp_path)
	paths = tmp_path / "paths.txt"
	paths.write_text("lobby-frontend/.env.example\n")
	result = _run(helper, "check-paths", host, paths)
	assert result.returncode == 1
	assert "REVIEW_RESOLVER_PATH_REJECTED reason=excluded_component" in result.stderr


def test_editor_reachable_uses_the_caller_git_dir_for_a_git_less_workspace(tmp_path):
	# review_autofix.yml runs the ledger in WORKSPACE_PATH (no .git) with
	# GIT_DIR pointing at the checkout's database.
	helper = _helper_dir(tmp_path)
	host = _repo(tmp_path)
	git_dir = tmp_path / "checkout.git"
	(host / ".git").rename(git_dir)
	paths = tmp_path / "paths.txt"
	paths.write_text("lobby-frontend/.env.example\n")
	report = tmp_path / "report.txt"
	env = {**_env(), "GIT_DIR": str(git_dir), "GIT_WORK_TREE": str(host)}
	result = subprocess.run([sys.executable, "-I", "-B", str(helper), "editor-reachable", str(host), str(paths), str(report)],
		capture_output=True, text=True, env=env, check=False)
	assert result.returncode == 0, result.stderr
	assert report.read_text().splitlines() == ["reachable\tlobby-frontend/.env.example"]


def test_review_support_bundle_stages_the_shared_sibling():
	# The tests above copy the sibling by hand; review_autofix.yml must stage
	# it too, or production logs helper_unavailable and admits nothing.
	workflow = (REPO_ROOT / ".github" / "workflows" / "review_autofix.yml").read_text(encoding="utf-8")
	soft = workflow.split("REVIEW_PREFLIGHT_SOFT_SUPPORT_SCRIPTS: >-\n", 1)[1].split("\n  #", 1)[0].split()
	assert "codex_isolated_workspace.py" in soft


def test_snapshot_without_opt_in_keeps_templates_hidden(tmp_path):
	# Read-only prepare-ephemeral reviewer snapshots (and the heal route) do
	# not set REVIEW_SNAPSHOT_ADMIT_ENV_TEMPLATES: the blanket hide stays.
	helper = _helper_dir(tmp_path)
	host = _repo(tmp_path)
	workspace, _manifest, stderr = _snapshot(tmp_path, helper, host, admit=False)
	assert not (workspace / "lobby-frontend" / ".env.example").exists()
	assert "REVIEW_ISOLATION_ENV_TEMPLATE" not in stderr
	assert json.loads((tmp_path / "baseline.json.env_templates.json").read_text()) == []


def test_editor_prepare_step_opts_in_to_env_templates():
	workflow = (REPO_ROOT / ".github" / "workflows" / "review_autofix.yml").read_text(encoding="utf-8")
	assert workflow.count("REVIEW_SNAPSHOT_ADMIT_ENV_TEMPLATES: 'true'") == 1
	step = workflow.split("REVIEW_SNAPSHOT_ADMIT_ENV_TEMPLATES: 'true'", 1)[1].split("\n      - name:", 1)[0]
	assert 'review_untrusted_sandbox.sh" prepare' in step
	assert "prepare-ephemeral" not in step


def test_editor_reachable_fails_closed_without_any_git_dir(tmp_path):
	helper = _helper_dir(tmp_path)
	host = _repo(tmp_path)
	(host / ".git").rename(tmp_path / "moved.git")
	paths = tmp_path / "paths.txt"
	paths.write_text("lobby-frontend/.env.example\n")
	report = tmp_path / "report.txt"
	result = _run(helper, "editor-reachable", host, paths, report, isolated=True)
	assert result.returncode == 0, result.stderr
	assert report.read_text().splitlines() == ["unreachable\texcluded_component\tlobby-frontend/.env.example"]


def test_apply_fixes_replays_env_template_lines_before_the_reason_check():
	script = (SCRIPTS / "review_apply_fixes.sh").read_text(encoding="utf-8")
	block = script[script.index('transfer_reason_file="${RUNTIME_DIR}/review_sandbox_transfer_reason_${tmp_output##*/}"'):]
	replay = block.index("grep -E '^REVIEW_ISOLATION_ENV_TEMPLATE ")
	assert replay < block.index("grep -v '^REVIEW_ISOLATION_ENV_TEMPLATE '") < block.index('[ "$(wc -l < "${transfer_reason_file}")" -eq 1 ]')


def test_template_under_a_nested_hidden_directory_stays_hidden(tmp_path):
	helper = _helper_dir(tmp_path)
	host = _repo(tmp_path, {"src/.private/.env.example": "A=\n"})
	workspace, _manifest, stderr = _snapshot(tmp_path, helper, host)
	assert not (workspace / "src" / ".private" / ".env.example").exists()
	assert "phase=snapshot outcome=hidden reason=excluded_parent" in stderr
	paths = tmp_path / "paths.txt"
	paths.write_text("src/.private/.env.example\n")
	report = tmp_path / "report.txt"
	result = _run(helper, "editor-reachable", host, paths, report, isolated=True)
	assert result.returncode == 0, result.stderr
	assert "reachable\tsrc/.private/.env.example" not in report.read_text().splitlines()
