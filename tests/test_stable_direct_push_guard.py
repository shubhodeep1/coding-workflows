"""No direct pipeline pushes to `stable` (issue #11415).

Commit 7a2f3128 ("[judge-fix] address review-blocked issues") landed on
`stable` with no pull request: the review-blocked judge pushed its fix to the
PR head, and that head was `stable`. stable_direct_push_guard (gh_helpers.sh)
now refuses a `stable` push from the review, judge, heal and implement push
paths, and the judge routes such a fix through a pull request into `stable`.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "scripts"
GH_HELPERS = SCRIPTS / "gh_helpers.sh"
PUSH_PENDING = SCRIPTS / "review_autofix_step_push_pending_commits.sh"
RB_JUDGE = SCRIPTS / "review_rb_judge.sh"
IMPLEMENT = REPO_ROOT / ".github" / "workflows" / "implement.yml"
POLLER = SCRIPTS / "orchestrate_poll_process.sh"

REFUSED = "STABLE_DIRECT_PUSH_REFUSED"
CLOSING_KEYWORDS = ("close", "closes", "closed", "fix", "fixes", "fixed", "resolve", "resolves", "resolved")


def _write_exe(path: Path, body: str) -> None:
	path.write_text(body)
	path.chmod(path.stat().st_mode | stat.S_IEXEC)


def _clean_env(**extra: str) -> dict:
	env = {k: v for k, v in os.environ.items() if not k.startswith(("GITHUB_", "GH_"))}
	env.update(extra)
	return env


class GuardFunctionTest(unittest.TestCase):
	def _guard(self, source: str, ref: str):
		return subprocess.run(
			[
				"bash",
				"-c",
				'source "$1" >/dev/null 2>&1; stable_direct_push_guard "$2" "$3"',
				"guard",
				str(GH_HELPERS),
				source,
				ref,
			],
			capture_output=True,
			text=True,
			timeout=60,
			env=_clean_env(),
		)

	def test_refuses_stable_for_every_pipeline_source(self):
		for source in ("rb_judge", "heal", "review_push", "implement", "stall_recovery"):
			for ref in ("stable", "refs/heads/stable", "HEAD:refs/heads/stable", "+HEAD:stable", "HEAD:stable"):
				proc = self._guard(source, ref)
				self.assertEqual(proc.returncode, 1, (source, ref, proc.stdout, proc.stderr))
				self.assertIn(f"{REFUSED} source={source} ref=refs/heads/stable", proc.stdout)
				self.assertIn(f"::error::{REFUSED} source={source}", proc.stdout)

	def test_allows_other_branches(self):
		for ref in ("ai/issue-1", "stable-work", "main", "HEAD:refs/heads/ai/issue-7", "feature/stable"):
			proc = self._guard("rb_judge", ref)
			self.assertEqual(proc.returncode, 0, (ref, proc.stdout))
			self.assertNotIn(REFUSED, proc.stdout)

	def test_source_is_sanitised(self):
		proc = self._guard("Bad Source;$(id)", "stable")
		self.assertEqual(proc.returncode, 1)
		line = next(line for line in proc.stdout.splitlines() if line.startswith(REFUSED))
		source = line.split("source=", 1)[1].split(" ", 1)[0]
		self.assertRegex(source, r"^[a-z0-9_]{1,32}$")


FAKE_GIT_RECORDER = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "${FAKE_STATE}/git_calls.txt"
exit 0
"""


class ReviewPushPathTest(unittest.TestCase):
	def _run(self, support_dir: Path, target: str):
		tmp = Path(tempfile.mkdtemp())
		bindir = tmp / "bin"
		bindir.mkdir()
		_write_exe(bindir / "git", FAKE_GIT_RECORDER)
		github_env = tmp / "github_env"
		github_env.write_text("")
		proc = subprocess.run(
			["bash", str(PUSH_PENDING)],
			capture_output=True,
			text=True,
			timeout=60,
			env=_clean_env(
				PATH=f"{bindir}:{os.environ.get('PATH', '')}",
				FAKE_STATE=str(tmp),
				SUPPORT_SCRIPTS_DIR=str(support_dir),
				TARGET_BRANCH=target,
				PR_NUMBER="42",
				GITHUB_ENV=str(github_env),
				GITHUB_REPOSITORY="octo/repo",
				GH_TOKEN="dummy",
			),
		)
		calls_file = tmp / "git_calls.txt"
		calls = calls_file.read_text().splitlines() if calls_file.exists() else []
		return proc, calls

	def test_review_push_to_stable_is_refused(self):
		proc, calls = self._run(SCRIPTS, "stable")
		self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
		self.assertIn(f"{REFUSED} source=review_push ref=refs/heads/stable", proc.stdout)
		self.assertFalse([c for c in calls if c.startswith("push")], calls)

	def test_refused_even_when_helper_is_missing(self):
		empty = Path(tempfile.mkdtemp())
		proc, calls = self._run(empty, "stable")
		self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
		self.assertIn(f"{REFUSED} source=review_push", proc.stdout)
		self.assertFalse([c for c in calls if c.startswith("push")], calls)


def _implement_guard_snippet() -> str:
	lines = IMPLEMENT.read_text().splitlines()
	start = next(i for i, line in enumerate(lines) if line.strip() == 'stable_guard_source="implement"')
	end = next(i for i in range(start, len(lines)) if lines[i].strip() == "for attempt in 1 2 3; do")
	body = lines[start:end]
	indent = min(len(line) - len(line.lstrip()) for line in body if line.strip())
	return "\n".join(line[indent:] for line in body) + "\n"


class ImplementPushPathTest(unittest.TestCase):
	def _run(self, *, with_helpers: bool, heal: str, target: str):
		prelude = f'source "{GH_HELPERS}" >/dev/null 2>&1 || true\n' if with_helpers else ""
		script = "set -euo pipefail\n" + prelude + _implement_guard_snippet() + 'echo "PUSH_WOULD_RUN"\n'
		return subprocess.run(
			["bash", "-c", script],
			capture_output=True,
			text=True,
			timeout=60,
			env=_clean_env(TARGET_BRANCH=target, HEAL_ROUTE=heal),
		)

	def test_heal_and_implement_push_to_stable_is_refused(self):
		for with_helpers in (True, False):
			for heal, source in (("true", "heal"), ("false", "implement")):
				proc = self._run(with_helpers=with_helpers, heal=heal, target="stable")
				self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
				self.assertIn(f"{REFUSED} source={source} ref=refs/heads/stable", proc.stdout)
				self.assertNotIn("PUSH_WOULD_RUN", proc.stdout)

	def test_issue_branch_is_allowed(self):
		proc = self._run(with_helpers=True, heal="false", target="ai/issue-11415")
		self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
		self.assertIn("PUSH_WOULD_RUN", proc.stdout)

	def test_guard_runs_before_the_push_loop(self):
		text = IMPLEMENT.read_text()
		guard_at = text.index('stable_guard_source="implement"')
		push_at = text.index('git push "${PUSH_ARGS[@]}"')
		self.assertLess(guard_at, push_at)


def _stall_recovery_wrapper() -> str:
	text = POLLER.read_text()
	start = text.index("\n_stall_recovery_stable_push_allowed()\n{\n") + 1
	end = text.index("\n}\n", start) + 3
	return text[start:end]


class StallRecoveryPushPathTest(unittest.TestCase):
	"""Issue #11534: both stall-recovery empty-commit pushes refuse `stable`."""

	def _run(self, *, with_helpers: bool, ref: str):
		prelude = (
			f'source "{GH_HELPERS}" >/dev/null 2>&1 || true\n'
			# Prove the helper leg really runs stable_direct_push_guard.
			+ 'declare -F stable_direct_push_guard >/dev/null || { echo "HELPER_MISSING"; exit 3; }\n'
		) if with_helpers else ""
		script = (
			"set -euo pipefail\n"
			+ prelude
			+ _stall_recovery_wrapper()
			+ 'if _stall_recovery_stable_push_allowed "$1"; then echo "PUSH_WOULD_RUN"; fi\n'
			+ 'echo "TICK_CONTINUES"\n'
		)
		return subprocess.run(
			["bash", "-c", script, "wrapper", ref],
			capture_output=True,
			text=True,
			timeout=60,
			env=_clean_env(),
		)

	def test_stable_head_is_refused_with_and_without_helper(self):
		for with_helpers in (True, False):
			for ref in ("stable", "refs/heads/stable"):
				proc = self._run(with_helpers=with_helpers, ref=ref)
				self.assertEqual(proc.returncode, 0, (with_helpers, ref, proc.stdout, proc.stderr))
				self.assertIn(f"{REFUSED} source=stall_recovery ref=refs/heads/stable", proc.stdout)
				self.assertIn(f"::error::{REFUSED} source=stall_recovery", proc.stdout)
				self.assertNotIn("PUSH_WOULD_RUN", proc.stdout)
				# A refusal does not abort the poller tick under set -e.
				self.assertIn("TICK_CONTINUES", proc.stdout)

	def test_issue_branch_is_allowed(self):
		for with_helpers in (True, False):
			for ref in ("ai/issue-11534", "stable-work"):
				proc = self._run(with_helpers=with_helpers, ref=ref)
				self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
				self.assertIn("PUSH_WOULD_RUN", proc.stdout)
				self.assertNotIn(REFUSED, proc.stdout)

	def test_wrapper_guards_both_push_sites_before_the_push(self):
		text = POLLER.read_text()
		self.assertEqual(text.count("\n_stall_recovery_stable_push_allowed()\n{\n"), 1)
		calls = [i for i in range(len(text)) if text.startswith('_stall_recovery_stable_push_allowed "${head_ref}"', i)]
		self.assertEqual(len(calls), 2)
		pushes = [i for i in range(len(text)) if text.startswith('git push origin "HEAD:${head_ref}"', i)]
		self.assertEqual(len(pushes), 2)
		for call_at, push_at in zip(sorted(calls), sorted(pushes)):
			self.assertLess(call_at, push_at)
			# The guard sits in the same fallback block as its push.
			self.assertLess(push_at - call_at, 4000)
		self.assertLess(text.index("\n_stall_recovery_stable_push_allowed()\n{\n"), text.index("\nexecute_stall_recovery_action() {\n"))


def _judge_function() -> str:
	lines = RB_JUDGE.read_text().splitlines()
	start = next(i for i, line in enumerate(lines) if line == "rb_judge_stable_fix_pr()")
	end = next(i for i in range(start, len(lines)) if lines[i] == "}")
	return "\n".join(lines[start : end + 1]) + "\n"


# A push to FAKE_GIT_PUSH_NONFF_BRANCH is rejected (as a real non-fast-forward
# would be) unless this round's commit was first cherry-picked onto its tip.
# A failed cherry-pick leaves a diff (a conflict) unless FAKE_GIT_CHERRY_PICK_EMPTY
# is 1 (an empty pick: the branch already holds the change, tree stays clean).
FAKE_JUDGE_GIT = """#!/usr/bin/env bash
if [ "$1" = "-C" ]; then shift 2; fi
printf 'git %s\\n' "$*" >> "${FAKE_STATE}/order.txt"
case "$1" in
  rev-parse) echo "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" ;;
  diff) [ -e "${FAKE_STATE}/conflict" ] && exit 1; exit 0 ;;
  cherry-pick)
    [ "$2" = "--abort" ] && exit 0
    if [ "${FAKE_GIT_CHERRY_PICK_RC:-0}" != "0" ]; then
      [ "${FAKE_GIT_CHERRY_PICK_EMPTY:-0}" = "1" ] || : > "${FAKE_STATE}/conflict"
      exit 1
    fi
    : > "${FAKE_STATE}/cherry_picked" ;;
  push)
    if [ -n "${FAKE_GIT_PUSH_NONFF_BRANCH:-}" ] && [ "$3" = "HEAD:refs/heads/${FAKE_GIT_PUSH_NONFF_BRANCH}" ] \\
      && [ ! -e "${FAKE_STATE}/cherry_picked" ]; then
      exit 1
    fi
    exit "${FAKE_GIT_PUSH_RC:-0}" ;;
esac
exit 0
"""

FAKE_JUDGE_GH = """#!/usr/bin/env bash
printf 'gh %s\\n' "$*" >> "${FAKE_STATE}/order.txt"
if [ "$1 $2" = "pr list" ]; then
  [ "${FAKE_GH_LIST_RC:-0}" = "0" ] || exit 1
  printf '%s\\n' "${FAKE_GH_LIST_JSON:-[]}"
  exit 0
fi
if [ "$1 $2" = "pr create" ]; then
  while [ $# -gt 0 ]; do
    if [ "$1" = "--body-file" ]; then cp "$2" "${FAKE_STATE}/body.md"; fi
    shift
  done
  [ "${FAKE_GH_CREATE_RC:-0}" = "0" ] || exit 1
  echo "https://github.com/octo/repo/pull/900"
  exit 0
fi
exit 0
"""

FAKE_LINTER = """import os, sys
with open(os.path.join(os.environ["FAKE_STATE"], "order.txt"), "a") as fh:
    fh.write("lint " + " ".join(sys.argv[1:]) + "\\n")
sys.exit(int(os.environ.get("FAKE_LINT_RC", "0")))
"""


class JudgeStableFixPrTest(unittest.TestCase):
	def _run(self, **extra: str):
		tmp = Path(tempfile.mkdtemp())
		bindir = tmp / "bin"
		bindir.mkdir()
		_write_exe(bindir / "git", FAKE_JUDGE_GIT)
		_write_exe(bindir / "gh", FAKE_JUDGE_GH)
		support = tmp / "support"
		support.mkdir()
		if extra.pop("NO_LINTER", "") != "1":
			(support / "lint_pr_body_auto_close.py").write_text(FAKE_LINTER)
		output = tmp / "github_output"
		output.write_text("")
		script = "gh_retry() { \"$@\"; }\n" + _judge_function() + "rb_judge_stable_fix_pr\n"
		env = _clean_env(
			PATH=f"{bindir}:{os.environ.get('PATH', '')}",
			FAKE_STATE=str(tmp),
			SUPPORT_SCRIPTS_DIR=str(support),
			PR_NUMBER="42",
			REPOSITORY="octo/repo",
			GITHUB_RUN_ID="777",
			GITHUB_RUN_ATTEMPT="2",
			GITHUB_OUTPUT=str(output),
			RB_FIX_DESC="Tightened the input validation.",
		)
		env.update(extra)
		proc = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60, env=env)
		order_file = tmp / "order.txt"
		order = order_file.read_text().splitlines() if order_file.exists() else []
		body_file = tmp / "body.md"
		body = body_file.read_text() if body_file.exists() else None
		return proc, order, output.read_text(), body

	def _pushes(self, order):
		return [line for line in order if line.startswith("git push")]

	def test_opens_a_pull_request_into_stable(self):
		proc, order, out, body = self._run()
		self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
		branch = "ai/judge-fix-stable-pr42-777-2"
		self.assertEqual(self._pushes(order), [f"git push origin HEAD:refs/heads/{branch}"])
		for line in self._pushes(order):
			self.assertNotIn("refs/heads/stable", line)
			self.assertNotIn("--force", line)
		lint_at = next(i for i, line in enumerate(order) if line.startswith("lint "))
		create_at = next(i for i, line in enumerate(order) if line.startswith("gh pr create"))
		self.assertLess(lint_at, create_at)
		create = order[create_at]
		self.assertIn("--base stable", create)
		self.assertIn(f"--head {branch}", create)
		self.assertIn(
			f"STABLE_JUDGE_FIX_PR outcome=opened pr=42 fix_pr=900 branch={branch}", proc.stdout
		)
		self.assertIn("judge_handled=true", out)
		self.assertIn("judge_action=fix", out)
		self.assertIn("judge_fix_pr_url=https://github.com/octo/repo/pull/900", out)
		self.assertIsNotNone(body)
		self.assertIn("Refs #42", body)
		lowered = body.lower()
		for keyword in CLOSING_KEYWORDS:
			self.assertNotIn(f"{keyword} #", lowered)
		self.assertIn("git reset -q --hard aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", order)

	EXISTING_LISTING = json.dumps(
		[
			{
				"number": 5,
				"headRefName": "ai/other",
				"url": "https://github.com/octo/repo/pull/5",
				"isCrossRepository": False,
			},
			{
				"number": 812,
				"headRefName": "ai/judge-fix-stable-pr42-1-1",
				"url": "https://github.com/octo/repo/pull/812",
				"isCrossRepository": False,
			},
		]
	)

	EXISTING_BRANCH = "ai/judge-fix-stable-pr42-1-1"

	def test_existing_fix_pull_request_is_updated_with_this_rounds_commit(self):
		proc, order, out, _body = self._run(
			FAKE_GH_LIST_JSON=self.EXISTING_LISTING, FAKE_GIT_PUSH_NONFF_BRANCH=self.EXISTING_BRANCH
		)
		self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
		self.assertEqual(self._pushes(order), ["git push origin HEAD:refs/heads/ai/judge-fix-stable-pr42-1-1"])
		# The commit is rebuilt on the fetched branch tip before the push.
		fetch_at = order.index("git fetch -q --no-tags origin refs/heads/ai/judge-fix-stable-pr42-1-1")
		pick_at = order.index("git cherry-pick aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")
		push_at = order.index("git push origin HEAD:refs/heads/ai/judge-fix-stable-pr42-1-1")
		self.assertLess(fetch_at, pick_at)
		self.assertLess(pick_at, push_at)
		self.assertTrue([line for line in order if line.startswith("git worktree remove --force ")])
		self.assertFalse([line for line in order if line.startswith("gh pr create")])
		list_call = next(line for line in order if line.startswith("gh pr list"))
		self.assertIn("isCrossRepository", list_call)
		self.assertIn(
			"STABLE_JUDGE_FIX_PR outcome=existing pr=42 fix_pr=812 branch=ai/judge-fix-stable-pr42-1-1",
			proc.stdout,
		)
		self.assertIn("judge_handled=true", out)
		self.assertIn("judge_fix_pr_url=https://github.com/octo/repo/pull/812", out)
		self.assertIn("git reset -q --hard aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", order)

	def test_refused_update_of_existing_fix_pull_request_fails_closed(self):
		proc, order, out, _body = self._run(FAKE_GH_LIST_JSON=self.EXISTING_LISTING, FAKE_GIT_PUSH_RC="1")
		self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
		self.assertEqual(self._pushes(order), ["git push origin HEAD:refs/heads/ai/judge-fix-stable-pr42-1-1"])
		self.assertFalse([line for line in order if line.startswith("gh pr create")])
		self.assertIn("STABLE_JUDGE_FIX_PR outcome=push_failed pr=42", proc.stdout)
		self.assertNotIn("judge_handled=true", out)

	def test_conflicting_cherry_pick_onto_existing_fix_branch_fails_closed(self):
		proc, order, out, _body = self._run(
			FAKE_GH_LIST_JSON=self.EXISTING_LISTING,
			FAKE_GIT_PUSH_NONFF_BRANCH=self.EXISTING_BRANCH,
			FAKE_GIT_CHERRY_PICK_RC="1",
		)
		self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
		self.assertEqual(self._pushes(order), [])
		self.assertIn("git cherry-pick --abort", order)
		self.assertFalse([line for line in order if line.startswith("gh pr create")])
		self.assertIn("STABLE_JUDGE_FIX_PR outcome=push_failed pr=42", proc.stdout)
		self.assertNotIn("judge_handled=true", out)
		self.assertIn("git reset -q --hard aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", order)

	def test_empty_cherry_pick_onto_existing_fix_branch_counts_as_existing(self):
		# Later judge rounds rebuild the same fix on the unchanged `stable` head;
		# the open fix branch already holds it, so nothing is pushed.
		proc, order, out, _body = self._run(
			FAKE_GH_LIST_JSON=self.EXISTING_LISTING,
			FAKE_GIT_PUSH_NONFF_BRANCH=self.EXISTING_BRANCH,
			FAKE_GIT_CHERRY_PICK_RC="1",
			FAKE_GIT_CHERRY_PICK_EMPTY="1",
		)
		self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
		self.assertEqual(self._pushes(order), [])
		self.assertIn("git rev-parse -q --verify CHERRY_PICK_HEAD", order)
		self.assertIn("git cherry-pick --abort", order)
		self.assertFalse([line for line in order if line.startswith("gh pr create")])
		self.assertIn(
			"STABLE_JUDGE_FIX_PR outcome=existing pr=42 fix_pr=812 branch=ai/judge-fix-stable-pr42-1-1",
			proc.stdout,
		)
		self.assertIn("judge_handled=true", out)
		self.assertIn("judge_fix_pr_url=https://github.com/octo/repo/pull/812", out)
		self.assertIn("git reset -q --hard aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", order)

	def test_fork_pull_request_with_matching_branch_is_ignored(self):
		listing = json.dumps(
			[
				{
					"number": 813,
					"headRefName": "ai/judge-fix-stable-pr42-9-9",
					"url": "https://github.com/octo/repo/pull/813",
					"isCrossRepository": True,
				},
			]
		)
		proc, order, out, _body = self._run(FAKE_GH_LIST_JSON=listing)
		self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
		branch = "ai/judge-fix-stable-pr42-777-2"
		self.assertEqual(self._pushes(order), [f"git push origin HEAD:refs/heads/{branch}"])
		self.assertIn(f"STABLE_JUDGE_FIX_PR outcome=opened pr=42 fix_pr=900 branch={branch}", proc.stdout)
		self.assertNotIn("pull/813", out)

	def test_lint_failure_blocks_before_any_push(self):
		for extra in ({"FAKE_LINT_RC": "1"}, {"NO_LINTER": "1"}):
			proc, order, out, _body = self._run(**extra)
			self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
			self.assertEqual(self._pushes(order), [])
			self.assertFalse([line for line in order if line.startswith("gh pr create")])
			self.assertIn("STABLE_JUDGE_FIX_PR outcome=lint_blocked", proc.stdout)
			self.assertNotIn("judge_handled=true", out)

	def test_list_and_create_failures_fail_closed(self):
		proc, order, out, _body = self._run(FAKE_GH_LIST_RC="1")
		self.assertEqual(proc.returncode, 1)
		self.assertEqual(self._pushes(order), [])
		self.assertIn("outcome=list_failed", proc.stdout)
		proc, order, out, _body = self._run(FAKE_GH_CREATE_RC="1")
		self.assertEqual(proc.returncode, 1)
		self.assertIn("outcome=create_failed", proc.stdout)
		self.assertNotIn("judge_handled=true", out)
		proc, order, out, _body = self._run(FAKE_GIT_PUSH_RC="1")
		self.assertEqual(proc.returncode, 1)
		self.assertIn("outcome=push_failed", proc.stdout)

	def test_call_site_guards_the_head_push(self):
		text = RB_JUDGE.read_text()
		guard_at = text.index('stable_direct_push_guard rb_judge "${TARGET_BRANCH}"')
		route_at = text.index("if rb_judge_stable_fix_pr; then", guard_at)
		push_at = text.index('elif git push origin "HEAD:${TARGET_BRANCH}"; then', route_at)
		self.assertLess(guard_at, route_at)
		self.assertLess(route_at, push_at)
		self.assertEqual(text.count('git push origin "HEAD:${TARGET_BRANCH}"'), 1)


if __name__ == "__main__":
	unittest.main()
