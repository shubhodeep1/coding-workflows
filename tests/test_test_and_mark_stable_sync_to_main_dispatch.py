"""sync-to-main's dispatch is a backstop for the push trigger (issue #11771).

Release run 51100997092 published v1.48.4 and then went red because the
`Dispatch forward-merge-stable-to-main` step got `HTTP 403: API rate limit
exceeded`, although the push to `stable` had already started the
forward-merge and `main` was up to date. The step now retries transient
failures briefly and, when the dispatch still fails, passes only if a GraphQL
comparison says `stable` has no commits `main` lacks.

These tests run the real step body with a `gh` stub on PATH; no network.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "test-and-mark-stable.yml"
JOB_ID = "sync-to-main"
STEP_NAME = "Dispatch forward-merge-stable-to-main"

RATE_LIMIT = "HTTP 403: API rate limit exceeded for user ID 1. (https://api.github.com/repos/o/r/actions/workflows/x/dispatches)\n"

# Answers come from JSON lists in env, one entry per call; the last entry is
# reused when the list runs out. Dispatch entries are [exit, stderr]; GraphQL
# entries are [exit, stdout, stderr].
GH_STUB = r"""#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["GH_CALL_LOG"], "a", encoding="utf-8") as fh:
	fh.write(json.dumps(args) + "\n")
if args[:2] == ["workflow", "run"]:
	kind, key = "dispatch", "GH_STUB_DISPATCH"
elif args[:2] == ["api", "graphql"]:
	kind, key = "graphql", "GH_STUB_GRAPHQL"
	# Like GitHub: Comparison has aheadBy, not aheadCount (issue #11771 review).
	if not any(a.startswith("query=") and "{aheadBy}" in a for a in args) or "--jq" not in args or args[args.index("--jq") + 1] != ".data.repository.ref.compare.aheadBy":
		sys.stderr.write("Field doesn't exist on type 'Comparison'\n")
		sys.exit(1)
else:
	sys.stderr.write("unexpected gh call\n")
	sys.exit(99)
answers = json.loads(os.environ.get(key, "[[0, \"\"]]"))
state = os.path.join(os.environ["GH_STUB_STATE"], kind)
n = int(open(state).read()) if os.path.exists(state) else 0
with open(state, "w") as fh:
	fh.write(str(n + 1))
entry = answers[min(n, len(answers) - 1)]
if kind == "dispatch":
	rc, err = entry
	out = ""
else:
	rc, out, err = entry
sys.stdout.write(out)
sys.stderr.write(err)
sys.exit(rc)
"""


def _workflow() -> dict:
	return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _job() -> dict:
	return _workflow()["jobs"][JOB_ID]


def _step() -> dict:
	for step in _job()["steps"]:
		if step.get("name") == STEP_NAME:
			return step
	raise AssertionError(f"step {STEP_NAME!r} not found in job {JOB_ID!r}")


def _run(tmp_path: Path, dispatch: list, graphql: list | None = None, extra_env: dict | None = None):
	body = _step()["run"]
	assert "${{" not in body
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir()
	stub = bin_dir / "gh"
	stub.write_text(GH_STUB, encoding="utf-8")
	stub.chmod(0o755)
	state = tmp_path / "state"
	state.mkdir()
	log = tmp_path / "gh_calls.jsonl"
	env = {k: v for k, v in os.environ.items() if k != "BASH_ENV" and not k.startswith("SYNC_TO_MAIN_DISPATCH")}
	env.update(
		{
			"PATH": f"{bin_dir}{os.pathsep}{env.get('PATH', '')}",
			"GITHUB_REPOSITORY": "o/r",
			"GH_CALL_LOG": str(log),
			"GH_STUB_STATE": str(state),
			"GH_STUB_DISPATCH": json.dumps(dispatch),
			"GH_STUB_GRAPHQL": json.dumps(graphql if graphql is not None else [[0, "0\n", ""]]),
			"SYNC_TO_MAIN_DISPATCH_RETRY_DELAY_SECS": "0",
		}
	)
	if extra_env:
		env.update(extra_env)
	proc = subprocess.run(["bash", "-e", "-c", body], env=env, text=True, capture_output=True, timeout=120)
	calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
	return proc, calls


def _dispatch_calls(calls: list) -> list:
	return [c for c in calls if c[:2] == ["workflow", "run"]]


def _graphql_calls(calls: list) -> list:
	return [c for c in calls if c[:2] == ["api", "graphql"]]


def test_rate_limited_dispatch_with_main_up_to_date_succeeds(tmp_path: Path) -> None:
	proc, calls = _run(tmp_path, dispatch=[[1, RATE_LIMIT]], graphql=[[0, "0\n", ""]])
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "SYNC_TO_MAIN_DISPATCH outcome=already_synced attempts=3 reason=rate_limited ahead=0" in proc.stdout
	assert "::notice::" in proc.stdout
	assert len(_dispatch_calls(calls)) == 3
	assert len(_graphql_calls(calls)) == 1


def test_rate_limit_then_success_dispatches_once(tmp_path: Path) -> None:
	proc, calls = _run(tmp_path, dispatch=[[1, RATE_LIMIT], [0, ""]])
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "SYNC_TO_MAIN_DISPATCH outcome=dispatched attempts=2" in proc.stdout
	assert "Dispatched forward-merge-stable-to-main.yml on stable branch." in proc.stdout
	dispatches = _dispatch_calls(calls)
	assert len(dispatches) == 2
	assert dispatches[-1] == ["workflow", "run", "forward-merge-stable-to-main.yml", "--repo", "o/r", "--ref", "stable"]
	assert _graphql_calls(calls) == []


def test_first_dispatch_success_skips_comparison(tmp_path: Path) -> None:
	proc, calls = _run(tmp_path, dispatch=[[0, ""]])
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "SYNC_TO_MAIN_DISPATCH outcome=dispatched attempts=1" in proc.stdout
	assert len(_dispatch_calls(calls)) == 1
	assert _graphql_calls(calls) == []


def test_failed_dispatch_with_main_behind_fails(tmp_path: Path) -> None:
	proc, calls = _run(tmp_path, dispatch=[[1, RATE_LIMIT]], graphql=[[0, "2\n", ""]])
	assert proc.returncode == 1, proc.stdout + proc.stderr
	assert "::error::" in proc.stdout
	assert "SYNC_TO_MAIN_DISPATCH outcome=failed attempts=3 reason=rate_limited ahead=2" in proc.stdout
	# A behind count is re-read while attempts remain; only the last one decides.
	assert len(_graphql_calls(calls)) == 3


def test_behind_then_caught_up_succeeds(tmp_path: Path) -> None:
	# The push-triggered forward-merge finishes between two comparison reads.
	proc, calls = _run(tmp_path, dispatch=[[1, RATE_LIMIT]], graphql=[[0, "2\n", ""], [0, "0\n", ""]])
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "SYNC_TO_MAIN_DISPATCH outcome=already_synced attempts=3 reason=rate_limited ahead=0" in proc.stdout
	assert len(_graphql_calls(calls)) == 2


def test_behind_then_unreadable_reports_unknown(tmp_path: Path) -> None:
	# A count above 0 followed by failed reads must not be reported as current.
	proc, calls = _run(tmp_path, dispatch=[[1, RATE_LIMIT]], graphql=[[0, "2\n", ""], [1, "", "HTTP 502: Bad Gateway\n"]])
	assert proc.returncode == 1, proc.stdout + proc.stderr
	assert "SYNC_TO_MAIN_DISPATCH outcome=failed attempts=3 reason=rate_limited ahead=unknown" in proc.stdout
	assert "ahead=2" not in proc.stdout
	assert len(_graphql_calls(calls)) == 3


def test_unreadable_comparison_fails(tmp_path: Path) -> None:
	# GraphQL itself refused (transient, so retried up to the attempt limit).
	proc, calls = _run(tmp_path, dispatch=[[1, RATE_LIMIT]], graphql=[[1, "", "HTTP 502: Bad Gateway\n"]])
	assert proc.returncode == 1, proc.stdout + proc.stderr
	assert "::error::" in proc.stdout
	assert "ahead=unknown" in proc.stdout
	assert len(_graphql_calls(calls)) == 3


def test_null_comparison_counts_as_unreadable(tmp_path: Path) -> None:
	proc, calls = _run(tmp_path, dispatch=[[1, RATE_LIMIT]], graphql=[[0, "null\n", ""]])
	assert proc.returncode == 1, proc.stdout + proc.stderr
	assert "SYNC_TO_MAIN_DISPATCH outcome=failed attempts=3 reason=rate_limited ahead=unknown" in proc.stdout
	assert len(_graphql_calls(calls)) == 1


def test_transient_comparison_failure_then_count_succeeds(tmp_path: Path) -> None:
	proc, calls = _run(tmp_path, dispatch=[[1, RATE_LIMIT]], graphql=[[1, "", "HTTP 503\n"], [0, "0\n", ""]])
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "outcome=already_synced" in proc.stdout
	assert len(_graphql_calls(calls)) == 2


def test_non_transient_dispatch_error_skips_retries(tmp_path: Path) -> None:
	proc, calls = _run(tmp_path, dispatch=[[1, "HTTP 404: Not Found\n"]], graphql=[[0, "0\n", ""]])
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "SYNC_TO_MAIN_DISPATCH outcome=already_synced attempts=1 reason=other ahead=0" in proc.stdout
	assert len(_dispatch_calls(calls)) == 1
	assert len(_graphql_calls(calls)) == 1


def test_server_error_reason_token(tmp_path: Path) -> None:
	proc, _calls = _run(tmp_path, dispatch=[[1, "HTTP 502: Bad Gateway\n"]], graphql=[[0, "1\n", ""]])
	assert proc.returncode == 1
	assert "reason=server_error ahead=1" in proc.stdout


def test_attempt_setting_is_clamped(tmp_path: Path) -> None:
	proc, calls = _run(
		tmp_path,
		dispatch=[[1, RATE_LIMIT]],
		extra_env={"SYNC_TO_MAIN_DISPATCH_MAX_ATTEMPTS": "99999999999999999999"},
	)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert len(_dispatch_calls(calls)) == 3


def test_non_numeric_attempt_setting_falls_back_to_default(tmp_path: Path) -> None:
	proc, calls = _run(tmp_path, dispatch=[[1, RATE_LIMIT]], extra_env={"SYNC_TO_MAIN_DISPATCH_MAX_ATTEMPTS": "x; rm"})
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert len(_dispatch_calls(calls)) == 3


def test_comparison_passes_repo_as_graphql_variables(tmp_path: Path) -> None:
	_proc, calls = _run(tmp_path, dispatch=[[1, RATE_LIMIT]])
	graphql = _graphql_calls(calls)[0]
	assert "owner=o" in graphql
	assert "name=r" in graphql
	query = next(arg for arg in graphql if arg.startswith("query="))
	assert 'qualifiedName:"refs/heads/main"' in query
	assert 'compare(headRef:"refs/heads/stable")' in query
	assert "{aheadBy}" in query
	assert "aheadCount" not in query


def test_job_contract_unchanged() -> None:
	job = _job()
	assert job["needs"] == ["release"]
	condition = " ".join(job["if"].split())
	assert condition == (
		"!cancelled() && !inputs.dry_run && !inputs.gate_only && "
		"needs.release.result == 'success' && needs.release.outputs.release_enabled == 'true'"
	)
	assert job["timeout-minutes"] == 5
	assert job["permissions"] == {"actions": "write", "contents": "read"}
	step = _step()
	assert set(step["env"]) == {"GH_TOKEN", "AI_COMMENT_SIGNING_SECRET", "AI_COMMENT_JOB_TOKEN"}
	assert '--repo "${GITHUB_REPOSITORY}"' in step["run"]
	assert "SYNC_TO_MAIN_DISPATCH outcome=" in step["run"]
