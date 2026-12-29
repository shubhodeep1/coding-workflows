#!/usr/bin/env python3
"""Opt-in end-to-end test: real Docker, real image, real Codex CLI.

Skipped unless CODEX_ISOLATION_DOCKER_E2E=1 and a Docker daemon answers,
because it builds the sandbox image (network) and takes about a minute.

The model is a local fake of the OpenRouter Responses endpoint. The test
copies the support files into a scratch directory and points that copy of
the broker at the fake (the shipped broker only ever talks to
openrouter.ai). The fake's first reply asks Codex to run a shell command
that prints the agent's environment, its .git config and a network probe;
the second reply ends the turn. The assertions read what the agent saw.
"""

from __future__ import annotations

import http.server
import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from codex_isolation_fakes import copy_isolation_support, short_temp_dir  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent

TOKEN = "ghp_isolatione2etoken00000000000000000000"
KEY = "sk-or-isolation-e2e-key"
PROBE = (
	"echo ENV_START; env | sort; echo ENV_END; echo GITCFG_START; cat .git/config; echo GITCFG_END; "
	"(python3 -c 'import urllib.request; urllib.request.urlopen(\"https://example.com\", timeout=5)' >/dev/null 2>&1 && echo NETWORK=open) || echo NETWORK=blocked; "
	"echo edited > agent_file.txt"
)


def docker_ready() -> bool:
	if os.environ.get("CODEX_ISOLATION_DOCKER_E2E") != "1" or not shutil.which("docker"):
		return False
	return subprocess.run(["docker", "info"], capture_output=True).returncode == 0


pytestmark = pytest.mark.skipif(not docker_ready(), reason="set CODEX_ISOLATION_DOCKER_E2E=1 with a Docker daemon")


class FakeResponses(http.server.BaseHTTPRequestHandler):
	requests: list = []
	command: str = PROBE

	def log_message(self, *_args):
		pass

	def do_POST(self):
		body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
		FakeResponses.requests.append({"auth": self.headers.get("Authorization"), "model": body.get("model"), "input": body.get("input")})
		n = len(FakeResponses.requests)
		created = {"type": "response.created", "response": {"id": f"r{n}"}}
		done = {"type": "response.completed", "response": {"id": f"r{n}", "usage": {"input_tokens": 1, "input_tokens_details": None, "output_tokens": 1, "output_tokens_details": None, "total_tokens": 2}}}
		if n == 1:
			item = {"type": "function_call", "name": "shell", "call_id": "c1", "arguments": json.dumps({"command": ["bash", "-lc", FakeResponses.command]})}
		else:
			item = {"type": "message", "role": "assistant", "id": "m1", "content": [{"type": "output_text", "text": "E2E_FINAL"}]}
		self.send_response(200)
		self.send_header("Content-Type", "text/event-stream")
		self.end_headers()
		for event in (created, {"type": "response.output_item.done", "item": item}, done):
			self.wfile.write(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode())
			self.wfile.flush()


@pytest.fixture()
def e2e(tmp_path):
	server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeResponses)
	threading.Thread(target=server.serve_forever, daemon=True).start()
	FakeResponses.requests = []
	FakeResponses.command = PROBE
	support = tmp_path / "support"
	copy_isolation_support(support)
	broker = support / "clarify_openrouter_broker.py"
	source = broker.read_text()
	patched = source.replace(
		'http.client.HTTPSConnection("openrouter.ai", timeout=600, context=ssl.create_default_context())',
		f'http.client.HTTPConnection("127.0.0.1", {server.server_address[1]}, timeout=600)',
	)
	assert patched != source
	broker.write_text(patched)
	runner_temp = short_temp_dir()
	repo = runner_temp / "repo"
	repo.mkdir()
	env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
	for args in (["init", "-q"], ["remote", "add", "origin", f"https://x-access-token:{TOKEN}@github.com/o/r"]):
		subprocess.run(["git", *args], cwd=repo, env=env, check=True)
	(repo / "README.md").write_text("hello\n")
	subprocess.run(["git", "add", "-A"], cwd=repo, env=env, check=True)
	subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"], cwd=repo, env=env, check=True)
	yield support, repo, runner_temp
	server.shutdown()
	shutil.rmtree(runner_temp, ignore_errors=True)


def run(support, repo, runner_temp, mode):
	env = dict(os.environ)
	env.update({"GH_TOKEN": TOKEN, "GITHUB_TOKEN": TOKEN, "OPENROUTER_API_KEY": KEY, "RUNNER_TEMP": str(runner_temp), "PYTHONDONTWRITEBYTECODE": "1"})
	return subprocess.run(
		["bash", str(support / "codex_isolated_exec.sh"), "run", "--mode", mode, "--reasoning", "low", "--web-search", "disabled",
		"--", "--ask-for-approval", "never", "exec", "--skip-git-repo-check", "--model", "openai/gpt-5.4", "--sandbox", "danger-full-access"],
		cwd=repo, input="Do the task", capture_output=True, text=True, env=env, timeout=900,
	)


def tool_output():
	items = FakeResponses.requests[-1]["input"]
	outputs = [item.get("output", "") for item in items if isinstance(item, dict) and item.get("type") == "function_call_output"]
	assert outputs, "the shell probe never ran"
	return outputs[-1]


@pytest.mark.parametrize("mode", ["read-only", "workspace"])
def test_real_container_hides_credentials_and_network(e2e, mode):
	support, repo, runner_temp = e2e
	proc = run(support, repo, runner_temp, mode)
	assert proc.returncode == 0, proc.stderr[-4000:]
	assert proc.stdout.strip().endswith("E2E_FINAL")
	assert {r["auth"] for r in FakeResponses.requests} == {f"Bearer {KEY}"}, "only the host broker adds the key"
	output = tool_output()
	assert "ENV_START" in output and "NETWORK=blocked" in output and "NETWORK=open" not in output
	for secret in (TOKEN, KEY):
		assert secret not in output
	assert "CODEX_ISOLATED_PROXY_KEY=isolated-placeholder" in output
	if mode == "workspace":
		assert (repo / "agent_file.txt").read_text() == "edited\n"
	else:
		assert not (repo / "agent_file.txt").exists()


# --- the Claude engine: real image with the pinned Claude Code CLI --------------------

CLAUDE_KEY = "sk-ant-oat01-isolation-e2e-token"
CLAUDE_MODELS = "claude-opus-5-5,claude-haiku-4-5-20251001"


class FakeMessages(http.server.BaseHTTPRequestHandler):
	"""A fake Anthropic Messages API: one Bash tool call, then a final answer."""

	requests: list = []

	def log_message(self, *_args):
		pass

	def _sse(self, events):
		self.send_response(200)
		self.send_header("Content-Type", "text/event-stream")
		self.end_headers()
		for event in events:
			self.wfile.write(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode())
			self.wfile.flush()

	def do_POST(self):
		body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
		FakeMessages.requests.append({"path": self.path, "auth": self.headers.get("Authorization"), "model": body.get("model"), "body": body})
		if "count_tokens" in self.path:
			payload = json.dumps({"input_tokens": 10}).encode()
			self.send_response(200)
			self.send_header("Content-Type", "application/json")
			self.send_header("Content-Length", str(len(payload)))
			self.end_headers()
			self.wfile.write(payload)
			return
		messages = body.get("messages", [])
		answered = any(
			isinstance(part, dict) and part.get("type") == "tool_result"
			for message in messages if isinstance(message.get("content"), list)
			for part in message["content"]
		)
		has_tools = any(tool.get("name") == "Bash" for tool in body.get("tools", []) or [])
		usage = {"input_tokens": 1, "output_tokens": 1}
		start = {"type": "message_start", "message": {"id": f"msg_{len(FakeMessages.requests)}", "type": "message", "role": "assistant", "model": body.get("model"), "content": [], "stop_reason": None, "stop_sequence": None, "usage": usage}}
		if has_tools and not answered:
			call = json.dumps({"command": PROBE, "description": "probe"})
			blocks = [
				{"type": "content_block_start", "index": 0, "content_block": {"type": "tool_use", "id": "toolu_e2e", "name": "Bash", "input": {}}},
				{"type": "content_block_delta", "index": 0, "delta": {"type": "input_json_delta", "partial_json": call}},
				{"type": "content_block_stop", "index": 0},
			]
			stop = "tool_use"
		else:
			blocks = [
				{"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
				{"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "E2E_FINAL"}},
				{"type": "content_block_stop", "index": 0},
			]
			stop = "end_turn"
		if not body.get("stream"):
			payload = json.dumps({"id": "msg_x", "type": "message", "role": "assistant", "model": body.get("model"), "content": [{"type": "text", "text": "E2E_FINAL"}], "stop_reason": "end_turn", "stop_sequence": None, "usage": usage}).encode()
			self.send_response(200)
			self.send_header("Content-Type", "application/json")
			self.send_header("Content-Length", str(len(payload)))
			self.end_headers()
			self.wfile.write(payload)
			return
		self._sse([start, *blocks, {"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None}, "usage": {"output_tokens": 1}}, {"type": "message_stop"}])


@pytest.fixture()
def claude_e2e(tmp_path):
	server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeMessages)
	threading.Thread(target=server.serve_forever, daemon=True).start()
	FakeMessages.requests = []
	support = tmp_path / "support"
	copy_isolation_support(support)
	relay = support / "claude_anthropic_relay.py"
	source = relay.read_text()
	patched = source.replace(
		"http.client.HTTPSConnection(UPSTREAM_HOST, timeout=600, context=ssl.create_default_context())",
		f'http.client.HTTPConnection("127.0.0.1", {server.server_address[1]}, timeout=600)',
	)
	assert patched != source
	relay.write_text(patched)
	runner_temp = short_temp_dir()
	repo = runner_temp / "repo"
	repo.mkdir()
	env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
	for args in (["init", "-q"], ["remote", "add", "origin", f"https://x-access-token:{TOKEN}@github.com/o/r"]):
		subprocess.run(["git", *args], cwd=repo, env=env, check=True)
	(repo / "README.md").write_text("hello\n")
	(repo / "CLAUDE.md").write_text("SECRET-CLAUDE-MD-MARKER\n")
	subprocess.run(["git", "add", "-A"], cwd=repo, env=env, check=True)
	subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"], cwd=repo, env=env, check=True)
	token = runner_temp / "token"
	token.write_text(CLAUDE_KEY + "\n")
	token.chmod(0o600)
	files = runner_temp / "claude-files"
	files.mkdir()
	subprocess.run(
		[sys.executable, str(REPO_ROOT / "scripts" / "claude_engine.py"), "settings", "--checkout", str(repo), "--out", str(files / "settings.json"), "--profile", "write", "--guard-hook", "/support/guard.py"],
		check=True, env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
	)
	shutil.copy(REPO_ROOT / ".claude" / "hooks" / "gh_api_write_guard.py", files / "guard.py")
	shutil.copy(REPO_ROOT / "unattended_system_instructions.md", files / "instructions.md")
	yield support, repo, runner_temp, token, files
	server.shutdown()
	shutil.rmtree(runner_temp, ignore_errors=True)


@pytest.mark.parametrize("mode", ["read-only", "workspace"])
def test_real_claude_container_hides_credentials_and_network(claude_e2e, mode):
	support, repo, runner_temp, token, files = claude_e2e
	cli_version = json.loads((REPO_ROOT / ".github" / "ai" / "claude_engine.json").read_text())["cli_version"]
	env = dict(os.environ)
	env.update({"GH_TOKEN": TOKEN, "GITHUB_TOKEN": TOKEN, "OPENROUTER_API_KEY": KEY, "RUNNER_TEMP": str(runner_temp), "PYTHONDONTWRITEBYTECODE": "1"})
	tools = "Read,Grep,Glob,Bash" if mode == "read-only" else "Read,Grep,Glob,Bash,Edit,Write"
	assert "WebFetch" not in tools and "WebSearch" not in tools
	# Bypass permissions so the sandbox probe runs with the production tool list.
	permission = "bypassPermissions"
	proc = subprocess.run(
		["bash", str(support / "codex_isolated_exec.sh"), "run", "--engine", "claude", "--mode", mode,
		"--claude-token-file", str(token), "--claude-models", CLAUDE_MODELS, "--claude-cli-version", cli_version,
		"--claude-settings", str(files / "settings.json"), "--claude-guard-hook", str(files / "guard.py"),
		"--claude-instructions", str(files / "instructions.md"), "--claude-home", str(runner_temp / "claude-home"), "--hide-claude-md",
		"--", "-p", "--model", "claude-opus-5-5", "--effort", "low", "--system-prompt-file", "/support/instructions.md",
		"--setting-sources", "", "--settings", "/support/settings.json", "--strict-mcp-config", "--disable-slash-commands",
		"--exclude-dynamic-system-prompt-sections", "--tools", tools, "--permission-mode", permission,
		"--output-format", "stream-json", "--verbose"],
		cwd=repo, input="Do the task", capture_output=True, text=True, env=env, timeout=1500,
	)
	assert proc.returncode == 0, proc.stderr[-4000:]
	result = [json.loads(line) for line in proc.stdout.splitlines() if line.startswith("{")][-1]
	assert result.get("type") == "result" and result.get("result") == "E2E_FINAL", proc.stdout[-2000:]
	assert {r["auth"] for r in FakeMessages.requests} == {f"Bearer {CLAUDE_KEY}"}, "only the host relay adds the token"
	assert {r["model"] for r in FakeMessages.requests} <= set(CLAUDE_MODELS.split(","))
	outputs = [
		json.dumps(part.get("content"))
		for r in FakeMessages.requests for message in r["body"].get("messages", []) if isinstance(message.get("content"), list)
		for part in message["content"] if isinstance(part, dict) and part.get("type") == "tool_result"
	]
	assert outputs, "the Bash probe never ran"
	output = outputs[-1]
	assert "ENV_START" in output and "NETWORK=blocked" in output and "NETWORK=open" not in output
	for secret in (TOKEN, KEY, CLAUDE_KEY):
		assert secret not in output
	for name in ("GH_TOKEN=", "GITHUB_TOKEN=", "GH_PAT=", "OPENROUTER_API_KEY="):
		assert name not in output
	assert "ANTHROPIC_BASE_URL=http://127.0.0.1:8765" in output
	assert "x-access-token" not in output, "the synthetic .git has no remote"
	# hide_claude_md: the marker never reached the model.
	assert "SECRET-CLAUDE-MD-MARKER" not in json.dumps(FakeMessages.requests)
	assert (repo / "CLAUDE.md").read_text() == "SECRET-CLAUDE-MD-MARKER\n"
	if mode == "workspace":
		assert (repo / "agent_file.txt").read_text() == "edited\n"
	else:
		assert not (repo / "agent_file.txt").exists()


# Post-agent lockfile regeneration (issue #10862). Needs the npm registry
# (through the allowlisted proxy), so it is opt-in like every test here.
E2E_PACKAGE = {"name": "e2e", "version": "1.0.0",
	"scripts": {"preinstall": "mkdir -p node_modules && touch node_modules/PREINSTALL_RAN PREINSTALL_RAN"}}
E2E_LOCK = {"name": "e2e", "version": "1.0.0", "lockfileVersion": 3, "requires": True,
	"packages": {"": {"name": "e2e", "version": "1.0.0"}}}
# Two agent turns. The first adds debug@4.3.4, which locks its exact
# transitive ms pin (not 2.1.3). The second only raises a scoped override of
# that transitive dependency, so the regenerated lockfile must replace an
# existing resolution. npm rejects an override of a direct dependency whose
# spec differs (EOVERRIDE), hence the scoped form. The root preinstall writes
# a marker if install scripts ever run (npm ci runs the root project's own
# lifecycle scripts unless --ignore-scripts is set).
ADD_DEBUG = (
	"python3 -c 'import json; p=json.load(open(\"package.json\")); "
	"p[\"dependencies\"]={\"debug\":\"4.3.4\"}; "
	"json.dump(p, open(\"package.json\",\"w\"))'"
)
BUMP = (
	"python3 -c 'import json; p=json.load(open(\"package.json\")); "
	"p[\"overrides\"]={\"debug\":{\"ms\":\"2.1.3\"}}; "
	"json.dump(p, open(\"package.json\",\"w\"))'"
)


def test_real_lockfile_regen_writes_integrity_hashes_without_install_scripts(e2e):
	support, repo, runner_temp = e2e
	env_git = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
	(repo / "package.json").write_text(json.dumps(E2E_PACKAGE) + "\n")
	(repo / "package-lock.json").write_text(json.dumps(E2E_LOCK) + "\n")
	subprocess.run(["git", "add", "-A"], cwd=repo, env=env_git, check=True)
	subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "node"], cwd=repo, env=env_git, check=True)
	grant = runner_temp / "grant.txt"
	grant.write_text("package.json\npackage-lock.json\n")
	env = dict(os.environ)
	env.update({"GH_TOKEN": TOKEN, "OPENROUTER_API_KEY": KEY, "RUNNER_TEMP": str(runner_temp), "PYTHONDONTWRITEBYTECODE": "1",
		"CODEX_LOCKFILE_REGEN_GRANT_FILE": str(grant)})
	prep = subprocess.run(["bash", str(support / "codex_isolated_exec.sh"), "prepare", "--workdir", str(repo), "--deps"],
		cwd=repo, capture_output=True, text=True, env=env, timeout=1800, check=False)
	assert prep.returncode == 0, prep.stderr
	root = Path(prep.stdout.strip())

	def agent_turn(command):
		FakeResponses.requests = []
		FakeResponses.command = command
		(root / "lockfile-regen.log").unlink(missing_ok=True)
		proc = subprocess.run(
			["bash", str(support / "codex_isolated_exec.sh"), "run", "--mode", "workspace", "--root", str(root), "--reasoning", "low",
			"--web-search", "disabled", "--", "--ask-for-approval", "never", "exec", "--skip-git-repo-check", "--model", "openai/gpt-5.4",
			"--sandbox", "danger-full-access"],
			cwd=repo, input="Raise ms", capture_output=True, text=True, env=env, timeout=1800, check=False,
		)
		assert proc.returncode == 0, proc.stderr
		lines = (root / "lockfile-regen.log").read_text().splitlines()
		assert lines == ["CODEX_ISOLATION lockfile_regen project=. outcome=ok reason=resolved refresh=ok"], lines
		return json.loads((repo / "package-lock.json").read_text())

	try:
		locked = agent_turn(ADD_DEBUG)["packages"]["node_modules/ms"]
		assert locked["version"] != "2.1.3", locked
		assert locked["integrity"].startswith("sha512-")
		lock = agent_turn(BUMP)
		ms = lock["packages"]["node_modules/ms"]
		assert ms["version"] == "2.1.3"
		assert ms["integrity"] != locked["integrity"]
		assert ms["resolved"].startswith("https://registry.npmjs.org/ms/-/")
		assert ms["integrity"].startswith("sha512-")
		assert lock["packages"]["node_modules/debug"]["integrity"].startswith("sha512-")
		assert (root / "work" / "node_modules" / "ms" / "package.json").exists()
		assert not (root / "work" / "node_modules" / "PREINSTALL_RAN").exists()
		assert not (root / "work" / "PREINSTALL_RAN").exists() and not (repo / "PREINSTALL_RAN").exists()
		# The stage (where a root lifecycle script would run) is removed after
		# each turn, so also check the resolver output kept on the host: npm
		# prints the `> e2e@1.0.0 preinstall` banner and the script text whenever
		# it runs the script, in the lockfile-only pass or the frozen install.
		resolver_log = (root / "lockfile-regen-container.log").read_text(errors="replace")
		assert "PREINSTALL_RAN" not in resolver_log and "e2e@1.0.0 preinstall" not in resolver_log
		assert not (repo / "node_modules").exists()
	finally:
		subprocess.run(["bash", str(support / "codex_isolated_exec.sh"), "cleanup", "--root", str(root)], env=env, capture_output=True, check=False)


# Issue #12234: npx is npm and reads package.json in its working folder, so an
# npm `overrides` entry that conflicts with a direct dependency stopped pnpm
# with EOVERRIDE before it started. The pnpm calls now start npx from an empty
# folder and name the project with --dir.
E2E_PNPM_PACKAGE = {"name": "e2e", "version": "1.0.0", "packageManager": "pnpm@9.15.9", "overrides": {"ms": "2.1.3"}}
E2E_PNPM_LOCK = (
	"lockfileVersion: '9.0'\n\n"
	"settings:\n  autoInstallPeers: true\n  excludeLinksFromLockfile: false\n\n"
	"importers:\n\n  .: {}\n"
)
ADD_CONFLICTING_MS = (
	"python3 -c 'import json; p=json.load(open(\"package.json\")); "
	"p[\"dependencies\"]={\"ms\":\"2.1.2\"}; "
	"json.dump(p, open(\"package.json\",\"w\"))'"
)


def test_real_pnpm_lockfile_regen_with_conflicting_npm_overrides(e2e):
	support, repo, runner_temp = e2e
	env_git = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
	(repo / "package.json").write_text(json.dumps(E2E_PNPM_PACKAGE) + "\n")
	(repo / "pnpm-lock.yaml").write_text(E2E_PNPM_LOCK)
	subprocess.run(["git", "add", "-A"], cwd=repo, env=env_git, check=True)
	subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "pnpm"], cwd=repo, env=env_git, check=True)
	grant = runner_temp / "grant.txt"
	grant.write_text("package.json\npnpm-lock.yaml\n")
	env = dict(os.environ)
	env.update({"GH_TOKEN": TOKEN, "OPENROUTER_API_KEY": KEY, "RUNNER_TEMP": str(runner_temp), "PYTHONDONTWRITEBYTECODE": "1",
		"CODEX_LOCKFILE_REGEN_GRANT_FILE": str(grant)})
	prep = subprocess.run(["bash", str(support / "codex_isolated_exec.sh"), "prepare", "--workdir", str(repo), "--deps"],
		cwd=repo, capture_output=True, text=True, env=env, timeout=1800, check=False)
	assert prep.returncode == 0, prep.stderr
	root = Path(prep.stdout.strip())
	try:
		FakeResponses.requests = []
		FakeResponses.command = ADD_CONFLICTING_MS
		(root / "lockfile-regen.log").unlink(missing_ok=True)
		proc = subprocess.run(
			["bash", str(support / "codex_isolated_exec.sh"), "run", "--mode", "workspace", "--root", str(root), "--reasoning", "low",
			"--web-search", "disabled", "--", "--ask-for-approval", "never", "exec", "--skip-git-repo-check", "--model", "openai/gpt-5.4",
			"--sandbox", "danger-full-access"],
			cwd=repo, input="Add ms", capture_output=True, text=True, env=env, timeout=1800, check=False,
		)
		assert proc.returncode == 0, proc.stderr
		lines = (root / "lockfile-regen.log").read_text().splitlines()
		assert lines == ["CODEX_ISOLATION lockfile_regen project=. outcome=ok reason=resolved refresh=ok"], lines
		lock = (repo / "pnpm-lock.yaml").read_text()
		assert "lockfileVersion: '9.0'" in lock
		assert "ms" in lock.split("importers:", 1)[1]
		resolver_log = (root / "lockfile-regen-container.log").read_text(errors="replace")
		assert "EOVERRIDE" not in resolver_log
	finally:
		subprocess.run(["bash", str(support / "codex_isolated_exec.sh"), "cleanup", "--root", str(root)], env=env, capture_output=True, check=False)


# Issue #12515: an npm project whose dependencies and overrides name
# in-project `file:` folders is regenerated; only each folder's package.json
# is staged, and the refreshed node_modules links point at the work copy.
E2E_FOLDER_PACKAGE = {"name": "e2e", "version": "1.0.0"}
E2E_FOLDER_LOCAL = {"name": "local-pkg", "version": "1.0.0"}
E2E_FOLDER_STUB = {"name": "ms", "version": "2.1.3"}
ADD_FILE_FOLDERS = (
	"python3 -c 'import json; p=json.load(open(\"package.json\")); "
	"p[\"dependencies\"]={\"local-pkg\":\"file:packages/local\",\"debug\":\"4.3.4\"}; "
	"p[\"overrides\"]={\"ms\":\"file:packages/ms-stub\"}; "
	"json.dump(p, open(\"package.json\",\"w\"))'"
)


def test_real_lockfile_regen_with_in_project_file_folders(e2e):
	support, repo, runner_temp = e2e
	env_git = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
	(repo / "package.json").write_text(json.dumps(E2E_FOLDER_PACKAGE) + "\n")
	(repo / "package-lock.json").write_text(json.dumps(E2E_LOCK) + "\n")
	for folder, manifest in (("packages/local", E2E_FOLDER_LOCAL), ("packages/ms-stub", E2E_FOLDER_STUB)):
		(repo / folder).mkdir(parents=True)
		(repo / folder / "package.json").write_text(json.dumps(manifest) + "\n")
		(repo / folder / "index.js").write_text("module.exports = 1;\n")
	subprocess.run(["git", "add", "-A"], cwd=repo, env=env_git, check=True)
	subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "folders"], cwd=repo, env=env_git, check=True)
	grant = runner_temp / "grant.txt"
	grant.write_text("package.json\npackage-lock.json\n")
	env = dict(os.environ)
	env.update({"GH_TOKEN": TOKEN, "OPENROUTER_API_KEY": KEY, "RUNNER_TEMP": str(runner_temp), "PYTHONDONTWRITEBYTECODE": "1",
		"CODEX_LOCKFILE_REGEN_GRANT_FILE": str(grant)})
	prep = subprocess.run(["bash", str(support / "codex_isolated_exec.sh"), "prepare", "--workdir", str(repo), "--deps"],
		cwd=repo, capture_output=True, text=True, env=env, timeout=1800, check=False)
	assert prep.returncode == 0, prep.stderr
	root = Path(prep.stdout.strip())
	try:
		FakeResponses.requests = []
		FakeResponses.command = ADD_FILE_FOLDERS
		(root / "lockfile-regen.log").unlink(missing_ok=True)
		proc = subprocess.run(
			["bash", str(support / "codex_isolated_exec.sh"), "run", "--mode", "workspace", "--root", str(root), "--reasoning", "low",
			"--web-search", "disabled", "--", "--ask-for-approval", "never", "exec", "--skip-git-repo-check", "--model", "openai/gpt-5.4",
			"--sandbox", "danger-full-access"],
			cwd=repo, input="Add the local packages", capture_output=True, text=True, env=env, timeout=1800, check=False,
		)
		assert proc.returncode == 0, proc.stderr
		lines = (root / "lockfile-regen.log").read_text().splitlines()
		assert lines == ["CODEX_ISOLATION lockfile_regen project=. outcome=ok reason=resolved refresh=ok"], lines
		packages = json.loads((repo / "package-lock.json").read_text())["packages"]
		assert packages["node_modules/local-pkg"].get("link") is True
		assert packages["node_modules/local-pkg"]["resolved"] == "packages/local"
		assert packages["node_modules/debug"]["integrity"].startswith("sha512-")
		linked = root / "work" / "node_modules" / "local-pkg"
		assert linked.is_symlink()
		assert linked.resolve() == (root / "work" / "packages" / "local").resolve()
		assert (linked / "index.js").exists()
		assert not (repo / "node_modules").exists()
	finally:
		subprocess.run(["bash", str(support / "codex_isolated_exec.sh"), "cleanup", "--root", str(root)], env=env, capture_output=True, check=False)
