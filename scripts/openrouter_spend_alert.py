#!/usr/bin/env python3
"""OpenRouter daily spend alert, account-wide and per model (issue #10829).

Run by `.github/workflows/orchestrate_poll.yml` job `poll` on every tick, in
shubhodeep1/coding-workflows only. Two subcommands:

- `slot`: no network call, never reads the secret. Writes `today_due`,
  `models_due` and `date` to `$GITHUB_OUTPUT`. The workflow then looks up the
  `openrouter-spend-alert-{today,models}-v1-<date>` actions/cache markers.
- `run`: reads `OPENROUTER_MGMT_KEY` (a read-only OpenRouter management key,
  CLAUDE.md §29.D; the session key is never read) and runs the checks that are
  still due:
  - `today`: sums `usage_daily` over every key from `GET /api/v1/keys` and
    alerts when it is at least `OPENROUTER_SPEND_ALERT_MIN_USD` and at least
    `OPENROUTER_SPEND_ALERT_RATIO` times the mean daily account total over the
    last `OPENROUTER_SPEND_ALERT_BASELINE_DAYS` completed days
    (`GET /api/v1/activity`). Without a usable baseline it alerts at
    MIN_USD x RATIO alone.
  - `models`: groups yesterday's `/activity` rows by model and names each
    model whose spend jumped against its own baseline, or that is new.
  Writes `today_sent`, `models_sent` and `models_done`; the workflow saves a
  day's marker only when they are `true`.

At most two OpenRouter calls per tick; `/activity` is fetched at most once.
Messages go out through `tg_send_report_msg` in `scripts/tg_helpers.sh`
(only ALERT_MSG_LEVEL=SILENT suppresses them). Every outcome is one
`OPENROUTER_SPEND_ALERT` stdout line that never carries key names, labels,
the secret or response bodies. The script always exits 0.
"""

from __future__ import annotations

import datetime as dt
import decimal
import http.client
import json
import os
import re
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from decimal import Decimal
from pathlib import Path

KEYS_URL = "https://openrouter.ai/api/v1/keys"
ACTIVITY_URL = "https://openrouter.ai/api/v1/activity"
LOG_PREFIX = "OPENROUTER_SPEND_ALERT"
HTTP_TIMEOUT_SECS = 20
OVERALL_DEADLINE_SECS = 30
KEYS_PAGE_SIZE = 100
MAX_BODY_BYTES = 8 * 1024 * 1024
# Only the default for a direct send_report() call: on the alert path the
# deadline leaves at most 30 s, so _Run sends always get SEND_MIN_TIMEOUT_SECS.
SEND_TIMEOUT_SECS = 35
# Every send outlives the helper's `curl --max-time 30` (tg_helpers.sh
# tg_send_report_msg): a subprocess timeout kills only bash, so a shorter one
# would leave a curl that can still deliver a message logged as
# telegram_failed, and the next tick would send it again. The 30 s overall
# deadline bounds the OpenRouter calls only.
SEND_MIN_TIMEOUT_SECS = 31
MESSAGE_MAX_CHARS = 3900
TOP_KEYS = 5
KEY_NAME_MAX_CHARS = 64
MODEL_NAME_MAX_CHARS = 128
MIN_BASELINE_DAYS_WITH_DATA = 3
USER_AGENT = "coding-workflows-openrouter-spend-alert/1"
WARNING_LABEL = "⚠️ WARNING — OpenRouter spend"
CHECKS = ("today", "models")
# Removed from every child process environment (D4). The script never reads
# the session key; the name appears only in this removal list.
SECRET_ENV_NAMES = ("OPENROUTER_MGMT_KEY", "OR_MGMT_KEY")

DEFAULT_MIN_USD = Decimal("50")
DEFAULT_RATIO = Decimal("2")
DEFAULT_BASELINE_DAYS = 7
DEFAULT_MIN_HOUR_UTC = 3
DEFAULT_MODEL_HOUR_UTC = 1

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CENT = Decimal("0.01")


class FetchError(Exception):
	"""An OpenRouter call failed; `reason` is a log-safe token."""

	def __init__(self, reason: str):
		super().__init__(reason)
		self.reason = reason


# ---------------------------------------------------------------- config


def _env(name: str) -> str:
	return (os.environ.get(name) or "").strip()


def _env_int(name: str, default: int, lo: int, hi: int, clamp: bool = False) -> int:
	raw = _env(name)
	if not re.fullmatch(r"-?\d{1,6}", raw):
		return default
	value = int(raw)
	if lo <= value <= hi:
		return value
	if clamp:
		return max(lo, min(hi, value))
	return default


def _env_decimal(name: str, default: Decimal) -> Decimal:
	raw = _env(name)
	if not raw or len(raw) > 32:
		return default
	try:
		value = Decimal(raw)
	except (decimal.InvalidOperation, ValueError):
		return default
	if not value.is_finite() or value <= 0:
		return default
	return value


def _env_bool_enabled(name: str) -> bool:
	# Only `true` (or unset, the workflow default) is on, the same rule as
	# `_value_class` in scripts/stage_switch_watch.py, so the daily stage-switch
	# watch and this check never disagree about the switch's state. A value
	# that is set but empty or whitespace-only is off there too.
	raw = os.environ.get(name)
	if raw is None:
		return True
	return raw.strip().lower() == "true"


def _alert_silent() -> bool:
	return _env("ALERT_MSG_LEVEL").upper() == "SILENT"


def _telegram_configured() -> bool:
	return bool(_env("TG_BOT_SECRET")) and bool(_env("TG_ADMIN_CHAT_ID") or _env("TG_CHAT_ID"))


def _now_utc() -> dt.datetime:
	raw = _env("OPENROUTER_SPEND_ALERT_NOW")
	if re.fullmatch(r"\d{1,12}", raw):
		return dt.datetime.fromtimestamp(int(raw), tz=dt.timezone.utc)
	return dt.datetime.now(tz=dt.timezone.utc)


def _config() -> dict:
	return {
		"enabled": _env_bool_enabled("OPENROUTER_SPEND_ALERT_ENABLED"),
		"min_usd": _env_decimal("OPENROUTER_SPEND_ALERT_MIN_USD", DEFAULT_MIN_USD),
		"ratio": _env_decimal("OPENROUTER_SPEND_ALERT_RATIO", DEFAULT_RATIO),
		"days": _env_int("OPENROUTER_SPEND_ALERT_BASELINE_DAYS", DEFAULT_BASELINE_DAYS, 1, 29, clamp=True),
		"min_hour": _env_int("OPENROUTER_SPEND_ALERT_MIN_HOUR_UTC", DEFAULT_MIN_HOUR_UTC, 0, 23),
		"model_hour": _env_int("OPENROUTER_SPEND_ALERT_MODEL_HOUR_UTC", DEFAULT_MODEL_HOUR_UTC, 0, 23),
	}


# ---------------------------------------------------------------- pure logic


def _to_decimal(value) -> Decimal | None:
	if isinstance(value, bool):
		return None
	if isinstance(value, Decimal):
		result = value
	elif isinstance(value, int):
		result = Decimal(value)
	elif isinstance(value, str) and 0 < len(value) <= 32:
		try:
			result = Decimal(value.strip())
		except (decimal.InvalidOperation, ValueError):
			return None
	else:
		return None
	if not result.is_finite():
		return None
	return result


def _to_int(value) -> int:
	if isinstance(value, bool):
		return 0
	if isinstance(value, int):
		return max(0, value)
	if isinstance(value, Decimal) and value.is_finite():
		return max(0, int(value))
	return 0


def _clean_text(value, limit: int) -> str:
	if not isinstance(value, str):
		return ""
	return "".join(ch for ch in value if ch.isprintable()).strip()[:limit]


def _data_list(payload) -> list:
	if isinstance(payload, list):
		return payload
	if isinstance(payload, dict) and isinstance(payload.get("data"), list):
		return payload["data"]
	raise ValueError("unexpected payload shape")


def parse_keys(payload) -> list[tuple[str, Decimal]]:
	"""(name, usage_daily) per key. Never reads `label`, `hash` or key values."""
	result: list[tuple[str, Decimal]] = []
	data = _data_list(payload)
	for row in data:
		if not isinstance(row, dict):
			continue
		usage = _to_decimal(row.get("usage_daily"))
		if usage is None:
			continue
		name = _clean_text(row.get("name"), KEY_NAME_MAX_CHARS) or "(unnamed)"
		result.append((name, usage))
	if data and not result:
		# A non-empty page without one usable spend is malformed, not a $0 day.
		raise ValueError("no usable key rows")
	return result


def parse_activity(payload) -> list[dict]:
	result: list[dict] = []
	data = _data_list(payload)
	for row in data:
		if not isinstance(row, dict):
			continue
		date = row.get("date")
		if not isinstance(date, str) or not _DATE_RE.match(date[:10]):
			continue
		usage = _to_decimal(row.get("usage"))
		if usage is None:
			continue
		result.append(
			{
				"date": date[:10],
				"model": _clean_text(row.get("model"), MODEL_NAME_MAX_CHARS) or "(unknown)",
				"usage": usage,
				"requests": _to_int(row.get("requests")),
				"prompt_tokens": _to_int(row.get("prompt_tokens")),
				"cached_tokens": _to_int(row.get("cached_tokens")),
			}
		)
	if data and not result:
		raise ValueError("no usable activity rows")
	return result


def _window(end_exclusive: dt.date, days: int) -> set[str]:
	return {(end_exclusive - dt.timedelta(days=offset)).isoformat() for offset in range(1, days + 1)}


def account_baseline(rows: list[dict], today: dt.date, days: int) -> tuple[Decimal | None, int]:
	"""Mean daily account total over the days in [today-days, today-1] that have data.

	Dividing by days with data keeps a lagging, missing yesterday from pulling
	the baseline down (D5). Fewer than 3 such days means no baseline.
	"""
	window = _window(today, days)
	totals: dict[str, Decimal] = {}
	for row in rows:
		if row["date"] in window:
			totals[row["date"]] = totals.get(row["date"], Decimal(0)) + row["usage"]
	count = len(totals)
	if count < MIN_BASELINE_DAYS_WITH_DATA:
		return None, count
	return sum(totals.values(), Decimal(0)) / count, count


def evaluate_today(today_usd: Decimal, baseline: Decimal | None, min_usd: Decimal, ratio: Decimal) -> tuple[bool, str, Decimal]:
	if today_usd < min_usd:
		return False, "below_floor", min_usd
	if baseline is None:
		threshold = min_usd * ratio
		return (today_usd >= threshold), ("fallback_baseline" if today_usd >= threshold else "below_fallback"), threshold
	threshold = max(min_usd, ratio * baseline)
	return (today_usd >= threshold), ("ratio_exceeded" if today_usd >= threshold else "below_ratio"), threshold


def flag_models(rows: list[dict], yesterday: dt.date, days: int, min_usd: Decimal, ratio: Decimal) -> list[dict] | None:
	"""Flagged models for `yesterday`, sorted by USD; None when yesterday has no rows (lag)."""
	day = yesterday.isoformat()
	window = _window(yesterday, days)
	current: dict[str, dict] = {}
	history: dict[str, Decimal] = {}
	for row in rows:
		if row["date"] == day:
			agg = current.setdefault(row["model"], {"usd": Decimal(0), "requests": 0, "prompt_tokens": 0, "cached_tokens": 0})
			agg["usd"] += row["usage"]
			agg["requests"] += row["requests"]
			agg["prompt_tokens"] += row["prompt_tokens"]
			agg["cached_tokens"] += row["cached_tokens"]
		elif row["date"] in window:
			history[row["model"]] = history.get(row["model"], Decimal(0)) + row["usage"]
	if not current:
		return None
	flagged: list[dict] = []
	for model, agg in current.items():
		if agg["usd"] < min_usd:
			continue
		# Missing days count as 0, so the divisor is the whole window.
		baseline = history.get(model, Decimal(0)) / days
		if baseline <= 0:
			is_new = True
		elif agg["usd"] >= ratio * baseline:
			is_new = False
		else:
			continue
		flagged.append({"model": model, "baseline": baseline, "new": is_new, **agg})
	flagged.sort(key=lambda item: (-item["usd"], item["model"]))
	return flagged


def _fmt_usd(value) -> str:
	if not isinstance(value, Decimal):
		return "na"
	try:
		return str(value.quantize(_CENT, rounding=decimal.ROUND_HALF_UP))
	except decimal.InvalidOperation:
		return "na"


def _cap(text: str) -> str:
	if len(text) <= MESSAGE_MAX_CHARS:
		return text
	return text[: MESSAGE_MAX_CHARS - 2] + "\n…"


def format_today_message(
	date: str,
	today_usd: Decimal,
	baseline: Decimal | None,
	baseline_days: int,
	threshold: Decimal,
	cfg: dict,
	keys: list[tuple[str, Decimal]],
	keys_truncated: bool,
) -> str:
	lines = [f"{WARNING_LABEL} jump (today)", f"Account spend today so far ({date} UTC): ${_fmt_usd(today_usd)}"]
	if baseline is None:
		lines.append(f"Baseline: unavailable — fallback threshold ${_fmt_usd(threshold)}")
	else:
		ratio_text = _fmt_usd(today_usd / baseline) if baseline > 0 else "na"
		lines.append(f"Baseline: ${_fmt_usd(baseline)}/day (mean of {baseline_days} completed days)")
		lines.append(f"Ratio: {ratio_text}x baseline (alert at >= {cfg['ratio']}x and >= ${_fmt_usd(cfg['min_usd'])})")
	top = sorted(keys, key=lambda item: (-item[1], item[0]))[:TOP_KEYS]
	if top:
		lines.append(f"Top {len(top)} keys by today's spend:")
		lines.extend(f"• {name}: ${_fmt_usd(usd)}" for name, usd in top)
	if keys_truncated:
		lines.append(f"(keys list truncated at {KEYS_PAGE_SIZE}; today's total may be understated)")
	lines.append(f"per-model attribution follows tomorrow after {cfg['model_hour']:02d}:00 UTC")
	return _cap("\n".join(lines))


def format_models_message(day: str, flagged: list[dict], cfg: dict) -> str:
	header = f"{WARNING_LABEL} by model ({day})"
	footer = f"Flagged at >= ${_fmt_usd(cfg['min_usd'])} and >= {cfg['ratio']}x the {cfg['days']}-day model baseline, or new."
	rows = []
	for item in flagged:
		baseline = "new" if item["new"] else f"baseline ${_fmt_usd(item['baseline'])}/day"
		rows.append(
			f"• {item['model']}: ${_fmt_usd(item['usd'])} ({baseline}), "
			f"{item['requests']} requests, prompt {item['prompt_tokens']} / cached {item['cached_tokens']} tokens"
		)
	# Whole rows only: a row that would not fit is counted, never cut in half.
	budget = MESSAGE_MAX_CHARS - len(header) - len(footer) - 80
	lines = [header]
	used = 0
	for index, row in enumerate(rows):
		if used + len(row) + 1 > budget:
			lines.append(f"… and {len(rows) - index} more flagged models not listed")
			break
		lines.append(row)
		used += len(row) + 1
	lines.append(footer)
	return _cap("\n".join(lines))


def log_line(check: str, outcome: str, reason: str, today_usd="na", baseline_usd="na", ratio="na", flagged: int = 0) -> None:
	print(
		f"{LOG_PREFIX} check={check} outcome={outcome} reason={reason} "
		f"today_usd={_fmt_usd(today_usd)} baseline_usd={_fmt_usd(baseline_usd)} "
		f"ratio={_fmt_usd(ratio)} flagged={int(flagged)}",
		flush=True,
	)


# ---------------------------------------------------------------- I/O


def _http_get_json(url: str, key: str, deadline: float):
	remaining = deadline - time.monotonic()
	if remaining <= 0:
		raise FetchError("deadline")
	request = urllib.request.Request(
		url,
		headers={"Authorization": f"Bearer {key}", "User-Agent": USER_AGENT, "Accept": "application/json"},
		method="GET",
	)
	# Exception text is never logged: a URL or header could leak.
	try:
		context = ssl.create_default_context(cafile=os.environ.get("SSL_CERT_FILE") or None)
		with urllib.request.urlopen(request, timeout=min(HTTP_TIMEOUT_SECS, remaining), context=context) as response:
			# Chunked so the deadline also bounds a slow-drip body: the socket
			# timeout only bounds the gap between reads, not the whole download.
			# read1 makes at most one socket read, so each call returns as soon
			# as data arrives; a buffered read(n) would wait for all n bytes.
			reader = getattr(response, "read1", response.read)
			chunks: list[bytes] = []
			size = 0
			while size <= MAX_BODY_BYTES:
				if time.monotonic() >= deadline:
					raise FetchError("deadline")
				chunk = reader(min(65536, MAX_BODY_BYTES + 1 - size))
				if not chunk:
					break
				chunks.append(chunk)
				size += len(chunk)
			body = b"".join(chunks)
	except urllib.error.HTTPError as exc:
		code = int(exc.code or 0)
		try:
			exc.close()
		except Exception:
			pass
		if code in (401, 403, 429):
			raise FetchError(f"http_{code}") from None
		if 500 <= code <= 599:
			raise FetchError("http_5xx") from None
		raise FetchError(f"http_{code}") from None
	except (urllib.error.URLError, OSError, ValueError, ssl.SSLError, http.client.HTTPException):
		# HTTPException covers a body cut off mid-read (IncompleteRead). A
		# socket timeout that fires at the overall deadline is a deadline stop.
		raise FetchError("deadline" if time.monotonic() >= deadline else "network") from None
	if len(body) > MAX_BODY_BYTES:
		raise FetchError("bad_json")
	try:
		return json.loads(body.decode("utf-8"), parse_float=Decimal)
	except (ValueError, UnicodeDecodeError, RecursionError):
		raise FetchError("bad_json") from None


def _tg_helpers_path() -> Path:
	return Path(__file__).resolve().parent / "tg_helpers.sh"


def send_report(text: str, timeout: float = SEND_TIMEOUT_SECS) -> str:
	"""Send through tg_send_report_msg; return the message_id or "" (no-op fallback)."""
	helper = _tg_helpers_path()
	if not helper.is_file():
		return ""
	# Names first: an excluded variable's value is never read (D4).
	child_env = {name: os.environ.get(name, "") for name in list(os.environ) if name not in SECRET_ENV_NAMES}
	try:
		proc = subprocess.run(
			["bash", "-c", 'source "$1" && tg_send_report_msg "$2"', "_", str(helper), text],
			env=child_env,
			stdout=subprocess.PIPE,
			stdin=subprocess.DEVNULL,
			# stderr is inherited: the helper's `::warning::Telegram ...` lines
			# name the failure cause and never carry the bot token or the key.
			timeout=max(SEND_MIN_TIMEOUT_SECS, min(SEND_TIMEOUT_SECS, timeout)),
			text=True,
			check=False,
		)
	except (OSError, subprocess.SubprocessError, ValueError):
		return ""
	if proc.returncode != 0:
		return ""
	msg_id = (proc.stdout or "").strip()
	return msg_id if re.fullmatch(r"-?\d{1,20}", msg_id) else ""


def _write_outputs(outputs: dict) -> None:
	path = os.environ.get("GITHUB_OUTPUT") or ""
	if not path:
		return
	try:
		with open(path, "a", encoding="utf-8") as handle:
			for name, value in outputs.items():
				handle.write(f"{name}={value}\n")
	except OSError:
		print(f"{LOG_PREFIX} output_write_failed=true", flush=True)


def _marker_dir() -> Path:
	configured = _env("OPENROUTER_SPEND_ALERT_MARKER_DIR")
	if configured:
		return Path(configured)
	return Path(os.environ.get("RUNNER_TEMP") or tempfile.gettempdir()) / "openrouter-spend-alert"


def _write_marker(check: str) -> None:
	try:
		directory = _marker_dir()
		directory.mkdir(parents=True, exist_ok=True)
		(directory / f"{check}-sent").write_text(dt.datetime.now(tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") + "\n", encoding="utf-8")
	except OSError:
		print(f"{LOG_PREFIX} check={check} marker_write_failed=true", flush=True)


# ---------------------------------------------------------------- subcommands


def cmd_slot() -> None:
	cfg = _config()
	now = _now_utc()
	outputs = {"today_due": "false", "models_due": "false", "date": now.strftime("%Y-%m-%d")}
	try:
		blocked = ""
		if not cfg["enabled"]:
			blocked = "disabled"
		elif _alert_silent():
			blocked = "alert_silent"
		elif not _telegram_configured():
			blocked = "telegram_not_configured"
		if blocked:
			for check in CHECKS:
				log_line(check, "skipped", blocked)
			return
		for check, hour in (("today", cfg["min_hour"]), ("models", cfg["model_hour"])):
			if now.hour >= hour:
				outputs[f"{check}_due"] = "true"
			else:
				log_line(check, "skipped", "before_hour")
	finally:
		_write_outputs(outputs)


class _Run:
	"""One `run` tick: at most one /keys call and one /activity call."""

	def __init__(self, cfg: dict, key: str, run_date: dt.date, outputs: dict):
		self.cfg = cfg
		self.key = key
		self.run_date = run_date
		self.outputs = outputs
		self.deadline = time.monotonic() + OVERALL_DEADLINE_SECS
		self._activity_fetched = False
		self._activity_rows: list[dict] | None = None
		self._activity_error = ""
		self._send_attempted = False

	def activity(self) -> tuple[list[dict] | None, str]:
		if not self._activity_fetched:
			self._activity_fetched = True
			try:
				self._activity_rows = parse_activity(_http_get_json(ACTIVITY_URL, self.key, self.deadline))
			except FetchError as exc:
				self._activity_error = exc.reason
			except ValueError:
				self._activity_error = "bad_json"
		return self._activity_rows, self._activity_error

	def _send_budget(self) -> float:
		return max(SEND_MIN_TIMEOUT_SECS, self.deadline - time.monotonic())

	def _send_deadline_passed(self) -> bool:
		# The first send of a tick always starts, even when the fetches used
		# the whole 30 s (a timed-out /activity still leaves the fallback
		# alert to deliver). Only a second send is held back once the deadline
		# has passed: each send must outlive curl's 30 s, so it would add
		# another 31 s. The skipped alert writes no marker and is retried on
		# the next tick, so a tick spends at most one send past the deadline.
		return self._send_attempted and time.monotonic() >= self.deadline

	def today(self) -> None:
		cfg = self.cfg
		try:
			raw = _http_get_json(KEYS_URL, self.key, self.deadline)
			keys = parse_keys(raw)
			truncated = len(_data_list(raw)) >= KEYS_PAGE_SIZE
		except FetchError as exc:
			log_line("today", "error", exc.reason)
			return
		except ValueError:
			log_line("today", "error", "bad_json")
			return
		if truncated:
			# One page only (two-call budget): the total may be understated.
			print(f"{LOG_PREFIX} check=today keys_truncated=true keys_page_size={KEYS_PAGE_SIZE}", flush=True)
		today_usd = sum((usd for _, usd in keys), Decimal(0))
		if today_usd < cfg["min_usd"]:
			# D2: below the floor no threshold can fire, so /activity is not fetched.
			log_line("today", "below_threshold", "below_floor", today_usd=today_usd)
			return
		rows, error = self.activity()
		if rows is None:
			# The fallback threshold still applies; the fetch failure stays visible.
			print(f"{LOG_PREFIX} check=today baseline_error={error or 'network'}", flush=True)
		baseline, baseline_days = (None, 0) if rows is None else account_baseline(rows, self.run_date, cfg["days"])
		fire, reason, threshold = evaluate_today(today_usd, baseline, cfg["min_usd"], cfg["ratio"])
		ratio = today_usd / baseline if baseline is not None and baseline > 0 else "na"
		baseline_log = baseline if baseline is not None else "na"
		if not fire:
			log_line("today", "below_threshold", reason, today_usd=today_usd, baseline_usd=baseline_log, ratio=ratio)
			return
		if self._send_deadline_passed():
			log_line("today", "error", "deadline", today_usd=today_usd, baseline_usd=baseline_log, ratio=ratio)
			return
		text = format_today_message(self.run_date.isoformat(), today_usd, baseline, baseline_days, threshold, cfg, keys, truncated)
		self._send_attempted = True
		if not send_report(text, timeout=self._send_budget()):
			log_line("today", "error", "telegram_failed", today_usd=today_usd, baseline_usd=baseline_log, ratio=ratio)
			return
		self.outputs["today_sent"] = "true"
		_write_marker("today")
		log_line("today", "sent", reason, today_usd=today_usd, baseline_usd=baseline_log, ratio=ratio)

	def models(self) -> None:
		cfg = self.cfg
		rows, error = self.activity()
		if rows is None:
			log_line("models", "error", error or "network")
			return
		yesterday = self.run_date - dt.timedelta(days=1)
		flagged = flag_models(rows, yesterday, cfg["days"], cfg["min_usd"], cfg["ratio"])
		if flagged is None:
			log_line("models", "skipped", "activity_lag")
			return
		if not flagged:
			# D3: the day's answer is final; the marker stops refetching /activity.
			self.outputs["models_done"] = "true"
			_write_marker("models")
			log_line("models", "below_threshold", "no_model_flagged")
			return
		if self._send_deadline_passed():
			log_line("models", "error", "deadline", flagged=len(flagged))
			return
		self._send_attempted = True
		if not send_report(format_models_message(yesterday.isoformat(), flagged, cfg), timeout=self._send_budget()):
			log_line("models", "error", "telegram_failed", flagged=len(flagged))
			return
		self.outputs["models_sent"] = "true"
		self.outputs["models_done"] = "true"
		_write_marker("models")
		log_line("models", "sent", "model_flagged", flagged=len(flagged))


def _run_date() -> dt.date:
	raw = _env("OPENROUTER_SPEND_ALERT_DATE")
	if _DATE_RE.match(raw):
		try:
			return dt.date.fromisoformat(raw)
		except ValueError:
			pass
	return _now_utc().date()


def cmd_run() -> None:
	outputs = {"today_sent": "false", "models_sent": "false", "models_done": "false"}
	try:
		cfg = _config()
		due = {
			"today": _env("OPENROUTER_SPEND_ALERT_TODAY_DUE") == "true",
			"models": _env("OPENROUTER_SPEND_ALERT_MODELS_DUE") == "true",
		}
		if not cfg["enabled"]:
			for check in CHECKS:
				log_line(check, "skipped", "disabled")
			return
		if _alert_silent():
			for check in CHECKS:
				log_line(check, "skipped", "alert_silent")
			return
		for check in CHECKS:
			if not due[check]:
				log_line(check, "skipped", "already_sent_or_not_due")
		if not any(due.values()):
			return
		key = (os.environ.get("OPENROUTER_MGMT_KEY") or "").strip()
		if not key:
			for check in CHECKS:
				if due[check]:
					log_line(check, "skipped", "secret_missing")
			return
		tick = _Run(cfg, key, _run_date(), outputs)
		for check in CHECKS:
			if not due[check]:
				continue
			try:
				getattr(tick, check)()
			except Exception:
				log_line(check, "error", "internal")
	finally:
		_write_outputs(outputs)


def main(argv: list[str] | None = None) -> int:
	args = sys.argv[1:] if argv is None else argv
	command = args[0] if args else ""
	try:
		if command == "slot":
			cmd_slot()
		elif command == "run":
			cmd_run()
	except Exception:
		for check in CHECKS:
			log_line(check, "error", "internal")
	return 0


if __name__ == "__main__":
	sys.exit(main())
