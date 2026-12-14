"""Exercise the dependency broker without granting tests outbound network."""

import copy
import importlib.util
import ipaddress
import json
import os
import socket
import stat
import threading
import time
from pathlib import Path

import pytest


spec = importlib.util.spec_from_file_location("dependency_registry_proxy", Path(__file__).resolve().parents[1] / "scripts/dependency_registry_proxy.py")
proxy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(proxy)


@pytest.fixture()
def broker(tmp_path):
	path = str(tmp_path / "registry.sock")
	server = proxy.ThreadingUnixServer(path, proxy.BrokerHandler)
	server.allowed = {"pypi.org"}
	server.slots = threading.BoundedSemaphore(64)
	server.logged_hosts = set()
	server.log_lock = threading.Lock()
	worker = threading.Thread(target=server.serve_forever, daemon=True)
	worker.start()
	yield path
	server.shutdown()
	server.server_close()
	worker.join(timeout=2)


def request(path, head):
	with socket.socket(socket.AF_UNIX) as client:
		client.settimeout(2)
		client.connect(path)
		try:
			client.sendall(head)
		except (BrokenPipeError, ConnectionResetError):
			# The busy path writes its 503 and closes without reading the
			# request; the reply is already buffered, so read it below.
			# Closing with our unread bytes queued sets ECONNRESET on this
			# socket, which send can report instead of EPIPE.
			pass
		return client.recv(512)


def test_allowlist_defaults_validation_and_cap(capfd):
	assert proxy.parse_allowlist("") == list(proxy.DEFAULT_ALLOWED_HOSTS)
	assert proxy.parse_allowlist("PyPI.org. registry.npmjs.org,pypi.org") == ["pypi.org", "registry.npmjs.org"]
	assert proxy.parse_allowlist("127.0.0.1,*.bad.org host:443 https://bad.org") == list(proxy.DEFAULT_ALLOWED_HOSTS)
	assert len(proxy.parse_allowlist(" ".join(f"host{n}.example.org" for n in range(51)))) == 50
	output = capfd.readouterr().err
	assert "outcome=allowlist_entry_rejected" in output
	assert "outcome=allowlist_default_fallback" in output
	assert "https://bad.org" not in output
	assert proxy.sanitize_for_log("\n::error::x") == "_::error::x"
	assert len(proxy.sanitize_for_log("a" * 200)) == 120


@pytest.mark.parametrize("head,status,reason", [
	(b"CONNECT other.example:443 HTTP/1.1\r\n\r\n", b"403", "host_not_allowed"),
	(b"CONNECT pypi.org:80 HTTP/1.1\r\n\r\n", b"403", "port"),
	(b"GET http://pypi.org/ HTTP/1.1\r\n\r\n", b"405", "method"),
	(b"CONNECT pypi.org:443 HTTP/1.1\r\nX: " + b"a" * 8192 + b"\r\n\r\n", b"400", "malformed"),
])
def test_broker_rejects_invalid_requests(broker, capfd, head, status, reason):
	assert status in request(broker, head)
	assert "reason=" + reason in capfd.readouterr().err


def test_empty_probe_does_not_log_a_refusal(broker, capfd):
	with socket.socket(socket.AF_UNIX) as client:
		client.settimeout(2)
		client.connect(broker)
		client.shutdown(socket.SHUT_WR)
		assert client.recv(512) == b""
	assert "outcome=refused" not in capfd.readouterr().err


def test_broker_limits_threads_before_accepting_a_handler(tmp_path, monkeypatch, capfd):
	started = threading.Event()
	release = threading.Event()
	handler_calls = []

	def hold_handler(self):
		handler_calls.append(self)
		started.set()
		release.wait(timeout=10)

	monkeypatch.setattr(proxy.BrokerHandler, "handle_tunnel", hold_handler)
	path = str(tmp_path / "limited.sock")
	with proxy.ThreadingUnixServer(path, proxy.BrokerHandler) as server:
		server.slots = threading.BoundedSemaphore(1)
		worker = threading.Thread(target=server.serve_forever, daemon=True)
		worker.start()
		try:
			with socket.socket(socket.AF_UNIX) as first:
				first.connect(path)
				assert started.wait(timeout=2)
				# The busy path answers 503 and closes without reading the
				# request, so sending one first races the close (BrokenPipeError
				# or ECONNRESET; PR #6845 CI run 38082950546). Connect and read.
				with socket.socket(socket.AF_UNIX) as second:
					second.settimeout(2)
					second.connect(path)
					data = b""
					while len(data) < 512:
						chunk = second.recv(512 - len(data))
						if not chunk:
							break
						data += chunk
				assert data.startswith(b"HTTP/1.1 503")
				assert len(handler_calls) == 1
				assert "reason=busy" in capfd.readouterr().err
		finally:
			release.set()
			server.shutdown()
			worker.join(timeout=2)


@pytest.mark.parametrize("addresses", [
	["127.0.0.1"], ["10.0.0.1"], ["169.254.169.254"],
	["93.184.216.34", "127.0.0.1"], ["224.0.0.1"],
])
def test_dns_rejects_non_global_even_when_one_address_is_public(monkeypatch, broker, capfd, addresses):
	monkeypatch.setattr(proxy.socket, "getaddrinfo", lambda *_args, **_kwargs: [
		(socket.AF_INET, socket.SOCK_STREAM, 6, "", (addr, 443)) for addr in addresses
	])
	assert b"403" in request(broker, b"CONNECT pypi.org:443 HTTP/1.1\r\n\r\n")
	assert "reason=non_global_address" in capfd.readouterr().err


def test_broker_splices_to_vetted_address_and_bridge_forwards(monkeypatch, broker, capfd):
	vetted = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
	monkeypatch.setattr(proxy, "resolve_global", lambda _host: [vetted])
	upstream, peer = socket.socketpair()
	def connect_global(addresses):
		assert addresses == [vetted]
		return upstream
	monkeypatch.setattr(proxy, "connect_global", connect_global)
	with proxy.ThreadingTCPServer(("127.0.0.1", 0), proxy.BridgeHandler) as bridge:
		bridge.broker_path = broker
		worker = threading.Thread(target=bridge.serve_forever, daemon=True)
		worker.start()
		try:
			with socket.create_connection(bridge.server_address, timeout=2) as client:
				client.settimeout(2)
				peer.settimeout(2)
				client.sendall(b"CONNECT PyPI.org.:443 HTTP/1.1\r\n\r\n")
				assert b"200 Connection established" in client.recv(512)
				client.sendall(b"client bytes")
				assert peer.recv(512) == b"client bytes"
				peer.sendall(b"server bytes")
				assert client.recv(512) == b"server bytes"
		finally:
			peer.close()
			bridge.shutdown()
			worker.join(timeout=2)
	assert capfd.readouterr().err.count("outcome=allowed host=pypi.org") == 1


def test_bridge_reports_broker_connection_failure(tmp_path, capfd):
	with proxy.ThreadingTCPServer(("127.0.0.1", 0), proxy.BridgeHandler) as bridge:
		bridge.broker_path = str(tmp_path / "missing.sock")
		worker = threading.Thread(target=bridge.serve_forever, daemon=True)
		worker.start()
		try:
			with socket.create_connection(bridge.server_address, timeout=2) as client:
				client.settimeout(2)
				client.sendall(b"CONNECT pypi.org:443 HTTP/1.1\r\n\r\n")
				assert client.recv(512).startswith(b"HTTP/1.1 502 Bad Gateway\r\n")
		finally:
			bridge.shutdown()
			worker.join(timeout=2)
	assert "reason=broker_unavailable" in capfd.readouterr().err


def test_global_resolution_preserves_vetted_ip_tuple(monkeypatch):
	address = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
	monkeypatch.setattr(proxy.socket, "getaddrinfo", lambda *_args, **_kwargs: [address])
	assert ipaddress.ip_address(address[-1][0]).is_global
	assert proxy.resolve_global("pypi.org") == [address]


# --- web-broker mode (agent web egress, Refs #10805 P1) ----------------------

WEB_VETTED = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))


def web_config_data(curated=("docs.python.org",), probation=("example.org",), pinned=("api.anthropic.com",),
		limits=None, suffixes=("pages.dev",), hosts=()):
	return {
		"version": 1,
		"tiers": {"pinned": list(pinned), "curated": list(curated), "probation": list(probation)},
		"limits": limits if limits is not None else copy.deepcopy(proxy.WEB_EGRESS_LIMIT_CEILINGS),
		"denylist": {"suffixes": list(suffixes), "hosts": list(hosts)},
	}


def write_web_config(tmp_path, data, name="web.json"):
	path = tmp_path / name
	path.write_text(json.dumps(data), encoding="utf-8")
	return path


@pytest.fixture()
def web_broker(tmp_path):
	started = []

	def start(records_prefill=b"", **kwargs):
		config = proxy.load_web_egress_config(str(write_web_config(tmp_path, web_config_data(**kwargs))))
		records = tmp_path / "rec.jsonl"
		if records_prefill:
			records.write_bytes(records_prefill)
		recorder = proxy.WebEgressRecorder(str(records))
		path = str(tmp_path / "web.sock")
		server = proxy.ThreadingUnixServer(path, proxy.WebBrokerHandler)
		proxy.web_egress_configure_server(server, config, recorder)
		worker = threading.Thread(target=server.serve_forever, daemon=True)
		worker.start()
		started.append((server, worker, recorder))
		return path, records

	yield start
	for server, worker, recorder in started:
		server.shutdown()
		server.server_close()
		worker.join(timeout=2)
		recorder.close()


@pytest.fixture()
def fake_upstream(monkeypatch):
	"""resolve_global/connect_global stand-ins; close_peer ends each tunnel at once."""
	state = {"close_peer": True, "peers": []}
	monkeypatch.setattr(proxy, "resolve_global", lambda _host: [WEB_VETTED])

	def connect(addresses):
		assert addresses == [WEB_VETTED]
		upstream, peer = socket.socketpair()
		if state["close_peer"]:
			peer.close()
		else:
			state["peers"].append(peer)
		return upstream

	monkeypatch.setattr(proxy, "connect_global", connect)
	yield state
	for peer in state["peers"]:
		peer.close()


def web_connect(path, host, port=443):
	return request(path, f"CONNECT {host}:{port} HTTP/1.1\r\n\r\n".encode("ascii"))


def wait_records(records, count, timeout=5.0):
	deadline = time.monotonic() + timeout
	lines = []
	while time.monotonic() < deadline:
		if records.exists():
			lines = [line for line in records.read_text(encoding="utf-8").splitlines() if line]
			if len(lines) >= count:
				return [json.loads(line) for line in lines]
		time.sleep(0.02)
	raise AssertionError(f"expected {count} records, got {lines}")


def test_web_egress_constants():
	assert proxy.WEB_EGRESS_RECORDS_MAX_BYTES == 5 * 1024 * 1024
	assert proxy.WEB_EGRESS_PINNED_HOSTS == ("api.anthropic.com",)
	assert proxy.WEB_EGRESS_LIMIT_CEILINGS == {
		"curated": {"upload_bytes": 65536, "connections": 40},
		"probation": {"upload_bytes": 16384, "connections": 10},
		"pinned": {"upload_bytes": 16384, "connections": 200},
		"run_connections": 100,
	}


def test_web_broker_allows_each_tier_only_its_hosts(web_broker, fake_upstream, capfd):
	path, records = web_broker()
	for host in ("api.anthropic.com", "docs.python.org", "example.org"):
		assert b"200 Connection established" in web_connect(path, host)
	assert b"403" in web_connect(path, "other.example")
	rows = wait_records(records, 4)
	by_host = {row["host"]: row for row in rows}
	assert by_host["api.anthropic.com"]["tier"] == "pinned"
	assert by_host["docs.python.org"]["tier"] == "curated"
	assert by_host["example.org"]["tier"] == "probation"
	assert by_host["other.example"] == {**by_host["other.example"], "tier": "none", "outcome": "refused", "reason": "host_not_allowed", "bytes_up": 0}
	for row in rows:
		assert set(row) == {"v", "ts", "host", "tier", "outcome", "reason", "bytes_up"}
		assert row["v"] == 1 and row["ts"].endswith("Z")
	assert stat.S_IMODE(os.stat(records).st_mode) == 0o600
	err = capfd.readouterr().err
	assert "WEB_EGRESS outcome=allowed host=docs.python.org tier=curated reason=ok bytes_up=0" in err
	assert "WEB_EGRESS outcome=refused host=other.example tier=none reason=host_not_allowed bytes_up=0" in err
	assert "DEPENDENCY_PROXY" not in err


def test_web_broker_drops_denylisted_curated_host(web_broker, fake_upstream, capfd):
	path, records = web_broker(curated=("docs.python.org", "evil.pages.dev"), suffixes=("pages.dev",))
	assert "WEB_EGRESS outcome=dropped host=evil.pages.dev tier=curated reason=denylist bytes_up=0" in capfd.readouterr().err
	assert b"403" in web_connect(path, "evil.pages.dev")
	assert wait_records(records, 1)[0]["reason"] == "host_not_allowed"


def test_web_broker_exact_denylist_host_is_dropped(tmp_path, capfd):
	config = proxy.load_web_egress_config(str(write_web_config(tmp_path, web_config_data(curated=("a.example.org", "b.example.org"), suffixes=(), hosts=("a.example.org",)))))
	assert config["host_tiers"] == {"api.anthropic.com": "pinned", "b.example.org": "curated", "example.org": "probation"}
	assert "host=a.example.org tier=curated reason=denylist" in capfd.readouterr().err


def test_web_broker_upload_cap_closes_tunnel_at_exactly_the_cap(web_broker, fake_upstream, capfd):
	limits = copy.deepcopy(proxy.WEB_EGRESS_LIMIT_CEILINGS)
	limits["curated"]["upload_bytes"] = 1000
	path, records = web_broker(limits=limits)
	fake_upstream["close_peer"] = False
	with socket.socket(socket.AF_UNIX) as client:
		client.settimeout(2)
		client.connect(path)
		client.sendall(b"CONNECT docs.python.org:443 HTTP/1.1\r\n\r\n")
		assert b"200 Connection established" in client.recv(512)
		try:
			client.sendall(b"x" * 1500)
		except (BrokenPipeError, ConnectionResetError):
			pass
		peer = fake_upstream["peers"][0]
		peer.settimeout(2)
		received = b""
		while True:
			chunk = peer.recv(65536)
			if not chunk:
				break
			received += chunk
	assert received == b"x" * 1000
	row = wait_records(records, 1)[0]
	assert (row["outcome"], row["reason"], row["bytes_up"], row["tier"]) == ("capped", "upload_cap", 1000, "curated")
	assert "WEB_EGRESS outcome=capped host=docs.python.org tier=curated reason=upload_cap bytes_up=1000" in capfd.readouterr().err


def test_web_broker_upload_of_exactly_the_cap_keeps_tunnel_open(web_broker, fake_upstream):
	limits = copy.deepcopy(proxy.WEB_EGRESS_LIMIT_CEILINGS)
	limits["probation"]["upload_bytes"] = 64
	path, records = web_broker(limits=limits)
	fake_upstream["close_peer"] = False
	with socket.socket(socket.AF_UNIX) as client:
		client.settimeout(2)
		client.connect(path)
		client.sendall(b"CONNECT example.org:443 HTTP/1.1\r\n\r\n")
		assert b"200 Connection established" in client.recv(512)
		client.sendall(b"y" * 64)
		peer = fake_upstream["peers"][0]
		peer.settimeout(2)
		received = b""
		while len(received) < 64:
			received += peer.recv(64 - len(received))
		assert received == b"y" * 64
		peer.sendall(b"response")
		assert client.recv(512) == b"response"
		client.shutdown(socket.SHUT_WR)
		peer.close()
	row = wait_records(records, 1)[0]
	assert (row["outcome"], row["reason"], row["bytes_up"]) == ("allowed", "ok", 64)


def test_web_broker_per_host_cap(web_broker, fake_upstream, capfd):
	limits = copy.deepcopy(proxy.WEB_EGRESS_LIMIT_CEILINGS)
	limits["curated"]["connections"] = 2
	path, records = web_broker(limits=limits)
	assert b"200" in web_connect(path, "docs.python.org")
	assert b"200" in web_connect(path, "docs.python.org")
	assert web_connect(path, "docs.python.org").startswith(b"HTTP/1.1 429")
	rows = wait_records(records, 3)
	assert [row for row in rows if row["outcome"] == "refused"][0]["reason"] == "host_cap"
	assert "outcome=refused host=docs.python.org tier=curated reason=host_cap" in capfd.readouterr().err


def test_web_broker_run_cap_counts_every_tier(web_broker, fake_upstream, capfd):
	# Plan G3: "Every run also has a 100-connection cap across all hosts",
	# so pinned connections count toward run_connections and are refused too.
	limits = copy.deepcopy(proxy.WEB_EGRESS_LIMIT_CEILINGS)
	limits["run_connections"] = 2
	path, records = web_broker(curated=("docs.python.org", "pypi.org"), limits=limits)
	assert b"200" in web_connect(path, "api.anthropic.com")
	assert b"200" in web_connect(path, "example.org")
	assert web_connect(path, "pypi.org").startswith(b"HTTP/1.1 429")
	assert web_connect(path, "api.anthropic.com").startswith(b"HTTP/1.1 429")
	rows = wait_records(records, 4)
	refused = [row for row in rows if row["outcome"] == "refused"]
	assert [(row["host"], row["reason"]) for row in refused] == [("pypi.org", "run_cap"), ("api.anthropic.com", "run_cap")]
	assert "tier=pinned reason=run_cap" in capfd.readouterr().err


def test_web_broker_refuses_port_and_non_global(web_broker, monkeypatch, capfd):
	path, records = web_broker()
	assert b"403" in web_connect(path, "docs.python.org", 80)
	monkeypatch.setattr(proxy.socket, "getaddrinfo", lambda *_args, **_kwargs: [
		(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443)),
	])
	assert b"403" in web_connect(path, "docs.python.org")
	rows = wait_records(records, 2)
	assert [row["reason"] for row in rows] == ["port", "non_global_address"]
	err = capfd.readouterr().err
	assert "reason=port" in err and "tier=curated reason=non_global_address" in err


@pytest.mark.parametrize("head", [
	b"CONNECT 10.0.0.1:443 HTTP/1.1\r\n\r\n",
	b"CONNECT xn--e1afmkfd.example:443 HTTP/1.1\r\n\r\n",
	b"CONNECT nodot:443 HTTP/1.1\r\n\r\n",
	b"GET http://pypi.org/ HTTP/1.1\r\n\r\n",
])
def test_web_broker_invalid_host_is_never_a_candidate(web_broker, capfd, head):
	path, records = web_broker()
	assert request(path, head).startswith(b"HTTP/1.1 4")
	row = wait_records(records, 1)[0]
	assert row["host"] == "invalid" and row["tier"] == "none" and row["outcome"] == "refused"
	err = capfd.readouterr().err
	assert "WEB_EGRESS outcome=refused host=invalid tier=none" in err
	assert "10.0.0.1" not in err and "nodot" not in err and "xn--" not in err


def test_web_broker_records_full_refuses_and_never_passes_cap(web_broker, fake_upstream, capfd):
	prefill = b"\n" * (proxy.WEB_EGRESS_RECORDS_MAX_BYTES - 64)
	path, records = web_broker(records_prefill=prefill)
	assert b"403" in web_connect(path, "docs.python.org")
	time.sleep(0.2)
	assert records.stat().st_size == len(prefill)
	assert "reason=records_full" in capfd.readouterr().err


def test_web_recorder_caps_at_five_mib(tmp_path):
	records = tmp_path / "rec.jsonl"
	records.write_bytes(b"\n" * (proxy.WEB_EGRESS_RECORDS_MAX_BYTES - 200))
	recorder = proxy.WebEgressRecorder(str(records))
	try:
		assert recorder.write("pypi.org", "curated", "allowed", "ok", 1)
		assert not recorder.write("pypi.org", "curated", "allowed", "ok", 1)
		assert records.stat().st_size <= proxy.WEB_EGRESS_RECORDS_MAX_BYTES
	finally:
		recorder.close()
	assert json.loads(records.read_text(encoding="utf-8").splitlines()[-1])["host"] == "pypi.org"


def test_web_broker_main_refuses_symlinked_records(tmp_path, capfd):
	config = write_web_config(tmp_path, web_config_data())
	target = tmp_path / "target.txt"
	target.write_text("keep", encoding="utf-8")
	link = tmp_path / "rec.jsonl"
	link.symlink_to(target)
	assert proxy.web_egress_broker_main(str(tmp_path / "w.sock"), str(config), str(link)) == 2
	assert target.read_text(encoding="utf-8") == "keep"
	assert not (tmp_path / "w.sock").exists()
	assert "WEB_EGRESS outcome=invalid reason=records_unusable" in capfd.readouterr().err


def test_web_broker_main_refuses_invalid_config(tmp_path, capfd):
	config = tmp_path / "web.json"
	config.write_text("{", encoding="utf-8")
	assert proxy.web_egress_broker_main(str(tmp_path / "w.sock"), str(config), str(tmp_path / "rec.jsonl")) == 2
	assert not (tmp_path / "w.sock").exists() and not (tmp_path / "rec.jsonl").exists()
	assert "WEB_EGRESS outcome=invalid reason=config_malformed" in capfd.readouterr().err


def _over_ceiling():
	limits = copy.deepcopy(proxy.WEB_EGRESS_LIMIT_CEILINGS)
	limits["probation"]["upload_bytes"] = 16385
	return limits


@pytest.mark.parametrize("mutate,token", [
	(lambda data: data["tiers"].update(pinned=["api.anthropic.com", "evil.example"]), "pinned_invalid"),
	(lambda data: data.update(limits=_over_ceiling()), "limits_invalid"),
	(lambda data: data["limits"].update(run_connections=True), "limits_invalid"),
	(lambda data: data["limits"].update(run_connections=0), "limits_invalid"),
	(lambda data: data["tiers"]["curated"].append("93.184.216.34"), "host_invalid"),
	(lambda data: data["tiers"]["curated"].append("xn--e1afmkfd.example"), "host_invalid"),
	(lambda data: data["tiers"]["curated"].append("*.example.org"), "host_invalid"),
	(lambda data: data["tiers"]["curated"].append("Docs.Python.org"), "host_invalid"),
	(lambda data: data.update(version=2), "config_version"),
	(lambda data: data.update(extra=1), "config_keys"),
	(lambda data: data["tiers"].pop("probation"), "tiers_invalid"),
	(lambda data: data["denylist"].pop("hosts"), "denylist_invalid"),
])
def test_web_config_loader_rejects(tmp_path, mutate, token):
	data = web_config_data()
	mutate(data)
	with pytest.raises(ValueError, match=token):
		proxy.load_web_egress_config(str(write_web_config(tmp_path, data)))


def test_web_config_loader_rejects_oversized_and_symlink(tmp_path):
	big = tmp_path / "big.json"
	big.write_bytes(b" " * (proxy.WEB_EGRESS_CONFIG_MAX_BYTES + 1))
	with pytest.raises(ValueError, match="config_too_large"):
		proxy.load_web_egress_config(str(big))
	real = write_web_config(tmp_path, web_config_data())
	link = tmp_path / "link.json"
	link.symlink_to(real)
	with pytest.raises(ValueError, match="config_unreadable"):
		proxy.load_web_egress_config(str(link))


def test_main_argv_contract(monkeypatch, tmp_path, capfd):
	for argv in (
		["proxy", "broker", "a", "b", "c"],
		["proxy", "web-broker", "a", "b"],
		["proxy", "unknown", "a", "b"],
		["proxy", "bridge", "x", "notaport"],
		["proxy", "bridge", "x", "0"],
		["proxy", "broker", str(tmp_path / "missing" / "s.sock"), "pypi.org"],
	):
		monkeypatch.setattr(proxy.sys, "argv", argv)
		assert proxy.main() == 2, argv
	assert "WEB_EGRESS" not in capfd.readouterr().err


def test_dependency_broker_output_is_unchanged(broker, capfd):
	assert b"403" in request(broker, b"CONNECT other.example:443 HTTP/1.1\r\n\r\n")
	err = capfd.readouterr().err
	assert "DEPENDENCY_PROXY outcome=refused host=other.example port=443 reason=host_not_allowed\n" in err
	assert "WEB_EGRESS" not in err


def test_splice_capped_counts_only_client_upload():
	left_client, left = socket.socketpair()
	right, right_peer = socket.socketpair()
	for sock in (left_client, right_peer):
		sock.settimeout(2)
	result = {}
	worker = threading.Thread(target=lambda: result.update(value=proxy.splice_capped(left, right, 10)))
	worker.start()
	right_peer.sendall(b"z" * 100)
	assert left_client.recv(512) == b"z" * 100
	left_client.sendall(b"abcd")
	assert right_peer.recv(512) == b"abcd"
	left_client.shutdown(socket.SHUT_WR)
	right_peer.shutdown(socket.SHUT_WR)
	worker.join(timeout=5)
	assert result["value"] == (4, False)
	for sock in (left_client, left, right, right_peer):
		sock.close()


def test_main_dispatches_valid_broker_and_bridge_argv_unchanged(monkeypatch, tmp_path):
	calls = []

	class FakeServer:
		def __init__(self, address, handler):
			calls.append((address, handler))

		def __enter__(self):
			return self

		def __exit__(self, *_exc):
			return False

		def serve_forever(self):
			calls.append(("serve", self))

	monkeypatch.setattr(proxy, "ThreadingUnixServer", FakeServer)
	monkeypatch.setattr(proxy, "ThreadingTCPServer", FakeServer)
	monkeypatch.setattr(proxy.os, "chmod", lambda *_args: None)
	sock = str(tmp_path / "b.sock")
	monkeypatch.setattr(proxy.sys, "argv", ["proxy", "broker", sock, "pypi.org,registry.npmjs.org"])
	assert proxy.main() == 0
	assert calls[0] == (sock, proxy.BrokerHandler)
	server = calls[1][1]
	assert server.allowed == {"pypi.org", "registry.npmjs.org"}
	calls.clear()
	monkeypatch.setattr(proxy.sys, "argv", ["proxy", "bridge", sock, "8443"])
	assert proxy.main() == 0
	assert calls[0] == (("127.0.0.1", 8443), proxy.BridgeHandler)
	assert calls[1][1].broker_path == sock


def test_web_broker_busy_refusal_is_a_web_egress_decision(tmp_path, monkeypatch, capfd):
	started = threading.Event()
	release = threading.Event()

	def hold_handler(self):
		started.set()
		release.wait(timeout=10)

	monkeypatch.setattr(proxy.WebBrokerHandler, "handle_tunnel", hold_handler)
	config = proxy.load_web_egress_config(str(write_web_config(tmp_path, web_config_data())))
	records = tmp_path / "rec.jsonl"
	recorder = proxy.WebEgressRecorder(str(records))
	path = str(tmp_path / "busy.sock")
	with proxy.ThreadingUnixServer(path, proxy.WebBrokerHandler) as server:
		proxy.web_egress_configure_server(server, config, recorder)
		server.slots = threading.BoundedSemaphore(1)
		worker = threading.Thread(target=server.serve_forever, daemon=True)
		worker.start()
		try:
			with socket.socket(socket.AF_UNIX) as first:
				first.connect(path)
				assert started.wait(timeout=2)
				with socket.socket(socket.AF_UNIX) as second:
					second.settimeout(2)
					second.connect(path)
					assert second.recv(512).startswith(b"HTTP/1.1 503")
		finally:
			release.set()
			server.shutdown()
			worker.join(timeout=2)
			recorder.close()
	row = wait_records(records, 1)[0]
	assert (row["host"], row["tier"], row["outcome"], row["reason"]) == ("invalid", "none", "refused", "busy")
	err = capfd.readouterr().err
	assert "WEB_EGRESS outcome=refused host=invalid tier=none reason=busy bytes_up=0" in err
	assert "DEPENDENCY_PROXY" not in err


def test_web_broker_stream_error_keeps_forwarded_upload_count(web_broker, fake_upstream, monkeypatch):
	def failing_splice(left, right, cap, progress=None):
		progress[0] = 7
		raise ConnectionResetError("reset")

	monkeypatch.setattr(proxy, "splice_capped", failing_splice)
	path, records = web_broker()
	assert b"200 Connection established" in web_connect(path, "docs.python.org")
	row = wait_records(records, 1)[0]
	assert (row["outcome"], row["reason"], row["bytes_up"]) == ("allowed", "stream_error", 7)


def test_web_recorder_reservation_keeps_room_for_admitted_connection(tmp_path):
	records = tmp_path / "rec.jsonl"
	records.write_bytes(b"\n" * (proxy.WEB_EGRESS_RECORDS_MAX_BYTES - proxy.WEB_EGRESS_RECORD_LINE_MAX - 10))
	recorder = proxy.WebEgressRecorder(str(records))
	try:
		assert recorder.reserve()
		assert not recorder.has_room() and not recorder.reserve()
		# A refusal record may not use the reserved room.
		assert not recorder.write("other.example", "none", "refused", "host_not_allowed", 0)
		assert recorder.write("pypi.org", "curated", "allowed", "ok", 5, reserved=True)
		assert recorder.reserved == 0
	finally:
		recorder.close()
	assert json.loads(records.read_text(encoding="utf-8").splitlines()[-1])["bytes_up"] == 5


def test_web_recorder_append_error_fails_closed(tmp_path, monkeypatch):
	recorder = proxy.WebEgressRecorder(str(tmp_path / "rec.jsonl"))
	real_write = os.write
	recorder_fd = recorder.fd

	def no_space(fd, data):
		# Fail only the recorder's own fd; other threads keep the real os.write.
		if fd != recorder_fd:
			return real_write(fd, data)
		raise OSError(28, "No space left on device")

	monkeypatch.setattr(proxy.os, "write", no_space)
	assert not recorder.write("pypi.org", "curated", "allowed", "ok", 1)
	assert recorder.failed and recorder.fd is None
	assert not recorder.has_room() and not recorder.reserve()
	recorder.close()


def test_web_broker_records_full_refuses_unlisted_hosts_too(web_broker, capfd):
	path, records = web_broker(records_prefill=b"\n" * (proxy.WEB_EGRESS_RECORDS_MAX_BYTES - 64))
	assert b"403" in web_connect(path, "other.example")
	time.sleep(0.2)
	err = capfd.readouterr().err
	assert "WEB_EGRESS outcome=refused host=other.example tier=none reason=records_full" in err
	assert "WEB_EGRESS outcome=unrecorded host=other.example tier=none reason=records_full" in err
	assert "host_not_allowed" not in err


@pytest.mark.parametrize("text,token", [
	('{"version": 1, "version": 1, "tiers": {}, "limits": {}, "denylist": {}}', "config_malformed"),
])
def test_web_config_loader_rejects_duplicate_keys(tmp_path, text, token):
	path = tmp_path / "dup.json"
	data = json.dumps(web_config_data())
	path.write_text(data.replace('"suffixes": ["pages.dev"]', '"suffixes": ["pages.dev"], "suffixes": []'), encoding="utf-8")
	assert '"suffixes": []' in path.read_text(encoding="utf-8")
	with pytest.raises(ValueError, match=token):
		proxy.load_web_egress_config(str(path))
	path.write_text(text, encoding="utf-8")
	with pytest.raises(ValueError, match=token):
		proxy.load_web_egress_config(str(path))


@pytest.mark.parametrize("tier", ["curated", "probation"])
def test_web_config_loader_rejects_pinned_host_in_looser_tier(tmp_path, tier):
	data = web_config_data(pinned=())
	data["tiers"][tier].append("api.anthropic.com")
	with pytest.raises(ValueError, match="pinned_invalid"):
		proxy.load_web_egress_config(str(write_web_config(tmp_path, data)))


def test_web_egress_log_keeps_long_hosts_whole(capfd):
	host = ".".join(["a" * 60] * 4) + ".org"
	assert proxy._web_egress_valid_host(host) and len(host) > 120
	proxy._web_egress_log("refused", host, "none", "host_not_allowed", 0)
	assert f"host={host} " in capfd.readouterr().err


def test_web_recorder_partial_write_then_error_keeps_valid_jsonl(tmp_path, monkeypatch):
	records = tmp_path / "rec.jsonl"
	recorder = proxy.WebEgressRecorder(str(records))
	assert recorder.write("pypi.org", "curated", "allowed", "ok", 1)
	real_write = os.write
	recorder_fd = recorder.fd
	calls = []

	def short_then_no_space(fd, data):
		if fd != recorder_fd:
			return real_write(fd, data)
		calls.append(len(data))
		if len(calls) == 1:
			return real_write(fd, bytes(data[:10]))
		raise OSError(28, "No space left on device")

	monkeypatch.setattr(proxy.os, "write", short_then_no_space)
	assert not recorder.write("docs.python.org", "curated", "allowed", "ok", 2)
	monkeypatch.undo()
	assert recorder.failed and recorder.fd is None
	lines = records.read_text(encoding="utf-8").splitlines()
	assert [json.loads(line)["host"] for line in lines] == ["pypi.org"]
	assert records.read_bytes().endswith(b"\n")


def test_splice_capped_counts_bytes_of_a_partial_send_that_raises():
	left_client, left = socket.socketpair()
	right_real, right_peer = socket.socketpair()

	class StallingUpstream:
		# Accepts 3 bytes of the chunk, then times out (as sendall() can).
		def __init__(self):
			self.calls = 0

		def fileno(self):
			return right_real.fileno()

		def send(self, view):
			self.calls += 1
			if self.calls == 1:
				return 3
			raise TimeoutError("stalled")

	progress = [0]
	try:
		left_client.sendall(b"abcdefgh")
		with pytest.raises(TimeoutError):
			proxy.splice_capped(left, StallingUpstream(), 100, progress)
		assert progress[0] == 3
	finally:
		for sock in (left_client, left, right_real, right_peer):
			sock.close()


def test_web_broker_rechecks_failed_recorder_before_connect(tmp_path, monkeypatch, capfd):
	config = proxy.load_web_egress_config(str(write_web_config(tmp_path, web_config_data())))
	recorder = proxy.WebEgressRecorder(str(tmp_path / "rec.jsonl"))
	connects = []

	def resolve_then_fail(_host):
		# Another worker's append fails while this worker resolves.
		recorder.failed = True
		return [WEB_VETTED]

	monkeypatch.setattr(proxy, "resolve_global", resolve_then_fail)
	monkeypatch.setattr(proxy, "connect_global", lambda addresses: connects.append(addresses))
	path = str(tmp_path / "recheck.sock")
	with proxy.ThreadingUnixServer(path, proxy.WebBrokerHandler) as server:
		proxy.web_egress_configure_server(server, config, recorder)
		worker = threading.Thread(target=server.serve_forever, daemon=True)
		worker.start()
		try:
			assert web_connect(path, "docs.python.org").startswith(b"HTTP/1.1 403")
		finally:
			server.shutdown()
			worker.join(timeout=2)
			recorder.close()
	assert connects == []
	assert "WEB_EGRESS outcome=refused host=docs.python.org tier=curated reason=records_full" in capfd.readouterr().err


def test_web_broker_main_logs_unusable_socket_path(tmp_path, capfd):
	config = write_web_config(tmp_path, web_config_data())
	missing = tmp_path / "missing" / "w.sock"
	assert proxy.web_egress_broker_main(str(missing), str(config), str(tmp_path / "rec.jsonl")) == 2
	assert "WEB_EGRESS outcome=invalid reason=socket_path" in capfd.readouterr().err
	assert not (tmp_path / "rec.jsonl").exists()


def test_web_config_loader_maps_deep_nesting_to_malformed(tmp_path):
	path = tmp_path / "deep.json"
	path.write_text("[" * 200000 + "]" * 200000, encoding="utf-8")
	with pytest.raises(ValueError, match="config_malformed"):
		proxy.load_web_egress_config(str(path))


def test_web_broker_rechecks_failed_recorder_after_connect(tmp_path, monkeypatch, capfd):
	config = proxy.load_web_egress_config(str(write_web_config(tmp_path, web_config_data())))
	recorder = proxy.WebEgressRecorder(str(tmp_path / "rec.jsonl"))
	peers = []

	def connect_then_fail(addresses):
		# Another worker's append fails while this worker connects.
		upstream, peer = socket.socketpair()
		peers.append(peer)
		recorder.failed = True
		return upstream

	monkeypatch.setattr(proxy, "resolve_global", lambda _host: [WEB_VETTED])
	monkeypatch.setattr(proxy, "connect_global", connect_then_fail)
	path = str(tmp_path / "recheck2.sock")
	with proxy.ThreadingUnixServer(path, proxy.WebBrokerHandler) as server:
		proxy.web_egress_configure_server(server, config, recorder)
		worker = threading.Thread(target=server.serve_forever, daemon=True)
		worker.start()
		try:
			assert web_connect(path, "docs.python.org").startswith(b"HTTP/1.1 403")
		finally:
			server.shutdown()
			worker.join(timeout=2)
			recorder.close()
	assert len(peers) == 1
	peers[0].settimeout(2)
	assert peers[0].recv(512) == b""
	peers[0].close()
	err = capfd.readouterr().err
	assert "WEB_EGRESS outcome=refused host=docs.python.org tier=curated reason=records_full" in err
	assert "outcome=allowed" not in err
