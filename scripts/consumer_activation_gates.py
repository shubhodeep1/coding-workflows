#!/usr/bin/env python3
"""Track consumer opt-in activation gates in the consumer's operator-step issue (#10806).

A feature that consumers must opt into with a default-off repository variable
can ship in `coding-workflows@stable` while every consumer still has it off.
`.github/ai/consumer_activation_gates.json` (schema
`consumer_activation_gates.v1`) lists those gates. The consumer's daily
`update-wrappers` sync (`.github/workflows/update_workflows.yml`, step "Track
consumer activation gates") runs `sync` from the verified upstream @stable
checkout. For every gate that shipped in the pinned stable commit and whose
`applies_if` holds:

- variable unset (pending): open one operator step, key
  `consumer-gate-<variable in lower case, _ as ->`, through
  `operator_step_issue.upsert` (only when no entry exists yet);
- variable set to any value, `false` included (decided): tick the open entry
  through `operator_step_issue.done` (reason `variable_set`).

A done entry is never re-opened while the tracker stays open, and no
`--source-sha` is passed, so the release `tick` / `resolve` never touch these
entries.

Batching contract (unattended instructions §14):
- input: the gate list file, the consumer checkout (for `applies_if`), the
  upstream clone (for ancestry);
- API calls per run: 1 paginated `GET repos/{repo}/actions/variables`, 1
  `user` identity read, 1 tracker listing and 1 paginated comments read; then
  per changed step one `upsert` or `done` call, each with its own listing and
  comments read plus at most 1 write (and a label/issue create the first
  time). No other call runs per gate. With no applicable shipped gate, no API
  call runs at all.
- git: at most one `sparse-checkout add .github/ai` (lazy blob fetch bound to
  the verified commit) and at most one commits-only history fetch, both only
  when needed.
- output: one `CONSUMER_ACTIVATION_GATE` line per gate and one
  `CONSUMER_ACTIVATION_GATES` summary line on stdout.
- fail-open: every read failure (including a failed ancestry read,
  `reason=ancestry_unknown`) logs a `reason=` and writes nothing; a failed
  read never counts a gate as decided. The exit code is 0 in sync mode except
  for argparse usage errors.

Variable values are never stored or logged; only names are kept.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath

sys.path.insert(0, str(Path(__file__).resolve().parent))
import operator_step_issue as osi  # noqa: E402

SCHEMA = "consumer_activation_gates.v1"
GATE_LIST_RELPATH = ".github/ai/consumer_activation_gates.json"
VARIABLE_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,99}$")
API_VARIABLE_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,99}$")
GATE_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
MAX_TITLE = 200
MAX_INSTRUCTIONS = 2000
MAX_APPLIES_PATHS = 20
KEY_PREFIX = "consumer-gate-"
ENABLED_ENV = "CONSUMER_ACTIVATION_GATES_ENABLED"
UPSTREAM_GIT_TIMEOUT_SECS = 120
DONE_REASON = "variable_set"
# Same one-shot helper as the Fetch step of update_workflows.yml: GH_TOKEN
# reaches git from the environment only, never through argv or a remote URL.
UPSTREAM_CRED_HELPER = '!f() { test "$1" = get || exit 0; echo username=x-access-token; echo "password=${GH_TOKEN}"; }; f'


class GateListError(Exception):
	"""The gate list does not match schema consumer_activation_gates.v1."""


def _log(line: str) -> None:
	print(line, flush=True)


def _summary(outcome: str, reason: str, counts: dict[str, int] | None = None) -> dict:
	counts = counts or {}
	fields = {name: int(counts.get(name, 0)) for name in ("pending", "decided", "opened", "ticked", "failed")}
	_log(
		f"CONSUMER_ACTIVATION_GATES outcome={outcome} pending={fields['pending']} decided={fields['decided']} "
		f"reason={reason} opened={fields['opened']} ticked={fields['ticked']} failed={fields['failed']}"
	)
	return {"outcome": outcome, "reason": reason, **fields}


def gate_key(variable: str) -> str:
	return KEY_PREFIX + variable.lower().replace("_", "-")


def _valid_relative_path(value: object) -> bool:
	if not isinstance(value, str) or not value or len(value) > 300 or "\\" in value or "\0" in value:
		return False
	path = PurePosixPath(value)
	return not path.is_absolute() and ".." not in path.parts and value.strip() == value


def validate_gate_list(data: object) -> dict:
	"""Return the gate list when it matches the schema; raise GateListError otherwise."""
	if not isinstance(data, dict) or data.get("schema") != SCHEMA:
		raise GateListError("schema")
	gates = data.get("gates")
	exempt = data.get("not_consumer_opt_in")
	if not isinstance(gates, list) or not isinstance(exempt, list):
		raise GateListError("lists")
	seen: set[str] = set()
	for gate in gates:
		if not isinstance(gate, dict):
			raise GateListError("gate")
		unknown = set(gate) - {"variable", "introduced_in", "introduced_sha", "title", "instructions", "applies_if"}
		if unknown:
			raise GateListError("gate_fields")
		variable = gate.get("variable")
		if not isinstance(variable, str) or not VARIABLE_RE.match(variable) or variable in seen:
			raise GateListError("variable")
		# The derived tracker key must pass operator_step_issue's KEY_RE (at
		# most 64 characters), or upsert would reject it on every sync.
		if not osi.KEY_RE.match(gate_key(variable)):
			raise GateListError("variable")
		seen.add(variable)
		introduced_in = gate.get("introduced_in")
		if type(introduced_in) is not int or introduced_in <= 0:
			raise GateListError("introduced_in")
		if "introduced_sha" not in gate:
			raise GateListError("introduced_sha")
		sha = gate["introduced_sha"]
		if sha is not None and (not isinstance(sha, str) or not GATE_SHA_RE.match(sha)):
			raise GateListError("introduced_sha")
		title = gate.get("title")
		if not isinstance(title, str) or not title.strip() or len(title) > MAX_TITLE:
			raise GateListError("title")
		instructions = gate.get("instructions")
		if not isinstance(instructions, str) or not instructions.strip() or len(instructions) > MAX_INSTRUCTIONS:
			raise GateListError("instructions")
		if "applies_if" in gate:
			applies_if = gate["applies_if"]
			if not isinstance(applies_if, dict) or set(applies_if) != {"all_paths_exist"}:
				raise GateListError("applies_if")
			paths = applies_if["all_paths_exist"]
			if (not isinstance(paths, list) or not paths or len(paths) > MAX_APPLIES_PATHS
					or not all(_valid_relative_path(path) for path in paths)):
				raise GateListError("applies_if")
	for entry in exempt:
		if not isinstance(entry, dict) or set(entry) != {"variable", "reason"}:
			raise GateListError("not_consumer_opt_in")
		variable = entry.get("variable")
		if not isinstance(variable, str) or not VARIABLE_RE.match(variable) or variable in seen:
			raise GateListError("variable")
		seen.add(variable)
		reason = entry.get("reason")
		if not isinstance(reason, str) or not reason.strip():
			raise GateListError("reason")
	return data


def load_gates(path: Path) -> dict:
	"""Read and validate the gate list. FileNotFoundError when missing, GateListError when invalid."""
	try:
		raw = path.read_text(encoding="utf-8")
	except FileNotFoundError:
		raise
	except (OSError, UnicodeError) as exc:
		raise GateListError("unreadable") from exc
	try:
		data = json.loads(raw)
	except ValueError as exc:
		raise GateListError("json") from exc
	return validate_gate_list(data)


def applies(gate: dict, repo_root: Path) -> bool:
	"""True when every `applies_if.all_paths_exist` path exists inside repo_root.

	Absolute paths, `..` and paths that resolve outside the root (a symlink)
	count as not applicable; only a boolean comes out.
	"""
	applies_if = gate.get("applies_if")
	if not applies_if:
		return True
	try:
		root = repo_root.resolve()
	except OSError:
		return False
	for path_text in applies_if.get("all_paths_exist") or []:
		if not _valid_relative_path(path_text):
			return False
		candidate = root / path_text
		try:
			resolved = candidate.resolve()
			resolved.relative_to(root)
		except (OSError, ValueError, RuntimeError):
			return False
		if not resolved.exists():
			return False
	return True


def _upstream_git(root: Path, *args: str) -> subprocess.CompletedProcess | None:
	"""Run git in the upstream clone with the one-shot credential helper; None on OSError/timeout."""
	try:
		return subprocess.run(
			["git", "-c", "credential.helper=", "-c", f"credential.helper={UPSTREAM_CRED_HELPER}",
				"-c", "core.hooksPath=/dev/null", "-C", str(root), *args],
			capture_output=True, text=True, check=False, timeout=UPSTREAM_GIT_TIMEOUT_SECS,
		)
	except (OSError, subprocess.SubprocessError):
		return None


def _git_ok(result: subprocess.CompletedProcess | None) -> bool:
	return result is not None and result.returncode == 0


def ensure_upstream_metadata(upstream_root: Path) -> bool:
	"""Make `.github/ai` present in the verified sparse upstream clone."""
	if (upstream_root / ".github" / "ai").is_dir():
		return True
	return _git_ok(_upstream_git(upstream_root, "sparse-checkout", "add", ".github/ai")) and (
		upstream_root / ".github" / "ai"
	).is_dir()


def shipped(gates: list[dict], upstream_root: Path, stable_sha: str) -> dict[str, str]:
	"""Per variable: shipped | not_shipped | ancestry_unknown.

	A null `introduced_sha` counts as shipped: the entry is in the gate list at
	the verified stable commit. Commit history is fetched once, and only when a
	non-null SHA must be checked in a shallow clone.
	"""
	states: dict[str, str] = {}
	pending_check = []
	for gate in gates:
		if gate.get("introduced_sha") is None:
			states[gate["variable"]] = "shipped"
		else:
			pending_check.append(gate)
	if not pending_check:
		return states
	history_ok = True
	shallow = _upstream_git(upstream_root, "rev-parse", "--is-shallow-repository")
	if not _git_ok(shallow):
		history_ok = False
	elif shallow.stdout.strip() == "true":
		history_ok = _git_ok(_upstream_git(
			upstream_root, "fetch", "--no-tags", "--filter=tree:0", "--unshallow", "origin", stable_sha,
		))
	for gate in pending_check:
		if not history_ok:
			states[gate["variable"]] = "ancestry_unknown"
			continue
		ancestry = osi._is_ancestor(str(upstream_root), gate["introduced_sha"], stable_sha)
		states[gate["variable"]] = {"ancestor": "shipped", "not_ancestor": "not_shipped"}.get(ancestry, "ancestry_unknown")
	return states


def read_variable_names(repo: str) -> set[str]:
	"""Names of the repository's Actions variables (values are never read into memory)."""
	raw = osi._gh(["api", "--paginate", f"repos/{repo}/actions/variables?per_page=30", "--jq", ".variables[].name"])
	names: set[str] = set()
	for line in raw.splitlines():
		name = line.strip()
		if not name:
			continue
		if not API_VARIABLE_NAME_RE.match(name):
			raise osi.ApiError("unreadable variables listing")
		names.add(name.upper())
	return names


def read_tracker_state(repo: str) -> tuple[str, dict[str, str]]:
	"""(pipeline login, per-key state) from one listing and one comments read.

	State per key: open (unticked steps, no done marker), done, or unverified
	(newest entry is a signed comment that did not verify). A key with no
	entry on the open tracker is absent (not in the map).
	"""
	login = osi._gh(["api", "user", "--jq", ".login"]).strip()
	if not login:
		raise osi.ApiError("identity unavailable")
	listing = osi._gh(["api", f"repos/{repo}/issues?labels={osi.LABEL}&state=open&per_page=30"])
	try:
		issues = json.loads(listing)
	except (TypeError, ValueError) as exc:
		raise osi.ApiError("unreadable issue list") from exc
	if not isinstance(issues, list):
		# A failed read must never count as "no tracker" (that would upsert).
		raise osi.ApiError("unreadable issue list")
	candidates = osi.find_issues(issues)
	if not candidates:
		return login, {}
	number = candidates[0].get("number")
	if not isinstance(number, int) or isinstance(number, bool) or number <= 0:
		raise osi.ApiError("tracker has no issue number")
	comments = osi.load_entry_comments(repo, number)
	latest = osi._authoritative_entry_comments(comments, login)
	unverified = set(osi._unverified_entry_keys(comments, latest))
	states: dict[str, str] = {}
	for key, comment in latest.items():
		body = str(comment.get("body") or "").replace("\r\n", "\n")
		lines = [line.strip() for line in body.split("\n")]
		if any(osi.DONE_RE.match(line) or osi.DONE_HEAD_RE.match(line) or osi.RESOLVED_RE.match(line) for line in lines):
			states[key] = "done"
		elif osi._count_unticked(body) > 0:
			states[key] = "open"
		else:
			states[key] = "done"
	for key in unverified:
		states[key] = "unverified"
	return login, states


def sync(repo: str, repo_root: Path, upstream_root: Path, stable_sha: str, dry_run: bool = False) -> dict:
	enabled = os.environ.get(ENABLED_ENV, "true").strip().lower()
	if enabled != "true":
		if enabled != "false":
			_log(f"::warning::{ENABLED_ENV} is neither true nor false; consumer activation gate tracking stays off.")
		return _summary("skip", "disabled")
	if not isinstance(repo, str) or not osi.REPO_RE.match(repo):
		return _summary("skip", "invalid_repo")
	stable_sha = (stable_sha or "").strip().lower()
	if not osi.SHA_RE.match(stable_sha):
		return _summary("skip", "invalid_stable_sha")
	if not ensure_upstream_metadata(upstream_root):
		return _summary("skip", "upstream_read_failed")
	try:
		gate_list = load_gates(upstream_root / GATE_LIST_RELPATH)
	except FileNotFoundError:
		return _summary("skip", "gate_list_missing")
	except GateListError as exc:
		_log(f"::warning::consumer activation gate list is invalid ({exc}); nothing is opened or ticked.")
		return _summary("skip", "gate_list_invalid")
	gates = gate_list["gates"]
	gate_states: dict[str, str] = {}
	candidates = []
	for gate in gates:
		if applies(gate, repo_root):
			candidates.append(gate)
		else:
			gate_states[gate["variable"]] = "not_applicable"
	ancestry = shipped(candidates, upstream_root, stable_sha)
	active = []
	for gate in candidates:
		state = ancestry.get(gate["variable"], "ancestry_unknown")
		if state == "shipped":
			active.append(gate)
		else:
			gate_states[gate["variable"]] = state
	for gate in gates:
		if gate["variable"] in gate_states:
			_log(f"CONSUMER_ACTIVATION_GATE variable={gate['variable']} state={gate_states[gate['variable']]} action=unchanged")
	if "ancestry_unknown" in gate_states.values():
		# A failed history read: write nothing this run (not even for gates
		# with a null SHA) and say so, so it never reads as a healthy sync.
		return _summary("skip", "ancestry_unknown")
	if not active:
		return _summary("synced", "no_active_gates")
	try:
		names = read_variable_names(repo)
	except (osi.ApiError, osi.UsageError):
		return _summary("skip", "variables_read_failed")
	try:
		login, tracker = read_tracker_state(repo)
	except (osi.ApiError, osi.UsageError):
		return _summary("skip", "tracker_read_failed")
	counts = {"pending": 0, "decided": 0, "opened": 0, "ticked": 0, "failed": 0}
	for gate in active:
		variable = gate["variable"]
		key = gate_key(variable)
		entry_state = tracker.get(key, "absent")
		state = "decided" if variable in names else "pending"
		counts[state] += 1
		action = "unchanged"
		if entry_state == "unverified":
			action = "unverified"
		elif state == "pending" and entry_state == "absent":
			action = "dry_run"
			if not dry_run:
				try:
					osi.upsert(
						repo, key,
						f"coding-workflows@stable consumer opt-in {variable} (PR #{gate['introduced_in']})",
						[{"title": gate["title"], "instructions": gate["instructions"]}],
					)
					action = "opened"
					counts["opened"] += 1
				except (osi.ApiError, osi.UsageError):
					action = "write_failed"
					counts["failed"] += 1
		elif state == "decided" and entry_state == "open":
			action = "dry_run" if dry_run else "unchanged"
			if not dry_run:
				try:
					result = osi.done(repo, key, head=stable_sha, reason=DONE_REASON, trusted_login=login)
					if result.get("outcome") == "done":
						action = "ticked"
						counts["ticked"] += 1
				except (osi.ApiError, osi.UsageError):
					action = "write_failed"
					counts["failed"] += 1
		_log(f"CONSUMER_ACTIVATION_GATE variable={variable} state={state} action={action}")
	return _summary("synced", "none", counts)


def build_parser() -> argparse.ArgumentParser:
	parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
	sub = parser.add_subparsers(dest="command", required=True)
	sync_parser = sub.add_parser("sync", help="Open or tick consumer-gate operator steps for this repository.")
	sync_parser.add_argument("--repo", required=True, help="OWNER/REPO of the consumer repository")
	sync_parser.add_argument("--repo-root", required=True, help="consumer checkout (for applies_if)")
	sync_parser.add_argument("--upstream-root", required=True, help="verified upstream @stable clone root")
	sync_parser.add_argument("--stable-sha", required=True, help="verified upstream stable commit")
	sync_parser.add_argument("--dry-run", action="store_true", help="log the actions without writing")
	return parser


def main(argv: list[str] | None = None) -> int:
	args = build_parser().parse_args(argv)
	try:
		sync(args.repo, Path(args.repo_root), Path(args.upstream_root), args.stable_sha, dry_run=args.dry_run)
	except Exception:  # noqa: BLE001 - the sync step must never fail the wrapper update
		_summary("error", "unexpected_exception")
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
