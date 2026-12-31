#!/usr/bin/env python3
"""Host-checked facts about cross-repository reusable-workflow pins (issue #12191).

Reviewers, the consolidator, the review editor and the project judge run
without network access. A diff that adds
`uses: owner/repo/.github/workflows/x.yml@<sha>` gave them no evidence about
the target, so they guessed, and the safe-looking guess was to delete the job
(shubhodeep1/tele-funtoken-msg-scoring PR #7059). This helper runs on the host
with the job's token, before those roles, and records what the pinned target
really is.

Usage:
	review_workflow_pin_facts.py collect --repo OWNER/REPO --diff-file PATH \
		[--diff-file PATH ...] --out PATH [--max-pins N]
	review_workflow_pin_facts.py render --facts PATH \
		--role reviewer|consolidator|editor|judge

`collect` reads the unified diffs, keeps the added (`+`) `uses:` lines of
`.github/workflows/*.y(a)ml` and `workflow-templates/*.y(a)ml` files that name
a reusable workflow in another repository, and writes one JSON document
(schema `workflow_pin_facts.v1`, see `_document`). It logs one stderr line
per pin:
	REVIEW_WORKFLOW_PIN target=<owner/repo/.github/workflows/file> sha=<ref> \
		outcome=<verified|missing|unknown> reason=<token>
`render` prints the prompt block for one role, or nothing when there is no
pin (or the facts file is missing, invalid or disabled).

Outcomes:
	verified  file present at the 40-hex SHA, `on.workflow_call` parsed, and
		the SHA reachable from the default branch or `stable` (reason ok)
	missing   file absent at a commit that exists (file_absent), the commit
		does not exist in a readable repository (commit_not_found), or
		the file exists but declares no `on.workflow_call`
		(no_workflow_call; GitHub rejects such a call)
	unknown   everything else: api_error, repo_unreadable, sha_unreachable,
		reachability_unknown, interface_unparsed, owner_not_allowed,
		ref_not_sha, cap_exceeded, helper_error
An `unknown` pin never approves and never removes anything by itself.

Limits: only repositories with the same owner as --repo, only 40-hex refs, at
most --max-pins (default 10, clamped to 1-10) distinct pins fetched per run;
the rest are recorded as `unknown` without an API call. Responses are cached
per pin and per repository within one process.

Batching contract (unattended §14): zero API calls when no added `uses:` line
names a same-owner cross-repository workflow at a 40-hex SHA, and zero when
REVIEW_WORKFLOW_PIN_FACTS_ENABLED is not truthy. Per fetched pin: one contents
read plus up to two compare reads (default branch, then `stable`), or one
contents read plus one commit read. Per callee repository: one repository read,
cached. Worst case 40 calls with the cap of 10. No existing review or
project-judge call reads another repository's file at a pinned SHA;
`activation_cross_repo.py` runs only at project activation and checks presence
on the default branch, so only its parsing and `gh` primitives are reused.
Endpoints: GET /repos/{o}/{r}/contents/{path}?ref={sha} (raw),
GET /repos/{o}/{r}, GET /repos/{o}/{r}/compare/{base}...{head} (status),
GET /repos/{o}/{r}/commits/{sha}.

Fail open: every failure becomes `unknown`; the command always exits 0.

Trust: the PR diff is author-controlled and the callee workflow text comes from
the API; both are untrusted. Only names matching
^[A-Za-z_][A-Za-z0-9_-]{0,99}$, a type enum and booleans leave this helper;
descriptions, defaults and comments are never stored, and `render` re-checks
every field before printing. gh stderr and file text are never logged.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

SCHEMA = "workflow_pin_facts.v1"
LOG_PREFIX = "REVIEW_WORKFLOW_PIN"
DEFAULT_MAX_PINS = 10
MAX_MAX_PINS = 10
MAX_RECORDED_PINS = 50
MAX_CALLERS = 5
MAX_DIFF_LINE = 4096
MAX_INTERFACE_ITEMS = 50
FALLBACK_MAX_FILE_BYTES = 256 * 1024
# No new gh call starts after this many seconds (each call may take up to 60 s),
# so the run writes its facts well inside the callers' 300 s bounds; later pins
# become unknown/helper_error instead of the whole file being lost to a kill.
COLLECT_DEADLINE_SECS = 200

# Validation patterns. These mirror activation_cross_repo.USES_RE /
# USES_LINE_RE / SHA_RE so that `render` (and pin discovery when that module
# cannot be loaded) never depends on importing it.
TARGET_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
TARGET_FILE_RE = re.compile(r"^[A-Za-z0-9_.-]+\.ya?ml$")
LOCAL_USES_RE = re.compile(r"^([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/\.github/workflows/([A-Za-z0-9_.-]+\.ya?ml)@([A-Za-z0-9._/-]{1,200})$")
LOCAL_USES_LINE_RE = re.compile(r"^\s*(?:-\s+)?uses:\s*['\"]?([^'\"\s#]+)['\"]?\s*(?:#.*)?$")
LOCAL_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]{0,99}$")
CALLER_RE = re.compile(r"^(?:\.github/workflows|workflow-templates)/[A-Za-z0-9_.-]+\.ya?ml$")
DISPLAY_REF_RE = re.compile(r"^[A-Za-z0-9._-][A-Za-z0-9._/-]{0,39}$")
BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]{1,200}$")
INPUT_TYPES = ("string", "boolean", "number")

OUTCOMES = ("verified", "missing", "unknown")
REASONS = {
	"verified": ("ok",),
	"missing": ("file_absent", "commit_not_found", "no_workflow_call"),
	"unknown": (
		"api_error", "repo_unreadable", "sha_unreachable", "reachability_unknown",
		"interface_unparsed", "owner_not_allowed", "ref_not_sha",
		"cap_exceeded", "helper_error",
	),
}
STATUSES = ("none", "ok", "partial", "disabled", "unavailable")
REACHABLE_FROM = ("default", "stable")

ROLE_RULES = {
	"reviewer": (
		"RULE: a `verified` pin's existence, reachability and declared interface are not a finding; check the caller's `with:` / `secrets:` keys against the names listed here.",
		"RULE: an `unknown` pin is a non-blocking note that a person needs to check the pin; never ask to delete the job for it.",
		"RULE: a `missing` pin (file absent at that SHA) is a blocking finding.",
		"RULE: security findings about the call (for example `secrets: inherit` passed to the callee) are unaffected by these facts.",
	),
	"consolidator": (
		"RULE: reject findings that contradict a `verified` entry (for example \"the pin is unverified\" or \"the callee does not declare input X\" when X is listed).",
		"RULE: keep findings about an `unknown` pin only as non-blocking \"needs human check\" notes.",
		"RULE: keep findings about a `missing` pin blocking. Security findings about the call are unaffected.",
	),
	"editor": (
		"RULE: never delete, comment out or rewrite a job, a `uses:` line or an input because its pin is `verified` or `unknown`.",
		"RULE: remove an input only when the listed `verified` inputs show the callee does not declare it.",
		"RULE: a `missing` pin is fixed as the finding says.",
	),
	"judge": (
		"RULE: never mark the project failed only because \"a person must verify the pin\" when the pin is `verified`.",
		"RULE: report an `unknown` pin as a human check, not as a failure.",
		"RULE: treat a `missing` pin as a real defect.",
	),
}


def _truthy(value: str | None) -> bool:
	return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def _load_cross_repo_module():
	"""activation_cross_repo.py from this helper's directory, or None."""
	path = Path(__file__).resolve().with_name("activation_cross_repo.py")
	try:
		spec = importlib.util.spec_from_file_location("review_workflow_pin_facts_cross_repo", path)
		if spec is None or spec.loader is None:
			return None
		module = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(module)
		for attr in ("USES_LINE_RE", "_parse_callee_uses", "SHA_RE", "_quote", "_gh", "Run", "MAX_FILE_BYTES", "_on_block"):
			if not hasattr(module, attr):
				return None
		return module
	except Exception:  # noqa: BLE001 - every pin becomes unknown/helper_error
		return None


def _fallback_parse_uses(uses: str, repo: str) -> dict | None:
	"""Same rules as activation_cross_repo._parse_callee_uses (discovery only)."""
	if not isinstance(uses, str) or uses.startswith("./"):
		return None
	match = LOCAL_USES_RE.match(uses.strip())
	if not match:
		return None
	owner, name, file_name, ref = match.groups()
	if ".." in ref or ref.startswith("/") or owner in (".", "..") or name in (".", ".."):
		return None
	callee_repo = f"{owner}/{name}"
	if callee_repo.lower() == repo.lower():
		return None
	return {"repo": callee_repo, "file": file_name, "ref": ref}


def _iter_diff_lines(path: Path):
	"""Yield diff lines (no newline), each cut to MAX_DIFF_LINE characters."""
	try:
		handle = path.open("r", encoding="utf-8", errors="replace")
	except OSError:
		return
	with handle:
		while True:
			line = handle.readline(MAX_DIFF_LINE + 1)
			if not line:
				return
			if not line.endswith("\n") and len(line) > MAX_DIFF_LINE:
				# Over-long line: drop its remainder so it cannot pose as a new line.
				while True:
					rest = handle.readline(MAX_DIFF_LINE + 1)
					if not rest or rest.endswith("\n"):
						break
				yield line[:MAX_DIFF_LINE]
				continue
			yield line.rstrip("\n").rstrip("\r")


def find_pins(diff_paths: list[Path], repo: str, module) -> list[dict]:
	"""Distinct added cross-repository pins in first-seen order. No API call."""
	uses_line_re = module.USES_LINE_RE if module is not None else LOCAL_USES_LINE_RE
	parse_uses = (lambda uses: module._parse_callee_uses(uses, repo)) if module is not None else (lambda uses: _fallback_parse_uses(uses, repo))
	pins: list[dict] = []
	index: dict[tuple[str, str, str], dict] = {}
	for diff_path in diff_paths:
		current: str | None = None
		for line in _iter_diff_lines(diff_path):
			if line.startswith("diff --git "):
				current = None
				continue
			if line.startswith("+++ "):
				target = line[4:].strip()
				current = target[2:] if target.startswith("b/") else None
				if current is not None and not CALLER_RE.match(current):
					current = None
				continue
			if current is None or not line.startswith("+"):
				continue
			match = uses_line_re.match(line[1:])
			if not match:
				continue
			callee = parse_uses(match.group(1))
			if not callee:
				continue
			key = (callee["repo"].lower(), callee["file"], callee["ref"])
			pin = index.get(key)
			if pin is None:
				pin = {"repo": callee["repo"], "file": callee["file"], "ref": callee["ref"], "callers": []}
				index[key] = pin
				pins.append(pin)
			if current not in pin["callers"] and len(pin["callers"]) < MAX_CALLERS:
				pin["callers"].append(current)
	return pins


def extract_interface(module, text: str) -> dict | None:
	"""Whitelisted `on.workflow_call` interface, or None when unparsable.

	Deliberately not activation_cross_repo.parse_interface: its `_name` strips
	control characters, so a key such as "bad\\nkey" would come out as the
	valid-looking "badkey". Raw keys are checked against NAME_RE here instead.
	"""
	yaml_mod = getattr(module, "yaml", None)
	if yaml_mod is None:
		return None
	try:
		doc = yaml_mod.safe_load(text)
	except Exception:  # noqa: BLE001 - malformed callee YAML
		return None
	if not isinstance(doc, dict):
		return None
	on = module._on_block(doc)
	declared = (isinstance(on, dict) and "workflow_call" in on) or (isinstance(on, list) and "workflow_call" in on) or on == "workflow_call"
	workflow_call = on.get("workflow_call") if isinstance(on, dict) else None
	if workflow_call is not None and not isinstance(workflow_call, dict):
		# A scalar or list value is not a usable interface; reporting it as an
		# empty "(none declared)" interface would let the editor drop valid inputs.
		return None
	workflow_call = workflow_call if isinstance(workflow_call, dict) else {}
	dropped = 0
	inputs: list[dict] = []
	outputs: list[str] = []
	secrets: list[dict] = []
	raw_inputs = workflow_call.get("inputs") if isinstance(workflow_call.get("inputs"), dict) else {}
	for name, spec in raw_inputs.items():
		if not isinstance(name, str) or not NAME_RE.match(name) or len(inputs) >= MAX_INTERFACE_ITEMS:
			dropped += 1
			continue
		spec = spec if isinstance(spec, dict) else {}
		kind = spec.get("type")
		inputs.append({"name": name, "required": spec.get("required") is True,
			"type": kind if isinstance(kind, str) and kind in INPUT_TYPES else "other"})
	raw_outputs = workflow_call.get("outputs") if isinstance(workflow_call.get("outputs"), dict) else {}
	for name in raw_outputs:
		if not isinstance(name, str) or not NAME_RE.match(name) or len(outputs) >= MAX_INTERFACE_ITEMS:
			dropped += 1
			continue
		outputs.append(name)
	raw_secrets = workflow_call.get("secrets") if isinstance(workflow_call.get("secrets"), dict) else {}
	for name, spec in raw_secrets.items():
		if not isinstance(name, str) or not NAME_RE.match(name) or len(secrets) >= MAX_INTERFACE_ITEMS:
			dropped += 1
			continue
		spec = spec if isinstance(spec, dict) else {}
		secrets.append({"name": name, "required": spec.get("required") is True})
	return {"workflow_call": bool(declared), "inputs": inputs, "outputs": outputs,
		"secrets": secrets, "names_dropped": dropped}


def _http_status(stderr: str) -> int | None:
	match = re.search(r"HTTP (\d{3})", stderr or "")
	return int(match.group(1)) if match else None


class PinChecker:
	"""Per-process caches: one result per pin, one repository read per repository."""

	def __init__(self, module) -> None:
		self.module = module
		self.run = module.Run()
		self.pin_cache: dict[tuple[str, str, str], dict] = {}
		self.repo_cache: dict[str, tuple[str, str | None]] = {}
		self.deadline = time.monotonic() + COLLECT_DEADLINE_SECS

	def _gh(self, args: list[str]) -> tuple[bool, str, int | None]:
		if time.monotonic() >= self.deadline:
			raise TimeoutError("pin facts deadline reached")
		ok, out, err = self.module._gh(self.run, args)
		return ok, out, (None if ok else _http_status(err))

	def repo_info(self, repo: str) -> tuple[str, str | None]:
		"""("ok", default_branch|None) | ("not_found", None) | ("error", None)."""
		key = repo.lower()
		if key not in self.repo_cache:
			ok, out, status = self._gh(["api", f"repos/{repo}", "--jq", ".default_branch"])
			if ok:
				branch = out.strip()
				valid = bool(BRANCH_RE.match(branch)) and ".." not in branch
				self.repo_cache[key] = ("ok", branch if valid else None)
			elif status == 404:
				self.repo_cache[key] = ("not_found", None)
			else:
				self.repo_cache[key] = ("error", None)
		return self.repo_cache[key]

	def _compare(self, repo: str, base: str, sha: str) -> str:
		""""reachable" | "unreachable" | "not_found" | "error"."""
		base_path = urllib.parse.quote(base, safe="/")
		ok, out, status = self._gh(["api", f"repos/{repo}/compare/{base_path}...{sha}", "--jq", ".status"])
		if ok:
			value = out.strip()
			if value in ("identical", "behind"):
				return "reachable"
			if value in ("ahead", "diverged"):
				return "unreachable"
			return "error"
		return "not_found" if status == 404 else "error"

	def reachability(self, repo: str, sha: str) -> tuple[str, str | None]:
		"""(outcome, reason) with reachable_from carried in the reason slot when verified."""
		state, default_branch = self.repo_info(repo)
		default_answer = "error"
		if state == "ok" and default_branch:
			default_answer = self._compare(repo, default_branch, sha)
			if default_answer == "reachable":
				return "reachable", "default"
		# Default branch already is `stable`: reuse its answer (one call saved, §14).
		stable_answer = default_answer if default_branch == "stable" and state == "ok" else self._compare(repo, "stable", sha)
		if stable_answer == "reachable":
			return "reachable", "stable"
		if default_answer == "unreachable" and stable_answer in ("unreachable", "not_found"):
			return "unreachable", None
		return "inconclusive", None

	def check(self, pin: dict) -> dict:
		key = (pin["repo"].lower(), pin["file"], pin["ref"])
		if key not in self.pin_cache:
			self.pin_cache[key] = self._check(pin)
		return self.pin_cache[key]

	def _check(self, pin: dict) -> dict:
		repo, file_name, sha = pin["repo"], pin["file"], pin["ref"]
		result: dict = {"outcome": "unknown", "reason": "api_error", "reachable_from": None}
		path = f"repos/{repo}/contents/.github/workflows/{file_name}"
		ok, text, status = self._gh(["api", "-H", "Accept: application/vnd.github.raw", f"{path}?ref={self.module._quote(sha)}"])
		if ok:
			max_bytes = getattr(self.module, "MAX_FILE_BYTES", FALLBACK_MAX_FILE_BYTES)
			interface = None if len(text.encode("utf-8")) > max_bytes else extract_interface(self.module, text)
			if interface is None:
				result["reason"] = "interface_unparsed"
				return result
			result["interface"] = interface
			if not interface["workflow_call"]:
				# The file exists at the SHA but is not reusable: GitHub rejects
				# the call, so this is a real (blocking) defect, not a guess.
				result.update(outcome="missing", reason="no_workflow_call")
				return result
			answer, reachable_from = self.reachability(repo, sha)
			if answer == "reachable":
				result.update(outcome="verified", reason="ok", reachable_from=reachable_from)
			elif answer == "unreachable":
				result["reason"] = "sha_unreachable"
			else:
				result["reason"] = "reachability_unknown"
			return result
		if status != 404:
			return result
		ok, _out, status = self._gh(["api", f"repos/{repo}/commits/{sha}", "--jq", ".sha"])
		if ok:
			result.update(outcome="missing", reason="file_absent")
			return result
		if status in (404, 422):
			# GitHub also answers 404 for a repository the token cannot read;
			# only a readable repository makes the missing commit conclusive.
			state, _branch = self.repo_info(repo)
			if state == "ok":
				result.update(outcome="missing", reason="commit_not_found")
			elif state == "not_found":
				result["reason"] = "repo_unreadable"
		return result


def _pin_record(pin: dict, outcome: str, reason: str, interface: dict | None = None, reachable_from: str | None = None) -> dict:
	interface = interface or {}
	return {
		"repo": pin["repo"],
		"file": pin["file"],
		"sha": pin["ref"],
		"target": f"{pin['repo']}/.github/workflows/{pin['file']}",
		"outcome": outcome,
		"reason": reason,
		"reachable_from": reachable_from,
		"callers": list(pin.get("callers") or [])[:MAX_CALLERS],
		"inputs": list(interface.get("inputs") or []),
		"outputs": list(interface.get("outputs") or []),
		"secrets": list(interface.get("secrets") or []),
		"names_dropped": int(interface.get("names_dropped") or 0),
	}


def _log_sha(ref: str) -> str:
	return re.sub(r"[^A-Za-z0-9._/-]", "", str(ref))[:40] or "-"


def _log_pin(record: dict) -> None:
	print(
		f"{LOG_PREFIX} target={record['target']} sha={_log_sha(record['sha'])} "
		f"outcome={record['outcome']} reason={record['reason']}",
		file=sys.stderr,
	)


def _document(status: str, api_calls: int, pins: list[dict], omitted: int = 0) -> dict:
	return {"schema": SCHEMA, "status": status, "api_calls": api_calls, "pins": pins, "pins_omitted": omitted}


def _write_atomic(out_path: Path, document: dict) -> None:
	out_path.parent.mkdir(parents=True, exist_ok=True)
	fd, tmp_name = tempfile.mkstemp(prefix=".workflow_pin_facts.", dir=str(out_path.parent))
	try:
		with os.fdopen(fd, "w", encoding="utf-8") as handle:
			json.dump(document, handle, ensure_ascii=True, sort_keys=True)
			handle.write("\n")
		os.replace(tmp_name, out_path)
	except Exception:
		try:
			os.unlink(tmp_name)
		except OSError:
			pass
		raise


def collect(repo: str, diff_paths: list[Path], max_pins: int) -> dict:
	if not _truthy(os.environ.get("REVIEW_WORKFLOW_PIN_FACTS_ENABLED", "true")):
		return _document("disabled", 0, [])
	if not TARGET_REPO_RE.match(repo or ""):
		return _document("unavailable", 0, [])
	module = _load_cross_repo_module()
	pins = find_pins(diff_paths, repo, module)
	if not pins:
		return _document("none" if module is not None else "unavailable", 0, [])
	records: list[dict] = []
	omitted = 0
	if module is None:
		for pin in pins:
			if len(records) >= MAX_RECORDED_PINS:
				omitted += 1
				continue
			records.append(_pin_record(pin, "unknown", "helper_error"))
		return _document("unavailable", 0, records, omitted)
	checker = PinChecker(module)
	owner = repo.split("/", 1)[0].lower()
	fetched = 0
	for pin in pins:
		if len(records) >= MAX_RECORDED_PINS:
			omitted += 1
			continue
		if pin["repo"].split("/", 1)[0].lower() != owner:
			records.append(_pin_record(pin, "unknown", "owner_not_allowed"))
			continue
		if not module.SHA_RE.match(pin["ref"]):
			records.append(_pin_record(pin, "unknown", "ref_not_sha"))
			continue
		if fetched >= max_pins:
			records.append(_pin_record(pin, "unknown", "cap_exceeded"))
			continue
		fetched += 1
		try:
			result = checker.check(pin)
		except Exception:  # noqa: BLE001 - fail open: unknown, never verified
			result = {"outcome": "unknown", "reason": "helper_error", "reachable_from": None}
		records.append(_pin_record(pin, result["outcome"], result["reason"], result.get("interface"), result.get("reachable_from")))
	status = "partial" if any(record["outcome"] == "unknown" for record in records) else "ok"
	return _document(status, checker.run.api_calls, records, omitted)


def cmd_collect(args: argparse.Namespace) -> int:
	try:
		max_pins = int(args.max_pins)
	except (TypeError, ValueError):
		max_pins = DEFAULT_MAX_PINS
	max_pins = max(1, min(MAX_MAX_PINS, max_pins))
	diff_paths = [Path(item) for item in (args.diff_file or []) if item]
	try:
		document = collect(args.repo or "", diff_paths, max_pins)
	except Exception:  # noqa: BLE001 - fail open
		document = _document("unavailable", 0, [])
	for record in document["pins"]:
		_log_pin(record)
	try:
		_write_atomic(Path(args.out), document)
	except Exception:  # noqa: BLE001 - no facts file means no block
		print(f"{LOG_PREFIX} target=- sha=- outcome=unknown reason=helper_error", file=sys.stderr)
	return 0


def _valid_pin(entry: object) -> dict | None:
	"""Re-validated pin from a facts file, or None. Never trusts free text."""
	if not isinstance(entry, dict):
		return None
	repo, file_name, sha = entry.get("repo"), entry.get("file"), entry.get("sha")
	outcome, reason = entry.get("outcome"), entry.get("reason")
	if not (isinstance(repo, str) and TARGET_REPO_RE.match(repo) and ".." not in repo):
		return None
	if not (isinstance(file_name, str) and TARGET_FILE_RE.match(file_name)):
		return None
	if outcome not in OUTCOMES or reason not in REASONS[outcome]:
		return None
	if not isinstance(sha, str):
		return None
	if not LOCAL_SHA_RE.match(sha):
		if reason not in ("ref_not_sha", "owner_not_allowed", "helper_error") or not DISPLAY_REF_RE.match(sha) or ".." in sha:
			return None
	if not LOCAL_USES_RE.match(f"{repo}/.github/workflows/{file_name}@{sha}"):
		return None
	reachable_from = entry.get("reachable_from")
	if outcome != "verified" or reachable_from not in REACHABLE_FROM:
		reachable_from = None
	callers = [c for c in (entry.get("callers") or []) if isinstance(c, str) and CALLER_RE.match(c)][:MAX_CALLERS] if isinstance(entry.get("callers"), list) else []
	inputs = []
	for item in entry.get("inputs") or [] if isinstance(entry.get("inputs"), list) else []:
		if isinstance(item, dict) and isinstance(item.get("name"), str) and NAME_RE.match(item["name"]):
			kind = item.get("type") if item.get("type") in INPUT_TYPES else "other"
			inputs.append(f"{item['name']}(required={'true' if item.get('required') is True else 'false'},type={kind})")
	outputs = [o for o in (entry.get("outputs") or []) if isinstance(o, str) and NAME_RE.match(o)] if isinstance(entry.get("outputs"), list) else []
	secrets = []
	for item in entry.get("secrets") or [] if isinstance(entry.get("secrets"), list) else []:
		if isinstance(item, dict) and isinstance(item.get("name"), str) and NAME_RE.match(item["name"]):
			secrets.append(f"{item['name']}(required={'true' if item.get('required') is True else 'false'})")
	dropped = entry.get("names_dropped")
	dropped = dropped if isinstance(dropped, int) and not isinstance(dropped, bool) and 0 <= dropped < 10**6 else 0
	return {
		"target": f"{repo}/.github/workflows/{file_name}", "sha": sha, "outcome": outcome, "reason": reason,
		"reachable_from": reachable_from, "callers": callers, "inputs": inputs[:MAX_INTERFACE_ITEMS],
		"outputs": outputs[:MAX_INTERFACE_ITEMS], "secrets": secrets[:MAX_INTERFACE_ITEMS], "names_dropped": dropped,
	}


def render(facts_path: Path, role: str) -> str:
	if role not in ROLE_RULES:
		return ""
	try:
		document = json.loads(facts_path.read_text(encoding="utf-8"))
	except (OSError, ValueError):
		return ""
	if not isinstance(document, dict) or document.get("schema") != SCHEMA:
		return ""
	if document.get("status") not in STATUSES or document.get("status") == "disabled":
		return ""
	raw_pins = document.get("pins")
	if not isinstance(raw_pins, list):
		return ""
	pins = [pin for pin in (_valid_pin(entry) for entry in raw_pins[:MAX_RECORDED_PINS]) if pin is not None]
	if not pins:
		return ""
	lines = ["=== WORKFLOW PIN FACTS (host-checked cross-repository reusable-workflow pins) ==="]
	lines.append("These facts were read on the host from the GitHub API at the pinned SHA; the callee file text is never shown.")
	lines.extend(ROLE_RULES[role])
	for pin in pins:
		severity = " (BLOCKING)" if pin["outcome"] == "missing" else (" (needs human check; non-blocking)" if pin["outcome"] == "unknown" else "")
		lines.append(
			f"UNTRUSTED_DATA: target={pin['target']} sha={pin['sha']} outcome={pin['outcome']}{severity} "
			f"reason={pin['reason']} reachable_from={pin['reachable_from'] or '-'}"
		)
		if pin["callers"]:
			lines.append(f"UNTRUSTED_DATA:   callers: {', '.join(pin['callers'])}")
		if pin["outcome"] == "verified" or pin["inputs"] or pin["outputs"] or pin["secrets"]:
			lines.append(f"UNTRUSTED_DATA:   inputs: {', '.join(pin['inputs']) or '(none declared)'}")
			lines.append(f"UNTRUSTED_DATA:   outputs: {', '.join(pin['outputs']) or '(none declared)'}")
			lines.append(f"UNTRUSTED_DATA:   secrets: {', '.join(pin['secrets']) or '(none declared)'}")
		if pin["names_dropped"]:
			lines.append(f"UNTRUSTED_DATA:   names_dropped: {pin['names_dropped']} (names that are not plain identifiers, or past the first {MAX_INTERFACE_ITEMS} per list, are left out)")
			lines.append("UNTRUSTED_DATA:   interface lists incomplete: do not remove any input or secret of this pin because it is not listed")
	lines.append("=== END WORKFLOW PIN FACTS ===")
	return "\n".join(lines) + "\n"


def cmd_render(args: argparse.Namespace) -> int:
	try:
		text = render(Path(args.facts), args.role)
	except Exception:  # noqa: BLE001 - no block on any error
		text = ""
	if text:
		sys.stdout.write(text)
	return 0


def main(argv: list[str] | None = None) -> int:
	parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
	sub = parser.add_subparsers(dest="command")
	collect_parser = sub.add_parser("collect")
	collect_parser.add_argument("--repo", default="")
	collect_parser.add_argument("--diff-file", action="append", default=[])
	collect_parser.add_argument("--out", required=True)
	collect_parser.add_argument("--max-pins", default=str(DEFAULT_MAX_PINS))
	render_parser = sub.add_parser("render")
	render_parser.add_argument("--facts", required=True)
	render_parser.add_argument("--role", required=True, choices=sorted(ROLE_RULES))
	try:
		args = parser.parse_args(argv)
	except SystemExit:
		return 0
	if args.command == "collect":
		return cmd_collect(args)
	if args.command == "render":
		return cmd_render(args)
	return 0


if __name__ == "__main__":
	sys.exit(main())
