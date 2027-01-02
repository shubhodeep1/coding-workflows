#!/usr/bin/env python3
"""Host-side file handling for scripts/codex_isolated_exec.sh.

The isolated Codex container never sees the host checkout, its .git directory
(which holds the GH_PAT remote URL and checkout extraheader), HOME, the runner
file-command files, or any credential. This module builds the disposable copy
the container works on and, in workspace mode, carries the agent's file
changes back to the host.

Subcommands:

  snapshot-readonly HOST DEST
      Copy every tracked regular file of HOST into DEST (CLAUDE.md answer
      Q11 A): all top-level directories, symlinks and secret-looking paths
      skipped, files over MAX_READONLY_FILE skipped and logged, totals capped
      at MAX_READONLY_FILES / MAX_READONLY_TOTAL (exceeding fails closed).
      Falls back to walking HOST when it is not a git work tree.

  export-oversized HOST SCOPE_FILE DEST MAX_FILE_BYTES MAX_TOTAL_BYTES [SCOPE_MODE [CHUNK_FORMAT]]
      Export scoped files omitted by snapshot-readonly as bounded chunks,
      using its same credential and hidden-path filters. Filtered files are
      never exported; scoped filtered files are listed in the manifest's
      `filtered_scoped` (reason `credential_filter` or `hidden`) so the audit
      reports them as not inspected. The default explicit mode lists unscoped
      oversized files for coverage; all mode exports every eligible oversized
      tracked file. CHUNK_FORMAT `raw` (default) writes the file bytes as is;
      `numbered` (issue #12910, CS investigations only) writes every chunk
      line as `<original line number><TAB><text>` and records
      `chunk_format: line_numbered.v1` plus per-file `line_numbered` in the
      manifest. A file whose numbered chunks would not fit MAX_TOTAL_BYTES or
      the include budget (less a 1 MiB manifest reserve) is exported raw
      (`line_numbered: false`), never dropped.

  snapshot-workspace HOST DEST MANIFEST
      Copy HOST except credential-looking paths and `.git` into DEST, keeping
      allowed symlinks as symlinks (never dereferenced), and record the copy in
      MANIFEST. Paths listed in MANIFEST's `prep_roots` (dependency
      directories created by the credential-free dependency phase) are kept
      in DEST and never copied from or back to HOST.

  prep-finalize HOST DEST MANIFEST
      After the dependency phase: record every top-level path it created as
      a prep root and restore every snapshotted path from HOST, so build
      backends cannot change the files the agent starts from.

  stage-deps WORK STAGE
       Stage allowlisted Node manifests and filtered Python requirement lists
       from the credential-filtered WORK copy. Only STAGE (not WORK) is
       mounted in the network-isolated dependency container, alongside the
       allowlisted registry proxy. Besides the root manifests, up to
       MAX_NESTED_NODE_PROJECTS subdirectory Node projects (a package.json
       plus a lockfile, at most MAX_NESTED_NODE_DEPTH levels down, outside
       hidden directories and node_modules) are staged one per
       `.codex-deps/nested/<n>/` and listed in `.codex-deps/nested.json`
       (tele-funtoken-msg-scoring#4770: the Worker in
       cloudflare/funtoken-competition-worker/ got no dependencies).

  handoff-nested-deps STAGE WORK LIST
      After the dependency phase: move each `.codex-deps/nested/<n>/node_modules`
      the install produced into WORK at the project path LIST names (LIST is
      a copy of `nested.json` taken before the install container ran). A path
      that is not a safe directory with a package.json, or that already has
      node_modules, is skipped. prep-finalize then records each moved
      directory as a prep root, so it is never copied back to the host.

  transfer HOST DEST MANIFEST
      Apply the agent's changes in DEST to HOST (answer Q5 A): changed or new
      regular files are written atomically with mode 0644/0755, removed files
      and symlinks are unlinked. A new or changed symlink, a special file, or
      any host path that no longer matches the manifest rejects the whole
      transfer before the first host write.

  seed-git HOST DEST [BASE_REF]
      Best effort: create a credential-free git repository in DEST whose
      HEAD contains only allowed blobs from HOST's HEAD tree. Filtered
      paths and their objects are not available through git show.
      With BASE_REF (a ref or commit in HOST, normally the default branch
      fetched by the caller), the same filter builds a second commit from
      it: branch `isolated-base`, and the parent of HEAD. The agent can then
      read the default branch's files offline (`git show isolated-base:PATH`,
      `git diff isolated-base`) without any remote (fun-token-multi-chain#639).
      An unresolvable BASE_REF is logged and left out.

  copy-include SRC TARGET
      Copy a trusted runtime file or directory SRC (regular files only, no
      symlinks, no .git) to TARGET; the helper mounts it read-only at SRC's
      absolute path, or places it inside a read-only workdir snapshot.

  lockfile-regen-plan WORK MANIFEST OUT [HOST]
      After an agent turn on a root prepared with --deps (issue #10862): list
      every Node project whose package.json differs from MANIFEST, with its
      existing lockfile (package-lock.json, yarn.lock or pnpm-lock.yaml) and
      a skip reason (no_lockfile, manifest_invalid, path_unsupported,
      workspaces, file_dependency, yarn_berry_unsupported) into OUT, and
      print the lockfile path of every listed project that has one (skipped
      ones too, so a granted one is reported failed) for the host's grant
      check. A changed workspace member without its own lockfile is listed
      with its workspace root's lockfile and skip workspaces. With HOST (the
      run's snapshot source), a skipped project whose
      dependency fields and pnpm-workspace.yaml are unchanged is marked
      deps_unchanged.

  lockfile-regen-stage WORK PLAN GRANTED STAGE
      Stage only package.json, the lockfile and a mode file of every project
      GRANTED marks `granted` (at most 7; the rest skip as project_limit)
      under `STAGE/.codex-lock/<n>/` (a full-file Markdown fence around
      package.json is stripped, as the syntax check does). Of an npm
      project's in-project `file:` folders (issue #12515) only each
      folder's package.json is staged, at the same relative path; never
      .npmrc, .yarnrc*, source or any other file. PLAN is updated in place.

  lockfile-regen-handoff STAGE WORK PLAN MANIFEST CONTAINER [GRANTED]
      Validate each regenerated lockfile (npm: every resolved entry has an
      integrity hash, except the link and folder entries of the project's
      staged `file:` folders; a failed frozen install is refresh_failed),
      replace the existing WORK lockfile, move the refreshed
      node_modules in as a prep root (never copied back to the host), point
      its `file:` folder links at the folders of the WORK copy and move a
      staged folder's own node_modules in as a prep root too, list
      the exact lockfiles written back in lockfile-regen-handed-back.txt and
      the exact project path of every failed line in
      lockfile-regen-failed-projects.txt next to PLAN (both appended to; the
      reader empties them), and print one `CODEX_ISOLATION lockfile_regen project=...
      outcome=... reason=... refresh=...[ code=...]` line per project on
      stdout. A granted project the plan skipped is reported failed, unless
      its manifest is invalid (left to syntax repair) or its dependency
      fields are unchanged. An ungranted project (no_grant, not_in_grant)
      whose dependency fields changed is reported failed with an extra
      ` lock=<lockfile>` field (issue #12220); a dependency-neutral change
      stays skipped. After stage_failed, GRANTED supplies the grant
      verdicts the stage could not record.

Hidden paths: CODEX_ISOLATED_HIDE (comma-separated top-level file names,
for example `CLAUDE.md` when the Claude engine's hide_claude_md is on) are
treated like credential paths by every subcommand: never copied into the
container, absent from the synthetic git tree, and never written back, so the
host file is never moved or replaced.

Project dotfiles (issue #10863): `.npmrc` is a credential path, but a
committed project `.npmrc` normally holds only resolver settings. When
CODEX_PROJECT_DOTFILE_WRITE_ENABLED (default `true`; any other non-empty value
turns this off) is on and CODEX_ISOLATED_DOTFILE_SCOPE_FILE (default empty: no
exception) names a file listing the run's `files_touched` scope, every exact
`.npmrc` path in that list (no globs, every parent directory allowed) is
handled by snapshot-workspace and transfer only: it enters the copy when each
non-comment line passes a deny-by-default allowlist (npmrc_verdict), and a
changed or new copy is written back only when it passes the same check on the
host, before the first host write. A failure logs
`CODEX_ISOLATION dotfile_rejected path=<p> reason=<key>` and rejects the whole
transfer. Read-only snapshots, seed-git, export-oversized, stage-deps and
copy-include never expose `.npmrc`.

Env templates (issue #11542): a file named exactly `.env.example`,
`.env.sample` or `.env.template` (ENV_TEMPLATE_NAMES, the one shared
allow-list) whose parent directories readonly_allowed admits enters the
snapshot-workspace copy when HOST's git index tracks it (`ls-files --cached`),
it is a regular file of at most ENV_TEMPLATE_MAX_BYTES, and its copied bytes
match no ENV_TEMPLATE_CREDENTIAL_RE shape; otherwise it stays hidden and
`CODEX_ISOLATION env_template_hidden path=<p> reason=<key>` is logged. A
transfer writes a template back only when its exact path is in the scope file
above and its staged bytes pass the same check before the first host write;
any other change logs `env_template_rejected path=<p> reason=<key>` and
rejects the whole transfer (a scoped path the git index does not track is
refused as `untracked`). Templates are admitted only when
CODEX_ISOLATED_DOTFILE_SCOPE_FILE is set; without it every caller keeps the
blanket hide. CODEX_ENV_TEMPLATE_WRITE_ENABLED (default `true`;
any other non-empty value turns this off) restores the blanket `.env*` hide.
readonly_allowed itself is unchanged, so every other subcommand keeps hiding
templates.

Every failure prints `::error::CODEX_ISOLATION ...` and exits 1.
"""

import hashlib
import json
import os
import posixpath
import re
from pathlib import Path, PurePosixPath
import shutil
import stat
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit


MAX_READONLY_FILE = 2 * 1024 * 1024
MAX_READONLY_FILES = 50000
MAX_READONLY_TOTAL = 512 * 1024 * 1024
MAX_WORKSPACE_ENTRIES = 300000
MAX_WORKSPACE_TOTAL = 4 * 1024 * 1024 * 1024
MAX_WORKSPACE_FILE = 512 * 1024 * 1024
MAX_TRANSFER_FILES = 50000
MAX_TRANSFER_TOTAL = 2 * 1024 * 1024 * 1024
MAX_INCLUDE_TOTAL = 256 * 1024 * 1024
MAX_DEPS_MANIFEST_BYTES = 64 * 1024 * 1024
MAX_DEPS_REQUIREMENTS = 5000
MAX_NESTED_NODE_PROJECTS = 6
MAX_NESTED_NODE_DEPTH = 4
NESTED_NODE_LOCKS = (("package-lock.json", "npm-ci"), ("yarn.lock", "yarn"), ("pnpm-lock.yaml", "pnpm"))
CHUNK = 1024 * 1024
BINARY_SNIFF_BYTES = 8192
# Issue #12910: numbered oversized chunks. A piece read for one numbered line
# is at most CHUNK - 32 bytes, so its prefix (at most 10 bytes for a 256 MiB
# file) never pushes a chunk file past CHUNK. The manifest reserve keeps the
# numbered chunks, manifest included, inside MAX_INCLUDE_TOTAL; a raw fallback
# has the same bounds as the raw format (selection is unchanged).
NUMBERED_PIECE_BYTES = CHUNK - 32
NUMBERED_MANIFEST_RESERVE = 1024 * 1024
OVERSIZED_CHUNK_FORMATS = ("raw", "numbered")
NUMBERED_CHUNK_FORMAT_ID = "line_numbered.v1"

DEPS_NAME_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(?=$|[\s\[<>=!~;])")
DEPS_HASH_RE = re.compile(r"--hash=(?:sha256|sha384|sha512):[a-fA-F0-9]+$")

# Read-only snapshots never include support checkouts, Codex state, env files
# or anything that looks like a credential store (clarify's rules, Q11 A).
READONLY_BAD_PARTS = {
	".git", ".codex", ".codex-workflow-src", ".codex-workflow-src-main", "secrets", "credentials", "__pycache__",
	".ssh", ".aws", ".azure", ".kube", ".config", ".docker", ".npmrc", ".netrc", ".pypirc",
	"id_rsa", "id_ed25519", "id_ecdsa", "id_dsa",
}
SECRET_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".keystore")
HIDDEN_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")

# Project dotfiles a run's files_touched scope may open for writing (#10863).
# Only `.npmrc`; `.netrc`, `.pypirc`, `.docker`, `.ssh` and the rest of
# READONLY_BAD_PARTS stay blocked unchanged.
PROJECT_DOTFILE_NAMES = frozenset({".npmrc"})
PROJECT_DOTFILE_MAX_BYTES = 64 * 1024
PROJECT_DOTFILE_SCOPE_MAX_BYTES = 1024 * 1024
NPMRC_ALLOWED_KEYS = frozenset({
	"legacy-peer-deps", "strict-peer-deps", "engine-strict", "save-exact", "save-prefix", "fund", "audit",
	"audit-level", "package-lock", "auto-install-peers", "node-linker", "prefer-offline", "ignore-scripts",
})
NPMRC_REGISTRY_KEY_RE = re.compile(r"^(registry|@[A-Za-z0-9][A-Za-z0-9._~-]*:registry)$")
NPMRC_PLAIN_VALUE_RE = re.compile(r"^[A-Za-z0-9._^~-]{0,64}$")
# Denied keys that may be logged by name; any other unknown key logs as
# `unknown_key`, so a token pasted as a bare key never reaches the log.
NPMRC_NAMED_DENY_KEYS = frozenset({
	"_auth", "_authtoken", "_password", "username", "email", "certfile", "keyfile", "cafile",
	"cert", "key", "ca", "otp", "always-auth", "token",
})
# A commented-out credential line (`# //host/:_authToken=...`, `;_auth=...`)
# is still credential material: such a comment fails the check
# (reason `comment_credential`), so the agent never sees it.
# "token" is matched only inside an assignment key (`# npm_token=...`), never
# as free prose, so a comment that names a product such as "FUNToken" or says
# "auth tokens come from CI" still passes.
NPMRC_COMMENT_MARKERS = ("${", "_auth", "_password", "authtoken")
NPMRC_COMMENT_SCOPED_RE = re.compile(r"//\S*:[^=]*=")
NPMRC_COMMENT_KEY_MARKERS = ("token", "auth", "password", "secret")
# A commented key is checked only when it is one config-key-shaped word;
# multi-word prose before a `:` or `=` ("funtoken sdk", "auth tokens") is not
# a key. Its parts are split on these separators (`npm_token` -> npm, token).
NPMRC_COMMENT_KEY_SHAPE_RE = re.compile(r"[a-z0-9_.@/:~-]+")
NPMRC_COMMENT_KEY_PART_RE = re.compile(r"[_.@/:~-]")
# A URL with userinfo (`https://user:pass@host`); every quantifier stops at a
# fixed delimiter, so the search stays linear.
NPMRC_COMMENT_USERINFO_RE = re.compile(r"://[^/\s@]*@")
# A pasted raw token (GitHub or npm access token shapes). An npm token is
# `npm_` plus 36 alphanumerics, so npm config names such as
# `npm_config_legacy_peer_deps` in prose do not match.
NPMRC_COMMENT_TOKEN_RE = re.compile(r"\b(?:(?:ghp|gho|ghs|ghu|ghr|github_pat)_[a-z0-9_]{16}|npm_[a-z0-9]{36}\b)")

# Committed env templates (issue #11542). The one shared allow-list: the
# validation harness (STAGE_ENV_TEMPLATE_NAMES) and the review editor
# workspace (review_untrusted_workspace.py) take the names from here. Exact,
# case-sensitive names; every other `.env*` name stays hidden.
ENV_TEMPLATE_NAMES = frozenset((".env.example", ".env.sample", ".env.template"))
ENV_TEMPLATE_MAX_BYTES = 64 * 1024
# Mirrors review_findings_record.CREDENTIAL_SHAPE_RE (GitHub, OpenAI-style
# sk-, Slack, AWS), plus the npm token shape of NPMRC_COMMENT_TOKEN_RE and a
# PEM private-key header. Every quantifier is bounded or single-class, so a
# search over the 64 KiB cap stays linear. A test keeps it in step with
# CREDENTIAL_SHAPE_RE.
ENV_TEMPLATE_CREDENTIAL_RE = re.compile(
	r"(?:gh[pousr]_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{16,}|(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{16,}"
	r"|xox[abprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|npm_[A-Za-z0-9]{36}|-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY-----)"
)


def hidden_names():
	"""Top-level file names CODEX_ISOLATED_HIDE keeps out of the container."""
	names = set()
	for value in os.environ.get("CODEX_ISOLATED_HIDE", "").split(","):
		value = value.strip()
		if not value:
			continue
		if not HIDDEN_NAME_RE.match(value) or value in (".", ".."):
			raise Rejected(f"invalid hidden path: {value!r}")
		names.add(value)
	return frozenset(names)


HIDDEN_NAMES = frozenset()
PROJECT_DOTFILE_PATHS = frozenset()
# Issue #11542: tracked env templates the workspace copy may show
# (ENV_TEMPLATE_PATHS, loaded lazily from _ENV_TEMPLATE_HOST's git index) and
# the scoped ones a transfer may write back (ENV_TEMPLATE_WRITE_PATHS).
ENV_TEMPLATE_PATHS = frozenset()
ENV_TEMPLATE_WRITE_PATHS = frozenset()
_ENV_TEMPLATE_HOST = None


class Rejected(Exception):
	pass


def log(message):
	print(f"CODEX_ISOLATION {message}", file=sys.stderr)


def log_field(value):
	"""One log value: whitespace/control characters replaced, capped at 200 chars.

	Paths and link targets come from the host checkout, which the agent can
	extend; this keeps a crafted name from forging or splitting a log line.
	"""
	return re.sub(r"[\s\x00-\x1f\x7f]", "?", str(value))[:200]


def symlink_target_hidden(name, link):
	"""True when symlink NAME -> LINK resolves to a top-level HIDDEN_NAMES entry."""
	if link.startswith("/"):
		return False
	resolved = posixpath.normpath(posixpath.join(posixpath.dirname(name), link))
	parts = PurePosixPath(resolved).parts
	if not parts or parts[0] in ("..", "."):
		return False
	return parts[0] in HIDDEN_NAMES


def git_env(home):
	"""Environment for host-side git reads (local object reads only).

	The caller's environment is kept (GIT_DIR / GIT_WORK_TREE matter: the
	implement workspace is a split work tree), with system/global config,
	prompts and optional locks switched off. Nothing here talks to a remote,
	and nothing read here reaches the container except blob/tree objects.
	"""
	env = dict(os.environ)
	env.update({
		"HOME": str(home),
		"GIT_CONFIG_GLOBAL": os.devnull,
		"GIT_CONFIG_NOSYSTEM": "1",
		"GIT_TERMINAL_PROMPT": "0",
		"GIT_LFS_SKIP_SMUDGE": "1",
		"GIT_OPTIONAL_LOCKS": "0",
	})
	return env


GIT_SAFE = ["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null"]


def safe_name(name):
	parts = PurePosixPath(name).parts
	return bool(parts) and not name.startswith("/") and ".." not in parts and "\\" not in name and "\n" not in name and "\r" not in name and "\0" not in name


def has_git_part(name):
	return ".git" in PurePosixPath(name).parts


def readonly_allowed(name):
	if not safe_name(name):
		return False
	if name in HIDDEN_NAMES:
		return False
	for part in PurePosixPath(name).parts:
		lower = part.lower()
		if (lower in READONLY_BAD_PARTS or lower.startswith(".env") or lower.endswith(SECRET_SUFFIXES)
			or lower in ("secret", "credential")
			or lower.endswith(("_secret", "_secrets", "_credential", "_credentials", "-secret", "-secrets", "-credential", "-credentials"))
			or (lower.rsplit(".", 1)[-1] in ("json", "yaml", "yml", "toml", "ini", "env", "txt", "conf", "cfg", "properties", "xml")
				and (lower.rsplit(".", 1)[0] in ("secret", "secrets", "credential", "credentials")
					or lower.rsplit(".", 1)[0].endswith(("_secret", "_secrets", "_credential", "_credentials", "-secret", "-secrets", "-credential", "-credentials", ".secret", ".secrets", ".credential", ".credentials"))))):
			return False
	return True


def project_dotfile_paths():
	"""Exact `.npmrc` paths the run's scope file opens for writing (#10863).

	Empty (today's block) unless CODEX_PROJECT_DOTFILE_WRITE_ENABLED is unset,
	empty or `true` and CODEX_ISOLATED_DOTFILE_SCOPE_FILE names a readable
	regular file. Other scope lines (ordinary files, globs, directories) are
	ignored. Fails closed: an unreadable scope file gives no exception.
	"""
	switch = os.environ.get("CODEX_PROJECT_DOTFILE_WRITE_ENABLED", "").strip().lower()
	if switch not in ("", "true"):
		return frozenset()
	names = _dotfile_scope_entries()
	if names is None:
		log("dotfile_scope outcome=unreadable")
		return frozenset()
	paths = set()
	for name in names:
		pure = PurePosixPath(name)
		if pure.name not in PROJECT_DOTFILE_NAMES or name in HIDDEN_NAMES:
			continue
		parent = pure.parent.as_posix()
		if parent != "." and not readonly_allowed(parent):
			continue
		paths.add(pure.as_posix())
	if paths:
		log(f"dotfile_scope enabled=true paths={len(paths)}")
	return frozenset(paths)


def _dotfile_scope_entries():
	"""Exact file paths listed in CODEX_ISOLATED_DOTFILE_SCOPE_FILE.

	An empty list when the variable is unset or empty; None when the file is
	unreadable, not a bounded regular file or not UTF-8 (callers fail
	closed). `./` prefixes are dropped; globs, directories (trailing `/`),
	unsafe names and `.git` paths are left out.
	"""
	scope_path = os.environ.get("CODEX_ISOLATED_DOTFILE_SCOPE_FILE", "")
	if not scope_path:
		return []
	try:
		info = os.lstat(scope_path)
		if not stat.S_ISREG(info.st_mode) or info.st_size > PROJECT_DOTFILE_SCOPE_MAX_BYTES:
			raise OSError("scope file is not a bounded regular file")
		fd = os.open(scope_path, os.O_RDONLY | os.O_NOFOLLOW)
		with os.fdopen(fd, "rb") as handle:
			opened = os.fstat(handle.fileno())
			if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
				raise OSError("scope file changed during read")
			raw = handle.read(PROJECT_DOTFILE_SCOPE_MAX_BYTES + 1)
		if len(raw) > PROJECT_DOTFILE_SCOPE_MAX_BYTES:
			raise OSError("scope file too large")
		text = raw.decode("utf-8")
	except (OSError, UnicodeError):
		return None
	names = []
	for line in text.splitlines():
		name = line.strip()
		while name.startswith("./"):
			name = name[2:]
		if not name or not safe_name(name) or has_git_part(name) or any(char in name for char in "*?[") or name.endswith("/"):
			continue
		names.append(name)
	return names


def dotfile_only(name):
	"""True for a scoped project dotfile the ordinary filter would hide."""
	return name in PROJECT_DOTFILE_PATHS and not readonly_allowed(name)


def env_template_enabled():
	"""CODEX_ENV_TEMPLATE_WRITE_ENABLED: unset, empty or `true` (any case) is on (#11542)."""
	return os.environ.get("CODEX_ENV_TEMPLATE_WRITE_ENABLED", "").strip().lower() in ("", "true")


def env_template_verdict(data):
	"""None when env template bytes are clean, else a fixed reason key (never content)."""
	if len(data) > ENV_TEMPLATE_MAX_BYTES:
		return "env_template_too_large"
	if b"\0" in data:
		return "env_template_undecodable"
	try:
		text = data.decode("utf-8")
	except UnicodeError:
		return "env_template_undecodable"
	if ENV_TEMPLATE_CREDENTIAL_RE.search(text):
		return "env_template_credential"
	return None


def env_template_bytes_verdict(path):
	"""Read one file without following symlinks (capped) and return its env_template_verdict."""
	try:
		info = os.lstat(path)
		if not stat.S_ISREG(info.st_mode):
			return "not_regular"
		if info.st_size > ENV_TEMPLATE_MAX_BYTES:
			return "env_template_too_large"
		fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
		with os.fdopen(fd, "rb") as handle:
			opened = os.fstat(handle.fileno())
			if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
				return "not_regular"
			data = handle.read(ENV_TEMPLATE_MAX_BYTES + 1)
	except OSError:
		return "unreadable"
	return env_template_verdict(data)


def env_template_candidate(name):
	"""Name-only check: an exact template name under directories readonly_allowed admits."""
	if not safe_name(name) or has_git_part(name) or name in HIDDEN_NAMES:
		return False
	pure = PurePosixPath(name)
	if pure.name not in ENV_TEMPLATE_NAMES:
		return False
	# A template under any hidden (dot-prefixed) directory stays hidden, as
	# the README documents; readonly_allowed alone admits most of them.
	if any(part.startswith(".") for part in pure.parts[:-1]):
		return False
	parent = pure.parent.as_posix()
	return parent == "." or readonly_allowed(parent)


def env_template_scope_paths():
	"""Exact template paths in the run's scope file; only these may be written back."""
	names = _dotfile_scope_entries()
	if names is None:
		log("env_template_scope outcome=unreadable")
		return frozenset()
	paths = frozenset(PurePosixPath(name).as_posix() for name in names if env_template_candidate(name))
	if paths:
		log(f"env_template_scope paths={len(paths)}")
	return paths


def tracked_env_templates(host):
	"""Template paths the host git index lists (`ls-files --cached` only); empty on failure."""
	names = tracked_paths(host)
	if names is None:
		log("env_template_tracked outcome=unreadable")
		return frozenset()
	return frozenset(name for name in names if env_template_candidate(name))


def env_template_tracked_paths():
	"""ENV_TEMPLATE_PATHS, read from the host git index on first use."""
	global ENV_TEMPLATE_PATHS, _ENV_TEMPLATE_HOST
	if _ENV_TEMPLATE_HOST is not None:
		host, _ENV_TEMPLATE_HOST = _ENV_TEMPLATE_HOST, None
		ENV_TEMPLATE_PATHS = tracked_env_templates(host)
	return ENV_TEMPLATE_PATHS


def env_template_only(name):
	"""True for a tracked or scoped env template the ordinary filter would hide."""
	if PurePosixPath(name).name not in ENV_TEMPLATE_NAMES or readonly_allowed(name):
		return False
	return name in ENV_TEMPLATE_WRITE_PATHS or name in env_template_tracked_paths()


def npmrc_registry_value_ok(value):
	"""True for an `https` registry URL with a host and no userinfo, query or fragment."""
	try:
		parsed = urlsplit(value)
		hostname = parsed.hostname
		userinfo = parsed.username is not None or parsed.password is not None
	except ValueError:
		return False
	# A query or fragment can carry a token (`?token=`, `#authToken=`).
	return not (parsed.scheme != "https" or not hostname or "@" in parsed.netloc or userinfo or parsed.query or parsed.fragment)


def npmrc_comment_scoped(body):
	"""Linear equivalent of NPMRC_COMMENT_SCOPED_RE.search(body).

	True when a whitespace-free run holds `//`, then a `:`, and an `=` follows
	that `:` anywhere later in the line (`//host/:_authToken=...`). The regex
	itself backtracks superlinearly on a long agent-written line, so it is
	only kept as the documented shape.
	"""
	last_eq = body.rfind("=")
	if last_eq < 0:
		return False
	for run in re.finditer(r"\S+", body):
		token = run.group(0)
		start = token.find("//")
		if start < 0:
			continue
		colon = token.find(":", start + 2)
		if colon >= 0 and run.start() + colon < last_eq:
			return True
	return False


def npmrc_comment_key_denied(key, value):
	"""True when a commented `key=value` / `key: value` looks like a credential.

	A denied key name always counts. Otherwise only a single config-key-shaped
	word is checked (multi-word prose is not a key): it counts when one of its
	parts is a marker (`npm_token`, `secret`, `github-token`), or when a marker
	sits inside one word (`mytoken`) and the value is one opaque word. So
	`# FUNToken: keep legacy resolution` passes and `# mytoken: abc123` fails.
	"""
	if key in NPMRC_NAMED_DENY_KEYS:
		return True
	if not NPMRC_COMMENT_KEY_SHAPE_RE.fullmatch(key):
		return False
	if any(part in NPMRC_COMMENT_KEY_MARKERS for part in NPMRC_COMMENT_KEY_PART_RE.split(key)):
		return True
	opaque_value = bool(value) and not any(char.isspace() for char in value)
	return opaque_value and any(marker in key for marker in NPMRC_COMMENT_KEY_MARKERS)


def npmrc_comment_credential(body):
	"""True when a lowercased `.npmrc` comment body holds credential material."""
	if any(marker in body for marker in NPMRC_COMMENT_MARKERS) or npmrc_comment_scoped(body):
		return True
	if NPMRC_COMMENT_USERINFO_RE.search(body) or NPMRC_COMMENT_TOKEN_RE.search(body):
		return True
	# The commented key also ends at a `:` (`# npm_token: ...`), not only at `=`.
	colon_parts = re.split(r"[=:]", body, maxsplit=1)
	if len(colon_parts) == 2 and npmrc_comment_key_denied(colon_parts[0].strip(), colon_parts[1].strip()):
		return True
	if "=" in body:
		key, value = (part.strip() for part in body.split("=", 1))
		if npmrc_comment_key_denied(key, value):
			return True
		# A commented registry line gets the same URL check as an active one.
		if NPMRC_REGISTRY_KEY_RE.match(key) and value and not npmrc_registry_value_ok(value):
			return True
	return False


def npmrc_verdict(data):
	"""None when every `.npmrc` line is allowed, else a loggable reason (deny by default).

	A reason is a fixed token or a key name, never a value.
	"""
	if len(data) > PROJECT_DOTFILE_MAX_BYTES:
		return "too_large"
	if b"\0" in data:
		return "undecodable"
	try:
		text = data.decode("utf-8")
	except UnicodeError:
		return "undecodable"
	for raw in text.splitlines():
		line = raw.strip()
		if not line:
			continue
		if line.startswith(("#", ";")):
			if npmrc_comment_credential(line.lstrip("#;").strip().lower()):
				return "comment_credential"
			continue
		if "${" in line:
			return "env_reference"
		if line.startswith("//"):
			return "scoped_auth"
		if "=" not in line or line.startswith("["):
			return "malformed"
		key, value = (part.strip() for part in line.split("=", 1))
		if NPMRC_REGISTRY_KEY_RE.match(key):
			if not npmrc_registry_value_ok(value):
				return key
			continue
		if key in NPMRC_ALLOWED_KEYS:
			if not NPMRC_PLAIN_VALUE_RE.match(value):
				return key
			continue
		return key.lower() if key.lower() in NPMRC_NAMED_DENY_KEYS else "unknown_key"
	return None


def npmrc_bytes_verdict(path):
	"""Read one file without following symlinks (capped) and return its npmrc_verdict."""
	try:
		info = os.lstat(path)
		if not stat.S_ISREG(info.st_mode):
			return "not_regular"
		if info.st_size > PROJECT_DOTFILE_MAX_BYTES:
			return "too_large"
		fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
		with os.fdopen(fd, "rb") as handle:
			opened = os.fstat(handle.fileno())
			if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
				return "not_regular"
			data = handle.read(PROJECT_DOTFILE_MAX_BYTES + 1)
	except OSError:
		return "unreadable"
	return npmrc_verdict(data)


def walk_no_follow(path, name):
	"""Return the final node for `name` under `path`, refusing symlinked parents."""
	node = path
	parts = PurePosixPath(name).parts
	for index, part in enumerate(parts):
		node = node / part
		if index < len(parts) - 1:
			info = node.lstat()
			if not stat.S_ISDIR(info.st_mode):
				raise Rejected("non-directory parent")
	return node


def copy_regular(source, target, info, limit):
	"""Copy one regular file without following symlinks; returns (sha256, size)."""
	if info.st_size > limit:
		raise Rejected("file too large")
	fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW)
	digest = hashlib.sha256()
	size = 0
	with os.fdopen(fd, "rb") as handle:
		opened = os.fstat(handle.fileno())
		if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
			raise Rejected("file changed during copy")
		target.parent.mkdir(parents=True, exist_ok=True)
		with open(target, "xb") as sink:
			while True:
				chunk = handle.read(CHUNK)
				if not chunk:
					break
				size += len(chunk)
				if size > limit:
					raise Rejected("file grew during copy")
				digest.update(chunk)
				sink.write(chunk)
	mode = 0o755 if info.st_mode & 0o111 else 0o644
	os.chmod(target, mode)
	return digest.hexdigest(), size, mode


def hash_regular(path):
	info = path.lstat()
	if not stat.S_ISREG(info.st_mode):
		raise Rejected("not a regular file")
	fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
	digest = hashlib.sha256()
	with os.fdopen(fd, "rb") as handle:
		while True:
			chunk = handle.read(CHUNK)
			if not chunk:
				break
			digest.update(chunk)
	return digest.hexdigest(), 0o755 if info.st_mode & 0o111 else 0o644


def tracked_paths(host):
	try:
		out = subprocess.run(GIT_SAFE + ["ls-files", "-z", "--cached"], cwd=host, env=git_env(tempfile.gettempdir()), check=True, capture_output=True).stdout
	except (OSError, subprocess.CalledProcessError):
		return None
	return [entry.decode("utf-8") for entry in out.split(b"\0") if entry]


# GitHub App read-token folder (#12484, Refs #12405). scripts/gh_app_read_token.sh
# keeps the token in the file ${GH_APP_READ_TOKEN_DIR}/token (default folder
# ${RUNNER_TEMP:-/tmp}/gh-app-read); the token is never an environment
# variable. No copy into a container (workspace or read-only snapshot,
# include) may reach that folder, and no transfer may write into it. The
# rule applies only while the folder exists, so a run before any fetch
# behaves exactly as before. Logs carry counts or fixed words, never the path.
def gh_app_read_token_dir():
	"""Resolved path of the App read-token folder, or None when it does not exist."""
	configured = os.environ.get("GH_APP_READ_TOKEN_DIR", "")
	if not configured:
		runner_temp = os.environ.get("RUNNER_TEMP", "") or "/tmp"
		configured = os.path.join(runner_temp.rstrip("/") or "/", "gh-app-read")
	try:
		if not os.path.exists(configured):
			return None
		return os.path.realpath(configured)
	except (OSError, ValueError):
		return None


def gh_app_read_relation(path, token_dir=None):
	"""Where PATH sits relative to the App read-token folder.

	Returns "inside" when the resolved PATH is the folder or below it,
	"ancestor" when the folder is below PATH, and None otherwise (or when
	the folder does not exist). Path parts are compared, not string
	prefixes, so `gh-app-reader` is not `gh-app-read`.
	"""
	if token_dir is None:
		token_dir = gh_app_read_token_dir()
	if token_dir is None:
		return None
	target = PurePosixPath(os.path.realpath(path)).parts
	folder = PurePosixPath(token_dir).parts
	if target[:len(folder)] == folder:
		return "inside"
	if folder[:len(target)] == target:
		return "ancestor"
	return None


def walk_paths(host, skip_dirs=frozenset()):
	app_read_dir = gh_app_read_token_dir()
	app_read_skipped = 0
	for directory, dirs, files in os.walk(host, followlinks=False):
		rel = Path(directory).relative_to(host)
		for child in sorted(dirs):
			# #12484: never walk into the App read-token folder.
			child_path = os.path.join(directory, child)
			if app_read_dir is not None and not os.path.islink(child_path) and gh_app_read_relation(child_path, app_read_dir) == "inside":
				dirs.remove(child)
				app_read_skipped += 1
		for child in sorted(dirs):
			name = (rel / child).as_posix()
			if child == ".git" or name in skip_dirs:
				dirs.remove(child)
		for child in sorted(files):
			yield (rel / child).as_posix()
		for child in sorted(dirs):
			if os.path.islink(os.path.join(directory, child)):
				yield (rel / child).as_posix()
	if app_read_skipped:
		log(f"snapshot gh_app_read_dir=skipped count={app_read_skipped}")


def snapshot_readonly(host, dest):
	# #12484: a snapshot of (or inside) the App read-token folder is refused.
	app_read_dir = gh_app_read_token_dir()
	if app_read_dir is not None and gh_app_read_relation(host, app_read_dir) == "inside":
		raise Rejected("workdir reaches the App read-token folder")
	app_read_skipped = 0
	names = tracked_paths(host)
	source = "git"
	if names is None:
		names = list(walk_paths(host))
		source = "walk"
	count = 0
	total = 0
	skipped_large = 0
	skipped_other = 0
	for name in sorted(set(names)):
		if app_read_dir is not None and gh_app_read_relation(os.path.join(host, name), app_read_dir) == "inside":
			app_read_skipped += 1
			continue
		if not readonly_allowed(name):
			skipped_other += 1
			continue
		try:
			node = walk_no_follow(host, name)
			info = node.lstat()
		except (FileNotFoundError, NotADirectoryError, Rejected):
			skipped_other += 1
			continue
		if not stat.S_ISREG(info.st_mode) or info.st_mode & (stat.S_ISUID | stat.S_ISGID):
			skipped_other += 1  # Symlinks and special files never enter the snapshot.
			continue
		if info.st_size > MAX_READONLY_FILE:
			skipped_large += 1
			continue
		count += 1
		total += info.st_size
		if count > MAX_READONLY_FILES or total > MAX_READONLY_TOTAL:
			raise Rejected(f"read-only snapshot limit exceeded (files={count} bytes={total})")
		copy_regular(node, dest.joinpath(*PurePosixPath(name).parts), info, MAX_READONLY_FILE)
	log(f"snapshot mode=read-only source={source} files={count} bytes={total} skipped_large={skipped_large} skipped_other={skipped_other}")
	if app_read_skipped:
		log(f"snapshot gh_app_read_dir=skipped count={app_read_skipped}")


def _looks_binary(node):
	"""True when a file's first bytes hold a NUL, git's binary heuristic."""
	try:
		fd = os.open(node, os.O_RDONLY | os.O_NOFOLLOW)
	except OSError:
		return True  # Unreadable: never chunk it as text.
	with os.fdopen(fd, "rb") as handle:
		return b"\0" in handle.read(BINARY_SNIFF_BYTES)


def _write_raw_oversized_chunks(handle, dest, folder):
	"""Write ``handle`` as raw chunks under ``dest/folder``: (chunks, size, digest)."""
	digest = hashlib.sha256()
	chunks = []
	line = 1
	size = 0
	while data := handle.read(CHUNK):
		cut = data.rfind(b"\n") + 1
		if cut >= CHUNK // 2 and cut < len(data):
			handle.seek(cut - len(data), os.SEEK_CUR)
			data = data[:cut]
		part = f"{folder}/part-{len(chunks) + 1:04d}.txt"
		(dest / part).write_bytes(data)
		os.chmod(dest / part, 0o644)
		digest.update(data)
		size += len(data)
		newlines = data.count(b"\n")
		chunks.append({
			"file": part, "start_line": line,
			"end_line": line + newlines - int(data.endswith(b"\n")), "bytes": len(data),
		})
		line += newlines
	return chunks, size, digest


def _write_numbered_oversized_chunks(handle, dest, folder, allowance):
	"""Write ``handle`` as line-numbered chunks (issue #12910): (chunks, size, digest), or None.

	Every piece is written as ``<line>\\t<piece>``. A piece that continues a
	line longer than NUMBERED_PIECE_BYTES keeps that line's number and starts a
	new chunk, so every prefix sits at a chunk start or right after a newline
	and stripping the prefixes gives back the original bytes. ``size`` and
	``digest`` describe the original bytes. Returns None as soon as the chunk
	bytes written would exceed ``allowance``; the caller removes the parts.
	"""
	digest = hashlib.sha256()
	chunks = []
	line = 1
	size = 0
	written = 0
	pending = bytearray()
	first_line = last_line = 1
	continuation = False

	def flush():
		nonlocal written, pending
		written += len(pending)
		if written > allowance:
			return False
		part = f"{folder}/part-{len(chunks) + 1:04d}.txt"
		(dest / part).write_bytes(bytes(pending))
		os.chmod(dest / part, 0o644)
		chunks.append({"file": part, "start_line": first_line, "end_line": last_line, "bytes": len(pending)})
		pending = bytearray()
		return True

	while piece := handle.readline(NUMBERED_PIECE_BYTES):
		prefixed = f"{line}\t".encode("ascii") + piece
		if pending and (continuation or len(pending) + len(prefixed) > CHUNK):
			if not flush():
				return None
		if not pending:
			first_line = line
		pending += prefixed
		last_line = line
		digest.update(piece)
		size += len(piece)
		continuation = not piece.endswith(b"\n")
		if not continuation:
			line += 1
	if pending and not flush():
		return None
	return chunks, size, digest


def export_oversized(host, scope_file, dest, max_file, max_total, scope_mode="explicit", chunk_format="raw"):
	if scope_mode not in ("explicit", "all"):
		raise Rejected("invalid oversized scope mode")
	if chunk_format not in OVERSIZED_CHUNK_FORMATS:
		raise Rejected("invalid oversized chunk format")
	numbered = chunk_format == "numbered"
	try:
		file_cap, total_cap = int(str(max_file)), min(int(str(max_total)), MAX_INCLUDE_TOTAL)
	except ValueError as exc:
		raise Rejected("invalid oversized export cap") from exc
	if file_cap <= 0 or total_cap <= 0:
		raise Rejected("invalid oversized export cap")
	scope = {name for name in scope_file.read_text(encoding="utf-8").splitlines() if name}
	# git diff --name-only quotes paths containing newlines or non-ASCII
	# characters. Such a display name cannot be matched to ls-files -z;
	# refusing it is safer than declaring an omitted scoped file clean.
	if any(not safe_name(name) or name.startswith('"') for name in scope):
		raise Rejected("unrepresentable oversized scope path")
	names = tracked_paths(host)
	if names is None:
		names = list(walk_paths(host))
	scoped = []
	unscoped = []
	unscoped_text_capped = []
	# Scoped files the credential / hidden-path filter keeps out of every
	# isolated view. They can never be inspected, so rejecting them would
	# block every audit whose diff touches one (a committed `.env.example`
	# stalled fun-token-multi-chain#579's security pass on every poll).
	# They are recorded instead and reported as not inspected.
	filtered_scoped = []
	explicit_candidates = []
	extra_candidates = []
	total = 0
	for name in sorted(set(names)):
		if not readonly_allowed(name):
			if name in scope:
				try:
					filtered_node = walk_no_follow(host, name)
					filtered_node.lstat()
				except (FileNotFoundError, NotADirectoryError):
					pass  # A deleted file has no contents to audit.
				else:
					filtered_reason = "hidden" if name in HIDDEN_NAMES else "credential_filter"
					filtered_scoped.append({"path": name, "reason": filtered_reason})
			continue
		try:
			node = walk_no_follow(host, name)
			info = node.lstat()
		except (FileNotFoundError, NotADirectoryError):
			continue
		except Rejected:
			if name in scope:
				raise
			continue
		if not stat.S_ISREG(info.st_mode) or info.st_mode & (stat.S_ISUID | stat.S_ISGID):
			if name in scope:
				raise Rejected(f"scoped file excluded by read-only snapshot (path={name})")
			continue
		if info.st_size <= MAX_READONLY_FILE:
			continue
		if name in scope:
			explicit_candidates.append((name, node, info))
		elif scope_mode == "all":
			extra_candidates.append((name, node, info))
		else:
			unscoped.append({"path": name, "size": info.st_size, "reason": "outside_scope"})
	# Explicitly scoped files fail closed and take the cap budget first.
	for name, node, info in explicit_candidates:
		if info.st_size > file_cap:
			raise Rejected(f"scoped oversized file exceeds cap (path={name} size={info.st_size} cap={file_cap})")
		total += info.st_size
		if total > total_cap:
			raise Rejected(
				f"scoped oversized total exceeds cap "
				f"(files={len(scoped) + 1} total={total} cap={total_cap} last_path={name})"
			)
		scoped.append((name, node, info))
	# Full-audit extras never fail the audit: binaries and files past the caps
	# are reported as not inspected instead.
	for name, node, info in extra_candidates:
		if info.st_size > file_cap:
			reason = "over_file_cap"
		elif total + info.st_size > total_cap:
			reason = "over_total_cap"
		elif _looks_binary(node):
			unscoped.append({"path": name, "size": info.st_size, "reason": "binary"})
			continue
		else:
			total += info.st_size
			scoped.append((name, node, info))
			continue
		cap_skip_record = {"path": name, "size": info.st_size, "reason": reason}
		unscoped.append(cap_skip_record)
		if not _looks_binary(node):
			unscoped_text_capped.append(cap_skip_record)
	scoped.sort(key=lambda item: item[0])
	unscoped.sort(key=lambda entry: entry["path"])

	remove_node(dest)
	dest.mkdir(parents=True)
	exported = []
	chunk_count = 0
	# Numbered mode: chunk bytes written so far and raw bytes still to come,
	# so a file whose numbered chunks would not fit the export cap or the
	# include budget falls back to raw chunks instead of being dropped
	# (issue #12910).
	output_written = 0
	raw_remaining = sum(info.st_size for _name, _node, info in scoped)
	numbered_fallback = 0
	for number, (name, node, info) in enumerate(scoped, 1):
		folder = f"f{number:03d}"
		(dest / folder).mkdir()
		fd = os.open(node, os.O_RDONLY | os.O_NOFOLLOW)
		raw_remaining -= info.st_size
		line_numbered = False
		with os.fdopen(fd, "rb") as handle:
			opened = os.fstat(handle.fileno())
			if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
				raise Rejected("oversized file changed during export")
			result = None
			if numbered:
				# Bound by the caller's export cap as well as the include budget;
				# selection keeps the raw total within total_cap, so a raw
				# fallback is never dropped (it is bounded exactly as the raw
				# format is, with no extra manifest reserve).
				budget = min(total_cap, MAX_INCLUDE_TOTAL - NUMBERED_MANIFEST_RESERVE)
				allowance = budget - output_written - raw_remaining
				result = _write_numbered_oversized_chunks(handle, dest, folder, allowance)
				if result is None:
					numbered_fallback += 1
					for leftover in (dest / folder).iterdir():
						leftover.unlink()
					handle.seek(0)
				else:
					line_numbered = True
			if result is None:
				result = _write_raw_oversized_chunks(handle, dest, folder)
			chunks, size, digest = result
			chunk_count += len(chunks)
			output_written += sum(chunk["bytes"] for chunk in chunks)
			closed = os.fstat(handle.fileno())
			if size != info.st_size or closed.st_size != info.st_size or (closed.st_dev, closed.st_ino) != (info.st_dev, info.st_ino):
				raise Rejected("oversized file changed during export")
		entry = {"path": name, "size": size, "sha256": digest.hexdigest(), "dir": folder, "chunks": chunks}
		if numbered:
			entry["line_numbered"] = line_numbered
		exported.append(entry)
	manifest = {
		"schema_version": "oversized_readonly_export.v1", "threshold_bytes": MAX_READONLY_FILE,
		"scope_mode": scope_mode,
		"chunk_bytes": CHUNK, "scoped": exported, "unscoped_oversized": unscoped[:50],
		"unscoped_oversized_count": len(unscoped),
		"unscoped_text_capped": unscoped_text_capped[:50],
		"unscoped_text_capped_count": len(unscoped_text_capped),
		"filtered_scoped": filtered_scoped[:50],
		"filtered_scoped_count": len(filtered_scoped),
	}
	if numbered:
		# Raw mode adds no key, so the security audit's manifest is unchanged.
		manifest["chunk_format"] = NUMBERED_CHUNK_FORMAT_ID
	(dest / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
	format_note = f" format=numbered numbered_fallback={numbered_fallback}" if numbered else ""
	log(f"export-oversized scoped={len(scoped)} scoped_bytes={total} chunks={chunk_count} unscoped={len(unscoped)} text_capped={len(unscoped_text_capped)} filtered_scoped={len(filtered_scoped)} mode={scope_mode}{format_note}")


def load_manifest(manifest):
	data = json.loads(manifest.read_text(encoding="utf-8"))
	if not isinstance(data, dict) or not isinstance(data.get("entries"), dict) or not isinstance(data.get("prep_roots"), list):
		raise Rejected("invalid manifest")
	return data


def under_prep_root(name, prep_roots):
	return any(name == root or name.startswith(root + "/") for root in prep_roots)


def clear_except(directory, prefix, keep):
	"""Remove everything under `directory` except `keep` paths and their ancestors."""
	for child in os.listdir(directory):
		name = f"{prefix}{child}"
		path = directory / child
		if name in keep:
			continue
		if path.is_dir() and not path.is_symlink():
			if any(root.startswith(name + "/") for root in keep):
				clear_except(path, name + "/", keep)
				continue
			shutil.rmtree(path)
		else:
			path.unlink()


def snapshot_workspace(host, dest, manifest):
	prep_roots = []
	if manifest.exists():
		prep_roots = load_manifest(manifest)["prep_roots"]
	# Start from an empty copy apart from dependency directories created by
	# the credential-free dependency phase. Leftovers from an earlier (or
	# killed) attempt never survive into the next one.
	# #12484: a workspace that is (or sits inside) the App read-token folder
	# is refused before anything is copied; the folder below it is skipped.
	app_read_dir = gh_app_read_token_dir()
	if app_read_dir is not None and gh_app_read_relation(host, app_read_dir) == "inside":
		raise Rejected("workdir reaches the App read-token folder")
	app_read_skipped = 0
	dest.mkdir(parents=True, exist_ok=True)
	clear_except(dest, "", set(prep_roots))
	entries = {}
	total = 0
	skipped = 0
	for directory, dirs, files in os.walk(host, followlinks=False):
		rel = Path(directory).relative_to(host)
		for child in sorted(dirs):
			child_path = os.path.join(directory, child)
			if app_read_dir is not None and not os.path.islink(child_path) and gh_app_read_relation(child_path, app_read_dir) == "inside":
				dirs.remove(child)
				app_read_skipped += 1
		for child in sorted(dirs):
			name = (rel / child).as_posix()
			path = Path(directory) / child
			if not readonly_allowed(name) or under_prep_root(name, prep_roots):
				dirs.remove(child)
				continue
			if path.is_symlink():
				dirs.remove(child)
				files.append(child)
				continue
			entries[name] = ["d"]
			(dest / name).mkdir(parents=True, exist_ok=True)
		for child in sorted(files):
			name = (rel / child).as_posix()
			scoped_dotfile = dotfile_only(name)
			scoped_template = not scoped_dotfile and env_template_only(name)
			if (not readonly_allowed(name) and not scoped_dotfile and not scoped_template) or under_prep_root(name, prep_roots):
				continue  # A worktree's .git file points back at the host repository.
			if not safe_name(name):
				raise Rejected("unsafe workspace path")
			path = Path(directory) / child
			info = path.lstat()
			if len(entries) >= MAX_WORKSPACE_ENTRIES:
				raise Rejected("workspace entry limit exceeded")
			if scoped_template:
				# #11542: only a tracked template enters the copy; the copied
				# bytes are checked (no race with the host), and one that
				# fails stays hidden as every `.env*` file was before.
				hidden_reason = None
				if name not in env_template_tracked_paths():
					hidden_reason = "untracked"
				elif not stat.S_ISREG(info.st_mode) or info.st_mode & (stat.S_ISUID | stat.S_ISGID):
					hidden_reason = "not_regular"
				elif info.st_size > ENV_TEMPLATE_MAX_BYTES:
					hidden_reason = "env_template_too_large"
				else:
					try:
						digest, size, mode = copy_regular(path, dest / name, info, ENV_TEMPLATE_MAX_BYTES)
					except Rejected:
						hidden_reason = "changed_during_copy"
					else:
						hidden_reason = env_template_bytes_verdict(dest / name)
				if hidden_reason is not None:
					if (dest / name).exists() or (dest / name).is_symlink():
						(dest / name).unlink()
					log(f"env_template_hidden path={log_field(name)} reason={log_field(hidden_reason)}")
					continue
				total += size
				if total > MAX_WORKSPACE_TOTAL:
					raise Rejected("workspace size limit exceeded")
				entries[name] = ["f", digest, mode]
				writable = "true" if name in ENV_TEMPLATE_WRITE_PATHS else "false"
				log(f"env_template_admitted path={log_field(name)} writable={writable}")
				continue
			if scoped_dotfile:
				# #10863: copy, then check the copied bytes (no race with the
				# host); a file that fails stays hidden, as before.
				hidden_reason = None
				if not stat.S_ISREG(info.st_mode) or info.st_mode & (stat.S_ISUID | stat.S_ISGID):
					hidden_reason = "not_regular"
				elif info.st_size > PROJECT_DOTFILE_MAX_BYTES:
					hidden_reason = "too_large"
				else:
					try:
						digest, size, mode = copy_regular(path, dest / name, info, PROJECT_DOTFILE_MAX_BYTES)
					except Rejected:
						hidden_reason = "changed_during_copy"
					else:
						hidden_reason = npmrc_bytes_verdict(dest / name)
				if hidden_reason is not None:
					if (dest / name).exists() or (dest / name).is_symlink():
						(dest / name).unlink()
					log(f"dotfile_hidden path={log_field(name)} reason={log_field(hidden_reason)}")
					continue
				total += size
				if total > MAX_WORKSPACE_TOTAL:
					raise Rejected("workspace size limit exceeded")
				entries[name] = ["f", digest, mode]
				log(f"dotfile_admitted path={log_field(name)}")
				continue
			if stat.S_ISLNK(info.st_mode):
				link = os.readlink(path)
				target = dest / name
				target.parent.mkdir(parents=True, exist_ok=True)
				os.symlink(link, target)
				entries[name] = ["l", link]
			elif stat.S_ISREG(info.st_mode):
				digest, size, mode = copy_regular(path, dest / name, info, MAX_WORKSPACE_FILE)
				total += size
				if total > MAX_WORKSPACE_TOTAL:
					raise Rejected("workspace size limit exceeded")
				entries[name] = ["f", digest, mode]
			else:
				skipped += 1
	manifest.write_text(json.dumps({"entries": entries, "prep_roots": prep_roots}), encoding="utf-8")
	log(f"snapshot mode=workspace entries={len(entries)} bytes={total} skipped_special={skipped} prep_roots={len(prep_roots)}")
	if app_read_skipped:
		log(f"snapshot gh_app_read_dir=skipped count={app_read_skipped}")


def current_state(path):
	"""Describe a copy-side node: ["f", sha, mode] | ["l", target] | ["d"] | ["x"] (special)."""
	info = path.lstat()
	if stat.S_ISLNK(info.st_mode):
		return ["l", os.readlink(path)]
	if stat.S_ISDIR(info.st_mode):
		return ["d"]
	if stat.S_ISREG(info.st_mode):
		digest, mode = hash_regular(path)
		return ["f", digest, mode]
	return ["x"]


def copy_tree_state(dest, prep_roots):
	state = {}
	for directory, dirs, files in os.walk(dest, followlinks=False):
		rel = Path(directory).relative_to(dest)
		for child in sorted(dirs):
			name = (rel / child).as_posix()
			if not readonly_allowed(name) or under_prep_root(name, prep_roots):
				dirs.remove(child)
				if (dotfile_only(name) or env_template_only(name)) and not under_prep_root(name, prep_roots):
					# A directory or directory symlink at a scoped dotfile
					# (or env template, #11542) path is recorded, so
					# transfer rejects it.
					state[name] = current_state(Path(directory) / child)
				continue
			path = Path(directory) / child
			if path.is_symlink():
				dirs.remove(child)
				state[name] = current_state(path)
				continue
			state[name] = ["d"]
		for child in files:
			name = (rel / child).as_posix()
			if (not readonly_allowed(name) and not dotfile_only(name) and not env_template_only(name)) or under_prep_root(name, prep_roots):
				continue
			if len(state) > MAX_WORKSPACE_ENTRIES:
				raise Rejected("result entry limit exceeded")
			state[name] = current_state(Path(directory) / child)
	return state


def prep_finalize(host, dest, manifest):
	data = load_manifest(manifest)
	entries = data["entries"]
	roots = set()
	# Top-most paths the dependency phase created (node_modules, *.egg-info
	# next to a package, ...) become prep roots: kept in the copy, never
	# copied from or back to the host. Everything that was snapshotted is
	# then restored from the host, so build backends cannot change the files
	# the agent starts from.
	for directory, dirs, files in os.walk(dest, followlinks=False):
		rel = Path(directory).relative_to(dest)
		for child in list(dirs) + list(files):
			name = (rel / child).as_posix()
			if not readonly_allowed(name):
				if child in dirs:
					dirs.remove(child)
				continue
			if name not in entries:
				roots.add(name)
				if child in dirs:
					dirs.remove(child)
	data["prep_roots"] = sorted(roots)
	manifest.write_text(json.dumps(data), encoding="utf-8")
	snapshot_workspace(host, dest, manifest)
	log(f"prep-finalize prep_roots={len(data['prep_roots'])}")


def deps_manifest(work, name):
	"""Read a bounded, non-symlink manifest from the filtered workspace."""
	path = work / name
	try:
		path = walk_no_follow(work, name)
		info = path.lstat()
	except FileNotFoundError:
		return None
	except (NotADirectoryError, Rejected):
		log(f"stage-deps skipped={name} reason=missing_or_unsafe_parent")
		return None
	if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_DEPS_MANIFEST_BYTES:
		log(f"stage-deps skipped={name} reason=type_or_size")
		return None
	try:
		fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
		with os.fdopen(fd, "rb") as source:
			opened = os.fstat(source.fileno())
			if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
				raise Rejected("manifest changed during read")
			data = source.read(MAX_DEPS_MANIFEST_BYTES + 1)
			if len(data) > MAX_DEPS_MANIFEST_BYTES:
				log(f"stage-deps skipped={name} reason=size")
				return None
			return data
	except (OSError, Rejected):
		log(f"stage-deps skipped={name} reason=read_failed")
		return None


def deps_normalize_name(value):
	return re.sub(r"[-_.]+", "-", value).lower()


def deps_filter(lines, project_name="", max_entries=MAX_DEPS_REQUIREMENTS):
	"""Accept only third-party distribution specifications, never pip directives."""
	accepted = []
	joined = []
	continuation = ""
	for raw in lines:
		if not isinstance(raw, str):
			log("stage-deps dropped requirement reason=non_string")
			continue
		part = raw.strip()
		if part.endswith("\\"):
			continuation += part[:-1] + " "
			continue
		joined.append(continuation + part)
		continuation = ""
	if continuation:
		joined.append(continuation)
	for index, raw in enumerate(joined):
		# A fragment in an HTTPS URL is not a comment. Only whitespace-#
		# comments are removed; credentials and arbitrary URL schemes are refused.
		line = re.split(r"\s+#", raw, maxsplit=1)[0].strip()
		if not line:
			continue
		reason = ""
		parts = line.split()
		match = DEPS_NAME_RE.match(line)
		if len(accepted) >= max_entries:
			reason = "entry_limit"
		elif any(ord(char) < 32 or ord(char) == 127 for char in line):
			reason = "control_character"
		elif line.startswith("-") or "file:" in line.lower():
			reason = "option_or_file_url"
		elif line[0] in "./~" or not match:
			reason = "not_distribution"
		elif project_name and deps_normalize_name(match.group(1)) == deps_normalize_name(project_name):
			reason = "self_reference"
		else:
			# Pip's requirements-file syntax accepts options after a package.
			# Whitelist only hashes and a single HTTPS direct reference.
			for token in parts[1:]:
				if token.startswith("-") and not DEPS_HASH_RE.fullmatch(token):
					reason = "per_requirement_option"
					break
			if not reason:
					if " @ " in line:
						url_tokens = line.split(" @ ", 1)[1].split()
						url = url_tokens[0] if url_tokens else ""
						parsed = urlsplit(url.removeprefix("git+"))
						if (not (url.startswith("https://") or url.startswith("git+https://"))
							or parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
							or any(token != "@" and not DEPS_HASH_RE.fullmatch(token) for token in url_tokens[1:])):
							reason = "unsafe_direct_reference"
					elif "@" in line or "/" in line or "\\" in line or "${" in line:
						reason = "unsafe_requirement"
		if reason:
			# Requirement text may contain tokens or URL credentials: never log it.
			log(f"stage-deps dropped requirement index={index} reason={reason}")
		else:
			accepted.append(line)
	return accepted


def find_nested_node_projects(work):
	"""Subdirectory Node projects with a lockfile, in sorted walk order.

	Returns (paths, over_limit): the relative POSIX paths of at most
	MAX_NESTED_NODE_PROJECTS directories below WORK (never WORK itself), at
	most MAX_NESTED_NODE_DEPTH levels down, that hold a package.json and one of
	NESTED_NODE_LOCKS, plus how many more qualified past the limit. Symlinks
	are never followed; hidden directories, node_modules, credential-looking
	paths and projects that already have node_modules are skipped. Reads
	directory names only, never file content.
	"""
	found = []
	over_limit = 0
	for directory, dirs, files in os.walk(work, followlinks=False):
		here = Path(directory)
		rel = here.relative_to(work)
		depth = len(rel.parts)
		dirs[:] = sorted(
			name for name in dirs
			if depth < MAX_NESTED_NODE_DEPTH and not name.startswith(".") and name != "node_modules"
			and not (here / name).is_symlink() and readonly_allowed((rel / name).as_posix())
		)
		if depth == 0 or "package.json" not in files or not any(lock in files for lock, _ in NESTED_NODE_LOCKS):
			continue
		name = rel.as_posix()
		if not readonly_allowed(name):
			continue
		if (here / "node_modules").exists() or (here / "node_modules").is_symlink():
			log(f"stage-deps nested_skipped=present depth={depth}")
			continue
		if len(found) >= MAX_NESTED_NODE_PROJECTS:
			over_limit += 1
			continue
		found.append(name)
	return found, over_limit


def stage_nested_node(work, stage):
	"""Stage each nested Node project's package.json and lockfile, nothing else."""
	meta = stage / ".codex-deps"
	projects, over_limit = find_nested_node_projects(work)
	listed = []
	for path in projects:
		package = deps_manifest(work, f"{path}/package.json")
		if package is None:
			log("stage-deps nested_skipped=manifest")
			continue
		lock_name, lock_data, mode = "", None, ""
		for name, selected_mode in NESTED_NODE_LOCKS:
			lock_data = deps_manifest(work, f"{path}/{name}")
			if lock_data is not None:
				lock_name, mode = name, selected_mode
				break
		if lock_data is None:
			log("stage-deps nested_skipped=manifest")
			continue
		target = meta / "nested" / str(len(listed))
		target.mkdir(parents=True)
		(target / "package.json").write_bytes(package)
		(target / lock_name).write_bytes(lock_data)
		(target / "mode").write_text(mode + "\n", encoding="ascii")
		listed.append({"index": len(listed), "path": path, "mode": mode})
	if listed:
		(meta / "nested.json").write_text(json.dumps(listed), encoding="utf-8")
	log(f"stage-deps nested_node={len(listed)} nested_over_limit={over_limit}")


def handoff_nested_deps(stage, work, listing):
	"""Move nested node_modules from STAGE into WORK at the listed project paths.

	LISTING is the host-side copy of `nested.json` (the install container can
	write STAGE, so its copy is not trusted). Every path is re-checked here.
	"""
	try:
		entries = json.loads(Path(listing).read_text(encoding="utf-8"))
	except FileNotFoundError:
		entries = []
	except (OSError, ValueError):
		log("handoff-nested-deps skipped=list reason=malformed")
		entries = []
	if not isinstance(entries, list):
		raise Rejected("nested dependency list is not a list")
	moved = 0
	for entry in entries[:MAX_NESTED_NODE_PROJECTS]:
		if not isinstance(entry, dict) or type(entry.get("index")) is not int or not isinstance(entry.get("path"), str):
			log("handoff-nested-deps skipped=entry reason=malformed")
			continue
		index, path = entry["index"], entry["path"]
		# The install container can write every stage directory, so no parent
		# of the source may be a symlink (walk_no_follow lstat-checks them).
		try:
			source = walk_no_follow(stage, f".codex-deps/nested/{index}/node_modules")
		except FileNotFoundError:
			log(f"handoff-nested-deps skipped={index} reason=install_missing")
			continue
		except (NotADirectoryError, Rejected):
			log(f"handoff-nested-deps skipped={index} reason=unsafe_source")
			continue
		if source.is_symlink():
			log(f"handoff-nested-deps skipped={index} reason=unsafe_source")
			continue
		if not source.is_dir():
			log(f"handoff-nested-deps skipped={index} reason=install_missing")
			continue
		parts = PurePosixPath(path).parts
		if not readonly_allowed(path) or not parts or len(parts) > MAX_NESTED_NODE_DEPTH \
			or PurePosixPath(path).is_absolute() \
			or any(part.startswith(".") or part == "node_modules" for part in parts):
			log(f"handoff-nested-deps skipped={index} reason=unsafe_path")
			continue
		try:
			project = walk_no_follow(work, path)
			project_info = project.lstat()
			package_info = (project / "package.json").lstat()
		except (FileNotFoundError, NotADirectoryError, Rejected):
			log(f"handoff-nested-deps skipped={index} reason=missing_project")
			continue
		if not stat.S_ISDIR(project_info.st_mode) or not stat.S_ISREG(package_info.st_mode):
			log(f"handoff-nested-deps skipped={index} reason=missing_project")
			continue
		target = project / "node_modules"
		if target.exists() or target.is_symlink():
			log(f"handoff-nested-deps skipped={index} reason=present")
			continue
		try:
			os.rename(source, target)
		except OSError as exc:
			log(f"handoff-nested-deps skipped={index} reason=rename_failed errno={exc.errno}")
			continue
		moved += 1
	log(f"handoff-nested-deps moved={moved}")


def stage_deps(work, stage):
	"""Stage fixed filenames only; neither parse nor execute source code."""
	meta = stage / ".codex-deps"
	meta.mkdir(parents=True, exist_ok=True)
	package = deps_manifest(work, "package.json")
	locks = (("package-lock.json", "npm-ci"), ("yarn.lock", "yarn"), ("pnpm-lock.yaml", "pnpm"))
	node_mode = "none"
	if (work / "node_modules").exists() or (work / "node_modules").is_symlink():
		node_mode = "present"
	elif package is not None:
		(stage / "package.json").write_bytes(package)
		node_mode = "npm-install"
		for name, selected_mode in locks:
			lock = deps_manifest(work, name)
			if lock is not None:
				(stage / name).write_bytes(lock)
				node_mode = selected_mode
				break
	(meta / "node").write_text(node_mode + "\n", encoding="ascii")

	python_mode = "none"
	requirements = deps_manifest(work, "requirements.txt")
	pyproject = deps_manifest(work, "pyproject.toml")
	project = None
	remaining = MAX_DEPS_REQUIREMENTS
	if pyproject is not None:
		try:
			import tomllib
			project = tomllib.loads(pyproject.decode("utf-8"))
		except (ImportError, ValueError, UnicodeError):
			log("stage-deps skipped=pyproject.toml reason=parse_failed")
	if requirements is not None:
		try:
			lines = requirements.decode("utf-8").splitlines()
		except UnicodeError:
			log("stage-deps skipped=requirements.txt reason=decode_failed")
		else:
			project_name = project.get("project", {}).get("name", "") if isinstance(project, dict) and isinstance(project.get("project"), dict) else ""
			filtered = deps_filter(lines, project_name if isinstance(project_name, str) else "", remaining)
			remaining -= len(filtered)
			(meta / "requirements.txt").write_text("\n".join(filtered) + "\n", encoding="utf-8")
			python_mode = "requirements"
	if pyproject is not None and project is not None:
		project_info = project.get("project", {})
		optional = project_info.get("optional-dependencies", {}) if isinstance(project_info, dict) else {}
		build_info = project.get("build-system", {})
		name = project_info.get("name", "") if isinstance(project_info, dict) else ""
		if not isinstance(name, str):
			name = ""
		for filename, values in (("build.txt", build_info.get("requires", []) if isinstance(build_info, dict) else []),
				("base.txt", project_info.get("dependencies", []) if isinstance(project_info, dict) else []),
				("dev.txt", optional.get("dev", []) if isinstance(optional, dict) else [])):
			filtered = deps_filter(values if isinstance(values, list) else [], name, remaining)
			remaining -= len(filtered)
			(meta / filename).write_text("\n".join(filtered) + "\n", encoding="utf-8")
		python_mode = "both" if python_mode == "requirements" else "pyproject"
	if (python_mode in ("pyproject", "both") and ("project" in project or "build-system" in project)
		or python_mode != "none" and deps_manifest(work, "setup.py") is not None):
		(meta / "source-install").touch()
	(meta / "python").write_text(python_mode + "\n", encoding="ascii")
	if (any(deps_manifest(work, name) is not None for name in ("pytest.ini", "conftest.py", "tests/conftest.py"))
		or isinstance(project, dict) and isinstance(project.get("tool"), dict)
		and isinstance(project["tool"].get("pytest"), dict) and "ini_options" in project["tool"]["pytest"]):
		(meta / "want-pytest").touch()
	log(f"stage-deps node={node_mode} python={python_mode}")
	stage_nested_node(work, stage)


# ---- Post-agent lockfile regeneration (issue #10862) ----
# The isolated executor runs these after the agent's turn, on a root prepared
# with --deps. Only a changed package.json and its existing lockfile are ever
# staged for the networked (proxy-only) resolver container, plus, for an npm
# project, the package.json of each in-project `file:` folder (issue #12515:
# a plain relative path inside the project, at most
# LOCKFILE_REGEN_MAX_LOCAL_FOLDERS, the project path plus the folder path
# within MAX_NESTED_NODE_DEPTH parts). .npmrc, .yarnrc*, source, link:,
# portal:, ../, absolute, tarball and Yarn/pnpm file: specs never are. Every
# report line is built here from fixed tokens; no container text is ever echoed.

LOCKFILE_REGEN_MODES = {"package-lock.json": "npm", "yarn.lock": "yarn", "pnpm-lock.yaml": "pnpm"}
LOCKFILE_REGEN_DEP_FIELDS = ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies", "overrides", "resolutions")
# Path forms only: a bare "~" would also match every npm tilde range (~1.2.3).
LOCKFILE_REGEN_LOCAL_PREFIXES = ("file:", "link:", "portal:", "./", "../", "/", "~/")
LOCKFILE_REGEN_STATUSES = ("resolved", "resolve_failed", "refresh_failed")
LOCKFILE_REGEN_CONTAINER_STATES = ("none", "ran", "timeout", "killed", "proxy_unavailable", "proxy_support_missing", "interrupted", "stage_failed")
# Container states after which a project that already wrote a terminal status
# file is still handed back (the batch stopped while a later project ran).
LOCKFILE_REGEN_PARTIAL_STATES = ("timeout", "killed", "interrupted")
# Skip reasons of a granted project whose manifest changed but that was not
# regenerated: reported as outcome=failed, so the implement step stops with
# BLOCKED instead of committing the manifest with a stale lockfile.
LOCKFILE_REGEN_GRANTED_FAILURES = ("project_limit", "handoff_rejected", "stage_failed")
# Plan skip reasons that never fail a granted project: an unparseable
# manifest is left to the workflow's changed-file syntax check and syntax
# repair (no resolver ran, so blaming lockfile regeneration would be wrong).
LOCKFILE_REGEN_SKIPS_NEVER_FAILED = ("manifest_invalid",)
# package.json fields besides LOCKFILE_REGEN_DEP_FIELDS that change what a
# lockfile records. A plan-skipped project whose edit leaves all of them
# (and pnpm-workspace.yaml) unchanged keeps a correct lockfile, so a granted
# one is reported skipped, not failed (for example a `scripts` edit).
LOCKFILE_REGEN_GRAPH_FIELDS = ("workspaces", "packageManager", "bundleDependencies", "bundledDependencies", "peerDependenciesMeta", "dependenciesMeta", "pnpm")
# package-lock.json also records the project's own name and version (top
# level and packages[""], or packages["<member>"] for a workspace member), so
# for npm a change to either is not dependency-neutral. yarn.lock and
# pnpm-lock.yaml do not record them.
LOCKFILE_REGEN_NPM_ROOT_FIELDS = ("name", "version")
# Verdicts of the host-side grant check (lockfile-regen-stage's GRANTED file).
LOCKFILE_REGEN_GRANT_VERDICTS = ("granted", "no_grant", "not_in_grant")
# Host-side file, next to PLAN, listing the exact lockfile paths the hand-off
# wrote back (one per line); the syntax-repair step allow-lists only these.
LOCKFILE_REGEN_HANDED_BACK = "lockfile-regen-handed-back.txt"
# Host-side file, next to PLAN, listing the exact project directory ("." for
# the root) of every outcome=failed report line, one per line. The report
# line's project= label is lossy (lockfile_regen_log_path), so the
# syntax-repair step decides rollbacks from these exact paths only. Both
# files are appended to (one repair turn can be a resume plus a fresh run on
# the same root); the consumer empties them after reading.
LOCKFILE_REGEN_FAILED_PROJECTS = "lockfile-regen-failed-projects.txt"
# npm error codes (E404, EINTEGRITY; yarn classic HTTP failures are mapped
# to E<status> in the container) and pnpm's ERR_PNPM_* codes.
LOCKFILE_REGEN_CODE_RE = re.compile(r"E[A-Z0-9]{2,20}|ERR_PNPM_[A-Z0-9_]{1,40}")
LOCKFILE_REGEN_MAX_PROJECTS = 1 + MAX_NESTED_NODE_PROJECTS
LOCKFILE_REGEN_MAX_NESTING = 64
# Changed package.json entries listed in one plan (the plan loader's bound).
LOCKFILE_REGEN_MAX_PLAN = 64
# Directory name parts the files_touched guard's normalize_path leaves
# unchanged, so the granted path is byte-for-byte the staged path.
LOCKFILE_REGEN_PART_RE = re.compile(r"[A-Za-z0-9._@+-]+")
LOCKFILE_REGEN_PNPM_PIN_RE = re.compile(r"pnpm@([0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4})(?:\+[A-Za-z0-9.:-]{1,200})?")
LOCKFILE_REGEN_SRI_RE = re.compile(r"sha(?:1|256|384|512)-[A-Za-z0-9+/]+={0,2}(?: sha(?:1|256|384|512)-[A-Za-z0-9+/]+={0,2})*")
LOCKFILE_REGEN_PNPM_VERSION_RE = re.compile(rb"^lockfileVersion:[ \t]*['\"]?([0-9][0-9.]*)['\"]?[ \t]*$", re.M)
# In-project `file:` folders one npm project may stage (issue #12515).
LOCKFILE_REGEN_MAX_LOCAL_FOLDERS = 16
# Names a staged folder's first path part may not use: the stage writes these
# next to the project's package.json.
LOCKFILE_REGEN_STAGE_RESERVED = frozenset(("mode", "pm-version", "resolve.log", "status", "error-code", "package.json",
	"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "node_modules"))
# Parts of a package-lock.json `packages` key a link entry may have.
LOCKFILE_REGEN_MAX_LINK_PARTS = 64


def lockfile_regen_log_path(path):
	"""A project path reduced to the report line's character set."""
	return re.sub(r"[^A-Za-z0-9._/-]", "_", str(path))[:200] or "_"


# Exact project paths of the failed lines the current hand-off printed.
lockfile_regen_failed_paths = []


def lockfile_regen_report(path, outcome, reason, refresh="none", code="", lock=""):
	if outcome == "failed":
		lockfile_regen_failed_paths.append(str(path))
	line = f"CODEX_ISOLATION lockfile_regen project={lockfile_regen_log_path(path)} outcome={outcome} reason={reason} refresh={refresh}"
	if code and LOCKFILE_REGEN_CODE_RE.fullmatch(code):
		line += f" code={code}"
	# Issue #12220: an ungranted dependency change names its lockfile
	# (additive field; the project= label is lossy).
	if lock:
		line += f" lock={lockfile_regen_log_path(lock)}"
	print(line)


def lockfile_regen_local_spec(value, depth=0):
	"""True when a dependency spec (or any nested override value) names a local path."""
	if depth > LOCKFILE_REGEN_MAX_NESTING:
		return True
	if isinstance(value, str):
		spec = value.strip().lower()
		return spec in (".", "..", "~") or spec.startswith(LOCKFILE_REGEN_LOCAL_PREFIXES)
	if isinstance(value, dict):
		return any(lockfile_regen_local_spec(item, depth + 1) for item in value.values())
	if isinstance(value, list):
		return any(lockfile_regen_local_spec(item, depth + 1) for item in value)
	return False


def lockfile_regen_local_strings(value, depth=0):
	"""Every local-path spec string in a dependency field (as written), or None when nested too deep.

	Walks VALUE the way lockfile_regen_local_spec does; None means the
	caller skips the project, as lockfile_regen_local_spec's True does.
	"""
	if depth > LOCKFILE_REGEN_MAX_NESTING:
		return None
	if isinstance(value, str):
		return [value] if lockfile_regen_local_spec(value, depth) else []
	if isinstance(value, (dict, list)):
		found = []
		for item in value.values() if isinstance(value, dict) else value:
			nested = lockfile_regen_local_strings(item, depth + 1)
			if nested is None:
				return None
			found.extend(nested)
		return found
	return []


def lockfile_regen_folder_shape_ok(folder):
	"""A plain relative folder path: no empty, `.` or `..` part, names LOCKFILE_REGEN_PART_RE allows."""
	if not isinstance(folder, str) or not folder or "\\" in folder:
		return False
	parts = folder.split("/")
	return (not any(part in ("", ".", "..") or not LOCKFILE_REGEN_PART_RE.fullmatch(part) for part in parts)
		and parts[0].lower() not in LOCKFILE_REGEN_STAGE_RESERVED)


def lockfile_regen_local_folder(work, project, spec, prep_roots):
	"""The folder an npm `file:` spec names, relative to PROJECT, or None (issue #12515).

	Accepted only for `file:` (lower case, as written) followed by a plain
	relative path to a real directory inside the project: no `..`, absolute
	or home path, no symlink in any part (walk_no_follow lstats every parent),
	no hidden, node_modules, credential-named or stage-reserved part, not
	under a prep root, and a regular, valid package.json (bounded no-follow
	read) without workspaces or local specs of its own. A tarball
	(`file:x.tgz`) is not a directory and is refused.
	"""
	if not isinstance(spec, str) or not spec.startswith("file:"):
		return None
	folder = spec[len("file:"):]
	if not lockfile_regen_folder_shape_ok(folder):
		return None
	full = lockfile_regen_rel(project, folder)
	if not lockfile_regen_project_ok(full) or under_prep_root(full, prep_roots):
		return None
	try:
		if not stat.S_ISDIR(walk_no_follow(work, full).lstat().st_mode):
			return None
	except (OSError, Rejected):
		return None
	parsed = lockfile_regen_parse(deps_manifest(work, lockfile_regen_rel(full, "package.json")))
	if parsed is None or "workspaces" in parsed:
		return None
	if any(lockfile_regen_local_spec(parsed.get(field)) for field in LOCKFILE_REGEN_DEP_FIELDS):
		return None
	return folder


def lockfile_regen_link_key_ok(key):
	"""A safe `node_modules/...` key of a package-lock.json `packages` table."""
	if not isinstance(key, str):
		return False
	parts = key.split("/")
	return (2 <= len(parts) <= LOCKFILE_REGEN_MAX_LINK_PARTS and parts[0] == "node_modules" and parts[-1] != "node_modules"
		and not any(part in ("", ".", "..") or not LOCKFILE_REGEN_PART_RE.fullmatch(part) for part in parts))


def lockfile_regen_link_entry(key, value, folders):
	"""True for a `packages` link entry to one of the staged FOLDERS (needs no integrity hash)."""
	return (bool(folders) and isinstance(value, dict) and value.get("link") is True
		and isinstance(value.get("resolved"), str) and value["resolved"] in folders and lockfile_regen_link_key_ok(key))


def lockfile_regen_project_ok(path):
	"""A project directory ("." for WORK) the phase may stage and write back to."""
	if path == ".":
		return True
	parts = PurePosixPath(path).parts
	return (readonly_allowed(path) and bool(parts) and len(parts) <= MAX_NESTED_NODE_DEPTH
		and not PurePosixPath(path).is_absolute()
		and not any(part.startswith(".") or part == "node_modules" or not LOCKFILE_REGEN_PART_RE.fullmatch(part) for part in parts))


def lockfile_regen_project_shape_ok(path):
	"""A project directory find_nested_node_projects would also consider.

	Wider than lockfile_regen_project_ok (any directory name characters): a
	changed project that fails only the name check is planned as
	path_unsupported instead of being dropped without a status line.
	"""
	if path == ".":
		return True
	parts = PurePosixPath(path).parts
	return (readonly_allowed(path) and bool(parts) and len(parts) <= MAX_NESTED_NODE_DEPTH
		and not PurePosixPath(path).is_absolute()
		and not any(part.startswith(".") or part == "node_modules" for part in parts)
		and not any(ord(char) < 0x20 or ord(char) == 0x7F for char in path))


def lockfile_regen_parse(data):
	"""The parsed (unfenced) package.json object, or None."""
	package = lockfile_regen_unfence(data)
	try:
		# utf-8-sig: a leading BOM is accepted, as npm and the changed-file
		# syntax check (json.load on bytes) accept it; only a manifest that
		# check also rejects is planned as manifest_invalid.
		parsed = json.loads(package.decode("utf-8-sig")) if package is not None else None
	except (ValueError, UnicodeError):
		return None
	return parsed if isinstance(parsed, dict) else None


def lockfile_regen_graph_view(parsed, mode=""):
	fields = LOCKFILE_REGEN_DEP_FIELDS + LOCKFILE_REGEN_GRAPH_FIELDS + (LOCKFILE_REGEN_NPM_ROOT_FIELDS if mode == "npm" else ())
	return {field: parsed.get(field) for field in fields}


def lockfile_regen_workspace_lock(work, entries, path):
	"""(lock, mode) of the workspace root that records project PATH, or None.

	A workspace member has no lockfile of its own; its dependencies live in
	the lockfile of the nearest ancestor that has one. That ancestor counts
	as its workspace root only when it declares workspaces (`workspaces` in
	its package.json, or a pnpm-workspace.yaml), so a granted root lockfile
	fails closed instead of being committed stale.
	"""
	if path == ".":
		return None
	parent = PurePosixPath(path).parent
	while True:
		ancestor = "." if str(parent) in ("", ".") else str(parent)
		for lock_name, _ in NESTED_NODE_LOCKS:
			rel = lockfile_regen_rel(ancestor, lock_name)
			if entries.get(rel, [""])[0] != "f":
				continue
			pnpm_workspace = lockfile_regen_rel(ancestor, "pnpm-workspace.yaml")
			if pnpm_workspace in entries or lockfile_regen_present(work, pnpm_workspace):
				return rel, LOCKFILE_REGEN_MODES[lock_name]
			parsed = lockfile_regen_parse(deps_manifest(work, lockfile_regen_rel(ancestor, "package.json")))
			if parsed is not None and "workspaces" in parsed:
				return rel, LOCKFILE_REGEN_MODES[lock_name]
			# The nearest lockfile belongs to a project without workspaces.
			return None
		if ancestor == ".":
			return None
		parent = parent.parent


def lockfile_regen_folder_owner(work, entries, path):
	"""(ancestor, lock) of the npm project whose package.json names PATH as a `file:` folder, or None.

	Issue #12515 review: an in-project `file:` folder has no lockfile of its
	own; its dependencies are recorded in the lockfile of the nearest
	ancestor that has one. That ancestor owns PATH only when it is an npm
	project whose dependency fields hold a `file:` spec resolving to PATH.
	Local specs nested too deep to read count as naming PATH (fail closed).
	"""
	if path == ".":
		return None
	parent = PurePosixPath(path).parent
	while True:
		ancestor = "." if str(parent) in ("", ".") else str(parent)
		for lock_name, _ in NESTED_NODE_LOCKS:
			rel = lockfile_regen_rel(ancestor, lock_name)
			if entries.get(rel, [""])[0] != "f":
				continue
			if LOCKFILE_REGEN_MODES[lock_name] != "npm":
				return None
			parsed = lockfile_regen_parse(deps_manifest(work, lockfile_regen_rel(ancestor, "package.json")))
			if parsed is None:
				return None
			for field in LOCKFILE_REGEN_DEP_FIELDS:
				found = lockfile_regen_local_strings(parsed.get(field))
				if found is None:
					return ancestor, rel
				for spec in found:
					if spec.startswith("file:") and posixpath.normpath(lockfile_regen_rel(ancestor, spec[len("file:"):])) == path:
						return ancestor, rel
			return None
		if ancestor == ".":
			return None
		parent = parent.parent


def lockfile_regen_baseline(host, name, entry):
	"""The pre-run package.json of HOST (the run's snapshot source), parsed.

	None unless HOST's file sha256 matches the MANIFEST entry (the exact file
	the agent started from). A matching file that parses is returned parsed;
	a matching file that is not valid JSON (issue #12220: the syntax-repair
	turn re-snapshots a broken edit) falls back to HOST's committed HEAD copy
	(lockfile_regen_head_baseline). A missing, unreadable, oversized or
	invalid HEAD copy returns None (callers fail closed).
	"""
	if host is None or entry[:1] != ["f"] or len(entry) < 2:
		return None
	data = deps_manifest(host, name)
	if data is None or hashlib.sha256(data).hexdigest() != entry[1]:
		return None
	parsed = lockfile_regen_parse(data)
	if parsed is None:
		# Issue #12220 review: HOST holds the exact snapshot file but it is not
		# valid JSON (the syntax-repair turn re-snapshots the main turn's broken
		# edit). Compare against HEAD's copy, the file the run started from, so
		# a dependency-neutral repair is not an ungranted dependency change. A
		# missing or invalid HEAD copy still returns None (callers fail closed).
		parsed = lockfile_regen_head_baseline(host, name)
	return parsed


def lockfile_regen_head_baseline(host, name):
	"""HOST's committed (HEAD) package.json NAME, parsed; None on any error."""
	try:
		data = subprocess.run(GIT_SAFE + ["cat-file", "blob", f"HEAD:{name}"], cwd=host, env=git_env(tempfile.gettempdir()),
			check=True, capture_output=True, timeout=60).stdout
	except (OSError, subprocess.SubprocessError):
		return None
	if len(data) > MAX_DEPS_MANIFEST_BYTES:
		return None
	return lockfile_regen_parse(data)


def lockfile_regen_rel(path, name):
	return name if path == "." else f"{path}/{name}"


def lockfile_regen_present(work, rel):
	"""True when REL exists in WORK (any file type), read without following symlinks."""
	try:
		walk_no_follow(work, rel).lstat()
	except (OSError, Rejected):
		return False
	return True


def lockfile_regen_unfence(data):
	"""Strip a full-file Markdown code fence from a manifest.

	Mirrors strip_full_file_fence in validate_changed_files_syntax.sh, which
	normalizes the committed package.json after this phase; the resolver must
	see the manifest that is committed. Anything else is returned unchanged.
	"""
	if data is None:
		return None
	try:
		raw = data.decode("utf-8")
	except UnicodeError:
		return data
	lines = raw.splitlines()
	non_blank = [index for index, line in enumerate(lines) if line.strip()]
	if len(non_blank) < 2:
		return data
	first, last = non_blank[0], non_blank[-1]
	if not lines[first].strip().startswith("```") or lines[last].strip() != "```":
		return data
	stripped = lines[first + 1 : last]
	text = "\n".join(stripped) + ("\n" if stripped and raw.endswith("\n") else "")
	return text.encode("utf-8")


def lockfile_regen_plan(work, manifest, out, host=None):
	"""List the Node projects whose package.json the agent changed.

	Compares every pre-run package.json entry of MANIFEST with WORK. Writes
	OUT as a JSON list of {"path", "lock", "mode", "skip"} and prints the
	lockfile path of every changed project that has one on stdout, one per
	line, for the host-side grant check; that includes projects skipped here
	(workspaces, file_dependency, yarn_berry_unsupported, manifest_invalid),
	so a granted one is reported failed instead of skipped. Reads file names
	and manifests only. An npm project whose local specs all name in-project
	`file:` folders (lockfile_regen_local_folder, at most
	LOCKFILE_REGEN_MAX_LOCAL_FOLDERS) is kept with "local_folders", the
	sorted folder paths relative to the project (issue #12515); any other
	local spec, or one in a Yarn or pnpm project, stays file_dependency. A
	changed manifest of such a folder (lockfile_regen_folder_owner) stays
	no_lockfile only when its owner is kept with the folder staged; else it
	is planned against the owner's lockfile as file_dependency, so a granted
	lockfile is reported failed instead of committed stale. HOST (optional) is the run's snapshot source: a
	skipped project whose dependency fields and pnpm-workspace.yaml match the
	pre-run package.json there gets "deps_unchanged": true (its lockfile is
	still correct, so the hand-off reports it skipped even when granted).
	A project whose directory name the grant guard cannot match byte for
	byte is listed as path_unsupported rather than dropped.
	"""
	data = load_manifest(manifest)
	entries = data["entries"]
	prep_roots = data["prep_roots"]
	planned = []
	kept = 0
	folder_members = []
	# The root project first, then subdirectory projects in path order.
	for name in sorted(entries, key=lambda item: (item != "package.json", item)):
		if PurePosixPath(name).name != "package.json" or entries[name][:1] != ["f"]:
			continue
		path = posixpath.dirname(name) or "."
		if not readonly_allowed(name) or under_prep_root(name, prep_roots) or not lockfile_regen_project_shape_ok(path):
			continue
		try:
			node = walk_no_follow(work, name)
			if current_state(node) == entries[name]:
				continue
		except (FileNotFoundError, NotADirectoryError, Rejected, OSError):
			continue
		if not stat.S_ISREG(node.lstat().st_mode):
			continue
		if len(planned) >= LOCKFILE_REGEN_MAX_PLAN:
			log(f"lockfile-regen-plan truncated_at={LOCKFILE_REGEN_MAX_PLAN}")
			break
		item = {"path": path, "lock": "", "mode": "", "skip": ""}
		planned.append(item)
		lock_data = None
		for lock_name, _ in NESTED_NODE_LOCKS:
			rel = lockfile_regen_rel(path, lock_name)
			if entries.get(rel, [""])[0] != "f":
				continue
			lock_data = deps_manifest(work, rel)
			if lock_data is not None:
				item["lock"], item["mode"] = rel, LOCKFILE_REGEN_MODES[lock_name]
				break
		if lock_data is None:
			owner = lockfile_regen_workspace_lock(work, entries, path)
			if owner is None:
				item["skip"] = "no_lockfile"
				folder_owner = lockfile_regen_folder_owner(work, entries, path)
				if folder_owner is not None:
					# Resolved after the loop: the owner may be planned later.
					folder_members.append((item, name, folder_owner))
				continue
			# A workspace member: its changes are recorded in the root
			# lockfile, which the phase does not regenerate (workspaces).
			item["lock"], item["mode"] = owner
			item["skip"] = "workspaces"
			member = lockfile_regen_parse(deps_manifest(work, name))
			if member is None:
				item["skip"] = "manifest_invalid"
				continue
			baseline = lockfile_regen_baseline(host, name, entries[name])
			if baseline is not None and lockfile_regen_graph_view(baseline, item["mode"]) == lockfile_regen_graph_view(member, item["mode"]):
				item["deps_unchanged"] = True
			continue
		parsed = lockfile_regen_parse(deps_manifest(work, name))
		if parsed is None:
			item["skip"] = "manifest_invalid"
			continue
		pnpm_workspace = lockfile_regen_rel(path, "pnpm-workspace.yaml")
		baseline = lockfile_regen_baseline(host, name, entries[name])
		if baseline is not None and lockfile_regen_graph_view(baseline, item["mode"]) == lockfile_regen_graph_view(parsed, item["mode"]):
			try:
				workspace_now = current_state(walk_no_follow(work, pnpm_workspace))
			except (FileNotFoundError, NotADirectoryError, Rejected, OSError):
				workspace_now = None
			if workspace_now == entries.get(pnpm_workspace):
				item["deps_unchanged"] = True
		if not lockfile_regen_project_ok(path):
			item["skip"] = "path_unsupported"
			continue
		# pnpm declares workspaces in pnpm-workspace.yaml, not package.json;
		# checked in the snapshot and in the edited work copy (the agent may
		# have just added it).
		if "workspaces" in parsed or pnpm_workspace in entries or lockfile_regen_present(work, pnpm_workspace):
			item["skip"] = "workspaces"
			continue
		local_specs = []
		for field in LOCKFILE_REGEN_DEP_FIELDS:
			found = lockfile_regen_local_strings(parsed.get(field))
			if found is None:
				local_specs = None
				break
			local_specs.extend(found)
		if local_specs is None or local_specs:
			folders = None
			if local_specs is not None and item["mode"] == "npm":
				folders = set()
				for spec in local_specs:
					folder = lockfile_regen_local_folder(work, path, spec, prep_roots)
					if folder is None:
						folders = None
						break
					folders.add(folder)
					if len(folders) > LOCKFILE_REGEN_MAX_LOCAL_FOLDERS:
						break
			if folders is None or len(folders) > LOCKFILE_REGEN_MAX_LOCAL_FOLDERS:
				item["skip"] = "file_dependency"
				continue
			item["local_folders"] = sorted(folders)
		if item["mode"] == "yarn" and b"__metadata:" in lock_data:
			item["skip"] = "yarn_berry_unsupported"
			continue
		# The project_limit cap is applied in lockfile-regen-stage, after the
		# grant check, so ungranted candidates never use up the slots.
		kept += 1
	for item, member_name, (owner_path, owner_lock) in folder_members:
		# Issue #12515 review: a changed `file:` folder manifest is recorded in
		# its owner's lockfile. It stays no_lockfile only when that owner is
		# regenerated here with the folder staged; otherwise it is planned
		# against the owner's lock as file_dependency, so a granted lockfile is
		# reported failed (BLOCKED) instead of being committed stale.
		relative = item["path"] if owner_path == "." else item["path"][len(owner_path) + 1:]
		member = lockfile_regen_parse(deps_manifest(work, member_name))
		baseline = lockfile_regen_baseline(host, member_name, entries[member_name]) if member is not None else None
		member_unchanged = baseline is not None and lockfile_regen_graph_view(baseline, "npm") == lockfile_regen_graph_view(member, "npm")
		owner_item = next((other for other in planned if other["path"] == owner_path and other["lock"] == owner_lock
			and not other["skip"] and relative in other.get("local_folders", ())), None)
		if owner_item is not None:
			# The owner's lockfile now depends on this folder's change, so an
			# ungranted owner is reported failed even when its own manifest
			# change was dependency-neutral.
			if not member_unchanged:
				owner_item.pop("deps_unchanged", None)
			continue
		item["lock"], item["mode"], item["skip"] = owner_lock, "npm", "file_dependency"
		# Lets the hand-off fail an ungranted owner lockfile too (issue #12220 rule).
		item["file_folder_member"] = True
		if member is None:
			item["skip"] = "manifest_invalid"
			continue
		if member_unchanged:
			item["deps_unchanged"] = True
	Path(out).write_text(json.dumps(planned), encoding="utf-8")
	for item in planned:
		if item["lock"]:
			print(item["lock"])
	log(f"lockfile-regen-plan changed={len(planned)} candidates={kept}")


def lockfile_regen_load_plan(plan):
	entries = json.loads(Path(plan).read_text(encoding="utf-8"))
	if not isinstance(entries, list):
		raise Rejected("lockfile plan is not a list")
	checked = []
	if len(entries) > LOCKFILE_REGEN_MAX_PLAN:
		raise Rejected("lockfile plan has too many entries")
	for item in entries:
		if not isinstance(item, dict) or not all(isinstance(item.get(key), str) for key in ("path", "lock", "mode", "skip")):
			raise Rejected("malformed lockfile plan entry")
		if "local_folders" in item:
			folders = item["local_folders"]
			if (not isinstance(folders, list) or len(folders) > LOCKFILE_REGEN_MAX_LOCAL_FOLDERS
				or not all(lockfile_regen_folder_shape_ok(folder) for folder in folders)):
				raise Rejected("malformed lockfile plan entry")
		checked.append(item)
	return checked


def lockfile_regen_stage(work, plan, granted, stage):
	"""Stage package.json, the lockfile and a mode file for every granted project.

	GRANTED holds one `<verdict> <lock path>` line per candidate (verdict
	`granted`, `no_grant` or `not_in_grant`), written by the host-side grant
	check. Ungranted candidates get that verdict as their skip reason; a
	project the plan already skipped keeps its reason and records the verdict
	as `grant`, so a granted one is reported failed. PLAN
	(host-side, outside STAGE) is updated in place with each staged index and
	is the only list the hand-off trusts. Prints the number staged. For an
	npm project with "local_folders" (issue #12515) each folder is checked
	again and only its package.json is staged at `<n>/<folder>/package.json`;
	when any folder fails, the project stages nothing (stage_failed).
	"""
	entries = lockfile_regen_load_plan(plan)
	verdicts = {}
	for line in Path(granted).read_text(encoding="utf-8").splitlines():
		verdict, _, lock = line.partition(" ")
		if verdict in LOCKFILE_REGEN_GRANT_VERDICTS and lock:
			verdicts[lock] = verdict
	meta = stage / ".codex-lock"
	meta.mkdir(parents=True, exist_ok=True)
	staged = 0
	for item in entries:
		if item["skip"]:
			if item["lock"]:
				item["grant"] = verdicts.get(item["lock"], "no_grant")
			continue
		verdict = verdicts.get(item["lock"], "no_grant")
		if verdict != "granted":
			item["skip"] = verdict
			continue
		lock_name = PurePosixPath(item["lock"]).name
		if (item["mode"] not in LOCKFILE_REGEN_MODES.values() or lock_name not in LOCKFILE_REGEN_MODES
			or LOCKFILE_REGEN_MODES[lock_name] != item["mode"] or not lockfile_regen_project_ok(item["path"])
			or item["lock"] != lockfile_regen_rel(item["path"], lock_name)):
			item["skip"] = "handoff_rejected"
			continue
		if staged >= LOCKFILE_REGEN_MAX_PROJECTS:
			item["skip"] = "project_limit"
			continue
		package = lockfile_regen_unfence(deps_manifest(work, lockfile_regen_rel(item["path"], "package.json")))
		lock_data = deps_manifest(work, item["lock"])
		if package is None or lock_data is None:
			item["skip"] = "stage_failed"
			continue
		folder_files = []
		for folder in item.get("local_folders", []):
			# The plan already checked each folder against the manifest's prep
			# roots, which do not change before the hand-off; re-check the rest
			# (a folder replaced by a symlink after planning is refused).
			folder_package = None
			if item["mode"] == "npm" and lockfile_regen_local_folder(work, item["path"], "file:" + folder, ()) == folder:
				folder_package = lockfile_regen_unfence(deps_manifest(work, lockfile_regen_rel(lockfile_regen_rel(item["path"], folder), "package.json")))
			if folder_package is None:
				folder_files = None
				break
			folder_files.append((folder, folder_package))
		if folder_files is None:
			item["skip"] = "stage_failed"
			continue
		pnpm_pin = None
		if item["mode"] == "pnpm":
			try:
				manager = json.loads(package.decode("utf-8-sig")).get("packageManager")
			except (ValueError, UnicodeError, AttributeError):
				manager = None
			pnpm_pin = LOCKFILE_REGEN_PNPM_PIN_RE.fullmatch(manager) if isinstance(manager, str) else None
		target = meta / str(staged)
		target.mkdir(parents=True)
		(target / "package.json").write_bytes(package)
		(target / lock_name).write_bytes(lock_data)
		(target / "mode").write_text(item["mode"] + "\n", encoding="ascii")
		if pnpm_pin:
			(target / "pm-version").write_text(pnpm_pin.group(1) + "\n", encoding="ascii")
		for folder, folder_package in folder_files:
			(target / folder).mkdir(parents=True, exist_ok=True)
			(target / folder / "package.json").write_bytes(folder_package)
		item["index"] = staged
		staged += 1
	Path(plan).write_text(json.dumps(entries), encoding="utf-8")
	log(f"lockfile-regen-stage staged={staged}")
	print(staged)


def lockfile_regen_read_token(stage, name, pattern):
	data = deps_manifest(stage, name)
	if data is None or len(data) > 256:
		return ""
	try:
		value = data.decode("ascii").strip()
	except UnicodeError:
		return ""
	return value if pattern.fullmatch(value) else ""


def lockfile_regen_valid_lock(mode, data, local_folders=()):
	"""Return "" for a usable regenerated lockfile, else the failure reason.

	LOCAL_FOLDERS (issue #12515) are the project's staged `file:` folders,
	from the host-side plan: a `packages` link entry to one of them
	(`link: true`, `resolved` equal to the folder, a safe node_modules key)
	needs no integrity hash. A folder entry (key equal to the folder) without
	`resolved` already needs none. Every other entry keeps the hash rule.
	"""
	folders = frozenset(local_folders)
	try:
		text = data.decode("utf-8")
	except UnicodeError:
		return "lockfile_invalid"
	if not text.strip():
		return "lockfile_invalid"
	if mode == "yarn":
		# Classic yarn only (Berry is skipped in the plan).
		return "" if "# yarn lockfile v1" in text else "lockfile_invalid"
	if mode == "pnpm":
		return "" if LOCKFILE_REGEN_PNPM_VERSION_RE.search(data) else "lockfile_invalid"
	if mode != "npm":
		return "lockfile_invalid"
	try:
		parsed = json.loads(text)
	except ValueError:
		return "lockfile_invalid"
	if not isinstance(parsed, dict) or type(parsed.get("lockfileVersion")) is not int:
		return "lockfile_invalid"

	def entries_ok(table, depth=0, keyed=False):
		if depth > LOCKFILE_REGEN_MAX_NESTING:
			return False
		if not isinstance(table, dict):
			return True
		for key, value in table.items():
			if not isinstance(value, dict):
				continue
			integrity = value.get("integrity")
			# Only the top-level `packages` table holds link entries.
			exempt = keyed and lockfile_regen_link_entry(key, value, folders)
			if not exempt and "resolved" in value and not (isinstance(integrity, str) and LOCKFILE_REGEN_SRI_RE.fullmatch(integrity)):
				return False
			if not entries_ok(value.get("dependencies"), depth + 1):
				return False
		return True

	packages = parsed.get("packages")
	if (packages is not None or parsed["lockfileVersion"] >= 2) and not isinstance(packages, dict):
		return "lockfile_invalid"
	if not entries_ok(packages, keyed=True) or (parsed["lockfileVersion"] == 1 and not entries_ok(parsed.get("dependencies"))):
		return "integrity_missing"
	return ""


def lockfile_regen_write(work, rel, data):
	"""Atomically replace WORK/REL, an existing regular file, keeping its mode."""
	target = walk_no_follow(work, rel)
	info = target.lstat()
	if not stat.S_ISREG(info.st_mode):
		raise Rejected("lockfile target is not a regular file")
	handle, temp = tempfile.mkstemp(dir=target.parent, prefix=".codex-lock-")
	try:
		with os.fdopen(handle, "wb") as sink:
			sink.write(data)
		os.chmod(temp, 0o755 if info.st_mode & 0o111 else 0o644)
		os.replace(temp, target)
	except BaseException:
		if os.path.lexists(temp):
			os.unlink(temp)
		raise


def lockfile_regen_refresh(stage, work, index, path, prep_roots, folder=""):
	"""Move the stage's node_modules into WORK as a prep root; returns the refresh token.

	FOLDER (issue #12515) names a staged `file:` folder of the project: its
	own node_modules, when the stage has one, moves to
	`<path>/<folder>/node_modules` under the same rules; a missing one returns
	"none" (the normal case: npm hoists to the project's node_modules).
	"""
	inner = f"{folder}/node_modules" if folder else "node_modules"
	try:
		source = walk_no_follow(stage, f".codex-lock/{index}/{inner}")
		source_info = source.lstat()
	except FileNotFoundError:
		return "none" if folder else "failed"
	except (NotADirectoryError, Rejected, OSError):
		return "failed"
	if not stat.S_ISDIR(source_info.st_mode):
		return "failed"
	name = lockfile_regen_rel(path, inner)
	try:
		target = walk_no_follow(work, name)
		try:
			target_info = target.lstat()
		except FileNotFoundError:
			target_info = None
		if target_info is not None:
			if not under_prep_root(name, prep_roots):
				return "skipped"
			if stat.S_ISDIR(target_info.st_mode):
				shutil.rmtree(target)
			else:
				target.unlink()
		os.rename(source, target)
	except (FileNotFoundError, NotADirectoryError, Rejected, OSError):
		return "failed"
	if not under_prep_root(name, prep_roots):
		prep_roots.append(name)
	return "ok"


def lockfile_regen_relink(work, path, lock_data, local_folders):
	"""Point every validated `file:` folder link of the moved-in node_modules at the WORK folder.

	The refresh ran in the stage, where the folders hold only a package.json,
	so a link (or an install-links copy of that stub) is replaced by a
	relative symlink to the folder of the work copy (issue #12515). Only the
	link entries lockfile_regen_link_entry accepts are touched, all under the
	project's node_modules prep root, through no-follow parents; the work-copy
	folders are never written. Returns "ok" or "failed".
	"""
	folders = frozenset(local_folders)
	try:
		packages = json.loads(lock_data.decode("utf-8")).get("packages")
	except (ValueError, UnicodeError, AttributeError):
		return "failed"
	if not isinstance(packages, dict):
		return "ok"
	try:
		for key, value in packages.items():
			if not lockfile_regen_link_entry(key, value, folders):
				continue
			target = posixpath.relpath(value["resolved"], posixpath.dirname(key))
			# The project's node_modules (the prep root just moved in) must be a
			# real directory; missing parents below it are created, and an
			# existing one must be a real directory too (never followed).
			node = walk_no_follow(work, lockfile_regen_rel(path, "node_modules"))
			if not stat.S_ISDIR(node.lstat().st_mode):
				raise Rejected("node_modules is not a directory")
			parts = key.split("/")
			for part in parts[1:-1]:
				node = node / part
				try:
					if not stat.S_ISDIR(node.lstat().st_mode):
						raise Rejected("non-directory link parent")
				except FileNotFoundError:
					node.mkdir()
			node = node / parts[-1]
			try:
				info = node.lstat()
			except FileNotFoundError:
				info = None
			if info is not None:
				if stat.S_ISLNK(info.st_mode) and os.readlink(node) == target:
					continue
				if stat.S_ISDIR(info.st_mode):
					shutil.rmtree(node)
				else:
					node.unlink()
			os.symlink(target, node)
	except (OSError, Rejected):
		return "failed"
	return "ok"


def lockfile_regen_handoff(stage, work, plan, manifest, container, granted=None):
	"""Hand regenerated lockfiles and node_modules back into WORK; print one report line per project.

	PLAN is the host-side list lockfile-regen-stage updated; the resolver
	container could write STAGE, so only bounded no-follow reads are taken
	from it, and only the error code token is reported. CONTAINER is the
	host's verdict on the container run (LOCKFILE_REGEN_CONTAINER_STATES).
	The exact lockfile paths written back are listed in
	LOCKFILE_REGEN_HANDED_BACK next to PLAN. GRANTED (optional) is the
	host's grant-check output: after stage_failed, when the stage never
	recorded verdicts in PLAN, only `granted` projects are reported failed.
	"""
	container = str(container)
	if container not in LOCKFILE_REGEN_CONTAINER_STATES:
		raise Rejected("unknown container state")
	entries = lockfile_regen_load_plan(plan)
	verdicts = None
	if container == "stage_failed" and granted is not None and Path(granted).is_file() and not Path(granted).is_symlink():
		verdicts = {}
		for line in Path(granted).read_text(encoding="utf-8").splitlines():
			verdict, _, lock = line.partition(" ")
			if verdict in LOCKFILE_REGEN_GRANT_VERDICTS and lock:
				verdicts[lock] = verdict
	data = load_manifest(manifest)
	prep_roots = data["prep_roots"]
	roots_before = list(prep_roots)
	handed_back = []
	lockfile_regen_failed_paths.clear()
	try:
		for item in entries:
			path = item["path"]
			if container == "stage_failed" and verdicts is not None and item["lock"] and "grant" not in item and "index" not in item:
				# The stage never recorded the grant: use the host's verdicts.
				verdict = verdicts.get(item["lock"], "no_grant")
				if item["skip"]:
					item["grant"] = verdict
				elif verdict != "granted":
					item["skip"] = verdict
			# A skip the lockfile does not depend on (unchanged dependency
			# fields, or an invalid manifest left to syntax repair) never fails.
			exempt = item["skip"] in LOCKFILE_REGEN_SKIPS_NEVER_FAILED or item.get("deps_unchanged") is True
			if item["skip"]:
				if item["skip"] in LOCKFILE_REGEN_GRANTED_FAILURES or (item.get("grant") == "granted" and not exempt):
					# A granted lockfile whose changed manifest was not
					# regenerated, also for a project the plan cannot regenerate
					# (workspaces, file:, Yarn Berry, invalid manifest): failed,
					# so the implement step stops with BLOCKED.
					lockfile_regen_report(path, "failed", item["skip"])
				elif item["skip"] in ("no_grant", "not_in_grant") and item["lock"] and not exempt:
					# Issue #12220: an ungranted lockfile whose manifest's
					# dependency fields changed (deps_unchanged is not set) is
					# now stale: failed, naming the lockfile, so the implement
					# step stops with BLOCKED instead of committing it. A
					# dependency-neutral change stays skipped below.
					lockfile_regen_report(path, "failed", item["skip"], lock=item["lock"])
				elif (item.get("file_folder_member") is True and item.get("grant") in ("no_grant", "not_in_grant")
					and item["lock"] and not exempt):
					# Issue #12515 review: a `file:` folder manifest whose
					# dependency fields changed makes its owner's ungranted
					# lockfile stale: failed, naming the lockfile, as above.
					lockfile_regen_report(path, "failed", item["grant"], lock=item["lock"])
				elif (container in ("interrupted", "stage_failed") and item["lock"] and "grant" not in item
					and item["skip"] not in LOCKFILE_REGEN_GRANT_VERDICTS and not exempt):
					# The grant was never recorded (interrupted turn, failed
					# stage): fail closed.
					lockfile_regen_report(path, "failed", container)
				else:
					lockfile_regen_report(path, "skipped", item["skip"])
				continue
			index = item.get("index")
			if type(index) is not int or not 0 <= index < LOCKFILE_REGEN_MAX_PROJECTS:
				reason = container if container in ("stage_failed", "interrupted") else "handoff_rejected"
				lockfile_regen_report(path, "failed", reason)
				continue
			if container != "ran" and container not in LOCKFILE_REGEN_PARTIAL_STATES:
				lockfile_regen_report(path, "failed", container)
				continue
			code = lockfile_regen_read_token(stage, f".codex-lock/{index}/error-code", LOCKFILE_REGEN_CODE_RE)
			status = lockfile_regen_read_token(stage, f".codex-lock/{index}/status", re.compile("|".join(LOCKFILE_REGEN_STATUSES)))
			# A batch that stopped early still hands back every project that
			# finished before it stopped; the rest report the container state.
			if container != "ran" and status not in ("resolved", "refresh_failed"):
				lockfile_regen_report(path, "failed", container)
				continue
			if status not in ("resolved", "refresh_failed"):
				lockfile_regen_report(path, "failed", "resolve_failed", code=code)
				continue
			if status == "refresh_failed":
				# The package manager's own frozen install rejected the new
				# lockfile (for example EINTEGRITY): never hand it back as ok.
				lockfile_regen_report(path, "failed", "refresh_failed", code=code)
				continue
			lock_name = PurePosixPath(item["lock"]).name
			if (not lockfile_regen_project_ok(path) or lock_name not in LOCKFILE_REGEN_MODES
				or item["lock"] != lockfile_regen_rel(path, lock_name) or data["entries"].get(item["lock"], [""])[0] != "f"):
				lockfile_regen_report(path, "failed", "handoff_rejected")
				continue
			lock_data = deps_manifest(stage, f".codex-lock/{index}/{lock_name}")
			local_folders = item.get("local_folders", []) if item["mode"] == "npm" else []
			reason = "lockfile_invalid" if lock_data is None else lockfile_regen_valid_lock(item["mode"], lock_data, local_folders)
			if not reason and item["mode"] == "pnpm":
				# Never rewrite a pnpm lockfile to a format the project's pnpm cannot read.
				before = deps_manifest(work, item["lock"]) or b""
				old_version = LOCKFILE_REGEN_PNPM_VERSION_RE.search(before)
				new_version = LOCKFILE_REGEN_PNPM_VERSION_RE.search(lock_data)
				if old_version and (not new_version or new_version.group(1) != old_version.group(1)):
					reason = "lockfile_version_changed"
			if reason:
				lockfile_regen_report(path, "failed", reason, code=code)
				continue
			try:
				lockfile_regen_write(work, item["lock"], lock_data)
			except (FileNotFoundError, NotADirectoryError, Rejected, OSError):
				lockfile_regen_report(path, "failed", "handoff_rejected")
				continue
			handed_back.append(item["lock"])
			refresh = lockfile_regen_refresh(stage, work, index, path, prep_roots)
			if local_folders:
				# Issue #12515: links at the work-copy folders, then each
				# folder's own node_modules (when npm did not hoist it).
				if refresh == "ok" and lockfile_regen_relink(work, path, lock_data, local_folders) != "ok":
					refresh = "failed"
				for folder in local_folders:
					folder_refresh = lockfile_regen_refresh(stage, work, index, path, prep_roots, folder)
					if folder_refresh == "failed":
						refresh = "failed"
					elif folder_refresh == "skipped" and refresh == "ok":
						# An existing folder node_modules that is not a prep root
						# is left alone, as for the project's own node_modules.
						refresh = "skipped"
			lockfile_regen_report(path, "ok", "resolved", refresh=refresh)
	finally:
		# Record a moved-in node_modules as a prep root even if a later
		# project raised.
		if prep_roots != roots_before:
			manifest.write_text(json.dumps(data), encoding="utf-8")
		# Appended, never truncated here: the consumer empties both files.
		with open(Path(plan).with_name(LOCKFILE_REGEN_HANDED_BACK), "a", encoding="utf-8") as sink:
			sink.write("".join(f"{lock}\n" for lock in handed_back))
		with open(Path(plan).with_name(LOCKFILE_REGEN_FAILED_PROJECTS), "a", encoding="utf-8") as sink:
			sink.write("".join(f"{failed}\n" for failed in lockfile_regen_failed_paths))
	log(f"lockfile-regen-handoff projects={len(entries)} container={container}")


def host_matches(host_path, expected):
	try:
		info = host_path.lstat()
	except FileNotFoundError:
		return expected is None
	if expected is None:
		return False
	kind = expected[0]
	if kind == "d":
		return stat.S_ISDIR(info.st_mode)
	if kind == "l":
		return stat.S_ISLNK(info.st_mode) and os.readlink(host_path) == expected[1]
	if kind == "f":
		return stat.S_ISREG(info.st_mode) and list(hash_regular(host_path)) == expected[1:]
	return False


def transfer(host, dest, manifest):
	data = load_manifest(manifest)
	entries = data["entries"]
	prep_roots = data["prep_roots"]
	results = copy_tree_state(dest, prep_roots)
	for name in sorted(HIDDEN_NAMES):
		if (dest / name).exists() or (dest / name).is_symlink():
			log(f"transfer ignored={name} reason=hidden")
	writes = []
	deletes = {}
	rmdirs = []
	total = 0
	# #12484: no result is written into (or deleted from) the App read-token folder.
	app_read_dir = gh_app_read_token_dir()
	if app_read_dir is not None and gh_app_read_relation(host, app_read_dir) == "inside":
		raise Rejected("workdir reaches the App read-token folder")
	app_read_ignored = 0
	for name in sorted(set(entries) | set(results)):
		if has_git_part(name) or under_prep_root(name, prep_roots):
			continue
		if app_read_dir is not None and gh_app_read_relation(os.path.join(host, name), app_read_dir) == "inside":
			app_read_ignored += 1
			continue
		if not readonly_allowed(name) and not dotfile_only(name) and not env_template_only(name):
			# Only a scoped project dotfile (or a tracked env template,
			# #11542) can be filtered and still be in the manifest. When the
			# scope changed between snapshot and transfer, its missing result
			# must not delete the host file (#10863).
			continue
		old = entries.get(name)
		new = results.get(name)
		if old == new:
			continue
		if not safe_name(name):
			raise Rejected("unsafe result path")
		if new is not None and new[0] == "l":
			raise Rejected(f"symlink result is not transferred: {name}")
		if new is not None and new[0] == "x":
			raise Rejected(f"special file result is not transferred: {name}")
		if new is not None and new[0] == "d" and dotfile_only(name):
			# #10863: a directory at a scoped dotfile path is a non-regular
			# result, not a deletion of the host file.
			log(f"dotfile_rejected path={log_field(name)} reason=not_regular")
			raise Rejected(f"dotfile result is not a regular file: {name}")
		if new is not None and new[0] == "f" and dotfile_only(name) and (dest / name).lstat().st_size > PROJECT_DOTFILE_MAX_BYTES:
			# Bound the staging copy at the dotfile cap (#10863).
			log(f"dotfile_rejected path={log_field(name)} reason=too_large")
			raise Rejected(f"dotfile content not allowed: {name}")
		if not dotfile_only(name) and env_template_only(name):
			# #11542: every tracked template is visible, but only an exact
			# path in the run's scope may change (edit, deletion or new file).
			template_reason = None
			if name not in ENV_TEMPLATE_WRITE_PATHS:
				template_reason = "env_template_out_of_scope"
			elif name not in env_template_tracked_paths():
				# Only a template the host git index tracks may change; a
				# scoped but untracked path is never created or written.
				template_reason = "untracked"
			elif new is not None and new[0] == "d":
				template_reason = "not_regular"
			elif new is not None and new[0] == "f" and (dest / name).lstat().st_size > ENV_TEMPLATE_MAX_BYTES:
				template_reason = "env_template_too_large"
			if template_reason is not None:
				log(f"env_template_rejected path={log_field(name)} reason={template_reason}")
				raise Rejected(f"env template change not allowed: {name}")
		if old is not None and old[0] == "d":
			# A removed directory (or one replaced by a file): its children
			# are handled as their own entries; the directory itself is
			# removed once it is empty.
			rmdirs.append(name)
		elif old is not None and (new is None or new[0] == "d"):
			deletes[name] = old
			if old[0] == "l":
				# Diagnostics only (#9940, Refs #9937): record which tracked
				# symlink a transfer deletes, before any later check can
				# reject the transfer. Behaviour is unchanged.
				log(
					f"transfer_symlink_delete path={log_field(name)} target={log_field(old[1])} "
					f"target_hidden={'true' if symlink_target_hidden(name, old[1]) else 'false'}"
				)
		if new is not None and new[0] == "f":
			writes.append((name, old, new))
			total += (dest / name).lstat().st_size
	if len(writes) + len(deletes) > MAX_TRANSFER_FILES or total > MAX_TRANSFER_TOTAL:
		raise Rejected(f"transfer limit exceeded (files={len(writes) + len(deletes)} bytes={total})")
	# Every precondition is checked before the first host write: host paths
	# still match the manifest, parents are real directories (or are being
	# replaced), and a new file never lands on an existing host path.
	for name, old in deletes.items():
		if not host_matches(walk_no_follow(host, name), old):
			raise Rejected(f"host path changed since snapshot: {name}")
	removed = set(deletes) | set(rmdirs)
	for name, old, _new in writes:
		parts = PurePosixPath(name).parts
		node = host
		for index in range(len(parts) - 1):
			node = node / parts[index]
			parent = "/".join(parts[: index + 1])
			try:
				info = node.lstat()
			except FileNotFoundError:
				break
			if parent in deletes:
				break
			if not stat.S_ISDIR(info.st_mode):
				raise Rejected(f"result parent is not a host directory: {name}")
		target = host / name
		if old is None and dotfile_only(name) and (target.exists() or target.is_symlink()):
			# The host file was hidden at snapshot (it failed the content
			# check, or is not a regular file): never overwrite it (#10863).
			log(f"dotfile_rejected path={log_field(name)} reason=hidden_on_host")
			raise Rejected(f"dotfile hidden on host: {name}")
		if old is None and not dotfile_only(name) and env_template_only(name) and (target.exists() or target.is_symlink()):
			# A host template hidden at snapshot (untracked, credential-shaped,
			# not regular): never overwrite it (#11542).
			log(f"env_template_rejected path={log_field(name)} reason=hidden_on_host")
			raise Rejected(f"env template hidden on host: {name}")
		if old is not None and old[0] == "d":
			if not (target.is_dir() and not target.is_symlink()):
				raise Rejected(f"host path changed since snapshot: {name}")
			continue
		if old is None and any(name.startswith(prefix + "/") for prefix in removed):
			if target.exists() or target.is_symlink():
				raise Rejected(f"new result conflicts with host path: {name}")
			continue
		if not host_matches(target, old):
			raise Rejected(f"host path changed since snapshot: {name}")
	for name in rmdirs:
		path = host / name
		if any(f"{name}/{child}" not in removed for child in os.listdir(path)):
			raise Rejected(f"directory contains host-only files: {name}")
	# Stage and hash every replacement and back up every original before the
	# first mutation. A later I/O failure restores all paths touched so far.
	with tempfile.TemporaryDirectory(prefix=".codex-isolated-transfer-", dir=host) as staged_root:
		staged = Path(staged_root)
		originals = {name: entries[name] for name in removed | {name for name, _, _ in writes} if name in entries}
		for name, old in originals.items():
			if old[0] == "f":
				backup_digest, _backup_size, backup_mode = copy_regular(host / name, staged / "before" / name, (host / name).lstat(), MAX_WORKSPACE_FILE)
				if [backup_digest, backup_mode] != old[1:]:
					raise Rejected(f"host path changed during backup: {name}")
		for name, _old, new in writes:
			digest, _size, mode = copy_regular(dest / name, staged / "after" / name, (dest / name).lstat(), MAX_WORKSPACE_FILE)
			if [digest, mode] != new[1:]:
				raise Rejected(f"result changed during transfer: {name}")
			if dotfile_only(name):
				# #10863: the content check runs on the staged bytes, before
				# the first host write, so a rejection changes no host file.
				dotfile_reason = npmrc_bytes_verdict(staged / "after" / name)
				if dotfile_reason is not None:
					log(f"dotfile_rejected path={log_field(name)} reason={log_field(dotfile_reason)}")
					raise Rejected(f"dotfile content not allowed: {name}")
			elif env_template_only(name):
				# #11542: the credential check runs on the staged bytes,
				# before the first host write, so a refusal changes no host file.
				template_reason = env_template_bytes_verdict(staged / "after" / name)
				if template_reason is not None:
					log(f"env_template_rejected path={log_field(name)} reason={log_field(template_reason)}")
					raise Rejected(f"env template content not allowed: {name}")
		changed = []
		written = 0
		try:
			for name in sorted(deletes, key=lambda item: item.count("/"), reverse=True):
				(host / name).unlink()
				changed.append(name)
			for name in sorted(rmdirs, key=lambda item: item.count("/"), reverse=True):
				(host / name).rmdir()
				changed.append(name)
			for name, _old, _new in writes:
				target = host / name
				missing_parents = []
				parent_path = target.parent
				while parent_path != host and (str(parent_path.relative_to(host)) in deletes or not parent_path.exists()):
					missing_parents.append(parent_path)
					parent_path = parent_path.parent
				changed.extend(str(parent.relative_to(host)) for parent in reversed(missing_parents))
				target.parent.mkdir(parents=True, exist_ok=True)
				os.replace(staged / "after" / name, target)
				changed.append(name)
				written += 1
		except (OSError, Rejected):
			try:
				for name in sorted(set(changed), key=lambda item: item.count("/"), reverse=True):
					path = host / name
					if path.is_dir() and not path.is_symlink():
						path.rmdir()
					elif path.exists() or path.is_symlink():
						path.unlink()
				for name in sorted(set(changed), key=lambda item: item.count("/")):
					old = originals.get(name)
					if old is None:
						continue
					path = host / name
					path.parent.mkdir(parents=True, exist_ok=True)
					if old[0] == "d":
						path.mkdir(exist_ok=True)
					elif old[0] == "l":
						path.symlink_to(old[1])
					else:
						os.replace(staged / "before" / name, path)
			except OSError as exc:
				raise Rejected(f"transfer rollback failed: {type(exc).__name__}") from exc
			raise
	log(f"transfer written={written} deleted={len(deletes)} removed_dirs={len(rmdirs)} bytes={total}")
	if app_read_ignored:
		log(f"transfer ignored=gh_app_read_dir count={app_read_ignored}")


def remove_node(path):
	if path.is_dir() and not path.is_symlink():
		shutil.rmtree(path, ignore_errors=True)
	elif path.exists() or path.is_symlink():
		path.unlink()


def seed_git_tree_entries(treeish, host, dest, env, *, readonly_limit_only=False):
	"""Return (index entries, blob ids) for the allowed blobs of TREEISH in HOST.

	Applies the read-only snapshot filter (readonly_allowed) and the size
	limits, so a filtered path never becomes readable through `git show`.
	With readonly_limit_only every blob is held to MAX_READONLY_FILE; the
	larger workspace limit applies only to HEAD files present in DEST.
	"""
	ls_tree = subprocess.run(GIT_SAFE + ["ls-tree", "-rz", "--full-tree", treeish], cwd=host, env=env, check=True, capture_output=True).stdout
	index_entries = []
	blob_ids = set()
	eligible = []
	for record in ls_tree.split(b"\0"):
		if not record:
			continue
		meta, path = record.split(b"\t", 1)
		mode, kind, oid = meta.split(b" ")
		name = path.decode("utf-8")
		if kind != b"blob" or mode not in (b"100644", b"100755") or not readonly_allowed(name):
			continue
		eligible.append((mode, oid, path, name))
	blob_sizes = {}
	if eligible:
		blob_input = b"\n".join(sorted({oid for _mode, oid, _path, _name in eligible})) + b"\n"
		blob_metadata = subprocess.run(GIT_SAFE + ["cat-file", "--batch-check=%(objectname) %(objecttype) %(objectsize)"], cwd=host, env=env, input=blob_input, check=True, capture_output=True).stdout
		for line in blob_metadata.splitlines():
			object_id, object_type, object_size = line.split()
			if object_type != b"blob":
				raise Rejected("non-blob in synthetic Git tree")
			blob_sizes[object_id] = int(object_size)
	readonly_total = 0
	for mode, oid, path, name in eligible:
		if readonly_limit_only:
			limit = MAX_READONLY_FILE
		else:
			limit = MAX_READONLY_FILE if (dest / name).is_dir() or not (dest / name).exists() else MAX_WORKSPACE_FILE
		if blob_sizes[oid] > limit:
			continue
		index_entries.append(mode + b" " + oid + b"\t" + path + b"\0")
		blob_ids.add(oid)
		if readonly_limit_only:
			# Same totals as snapshot-readonly; the caller drops the tree.
			readonly_total += blob_sizes[oid]
			if len(index_entries) > MAX_READONLY_FILES or readonly_total > MAX_READONLY_TOTAL:
				raise Rejected("tree exceeds read-only snapshot limits")
	return index_entries, blob_ids


def seed_git(host, dest, base_ref=""):
	home = Path(tempfile.mkdtemp(prefix="codex-isolated-git-"))
	try:
		env = git_env(home)
		try:
			tree = subprocess.run(GIT_SAFE + ["rev-parse", "--verify", "HEAD^{tree}"], cwd=host, env=env, check=True, capture_output=True, text=True).stdout.strip()
		except (OSError, subprocess.CalledProcessError):
			log("seed-git outcome=skipped reason=no_head")
			return
		if not tree or not all(c in "0123456789abcdef" for c in tree):
			log("seed-git outcome=skipped reason=bad_tree")
			return
		base_commit = ""
		base_state = "none"
		if base_ref:
			try:
				base_commit = subprocess.run(
					GIT_SAFE + ["rev-parse", "--verify", "--end-of-options", f"{base_ref}^{{commit}}"],
					cwd=host, env=env, check=True, capture_output=True, text=True,
				).stdout.strip()
			except (OSError, subprocess.CalledProcessError):
				base_commit = ""
			if not base_commit or not all(c in "0123456789abcdef" for c in base_commit):
				base_commit = ""
				base_state = "unresolved"
		# HEAD may contain tracked credentials excluded from the snapshot.
		# Construct a fresh index/tree from allowed blobs only, rather than
		# packing HEAD (which would make filtered files readable via git show).
		index_entries, blob_ids = seed_git_tree_entries("HEAD", host, dest, env)
		base_index_entries = []
		if base_commit:
			# The base is optional: any failure leaves it out, never HEAD.
			try:
				base_index_entries, base_blob_ids = seed_git_tree_entries(base_commit, host, dest, env, readonly_limit_only=True)
				blob_ids |= base_blob_ids
			except (OSError, subprocess.CalledProcessError, Rejected, ValueError) as exc:
				log(f"seed-git base_skipped reason={type(exc).__name__}")
				base_commit, base_index_entries, base_state = "", [], "unresolved"
		pack = home / "objects.pack"
		with open(pack, "wb") as sink:
			objects = b"\n".join(sorted(blob_ids)) + b"\n" if blob_ids else b""
			subprocess.run(GIT_SAFE + ["pack-objects", "--stdout", "-q"], cwd=host, env=env, input=objects, stdout=sink, check=True)
		local = dict(env)
		local.pop("GIT_INDEX_FILE", None)
		local.pop("GIT_COMMON_DIR", None)
		local.pop("GIT_OBJECT_DIRECTORY", None)
		local.pop("GIT_ALTERNATE_OBJECT_DIRECTORIES", None)
		local.update({
			"GIT_DIR": str(dest / ".git"), "GIT_WORK_TREE": str(dest),
			"GIT_AUTHOR_NAME": "isolated", "GIT_AUTHOR_EMAIL": "isolated@invalid",
			"GIT_COMMITTER_NAME": "isolated", "GIT_COMMITTER_EMAIL": "isolated@invalid",
		})
		remove_node(dest / ".git")
		subprocess.run(["git", "init", "-q", str(dest)], env=local, check=True, capture_output=True)
		with open(pack, "rb") as source:
			subprocess.run(["git", "unpack-objects", "-q"], env=local, stdin=source, check=True, capture_output=True)
		head_parents = []
		if base_commit:
			# The base tree is built in a scratch index outside DEST, so the
			# agent's index only ever holds HEAD's filtered tree.
			base_local = dict(local, GIT_INDEX_FILE=str(home / "base.index"))
			try:
				subprocess.run(["git", "update-index", "-z", "--index-info"], env=base_local, input=b"".join(base_index_entries), check=True, capture_output=True)
				base_tree = subprocess.run(["git", "write-tree"], env=base_local, check=True, capture_output=True, text=True).stdout.strip()
				base_synthetic = subprocess.run(["git", "commit-tree", base_tree, "-m", "isolated base (default branch)"], env=local, check=True, capture_output=True, text=True).stdout.strip()
				subprocess.run(["git", "update-ref", "refs/heads/isolated-base", base_synthetic], env=local, check=True, capture_output=True)
				head_parents = ["-p", base_synthetic]
				base_state = "present"
			except (OSError, subprocess.CalledProcessError) as exc:
				log(f"seed-git base_skipped reason={type(exc).__name__}")
				base_state = "unresolved"
		subprocess.run(["git", "update-index", "-z", "--index-info"], env=local, input=b"".join(index_entries), check=True, capture_output=True)
		filtered_tree = subprocess.run(["git", "write-tree"], env=local, check=True, capture_output=True, text=True).stdout.strip()
		commit = subprocess.run(["git", "commit-tree", filtered_tree, *head_parents, "-m", "isolated snapshot"], env=local, check=True, capture_output=True, text=True).stdout.strip()
		subprocess.run(["git", "update-ref", "refs/heads/isolated", commit], env=local, check=True, capture_output=True)
		subprocess.run(["git", "symbolic-ref", "HEAD", "refs/heads/isolated"], env=local, check=True, capture_output=True)
		subprocess.run(["git", "read-tree", filtered_tree], env=local, check=True, capture_output=True)
		log(f"seed-git outcome=ok base={base_state}")
	except (OSError, subprocess.CalledProcessError) as exc:
		log(f"seed-git outcome=skipped reason={type(exc).__name__}")
		remove_node(dest / ".git")
	finally:
		shutil.rmtree(home, ignore_errors=True)


def copy_include(source, target):
	"""Copy SRC (regular files only, no symlinks, no .git) to exactly TARGET."""
	source = Path(os.path.abspath(source))
	if not source.is_absolute() or source.is_symlink():
		raise Rejected("include must be an absolute, non-symlink path")
	# #12484: an include that is, sits inside, or contains the App
	# read-token folder fails closed.
	app_read_dir = gh_app_read_token_dir()
	if app_read_dir is not None and gh_app_read_relation(source, app_read_dir) in ("inside", "ancestor"):
		raise Rejected("include reaches the App read-token folder")
	total = 0
	info = source.lstat()
	if stat.S_ISREG(info.st_mode):
		if not readonly_allowed(source.name):
			raise Rejected("include path filtered")
		pairs = [(source, target, info)]
	elif stat.S_ISDIR(info.st_mode):
		if not readonly_allowed(source.name):
			raise Rejected("include path filtered")
		pairs = []
		for directory, dirs, files in os.walk(source, followlinks=False):
			dirs[:] = [d for d in dirs if readonly_allowed((Path(directory) / d).relative_to(source).as_posix()) and not (Path(directory) / d).is_symlink()]
			if app_read_dir is not None:
				dirs[:] = [d for d in dirs if gh_app_read_relation(Path(directory) / d, app_read_dir) != "inside"]
			for child in files:
				path = Path(directory) / child
				child_info = path.lstat()
				if readonly_allowed(path.relative_to(source).as_posix()) and stat.S_ISREG(child_info.st_mode):
					pairs.append((path, target / path.relative_to(source), child_info))
	else:
		raise Rejected("include must be a regular file or directory")
	for path, destination, path_info in pairs:
		total += path_info.st_size
		if total > MAX_INCLUDE_TOTAL:
			raise Rejected("include size limit exceeded")
		if destination.exists():
			destination.unlink()
		copy_regular(path, destination, path_info, MAX_INCLUDE_TOTAL)
	if not pairs and stat.S_ISDIR(info.st_mode):
		target.mkdir(parents=True, exist_ok=True)
	log(f"include files={len(pairs)} bytes={total}")


def main():
	command = sys.argv[1] if len(sys.argv) > 1 else ""
	arity = {"snapshot-readonly": 2, "export-oversized": 5, "snapshot-workspace": 3, "prep-finalize": 3, "stage-deps": 2, "handoff-nested-deps": 3, "transfer": 3, "seed-git": 2, "copy-include": 2,
		"lockfile-regen-plan": 3, "lockfile-regen-stage": 4, "lockfile-regen-handoff": 5}
	if command not in arity or (len(sys.argv) != arity[command] + 2
		and not (command == "export-oversized" and len(sys.argv) in (8, 9))
		and not (command == "seed-git" and len(sys.argv) == 5)
		and not (command == "lockfile-regen-plan" and len(sys.argv) == 6)
		and not (command == "lockfile-regen-handoff" and len(sys.argv) == 8)):
		print("usage: codex_isolated_workspace.py <snapshot-readonly|export-oversized|snapshot-workspace|prep-finalize|stage-deps|handoff-nested-deps|transfer|seed-git|copy-include|lockfile-regen-plan|lockfile-regen-stage|lockfile-regen-handoff> ARGS", file=sys.stderr)
		raise SystemExit(2)
	args = [Path(value) for value in sys.argv[2:]]
	if command == "export-oversized" and len(args) in (6, 7):
		# SCOPE_MODE and CHUNK_FORMAT are words, not paths.
		args[5:] = [str(value) for value in args[5:]]
	if command == "seed-git" and len(args) == 3:
		# BASE_REF is a git ref, not a path; an empty value means none.
		args[-1] = sys.argv[4]
	global HIDDEN_NAMES, PROJECT_DOTFILE_PATHS, ENV_TEMPLATE_WRITE_PATHS, _ENV_TEMPLATE_HOST
	try:
		HIDDEN_NAMES = hidden_names()
		if command in ("snapshot-workspace", "prep-finalize", "transfer"):
			# Only the workspace copy and its write-back honour the scope.
			PROJECT_DOTFILE_PATHS = project_dotfile_paths()
			if env_template_enabled() and os.environ.get("CODEX_ISOLATED_DOTFILE_SCOPE_FILE", ""):
				# #11542: tracked templates (read from HOST's git index on
				# first use) are visible; scoped ones may be written back.
				# Only a run that supplies a scope file (the "Run Codex
				# implementation" step) admits them: implement-repair, syntax
				# repair, the heal route and every other workspace-mode caller
				# keep the blanket `.env*` hide, so a stray template edit
				# there cannot reject the whole transfer.
				ENV_TEMPLATE_WRITE_PATHS = env_template_scope_paths()
				_ENV_TEMPLATE_HOST = args[0]
		if command == "snapshot-readonly":
			snapshot_readonly(*args)
		elif command == "export-oversized":
			export_oversized(*args)
		elif command == "snapshot-workspace":
			snapshot_workspace(*args)
		elif command == "prep-finalize":
			prep_finalize(*args)
		elif command == "stage-deps":
			stage_deps(*args)
		elif command == "handoff-nested-deps":
			handoff_nested_deps(*args)
		elif command == "transfer":
			transfer(*args)
		elif command == "seed-git":
			seed_git(*args)
		elif command == "lockfile-regen-plan":
			lockfile_regen_plan(*args)
		elif command == "lockfile-regen-stage":
			lockfile_regen_stage(*args)
		elif command == "lockfile-regen-handoff":
			lockfile_regen_handoff(*args[:4], sys.argv[6], *args[5:])
		else:
			copy_include(*args)
	except (OSError, ValueError, UnicodeError, Rejected, subprocess.CalledProcessError) as exc:
		detail = str(exc) if isinstance(exc, Rejected) else type(exc).__name__
		print(f"::error::CODEX_ISOLATION {command} rejected: {detail}", file=sys.stderr)
		raise SystemExit(1) from None


if __name__ == "__main__":
	main()
