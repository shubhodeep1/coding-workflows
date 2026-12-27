"""Daily web egress allowlist review: scripts/web_egress_allowlist_review.py (issue #11083, Refs #10805 P5).

The GitHub artifact reads (`gh api`) and the public lookups (Tranco, PSL,
RDAP) are replaced by in-memory fakes; delivery runs against a local bare
remote with a stub delivery helper.
"""

import datetime
import importlib.util
import io
import json
import os
import shutil
import stat
import subprocess
import zipfile
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "web_egress_allowlist_review.py"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "workflow-log-analysis.yml"
LIST_FILES = (
	".github/ai/web_egress_allowlist.json",
	".github/ai/web_egress_probation.json",
	".github/ai/web_egress_denylist.json",
)
PROB = ".github/ai/web_egress_probation.json"


def _load():
	spec = importlib.util.spec_from_file_location("web_egress_allowlist_review", SCRIPT)
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


review = _load()
config = review.wec

NOW = datetime.datetime.now(datetime.timezone.utc)
TODAY = NOW.date()
PSL = "// comment\ncom\norg\nnet\nio\ngithub.io\n*.ck\n!www.ck\n"
REGISTERED = {"good.com": "2001-01-01T00:00:00Z", "young.com": (NOW - datetime.timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")}
for _name in ("a.com", "b.com", "c.com", "d.com", "seen.org"):
	REGISTERED[_name] = "2001-01-01T00:00:00Z"
TRANCO = ["good.com", "young.com", "a.com", "b.com", "c.com", "d.com", "seen.org"]


def _ts(days_ago: int = 0) -> str:
	return (NOW - datetime.timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%S.000000Z")


def _record(host: str, outcome: str = "refused", reason: str = "host_not_allowed", tier: str = "none", subject: str = "12", days_ago: int = 0) -> dict:
	return {"v": 1, "ts": _ts(days_ago), "host": host, "tier": tier, "outcome": outcome, "reason": reason, "bytes_up": 0,
		"role": "implement", "engine": "claude", "repo": "owner/repo", "run_id": "1", "workflow": "w", "job": "j", "subject": subject}


def _zip(members: dict) -> bytes:
	buffer = io.BytesIO()
	with zipfile.ZipFile(buffer, "w") as archive:
		for name, text in members.items():
			archive.writestr(name, text)
	return buffer.getvalue()


def _jsonl(records: list) -> str:
	return "".join(json.dumps(item) + "\n" if isinstance(item, dict) else item for item in records)


def _tranco_zip() -> bytes:
	return _zip({"top-1m.csv": "".join(f"{rank},{name}\n" for rank, name in enumerate(TRANCO, 1))})


class Fake:
	def __init__(self, artifacts: list, fail_lookups: bool = False) -> None:
		# artifacts: list of (records list | raw zip bytes, overrides dict)
		self.listing = []
		self.blobs = {}
		self.downloads = []
		self.urls = []
		self.fail_lookups = fail_lookups
		for index, (content, overrides) in enumerate(artifacts, 1):
			blob = content if isinstance(content, bytes) else _zip({"records-c1.jsonl": _jsonl(content)})
			item = {
				"id": index, "name": f"web-egress-{index}-job-1", "expired": False, "created_at": _ts(0)[:19] + "Z",
				"size_in_bytes": len(blob), "workflow_run": {"id": 1000 + index, "repository_id": 7, "head_repository_id": 7},
			}
			item.update(overrides)
			self.listing.append(item)
			self.blobs[index] = blob

	def gh_api(self, path: str, limit: int) -> bytes:
		if path.startswith("repos/owner/repo/actions/artifacts?"):
			page = int(path.rsplit("page=", 1)[1])
			return json.dumps({"artifacts": self.listing if page == 1 else []}).encode()
		if "/actions/artifacts?" in path:
			raise RuntimeError("gh_failed")
		artifact_id = int(path.split("/actions/artifacts/", 1)[1].split("/", 1)[0])
		self.downloads.append(artifact_id)
		return self.blobs[artifact_id]

	def http_get(self, url: str, limit: int) -> bytes:
		self.urls.append(url)
		if self.fail_lookups:
			raise review.LookupFailed("down")
		if url == review.PSL_URL:
			return PSL.encode()
		if url == review.TRANCO_URL:
			return _tranco_zip()
		domain = url.rsplit("/", 1)[1]
		if domain not in REGISTERED:
			raise review.LookupFailed("404")
		return json.dumps({"events": [{"eventAction": "registration", "eventDate": REGISTERED[domain]}]}).encode()


@pytest.fixture
def env(tmp_path, monkeypatch):
	root = tmp_path / "root"
	for rel in LIST_FILES:
		dest = root / rel
		dest.parent.mkdir(parents=True, exist_ok=True)
		shutil.copyfile(REPO_ROOT / rel, dest)
	# Start from an empty probation list: the committed one is rewritten by the
	# daily review PRs. Tests that need entries pass probation= to _run.
	(root / PROB).write_text('{"version": 1, "hosts": []}\n', encoding="utf-8")
	(root / ".github" / "ai" / "consumer_repos.json").write_text('["other/consumer", "bad repo"]\n', encoding="utf-8")
	work = tmp_path / "work"
	output = tmp_path / "github_output"
	for name in list(os.environ):
		if name.startswith("WEB_EGRESS_") or name.startswith("TG_"):
			monkeypatch.delenv(name, raising=False)
	monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
	monkeypatch.setenv("GITHUB_OUTPUT", str(output))
	monkeypatch.setenv("GITHUB_SERVER_URL", "https://github.com")
	# Pin the script's clock to this module's NOW (#11253): TODAY is taken at
	# import, so a shard that crosses midnight UTC otherwise compares dates
	# from two different days.
	monkeypatch.setattr(review, "_now", lambda: NOW)
	return {"root": root, "work": work, "output": output, "monkeypatch": monkeypatch}


def _run(env, fake: Fake, *, probation: dict | None = None, **settings) -> dict:
	if probation is not None:
		(env["root"] / PROB).write_text(json.dumps(probation), encoding="utf-8")
	for key, value in settings.items():
		env["monkeypatch"].setenv(key, value)
	env["monkeypatch"].setattr(review, "gh_api", fake.gh_api)
	env["monkeypatch"].setattr(review, "http_get", fake.http_get)
	if env["output"].exists():
		env["output"].unlink()
	assert review.main(["review", "--root", str(env["root"]), "--workdir", str(env["work"])]) == 0
	outputs = {}
	for line in env["output"].read_text(encoding="utf-8").splitlines():
		key, _, value = line.partition("=")
		outputs[key] = value
	return outputs


def _probation_out(env) -> dict:
	return json.loads((env["work"] / "probation.json").read_text(encoding="utf-8"))


def _two_runs(host: str) -> list:
	return [([_record(host)], {}), ([_record(host, subject="13")], {})]


# --- PSL matcher --------------------------------------------------------------

def test_registrable_domain_handles_rules_wildcards_and_exceptions():
	psl = review.parse_psl(PSL)
	assert review.registrable_domain("a.b.example.com", psl) == "example.com"
	assert review.registrable_domain("example.com", psl) == "example.com"
	assert review.registrable_domain("evil.github.io", psl) == "evil.github.io"
	assert review.registrable_domain("x.y.ck", psl) == "x.y.ck"
	assert review.registrable_domain("y.ck", psl) is None
	assert review.registrable_domain("a.www.ck", psl) == "www.ck"
	assert review.registrable_domain("github.io", psl) is None


# --- review -------------------------------------------------------------------

def test_review_adds_a_qualified_host_with_evidence(env, capsys):
	outputs = _run(env, Fake(_two_runs("api.good.com")))
	out = capsys.readouterr().out
	assert outputs["changed"] == "true" and outputs["alert"] == "true" and outputs["day"] == TODAY.isoformat()
	assert "WEB_EGRESS_REVIEW host=api.good.com outcome=added reason=gates_passed runs=2" in out
	assert "WEB_EGRESS_REVIEW repo=other/consumer outcome=skipped reason=artifact_list_failed" in out
	data = _probation_out(env)
	entry = data["hosts"][-1]
	assert entry["host"] == "api.good.com"
	assert entry["added_at"] == entry["last_seen_at"] == TODAY.isoformat()
	assert entry["evidence"]["runs"] == 2 and entry["evidence"]["tranco_rank"] == 1
	assert entry["evidence"]["registered_at"] == "2001-01-01"
	assert entry["evidence"]["run_urls"] == ["https://github.com/owner/repo/actions/runs/1001", "https://github.com/owner/repo/actions/runs/1002"]
	assert entry["evidence"]["subjects"] == ["owner/repo#12", "owner/repo#13"]
	# The output is a valid probation list.
	path = env["work"] / "check" / "web_egress_probation.json"
	path.parent.mkdir()
	shutil.copyfile(env["work"] / "probation.json", path)
	assert config.load_web_egress_list(str(path), "probation")["hosts"] == ["api.good.com"]
	report = (env["work"] / "report.md").read_text(encoding="utf-8")
	assert "`api.good.com` | added | gates_passed" in report
	assert "api.good.com" in (env["work"] / "alert.txt").read_text(encoding="utf-8")


def test_demand_thresholds_and_listed_hosts(env, capsys):
	fake = Fake([([_record("api.good.com"), _record("pypi.org")], {})])
	outputs = _run(env, fake)
	out = capsys.readouterr().out
	assert "host=api.good.com outcome=rejected reason=below_min_runs" in out
	assert "host=pypi.org" not in out
	assert outputs["changed"] == "false" and outputs["alert"] == "false"
	assert fake.urls == []
	_run(env, Fake([([_record("api.good.com", subject="")], {}), ([_record("api.good.com", subject="")], {})]))
	assert "reason=below_min_subjects" in capsys.readouterr().out


@pytest.mark.parametrize("host,reason", [
	("x.pastebin.com", "denylist"),
	("github.com", "denylist"),
	("gist.github.com", "denylist"),
	("afraid.org", "denylist_parent"),
	("unranked.com", "tranco_rank"),
	("www.young.com", "domain_age"),
	("y.ck", "no_registrable"),
])
def test_each_gate_rejects(env, capsys, host, reason):
	outputs = _run(env, Fake(_two_runs(host)))
	assert f"host={host} outcome=rejected reason={reason}" in capsys.readouterr().out
	assert outputs["changed"] == "false"
	assert not (env["work"] / "probation.json").exists()


class _NoLookups:
	def psl(self):
		raise AssertionError("psl lookup")

	def tranco(self):
		raise AssertionError("tranco lookup")

	def registered_at(self, domain):
		raise AssertionError("rdap lookup")


def test_gate_host_denylist_parent_skips_lookups():
	# Refs #11279: a parent of a denylist entry is refused before any lookup.
	deny = {"hosts": [], "suffixes": ["freedns.afraid.org"]}
	assert review.gate_host("afraid.org", deny, _NoLookups(), TODAY, 365) == {"ok": False, "reason": "denylist_parent"}
	exact = {"hosts": ["api.example.com"], "suffixes": []}
	assert review.gate_host("example.com", exact, _NoLookups(), TODAY, 365) == {"ok": False, "reason": "denylist_parent"}
	assert not config.web_egress_host_is_denylist_parent("notafraid.org", deny)
	assert not config.web_egress_host_is_denylist_parent("freedns.afraid.org.evil", deny)
	assert not config.web_egress_host_is_denylist_parent("freedns.afraid.org", deny)


def test_revalidate_rejects_denylist_parent():
	deny = {"hosts": ["api.example.com"], "suffixes": ["freedns.afraid.org"]}
	assert review._revalidate(review._probation_text(["afraid.org"]), deny) is False
	assert review._revalidate(review._probation_text([{"host": "example.com"}]), deny) is False
	assert review._revalidate(review._probation_text(["example.org"]), deny) is True


def test_lookup_failure_fails_closed(env, capsys):
	outputs = _run(env, Fake(_two_runs("api.good.com"), fail_lookups=True))
	assert "host=api.good.com outcome=rejected reason=lookup_failed" in capsys.readouterr().out
	assert outputs["changed"] == "false"


def test_circuit_opens_above_the_daily_cap(env, capsys):
	artifacts = []
	for host in ("a.com", "b.com", "c.com", "d.com"):
		artifacts += _two_runs(host)
	outputs = _run(env, Fake(artifacts))
	out = capsys.readouterr().out
	assert "WEB_EGRESS_REVIEW outcome=circuit_open" in out
	assert "outcome=added" not in out
	assert outputs["changed"] == "false" and outputs["alert"] == "true"
	alert = (env["work"] / "alert.txt").read_text(encoding="utf-8")
	assert "circuit open" in alert and "a.com" in alert and "d.com" in alert


def test_refresh_expiry_and_legacy_strings(env, capsys):
	old = (TODAY - datetime.timedelta(days=100)).isoformat()
	stale = (TODAY - datetime.timedelta(days=20)).isoformat()
	recent = (TODAY - datetime.timedelta(days=3)).isoformat()
	probation = {"version": 1, "hosts": [
		"legacy.org",
		{"host": "old.org", "added_at": old, "last_seen_at": old},
		{"host": "seen.org", "added_at": old, "last_seen_at": stale},
		{"host": "fresh.org", "added_at": recent, "last_seen_at": recent},
		{"host": "undated.org"},
	]}
	records = [_record("seen.org", outcome="allowed", reason="ok", tier="probation"),
		_record("fresh.org", outcome="allowed", reason="ok", tier="probation"),
		_record("legacy.org", outcome="allowed", reason="ok", tier="probation")]
	# Every listing must succeed for expiry to run.
	(env["root"] / ".github" / "ai" / "consumer_repos.json").write_text("[]\n", encoding="utf-8")
	outputs = _run(env, Fake([(records, {})]), probation=probation)
	out = capsys.readouterr().out
	assert "host=old.org outcome=expired" in out
	assert "host=seen.org outcome=refreshed" in out
	assert "host=fresh.org outcome=refreshed" not in out
	assert outputs["changed"] == "true"
	hosts = _probation_out(env)["hosts"]
	assert hosts[0] == "legacy.org"
	assert {"host": "seen.org", "added_at": old, "last_seen_at": TODAY.isoformat()} in hosts
	assert {"host": "fresh.org", "added_at": recent, "last_seen_at": recent} in hosts
	assert {"host": "undated.org"} in hosts
	assert all(not isinstance(item, dict) or item["host"] != "old.org" for item in hosts)


def test_untrusted_records_and_artifacts_are_filtered(env, capsys):
	bad_lines = [
		json.dumps(dict(_record("evil.com"), host="evil.com`<script>")) + "\n",
		json.dumps(dict(_record("evil.com"), host="1.2.3.4")) + "\n",
		"{not json\n",
		"[]\n",
	]
	fork = Fake([
		(_zip({"records-c1.jsonl": _jsonl(bad_lines)}), {}),
		([_record("api.good.com")], {"workflow_run": {"id": 5, "repository_id": 7, "head_repository_id": 9}}),
		([_record("api.good.com")], {"name": "other-artifact"}),
		([_record("api.good.com")], {"expired": True}),
		(_zip({"../records-x.jsonl": _jsonl([_record("api.good.com")]), "notes.txt": "x"}), {}),
	])
	outputs = _run(env, fork)
	out = capsys.readouterr().out
	assert "host=invalid outcome=rejected reason=host_invalid count=2" in out
	assert "evil.com" not in out
	assert fork.downloads == [1, 5]
	assert outputs["changed"] == "false"
	assert "WEB_EGRESS_REVIEW outcome=no_records" in out


def test_expiry_runs_when_the_window_has_no_records(env, capsys):
	old = (TODAY - datetime.timedelta(days=100)).isoformat()
	recent = (TODAY - datetime.timedelta(days=3)).isoformat()
	probation = {"version": 1, "hosts": ["legacy.org", {"host": "old.org", "added_at": old, "last_seen_at": old},
		{"host": "fresh.org", "added_at": recent, "last_seen_at": recent}]}
	(env["root"] / ".github" / "ai" / "consumer_repos.json").write_text("[]\n", encoding="utf-8")
	outputs = _run(env, Fake([]), probation=probation)
	out = capsys.readouterr().out
	assert "host=old.org outcome=expired" in out and "outcome=no_records" not in out
	assert outputs["changed"] == "true" and outputs["alert"] == "true"
	assert _probation_out(env)["hosts"] == ["legacy.org", {"host": "fresh.org", "added_at": recent, "last_seen_at": recent}]


def test_expiry_is_held_when_an_artifact_listing_failed(env, capsys):
	# The fixture's consumer listing fails: usage there is unknown.
	old = (TODAY - datetime.timedelta(days=100)).isoformat()
	probation = {"version": 1, "hosts": [{"host": "old.org", "added_at": old, "last_seen_at": old}]}
	outputs = _run(env, Fake([]), probation=probation)
	out = capsys.readouterr().out
	assert "repo=other/consumer outcome=skipped reason=artifact_list_failed" in out
	assert "outcome=expired" not in out and "WEB_EGRESS_REVIEW outcome=no_records" in out
	assert outputs["changed"] == "false"
	records = [_record("seen.org", outcome="allowed", reason="ok", tier="probation")]
	outputs = _run(env, Fake([(records, {})]), probation=probation)
	assert "outcome=expired" not in capsys.readouterr().out
	assert outputs["changed"] == "false"


@pytest.mark.parametrize("case", ["artifact_cap", "unreadable_zip", "too_large", "page_cap", "registry_unreadable",
	"registry_entry_invalid", "malformed_line"])
def test_expiry_is_held_when_usage_evidence_is_incomplete(env, capsys, case):
	old = (TODAY - datetime.timedelta(days=100)).isoformat()
	probation = {"version": 1, "hosts": [{"host": "old.org", "added_at": old, "last_seen_at": old}]}
	registry = {"registry_unreadable": "{not json\n", "registry_entry_invalid": '["bad repo"]\n'}.get(case, "[]\n")
	(env["root"] / ".github" / "ai" / "consumer_repos.json").write_text(registry, encoding="utf-8")
	used = [_record("old.org", outcome="allowed", reason="ok", tier="probation")]
	other = [_record("seen.org", outcome="allowed", reason="ok", tier="probation")]
	settings = {}
	artifacts = [(other, {})]
	if case == "artifact_cap":
		# The newer artifact is read; the older one holding old.org's use is dropped.
		artifacts = [(other, {}), (used, {"created_at": _ts(1)[:19] + "Z"})]
		settings["WEB_EGRESS_REVIEW_MAX_ARTIFACTS"] = "1"
	elif case == "unreadable_zip":
		artifacts.append((b"not a zip", {}))
	elif case == "too_large":
		artifacts.append((used, {"size_in_bytes": review.MAX_ARTIFACT_BYTES + 1}))
	elif case == "page_cap":
		env["monkeypatch"].setattr(review, "MAX_LIST_PAGES", 0)
	elif case == "malformed_line":
		# A discarded line may have been old.org's only probation use.
		artifacts.append((_zip({"records-c2.jsonl": "{not json\n"}), {}))
	outputs = _run(env, Fake(artifacts), probation=probation, **settings)
	out = capsys.readouterr().out
	assert "reason=expiry_held" in out, case
	assert "outcome=expired" not in out, case
	assert outputs["changed"] == "false", case


@pytest.mark.parametrize("case", ["member_cap", "member_too_large"])
def test_expiry_is_held_when_zip_members_are_dropped(env, capsys, case):
	old = (TODAY - datetime.timedelta(days=100)).isoformat()
	probation = {"version": 1, "hosts": [{"host": "old.org", "added_at": old, "last_seen_at": old}]}
	(env["root"] / ".github" / "ai" / "consumer_repos.json").write_text("[]\n", encoding="utf-8")
	used = _jsonl([_record("old.org", outcome="allowed", reason="ok", tier="probation")])
	if case == "member_cap":
		env["monkeypatch"].setattr(review, "MAX_MEMBERS", 1)
		blob = _zip({"records-a.jsonl": used, "records-b.jsonl": used})
	else:
		env["monkeypatch"].setattr(review, "MAX_MEMBER_BYTES", 10)
		blob = _zip({"records-a.jsonl": used})
	outputs = _run(env, Fake([(blob, {})]), probation=probation)
	out = capsys.readouterr().out
	assert "reason=expiry_held" in out, case
	assert "outcome=expired" not in out, case
	assert outputs["changed"] == "false", case
	assert "incomplete reads: 1" in (env["work"] / "report.md").read_text(encoding="utf-8"), case


def test_kill_switch_fails_closed_on_unexpected_values(env, capsys):
	outputs = _run(env, Fake(_two_runs("api.good.com")), WEB_EGRESS_AUTO_ALLOWLIST_ENABLED="yes")
	assert "WEB_EGRESS_REVIEW outcome=disabled" in capsys.readouterr().out
	assert outputs["changed"] == "false"


def test_own_report_artifact_is_not_downloaded(env, capsys):
	fake = Fake([([_record("api.good.com")], {"name": "web-egress-review-report"})])
	_run(env, fake)
	assert fake.downloads == []
	assert "outcome=no_records" in capsys.readouterr().out


def test_zip_member_count_cap(env, capsys):
	env["monkeypatch"].setattr(review, "MAX_MEMBERS", 1)
	blob = _zip({"records-a.jsonl": _jsonl([_record("api.good.com")]), "records-b.jsonl": _jsonl([_record("api.good.com")])})
	_run(env, Fake([(blob, {})]))
	assert "outcome=no_records" in capsys.readouterr().out


def test_dry_run_writes_no_probation_and_no_alert(env, capsys):
	outputs = _run(env, Fake(_two_runs("api.good.com")), WEB_EGRESS_REVIEW_DRY_RUN="true")
	out = capsys.readouterr().out
	assert "mode=dry_run" in out and "WEB_EGRESS_REVIEW outcome=dry_run" in out
	assert outputs["changed"] == "false" and outputs["alert"] == "false"
	assert not (env["work"] / "probation.json").exists() and not (env["work"] / "alert.txt").exists()
	assert (env["work"] / "report.md").exists()


def test_kill_switch_reports_only(env, capsys):
	outputs = _run(env, Fake(_two_runs("api.good.com")), WEB_EGRESS_AUTO_ALLOWLIST_ENABLED="false")
	out = capsys.readouterr().out
	assert "WEB_EGRESS_REVIEW outcome=disabled" in out
	assert "host=api.good.com outcome=qualified" in out
	assert outputs["changed"] == "false" and outputs["alert"] == "false"
	assert not (env["work"] / "probation.json").exists()


def test_no_records(env, capsys):
	outputs = _run(env, Fake([]))
	assert "WEB_EGRESS_REVIEW outcome=no_records" in capsys.readouterr().out
	assert outputs["changed"] == "false"


# --- deliver ------------------------------------------------------------------

STUB_HELPER = """#!/usr/bin/env bash
env | grep -E '^(REPORT_BRANCH|REPORT_FILE|WLA_DELIVER_[A-Z_]+|PURGED_DOCS)=' | sort > "${STUB_ENV_DUMP}"
if [ "${STUB_FAIL:-0}" = "1" ]; then
  echo "::error::WORKFLOW_LOG_ANALYSIS_REPORT_DELIVERY outcome=failed reason=${STUB_REASON:-earlier_config_pr_open} branch=${REPORT_BRANCH}"
  exit 1
fi
echo "WORKFLOW_LOG_ANALYSIS_REPORT_DELIVERY outcome=pr_opened branch=${REPORT_BRANCH} pr=321 file=${REPORT_FILE}"
"""


def _git(cwd: Path, *args: str) -> str:
	proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
	assert proc.returncode == 0, (args, proc.stderr)
	return proc.stdout.strip()


def _deliver_sandbox(tmp_path: Path, monkeypatch) -> dict:
	home = tmp_path / "home"
	home.mkdir()
	(home / "gitconfig").write_text("[init]\n\tdefaultBranch = main\n[user]\n\tname = t\n\temail = t@example.com\n", encoding="utf-8")
	for name in list(os.environ):
		if name.startswith("GIT_"):
			monkeypatch.delenv(name, raising=False)
	monkeypatch.setenv("HOME", str(home))
	monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
	monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(home / "gitconfig"))
	bare = tmp_path / "origin.git"
	_git(tmp_path, "init", "-q", "--bare", "-b", "main", str(bare))
	root = tmp_path / "checkout"
	_git(tmp_path, "init", "-q", "-b", "main", str(root))
	for rel in LIST_FILES:
		dest = root / rel
		dest.parent.mkdir(parents=True, exist_ok=True)
		shutil.copyfile(REPO_ROOT / rel, dest)
	_git(root, "add", "-A")
	_git(root, "commit", "-q", "-m", "seed")
	_git(root, "remote", "add", "origin", f"file://{bare}")
	_git(root, "push", "-q", "origin", "main")
	work = tmp_path / "work"
	work.mkdir()
	(work / "probation.json").write_text('{\n  "version": 1,\n  "hosts": [\n    {\n      "host": "api.good.com"\n    }\n  ]\n}\n', encoding="utf-8")
	(work / "report.md").write_text("# Web egress allowlist review\n", encoding="utf-8")
	(work / "decisions.json").write_text(json.dumps({"day": "2026-12-10", "added": ["api.good.com"], "expired": []}), encoding="utf-8")
	helper = tmp_path / "helper.sh"
	helper.write_text(STUB_HELPER, encoding="utf-8")
	helper.chmod(helper.stat().st_mode | stat.S_IEXEC)
	output = tmp_path / "github_output"
	monkeypatch.setenv("WEB_EGRESS_REVIEW_DELIVER_HELPER", str(helper))
	monkeypatch.setenv("STUB_ENV_DUMP", str(tmp_path / "env.txt"))
	monkeypatch.setenv("GH_TOKEN", "ghp_SENTINEL_11083")
	monkeypatch.setenv("REPORT_PUSH_TOKEN", "ghp_SENTINEL_11083")
	monkeypatch.setenv("GITHUB_RUN_ID", "100")
	monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
	monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
	monkeypatch.setenv("GITHUB_SERVER_URL", "https://github.com")
	monkeypatch.setenv("GITHUB_OUTPUT", str(output))
	monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
	return {"root": root, "work": work, "bare": bare, "output": output, "env": tmp_path / "env.txt"}


def test_deliver_pushes_the_run_branch_and_calls_the_helper(tmp_path, monkeypatch, capsys):
	box = _deliver_sandbox(tmp_path, monkeypatch)
	assert review.main(["deliver", "--root", str(box["root"]), "--workdir", str(box["work"])]) == 0
	out = capsys.readouterr()
	assert "WEB_EGRESS_REVIEW outcome=pr_opened pr=321 branch=auto/web-egress-review-100-1" in out.out
	assert "ghp_SENTINEL_11083" not in out.out + out.err
	dumped = box["env"].read_text(encoding="utf-8").splitlines()
	assert "REPORT_BRANCH=auto/web-egress-review-100-1" in dumped
	assert "REPORT_FILE=analysis/web-egress-review-2026-12-10.md" in dumped
	assert "WLA_DELIVER_BRANCH_PREFIX=auto/web-egress-review" in dumped
	assert "WLA_DELIVER_DOC_PATTERN=" + review.DELIVER_DOC_PATTERN in dumped
	assert "WLA_DELIVER_CONFIG_FILES=.github/ai/web_egress_probation.json" in dumped
	assert "WLA_DELIVER_EXTRA_FILES=" in dumped and "WLA_DELIVER_SECTIONS_ONLY=false" in dumped
	branch = "auto/web-egress-review-100-1"
	shown = _git(box["bare"], "show", f"{branch}:{PROB}")
	assert '"api.good.com"' in shown
	assert _git(box["bare"], "show", f"{branch}:analysis/web-egress-review-2026-12-10.md").startswith("# Web egress")
	changed = _git(box["bare"], "diff", "--name-only", "main", branch).splitlines()
	assert sorted(changed) == [PROB, "analysis/web-egress-review-2026-12-10.md"]
	message = _git(box["bare"], "log", "-1", "--format=%B", branch)
	assert message.startswith("chore(web-egress): probation +1 -0") and "Report-file: analysis/web-egress-review-2026-12-10.md" in message
	assert "pr_url=https://github.com/owner/repo/pull/321" in box["output"].read_text(encoding="utf-8")
	assert not (box["work"] / "alert.txt").exists()


def test_deliver_helper_failure_logs_push_refused_and_alerts(tmp_path, monkeypatch, capsys):
	box = _deliver_sandbox(tmp_path, monkeypatch)
	monkeypatch.setenv("STUB_FAIL", "1")
	assert review.main(["deliver", "--root", str(box["root"]), "--workdir", str(box["work"])]) == 0
	assert "WEB_EGRESS_REVIEW outcome=push_refused reason=earlier_config_pr_open" in capsys.readouterr().out
	assert "reason=earlier_config_pr_open" in (box["work"] / "alert.txt").read_text(encoding="utf-8")
	assert "alert=true" in box["output"].read_text(encoding="utf-8")
	# The refused run branch is deleted from the remote (no orphan branch).
	assert _git(box["bare"], "branch", "--list", "auto/web-egress-review-100-1") == ""


@pytest.mark.parametrize("reason", ["fetch_failed", "worktree_failed", "push_rejected_by_ruleset", "push_failed"])
def test_deliver_deletes_the_run_branch_for_other_pre_pr_refusals(tmp_path, monkeypatch, capsys, reason):
	box = _deliver_sandbox(tmp_path, monkeypatch)
	monkeypatch.setenv("STUB_FAIL", "1")
	monkeypatch.setenv("STUB_REASON", reason)
	assert review.main(["deliver", "--root", str(box["root"]), "--workdir", str(box["work"])]) == 0
	assert f"WEB_EGRESS_REVIEW outcome=push_refused reason={reason}" in capsys.readouterr().out
	assert _git(box["bare"], "branch", "--list", "auto/web-egress-review-100-1") == ""


def test_deliver_budget_fits_the_step_timeout():
	# Deadline plus three capped cleanup calls stays under the 600 s step.
	assert review.DELIVER_BUDGET_SECONDS + 3 * review.DELIVER_CLEANUP_TIMEOUT < 600
	# Push retry waits plus the reserve fit inside the shared deadline (#12108).
	assert sum(review.DELIVER_PUSH_RETRY_DELAYS) + review.DELIVER_PUSH_RETRY_RESERVE_SECONDS < review.DELIVER_BUDGET_SECONDS
	assert review.DELIVER_PUSH_MAX_ATTEMPTS == len(review.DELIVER_PUSH_RETRY_DELAYS) + 1
	assert "timeout=600" not in SCRIPT.read_text(encoding="utf-8")


def test_deliver_push_failure_and_missing_token(tmp_path, monkeypatch, capsys):
	box = _deliver_sandbox(tmp_path, monkeypatch)
	_git(box["root"], "remote", "set-url", "origin", f"file://{tmp_path / 'missing.git'}")
	assert review.main(["deliver", "--root", str(box["root"]), "--workdir", str(box["work"])]) == 0
	out = capsys.readouterr().out
	assert "WEB_EGRESS_REVIEW outcome=push_refused reason=push_failed" in out
	assert "outcome=push_retry" not in out
	assert not box["env"].exists()
	monkeypatch.setenv("REPORT_PUSH_TOKEN", "")
	assert review.main(["deliver", "--root", str(box["root"]), "--workdir", str(box["work"])]) == 0
	assert "outcome=push_refused reason=token_missing" in capsys.readouterr().out


TLS_ERROR = ("fatal: unable to access 'https://github.com/owner/repo/': GnuTLS, handshake failed: "
	"The TLS connection was non-properly terminated.\n")
DISCONNECT_ERROR = "send-pack: unexpected disconnect while reading sideband packet\nfatal: the remote end hung up unexpectedly\n"


def _scripted_push(monkeypatch, failures: list) -> dict:
	"""Fail the first len(failures) branch pushes with the scripted stderr; sleeps are recorded."""
	real_git = review._git
	state = {"pushes": 0, "sleeps": []}

	def fake_git(args, cwd, env=None, timeout=300):
		if args and args[0] == "push" and "--delete" not in args:
			state["pushes"] += 1
			if state["pushes"] <= len(failures):
				return subprocess.CompletedProcess(["git", *args], 128, "", failures[state["pushes"] - 1])
		return real_git(args, cwd, env, timeout)

	real_sleep = review.time.sleep

	def fake_sleep(seconds):
		# review.time is the shared stdlib module, so subprocess's sub-second
		# polling sleeps land here too; only the retry waits (5 s, 15 s) are recorded.
		if seconds >= 1:
			state["sleeps"].append(seconds)
		else:
			real_sleep(seconds)

	monkeypatch.setattr(review, "_git", fake_git)
	monkeypatch.setattr(review.time, "sleep", fake_sleep)
	return state


def test_deliver_push_retries_a_connection_error_then_opens_the_pr(tmp_path, monkeypatch, capsys):
	box = _deliver_sandbox(tmp_path, monkeypatch)
	state = _scripted_push(monkeypatch, [TLS_ERROR])
	assert review.main(["deliver", "--root", str(box["root"]), "--workdir", str(box["work"])]) == 0
	out = capsys.readouterr().out
	assert state["pushes"] == 2 and state["sleeps"] == [5]
	assert out.count("WEB_EGRESS_REVIEW outcome=push_retry ") == 1
	assert "WEB_EGRESS_REVIEW outcome=push_retry attempt=1/3 class=network wait=5" in out
	assert "WEB_EGRESS_REVIEW outcome=pr_opened pr=321" in out and "push_refused" not in out
	assert box["env"].exists()
	assert _git(box["bare"], "branch", "--list", "auto/web-egress-review-100-1") != ""


def test_deliver_push_gives_up_after_three_connection_errors(tmp_path, monkeypatch, capsys):
	box = _deliver_sandbox(tmp_path, monkeypatch)
	state = _scripted_push(monkeypatch, [DISCONNECT_ERROR] * 4)
	assert review.main(["deliver", "--root", str(box["root"]), "--workdir", str(box["work"])]) == 0
	out = capsys.readouterr().out
	assert state["pushes"] == 3 and state["sleeps"] == [5, 15]
	assert "outcome=push_retry attempt=1/3 class=network wait=5" in out
	assert "outcome=push_retry attempt=2/3 class=network wait=15" in out
	assert "attempt=3/3" not in out
	assert "WEB_EGRESS_REVIEW outcome=push_refused reason=push_failed" in out
	assert not box["env"].exists()
	assert "reason=push_failed" in (box["work"] / "alert.txt").read_text(encoding="utf-8")


@pytest.mark.parametrize("stderr", [
	"remote: error: GH013: Repository rule violations found for refs/heads/auto/web-egress-review-100-1.\n"
	"error: failed to push some refs\n",
	"fatal: unable to access 'https://github.com/owner/repo/': The requested URL returned error: 403\n",
])
def test_deliver_push_does_not_retry_a_refusal(tmp_path, monkeypatch, capsys, stderr):
	box = _deliver_sandbox(tmp_path, monkeypatch)
	state = _scripted_push(monkeypatch, [stderr, stderr])
	assert review.main(["deliver", "--root", str(box["root"]), "--workdir", str(box["work"])]) == 0
	out = capsys.readouterr().out
	assert state["pushes"] == 1 and state["sleeps"] == []
	assert "outcome=push_retry" not in out
	assert "WEB_EGRESS_REVIEW outcome=push_refused reason=push_failed" in out
	assert not box["env"].exists()


def test_deliver_push_retry_stops_at_the_deadline(tmp_path, monkeypatch, capsys):
	box = _deliver_sandbox(tmp_path, monkeypatch)
	monkeypatch.setattr(review, "DELIVER_BUDGET_SECONDS", 30)
	state = _scripted_push(monkeypatch, [TLS_ERROR])
	assert review.main(["deliver", "--root", str(box["root"]), "--workdir", str(box["work"])]) == 0
	out = capsys.readouterr().out
	assert state["pushes"] == 1 and state["sleeps"] == []
	assert "WEB_EGRESS_REVIEW outcome=push_retry_stopped reason=deadline attempt=1/3" in out
	assert "outcome=push_retry " not in out
	assert "WEB_EGRESS_REVIEW outcome=push_refused reason=push_failed" in out
	assert not box["env"].exists()


def test_deliver_push_retry_class():
	assert review._deliver_push_retry_class(TLS_ERROR) == "network"
	assert review._deliver_push_retry_class("error: RPC failed; HTTP 502 curl 22 The requested URL returned error: 502\n") == "server_error"
	assert review._deliver_push_retry_class("fatal: early EOF\nremote: Permission to owner/repo.git denied to bot.\n") == ""
	assert review._deliver_push_retry_class("fatal: '/missing.git' does not appear to be a git repository\n") == ""


def test_deliver_skips_without_a_change(tmp_path, monkeypatch, capsys):
	box = _deliver_sandbox(tmp_path, monkeypatch)
	(box["work"] / "probation.json").unlink()
	assert review.main(["deliver", "--root", str(box["root"]), "--workdir", str(box["work"])]) == 0
	assert "WEB_EGRESS_REVIEW outcome=skipped reason=nothing_to_deliver" in capsys.readouterr().out


# --- telegram -------------------------------------------------------------------

def test_telegram_skips_without_alert_or_credentials(tmp_path, monkeypatch, capsys):
	for name in ("TG_BOT_SECRET", "TG_ADMIN_CHAT_ID", "TG_CHAT_ID", "ALERT_MSG_LEVEL"):
		monkeypatch.delenv(name, raising=False)
	assert review.main(["telegram", "--workdir", str(tmp_path)]) == 0
	assert "WEB_EGRESS_REVIEW_TG outcome=skipped reason=no_alert" in capsys.readouterr().out
	(tmp_path / "alert.txt").write_text("Web egress review: circuit open\n", encoding="utf-8")
	assert review.main(["telegram", "--workdir", str(tmp_path)]) == 0
	assert "WEB_EGRESS_REVIEW_TG outcome=skipped reason=not_configured" in capsys.readouterr().out
	monkeypatch.setenv("ALERT_MSG_LEVEL", "SILENT")
	assert review.main(["telegram", "--workdir", str(tmp_path)]) == 0
	assert "WEB_EGRESS_REVIEW_TG outcome=skipped reason=silent" in capsys.readouterr().out


# --- workflow wiring ------------------------------------------------------------

GATE = "!cancelled() && (github.event.schedule == '0 6 * * *' || github.event.inputs.web_egress_review == 'true' || github.event.inputs.web_egress_review == 'dry_run')"
REVIEW_STEPS = (
	"Web egress allowlist review",
	"Deliver web egress allowlist review",
	"Upload web egress review report",
	"Send web egress review Telegram alert",
)


def _workflow() -> dict:
	yaml = pytest.importorskip("yaml")
	return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def test_workflow_wires_the_review_into_collect_logs():
	data = _workflow()
	job = data["jobs"]["collect-logs"]
	assert job["timeout-minutes"] == 135
	inputs = (data.get("on") or data.get(True))["workflow_dispatch"]["inputs"]
	assert inputs["web_egress_review"]["default"] == "false"
	names = [step.get("name") for step in job["steps"]]
	positions = [names.index(name) for name in REVIEW_STEPS]
	assert positions == sorted(positions)
	assert names.index("Record today's issue/PR audit Telegram report") < positions[0]
	assert positions[-1] < names.index("Upload web egress records")
	steps = {step.get("name"): step for step in job["steps"]}
	for name in REVIEW_STEPS:
		assert steps[name]["if"].startswith("${{ " + GATE), name
		run = steps[name].get("run")
		if run is not None:
			assert "${{" not in run and "github.event.inputs" not in run, name
	assert steps["Web egress allowlist review"]["run"].strip() == "python3 -B scripts/web_egress_allowlist_review.py review"
	assert steps["Deliver web egress allowlist review"]["run"].strip() == "python3 -B scripts/web_egress_allowlist_review.py deliver"
	assert steps["Send web egress review Telegram alert"]["run"].strip() == "python3 -B scripts/web_egress_allowlist_review.py telegram"
	review_env = steps["Web egress allowlist review"]["env"]
	assert review_env["GH_TOKEN"] == "${{ secrets.GH_PAT }}"
	assert review_env["WEB_EGRESS_AUTO_ALLOWLIST_ENABLED"] == "${{ vars.WEB_EGRESS_AUTO_ALLOWLIST_ENABLED || 'true' }}"
	assert review_env["WEB_EGRESS_REVIEW_DRY_RUN"] == "${{ github.event.inputs.web_egress_review == 'dry_run' && 'true' || 'false' }}"
	deliver = steps["Deliver web egress allowlist review"]
	assert "steps.web_egress_review.outputs.changed == 'true'" in deliver["if"]
	assert deliver["env"]["REPORT_PUSH_TOKEN"] == "${{ secrets.GH_PAT }}"
	for name in ("Web egress allowlist review", "Deliver web egress allowlist review"):
		assert "TG_BOT_SECRET" not in json.dumps(steps[name]["env"]), name
	telegram = steps["Send web egress review Telegram alert"]
	# GH_PAT reaches the Telegram step only so a relay-fallback report is captured (#11951).
	assert telegram["env"]["GH_TOKEN"] == "${{ secrets.GH_PAT }}"
	assert "ALERT_INBOX_CAPTURE_OPT_OUT" not in telegram["env"]
	assert telegram["run"].strip() == "python3 -B scripts/web_egress_allowlist_review.py telegram"
	assert telegram["env"]["TG_BOT_SECRET"] == "${{ secrets.TG_BOT_SECRET }}"
	assert telegram.get("continue-on-error") is True
