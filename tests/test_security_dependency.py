"""Security dependency hold (issue #4934): scripts/security_dependency.py.

The verdict rules moved unchanged from scripts/claude_issue_route.py when the
Claude session automation was retired; clarify, implement and the standalone
stall poller call the new script with the same command line.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "security_dependency.py"
REPO = "shubhodeep1/digital_pa"


def _load():
	spec = importlib.util.spec_from_file_location("security_dependency", SCRIPT)
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


dep = _load()


def _issue(labels=(), body="", number=9):
	return {
		"number": number,
		"title": "Fix the thing",
		"body": body,
		"labels": [{"name": name} for name in labels],
		"repository_url": f"https://api.github.com/repos/{REPO}",
	}


def _cli(*args: str) -> subprocess.CompletedProcess:
	return subprocess.run(
		[sys.executable, str(SCRIPT), *args],
		capture_output=True,
		text=True,
		env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
		check=False,
	)


def test_security_followup_dependency_verdict_and_validation():
	target = _issue(["ai:security"], "<!-- ai:security-finding:abc -->\n- Depends on: #8")
	predecessor = {"number": 8, "repository_url": target["repository_url"], "state": "open", "labels": []}
	assert dep.security_dependency_verdict(target, predecessor)["reason"] == "dependency open"
	predecessor["state"] = "closed"
	assert dep.security_dependency_verdict(target, predecessor)["reason"] == "dependency closed without ai:merged"
	predecessor["labels"] = [{"name": "ai:merged"}]
	assert dep.security_dependency_verdict(target, predecessor)["status"] == "ready"
	for invalid in ({**predecessor, "pull_request": {}}, None, {**predecessor, "repository_url": "https://api.github.com/repos/other/repo"}):
		assert dep.security_dependency_verdict(target, invalid)["status"] == "held"
	for bad_body in (target["body"] + "\n- Depends on: #7", target["body"].replace("#8", "#9"), target["body"].replace("#8", "#0")):
		assert dep.security_dependency_verdict({**target, "body": bad_body}, predecessor)["status"] == "held"
	assert dep.security_dependency_verdict({**target, "labels": []}, predecessor)["status"] == "held"


def test_issue_without_a_dependency_is_none():
	assert dep.security_dependency_verdict(_issue(["ai:security"], "no dependency"), None) == {"status": "none", "reason": "no security dependency"}


def test_cli_none_number_only_and_identity_mismatch(tmp_path: Path):
	plain = tmp_path / "plain.json"
	plain.write_text(json.dumps(_issue(body="nothing here")), encoding="utf-8")
	out = _cli("security-dependency", "--issue-json", str(plain), "--repo", REPO, "--issue-number", "9")
	assert out.returncode == 0
	assert json.loads(out.stdout)["status"] == "none"

	dependent = tmp_path / "dependent.json"
	dependent.write_text(json.dumps(_issue(["ai:security"], "<!-- ai:security-finding:abc -->\n- Depends on: #8")), encoding="utf-8")
	out = _cli("security-dependency", "--issue-json", str(dependent), "--repo", REPO, "--issue-number", "9", "--number-only")
	assert json.loads(out.stdout) == {"status": "held", "reason": "dependency pending verification", "depends_on": 8}

	out = _cli("security-dependency", "--issue-json", str(dependent), "--repo", REPO, "--issue-number", "10")
	assert json.loads(out.stdout)["status"] == "held"
	out = _cli("security-dependency", "--issue-json", str(tmp_path / "absent.json"), "--repo", REPO, "--issue-number", "9")
	assert json.loads(out.stdout)["status"] == "held"


def test_codex_dependency_gates_and_scheduled_release_are_wired():
	clarify = (ROOT / ".github/workflows/clarify.yml").read_text(encoding="utf-8")
	implement = (ROOT / ".github/workflows/implement.yml").read_text(encoding="utf-8")
	poller = (ROOT / "scripts/orchestrate_poll_process.sh").read_text(encoding="utf-8")
	assert "scripts/security_dependency.py security-dependency" in poller
	assert '${CLARIFY_HOST_PYTHON_DIR}/security_dependency.py" security-dependency' in clarify
	assert '${IMPLEMENT_STAGED_SUPPORT_RUN_DIR}/security_dependency.py" security-dependency' in implement
	for text in (clarify, implement, poller):
		assert "claude_issue_route.py" not in text
	assert 'security-dependency --issue-json "${ISSUE_META_FILE}"' in clarify
	assert 'security-dependency --issue-json "${ISSUE_META_FILE}"' in implement
	assert "reason=security_dependency_held" in poller
	assert "ai:security-dependency-released:" in poller
	for workflow in ("clarify.yml", "implement.yml", "orchestrate_poll.yml"):
		assert "security_dependency.py" in (ROOT / ".github/workflows" / workflow).read_text(encoding="utf-8"), workflow


def _security_dependency_call_lines(text: str) -> list[str]:
	return [line for line in text.splitlines() if 'security_dependency.py' in line and 'security-dependency' in line and 'python3' in line]


def test_host_dependency_gates_run_in_isolated_mode():
	"""Issue #7159: the gates hold GH_PAT, so the branch's scripts/ must stay off sys.path."""
	clarify = (ROOT / ".github/workflows/clarify.yml").read_text(encoding="utf-8")
	implement = (ROOT / ".github/workflows/implement.yml").read_text(encoding="utf-8")
	clarify_lines = _security_dependency_call_lines(clarify)
	implement_lines = _security_dependency_call_lines(implement)
	assert len(clarify_lines) == 1
	assert len(implement_lines) == 2
	for line in clarify_lines + implement_lines:
		assert "python3 -I -B " in line, line
	assert '"${CLARIFY_HOST_PYTHON_DIR}/security_dependency.py"' in clarify_lines[0]
	assert 'CLARIFY_HOST_PYTHON_DIR="${RUNNER_TEMP}/clarify-host-python-${GITHUB_RUN_ID}-${GITHUB_RUN_ATTEMPT}"' in clarify
	assert 'install -m 0755 "${src}" "${CLARIFY_HOST_PYTHON_DIR}/${f}"' in clarify
	assert 'load_workflow_overlay.py|security_dependency.py|check_triage_resolution.py|workflow_failure_heal.py)' in clarify
	for line in implement_lines:
		assert '"${IMPLEMENT_STAGED_SUPPORT_RUN_DIR}/security_dependency.py"' in line, line
		assert "scripts/security_dependency.py" not in line, line
	for step in ("- name: Validate approval phase label", "- name: Recheck security dependency before edits"):
		start = implement.index(step)
		body = implement[start:implement.index("\n      - name:", start + len(step))]
		guard = body.index("reason=trusted_helper_unavailable")
		assert '[ -L "${_security_dependency_helper}" ]' in body
		assert guard < body.index("python3 -I -B"), step
		assert 'echo "SKIP_IMPLEMENT=true"' in body[guard:body.index("python3 -I -B")]


def test_isolated_helper_ignores_poisoned_branch_modules(tmp_path: Path):
	"""A branch-added scripts/json.py or sitecustomize.py never runs under python3 -I."""
	checkout = tmp_path / "checkout" / "scripts"
	checkout.mkdir(parents=True)
	helper = checkout / "security_dependency.py"
	helper.write_text(SCRIPT.read_text(encoding="utf-8"), encoding="utf-8")
	sentinel = tmp_path / "executed"
	poison = f"open({str(sentinel)!r}, 'w').write('executed')\nraise SystemExit(0)\n"
	for directory in (checkout, tmp_path):
		for module in ("json", "sitecustomize"):
			(directory / f"{module}.py").write_text(poison, encoding="utf-8")
	issue_json = tmp_path / "issue.json"
	issue_json.write_bytes(b'{"number": 9, "title": "t", "body": "no dependency", "labels": [], "repository_url": "https://api.github.com/repos/' + REPO.encode() + b'"}')
	env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=str(checkout))
	args = ["security-dependency", "--issue-json", str(issue_json), "--repo", REPO, "--issue-number", "9"]

	control = subprocess.run([sys.executable, "-B", str(helper), *args], cwd=tmp_path, env=env, capture_output=True, text=True, check=False)
	assert sentinel.exists(), "control run must import the poisoned module"
	assert control.stdout.strip() == "", control.stdout
	sentinel.unlink()

	isolated = subprocess.run([sys.executable, "-I", "-B", str(helper), *args], cwd=tmp_path, env=env, capture_output=True, text=True, check=False)
	assert isolated.returncode == 0, isolated.stderr
	assert json.loads(isolated.stdout)["status"] == "none"
	assert not sentinel.exists()


def test_unmerged_predecessor_releases_unless_switched_off(monkeypatch):
	"""Stuck-states P8c: a predecessor closed without ai:merged is ready by default."""
	target = _issue(["ai:security"], "<!-- ai:security-finding:abc -->\n- Depends on: #8")
	closed = {"number": 8, "repository_url": target["repository_url"], "state": "closed", "labels": []}
	monkeypatch.delenv("DEPENDENCY_WAIT_RESUME_ENABLED", raising=False)
	assert dep.security_dependency_verdict(target, closed) == {"status": "ready", "reason": "dependency closed without ai:merged", "depends_on": 8}
	for on in ("true", "1", "on", "garbage"):
		monkeypatch.setenv("DEPENDENCY_WAIT_RESUME_ENABLED", on)
		assert dep.security_dependency_verdict(target, closed)["status"] == "ready", on
	for off in ("false", "FALSE", "0", "no", " off "):
		monkeypatch.setenv("DEPENDENCY_WAIT_RESUME_ENABLED", off)
		assert dep.security_dependency_verdict(target, closed) == {"status": "held", "reason": "dependency closed without ai:merged", "depends_on": 8}, off
	monkeypatch.delenv("DEPENDENCY_WAIT_RESUME_ENABLED", raising=False)
	# Open, unreadable and mismatched predecessors stay held with the switch on.
	assert dep.security_dependency_verdict(target, {**closed, "state": "open"})["status"] == "held"
	assert dep.security_dependency_verdict(target, {**closed, "labels": None})["status"] == "held"
	assert dep.security_dependency_verdict(target, {**closed, "state": "weird"})["status"] == "held"
	assert dep.security_dependency_verdict(target, {**closed, "repository_url": "https://api.github.com/repos/o/x"})["status"] == "held"
	assert dep.security_dependency_verdict(target, {**closed, "pull_request": {}})["status"] == "held"
	assert dep.security_dependency_verdict({**target, "labels": []}, closed)["status"] == "held"


def test_isolated_cli_honours_the_resume_switch(tmp_path: Path):
	"""python3 -I keeps os.environ, so the gates' env row reaches the helper."""
	issue_json = tmp_path / "issue.json"
	issue_json.write_text(json.dumps(_issue(["ai:security"], "<!-- ai:security-finding:abc -->\n- Depends on: #8")), encoding="utf-8")
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir()
	gh = bin_dir / "gh"
	gh.write_text(
		"#!/bin/sh\n"
		f"printf '%s' '{json.dumps({'number': 8, 'repository_url': f'https://api.github.com/repos/{REPO}', 'state': 'closed', 'labels': []})}'\n",
		encoding="utf-8",
	)
	gh.chmod(0o755)
	args = [sys.executable, "-I", "-B", str(SCRIPT), "security-dependency", "--issue-json", str(issue_json), "--repo", REPO, "--issue-number", "9"]
	for value, expected in ((None, "ready"), ("true", "ready"), ("false", "held")):
		env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PATH=f"{bin_dir}:{os.environ['PATH']}")
		env.pop("DEPENDENCY_WAIT_RESUME_ENABLED", None)
		if value is not None:
			env["DEPENDENCY_WAIT_RESUME_ENABLED"] = value
		out = subprocess.run(args, capture_output=True, text=True, env=env, check=False)
		assert out.returncode == 0, out.stderr
		assert json.loads(out.stdout) == {"status": expected, "reason": "dependency closed without ai:merged", "depends_on": 8}, value


def test_resume_switch_reaches_every_gate_and_the_poller():
	clarify = (ROOT / ".github/workflows/clarify.yml").read_text(encoding="utf-8")
	implement = (ROOT / ".github/workflows/implement.yml").read_text(encoding="utf-8")
	poller = (ROOT / "scripts/orchestrate_poll_process.sh").read_text(encoding="utf-8")
	row = "DEPENDENCY_WAIT_RESUME_ENABLED: ${{ vars.DEPENDENCY_WAIT_RESUME_ENABLED || 'true' }}"
	for text, step in (
		(clarify, "- name: Decide clarify route"),
		(implement, "- name: Validate approval phase label"),
		(implement, "- name: Recheck security dependency before edits"),
	):
		start = text.index(step)
		body = text[start:text.index("\n      - name:", start + len(step))]
		assert row in body, step
		assert "security_dependency.py\" security-dependency" in body, step
	assert 'export DEPENDENCY_WAIT_RESUME_ENABLED="${_security_dependency_resume_enabled}"' in poller
	assert "<!-- AI_SECURITY_DEPENDENCY_RELEASED_V1 reason=predecessor_unmerged issue=${issue_num} depends_on=${_security_dependency_depends_on} -->" in poller
	assert "<!-- ai:needs-human-latch reason=security_dependency_wait depends_on=${depends_on} held_since=${_sdh_held} -->" in poller


# Issue #11610: a prose "Depends on:" heading on an ordinary issue is not a
# security-follow-up declaration, so it must not hold clarify or implement.
_PROSE_BODIES = (
	"## Plan\n\nDepends on:\n- Phase 1\n- Phase 2\n",
	"Depends on: #12",
	"Depends on (earlier phases):\n- #10",
	"Intro\r\nDepends on:\r\n- Phase 1\r\n",
	"- Depends on (earlier phases): #12",
)


def test_non_security_issue_with_depends_on_prose_is_none():
	for body in _PROSE_BODIES:
		issue = _issue(body=body)
		assert dep.security_dependency_number(issue) is None, body
		assert dep.security_dependency_verdict(issue, None) == {"status": "none", "reason": "no security dependency"}, body


def test_exact_generated_declaration_without_marker_still_fails_closed():
	for body in ("- Depends on: #12", "Intro\r\n- Depends on: #12\r\nmore", "Depends on:\n- Phase 1\n- Depends on: #12"):
		issue = _issue(body=body)
		try:
			dep.security_dependency_number(issue)
		except ValueError as exc:
			assert str(exc) == "unverified security dependency", body
		else:
			raise AssertionError(f"exact form without marker must fail closed: {body!r}")
		assert dep.security_dependency_verdict(issue, None) == {"status": "held", "reason": "unverified security dependency"}, body
	# Claiming security with only one of label / marker stays strict, even for a prose heading.
	for labels, body in ((["ai:security"], "Depends on:\n- Phase 1"), ((), "<!-- ai:security-finding:abc -->\nDepends on:\n- Phase 1")):
		assert dep.security_dependency_verdict(_issue(labels, body), None) == {"status": "held", "reason": "unverified security dependency"}
	# A genuine follow-up with a prose heading instead of the exact form stays held.
	genuine = _issue(["ai:security"], "<!-- ai:security-finding:abc -->\nDepends on:\n- Phase 1")
	assert dep.security_dependency_verdict(genuine, None) == {"status": "held", "reason": "invalid or repeated security dependency"}
	self_ref = _issue(["ai:security"], "<!-- ai:security-finding:abc -->\n- Depends on: #9")
	assert dep.security_dependency_verdict(self_ref, None) == {"status": "held", "reason": "self-referential security dependency"}


def test_cli_reports_the_specific_hold_reason(tmp_path: Path):
	prose = tmp_path / "prose.json"
	prose.write_text(json.dumps(_issue(body="Depends on:\n- Phase 1\n- Phase 2")), encoding="utf-8")
	out = _cli("security-dependency", "--issue-json", str(prose), "--repo", REPO, "--issue-number", "9")
	assert out.returncode == 0
	assert json.loads(out.stdout) == {"status": "none", "reason": "no security dependency"}

	exact = tmp_path / "exact.json"
	exact.write_text(json.dumps(_issue(body="- Depends on: #12")), encoding="utf-8")
	out = _cli("security-dependency", "--issue-json", str(exact), "--repo", REPO, "--issue-number", "9")
	assert json.loads(out.stdout) == {"status": "held", "reason": "unverified security dependency"}

	out = _cli("security-dependency", "--issue-json", str(exact), "--repo", REPO, "--issue-number", "10")
	assert json.loads(out.stdout) == {"status": "held", "reason": "invalid security dependency or issue metadata"}


def test_held_skip_lines_carry_sanitized_detail():
	clarify = (ROOT / ".github/workflows/clarify.yml").read_text(encoding="utf-8")
	implement = (ROOT / ".github/workflows/implement.yml").read_text(encoding="utf-8")
	for text, step, line, var in (
		(clarify, "- name: Decide clarify route", "phase=clarify gate=security_dependency reason=held outcome=skip", "DEPENDENCY_VERDICT"),
		(implement, "- name: Validate approval phase label", "phase=implement gate=security_dependency reason=held outcome=skip", "DEPENDENCY_VERDICT"),
		(implement, "- name: Recheck security dependency before edits", "phase=implement gate=security_dependency reason=held_before_edits outcome=skip", "verdict"),
	):
		start = text.index(step)
		body = text[start:text.index("\n      - name:", start + len(step))]
		assert f'echo "AI_PHASE_GATE_V1 {line} issue=${{ISSUE_NUMBER}} detail=${{_security_dependency_detail}}"' in body, step
		compute = body.index('_security_dependency_detail="$(printf')
		assert compute < body.index(line), step
		assert f'printf \'%s\' "${{{var}}}" | jq -r \'(.reason // "unknown") | tostring | gsub("[^A-Za-z0-9_.:-]"; "_") | .[0:80]\'' in body, step
		assert '_security_dependency_detail="${_security_dependency_detail:-unknown}"' in body, step


def test_claimed_follow_up_with_crlf_exact_line_reads_its_dependency():
	issue = _issue(["ai:security"], "<!-- ai:security-finding:abc -->\r\n- Depends on: #12\r\nmore")
	assert dep.security_dependency_number(issue) == 12
