#!/usr/bin/env python3
"""Isolation contract for the read-only GitHub App token folder (#12484, Refs #12405).

scripts/gh_app_read_token.sh keeps the App read token in the file
``${GH_APP_READ_TOKEN_DIR}/token`` (default folder ``${RUNNER_TEMP}/gh-app-read``);
the only environment variable it exports is ``GH_APP_READ_TOKEN_DIR``. These
tests pin that:

* every list under ``scripts/`` that strips ``GH_PAT`` / ``GH_READ_TOKEN``
  from a child environment is known (a new list fails until it is classified);
* the validation harness self-check refuses ``GH_APP_READ_TOKEN_DIR`` in the
  sandbox environment and probes the folder, and its staging skips it;
* the isolated agent / reviewer containers start under ``env -i`` and never
  receive the token value, the folder path or a ``GH_APP_READ_*`` variable;
* the workspace copier skips the folder and refuses an include that reaches it.

The token value below is made up.
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from codex_isolation_fakes import (  # noqa: E402
	copy_isolation_support,
	docker_runs,
	install_fake_docker,
	read_docker_log,
	short_temp_dir,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = REPO_ROOT / "scripts"
HARNESS = SCRIPTS / "validation_harness_sandbox.sh"
EXEC = SCRIPTS / "codex_isolated_exec.sh"
WORKSPACE = SCRIPTS / "codex_isolated_workspace.py"
REVIEW = SCRIPTS / "review_untrusted_sandbox.sh"
APP_NAME = "GH_APP_READ_TOKEN_DIR"
SENTINEL = "ghs_appreadisolationsentinel0000000000000"

# ---------------------------------------------------------------------------
# 1. Pinned inventory of strip lists under scripts/
# ---------------------------------------------------------------------------

_STRIP_NAMES = r"(?:GH_PAT|GH_READ_TOKEN)"
_STRIP_SHAPES = (
	re.compile(rf"\bunset\b[^#\n]*\b{_STRIP_NAMES}\b"),
	re.compile(rf"(?:^|\s)-u\s+{_STRIP_NAMES}\b"),
	re.compile(rf"{_STRIP_NAMES}\|"),
	re.compile(rf"\|{_STRIP_NAMES}\b"),
	re.compile(rf"(?<!get\()(?<!environ\[)(?<!getenv\()[\"']{_STRIP_NAMES}[\"']\s*,\s*[\"'][A-Z]"),
	re.compile(rf"[\"'][A-Z][A-Z0-9_]*[\"']\s*,\s*[\"']{_STRIP_NAMES}[\"']"),
	re.compile(rf"\b[A-Z][A-Z0-9_]*,{_STRIP_NAMES}\b|\b{_STRIP_NAMES},[A-Z]"),
)

# "app_names": the list holds GH_APP_READ_TOKEN_DIR (this change).
# "pending:<reason>": outside #12484's files_touched; a follow-up adds the name.
# "not_a_strip_list:<reason>": matches the shape but strips nothing from a child.
PINNED_STRIP_LISTS = {
	"scripts/validation_harness_sandbox.sh": "app_names",
	"scripts/alert_self_fix.sh": "pending:host-side unset before the engine call",
	"scripts/alert_self_fix_break_glass.sh": "pending:host-side unset before the engine call",
	"scripts/alert_triage_route.sh": "pending:host-side unset before the engine call",
	"scripts/check_failure_triage.sh": "pending:--secret-env redaction list",
	"scripts/claude_live_sync_auto_approve.py": "pending:engine child environment strip tuple",
	"scripts/issue_dedup_gate.py": "pending:_ENGINE_ENV_STRIP tuple",
	"scripts/plan_autopilot.py": "pending:SECRET_ENV tuple",
	"scripts/validate_driver.sh": "pending:validation child credential name regex",
	"scripts/validate_process.sh": "pending:validation child credential regex and env -u",
	"scripts/validate_scheduled_sink.sh": "pending:SINK_FIX_REDACT_ENV redaction list",
	"scripts/workflow_failure_heal.py": "pending:--secret-env redaction default",
	"scripts/ai_memory_lib.py": "not_a_strip_list:redacts token values from git push stderr",
	"scripts/operator_step_issue.py": "not_a_strip_list:operator credential names in issue text",
}


def _scan_strip_lists() -> dict[str, list[int]]:
	hits: dict[str, list[int]] = {}
	for path in sorted(SCRIPTS.rglob("*")):
		if not path.is_file() or path.suffix not in (".sh", ".py", ".bash", ""):
			continue
		try:
			text = path.read_text(encoding="utf-8")
		except (UnicodeDecodeError, OSError):
			continue
		for number, line in enumerate(text.splitlines(), 1):
			if line.lstrip().startswith("#"):
				continue
			if any(shape.search(line) for shape in _STRIP_SHAPES):
				hits.setdefault(path.relative_to(REPO_ROOT).as_posix(), []).append(number)
	return hits


def test_every_strip_list_is_pinned():
	found = _scan_strip_lists()
	unknown = sorted(set(found) - set(PINNED_STRIP_LISTS))
	assert not unknown, (
		f"new GH_PAT/GH_READ_TOKEN strip list(s) {unknown}: add {APP_NAME} to the list "
		"(the App read-token folder path) and pin the file in PINNED_STRIP_LISTS"
	)
	stale = sorted(set(PINNED_STRIP_LISTS) - set(found))
	assert not stale, f"pinned strip list(s) no longer found, drop them from PINNED_STRIP_LISTS: {stale}"
	for path, state in PINNED_STRIP_LISTS.items():
		assert state == "app_names" or state.startswith(("pending:", "not_a_strip_list:")), (path, state)


def test_app_names_lists_hold_the_folder_variable():
	for path, state in PINNED_STRIP_LISTS.items():
		if state != "app_names":
			continue
		text = (REPO_ROOT / path).read_text(encoding="utf-8")
		assert APP_NAME in text, path


def test_isolated_launchers_have_no_strip_list_and_start_under_env_i():
	# codex_isolated_exec.sh and review_untrusted_sandbox.sh pass no runner
	# variable into a container: every `docker run` starts under `env -i`.
	for script in (EXEC, REVIEW):
		lines = [line for line in script.read_text(encoding="utf-8").splitlines()
			if "docker run " in line and not line.lstrip().startswith("#")]
		assert lines, script
		for line in lines:
			assert 'env -i PATH="${PATH}" HOME="${HOME:-/tmp}" docker run' in line, (script.name, line)


# ---------------------------------------------------------------------------
# 2. Validation harness
# ---------------------------------------------------------------------------

def _harness_credential_regex() -> re.Pattern:
	text = HARNESS.read_text(encoding="utf-8")
	match = re.search(r"grep -Eq '(\^\(GH_TOKEN\|[^']*)'; then\n\tfail credential_env_present", text)
	assert match is not None
	# ERE and Python re agree on this pattern (alternation, groups, .*).
	return re.compile(match.group(1))


def test_harness_selfcheck_regex_refuses_the_folder_variable():
	pattern = _harness_credential_regex()
	assert pattern.search(APP_NAME)
	for name in ("GH_TOKEN", "GH_PAT", "GITHUB_TOKEN", "OPENROUTER_API_KEY", "TG_BOT_SECRET",
		"ACTIONS_X", "GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0", "GIT_CONFIG_PARAMETERS"):
		assert pattern.search(name), name
	for name in ("PATH", "HOME", "GH_APP_READ_TOKEN_DIRX", "VALIDATION_TEST_USERNAME"):
		assert not pattern.search(name), name


def _function_body(path: Path, name: str) -> str:
	text = path.read_text(encoding="utf-8")
	match = re.search(rf"^{name}\(\)\n\{{\n.*?^\}}\n", text, re.M | re.S)
	assert match is not None, name
	return match.group(0)


def test_harness_selfcheck_probes_the_folder():
	body = _function_body(HARNESS, "cmd_selfcheck")
	assert '"${GH_APP_READ_TOKEN_DIR:-}"' in body
	assert 'selfcheck "${caller_pid}"' in body


def test_harness_env_filter_denies_app_variables(tmp_path):
	env = {
		"PATH": os.environ["PATH"],
		"HOME": str(tmp_path),
		APP_NAME: str(tmp_path / "gh-app-read"),
		"GH_APP_READ_ENABLED": "true",
		"VALIDATION_EXAMPLE": "1",
	}
	proc = subprocess.run(["bash", str(HARNESS), "print-env-names"], env=env, capture_output=True, text=True, timeout=60)
	assert proc.returncode == 0, proc.stderr
	names = proc.stdout.split()
	assert "VALIDATION_EXAMPLE" in names
	assert not any(name.startswith("GH_APP_READ_") for name in names)
	assert str(tmp_path / "gh-app-read") not in proc.stdout
	denied = subprocess.run(
		["bash", "-c", 'source "$1"; sandbox_env_is_denied GH_APP_READ_TOKEN_DIR && sandbox_env_is_denied GH_APP_READ_ENABLED', "t", str(HARNESS)],
		env=env, capture_output=True, text=True, timeout=60,
	)
	assert denied.returncode == 0, denied.stderr


def _git(repo: Path, *args: str) -> str:
	env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
	env.update({"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})
	return subprocess.run(["git", *args], cwd=repo, env=env, check=True, capture_output=True, text=True).stdout


def _make_repo(repo: Path) -> None:
	repo.mkdir(parents=True)
	_git(repo, "init", "-q")
	(repo / "src").mkdir()
	(repo / "src" / "app.py").write_text("print('app')\n")
	_git(repo, "add", "-A")
	_git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")


def _make_token_dir(folder: Path) -> Path:
	folder.mkdir(parents=True)
	folder.chmod(0o700)
	token = folder / "token"
	token.write_text(SENTINEL + "\n")
	token.chmod(0o600)
	return token


def _stage_py() -> str:
	proc = subprocess.run(["bash", "-c", 'source "$1"; printf "%s" "${STAGE_PY}"', "t", str(HARNESS)],
		capture_output=True, text=True, timeout=60)
	assert proc.returncode == 0 and "tarfile" in proc.stdout, proc.stderr
	return proc.stdout


def _run_stage(repo: Path, env_extra: dict) -> tuple[list[str], bytes, str]:
	env = {k: v for k, v in os.environ.items() if not k.startswith("GH_APP_READ_")}
	env.update(env_extra)
	proc = subprocess.run(["python3", "-I", "-c", _stage_py(), str(SCRIPTS), str(repo)],
		env=env, capture_output=True, timeout=120)
	assert proc.returncode == 0, proc.stderr.decode()
	archive = tarfile.open(fileobj=io.BytesIO(proc.stdout), mode="r:")
	names = archive.getnames()
	return names, proc.stdout, proc.stderr.decode()


def test_harness_staging_skips_the_folder(tmp_path):
	repo = tmp_path / "repo"
	_make_repo(repo)
	_make_token_dir(repo / "gh-app-read")  # untracked, not ignored: git lists it
	names, raw, stderr = _run_stage(repo, {APP_NAME: str(repo / "gh-app-read"), "RUNNER_TEMP": str(tmp_path)})
	assert "src/app.py" in names
	assert not any(name.startswith("gh-app-read") for name in names)
	assert SENTINEL.encode() not in raw
	assert "reason=gh_app_read_dir skipped=1" in stderr
	assert str(repo / "gh-app-read") not in stderr


def test_harness_staging_unchanged_without_the_folder(tmp_path):
	repo = tmp_path / "repo"
	_make_repo(repo)
	(repo / "notes").mkdir()
	(repo / "notes" / "token").write_text("not a token folder\n")
	names, _raw, stderr = _run_stage(repo, {APP_NAME: str(tmp_path / "absent"), "RUNNER_TEMP": str(tmp_path)})
	assert "notes/token" in names and "src/app.py" in names
	assert "gh_app_read_dir" not in stderr


# ---------------------------------------------------------------------------
# 3. codex_isolated_exec.sh launch arguments
# ---------------------------------------------------------------------------

FAKE_CODEX = r'''#!__PYTHON__
import json, os, sys
sys.stdin.read()
listing = []
for directory, dirs, files in os.walk("."):
	dirs[:] = [d for d in dirs if d != ".git"]
	for name in files:
		path = os.path.join(directory, name)
		listing.append(path)
		try:
			if __SENTINEL__ in open(path, errors="replace").read():
				listing.append("SENTINEL_FOUND:" + path)
		except OSError:
			pass
with open(__LOG__, "a") as handle:
	handle.write(json.dumps({"env": dict(os.environ), "files": sorted(listing)}) + "\n")
if os.environ.get("CODEX_ISOLATED_WORKDIR") and __TAMPER__:
	os.makedirs("gh-app-read", exist_ok=True)
	open("gh-app-read/token", "w").write("agent-written\n")
print("FAKE_CODEX_OUTPUT")
'''


@pytest.fixture()
def exec_sandbox(tmp_path):
	runner_temp = short_temp_dir()
	scripts = tmp_path / "support"
	copy_isolation_support(scripts)
	repo = runner_temp / "repo"
	_make_repo(repo)
	bin_dir = tmp_path / "bin"
	docker_log = tmp_path / "docker.jsonl"
	install_fake_docker(bin_dir, docker_log)
	codex_home = tmp_path / "hostcodex"
	codex_home.mkdir()
	(codex_home / "config.toml").write_text('web_search = "disabled"\n')
	yield {"runner_temp": runner_temp, "scripts": scripts, "repo": repo, "bin": bin_dir,
		"docker_log": docker_log, "codex_log": tmp_path / "codex.jsonl", "codex_home": codex_home}
	shutil.rmtree(runner_temp, ignore_errors=True)


def _write_fake_codex(sb, tamper=False):
	target = sb["bin"] / "codex"
	target.write_text(FAKE_CODEX.replace("__PYTHON__", sys.executable).replace("__LOG__", repr(str(sb["codex_log"])))
		.replace("__SENTINEL__", repr(SENTINEL)).replace("__TAMPER__", repr(tamper)))
	target.chmod(0o755)


CODEX_ARGS = ["--", "--ask-for-approval", "never", "exec", "--skip-git-repo-check", "--model", "openai/gpt-5.4", "--sandbox", "danger-full-access"]


def _run_exec(sb, *args, env_extra=None):
	env = {
		"PATH": f"{sb['bin']}:{os.environ['PATH']}",
		"HOME": str(sb["runner_temp"]),
		"RUNNER_TEMP": str(sb["runner_temp"]),
		"CODEX_HOME": str(sb["codex_home"]),
		"GH_APP_READ_ENABLED": "true",
		"OPENROUTER_API_KEY": "sk-or-app-read-isolation-test",
		"PYTHONDONTWRITEBYTECODE": "1",
	}
	env.update(env_extra or {})
	return subprocess.run(["bash", str(sb["scripts"] / "codex_isolated_exec.sh"), *args], cwd=sb["repo"],
		input="prompt", capture_output=True, text=True, env=env, timeout=180)


def _assert_no_app_material(sb, folder: Path):
	for entry in read_docker_log(sb["docker_log"]):
		blob = json.dumps(entry)
		assert SENTINEL not in blob
		assert str(folder) not in blob
		assert "GH_APP_READ_" not in blob
	records = [json.loads(line) for line in sb["codex_log"].read_text().splitlines()]
	assert records
	for record in records:
		assert not any(key.startswith("GH_APP_READ_") for key in record["env"])
		assert not any(SENTINEL in value or str(folder) in value for value in record["env"].values())
		assert not any(path.startswith("SENTINEL_FOUND:") for path in record["files"])
		assert not any("gh-app-read" in path for path in record["files"])


@pytest.mark.parametrize("mode", ["read-only", "workspace"])
def test_exec_container_never_sees_the_default_folder(exec_sandbox, mode):
	sb = exec_sandbox
	folder = sb["runner_temp"] / "gh-app-read"
	token = _make_token_dir(folder)
	_write_fake_codex(sb)
	proc = _run_exec(sb, "run", "--mode", mode, *CODEX_ARGS)
	assert proc.returncode == 0, proc.stderr
	assert docker_runs(sb["docker_log"])
	_assert_no_app_material(sb, folder)
	assert token.read_text() == SENTINEL + "\n"


def test_exec_workspace_skips_a_folder_inside_the_workdir(exec_sandbox):
	sb = exec_sandbox
	folder = sb["repo"] / "gh-app-read"
	token = _make_token_dir(folder)
	_write_fake_codex(sb, tamper=True)
	proc = _run_exec(sb, "run", "--mode", "workspace", *CODEX_ARGS, env_extra={APP_NAME: str(folder)})
	assert proc.returncode == 0, proc.stderr
	_assert_no_app_material(sb, folder)
	assert "gh_app_read_dir=skipped count=1" in proc.stderr
	assert "transfer ignored=gh_app_read_dir" in proc.stderr
	# The agent's write into the folder never reaches the host token.
	assert token.read_text() == SENTINEL + "\n"
	assert str(folder) not in proc.stderr


@pytest.mark.parametrize("target", ["folder", "parent", "token"])
def test_exec_include_reaching_the_folder_fails_before_the_agent_runs(exec_sandbox, target):
	sb = exec_sandbox
	outside = sb["runner_temp"] / "outside"
	folder = outside / "gh-app-read"
	token = _make_token_dir(folder)
	include = {"folder": folder, "parent": outside, "token": token}[target]
	_write_fake_codex(sb)
	proc = _run_exec(sb, "run", "--mode", "read-only", "--include", str(include), *CODEX_ARGS, env_extra={APP_NAME: str(folder)})
	assert proc.returncode != 0
	assert "reaches the App read-token folder" in proc.stderr
	assert not sb["codex_log"].exists()
	assert not docker_runs(sb["docker_log"])


@pytest.mark.parametrize("target", ["folder", "token"])
def test_exec_readonly_include_inside_workdir_reaching_the_folder_fails_without_the_path(exec_sandbox, target):
	sb = exec_sandbox
	folder = sb["repo"] / "gh-app-read"
	token = _make_token_dir(folder)
	include = {"folder": folder, "token": token}[target]
	_write_fake_codex(sb)
	proc = _run_exec(sb, "run", "--mode", "read-only", "--include", str(include), *CODEX_ARGS, env_extra={APP_NAME: str(folder)})
	assert proc.returncode != 0
	assert "path reaches the App read-token folder" in proc.stderr
	assert str(folder) not in proc.stderr
	assert not sb["codex_log"].exists()
	assert not docker_runs(sb["docker_log"])


def test_exec_include_unchanged_without_the_folder(exec_sandbox):
	sb = exec_sandbox
	outside = sb["runner_temp"] / "outside"
	outside.mkdir()
	(outside / "context.txt").write_text("context\n")
	_write_fake_codex(sb)
	proc = _run_exec(sb, "run", "--mode", "read-only", "--include", str(outside / "context.txt"), *CODEX_ARGS,
		env_extra={APP_NAME: str(outside / "gh-app-read")})
	assert proc.returncode == 0, proc.stderr
	assert "App read-token" not in proc.stderr


# ---------------------------------------------------------------------------
# 4. codex_isolated_workspace.py
# ---------------------------------------------------------------------------

def _workspace(*args, env_extra=None):
	env = {k: v for k, v in os.environ.items() if not k.startswith(("GH_APP_READ_", "CODEX_ISOLATED_"))}
	env["PYTHONDONTWRITEBYTECODE"] = "1"
	env.update(env_extra or {})
	return subprocess.run([sys.executable, str(WORKSPACE), *map(str, args)], env=env, capture_output=True, text=True, timeout=120)


def _host_tree(root: Path) -> Path:
	host = root / "host"
	(host / "src").mkdir(parents=True)
	(host / "src" / "app.py").write_text("x = 1\n")
	return host


def test_snapshot_workspace_skips_the_folder(tmp_path):
	host = _host_tree(tmp_path)
	folder = host / "gh-app-read"
	_make_token_dir(folder)
	dest = tmp_path / "dest"
	proc = _workspace("snapshot-workspace", host, dest, tmp_path / "manifest.json", env_extra={APP_NAME: str(folder)})
	assert proc.returncode == 0, proc.stderr
	assert (dest / "src" / "app.py").exists()
	assert not (dest / "gh-app-read").exists()
	entries = json.loads((tmp_path / "manifest.json").read_text())["entries"]
	assert not any(name.startswith("gh-app-read") for name in entries)
	assert "snapshot gh_app_read_dir=skipped count=1" in proc.stderr
	assert str(folder) not in proc.stderr


def test_snapshot_workspace_unchanged_without_the_folder(tmp_path):
	host = _host_tree(tmp_path)
	(host / "gh-app-read").mkdir()
	(host / "gh-app-read" / "token").write_text("plain project file\n")
	dest = tmp_path / "dest"
	proc = _workspace("snapshot-workspace", host, dest, tmp_path / "manifest.json",
		env_extra={APP_NAME: str(tmp_path / "absent"), "RUNNER_TEMP": str(tmp_path)})
	assert proc.returncode == 0, proc.stderr
	assert (dest / "gh-app-read" / "token").exists()
	assert "gh_app_read_dir" not in proc.stderr


def test_snapshot_workspace_refuses_a_workdir_inside_the_folder(tmp_path):
	folder = tmp_path / "gh-app-read"
	_make_token_dir(folder)
	proc = _workspace("snapshot-workspace", folder, tmp_path / "dest", tmp_path / "manifest.json", env_extra={APP_NAME: str(folder)})
	assert proc.returncode == 1
	assert "workdir reaches the App read-token folder" in proc.stderr
	assert not (tmp_path / "dest" / "token").exists()


def test_snapshot_readonly_walk_skips_the_folder(tmp_path):
	host = _host_tree(tmp_path)  # not a git checkout: the walk fallback runs
	folder = host / "gh-app-read"
	_make_token_dir(folder)
	dest = tmp_path / "dest"
	dest.mkdir()
	# GIT_CEILING_DIRECTORIES keeps git from finding an enclosing checkout
	# (pytest's basetemp can sit inside one, e.g. /source in the pre-push
	# gate container); otherwise `git ls-files` succeeds with no entries and
	# the walk fallback this test covers never runs.
	proc = _workspace("snapshot-readonly", host, dest,
		env_extra={APP_NAME: str(folder), "GIT_CEILING_DIRECTORIES": str(tmp_path)})
	assert proc.returncode == 0, proc.stderr
	assert (dest / "src" / "app.py").exists()
	assert not (dest / "gh-app-read").exists()
	assert "gh_app_read_dir=skipped" in proc.stderr


def test_transfer_never_writes_into_the_folder(tmp_path):
	host = _host_tree(tmp_path)
	folder = host / "gh-app-read"
	token = _make_token_dir(folder)
	dest = tmp_path / "dest"
	manifest = tmp_path / "manifest.json"
	env = {APP_NAME: str(folder)}
	assert _workspace("snapshot-workspace", host, dest, manifest, env_extra=env).returncode == 0
	(dest / "gh-app-read").mkdir()
	(dest / "gh-app-read" / "token").write_text("agent-written\n")
	(dest / "src" / "app.py").write_text("x = 2\n")
	proc = _workspace("transfer", host, dest, manifest, env_extra=env)
	assert proc.returncode == 0, proc.stderr
	assert (host / "src" / "app.py").read_text() == "x = 2\n"
	assert token.read_text() == SENTINEL + "\n"
	# The folder and the file inside it are both ignored entries.
	assert "transfer ignored=gh_app_read_dir count=2" in proc.stderr


@pytest.mark.parametrize("target", ["folder", "parent", "token", "symlink"])
def test_copy_include_refuses_paths_reaching_the_folder(tmp_path, target):
	parent = tmp_path / "temp"
	folder = parent / "gh-app-read"
	token = _make_token_dir(folder)
	link_parent = tmp_path / "via-link"
	link_parent.mkdir()
	(link_parent / "real").symlink_to(folder)
	source = {"folder": folder, "parent": parent, "token": token, "symlink": link_parent / "real" / "token"}[target]
	proc = _workspace("copy-include", source, tmp_path / "out", env_extra={APP_NAME: str(folder)})
	assert proc.returncode == 1
	assert "include reaches the App read-token folder" in proc.stderr
	assert not (tmp_path / "out").exists()


def test_copy_include_accepts_a_similarly_named_sibling(tmp_path):
	folder = tmp_path / "gh-app-read"
	_make_token_dir(folder)
	sibling = tmp_path / "gh-app-reader"
	sibling.mkdir()
	(sibling / "notes.txt").write_text("ok\n")
	proc = _workspace("copy-include", sibling, tmp_path / "out", env_extra={APP_NAME: str(folder)})
	assert proc.returncode == 0, proc.stderr
	assert (tmp_path / "out" / "notes.txt").exists()


def _load_workspace_module():
	spec = importlib.util.spec_from_file_location("codex_isolated_workspace_app_read", WORKSPACE)
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


def test_relation_helper(tmp_path, monkeypatch):
	module = _load_workspace_module()
	monkeypatch.delenv(APP_NAME, raising=False)
	monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
	assert module.gh_app_read_token_dir() is None
	assert module.gh_app_read_relation(tmp_path) is None
	folder = tmp_path / "gh-app-read"
	_make_token_dir(folder)
	assert module.gh_app_read_token_dir() == os.path.realpath(folder)
	assert module.gh_app_read_relation(folder) == "inside"
	assert module.gh_app_read_relation(folder / "token") == "inside"
	assert module.gh_app_read_relation(tmp_path) == "ancestor"
	assert module.gh_app_read_relation(tmp_path / "gh-app-reader") is None
	monkeypatch.setenv(APP_NAME, str(tmp_path / "absent"))
	assert module.gh_app_read_token_dir() is None


# ---------------------------------------------------------------------------
# 5. Bash guards (review sandbox and exec helper)
# ---------------------------------------------------------------------------

def _run_guard(source: str, call: str, env: dict) -> subprocess.CompletedProcess:
	script = 'fail() { echo "::error::CODEX_ISOLATION $*" >&2; exit 1; }\n' + source + "\n" + call + "\necho accepted\n"
	return subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, timeout=60)


@pytest.mark.parametrize("script,names,message", [
	(REVIEW, ("review_gh_app_read_dir_reaches", "review_gh_app_read_dir_guard"), "mount source reaches the App read-token folder"),
	(EXEC, ("gh_app_read_dir_guard",), "path reaches the App read-token folder"),
])
def test_bash_guards(tmp_path, script, names, message):
	source = "\n".join(_function_body(script, name) for name in names)
	guard = names[-1]
	runner_temp = tmp_path / "rt"
	runner_temp.mkdir()
	env = {"PATH": os.environ["PATH"], "RUNNER_TEMP": str(runner_temp)}
	# No folder yet: every path passes.
	for path in (runner_temp, runner_temp / "gh-app-read"):
		proc = _run_guard(source, f'{guard} "{path}"', env)
		assert proc.returncode == 0 and "accepted" in proc.stdout, proc.stderr
	token = _make_token_dir(runner_temp / "gh-app-read")
	for path in (runner_temp, runner_temp / "gh-app-read", token, Path("/")):
		proc = _run_guard(source, f'{guard} "{path}"', env)
		assert proc.returncode == 1, (path, proc.stdout)
		assert message in proc.stderr
		assert str(runner_temp) not in proc.stderr
	for path in (runner_temp / "review-isolated-x", runner_temp / "gh-app-reader"):
		proc = _run_guard(source, f'{guard} "{path}"', env)
		assert proc.returncode == 0 and "accepted" in proc.stdout, proc.stderr


def test_review_guard_runs_before_every_docker_run():
	lines = REVIEW.read_text(encoding="utf-8").splitlines()
	for index, line in enumerate(lines):
		if "docker run " not in line or line.lstrip().startswith("#"):
			continue
		window = "\n".join(lines[max(0, index - 3):index])
		assert "review_gh_app_read_dir_guard " in window, (index + 1, line)
		assert '"${root}"' in window


def test_review_static_agents_refuses_the_folder():
	text = REVIEW.read_text(encoding="utf-8")
	assert 'review_gh_app_read_dir_reaches "${review_static_agents_file}"; then' in text
	assert "review_static_agents_refusal=app_read_dir" in text


def test_exec_guard_wired_on_every_extra_mount_source():
	text = EXEC.read_text(encoding="utf-8")
	for variable in ("static_context_src", "codex_home", "claude_home", "include"):
		assert f'gh_app_read_dir_guard "${{{variable}}}"' in text, variable
	guard_at = text.index('gh_app_read_dir_guard "${include}"')
	copy_at = text.index('workspace_py copy-include "${include}" "${root}/include${include}"')
	assert guard_at < copy_at
