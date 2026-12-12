#!/usr/bin/env python3
"""Cross-repo and external activation gates for activation verification (issue #11183).

`scripts/activation_verify.sh` grades merged work from a read-only snapshot of
one repository. When the merged workflows call a reusable workflow in another
repository, that snapshot shows neither the callee's interface at the pinned
ref, nor whether the callee exists there yet, nor the operator steps the
callee's own verification recorded on the callee repository's
`ai:operator-step` tracker. This helper runs on the host (with GH_TOKEN),
before the credential-free model call, and builds that context.

Usage:
	activation_cross_repo.py context --repo OWNER/REPO --target-dir DIR \
		--files-json PATH --support-dir DIR [--max-callees N]

Input: `--files-json` is a JSON array of changed paths (the verifier's
`activation_files_json`); only `.github/workflows/*.yml|*.yaml` entries are
read, from `--target-dir`. `--support-dir` is the trusted support checkout
holding `scripts/activation_external_gates.json` and, for the broker gate,
`tools/claude-pool-broker/src/index.ts` (also looked up under
`.codex-workflow-src/`, the poller layout).

Output: one JSON object on stdout, always exit 0:
	{"cross_repo_dependencies": [{caller_file, caller_job,
		callee: {repo, file, ref, present_at_ref, present_on_default, default_sha, fetch},
		interface, checks, external_gates, callee_operator_steps, skipped?}],
		"cross_repo_dependencies_status": "ok"|"none"|"partial"|"unavailable"}
and one stderr line:
	ACTIVATION_VERIFY op=cross_repo callees=<n> api_calls=<n> outcome=<status> reason=<token>
		[failed_callees=<repo>/<file>@<ref>,...]
(`failed_callees` only when a callee could not be read: a fetch failure, or
a repository the token cannot see, which GitHub also answers with 404.)

Batching contract (CLAUDE.md §15 / unattended §14): with no cross-repo `uses:`
in the changed workflows, zero API calls. Otherwise: one `user` read for the
pipeline login; per distinct callee (at most --max-callees, default 5, 1-20)
one contents read at the pinned ref, plus one contents read at the default
branch and then one commits read (file present there) or one repository read
(file absent there too, to tell a missing file from a repository the token
cannot read) only when the file is absent at the pinned ref; per distinct
callee repository one `ai:operator-step` tracker listing and one paginated
comment read of its oldest trusted tracker (one call per 100-comment page;
`api_calls` counts every page, a lower bound). At most 26 calls with the default cap, plus
one per tracker page beyond the first. No existing verifier call returns another repository's
files or tracker, so none can be reused.

Fail open: any failed call, and malformed caller or callee YAML, marks the
affected part `partial` and leaves it out, so whatever was read still reaches
the model (deliberate; `partial` is also the status for an unreachable private
callee); only an uncaught error or a usage error prints an empty list with
status `unavailable`. The
verifier then keeps its earlier behaviour for whatever is missing.

Trust: caller YAML (target checkout), callee YAML and tracker text (API) are
untrusted. Only parsed names (cut to 100 characters) leave this helper, never
callee file text; tracker step text is cleaned, stripped of HTML comment
markers and capped at 800 characters. Tracker entries count only when the
pipeline login wrote them, through the same functions
`scripts/operator_step_issue.py` uses (`find_issues`,
`load_entry_comments`, `_authoritative_entry_comments`,
`_unverified_entry_keys`). Owner, repository, file and ref values are checked
against strict patterns before they reach an API path.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import subprocess
import sys
import urllib.parse
from pathlib import Path

try:
	import yaml
except ImportError:  # pragma: no cover - credential-free containers may lack PyYAML
	yaml = None

USES_RE = re.compile(r"^([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/\.github/workflows/([A-Za-z0-9_.-]+\.ya?ml)@([A-Za-z0-9._/-]{1,200})$")
USES_LINE_RE = re.compile(r"^\s*(?:-\s+)?uses:\s*['\"]?([^'\"\s#]+)['\"]?\s*(?:#.*)?$")
WORKFLOW_PATH_RE = re.compile(r"^\.github/workflows/[A-Za-z0-9_.-]+\.ya?ml$")
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
MAX_FILE_BYTES = 256 * 1024
MAX_NAME = 100
MAX_INSTRUCTIONS = 800
MAX_STEPS_PER_CALLEE = 10
DEFAULT_MAX_CALLEES = 5
MAX_MAX_CALLEES = 20
REGISTRY_NAME = "activation_external_gates.json"
REGISTRY_REQUIRED = ("id", "match", "system", "gate", "entry_template", "verify")
SUPPORT_FALLBACK = ".codex-workflow-src"
OPERATOR_STEP_LABEL = "ai:operator-step"


class Run:
	"""Per-run state: API call count, status reasons and caches."""

	def __init__(self) -> None:
		self.api_calls = 0
		self.reasons: list[str] = []
		self.login: str | None = None
		self.login_read = False
		self.failed_callees: list[str] = []

	def partial(self, reason: str) -> None:
		if reason not in self.reasons:
			self.reasons.append(reason)


def _gh(run: Run, args: list[str]) -> tuple[bool, str, str]:
	"""One `gh` call; returns (ok, stdout, stderr). Counts every call."""
	run.api_calls += 1
	try:
		result = subprocess.run(["gh", *args], capture_output=True, text=True, check=False, timeout=60)
	except (OSError, subprocess.SubprocessError) as exc:
		return False, "", str(exc)
	return result.returncode == 0, result.stdout, result.stderr


def _name(value: object) -> str:
	text = value if isinstance(value, str) else str(value)
	text = text.replace("<!--", "").replace("-->", "")
	text = "".join(ch for ch in text if ord(ch) >= 32 and ord(ch) != 127)
	return text.strip()[:MAX_NAME]


def _load_operator_module():
	path = Path(__file__).resolve().with_name("operator_step_issue.py")
	try:
		spec = importlib.util.spec_from_file_location("activation_cross_repo_operator_step_issue", path)
		if spec is None or spec.loader is None:
			return None
		module = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(module)
		return module
	except Exception:  # noqa: BLE001 - steps are skipped, status becomes partial
		return None


def _safe_load(text: str):
	if yaml is None:
		return None
	return yaml.safe_load(text)


def _on_block(doc: object) -> object:
	if not isinstance(doc, dict):
		return None
	# PyYAML loads the bare `on:` key as the boolean True.
	return doc.get("on", doc.get(True))


def _needs(job: dict) -> list[str]:
	needs = job.get("needs")
	if isinstance(needs, str):
		return [needs]
	if isinstance(needs, list):
		return [item for item in needs if isinstance(item, str)]
	return []


def _steps(job: object) -> list[dict]:
	if not isinstance(job, dict) or not isinstance(job.get("steps"), list):
		return []
	return [step for step in job["steps"] if isinstance(step, dict)]


def _action_names(job: object, action: str, default_name: str | None) -> tuple[list[str], bool]:
	"""Literal artifact `with.name` values of `action` steps; True when one is an expression."""
	names: list[str] = []
	indeterminate = False
	for step in _steps(job):
		uses = step.get("uses")
		if not isinstance(uses, str) or not uses.startswith(action + "@"):
			continue
		with_block = step.get("with") if isinstance(step.get("with"), dict) else {}
		name = with_block.get("name")
		if name is None:
			if default_name is not None and default_name not in names:
				names.append(default_name)
			continue
		if not isinstance(name, str) or "${{" in name:
			indeterminate = True
			continue
		if _name(name) not in names:
			names.append(_name(name))
	return names, indeterminate


def _parse_callee_uses(uses: object, repo: str) -> dict | None:
	"""{repo, file, ref} for a valid cross-repo reusable-workflow reference, else None."""
	if not isinstance(uses, str) or uses.startswith("./"):
		return None
	match = USES_RE.match(uses.strip())
	if not match:
		return None
	owner, name, file_name, ref = match.groups()
	if ".." in ref or ref.startswith("/") or owner in (".", "..") or name in (".", ".."):
		return None
	callee_repo = f"{owner}/{name}"
	if callee_repo.lower() == repo.lower():
		return None
	return {"repo": callee_repo, "file": file_name, "ref": ref}


def _read_caller(target_dir: Path, rel: str) -> str | None:
	path = target_dir / rel
	try:
		if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_FILE_BYTES:
			return None
		return path.read_text(encoding="utf-8", errors="replace")
	except OSError:
		return None


def find_dependencies(run: Run, repo: str, target_dir: Path, files: list[str]) -> list[dict]:
	"""Cross-repo reusable-workflow calls in the changed workflow files. No API call."""
	deps: list[dict] = []
	for rel in files:
		if not WORKFLOW_PATH_RE.match(rel):
			continue
		text = _read_caller(target_dir, rel)
		if text is None:
			# A deleted workflow has nothing to scan; one that exists but is a
			# symlink, unreadable or oversized was never scanned, so say so.
			if (target_dir / rel).is_symlink() or (target_dir / rel).exists():
				run.partial("caller_unreadable")
			continue
		doc = None
		parsed = False
		try:
			doc = _safe_load(text)
			parsed = yaml is not None
		except Exception:  # noqa: BLE001 - malformed caller YAML falls back to the regex
			parsed = False
		jobs = doc.get("jobs") if isinstance(doc, dict) else None
		if parsed and isinstance(jobs, dict):
			# Artifacts the caller's own jobs upload are never credited to a callee.
			caller_uploads: list[str] = []
			caller_uploads_indeterminate = False
			for caller_job in jobs.values():
				names, indeterminate = _action_names(caller_job, "actions/upload-artifact", "artifact")
				caller_uploads += [name for name in names if name not in caller_uploads]
				caller_uploads_indeterminate = caller_uploads_indeterminate or indeterminate
			for job_id, job in jobs.items():
				if not isinstance(job, dict):
					continue
				callee = _parse_callee_uses(job.get("uses"), repo)
				if callee is None:
					continue
				with_block = job.get("with") if isinstance(job.get("with"), dict) else {}
				secrets = job.get("secrets")
				downloads: list[str] = []
				downloads_indeterminate = False
				for other_job in jobs.values():
					if isinstance(other_job, dict) and str(job_id) in _needs(other_job):
						names, indeterminate = _action_names(other_job, "actions/download-artifact", None)
						downloads += [name for name in names if name not in downloads and name not in caller_uploads]
						downloads_indeterminate = downloads_indeterminate or indeterminate
				if downloads and caller_uploads_indeterminate:
					downloads_indeterminate = True
				deps.append({
					"caller_file": rel,
					"caller_job": _name(job_id),
					"callee": callee,
					"_caller_text": text,
					"_with": [_name(key) for key in with_block],
					"_secrets": "inherit" if secrets == "inherit" else [_name(key) for key in secrets] if isinstance(secrets, dict) else [],
					"_downloads": downloads,
					"_downloads_indeterminate": downloads_indeterminate,
					"_structured": True,
				})
			continue
		if not parsed:
			run.partial("caller_yaml_unparsed")
		for line in text.splitlines():
			line_match = USES_LINE_RE.match(line)
			callee = _parse_callee_uses(line_match.group(1), repo) if line_match else None
			if callee is not None:
				deps.append({"caller_file": rel, "caller_job": "", "callee": callee, "_caller_text": text, "_structured": False})
	return deps


def _quote(value: str) -> str:
	return urllib.parse.quote(value, safe="")


def fetch_callee(run: Run, callee: dict) -> dict:
	"""Presence at the pinned ref and on the default branch, plus the callee text."""
	path = f"repos/{callee['repo']}/contents/.github/workflows/{callee['file']}"
	result = {"present_at_ref": None, "present_on_default": None, "default_sha": None, "fetch": "failed", "text": None}
	ok, out, err = _gh(run, ["api", "-H", "Accept: application/vnd.github.raw", f"{path}?ref={_quote(callee['ref'])}"])
	if ok:
		if len(out.encode("utf-8")) > MAX_FILE_BYTES:
			# The file exists at the ref; only its text is left out.
			result.update(present_at_ref=True, fetch="too_large")
			return result
		result.update(present_at_ref=True, fetch="ok", text=out)
		return result
	if "HTTP 404" not in err:
		return result
	result["present_at_ref"] = False
	ok, out, err = _gh(run, ["api", "-H", "Accept: application/vnd.github.raw", path])
	if not ok:
		if "HTTP 404" in err:
			# GitHub answers 404 for a repository the token cannot read too; only a
			# readable repository makes the double 404 a confirmed absence.
			repo_ok, _out, repo_err = _gh(run, ["api", f"repos/{callee['repo']}", "--jq", ".full_name"])
			if repo_ok:
				result.update(present_on_default=False, fetch="ok")
			elif "HTTP 404" in repo_err:
				result.update(present_at_ref=None, fetch="unreachable")
			else:
				# A 5xx, rate limit or timeout proves nothing about access.
				result.update(present_at_ref=None)
		return result
	too_large = len(out.encode("utf-8")) > MAX_FILE_BYTES
	# An oversized file still exists; only its text is left out. The commits
	# read needs the path only, so `default_sha` is read either way.
	result.update(present_on_default=True, text=None if too_large else out)
	ok, out, _err = _gh(run, ["api", f"repos/{callee['repo']}/commits?path={_quote('.github/workflows/' + callee['file'])}&per_page=1"])
	try:
		sha = json.loads(out)[0]["sha"] if ok else None
	except (ValueError, LookupError, TypeError):
		sha = None
	# The contents read succeeded, so the callee was read; a failed commits
	# read only leaves `default_sha` unknown (reported as its own reason).
	result.update(fetch="too_large" if too_large else "ok")
	if isinstance(sha, str) and SHA_RE.match(sha):
		result.update(default_sha=sha)
	else:
		result["default_sha_failed"] = True
	return result


def parse_interface(text: str | None) -> dict | None:
	"""The callee's `on.workflow_call` interface and its uploaded artifact names."""
	if text is None or yaml is None:
		return None
	try:
		doc = yaml.safe_load(text)
	except Exception:  # noqa: BLE001 - malformed callee YAML: no interface
		return None
	if not isinstance(doc, dict):
		return None
	on = _on_block(doc)
	workflow_call = on.get("workflow_call") if isinstance(on, dict) else None
	declared = isinstance(on, dict) and "workflow_call" in on or (isinstance(on, list) and "workflow_call" in on) or on == "workflow_call"
	workflow_call = workflow_call if isinstance(workflow_call, dict) else {}
	inputs = []
	for name, spec in (workflow_call.get("inputs") or {}).items() if isinstance(workflow_call.get("inputs"), dict) else []:
		spec = spec if isinstance(spec, dict) else {}
		inputs.append({"name": _name(name), "required": spec.get("required") is True,
			"type": _name(spec.get("type", "")), "has_default": "default" in spec})
	outputs = [_name(name) for name in workflow_call["outputs"]] if isinstance(workflow_call.get("outputs"), dict) else []
	secrets = []
	for name, spec in (workflow_call.get("secrets") or {}).items() if isinstance(workflow_call.get("secrets"), dict) else []:
		spec = spec if isinstance(spec, dict) else {}
		secrets.append({"name": _name(name), "required": spec.get("required") is True})
	uploads: list[str] = []
	uploads_indeterminate = False
	jobs = doc.get("jobs") if isinstance(doc.get("jobs"), dict) else {}
	for job in jobs.values():
		if isinstance(job, dict) and isinstance(job.get("uses"), str):
			# A nested reusable workflow may upload artifacts this file never names.
			uploads_indeterminate = True
		names, indeterminate = _action_names(job, "actions/upload-artifact", "artifact")
		uploads += [name for name in names if name not in uploads]
		uploads_indeterminate = uploads_indeterminate or indeterminate
	return {"workflow_call": bool(declared), "inputs": inputs, "outputs": outputs, "secrets": secrets,
		"uploads": uploads, "uploads_indeterminate": uploads_indeterminate}


def interface_checks(dep: dict, interface: dict) -> dict:
	"""Deterministic caller/callee mismatches."""
	with_keys = dep["_with"]
	declared_inputs = {item["name"] for item in interface["inputs"]}
	passed_secrets = dep["_secrets"]
	inherit = passed_secrets == "inherit"
	checks = {
		"missing_required_inputs": [item["name"] for item in interface["inputs"]
			if item["required"] and not item["has_default"] and item["name"] not in with_keys],
		"unknown_inputs": [key for key in with_keys if key not in declared_inputs] if interface["workflow_call"] else [],
		"missing_required_secrets": [] if inherit else [item["name"] for item in interface["secrets"]
			if item["required"] and item["name"] not in passed_secrets],
		"unpassed_optional_secrets": [] if inherit else [item["name"] for item in interface["secrets"]
			if not item["required"] and item["name"] not in passed_secrets],
		"artifacts_not_uploaded": [],
		"outputs_unread": [],
	}
	if not dep["_downloads_indeterminate"] and not interface["uploads_indeterminate"]:
		checks["artifacts_not_uploaded"] = [name for name in dep["_downloads"] if name not in interface["uploads"]]
	if dep["_downloads"]:
		# Only reported while the caller downloads an artifact: an output a
		# caller ignores is normal, but one it ignores while it expects the
		# same data as an artifact is the #6092 mismatch.
		caller_text = dep["_caller_text"]
		job = re.escape(dep["caller_job"])
		checks["outputs_unread"] = [name for name in interface["outputs"]
			if not re.search(rf"needs\.{job}\.outputs(?:\.{re.escape(name)}\b|\s*\[\s*['\"]{re.escape(name)}['\"]\s*\]|\s*\}}|\s*\))", caller_text)]
	return checks


def _git_ref(ref: str) -> str:
	if ref == "stable":
		return "refs/tags/stable"
	if SHA_RE.match(ref):
		return ref
	if re.fullmatch(r"v\d+(?:\.\d+)*", ref):
		# Version pins such as `v1` or `v1.2.3` are tags, never branches.
		return f"refs/tags/{ref}"
	return f"refs/heads/{ref}"


def _safe_relative(path: object) -> str | None:
	if not isinstance(path, str) or not path or path.startswith("/") or "\\" in path:
		return None
	if any(part in ("", ".", "..") for part in path.split("/")):
		return None
	return path


def load_registry(run: Run, support_dir: Path) -> list[dict]:
	path = support_dir / "scripts" / REGISTRY_NAME
	if not path.is_file():
		path = support_dir / SUPPORT_FALLBACK / "scripts" / REGISTRY_NAME
	try:
		registry = json.loads(path.read_text(encoding="utf-8"))
	except (OSError, ValueError):
		run.partial("registry_unavailable")
		return []
	if not isinstance(registry, dict) or registry.get("version") != 1 or not isinstance(registry.get("gates"), list):
		run.partial("registry_invalid")
		return []
	gates = []
	for gate in registry["gates"]:
		if (not isinstance(gate, dict) or any(not isinstance(gate.get(key), (str, list)) for key in REGISTRY_REQUIRED)
				or not isinstance(gate["match"], list) or not gate["match"]
				or any(not isinstance(item, str) or not item for item in gate["match"])
				or any(not isinstance(gate[key], str) for key in REGISTRY_REQUIRED if key != "match")):
			run.partial("registry_invalid")
			continue
		gates.append(gate)
	return gates


def _source_allowlist(support_dir: Path, spec: dict) -> list[str] | None:
	rel = _safe_relative(spec.get("path"))
	symbol = spec.get("symbol")
	if rel is None or not isinstance(symbol, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", symbol):
		return None
	# The poller's SUPPORT_DIR is the target checkout; its trusted support copy wins.
	for base in (support_dir / SUPPORT_FALLBACK, support_dir):
		path = base / rel
		try:
			if path.is_symlink() or not path.is_file():
				continue
			text = path.read_text(encoding="utf-8", errors="replace")
		except OSError:
			continue
		match = re.search(rf"(?:const|let|var)\s+{symbol}\b[^=]*=\s*Object\.freeze\(\s*\[(.*?)\]\s*\)", text, re.S)
		if not match:
			return None
		return [double or single for double, single in re.findall(r"\"([^\"\\\n]*)\"|'([^'\\\n]*)'", match.group(1))]
	return None


def external_gates(gates: list[dict], support_dir: Path, callee: dict, callee_text: str | None, caller_text: str) -> list[dict]:
	found = []
	haystacks = [text for text in (callee_text, caller_text) if isinstance(text, str)]
	for gate in gates:
		if not any(needle in text for needle in gate["match"] for text in haystacks):
			continue
		entry = gate["entry_template"]
		for placeholder, value in (("{repo}", callee["repo"]), ("{file}", callee["file"]),
				("{git_ref}", _git_ref(callee["ref"])), ("{ref}", callee["ref"])):
			entry = entry.replace(placeholder, value)
		item = {"id": gate["id"], "system": gate["system"], "gate": gate["gate"], "entry": entry, "verify": gate["verify"]}
		spec = gate.get("source_allowlist")
		if isinstance(spec, dict):
			allowlist = _source_allowlist(support_dir, spec)
			item["source_repo"] = spec.get("source_repo") if isinstance(spec.get("source_repo"), str) else ""
			item["source_path"] = spec.get("path") if isinstance(spec.get("path"), str) else ""
			item["in_source_allowlist"] = None if allowlist is None else callee["file"] in allowlist
		found.append(item)
	return found


def _clean_text(module, value: str, limit: int) -> str:
	try:
		text = module._clean(value, limit)
	except Exception:  # noqa: BLE001 - a non-string field is dropped
		return ""
	return " ".join("".join(ch for ch in text if ord(ch) >= 32 or ch == "\n").split())[:limit]


def tracker_entries(run: Run, module, callee_repo: str) -> list[dict] | None:
	"""Authoritative, not-done entries of the callee repository's oldest tracker."""
	if not run.login_read:
		run.login_read = True
		ok, out, _err = _gh(run, ["api", "user", "--jq", ".login"])
		run.login = out.strip() if ok and out.strip() else None
	if not run.login:
		run.partial("login_unavailable")
		return None
	ok, out, _err = _gh(run, ["api", f"repos/{callee_repo}/issues?labels={OPERATOR_STEP_LABEL}&state=open&per_page=30"])
	try:
		issues = json.loads(out) if ok else None
	except ValueError:
		issues = None
	if not isinstance(issues, list):
		run.partial("tracker_listing_failed")
		return None
	trackers = module.find_issues(issues)
	if not trackers:
		return []
	tracker = trackers[0]
	run.api_calls += 1
	try:
		comments = module.load_entry_comments(callee_repo, tracker["number"])
		# `--paginate` reads one page per 100 comments; count each extra page.
		# A lower bound: pages whose comments the loader drops are not counted.
		run.api_calls += max(0, (len(comments) - 1) // 100)
		latest = module._authoritative_entry_comments(comments, run.login)
		unverified = set(module._unverified_entry_keys(comments, latest))
	except Exception:  # noqa: BLE001 - ApiError or a malformed page: no steps
		run.partial("tracker_comments_failed")
		return None
	entries = []
	for key, comment in sorted(latest.items(), key=lambda item: item[1]["id"]):
		if key in unverified:
			continue
		body = str(comment.get("body") or "").replace("\r\n", "\n")
		lines = [line.strip() for line in body.split("\n")]
		if any(module.DONE_RE.match(line) or module.DONE_HEAD_RE.match(line) or module.RESOLVED_RE.match(line) for line in lines):
			continue
		blocks = module._unticked_step_blocks(body)
		if not blocks:
			continue
		steps = []
		for title, indented in blocks:
			dormant_match = module.DORMANT_LINE_RE.match(indented[-1]) if indented else None
			instructions = indented[:-1] if dormant_match else indented
			steps.append({
				"title": _clean_text(module, title, 200),
				"instructions": _clean_text(module, "\n".join(instructions), MAX_INSTRUCTIONS),
				"dormant": _clean_text(module, dormant_match.group(1), 300) if dormant_match else "",
			})
		url = comment.get("html_url")
		entries.append({
			"repo": callee_repo,
			"tracker": tracker["number"],
			"key": key,
			"comment_id": comment["id"],
			"url": url if isinstance(url, str) and re.fullmatch(r"https://github\.com/[A-Za-z0-9_./#-]{1,300}", url) else "",
			"_body": body,
			"steps": steps,
		})
	return entries


def build(repo: str, target_dir: Path, files: list[str], support_dir: Path, max_callees: int) -> tuple[dict, Run]:
	run = Run()
	deps = find_dependencies(run, repo, target_dir, files)
	if not deps:
		status = "partial" if run.reasons else "none"
		return {"cross_repo_dependencies": [], "cross_repo_dependencies_status": status}, run
	callee_keys: list[tuple[str, str, str]] = []
	for dep in deps:
		callee_key = (dep["callee"]["repo"].lower(), dep["callee"]["file"], dep["callee"]["ref"])
		if callee_key not in callee_keys:
			callee_keys.append(callee_key)
	processed = set(callee_keys[:max_callees])
	if len(callee_keys) > max_callees:
		run.partial("cap")
	module = _load_operator_module()
	if module is None:
		run.partial("operator_module_unavailable")
	gates = load_registry(run, support_dir)
	fetched: dict = {}
	tracker_cache: dict = {}
	steps_cache: dict = {}
	output = []
	for dep in deps:
		callee = dep["callee"]
		callee_key = (callee["repo"].lower(), callee["file"], callee["ref"])
		item = {"caller_file": dep["caller_file"], "caller_job": dep["caller_job"], "callee": dict(callee)}
		if callee_key not in processed:
			item["skipped"] = "cap"
			output.append(item)
			continue
		if callee_key not in fetched:
			fetched[callee_key] = fetch_callee(run, callee)
			if fetched[callee_key]["fetch"] != "ok":
				run.partial({"unreachable": "callee_unreachable", "too_large": "callee_too_large"}.get(fetched[callee_key]["fetch"], "callee_fetch_failed"))
				if fetched[callee_key]["fetch"] != "too_large":
					# A present but oversized callee was read; it is no read failure.
					run.failed_callees.append(f"{callee['repo']}/{callee['file']}@{callee['ref']}")
			if fetched[callee_key].get("default_sha_failed"):
				run.partial("default_sha_unavailable")
		result = fetched[callee_key]
		item["callee"].update({key: result[key] for key in ("present_at_ref", "present_on_default", "default_sha", "fetch")})
		interface = parse_interface(result["text"])
		if result["text"] is not None and interface is None:
			run.partial("callee_yaml_unparsed")
		if not dep["_structured"]:
			run.partial("caller_interface_unparsed")
		item["interface"] = None if interface is None else {key: interface[key] for key in ("workflow_call", "inputs", "outputs", "secrets", "uploads")}
		item["checks"] = interface_checks(dep, interface) if interface is not None and dep["_structured"] else {}
		item["external_gates"] = external_gates(gates, support_dir, callee, result["text"], dep["_caller_text"])
		# Built once per distinct callee, so the step cap holds per callee; every
		# dependency on the same callee carries that same capped list.
		if callee_key not in steps_cache:
			steps: list[dict] = []
			if module is not None and result["fetch"] in ("ok", "too_large") and (result["present_at_ref"] or result["present_on_default"]):
				repo_key = callee["repo"].lower()
				if repo_key not in tracker_cache:
					tracker_cache[repo_key] = tracker_entries(run, module, callee["repo"])
				count = 0
				for entry in tracker_cache[repo_key] or []:
					# A trailing `.` ends a sentence unless a name character follows it.
					if count >= MAX_STEPS_PER_CALLEE or not re.search(rf"(?<![A-Za-z0-9_.-]){re.escape(callee['file'])}(?![A-Za-z0-9_-]|\.[A-Za-z0-9_])", entry["_body"]):
						continue
					kept = entry["steps"][:MAX_STEPS_PER_CALLEE - count]
					count += len(kept)
					steps.append({key: value for key, value in entry.items() if key != "_body"} | {"steps": kept})
			steps_cache[callee_key] = steps
		item["callee_operator_steps"] = steps_cache[callee_key]
		output.append(item)
	status = "partial" if run.reasons else "ok"
	return {"cross_repo_dependencies": output, "cross_repo_dependencies_status": status}, run


def _log(callees: int, run: Run | None, status: str, reason: str) -> None:
	# Callee names passed the strict USES_RE pattern, so they are log-safe.
	failed = f" failed_callees={','.join(run.failed_callees)}" if run and run.failed_callees else ""
	print(f"ACTIVATION_VERIFY op=cross_repo callees={callees} api_calls={run.api_calls if run else 0} "
		f"outcome={status} reason={reason}{failed}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
	parser = argparse.ArgumentParser(description="Cross-repo activation gates for activation_verify.sh")
	sub = parser.add_subparsers(dest="command")
	context = sub.add_parser("context", help="print the cross-repo activation context as JSON")
	context.add_argument("--repo", required=True)
	context.add_argument("--target-dir", required=True)
	context.add_argument("--files-json", required=True)
	context.add_argument("--support-dir", required=True)
	context.add_argument("--max-callees", default=str(DEFAULT_MAX_CALLEES))
	try:
		args = parser.parse_args(argv)
	except SystemExit:
		print(json.dumps({"cross_repo_dependencies": [], "cross_repo_dependencies_status": "unavailable"}))
		_log(0, None, "unavailable", "usage")
		return 0
	run: Run | None = None
	try:
		if args.command != "context" or not REPO_RE.match(args.repo):
			raise ValueError("usage")
		try:
			max_callees = int(args.max_callees)
		except ValueError:
			max_callees = DEFAULT_MAX_CALLEES
		if not 1 <= max_callees <= MAX_MAX_CALLEES:
			max_callees = DEFAULT_MAX_CALLEES
		try:
			files = json.loads(Path(args.files_json).read_text(encoding="utf-8"))
		except (OSError, ValueError) as exc:
			raise ValueError("files_unreadable") from exc
		if not isinstance(files, list) or not all(isinstance(name, str) for name in files):
			raise ValueError("files_unreadable")
		payload, run = build(args.repo, Path(args.target_dir), files, Path(args.support_dir), max_callees)
	except Exception as exc:  # noqa: BLE001 - fail open: the verifier keeps its earlier context
		reason = str(exc) if isinstance(exc, ValueError) and re.fullmatch(r"[a-z_]{1,40}", str(exc)) else type(exc).__name__
		print(json.dumps({"cross_repo_dependencies": [], "cross_repo_dependencies_status": "unavailable"}))
		_log(0, run, "unavailable", reason)
		return 0
	print(json.dumps(payload))
	callees = len({(item["callee"]["repo"].lower(), item["callee"]["file"], item["callee"]["ref"])
		for item in payload["cross_repo_dependencies"] if "skipped" not in item})
	status = payload["cross_repo_dependencies_status"]
	_log(callees, run, status, ",".join(run.reasons) if run.reasons else "-")
	return 0


if __name__ == "__main__":
	sys.exit(main())
