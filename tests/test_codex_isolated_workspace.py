#!/usr/bin/env python3
"""Unit tests for scripts/codex_isolated_workspace.py.

The module builds the disposable copy an isolated Codex agent works on and
carries the agent's file changes back. These tests pin the security
properties: no .git (and so no GH_PAT remote URL or checkout extraheader)
reaches the copy, secret-looking and untracked files stay out of read-only
snapshots, symlinks and special files never come back, and a transfer is
all-or-nothing.
"""

from __future__ import annotations

import json
import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
MODULE = REPO_ROOT / "scripts" / "codex_isolated_workspace.py"
TOKEN = "ghp_isolationtesttoken000000000000000000"


DOTFILE_ENV = ("CODEX_ISOLATED_DOTFILE_SCOPE_FILE", "CODEX_PROJECT_DOTFILE_WRITE_ENABLED", "CODEX_ENV_TEMPLATE_WRITE_ENABLED")


def run(command, *args, check=True, hide=None, dotfile_scope=None, dotfile_enabled=None, env_template_enabled=None):
	env = {
		key: value for key, value in os.environ.items()
		if not key.startswith("GIT_") and key != "CODEX_ISOLATED_HIDE" and key not in DOTFILE_ENV
	}
	env["PYTHONDONTWRITEBYTECODE"] = "1"
	if hide is not None:
		env["CODEX_ISOLATED_HIDE"] = hide
	if dotfile_scope is not None:
		env["CODEX_ISOLATED_DOTFILE_SCOPE_FILE"] = str(dotfile_scope)
	if dotfile_enabled is not None:
		env["CODEX_PROJECT_DOTFILE_WRITE_ENABLED"] = dotfile_enabled
	if env_template_enabled is not None:
		env["CODEX_ENV_TEMPLATE_WRITE_ENABLED"] = env_template_enabled
	proc = subprocess.run(
		[sys.executable, str(MODULE), command, *[str(a) for a in args]],
		capture_output=True,
		text=True,
		env=env,
	)
	if check and proc.returncode != 0:
		raise AssertionError(f"{command} failed: {proc.stderr}")
	return proc


def git(repo, *args):
	env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
	env.update({"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})
	return subprocess.run(["git", *args], cwd=repo, env=env, check=True, capture_output=True, text=True).stdout


@pytest.fixture()
def repo(tmp_path):
	"""A checkout whose .git config carries a token, like actions/checkout leaves it."""
	host = tmp_path / "host"
	host.mkdir()
	git(host, "init", "-q")
	git(host, "remote", "add", "origin", f"https://x-access-token:{TOKEN}@github.com/o/r")
	git(host, "config", "http.https://github.com/.extraheader", f"AUTHORIZATION: basic {TOKEN}")
	(host / "src").mkdir()
	(host / "src" / "app.py").write_text("print('app')\n")
	(host / "frontend").mkdir()
	(host / "frontend" / "index.ts").write_text("export {}\n")
	(host / "run.sh").write_text("#!/bin/sh\necho run\n")
	(host / "run.sh").chmod(0o755)
	(host / ".env").write_text("SECRET=1\n")
	(host / "deploy.pem").write_text("-----BEGIN-----\n")
	(host / "big.bin").write_bytes(b"x" * (2 * 1024 * 1024 + 1))
	os.symlink("/etc/passwd", host / "link")
	git(host, "add", "-A")
	git(host, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
	(host / "untracked.txt").write_text("not tracked\n")
	return host


def tree(root):
	return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file() or p.is_symlink())


def test_readonly_snapshot_takes_tracked_files_only_and_skips_secrets(repo, tmp_path):
	dest = tmp_path / "copy"
	proc = run("snapshot-readonly", repo, dest)
	assert tree(dest) == ["frontend/index.ts", "run.sh", "src/app.py"]
	assert "skipped_large=1" in proc.stderr
	assert os.access(dest / "run.sh", os.X_OK)


def test_credential_paths_are_absent_from_snapshots_and_synthetic_git(repo, tmp_path):
	hidden = (
		".npmrc", ".netrc", ".pypirc", ".ssh/id_ed25519", ".config/gh/hosts.yml",
		"client_secret.json", "secrets.json", "credentials.yaml", "secrets.yml",
		"credentials.toml", "credentials.ini", "aws_credentials", "aws_credentials.json",
		"client-secret.json", "client-secret.yaml", "secret.json", "credentials.txt",
		"credentials.conf", "secret.cfg", "client_secret.properties",
		"credentials.xml", "secrets.xml", "oauth.secret.properties", "app.credentials.json",
	)
	for name in hidden:
		path = repo / name
		path.parent.mkdir(parents=True, exist_ok=True)
		path.write_text("credential value\n")
	git(repo, "add", "-A")
	git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "add credential fixtures")
	readonly = tmp_path / "readonly"
	workspace, _manifest = snapshot_ws(repo, tmp_path)
	run("snapshot-readonly", repo, readonly)
	run("seed-git", repo, readonly)
	run("seed-git", repo, workspace)
	for copied in (readonly, workspace):
		for name in hidden:
			assert not (copied / name).exists()
			assert subprocess.run(["git", "show", f"HEAD:{name}"], cwd=copied, capture_output=True).returncode != 0


def test_source_files_about_secrets_remain_editable(repo, tmp_path):
	paths = (
		"src/secret_manager.py", "src/credential_provider.py", "tests/test_secrets.py",
		"src/secret.py", "src/secrets.py", "src/credentials.ts", "src/credential.go",
	)
	for name in paths:
		path = repo / name
		path.parent.mkdir(parents=True, exist_ok=True)
		path.write_text("original\n")
	git(repo, "add", "-A")
	git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "add source")
	readonly = tmp_path / "readonly"
	workspace, manifest = snapshot_ws(repo, tmp_path)
	run("snapshot-readonly", repo, readonly)
	for name in paths:
		assert (readonly / name).read_text() == "original\n"
		(workspace / name).write_text("edited\n")
	run("transfer", repo, workspace, manifest)
	for name in paths:
		assert (repo / name).read_text() == "edited\n"


def test_readonly_snapshot_limits_fail_closed(repo, tmp_path, monkeypatch):
	sys.path.insert(0, str(MODULE.parent))
	import codex_isolated_workspace as module

	monkeypatch.setattr(module, "MAX_READONLY_FILES", 1)
	with pytest.raises(module.Rejected):
		module.snapshot_readonly(repo, tmp_path / "copy")


def test_export_oversized_chunks_only_scoped_safe_tracked_files(repo, tmp_path):
	data = (b"line one\n" * 300000) + b"last line"
	(repo / "large.txt").write_bytes(data)
	(repo / "unscoped.txt").write_bytes(b"x" * len(data))
	(repo / "secret.json").write_bytes(data)
	(repo / "CLAUDE.md").write_bytes(data)
	os.symlink(repo / "large.txt", repo / "large-link.txt")
	git(repo, "add", "large.txt", "unscoped.txt", "secret.json", "CLAUDE.md", "large-link.txt")
	scope = tmp_path / "scope.txt"
	scope.write_text("large.txt\nsrc/app.py\n")
	dest = tmp_path / "export"
	proc = run("export-oversized", repo, scope, dest, len(data), len(data), hide="CLAUDE.md")
	assert "scoped=1" in proc.stderr and "unscoped=2" in proc.stderr
	manifest = json.loads((dest / "manifest.json").read_text())
	assert manifest["scope_mode"] == "explicit"
	assert [item["path"] for item in manifest["unscoped_oversized"]] == ["big.bin", "unscoped.txt"]
	assert manifest["unscoped_oversized_count"] == 2
	assert manifest["unscoped_text_capped_count"] == 0
	assert manifest["unscoped_text_capped"] == []
	assert len(manifest["scoped"]) == 1
	item = manifest["scoped"][0]
	assert item["path"] == "large.txt" and item["sha256"] == hashlib.sha256(data).hexdigest()
	assert b"".join((dest / chunk["file"]).read_bytes() for chunk in item["chunks"]) == data
	assert all(chunk["bytes"] <= 1024 * 1024 for chunk in item["chunks"])
	assert all(left["end_line"] + 1 == right["start_line"] for left, right in zip(item["chunks"], item["chunks"][1:]))
	assert tree(dest) == sorted([chunk["file"] for chunk in item["chunks"]] + ["manifest.json"])


def test_export_oversized_all_chunks_every_eligible_tracked_file(repo, tmp_path):
	data = b"source\n" * 300000
	(repo / "large.txt").write_bytes(data)
	(repo / "unscoped.txt").write_bytes(data)
	(repo / "secret.json").write_bytes(data)
	(repo / "CLAUDE.md").write_bytes(data)
	(repo / "large-link.txt").symlink_to("large.txt")
	git(repo, "add", "large.txt", "unscoped.txt", "secret.json", "CLAUDE.md", "large-link.txt")
	scope = tmp_path / "scope.txt"
	scope.write_text("")
	dest = tmp_path / "export"
	run("export-oversized", repo, scope, dest, 16777216, 67108864, "all", hide="CLAUDE.md")
	manifest = json.loads((dest / "manifest.json").read_text())
	assert manifest["scope_mode"] == "all"
	assert [item["path"] for item in manifest["scoped"]] == ["big.bin", "large.txt", "unscoped.txt"]
	assert manifest["unscoped_oversized"] == []
	assert manifest["unscoped_oversized_count"] == 0
	assert manifest["unscoped_text_capped_count"] == 0
	for item in manifest["scoped"]:
		assert b"".join((dest / chunk["file"]).read_bytes() for chunk in item["chunks"]) == (data if item["path"] != "big.bin" else b"x" * (2 * 1024 * 1024 + 1))


@pytest.mark.parametrize("file_cap,total_cap,expected", [
	("2097152", "67108864", {"big.bin": "over_file_cap", "large.txt": "over_file_cap"}),
	("16777216", "4194304", {"large.txt": "over_total_cap"}),
])
def test_export_oversized_all_reports_unlisted_cap_breach(repo, tmp_path, file_cap, total_cap, expected):
	# Q24: a full audit lists unscoped files past the caps as not inspected.
	(repo / "large.txt").write_bytes(b"a" * (2 * 1024 * 1024 + 1))
	(repo / "photo.jpg").write_bytes(b"\x00" + b"a" * (2 * 1024 * 1024))
	git(repo, "add", "large.txt", "photo.jpg")
	scope = tmp_path / "scope.txt"
	scope.write_text("")
	dest = tmp_path / "export"
	run("export-oversized", repo, scope, dest, file_cap, total_cap, "all")
	manifest = json.loads((dest / "manifest.json").read_text())
	assert {item["path"]: item["reason"] for item in manifest["unscoped_oversized"]} == {
		**expected, "photo.jpg": "over_file_cap" if file_cap == "2097152" else "over_total_cap",
	}
	assert manifest["unscoped_oversized_count"] == len(expected) + 1
	assert manifest["unscoped_text_capped_count"] == len(expected)
	assert {item["path"]: item["reason"] for item in manifest["unscoped_text_capped"]} == expected
	assert {item["path"] for item in manifest["scoped"]} == {"big.bin", "large.txt"} - set(expected)


def test_export_oversized_all_lists_binary_files_without_chunking(repo, tmp_path):
	(repo / "photo.jpg").write_bytes(b"\xff\xd8\x00" + b"a" * (2 * 1024 * 1024))
	git(repo, "add", "photo.jpg")
	scope = tmp_path / "scope.txt"
	scope.write_text("")
	dest = tmp_path / "export"
	run("export-oversized", repo, scope, dest, 16777216, 67108864, "all")
	manifest = json.loads((dest / "manifest.json").read_text())
	assert [item["path"] for item in manifest["scoped"]] == ["big.bin"]
	assert manifest["unscoped_oversized"] == [{"path": "photo.jpg", "size": 2 * 1024 * 1024 + 3, "reason": "binary"}]
	assert manifest["unscoped_text_capped_count"] == 0
	assert not any(path.startswith("f002") for path in tree(dest))


def test_export_oversized_text_cap_count_survives_truncated_list(repo, tmp_path, monkeypatch):
	sys.path.insert(0, str(MODULE.parent))
	import codex_isolated_workspace as module

	for index in range(51):
		(repo / f"large-{index:02d}.txt").write_text("abc")
	monkeypatch.setattr(module, "tracked_paths", lambda _host: [f"large-{index:02d}.txt" for index in range(51)])
	monkeypatch.setattr(module, "MAX_READONLY_FILE", 1)
	scope = tmp_path / "scope.txt"
	scope.write_text("")
	dest = tmp_path / "export"
	module.export_oversized(repo, scope, dest, 2, 2, "all")
	manifest = json.loads((dest / "manifest.json").read_text())
	assert manifest["unscoped_text_capped_count"] == 51
	assert len(manifest["unscoped_text_capped"]) == 50
	assert manifest["unscoped_text_capped"][0]["reason"] == "over_file_cap"


def test_export_oversized_all_gives_explicit_scope_the_cap_budget(repo, tmp_path):
	# An explicit file that sorts after an extra still fits; the extra yields.
	(repo / "z-listed.txt").write_bytes(b"z" * (2 * 1024 * 1024 + 1))
	git(repo, "add", "z-listed.txt")
	scope = tmp_path / "scope.txt"
	scope.write_text("z-listed.txt\n")
	dest = tmp_path / "export"
	run("export-oversized", repo, scope, dest, 16777216, 2 * 1024 * 1024 + 1, "all")
	manifest = json.loads((dest / "manifest.json").read_text())
	assert [item["path"] for item in manifest["scoped"]] == ["z-listed.txt"]
	assert manifest["unscoped_oversized"] == [{"path": "big.bin", "size": 2 * 1024 * 1024 + 1, "reason": "over_total_cap"}]
	assert manifest["unscoped_text_capped_count"] == 1


@pytest.mark.parametrize("file_cap,total_cap", [("2097152", "67108864"), ("16777216", "2097152")])
def test_export_oversized_all_still_rejects_explicit_cap_breach(repo, tmp_path, file_cap, total_cap):
	scope = tmp_path / "scope.txt"
	scope.write_text("big.bin\n")
	dest = tmp_path / "export"
	proc = run("export-oversized", repo, scope, dest, file_cap, total_cap, "all", check=False)
	assert proc.returncode == 1 and "exceeds cap" in proc.stderr
	assert not dest.exists()


def test_export_oversized_all_records_explicit_filtered_file_as_not_inspected(repo, tmp_path):
	# fun-token-multi-chain#579: a project diff that touches a committed
	# `.env.example` must not stall the audit; the file stays out of the
	# export and is reported as not inspected.
	scope = tmp_path / "scope.txt"
	scope.write_text(".env\ndeploy.pem\n")
	dest = tmp_path / "export"
	proc = run("export-oversized", repo, scope, dest, 16777216, 67108864, "all")
	assert "filtered_scoped=2" in proc.stderr
	manifest = json.loads((dest / "manifest.json").read_text())
	assert manifest["filtered_scoped"] == [
		{"path": ".env", "reason": "credential_filter"},
		{"path": "deploy.pem", "reason": "credential_filter"},
	]
	assert manifest["filtered_scoped_count"] == 2
	assert [item["path"] for item in manifest["scoped"]] == ["big.bin"]
	exported = "".join(part.read_text(errors="replace") for part in dest.rglob("part-*.txt"))
	assert "SECRET=1" not in exported and "BEGIN" not in exported


def test_export_oversized_rejects_invalid_scope_mode(repo, tmp_path):
	scope = tmp_path / "scope.txt"
	scope.write_text("")
	dest = tmp_path / "export"
	proc = run("export-oversized", repo, scope, dest, 16777216, 67108864, "other", check=False)
	assert proc.returncode == 1 and "invalid oversized scope mode" in proc.stderr
	assert not dest.exists()


@pytest.mark.parametrize("filtered_name,hide,reason", [("secret.json", None, "credential_filter"), ("CLAUDE.md", "CLAUDE.md", "hidden"), (".env.example", None, "credential_filter")])
def test_export_oversized_skips_and_records_filtered_scoped_file(repo, tmp_path, filtered_name, hide, reason):
	(repo / filtered_name).write_bytes(b"x" * (2 * 1024 * 1024 + 1))
	git(repo, "add", filtered_name)
	scope = tmp_path / "scope.txt"
	scope.write_text(f"{filtered_name}\n")
	dest = tmp_path / "export"
	run("export-oversized", repo, scope, dest, 16777216, 67108864, hide=hide)
	manifest = json.loads((dest / "manifest.json").read_text())
	assert manifest["filtered_scoped"] == [{"path": filtered_name, "reason": reason}]
	assert manifest["filtered_scoped_count"] == 1
	assert manifest["scoped"] == []
	assert not list(dest.rglob("part-*.txt"))


def test_export_oversized_ignores_deleted_filtered_scoped_file(repo, tmp_path):
	(repo / ".env").unlink()  # Still in the index, gone from the work tree.
	scope = tmp_path / "scope.txt"
	scope.write_text(".env\n")
	dest = tmp_path / "export"
	run("export-oversized", repo, scope, dest, 16777216, 67108864)
	manifest = json.loads((dest / "manifest.json").read_text())
	assert manifest["filtered_scoped"] == [] and manifest["filtered_scoped_count"] == 0


@pytest.mark.parametrize("excluded_name", ["large-link.txt", "setuid.txt"])
def test_export_oversized_refuses_scoped_files_missing_from_snapshot(repo, tmp_path, excluded_name):
	(repo / "large.txt").write_bytes(b"x" * (2 * 1024 * 1024 + 1))
	if excluded_name == "large-link.txt":
		(repo / excluded_name).symlink_to("large.txt")
	else:
		(repo / excluded_name).write_bytes(b"x" * (2 * 1024 * 1024 + 1))
		(repo / excluded_name).chmod(0o4755)
	git(repo, "add", "large.txt", excluded_name)
	scope = tmp_path / "scope.txt"
	scope.write_text(f"{excluded_name}\n")
	dest = tmp_path / "export"
	proc = run("export-oversized", repo, scope, dest, 16777216, 67108864, check=False)
	assert proc.returncode == 1 and "scoped file excluded by read-only snapshot" in proc.stderr
	assert not dest.exists()


@pytest.mark.parametrize("file_cap,total_cap", [
	("1048576", "67108864"), ("16777216", "1048576"), ("0", "67108864"), ("invalid", "67108864"),
])
def test_export_oversized_rejects_caps_before_writing(repo, tmp_path, file_cap, total_cap):
	(repo / "large.txt").write_bytes(b"x" * (2 * 1024 * 1024 + 1))
	git(repo, "add", "large.txt")
	scope = tmp_path / "scope.txt"
	scope.write_text("large.txt\n")
	dest = tmp_path / "export"
	proc = run("export-oversized", repo, scope, dest, file_cap, total_cap, check=False)
	assert proc.returncode == 1 and "CODEX_ISOLATION export-oversized rejected" in proc.stderr
	assert not dest.exists()
	if total_cap == "1048576":
		assert "files=1 total=2097153 cap=1048576 last_path=large.txt" in proc.stderr


def test_export_oversized_hard_cuts_single_long_line(repo, tmp_path):
	data = b"a" * (2 * 1024 * 1024 + 10)
	(repo / "large.bin").write_bytes(data)
	git(repo, "add", "large.bin")
	scope = tmp_path / "scope.txt"
	scope.write_text("large.bin\n")
	dest = tmp_path / "export"
	run("export-oversized", repo, scope, dest, len(data), len(data))
	chunks = json.loads((dest / "manifest.json").read_text())["scoped"][0]["chunks"]
	assert [chunk["bytes"] for chunk in chunks] == [1024 * 1024, 1024 * 1024, 10]
	assert all(chunk["start_line"] == chunk["end_line"] == 1 for chunk in chunks)


NUMBERED_PREFIX_RE = re.compile(rb"(?m)^\d+\t")


def _strip_numbered(data):
	return NUMBERED_PREFIX_RE.sub(b"", data)


def _chunk_lines(data):
	return data.splitlines(keepends=True)


def _numbered_export(repo, tmp_path, name, data, *extra):
	(repo / name).write_bytes(data)
	git(repo, "add", name)
	scope = tmp_path / "scope.txt"
	scope.write_text(f"{name}\n")
	dest = tmp_path / "export"
	# MAX_TOTAL leaves room for the prefixes; numbered output is bounded by it.
	proc = run("export-oversized", repo, scope, dest, len(data), 67108864, "explicit", "numbered", *extra)
	return proc, dest, json.loads((dest / "manifest.json").read_text())


def test_export_oversized_numbered_chunks_map_to_original_lines(repo, tmp_path):
	data = b"".join(f"row {index} value = compute({index})\n".encode() for index in range(1, 110001)) + b"tail without newline"
	original_lines = _chunk_lines(data)
	proc, dest, manifest = _numbered_export(repo, tmp_path, "large.py", data)
	assert "format=numbered numbered_fallback=0" in proc.stderr
	assert manifest["chunk_format"] == "line_numbered.v1"
	item = manifest["scoped"][0]
	assert item["line_numbered"] is True
	assert item["size"] == len(data) and item["sha256"] == hashlib.sha256(data).hexdigest()
	assert len(item["chunks"]) >= 3
	joined = b""
	for chunk in item["chunks"]:
		body = (dest / chunk["file"]).read_bytes()
		assert len(body) == chunk["bytes"] <= 1024 * 1024
		numbers = []
		for chunk_line in _chunk_lines(body):
			prefix, _tab, text = chunk_line.partition(b"\t")
			numbers.append(int(prefix))
			assert text == original_lines[int(prefix) - 1]
		assert numbers[0] == chunk["start_line"] and numbers[-1] == chunk["end_line"]
		assert numbers == list(range(numbers[0], numbers[-1] + 1))
		joined += _strip_numbered(body)
	assert item["chunks"][1]["start_line"] > 1
	assert joined == data
	assert tree(dest) == sorted([chunk["file"] for chunk in item["chunks"]] + ["manifest.json"])


def test_export_oversized_numbered_mid_line_split_keeps_line_number(repo, tmp_path):
	sys.path.insert(0, str(MODULE.parent))
	import codex_isolated_workspace as module

	piece = module.NUMBERED_PIECE_BYTES
	# Line 2 is exactly one piece long plus its newline (boundary case); line 3
	# is longer than two chunks.
	data = b"first\n" + b"y" * piece + b"\n" + b"x" * (5 * 1024 * 1024 // 2) + b"\n" + b"after\n" * 3
	_proc, dest, manifest = _numbered_export(repo, tmp_path, "long.txt", data)
	chunks = manifest["scoped"][0]["chunks"]
	assert [(chunk["start_line"], chunk["end_line"]) for chunk in chunks] == [(1, 2), (2, 3), (3, 3), (3, 6)]
	bodies = [(dest / chunk["file"]).read_bytes() for chunk in chunks]
	assert bodies[0].startswith(b"1\tfirst\n2\tyyy")
	assert bodies[1].startswith(b"2\t\n3\txxx")
	assert bodies[2].startswith(b"3\txxx") and b"\n" not in bodies[2]
	assert bodies[3].startswith(b"3\txxx") and bodies[3].endswith(b"\n4\tafter\n5\tafter\n6\tafter\n")
	assert all(len(body) <= module.CHUNK for body in bodies)
	assert b"".join(_strip_numbered(body) for body in bodies) == data


def test_export_oversized_default_output_unchanged(repo, tmp_path):
	data = (b"line one\n" * 300000) + b"last line"
	(repo / "large.txt").write_bytes(data)
	git(repo, "add", "large.txt")
	scope = tmp_path / "scope.txt"
	scope.write_text("large.txt\n")
	default_dest = tmp_path / "default"
	raw_dest = tmp_path / "raw"
	default_proc = run("export-oversized", repo, scope, default_dest, len(data), len(data), "explicit")
	raw_proc = run("export-oversized", repo, scope, raw_dest, len(data), len(data), "explicit", "raw")
	assert default_proc.stderr == raw_proc.stderr and "format=" not in default_proc.stderr
	assert tree(default_dest) == tree(raw_dest)
	for name in tree(default_dest):
		assert (default_dest / name).read_bytes() == (raw_dest / name).read_bytes()
	manifest = json.loads((default_dest / "manifest.json").read_text())
	assert "chunk_format" not in manifest
	assert all("line_numbered" not in item for item in manifest["scoped"])
	item = manifest["scoped"][0]
	assert b"".join((default_dest / chunk["file"]).read_bytes() for chunk in item["chunks"]) == data


def test_export_oversized_numbered_falls_back_to_raw_over_include_budget(repo, tmp_path, monkeypatch):
	sys.path.insert(0, str(MODULE.parent))
	import codex_isolated_workspace as module

	monkeypatch.setattr(module, "MAX_INCLUDE_TOTAL", 8 * 1024 * 1024)
	wide = (b"a" * 100 + b"\n") * 22000
	narrow = b"b\n" * 1150000
	(repo / "a.txt").write_bytes(wide)
	(repo / "b.txt").write_bytes(narrow)
	git(repo, "add", "a.txt", "b.txt")
	scope = tmp_path / "scope.txt"
	scope.write_text("a.txt\nb.txt\n")
	dest = tmp_path / "export"
	module.export_oversized(repo, scope, dest, 16777216, 8 * 1024 * 1024, "explicit", "numbered")
	manifest = json.loads((dest / "manifest.json").read_text())
	assert manifest["chunk_format"] == "line_numbered.v1"
	by_path = {item["path"]: item for item in manifest["scoped"]}
	assert sorted(by_path) == ["a.txt", "b.txt"]
	assert by_path["a.txt"]["line_numbered"] is True
	assert by_path["b.txt"]["line_numbered"] is False
	first = (dest / by_path["a.txt"]["chunks"][0]["file"]).read_bytes()
	assert first.startswith(b"1\taaa")
	assert b"".join(_strip_numbered((dest / c["file"]).read_bytes()) for c in by_path["a.txt"]["chunks"]) == wide
	assert b"".join((dest / c["file"]).read_bytes() for c in by_path["b.txt"]["chunks"]) == narrow
	assert by_path["b.txt"]["sha256"] == hashlib.sha256(narrow).hexdigest()
	listed = [c["file"] for item in manifest["scoped"] for c in item["chunks"]]
	assert tree(dest) == sorted(listed + ["manifest.json"])


def test_export_oversized_numbered_respects_export_total_cap(repo, tmp_path):
	# The prefixes must not push the export past MAX_TOTAL: a file whose
	# numbered chunks would exceed it is exported raw, never dropped.
	data = b"z\n" * 1200000
	(repo / "tight.txt").write_bytes(data)
	git(repo, "add", "tight.txt")
	scope = tmp_path / "scope.txt"
	scope.write_text("tight.txt\n")
	dest = tmp_path / "export"
	proc = run("export-oversized", repo, scope, dest, len(data), len(data), "explicit", "numbered")
	assert "numbered_fallback=1" in proc.stderr
	manifest = json.loads((dest / "manifest.json").read_text())
	item = manifest["scoped"][0]
	assert item["line_numbered"] is False
	assert sum(chunk["bytes"] for chunk in item["chunks"]) == len(data)
	assert b"".join((dest / chunk["file"]).read_bytes() for chunk in item["chunks"]) == data


def test_export_oversized_rejects_invalid_chunk_format(repo, tmp_path):
	scope = tmp_path / "scope.txt"
	scope.write_text("")
	dest = tmp_path / "export"
	proc = run("export-oversized", repo, scope, dest, 16777216, 67108864, "all", "other", check=False)
	assert proc.returncode == 1 and "invalid oversized chunk format" in proc.stderr
	assert not dest.exists()


def test_export_oversized_rejects_unrepresentable_scope_path(repo, tmp_path):
	scope = tmp_path / "scope.txt"
	scope.write_text('"large\\nfile.py"\n')
	dest = tmp_path / "export"
	proc = run("export-oversized", repo, scope, dest, 16777216, 67108864, check=False)
	assert proc.returncode == 1 and "unrepresentable oversized scope path" in proc.stderr
	assert not dest.exists()


def test_seed_git_copies_objects_but_no_config_or_credentials(repo, tmp_path):
	dest = tmp_path / "copy"
	run("snapshot-readonly", repo, dest)
	run("seed-git", repo, dest)
	config = (dest / ".git" / "config").read_text()
	assert TOKEN not in config
	assert "extraheader" not in config and "remote" not in config
	assert not list((dest / ".git").rglob("FETCH_HEAD"))
	# Neither the worktree nor the synthetic HEAD may expose excluded blobs.
	status = git(dest, "status", "--porcelain")
	assert status == ""
	for hidden in (".env", "deploy.pem", "big.bin"):
		assert subprocess.run(["git", "show", f"HEAD:{hidden}"], cwd=dest, capture_output=True).returncode != 0
	assert git(dest, "show", "HEAD:src/app.py") == "print('app')\n"


def snapshot_ws(repo, tmp_path):
	dest = tmp_path / "work"
	manifest = tmp_path / "manifest.json"
	run("snapshot-workspace", repo, dest, manifest)
	return dest, manifest


@pytest.mark.parametrize("lock,mode", [
	("package-lock.json", "npm-ci"), ("yarn.lock", "yarn"),
	("pnpm-lock.yaml", "pnpm"), (None, "npm-install"),
])
def test_stage_deps_allowlists_node_manifests(repo, tmp_path, lock, mode):
	work = tmp_path / "work"
	work.mkdir()
	(work / "package.json").write_text('{"name":"example"}')
	for name in ("package-lock.json", "yarn.lock", "pnpm-lock.yaml", ".yarnrc", ".yarnrc.yml", ".pnpmfile.cjs", "pnpm-workspace.yaml", "app.py"):
		(work / name).write_text("not source for the networked container\n")
	if lock:
		for name in ("package-lock.json", "yarn.lock", "pnpm-lock.yaml"):
			if name != lock:
				(work / name).unlink()
	else:
		for name in ("package-lock.json", "yarn.lock", "pnpm-lock.yaml"):
			(work / name).unlink()
	stage = tmp_path / "stage"
	run("stage-deps", work, stage)
	assert (stage / ".codex-deps" / "node").read_text().strip() == mode
	assert (stage / ".codex-deps" / "python").read_text().strip() == "none"
	assert tree(stage) == sorted([".codex-deps/node", ".codex-deps/python", "package.json"] + ([lock] if lock else []))
	(work / "node_modules").mkdir()
	other_stage = tmp_path / "other-stage"
	run("stage-deps", work, other_stage)
	assert (other_stage / ".codex-deps" / "node").read_text().strip() == "present"
	assert "package.json" not in tree(other_stage)


def _node_project(root, rel, lock="package-lock.json"):
	project = root / rel
	project.mkdir(parents=True, exist_ok=True)
	(project / "package.json").write_text('{"name":"p"}')
	if lock:
		(project / lock).write_text("lock\n")
	(project / "index.js").write_text("source, never staged\n")
	return project


def test_stage_deps_stages_nested_node_projects_with_a_lockfile(tmp_path):
	work = tmp_path / "work"
	work.mkdir()
	_node_project(work, "cloudflare/worker")
	_node_project(work, "apps/web", lock="pnpm-lock.yaml")
	_node_project(work, "fixtures/no-lock", lock=None)
	_node_project(work, ".hidden/app")
	_node_project(work, "a/b/c/d/too-deep")
	present = _node_project(work, "has/modules")
	(present / "node_modules").mkdir()
	_node_project(work, "secrets/app")
	(work / "linked").symlink_to(work / "cloudflare")
	stage = tmp_path / "stage"
	proc = run("stage-deps", work, stage)
	listed = json.loads((stage / ".codex-deps" / "nested.json").read_text())
	assert listed == [
		{"index": 0, "path": "apps/web", "mode": "pnpm"},
		{"index": 1, "path": "cloudflare/worker", "mode": "npm-ci"},
	]
	assert sorted(p.name for p in (stage / ".codex-deps" / "nested" / "1").iterdir()) == ["mode", "package-lock.json", "package.json"]
	assert not any(p.name == "index.js" for p in stage.rglob("*"))
	assert "stage-deps nested_node=2 nested_over_limit=0" in proc.stderr
	assert "nested_skipped=present" in proc.stderr


def test_stage_deps_caps_nested_projects_and_writes_no_list_without_any(tmp_path):
	work = tmp_path / "work"
	work.mkdir()
	empty_stage = tmp_path / "empty-stage"
	run("stage-deps", work, empty_stage)
	assert not (empty_stage / ".codex-deps" / "nested.json").exists()
	for index in range(8):
		_node_project(work, f"pkgs/p{index}")
	stage = tmp_path / "stage"
	proc = run("stage-deps", work, stage)
	assert len(json.loads((stage / ".codex-deps" / "nested.json").read_text())) == 6
	assert "nested_node=6 nested_over_limit=2" in proc.stderr


def test_handoff_nested_deps_moves_only_into_listed_safe_projects(tmp_path):
	work = tmp_path / "work"
	work.mkdir()
	_node_project(work, "cloudflare/worker")
	_node_project(work, "present")
	(work / "present" / "node_modules").mkdir()
	(work / "real").mkdir()
	(work / "link").symlink_to(work / "real", target_is_directory=True)
	(work / "real" / "package.json").write_text("{}")
	stage = tmp_path / "stage"
	entries = [
		{"index": 0, "path": "cloudflare/worker"},
		{"index": 1, "path": "present"},
		{"index": 2, "path": "../escape"},
		{"index": 3, "path": "link"},
		{"index": "4", "path": "missing"},
		{"index": 5, "path": ".git"},
	]
	for entry in entries:
		modules = stage / ".codex-deps" / "nested" / str(entry["index"]) / "node_modules"
		modules.mkdir(parents=True)
		(modules / "marker").write_text("x")
	listing = tmp_path / "list.json"
	listing.write_text(json.dumps(entries))
	proc = run("handoff-nested-deps", stage, work, listing)
	assert (work / "cloudflare" / "worker" / "node_modules" / "marker").is_file()
	assert list((work / "present" / "node_modules").iterdir()) == []
	assert not (tmp_path / "escape").exists() and not (work / "real" / "node_modules").exists()
	assert not (work / "missing").exists()
	assert "handoff-nested-deps moved=1" in proc.stderr
	assert "skipped=1 reason=present" in proc.stderr and "skipped=2 reason=unsafe_path" in proc.stderr
	assert "skipped=3 reason=missing_project" in proc.stderr, proc.stderr
	assert "skipped=entry reason=malformed" in proc.stderr and "skipped=5 reason=unsafe_path" in proc.stderr
	missing_list = run("handoff-nested-deps", stage, work, tmp_path / "absent.json")
	assert "handoff-nested-deps moved=0" in missing_list.stderr


def test_handoff_nested_deps_never_follows_a_swapped_stage_directory(tmp_path):
	# The install container can write the stage: a nested/<n> directory it
	# replaced with a symlink to a directory outside the stage is not followed.
	work = tmp_path / "work"
	work.mkdir()
	_node_project(work, "swapped")
	_node_project(work, "not-installed")
	outside = tmp_path / "outside"
	(outside / "node_modules").mkdir(parents=True)
	nested = tmp_path / "stage" / ".codex-deps" / "nested"
	nested.mkdir(parents=True)
	(nested / "0").symlink_to(outside, target_is_directory=True)
	listing = tmp_path / "list.json"
	listing.write_text(json.dumps([{"index": 0, "path": "swapped"}, {"index": 1, "path": "not-installed"}]))
	proc = run("handoff-nested-deps", tmp_path / "stage", work, listing)
	assert (outside / "node_modules").is_dir() and not (work / "swapped" / "node_modules").exists()
	assert "skipped=0 reason=unsafe_source" in proc.stderr
	assert "skipped=1 reason=install_missing" in proc.stderr
	assert "handoff-nested-deps moved=0" in proc.stderr


@pytest.mark.parametrize("bad_kind", ["symlink", "oversized"])
def test_stage_deps_skips_unsafe_manifests(repo, tmp_path, bad_kind):
	work = tmp_path / "work"
	work.mkdir()
	if bad_kind == "symlink":
		(work / "package.json").symlink_to(repo / "src" / "app.py")
	else:
		(work / "package.json").write_bytes(b"x" * (64 * 1024 * 1024 + 1))
	stage = tmp_path / "stage"
	proc = run("stage-deps", work, stage)
	assert "skipped=package.json" in proc.stderr
	assert (stage / ".codex-deps" / "node").read_text().strip() == "none"
	assert not (stage / "package.json").exists()


def test_stage_deps_filters_requirements_and_preserves_precedence(tmp_path):
	work = tmp_path / "work"
	work.mkdir()
	(work / "requirements.txt").write_text("\n".join([
		"requests==2.31", 'foo[bar]>=1; python_version>"3.8"',
		"x @ https://example.org/x.whl", "valid==1 --hash=sha256:abc123",
		"-e .", "-r extras.txt", "-c constraints.txt", "-i https://evil.invalid",
		"--extra-index-url https://evil.invalid", "-f /tmp", "file:/tmp/pkg",
		"./pkg", "/abs", "../x", "my-pkg[test]>=1",
		"other @ file:///tmp/other", "other @ http://evil.invalid/pkg",
		"other --index-url=https://evil.invalid", "other @ https://user:pass@evil.invalid/pkg",
	]) + "\n")
	(work / "pyproject.toml").write_text('[project]\nname = "my.pkg"\ndependencies = ["from-project==1"]\n[project.optional-dependencies]\ndev = ["dev-tool==1"]\n[build-system]\nrequires = ["setuptools==68"]\n')
	(work / "pytest.ini").write_text("[pytest]\n")
	stage = tmp_path / "stage"
	run("stage-deps", work, stage)
	meta = stage / ".codex-deps"
	assert (meta / "python").read_text().strip() == "both"
	assert (meta / "requirements.txt").read_text().splitlines() == [
		"requests==2.31", 'foo[bar]>=1; python_version>"3.8"',
		"x @ https://example.org/x.whl", "valid==1 --hash=sha256:abc123",
	]
	assert (meta / "base.txt").read_text().splitlines() == ["from-project==1"]
	assert (meta / "dev.txt").read_text().splitlines() == ["dev-tool==1"]
	assert (meta / "build.txt").read_text().splitlines() == ["setuptools==68"]
	assert (meta / "source-install").exists()
	assert (meta / "want-pytest").exists()
	assert "evil.invalid" not in (meta / "requirements.txt").read_text()


def test_stage_deps_pyproject_build_and_offline_marker(tmp_path):
	work = tmp_path / "work"
	work.mkdir()
	(work / "pyproject.toml").write_text('''[project]
name = "my_pkg"
dependencies = ["requests>=2", "my.pkg[test]", "local @ file:///tmp/local"]
[project.optional-dependencies]
dev = ["pytest>=7", "my-pkg[dev]"]
[build-system]
requires = ["setuptools>=68", "wheel"]
[tool.pytest.ini_options]
addopts = "-q"
''')
	stage = tmp_path / "stage"
	run("stage-deps", work, stage)
	meta = stage / ".codex-deps"
	assert (meta / "python").read_text().strip() == "pyproject"
	assert (meta / "base.txt").read_text().splitlines() == ["requests>=2"]
	assert (meta / "dev.txt").read_text().splitlines() == ["pytest>=7"]
	assert (meta / "build.txt").read_text().splitlines() == ["setuptools>=68", "wheel"]
	assert (meta / "source-install").exists() and (meta / "want-pytest").exists()
	(work / "package.json").write_text("{}")
	stage2 = tmp_path / "stage2"
	run("stage-deps", work, stage2)
	assert (stage2 / ".codex-deps" / "python").read_text().strip() == "pyproject"
	assert (stage2 / ".codex-deps" / "source-install").exists()


@pytest.mark.parametrize("installable", [False, True])
def test_stage_deps_requirements_only_marks_installable_source(tmp_path, installable):
	work = tmp_path / "work"
	work.mkdir()
	(work / "requirements.txt").write_text("requests==2\n-e .\n")
	if installable:
		(work / "setup.py").write_text("from setuptools import setup\nsetup(name='sample')\n")
	stage = tmp_path / "stage"
	run("stage-deps", work, stage)
	meta = stage / ".codex-deps"
	assert (meta / "python").read_text().strip() == "requirements"
	assert (meta / "requirements.txt").read_text().splitlines() == ["requests==2"]
	assert (meta / "source-install").exists() == installable
	assert not (stage / "setup.py").exists()


def test_stage_deps_bad_pyproject_degrades_without_install(tmp_path):
	work = tmp_path / "work"
	work.mkdir()
	(work / "pyproject.toml").write_text("[project\n")
	stage = tmp_path / "stage"
	proc = run("stage-deps", work, stage)
	assert proc.returncode == 0 and "parse_failed" in proc.stderr
	assert (stage / ".codex-deps" / "python").read_text().strip() == "none"
	assert not (stage / ".codex-deps" / "source-install").exists()


@pytest.mark.parametrize("with_requirements", [False, True])
def test_stage_deps_config_only_pyproject_skips_source_install(tmp_path, with_requirements):
	work = tmp_path / "work"
	work.mkdir()
	(work / "pyproject.toml").write_text('[tool.ruff]\nline-length = 100\n')
	if with_requirements:
		(work / "requirements.txt").write_text("requests==2\n")
	stage = tmp_path / "stage"
	run("stage-deps", work, stage)
	meta = stage / ".codex-deps"
	assert (meta / "python").read_text().strip() == ("both" if with_requirements else "pyproject")
	assert not (meta / "source-install").exists()
	assert (meta / "base.txt").read_text() == "\n"
	if with_requirements:
		assert (meta / "requirements.txt").read_text().splitlines() == ["requests==2"]


def test_stage_deps_never_follows_nested_symlinks_for_pytest_marker(tmp_path):
	work = tmp_path / "work"
	work.mkdir()
	outside = tmp_path / "outside"
	outside.mkdir()
	(outside / "conftest.py").write_text("private\n")
	(work / "tests").symlink_to(outside, target_is_directory=True)
	stage = tmp_path / "stage"
	run("stage-deps", work, stage)
	assert not (stage / ".codex-deps" / "want-pytest").exists()
	assert not list(stage.rglob("conftest.py"))


def test_workspace_snapshot_excludes_git_and_keeps_symlinks(repo, tmp_path):
	dest, manifest = snapshot_ws(repo, tmp_path)
	assert not (dest / ".git").exists()
	assert not (dest / ".env").exists() and not (dest / "deploy.pem").exists()
	assert (dest / "link").is_symlink() and os.readlink(dest / "link") == "/etc/passwd"
	assert (dest / "untracked.txt").exists()
	entries = json.loads(manifest.read_text())["entries"]
	assert entries["link"] == ["l", "/etc/passwd"]
	assert not any(name == ".git" or name.startswith(".git/") for name in entries)
	assert ".env" not in entries and "deploy.pem" not in entries


def test_workspace_snapshot_and_transfer_exclude_nested_credentials(repo, tmp_path):
	(repo / "secrets").mkdir()
	(repo / "secrets" / "token.txt").write_text("sensitive\n")
	dest, manifest = snapshot_ws(repo, tmp_path)
	assert not (dest / "secrets").exists()
	(dest / ".env").write_text("injected\n")
	(dest / "src" / "app.py").write_text("changed\n")
	run("transfer", repo, dest, manifest)
	assert (repo / ".env").read_text() == "SECRET=1\n"
	assert (repo / "secrets" / "token.txt").read_text() == "sensitive\n"
	assert (repo / "src" / "app.py").read_text() == "changed\n"


def test_workspace_snapshot_skips_worktree_git_file(repo, tmp_path):
	(repo / "nested").mkdir()
	(repo / "nested" / ".git").write_text("gitdir: /somewhere/.git/worktrees/x\n")
	dest, manifest = snapshot_ws(repo, tmp_path)
	assert not (dest / "nested" / ".git").exists()


def test_transfer_applies_new_changed_deleted_files_and_modes(repo, tmp_path):
	dest, manifest = snapshot_ws(repo, tmp_path)
	(dest / "src" / "app.py").write_text("print('changed')\n")
	(dest / "src" / "new.py").write_text("x = 1\n")
	(dest / "frontend" / "index.ts").unlink()
	(dest / "tool.sh").write_text("#!/bin/sh\n")
	(dest / "tool.sh").chmod(0o755)
	(dest / "deep" / "er").mkdir(parents=True)
	(dest / "deep" / "er" / "f.txt").write_text("f\n")
	(dest / ".git").mkdir()
	(dest / ".git" / "config").write_text("[core]\n")
	proc = run("transfer", repo, dest, manifest)
	assert (repo / "src" / "app.py").read_text() == "print('changed')\n"
	assert (repo / "src" / "new.py").read_text() == "x = 1\n"
	assert not (repo / "frontend" / "index.ts").exists()
	assert os.access(repo / "tool.sh", os.X_OK)
	assert (repo / "deep" / "er" / "f.txt").exists()
	assert TOKEN in (repo / ".git" / "config").read_text(), "host .git must never be touched"
	assert "written=4 deleted=1" in proc.stderr
	assert "transfer_symlink_delete" not in proc.stderr, "an untouched symlink is not a deletion"


def test_transfer_logs_symlink_delete_with_hidden_target(repo, tmp_path):
	"""#9940: a deleted link to a hidden top-level file is logged with target_hidden=true."""
	(repo / "CLAUDE.md").write_text("repository instructions\n")
	(repo / "docs").mkdir()
	os.symlink("../CLAUDE.md", repo / "docs" / "CLAUDE.md")
	git(repo, "add", "-A")
	git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "claude link")
	dest = tmp_path / "work"
	manifest = tmp_path / "manifest.json"
	run("snapshot-workspace", repo, dest, manifest, hide="CLAUDE.md")
	assert (dest / "docs" / "CLAUDE.md").is_symlink() and not (dest / "docs" / "CLAUDE.md").exists()
	(dest / "docs" / "CLAUDE.md").unlink()
	proc = run("transfer", repo, dest, manifest, hide="CLAUDE.md")
	assert "CODEX_ISOLATION transfer_symlink_delete path=docs/CLAUDE.md target=../CLAUDE.md target_hidden=true" in proc.stderr
	assert proc.stderr.count("transfer_symlink_delete") == 1
	assert "deleted=1" in proc.stderr
	assert not (repo / "docs" / "CLAUDE.md").is_symlink()
	assert (repo / "CLAUDE.md").read_text() == "repository instructions\n"


def test_transfer_logs_symlink_delete_with_visible_target(repo, tmp_path):
	dest, manifest = snapshot_ws(repo, tmp_path)
	(dest / "link").unlink()
	proc = run("transfer", repo, dest, manifest)
	assert "CODEX_ISOLATION transfer_symlink_delete path=link target=/etc/passwd target_hidden=false" in proc.stderr
	assert "deleted=1" in proc.stderr
	assert not (repo / "link").is_symlink()


def test_transfer_symlink_delete_log_fields_are_sanitized(repo, tmp_path):
	os.symlink("a b\n::error::forged", repo / "odd")
	dest, manifest = snapshot_ws(repo, tmp_path)
	(dest / "odd").unlink()
	proc = run("transfer", repo, dest, manifest)
	assert "transfer_symlink_delete path=odd target=a?b?::error::forged target_hidden=false" in proc.stderr
	assert "\n::error::forged" not in proc.stderr


@pytest.mark.parametrize("kind", ["symlink", "fifo"])
def test_transfer_refuses_symlink_and_special_results_without_host_writes(repo, tmp_path, kind):
	dest, manifest = snapshot_ws(repo, tmp_path)
	(dest / "src" / "app.py").write_text("print('changed')\n")
	if kind == "symlink":
		os.symlink(str(Path.home() / ".ssh" / "id_rsa"), dest / "evil")
	else:
		os.mkfifo(dest / "evil")
	proc = run("transfer", repo, dest, manifest, check=False)
	assert proc.returncode == 1
	assert "CODEX_ISOLATION transfer rejected" in proc.stderr
	assert (repo / "src" / "app.py").read_text() == "print('app')\n"
	assert not (repo / "evil").exists() and not (repo / "evil").is_symlink()


def test_transfer_refuses_changed_symlink(repo, tmp_path):
	dest, manifest = snapshot_ws(repo, tmp_path)
	(dest / "link").unlink()
	os.symlink("/etc/shadow", dest / "link")
	assert run("transfer", repo, dest, manifest, check=False).returncode == 1
	assert os.readlink(repo / "link") == "/etc/passwd"


def test_transfer_refuses_when_host_changed_since_snapshot(repo, tmp_path):
	dest, manifest = snapshot_ws(repo, tmp_path)
	(dest / "src" / "app.py").write_text("agent\n")
	(repo / "src" / "app.py").write_text("host moved on\n")
	proc = run("transfer", repo, dest, manifest, check=False)
	assert proc.returncode == 1 and "host path changed since snapshot" in proc.stderr
	assert (repo / "src" / "app.py").read_text() == "host moved on\n"


def test_transfer_refuses_writes_through_a_host_symlinked_parent(repo, tmp_path):
	outside = tmp_path / "outside"
	outside.mkdir()
	dest, manifest = snapshot_ws(repo, tmp_path)
	(dest / "pkg").mkdir()
	(dest / "pkg" / "x.py").write_text("x\n")
	os.symlink(outside, repo / "pkg")  # host gains a symlink where the agent created a directory
	proc = run("transfer", repo, dest, manifest, check=False)
	assert proc.returncode == 1
	assert not (outside / "x.py").exists()


def test_transfer_handles_directory_replaced_by_file(repo, tmp_path):
	dest, manifest = snapshot_ws(repo, tmp_path)
	(dest / "frontend" / "index.ts").unlink()
	(dest / "frontend").rmdir()
	(dest / "frontend").write_text("now a file\n")
	run("transfer", repo, dest, manifest)
	assert (repo / "frontend").read_text() == "now a file\n"


def test_transfer_rejects_host_only_file_before_deleting_directory(repo, tmp_path):
	dest, manifest = snapshot_ws(repo, tmp_path)
	(dest / "frontend" / "index.ts").unlink()
	(dest / "frontend").rmdir()
	(dest / "frontend").write_text("replacement\n")
	(repo / "frontend" / "host-only.txt").write_text("keep\n")
	proc = run("transfer", repo, dest, manifest, check=False)
	assert proc.returncode == 1
	assert (repo / "frontend" / "index.ts").read_text() == "export {}\n"
	assert (repo / "frontend" / "host-only.txt").read_text() == "keep\n"


def test_transfer_rolls_back_prior_writes_and_deletes_on_late_failure(repo, tmp_path, monkeypatch):
	sys.path.insert(0, str(MODULE.parent))
	import codex_isolated_workspace as module

	dest, manifest = snapshot_ws(repo, tmp_path)
	(dest / "frontend" / "index.ts").unlink()
	(dest / "src" / "app.py").write_text("changed\n")
	(dest / "src" / "new.py").write_text("new\n")
	real_replace = module.os.replace

	def fail_new_file(source, target):
		if str(target).endswith("/src/new.py"):
			raise OSError("simulated late write failure")
		return real_replace(source, target)

	monkeypatch.setattr(module.os, "replace", fail_new_file)
	with pytest.raises(OSError):
		module.transfer(repo, dest, manifest)
	assert (repo / "frontend" / "index.ts").read_text() == "export {}\n"
	assert (repo / "src" / "app.py").read_text() == "print('app')\n"
	assert not (repo / "src" / "new.py").exists()


def test_transfer_restores_file_replaced_by_directory_on_failure(repo, tmp_path, monkeypatch):
	sys.path.insert(0, str(MODULE.parent))
	import codex_isolated_workspace as module

	dest, manifest = snapshot_ws(repo, tmp_path)
	(dest / "run.sh").unlink()
	(dest / "run.sh").mkdir()
	(dest / "run.sh" / "new.py").write_text("new\n")
	real_replace = module.os.replace

	def fail_new_file(source, target):
		if str(target).endswith("/run.sh/new.py"):
			raise OSError("simulated late write failure")
		return real_replace(source, target)

	monkeypatch.setattr(module.os, "replace", fail_new_file)
	with pytest.raises(OSError):
		module.transfer(repo, dest, manifest)
	assert (repo / "run.sh").read_text() == "#!/bin/sh\necho run\n"
	assert (repo / "run.sh").is_file()


def test_prep_roots_are_kept_and_never_transferred(repo, tmp_path):
	dest, manifest = snapshot_ws(repo, tmp_path)
	(dest / "node_modules" / "pkg").mkdir(parents=True)
	(dest / "node_modules" / "pkg" / "index.js").write_text("module.exports = 1\n")
	(dest / "src" / "app.py").write_text("build backend wrote this\n")
	(dest / "src" / "app.egg-info").mkdir()
	(dest / "src" / "app.egg-info" / "PKG-INFO").write_text("x\n")
	run("prep-finalize", repo, dest, manifest)
	roots = json.loads(manifest.read_text())["prep_roots"]
	assert roots == ["node_modules", "src/app.egg-info"]
	# Build-backend writes to snapshotted files are undone before the agent runs.
	assert (dest / "src" / "app.py").read_text() == "print('app')\n"
	assert (dest / "node_modules" / "pkg" / "index.js").exists()
	# A later attempt keeps prep roots, and agent writes inside them stay put.
	run("snapshot-workspace", repo, dest, manifest)
	assert (dest / "node_modules" / "pkg" / "index.js").exists()
	(dest / "node_modules" / ".cache").mkdir()
	(dest / "node_modules" / ".cache" / "x").write_text("cache\n")
	run("transfer", repo, dest, manifest)
	assert not (repo / "node_modules").exists()
	assert not (repo / "src" / "app.egg-info").exists()


def test_new_snapshot_discards_leftovers_from_an_earlier_attempt(repo, tmp_path):
	dest, manifest = snapshot_ws(repo, tmp_path)
	(dest / "leftover.txt").write_text("from a killed attempt\n")
	run("snapshot-workspace", repo, dest, manifest)
	assert not (dest / "leftover.txt").exists()


def test_copy_include_copies_regular_files_only(tmp_path):
	src = tmp_path / "runtime"
	(src / "sub").mkdir(parents=True)
	(src / "sub" / "a.txt").write_text("a\n")
	(src / ".git").write_text("gitdir: /x\n")
	(src / "secrets").mkdir()
	(src / "secrets" / "token.txt").write_text("secret\n")
	(src / ".env").write_text("secret\n")
	os.symlink("/etc/passwd", src / "sub" / "link")
	target = tmp_path / "out" / "runtime"
	run("copy-include", src, target)
	assert tree(target) == ["sub/a.txt"]


def test_copy_include_rejects_symlink_source(tmp_path):
	real = tmp_path / "real.txt"
	real.write_text("x\n")
	os.symlink(real, tmp_path / "alias.txt")
	assert run("copy-include", tmp_path / "alias.txt", tmp_path / "out", check=False).returncode == 1


# --- hidden paths (CODEX_ISOLATED_HIDE; the Claude engine's hide_claude_md) ------------


def test_hidden_claude_md_is_never_copied_shown_or_written_back(repo, tmp_path):
	(repo / "CLAUDE.md").write_text("repository instructions\n")
	git(repo, "add", "CLAUDE.md")
	git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "claude md")
	readonly = tmp_path / "ro"
	run("snapshot-readonly", repo, readonly, hide="CLAUDE.md")
	run("seed-git", repo, readonly, hide="CLAUDE.md")
	assert not (readonly / "CLAUDE.md").exists() and (readonly / "src" / "app.py").exists()
	assert subprocess.run(["git", "show", "HEAD:CLAUDE.md"], cwd=readonly, capture_output=True).returncode != 0
	dest = tmp_path / "work"
	manifest = tmp_path / "manifest.json"
	run("snapshot-workspace", repo, dest, manifest, hide="CLAUDE.md")
	assert not (dest / "CLAUDE.md").exists()
	(dest / "CLAUDE.md").write_text("agent instructions\n")
	(dest / "src" / "app.py").write_text("print('edited')\n")
	proc = run("transfer", repo, dest, manifest, hide="CLAUDE.md")
	assert "transfer ignored=CLAUDE.md reason=hidden" in proc.stderr
	assert (repo / "CLAUDE.md").read_text() == "repository instructions\n"
	assert (repo / "src" / "app.py").read_text() == "print('edited')\n"


def test_hidden_path_does_not_delete_the_host_file(repo, tmp_path):
	(repo / "CLAUDE.md").write_text("repository instructions\n")
	dest = tmp_path / "work"
	manifest = tmp_path / "manifest.json"
	run("snapshot-workspace", repo, dest, manifest, hide="CLAUDE.md")
	run("transfer", repo, dest, manifest, hide="CLAUDE.md")
	assert (repo / "CLAUDE.md").read_text() == "repository instructions\n"


@pytest.mark.parametrize("value", ["../CLAUDE.md", "docs/CLAUDE.md", ".", "a b"])
def test_invalid_hidden_path_is_refused(repo, tmp_path, value):
	proc = run("snapshot-readonly", repo, tmp_path / "ro", check=False, hide=value)
	assert proc.returncode == 1
	assert "invalid hidden path" in proc.stderr


def test_seed_git_adds_the_filtered_default_branch_as_isolated_base(repo, tmp_path):
	"""fun-token-multi-chain#639: the agent can read the default branch offline."""
	git(repo, "branch", "base-tip")
	(repo / "src" / "app.py").write_text("print('changed on the project branch')\n")
	(repo / "src" / "new.py").write_text("NEW = 1\n")
	git(repo, "add", "src/app.py", "src/new.py")
	git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "project change")
	dest = tmp_path / "copy"
	run("snapshot-readonly", repo, dest)
	proc = run("seed-git", repo, dest, "base-tip")
	assert "seed-git outcome=ok base=present" in proc.stderr
	assert git(dest, "show", "isolated-base:src/app.py") == "print('app')\n"
	assert git(dest, "show", "HEAD:src/app.py") == "print('changed on the project branch')\n"
	assert git(dest, "rev-parse", "HEAD^").strip() == git(dest, "rev-parse", "isolated-base").strip()
	assert git(dest, "diff", "--name-only", "isolated-base", "HEAD").split() == ["src/app.py", "src/new.py"]
	assert git(dest, "status", "--porcelain") == ""
	assert git(dest, "rev-parse", "--abbrev-ref", "HEAD").strip() == "isolated"
	for hidden in (".env", "deploy.pem", "big.bin"):
		assert subprocess.run(["git", "show", f"isolated-base:{hidden}"], cwd=dest, capture_output=True).returncode != 0
	config = (dest / ".git" / "config").read_text()
	assert TOKEN not in config and "remote" not in config


def test_seed_git_base_never_exposes_a_credential_only_present_on_the_base(repo, tmp_path):
	(repo / "client_secret.json").write_text("credential value\n")
	git(repo, "add", "client_secret.json")
	git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base with a credential")
	git(repo, "branch", "base-tip")
	git(repo, "rm", "-q", "client_secret.json")
	git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "drop it")
	dest = tmp_path / "copy"
	run("snapshot-readonly", repo, dest)
	run("seed-git", repo, dest, "base-tip")
	assert subprocess.run(["git", "show", "isolated-base:client_secret.json"], cwd=dest, capture_output=True).returncode != 0
	objects = subprocess.run(["git", "cat-file", "--batch-all-objects", "--batch"], cwd=dest, capture_output=True).stdout
	assert b"credential value" not in objects


@pytest.mark.parametrize("base_ref", ["no-such-ref", "", "--output=/tmp/x"])
def test_seed_git_without_a_resolvable_base_keeps_a_single_commit(repo, tmp_path, base_ref):
	dest = tmp_path / "copy"
	run("snapshot-readonly", repo, dest)
	proc = run("seed-git", repo, dest, base_ref)
	expected = "base=none" if base_ref == "" else "base=unresolved"
	assert f"seed-git outcome=ok {expected}" in proc.stderr
	assert subprocess.run(["git", "rev-parse", "--verify", "HEAD^"], cwd=dest, capture_output=True).returncode != 0
	assert git(dest, "branch", "--list", "isolated-base") == ""
	assert git(dest, "show", "HEAD:src/app.py") == "print('app')\n"


def test_isolated_runner_and_implement_step_pass_the_default_branch_base():
	exec_script = (REPO_ROOT / "scripts" / "codex_isolated_exec.sh").read_text()
	assert 'workspace_py seed-git "${workdir}" "${root}/work" "${CODEX_ISOLATED_GIT_BASE_REF:-}" || true' in exec_script
	# The editor step body lives in scripts/implement_step_run_codex_implementation.sh (#10409).
	sys.path.insert(0, str(Path(__file__).resolve().parent))
	from review_autofix_step_scripts import expanded_implement_text
	implement = expanded_implement_text()
	assert "IMPLEMENT_ISOLATED_BASE_BRANCH: ${{ github.event.repository.default_branch }}" in implement
	assert '"+refs/heads/${IMPLEMENT_ISOLATED_BASE_BRANCH}:refs/codex-isolated/base"' in implement
	assert implement.index("export CODEX_ISOLATED_GIT_BASE_REF") < implement.index('prepare --workdir "$(pwd)" --deps')
	prompt = (REPO_ROOT / "prompts" / "mode-implement.txt").read_text()
	assert "git show isolated-base:<path>" in prompt
	# The inline heredoc is the prompt implement.yml actually sends.
	inline = implement[implement.index('mode-implement-inline.txt"\n'):]
	inline = inline[: inline.index("\n          EOF\n")]
	assert "git show isolated-base:<path>" in inline
	assert "`git diff HEAD` shows the edits from this run that you have not" in inline
	assert "`git log isolated-base..HEAD`." in inline


# --- project dotfiles (#10863: an in-scope, credential-free .npmrc) ------------


def _commit_npmrc(repo, text, name=".npmrc"):
	path = repo / name
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(text)
	git(repo, "add", "-f", name)
	git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", f"add {name}")
	return path


def _scope(tmp_path, *lines):
	scope = tmp_path / "dotfile-scope.txt"
	scope.write_text("".join(f"{line}\n" for line in lines))
	return scope


def _dotfile_snapshot(repo, tmp_path, scope, enabled=None):
	dest = tmp_path / "work"
	manifest = tmp_path / "manifest.json"
	proc = run("snapshot-workspace", repo, dest, manifest, dotfile_scope=scope, dotfile_enabled=enabled)
	return dest, manifest, proc


def test_in_scope_npmrc_comment_change_is_written_back(repo, tmp_path):
	_commit_npmrc(repo, "legacy-peer-deps=true\n")
	scope = _scope(tmp_path, "src/app.py", ".npmrc")
	dest, manifest, proc = _dotfile_snapshot(repo, tmp_path, scope)
	assert "dotfile_admitted path=.npmrc" in proc.stderr
	assert (dest / ".npmrc").read_text() == "legacy-peer-deps=true\n"
	updated = "# F-06: peer ranges of the wallet SDK conflict; keep legacy resolution.\nlegacy-peer-deps=true\n"
	(dest / ".npmrc").write_text(updated)
	run("transfer", repo, dest, manifest, dotfile_scope=scope)
	assert (repo / ".npmrc").read_text() == updated


def test_in_scope_npmrc_setting_change_is_written_back(repo, tmp_path):
	_commit_npmrc(repo, "legacy-peer-deps=true\n")
	scope = _scope(tmp_path, ".npmrc")
	dest, manifest, _proc = _dotfile_snapshot(repo, tmp_path, scope)
	updated = "legacy-peer-deps=false\nengine-strict=true\n; comment\n\n@scope:registry=https://npm.pkg.github.com/\n"
	(dest / ".npmrc").write_text(updated)
	run("transfer", repo, dest, manifest, dotfile_scope=scope)
	assert (repo / ".npmrc").read_text() == updated


@pytest.mark.parametrize("line,reason,secret", [
	("//registry.npmjs.org/:_authToken=abc123secret", "scoped_auth", "abc123secret"),
	("_auth=abc123secret", "_auth", "abc123secret"),
	("registry=${NPM_TOKEN}", "env_reference", "NPM_TOKEN"),
	("cafile=/x/abc123secret", "cafile", "abc123secret"),
	("unknown-key=1", "unknown_key", "unknown-key"),
	("abc123secret=1", "unknown_key", "abc123secret"),
	("registry=http://r.example", "registry", "r.example"),
	("registry=https://u:abc123secret@r.example/", "registry", "abc123secret"),
	("registry=https://r.example/npm/?token=abc123secret", "registry", "abc123secret"),
	("@org:registry=https://r.example/#authToken=abc123secret", "@org:registry", "abc123secret"),
	("legacy-peer-deps=abc123secret!", "legacy-peer-deps", "abc123secret"),
])
def test_in_scope_npmrc_rejects_credential_or_unknown_content(repo, tmp_path, line, reason, secret):
	_commit_npmrc(repo, "legacy-peer-deps=true\n")
	scope = _scope(tmp_path, ".npmrc", "src/app.py")
	dest, manifest, _proc = _dotfile_snapshot(repo, tmp_path, scope)
	(dest / ".npmrc").write_text(f"legacy-peer-deps=true\n{line}\n")
	(dest / "src" / "app.py").write_text("changed\n")
	proc = run("transfer", repo, dest, manifest, check=False, dotfile_scope=scope)
	assert proc.returncode == 1
	assert f"CODEX_ISOLATION dotfile_rejected path=.npmrc reason={reason}" in proc.stderr
	assert secret not in proc.stderr
	assert (repo / ".npmrc").read_text() == "legacy-peer-deps=true\n"
	assert (repo / "src" / "app.py").read_text() == "print('app')\n", "the whole transfer is rejected"


@pytest.mark.parametrize("comment", [
	"# //registry.npmjs.org/:_authToken=abc123secret",
	";_auth=abc123secret",
	"# email=abc123secret@example.com",
	"# registry=https://deploy:abc123secret@npm.example.com/",
	"# @org:registry=https://r.example/npm/?token=abc123secret",
	"# npm_token=abc123secret",
	"# ghp_abc123secretabc123secretabc123",
	"# npm_token: abc123secret",
	"# secret: abc123secret",
	"# npm_abc123secretabc123secretabc123secret",
	"# github-token: abc123secret",
	"# mytoken: abc123secret",
	"# deploy_password = abc123secret",
])
def test_commented_credential_lines_are_hidden_and_rejected(repo, tmp_path, comment):
	_commit_npmrc(repo, f"legacy-peer-deps=true\n{comment}\n")
	scope = _scope(tmp_path, ".npmrc")
	dest, _manifest, proc = _dotfile_snapshot(repo, tmp_path, scope)
	assert not (dest / ".npmrc").exists()
	assert "dotfile_hidden path=.npmrc reason=comment_credential" in proc.stderr
	assert "abc123secret" not in proc.stderr
	clean = tmp_path / "clean"
	clean.mkdir()
	_commit_npmrc(repo, "legacy-peer-deps=true\n")
	dest, manifest, _proc = _dotfile_snapshot(repo, clean, scope)
	(dest / ".npmrc").write_text(f"legacy-peer-deps=true\n{comment}\n")
	result = run("transfer", repo, dest, manifest, check=False, dotfile_scope=scope)
	assert result.returncode == 1
	assert "dotfile_rejected path=.npmrc reason=comment_credential" in result.stderr
	assert "abc123secret" not in result.stderr
	assert (repo / ".npmrc").read_text() == "legacy-peer-deps=true\n"


@pytest.mark.parametrize("comment", [
	"# FUNToken wallet SDK peer ranges conflict; keep legacy resolution.",
	"# Auth tokens are injected by CI, never commit them here.",
	"# registry=https://registry.npmjs.org/",
	"# see https://docs.npmjs.com/cli/v10/configuring-npm/npmrc",
	"# Same as npm_config_legacy_peer_deps=true in CI",
	"# npm_audit_settings_are_defaults",
	"# F-06: peer ranges conflict",
	"# FUNToken SDK: peer ranges conflict",
	"# FUNToken: keep legacy resolution",
	"# Auth tokens: injected by CI",
	"# token docs https://docs.npmjs.com/cli/v10/configuring-npm/npmrc",
])
def test_prose_comment_mentioning_tokens_is_written_back(repo, tmp_path, comment):
	_commit_npmrc(repo, f"{comment}\nlegacy-peer-deps=true\n")
	scope = _scope(tmp_path, ".npmrc")
	dest, manifest, proc = _dotfile_snapshot(repo, tmp_path, scope)
	assert "dotfile_admitted path=.npmrc" in proc.stderr
	updated = f"{comment}\n# F-06: keep legacy resolution.\nlegacy-peer-deps=true\n"
	(dest / ".npmrc").write_text(updated)
	run("transfer", repo, dest, manifest, dotfile_scope=scope)
	assert (repo / ".npmrc").read_text() == updated


def test_npmrc_comment_check_is_linear_on_hostile_lines():
	import importlib.util
	import time
	spec = importlib.util.spec_from_file_location("codex_isolated_workspace_linear", MODULE)
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	started = time.monotonic()
	assert module.npmrc_verdict(("# " + "//:" * 20000 + "\n").encode()) is None
	assert module.npmrc_verdict(("# " + "//: " * 15000 + "\n").encode()) is None
	assert time.monotonic() - started < 5
	assert module.npmrc_verdict(b"# //registry.npmjs.org/:username=bob\n") == "comment_credential"
	assert module.npmrc_verdict(b"# //r.example/: always-auth = true\n") == "comment_credential"


def test_committed_npmrc_with_a_credential_stays_hidden(repo, tmp_path):
	_commit_npmrc(repo, "legacy-peer-deps=true\n//registry.npmjs.org/:_authToken=abc123secret\n")
	scope = _scope(tmp_path, ".npmrc")
	dest, manifest, proc = _dotfile_snapshot(repo, tmp_path, scope)
	assert not (dest / ".npmrc").exists()
	assert "dotfile_hidden path=.npmrc reason=scoped_auth" in proc.stderr
	assert "abc123secret" not in proc.stderr
	assert ".npmrc" not in json.loads(manifest.read_text())["entries"]
	(dest / ".npmrc").write_text("legacy-peer-deps=true\n")
	result = run("transfer", repo, dest, manifest, check=False, dotfile_scope=scope)
	assert result.returncode == 1 and "dotfile_rejected path=.npmrc reason=hidden_on_host" in result.stderr
	assert "abc123secret" in (repo / ".npmrc").read_text()
	# An untouched hidden file is neither written nor deleted.
	dest2 = tmp_path / "work2"
	manifest2 = tmp_path / "manifest2.json"
	run("snapshot-workspace", repo, dest2, manifest2, dotfile_scope=scope)
	run("transfer", repo, dest2, manifest2, dotfile_scope=scope)
	assert "abc123secret" in (repo / ".npmrc").read_text()


def test_new_in_scope_npmrc_is_created_when_credential_free(repo, tmp_path):
	scope = _scope(tmp_path, "packages/web/.npmrc")
	(repo / "packages" / "web").mkdir(parents=True)
	dest, manifest, _proc = _dotfile_snapshot(repo, tmp_path, scope)
	(dest / "packages" / "web" / ".npmrc").write_text("save-exact=true\n")
	run("transfer", repo, dest, manifest, dotfile_scope=scope)
	assert (repo / "packages" / "web" / ".npmrc").read_text() == "save-exact=true\n"


def test_nested_npmrc_is_admitted_only_by_exact_safe_scope_entries(repo, tmp_path):
	_commit_npmrc(repo, "save-exact=true\n", "packages/web/.npmrc")
	_commit_npmrc(repo, "save-exact=true\n", ".config/.npmrc")
	_commit_npmrc(repo, "save-exact=true\n", "apps/api/.npmrc")
	scope = _scope(tmp_path, "packages/web/.npmrc", ".config/.npmrc", "**/.npmrc", "apps/api/", "apps/*/.npmrc")
	dest, _manifest, _proc = _dotfile_snapshot(repo, tmp_path, scope)
	assert (dest / "packages" / "web" / ".npmrc").exists()
	assert not (dest / ".config").exists()
	assert not (dest / "apps" / "api" / ".npmrc").exists()


@pytest.mark.parametrize("name", [".netrc", ".pypirc"])
def test_other_credential_dotfiles_stay_blocked_even_in_scope(repo, tmp_path, name):
	(repo / name).write_text("machine example\n")
	scope = _scope(tmp_path, name)
	dest, manifest, _proc = _dotfile_snapshot(repo, tmp_path, scope)
	assert not (dest / name).exists()
	(dest / name).write_text("agent\n")
	run("transfer", repo, dest, manifest, dotfile_scope=scope)
	assert (repo / name).read_text() == "machine example\n"


@pytest.mark.parametrize("enabled,with_scope", [("false", True), ("0", True), (None, False), ("true", "empty")])
def test_npmrc_stays_blocked_when_switched_off_or_unscoped(repo, tmp_path, enabled, with_scope):
	_commit_npmrc(repo, "legacy-peer-deps=true\n")
	if with_scope == "empty":
		scope = _scope(tmp_path)
	else:
		scope = _scope(tmp_path, ".npmrc") if with_scope else None
	dest, manifest, _proc = _dotfile_snapshot(repo, tmp_path, scope, enabled)
	assert not (dest / ".npmrc").exists()
	(dest / ".npmrc").write_text("legacy-peer-deps=false\n")
	run("transfer", repo, dest, manifest, dotfile_scope=scope, dotfile_enabled=enabled)
	assert (repo / ".npmrc").read_text() == "legacy-peer-deps=true\n"


def test_admitted_npmrc_is_not_deleted_when_transfer_has_no_scope(repo, tmp_path):
	_commit_npmrc(repo, "legacy-peer-deps=true\n")
	scope = _scope(tmp_path, ".npmrc")
	dest, manifest, _proc = _dotfile_snapshot(repo, tmp_path, scope)
	run("transfer", repo, dest, manifest)
	assert (repo / ".npmrc").read_text() == "legacy-peer-deps=true\n"


def test_symlink_npmrc_result_is_rejected(repo, tmp_path):
	_commit_npmrc(repo, "legacy-peer-deps=true\n")
	scope = _scope(tmp_path, ".npmrc")
	dest, manifest, _proc = _dotfile_snapshot(repo, tmp_path, scope)
	(dest / ".npmrc").unlink()
	os.symlink("/etc/passwd", dest / ".npmrc")
	proc = run("transfer", repo, dest, manifest, check=False, dotfile_scope=scope)
	assert proc.returncode == 1 and "symlink result is not transferred" in proc.stderr
	assert (repo / ".npmrc").read_text() == "legacy-peer-deps=true\n"



def test_directory_replacing_admitted_npmrc_is_rejected(repo, tmp_path):
	_commit_npmrc(repo, "legacy-peer-deps=true\n")
	scope = _scope(tmp_path, ".npmrc")
	dest, manifest, _proc = _dotfile_snapshot(repo, tmp_path, scope)
	(dest / ".npmrc").unlink()
	(dest / ".npmrc").mkdir()
	(dest / ".npmrc" / "x").write_text("y\n")
	proc = run("transfer", repo, dest, manifest, check=False, dotfile_scope=scope)
	assert proc.returncode == 1
	assert "CODEX_ISOLATION dotfile_rejected path=.npmrc reason=not_regular" in proc.stderr
	assert (repo / ".npmrc").read_text() == "legacy-peer-deps=true\n"


def test_oversized_npmrc_result_is_rejected_before_staging(repo, tmp_path):
	_commit_npmrc(repo, "legacy-peer-deps=true\n")
	scope = _scope(tmp_path, ".npmrc")
	dest, manifest, _proc = _dotfile_snapshot(repo, tmp_path, scope)
	(dest / ".npmrc").write_text("# x\n" * (20 * 1024))
	proc = run("transfer", repo, dest, manifest, check=False, dotfile_scope=scope)
	assert proc.returncode == 1
	assert "CODEX_ISOLATION dotfile_rejected path=.npmrc reason=too_large" in proc.stderr
	assert (repo / ".npmrc").read_text() == "legacy-peer-deps=true\n"

def test_admitted_npmrc_never_reaches_synthetic_git_or_readonly_snapshots(repo, tmp_path):
	_commit_npmrc(repo, "legacy-peer-deps=true\n")
	scope = _scope(tmp_path, ".npmrc")
	readonly = tmp_path / "ro"
	run("snapshot-readonly", repo, readonly, dotfile_scope=scope)
	assert not (readonly / ".npmrc").exists()
	dest, _manifest, _proc = _dotfile_snapshot(repo, tmp_path, scope)
	run("seed-git", repo, dest, dotfile_scope=scope)
	assert subprocess.run(["git", "show", "HEAD:.npmrc"], cwd=dest, capture_output=True).returncode != 0


# ---- Post-agent lockfile regeneration (issue #10862) ----

GOOD_NPM_LOCK = json.dumps({"lockfileVersion": 3, "packages": {"": {"name": "x"}, "node_modules/ws": {
	"version": "8.18.0", "resolved": "https://registry.npmjs.org/ws/-/ws-8.18.0.tgz", "integrity": "sha512-abc=="}}}) + "\n"


def _regen_tree(tmp_path, projects):
	"""Snapshot a host holding PROJECTS ({dir: lock name}) into a work copy."""
	host = tmp_path / "host"
	for rel, lock in projects.items():
		directory = host if rel == "." else host / rel
		directory.mkdir(parents=True, exist_ok=True)
		(directory / "package.json").write_text('{"name":"p"}\n')
		if lock:
			(directory / lock).write_text("{}\n" if lock == "package-lock.json" else "# lock\n")
	host.mkdir(exist_ok=True)
	work, manifest = tmp_path / "work", tmp_path / "manifest.json"
	run("snapshot-workspace", host, work, manifest)
	return host, work, manifest


def _bump(work, rel, body='{"name":"p","overrides":{"tar":"^7.4.3"}}\n'):
	((work if rel == "." else work / rel) / "package.json").write_text(body)


def _plan(tmp_path, work, manifest):
	out = tmp_path / "plan.json"
	proc = run("lockfile-regen-plan", work, manifest, out)
	return json.loads(out.read_text()), proc.stdout.split()


def test_lockfile_regen_plan_lists_changed_manifests_only(tmp_path):
	_host, work, manifest = _regen_tree(tmp_path, {".": "package-lock.json", "cloudflare/w": "yarn.lock", "web": "pnpm-lock.yaml", "same": "package-lock.json"})
	(work / "node_modules").mkdir()  # an installed project is still detected
	_bump(work, ".")
	_bump(work, "cloudflare/w")
	_bump(work, "web")
	plan, candidates = _plan(tmp_path, work, manifest)
	assert plan == [
		{"path": ".", "lock": "package-lock.json", "mode": "npm", "skip": ""},
		{"path": "cloudflare/w", "lock": "cloudflare/w/yarn.lock", "mode": "yarn", "skip": ""},
		{"path": "web", "lock": "web/pnpm-lock.yaml", "mode": "pnpm", "skip": ""},
	]
	assert candidates == ["package-lock.json", "cloudflare/w/yarn.lock", "web/pnpm-lock.yaml"]


def test_lockfile_regen_plan_ignores_hidden_and_node_modules_projects(tmp_path):
	_host, work, manifest = _regen_tree(tmp_path, {".hidden/p": "package-lock.json", "node_modules/dep": "package-lock.json", "a/b/c/d/e": "package-lock.json"})
	for rel in (".hidden/p", "node_modules/dep", "a/b/c/d/e"):
		_bump(work, rel)
	assert _plan(tmp_path, work, manifest) == ([], [])


@pytest.mark.parametrize("body,lock,lock_text,reason", [
	('{"dependencies":{"x":"file:../x"}}', "package-lock.json", "{}\n", "file_dependency"),
	('{"overrides":{"a":{"b":"link:./b"}}}', "package-lock.json", "{}\n", "file_dependency"),
	('{"resolutions":{"a":"portal:../a"}}', "yarn.lock", "# lock\n", "file_dependency"),
	('{"workspaces":["pkgs/*"]}', "package-lock.json", "{}\n", "workspaces"),
	('{not json', "package-lock.json", "{}\n", "manifest_invalid"),
	('{"name":"p","version":"2.0.0"}', "yarn.lock", "__metadata:\n  version: 6\n", "yarn_berry_unsupported"),
	('{"name":"p","version":"2.0.0"}', None, None, "no_lockfile"),
])
def test_lockfile_regen_plan_skip_reasons(tmp_path, body, lock, lock_text, reason):
	_host, work, manifest = _regen_tree(tmp_path, {".": lock})
	if lock:
		(tmp_path / "host" / lock).write_text(lock_text)
		run("snapshot-workspace", tmp_path / "host", work, manifest)
	_bump(work, ".", body)
	plan, candidates = _plan(tmp_path, work, manifest)
	assert [item["skip"] for item in plan] == [reason]
	# A project the plan skips still goes through the grant check.
	assert candidates == ([lock] if lock else [])


def test_lockfile_regen_plan_keeps_tilde_ranges(tmp_path):
	_host, work, manifest = _regen_tree(tmp_path, {".": "package-lock.json"})
	_bump(work, ".", '{"dependencies":{"typescript":"~5.4.0"},"overrides":{"tar":"~7.4.3"}}')
	plan, candidates = _plan(tmp_path, work, manifest)
	assert [item["skip"] for item in plan] == [""]
	assert candidates == ["package-lock.json"]


@pytest.mark.parametrize("spec", ["~/x", "./x", "../x", ".", "~"])
def test_lockfile_regen_plan_skips_local_path_specs(tmp_path, spec):
	_host, work, manifest = _regen_tree(tmp_path, {".": "package-lock.json"})
	_bump(work, ".", json.dumps({"dependencies": {"x": spec}}))
	plan, _candidates = _plan(tmp_path, work, manifest)
	assert [item["skip"] for item in plan] == ["file_dependency"]


def test_lockfile_regen_plan_skips_a_pnpm_workspace_root(tmp_path):
	host, work, manifest = _regen_tree(tmp_path, {".": "pnpm-lock.yaml"})
	(host / "pnpm-workspace.yaml").write_text("packages:\n  - pkgs/*\n")
	run("snapshot-workspace", host, work, manifest)
	_bump(work, ".")
	plan, candidates = _plan(tmp_path, work, manifest)
	assert [item["skip"] for item in plan] == ["workspaces"]
	assert candidates == ["pnpm-lock.yaml"]


def test_lockfile_regen_plan_lists_unsupported_directory_names(tmp_path):
	_host, work, manifest = _regen_tree(tmp_path, {"frontend app": "package-lock.json", "web": "package-lock.json"})
	_bump(work, "frontend app")
	out = tmp_path / "plan.json"
	proc = run("lockfile-regen-plan", work, manifest, out)
	# Never dropped without a status line: planned as path_unsupported and
	# still printed for the grant check, so a granted one fails closed.
	assert json.loads(out.read_text()) == [
		{"path": "frontend app", "lock": "frontend app/package-lock.json", "mode": "npm", "skip": "path_unsupported"}]
	assert proc.stdout.splitlines() == ["frontend app/package-lock.json"]
	plan_path, stage, staged = _staged(tmp_path, work, manifest, {"frontend app/package-lock.json": "granted"})
	assert staged == 0
	assert _handoff(stage, work, plan_path, manifest, "none") == [
		"CODEX_ISOLATION lockfile_regen project=frontend_app outcome=failed reason=path_unsupported refresh=none"]


def test_lockfile_regen_stage_caps_only_granted_projects(tmp_path):
	projects = {f"p{index}": "package-lock.json" for index in range(10)}
	_host, work, manifest = _regen_tree(tmp_path, projects)
	for rel in projects:
		_bump(work, rel)
	_plan_entries, candidates = _plan(tmp_path, work, manifest)
	assert len(candidates) == 10
	# The first two are not granted; they must not use up the seven slots.
	verdicts = {lock: ("not_in_grant" if index < 2 else "granted") for index, lock in enumerate(candidates)}
	plan_path, _stage, staged = _staged(tmp_path, work, manifest, verdicts)
	assert staged == 7
	skips = [item["skip"] for item in json.loads(plan_path.read_text())]
	assert skips.count("not_in_grant") == 2 and skips.count("project_limit") == 1


def _staged(tmp_path, work, manifest, verdicts):
	plan_path = tmp_path / "plan.json"
	run("lockfile-regen-plan", work, manifest, plan_path)
	granted = tmp_path / "granted.txt"
	granted.write_text("".join(f"{verdict} {lock}\n" for lock, verdict in verdicts.items()))
	stage = tmp_path / "stage"
	stage.mkdir()
	proc = run("lockfile-regen-stage", work, plan_path, granted, stage)
	return plan_path, stage, int(proc.stdout.strip())


def test_lockfile_regen_stage_writes_only_manifest_lockfile_and_mode(tmp_path):
	host, work, manifest = _regen_tree(tmp_path, {".": "package-lock.json", "a": "package-lock.json", "b": "package-lock.json"})
	(host / ".npmrc").write_text("//registry.npmjs.org/:_authToken=npm_secret\n")
	(work / ".npmrc").write_text("//registry.npmjs.org/:_authToken=npm_secret\n")
	(work / "a" / ".yarnrc").write_text("x\n")
	for rel in (".", "a", "b"):
		_bump(work, rel)
	plan_path, stage, staged = _staged(tmp_path, work, manifest, {"package-lock.json": "granted", "a/package-lock.json": "not_in_grant"})
	assert staged == 1
	files = sorted(str(path.relative_to(stage)) for path in stage.rglob("*") if path.is_file())
	assert files == [".codex-lock/0/mode", ".codex-lock/0/package-lock.json", ".codex-lock/0/package.json"]
	assert "npm_secret" not in "".join(path.read_text() for path in stage.rglob("*") if path.is_file())
	plan = json.loads(plan_path.read_text())
	assert [(item["path"], item["skip"], item.get("index")) for item in plan] == [(".", "", 0), ("a", "not_in_grant", None), ("b", "no_grant", None)]


def _resolve(stage, index, lock_name="package-lock.json", lock_text=GOOD_NPM_LOCK, status="resolved", code=""):
	project = stage / ".codex-lock" / str(index)
	(project / lock_name).write_text(lock_text)
	(project / "status").write_text(status + "\n")
	if code:
		(project / "error-code").write_text(code + "\n")
	(project / "node_modules").mkdir(exist_ok=True)
	(project / "node_modules" / "marker").write_text("fresh\n")


def _handoff(stage, work, plan_path, manifest, container="ran"):
	return run("lockfile-regen-handoff", stage, work, plan_path, manifest, container).stdout.splitlines()


def test_lockfile_regen_handoff_replaces_lockfile_and_adds_a_prep_root(tmp_path):
	_host, work, manifest = _regen_tree(tmp_path, {".": "package-lock.json", "w": "package-lock.json"})
	_bump(work, ".")
	_bump(work, "w")
	(work / "w" / "node_modules").mkdir()  # agent-created, not a prep root
	plan_path, stage, _ = _staged(tmp_path, work, manifest, {"package-lock.json": "granted", "w/package-lock.json": "granted"})
	_resolve(stage, 0)
	_resolve(stage, 1)
	lines = _handoff(stage, work, plan_path, manifest)
	assert lines == [
		"CODEX_ISOLATION lockfile_regen project=. outcome=ok reason=resolved refresh=ok",
		"CODEX_ISOLATION lockfile_regen project=w outcome=ok reason=resolved refresh=skipped",
	]
	assert (work / "package-lock.json").read_text() == GOOD_NPM_LOCK
	assert (work / "node_modules" / "marker").read_text() == "fresh\n"
	assert not (work / "w" / "node_modules" / "marker").exists()
	assert json.loads(manifest.read_text())["prep_roots"] == ["node_modules"]


def test_lockfile_regen_handoff_replaces_an_existing_prep_root(tmp_path):
	_host, work, manifest = _regen_tree(tmp_path, {".": "package-lock.json"})
	data = json.loads(manifest.read_text())
	data["prep_roots"] = ["node_modules"]
	manifest.write_text(json.dumps(data))
	(work / "node_modules").mkdir()
	(work / "node_modules" / "old").write_text("old\n")
	_bump(work, ".")
	plan_path, stage, _ = _staged(tmp_path, work, manifest, {"package-lock.json": "granted"})
	_resolve(stage, 0)
	assert _handoff(stage, work, plan_path, manifest)[0].endswith("outcome=ok reason=resolved refresh=ok")
	assert sorted(os.listdir(work / "node_modules")) == ["marker"]


@pytest.mark.parametrize("case,expected", [
	("no_integrity", "outcome=failed reason=integrity_missing refresh=none"),
	("resolve_failed", "outcome=failed reason=resolve_failed refresh=none code=E404"),
	("bad_code", "outcome=failed reason=resolve_failed refresh=none"),
	("symlinked_lock", "outcome=failed reason=lockfile_invalid refresh=none"),
	("not_json", "outcome=failed reason=lockfile_invalid refresh=none"),
])
def test_lockfile_regen_handoff_failures_keep_the_work_lockfile(tmp_path, case, expected):
	_host, work, manifest = _regen_tree(tmp_path, {".": "package-lock.json"})
	_bump(work, ".")
	plan_path, stage, _ = _staged(tmp_path, work, manifest, {"package-lock.json": "granted"})
	project = stage / ".codex-lock" / "0"
	if case == "no_integrity":
		_resolve(stage, 0, lock_text=json.dumps({"lockfileVersion": 3, "packages": {"node_modules/ws": {"resolved": "https://r/ws.tgz"}}}))
	elif case == "resolve_failed":
		_resolve(stage, 0, status="resolve_failed", code="E404")
	elif case == "bad_code":
		_resolve(stage, 0, status="resolve_failed", code="::error::injected")
	elif case == "symlinked_lock":
		_resolve(stage, 0)
		(project / "package-lock.json").unlink()
		(project / "package-lock.json").symlink_to(tmp_path / "host" / "package-lock.json")
	else:
		_resolve(stage, 0, lock_text="not json\n")
	assert _handoff(stage, work, plan_path, manifest) == [f"CODEX_ISOLATION lockfile_regen project=. {expected}"]
	assert (work / "package-lock.json").read_text() == "{}\n"
	assert json.loads(manifest.read_text())["prep_roots"] == []


def test_lockfile_regen_handoff_trusts_only_the_host_plan(tmp_path):
	_host, work, manifest = _regen_tree(tmp_path, {".": "package-lock.json", "src": "package-lock.json"})
	_bump(work, ".")
	plan_path, stage, _ = _staged(tmp_path, work, manifest, {"package-lock.json": "granted"})
	_resolve(stage, 0)
	# A hostile resolver plants a second project and a list naming src/.
	(stage / ".codex-lock" / "1").mkdir()
	_resolve(stage, 1)
	(stage / ".codex-lock" / "list.json").write_text('[{"index": 1, "path": "src", "lock": "src/package-lock.json"}]')
	_handoff(stage, work, plan_path, manifest)
	assert (work / "src" / "package-lock.json").read_text() == "{}\n"
	assert not (work / "src" / "node_modules").exists()


def test_lockfile_regen_handoff_symlinked_node_modules_is_not_moved(tmp_path):
	_host, work, manifest = _regen_tree(tmp_path, {".": "package-lock.json"})
	_bump(work, ".")
	plan_path, stage, _ = _staged(tmp_path, work, manifest, {"package-lock.json": "granted"})
	_resolve(stage, 0)
	project = stage / ".codex-lock" / "0"
	(project / "node_modules" / "marker").unlink()
	(project / "node_modules").rmdir()
	(project / "node_modules").symlink_to(tmp_path / "host")
	assert _handoff(stage, work, plan_path, manifest) == ["CODEX_ISOLATION lockfile_regen project=. outcome=ok reason=resolved refresh=failed"]
	assert not (work / "node_modules").exists()


@pytest.mark.parametrize("container", ["timeout", "killed", "proxy_unavailable", "interrupted"])
def test_lockfile_regen_handoff_reports_container_failures(tmp_path, container):
	_host, work, manifest = _regen_tree(tmp_path, {".": "package-lock.json"})
	_bump(work, ".")
	plan_path, stage, _ = _staged(tmp_path, work, manifest, {"package-lock.json": "granted"})
	_resolve(stage, 0)
	# The project never finished: no terminal status file.
	(stage / ".codex-lock" / "0" / "status").unlink()
	assert _handoff(stage, work, plan_path, manifest, container) == [
		f"CODEX_ISOLATION lockfile_regen project=. outcome=failed reason={container} refresh=none"]
	assert (work / "package-lock.json").read_text() == "{}\n"


def test_implement_step_builds_the_lockfile_grant_and_prints_the_regen_log():
	body = (REPO_ROOT / "scripts" / "implement_step_run_codex_implementation.sh").read_text(encoding="utf-8")
	assert "--allowlist-out" in body and "lockfile_regen_grant.txt" in body
	assert 'echo "CODEX_LOCKFILE_REGEN_IMPLEMENT_GRANT_FILE=' in body and "GITHUB_ENV" in body
	assert 'echo "CODEX_LOCKFILE_REGEN_GRANT_FILE=' not in body
	assert "lockfile_regen_failed_line" in body and "codex_blocked.flag" in body
	assert "print_lockfile_regen_log" in body
	repair = (REPO_ROOT / "scripts" / "implement_step_post_codex_syntax_repair.sh").read_text(encoding="utf-8")
	assert "lockfile-regen.log" in repair
	assert 'CODEX_LOCKFILE_REGEN_GRANT_FILE="${CODEX_LOCKFILE_REGEN_IMPLEMENT_GRANT_FILE:-}"' in repair


@pytest.mark.parametrize("container", ["timeout", "killed", "interrupted"])
def test_lockfile_regen_handoff_keeps_projects_finished_before_the_batch_stopped(tmp_path, container):
	_host, work, manifest = _regen_tree(tmp_path, {".": "package-lock.json", "w": "package-lock.json"})
	_bump(work, ".")
	_bump(work, "w")
	plan_path, stage, _ = _staged(tmp_path, work, manifest, {"package-lock.json": "granted", "w/package-lock.json": "granted"})
	_resolve(stage, 0)
	_resolve(stage, 1)
	(stage / ".codex-lock" / "1" / "status").unlink()
	assert _handoff(stage, work, plan_path, manifest, container) == [
		"CODEX_ISOLATION lockfile_regen project=. outcome=ok reason=resolved refresh=ok",
		f"CODEX_ISOLATION lockfile_regen project=w outcome=failed reason={container} refresh=none",
	]
	assert (work / "package-lock.json").read_text() == GOOD_NPM_LOCK
	assert (work / "w" / "package-lock.json").read_text() == "{}\n"


@pytest.mark.parametrize("lock_text", [
	json.dumps({"lockfileVersion": 3, "packages": {"node_modules/ws": {"resolved": "https://r/ws.tgz", "integrity": ""}}}),
	json.dumps({"lockfileVersion": 3}),
])
def test_lockfile_regen_handoff_rejects_hashless_or_tableless_npm_lockfiles(tmp_path, lock_text):
	_host, work, manifest = _regen_tree(tmp_path, {".": "package-lock.json"})
	_bump(work, ".")
	plan_path, stage, _ = _staged(tmp_path, work, manifest, {"package-lock.json": "granted"})
	_resolve(stage, 0, lock_text=lock_text)
	(line,) = _handoff(stage, work, plan_path, manifest)
	assert " outcome=failed " in line
	assert (work / "package-lock.json").read_text() == "{}\n"


def test_lockfile_regen_pnpm_pin_and_lockfile_version(tmp_path):
	host, work, manifest = _regen_tree(tmp_path, {".": "pnpm-lock.yaml"})
	(host / "pnpm-lock.yaml").write_text("lockfileVersion: '6.0'\n")
	run("snapshot-workspace", host, work, manifest)
	_bump(work, ".", '{"name":"p","packageManager":"pnpm@8.15.4+sha256.abc","dependencies":{"ws":"^8.18.0"}}')
	plan_path, stage, staged = _staged(tmp_path, work, manifest, {"pnpm-lock.yaml": "granted"})
	assert staged == 1
	assert (stage / ".codex-lock" / "0" / "pm-version").read_text() == "8.15.4\n"
	_resolve(stage, 0, lock_name="pnpm-lock.yaml", lock_text="lockfileVersion: '9.0'\n")
	assert _handoff(stage, work, plan_path, manifest) == [
		"CODEX_ISOLATION lockfile_regen project=. outcome=failed reason=lockfile_version_changed refresh=none"]
	assert (work / "pnpm-lock.yaml").read_text() == "lockfileVersion: '6.0'\n"


def test_lockfile_regen_fenced_manifest_is_planned_and_staged_unfenced(tmp_path):
	_host, work, manifest = _regen_tree(tmp_path, {".": "package-lock.json"})
	_bump(work, ".", '```json\n{"name":"p","dependencies":{"ws":"^8.18.0"}}\n```\n')
	plan, candidates = _plan(tmp_path, work, manifest)
	assert [item["skip"] for item in plan] == [""]
	assert candidates == ["package-lock.json"]
	_plan_path, stage, staged = _staged(tmp_path, work, manifest, {"package-lock.json": "granted"})
	assert staged == 1
	assert (stage / ".codex-lock" / "0" / "package.json").read_text() == '{"name":"p","dependencies":{"ws":"^8.18.0"}}\n'


def test_lockfile_regen_plan_skips_a_pnpm_workspace_the_agent_added(tmp_path):
	_host, work, manifest = _regen_tree(tmp_path, {".": "pnpm-lock.yaml"})
	(work / "pnpm-workspace.yaml").write_text("packages:\n  - pkgs/*\n")
	_bump(work, ".")
	plan, candidates = _plan(tmp_path, work, manifest)
	assert [item["skip"] for item in plan] == ["workspaces"]
	assert candidates == ["pnpm-lock.yaml"]


def test_lockfile_regen_handoff_refresh_failure_is_a_failure(tmp_path):
	_host, work, manifest = _regen_tree(tmp_path, {".": "package-lock.json"})
	_bump(work, ".")
	plan_path, stage, _ = _staged(tmp_path, work, manifest, {"package-lock.json": "granted"})
	_resolve(stage, 0, status="refresh_failed", code="EINTEGRITY")
	assert _handoff(stage, work, plan_path, manifest) == [
		"CODEX_ISOLATION lockfile_regen project=. outcome=failed reason=refresh_failed refresh=none code=EINTEGRITY"]
	assert (work / "package-lock.json").read_text() == "{}\n"
	assert json.loads(manifest.read_text())["prep_roots"] == []


def test_lockfile_regen_handoff_reports_granted_projects_over_the_cap_as_failed(tmp_path):
	projects = {f"p{index}": "package-lock.json" for index in range(8)}
	_host, work, manifest = _regen_tree(tmp_path, projects)
	for rel in projects:
		_bump(work, rel)
	plan_path, stage, staged = _staged(tmp_path, work, manifest, {f"p{index}/package-lock.json": "granted" for index in range(8)})
	assert staged == 7
	for index in range(7):
		_resolve(stage, index)
	lines = _handoff(stage, work, plan_path, manifest)
	assert lines[-1] == "CODEX_ISOLATION lockfile_regen project=p7 outcome=failed reason=project_limit refresh=none"
	assert sum(" outcome=ok " in line for line in lines) == 7


def test_implement_and_repair_steps_block_on_every_lockfile_failure_path():
	body = (REPO_ROOT / "scripts" / "implement_step_run_codex_implementation.sh").read_text(encoding="utf-8")
	# Sticky failure line, checked by the empty-output and non-zero-exit salvage branches too.
	assert body.count("write_lockfile_regen_blocked\n") == 2
	assert 'lockfile_regen_failed_line=""\n    [ -n "${CODEX_ISOLATED_ROOT' not in body
	assert '*:true) ;;' in body
	repair = (REPO_ROOT / "scripts" / "implement_step_post_codex_syntax_repair.sh").read_text(encoding="utf-8")
	assert "allow_repair_regenerated_lockfiles" in repair and "repair_lockfile_regen_failed" in repair


@pytest.mark.parametrize("verdict,expected", [
	("granted", "outcome=failed reason=workspaces"),
	("not_in_grant", "outcome=skipped reason=workspaces"),
])
def test_lockfile_regen_granted_project_the_plan_skips_is_a_failure(tmp_path, verdict, expected):
	_host, work, manifest = _regen_tree(tmp_path, {".": "package-lock.json"})
	_bump(work, ".", '{"name":"p","workspaces":["pkgs/*"],"dependencies":{"ws":"^8.18.0"}}')
	plan_path, stage, staged = _staged(tmp_path, work, manifest, {"package-lock.json": verdict})
	assert staged == 0
	assert _handoff(stage, work, plan_path, manifest, "none") == [f"CODEX_ISOLATION lockfile_regen project=. {expected} refresh=none"]
	assert (work / "package-lock.json").read_text() == "{}\n"


def test_lockfile_regen_interrupted_before_the_grant_check_fails_closed(tmp_path):
	_host, work, manifest = _regen_tree(tmp_path, {".": "package-lock.json", "w": "package-lock.json", "n": None})
	_bump(work, ".")
	_bump(work, "w", '{"name":"p","workspaces":["pkgs/*"]}')
	_bump(work, "n")
	plan_path = tmp_path / "plan.json"
	run("lockfile-regen-plan", work, manifest, plan_path)
	stage = tmp_path / "stage"
	# The executor runs neither the grant check nor the stage on an interrupted turn.
	assert _handoff(stage, work, plan_path, manifest, "interrupted") == [
		"CODEX_ISOLATION lockfile_regen project=. outcome=failed reason=interrupted refresh=none",
		"CODEX_ISOLATION lockfile_regen project=n outcome=skipped reason=no_lockfile refresh=none",
		"CODEX_ISOLATION lockfile_regen project=w outcome=failed reason=interrupted refresh=none",
	]
	assert (tmp_path / "lockfile-regen-handed-back.txt").read_text() == ""


def test_lockfile_regen_handoff_lists_the_exact_lockfiles_written_back(tmp_path):
	_host, work, manifest = _regen_tree(tmp_path, {".": "package-lock.json", "w": "package-lock.json"})
	_bump(work, ".")
	_bump(work, "w")
	plan_path, stage, _ = _staged(tmp_path, work, manifest, {"package-lock.json": "granted", "w/package-lock.json": "granted"})
	_resolve(stage, 0)
	_resolve(stage, 1, status="resolve_failed", code="E404")
	_handoff(stage, work, plan_path, manifest)
	assert (tmp_path / "lockfile-regen-handed-back.txt").read_text() == "package-lock.json\n"


def test_repair_step_allows_only_exact_regenerated_lockfiles_with_an_allowed_manifest():
	repair = (REPO_ROOT / "scripts" / "implement_step_post_codex_syntax_repair.sh").read_text(encoding="utf-8")
	assert "lockfile-regen-handed-back.txt" in repair
	assert 'if ! is_allowed_path "${regen_manifest}"; then' in repair
	assert 'is_repair_regen_stray_lock "${changed_path}"' in repair
	assert "repair_regen_failure_is_stray" in repair and "drop_repair_regen_stray_node_modules" in repair
	assert "regen_project" not in repair
	assert '> "${RUNTIME_DIR}/codex_blocked.flag"' in repair


def test_lockfile_regen_granted_invalid_manifest_is_left_to_syntax_repair(tmp_path):
	_host, work, manifest = _regen_tree(tmp_path, {".": "package-lock.json"})
	_bump(work, ".", '{"name":"p",}')
	plan_path, stage, staged = _staged(tmp_path, work, manifest, {"package-lock.json": "granted"})
	assert staged == 0
	assert _handoff(stage, work, plan_path, manifest, "none") == [
		"CODEX_ISOLATION lockfile_regen project=. outcome=skipped reason=manifest_invalid refresh=none"]


@pytest.mark.parametrize("edit,expected", [
	({"scripts": {"test": "node t.js"}}, "outcome=skipped reason=workspaces"),
	({"dependencies": {"ws": "^8.18.0"}}, "outcome=failed reason=workspaces"),
	# package-lock.json records the root name and version: not neutral for npm.
	({"version": "2.0.0"}, "outcome=failed reason=workspaces"),
])
def test_lockfile_regen_dependency_neutral_edit_of_a_skipped_project_is_not_a_failure(tmp_path, edit, expected):
	host, work, manifest = _regen_tree(tmp_path, {".": "package-lock.json"})
	base = {"name": "p", "workspaces": ["pkgs/*"]}
	(host / "package.json").write_text(json.dumps(base) + "\n")
	run("snapshot-workspace", host, work, manifest)
	_bump(work, ".", json.dumps({**base, **edit}))
	plan_path = tmp_path / "plan.json"
	run("lockfile-regen-plan", work, manifest, plan_path, host)
	granted = tmp_path / "granted.txt"
	granted.write_text("granted package-lock.json\n")
	stage = tmp_path / "stage"
	stage.mkdir()
	assert run("lockfile-regen-stage", work, plan_path, granted, stage).stdout.strip() == "0"
	assert _handoff(stage, work, plan_path, manifest, "none") == [f"CODEX_ISOLATION lockfile_regen project=. {expected} refresh=none"]


def test_lockfile_regen_stage_failure_fails_only_granted_projects(tmp_path):
	# Since #12220 an ungranted project whose dependency fields changed fails
	# too (with lock=); "only granted" now means only granted ones fail as
	# stage_failed. The name is kept as a stable test identifier.
	_host, work, manifest = _regen_tree(tmp_path, {"a": "package-lock.json", "b": "package-lock.json", "w": "package-lock.json"})
	_bump(work, "a")
	_bump(work, "b")
	_bump(work, "w", '{"name":"p","workspaces":["pkgs/*"],"dependencies":{"ws":"^8.18.0"}}')
	plan_path = tmp_path / "plan.json"
	run("lockfile-regen-plan", work, manifest, plan_path)
	granted = tmp_path / "granted.txt"
	granted.write_text("granted a/package-lock.json\nnot_in_grant b/package-lock.json\nnot_in_grant w/package-lock.json\n")
	stage = tmp_path / "stage"
	# The stage never ran: PLAN holds no grant verdicts; GRANTED does.
	lines = run("lockfile-regen-handoff", stage, work, plan_path, manifest, "stage_failed", granted).stdout.splitlines()
	assert lines == [
		"CODEX_ISOLATION lockfile_regen project=a outcome=failed reason=stage_failed refresh=none",
		# No HOST baseline: an ungranted changed project fails closed (#12220).
		"CODEX_ISOLATION lockfile_regen project=b outcome=failed reason=not_in_grant refresh=none lock=b/package-lock.json",
		"CODEX_ISOLATION lockfile_regen project=w outcome=skipped reason=workspaces refresh=none",
	]


def test_lockfile_regen_handoff_names_a_pnpm_error_code(tmp_path):
	_host, work, manifest = _regen_tree(tmp_path, {".": "pnpm-lock.yaml"})
	_bump(work, ".")
	plan_path, stage, _ = _staged(tmp_path, work, manifest, {"pnpm-lock.yaml": "granted"})
	_resolve(stage, 0, lock_name="pnpm-lock.yaml", lock_text="# lock\n", status="resolve_failed", code="ERR_PNPM_FETCH_404")
	assert _handoff(stage, work, plan_path, manifest) == [
		"CODEX_ISOLATION lockfile_regen project=. outcome=failed reason=resolve_failed refresh=none code=ERR_PNPM_FETCH_404"]


def test_executor_interrupt_stops_the_grant_loop_and_captures_pnpm_and_yarn_codes():
	body = (REPO_ROOT / "scripts" / "codex_isolated_exec.sh").read_text(encoding="utf-8")
	assert '[ -z "${interrupted}" ] || { container_state="interrupted"; break; }' in body
	assert 'grep -oE "ERR_PNPM_[A-Z0-9_]+"' in body and "Request failed" in body
	assert '"${container_state}" "${granted_file}"' in body
	assert '"${plan_file}" "${workdir}"' in body


def test_lockfile_regen_plan_accepts_a_bom_manifest(tmp_path):
	_host, work, manifest = _regen_tree(tmp_path, {".": "package-lock.json"})
	(work / "package.json").write_bytes(b"\xef\xbb\xbf" + b'{"name":"p","dependencies":{"ws":"^8.18.0"}}\n')
	plan, candidates = _plan(tmp_path, work, manifest)
	# The changed-file syntax check accepts a BOM, so it is never manifest_invalid.
	assert [item["skip"] for item in plan] == [""]
	assert candidates == ["package-lock.json"]


def test_lockfile_regen_workspace_member_ties_to_the_root_lockfile(tmp_path):
	host, work, manifest = _regen_tree(tmp_path, {".": "package-lock.json", "pkgs/a": None, "other": None})
	(host / "package.json").write_text(json.dumps({"name": "p", "workspaces": ["pkgs/*"]}) + "\n")
	(host / "pkgs" / "a" / "package.json").write_text('{"name":"a"}\n')
	run("snapshot-workspace", host, work, manifest)
	_bump(work, "pkgs/a", '{"name":"a","dependencies":{"ws":"^8.18.0"}}\n')
	plan_path = tmp_path / "plan.json"
	proc = run("lockfile-regen-plan", work, manifest, plan_path, host)
	assert proc.stdout.splitlines() == ["package-lock.json"]
	assert [(item["path"], item["lock"], item["skip"]) for item in json.loads(plan_path.read_text())] == [
		("pkgs/a", "package-lock.json", "workspaces")]
	granted = tmp_path / "granted.txt"
	granted.write_text("granted package-lock.json\n")
	stage = tmp_path / "stage"
	stage.mkdir()
	assert run("lockfile-regen-stage", work, plan_path, granted, stage).stdout.strip() == "0"
	assert _handoff(stage, work, plan_path, manifest, "none") == [
		"CODEX_ISOLATION lockfile_regen project=pkgs/a outcome=failed reason=workspaces refresh=none"]
	assert (tmp_path / "lockfile-regen-failed-projects.txt").read_text() == "pkgs/a\n"


def test_lockfile_regen_project_without_a_workspace_root_stays_no_lockfile(tmp_path):
	_host, work, manifest = _regen_tree(tmp_path, {".": "package-lock.json", "tools/x": None})
	_bump(work, "tools/x")
	plan, candidates = _plan(tmp_path, work, manifest)
	assert [(item["path"], item["skip"]) for item in plan] == [("tools/x", "no_lockfile")]
	assert candidates == []


def test_lockfile_regen_handoff_appends_its_records(tmp_path):
	_host, work, manifest = _regen_tree(tmp_path, {"a+b": "package-lock.json", "w": "package-lock.json"})
	_bump(work, "a+b")
	_bump(work, "w")
	plan_path, stage, _ = _staged(tmp_path, work, manifest, {"a+b/package-lock.json": "granted", "w/package-lock.json": "granted"})
	(tmp_path / "lockfile-regen-handed-back.txt").write_text("earlier/package-lock.json\n")
	_resolve(stage, 0, status="resolve_failed", code="E404")
	_resolve(stage, 1)
	assert _handoff(stage, work, plan_path, manifest)[0].startswith("CODEX_ISOLATION lockfile_regen project=a_b outcome=failed ")
	# A resumed run's record survives a later run on the same root.
	assert (tmp_path / "lockfile-regen-handed-back.txt").read_text() == "earlier/package-lock.json\nw/package-lock.json\n"
	# The exact project path, not the lossy report label.
	assert (tmp_path / "lockfile-regen-failed-projects.txt").read_text() == "a+b\n"


def test_repair_step_waives_only_exact_stray_failures_after_a_clean_exit():
	repair = (REPO_ROOT / "scripts" / "implement_step_post_codex_syntax_repair.sh").read_text(encoding="utf-8")
	assert "lockfile-regen-failed-projects.txt" in repair
	assert '[ "${repair_direct_rc}" -eq 0 ] || repair_lockfile_regen_waivable=false' in repair
	assert 'git diff --quiet HEAD -- "${regen_manifest}"' in repair
	assert "clear_repair_lockfile_regen_records\n  repair_direct_rc=0" in repair
	executor = (REPO_ROOT / "scripts" / "codex_isolated_exec.sh").read_text(encoding="utf-8")
	assert 'rm -f -- "${root}/lockfile-regen-handed-back.txt"' not in executor
	assert 'rm -f -- "${root}/lockfile-regen-staged-path.txt"\n\t# A signal during the last guard call' in executor


# --- env templates (#11542: tracked .env.example / .env.sample / .env.template) --


def _commit_env_template(repo, name, text):
	path = repo / name
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(text)
	git(repo, "add", "-f", name)
	git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", f"add {name}")
	return path


def _template_snapshot(repo, tmp_path, scope=None, enabled=None):
	dest = tmp_path / "work"
	manifest = tmp_path / "manifest.json"
	proc = run("snapshot-workspace", repo, dest, manifest, dotfile_scope=scope, env_template_enabled=enabled)
	return dest, manifest, proc


def _github_token():
	return "ghp_" + "a" * 36


def _aws_key():
	return "AKIA" + "B" * 16


def test_tracked_env_template_is_visible_and_in_scope_edit_is_written_back(repo, tmp_path):
	_commit_env_template(repo, "pkg/.env.example", "NEXT_PUBLIC_FOO=\n")
	scope = _scope(tmp_path, "pkg/.env.example")
	dest, manifest, proc = _template_snapshot(repo, tmp_path, scope)
	assert "env_template_admitted path=pkg/.env.example writable=true" in proc.stderr
	assert (dest / "pkg" / ".env.example").read_text() == "NEXT_PUBLIC_FOO=\n"
	updated = "NEXT_PUBLIC_FOO=\nNEXT_PUBLIC_LOBBY_SPONSORED_GAMEPLAY=false\n"
	(dest / "pkg" / ".env.example").write_text(updated)
	run("transfer", repo, dest, manifest, dotfile_scope=scope)
	assert (repo / "pkg" / ".env.example").read_text() == updated


def test_untracked_or_real_env_files_stay_hidden(repo, tmp_path):
	_commit_env_template(repo, "pkg/.env", "A=1\n")
	_commit_env_template(repo, "pkg/.env.local", "A=1\n")
	_commit_env_template(repo, "pkg/.ENV.EXAMPLE", "A=1\n")
	(repo / "web").mkdir()
	(repo / "web" / ".env.example").write_text("A=\n")  # never committed
	scope = _scope(tmp_path, "web/.env.example", "pkg/.env", "pkg/.env.local")
	dest, _manifest, proc = _template_snapshot(repo, tmp_path, scope)
	for hidden in ("pkg/.env", "pkg/.env.local", "pkg/.ENV.EXAMPLE", "web/.env.example", ".env"):
		assert not (dest / hidden).exists(), hidden
	assert "env_template_hidden path=web/.env.example reason=untracked" in proc.stderr


def test_env_template_credential_is_hidden_and_credential_write_is_refused(repo, tmp_path):
	token = _github_token()
	_commit_env_template(repo, "pkg/.env.sample", f"TOKEN={token}\n")
	_commit_env_template(repo, "app/.env.example", "API_URL=\n")
	(repo / "src" / "app.py").write_text("print('app')\n")
	scope = _scope(tmp_path, "pkg/.env.sample", "app/.env.example", "src/app.py")
	dest, manifest, proc = _template_snapshot(repo, tmp_path, scope)
	assert not (dest / "pkg" / ".env.sample").exists()
	assert "env_template_hidden path=pkg/.env.sample reason=env_template_credential" in proc.stderr
	assert token not in proc.stderr
	key = _aws_key()
	(dest / "app" / ".env.example").write_text(f"API_URL=\nAWS_ACCESS_KEY_ID={key}\n")
	(dest / "src" / "app.py").write_text("changed\n")
	result = run("transfer", repo, dest, manifest, check=False, dotfile_scope=scope)
	assert result.returncode == 1
	assert "CODEX_ISOLATION env_template_rejected path=app/.env.example reason=env_template_credential" in result.stderr
	assert key not in result.stderr
	assert (repo / "app" / ".env.example").read_text() == "API_URL=\n"
	assert (repo / "src" / "app.py").read_text() == "print('app')\n", "the whole transfer is rejected"


def test_out_of_scope_env_template_edit_rejects_transfer(repo, tmp_path):
	_commit_env_template(repo, "pkg/.env.template", "A=\n")
	scope = _scope(tmp_path, "src/app.py")
	dest, manifest, proc = _template_snapshot(repo, tmp_path, scope)
	assert "env_template_admitted path=pkg/.env.template writable=false" in proc.stderr
	assert (dest / "pkg" / ".env.template").read_text() == "A=\n"
	(dest / "pkg" / ".env.template").write_text("A=\nB=\n")
	result = run("transfer", repo, dest, manifest, check=False, dotfile_scope=scope)
	assert result.returncode == 1
	assert "env_template_rejected path=pkg/.env.template reason=env_template_out_of_scope" in result.stderr
	assert (repo / "pkg" / ".env.template").read_text() == "A=\n"
	# An untouched read-only template does not block other changes.
	(dest / "pkg" / ".env.template").write_text("A=\n")
	(dest / "src" / "app.py").write_text("changed\n")
	run("transfer", repo, dest, manifest, dotfile_scope=scope)
	assert (repo / "src" / "app.py").read_text() == "changed\n"


def test_out_of_scope_env_template_deletion_rejects_transfer(repo, tmp_path):
	_commit_env_template(repo, ".env.example", "A=\n")
	scope = _scope(tmp_path, "src/app.py")
	dest, manifest, _proc = _template_snapshot(repo, tmp_path, scope)
	(dest / ".env.example").unlink()
	result = run("transfer", repo, dest, manifest, check=False, dotfile_scope=scope)
	assert result.returncode == 1
	assert "env_template_rejected path=.env.example reason=env_template_out_of_scope" in result.stderr
	assert (repo / ".env.example").exists()


def test_new_in_scope_untracked_env_template_is_refused(repo, tmp_path):
	# Only a template the git index tracks qualifies (#11542): a scoped but
	# untracked path is never created on the host.
	scope = _scope(tmp_path, "pkg/.env.example")
	dest, manifest, _proc = _template_snapshot(repo, tmp_path, scope)
	(dest / "pkg").mkdir()
	(dest / "pkg" / ".env.example").write_text("A=\n")
	result = run("transfer", repo, dest, manifest, check=False, dotfile_scope=scope)
	assert result.returncode == 1
	assert "env_template_rejected path=pkg/.env.example reason=untracked" in result.stderr
	assert not (repo / "pkg" / ".env.example").exists()


def test_env_templates_stay_hidden_without_a_scope_file(repo, tmp_path):
	# Repair, syntax-repair and heal routes supply no scope file: the blanket
	# hide stays, and a stray template write is dropped, not a rejected transfer.
	_commit_env_template(repo, "pkg/.env.example", "A=\n")
	dest, manifest, proc = _template_snapshot(repo, tmp_path)
	assert not (dest / "pkg" / ".env.example").exists()
	assert "env_template" not in proc.stderr
	(dest / "pkg" / ".env.example").write_text("B=\n")
	(dest / "src" / "app.py").write_text("changed\n")
	run("transfer", repo, dest, manifest)
	assert (repo / "pkg" / ".env.example").read_text() == "A=\n"
	assert (repo / "src" / "app.py").read_text() == "changed\n"


def test_env_template_directory_result_is_rejected(repo, tmp_path):
	_commit_env_template(repo, "pkg/.env.example", "A=\n")
	scope = _scope(tmp_path, "pkg/.env.example")
	dest, manifest, _proc = _template_snapshot(repo, tmp_path, scope)
	(dest / "pkg" / ".env.example").unlink()
	(dest / "pkg" / ".env.example").mkdir()
	result = run("transfer", repo, dest, manifest, check=False, dotfile_scope=scope)
	assert result.returncode == 1
	assert "env_template_rejected path=pkg/.env.example reason=not_regular" in result.stderr
	assert (repo / "pkg" / ".env.example").read_text() == "A=\n"


def test_env_template_switch_off_restores_the_blanket_hide(repo, tmp_path):
	_commit_env_template(repo, "pkg/.env.example", "A=\n")
	scope = _scope(tmp_path, "pkg/.env.example")
	dest, manifest, proc = _template_snapshot(repo, tmp_path, scope, enabled="false")
	assert not (dest / "pkg" / ".env.example").exists()
	assert "env_template" not in proc.stderr
	(dest / "pkg").mkdir(exist_ok=True)
	(dest / "pkg" / ".env.example").write_text("B=\n")
	run("transfer", repo, dest, manifest, dotfile_scope=scope, env_template_enabled="false")
	assert (repo / "pkg" / ".env.example").read_text() == "A=\n"


def test_env_templates_stay_out_of_readonly_snapshot_and_seed_git(repo, tmp_path):
	_commit_env_template(repo, "pkg/.env.example", "A=\n")
	scope = _scope(tmp_path, "pkg/.env.example")
	readonly = tmp_path / "ro"
	run("snapshot-readonly", repo, readonly, dotfile_scope=scope)
	assert not (readonly / "pkg" / ".env.example").exists()
	dest = tmp_path / "seed"
	dest.mkdir()
	run("seed-git", repo, dest, dotfile_scope=scope)
	assert subprocess.run(["git", "show", "HEAD:pkg/.env.example"], cwd=dest, capture_output=True).returncode != 0
	sys.path.insert(0, str(MODULE.parent))
	try:
		import codex_isolated_workspace as module
	finally:
		sys.path.pop(0)
	assert module.readonly_allowed(".env.example") is False
	assert module.readonly_allowed("pkg/.env.example") is False


def test_npmrc_and_env_template_switches_are_independent(repo, tmp_path):
	_commit_npmrc(repo, "legacy-peer-deps=true\n")
	_commit_env_template(repo, "pkg/.env.example", "A=\n")
	scope = _scope(tmp_path, ".npmrc", "pkg/.env.example")
	dest = tmp_path / "w1"
	proc = run("snapshot-workspace", repo, dest, tmp_path / "m1.json", dotfile_scope=scope, dotfile_enabled="false")
	assert not (dest / ".npmrc").exists()
	assert (dest / "pkg" / ".env.example").exists()
	assert "env_template_admitted" in proc.stderr
	dest = tmp_path / "w2"
	run("snapshot-workspace", repo, dest, tmp_path / "m2.json", dotfile_scope=scope, env_template_enabled="false")
	assert (dest / ".npmrc").exists()
	assert not (dest / "pkg" / ".env.example").exists()


def test_env_template_credential_pattern_covers_the_findings_record_shapes():
	sys.path.insert(0, str(MODULE.parent))
	try:
		import codex_isolated_workspace as module
		import review_findings_record as record
	finally:
		sys.path.pop(0)
	samples = [
		"gho_" + "c" * 20, "github_pat_" + "d" * 20, "sk-" + "e" * 20,
		"xoxb-" + "1" * 12, _aws_key(), "npm_" + "f" * 36,
		"-----BEGIN RSA " + "PRIVATE KEY-----",
	]
	for sample in samples[:5]:
		assert record.CREDENTIAL_SHAPE_RE.search(sample), sample
	for sample in samples:
		assert module.env_template_verdict(f"X={sample}\n".encode()) == "env_template_credential", sample
	assert module.env_template_verdict(b"NEXT_PUBLIC_FOO=\nAPI_KEY=your-key-here\n") is None
	assert module.env_template_verdict(b"A=\0\n") == "env_template_undecodable"
	assert module.env_template_verdict(b"A=" + b"x" * (64 * 1024)) == "env_template_too_large"


def test_env_template_under_a_nested_hidden_directory_stays_hidden(repo, tmp_path):
	# The README promises templates under a hidden directory stay hidden;
	# readonly_allowed alone admits `src/.private` and `.tools`.
	_commit_env_template(repo, "src/.private/.env.example", "A=\n")
	_commit_env_template(repo, ".tools/.env.example", "A=\n")
	scope = _scope(tmp_path, "src/.private/.env.example", ".tools/.env.example")
	dest, _manifest, proc = _template_snapshot(repo, tmp_path, scope)
	assert not (dest / "src" / ".private" / ".env.example").exists()
	assert not (dest / ".tools" / ".env.example").exists()
	assert "env_template_admitted" not in proc.stderr


def _regen_with_host(tmp_path, base, edit, verdict):
	"""Plan (with HOST), stage and hand off one root npm project after EDIT."""
	host, work, manifest = _regen_tree(tmp_path, {".": "package-lock.json"})
	(host / "package.json").write_text(json.dumps(base) + "\n")
	run("snapshot-workspace", host, work, manifest)
	_bump(work, ".", json.dumps({**base, **edit}))
	plan_path = tmp_path / "plan.json"
	run("lockfile-regen-plan", work, manifest, plan_path, host)
	granted = tmp_path / "granted.txt"
	granted.write_text(f"{verdict} package-lock.json\n" if verdict != "no_grant" else "")
	stage = tmp_path / "stage"
	stage.mkdir()
	assert run("lockfile-regen-stage", work, plan_path, granted, stage).stdout.strip() == "0"
	return _handoff(stage, work, plan_path, manifest, "none"), work


@pytest.mark.parametrize("verdict", ["no_grant", "not_in_grant"])
def test_lockfile_regen_ungranted_dependency_change_is_a_failure(tmp_path, verdict):
	# Issue #12220: the lockfile is now stale, so the implement step must stop
	# with BLOCKED (outcome=failed) instead of committing it.
	lines, work = _regen_with_host(tmp_path, {"name": "p"}, {"dependencies": {"ws": "^8.18.0"}}, verdict)
	assert lines == [
		f"CODEX_ISOLATION lockfile_regen project=. outcome=failed reason={verdict} refresh=none lock=package-lock.json"]
	assert (tmp_path / "lockfile-regen-failed-projects.txt").read_text() == ".\n"
	assert (work / "package-lock.json").read_text() == "{}\n"


def test_lockfile_regen_ungranted_scripts_only_change_stays_skipped(tmp_path):
	lines, _work = _regen_with_host(tmp_path, {"name": "p"}, {"scripts": {"test": "node t.js"}}, "no_grant")
	assert lines == ["CODEX_ISOLATION lockfile_regen project=. outcome=skipped reason=no_grant refresh=none"]
	assert (tmp_path / "lockfile-regen-failed-projects.txt").read_text() == ""


def _regen_with_invalid_host(tmp_path, edit):
	"""HOST commits a valid package.json, then holds an invalid edit of it (what
	the syntax-repair turn re-snapshots); WORK repairs it as EDIT."""
	host, work, manifest = _regen_tree(tmp_path, {".": "package-lock.json"})
	git(host, "init", "-q")
	git(host, "add", "package.json", "package-lock.json")
	git(host, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "base")
	(host / "package.json").write_text('{"name":"p","scripts":{"test":"node t.js"},}\n')
	run("snapshot-workspace", host, work, manifest)
	_bump(work, ".", json.dumps({"name": "p", **edit}))
	plan_path = tmp_path / "plan.json"
	run("lockfile-regen-plan", work, manifest, plan_path, host)
	granted = tmp_path / "granted.txt"
	granted.write_text("")
	stage = tmp_path / "stage"
	stage.mkdir()
	assert run("lockfile-regen-stage", work, plan_path, granted, stage).stdout.strip() == "0"
	return _handoff(stage, work, plan_path, manifest, "none")


def test_lockfile_regen_invalid_host_baseline_neutral_repair_stays_skipped(tmp_path):
	# Issue #12220 review: an unparseable HOST baseline falls back to HEAD's
	# copy, so a dependency-neutral syntax repair is not an ungranted failure.
	lines = _regen_with_invalid_host(tmp_path, {"scripts": {"test": "node t.js"}})
	assert lines == ["CODEX_ISOLATION lockfile_regen project=. outcome=skipped reason=no_grant refresh=none"]


def test_lockfile_regen_invalid_host_baseline_dependency_change_fails(tmp_path):
	lines = _regen_with_invalid_host(tmp_path, {"dependencies": {"ws": "^8.18.0"}})
	assert lines == [
		"CODEX_ISOLATION lockfile_regen project=. outcome=failed reason=no_grant refresh=none lock=package-lock.json"]


def test_lockfile_regen_resnapshot_after_rebuilt_pair_lists_nothing(tmp_path):
	# The pre-push repair turn re-snapshots the host after the main turn, so a
	# package.json + lockfile pair the main turn already rebuilt is no
	# changed project there and cannot fail the grant-less repair turn.
	host, work, manifest = _regen_tree(tmp_path, {".": "package-lock.json"})
	(host / "package.json").write_text('{"name":"p","dependencies":{"ws":"^8.18.0"}}\n')
	(host / "package-lock.json").write_text(GOOD_NPM_LOCK)
	run("snapshot-workspace", host, work, manifest)
	plan_path = tmp_path / "plan.json"
	proc = run("lockfile-regen-plan", work, manifest, plan_path, host)
	assert proc.stdout.split() == []
	assert json.loads(plan_path.read_text()) == []


def test_implement_step_lockfile_grant_source_from_plan():
	body = (REPO_ROOT / "scripts" / "implement_step_run_codex_implementation.sh").read_text(encoding="utf-8")
	start = body.index('LOCKFILE_REGEN_GRANT_PATH="${RUNTIME_DIR}/lockfile_regen_grant.txt"')
	block = body[start:body.index("export CODEX_LOCKFILE_REGEN_GRANT_FILE", start)]
	assert "--lockfile-regen-grant" in block
	assert '--plan-file "${PLAN_FILE:-}"' in block and '--comments-file "${ISSUE_COMMENTS_FILE:-}"' in block
	assert 'lockfile_regen_grant_line="source=none entries=0"' in block
	assert "^source=(issue_body|plan|none)\\ entries=[0-9]+$" in block
	assert 'echo "CODEX_ISOLATION lockfile_regen_grant ${lockfile_regen_grant_line}"' in block
	# Heal route: no grant is written and the default none line is logged.
	heal = block[block.index('if [ "${HEAL_ROUTE:-false}" = true ]; then'):block.index("elif [ -f")]
	assert "files_touched_scope_guard.py" not in heal and "lockfile_regen_grant_line=" not in heal


# ---- Lockfile regeneration: in-project `file:` folders (issue #12515) ----

def _folder_tree(tmp_path, folders=("packages/engine-protocol", "packages/web3-bzz-stub"), lock="package-lock.json"):
	"""A root project with LOCK plus the given folders, each holding a plain package.json."""
	host = tmp_path / "host"
	host.mkdir()
	(host / "package.json").write_text('{"name":"p"}\n')
	(host / lock).write_text("{}\n" if lock == "package-lock.json" else "# lock\n")
	for folder in folders:
		(host / folder).mkdir(parents=True)
		(host / folder / "package.json").write_text(json.dumps({"name": _folder_name(folder), "version": "1.0.0"}) + "\n")
	work, manifest = tmp_path / "work", tmp_path / "manifest.json"
	run("snapshot-workspace", host, work, manifest)
	return host, work, manifest


def _folder_name(folder):
	return folder.rsplit("/", 1)[-1]


FOLDER_BODY = json.dumps({"name": "p", "dependencies": {"@fun/engine-protocol": "file:packages/engine-protocol", "ws": "^8.0.0"},
	"overrides": {"web3-bzz": "file:packages/web3-bzz-stub"}}) + "\n"


def test_lockfile_regen_plan_accepts_in_project_file_folders(tmp_path):
	_host, work, manifest = _folder_tree(tmp_path)
	_bump(work, ".", FOLDER_BODY)
	plan, candidates = _plan(tmp_path, work, manifest)
	assert plan == [{"path": ".", "lock": "package-lock.json", "mode": "npm", "skip": "",
		"local_folders": ["packages/engine-protocol", "packages/web3-bzz-stub"]}]
	assert candidates == ["package-lock.json"]


@pytest.mark.parametrize("case", [
	"parent", "absolute", "home", "dot_slash", "trailing_slash", "backslash", "upper_prefix", "symlink", "symlinked_parent",
	"hidden", "node_modules", "reserved", "nested_local_spec", "nested_workspaces", "missing_manifest", "tarball",
	"too_many", "yarn", "pnpm",
])
def test_lockfile_regen_plan_still_skips_unsupported_file_specs(tmp_path, case):
	lock = {"yarn": "yarn.lock", "pnpm": "pnpm-lock.yaml"}.get(case, "package-lock.json")
	folders = [f"packages/p{index}" for index in range(17)] if case == "too_many" else ["packages/p"]
	_host, work, manifest = _folder_tree(tmp_path, folders, lock)
	spec = "file:packages/p"
	if case == "parent":
		spec = "file:../x"
	elif case == "absolute":
		spec = f"file:{work}/packages/p"
	elif case == "home":
		spec = "file:~/x"
	elif case == "dot_slash":
		spec = "file:./packages/p"
	elif case == "trailing_slash":
		spec = "file:packages/p/"
	elif case == "backslash":
		spec = "file:packages\\p"
	elif case == "upper_prefix":
		spec = "FILE:packages/p"
	elif case == "symlink":
		(work / "linked").symlink_to(work / "packages" / "p")
		spec = "file:linked"
	elif case == "symlinked_parent":
		(work / "alias").symlink_to(work / "packages")
		spec = "file:alias/p"
	elif case == "hidden":
		(work / ".hidden").mkdir()
		(work / ".hidden" / "package.json").write_text('{"name":"h"}\n')
		spec = "file:.hidden"
	elif case == "node_modules":
		(work / "node_modules" / "x").mkdir(parents=True)
		(work / "node_modules" / "x" / "package.json").write_text('{"name":"x"}\n')
		spec = "file:node_modules/x"
	elif case == "reserved":
		(work / "mode").mkdir()
		(work / "mode" / "package.json").write_text('{"name":"m"}\n')
		spec = "file:mode"
	elif case == "nested_local_spec":
		(work / "packages" / "p" / "package.json").write_text('{"name":"p","dependencies":{"q":"file:../q"}}\n')
	elif case == "nested_workspaces":
		(work / "packages" / "p" / "package.json").write_text('{"name":"p","workspaces":["a/*"]}\n')
	elif case == "missing_manifest":
		(work / "packages" / "p" / "package.json").unlink()
	elif case == "tarball":
		(work / "packages" / "p.tgz").write_bytes(b"\x1f\x8b")
		spec = "file:packages/p.tgz"
	if case == "too_many":
		body = {"dependencies": {f"p{index}": f"file:packages/p{index}" for index in range(17)}}
	else:
		body = {"dependencies": {"x": spec}}
	_bump(work, ".", json.dumps(body))
	plan, candidates = _plan(tmp_path, work, manifest)
	# An edited folder manifest is a changed project of its own, planned
	# against the root lockfile (the root is not regenerated).
	root = [item for item in plan if item["path"] == "."]
	assert [item["skip"] for item in root] == ["file_dependency"]
	assert "local_folders" not in root[0]
	assert sorted(set(candidates)) == [lock]


def test_lockfile_regen_stage_copies_only_the_file_folder_manifest(tmp_path):
	_host, work, manifest = _folder_tree(tmp_path, ("packages/engine-protocol",))
	folder = work / "packages" / "engine-protocol"
	(folder / "index.js").write_text("module.exports = 1;\n")
	(folder / "src").mkdir()
	(folder / "src" / "lib.js").write_text("x\n")
	(folder / ".npmrc").write_text("//registry.npmjs.org/:_authToken=npm_secret\n")
	_bump(work, ".", json.dumps({"name": "p", "dependencies": {"@fun/engine-protocol": "file:packages/engine-protocol"}}))
	plan_path, stage, staged = _staged(tmp_path, work, manifest, {"package-lock.json": "granted"})
	assert staged == 1
	files = sorted(str(path.relative_to(stage)) for path in stage.rglob("*") if path.is_file())
	assert files == [".codex-lock/0/mode", ".codex-lock/0/package-lock.json", ".codex-lock/0/package.json",
		".codex-lock/0/packages/engine-protocol/package.json"]
	assert (stage / ".codex-lock/0/packages/engine-protocol/package.json").read_bytes() == (folder / "package.json").read_bytes()
	assert json.loads(plan_path.read_text())[0]["index"] == 0

	# A folder replaced by a symlink after planning stages nothing.
	other = tmp_path / "other"
	other.mkdir()
	plan_path = tmp_path / "plan.json"
	run("lockfile-regen-plan", work, manifest, plan_path)
	real = tmp_path / "real-folder"
	folder.rename(real)
	folder.symlink_to(real)
	granted = tmp_path / "granted.txt"
	granted.write_text("granted package-lock.json\n")
	proc = run("lockfile-regen-stage", work, plan_path, granted, other)
	assert proc.stdout.strip() == "0"
	assert [path for path in other.rglob("*") if path.is_file()] == []
	assert json.loads(plan_path.read_text())[0]["skip"] == "stage_failed"
	assert _handoff(other, work, plan_path, manifest, "none") == [
		"CODEX_ISOLATION lockfile_regen project=. outcome=failed reason=stage_failed refresh=none"]


def _folder_lock(packages):
	return json.dumps({"lockfileVersion": 3, "packages": {"": {"name": "p"}, **packages}}) + "\n"


LINKED_PACKAGES = {
	"node_modules/@fun/engine-protocol": {"resolved": "packages/engine-protocol", "link": True},
	"node_modules/web3-bzz": {"resolved": "packages/web3-bzz-stub", "link": True},
	"packages/engine-protocol": {"name": "engine-protocol", "version": "1.0.0"},
	"packages/web3-bzz-stub": {"name": "web3-bzz-stub", "version": "1.0.0"},
	"node_modules/ws": {"version": "8.18.0", "resolved": "https://registry.npmjs.org/ws/-/ws-8.18.0.tgz", "integrity": "sha512-abc=="},
}


def _folder_staged(tmp_path):
	_host, work, manifest = _folder_tree(tmp_path)
	_bump(work, ".", FOLDER_BODY)
	plan_path, stage, staged = _staged(tmp_path, work, manifest, {"package-lock.json": "granted"})
	assert staged == 1
	return work, manifest, plan_path, stage


def test_lockfile_regen_handoff_accepts_file_folder_link_entries(tmp_path):
	work, manifest, plan_path, stage = _folder_staged(tmp_path)
	lock_text = _folder_lock(LINKED_PACKAGES)
	_resolve(stage, 0, lock_text=lock_text)
	assert _handoff(stage, work, plan_path, manifest) == [
		"CODEX_ISOLATION lockfile_regen project=. outcome=ok reason=resolved refresh=ok"]
	assert (work / "package-lock.json").read_text() == lock_text


@pytest.mark.parametrize("packages", [
	{"node_modules/other": {"resolved": "packages/other", "link": True}},
	{"node_modules/ws": {"version": "8.18.0", "resolved": "https://registry.npmjs.org/ws/-/ws-8.18.0.tgz"}},
	{"node_modules/../x": {"resolved": "packages/engine-protocol", "link": True}},
	{"node_modules": {"resolved": "packages/engine-protocol", "link": True}},
	{"node_modules/web3-bzz": {"resolved": "packages/web3-bzz-stub", "link": "true"}},
	{"packages/engine-protocol": {"resolved": "https://r/x.tgz"}},
])
def test_lockfile_regen_handoff_rejects_unknown_hashless_entries(tmp_path, packages):
	work, manifest, plan_path, stage = _folder_staged(tmp_path)
	_resolve(stage, 0, lock_text=_folder_lock(packages))
	assert _handoff(stage, work, plan_path, manifest) == [
		"CODEX_ISOLATION lockfile_regen project=. outcome=failed reason=integrity_missing refresh=none"]
	assert (work / "package-lock.json").read_text() == "{}\n"


def test_lockfile_regen_handoff_rejects_link_entries_without_staged_folders(tmp_path):
	_host, work, manifest = _regen_tree(tmp_path, {".": "package-lock.json"})
	_bump(work, ".")
	plan_path, stage, _ = _staged(tmp_path, work, manifest, {"package-lock.json": "granted"})
	_resolve(stage, 0, lock_text=_folder_lock({"node_modules/x": {"resolved": "packages/engine-protocol", "link": True}}))
	assert _handoff(stage, work, plan_path, manifest)[0].endswith("outcome=failed reason=integrity_missing refresh=none")


def test_lockfile_regen_handoff_points_links_at_the_work_copy(tmp_path):
	work, manifest, plan_path, stage = _folder_staged(tmp_path)
	before = {path: path.read_bytes() for path in (work / "packages").rglob("*") if path.is_file()}
	# An existing agent-made folder node_modules (not a prep root) is left alone.
	(work / "packages" / "web3-bzz-stub" / "node_modules").mkdir()
	(work / "packages" / "web3-bzz-stub" / "node_modules" / "keep").write_text("agent\n")
	_resolve(stage, 0, lock_text=_folder_lock(LINKED_PACKAGES))
	project = stage / ".codex-lock" / "0"
	# A stub copy (install-links) and a dangling absolute symlink at the link paths.
	(project / "node_modules" / "@fun" / "engine-protocol").mkdir(parents=True)
	(project / "node_modules" / "@fun" / "engine-protocol" / "package.json").write_text('{"name":"stub"}\n')
	(project / "node_modules" / "web3-bzz").symlink_to("/codex-lock/.codex-lock/0/packages/web3-bzz-stub")
	# Unhoisted dependencies of the folders.
	(project / "packages" / "engine-protocol" / "node_modules" / "dep").mkdir(parents=True)
	(project / "packages" / "engine-protocol" / "node_modules" / "dep" / "index.js").write_text("dep\n")
	(project / "packages" / "web3-bzz-stub" / "node_modules").mkdir()
	(project / "packages" / "web3-bzz-stub" / "node_modules" / "fresh").write_text("fresh\n")
	# The agent-made folder node_modules is kept, so the refresh is partial.
	assert _handoff(stage, work, plan_path, manifest) == [
		"CODEX_ISOLATION lockfile_regen project=. outcome=ok reason=resolved refresh=skipped"]
	engine = work / "node_modules" / "@fun" / "engine-protocol"
	bzz = work / "node_modules" / "web3-bzz"
	assert engine.is_symlink() and os.readlink(engine) == "../../packages/engine-protocol"
	assert bzz.is_symlink() and os.readlink(bzz) == "../packages/web3-bzz-stub"
	assert engine.resolve() == (work / "packages" / "engine-protocol").resolve()
	assert bzz.resolve() == (work / "packages" / "web3-bzz-stub").resolve()
	for path, data in before.items():
		assert path.read_bytes() == data
	assert (work / "packages" / "engine-protocol" / "node_modules" / "dep" / "index.js").read_text() == "dep\n"
	assert (work / "packages" / "web3-bzz-stub" / "node_modules" / "keep").read_text() == "agent\n"
	assert not (work / "packages" / "web3-bzz-stub" / "node_modules" / "fresh").exists()
	assert json.loads(manifest.read_text())["prep_roots"] == ["node_modules", "packages/engine-protocol/node_modules"]


def test_lockfile_regen_handoff_relink_refuses_a_symlinked_parent(tmp_path):
	work, manifest, plan_path, stage = _folder_staged(tmp_path)
	outside = tmp_path / "outside"
	outside.mkdir()
	_resolve(stage, 0, lock_text=_folder_lock(LINKED_PACKAGES))
	# A hostile resolver plants a symlinked scope directory at the link's parent.
	(stage / ".codex-lock" / "0" / "node_modules" / "@fun").symlink_to(outside)
	(line,) = _handoff(stage, work, plan_path, manifest)
	assert line == "CODEX_ISOLATION lockfile_regen project=. outcome=ok reason=resolved refresh=failed"
	assert list(outside.iterdir()) == []


def test_lockfile_regen_folder_only_change_fails_against_the_owner_lock(tmp_path):
	# Issue #12515 review: a changed `file:` folder manifest with an unchanged
	# root is planned against the root lockfile, so a granted lockfile fails
	# (BLOCKED) instead of being committed stale.
	host, work, manifest = _folder_tree(tmp_path)
	(host / "package.json").write_text(FOLDER_BODY)
	(work / "package.json").write_text(FOLDER_BODY)
	run("snapshot-workspace", host, work, manifest)
	(work / "packages" / "engine-protocol" / "package.json").write_text(
		json.dumps({"name": "engine-protocol", "version": "1.0.0", "dependencies": {"ws": "^8.0.0"}}) + "\n")
	plan, candidates = _plan(tmp_path, work, manifest)
	assert plan == [{"path": "packages/engine-protocol", "lock": "package-lock.json", "mode": "npm", "skip": "file_dependency",
		"file_folder_member": True}]
	assert candidates == ["package-lock.json"]
	plan_path, stage, staged = _staged(tmp_path, work, manifest, {"package-lock.json": "granted"})
	assert staged == 0
	assert _handoff(stage, work, plan_path, manifest) == [
		"CODEX_ISOLATION lockfile_regen project=packages/engine-protocol outcome=failed reason=file_dependency refresh=none"]


@pytest.mark.parametrize("verdict", ["no_grant", "not_in_grant"])
def test_lockfile_regen_folder_only_change_fails_against_an_ungranted_owner_lock(tmp_path, verdict):
	# Issue #12515 review: an ungranted owner lockfile is stale too, so the
	# folder member fails naming it (issue #12220) instead of being skipped.
	host, work, manifest = _folder_tree(tmp_path)
	(host / "package.json").write_text(FOLDER_BODY)
	(work / "package.json").write_text(FOLDER_BODY)
	run("snapshot-workspace", host, work, manifest)
	(work / "packages" / "engine-protocol" / "package.json").write_text(
		json.dumps({"name": "engine-protocol", "version": "1.0.0", "dependencies": {"ws": "^8.0.0"}}) + "\n")
	verdicts = {} if verdict == "no_grant" else {"package-lock.json": verdict}
	plan_path, stage, staged = _staged(tmp_path, work, manifest, verdicts)
	assert staged == 0
	(line,) = _handoff(stage, work, plan_path, manifest)
	assert line.startswith(f"CODEX_ISOLATION lockfile_regen project=packages/engine-protocol outcome=failed reason={verdict} ")
	assert line.endswith("lock=package-lock.json")


def test_lockfile_regen_dependency_neutral_folder_change_stays_skipped_when_ungranted(tmp_path):
	host, work, manifest = _folder_tree(tmp_path)
	(host / "package.json").write_text(FOLDER_BODY)
	(work / "package.json").write_text(FOLDER_BODY)
	run("snapshot-workspace", host, work, manifest)
	(work / "packages" / "engine-protocol" / "package.json").write_text(
		json.dumps({"name": "engine-protocol", "version": "1.0.0", "description": "x"}) + "\n")
	plan_path, granted, stage = tmp_path / "plan.json", tmp_path / "granted.txt", tmp_path / "stage"
	run("lockfile-regen-plan", work, manifest, plan_path, host)
	assert json.loads(plan_path.read_text())[0]["deps_unchanged"] is True
	granted.write_text("")
	stage.mkdir()
	run("lockfile-regen-stage", work, plan_path, granted, stage)
	assert _handoff(stage, work, plan_path, manifest) == [
		"CODEX_ISOLATION lockfile_regen project=packages/engine-protocol outcome=skipped reason=file_dependency refresh=none"]


def test_lockfile_regen_folder_change_is_covered_by_a_regenerated_owner(tmp_path):
	# The root is regenerated with the folder staged: the folder stays
	# no_lockfile, and its dependency change clears the root's deps_unchanged.
	host, work, manifest = _folder_tree(tmp_path)
	(host / "package.json").write_text(FOLDER_BODY)
	run("snapshot-workspace", host, work, manifest)
	(work / "package.json").write_text(FOLDER_BODY.replace('"name": "p"', '"name": "p", "description": "x"'))
	(work / "packages" / "engine-protocol" / "package.json").write_text(
		json.dumps({"name": "engine-protocol", "version": "1.0.0", "dependencies": {"ws": "^8.0.0"}}) + "\n")
	plan, _ = _plan(tmp_path, work, manifest)
	assert plan == [
		{"path": ".", "lock": "package-lock.json", "mode": "npm", "skip": "",
			"local_folders": ["packages/engine-protocol", "packages/web3-bzz-stub"]},
		{"path": "packages/engine-protocol", "lock": "", "mode": "", "skip": "no_lockfile"},
	]
