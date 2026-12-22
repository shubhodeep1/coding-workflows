#!/usr/bin/env python3
"""Cross-repo activation gates (issue #11183): scripts/activation_cross_repo.py."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HELPER = ROOT / "scripts" / "activation_cross_repo.py"
REGISTRY = ROOT / "scripts" / "activation_external_gates.json"
WRITER = ROOT / "scripts" / "operator_step_issue.py"

SPEC = importlib.util.spec_from_file_location("activation_cross_repo_test_writer", WRITER)
writer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(writer)

CALLEE_REPO = "shubhodeep1/coding-workflows"
CALLEE_FILE = "tg_group_pool.yml"
CALLEE_PATH = f"repos/{CALLEE_REPO}/contents/.github/workflows/{CALLEE_FILE}"
CALLEE_SHA = "a" * 40

FAKE_GH = r'''#!/usr/bin/env python3
import json, os, sys
state_path = os.environ["FAKE_GH_STATE"]
state = json.load(open(state_path))
args = sys.argv[1:]
state["calls"].append(args)
json.dump(state, open(state_path, "w"))
if os.environ.get("FAKE_GH_FAIL_ALL") == "1":
	print("gh: Server Error (HTTP 500)", file=sys.stderr)
	sys.exit(1)
if args[:2] == ["api", "user"]:
	print(state.get("login", "pipeline-bot"))
	sys.exit(0)
endpoint = next((a for a in args[1:] if a.startswith("repos/")), "")
response = state.get("responses", {}).get(endpoint)
if response is None:
	print("gh: Not Found (HTTP 404)", file=sys.stderr)
	sys.exit(1)
if response.get("status", 200) != 200:
	print(f"gh: Error (HTTP {response['status']})", file=sys.stderr)
	sys.exit(1)
body = response["body"]
sys.stdout.write(body if isinstance(body, str) else json.dumps(body))
'''

CALLER_6092 = """name: AI TG group pool
on:
  schedule:
    - cron: '*/30 * * * *'
jobs:
  pool:
    uses: shubhodeep1/coding-workflows/.github/workflows/tg_group_pool.yml@stable
    with:
      cadence: hourly
  apply:
    needs: pool
    runs-on: ubuntu-latest
    steps:
      - uses: actions/download-artifact@v4
        with:
          name: tg_proposals
      - run: echo apply
  local:
    uses: ./.github/workflows/local.yml
  same_repo:
    uses: o/r/.github/workflows/other.yml@main
"""

CALLEE_6092 = """name: TG group pool
on:
  workflow_call:
    inputs:
      cadence:
        type: string
        required: true
      run_id:
        type: string
        required: true
      dry_run:
        type: boolean
        required: true
        default: false
    outputs:
      proposals:
        value: ${{ jobs.pool.outputs.proposals }}
    secrets:
      OPENROUTER_API_KEY:
        required: false
jobs:
  pool:
    runs-on: ubuntu-latest
    outputs:
      proposals: ${{ steps.run.outputs.proposals }}
    steps:
      - id: run
        run: bash scripts/cs_bridge_query.sh
      - uses: ./.github/actions/claude-pool-token
"""


def _run(tmp_path: Path, files: dict[str, str], responses: dict | None = None, *, changed: list[str] | None = None,
		env_extra: dict | None = None, support_index: str | None = None, max_callees: str | None = None,
		repo: str = "o/r") -> tuple[dict, dict, subprocess.CompletedProcess]:
	target = tmp_path / "target"
	for rel, text in files.items():
		path = target / rel
		path.parent.mkdir(parents=True, exist_ok=True)
		path.write_text(text, encoding="utf-8")
	target.mkdir(exist_ok=True)
	support = tmp_path / "support"
	(support / "scripts").mkdir(parents=True, exist_ok=True)
	shutil.copy(REGISTRY, support / "scripts" / REGISTRY.name)
	if support_index is not None:
		index = support / "tools" / "claude-pool-broker" / "src" / "index.ts"
		index.parent.mkdir(parents=True, exist_ok=True)
		index.write_text(support_index, encoding="utf-8")
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir(exist_ok=True)
	gh = bin_dir / "gh"
	gh.write_text(FAKE_GH, encoding="utf-8")
	gh.chmod(0o755)
	state_file = tmp_path / "state.json"
	state_file.write_text(json.dumps({"calls": [], "responses": responses or {}}), encoding="utf-8")
	files_json = tmp_path / "files.json"
	files_json.write_text(json.dumps(changed if changed is not None else list(files)), encoding="utf-8")
	env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", FAKE_GH_STATE=str(state_file), PYTHONDONTWRITEBYTECODE="1")
	env.pop("AI_COMMENT_SIGNING_SECRET", None)
	env.update(env_extra or {})
	args = [sys.executable, str(HELPER), "context", "--repo", repo, "--target-dir", str(target),
		"--files-json", str(files_json), "--support-dir", str(support)]
	if max_callees is not None:
		args += ["--max-callees", max_callees]
	result = subprocess.run(args, capture_output=True, text=True, env=env, check=False)
	assert result.returncode == 0, result.stderr
	return json.loads(result.stdout), json.loads(state_file.read_text(encoding="utf-8")), result


def _tracker_listing(repo: str, issues: list | None = None) -> dict:
	return {f"repos/{repo}/issues?labels=ai:operator-step&state=open&per_page=30": {"body": issues or []}}


def _ok_callee(text: str = CALLEE_6092) -> dict:
	responses = {f"{CALLEE_PATH}?ref=stable": {"body": text}}
	responses.update(_tracker_listing(CALLEE_REPO))
	return responses


def test_6092_caller_mismatches_are_detected(tmp_path: Path) -> None:
	payload, state, result = _run(tmp_path, {".github/workflows/ai-tg-group-pool.yml": CALLER_6092}, _ok_callee())
	assert payload["cross_repo_dependencies_status"] == "ok"
	deps = payload["cross_repo_dependencies"]
	# Local `./` and same-repository `uses:` are ignored.
	assert len(deps) == 1
	dep = deps[0]
	assert dep["caller_file"] == ".github/workflows/ai-tg-group-pool.yml"
	assert dep["caller_job"] == "pool"
	assert dep["callee"]["repo"] == CALLEE_REPO and dep["callee"]["file"] == CALLEE_FILE and dep["callee"]["ref"] == "stable"
	assert dep["callee"]["present_at_ref"] is True and dep["callee"]["default_sha"] is None
	checks = dep["checks"]
	assert checks["missing_required_inputs"] == ["run_id"]
	assert checks["unknown_inputs"] == []
	assert checks["missing_required_secrets"] == []
	assert checks["artifacts_not_uploaded"] == ["tg_proposals"]
	assert checks["outputs_unread"] == ["proposals"]
	assert checks["unpassed_optional_secrets"] == ["OPENROUTER_API_KEY"]
	# No callee file text reaches the context.
	assert "cs_bridge_query.sh" not in json.dumps(dep["interface"])
	assert "ACTIVATION_VERIFY op=cross_repo callees=1" in result.stderr and "outcome=ok" in result.stderr


def test_output_read_and_inherit_secrets_clear_checks(tmp_path: Path) -> None:
	caller = CALLER_6092.replace("      cadence: hourly\n", "      cadence: hourly\n      run_id: x\n      bogus: y\n    secrets: inherit\n")
	caller = caller.replace("      - run: echo apply\n", "      - run: echo '${{ needs.pool.outputs.proposals }}'\n")
	payload, _state, _result = _run(tmp_path, {".github/workflows/c.yml": caller}, _ok_callee())
	checks = payload["cross_repo_dependencies"][0]["checks"]
	assert checks["missing_required_inputs"] == []
	assert checks["unknown_inputs"] == ["bogus"]
	assert checks["unpassed_optional_secrets"] == []
	assert checks["outputs_unread"] == []


def test_expression_artifact_name_is_indeterminate(tmp_path: Path) -> None:
	caller = CALLER_6092.replace("name: tg_proposals", "name: ${{ inputs.artifact }}")
	payload, _state, _result = _run(tmp_path, {".github/workflows/c.yml": caller}, _ok_callee())
	assert payload["cross_repo_dependencies"][0]["checks"]["artifacts_not_uploaded"] == []


def test_callee_missing_at_ref_but_on_default_branch(tmp_path: Path) -> None:
	responses = {
		CALLEE_PATH: {"body": CALLEE_6092},
		f"repos/{CALLEE_REPO}/commits?path=.github%2Fworkflows%2F{CALLEE_FILE}&per_page=1": {"body": [{"sha": CALLEE_SHA}]},
	}
	responses.update(_tracker_listing(CALLEE_REPO))
	payload, state, _result = _run(tmp_path, {".github/workflows/c.yml": CALLER_6092}, responses)
	callee = payload["cross_repo_dependencies"][0]["callee"]
	assert callee["present_at_ref"] is False and callee["present_on_default"] is True
	assert callee["default_sha"] == CALLEE_SHA and callee["fetch"] == "ok"
	# The interface comes from the default-branch copy.
	assert payload["cross_repo_dependencies"][0]["checks"]["missing_required_inputs"] == ["run_id"]
	assert payload["cross_repo_dependencies_status"] == "ok"


def test_callee_absent_everywhere(tmp_path: Path) -> None:
	# The repository is readable, so the double 404 is a confirmed absence.
	responses = {f"repos/{CALLEE_REPO}": {"body": CALLEE_REPO}}
	payload, _state, _result = _run(tmp_path, {".github/workflows/c.yml": CALLER_6092}, responses)
	callee = payload["cross_repo_dependencies"][0]["callee"]
	assert callee["present_at_ref"] is False and callee["present_on_default"] is False
	assert callee["default_sha"] is None and callee["fetch"] == "ok"
	assert payload["cross_repo_dependencies"][0]["callee_operator_steps"] == []
	assert payload["cross_repo_dependencies_status"] == "ok"


def test_unreachable_private_callee_is_partial_and_named(tmp_path: Path) -> None:
	# GitHub answers 404 for a repository the token cannot read: never a confirmed absence.
	payload, state, result = _run(tmp_path, {".github/workflows/c.yml": CALLER_6092}, {})
	callee = payload["cross_repo_dependencies"][0]["callee"]
	assert callee["fetch"] == "unreachable"
	assert callee["present_at_ref"] is None and callee["present_on_default"] is None
	assert payload["cross_repo_dependencies_status"] == "partial"
	assert "reason=callee_unreachable" in result.stderr
	assert f"failed_callees={CALLEE_REPO}/{CALLEE_FILE}@stable" in result.stderr
	# Contents at the ref, contents on the default branch, the repository read; no tracker read.
	assert len(state["calls"]) == 3


def test_caller_own_uploads_are_not_credited_to_the_callee(tmp_path: Path) -> None:
	caller = CALLER_6092.replace("    needs: pool\n", "    needs: [pool, build]\n").replace(
		"          name: tg_proposals\n", "          name: dist\n")
	caller = caller.replace("  local:\n", "  build:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: actions/upload-artifact@v4\n        with:\n          name: dist\n          path: dist\n  local:\n")
	payload, _state, _result = _run(tmp_path, {".github/workflows/c.yml": caller}, _ok_callee())
	checks = payload["cross_repo_dependencies"][0]["checks"]
	assert checks["artifacts_not_uploaded"] == []
	assert checks["outputs_unread"] == []


def test_bracket_output_access_counts_as_read(tmp_path: Path) -> None:
	caller = CALLER_6092.replace("      - run: echo apply\n", "      - run: echo \"${{ needs.pool.outputs['proposals'] }}\"\n")
	payload, _state, _result = _run(tmp_path, {".github/workflows/c.yml": caller}, _ok_callee())
	assert payload["cross_repo_dependencies"][0]["checks"]["outputs_unread"] == []


INDEX_WITH = 'export const ALLOWED_WORKFLOW_FILES: readonly string[] = Object.freeze([\n\t"cs_investigate.yml",\n\t"tg_group_pool.yml",\n]);\n'
INDEX_WITHOUT = 'export const ALLOWED_WORKFLOW_FILES: readonly string[] = Object.freeze([\n\t"cs_investigate.yml",\n]);\n'


def test_external_gates_from_the_registry(tmp_path: Path) -> None:
	payload, _state, _result = _run(tmp_path, {".github/workflows/c.yml": CALLER_6092}, _ok_callee(), support_index=INDEX_WITH)
	gates = {gate["id"]: gate for gate in payload["cross_repo_dependencies"][0]["external_gates"]}
	assert set(gates) == {"agent-db-bridge-oidc", "claude-pool-broker"}
	assert gates["agent-db-bridge-oidc"]["entry"] == f"{CALLEE_REPO}/.github/workflows/{CALLEE_FILE}@refs/tags/stable"
	assert gates["claude-pool-broker"]["entry"] == CALLEE_FILE
	assert gates["claude-pool-broker"]["in_source_allowlist"] is True
	assert gates["claude-pool-broker"]["source_repo"] == "shubhodeep1/coding-workflows"
	assert "in_source_allowlist" not in gates["agent-db-bridge-oidc"]


def test_broker_gate_reports_missing_source_entry(tmp_path: Path) -> None:
	payload, _state, _result = _run(tmp_path, {".github/workflows/c.yml": CALLER_6092}, _ok_callee(), support_index=INDEX_WITHOUT)
	gates = {gate["id"]: gate for gate in payload["cross_repo_dependencies"][0]["external_gates"]}
	assert gates["claude-pool-broker"]["in_source_allowlist"] is False


def test_broker_gate_without_source_file_is_unknown(tmp_path: Path) -> None:
	payload, _state, _result = _run(tmp_path, {".github/workflows/c.yml": CALLER_6092}, _ok_callee())
	gates = {gate["id"]: gate for gate in payload["cross_repo_dependencies"][0]["external_gates"]}
	assert gates["claude-pool-broker"]["in_source_allowlist"] is None


def test_main_pinned_caller_gets_a_branch_ref_entry(tmp_path: Path) -> None:
	caller = CALLER_6092.replace("tg_group_pool.yml@stable", "tg_group_pool.yml@main")
	responses = {f"{CALLEE_PATH}?ref=main": {"body": CALLEE_6092}}
	responses.update(_tracker_listing(CALLEE_REPO))
	payload, _state, _result = _run(tmp_path, {".github/workflows/c.yml": caller}, responses)
	gates = {gate["id"]: gate for gate in payload["cross_repo_dependencies"][0]["external_gates"]}
	assert gates["agent-db-bridge-oidc"]["entry"].endswith("@refs/heads/main")


def test_version_tag_pin_gets_a_tag_ref_entry(tmp_path: Path) -> None:
	caller = CALLER_6092.replace("tg_group_pool.yml@stable", "tg_group_pool.yml@v1")
	responses = {f"{CALLEE_PATH}?ref=v1": {"body": CALLEE_6092}}
	responses.update(_tracker_listing(CALLEE_REPO))
	payload, _state, _result = _run(tmp_path, {".github/workflows/c.yml": caller}, responses)
	gates = {gate["id"]: gate for gate in payload["cross_repo_dependencies"][0]["external_gates"]}
	assert gates["agent-db-bridge-oidc"]["entry"].endswith("@refs/tags/v1")


def _entry(key: str, steps: list[dict], extra: str = "") -> str:
	return writer.render_entry(key, f"Activation of {key}", steps) + extra


def _tracker_comments(comments: list[dict]) -> dict:
	return {f"repos/{CALLEE_REPO}/issues/5/comments?per_page=100": {"body": [comments]}}


def test_tracker_steps_keep_only_authoritative_unticked_entries(tmp_path: Path) -> None:
	step = {"title": "Add tg_group_pool.yml to the bridge allowlist", "instructions": "Edit the app variable for tg_group_pool.yml", "dormant_until": "BRIDGE"}
	comments = [
		{"id": 1, "user": {"login": "pipeline-bot"}, "body": _entry("pr-10899", [{"title": "Old superseded step tg_group_pool.yml"}])},
		{"id": 2, "user": {"login": "pipeline-bot"}, "body": _entry("pr-10899", [step] + [{"title": f"Step {n} tg_group_pool.yml"} for n in range(12)]), "html_url": "https://github.com/x/y/issues/5#issuecomment-2"},
		{"id": 3, "user": {"login": "intruder"}, "body": _entry("pr-1", [{"title": "Spoof tg_group_pool.yml"}])},
		{"id": 4, "user": {"login": "pipeline-bot"}, "body": _entry("pr-2", [{"title": "Done tg_group_pool.yml"}], "\n\n<!-- ai:operator-step:done stable=" + "b" * 40 + " -->")},
		{"id": 5, "user": {"login": "pipeline-bot"}, "body": _entry("pr-3", [{"title": "Unrelated other.yml"}])},
		{"id": 6, "user": {"login": "pipeline-bot"}, "body": _entry("pr-4", [{"title": "Suffix only xtg_group_pool.yml"}])},
	]
	tracker = {"number": 5, "body": writer.MARKER + "\n", "author_association": "OWNER", "user": {"login": "o"}}
	responses = {f"{CALLEE_PATH}?ref=stable": {"body": CALLEE_6092}}
	responses.update(_tracker_listing(CALLEE_REPO, [tracker]))
	responses.update(_tracker_comments(comments))
	payload, state, _result = _run(tmp_path, {".github/workflows/c.yml": CALLER_6092}, responses)
	entries = payload["cross_repo_dependencies"][0]["callee_operator_steps"]
	assert [entry["key"] for entry in entries] == ["pr-10899"]
	entry = entries[0]
	assert entry["repo"] == CALLEE_REPO and entry["tracker"] == 5 and entry["comment_id"] == 2
	assert entry["url"] == "https://github.com/x/y/issues/5#issuecomment-2"
	assert len(entry["steps"]) == 10
	assert entry["steps"][0] == {"title": step["title"], "instructions": step["instructions"], "dormant": "BRIDGE"}
	assert "_body" not in entry
	# One login read, one contents read, one listing, one comment read.
	assert len(state["calls"]) == 4


def test_tracker_entry_naming_the_callee_at_a_sentence_end_is_kept(tmp_path: Path) -> None:
	comments = [
		{"id": 1, "user": {"login": "pipeline-bot"}, "body": _entry("pr-5", [{"title": "Redeploy the Worker so it allows tg_group_pool.yml."}])},
		{"id": 2, "user": {"login": "pipeline-bot"}, "body": _entry("pr-6", [{"title": "Remove tg_group_pool.yml.bak"}])},
	]
	tracker = {"number": 5, "body": writer.MARKER + "\n", "author_association": "OWNER", "user": {"login": "o"}}
	responses = {f"{CALLEE_PATH}?ref=stable": {"body": CALLEE_6092}}
	responses.update(_tracker_listing(CALLEE_REPO, [tracker]))
	responses.update(_tracker_comments(comments))
	payload, _state, _result = _run(tmp_path, {".github/workflows/c.yml": CALLER_6092}, responses)
	entries = payload["cross_repo_dependencies"][0]["callee_operator_steps"]
	assert [entry["key"] for entry in entries] == ["pr-5"]


def test_failed_repository_read_is_not_unreachable(tmp_path: Path) -> None:
	# Only a 404 on the repository read means the token cannot see it.
	payload, _state, result = _run(tmp_path, {".github/workflows/c.yml": CALLER_6092}, {f"repos/{CALLEE_REPO}": {"status": 502, "body": ""}})
	callee = payload["cross_repo_dependencies"][0]["callee"]
	assert callee["fetch"] == "failed" and callee["present_at_ref"] is None and callee["present_on_default"] is None
	assert "reason=callee_fetch_failed" in result.stderr


def test_oversized_callee_keeps_its_presence(tmp_path: Path) -> None:
	big = CALLEE_6092 + "#" * (256 * 1024)
	payload, _state, result = _run(tmp_path, {".github/workflows/c.yml": CALLER_6092}, _ok_callee(big))
	dep = payload["cross_repo_dependencies"][0]
	assert dep["callee"]["fetch"] == "too_large" and dep["callee"]["present_at_ref"] is True
	assert dep["interface"] is None and payload["cross_repo_dependencies_status"] == "partial"
	assert "reason=callee_too_large" in result.stderr


def test_oversized_callee_absent_at_ref_keeps_default_sha_and_steps(tmp_path: Path) -> None:
	big = CALLEE_6092 + "#" * (256 * 1024)
	comments = [{"id": 1, "user": {"login": "pipeline-bot"}, "body": _entry("pr-7", [{"title": "Allow tg_group_pool.yml in the bridge"}])}]
	tracker = {"number": 5, "body": writer.MARKER + "\n", "author_association": "OWNER", "user": {"login": "o"}}
	responses = {
		CALLEE_PATH: {"body": big},
		f"repos/{CALLEE_REPO}/commits?path=.github%2Fworkflows%2F{CALLEE_FILE}&per_page=1": {"body": [{"sha": CALLEE_SHA}]},
	}
	responses.update(_tracker_listing(CALLEE_REPO, [tracker]))
	responses.update(_tracker_comments(comments))
	payload, _state, result = _run(tmp_path, {".github/workflows/c.yml": CALLER_6092}, responses)
	dep = payload["cross_repo_dependencies"][0]
	assert dep["callee"]["present_at_ref"] is False and dep["callee"]["present_on_default"] is True
	assert dep["callee"]["default_sha"] == CALLEE_SHA and dep["callee"]["fetch"] == "too_large"
	assert dep["interface"] is None
	assert [entry["key"] for entry in dep["callee_operator_steps"]] == ["pr-7"]
	assert "reason=callee_too_large" in result.stderr
	# Present but oversized is no read failure.
	assert "failed_callees=" not in result.stderr


def test_failed_commits_read_keeps_the_read_callee_and_its_steps(tmp_path: Path) -> None:
	comments = [{"id": 1, "user": {"login": "pipeline-bot"}, "body": _entry("pr-8", [{"title": "Allow tg_group_pool.yml in the bridge"}])}]
	tracker = {"number": 5, "body": writer.MARKER + "\n", "author_association": "OWNER", "user": {"login": "o"}}
	responses = {
		CALLEE_PATH: {"body": CALLEE_6092},
		f"repos/{CALLEE_REPO}/commits?path=.github%2Fworkflows%2F{CALLEE_FILE}&per_page=1": {"status": 502, "body": ""},
	}
	responses.update(_tracker_listing(CALLEE_REPO, [tracker]))
	responses.update(_tracker_comments(comments))
	payload, _state, result = _run(tmp_path, {".github/workflows/c.yml": CALLER_6092}, responses)
	dep = payload["cross_repo_dependencies"][0]
	assert dep["callee"]["present_on_default"] is True and dep["callee"]["default_sha"] is None
	assert dep["callee"]["fetch"] == "ok"
	assert [entry["key"] for entry in dep["callee_operator_steps"]] == ["pr-8"]
	assert payload["cross_repo_dependencies_status"] == "partial"
	assert "reason=default_sha_unavailable" in result.stderr
	assert "callee_fetch_failed" not in result.stderr and "failed_callees=" not in result.stderr


def test_oversized_caller_is_partial_and_deleted_caller_is_not(tmp_path: Path) -> None:
	big = CALLER_6092 + "#" * (256 * 1024)
	payload, state, result = _run(tmp_path, {".github/workflows/c.yml": big})
	assert payload == {"cross_repo_dependencies": [], "cross_repo_dependencies_status": "partial"}
	assert state["calls"] == [] and "reason=caller_unreadable" in result.stderr
	(tmp_path / "deleted").mkdir()
	payload, state, _result = _run(tmp_path / "deleted", {}, changed=[".github/workflows/gone.yml"])
	assert payload["cross_repo_dependencies_status"] == "none" and state["calls"] == []


def test_step_cap_is_per_callee_across_dependencies(tmp_path: Path) -> None:
	steps = [{"title": f"Step {n} tg_group_pool.yml"} for n in range(12)]
	comments = [{"id": 1, "user": {"login": "pipeline-bot"}, "body": _entry("pr-9", steps)}]
	tracker = {"number": 5, "body": writer.MARKER + "\n", "author_association": "OWNER", "user": {"login": "o"}}
	responses = {f"{CALLEE_PATH}?ref=stable": {"body": CALLEE_6092}}
	responses.update(_tracker_listing(CALLEE_REPO, [tracker]))
	responses.update(_tracker_comments(comments))
	caller = CALLER_6092.replace("  local:\n", "  pool2:\n    uses: shubhodeep1/coding-workflows/.github/workflows/tg_group_pool.yml@stable\n  local:\n")
	payload, _state, _result = _run(tmp_path, {".github/workflows/c.yml": caller}, responses)
	deps = payload["cross_repo_dependencies"]
	assert [dep["caller_job"] for dep in deps] == ["pool", "pool2"]
	first, second = (dep["callee_operator_steps"] for dep in deps)
	assert first == second
	assert sum(len(entry["steps"]) for entry in first) == 10


def test_no_cross_repo_uses_makes_no_calls(tmp_path: Path) -> None:
	caller = "on: push\njobs:\n  a:\n    uses: ./.github/workflows/x.yml\n  b:\n    uses: O/R/.github/workflows/y.yml@main\n"
	payload, state, result = _run(tmp_path, {".github/workflows/c.yml": caller, "README.md": "x"})
	assert payload == {"cross_repo_dependencies": [], "cross_repo_dependencies_status": "none"}
	assert state["calls"] == []
	assert "outcome=none" in result.stderr


def test_non_workflow_changes_make_no_calls(tmp_path: Path) -> None:
	payload, state, _result = _run(tmp_path, {"docs/x.yml": CALLER_6092})
	assert payload["cross_repo_dependencies_status"] == "none" and state["calls"] == []


def test_callees_beyond_the_cap_are_skipped(tmp_path: Path) -> None:
	jobs = "".join(f"  j{n}:\n    uses: other/repo{n}/.github/workflows/w.yml@stable\n" for n in range(6))
	payload, state, _result = _run(tmp_path, {".github/workflows/c.yml": "on: push\njobs:\n" + jobs})
	deps = payload["cross_repo_dependencies"]
	assert [dep.get("skipped") for dep in deps] == [None] * 5 + ["cap"]
	assert payload["cross_repo_dependencies_status"] == "partial"
	assert not any("other/repo5" in " ".join(call) for call in state["calls"])
	payload, _state, _result = _run(tmp_path / "two", {".github/workflows/c.yml": "on: push\njobs:\n" + jobs}, max_callees="2")
	assert [dep.get("skipped") for dep in payload["cross_repo_dependencies"]].count("cap") == 4


def test_gh_failure_is_partial_and_exits_zero(tmp_path: Path) -> None:
	payload, _state, result = _run(tmp_path, {".github/workflows/c.yml": CALLER_6092}, {}, env_extra={"FAKE_GH_FAIL_ALL": "1"})
	assert payload["cross_repo_dependencies_status"] == "partial"
	assert payload["cross_repo_dependencies"][0]["callee"]["fetch"] == "failed"
	assert "outcome=partial" in result.stderr


def test_malformed_caller_yaml_falls_back_to_regex(tmp_path: Path) -> None:
	caller = "jobs:\n  pool:\n    uses: shubhodeep1/coding-workflows/.github/workflows/tg_group_pool.yml@stable\n  bad: [\n"
	payload, _state, _result = _run(tmp_path, {".github/workflows/c.yml": caller}, _ok_callee())
	assert payload["cross_repo_dependencies_status"] == "partial"
	dep = payload["cross_repo_dependencies"][0]
	assert dep["callee"]["file"] == CALLEE_FILE and dep["checks"] == {}


def test_malformed_callee_yaml_is_partial(tmp_path: Path) -> None:
	payload, _state, _result = _run(tmp_path, {".github/workflows/c.yml": CALLER_6092}, _ok_callee("on: [\n"))
	assert payload["cross_repo_dependencies_status"] == "partial"
	assert payload["cross_repo_dependencies"][0]["interface"] is None


def test_unreadable_files_json_is_unavailable(tmp_path: Path) -> None:
	result = subprocess.run([sys.executable, str(HELPER), "context", "--repo", "o/r", "--target-dir", str(tmp_path),
		"--files-json", str(tmp_path / "missing.json"), "--support-dir", str(tmp_path)], capture_output=True, text=True, check=False)
	assert result.returncode == 0
	assert json.loads(result.stdout) == {"cross_repo_dependencies": [], "cross_repo_dependencies_status": "unavailable"}
	assert "outcome=unavailable reason=files_unreadable" in result.stderr


def test_bad_refs_and_owners_never_reach_gh(tmp_path: Path) -> None:
	caller = ("on: push\njobs:\n"
		"  a:\n    uses: o2/r2/.github/workflows/w.yml@../../x\n"
		"  b:\n    uses: ../r2/.github/workflows/w.yml@main\n"
		"  c:\n    uses: o2/r2/.github/workflows/w.yml@ma;in\n")
	payload, state, _result = _run(tmp_path, {".github/workflows/c.yml": caller})
	assert payload["cross_repo_dependencies_status"] == "none"
	assert state["calls"] == []


def test_registry_file_is_valid() -> None:
	registry = json.loads(REGISTRY.read_text(encoding="utf-8"))
	assert registry["version"] == 1
	assert {gate["id"] for gate in registry["gates"]} == {"agent-db-bridge-oidc", "claude-pool-broker"}
	for gate in registry["gates"]:
		for key in ("id", "match", "system", "gate", "entry_template", "verify"):
			assert gate[key]
	broker = next(gate for gate in registry["gates"] if gate["id"] == "claude-pool-broker")
	assert (ROOT / broker["source_allowlist"]["path"]).is_file()
