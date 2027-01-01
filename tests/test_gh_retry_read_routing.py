#!/usr/bin/env python3
"""Tests for gh_retry read routing (issue #12407, scripts/gh_helpers.sh).

With GH_RETRY_READ_ROUTING_ENABLED exactly ``true``, gh_retry sends a plain
read through ``gh_read --same-repo-only`` (job token first, PAT fallback).
With the switch unset or anything else, the command and token are today's.
Writes, GraphQL, ``gh api user``, ``rate_limit``, variables/secrets, header
reads and calls that bring their own token are never routed, and a rate limit
on a token other than the PAT never opens the GH_PAT breaker.

A fake ``gh`` on PATH records the token each call used; the job token's answer
comes from FAKE_JOB_* variables and the PAT's from FAKE_PAT_* variables.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parent.parent
GH_HELPERS = REPO_ROOT / "scripts" / "gh_helpers.sh"

JOB_TOKEN = "job-secret-token-12407"
PAT = "pat-secret-token-12407"
REPO = "owner/repo"
RATE_LIMIT = "gh: API rate limit exceeded for installation ID 1."

FAKE_GH = r"""#!/usr/bin/env bash
printf 'token=%s args=%s\n' "${GH_TOKEN:-}" "$*" >> "${FAKE_GH_CALLS}"
if [ "${GH_TOKEN:-}" = "${FAKE_JOB_TOKEN}" ]; then
	printf '%s' "${FAKE_JOB_STDOUT-job-output}"
	if [ -n "${FAKE_JOB_STDERR:-}" ]; then
		printf '%s\n' "${FAKE_JOB_STDERR}" >&2
	fi
	exit "${FAKE_JOB_RC:-0}"
fi
printf '%s' "${FAKE_PAT_STDOUT-pat-output}"
if [ -n "${FAKE_PAT_STDERR:-}" ]; then
	printf '%s\n' "${FAKE_PAT_STDERR}" >&2
fi
exit "${FAKE_PAT_RC:-0}"
"""

FAKE_SLEEP = "#!/usr/bin/env bash\nprintf '%s\\n' \"$*\" >> \"${FAKE_SLEEP_CALLS}\"\nexit 0\n"

ROUTED = (
	f"api repos/{REPO}/actions/runs/1 --jq .status",
	f"api --method GET repos/{REPO}/pulls/1",
	f"api -X GET repos/{REPO}/issues -f state=open",
	f"pr view 1 -R {REPO} --json state",
	f"run list -R {REPO} --limit 1",
	f"issue list --repo {REPO}",
	f"api repos/other/repo/pulls/1",
)

NOT_ROUTED = (
	f"api -X POST repos/{REPO}/issues/1/comments",
	f"api -XPATCH repos/{REPO}/issues/1",
	f"api -X HEAD repos/{REPO}/pulls/1",
	f"api -XHEAD repos/{REPO}/pulls/1",
	f"api --method head repos/{REPO}/pulls/1",
	f"api --method=HEAD repos/{REPO}/pulls/1",
	f"api --method PUT repos/{REPO}/pulls/1/merge",
	f"api repos/{REPO}/issues/1/comments -f body=x",
	f"api --input body.json repos/{REPO}/issues/1/comments",
	"api graphql -f query=x",
	"api graphql -X GET -f query=x",
	"api user",
	"api /user/repos",
	"api rate_limit",
	"api rate_limit?x=1",
	f"api repos/{REPO}/actions/variables",
	f"api repos/{REPO}/actions/variables/FOO",
	f"api repos/{REPO}/actions/secrets/X",
	f"api -i repos/{REPO}/pulls/1",
	f"api --include repos/{REPO}/pulls/1",
	f"api repos/{REPO}/pulls/1 GH_TOKEN=other",
	f"api -H 'Authorization: token other' repos/{REPO}/pulls/1",
	f"api --header=authorization:x repos/{REPO}/pulls/1",
	f"pr merge 1 -R {REPO}",
	f"issue comment 1 --body x -R {REPO}",
	f"workflow run ci.yml -R {REPO}",
)


def _env(tmp_path: Path, **extra: str) -> dict[str, str]:
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir(exist_ok=True)
	for name, body in (("gh", FAKE_GH), ("sleep", FAKE_SLEEP)):
		fake = bin_dir / name
		fake.write_text(body, encoding="utf-8")
		fake.chmod(0o755)
	runner_temp = tmp_path / "runner_temp"
	runner_temp.mkdir(exist_ok=True)
	env = {
		"PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
		"HOME": str(tmp_path),
		"TMPDIR": str(tmp_path),
		"RUNNER_TEMP": str(runner_temp),
		"GITHUB_RUN_ID": "12407",
		"GITHUB_RUN_ATTEMPT": "1",
		"GITHUB_JOB": "poll",
		"GITHUB_REPOSITORY": REPO,
		"GH_TOKEN": PAT,
		"GH_READ_TOKEN": JOB_TOKEN,
		"FAKE_JOB_TOKEN": JOB_TOKEN,
		"FAKE_GH_CALLS": str(tmp_path / "calls.log"),
		"FAKE_SLEEP_CALLS": str(tmp_path / "sleep.log"),
		"GH_RATE_LIMIT_BREAKER_FILE": str(tmp_path / "breaker"),
		"GH_RETRY_MAX_ATTEMPTS": "2",
		"PYTHONDONTWRITEBYTECODE": "1",
	}
	env.update(extra)
	return env


def _run(tmp_path: Path, body: str, env: dict[str, str], prefix: str = "set -euo pipefail\n") -> subprocess.CompletedProcess[str]:
	script = tmp_path / "caller.sh"
	script.write_text(f"{prefix}source '{GH_HELPERS}'\n{body}\n", encoding="utf-8")
	return subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True, timeout=60, check=False)


def _calls(env: dict[str, str]) -> list[str]:
	path = Path(env["FAKE_GH_CALLS"])
	if not path.exists():
		return []
	return path.read_text(encoding="utf-8").splitlines()


def _tokens(env: dict[str, str]) -> list[str]:
	return [line.split(" ", 1)[0].removeprefix("token=") for line in _calls(env)]


# --- classification ------------------------------------------------------------


def test_read_and_write_commands_are_classified(tmp_path: Path) -> None:
	env = _env(tmp_path, GH_RETRY_READ_ROUTING_ENABLED="true")
	commands = [f"gh {cmd}" for cmd in ROUTED + NOT_ROUTED] + [
		f"env GH_TOKEN=x gh api repos/{REPO}/pulls/1",
		f"gh_read api repos/{REPO}/pulls/1",
	]
	lines = [
		f"if _gh_retry_read_route_ok {cmd}; then echo 'routed {idx}'; else echo 'kept {idx}'; fi"
		for idx, cmd in enumerate(commands)
	]
	result = _run(tmp_path, "\n".join(lines), env)
	assert result.returncode == 0, result.stderr
	expected = [f"routed {idx}" for idx in range(len(ROUTED))] + [
		f"kept {idx}" for idx in range(len(ROUTED), len(commands))
	]
	labelled = dict(zip(result.stdout.splitlines(), commands))
	assert result.stdout.splitlines() == expected, labelled
	assert _calls(env) == []
	assert result.stderr == ""


@pytest.mark.parametrize("value", ["", "false", "TRUE", "True", "1", "yes"])
def test_switch_values_other_than_true_route_nothing(tmp_path: Path, value: str) -> None:
	extra = {"GH_RETRY_READ_ROUTING_ENABLED": value} if value else {}
	env = _env(tmp_path, **extra)
	result = _run(
		tmp_path,
		f'if _gh_retry_read_route_ok gh api repos/{REPO}/pulls/1; then echo routed; else echo kept; fi\n'
		'echo "sum=${_GH_RETRY_READ_ROUTE_TOKEN_SUM-unset}"',
		env,
	)
	assert result.returncode == 0, result.stderr
	assert result.stdout.splitlines() == ["kept", "sum=unset"]


def test_pat_differing_from_gh_token_is_not_routed(tmp_path: Path) -> None:
	env = _env(tmp_path, GH_RETRY_READ_ROUTING_ENABLED="true", GH_PAT="another-pat")
	result = _run(tmp_path, f"if _gh_retry_read_route_ok gh api repos/{REPO}/pulls/1; then echo routed; else echo kept; fi", env)
	assert result.stdout.strip() == "kept", result.stderr
	env = _env(tmp_path, GH_RETRY_READ_ROUTING_ENABLED="true", GH_PAT=PAT)
	result = _run(tmp_path, f"if _gh_retry_read_route_ok gh api repos/{REPO}/pulls/1; then echo routed; else echo kept; fi", env)
	assert result.stdout.strip() == "routed", result.stderr


def test_gh_token_equal_to_job_token_is_not_routed(tmp_path: Path) -> None:
	# GH_PAT secret empty: the workflow falls back to github.token for both.
	env = _env(tmp_path, GH_RETRY_READ_ROUTING_ENABLED="true", GH_TOKEN=JOB_TOKEN)
	result = _run(tmp_path, f"if _gh_retry_read_route_ok gh api repos/{REPO}/pulls/1; then echo routed; else echo kept; fi", env)
	assert result.stdout.strip() == "kept", result.stderr


def test_job_token_rate_limit_with_gh_token_equal_to_job_token_stays_unrouted(tmp_path: Path) -> None:
	env = _env(
		tmp_path,
		GH_RETRY_READ_ROUTING_ENABLED="true",
		GH_TOKEN=JOB_TOKEN,
		GH_RETRY_MAX_ATTEMPTS="1",
		FAKE_JOB_STDERR=RATE_LIMIT,
		FAKE_JOB_RC="1",
		FAKE_JOB_STDOUT="",
	)
	result = _run(tmp_path, f"gh_retry gh api repos/{REPO}/pulls/1 || echo rc=$?", env)
	assert result.stdout.strip() == "rc=1", result.stderr
	# One call, no gh_read fallback: the unrouted path, exactly as today.
	assert _tokens(env) == [JOB_TOKEN]
	assert "GH_READ_FALLBACK" not in result.stderr
	assert "GH_PAT breaker left closed" not in result.stderr


# --- switch off: today's command and token -------------------------------------


@pytest.mark.parametrize("value", [None, "false", "TRUE"])
@pytest.mark.parametrize("cmd", ROUTED[:5] + NOT_ROUTED[:2])
def test_switch_off_keeps_todays_command_and_token(tmp_path: Path, value: str | None, cmd: str) -> None:
	extra = {} if value is None else {"GH_RETRY_READ_ROUTING_ENABLED": value}
	retry_dir = tmp_path / "retry"
	plain_dir = tmp_path / "plain"
	retry_dir.mkdir()
	plain_dir.mkdir()
	retry_env = _env(retry_dir, **extra)
	plain_env = _env(plain_dir, **extra)
	retry = _run(retry_dir, f"gh_retry gh {cmd}", retry_env)
	plain = _run(plain_dir, f"gh {cmd}", plain_env)
	assert retry.returncode == 0, retry.stderr
	assert plain.returncode == 0, plain.stderr
	assert _calls(retry_env) == _calls(plain_env)
	assert _tokens(retry_env) == [PAT]
	assert retry.stdout == "pat-output"
	assert "GH_READ_FALLBACK" not in retry.stderr


# --- switch on ---------------------------------------------------------------


def test_switch_on_same_repo_read_uses_the_job_token(tmp_path: Path) -> None:
	env = _env(tmp_path, GH_RETRY_READ_ROUTING_ENABLED="true")
	result = _run(tmp_path, f"gh_retry gh api repos/{REPO}/actions/runs/1 --jq .status", env)
	assert result.returncode == 0, result.stderr
	assert result.stdout == "job-output"
	assert _tokens(env) == [JOB_TOKEN]
	assert _calls(env) == [f"token={JOB_TOKEN} args=api repos/{REPO}/actions/runs/1 --jq .status"]


def test_switch_on_cross_repo_read_uses_the_pat_once(tmp_path: Path) -> None:
	env = _env(tmp_path, GH_RETRY_READ_ROUTING_ENABLED="true")
	result = _run(tmp_path, "gh_retry gh api repos/other/repo/pulls/1", env)
	assert result.returncode == 0, result.stderr
	assert result.stdout == "pat-output"
	assert _tokens(env) == [PAT]
	assert "GH_READ_FALLBACK" not in result.stderr


@pytest.mark.parametrize("cmd", NOT_ROUTED)
def test_switch_on_writes_and_excluded_reads_stay_on_the_pat(tmp_path: Path, cmd: str) -> None:
	env = _env(tmp_path, GH_RETRY_READ_ROUTING_ENABLED="true")
	result = _run(tmp_path, f"gh_retry gh {cmd}", env)
	assert result.returncode == 0, result.stderr
	assert _tokens(env) == [PAT]
	assert result.stdout == "pat-output"


@pytest.mark.parametrize(
	"body",
	[
		f"(export GH_TOKEN=other; gh_retry gh api --method GET repos/{REPO}/pulls/1)",
		f"GH_TOKEN=other gh_retry gh api repos/{REPO}/pulls/1",
		f"GITHUB_TOKEN=other gh_retry gh api repos/{REPO}/pulls/1",
	],
)
def test_call_that_names_its_own_token_is_untouched(tmp_path: Path, body: str) -> None:
	env = _env(tmp_path, GH_RETRY_READ_ROUTING_ENABLED="true")
	result = _run(tmp_path, body, env)
	assert result.returncode == 0, result.stderr
	assert len(_calls(env)) == 1
	expected = "other" if body.startswith(("(export GH_TOKEN", "GH_TOKEN")) else PAT
	assert _tokens(env) == [expected]
	assert JOB_TOKEN not in _tokens(env)


# --- breaker -----------------------------------------------------------------


def test_job_token_rate_limit_does_not_open_the_pat_breaker(tmp_path: Path) -> None:
	env = _env(
		tmp_path,
		GH_RETRY_READ_ROUTING_ENABLED="true",
		FAKE_JOB_STDERR=RATE_LIMIT,
		FAKE_JOB_RC="1",
	)
	result = _run(tmp_path, f"gh_retry gh api repos/{REPO}/pulls/1", env)
	assert result.returncode == 0, result.stderr
	assert result.stdout == "pat-output"
	assert _tokens(env) == [JOB_TOKEN, PAT]
	assert "GH_READ_FALLBACK reason=rate_limit caller=caller.sh" in result.stderr.splitlines()
	assert not Path(env["GH_RATE_LIMIT_BREAKER_FILE"]).exists()


def test_rate_limit_on_another_token_skips_alert_and_breaker(tmp_path: Path) -> None:
	env = _env(tmp_path, GH_RETRY_READ_ROUTING_ENABLED="true")
	stub = (
		"_gh_read_run() { _GH_READ_RESULT_TOKEN_KIND=github_token; "
		f"echo '{RATE_LIMIT}' >&2; return 1; }}\n"
		"_gh_ratelimit_tg_alert() { echo ALERT_CALLED >&2; }\n"
	)
	result = _run(tmp_path, stub + f"gh_retry gh api repos/{REPO}/pulls/1 || echo rc=$?", env)
	assert result.stdout.strip() == "rc=1", result.stderr
	assert not Path(env["GH_RATE_LIMIT_BREAKER_FILE"]).exists()
	assert "waiting for reset" not in result.stderr
	assert "ALERT_CALLED" not in result.stderr
	assert "::warning::gh_retry: rate limit on the github_token token (attempt 1/2); GH_PAT breaker left closed, retrying in 1s" in result.stderr
	assert "::warning::gh_retry: rate limit on the github_token token (attempt 2/2); GH_PAT breaker left closed" in result.stderr.splitlines()
	assert "retrying in 2s" not in result.stderr
	assert "gh command failed after 2 attempts" in result.stderr
	assert Path(env["FAKE_SLEEP_CALLS"]).read_text(encoding="utf-8").splitlines() == ["1"]


def test_secondary_limit_on_another_token_waits_60s_without_breaker(tmp_path: Path) -> None:
	env = _env(tmp_path, GH_RETRY_READ_ROUTING_ENABLED="true")
	stub = (
		"_gh_read_run() { _GH_READ_RESULT_TOKEN_KIND=github_token; "
		"echo 'gh: You have exceeded a secondary rate limit.' >&2; return 1; }\n"
	)
	result = _run(tmp_path, stub + f"gh_retry gh api repos/{REPO}/pulls/1 || echo rc=$?", env)
	assert result.stdout.strip() == "rc=1", result.stderr
	assert not Path(env["GH_RATE_LIMIT_BREAKER_FILE"]).exists()
	assert "retrying in 60s" in result.stderr
	assert "Secondary rate limit; waiting 60s" not in result.stderr
	assert Path(env["FAKE_SLEEP_CALLS"]).read_text(encoding="utf-8").splitlines() == ["60"]


def test_pat_rate_limit_on_a_routed_call_still_trips_the_core_breaker(tmp_path: Path) -> None:
	env = _env(
		tmp_path,
		GH_RETRY_READ_ROUTING_ENABLED="true",
		GH_RETRY_MAX_ATTEMPTS="1",
		FAKE_JOB_STDERR=RATE_LIMIT,
		FAKE_JOB_RC="1",
		FAKE_PAT_STDERR=RATE_LIMIT,
		FAKE_PAT_RC="1",
		FAKE_PAT_STDOUT="",
	)
	result = _run(tmp_path, f"gh_retry gh api repos/{REPO}/pulls/1 || echo rc=$?", env)
	assert result.stdout.strip() == "rc=1", result.stderr
	assert _tokens(env) == [JOB_TOKEN, PAT]
	assert "GitHub API rate limit hit (attempt 1/1), waiting for reset" in result.stderr
	assert "GH_PAT breaker left closed" not in result.stderr
	breaker = Path(env["GH_RATE_LIMIT_BREAKER_FILE"])
	assert breaker.exists()
	assert any(line.startswith("core ") for line in breaker.read_text(encoding="utf-8").splitlines())


# --- secrets under set -x ------------------------------------------------------


@pytest.mark.parametrize("value", ["true", "false"])
def test_nothing_secret_is_printed_under_xtrace(tmp_path: Path, value: str) -> None:
	env = _env(tmp_path, GH_RETRY_READ_ROUTING_ENABLED=value, GITHUB_TOKEN=PAT, GH_PAT=PAT)
	body = "\n".join(
		[
			f"gh_retry gh api repos/{REPO}/pulls/1",
			"gh_retry gh api repos/other/repo/pulls/1",
			f"gh_retry gh api -X POST repos/{REPO}/issues/1/comments",
			f"GH_TOKEN=other gh_retry gh api repos/{REPO}/pulls/1",
			f"_gh_retry_read_route_ok gh api repos/{REPO}/pulls/1 || true",
		]
	)
	result = _run(tmp_path, body, env, prefix="set -euo pipefail\nset -x\n")
	assert result.returncode == 0, result.stderr
	assert "+ " in result.stderr
	digest = hashlib.sha256(f"{PAT}\n{PAT}".encode()).hexdigest()
	for secret in (PAT, JOB_TOKEN, digest):
		assert secret not in result.stderr
		assert secret not in result.stdout
