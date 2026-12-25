"""Telegram reader core (#11431): copies the alert bots' messages, as the owner
received them, into the private alert inbox through the alert relay.

This module never imports Telethon; the adapter in telegram_reader_telethon.py
does, so the tests run without it. The reader is read-only: it only resolves
the allow-listed bot chats and reads their history. It never writes to
Telegram, never acknowledges messages (the owner's unread state is
unchanged) and never subscribes to account-wide updates.

Each poll, per allow-listed bot:
1. GET <relay>/reader/cursor?bot=<id> (the last message id already captured).
2. Read the messages after the cursor, oldest first, at most
   MAX_MESSAGES_PER_POLL; with no cursor, those of the last
   TG_READER_BACKFILL_HOURS. Messages younger than SETTLE_SECONDS wait for the
   next poll, so the relay's own capture (made right after Telegram answers
   the send) is always stored first.
3. POST <relay>/reader/capture for each message the bot sent with text; the
   relay deduplicates against its own captures and answers `duplicate` or
   `reader_only`. The owner's own messages, messages without text and
   messages older than MAX_MESSAGE_AGE_SECONDS are skipped (the
   last are logged as `skipped_too_old`).
4. POST <relay>/reader/cursor with the highest id reached before the first
   failed capture (the relay only moves it forward).

Log lines: `TG_READER outcome=<token> chat=<bot_id|none> count=<n>`. They
never carry message text, the session, the API hash, the reader token, the
bot token or the relay URL.
"""

from __future__ import annotations

import asyncio
import http.client
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional, Protocol, Sequence


LOG_PREFIX = "TG_READER"
DEFAULT_RELAY_URL = "https://alert-relay.shubhodeep.workers.dev"
DEFAULT_POLL_SECONDS = 60
MIN_POLL_SECONDS = 10
MAX_POLL_SECONDS = 3600
DEFAULT_BACKFILL_HOURS = 48
# At least 1 h: with 0 the first query would start at "now", every message it
# returns would still be inside the settle window, and no cursor would ever be set.
MIN_BACKFILL_HOURS = 1
# Below the relay's minimum dedup retention (61 h), so a backfilled message
# still finds the relay's own capture.
MAX_BACKFILL_HOURS = 60
MAX_ALLOWLIST = 50
MAX_MESSAGES_PER_POLL = 200
SETTLE_SECONDS = 30
# Just under the relay's 30-day date validator (READER_MAX_AGE_SECONDS), so a
# reader that resumes after a long gap (auth_failed idle, outage) still sends
# every message after its cursor; only older messages, which the relay would
# refuse and so stall the chat, are skipped and logged as `skipped_too_old`.
# A resumed message older than the relay's dedup retention (61 h minimum) may
# have lost its relay dedup entry and then shows up as a false `reader_only`:
# a recoverable duplicate, unlike a silently lost alert. The first-start
# backfill stays below the retention (MAX_BACKFILL_HOURS).
MAX_MESSAGE_AGE_SECONDS = 29 * 24 * 3600
RELAY_TIMEOUT = 10
ALERT_TIMEOUT = 5
ALERT_SOURCE = "shubhodeep1/coding-workflows/telegram-reader"
ALERT_LEVEL = "CRITICAL"
ALERT_TEXT = (
	"🚨 CRITICAL Telegram reader: the user session is no longer authorised (auth_failed). "
	"The reader stopped polling, so relay misses are not detected. "
	"Run tools/telegram-reader/login.py and update TG_READER_SESSION on the telegram-reader app."
)
TELEGRAM_API = "https://api.telegram.org"

_CHAT_ID_RE = re.compile(r"^[0-9]{1,20}$")
_API_HASH_RE = re.compile(r"^[0-9a-f]{32}$")
_INT_RE = re.compile(r"^[0-9]{1,6}$")
_OUTCOME_RE = re.compile(r"^[a-z_]{1,32}$")

LogFn = Callable[[str], None]


def default_log(line: str) -> None:
	print(line, file=sys.stdout, flush=True)


def log_event(log: LogFn, outcome: str, chat: str = "none", count: int = 0) -> None:
	"""One fixed-format line; chat is a digit string or "none", never free text."""
	safe_outcome = outcome if _OUTCOME_RE.match(outcome) else "unknown"
	safe_chat = chat if _CHAT_ID_RE.match(chat) else "none"
	log(f"{LOG_PREFIX} outcome={safe_outcome} chat={safe_chat} count={int(count)}")


class ReaderAuthError(Exception):
	"""The session is revoked, expired or not authorised. Carries no detail."""


@dataclass(frozen=True)
class Msg:
	id: int
	date_unix: int
	text: str
	outgoing: bool


@dataclass(frozen=True)
class Config:
	session: str = field(repr=False)
	api_id: int
	api_hash: str = field(repr=False)
	chat_ids: tuple[str, ...]
	reader_token: str = field(repr=False)
	poll_seconds: int = DEFAULT_POLL_SECONDS
	backfill_hours: int = DEFAULT_BACKFILL_HOURS
	relay_url: str = DEFAULT_RELAY_URL
	bot_secret: str = field(default="", repr=False)
	admin_chat_id: str = field(default="", repr=False)


def _bounded_int(raw: Optional[str], default: int, low: int, high: int) -> int:
	value = (raw or "").strip()
	if not _INT_RE.match(value):
		return default
	return max(low, min(high, int(value)))


def parse_allowlist(raw: Optional[str]) -> Optional[tuple[str, ...]]:
	"""Comma-separated bot user ids; any bad entry or an empty list is None (fail closed)."""
	if raw is None:
		return None
	parts = [part.strip() for part in raw.split(",")]
	if not parts or any(not _CHAT_ID_RE.match(part) for part in parts):
		return None
	unique = tuple(dict.fromkeys(parts))
	if not unique or len(unique) > MAX_ALLOWLIST:
		return None
	return unique


def config_from_env(environ: Mapping[str, str]) -> tuple[Optional[Config], str]:
	"""Return (config, "ok") or (None, "config_invalid" | "allowlist_invalid"). Values are never echoed."""
	session = environ.get("TG_READER_SESSION", "").strip()
	api_id_raw = environ.get("TG_READER_API_ID", "").strip()
	api_hash = environ.get("TG_READER_API_HASH", "").strip()
	token = environ.get("ALERT_READER_TOKEN", "").strip()
	relay_url = (environ.get("ALERT_RELAY_URL", "").strip() or DEFAULT_RELAY_URL).rstrip("/")
	if not session or not token or not re.match(r"^[0-9]{1,12}$", api_id_raw) or int(api_id_raw) <= 0 or not _API_HASH_RE.match(api_hash):
		return None, "config_invalid"
	parsed_url = urllib.parse.urlsplit(relay_url)
	if parsed_url.scheme != "https" or not parsed_url.netloc:
		return None, "config_invalid"
	chats = parse_allowlist(environ.get("TG_READER_CHAT_ALLOWLIST"))
	if chats is None:
		return None, "allowlist_invalid"
	return (
		Config(
			session=session,
			api_id=int(api_id_raw),
			api_hash=api_hash,
			chat_ids=chats,
			reader_token=token,
			poll_seconds=_bounded_int(environ.get("TG_READER_POLL_SECONDS"), DEFAULT_POLL_SECONDS, MIN_POLL_SECONDS, MAX_POLL_SECONDS),
			backfill_hours=_bounded_int(environ.get("TG_READER_BACKFILL_HOURS"), DEFAULT_BACKFILL_HOURS, MIN_BACKFILL_HOURS, MAX_BACKFILL_HOURS),
			relay_url=relay_url,
			bot_secret=environ.get("TG_BOT_SECRET", "").strip(),
			admin_chat_id=environ.get("TG_ADMIN_CHAT_ID", "").strip(),
		),
		"ok",
	)


class ReaderClient(Protocol):
	"""The Telegram seam: the Telethon adapter in production, a fake in tests."""

	async def connect(self) -> None: ...

	async def is_authorized(self) -> bool: ...

	async def resolve_peers(self, ids: Sequence[str]) -> dict[str, Any]: ...

	async def messages_after(self, peer: Any, min_id: int, since_unix: Optional[int], limit: int) -> list[Msg]: ...

	async def disconnect(self) -> None: ...


class _RefuseRedirect(urllib.request.HTTPRedirectHandler):
	"""Never follow a redirect: the reader token and bot token must not move to another host."""

	def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
		return None


def _default_opener(request: urllib.request.Request, timeout: float) -> Any:
	return urllib.request.build_opener(_RefuseRedirect()).open(request, timeout=timeout)


@dataclass(frozen=True)
class CaptureResult:
	status: Optional[int]
	outcome: str


class RelayApi:
	"""The relay's /reader/* routes. Network errors give None; nothing here logs."""

	def __init__(self, base_url: str, token: str, *, opener: Optional[Callable[..., Any]] = None, timeout: float = RELAY_TIMEOUT):
		self.base_url = base_url.rstrip("/")
		self._token = token
		self._open = opener or _default_opener
		self.timeout = timeout

	def _request(self, method: str, path: str, body: Optional[dict[str, Any]] = None) -> Optional[tuple[int, Any]]:
		data = json.dumps(body).encode("utf-8") if body is not None else None
		headers = {"Authorization": f"Bearer {self._token}", "Accept": "application/json", "User-Agent": "telegram-reader"}
		if data is not None:
			headers["Content-Type"] = "application/json"
		request = urllib.request.Request(f"{self.base_url}{path}", data=data, method=method, headers=headers)
		try:
			with self._open(request, timeout=self.timeout) as response:
				status = getattr(response, "status", None)
				if status is None:
					status = response.getcode()
				raw = response.read(64 * 1024)
		except urllib.error.HTTPError as exc:
			try:
				return int(exc.code), None
			finally:
				exc.close()
		except (urllib.error.URLError, http.client.HTTPException, OSError, TimeoutError, ValueError):
			return None
		try:
			payload = json.loads(raw.decode("utf-8"))
		except (ValueError, UnicodeDecodeError, AttributeError):
			payload = None
		return int(status), payload

	def get_cursor(self, bot_id: str) -> Optional[int]:
		answer = self._request("GET", f"/reader/cursor?bot={urllib.parse.quote(bot_id, safe='')}")
		if answer is None or answer[0] != 200 or not isinstance(answer[1], dict):
			return None
		value = answer[1].get("cursor")
		if isinstance(value, bool) or not isinstance(value, int) or value < 0:
			return None
		return value

	def capture(self, bot_id: str, msg: Msg) -> CaptureResult:
		answer = self._request("POST", "/reader/capture", {"bot_id": bot_id, "message_id": msg.id, "date": msg.date_unix, "text": msg.text})
		if answer is None:
			return CaptureResult(None, "")
		status, payload = answer
		outcome = payload.get("outcome") if isinstance(payload, dict) else None
		return CaptureResult(status, outcome if outcome in ("duplicate", "reader_only") else "")

	def advance_cursor(self, bot_id: str, message_id: int) -> bool:
		answer = self._request("POST", "/reader/cursor", {"bot_id": bot_id, "message_id": message_id})
		return answer is not None and answer[0] == 200


async def poll_chat(client: ReaderClient, relay: Any, bot_id: str, peer: Any, now: float, backfill_hours: int, log: LogFn = default_log) -> str:
	"""Poll one allow-listed chat once; returns the logged outcome."""
	cursor = await asyncio.to_thread(relay.get_cursor, bot_id)
	if cursor is None:
		log_event(log, "capture_failed", bot_id, 0)
		return "capture_failed"
	since = int(now) - backfill_hours * 3600 if cursor == 0 else None
	messages = await client.messages_after(peer, cursor, since, MAX_MESSAGES_PER_POLL)
	settle_limit = now - SETTLE_SECONDS
	oldest_allowed = now - MAX_MESSAGE_AGE_SECONDS
	advance_to = cursor
	captured = 0
	duplicates = 0
	too_old = 0
	failed = False
	for msg in sorted(messages, key=lambda item: item.id):
		if msg.id <= cursor:
			continue
		if since is not None and msg.date_unix < since:
			# Defence in depth: a backfill never reaches before its window.
			advance_to = msg.id
			continue
		if msg.date_unix > settle_limit:
			break
		if msg.outgoing or not msg.text or msg.date_unix <= 0:
			advance_to = msg.id
			continue
		if msg.date_unix < oldest_allowed:
			# The relay refuses it; skipped, but counted so the loss is visible.
			too_old += 1
			advance_to = msg.id
			continue
		result = await asyncio.to_thread(relay.capture, bot_id, msg)
		if result.status is None or not 200 <= result.status < 300:
			failed = True
			break
		if result.outcome == "duplicate":
			duplicates += 1
		else:
			captured += 1
		advance_to = msg.id
	if advance_to > cursor and not await asyncio.to_thread(relay.advance_cursor, bot_id, advance_to):
		failed = True
	if too_old:
		log_event(log, "skipped_too_old", bot_id, too_old)
	if failed:
		log_event(log, "capture_failed", bot_id, captured + duplicates)
		return "capture_failed"
	if captured:
		log_event(log, "captured", bot_id, captured)
		return "captured"
	if duplicates:
		log_event(log, "duplicate", bot_id, duplicates)
		return "duplicate"
	log_event(log, "polled", bot_id, 0)
	return "polled"


def _post(url: str, body: dict[str, Any], headers: dict[str, str], opener: Callable[..., Any], timeout: float) -> tuple[Optional[int], bool]:
	"""POST JSON; returns (status, relay_marked). (None, False) on a network error."""
	data = json.dumps(body).encode("utf-8")
	request = urllib.request.Request(url, data=data, method="POST", headers={"Accept": "application/json", "User-Agent": "telegram-reader", **headers, "Content-Type": "application/json"})
	try:
		with opener(request, timeout=timeout) as response:
			marker = response.headers.get("X-Alert-Relay") if getattr(response, "headers", None) is not None else None
			status = getattr(response, "status", None)
			if status is None:
				status = response.getcode()
			try:
				response.read(64 * 1024)
			except (http.client.HTTPException, OSError):
				pass
			return int(status), isinstance(marker, str) and marker.strip() == "1"
	except urllib.error.HTTPError as exc:
		try:
			marker = exc.headers.get("X-Alert-Relay") if exc.headers is not None else None
			return int(exc.code), isinstance(marker, str) and marker.strip() == "1"
		finally:
			exc.close()
	except (urllib.error.URLError, http.client.HTTPException, OSError, TimeoutError, ValueError):
		return None, False


def send_reader_down_alert(config: Config, log: LogFn = default_log, *, opener: Optional[Callable[..., Any]] = None) -> bool:
	"""One CRITICAL alert through the relay (the sender contract of tools/alert-relay),
	falling back to api.telegram.org when the relay's reply is not final."""
	if not config.bot_secret or not config.admin_chat_id:
		log_event(log, "alert_skipped")
		return False
	open_fn = opener or _default_opener
	body = {"chat_id": config.admin_chat_id, "text": ALERT_TEXT, "disable_web_page_preview": True}
	status: Optional[int] = None
	if config.relay_url.startswith("https://"):
		relay_status, marked = _post(
			f"{config.relay_url}/bot{config.bot_secret}/sendMessage",
			body,
			{"X-Alert-Source": ALERT_SOURCE, "X-Alert-Level": ALERT_LEVEL},
			open_fn,
			ALERT_TIMEOUT,
		)
		if marked:
			status = relay_status
	if status is None:
		status, _ = _post(f"{TELEGRAM_API}/bot{config.bot_secret}/sendMessage", body, {}, open_fn, ALERT_TIMEOUT)
	sent = status is not None and 200 <= status < 300
	log_event(log, "alert_sent" if sent else "alert_failed", "none", 1 if sent else 0)
	return sent


async def _wait(stop_event: asyncio.Event, seconds: float) -> None:
	try:
		await asyncio.wait_for(stop_event.wait(), timeout=seconds)
	except asyncio.TimeoutError:
		pass


async def run_loop(
	config: Config,
	client: ReaderClient,
	relay: Any,
	stop_event: asyncio.Event,
	*,
	clock: Callable[[], float] = time.time,
	log: LogFn = default_log,
	alert: Callable[[Config, LogFn], Any] = send_reader_down_alert,
) -> str:
	"""Poll until stop_event is set. Returns "stopped", or "auth_failed" after
	the one alert and a wait for stop_event (no polling, no restart loop)."""
	allowed = set(config.chat_ids)
	try:
		await client.connect()
		if not await client.is_authorized():
			raise ReaderAuthError()
		peers: dict[str, Any] = {}
		while not stop_event.is_set():
			missing = [chat for chat in config.chat_ids if chat not in peers]
			if missing:
				try:
					resolved = await client.resolve_peers(missing)
				except ReaderAuthError:
					raise
				except Exception:
					resolved = {}
				for chat in missing:
					if chat in resolved and chat in allowed:
						peers[chat] = resolved[chat]
					else:
						log_event(log, "peer_unresolved", chat, 0)
			for chat in config.chat_ids:
				if stop_event.is_set():
					break
				if chat not in peers:
					continue
				try:
					await poll_chat(client, relay, chat, peers[chat], clock(), config.backfill_hours, log)
				except ReaderAuthError:
					raise
				except Exception:
					# Never log the exception: it can carry message or account details.
					log_event(log, "poll_error", chat, 0)
			if not stop_event.is_set():
				await _wait(stop_event, config.poll_seconds)
		return "stopped"
	except ReaderAuthError:
		log_event(log, "auth_failed")
		try:
			await asyncio.to_thread(alert, config, log)
		except Exception:
			log_event(log, "alert_failed")
		await stop_event.wait()
		return "auth_failed"
	finally:
		try:
			await client.disconnect()
		except Exception:
			pass
