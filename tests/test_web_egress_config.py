"""Agent web egress list files and scripts/web_egress_config.py (Refs #10805, P1)."""

import importlib.util
import json
import os
import re
import shutil
import stat
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parents[1]


def _load(name: str, rel: str):
	spec = importlib.util.spec_from_file_location(name, REPO_ROOT / rel)
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


config = _load("web_egress_config", "scripts/web_egress_config.py")
proxy = _load("dependency_registry_proxy_for_web_egress", "scripts/dependency_registry_proxy.py")

LIST_FILES = (
	".github/ai/web_egress_allowlist.json",
	".github/ai/web_egress_probation.json",
	".github/ai/web_egress_denylist.json",
)

SEED_HOSTS = {
	"docs.python.org", "peps.python.org", "packaging.python.org", "pypi.org", "nodejs.org", "docs.npmjs.com",
	"www.npmjs.com", "www.typescriptlang.org", "developer.mozilla.org", "docs.github.com", "docs.docker.com",
	"docs.pytest.org", "www.mongodb.com", "docs.digitalocean.com", "developers.cloudflare.com",
	"docs.soliditylang.org", "hardhat.org", "code.claude.com", "docs.claude.com", "openrouter.ai", "opencode.ai",
}

# The plan's Denylist table, verbatim (all eight categories).
PLAN_DENYLIST = (
	"pastebin.com", "paste.ee", "hastebin.com", "ghostbin.com", "dpaste.org", "rentry.co", "gist.github.com",
	"gist.githubusercontent.com",
	"webhook.site", "requestbin.com", "pipedream.net", "beeceptor.com", "interact.sh", "oast.fun", "oast.pro",
	"oast.live", "burpcollaborator.net", "canarytokens.com",
	"ngrok.io", "ngrok-free.app", "ngrok.app", "trycloudflare.com", "loca.lt", "localtunnel.me", "serveo.net",
	"localhost.run",
	"bit.ly", "tinyurl.com", "t.co", "is.gd", "cutt.ly", "rebrand.ly",
	"duckdns.org", "no-ip.com", "ddns.net", "dynu.com", "freedns.afraid.org",
	"github.io", "githubusercontent.com", "vercel.app", "netlify.app", "pages.dev", "workers.dev", "herokuapp.com",
	"glitch.me", "replit.dev", "repl.co", "onrender.com", "fly.dev", "firebaseapp.com", "web.app",
	"azurewebsites.net", "blogspot.com",
	"s3.amazonaws.com", "amazonaws.com", "storage.googleapis.com", "blob.core.windows.net", "r2.dev",
	"digitaloceanspaces.com",
	"transfer.sh", "file.io", "0x0.st", "anonfiles.com",
)

# The plan's exact-match `hosts` row (Refs #11267): github.com serves pages any
# GitHub user writes, so it and its user-content companion hosts are denied by
# exact name. A suffix would also deny the curated docs.github.com.
PLAN_DENYLIST_HOSTS = ("api.github.com", "codeload.github.com", "github.com", "raw.github.com", "www.github.com")
# Q192 (2026-12-21): anyone can publish content there, and the review gates
# cannot tell; package installs use dependency_registry_proxy.py, not this list.
PLAN_DENYLIST_HOSTS += ("registry.npmjs.org",)
# Refs #11626 (issue #11627): the yarn mirror of the npm registry, same reasoning.
PLAN_DENYLIST_HOSTS += ("registry.yarnpkg.com",)


def _repo_json(rel: str) -> dict:
	return json.loads((REPO_ROOT / rel).read_text(encoding="utf-8"))


def _copy_root(tmp_path: Path) -> Path:
	root = tmp_path / "root"
	for rel in LIST_FILES:
		dest = root / rel
		dest.parent.mkdir(parents=True, exist_ok=True)
		shutil.copyfile(REPO_ROOT / rel, dest)
	# The committed probation list is rewritten by the daily review PRs, so the
	# fixture starts from an empty one; tests add the hosts they assert on.
	(root / ".github/ai/web_egress_probation.json").write_text('{"version": 1, "hosts": []}\n', encoding="utf-8")
	return root


def test_repo_lists_pass_validate(capfd):
	assert config.main(["validate", "--root", str(REPO_ROOT)]) == 0
	assert "outcome=invalid" not in capfd.readouterr().err


def test_seed_and_denylist_contents():
	allowlist = _repo_json(".github/ai/web_egress_allowlist.json")
	assert set(allowlist["hosts"]) == SEED_HOSTS
	assert allowlist["limits"] == config.WEB_EGRESS_LIMIT_CEILINGS
	# Shape only: the daily review PRs add hosts to the committed probation list;
	# test_repo_lists_pass_validate validates its entries.
	probation = _repo_json(".github/ai/web_egress_probation.json")
	assert probation["version"] == 1 and isinstance(probation["hosts"], list)
	denylist = _repo_json(".github/ai/web_egress_denylist.json")
	assert set(denylist) == {"version", "suffixes", "hosts"} and denylist["version"] == 1
	assert set(denylist["suffixes"]) == set(PLAN_DENYLIST)
	assert set(denylist["hosts"]) == set(PLAN_DENYLIST_HOSTS)


def test_package_registry_hosts_are_denied():
	# Refs #11626 (issue #11627): public package registries accept uploads from
	# any account, and the web broker's proxy variables reach every process in
	# the agent container, so a probation entry would let curl/npm/python read
	# and write publisher-controlled content. Exact hosts keep the curated npm
	# docs reachable.
	denylist = _repo_json(".github/ai/web_egress_denylist.json")
	probation = _repo_json(".github/ai/web_egress_probation.json")
	probation_hosts = {item if isinstance(item, str) else item["host"] for item in probation["hosts"]}
	for host in ("registry.npmjs.org", "registry.yarnpkg.com"):
		assert config.web_egress_host_denied(host, denylist), host
		assert host not in probation_hosts, host
	for host in ("docs.npmjs.com", "www.npmjs.com"):
		assert not config.web_egress_host_denied(host, denylist), host


def test_no_seed_host_matches_the_denylist():
	denylist = _repo_json(".github/ai/web_egress_denylist.json")
	assert [host for host in SEED_HOSTS if config.web_egress_host_denied(host, denylist)] == []
	assert not config.web_egress_host_denied("api.anthropic.com", denylist)


@pytest.mark.parametrize("entry", PLAN_DENYLIST)
def test_every_denylist_entry_and_its_subdomains_match(entry):
	denylist = _repo_json(".github/ai/web_egress_denylist.json")
	assert config.web_egress_host_denied(entry, denylist)
	assert config.web_egress_host_denied("x." + entry, denylist)
	# A label that only ends with the entry's text is not a subdomain.
	assert not config.web_egress_host_denied("x" + entry, {"suffixes": [entry], "hosts": []})


@pytest.mark.parametrize("host", PLAN_DENYLIST_HOSTS)
def test_every_denylist_exact_host_matches_only_itself(host):
	denylist = _repo_json(".github/ai/web_egress_denylist.json")
	assert config.web_egress_host_denied(host, denylist)
	exact_only = {"suffixes": [], "hosts": list(denylist["hosts"])}
	assert config.web_egress_host_denied(host, exact_only)
	# Exact entries do not reach subdomains: the curated docs.github.com stays allowed.
	assert not config.web_egress_host_denied("docs.github.com", exact_only)
	assert not config.web_egress_host_denied("x." + host, exact_only)
	assert not config.web_egress_host_denied("docs.github.com", denylist)


def _set(rel, mutate):
	def apply(root: Path) -> None:
		path = root / rel
		data = json.loads(path.read_text(encoding="utf-8"))
		mutate(data)
		path.write_text(json.dumps(data), encoding="utf-8")
	return apply


def _raw(rel, text):
	def apply(root: Path) -> None:
		(root / rel).write_text(text, encoding="utf-8")
	return apply


ALLOW = ".github/ai/web_egress_allowlist.json"
PROB = ".github/ai/web_egress_probation.json"
DENY = ".github/ai/web_egress_denylist.json"


@pytest.mark.parametrize("apply,file,token", [
	(_raw(ALLOW, "{not json"), "web_egress_allowlist.json", "malformed"),
	(_raw(DENY, "[]"), "web_egress_denylist.json", "keys_invalid"),
	(_set(ALLOW, lambda d: d.update(version=2)), "web_egress_allowlist.json", "version_invalid"),
	(_set(PROB, lambda d: d.update(extra=[])), "web_egress_probation.json", "keys_invalid"),
	(_set(DENY, lambda d: d.pop("hosts")), "web_egress_denylist.json", "keys_invalid"),
	(_set(ALLOW, lambda d: d["hosts"].append("pypi.org")), "web_egress_allowlist.json", "host_duplicate"),
	(_set(PROB, lambda d: d["hosts"].append("1.2.3.4")), "web_egress_probation.json", "host_invalid"),
	(_set(PROB, lambda d: d["hosts"].append("xn--e1afmkfd.example")), "web_egress_probation.json", "host_invalid"),
	(_set(PROB, lambda d: d["hosts"].append("*.example.org")), "web_egress_probation.json", "host_invalid"),
	(_set(PROB, lambda d: d["hosts"].append("Example.org")), "web_egress_probation.json", "host_invalid"),
	(_set(ALLOW, lambda d: d["limits"]["curated"].update(connections=41)), "web_egress_allowlist.json", "limits_invalid"),
	(_set(ALLOW, lambda d: d["limits"].update(run_connections=101)), "web_egress_allowlist.json", "limits_invalid"),
	(_set(ALLOW, lambda d: d["limits"].pop("pinned")), "web_egress_allowlist.json", "limits_invalid"),
	(_set(ALLOW, lambda d: d["hosts"].append("evil.pages.dev")), "web_egress_allowlist.json", "denylisted_host"),
	(_set(PROB, lambda d: d["hosts"].append("pastebin.com")), "web_egress_probation.json", "denylisted_host"),
	(_set(PROB, lambda d: d["hosts"].append("github.com")), "web_egress_probation.json", "denylisted_host"),
])
def test_validate_fails_on_malformed_lists(tmp_path, capfd, apply, file, token):
	root = _copy_root(tmp_path)
	apply(root)
	assert config.main(["validate", "--root", str(root)]) == 1
	assert f"WEB_EGRESS outcome=invalid file={file} reason={token}" in capfd.readouterr().err


def test_validate_fails_on_missing_or_symlinked_list(tmp_path, capfd):
	root = _copy_root(tmp_path)
	(root / PROB).unlink()
	assert config.main(["validate", "--root", str(root)]) == 1
	(root / PROB).symlink_to(REPO_ROOT / PROB)
	assert config.main(["validate", "--root", str(root)]) == 1
	assert "reason=unreadable" in capfd.readouterr().err


def test_build_writes_tiers_and_drops_denylisted_hosts(tmp_path, capfd):
	root = _copy_root(tmp_path)
	_set(ALLOW, lambda d: d["hosts"].append("evil.pages.dev"))(root)
	_set(PROB, lambda d: d["hosts"].extend(["example.org", "pypi.org", "x.bit.ly", "github.com"]))(root)
	out = tmp_path / "broker.json"
	assert config.main(["build", "--root", str(root), "--out", str(out)]) == 0
	built = json.loads(out.read_text(encoding="utf-8"))
	assert stat.S_IMODE(os.stat(out).st_mode) == 0o600
	assert built["tiers"]["pinned"] == ["api.anthropic.com"]
	assert set(built["tiers"]["curated"]) == SEED_HOSTS
	assert built["tiers"]["probation"] == ["example.org"]
	assert built["limits"] == config.WEB_EGRESS_LIMIT_CEILINGS
	assert set(built["denylist"]["suffixes"]) == set(PLAN_DENYLIST)
	assert set(built["denylist"]["hosts"]) == set(PLAN_DENYLIST_HOSTS)
	err = capfd.readouterr().err
	assert "WEB_EGRESS outcome=dropped host=evil.pages.dev tier=curated reason=denylist bytes_up=0" in err
	assert "WEB_EGRESS outcome=dropped host=x.bit.ly tier=probation reason=denylist bytes_up=0" in err
	assert "WEB_EGRESS outcome=dropped host=github.com tier=probation reason=denylist bytes_up=0" in err
	# The proxy accepts what build writes.
	loaded = proxy.load_web_egress_config(str(out))
	assert loaded["host_tiers"]["api.anthropic.com"] == "pinned"
	assert loaded["host_tiers"]["example.org"] == "probation"
	assert "evil.pages.dev" not in loaded["host_tiers"]


def test_build_refuses_symlinked_out_and_invalid_lists(tmp_path, capfd):
	root = _copy_root(tmp_path)
	target = tmp_path / "target.txt"
	target.write_text("keep", encoding="utf-8")
	out = tmp_path / "broker.json"
	out.symlink_to(target)
	assert config.main(["build", "--root", str(root), "--out", str(out)]) == 1
	assert target.read_text(encoding="utf-8") == "keep"
	assert "reason=out_symlink" in capfd.readouterr().err
	_raw(ALLOW, "{")(root)
	fresh = tmp_path / "fresh.json"
	assert config.main(["build", "--root", str(root), "--out", str(fresh)]) == 1
	assert not fresh.exists()


def test_cli_usage_exit_code():
	with pytest.raises(SystemExit) as raised:
		config.main([])
	assert raised.value.code == 2


def test_proxy_and_config_share_host_pattern_and_ceilings():
	assert config.HOST_RE.pattern == proxy.HOST_RE.pattern
	assert config.WEB_EGRESS_LIMIT_CEILINGS == proxy.WEB_EGRESS_LIMIT_CEILINGS
	assert config.WEB_EGRESS_PINNED_HOSTS == proxy.WEB_EGRESS_PINNED_HOSTS


# --- staging contract ---------------------------------------------------------

def test_ai_engine_stages_files_as_optional():
	text = (REPO_ROOT / "scripts" / "ai_engine.sh").read_text(encoding="utf-8")
	block = re.search(r"_AI_ENGINE_SUPPORT_OPTIONAL=\((.*?)\)", text, re.S)
	assert block
	names = block.group(1).split()
	for rel in ("scripts/web_egress_config.py", *LIST_FILES):
		assert rel in names
	required = re.search(r"_AI_ENGINE_SUPPORT_REQUIRED=\((.*?)\)", text, re.S).group(1)
	assert "web_egress" not in required


def test_review_support_staging_gets_files():
	text = (REPO_ROOT / "scripts" / "stage_workflow_support.sh").read_text(encoding="utf-8")
	assert re.search(r'(?m)^OPTIONAL_BOOTSTRAP_SCRIPTS="\$\{OPTIONAL_BOOTSTRAP_SCRIPTS\} web_egress_config\.py"$', text)
	# The launchers source web_egress_launch.sh from the staged support
	# directory (stage_support_for_phase.sh reuses this bundle); without it
	# every staged run logs reason=launcher_missing.
	assert re.search(r'(?m)^OPTIONAL_BOOTSTRAP_SCRIPTS="\$\{OPTIONAL_BOOTSTRAP_SCRIPTS\} web_egress_launch\.sh"$', text)
	assert "for web_egress_list_name in web_egress_allowlist.json web_egress_probation.json web_egress_denylist.json; do" in text
	assert 'install -D -m 0644 "${web_egress_list_src}" "${SUPPORT_ROOT_DIR}/.github/ai/${web_egress_list_name}"' in text
	assert "REQUIRED_BOOTSTRAP_SCRIPTS=" in text
	assert not re.search(r'(?m)^REQUIRED_BOOTSTRAP_SCRIPTS="[^"]*web_egress', text)


@pytest.mark.parametrize("phase", ["clarify", "plan", "clarify_respond", "implement"])
def test_phase_helper_lists_config_as_optional(phase):
	text = (REPO_ROOT / "scripts" / "stage_support_for_phase.sh").read_text(encoding="utf-8")
	block = re.search(r"^\t" + re.escape(phase) + r"\)\n(.*?)^\t\t;;", text, re.M | re.S)
	assert block
	optional = re.search(r"stage_support_optional_scripts=\((.*?)\)", block.group(1), re.S).group(1).split()
	required = re.search(r"stage_support_required_scripts=\((.*?)\)", block.group(1), re.S).group(1).split()
	assert "web_egress_config.py" in optional
	assert "web_egress_config.py" not in required


@pytest.mark.parametrize("workflow", [
	"clarify.yml", "plan.yml", "implement.yml", "orchestrate.yml", "orchestrate_poll.yml", "orchestrate_clarify_respond.yml",
])
def test_workflows_copy_config_fail_open(workflow):
	text = (REPO_ROOT / ".github" / "workflows" / workflow).read_text(encoding="utf-8")
	loops = re.findall(r"(?ms)^(\s+)for f in ([^\n]*\bweb_egress_config\.py\b[^\n]*); do\n(.*?)^\1done$", text)
	assert len(loops) == 1, workflow
	_, names, body = loops[0]
	assert "gh_helpers.sh" not in names
	assert "continue" in body and "::notice::" in body and "exit 1" not in body


def test_no_launcher_starts_web_broker():
	# Phase 2 (Refs #10805): scripts/web_egress_launch.sh is the one launcher
	# that runs `proxy.py web-broker ...`; every Claude launch path goes
	# through it, so prose mentions of the web-broker elsewhere are fine but
	# no other file may invoke the mode.
	allowed = {"scripts/dependency_registry_proxy.py", "scripts/web_egress_config.py", "scripts/web_egress_launch.sh"}
	invocation = re.compile(r"web-broker\s+[\"'$/]")
	offenders = []
	for base in ("scripts", ".github/workflows", ".github/actions", "workflow-templates"):
		root = REPO_ROOT / base
		if not root.is_dir():
			continue
		for path in root.rglob("*"):
			if not path.is_file() or path.suffix not in {".sh", ".py", ".yml", ".yaml"}:
				continue
			rel = path.relative_to(REPO_ROOT).as_posix()
			if rel in allowed:
				continue
			if invocation.search(path.read_text(encoding="utf-8", errors="replace")):
				offenders.append(rel)
	assert offenders == []
	assert invocation.search((REPO_ROOT / "scripts" / "web_egress_launch.sh").read_text(encoding="utf-8"))


def test_validate_rejects_duplicate_json_keys(tmp_path, capfd):
	# A second, empty "suffixes" key would otherwise silently drop the denylist.
	root = _copy_root(tmp_path)
	path = root / DENY
	text = path.read_text(encoding="utf-8")
	# Append the duplicate after the last key (the "hosts" array is no longer empty, Refs #11267).
	closing = text.rstrip().rindex("}")
	path.write_text(text[:closing].rstrip() + ', "suffixes": []\n}\n', encoding="utf-8")
	assert '"suffixes": []' in path.read_text(encoding="utf-8")
	assert config.main(["validate", "--root", str(root)]) == 1
	assert "WEB_EGRESS outcome=invalid file=web_egress_denylist.json reason=malformed" in capfd.readouterr().err


def test_build_keeps_pinned_host_out_of_curated(tmp_path):
	root = _copy_root(tmp_path)
	_set(ALLOW, lambda d: d["hosts"].append("api.anthropic.com"))(root)
	out = tmp_path / "broker.json"
	assert config.main(["build", "--root", str(root), "--out", str(out)]) == 0
	built = json.loads(out.read_text(encoding="utf-8"))
	assert built["tiers"]["pinned"] == ["api.anthropic.com"]
	assert "api.anthropic.com" not in built["tiers"]["curated"]
	assert proxy.load_web_egress_config(str(out))["host_tiers"]["api.anthropic.com"] == "pinned"


def test_validate_maps_deep_nesting_to_malformed(tmp_path, capfd):
	root = _copy_root(tmp_path)
	_raw(PROB, "[" * 200000 + "]" * 200000)(root)
	assert config.main(["validate", "--root", str(root)]) == 1
	assert "WEB_EGRESS outcome=invalid file=web_egress_probation.json reason=malformed" in capfd.readouterr().err


# --- probation entry objects (issue #11083, Refs #10805 P5) -------------------

FULL_ENTRY = {
	"host": "example.org",
	"added_at": "2026-12-01",
	"last_seen_at": "2026-12-09",
	"evidence": {
		"runs": 3,
		"days": 2,
		"tranco_rank": 1234,
		"run_urls": ["https://github.com/owner/repo/actions/runs/1"],
		"repos": ["owner/repo"],
		"subjects": ["owner/repo#12"],
		"registered_at": "2001-05-06",
		"gate_version": "p5-1",
	},
}


def test_probation_object_entries_validate_and_build_host_strings(tmp_path):
	root = _copy_root(tmp_path)
	_set(PROB, lambda d: d["hosts"].extend(["legacy.example.com", FULL_ENTRY, {"host": "bare.example.net"}]))(root)
	assert config.main(["validate", "--root", str(root)]) == 0
	loaded = config.load_web_egress_list(str(root / PROB), "probation")
	assert loaded["hosts"] == ["legacy.example.com", "example.org", "bare.example.net"]
	assert loaded["legacy_hosts"] == ["legacy.example.com"]
	assert loaded["entries"][0] == {"host": "legacy.example.com"}
	assert loaded["entries"][1] == FULL_ENTRY
	out = tmp_path / "broker.json"
	assert config.main(["build", "--root", str(root), "--out", str(out)]) == 0
	built = json.loads(out.read_text(encoding="utf-8"))
	assert built["tiers"]["probation"] == ["bare.example.net", "example.org", "legacy.example.com"]
	assert all(isinstance(host, str) for host in built["tiers"]["probation"])
	assert proxy.load_web_egress_config(str(out))["host_tiers"]["example.org"] == "probation"


def _entry(**changes):
	entry = json.loads(json.dumps(FULL_ENTRY))
	evidence = changes.pop("evidence", None)
	if isinstance(evidence, dict):
		entry["evidence"].update(evidence)
	elif evidence is not None:
		entry["evidence"] = evidence
	entry.update(changes)
	return entry


@pytest.mark.parametrize("item,token", [
	(_entry(note="x"), "entry_keys_invalid"),
	({"added_at": "2026-12-01"}, "entry_keys_invalid"),
	(["example.org"], "entry_keys_invalid"),
	(_entry(host="Example.org"), "host_invalid"),
	(_entry(host="1.2.3.4"), "host_invalid"),
	(_entry(host=7), "host_invalid"),
	(_entry(added_at="2026-13-01"), "date_invalid"),
	(_entry(last_seen_at="2026-12-01T00:00:00Z"), "date_invalid"),
	(_entry(evidence={"extra": 1}), "evidence_invalid"),
	(_entry(evidence={"runs": True}), "evidence_invalid"),
	(_entry(evidence={"runs": -1}), "evidence_invalid"),
	(_entry(evidence={"tranco_rank": 0}), "evidence_invalid"),
	(_entry(evidence={"run_urls": ["https://x/" + str(i) for i in range(11)]}), "evidence_invalid"),
	(_entry(evidence={"repos": ["a/b"] * 21}), "evidence_invalid"),
	(_entry(evidence={"subjects": ["has space"]}), "evidence_invalid"),
	(_entry(evidence={"gate_version": "`x`"}), "evidence_invalid"),
	(_entry(evidence={"gate_version": "x" * 201}), "evidence_invalid"),
	(_entry(evidence={"registered_at": "yesterday"}), "evidence_invalid"),
	(_entry(evidence="runs=3"), "evidence_invalid"),
])
def test_probation_object_entries_fail_closed(tmp_path, capfd, item, token):
	root = _copy_root(tmp_path)
	_set(PROB, lambda d: d["hosts"].append(item))(root)
	assert config.main(["validate", "--root", str(root)]) == 1
	assert f"WEB_EGRESS outcome=invalid file=web_egress_probation.json reason={token}" in capfd.readouterr().err


def test_probation_duplicate_across_string_and_object_forms(tmp_path, capfd):
	root = _copy_root(tmp_path)
	_set(PROB, lambda d: d["hosts"].extend(["example.org", {"host": "example.org"}]))(root)
	assert config.main(["validate", "--root", str(root)]) == 1
	assert "file=web_egress_probation.json reason=host_duplicate" in capfd.readouterr().err


def test_probation_object_on_denylist_fails_validate(tmp_path, capfd):
	root = _copy_root(tmp_path)
	_set(PROB, lambda d: d["hosts"].append({"host": "x.pastebin.com"}))(root)
	assert config.main(["validate", "--root", str(root)]) == 1
	assert "file=web_egress_probation.json reason=denylisted_host" in capfd.readouterr().err


@pytest.mark.parametrize("rel,file", [(ALLOW, "web_egress_allowlist.json"), (DENY, "web_egress_denylist.json")])
def test_allowlist_and_denylist_still_reject_object_items(tmp_path, capfd, rel, file):
	root = _copy_root(tmp_path)
	_set(rel, lambda d: d["hosts"].append({"host": "example.org"}))(root)
	assert config.main(["validate", "--root", str(root)]) == 1
	assert f"file={file} reason=host_invalid" in capfd.readouterr().err
