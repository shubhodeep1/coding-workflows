"""Telegram alerts, one per incident key per cooldown (plan goals G5 and G7).

Uses the same secret names as scripts/tg_helpers.sh (TG_BOT_SECRET,
TG_ADMIN_CHAT_ID). Without them an alert is only logged. A send failure is
logged once and never retried in a loop; the next incident after the cooldown
tries again.

Alert relay (Phase 2): a send first goes to ALERT_RELAY_URL (default
DEFAULT_RELAY_URL; only an https:// value is used, so "off" sends direct) with
a 5 s timeout and no redirects. A reply carrying X-Alert-Relay: 1 is final,
even a Telegram error, so a message is never sent twice; anything else falls
back to the direct api.telegram.org request. The URL and exception text are
never logged.
"""

from __future__ import annotations

import http.client
import json
import os
import urllib.error
import urllib.request
from typing import Any, Callable

from .api import ApiError, request_json
from .log import LogFn, log as default_log


DEFAULT_RELAY_URL = "https://alert-relay.shubhodeep.workers.dev"
RELAY_SOURCE = "shubhodeep1/coding-workflows/runner-scaler"
RELAY_LEVEL = "CRITICAL"
RELAY_TIMEOUT = 5


class _RefuseRedirect(urllib.request.HTTPRedirectHandler):
	"""Never follow a redirect: the bot token is in the URL path."""

	def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
		return None


def _default_relay_opener(request: urllib.request.Request, timeout: float) -> Any:
	return urllib.request.build_opener(_RefuseRedirect()).open(request, timeout=timeout)


def _relayed(headers: Any) -> bool:
	if headers is None:
		return False
	try:
		value = headers.get("X-Alert-Relay")
	except Exception:
		return False
	return isinstance(value, str) and value.strip() == "1"


def relay_post(url: str, body: Any, headers: dict[str, str], *, timeout: float = RELAY_TIMEOUT, opener: Callable[..., Any] | None = None) -> int | None:
	"""POST body to the relay; return the HTTP status when the reply carries
	X-Alert-Relay: 1 (final), else None (caller falls back to Telegram)."""
	data = json.dumps(body).encode("utf-8")
	all_headers = {"Accept": "application/json", "User-Agent": "runner-scaler", **headers, "Content-Type": "application/json"}
	request = urllib.request.Request(url, data=data, method="POST", headers=all_headers)
	open_fn = opener or _default_relay_opener
	try:
		with open_fn(request, timeout=timeout) as response:
			# Check the marker before the body: once X-Alert-Relay: 1 arrived the
			# relay has forwarded the message, so a body read error must not
			# turn the reply into a fallback (that would send it twice).
			if not _relayed(getattr(response, "headers", None)):
				return None
			status = getattr(response, "status", None)
			if status is None:
				status = response.getcode()
			try:
				response.read(64 * 1024)
			except (http.client.HTTPException, OSError):
				pass
			return int(status)
	except urllib.error.HTTPError as exc:
		try:
			if _relayed(exc.headers):
				return int(exc.code)
			return None
		finally:
			# Release the error response's socket on both paths.
			exc.close()
	except (urllib.error.URLError, http.client.HTTPException, OSError, TimeoutError, ValueError):
		# HTTPException covers IncompleteRead / BadStatusLine, which are not OSError.
		return None


class Alerter:
	def __init__(self, *, bot_token: str, chat_id: str, cooldown_seconds: float, clock: Callable[[], float], request: Callable[..., object] = request_json, log: LogFn = default_log, relay_url: str | None = None, relay: Callable[..., int | None] = relay_post):
		self.bot_token = bot_token
		self.chat_id = chat_id
		self.cooldown_seconds = cooldown_seconds
		self.clock = clock
		self.request = request
		self.log = log
		self.last_sent: dict[str, float] = {}
		if relay_url is None:
			relay_url = os.environ.get("ALERT_RELAY_URL", "").strip() or DEFAULT_RELAY_URL
		self.relay_url = relay_url.strip().rstrip("/")
		self.relay = relay

	def alert(self, key: str, text: str) -> bool:
		now = self.clock()
		last = self.last_sent.get(key)
		if last is not None and now - last < self.cooldown_seconds:
			return False
		self.last_sent[key] = now
		self.log("alert", key=key)
		if not self.bot_token or not self.chat_id:
			self.log("alert_not_sent", key=key, reason="telegram_not_configured")
			return True
		body = {"chat_id": self.chat_id, "text": f"Runner scaler: {text}", "disable_web_page_preview": True}
		if self.relay_url.startswith("https://"):
			relay_headers = {"X-Alert-Source": RELAY_SOURCE, "X-Alert-Level": RELAY_LEVEL}
			# Shared sender rule: X-Alert-Run-Url only when all three are set
			# (normally unset where the scaler runs as a DigitalOcean app).
			run_parts = [os.environ.get(name, "").strip() for name in ("GITHUB_SERVER_URL", "GITHUB_REPOSITORY", "GITHUB_RUN_ID")]
			if all(run_parts):
				relay_headers["X-Alert-Run-Url"] = f"{run_parts[0]}/{run_parts[1]}/actions/runs/{run_parts[2]}"
			status = self.relay(
				f"{self.relay_url}/bot{self.bot_token}/sendMessage",
				body,
				relay_headers,
			)
			if status is not None:
				if status >= 300:
					self.log("alert_not_sent", key=key, reason="telegram_error", status=status)
				return True
		try:
			self.request(
				"POST",
				f"https://api.telegram.org/bot{self.bot_token}/sendMessage",
				headers={},
				body={"chat_id": self.chat_id, "text": f"Runner scaler: {text}", "disable_web_page_preview": True},
			)
		except ApiError as exc:
			self.log("alert_not_sent", key=key, reason="telegram_error", status=exc.status)
		return True
