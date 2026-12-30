#!/usr/bin/env python3
"""Agent web egress list files: validate them and build the web-broker config.

Plan: docs/plans/agent-web-egress-self-learning-allowlist-plan.md (P1).
All list parsing lives here; the launchers (P2/P3) and the daily review (P5)
reuse this module. Standard library only.

Lists (repository root relative):
  .github/ai/web_egress_allowlist.json  {"version": 1, "hosts": [...], "limits": {...}}
  .github/ai/web_egress_probation.json  {"version": 1, "hosts": [...]}
  .github/ai/web_egress_denylist.json   {"version": 1, "suffixes": [...], "hosts": [...]}

`suffixes` match the host or any parent; `hosts` match exactly. Probation
`hosts` items (Refs #10805, P5) are either a host string (the legacy form) or
an object {"host": str, "added_at"?: "YYYY-MM-DD", "last_seen_at"?:
"YYYY-MM-DD", "evidence"?: {...}} written by the daily review
(scripts/web_egress_allowlist_review.py). Unknown entry or evidence keys are
rejected, every evidence string is a bounded token (WEB_EGRESS_EVIDENCE_TOKEN_RE)
and every list and integer is bounded. Allowlist and denylist items stay plain
host strings. The loaded probation list keeps `hosts` as host strings (so the
broker config is unchanged) and adds `entries` (normalised objects, file
order) and `legacy_hosts` (hosts written as plain strings). The denylist
is applied on top of every tier at build time; each dropped host logs
`WEB_EGRESS outcome=dropped host=<h> tier=<t> reason=denylist bytes_up=0`.

CLI:
  web_egress_config.py build [--root DIR] --out PATH
  web_egress_config.py validate [--root DIR]
Exit status: 0 ok; 1 invalid (`WEB_EGRESS outcome=invalid file=<name> reason=<token>`);
2 usage. Fails closed: an error never produces a config.
"""

import argparse
import datetime
import ipaddress
import json
import os
import re
import stat
import sys

WEB_EGRESS_PINNED_HOSTS = ("api.anthropic.com",)
WEB_EGRESS_TIERS = ("pinned", "curated", "probation")
# G3 ceilings; the allowlist's limits may lower them, never raise them.
WEB_EGRESS_LIMIT_CEILINGS = {
	"curated": {"upload_bytes": 65536, "connections": 40},
	"probation": {"upload_bytes": 16384, "connections": 10},
	"pinned": {"upload_bytes": 16384, "connections": 200},
	"run_connections": 100,
}
WEB_EGRESS_ALLOWLIST_PATH = ".github/ai/web_egress_allowlist.json"
WEB_EGRESS_PROBATION_PATH = ".github/ai/web_egress_probation.json"
WEB_EGRESS_DENYLIST_PATH = ".github/ai/web_egress_denylist.json"
WEB_EGRESS_LIST_MAX_BYTES = 1024 * 1024
WEB_EGRESS_MAX_HOSTS = 1000
# Same pattern as scripts/dependency_registry_proxy.py HOST_RE.
HOST_RE = re.compile(r"^(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")

# Probation entry objects (Refs #10805, P5). Only `host` is required.
WEB_EGRESS_PROBATION_ENTRY_KEYS = frozenset({"host", "added_at", "last_seen_at", "evidence"})
# Evidence keys and their bounds: ("int", min, max), ("list", max_items),
# ("date",) or ("token",). Every key is optional; an unknown key is rejected.
WEB_EGRESS_EVIDENCE_LIMITS = {
	"runs": ("int", 0, 10_000_000),
	"days": ("int", 0, 10_000_000),
	"tranco_rank": ("int", 1, 1_000_000),
	"run_urls": ("list", 10),
	"repos": ("list", 20),
	"subjects": ("list", 20),
	"registered_at": ("date",),
	"gate_version": ("token",),
}
# No spaces, backticks, brackets or <>: evidence cannot inject markdown or HTML.
WEB_EGRESS_EVIDENCE_TOKEN_RE = re.compile(r"^[A-Za-z0-9._:/@#+-]{1,200}$")
WEB_EGRESS_DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")

WEB_EGRESS_LIST_KEYS = {
	"allowlist": {"version", "hosts", "limits"},
	"probation": {"version", "hosts"},
	"denylist": {"version", "suffixes", "hosts"},
}


class WebEgressConfigError(Exception):
	def __init__(self, token: str, file: str = "") -> None:
		super().__init__(token)
		self.token = token
		self.file = file


def _sanitize(text: str) -> str:
	return re.sub(r"[^A-Za-z0-9._:-]", "_", str(text)[:120])


def web_egress_valid_host(host: object) -> bool:
	"""Lowercase DNS name with a dot; no IP literal, punycode, wildcard or trailing dot."""
	if not isinstance(host, str) or not HOST_RE.fullmatch(host) or "xn--" in host or "*" in host or host.endswith("."):
		return False
	try:
		ipaddress.ip_address(host)
	except ValueError:
		return True
	return False


def web_egress_host_denied(host: str, denylist: dict) -> bool:
	if host in denylist.get("hosts", ()):
		return True
	return any(host == suffix or host.endswith("." + suffix) for suffix in denylist.get("suffixes", ()))


def web_egress_host_is_denylist_parent(host: str, denylist: dict) -> bool:
	"""True when `host` is a parent of a denylist hosts or suffixes entry
	(afraid.org for freedns.afraid.org). Dot-anchored: notafraid.org is not.
	Used for probation only (Refs #11279); build_web_egress_config and the
	curated allowlist keep web_egress_host_denied alone."""
	return any(entry.endswith("." + host) for entry in (*denylist.get("hosts", ()), *denylist.get("suffixes", ())))


def _read_bounded(path: str, name: str) -> bytes:
	try:
		# O_NONBLOCK: a FIFO fails the regular-file check instead of blocking.
		fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
	except OSError:
		raise WebEgressConfigError("unreadable", name) from None
	try:
		info = os.fstat(fd)
		if not stat.S_ISREG(info.st_mode):
			raise WebEgressConfigError("not_regular", name)
		if info.st_size > WEB_EGRESS_LIST_MAX_BYTES:
			raise WebEgressConfigError("too_large", name)
		raw = bytearray()
		while len(raw) <= WEB_EGRESS_LIST_MAX_BYTES:
			chunk = os.read(fd, 65536)
			if not chunk:
				break
			raw.extend(chunk)
	except OSError:
		raise WebEgressConfigError("unreadable", name) from None
	finally:
		os.close(fd)
	if len(raw) > WEB_EGRESS_LIST_MAX_BYTES:
		raise WebEgressConfigError("too_large", name)
	return bytes(raw)


def _web_egress_unique_keys(pairs: list) -> dict:
	# json.loads keeps the last of repeated keys; a repeated key could hide
	# earlier denylist rules, so reject it (maps to reason=malformed).
	keys = [key for key, _ in pairs]
	if len(set(keys)) != len(keys):
		raise ValueError("duplicate_key")
	return dict(pairs)


def _check_hosts(value: object, name: str) -> list:
	if not isinstance(value, list) or len(value) > WEB_EGRESS_MAX_HOSTS:
		raise WebEgressConfigError("hosts_invalid", name)
	for host in value:
		if not web_egress_valid_host(host):
			raise WebEgressConfigError("host_invalid", name)
	if len(set(value)) != len(value):
		raise WebEgressConfigError("host_duplicate", name)
	return list(value)


def web_egress_valid_date(value: object) -> bool:
	"""A UTC calendar date written as YYYY-MM-DD."""
	if not isinstance(value, str) or not WEB_EGRESS_DATE_RE.fullmatch(value):
		return False
	try:
		datetime.date.fromisoformat(value)
	except ValueError:
		return False
	return True


def web_egress_valid_token(value: object) -> bool:
	return isinstance(value, str) and WEB_EGRESS_EVIDENCE_TOKEN_RE.fullmatch(value) is not None


def _check_probation_evidence(value: object, name: str) -> dict:
	if not isinstance(value, dict) or not set(value) <= set(WEB_EGRESS_EVIDENCE_LIMITS):
		raise WebEgressConfigError("evidence_invalid", name)
	checked = {}
	for key, item in value.items():
		limit = WEB_EGRESS_EVIDENCE_LIMITS[key]
		if limit[0] == "int":
			if type(item) is not int or not limit[1] <= item <= limit[2]:
				raise WebEgressConfigError("evidence_invalid", name)
		elif limit[0] == "list":
			if not isinstance(item, list) or len(item) > limit[1] or not all(web_egress_valid_token(x) for x in item):
				raise WebEgressConfigError("evidence_invalid", name)
			item = list(item)
		elif limit[0] == "date":
			if not web_egress_valid_date(item):
				raise WebEgressConfigError("evidence_invalid", name)
		elif not web_egress_valid_token(item):
			raise WebEgressConfigError("evidence_invalid", name)
		checked[key] = item
	return checked


def _check_probation_entries(value: object, name: str) -> tuple:
	"""Probation `hosts` items: a host string or a strict entry object.

	Returns (hosts, entries, legacy_hosts): host strings in file order, the
	normalised entry objects ({"host": h} for a string) and the hosts written
	as plain strings.
	"""
	if not isinstance(value, list) or len(value) > WEB_EGRESS_MAX_HOSTS:
		raise WebEgressConfigError("hosts_invalid", name)
	hosts = []
	entries = []
	legacy = []
	for item in value:
		if isinstance(item, str):
			if not web_egress_valid_host(item):
				raise WebEgressConfigError("host_invalid", name)
			hosts.append(item)
			entries.append({"host": item})
			legacy.append(item)
			continue
		if not isinstance(item, dict) or "host" not in item or not set(item) <= WEB_EGRESS_PROBATION_ENTRY_KEYS:
			raise WebEgressConfigError("entry_keys_invalid", name)
		if not web_egress_valid_host(item["host"]):
			raise WebEgressConfigError("host_invalid", name)
		entry = {"host": item["host"]}
		for field in ("added_at", "last_seen_at"):
			if field in item:
				if not web_egress_valid_date(item[field]):
					raise WebEgressConfigError("date_invalid", name)
				entry[field] = item[field]
		if "evidence" in item:
			entry["evidence"] = _check_probation_evidence(item["evidence"], name)
		hosts.append(item["host"])
		entries.append(entry)
	if len(set(hosts)) != len(hosts):
		raise WebEgressConfigError("host_duplicate", name)
	return hosts, entries, legacy


def validate_web_egress_limits(limits: object, name: str = "") -> dict:
	if not isinstance(limits, dict) or set(limits) != set(WEB_EGRESS_LIMIT_CEILINGS):
		raise WebEgressConfigError("limits_invalid", name)
	checked = {}
	for key, ceiling in WEB_EGRESS_LIMIT_CEILINGS.items():
		value = limits[key]
		if isinstance(ceiling, dict):
			if not isinstance(value, dict) or set(value) != set(ceiling):
				raise WebEgressConfigError("limits_invalid", name)
			checked[key] = {}
			for field, field_ceiling in ceiling.items():
				item = value[field]
				if type(item) is not int or not 1 <= item <= field_ceiling:
					raise WebEgressConfigError("limits_invalid", name)
				checked[key][field] = item
		else:
			if type(value) is not int or not 1 <= value <= ceiling:
				raise WebEgressConfigError("limits_invalid", name)
			checked[key] = value
	return checked


def load_web_egress_list(path: str, kind: str) -> dict:
	"""Read one list file strictly. Raises WebEgressConfigError(token, file)."""
	if kind not in WEB_EGRESS_LIST_KEYS:
		raise WebEgressConfigError("kind_invalid", kind)
	name = os.path.basename(path)
	raw = _read_bounded(path, name)
	try:
		data = json.loads(raw.decode("utf-8"), object_pairs_hook=_web_egress_unique_keys)
	except (UnicodeDecodeError, ValueError, RecursionError):
		raise WebEgressConfigError("malformed", name) from None
	if not isinstance(data, dict) or set(data) != WEB_EGRESS_LIST_KEYS[kind]:
		raise WebEgressConfigError("keys_invalid", name)
	if type(data["version"]) is not int or data["version"] != 1:
		raise WebEgressConfigError("version_invalid", name)
	if kind == "probation":
		hosts, entries, legacy = _check_probation_entries(data["hosts"], name)
		return {"version": 1, "hosts": hosts, "entries": entries, "legacy_hosts": legacy}
	result = {"version": 1, "hosts": _check_hosts(data["hosts"], name)}
	if kind == "allowlist":
		result["limits"] = validate_web_egress_limits(data["limits"], name)
	if kind == "denylist":
		result["suffixes"] = _check_hosts(data["suffixes"], name)
	return result


def _load_all(root: str) -> tuple:
	allowlist = load_web_egress_list(os.path.join(root, WEB_EGRESS_ALLOWLIST_PATH), "allowlist")
	probation = load_web_egress_list(os.path.join(root, WEB_EGRESS_PROBATION_PATH), "probation")
	denylist = load_web_egress_list(os.path.join(root, WEB_EGRESS_DENYLIST_PATH), "denylist")
	return allowlist, probation, denylist


def _log_dropped(host: str, tier: str) -> None:
	# Full host (up to 253 characters), matching the broker's WEB_EGRESS lines.
	host_shown = re.sub(r"[^A-Za-z0-9._:-]", "_", str(host)[:253])
	print(f"WEB_EGRESS outcome=dropped host={host_shown} tier={tier} reason=denylist bytes_up=0", file=sys.stderr, flush=True)


def build_web_egress_config(root: str) -> dict:
	"""The web-broker config: three tiers, limits and the denylist."""
	allowlist, probation, denylist = _load_all(root)
	deny = {"suffixes": denylist["suffixes"], "hosts": denylist["hosts"]}
	tiers = {"pinned": [], "curated": [], "probation": []}
	for host in WEB_EGRESS_PINNED_HOSTS:
		if web_egress_host_denied(host, deny):
			_log_dropped(host, "pinned")
			continue
		tiers["pinned"].append(host)
	for host in sorted(allowlist["hosts"]):
		# A pinned host keeps pinned policy only; the broker rejects a config
		# that lists it under a looser tier.
		if host in WEB_EGRESS_PINNED_HOSTS:
			continue
		if web_egress_host_denied(host, deny):
			_log_dropped(host, "curated")
			continue
		tiers["curated"].append(host)
	curated = set(tiers["curated"]) | set(tiers["pinned"])
	for host in sorted(probation["hosts"]):
		if web_egress_host_denied(host, deny):
			_log_dropped(host, "probation")
			continue
		if host in curated:
			continue
		tiers["probation"].append(host)
	return {
		"version": 1,
		"tiers": tiers,
		"limits": allowlist["limits"],
		"denylist": {"suffixes": sorted(deny["suffixes"]), "hosts": sorted(deny["hosts"])},
	}


def validate_web_egress_lists(root: str) -> None:
	"""Strict check: every file valid and no listed host on the denylist."""
	allowlist, probation, denylist = _load_all(root)
	deny = {"suffixes": denylist["suffixes"], "hosts": denylist["hosts"]}
	for host in allowlist["hosts"]:
		if web_egress_host_denied(host, deny):
			raise WebEgressConfigError("denylisted_host", os.path.basename(WEB_EGRESS_ALLOWLIST_PATH))
	for host in probation["hosts"]:
		# A parent of a denylist entry (afraid.org for freedns.afraid.org) is
		# refused with the same denylisted_host token (Refs #11279).
		if web_egress_host_denied(host, deny) or web_egress_host_is_denylist_parent(host, deny):
			raise WebEgressConfigError("denylisted_host", os.path.basename(WEB_EGRESS_PROBATION_PATH))


def write_web_egress_config(config: dict, out: str) -> None:
	if os.path.islink(out):
		raise WebEgressConfigError("out_symlink", os.path.basename(out))
	directory = os.path.dirname(os.path.abspath(out))
	tmp = os.path.join(directory, f".{os.path.basename(out)}.tmp-{os.getpid()}")
	data = (json.dumps(config, indent=2, sort_keys=True) + "\n").encode("utf-8")
	try:
		fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
	except OSError:
		raise WebEgressConfigError("out_unwritable", os.path.basename(out)) from None
	try:
		try:
			view = memoryview(data)
			while view:
				written = os.write(fd, view)
				view = view[written:]
			os.fsync(fd)
		finally:
			os.close(fd)
		os.replace(tmp, out)
	except OSError:
		try:
			os.unlink(tmp)
		except OSError:
			pass
		raise WebEgressConfigError("out_unwritable", os.path.basename(out)) from None


def main(argv: "list[str] | None" = None) -> int:
	parser = argparse.ArgumentParser(description="Validate the agent web egress lists or build the web-broker config.")
	sub = parser.add_subparsers(dest="command", required=True)
	build = sub.add_parser("build")
	build.add_argument("--root", default=".")
	build.add_argument("--out", required=True)
	validate = sub.add_parser("validate")
	validate.add_argument("--root", default=".")
	args = parser.parse_args(argv)
	try:
		if args.command == "build":
			write_web_egress_config(build_web_egress_config(args.root), args.out)
		else:
			validate_web_egress_lists(args.root)
	except WebEgressConfigError as error:
		print(f"WEB_EGRESS outcome=invalid file={_sanitize(error.file) or 'none'} reason={_sanitize(error.token)}", file=sys.stderr, flush=True)
		return 1
	return 0


if __name__ == "__main__":
	sys.exit(main())
