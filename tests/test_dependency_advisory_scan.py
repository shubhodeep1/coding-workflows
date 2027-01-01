"""scripts/dependency_advisory_scan.py and its update_workflows.yml step (issue #12661).

Fakes stand in for the npm registry and GitHub, so no test touches the network.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import dependency_advisory_scan as das  # noqa: E402

WORKFLOW = ROOT / ".github" / "workflows" / "update_workflows.yml"
REPO = "owner/repo"
REF = "a" * 40
TODAY = date(2026, 12, 31)
GHSA = "GHSA-abcd-efgh-jkmp"


def _pkg(name, version, *, dev=False, resolved=None, link=False):
	meta = {"version": version}
	if link:
		meta["link"] = True
		meta["resolved"] = "packages/x"
	else:
		meta["resolved"] = resolved if resolved is not None else f"https://registry.npmjs.org/{name}/-/{name}-{version}.tgz"
	if dev:
		meta["dev"] = True
	return meta


def _lock_v3(packages):
	data = {"name": "app", "lockfileVersion": 3, "packages": {"": {"name": "app"}}}
	for key, meta in packages.items():
		data["packages"][key] = meta
	return json.dumps(data).encode()


def _advisory(severity="high", rng="<2.0.0", title="Prototype pollution", ghsa=GHSA, adv_id=1001):
	return {"id": adv_id, "url": f"https://github.com/advisories/{ghsa}", "title": title, "severity": severity, "vulnerable_versions": rng}


class FakeRegistry:
	def __init__(self, response=None, exc=None):
		self.response = response if response is not None else {}
		self.exc = exc
		self.bodies = []

	def __call__(self, body, timeout):
		self.bodies.append(body)
		if self.exc is not None:
			raise self.exc
		return self.response


class FakeGitHub:
	def __init__(self, issues=None, viewer="pipeline-bot", fail=False):
		self.issues = issues or []
		self.viewer = viewer
		self.fail = fail
		self.graphql_calls = []
		self.api_calls = []

	def graphql(self, query, variables):
		self.graphql_calls.append((query, variables))
		if self.fail:
			raise das.GitHubError("github_error")
		return {"data": {"viewer": {"login": self.viewer}, "search": {"nodes": self.issues}}}

	def api(self, method, path, data):
		self.api_calls.append((method, path, data))
		return {"number": 77}


def _args(dry_run=False):
	return argparse.Namespace(repo=REPO, repo_root="/nonexistent", ref=REF, dry_run=dry_run)


def _source(lockfiles):
	def source(repo_root, ref):
		records = []
		for path, raw in lockfiles.items():
			sibling = das._sibling_package_json(path)
			records.append({"path": path, "raw": raw, "reason": None, "package_json": sibling})
		return records, None
	return source


def _run(lockfiles, registry, gh, *, allowlist=None, env=None, capsys=None, dry_run=False):
	rc = das.run_scan(
		_args(dry_run),
		registry_post=registry,
		gh_graphql=gh.graphql,
		gh_api=gh.api,
		today=TODAY,
		lockfile_source=_source(lockfiles),
		allowlist_source=lambda root, ref: list(allowlist or []),
		environ=env if env is not None else {},
	)
	assert rc == 0
	return capsys.readouterr().out if capsys else ""


def _runtime_lock():
	return {"package-lock.json": _lock_v3({"node_modules/lodash": _pkg("lodash", "1.5.0")})}


def test_runtime_finding_files_one_issue(capsys):
	registry = FakeRegistry({"lodash": [_advisory()]})
	gh = FakeGitHub()
	out = _run(_runtime_lock(), registry, gh, capsys=capsys)
	assert len(gh.graphql_calls) == 1
	assert len(gh.api_calls) == 1
	method, path, data = gh.api_calls[0]
	assert (method, path) == ("POST", f"repos/{REPO}/issues")
	assert set(data) == {"title", "body"}
	body = data["body"]
	assert body.splitlines()[0] == das.MARKER
	assert das.FINGERPRINT_RE.match(body.splitlines()[1])
	assert "files_touched:\n  - package-lock.json\n  - package.json" in body
	assert f"https://github.com/advisories/{GHSA}" in body
	assert "DEPENDENCY_ADVISORY_SCAN outcome=filed repo=owner/repo lockfiles=1 findings=1 reason=none\n" in out
	assert "outcome=filed repo=owner/repo lockfiles=1 findings=1 reason=none lockfile=package-lock.json" in out


def test_development_only_finding_files_nothing(capsys):
	lock = {"package-lock.json": _lock_v3({"node_modules/lodash": _pkg("lodash", "1.5.0", dev=True)})}
	registry = FakeRegistry({"lodash": [_advisory()]})
	gh = FakeGitHub()
	out = _run(lock, registry, gh, capsys=capsys)
	assert registry.bodies == []
	assert gh.graphql_calls == [] and gh.api_calls == []
	assert "reason=no_public_packages lockfile=package-lock.json" in out


def test_dev_only_requires_every_occurrence_dev(capsys):
	lock = {"package-lock.json": _lock_v3({
		"node_modules/lodash": _pkg("lodash", "1.5.0", dev=True),
		"node_modules/a/node_modules/lodash": _pkg("lodash", "1.5.0"),
	})}
	registry = FakeRegistry({"lodash": [_advisory()]})
	gh = FakeGitHub()
	_run(lock, registry, gh, capsys=capsys)
	assert len(gh.api_calls) == 1


def test_low_and_moderate_findings_are_dropped(capsys):
	registry = FakeRegistry({"lodash": [_advisory(severity="moderate"), _advisory(severity="low")]})
	gh = FakeGitHub()
	out = _run(_runtime_lock(), registry, gh, capsys=capsys)
	assert gh.graphql_calls == [] and gh.api_calls == []
	assert "DEPENDENCY_ADVISORY_SCAN outcome=none repo=owner/repo lockfiles=1 findings=0 reason=none\n" in out


@pytest.mark.parametrize("entry", [
	{"package": "lodash", "severity": "high", "advisoryId": GHSA.upper(), "expiresOn": "2027-01-31"},
	{"name": "lodash", "severity": "HIGH", "url": f"https://github.com/advisories/{GHSA}"},
	{"package": "lodash", "severity": "high", "advisoryId": GHSA, "expiresOn": "2026-12-31"},
])
def test_allowlisted_finding_files_nothing(capsys, entry):
	registry = FakeRegistry({"lodash": [_advisory()]})
	gh = FakeGitHub()
	_run(_runtime_lock(), registry, gh, allowlist=[entry], capsys=capsys)
	assert gh.graphql_calls == [] and gh.api_calls == []


@pytest.mark.parametrize("entry", [
	{"package": "lodash", "severity": "high", "advisoryId": GHSA, "expiresOn": "2026-12-30"},
	{"package": "lodash", "severity": "high", "advisoryId": GHSA, "expiresOn": "soon"},
	{"package": "lodash", "severity": "critical", "advisoryId": GHSA},
	{"package": "lodash", "severity": "high", "advisoryId": "GHSA-zzzz-zzzz-zzzz"},
	# An entry without an advisory id is not a wildcard (check-npm-audit.js rejects it).
	{"package": "lodash", "severity": "high", "expiresOn": "2026-12-31"},
	{"package": "lodash", "severity": "high"},
])
def test_expired_or_mismatched_allowlist_entry_does_not_cover(capsys, entry):
	registry = FakeRegistry({"lodash": [_advisory()]})
	gh = FakeGitHub()
	_run(_runtime_lock(), registry, gh, allowlist=[entry], capsys=capsys)
	assert len(gh.api_calls) == 1


def test_allowlist_files_read_from_both_locations_and_unparseable_counts_as_absent(tmp_path, monkeypatch):
	assert das.parse_allowlist(b"{not json") == []
	assert das.parse_allowlist(b'{"package": "x"}') == []
	assert das.parse_allowlist(None) == []
	repo = _git_repo(tmp_path, {
		"security/dependency-audit-allowlist.json": json.dumps([{"package": "a", "severity": "high"}]),
		".github/security/dependency-audit-allowlist.json": json.dumps([{"package": "b", "severity": "high"}]),
	})
	for key in [k for k in os.environ if k.startswith("GIT_")]:
		monkeypatch.delenv(key, raising=False)
	monkeypatch.setenv("HOME", str(tmp_path / "home"))
	sha = _git(repo, "rev-parse", "HEAD").strip()
	entries = das.load_allowlist(str(repo), sha)
	assert {e["package"] for e in entries} == {"a", "b"}


def _existing_issue(body, number=12, login="pipeline-bot"):
	return {"number": number, "state": "OPEN", "body": body, "author": {"login": login}}


def _body_for(registry_response, lockfiles=None):
	gh = FakeGitHub()
	das.run_scan(
		_args(), registry_post=FakeRegistry(registry_response), gh_graphql=gh.graphql, gh_api=gh.api,
		today=TODAY, lockfile_source=_source(lockfiles or _runtime_lock()), allowlist_source=lambda r, s: [], environ={},
	)
	return gh.api_calls[0][2]["body"]


def test_unchanged_set_writes_nothing(capsys):
	body = _body_for({"lodash": [_advisory()]})
	capsys.readouterr()
	# A wording change of the registry title is not a change of the finding set.
	registry = FakeRegistry({"lodash": [_advisory(title="Reworded title")]})
	gh = FakeGitHub(issues=[_existing_issue(body)])
	out = _run(_runtime_lock(), registry, gh, capsys=capsys)
	assert len(gh.graphql_calls) == 1
	assert gh.api_calls == []
	assert "DEPENDENCY_ADVISORY_SCAN outcome=unchanged repo=owner/repo lockfiles=1 findings=1 reason=none\n" in out


def test_changed_set_edits_same_issue(capsys):
	body = _body_for({"lodash": [_advisory()]})
	capsys.readouterr()
	registry = FakeRegistry({"lodash": [_advisory(), _advisory(severity="critical", ghsa="GHSA-wxyz-wxyz-wxyz", adv_id=1002)]})
	gh = FakeGitHub(issues=[_existing_issue(body, number=40), _existing_issue(body, number=12)])
	out = _run(_runtime_lock(), registry, gh, capsys=capsys)
	assert len(gh.api_calls) == 1
	method, path, data = gh.api_calls[0]
	assert (method, path) == ("PATCH", f"repos/{REPO}/issues/12")
	assert set(data) == {"body"}
	assert "outcome=updated repo=owner/repo lockfiles=1 findings=2 reason=none\n" in out


def test_marker_issue_by_other_account_or_quoting_marker_is_ignored(capsys):
	body = _body_for({"lodash": [_advisory()]})
	capsys.readouterr()
	quoting = f"Goal: track issues with the marker `{das.MARKER}` in them.\n{das.MARKER}"
	gh = FakeGitHub(issues=[_existing_issue(body, number=5, login="someone-else"), _existing_issue(quoting, number=6)])
	out = _run(_runtime_lock(), FakeRegistry({"lodash": [_advisory()]}), gh, capsys=capsys)
	assert [c[0] for c in gh.api_calls] == ["POST"]
	assert "outcome=filed" in out


def test_github_error_writes_nothing(capsys):
	gh = FakeGitHub(fail=True)
	out = _run(_runtime_lock(), FakeRegistry({"lodash": [_advisory()]}), gh, capsys=capsys)
	assert gh.api_calls == []
	assert "DEPENDENCY_ADVISORY_SCAN outcome=error repo=owner/repo lockfiles=1 findings=1 reason=github_error\n" in out


def test_missing_viewer_login_writes_nothing(capsys):
	gh = FakeGitHub(viewer="")
	out = _run(_runtime_lock(), FakeRegistry({"lodash": [_advisory()]}), gh, capsys=capsys)
	assert gh.api_calls == []
	assert "reason=identity_unavailable\n" in out


def test_private_link_file_git_and_unresolved_packages_never_sent(capsys):
	lock = {"package-lock.json": _lock_v3({
		"node_modules/public-pkg": _pkg("public-pkg", "1.0.0"),
		"node_modules/@corp/private": _pkg("@corp/private", "1.0.0", resolved="https://npm.corp.example/@corp/private/-/private-1.0.0.tgz"),
		"node_modules/linked": _pkg("linked", "1.0.0", link=True),
		"node_modules/local": _pkg("local", "1.0.0", resolved="file:../local"),
		"node_modules/gitdep": _pkg("gitdep", "1.0.0", resolved="git+ssh://git@github.com/o/gitdep.git#abc"),
		"node_modules/spoof": _pkg("spoof", "1.0.0", resolved="https://registry.npmjs.org.evil.example/spoof.tgz"),
		"node_modules/creds": _pkg("creds", "1.0.0", resolved="https://user:pw@registry.npmjs.org/creds.tgz"),
		"node_modules/noresolved": {"version": "1.0.0"},
		"packages/workspace-a": {"name": "workspace-a", "version": "1.0.0"},
	})}
	registry = FakeRegistry({})
	gh = FakeGitHub()
	_run(lock, registry, gh, capsys=capsys)
	assert registry.bodies == [{"public-pkg": ["1.0.0"]}]


def test_multiple_versions_of_one_package_sent_in_one_array(capsys):
	lock = {"package-lock.json": _lock_v3({
		"node_modules/lodash": _pkg("lodash", "1.5.0"),
		"node_modules/a/node_modules/lodash": _pkg("lodash", "2.1.0"),
	})}
	registry = FakeRegistry({"lodash": [_advisory(rng="<2.0.0")]})
	gh = FakeGitHub()
	_run(lock, registry, gh, capsys=capsys)
	assert registry.bodies == [{"lodash": ["1.5.0", "2.1.0"]}]
	body = gh.api_calls[0][2]["body"]
	assert "`lodash` 1.5.0" in body
	assert "`lodash` 2.1.0" not in body


def test_lockfile_v1_nested_dependencies(capsys):
	data = {"lockfileVersion": 1, "dependencies": {
		"a": {"version": "1.0.0", "resolved": "https://registry.npmjs.org/a/-/a-1.0.0.tgz", "dependencies": {
			"b": {"version": "2.0.0", "resolved": "https://registry.npmjs.org/b/-/b-2.0.0.tgz", "dev": True},
			"c": {"version": "3.0.0", "resolved": "https://registry.npmjs.org/c/-/c-3.0.0.tgz"},
		}},
	}}
	entries, reason = das.parse_lockfile(json.dumps(data))
	assert reason is None
	assert entries == {("a", "1.0.0"): False, ("b", "2.0.0"): True, ("c", "3.0.0"): False}


@pytest.mark.parametrize("exc,reason", [
	(das.RegistryError("registry_error"), "registry_error"),
	(TimeoutError(), "registry_timeout"),
	(OSError("boom"), "registry_error"),
])
def test_registry_error_files_nothing(capsys, exc, reason):
	gh = FakeGitHub()
	out = _run(_runtime_lock(), FakeRegistry(exc=exc), gh, capsys=capsys)
	assert gh.graphql_calls == [] and gh.api_calls == []
	assert f"DEPENDENCY_ADVISORY_SCAN outcome=error repo=owner/repo lockfiles=1 findings=0 reason={reason}\n" in out


@pytest.mark.parametrize("response", [[], {"lodash": "x"}, {"lodash": ["x"]}, "text"])
def test_registry_invalid_shape_files_nothing(capsys, response):
	gh = FakeGitHub()
	out = _run(_runtime_lock(), FakeRegistry(response), gh, capsys=capsys)
	assert gh.graphql_calls == [] and gh.api_calls == []
	assert "reason=registry_invalid_response\n" in out


def test_registry_error_on_second_lockfile_aborts_whole_run(capsys):
	calls = {"n": 0}

	def registry(body, timeout):
		calls["n"] += 1
		if calls["n"] == 2:
			raise das.RegistryError("registry_error")
		return {"lodash": [_advisory()]}

	locks = {"a/package-lock.json": _runtime_lock()["package-lock.json"], "b/package-lock.json": _runtime_lock()["package-lock.json"]}
	gh = FakeGitHub()
	out = _run(locks, registry, gh, capsys=capsys)
	assert gh.graphql_calls == [] and gh.api_calls == []
	for path in locks:
		assert f"outcome=error repo=owner/repo lockfiles=1 findings=0 reason=registry_error lockfile={path}" in out
	assert "outcome=error repo=owner/repo lockfiles=2 findings=0 reason=registry_error\n" in out


def test_write_phase_needs_time_for_both_github_calls(capsys):
	ticks = iter([0.0, 0.0, das.RUN_DEADLINE_SECONDS - das.GITHUB_PHASE_RESERVE_SECONDS + 1])
	gh = FakeGitHub()
	das.run_scan(
		_args(), registry_post=FakeRegistry({"lodash": [_advisory()]}), gh_graphql=gh.graphql, gh_api=gh.api,
		today=TODAY, lockfile_source=_source(_runtime_lock()), allowlist_source=lambda r, s: [], environ={},
		clock=lambda: next(ticks),
	)
	out = capsys.readouterr().out
	assert gh.graphql_calls == [] and gh.api_calls == []
	assert "outcome=error repo=owner/repo lockfiles=1 findings=1 reason=deadline\n" in out


def test_hostile_advisory_title_is_neutralised(capsys):
	hostile = "<!-- ai:dependency-advisories:v1 --> `rm -rf` @admin see #1 \x00\x1b[31m" + "x" * 300 + " [link](http://e) | <b>"
	registry = FakeRegistry({"lodash": [_advisory(title=hostile, rng="<2.0.0 `; evil`")]})
	gh = FakeGitHub()
	_run(_runtime_lock(), registry, gh, capsys=capsys)
	body = gh.api_calls[0][2]["body"]
	assert body.count("ai:dependency-advisories:v1") == 1
	assert "`rm" not in body
	assert "@admin" not in body and "@ admin" in body
	assert "#1" not in body and "# 1" in body
	assert "\x00" not in body and "\x1b" not in body
	assert "(unreadable range)" in body
	cleaned = das.sanitize_text(hostile)
	assert len(cleaned) <= 120
	for ch in "`<>|[]":
		assert ch not in cleaned


@pytest.mark.parametrize("value", ["false", "FALSE ", "no", " 0"])
def test_switch_off_does_nothing(capsys, value):
	registry = FakeRegistry({"lodash": [_advisory()]})
	gh = FakeGitHub()

	def source(root, ref):
		raise AssertionError("lockfiles read while switched off")

	rc = das.run_scan(_args(), registry_post=registry, gh_graphql=gh.graphql, gh_api=gh.api, today=TODAY,
		lockfile_source=source, environ={das.SWITCH_ENV: value})
	assert rc == 0
	out = capsys.readouterr().out
	assert registry.bodies == [] and gh.graphql_calls == [] and gh.api_calls == []
	assert out.strip() == "DEPENDENCY_ADVISORY_SCAN outcome=off repo=owner/repo lockfiles=0 findings=0 reason=disabled"


def test_switch_default_and_padded_true_scan(capsys):
	gh = FakeGitHub()
	_run(_runtime_lock(), FakeRegistry({"lodash": [_advisory()]}), gh, env={das.SWITCH_ENV: " TRUE\n"}, capsys=capsys)
	assert len(gh.api_calls) == 1


@pytest.mark.parametrize("raw,reason", [
	(json.dumps({"lockfileVersion": 4, "packages": {}}).encode(), "unknown_lockfile_version"),
	(json.dumps({"packages": {}}).encode(), "unknown_lockfile_version"),
	(b"{nope", "unparseable"),
])
def test_unknown_or_bad_lockfile_is_skipped_and_logged(capsys, raw, reason):
	registry = FakeRegistry({})
	gh = FakeGitHub()
	out = _run({"package-lock.json": raw}, registry, gh, capsys=capsys)
	assert registry.bodies == []
	assert f"outcome=off repo=owner/repo lockfiles=1 findings=0 reason={reason} lockfile=package-lock.json" in out


def test_invalid_repo_and_ref(capsys):
	gh = FakeGitHub()
	das.run_scan(argparse.Namespace(repo="bad repo", repo_root="/x", ref=REF, dry_run=False), gh_graphql=gh.graphql, gh_api=gh.api, environ={})
	das.run_scan(argparse.Namespace(repo=REPO, repo_root="/x", ref="main", dry_run=False), gh_graphql=gh.graphql, gh_api=gh.api, environ={})
	out = capsys.readouterr().out
	assert "reason=invalid_repo" in out and "reason=invalid_ref" in out
	assert gh.graphql_calls == [] and gh.api_calls == []


def test_dry_run_makes_no_github_call(capsys):
	gh = FakeGitHub()
	out = _run(_runtime_lock(), FakeRegistry({"lodash": [_advisory()]}), gh, capsys=capsys, dry_run=True)
	assert gh.graphql_calls == [] and gh.api_calls == []
	assert "outcome=off repo=owner/repo lockfiles=1 findings=1 reason=dry_run\n" in out


def test_main_always_returns_zero(monkeypatch, capsys):
	def boom(*a, **k):
		raise RuntimeError("x")

	monkeypatch.setattr(das, "run_scan", boom)
	assert das.main(["scan", "--repo", REPO, "--repo-root", "/x", "--ref", REF]) == 0
	assert "reason=unexpected_exception" in capsys.readouterr().out
	assert das.main(["bogus"]) == 0


@pytest.mark.parametrize("rng,version,expected", [
	("<2.0.0", "1.9.9", True),
	("<2.0.0", "2.0.0", False),
	("<=2.0.0", "2.0.0", True),
	(">=1.0.0 <1.2.3", "1.2.2", True),
	(">=1.0.0 <1.2.3", "1.2.3", False),
	(">= 1.0.0 < 1.2.3", "1.1.0", True),
	("<1.0.0 || >=2.0.0 <2.1.0", "2.0.5", True),
	("<1.0.0 || >=2.0.0 <2.1.0", "1.5.0", False),
	("1.0.0 - 1.4.0", "1.4.0", True),
	("1.0.0 - 1.4.0", "1.4.1", False),
	("1.0.0 - 1.4", "1.4.9", True),
	("<1.2", "1.1.9", True),
	("<1.2", "1.2.0", False),
	(">1.2", "1.2.9", False),
	(">1.2", "1.3.0", True),
	("*", "9.9.9", True),
	("<2.0.0", "2.0.0-beta.1", True),
	(">=2.0.0", "2.0.0-beta.1", False),
	("=1.0.0", "1.0.0", True),
	("1.0.0", "1.0.1", False),
])
def test_range_matches(rng, version, expected):
	assert das.range_matches(rng, version) is expected


@pytest.mark.parametrize("rng", ["garbage!!", "<", "~1.2.3", None, "1.x.3"])
def test_range_matches_returns_none_for_unparseable(rng):
	assert das.range_matches(rng, "1.2.3") is None


def test_unparseable_range_keeps_finding(capsys):
	gh = FakeGitHub()
	_run(_runtime_lock(), FakeRegistry({"lodash": [_advisory(rng="weird range")]}), gh, capsys=capsys)
	assert len(gh.api_calls) == 1


# --- git reading -----------------------------------------------------------

def _clean_git_env(tmp_path):
	env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
	home = tmp_path / "home"
	home.mkdir(exist_ok=True)
	env.update({"HOME": str(home), "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
		"GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"})
	return env


def _git(repo, *args, env=None):
	return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, env=env).stdout


def _git_repo(tmp_path, files):
	repo = tmp_path / "repo"
	repo.mkdir()
	env = _clean_git_env(tmp_path)
	_git(repo, "init", "-q", env=env)
	for rel, content in files.items():
		target = repo / rel
		target.parent.mkdir(parents=True, exist_ok=True)
		target.write_text(content, encoding="utf-8")
	_git(repo, "add", "-A", env=env)
	_git(repo, "commit", "-q", "-m", "init", env=env)
	return repo


def test_list_lockfiles_reads_commit_and_skips_excluded_folders(tmp_path, monkeypatch):
	lock = _lock_v3({"node_modules/lodash": _pkg("lodash", "1.5.0")}).decode()
	repo = _git_repo(tmp_path, {
		"package-lock.json": lock,
		"package.json": "{}",
		"web/package-lock.json": lock,
		"tests/package-lock.json": lock,
		"fixtures/x/package-lock.json": lock,
		"lib/node_modules/y/package-lock.json": lock,
		"odd dir/package-lock.json": lock,
	})
	for key in [k for k in os.environ if k.startswith("GIT_")]:
		monkeypatch.delenv(key, raising=False)
	monkeypatch.setenv("HOME", str(tmp_path / "home"))
	sha = _git(repo, "rev-parse", "HEAD").strip()
	# A working-tree edit after the commit is not read.
	(repo / "package-lock.json").write_text("{broken", encoding="utf-8")
	records, reason = das.list_lockfiles(str(repo), sha)
	assert reason is None
	by_path = {r["path"]: r for r in records}
	assert set(by_path) == {"package-lock.json", "web/package-lock.json", "unsafe"}
	assert by_path["unsafe"]["reason"] == "unsafe_path"
	assert by_path["package-lock.json"]["package_json"] == "package.json"
	assert by_path["web/package-lock.json"]["package_json"] is None
	assert json.loads(by_path["package-lock.json"]["raw"])["lockfileVersion"] == 3


# --- workflow step ---------------------------------------------------------

def _steps():
	data = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
	job = data["jobs"]["update-wrappers"]
	return job, job["steps"]


def test_workflow_step_is_scheduled_fail_open_and_bounded():
	job, steps = _steps()
	names = [s.get("name") for s in steps]
	step = steps[names.index("Scan npm lockfiles for dependency advisories")]
	assert step["id"] == "dependency_advisory_scan"
	assert step["if"] == "${{ github.event_name == 'schedule' }}"
	assert step["continue-on-error"] is True
	assert step["timeout-minutes"] == 3
	assert step["env"] == {
		"GH_TOKEN": "${{ secrets.GH_PAT }}",
		"UPSTREAM_DIR": "${{ steps.fetch.outputs.upstream_dir }}",
		"RELEASE_MANIFEST_VERIFIED": "${{ steps.verify_release_manifest.outputs.verified }}",
		"DEPENDENCY_ADVISORY_SCAN_ENABLED": "${{ vars.DEPENDENCY_ADVISORY_SCAN_ENABLED || 'true' }}",
	}
	run = step["run"]
	assert "${{" not in run
	call = run.index('python3 "${SCAN_SCRIPT}" scan')
	for guard in ("manifest_unverified", "advisory_skip disabled", "advisory_skip script_absent"):
		assert run.index(guard) < call
	assert '[ -L "${SCAN_SCRIPT}" ]' in run
	assert names.index("Compare and update workflow wrappers") < names.index("Scan npm lockfiles for dependency advisories")
	assert names.index("Track consumer activation gates") < names.index("Scan npm lockfiles for dependency advisories")
	assert job["timeout-minutes"] >= 5 + 25 + 5 + 5 + 3


def test_workflow_file_stays_under_size_guard():
	assert WORKFLOW.stat().st_size < 480_000
