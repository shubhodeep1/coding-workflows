#!/usr/bin/env python3
"""Priority lane (issue #10048): one operator label on an issue moves its PR
to the front of the review sweep, the final-CI sweep and the merge-lease grant,
and holds other dispatches back (for a bounded time) while a priority run waits
for a runner.

The sweep cases run the enumerate step's shell as extracted from the shipped
workflow against a fake `gh`; the lease cases drive the shipped merge train
through the stateful fake of tests/test_merge_lease.py. The final-CI sweep
cases live in tests/test_review_final_ci.py.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import time
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parent
sys.path.insert(0, str(TESTS_DIR))

from test_review_autofix_sweep_merge_queued_skip import extract_step_script  # noqa: E402
from test_merge_lease import _Harness, _gates_ok, _pull, _record, _seed_lease  # noqa: E402

LIB = REPO_ROOT / "scripts" / "pr_checks_lib.sh"
HEAD_GATE = REPO_ROOT / "scripts" / "review_sweep_head_gate.sh"
SWEEP_WF = REPO_ROOT / ".github" / "workflows" / "review_autofix_sweep.yml"

FAKE_SWEEP_GH = r'''#!/usr/bin/env python3
import json, os, sys
root = os.environ["FAKE_DIR"]
args = sys.argv[1:]
def log(name, line):
	with open(os.path.join(root, name), "a") as fh:
		fh.write(line + "\n")
def fixture(name, default):
	path = os.path.join(root, name)
	if os.path.exists(path):
		with open(path) as fh:
			return json.load(fh)
	return default
log("calls.log", json.dumps(args))
if args[:2] == ["workflow", "run"]:
	log("dispatches.log", " ".join(args))
	sys.exit(0)
if args[:2] == ["label", "create"]:
	log("labels.log", " ".join(args))
	sys.exit(0)
if args[:1] != ["api"]:
	sys.exit(1)
if args[1:2] == ["graphql"]:
	query = next(a.split("=", 1)[1] for a in args if a.startswith("query="))
	log("graphql.log", json.dumps(query))
	if os.path.exists(os.path.join(root, "graphql_fails")):
		sys.exit(1)
	sys.stdout.write(json.dumps(fixture("graphql.json", {})))
	sys.exit(0)
endpoint = next((a for a in args[1:] if a.startswith("repos/")), "")
if "--jq" in args and args[args.index("--jq") + 1] == ".default_branch":
	sys.stdout.write("main\n")
	sys.exit(0)
if endpoint.endswith("/pulls"):
	sys.stdout.write(json.dumps(fixture("pulls.json", [])))
	sys.exit(0)
if endpoint.endswith("/actions/runs") and "status=queued" in args:
	log("queued.log", json.dumps(args))
	if os.path.exists(os.path.join(root, "queued_fails")):
		sys.exit(1)
	sys.stdout.write(json.dumps({"total_count": 0, "workflow_runs": fixture("queued.json", [])}))
	sys.exit(0)
if "/actions/workflows/" in endpoint:
	sys.stdout.write(json.dumps({"total_count": 0, "workflow_runs": []}))
	sys.exit(0)
# Merge-lease record (issue #11418): no lease ref unless a fixture says so.
if "/git/matching-refs/" in endpoint:
	log("lease.log", endpoint)
	if os.path.exists(os.path.join(root, "lease_fails")):
		sys.exit(1)
	sys.stdout.write(json.dumps(fixture("lease_refs.json", [])))
	sys.exit(0)
if "/git/commits/" in endpoint and os.path.exists(os.path.join(root, "lease_commit.json")):
	log("lease.log", endpoint)
	sys.stdout.write(json.dumps(fixture("lease_commit.json", {})))
	sys.exit(0)
sys.stderr.write("unexpected gh call: " + " ".join(args) + "\n")
sys.exit(1)
'''


def _iso(seconds_ago: int) -> str:
	return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - seconds_ago))


def _rest_pr(number: int, *, head_ref: str | None = None, title: str = "", body: str = "", updated_at: str | None = None,
		labels: list[str] | None = None) -> dict:
	return {"number": number, "draft": False, "title": title or f"PR {number}", "body": body,
		"head": {"ref": head_ref or f"ai/issue-{number}", "sha": f"{number:040x}"},
		"labels": [{"name": name} for name in (labels or [])], "created_at": "2026-11-01T00:00:00Z",
		"updated_at": updated_at if updated_at is not None else _iso(60), "user": {"login": "someone"}}


def _node(number: int, *, gh_head_ref: str | None = None, cross_repo: bool = False,
		closing: list[tuple[int, list[str]]] | None = None, labels: list[str] | None = None) -> dict:
	sha = f"{number:040x}"
	# Issue #11757: `labels` are GitHub's labels on the PR itself; None leaves
	# the field out (an older or truncated read).
	own = {} if labels is None else {"labels": {"nodes": [{"name": name} for name in labels]}}
	return {**own, "number": number, "headRefOid": sha, "headRefName": gh_head_ref or f"ai/issue-{number}",
		"isCrossRepository": cross_repo,
		"closingIssuesReferences": {"nodes": [{"number": n, "labels": {"nodes": [{"name": name} for name in labels]}}
			for n, labels in (closing or [])]},
		"commits": {"nodes": [{"commit": {"oid": sha, "committedDate": "2026-11-01T00:00:00Z",
			"status": {"context": {"state": "PENDING"}}}}]}}


def _page(nodes: list[dict], label_present: bool = True) -> dict:
	return {"data": {"repository": {"priorityLabel": {"name": "ai:priority"} if label_present else None,
		"pullRequests": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": nodes}}}}


def _queued_run(title: str, seconds_ago: int, *, event: str = "workflow_dispatch", head_branch: str | None = "main") -> dict:
	return {"id": 1, "event": event, "status": "queued", "display_title": title, "name": title,
		"head_branch": head_branch, "created_at": _iso(seconds_ago)}


@unittest.skipUnless(shutil.which("jq"), "jq is required")
class SweepPriorityLaneTest(unittest.TestCase):
	def setUp(self) -> None:
		self.tmp = Path(os.environ.get("TMPDIR", "/tmp")) / f"sweep_lane_{os.getpid()}_{self._testMethodName}"
		if self.tmp.exists():
			shutil.rmtree(self.tmp)
		self.tmp.mkdir(parents=True)
		self.addCleanup(shutil.rmtree, self.tmp, True)

	def run_sweep(self, prs: list[dict], nodes: list[dict], *, queued: list[dict] | None = None, label_present: bool = True,
			flags: tuple[str, ...] = (), lease: str | None = None, **env: str) -> subprocess.CompletedProcess:
		(self.tmp / "pulls.json").write_text(json.dumps(prs), encoding="utf-8")
		for name in ("lease_refs.json", "lease_commit.json", "lease_fails", "lease.log"):
			(self.tmp / name).unlink(missing_ok=True)
		if lease is not None:
			# Issue #11418: the default branch's merge-lease record.
			(self.tmp / "lease_refs.json").write_text(json.dumps(
				[{"ref": "refs/merge-lease/main", "object": {"sha": "c" * 40}}]), encoding="utf-8")
			(self.tmp / "lease_commit.json").write_text(json.dumps(
				{"message": lease, "tree": {"sha": "f" * 40}}), encoding="utf-8")
		(self.tmp / "graphql.json").write_text(json.dumps(_page(nodes, label_present)), encoding="utf-8")
		(self.tmp / "queued.json").write_text(json.dumps(queued or []), encoding="utf-8")
		for flag in flags:
			(self.tmp / flag).write_text("", encoding="utf-8")
		bin_dir = self.tmp / "bin"
		bin_dir.mkdir(exist_ok=True)
		gh = bin_dir / "gh"
		gh.write_text(FAKE_SWEEP_GH, encoding="utf-8")
		gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
		support = self.tmp / ".ci-rerun-support"
		if not support.exists():
			support.mkdir()
			(support / "scripts").symlink_to(REPO_ROOT / "scripts")
		full_env = {
			"PATH": f"{bin_dir}:{os.environ['PATH']}", "RUNNER_TEMP": str(self.tmp), "REPOSITORY": "o/r",
			"GH_TOKEN": "x", "READ_TOKEN": "x", "HEAD_REF_FILTER": "", "DRY_RUN": "false",
			"ALLOW_WORKFLOW_EDITS": "true", "SWEEP_STALE_QUEUED_MINUTES": "120", "FAKE_DIR": str(self.tmp),
			"GH_RETRY_MAX_ATTEMPTS": "1", "PYTHONDONTWRITEBYTECODE": "1",
		}
		full_env.update(env)
		return subprocess.run(["bash", "-c", extract_step_script()], env=full_env, capture_output=True, text=True, cwd=self.tmp)

	def lines(self, name: str) -> list[str]:
		path = self.tmp / name
		return path.read_text().splitlines() if path.exists() else []

	def dispatched(self) -> list[str]:
		return [line.split("pr_number=")[1].split()[0] for line in self.lines("dispatches.log")]

	def _three(self) -> tuple[list[dict], list[dict]]:
		prs = [_rest_pr(10), _rest_pr(11), _rest_pr(12)]
		nodes = [_node(10, closing=[(10, [])]), _node(11, closing=[(11, ["bug"])]), _node(12, closing=[(12, ["ai:priority"])])]
		return prs, nodes

	def test_priority_pr_is_dispatched_before_older_prs(self) -> None:
		prs, nodes = self._three()
		result = self.run_sweep(prs, nodes)
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertEqual(self.dispatched(), ["12", "10", "11"])
		self.assertIn("PRIORITY_LANE pr=12 outcome=first reason=verified_label surface=sweep", result.stdout)
		self.assertIn("priority=1", result.stderr)
		self.assertIn("skipped_priority_lane=0", result.stdout)
		snapshot = json.loads((self.tmp / "ci-cancelled-pr-snapshot.json").read_text())
		self.assertEqual([(row["number"], row["priority_lane"]) for row in snapshot], [(12, True), (10, False), (11, False)])
		self.assertTrue(all("updated_at" in row for row in snapshot))
		# No priority run is queued: one queued-runs read, no hold.
		self.assertEqual(len(self.lines("queued.log")), 1)
		self.assertIn("PRIORITY_LANE_HOLD outcome=none", result.stderr)

	def test_unverified_claims_give_no_priority(self) -> None:
		prs = [_rest_pr(13), _rest_pr(14), _rest_pr(15), _rest_pr(16),
			_rest_pr(17, title="ai:priority please", body="Fixes #17 ai:priority", labels=["ai:priority"])]
		nodes = [
			_node(13),  # no closing reference
			_node(14, closing=[(99, ["ai:priority"])]),  # label on a different issue
			_node(15, cross_repo=True, closing=[(15, ["ai:priority"])]),  # fork head
			_node(16, gh_head_ref="ai/issue-99", closing=[(16, ["ai:priority"])]),  # headRefName mismatch
			_node(17, closing=[(17, [])]),  # title, body and REST PR label only; GraphQL labels absent
		]
		result = self.run_sweep(prs, nodes)
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertEqual(self.dispatched(), ["13", "14", "15", "16", "17"])
		self.assertNotIn("PRIORITY_LANE pr=", result.stdout)
		self.assertEqual(self.lines("queued.log"), [])

	def test_queued_priority_run_defers_other_prs(self) -> None:
		for title in ("Internal: AI Review & Autofix [pr:12]", "Security Audit (PR #12)", "CI [pr:12]", "CI [pr:12] [final]"):
			with self.subTest(title=title):
				for name in ("dispatches.log", "queued.log"):
					(self.tmp / name).unlink(missing_ok=True)
				prs, nodes = self._three()
				result = self.run_sweep(prs, nodes, queued=[_queued_run(title, 30 * 60)])
				self.assertEqual(result.returncode, 0, result.stderr)
				self.assertEqual(self.dispatched(), ["12"])
				self.assertIn("PRIORITY_LANE_HOLD outcome=active pr=12 age_min=30", result.stderr)
				self.assertIn("PRIORITY_LANE pr=10 outcome=deferred reason=priority_run_queued surface=sweep", result.stdout)
				self.assertIn("skipped_priority_lane=2", result.stdout)
				self.assertIn("hold=true\npriority=12\n", (self.tmp / "priority-lane-hold.txt").read_text())

	def test_runs_that_must_not_start_the_hold(self) -> None:
		cases = {
			"too_recent": _queued_run("Internal: AI Review & Autofix [pr:12]", 5 * 60),
			"wedged": _queued_run("Internal: AI Review & Autofix [pr:12]", 30 * 3600),
			"push_event": _queued_run("CI [pr:12]", 30 * 60, event="push"),
			"branch_review": _queued_run("Internal: AI Review & Autofix [pr:12]", 30 * 60, head_branch="ai/issue-12"),
			"other_pr": _queued_run("Internal: AI Review & Autofix [pr:10]", 30 * 60),
		}
		for name, run in cases.items():
			with self.subTest(case=name):
				(self.tmp / "dispatches.log").unlink(missing_ok=True)
				prs, nodes = self._three()
				result = self.run_sweep(prs, nodes, queued=[run])
				self.assertEqual(result.returncode, 0, result.stderr)
				self.assertEqual(self.dispatched(), ["12", "10", "11"])
				self.assertIn("skipped_priority_lane=0", result.stdout)

	def test_pr_held_past_the_cap_is_dispatched(self) -> None:
		# The cap counts from the hold start (queued run created_at + wait),
		# not from updated_at: a stale PR is still held when the hold begins.
		prs = [_rest_pr(10, updated_at="2020-01-01T00:00:00Z"), _rest_pr(11, updated_at=""), _rest_pr(12)]
		_, nodes = self._three()
		result = self.run_sweep(prs, nodes, queued=[_queued_run("CI [pr:12]", 30 * 60)])
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertEqual(self.dispatched(), ["12"])
		self.assertIn("PRIORITY_LANE pr=10 outcome=deferred reason=priority_run_queued surface=sweep", result.stdout)
		self.assertIn("PRIORITY_LANE pr=11 outcome=deferred reason=priority_run_queued surface=sweep", result.stdout)
		self.assertRegex((self.tmp / "priority-lane-hold.txt").read_text(), r"since=[1-9][0-9]*\n")
		# Hold started more than PRIORITY_LANE_MAX_DEFER_MINUTES ago: released.
		(self.tmp / "dispatches.log").unlink(missing_ok=True)
		result = self.run_sweep(prs, nodes, queued=[_queued_run("CI [pr:12]", 140 * 60)])
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertEqual(self.dispatched(), ["12", "10", "11"])
		self.assertIn("PRIORITY_LANE pr=10 outcome=released reason=max_defer surface=sweep", result.stdout)
		self.assertIn("PRIORITY_LANE pr=11 outcome=released reason=max_defer surface=sweep", result.stdout)

	def test_failed_queue_read_holds_nothing(self) -> None:
		prs, nodes = self._three()
		result = self.run_sweep(prs, nodes, queued=[_queued_run("CI [pr:12]", 30 * 60)], flags=("queued_fails",))
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertEqual(self.dispatched(), ["12", "10", "11"])
		self.assertIn("PRIORITY_LANE_HOLD outcome=read_failed", result.stderr)

	def test_failed_graphql_read_keeps_the_order(self) -> None:
		prs, nodes = self._three()
		result = self.run_sweep(prs, nodes, queued=[_queued_run("CI [pr:12]", 30 * 60)], flags=("graphql_fails",))
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertEqual(self.dispatched(), ["10", "11", "12"])
		self.assertEqual(self.lines("queued.log"), [])

	def test_lane_off_restores_the_previous_query_and_order(self) -> None:
		prs, nodes = self._three()
		result = self.run_sweep(prs, nodes, queued=[_queued_run("CI [pr:12]", 30 * 60)], PRIORITY_LANE_ENABLED="off")
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertEqual(self.dispatched(), ["10", "11", "12"])
		self.assertEqual(self.lines("queued.log"), [])
		self.assertNotIn("PRIORITY_LANE pr=", result.stdout)
		query = json.loads(self.lines("graphql.log")[0])
		expected = subprocess.run(["bash", "-c", f'source {str(HEAD_GATE)!r}; printf "%s" "$REVIEW_SWEEP_HEAD_GATE_QUERY"'],
			capture_output=True, text=True, check=True).stdout
		self.assertEqual(query, expected)
		self.assertNotIn("closingIssuesReferences", query)
		snapshot = json.loads((self.tmp / "ci-cancelled-pr-snapshot.json").read_text())
		self.assertTrue(all("priority_lane" not in row for row in snapshot))

	def test_label_is_created_only_when_missing(self) -> None:
		prs, nodes = self._three()
		self.run_sweep(prs, nodes, label_present=True)
		self.assertEqual(self.lines("labels.log"), [])
		result = self.run_sweep(prs, nodes, label_present=False)
		self.assertEqual(result.returncode, 0, result.stderr)
		labels = self.lines("labels.log")
		self.assertEqual(len(labels), 1)
		self.assertIn("label create ai:priority --repo o/r", labels[0])
		self.assertIn("PRIORITY_LANE_LABEL outcome=created label=ai:priority", result.stderr)

	FM_REF = "auto/forward-merge-stable-48669855322-1"

	def test_forward_merge_pr_is_dispatched_first(self) -> None:
		# Issue #11108: a same-repository forward merge from stable ranks first,
		# as it does in the merge-lease queue, with no closing issue.
		cases = {
			"same_repo": ({}, False, True),
			"fork_head": ({}, True, False),
			"prefixes_off": ({"MERGE_LEASE_PRIORITY_HEAD_PREFIXES": "none"}, False, False),
			# Label priority off: the lease still ranks the head first, so the lane does.
			"labels_off": ({"MERGE_TRAIN_PRIORITY_LABELS": "none"}, False, True),
		}
		for name, (env, cross_repo, first) in cases.items():
			with self.subTest(case=name):
				(self.tmp / "dispatches.log").unlink(missing_ok=True)
				prs = [_rest_pr(10), _rest_pr(11), _rest_pr(13, head_ref=self.FM_REF)]
				nodes = [_node(10, closing=[(10, [])]), _node(11, closing=[(11, ["bug"])]),
					_node(13, gh_head_ref=self.FM_REF, cross_repo=cross_repo, closing=[])]
				result = self.run_sweep(prs, nodes, **env)
				self.assertEqual(result.returncode, 0, result.stderr)
				if first:
					self.assertEqual(self.dispatched(), ["13", "10", "11"])
					self.assertIn("PRIORITY_LANE pr=13 outcome=first reason=verified_label surface=sweep", result.stdout)
					self.assertIn("priority=1", result.stderr)
				else:
					self.assertEqual(self.dispatched(), ["10", "11", "13"])
					self.assertNotIn("PRIORITY_LANE pr=13 outcome=first", result.stdout)
					self.assertIn("priority=0", result.stderr)

	def test_queued_forward_merge_review_holds_other_prs(self) -> None:
		prs = [_rest_pr(10), _rest_pr(11), _rest_pr(13, head_ref=self.FM_REF)]
		nodes = [_node(10, closing=[(10, [])]), _node(11, closing=[(11, ["bug"])]),
			_node(13, gh_head_ref=self.FM_REF, closing=[])]
		result = self.run_sweep(prs, nodes, queued=[_queued_run("Internal: AI Review & Autofix [pr:13]", 30 * 60)])
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertEqual(self.dispatched(), ["13"])
		self.assertIn("PRIORITY_LANE_HOLD outcome=active pr=13 age_min=30", result.stderr)
		self.assertIn("PRIORITY_LANE pr=10 outcome=deferred reason=priority_run_queued surface=sweep", result.stdout)
		self.assertIn("PRIORITY_LANE pr=11 outcome=deferred reason=priority_run_queued surface=sweep", result.stdout)
		self.assertIn("hold=true\npriority=13\n", (self.tmp / "priority-lane-hold.txt").read_text())

	# -- A priority label on the PR itself (issue #11757) --

	OWN_REF = "ai/validation-refresh-light-clone"

	def test_pr_label_priority_is_dispatched_first(self) -> None:
		cases = {"same_repo": (False, True), "fork_head": (True, False)}
		for name, (cross_repo, first) in cases.items():
			with self.subTest(case=name):
				(self.tmp / "dispatches.log").unlink(missing_ok=True)
				prs = [_rest_pr(10), _rest_pr(11), _rest_pr(20, head_ref=self.OWN_REF, labels=["ai:priority"])]
				nodes = [_node(10, closing=[(10, [])]), _node(11, closing=[(11, ["bug"])]),
					_node(20, gh_head_ref=self.OWN_REF, cross_repo=cross_repo, closing=[], labels=["ai:priority"])]
				result = self.run_sweep(prs, nodes)
				self.assertEqual(result.returncode, 0, result.stderr)
				if first:
					self.assertEqual(self.dispatched(), ["20", "10", "11"])
					self.assertIn("PRIORITY_LANE pr=20 outcome=first reason=verified_label surface=sweep", result.stdout)
					self.assertIn("priority=1", result.stderr)
				else:
					self.assertEqual(self.dispatched(), ["10", "11", "20"])
					self.assertNotIn("PRIORITY_LANE pr=20 outcome=first", result.stdout)
					self.assertIn("priority=0", result.stderr)

	def test_pr_label_priority_is_not_deferred_during_a_hold(self) -> None:
		prs = [_rest_pr(10), _rest_pr(12), _rest_pr(20, head_ref=self.OWN_REF)]
		nodes = [_node(10, closing=[(10, [])]), _node(12, closing=[(12, ["ai:priority"])]),
			_node(20, gh_head_ref=self.OWN_REF, closing=[], labels=["bug", "ai:priority"])]
		result = self.run_sweep(prs, nodes, queued=[_queued_run("CI [pr:12]", 30 * 60)])
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertEqual(sorted(self.dispatched()), ["12", "20"])
		self.assertIn("PRIORITY_LANE_HOLD outcome=active pr=12 age_min=30", result.stderr)
		self.assertIn("PRIORITY_LANE pr=10 outcome=deferred reason=priority_run_queued surface=sweep", result.stdout)
		self.assertNotIn("PRIORITY_LANE pr=20 outcome=deferred", result.stdout)
		self.assertIn("skipped_priority_lane=1", result.stdout)

	def test_priority_query_reads_the_pr_labels(self) -> None:
		out = subprocess.run(["bash", "-c", f'source {str(HEAD_GATE)!r}; printf "%s\\n--\\n%s" '
			'"$REVIEW_SWEEP_HEAD_GATE_PRIORITY_QUERY" "$REVIEW_SWEEP_HEAD_GATE_QUERY"'],
			capture_output=True, text=True, check=True).stdout
		prio, plain = out.split("\n--\n")
		self.assertIn("\n        labels(first: 50) { nodes { name } }\n", prio)
		self.assertNotIn("\n        labels(first: 50)", plain)

	def test_workflow_wires_the_settings(self) -> None:
		text = SWEEP_WF.read_text(encoding="utf-8")
		step = text[text.index("- name: Enumerate open PRs and dispatch internal-review.yml"):]
		step = step[:step.index("\n      - name:")]
		for line in ("MERGE_TRAIN_PRIORITY_LABELS: ${{ vars.MERGE_TRAIN_PRIORITY_LABELS || 'ai:workflow-heal,ai:security,ai:priority' }}",
				"PRIORITY_LANE_ENABLED: ${{ vars.PRIORITY_LANE_ENABLED || 'true' }}",
				"PRIORITY_LANE_WAIT_MINUTES: ${{ vars.PRIORITY_LANE_WAIT_MINUTES || '15' }}",
				"PRIORITY_LANE_MAX_DEFER_MINUTES: ${{ vars.PRIORITY_LANE_MAX_DEFER_MINUTES || '120' }}",
				LEASE_HOLDERS_SWITCH_LINE):
			self.assertIn(line, step)
		# Issue #11418: the final-CI sweep reads the same switch.
		step = text[text.index("- name: Ensure the final CI run on reviewed PR heads"):]
		step = step[:step.index("\n      - name:")]
		self.assertIn(LEASE_HOLDERS_SWITCH_LINE, step)

	# -- Merge-lease holders as priority PRs (issue #11418) --

	def _plain(self) -> tuple[list[dict], list[dict]]:
		"""PRs 10/11/12, none with a priority label."""
		prs = [_rest_pr(10), _rest_pr(11), _rest_pr(12)]
		nodes = [_node(10, closing=[(10, [])]), _node(11, closing=[(11, ["bug"])]), _node(12, closing=[(12, [])])]
		return prs, nodes

	def hold_file(self) -> str:
		path = self.tmp / "priority-lane-hold.txt"
		return path.read_text() if path.exists() else ""

	def test_queued_lease_holder_run_defers_other_prs(self) -> None:
		for title in ("CI [pr:10] [final]", "Internal: AI Review & Autofix [pr:10]"):
			with self.subTest(title=title):
				(self.tmp / "dispatches.log").unlink(missing_ok=True)
				prs, nodes = self._plain()
				result = self.run_sweep(prs, nodes, queued=[_queued_run(title, 30 * 60)], lease=_record(10))
				self.assertEqual(result.returncode, 0, result.stderr)
				self.assertEqual(self.dispatched(), ["10"])
				self.assertIn("PRIORITY_LANE_HOLD outcome=active pr=10 age_min=30 holder=10", result.stderr)
				self.assertIn("PRIORITY_LANE pr=10 outcome=exempt reason=lease_holder surface=sweep", result.stdout)
				self.assertIn("PRIORITY_LANE pr=11 outcome=deferred reason=priority_run_queued surface=sweep", result.stdout)
				self.assertIn("PRIORITY_LANE pr=12 outcome=deferred reason=priority_run_queued surface=sweep", result.stdout)
				self.assertIn("skipped_priority_lane=2", result.stdout)
				self.assertRegex(self.hold_file(), r"^hold=true\npriority=-\nsince=[1-9][0-9]*\nholders=10\n$")
				# One lease read per tick: the ref and the record commit.
				self.assertEqual(len(self.lines("lease.log")), 2)

	def test_lease_holder_run_within_wait_holds_nothing(self) -> None:
		prs, nodes = self._plain()
		result = self.run_sweep(prs, nodes, queued=[_queued_run("CI [pr:10] [final]", 5 * 60)], lease=_record(10))
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertEqual(self.dispatched(), ["10", "11", "12"])
		self.assertIn("skipped_priority_lane=0", result.stdout)
		self.assertNotIn("PRIORITY_LANE pr=", result.stdout)
		self.assertIn("PRIORITY_LANE_HOLD outcome=none reason=no_queued_priority_run", result.stderr)
		self.assertEqual(self.hold_file(), "hold=false\npriority=-\nsince=-\nholders=10\n")
		# An expired or released lease has no live holder: nothing to hold for.
		cases = {"expired": _record(10, expires=int(time.time()) - 60), "released": _record(10, state="released")}
		for name, record in cases.items():
			with self.subTest(lease=name):
				(self.tmp / "dispatches.log").unlink(missing_ok=True)
				(self.tmp / "queued.log").unlink(missing_ok=True)
				result = self.run_sweep(prs, nodes, queued=[_queued_run("CI [pr:10] [final]", 30 * 60)], lease=record)
				self.assertEqual(result.returncode, 0, result.stderr)
				self.assertEqual(self.dispatched(), ["10", "11", "12"])
				self.assertIn("PRIORITY_LANE_HOLD outcome=none reason=no_priority_pr", result.stderr)
				self.assertNotIn("holders=", self.hold_file())
				self.assertEqual(self.lines("queued.log"), [])

	def _lane_lines(self, result: subprocess.CompletedProcess) -> list[str]:
		return [line for line in (result.stdout + result.stderr).splitlines()
			if line.startswith(("PRIORITY_LANE", "AUTOFIX_SWEEP_END"))]

	def test_lease_holder_switch_off_restores_previous_output(self) -> None:
		cases = {
			"label_priority_queued": (self._three, [_queued_run("CI [pr:12]", 30 * 60)]),
			"holder_queued": (self._plain, [_queued_run("CI [pr:10] [final]", 30 * 60)]),
		}
		for name, (build, queued) in cases.items():
			with self.subTest(case=name):
				prs, nodes = build()
				(self.tmp / "dispatches.log").unlink(missing_ok=True)
				(self.tmp / "calls.log").unlink(missing_ok=True)
				off = self.run_sweep(prs, nodes, queued=queued, lease=_record(10), PRIORITY_LANE_LEASE_HOLDERS_ENABLED="false")
				self.assertEqual(off.returncode, 0, off.stderr)
				off_hold, off_dispatched = self.hold_file(), self.dispatched()
				self.assertFalse(any("matching-refs" in line for line in self.lines("calls.log")))
				(self.tmp / "dispatches.log").unlink(missing_ok=True)
				before = self.run_sweep(prs, nodes, queued=queued)
				self.assertEqual(before.returncode, 0, before.stderr)
				self.assertEqual(off_hold, self.hold_file())
				self.assertEqual(off_dispatched, self.dispatched())
				self.assertEqual(self._lane_lines(off), self._lane_lines(before))
				self.assertNotIn("holder", "\n".join(self._lane_lines(off)))

	def test_priority_label_behaviour_unchanged_with_holder(self) -> None:
		prs, nodes = self._three()
		result = self.run_sweep(prs, nodes, queued=[_queued_run("CI [pr:12]", 30 * 60)], lease=_record(10))
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertEqual(self.dispatched(), ["12", "10"])
		active = [line for line in result.stderr.splitlines() if line.startswith("PRIORITY_LANE_HOLD outcome=active")]
		self.assertEqual(active, ["PRIORITY_LANE_HOLD outcome=active pr=12 age_min=30"])
		self.assertIn("PRIORITY_LANE pr=12 outcome=first reason=verified_label surface=sweep", result.stdout)
		self.assertIn("PRIORITY_LANE pr=10 outcome=exempt reason=lease_holder surface=sweep", result.stdout)
		self.assertIn("PRIORITY_LANE pr=11 outcome=deferred reason=priority_run_queued surface=sweep", result.stdout)
		self.assertIn("skipped_priority_lane=1", result.stdout)
		self.assertRegex(self.hold_file(), r"^hold=true\npriority=12\nsince=[1-9][0-9]*\nholders=10\n$")

	def test_failed_lease_read_keeps_label_priority(self) -> None:
		prs, nodes = self._three()
		result = self.run_sweep(prs, nodes, queued=[_queued_run("CI [pr:12]", 30 * 60)], lease=_record(10), flags=("lease_fails",))
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertEqual(self.dispatched(), ["12"])
		self.assertIn("PRIORITY_LANE_HOLD outcome=active pr=12 age_min=30 holders=read_failed", result.stderr)
		self.assertIn("PRIORITY_LANE pr=10 outcome=deferred reason=priority_run_queued surface=sweep", result.stdout)
		self.assertNotIn("holders=", self.hold_file())
		self.assertIn("hold=true\npriority=12\n", self.hold_file())


def _lib(body: str, **env: str) -> subprocess.CompletedProcess:
	full_env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "GITHUB_REPOSITORY": "o/r", **env}
	return subprocess.run(["bash", "-c", f"source {str(LIB)!r}\n{body}"], env=full_env, capture_output=True, text=True, check=False)


class LeaseHolderDecideTest(unittest.TestCase):
	"""Issue #11418: `holder` is exempt from the hold and silent without one."""

	def test_holder_token(self) -> None:
		res = _lib('_pr_priority_lane_decide sweep 5 holder true "$(date -u +%Y-%m-%dT%H:%M:%SZ)"; echo "rc=$?"')
		self.assertEqual(res.stdout.splitlines(), ["PRIORITY_LANE pr=5 outcome=exempt reason=lease_holder surface=sweep", "rc=0"])
		res = _lib('_pr_priority_lane_decide sweep 5 holder false ""; echo "rc=$?"')
		self.assertEqual(res.stdout.splitlines(), ["rc=0"])
		res = _lib('_pr_priority_lane_decide sweep 5 holder true ""; echo "rc=$?"', PRIORITY_LANE_MAX_DEFER_MINUTES="0")
		self.assertEqual(res.stdout.splitlines(), ["rc=0"])

	def test_lease_holders_helper_makes_no_call_when_off(self) -> None:
		for env in ({"PRIORITY_LANE_LEASE_HOLDERS_ENABLED": "false"}, {"MERGE_LEASE_ENABLED": "false"}):
			with self.subTest(env=env):
				res = _lib('gh() { echo CALLED >&2; return 1; }; _pr_priority_lane_lease_holders o/r main; echo "rc=$?"', **env)
				self.assertEqual(res.stdout.splitlines(), ["rc=0"])
				self.assertNotIn("CALLED", res.stderr)


@unittest.skipUnless(shutil.which("jq"), "jq is required")
class LeaseOrderInputTest(unittest.TestCase):
	ROWS = json.dumps([
		{"number": n, "draft": False, "head": {"ref": f"ai/issue-{n}", "sha": f"{n:040x}", "repo": {"full_name": "o/r"}},
			"labels": [{"name": "ai:merge-lease-wait"}] + ([{"name": "ai:security"}] if n == 9 else [])}
		for n in (5, 6, 9)
	])

	def test_order_key_is_unchanged_without_the_input(self) -> None:
		res = _lib('_merge_lease_order_key 5 "x" "ai/issue-5"; echo; _merge_lease_order_key 5 "x" "ai/issue-5" ""; echo;'
			' _merge_lease_order_key 5 "x" "ai/issue-5" 0; echo; _merge_lease_order_key 5 "x" "ai/issue-5" 1')
		self.assertEqual(res.stdout.split(), ["1000000000005", "1000000000005", "1000000000005", "0000000000005"])

	def test_priority_csv_moves_a_waiter_into_the_priority_group(self) -> None:
		body = ('_merge_lease_queue_first "$ROWS" "" "" "" "$P"; echo " ${MERGE_LEASE_QUEUE_PRS}";'
			' _merge_lease_queue_order "$ROWS" "" "" "$P"; echo')
		self.assertEqual(_lib(body, ROWS=self.ROWS, P="").stdout.split(), ["9", "9,5,6", "9,5,6"])
		self.assertEqual(_lib(body, ROWS=self.ROWS, P="6").stdout.split(), ["6", "6,9,5", "6,9,5"])
		# An input that is not a list of PR numbers is ignored.
		self.assertEqual(_lib(body, ROWS=self.ROWS, P="6;rm").stdout.split(), ["9", "9,5,6"] + ["9,5,6"])


FM = "auto/forward-merge-stable-1"
# Issue #11757: a same-repository head that is not `ai/issue-<M>`.
OWN = "ai/validation-refresh-light-clone"
LEASE_HOLDERS_SWITCH_LINE = "PRIORITY_LANE_LEASE_HOLDERS_ENABLED: ${{ vars.PRIORITY_LANE_LEASE_HOLDERS_ENABLED || 'true' }}"
LANE_LABELS = '["ai:priority","ai:security","ai:workflow-heal"]'


def _verified(row: dict, head_prefixes: str | None, **env: str) -> str:
	"""pr_priority_lane_verified on <row>: the 3-arity form with <head_prefixes>
	(a JSON array), the 2-arity form when it is None."""
	call = ("pr_priority_lane_verified($p; $w)" if head_prefixes is None
		else "pr_priority_lane_verified($p; $w; $hp)")
	res = _lib('printf "%s" "$ROW" | jq -c --arg p ai/issue- --argjson w "$W" --argjson hp "$HP"'
		f' "${{PR_PRIORITY_LANE_JQ_DEF}}"\' {call}\'', ROW=json.dumps(row), W=LANE_LABELS, HP=head_prefixes or "[]", **env)
	assert res.returncode == 0, res.stderr
	return res.stdout.strip()


@unittest.skipUnless(shutil.which("jq"), "jq is required")
class ForwardMergeLaneTest(unittest.TestCase):
	"""Issue #11108: the priority lane ranks a same-repository head that starts
	with a MERGE_LEASE_PRIORITY_HEAD_PREFIXES entry first, as the lease does."""

	HP = '["auto/forward-merge-stable-"]'

	def row(self, **over) -> dict:
		base = {"head_ref": FM, "gh_head_ref": FM, "cross_repo": False, "closing": []}
		base.update(over)
		return {k: v for k, v in base.items() if v is not ...}

	def test_verified_rules(self) -> None:
		cases = {
			"same_repo": (self.row(), self.HP, "true"),
			"fork": (self.row(cross_repo=True), self.HP, "false"),
			"cross_repo_null": (self.row(cross_repo=None), self.HP, "null"),
			"cross_repo_missing": (self.row(cross_repo=...), self.HP, "null"),
			"gh_head_ref_mismatch": (self.row(gh_head_ref="auto/forward-merge-stable-2"), self.HP, "null"),
			"gh_head_ref_null": (self.row(gh_head_ref=None), self.HP, "null"),
			"no_prefixes": (self.row(), "[]", "false"),
			"two_arity": (self.row(), None, "false"),
			"closing_null_still_true": (self.row(closing=None), self.HP, "true"),
			"other_ref": (self.row(head_ref="feature/5", gh_head_ref="feature/5"), self.HP, "false"),
			"linked_issue_priority": (self.row(head_ref="ai/issue-5", gh_head_ref="ai/issue-5",
				closing=[{"number": 5, "labels": ["ai:priority"]}]), self.HP, "true"),
			"linked_issue_plain": (self.row(head_ref="ai/issue-5", gh_head_ref="ai/issue-5",
				closing=[{"number": 5, "labels": ["bug"]}]), self.HP, "false"),
			"empty_prefix_entry": (self.row(head_ref="feature/5", gh_head_ref="feature/5"), '["", 7]', "false"),
		}
		for name, (row, hp, expected) in cases.items():
			with self.subTest(case=name):
				self.assertEqual(_verified(row, hp), expected)

	def _settings(self, value: str | None) -> list:
		env = {} if value is None else {"MERGE_LEASE_PRIORITY_HEAD_PREFIXES": value}
		res = _lib('_pr_priority_lane_settings; printf "%s" "$PRIORITY_LANE_HEAD_PREFIXES_JSON"', **env)
		self.assertEqual(res.returncode, 0, res.stderr)
		return json.loads(res.stdout)

	def test_settings_read_the_lease_prefixes(self) -> None:
		self.assertEqual(self._settings(None), ["auto/forward-merge-stable-"])
		for off in ("none", "OFF", ""):
			with self.subTest(value=off):
				self.assertEqual(self._settings(off), [])
		self.assertEqual(self._settings(" release/ , auto/forward-merge-stable- "), ["release/", "auto/forward-merge-stable-"])

	def test_lane_agrees_with_the_lease_order_key(self) -> None:
		envs = {"default": None, "custom": "release/", "off": "none"}
		for env_name, value in envs.items():
			env = {} if value is None else {"MERGE_LEASE_PRIORITY_HEAD_PREFIXES": value}
			res = _lib('_pr_priority_lane_settings; printf "%s" "$PRIORITY_LANE_HEAD_PREFIXES_JSON"', **env)
			hp = res.stdout
			for ref in (FM, "release/x", "feature/5"):
				with self.subTest(env=env_name, ref=ref):
					key = _lib(f"_merge_lease_order_key 12 '' {ref!r}", **env).stdout
					lane = _verified({"head_ref": ref, "gh_head_ref": ref, "cross_repo": False, "closing": []}, hp, **env)
					self.assertEqual(key.startswith("0"), lane == "true", (key, lane))


@unittest.skipUnless(shutil.which("jq"), "jq is required")
class ParityTest(unittest.TestCase):
	"""PR_PRIORITY_LANE_JQ_DEF (the sweep) and _mt_pr_is_priority (the merge
	train) must give the same answer on the same metadata."""

	CASES = [
		("ai/issue-5", "ai/issue-5", [(5, ["ai:priority"])], True),
		("ai/issue-5", "ai/issue-5", [(5, ["ai:security", "bug"])], True),
		("ai/issue-5", "ai/issue-5", [(5, ["bug"])], False),
		("ai/issue-5", "ai/issue-5", [(6, ["ai:priority"])], False),
		("ai/issue-5", "ai/issue-5", [], False),
		("ai/issue-5", "ai/issue-6", [(5, ["ai:priority"])], False),
		("feature/5", "feature/5", [(5, ["ai:priority"])], False),
		("ai/issue-0", "ai/issue-0", [(0, ["ai:priority"])], False),
	]

	def test_both_rule_sets_agree(self) -> None:
		h = _Harness({})
		for head, gh_head, closing, expected in self.CASES:
			with self.subTest(head=head, gh_head=gh_head, closing=closing):
				meta = json.dumps({"head_ref": gh_head, "created_at": "", "closing": [{"number": n, "labels": names} for n, names in closing], "timeline": None})
				res = h.train_fn('_MT_META_CACHE[5]="$META"; _mt_pr_is_priority 5 "$HEAD_REF"; echo "rc=$?"',
					{"META": meta, "HEAD_REF": head})
				train = "rc=0" in res.stdout
				row = json.dumps({"head_ref": head, "gh_head_ref": gh_head, "cross_repo": False,
					"closing": [{"number": n, "labels": names} for n, names in closing]})
				res = _lib('printf "%s" "$ROW" | jq -r --arg p ai/issue- --argjson w \'["ai:priority","ai:security","ai:workflow-heal"]\''
					' "${PR_PRIORITY_LANE_JQ_DEF}"\' pr_priority_lane_verified($p; $w) == true\'', ROW=row)
				sweep = res.stdout.strip() == "true"
				self.assertEqual((train, sweep), (expected, expected), res.stderr)

	# Issue #11757: (listed head, GitHub headRefName, cross_repo, PR labels,
	# closing, expected tri-state). rc 0/1/2 of _mt_pr_is_priority map to
	# true/false/null. The `ai/issue-<M>` rows with an unknown fork state or a
	# headRefName mismatch stay null even when issue M carries a wanted label.
	OWN_CASES = [
		(OWN, OWN, False, ["ai:priority"], [], "true"),
		(OWN, OWN, False, ["bug", "ai:security"], [], "true"),
		(OWN, OWN, True, ["ai:priority"], [], "false"),
		(OWN, OWN, None, ["ai:priority"], [], "null"),
		(OWN, "ai/other", False, ["ai:priority"], [], "null"),
		(OWN, OWN, False, None, [], "false"),
		(OWN, OWN, False, ["bug"], [], "false"),
		("ai/issue-5", "ai/issue-5", False, ["ai:priority"], [(5, [])], "true"),
		("ai/issue-5", "ai/issue-5", False, ["bug"], [(5, ["ai:priority"])], "true"),
		("ai/issue-5", "ai/issue-5", False, None, [(5, [])], "false"),
		("ai/issue-5", "ai/issue-5", None, ["ai:priority"], [(5, ["ai:priority"])], "null"),
		("ai/issue-5", "ai/issue-5", True, ["ai:priority"], [(5, ["ai:priority"])], "false"),
		("ai/issue-5", "ai/issue-6", False, ["ai:priority"], [(5, ["ai:priority"])], "null"),
		# A fork head with only the linked issue's wanted label: false in both.
		("ai/issue-5", "ai/issue-5", True, None, [(5, ["ai:priority"])], "false"),
		("ai/issue-5", "ai/issue-5", True, ["bug"], [(5, ["ai:priority"])], "false"),
	]

	def test_own_label_tri_state_parity(self) -> None:
		h = _Harness({})
		tri = {0: "true", 1: "false", 2: "null"}
		for head, gh_head, cross_repo, pr_labels, closing, expected in self.OWN_CASES:
			with self.subTest(head=head, gh_head=gh_head, cross_repo=cross_repo, pr_labels=pr_labels):
				closing_json = [{"number": n, "labels": names} for n, names in closing]
				meta = json.dumps({"head_ref": gh_head, "created_at": "", "closing": closing_json, "timeline": None,
					"cross_repo": cross_repo, "pr_labels": pr_labels})
				res = h.train_fn('_MT_META_CACHE[5]="$META"; _mt_pr_is_priority 5 "$HEAD_REF"; echo "rc=$?"',
					{"META": meta, "HEAD_REF": head})
				rc = int(res.stdout.strip().splitlines()[-1].split("=")[1])
				row = {"head_ref": head, "gh_head_ref": gh_head, "cross_repo": cross_repo, "closing": closing_json,
					"pr_labels": pr_labels}
				self.assertEqual((tri[rc], _verified(row, None)), (expected, expected), res.stderr)


@unittest.skipUnless(shutil.which("jq"), "jq is required")
class PrLabelLaneTest(unittest.TestCase):
	"""Issue #11757: a priority label on the PR itself counts for a
	same-repository head whose GitHub headRefName equals the listed head."""

	def row(self, **over) -> dict:
		base = {"head_ref": OWN, "gh_head_ref": OWN, "cross_repo": False, "closing": [], "pr_labels": ["ai:priority"]}
		base.update(over)
		return {k: v for k, v in base.items() if v is not ...}

	def test_verified_rules(self) -> None:
		cases = {
			"same_repo": (self.row(), "true"),
			"fork": (self.row(cross_repo=True), "false"),
			"cross_repo_null": (self.row(cross_repo=None), "null"),
			"cross_repo_missing": (self.row(cross_repo=...), "null"),
			"gh_head_ref_mismatch": (self.row(gh_head_ref="ai/other"), "null"),
			"gh_head_ref_null": (self.row(gh_head_ref=None), "null"),
			"empty_head": (self.row(head_ref="", gh_head_ref=""), "false"),
			"labels_null": (self.row(pr_labels=None), "false"),
			"labels_missing": (self.row(pr_labels=...), "false"),
			"labels_other": (self.row(pr_labels=["bug"]), "false"),
			"labels_not_strings": (self.row(pr_labels=[{"name": "ai:priority"}, 7]), "false"),
			"issue_head_own_label": (self.row(head_ref="ai/issue-5", gh_head_ref="ai/issue-5",
				closing=[{"number": 5, "labels": []}]), "true"),
			"issue_head_own_label_unknown_fork": (self.row(head_ref="ai/issue-5", gh_head_ref="ai/issue-5", cross_repo=None,
				closing=[{"number": 5, "labels": []}]), "null"),
			"issue_head_own_label_fork": (self.row(head_ref="ai/issue-5", gh_head_ref="ai/issue-5", cross_repo=True,
				closing=[{"number": 5, "labels": ["ai:priority"]}]), "false"),
			"issue_head_linked_label_only": (self.row(head_ref="ai/issue-5", gh_head_ref="ai/issue-5", pr_labels=None,
				closing=[{"number": 5, "labels": ["ai:priority"]}]), "true"),
		}
		for name, (row, expected) in cases.items():
			for hp in (None, '["auto/forward-merge-stable-"]'):
				with self.subTest(case=name, arity=2 if hp is None else 3):
					self.assertEqual(_verified(row, hp), expected)


def _rows(pulls: list[dict], labels: dict[str, list[str]], updated: dict[int, str]) -> str:
	return "\n".join(json.dumps({"number": p["number"], "head": p["head"]["ref"], "head_repo": p["head"]["repo"]["full_name"],
		"head_sha": p["head"]["sha"], "base": p["base"]["ref"], "draft": False, "labels": labels.get(str(p["number"]), []),
		"updated_at": updated.get(p["number"], _iso(60)), "title": ""}) for p in pulls)


def _meta_graphql(priority: dict[int, tuple[int, list[str]]], pulls: list[dict],
		own_labels: dict[int, list[str]] | None = None) -> dict:
	repo = {}
	for p in pulls:
		n = p["number"]
		closing_num, closing_labels = priority.get(n, (n, []))
		# Issue #11757: isCrossRepository and the PR's own labels.
		own = {} if own_labels is None or n not in own_labels else {"labels": {"nodes": [{"name": x} for x in own_labels[n]]}}
		repo[f"p{n}"] = {**own, "number": n, "headRefName": p["head"]["ref"], "createdAt": "2026-11-17T00:00:00Z",
			"isCrossRepository": p["head"]["repo"]["full_name"] != "owner/repo",
			"closingIssuesReferences": {"nodes": [{"number": closing_num, "labels": {"nodes": [{"name": name} for name in closing_labels]}}]}}
	return {"data": {"repository": repo}}


@unittest.skipUnless(shutil.which("jq"), "jq is required")
class LeaseTickPriorityLaneTest(unittest.TestCase):
	def _tick(self, pulls: list[dict], labels: dict[str, list[str]], priority: dict[int, tuple[int, list[str]]],
			*, active_runs: list[dict] | None = None, updated: dict[int, str] | None = None, env: dict[str, str] | None = None,
			own_labels: dict[int, list[str]] | None = None):
		st = {"pulls": pulls, "labels": labels, "files": {str(p["number"]): ["shared.py"] for p in pulls}, "closed": [4],
			"graphql": _meta_graphql(priority, pulls, own_labels), "active_runs": active_runs or []}
		_seed_lease(st, _record(4))
		_gates_ok(st, *[p["number"] for p in pulls])
		h = _Harness(st)
		res = h.train_fn('_mt_merge_lease_tick "${PRS_JSONL}" ""', {"PRS_JSONL": _rows(pulls, labels, updated or {}), **(env or {})})
		return h, res.stdout + res.stderr

	def test_verified_linked_issue_priority_is_granted_before_a_lower_number(self) -> None:
		pulls = [_pull(5), _pull(6)]
		labels = {"5": ["ai:merge-lease-wait"], "6": ["ai:merge-lease-wait"]}
		h, out = self._tick(pulls, labels, {6: (6, ["ai:priority"])})
		self.assertIn("MERGE_LEASE pr=6 base=main mode=tick outcome=granted", out)
		self.assertIn("pr=6", h.record())
		# Issue #10980: the linked-issue source is logged once, with no label write.
		self.assertEqual(out.count("MERGE_LEASE_PRIORITY pr=6 source=linked_issue outcome=already"), 1, out)
		self.assertNotIn("MERGE_LEASE_PRIORITY pr=5", out)
		self.assertNotIn("ai:security", h.state["labels"].get("6", []))

	def test_verified_priority_pr_that_does_not_wait_logs_no_lease_priority(self) -> None:
		# Issue #10980: only a waiting PR gets the MERGE_LEASE_PRIORITY line.
		pulls = [_pull(5), _pull(6)]
		labels = {"5": ["ai:merge-lease-wait"]}
		h, out = self._tick(pulls, labels, {6: (6, ["ai:priority"])})
		self.assertNotIn("MERGE_LEASE_PRIORITY", out)
		self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=granted", out)

	def test_unverified_claims_and_the_switch_keep_the_number_order(self) -> None:
		cases = {
			"label_on_other_issue": ([_pull(5), _pull(6)], {6: (9, ["ai:priority"])}, {}),
			"no_priority_label": ([_pull(5), _pull(6)], {6: (6, ["bug"])}, {}),
			"fork_head": ([_pull(5), {**_pull(6), "head": {**_pull(6)["head"], "repo": {"full_name": "fork/repo"}}}],
				{6: (6, ["ai:priority"])}, {}),
			"lane_off": ([_pull(5), _pull(6)], {6: (6, ["ai:priority"])}, {"PRIORITY_LANE_ENABLED": "false"}),
		}
		for name, (pulls, priority, env) in cases.items():
			with self.subTest(case=name):
				labels = {"5": ["ai:merge-lease-wait"], "6": ["ai:merge-lease-wait"]}
				h, out = self._tick(pulls, labels, priority, env=env)
				self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=granted", out)

	def _queued_review(self, pr: int, seconds_ago: int) -> dict:
		title = f"Internal: AI Review & Autofix [pr:{pr}]"
		return {"id": 77, "event": "workflow_dispatch", "status": "queued", "display_title": title, "name": title,
			"head_branch": "main", "head_sha": "9" * 40, "created_at": _iso(seconds_ago),
			"path": ".github/workflows/internal-review.yml"}

	def test_hold_leaves_the_lease_free_and_the_waiter_labelled(self) -> None:
		pulls = [_pull(5), _pull(6)]
		labels = {"5": ["ai:merge-lease-wait"]}
		h, out = self._tick(pulls, labels, {6: (6, ["ai:priority"])}, active_runs=[self._queued_review(6, 30 * 60)])
		self.assertIn("PRIORITY_LANE_HOLD outcome=active pr=6", out)
		self.assertIn("PRIORITY_LANE pr=5 outcome=deferred reason=priority_run_queued surface=lease", out)
		self.assertNotIn("outcome=granted", out)
		self.assertNotIn("outcome=no_waiter", out)
		self.assertIn("ai:merge-lease-wait", h.state["labels"]["5"])
		self.assertNotIn("dispatched", h.state)

	def test_pr_label_waiter_is_not_deferred_during_a_hold(self) -> None:
		# Issue #11757: a same-repository `ai/<slug>` waiter that carries
		# ai:priority itself joins the lane: not deferred while PR 6 holds.
		own_ref = "ai/validation-refresh-light-clone"
		pulls = [_pull(5), _pull(6), _pull(7, head_ref=own_ref)]
		labels = {"5": ["ai:merge-lease-wait"], "7": ["ai:merge-lease-wait", "ai:priority"]}
		h, out = self._tick(pulls, labels, {6: (6, ["ai:priority"])}, active_runs=[self._queued_review(6, 30 * 60)],
			own_labels={7: ["ai:priority"]})
		self.assertIn("PRIORITY_LANE_HOLD outcome=active pr=6", out)
		self.assertIn("PRIORITY_LANE pr=5 outcome=deferred reason=priority_run_queued surface=lease", out)
		self.assertNotIn("PRIORITY_LANE pr=7 outcome=deferred", out)
		self.assertNotIn("MERGE_LEASE_PRIORITY pr=7", out)
		self.assertIn("MERGE_LEASE pr=7 base=main mode=tick outcome=granted", out)

	def test_pr_label_missing_from_github_labels_is_deferred(self) -> None:
		# The fork and unknown-state rules are covered by ParityTest.OWN_CASES
		# and PrLabelLaneTest; this checks the lease surface for a REST label
		# that GitHub's GraphQL labels do not confirm.
		own_ref = "ai/validation-refresh-light-clone"
		pulls = [_pull(5), _pull(6), _pull(7, head_ref=own_ref)]
		labels = {"5": ["ai:merge-lease-wait"], "7": ["ai:merge-lease-wait", "ai:priority"]}
		# GitHub's labels on PR 7 do not carry the priority label: no priority.
		h, out = self._tick(pulls, labels, {6: (6, ["ai:priority"])}, active_runs=[self._queued_review(6, 30 * 60)],
			own_labels={7: ["bug"]})
		self.assertIn("PRIORITY_LANE pr=7 outcome=deferred reason=priority_run_queued surface=lease", out)
		self.assertNotIn("outcome=granted", out)

	def test_linked_issue_pr_with_its_own_label_keeps_the_linked_issue_line(self) -> None:
		# Issue #11757 review: an `ai/issue-<M>` waiter whose linked issue and
		# PR both carry ai:priority still logs source=linked_issue, as before;
		# a PR whose priority comes only from its own label does not.
		pulls = [_pull(5), _pull(6), _pull(7, head_ref="ai/validation-refresh-light-clone")]
		labels = {"5": ["ai:merge-lease-wait"], "6": ["ai:merge-lease-wait", "ai:priority"],
			"7": ["ai:merge-lease-wait", "ai:priority"]}
		h, out = self._tick(pulls, labels, {6: (6, ["ai:priority"])},
			own_labels={6: ["ai:priority"], 7: ["ai:priority"]})
		self.assertEqual(out.count("MERGE_LEASE_PRIORITY pr=6 source=linked_issue outcome=already"), 1, out)
		self.assertNotIn("MERGE_LEASE_PRIORITY pr=7 source=linked_issue", out)

	def test_hold_releases_a_waiter_past_the_cap_and_ignores_wedged_runs(self) -> None:
		pulls = [_pull(5), _pull(6)]
		labels = {"5": ["ai:merge-lease-wait"]}
		# A stale updated_at alone does not release the waiter: the cap counts
		# from the hold start.
		h, out = self._tick(pulls, labels, {6: (6, ["ai:priority"])}, active_runs=[self._queued_review(6, 30 * 60)],
			updated={5: "2020-01-01T00:00:00Z"})
		self.assertIn("PRIORITY_LANE pr=5 outcome=deferred reason=priority_run_queued surface=lease", out)
		self.assertNotIn("outcome=granted", out)
		h, out = self._tick(pulls, labels, {6: (6, ["ai:priority"])}, active_runs=[self._queued_review(6, 140 * 60)])
		self.assertIn("PRIORITY_LANE pr=5 outcome=released reason=max_defer surface=lease", out)
		self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=granted", out)
		h, out = self._tick(pulls, labels, {6: (6, ["ai:priority"])}, active_runs=[self._queued_review(6, 30 * 3600)])
		self.assertNotIn("outcome=deferred", out)
		self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=granted", out)

	def test_poll_and_close_release_steps_pass_the_settings(self) -> None:
		for name in ("orchestrate_poll.yml", "cancel_on_pr_close.yml"):
			text = (REPO_ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
			at = text.index("PRIORITY_LANE_ENABLED:")
			end = text.find("\n      - name:", at)
			step = text[text.rindex("- name:", 0, at):end if end != -1 else len(text)]
			with self.subTest(workflow=name):
				self.assertIn("review_merge_train.sh release", step)
				for line in ("PRIORITY_LANE_ENABLED: ${{ vars.PRIORITY_LANE_ENABLED || 'true' }}",
						"PRIORITY_LANE_WAIT_MINUTES: ${{ vars.PRIORITY_LANE_WAIT_MINUTES || '15' }}",
						"PRIORITY_LANE_MAX_DEFER_MINUTES: ${{ vars.PRIORITY_LANE_MAX_DEFER_MINUTES || '120' }}",
						"MERGE_TRAIN_PRIORITY_LABELS: ${{ vars.MERGE_TRAIN_PRIORITY_LABELS || 'ai:workflow-heal,ai:security,ai:priority' }}"):
					self.assertIn(line, step)
		poll = (REPO_ROOT / ".github" / "workflows" / "orchestrate_poll.yml").read_text(encoding="utf-8")
		self.assertEqual(poll.count("PRIORITY_LANE_ENABLED:"), 1)


# ---------------------------------------------------------------------------
# Final-CI sweep: merge-lease holders in the hold file (issue #11418)

from test_review_final_ci import LANE_FIXTURES, _dispatched_prs, _lane_snapshot, _sweep, fake_gh  # noqa: E402,F401


def test_final_ci_sweep_exempts_lease_holders(fake_gh, tmp_path: Path) -> None:  # noqa: F811  (pytest fixture imported from test_review_final_ci)
	hold = tmp_path / "hold.txt"
	hold.write_text("hold=true\npriority=3\nholders=1\n", encoding="utf-8")
	result, calls = _sweep(fake_gh, tmp_path, _lane_snapshot(), LANE_FIXTURES, {"FINAL_CI_SWEEP_PRIORITY_LANE_FILE": str(hold)})
	assert sorted(_dispatched_prs(calls)) == ["1", "3"], result.stdout + result.stderr
	assert "PRIORITY_LANE pr=1 outcome=exempt reason=lease_holder surface=final_ci" in result.stdout
	assert "PRIORITY_LANE pr=2 outcome=deferred reason=priority_run_queued surface=final_ci" in result.stdout
	assert "deferred_priority_lane=1" in result.stdout
	# Switch off: the holder is deferred like any other head, as before.
	result, calls = _sweep(fake_gh, tmp_path, _lane_snapshot(), LANE_FIXTURES,
		{"FINAL_CI_SWEEP_PRIORITY_LANE_FILE": str(hold), "PRIORITY_LANE_LEASE_HOLDERS_ENABLED": "false"})
	assert _dispatched_prs(calls) == ["3"], result.stdout + result.stderr
	assert "PRIORITY_LANE pr=1 outcome=deferred reason=priority_run_queued surface=final_ci" in result.stdout
	assert "outcome=exempt" not in result.stdout


def test_final_ci_sweep_rejects_a_malformed_holders_line(fake_gh, tmp_path: Path) -> None:  # noqa: F811  (pytest fixture imported from test_review_final_ci)
	hold = tmp_path / "hold.txt"
	hold.write_text("hold=true\npriority=3\nholders=$(id)\n", encoding="utf-8")
	result, calls = _sweep(fake_gh, tmp_path, _lane_snapshot(), LANE_FIXTURES, {"FINAL_CI_SWEEP_PRIORITY_LANE_FILE": str(hold)})
	assert sorted(_dispatched_prs(calls)) == ["1", "2", "3"], result.stdout + result.stderr
	assert "outcome=deferred" not in result.stdout
	assert "outcome=exempt" not in result.stdout


if __name__ == "__main__":
	unittest.main()
