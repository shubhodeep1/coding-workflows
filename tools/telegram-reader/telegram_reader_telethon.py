"""Telethon adapter for the Telegram reader (#11431).

The only module that imports Telethon, lazily in the constructor, so the
tests of telegram_reader.py run without it. Kept thin: it resolves the
allow-listed bot chats and reads their history, nothing else.

Telethon 1.x facts this adapter relies on (docs.telethon.dev, TelegramClient
reference; pinned in requirements.txt):
- `TelegramClient(session, api_id, api_hash, receive_updates=False)`: Telegram
  sends no updates to this session, so no event handler can fire. No handler
  is ever registered.
- `iter_messages(peer, min_id=<id>, reverse=True)` yields the messages after
  <id>, oldest first; with `offset_date=<datetime>, reverse=True` it yields
  those after that date. Reading history does not mark it read.
- `iter_dialogs(limit=None)` lists all dialogs; it is used only when a bot id
  is not in the session's entity cache (a StringSession starts empty), stops
  as soon as every allow-listed id is found and keeps only those peers. A scan
  that still misses a bot is not repeated for DIALOG_RESCAN_SECONDS.
- Revoked or expired sessions raise 401 `UnauthorizedError` subclasses
  (`AuthKeyUnregisteredError`, `SessionRevokedError`, `SessionExpiredError`,
  `UserDeactivatedError`) or `AuthKeyError`; all map to ReaderAuthError.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any, Optional, Sequence

from telegram_reader import Msg, ReaderAuthError


# None scans every dialog, so a bot older than the newest N dialogs is still found.
DIALOG_SCAN_LIMIT = None
# A scan that left a bot unresolved is not repeated before this many seconds,
# so a missing bot does not cost a full dialog scan on every poll.
DIALOG_RESCAN_SECONDS = 3600
_AUTH_ERROR_NAMES = (
	"UnauthorizedError",
	"AuthKeyError",
	"AuthKeyUnregisteredError",
	"SessionRevokedError",
	"SessionExpiredError",
	"UserDeactivatedError",
	"UserDeactivatedBanError",
)


def _auth_error_types(errors_module: Any) -> tuple[type, ...]:
	found = []
	for name in _AUTH_ERROR_NAMES:
		value = getattr(errors_module, name, None)
		if isinstance(value, type) and issubclass(value, BaseException):
			found.append(value)
	return tuple(found)


class TelethonReaderClient:
	def __init__(self, session: str, api_id: int, api_hash: str):
		from telethon import TelegramClient, errors
		from telethon.sessions import StringSession
		from telethon.tl.types import PeerUser

		self._peer_user = PeerUser
		self._auth_errors = _auth_error_types(errors)
		self._client = TelegramClient(StringSession(session), api_id, api_hash, receive_updates=False)
		self._next_dialog_scan = 0.0

	async def _guard(self, awaitable: Any) -> Any:
		try:
			return await awaitable
		except self._auth_errors:
			# No chaining: the reader logs a fixed token only.
			raise ReaderAuthError() from None

	async def connect(self) -> None:
		await self._guard(self._client.connect())

	async def is_authorized(self) -> bool:
		return bool(await self._guard(self._client.is_user_authorized()))

	async def resolve_peers(self, ids: Sequence[str]) -> dict[str, Any]:
		wanted = {int(chat): chat for chat in ids}
		found: dict[str, Any] = {}
		for user_id, chat in wanted.items():
			try:
				found[chat] = await self._guard(self._client.get_input_entity(self._peer_user(user_id)))
			except ReaderAuthError:
				raise
			except (ValueError, TypeError, KeyError):
				continue
		missing = {user_id for user_id, chat in wanted.items() if chat not in found}
		if missing and time.monotonic() >= self._next_dialog_scan:
			try:
				async for dialog in self._client.iter_dialogs(limit=DIALOG_SCAN_LIMIT):
					dialog_id = getattr(dialog, "id", None)
					if dialog_id in missing:
						found[wanted[dialog_id]] = dialog.input_entity
						missing.discard(dialog_id)
						if not missing:
							break
			except self._auth_errors:
				raise ReaderAuthError() from None
			except Exception:
				# A non-auth scan error (FloodWait, network) keeps the peers
				# already resolved; the rest are retried after the backoff.
				pass
			if missing:
				self._next_dialog_scan = time.monotonic() + DIALOG_RESCAN_SECONDS
		return found

	async def messages_after(self, peer: Any, min_id: int, since_unix: Optional[int], limit: int) -> list[Msg]:
		kwargs: dict[str, Any] = {"limit": limit, "reverse": True}
		if min_id > 0:
			kwargs["min_id"] = min_id
		elif since_unix is not None:
			kwargs["offset_date"] = datetime.fromtimestamp(since_unix, tz=timezone.utc)
		out: list[Msg] = []
		try:
			async for message in self._client.iter_messages(peer, **kwargs):
				date = getattr(message, "date", None)
				text = getattr(message, "message", None)
				out.append(
					Msg(
						id=int(message.id),
						# A message without a date is skipped by poll_chat (date 0).
						date_unix=int(date.timestamp()) if date is not None else 0,
						text=text if isinstance(text, str) else "",
						outgoing=bool(getattr(message, "out", False)),
					)
				)
		except self._auth_errors:
			raise ReaderAuthError() from None
		return out

	async def disconnect(self) -> None:
		try:
			await self._client.disconnect()
		except self._auth_errors:
			pass
