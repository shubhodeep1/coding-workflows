#!/usr/bin/env python3
"""Behaviour tests for scripts/codex_isolated_exec.sh.

Docker is replaced by tests/codex_isolation_fakes.py's recording `docker`,
which runs a fake `codex` inside the mounted copy. Everything else is real:
the snapshot, the synthetic .git, the host-side model broker and the
workspace transfer. The assertions are the isolation contract: neither
Docker nor the agent ever receives GH_TOKEN / GITHUB_TOKEN / GH_PAT, the
OpenRouter key or the Telegram secret; the container has no network, a
read-only root and no capabilities; the host checkout and its .git are never
mounted; and Codex never falls back to running on the host.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from codex_isolation_fakes import (  # noqa: E402
	assert_no_secret_env,
	copy_isolation_support,
	docker_runs,
	install_fake_docker,
	read_docker_log,
	short_temp_dir,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
TOKEN = "ghp_isolationtesttoken000000000000000000"
OPENROUTER_KEY = "sk-or-isolation-test-key"

FAKE_CODEX = r'''#!__PYTHON__
import json, os, sys
prompt = sys.stdin.read()
record = {"argv": sys.argv[1:], "cwd": os.getcwd(), "env": dict(os.environ), "prompt": prompt,
	"files": sorted(os.listdir("."))}
gitcfg = os.path.join(".git", "config")
record["gitconfig"] = open(gitcfg).read() if os.path.exists(gitcfg) else ""
with open(__LOG__, "a") as handle:
	handle.write(json.dumps(record) + "\n")
action = os.environ.get("CODEX_ISOLATED_WORKDIR") and __ACTION__
if action == "edit":
	open("src/app.py", "w").write("print('edited by agent')\n")
	open("new_file.py", "w").write("y = 2\n")
elif action == "symlink":
	os.symlink("/etc/passwd", "evil")
elif action == "bump_manifest":
	open("package.json", "w").write('{"name":"test","dependencies":{"ws":"^8.18.0"},"overrides":{"tar":"^7.4.3"}}\n')
elif action == "bump_manifest_file_folder":
	open("package.json", "w").write('{"name":"test","dependencies":{"ws":"^8.18.0","p":"file:packages/p"}}\n')
print("FAKE_CODEX_OUTPUT")
sys.exit(int(__EXIT__))
'''


def git(repo, *args):
	env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
	env.update({"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})
	return subprocess.run(["git", *args], cwd=repo, env=env, check=True, capture_output=True, text=True).stdout


@pytest.fixture()
def sandbox(tmp_path):
	runner_temp = short_temp_dir()
	scripts = tmp_path / "support"
	copy_isolation_support(scripts)
	repo = runner_temp / "repo"
	repo.mkdir()
	git(repo, "init", "-q")
	git(repo, "remote", "add", "origin", f"https://x-access-token:{TOKEN}@github.com/o/r")
	(repo / "src").mkdir()
	(repo / "src" / "app.py").write_text("print('app')\n")
	git(repo, "add", "-A")
	git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
	bin_dir = tmp_path / "bin"
	docker_log = tmp_path / "docker.jsonl"
	codex_log = tmp_path / "codex.jsonl"
	install_fake_docker(bin_dir, docker_log)
	codex_home = tmp_path / "hostcodex"
	codex_home.mkdir()
	(codex_home / "config.toml").write_text('web_search = "disabled"\nmodel_reasoning_effort = "low"\n')
	yield {
		"runner_temp": runner_temp,
		"scripts": scripts,
		"repo": repo,
		"bin": bin_dir,
		"docker_log": docker_log,
		"codex_log": codex_log,
		"codex_home": codex_home,
	}
	shutil.rmtree(runner_temp, ignore_errors=True)


def write_fake_codex(sandbox, action="none", exit_code=0):
	script = (
		FAKE_CODEX.replace("__PYTHON__", sys.executable)
		.replace("__LOG__", repr(str(sandbox["codex_log"])))
		.replace("__ACTION__", repr(action))
		.replace("__EXIT__", repr(str(exit_code)))
	)
	target = sandbox["bin"] / "codex"
	target.write_text(script)
	target.chmod(0o755)


def run_helper(sandbox, *helper_args, env_extra=None, path=None, prompt="Prompt with untrusted issue text"):
	env = {
		"PATH": path if path is not None else f"{sandbox['bin']}:{os.environ['PATH']}",
		"HOME": str(sandbox["runner_temp"]),
		"RUNNER_TEMP": str(sandbox["runner_temp"]),
		"CODEX_HOME": str(sandbox["codex_home"]),
		"GH_TOKEN": TOKEN,
		"GITHUB_TOKEN": TOKEN,
		"GH_PAT": TOKEN,
		"OPENROUTER_API_KEY": OPENROUTER_KEY,
		"TG_BOT_SECRET": "tg-secret",
		"PYTHONDONTWRITEBYTECODE": "1",
	}
	env.update(env_extra or {})
	return subprocess.run(
		["bash", str(sandbox["scripts"] / "codex_isolated_exec.sh"), *helper_args],
		cwd=sandbox["repo"],
		input=prompt,
		capture_output=True,
		text=True,
		env=env,
		timeout=120,
	)


CODEX_ARGS = ["--", "--ask-for-approval", "never", "exec", "--skip-git-repo-check", "--model", "openai/gpt-5.4", "--sandbox", "danger-full-access"]


def codex_records(sandbox):
	path = sandbox["codex_log"]
	return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def mounts_of(run_entry):
	argv = run_entry["argv"]
	return [argv[i + 1] for i, value in enumerate(argv) if value == "--mount"]


def test_read_only_run_has_no_secrets_no_network_and_no_host_checkout(sandbox):
	write_fake_codex(sandbox)
	proc = run_helper(sandbox, "run", "--mode", "read-only", *CODEX_ARGS)
	assert proc.returncode == 0, proc.stderr
	assert proc.stdout.strip() == "FAKE_CODEX_OUTPUT"

	for entry in read_docker_log(sandbox["docker_log"]):
		# LC_CTYPE is added by the fake docker's own Python (PEP 538).
		assert set(entry["env"]) <= {"PATH", "HOME", "LC_CTYPE"}, entry["env"].keys()
	run_entry = docker_runs(sandbox["docker_log"])[0]
	argv = run_entry["argv"]
	for flag in ("--init", "--read-only", "-i"):
		assert flag in argv
	assert argv[argv.index("--network") + 1] == "none"
	assert argv[argv.index("--cap-drop") + 1] == "ALL"
	assert argv[argv.index("--security-opt") + 1] == "no-new-privileges"
	env_flags = [argv[i + 1] for i, value in enumerate(argv) if value == "--env"]
	assert "CODEX_ISOLATED_PROXY_KEY=isolated-placeholder" in env_flags
	assert not any(OPENROUTER_KEY in flag or TOKEN in flag for flag in env_flags)
	repo = str(sandbox["repo"])
	work_mounts = [m for m in mounts_of(run_entry) if f"dst={repo}" in m]
	assert len(work_mounts) == 1 and work_mounts[0].endswith(",readonly")
	assert f"src={repo}," not in work_mounts[0], "the host checkout itself must never be mounted"
	assert not any("/.git" in m or "docker.sock" in m for m in mounts_of(run_entry))

	record = codex_records(sandbox)[0]
	assert_no_secret_env(record["env"])
	assert record["cwd"] != repo
	assert TOKEN not in record["gitconfig"]
	assert record["prompt"] == "Prompt with untrusted issue text"
	assert record["argv"][-4:] == ["--model", "openai/gpt-5.4", "--sandbox", "danger-full-access"]
	assert record["env"]["CODEX_ISOLATED_REASONING"] == "low"
	assert record["env"]["CODEX_ISOLATED_WEB_SEARCH"] == "disabled"


def test_codex_exit_status_passes_through(sandbox):
	write_fake_codex(sandbox, exit_code=3)
	proc = run_helper(sandbox, "run", "--mode", "read-only", *CODEX_ARGS)
	assert proc.returncode == 3


def test_model_equals_form_is_forwarded_to_isolated_codex(sandbox):
	write_fake_codex(sandbox)
	proc = run_helper(sandbox, "run", "--mode", "read-only", "--", "exec", "--model=openai/gpt-5.4")
	assert proc.returncode == 0, proc.stderr
	assert codex_records(sandbox)[0]["argv"][-1] == "--model=openai/gpt-5.4"


def test_workspace_run_copies_agent_edits_back(sandbox):
	write_fake_codex(sandbox, action="edit")
	proc = run_helper(sandbox, "run", "--mode", "workspace", *CODEX_ARGS)
	assert proc.returncode == 0, proc.stderr
	repo = sandbox["repo"]
	assert (repo / "src" / "app.py").read_text() == "print('edited by agent')\n"
	assert (repo / "new_file.py").read_text() == "y = 2\n"
	assert TOKEN in (repo / ".git" / "config").read_text()
	run_entry = docker_runs(sandbox["docker_log"])[0]
	work_mount = [m for m in mounts_of(run_entry) if f"dst={repo}" in m][0]
	assert not work_mount.endswith(",readonly")


def test_workspace_symlink_result_is_refused(sandbox):
	write_fake_codex(sandbox, action="symlink")
	proc = run_helper(sandbox, "run", "--mode", "workspace", *CODEX_ARGS)
	assert proc.returncode == 1
	assert "workspace transfer rejected" in proc.stderr
	assert not (sandbox["repo"] / "evil").is_symlink()


def test_missing_docker_fails_closed_and_never_runs_host_codex(sandbox, tmp_path):
	write_fake_codex(sandbox)
	(sandbox["bin"] / "docker").unlink()
	# PATH holds the fake codex (standing in for the host binary) and every
	# system tool except Docker.
	no_docker = tmp_path / "no-docker-bin"
	no_docker.mkdir()
	for system_dir in ("/usr/local/bin", "/usr/bin", "/bin"):
		if not Path(system_dir).is_dir():
			continue
		for entry in Path(system_dir).iterdir():
			target = no_docker / entry.name
			# lexists, not exists: a dangling system symlink (ubuntu-26.04 ships
			# /usr/bin/grub-ntldr-img as one) makes exists() false for the link
			# already made, and /bin -> /usr/bin repeats every entry.
			if entry.name != "docker" and not os.path.lexists(target):
				target.symlink_to(entry)
	path = f"{sandbox['bin']}:{no_docker}"
	proc = run_helper(sandbox, "run", "--mode", "read-only", *CODEX_ARGS, path=path)
	assert proc.returncode == 1
	assert "::error::CODEX_ISOLATION" in proc.stderr
	assert codex_records(sandbox) == []


def test_missing_openrouter_key_fails_closed(sandbox):
	write_fake_codex(sandbox)
	proc = run_helper(sandbox, "run", "--mode", "read-only", *CODEX_ARGS, env_extra={"OPENROUTER_API_KEY": ""})
	assert proc.returncode == 1
	assert codex_records(sandbox) == []


def test_comma_in_workdir_is_rejected_before_docker_mount(sandbox):
	unsafe = sandbox["repo"] / "comma,path"
	unsafe.mkdir()
	proc = run_helper(sandbox, "run", "--mode", "read-only", "--workdir", str(unsafe), *CODEX_ARGS)
	assert proc.returncode == 1 and "workdir path rejected" in proc.stderr
	assert not docker_runs(sandbox["docker_log"])


def test_comma_in_runner_temp_is_rejected_before_docker_mount(sandbox):
	unsafe = sandbox["runner_temp"] / "comma,path"
	unsafe.mkdir()
	proc = run_helper(sandbox, "run", "--mode", "read-only", *CODEX_ARGS, env_extra={"RUNNER_TEMP": str(unsafe)})
	assert proc.returncode == 1 and "sandbox parent path rejected" in proc.stderr
	assert not docker_runs(sandbox["docker_log"])


def test_include_is_mounted_read_only_at_its_own_path(sandbox):
	write_fake_codex(sandbox)
	runtime = sandbox["runner_temp"] / "runtime"
	runtime.mkdir()
	(runtime / "context.txt").write_text("context\n")
	proc = run_helper(sandbox, "run", "--mode", "read-only", "--include", str(runtime / "context.txt"), *CODEX_ARGS)
	assert proc.returncode == 0, proc.stderr
	run_entry = docker_runs(sandbox["docker_log"])[0]
	include_mounts = [m for m in mounts_of(run_entry) if f"dst={runtime}/context.txt" in m]
	assert len(include_mounts) == 1 and include_mounts[0].endswith(",readonly")


def test_persistent_root_is_reused_and_cleaned_up(sandbox):
	write_fake_codex(sandbox, action="edit")
	prep = run_helper(sandbox, "prepare", "--workdir", str(sandbox["repo"]))
	assert prep.returncode == 0, prep.stderr
	root = prep.stdout.strip()
	assert Path(root).name.startswith("codex-isolated-")
	proc = run_helper(sandbox, "run", "--mode", "workspace", "--root", root, *CODEX_ARGS)
	assert proc.returncode == 0, proc.stderr
	assert Path(root).is_dir(), "a persistent root survives the run"
	assert run_helper(sandbox, "cleanup", "--root", root).returncode == 0
	assert not Path(root).exists()


def test_prepare_deps_networked_container_sees_no_source(sandbox):
	(sandbox["repo"] / "package.json").write_text('{"name":"test"}\n')
	(sandbox["repo"] / "package-lock.json").write_text("{}\n")
	(sandbox["repo"] / ".yarnrc.yml").write_text("yarnPath: ./evil.cjs\n")
	prep = run_helper(sandbox, "prepare", "--deps")
	assert prep.returncode == 0, prep.stderr
	root = Path(prep.stdout.strip())
	try:
		(runner,) = docker_runs(sandbox["docker_log"])
		argv = runner["argv"]
		assert argv[argv.index("--network") + 1] == "none"
		assert argv[argv.index("--workdir") + 1] == "/codex-deps"
		mounts = mounts_of(runner)
		assert len(mounts) == 4
		assert any(f"src={root}/deps-stage,dst=/codex-deps" in m for m in mounts)
		assert any(m.endswith("dst=/socket") for m in mounts)
		assert any(m.endswith("dst=/support/dependency_registry_proxy.py,readonly") for m in mounts)
		assert not any(f"src={root}/work" in m or f"dst={sandbox['repo']}" in m for m in mounts)
		assert "src/app.py" not in json.dumps(runner)
		assert not (root / "deps-stage").exists()
	finally:
		assert run_helper(sandbox, "cleanup", "--root", str(root)).returncode == 0


@pytest.mark.parametrize("with_node,with_requirements", [(False, False), (True, False), (False, True), (True, True)])
def test_prepare_deps_pyproject_source_install_is_offline(sandbox, with_node, with_requirements):
	(sandbox["repo"] / "pyproject.toml").write_text('[project]\nname = "sample"\ndependencies = ["requests"]\n')
	if with_node:
		(sandbox["repo"] / "package.json").write_text('{}\n')
	if with_requirements:
		(sandbox["repo"] / "requirements.txt").write_text('pytest==8\n')
	prep = run_helper(sandbox, "prepare", "--deps")
	assert prep.returncode == 0, prep.stderr
	root = Path(prep.stdout.strip())
	try:
		networked, offline = docker_runs(sandbox["docker_log"])
		assert networked["argv"][networked["argv"].index("--network") + 1] == "none"
		assert "--network" in offline["argv"]
		assert offline["argv"][offline["argv"].index("--network") + 1] == "none"
		assert "--read-only" in offline["argv"] and "--tmpfs" in offline["argv"]
		assert any(f"src={root}/work,dst={sandbox['repo']}" in m for m in mounts_of(offline))
		assert not any(f"src={root}/work" in m for m in mounts_of(networked))
	finally:
		assert run_helper(sandbox, "cleanup", "--root", str(root)).returncode == 0


def test_prepare_deps_node_modules_remain_in_prep_root(sandbox):
	(sandbox["repo"] / "package.json").write_text("{}\n")
	install_fake_docker(sandbox["bin"], sandbox["docker_log"], {"FAKE_DEPS_CREATE_NODE_MODULES": "1"})
	prep = run_helper(sandbox, "prepare", "--deps")
	assert prep.returncode == 0, prep.stderr
	root = Path(prep.stdout.strip())
	try:
		assert (root / "work" / "node_modules" / "marker").read_text() == "installed\n"
		assert not (sandbox["repo"] / "node_modules").exists()
		assert "node_modules" in json.loads((root / "manifest.json").read_text())["prep_roots"]
		write_fake_codex(sandbox, action="edit")
		result = run_helper(sandbox, "run", "--mode", "workspace", "--root", str(root), *CODEX_ARGS)
		assert result.returncode == 0, result.stderr
		assert not (sandbox["repo"] / "node_modules").exists()
		assert (sandbox["repo"] / "new_file.py").exists()
	finally:
		assert run_helper(sandbox, "cleanup", "--root", str(root)).returncode == 0


def _nested_worker(repo: Path) -> Path:
	worker = repo / "cloudflare" / "funtoken-competition-worker"
	worker.mkdir(parents=True)
	(worker / "package.json").write_text('{"name":"worker"}\n')
	(worker / "package-lock.json").write_text("{}\n")
	(worker / "index.ts").write_text("export {}\n")
	return worker


def test_prepare_deps_installs_a_nested_node_project_into_the_sandbox_only(sandbox):
	# tele-funtoken-msg-scoring#4770: the Worker's own package.json was never installed.
	_nested_worker(sandbox["repo"])
	install_fake_docker(sandbox["bin"], sandbox["docker_log"], {"FAKE_DEPS_CREATE_NODE_MODULES": "1"})
	prep = run_helper(sandbox, "prepare", "--deps")
	assert prep.returncode == 0, prep.stderr
	assert "stage-deps nested_node=1 nested_over_limit=0" in prep.stderr
	assert "handoff-nested-deps moved=1" in prep.stderr
	root = Path(prep.stdout.strip())
	try:
		(runner,) = docker_runs(sandbox["docker_log"])
		assert runner["argv"][runner["argv"].index("--network") + 1] == "none"
		assert not any(f"src={root}/work" in m for m in mounts_of(runner))
		assert "index.ts" not in json.dumps(runner)
		installed = root / "work" / "cloudflare" / "funtoken-competition-worker" / "node_modules" / "marker"
		assert installed.read_text() == "nested 0\n"
		assert "cloudflare/funtoken-competition-worker/node_modules" in json.loads((root / "manifest.json").read_text())["prep_roots"]
		assert not (root / "nested-deps.json").exists()
		write_fake_codex(sandbox, action="edit")
		result = run_helper(sandbox, "run", "--mode", "workspace", "--root", str(root), *CODEX_ARGS)
		assert result.returncode == 0, result.stderr
		assert not (sandbox["repo"] / "cloudflare" / "funtoken-competition-worker" / "node_modules").exists()
		assert (sandbox["repo"] / "new_file.py").exists()
	finally:
		assert run_helper(sandbox, "cleanup", "--root", str(root)).returncode == 0


def test_prepare_deps_nested_handoff_ignores_a_rewritten_stage_list(sandbox):
	_nested_worker(sandbox["repo"])
	# A plausible redirect target: a package.json but no lockfile, so it is
	# not a nested project of its own and only a rewritten list could name it.
	(sandbox["repo"] / "src" / "package.json").write_text('{"name":"src"}\n')
	install_fake_docker(sandbox["bin"], sandbox["docker_log"], {"FAKE_DEPS_CREATE_NODE_MODULES": "1", "FAKE_DEPS_TAMPER_NESTED": "1"})
	prep = run_helper(sandbox, "prepare", "--deps")
	assert prep.returncode == 0, prep.stderr
	root = Path(prep.stdout.strip())
	try:
		assert (root / "work" / "cloudflare" / "funtoken-competition-worker" / "node_modules" / "marker").is_file()
		assert not (root / "work" / "src" / "node_modules").exists()
	finally:
		assert run_helper(sandbox, "cleanup", "--root", str(root)).returncode == 0


def test_prepare_deps_failure_remains_unverified_warning(sandbox):
	install_fake_docker(sandbox["bin"], sandbox["docker_log"], {"FAKE_DEPS_FAIL": "1"})
	prep = run_helper(sandbox, "prepare", "--deps")
	assert prep.returncode == 0, prep.stderr
	assert "agent runs without preinstalled dependencies" in prep.stderr
	root = Path(prep.stdout.strip())
	assert (root / "manifest.json").exists()
	assert run_helper(sandbox, "cleanup", "--root", str(root)).returncode == 0


@pytest.mark.parametrize("mode", ["both", "pyproject"])
def test_dependency_fallback_reports_missing_dev_dependencies(tmp_path, mode):
	meta = tmp_path / ".codex-deps"
	meta.mkdir()
	(meta / "python").write_text(mode + "\n")
	shell_source = (REPO_ROOT / "scripts" / "codex_isolated_exec.sh").read_text()
	case_start = shell_source.index('case "$(cat .codex-deps/python)" in')
	case_end = shell_source.index('if [ -f .codex-deps/want-pytest ]', case_start)
	command = ('pip() { case "$*" in *dev.txt*) return 1 ;; *) return 0 ;; esac; }\n'
		'install_failed=false\n' + shell_source[case_start:case_end] + '\nprintf "%s\\n" "$install_failed"\n')
	proc = subprocess.run(["bash", "-c", command], cwd=tmp_path, capture_output=True, text=True, check=True)
	assert proc.stdout.strip() == "true"


@pytest.mark.parametrize("installable", [False, True])
def test_dependency_prepare_has_only_allowlisted_proxy_egress(sandbox, installable):
	(sandbox["repo"] / "requirements.txt").write_text("example==1\n")
	if installable:
		(sandbox["repo"] / "setup.py").write_text("from setuptools import setup\nsetup(name='sample')\n")
	prep = run_helper(sandbox, "prepare", "--workdir", str(sandbox["repo"]), "--deps")
	assert prep.returncode == 0, prep.stderr
	root = Path(prep.stdout.strip())
	runs = docker_runs(sandbox["docker_log"])
	assert len(runs) == (2 if installable else 1)
	argv = runs[0]["argv"]
	assert argv[argv.index("--network") + 1] == "none"
	assert any(f"src={root}/deps-stage,dst=/codex-deps" in mount for mount in mounts_of(runs[0]))
	assert not any(f"src={root}/work" in mount for mount in mounts_of(runs[0]))
	if installable:
		assert any(f"src={root}/work" in mount for mount in mounts_of(runs[1]))
		assert runs[1]["argv"][runs[1]["argv"].index("--network") + 1] == "none"
	assert any(mount.endswith("dst=/socket") for mount in mounts_of(runs[0]))
	assert any(mount.endswith("dst=/support/dependency_registry_proxy.py,readonly") for mount in mounts_of(runs[0]))
	assert "HTTPS_PROXY=http://127.0.0.1:3128" in argv
	assert "proxy=on" in prep.stderr
	assert not (root / "socket" / "registry.sock").exists()
	assert run_helper(sandbox, "cleanup", "--root", str(root)).returncode == 0


def test_missing_proxy_skips_dependency_container(sandbox):
	(sandbox["scripts"] / "dependency_registry_proxy.py").unlink()
	prep = run_helper(sandbox, "prepare", "--workdir", str(sandbox["repo"]), "--deps")
	assert prep.returncode == 0, prep.stderr
	assert "deps_skipped reason=proxy_support_missing" in prep.stderr
	assert "proxy=skipped" in prep.stderr
	assert not docker_runs(sandbox["docker_log"])
	assert run_helper(sandbox, "cleanup", "--root", prep.stdout.strip()).returncode == 0


def test_foreign_root_is_rejected(sandbox, tmp_path):
	write_fake_codex(sandbox)
	foreign = sandbox["runner_temp"] / "not-ours"
	foreign.mkdir()
	proc = run_helper(sandbox, "run", "--mode", "workspace", "--root", str(foreign), *CODEX_ARGS)
	assert proc.returncode == 1 and "sandbox root rejected" in proc.stderr
	proc = run_helper(sandbox, "cleanup", "--root", str(foreign))
	assert proc.returncode == 1 and foreign.exists()


def test_thread_reuse_direct_run_launches_through_the_helper(sandbox, tmp_path):
	write_fake_codex(sandbox)
	prompt = tmp_path / "prompt.txt"
	prompt.write_text("Prompt\n")
	output = tmp_path / "out.txt"
	env = {
		"PATH": f"{sandbox['bin']}:{os.environ['PATH']}",
		"HOME": str(sandbox["runner_temp"]),
		"RUNNER_TEMP": str(sandbox["runner_temp"]),
		"CODEX_HOME": str(sandbox["codex_home"]),
		"GH_TOKEN": TOKEN,
		"OPENROUTER_API_KEY": OPENROUTER_KEY,
		"RUNTIME_DIR": str(tmp_path / "runtime"),
		"CODEX_ISOLATED_EXEC": str(sandbox["scripts"] / "codex_isolated_exec.sh"),
		"CODEX_ISOLATED_MODE": "read-only",
		"CODEX_THREAD_REUSE_STATE_KEY": "implement",
		"CODEX_THREAD_REUSE_PROMPT_FILE": str(prompt),
		"CODEX_THREAD_REUSE_OUTPUT_FILE": str(output),
		"CODEX_THREAD_REUSE_PHASE": "implement",
		"CODEX_THREAD_REUSE_MODEL": "openai/gpt-5.4",
		"PYTHONDONTWRITEBYTECODE": "1",
	}
	proc = subprocess.run(
		["bash", str(REPO_ROOT / "scripts" / "codex_thread_reuse.sh"), "direct-run"],
		cwd=sandbox["repo"], env=env, capture_output=True, text=True, timeout=120,
	)
	assert proc.returncode == 0, proc.stderr
	assert output.read_text().strip() == "FAKE_CODEX_OUTPUT"
	assert docker_runs(sandbox["docker_log"]), "codex_thread_reuse.sh must launch through the helper"
	assert_no_secret_env(codex_records(sandbox)[0]["env"])


# --- the Claude engine (scripts/ai_engine.sh claude_run; CLAUDE.md answer Q16 A) -----

CLAUDE_TOKEN = "sk-ant-oat01-isolationtesttoken"

FAKE_CLAUDE = r'''#!__PYTHON__
import json, os, subprocess, sys
mounts = json.loads(os.environ.get("FAKE_CONTAINER_MOUNTS", "[]"))
support = next((m["src"] for m in mounts if m.get("dst") == "/support"), "")
show = subprocess.run(["git", "show", "HEAD:CLAUDE.md"], capture_output=True, text=True)
record = {"argv": sys.argv[1:], "env": dict(os.environ), "prompt": sys.stdin.read(),
	"files": sorted(os.listdir(".")), "support": sorted(os.listdir(support)) if support else [],
	"git_show_claude_md": show.returncode == 0}
with open(__LOG__, "a") as handle:
	handle.write(json.dumps(record) + "\n")
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "ok"}))
'''


@pytest.fixture()
def claude_engine(sandbox, tmp_path):
	(sandbox["repo"] / "CLAUDE.md").write_text("repository instructions\n")
	git(sandbox["repo"], "add", "-A")
	git(sandbox["repo"], "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "claude md")
	script = FAKE_CLAUDE.replace("__PYTHON__", sys.executable).replace("__LOG__", repr(str(tmp_path / "claude.jsonl")))
	(sandbox["bin"] / "claude").write_text(script)
	(sandbox["bin"] / "claude").chmod(0o755)
	files = tmp_path / "claude-files"
	files.mkdir()
	token = sandbox["runner_temp"] / "token-A"
	token.write_text(CLAUDE_TOKEN + "\n")
	token.chmod(0o600)
	for name, text in (("settings.json", '{"permissions": {"deny": []}}'), ("guard.py", "print('guard')\n"), ("instructions.md", "instructions\n")):
		(files / name).write_text(text)
	args = [
		"run", "--engine", "claude", "--mode", "read-only",
		"--claude-token-file", str(token), "--claude-models", "claude-opus-5-5,claude-haiku-4-5",
		"--claude-cli-version", "2.1.289", "--claude-settings", str(files / "settings.json"),
		"--claude-guard-hook", str(files / "guard.py"), "--claude-instructions", str(files / "instructions.md"),
	]
	return {"args": args, "log": tmp_path / "claude.jsonl", "token": token}


CLAUDE_ARGS = ["--", "-p", "--model", "claude-opus-5-5", "--settings", "/support/settings.json"]


def claude_records(engine):
	return [json.loads(line) for line in engine["log"].read_text().splitlines()] if engine["log"].exists() else []


def test_claude_engine_runs_behind_the_relay_without_credentials(sandbox, claude_engine):
	proc = run_helper(sandbox, *claude_engine["args"], "--hide-claude-md", *CLAUDE_ARGS, env_extra={"OPENROUTER_API_KEY": ""})
	assert proc.returncode == 0, proc.stderr
	record = claude_records(claude_engine)[0]
	assert_no_secret_env(record["env"])
	assert record["env"]["CLAUDE_CODE_OAUTH_TOKEN"] == "isolated-placeholder"
	assert record["env"]["ANTHROPIC_BASE_URL"] == "http://127.0.0.1:8765"
	assert record["argv"] == CLAUDE_ARGS[1:]
	assert record["support"] == ["claude_anthropic_relay.py", "guard.py", "instructions.md", "settings.json"]
	# hide_claude_md: absent from the copy and from the synthetic git tree.
	assert "CLAUDE.md" not in record["files"] and "src" in record["files"]
	assert record["git_show_claude_md"] is False
	(run,) = docker_runs(sandbox["docker_log"])
	dumped = json.dumps(run)
	assert CLAUDE_TOKEN not in dumped and str(claude_engine["token"]) not in dumped
	assert TOKEN not in dumped and OPENROUTER_KEY not in dumped
	argv = run["argv"]
	assert argv[argv.index("--network") + 1] == "none"
	assert "--read-only" in argv
	assert all(".git" not in mount for mount in mounts_of(run))
	builds = [entry for entry in read_docker_log(sandbox["docker_log"]) if entry["argv"][:1] == ["build"]]
	assert any("CLAUDE_CLI_VERSION=2.1.289" in entry["argv"] for entry in builds)
	assert CLAUDE_TOKEN not in proc.stderr + proc.stdout


def test_claude_engine_model_must_be_allowed(sandbox, claude_engine):
	proc = run_helper(sandbox, *claude_engine["args"], "--", "-p", "--model", "claude-other-1")
	assert proc.returncode == 1
	assert "--model must be one of --claude-models" in proc.stderr
	assert docker_runs(sandbox["docker_log"]) == []


def test_claude_engine_without_docker_reports_unavailable(sandbox, claude_engine, tmp_path):
	bare = tmp_path / "bare-bin"
	bare.mkdir()
	for tool in ("bash", "python3", "realpath", "dirname", "basename", "mktemp", "env", "cat", "chmod", "mkdir", "rm", "id"):
		found = shutil.which(tool)
		if found:
			(bare / tool).symlink_to(found)
	proc = run_helper(sandbox, *claude_engine["args"], *CLAUDE_ARGS, path=str(bare))
	assert proc.returncode == 75, proc.stderr
	assert "CODEX_ISOLATION unavailable engine=claude reason=docker_missing" in proc.stderr
	assert claude_records(claude_engine) == []


def test_claude_engine_relay_failure_is_its_own_exit(sandbox, claude_engine):
	claude_engine["token"].chmod(0o644)  # claude_anthropic_relay.py refuses it
	proc = run_helper(sandbox, *claude_engine["args"], *CLAUDE_ARGS)
	assert proc.returncode == 73, proc.stderr
	assert "CODEX_ISOLATION relay_unavailable engine=claude" in proc.stderr
	assert claude_records(claude_engine) == []


def test_claude_home_is_mounted_as_the_session_store(sandbox, claude_engine, tmp_path):
	home = sandbox["runner_temp"] / "claude-home"
	proc = run_helper(sandbox, *claude_engine["args"], "--claude-home", str(home), *CLAUDE_ARGS)
	assert proc.returncode == 0, proc.stderr
	(run,) = docker_runs(sandbox["docker_log"])
	assert f"type=bind,src={home},dst=/home/agent/.claude" in mounts_of(run)
	assert oct(home.stat().st_mode & 0o777) == "0o700"


def test_claude_options_are_refused_for_codex_and_prepare(sandbox, claude_engine):
	proc = run_helper(sandbox, "prepare", "--engine", "claude", "--workdir", str(sandbox["repo"]))
	assert proc.returncode == 2
	write_fake_codex(sandbox)
	proc = run_helper(sandbox, "run", "--mode", "read-only", "--claude-home", str(sandbox["runner_temp"] / "h"), *CODEX_ARGS)
	assert proc.returncode == 1 and "--claude-home needs --engine claude" in proc.stderr


# --- bounded image-build retries (issue #7196) ---------------------------------------

def builds_of(sandbox):
	return [entry for entry in read_docker_log(sandbox["docker_log"]) if entry["argv"][:1] == ["build"]]


RETRY_ENV = {"CODEX_ISOLATED_IMAGE_BUILD_ATTEMPTS": "3", "CODEX_ISOLATED_IMAGE_BUILD_RETRY_SLEEP_SECS": "0"}


def test_image_build_retry_recovers_a_run(sandbox):
	write_fake_codex(sandbox)
	install_fake_docker(sandbox["bin"], sandbox["docker_log"], {"FAKE_DOCKER_BUILD_FAIL_TIMES": "2"})
	proc = run_helper(sandbox, "run", "--mode", "read-only", *CODEX_ARGS, env_extra=RETRY_ENV)
	assert proc.returncode == 0, proc.stderr
	assert len(builds_of(sandbox)) == 3
	assert proc.stderr.count("CODEX_ISOLATION image_build attempt=") == 3
	assert "attempt=1/3 outcome=retry" in proc.stderr and "attempt=2/3 outcome=retry" in proc.stderr
	assert "attempt=3/3 outcome=ok" in proc.stderr
	assert proc.stdout.strip() == "FAKE_CODEX_OUTPUT"


def test_image_build_retry_recovers_prepare_deps(sandbox):
	(sandbox["repo"] / "requirements.txt").write_text("example==1\n")
	install_fake_docker(sandbox["bin"], sandbox["docker_log"], {"FAKE_DOCKER_BUILD_FAIL_TIMES": "2"})
	prep = run_helper(sandbox, "prepare", "--workdir", str(sandbox["repo"]), "--deps", env_extra=RETRY_ENV)
	assert prep.returncode == 0, prep.stderr
	assert len(builds_of(sandbox)) == 3
	assert "attempt=3/3 outcome=ok" in prep.stderr
	assert docker_runs(sandbox["docker_log"]), "the dependency container runs after the retried build"
	assert run_helper(sandbox, "cleanup", "--root", prep.stdout.strip()).returncode == 0


def test_image_build_retry_exhausted_fails_closed_and_removes_the_root(sandbox):
	(sandbox["repo"] / "requirements.txt").write_text("example==1\n")
	install_fake_docker(sandbox["bin"], sandbox["docker_log"], {"FAKE_DOCKER_BUILD_FAIL": "1"})
	prep = run_helper(sandbox, "prepare", "--workdir", str(sandbox["repo"]), "--deps", env_extra=RETRY_ENV)
	assert prep.returncode == 1
	assert len(builds_of(sandbox)) == 3
	assert "sandbox image build failed" in prep.stderr
	assert "attempt=3/3 outcome=fail" in prep.stderr
	assert prep.stdout.strip() == ""
	assert not list(sandbox["runner_temp"].glob("codex-isolated-*"))
	assert not docker_runs(sandbox["docker_log"])


def test_image_build_is_attempted_once_by_default(sandbox):
	write_fake_codex(sandbox)
	install_fake_docker(sandbox["bin"], sandbox["docker_log"], {"FAKE_DOCKER_BUILD_FAIL": "1"})
	proc = run_helper(sandbox, "run", "--mode", "read-only", *CODEX_ARGS)
	assert proc.returncode == 1
	assert len(builds_of(sandbox)) == 1
	assert "image_build attempt=" not in proc.stderr
	assert codex_records(sandbox) == []


@pytest.mark.parametrize("value, expected_builds, warned", [("abc", 1, True), ("0", 1, True), ("9", 5, False)])
def test_image_build_attempts_are_validated_and_capped(sandbox, value, expected_builds, warned):
	write_fake_codex(sandbox)
	install_fake_docker(sandbox["bin"], sandbox["docker_log"], {"FAKE_DOCKER_BUILD_FAIL": "1"})
	env = {"CODEX_ISOLATED_IMAGE_BUILD_ATTEMPTS": value, "CODEX_ISOLATED_IMAGE_BUILD_RETRY_SLEEP_SECS": "0"}
	proc = run_helper(sandbox, "run", "--mode", "read-only", *CODEX_ARGS, env_extra=env)
	assert proc.returncode == 1
	assert len(builds_of(sandbox)) == expected_builds
	assert ("image_build invalid_attempts" in proc.stderr) is warned


def test_non_build_isolation_failures_are_not_retried(sandbox):
	write_fake_codex(sandbox)
	unsafe = sandbox["repo"] / "comma,path"
	unsafe.mkdir()
	proc = run_helper(sandbox, "run", "--mode", "read-only", "--workdir", str(unsafe), *CODEX_ARGS, env_extra=RETRY_ENV)
	assert proc.returncode == 1 and "workdir path rejected" in proc.stderr
	assert builds_of(sandbox) == []
	assert "image_build attempt=" not in proc.stderr


def test_claude_engine_build_failure_stays_single_attempt(sandbox, claude_engine):
	install_fake_docker(sandbox["bin"], sandbox["docker_log"], {"FAKE_DOCKER_BUILD_FAIL": "1"})
	proc = run_helper(sandbox, *claude_engine["args"], *CLAUDE_ARGS)
	assert proc.returncode == 75, proc.stderr
	assert "CODEX_ISOLATION unavailable engine=claude reason=image_build_failed" in proc.stderr
	assert len(builds_of(sandbox)) == 1
	assert claude_records(claude_engine) == []


# --- gawk in the generated image context (issue #7359) -------------------------------

@pytest.mark.parametrize("engine", ["codex", "claude"])
def test_image_context_installs_gawk(tmp_path, engine):
	out = tmp_path / engine
	out.mkdir()
	subprocess.run(
		["bash", str(REPO_ROOT / "scripts" / "codex_isolated_exec.sh"), "image-context", "--engine", engine, "--out", str(out)],
		check=True,
	)
	(apt_line,) = [line for line in (out / "Dockerfile").read_text().splitlines() if "apt-get install" in line]
	tokens = apt_line.split()
	for package in ("gawk", "ripgrep", "build-essential"):
		assert package in tokens, apt_line


# --- static-context files under /support (issue #8262) -------------------------------


def _static_context_file(sandbox, name="agents_canonical.md", text="# canon\n\n## One\nbody\n"):
	runtime = sandbox["runner_temp"] / "runtime"
	runtime.mkdir(exist_ok=True)
	path = runtime / name
	path.write_text(text)
	return path


def test_static_context_file_is_copied_under_the_read_only_support_mount(sandbox):
	write_fake_codex(sandbox)
	canonical = _static_context_file(sandbox)
	prep = run_helper(sandbox, "prepare", "--workdir", str(sandbox["repo"]))
	assert prep.returncode == 0, prep.stderr
	root = Path(prep.stdout.strip())
	proc = run_helper(sandbox, "run", "--mode", "workspace", "--root", str(root), *CODEX_ARGS,
		env_extra={"CODEX_ISOLATED_STATIC_CONTEXT_FILES": f"{canonical}\n"})
	assert proc.returncode == 0, proc.stderr
	assert "CODEX_ISOLATION static_context files=1" in proc.stderr
	assert str(canonical) not in proc.stderr
	copied = root / "support" / "static-context" / "agents_canonical.md"
	assert copied.read_text() == canonical.read_text()
	run_entry = docker_runs(sandbox["docker_log"])[-1]
	support_mounts = [m for m in mounts_of(run_entry) if "dst=/support," in m or m.endswith("dst=/support")]
	assert support_mounts == [f"type=bind,src={root}/support,dst=/support,readonly"]
	assert not any("static-context" in m for m in mounts_of(run_entry))
	assert not (sandbox["repo"] / "agents_canonical.md").exists()
	for entry in read_docker_log(sandbox["docker_log"]):
		assert "CODEX_ISOLATED_STATIC_CONTEXT_FILES" not in entry["env"]
	assert "CODEX_ISOLATED_STATIC_CONTEXT_FILES" not in codex_records(sandbox)[-1]["env"]
	assert not any("CODEX_ISOLATED_STATIC_CONTEXT_FILES" in arg for arg in run_entry["argv"])

	# A later attempt on the same root without the variable keeps no stale copy.
	proc = run_helper(sandbox, "run", "--mode", "workspace", "--root", str(root), *CODEX_ARGS)
	assert proc.returncode == 0, proc.stderr
	assert not (root / "support" / "static-context").exists()
	assert "static_context" not in proc.stderr
	assert run_helper(sandbox, "cleanup", "--root", str(root)).returncode == 0


@pytest.mark.parametrize("case", ["symlink", "name", "duplicate", "missing", "directory"])
def test_static_context_file_rejections_fail_closed(sandbox, case):
	write_fake_codex(sandbox)
	canonical = _static_context_file(sandbox)
	if case == "symlink":
		link = canonical.parent / "link" / "agents_canonical.md"
		link.parent.mkdir()
		link.symlink_to(canonical)
		value = str(link)
	elif case == "name":
		value = str(_static_context_file(sandbox, name="secrets.md"))
	elif case == "duplicate":
		other = canonical.parent / "other"
		other.mkdir()
		(other / "agents_canonical.md").write_text("again\n")
		value = f"{canonical}\n{other / 'agents_canonical.md'}"
	elif case == "missing":
		value = str(canonical.parent / "agents.rendered.md")
	else:
		directory = canonical.parent / "dir" / "agents.rendered.md"
		directory.mkdir(parents=True)
		value = str(directory)
	proc = run_helper(sandbox, "run", "--mode", "read-only", *CODEX_ARGS,
		env_extra={"CODEX_ISOLATED_STATIC_CONTEXT_FILES": value})
	assert proc.returncode == 1
	assert "::error::CODEX_ISOLATION static context file rejected" in proc.stderr
	assert not docker_runs(sandbox["docker_log"])
	assert not codex_records(sandbox)


def test_static_context_marker_is_advertised():
	text = (REPO_ROOT / "scripts" / "codex_isolated_exec.sh").read_text()
	assert "# supports: CODEX_ISOLATED_STATIC_CONTEXT_FILES" in text.splitlines()


# --- opt-in solc in the sandbox image (SANDBOX_SOLC_VERSIONS) ------------------------

DEFAULT_IMAGE_ARGS = ["--build-arg", "CODEX_VERSION=v0.171.0"]


def _fake_uname(bin_dir, machine="x86_64"):
	"""Pin `uname -m` for the helper, so solc tests do not depend on the host architecture."""
	bin_dir.mkdir(parents=True, exist_ok=True)
	target = bin_dir / "uname"
	target.write_text(f"#!/bin/sh\nprintf '%s\\n' '{machine}'\n")
	target.chmod(0o755)
	return bin_dir


def _image_context(tmp_path, engine="codex", solc=None, name="ctx", machine="x86_64"):
	out = tmp_path / f"{name}-{engine}"
	out.mkdir()
	env = {k: v for k, v in os.environ.items() if k != "SANDBOX_SOLC_VERSIONS"}
	env["PYTHONDONTWRITEBYTECODE"] = "1"
	env["PATH"] = f"{_fake_uname(tmp_path / f'uname-{name}-{engine}', machine)}:{os.environ['PATH']}"
	if solc is not None:
		env["SANDBOX_SOLC_VERSIONS"] = solc
	proc = subprocess.run(
		["bash", str(REPO_ROOT / "scripts" / "codex_isolated_exec.sh"), "image-context", "--engine", engine, "--out", str(out)],
		capture_output=True, text=True, env=env, check=True,
	)
	return out, proc


def _image_ref(context, engine, extra_args=()):
	env = {k: v for k, v in os.environ.items() if k not in ("SANDBOX_SOLC_VERSIONS", "SANDBOX_IMAGE_REGISTRY")}
	return subprocess.run(
		["bash", str(REPO_ROOT / "scripts" / "sandbox_image.sh"), "ref", "--family", f"codex-isolated-{engine}",
			*DEFAULT_IMAGE_ARGS, *extra_args, str(context)],
		capture_output=True, text=True, env=env, check=True,
	).stdout.strip()


@pytest.mark.parametrize("engine", ["codex", "claude"])
def test_image_context_without_solc_versions_is_unchanged(tmp_path, engine):
	unset, proc = _image_context(tmp_path, engine, None, "unset")
	empty, _ = _image_context(tmp_path, engine, "", "empty")
	blank, _ = _image_context(tmp_path, engine, "  ", "blank")
	assert proc.stderr == ""
	for context in (unset, empty, blank):
		assert sorted(p.name for p in context.iterdir()) == ["Dockerfile"]
		assert (context / "Dockerfile").read_bytes() == (unset / "Dockerfile").read_bytes()
	assert "solc" not in (unset / "Dockerfile").read_text().lower()
	refs = {_image_ref(context, engine) for context in (unset, empty, blank)}
	assert len(refs) == 1


def test_image_context_with_solc_versions_adds_verified_install(tmp_path):
	default, _ = _image_context(tmp_path, "codex", None, "default")
	solc, proc = _image_context(tmp_path, "codex", "0.8.24, 0.8.20", "solc")
	assert "CODEX_ISOLATION solc_versions count=2" in proc.stderr
	base = (default / "Dockerfile").read_text()
	text = (solc / "Dockerfile").read_text()
	assert text.startswith(base) and text != base
	assert text[len(base):].splitlines() == [
		"ARG SANDBOX_SOLC_VERSIONS",
		"COPY solc_install.py /tmp/solc_install.py",
		'RUN python3 /tmp/solc_install.py "${SANDBOX_SOLC_VERSIONS}" && rm -f /tmp/solc_install.py',
	]
	installer = (solc / "solc_install.py").read_text()
	for needle in ("https://binaries.soliditylang.org/linux-amd64/list.json", "hashlib.sha256", "compare_digest", "checksum_mismatch"):
		assert needle in installer
	assert _image_ref(solc, "codex", ["--build-arg", "SANDBOX_SOLC_VERSIONS=0.8.24_0.8.20"]) != _image_ref(default, "codex")


@pytest.mark.parametrize("value, reason", [
	("0.8.24;curl x|sh", "format"),
	("$(id)", "format"),
	("../0.8.24", "format"),
	("0.8.1 0.8.2 0.8.3 0.8.4 0.8.5 0.8.6", "too_many"),
	("1.0.0", "format"),
	("0.8", "format"),
	("v0.8.24", "format"),
])
def test_invalid_solc_versions_warn_and_build_without_solc(tmp_path, value, reason):
	default, _ = _image_context(tmp_path, "codex", None, "default")
	context, proc = _image_context(tmp_path, "codex", value, "invalid")
	assert f"::warning::CODEX_ISOLATION solc_versions_invalid reason={reason}" in proc.stderr
	assert value not in proc.stderr
	assert sorted(p.name for p in context.iterdir()) == ["Dockerfile"]
	assert (context / "Dockerfile").read_bytes() == (default / "Dockerfile").read_bytes()


def test_solc_versions_are_deduplicated_and_capped_after_dedupe(tmp_path):
	context, proc = _image_context(tmp_path, "codex", "0.8.24,0.8.24 0.8.20\n0.8.1,0.8.2,0.8.3", "dedupe")
	assert "CODEX_ISOLATION solc_versions count=5" in proc.stderr
	assert (context / "solc_install.py").is_file()


def test_solc_build_arg_is_forwarded_only_when_opted_in(sandbox, claude_engine):
	write_fake_codex(sandbox)
	_fake_uname(sandbox["bin"])
	proc = run_helper(sandbox, "run", "--mode", "read-only", *CODEX_ARGS)
	assert proc.returncode == 0, proc.stderr
	(default_build,) = builds_of(sandbox)
	assert not any("SANDBOX_SOLC_VERSIONS" in arg for arg in default_build["argv"])
	sandbox["docker_log"].unlink()

	proc = run_helper(sandbox, "run", "--mode", "read-only", *CODEX_ARGS, env_extra={"SANDBOX_SOLC_VERSIONS": "0.8.24, 0.8.20"})
	assert proc.returncode == 0, proc.stderr
	(build,) = builds_of(sandbox)
	assert "SANDBOX_SOLC_VERSIONS=0.8.24_0.8.20" in build["argv"]
	assert [arg for arg in build["argv"] if arg.startswith("CODEX_VERSION=")] == [arg for arg in default_build["argv"] if arg.startswith("CODEX_VERSION=")]
	(run_entry,) = docker_runs(sandbox["docker_log"])
	for entry in read_docker_log(sandbox["docker_log"]):
		assert "SANDBOX_SOLC_VERSIONS" not in entry["env"]
	inner = run_entry["argv"][run_entry["argv"].index("-c") + 1]
	assert "if [ -d /opt/solc/hardhat-nodejs/compilers-v2/linux-amd64 ]; then" in inner
	sandbox["docker_log"].unlink()

	proc = run_helper(sandbox, *claude_engine["args"], *CLAUDE_ARGS, env_extra={"SANDBOX_SOLC_VERSIONS": "0.8.24"})
	assert proc.returncode == 0, proc.stderr
	assert any("SANDBOX_SOLC_VERSIONS=0.8.24" in entry["argv"] for entry in builds_of(sandbox))
	(run_entry,) = docker_runs(sandbox["docker_log"])
	inner = run_entry["argv"][run_entry["argv"].index("-c") + 1]
	assert "if [ -d /opt/solc/hardhat-nodejs/compilers-v2/linux-amd64 ]; then" in inner


FAKE_ELF = b"\x7fELF" + bytes([2, 1, 1, 0]) + bytes(8) + (2).to_bytes(2, "little") + (0x3E).to_bytes(2, "little") + b"solc-binary"


def _load_solc_installer(tmp_path, monkeypatch):
	context, _ = _image_context(tmp_path, "codex", "0.8.24", "installer")
	monkeypatch.setattr(sys, "dont_write_bytecode", True)
	spec = importlib.util.spec_from_file_location("solc_install_under_test", context / "solc_install.py")
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	hardhat = tmp_path / "opt" / "hardhat"
	bin_dir = tmp_path / "bin-solc"
	monkeypatch.setattr(module, "HARDHAT_DIR", str(hardhat))
	monkeypatch.setattr(module, "BIN_DIR", str(bin_dir))
	monkeypatch.setattr(module, "machine", lambda: "x86_64")
	return module, hardhat, bin_dir


def _listing(version="0.8.24", path=None, data=FAKE_ELF):
	path = path or f"solc-linux-amd64-v{version}+commit.e11b9ed9"
	return json.dumps({
		"builds": [{"path": path, "version": version, "sha256": "0x" + hashlib.sha256(data).hexdigest()}],
		"releases": {version: path},
	}).encode()


def test_solc_install_rejects_checksum_mismatch(tmp_path, monkeypatch, capsys):
	module, hardhat, bin_dir = _load_solc_installer(tmp_path, monkeypatch)
	listing = _listing()
	monkeypatch.setattr(module, "fetch", lambda url, limit: listing if url == module.LIST_URL else FAKE_ELF + b"tampered")
	assert module.main(["solc_install.py", "0.8.24"]) == 1
	assert "solc_install version=0.8.24 outcome=checksum_mismatch" in capsys.readouterr().err
	assert not hardhat.exists() and not bin_dir.exists()


def test_solc_install_writes_verified_binary_and_links(tmp_path, monkeypatch):
	module, hardhat, bin_dir = _load_solc_installer(tmp_path, monkeypatch)
	listing = _listing()
	fetched = []

	def fake_fetch(url, limit):
		fetched.append(url)
		return listing if url == module.LIST_URL else FAKE_ELF

	monkeypatch.setattr(module, "fetch", fake_fetch)
	assert module.main(["solc_install.py", "0.8.24"]) == 0
	binary = hardhat / "solc-linux-amd64-v0.8.24+commit.e11b9ed9"
	assert binary.read_bytes() == FAKE_ELF
	assert binary.stat().st_mode & 0o777 == 0o755
	assert (hardhat / "list.json").read_bytes() == listing
	assert os.readlink(bin_dir / "solc-0.8.24") == str(binary)
	assert os.readlink(bin_dir / "solc") == str(binary)
	assert fetched == [module.LIST_URL, module.BASE_URL + "solc-linux-amd64-v0.8.24+commit.e11b9ed9"]


def test_solc_install_fetch_sends_explicit_user_agent(tmp_path, monkeypatch):
	# binaries.soliditylang.org answers urllib's default User-Agent with a
	# Cloudflare 403 (error 1010), which failed every sandbox image build.
	module, _hardhat, _bin_dir = _load_solc_installer(tmp_path, monkeypatch)
	sent = []

	class FakeResponse:
		def __enter__(self):
			return self

		def __exit__(self, *exc):
			return False

		def geturl(self):
			return module.LIST_URL

		def read(self, limit):
			return b"{}"

	class FakeOpener:
		def open(self, request, timeout):
			sent.append(request)
			return FakeResponse()

	monkeypatch.setattr(module.urllib.request, "build_opener", lambda *handlers: FakeOpener())
	assert module.fetch(module.LIST_URL, module.LIST_LIMIT) == b"{}"
	assert len(sent) == 1
	assert sent[0].full_url == module.LIST_URL
	user_agent = sent[0].get_header("User-agent")
	assert user_agent == module.SOLC_INSTALL_USER_AGENT
	assert not user_agent.startswith("Python-urllib")


@pytest.mark.parametrize("case", ["traversal", "unknown", "bad_sha", "not_elf", "arch", "bad_arg"])
def test_solc_install_rejects_untrusted_listing_and_inputs(tmp_path, monkeypatch, case):
	module, hardhat, bin_dir = _load_solc_installer(tmp_path, monkeypatch)
	listing = _listing()
	binary = FAKE_ELF
	argv = ["solc_install.py", "0.8.24"]
	if case == "traversal":
		listing = json.dumps({"builds": [{"path": "../../bin/sh", "version": "0.8.24", "sha256": "0x" + "0" * 64}],
			"releases": {"0.8.24": "../../bin/sh"}}).encode()
	elif case == "unknown":
		argv = ["solc_install.py", "0.8.25"]
	elif case == "bad_sha":
		listing = listing.replace(b'"0x', b'"')
	elif case == "not_elf":
		binary = b"#!/bin/sh\necho pwned\n"
		listing = _listing(data=binary)
	elif case == "arch":
		monkeypatch.setattr(module, "machine", lambda: "aarch64")
	else:
		argv = ["solc_install.py", "0.8.24;id"]
	monkeypatch.setattr(module, "fetch", lambda url, limit: listing if url == module.LIST_URL else binary)
	assert module.main(argv) == 1
	assert not hardhat.exists() and not bin_dir.exists()


def test_solc_install_refuses_off_host_redirect(tmp_path, monkeypatch):
	module, _hardhat, _bin_dir = _load_solc_installer(tmp_path, monkeypatch)
	with pytest.raises(ValueError):
		module.AllowedHostRedirect().redirect_request(None, None, 302, "Found", {}, "https://evil.example/solc")
	with pytest.raises(ValueError):
		module.AllowedHostRedirect().redirect_request(None, None, 302, "Found", {}, "http://binaries.soliditylang.org/x")


@pytest.mark.parametrize("value", [",,,", " , ,"])
def test_separator_only_solc_versions_warn_and_build_without_solc(tmp_path, value):
	default, _ = _image_context(tmp_path, "codex", None, "default")
	context, proc = _image_context(tmp_path, "codex", value, "separators")
	assert "::warning::CODEX_ISOLATION solc_versions_invalid reason=format" in proc.stderr
	assert sorted(p.name for p in context.iterdir()) == ["Dockerfile"]
	assert (context / "Dockerfile").read_bytes() == (default / "Dockerfile").read_bytes()


def test_solc_install_reports_write_failure(tmp_path, monkeypatch, capsys):
	module, _hardhat, _bin_dir = _load_solc_installer(tmp_path, monkeypatch)
	listing = _listing()
	monkeypatch.setattr(module, "fetch", lambda url, limit: listing if url == module.LIST_URL else FAKE_ELF)

	def failing_write(target, data, mode):
		raise OSError("disk full")

	monkeypatch.setattr(module, "write_atomic", failing_write)
	assert module.main(["solc_install.py", "0.8.24"]) == 1
	err = capsys.readouterr().err
	assert "outcome=write_failed" in err and "outcome=fetch_failed" not in err
	assert "solc_install version=0.8.24 outcome=write_failed" in err


def test_non_x86_64_runner_warns_and_builds_without_solc(tmp_path):
	probe = _fake_uname(tmp_path / "uname-probe", "aarch64")
	seen = subprocess.run(["bash", "-c", "uname -m"], capture_output=True, text=True,
		env={**os.environ, "PATH": f"{probe}:{os.environ['PATH']}"}).stdout.strip()
	if seen != "aarch64":
		pytest.skip("fake binaries cannot execute from tmp_path here (noexec mount)")
	default, _ = _image_context(tmp_path, "codex", None, "default")
	context, proc = _image_context(tmp_path, "codex", "0.8.24", "arm", machine="aarch64")
	assert "::warning::CODEX_ISOLATION solc_versions_invalid reason=unsupported_arch" in proc.stderr
	assert sorted(p.name for p in context.iterdir()) == ["Dockerfile"]
	assert (context / "Dockerfile").read_bytes() == (default / "Dockerfile").read_bytes()


# --- solc install failure falls back to an image without solc (issue #10801) --------

SOLC_FAIL_DOCKER = r'''#!__PYTHON__
import json, os, sys
args = sys.argv[1:]
solc = any(arg.startswith("SANDBOX_SOLC_VERSIONS=") for arg in args)
if args[:1] == ["build"] and (solc or __FAIL_ALL__):
	with open(__LOG__, "a", encoding="utf-8") as handle:
		handle.write(json.dumps({"argv": args, "env": dict(os.environ)}) + "\n")
	if solc:
		# BuildKit-shaped: a step prefix, then enough output after the
		# installer line that `tail -n 30` alone would lose it.
		print("#8 0.41 CODEX_ISOLATION solc_install version=0.8.24 outcome=" + __OUTCOME__, file=sys.stderr)
	for number in range(40):
		print(f"#8 1.{number:02d} filler build output line {number}", file=sys.stderr)
	sys.exit(1)
os.execv(__REAL__, [__REAL__, *args])
'''

SOLC_FAIL_WARNING = "::warning::CODEX_ISOLATION solc_install_failed; building the sandbox image without solc"
SOLC_OUTCOME_LINE = "CODEX_ISOLATION solc_install version=0.8.24 outcome=fetch_failed"


def _install_solc_fail_docker(sandbox, tmp_path, fail_all=False, outcome="fetch_failed"):
	real = install_fake_docker(tmp_path / "realbin", sandbox["docker_log"])
	stub = (
		SOLC_FAIL_DOCKER.replace("__PYTHON__", sys.executable)
		.replace("__LOG__", repr(str(sandbox["docker_log"])))
		.replace("__REAL__", repr(str(real)))
		.replace("__FAIL_ALL__", repr(bool(fail_all)))
		.replace("__OUTCOME__", repr(outcome))
	)
	target = sandbox["bin"] / "docker"
	target.write_text(stub)
	target.chmod(0o755)
	_fake_uname(sandbox["bin"])


def _has_solc_arg(entry):
	return any(arg.startswith("SANDBOX_SOLC_VERSIONS=") for arg in entry["argv"])


def _label_of(entry):
	argv = entry["argv"]
	return argv[argv.index("--label") + 1] if "--label" in argv else None


@pytest.mark.parametrize("branch", ["plain_docker", "sandbox_image"])
def test_solc_install_failure_falls_back_to_image_without_solc(sandbox, tmp_path, branch):
	write_fake_codex(sandbox)
	_install_solc_fail_docker(sandbox, tmp_path)
	env = dict(RETRY_ENV)
	if branch == "sandbox_image":
		shutil.copy2(REPO_ROOT / "scripts" / "sandbox_image.sh", sandbox["scripts"] / "sandbox_image.sh")
		env["SANDBOX_IMAGE_REGISTRY"] = "off"
		# A plain no-solc run: its build label is the default context's input hash.
		proc = run_helper(sandbox, "run", "--mode", "read-only", *CODEX_ARGS, env_extra=env)
		assert proc.returncode == 0, proc.stderr
		(default_build,) = builds_of(sandbox)
		default_label = _label_of(default_build)
		assert default_label
		sandbox["docker_log"].unlink()
		sandbox["codex_log"].unlink()
	raw = "0.8.24, 0.8.20"
	proc = run_helper(sandbox, "run", "--mode", "read-only", *CODEX_ARGS, env_extra={**env, "SANDBOX_SOLC_VERSIONS": raw})
	assert proc.returncode == 0, proc.stderr
	builds = builds_of(sandbox)
	assert [_has_solc_arg(entry) for entry in builds] == [True, True, True, False]
	assert "attempt=3/3 outcome=fail" in proc.stderr
	lines = proc.stderr.splitlines()
	assert SOLC_OUTCOME_LINE in lines, proc.stderr
	# One extracted outcome line per failed opted-in attempt.
	assert lines.count(SOLC_OUTCOME_LINE) == 3, proc.stderr
	assert not any("#8 0.41" in line for line in lines)
	assert SOLC_FAIL_WARNING in lines
	assert lines.index(SOLC_FAIL_WARNING) > max(i for i, line in enumerate(lines) if line == SOLC_OUTCOME_LINE)
	assert raw not in proc.stderr and "0.8.24_0.8.20" not in proc.stderr
	assert "sandbox image build failed" not in proc.stderr
	assert proc.stdout.strip() == "FAKE_CODEX_OUTPUT"
	assert len(codex_records(sandbox)) == 1
	if branch == "sandbox_image":
		assert _label_of(builds[-1]) == default_label
		assert all(_label_of(entry) != default_label for entry in builds[:3])


@pytest.mark.parametrize("engine", ["codex", "claude"])
def test_solc_fallback_build_failure_still_fails_closed(sandbox, tmp_path, claude_engine, engine):
	write_fake_codex(sandbox)
	_install_solc_fail_docker(sandbox, tmp_path, fail_all=True)
	env = {"SANDBOX_SOLC_VERSIONS": "0.8.24"}
	if engine == "codex":
		proc = run_helper(sandbox, "run", "--mode", "read-only", *CODEX_ARGS, env_extra=env)
		assert proc.returncode == 1
		assert "sandbox image build failed" in proc.stderr
		assert codex_records(sandbox) == []
	else:
		proc = run_helper(sandbox, *claude_engine["args"], *CLAUDE_ARGS, env_extra=env)
		assert proc.returncode == 75, proc.stderr
		assert "CODEX_ISOLATION unavailable engine=claude reason=image_build_failed" in proc.stderr
		assert claude_records(claude_engine) == []
	builds = builds_of(sandbox)
	assert [_has_solc_arg(entry) for entry in builds] == [True, False]
	if engine == "claude":
		assert all("CLAUDE_CLI_VERSION=2.1.289" in entry["argv"] for entry in builds)
	assert SOLC_FAIL_WARNING in proc.stderr.splitlines()
	assert SOLC_OUTCOME_LINE in proc.stderr.splitlines()
	assert "image_build attempt=" not in proc.stderr
	assert not docker_runs(sandbox["docker_log"])


def test_image_build_failure_without_solc_has_no_fallback(sandbox):
	write_fake_codex(sandbox)
	_fake_uname(sandbox["bin"])
	install_fake_docker(sandbox["bin"], sandbox["docker_log"], {"FAKE_DOCKER_BUILD_FAIL": "1"})
	proc = run_helper(sandbox, "run", "--mode", "read-only", *CODEX_ARGS)
	assert proc.returncode == 1
	assert len(builds_of(sandbox)) == 1
	assert "solc_install_failed" not in proc.stderr
	assert "solc_install" not in proc.stderr
	assert "sandbox image build failed" in proc.stderr
	assert codex_records(sandbox) == []


def test_solc_outcome_token_with_digits_is_extracted_whole(sandbox, tmp_path):
	write_fake_codex(sandbox)
	_install_solc_fail_docker(sandbox, tmp_path, outcome="not_amd64_elf")
	proc = run_helper(sandbox, "run", "--mode", "read-only", *CODEX_ARGS, env_extra={"SANDBOX_SOLC_VERSIONS": "0.8.24"})
	assert proc.returncode == 0, proc.stderr
	lines = proc.stderr.splitlines()
	assert "CODEX_ISOLATION solc_install version=0.8.24 outcome=not_amd64_elf" in lines, proc.stderr
	assert "CODEX_ISOLATION solc_install version=0.8.24 outcome=not_amd" not in lines
	assert SOLC_FAIL_WARNING in lines


def test_solc_outcome_inside_tail_window_is_logged_once_per_attempt(sandbox, tmp_path):
	write_fake_codex(sandbox)
	_install_solc_fail_docker(sandbox, tmp_path)
	# No filler after the installer line: it sits inside the `tail -n 30` window.
	target = sandbox["bin"] / "docker"
	target.write_text(target.read_text().replace("range(40)", "range(0)"))
	proc = run_helper(sandbox, "run", "--mode", "read-only", *CODEX_ARGS, env_extra={**RETRY_ENV, "SANDBOX_SOLC_VERSIONS": "0.8.24"})
	assert proc.returncode == 0, proc.stderr
	lines = proc.stderr.splitlines()
	assert lines.count(SOLC_OUTCOME_LINE) == 3, proc.stderr
	assert sum("solc_install version=" in line for line in lines) == 3, proc.stderr
	assert not any("#8 0.41" in line for line in lines)
	assert SOLC_FAIL_WARNING in lines


# ---- Post-agent lockfile regeneration (issue #10862) ----

ORIGINAL_LOCK = '{"name":"test","lockfileVersion":3,"packages":{}}\n'


def _lockfile_project(sandbox, fake_env=None):
	(sandbox["repo"] / "package.json").write_text('{"name":"test","dependencies":{"ws":"^8.0.0"}}\n')
	(sandbox["repo"] / "package-lock.json").write_text(ORIGINAL_LOCK)
	(sandbox["repo"] / ".npmrc").write_text("//registry.npmjs.org/:_authToken=npm_secret\n")
	install_fake_docker(sandbox["bin"], sandbox["docker_log"], {"FAKE_DEPS_CREATE_NODE_MODULES": "1", **(fake_env or {})})


def _grant(sandbox, *entries):
	grant = sandbox["runner_temp"] / "grant.txt"
	grant.write_text("".join(f"{entry}\n" for entry in entries))
	return str(grant)


def _lockfile_runs(sandbox):
	return [entry for entry in docker_runs(sandbox["docker_log"])
		if entry["argv"][entry["argv"].index("--name") + 1].startswith("codex-isolated-lockfile")]


def _regen_lines(root):
	log = Path(root) / "lockfile-regen.log"
	return log.read_text().splitlines() if log.exists() else []


def _prepare_and_bump(sandbox, deps=True, env_extra=None):
	prep_args = ["prepare", "--deps"] if deps else ["prepare"]
	prep = run_helper(sandbox, *prep_args)
	assert prep.returncode == 0, prep.stderr
	root = prep.stdout.strip()
	write_fake_codex(sandbox, action="bump_manifest")
	result = run_helper(sandbox, "run", "--mode", "workspace", "--root", root, *CODEX_ARGS, env_extra=env_extra)
	return root, result


def test_lockfile_regen_replaces_a_granted_lockfile_without_source_or_scripts(sandbox):
	_lockfile_project(sandbox, {"FAKE_LOCKFILE_REGEN_WRITE": "1"})
	root, result = _prepare_and_bump(sandbox, env_extra={"CODEX_LOCKFILE_REGEN_GRANT_FILE": _grant(sandbox, "package.json", "package-lock.json")})
	try:
		assert result.returncode == 0, result.stderr
		(lock_run,) = _lockfile_runs(sandbox)
		argv = lock_run["argv"]
		assert argv[argv.index("--network") + 1] == "none"
		mounts = mounts_of(lock_run)
		assert len(mounts) == 3
		assert any(m == f"type=bind,src={root}/lock-stage,dst=/codex-lock" for m in mounts)
		# Only the registry socket: never the socket directory with provider.sock.
		assert any(m == f"type=bind,src={root}/socket/registry.sock,dst=/socket/registry.sock" for m in mounts)
		assert not any(m.endswith("dst=/socket") or "provider.sock" in m for m in mounts)
		assert any(m.endswith("dst=/support/dependency_registry_proxy.py,readonly") for m in mounts)
		assert not any(f"src={root}/work" in m or "/opt/codex-venv" in m for m in mounts)
		assert "npm_config_ignore_scripts=true" in argv
		inner = argv[-1]
		for command in ("npm install --package-lock-only", "npm ci", "install --lockfile-only", "install --frozen-lockfile", "yarn install"):
			line = next(line for line in inner.splitlines() if command in line)
			assert "--ignore-scripts" in line, line
		assert "npm_secret" not in json.dumps(lock_run)
		assert_no_secret_env(lock_run["env"])
		lock = json.loads((sandbox["repo"] / "package-lock.json").read_text())
		assert lock["packages"]["node_modules/ws"]["integrity"].startswith("sha512-")
		assert "overrides" in (sandbox["repo"] / "package.json").read_text()
		assert not (sandbox["repo"] / "node_modules").exists()
		assert (Path(root) / "work" / "node_modules" / "marker").read_text() == "regenerated 0\n"
		assert "node_modules" in json.loads((Path(root) / "manifest.json").read_text())["prep_roots"]
		assert _regen_lines(root) == ["CODEX_ISOLATION lockfile_regen project=. outcome=ok reason=resolved refresh=ok"]
		assert "lockfile_regen" not in result.stderr
		assert not (Path(root) / "lock-stage").exists()
	finally:
		assert run_helper(sandbox, "cleanup", "--root", root).returncode == 0


def test_lockfile_regen_pnpm_and_yarn_start_npx_outside_the_project(sandbox):
	# Issue #12234: npx is npm and reads package.json in its working folder,
	# so npm `overrides` stopped pnpm with EOVERRIDE before it started.
	_lockfile_project(sandbox, {"FAKE_LOCKFILE_REGEN_WRITE": "1"})
	root, result = _prepare_and_bump(sandbox, env_extra={"CODEX_LOCKFILE_REGEN_GRANT_FILE": _grant(sandbox, "package.json", "package-lock.json")})
	try:
		assert result.returncode == 0, result.stderr
		inner = _lockfile_runs(sandbox)[0]["argv"][-1]
		lines = inner.splitlines()
		assert "mktemp -d /tmp/codex-npx-cwd." in inner
		pnpm_lines = [line for line in lines if 'npx --yes "${pnpm_spec}" install' in line]
		assert len(pnpm_lines) == 2, pnpm_lines
		for line in pnpm_lines:
			assert line.strip().startswith('(cd "${npx_cwd:?}" && npx --yes "${pnpm_spec}" install'), line
			assert '--dir "${project_dir}"' in line, line
		(yarn_line,) = [line for line in lines if "npx --yes yarn install" in line]
		assert yarn_line.strip().startswith('(cd "${npx_cwd:?}" && npx --yes yarn install'), yarn_line
		assert '--cwd "${project_dir}"' in yarn_line, yarn_line
		assert not any('cd "${project_dir}" && npx' in line for line in lines)
		assert any('cd "${project_dir}" && npm install --package-lock-only' in line for line in lines)
		assert any('cd "${project_dir}" && npm ci' in line for line in lines)
	finally:
		assert run_helper(sandbox, "cleanup", "--root", root).returncode == 0


def test_dependency_phase_pnpm_and_yarn_start_npx_outside_the_project(sandbox):
	(sandbox["repo"] / "package.json").write_text('{"name":"test"}\n')
	(sandbox["repo"] / "package-lock.json").write_text("{}\n")
	prep = run_helper(sandbox, "prepare", "--deps")
	assert prep.returncode == 0, prep.stderr
	root = prep.stdout.strip()
	try:
		(deps_run,) = [entry for entry in docker_runs(sandbox["docker_log"])
			if entry["argv"][entry["argv"].index("--name") + 1].startswith("codex-isolated-deps")
			and ".codex-deps/node" in entry["argv"][-1]]
		inner = deps_run["argv"][-1]
		lines = inner.splitlines()
		assert "mktemp -d /tmp/codex-npx-cwd." in inner
		npx_lines = [line for line in lines if "npx --yes" in line]
		assert len(npx_lines) == 4, npx_lines
		for line in npx_lines:
			assert '(cd "${npx_cwd:?}" && npx --yes' in line, line
		for flag in ("--dir /codex-deps ", "--cwd /codex-deps ", '--dir "/codex-deps/${nested_dir}"', '--cwd "/codex-deps/${nested_dir}"'):
			assert sum(flag in line for line in npx_lines) == 1, flag
		assert not any('cd "${nested_dir}" && npx' in line for line in lines)
	finally:
		assert run_helper(sandbox, "cleanup", "--root", root).returncode == 0


def test_lockfile_regen_never_stages_npmrc_or_source(sandbox, tmp_path):
	stage_list = tmp_path / "stage-list.json"
	# The fake resolver records every file it was given and writes nothing.
	_lockfile_project(sandbox, {"FAKE_LOCKFILE_REGEN_LIST": str(stage_list)})
	(sandbox["repo"] / ".yarnrc.yml").write_text("yarnPath: ./evil.cjs\n")
	root, result = _prepare_and_bump(sandbox, env_extra={"CODEX_LOCKFILE_REGEN_GRANT_FILE": _grant(sandbox, "package-lock.json")})
	try:
		assert result.returncode == 0, result.stderr
		(lock_run,) = _lockfile_runs(sandbox)
		assert "src/app.py" not in json.dumps(lock_run)
		# The resolver wrote nothing: the agent's lockfile stays and the phase reports it.
		assert (sandbox["repo"] / "package-lock.json").read_text() == ORIGINAL_LOCK
		assert _regen_lines(root) == ["CODEX_ISOLATION lockfile_regen project=. outcome=failed reason=resolve_failed refresh=none"]
		assert json.loads(stage_list.read_text()) == [
			".codex-lock/0/mode", ".codex-lock/0/package-lock.json", ".codex-lock/0/package.json"]
	finally:
		assert run_helper(sandbox, "cleanup", "--root", root).returncode == 0


def test_lockfile_regen_stages_only_the_file_folder_manifest(sandbox, tmp_path):
	# Issue #12515: an in-project `file:` folder of an npm project contributes
	# only its package.json, never its source or .npmrc.
	stage_list = tmp_path / "stage-list.json"
	_lockfile_project(sandbox, {"FAKE_LOCKFILE_REGEN_LIST": str(stage_list)})
	folder = sandbox["repo"] / "packages" / "p"
	folder.mkdir(parents=True)
	(folder / "package.json").write_text('{"name":"p","version":"1.0.0"}\n')
	(folder / "index.js").write_text("module.exports = 1;\n")
	(folder / ".npmrc").write_text("//registry.npmjs.org/:_authToken=npm_secret\n")
	prep = run_helper(sandbox, "prepare", "--deps")
	assert prep.returncode == 0, prep.stderr
	root = prep.stdout.strip()
	try:
		write_fake_codex(sandbox, action="bump_manifest_file_folder")
		result = run_helper(sandbox, "run", "--mode", "workspace", "--root", root, *CODEX_ARGS,
			env_extra={"CODEX_LOCKFILE_REGEN_GRANT_FILE": _grant(sandbox, "package.json", "package-lock.json")})
		assert result.returncode == 0, result.stderr
		(lock_run,) = _lockfile_runs(sandbox)
		assert "npm_secret" not in json.dumps(lock_run)
		assert json.loads(stage_list.read_text()) == [
			".codex-lock/0/mode", ".codex-lock/0/package-lock.json", ".codex-lock/0/package.json",
			".codex-lock/0/packages/p/package.json"]
		lines = _regen_lines(root)
		assert lines == ["CODEX_ISOLATION lockfile_regen project=. outcome=failed reason=resolve_failed refresh=none"]
		assert not any("file_dependency" in line for line in lines)
		assert (sandbox["repo"] / "package-lock.json").read_text() == ORIGINAL_LOCK
	finally:
		assert run_helper(sandbox, "cleanup", "--root", root).returncode == 0


def test_lockfile_regen_without_grant_fails_on_dependency_change(sandbox):
	# Issue #12220: an ungranted dependency change is a failure naming the
	# lockfile (the implement step then stops with BLOCKED), never a silent
	# skip that commits a stale lockfile. The resolver still never runs.
	_lockfile_project(sandbox, {"FAKE_LOCKFILE_REGEN_WRITE": "1"})
	root, result = _prepare_and_bump(sandbox)
	try:
		assert result.returncode == 0, result.stderr
		assert _lockfile_runs(sandbox) == []
		assert _regen_lines(root) == [
			"CODEX_ISOLATION lockfile_regen project=. outcome=failed reason=no_grant refresh=none lock=package-lock.json"]
		assert (Path(root) / "lockfile-regen-failed-projects.txt").read_text() == ".\n"
		assert (sandbox["repo"] / "package-lock.json").read_text() == ORIGINAL_LOCK
	finally:
		assert run_helper(sandbox, "cleanup", "--root", root).returncode == 0


def test_lockfile_regen_lockfile_outside_the_grant_is_never_regenerated(sandbox):
	_lockfile_project(sandbox, {"FAKE_LOCKFILE_REGEN_WRITE": "1"})
	root, result = _prepare_and_bump(sandbox, env_extra={"CODEX_LOCKFILE_REGEN_GRANT_FILE": _grant(sandbox, "package.json", "src/**")})
	try:
		assert result.returncode == 0, result.stderr
		assert _lockfile_runs(sandbox) == []
		assert _regen_lines(root) == [
			"CODEX_ISOLATION lockfile_regen project=. outcome=failed reason=not_in_grant refresh=none lock=package-lock.json"]
		assert (sandbox["repo"] / "package-lock.json").read_text() == ORIGINAL_LOCK
	finally:
		assert run_helper(sandbox, "cleanup", "--root", root).returncode == 0


def test_lockfile_regen_switch_off_restores_todays_behaviour(sandbox):
	_lockfile_project(sandbox, {"FAKE_LOCKFILE_REGEN_WRITE": "1"})
	root, result = _prepare_and_bump(sandbox, env_extra={
		"CODEX_LOCKFILE_REGEN_GRANT_FILE": _grant(sandbox, "package-lock.json"), "CODEX_LOCKFILE_REGEN_ENABLED": "false"})
	try:
		assert result.returncode == 0, result.stderr
		assert _lockfile_runs(sandbox) == []
		assert _regen_lines(root) == []
		assert "overrides" in (sandbox["repo"] / "package.json").read_text()
	finally:
		assert run_helper(sandbox, "cleanup", "--root", root).returncode == 0


def test_lockfile_regen_needs_a_root_prepared_with_deps(sandbox):
	_lockfile_project(sandbox, {"FAKE_LOCKFILE_REGEN_WRITE": "1"})
	root, result = _prepare_and_bump(sandbox, deps=False, env_extra={"CODEX_LOCKFILE_REGEN_GRANT_FILE": _grant(sandbox, "package-lock.json")})
	try:
		assert result.returncode == 0, result.stderr
		assert _lockfile_runs(sandbox) == []
		assert _regen_lines(root) == []
	finally:
		assert run_helper(sandbox, "cleanup", "--root", root).returncode == 0


def test_lockfile_regen_does_not_run_on_an_ephemeral_root(sandbox):
	_lockfile_project(sandbox, {"FAKE_LOCKFILE_REGEN_WRITE": "1"})
	write_fake_codex(sandbox, action="bump_manifest")
	result = run_helper(sandbox, "run", "--mode", "workspace", *CODEX_ARGS,
		env_extra={"CODEX_LOCKFILE_REGEN_GRANT_FILE": _grant(sandbox, "package-lock.json")})
	assert result.returncode == 0, result.stderr
	assert _lockfile_runs(sandbox) == []
	assert (sandbox["repo"] / "package-lock.json").read_text() == ORIGINAL_LOCK


def test_lockfile_regen_resolve_failure_keeps_the_lockfile_and_names_the_code(sandbox):
	_lockfile_project(sandbox, {"FAKE_LOCKFILE_REGEN_FAIL": "1"})
	root, result = _prepare_and_bump(sandbox, env_extra={"CODEX_LOCKFILE_REGEN_GRANT_FILE": _grant(sandbox, "package-lock.json")})
	try:
		assert result.returncode == 0, result.stderr
		assert len(_lockfile_runs(sandbox)) == 1
		assert _regen_lines(root) == ["CODEX_ISOLATION lockfile_regen project=. outcome=failed reason=resolve_failed refresh=none code=E404"]
		assert (sandbox["repo"] / "package-lock.json").read_text() == ORIGINAL_LOCK
		assert "overrides" in (sandbox["repo"] / "package.json").read_text()
		assert "lockfile_regen" not in result.stderr
	finally:
		assert run_helper(sandbox, "cleanup", "--root", root).returncode == 0


def test_lockfile_regen_rejects_a_lockfile_without_integrity(sandbox):
	_lockfile_project(sandbox, {"FAKE_LOCKFILE_REGEN_WRITE": "1", "FAKE_LOCKFILE_REGEN_NO_INTEGRITY": "1"})
	root, result = _prepare_and_bump(sandbox, env_extra={"CODEX_LOCKFILE_REGEN_GRANT_FILE": _grant(sandbox, "package-lock.json")})
	try:
		assert result.returncode == 0, result.stderr
		assert _regen_lines(root) == ["CODEX_ISOLATION lockfile_regen project=. outcome=failed reason=integrity_missing refresh=none"]
		assert (sandbox["repo"] / "package-lock.json").read_text() == ORIGINAL_LOCK
	finally:
		assert run_helper(sandbox, "cleanup", "--root", root).returncode == 0
