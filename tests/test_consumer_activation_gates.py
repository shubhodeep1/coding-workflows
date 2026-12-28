"""Contract tests for consumer activation gates (#10806).

Covers the shipped gate list (schema, registry completeness), the consumer
sync (`scripts/consumer_activation_gates.py`: applies_if, ancestry, unset vs
set classification, fail-open reads, idempotency, API budget) and the
"Track consumer activation gates" step of `update_workflows.yml`.
"""

from __future__ import annotations

import copy
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import consumer_activation_gates as cag  # noqa: E402
import operator_step_issue as osi  # noqa: E402

GATE_LIST = REPO_ROOT / ".github" / "ai" / "consumer_activation_gates.json"
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
UPDATE_WORKFLOWS = WORKFLOWS / "update_workflows.yml"
REPO = "owner/consumer"
STABLE = "a" * 40
TRUE_RE = re.compile(r"vars\.([A-Z][A-Z0-9_]*)\s*==\s*'true'")
# Any name, not only `*_ENABLED`: ALLOW_*, *_DISABLED and *_DRY_RUN forwards are
# default-off switches too (#10811).
FALSE_DEFAULT_RE = re.compile(r"vars\.([A-Z][A-Z0-9_]*)\s*\|\|\s*['\"]false['\"]")
LOGIN = "pipeline-bot"


def _gate(variable: str = "FEATURE_X_ENABLED", **extra) -> dict:
	gate = {
		"variable": variable,
		"introduced_in": 123,
		"introduced_sha": None,
		"title": f"Decide on {variable}",
		"instructions": f"Set {variable} to true or false.",
	}
	gate.update(extra)
	return gate


def _gate_list(*gates: dict) -> dict:
	return {"schema": cag.SCHEMA, "gates": list(gates), "not_consumer_opt_in": []}


@pytest.fixture
def upstream(tmp_path: Path):
	def make(data: dict) -> Path:
		root = tmp_path / "upstream"
		(root / ".github" / "ai").mkdir(parents=True, exist_ok=True)
		(root / cag.GATE_LIST_RELPATH).write_text(json.dumps(data), encoding="utf-8")
		return root
	return make


@pytest.fixture
def consumer(tmp_path: Path) -> Path:
	root = tmp_path / "consumer"
	root.mkdir()
	return root


class FakeGitHub:
	"""Fake `operator_step_issue._gh` with a tracker, entry comments and variables."""

	def __init__(self, variables=(), comments=None, tracker=True, fail_variables=False, fail_listing=False):
		self.variables = list(variables)
		self.comments = list(comments or [])
		self.tracker = tracker
		self.fail_variables = fail_variables
		self.fail_listing = fail_listing
		self.calls: list[list[str]] = []

	def __call__(self, args, *, allow_existing_label=False):
		self.calls.append(list(args))
		joined = " ".join(args)
		if "actions/variables" in joined:
			if self.fail_variables:
				raise osi.ApiError("403")
			return "".join(f"{name}\n" for name in self.variables)
		if args[:2] == ["api", "user"]:
			return LOGIN + "\n"
		if "issues?labels=" in joined:
			if self.fail_listing:
				raise osi.ApiError("listing")
			if not self.tracker:
				return "[]"
			return json.dumps([{
				"number": 7, "body": osi.MARKER + "\n", "user": {"login": "github-actions[bot]"},
				"author_association": "NONE", "html_url": "https://example.invalid/7",
			}])
		if "/comments" in joined and "-f" not in args:
			return json.dumps([self.comments])
		raise AssertionError(f"unexpected gh call: {args}")


def _entry(key: str, *, ticked: bool = False, done: bool = False, comment_id: int = 1, login: str = LOGIN) -> dict:
	box = "[x]" if ticked else "[ ]"
	body = f"<!-- ai:operator-step:entry key={key} -->\n### source\n\n- {box} **Decide**\n  text"
	if done:
		body += f"\n\n<!-- ai:operator-step:done head={STABLE} reason=variable_set -->\nDone."
	return {"id": comment_id, "body": body, "user": {"login": login}}


@pytest.fixture
def writes(monkeypatch):
	recorded = {"upsert": [], "done": []}

	def fake_upsert(repo, key, source, steps, source_sha=None):
		recorded["upsert"].append((repo, key, source, steps, source_sha))
		return {"issue": 7}

	def fake_done(repo, key, head, reason, trusted_login=None):
		recorded["done"].append((repo, key, head, reason, trusted_login))
		return {"outcome": "done"}

	monkeypatch.setattr(osi, "upsert", fake_upsert)
	monkeypatch.setattr(osi, "done", fake_done)
	return recorded


@pytest.fixture(autouse=True)
def _enabled(monkeypatch):
	monkeypatch.setenv(cag.ENABLED_ENV, "true")


def _run(upstream_root: Path, consumer_root: Path, capsys, **kwargs) -> tuple[dict, str]:
	result = cag.sync(REPO, consumer_root, upstream_root, STABLE, **kwargs)
	return result, capsys.readouterr().out


# ── Shipped gate list ────────────────────────────────────────────────────


def _shipped() -> dict:
	return json.loads(GATE_LIST.read_text(encoding="utf-8"))


def test_shipped_gate_list_validates_and_variables_are_unique() -> None:
	data = cag.validate_gate_list(_shipped())
	names = [gate["variable"] for gate in data["gates"]] + [entry["variable"] for entry in data["not_consumer_opt_in"]]
	assert len(names) == len(set(names))
	for entry in data["not_consumer_opt_in"]:
		assert entry["reason"].split(":", 1)[0] in {"source_repo_only", "rollout_flag", "emergency", "safety_control", "tuning"}, entry


def test_plan_autopilot_is_backfilled_as_a_gate() -> None:
	gates = {gate["variable"]: gate for gate in _shipped()["gates"]}
	gate = gates["PLAN_AUTOPILOT_ENABLED"]
	assert gate["introduced_in"] == 10133
	# PR #10133's merge commit, recorded in full in docs/deploy-activation/pr-10133.md.
	# test_introduced_sha_matches_the_activation_log cross-checks it without git; with
	# an origin remote, test_introduced_sha_is_a_commit_of_this_repository also ties
	# the commit subject to #10133.
	assert gate["introduced_sha"] == "2bad88eaef82f998bfe25a3f98aca96094f91534"
	assert gate["applies_if"] == {"all_paths_exist": ["docs/plans", ".github/workflows/ai-orchestrate.yml"]}
	assert "false" in gate["instructions"] and "PLAN_AUTOPILOT_ENABLED" in gate["instructions"]
	# Issue #11978: a project that only waits on an operator step does not block.
	assert "24 hours on an operator step does not count" in gate["instructions"]
	assert "at most 3 projects open" in gate["instructions"]
	assert cag.gate_key("PLAN_AUTOPILOT_ENABLED") == "consumer-gate-plan-autopilot-enabled"
	assert osi.KEY_RE.match(cag.gate_key("PLAN_AUTOPILOT_ENABLED"))


def _workflow_call_files() -> list[Path]:
	files = []
	for path in sorted(WORKFLOWS.glob("*.y*ml")):
		data = yaml.safe_load(path.read_text(encoding="utf-8"))
		triggers = data.get(True, data.get("on")) if isinstance(data, dict) else None
		if isinstance(triggers, dict) and "workflow_call" in triggers:
			files.append(path)
	return files


def test_every_default_off_switch_is_classified() -> None:
	"""A new consumer opt-in cannot merge unclassified (prevention test)."""
	data = _shipped()
	classified = {gate["variable"] for gate in data["gates"]} | {entry["variable"] for entry in data["not_consumer_opt_in"]}
	found: dict[str, str] = {}
	for path in sorted(WORKFLOWS.glob("*.y*ml")):
		for name in TRUE_RE.findall(path.read_text(encoding="utf-8")):
			found.setdefault(name, path.name)
	for path in _workflow_call_files():
		for name in FALSE_DEFAULT_RE.findall(path.read_text(encoding="utf-8")):
			found.setdefault(name, path.name)
	missing = sorted(f"{name} ({where})" for name, where in found.items() if name not in classified)
	assert not missing, (
		"Classify each default-off variable in .github/ai/consumer_activation_gates.json "
		f"(gates or not_consumer_opt_in): {missing}"
	)


def test_false_default_pattern_catches_names_without_enabled_suffix() -> None:
	assert FALSE_DEFAULT_RE.findall("X: ${{ vars.ALLOW_BULK_DELETE || 'false' }}") == ["ALLOW_BULK_DELETE"]
	assert FALSE_DEFAULT_RE.findall('X: ${{ vars.FOO_DRY_RUN || "false" }}') == ["FOO_DRY_RUN"]
	assert FALSE_DEFAULT_RE.findall("X: ${{ vars.FOO || 'true' }}") == []


def test_every_gate_is_read_by_a_reusable_workflow() -> None:
	text = "\n".join(path.read_text(encoding="utf-8") for path in _workflow_call_files())
	for gate in _shipped()["gates"]:
		assert f"vars.{gate['variable']}" in text, gate["variable"]


def test_introduced_sha_is_a_commit_of_this_repository() -> None:
	gates = _shipped()["gates"]
	for gate in gates:
		assert gate["introduced_sha"] is None or re.fullmatch(r"[0-9a-f]{40}", gate["introduced_sha"])
	shas = [gate["introduced_sha"] for gate in gates if gate["introduced_sha"]]
	if not shas:
		return
	# Object lookup, not ancestry of HEAD: CI checks out at depth 1 and the
	# pre-push snapshot has a single commit, so a real merge commit is often
	# absent locally. A missing commit is fetched from origin; only a
	# checkout with no origin remote (the snapshot) skips.
	# The named object itself must be a commit; a tag that only peels to one is refused.
	def has_commit(sha: str) -> bool:
		result = subprocess.run(["git", "-C", str(REPO_ROOT), "cat-file", "-t", sha],
			capture_output=True, text=True, check=False, timeout=60)
		return result.returncode == 0 and result.stdout.strip() == "commit"

	missing = [sha for sha in shas if not has_commit(sha)]
	if missing:
		origin = subprocess.run(["git", "-C", str(REPO_ROOT), "remote", "get-url", "origin"],
			capture_output=True, text=True, check=False)
		if origin.returncode != 0:
			pytest.skip("no origin remote: introduced_sha cannot be looked up in this checkout")
		for sha in missing:
			subprocess.run(["git", "-C", str(REPO_ROOT), "fetch", "-q", "--no-tags", "--depth=1", "--filter=tree:0", "origin", sha],
				capture_output=True, text=True, check=False, timeout=120)
			assert has_commit(sha), f"introduced_sha {sha} is not a commit of this repository"
	# Tie each SHA to its PR, not just to some commit: a squash subject ends in
	# "(#<n>)" and a merge subject reads "Merge pull request #<n> ..." (#10811).
	for gate in gates:
		if gate["introduced_sha"]:
			subject_log = subprocess.run(["git", "-C", str(REPO_ROOT), "log", "-1", "--format=%s", gate["introduced_sha"]],
				capture_output=True, text=True, check=False, timeout=60)
			# A git failure must show git's stderr, not read as a subject that misses the PR number.
			assert subject_log.returncode == 0, (gate["variable"], subject_log.stderr)
			assert re.search(rf"#{gate['introduced_in']}\b", subject_log.stdout), (gate["variable"], subject_log.stdout)


def test_introduced_sha_matches_the_activation_log() -> None:
	"""Each gate SHA agrees with the merge commit its PR's activation log records (#11243).

	Needs no git, so it runs where the git-backed test above skips (no origin
	remote). A gate without an activation log, or a log that records no merge
	commit, is not checked: activation logs are not required for gates.
	"""
	for gate in _shipped()["gates"]:
		sha = gate["introduced_sha"]
		if not sha:
			continue
		log_path = REPO_ROOT / "docs" / "deploy-activation" / f"pr-{gate['introduced_in']}.md"
		if not log_path.is_file():
			continue
		match = re.search(r"merge commit ([0-9a-f]{7,40})\b", log_path.read_text(encoding="utf-8"))
		if not match:
			continue
		assert sha.startswith(match.group(1)), (
			f"{gate['variable']}: introduced_sha {sha} does not match merge commit "
			f"{match.group(1)} recorded in {log_path.relative_to(REPO_ROOT)}"
		)


@pytest.mark.parametrize("mutate", [
	lambda d: d.update(schema="other"),
	lambda d: d["gates"][0].update(variable="lower_case"),
	lambda d: d["gates"][0].update(variable="A" * 51),
	lambda d: d["gates"][0].update(introduced_in=0),
	lambda d: d["gates"][0].update(introduced_sha="ABC"),
	lambda d: d["gates"][0].pop("introduced_sha"),
	lambda d: d["gates"][0].update(title="x" * 201),
	lambda d: d["gates"][0].update(instructions="x" * 2001),
	lambda d: d["gates"][0].update(applies_if={"all_paths_exist": ["/etc/passwd"]}),
	lambda d: d["gates"][0].update(applies_if={"all_paths_exist": ["../outside"]}),
	lambda d: d["gates"][0].update(applies_if={"any": ["docs"]}),
	lambda d: d["not_consumer_opt_in"].append({"variable": "FEATURE_X_ENABLED", "reason": "dup"}),
	lambda d: d["not_consumer_opt_in"].append({"variable": "OTHER_ENABLED", "reason": " "}),
])
def test_schema_rejects_invalid_entries(mutate) -> None:
	data = _gate_list(_gate())
	cag.validate_gate_list(copy.deepcopy(data))
	mutate(data)
	with pytest.raises(cag.GateListError):
		cag.validate_gate_list(data)


# ── applies_if ───────────────────────────────────────────────────────────


def test_applies_if_requires_every_path(consumer: Path, tmp_path: Path) -> None:
	gate = _gate(applies_if={"all_paths_exist": ["docs/plans", ".github/workflows/ai-orchestrate.yml"]})
	assert not cag.applies(gate, consumer)
	(consumer / "docs" / "plans").mkdir(parents=True)
	assert not cag.applies(gate, consumer)
	(consumer / ".github" / "workflows").mkdir(parents=True)
	(consumer / ".github" / "workflows" / "ai-orchestrate.yml").write_text("x", encoding="utf-8")
	assert cag.applies(gate, consumer)
	assert cag.applies(_gate(), consumer)
	assert not cag.applies(_gate(applies_if={"all_paths_exist": ["../consumer"]}), consumer)
	assert not cag.applies(_gate(applies_if={"all_paths_exist": [str(consumer)]}), consumer)
	outside = tmp_path / "outside"
	outside.mkdir()
	(consumer / "link").symlink_to(outside)
	assert not cag.applies(_gate(applies_if={"all_paths_exist": ["link"]}), consumer)


# ── Ancestry ─────────────────────────────────────────────────────────────


def _git(cwd: Path, *args: str) -> str:
	env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@e", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@e"}
	return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True, env=env).stdout.strip()


def test_ancestry_against_a_local_history(tmp_path: Path) -> None:
	repo = tmp_path / "hist"
	repo.mkdir()
	_git(repo, "init", "-q")
	_git(repo, "commit", "-q", "--allow-empty", "-m", "one")
	first = _git(repo, "rev-parse", "HEAD")
	_git(repo, "commit", "-q", "--allow-empty", "-m", "two")
	stable = _git(repo, "rev-parse", "HEAD")
	_git(repo, "checkout", "-q", "-b", "side", first)
	_git(repo, "commit", "-q", "--allow-empty", "-m", "side")
	side = _git(repo, "rev-parse", "HEAD")
	gates = [
		_gate("A_ENABLED", introduced_sha=first),
		_gate("B_ENABLED", introduced_sha=side),
		_gate("C_ENABLED", introduced_sha="b" * 40),
		_gate("D_ENABLED"),
	]
	states = cag.shipped(gates, repo, stable)
	assert states == {"A_ENABLED": "shipped", "B_ENABLED": "not_shipped", "C_ENABLED": "ancestry_unknown", "D_ENABLED": "shipped"}


def test_no_history_fetch_when_every_sha_is_null(monkeypatch, tmp_path: Path) -> None:
	def boom(*_args, **_kwargs):
		raise AssertionError("no git call expected")
	monkeypatch.setattr(cag, "_upstream_git", boom)
	monkeypatch.setattr(osi, "_is_ancestor", boom)
	assert cag.shipped([_gate()], tmp_path, STABLE) == {"FEATURE_X_ENABLED": "shipped"}


def test_shallow_clone_fetches_history_once_and_fails_open(monkeypatch, tmp_path: Path) -> None:
	calls = []

	def fake_git(root, *args):
		calls.append(args)
		if args[0] == "rev-parse":
			return subprocess.CompletedProcess(args, 0, "true\n", "")
		return subprocess.CompletedProcess(args, 128, "", "fetch failed")

	monkeypatch.setattr(cag, "_upstream_git", fake_git)
	gates = [_gate("A_ENABLED", introduced_sha="b" * 40), _gate("B_ENABLED", introduced_sha="c" * 40), _gate("C_ENABLED")]
	states = cag.shipped(gates, tmp_path, STABLE)
	assert states == {"A_ENABLED": "ancestry_unknown", "B_ENABLED": "ancestry_unknown", "C_ENABLED": "shipped"}
	fetches = [args for args in calls if args[0] == "fetch"]
	assert len(fetches) == 1
	assert "--unshallow" in fetches[0] and "--filter=tree:0" in fetches[0] and STABLE in fetches[0]


def test_upstream_git_keeps_the_token_out_of_argv(monkeypatch, tmp_path: Path) -> None:
	seen = {}

	def fake_run(argv, **kwargs):
		seen["argv"] = argv
		return subprocess.CompletedProcess(argv, 0, "", "")

	monkeypatch.setenv("GH_TOKEN", "secret-token-value")
	monkeypatch.setattr(cag.subprocess, "run", fake_run)
	cag._upstream_git(tmp_path, "status")
	assert "secret-token-value" not in " ".join(seen["argv"])
	assert "core.hooksPath=/dev/null" in seen["argv"]


# ── Classification and writes ────────────────────────────────────────────


def test_unset_variable_opens_one_step(monkeypatch, upstream, consumer, writes, capsys) -> None:
	fake = FakeGitHub(variables=["OTHER"])
	monkeypatch.setattr(osi, "_gh", fake)
	result, out = _run(upstream(_gate_list(_gate())), consumer, capsys)
	assert len(writes["upsert"]) == 1 and not writes["done"]
	repo, key, source, steps, source_sha = writes["upsert"][0]
	assert (repo, key, source_sha) == (REPO, "consumer-gate-feature-x-enabled", None)
	assert "FEATURE_X_ENABLED" in source and "PR #123" in source
	assert steps == [{"title": "Decide on FEATURE_X_ENABLED", "instructions": "Set FEATURE_X_ENABLED to true or false."}]
	assert "CONSUMER_ACTIVATION_GATE variable=FEATURE_X_ENABLED state=pending action=opened" in out
	assert "CONSUMER_ACTIVATION_GATES outcome=synced pending=1 decided=0 reason=none opened=1 ticked=0 failed=0" in out
	assert result["opened"] == 1


@pytest.mark.parametrize("value_name", ["FEATURE_X_ENABLED", "feature_x_enabled"])
def test_set_variable_ticks_the_open_step(monkeypatch, upstream, consumer, writes, capsys, value_name) -> None:
	# The listing returns names only: `false` and `true` look the same, both decided.
	fake = FakeGitHub(variables=[value_name], comments=[_entry("consumer-gate-feature-x-enabled")])
	monkeypatch.setattr(osi, "_gh", fake)
	_, out = _run(upstream(_gate_list(_gate())), consumer, capsys)
	assert writes["done"] == [(REPO, "consumer-gate-feature-x-enabled", STABLE, "variable_set", LOGIN)]
	assert not writes["upsert"]
	assert "state=decided action=ticked" in out


@pytest.mark.parametrize("variables,comments", [
	(["FEATURE_X_ENABLED"], [_entry("consumer-gate-feature-x-enabled", done=True)]),
	(["FEATURE_X_ENABLED"], []),
	([], [_entry("consumer-gate-feature-x-enabled")]),
	([], [_entry("consumer-gate-feature-x-enabled", ticked=True, done=True)]),
])
def test_steady_states_make_no_write(monkeypatch, upstream, consumer, writes, capsys, variables, comments) -> None:
	monkeypatch.setattr(osi, "_gh", FakeGitHub(variables=variables, comments=comments))
	_, out = _run(upstream(_gate_list(_gate())), consumer, capsys)
	assert not writes["upsert"] and not writes["done"]
	assert "action=unchanged" in out


def test_other_users_entries_do_not_count(monkeypatch, upstream, consumer, writes, capsys) -> None:
	forged = _entry("consumer-gate-feature-x-enabled", done=True, login="someone-else")
	monkeypatch.setattr(osi, "_gh", FakeGitHub(variables=[], comments=[forged]))
	_run(upstream(_gate_list(_gate())), consumer, capsys)
	assert len(writes["upsert"]) == 1


def test_unverified_key_is_skipped(monkeypatch, upstream, consumer, writes, capsys) -> None:
	signed = _entry("consumer-gate-feature-x-enabled", comment_id=9, login="github-actions[bot]")
	signed["body"] += "\n<!-- ai-comment-sig:v1 repo=x issue=7 as=pipeline-bot sig=00 -->"
	monkeypatch.delenv("AI_COMMENT_SIGNING_SECRET", raising=False)
	monkeypatch.setattr(osi, "_gh", FakeGitHub(variables=["FEATURE_X_ENABLED"], comments=[_entry("consumer-gate-feature-x-enabled"), signed]))
	_, out = _run(upstream(_gate_list(_gate())), consumer, capsys)
	assert not writes["upsert"] and not writes["done"]
	assert "action=unverified" in out


def test_idempotent_rerun_makes_no_second_write(monkeypatch, upstream, consumer, capsys) -> None:
	"""The real upsert posts once; the second run sees the open entry and writes nothing."""
	fake = FakeGitHub(variables=[])
	posted = []
	base_call = fake.__call__

	def gh(args, *, allow_existing_label=False):
		if "-f" in args and args[1].endswith("/comments"):
			body = args[args.index("-f") + 1].split("=", 1)[1]
			posted.append(body)
			fake.comments.append({"id": 100 + len(posted), "body": body, "user": {"login": LOGIN}})
			return "{}"
		if args[:2] == ["api", f"repos/{REPO}/issues/7"]:
			return json.dumps({"state": "open"})
		return base_call(args, allow_existing_label=allow_existing_label)

	monkeypatch.setattr(osi, "_gh", gh)
	monkeypatch.setattr(osi, "_reopen_tracker_after_post", lambda repo, number: None)
	root = upstream(_gate_list(_gate()))
	_run(root, consumer, capsys)
	assert len(posted) == 1 and posted[0].startswith("<!-- ai:operator-step:entry key=consumer-gate-feature-x-enabled -->")
	_, out = _run(root, consumer, capsys)
	assert len(posted) == 1
	assert "state=pending action=unchanged" in out


def test_dry_run_writes_nothing(monkeypatch, upstream, consumer, writes, capsys) -> None:
	monkeypatch.setattr(osi, "_gh", FakeGitHub(variables=[]))
	_, out = _run(upstream(_gate_list(_gate())), consumer, capsys, dry_run=True)
	assert not writes["upsert"] and "action=dry_run" in out


def test_not_applicable_and_not_shipped_gates_make_no_api_call(monkeypatch, upstream, consumer, writes, capsys) -> None:
	def no_gh(*_args, **_kwargs):
		raise AssertionError("no API call expected")
	monkeypatch.setattr(osi, "_gh", no_gh)
	monkeypatch.setattr(cag, "shipped", lambda gates, root, sha: {gate["variable"]: "not_shipped" for gate in gates})
	data = _gate_list(_gate("A_ENABLED", applies_if={"all_paths_exist": ["docs/plans"]}), _gate("B_ENABLED"))
	result, out = _run(upstream(data), consumer, capsys)
	assert "variable=A_ENABLED state=not_applicable action=unchanged" in out
	assert "variable=B_ENABLED state=not_shipped action=unchanged" in out
	assert result["reason"] == "no_active_gates" and result["outcome"] == "synced"


# ── Fail-open ────────────────────────────────────────────────────────────


def test_failed_variables_read_opens_and_ticks_nothing(monkeypatch, upstream, consumer, writes, capsys) -> None:
	monkeypatch.setattr(osi, "_gh", FakeGitHub(fail_variables=True, comments=[_entry("consumer-gate-feature-x-enabled")]))
	_, out = _run(upstream(_gate_list(_gate())), consumer, capsys)
	assert not writes["upsert"] and not writes["done"]
	assert "CONSUMER_ACTIVATION_GATES outcome=skip pending=0 decided=0 reason=variables_read_failed opened=0 ticked=0 failed=0" in out


def test_failed_tracker_read_writes_nothing(monkeypatch, upstream, consumer, writes, capsys) -> None:
	monkeypatch.setattr(osi, "_gh", FakeGitHub(fail_listing=True))
	_, out = _run(upstream(_gate_list(_gate())), consumer, capsys)
	assert not writes["upsert"] and "reason=tracker_read_failed" in out


def test_one_failed_write_does_not_stop_the_others(monkeypatch, upstream, consumer, capsys) -> None:
	monkeypatch.setattr(osi, "_gh", FakeGitHub(variables=[]))
	opened = []

	def flaky(repo, key, source, steps, source_sha=None):
		if key.endswith("a-enabled"):
			raise osi.ApiError("boom")
		opened.append(key)

	monkeypatch.setattr(osi, "upsert", flaky)
	result, out = _run(upstream(_gate_list(_gate("A_ENABLED"), _gate("B_ENABLED"))), consumer, capsys)
	assert opened == ["consumer-gate-b-enabled"]
	assert "variable=A_ENABLED state=pending action=write_failed" in out
	assert result["failed"] == 1 and result["opened"] == 1


def test_missing_and_invalid_gate_lists_skip(upstream, consumer, writes, capsys, tmp_path) -> None:
	root = upstream(_gate_list(_gate()))
	(root / cag.GATE_LIST_RELPATH).write_text("{not json", encoding="utf-8")
	assert _run(root, consumer, capsys)[0]["reason"] == "gate_list_invalid"
	(root / cag.GATE_LIST_RELPATH).unlink()
	assert _run(root, consumer, capsys)[0]["reason"] == "gate_list_missing"
	assert not writes["upsert"]


def test_upstream_metadata_failure_skips(monkeypatch, consumer, writes, capsys, tmp_path) -> None:
	monkeypatch.setattr(cag, "_upstream_git", lambda root, *args: subprocess.CompletedProcess(args, 1, "", "no"))
	result, _ = _run(tmp_path / "empty-upstream", consumer, capsys)
	assert result["reason"] == "upstream_read_failed"


def test_ancestry_unknown_skips_every_write(monkeypatch, upstream, consumer, writes, capsys) -> None:
	def no_gh(*_args, **_kwargs):
		raise AssertionError("no API call expected")
	monkeypatch.setattr(osi, "_gh", no_gh)
	monkeypatch.setattr(cag, "shipped", lambda gates, root, sha: {
		gate["variable"]: ("shipped" if gate["introduced_sha"] is None else "ancestry_unknown") for gate in gates})
	data = _gate_list(_gate("A_ENABLED", introduced_sha="b" * 40), _gate("B_ENABLED"))
	result, out = _run(upstream(data), consumer, capsys)
	assert not writes["upsert"] and not writes["done"]
	assert "variable=A_ENABLED state=ancestry_unknown action=unchanged" in out
	assert result["outcome"] == "skip" and result["reason"] == "ancestry_unknown"


def test_unreadable_tracker_listing_is_a_read_failure(monkeypatch, upstream, consumer, writes, capsys) -> None:
	fake = FakeGitHub(variables=[])

	def gh(args, *, allow_existing_label=False):
		if "issues?labels=" in " ".join(args):
			return '{"message": "oops"}'
		return fake(args, allow_existing_label=allow_existing_label)

	monkeypatch.setattr(osi, "_gh", gh)
	result, _ = _run(upstream(_gate_list(_gate())), consumer, capsys)
	assert result["reason"] == "tracker_read_failed" and not writes["upsert"]


def test_kill_switch_and_invalid_inputs(monkeypatch, upstream, consumer, writes, capsys) -> None:
	root = upstream(_gate_list(_gate()))
	monkeypatch.setenv(cag.ENABLED_ENV, "false")
	assert _run(root, consumer, capsys)[0]["reason"] == "disabled"
	monkeypatch.setenv(cag.ENABLED_ENV, "FALSE")
	assert _run(root, consumer, capsys)[0]["reason"] == "disabled"
	monkeypatch.setenv(cag.ENABLED_ENV, "maybe")
	result, out = _run(root, consumer, capsys)
	assert result["reason"] == "disabled" and "::warning::" in out
	monkeypatch.setattr(osi, "_gh", FakeGitHub(variables=["FEATURE_X_ENABLED"]))
	monkeypatch.setenv(cag.ENABLED_ENV, "True")
	assert _run(root, consumer, capsys)[0]["reason"] == "none"
	monkeypatch.setenv(cag.ENABLED_ENV, "true")
	assert cag.sync("not a repo", consumer, root, STABLE)["reason"] == "invalid_repo"
	assert cag.sync(REPO, consumer, root, "xyz")["reason"] == "invalid_stable_sha"
	assert not writes["upsert"]


def test_main_exits_zero_on_unexpected_errors(monkeypatch, capsys) -> None:
	def explode(*_args, **_kwargs):
		raise RuntimeError("surprise")
	monkeypatch.setattr(cag, "sync", explode)
	assert cag.main(["sync", "--repo", REPO, "--repo-root", ".", "--upstream-root", ".", "--stable-sha", STABLE]) == 0
	assert "CONSUMER_ACTIVATION_GATES outcome=error" in capsys.readouterr().out


def test_steady_state_api_budget(monkeypatch, upstream, consumer, writes, capsys) -> None:
	fake = FakeGitHub(variables=[], comments=[_entry(f"consumer-gate-{c}-enabled") for c in "abc"])
	monkeypatch.setattr(osi, "_gh", fake)
	_run(upstream(_gate_list(_gate("A_ENABLED"), _gate("B_ENABLED"), _gate("C_ENABLED"))), consumer, capsys)
	kinds = [
		"variables" if "actions/variables" in " ".join(c) else
		"user" if c[:2] == ["api", "user"] else
		"listing" if "issues?labels=" in " ".join(c) else "comments"
		for c in fake.calls
	]
	assert sorted(kinds) == ["comments", "listing", "user", "variables"]
	assert not writes["upsert"] and not writes["done"]


# ── Workflow wiring ──────────────────────────────────────────────────────


def _update_steps() -> list[dict]:
	return yaml.safe_load(UPDATE_WORKFLOWS.read_text(encoding="utf-8"))["jobs"]["update-wrappers"]["steps"]


def test_workflow_step_follows_delivery_and_fails_open() -> None:
	steps = _update_steps()
	names = [step.get("name") for step in steps]
	index = names.index("Track consumer activation gates")
	assert names[index - 1] == "Commit and push updates"
	step = steps[index]
	assert step["id"] == "consumer_gates"
	assert step["continue-on-error"] is True
	assert step["if"] == "${{ github.repository != 'shubhodeep1/coding-workflows' }}"
	assert "always()" not in step["if"] and "cancelled()" not in step["if"]
	env = step["env"]
	assert env["GH_TOKEN"] == "${{ secrets.GH_PAT }}"
	assert env["CONSUMER_ACTIVATION_GATES_ENABLED"] == "${{ vars.CONSUMER_ACTIVATION_GATES_ENABLED || 'true' }}"
	assert env["UPSTREAM_SHA"] == "${{ steps.fetch.outputs.upstream_sha }}"
	assert env["UPSTREAM_DIR"] == "${{ steps.fetch.outputs.upstream_dir }}"
	assert env["RELEASE_MANIFEST_VERIFIED"] == "${{ steps.verify_release_manifest.outputs.verified }}"
	# Undeclared in workflow_call.secrets: actionlint rejects it.
	assert "AI_COMMENT_SIGNING_SECRET" not in env
	run = step["run"]
	assert "${{" not in run
	assert "reason=script_absent" in run or "gates_skip script_absent" in run
	assert '"${RELEASE_MANIFEST_VERIFIED:-}" != "true"' in run and "gates_skip manifest_unverified" in run
	# applies_if reads the checked-out default-branch commit, not the updated tree.
	assert 'worktree add -q --detach "${GATES_BASE_TREE}" "${GITHUB_SHA}"' in run
	assert '--repo-root "${GATES_BASE_TREE}"' in run and "--repo-root ." not in run
	assert "scripts/consumer_activation_gates.py\"" in run and "\"${GATES_SCRIPT}\" sync" in run
	# A dispatch from a non-default ref writes nothing; the kill switch skips
	# before the worktree exists; a stale registration from a killed run is pruned.
	assert env["GATES_DEFAULT_BRANCH"] == "${{ github.event.repository.default_branch }}"
	assert '"${GITHUB_REF:-}" != "refs/heads/${GATES_DEFAULT_BRANCH}"' in run and "gates_skip not_default_branch" in run
	assert run.index("gates_skip not_default_branch") < run.index("worktree add")
	assert run.index("gates_skip disabled") < run.index("worktree add")
	assert run.index("git worktree prune") < run.index("worktree add")
	# The job budget reserves the step's timeout on top of 5 min of work, the
	# full 25-min rate-limit wait and 5 min of headroom for the later steps.
	assert step["timeout-minutes"] <= 5
	job_timeout = yaml.safe_load(UPDATE_WORKFLOWS.read_text(encoding="utf-8"))["jobs"]["update-wrappers"]["timeout-minutes"]
	assert job_timeout >= 5 + 25 + 5 + step["timeout-minutes"]
	assert "tr -d '[:space:]'" not in run
	assert '"${GATES_ENABLED_VALUE}" != "true"' in run
	assert UPDATE_WORKFLOWS.stat().st_size < 480_000


@pytest.mark.parametrize("value", ["true", "TRUE", " true ", "\ntrue", "true\r\n", "\r\n True\t", "false", "\nfalse\n", "tr ue", "tr\nue", "  ", "maybe"])
def test_workflow_kill_switch_trims_like_the_script(value: str) -> None:
	"""The shell normalisation of the kill switch matches the script's `.strip().lower()`."""
	step = next(s for s in _update_steps() if s.get("name") == "Track consumer activation gates")
	lines = [line.strip() for line in step["run"].splitlines() if line.strip().startswith("GATES_ENABLED_VALUE=")]
	assert lines
	script = "\n".join(lines) + "\nprintf '%s' \"${GATES_ENABLED_VALUE}\"\n"
	result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True,
		env={"PATH": os.environ.get("PATH", ""), "CONSUMER_ACTIVATION_GATES_ENABLED": value})
	assert result.stdout == value.strip().lower()
