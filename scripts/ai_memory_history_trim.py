#!/usr/bin/env python3
"""Trim the ai-memory branch history on a schedule (issue #11767).

Every memory write adds a commit to the memory branch and nothing removed old
ones (about 510,000 commits in coding-workflows). This helper replaces that
history with one new root commit whose tree is the current tip's tree object,
unchanged, so the current files stay byte-for-byte the same.

It runs from the trusted workflow-source checkout
(``.codex-workflow-src/scripts``) in the monthly ``memory_maintenance`` job of
``.github/workflows/memory_maintenance.yml``, never from the caller checkout.

Subcommands:

``prepare --output-dir DIR``
	Reads the switch, the branch state (one GraphQL read) and the branch rules
	(read only, never changed). In ``on`` mode on an allowed event it deletes
	backup refs from earlier months, fetches the full branch and writes a
	verified ``git bundle`` for the backup artifact. A restore request
	(``AI_MEMORY_HISTORY_RESTORE_SOURCE``) is validated and staged instead.

``apply --output-dir DIR``
	Requires the bundle upload to have succeeded, then runs a bounded
	``--force-with-lease`` loop: re-read the tip, fast-forward the
	``refs/ai-memory-backup/<YYYY-MM>`` backup ref, build the root commit from
	the tip tree, and push it leased on that tip. Afterwards the remote commit
	is read back and its tree compared; a difference exits 1.

Switches (repository variables, defaulted again here per section 8):
	AI_MEMORY_HISTORY_TRIM_MODE         off (default) | dry_run | on
	AI_MEMORY_HISTORY_TRIM_MIN_COMMITS  trim only above this count (default 10000)

Exactly one ``AI_MEMORY_HISTORY_TRIM`` line is printed per run, by whichever
subcommand finishes the run. Git stderr is redacted and no URL is printed.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import random
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

try:
	import ai_memory_lib
except ModuleNotFoundError:
	from scripts import ai_memory_lib


LOG_PREFIX = "AI_MEMORY_HISTORY_TRIM"
MODES = ("off", "dry_run", "on")
DEFAULT_MIN_COMMITS = 10000
DEFAULT_MEMORY_BRANCH = "ai-memory"
BACKUP_REF_PREFIX = "refs/ai-memory-backup/"
BACKUP_MONTH_REF_RE = re.compile(r"^refs/ai-memory-backup/([0-9]{4})-(0[1-9]|1[0-2])$")
RESTORE_RUN_RE = re.compile(r"^run:([0-9]{1,20})$")
BRANCH_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,99}$")
REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
SHA_RE = re.compile(r"^[0-9a-f]{40,64}$")
ARTIFACT_PREFIX = "ai-memory-history-backup-"
# Restore by run id accepts only runs of the memory maintenance wrappers
# (this repository's and the consumer template's installed path).
WRAPPER_WORKFLOW_PATHS = (
	".github/workflows/internal-memory-maintenance.yml",
	".github/workflows/ai-memory-maintenance.yml",
)
RESTORE_RUN_EVENTS = ("schedule", "workflow_dispatch")
BLOCKING_RULE_TYPES = frozenset({"non_fast_forward", "update", "pull_request"})
MAX_LEASE_ATTEMPTS = 8
BACKOFF_CAP_SECONDS = 15.0
VERIFY_FETCH_DEPTH = 200
# apply starts no lease push (or restore upload) with less than this left
# before AI_MEMORY_HISTORY_TRIM_DEADLINE_EPOCH, so the job deadline cannot end
# it between the push and the tree read-back.
APPLY_PUSH_RESERVE_SECONDS = 120
GH_API_TIMEOUT_SECONDS = 120
BOT_NAME = "codex-bot"
BOT_EMAIL = "codex-bot@users.noreply.invalid"
STATE_FILE = "state.json"
APPLY_RESULT_FILE = "apply_result.json"
RETRYABLE_PUSH_MARKERS = (
	"stale info",
	"fetch first",
	"non-fast-forward",
	"cannot lock ref",
	"failed to update ref",
	"incorrect old value",
)
LOG_FIELDS = (
	"mode",
	"outcome",
	"reason",
	"commits_before",
	"commits_after",
	"threshold",
	"disk_usage_kb",
	"rules",
	"rules_scope",
	"backup_ref",
	"backup_artifact",
	"deleted_backups",
	"attempts",
)


class TrimError(Exception):
	"""A failure whose message is a bounded reason token (no secrets)."""


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _utc_now() -> datetime.datetime:
	return datetime.datetime.now(datetime.timezone.utc)


def _current_month() -> str:
	return _utc_now().strftime("%Y-%m")


def _warn(message: str) -> None:
	print(f"::warning::{LOG_PREFIX}: {message}", file=sys.stderr)


def _first_line(text: str) -> str:
	redacted = ai_memory_lib._redact_memory_push_stderr(text or "")
	return (redacted.splitlines() or [""])[0][:200]


def _log_value(value: Any) -> str:
	text = str(value) if value is not None and str(value) != "" else "none"
	return re.sub(r"[^A-Za-z0-9_./:@+-]", "_", text)[:200]


def _new_state(mode: str, threshold: int | None) -> dict[str, Any]:
	return {
		"mode": mode,
		"outcome": "skipped",
		"reason": "none",
		"commits_before": "unknown",
		"commits_after": "unknown",
		"threshold": threshold if threshold is not None else "invalid",
		"disk_usage_kb": "unknown",
		"rules": "unknown",
		"rules_scope": "unknown",
		"backup_ref": "none",
		"backup_artifact": "none",
		"deleted_backups": 0,
		"attempts": 0,
	}


def format_log_line(state: dict[str, Any]) -> str:
	return LOG_PREFIX + " " + " ".join(f"{field}={_log_value(state.get(field))}" for field in LOG_FIELDS)


def _emit(state: dict[str, Any]) -> None:
	print(format_log_line(state), flush=True)


def _finish(state: dict[str, Any], outcome: str, reason: str) -> int:
	state["outcome"] = outcome
	state["reason"] = reason
	_emit(state)
	return 0


def _write_outputs(values: dict[str, Any]) -> None:
	output_path = os.environ.get("GITHUB_OUTPUT", "")
	if not output_path:
		return
	with open(output_path, "a", encoding="utf-8") as handle:
		for key, value in values.items():
			text = str(value)
			if "\n" in text or "\r" in text:
				raise TrimError("output_value_has_newline")
			handle.write(f"{key}={text}\n")


def _save_json(path: Path, payload: dict[str, Any]) -> None:
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")


def _read_mode() -> str:
	raw = os.environ.get("AI_MEMORY_HISTORY_TRIM_MODE", "").strip().lower().replace("-", "_")
	if not raw:
		return "off"
	if raw in MODES:
		return raw
	_warn(f"unknown AI_MEMORY_HISTORY_TRIM_MODE={_log_value(raw)[:40]}; treating it as off")
	return "off"


def _read_threshold() -> int | None:
	raw = os.environ.get("AI_MEMORY_HISTORY_TRIM_MIN_COMMITS", "").strip() or str(DEFAULT_MIN_COMMITS)
	if not re.fullmatch(r"[0-9]{1,12}", raw):
		return None
	value = int(raw)
	return value if value >= 1 else None


def _event_allowed() -> bool:
	return os.environ.get("AI_MEMORY_HISTORY_TRIM_EVENT_ALLOWED", "").strip().lower() == "true"


def _memory_branch() -> str | None:
	branch = os.environ.get("AI_MEMORY_BRANCH", "").strip() or DEFAULT_MEMORY_BRANCH
	if not BRANCH_NAME_RE.fullmatch(branch) or ".." in branch or branch.endswith((".lock", "/", ".")):
		return None
	return branch


def _run_token() -> tuple[str, str]:
	run_id = os.environ.get("GITHUB_RUN_ID", "").strip()
	attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "").strip()
	run_id = run_id if re.fullmatch(r"[0-9]{1,20}", run_id) else "local"
	attempt = attempt if re.fullmatch(r"[0-9]{1,6}", attempt) else "1"
	return run_id, attempt


def _apply_out_of_time() -> bool:
	"""True when the job deadline leaves too little time for a push and its read-back.

	AI_MEMORY_HISTORY_TRIM_DEADLINE_EPOCH is set by the apply step from the job
	start and timeout; unset or invalid means no deadline (local runs, tests).
	"""
	raw = os.environ.get("AI_MEMORY_HISTORY_TRIM_DEADLINE_EPOCH", "").strip()
	if not re.fullmatch(r"[0-9]{1,12}", raw):
		return False
	return int(raw) - time.time() < APPLY_PUSH_RESERVE_SECONDS


def _backoff_seconds(attempt: int) -> float:
	return random.uniform(0.5, 1.0) * min(BACKOFF_CAP_SECONDS, float(2 ** max(0, attempt - 1)))


# ---------------------------------------------------------------------------
# Git
# ---------------------------------------------------------------------------


def _git(cwd: Path, args: list[str], *, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
	# _run_git strips the repo-pinning git variables, so every call resolves
	# its repository from cwd (the throwaway bare repository).
	return ai_memory_lib._run_git(cwd, list(args), check=False, input_text=input_text)


def _git_out(cwd: Path, args: list[str], reason: str) -> str:
	process = _git(cwd, args)
	if process.returncode != 0:
		raise TrimError(reason)
	return (process.stdout or "").strip()


def _init_bare(path: Path) -> Path:
	path.parent.mkdir(parents=True, exist_ok=True)
	if not (path / "HEAD").is_file():
		_git_out(path.parent, ["init", "--bare", "--quiet", str(path)], "init_failed")
	return path


def _ls_remote(cwd: Path, url: str, pattern: str) -> dict[str, str] | None:
	process = _git(cwd, ["ls-remote", url, pattern])
	if process.returncode != 0:
		_warn(f"ls-remote failed: {_first_line(process.stderr)}")
		return None
	refs: dict[str, str] = {}
	for line in (process.stdout or "").splitlines():
		parts = line.strip().split("\t")
		if len(parts) == 2 and SHA_RE.fullmatch(parts[0]):
			refs[parts[1]] = parts[0]
	return refs


def _is_ancestor(repo_git: Path, ancestor: str, descendant: str) -> bool:
	return _git(repo_git, ["merge-base", "--is-ancestor", ancestor, descendant]).returncode == 0


def _fetch_branch(repo_git: Path, url: str, branch: str) -> str | None:
	fetch = _git(repo_git, ["fetch", "--no-tags", "--quiet", url, f"+refs/heads/{branch}:refs/heads/{branch}"])
	if fetch.returncode != 0:
		_warn(f"memory branch fetch failed: {_first_line(fetch.stderr)}")
		return None
	tip = _git(repo_git, ["rev-parse", "--verify", "--quiet", f"refs/heads/{branch}^{{commit}}"])
	value = (tip.stdout or "").strip()
	return value if tip.returncode == 0 and SHA_RE.fullmatch(value) else None


def _commit_tree(repo_git: Path, tree: str, parents: list[str], message: str) -> str:
	args = ["-c", f"user.name={BOT_NAME}", "-c", f"user.email={BOT_EMAIL}", "commit-tree", tree]
	for parent in parents:
		args.extend(["-p", parent])
	args.extend(["-F", "-"])
	process = _git(repo_git, args, input_text=message)
	commit = (process.stdout or "").strip()
	if process.returncode != 0 or not SHA_RE.fullmatch(commit):
		raise TrimError("commit_tree_failed")
	return commit


def _lease_push(repo_git: Path, url: str, branch: str, expected_tip: str, new_commit: str) -> tuple[str, str]:
	"""Push new_commit to the branch leased on expected_tip.

	Returns ("ok"|"retry"|"rejected", redacted first line).
	"""
	push = _git(
		repo_git,
		[
			"push",
			"--porcelain",
			f"--force-with-lease=refs/heads/{branch}:{expected_tip}",
			url,
			f"{new_commit}:refs/heads/{branch}",
		],
	)
	if push.returncode == 0:
		return "ok", ""
	detail = f"{push.stdout or ''}\n{push.stderr or ''}"
	lowered = detail.lower()
	if any(marker in lowered for marker in RETRYABLE_PUSH_MARKERS):
		return "retry", _first_line(push.stderr or push.stdout or "")
	return "rejected", _first_line(push.stderr or push.stdout or "")


def _verify_remote_branch(
	work_dir: Path,
	url: str,
	branch: str,
	expected_commit: str,
	expected_tree: str,
	expected_parents: list[str],
) -> tuple[str, str]:
	"""Read the pushed commit back from the remote and compare it.

	Returns (status, commits_after). status is ``ok``, ``mismatch`` or
	``incomplete`` (the commit is not within the verify depth any more, for
	example after a later rewrite or a burst of writes on top of it).
	"""
	verify_git = _init_bare(work_dir / f"verify-{uuid.uuid4().hex}.git")
	fetch = _git(
		verify_git,
		["fetch", "--no-tags", "--quiet", f"--depth={VERIFY_FETCH_DEPTH}", url, f"+refs/heads/{branch}:refs/heads/{branch}"],
	)
	if fetch.returncode != 0:
		_warn(f"verify fetch failed: {_first_line(fetch.stderr)}")
		return "incomplete", "unknown"
	listed = _git(verify_git, ["rev-list", f"refs/heads/{branch}"])
	commits = (listed.stdout or "").split()
	if listed.returncode != 0 or expected_commit not in commits:
		return "incomplete", "unknown"
	# cat-file shows the raw commit object, so parent lines are exact even
	# at a shallow boundary.
	raw = _git(verify_git, ["cat-file", "-p", expected_commit])
	if raw.returncode != 0:
		return "incomplete", "unknown"
	header = (raw.stdout or "").split("\n\n", 1)[0].splitlines()
	tree = next((line.split(" ", 1)[1] for line in header if line.startswith("tree ")), "")
	parents = [line.split(" ", 1)[1] for line in header if line.startswith("parent ")]
	if tree != expected_tree or parents != expected_parents:
		return "mismatch", "unknown"
	commits_after = str(len(commits)) if not expected_parents else "unknown"
	return "ok", commits_after


# ---------------------------------------------------------------------------
# GitHub API (one GraphQL read, 2-3 rule reads; tests replace _gh_api_json)
# ---------------------------------------------------------------------------


def _gh_api_json(args: list[str]) -> Any:
	try:
		process = subprocess.run(
			["gh", "api", *args],
			capture_output=True,
			text=True,
			check=False,
			timeout=GH_API_TIMEOUT_SECONDS,
		)
	except (OSError, subprocess.TimeoutExpired) as exc:
		raise TrimError("gh_api_failed") from exc
	if process.returncode != 0:
		raise TrimError("gh_api_failed")
	try:
		return json.loads(process.stdout or "null")
	except json.JSONDecodeError as exc:
		raise TrimError("gh_api_bad_json") from exc


def fetch_branch_info(repository: str, branch: str) -> dict[str, Any] | None:
	"""One GraphQL read: default branch, disk usage, tip, tree, commit count.

	The commit count can time out on a very long history, so a failed read is
	retried once without it (count then reported as unknown). ``first: 1`` is
	used for the count because some GraphQL servers reject ``first: 0``.
	"""
	owner, name = repository.split("/", 1)
	for with_count in (True, False):
		history = " history(first: 1) { totalCount }" if with_count else ""
		query = (
			"query($owner: String!, $name: String!, $qualified: String!) { repository(owner: $owner, name: $name) {"
			" defaultBranchRef { name } diskUsage ref(qualifiedName: $qualified) { target { ... on Commit {"
			f" oid tree {{ oid }}{history} }} }} }} }} }}"
		)
		try:
			payload = _gh_api_json(
				[
					"graphql",
					"-f",
					f"query={query}",
					"-f",
					f"owner={owner}",
					"-f",
					f"name={name}",
					"-f",
					f"qualified=refs/heads/{branch}",
				]
			)
		except TrimError:
			continue
		repo_data = ((payload or {}).get("data") or {}).get("repository") if isinstance(payload, dict) else None
		if not isinstance(repo_data, dict):
			continue
		target = ((repo_data.get("ref") or {}).get("target") or {}) if isinstance(repo_data.get("ref"), dict) else {}
		count = ((target.get("history") or {}).get("totalCount")) if isinstance(target, dict) else None
		disk_usage = repo_data.get("diskUsage")
		return {
			"default_branch": ((repo_data.get("defaultBranchRef") or {}).get("name") or ""),
			"disk_usage_kb": disk_usage if isinstance(disk_usage, int) else "unknown",
			"exists": bool(target.get("oid")) if isinstance(target, dict) else False,
			"tip": target.get("oid") if isinstance(target, dict) else None,
			"count": count if isinstance(count, int) and count >= 0 else None,
		}
	return None


def check_rules(repository: str, branch: str, default_branch: str) -> tuple[str, str]:
	"""Report whether the rules allow the forced push on the memory branch only.

	Rules are read, never changed. Returns (rules, rules_scope):
	rules is ok | blocks_force_push | unknown; rules_scope is ai_memory_only |
	broader | unknown (broader: the default branch has no non_fast_forward rule).

	rules_scope is a deliberate proxy: ai_memory_only means the default branch
	blocks forced pushes, not that every other branch does. Listing every
	ruleset and its ref conditions would add one API read per ruleset, so
	other branches are not inspected.
	"""
	rules = "unknown"
	try:
		branch_rules = _gh_api_json([f"repos/{repository}/rules/branches/{branch}"])
		if not isinstance(branch_rules, list):
			raise TrimError("rules_bad_shape")
		types = {rule.get("type") for rule in branch_rules if isinstance(rule, dict)}
		rules = "blocks_force_push" if types & BLOCKING_RULE_TYPES else "ok"
		branch_info = _gh_api_json([f"repos/{repository}/branches/{branch}"])
		if isinstance(branch_info, dict) and branch_info.get("protected") is True:
			protection = _gh_api_json([f"repos/{repository}/branches/{branch}/protection"])
			allow = ((protection or {}).get("allow_force_pushes") or {}).get("enabled") if isinstance(protection, dict) else None
			if allow is not True:
				rules = "blocks_force_push"
	except TrimError:
		rules = "unknown"
	scope = "unknown"
	if default_branch and BRANCH_NAME_RE.fullmatch(default_branch):
		try:
			default_rules = _gh_api_json([f"repos/{repository}/rules/branches/{default_branch}"])
			if isinstance(default_rules, list):
				default_types = {rule.get("type") for rule in default_rules if isinstance(rule, dict)}
				scope = "ai_memory_only" if "non_fast_forward" in default_types else "broader"
		except TrimError:
			scope = "unknown"
	if scope == "broader":
		_warn(f"no ruleset blocks force pushes on the default branch {default_branch}; the forced push is not limited to the memory branch (rulesets are reported, never changed)")
	if rules == "blocks_force_push":
		_warn(f"rules block a forced push on {branch}; the trim is skipped until they allow it (rulesets are reported, never changed)")
	return rules, scope


# ---------------------------------------------------------------------------
# prepare
# ---------------------------------------------------------------------------


def _delete_old_backup_refs(repo_git: Path, url: str) -> int:
	refs = _ls_remote(repo_git, url, f"{BACKUP_REF_PREFIX}*")
	if refs is None:
		return 0
	current = _current_month()
	stale = []
	for ref in sorted(refs):
		match = BACKUP_MONTH_REF_RE.fullmatch(ref)
		if match and f"{match.group(1)}-{match.group(2)}" < current:
			stale.append(ref)
	if not stale:
		return 0
	push = _git(repo_git, ["push", "--porcelain", url, *[f":{ref}" for ref in stale]])
	if push.returncode != 0:
		_warn(f"old backup ref delete failed: {_first_line(push.stderr)}")
		return 0
	return len(stale)


def _current_workflow_path() -> str:
	workflow_ref = os.environ.get("GITHUB_WORKFLOW_REF", "")
	repository = os.environ.get("GITHUB_REPOSITORY", "")
	prefix = f"{repository}/"
	if repository and workflow_ref.startswith(prefix):
		return workflow_ref[len(prefix):].split("@", 1)[0]
	return ""


def _download_restore_bundle(repository: str, run_id: str, default_branch: str, output_dir: Path) -> tuple[Path, str]:
	run = _gh_api_json([f"repos/{repository}/actions/runs/{run_id}"])
	if not isinstance(run, dict):
		raise TrimError("restore_run_invalid")
	allowed_paths = set(WRAPPER_WORKFLOW_PATHS)
	current_path = _current_workflow_path()
	if current_path:
		allowed_paths.add(current_path)
	# The Actions API returns the path with an "@<ref>" suffix; strip it as
	# _current_workflow_path() does. head_branch and event still gate trust.
	run_path = str(run.get("path") or "").split("@", 1)[0]
	if (
		run_path not in allowed_paths
		or not default_branch
		or run.get("head_branch") != default_branch
		or run.get("event") not in RESTORE_RUN_EVENTS
	):
		raise TrimError("restore_run_not_trusted")
	download_dir = output_dir / "restore-download"
	download_dir.mkdir(parents=True, exist_ok=True)
	try:
		process = subprocess.run(
			["gh", "run", "download", run_id, "--repo", repository, "--pattern", f"{ARTIFACT_PREFIX}*", "--dir", str(download_dir)],
			capture_output=True,
			text=True,
			check=False,
			# Below the prepare step's 20-minute cap so the handler below
			# still maps a slow download to restore_download_failed.
			timeout=900,
		)
	except (OSError, subprocess.TimeoutExpired) as exc:
		raise TrimError("restore_download_failed") from exc
	if process.returncode != 0:
		raise TrimError("restore_download_failed")
	bundles = sorted(path for path in download_dir.rglob("*.bundle") if path.is_file() and not path.is_symlink())
	if len(bundles) > 1:
		# A re-run uploads one artifact per attempt (<prefix><run_id>-<attempt>);
		# take the newest attempt, and refuse anything that does not parse.
		attempt_re = re.compile(rf"^{re.escape(ARTIFACT_PREFIX)}{run_id}-([0-9]{{1,6}})$")
		parsed = [(attempt_re.fullmatch(path.parent.name), path) for path in bundles]
		if not all(match for match, _path in parsed) or len({path.parent.name for path in bundles}) != len(bundles):
			raise TrimError("restore_bundle_not_found")
		bundles = [max(parsed, key=lambda item: int(item[0].group(1)))[1]]  # type: ignore[union-attr]
	if len(bundles) != 1:
		raise TrimError("restore_bundle_not_found")
	return bundles[0], bundles[0].parent.name


def _prepare_restore(
	state: dict[str, Any],
	output_dir: Path,
	repo_root: Path,
	repository: str,
	branch: str,
	info: dict[str, Any],
	restore_source: str,
) -> int:
	if not info.get("exists"):
		return _finish(state, "skipped", "branch_absent")
	url = ai_memory_lib._resolve_origin_url(repo_root)
	repo_git = _init_bare(output_dir / "repo.git")
	staged: dict[str, Any] = {"action": "restore", "branch": branch, "restore_source": restore_source}
	if BACKUP_MONTH_REF_RE.fullmatch(restore_source):
		refs = _ls_remote(repo_git, url, restore_source)
		if refs is None:
			return _finish(state, "error", "ls_remote_failed")
		if restore_source not in refs:
			return _finish(state, "skipped", "restore_source_missing")
		staged["restore_ref"] = restore_source
		state["backup_ref"] = restore_source
	else:
		run_id = RESTORE_RUN_RE.fullmatch(restore_source).group(1)  # type: ignore[union-attr]
		try:
			bundle_path, artifact_name = _download_restore_bundle(repository, run_id, info.get("default_branch") or "", output_dir)
		except TrimError as exc:
			return _finish(state, "skipped", str(exc))
		staged["bundle_path"] = str(bundle_path)
		state["backup_artifact"] = artifact_name
	_save_json(output_dir / STATE_FILE, {**state, **staged})
	_write_outputs({"action": "restore"})
	print(f"{LOG_PREFIX}_PREPARED action=restore source={_log_value(restore_source)}", flush=True)
	return 0


def _prepare(state: dict[str, Any], output_dir: Path, repo_root: Path, restore_source: str, threshold: int | None) -> int:
	mode = state["mode"]
	branch = _memory_branch()
	if branch is None:
		return _finish(state, "skipped", "invalid_branch")
	repository = os.environ.get("GITHUB_REPOSITORY", "").strip()
	if not REPOSITORY_RE.fullmatch(repository):
		return _finish(state, "skipped", "missing_repository")
	if restore_source and not (BACKUP_MONTH_REF_RE.fullmatch(restore_source) or RESTORE_RUN_RE.fullmatch(restore_source)):
		return _finish(state, "skipped", "invalid_restore_source")
	if not restore_source and threshold is None:
		return _finish(state, "skipped", "invalid_threshold")

	info = fetch_branch_info(repository, branch)
	if info is None:
		return _finish(state, "error", "api_failed")
	state["disk_usage_kb"] = info.get("disk_usage_kb", "unknown")
	if info.get("count") is not None:
		state["commits_before"] = info["count"]
	rules, scope = check_rules(repository, branch, info.get("default_branch") or "")
	state["rules"] = rules
	state["rules_scope"] = scope

	if restore_source:
		return _prepare_restore(state, output_dir, repo_root, repository, branch, info, restore_source)

	assert threshold is not None
	trim_allowed = mode == "on" and _event_allowed()
	url = ""
	repo_git = output_dir / "repo.git"
	if trim_allowed:
		url = ai_memory_lib._resolve_origin_url(repo_root)
		_init_bare(repo_git)
		# Runs even below the threshold: deleting last month's backup ref is
		# what lets GitHub free the old history.
		state["deleted_backups"] = _delete_old_backup_refs(repo_git, url)

	if not info.get("exists"):
		return _finish(state, "skipped", "branch_absent")
	count = info.get("count")
	if count is not None and count <= threshold:
		return _finish(state, "skipped", "below_threshold")
	if mode == "dry_run":
		return _finish(state, "dry_run", "would_trim" if count is not None else "count_unknown")
	if not trim_allowed:
		return _finish(state, "dry_run", "event_not_allowed")
	if rules != "ok":
		return _finish(state, "skipped", "rules_blocks_force_push" if rules == "blocks_force_push" else "rules_unknown")

	old_tip = _fetch_branch(repo_git, url, branch)
	if old_tip is None:
		return _finish(state, "skipped", "clone_failed")
	if count is None:
		counted = _git(repo_git, ["rev-list", "--count", old_tip])
		if counted.returncode != 0 or not (counted.stdout or "").strip().isdigit():
			return _finish(state, "skipped", "clone_failed")
		count = int(counted.stdout.strip())
		state["commits_before"] = count
		if count <= threshold:
			return _finish(state, "skipped", "below_threshold")

	backup_ref = f"{BACKUP_REF_PREFIX}{_current_month()}"
	existing = _ls_remote(repo_git, url, backup_ref)
	if existing is None:
		return _finish(state, "error", "ls_remote_failed")
	if backup_ref in existing and not _is_ancestor(repo_git, existing[backup_ref], old_tip):
		# A trim already ran this month: never overwrite its backup.
		state["backup_ref"] = backup_ref
		return _finish(state, "skipped", "backup_ref_exists")

	bundle_path = output_dir / f"ai-memory-{old_tip}.bundle"
	bundle = _git(repo_git, ["bundle", "create", str(bundle_path), f"refs/heads/{branch}"])
	if bundle.returncode != 0 or _git(repo_git, ["bundle", "verify", str(bundle_path)]).returncode != 0:
		_warn(f"bundle failed: {_first_line(bundle.stderr)}")
		return _finish(state, "skipped", "bundle_failed")

	run_id, attempt = _run_token()
	artifact_name = f"{ARTIFACT_PREFIX}{run_id}-{attempt}"
	staged = {
		"action": "trim",
		"branch": branch,
		"old_tip": old_tip,
		"bundle_path": str(bundle_path),
		"artifact_name": artifact_name,
		"planned_backup_ref": backup_ref,
	}
	_save_json(output_dir / STATE_FILE, {**state, **staged})
	_write_outputs(
		{
			"action": "trim",
			"old_tip": old_tip,
			"bundle_path": str(bundle_path),
			"artifact_name": artifact_name,
			"commits_before": state["commits_before"],
		}
	)
	print(f"{LOG_PREFIX}_PREPARED action=trim old_tip={old_tip} commits_before={_log_value(state['commits_before'])}", flush=True)
	return 0


def run_prepare(output_dir: Path, repo_root: Path) -> int:
	mode = _read_mode()
	threshold = _read_threshold()
	state = _new_state(mode, threshold)
	restore_source = os.environ.get("AI_MEMORY_HISTORY_RESTORE_SOURCE", "").strip()
	if mode == "off" and not restore_source:
		# No git or API call when switched off.
		return _finish(state, "skipped", "disabled")
	output_dir.mkdir(parents=True, exist_ok=True)
	try:
		return _prepare(state, output_dir, repo_root, restore_source, threshold)
	except Exception as exc:  # noqa: BLE001 - fail open: nothing was changed yet
		_warn(f"prepare failed: {type(exc).__name__}")
		reason = str(exc) if isinstance(exc, TrimError) else "unexpected_error"
		return _finish(state, "error", reason)


# ---------------------------------------------------------------------------
# apply
# ---------------------------------------------------------------------------


def _record_verify(state: dict[str, Any], status: str, commits_after: str, success_outcome: str) -> int:
	if status == "mismatch":
		print(f"::error::{LOG_PREFIX}: the pushed memory branch tree differs from the source tree; restore from {_log_value(state.get('backup_ref'))}", file=sys.stderr)
		state["outcome"] = "tree_mismatch"
		state["reason"] = "tree_mismatch"
		return 1
	state["commits_after"] = commits_after
	state["outcome"] = success_outcome
	state["reason"] = "none" if status == "ok" else "verify_incomplete"
	if status != "ok":
		_warn("the pushed commit could not be read back within the verify depth")
	return 0


def _apply_trim(state: dict[str, Any], output_dir: Path, repo_root: Path) -> int:
	if os.environ.get("AI_MEMORY_HISTORY_BACKUP_UPLOAD_OUTCOME", "").strip() != "success":
		state["outcome"], state["reason"] = "skipped", "backup_failed"
		return 0
	branch = state["branch"]
	first_tip = state["old_tip"]
	backup_ref = state["planned_backup_ref"]
	if not BACKUP_MONTH_REF_RE.fullmatch(backup_ref) or not SHA_RE.fullmatch(first_tip):
		raise TrimError("state_invalid")
	state["backup_artifact"] = state.get("artifact_name") or "none"
	run_id, _attempt = _run_token()
	url = ai_memory_lib._resolve_origin_url(repo_root)
	repo_git = _init_bare(output_dir / "repo.git")
	local_tip = first_tip
	for attempt in range(1, MAX_LEASE_ATTEMPTS + 1):
		state["attempts"] = attempt
		if _apply_out_of_time():
			state["outcome"], state["reason"] = "gave_up", "insufficient_time"
			return 0
		heads = _ls_remote(repo_git, url, f"refs/heads/{branch}")
		if heads is None:
			state["outcome"], state["reason"] = "gave_up", "ls_remote_failed"
			return 0
		tip = heads.get(f"refs/heads/{branch}")
		if not tip:
			state["outcome"], state["reason"] = "gave_up", "branch_absent"
			return 0
		if tip != local_tip:
			fetched = _fetch_branch(repo_git, url, branch)
			if fetched is None:
				state["outcome"], state["reason"] = "gave_up", "fetch_failed"
				return 0
			tip = local_tip = fetched
		if not _is_ancestor(repo_git, first_tip, tip):
			state["outcome"], state["reason"] = "gave_up", "tip_rewritten"
			return 0
		backup_push = _git(repo_git, ["push", "--porcelain", url, f"{tip}:{backup_ref}"])
		if backup_push.returncode != 0:
			_warn(f"backup ref push refused: {_first_line(backup_push.stderr or backup_push.stdout)}")
			state["outcome"], state["reason"] = "gave_up", "backup_ref_conflict"
			return 0
		state["backup_ref"] = backup_ref
		tree = _git_out(repo_git, ["rev-parse", f"{tip}^{{tree}}"], "rev_parse_failed")
		count = _git_out(repo_git, ["rev-list", "--count", tip], "rev_list_failed")
		state["commits_before"] = int(count) if count.isdigit() else state["commits_before"]
		message = (
			"ai-memory: history trimmed\n\n"
			f"old-tip: {tip}\n"
			f"commits: {count}\n"
			f"backup-ref: {backup_ref}\n"
			f"backup-artifact: {state['backup_artifact']} run {run_id}\n"
		)
		new_root = _commit_tree(repo_git, tree, [], message)
		status, detail = _lease_push(repo_git, url, branch, tip, new_root)
		if status == "ok":
			verify_status, commits_after = _verify_remote_branch(output_dir, url, branch, new_root, tree, [])
			return _record_verify(state, verify_status, commits_after, "trimmed")
		if status == "rejected":
			_warn(f"lease push rejected: {detail}")
			state["outcome"], state["reason"] = "push_rejected", "push_rejected"
			return 0
		if attempt < MAX_LEASE_ATTEMPTS:
			time.sleep(_backoff_seconds(attempt))
	state["outcome"], state["reason"] = "gave_up", "tip_moved"
	return 0


def _apply_restore(state: dict[str, Any], output_dir: Path, repo_root: Path) -> int:
	branch = state["branch"]
	url = ai_memory_lib._resolve_origin_url(repo_root)
	repo_git = _init_bare(output_dir / "repo.git")
	restore_ref = state.get("restore_ref") or ""
	bundle_path = state.get("bundle_path") or ""
	if restore_ref:
		if not BACKUP_MONTH_REF_RE.fullmatch(restore_ref):
			raise TrimError("state_invalid")
		fetch = _git(repo_git, ["fetch", "--no-tags", "--quiet", url, f"+{restore_ref}:refs/restore/backup"])
		if fetch.returncode != 0:
			state["outcome"], state["reason"] = "skipped", "restore_fetch_failed"
			return 0
	else:
		bundle = Path(bundle_path)
		if not bundle.is_file() or bundle.is_symlink():
			state["outcome"], state["reason"] = "skipped", "bundle_invalid"
			return 0
		heads = _git(repo_git, ["bundle", "list-heads", str(bundle)])
		head_refs = [line.split(" ", 1)[1].strip() for line in (heads.stdout or "").splitlines() if " " in line]
		if (
			_git(repo_git, ["bundle", "verify", str(bundle)]).returncode != 0
			or heads.returncode != 0
			or f"refs/heads/{branch}" not in head_refs
		):
			state["outcome"], state["reason"] = "skipped", "bundle_invalid"
			return 0
		fetch = _git(repo_git, ["fetch", "--no-tags", "--quiet", str(bundle), f"+refs/heads/{branch}:refs/restore/backup"])
		if fetch.returncode != 0:
			state["outcome"], state["reason"] = "skipped", "bundle_invalid"
			return 0
	backup_tip = _git_out(repo_git, ["rev-parse", "--verify", "refs/restore/backup^{commit}"], "rev_parse_failed")

	upload_ref = ""
	if _apply_out_of_time():
		state["outcome"], state["reason"] = "gave_up", "insufficient_time"
		return 0
	if not restore_ref:
		# Upload the old history once, so each lease attempt below is a
		# small push. The temporary ref is deleted afterwards.
		run_id, _attempt = _run_token()
		upload_ref = f"{BACKUP_REF_PREFIX}restore-{run_id}"
		upload = _git(repo_git, ["push", "--porcelain", url, f"{backup_tip}:{upload_ref}"])
		if upload.returncode != 0:
			_warn(f"restore upload failed: {_first_line(upload.stderr)}")
			state["outcome"], state["reason"] = "gave_up", "restore_upload_failed"
			return 0
	try:
		for attempt in range(1, MAX_LEASE_ATTEMPTS + 1):
			state["attempts"] = attempt
			if _apply_out_of_time():
				state["outcome"], state["reason"] = "gave_up", "insufficient_time"
				return 0
			current = _fetch_branch(repo_git, url, branch)
			if current is None:
				state["outcome"], state["reason"] = "gave_up", "fetch_failed"
				return 0
			if _is_ancestor(repo_git, backup_tip, current):
				state["outcome"], state["reason"] = "skipped", "already_restored"
				return 0
			tree = _git_out(repo_git, ["rev-parse", f"{current}^{{tree}}"], "rev_parse_failed")
			message = (
				"ai-memory: history restored\n\n"
				f"restored-from: {state.get('restore_source', '')}\n"
				f"previous-tip: {current}\n"
			)
			restored = _commit_tree(repo_git, tree, [backup_tip], message)
			status, detail = _lease_push(repo_git, url, branch, current, restored)
			if status == "ok":
				verify_status, _unused = _verify_remote_branch(output_dir, url, branch, restored, tree, [backup_tip])
				outcome_code = _record_verify(state, verify_status, "unknown", "restored")
				if verify_status == "ok":
					counted = _git(repo_git, ["rev-list", "--count", restored])
					if counted.returncode == 0 and (counted.stdout or "").strip().isdigit():
						state["commits_after"] = int(counted.stdout.strip())
				return outcome_code
			if status == "rejected":
				_warn(f"lease push rejected: {detail}")
				state["outcome"], state["reason"] = "push_rejected", "push_rejected"
				return 0
			if attempt < MAX_LEASE_ATTEMPTS:
				time.sleep(_backoff_seconds(attempt))
		state["outcome"], state["reason"] = "gave_up", "tip_moved"
		return 0
	finally:
		if upload_ref:
			cleanup = _git(repo_git, ["push", "--porcelain", url, f":{upload_ref}"])
			if cleanup.returncode != 0:
				_warn(f"temporary restore ref delete failed: {_first_line(cleanup.stderr)}")


def run_apply(output_dir: Path, repo_root: Path) -> int:
	state_path = output_dir / STATE_FILE
	try:
		state = json.loads(state_path.read_text(encoding="utf-8"))
		if not isinstance(state, dict) or state.get("action") not in ("trim", "restore"):
			raise ValueError("bad state")
	except (OSError, ValueError):
		state = _new_state(_read_mode(), _read_threshold())
		_finish(state, "error", "state_missing")
		_save_json(output_dir / APPLY_RESULT_FILE, {"outcome": "error", "reason": "state_missing"})
		return 0
	exit_code = 0
	try:
		if state["action"] == "trim":
			exit_code = _apply_trim(state, output_dir, repo_root)
		else:
			exit_code = _apply_restore(state, output_dir, repo_root)
	except Exception as exc:  # noqa: BLE001 - report one line, fail open
		_warn(f"apply failed: {type(exc).__name__}")
		state["outcome"] = "error"
		state["reason"] = str(exc) if isinstance(exc, TrimError) else "unexpected_error"
		exit_code = 0
	_emit(state)
	_save_json(output_dir / APPLY_RESULT_FILE, {"outcome": state["outcome"], "reason": state["reason"]})
	return exit_code


def main(argv: list[str] | None = None) -> int:
	parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
	parser.add_argument("command", choices=("prepare", "apply"))
	parser.add_argument("--output-dir", required=True)
	parser.add_argument("--repo-root", default=".")
	args = parser.parse_args(argv)
	output_dir = Path(args.output_dir).resolve()
	repo_root = Path(args.repo_root).resolve()
	if args.command == "prepare":
		return run_prepare(output_dir, repo_root)
	output_dir.mkdir(parents=True, exist_ok=True)
	return run_apply(output_dir, repo_root)


if __name__ == "__main__":
	sys.exit(main())
