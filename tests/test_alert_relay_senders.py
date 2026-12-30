"""Contract tests for alert relay Phase 2: every pipeline Telegram sender
tries ALERT_RELAY_URL first and falls back to api.telegram.org.

Sender rule (issue #10945, refs #10895): ALERT_RELAY_URL defaults to
https://alert-relay.shubhodeep.workers.dev, only an https:// value uses the
relay ("off" sends direct), the relay call has a 5 s timeout and carries
X-Alert-Source / X-Alert-Level / X-Alert-Run-Url, a reply with
X-Alert-Relay: 1 is final, and anything else runs the existing direct call.
scripts/tg_helpers.sh is covered behaviourally in
tests/test_tg_helpers_alert_inbox.py and alerts.py in
tests/test_runner_scaler_clients.py; this file pins the inline sites.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
DIRECT_URL = 'api.telegram.org/bot${TG_BOT_SECRET}/sendMessage'
DEFAULT_RELAY = 'https://alert-relay.shubhodeep.workers.dev'
ENV_LINE = '${{ vars.ALERT_RELAY_URL }}'
RELAY_MARKERS = (
	'${ALERT_RELAY_URL:-' + DEFAULT_RELAY + '}',
	'== https://*',
	'--max-time 5',
	'-D "${',
	'X-Alert-Source: ${GITHUB_REPOSITORY}',
	'X-Alert-Level: ',
	'X-Alert-Run-Url: ${GITHUB_SERVER_URL}/${GITHUB_REPOSITORY}/actions/runs/${GITHUB_RUN_ID}',
	"grep -qi '^x-alert-relay:[[:space:]]*1[[:space:]]*$'",
)

# workflow -> expected (inline site count, relay levels in site order)
WORKFLOW_SITES = {
	'.github/workflows/update_workflows.yml': ['${TG_LEVEL}', 'ERROR', 'ERROR'],
	'.github/workflows/implement.yml': ['CRITICAL'],
	'.github/workflows/validation-refresh.yml': ['WARNING'],
	'.github/workflows/test-and-mark-stable.yml': ['${tg_relay_level}'],
	# WARNING: the inline skip-branch alert of 'Record unverified activation' (#11311).
	'.github/workflows/issue_pr_status.yml': ['DEBUG', 'WARNING'],
	'.github/workflows/check_failure_triage.yml': ['CRITICAL'],
}


def _load(path: str) -> dict:
	return yaml.safe_load((REPO_ROOT / path).read_text(encoding='utf-8'))


def _steps(doc: dict):
	for job_id, job in (doc.get('jobs') or {}).items():
		for step in job.get('steps') or []:
			yield job_id, job, step


def _env_blocks(doc: dict):
	if isinstance(doc.get('env'), dict):
		yield 'workflow', doc['env']
	for job_id, job in (doc.get('jobs') or {}).items():
		if isinstance(job.get('env'), dict):
			yield f'job {job_id}', job['env']
		for step in job.get('steps') or []:
			if isinstance(step.get('env'), dict):
				yield f"step {job_id}/{step.get('name')}", step['env']


def _site_runs(doc: dict) -> list[tuple[dict, dict, str]]:
	return [(job, step, step['run']) for _, job, step in _steps(doc) if DIRECT_URL in str(step.get('run') or '')]


@pytest.mark.parametrize('path', sorted(WORKFLOW_SITES))
def test_every_inline_workflow_site_relays_first(path: str) -> None:
	doc = _load(path)
	runs = _site_runs(doc)
	levels = []
	for _, step, run in runs:
		for marker in RELAY_MARKERS:
			assert marker in run, f'{path} step {step.get("name")!r} lacks {marker!r}'
		count = run.count(DIRECT_URL)
		assert run.count('tg_relay_done=true') == count
		assert run.count('if [ "${tg_relay_done}" != "true" ]; then') == count
		assert not [line for line in run.splitlines() if '${tg_relay_url}/bot' in line and (' -L ' in line or '--location' in line)]
		levels += re.findall(r'tg_relay_run=\(-H "X-Alert-Level: ([^"]+)"\)', run)
		# The relay call comes before the direct call it guards.
		assert run.index('${tg_relay_url}/bot${TG_BOT_SECRET}/sendMessage') < run.index(DIRECT_URL)
	assert levels == WORKFLOW_SITES[path]
	assert sum(r.count(DIRECT_URL) for _, _, r in runs) == len(WORKFLOW_SITES[path])


@pytest.mark.parametrize('path', sorted(WORKFLOW_SITES))
def test_relay_url_is_passed_wherever_alert_level_is(path: str) -> None:
	doc = _load(path)
	for where, env in _env_blocks(doc):
		if 'ALERT_MSG_LEVEL' in env:
			assert env.get('ALERT_RELAY_URL') == ENV_LINE, f'{path} {where}'
	for job, step, _ in _site_runs(doc):
		reachable = [b for b in (step.get('env'), job.get('env'), doc.get('env')) if isinstance(b, dict)]
		assert any(b.get('ALERT_RELAY_URL') == ENV_LINE for b in reachable), f'{path} {step.get("name")!r}'


def test_inline_site_total_is_eleven() -> None:
	guard = (REPO_ROOT / 'scripts/implement_handle_guard_block.sh').read_text(encoding='utf-8')
	guard_calls = guard.count('_ihgb_tg_send "${TG_MSG}" ||')
	assert guard_calls == 3
	# Twelve since #11311 added the activation-verify unverified-record site.
	assert sum(len(v) for v in WORKFLOW_SITES.values()) + guard_calls == 12


def test_release_notice_keeps_bypassing_silent() -> None:
	doc = _load('.github/workflows/test-and-mark-stable.yml')
	(_, step, run), = _site_runs(doc)
	assert 'ALERT_MSG_LEVEL' not in run
	assert '"Release "*" FAILED"*) tg_relay_level="ERROR"' in run
	assert '*) tg_relay_level="REPORT"' in run


def test_guard_block_script_relays_first() -> None:
	text = (REPO_ROOT / 'scripts/implement_handle_guard_block.sh').read_text(encoding='utf-8')
	start = text.index('_ihgb_tg_send()\n{')
	body = text[start:text.index('\n}\n', start)]
	for marker in RELAY_MARKERS[:3] + RELAY_MARKERS[4:]:
		assert marker.replace('X-Alert-Level: ', 'X-Alert-Level: CRITICAL') in body, marker
	assert '-D "${tg_relay_hdr}"' in body
	assert text.count(DIRECT_URL) == 1 and DIRECT_URL in body
	assert 'if [ "${tg_relay_done}" != "true" ]; then' in body
	assert 'tg_helpers' not in body
	for warning in ('staged-support rejection', 'scope rejection', 'destructive-commit rejection'):
		assert re.search(r'_ihgb_tg_send "\$\{TG_MSG\}" \|\| \\\n\s+echo "::warning::Telegram alert send failed for ' + warning, text)


def _function_body(text: str, name: str) -> str:
	start = text.index(f'{name}()\n{{')
	return text[start:text.index('\n}\n', start)]


def test_gh_helpers_ratelimit_send_relays_but_pin_stays_direct() -> None:
	body = _function_body((REPO_ROOT / 'scripts/gh_helpers.sh').read_text(encoding='utf-8'), '_gh_ratelimit_tg_alert')
	assert '${ALERT_RELAY_URL:-' + DEFAULT_RELAY + '}' in body
	assert '== https://*' in body and '--max-time 5' in body
	assert '"X-Alert-Level: WARNING"' in body
	assert 'X-Alert-Source: ${GITHUB_REPOSITORY}' in body and 'X-Alert-Run-Url: ${_run_url}' in body
	assert "grep -qi '^x-alert-relay:[[:space:]]*1[[:space:]]*$'" in body
	assert 'if [ "${_rl_relay_done}" != "true" ]; then' in body
	assert body.count('${_rl_relay_url}/bot${TG_BOT_SECRET}/sendMessage') == 1
	for direct in ('"${_tg_base}/getChat"', '"${_tg_base}/pinChatMessage"', '"${_tg_base}/deleteMessage"', '"${_tg_base}/sendMessage"'):
		assert direct in body
	assert '_rl_relay_url}/bot${TG_BOT_SECRET}/getChat' not in body


def test_tg_helpers_senders_use_relay_post() -> None:
	text = (REPO_ROOT / 'scripts/tg_helpers.sh').read_text(encoding='utf-8')
	assert text.count('_tg_relay_post()') == 1
	assert '_tg_relay_post "${level}" "${msg}"' in _function_body(text, '_tg_send_now')
	assert '_tg_relay_post REPORT "${msg}"' in _function_body(text, 'tg_send_report_msg')


# ---------------------------------------------------------------------------
# Behaviour: the update_workflows merge-blocked step
# ---------------------------------------------------------------------------

FAKE_CURL = r'''#!__PYTHON__
import json, os, sys
args = sys.argv[1:]
url = next((a for a in args if a.startswith("http")), "")
with open(os.environ["FAKE_CURL_LOG"], "a", encoding="utf-8") as fh:
	fh.write(json.dumps({"url": url, "argv": args}) + "\n")
mode = os.environ.get("FAKE_RELAY", "ok")
if "relay.test" in url:
	if mode == "exit":
		sys.exit(7)
	status = 500 if mode == "relayed500" else 200
	if "-D" in args:
		with open(args[args.index("-D") + 1], "w", encoding="utf-8") as fh:
			fh.write("HTTP/1.1 %d\r\n" % status)
			if mode != "noheader":
				fh.write("X-Alert-Relay: 1\r\n")
			fh.write("\r\n")
	if "-w" in args:
		sys.stdout.write(str(status))
	sys.exit(18 if mode == "cutoff" else 0)
sys.exit(0)
'''


def _merge_blocked_run() -> str:
	doc = _load('.github/workflows/update_workflows.yml')
	for _, _, step in _steps(doc):
		run = str(step.get('run') or '')
		if 'UPDATER_PR_VERIFY outcome=merge_blocked' in run and DIRECT_URL in run:
			assert '${{' not in run
			return run
	raise AssertionError('merge-blocked step not found')


@pytest.mark.parametrize('mode,kinds,warned', [
	('ok', ['relay'], False),
	('noheader', ['relay', 'direct'], False),
	('exit', ['relay', 'direct'], False),
	('relayed500', ['relay'], True),
	('cutoff', ['relay'], False),
])
def test_merge_blocked_step_relay_and_fallback(tmp_path: Path, mode: str, kinds: list[str], warned: bool) -> None:
	bindir = tmp_path / 'bin'
	bindir.mkdir()
	fake = bindir / 'curl'
	fake.write_text(FAKE_CURL.replace('__PYTHON__', sys.executable), encoding='utf-8')
	fake.chmod(0o755)
	log = tmp_path / 'calls.jsonl'
	env = {
		'PATH': f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}",
		'FAKE_CURL_LOG': str(log),
		'FAKE_RELAY': mode,
		'TMPDIR': str(tmp_path),
		'PR_NUMBER': '12',
		'PUSHED_SHA': 'a' * 40,
		'SYNC_REPO': 'o/r',
		'SYNC_RUN_URL': 'https://github.com/o/r/actions/runs/9',
		'TG_BOT_SECRET': 'bot-sentinel-token',
		'TG_ADMIN_CHAT_ID': '-100',
		'ALERT_MSG_LEVEL': 'WARNING',
		'ALERT_RELAY_URL': 'https://relay.test/',
		'GITHUB_REPOSITORY': 'o/r',
		'GITHUB_SERVER_URL': 'https://github.com',
		'GITHUB_RUN_ID': '9',
	}
	proc = subprocess.run(['bash', '-c', _merge_blocked_run()], env=env, capture_output=True, text=True, timeout=60, check=False)
	assert proc.returncode == 1
	calls = [json.loads(line) for line in log.read_text(encoding='utf-8').splitlines()]
	assert ['relay' if 'relay.test' in c['url'] else 'direct' for c in calls] == kinds
	relay = calls[0]['argv']
	assert relay[relay.index('--max-time') + 1] == '5'
	assert {'X-Alert-Level: ERROR', 'X-Alert-Source: o/r', 'X-Alert-Run-Url: https://github.com/o/r/actions/runs/9'} <= set(relay)
	assert ('::warning::Telegram send failed' in proc.stdout) is warned
	assert 'bot-sentinel-token' not in proc.stdout + proc.stderr
	assert not list(tmp_path.glob('tmp.*'))
