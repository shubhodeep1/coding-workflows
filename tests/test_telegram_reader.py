"""Tests for tools/telegram-reader (#11431): config, allow-list filtering,
cursor resume, dedup outcomes, auth_failed handling, the read-only scan and
log privacy. No network and no Telethon: a fake client and a fake relay
stand in for both."""

from __future__ import annotations

import asyncio
import io
import json
import re
import sys
import types
import urllib.error
from pathlib import Path
from typing import Any, Optional

import pytest

ROOT = Path(__file__).resolve().parent.parent
READER_ROOT = ROOT / "tools" / "telegram-reader"
if str(READER_ROOT) not in sys.path:
	sys.path.insert(0, str(READER_ROOT))

import telegram_reader as tr  # noqa: E402
import telegram_reader_main as trm  # noqa: E402

NOW = 1_800_000_000.0
BOT = "777000111"
OTHER_BOT = "888000222"
UNLISTED = "999000333"
SESSION = "1BVtsOKABu_secret_session_string_value"
API_HASH = "0123456789abcdef0123456789abcdef"
READER_TOKEN = "reader-shared-secret-value"
BOT_SECRET = "123456:AAH_bot_secret_token_part_xyz"
SECRET_TEXT = "private alert body 42"

BASE_ENV = {
	"TG_READER_SESSION": SESSION,
	"TG_READER_API_ID": "12345",
	"TG_READER_API_HASH": API_HASH,
	"TG_READER_CHAT_ALLOWLIST": f"{BOT},{OTHER_BOT}",
	"ALERT_READER_TOKEN": READER_TOKEN,
}


def make_config(**overrides: Any) -> tr.Config:
	config, reason = tr.config_from_env({**BASE_ENV, **overrides})
	assert config is not None, reason
	return config


def msg(message_id: int, age: float = 120, text: str = "alert text", outgoing: bool = False) -> tr.Msg:
	return tr.Msg(id=message_id, date_unix=int(NOW - age), text=text, outgoing=outgoing)


class FakeClient:
	def __init__(self, messages: Optional[dict[str, list[tr.Msg]]] = None, *, authorized: bool = True, unresolved: tuple[str, ...] = ()):
		self.messages = messages or {}
		self.authorized = authorized
		self.unresolved = set(unresolved)
		self.read_calls: list[tuple[str, int, Optional[int], int]] = []
		self.resolve_calls: list[list[str]] = []
		self.connected = False
		self.disconnected = False
		self.raise_on_read: Optional[BaseException] = None
		self.on_read = None

	async def connect(self) -> None:
		self.connected = True

	async def is_authorized(self) -> bool:
		return self.authorized

	async def resolve_peers(self, ids):
		self.resolve_calls.append(list(ids))
		return {chat: f"peer-{chat}" for chat in ids if chat not in self.unresolved}

	async def messages_after(self, peer, min_id, since_unix, limit):
		chat = peer.removeprefix("peer-")
		self.read_calls.append((chat, min_id, since_unix, limit))
		if self.on_read is not None:
			self.on_read()
		if self.raise_on_read is not None:
			raise self.raise_on_read
		return [m for m in self.messages.get(chat, []) if m.id > min_id and (since_unix is None or m.date_unix >= since_unix)]

	async def disconnect(self) -> None:
		self.disconnected = True


class FakeRelay:
	def __init__(self, cursors: Optional[dict[str, int]] = None, *, outcome: str = "reader_only", fail_ids: tuple[int, ...] = (), cursor_ok: bool = True, cursor_down: bool = False):
		self.cursors = dict(cursors or {})
		self.outcome = outcome
		self.fail_ids = set(fail_ids)
		self.cursor_ok = cursor_ok
		self.cursor_down = cursor_down
		self.captures: list[tuple[str, int]] = []
		self.advances: list[tuple[str, int]] = []

	def get_cursor(self, bot_id):
		if self.cursor_down:
			return None
		return self.cursors.get(bot_id, 0)

	def capture(self, bot_id, message):
		self.captures.append((bot_id, message.id))
		if message.id in self.fail_ids:
			return tr.CaptureResult(503, "")
		return tr.CaptureResult(202 if self.outcome == "reader_only" else 200, self.outcome)

	def advance_cursor(self, bot_id, message_id):
		self.advances.append((bot_id, message_id))
		if self.cursor_ok:
			self.cursors[bot_id] = max(self.cursors.get(bot_id, 0), message_id)
		return self.cursor_ok


def poll(client: FakeClient, relay: FakeRelay, bot: str = BOT, backfill_hours: int = 48) -> tuple[str, list[str]]:
	lines: list[str] = []
	outcome = asyncio.run(tr.poll_chat(client, relay, bot, f"peer-{bot}", NOW, backfill_hours, lines.append))
	return outcome, lines


# --- config ---------------------------------------------------------------


def test_config_defaults_and_clamping():
	config = make_config()
	assert config.chat_ids == (BOT, OTHER_BOT)
	assert config.poll_seconds == 60
	assert config.backfill_hours == 48
	assert config.relay_url == tr.DEFAULT_RELAY_URL
	assert make_config(TG_READER_POLL_SECONDS="1").poll_seconds == 10
	assert make_config(TG_READER_POLL_SECONDS="999999").poll_seconds == 3600
	assert make_config(TG_READER_POLL_SECONDS="abc").poll_seconds == 60
	assert make_config(TG_READER_BACKFILL_HOURS="500").backfill_hours == 60
	assert make_config(TG_READER_BACKFILL_HOURS="-1").backfill_hours == 48
	assert make_config(TG_READER_BACKFILL_HOURS="0").backfill_hours == 1
	assert SESSION not in repr(config) and API_HASH not in repr(config) and READER_TOKEN not in repr(config)


@pytest.mark.parametrize(
	"allowlist",
	["", " ", f"{BOT},abc", f"{BOT},,{OTHER_BOT}", "-100123", ",".join(str(1000 + i) for i in range(51)), "1" * 21],
)
def test_invalid_allowlist_fails_closed(allowlist):
	config, reason = tr.config_from_env({**BASE_ENV, "TG_READER_CHAT_ALLOWLIST": allowlist})
	assert config is None and reason == "allowlist_invalid"


@pytest.mark.parametrize(
	"overrides",
	[
		{"TG_READER_SESSION": ""},
		{"TG_READER_API_ID": "0"},
		{"TG_READER_API_ID": "x"},
		{"TG_READER_API_HASH": "XYZ"},
		{"ALERT_READER_TOKEN": ""},
		{"ALERT_RELAY_URL": "http://alert-relay.example"},
		{"ALERT_RELAY_URL": "off"},
	],
)
def test_invalid_config_fails_closed(overrides):
	config, reason = tr.config_from_env({**BASE_ENV, **overrides})
	assert config is None and reason == "config_invalid"


# --- poll_chat ------------------------------------------------------------


def test_cursor_resume_uses_min_id_and_no_backfill():
	client = FakeClient({BOT: [msg(10), msg(11), msg(12)]})
	relay = FakeRelay({BOT: 10})
	outcome, lines = poll(client, relay)
	assert client.read_calls == [(BOT, 10, None, tr.MAX_MESSAGES_PER_POLL)]
	assert relay.captures == [(BOT, 11), (BOT, 12)]
	assert relay.advances == [(BOT, 12)]
	assert outcome == "captured"
	assert lines == [f"TG_READER outcome=captured chat={BOT} count=2"]


def test_first_start_backfills_the_configured_window():
	client = FakeClient({BOT: [msg(1, age=49 * 3600), msg(2, age=47 * 3600)]})
	relay = FakeRelay()
	poll(client, relay)
	assert client.read_calls[0][1:3] == (0, int(NOW) - 48 * 3600)
	assert relay.captures == [(BOT, 2)]


def test_cursor_advances_only_after_2xx_and_stops_at_first_failure():
	client = FakeClient({BOT: [msg(5), msg(6), msg(7)]})
	relay = FakeRelay({BOT: 4}, fail_ids=(6,))
	outcome, lines = poll(client, relay)
	assert relay.captures == [(BOT, 5), (BOT, 6)]
	assert relay.advances == [(BOT, 5)]
	assert outcome == "capture_failed"
	assert lines == [f"TG_READER outcome=capture_failed chat={BOT} count=1"]


def test_first_failure_leaves_the_cursor_untouched():
	client = FakeClient({BOT: [msg(5)]})
	relay = FakeRelay({BOT: 4}, fail_ids=(5,))
	poll(client, relay)
	assert relay.advances == []


def test_cursor_read_failure_skips_the_chat():
	client = FakeClient({BOT: [msg(5)]})
	relay = FakeRelay(cursor_down=True)
	outcome, lines = poll(client, relay)
	assert outcome == "capture_failed"
	assert client.read_calls == [] and relay.captures == []
	assert lines == [f"TG_READER outcome=capture_failed chat={BOT} count=0"]


def test_outgoing_and_empty_messages_are_skipped_but_advance_the_cursor():
	client = FakeClient({BOT: [msg(5, outgoing=True), msg(6, text=""), msg(7, age=30 * 24 * 3600)]})
	relay = FakeRelay({BOT: 4})
	outcome, lines = poll(client, relay)
	assert relay.captures == []
	assert relay.advances == [(BOT, 7)]
	assert lines == [f"TG_READER outcome=skipped_too_old chat={BOT} count=1", f"TG_READER outcome=polled chat={BOT} count=0"]


def test_resume_after_a_long_gap_still_sends_messages_older_than_the_backfill():
	client = FakeClient({BOT: [msg(5, age=10 * 24 * 3600), msg(6, age=72 * 3600)]})
	relay = FakeRelay({BOT: 4})
	outcome, lines = poll(client, relay)
	assert relay.captures == [(BOT, 5), (BOT, 6)]
	assert relay.advances == [(BOT, 6)]
	assert outcome == "captured"
	assert lines == [f"TG_READER outcome=captured chat={BOT} count=2"]


def test_reader_age_bound_stays_below_the_relay_date_validator():
	# A message the relay refuses (400) stops poll_chat at that message, so the chat's cursor would never move again.
	index_ts = (ROOT / "tools" / "alert-relay" / "src" / "index.ts").read_text(encoding="utf-8")
	match = re.search(r"READER_MAX_AGE_SECONDS = (\d+) \* 24 \* 3600;", index_ts)
	assert match is not None
	assert tr.MAX_MESSAGE_AGE_SECONDS < int(match.group(1)) * 24 * 3600


def test_settle_window_leaves_recent_messages_for_the_next_poll():
	client = FakeClient({BOT: [msg(5, age=60), msg(6, age=10), msg(7, age=100)]})
	relay = FakeRelay({BOT: 4})
	poll(client, relay)
	assert relay.captures == [(BOT, 5)]
	assert relay.advances == [(BOT, 5)]


def test_duplicate_outcome_and_no_text_in_logs():
	client = FakeClient({BOT: [msg(5, text=SECRET_TEXT)]})
	relay = FakeRelay({BOT: 4}, outcome="duplicate")
	outcome, lines = poll(client, relay)
	assert outcome == "duplicate"
	assert lines == [f"TG_READER outcome=duplicate chat={BOT} count=1"]
	assert all(SECRET_TEXT not in line for line in lines)


def test_failed_cursor_advance_is_reported():
	client = FakeClient({BOT: [msg(5)]})
	relay = FakeRelay({BOT: 4}, cursor_ok=False)
	outcome, _ = poll(client, relay)
	assert outcome == "capture_failed"


# --- run_loop -------------------------------------------------------------


def run(config, client, relay, *, stop_after_polls: int = 1, alert=None):
	lines: list[str] = []
	alerts: list[str] = []

	async def go():
		stop = asyncio.Event()
		polls = {"n": 0}

		def on_read():
			polls["n"] += 1
			if polls["n"] >= stop_after_polls * len(config.chat_ids):
				stop.set()

		client.on_read = on_read

		def record_alert(cfg, log):
			alerts.append("sent")
			return True

		task = asyncio.create_task(tr.run_loop(config, client, relay, stop, clock=lambda: NOW, log=lines.append, alert=alert or record_alert))
		for _ in range(200):
			await asyncio.sleep(0)
			if task.done() or (alerts and not stop.is_set()):
				break
		if not task.done():
			await asyncio.sleep(0.05)
			stop.set()
		return await asyncio.wait_for(task, timeout=5)

	return asyncio.run(go()), lines, alerts


def test_only_allowlisted_chats_are_resolved_and_read():
	config = make_config()
	client = FakeClient({BOT: [msg(5)], OTHER_BOT: [msg(9)], UNLISTED: [msg(1)]})
	relay = FakeRelay()
	outcome, _, _ = run(config, client, relay)
	assert outcome == "stopped"
	assert client.resolve_calls == [[BOT, OTHER_BOT]]
	assert {call[0] for call in client.read_calls} == {BOT, OTHER_BOT}
	assert all(bot != UNLISTED for bot, _ in relay.captures)
	assert client.disconnected


def test_unresolved_peer_is_logged_and_retried_without_reading_it():
	config = make_config(TG_READER_POLL_SECONDS="10")
	client = FakeClient({BOT: [msg(5)]}, unresolved=(OTHER_BOT,))
	relay = FakeRelay()
	_, lines, _ = run(config, client, relay)
	assert f"TG_READER outcome=peer_unresolved chat={OTHER_BOT} count=0" in lines
	assert all(call[0] == BOT for call in client.read_calls)


def test_stop_event_ends_the_loop_after_the_current_poll():
	config = make_config(TG_READER_CHAT_ALLOWLIST=BOT)
	client = FakeClient({BOT: [msg(5)]})
	relay = FakeRelay()
	outcome, lines, _ = run(config, client, relay, stop_after_polls=1)
	assert outcome == "stopped"
	assert len(client.read_calls) == 1
	assert relay.advances == [(BOT, 5)]
	assert lines == [f"TG_READER outcome=captured chat={BOT} count=1"]


def test_auth_failed_on_connect_alerts_once_and_never_polls():
	config = make_config()
	client = FakeClient({BOT: [msg(5)]}, authorized=False)
	relay = FakeRelay()
	outcome, lines, alerts = run(config, client, relay)
	assert outcome == "auth_failed"
	assert alerts == ["sent"]
	assert client.read_calls == [] and relay.captures == []
	assert lines == ["TG_READER outcome=auth_failed chat=none count=0"]


def test_auth_failed_mid_poll_alerts_once_and_stops_polling():
	config = make_config()
	client = FakeClient({BOT: [msg(5)]})
	client.raise_on_read = tr.ReaderAuthError()
	relay = FakeRelay()
	outcome, lines, alerts = run(config, client, relay, stop_after_polls=100)
	assert outcome == "auth_failed"
	assert alerts == ["sent"]
	assert len(client.read_calls) == 1
	assert lines.count("TG_READER outcome=auth_failed chat=none count=0") == 1


def test_other_poll_errors_are_logged_without_detail():
	config = make_config(TG_READER_CHAT_ALLOWLIST=BOT)
	client = FakeClient({BOT: [msg(5)]})
	client.raise_on_read = RuntimeError(f"boom {SECRET_TEXT} {SESSION}")
	relay = FakeRelay()
	outcome, lines, _ = run(config, client, relay)
	assert outcome == "stopped"
	assert lines == [f"TG_READER outcome=poll_error chat={BOT} count=0"]


# --- alert ----------------------------------------------------------------


class FakeResponse:
	def __init__(self, status: int, headers: dict[str, str]):
		self.status = status
		self.headers = headers

	def read(self, _n: int = -1) -> bytes:
		return b"{}"

	def __enter__(self):
		return self

	def __exit__(self, *_exc):
		return False


def test_alert_is_skipped_without_a_bot_token():
	lines: list[str] = []
	assert tr.send_reader_down_alert(make_config(), lines.append) is False
	assert lines == ["TG_READER outcome=alert_skipped chat=none count=0"]


def test_alert_goes_through_the_relay_and_falls_back_when_unmarked():
	config = make_config(TG_BOT_SECRET=BOT_SECRET, TG_ADMIN_CHAT_ID="-1001")
	requests: list[Any] = []

	def opener(request, timeout):
		requests.append(request)
		marked = {"X-Alert-Relay": "1"} if len(requests) == 1 else {}
		return FakeResponse(200, marked)

	lines: list[str] = []
	assert tr.send_reader_down_alert(config, lines.append, opener=opener) is True
	assert len(requests) == 1
	assert requests[0].full_url == f"{tr.DEFAULT_RELAY_URL}/bot{BOT_SECRET}/sendMessage"
	assert requests[0].get_header("X-alert-source") == tr.ALERT_SOURCE
	assert requests[0].get_header("X-alert-level") == "CRITICAL"
	assert SESSION not in json.loads(requests[0].data)["text"]

	requests.clear()

	def unmarked(request, timeout):
		requests.append(request)
		if len(requests) == 1:
			raise urllib.error.HTTPError(request.full_url, 504, "timeout", {}, io.BytesIO(b""))
		return FakeResponse(200, {})

	assert tr.send_reader_down_alert(config, lines.append, opener=unmarked) is True
	assert [r.full_url for r in requests] == [f"{tr.DEFAULT_RELAY_URL}/bot{BOT_SECRET}/sendMessage", f"{tr.TELEGRAM_API}/bot{BOT_SECRET}/sendMessage"]
	assert all(BOT_SECRET not in line for line in lines)


# --- RelayApi -------------------------------------------------------------


def test_relay_api_sends_the_bearer_token_and_parses_answers():
	requests: list[Any] = []

	class JsonResponse(FakeResponse):
		def __init__(self, payload):
			super().__init__(200, {})
			self.payload = payload

		def read(self, _n: int = -1) -> bytes:
			return json.dumps(self.payload).encode()

	answers = [{"ok": True, "cursor": 41}, {"ok": True, "outcome": "duplicate"}, {"ok": True, "cursor": 42}]

	def opener(request, timeout):
		requests.append(request)
		return JsonResponse(answers[len(requests) - 1])

	api = tr.RelayApi("https://relay.example", READER_TOKEN, opener=opener)
	assert api.get_cursor(BOT) == 41
	assert api.capture(BOT, msg(42, text="hi")) == tr.CaptureResult(200, "duplicate")
	assert api.advance_cursor(BOT, 42) is True
	assert requests[0].full_url == f"https://relay.example/reader/cursor?bot={BOT}"
	assert requests[1].full_url == "https://relay.example/reader/capture"
	assert json.loads(requests[1].data) == {"bot_id": BOT, "message_id": 42, "date": int(NOW - 120), "text": "hi"}
	assert all(r.get_header("Authorization") == f"Bearer {READER_TOKEN}" for r in requests)

	def failing(request, timeout):
		raise urllib.error.URLError("down")

	down = tr.RelayApi("https://relay.example", READER_TOKEN, opener=failing)
	assert down.get_cursor(BOT) is None
	assert down.capture(BOT, msg(1)).status is None
	assert down.advance_cursor(BOT, 1) is False


# --- entry point ----------------------------------------------------------


def test_main_idles_on_invalid_config_until_stopped(capsys):
	async def go():
		stop = asyncio.Event()
		stop.set()
		return await trm.main_async({"TG_READER_SESSION": SESSION}, stop)

	assert asyncio.run(go()) == 0
	out = capsys.readouterr().out
	assert out.strip() == "TG_READER outcome=config_invalid chat=none count=0"
	assert SESSION not in out


def test_main_logs_auth_failed_once_and_warns_when_the_alert_is_unconfigured(capsys, monkeypatch):
	class AuthFailClient(FakeClient):
		def __init__(self, *_args):
			super().__init__(authorized=False)

	adapter = types.ModuleType("telegram_reader_telethon")
	adapter.TelethonReaderClient = AuthFailClient
	monkeypatch.setitem(sys.modules, "telegram_reader_telethon", adapter)

	async def go():
		stop = asyncio.Event()
		task = asyncio.create_task(trm.main_async(BASE_ENV, stop))
		for _ in range(50):
			await asyncio.sleep(0)
		stop.set()
		return await asyncio.wait_for(task, timeout=5)

	assert asyncio.run(go()) == 0
	lines = capsys.readouterr().out.strip().splitlines()
	assert lines.count("TG_READER outcome=auth_failed chat=none count=0") == 1
	assert "TG_READER outcome=alert_unconfigured chat=none count=0" in lines


def test_telethon_adapter_builds_a_no_updates_client_and_maps_auth_errors(monkeypatch):
	created: dict[str, Any] = {}

	class UnauthorizedError(Exception):
		pass

	class FakeTelegramClient:
		def __init__(self, session, api_id, api_hash, **kwargs):
			created.update(session=session, api_id=api_id, kwargs=kwargs)

		async def connect(self):
			raise UnauthorizedError("revoked")

		async def disconnect(self):
			return None

	telethon = types.ModuleType("telethon")
	telethon.TelegramClient = FakeTelegramClient
	telethon.errors = types.SimpleNamespace(UnauthorizedError=UnauthorizedError)
	sessions = types.ModuleType("telethon.sessions")
	sessions.StringSession = lambda value: ("string-session", value)
	tl = types.ModuleType("telethon.tl")
	tl_types = types.ModuleType("telethon.tl.types")
	tl_types.PeerUser = lambda user_id: ("peer", user_id)
	for name, module in {"telethon": telethon, "telethon.sessions": sessions, "telethon.tl": tl, "telethon.tl.types": tl_types}.items():
		monkeypatch.setitem(sys.modules, name, module)
	import telegram_reader_telethon as adapter

	client = adapter.TelethonReaderClient(SESSION, 12345, API_HASH)
	assert created["kwargs"] == {"receive_updates": False}
	assert created["session"] == ("string-session", SESSION)
	with pytest.raises(tr.ReaderAuthError):
		asyncio.run(client.connect())


# --- read-only and privacy scans -----------------------------------------

FORBIDDEN_NAMES = (
	"send_message",
	"send_file",
	"edit_message",
	"delete_messages",
	"forward_messages",
	"send_read_acknowledge",
	"mark_read",
	"pin_message",
	"unpin_message",
	"delete_dialog",
	"edit_folder",
	"edit_admin",
	"SendReactionRequest",
	"ReadHistoryRequest",
	"ReadMentionsRequest",
	"ReadReactionsRequest",
	"JoinChannelRequest",
	"ImportChatInviteRequest",
	"add_event_handler",
	".on(",
	"run_until_disconnected",
	"catch_up",
)


def reader_sources() -> list[Path]:
	sources = sorted(READER_ROOT.glob("*.py"))
	assert {path.name for path in sources} >= {"telegram_reader.py", "telegram_reader_telethon.py", "telegram_reader_main.py", "login.py"}
	return sources


def test_reader_source_has_no_write_or_update_calls():
	for path in reader_sources():
		text = path.read_text(encoding="utf-8")
		for name in FORBIDDEN_NAMES:
			assert name not in text, f"{path.name} contains forbidden Telethon call {name!r}"


def test_reader_clients_disable_updates():
	adapter = (READER_ROOT / "telegram_reader_telethon.py").read_text(encoding="utf-8")
	login = (READER_ROOT / "login.py").read_text(encoding="utf-8")
	assert "receive_updates=False" in adapter
	assert "receive_updates=False" in login
	for text in (adapter, login):
		calls = [line for line in text.splitlines() if re.search(r"TelegramClient\(StringSession", line)]
		assert calls and all("receive_updates=False" in line for line in calls)


def test_only_the_adapter_and_login_import_telethon():
	for path in reader_sources():
		text = path.read_text(encoding="utf-8")
		if path.name not in ("telegram_reader_telethon.py", "login.py"):
			assert "import telethon" not in text and "from telethon" not in text, path.name


def test_dockerfile_does_not_ship_login_py():
	dockerfile = (READER_ROOT / "Dockerfile").read_text(encoding="utf-8")
	copy_lines = [line for line in dockerfile.splitlines() if line.startswith("COPY")]
	assert copy_lines and all("login.py" not in line for line in copy_lines)
	assert 'CMD ["python", "telegram_reader_main.py"]' in dockerfile
	assert "USER nobody" in dockerfile


def test_app_spec_is_a_stable_worker_with_secrets_without_values():
	spec = (READER_ROOT / "app.yaml").read_text(encoding="utf-8")
	assert "\nworkers:\n" in spec and "\nservices:" not in spec
	assert "branch: stable" in spec and "deploy_on_push: true" in spec
	for secret in ("TG_READER_SESSION", "TG_READER_API_ID", "TG_READER_API_HASH", "TG_READER_CHAT_ALLOWLIST", "ALERT_READER_TOKEN", "TG_BOT_SECRET", "TG_ADMIN_CHAT_ID"):
		block = spec.split(f"key: {secret}\n", 1)[1].split("- key:", 1)[0]
		assert "type: SECRET" in block and "value:" not in block, secret


def test_log_lines_never_carry_secrets_or_text():
	lines: list[str] = []
	tr.log_event(lines.append, "captured", f"{BOT} {SECRET_TEXT}", 1)
	tr.log_event(lines.append, f"bad outcome {SESSION}", BOT, 0)
	assert lines == ["TG_READER outcome=captured chat=none count=1", f"TG_READER outcome=unknown chat={BOT} count=0"]
