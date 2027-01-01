#!/usr/bin/env python3
"""Copy review source into a disposable workspace and validate editor output.

The host checkout and this manifest never enter the container. No paths from
the container are trusted, including directory entries and file modes.
"""

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath

# Per-file read limit (tele-funtoken-msg-scoring keeps a 2.1 MB app.py and a
# 3.3 MB game page). With REVIEW_SNAPSHOT_SKIP_OVERSIZED=1, which only the
# review sandbox sets, snapshot leaves a larger tracked file out instead of
# failing; every other caller still fails closed (default 0).
MAX_FILE = 8 * 1024 * 1024
MAX_README_PROMPT_BYTES = 200000
# The README's "#### Variables" section is a long env-var reference table; it is
# left out of prompts and replaced by README_VARIABLES_POINTER (issue #6902).
README_VARIABLES_HEADING = b"#### Variables"
README_VARIABLES_POINTER = b"(The variable reference table under this heading is left out of this prompt. Read the \"#### Variables\" section of README.md in the repository for a variable's default and description.)"
# Whole-snapshot cap: a resource bound, not a trust boundary. It was 64 MiB
# until tele-funtoken-msg-scoring's reviewable files reached 63.9 MiB on
# 2026-12-22, when every pull request that added a few KB failed review with
# reason=size_limit. Keep it well above the largest consumer.
MAX_TOTAL = 256 * 1024 * 1024
MAX_FILES = 5000
# Directory and file entries enumerate_workspace() walks before it refuses
# with reason=entry_limit (issue #11779 named the former 10000 literal).
MAX_ENTRIES = 10000
EXCLUDED = {".git", ".ai", ".codex", ".opencode", ".serena", ".venv", ".review-venv", "venv", "node_modules", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".cache", ".tox", ".nox", "dist", "build", "coverage", ".next", ".turbo", ".codex-workflow-src", ".codex-workflow-src-main", "secrets", "credentials"}
ROOT_FILES = {"README.md", "agents.md", "AGENTS.md", "package.json", "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "pyproject.toml", "requirements.txt", "setup.cfg", "pytest.ini", "tox.ini", "go.mod", "Cargo.toml"}
SUFFIXES = {".py", ".sh", ".js", ".jsx", ".cjs", ".mjs", ".ts", ".tsx", ".cts", ".mts", ".go", ".rs", ".java", ".json", ".md", ".yml", ".yaml", ".toml", ".txt", ".css", ".html", ".sql", ".lock", ".cfg", ".ini", ".j2"}
# Issue #11336: ".j2" (Jinja templates such as workflow-templates/**/*.j2) is
# admitted through SUFFIXES. The key-material suffix rule must still apply to
# the name without ".j2", so "server.key.j2" or "cert.pem.j2" stays excluded.
_KEY_MATERIAL_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".keystore")
# One tuple for the plain-name suffix rule and the ".j2" rule, so they cannot drift.
_EXCLUDED_NAME_SUFFIXES = _KEY_MATERIAL_SUFFIXES + (".egg-info", ".dist-info")
# Well-known credential files with no excluded suffix: before ".j2" was admitted
# they had no admitted suffix, so a "<name>.j2" template of one stays excluded.
_CREDENTIAL_TEMPLATE_BASES = frozenset({".netrc", ".pgpass", ".npmrc", ".pypirc", ".htpasswd", "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519",
	"id_ecdsa_sk", "id_ed25519_sk",
	# OpenSSH host private keys (the ".pub" public halves are not matched).
	"ssh_host_key", "ssh_host_rsa_key", "ssh_host_dsa_key", "ssh_host_ecdsa_key", "ssh_host_ed25519_key"})


def _key_material_template_name(part):
	"""True for a ``.j2`` component whose name without ``.j2`` is key material, a dotenv file or a credential file."""
	lowered = part.lower()
	if not lowered.endswith(".j2"):
		return False
	base = lowered[:-len(".j2")]
	# "<name>.env" and "<name>.env.<x>" had no admitted suffix before ".j2"
	# either, so "app.env.j2" and "app.env.local.j2" stay out.
	return base.endswith(_EXCLUDED_NAME_SUFFIXES) or base.endswith(".env") or ".env." in base or base in _CREDENTIAL_TEMPLATE_BASES


_REJECTION_REASONS = frozenset({
	"unsafe_directory", "entry_limit", "size_limit", "unsafe_result_path",
	"symlink_in_path", "unsafe_file", "file_changed", "host_baseline_changed",
	"result_conflicts_host", "env_template_rejected",
})
_DIRECTORY_CATEGORIES = frozenset({
	"symlink", "invalid_name", "dot_github_subtree", "env_like", "sensitive_name",
	"key_material_suffix", "excluded_name_variant", "other",
})
_DIRECTORY_DEPTHS = frozenset({"1", "2", "3+"})


def _rejection(message, reason, category=None, depth=None):
	exc = ValueError(message)
	exc.review_reason = reason
	exc.review_category = category
	exc.review_depth = depth
	return exc


def _rejection_line(exc):
	line = f"::error::Review isolation snapshot or transfer rejected ({type(exc).__name__})"
	reason = getattr(exc, "review_reason", None)
	if not isinstance(reason, str) or reason not in _REJECTION_REASONS:
		return line
	line += f" reason={reason}"
	category = getattr(exc, "review_category", None)
	if isinstance(category, str) and category in _DIRECTORY_CATEGORIES:
		line += f" category={category}"
	depth = getattr(exc, "review_depth", None)
	if isinstance(depth, str) and depth in _DIRECTORY_DEPTHS:
		line += f" depth={depth}"
	return line
COMMAND_TWIN_DIR = "workflow-templates/.claude/commands"
# .claude/docs/<name>.md reference files are admitted like commands: only a
# name whose twin exists in the verified workflow-support checkout (#8321).
DOCS_TWIN_DIR = "workflow-templates/.claude/docs"
# Live copies the resolver may sync from their workflow-templates twin
# (issue #6595). check-paths refuses the live path, so only the runner writes
# it during conflict resolution, byte-identical to the resolved template.
# prepush_affected_tests.py: integration PR #8436 parked on a live/template
# conflict with identical index stages (run 42360075171).
PAIRED_LIVE_COPIES = {
	".claude/hooks/pr_merge_status_guard.py": "workflow-templates/.claude/hooks/pr_merge_status_guard.py",
	".claude/hooks/prepush_affected_tests.py": "workflow-templates/.claude/hooks/prepush_affected_tests.py",
	# The other live hooks with a byte-identical template twin (the parity test
	# enforces it), so a conflict on them cannot park a PR the same way.
	".claude/hooks/gh_api_write_guard.py": "workflow-templates/.claude/hooks/gh_api_write_guard.py",
	".claude/hooks/pr_watch_guard.py": "workflow-templates/.claude/hooks/pr_watch_guard.py",
	".claude/hooks/pr_size_guard.py": "workflow-templates/.claude/hooks/pr_size_guard.py",
	".claude/hooks/session-start.sh": "workflow-templates/.claude/hooks/session-start.sh",
}
_UNMERGED_MODE_RE = re.compile(r"[0-7]{6}")
_UNMERGED_SHA_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


def _unsafe_directory_category(name, *, is_symlink=False):
	if is_symlink:
		return "symlink"
	parts = PurePosixPath(name).parts
	if not parts or not re.fullmatch(r"[A-Za-z0-9._/-]+", name) or any(not part or part in (".", "..") for part in parts):
		return "invalid_name"
	lower_parts = tuple(part.lower() for part in parts)
	if any(part.startswith(".env") for part in lower_parts):
		return "env_like"
	if any("secret" in part or "credential" in part for part in lower_parts):
		return "sensitive_name"
	if any(part.endswith((".pem", ".key", ".p12", ".pfx", ".keystore")) for part in lower_parts):
		return "key_material_suffix"
	if any(part in EXCLUDED and original != part for original, part in zip(parts, lower_parts)):
		return "excluded_name_variant"
	if len(parts) > 1 and lower_parts[0] == ".github" and lower_parts[:2] not in ((".github", "workflows"), (".github", "actions")):
		return "dot_github_subtree"
	return "other"


class WorkspaceLimitExceeded(ValueError):
	"""A snapshot or workspace limit was crossed (issue #11779).

	``str(exc)`` stays the historical message, so main() maps it to the same
	``reason=`` token as before. The counts feed only the separate
	REVIEW_ISOLATION_LIMIT line; they never carry a path. The attributes are
	deliberately not named ``review_reason`` so _rejection_line() is unused.
	"""

	def __init__(self, message, limit_reason, limit_kind, files=None, total_bytes=None, entries=None):
		super().__init__(message)
		self.limit_reason = limit_reason
		self.limit_kind = limit_kind
		self.files = files
		self.total_bytes = total_bytes
		self.entries = entries


_LIMIT_DETAIL_ACTIONS = frozenset({"snapshot", "refresh"})
_LIMIT_DETAIL_REASONS = frozenset({"size_limit", "entry_limit"})
_LIMIT_DETAIL_KINDS = frozenset({"files", "bytes", "entries"})


def _limit_count(value):
	return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _limit_detail_line(exc, action):
	"""Return the REVIEW_ISOLATION_LIMIT line for a limit rejection, or None.

	Fixed tokens and integers only. The transfer action never gets one: its
	stderr is a reason file that three parsers match as one whole line.
	"""
	if not isinstance(exc, WorkspaceLimitExceeded) or action not in _LIMIT_DETAIL_ACTIONS:
		return None
	if exc.limit_reason not in _LIMIT_DETAIL_REASONS or exc.limit_kind not in _LIMIT_DETAIL_KINDS:
		return None
	line = f"REVIEW_ISOLATION_LIMIT action={action} reason={exc.limit_reason} limit={exc.limit_kind}"
	if exc.limit_reason == "entry_limit":
		if exc.limit_kind != "entries" or not _limit_count(exc.entries) or not _limit_count(MAX_ENTRIES):
			return None
		return line + f" entries={exc.entries}/{MAX_ENTRIES}"
	if exc.limit_kind not in ("files", "bytes"):
		return None
	if not all(_limit_count(value) for value in (exc.files, exc.total_bytes, MAX_FILES, MAX_TOTAL)):
		return None
	return line + f" files={exc.files}/{MAX_FILES} bytes={exc.total_bytes}/{MAX_TOTAL}"


def _directory_depth_bucket(name):
	depth = len(PurePosixPath(name).parts)
	return "3+" if depth >= 3 else str(max(depth, 1))


class UnsafeWorkspaceDirectory(ValueError):
	def __init__(self, rejected_dir, *, is_symlink=False):
		super().__init__("unsafe workspace directory")
		self.rejected_dir = rejected_dir
		self.category = _unsafe_directory_category(rejected_dir, is_symlink=is_symlink)
		self.depth = _directory_depth_bucket(rejected_dir)


def _log_safe_dir(name):
	if not re.fullmatch(r"[A-Za-z0-9._-][A-Za-z0-9._/-]{0,63}", name):
		return "redacted"
	parts = name.split("/")
	if any(not part or part in (".", "..") or "secret" in part.lower() or "credential" in part.lower() or part.lower().startswith(".env") or part.lower().endswith(_EXCLUDED_NAME_SUFFIXES) or _key_material_template_name(part) for part in parts):
		return "redacted"
	return name


def git_env(manifest):
	# The runner exports GIT_DIR/GIT_WORK_TREE and may set global hooks or
	# credential helpers. None may reach the synthetic repository.
	return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(manifest.parent),
		"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
		"GIT_TERMINAL_PROMPT": "0", "GIT_LFS_SKIP_SMUDGE": "1"}


# PR #9112 (issue #9111) needs .github/ai/chatgpt_pool.json, but every
# autofix run made no edits because allowed() admitted only claude_engine.json
# under .github/ai/. This one exact path is admitted behind an off switch:
# unset, empty or "true" (any case) keeps it on, "false" (any case) turns it
# off, and any other value also turns it off with a one-time warning. Every
# other .github/ai/ path stays rejected.
CHATGPT_POOL_CONFIG_PATH = ".github/ai/chatgpt_pool.json"
CHATGPT_POOL_CONFIG_FLAG = "REVIEW_SANDBOX_ADMIT_CHATGPT_POOL_CONFIG_ENABLED"
_chatgpt_pool_config_flag_warned = False


def chatgpt_pool_config_admitted():
	"""Return whether .github/ai/chatgpt_pool.json may enter the review sandbox.

	Read at call time (not import time). The raw value is never printed.
	"""
	global _chatgpt_pool_config_flag_warned
	value = os.environ.get(CHATGPT_POOL_CONFIG_FLAG)
	if value is None or value == "" or value.lower() == "true":
		return True
	if value.lower() == "false":
		return False
	if not _chatgpt_pool_config_flag_warned:
		_chatgpt_pool_config_flag_warned = True
		print(f"::warning::{CHATGPT_POOL_CONFIG_FLAG} has an unrecognised value; {CHATGPT_POOL_CONFIG_PATH} stays out of the review sandbox", file=sys.stderr)
	return False


# Phase 5 of the pipeline human-wait elimination plan (R3, issue #9920): a
# `.github/ai/<file>` path named exactly in the issue's trusted files_touched
# grant (files_touched_scope_guard.py build_automation_grant) may enter the
# review and heal sandboxes. The grant is frozen at snapshot in a sidecar next
# to the manifest, like the admitted command inventory, so transfer and
# refresh can never see a wider set. Switch: unset, empty or "true" (any
# case) keeps it on, "false" (any case) turns it off, and any other value
# also turns it off with a one-time warning. Off restores the old behaviour.
GITHUB_AI_GRANT_FLAG = "GITHUB_AI_PLAN_GRANT_WRITE_ENABLED"
_github_ai_grant_flag_warned = False


def github_ai_grant_enabled():
	"""Return whether plan-granted .github/ai/<file> paths may enter the sandbox.

	Read at call time (not import time). The raw value is never printed.
	"""
	global _github_ai_grant_flag_warned
	value = os.environ.get(GITHUB_AI_GRANT_FLAG)
	if value is None or value == "" or value.lower() == "true":
		return True
	if value.lower() == "false":
		return False
	if not _github_ai_grant_flag_warned:
		_github_ai_grant_flag_warned = True
		print(f"::warning::{GITHUB_AI_GRANT_FLAG} has an unrecognised value; plan-granted .github/ai/ paths stay out of the review sandbox", file=sys.stderr)
	return False


def granted_paths_path(manifest):
	return manifest.with_name(manifest.name + ".github_ai_grants.json")


def _valid_granted_entry(entry):
	"""A literal direct child of .github/ai/: no glob, traversal or control text."""
	if not isinstance(entry, str) or not entry.startswith(".github/ai/") or entry.endswith("/"):
		return False
	if any(char in entry for char in ("*", "?", "[", "\\", "\r", "\n", "\0")):
		return False
	parts = entry.split("/")
	return len(parts) == 3 and all(part and part not in (".", "..") for part in parts)


def _parse_granted_paths(path):
	"""Return (frozenset, status) where status is granted, none or rejected.

	Any invalid entry rejects the whole list (an empty grant).
	"""
	try:
		data, _ = read_regular(Path(path))
		entries = json.loads(data.decode("utf-8"))
	except FileNotFoundError:
		return frozenset(), "none"
	except (OSError, ValueError, UnicodeError):
		return frozenset(), "rejected"
	if not isinstance(entries, list) or not all(_valid_granted_entry(entry) for entry in entries):
		return frozenset(), "rejected"
	granted = frozenset(entries)
	return granted, ("granted" if granted else "none")


def load_granted_paths(path):
	"""Read a JSON list of literal .github/ai/<file> paths; invalid means empty."""
	return _parse_granted_paths(path)[0]


def frozen_granted_paths(manifest):
	"""The grant frozen at snapshot; empty when the switch is off or it is missing."""
	if not github_ai_grant_enabled():
		return frozenset()
	return load_granted_paths(granted_paths_path(manifest))


def allowed(name, host=None, commands=None, granted=frozenset(), env_templates=frozenset()):
	parts = PurePosixPath(name).parts
	if not parts or name.startswith("/") or ".." in parts or "\\" in name or "\n" in name or "\r" in name:
		return False
	if name == "tests/test_audit_plans_command.py":
		return False  # Its operator-facing command input is intentionally excluded.
	# Issue #11542: an exact tracked env template admitted (and frozen) at
	# snapshot; every other `.env*` path is still rejected below.
	if env_templates and name in env_templates:
		return True
	if any(part.lower() in EXCLUDED or part.lower().startswith(".env") or "secret" in part.lower() or "credential" in part.lower() or part.lower().endswith(_EXCLUDED_NAME_SUFFIXES) or _key_material_template_name(part) for part in parts):
		return False
	# This host-executed safety hook is never review-editor output.
	if name == ".claude/hooks/pr_merge_status_guard.py":
		return False
	# Issue #9920: an exact path from the issue's trusted plan grant.
	if granted and name in granted and len(parts) == 3 and parts[:2] == (".github", "ai"):
		return True
	# PR #9112 / issue #9111: exact-path admission behind the off switch above.
	if name == CHATGPT_POOL_CONFIG_PATH:
		return chatgpt_pool_config_admitted()
	if name in (".github/ai/claude_engine.json", ".claude/hooks/gh_api_write_guard.py", "scripts/claude_settings.json.tmpl"):
		return True
	# Command admission must use the inventory frozen by snapshot.
	if len(parts) == 3 and parts[:2] == (".claude", "commands") and parts[2].endswith(".md") and not parts[2].startswith("."):
		return commands is not None and name in commands
	# ``commands`` is the frozen admitted .claude/ inventory: command files and,
	# since #8321, twinned .claude/docs/<name>.md reference files. Nested,
	# dot-prefixed and untwinned docs paths fall through to the reject below.
	if len(parts) == 3 and parts[:2] == (".claude", "docs") and parts[2].endswith(".md") and not parts[2].startswith("."):
		return commands is not None and name in commands
	if parts[0].startswith(".") and (len(parts) < 3 or parts[:2] not in ((".github", "workflows"), (".github", "actions"))):
		return False
	return name in ROOT_FILES or PurePosixPath(name).suffix.lower() in SUFFIXES or parts[-1] == "Dockerfile"


# Issue #11542: committed env templates (.env.example, .env.sample,
# .env.template) the review editor may read and edit. The names, the content
# check and the CODEX_ENV_TEMPLATE_WRITE_ENABLED switch come from the trusted
# sibling codex_isolated_workspace.py (the one shared allow-list), loaded by
# explicit path because editor-reachable runs under `python3 -I` and the
# pre-push gates copy this helper alone. Without the sibling, or with the
# switch off, no template is admitted (today's blanket `.env*` hide).
ENV_TEMPLATE_LOG_PREFIX = "REVIEW_ISOLATION_ENV_TEMPLATE"
_env_template_helpers_loaded = []


def _shared_env_template_helpers():
	"""Return (names, verdict, enabled) from the trusted sibling, or None."""
	if _env_template_helpers_loaded:
		return _env_template_helpers_loaded[0]
	helpers = None
	previous_bytecode = sys.dont_write_bytecode
	try:
		import importlib.util

		sibling = Path(__file__).resolve().parent / "codex_isolated_workspace.py"
		if sibling.is_file() and not sibling.is_symlink():
			sys.dont_write_bytecode = True
			spec = importlib.util.spec_from_file_location("_review_shared_codex_isolated_workspace", sibling)
			module = importlib.util.module_from_spec(spec)
			spec.loader.exec_module(module)
			names = frozenset(module.ENV_TEMPLATE_NAMES)
			if names and all(isinstance(entry, str) and entry.startswith(".env.") for entry in names):
				helpers = (names, module.env_template_verdict, module.env_template_enabled)
	except Exception:  # noqa: BLE001 - any load failure keeps templates hidden
		helpers = None
	finally:
		sys.dont_write_bytecode = previous_bytecode
	if helpers is None:
		print(f"{ENV_TEMPLATE_LOG_PREFIX} outcome=disabled reason=helper_unavailable", file=sys.stderr)
	_env_template_helpers_loaded.append(helpers)
	return helpers


# Opt-in for snapshot admission (issue #11542). review_autofix.yml sets it only
# on the editor's `prepare` call; unset (the default) admits no template, so
# read-only `prepare-ephemeral` reviewer snapshots, the heal route and the
# pre-push gate's filtered copy keep hiding every `.env*` name.
ENV_TEMPLATE_SNAPSHOT_OPT_IN = "REVIEW_SNAPSHOT_ADMIT_ENV_TEMPLATES"


def env_template_snapshot_opt_in():
	"""True only when REVIEW_SNAPSHOT_ADMIT_ENV_TEMPLATES is `true` or `1` (default off)."""
	return os.environ.get(ENV_TEMPLATE_SNAPSHOT_OPT_IN, "").strip().lower() in ("true", "1")


def env_template_admission():
	"""(names, verdict) when env templates may be admitted, else None (fail closed)."""
	helpers = _shared_env_template_helpers()
	if helpers is None:
		return None
	names, verdict, enabled = helpers
	try:
		if not enabled():
			return None
	except Exception:  # noqa: BLE001
		return None
	return names, verdict


def _env_template_log_path(name, names):
	"""A template path for logs: charset-limited with a safe parent, else redacted."""
	if not isinstance(name, str) or not REPORTABLE_PATH_RE.fullmatch(name):
		return "redacted"
	pure = PurePosixPath(name)
	if pure.name not in names:
		return "redacted"
	parent = pure.parent.as_posix()
	if parent != "." and _log_safe_path(parent) == "redacted":
		return "redacted"
	return name


def _env_template_refusal(host, name, names, verdict):
	"""None when tracked template NAME on HOST may be admitted, else a fixed reason key."""
	parts = PurePosixPath(name).parts
	if not parts or name.startswith("/") or ".." in parts or "\\" in name or "\n" in name or "\r" in name or "\0" in name:
		return "unsafe_name"
	if parts[-1] not in names:
		return "not_template"
	# Any dot-prefixed parent (not only the first) keeps the template hidden.
	if len(parts) > 1 and (any(part.startswith(".") for part in parts[:-1]) or not allowed(PurePosixPath(*parts[:-1]).as_posix() + "/placeholder.py")):
		return "excluded_parent"
	try:
		path = checked_path(host, name)
		info = path.lstat()
	except FileNotFoundError:
		return "missing"
	except (OSError, ValueError):
		return "not_regular"
	if not stat.S_ISREG(info.st_mode) or info.st_mode & (stat.S_ISUID | stat.S_ISGID):
		return "not_regular"
	try:
		data, _ = read_regular(path)
	except (OSError, ValueError):
		return "unreadable"
	return verdict(data)


def admitted_env_templates(host, tracked):
	"""Tracked, clean env templates on HOST the editor may see and edit."""
	candidates = sorted(name for name in tracked if PurePosixPath(name).name.startswith(".env."))
	if not candidates:
		return frozenset()
	admission = env_template_admission()
	if admission is None:
		return frozenset()
	names, verdict = admission
	admitted = set()
	for name in candidates:
		if PurePosixPath(name).name not in names:
			continue
		reason = _env_template_refusal(host, name, names, verdict)
		if reason == "missing":
			continue  # An unstaged deletion: nothing to show.
		if reason is not None:
			print(f"{ENV_TEMPLATE_LOG_PREFIX} phase=snapshot outcome=hidden reason={reason} path={_env_template_log_path(name, names)}", file=sys.stderr)
			continue
		admitted.add(name)
	return frozenset(admitted)


def env_templates_path(manifest):
	return manifest.with_name(manifest.name + ".env_templates.json")


def frozen_env_templates(manifest):
	"""The env templates frozen at snapshot; empty when unavailable, off or invalid."""
	try:
		data, _ = read_regular(env_templates_path(manifest))
		entries = json.loads(data.decode("utf-8"))
	except (OSError, ValueError, UnicodeError):
		return frozenset()
	# The sibling helper is loaded only for a non-empty list, so a run that
	# admitted no template logs nothing new (its stderr reason token is parsed).
	if not isinstance(entries, list) or not entries:
		return frozenset()
	admission = env_template_admission()
	if admission is None:
		return frozenset()
	names = admission[0]
	if not all(isinstance(entry, str) and _env_template_entry_valid(entry, names) for entry in entries):
		return frozenset()
	return frozenset(entries)


def _env_template_entry_valid(name, names):
	parts = PurePosixPath(name).parts
	return bool(parts) and not name.startswith("/") and ".." not in parts and not any(char in name for char in ("\\", "\n", "\r", "\0")) and parts[-1] in names


def _git_tracked(host, name):
	"""True when HOST's git index lists NAME (`ls-files --cached`); False on any failure."""
	git = ["git", "-c", "core.fsmonitor=false"]
	# A per-PR workspace has no .git of its own: review_autofix.yml exports
	# GIT_DIR (the checkout's database) and GIT_WORK_TREE, which git_env()
	# drops, so name that database explicitly, as snapshot's --git-dir does.
	caller_git_dir = os.environ.get("GIT_DIR", "")
	if not (Path(host) / ".git").exists():
		if not (caller_git_dir and Path(caller_git_dir).is_dir()):
			# Fail closed: git would otherwise walk up to an enclosing repository.
			return False
		git += ["--git-dir", caller_git_dir, "--work-tree", str(host)]
	try:
		with tempfile.TemporaryDirectory(prefix="review-env-template-") as home:
			env = git_env(Path(home) / "manifest")
			out = subprocess.run(git + ["ls-files", "-z", "--cached", "--", f":(literal){name}"],
				cwd=host, env=env, check=True, capture_output=True, timeout=60).stdout
	except (OSError, subprocess.SubprocessError):
		return False
	return name.encode("utf-8") in out.split(b"\0")


def checked_path(root, name):
	path = root
	for part in PurePosixPath(name).parts:
		path = path / part
		if path.is_symlink():
			raise ValueError("symlink in workspace path")
	return path


def admitted_commands_path(manifest):
	return manifest.with_name(manifest.name + ".admitted_commands.json")


# Build-output directory names in EXCLUDED that a repository may still commit
# (a static site's dist/, for example). snapshot leaves them out of the
# sandbox copy; it records which committed ones it hid so the prompt can say
# so, and a judge does not read their absence as "missing from the branch"
# (tele-funtoken-msg-scoring #4770).
HIDDEN_BUILD_OUTPUT_DIRS = frozenset({"dist", "build", "coverage"})
MAX_HIDDEN_BUILD_NOTE_DIRS = 40
MAX_HIDDEN_BUILD_NOTE_KEY_LEN = 200


def hidden_build_dirs_path(manifest):
	return manifest.with_name(manifest.name + ".hidden_build_dirs.json")


def hidden_build_output_dirs(tracked):
	"""Map each committed build-output directory the snapshot hides to its file count.

	Names only: a directory is reported when its path is plain ASCII and no
	component above the build directory is itself hidden for another reason
	(a dot directory, node_modules, a secret-like name). File contents are never read.
	"""
	counts = {}
	for name in tracked:
		parts = PurePosixPath(name).parts
		if any(part in (".", "..") for part in parts):
			continue
		index = next((i for i, part in enumerate(parts[:-1]) if part.lower() in HIDDEN_BUILD_OUTPUT_DIRS), None)
		if index is None:
			continue
		prefix = parts[:index + 1]
		# allowed() admits .github/actions/** and .github/workflows/**, so a
		# committed action bundle (.github/actions/<name>/dist/) is reported too.
		admitted_dot = len(prefix) >= 3 and prefix[:2] in ((".github", "workflows"), (".github", "actions"))
		if any((part.startswith(".") and not (admitted_dot and position == 0)) or "secret" in part.lower() or "credential" in part.lower()
			or part.lower().endswith(_EXCLUDED_NAME_SUFFIXES)
			or (part.lower() in EXCLUDED and part.lower() not in HIDDEN_BUILD_OUTPUT_DIRS) for position, part in enumerate(prefix)):
			continue
		key = "/".join(prefix)
		# Only the directory path is printed, so only it must be plain ASCII and short.
		if len(key) > MAX_HIDDEN_BUILD_NOTE_KEY_LEN or not re.fullmatch(r"[A-Za-z0-9._/-]+", key):
			continue
		counts[key] = counts.get(key, 0) + 1
	return counts


def hidden_build_note(manifest):
	"""Return the prompt note for hidden committed build-output directories, or ""."""
	try:
		data = json.loads(hidden_build_dirs_path(manifest).read_text(encoding="utf-8"))
	except (OSError, ValueError, UnicodeError):
		return ""
	if not isinstance(data, dict):
		return ""
	entries = sorted((key, value) for key, value in data.items()
		if isinstance(key, str) and len(key) <= MAX_HIDDEN_BUILD_NOTE_KEY_LEN and re.fullmatch(r"[A-Za-z0-9._/-]+", key)
		and isinstance(value, int) and value > 0)
	if not entries:
		return ""
	lines = [
		"## Directories left out of this sandbox copy",
		"",
		("This sandbox's copy of the repository leaves out every `dist`, `build` and `coverage` directory, even committed ones. "
			"These directories are committed at this commit but are not visible to you here:"),
		"",
	]
	lines += [f"- `{key}/` ({value} committed file{'s' if value != 1 else ''})" for key, value in entries[:MAX_HIDDEN_BUILD_NOTE_DIRS]]
	if len(entries) > MAX_HIDDEN_BUILD_NOTE_DIRS:
		lines.append(f"- ...and {len(entries) - MAX_HIDDEN_BUILD_NOTE_DIRS} more")
	lines += [
		"",
		("Their absence from your copy is not evidence that they are missing from the branch. "
			"Do not report them as missing and do not create work to restore or rebuild them on that basis."),
	]
	return "\n".join(lines)


# allowed() also refuses every path with "secret" or "credential" in a
# component, which hides ordinary committed files (a contract test, a
# changelog fragment). The project judge read that absence as "missing from
# the branch" and filed a fix-up for merged work (coding-workflows #12741).
MAX_HIDDEN_NAMED_NOTE_FILES = 40


def hidden_named_files_path(manifest):
	return manifest.with_name(manifest.name + ".hidden_named_files.json")


def _reportable_hidden_named_file(name):
	"""True for a plain path that only its "secret"/"credential" name hides."""
	if not isinstance(name, str) or len(name) > MAX_HIDDEN_BUILD_NOTE_KEY_LEN or not re.fullmatch(r"[A-Za-z0-9._/-]+", name):
		return False
	parts = PurePosixPath(name).parts
	if not parts or name.startswith("/") or "." in parts or ".." in parts:
		return False
	if not any("secret" in part.lower() or "credential" in part.lower() for part in parts):
		return False
	admitted_dot = len(parts) >= 3 and parts[:2] in ((".github", "workflows"), (".github", "actions"))
	return not any((part.startswith(".") and not (admitted_dot and position == 0)) or part.lower() in EXCLUDED
		or part.lower().endswith(_EXCLUDED_NAME_SUFFIXES) or _key_material_template_name(part) for position, part in enumerate(parts))


def hidden_named_files(tracked):
	"""Sorted committed files the snapshot hides for a secret-like name.

	Paths only; file contents are never read.
	"""
	return sorted({name for name in tracked if _reportable_hidden_named_file(name)})


def hidden_named_files_note(manifest):
	"""Return the prompt note for files hidden for their name, or ""."""
	try:
		data = json.loads(hidden_named_files_path(manifest).read_text(encoding="utf-8"))
	except (OSError, ValueError, UnicodeError):
		return ""
	if not isinstance(data, list):
		return ""
	entries = hidden_named_files(data)
	if not entries:
		return ""
	lines = [
		"## Files left out of this sandbox copy because of their name",
		"",
		("This sandbox's copy of the repository leaves out every file whose path contains `secret` or `credential`, even ordinary committed files. "
			"These files are committed at this commit but are not visible to you here:"),
		"",
	]
	lines += [f"- `{name}`" for name in entries[:MAX_HIDDEN_NAMED_NOTE_FILES]]
	if len(entries) > MAX_HIDDEN_NAMED_NOTE_FILES:
		lines.append(f"- ...and {len(entries) - MAX_HIDDEN_NAMED_NOTE_FILES} more")
	lines += [
		"",
		("Their absence from your copy is not evidence that they are missing from the branch, and you cannot check their contents. "
			"Do not report them as missing and do not create work to restore them on that basis."),
	]
	return "\n".join(lines)


def synthetic_git_config_path(manifest):
	return manifest.with_name(manifest.name + ".git_config.sha256")


def template_command_inventory(host, *, twin_dir=COMMAND_TWIN_DIR, live_prefix=".claude/commands/"):
	try:
		directory = checked_path(host, twin_dir)
	except ValueError:
		return frozenset()
	if not directory.is_dir():
		return frozenset()
	commands = set()
	for entry in directory.iterdir():
		name = live_prefix + entry.name
		if entry.is_file() and not entry.is_symlink() and allowed(name, commands={name}):
			commands.add(name)
	return frozenset(commands)


def load_admitted_commands(manifest):
	try:
		inventory = json.loads(admitted_commands_path(manifest).read_text(encoding="utf-8"))
	except (OSError, ValueError, UnicodeError):
		raise ValueError("admitted command inventory missing") from None
	if not isinstance(inventory, list) or any(not isinstance(name, str) or not re.fullmatch(r"\.claude/(?:commands|docs)/[^/.][^/]*\.md", name) or not allowed(name, commands={name}) for name in inventory):
		raise ValueError("admitted command inventory missing")
	return frozenset(inventory)


def read_regular(path):
	info = path.lstat()
	if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE or info.st_mode & (stat.S_ISUID | stat.S_ISGID):
		raise ValueError("unsafe file type or size")
	fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
	with os.fdopen(fd, "rb") as handle:
		opened = os.fstat(handle.fileno())
		if (opened.st_dev, opened.st_ino, opened.st_size) != (info.st_dev, info.st_ino, info.st_size):
			raise ValueError("file changed during read")
		data = handle.read(MAX_FILE + 1)
	if len(data) != info.st_size:
		raise ValueError("file changed during read")
	return data, 0o755 if info.st_mode & 0o111 else 0o644


def readme_trimmed(host: Path) -> bytes:
	# README is PR-controlled; only read the fixed name through the no-follow reader.
	try:
		os.lstat(host / "README.md")
	except FileNotFoundError:
		return b""
	data, _ = read_regular(checked_path(host, "README.md"))
	if not data:
		return b""
	lines = []
	# awk prints each input record with a newline, including an unterminated last line.
	skipping_variables = False
	for line in data.split(b"\n")[: -1 if data.endswith(b"\n") else None]:
		if line.startswith(b"### 2. Create wrapper workflows"):
			break
		if skipping_variables:
			if not line.startswith(b"#"):
				continue
			skipping_variables = False
		lines.append(line + b"\n")
		if line == README_VARIABLES_HEADING:
			lines.append(README_VARIABLES_POINTER + b"\n")
			skipping_variables = True
	if sum(len(line) + len(b"UNTRUSTED_DATA: ") for line in lines) > MAX_README_PROMPT_BYTES:
		raise ValueError("README exceeds prompt budget")
	return b"".join(lines)


def fingerprint(path):
	data, mode = read_regular(path)
	return [hashlib.sha256(data).hexdigest(), mode]


def enumerate_workspace(root, host=None, commands=None, strict=False, granted=frozenset(), env_templates=frozenset()):
	count = 0
	total = 0
	entries = 0
	for directory, dirs, files in os.walk(root, followlinks=False):
		rel = Path(directory).relative_to(root)
		for child in dirs[:]:
			entries += 1
			if entries > MAX_ENTRIES:
				raise WorkspaceLimitExceeded("workspace entry limit exceeded", "entry_limit", "entries", entries=entries)
			name = (rel / child).as_posix()
			if child in EXCLUDED or child.endswith((".egg-info", ".dist-info")) or (rel == Path(".") and child.startswith(".") and child not in (".github", ".claude")):
				dirs.remove(child)
				continue
			if (Path(directory) / child).is_symlink():
				raise UnsafeWorkspaceDirectory(name, is_symlink=True)
			admitted_dir = name in (".claude/commands", ".claude/docs") and commands and any(entry.startswith(name + "/") for entry in commands)
			if name not in (".github", ".github/ai", ".claude", ".claude/hooks") and not admitted_dir and not allowed(name + "/placeholder.py"):
				raise UnsafeWorkspaceDirectory(name)
		for child in files:
			entries += 1
			if entries > MAX_ENTRIES:
				raise WorkspaceLimitExceeded("workspace entry limit exceeded", "entry_limit", "entries", entries=entries)
			name = (rel / child).as_posix()
			if not allowed(name, commands=commands, granted=granted, env_templates=env_templates):
				if strict and name.startswith((".github/ai/", ".claude/")):
					raise ValueError("out of heal scope")
				# Build products and cached dependencies are not editor output.
				if name in ROOT_FILES or rel == Path("."):
					raise ValueError("unsafe workspace result path")
				continue
			data, mode = read_regular(checked_path(root, name))
			count += 1
			total += len(data)
			if count > MAX_FILES or total > MAX_TOTAL:
				raise WorkspaceLimitExceeded("workspace size limit exceeded", "size_limit", "files" if count > MAX_FILES else "bytes",
					files=count, total_bytes=total)
			yield name, data, mode


def _review_editor_admitted_inventory(host):
	"""Return the .claude/commands and .claude/docs names the editor may write.

	Moved verbatim out of snapshot() (issue #10057) so editor-reachable uses
	the exact same admission rule.
	"""
	# The PR worktree can add twins before snapshot; only names present in the
	# verified workflow-support checkout may authorize a command for this run.
	trusted_checkout = os.environ.get("GITHUB_WORKSPACE")
	commands = frozenset()
	if trusted_checkout:
		commands = (template_command_inventory(Path(trusted_checkout) / ".codex-workflow-src") &
			template_command_inventory(host))
		docs_names = (template_command_inventory(Path(trusted_checkout) / ".codex-workflow-src", twin_dir=DOCS_TWIN_DIR, live_prefix=".claude/docs/") &
			template_command_inventory(host, twin_dir=DOCS_TWIN_DIR, live_prefix=".claude/docs/"))
		# A docs name is admitted only while its live copy already exists as a
		# regular file on the host, so the editor can edit an existing
		# reference file but never create a new one (#8321).
		commands |= frozenset(name for name in docs_names if (host / name).is_file() and not (host / name).is_symlink())
	return commands


def snapshot(host, workspace, manifest, host_git_dir=None, skip_oversized=False, granted=None):
	paths = set()
	env = git_env(manifest)
	# A per-PR workspace has no .git of its own: list it through the checkout's
	# Git database, exactly as the commit step sees it (issues #4580, #6055).
	git = ["git"]
	if host_git_dir is not None:
		if not host_git_dir.is_dir():
			raise ValueError("host git dir missing")
		git += ["--git-dir", str(host_git_dir), "--work-tree", str(host)]
	tracked = set()
	for is_tracked, cmd in ((True, git + ["ls-files", "-z"]), (False, git + ["ls-files", "--others", "--exclude-standard", "-z"])):
		listed = {p.decode("utf-8") for p in subprocess.check_output(cmd, cwd=host, env=env).split(b"\0") if p}
		if is_tracked:
			tracked = listed
		paths.update(listed)
	commands = _review_editor_admitted_inventory(host)
	baseline = {}
	total = 0
	oversized = 0
	# None (switch off) keeps the old behaviour and writes no grant sidecar.
	effective_granted = frozenset(granted) if granted is not None else frozenset()
	# Issue #11542: only tracked templates (`ls-files`, never --others), and
	# only for a snapshot that opts in (the review editor's `prepare`); the
	# read-only panel reviewers and every other caller keep the blanket hide.
	env_templates = set(admitted_env_templates(host, tracked)) if env_template_snapshot_opt_in() else set()
	# Read the admission pair once; None (switch off, no sibling) hides all.
	env_template_pair = env_template_admission() if env_templates else None
	if env_template_pair is None:
		env_templates = set()
	for name in sorted(paths):
		if not allowed(name, commands=commands, granted=effective_granted, env_templates=env_templates):
			continue
		if (host / name).is_symlink():
			continue  # Existing tracked symlinks are not in the editor snapshot.
		path = checked_path(host, name)
		if not path.exists():
			continue
		info = path.lstat()
		if skip_oversized and stat.S_ISREG(info.st_mode) and info.st_size > MAX_FILE:
			# Left out of the snapshot and the baseline: the editor cannot see
			# it, and transfer refuses a result that would recreate it
			# ("new result conflicts with host path").
			oversized += 1
			continue
		data, mode = read_regular(path)
		if name in env_templates:
			# Re-check the exact bytes copied in (the file may have changed
			# since admission); a refusal keeps it hidden.
			template_reason = env_template_pair[1](data)
			if template_reason is not None:
				env_templates.discard(name)
				print(f"{ENV_TEMPLATE_LOG_PREFIX} phase=snapshot outcome=hidden reason={template_reason} path=redacted", file=sys.stderr)
				continue
		total += len(data)
		if len(baseline) >= MAX_FILES or total > MAX_TOTAL:
			# Counts as of the file that crossed the limit (a lower bound for bytes).
			raise WorkspaceLimitExceeded("snapshot size limit exceeded", "size_limit", "files" if len(baseline) >= MAX_FILES else "bytes",
				files=len(baseline) + 1, total_bytes=total)
		target = checked_path(workspace, name)
		target.parent.mkdir(parents=True, exist_ok=True)
		with target.open("xb") as out:
			out.write(data)
		os.chmod(target, mode)
		baseline[name] = [hashlib.sha256(data).hexdigest(), mode]
	if oversized:
		# A count only: paths are PR-controlled and stay out of workflow logs.
		print(f"REVIEW_ISOLATION_SNAPSHOT oversized_skipped={oversized} max_file_bytes={MAX_FILE}", file=sys.stderr)
	admitted_commands_path(manifest).write_text(json.dumps(sorted(commands)), encoding="utf-8")
	env_templates_path(manifest).write_text(json.dumps(sorted(env_templates)), encoding="utf-8")
	if env_templates:
		# A count only here; each path was checked by admitted_env_templates.
		print(f"{ENV_TEMPLATE_LOG_PREFIX} phase=snapshot outcome=admitted paths={len(env_templates)}", file=sys.stderr)
	if granted is not None:
		granted_paths_path(manifest).write_text(json.dumps(sorted(effective_granted)), encoding="utf-8")
	# Count only tracked files still present in the worktree (an unstaged
	# deletion was not hidden by the snapshot, it was absent).
	present_tracked = {name for name in tracked if os.path.lexists(host / name)}
	hidden_dirs = hidden_build_output_dirs(present_tracked)
	hidden_build_dirs_path(manifest).write_text(json.dumps(hidden_dirs, sort_keys=True), encoding="utf-8")
	if hidden_dirs:
		# A count only: paths are PR-controlled and stay out of workflow logs.
		print(f"REVIEW_ISOLATION_SNAPSHOT hidden_build_dirs={len(hidden_dirs)}", file=sys.stderr)
	hidden_named = hidden_named_files(present_tracked)
	hidden_named_files_path(manifest).write_text(json.dumps(hidden_named), encoding="utf-8")
	if hidden_named:
		# A count only, for the same reason.
		print(f"REVIEW_ISOLATION_SNAPSHOT hidden_named_files={len(hidden_named)}", file=sys.stderr)
	manifest.write_text(json.dumps(baseline), encoding="utf-8")
	# A local, unauthenticated Git database supports editor diff commands.
	# It is synthetic, and is never copied back to the host.
	subprocess.run(["git", "init", "-q"], cwd=workspace, check=True, env=env)
	(workspace / ".git/info/exclude").write_text(".review-venv/\nnode_modules/\n.venv/\n__pycache__/\n*.egg-info/\n*.dist-info/\n.pytest_cache/\n", encoding="utf-8")
	subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "add", "--all"], cwd=workspace, check=True, env=env)
	subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", "-c", "user.name=isolated", "-c", "user.email=isolated@invalid", "commit", "--allow-empty", "-qm", "snapshot"], cwd=workspace, check=True, env=env)
	synthetic_git_config_path(manifest).write_text(hashlib.sha256((workspace / ".git/config").read_bytes()).hexdigest(), encoding="ascii")


def _check_destination_parents(host, name, deleted_names):
	parent = host
	for part in PurePosixPath(name).parts[:-1]:
		parent = parent / part
		try:
			info = parent.lstat()
		except FileNotFoundError:
			return
		except NotADirectoryError:
			raise _rejection("new result conflicts with host path", "result_conflicts_host") from None
		if stat.S_ISDIR(info.st_mode):
			continue
		if stat.S_ISREG(info.st_mode) and parent.relative_to(host).as_posix() in deleted_names:
			return
		raise _rejection("new result conflicts with host path", "result_conflicts_host")


def transfer(host, workspace, manifest, scope=None):
	commands = load_admitted_commands(manifest)
	baseline = json.loads(manifest.read_text(encoding="utf-8"))
	if scope is not None and hashlib.sha256(read_regular(workspace / ".git/config")[0]).hexdigest() != synthetic_git_config_path(manifest).read_text(encoding="ascii"):
		raise ValueError("out of heal scope")
	granted = frozen_granted_paths(manifest)
	env_templates = frozen_env_templates(manifest)
	results = {name: (data, mode) for name, data, mode in enumerate_workspace(workspace, None, commands, strict=scope is not None, granted=granted, env_templates=env_templates)}
	changes = []
	# Even an untouched result must not conceal a host-side update made since
	# the snapshot (including a write by another workflow process).
	for name, old in baseline.items():
		host_file = checked_path(host, name)
		if not host_file.exists() or fingerprint(host_file) != old:
			raise ValueError("host baseline changed")
	for name in sorted(set(baseline) | set(results)):
		old = baseline.get(name)
		new = results.get(name)
		if new is not None and old == [hashlib.sha256(new[0]).hexdigest(), new[1]]:
			continue
		if not allowed(name, None, commands, granted=granted, env_templates=env_templates):
			raise _rejection("unsafe result path", "unsafe_result_path")
		if scope is not None:
			from files_touched_scope_guard import entry_matches

			# Git attribute/module files at any depth can name filters or drivers
			# the credentialed host commit would honour; never transfer them.
			git_control = any(part.lower() in (".git", ".gitattributes", ".gitmodules") for part in name.split("/"))
			# A plan-granted .github/ai/<file> (#9920) skips only the
			# .github/ai/ denial; it must still match the heal scope.
			github_ai_denied = name.startswith(".github/ai/") and name not in granted
			if github_ai_denied or name.startswith(".claude/") or git_control or not any(entry_matches(entry, name) for entry in scope):
				raise ValueError("out of heal scope")
			if new is not None and old is not None and new[1] != old[1]:
				raise ValueError("out of heal scope")
		host_file = checked_path(host, name)
		if old is None and (host_file.exists() or host_file.is_symlink()):
			raise ValueError("new result conflicts with host path")
		changes.append((name, host_file, new))
	# Issue #11542: an edited env template must stay credential-free; checked
	# on the exact bytes to be written, before the first host write.
	for name, _host_file, new in changes:
		if new is not None and name in env_templates:
			admission = env_template_admission()
			template_reason = "helper_unavailable" if admission is None else admission[1](new[0])
			if template_reason is not None:
				shown_path = "redacted" if admission is None else _env_template_log_path(name, admission[0])
				# stderr: in the editor sandbox transfer stdout shares the
				# editor output file, so it would never reach the log. The
				# caller replays REVIEW_ISOLATION_ENV_TEMPLATE lines from the
				# stderr reason file to the job log before its one-line check.
				print(f"{ENV_TEMPLATE_LOG_PREFIX} phase=transfer outcome=rejected reason={template_reason} path={shown_path}", file=sys.stderr)
				raise _rejection("env template content not allowed", "env_template_rejected")
	deleted_names = {name for name, _, new in changes if new is None}
	for name, host_file, new in changes:
		if new is None:
			continue
		_check_destination_parents(host, name, deleted_names)
		try:
			info = host_file.lstat()
		except FileNotFoundError:
			pass
		except NotADirectoryError:
			# Only a baseline file scheduled for deletion may become a directory.
			if not any(name.startswith(deleted + "/") for deleted in deleted_names):
				raise _rejection("new result conflicts with host path", "result_conflicts_host") from None
		else:
			if not stat.S_ISREG(info.st_mode):
				raise _rejection("new result conflicts with host path", "result_conflicts_host")
	backups = {}
	for name, host_file, _ in changes:
		if name in baseline:
			backups[name] = read_regular(host_file)
			if [hashlib.sha256(backups[name][0]).hexdigest(), backups[name][1]] != baseline[name]:
				raise _rejection("host baseline changed", "host_baseline_changed")
	stage = Path(tempfile.mkdtemp(dir=host, prefix=".review-isolated-stage-"))
	journal = []
	try:
		# Stage every payload before touching a destination.
		for index, (_, _, new) in enumerate(changes):
			if new is not None:
				staged = stage / str(index)
				fd = os.open(staged, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
				with os.fdopen(fd, "wb") as out:
					out.write(new[0])
				os.chmod(staged, new[1])
		updated = baseline.copy()
		try:
			for index, (name, host_file, new) in enumerate(changes):
				if new is None:
					host_file.unlink()
					journal.append(("deleted", host_file, *backups[name]))
					updated.pop(name, None)
					continue
				missing = []
				parent = host_file.parent
				while parent != host and not parent.exists():
					missing.append(parent)
					parent = parent.parent
				for directory in reversed(missing):
					directory.mkdir()
					journal.append(("mkdir", directory))
				# Do not follow a parent that changed since prevalidation.
				_check_destination_parents(host, name, set())
				if name in backups:
					os.replace(stage / str(index), host_file)
					journal.append(("replaced", host_file, *backups[name]))
				else:
					os.link(stage / str(index), host_file, follow_symlinks=False)
					journal.append(("created", host_file))
				updated[name] = [hashlib.sha256(new[0]).hexdigest(), new[1]]
			# Cleanup is part of the transaction: a cleanup failure must not
			# report failure after publishing host edits and the manifest.
			shutil.rmtree(stage)
			# Publish the manifest atomically only after the entire host apply succeeds.
			fd, manifest_tmp = tempfile.mkstemp(dir=manifest.parent, prefix=".review-isolated-")
			try:
				with os.fdopen(fd, "w", encoding="utf-8") as out:
					json.dump(updated, out)
				os.replace(manifest_tmp, manifest)
			finally:
				if os.path.exists(manifest_tmp):
					os.unlink(manifest_tmp)
		except Exception:
			try:
				for entry in reversed(journal):
					kind, path, *original = entry
					if kind == "mkdir":
						path.rmdir()
					elif kind == "created":
						path.unlink()
					else:
						fd, restore_tmp = tempfile.mkstemp(dir=path.parent, prefix=".review-isolated-")
						try:
							with os.fdopen(fd, "wb") as out:
								out.write(original[0])
							os.chmod(restore_tmp, original[1])
							os.replace(restore_tmp, path)
						finally:
							if os.path.exists(restore_tmp):
								os.unlink(restore_tmp)
			except Exception:  # noqa: BLE001 - any rollback failure invalidates atomicity
				raise ValueError("transfer rollback failed") from None
			raise
	finally:
		if stage.exists():
			# Preserve the original apply/rollback failure if staging cleanup
			# also fails; the sandbox marker still prevents a commit.
			pending_error = sys.exc_info()[0]
			try:
				shutil.rmtree(stage)
			except OSError:
				if pending_error is None:
					raise


def refresh(host, workspace, manifest):
	"""Discard PR build-backend source writes before giving the writer access."""
	commands = load_admitted_commands(manifest)
	baseline = json.loads(manifest.read_text(encoding="utf-8"))
	granted = frozen_granted_paths(manifest)
	env_templates = frozen_env_templates(manifest)
	results = {name: (data, mode) for name, data, mode in enumerate_workspace(workspace, None, commands, granted=granted, env_templates=env_templates)}
	for name, old in baseline.items():
		host_file = checked_path(host, name)
		if not host_file.exists() or fingerprint(host_file) != old:
			raise _rejection("host baseline changed before editor", "host_baseline_changed")
	# Excluded command and docs writes are not in results, but must not
	# survive a retry.
	for admitted_dir_name in (".claude/commands", ".claude/docs"):
		command_dir = checked_path(workspace, admitted_dir_name)
		if command_dir.is_dir():
			for target in command_dir.iterdir():
				if (target.is_file() or target.is_symlink()) and not target.name.startswith(".") and admitted_dir_name + "/" + target.name not in commands:
					target.unlink()
	for name in sorted(set(baseline) | set(results)):
		target = checked_path(workspace, name)
		if name not in baseline:
			target.unlink()
		elif name not in results or fingerprint(target) != baseline[name]:
			data, mode = read_regular(checked_path(host, name))
			target.parent.mkdir(parents=True, exist_ok=True)
			if target.exists():
				target.unlink()
			with target.open("xb") as out:
				out.write(data)
			os.chmod(target, mode)


def seed(host, workspace, manifest, name, payload):
	"""Write trusted host content into the disposable source after snapshot.

	Used by the smoke-only canary pre-write: writing the host after the
	snapshot makes transfer refuse with host_baseline_changed (runs
	37669315093 / 37674139451). Seeding the source instead lets the normal
	validated transfer publish the file. The host and manifest are never
	written, and a host that drifted from the baseline is still refused.
	"""
	baseline = json.loads(manifest.read_text(encoding="utf-8"))
	if not allowed(name) or name not in baseline:
		raise _rejection("unsafe result path", "unsafe_result_path")
	try:
		host_file = checked_path(host, name)
		target = checked_path(workspace, name)
	except ValueError:
		raise _rejection("symlink in workspace path", "symlink_in_path") from None
	if not host_file.exists() or fingerprint(host_file) != baseline[name]:
		raise _rejection("host baseline changed", "host_baseline_changed")
	data, _ = read_regular(payload)
	if target.is_symlink() or (target.exists() and not stat.S_ISREG(target.lstat().st_mode)):
		raise _rejection("new result conflicts with host path", "result_conflicts_host")
	target.parent.mkdir(parents=True, exist_ok=True)
	if target.exists():
		target.unlink()
	with target.open("xb") as out:
		out.write(data)
	os.chmod(target, baseline[name][1])


def _log_safe_path(name):
	"""Return a rejected path only when it cannot inject log or workflow text."""
	if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9._-][A-Za-z0-9._/-]{0,127}", name):
		return "redacted"
	parts = name.split("/")
	if any(not part or part in (".", "..") or "secret" in part.lower() or "credential" in part.lower() or part.lower().startswith(".env") for part in parts):
		return "redacted"
	return name


def _path_rejection_reason(name):
	"""Name, as a fixed token, the allowed() rule that refused a path."""
	parts = PurePosixPath(name).parts
	if not parts or name.startswith("/") or ".." in parts or "\\" in name or "\n" in name or "\r" in name:
		return "unsafe_name"
	if name == "tests/test_audit_plans_command.py":
		return "operator_input"
	if any(part.lower() in EXCLUDED or part.lower().startswith(".env") or "secret" in part.lower() or "credential" in part.lower() or part.lower().endswith(_EXCLUDED_NAME_SUFFIXES) or _key_material_template_name(part) for part in parts):
		return "excluded_component"
	if name in PAIRED_LIVE_COPIES:
		return "live_safety_hook"
	if parts[0].startswith("."):
		return "dot_directory"
	return "unsupported_type"


# Names the conflict-path report may echo: plain relative paths only, so a
# rejected name can never carry a workflow command, markup or a newline.
REPORTABLE_PATH_RE = re.compile(r"[A-Za-z0-9_.][A-Za-z0-9._/-]{0,199}")


def check_paths(host, paths_file, report_file=None):
	"""Exit 1 when any conflicted path cannot enter the review sandbox.

	Without ``report_file`` the first rejected path stops the check (the
	original contract). With it, every path is checked and each rejection is
	written as one line: ``host_only<TAB><path>`` when ``allowed()`` refuses a
	plainly named path that sits on the host checkout as a regular file or is
	absent (the sandbox policy keeps it out, so only a human can resolve it),
	``unsafe<TAB><category><TAB><depth>`` with no name otherwise, where the
	category is a fixed token from ``UNSAFE_PATH_CATEGORIES`` (symlinks, odd
	names, special files, unreadable entries) and the depth a ``1|2|3+``
	bucket. Unsafe names are never echoed. Each rejection also prints one
	``REVIEW_RESOLVER_PATH_REJECTED reason=<token> path=<path|redacted>``
	line to stderr; an ``unsafe`` entry always prints ``path=redacted``.
	"""
	with paths_file.open(encoding="utf-8", newline="") as handle:
		path_lines = handle.read().split("\n")
	rejections = []
	for name in path_lines:
		if not name:
			continue
		reason = "unsafe_file"
		try:
			# A paired live hook is runner-written only, even one allowed()
			# admits for the editor (gh_api_write_guard.py): refuse it here.
			if name in PAIRED_LIVE_COPIES or not allowed(name):
				reason = _path_rejection_reason(name)
				raise LookupError("policy")
			checked_path(host, name)
		except LookupError:
			entry = _host_only_or_unsafe(host, name)
			if entry == "unsafe":
				category, depth = _unsafe_conflict_path_category(host, name)
				entry = f"unsafe\t{category}\t{depth}"
			rejections.append(entry)
		except (ValueError, OSError):
			category, depth = _unsafe_conflict_path_category(host, name)
			# Name the cause instead of the generic token (#7059); "other"
			# keeps the original unsafe_file.
			if category != "other":
				reason = category
			rejections.append(f"unsafe\t{category}\t{depth}")
		else:
			continue
		# Fixed reason token plus a charset-limited path (or "redacted"):
		# the name is PR-controlled and must never reach logs verbatim, and
		# an unsafe entry (symlink, odd name) never echoes its name.
		shown_path = "redacted" if rejections[-1].startswith("unsafe") else _log_safe_path(name)
		print(f"REVIEW_RESOLVER_PATH_REJECTED reason={reason} path={shown_path}", file=sys.stderr)
		if rejections and report_file is None:
			break
	if report_file is not None:
		report_file.write_text("".join(entry + "\n" for entry in rejections), encoding="utf-8")
	if rejections:
		print("unsupported path", file=sys.stderr)
		raise SystemExit(1)


def editor_reachable(host, paths_file, report_file):
	"""Report, per cited path, whether the sandboxed review editor may write it.

	Issue #10057. Read-only: the host is never written. Each input line is a
	repository-relative path. A plainly named path gets one report line,
	``reachable<TAB><path>`` or ``unreachable<TAB><reason><TAB><path>``; any
	other name is left out of the report, and the caller treats a missing
	line as reachable (it never marks a path it cannot decide). The decision
	is allowed() with the snapshot's frozen .claude/ inventory, the same rule
	that limits what transfer copies back. Only counts reach stderr.
	"""
	commands = _review_editor_admitted_inventory(host)
	with paths_file.open(encoding="utf-8", newline="") as handle:
		names = list(dict.fromkeys(name for name in handle.read().split("\n") if name))
	report = []
	unreachable = 0
	for name in names:
		parts = PurePosixPath(name).parts
		if not REPORTABLE_PATH_RE.fullmatch(name) or ".." in parts or "//" in name or name.startswith("/"):
			continue
		if allowed(name, commands=commands):
			report.append(f"reachable\t{name}")
			continue
		if parts and parts[-1].startswith(".env.") and _env_template_reachable(host, name):
			# Issue #11542: a tracked, clean env template the snapshot admits.
			report.append(f"reachable\t{name}")
			continue
		if len(parts) == 3 and parts[:2] in ((".claude", "commands"), (".claude", "docs")) and parts[2].endswith(".md") and not parts[2].startswith("."):
			reason = "not_admitted_command"
		else:
			reason = _path_rejection_reason(name)
		if reason == "unsupported_type" and not ((host / name).is_file() or (host / name).is_symlink()):
			# A FILE: value that is no file on the host (a directory, "N/A",
			# "PR-body") cannot be decided by this rule: leave it out so the
			# caller keeps the finding reachable.
			continue
		unreachable += 1
		report.append(f"unreachable\t{reason}\t{name}")
	report_file.write_text("".join(line + "\n" for line in report), encoding="utf-8")
	print(f"REVIEW_EDITOR_REACHABLE checked={len(report)} unreachable={unreachable}", file=sys.stderr)


def _env_template_reachable(host, name):
	"""True when snapshot would admit NAME as an env template (#11542); False on any doubt."""
	admission = env_template_admission()
	if admission is None:
		return False
	names, verdict = admission
	if PurePosixPath(name).name not in names or not _git_tracked(host, name):
		return False
	reason = _env_template_refusal(host, name, names, verdict)
	if reason is not None:
		print(f"{ENV_TEMPLATE_LOG_PREFIX} phase=reachable outcome=hidden reason={reason} path={_env_template_log_path(name, names)}", file=sys.stderr)
		return False
	return True


# Fixed, path-free causes of an ``unsafe`` conflict-path rejection (#7059).
# The resolver re-validates every token against this closed set before it
# prints one, so the report cannot carry other text into the workflow log.
UNSAFE_PATH_CATEGORIES = frozenset({"symlink", "symlink_in_path", "special_file", "unsafe_name", "unreadable", "other"})


def _unsafe_conflict_path_category(host, name):
	"""Return (category, depth bucket) for an unsafe conflicted path.

	Diagnostics only: computed after the rejection, never used to admit a path.
	"""
	depth = _directory_depth_bucket(name) if name else "1"
	parts = PurePosixPath(name).parts if name else ()
	# Never walk the host for a name that could leave the checkout.
	if not parts or name.startswith("/") or ".." in parts or "\x00" in name:
		return "unsafe_name", depth
	odd_name = not REPORTABLE_PATH_RE.fullmatch(name) or "//" in name or _path_rejection_reason(name) == "unsafe_name"
	# Filesystem shape first, so a symlink with an odd name still reads as a symlink.
	try:
		path = host
		for index, part in enumerate(parts):
			path = path / part
			if path.is_symlink():
				return ("symlink" if index == len(parts) - 1 else "symlink_in_path"), depth
		if path.exists() and not path.is_file():
			return "special_file", depth
	except (OSError, ValueError):
		return ("unsafe_name" if odd_name else "unreadable"), depth
	return ("unsafe_name" if odd_name else "other"), depth


def _host_only_or_unsafe(host, name):
	if not REPORTABLE_PATH_RE.fullmatch(name) or ".." in PurePosixPath(name).parts or "//" in name:
		return "unsafe"
	try:
		target = checked_path(host, name)
		if target.exists() and not target.is_file():
			return "unsafe"
	except (ValueError, OSError):
		return "unsafe"
	return "host_only\t" + name


def _read_conflicted_paths(paths_file):
	with paths_file.open(encoding="utf-8", newline="") as handle:
		names = [name for name in handle.read().split("\n") if name]
	return list(dict.fromkeys(names))


def _parse_unmerged_index(unmerged_file):
	"""Parse `git ls-files -u -z` output into {path: {stage: (mode, sha)}}."""
	data = unmerged_file.read_bytes()
	entries = {}
	if not data:
		return entries
	if not data.endswith(b"\0"):
		raise ValueError("malformed unmerged record")
	for record in data[:-1].split(b"\0"):
		meta, sep, raw_name = record.partition(b"\t")
		fields = meta.split(b" ")
		if not sep or not raw_name or len(fields) != 3:
			raise ValueError("malformed unmerged record")
		mode, sha, stage = (field.decode("ascii") for field in fields)
		if not _UNMERGED_MODE_RE.fullmatch(mode) or not _UNMERGED_SHA_RE.fullmatch(sha) or stage not in ("1", "2", "3"):
			raise ValueError("malformed unmerged record")
		stages = entries.setdefault(raw_name.decode("utf-8"), {})
		if stage in stages:
			raise ValueError("malformed unmerged record")
		stages[stage] = (mode, sha)
	return entries


def paired_live_copies(host, paths_file, unmerged_file, pairs_out, model_paths_out):
	"""Split conflicted paths into runner-synced live copies and model paths.

	A live copy is paired only when it and its template conflict with exactly
	the same base/ours/theirs index entries, so the resolved template is the
	resolved live file. Any other shape stays in the model paths, where
	check-paths still refuses the live hook (fail closed).
	"""
	conflicted = _read_conflicted_paths(paths_file)
	unmerged = _parse_unmerged_index(unmerged_file)
	conflicted_set = set(conflicted)
	pairs = []
	for live, template in sorted(PAIRED_LIVE_COPIES.items()):
		if live not in conflicted_set or template not in conflicted_set:
			continue
		live_stages = unmerged.get(live)
		template_stages = unmerged.get(template)
		if not live_stages or live_stages != template_stages or "2" not in live_stages or "3" not in live_stages:
			continue
		if not allowed(template):
			continue
		try:
			checked_path(host, live)
			checked_path(host, template)
		except (ValueError, OSError):
			continue
		pairs.append((live, template))
	paired_live = {live for live, _ in pairs}
	pairs_out.write_text("".join(f"{live}\t{template}\n" for live, template in pairs), encoding="utf-8")
	model_paths_out.write_text("".join(f"{name}\n" for name in conflicted if name not in paired_live), encoding="utf-8")


def _has_conflict_markers(data):
	return any(line.startswith((b"<<<<<<< ", b">>>>>>> ")) for line in data.split(b"\n"))


def mirror_live_copies(host, pairs_file):
	"""Copy each resolved template byte-for-byte over its live copy."""
	pairs = []
	for line in pairs_file.read_text(encoding="utf-8").split("\n"):
		if not line:
			continue
		live, sep, template = line.partition("\t")
		# Never trust the file for the mapping itself: only known pairs.
		if not sep or PAIRED_LIVE_COPIES.get(live) != template:
			raise ValueError("unknown paired live copy")
		data, mode = read_regular(checked_path(host, template))
		if _has_conflict_markers(data):
			raise ValueError("template still has conflict markers")
		live_path = checked_path(host, live)
		if not stat.S_ISREG(live_path.lstat().st_mode):
			raise ValueError("live copy is not a regular file")
		pairs.append((live, live_path, data, mode))
	for live, live_path, data, mode in pairs:
		fd, tmp_name = tempfile.mkstemp(dir=live_path.parent, prefix=".review-live-copy-")
		try:
			with os.fdopen(fd, "wb") as out:
				out.write(data)
			os.chmod(tmp_name, mode)
			# Do not follow a path that changed since validation.
			if not stat.S_ISREG(checked_path(host, live).lstat().st_mode):
				raise ValueError("live copy is not a regular file")
			os.replace(tmp_name, live_path)
		finally:
			if os.path.exists(tmp_name):
				os.unlink(tmp_name)


def main():
	if sys.argv[1:2] == ["readme-trimmed"]:
		if len(sys.argv) != 3:
			raise SystemExit(2)
		try:
			readme_data = readme_trimmed(Path(sys.argv[2]))
		except ValueError as exc:
			reason = {
				"symlink in workspace path": "symlink_path",
				"unsafe file type or size": "unsafe_file",
				"file changed during read": "file_changed",
				"README exceeds prompt budget": "prompt_size",
			}.get(str(exc), "unknown")
			print(f"REVIEW_STATIC_CONTEXT_README outcome=rejected reason={reason}", file=sys.stderr)
			raise SystemExit(3) from None
		except Exception:
			print("::error::Review static README read failed", file=sys.stderr)
			raise SystemExit(1) from None
		try:
			sys.stdout.buffer.write(readme_data)
		except Exception:
			print("::error::Review static README output failed", file=sys.stderr)
			raise SystemExit(1) from None
		return
	if sys.argv[1:2] == ["paired-live-copies"]:
		if len(sys.argv) != 7:
			raise SystemExit(2)
		try:
			paired_live_copies(*map(Path, sys.argv[2:7]))
		except Exception:  # noqa: BLE001 - any failure must fail closed without detail
			print("paired live copy check failed", file=sys.stderr)
			raise SystemExit(1) from None
		return
	if sys.argv[1:2] == ["mirror-live-copies"]:
		if len(sys.argv) != 4:
			raise SystemExit(2)
		try:
			mirror_live_copies(Path(sys.argv[2]), Path(sys.argv[3]))
		except Exception:  # noqa: BLE001 - never print file content or paths
			print("paired live copy mirror failed", file=sys.stderr)
			raise SystemExit(1) from None
		return
	if sys.argv[1:2] == ["hidden-note"]:
		if len(sys.argv) != 3:
			raise SystemExit(2)
		# Each note fails open on its own, so one cannot drop the other.
		note_parts = []
		for note_builder in (hidden_build_note, hidden_named_files_note):
			try:
				note_parts.append(note_builder(Path(sys.argv[2])))
			except Exception:  # noqa: BLE001 - the note is advisory; never fail the run
				pass
		note = "\n\n".join(part for part in note_parts if part)
		if note:
			print(note)
		return
	# Issue #10057: read-only reachability report for cited review paths.
	if sys.argv[1:2] == ["editor-reachable"]:
		if len(sys.argv) != 5:
			raise SystemExit(2)
		try:
			editor_reachable(Path(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4]))
		except Exception:  # noqa: BLE001 - caller fails open (treats paths as reachable)
			print("editor reachability check failed", file=sys.stderr)
			raise SystemExit(1) from None
		return
	# check-paths takes an optional fourth argument: the rejection report.
	if sys.argv[1:2] == ["check-paths"] and len(sys.argv) in (4, 5):
		try:
			check_paths(Path(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4]) if len(sys.argv) == 5 else None)
		except (OSError, UnicodeError):
			print("unsupported path", file=sys.stderr)
			raise SystemExit(1) from None
		return
	# snapshot alone takes an optional trailing "--granted-paths-file <path>"
	# pair (#9920); strip it first so every older invocation shape still parses.
	granted_paths_file = None
	if sys.argv[1:2] == ["snapshot"] and len(sys.argv) >= 7 and sys.argv[-2] == "--granted-paths-file":
		granted_paths_file = sys.argv[-1]
		sys.argv = sys.argv[:-2]
	if sys.argv[1:2] == ["seed"]:
		if len(sys.argv) != 7:
			raise SystemExit(2)
	else:
		# snapshot alone takes an optional fifth argument: the host Git dir.
		# transfer alone takes an optional "--scope-file <path>" pair.
		if sys.argv[1:2] not in (["snapshot"], ["refresh"], ["transfer"]) or not (len(sys.argv) == 5 or (len(sys.argv) == 6 and sys.argv[1] == "snapshot") or (len(sys.argv) == 7 and sys.argv[1] == "transfer" and sys.argv[5] == "--scope-file")):
			raise SystemExit(2)
	host, workspace, manifest = map(Path, sys.argv[2:5])
	try:
		if sys.argv[1] == "seed":
			seed(host, workspace, manifest, sys.argv[5], Path(sys.argv[6]))
		elif sys.argv[1] == "snapshot":
			# PR #9112 / issue #9111: read the switch once here, because snapshot
			# stderr reaches the Actions log while transfer stderr is redirected
			# to a reason file, so a mistyped value still logs its warning.
			chatgpt_pool_config_admitted()
			snapshot_granted = None
			if github_ai_grant_enabled():
				snapshot_granted = frozenset()
				if granted_paths_file is not None:
					snapshot_granted, grant_outcome = _parse_granted_paths(granted_paths_file)
					# A count only: no paths reach the workflow log here.
					print(f"REVIEW_GITHUB_AI_GRANT phase=snapshot outcome={grant_outcome} paths={len(snapshot_granted)}", file=sys.stderr)
			elif granted_paths_file is not None:
				print("REVIEW_GITHUB_AI_GRANT phase=snapshot outcome=none reason=switch_off paths=0", file=sys.stderr)
			snapshot(host, workspace, manifest, Path(sys.argv[5]) if len(sys.argv) == 6 else None,
				skip_oversized=os.environ.get("REVIEW_SNAPSHOT_SKIP_OVERSIZED", "0") == "1", granted=snapshot_granted)
		elif sys.argv[1] == "refresh":
			refresh(host, workspace, manifest)
		else:
			scope = None
			if len(sys.argv) == 7:
				scope = Path(sys.argv[6]).read_text(encoding="utf-8").splitlines()
				# Besides the marker's two globs, the issue's own agents.md
				# fragment glob that implement_heal_preflight.sh adds (#8064).
				if not scope or any(not entry or entry not in ("tests/**", "changelog.d/*.md") and not re.fullmatch(r"[A-Za-z0-9_./-]+", entry) and not re.fullmatch(r"agents\.d/[1-9][0-9]{0,9}-\*\.md", entry) for entry in scope):
					raise ValueError("out of heal scope")
			transfer(host, workspace, manifest, scope)
	except (OSError, ValueError, UnicodeError, subprocess.CalledProcessError) as exc:
		if isinstance(exc, UnsafeWorkspaceDirectory):
			category = exc.category if exc.category in _DIRECTORY_CATEGORIES else "other"
			depth = exc.depth if exc.depth in _DIRECTORY_DEPTHS else "3+"
			print(f"::error::Review isolation snapshot or transfer rejected (ValueError) reason=unsafe_directory category={category} depth={depth}", file=sys.stderr)
		elif getattr(exc, "review_reason", None) in _REJECTION_REASONS:
			print(_rejection_line(exc), file=sys.stderr)
		else:
			# Only fixed, path-free transfer reasons may cross into workflow logs.
			reason_code = {
				"admitted command inventory missing": "admitted_inventory_missing",
				"symlink in workspace path": "symlink_path",
				"unsafe file type or size": "unsafe_file",
				"file changed during read": "file_changed",
				"workspace entry limit exceeded": "entry_limit",
				"unsafe workspace directory": "unsafe_directory",
				"unsafe workspace result path": "unsafe_result_path",
				"workspace size limit exceeded": "size_limit",
				"host baseline changed": "host_baseline_changed",
				"new result conflicts with host path": "result_conflicts_host",
				"transfer rollback failed": "transfer_rollback_failed",
				"unsafe result path": "unsafe_result_path",
				"out of heal scope": "out_of_heal_scope",
			}.get(str(exc), "unknown") if sys.argv[1] == "transfer" and isinstance(exc, ValueError) else {
				"snapshot size limit exceeded": "size_limit",
				"unsafe file type or size": "unsafe_file",
				"file changed during read": "file_changed",
			}.get(str(exc), "unknown") if sys.argv[1] == "snapshot" else "unknown"
			# A WorkspaceLimitExceeded still reads as ValueError, byte for byte.
			error_type_name = "ValueError" if isinstance(exc, WorkspaceLimitExceeded) else type(exc).__name__
			print(f"::error::Review isolation snapshot or transfer rejected ({error_type_name}) reason={reason_code}", file=sys.stderr)
		# Issue #11779: name the limit and the counts (never a path) on a
		# separate line, for snapshot and refresh only.
		limit_line = _limit_detail_line(exc, sys.argv[1])
		if limit_line is not None:
			print(limit_line, file=sys.stderr)
		raise SystemExit(1) from None


if __name__ == "__main__":
	main()
