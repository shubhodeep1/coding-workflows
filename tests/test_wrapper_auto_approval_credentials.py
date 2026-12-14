"""Signed plan auto-approval names missing credentials (names only, never values).

Runs the real inline Python shipped in the consumer wrapper templates
``workflow-templates/ai-plan.yml`` (job ``sign-automated-approval``, step
"Sign plan approval") and ``workflow-templates/ai-implement.yml`` (job
``verify-automated-approval``, step id ``verify``) with different credential
combinations. The network is stubbed: ``urllib.request.urlopen`` raises a
sentinel so a run that gets past the credential check stops right there.
"""

import textwrap
import urllib.request
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
PLAN_TEMPLATE = REPO_ROOT / "workflow-templates" / "ai-plan.yml"
IMPLEMENT_TEMPLATE = REPO_ROOT / "workflow-templates" / "ai-implement.yml"

SECRET_VALUE = "sentinel-approval-secret-7f3a"
TOKEN_VALUE = "sentinel-token-91bc"
LOGIN_VALUE = "sentinel-approver-bot"


class _NetworkReached(Exception):
	"""Raised by the stubbed urlopen once the snippet tries the network."""


def _snippet(template, job_id, predicate):
	doc = yaml.safe_load(template.read_text(encoding="utf-8"))
	steps = doc["jobs"][job_id]["steps"]
	matching = [step for step in steps if predicate(step)]
	assert len(matching) == 1, f"expected one matching step in {template.name}"
	run_lines = matching[0]["run"].splitlines()
	start = next(i for i, line in enumerate(run_lines) if line.strip() == "python - <<'PY'")
	end = next(i for i in range(start + 1, len(run_lines)) if run_lines[i].strip() == "PY")
	return textwrap.dedent("\n".join(run_lines[start + 1:end])) + "\n"


def _plan_snippet():
	return _snippet(
		PLAN_TEMPLATE,
		"sign-automated-approval",
		lambda step: step.get("name") == "Sign plan approval",
	)


def _implement_snippet():
	return _snippet(
		IMPLEMENT_TEMPLATE,
		"verify-automated-approval",
		lambda step: step.get("id") == "verify",
	)


def _run(source, monkeypatch, tmp_path, capsys, *, token, secret, approver, extra_env=None):
	def _blocked_urlopen(*_args, **_kwargs):
		raise _NetworkReached()

	monkeypatch.setattr(urllib.request, "urlopen", _blocked_urlopen)
	output_file = tmp_path / "github_output"
	output_file.write_text("", encoding="utf-8")
	env = {
		"GH_TOKEN": token,
		"APPROVAL_SECRET": secret,
		"APPROVER_LOGIN": approver,
		"REPOSITORY": "example-owner/example-repo",
		"ISSUE_NUMBER": "42",
		"GITHUB_OUTPUT": str(output_file),
	}
	env.update(extra_env or {})
	for key, value in env.items():
		if value is None:
			monkeypatch.delenv(key, raising=False)
		else:
			monkeypatch.setenv(key, value)

	outcome = "completed"
	try:
		exec(compile(source, "<wrapper-snippet>", "exec"), {"__name__": "__main__"})
	except SystemExit as exc:
		assert exc.code in (0, None)
		outcome = "exit0"
	except _NetworkReached:
		outcome = "network"
	captured = capsys.readouterr()
	text = captured.out + captured.err
	assert SECRET_VALUE not in text
	assert TOKEN_VALUE not in text
	return outcome, captured.out, output_file.read_text(encoding="utf-8")


PLAN_EXTRA_ENV = {
	"DEFAULT_BRANCH": "main",
	"PLAN_RUN_ID": "123",
	"TRIGGER_COMMENT_ID": "456",
}
IMPLEMENT_EXTRA_ENV = {
	"APPROVAL_BODY": "",
	"APPROVAL_COMMENT_ID": "789",
}


def test_plan_all_credentials_set_proceeds_past_check(monkeypatch, tmp_path, capsys):
	outcome, out, _ = _run(
		_plan_snippet(), monkeypatch, tmp_path, capsys,
		token=TOKEN_VALUE, secret=SECRET_VALUE, approver=LOGIN_VALUE,
		extra_env=PLAN_EXTRA_ENV,
	)
	assert outcome == "network"
	assert "credentials_unset" not in out
	assert "missing=" not in out


def test_plan_secret_missing_with_login_set_warns(monkeypatch, tmp_path, capsys):
	outcome, out, _ = _run(
		_plan_snippet(), monkeypatch, tmp_path, capsys,
		token=TOKEN_VALUE, secret="", approver=LOGIN_VALUE,
		extra_env=PLAN_EXTRA_ENV,
	)
	assert outcome == "exit0"
	assert out.strip() == (
		"::warning::PLAN_AUTO_APPROVAL outcome=skip reason=credentials_unset "
		"missing=AI_PIPELINE_APPROVAL_SECRET"
	)


@pytest.mark.parametrize("unset_mode", ["empty", "absent"])
def test_plan_not_configured_prints_plain_line(monkeypatch, tmp_path, capsys, unset_mode):
	unset_value = "" if unset_mode == "empty" else None
	outcome, out, _ = _run(
		_plan_snippet(), monkeypatch, tmp_path, capsys,
		token=TOKEN_VALUE, secret=unset_value, approver=unset_value,
		extra_env=PLAN_EXTRA_ENV,
	)
	assert outcome == "exit0"
	assert "::warning::" not in out
	assert out.strip() == (
		"PLAN_AUTO_APPROVAL outcome=skip reason=credentials_unset "
		"missing=AI_PIPELINE_APPROVAL_SECRET,AI_PIPELINE_APPROVER_LOGIN"
	)


def test_plan_login_missing_with_secret_set_warns(monkeypatch, tmp_path, capsys):
	outcome, out, _ = _run(
		_plan_snippet(), monkeypatch, tmp_path, capsys,
		token=TOKEN_VALUE, secret=SECRET_VALUE, approver="",
		extra_env=PLAN_EXTRA_ENV,
	)
	assert outcome == "exit0"
	assert out.strip() == (
		"::warning::PLAN_AUTO_APPROVAL outcome=skip reason=credentials_unset "
		"missing=AI_PIPELINE_APPROVER_LOGIN"
	)


def test_plan_token_missing_warns_with_source_secret_name(monkeypatch, tmp_path, capsys):
	outcome, out, _ = _run(
		_plan_snippet(), monkeypatch, tmp_path, capsys,
		token="", secret=SECRET_VALUE, approver=LOGIN_VALUE,
		extra_env=PLAN_EXTRA_ENV,
	)
	assert outcome == "exit0"
	assert out.strip() == (
		"::warning::PLAN_AUTO_APPROVAL outcome=skip reason=credentials_unset missing=GH_PAT"
	)


def test_implement_all_credentials_set_proceeds_past_check(monkeypatch, tmp_path, capsys):
	outcome, out, output = _run(
		_implement_snippet(), monkeypatch, tmp_path, capsys,
		token=TOKEN_VALUE, secret=SECRET_VALUE, approver=LOGIN_VALUE,
		extra_env=IMPLEMENT_EXTRA_ENV,
	)
	assert outcome == "exit0"
	assert "approval envelope is missing or ambiguous" in out
	assert "credentials_unset" not in out
	assert "missing=" not in out
	assert "approved=true" not in output


def test_implement_secret_missing_names_it_in_reject_reason(monkeypatch, tmp_path, capsys):
	outcome, out, output = _run(
		_implement_snippet(), monkeypatch, tmp_path, capsys,
		token=TOKEN_VALUE, secret="", approver=LOGIN_VALUE,
		extra_env=IMPLEMENT_EXTRA_ENV,
	)
	assert outcome == "exit0"
	assert out.strip() == (
		"::warning::Signed auto-approval rejected: required credentials are unset "
		"missing=AI_PIPELINE_APPROVAL_SECRET"
	)
	assert output.splitlines() == ["approved=false"]


def test_implement_token_missing_names_github_token(monkeypatch, tmp_path, capsys):
	outcome, out, output = _run(
		_implement_snippet(), monkeypatch, tmp_path, capsys,
		token="", secret=SECRET_VALUE, approver=LOGIN_VALUE,
		extra_env=IMPLEMENT_EXTRA_ENV,
	)
	assert outcome == "exit0"
	assert "missing=github.token" in out
	assert out.startswith("::warning::Signed auto-approval rejected:")
	assert output.splitlines() == ["approved=false"]
