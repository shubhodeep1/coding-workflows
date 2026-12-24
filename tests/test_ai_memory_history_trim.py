#!/usr/bin/env python3
"""Tests for the ai-memory history trim (issue #11767).

Local bare repositories stand in for ``origin`` (``file://`` URLs), the
GitHub API reads go through a replaced ``_gh_api_json``, and ``time.sleep`` is
replaced, so nothing needs network access or credentials.
"""

from __future__ import annotations

import datetime
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import pytest
import yaml

from scripts import ai_memory_history_trim as trim


REPO_ROOT = Path(__file__).resolve().parent.parent
WF_PATH = REPO_ROOT / ".github" / "workflows" / "memory_maintenance.yml"
INTERNAL_WRAPPER = REPO_ROOT / ".github" / "workflows" / "internal-memory-maintenance.yml"
TEMPLATE_WRAPPER = REPO_ROOT / "workflow-templates" / "ai-memory-maintenance.yml"
BRANCH = "ai-memory"
SEED_COMMITS = 6
FIXED_NOW = datetime.datetime(2026, 12, 15, 3, 0, tzinfo=datetime.timezone.utc)
MONTH_REF = "refs/ai-memory-backup/2026-12"

lib = trim.ai_memory_lib


def _git_env() -> dict[str, str]:
	env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
	env.update(
		{
			"GIT_AUTHOR_NAME": "test",
			"GIT_AUTHOR_EMAIL": "test@example.invalid",
			"GIT_COMMITTER_NAME": "test",
			"GIT_COMMITTER_EMAIL": "test@example.invalid",
			"GIT_CONFIG_NOSYSTEM": "1",
		}
	)
	return env


def _git_proc(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
	return subprocess.run(["git", *args], cwd=str(cwd), env=_git_env(), capture_output=True, text=True, check=False)


def _git(cwd: Path, *args: str) -> str:
	process = _git_proc(cwd, *args)
	assert process.returncode == 0, (args, process.stderr)
	return process.stdout.strip()


@dataclass
class OriginEnv:
	root: Path
	origin: Path
	host: Path
	url: str
	output_dir: Path
	github_output: Path

	def tip(self, ref: str = f"refs/heads/{BRANCH}") -> str | None:
		process = _git_proc(self.origin, "rev-parse", "--verify", "--quiet", ref)
		return process.stdout.strip() if process.returncode == 0 else None

	def count(self, ref: str = f"refs/heads/{BRANCH}") -> int:
		return int(_git(self.origin, "rev-list", "--count", ref))

	def tree(self, ref: str = f"refs/heads/{BRANCH}") -> str:
		return _git(self.origin, "rev-parse", f"{ref}^{{tree}}")

	def parents(self, ref: str = f"refs/heads/{BRANCH}") -> list[str]:
		return _git(self.origin, "rev-list", "--parents", "-n", "1", ref).split()[1:]

	def files(self, ref: str = f"refs/heads/{BRANCH}") -> list[str]:
		return _git(self.origin, "ls-tree", "-r", "--name-only", ref).splitlines()

	def outputs(self) -> dict[str, str]:
		values: dict[str, str] = {}
		if self.github_output.exists():
			for line in self.github_output.read_text(encoding="utf-8").splitlines():
				key, _, value = line.partition("=")
				values[key] = value
		return values


_external_counter = [0]


def _external_write(env: OriginEnv, name: str) -> str:
	"""Push one memory commit from an unrelated clone (a concurrent writer)."""
	_external_counter[0] += 1
	clone = env.root / f"writer-{_external_counter[0]}"
	_git(env.root, "clone", "--quiet", "--branch", BRANCH, env.url, str(clone))
	target = clone / "ai-memory" / "tasks" / name
	target.parent.mkdir(parents=True, exist_ok=True)
	target.write_text(f"{{\"writer\": \"{name}\"}}\n", encoding="utf-8")
	_git(clone, "add", "ai-memory")
	_git(clone, "commit", "--quiet", "-m", f"write {name}")
	_git(clone, "push", "--quiet", "origin", f"HEAD:refs/heads/{BRANCH}")
	shutil.rmtree(clone, ignore_errors=True)
	return env.tip() or ""


def _rewrite_origin_to_root(env: OriginEnv, message: str = "trimmed by someone else") -> str:
	tree = env.tree()
	root = subprocess.run(
		["git", "commit-tree", tree, "-m", message],
		cwd=str(env.origin),
		env=_git_env(),
		capture_output=True,
		text=True,
		check=True,
	).stdout.strip()
	_git(env.origin, "update-ref", f"refs/heads/{BRANCH}", root)
	return root


@pytest.fixture
def origin_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> OriginEnv:
	origin = tmp_path / "origin.git"
	_git(tmp_path, "init", "--bare", "--quiet", str(origin))
	seed = tmp_path / "seed"
	_git(tmp_path, "init", "--quiet", str(seed))
	(seed / "README.md").write_text("main\n", encoding="utf-8")
	_git(seed, "add", "README.md")
	_git(seed, "commit", "--quiet", "-m", "main")
	_git(seed, "push", "--quiet", str(origin), "HEAD:refs/heads/main")
	_git(seed, "checkout", "--quiet", "--orphan", BRANCH)
	_git(seed, "rm", "-r", "--quiet", "--cached", ".")
	(seed / "README.md").unlink()
	for index in range(SEED_COMMITS):
		target = seed / "ai-memory" / "global" / "canonical" / f"record-{index}.json"
		target.parent.mkdir(parents=True, exist_ok=True)
		target.write_text(f"{{\"index\": {index}}}\n", encoding="utf-8")
		_git(seed, "add", "ai-memory")
		_git(seed, "commit", "--quiet", "-m", f"memory {index}")
	_git(seed, "push", "--quiet", str(origin), f"HEAD:refs/heads/{BRANCH}")
	url = f"file://{origin}"
	host = tmp_path / "host"
	_git(tmp_path, "init", "--quiet", str(host))
	_git(host, "remote", "add", "origin", url)

	github_output = tmp_path / "github_output"
	env = OriginEnv(tmp_path, origin, host, url, tmp_path / "trim-out", github_output)
	for name in (
		"GH_TOKEN",
		"GITHUB_TOKEN",
		"GH_PAT",
		"AI_MEMORY_BRANCH",
		"AI_MEMORY_HISTORY_RESTORE_SOURCE",
		"AI_MEMORY_HISTORY_BACKUP_UPLOAD_OUTCOME",
		"GITHUB_WORKFLOW_REF",
	):
		monkeypatch.delenv(name, raising=False)
	monkeypatch.setenv("GITHUB_OUTPUT", str(github_output))
	monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
	monkeypatch.setenv("GITHUB_RUN_ID", "123")
	monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
	monkeypatch.setenv("AI_MEMORY_HISTORY_TRIM_MODE", "on")
	monkeypatch.setenv("AI_MEMORY_HISTORY_TRIM_MIN_COMMITS", "3")
	monkeypatch.setenv("AI_MEMORY_HISTORY_TRIM_EVENT_ALLOWED", "true")
	monkeypatch.setattr(trim, "_utc_now", lambda: FIXED_NOW)
	monkeypatch.setattr(trim.time, "sleep", lambda _seconds: None)
	_install_fake_api(monkeypatch, env)
	return env


def _install_fake_api(
	monkeypatch: pytest.MonkeyPatch,
	env: OriginEnv,
	*,
	branch_rules: list[dict[str, Any]] | None = None,
	default_rules: list[dict[str, Any]] | None = None,
	fail_rules: bool = False,
	run_payload: dict[str, Any] | None = None,
) -> list[list[str]]:
	calls: list[list[str]] = []

	def fake_api(args: list[str]) -> Any:
		calls.append(list(args))
		if args[0] == "graphql":
			qualified = next(arg.split("=", 1)[1] for arg in args if arg.startswith("qualified="))
			tip = env.tip(qualified)
			ref = None
			if tip:
				ref = {
					"target": {
						"oid": tip,
						"tree": {"oid": env.tree(qualified)},
						"history": {"totalCount": env.count(qualified)},
					}
				}
			return {"data": {"repository": {"defaultBranchRef": {"name": "main"}, "diskUsage": 4321, "ref": ref}}}
		path = args[0]
		if "/rules/branches/" in path:
			name = path.split("/rules/branches/", 1)[1]
			if name == "main":
				return [{"type": "non_fast_forward"}] if default_rules is None else default_rules
			if fail_rules:
				raise trim.TrimError("gh_api_failed")
			return branch_rules or []
		if "/actions/runs/" in path:
			return run_payload or {}
		if "/branches/" in path:
			return {"protected": False}
		raise AssertionError(f"unexpected API call {args}")

	monkeypatch.setattr(trim, "_gh_api_json", fake_api)
	return calls


def _run(env: OriginEnv, command: str, capsys: pytest.CaptureFixture[str]) -> tuple[int, list[str], str]:
	rc = trim.main([command, "--output-dir", str(env.output_dir), "--repo-root", str(env.host)])
	captured = capsys.readouterr()
	lines = [line for line in captured.out.splitlines() if line.startswith(f"{trim.LOG_PREFIX} ")]
	return rc, lines, captured.err


def _fields(line: str) -> dict[str, str]:
	return dict(part.split("=", 1) for part in line.split()[1:])


def _prepare_and_apply(
	env: OriginEnv,
	capsys: pytest.CaptureFixture[str],
	monkeypatch: pytest.MonkeyPatch,
	*,
	upload_outcome: str = "success",
) -> tuple[int, dict[str, str], str]:
	rc, lines, _err = _run(env, "prepare", capsys)
	assert rc == 0
	assert lines == [], lines  # prepare hands the run to apply
	assert env.outputs()["action"] == "trim"
	monkeypatch.setenv("AI_MEMORY_HISTORY_BACKUP_UPLOAD_OUTCOME", upload_outcome)
	rc, lines, err = _run(env, "apply", capsys)
	assert len(lines) == 1, lines
	return rc, _fields(lines[0]), err


# ---------------------------------------------------------------------------
# Trim
# ---------------------------------------------------------------------------


def test_same_tree_after_trim(origin_env: OriginEnv, capsys, monkeypatch) -> None:
	old_tip = origin_env.tip()
	old_tree = origin_env.tree()
	old_files = origin_env.files()

	rc, fields, _err = _prepare_and_apply(origin_env, capsys, monkeypatch)

	assert rc == 0
	assert fields["outcome"] == "trimmed"
	assert fields["reason"] == "none"
	assert fields["commits_before"] == str(SEED_COMMITS)
	assert fields["commits_after"] == "1"
	assert fields["backup_ref"] == MONTH_REF
	assert fields["backup_artifact"] == "ai-memory-history-backup-123-1"
	assert fields["rules"] == "ok"
	assert fields["rules_scope"] == "ai_memory_only"
	assert origin_env.tree() == old_tree
	assert origin_env.files() == old_files
	assert origin_env.count() == 1
	assert origin_env.parents() == []
	assert origin_env.tip(MONTH_REF) == old_tip
	message = _git(origin_env.origin, "log", "-1", "--format=%B", f"refs/heads/{BRANCH}")
	assert f"old-tip: {old_tip}" in message
	assert f"backup-ref: {MONTH_REF}" in message
	bundle = Path(origin_env.outputs()["bundle_path"])
	assert bundle.is_file()
	verify_repo = origin_env.root / "bundle-check.git"
	_git(origin_env.root, "init", "--bare", "--quiet", str(verify_repo))
	_git(verify_repo, "bundle", "verify", str(bundle))
	assert f"refs/heads/{BRANCH}" in _git(verify_repo, "bundle", "list-heads", str(bundle))


def test_writer_push_during_trim_is_retried(origin_env: OriginEnv, capsys, monkeypatch) -> None:
	real_commit_tree = trim._commit_tree
	writes: list[str] = []

	def commit_tree_with_writer(*args: Any, **kwargs: Any) -> str:
		commit = real_commit_tree(*args, **kwargs)
		if not writes:
			writes.append(_external_write(origin_env, "during-trim.json"))
		return commit

	monkeypatch.setattr(trim, "_commit_tree", commit_tree_with_writer)
	rc, fields, _err = _prepare_and_apply(origin_env, capsys, monkeypatch)

	assert rc == 0
	assert fields["outcome"] == "trimmed"
	assert fields["attempts"] == "2"
	assert "ai-memory/tasks/during-trim.json" in origin_env.files()
	assert origin_env.count() == 1
	assert origin_env.parents() == []
	assert origin_env.tip(MONTH_REF) == writes[0]


def test_moved_tip_gives_up(origin_env: OriginEnv, capsys, monkeypatch) -> None:
	real_commit_tree = trim._commit_tree
	sleeps: list[float] = []
	monkeypatch.setattr(trim.time, "sleep", lambda seconds: sleeps.append(seconds))

	def commit_tree_with_writer(*args: Any, **kwargs: Any) -> str:
		commit = real_commit_tree(*args, **kwargs)
		_external_write(origin_env, f"busy-{len(sleeps)}.json")
		return commit

	monkeypatch.setattr(trim, "_commit_tree", commit_tree_with_writer)
	rc, fields, _err = _prepare_and_apply(origin_env, capsys, monkeypatch)

	assert rc == 0
	assert fields["outcome"] == "gave_up"
	assert fields["reason"] == "tip_moved"
	assert fields["attempts"] == str(trim.MAX_LEASE_ATTEMPTS)
	assert len(sleeps) == trim.MAX_LEASE_ATTEMPTS - 1
	assert all(0 < seconds <= trim.BACKOFF_CAP_SECONDS for seconds in sleeps)
	assert origin_env.count() == SEED_COMMITS + trim.MAX_LEASE_ATTEMPTS


def test_rewritten_by_other_gives_up(origin_env: OriginEnv, capsys, monkeypatch) -> None:
	real_commit_tree = trim._commit_tree
	rewritten: list[str] = []

	def commit_tree_then_rewrite(*args: Any, **kwargs: Any) -> str:
		commit = real_commit_tree(*args, **kwargs)
		if not rewritten:
			rewritten.append(_rewrite_origin_to_root(origin_env))
		return commit

	monkeypatch.setattr(trim, "_commit_tree", commit_tree_then_rewrite)
	rc, fields, _err = _prepare_and_apply(origin_env, capsys, monkeypatch)

	assert rc == 0
	assert fields["outcome"] == "gave_up"
	assert fields["reason"] == "tip_rewritten"
	assert origin_env.tip() == rewritten[0]


def test_below_threshold_skips(origin_env: OriginEnv, capsys, monkeypatch) -> None:
	monkeypatch.setenv("AI_MEMORY_HISTORY_TRIM_MIN_COMMITS", str(SEED_COMMITS))
	old_tip = origin_env.tip()
	rc, lines, _err = _run(origin_env, "prepare", capsys)
	assert rc == 0
	fields = _fields(lines[0])
	assert (fields["outcome"], fields["reason"]) == ("skipped", "below_threshold")
	assert fields["commits_before"] == str(SEED_COMMITS)
	assert fields["threshold"] == str(SEED_COMMITS)
	assert "action" not in origin_env.outputs()
	assert origin_env.tip() == old_tip


def test_missing_branch_skips(origin_env: OriginEnv, capsys, monkeypatch) -> None:
	monkeypatch.setenv("AI_MEMORY_BRANCH", "no-such-branch")
	rc, lines, _err = _run(origin_env, "prepare", capsys)
	assert rc == 0
	assert len(lines) == 1
	fields = _fields(lines[0])
	assert (fields["outcome"], fields["reason"]) == ("skipped", "branch_absent")
	assert "action" not in origin_env.outputs()


def test_backup_upload_failure_skips(origin_env: OriginEnv, capsys, monkeypatch) -> None:
	old_tip = origin_env.tip()
	rc, fields, _err = _prepare_and_apply(origin_env, capsys, monkeypatch, upload_outcome="failure")
	assert rc == 0
	assert (fields["outcome"], fields["reason"]) == ("skipped", "backup_failed")
	assert origin_env.tip() == old_tip
	assert origin_env.tip(MONTH_REF) is None


def test_invalid_threshold_skips(origin_env: OriginEnv, capsys, monkeypatch) -> None:
	calls = _install_fake_api(monkeypatch, origin_env)
	for value in ("abc", "0", "-5"):
		monkeypatch.setenv("AI_MEMORY_HISTORY_TRIM_MIN_COMMITS", value)
		rc, lines, _err = _run(origin_env, "prepare", capsys)
		assert rc == 0
		fields = _fields(lines[0])
		assert (fields["outcome"], fields["reason"], fields["threshold"]) == ("skipped", "invalid_threshold", "invalid")
	assert calls == []


@pytest.mark.parametrize("mode_value", [None, "", "off", "OFF", "bogus"])
def test_mode_off_makes_no_git_or_api_calls(origin_env: OriginEnv, capsys, monkeypatch, mode_value) -> None:
	if mode_value is None:
		monkeypatch.delenv("AI_MEMORY_HISTORY_TRIM_MODE", raising=False)
	else:
		monkeypatch.setenv("AI_MEMORY_HISTORY_TRIM_MODE", mode_value)

	def forbidden(*_args: Any, **_kwargs: Any) -> Any:
		raise AssertionError("no git or API call when switched off")

	monkeypatch.setattr(trim, "_gh_api_json", forbidden)
	monkeypatch.setattr(trim, "_git", forbidden)
	monkeypatch.setattr(lib, "_resolve_origin_url", forbidden)
	rc, lines, err = _run(origin_env, "prepare", capsys)
	assert rc == 0
	assert len(lines) == 1
	fields = _fields(lines[0])
	assert (fields["mode"], fields["outcome"], fields["reason"]) == ("off", "skipped", "disabled")
	assert origin_env.outputs() == {}
	assert ("unknown AI_MEMORY_HISTORY_TRIM_MODE" in err) == (mode_value == "bogus")


def test_dry_run_reports_count_and_size_without_clone(origin_env: OriginEnv, capsys, monkeypatch) -> None:
	monkeypatch.setenv("AI_MEMORY_HISTORY_TRIM_MODE", "dry_run")

	def forbidden(*_args: Any, **_kwargs: Any) -> Any:
		raise AssertionError("a dry run makes no git call")

	monkeypatch.setattr(trim, "_git", forbidden)
	rc, lines, _err = _run(origin_env, "prepare", capsys)
	assert rc == 0
	fields = _fields(lines[0])
	assert (fields["mode"], fields["outcome"], fields["reason"]) == ("dry_run", "dry_run", "would_trim")
	assert fields["commits_before"] == str(SEED_COMMITS)
	assert fields["disk_usage_kb"] == "4321"
	assert fields["rules"] == "ok"


def test_on_mode_without_allowed_event_is_a_dry_run(origin_env: OriginEnv, capsys, monkeypatch) -> None:
	monkeypatch.setenv("AI_MEMORY_HISTORY_TRIM_EVENT_ALLOWED", "false")
	old_tip = origin_env.tip()
	rc, lines, _err = _run(origin_env, "prepare", capsys)
	assert rc == 0
	fields = _fields(lines[0])
	assert (fields["outcome"], fields["reason"]) == ("dry_run", "event_not_allowed")
	assert origin_env.tip() == old_tip


def test_ruleset_blocks_force_push_skips(origin_env: OriginEnv, capsys, monkeypatch) -> None:
	_install_fake_api(monkeypatch, origin_env, branch_rules=[{"type": "non_fast_forward"}], default_rules=[])
	rc, lines, err = _run(origin_env, "prepare", capsys)
	assert rc == 0
	fields = _fields(lines[0])
	assert (fields["outcome"], fields["reason"]) == ("skipped", "rules_blocks_force_push")
	assert fields["rules"] == "blocks_force_push"
	assert fields["rules_scope"] == "broader"
	assert "never changed" in err


def test_rules_unknown_skips_in_on_mode(origin_env: OriginEnv, capsys, monkeypatch) -> None:
	_install_fake_api(monkeypatch, origin_env, fail_rules=True)
	rc, lines, _err = _run(origin_env, "prepare", capsys)
	assert rc == 0
	fields = _fields(lines[0])
	assert (fields["outcome"], fields["reason"], fields["rules"]) == ("skipped", "rules_unknown", "unknown")


def test_old_backup_refs_deleted_only_by_strict_month(origin_env: OriginEnv, capsys, monkeypatch) -> None:
	tip = origin_env.tip() or ""
	kept = [
		"refs/ai-memory-backup/2026-12",
		"refs/ai-memory-backup/2027-01",
		"refs/ai-memory-backup/2026-13",
		"refs/ai-memory-backup/restore-77",
		"refs/ai-memory-backup/2026-11-extra",
		"refs/heads/2026-10",
	]
	deleted = ["refs/ai-memory-backup/2026-10", "refs/ai-memory-backup/2025-12"]
	for ref in kept + deleted:
		_git(origin_env.origin, "update-ref", ref, tip)
	monkeypatch.setenv("AI_MEMORY_HISTORY_TRIM_MIN_COMMITS", "1000")
	rc, lines, _err = _run(origin_env, "prepare", capsys)
	assert rc == 0
	fields = _fields(lines[0])
	assert (fields["outcome"], fields["reason"]) == ("skipped", "below_threshold")
	assert fields["deleted_backups"] == "2"
	for ref in kept:
		assert origin_env.tip(ref) == tip, ref
	for ref in deleted:
		assert origin_env.tip(ref) is None, ref


def test_backup_ref_from_earlier_trim_this_month_is_not_overwritten(origin_env: OriginEnv, capsys, monkeypatch) -> None:
	unrelated = subprocess.run(
		["git", "commit-tree", origin_env.tree(), "-m", "unrelated"],
		cwd=str(origin_env.origin),
		env=_git_env(),
		capture_output=True,
		text=True,
		check=True,
	).stdout.strip()
	_git(origin_env.origin, "update-ref", MONTH_REF, unrelated)
	old_tip = origin_env.tip()
	rc, lines, _err = _run(origin_env, "prepare", capsys)
	assert rc == 0
	fields = _fields(lines[0])
	assert (fields["outcome"], fields["reason"]) == ("skipped", "backup_ref_exists")
	assert origin_env.tip(MONTH_REF) == unrelated
	assert origin_env.tip() == old_tip


def test_tree_mismatch_exits_nonzero_and_logs(origin_env: OriginEnv, capsys, monkeypatch) -> None:
	monkeypatch.setattr(trim, "_verify_remote_branch", lambda *_args, **_kwargs: ("mismatch", "unknown"))
	rc, fields, err = _prepare_and_apply(origin_env, capsys, monkeypatch)
	assert rc == 1
	assert (fields["outcome"], fields["reason"]) == ("tree_mismatch", "tree_mismatch")
	assert "::error::" in err
	result = (origin_env.output_dir / trim.APPLY_RESULT_FILE).read_text(encoding="utf-8")
	assert "tree_mismatch" in result


def test_apply_near_job_deadline_gives_up_before_any_push(origin_env: OriginEnv, capsys, monkeypatch) -> None:
	old_tip = origin_env.tip()
	rc, lines, _err = _run(origin_env, "prepare", capsys)
	assert (rc, lines) == (0, [])
	monkeypatch.setenv("AI_MEMORY_HISTORY_BACKUP_UPLOAD_OUTCOME", "success")
	monkeypatch.setenv("AI_MEMORY_HISTORY_TRIM_DEADLINE_EPOCH", str(int(trim.time.time()) + 30))
	rc, lines, _err = _run(origin_env, "apply", capsys)
	assert rc == 0
	fields = _fields(lines[0])
	assert (fields["outcome"], fields["reason"]) == ("gave_up", "insufficient_time")
	assert origin_env.tip() == old_tip
	assert origin_env.tip(MONTH_REF) is None


def test_log_line_never_carries_the_token(origin_env: OriginEnv, capsys, monkeypatch) -> None:
	monkeypatch.setenv("GH_TOKEN", "sekrit-token-value")
	monkeypatch.setenv("AI_MEMORY_HISTORY_TRIM_MODE", "dry_run")
	rc = trim.main(["prepare", "--output-dir", str(origin_env.output_dir), "--repo-root", str(origin_env.host)])
	captured = capsys.readouterr()
	assert rc == 0
	assert "sekrit-token-value" not in captured.out + captured.err
	assert "file://" not in captured.out


# ---------------------------------------------------------------------------
# Restore
# ---------------------------------------------------------------------------


def _trim_then_write(env: OriginEnv, capsys, monkeypatch) -> tuple[str, str]:
	old_tip = env.tip() or ""
	rc, fields, _err = _prepare_and_apply(env, capsys, monkeypatch)
	assert (rc, fields["outcome"]) == (0, "trimmed")
	bundle_copy = env.root / "kept.bundle"
	shutil.copyfile(env.outputs()["bundle_path"], bundle_copy)
	_external_write(env, "after-trim.json")
	shutil.rmtree(env.output_dir)
	env.github_output.write_text("", encoding="utf-8")
	return old_tip, str(bundle_copy)


def test_restore_from_backup_ref(origin_env: OriginEnv, capsys, monkeypatch) -> None:
	old_tip, _bundle = _trim_then_write(origin_env, capsys, monkeypatch)
	current_tree = origin_env.tree()
	monkeypatch.setenv("AI_MEMORY_HISTORY_TRIM_MODE", "off")
	monkeypatch.setenv("AI_MEMORY_HISTORY_RESTORE_SOURCE", MONTH_REF)
	rc, lines, _err = _run(origin_env, "prepare", capsys)
	assert (rc, lines) == (0, [])
	assert origin_env.outputs()["action"] == "restore"
	rc, lines, _err = _run(origin_env, "apply", capsys)
	assert rc == 0
	fields = _fields(lines[0])
	assert fields["outcome"] == "restored"
	assert origin_env.tree() == current_tree
	assert "ai-memory/tasks/after-trim.json" in origin_env.files()
	assert origin_env.parents() == [old_tip]
	assert origin_env.count() == SEED_COMMITS + 1
	assert fields["commits_after"] == str(SEED_COMMITS + 1)


def test_restore_from_bundle(origin_env: OriginEnv, capsys, monkeypatch) -> None:
	old_tip, bundle = _trim_then_write(origin_env, capsys, monkeypatch)
	# The backup ref is gone (deleted by a later month's run); the bundle alone restores.
	_git(origin_env.origin, "update-ref", "-d", MONTH_REF)
	_git(origin_env.origin, "gc", "--quiet", "--prune=now")
	current_tree = origin_env.tree()
	monkeypatch.setenv("AI_MEMORY_HISTORY_RESTORE_SOURCE", "run:4242")
	downloads: list[str] = []

	def fake_download(repository: str, run_id: str, default_branch: str, output_dir: Path) -> tuple[Path, str]:
		downloads.append(run_id)
		target = output_dir / "restore-download" / "ai-memory-history-backup-4242-1" / "ai-memory.bundle"
		target.parent.mkdir(parents=True, exist_ok=True)
		shutil.copyfile(bundle, target)
		return target, target.parent.name

	monkeypatch.setattr(trim, "_download_restore_bundle", fake_download)
	rc, lines, _err = _run(origin_env, "prepare", capsys)
	assert (rc, lines, downloads) == (0, [], ["4242"])
	rc, lines, _err = _run(origin_env, "apply", capsys)
	assert rc == 0
	fields = _fields(lines[0])
	assert fields["outcome"] == "restored"
	assert fields["backup_artifact"] == "ai-memory-history-backup-4242-1"
	assert origin_env.tree() == current_tree
	assert origin_env.parents() == [old_tip]
	assert origin_env.tip("refs/ai-memory-backup/restore-123") is None


@pytest.mark.parametrize(
	"source",
	["refs/heads/main", "refs/ai-memory-backup/2026-13", "run:abc", "run:", "refs/ai-memory-backup/restore-1", "../x"],
)
def test_invalid_restore_source_refused(origin_env: OriginEnv, capsys, monkeypatch, source: str) -> None:
	calls = _install_fake_api(monkeypatch, origin_env)
	monkeypatch.setenv("AI_MEMORY_HISTORY_RESTORE_SOURCE", source)
	old_tip = origin_env.tip()
	rc, lines, _err = _run(origin_env, "prepare", capsys)
	assert rc == 0
	fields = _fields(lines[0])
	assert (fields["outcome"], fields["reason"]) == ("skipped", "invalid_restore_source")
	assert calls == []
	assert origin_env.tip() == old_tip


@pytest.mark.parametrize(
	"run_payload",
	[
		{"path": ".github/workflows/ci.yml", "head_branch": "main", "event": "schedule"},
		{"path": ".github/workflows/ai-memory-maintenance.yml", "head_branch": "feature", "event": "schedule"},
		{"path": ".github/workflows/ai-memory-maintenance.yml", "head_branch": "main", "event": "pull_request"},
		{"path": ".github/workflows/ci.yml@refs/heads/main", "head_branch": "main", "event": "schedule"},
	],
)
def test_restore_run_must_be_a_trusted_maintenance_run(origin_env: OriginEnv, monkeypatch, run_payload) -> None:
	_install_fake_api(monkeypatch, origin_env, run_payload=run_payload)

	def no_download(*_args: Any, **_kwargs: Any) -> Any:
		raise AssertionError("an untrusted run is never downloaded")

	monkeypatch.setattr(trim.subprocess, "run", no_download)
	with pytest.raises(trim.TrimError, match="restore_run_not_trusted"):
		trim._download_restore_bundle("owner/repo", "99", "main", origin_env.root)


def _fake_gh_download(monkeypatch: pytest.MonkeyPatch, attempts: list[str]) -> None:
	def fake_run(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
		assert argv[:3] == ["gh", "run", "download"]
		download_dir = Path(argv[argv.index("--dir") + 1])
		for attempt in attempts:
			target = download_dir / f"ai-memory-history-backup-99-{attempt}" / "ai-memory.bundle"
			target.parent.mkdir(parents=True, exist_ok=True)
			target.write_text("bundle", encoding="utf-8")
		return subprocess.CompletedProcess(argv, 0, "", "")

	monkeypatch.setattr(trim.subprocess, "run", fake_run)


def test_restore_run_path_with_ref_suffix_is_trusted(origin_env: OriginEnv, monkeypatch) -> None:
	# The Actions API returns the run path with an "@<ref>" suffix.
	payload = {"path": ".github/workflows/internal-memory-maintenance.yml@refs/heads/main", "head_branch": "main", "event": "schedule"}
	_install_fake_api(monkeypatch, origin_env, run_payload=payload)
	_fake_gh_download(monkeypatch, ["1"])
	bundle, name = trim._download_restore_bundle("owner/repo", "99", "main", origin_env.root)
	assert name == "ai-memory-history-backup-99-1"
	assert bundle.is_file()


def test_restore_rerun_picks_newest_attempt_bundle(origin_env: OriginEnv, monkeypatch) -> None:
	payload = {"path": ".github/workflows/ai-memory-maintenance.yml@refs/heads/main", "head_branch": "main", "event": "workflow_dispatch"}
	_install_fake_api(monkeypatch, origin_env, run_payload=payload)
	_fake_gh_download(monkeypatch, ["1", "2", "10"])
	_bundle, name = trim._download_restore_bundle("owner/repo", "99", "main", origin_env.root)
	assert name == "ai-memory-history-backup-99-10"


# ---------------------------------------------------------------------------
# Writers during a rewrite (ai_memory_lib.persist_memory_operation)
# ---------------------------------------------------------------------------


def _persist_write(env: OriginEnv, name: str, during: Callable[[], None]) -> dict[str, Any]:
	def operation(clone_dir: Path) -> dict[str, Any]:
		during()
		target = clone_dir / "ai-memory" / "tasks" / name
		target.parent.mkdir(parents=True, exist_ok=True)
		target.write_text("{\"writer\": \"persist\"}\n", encoding="utf-8")
		return {}

	return lib.persist_memory_operation(
		env.host,
		memory_branch=BRANCH,
		memory_root_relative="ai-memory",
		push_retries=3,
		commit_message=f"write {name}",
		operation=operation,
	)


@pytest.mark.parametrize("single_branch_clone", ["true", "false"])
def test_writer_rebases_onto_rewritten_branch(origin_env: OriginEnv, monkeypatch, single_branch_clone: str) -> None:
	monkeypatch.setenv("AI_MEMORY_SINGLE_BRANCH_CLONE_ENABLED", single_branch_clone)
	monkeypatch.setattr(lib, "_push_retry_backoff_seconds", lambda _attempt: 0)
	old_tip = origin_env.tip() or ""
	trimmed: list[str] = []

	def trim_during_write() -> None:
		# Another writer lands, then the branch is trimmed to a new root.
		_external_write(origin_env, "other-writer.json")
		trimmed.append(_rewrite_origin_to_root(origin_env, "ai-memory: history trimmed"))

	result = _persist_write(origin_env, "in-flight.json", trim_during_write)

	assert result["did_push"] is True
	assert result["push_attempts"] == 2
	assert origin_env.count() == 2
	assert origin_env.parents() == [trimmed[0]]
	assert _git_proc(origin_env.origin, "merge-base", "--is-ancestor", old_tip, f"refs/heads/{BRANCH}").returncode == 1
	files = origin_env.files()
	assert "ai-memory/tasks/in-flight.json" in files
	assert "ai-memory/tasks/other-writer.json" in files
	assert "ai-memory/global/canonical/record-0.json" in files


def test_writer_plain_rebase_unchanged_without_rewrite(origin_env: OriginEnv, monkeypatch) -> None:
	monkeypatch.delenv("AI_MEMORY_SINGLE_BRANCH_CLONE_ENABLED", raising=False)
	monkeypatch.setattr(lib, "_push_retry_backoff_seconds", lambda _attempt: 0)
	old_tip = origin_env.tip() or ""
	rebase_calls: list[list[str]] = []
	real_run_git = lib._run_git

	def recording_run_git(cwd: Path, args: list[str], check: bool = True, **kwargs: Any):
		if args and args[0] == "rebase":
			rebase_calls.append(list(args))
		return real_run_git(cwd, args, check, **kwargs)

	monkeypatch.setattr(lib, "_run_git", recording_run_git)
	result = _persist_write(origin_env, "plain.json", lambda: _external_write(origin_env, "concurrent.json"))

	assert result["did_push"] is True
	assert result["push_attempts"] == 2
	assert rebase_calls == [["rebase", f"refs/remotes/origin/{BRANCH}"]]
	assert origin_env.count() == SEED_COMMITS + 2
	assert _git_proc(origin_env.origin, "merge-base", "--is-ancestor", old_tip, f"refs/heads/{BRANCH}").returncode == 0


# ---------------------------------------------------------------------------
# Workflow contract
# ---------------------------------------------------------------------------


def _load(path: Path) -> dict[str, Any]:
	return yaml.safe_load(path.read_text(encoding="utf-8"))


def _on(workflow: dict[str, Any]) -> dict[str, Any]:
	# PyYAML reads the bare `on:` key as True.
	return workflow.get("on", workflow.get(True))


def test_workflow_steps_order_ids_and_defaults() -> None:
	workflow = _load(WF_PATH)
	job = workflow["jobs"]["memory_maintenance"]
	steps = job["steps"]
	names = [step.get("name") for step in steps]
	compaction = names.index("Run memory compaction")
	prepare = names.index("Prepare ai-memory history trim")
	upload = names.index("Upload ai-memory history backup bundle")
	apply = names.index("Apply ai-memory history trim")
	egress = names.index("Upload web egress records")
	assert compaction < prepare < upload < apply < egress
	assert len(job) and "TG_BOT_SECRET" in _on(workflow)["workflow_call"]["secrets"]
	assert _on(workflow)["workflow_call"]["secrets"]["TG_BOT_SECRET"]["required"] is False

	prepare_step = steps[prepare]
	assert prepare_step["id"] == "ai_memory_history_trim_prepare"
	assert prepare_step["continue-on-error"] is True
	assert prepare_step["timeout-minutes"] == 20
	env = prepare_step["env"]
	assert env["AI_MEMORY_HISTORY_TRIM_MODE"] == "${{ vars.AI_MEMORY_HISTORY_TRIM_MODE || 'off' }}"
	assert env["AI_MEMORY_HISTORY_TRIM_MIN_COMMITS"] == "${{ vars.AI_MEMORY_HISTORY_TRIM_MIN_COMMITS || '10000' }}"
	assert env["AI_MEMORY_HISTORY_RESTORE_SOURCE"] == "${{ github.event.inputs.history_restore || '' }}"
	assert "github.event_name == 'schedule'" in env["AI_MEMORY_HISTORY_TRIM_EVENT_ALLOWED"]
	assert "github.event.inputs.history_trim == 'true'" in env["AI_MEMORY_HISTORY_TRIM_EVENT_ALLOWED"]
	assert "reason=disabled" in prepare_step["run"]
	assert "reason=support_unavailable" in prepare_step["run"]
	assert "reason=prepare_timeout" in prepare_step["run"]
	assert 'timeout --kill-after=30 "${prepare_budget}" python3' in prepare_step["run"]
	assert "reason=insufficient_time" in prepare_step["run"]
	# The trim budget tracks the job cap, which also covers every earlier step.
	job_budget = str(job["timeout-minutes"] * 60)
	assert env["AI_MEMORY_HISTORY_TRIM_JOB_BUDGET_SECONDS"] == job_budget
	assert "MEMORY_MAINT_JOB_START_EPOCH=" in steps[0]["run"]
	assert '"${GITHUB_ENV:-/dev/null}"' in steps[0]["run"]
	assert '"${GITHUB_WORKSPACE}/.codex-workflow-src/scripts/ai_memory_history_trim.py"' in prepare_step["run"]
	assert "${{" not in prepare_step["run"]

	upload_step = steps[upload]
	assert upload_step["id"] == "ai_memory_history_backup_upload"
	assert upload_step["if"] == "steps.ai_memory_history_trim_prepare.outputs.action == 'trim'"
	assert upload_step["continue-on-error"] is True
	assert upload_step["uses"].startswith("actions/upload-artifact@")
	assert upload_step["with"]["retention-days"] == 90
	assert upload_step["with"]["if-no-files-found"] == "error"

	apply_step = steps[apply]
	assert apply_step["id"] == "ai_memory_history_trim_apply"
	assert "!cancelled()" in apply_step["if"]
	assert "continue-on-error" not in apply_step
	assert apply_step["env"]["AI_MEMORY_HISTORY_BACKUP_UPLOAD_OUTCOME"] == "${{ steps.ai_memory_history_backup_upload.outcome }}"
	assert "/.codex-workflow-src/scripts/ai_memory_history_trim.py" in apply_step["run"]
	assert "tg_send_msg" in apply_step["run"]
	assert "verify_incomplete" in apply_step["run"]
	assert apply_step["env"]["AI_MEMORY_HISTORY_TRIM_JOB_BUDGET_SECONDS"] == job_budget
	assert "AI_MEMORY_HISTORY_TRIM_DEADLINE_EPOCH" in apply_step["run"]
	# The step cap is a second kill point; the deadline honours it too.
	assert apply_step["env"]["AI_MEMORY_HISTORY_TRIM_APPLY_STEP_SECONDS"] == str(apply_step["timeout-minutes"] * 60)
	assert "${{" not in apply_step["run"]
	# The step shell is bash -e, so a non-zero helper exit is captured with ||.
	assert "|| prepare_status=$?" in prepare_step["run"]
	assert "|| apply_status=$?" in apply_step["run"]
	assert apply_step["run"].index("|| apply_status=$?") < apply_step["run"].index("tg_send_msg")
	assert isinstance(job["timeout-minutes"], int)


def test_trim_mode_variable_is_not_an_activation_gate() -> None:
	# A staged rollout: no `== 'true'` / `|| 'false'` gate on the new variables.
	text = WF_PATH.read_text(encoding="utf-8")
	assert "AI_MEMORY_HISTORY_TRIM_MODE == 'true'" not in text
	assert "AI_MEMORY_HISTORY_TRIM_MODE || 'false'" not in text
	assert "AI_MEMORY_HISTORY_TRIM_MIN_COMMITS || 'false'" not in text


@pytest.mark.parametrize("wrapper", [INTERNAL_WRAPPER, TEMPLATE_WRAPPER])
def test_wrappers_declare_dispatch_inputs(wrapper: Path) -> None:
	inputs = _on(_load(wrapper))["workflow_dispatch"]["inputs"]
	assert inputs["history_trim"]["type"] == "boolean"
	assert inputs["history_trim"]["default"] is False
	assert inputs["history_restore"]["type"] == "string"
	assert inputs["history_restore"]["default"] == ""


def test_template_forwards_telegram_secret_without_inherit() -> None:
	job = _load(TEMPLATE_WRAPPER)["jobs"]["maintenance"]
	assert job["secrets"] != "inherit"
	assert job["secrets"]["TG_BOT_SECRET"] == "${{ secrets.TG_BOT_SECRET }}"
	assert job["secrets"]["GH_PAT"] == "${{ secrets.GH_PAT }}"


def _step_run(name: str) -> str:
	steps = _load(WF_PATH)["jobs"]["memory_maintenance"]["steps"]
	return next(step["run"] for step in steps if step.get("name") == name)


def _fake_support(tmp_path: Path, helper_body: str) -> tuple[Path, Path]:
	workspace = tmp_path / "workspace"
	scripts_dir = workspace / ".codex-workflow-src" / "scripts"
	scripts_dir.mkdir(parents=True)
	(scripts_dir / "ai_memory_history_trim.py").write_text(helper_body, encoding="utf-8")
	sent = tmp_path / "tg_sent.txt"
	(scripts_dir / "tg_helpers.sh").write_text(
		f'tg_send_msg() {{ printf "%s|%s\\n" "$2" "$1" >> "{sent}"; }}\n', encoding="utf-8"
	)
	return workspace, sent


def _run_step_bash(run: str, workspace: Path, tmp_path: Path, extra_env: dict[str, str]) -> subprocess.CompletedProcess[str]:
	env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
	env.update(
		{
			"GITHUB_WORKSPACE": str(workspace),
			"RUNNER_TEMP": str(tmp_path / "runner-temp"),
			"GITHUB_REPOSITORY": "owner/repo",
			"GITHUB_SERVER_URL": "https://github.com",
			"GITHUB_RUN_ID": "123",
			"GITHUB_OUTPUT": str(tmp_path / "github_output"),
			"PYTHONDONTWRITEBYTECODE": "1",
		}
	)
	env.update(extra_env)
	(tmp_path / "runner-temp").mkdir(exist_ok=True)
	# GitHub runs a step without shell: as `bash -e {0}`.
	return subprocess.run(["bash", "-e", "-c", run], env=env, capture_output=True, text=True, check=False, cwd=str(workspace))


def test_apply_step_alerts_on_tree_mismatch_under_bash_e(tmp_path: Path) -> None:
	helper = (
		"import json, pathlib, sys\n"
		"out = pathlib.Path(sys.argv[sys.argv.index('--output-dir') + 1])\n"
		"out.mkdir(parents=True, exist_ok=True)\n"
		"(out / 'apply_result.json').write_text(json.dumps({'outcome': 'tree_mismatch', 'reason': 'tree_mismatch'}))\n"
		"sys.exit(1)\n"
	)
	workspace, sent = _fake_support(tmp_path, helper)
	result = _run_step_bash(_step_run("Apply ai-memory history trim"), workspace, tmp_path, {})
	assert result.returncode == 1, result.stderr
	assert sent.read_text(encoding="utf-8").startswith("ERROR|"), result.stderr
	assert "outcome=tree_mismatch" in sent.read_text(encoding="utf-8")


@pytest.mark.parametrize(("restore_source", "deleted"), [("", "unknown"), (MONTH_REF, "0")])
def test_prepare_step_logs_prepare_timeout_under_bash_e(tmp_path: Path, restore_source: str, deleted: str) -> None:
	workspace, _sent = _fake_support(tmp_path, "import sys\nsys.exit(124)\n")
	result = _run_step_bash(
		_step_run("Prepare ai-memory history trim"),
		workspace,
		tmp_path,
		{
			"AI_MEMORY_HISTORY_TRIM_MODE": "on",
			"AI_MEMORY_HISTORY_TRIM_MIN_COMMITS": "10000",
			"AI_MEMORY_HISTORY_RESTORE_SOURCE": restore_source,
			"WORKFLOW_SRC_OUTCOME": "success",
			"WORKFLOW_SRC_REF": "stable",
		},
	)
	assert result.returncode == 0, result.stderr
	lines = [line for line in result.stdout.splitlines() if line.startswith(f"{trim.LOG_PREFIX} ")]
	assert len(lines) == 1, result.stdout
	fields = _fields(lines[0])
	assert (fields["outcome"], fields["reason"], fields["deleted_backups"]) == ("error", "prepare_timeout", deleted)


def test_prepare_step_skips_with_insufficient_time_late_in_the_job(tmp_path: Path) -> None:
	import time as _time

	workspace, _sent = _fake_support(tmp_path, "import sys\nsys.exit(124)\n")
	result = _run_step_bash(
		_step_run("Prepare ai-memory history trim"),
		workspace,
		tmp_path,
		{
			"AI_MEMORY_HISTORY_TRIM_MODE": "on",
			"AI_MEMORY_HISTORY_TRIM_MIN_COMMITS": "10000",
			"AI_MEMORY_HISTORY_RESTORE_SOURCE": "",
			"WORKFLOW_SRC_OUTCOME": "success",
			"WORKFLOW_SRC_REF": "stable",
			"MEMORY_MAINT_JOB_START_EPOCH": str(int(_time.time()) - 1000),
		},
	)
	assert result.returncode == 0, result.stderr
	lines = [line for line in result.stdout.splitlines() if line.startswith(f"{trim.LOG_PREFIX} ")]
	assert len(lines) == 1, result.stdout
	fields = _fields(lines[0])
	assert (fields["outcome"], fields["reason"], fields["deleted_backups"]) == ("skipped", "insufficient_time", "0")


@pytest.mark.parametrize(("job_age", "expect_step_cap"), [(0, True), (1000, False)])
def test_apply_step_deadline_is_the_earlier_of_job_and_step_caps(tmp_path: Path, job_age: int, expect_step_cap: bool) -> None:
	import time as _time

	helper = (
		"import json, os, pathlib, sys\n"
		"out = pathlib.Path(sys.argv[sys.argv.index('--output-dir') + 1])\n"
		"out.mkdir(parents=True, exist_ok=True)\n"
		"(out / 'deadline.txt').write_text(os.environ.get('AI_MEMORY_HISTORY_TRIM_DEADLINE_EPOCH', ''))\n"
		"(out / 'apply_result.json').write_text(json.dumps({'outcome': 'skipped', 'reason': 'backup_failed'}))\n"
	)
	workspace, _sent = _fake_support(tmp_path, helper)
	job_start = int(_time.time()) - job_age
	before = int(_time.time())
	result = _run_step_bash(
		_step_run("Apply ai-memory history trim"),
		workspace,
		tmp_path,
		{
			"MEMORY_MAINT_JOB_START_EPOCH": str(job_start),
			"AI_MEMORY_HISTORY_TRIM_JOB_BUDGET_SECONDS": "1200",
			"AI_MEMORY_HISTORY_TRIM_APPLY_STEP_SECONDS": "900",
		},
	)
	after = int(_time.time())
	assert result.returncode == 0, result.stderr
	deadline = int((tmp_path / "runner-temp" / "ai-memory-history-trim" / "deadline.txt").read_text(encoding="utf-8"))
	if expect_step_cap:
		assert before + 870 <= deadline <= after + 870
	else:
		assert deadline == job_start + 1200 - 60
