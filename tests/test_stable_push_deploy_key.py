"""Deploy-key push path for refs/heads/stable (issue #11415).

The nightly promotion (`promote-main-to-stable.yml`, step `ff`) and the release
changelog commit (`mark-stable.yml` / `test-and-mark-stable.yml`, step
"Assemble changelog fragments") push `stable` over SSH with the optional
STABLE_PUSH_DEPLOY_KEY secret, so a `stable` ruleset can let only that key
bypass it. Unset, they keep today's GH_PAT push to `origin`. These tests run
the shipped step bodies against a fake `git`.
"""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
PROMOTE = WORKFLOWS / "promote-main-to-stable.yml"
MARK_STABLE = WORKFLOWS / "mark-stable.yml"
TEST_AND_MARK = WORKFLOWS / "test-and-mark-stable.yml"
RELEASE_WORKFLOWS = ((MARK_STABLE, "mark_stable"), (TEST_AND_MARK, "test_and_mark_stable"))

BEFORE = "1" * 40
TARGET = "2" * 40
TESTED = "4" * 40
KEY_BODY_MARKER = "SECRETKEYBODYDONOTPRINT"
VALID_KEY = (
	"-----BEGIN OPENSSH PRIVATE KEY-----\n"
	f"{KEY_BODY_MARKER}\n"
	"-----END OPENSSH PRIVATE KEY-----\n"
)
PINNED_HOST_KEY = (
	"github.com ssh-ed25519 "
	"AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"
)
RULE_REJECTION = (
	"remote: error: GH013: Repository rule violations found for refs/heads/stable.\n"
	"remote: - Changes must be made through a pull request.\n"
	" ! [remote rejected] HEAD -> stable (push declined due to repository rule violations)\n"
)

FAKE_GIT = r"""#!/usr/bin/env python3
import json, os, stat, sys
args = sys.argv[1:]
state = os.environ["FAKE_GIT_STATE"]
record = {"args": args, "ssh": os.environ.get("GIT_SSH_COMMAND")}
if args[:1] == ["push"] and record["ssh"]:
    key = os.path.join(os.environ["RUNNER_TEMP"], "stable_push_deploy_key")
    hosts = os.path.join(os.environ["RUNNER_TEMP"], "stable_push_known_hosts")
    record["key_mode"] = oct(stat.S_IMODE(os.stat(key).st_mode)) if os.path.exists(key) else None
    record["hosts"] = open(hosts).read() if os.path.exists(hosts) else None
with open(os.path.join(state, "calls.jsonl"), "a") as fh:
    fh.write(json.dumps(record) + "\n")
if args[:2] == ["ls-remote", "--exit-code"]:
    sys.exit(0)
if args[:1] == ["ls-remote"]:
    print(os.environ["FAKE_REMOTE_TIP"] + "\trefs/heads/stable")
    sys.exit(0)
if args[:1] == ["rev-parse"]:
    print(os.environ["FAKE_BEFORE"] if args[1:] == ["HEAD"] else os.environ["FAKE_MAIN_TIP"])
    sys.exit(0)
if args[:1] == ["push"]:
    sys.stdout.write(os.environ.get("FAKE_PUSH_OUTPUT", ""))
    sys.exit(int(os.environ.get("FAKE_PUSH_RC", "0")))
sys.exit(0)
"""

FAKE_SLEEP = "#!/usr/bin/env bash\nexit 0\n"


def _step_lines(path: Path, *, step_id: str | None = None, name: str | None = None) -> list[str]:
	lines = path.read_text().splitlines()
	if step_id is not None:
		start = next(i for i, line in enumerate(lines) if line.strip() == f"id: {step_id}")
		while not lines[start].lstrip().startswith("- name:"):
			start -= 1
	else:
		start = next(i for i, line in enumerate(lines) if line.strip() == f"- name: {name}")
	indent = len(lines[start]) - len(lines[start].lstrip())
	end = start + 1
	while end < len(lines):
		line = lines[end]
		if line.strip() and len(line) - len(line.lstrip()) <= indent:
			break
		end += 1
	return lines[start:end]


def _step_script(step: list[str]) -> str:
	run_idx = next(i for i, line in enumerate(step) if line.strip() == "run: |")
	body = step[run_idx + 1 :]
	indent = min(len(line) - len(line.lstrip()) for line in body if line.strip())
	return "\n".join(line[indent:] if line.strip() else "" for line in body) + "\n"


def _deploy_key_block(script: str) -> str:
	start = script.index("# Deploy-key push path for refs/heads/stable (issue #11415).")
	end = script.index('stable_push_kind="deploy_key"', start)
	return script[start:end]


class _Harness(unittest.TestCase):
	def _env(self, tmp: Path, extra: dict) -> tuple[dict, Path]:
		state = tmp / "state"
		state.mkdir()
		bindir = tmp / "bin"
		bindir.mkdir()
		for name, body in (("git", FAKE_GIT), ("sleep", FAKE_SLEEP)):
			path = bindir / name
			path.write_text(body)
			path.chmod(path.stat().st_mode | stat.S_IEXEC)
		runner_temp = tmp / "runner_temp"
		runner_temp.mkdir()
		env = {
			key: value
			for key, value in os.environ.items()
			if not key.startswith(("STABLE_PUSH_", "GIT_SSH", "PROMOTE_STABLE_"))
		}
		env.update(
			{
				"PATH": f"{bindir}:{env.get('PATH', '')}",
				"FAKE_GIT_STATE": str(state),
				"FAKE_BEFORE": BEFORE,
				"FAKE_MAIN_TIP": TARGET,
				"RUNNER_TEMP": str(runner_temp),
				"TMPDIR": str(tmp),
				"GITHUB_OUTPUT": str(tmp / "github_output"),
				"STABLE_PUSH_REPOSITORY": "octo/repo",
			}
		)
		env.update(extra)
		return env, state

	def _run(self, script: str, extra: dict):
		tmp = Path(tempfile.mkdtemp())
		env, state = self._env(tmp, extra)
		path = tmp / "step.sh"
		path.write_text(script)
		proc = subprocess.run(["bash", str(path)], env=env, capture_output=True, text=True, timeout=120)
		calls_file = state / "calls.jsonl"
		calls = [json.loads(line) for line in calls_file.read_text().splitlines()] if calls_file.exists() else []
		pushes = [c for c in calls if c["args"][:1] == ["push"]]
		leftovers = sorted(p.name for p in (tmp / "runner_temp").iterdir())
		return proc, pushes, calls, leftovers

	def _assert_secret_not_printed(self, proc):
		self.assertNotIn(KEY_BODY_MARKER, proc.stdout)
		self.assertNotIn(KEY_BODY_MARKER, proc.stderr)

	def _assert_deploy_key_push(self, push, ref):
		self.assertEqual(push["args"], ["push", "git@github.com:octo/repo.git", ref])
		ssh = push["ssh"]
		self.assertIn("stable_push_deploy_key", ssh)
		for opt in (
			"-o IdentitiesOnly=yes",
			"-o IdentityAgent=none",
			"-o BatchMode=yes",
			"-o StrictHostKeyChecking=yes",
			"-o HostKeyAlgorithms=ssh-ed25519",
			"UserKnownHostsFile=",
		):
			self.assertIn(opt, ssh)
		self.assertEqual(push["key_mode"], "0o600")
		self.assertEqual(push["hosts"], PINNED_HOST_KEY + "\n")


class PromoteDeployKeyTest(_Harness):
	def _promote(self, extra):
		script = _step_script(_step_lines(PROMOTE, step_id="ff"))
		base = {"TARGET_SHA_INPUT": TARGET, "FAKE_REMOTE_TIP": TARGET}
		base.update(extra)
		return self._run(script, base)

	def test_secret_unset_keeps_pat_push(self):
		proc, pushes, _calls, leftovers = self._promote({})
		self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
		self.assertEqual(len(pushes), 1)
		self.assertEqual(pushes[0]["args"], ["push", "origin", "HEAD:refs/heads/stable"])
		self.assertIsNone(pushes[0]["ssh"])
		self.assertIn(
			"STABLE_PUSH_CREDENTIAL kind=pat workflow=promote_main_to_stable ref=refs/heads/stable",
			proc.stdout,
		)
		self.assertEqual(leftovers, [])

	def test_secret_set_pushes_over_ssh_with_pinned_host_key(self):
		proc, pushes, calls, leftovers = self._promote({"STABLE_PUSH_DEPLOY_KEY": VALID_KEY})
		self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
		self.assertEqual(len(pushes), 1)
		self._assert_deploy_key_push(pushes[0], "HEAD:refs/heads/stable")
		self.assertIn(
			"STABLE_PUSH_CREDENTIAL kind=deploy_key workflow=promote_main_to_stable ref=refs/heads/stable",
			proc.stdout,
		)
		# Only the branch push uses the key; ls-remote keeps origin and no SSH.
		for call in calls:
			if call["args"][:1] == ["ls-remote"]:
				self.assertIn("origin", call["args"])
				self.assertIsNone(call["ssh"])
		self._assert_secret_not_printed(proc)
		self.assertEqual(leftovers, [])

	def test_malformed_secret_fails_closed_without_pushing(self):
		proc, pushes, _calls, leftovers = self._promote(
			{"STABLE_PUSH_DEPLOY_KEY": f"not a key {KEY_BODY_MARKER}"}
		)
		self.assertNotEqual(proc.returncode, 0)
		self.assertEqual(pushes, [])
		self.assertIn("STABLE_PUSH_CREDENTIAL kind=deploy_key outcome=invalid_key", proc.stdout)
		self._assert_secret_not_printed(proc)
		self.assertEqual(leftovers, [])

	def test_ruleset_rejection_is_not_retried(self):
		for key in ("", VALID_KEY):
			proc, pushes, _calls, leftovers = self._promote(
				{
					"STABLE_PUSH_DEPLOY_KEY": key,
					"FAKE_PUSH_RC": "1",
					"FAKE_PUSH_OUTPUT": RULE_REJECTION,
					"FAKE_REMOTE_TIP": BEFORE,
				}
			)
			self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
			self.assertEqual(len(pushes), 1)
			self.assertIn("rejected by a protected-branch or repository rule; not retrying", proc.stdout)
			self.assertNotIn("PROMOTE_STABLE_PUSH_RETRY", proc.stdout)
			self.assertEqual(leftovers, [])


class ReleaseDeployKeyTest(_Harness):
	def _segment(self, workflow: Path) -> str:
		script = _step_script(_step_lines(workflow, name="Assemble changelog fragments"))
		start = script.index('stable_push_target_branch="${SOURCE_BRANCH}"')
		return "set -euo pipefail\n" + script[start:]

	def _release(self, workflow, extra):
		base = {
			"SOURCE_BRANCH": "stable",
			"RELEASE_TESTED_SHA": TESTED,
			"FAKE_REMOTE_TIP": TESTED,
		}
		base.update(extra)
		return self._run(self._segment(workflow), base)

	def test_secret_unset_keeps_pat_push(self):
		for workflow, slug in RELEASE_WORKFLOWS:
			proc, pushes, _calls, leftovers = self._release(workflow, {})
			self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
			self.assertEqual([p["args"] for p in pushes], [["push", "origin", "HEAD:refs/heads/stable"]])
			self.assertIsNone(pushes[0]["ssh"])
			self.assertIn(
				f"STABLE_PUSH_CREDENTIAL kind=pat workflow={slug} ref=refs/heads/stable", proc.stdout
			)
			self.assertEqual(leftovers, [])

	def test_secret_set_pushes_over_ssh(self):
		for workflow, slug in RELEASE_WORKFLOWS:
			proc, pushes, _calls, leftovers = self._release(workflow, {"STABLE_PUSH_DEPLOY_KEY": VALID_KEY})
			self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
			self.assertEqual(len(pushes), 1)
			self._assert_deploy_key_push(pushes[0], "HEAD:refs/heads/stable")
			self.assertIn(
				f"STABLE_PUSH_CREDENTIAL kind=deploy_key workflow={slug} ref=refs/heads/stable",
				proc.stdout,
			)
			self._assert_secret_not_printed(proc)
			self.assertEqual(leftovers, [])

	def test_key_is_used_only_for_the_stable_branch(self):
		for workflow, slug in RELEASE_WORKFLOWS:
			proc, pushes, _calls, _leftovers = self._release(
				workflow, {"STABLE_PUSH_DEPLOY_KEY": VALID_KEY, "SOURCE_BRANCH": "main"}
			)
			self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
			self.assertEqual([p["args"] for p in pushes], [["push", "origin", "HEAD:refs/heads/main"]])
			self.assertIn(f"STABLE_PUSH_CREDENTIAL kind=pat workflow={slug} ref=refs/heads/main", proc.stdout)

	def test_malformed_secret_fails_closed(self):
		for workflow, _slug in RELEASE_WORKFLOWS:
			proc, pushes, _calls, leftovers = self._release(
				workflow, {"STABLE_PUSH_DEPLOY_KEY": f"garbage {KEY_BODY_MARKER}"}
			)
			self.assertNotEqual(proc.returncode, 0)
			self.assertEqual(pushes, [])
			self.assertIn("outcome=invalid_key", proc.stdout)
			self._assert_secret_not_printed(proc)
			self.assertEqual(leftovers, [])

	def test_ruleset_rejection_stops_retrying_and_releases_without_changelog(self):
		for workflow, _slug in RELEASE_WORKFLOWS:
			proc, pushes, calls, leftovers = self._release(
				workflow,
				{
					"STABLE_PUSH_DEPLOY_KEY": VALID_KEY,
					"FAKE_PUSH_RC": "1",
					"FAKE_PUSH_OUTPUT": RULE_REJECTION,
				},
			)
			self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
			self.assertEqual(len(pushes), 1)
			self.assertIn(
				"git push to refs/heads/stable was rejected by a protected-branch or repository rule; not retrying.",
				proc.stdout,
			)
			self.assertIn("releasing without it", proc.stdout)
			self.assertIn(["reset", "--hard", TESTED], [c["args"] for c in calls])
			self.assertEqual(leftovers, [])

	def test_other_push_failures_still_retry(self):
		for workflow, _slug in RELEASE_WORKFLOWS:
			proc, pushes, _calls, _leftovers = self._release(
				workflow, {"FAKE_PUSH_RC": "1", "FAKE_PUSH_OUTPUT": "fatal: unable to access\n"}
			)
			self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
			self.assertEqual(len(pushes), 4)


class StaticContractTest(unittest.TestCase):
	def test_deploy_key_block_is_identical_in_all_three_workflows(self):
		blocks = [
			_deploy_key_block(_step_script(_step_lines(PROMOTE, step_id="ff"))),
			_deploy_key_block(_step_script(_step_lines(MARK_STABLE, name="Assemble changelog fragments"))),
			_deploy_key_block(_step_script(_step_lines(TEST_AND_MARK, name="Assemble changelog fragments"))),
		]
		self.assertEqual(blocks[0], blocks[1])
		self.assertEqual(blocks[1], blocks[2])
		self.assertIn(PINNED_HOST_KEY, blocks[0])
		self.assertNotIn("ssh-keyscan", blocks[0])

	def test_secret_reaches_only_the_branch_push_step(self):
		for workflow, step in (
			(PROMOTE, _step_lines(PROMOTE, step_id="ff")),
			(MARK_STABLE, _step_lines(MARK_STABLE, name="Assemble changelog fragments")),
			(TEST_AND_MARK, _step_lines(TEST_AND_MARK, name="Assemble changelog fragments")),
		):
			text = workflow.read_text()
			self.assertEqual(text.count("${{ secrets.STABLE_PUSH_DEPLOY_KEY }}"), 1, workflow.name)
			step_text = "\n".join(step)
			self.assertIn("STABLE_PUSH_DEPLOY_KEY: ${{ secrets.STABLE_PUSH_DEPLOY_KEY }}", step_text)
			self.assertIn("STABLE_PUSH_REPOSITORY: ${{ github.repository }}", step_text)
			script = _step_script(step)
			self.assertNotIn("${{", script)
			for line in script.splitlines():
				if line.strip().startswith("#"):
					continue
				self.assertNotIn("--force", line)
				self.assertNotIn("set -x", line)
		for workflow, _slug in RELEASE_WORKFLOWS:
			tag_step = "\n".join(_step_lines(workflow, name="Tag version and update stable pointer"))
			self.assertNotIn("STABLE_PUSH_DEPLOY_KEY", tag_step)
			self.assertNotIn("stable_push_", tag_step)

	def test_cleanup_step_follows_each_push_step_in_the_same_job(self):
		for workflow, push_step_marker in (
			(PROMOTE, "        id: ff\n"),
			(MARK_STABLE, "      - name: Assemble changelog fragments\n"),
			(TEST_AND_MARK, "      - name: Assemble changelog fragments\n"),
		):
			text = workflow.read_text()
			push_at = text.index(push_step_marker)
			cleanup_at = text.index("      - name: Remove stable push deploy key\n", push_at)
			between = text[push_at:cleanup_at]
			# Exactly one step boundary (the cleanup step) after the push step,
			# and no job boundary (a two-space job key) in between.
			self.assertEqual(between.count("\n      - name: "), 0, workflow.name)
			self.assertIsNone(re.search(r"\n  [A-Za-z0-9_-]+:\n", between), workflow.name)
			cleanup = "\n".join(_step_lines(workflow, name="Remove stable push deploy key"))
			self.assertIn("if: always()", cleanup)
			self.assertIn('rm -f "${RUNNER_TEMP}/stable_push_deploy_key" "${RUNNER_TEMP}/stable_push_known_hosts"', cleanup)
			self.assertEqual(text.count("- name: Remove stable push deploy key"), 1)

	def test_workflows_stay_under_size_guard(self):
		for workflow in (PROMOTE, MARK_STABLE, TEST_AND_MARK):
			self.assertLess(workflow.stat().st_size, 480_000, workflow.name)


if __name__ == "__main__":
	unittest.main()
