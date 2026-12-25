"""One-time sign-in for the Telegram reader (#11431). Run by the owner on a
trusted machine, never in CI and never in the reader app.

    pip install -r tools/telegram-reader/requirements.txt
    python tools/telegram-reader/login.py --out ~/tg_reader_session.txt

It asks for the API id and hash (my.telegram.org; the hash is read without
echo), then Telethon asks for the phone number, the login code Telegram sends
and the 2FA password. The session string is written to --out, created new
with mode 0600; it is never printed. Set it as the encrypted env var
TG_READER_SESSION on the telegram-reader DigitalOcean app (with
TG_READER_API_ID and TG_READER_API_HASH), then delete the file.

The session grants full access to the account. Revoke it any time in
Telegram: Settings -> Devices (Active sessions) -> terminate the session.
"""

from __future__ import annotations

import argparse
import getpass
import os
import re
import sys


def main(argv: list[str] | None = None) -> int:
	parser = argparse.ArgumentParser(description="Create the Telegram reader session string (TG_READER_SESSION).")
	parser.add_argument("--out", required=True, help="new file to write the session string to (mode 0600; must not exist)")
	args = parser.parse_args(argv)
	api_id_raw = input("Telegram API id (my.telegram.org): ").strip()
	if not re.match(r"^[0-9]{1,12}$", api_id_raw) or int(api_id_raw) <= 0:
		print("The API id must be a positive number.", file=sys.stderr)
		return 2
	api_hash = getpass.getpass("Telegram API hash (input hidden): ").strip()
	if not re.match(r"^[0-9a-f]{32}$", api_hash):
		print("The API hash must be 32 lower-case hex characters.", file=sys.stderr)
		return 2
	try:
		fd = os.open(args.out, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
	except OSError:
		print("Cannot create the output file (it must not exist yet).", file=sys.stderr)
		return 2
	try:
		from telethon.sessions import StringSession
		from telethon.sync import TelegramClient

		# The context manager signs in interactively (phone, code, 2FA password).
		with TelegramClient(StringSession(), int(api_id_raw), api_hash, receive_updates=False) as client:
			session = client.session.save()
		with os.fdopen(fd, "w", encoding="utf-8") as handle:
			fd = -1
			handle.write(session)
	except BaseException:
		if fd != -1:
			os.close(fd)
		try:
			os.unlink(args.out)
		except OSError:
			pass
		raise
	print(f"Session written to {args.out} (mode 0600). It is not shown here.")
	print("Next: set it as the encrypted env var TG_READER_SESSION on the telegram-reader app,")
	print("together with TG_READER_API_ID and TG_READER_API_HASH, then delete the file.")
	print("To revoke: Telegram -> Settings -> Devices -> terminate this session.")
	return 0


if __name__ == "__main__":
	sys.exit(main())
