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

Switch: ORCHESTRATE_PLAN_REFERENCE_FETCH_ENABLED (default `true`; `false`
turns the fetch off; any other value keeps it on with a warning).
"""

from __future__ import annotations

import argparse
import base64
import binascii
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


def fetch_branch_copy(client: GhClient, repo: str, path: str, ref: str) -> tuple[str | None, str]:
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
		return raw.decode("utf-8"), "inlined"
	except UnicodeDecodeError:
		return None, "read_failed"


def resolve_pr_head(client: GhClient, repo: str, number: int) -> tuple[str | None, str]:
	data, reason = client.get_json(f"repos/{repo}/pulls/{number}")
	if reason:
		return None, reason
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


def process_group(client: GhClient, group: dict, repo: str, checkout: str) -> tuple[str, str, str, str | None]:
	"""Return (path_label, ref_label, outcome, text)."""
	path = group["path"]
	if not valid_plan_path(path):
		return "<invalid>", "-", "invalid_path", None
	text, outcome = checkout_copy(checkout, path)
	if outcome:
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
		text, outcome = fetch_branch_copy(client, repo, path, branch)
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
		text, outcome = fetch_branch_copy(client, repo, path, head_ref)
		return path, head_ref, outcome, text
	return path, "-", "not_found", None


def _unlink(path: str) -> None:
	try:
		os.unlink(path)
	except FileNotFoundError:
		pass


def run(args: argparse.Namespace) -> None:
	out = args.out
	tmp = f"{out}.tmp"
	written = False
	try:
		_unlink(out)
		_unlink(tmp)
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
			path_label, ref_label, outcome, text = process_group(client, group, args.repo, args.checkout)
			log(f"path={path_label} ref={ref_label} outcome={outcome}")
			if text is None or outcome not in ("inlined", "on_default"):
				continue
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
	args = parser.parse_args(argv)
	run(args)
	return 0


if __name__ == "__main__":
	sys.exit(main())
