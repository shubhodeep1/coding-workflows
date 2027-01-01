"""Issue #12836: the support main-branch read falls back to the job token.

When the GH_PAT read of `repos/shubhodeep1/coding-workflows/branches/main`
fails (rc 75 from gh_api_retry in the security audit, any failure of the plain
`gh api` read in the unblock judge), the step reads main once more with the job
token. The protection and commit checks apply unchanged to the answer, and the
step still fails closed when no read answered or main is not protected.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
SOURCE_REPO = "shubhodeep1/coding-workflows"
MAIN_API = f"repos/{SOURCE_REPO}/branches/main"
TIP = "c" * 40
PAT = "pat-token"
JOB = "job-token"

_FAKE_API = """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
if args and args[0] == "api":
	args = args[1:]
while args and args[0] in ("--idempotent", "--optional"):
	args = args[1:]
endpoint = args[0] if args else ""
token = os.environ.get("GH_TOKEN", "")
who = {"pat-token": "pat", "job-token": "job"}.get(token, "other")
with open(os.environ["MOCK_API_LOG"], "a", encoding="utf-8") as fh:
	fh.write(json.dumps([who, endpoint]) + "\\n")
config = json.loads(os.environ["MOCK_API_CONFIG"]).get(who, {"rc": 1})
rc = int(config.get("rc", 1))
if rc == 0:
	print(json.dumps(config.get("body", {})))
else:
	sys.stderr.write("HTTP 403: API rate limit exceeded\\n")
sys.exit(rc)
"""


def _write_exec(path: Path, text: str) -> None:
	path.write_text(text, encoding="utf-8")
	path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _step_run(workflow: str, job: str) -> str:
	doc = yaml.safe_load((ROOT / ".github/workflows" / workflow).read_text(encoding="utf-8"))
	matches = [step for step in doc["jobs"][job]["steps"] if step.get("id") == "resolve_support"]
	assert len(matches) == 1
	return matches[0]["run"]


def _protected(protected: bool = True) -> dict:
	return {"rc": 0, "body": {"protected": protected, "commit": {"sha": TIP}}}


def _run(
	kind: str,
	config: dict,
	*,
	job_token: str = JOB,
	caller: str = SOURCE_REPO,
	ref_suffix: str = "refs/heads/main",
	helpers: bool = True,
) -> tuple[subprocess.CompletedProcess[str], str, list[list[str]]]:
	if kind == "audit":
		run = _step_run("security-audit.yml", "security-audit")
		workflow_file = "security-audit.yml"
	else:
		run = _step_run("unblock_judge.yml", "unblock-judge")
		workflow_file = "unblock_judge.yml"
	with tempfile.TemporaryDirectory(prefix="support-main-job-token-") as td:
		workspace = Path(td)
		bin_dir = workspace / "bin"
		bin_dir.mkdir()
		fake_api = workspace / "fake_api.py"
		_write_exec(fake_api, _FAKE_API)
		log_path = workspace / "api.log"
		output_path = workspace / "output"
		env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
		for key in ("AI_COMMENT_JOB_TOKEN", "GH_API_RETRY_HELPERS", "GITHUB_TOKEN"):
			env.pop(key, None)
		if kind == "audit" and helpers:
			helpers_path = workspace / "gh_helpers.sh"
			helpers_path.write_text(f'gh_api_retry() {{ "{fake_api}" "$@"; }}\n', encoding="utf-8")
			env["GH_API_RETRY_HELPERS"] = str(helpers_path)
			# A stray plain `gh api` call would be visible as an "unexpected" read.
			_write_exec(bin_dir / "gh", "#!/bin/sh\necho unexpected-gh >&2\nexit 1\n")
		else:
			_write_exec(bin_dir / "gh", f'#!/bin/sh\nexec "{fake_api}" "$@"\n')
		env.update(
			{
				"PYTHONDONTWRITEBYTECODE": "1",
				"GH_TOKEN": PAT,
				"AI_COMMENT_JOB_TOKEN": job_token,
				"CALLER_REPOSITORY": caller,
				"GITHUB_REPOSITORY": caller,
				"GITHUB_OUTPUT": str(output_path),
				"GITHUB_ENV": str(workspace / "env"),
				"GITHUB_WORKSPACE": str(workspace),
				"PATH": f"{bin_dir}{os.pathsep}{env.get('PATH', '')}",
				"MOCK_API_LOG": str(log_path),
				"MOCK_API_CONFIG": json.dumps(config),
				"WORKFLOW_JOB_JSON": json.dumps(
					{
						"workflow_repository": SOURCE_REPO,
						"workflow_ref": f"{SOURCE_REPO}/.github/workflows/{workflow_file}@{ref_suffix}",
					}
				),
			}
		)
		proc = subprocess.run(
			["bash", "--noprofile", "--norc", "-e"],
			input=run,
			cwd=workspace,
			env=env,
			capture_output=True,
			text=True,
			encoding="utf-8",
		)
		output = output_path.read_text(encoding="utf-8") if output_path.exists() else ""
		reads = (
			[json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line]
			if log_path.exists()
			else []
		)
	assert JOB not in proc.stdout and JOB not in proc.stderr
	assert "unexpected-gh" not in proc.stderr
	return proc, output, reads


def _who(reads: list[list[str]]) -> list[str]:
	return [who for who, _ in reads]


def _expected_output(kind: str) -> str:
	if kind == "audit":
		return f"support_sha={TIP}\nprotected_main_sha={TIP}\n"
	return f"support_sha={TIP}\n"


def test_rate_limited_pat_read_resolves_through_the_job_token() -> None:
	for kind in ("audit", "unblock"):
		proc, output, reads = _run(kind, {"pat": {"rc": 75}, "job": _protected()})
		assert proc.returncode == 0, (kind, proc.stdout, proc.stderr)
		assert output == _expected_output(kind)
		assert proc.stdout.count("SUPPORT_REF source=main_job_token") == 1
		assert reads == [["pat", MAIN_API], ["job", MAIN_API]]


def test_unblock_judge_any_failed_pat_read_gets_the_job_token_read() -> None:
	for rc in (1, 2):
		proc, output, reads = _run("unblock", {"pat": {"rc": rc}, "job": _protected()})
		assert proc.returncode == 0, proc.stderr
		assert output == _expected_output("unblock")
		assert _who(reads) == ["pat", "job"]
		assert "UNBLOCK_SUPPORT_RESOLVE outcome=ok" in proc.stdout


def test_both_reads_refused_fail_closed_with_read_failure_text() -> None:
	for kind in ("audit", "unblock"):
		proc, output, reads = _run(kind, {"pat": {"rc": 75}, "job": {"rc": 75}})
		assert proc.returncode == 1, (kind, proc.stdout)
		assert output == ""
		assert "main branch could not be read." in proc.stdout
		assert "not confirmed protected" not in proc.stdout
		assert "source=main_job_token" not in proc.stdout
		assert _who(reads) == ["pat", "job"]
		if kind == "unblock":
			assert "UNBLOCK_SUPPORT_RESOLVE outcome=fail reason=main_read_failed" in proc.stdout


def test_unprotected_main_fails_closed_from_either_token() -> None:
	for kind in ("audit", "unblock"):
		for config, expected_reads in (
			({"pat": _protected(False), "job": _protected()}, ["pat"]),
			({"pat": {"rc": 75}, "job": _protected(False)}, ["pat", "job"]),
		):
			proc, output, reads = _run(kind, config)
			assert proc.returncode == 1, (kind, config)
			assert output == ""
			assert "main branch is not confirmed protected." in proc.stdout
			assert "could not be read" not in proc.stdout
			assert _who(reads) == expected_reads
			if kind == "unblock":
				assert "UNBLOCK_SUPPORT_RESOLVE outcome=fail reason=main_unprotected" in proc.stdout


def test_invalid_commit_from_the_job_token_fails_closed() -> None:
	bad = {"rc": 0, "body": {"protected": True, "commit": {"sha": "not-a-sha"}}}
	for kind in ("audit", "unblock"):
		proc, output, _ = _run(kind, {"pat": {"rc": 75}, "job": bad})
		assert proc.returncode == 1
		assert output == ""


def test_healthy_first_read_makes_no_second_call() -> None:
	for kind in ("audit", "unblock"):
		proc, output, reads = _run(kind, {"pat": _protected(), "job": _protected()})
		assert proc.returncode == 0, proc.stderr
		assert output == _expected_output(kind)
		assert reads == [["pat", MAIN_API]]
		assert "SUPPORT_REF" not in proc.stdout


def test_audit_non_rate_limit_failure_makes_no_job_token_read() -> None:
	for rc in (1, 2):
		proc, output, reads = _run("audit", {"pat": {"rc": rc}, "job": _protected()})
		assert proc.returncode == 1
		assert output == ""
		assert _who(reads) == ["pat"]
		assert "main branch could not be read." in proc.stdout


def test_empty_or_same_job_token_makes_no_second_read() -> None:
	for kind in ("audit", "unblock"):
		for job_token in ("", PAT):
			proc, output, reads = _run(kind, {"pat": {"rc": 75}, "job": _protected()}, job_token=job_token)
			assert proc.returncode == 1, (kind, job_token)
			assert output == ""
			assert _who(reads) == ["pat"]
			assert "main branch could not be read." in proc.stdout


def test_consumer_stable_rate_limited_makes_no_job_token_read() -> None:
	for kind in ("audit", "unblock"):
		proc, output, reads = _run(
			kind,
			{"pat": {"rc": 75}, "job": {"rc": 0, "body": {"object": {"type": "commit", "sha": TIP}}}},
			caller="owner/consumer",
			ref_suffix="refs/tags/stable",
		)
		assert proc.returncode == 1
		assert output == ""
		assert reads == [["pat", f"repos/{SOURCE_REPO}/git/ref/tags/stable"]]
		assert "SUPPORT_REF" not in proc.stdout


def test_audit_without_retry_helper_any_failed_read_gets_the_job_token_read() -> None:
	# Bootstrap unavailable: the plain `gh api` shim never returns 75.
	for rc in (1, 2):
		proc, output, reads = _run("audit", {"pat": {"rc": rc}, "job": _protected()}, helpers=False)
		assert proc.returncode == 0, proc.stderr
		assert output == _expected_output("audit")
		assert reads == [["pat", MAIN_API], ["job", MAIN_API]]
		assert proc.stdout.count("SUPPORT_REF source=main_job_token") == 1
	proc, output, reads = _run("audit", {"pat": {"rc": 1}, "job": {"rc": 1}}, helpers=False)
	assert proc.returncode == 1 and output == ""
	assert "main branch could not be read." in proc.stdout
	assert _who(reads) == ["pat", "job"]
