#!/usr/bin/env python3
"""Model-provider outage handling for review/autofix (issue #6633, re-issue of #5773).

A repo-wide model-provider outage (OpenRouter out of credits, a revoked key,
sustained 429/5xx) used to be recorded as a separate defect on every open PR:
identical-failure caps, `ai:review-blocked` labels and per-PR heal issues
(2026-09-30: 35 capped PRs, 23 labelled PRs, 13 labelled issues). This helper
lets the failure path name such a failure `provider_unavailable`, records one
repo-wide tracker issue (label `ai:provider-outage`) with one alert, and lets
the scheduled sweep resume work once a live probe succeeds.

Subcommands (all fail open: an unexpected error prints a log line and exits 0):

  classify   Evidence regex over pipeline logs, confirmed by a live provider
             probe. Prints `reason=provider_unavailable provider= status=` or
             `reason=none`. Evidence alone never classifies (a PR can quote
             "402 Payment Required"); a missing key or an unknown probe gives
             `none`, which is the legacy behaviour. With --pool-reason-file
             (issue #12038) a Claude key broker outage classifies without an
             OpenRouter probe: the trusted pool step reason is
             broker_unavailable_000/429/5xx and the logs carry a pipeline
             `AI_ENGINE_FALLBACK_REFUSED role= reason=no_credential` line;
             the result names provider `claude-broker`, status `broker_<code>`.
  probe      The live probe alone: `outcome=up|down|unknown status=`.
  open       Open (or reuse) the tracker of one kind; prints `alert=0|1`,
             writes the alert text to --alert-out when this call opened it.
  close      Close an open tracker of one kind (Claude pool capacity cleared).
  mark-label Post the `ai:provider-outage-label:v1` marker on an item whose
             `ai:review-blocked` label an outage caused.
  capacity-resume
             Hourly Claude capacity-wait pass (issue #7370, orchestrate_poll.yml):
             list the items waiting on the open kind=capacity tracker
             (`ai:claude-capacity-wait-item:v1` markers by the GH_PAT login)
             and, once an account is usable, re-dispatch waiting PRs, replay
             the waiting issue's command, re-run waiting runs, record each in
             `<!-- ai:claude-capacity-wait-resume:v1 done=... -->`, then close
             the tracker with one alert. `close --kind capacity` answers
             `pending_waits` while items are still waiting. The same pass
             resumes an open kind=outage provider=claude-broker tracker
             (issue #12038) once the pool step got an account: it re-dispatches
             the marker-backed review-blocked PRs, removes those labels and
             closes the tracker. A broker tracker (either kind) still open
             24 h after it opened is capped once: `ai:needs-human` on its
             items, a cap marker, one alert to --cap-alert-out.
  sweep      Scheduled pass: pause while an outage tracker is open and the
             probe is not up; on recovery re-dispatch the PRs whose newest
             current-head failure marker is `provider_unavailable`, remove
             marker-backed outage labels, re-run (opt-in) or report release
             runs, close the tracker and write one "recovered" alert. An
             open claude-broker outage tracker only pauses the sweep: the
             OpenRouter probe says nothing about the broker, so the poller's
             capacity-resume pass resumes it (issue #12038).

Markers (trusted only when written by the GH_PAT login, never by anyone else):
  tracker body:  <!-- ai:provider-outage:v1 kind=<outage|capacity> provider=<p> status=<s> opened_at=<iso> -->
  resume line:   <!-- ai:provider-outage-resume:v1 prs=<csv> labels=<item:pr csv> release_runs=<csv> -->
  tracker comment: <!-- ai:provider-outage-release-run:v1 run=<id> workflow=<file> -->
  item comment:  <!-- ai:provider-outage-label:v1 item=<n> pr=<p> head=<sha> run=<id> [provider=claude-broker] -->
  cap line:      <!-- ai:provider-outage-cap:v1 at=<iso> items=<csv> -->  (claude-broker trackers, #12038;
                 items= are the numbers handed to a person, which the automatic resume skips)

Batching contract (CLAUDE.md §15 / unattended §14):
  - Every tracker lookup is one `GET issues?labels=ai:provider-outage&state=open`;
    `GET /user` follows only when that list is non-empty (or before a create).
  - `open` adds one POST (create) and one more list after a 5 s settle; a
    duplicate it created costs one PATCH (close).
  - `sweep` with no open tracker costs the single list call. While an outage
    is open it adds one probe (two HTTPS calls to the provider, no GitHub
    call). On recovery: one GraphQL call per 50 open PRs (head SHA and the
    latest 100 comments), a paginated REST comment read only for a PR with
    more than 100 comments and no decisive marker in that window, one
    `gh workflow run` per resumed PR (capped by
    PROVIDER_OUTAGE_RESUME_MAX_DISPATCH), one `issues?labels=ai:review-blocked`
    listing plus one paginated comment read per labelled item, one label
    DELETE per marker-backed label, one tracker comment read, one PATCH of
    the resume marker per batch, and one comment + close.
  - `capacity-resume` reuses the single tracker listing for the
    claude-broker outage tracker (no extra listing): one probe-marker PATCH,
    then on recovery the `sweep` recovery calls above. The 24 h cap adds one
    PATCH for the cap marker, one label POST per capped item, one label
    DELETE per capped capacity item and one PATCH for the done markers.
    A recovery past the cap first reads one `issues?labels=ai:needs-human`
    listing (only when a target exists), so a cap whose PATCH failed is
    recorded before anything resumes.
  - Failure: a failed read skips that item for this tick; the tracker stays
    open and the next tick retries.

Environment (defaults live here, unattended §8):
  PROVIDER_OUTAGE_CLASSIFY_ENABLED (true), PROVIDER_OUTAGE_RESUME_ENABLED (true),
  PROVIDER_OUTAGE_RELEASE_RERUN_ENABLED (false), PROVIDER_OUTAGE_PROBE_MODEL
  (openai/gpt-6-luna), PROVIDER_OUTAGE_RESUME_MAX_DISPATCH (50),
  PROVIDER_OUTAGE_REVIEW_WORKFLOW (internal-review.yml here, ai-review.yml in
  consumers), OPENROUTER_API_KEY (probe only; never printed), REPOSITORY.

Log prefix: PROVIDER_OUTAGE.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Iterable

SOURCE_REPO = "shubhodeep1/coding-workflows"
TRACKER_LABEL = "ai:provider-outage"
REVIEW_BLOCKED_LABEL = "ai:review-blocked"
PROVIDER_UNAVAILABLE_REASON = "provider_unavailable"
# Claude capacity wait (issue #7370). Literal copy of
# workflow_failure_heal.PAUSE_FAILURE_REASONS (this helper is staged alone in
# several jobs, so it never imports that module); a test pins them equal.
CLAUDE_CAPACITY_REASON = "claude_capacity"
PAUSE_FAILURE_REASONS = frozenset({PROVIDER_UNAVAILABLE_REASON, CLAUDE_CAPACITY_REASON})
CAPACITY_WAIT_LABEL = "ai:claude-capacity-wait"
CAPACITY_REPLAY_TAG = "[auto-requeued-by-capacity-wait]"
KIND_TITLES = {"outage": "AI Provider Outage", "capacity": "AI Claude Pool Capacity"}
PROBE_TIMEOUT_SECS = 15
OPENROUTER_KEY_URL = "https://openrouter.ai/api/v1/key"
OPENROUTER_COMPLETIONS_URL = "https://openrouter.ai/api/v1/chat/completions"
LABEL_MARKER_LEAD = dt.timedelta(hours=1)
# Claude key broker outage (issue #12038). The cap is a constant, not a
# variable: the issue asks for no new configuration.
BROKER_PROVIDER = "claude-broker"
BROKER_OUTAGE_CAP = dt.timedelta(hours=24)
BROKER_UNAVAILABLE_RE = re.compile(r"^broker_unavailable_(?P<code>000|429|5[0-9]{2})$")
NEEDS_HUMAN_LABEL = "ai:needs-human"
_BROKER_REFUSED_RE = re.compile(r"AI_ENGINE_FALLBACK_REFUSED role=[A-Z][A-Z0-9_]{0,40} reason=no_credential\b")
POOL_REASON_MAX_BYTES = 64
# A cached probe result older than this is re-probed, so a transient early
# 429/5xx cannot keep suppressing alerts for the rest of a long job.
PROBE_CACHE_TTL_SECS = 300

TRACKER_MARKER_RE = re.compile(
	r"<!-- ai:provider-outage:v1 kind=(?P<kind>outage|capacity) provider=(?P<provider>[a-z0-9_-]{1,40}) "
	r"status=(?P<status>[a-z0-9_-]{1,20}) opened_at=(?P<opened>[0-9TZ:.+-]{1,40}) -->"
)
RESUME_MARKER_RE = re.compile(
	r"<!-- ai:provider-outage-resume:v1 prs=(?P<prs>[0-9,]*) labels=(?P<labels>[0-9:,]*) release_runs=(?P<runs>[0-9,]*) -->"
)
RELEASE_RUN_MARKER_RE = re.compile(r"<!-- ai:provider-outage-release-run:v1 run=(?P<run>[0-9]{1,20}) workflow=(?P<wf>[A-Za-z0-9_.-]{1,80}) -->")
LABEL_MARKER_RE = re.compile(
	r"<!-- ai:provider-outage-label:v1 item=(?P<item>[0-9]{1,10}) pr=(?P<pr>[0-9]{1,10}) head=(?P<head>[0-9a-f]{40}|none) run=(?P<run>[0-9]{1,20}|none)(?: provider=(?P<provider>[a-z0-9_-]{1,40}))? -->"
)
WAIT_ITEM_MARKER_RE = re.compile(
	r"<!-- ai:claude-capacity-wait-item:v1 kind=(?P<kind>issue|pr|run) item=(?P<item>[0-9]{1,10}|none) "
	r"workflow=(?P<workflow>[A-Za-z0-9_.-]{1,80}) run=(?P<run>[0-9]{1,20}|none) role=(?P<role>[A-Z0-9_,]{1,400}) -->"
)
WAIT_RESUME_RE = re.compile(r"<!-- ai:claude-capacity-wait-resume:v1 done=(?P<done>[a-z0-9:,]*) -->")
ITEM_WAIT_MARKER_RE = re.compile(
	r"<!-- ai:claude-capacity-wait:v1 stage=(?P<stage>[a-z_-]{1,30}) source=(?P<source>[0-9]{1,20}|none) "
	r"run=(?P<run>[0-9]{1,20}|none) role=[A-Z0-9_,]{1,400} -->"
)
# Last capacity-resume pass (issue #7370). orchestrate_poll.yml's pool_window
# step reads it from the tracker listing find_tracking already fetched, so the
# hourly pass runs once an hour has passed even when no tick lands in the
# first minutes of the hour.
WAIT_PROBE_RE = re.compile(r"<!-- ai:claude-capacity-wait-probe:v1 at=[0-9TZ:-]{1,40} -->")
CAP_MARKER_RE = re.compile(r"<!-- ai:provider-outage-cap:v1 at=(?P<at>[0-9TZ:-]{1,40}) items=(?P<items>[0-9,]*) -->")
REPLAY_MARKER_RE = re.compile(r"<!-- ai:claude-capacity-wait-replay:v1 source=(?P<source>none|[0-9]{1,20}) run=(?P<run>[0-9]{1,20}|none) -->")
STAGE_COMMAND_RE = re.compile(r"^\s*/(?:reclarify|answer|approved)\b", re.IGNORECASE)
TRUSTED_ASSOCIATIONS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
FAILURE_MARKER_RE = re.compile(r"<!--\s*review-autofix-failure:v1\s+(?P<fields>[^>]*?)\s*-->")
FAILURE_CAP_MARKER_RE = re.compile(r"<!--\s*review-autofix-failure-cap:v1\b")
MARKER_FIELD_RE = re.compile(r"(?P<key>[a-z_]+)=(?P<value>[A-Za-z0-9_.:-]+)")
SUCCESS_MARKERS = ("AI autofix editor summary",)

# Evidence patterns, checked in order; the first match names the status.
# Ported from the provider classifier in security_audit.sh.
_EVIDENCE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
	("402", re.compile(r"HTTP(?: Error)?[ :/]*402\b|\b402\b[^\n]{0,40}payment|payment required|insufficient[ _]credits|insufficient_quota", re.IGNORECASE)),
	("401", re.compile(r"HTTP(?: Error)?[ :/]*401\b|\b401\b[^\n]{0,40}unauthori[sz]ed|no auth credentials|invalid api key", re.IGNORECASE)),
	("429", re.compile(r"HTTP(?: Error)?[ :/]*429\b|\b429\b[^\n]{0,40}too many requests|rate[ _-]?limit(?:ed| exceeded)", re.IGNORECASE)),
	("5xx", re.compile(r"HTTP(?: Error)?[ :/]*5[0-9]{2}\b|\b5[0-9]{2}\b[^\n]{0,40}(?:bad gateway|service unavailable|gateway timeout|internal server error)", re.IGNORECASE)),
)
_JSON_CODE_RE = re.compile(r'"error"\s*:\s*\{[^{}]{0,400}?"code"\s*:\s*"?(?P<code>[0-9]{3})"?')
_SAFE_TOKEN_RE = re.compile(r"[^a-z0-9_-]")


def _log(message: str) -> None:
	print(f"PROVIDER_OUTAGE {message}", flush=True)


def _bool_env(name: str, default: bool) -> bool:
	raw = os.environ.get(name, "").strip().lower()
	if not raw:
		return default
	return raw in {"1", "true", "yes", "on"}


def _capacity_wait_enabled() -> bool:
	"""CLAUDE_POOL_CAPACITY_WAIT_ENABLED, parsed like scripts/ai_engine.sh.

	On by default since the Phase 4 resume pass landed (issue #7370): unset,
	empty or `true` (any letter case) is on, `false` is off, and any other
	value is off with a warning.
	"""
	raw = os.environ.get("CLAUDE_POOL_CAPACITY_WAIT_ENABLED", "").strip().lower()
	if raw in {"", "true"}:
		return True
	if raw != "false":
		print("::warning::provider_outage: invalid CLAUDE_POOL_CAPACITY_WAIT_ENABLED; capacity wait off.", file=sys.stderr)
	return False


def _int_env(name: str, default: int) -> int:
	try:
		value = int(os.environ.get(name, "") or default)
	except ValueError:
		return default
	return value if value > 0 else default


def _token(value: Any, limit: int = 40) -> str:
	return _SAFE_TOKEN_RE.sub("_", str(value or "").strip().lower())[:limit]


def _utc_now() -> dt.datetime:
	return dt.datetime.now(dt.timezone.utc)


def _parse_utc(value: Any) -> dt.datetime | None:
	if not isinstance(value, str) or not value:
		return None
	try:
		parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
	except ValueError:
		return None
	return parsed if parsed.tzinfo is not None else None


def _status_from_code(code: int) -> str | None:
	if code in (401, 402, 429):
		return str(code)
	if 500 <= code <= 599:
		return "5xx"
	return None


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------


def provider_failure_status(texts: Iterable[str]) -> dict[str, str] | None:
	"""Name a model-provider failure from pipeline-emitted log lines.

	Lines framed as untrusted PR data (`UNTRUSTED_DATA:`) and diff-hunk lines
	(`+` / `-`) are ignored. The result is only evidence: callers confirm it
	with a live probe before acting on it.
	"""
	found: str | None = None
	for text in texts:
		for raw_line in str(text or "").splitlines():
			line = raw_line.strip()
			if not line or line.startswith(("UNTRUSTED_DATA:", "+", "-")):
				continue
			json_match = _JSON_CODE_RE.search(line)
			if json_match:
				status = _status_from_code(int(json_match.group("code")))
				if status:
					found = status if found is None else found
					if status == "402":
						return {"provider": "openrouter", "status": "402"}
					continue
			for status, pattern in _EVIDENCE_PATTERNS:
				if pattern.search(line):
					if status == "402":
						return {"provider": "openrouter", "status": "402"}
					found = status if found is None else found
					break
	return {"provider": "openrouter", "status": found} if found else None


HttpFn = Callable[[str, str, dict[str, str], bytes | None], tuple[int, bytes]]


def _default_http(method: str, url: str, headers: dict[str, str], body: bytes | None) -> tuple[int, bytes]:
	request = urllib.request.Request(url, data=body, method=method, headers=headers)
	try:
		with urllib.request.urlopen(request, timeout=PROBE_TIMEOUT_SECS) as response:  # noqa: S310 - fixed https URLs
			return int(response.status), response.read(65536)
	except urllib.error.HTTPError as exc:
		try:
			payload = exc.read(65536)
		except Exception:
			payload = b""
		return int(exc.code), payload


def probe_openrouter(key: str, model: str, http: HttpFn | None = None) -> dict[str, str]:
	"""One key check plus one 1-token completion. Never prints the key."""
	if not key:
		return {"outcome": "unknown", "status": "no_key"}
	http = http or _default_http
	headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
	try:
		code, payload = http("GET", OPENROUTER_KEY_URL, headers, None)
		if code == 401:
			return {"outcome": "down", "status": "401"}
		if code == 200:
			try:
				data = (json.loads(payload.decode("utf-8", "replace")) or {}).get("data") or {}
			except (ValueError, AttributeError):
				data = {}
			remaining = data.get("limit_remaining") if isinstance(data, dict) else None
			if isinstance(remaining, (int, float)) and not isinstance(remaining, bool) and remaining <= 0:
				return {"outcome": "down", "status": "402"}
		body = json.dumps({"model": model, "max_tokens": 1, "messages": [{"role": "user", "content": "OK"}]}).encode("utf-8")
		code, payload = http("POST", OPENROUTER_COMPLETIONS_URL, headers, body)
	except Exception:
		return {"outcome": "unknown", "status": "network"}
	if 200 <= code < 300:
		# A 200 can still carry an error object (mid-stream provider error).
		match = _JSON_CODE_RE.search(payload.decode("utf-8", "replace")[:4000])
		status = _status_from_code(int(match.group("code"))) if match else None
		return {"outcome": "down", "status": status} if status else {"outcome": "up", "status": str(code)}
	status = _status_from_code(code)
	if status:
		return {"outcome": "down", "status": status}
	return {"outcome": "unknown", "status": str(code)}


def cached_probe(cache_path: str | None, http: HttpFn | None = None) -> dict[str, str]:
	if cache_path:
		try:
			if time.time() - Path(cache_path).stat().st_mtime > PROBE_CACHE_TTL_SECS:
				raise OSError("stale probe cache")
			cached = json.loads(Path(cache_path).read_text(encoding="utf-8"))
			if isinstance(cached, dict) and cached.get("outcome") in {"up", "down", "unknown"}:
				return {"outcome": str(cached["outcome"]), "status": _token(cached.get("status"), 20)}
		except (OSError, ValueError):
			pass
	result = probe_openrouter(os.environ.get("OPENROUTER_API_KEY", ""), os.environ.get("PROVIDER_OUTAGE_PROBE_MODEL", "") or "openai/gpt-6-luna", http)
	if cache_path:
		try:
			Path(cache_path).write_text(json.dumps(result), encoding="utf-8")
		except OSError:
			pass
	return result


def broker_outage_status(texts: Iterable[str], pool_reason: str) -> dict[str, str] | None:
	"""Name a Claude key broker outage (issue #12038), or None.

	Needs both the trusted pool step reason broker_unavailable_000/429/5xx
	and a pipeline-emitted `AI_ENGINE_FALLBACK_REFUSED role= reason=no_credential`
	line. Untrusted (`UNTRUSTED_DATA:`) and diff-hunk lines never count, so PR
	text alone cannot fake the outage. broker_refused_*, broker_not_configured,
	oidc_unavailable and other codes stay final (None).
	"""
	match = BROKER_UNAVAILABLE_RE.match(str(pool_reason or "").strip())
	if not match:
		return None
	for text in texts:
		for raw_line in str(text or "").splitlines():
			line = raw_line.strip()
			if not line or line.startswith(("UNTRUSTED_DATA:", "+", "-")):
				continue
			if _BROKER_REFUSED_RE.search(line):
				return {"provider": BROKER_PROVIDER, "status": f"broker_{match.group('code')}"}
	return None


def read_pool_reason(path: str | None) -> str:
	"""The pool step's reason token: a regular non-symlink file, first 64 bytes."""
	if not path:
		return ""
	try:
		candidate = Path(path)
		if candidate.is_symlink() or not candidate.is_file():
			return ""
		with open(candidate, "rb") as handle:
			raw = handle.read(POOL_REASON_MAX_BYTES)
	except OSError:
		return ""
	return "".join(raw.decode("utf-8", "replace").split())


def classify(texts: Iterable[str], probe: Callable[[], dict[str, str]], pool_reason: str = "") -> dict[str, str]:
	texts = list(texts)
	if pool_reason:
		# No live probe (issue #12038, D3): the broker just refused this job,
		# and the reason file comes from the trusted pool step.
		broker = broker_outage_status(texts, pool_reason)
		if broker is not None:
			return {"reason": PROVIDER_UNAVAILABLE_REASON, **broker}
	evidence = provider_failure_status(texts)
	if evidence is None:
		return {"reason": "none", "detail": "no_evidence"}
	result = probe()
	if result.get("outcome") != "down":
		return {"reason": "none", "detail": f"probe_{_token(result.get('outcome'), 10)}"}
	return {"reason": PROVIDER_UNAVAILABLE_REASON, "provider": "openrouter", "status": _token(result.get("status"), 20) or evidence["status"]}


# ---------------------------------------------------------------------------
# GitHub access (one class so tests can swap it for a fake)
# ---------------------------------------------------------------------------


_SIGNED_COMMENTS_CHECKED = False


def _activate_signed_comments() -> None:
	"""Put the signed job-token comment shim on PATH, once (run-volume plan item 15).

	With AI_COMMENT_SIGNING_SECRET set, runs `AI_COMMENT_SIG_ACTIVATE_ONLY=1
	source gh_helpers.sh` from this script's directory, so the `gh` comment
	calls of this process are signed even when no earlier step of the job
	loaded the shim. No API call. Fail-open: any error leaves PATH unchanged.
	"""
	global _SIGNED_COMMENTS_CHECKED
	if _SIGNED_COMMENTS_CHECKED:
		return
	_SIGNED_COMMENTS_CHECKED = True
	helpers = Path(__file__).resolve().with_name("gh_helpers.sh")
	if not os.environ.get("AI_COMMENT_SIGNING_SECRET") or not helpers.is_file():
		return
	try:
		shim_dir = subprocess.run(
			["bash", "-c", 'AI_COMMENT_SIG_ACTIVATE_ONLY=1 source "$1" >/dev/null 2>&1; printf "%s" "${AI_COMMENT_SIG_SHIM_DIR:-}"', "_", str(helpers)],
			capture_output=True, text=True, check=False, timeout=60,
		).stdout.strip()
	except (OSError, subprocess.SubprocessError):
		return
	path_entries = os.environ.get("PATH", "").split(os.pathsep)
	if shim_dir and os.path.isdir(shim_dir) and shim_dir not in path_entries:
		os.environ["PATH"] = os.pathsep.join([shim_dir, *path_entries])


class GitHub:
	def __init__(self, repository: str):
		self.repository = repository
		self._login: str | None = None

	def _run(self, arguments: list[str]) -> subprocess.CompletedProcess[str]:
		_activate_signed_comments()
		return subprocess.run(["gh", *arguments], capture_output=True, text=True, check=False)

	def _json(self, arguments: list[str]) -> Any | None:
		result = self._run(arguments)
		if result.returncode != 0:
			return None
		try:
			return json.loads(result.stdout)
		except json.JSONDecodeError:
			return None

	def login(self) -> str:
		if self._login is None:
			result = self._run(["api", "user", "--jq", '.login // ""'])
			self._login = result.stdout.strip() if result.returncode == 0 else ""
		return self._login

	def list_issues(self, label: str) -> list[dict[str, Any]] | None:
		# Paginated (issue #7370): the capacity-resume pass treats an issue
		# absent from this listing as no longer waiting.
		pages = self._json(["api", "--paginate", "--slurp", f"repos/{self.repository}/issues?labels={label}&state=open&per_page=100"])
		if not isinstance(pages, list) or not all(isinstance(page, list) for page in pages):
			return None
		return [issue for page in pages for issue in page if isinstance(issue, dict)]

	def create_issue(self, title: str, body: str) -> int | None:
		data = self._json(["api", "-X", "POST", f"repos/{self.repository}/issues", "-f", f"title={title}", "-f", f"body={body}", "-f", f"labels[]={TRACKER_LABEL}"])
		number = data.get("number") if isinstance(data, dict) else None
		return number if isinstance(number, int) else None

	def ensure_label(self) -> None:
		self._run(["label", "create", TRACKER_LABEL, "--repo", self.repository, "--color", "b60205", "--description", "Model provider outage tracker (automation)"])

	def close_issue(self, number: int) -> bool:
		return self._run(["api", "-X", "PATCH", f"repos/{self.repository}/issues/{number}", "-f", "state=closed"]).returncode == 0

	def patch_body(self, number: int, body: str) -> bool:
		return self._run(["api", "-X", "PATCH", f"repos/{self.repository}/issues/{number}", "-f", f"body={body}"]).returncode == 0

	def comment(self, number: int, body: str) -> bool:
		return self._run(["api", f"repos/{self.repository}/issues/{number}/comments", "-f", f"body={body}"]).returncode == 0

	def comments(self, number: int) -> list[dict[str, Any]] | None:
		pages = self._json(["api", "--paginate", "--slurp", f"repos/{self.repository}/issues/{number}/comments?per_page=100"])
		if not isinstance(pages, list) or not all(isinstance(page, list) for page in pages):
			return None
		return [comment for page in pages for comment in page if isinstance(comment, dict)]

	def pr_page(self, cursor: str) -> dict[str, Any] | None:
		owner, name = self.repository.split("/", 1)
		args = ["api", "graphql", "-f", f"query={PR_QUERY}", "-f", f"owner={owner}", "-f", f"name={name}"]
		if cursor:
			args.extend(["-f", f"cursor={cursor}"])
		data = self._json(args)
		if not isinstance(data, dict) or data.get("errors"):
			return None
		repo = (data.get("data") or {}).get("repository")
		return repo if isinstance(repo, dict) else None

	def dispatch(self, workflow: str, ref: str, pr_number: int) -> bool:
		# Same normalisation as the sweep's own dispatch (unset keeps the
		# previous fail-safe `false`).
		allow_edits = "true" if _bool_env("ALLOW_WORKFLOW_EDITS", False) else "false"
		return self._run(["workflow", "run", workflow, "--repo", self.repository, "--ref", ref, "-f", f"pr_number={pr_number}", "-f", f"allow_workflow_edits={allow_edits}"]).returncode == 0

	def add_label(self, number: int, label: str) -> bool:
		return self._run(["api", "-X", "POST", f"repos/{self.repository}/issues/{number}/labels", "-f", f"labels[]={label}"]).returncode == 0

	def remove_label(self, number: int, label: str) -> bool:
		# HTTP 404 means the label is already gone (issue #7370): the goal is
		# met, so a missing label never leaves a resume item pending.
		result = self._run(["api", "-X", "DELETE", f"repos/{self.repository}/issues/{number}/labels/{label}"])
		return result.returncode == 0 or "HTTP 404" in (result.stderr or "") + (result.stdout or "")

	def _get_or_gone(self, path: str) -> dict[str, Any] | None:
		"""GET one object; `{"_gone": True}` on HTTP 404, None on other failures."""
		result = self._run(["api", path])
		if result.returncode != 0:
			return {"_gone": True} if "HTTP 404" in (result.stderr or "") + (result.stdout or "") else None
		try:
			data = json.loads(result.stdout)
		except json.JSONDecodeError:
			return None
		return data if isinstance(data, dict) else None

	def get_pr(self, number: int) -> dict[str, Any] | None:
		return self._get_or_gone(f"repos/{self.repository}/pulls/{number}")

	def get_comment(self, comment_id: int) -> dict[str, Any] | None:
		return self._get_or_gone(f"repos/{self.repository}/issues/comments/{comment_id}")

	def rerun_run(self, run_id: int) -> tuple[bool, int | None]:
		"""Re-run a whole workflow run; returns (ok, HTTP status on failure)."""
		result = self._run(["api", "-X", "POST", f"repos/{self.repository}/actions/runs/{run_id}/rerun"])
		if result.returncode == 0:
			return True, None
		match = re.search(r"HTTP (\d{3})", (result.stderr or "") + (result.stdout or ""))
		return False, int(match.group(1)) if match else None

	def rerun_failed_jobs(self, run_id: int) -> bool:
		return self._run(["api", "-X", "POST", f"repos/{self.repository}/actions/runs/{run_id}/rerun-failed-jobs"]).returncode == 0


PR_QUERY = """
query($owner:String!,$name:String!,$cursor:String){
  repository(owner:$owner,name:$name){
    defaultBranchRef{name}
    pullRequests(first:50,after:$cursor,states:OPEN,orderBy:{field:UPDATED_AT,direction:DESC}){
      nodes{
        number
        isDraft
        headRefOid
        comments(last:100){
          nodes{author{login}body createdAt}
          pageInfo{hasPreviousPage}
        }
      }
      pageInfo{hasNextPage endCursor}
    }
  }
}
"""


def _author(comment: dict[str, Any]) -> str:
	login = (comment.get("author") or {}).get("login") if isinstance(comment.get("author"), dict) else None
	if not login and isinstance(comment.get("user"), dict):
		login = comment["user"].get("login")
	return str(login or "").strip().lower()


def _created(comment: dict[str, Any]) -> dt.datetime | None:
	return _parse_utc(comment.get("createdAt") or comment.get("created_at"))


# ---------------------------------------------------------------------------
# Tracker
# ---------------------------------------------------------------------------


def find_trackers(gh: Any, kind: str | None = None) -> list[dict[str, Any]] | None:
	"""Trusted open trackers (lowest number first), or None when unreadable."""
	issues = gh.list_issues(TRACKER_LABEL)
	if issues is None:
		return None
	candidates = [issue for issue in issues if isinstance(issue, dict) and "pull_request" not in issue]
	if not candidates:
		return []
	login = str(gh.login() or "").strip().lower()
	if not login:
		return None
	trackers: list[dict[str, Any]] = []
	for issue in candidates:
		if _author(issue) != login or not isinstance(issue.get("number"), int):
			continue
		match = TRACKER_MARKER_RE.search(str(issue.get("body") or ""))
		if not match or (kind and match.group("kind") != kind):
			continue
		trackers.append({"number": issue["number"], "body": str(issue.get("body") or ""), "created_at": issue.get("created_at"), **match.groupdict()})
	return sorted(trackers, key=lambda item: item["number"])


def tracker_body(kind: str, provider: str, status: str, now: dt.datetime) -> str:
	opened = now.strftime("%Y-%m-%dT%H:%M:%SZ")
	if provider == BROKER_PROVIDER and kind == "outage":
		text = (
			f"Claude key broker unavailable (status `{status}`) for the review-blocked judge. "
			f"`{REVIEW_BLOCKED_LABEL}` labels it applied are marked and resumed when the broker answers again "
			"(the hourly capacity-resume pass of the poller probes it); the review sweep pauses meanwhile. "
			f"After 24 h without a working broker the items go to `{NEEDS_HUMAN_LABEL}`."
		)
	elif provider == BROKER_PROVIDER:
		text = (
			f"Claude key broker unavailable (status `{status}`); plan/implement work is waiting, not failing; "
			"resumed hourly. Each waiting run is listed below with an `ai:claude-capacity-wait-item` marker. "
			f"After 24 h without a working broker the items go to `{NEEDS_HUMAN_LABEL}`."
		)
	elif kind == "outage":
		text = (
			f"Model provider `{provider}` is failing (status `{status}`) for review/autofix. "
			"While this issue is open the review sweep skips review dispatches; review failures with reason "
			f"`{PROVIDER_UNAVAILABLE_REASON}` count toward no identical-failure cap, apply no `ai:review-blocked` "
			"label and file no per-PR heal issue. Check the provider account and the `OPENROUTER_API_KEY` secret. "
			"The scheduled sweep probes the provider and closes this issue on recovery."
		)
	elif _capacity_wait_enabled():
		text = (
			f"Every Claude pool account was at its usage gate (`{status}`); work is waiting, not falling back to "
			"codex/OpenCode; resumed hourly. Each waiting run is listed below with an "
			"`ai:claude-capacity-wait-item` marker."
		)
	else:
		text = (
			f"Every Claude pool account was at its usage gate (`{status}`); roles fell back to codex/OpenCode. "
			"Reviews continue. This issue closes on the next run that gets a Claude account."
		)
	return (
		f"<!-- ai:provider-outage:v1 kind={kind} provider={provider} status={status} opened_at={opened} -->\n"
		f"{text}\n\n<!-- ai:provider-outage-resume:v1 prs= labels= release_runs= -->\n"
	)


def _same_outage_family(tracker: dict[str, Any], kind: str, provider: str) -> bool:
	"""A tracker of the Claude key broker is never shared with another
	provider (issue #12038), for either kind: an OpenRouter outage tracker must
	not swallow a broker outage (the OpenRouter probe would resume work while
	the broker is still down), and a claude-pool capacity tracker must not hold
	broker waits (the 24 h cap applies to broker trackers only, so broker waits
	there would never be capped, and pool waits on a broker tracker would be
	handed to a person). Non-broker trackers are shared as before."""
	return (tracker.get("provider") == BROKER_PROVIDER) == (provider == BROKER_PROVIDER)


def open_tracker(gh: Any, *, kind: str, provider: str, status: str, release_run: str = "", release_workflow: str = "", settle_secs: float = 5.0, now: dt.datetime | None = None) -> dict[str, Any]:
	provider, status = _token(provider) or "openrouter", _token(status, 20) or "unknown"
	trackers = find_trackers(gh, kind)
	if trackers is not None:
		trackers = [item for item in trackers if _same_outage_family(item, kind, provider)]
	if trackers is None:
		_log(f"op=open kind={kind} provider={provider} status={status} outcome=failed reason=tracker_lookup_failed")
		return {"outcome": "failed", "alert": False, "provider": provider, "status": status}
	number: int | None = trackers[0]["number"] if trackers else None
	outcome = "already_open"
	if number is None:
		gh.ensure_label()
		created = gh.create_issue(KIND_TITLES.get(kind, KIND_TITLES["outage"]), tracker_body(kind, provider, status, now or _utc_now()))
		if created is None:
			_log(f"op=open kind={kind} provider={provider} status={status} outcome=failed reason=create_failed")
			return {"outcome": "failed", "alert": False, "provider": provider, "status": status}
		if settle_secs > 0:
			time.sleep(settle_secs)
		again = [item for item in find_trackers(gh, kind) or [] if _same_outage_family(item, kind, provider)]
		lowest = min([item["number"] for item in again] + [created])
		if lowest != created:
			gh.close_issue(created)
			number, outcome = lowest, "duplicate_closed"
		else:
			number, outcome = created, "opened"
	if release_run.isdigit() and number is not None:
		workflow = re.sub(r"[^A-Za-z0-9_.-]", "_", release_workflow or "unknown")[:80]
		if not gh.comment(number, f"Release run {release_run} failed while the model provider was unavailable.\n\n<!-- ai:provider-outage-release-run:v1 run={release_run} workflow={workflow} -->"):
			_log(f"op=open tracker={number} release_run={release_run} outcome=release_run_record_failed")
	_log(f"op=open kind={kind} provider={provider} status={status} tracker={number} outcome={outcome}")
	return {"outcome": outcome, "alert": outcome == "opened", "number": number, "provider": provider, "status": status}


def open_alert_text(kind: str, provider: str, status: str, repository: str, number: Any) -> str:
	if provider == BROKER_PROVIDER and kind == "outage":
		return (
			f"Claude key broker unavailable ({status}) in {repository}: review-blocked judge items are marked and resume "
			f"automatically when the broker answers; after 24 h they go to {NEEDS_HUMAN_LABEL}. Tracker #{number}."
		)
	if provider == BROKER_PROVIDER:
		return (
			f"Claude key broker unavailable ({status}) in {repository}: plan/implement work is waiting, not failing; "
			f"resumed hourly; after 24 h it goes to {NEEDS_HUMAN_LABEL}. Tracker #{number}."
		)
	if kind == "capacity" and _capacity_wait_enabled():
		return f"Claude pool capacity: every account is at its usage gate ({status}) in {repository}; work is waiting, not falling back; resumed hourly. Tracker #{number}."
	if kind == "capacity":
		return f"Claude pool capacity: every account is at its usage gate ({status}) in {repository}; roles fall back to codex/OpenCode. Tracker #{number}."
	return (
		f"Model provider outage: {provider} returned {status} in {repository}. Review/autofix failures are recorded as "
		f"{PROVIDER_UNAVAILABLE_REASON} (no cap, no ai:review-blocked) and the sweep pauses until the provider recovers. "
		f"Check the provider account and the OPENROUTER_API_KEY secret. Tracker #{number}."
	)


def mark_label(gh: Any, *, item: int, pr: int, head: str, run: str, provider: str = "") -> bool:
	head = head if re.fullmatch(r"[0-9a-f]{40}", head or "") else "none"
	run = run if (run or "").isdigit() else "none"
	if provider == BROKER_PROVIDER:
		# Issue #12038: a broker outage label names its provider, so the broker
		# resume and the OpenRouter sweep each lift only their own labels.
		ok = gh.comment(item, f"`{REVIEW_BLOCKED_LABEL}` was applied while the Claude key broker was unavailable; it is removed automatically when the broker answers again.\n\n<!-- ai:provider-outage-label:v1 item={item} pr={pr} head={head} run={run} provider={BROKER_PROVIDER} -->")
		_log(f"op=mark_label item={item} pr={pr} provider={BROKER_PROVIDER} outcome={'posted' if ok else 'failed'}")
		return ok
	ok = gh.comment(item, f"`{REVIEW_BLOCKED_LABEL}` was applied while the model provider was unavailable; it is removed automatically when the provider recovers.\n\n<!-- ai:provider-outage-label:v1 item={item} pr={pr} head={head} run={run} -->")
	_log(f"op=mark_label item={item} pr={pr} outcome={'posted' if ok else 'failed'}")
	return ok


# ---------------------------------------------------------------------------
# Sweep / resume
# ---------------------------------------------------------------------------


def parse_resume(body: str) -> dict[str, set[str]]:
	match = RESUME_MARKER_RE.search(body or "")
	if not match:
		return {"prs": set(), "labels": set(), "release_runs": set()}
	split = lambda value: {part for part in value.split(",") if part}  # noqa: E731
	return {"prs": split(match.group("prs")), "labels": split(match.group("labels")), "release_runs": split(match.group("runs"))}


def render_resume(body: str, state: dict[str, set[str]]) -> str:
	order = lambda values: ",".join(sorted(values, key=lambda value: [int(part) for part in value.split(":") if part.isdigit()]))  # noqa: E731
	line = f"<!-- ai:provider-outage-resume:v1 prs={order(state['prs'])} labels={order(state['labels'])} release_runs={order(state['release_runs'])} -->"
	if RESUME_MARKER_RE.search(body or ""):
		return RESUME_MARKER_RE.sub(line, body, count=1)
	return (body or "").rstrip("\n") + "\n\n" + line + "\n"


def _failure_fields(body: str) -> dict[str, str] | None:
	match = FAILURE_MARKER_RE.search(body or "")
	if not match:
		return None
	fields: dict[str, str] = {}
	for field in MARKER_FIELD_RE.finditer(match.group("fields")):
		fields.setdefault(field.group("key"), field.group("value"))
	return fields


def resume_decision(comments: list[dict[str, Any]], *, head: str, login: str, reasons: Iterable[str] = (PROVIDER_UNAVAILABLE_REASON,)) -> str:
	"""`resume`, `other` or `undecided` from the newest decisive trusted comment.

	Decisive: a trusted failure marker for the current head, or a trusted
	editor summary (a later success). Oldest-first input.
	"""
	for comment in reversed(comments):
		if not isinstance(comment, dict) or _author(comment) != login:
			continue
		body = str(comment.get("body") or "")
		fields = _failure_fields(body)
		if fields is not None:
			if fields.get("head", "").lower() != head:
				continue
			return "resume" if fields.get("reason") in set(reasons) else "other"
		if any(marker in body for marker in SUCCESS_MARKERS):
			return "other"
	return "undecided"


def label_marker_still_valid(comments: list[dict[str, Any]], *, login: str, not_before: dt.datetime | None) -> dict[str, str] | None:
	"""Newest trusted label marker, unless a newer trusted non-provider failure
	marker or identical-failure cap marker supersedes it. Oldest-first input."""
	for comment in reversed(comments):
		if not isinstance(comment, dict) or _author(comment) != login:
			continue
		body = str(comment.get("body") or "")
		match = LABEL_MARKER_RE.search(body)
		if match:
			created = _created(comment)
			if not_before is not None and (created is None or created < not_before):
				return None
			return {**match.groupdict(), "created": created.isoformat() if created else ""}
		if FAILURE_CAP_MARKER_RE.search(body):
			return None
		fields = _failure_fields(body)
		if fields is not None and fields.get("reason") not in PAUSE_FAILURE_REASONS:
			return None
	return None


def superseded_after(comments: list[dict[str, Any]], *, login: str, since: dt.datetime | None) -> bool:
	"""True when a trusted non-provider failure marker or a cap marker was
	posted after ``since`` (an unknown ``since`` counts every such marker)."""
	for comment in comments:
		if not isinstance(comment, dict) or _author(comment) != login:
			continue
		created = _created(comment)
		if since is not None and created is not None and created <= since:
			continue
		body = str(comment.get("body") or "")
		if FAILURE_CAP_MARKER_RE.search(body):
			return True
		fields = _failure_fields(body)
		if fields is not None and fields.get("reason") not in PAUSE_FAILURE_REASONS:
			return True
	return False


def _write_output(path: str | None, values: dict[str, str]) -> None:
	if not path:
		return
	try:
		with open(path, "a", encoding="utf-8") as handle:
			for key, value in values.items():
				handle.write(f"{key}={value}\n")
	except OSError as exc:
		_log(f"op=write_output outcome=failed reason=os_error type={type(exc).__name__}")


def _write_alert(path: str | None, text: str) -> None:
	if path and text:
		try:
			Path(path).write_text(text + "\n", encoding="utf-8")
		except OSError as exc:
			_log(f"op=write_alert outcome=failed reason=os_error type={type(exc).__name__}")


def _outage_label_targets(gh: Any, tracker: dict[str, Any], *, login: str, skip_keys: set[str]) -> tuple[list[dict[str, Any]], bool]:
	"""Marker-backed outage `ai:review-blocked` items of one outage tracker.

	Returns ([{"item", "pr", "key"}], complete). Shared by resume() and the
	claude-broker cap (issue #12038); a failed read leaves complete False.
	Only label markers of the tracker's own provider family count (a broker
	marker carries provider=claude-broker), and PRs the 24 h cap handed to a
	person (the cap marker's items=) are skipped.
	"""
	complete = True
	targets: list[dict[str, Any]] = []
	broker = tracker.get("provider") == BROKER_PROVIDER
	capped = _capped_numbers(str(tracker.get("body") or ""))
	opened_at = _parse_utc(tracker.get("opened")) or _parse_utc(tracker.get("created_at"))
	not_before = opened_at - LABEL_MARKER_LEAD if opened_at else None
	labelled = gh.list_issues(REVIEW_BLOCKED_LABEL)
	if labelled is None:
		return targets, False
	for item in labelled:
		if not isinstance(item, dict) or not isinstance(item.get("number"), int):
			continue
		comments = gh.comments(item["number"])
		if comments is None:
			complete = False
			continue
		marker = label_marker_still_valid(comments, login=login, not_before=not_before)
		if marker is None or int(marker["item"]) != item["number"]:
			continue
		if (marker.get("provider") == BROKER_PROVIDER) != broker:
			continue
		key = f"{marker['item']}:{marker['pr']}"
		if key in skip_keys:
			continue
		pr = int(marker["pr"])
		if pr in capped:
			continue
		if pr != item["number"]:
			pr_comments = gh.comments(pr)
			if pr_comments is None:
				complete = False
				continue
			if superseded_after(pr_comments, login=login, since=_parse_utc(marker.get("created"))):
				continue
		targets.append({"item": item["number"], "pr": pr, "key": key})
	return targets, complete


def resume(gh: Any, tracker: dict[str, Any], *, workflow: str, max_dispatch: int, release_rerun: bool, repository: str, scan_failure_markers: bool = True) -> dict[str, Any]:
	"""Resume after recovery. Returns counts and whether the tracker may close.

	scan_failure_markers=False (the claude-broker tracker, issue #12038) skips
	the `provider_unavailable` failure-marker PR scan: a broker outage writes
	no such marker, so every PR it finds belongs to an OpenRouter outage that
	may still be going on. The first PR page is still read for the default
	branch the label-marker dispatches need."""
	login = str(gh.login() or "").strip().lower()
	state = parse_resume(tracker["body"])
	body = tracker["body"]
	complete = True
	dispatched: list[int] = []
	cursor = ""
	default_branch = ""
	while True:
		page = gh.pr_page(cursor)
		if page is None:
			_log(f"op=resume tracker={tracker['number']} outcome=partial reason=pr_listing_unavailable")
			complete = False
			break
		default_branch = ((page.get("defaultBranchRef") or {}).get("name")) or default_branch
		if not scan_failure_markers:
			break
		prs = page.get("pullRequests") or {}
		for node in prs.get("nodes") or []:
			if not isinstance(node, dict) or node.get("isDraft") is True or not isinstance(node.get("number"), int):
				continue
			number, head = node["number"], str(node.get("headRefOid") or "").lower()
			if str(number) in state["prs"]:
				continue
			comments_payload = node.get("comments") or {}
			comments = comments_payload.get("nodes") if isinstance(comments_payload, dict) else None
			if not isinstance(comments, list):
				continue
			decision = resume_decision(comments, head=head, login=login)
			if decision == "undecided" and (comments_payload.get("pageInfo") or {}).get("hasPreviousPage") is True:
				full = gh.comments(number)
				if full is None:
					complete = False
					_log(f"op=resume pr={number} outcome=skip reason=comment_history_unavailable")
					continue
				decision = resume_decision(full, head=head, login=login)
			if decision != "resume":
				continue
			if len(dispatched) >= max_dispatch:
				complete = False
				continue
			if not default_branch or not gh.dispatch(workflow, default_branch, number):
				complete = False
				_log(f"op=resume pr={number} outcome=dispatch_failed")
				continue
			dispatched.append(number)
			state["prs"].add(str(number))
			_log(f"op=resume pr={number} head={head} outcome=dispatched")
		page_info = prs.get("pageInfo") or {}
		if page_info.get("hasNextPage") is not True:
			break
		cursor = page_info.get("endCursor") or ""
		if not cursor:
			complete = False
			break
	if dispatched:
		body = render_resume(body, state)
		if not gh.patch_body(tracker["number"], body):
			complete = False
			_log(f"op=resume tracker={tracker['number']} outcome=resume_marker_write_failed")

	# Marker-backed outage labels only; never guess.
	removed: list[str] = []
	targets, targets_complete = _outage_label_targets(gh, tracker, login=login, skip_keys=state["labels"])
	if not targets_complete:
		complete = False
	for target in targets:
		item_number, pr, key = target["item"], target["pr"], target["key"]
		# A failed judge during the outage writes no provider_unavailable
		# failure marker, so the PR scan above cannot find it: dispatch
		# its review here before removing the label.
		if str(pr) not in state["prs"]:
			if len(dispatched) >= max_dispatch or not default_branch or not gh.dispatch(workflow, default_branch, pr):
				complete = False
				_log(f"op=resume item={item_number} pr={pr} outcome=dispatch_failed")
				continue
			dispatched.append(pr)
			state["prs"].add(str(pr))
			_log(f"op=resume pr={pr} outcome=dispatched source=label_marker")
		if not gh.remove_label(item_number, REVIEW_BLOCKED_LABEL):
			complete = False
			_log(f"op=resume item={item_number} outcome=label_remove_failed")
			continue
		state["labels"].add(key)
		removed.append(key)
		_log(f"op=resume item={item_number} pr={pr} outcome=label_removed")
	if removed:
		body = render_resume(body, state)
		if not gh.patch_body(tracker["number"], body):
			complete = False
			_log(f"op=resume tracker={tracker['number']} outcome=resume_marker_write_failed")

	# Release runs recorded by the heal intake.
	release_report: list[str] = []
	tracker_comments = gh.comments(tracker["number"])
	if tracker_comments is None:
		complete = False
	else:
		for comment in tracker_comments:
			if _author(comment) != login:
				continue
			match = RELEASE_RUN_MARKER_RE.search(str(comment.get("body") or ""))
			if not match or match.group("run") in state["release_runs"]:
				continue
			run_id = match.group("run")
			if release_rerun and repository == SOURCE_REPO:
				if gh.rerun_failed_jobs(int(run_id)):
					release_report.append(f"run {run_id} ({match.group('wf')}): re-run")
				else:
					complete = False
					release_report.append(f"run {run_id} ({match.group('wf')}): re-run failed")
					continue
			else:
				release_report.append(f"run {run_id} ({match.group('wf')}): not re-run (PROVIDER_OUTAGE_RELEASE_RERUN_ENABLED is off); re-run it by hand if still needed")
			state["release_runs"].add(run_id)
			_log(f"op=resume release_run={run_id} outcome={'rerun' if release_rerun and repository == SOURCE_REPO else 'reported'}")
		if release_report:
			body = render_resume(body, state)
			gh.patch_body(tracker["number"], body)
	return {"complete": complete, "dispatched": dispatched, "labels_removed": removed, "release_report": release_report, "state": state}


def sweep(gh: Any, *, probe: Callable[[], dict[str, str]], output_path: str | None, alert_out: str | None, status_only: bool = False) -> dict[str, Any]:
	repository = gh.repository
	values = {"paused": "false", "outage_open": "false", "capacity_open": "false", "recovered": "false"}
	if not _bool_env("PROVIDER_OUTAGE_RESUME_ENABLED", True):
		_log("op=sweep outcome=skip reason=disabled")
		_write_output(output_path, values)
		return values
	trackers = find_trackers(gh)
	if trackers is None:
		# Cannot see the tracker: pause only when the probe confirms the
		# provider is down, so a GitHub read error neither hides a real
		# outage nor stops reviews while the provider is healthy.
		if not status_only and probe().get("outcome") == "down":
			values["paused"] = "true"
		_log(f"op=sweep outcome=skip reason=tracker_lookup_failed paused={values['paused']}")
		_write_output(output_path, values)
		return values
	broker_outage = next((item for item in trackers if item["kind"] == "outage" and item.get("provider") == BROKER_PROVIDER), None)
	outage = next((item for item in trackers if item["kind"] == "outage" and item.get("provider") != BROKER_PROVIDER), None)
	capacity = next((item for item in trackers if item["kind"] == "capacity"), None)
	values["outage_open"] = "true" if outage or broker_outage else "false"
	values["capacity_open"] = "true" if capacity else "false"
	if broker_outage is not None and not status_only:
		# Issue #12038: the OpenRouter probe says nothing about the Claude key
		# broker. Pause, and leave the resume to the poller's capacity-resume
		# pass, whose pool step is the single broker probe. A concurrent
		# OpenRouter outage tracker still recovers below (its resume lifts only
		# OpenRouter labels); the sweep stays paused while the broker is down.
		values["paused"] = "true"
		_log(f"op=sweep tracker={broker_outage['number']} outcome=paused probe=broker_elsewhere")
		if outage is None:
			_write_output(output_path, values)
			return values
	if status_only or outage is None:
		_log(f"op=sweep outcome={'status' if status_only else 'idle'} outage_open={values['outage_open']} capacity_open={values['capacity_open']}")
		_write_output(output_path, values)
		return values
	result = probe()
	if result.get("outcome") != "up":
		values["paused"] = "true"
		_log(f"op=sweep tracker={outage['number']} outcome=paused probe={_token(result.get('outcome'), 10)} status={_token(result.get('status'), 20)}")
		_write_output(output_path, values)
		return values
	summary = resume(
		gh,
		outage,
		workflow=os.environ.get("PROVIDER_OUTAGE_REVIEW_WORKFLOW", "") or ("internal-review.yml" if repository == SOURCE_REPO else "ai-review.yml"),
		max_dispatch=_int_env("PROVIDER_OUTAGE_RESUME_MAX_DISPATCH", 50),
		release_rerun=_bool_env("PROVIDER_OUTAGE_RELEASE_RERUN_ENABLED", False),
		repository=repository,
	)
	if not summary["complete"]:
		_log(f"op=sweep tracker={outage['number']} outcome=resume_partial dispatched={len(summary['dispatched'])} labels_removed={len(summary['labels_removed'])}")
		_write_output(output_path, values)
		return values
	alert = _close_recovered_outage(gh, outage, summary, op="sweep")
	if alert is None:
		_write_output(output_path, values)
		return values
	values["recovered"] = "true"
	_write_alert(alert_out, alert)
	_write_output(output_path, values)
	return values


def _close_recovered_outage(gh: Any, tracker: dict[str, Any], summary: dict[str, Any], *, op: str) -> str | None:
	"""Close a resumed outage tracker with its summary; the alert text, or
	None when the close failed (the next tick retries; no summary, no alert)."""
	state = summary["state"]
	broker = tracker.get("provider") == BROKER_PROVIDER
	lines = [
		"The Claude key broker answered again; review/autofix resumed." if broker else "The model provider answered the probe again; review/autofix resumed.",
		"",
		f"- Re-dispatched PRs: {', '.join('#' + value for value in sorted(state['prs'], key=int)) or 'none'}",
		f"- Removed outage `{REVIEW_BLOCKED_LABEL}` labels (item:pr): {', '.join(sorted(state['labels'])) or 'none'}",
		f"- Release runs: {'; '.join(summary['release_report']) or 'none recorded'}",
	]
	if not gh.close_issue(tracker["number"]):
		_log(f"op={op} tracker={tracker['number']} outcome=close_failed")
		return None
	gh.comment(tracker["number"], "\n".join(lines))
	_log(f"op={op} tracker={tracker['number']} outcome=recovered dispatched={len(state['prs'])} labels_removed={len(state['labels'])} release_runs={len(state['release_runs'])}")
	what = "Claude key broker" if broker else "Model provider"
	return f"{what} recovered in {gh.repository}: tracker #{tracker['number']} closed; re-dispatched {len(state['prs'])} PR(s), removed {len(state['labels'])} outage label(s)."


def close_tracker(gh: Any, *, kind: str, alert_out: str | None) -> str:
	trackers = find_trackers(gh, kind)
	if trackers is None:
		_log(f"op=close kind={kind} outcome=failed reason=tracker_lookup_failed")
		return "failed"
	if not trackers:
		_log(f"op=close kind={kind} outcome=none_open")
		return "none_open"
	if kind == "capacity":
		# A tracker that still lists waiting work stays open until the
		# capacity-resume pass has resumed it (issue #7370).
		login = str(gh.login() or "").strip().lower()
		for tracker in trackers:
			comments = gh.comments(tracker["number"])
			if comments is None or pending_wait_items(comments, login=login, done=parse_wait_done(tracker["body"])):
				_log(f"op=close kind={kind} tracker={tracker['number']} outcome=pending_waits")
				return "pending_waits"
	for tracker in trackers:
		gh.comment(tracker["number"], "Recovered: a run obtained capacity again." if kind == "capacity" else "Recovered.")
		if not gh.close_issue(tracker["number"]):
			_log(f"op=close kind={kind} tracker={tracker['number']} outcome=failed reason=close_failed")
			return "failed"
	_write_alert(alert_out, f"{KIND_TITLES.get(kind, kind)} recovered in {gh.repository}: tracker #{trackers[0]['number']} closed.")
	_log(f"op=close kind={kind} tracker={trackers[0]['number']} outcome=closed")
	return "closed"


# ---------------------------------------------------------------------------
# Claude capacity wait resume (issue #7370)
# ---------------------------------------------------------------------------


def parse_wait_done(body: str) -> set[str]:
	match = WAIT_RESUME_RE.search(body or "")
	return {part for part in match.group("done").split(",") if part} if match else set()


def render_wait_done(body: str, done: set[str]) -> str:
	line = f"<!-- ai:claude-capacity-wait-resume:v1 done={','.join(sorted(done))} -->"
	if WAIT_RESUME_RE.search(body or ""):
		return WAIT_RESUME_RE.sub(line, body, count=1)
	return (body or "").rstrip("\n") + "\n" + line + "\n"


def render_wait_probe(body: str, now: dt.datetime) -> str:
	line = f"<!-- ai:claude-capacity-wait-probe:v1 at={now.strftime('%Y-%m-%dT%H:%M:%SZ')} -->"
	if WAIT_PROBE_RE.search(body or ""):
		return WAIT_PROBE_RE.sub(line, body, count=1)
	return (body or "").rstrip("\n") + "\n" + line + "\n"


def pending_wait_items(comments: list[dict[str, Any]], *, login: str, done: set[str]) -> list[dict[str, str]]:
	"""Trusted tracker item markers (oldest first) not yet resumed."""
	items: list[dict[str, str]] = []
	seen: set[str] = set()
	for comment in comments:
		if not isinstance(comment, dict) or _author(comment) != login:
			continue
		for match in WAIT_ITEM_MARKER_RE.finditer(str(comment.get("body") or "")):
			fields = match.groupdict()
			key = f"{fields['kind']}:{fields['item']}:{fields['run']}"
			if key in done or key in seen:
				continue
			seen.add(key)
			items.append({"key": key, "kind": fields["kind"], "item": fields["item"], "workflow": fields["workflow"], "run": fields["run"]})
	return items


def _trusted_command_author(comment: dict[str, Any], login: str) -> bool:
	association = str(comment.get("author_association") or comment.get("authorAssociation") or "").upper()
	return _author(comment) == login or association in TRUSTED_ASSOCIATIONS


def replay_body(stage: str, source_body: str | None, source: str, run: str) -> str | None:
	"""The replay comment for one waiting issue stage, or None (no replay)."""
	marker = f"<!-- ai:claude-capacity-wait-replay:v1 source={source} run={run} -->"
	if stage == "clarify" and source == "none":
		return f"/reclarify {CAPACITY_REPLAY_TAG}\n{marker}"
	if source_body is None:
		return None
	body = source_body.replace("\r", "").rstrip()
	if stage == "clarify_respond":
		return f"{body}\n\n{marker}"
	if stage in {"clarify", "plan", "implement"}:
		first, sep, rest = body.partition("\n")
		if not STAGE_COMMAND_RE.match(first):
			return None
		if len(first.split()) == 1:
			# Bare command: the tag follows it, as the auto-answer tags do.
			return f"{first} {CAPACITY_REPLAY_TAG}{sep}{rest}\n\n{marker}"
		# The first line carries answers; keep it intact and tag a line of
		# its own so answer parsing sees the original text.
		return f"{body}\n\n{CAPACITY_REPLAY_TAG}\n{marker}"
	return None


def _resume_wait_pr(gh: Any, item: dict[str, str], *, login: str, workflow: str) -> str:
	number = int(item["item"])
	pr = gh.get_pr(number)
	if pr is None:
		return "failed"
	if pr.get("_gone"):
		# Deleted or transferred PR (HTTP 404): nothing left to resume.
		return "superseded"
	if str(pr.get("state") or "") != "open":
		return "superseded" if gh.remove_label(number, CAPACITY_WAIT_LABEL) else "failed"
	labels = {str(label.get("name") or "") for label in pr.get("labels") or [] if isinstance(label, dict)}
	if CAPACITY_WAIT_LABEL not in labels:
		# The label goes before the dispatch, so an unlabelled PR was already
		# dispatched by an earlier pass whose done-marker write failed, or its
		# label was removed by hand; the review sweep dispatches unlabelled
		# PRs, so dispatching again here would only queue a duplicate review.
		return "superseded"
	head = str((pr.get("head") or {}).get("sha") or "").lower()
	base_repo = (pr.get("base") or {}).get("repo") or {}
	default_branch = str(base_repo.get("default_branch") or "")
	comments = gh.comments(number)
	if comments is None or not default_branch:
		return "failed"
	decision = resume_decision(comments, head=head, login=login, reasons=(CLAUDE_CAPACITY_REASON,))
	if decision == "resume":
		# Remove the label before dispatching: a failed removal dispatches
		# nothing, so a retry never queues a duplicate review, and a failed
		# dispatch leaves an unlabelled PR the regular review sweep picks up.
		if not gh.remove_label(number, CAPACITY_WAIT_LABEL):
			return "failed"
		if gh.dispatch(workflow, default_branch, number):
			return "dispatched"
		# Put the label back so the next pass retries the dispatch: an
		# unlabelled PR counts as already dispatched (see above).
		if not gh.add_label(number, CAPACITY_WAIT_LABEL):
			_log(f"op=capacity_resume kind=pr item={number} run={item['run']} outcome=label_restore_failed")
		return "failed"
	# The head moved on or a later run decided it: nothing to replay.
	return "superseded" if gh.remove_label(number, CAPACITY_WAIT_LABEL) else "failed"


def _resume_wait_issue(gh: Any, item: dict[str, str], *, login: str, labelled: set[int]) -> str:
	number = int(item["item"])
	# An issue missing from the label listing is still checked: the reporter
	# records the tracker marker before it adds the label, so a failed label
	# add must not mark the wait done without a replay. A replay marker for
	# this run or a newer trusted command below supersedes it, and removing an
	# absent label counts as success (HTTP 404), so this never replays twice.
	if number not in labelled:
		_log(f"op=capacity_resume kind=issue item={number} run={item['run']} detail=unlabelled")
	comments = gh.comments(number)
	if comments is None:
		return "failed"
	marker_index, marker = -1, None
	for index, comment in enumerate(comments):
		if not isinstance(comment, dict) or _author(comment) != login:
			continue
		match = ITEM_WAIT_MARKER_RE.search(str(comment.get("body") or ""))
		if match and match.group("run") == item["run"]:
			marker_index, marker = index, match.groupdict()
	if marker is None:
		# No trusted wait marker for this run (another login, or the post
		# failed): nothing to replay, but never strand the label.
		return "superseded" if gh.remove_label(number, CAPACITY_WAIT_LABEL) else "failed"
	for comment in comments[marker_index + 1:]:
		if not isinstance(comment, dict):
			continue
		body = str(comment.get("body") or "")
		replay = REPLAY_MARKER_RE.search(body)
		if replay and _author(comment) == login and replay.group("run") == item["run"]:
			return "superseded" if gh.remove_label(number, CAPACITY_WAIT_LABEL) else "failed"
		if STAGE_COMMAND_RE.match(body) and _trusted_command_author(comment, login):
			# A newer trusted command already restarted the stage.
			return "superseded" if gh.remove_label(number, CAPACITY_WAIT_LABEL) else "failed"
	stage, source = marker["stage"], marker["source"]
	if stage == "validate" or stage == "none":
		# The poller re-dispatches validation once the label is gone (D7).
		return "done" if gh.remove_label(number, CAPACITY_WAIT_LABEL) else "failed"
	source_body: str | None = None
	if source != "none":
		source_comment = gh.get_comment(int(source))
		if source_comment is None:
			return "failed"
		if source_comment.get("_gone"):
			# The source command was deleted (HTTP 404): nothing to replay.
			_log(f"op=capacity_resume kind=issue item={number} run={item['run']} outcome=superseded reason=source_deleted")
			return "superseded" if gh.remove_label(number, CAPACITY_WAIT_LABEL) else "failed"
		suffix = f"/repos/{gh.repository}/issues/{number}"
		trusted = _author(source_comment) == login if stage == "clarify_respond" else _trusted_command_author(source_comment, login)
		if not str(source_comment.get("issue_url") or "").endswith(suffix) or not trusted:
			_log(f"op=capacity_resume kind=issue item={number} run={item['run']} outcome=superseded reason=source_untrusted")
			return "superseded" if gh.remove_label(number, CAPACITY_WAIT_LABEL) else "failed"
		source_body = str(source_comment.get("body") or "")
	body = replay_body(stage, source_body, source, item["run"])
	if body is None:
		return "superseded" if gh.remove_label(number, CAPACITY_WAIT_LABEL) else "failed"
	# Post the replay first, then remove the label: a failed post keeps the
	# label so the next pass retries, and a failed removal is cleared on the
	# next pass, which finds this run's replay marker and only removes it.
	if not gh.comment(number, body):
		return "failed"
	return "replayed" if gh.remove_label(number, CAPACITY_WAIT_LABEL) else "failed"


def _cap_due(tracker: dict[str, Any], now: dt.datetime) -> bool:
	"""A claude-broker tracker open for BROKER_OUTAGE_CAP (issue #12038). It
	stays due after the first cap, so items that join later, or whose
	labelling failed, are handed over on a later pass; the alert goes once."""
	if tracker.get("provider") != BROKER_PROVIDER:
		return False
	opened = _parse_utc(tracker.get("opened")) or _parse_utc(tracker.get("created_at"))
	return opened is not None and now - opened >= BROKER_OUTAGE_CAP


def _capped_numbers(body: str) -> set[int]:
	"""Numbers the 24 h cap handed to a person (the cap marker's items=)."""
	match = CAP_MARKER_RE.search(body or "")
	return {int(part) for part in match.group("items").split(",") if part.isdigit()} if match else set()


def _broker_cap(gh: Any, tracker: dict[str, Any], body: str, targets: list[tuple[int, str]], *, now: dt.datetime, remove_wait_label: bool, cap_alerts: list[str], render_state: Callable[[str, set[str]], str] | None = None, incomplete: bool = False) -> tuple[str, set[str]] | None:
	"""Hand claude-broker items still waiting after 24 h to a person (issue #12038).

	Labels first: `ai:needs-human` on each target number (an item counts as
	handed over once that label is on; for capacity items a failed removal of
	the pipeline's own capacity-wait label is only logged). Then one PATCH
	writes the cap marker listing every handed-over number together with the
	caller's done state (render_state), so the exclusion from the automatic
	resume lands with the marker. Nothing handed over writes nothing; a failed
	label or PATCH is retried on the next pass (add_label is idempotent). The
	one alert goes out with the first marker. Returns (body, keys handed over),
	or None when nothing was written. The tracker stays open.
	"""
	first = CAP_MARKER_RE.search(body or "") is None
	labelled: set[int] = set()
	failed: set[int] = set()
	for number in sorted({number for number, _key in targets}):
		if not gh.add_label(number, NEEDS_HUMAN_LABEL):
			failed.add(number)
			continue
		labelled.add(number)
		if remove_wait_label and not gh.remove_label(number, CAPACITY_WAIT_LABEL):
			_log(f"op=cap tracker={tracker['number']} item={number} outcome=wait_label_remove_failed")
	if not labelled:
		if failed:
			_log(f"op=cap tracker={tracker['number']} kind={tracker.get('kind')} outcome=label_failed labelled=0 failed={len(failed)}")
		return None
	keys = {key for number, key in targets if number in labelled}
	match = CAP_MARKER_RE.search(body or "")
	at = match.group("at") if match else now.strftime("%Y-%m-%dT%H:%M:%SZ")
	items = sorted(_capped_numbers(body) | labelled)
	line = f"<!-- ai:provider-outage-cap:v1 at={at} items={','.join(str(number) for number in items)} -->"
	new_body = CAP_MARKER_RE.sub(line, body, count=1) if match else (body or "").rstrip("\n") + "\n" + line + "\n"
	if render_state is not None:
		new_body = render_state(new_body, keys)
	if not gh.patch_body(tracker["number"], new_body):
		_log(f"op=cap tracker={tracker['number']} kind={tracker.get('kind')} outcome=marker_write_failed labelled={len(labelled)} failed={len(failed)}")
		return None
	_log(f"op=cap tracker={tracker['number']} kind={tracker.get('kind')} outcome=capped labelled={len(labelled)} failed={len(failed)}")
	if first:
		text = (
			f"Claude key broker still unavailable after 24 h in {gh.repository}: tracker #{tracker['number']}; "
			f"{len(labelled)} item(s) labelled {NEEDS_HUMAN_LABEL}"
		)
		text += " (" + ", ".join(f"#{number}" for number in sorted(labelled)) + ")"
		if failed or incomplete:
			text += "; the rest are labelled on a later pass"
		cap_alerts.append(text + ".")
	return new_body, keys


def _record_cap_before_resume(gh: Any, tracker: dict[str, Any], body: str, targets: list[tuple[int, str]], *, now: dt.datetime, remove_wait_label: bool, cap_alerts: list[str], render_state: Callable[[str, set[str]], str] | None = None) -> tuple[str, set[str]] | None:
	"""Recovery guard for a claude-broker tracker past the 24 h cap (issue #12038).

	A cap pass whose marker PATCH failed leaves `ai:needs-human` on items the
	tracker body does not list, so the automatic resume would restart work
	already handed to a person. Before resuming, one paginated
	`issues?labels=ai:needs-human` listing finds such targets and _broker_cap
	records them (its label add is idempotent). Returns (body, keys recorded);
	None when the listing or the PATCH failed: the caller then resumes nothing
	this pass and the next pass retries.
	"""
	if not targets or not _cap_due(tracker, now):
		return body, set()
	listing = gh.list_issues(NEEDS_HUMAN_LABEL)
	if listing is None:
		_log(f"op=cap tracker={tracker['number']} kind={tracker.get('kind')} outcome=needs_human_listing_failed")
		return None
	flagged = {entry["number"] for entry in listing if isinstance(entry, dict) and isinstance(entry.get("number"), int)}
	handed = [(number, key) for number, key in targets if number in flagged]
	if not handed:
		return body, set()
	return _broker_cap(gh, tracker, body, handed, now=now, remove_wait_label=remove_wait_label, cap_alerts=cap_alerts, render_state=render_state)


def _resume_broker_outage(gh: Any, tracker: dict[str, Any], *, login: str, pool_available: bool, max_dispatch: int, workflow: str, alerts: list[str], cap_alerts: list[str], now: dt.datetime) -> None:
	"""Resume a claude-broker outage tracker (issue #12038) from the poller's
	pool step: the single broker probe per cycle (D4)."""
	body = render_wait_probe(tracker["body"], now)
	if gh.patch_body(tracker["number"], body):
		tracker = {**tracker, "body": body}
	else:
		_log(f"op=capacity_resume tracker={tracker['number']} kind=outage provider={BROKER_PROVIDER} outcome=probe_marker_write_failed")
	if not pool_available:
		if _cap_due(tracker, now):
			# Capped PRs leave the automatic resume (D5) through the cap
			# marker's items=, which _outage_label_targets skips; they are not
			# recorded as re-dispatched. Readable targets are capped now; the
			# unreadable ones on a later pass (the cap stays due).
			state = parse_resume(tracker["body"])
			targets, complete = _outage_label_targets(gh, tracker, login=login, skip_keys=state["labels"])
			_broker_cap(gh, tracker, tracker["body"], [(target["pr"], target["key"]) for target in targets], now=now, remove_wait_label=False, cap_alerts=cap_alerts, incomplete=not complete)
		_log(f"op=capacity_resume tracker={tracker['number']} kind=outage provider={BROKER_PROVIDER} outcome=waiting")
		return
	if _cap_due(tracker, now):
		# Items a failed cap PATCH left labelled but unrecorded stay with the
		# person (D5); nothing resumes until they are recorded.
		state = parse_resume(tracker["body"])
		targets, complete = _outage_label_targets(gh, tracker, login=login, skip_keys=state["labels"])
		recorded = _record_cap_before_resume(gh, tracker, tracker["body"], [(target["pr"], target["key"]) for target in targets], now=now, remove_wait_label=False, cap_alerts=cap_alerts)
		if recorded is None or not complete:
			_log(f"op=capacity_resume tracker={tracker['number']} kind=outage provider={BROKER_PROVIDER} outcome=resume_deferred reason={'cap_unrecorded' if recorded is None else 'targets_incomplete'}")
			return
		tracker = {**tracker, "body": recorded[0]}
	summary = resume(
		gh,
		tracker,
		workflow=workflow,
		max_dispatch=max_dispatch,
		release_rerun=_bool_env("PROVIDER_OUTAGE_RELEASE_RERUN_ENABLED", False),
		repository=gh.repository,
		scan_failure_markers=False,
	)
	if not summary["complete"]:
		_log(f"op=capacity_resume tracker={tracker['number']} kind=outage provider={BROKER_PROVIDER} outcome=partial dispatched={len(summary['dispatched'])} labels_removed={len(summary['labels_removed'])}")
		return
	alert = _close_recovered_outage(gh, tracker, summary, op="capacity_resume")
	if alert is not None:
		alerts.append(alert)


def capacity_resume(gh: Any, *, pool_available: bool, items_out: str | None, alert_out: str | None, max_dispatch: int, workflow: str, output_path: str | None = None, cap_alert_out: str | None = None, now: dt.datetime | None = None) -> dict[str, Any]:
	values = {"capacity_wait": "false", "pending": "0", "resumed": "0"}
	now = now or _utc_now()
	# One listing for both trackers (issue #12038): the capacity tracker and
	# a claude-broker outage tracker.
	trackers = find_trackers(gh)
	if trackers is None:
		_log("op=capacity_resume outcome=failed reason=tracker_lookup_failed")
		_write_output(output_path, values)
		return values
	capacity = [item for item in trackers if item["kind"] == "capacity"]
	broker_outage = next((item for item in trackers if item["kind"] == "outage" and item.get("provider") == BROKER_PROVIDER), None)
	alerts: list[str] = []
	cap_alerts: list[str] = []
	login = str(gh.login() or "").strip().lower() if (capacity or broker_outage) else ""
	if broker_outage is not None:
		if login:
			_resume_broker_outage(gh, broker_outage, login=login, pool_available=pool_available, max_dispatch=max_dispatch, workflow=workflow, alerts=alerts, cap_alerts=cap_alerts, now=now)
		else:
			_log(f"op=capacity_resume tracker={broker_outage['number']} kind=outage provider={BROKER_PROVIDER} outcome=failed reason=login_unavailable")
	# One capacity tracker per provider family (issue #12038): claude-pool
	# waits and claude-broker waits never share one, so the 24 h cap only
	# ever sees broker waits. The items file merges both.
	selected = [tracker for tracker in (
		next((item for item in capacity if item.get("provider") != BROKER_PROVIDER), None),
		next((item for item in capacity if item.get("provider") == BROKER_PROVIDER), None),
	) if tracker is not None]
	if not selected:
		_write_items(items_out, {"count": 0, "opened_at": "", "items": []})
		_log("op=capacity_resume outcome=idle")
	else:
		payloads: list[dict[str, Any]] = []
		pending_total = resumed_total = 0
		for tracker in selected:
			tracker_values = {"capacity_wait": "false", "pending": "0", "resumed": "0"}
			items_box: dict[str, Any] = {}
			_capacity_resume_tracker(gh, tracker, login=login, pool_available=pool_available, items_box=items_box, max_dispatch=max_dispatch, workflow=workflow, values=tracker_values, alerts=alerts, cap_alerts=cap_alerts, now=now)
			if tracker_values["capacity_wait"] == "true":
				values["capacity_wait"] = "true"
			pending_total += int(tracker_values["pending"])
			resumed_total += int(tracker_values["resumed"])
			if "payload" in items_box:
				payloads.append(items_box["payload"])
		values["pending"] = str(pending_total)
		values["resumed"] = str(resumed_total)
		if payloads:
			opened = sorted(payload["opened_at"] for payload in payloads if payload.get("opened_at"))
			_write_items(items_out, {"count": sum(payload["count"] for payload in payloads), "opened_at": opened[0] if opened else "", "items": [item for payload in payloads for item in payload["items"]]})
	if alerts:
		_write_alert(alert_out, "\n".join(alerts))
	if cap_alerts:
		_write_alert(cap_alert_out, "\n".join(cap_alerts))
	_write_output(output_path, values)
	return values


def _capacity_resume_tracker(gh: Any, tracker: dict[str, Any], *, login: str, pool_available: bool, items_box: dict[str, Any], max_dispatch: int, workflow: str, values: dict[str, str], alerts: list[str], cap_alerts: list[str], now: dt.datetime) -> None:
	"""The capacity half of capacity_resume (issue #7370), unchanged apart
	from the claude-broker cap (issue #12038). The items payload goes to
	items_box["payload"] (the caller merges both trackers' items)."""
	values["capacity_wait"] = "true"
	comments = gh.comments(tracker["number"])
	if comments is None or not login:
		_log(f"op=capacity_resume tracker={tracker['number']} outcome=failed reason=comments_unavailable")
		return
	done = parse_wait_done(tracker["body"])
	pending = pending_wait_items(comments, login=login, done=done)
	# Record this pass's time; a failed write only means the next tick
	# probes again (fail open toward more probes).
	body = render_wait_probe(tracker["body"], now)
	if not gh.patch_body(tracker["number"], body):
		body = tracker["body"]
		_log(f"op=capacity_resume tracker={tracker['number']} outcome=probe_marker_write_failed")
	values["pending"] = str(len(pending))
	items_box["payload"] = {"count": len(pending), "opened_at": tracker.get("opened") or "", "items": [{key: item[key] for key in ("kind", "item", "workflow", "run")} for item in pending]}
	if not pool_available:
		if _cap_due(tracker, now):
			# The done markers of the handed-over items are written in the
			# same PATCH as the cap marker, so they are never replayed.
			capped = _broker_cap(gh, tracker, body, [(int(item["item"]), item["key"]) for item in pending if item["kind"] in {"issue", "pr"} and item["item"].isdigit()], now=now, remove_wait_label=True, cap_alerts=cap_alerts, render_state=lambda text, keys: render_wait_done(text, done | keys))
			if capped is not None:
				body, labelled_keys = capped
				done.update(labelled_keys)
				remaining = [item for item in pending if item["key"] not in done]
				values["pending"] = str(len(remaining))
				items_box["payload"] = {"count": len(remaining), "opened_at": tracker.get("opened") or "", "items": [{key: item[key] for key in ("kind", "item", "workflow", "run")} for item in remaining]}
		_log(f"op=capacity_resume tracker={tracker['number']} outcome=waiting pending={values['pending']}")
		return
	if _cap_due(tracker, now):
		# Items a failed cap PATCH left labelled but unrecorded are not
		# replayed (D5); nothing replays until they are recorded.
		recorded = _record_cap_before_resume(gh, tracker, body, [(int(item["item"]), item["key"]) for item in pending if item["kind"] in {"issue", "pr"} and item["item"].isdigit()], now=now, remove_wait_label=True, cap_alerts=cap_alerts, render_state=lambda text, keys: render_wait_done(text, done | keys))
		if recorded is None:
			_log(f"op=capacity_resume tracker={tracker['number']} outcome=resume_deferred reason=cap_unrecorded")
			return
		body, recorded_keys = recorded
		if recorded_keys:
			done.update(recorded_keys)
			pending = [item for item in pending if item["key"] not in done]
			values["pending"] = str(len(pending))
			items_box["payload"] = {"count": len(pending), "opened_at": tracker.get("opened") or "", "items": [{key: item[key] for key in ("kind", "item", "workflow", "run")} for item in pending]}
	labelled_issues: set[int] | None = None
	counts = {"pr": 0, "issue": 0, "run": 0}
	not_rerun: list[str] = []
	complete = True
	for index, item in enumerate(pending):
		if index >= max_dispatch:
			complete = False
			break
		kind = item["kind"]
		outcome = "failed"
		if kind == "pr" and item["item"].isdigit():
			outcome = _resume_wait_pr(gh, item, login=login, workflow=workflow)
		elif kind == "issue" and item["item"].isdigit():
			if labelled_issues is None:
				# The listing only feeds a log line (an unlabelled issue is
				# still checked), so a failed read must not fail the item.
				listing = gh.list_issues(CAPACITY_WAIT_LABEL)
				labelled_issues = {entry["number"] for entry in listing or [] if isinstance(entry, dict) and isinstance(entry.get("number"), int)}
			outcome = _resume_wait_issue(gh, item, login=login, labelled=labelled_issues)
		elif kind == "run" and item["run"].isdigit():
			ok, status = gh.rerun_run(int(item["run"]))
			if ok:
				outcome = "rerun"
			elif status in (403, 404, 422):
				outcome = "not_rerun"
				not_rerun.append(f"run {item['run']} ({item['workflow']})")
		else:
			outcome = "done"
		_log(f"op=capacity_resume kind={kind} item={item['item']} run={item['run']} outcome={outcome}")
		if outcome == "failed":
			complete = False
			continue
		if outcome in {"dispatched", "replayed", "rerun"}:
			counts[kind] = counts.get(kind, 0) + 1
		done.add(item["key"])
		body = render_wait_done(body, done)
		if not gh.patch_body(tracker["number"], body):
			complete = False
			_log(f"op=capacity_resume tracker={tracker['number']} outcome=resume_marker_write_failed")
			break
	resumed = sum(counts.values())
	values["resumed"] = str(resumed)
	if complete:
		# Re-read the tracker before closing it: a wait recorded during this
		# pass must keep the tracker open for the next pass.
		latest = gh.comments(tracker["number"])
		if latest is None or pending_wait_items(latest, login=login, done=done):
			complete = False
	# Refresh the items file so the pool-health alert lists only the work
	# still waiting after this pass, not the pre-resume count.
	remaining = [item for item in pending if item["key"] not in done]
	items_box["payload"] = {"count": len(remaining), "opened_at": tracker.get("opened") or "", "items": [{key: item[key] for key in ("kind", "item", "workflow", "run")} for item in remaining]}
	if not complete:
		_log(f"op=capacity_resume tracker={tracker['number']} outcome=partial resumed={resumed}")
		return
	lines = [f"Claude pool capacity is back; resumed {resumed} item(s) ({counts['pr']} PR(s), {counts['issue']} issue(s), {counts['run']} run(s))."]
	if not_rerun:
		lines.append("Not re-run (older than 30 days or not re-runnable): " + "; ".join(not_rerun))
	if not gh.close_issue(tracker["number"]):
		_log(f"op=capacity_resume tracker={tracker['number']} outcome=close_failed")
		return
	gh.comment(tracker["number"], "\n".join(lines))
	values["capacity_wait"] = "false"
	alert = f"Claude pool capacity back in {gh.repository}: resumed {resumed} item(s) ({counts['pr']} PR(s), {counts['issue']} issue(s), {counts['run']} run(s)); tracker #{tracker['number']} closed."
	if not_rerun:
		alert += " Not re-run: " + "; ".join(not_rerun) + "."
	alerts.append(alert)
	_log(f"op=capacity_resume tracker={tracker['number']} outcome=closed resumed={resumed}")


def _write_items(path: str | None, payload: dict[str, Any]) -> None:
	if path:
		try:
			Path(path).write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
		except OSError as exc:
			_log(f"op=write_items outcome=failed reason=os_error type={type(exc).__name__}")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _read_texts(paths: Iterable[str]) -> list[str]:
	texts: list[str] = []
	for path in paths:
		try:
			with open(path, encoding="utf-8", errors="replace") as handle:
				texts.append(handle.read(2_000_000))
		except OSError:
			continue
	return texts


def _repository(args: argparse.Namespace) -> str:
	repository = getattr(args, "repo", "") or os.environ.get("REPOSITORY", "") or os.environ.get("GITHUB_REPOSITORY", "")
	if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
		raise ValueError("invalid repository")
	return repository


def main(argv: list[str] | None = None) -> int:
	parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
	sub = parser.add_subparsers(dest="command", required=True)
	p_classify = sub.add_parser("classify")
	p_classify.add_argument("--log-file", action="append", default=[])
	p_classify.add_argument("--probe-cache", default="")
	p_classify.add_argument("--pool-reason-file", default="")
	p_probe = sub.add_parser("probe")
	p_probe.add_argument("--probe-cache", default="")
	p_open = sub.add_parser("open")
	p_open.add_argument("--repo", default="")
	p_open.add_argument("--kind", choices=sorted(KIND_TITLES), default="outage")
	p_open.add_argument("--provider", default="openrouter")
	p_open.add_argument("--status", default="unknown")
	p_open.add_argument("--release-run", default="")
	p_open.add_argument("--release-workflow", default="")
	p_open.add_argument("--alert-out", default="")
	p_close = sub.add_parser("close")
	p_close.add_argument("--repo", default="")
	p_close.add_argument("--kind", choices=sorted(KIND_TITLES), default="capacity")
	p_close.add_argument("--alert-out", default="")
	p_mark = sub.add_parser("mark-label")
	p_mark.add_argument("--repo", default="")
	p_mark.add_argument("--item", type=int, required=True)
	p_mark.add_argument("--pr", type=int, required=True)
	p_mark.add_argument("--head", default="")
	p_mark.add_argument("--run", default="")
	p_mark.add_argument("--provider", default="")
	p_resume = sub.add_parser("capacity-resume")
	p_resume.add_argument("--repo", default="")
	p_resume.add_argument("--pool-available", default="false")
	p_resume.add_argument("--alert-out", default="")
	p_resume.add_argument("--items-out", default="")
	p_resume.add_argument("--max-dispatch", type=int, default=0)
	p_resume.add_argument("--review-workflow", default="")
	p_resume.add_argument("--cap-alert-out", default="")
	p_sweep = sub.add_parser("sweep")
	p_sweep.add_argument("--repo", default="")
	p_sweep.add_argument("--status-only", action="store_true")
	p_sweep.add_argument("--alert-out", default="")
	p_sweep.add_argument("--probe-cache", default="")
	args = parser.parse_args(argv)
	try:
		if args.command == "classify":
			if not _bool_env("PROVIDER_OUTAGE_CLASSIFY_ENABLED", True):
				print("reason=none detail=disabled")
				return 0
			result = classify(_read_texts(args.log_file), lambda: cached_probe(args.probe_cache or None), pool_reason=read_pool_reason(args.pool_reason_file or None))
			print(" ".join(f"{key}={value}" for key, value in result.items()))
			_log(f"op=classify {' '.join(f'{key}={value}' for key, value in result.items())}")
			return 0
		if args.command == "probe":
			result = cached_probe(args.probe_cache or None)
			print(f"outcome={result['outcome']} status={result['status']}")
			return 0
		gh = GitHub(_repository(args))
		if args.command == "open":
			result = open_tracker(gh, kind=args.kind, provider=args.provider, status=args.status, release_run=str(args.release_run or ""), release_workflow=args.release_workflow)
			if result.get("alert"):
				_write_alert(args.alert_out or None, open_alert_text(args.kind, result["provider"], result["status"], gh.repository, result.get("number")))
			elif result.get("outcome") == "failed":
				# No tracker could be read or created: alert anyway so the
				# outage is never silent (per-PR alerts are suppressed for it).
				_write_alert(args.alert_out or None, open_alert_text(args.kind, result["provider"], result["status"], gh.repository, "unavailable (tracker lookup or create failed)"))
			print(f"alert={1 if result.get('alert') else 0} outcome={result['outcome']} tracker={result.get('number') or ''}")
			return 0
		if args.command == "close":
			print(f"outcome={close_tracker(gh, kind=args.kind, alert_out=args.alert_out or None)}")
			return 0
		if args.command == "mark-label":
			mark_label(gh, item=args.item, pr=args.pr, head=args.head, run=args.run, provider=_token(args.provider))
			return 0
		if args.command == "capacity-resume":
			capacity_resume(
				gh,
				pool_available=str(args.pool_available).strip().lower() == "true",
				items_out=args.items_out or None,
				alert_out=args.alert_out or None,
				max_dispatch=args.max_dispatch if args.max_dispatch > 0 else _int_env("PROVIDER_OUTAGE_RESUME_MAX_DISPATCH", 50),
				workflow=args.review_workflow or os.environ.get("PROVIDER_OUTAGE_REVIEW_WORKFLOW", "") or ("internal-review.yml" if gh.repository == SOURCE_REPO else "ai-review.yml"),
				output_path=os.environ.get("GITHUB_OUTPUT"),
				cap_alert_out=args.cap_alert_out or None,
			)
			return 0
		if args.command == "sweep":
			sweep(gh, probe=lambda: cached_probe(args.probe_cache or None), output_path=os.environ.get("GITHUB_OUTPUT"), alert_out=args.alert_out or None, status_only=args.status_only)
			return 0
	except Exception as exc:  # fail open; never print secrets (exception text is type only)
		_log(f"op={args.command} outcome=failed reason=exception type={type(exc).__name__}")
		if args.command == "sweep":
			_write_output(os.environ.get("GITHUB_OUTPUT"), {"paused": "false", "outage_open": "false", "capacity_open": "false", "recovered": "false"})
		return 0
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
