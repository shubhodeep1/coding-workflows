#!/usr/bin/env python3
"""Fetch the plan(s) an orchestrator dispatch references (issue #10461).

`/implement-plan-ai` and `/implement-plan-claude` dispatch the orchestrator
with a reference-only `project_description`: one group of lines per plan,

	- Path: docs/plans/<slug>-plan.md
	- Branch: <branch>
	- PR: https://github.com/<owner>/<repo>/pull/<n>

The decomposer has no shell, so a plan whose PR has not merged yet was never
read. This helper runs in the "Fetch referenced plan" step of
`.github/workflows/orchestrate.yml` and writes the text of each referenced plan
to `--out`, which "Build Codex prompt" appends under `=== REFERENCED PLAN ===`.

Per plan, in order: the default-branch checkout copy (no API call), else the
named branch (one contents read), else the named PR's head branch when the
PR's head repository is `--repo` (one PR read plus one contents read). Plans
come only from `--repo`; at most 3 plans of at most 200 KiB each.

Log lines (contractual prefix `ORCHESTRATE_PLAN_REFERENCE`):

	ORCHESTRATE_PLAN_REFERENCE path=<p> ref=<r> outcome=<o>
	ORCHESTRATE_PLAN_REFERENCE plans=<n> inlined=<k> bytes=<b> ignored=<m>
	ORCHESTRATE_PLAN_REFERENCE outcome=none|disabled
	ORCHESTRATE_PLAN_REFERENCE outcome=read_failed reason=internal

Per-plan outcomes: inlined, on_default, not_found, too_large, invalid_path,
invalid_ref, foreign_repo, read_failed. Fail open: the helper always exits 0,
and it never writes a truncated `--out` file (a temp file is renamed into
place). A plan that cannot be read gets no section while the plans that were
read are still written; the decomposer prompt treats every referenced path
without a `--- plan: <path>` section as unavailable. Plan text never goes to
stdout. "Fetch referenced plan" itself logs
`ORCHESTRATE_PLAN_REFERENCE outcome=read_failed reason=step_exit rc=<n>` when
the helper exits non-zero (e.g. the 240 s timeout) and
`ORCHESTRATE_PLAN_REFERENCE outcome=skipped reason=helper_unavailable` when the
helper was not staged.

`--meta-out <file>` (optional, issue #10944) also writes a JSON list with one
entry per plan that was read, `{path, branch, pr, source, blob_sha}`, which
orchestrate.yml stores as `state.plan_refs` for the poller's plan drift watch.
`source` is `default`, `branch` or `pr_head`; `blob_sha` is the contents API
`sha` (no extra call) or, for the checkout copy, the git blob SHA-1 computed
locally. A meta write error logs `ORCHESTRATE_PLAN_REFERENCE
outcome=meta_write_failed` and still exits 0. Without the flag, behaviour is
unchanged.

Switch: ORCHESTRATE_PLAN_REFERENCE_FETCH_ENABLED (default `true`; `false`
turns the fetch off; any other value keeps it on with a warning).
"""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import json
import os
import re
import subprocess
import sys
from urllib.parse import quote

LOG_PREFIX = "ORCHESTRATE_PLAN_REFERENCE"
SWITCH_ENV = "ORCHESTRATE_PLAN_REFERENCE_FETCH_ENABLED"
MAX_PLANS = 3
MAX_PLAN_BYTES = 204800
GH_TIMEOUT_SECS = 30

REFERENCE_LINE_RE = re.compile(r"^\s*(?:[-*]\s+)?(path|branch|pr)\s*:\s*(.+?)\s*$", re.IGNORECASE)
PLAN_PATH_RE = re.compile(r"^docs/[A-Za-z0-9._/-]+\.md$")
REF_RE = re.compile(r"^[A-Za-z0-9._/+-]{1,255}$")
PR_URL_RE = re.compile(r"^https://github\.com/([A-Za-z0-9-]+)/([A-Za-z0-9._-]+)/pull/([0-9]+)/?$")
REPO_RE = re.compile(r"^[A-Za-z0-9-]+/[A-Za-z0-9._-]+$")
SWITCH_SANITIZE_RE = re.compile(r"[^A-Za-z0-9_-]")
ABSENT_PR_VALUES = {"none", "-", "n/a"}


def log(message: str) -> None:
	print(f"{LOG_PREFIX} {message}", flush=True)


def switch_state() -> bool:
	"""Return True when the fetch is on. Unknown values stay on with a warning."""
	raw = os.environ.get(SWITCH_ENV)
	if raw is None:
		return True
	value = raw.strip().lower()
	if value in ("", "true"):
		return True
	if value == "false":
		return False
	shown = SWITCH_SANITIZE_RE.sub("_", raw.strip()[:32])
	print(f"::warning::{SWITCH_ENV}={shown} is not true/false; treating as true", flush=True)
	return True


def _strip_value(value: str) -> str:
	value = value.strip()
	if len(value) >= 2 and ((value[0] == "`" and value[-1] == "`") or (value[0] == "<" and value[-1] == ">")):
		value = value[1:-1].strip()
	return value


def parse_reference_groups(text: str) -> tuple[list[dict], int]:
	"""Parse `- Path:` / `- Branch:` / `- PR:` groups; return (groups, ignored).

	A `Path:` line starts a new group; `Branch:`/`PR:` lines before the first
	`Path:` are ignored. Within a group the first `Branch:` and `PR:` win.
	Groups naming the same path are de-duplicated (first kept). At most
	MAX_PLANS groups are returned; `ignored` counts the distinct groups past it.
	"""
	groups: list[dict] = []
	current: dict | None = None
	for line in text.splitlines():
		match = REFERENCE_LINE_RE.match(line)
		if not match:
			continue
		key = match.group(1).lower()
		value = _strip_value(match.group(2))
		if key == "path":
			current = {"path": value, "branch": "", "pr": ""}
			groups.append(current)
			continue
		if current is None:
			continue
		# Placeholders ("none", "-", "n/a") mean "absent" for Branch: as for PR:, so a
		# placeholder branch never hides the PR fallback of the same group.
		if key in ("pr", "branch") and value.lower() in ABSENT_PR_VALUES:
			continue
		if not current[key]:
			current[key] = value
	unique: list[dict] = []
	seen: set[str] = set()
	for group in groups:
		if group["path"] in seen:
			continue
		seen.add(group["path"])
		unique.append(group)
	return unique[:MAX_PLANS], max(0, len(unique) - MAX_PLANS)


def git_blob_sha(data: bytes) -> str:
	"""Git blob SHA-1 of `data` (what `git hash-object` prints), no subprocess."""
	return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def valid_plan_path(path: str) -> bool:
	if not PLAN_PATH_RE.match(path) or "//" in path or path.startswith("/"):
		return False
	return all(segment not in ("", ".", "..") for segment in path.split("/"))


def valid_ref(ref: str) -> bool:
	if not REF_RE.match(ref) or ".." in ref or "//" in ref:
		return False
	if ref.startswith(("-", "/")) or ref.endswith("/") or ref.endswith(".lock"):
		return False
	return True


def parse_pr_url(url: str) -> tuple[str, int] | None:
	match = PR_URL_RE.match(url)
	if not match:
		return None
	return f"{match.group(1)}/{match.group(2)}", int(match.group(3))


def checkout_copy(checkout: str, path: str) -> tuple[str | None, str]:
	"""Read <checkout>/<path> with no API call; same symlink-safe rule as
	plan_path() in scripts/persist_orchestrator.py. Returns (text, outcome),
	where outcome is "" when the file is not in the checkout."""
	try:
		root = os.path.realpath(checkout)
		target = os.path.join(root, path)
		real = os.path.realpath(target)
	except (OSError, ValueError):
		return None, ""
	# realpath equal to the lexical path means no component is a symlink.
	if real != os.path.normpath(target) or not os.path.isfile(real):
		return None, ""
	if not real.startswith(root + os.sep):
		return None, ""
	try:
		if os.path.getsize(real) > MAX_PLAN_BYTES:
			return None, "too_large"
		with open(real, "rb") as handle:
			data = handle.read(MAX_PLAN_BYTES + 1)
	except OSError:
		return None, "read_failed"
	if len(data) > MAX_PLAN_BYTES:
		return None, "too_large"
	try:
		return data.decode("utf-8"), "on_default"
	except UnicodeDecodeError:
		return None, "read_failed"


class GhClient:
	"""One-attempt `gh api` reads; stderr is classified, never echoed."""

	def __init__(self) -> None:
		self.calls = 0

	def get_json(self, endpoint: str) -> tuple[object | None, str]:
		self.calls += 1
		try:
			proc = subprocess.run(
				["gh", "api", endpoint],
				capture_output=True,
				text=True,
				timeout=GH_TIMEOUT_SECS,
				check=False,
			)
		except (OSError, subprocess.SubprocessError):
			return None, "read_failed"
		if proc.returncode != 0:
			stderr = proc.stderr or ""
			if "HTTP 404" in stderr or "Not Found" in stderr:
				return None, "not_found"
			return None, "read_failed"
		try:
			return json.loads(proc.stdout), ""
		except (json.JSONDecodeError, TypeError):
			return None, "read_failed"


def fetch_branch_copy(client: GhClient, repo: str, path: str, ref: str, meta: dict | None = None) -> tuple[str | None, str]:
	endpoint = f"repos/{repo}/contents/{quote(path, safe='/')}?ref={quote(ref, safe='')}"
	data, reason = client.get_json(endpoint)
	if reason:
		return None, reason
	if not isinstance(data, dict) or data.get("type") != "file":
		return None, "not_found"
	size = data.get("size")
	if isinstance(size, int) and size > MAX_PLAN_BYTES:
		return None, "too_large"
	content = data.get("content")
	if data.get("encoding") != "base64" or not isinstance(content, str):
		return None, "read_failed"
	try:
		raw = base64.b64decode(content)
	except (binascii.Error, ValueError):
		return None, "read_failed"
	if len(raw) > MAX_PLAN_BYTES:
		return None, "too_large"
	try:
		text = raw.decode("utf-8")
	except UnicodeDecodeError:
		return None, "read_failed"
	if meta is not None:
		sha = data.get("sha")
		meta["blob_sha"] = sha if isinstance(sha, str) and re.match(r"^[0-9a-f]{40}$", sha) else git_blob_sha(raw)
	return text, "inlined"


def resolve_pr_head(client: GhClient, repo: str, number: int, require_open: bool = False) -> tuple[str | None, str]:
	"""Return (head ref, reason). With `require_open`, a PR that is not open
	(closed or merged) yields (None, "not_open") from the same read."""
	data, reason = client.get_json(f"repos/{repo}/pulls/{number}")
	if reason:
		return None, reason
	if require_open and (not isinstance(data, dict) or data.get("state") != "open" or data.get("merged_at")):
		return None, "not_open"
	head = data.get("head") if isinstance(data, dict) else None
	if not isinstance(head, dict):
		return None, "read_failed"
	head_repo = head.get("repo")
	full_name = head_repo.get("full_name") if isinstance(head_repo, dict) else None
	if not isinstance(full_name, str) or full_name.lower() != repo.lower():
		return None, "foreign_repo"
	ref = head.get("ref")
	if not isinstance(ref, str) or not valid_ref(ref):
		return None, "invalid_ref"
	return ref, ""


def _watched_branch(client: GhClient, group: dict, repo: str) -> tuple[str, str]:
	"""(source, branch) the drift watch follows for a group read from the
	checkout copy; ("default", "") when the group names no usable branch/PR.
	A PR costs one pulls read, made only when --meta-out is set, and is
	followed only while it is open: a merged or closed PR's leftover head
	branch is stale, so the watch stays on the default-branch copy. Fail open."""
	try:
		branch = group.get("branch") or ""
		branch_ok = bool(branch) and valid_ref(branch)
		pr = group.get("pr") or ""
		parsed = parse_pr_url(pr) if pr else None
		if parsed is None or parsed[0].lower() != repo.lower() or not REPO_RE.match(repo):
			return ("branch", branch) if branch_ok else ("default", "")
		# A same-repo PR is checked first, also when a Branch: line is present:
		# once the PR is merged or closed, its branch is stale (same one read).
		# A failed PR read keeps an explicit branch (fail open).
		head_ref, reason = resolve_pr_head(client, repo, parsed[1], require_open=True)
		if branch_ok and reason != "not_open":
			return "branch", branch
		if reason or not head_ref:
			return "default", ""
		return "pr_head", head_ref
	except Exception:  # noqa: BLE001 - fail open: keep watching the default copy
		return "default", ""


def process_group(client: GhClient, group: dict, repo: str, checkout: str, meta: dict | None = None) -> tuple[str, str, str, str | None]:
	"""Return (path_label, ref_label, outcome, text).

	When `meta` is a dict, it receives `source`, `branch` and `blob_sha` for a
	plan that was read (issue #10944)."""
	path = group["path"]
	if not valid_plan_path(path):
		return "<invalid>", "-", "invalid_path", None
	text, outcome = checkout_copy(checkout, path)
	if outcome:
		if meta is not None and text is not None:
			meta.update({"source": "default", "branch": "", "blob_sha": git_blob_sha(text.encode("utf-8"))})
			# The text still comes from the checkout copy (unchanged precedence),
			# but when the group names a plan branch or PR, the drift watch
			# must follow that branch: a later fix lands there, not on the
			# default branch. The blob SHA stays the inlined copy's, so a
			# branch copy that already differs is seen as a change.
			watch_source, watch_branch = _watched_branch(client, group, repo)
			if watch_branch:
				meta.update({"source": watch_source, "branch": watch_branch})
		return path, "default", outcome, text
	branch = group["branch"]
	pr = group["pr"]
	# An invalid Branch: falls through to the same group's PR: line (like a
	# placeholder branch does); invalid_ref only when there is no PR fallback.
	if branch and not valid_ref(branch):
		if not pr:
			return path, "<invalid>", "invalid_ref", None
		branch = ""
	if branch:
		if not REPO_RE.match(repo):
			return path, branch, "read_failed", None
		text, outcome = fetch_branch_copy(client, repo, path, branch, meta)
		if meta is not None:
			meta.update({"source": "branch", "branch": branch})
		return path, branch, outcome, text
	if pr:
		parsed = parse_pr_url(pr)
		if parsed is None:
			return path, "<invalid>", "invalid_ref", None
		pr_repo, number = parsed
		if pr_repo.lower() != repo.lower():
			return path, "-", "foreign_repo", None
		if not REPO_RE.match(repo):
			return path, "-", "read_failed", None
		head_ref, reason = resolve_pr_head(client, repo, number)
		if reason:
			return path, "-", reason, None
		text, outcome = fetch_branch_copy(client, repo, path, head_ref, meta)
		if meta is not None:
			meta.update({"source": "pr_head", "branch": head_ref})
		return path, head_ref, outcome, text
	return path, "-", "not_found", None


def _unlink(path: str) -> None:
	try:
		os.unlink(path)
	except FileNotFoundError:
		pass


def _write_meta(meta_out: str, entries: list[dict]) -> None:
	"""Write the --meta-out JSON list (temp file + rename); fail open."""
	meta_tmp = f"{meta_out}.tmp"
	try:
		with open(meta_tmp, "w", encoding="utf-8") as handle:
			json.dump(entries, handle)
		os.replace(meta_tmp, meta_out)
	except Exception:  # noqa: BLE001 - fail open by contract
		_unlink(meta_tmp)
		log("outcome=meta_write_failed")


def _pr_number(value: str) -> int | None:
	parsed = parse_pr_url(value) if value else None
	return parsed[1] if parsed else None


def run(args: argparse.Namespace) -> None:
	out = args.out
	tmp = f"{out}.tmp"
	meta_out = getattr(args, "meta_out", None) or ""
	meta_entries: list[dict] = []
	written = False
	try:
		_unlink(out)
		_unlink(tmp)
		if meta_out:
			try:
				_unlink(meta_out)
			except OSError:
				log("outcome=meta_write_failed")
				meta_out = ""
		if not switch_state():
			log("outcome=disabled")
			return
		with open(args.description_file, encoding="utf-8", errors="replace") as handle:
			description = handle.read()
		groups, ignored = parse_reference_groups(description)
		if not groups:
			log("outcome=none")
			return
		client = GhClient()
		blocks: list[str] = []
		for group in groups:
			meta: dict | None = {} if meta_out else None
			path_label, ref_label, outcome, text = process_group(client, group, args.repo, args.checkout, meta)
			log(f"path={path_label} ref={ref_label} outcome={outcome}")
			if text is None or outcome not in ("inlined", "on_default"):
				continue
			if meta is not None and meta.get("blob_sha"):
				meta_entries.append({
					"path": path_label,
					"branch": meta.get("branch", ""),
					"pr": _pr_number(group.get("pr", "")),
					"source": meta.get("source", "default"),
					"blob_sha": meta["blob_sha"],
				})
			if not text.endswith("\n"):
				text += "\n"
			blocks.append(f"--- plan: {path_label} (ref {ref_label}) ---\n{text}")
		payload = "\n".join(blocks).encode("utf-8")
		if blocks:
			with open(tmp, "wb") as handle:
				handle.write(payload)
			os.replace(tmp, out)
			written = True
		log(f"plans={len(groups)} inlined={len(blocks)} bytes={len(payload) if blocks else 0} ignored={ignored}")
		if meta_out and meta_entries:
			_write_meta(meta_out, meta_entries)
	except Exception:  # noqa: BLE001 - fail open by contract
		_unlink(tmp)
		if not written:
			_unlink(out)
		log("outcome=read_failed reason=internal")


def main(argv: list[str] | None = None) -> int:
	parser = argparse.ArgumentParser(description="Fetch the plan(s) an orchestrator dispatch references.")
	parser.add_argument("--description-file", required=True, help="File holding project_description.")
	parser.add_argument("--repo", required=True, help="owner/repo the run belongs to (GITHUB_REPOSITORY).")
	parser.add_argument("--checkout", required=True, help="Default-branch checkout root.")
	parser.add_argument("--out", required=True, help="Output file; written only when a plan was read.")
	parser.add_argument("--meta-out", default="", help="Optional JSON file listing each plan read with its blob SHA (issue #10944).")
	args = parser.parse_args(argv)
	run(args)
	return 0


if __name__ == "__main__":
	sys.exit(main())
