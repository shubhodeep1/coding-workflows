"""Entry point of the Telegram reader (#11431): `python telegram_reader_main.py`
(the Dockerfile CMD of the DigitalOcean App Platform worker, app.yaml).

Lifecycle: App Platform starts the worker and restarts it when it exits. On
SIGTERM or SIGINT a stop event is set: the chat being polled finishes, the
client disconnects and the process exits 0. After a crash the cursor kept by
the relay resumes the reader; a message captured before its cursor advanced
is sent again and stored once (the relay answers `duplicate`). With an
invalid config, or after auth_failed, the reader logs once and idles until
SIGTERM instead of exiting, so App Platform does not restart it in a loop.
"""

from __future__ import annotations

import asyncio
import os
import signal
import sys
from typing import Mapping, Optional

from telegram_reader import RelayApi, config_from_env, default_log, log_event, run_loop


async def main_async(environ: Mapping[str, str], stop_event: Optional[asyncio.Event] = None) -> int:
	stop = stop_event if stop_event is not None else asyncio.Event()
	installed: list[int] = []
	if stop_event is None:
		loop = asyncio.get_running_loop()
		for signum in (signal.SIGTERM, signal.SIGINT):
			try:
				loop.add_signal_handler(signum, stop.set)
				installed.append(signum)
			except (NotImplementedError, RuntimeError, ValueError):
				signal.signal(signum, lambda *_args: loop.call_soon_threadsafe(stop.set))
	try:
		config, reason = config_from_env(environ)
		if config is None:
			log_event(default_log, reason)
			await stop.wait()
			return 0
		from telegram_reader_telethon import TelethonReaderClient

		client = TelethonReaderClient(config.session, config.api_id, config.api_hash)
		relay = RelayApi(config.relay_url, config.reader_token)
		if not config.bot_secret or not config.admin_chat_id:
			# The auth_failed alert cannot be sent: say so at start, not only after a failure.
			log_event(default_log, "alert_unconfigured")
		outcome = await run_loop(config, client, relay, stop)
		# run_loop already logged auth_failed once; log only the clean stop here.
		if outcome != "auth_failed":
			log_event(default_log, outcome)
		return 0
	finally:
		if installed:
			loop = asyncio.get_running_loop()
			for signum in installed:
				loop.remove_signal_handler(signum)


def main() -> int:
	return asyncio.run(main_async(os.environ))


if __name__ == "__main__":
	sys.exit(main())
