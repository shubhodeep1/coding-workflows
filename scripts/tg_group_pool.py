#!/usr/bin/env python3
"""Telegram group pool analysis helpers for ``scripts/tg_group_pool.sh`` (issue #10889).

Stdlib only; run as ``python3 -I -B``. Refs shubhodeep1/tele-funtoken-msg-scoring#6092.
Every input that came from the agent DB bridge or the model is untrusted data:
it is parsed as JSON only, never executed, and enters the prompt only inside
UNTRUSTED blocks with every line prefixed ``UNTRUSTED_DATA:`` (the
``scripts/cs_verdict.py`` helpers, reused here).

Subcommands:

  * ``compose --cadence C --run-id R --round N --max-rounds M --results-dir D
    --row-limit L --out F`` — one round's prompt: the common template, the
    cadence template, a trusted run-context block and every bridge result so
    far as an UNTRUSTED block (oldest dropped first to fit the cap).
  * ``classify --reply F --requests-dir D`` — ``requests <n>`` when the reply
    is exactly ``{"bridge_requests":[...]}`` (written to ``D/req-<i>.json``),
    ``proposals`` when it is exactly ``{"proposals":[...]}``, else
    ``invalid reason=<token>``.
  * ``prepare-request --in F --out F --row-limit L`` — enforce the bridge
    target (``fun-tele-msg-scoring-mongo``) and an integer ``limit`` of at most
    ``L`` (set when missing). Prints ``ok``, or one reason token
    (``not_json``, ``target_not_allowed``, ``bad_limit``) and exits 1.
  * ``validate --cadence C --run-id R --reply F`` — the final proposals array:
    every item checked (``validate_item``), then against its kind's exact
    receiver shape (``shape_ok``, issue #12915), per-kind and total caps
    applied, ids assigned by the runner (``assign_ids``) and checked again
    (``check_output``). ``--no-bridge-evidence`` (no bridge read in the run
    returned exit code 0) drops the ``BRIDGE_EVIDENCE_KINDS``;
    ``--results-dir D`` applies the ``excluded_user_ids`` lists found in
    successful bridge results to the ``EXCLUSION_KINDS``: a
    ``user_profile_update`` whose ``data.telegram_user_id`` is excluded is
    dropped, excluded ids are removed from a ``data.candidates`` list
    (``prize_candidates``, ``ambassador_shortlist``) and a list left empty is
    dropped; an unreadable id drops the item (``_exclusion_filter``).
    ``--require-exclusion-list`` exits 3 (printing ``[]``) unless a successful
    request to ``tg_group_settings`` returned such a list with every entry a
    user id. Prints the
    compact ASCII array (possibly ``[]``) and ``kept=<n> dropped=<n>`` as the
    first stderr line, then one ``TG_GROUP_POOL_DROP kind=<kind>
    reason=<shape_mismatch|excluded_entry> count=<n> seen=<n>`` line per kind
    with a non-zero count (fixed tokens and integers only); exits 1 (printing
    ``[]``) when the reply is not a proposals object.
  * ``evidence --body F`` — exit 0 when one successful bridge response body
    counts as read data (see ``body_is_evidence``), else exit 1.
  * ``reply-shape --reply F`` — one line describing the reply's shape with
    fixed tokens and integers only, never reply text (issue #12084):
    ``bytes=<n> fences=<n> first_char=<class> has_brace=<0|1>
    leading_text=<0|1> trailing_text=<0|1>``.

The wire format matches the ft.games intake (``tg_proposals.py`` in
tele-funtoken-msg-scoring): items are exactly ``{"proposal_id","kind","data"}``;
``proposal_id`` matches ``^[A-Za-z0-9_-]{8,80}$`` and is unique; ``data`` is a
JSON object of at most 8192 bytes, with no key starting with ``$``, no floats,
ints within +-(2**53-1) and at most 16 levels of nesting. The one float
exception (issue #12915): ``user_profile_update`` ``genuine_score`` and
``components.organic_ratio`` / ``uniqueness`` / ``play_activity`` are finite
numbers from 0 to 1, because the receiver's ``_tg_genuine_unit`` accepts only
an int or float there.

Exit codes: 0 success; 1 the input fails the check; 2 invalid arguments;
3 (``validate --require-exclusion-list``) no exclusion list was read.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import math
import re
import sys
from pathlib import Path
from typing import Any, Callable

SCRIPT_DIR = Path(__file__).resolve().parent
# `python3 -I` implies -P (3.11+): the script's own directory is not on
# sys.path, so add it before importing the shared CS helpers.
if str(SCRIPT_DIR) not in sys.path:
	sys.path.insert(0, str(SCRIPT_DIR))

import cs_verdict  # noqa: E402
from cs_verdict import MAX_OBJECT_SCAN_ATTEMPTS, MAX_REQUESTS, MAX_UNTRUSTED_PROMPT_BYTES, compact, untrusted_block  # noqa: E402

CADENCES = ("hourly", "daily", "weekly")
RUN_ID_RE = re.compile(r"[A-Za-z0-9._:-]{1,128}")
PROPOSAL_ID_RE = re.compile(r"[A-Za-z0-9_-]{8,80}")
BRIDGE_TARGET = "fun-tele-msg-scoring-mongo"
MAX_ROW_LIMIT = 500
KINDS: tuple[str, ...] = (
	"promo_copy",
	"trivia_fact",
	"user_profile_update",
	"ambassador_shortlist",
	"prize_candidates",
	"moderation_audit",
	"activity_nudge",
)
# `promo_copy` stays in KINDS because KINDS mirrors the ft.games intake
# allowlist (TG_PROPOSAL_KINDS), but no cadence produces it (issue #11180):
# the banner-rotator routine owns the group cards and ft.games rejects the kind
# with `handler_unavailable` (Refs shubhodeep1/tele-funtoken-msg-scoring#6092).
CADENCE_KINDS: dict[str, tuple[str, ...]] = {
	"hourly": ("moderation_audit", "trivia_fact", "activity_nudge"),
	"daily": ("user_profile_update", "prize_candidates"),
	"weekly": ("ambassador_shortlist",),
}
# Keep the first N valid items of each kind, in the model's order.
KIND_CAPS: dict[str, int] = {
	"trivia_fact": 5,
	"activity_nudge": 1,
	"prize_candidates": 10,
	"ambassador_shortlist": 20,
	"moderation_audit": 20,
	"user_profile_update": 50,
}
MAX_PROPOSALS = 50
MAX_DATA_BYTES = 8192
MAX_DATA_DEPTH = 16
MAX_SAFE_INT = 2**53 - 1
MAX_REPLY_BYTES = 1048576
# Kinds that must be drawn from data the run read (issue #10889): without a
# successful bridge read they could only be invented, so they are dropped.
BRIDGE_EVIDENCE_KINDS = frozenset(
	("moderation_audit", "trivia_fact", "user_profile_update", "prize_candidates", "ambassador_shortlist")
)
EXCLUDED_USER_IDS_KEY = "excluded_user_ids"
# Only a list read from this collection satisfies --require-exclusion-list.
SETTINGS_COLLECTION = "tg_group_settings"
# Kinds that score or pick users (issue #10889: excluded users are skipped).
# Hourly kinds such as moderation_audit keep items about excluded users.
EXCLUSION_KINDS = frozenset(("user_profile_update", "prize_candidates", "ambassador_shortlist"))
# Same cap as TG_BRIDGE_RESULT_MAX_BYTES in scripts/tg_group_pool.sh.
BRIDGE_BODY_MAX_BYTES = 16384
USER_ID_TEXT_RE = re.compile(r"-?[0-9]{1,20}")

# --- receiver shapes (issue #12915) ---------------------------------------------
# The tele-funtoken-msg-scoring handlers (backend/tg_group_genuine.py,
# backend/tg_group_games.py _tg_games_validate_fact, backend/tg_group_moderation.py
# _tg_mod_validate_audit_data) check exact key sets; an item in any other shape
# ends as rejected/invalid_data, so it is dropped here instead.
# Kinds whose data carries a list of users, and the key of that list.
LIST_KINDS: dict[str, str] = {"prize_candidates": "candidates", "ambassador_shortlist": "candidates"}
# One proposal per run for a list kind; KIND_CAPS then caps the list's entries.
LIST_KIND_PROPOSAL_CAP = 1
# The receiver's list bounds (a longer list is a shape mismatch; a list within
# them but over KIND_CAPS is cut to its first entries).
SHAPE_LIST_MAX: dict[str, int] = {"prize_candidates": 50, "ambassador_shortlist": 20}
REASONS_MAX_ITEMS = 5
REASON_MAX_CHARS = 200
# Assumptions (the receiver source is in another repository): trivia answers
# are 1-200 characters and a moderation `reason` is 1-500 characters.
TRIVIA_ANSWER_MAX_CHARS = 200
TRIVIA_ANSWERS_MAX = 10
MOD_REASON_MAX_CHARS = 500
TRIVIA_TOPIC_RE = re.compile(r"[a-z0-9_-]{1,40}")
DAY_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
WEEK_RE = re.compile(r"([0-9]{4})-W([0-9]{2})")
# Links and @mentions are not allowed in a trivia question.
TRIVIA_LINK_RE = re.compile(r"https?://|www\.|t\.me/|telegram\.me/|tg://|@[A-Za-z0-9_]", re.I)
MOD_AUDIT_ISSUES = frozenset(("missed", "wrong"))
# The allowed set is TG_MOD_AUDIT_SUGGESTED_ACTIONS in the caller repository
# (not readable here); the receiver enforces it, this only checks the token form.
MOD_ACTION_TOKEN_RE = re.compile(r"[a-z][a-z0-9_]{0,39}")
# Fields that may hold a finite number from 0 to 1 (a float, or the ints 0 and 1):
# the receiver's _tg_genuine_unit accepts only int or float there, never a string.
UNIT_NUMBER_KIND = "user_profile_update"
UNIT_NUMBER_PATHS: tuple[tuple[str, ...], ...] = (
	("genuine_score",),
	("components", "organic_ratio"),
	("components", "uniqueness"),
	("components", "play_activity"),
)
PROFILE_COUNT_KEYS = ("months_active", "replies_to_others", "helpful_answers", "moderation_flags")
SHAPE_REASON = "shape_mismatch"
EXCLUDED_ENTRY_REASON = "excluded_entry"
DROP_LOG_PREFIX = "TG_GROUP_POOL_DROP"


class _Rejected:
	"""Stands in for a float or NaN/Infinity so only the item holding it is dropped."""

	__slots__ = ("text",)

	def __init__(self, text: str) -> None:
		self.text = text


def _parse_int(text: str) -> Any:
	# More than 16 digits is outside +-(2**53-1); mark it instead of letting
	# Python's int-digit limit (4300) reject the whole reply.
	return _Rejected(text) if len(text.lstrip("-")) > 16 else int(text)


def _loads(text: str) -> Any:
	return json.loads(text, parse_float=_Rejected, parse_constant=_Rejected, parse_int=_parse_int)


_PARSE_FAILED = object()


def _try_reply_loads(text: str) -> Any:
	try:
		return _loads(text)
	except (ValueError, RecursionError):
		return _PARSE_FAILED


def _scan_single_object(text: str) -> tuple[dict[str, Any] | None, str]:
	"""(object, source text) when ``text`` holds exactly one top-level JSON object, else (None, "").

	Issue #12084: a Claude reply often wraps its JSON in prose. The scan follows
	``cs_verdict._scan_last_object``: it tries each ``{`` and ``[`` with the
	``_Rejected``-aware decoder; a successful decode jumps past its end, so
	objects nested inside it (an object inside an array included) are never
	counted, and only a decoded object counts as found; a failed decode marks the text
	up to its error position as broken, so no object starting before that
	position counts (a broken outer object never yields an inner one); a
	``RecursionError`` blocks the rest of the text. Two or more top-level
	objects return ``None`` (a reply echoing untrusted bridge JSON next to its
	answer is refused), and reaching ``MAX_OBJECT_SCAN_ATTEMPTS`` fails closed.
	"""
	decoder = json.JSONDecoder(parse_float=_Rejected, parse_constant=_Rejected, parse_int=_parse_int)
	found: list[tuple[dict[str, Any], int, int]] = []
	attempts = 0
	index = 0
	skip_until = 0
	length = len(text)
	while index < length:
		# Arrays are decoded as one unit too, as in cs_verdict, so an object
		# inside a prose-wrapped array is never taken as the top-level object.
		if text[index] not in "{[":
			index += 1
			continue
		if attempts >= MAX_OBJECT_SCAN_ATTEMPTS:
			return None, ""
		attempts += 1
		try:
			value, end = decoder.raw_decode(text, index)
		except json.JSONDecodeError as exc:
			skip_until = max(skip_until, exc.pos)
			index += 1
			continue
		except (ValueError, RecursionError):
			skip_until = length
			index += 1
			continue
		if isinstance(value, dict) and index >= skip_until:
			found.append((value, index, end))
			if len(found) > 1:
				return None, ""
		index = max(end, index + 1)
	if len(found) != 1:
		return None, ""
	value, start, end = found[0]
	return value, text[start:end]


def _extract_reply_with_source(text: str) -> tuple[dict[str, Any] | None, str]:
	"""(object, the exact text it was parsed from) for a model reply, or (None, "").

	Tries, in order: the bare reply, a reply that is exactly one code fence,
	and only when neither parsed as JSON at all, exactly one top-level object
	surrounded by text (``_scan_single_object``, issue #12084). A reply that is
	valid JSON but not an object (an array, say) stays rejected.
	"""
	stripped = (text or "").strip()
	candidates = [stripped]
	fence = re.fullmatch(r"```[A-Za-z0-9_-]*\s*\n(.*?)\n?```", stripped, re.S)
	if fence:
		candidates.append(fence.group(1).strip())
	parsed_any = False
	for candidate in candidates:
		value = _try_reply_loads(candidate)
		if value is _PARSE_FAILED:
			continue
		parsed_any = True
		if isinstance(value, dict):
			return value, candidate
	if parsed_any:
		return None, ""
	return _scan_single_object(stripped)


def extract_reply(text: str) -> dict[str, Any] | None:
	"""The top-level JSON object of a model reply, or ``None``.

	Accepts a bare object, an object in a reply that is exactly one code fence,
	or (issue #12084) exactly one top-level object with text around it, such as
	prose before or after it or a fence plus a sentence. Two objects with text
	around them are refused. Floats and NaN/Infinity parse to a ``_Rejected``
	marker instead of failing the whole reply, so ``validate_item`` drops only
	the item that holds one.
	"""
	return _extract_reply_with_source(text)[0]


def reply_shape(text: str) -> str:
	"""The reply's shape as fixed tokens and integers only; never any reply text.

	Issue #12084: the reply holds private bridge rows, so only its byte count,
	fence count, the class of its first non-whitespace character and three flags
	are reported.
	"""
	text = text or ""
	size = len(text.encode("utf-8", errors="replace"))
	fences = sum(1 for line in text.splitlines() if line.strip().startswith("```"))
	stripped = text.strip()
	if not stripped:
		first = "empty"
	elif stripped[0] == "{":
		first = "brace"
	elif stripped[0] == "`":
		first = "fence"
	elif stripped[0].isascii() and stripped[0].isalpha():
		first = "letter"
	else:
		first = "other"
	has_brace = 1 if "{" in text else 0
	leading = 1 if stripped and stripped[0] not in "{`" else 0
	trailing = 1 if stripped and stripped[-1] not in "}`" else 0
	return (
		f"bytes={size} fences={fences} first_char={first} has_brace={has_brace} "
		f"leading_text={leading} trailing_text={trailing}"
	)


def _read_reply(path: str) -> str:
	try:
		data = Path(path).read_bytes()[:MAX_REPLY_BYTES]
	except OSError:
		return ""
	return data.decode("utf-8", errors="replace")


# --- proposal validation -------------------------------------------------------


def _check_value(value: Any, depth: int) -> str:
	"""Reason token for the first problem in ``value``, or ``""``. ``data`` itself is depth 1."""
	if isinstance(value, dict) or isinstance(value, list):
		if depth > MAX_DATA_DEPTH:
			return "too_deep"
		items = value.items() if isinstance(value, dict) else enumerate(value)
		for key, item in items:
			if isinstance(key, str) and key.startswith("$"):
				return "dollar_key"
			reason = _check_value(item, depth + 1)
			if reason:
				return reason
		return ""
	if isinstance(value, _Rejected):
		return "int_range" if value.text.lstrip("-").isdigit() else "float"
	if isinstance(value, float):
		return "float"
	if isinstance(value, bool) or value is None or isinstance(value, str):
		return ""
	if isinstance(value, int):
		return "" if -MAX_SAFE_INT <= value <= MAX_SAFE_INT else "int_range"
	return "bad_value"


def validate_item(item: Any, cadence: str) -> str:
	"""``""`` when the model item ``{"kind","data"}`` is valid for ``cadence``, else a reason token."""
	if not isinstance(item, dict) or set(item) != {"kind", "data"}:
		return "bad_keys"
	kind = item["kind"]
	if not isinstance(kind, str) or kind not in KINDS:
		return "bad_kind"
	if kind not in CADENCE_KINDS.get(cadence, ()):
		return "kind_not_for_cadence"
	data = item["data"]
	if not isinstance(data, dict):
		return "data_not_object"
	reason = _check_value(_mask_unit_numbers(kind, data), 1)
	if reason:
		return reason
	# The ASCII-escaped form is never shorter than UTF-8, so this is conservative.
	if len(compact(data).encode("ascii")) > MAX_DATA_BYTES:
		return "too_large"
	return ""


def _is_unit_number(value: Any) -> bool:
	"""A finite number from 0 to 1: a float, or the int 0 or 1 (never a bool or a string)."""
	if isinstance(value, bool):
		return False
	if isinstance(value, int):
		return value in (0, 1)
	return isinstance(value, float) and math.isfinite(value) and 0.0 <= value <= 1.0


def _unit_number_parent(data: dict[str, Any], path: tuple[str, ...]) -> dict[str, Any] | None:
	node: Any = data
	for key in path[:-1]:
		node = node.get(key) if isinstance(node, dict) else None
	return node if isinstance(node, dict) else None


def _mask_unit_numbers(kind: str, data: dict[str, Any]) -> dict[str, Any]:
	"""``data`` with the allowed unit numbers replaced by 0, for the generic float check.

	Only ``UNIT_NUMBER_PATHS`` of ``UNIT_NUMBER_KIND`` holding a finite float from
	0 to 1 are masked; every other float (or ``_Rejected``) still fails.
	"""
	if kind != UNIT_NUMBER_KIND:
		return data
	masked = dict(data)
	if isinstance(masked.get("components"), dict):
		masked["components"] = dict(masked["components"])
	for path in UNIT_NUMBER_PATHS:
		parent = _unit_number_parent(masked, path)
		if parent is not None and isinstance(parent.get(path[-1]), float) and _is_unit_number(parent[path[-1]]):
			parent[path[-1]] = 0
	return masked


def prepare_item(item: Any) -> Any:
	"""``item`` with the allowed unit numbers parsed to floats (issue #12915, a copy).

	The reply parser turns every float into ``_Rejected``; only at
	``UNIT_NUMBER_PATHS`` of a ``user_profile_update`` is one parsed back, and
	only when it is finite and from 0 to 1. Anything else is returned as is, so
	``validate_item`` still rejects it.
	"""
	if not isinstance(item, dict) or item.get("kind") != UNIT_NUMBER_KIND or not isinstance(item.get("data"), dict):
		return item
	data = dict(item["data"])
	if isinstance(data.get("components"), dict):
		data["components"] = dict(data["components"])
	for path in UNIT_NUMBER_PATHS:
		parent = _unit_number_parent(data, path)
		if parent is None or not isinstance(parent.get(path[-1]), _Rejected):
			continue
		try:
			number = float(parent[path[-1]].text)
		except (ValueError, OverflowError):
			continue
		if _is_unit_number(number):
			# -0.0 is written as 0.0.
			parent[path[-1]] = number if number != 0 else 0.0
	out = dict(item)
	out["data"] = data
	return out


def _shape_user_id(value: Any) -> bool:
	return isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= MAX_SAFE_INT


def _shape_count(value: Any) -> bool:
	return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= MAX_SAFE_INT


def _shape_text(value: Any, low: int, high: int) -> bool:
	return isinstance(value, str) and low <= len(value) <= high and bool(value.strip())


def _shape_reasons(value: Any) -> bool:
	# Assumption: an empty list is accepted (the issue states only "at most 5").
	return (
		isinstance(value, list)
		and len(value) <= REASONS_MAX_ITEMS
		and all(_shape_text(reason, 1, REASON_MAX_CHARS) for reason in value)
	)


def _shape_user_profile_update(data: dict[str, Any]) -> bool:
	if set(data) != {"telegram_user_id", "genuine_score", "components", "reasons"}:
		return False
	components = data["components"]
	if not isinstance(components, dict) or set(components) != {"organic_ratio", "uniqueness", "play_activity", *PROFILE_COUNT_KEYS}:
		return False
	return (
		_shape_user_id(data["telegram_user_id"])
		and _is_unit_number(data["genuine_score"])
		and all(_is_unit_number(components[key]) for key in ("organic_ratio", "uniqueness", "play_activity"))
		and all(_shape_count(components[key]) for key in PROFILE_COUNT_KEYS)
		and _shape_reasons(data["reasons"])
	)


def _shape_day(value: Any) -> bool:
	if not isinstance(value, str) or not DAY_RE.fullmatch(value):
		return False
	try:
		datetime.date.fromisoformat(value)
	except ValueError:
		return False
	return True


def _shape_week(value: Any) -> bool:
	match = WEEK_RE.fullmatch(value) if isinstance(value, str) else None
	if match is None:
		return False
	try:
		datetime.date.fromisocalendar(int(match.group(1)), int(match.group(2)), 1)
	except ValueError:
		return False
	return True


def _shape_prize_candidates(data: dict[str, Any]) -> bool:
	if set(data) != {"day", "candidates"} or not _shape_day(data["day"]):
		return False
	candidates = data["candidates"]
	return (
		isinstance(candidates, list)
		and 1 <= len(candidates) <= SHAPE_LIST_MAX["prize_candidates"]
		and all(_shape_user_id(entry) for entry in candidates)
		and len(set(candidates)) == len(candidates)
	)


def _shape_ambassador_shortlist(data: dict[str, Any]) -> bool:
	if set(data) != {"week", "candidates"} or not _shape_week(data["week"]):
		return False
	candidates = data["candidates"]
	if not isinstance(candidates, list) or not 1 <= len(candidates) <= SHAPE_LIST_MAX["ambassador_shortlist"]:
		return False
	ids: set[int] = set()
	for entry in candidates:
		if not isinstance(entry, dict) or set(entry) != {"telegram_user_id", "reasons"}:
			return False
		if not _shape_user_id(entry["telegram_user_id"]) or not _shape_reasons(entry["reasons"]):
			return False
		if entry["telegram_user_id"] in ids:
			return False
		ids.add(entry["telegram_user_id"])
	return True


def _shape_trivia_fact(data: dict[str, Any]) -> bool:
	if set(data) != {"question", "answers", "topic"}:
		return False
	question, answers, topic = data["question"], data["answers"], data["topic"]
	return (
		_shape_text(question, 10, 300)
		and TRIVIA_LINK_RE.search(question) is None
		and isinstance(answers, list)
		and 1 <= len(answers) <= TRIVIA_ANSWERS_MAX
		and all(_shape_text(answer, 1, TRIVIA_ANSWER_MAX_CHARS) for answer in answers)
		and isinstance(topic, str)
		and TRIVIA_TOPIC_RE.fullmatch(topic) is not None
	)


def _shape_moderation_audit(data: dict[str, Any]) -> bool:
	if set(data) != {"chat_id", "message_id", "issue", "suggested_action", "reason"}:
		return False
	chat_id, action = data["chat_id"], data["suggested_action"]
	return (
		# Group chat ids are negative; only zero and out-of-range values are refused.
		isinstance(chat_id, int)
		and not isinstance(chat_id, bool)
		and chat_id != 0
		and -MAX_SAFE_INT <= chat_id <= MAX_SAFE_INT
		and _shape_user_id(data["message_id"])
		and data["issue"] in MOD_AUDIT_ISSUES
		and isinstance(action, str)
		and MOD_ACTION_TOKEN_RE.fullmatch(action) is not None
		and _shape_text(data["reason"], 1, MOD_REASON_MAX_CHARS)
	)


KIND_SHAPES: dict[str, Callable[[dict[str, Any]], bool]] = {
	"user_profile_update": _shape_user_profile_update,
	"prize_candidates": _shape_prize_candidates,
	"ambassador_shortlist": _shape_ambassador_shortlist,
	"trivia_fact": _shape_trivia_fact,
	"moderation_audit": _shape_moderation_audit,
}


def shape_ok(kind: str, data: Any) -> bool:
	"""Whether ``data`` is exactly the receiver shape of ``kind``.

	Kinds without a known receiver shape (``activity_nudge``, ``promo_copy``)
	keep only the generic ``validate_item`` checks and pass here.
	"""
	checker = KIND_SHAPES.get(kind)
	if checker is None:
		return True
	return isinstance(data, dict) and checker(data)


def _exclusion_filter(kind: str, data: Any, excluded: frozenset[int]) -> tuple[dict[str, Any] | None, int, str]:
	"""(data to keep or None, excluded ids removed, drop token or "").

	Fails closed: a missing or unreadable id (``telegram_user_id`` or any
	``candidates`` entry) drops the item (``exclusion_unreadable``). A
	``user_profile_update`` about an excluded user is dropped; excluded entries
	are removed from a list kind's ``candidates`` (a new dict is returned) and an
	empty list drops the item (``excluded_subject``). The remaining list is then
	cut to its first ``KIND_CAPS[kind]`` entries, in the model's order.
	"""
	if not isinstance(data, dict):
		return None, 0, "exclusion_unreadable"
	if kind not in LIST_KINDS:
		subject = _user_id_key(data.get("telegram_user_id"))
		if subject is None:
			return None, 0, "exclusion_unreadable"
		if subject in excluded:
			return None, 1, "excluded_subject"
		return data, 0, ""
	entries = data.get(LIST_KINDS[kind])
	if not isinstance(entries, list):
		return None, 0, "exclusion_unreadable"
	kept_entries: list[Any] = []
	removed = 0
	for entry in entries:
		raw = entry.get("telegram_user_id") if isinstance(entry, dict) else entry
		subject = _user_id_key(raw)
		if subject is None:
			return None, 0, "exclusion_unreadable"
		if subject in excluded:
			removed += 1
			continue
		kept_entries.append(entry)
	if not kept_entries:
		return None, removed, "excluded_subject"
	out = dict(data)
	out[LIST_KINDS[kind]] = kept_entries[: KIND_CAPS[kind]]
	return out, removed, ""


def proposal_id(run_id: str, kind: str, index: int) -> str:
	"""Deterministic id: a re-run with the same ``run_id`` converges on the same ids."""
	digest = hashlib.sha256(f"{run_id}\x00{kind}\x00{index}".encode("utf-8")).hexdigest()[:24]
	return f"{kind}-{index:02d}-{digest}"


def assign_ids(items: list[dict[str, Any]], run_id: str) -> list[dict[str, Any]]:
	"""Give each kept item its id; ``index`` is its 0-based position among items of its kind."""
	counts: dict[str, int] = {}
	out: list[dict[str, Any]] = []
	for item in items:
		kind = item["kind"]
		index = counts.get(kind, 0)
		counts[kind] = index + 1
		out.append({"proposal_id": proposal_id(run_id, kind, index), "kind": kind, "data": item["data"]})
	return out


def check_output(items: list[Any]) -> tuple[list[dict[str, Any]], int]:
	"""Defence in depth on the final array: exact keys, id pattern, unique ids, known kind."""
	seen: set[str] = set()
	kept: list[dict[str, Any]] = []
	dropped = 0
	for item in items:
		ok = (
			isinstance(item, dict)
			and set(item) == {"proposal_id", "kind", "data"}
			and isinstance(item["proposal_id"], str)
			and PROPOSAL_ID_RE.fullmatch(item["proposal_id"]) is not None
			and item["proposal_id"] not in seen
			and item["kind"] in KINDS
			and isinstance(item["data"], dict)
			and len(kept) < MAX_PROPOSALS
		)
		if not ok:
			dropped += 1
			continue
		seen.add(item["proposal_id"])
		kept.append(item)
	return kept, dropped


def _user_id_key(value: Any) -> int | None:
	"""``value`` as an int user id (int, or a decimal string), else ``None``."""
	if isinstance(value, int) and not isinstance(value, bool):
		return value
	if isinstance(value, str) and USER_ID_TEXT_RE.fullmatch(value.strip()):
		return int(value.strip())
	return None


def excluded_user_ids(results_dir: Path | None) -> frozenset[int]:
	"""Every user id under an ``excluded_user_ids`` list in a successful (exit 0) bridge result.

	Format-agnostic: each body is parsed as JSON (an unparsable or truncated
	body is skipped) and walked iteratively for the key, wherever the bridge
	response nests it.
	"""
	return exclusion_scan(results_dir)[0]


def _is_settings_request(request_text: str) -> bool:
	"""Whether a sent bridge request names ``SETTINGS_COLLECTION``.

	The request format lives in the caller repository, so any top-level key
	whose name contains ``collection`` (``collection``, ``collection_or_index``)
	counts when its value is exactly ``tg_group_settings``.
	"""
	try:
		request = _loads(request_text)
	except (ValueError, RecursionError):
		return False
	return isinstance(request, dict) and any(
		isinstance(key, str) and "collection" in key.lower() and value == SETTINGS_COLLECTION
		for key, value in request.items()
	)


def exclusion_scan(results_dir: Path | None) -> tuple[frozenset[int], bool]:
	"""(excluded user ids, whether the settings list was read).

	Ids are collected from every ``excluded_user_ids`` list in a successful
	bridge result (more exclusions only drop more proposals). The second value
	is True only when a successful request to ``SETTINGS_COLLECTION`` returned
	such a list whose every entry parses as a user id: a list from another
	collection, or one with an unparsable entry, does not satisfy the
	fail-closed ``--require-exclusion-list`` gate.
	"""
	found: set[int] = set()
	seen = False
	for result in cs_verdict._round_results(results_dir):
		if result["rc"] != "0":
			continue
		try:
			value = _loads(result["body"])
		except (ValueError, RecursionError):
			continue
		from_settings = _is_settings_request(result["request"])
		stack = [value]
		while stack:
			node = stack.pop()
			if isinstance(node, dict):
				for key, item in node.items():
					if key == EXCLUDED_USER_IDS_KEY and isinstance(item, list):
						ids = [_user_id_key(entry) for entry in item]
						found.update(uid for uid in ids if uid is not None)
						if from_settings and None not in ids:
							seen = True
					stack.append(item)
			elif isinstance(node, list):
				stack.extend(node)
	return frozenset(found), seen


def body_is_evidence(body: bytes) -> bool:
	"""Whether one successful (exit 0) bridge response body counts as data the run read.

	Transport success alone is not evidence: an empty body, an empty result
	(``{}``, ``[]``, ``{"rows": []}``) or a top-level ``error`` object is not.
	A body cut at the workflow's 16 KB cap that no longer parses is evidence
	(it held at least that much data). Best effort: the bridge response format
	lives in the caller repository.
	"""
	text = body.decode("utf-8", errors="replace").strip()
	if not text:
		return False
	try:
		value = _loads(text)
	except (ValueError, RecursionError):
		return len(body) >= BRIDGE_BODY_MAX_BYTES
	if isinstance(value, dict) and "error" in value:
		return False
	stack = [value]
	while stack:
		node = stack.pop()
		if isinstance(node, dict):
			stack.extend(node.values())
		elif isinstance(node, list):
			stack.extend(node)
		elif isinstance(node, str):
			if node.strip():
				return True
		elif isinstance(node, _Rejected):
			return True
		elif isinstance(node, int) and not isinstance(node, bool) and node != 0:
			# A zero (``{"count": 0}``) means nothing matched: not evidence.
			return True
	return False


def validate_proposals_detail(
	items: Any,
	cadence: str,
	run_id: str,
	bridge_evidence: bool = True,
	excluded: frozenset[int] = frozenset(),
) -> tuple[list[dict[str, Any]], int, dict[str, dict[str, int]]]:
	"""(final items, dropped count, per-kind counters). Invalid items are dropped and valid ones kept.

	Each item passes ``prepare_item``, ``validate_item`` and then ``shape_ok``
	(its kind's exact receiver shape). Without ``bridge_evidence`` the
	``BRIDGE_EVIDENCE_KINDS`` are dropped. ``EXCLUSION_KINDS`` go through
	``_exclusion_filter``: a ``user_profile_update`` whose
	``data.telegram_user_id`` is missing, unreadable or in ``excluded`` is
	dropped; excluded ids are removed from a list kind's ``data.candidates``
	(an unreadable entry or an emptied list drops the item) and the list is cut
	to ``KIND_CAPS[kind]`` entries. A list kind keeps one proposal per run.

	The counters are ``{"seen": {kind: n}, "shape_mismatch": {kind: n},
	"excluded_entry": {kind: n}}``: items that passed ``validate_item``, items
	dropped for shape, and excluded ids removed (a dropped excluded profile
	counts as one).
	"""
	seen: dict[str, int] = {}
	shape_dropped: dict[str, int] = {}
	excluded_entries: dict[str, int] = {}
	detail = {"seen": seen, SHAPE_REASON: shape_dropped, EXCLUDED_ENTRY_REASON: excluded_entries}
	if not isinstance(items, list):
		return [], 0, detail
	counts: dict[str, int] = {}
	valid: list[dict[str, Any]] = []
	dropped = 0
	for raw_item in items:
		item = prepare_item(raw_item)
		if validate_item(item, cadence):
			dropped += 1
			continue
		kind = item["kind"]
		seen[kind] = seen.get(kind, 0) + 1
		if not shape_ok(kind, item["data"]):
			shape_dropped[kind] = shape_dropped.get(kind, 0) + 1
			dropped += 1
			continue
		if not bridge_evidence and kind in BRIDGE_EVIDENCE_KINDS:
			dropped += 1
			continue
		if kind in EXCLUSION_KINDS:
			data, removed, _token = _exclusion_filter(kind, item["data"], excluded)
			if removed:
				excluded_entries[kind] = excluded_entries.get(kind, 0) + removed
			if data is None:
				dropped += 1
				continue
			item = {"kind": kind, "data": data}
		cap = LIST_KIND_PROPOSAL_CAP if kind in LIST_KINDS else KIND_CAPS[kind]
		if counts.get(kind, 0) >= cap or len(valid) >= MAX_PROPOSALS:
			dropped += 1
			continue
		counts[kind] = counts.get(kind, 0) + 1
		valid.append(item)
	kept, check_dropped = check_output(assign_ids(valid, run_id))
	return kept, dropped + check_dropped, detail


def validate_proposals(
	items: Any,
	cadence: str,
	run_id: str,
	bridge_evidence: bool = True,
	excluded: frozenset[int] = frozenset(),
) -> tuple[list[dict[str, Any]], int]:
	"""(final items, dropped count); see ``validate_proposals_detail``."""
	kept, dropped, _detail = validate_proposals_detail(items, cadence, run_id, bridge_evidence, excluded)
	return kept, dropped


def drop_log_lines(detail: dict[str, dict[str, int]]) -> list[str]:
	"""``TG_GROUP_POOL_DROP`` lines: kinds from ``KINDS``, fixed tokens and integers only."""
	lines: list[str] = []
	for kind in KINDS:
		seen = detail["seen"].get(kind, 0)
		for reason in (SHAPE_REASON, EXCLUDED_ENTRY_REASON):
			count = detail[reason].get(kind, 0)
			if count:
				lines.append(f"{DROP_LOG_PREFIX} kind={kind} reason={reason} count={count} seen={seen}")
	return lines


def classify(reply: str) -> tuple[str, list[dict[str, Any]]]:
	"""("requests", requests) | ("proposals", []) | ("invalid reason=<token>", [])."""
	value, source = _extract_reply_with_source(reply)
	if value is None:
		return "invalid reason=not_json", []
	if "bridge_requests" in value:
		# The object's own source text (issue #12084), not the raw reply: a
		# wrapped reply then parses in cs_verdict exactly as a bare one, and
		# cs_verdict's "last object" rule never picks a different object.
		kind, requests = cs_verdict.classify_reply(source)
		# "not_json" here means cs_verdict's stricter parser refused text this
		# module already parsed (an integer beyond Python's digit limit).
		if kind in ("verdict", "invalid reason=not_json"):
			return "invalid reason=bad_requests", []
		return kind, requests
	if set(value) == {"proposals"} and isinstance(value["proposals"], list):
		return "proposals", []
	return "invalid reason=bad_reply", []


def prepare_request(request: Any, row_limit: int) -> tuple[dict[str, Any] | None, str]:
	"""(request to send, "") or (None, reason). Enforces the target and the row limit."""
	if not isinstance(request, dict):
		return None, "not_json"
	if request.get("target") != BRIDGE_TARGET:
		return None, "target_not_allowed"
	limit = request.get("limit", row_limit)
	if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
		return None, "bad_limit"
	prepared = dict(request)
	prepared["limit"] = min(limit, row_limit)
	return prepared, ""


# --- prompt composition --------------------------------------------------------


def compose_prompt(
	common: str,
	cadence_template: str,
	cadence: str,
	run_id: str,
	round_number: int,
	max_rounds: int,
	row_limit: int,
	results_dir: Path | None,
	now: datetime.datetime | None = None,
) -> str:
	now = now or datetime.datetime.now(datetime.timezone.utc)
	accept = round_number < max_rounds
	header = [
		"## Run context (trusted, written by the workflow)",
		"",
		f"- cadence: {cadence}",
		f"- run_id: {run_id}",
		f"- now (UTC): {now.strftime('%Y-%m-%dT%H:%M:%SZ')}",
		f"- round: {round_number} of at most {max_rounds} bridge query rounds",
		f"- bridge target: {BRIDGE_TARGET}; row limit per request: {row_limit}",
	]
	if accept:
		header.append(
			f"- bridge requests: accepted this round ({max_rounds - round_number} round(s) left, at most {MAX_REQUESTS} requests per round)"
		)
	else:
		header.append('- bridge requests: NO LONGER ACCEPTED. Reply with the final {"proposals":[...]} object now.')
	parts = [common.rstrip() + "\n", cadence_template.rstrip() + "\n", "\n".join(header) + "\n"]
	blocks: list[str] = []
	for result in cs_verdict._round_results(results_dir):
		text = (
			f"request: {result['request'].strip()}\n"
			f"bridge exit code: {result['rc']} (0 = HTTP 2xx, 4 = HTTP error, 2 = refused, 3 = no OIDC token)\n"
			f"response:\n{result['body']}"
		)
		blocks.append(untrusted_block(result["label"], text))
	# Drop the oldest results first until the untrusted data fits.
	dropped = 0
	while blocks and len("".join(blocks).encode("utf-8")) > MAX_UNTRUSTED_PROMPT_BYTES:
		blocks.pop(0)
		dropped += 1
	if dropped:
		parts.append(f"(The workflow dropped the {dropped} oldest bridge result(s) to fit the prompt cap.)\n")
	parts.extend(blocks)
	return "\n".join(parts)


# --- command line --------------------------------------------------------------


def _check_inputs(cadence: str, run_id: str) -> None:
	if cadence not in CADENCES or not RUN_ID_RE.fullmatch(run_id):
		raise SystemExit(2)


def _row_limit(value: int) -> int:
	if not 1 <= value <= MAX_ROW_LIMIT:
		raise SystemExit(2)
	return value


def cmd_compose(args: argparse.Namespace) -> int:
	_check_inputs(args.cadence, args.run_id)
	templates = Path(args.templates_dir) if args.templates_dir else SCRIPT_DIR / "templates"
	common = (templates / "tg_group_pool_common.md").read_text(encoding="utf-8")
	cadence_template = (templates / f"tg_group_pool_{args.cadence}.md").read_text(encoding="utf-8")
	text = compose_prompt(
		common,
		cadence_template,
		args.cadence,
		args.run_id,
		args.round,
		args.max_rounds,
		_row_limit(args.row_limit),
		Path(args.results_dir) if args.results_dir else None,
	)
	Path(args.out).write_text(text, encoding="utf-8")
	return 0


def cmd_classify(args: argparse.Namespace) -> int:
	kind, requests = classify(_read_reply(args.reply))
	if kind != "requests":
		print(kind)
		return 0
	out = Path(args.requests_dir)
	out.mkdir(parents=True, exist_ok=True)
	for index, request in enumerate(requests):
		(out / f"req-{index}.json").write_text(compact(request) + "\n", encoding="ascii")
	print(f"requests {len(requests)}")
	return 0


def cmd_prepare_request(args: argparse.Namespace) -> int:
	limit = _row_limit(args.row_limit)
	try:
		request = json.loads(Path(args.input).read_text(encoding="utf-8"), parse_constant=cs_verdict._reject_constant)
	except (OSError, ValueError, RecursionError):
		print("not_json")
		return 1
	prepared, reason = prepare_request(request, limit)
	if prepared is None:
		print(reason)
		return 1
	Path(args.out).write_text(compact(prepared) + "\n", encoding="ascii")
	print("ok")
	return 0


def cmd_validate(args: argparse.Namespace) -> int:
	_check_inputs(args.cadence, args.run_id)
	value = extract_reply(_read_reply(args.reply))
	if value is None or set(value) != {"proposals"} or not isinstance(value["proposals"], list):
		print("[]")
		print("kept=0 dropped=0 reason=not_proposals", file=sys.stderr)
		return 1
	excluded, exclusion_seen = exclusion_scan(Path(args.results_dir)) if args.results_dir else (frozenset(), False)
	if args.require_exclusion_list and not exclusion_seen:
		# Daily and weekly kinds score or pick users: without the exclusion
		# list read this run, excluded users cannot be skipped, so fail closed.
		print("[]")
		print("kept=0 dropped=0 reason=no_exclusion_list", file=sys.stderr)
		return 3
	kept, dropped, detail = validate_proposals_detail(
		value["proposals"], args.cadence, args.run_id, not args.no_bridge_evidence, excluded
	)
	print(compact(kept))
	# The counts line stays first: scripts/tg_group_pool.sh reads it from the
	# start of stderr. TG_GROUP_POOL_DROP lines follow (issue #12915).
	print(f"kept={len(kept)} dropped={dropped}", file=sys.stderr)
	for line in drop_log_lines(detail):
		print(line, file=sys.stderr)
	return 0


def cmd_evidence(args: argparse.Namespace) -> int:
	try:
		body = Path(args.body).read_bytes()[: BRIDGE_BODY_MAX_BYTES + 1]
	except OSError:
		return 1
	return 0 if body_is_evidence(body) else 1


def cmd_reply_shape(args: argparse.Namespace) -> int:
	print(reply_shape(_read_reply(args.reply)))
	return 0


def build_parser() -> argparse.ArgumentParser:
	parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
	sub = parser.add_subparsers(dest="command", required=True)

	p = sub.add_parser("compose")
	p.add_argument("--cadence", required=True)
	p.add_argument("--run-id", required=True)
	p.add_argument("--round", type=int, required=True)
	p.add_argument("--max-rounds", type=int, default=3)
	p.add_argument("--results-dir", default="")
	p.add_argument("--row-limit", type=int, default=200)
	p.add_argument("--templates-dir", default="")
	p.add_argument("--out", required=True)
	p.set_defaults(func=cmd_compose)

	p = sub.add_parser("classify")
	p.add_argument("--reply", required=True)
	p.add_argument("--requests-dir", required=True)
	p.set_defaults(func=cmd_classify)

	p = sub.add_parser("prepare-request")
	p.add_argument("--in", dest="input", required=True)
	p.add_argument("--out", required=True)
	p.add_argument("--row-limit", type=int, default=200)
	p.set_defaults(func=cmd_prepare_request)

	p = sub.add_parser("validate")
	p.add_argument("--cadence", required=True)
	p.add_argument("--run-id", required=True)
	p.add_argument("--reply", required=True)
	p.add_argument("--results-dir", default="")
	p.add_argument("--no-bridge-evidence", action="store_true")
	p.add_argument("--require-exclusion-list", action="store_true")
	p.set_defaults(func=cmd_validate)

	p = sub.add_parser("evidence")
	p.add_argument("--body", required=True)
	p.set_defaults(func=cmd_evidence)

	p = sub.add_parser("reply-shape")
	p.add_argument("--reply", required=True)
	p.set_defaults(func=cmd_reply_shape)
	return parser


def main(argv: list[str] | None = None) -> int:
	args = build_parser().parse_args(argv)
	return args.func(args)


if __name__ == "__main__":
	sys.exit(main())
