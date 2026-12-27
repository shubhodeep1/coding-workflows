"""Consumer wrapper tests before the wrapper sync turns on auto-merge (#12089).

`scripts/sync_consumer_wrapper_tests.sh` runs the consumer's own tests that
name a wrapper the sync changed, in an isolated container, and the
update-wrappers / verify jobs of `.github/workflows/update_workflows.yml`
hold auto-merge when a test newly fails. Docker, gh and curl are stubs here.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "sync_consumer_wrapper_tests.sh"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "update_workflows.yml"
SECRET_ENV = {
	"GH_TOKEN": "ghp_secret_gh_token_value",
	"GITHUB_TOKEN": "ghs_secret_github_token_value",
	"GH_PAT": "ghp_secret_pat_value",
	"TG_BOT_SECRET": "123:secret_bot_value",
	"OPENROUTER_API_KEY": "sk-or-secret-value",
}
FAILING_JUNIT = """<?xml version="1.0" encoding="utf-8"?>
<testsuites><testsuite name="pytest" errors="0" failures="1" tests="2">
<testcase classname="tests.test_wrappers" name="test_ok"/>
<testcase classname="tests.test_wrappers" name="test_no_secret"><failure message="boom">x</failure></testcase>
</testsuite></testsuites>
"""
STUB_DOCKER = """#!/usr/bin/env python3
import json, os, shutil, sys
CFG = {cfg!r}
args = sys.argv[1:]
with open(os.path.join(CFG, "calls.jsonl"), "a", encoding="utf-8") as fh:
	fh.write(json.dumps({{"argv": args, "env": dict(os.environ)}}) + "\\n")
def scenario(name, default):
	path = os.path.join(CFG, name)
	return open(path, encoding="utf-8").read().strip() if os.path.exists(path) else default
if args and args[0] == "build":
	sys.stdin.read()
	sys.exit(int(scenario("build_rc", "0")))
if args and args[0] == "run":
	mounts = {{}}
	for index, arg in enumerate(args):
		if arg == "--mount":
			spec = dict(part.split("=", 1) for part in args[index + 1].split(",") if "=" in part)
			mounts[spec["dst"]] = spec["src"]
	side = os.path.basename(mounts["/src"])
	junit = os.path.join(CFG, "junit_" + side + ".xml")
	if os.path.exists(junit):
		shutil.copy(junit, os.path.join(mounts["/out"], "junit.xml"))
	sys.exit(int(scenario("rc_" + side, "0")))
sys.exit(0)
"""
STUB_GH = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "${FAKE_GH_LOG}"
if [ "$1 $2" = "api user" ]; then printf '%s\\n' "${FAKE_LOGIN}"; exit 0; fi
if [ "$1 $2" = "api --paginate" ]; then
	jq -r "$5" "${FAKE_COMMENTS_JSON}"
	exit $?
fi
if [ "$1 $2 $3" = "api -X POST" ]; then
	for arg in "$@"; do
		case "${arg}" in body=*) printf '%s' "${arg#body=}" > "${FAKE_BODY_FILE}" ;; esac
	done
	echo '{}'
	exit 0
fi
exit 1
"""
STUB_CURL = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "${FAKE_CURL_LOG}"
echo '{"ok":true,"result":{"message_id":42}}'
"""


def _write_exe(path: Path, text: str) -> None:
	path.write_text(text, encoding="utf-8")
	path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _clean_env() -> dict[str, str]:
	return {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "GITHUB_", "SYNC_WRAPPER_TESTS_", "FAKE_", "TG_", "ALERT_"))}


class Repo:
	def __init__(self, tmp: Path, names_wrapper: bool = True, change_wrapper: bool = True):
		self.tmp = tmp
		self.repo = tmp / "consumer"
		self.cfg = tmp / "docker-cfg"
		self.bin = tmp / "bin"
		self.runner_temp = tmp / "runner_temp"
		for path in (self.repo, self.cfg, self.bin, self.runner_temp):
			path.mkdir()
		self.git("init", "-q", "-b", "main")
		(self.repo / ".github" / "workflows").mkdir(parents=True)
		(self.repo / "tests").mkdir()
		(self.repo / ".github" / "workflows" / "ai-x.yml").write_text("name: old\n", encoding="utf-8")
		named = "ai-x.yml" if names_wrapper else "something-else.yml"
		(self.repo / "tests" / "test_wrappers.py").write_text(f'WRAPPER = "{named}"\n\ndef test_ok():\n\tpass\n', encoding="utf-8")
		(self.repo / "tests" / "test_other.py").write_text("def test_other():\n\tpass\n", encoding="utf-8")
		self.git("add", "-A")
		self.git("commit", "-q", "-m", "base")
		self.base = self.git("rev-parse", "HEAD")
		if change_wrapper:
			(self.repo / ".github" / "workflows" / "ai-x.yml").write_text("name: new\n", encoding="utf-8")
		else:
			(self.repo / "README.md").write_text("readme\n", encoding="utf-8")
		self.git("add", "-A")
		self.git("commit", "-q", "-m", "sync")
		self.head = self.git("rev-parse", "HEAD")
		_write_exe(self.bin / "docker", STUB_DOCKER.format(cfg=str(self.cfg)))
		_write_exe(self.bin / "gh", STUB_GH)
		_write_exe(self.bin / "curl", STUB_CURL)
		self.result = self.runner_temp / "result.txt"
		self.gh_log = tmp / "gh.log"
		self.curl_log = tmp / "curl.log"
		self.body_file = tmp / "body.md"
		self.comments = tmp / "comments.json"
		self.comments.write_text("[]", encoding="utf-8")

	def git(self, *args: str) -> str:
		return subprocess.run(
			["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false", *args],
			cwd=self.repo,
			check=True,
			capture_output=True,
			text=True,
			env={**_clean_env(), "HOME": str(self.tmp), "GIT_CONFIG_NOSYSTEM": "1"},
		).stdout.strip()

	def scenario(self, name: str, value: str) -> None:
		(self.cfg / name).write_text(value, encoding="utf-8")

	def env(self, **extra: str) -> dict[str, str]:
		return {
			**_clean_env(),
			**SECRET_ENV,
			"HOME": str(self.tmp),
			"GIT_CONFIG_NOSYSTEM": "1",
			"PYTHONDONTWRITEBYTECODE": "1",
			"PATH": f"{self.bin}{os.pathsep}{os.environ.get('PATH', '')}",
			"RUNNER_TEMP": str(self.runner_temp),
			**extra,
		}

	def run(self, **extra: str) -> subprocess.CompletedProcess:
		return subprocess.run(
			["bash", str(SCRIPT), "run", "--base", self.base, "--head", self.head, "--result-file", str(self.result)],
			cwd=self.repo,
			env=self.env(**extra),
			capture_output=True,
			text=True,
			timeout=120,
		)

	def notify(self, login: str = "sync-bot", **extra: str) -> subprocess.CompletedProcess:
		env = self.env(
			GITHUB_REPOSITORY="owner/consumer",
			TG_ADMIN_CHAT_ID="999",
			ALERT_MSG_LEVEL="WARNING",
			ALERT_RELAY_URL="off",
			ALERT_INBOX_CAPTURE_OPT_OUT="true",
			FAKE_LOGIN=login,
			FAKE_GH_LOG=str(self.gh_log),
			FAKE_CURL_LOG=str(self.curl_log),
			FAKE_BODY_FILE=str(self.body_file),
			FAKE_COMMENTS_JSON=str(self.comments),
			**extra,
		)
		return subprocess.run(
			["bash", str(SCRIPT), "notify", "--pr", "17", "--head", self.head, "--failed", "tests.test_wrappers::test_no_secret"],
			cwd=self.tmp,
			env=env,
			capture_output=True,
			text=True,
			timeout=120,
		)

	def outputs(self) -> dict[str, str]:
		return dict(line.partition("=")[::2] for line in self.result.read_text(encoding="utf-8").splitlines())

	def docker_calls(self) -> list[dict]:
		log = self.cfg / "calls.jsonl"
		if not log.exists():
			return []
		return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]

	def lines(self, path: Path) -> list[str]:
		return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def _log_line(proc: subprocess.CompletedProcess, op: str = "run") -> str:
	lines = [line for line in proc.stdout.splitlines() if line.startswith(f"SYNC_CONSUMER_WRAPPER_TESTS op={op} ")]
	assert len(lines) == 1, proc.stdout + proc.stderr
	return lines[0]


needs_jq = pytest.mark.skipif(shutil.which("jq") is None, reason="jq is required by the gh stub and tg_helpers.sh")


# ── run: outcomes ────────────────────────────────────────────────────────


def test_new_failure_is_reported_with_the_failing_id(tmp_path: Path) -> None:
	repo = Repo(tmp_path)
	repo.scenario("junit_head.xml", FAILING_JUNIT)
	repo.scenario("rc_head", "1")
	repo.scenario("rc_base", "0")
	proc = repo.run()
	assert proc.returncode == 0
	assert repo.outputs() == {
		"wrapper_tests_outcome": "new_failure",
		"wrapper_tests_failed": "tests.test_wrappers::test_no_secret",
	}
	line = _log_line(proc)
	assert "outcome=new_failure reason=new_failures wrappers=1 files=1 " in line
	assert "head_failed=1 base_failed=0 new_failed=1" in line
	runs = [call for call in repo.docker_calls() if call["argv"][0] == "run"]
	assert [call["argv"][-1] for call in runs] == ["tests/test_wrappers.py", "tests/test_wrappers.py"]
	# Work directory, image and containers are cleaned up.
	assert not list(repo.runner_temp.glob("sync-wrapper-tests-*"))
	assert any(call["argv"][:3] == ["image", "rm", "-f"] for call in repo.docker_calls())


def test_failure_already_on_base_does_not_hold_the_sync(tmp_path: Path) -> None:
	repo = Repo(tmp_path)
	for side in ("head", "base"):
		repo.scenario(f"junit_{side}.xml", FAILING_JUNIT)
		repo.scenario(f"rc_{side}", "1")
	proc = repo.run()
	assert proc.returncode == 0
	assert repo.outputs() == {"wrapper_tests_outcome": "pass", "wrapper_tests_failed": ""}
	assert "outcome=pass reason=preexisting_failures" in _log_line(proc)


def test_passing_head_skips_the_base_run(tmp_path: Path) -> None:
	repo = Repo(tmp_path)
	proc = repo.run()
	assert repo.outputs()["wrapper_tests_outcome"] == "pass"
	assert "reason=ok" in _log_line(proc)
	assert len([call for call in repo.docker_calls() if call["argv"][0] == "run"]) == 1


@pytest.mark.parametrize(
	("names_wrapper", "change_wrapper", "reason"),
	[(False, True, "no_matching_tests"), (True, False, "no_wrapper_changes")],
)
def test_nothing_to_run_starts_no_container(tmp_path: Path, names_wrapper: bool, change_wrapper: bool, reason: str) -> None:
	repo = Repo(tmp_path, names_wrapper=names_wrapper, change_wrapper=change_wrapper)
	proc = repo.run()
	assert proc.returncode == 0
	assert repo.outputs() == {"wrapper_tests_outcome": "skipped", "wrapper_tests_failed": ""}
	assert f"outcome=skipped reason={reason} " in _log_line(proc)
	assert repo.docker_calls() == []


def test_docker_missing_is_skipped(tmp_path: Path) -> None:
	repo = Repo(tmp_path)
	proc = repo.run(SYNC_WRAPPER_TESTS_DOCKER="docker-absent-for-test")
	assert proc.returncode == 0
	assert repo.outputs()["wrapper_tests_outcome"] == "skipped"
	assert "reason=docker_unavailable" in _log_line(proc)
	assert repo.docker_calls() == []


def test_image_build_failure_is_skipped(tmp_path: Path) -> None:
	repo = Repo(tmp_path)
	repo.scenario("build_rc", "1")
	proc = repo.run()
	assert proc.returncode == 0
	assert repo.outputs()["wrapper_tests_outcome"] == "skipped"
	assert "reason=image_unavailable" in _log_line(proc)
	assert not [call for call in repo.docker_calls() if call["argv"][0] == "run"]


def test_failed_run_without_junit_is_skipped(tmp_path: Path) -> None:
	repo = Repo(tmp_path)
	repo.scenario("rc_head", "1")
	proc = repo.run()
	assert proc.returncode == 0
	assert repo.outputs()["wrapper_tests_outcome"] == "skipped"
	assert "reason=head_run_unusable" in _log_line(proc)


MISSING_DEPENDENCY_JUNIT = """<?xml version="1.0" encoding="utf-8"?>
<testsuites><testsuite name="pytest" errors="1" failures="0" tests="1">
<testcase classname="" name="tests.test_wrappers"><error message="collection failure">ModuleNotFoundError: No module named 'requests'</error></testcase>
</testsuite></testsuites>
"""


def test_missing_dependency_is_skipped_not_a_new_failure(tmp_path: Path) -> None:
	# The tests could not start (an import the image lacks): log the reason
	# and let the sync continue (#12089 "missing dependency").
	repo = Repo(tmp_path)
	repo.scenario("junit_head.xml", MISSING_DEPENDENCY_JUNIT)
	repo.scenario("rc_head", "2")
	proc = repo.run()
	assert proc.returncode == 0
	assert repo.outputs() == {"wrapper_tests_outcome": "skipped", "wrapper_tests_failed": ""}
	assert "outcome=skipped reason=missing_dependency " in _log_line(proc)
	assert len([call for call in repo.docker_calls() if call["argv"][0] == "run"]) == 1


MIXED_HEAD_JUNIT = """<?xml version="1.0" encoding="utf-8"?>
<testsuites><testsuite name="pytest" errors="1" failures="1" tests="2">
<testcase classname="" name="tests.test_needs_requests"><error message="collection failure">ModuleNotFoundError: No module named 'requests'</error></testcase>
<testcase classname="tests.test_wrappers" name="test_no_secret"><failure message="boom">x</failure></testcase>
</testsuite></testsuites>
"""


def test_import_error_in_one_file_does_not_hide_a_new_failure(tmp_path: Path) -> None:
	# One selected file cannot import; another one really breaks (#12089 review).
	repo = Repo(tmp_path)
	repo.scenario("junit_head.xml", MIXED_HEAD_JUNIT)
	repo.scenario("rc_head", "1")
	repo.scenario("rc_base", "0")
	proc = repo.run()
	assert repo.outputs() == {
		"wrapper_tests_outcome": "new_failure",
		"wrapper_tests_failed": "tests.test_wrappers::test_no_secret",
	}
	assert "head_failed=1 base_failed=0 new_failed=1" in _log_line(proc)
	runs = [call["argv"] for call in repo.docker_calls() if call["argv"][0] == "run"]
	assert all("--continue-on-collection-errors" in argv for argv in runs)


CLASS_FAILING_JUNIT = FAILING_JUNIT.replace('classname="tests.test_wrappers"', 'classname="tests.test_wrappers.TestX"')
SETUP_IMPORT_ERROR_JUNIT = """<?xml version="1.0" encoding="utf-8"?>
<testsuites><testsuite name="pytest" errors="1" failures="0" tests="1">
<testcase classname="tests.test_wrappers" name="test_fixture"><error message="failed on setup with &quot;ImportError: boom&quot;">ImportError: boom</error></testcase>
</testsuite></testsuites>
"""


@pytest.mark.parametrize("head_junit", [FAILING_JUNIT, CLASS_FAILING_JUNIT], ids=["module", "class"])
def test_file_that_cannot_import_on_base_does_not_count_as_new(tmp_path: Path, head_junit: str) -> None:
	repo = Repo(tmp_path)
	repo.scenario("junit_head.xml", head_junit)
	repo.scenario("rc_head", "1")
	repo.scenario("junit_base.xml", MISSING_DEPENDENCY_JUNIT)
	repo.scenario("rc_base", "1")
	proc = repo.run()
	assert repo.outputs() == {"wrapper_tests_outcome": "pass", "wrapper_tests_failed": ""}
	assert "outcome=pass reason=preexisting_failures" in _log_line(proc)


def test_setup_import_error_is_a_real_failure(tmp_path: Path) -> None:
	# Only a collection error means "could not start"; a setup ImportError counts.
	repo = Repo(tmp_path)
	repo.scenario("junit_head.xml", SETUP_IMPORT_ERROR_JUNIT)
	repo.scenario("rc_head", "1")
	repo.scenario("rc_base", "0")
	repo.run()
	assert repo.outputs() == {"wrapper_tests_outcome": "new_failure", "wrapper_tests_failed": "tests.test_wrappers::test_fixture"}


def test_parser_refuses_a_symlinked_junit(tmp_path: Path) -> None:
	# Test code in the container could plant /out/junit.xml as a symlink to
	# a host file; the host-side parser must not follow it.
	outside = tmp_path / "outside.xml"
	outside.write_text(FAILING_JUNIT, encoding="utf-8")
	link = tmp_path / "junit.xml"
	link.symlink_to(outside)
	proc = subprocess.run(["python3", "-I", "-B", "-c", _parser_source(), str(link)], capture_output=True, text=True)
	assert proc.returncode == 3
	assert proc.stdout == ""
	direct = subprocess.run(["python3", "-I", "-B", "-c", _parser_source(), str(outside)], capture_output=True, text=True)
	assert direct.returncode == 0
	assert direct.stdout == "tests.test_wrappers::test_no_secret\n"


def _parser_source() -> str:
	text = SCRIPT.read_text(encoding="utf-8")
	start = text.index("SWT_JUNIT_PY=\"$(cat <<'PY'\n") + len("SWT_JUNIT_PY=\"$(cat <<'PY'\n")
	return text[start : text.index("\nPY\n)\"", start)]


def test_parser_refuses_entity_declarations(tmp_path: Path) -> None:
	junit = tmp_path / "junit.xml"
	junit.write_text('<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><testsuite/>', encoding="utf-8")
	proc = subprocess.run(["python3", "-I", "-B", "-c", _parser_source(), str(junit)], capture_output=True, text=True)
	assert proc.returncode == 3


def test_invalid_result_path_writes_nothing(tmp_path: Path) -> None:
	repo = Repo(tmp_path)
	outside = tmp_path / "elsewhere.txt"
	proc = subprocess.run(
		["bash", str(SCRIPT), "run", "--base", repo.base, "--head", repo.head, "--result-file", str(outside)],
		cwd=repo.repo,
		env=repo.env(),
		capture_output=True,
		text=True,
		timeout=60,
	)
	assert proc.returncode == 0
	assert not outside.exists()
	assert "reason=invalid_input" in _log_line(proc)


# ── run: isolation ───────────────────────────────────────────────────────


def test_no_token_or_secret_reaches_docker(tmp_path: Path) -> None:
	repo = Repo(tmp_path)
	repo.scenario("junit_head.xml", FAILING_JUNIT)
	repo.scenario("rc_head", "1")
	repo.run()
	calls = repo.docker_calls()
	assert calls
	for call in calls:
		blob = json.dumps(call)
		for name, value in SECRET_ENV.items():
			assert value not in blob, name
		# env -i: only PATH, HOME and DOCKER_CONFIG (+ Python's own locale coercion).
		assert set(call["env"]) <= {"PATH", "HOME", "DOCKER_CONFIG", "LC_CTYPE"}, call["env"].keys()
		assert call["env"]["DOCKER_CONFIG"] == "/nonexistent"
	runs = [call["argv"] for call in calls if call["argv"][0] == "run"]
	assert len(runs) == 2
	for argv in runs:
		envs = [argv[index + 1] for index, arg in enumerate(argv) if arg in ("-e", "--env")]
		assert envs == ["HOME=/tmp/home", "TMPDIR=/tmp", "PYTHONDONTWRITEBYTECODE=1"]
		assert not any(arg.startswith(("--env-file", "-v", "--volume")) for arg in argv)
		joined = " ".join(argv)
		for flag in ("--network none", "--read-only", "--cap-drop ALL", "--security-opt no-new-privileges", "--pull=never"):
			assert flag in joined, flag
		mounts = [argv[index + 1] for index, arg in enumerate(argv) if arg == "--mount"]
		assert len(mounts) == 2
		for mount in mounts:
			src = dict(part.split("=", 1) for part in mount.split(",") if "=" in part)["src"]
			assert Path(src).resolve() != repo.repo.resolve()
			assert ".git" not in Path(src).parts
			assert str(repo.repo) not in src
		assert any(mount.endswith("dst=/src,readonly") for mount in mounts)


# ── notify ───────────────────────────────────────────────────────────────


@needs_jq
def test_notify_comments_and_alerts_once_per_head(tmp_path: Path) -> None:
	repo = Repo(tmp_path)
	proc = repo.notify()
	line = _log_line(proc, "notify")
	assert "outcome=reported" in line and "comment=posted" in line and "alert=sent" in line, proc.stdout + proc.stderr
	posts = [call for call in repo.lines(repo.gh_log) if call.startswith("api -X POST")]
	assert len(posts) == 1
	assert "repos/owner/consumer/issues/17/comments" in posts[0]
	body = repo.body_file.read_text(encoding="utf-8")
	assert "tests.test_wrappers::test_no_secret" in body
	assert f"<!-- ai-sync-wrapper-tests:v1 head={repo.head} -->" in body
	for keyword in ("fixes #", "closes #", "resolves #"):
		assert keyword not in body.lower()
	sends = [call for call in repo.lines(repo.curl_log) if "sendMessage" in call]
	assert len(sends) == 1
	assert "WARNING" in sends[0]

	# Second run on the same head: the marker by the same login suppresses both.
	repo.comments.write_text(json.dumps([{"body": body, "user": {"login": "sync-bot"}}]), encoding="utf-8")
	proc = repo.notify()
	assert "outcome=already_reported" in _log_line(proc, "notify")
	assert len([call for call in repo.lines(repo.gh_log) if call.startswith("api -X POST")]) == 1
	assert len([call for call in repo.lines(repo.curl_log) if "sendMessage" in call]) == 1


@needs_jq
def test_marker_from_another_login_does_not_suppress(tmp_path: Path) -> None:
	repo = Repo(tmp_path)
	marker = f"<!-- ai-sync-wrapper-tests:v1 head={repo.head} -->"
	repo.comments.write_text(json.dumps([{"body": marker, "user": {"login": "someone-else"}}]), encoding="utf-8")
	proc = repo.notify()
	assert "outcome=reported" in _log_line(proc, "notify")
	assert len([call for call in repo.lines(repo.curl_log) if "sendMessage" in call]) == 1


def test_notify_rejects_invalid_input(tmp_path: Path) -> None:
	repo = Repo(tmp_path)
	proc = subprocess.run(
		["bash", str(SCRIPT), "notify", "--pr", "17; rm -rf /", "--head", repo.head, "--failed", "x"],
		cwd=tmp_path,
		env=repo.env(GITHUB_REPOSITORY="owner/consumer", FAKE_GH_LOG=str(repo.gh_log)),
		capture_output=True,
		text=True,
		timeout=60,
	)
	assert proc.returncode == 0
	assert "outcome=invalid_input" in _log_line(proc, "notify")
	assert repo.lines(repo.gh_log) == []


# ── workflow wiring ──────────────────────────────────────────────────────


def _workflow() -> dict:
	return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _steps(job: str) -> list[dict]:
	return _workflow()["jobs"][job]["steps"]


def _step(job: str, step_id: str) -> dict:
	return next(step for step in _steps(job) if step.get("id") == step_id)


def test_commit_step_runs_the_script_between_commit_and_delivery() -> None:
	run = _step("update-wrappers", "commit_push")["run"]
	commit = run.index("git commit -m")
	direct_gate = run.index('if [ "${PR_DELIVERY}" != "true" ] && [ "${UPDATE_VIA_PR:-true}" != "true" ]; then')
	direct_push = run.index("git push\n", direct_gate)
	skip_line = run.index('echo "SYNC_CONSUMER_WRAPPER_TESTS op=run outcome=skipped reason=direct_push"')
	call = run.index('bash "${WRAPPER_TESTS_SCRIPT}" run --base "${BASE_SHA}"')
	sync_branch = run.index('SYNC_BRANCH="ai-sync/stable"')
	pr_delivery = run.index("# ── Pull-request delivery (UPDATER_PR_DELIVERY_ENABLED=true)")
	assert commit < direct_gate < direct_push < skip_line < call < sync_branch < pr_delivery
	assert "timeout --signal=TERM --kill-after=10s 500s bash" in run
	assert 'echo "wrapper_tests_outcome=${WRAPPER_TESTS_OUTCOME}" >> "${PR_OUT}"' in run
	assert "pass|new_failure|skipped) ;;" in run
	assert "reason=script_absent" in run


def test_ai_sync_merge_is_gated_on_new_failure() -> None:
	run = _step("update-wrappers", "commit_push")["run"]
	section = run[run.index('SYNC_BRANCH="ai-sync/stable"') : run.index("# ── Pull-request delivery (UPDATER_PR_DELIVERY_ENABLED=true)")]
	gate = section.index('if [ "${WRAPPER_TESTS_OUTCOME}" = "new_failure" ]; then')
	held = section.index('SYNC_PR_STATE="held_wrapper_tests"')
	withdraw = section.index("--disable-auto", held)
	first_arm = section.index('gh pr merge "${SYNC_PR_NUMBER}" --repo "${REPO}" --auto')
	assert gate < held < withdraw < first_arm
	assert 'echo "sync_pr_number=${SYNC_PR_NUMBER}" >> "$GITHUB_OUTPUT"' in section
	assert 'echo "sync_head_sha=${MERGE_HEAD_SHA}" >> "$GITHUB_OUTPUT"' in section


def test_report_step_contract() -> None:
	step = _step("update-wrappers", "wrapper_tests_notify")
	assert step["if"] == (
		"${{ steps.commit_push.outputs.wrapper_tests_outcome == 'new_failure' && "
		"(steps.commit_push.outputs.pr_number || steps.commit_push.outputs.sync_pr_number) != '' }}"
	)
	assert step["continue-on-error"] is True
	assert step["timeout-minutes"] == 3
	env = step["env"]
	assert env["ALERT_MSG_LEVEL"].endswith("|| 'WARNING' }}")
	assert env["GH_TOKEN"] == "${{ secrets.GH_PAT }}"
	assert env["WRAPPER_TESTS_PR"] == "${{ steps.commit_push.outputs.pr_number || steps.commit_push.outputs.sync_pr_number }}"
	assert env["WRAPPER_TESTS_HEAD"] == "${{ steps.commit_push.outputs.pushed_sha || steps.commit_push.outputs.sync_head_sha }}"
	assert "${{" not in step["run"]
	assert 'bash "${WRAPPER_TESTS_SCRIPT}" notify' in step["run"]
	ids = [s.get("id") for s in _steps("update-wrappers")]
	assert ids.index("commit_push") < ids.index("wrapper_tests_notify")


def test_ai_sync_hold_withdraws_auto_merge_on_a_reused_pr() -> None:
	run = _step("update-wrappers", "commit_push")["run"]
	held = run.index('SYNC_PR_STATE="held_wrapper_tests"')
	reused = run.index('if [ "${SYNC_PR_REUSED}" = "true" ]; then', held)
	withdraw = run.index('gh pr merge "${SYNC_PR_NUMBER}" --repo "${REPO}" --disable-auto', reused)
	arm = run.index('gh pr merge "${SYNC_PR_NUMBER}" --repo "${REPO}" --auto', held)
	assert held < reused < withdraw < run.index("auto_merge=withdraw_failed", withdraw) < arm


def test_helper_runs_only_when_the_release_manifest_attests_it() -> None:
	release = _step("update-wrappers", "verify_release_manifest")["run"]
	assert 'WRAPPER_TESTS_HELPER_REL="scripts/sync_consumer_wrapper_tests.sh"' in release
	paths = release[release.index('PATHS_FILE="${WORK}/paths.txt"') : release.index('> "${PATHS_FILE}"')]
	assert 'printf \'%s\\n\' "${WRAPPER_TESTS_HELPER_REL}"' in paths
	assert 'echo "wrapper_tests_helper_attested=${wrapper_tests_helper_attested}" >> "${VERIFY_OUT}"' in release
	attested = "${{ steps.verify_release_manifest.outputs.wrapper_tests_helper_attested }}"
	commit = _step("update-wrappers", "commit_push")
	assert commit["env"]["WRAPPER_TESTS_HELPER_ATTESTED"] == attested
	run = commit["run"]
	gate = run.index('if [ "${VERIFIED:-}" != "true" ] || [ "${WRAPPER_TESTS_HELPER_ATTESTED:-}" != "true" ]; then')
	assert gate < run.index("reason=manifest_unverified") < run.index('bash "${WRAPPER_TESTS_SCRIPT}" run')
	notify = _step("update-wrappers", "wrapper_tests_notify")
	assert notify["env"]["WRAPPER_TESTS_HELPER_ATTESTED"] == attested
	assert notify["env"]["RELEASE_MANIFEST_VERIFIED"] == "${{ steps.verify_release_manifest.outputs.verified }}"
	nrun = notify["run"]
	assert nrun.index("reason=manifest_unverified") < nrun.index('bash "${WRAPPER_TESTS_SCRIPT}" notify')


def test_job_output_reaches_verify_and_holds_auto_merge() -> None:
	jobs = _workflow()["jobs"]
	assert jobs["update-wrappers"]["outputs"]["wrapper_tests_outcome"] == "${{ steps.commit_push.outputs.wrapper_tests_outcome }}"
	assert jobs["update-wrappers"]["timeout-minutes"] <= 360
	publish = _step("verify", "verify_publish")
	assert publish["env"]["WRAPPER_TESTS_OUTCOME"] == "${{ needs.update-wrappers.outputs.wrapper_tests_outcome }}"
	run = publish["run"]
	assert "${{" not in run
	success = run.index("-f state=success")
	verified = run.index('if [ "${VERIFIED:-}" = "true" ]; then')
	hold = run.index('if [ "${WRAPPER_TESTS_OUTCOME:-}" = "new_failure" ]; then')
	held = run.index('AUTO_MERGE="held_wrapper_tests"')
	merge = run.index('gh pr merge "${PR_NUMBER}"')
	assert success < verified < hold < held < merge


def test_workflow_stays_under_size_guard() -> None:
	assert WORKFLOW.stat().st_size < 480_000
