#!/usr/bin/env python3
"""Regression tests for git-environment isolation in ai_memory_lib.

The implement / review_autofix / validate workflows export GIT_DIR and
GIT_WORK_TREE so later workflow steps share the main checkout's object
store and a per-issue work tree. Those variables leaked into memory-helper
git subprocesses, which operate on an isolated repo addressed purely via
``cwd``. ``git clone`` then aborted with
"fatal: working tree '<workspace>' already exists." (exit 128), and other
git commands could be rebound to the host repo.

These tests pin that the memory git helpers strip the repo-pinning git
variables so each subprocess resolves its repository from ``cwd``.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
MODULE_PATH = REPO_ROOT / "scripts" / "ai_memory_lib.py"

if str(REPO_ROOT) not in sys.path:
	sys.path.insert(0, str(REPO_ROOT))

spec = importlib.util.spec_from_file_location("ai_memory_lib", MODULE_PATH)
assert spec is not None and spec.loader is not None
ai_memory_lib = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = ai_memory_lib
spec.loader.exec_module(ai_memory_lib)


@contextlib.contextmanager
def _patched_env(updates: dict[str, str]):
	original = {key: os.environ.get(key) for key in updates}
	try:
		os.environ.update(updates)
		yield
	finally:
		for key, value in original.items():
			if value is None:
				os.environ.pop(key, None)
			else:
				os.environ[key] = value


def _git_process_env() -> dict[str, str]:
	return ai_memory_lib._git_subprocess_env()


def _git(cwd: Path, *args: str) -> None:
	subprocess.run(
		["git", *args],
		cwd=str(cwd),
		check=True,
		capture_output=True,
		text=True,
		env=_git_process_env(),
	)


def _init_source_repo(root: Path) -> Path:
	"""Create a tiny git repo with a single committed file."""
	repo = root / "source"
	repo.mkdir(parents=True, exist_ok=True)
	_git(repo, "init", "--quiet", "--initial-branch=main")
	# Keep the sandbox hermetic on machines with global gpg/ssh signing.
	_git(repo, "config", "commit.gpgsign", "false")
	_git(repo, "config", "tag.gpgsign", "false")
	_git(repo, "config", "user.email", "codex@users.noreply.github.com")
	_git(repo, "config", "user.name", "codex-bot")
	(repo / "marker.txt").write_text("hello\n", encoding="utf-8")
	_git(repo, "add", "marker.txt")
	_git(repo, "commit", "--quiet", "-m", "seed")
	return repo


@contextlib.contextmanager
def _leaked_git_env(git_dir: Path, work_tree: Path):
	"""Emulate the workflow exporting GIT_DIR / GIT_WORK_TREE."""
	with _patched_env({
		"GIT_DIR": str(git_dir),
		"GIT_WORK_TREE": str(work_tree),
	}):
		yield


def test_git_subprocess_env_strips_repo_pinning_vars() -> None:
	updates = {var: f"/host/{var.lower()}" for var in ai_memory_lib._GIT_LOCATION_ENV_VARS}
	updates["PATH"] = os.environ.get("PATH", "/usr/bin")
	updates["GH_TOKEN"] = "sentinel-token"

	with _patched_env(updates):
		env = ai_memory_lib._git_subprocess_env()

	for var in ai_memory_lib._GIT_LOCATION_ENV_VARS:
		assert var not in env, f"{var} leaked into git env"
	# Unrelated environment must be preserved.
	assert env.get("GH_TOKEN") == "sentinel-token"
	assert env.get("PATH") == updates["PATH"]


def test_git_subprocess_env_includes_dir_and_work_tree() -> None:
	assert "GIT_DIR" in ai_memory_lib._GIT_LOCATION_ENV_VARS
	assert "GIT_WORK_TREE" in ai_memory_lib._GIT_LOCATION_ENV_VARS


def test_run_git_clone_survives_polluted_workspace_env() -> None:
	# End-to-end repro of the failing run: with GIT_DIR/GIT_WORK_TREE pointing at
	# an existing work tree, an unsanitized `git clone` aborts with exit 128.
	# _run_git must succeed because it strips those vars.
	with tempfile.TemporaryDirectory(prefix="memory-git-env-") as td:
		root = Path(td)
		source = _init_source_repo(root)
		work_tree = root / "existing-work-tree"
		work_tree.mkdir()

		with _leaked_git_env(source / ".git", work_tree):
			dst = root / "clone"
			proc = ai_memory_lib._run_git(
				root,
				["clone", "--no-tags", "--quiet", str(source), str(dst)],
				check=False,
			)

		assert proc.returncode == 0, (
			f"clone failed under polluted env: rc={proc.returncode} stderr={proc.stderr!r}"
		)
		assert (dst / "marker.txt").read_text(encoding="utf-8") == "hello\n"


def test_run_git_check_true_preserves_real_clone_error_under_polluted_env() -> None:
	# With polluted workspace env, the sanitized subprocess must surface the
	# clone's real failure instead of the inherited work-tree collision error.
	with tempfile.TemporaryDirectory(prefix="memory-git-env-") as td:
		root = Path(td)
		source = _init_source_repo(root)
		work_tree = root / "existing-work-tree"
		work_tree.mkdir()
		dst = root / "clone"
		dst.mkdir()
		(dst / "junk.txt").write_text("junk\n", encoding="utf-8")

		with _leaked_git_env(source / ".git", work_tree):
			try:
				ai_memory_lib._run_git(root, ["clone", "--no-tags", "--quiet", str(source), str(dst)])
			except ai_memory_lib.MemoryGitError as exc:
				message = str(exc)
			else:
				raise AssertionError("expected MemoryGitError from non-empty destination clone")

		stderr = message.partition("stderr:\n")[2]
		assert str(dst) in stderr
		assert str(work_tree) not in stderr


def test_clone_for_memory_branch_ignores_leaked_git_dir_and_work_tree() -> None:
	with tempfile.TemporaryDirectory(prefix="memory-git-env-") as td:
		root = Path(td)
		source = _init_source_repo(root)
		# An *existing* work-tree dir is what made `git clone` abort with
		# "working tree '...' already exists." before the fix.
		leaked_work_tree = root / "existing-work-tree"
		leaked_work_tree.mkdir()

		with _leaked_git_env(source / ".git", leaked_work_tree):
			clone_dir = ai_memory_lib._clone_for_memory_branch(source, "ai-memory")

		try:
			assert (Path(clone_dir) / "marker.txt").read_text(encoding="utf-8") == "hello\n"
			head_branch = subprocess.run(
				["git", "rev-parse", "--abbrev-ref", "HEAD"],
				cwd=clone_dir,
				check=True,
				capture_output=True,
				text=True,
				env=_git_process_env(),
			).stdout.strip()
			assert head_branch == "ai-memory"
		finally:
			shutil.rmtree(clone_dir, ignore_errors=True)


def test_resolve_origin_url_uses_host_repo_via_leaked_git_dir() -> None:
	# Repro of the implement-workflow "Claim /approved command" failure
	# (issues #3186 / #3188): repo_root is the per-issue work tree exported as
	# GIT_WORK_TREE, which is *not* itself a git directory; the host repo is
	# reachable only via the exported GIT_DIR. _resolve_origin_url must return
	# the host repo's configured origin, not the bare work-tree path (which is
	# not a clonable repository and makes the subsequent clone abort exit 128).
	with tempfile.TemporaryDirectory(prefix="memory-git-env-") as td:
		root = Path(td)
		source = _init_source_repo(root)
		upstream = root / "upstream.git"
		_git(root, "clone", "--bare", "--quiet", str(source), str(upstream))
		_git(source, "remote", "add", "origin", str(upstream))

		leaked_work_tree = root / "issue-work-tree"
		leaked_work_tree.mkdir()  # pure work tree — no .git inside

		with _leaked_git_env(source / ".git", leaked_work_tree):
			origin = ai_memory_lib._resolve_origin_url(leaked_work_tree)

		assert origin == str(upstream), (
			f"expected host origin {upstream}, got {origin!r}"
		)


def test_clone_for_memory_branch_resolves_origin_from_leaked_git_dir() -> None:
	# End-to-end: cloning the memory branch must succeed even when repo_root is
	# a work tree whose .git lives elsewhere (host repo via GIT_DIR). Before the
	# fix the origin fell back to the bare work-tree path and the clone failed.
	with tempfile.TemporaryDirectory(prefix="memory-git-env-") as td:
		root = Path(td)
		source = _init_source_repo(root)
		upstream = root / "upstream.git"
		_git(root, "clone", "--bare", "--quiet", str(source), str(upstream))
		_git(source, "remote", "add", "origin", str(upstream))

		leaked_work_tree = root / "issue-work-tree"
		leaked_work_tree.mkdir()

		with _leaked_git_env(source / ".git", leaked_work_tree):
			clone_dir = ai_memory_lib._clone_for_memory_branch(leaked_work_tree, "ai-memory")

		try:
			assert (Path(clone_dir) / "marker.txt").read_text(encoding="utf-8") == "hello\n"
			head_branch = subprocess.run(
				["git", "rev-parse", "--abbrev-ref", "HEAD"],
				cwd=clone_dir,
				check=True,
				capture_output=True,
				text=True,
				env=_git_process_env(),
			).stdout.strip()
			assert head_branch == "ai-memory"
		finally:
			shutil.rmtree(clone_dir, ignore_errors=True)


def _git_out(cwd: Path, *args: str) -> str:
	return subprocess.run(
		["git", *args],
		cwd=str(cwd),
		check=True,
		capture_output=True,
		text=True,
		env=_git_process_env(),
	).stdout.strip()


def _init_upstream_with_memory_branch(root: Path) -> dict[str, object]:
	"""Build a bare upstream with ``main``, ``feature`` and a multi-commit ``ai-memory``.

	The host checkout's origin is a ``file://`` URL: git ignores ``--depth`` for
	plain-path clones, so only a URL exercises the shallow memory clone.
	"""
	source = _init_source_repo(root)
	main_sha = _git_out(source, "rev-parse", "HEAD")
	_git(source, "checkout", "--quiet", "-b", "feature")
	(source / "feature.txt").write_text("feature\n", encoding="utf-8")
	_git(source, "add", "feature.txt")
	_git(source, "commit", "--quiet", "-m", "feature work")
	feature_sha = _git_out(source, "rev-parse", "HEAD")
	_git(source, "checkout", "--quiet", "-b", "ai-memory", "main")
	for index in range(3):
		(source / "memory.txt").write_text(f"memory {index}\n", encoding="utf-8")
		_git(source, "add", "memory.txt")
		_git(source, "commit", "--quiet", "-m", f"memory write {index}")
	memory_sha = _git_out(source, "rev-parse", "HEAD")
	_git(source, "checkout", "--quiet", "main")

	upstream = root / "upstream.git"
	_git(root, "clone", "--quiet", "--bare", str(source), str(upstream))
	host = root / "host"
	_git(root, "clone", "--quiet", "--branch", "main", upstream.as_uri(), str(host))
	return {
		"upstream": upstream,
		"host": host,
		"main_sha": main_sha,
		"feature_sha": feature_sha,
		"memory_sha": memory_sha,
	}


def test_clone_for_memory_branch_is_shallow_and_single_branch() -> None:
	# Run 40752760153: every memory write cloned the whole repository
	# (4,000+ branches and the 260k-commit ai-memory history), 135-209 s per
	# clone, until memory maintenance hit its 20-minute job timeout. The write
	# clone must fetch only the memory branch tip.
	with tempfile.TemporaryDirectory(prefix="memory-git-env-") as td:
		root = Path(td)
		fixture = _init_upstream_with_memory_branch(root)
		leaked_work_tree = root / "existing-work-tree"
		leaked_work_tree.mkdir()

		with _leaked_git_env(Path(fixture["host"]) / ".git", leaked_work_tree):
			clone_dir = Path(ai_memory_lib._clone_for_memory_branch(Path(fixture["host"]), "ai-memory"))

		try:
			assert _git_out(clone_dir, "rev-parse", "--abbrev-ref", "HEAD") == "ai-memory"
			assert _git_out(clone_dir, "rev-parse", "HEAD") == fixture["memory_sha"]
			assert (clone_dir / "memory.txt").read_text(encoding="utf-8") == "memory 2\n"
			assert _git_out(clone_dir, "rev-parse", "--is-shallow-repository") == "true"
			assert _git_out(clone_dir, "rev-list", "--count", "HEAD") == "1"
			remote_refs = _git_out(clone_dir, "for-each-ref", "--format=%(refname)", "refs/remotes")
			assert remote_refs.splitlines() == ["refs/remotes/origin/ai-memory"]
			feature_present = subprocess.run(
				["git", "cat-file", "-e", f"{fixture['feature_sha']}^{{commit}}"],
				cwd=str(clone_dir),
				check=False,
				capture_output=True,
				env=_git_process_env(),
			).returncode == 0
			assert not feature_present, "unrelated branch objects were fetched"
		finally:
			shutil.rmtree(clone_dir, ignore_errors=True)


def test_persist_memory_operation_rebases_shallow_clone_after_concurrent_push() -> None:
	# The push-retry path fetches the memory branch and rebases onto it. That
	# must still work from a depth-1 clone when another run lands a commit on
	# ai-memory between our clone and our push.
	with tempfile.TemporaryDirectory(prefix="memory-git-env-") as td:
		root = Path(td)
		fixture = _init_upstream_with_memory_branch(root)
		upstream = Path(fixture["upstream"])

		def operation(clone_dir: Path) -> dict[str, str]:
			competitor = root / "competitor"
			_git(root, "clone", "--quiet", "--branch", "ai-memory", upstream.as_uri(), str(competitor))
			_git(competitor, "config", "commit.gpgsign", "false")
			_git(competitor, "config", "user.email", "codex@users.noreply.github.com")
			_git(competitor, "config", "user.name", "codex-bot")
			(competitor / "concurrent.txt").write_text("other run\n", encoding="utf-8")
			_git(competitor, "add", "concurrent.txt")
			_git(competitor, "commit", "--quiet", "-m", "concurrent write")
			_git(competitor, "push", "--quiet", "origin", "HEAD:refs/heads/ai-memory")
			(clone_dir / "ai-memory" / "tasks" / "record.json").write_text("{}\n", encoding="utf-8")
			return {"competitor_sha": _git_out(competitor, "rev-parse", "HEAD")}

		original_backoff = ai_memory_lib._push_retry_backoff_seconds
		ai_memory_lib._push_retry_backoff_seconds = lambda attempt: 0.0
		try:
			result = ai_memory_lib.persist_memory_operation(
				Path(fixture["host"]),
				memory_branch="ai-memory",
				memory_root_relative="ai-memory",
				push_retries=3,
				commit_message="test memory write",
				operation=operation,
			)
		finally:
			ai_memory_lib._push_retry_backoff_seconds = original_backoff

		assert result["did_push"] is True
		assert result["push_attempts"] == 2, result
		upstream_tip = _git_out(upstream, "rev-parse", "refs/heads/ai-memory")
		assert upstream_tip == result["commit_sha"]
		competitor_sha = result["operation_result"]["competitor_sha"]
		assert _git_out(upstream, "rev-parse", f"{upstream_tip}^") == competitor_sha
		# Full history is intact on the server: the original memory commits and
		# the root are still ancestors of the new tip.
		subprocess.run(
			["git", "merge-base", "--is-ancestor", str(fixture["memory_sha"]), upstream_tip],
			cwd=str(upstream),
			check=True,
			env=_git_process_env(),
		)
		assert _git_out(upstream, "rev-list", "--count", upstream_tip) == "6"
		tree_files = _git_out(upstream, "ls-tree", "-r", "--name-only", upstream_tip).splitlines()
		assert "concurrent.txt" in tree_files
		assert "ai-memory/tasks/record.json" in tree_files


def test_clone_for_memory_branch_falls_back_to_full_clone_when_fast_clone_fails() -> None:
	with tempfile.TemporaryDirectory(prefix="memory-git-env-") as td:
		root = Path(td)
		fixture = _init_upstream_with_memory_branch(root)
		original_run_git = ai_memory_lib._run_git
		fast_clone_calls: list[list[str]] = []

		def failing_fast_clone(cwd: Path, args: list[str], check: bool = True, **kwargs: object):
			if args[:1] == ["clone"] and "--depth" in args:
				fast_clone_calls.append(list(args))
				return subprocess.CompletedProcess(["git", *args], 128, "", "fatal: simulated failure\n")
			return original_run_git(cwd, args, check, **kwargs)

		ai_memory_lib._run_git = failing_fast_clone
		try:
			clone_dir = Path(ai_memory_lib._clone_for_memory_branch(Path(fixture["host"]), "ai-memory"))
		finally:
			ai_memory_lib._run_git = original_run_git

		try:
			assert len(fast_clone_calls) == 1
			assert _git_out(clone_dir, "rev-parse", "--abbrev-ref", "HEAD") == "ai-memory"
			assert _git_out(clone_dir, "rev-parse", "HEAD") == fixture["memory_sha"]
			assert _git_out(clone_dir, "rev-parse", "--is-shallow-repository") == "false"
		finally:
			shutil.rmtree(clone_dir, ignore_errors=True)



# --- Sparse write checkout (issue #10497) -----------------------------------

_SPARSE_RUN_ID = "run-10497"


@contextlib.contextmanager
def _unset_env(*names: str):
	original = {name: os.environ.get(name) for name in names}
	try:
		for name in names:
			os.environ.pop(name, None)
		yield
	finally:
		for name, value in original.items():
			if value is None:
				os.environ.pop(name, None)
			else:
				os.environ[name] = value


def _init_upstream_with_sparse_memory_store(root: Path, memory_root_dir: str = "ai-memory") -> dict[str, object]:
	"""Bare upstream whose ``ai-memory`` branch is shaped like the live store.

	The memory root holds the real schemas and config plus many files under
	``archive/`` and ``tasks/`` that a run-ledger write never needs.
	"""
	source = _init_source_repo(root)
	_git(source, "checkout", "--quiet", "-b", "ai-memory")
	store = source / memory_root_dir
	shutil.copytree(REPO_ROOT / "ai-memory" / "schemas", store / "schemas")
	shutil.copytree(REPO_ROOT / "ai-memory" / "config", store / "config")
	for index in range(40):
		archive_file = store / "archive" / "monthly" / "2026-01" / f"record-{index}.json"
		archive_file.parent.mkdir(parents=True, exist_ok=True)
		archive_file.write_text(f'{{"index": {index}}}\n', encoding="utf-8")
	for index in range(20):
		task_file = store / "tasks" / "issue-1" / "candidates" / f"mem-{index}.json"
		task_file.parent.mkdir(parents=True, exist_ok=True)
		task_file.write_text(f'{{"index": {index}}}\n', encoding="utf-8")
	other_ledger = store / "runs" / "run-other" / "ledger" / "events.jsonl"
	other_ledger.parent.mkdir(parents=True, exist_ok=True)
	other_ledger.write_text('{"other": true}\n', encoding="utf-8")
	_git(source, "add", "-A")
	_git(source, "commit", "--quiet", "-m", "seed memory store")
	memory_sha = _git_out(source, "rev-parse", "HEAD")
	_git(source, "checkout", "--quiet", "main")

	upstream = root / "upstream.git"
	_git(root, "clone", "--quiet", "--bare", str(source), str(upstream))
	# Serve partial clones like GitHub does, so the sparse write's blobless
	# clone (--filter=blob:none) and its lazy blob fetches are exercised.
	_git(upstream, "config", "uploadpack.allowFilter", "true")
	_git(upstream, "config", "uploadpack.allowAnySHA1InWant", "true")
	host = root / "host"
	_git(root, "clone", "--quiet", "--branch", "main", upstream.as_uri(), str(host))
	return {"upstream": upstream, "host": host, "memory_sha": memory_sha}


def _clone_files(clone_dir: Path) -> list[str]:
	return sorted(
		path.relative_to(clone_dir).as_posix()
		for path in clone_dir.rglob("*")
		if path.is_file() and ".git" not in path.relative_to(clone_dir).parts
	)


@contextlib.contextmanager
def _capture_write_clones():
	"""Record the files of every write clone before persist removes it."""
	captured: list[list[str]] = []
	original_clone = ai_memory_lib._clone_for_memory_branch

	def capturing_clone(repo_root: Path, memory_branch: str, *args: object, **kwargs: object) -> Path:
		clone_dir = Path(original_clone(repo_root, memory_branch, *args, **kwargs))
		captured.append(_clone_files(clone_dir))
		return clone_dir

	ai_memory_lib._clone_for_memory_branch = capturing_clone
	try:
		yield captured
	finally:
		ai_memory_lib._clone_for_memory_branch = original_clone


def _record_ledger_operation(memory_root_relative: str = "ai-memory", extra=None):
	def operation(clone_dir: Path) -> dict[str, object]:
		memory_root = ai_memory_lib.resolve_memory_root_dir(clone_dir, memory_root_relative)
		entry = ai_memory_lib.record_run_event(
			memory_root,
			run_id=_SPARSE_RUN_ID,
			workflow="review",
			event_type="run_substate",
			status="info",
			message="sparse write test",
			issue_number=10497,
			pr_number=None,
			actor="codex-bot",
			metadata={"phase": "review"},
		)
		if extra is not None:
			extra(clone_dir)
		return {"event": entry}

	return operation


def _persist_ledger_event(host: Path, *, operation=None, sparse_paths=None, memory_root_relative: str = "ai-memory") -> dict:
	return ai_memory_lib.persist_memory_operation(
		host,
		memory_branch="ai-memory",
		memory_root_relative=memory_root_relative,
		push_retries=3,
		commit_message="ai-memory: record run event [review]",
		operation=operation or _record_ledger_operation(memory_root_relative),
		sparse_paths=sparse_paths,
	)


def _tip_name_status(upstream: Path) -> list[str]:
	tip = _git_out(upstream, "rev-parse", "refs/heads/ai-memory")
	return _git_out(upstream, "diff", "--name-status", f"{tip}^", tip).splitlines()


def test_record_run_event_sparse_clone_commits_only_the_ledger_line() -> None:
	with tempfile.TemporaryDirectory(prefix="memory-sparse-") as td, _unset_env("SUPPORT_AI_MEMORY_DIR"), _patched_env({"AI_MEMORY_SPARSE_WRITE_ENABLED": "true"}):
		root = Path(td)
		fixture = _init_upstream_with_sparse_memory_store(root)
		upstream = Path(fixture["upstream"])
		original_apply = ai_memory_lib._apply_memory_write_sparse_checkout
		clone_filters: list[str] = []

		def recording_apply(temp_dir: Path, *args: object, **kwargs: object) -> None:
			clone_filters.append(_git_out(Path(temp_dir), "config", "--get", "remote.origin.partialclonefilter"))
			return original_apply(temp_dir, *args, **kwargs)

		ai_memory_lib._apply_memory_write_sparse_checkout = recording_apply
		try:
			with _capture_write_clones() as captured:
				result = _persist_ledger_event(
					Path(fixture["host"]),
					sparse_paths=ai_memory_lib.run_event_sparse_paths(_SPARSE_RUN_ID),
				)
		finally:
			ai_memory_lib._apply_memory_write_sparse_checkout = original_apply

		assert result["did_push"] is True
		assert result["sparse"] is True
		# The sparse clone is blobless: blobs outside the cone are never fetched.
		assert clone_filters == ["blob:none"], clone_filters
		assert len(captured) == 1, captured
		clone_files = captured[0]
		assert not any("/archive/" in name or "/tasks/" in name for name in clone_files), clone_files
		assert not any("run-other" in name for name in clone_files), clone_files
		assert "ai-memory/schemas/run_ledger_entry.v1.json" in clone_files
		assert result["checkout_files"] == len(clone_files)

		ledger_path = f"ai-memory/runs/{_SPARSE_RUN_ID}/ledger/events.jsonl"
		assert _tip_name_status(upstream) == [f"A\t{ledger_path}"]
		tip = _git_out(upstream, "rev-parse", "refs/heads/ai-memory")
		assert _git_out(upstream, "diff", "--numstat", f"{tip}^", tip) == f"1\t0\t{ledger_path}"
		# No deletions or mode changes: the only summary line is the new file.
		assert _git_out(upstream, "diff", "--summary", f"{tip}^", tip) == f"create mode 100644 {ledger_path}"
		assert _git_out(upstream, "rev-parse", f"{tip}^") == fixture["memory_sha"]


def test_sparse_write_switch_off_uses_full_checkout() -> None:
	with tempfile.TemporaryDirectory(prefix="memory-sparse-") as td, _unset_env("SUPPORT_AI_MEMORY_DIR"), _patched_env({"AI_MEMORY_SPARSE_WRITE_ENABLED": "false"}):
		root = Path(td)
		fixture = _init_upstream_with_sparse_memory_store(root)
		host = Path(fixture["host"])
		original_run_git = ai_memory_lib._run_git
		git_calls: list[list[str]] = []

		def spying_run_git(cwd: Path, args: list[str], check: bool = True, **kwargs: object):
			git_calls.append(list(args))
			return original_run_git(cwd, args, check, **kwargs)

		def call_shape(calls: list[list[str]]) -> list[list[str]]:
			# Clone targets and origin URLs differ per call; compare the rest.
			return [[arg for arg in call if not arg.startswith("/") and "://" not in arg] for call in calls]

		ai_memory_lib._run_git = spying_run_git
		try:
			with _capture_write_clones() as captured:
				switched_off = _persist_ledger_event(host, sparse_paths=ai_memory_lib.run_event_sparse_paths(_SPARSE_RUN_ID))
			switched_off_calls = list(git_calls)
			git_calls.clear()
			legacy = _persist_ledger_event(host, sparse_paths=None)
			legacy_calls = list(git_calls)
		finally:
			ai_memory_lib._run_git = original_run_git

		assert switched_off["did_push"] is True and legacy["did_push"] is True
		assert switched_off["sparse"] is False
		assert switched_off["checkout_files"] == -1
		assert "sparse" not in legacy and "checkout_files" not in legacy
		assert call_shape(switched_off_calls) == call_shape(legacy_calls)
		assert not any(call[:1] == ["sparse-checkout"] or "--no-checkout" in call for call in switched_off_calls)
		assert any("/archive/" in name for name in captured[0])
		assert any("/tasks/" in name for name in captured[0])


def test_sparse_setup_failure_falls_back_to_full_checkout() -> None:
	with tempfile.TemporaryDirectory(prefix="memory-sparse-") as td, _unset_env("SUPPORT_AI_MEMORY_DIR", "AI_MEMORY_SPARSE_WRITE_ENABLED"):
		root = Path(td)
		fixture = _init_upstream_with_sparse_memory_store(root)
		original_apply = ai_memory_lib._apply_memory_write_sparse_checkout

		def failing_apply(*_args: object, **_kwargs: object) -> None:
			raise ai_memory_lib._MemorySparseWriteFallback("sparse_set_failed")

		stderr = io.StringIO()
		ai_memory_lib._apply_memory_write_sparse_checkout = failing_apply
		try:
			with _capture_write_clones() as captured, contextlib.redirect_stderr(stderr):
				result = _persist_ledger_event(
					Path(fixture["host"]),
					sparse_paths=ai_memory_lib.run_event_sparse_paths(_SPARSE_RUN_ID),
				)
		finally:
			ai_memory_lib._apply_memory_write_sparse_checkout = original_apply

		fallback_lines = [line for line in stderr.getvalue().splitlines() if "sparse write checkout fell back" in line]
		assert fallback_lines == ["ai-memory: sparse write checkout fell back to full checkout (reason=sparse_set_failed)"]
		assert result["did_push"] is True
		assert result["sparse"] is False
		assert any("/archive/" in name for name in captured[-1])
		assert result["checkout_files"] == len(captured[-1])
		ledger_path = f"ai-memory/runs/{_SPARSE_RUN_ID}/ledger/events.jsonl"
		assert _tip_name_status(Path(fixture["upstream"])) == [f"A\t{ledger_path}"]


def test_sparse_fast_clone_failure_logs_sparse_fallback() -> None:
	with tempfile.TemporaryDirectory(prefix="memory-sparse-") as td, _unset_env("SUPPORT_AI_MEMORY_DIR", "AI_MEMORY_SPARSE_WRITE_ENABLED", "AI_MEMORY_CLONE_DIAGNOSTICS"):
		root = Path(td)
		fixture = _init_upstream_with_sparse_memory_store(root)
		original_run_git = ai_memory_lib._run_git
		clone_calls: list[list[str]] = []

		def rejecting_filter(cwd: Path, args: list[str], check: bool = True, **kwargs: object):
			if args[:1] == ["clone"]:
				clone_calls.append(list(args))
			if args[:1] == ["clone"] and "--filter=blob:none" in args:
				return subprocess.CompletedProcess(["git", *args], 129, "", "error: unknown option `filter=blob:none'\n")
			return original_run_git(cwd, args, check, **kwargs)

		stderr = io.StringIO()
		ai_memory_lib._run_git = rejecting_filter
		try:
			with contextlib.redirect_stderr(stderr):
				result = _persist_ledger_event(
					Path(fixture["host"]),
					sparse_paths=ai_memory_lib.run_event_sparse_paths(_SPARSE_RUN_ID),
				)
		finally:
			ai_memory_lib._run_git = original_run_git

		fallback_lines = [line for line in stderr.getvalue().splitlines() if "sparse write checkout fell back" in line]
		assert fallback_lines == ["ai-memory: sparse write checkout fell back to full checkout (reason=clone_failed)"]
		# The retry is today's shallow single-branch clone, not the full-history clone.
		assert len(clone_calls) == 2, clone_calls
		assert "--single-branch" in clone_calls[1] and "--depth" in clone_calls[1], clone_calls
		assert "--filter=blob:none" not in clone_calls[1] and "--no-checkout" not in clone_calls[1], clone_calls
		assert result["did_push"] is True
		assert result["sparse"] is False
		assert _tip_name_status(Path(fixture["upstream"])) == [f"A\tai-memory/runs/{_SPARSE_RUN_ID}/ledger/events.jsonl"]


def test_sparse_write_with_single_branch_clone_off_logs_fallback() -> None:
	with tempfile.TemporaryDirectory(prefix="memory-sparse-") as td, _unset_env("SUPPORT_AI_MEMORY_DIR", "AI_MEMORY_SPARSE_WRITE_ENABLED"), _patched_env({"AI_MEMORY_SINGLE_BRANCH_CLONE_ENABLED": "false"}):
		root = Path(td)
		fixture = _init_upstream_with_sparse_memory_store(root)
		stderr = io.StringIO()
		with contextlib.redirect_stderr(stderr):
			result = _persist_ledger_event(
				Path(fixture["host"]),
				sparse_paths=ai_memory_lib.run_event_sparse_paths(_SPARSE_RUN_ID),
			)

		fallback_lines = [line for line in stderr.getvalue().splitlines() if "sparse write checkout fell back" in line]
		assert fallback_lines == ["ai-memory: sparse write checkout fell back to full checkout (reason=single_branch_off)"]
		assert result["did_push"] is True
		assert result["sparse"] is False
		assert _tip_name_status(Path(fixture["upstream"])) == [f"A\tai-memory/runs/{_SPARSE_RUN_ID}/ledger/events.jsonl"]


def test_sparse_fallback_logs_once_across_transient_clone_retry() -> None:
	# A transient failure of the clone after a logged fallback makes the
	# write-clone retry wrapper call again; the retry must take the plain
	# clone, so the fallback line still prints exactly once.
	with tempfile.TemporaryDirectory(prefix="memory-sparse-") as td, _unset_env("SUPPORT_AI_MEMORY_DIR", "AI_MEMORY_SPARSE_WRITE_ENABLED"), _patched_env({"AI_MEMORY_SINGLE_BRANCH_CLONE_ENABLED": "false"}):
		root = Path(td)
		fixture = _init_upstream_with_sparse_memory_store(root)
		original_full_clone = ai_memory_lib._full_repo_clone_for_memory_branch
		original_backoff = ai_memory_lib._push_retry_backoff_seconds
		full_clone_calls: list[int] = []

		def flaky_full_clone(*args: object, **kwargs: object) -> Path:
			full_clone_calls.append(1)
			if len(full_clone_calls) == 1:
				raise ai_memory_lib.MemoryGitError("git clone failed with exit 128\nstderr:\nfatal: unable to access: The requested URL returned error: 403\n")
			return original_full_clone(*args, **kwargs)

		stderr = io.StringIO()
		ai_memory_lib._full_repo_clone_for_memory_branch = flaky_full_clone
		ai_memory_lib._push_retry_backoff_seconds = lambda *_args, **_kwargs: 0.0
		try:
			with contextlib.redirect_stderr(stderr):
				result = _persist_ledger_event(
					Path(fixture["host"]),
					sparse_paths=ai_memory_lib.run_event_sparse_paths(_SPARSE_RUN_ID),
				)
		finally:
			ai_memory_lib._full_repo_clone_for_memory_branch = original_full_clone
			ai_memory_lib._push_retry_backoff_seconds = original_backoff

		fallback_lines = [line for line in stderr.getvalue().splitlines() if "sparse write checkout fell back" in line]
		assert fallback_lines == ["ai-memory: sparse write checkout fell back to full checkout (reason=single_branch_off)"]
		assert len(full_clone_calls) == 2, full_clone_calls
		assert result["did_push"] is True
		assert result["sparse"] is False
		assert _tip_name_status(Path(fixture["upstream"])) == [f"A\tai-memory/runs/{_SPARSE_RUN_ID}/ledger/events.jsonl"]


def test_sparse_write_rebases_after_concurrent_push() -> None:
	with tempfile.TemporaryDirectory(prefix="memory-sparse-") as td, _unset_env("SUPPORT_AI_MEMORY_DIR", "AI_MEMORY_SPARSE_WRITE_ENABLED"):
		root = Path(td)
		fixture = _init_upstream_with_sparse_memory_store(root)
		upstream = Path(fixture["upstream"])
		competitor_shas: list[str] = []

		def push_competing_commit(_clone_dir: Path) -> None:
			competitor = root / "competitor"
			_git(root, "clone", "--quiet", "--branch", "ai-memory", upstream.as_uri(), str(competitor))
			_git(competitor, "config", "commit.gpgsign", "false")
			_git(competitor, "config", "user.email", "codex@users.noreply.github.com")
			_git(competitor, "config", "user.name", "codex-bot")
			# One change inside the sparse cone's parent and one outside it.
			(competitor / "concurrent.txt").write_text("other run\n", encoding="utf-8")
			archive_file = competitor / "ai-memory" / "archive" / "monthly" / "2026-02" / "late.json"
			archive_file.parent.mkdir(parents=True, exist_ok=True)
			archive_file.write_text("{}\n", encoding="utf-8")
			_git(competitor, "add", "-A")
			_git(competitor, "commit", "--quiet", "-m", "concurrent write")
			_git(competitor, "push", "--quiet", "origin", "HEAD:refs/heads/ai-memory")
			competitor_shas.append(_git_out(competitor, "rev-parse", "HEAD"))

		original_backoff = ai_memory_lib._push_retry_backoff_seconds
		ai_memory_lib._push_retry_backoff_seconds = lambda attempt: 0.0
		try:
			result = _persist_ledger_event(
				Path(fixture["host"]),
				operation=_record_ledger_operation(extra=push_competing_commit),
				sparse_paths=ai_memory_lib.run_event_sparse_paths(_SPARSE_RUN_ID),
			)
		finally:
			ai_memory_lib._push_retry_backoff_seconds = original_backoff

		assert result["did_push"] is True
		assert result["sparse"] is True
		assert result["push_attempts"] == 2, result
		assert result["push_retry_reasons"] == ["non_fast_forward"]
		tip = _git_out(upstream, "rev-parse", "refs/heads/ai-memory")
		assert tip == result["commit_sha"]
		assert _git_out(upstream, "rev-parse", f"{tip}^") == competitor_shas[0]
		assert _tip_name_status(upstream) == [f"A\tai-memory/runs/{_SPARSE_RUN_ID}/ledger/events.jsonl"]
		tree_files = _git_out(upstream, "ls-tree", "-r", "--name-only", tip).splitlines()
		assert "concurrent.txt" in tree_files
		assert "ai-memory/archive/monthly/2026-02/late.json" in tree_files
		assert "ai-memory/archive/monthly/2026-01/record-39.json" in tree_files


def test_sparse_worktree_guard_redoes_write_with_full_checkout() -> None:
	with tempfile.TemporaryDirectory(prefix="memory-sparse-") as td, _unset_env("SUPPORT_AI_MEMORY_DIR", "AI_MEMORY_SPARSE_WRITE_ENABLED"):
		root = Path(td)
		fixture = _init_upstream_with_sparse_memory_store(root)
		operation_runs: list[bool] = []

		def write_outside_the_set(clone_dir: Path) -> None:
			operation_runs.append((clone_dir / ".git" / "info" / "sparse-checkout").is_file())
			note = clone_dir / "ai-memory" / "tasks" / "issue-7" / "note.json"
			note.parent.mkdir(parents=True, exist_ok=True)
			note.write_text("{}\n", encoding="utf-8")

		stderr = io.StringIO()
		with contextlib.redirect_stderr(stderr):
			result = _persist_ledger_event(
				Path(fixture["host"]),
				operation=_record_ledger_operation(extra=write_outside_the_set),
				sparse_paths=ai_memory_lib.run_event_sparse_paths(_SPARSE_RUN_ID),
			)

		assert operation_runs == [True, False]
		assert "fell back to full checkout (reason=worktree_guard)" in stderr.getvalue()
		assert result["did_push"] is True
		assert result["sparse"] is False
		assert sorted(_tip_name_status(Path(fixture["upstream"]))) == [
			f"A\tai-memory/runs/{_SPARSE_RUN_ID}/ledger/events.jsonl",
			"A\tai-memory/tasks/issue-7/note.json",
		]


def test_sparse_write_keeps_legacy_memory_root() -> None:
	with tempfile.TemporaryDirectory(prefix="memory-sparse-") as td, _unset_env("SUPPORT_AI_MEMORY_DIR", "AI_MEMORY_SPARSE_WRITE_ENABLED"):
		root = Path(td)
		fixture = _init_upstream_with_sparse_memory_store(root, memory_root_dir=".github/ai-memory")
		with _capture_write_clones() as captured:
			result = _persist_ledger_event(
				Path(fixture["host"]),
				sparse_paths=ai_memory_lib.run_event_sparse_paths(_SPARSE_RUN_ID),
			)

		assert result["did_push"] is True
		assert result["sparse"] is True
		assert not any("/archive/" in name for name in captured[0])
		assert _tip_name_status(Path(fixture["upstream"])) == [
			f"A\t.github/ai-memory/runs/{_SPARSE_RUN_ID}/ledger/events.jsonl"
		]


def test_memory_write_sparse_dirs_cover_both_roots_and_reject_unsafe_paths() -> None:
	assert ai_memory_lib._memory_write_sparse_dirs("ai-memory", ["runs/r1/ledger", "schemas"]) == [
		"ai-memory/runs/r1/ledger",
		"ai-memory/schemas",
		".github/ai-memory/runs/r1/ledger",
		".github/ai-memory/schemas",
	]
	assert ai_memory_lib._memory_write_sparse_dirs("./ai-memory/", ["config"])[0] == "ai-memory/config"
	for unsafe_root, unsafe_path in (("/abs", "schemas"), ("ai-memory", "../x"), ("ai-memory", "-x"), ("ai-memory", "a*"), ("ai-memory", "")):
		try:
			ai_memory_lib._memory_write_sparse_dirs(unsafe_root, [unsafe_path])
		except ai_memory_lib._MemorySparseWriteFallback as exc:
			assert exc.reason == "invalid_path"
		else:
			raise AssertionError(f"accepted unsafe sparse path {unsafe_root!r}/{unsafe_path!r}")
	for bare_text in ("schemas", b"schemas"):
		try:
			ai_memory_lib._memory_write_sparse_dirs("ai-memory", bare_text)
		except ai_memory_lib._MemorySparseWriteFallback as exc:
			assert exc.reason == "invalid_path"
		else:
			raise AssertionError(f"accepted bare string sparse paths {bare_text!r}")
	assert ai_memory_lib.candidate_sparse_paths(42, "run-1")[-1] == "tasks/issue-42/candidates"
	assert ai_memory_lib.candidate_sparse_paths(None, "run-1")[-1] == "tasks/issue-unscoped/candidates"
	assert ai_memory_lib.run_event_sparse_paths("a/b c") == ["runs/a_b_c/ledger", "schemas", "config"]


def test_memory_write_clone_parent_dir_accepts_only_safe_directories() -> None:
	with tempfile.TemporaryDirectory(prefix="memory-sparse-") as td:
		root = Path(td)
		real_dir = root / "parent"
		real_dir.mkdir()
		link_dir = root / "link"
		link_dir.symlink_to(real_dir, target_is_directory=True)
		with _patched_env({"AI_MEMORY_WRITE_CLONE_PARENT_DIR": str(real_dir)}):
			assert ai_memory_lib._memory_write_clone_parent_dir() == str(real_dir)
		for rejected in (str(root / "missing"), str(link_dir), "relative/dir"):
			with _patched_env({"AI_MEMORY_WRITE_CLONE_PARENT_DIR": rejected}):
				assert ai_memory_lib._memory_write_clone_parent_dir() is None, rejected
		with _unset_env("AI_MEMORY_WRITE_CLONE_PARENT_DIR"):
			assert ai_memory_lib._memory_write_clone_parent_dir() is None


def main() -> int:
	test_funcs = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
	passed = 0
	failed = 0
	for func in test_funcs:
		name = func.__name__
		try:
			func()
			print(f"  PASS  {name}")
			passed += 1
		except Exception as exc:  # noqa: BLE001
			print(f"  FAIL  {name}: {exc}")
			failed += 1

	print(f"\n{passed} passed, {failed} failed, {passed + failed} total")
	return 1 if failed else 0


if __name__ == "__main__":
	raise SystemExit(main())
