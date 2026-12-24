#!/usr/bin/env python3
"""Duplicate-issue gate before automated issue creation (ISSUE_DEDUP_GATE).

Phase 1 of docs/plans/issue-dedup-gate-plan.md: the gate core. It is called by
the reusable workflow ``.github/workflows/issue_dedup_gate.yml`` (and, from
later phases, by the heal intake and check-failure triage). It asks Opus 5.5
(engine role ``ISSUE_DEDUP_GATE``, read profile) whether each issue candidate
already has an open issue, an open PR fixing it, or a merged fix, and returns
one decision per candidate. It writes nothing to GitHub: callers do every write.

Subcommands:

  * ``check --creator <heal_intake|check_triage|auto_heal> --candidates F
    --context-dir D --out O [--mode dedup|dedup_and_enrich]
    [--enrichment-schema-file F] [--target-repository R]
    [--api-fixture F]`` -- run the gate on a batch of at most 20 candidates
    and write ``[{key, decision, target_url, note, verdict, confidence,
    reason}]`` to ``O`` (plus ``enrichment``, an object or ``null``, in
    ``dedup_and_enrich``). Exit 0, or 2 when the input is unusable (no output
    file is written then).
  * ``validate --in F [--mode dedup|dedup_and_enrich] [--keys k1,k2]`` --
    schema check of a ``{"verdicts": [...]}`` reply. Exit 0 valid, 1 invalid.
  * ``held-age --first-held-at <iso> [--max-hours H]`` -- prints ``expired``
    or ``active`` (an invalid timestamp prints ``expired`` and exits 2).

Trust model: candidate text, every GitHub read and the model's reply are
untrusted. Text is neutralised (``neutralise``, the same routing-key rewrites
as scripts/check_failure_triage.sh) and wrapped in ``<untrusted_external_data>``.
The model runs through ``claude_run`` (scripts/ai_engine.sh) in the read-only,
credential-free container; it never gets a token. It may ask for GitHub reads
as data (``{"github_requests": [...]}``); the runner performs them with
``_gh_get``, which only sends GET requests to an allowlist of paths. A
``high`` verdict changes the decision only after code re-reads the cited
object. The gate never runs codex and never writes a fallback report (G6): any
engine failure is ``unavailable`` and the decision is ``hold``. One exception:
when the engine call of the one schema retry (re-asking after an invalid
reply) itself fails, the batch keeps the fail-open ``create`` of that invalid
reply (``outcome=invalid``), the result before the retry existed.

Log lines (stdout): one ``ISSUE_DEDUP_GATE creator= repo= key= verdict=
confidence= target= decision= outcome=`` per candidate and one
``ISSUE_DEDUP_GATE op=batch candidates= api_calls= outcome=`` per batch; one
``ISSUE_DEDUP_GATE op=invalid_reply`` per rejected reply and one
``ISSUE_DEDUP_GATE op=schema_retry_engine_failed`` when the retry call fails.
In ``dedup_and_enrich`` only: one ``ISSUE_DEDUP_GATE op=enrichment
outcome=disabled reason=`` per batch that runs the gate with enrichment off
(an unusable schema or prompt section; a batch whose gate switch is off logs
only ``op=batch ... outcome=disabled``), and one
``ISSUE_DEDUP_GATE op=enrichment key= outcome=ok|dropped reason=`` per
candidate whose enrichment was kept or dropped.

Enrichment (issue #11532): the caller owns every enrichment field and passes
its contract as ``enrichment_schema`` (``{"context_fields": [...], "fields":
{name: {"type", "max_length", "required"}}}``); this script defines no field
names. Enrichment is kept only on a ``new`` verdict of a candidate whose
``enrich`` flag is absent or true, and only when it matches the schema. Any
problem drops the enrichment to ``null`` and keeps the verdict (fail open).
"""

from __future__ import annotations

import argparse
import base64
import datetime
import hashlib
import hmac
import json
import math
import os
import re
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
PROMPT_RELATIVE = Path("prompts") / "mode-issue-dedup-gate.txt"

ROLE = "ISSUE_DEDUP_GATE"
LOG_PREFIX = "ISSUE_DEDUP_GATE"
CREATORS: tuple[str, ...] = ("heal_intake", "check_triage", "auto_heal")
# `dedup_and_enrich` (issue #11532) serves tele-funtoken-msg-scoring's
# docs/plans/auto-heal-perf-remediation-enrichment-plan.md (#5699), which calls
# this gate `issue_precreate_gate.yml`. The caller supplies the enrichment field
# contract (`enrichment_schema`); no field name is defined here.
MODES: tuple[str, ...] = ("dedup", "dedup_and_enrich")
# Kept (empty) so the `(reserved)` branch of cmd_check stays available.
RESERVED_MODES: tuple[str, ...] = ()
ENRICH_MODE = "dedup_and_enrich"
# The prompt template's enrichment section starts at this line; `dedup` uses
# only the text before it, so its prompt stays byte-identical.
ENRICHMENT_SECTION_MARKER = "=== ENRICHMENT (mode dedup_and_enrich only) ==="
ENRICHMENT_FIELD_RE = re.compile(r"[a-z][a-z0-9_]{0,39}")
ENRICHMENT_TYPES: tuple[str, ...] = ("string", "integer", "number", "boolean", "string_array")
ENRICHMENT_MAX_FIELDS = 20
ENRICHMENT_MAX_CONTEXT_FIELDS = 10
ENRICHMENT_STRING_MAX = 2000
# Each forwarded context value and the serialised enrichment; well inside the
# 32 KB per-candidate limit (an assumption, not a TFMS requirement).
ENRICHMENT_VALUE_MAX_BYTES = 8192
ENRICHMENT_SCHEMA_MAX_BYTES = 16384
VERDICTS: tuple[str, ...] = ("new", "duplicate", "already_fixed")
CONFIDENCES: tuple[str, ...] = ("high", "medium", "low")
TARGET_KINDS: tuple[str, ...] = ("issue", "pull", "commit")
DECISIONS: tuple[str, ...] = (
	"create",
	"comment_existing",
	"skip_pending_deploy",
	"create_with_previous_fix",
	"hold",
	"create_hold_expired",
)
OUTCOMES: tuple[str, ...] = ("ok", "disabled", "invalid", "reverify_failed", "unavailable", "hold_expired")
VERDICT_KEYS = frozenset(("key", "verdict", "confidence", "target", "reason", "enrichment"))
TARGET_KEYS = frozenset(("kind", "repo", "number", "sha"))

MAX_CANDIDATES = 20
MAX_CANDIDATE_BYTES = 32768
# The whole batch reaches the workflow step as one environment string, which
# Linux caps at 131072 bytes (MAX_ARG_STRLEN); keep well under it.
MAX_BATCH_BYTES = 98304
MAX_REQUESTS_PER_ROUND = 5
REASON_MAX = 400
TITLE_MAX_BYTES = 512
BODY_MAX_BYTES = 16384
FIELD_MAX_BYTES = 4096
READ_RESULT_MAX_BYTES = 16384
REPLY_MAX_BYTES = 262144
GH_OUTPUT_MAX_BYTES = 4 * 1024 * 1024
REQUEST_PATH_MAX = 512
SEARCH_TERMS_MAX = 6
COMMITS_PER_PAGE = 50
EXISTING_ISSUES_MAX = 100
MARKER_FIELD_MAX = 60000
FUTURE_SKEW_SECONDS = 300
ENGINE_MIN_SECONDS = 30
GH_CALL_TIMEOUT_SECONDS = 30

DEFAULT_MAX_HOLD_HOURS = 6.0
DEFAULT_MAX_READ_ROUNDS = 3
DEFAULT_TIMEOUT_SECONDS = 600

KEY_RE = re.compile(r"^[A-Za-z0-9._:/-]{1,128}$")
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")
FULL_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
BRANCH_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._/-]{0,99}$")
ISO_Z_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z$")
RUN_ID_RE = re.compile(r"^[0-9]{1,20}$")
B64_RE = re.compile(r"^[A-Za-z0-9+/]*={0,2}$")
LABEL_RE = re.compile(r"^[A-Za-z0-9:._/-]{1,50}$")
LOG_UNSAFE_RE = re.compile(r"[^A-Za-z0-9._:/#@+-]")

# --- untrusted-text neutralisation -----------------------------------------
# Keep these routing keys and rewrites in sync with the diagnosis neutralizer
# in scripts/check_failure_triage.sh (tests/test_issue_dedup_gate.py checks
# the key tuple against that file).
ROUTING_KEYS: tuple[str, ...] = ("integration branch", "target branch", "tracking issue", "depends on",
	"local id", "managed by", "prior_pr_baseline_branch", "files_touched")
_ROUTING_KEY_RE = re.compile(r"\b(" + "|".join(re.escape(key).replace(r"\ ", r"\s+") for key in ROUTING_KEYS) + r")(\s*\**\s*):", re.IGNORECASE)
# C0/C1 controls (newline and tab kept) and bidi overrides.
_CONTROL_RE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")
_UNTRUSTED_TAG_RE = re.compile(r"<(/?)(untrusted_external_data)", re.IGNORECASE)


def _cap_bytes(text: str, max_bytes: int) -> str:
	encoded = text.encode("utf-8")
	if len(encoded) <= max_bytes:
		return text
	return encoded[:max_bytes].decode("utf-8", errors="ignore") + " [truncated]"


def neutralise(text: Any, max_bytes: int = FIELD_MAX_BYTES) -> str:
	"""Untrusted text made inert for the prompt and for any later issue body.

	The check_failure_triage.sh diagnosis rewrites (routing keys, ``Re-issued
	from #``, ``review-blocked-reissue``, ``<!--``), then control characters
	stripped, ``<untrusted_external_data`` tags escaped, and a byte cap.
	"""
	if text is None:
		text = ""
	elif not isinstance(text, str):
		text = str(text)
	text = _ROUTING_KEY_RE.sub(r"\1 (untrusted)\2:", text)
	text = re.sub(r"Re-issued from\s*#", "Re-issued from (untrusted) #", text, flags=re.IGNORECASE)
	text = re.sub(r"review-blocked-reissue", "review-blocked (untrusted) reissue", text, flags=re.IGNORECASE)
	text = text.replace("<!--", "&lt;!--")
	text = _CONTROL_RE.sub(" ", text)
	text = _UNTRUSTED_TAG_RE.sub(r"&lt;\1\2", text)
	return _cap_bytes(text, max_bytes)


def untrusted(text: Any, max_bytes: int = FIELD_MAX_BYTES) -> str:
	return f"<untrusted_external_data>{neutralise(text, max_bytes)}</untrusted_external_data>"


def _log_value(value: Any) -> str:
	text = LOG_UNSAFE_RE.sub("_", "" if value is None else str(value))[:200]
	return text or "-"


def log_line(**fields: Any) -> None:
	print(LOG_PREFIX + " " + " ".join(f"{name}={_log_value(value)}" for name, value in fields.items()), flush=True)


# --- environment -------------------------------------------------------------


def env_switch(name: str, env: dict[str, str] | None = None) -> bool:
	"""Default-on switch: empty or unset is on; any value other than ``true`` is off."""
	value = (os.environ if env is None else env).get(name, "").strip()
	return True if not value else value.lower() == "true"


def env_number(name: str, default: float, low: float, high: float | None = None, clamp: bool = False, env: dict[str, str] | None = None) -> float:
	raw = (os.environ if env is None else env).get(name, "").strip()
	if not raw:
		return default
	try:
		value = float(raw)
	except ValueError:
		return default
	if value != value or value in (float("inf"), float("-inf")):
		return default
	if clamp:
		value = max(low, value)
		return min(high, value) if high is not None else value
	if value < low or (high is not None and value > high):
		return default
	return value


def max_hold_hours(env: dict[str, str] | None = None) -> float:
	value = env_number("ISSUE_DEDUP_GATE_MAX_HOLD_HOURS", DEFAULT_MAX_HOLD_HOURS, 0.0, 720.0, env=env)
	return value if value > 0 else DEFAULT_MAX_HOLD_HOURS


def max_read_rounds(env: dict[str, str] | None = None) -> int:
	return int(env_number("ISSUE_DEDUP_GATE_MAX_READ_ROUNDS", DEFAULT_MAX_READ_ROUNDS, 0, 5, clamp=True, env=env))


def timeout_seconds(env: dict[str, str] | None = None) -> int:
	return int(env_number("ISSUE_DEDUP_GATE_TIMEOUT_SECONDS", DEFAULT_TIMEOUT_SECONDS, 60, None, clamp=True, env=env))


def gate_enabled(creator: str, env: dict[str, str] | None = None) -> bool:
	"""The global switch, then the creator's own (``auto_heal`` has only the global one)."""
	if not env_switch("ISSUE_DEDUP_GATE_ENABLED", env):
		return False
	if creator == "heal_intake":
		return env_switch("ISSUE_DEDUP_GATE_HEAL_INTAKE_ENABLED", env)
	if creator == "check_triage":
		return env_switch("ISSUE_DEDUP_GATE_CHECK_TRIAGE_ENABLED", env)
	return True


# --- time --------------------------------------------------------------------


def parse_iso(value: Any) -> float | None:
	"""Epoch seconds of a ``YYYY-MM-DDTHH:MM:SS[.ffffff]Z`` timestamp, else ``None``."""
	if not isinstance(value, str) or not ISO_Z_RE.match(value):
		return None
	try:
		parsed = datetime.datetime.fromisoformat(value[:-1] + "+00:00")
	except ValueError:
		return None
	return parsed.timestamp()


def iso_from_epoch(seconds: float) -> str:
	return datetime.datetime.fromtimestamp(int(seconds), datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _github_time(value: Any) -> float | None:
	"""Epoch seconds of a GitHub API timestamp (``Z`` or a numeric offset)."""
	if not isinstance(value, str) or not value:
		return None
	text = value[:-1] + "+00:00" if value.endswith(("Z", "z")) else value
	try:
		parsed = datetime.datetime.fromisoformat(text)
	except ValueError:
		return None
	if parsed.tzinfo is None:
		return None
	return parsed.timestamp()


def held_age(first_held_at: Any, now: float, max_hours: float) -> str:
	"""``expired`` once ``now - first_held_at >= max_hours`` (exactly the cap is expired).

	An unparseable timestamp, or one more than 5 minutes in the future, is also
	``expired``, so a bad hold can never block issue creation forever.
	"""
	held = parse_iso(first_held_at)
	if held is None or held - now > FUTURE_SKEW_SECONDS:
		return "expired"
	return "expired" if now - held >= max_hours * 3600 else "active"


# --- markers -----------------------------------------------------------------


def _check_marker_fields(creator: str, key: str) -> None:
	if creator not in CREATORS:
		raise ValueError("invalid creator")
	if not isinstance(key, str) or not KEY_RE.match(key):
		raise ValueError("invalid key")


def _b64(data: str | bytes) -> str:
	raw = data.encode("utf-8") if isinstance(data, str) else data
	return base64.b64encode(raw).decode("ascii")


def _unb64(value: str) -> str | None:
	if len(value) > MARKER_FIELD_MAX or not B64_RE.match(value):
		return None
	try:
		return base64.b64decode(value, validate=True).decode("utf-8")
	except (ValueError, UnicodeDecodeError):
		return None


def occurrence_marker(creator: str, key: str, run: str | int) -> str:
	_check_marker_fields(creator, key)
	run = str(run)
	if not RUN_ID_RE.match(run):
		raise ValueError("invalid run id")
	return f"<!-- issue-dedup-gate:occurrence:v1 creator={creator} key={key} run={run} -->"


_OCCURRENCE_RE = re.compile(r"<!-- issue-dedup-gate:occurrence:v1 creator=(\S+) key=(\S+) run=(\S+) -->")


def parse_occurrence_marker(text: str) -> dict[str, str] | None:
	match = _OCCURRENCE_RE.search(text or "")
	if not match:
		return None
	creator, key, run = match.groups()
	if creator not in CREATORS or not KEY_RE.match(key) or not RUN_ID_RE.match(run):
		return None
	return {"creator": creator, "key": key, "run": run}


def _signing_secret(secret: str | None) -> str:
	return os.environ.get("AI_COMMENT_SIGNING_SECRET", "") if secret is None else secret


def _held_signature(secret: str, creator: str, key: str, first_held_at: str, attempts: int, payload_b64: str) -> str:
	message = "\n".join((
		"issue-dedup-gate:held:v1",
		f"creator={creator}",
		f"key={key}",
		f"first_held_at={first_held_at}",
		f"attempts={attempts}",
		f"payload_b64={payload_b64}",
	))
	return hmac.new(secret.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).hexdigest()


def held_marker(creator: str, key: str, first_held_at: str, attempts: int, payload: str | bytes, secret: str | None = None) -> str:
	"""Signed held-report marker (HMAC-SHA256 with ``AI_COMMENT_SIGNING_SECRET``).

	Raises ``ValueError`` without a secret or on an invalid field.
	"""
	_check_marker_fields(creator, key)
	if parse_iso(first_held_at) is None:
		raise ValueError("invalid first_held_at")
	if not isinstance(attempts, int) or isinstance(attempts, bool) or not 0 <= attempts <= 999999:
		raise ValueError("invalid attempts")
	payload_b64 = _b64(payload)
	if len(payload_b64) > MARKER_FIELD_MAX:
		raise ValueError("payload too large")
	key_material = _signing_secret(secret)
	if not key_material:
		raise ValueError("AI_COMMENT_SIGNING_SECRET is not set")
	sig = _held_signature(key_material, creator, key, first_held_at, attempts, payload_b64)
	return (
		f"<!-- issue-dedup-gate:held:v1 creator={creator} key={key} first_held_at={first_held_at} "
		f"attempts={attempts} payload_b64={payload_b64} sig={sig} -->"
	)


_HELD_RE = re.compile(
	r"<!-- issue-dedup-gate:held:v1 creator=(\S+) key=(\S+) first_held_at=(\S+) attempts=([0-9]{1,6}) "
	r"payload_b64=(\S*) sig=([0-9a-f]{64}) -->"
)


def parse_held_marker(text: str, secret: str | None = None) -> dict[str, Any] | None:
	"""The fields of a held marker whose signature verifies; ``None`` otherwise (and without a secret)."""
	key_material = _signing_secret(secret)
	if not key_material:
		return None
	match = _HELD_RE.search(text or "")
	if not match:
		return None
	creator, key, first_held_at, attempts_text, payload_b64, sig = match.groups()
	if creator not in CREATORS or not KEY_RE.match(key) or parse_iso(first_held_at) is None:
		return None
	attempts = int(attempts_text)
	expected = _held_signature(key_material, creator, key, first_held_at, attempts, payload_b64)
	if not hmac.compare_digest(expected, sig):
		return None
	payload = _unb64(payload_b64)
	if payload is None:
		return None
	return {"creator": creator, "key": key, "first_held_at": first_held_at, "attempts": attempts, "payload": payload}


def pending_marker(creator: str, key: str, first_held_at: str, title: str, body: str, label: str) -> str:
	"""Unsigned pending-candidate marker; the Phase 3 caller trusts it by comment author."""
	_check_marker_fields(creator, key)
	if parse_iso(first_held_at) is None:
		raise ValueError("invalid first_held_at")
	if not isinstance(label, str) or not LABEL_RE.match(label):
		raise ValueError("invalid label")
	title_b64 = _b64(title)
	body_b64 = _b64(body)
	if len(title_b64) + len(body_b64) > MARKER_FIELD_MAX:
		raise ValueError("candidate too large")
	return (
		f"<!-- issue-dedup-gate:pending:v1 creator={creator} key={key} first_held_at={first_held_at} "
		f"title_b64={title_b64} body_b64={body_b64} label={label} -->"
	)


_PENDING_RE = re.compile(
	r"<!-- issue-dedup-gate:pending:v1 creator=(\S+) key=(\S+) first_held_at=(\S+) "
	r"title_b64=(\S*) body_b64=(\S*) label=(\S+) -->"
)


def parse_pending_marker(text: str) -> dict[str, str] | None:
	match = _PENDING_RE.search(text or "")
	if not match:
		return None
	creator, key, first_held_at, title_b64, body_b64, label = match.groups()
	if creator not in CREATORS or not KEY_RE.match(key) or parse_iso(first_held_at) is None or not LABEL_RE.match(label):
		return None
	title = _unb64(title_b64)
	body = _unb64(body_b64)
	if title is None or body is None:
		return None
	return {"creator": creator, "key": key, "first_held_at": first_held_at, "title": title, "body": body, "label": label}


# --- GitHub reads ------------------------------------------------------------

# Paths the model may ask for (and re-verification uses). Spec: Phase 1 step 1.
MODEL_ALLOWLIST: tuple[re.Pattern[str], ...] = (
	re.compile(r"^repos/[^/]+/[^/]+/(issues|pulls|commits)/[0-9A-Za-z]+$"),
	re.compile(r"^repos/.+/compare/[0-9a-f]{7,40}\.\.\.[0-9a-f]{7,40}$"),
	re.compile(r"^search/issues\?q="),
)
# The runner's own context reads, always built by this script, never taken
# from the model (plan decision D3).
INTERNAL_PATTERNS: tuple[re.Pattern[str], ...] = (
	re.compile(r"^repos/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$"),
	re.compile(
		r"^repos/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/commits\?sha=[A-Za-z0-9._/-]{1,100}"
		r"&since=\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z&per_page=50$"
	),
	re.compile(r"^repos/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/compare/[0-9a-f]{7,40}\.\.\.[A-Za-z0-9_][A-Za-z0-9._/-]{0,99}$"),
)
_PATH_PART_RE = re.compile(r"^[A-Za-z0-9_./-]+$")
_QUERY_RE = re.compile(r"^[A-Za-z0-9_.~%+=&:*-]*$")
_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


def path_shape_ok(path: Any) -> bool:
	"""Structural checks every read path must pass before any allowlist match."""
	if not isinstance(path, str) or not path or len(path) > REQUEST_PATH_MAX:
		return False
	if path.startswith("/") or _SCHEME_RE.match(path) or "//" in path:
		return False
	if any(char in path for char in " \t\r\n@#\\"):
		return False
	path_part, _, query = path.partition("?")
	if not _PATH_PART_RE.match(path_part):
		return False
	if any(segment in ("", ".", "..") for segment in path_part.split("/")):
		return False
	if query and not _QUERY_RE.match(query):
		return False
	return True


def model_path_allowed(path: Any, allowed_repos: set[str] | None = None) -> bool:
	"""A model-requested path: shape checks, the spec allowlist, and (when given) one of the batch's repos."""
	if not path_shape_ok(path) or not any(pattern.match(path) for pattern in MODEL_ALLOWLIST):
		return False
	if path.startswith("repos/"):
		parts = path.split("/")
		if len(parts) < 4 or not REPO_RE.match(f"{parts[1]}/{parts[2]}"):
			return False
		if path.split("?")[0].count("/") != 4:
			return False
		if "/compare/" in path and parts[3] != "compare":
			return False
		if allowed_repos is not None and f"{parts[1]}/{parts[2]}".lower() not in allowed_repos:
			return False
	elif allowed_repos is not None:
		# A search must name only the batch's repos (`repo:` qualifiers) and no org/user scope.
		# Exactly one `q` (a second one could be the one GitHub runs), no
		# parentheses (an OR-ed sub-query), and no negated scope (`-repo:X` or
		# `NOT repo:X` searches every repository except X).
		q_values = urllib.parse.parse_qs(path.partition("?")[2], keep_blank_values=True).get("q", [])
		if len(q_values) != 1 or "(" in q_values[0] or ")" in q_values[0]:
			return False
		scopes = re.findall(r"(?<![A-Za-z0-9_])(-|NOT\s+)?(repo|org|user|owner):\"?([^\s\"]+)", q_values[0], flags=re.IGNORECASE)
		if not scopes or any(negated or kind.lower() != "repo" or value.lower() not in allowed_repos for negated, kind, value in scopes):
			return False
	return True


def internal_path_allowed(path: Any) -> bool:
	return path_shape_ok(path) and any(pattern.match(path) for pattern in INTERNAL_PATTERNS)


class GitHubReader:
	"""The only GitHub reader (``_gh_get``): GET only, allowlisted paths, counted calls.

	``fixture`` (a path -> response map) replaces ``gh api`` for tests and the
	smoke job; the allowlist is checked before it is consulted. A missing
	fixture entry, or a ``null`` value, is a failed read.
	"""

	def __init__(self, fixture: dict[str, Any] | None = None, deadline: float | None = None, allowed_repos: set[str] | None = None):
		self.fixture = fixture
		self.deadline = deadline
		self.allowed_repos = allowed_repos
		self.calls = 0
		self.paths: list[str] = []

	def allowed(self, path: Any, internal: bool = False) -> bool:
		if model_path_allowed(path, self.allowed_repos):
			return True
		return internal and internal_path_allowed(path)

	def _gh_get(self, path: str, *, internal: bool = False) -> Any:
		if not self.allowed(path, internal=internal):
			raise PermissionError("path not allowed")
		self.calls += 1
		self.paths.append(path)
		if self.fixture is not None:
			value = self.fixture.get(path)
			return json.loads(json.dumps(value)) if value is not None else None
		remaining = GH_CALL_TIMEOUT_SECONDS
		if self.deadline is not None:
			remaining = min(remaining, int(self.deadline - time.monotonic()))
		if remaining < 1:
			return None
		env = {key: value for key, value in os.environ.items() if key not in ("GH_HOST", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN")}
		env["GH_PROMPT_DISABLED"] = "1"
		try:
			proc = subprocess.run(
				["gh", "api", "--method", "GET", "-H", "Accept: application/vnd.github+json", path],
				capture_output=True,
				timeout=remaining,
				env=env,
				stdin=subprocess.DEVNULL,
				check=False,
			)
		except (OSError, subprocess.TimeoutExpired):
			return None
		if proc.returncode != 0 or len(proc.stdout) > GH_OUTPUT_MAX_BYTES:
			return None
		try:
			return json.loads(proc.stdout.decode("utf-8", errors="replace"))
		except ValueError:
			return None

	def get(self, path: str, *, internal: bool = False) -> Any:
		try:
			return self._gh_get(path, internal=internal)
		except PermissionError:
			return None


# --- context -----------------------------------------------------------------

_STOP_WORDS = frozenset("""
a an and are as at be by for from has have in into is it its of on or that the this to was were will with
failed failure fail error errors run runs job jobs workflow check checks issue issues report main
""".split())


def search_terms(title: Any) -> list[str]:
	"""Up to six alphanumeric terms from a title, stop words removed, in order."""
	terms: list[str] = []
	for word in re.findall(r"[A-Za-z0-9]+", title if isinstance(title, str) else ""):
		lower = word.lower()
		if len(lower) < 3 or lower in _STOP_WORDS or lower in terms:
			continue
		terms.append(lower)
		if len(terms) >= SEARCH_TERMS_MAX:
			break
	return terms


def search_path(repo: str, titles: list[str]) -> str:
	"""One ``search/issues`` path per repo: open issues and PRs matching any term.

	The terms are OR-ed (six terms are five operators, GitHub's limit), since
	six AND-ed terms would rarely match a duplicate worded differently.
	"""
	terms: list[str] = []
	for title in titles:
		for term in search_terms(title):
			if term not in terms and len(terms) < SEARCH_TERMS_MAX:
				terms.append(term)
	query = f"repo:{repo} is:open"
	if terms:
		query += " " + " OR ".join(terms)
	return "search/issues?q=" + urllib.parse.quote_plus(query) + "&per_page=30"


def _summarise_search(result: Any) -> Any:
	if not isinstance(result, dict) or not isinstance(result.get("items"), list):
		return {"error": "read_failed"}
	hits = []
	for item in result["items"][:30]:
		if not isinstance(item, dict) or not isinstance(item.get("number"), int):
			continue
		hits.append({
			"number": item["number"],
			"kind": "pull" if isinstance(item.get("pull_request"), dict) else "issue",
			"state": neutralise(item.get("state"), 16),
			"title": untrusted(item.get("title"), TITLE_MAX_BYTES),
		})
	return hits


def _summarise_commits(commits: Any) -> Any:
	if not isinstance(commits, list):
		return {"error": "read_failed"}
	out = []
	for entry in commits[:COMMITS_PER_PAGE]:
		if not isinstance(entry, dict) or not isinstance(entry.get("sha"), str):
			continue
		commit = entry.get("commit") if isinstance(entry.get("commit"), dict) else {}
		message = commit.get("message") if isinstance(commit.get("message"), str) else ""
		committer = commit.get("committer") if isinstance(commit.get("committer"), dict) else {}
		out.append({
			"sha": entry["sha"] if FULL_SHA_RE.match(entry["sha"]) else "",
			"message": untrusted(message.splitlines()[0] if message else "", TITLE_MAX_BYTES),
			"date": neutralise(committer.get("date"), 40),
		})
	return out


def build_context(
	candidate: dict[str, Any],
	existing_issues: Any,
	search_result: Any,
	commits: Any,
	*,
	enrich_mode: bool = False,
	context_fields: Any = (),
) -> dict[str, Any]:
	"""The per-candidate context bundle the model sees; every free-text field is untrusted.

	With ``enrich_mode`` (``dedup_and_enrich`` with a valid schema) it also
	carries the effective ``enrich`` flag and, for an enriched candidate, the
	caller's ``context_fields`` values as ``enrichment_context``; with the
	defaults the bundle is exactly the ``dedup`` one.
	"""
	context = _build_dedup_context(candidate, existing_issues, search_result, commits)
	if enrich_mode:
		flag, _ = _enrich_flag(candidate)
		context["enrich"] = flag
		if flag:
			forwarded: dict[str, str] = {}
			for name in context_fields or ():
				if name not in candidate or candidate[name] is None:
					continue
				value = candidate[name]
				forwarded[name] = untrusted(value if isinstance(value, str) else json.dumps(value), ENRICHMENT_VALUE_MAX_BYTES)
			context["enrichment_context"] = forwarded
	return context


def _build_dedup_context(candidate: dict[str, Any], existing_issues: Any, search_result: Any, commits: Any) -> dict[str, Any]:
	issues = []
	for item in (existing_issues if isinstance(existing_issues, list) else [])[:EXISTING_ISSUES_MAX]:
		if not isinstance(item, dict):
			continue
		number = item.get("number")
		issues.append({
			"number": number if isinstance(number, int) and not isinstance(number, bool) else 0,
			"state": neutralise(item.get("state"), 16),
			"title": untrusted(item.get("title"), TITLE_MAX_BYTES),
		})
	return {
		"key": candidate.get("key", ""),
		"repo": candidate.get("repo", ""),
		"failing_sha": candidate.get("failing_sha", ""),
		"failing_run_url": untrusted(candidate.get("failing_run_url"), 512),
		"title": untrusted(candidate.get("title"), TITLE_MAX_BYTES),
		"body": untrusted(candidate.get("body"), BODY_MAX_BYTES),
		"existing_issues": issues,
		"open_search_hits": _summarise_search(search_result),
		"default_branch_commits": _summarise_commits(commits),
	}


_SUMMARY_KEYS = ("number", "state", "title", "body", "merged", "merge_commit_sha", "merged_at", "closed_at",
	"created_at", "sha", "status", "ahead_by", "behind_by", "total_count", "draft")


def summarise_read(data: Any, depth: int = 0) -> Any:
	"""A model-requested read reduced to the fields that matter, every string neutralised."""
	if depth > 3:
		return None
	if isinstance(data, list):
		return [summarise_read(item, depth + 1) for item in data[:30]]
	if isinstance(data, dict):
		out: dict[str, Any] = {}
		for key in _SUMMARY_KEYS:
			if key in data:
				value = data[key]
				out[key] = neutralise(value, 4000 if key == "body" else 512) if isinstance(value, str) else value if isinstance(value, (int, float, bool)) or value is None else None
		if isinstance(data.get("pull_request"), dict):
			out["is_pull_request"] = True
		if isinstance(data.get("labels"), list):
			out["labels"] = [neutralise(label.get("name"), 64) for label in data["labels"][:20] if isinstance(label, dict)]
		if isinstance(data.get("base"), dict):
			out["base_ref"] = neutralise(data["base"].get("ref"), 100)
		commit = data.get("commit")
		if isinstance(commit, dict) and isinstance(commit.get("message"), str):
			out["message"] = neutralise(commit["message"], 2000)
		if isinstance(data.get("files"), list):
			out["files"] = [neutralise(item.get("filename"), 256) for item in data["files"][:50] if isinstance(item, dict)]
		if isinstance(data.get("items"), list):
			out["items"] = summarise_read(data["items"], depth + 1)
		if isinstance(data.get("commits"), list):
			out["commits"] = _summarise_commits(data["commits"])
		return out
	if isinstance(data, str):
		return neutralise(data, 512)
	return data


# --- model reply -------------------------------------------------------------


def _extract_object(text: Any) -> dict[str, Any] | None:
	if not isinstance(text, str) or len(text.encode("utf-8")) > REPLY_MAX_BYTES:
		return None
	body = text.strip()
	fence = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", body, flags=re.DOTALL)
	if fence:
		body = fence.group(1)
	try:
		value = json.loads(body)
	except ValueError:
		start, end = body.find("{"), body.rfind("}")
		if start < 0 or end <= start:
			return None
		try:
			value = json.loads(body[start:end + 1])
		except ValueError:
			return None
	return value if isinstance(value, dict) else None


def _is_int(value: Any) -> bool:
	return isinstance(value, int) and not isinstance(value, bool)


def validate_target(target: Any, verdict: str) -> str | None:
	"""``None`` when the target is valid for the verdict, else a reason code."""
	if target is None:
		return None if verdict == "new" else "target_missing"
	if not isinstance(target, dict) or set(target) != TARGET_KEYS:
		return "target_keys"
	kind, repo, number, sha = target["kind"], target["repo"], target["number"], target["sha"]
	if kind not in TARGET_KINDS:
		return "target_kind"
	if not isinstance(repo, str) or not (REPO_RE.match(repo) or (verdict == "new" and repo == "")):
		return "target_repo"
	if not _is_int(number) or number < 0 or number > 10**9:
		return "target_number"
	if not isinstance(sha, str) or not (sha == "" or SHA_RE.match(sha)):
		return "target_sha"
	if verdict != "new":
		if kind in ("issue", "pull") and number < 1:
			return "target_number"
		if kind == "commit" and not sha:
			return "target_sha"
	return None


def validate_verdicts(verdicts: Any, mode: str = "dedup", expected_keys: list[str] | None = None) -> tuple[bool, str]:
	"""The final-reply schema check shared by ``check`` and ``validate``."""
	if mode not in MODES:
		return False, "mode"
	if not isinstance(verdicts, list) or not verdicts:
		return False, "verdicts_type"
	seen: list[str] = []
	for item in verdicts:
		if not isinstance(item, dict) or set(item) != VERDICT_KEYS:
			return False, "verdict_keys"
		key = item["key"]
		if not isinstance(key, str) or not KEY_RE.match(key):
			return False, "key"
		if key in seen:
			return False, "duplicate_key"
		seen.append(key)
		if item["verdict"] not in VERDICTS:
			return False, "verdict"
		if item["confidence"] not in CONFIDENCES:
			return False, "confidence"
		if not isinstance(item["reason"], str) or len(item["reason"]) > REASON_MAX:
			return False, "reason"
		if mode == "dedup" and item["enrichment"] is not None:
			return False, "enrichment"
		problem = validate_target(item["target"], item["verdict"])
		if problem:
			return False, problem
	if expected_keys is not None and sorted(seen) != sorted(expected_keys):
		return False, "keys_mismatch"
	return True, "ok"


def _parse_github_requests(value: Any, mode: str, expected_keys: list[str] | None) -> tuple[str, Any]:
	if not isinstance(value, list) or not 1 <= len(value) <= MAX_REQUESTS_PER_ROUND:
		return "invalid", "github_requests_count"
	paths: list[str] = []
	for entry in value:
		if isinstance(entry, dict) and set(entry) == {"path"}:
			entry = entry["path"]
		if not isinstance(entry, str) or not entry or len(entry) > REQUEST_PATH_MAX:
			return "invalid", "github_requests_entry"
		paths.append(entry)
	return "github_requests", paths


def _parse_verdicts(value: Any, mode: str, expected_keys: list[str] | None) -> tuple[str, Any]:
	ok, reason = validate_verdicts(value, mode, expected_keys)
	return ("verdicts", value) if ok else ("invalid", reason)


# One handler per reply kind; a later plan adds `bridge_requests` here.
REPLY_HANDLERS: dict[str, Callable[[Any, str, list[str] | None], tuple[str, Any]]] = {
	"github_requests": _parse_github_requests,
	"verdicts": _parse_verdicts,
}


def parse_reply(text: Any, mode: str = "dedup", expected_keys: list[str] | None = None) -> tuple[str, Any]:
	"""``(kind, payload)``: ``github_requests`` + paths, ``verdicts`` + list, or ``invalid`` + reason."""
	obj = _extract_object(text)
	if obj is None:
		return "invalid", "not_json_object"
	if len(obj) != 1:
		return "invalid", "top_level_keys"
	kind = next(iter(obj))
	handler = REPLY_HANDLERS.get(kind)
	if handler is None:
		return "invalid", "unknown_kind"
	return handler(obj[kind], mode, expected_keys)


# --- enrichment (mode dedup_and_enrich) ---------------------------------------

_ENRICHMENT_SCHEMA_KEYS = frozenset(("context_fields", "fields"))
_ENRICHMENT_SPEC_KEYS = frozenset(("type", "max_length", "required"))
_ENRICHMENT_STRING_TYPES = ("string", "string_array")


def load_enrichment_schema(text: Any) -> tuple[dict[str, Any] | None, str]:
	"""The caller's enrichment contract, normalised; ``(None, reason)`` when unusable. Never raises.

	``reason`` is ``schema_missing`` (empty) or ``schema_invalid``. Every field
	name and type comes from the caller; this only checks the shape.
	"""
	if not isinstance(text, str) or not text.strip():
		return None, "schema_missing"
	invalid: tuple[None, str] = (None, "schema_invalid")
	if len(text.encode("utf-8", errors="replace")) > ENRICHMENT_SCHEMA_MAX_BYTES:
		return invalid
	try:
		raw = json.loads(text)
	except (ValueError, RecursionError):
		return invalid
	if not isinstance(raw, dict) or not set(raw) <= _ENRICHMENT_SCHEMA_KEYS:
		return invalid
	fields = raw.get("fields")
	if not isinstance(fields, dict) or not fields or len(fields) > ENRICHMENT_MAX_FIELDS:
		return invalid
	normalised: dict[str, dict[str, Any]] = {}
	for name, spec in fields.items():
		if not isinstance(name, str) or not ENRICHMENT_FIELD_RE.fullmatch(name):
			return invalid
		if not isinstance(spec, dict) or not set(spec) <= _ENRICHMENT_SPEC_KEYS:
			return invalid
		kind = spec.get("type")
		if kind not in ENRICHMENT_TYPES:
			return invalid
		entry: dict[str, Any] = {"type": kind}
		if kind in _ENRICHMENT_STRING_TYPES:
			length = spec.get("max_length", ENRICHMENT_STRING_MAX)
			if not _is_int(length) or not 1 <= length <= ENRICHMENT_STRING_MAX:
				return invalid
			entry["max_length"] = length
		elif "max_length" in spec:
			return invalid
		required = spec.get("required", False)
		if not isinstance(required, bool):
			return invalid
		entry["required"] = required
		normalised[name] = entry
	context_fields = raw.get("context_fields", [])
	if (not isinstance(context_fields, list) or len(context_fields) > ENRICHMENT_MAX_CONTEXT_FIELDS
			or not all(isinstance(name, str) and ENRICHMENT_FIELD_RE.fullmatch(name) for name in context_fields)
			or len(set(context_fields)) != len(context_fields)):
		return invalid
	return {"fields": normalised, "context_fields": list(context_fields)}, "ok"


def _enrich_flag(candidate: dict[str, Any]) -> tuple[bool, bool]:
	"""``(effective flag, flag valid)``: absent is true (the caller chose the mode); a non-boolean is false."""
	value = candidate.get("enrich", True)
	if isinstance(value, bool):
		return value, True
	return False, False


def _defuse_enrichment_text(text: str, max_length: int) -> str:
	# The same neutralisation and @-mention defusal `_result` applies to `reason`.
	return neutralise(text, ENRICHMENT_VALUE_MAX_BYTES).replace("@", "@\u200b")[:max_length]


def validate_enrichment(value: Any, schema: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
	"""``(sanitised enrichment, "ok")`` when ``value`` matches the schema, else ``(None, reason)``."""
	if not isinstance(value, dict):
		return None, "not_object"
	fields = schema["fields"]
	if any(name not in fields for name in value):
		return None, "unknown_field"
	if any(spec["required"] and name not in value for name, spec in fields.items()):
		return None, "missing_required"
	out: dict[str, Any] = {}
	for name, item in value.items():
		spec = fields[name]
		kind = spec["type"]
		if kind == "string":
			if not isinstance(item, str):
				return None, "wrong_type"
			if len(item) > spec["max_length"]:
				return None, "too_long"
			out[name] = _defuse_enrichment_text(item, spec["max_length"])
		elif kind == "string_array":
			if not isinstance(item, list) or not all(isinstance(entry, str) for entry in item):
				return None, "wrong_type"
			if any(len(entry) > spec["max_length"] for entry in item):
				return None, "too_long"
			out[name] = [_defuse_enrichment_text(entry, spec["max_length"]) for entry in item]
		elif kind == "integer":
			if not _is_int(item):
				return None, "wrong_type"
			out[name] = item
		elif kind == "number":
			if not (_is_int(item) or isinstance(item, float)) or (isinstance(item, float) and not math.isfinite(item)):
				return None, "wrong_type"
			out[name] = item
		elif kind == "boolean":
			if not isinstance(item, bool):
				return None, "wrong_type"
			out[name] = item
		else:
			return None, "wrong_type"
	try:
		size = len(json.dumps(out, ensure_ascii=False).encode("utf-8"))
	except (ValueError, OverflowError):
		return None, "too_large"
	if size > ENRICHMENT_VALUE_MAX_BYTES:
		return None, "too_large"
	return out, "ok"


def apply_enrichment(verdicts: list[dict[str, Any]] | None, candidates: list[dict[str, Any]], schema: dict[str, Any] | None) -> dict[str, dict[str, Any] | None]:
	"""``{key: enrichment or None}`` for an accepted reply; never rejects the reply (fail open).

	Kept only on a ``new`` verdict of a candidate whose ``enrich`` flag is
	absent or true, and only when it matches the schema. Logs one
	``op=enrichment key= outcome=ok|dropped reason=`` line per decided key; a
	disabled schema (``None``) is covered by the batch-level ``disabled`` line.
	"""
	result: dict[str, dict[str, Any] | None] = {}
	by_key = {candidate["key"]: candidate for candidate in candidates}
	for item in verdicts or []:
		key = item["key"]
		result[key] = None
		if schema is None:
			continue
		value = item.get("enrichment")
		flag, flag_ok = _enrich_flag(by_key.get(key, {}))
		if value is not None and item.get("verdict") != "new":
			log_line(op="enrichment", key=key, outcome="dropped", reason="not_new")
		elif not flag_ok:
			if value is not None:
				log_line(op="enrichment", key=key, outcome="dropped", reason="enrich_invalid")
		elif not flag:
			if value is not None:
				log_line(op="enrichment", key=key, outcome="dropped", reason="enrich_false")
		elif item.get("verdict") != "new":
			continue
		elif value is None:
			log_line(op="enrichment", key=key, outcome="dropped", reason="absent")
		else:
			kept, reason = validate_enrichment(value, schema)
			result[key] = kept
			log_line(op="enrichment", key=key, outcome="ok" if kept is not None else "dropped", reason=reason)
	return result


# --- decision ----------------------------------------------------------------


def target_url(target: dict[str, Any] | None) -> str:
	if not isinstance(target, dict) or not REPO_RE.match(str(target.get("repo", ""))):
		return ""
	repo = target["repo"]
	if target.get("kind") == "issue" and _is_int(target.get("number")) and target["number"] > 0:
		return f"https://github.com/{repo}/issues/{target['number']}"
	if target.get("kind") == "pull" and _is_int(target.get("number")) and target["number"] > 0:
		return f"https://github.com/{repo}/pull/{target['number']}"
	if target.get("kind") == "commit" and isinstance(target.get("sha"), str) and SHA_RE.match(target["sha"]):
		return f"https://github.com/{repo}/commit/{target['sha']}"
	return ""


def decide(
	verdict: dict[str, Any] | None,
	reverify: dict[str, Any] | None,
	compare_status: str | None,
	unavailable: bool,
	first_held_at: Any,
	now: float,
	max_hours: float,
) -> dict[str, str]:
	"""The decision table of docs/plans/issue-dedup-gate-plan.md (Approach, step 6).

	``reverify`` is ``{"ok": bool, "url": str}`` from the re-read of the cited
	object (``None`` when it was not made or failed); ``compare_status`` is the
	``status`` of ``compare/<fix>...<failing>``. Returns ``decision``,
	``target_url``, ``note`` and ``outcome``.
	"""
	if unavailable:
		if first_held_at in (None, "") or held_age(first_held_at, now, max_hours) == "active":
			return {"decision": "hold", "target_url": "", "note": "", "outcome": "unavailable"}
		held = parse_iso(first_held_at)
		if held is not None and held <= now + FUTURE_SKEW_SECONDS:
			note = f"- **Duplicate gate:** unavailable for {int(max(now - held, 0) // 3600)}h; opened unchecked."
		else:
			# An unreadable or future hold start: do not claim a full-length hold.
			note = "- **Duplicate gate:** unavailable (hold start unknown); opened unchecked."
		return {"decision": "create_hold_expired", "target_url": "", "note": note, "outcome": "hold_expired"}
	if verdict is None:
		return {"decision": "create", "target_url": "", "note": "", "outcome": "invalid"}
	if verdict.get("confidence") != "high" or verdict.get("verdict") == "new":
		return {"decision": "create", "target_url": "", "note": "", "outcome": "ok"}
	verified = isinstance(reverify, dict) and reverify.get("ok") is True
	url = str(reverify.get("url", "")) if verified else ""
	if verdict.get("verdict") == "duplicate":
		if verified and (verdict.get("target") or {}).get("kind") in ("issue", "pull") and url:
			return {"decision": "comment_existing", "target_url": url, "note": "", "outcome": "ok"}
		return {"decision": "create", "target_url": "", "note": "", "outcome": "reverify_failed"}
	if verdict.get("verdict") == "already_fixed" and verified and url:
		if compare_status in ("ahead", "identical"):
			note = f"- **Previous fix did not hold:** {url}"
			return {"decision": "create_with_previous_fix", "target_url": url, "note": note, "outcome": "ok"}
		if compare_status in ("behind", "diverged"):
			return {"decision": "skip_pending_deploy", "target_url": url, "note": "", "outcome": "ok"}
	return {"decision": "create", "target_url": "", "note": "", "outcome": "reverify_failed"}


# --- re-verification ---------------------------------------------------------


def reverify_target(reader: GitHubReader, candidate: dict[str, Any], verdict: dict[str, Any], repo_state: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
	"""Re-read the cited object; return ``(reverify, compare_status)``.

	duplicate: the issue or PR is open. already_fixed: a PR merged into the
	default branch (its merge commit is the fix), or a commit on the default
	branch (a hit in the commit list, otherwise one compare against the
	branch); then one compare ``<fix>...<failing>``.
	"""
	target = verdict.get("target")
	if not isinstance(target, dict) or verdict.get("confidence") != "high" or verdict.get("verdict") == "new":
		return None, None
	repo = target.get("repo", "")
	if not isinstance(repo, str) or repo.lower() != str(candidate.get("repo", "")).lower():
		return None, None
	kind = target.get("kind")
	url = target_url(target)
	if verdict["verdict"] == "duplicate":
		if kind not in ("issue", "pull"):
			return None, None
		# The caller's own item (check_triage: the failing PR) is never its duplicate.
		if target["number"] in (candidate.get("exclude_numbers") or []):
			return None, None
		path = f"repos/{repo}/{'issues' if kind == 'issue' else 'pulls'}/{target['number']}"
		data = reader.get(path)
		if isinstance(data, dict) and data.get("state") == "open" and data.get("number") == target["number"]:
			return {"ok": True, "url": url}, None
		return None, None
	default_branch = repo_state.get("default_branch") or ""
	fix_sha = ""
	if kind == "pull":
		data = reader.get(f"repos/{repo}/pulls/{target['number']}")
		if not isinstance(data, dict) or data.get("merged") is not True:
			return None, None
		base = data.get("base") if isinstance(data.get("base"), dict) else {}
		merge_sha = data.get("merge_commit_sha")
		if not default_branch or base.get("ref") != default_branch or not isinstance(merge_sha, str) or not FULL_SHA_RE.match(merge_sha):
			return None, None
		fix_sha = merge_sha
	elif kind == "commit":
		sha = target["sha"]
		listed = [entry.get("sha", "") for entry in (repo_state.get("commits") or []) if isinstance(entry, dict)]
		# Only a full 40-hex SHA may be taken from the commit list: the list holds
		# at most COMMITS_PER_PAGE commits, so a short SHA unique there can still
		# name another default-branch commit. A short SHA always goes through the
		# compare against the default branch below, which GitHub refuses for an
		# ambiguous prefix, so re-verification fails closed (decision `create`).
		matches = {value for value in listed if isinstance(value, str) and value == sha} if FULL_SHA_RE.match(sha) else set()
		if len(matches) > 1:
			return None, None
		full = next(iter(matches), "")
		if full:
			fix_sha = full
		else:
			if not default_branch or not BRANCH_RE.match(default_branch) or ".." in default_branch:
				return None, None
			data = reader.get(f"repos/{repo}/compare/{sha}...{default_branch}", internal=True)
			if not isinstance(data, dict) or data.get("status") not in ("ahead", "identical"):
				return None, None
			fix_sha = sha
	else:
		return None, None
	data = reader.get(f"repos/{repo}/compare/{fix_sha}...{candidate['failing_sha']}")
	status = data.get("status") if isinstance(data, dict) else None
	return {"ok": True, "url": url}, status if isinstance(status, str) else None


# --- engine ------------------------------------------------------------------

_ENGINE_ENV_STRIP = ("GH_TOKEN", "GITHUB_TOKEN", "GH_PAT", "ACTIONS_ID_TOKEN_REQUEST_TOKEN", "ACTIONS_ID_TOKEN_REQUEST_URL", "AI_ENGINE_INCLUDE_PATHS")


def run_engine(prompt_file: Path, out_file: Path, workdir: Path, private_dir: Path, budget: int) -> tuple[bool, str]:
	"""One ``claude_run ISSUE_DEDUP_GATE`` call. Any failure is ``unavailable`` (G6).

	Fallback policy ``capacity`` with the capacity wait off, read-only, no
	token in the environment, fallback records and engine output kept in the
	private directory (never echoed), and no codex attempt.
	"""
	support = os.environ.get("CLAUDE_ENGINE_SUPPORT_DIR", "")
	if not support:
		return False, "engine_support_missing"
	engine_sh = Path(support) / "scripts" / "ai_engine.sh"
	if engine_sh.is_symlink() or not engine_sh.is_file() or Path(support).is_symlink():
		return False, "engine_support_missing"
	if budget < ENGINE_MIN_SECONDS:
		return False, "budget_exhausted"
	env = {key: value for key, value in os.environ.items() if key not in _ENGINE_ENV_STRIP}
	env.update({
		"AI_ENGINE_FALLBACK_POLICY": "capacity",
		"CLAUDE_POOL_CAPACITY_WAIT_ENABLED": "false",
		"AI_ENGINE_READ_ONLY": "true",
		# No provider WebSearch: candidate text is untrusted (claude_engine.py config).
		"AI_ENGINE_WEB_SEARCH_DISABLED": "true",
		"AI_ENGINE_FALLBACK_RECORDS_FILE": str(private_dir / "fallback-records.tsv"),
	})
	try:
		out_file.unlink()
	except FileNotFoundError:
		pass
	command = [
		"timeout", "-k", "30", str(int(budget)),
		"bash", "-c", 'source "$0" || exit 2; claude_run "$@"', str(engine_sh),
		ROLE, str(prompt_file), str(out_file), str(workdir),
	]
	try:
		with open(private_dir / "engine.log", "ab") as log_handle:
			proc = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=log_handle, stderr=log_handle, env=env, timeout=budget + 60, check=False)
		code = proc.returncode
	except subprocess.TimeoutExpired:
		code = 124
	except OSError:
		return False, "engine_exec_failed"
	if code != 0:
		return False, f"exit_{code}"
	try:
		if out_file.is_symlink() or not out_file.is_file() or out_file.stat().st_size == 0:
			return False, "no_output"
	except OSError:
		return False, "no_output"
	return True, "ok"


# --- check -------------------------------------------------------------------


class InputError(ValueError):
	"""The candidates input is unusable (exit 2)."""


def load_candidates(path: Path, target_repository: str = "") -> list[dict[str, Any]]:
	try:
		text = path.read_text(encoding="utf-8")
		raw = json.loads(text)
	except (OSError, ValueError) as exc:
		raise InputError("candidates unreadable") from exc
	if isinstance(raw, dict) and set(raw) == {"candidates"}:
		raw = raw["candidates"]
	if not isinstance(raw, list):
		raise InputError("candidates must be a list")
	if len(raw) > MAX_CANDIDATES:
		raise InputError("too many candidates")
	# The bytes as received (the workflow writes CANDIDATES_JSON verbatim), not
	# a re-serialised form that hides whitespace or inflates non-ASCII text.
	if len(text.encode("utf-8")) > MAX_BATCH_BYTES:
		raise InputError("batch too large")
	keys: set[str] = set()
	for candidate in raw:
		if not isinstance(candidate, dict):
			raise InputError("candidate must be an object")
		if len(json.dumps(candidate, ensure_ascii=False).encode("utf-8")) > MAX_CANDIDATE_BYTES:
			raise InputError("candidate too large")
		key = candidate.get("key")
		if not isinstance(key, str) or not KEY_RE.match(key) or key in keys:
			raise InputError("candidate key missing, invalid or duplicated")
		keys.add(key)
		repo = candidate.get("repo")
		if not isinstance(repo, str) or not REPO_RE.match(repo):
			raise InputError("candidate repo invalid")
		if target_repository and repo.lower() != target_repository.lower():
			raise InputError("candidate repo differs from the target repository")
		sha = candidate.get("failing_sha")
		if not isinstance(sha, str) or not SHA_RE.match(sha):
			raise InputError("candidate failing_sha invalid")
		for field in ("title", "body", "failing_run_url"):
			if not isinstance(candidate.get(field, ""), str):
				raise InputError(f"candidate {field} must be a string")
		branch = candidate.get("default_branch")
		if branch is not None and (not isinstance(branch, str) or not BRANCH_RE.match(branch) or ".." in branch):
			raise InputError("candidate default_branch invalid")
		committed = candidate.get("failing_committed_at")
		if committed is not None and parse_iso(committed) is None:
			raise InputError("candidate failing_committed_at invalid")
		existing = candidate.get("existing_issues")
		if existing is not None and not isinstance(existing, list):
			raise InputError("candidate existing_issues must be a list")
		excluded = candidate.get("exclude_numbers")
		if excluded is not None and (not isinstance(excluded, list) or len(excluded) > 100 or not all(_is_int(n) and n > 0 for n in excluded)):
			raise InputError("candidate exclude_numbers must be a list of positive integers")
	return raw


def gather_repo_state(reader: GitHubReader, repo: str, candidates: list[dict[str, Any]]) -> dict[str, Any]:
	"""Shared reads for one target repo: default branch, one search, one commit list."""
	state: dict[str, Any] = {"default_branch": "", "search": None, "commits": None}
	branch = next((c["default_branch"] for c in candidates if isinstance(c.get("default_branch"), str)), "")
	if not branch:
		data = reader.get(f"repos/{repo}", internal=True)
		value = data.get("default_branch") if isinstance(data, dict) else None
		if isinstance(value, str) and BRANCH_RE.match(value) and ".." not in value:
			branch = value
	state["default_branch"] = branch
	state["search"] = reader.get(search_path(repo, [str(c.get("title", "")) for c in candidates]))
	dates: list[float] = []
	fetched: dict[str, float | None] = {}
	for candidate in candidates:
		seconds = parse_iso(candidate.get("failing_committed_at"))
		if seconds is None:
			sha = candidate["failing_sha"]
			if sha not in fetched:
				data = reader.get(f"repos/{repo}/commits/{sha}")
				commit = data.get("commit") if isinstance(data, dict) and isinstance(data.get("commit"), dict) else {}
				committer = commit.get("committer") if isinstance(commit.get("committer"), dict) else {}
				fetched[sha] = _github_time(committer.get("date"))
			seconds = fetched[sha]
		if seconds is not None:
			dates.append(seconds)
	if branch and dates:
		state["commits"] = reader.get(
			f"repos/{repo}/commits?sha={branch}&since={iso_from_epoch(min(dates))}&per_page={COMMITS_PER_PAGE}",
			internal=True,
		)
	return state


_ENRICHMENT_UNSET: Any = object()


def _result(candidate: dict[str, Any], decision: dict[str, str], verdict: dict[str, Any] | None, reason: str, enrichment: Any = _ENRICHMENT_UNSET) -> dict[str, Any]:
	"""One output object; ``enrichment`` is added only when passed (mode ``dedup_and_enrich``)."""
	out = {
		"key": candidate["key"],
		"decision": decision["decision"],
		"target_url": decision["target_url"],
		"note": decision["note"],
		"verdict": verdict.get("verdict", "") if verdict else "",
		"confidence": verdict.get("confidence", "") if verdict else "",
		# A zero-width space after `@` keeps a model-written @login from mentioning anyone once posted.
		"reason": neutralise(reason, REASON_MAX * 4).replace("@", "@\u200b")[:REASON_MAX],
	}
	if enrichment is not _ENRICHMENT_UNSET:
		out["enrichment"] = enrichment
	return out


def _load_prompt_template() -> str | None:
	path = REPO_ROOT / PROMPT_RELATIVE
	try:
		if path.is_symlink():
			return None
		return path.read_text(encoding="utf-8")
	except OSError:
		return None


def run_check(
	creator: str,
	candidates: list[dict[str, Any]],
	context_dir: Path,
	mode: str = "dedup",
	fixture: dict[str, Any] | None = None,
	env: dict[str, str] | None = None,
	now: float | None = None,
	enrichment_schema_text: str | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
	"""Run the gate on a validated batch; return the output list and batch stats.

	``enrichment_schema_text`` is read only in ``dedup_and_enrich``.
	"""
	now = time.time() if now is None else now
	stats: dict[str, Any] = {"api_calls": 0, "outcome": "ok", "reason": "ok", "rounds": 0}
	hold_hours = max_hold_hours(env)
	results: list[dict[str, Any]] = []
	enrich_mode = mode == ENRICH_MODE
	# Only the enrich mode adds the `enrichment` key to the output objects.
	no_enrichment: dict[str, Any] = {"enrichment": None} if enrich_mode else {}
	if not candidates:
		return results, stats
	if not gate_enabled(creator, env):
		disabled = {"decision": "create", "target_url": "", "note": "", "outcome": "disabled"}
		for candidate in candidates:
			results.append(_result(candidate, disabled, None, "disabled", **no_enrichment) | {"_outcome": "disabled"})
		stats.update(outcome="disabled", reason="disabled")
		return results, stats

	template = _load_prompt_template()
	enrichment_schema: dict[str, Any] | None = None
	if enrich_mode:
		# An unusable schema, or a support template without the enrichment
		# section, never fails the job: the gate runs the dedup judgment and
		# every enrichment is null.
		enrichment_schema, enrichment_reason = load_enrichment_schema(enrichment_schema_text)
		if enrichment_schema is not None and template is not None and ENRICHMENT_SECTION_MARKER not in template:
			enrichment_schema, enrichment_reason = None, "prompt_section_missing"
		if enrichment_schema is None:
			log_line(op="enrichment", outcome="disabled", reason=enrichment_reason)
	if template is not None and enrichment_schema is None:
		template = template.split(ENRICHMENT_SECTION_MARKER, 1)[0]
	context_kwargs: dict[str, Any] = {}
	if enrichment_schema is not None:
		context_kwargs = {"enrich_mode": True, "context_fields": enrichment_schema["context_fields"]}

	deadline = time.monotonic() + timeout_seconds(env)
	repos = sorted({c["repo"].lower(): c["repo"] for c in candidates}.values())
	reader = GitHubReader(fixture=fixture, deadline=deadline, allowed_repos={repo.lower() for repo in repos})
	repo_states: dict[str, dict[str, Any]] = {}
	for repo in repos:
		repo_states[repo.lower()] = gather_repo_state(reader, repo, [c for c in candidates if c["repo"].lower() == repo.lower()])

	bundle = {
		"mode": mode,
		"candidates": [
			build_context(c, c.get("existing_issues"), repo_states[c["repo"].lower()]["search"], repo_states[c["repo"].lower()]["commits"], **context_kwargs)
			for c in candidates
		],
	}
	if enrichment_schema is not None:
		# The normalised schema, re-serialised: no free text of the caller's reaches the prompt.
		bundle["enrichment_fields"] = enrichment_schema["fields"]
	context_dir.mkdir(parents=True, exist_ok=True)
	model_dir = context_dir / "model"
	private_dir = context_dir / "private"
	for directory in (model_dir, private_dir):
		if directory.is_symlink():
			raise InputError("context directory contains a symlink")
		directory.mkdir(mode=0o700, exist_ok=True)
	(model_dir / "context.json").write_text(json.dumps(bundle, indent=1) + "\n", encoding="utf-8")

	keys = [c["key"] for c in candidates]
	verdicts: list[dict[str, Any]] | None = None
	unavailable = False
	invalid_reason = ""
	if template is None:
		unavailable, stats["reason"] = True, "prompt_missing"
	else:
		prompt = (
			template.rstrip("\n")
			+ "\n\n=== GATE CONTEXT (mode=" + mode + "; also in context.json in the working directory) ===\n"
			+ json.dumps(bundle, indent=1)
			+ "\n"
		)
		max_rounds = max_read_rounds(env)
		schema_retried = False
		# The rejection reason that triggered the schema retry, set only while the
		# retry call is pending: when that call fails, the reason is restored so
		# the batch still fails open to create. Cleared once the retry reply is
		# accepted, so a later engine failure holds as usual (G6).
		schema_retry_reason = ""
		prompt_file = private_dir / "prompt.txt"
		out_file = private_dir / "reply.txt"
		for round_no in range(max_rounds + 1):
			prompt_file.write_text(prompt, encoding="utf-8")
			stats["rounds"] = round_no + 1
			ok, reason = run_engine(prompt_file, out_file, model_dir, private_dir, int(deadline - time.monotonic()))
			if not ok:
				if schema_retry_reason:
					# The schema retry call itself failed: keep the fail-open create
					# of the first invalid reply (the outcome before the retry
					# existed) instead of holding, and log the engine's own reason
					# so an outage is not read as a second malformed reply.
					log_line(op="schema_retry_engine_failed", creator=creator, round=round_no + 1, reason=reason)
					invalid_reason = schema_retry_reason
					break
				unavailable, stats["reason"] = True, reason
				break
			reply = out_file.read_text(encoding="utf-8", errors="replace")
			kind, payload = parse_reply(reply, mode, keys)
			if kind != "invalid":
				# The retry reply was accepted: later engine failures are not the
				# retry's and take the documented unavailable/hold path.
				schema_retry_reason = ""
			if kind == "verdicts":
				verdicts = payload
				(context_dir / "final-reply.json").write_text(json.dumps({"verdicts": payload}) + "\n", encoding="utf-8")
				break
			if kind == "github_requests":
				if round_no >= max_rounds:
					invalid_reason = "rounds_exhausted"
					break
				answers = []
				for path in payload:
					if not reader.allowed(path):
						answers.append({"path": neutralise(path, REQUEST_PATH_MAX), "error": "not_allowed"})
						continue
					data = reader.get(path)
					if data is None:
						answers.append({"path": path, "error": "read_failed"})
					else:
						answers.append({"path": path, "data": summarise_read(data)})
				prompt += (
					f"\n=== YOUR READ REQUESTS, ROUND {round_no + 1} ===\n"
					+ untrusted(json.dumps(payload), 4096)
					+ f"\n=== READ RESULTS, ROUND {round_no + 1} (rounds left: {max_rounds - round_no - 1}) ===\n"
					+ "<untrusted_external_data>"
					+ _cap_bytes(neutralise(json.dumps(answers, indent=1), READ_RESULT_MAX_BYTES * MAX_REQUESTS_PER_ROUND), READ_RESULT_MAX_BYTES * MAX_REQUESTS_PER_ROUND)
					+ "</untrusted_external_data>\n"
				)
				continue
			invalid_reason = str(payload)
			# Diagnostics (issue: heal intake filed #10922/#10923 although
			# #10910 covered the cause; both replies failed the schema check).
			# The reply is model output that may quote candidate or GitHub-read
			# text, so the job log gets only its size and a hash prefix; the
			# reply itself stays in the private directory.
			reply_bytes = reply.encode("utf-8", errors="replace")
			try:
				(private_dir / f"invalid-reply-{round_no + 1}.txt").write_bytes(reply_bytes)
			except OSError:
				pass
			log_line(op="invalid_reply", creator=creator, round=round_no + 1, reason=invalid_reason,
				reply_bytes=len(reply_bytes), reply_sha=hashlib.sha256(reply_bytes).hexdigest()[:12])
			# One schema retry per batch: a reply that only broke the format is
			# re-asked with the validation error, using a round the read budget
			# still has and only when the deadline leaves time for an engine call.
			# A second invalid reply keeps the fail-open create.
			if (not schema_retried and round_no < max_rounds
					and int(deadline - time.monotonic()) >= ENGINE_MIN_SECONDS):
				schema_retried = True
				schema_retry_reason = invalid_reason
				reads_left = max_rounds - round_no - 1
				if reads_left > 0:
					shape = ('Either {"github_requests": [...]} or {"verdicts": [...]} (read rounds left: '
						+ str(reads_left) + ")")
				else:
					# The retry is the last allowed call: a read request would end
					# as rounds_exhausted, so ask for verdicts only.
					shape = 'No GitHub read rounds remain, so reply with {"verdicts": [...]} only'
				prompt += (
					f"\n=== YOUR LAST REPLY WAS REJECTED (reason: {invalid_reason}) ===\n"
					+ "Reply again with exactly one JSON object and nothing else. " + shape
					+ ', where each verdict object has exactly the keys '
					+ '"key", "verdict", "confidence", "target", "reason", "enrichment", and each non-null target has exactly '
					+ '"kind", "repo", "number", "sha". Give one verdict for each candidate key: '
					+ json.dumps(keys) + ".\n"
				)
				invalid_reason = ""
				continue
			break

	by_key = {item["key"]: item for item in verdicts} if verdicts else {}
	enrichments = apply_enrichment(verdicts, candidates, enrichment_schema) if enrich_mode else {}
	for candidate in candidates:
		verdict = by_key.get(candidate["key"])
		reverify, compare_status = (None, None)
		if verdict is not None:
			reverify, compare_status = reverify_target(reader, candidate, verdict, repo_states[candidate["repo"].lower()])
		decision = decide(verdict, reverify, compare_status, unavailable, candidate.get("first_held_at"), now, hold_hours)
		if unavailable:
			reason = "gate_unavailable"
		elif verdict is None:
			reason = f"invalid_reply:{invalid_reason or 'no_verdict'}"
		else:
			reason = verdict["reason"]
		enrichment_arg = {"enrichment": enrichments.get(candidate["key"])} if enrich_mode else {}
		results.append(_result(candidate, decision, verdict, reason, **enrichment_arg) | {"_outcome": decision["outcome"]})

	stats["api_calls"] = reader.calls
	stats["paths"] = list(reader.paths)
	if unavailable:
		stats["outcome"] = "unavailable"
	elif verdicts is None:
		stats["outcome"] = "invalid"
		stats["reason"] = invalid_reason or "no_verdict"
	return results, stats


def cmd_check(args: argparse.Namespace) -> int:
	if args.creator not in CREATORS:
		print(f"{LOG_PREFIX} error=invalid_creator", file=sys.stderr)
		return 2
	if args.mode not in MODES:
		reserved = " (reserved)" if args.mode in RESERVED_MODES else ""
		print(f"{LOG_PREFIX} error=invalid_mode{reserved}", file=sys.stderr)
		return 2
	if args.target_repository and not REPO_RE.match(args.target_repository):
		print(f"{LOG_PREFIX} error=invalid_target_repository", file=sys.stderr)
		return 2
	fixture = None
	if args.api_fixture:
		try:
			fixture = json.loads(Path(args.api_fixture).read_text(encoding="utf-8"))
		except (OSError, ValueError):
			print(f"{LOG_PREFIX} error=api_fixture_unreadable", file=sys.stderr)
			return 2
		if not isinstance(fixture, dict):
			print(f"{LOG_PREFIX} error=api_fixture_unreadable", file=sys.stderr)
			return 2
	enrichment_schema_text = None
	if args.mode == ENRICH_MODE:
		# A missing or unreadable file is `schema_missing` (enrichment off), never exit 2.
		enrichment_schema_text = ""
		if args.enrichment_schema_file:
			schema_path = Path(args.enrichment_schema_file)
			try:
				if not schema_path.is_symlink():
					with open(schema_path, "rb") as schema_handle:
						enrichment_schema_text = schema_handle.read(ENRICHMENT_SCHEMA_MAX_BYTES + 1).decode("utf-8", errors="replace")
			except OSError:
				enrichment_schema_text = ""
	try:
		candidates = load_candidates(Path(args.candidates), args.target_repository or "")
		results, stats = run_check(args.creator, candidates, Path(args.context_dir), args.mode, fixture,
			enrichment_schema_text=enrichment_schema_text)
	except InputError as exc:
		print(f"{LOG_PREFIX} error=unusable_input reason={_log_value(str(exc))}", file=sys.stderr)
		return 2
	repo_of = {c["key"]: c["repo"] for c in candidates}
	for item in results:
		log_line(
			creator=args.creator,
			repo=repo_of.get(item["key"], ""),
			key=item["key"],
			verdict=item["verdict"],
			confidence=item["confidence"],
			target=item["target_url"],
			decision=item["decision"],
			outcome=item.pop("_outcome"),
		)
	log_line(op="batch", creator=args.creator, candidates=len(results), api_calls=stats["api_calls"], rounds=stats["rounds"], outcome=stats["outcome"], reason=stats["reason"])
	out = Path(args.out)
	out.parent.mkdir(parents=True, exist_ok=True)
	out.write_text(json.dumps(results, separators=(",", ":")) + "\n", encoding="utf-8")
	return 0


def cmd_validate(args: argparse.Namespace) -> int:
	if args.mode not in MODES:
		print("invalid: mode", file=sys.stderr)
		return 1
	try:
		text = Path(args.input).read_text(encoding="utf-8")
	except OSError:
		print("invalid: unreadable", file=sys.stderr)
		return 1
	keys = [key for key in args.keys.split(",") if key] if args.keys else None
	kind, payload = parse_reply(text, args.mode, keys)
	if kind != "verdicts":
		print(f"invalid: {payload if kind == 'invalid' else 'not_verdicts'}", file=sys.stderr)
		return 1
	return 0


def cmd_held_age(args: argparse.Namespace) -> int:
	hours = args.max_hours if args.max_hours is not None and args.max_hours > 0 else max_hold_hours()
	if parse_iso(args.first_held_at) is None:
		print("expired")
		return 2
	print(held_age(args.first_held_at, time.time(), hours))
	return 0


def build_parser() -> argparse.ArgumentParser:
	parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
	sub = parser.add_subparsers(dest="command", required=True)

	p = sub.add_parser("check")
	p.add_argument("--creator", required=True)
	p.add_argument("--candidates", required=True)
	p.add_argument("--context-dir", required=True)
	p.add_argument("--out", required=True)
	p.add_argument("--mode", default="dedup")
	p.add_argument("--target-repository", default="")
	p.add_argument("--api-fixture", default="")
	p.add_argument("--enrichment-schema-file", default="")
	p.set_defaults(func=cmd_check)

	p = sub.add_parser("validate")
	p.add_argument("--in", dest="input", required=True)
	p.add_argument("--mode", default="dedup")
	p.add_argument("--keys", default="")
	p.set_defaults(func=cmd_validate)

	p = sub.add_parser("held-age")
	p.add_argument("--first-held-at", required=True)
	p.add_argument("--max-hours", type=float, default=None)
	p.set_defaults(func=cmd_held_age)
	return parser


def main(argv: list[str] | None = None) -> int:
	args = build_parser().parse_args(argv)
	return args.func(args)


if __name__ == "__main__":
	sys.exit(main())
