#!/usr/bin/env python3
"""Restricted HTTPS CONNECT tunnel for network-isolated dependency installs.

The container bridge has no policy and no host network. Only the host broker
resolves names, vets every address and opens outbound connections.

Modes:
  broker <socket> <allowed_hosts>       dependency registry broker (host)
  bridge <socket> <port>                container TCP to unix-socket bridge
  web-broker <socket> <config.json> <records.jsonl>
                                        agent web egress broker (host; plan
                                        docs/plans/agent-web-egress-self-learning-allowlist-plan.md
                                        P1). Tiered host lists, per-connection
                                        upload caps, per-host and per-run
                                        connection caps, JSONL decision records
                                        and `WEB_EGRESS` log lines. Fails
                                        closed: any config or records error
                                        exits 2 before the socket is bound.
"""

import datetime
import ipaddress
import json
import os
import re
import select
import socket
import socketserver
import stat
import sys
import threading
import time

DEFAULT_ALLOWED_HOSTS = ("pypi.org", "files.pythonhosted.org", "registry.npmjs.org", "registry.yarnpkg.com")
CONNECT_HEAD_MAX = 8192
HOST_RE = re.compile(r"^(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")
CONNECT_RE = re.compile(rb"^CONNECT ([A-Za-z0-9.-]+):([0-9]+) HTTP/1\.[01]$")

# Agent web egress (web-broker mode). The pinned tier is fixed in code: a
# config can never add a pinned host. Tier order is also the lookup order.
WEB_EGRESS_PINNED_HOSTS = ("api.anthropic.com",)
WEB_EGRESS_TIERS = ("pinned", "curated", "probation")
# G3 ceilings. A config may lower these limits, never raise them. The
# run_connections cap counts every connection, pinned included (plan G3:
# "Every run also has a 100-connection cap across all hosts"); the pinned
# per-host cap therefore never binds above run_connections. The plan states
# both numbers, and the stricter reading is taken (fail closed).
WEB_EGRESS_LIMIT_CEILINGS = {
	"curated": {"upload_bytes": 65536, "connections": 40},
	"probation": {"upload_bytes": 16384, "connections": 10},
	"pinned": {"upload_bytes": 16384, "connections": 200},
	"run_connections": 100,
}
WEB_EGRESS_RECORDS_MAX_BYTES = 5 * 1024 * 1024
WEB_EGRESS_CONFIG_MAX_BYTES = 1024 * 1024
WEB_EGRESS_RECORD_VERSION = 1
# Room one more record needs (a 253-byte host plus the fixed fields fits).
WEB_EGRESS_RECORD_LINE_MAX = 512


def sanitize_for_log(text: str) -> str:
	return re.sub(r"[^A-Za-z0-9._:-]", "_", text[:120])


def parse_allowlist(raw: str) -> list[str]:
	allowed = []
	for entry in re.split(r"[,\s]+", raw.strip()):
		if not entry:
			continue
		host = entry.lower().removesuffix(".")
		try:
			ipaddress.ip_address(host)
		except ValueError:
			ip_literal = False
		else:
			ip_literal = True
		if ip_literal or not HOST_RE.fullmatch(host) or len(allowed) >= 50:
			print(f"DEPENDENCY_PROXY outcome=allowlist_entry_rejected entry={sanitize_for_log(entry)}", file=sys.stderr, flush=True)
			continue
		if host not in allowed:
			allowed.append(host)
	if not allowed:
		print("DEPENDENCY_PROXY outcome=allowlist_default_fallback", file=sys.stderr, flush=True)
		return list(DEFAULT_ALLOWED_HOSTS)
	return allowed


def resolve_global(host: str) -> list[tuple]:
	addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
	if not addresses:
		raise ValueError("non_global_address")
	for family, kind, protocol, canonical, address in addresses:
		if family not in (socket.AF_INET, socket.AF_INET6) or not ipaddress.ip_address(address[0]).is_global or ipaddress.ip_address(address[0]).is_multicast:
			raise ValueError("non_global_address")
	return addresses


def connect_global(addresses: list[tuple]) -> socket.socket:
	for family, kind, protocol, canonical, address in addresses:
		upstream = None
		try:
			upstream = socket.socket(family, kind, protocol)
			upstream.settimeout(30)
			upstream.connect(address)  # Use the already-vetted IP; never resolve again.
			return upstream
		except OSError:
			if upstream is not None:
				upstream.close()
	raise OSError("connection failed")


def splice(left: socket.socket, right: socket.socket) -> None:
	peers = {left: right, right: left}
	while peers:
		ready, _, _ = select.select(list(peers), [], [], 120)
		if not ready:
			return
		for source in ready:
			data = source.recv(65536)
			if not data:
				other = peers.pop(source)
				try:
					other.shutdown(socket.SHUT_WR)
				except OSError:
					pass
				continue
			peers[source].sendall(data)


def _web_egress_send_counted(sock: socket.socket, data: bytes, progress: "list[int]", base: int) -> None:
	# sendall() can forward part of a chunk and then raise (timeout, reset);
	# send() in a loop keeps progress[0] equal to the bytes actually forwarded.
	view = memoryview(data)
	while view:
		sent = sock.send(view)
		base += sent
		progress[0] = base
		view = view[sent:]


def splice_capped(left: socket.socket, right: socket.socket, cap: int, progress: "list[int] | None" = None) -> "tuple[int, bool]":
	"""splice() that counts left-to-right (client upload) bytes.

	Forwards at most `cap` upload bytes. A chunk that would pass the cap is
	cut to the remaining bytes and the tunnel stops: returns (cap, True) and
	the caller closes both sockets. Reaching exactly the cap does not stop it
	(no byte past the cap is ever forwarded, so the cap holds either way).
	Otherwise returns (bytes_up, False) when both sides finish or go idle.
	`progress[0]`, when given, holds the upload bytes forwarded so far, so a
	caller still knows the count when a socket error ends the splice.
	"""
	peers = {left: right, right: left}
	bytes_up = 0
	if progress is None:
		progress = [0]
	while peers:
		ready, _, _ = select.select(list(peers), [], [], 120)
		if not ready:
			return bytes_up, False
		for source in ready:
			if source not in peers:
				continue
			data = source.recv(65536)
			if not data:
				other = peers.pop(source)
				try:
					other.shutdown(socket.SHUT_WR)
				except OSError:
					pass
				continue
			if source is left:
				remaining = cap - bytes_up
				if len(data) > remaining:
					if remaining > 0:
						_web_egress_send_counted(right, data[:remaining], progress, bytes_up)
					progress[0] = cap
					return cap, True
				_web_egress_send_counted(right, data, progress, bytes_up)
				bytes_up += len(data)
				progress[0] = bytes_up
				continue
			peers[source].sendall(data)
	return bytes_up, False


class BrokerHandler(socketserver.BaseRequestHandler):
	def handle(self) -> None:
		self.handle_tunnel()

	def refuse(self, status: int, reason: str, host: str = "", port: str = "") -> None:
		print(f"DEPENDENCY_PROXY outcome=refused host={sanitize_for_log(host)} port={sanitize_for_log(port)} reason={reason}", file=sys.stderr, flush=True)
		try:
			self.request.sendall(f"HTTP/1.1 {status} Rejected\r\nConnection: close\r\n\r\n".encode("ascii"))
		except OSError:
			pass

	def _read_connect_target(self) -> "tuple[str, str] | None":
		# Shared CONNECT parsing (broker and web-broker): returns (host, port),
		# or None after a refusal, or None with no refusal on an empty probe.
		deadline = time.monotonic() + 15
		head = bytearray()
		try:
			while not head.endswith(b"\r\n\r\n") and len(head) <= CONNECT_HEAD_MAX:
				self.request.settimeout(max(0.001, deadline - time.monotonic()))
				if time.monotonic() >= deadline:
					break
				chunk = self.request.recv(1)
				if not chunk:
					if not head:
						return None
					break
				head.extend(chunk)
		except (OSError, TimeoutError):
			self.refuse(400, "malformed")
			return None
		if len(head) > CONNECT_HEAD_MAX or not head.endswith(b"\r\n\r\n"):
			self.refuse(400, "malformed")
			return None
		request_line = bytes(head).split(b"\r\n", 1)[0]
		if not request_line.startswith(b"CONNECT "):
			self.refuse(405, "method")
			return None
		match = CONNECT_RE.fullmatch(request_line)
		if match is None:
			self.refuse(400, "malformed")
			return None
		host = match.group(1).decode("ascii").lower().removesuffix(".")
		port = match.group(2).decode("ascii")
		if port != "443":
			self.refuse(403, "port", host, port)
			return None
		return host, port

	def handle_tunnel(self) -> None:
		target = self._read_connect_target()
		if target is None:
			return
		host, port = target
		if not HOST_RE.fullmatch(host) or host not in self.server.allowed:
			self.refuse(403, "host_not_allowed", host, port)
			return
		try:
			addresses = resolve_global(host)
		except ValueError:
			self.refuse(403, "non_global_address", host, port)
			return
		except OSError:
			self.refuse(502, "upstream", host, port)
			return
		established = False
		try:
			with connect_global(addresses) as upstream:
				with self.server.log_lock:
					if host not in self.server.logged_hosts:
						self.server.logged_hosts.add(host)
						print(f"DEPENDENCY_PROXY outcome=allowed host={sanitize_for_log(host)}", file=sys.stderr, flush=True)
				self.request.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
				established = True
				self.request.settimeout(None)
				upstream.settimeout(None)
				splice(self.request, upstream)
		except OSError:
			if not established:
				self.refuse(502, "upstream", host, port)


class BridgeHandler(socketserver.BaseRequestHandler):
	def handle(self) -> None:
		connected = False
		try:
			with socket.socket(socket.AF_UNIX) as broker:
				broker.settimeout(15)
				broker.connect(self.server.broker_path)
				connected = True
				broker.settimeout(None)
				splice(self.request, broker)
		except OSError:
			if not connected:
				print("DEPENDENCY_PROXY outcome=refused reason=broker_unavailable", file=sys.stderr, flush=True)
				try:
					self.request.sendall(b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n")
				except OSError:
					pass


class ThreadingUnixServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
	daemon_threads = True
	block_on_close = False

	def process_request(self, request: socket.socket, client_address: str) -> None:
		if not self.slots.acquire(blocking=False):
			web_egress_recorder = getattr(self, "web_egress_recorder", None)
			if web_egress_recorder is None:
				print("DEPENDENCY_PROXY outcome=refused host= port= reason=busy", file=sys.stderr, flush=True)
			else:
				# web-broker: a busy refusal is a decision too (WEB_EGRESS line + record).
				_web_egress_emit(web_egress_recorder, "refused", "", "none", "busy", 0)
			try:
				request.settimeout(1)
				request.sendall(b"HTTP/1.1 503 Rejected\r\nConnection: close\r\n\r\n")
			except OSError:
				pass
			finally:
				self.shutdown_request(request)
			return
		try:
			super().process_request(request, client_address)
		except BaseException:
			self.slots.release()
			raise

	def process_request_thread(self, request: socket.socket, client_address: str) -> None:
		try:
			super().process_request_thread(request, client_address)
		finally:
			self.slots.release()


class ThreadingTCPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
	daemon_threads = True
	block_on_close = False
	allow_reuse_address = True


def _web_egress_valid_host(host: object) -> bool:
	if not isinstance(host, str) or not HOST_RE.fullmatch(host) or "xn--" in host or "*" in host:
		return False
	try:
		ipaddress.ip_address(host)
	except ValueError:
		return True
	return False


def _web_egress_host_denied(host: str, suffixes, hosts) -> bool:
	if host in hosts:
		return True
	return any(host == suffix or host.endswith("." + suffix) for suffix in suffixes)


def _web_egress_log(outcome: str, host: str, tier: str, reason: str, bytes_up: int) -> None:
	# Hosts are logged in full (HOST_RE allows 253 characters) so the log line
	# names the same host as the JSONL record; sanitize_for_log stays 120 for
	# the DEPENDENCY_PROXY lines.
	host_shown = re.sub(r"[^A-Za-z0-9._:-]", "_", str(host)[:253])
	print(
		f"WEB_EGRESS outcome={outcome} host={host_shown} tier={sanitize_for_log(tier)} "
		f"reason={sanitize_for_log(reason)} bytes_up={int(bytes_up)}",
		file=sys.stderr, flush=True,
	)


def _web_egress_emit(recorder: "WebEgressRecorder", outcome: str, host: str, tier: str, reason: str, bytes_up: int, reserved: bool = False) -> None:
	"""Log one decision and append its record. A host that fails the host
	check is shown and recorded as `invalid`. A record that cannot be written
	logs `outcome=unrecorded` (records_full, or records_error once the
	recorder has failed and refuses all later connections)."""
	shown = host if _web_egress_valid_host(host) else "invalid"
	_web_egress_log(outcome, shown, tier, reason, bytes_up)
	if not recorder.write(shown, tier, outcome, reason, bytes_up, reserved):
		_web_egress_log("unrecorded", shown, tier, "records_error" if recorder.failed else "records_full", bytes_up)


def _web_egress_host_list(value: object, token: str) -> list:
	if not isinstance(value, list):
		raise ValueError(token)
	for host in value:
		if not _web_egress_valid_host(host):
			raise ValueError(token)
	return value


def _web_egress_limit(value: object, ceiling: int) -> int:
	# bool is an int subclass; reject it explicitly.
	if type(value) is not int or not 1 <= value <= ceiling:
		raise ValueError("limits_invalid")
	return value


def _web_egress_unique_keys(pairs: list) -> dict:
	# json.loads keeps the last of repeated keys; a repeated key could hide
	# earlier denylist rules, so reject it (maps to config_malformed).
	keys = [key for key, _ in pairs]
	if len(set(keys)) != len(keys):
		raise ValueError("duplicate_key")
	return dict(pairs)


def load_web_egress_config(path: str) -> dict:
	"""Read and strictly check a web-broker config. Raises ValueError(token).

	Returns {"host_tiers": {host: tier}, "limits": {...}}. The denylist is
	applied again to every tier here (defence in depth over the build step).
	"""
	try:
		# O_NONBLOCK: a FIFO fails the regular-file check instead of blocking.
		fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
	except OSError:
		raise ValueError("config_unreadable") from None
	try:
		info = os.fstat(fd)
		if not stat.S_ISREG(info.st_mode):
			raise ValueError("config_not_regular")
		if info.st_size > WEB_EGRESS_CONFIG_MAX_BYTES:
			raise ValueError("config_too_large")
		raw = bytearray()
		while len(raw) <= WEB_EGRESS_CONFIG_MAX_BYTES:
			chunk = os.read(fd, 65536)
			if not chunk:
				break
			raw.extend(chunk)
	except OSError:
		raise ValueError("config_unreadable") from None
	finally:
		os.close(fd)
	if len(raw) > WEB_EGRESS_CONFIG_MAX_BYTES:
		raise ValueError("config_too_large")
	try:
		data = json.loads(bytes(raw).decode("utf-8"), object_pairs_hook=_web_egress_unique_keys)
	except (UnicodeDecodeError, ValueError, RecursionError):
		raise ValueError("config_malformed") from None
	if not isinstance(data, dict) or set(data) != {"version", "tiers", "limits", "denylist"}:
		raise ValueError("config_keys")
	if type(data["version"]) is not int or data["version"] != 1:
		raise ValueError("config_version")
	tiers = data["tiers"]
	if not isinstance(tiers, dict) or set(tiers) != set(WEB_EGRESS_TIERS):
		raise ValueError("tiers_invalid")
	for tier in WEB_EGRESS_TIERS:
		_web_egress_host_list(tiers[tier], "host_invalid")
	if not set(tiers["pinned"]) <= set(WEB_EGRESS_PINNED_HOSTS):
		raise ValueError("pinned_invalid")
	# A pinned host always gets pinned policy: never load it under a looser tier.
	if set(WEB_EGRESS_PINNED_HOSTS) & (set(tiers["curated"]) | set(tiers["probation"])):
		raise ValueError("pinned_invalid")
	denylist = data["denylist"]
	if not isinstance(denylist, dict) or set(denylist) != {"suffixes", "hosts"}:
		raise ValueError("denylist_invalid")
	suffixes = tuple(_web_egress_host_list(denylist["suffixes"], "denylist_invalid"))
	denied_hosts = frozenset(_web_egress_host_list(denylist["hosts"], "denylist_invalid"))
	limits = data["limits"]
	if not isinstance(limits, dict) or set(limits) != set(WEB_EGRESS_LIMIT_CEILINGS):
		raise ValueError("limits_invalid")
	checked_limits = {"run_connections": _web_egress_limit(limits["run_connections"], WEB_EGRESS_LIMIT_CEILINGS["run_connections"])}
	for tier in WEB_EGRESS_TIERS:
		tier_limits = limits[tier]
		ceilings = WEB_EGRESS_LIMIT_CEILINGS[tier]
		if not isinstance(tier_limits, dict) or set(tier_limits) != set(ceilings):
			raise ValueError("limits_invalid")
		checked_limits[tier] = {key: _web_egress_limit(tier_limits[key], ceilings[key]) for key in ceilings}
	host_tiers = {}
	for tier in WEB_EGRESS_TIERS:
		for host in tiers[tier]:
			if _web_egress_host_denied(host, suffixes, denied_hosts):
				_web_egress_log("dropped", host, tier, "denylist", 0)
				continue
			host_tiers.setdefault(host, tier)
	return {"host_tiers": host_tiers, "limits": checked_limits}


class WebEgressRecorder:
	"""Append-only JSONL decision records, capped per run (one per broker)."""

	def __init__(self, path: str) -> None:
		# O_NONBLOCK: a FIFO fails (ENXIO) or fails the regular-file check instead of blocking.
		fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, 0o600)
		try:
			info = os.fstat(fd)
			if not stat.S_ISREG(info.st_mode):
				raise ValueError("records_not_regular")
			os.fchmod(fd, 0o600)
		except BaseException:
			os.close(fd)
			raise
		self.fd = fd
		self.size = info.st_size
		# Bytes held for the final record of admitted connections; other
		# writes may not use them, so an admitted tunnel always gets its record.
		self.reserved = 0
		# Set after an append error: the recorder is closed and admits nothing more.
		self.failed = False
		self.lock = threading.Lock()

	def has_room(self) -> bool:
		with self.lock:
			return self.fd is not None and self.size + self.reserved + WEB_EGRESS_RECORD_LINE_MAX <= WEB_EGRESS_RECORDS_MAX_BYTES

	def reserve(self) -> bool:
		"""Hold room for one record (released by write(..., reserved=True))."""
		with self.lock:
			if self.fd is None or self.size + self.reserved + WEB_EGRESS_RECORD_LINE_MAX > WEB_EGRESS_RECORDS_MAX_BYTES:
				return False
			self.reserved += WEB_EGRESS_RECORD_LINE_MAX
			return True

	def write(self, host: str, tier: str, outcome: str, reason: str, bytes_up: int, reserved: bool = False) -> bool:
		record = {
			"v": WEB_EGRESS_RECORD_VERSION,
			"ts": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
			"host": host,
			"tier": tier,
			"outcome": outcome,
			"reason": reason,
			"bytes_up": int(bytes_up),
		}
		data = (json.dumps(record, separators=(",", ":")) + "\n").encode("utf-8")
		with self.lock:
			if reserved:
				self.reserved = max(0, self.reserved - WEB_EGRESS_RECORD_LINE_MAX)
			if self.fd is None or self.size + self.reserved + len(data) > WEB_EGRESS_RECORDS_MAX_BYTES:
				return False
			view = memoryview(data)
			record_start = self.size
			try:
				while view:
					written = os.write(self.fd, view)
					self.size += written
					view = view[written:]
			except OSError:
				# Fail closed: an append error (ENOSPC, quota, I/O) closes the
				# recorder, so has_room()/reserve() refuse every later connection.
				self.failed = True
				# Drop a partly written line so the file stays valid JSONL (best effort).
				try:
					os.ftruncate(self.fd, record_start)
					self.size = record_start
				except OSError:
					pass
				try:
					os.close(self.fd)
				except OSError:
					pass
				self.fd = None
				return False
			return True

	def is_failed(self) -> bool:
		"""The failed flag, read under the recorder lock."""
		with self.lock:
			return self.failed

	def close(self) -> None:
		with self.lock:
			if self.fd is not None:
				os.close(self.fd)
				self.fd = None


class WebBrokerHandler(BrokerHandler):
	"""Tiered agent web egress. Reuses the CONNECT parsing, resolve_global and
	connect_global of BrokerHandler; never relaxes them."""

	def _web_egress_record(self, outcome: str, host: str, tier: str, reason: str, bytes_up: int) -> None:
		# The first record after reserve() uses the reserved room and releases it.
		reserved = getattr(self, "web_egress_reserved", False)
		self.web_egress_reserved = False
		_web_egress_emit(self.server.web_egress_recorder, outcome, host, tier, reason, bytes_up, reserved)

	def refuse(self, status: int, reason: str, host: str = "", port: str = "", tier: str = "none") -> None:
		self._web_egress_record("refused", host, tier, reason, 0)
		try:
			self.request.sendall(f"HTTP/1.1 {status} Rejected\r\nConnection: close\r\n\r\n".encode("ascii"))
		except OSError:
			pass

	def handle_tunnel(self) -> None:
		target = self._read_connect_target()
		if target is None:
			return
		host, port = target
		server = self.server
		# Fail closed: a full (or failed) records file refuses every request,
		# before any host check, with reason=records_full.
		if not server.web_egress_recorder.has_room():
			self.refuse(403, "records_full", host, port)
			return
		if not _web_egress_valid_host(host):
			self.refuse(403, "host_invalid", host, port)
			return
		tier = server.web_egress_host_tiers.get(host)
		if tier is None:
			self.refuse(403, "host_not_allowed", host, port)
			return
		# Hold room for this connection's final record before any egress, so
		# concurrent refusals or tunnels cannot leave it unrecorded.
		if not server.web_egress_recorder.reserve():
			self.refuse(403, "records_full", host, port, tier)
			return
		self.web_egress_reserved = True
		limits = server.web_egress_limits
		# Check and reserve the slot under one lock (no TOCTOU between threads).
		# The run cap counts every tier, pinned included (plan G3).
		with server.web_egress_lock:
			count = server.web_egress_host_counts.get(host, 0)
			if count >= limits[tier]["connections"]:
				cap_reason = "host_cap"
			elif server.web_egress_run_count >= limits["run_connections"]:
				cap_reason = "run_cap"
			else:
				cap_reason = ""
				server.web_egress_host_counts[host] = count + 1
				server.web_egress_run_count += 1
		if cap_reason:
			self.refuse(429, cap_reason, host, port, tier)
			return
		# A slot spent on a failed resolve or connect stays spent.
		try:
			addresses = resolve_global(host)
		except ValueError:
			self.refuse(403, "non_global_address", host, port, tier)
			return
		except OSError:
			self.refuse(502, "upstream", host, port, tier)
			return
		# Recheck: another worker's append may have failed while this one
		# resolved; a failed recorder admits no new egress.
		if server.web_egress_recorder.failed:
			self.refuse(403, "records_full", host, port, tier)
			return
		established = False
		bytes_up = 0
		capped = False
		progress = [0]
		try:
			with connect_global(addresses) as upstream:
				# Last check before any client byte can flow: an append that
				# failed on another worker during the connect admits no tunnel.
				if server.web_egress_recorder.is_failed():
					self.refuse(403, "records_full", host, port, tier)
					return
				self.request.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
				established = True
				# Bounded sends: a peer that stops reading cannot hold a worker
				# slot forever; the timeout ends the tunnel as stream_error.
				self.request.settimeout(120)
				upstream.settimeout(120)
				bytes_up, capped = splice_capped(self.request, upstream, limits[tier]["upload_bytes"], progress)
		except OSError:
			if not established:
				self.refuse(502, "upstream", host, port, tier)
				return
			self._web_egress_record("allowed", host, tier, "stream_error", progress[0])
			return
		if capped:
			self._web_egress_record("capped", host, tier, "upload_cap", bytes_up)
		else:
			self._web_egress_record("allowed", host, tier, "ok", bytes_up)


def web_egress_configure_server(server: socketserver.BaseServer, config: dict, recorder: WebEgressRecorder) -> None:
	"""Attach the per-run web egress state to a ThreadingUnixServer."""
	server.slots = threading.BoundedSemaphore(64)
	server.logged_hosts = set()
	server.log_lock = threading.Lock()
	server.allowed = set()
	server.web_egress_host_tiers = dict(config["host_tiers"])
	server.web_egress_limits = config["limits"]
	server.web_egress_host_counts = {}
	server.web_egress_run_count = 0
	server.web_egress_lock = threading.Lock()
	server.web_egress_recorder = recorder


def web_egress_broker_main(path: str, config_path: str, records_path: str) -> int:
	if not os.path.isdir(os.path.dirname(path)) or os.path.lexists(path):
		print("WEB_EGRESS outcome=invalid reason=socket_path", file=sys.stderr, flush=True)
		return 2
	try:
		config = load_web_egress_config(config_path)
	except ValueError as error:
		print(f"WEB_EGRESS outcome=invalid reason={sanitize_for_log(str(error))}", file=sys.stderr, flush=True)
		return 2
	try:
		recorder = WebEgressRecorder(records_path)
	except (OSError, ValueError):
		print("WEB_EGRESS outcome=invalid reason=records_unusable", file=sys.stderr, flush=True)
		return 2
	try:
		# Restrictive umask while binding: the socket never exists with a wider
		# mode before the chmod below.
		previous_umask = os.umask(0o077)
		try:
			web_egress_server = ThreadingUnixServer(path, WebBrokerHandler)
		finally:
			os.umask(previous_umask)
		with web_egress_server as server:
			os.chmod(path, 0o600)
			web_egress_configure_server(server, config, recorder)
			server.serve_forever()
	finally:
		recorder.close()
	return 0


def main() -> int:
	if len(sys.argv) == 5 and sys.argv[1] == "web-broker":
		return web_egress_broker_main(*sys.argv[2:])
	if len(sys.argv) != 4 or sys.argv[1] not in ("broker", "bridge"):
		return 2
	mode, path, arg = sys.argv[1:]
	if mode == "broker":
		if not os.path.isdir(os.path.dirname(path)) or os.path.lexists(path):
			return 2
		with ThreadingUnixServer(path, BrokerHandler) as server:
			os.chmod(path, 0o600)
			server.allowed = set(parse_allowlist(arg))
			server.slots = threading.BoundedSemaphore(64)
			server.logged_hosts = set()
			server.log_lock = threading.Lock()
			server.serve_forever()
	else:
		try:
			port = int(arg)
		except ValueError:
			return 2
		if not 1 <= port <= 65535:
			return 2
		with ThreadingTCPServer(("127.0.0.1", port), BridgeHandler) as server:
			server.broker_path = path
			server.serve_forever()
	return 0


if __name__ == "__main__":
	sys.exit(main())
