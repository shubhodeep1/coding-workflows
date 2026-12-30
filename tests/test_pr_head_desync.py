#!/usr/bin/env python3
"""PR head desync guard (issue #10385).

A review run pushed an autofix commit to PR #10123's branch, but GitHub never
moved the pull request's recorded head to it; 22 review rounds then ran on a
head that could not change. These tests cover:

- `gh_pr_head_wait` (scripts/gh_helpers.sh), the bounded live head re-read;
- the push step script's `AUTOFIX_PUSH_PR_HEAD` check, run end to end against
  a fake `git` and `gh`;
- `review_sweep_head_desync_check` / `review_sweep_head_desync_escalate`
  (scripts/review_sweep_round_cap.sh), the sweep's detect / resync / park path;
- the wiring and docs (workflow env lines, README, agents fragment).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from agents_doc import documents_section, fragment_or_agents_text  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
GH_HELPERS = REPO_ROOT / "scripts" / "gh_helpers.sh"
ROUND_CAP = REPO_ROOT / "scripts" / "review_sweep_round_cap.sh"
PUSH_STEP = REPO_ROOT / "scripts" / "review_autofix_step_push_pending_commits.sh"
REVIEW_WF = REPO_ROOT / ".github" / "workflows" / "review_autofix.yml"
SWEEP_WF = REPO_ROOT / ".github" / "workflows" / "review_autofix_sweep.yml"
POLLER = REPO_ROOT / "scripts" / "orchestrate_poll_process.sh"
POLL_WF = REPO_ROOT / ".github" / "workflows" / "orchestrate_poll.yml"
README = REPO_ROOT / "README.md"
AGENTS_FRAGMENT = REPO_ROOT / "agents.d" / "10385-pr-head-desync.md"

OLD = "d" * 40
NEW = "b" * 40
OTHER = "c" * 40

pytestmark = pytest.mark.skipif(shutil.which("jq") is None, reason="jq is required")

FAKE_GH = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
root = Path(os.environ["FAKE_GH_DIR"])
args = sys.argv[1:]
with open(root / "calls.log", "a") as log:
	log.write(json.dumps(args) + "\n")
def flag(name):
	return (root / name).exists()
endpoint = next((a for a in args[1:] if a.startswith("repos/")), "")
if args[:1] != ["api"]:
	sys.exit(1)
if "/git/ref/heads/" in endpoint:
	if flag("ref_fails") or flag("ref_fails_" + endpoint.rsplit("/", 1)[-1]):
		sys.exit(1)
	sys.stdout.write((root / "branch_tip").read_text().strip() + "\n")
	sys.exit(0)
if endpoint.endswith("/update-branch"):
	with open(root / "update_branch.log", "a") as log:
		log.write(json.dumps(args) + "\n")
	# Like GitHub, refuse a PUT whose expected_head_sha is not the branch tip.
	expected = root / "update_branch_expected"
	if expected.exists() and "expected_head_sha=" + expected.read_text().strip() not in args:
		sys.exit(1)
	sys.exit(1 if flag("update_branch_fails") else 0)
if endpoint.endswith("/comments"):
	if flag("comment_fails"):
		sys.exit(1)
	with open(root / "comments.log", "a") as log:
		log.write(json.dumps(args) + "\n")
	sys.exit(0)
if endpoint.endswith("/labels"):
	if flag("label_fails"):
		sys.exit(1)
	with open(root / "labels.log", "a") as log:
		log.write(json.dumps(args) + "\n")
	sys.exit(0)
parts = endpoint.split("/")
if len(parts) == 5 and parts[3] == "pulls":
	if flag("pulls_fail"):
		sys.exit(1)
	heads = json.loads((root / "heads.json").read_text())
	counter = root / "pulls_count"
	n = int(counter.read_text()) if counter.exists() else 0
	counter.write_text(str(n + 1))
	sys.stdout.write(heads[min(n, len(heads) - 1)] + "\n")
	sys.exit(0)
sys.stderr.write("unexpected gh call: " + " ".join(args) + "\n")
sys.exit(1)
'''

FAKE_GIT = r'''#!/usr/bin/env bash
root="${FAKE_GH_DIR}"
echo "$*" >> "${root}/git.log"
if [ "${1:-}" = "-C" ]; then shift 2; fi
case "${1:-}" in
	rev-parse) cat "${root}/local_head" ;;
	ls-remote)
		[ -f "${root}/ls_remote_fails" ] && exit 128
		printf '%s\trefs/heads/x\n' "$(cat "${root}/remote_tip")"
		;;
	push) echo "To https://github.com/o/r"; echo "   1111111..2222222  HEAD -> x" ;;
	*) exit 0 ;;
esac
'''


def _bin(tmp_path: Path) -> Path:
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir(exist_ok=True)
	for name, body in (("gh", FAKE_GH), ("git", FAKE_GIT)):
		path = bin_dir / name
		path.write_text(body, encoding="utf-8")
		path.chmod(0o755)
	return bin_dir


def _env(tmp_path: Path, **extra: str) -> dict[str, str]:
	env = {
		"PATH": f"{_bin(tmp_path)}:{os.environ['PATH']}",
		"FAKE_GH_DIR": str(tmp_path),
		"RUNNER_TEMP": str(tmp_path),
		"HOME": str(tmp_path),
		"GH_TOKEN": "x",
		"PR_HEAD_DESYNC_READ_INTERVAL_SECONDS": "0",
	}
	env.update(extra)
	return env


def _lines(tmp_path: Path, name: str) -> list[str]:
	path = tmp_path / name
	return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def _pulls_calls(tmp_path: Path) -> int:
	return sum(1 for line in _lines(tmp_path, "calls.log") if "repos/o/r/pulls/5" in line and "update-branch" not in line)


def _heads(tmp_path: Path, *heads: str) -> None:
	(tmp_path / "heads.json").write_text(json.dumps(list(heads)), encoding="utf-8")


def _flags(tmp_path: Path, *flags: str) -> None:
	for name in flags:
		(tmp_path / name).write_text("", encoding="utf-8")


# ---------------------------------------------------------------------------
# gh_pr_head_wait
# ---------------------------------------------------------------------------


def _wait(tmp_path: Path, *args: str) -> subprocess.CompletedProcess:
	script = f'source "{GH_HELPERS}"; gh_pr_head_wait "$@"; echo "rc=$?"'
	return subprocess.run(["bash", "-c", script, "wait", *args], env=_env(tmp_path),
		capture_output=True, text=True, cwd=tmp_path, check=False)


def test_head_wait_immediate_match(tmp_path: Path) -> None:
	_heads(tmp_path, NEW)
	result = _wait(tmp_path, "o/r", "5", "equals", NEW)
	assert result.stdout.splitlines() == [NEW, "rc=0"]
	assert _pulls_calls(tmp_path) == 1


def test_head_wait_match_on_third_read(tmp_path: Path) -> None:
	_heads(tmp_path, OLD, OLD, NEW)
	result = _wait(tmp_path, "o/r", "5", "equals", NEW, "3")
	assert result.stdout.splitlines() == [NEW, "rc=0"]
	assert _pulls_calls(tmp_path) == 3


def test_head_wait_mismatch_after_three_reads(tmp_path: Path) -> None:
	_heads(tmp_path, OLD)
	result = _wait(tmp_path, "o/r", "5", "equals", NEW)
	assert result.stdout.splitlines() == [OLD, "rc=1"]
	assert _pulls_calls(tmp_path) == 3


def test_head_wait_moved_from(tmp_path: Path) -> None:
	_heads(tmp_path, OLD, NEW)
	result = _wait(tmp_path, "o/r", "5", "moved_from", OLD)
	assert result.stdout.splitlines() == [NEW, "rc=0"]


def test_head_wait_every_read_failing(tmp_path: Path) -> None:
	_flags(tmp_path, "pulls_fail")
	result = _wait(tmp_path, "o/r", "5", "equals", NEW)
	assert result.stdout.splitlines() == ["rc=2"]
	assert _pulls_calls(tmp_path) == 3


@pytest.mark.parametrize("args", [
	("o/..", "5", "equals", NEW),
	("o/r", "05", "equals", NEW),
	("o/r", "5", "equals", "abc"),
	("o/r", "5", "sideways", NEW),
])
def test_head_wait_invalid_input_reads_nothing(tmp_path: Path, args: tuple[str, ...]) -> None:
	_heads(tmp_path, NEW)
	result = _wait(tmp_path, *args)
	assert result.stdout.splitlines() == ["rc=2"]
	assert not _lines(tmp_path, "calls.log")


# ---------------------------------------------------------------------------
# The push step
# ---------------------------------------------------------------------------


def _run_push(tmp_path: Path, *, heads: tuple[str, ...] = (NEW,), remote_tip: str = NEW, flags: tuple[str, ...] = (),
		**env: str) -> subprocess.CompletedProcess:
	support = tmp_path / "support"
	support.mkdir()
	shutil.copy(GH_HELPERS, support / "gh_helpers.sh")
	(tmp_path / "local_head").write_text(NEW + "\n", encoding="utf-8")
	(tmp_path / "remote_tip").write_text(remote_tip + "\n", encoding="utf-8")
	_heads(tmp_path, *heads)
	_flags(tmp_path, *flags)
	github_env = tmp_path / "github_env"
	github_env.write_text("", encoding="utf-8")
	full_env = _env(tmp_path, TARGET_BRANCH="ai/issue-10120", PR_NUMBER="5", GITHUB_REPOSITORY="o/r",
		GITHUB_ENV=str(github_env), SUPPORT_SCRIPTS_DIR=str(support), LOCAL_HEAD_SHA=OLD)
	full_env.update(env)
	return subprocess.run(["bash", str(PUSH_STEP)], env=full_env, capture_output=True, text=True, cwd=tmp_path, check=False)


def _head_line(result: subprocess.CompletedProcess) -> str:
	lines = [line for line in result.stdout.splitlines() if line.startswith("AUTOFIX_PUSH_PR_HEAD ")]
	assert len(lines) == 1, result.stdout
	return lines[0]


def test_push_head_follows_logs_synced(tmp_path: Path) -> None:
	result = _run_push(tmp_path, heads=(OLD, NEW))
	assert result.returncode == 0, result.stderr
	assert _head_line(result) == f"AUTOFIX_PUSH_PR_HEAD pr=5 pushed={NEW} pr_head={NEW} branch_tip=not_read outcome=synced"
	assert "::warning::AUTOFIX_PUSH_PR_HEAD" not in result.stdout
	# The check writes nothing to GITHUB_ENV beyond the push step's own lines
	# (the #12378 attempted sentinel and the pushed sentinel).
	assert (tmp_path / "github_env").read_text().splitlines() == [
		"AUTOFIX_PUSH_ATTEMPTED=true",
		"AUTOFIX_EDITS_PUSHED=true",
	]


def test_push_head_stays_behind_logs_desync(tmp_path: Path) -> None:
	result = _run_push(tmp_path, heads=(OLD,), remote_tip=NEW)
	assert result.returncode == 0, result.stderr
	assert _head_line(result) == f"AUTOFIX_PUSH_PR_HEAD pr=5 pushed={NEW} pr_head={OLD} branch_tip={NEW} outcome=desync"
	assert "::warning::AUTOFIX_PUSH_PR_HEAD outcome=desync" in result.stdout
	assert _pulls_calls(tmp_path) == 3


def test_push_later_push_logs_superseded(tmp_path: Path) -> None:
	result = _run_push(tmp_path, heads=(OTHER,), remote_tip=OTHER)
	assert result.returncode == 0, result.stderr
	assert _head_line(result) == f"AUTOFIX_PUSH_PR_HEAD pr=5 pushed={NEW} pr_head={OTHER} branch_tip={OTHER} outcome=superseded"
	assert "::warning::AUTOFIX_PUSH_PR_HEAD" not in result.stdout


def test_push_later_push_with_stale_head_is_still_desync(tmp_path: Path) -> None:
	# The branch moved past our commit but the PR still records an older head.
	result = _run_push(tmp_path, heads=(OLD,), remote_tip=OTHER)
	assert result.returncode == 0, result.stderr
	assert _head_line(result) == f"AUTOFIX_PUSH_PR_HEAD pr=5 pushed={NEW} pr_head={OLD} branch_tip={OTHER} outcome=desync"
	assert "::warning::AUTOFIX_PUSH_PR_HEAD outcome=desync" in result.stdout


def test_push_branch_tip_unreadable_is_desync_unknown(tmp_path: Path) -> None:
	result = _run_push(tmp_path, heads=(OLD,), flags=("ls_remote_fails",))
	assert result.returncode == 0, result.stderr
	assert _head_line(result).endswith("branch_tip=unknown outcome=desync")


def test_push_pulls_read_failing_is_read_failed(tmp_path: Path) -> None:
	result = _run_push(tmp_path, flags=("pulls_fail",))
	assert result.returncode == 0, result.stderr
	assert _head_line(result) == f"AUTOFIX_PUSH_PR_HEAD pr=5 pushed={NEW} pr_head=unknown branch_tip=not_read outcome=read_failed"


@pytest.mark.parametrize("value", ["false", "FALSE", "off", "0", "no"])
def test_push_switch_off_reads_nothing(tmp_path: Path, value: str) -> None:
	result = _run_push(tmp_path, heads=(OLD,), PR_HEAD_DESYNC_GUARD_ENABLED=value)
	assert result.returncode == 0, result.stderr
	assert "AUTOFIX_PUSH_PR_HEAD" not in result.stdout
	assert _pulls_calls(tmp_path) == 0


def test_push_without_the_helper_function_is_read_failed(tmp_path: Path) -> None:
	# An old gh_helpers.sh (no gh_pr_head_wait) fails open.
	support = tmp_path / "support"
	result = _run_push(tmp_path, SUPPORT_SCRIPTS_DIR=str(tmp_path / "missing"))
	assert support.exists()
	assert result.returncode == 0, result.stderr
	assert _head_line(result).endswith("outcome=read_failed")


# ---------------------------------------------------------------------------
# Sweep helpers
# ---------------------------------------------------------------------------

TG_STUBS = (
	'tg_alert_configured() { return 0; }; '
	# One line per alert: the message's own newline is flattened.
	'tg_send_msg() { printf "%s|%s\\n" "${1//$\'\\n\'/ }" "$2" >> "${FAKE_GH_DIR}/alerts.log"; printf 123; }; '
)


def _sweep_helper(tmp_path: Path, call: str, *args: str, tg: bool = True, **env: str) -> subprocess.CompletedProcess:
	script = f'source "{GH_HELPERS}"; source "{ROUND_CAP}"; {TG_STUBS if tg else ""}{call} "$@"'
	return subprocess.run(["bash", "-c", script, "helper", *args], env=_env(tmp_path, **env),
		capture_output=True, text=True, cwd=tmp_path, check=False)


def _check(tmp_path: Path, *, tip: str = NEW, head_repo: str = "o/r", flags: tuple[str, ...] = (),
		live: str = OLD, **env: str) -> subprocess.CompletedProcess:
	(tmp_path / "branch_tip").write_text(tip + "\n", encoding="utf-8")
	_heads(tmp_path, live)
	_flags(tmp_path, *flags)
	return _sweep_helper(tmp_path, "review_sweep_head_desync_check", "o/r", "5", "ai/issue-10120", OLD, head_repo, **env)


def _ref_calls(tmp_path: Path) -> int:
	return sum(1 for line in _lines(tmp_path, "calls.log") if "/git/ref/heads/" in line)


def test_check_prints_the_branch_tip_on_desync(tmp_path: Path) -> None:
	result = _check(tmp_path)
	assert result.returncode == 0
	assert result.stdout == NEW + "\n"
	assert f"REVIEW_SWEEP_HEAD_DESYNC outcome=desync pr=#5 pr_head={OLD} branch_tip={NEW}" in result.stderr
	assert _ref_calls(tmp_path) == 1
	assert "repos/o/r/git/ref/heads/ai/issue-10120" in _lines(tmp_path, "calls.log")[0]


def test_check_in_sync_prints_nothing(tmp_path: Path) -> None:
	result = _check(tmp_path, tip=OLD)
	assert result.stdout == ""
	assert "outcome=in_sync" in result.stderr
	assert _pulls_calls(tmp_path) == 0


def test_check_stale_snapshot_live_head_at_tip_prints_nothing(tmp_path: Path) -> None:
	# A normal push after the sweep's snapshot: the live head already follows.
	result = _check(tmp_path, live=NEW)
	assert result.stdout == ""
	assert "REVIEW_SWEEP_HEAD_DESYNC outcome=in_sync reason=snapshot_stale pr=#5" in result.stderr
	assert _pulls_calls(tmp_path) == 1


def test_check_stale_snapshot_other_live_head_asks_for_a_recheck(tmp_path: Path) -> None:
	# Snapshot head, live head and tip all differ: the caller skips this tick.
	result = _check(tmp_path, live=OTHER)
	assert result.stdout == "snapshot_stale\n"
	assert "outcome=skipped reason=snapshot_stale" in result.stderr


def test_check_desync_is_confirmed_by_two_live_reads(tmp_path: Path) -> None:
	result = _check(tmp_path)
	assert result.stdout == NEW + "\n"
	assert _pulls_calls(tmp_path) == 2


def test_check_head_catching_up_on_the_second_read_is_in_sync(tmp_path: Path) -> None:
	(tmp_path / "branch_tip").write_text(NEW + "\n", encoding="utf-8")
	_heads(tmp_path, OLD, NEW)
	result = _sweep_helper(tmp_path, "review_sweep_head_desync_check", "o/r", "5", "ai/issue-10120", OLD, "o/r")
	assert result.stdout == ""
	assert "outcome=in_sync reason=snapshot_stale" in result.stderr
	assert _pulls_calls(tmp_path) == 2


def test_check_failed_live_head_read_prints_nothing(tmp_path: Path) -> None:
	result = _check(tmp_path, flags=("pulls_fail",))
	assert result.stdout == ""
	assert "REVIEW_SWEEP_HEAD_DESYNC outcome=read_failed reason=pr_head pr=#5" in result.stderr


def test_check_failed_read_prints_nothing(tmp_path: Path) -> None:
	result = _check(tmp_path, flags=("ref_fails",))
	assert result.returncode == 0
	assert result.stdout == ""
	assert "REVIEW_SWEEP_HEAD_DESYNC outcome=read_failed pr=#5" in result.stderr


@pytest.mark.parametrize("head_repo", ["fork/r", ""])
def test_check_fork_row_reads_nothing(tmp_path: Path, head_repo: str) -> None:
	result = _check(tmp_path, head_repo=head_repo)
	assert result.stdout == ""
	assert "outcome=skipped reason=cross_repo" in result.stderr
	assert _ref_calls(tmp_path) == 0


def test_check_switch_off_reads_nothing(tmp_path: Path) -> None:
	result = _check(tmp_path, PR_HEAD_DESYNC_GUARD_ENABLED="False")
	assert result.stdout == ""
	assert "outcome=skipped reason=disabled" in result.stderr
	assert _ref_calls(tmp_path) == 0


@pytest.mark.parametrize("ref", ["../x", "a..b", "a b", "x?y"])
def test_check_rejects_unsafe_refs(tmp_path: Path, ref: str) -> None:
	(tmp_path / "branch_tip").write_text(NEW, encoding="utf-8")
	result = _sweep_helper(tmp_path, "review_sweep_head_desync_check", "o/r", "5", ref, OLD, "o/r")
	assert result.stdout == ""
	assert "outcome=skipped reason=invalid_input" in result.stderr
	assert _ref_calls(tmp_path) == 0


def _escalate(tmp_path: Path, *, labels: str = "[]", dry_run: str = "false", heads: tuple[str, ...] = (OLD,),
		flags: tuple[str, ...] = (), tg: bool = True, **env: str) -> subprocess.CompletedProcess:
	_heads(tmp_path, *heads)
	_flags(tmp_path, *flags)
	return _sweep_helper(tmp_path, "review_sweep_head_desync_escalate", "o/r", "5", OLD, NEW, labels, dry_run, tg=tg, **env)


def _comment_body(tmp_path: Path) -> str:
	comments = [json.loads(line) for line in _lines(tmp_path, "comments.log")]
	assert len(comments) == 1
	assert "repos/o/r/issues/5/comments" in comments[0]
	return next(arg for arg in comments[0] if arg.startswith("body="))


def test_escalate_refused_resync_parks_with_comment_label_and_one_alert(tmp_path: Path) -> None:
	result = _escalate(tmp_path, flags=("update_branch_fails",))
	assert result.returncode == 0
	assert result.stdout == "parked\n"
	puts = [json.loads(line) for line in _lines(tmp_path, "update_branch.log")]
	assert len(puts) == 1 and "PUT" in puts[0] and f"expected_head_sha={NEW}" in puts[0]
	body = _comment_body(tmp_path)
	assert OLD in body and NEW in body
	assert "did not move the pull request's recorded head to its branch tip" in body
	assert body.rstrip().endswith(f"<!-- ai:review-head-desync:v1 pr_head={OLD} branch_tip={NEW} -->")
	assert "ai:review-round-cap" not in body and "dispatched review rounds" not in body
	assert "refused by GitHub" in body
	labels = [json.loads(line) for line in _lines(tmp_path, "labels.log")]
	# Through gh_api_retry --idempotent (it adds its own flags, such as -i).
	assert len(labels) == 1
	assert "repos/o/r/issues/5/labels" in labels[0] and "labels[]=ai:needs-human" in labels[0]
	alerts = _lines(tmp_path, "alerts.log")
	assert len(alerts) == 1 and OLD in alerts[0] and NEW in alerts[0] and alerts[0].endswith("|CRITICAL")
	assert "REVIEW_SWEEP_HEAD_DESYNC outcome=escalated pr=#5" in result.stderr
	assert "resync=refused alert=sent" in result.stderr


def test_escalate_accepted_resync_with_moved_head_writes_nothing(tmp_path: Path) -> None:
	# The fake accepts the PUT only with the branch tip as expected_head_sha.
	(tmp_path / "update_branch_expected").write_text(NEW, encoding="utf-8")
	result = _escalate(tmp_path, heads=(OLD, OTHER))
	assert result.returncode == 0
	assert result.stdout == "resynced\n"
	assert f"outcome=resynced pr=#5 pr_head={OLD} branch_tip={NEW} pr_head_new={OTHER}" in result.stderr
	assert len(_lines(tmp_path, "update_branch.log")) == 1
	assert not _lines(tmp_path, "comments.log") and not _lines(tmp_path, "labels.log")
	assert not _lines(tmp_path, "alerts.log")


def test_escalate_accepted_resync_without_head_move_parks(tmp_path: Path) -> None:
	result = _escalate(tmp_path, heads=(OLD,))
	assert result.stdout == "parked\n"
	assert "had not moved" in _comment_body(tmp_path)
	assert "resync=not_confirmed" in result.stderr
	assert _pulls_calls(tmp_path) == 3


def test_escalate_already_labelled_makes_no_call(tmp_path: Path) -> None:
	result = _escalate(tmp_path, labels='["ai:needs-human"]')
	assert result.returncode == 0 and result.stdout == ""
	assert "outcome=already_escalated" in result.stderr
	assert not _lines(tmp_path, "calls.log")


def test_escalate_dry_run_writes_nothing(tmp_path: Path) -> None:
	result = _escalate(tmp_path, dry_run="true")
	assert "outcome=dry_run" in result.stderr
	assert not _lines(tmp_path, "calls.log")


def test_escalate_resync_switch_off_sends_no_put(tmp_path: Path) -> None:
	result = _escalate(tmp_path, PR_HEAD_DESYNC_RESYNC_ENABLED="off")
	assert not _lines(tmp_path, "update_branch.log")
	assert "not tried" in _comment_body(tmp_path)
	assert "resync=disabled" in result.stderr


def test_escalate_failed_comment_adds_no_label(tmp_path: Path) -> None:
	result = _escalate(tmp_path, flags=("update_branch_fails", "comment_fails"))
	assert "::warning::REVIEW_SWEEP_HEAD_DESYNC outcome=escalate_failed reason=comment_write" in result.stderr
	assert not _lines(tmp_path, "labels.log") and not _lines(tmp_path, "alerts.log")


def test_escalate_without_telegram_helpers_logs_helper_missing(tmp_path: Path) -> None:
	result = _escalate(tmp_path, flags=("update_branch_fails",), tg=False)
	assert "alert=helper_missing" in result.stderr


# ---------------------------------------------------------------------------
# Wiring and docs
# ---------------------------------------------------------------------------


def test_workflows_pass_the_switches_with_defaults() -> None:
	guard = "PR_HEAD_DESYNC_GUARD_ENABLED: ${{ vars.PR_HEAD_DESYNC_GUARD_ENABLED || 'true' }}"
	resync = "PR_HEAD_DESYNC_RESYNC_ENABLED: ${{ vars.PR_HEAD_DESYNC_RESYNC_ENABLED || 'true' }}"
	review = REVIEW_WF.read_text(encoding="utf-8")
	push_step = review[review.index("- name: Push all pending commits"):]
	push_step = push_step[:push_step.index("run: |")]
	assert guard in push_step
	sweep = SWEEP_WF.read_text(encoding="utf-8")
	assert guard in sweep and resync in sweep
	assert 'head_repo: (.head.repo.full_name // ""),' in sweep
	assert "reason=head_desync" in sweep
	# The push script carries the default itself (CLAUDE.md §8).
	assert '"${PR_HEAD_DESYNC_GUARD_ENABLED:-true}"' in PUSH_STEP.read_text(encoding="utf-8")


def test_review_workflow_stays_under_the_contract_guard() -> None:
	assert REVIEW_WF.stat().st_size < 430_000


def test_readme_lists_both_switches() -> None:
	text = README.read_text(encoding="utf-8")
	assert "| `PR_HEAD_DESYNC_GUARD_ENABLED` |" in text
	assert "| `PR_HEAD_DESYNC_RESYNC_ENABLED` |" in text


def test_agents_fragment_registers_both_prefixes() -> None:
	text = fragment_or_agents_text(AGENTS_FRAGMENT)
	assert documents_section(text, "Stable log prefixes (contractual)")
	for prefix in ("AUTOFIX_PUSH_PR_HEAD", "REVIEW_SWEEP_HEAD_DESYNC"):
		assert f"- `{prefix}`" in text
		assert f"LOG_PREFIX.name={prefix}" in text


# ---------------------------------------------------------------------------
# Idle head desync pass (issue #10734)
# ---------------------------------------------------------------------------

IDLE_AT = "2026-01-01T00:00:00Z"


def _now_iso() -> str:
	import datetime
	return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _pr(number: int, *, head_ref: str | None = None, head_sha: str = OLD, head_repo: str = "o/r",
		updated_at: str = IDLE_AT, labels: list[str] | None = None) -> dict:
	return {
		"number": number,
		"head_ref": head_ref if head_ref is not None else f"ai/issue-{number + 100}",
		"head_sha": head_sha,
		"head_repo": head_repo,
		"labels": labels or [],
		"updated_at": updated_at,
		"title": "t",
		"body": "b",
	}


def _idle(tmp_path: Path, prs: list[dict], *, tip: str = NEW, heads: tuple[str, ...] = (OLD,),
		flags: tuple[str, ...] = (), dry_run: str = "false", state: Path | None = None, tg: bool = True,
		**env: str) -> subprocess.CompletedProcess:
	(tmp_path / "branch_tip").write_text(tip + "\n", encoding="utf-8")
	_heads(tmp_path, *heads)
	_flags(tmp_path, *flags)
	state_file = state if state is not None else tmp_path / "idle" / "state.json"
	return _sweep_helper(tmp_path, "review_sweep_head_desync_idle_pass", "o/r", json.dumps(prs), str(state_file),
		dry_run, tg=tg, **env)


def _state(tmp_path: Path) -> dict:
	return json.loads((tmp_path / "idle" / "state.json").read_text(encoding="utf-8"))


def _summary(result: subprocess.CompletedProcess) -> str:
	lines = [line for line in result.stderr.splitlines() if "outcome=idle_pass" in line]
	assert len(lines) == 1, result.stderr
	return lines[0]


def test_idle_pass_resyncs_an_idle_desynced_pr(tmp_path: Path) -> None:
	(tmp_path / "update_branch_expected").write_text(NEW, encoding="utf-8")
	result = _idle(tmp_path, [_pr(5)], heads=(OLD, OLD, OTHER))
	assert result.returncode == 0
	assert result.stdout == "5\n"
	puts = [json.loads(line) for line in _lines(tmp_path, "update_branch.log")]
	assert len(puts) == 1 and f"expected_head_sha={NEW}" in puts[0]
	assert f"REVIEW_SWEEP_HEAD_DESYNC outcome=desync pr=#5 pr_head={OLD} branch_tip={NEW} trigger=idle" in result.stderr
	assert f"outcome=resynced pr=#5 pr_head={OLD} branch_tip={NEW} pr_head_new={OTHER} trigger=idle" in result.stderr
	assert not _lines(tmp_path, "comments.log") and not _lines(tmp_path, "labels.log")
	assert "checked=1 capped=0 desync=1 resynced=1 escalated=0" in _summary(result)
	assert _state(tmp_path)["checked"]["5"]["head"] == OLD


def test_idle_pass_in_sync_pr_costs_one_ref_read(tmp_path: Path) -> None:
	result = _idle(tmp_path, [_pr(5)], tip=OLD)
	assert result.returncode == 0
	assert result.stdout == ""
	calls = _lines(tmp_path, "calls.log")
	assert len(calls) == 1 and "repos/o/r/git/ref/heads/ai/issue-105" in calls[0]
	assert f"REVIEW_SWEEP_HEAD_DESYNC outcome=in_sync pr=#5 pr_head={OLD} trigger=idle" in result.stderr
	assert not _lines(tmp_path, "update_branch.log") and not _lines(tmp_path, "comments.log")
	assert "checked=1 capped=0 desync=0" in _summary(result)


def test_idle_pass_does_not_read_a_non_idle_pr(tmp_path: Path) -> None:
	result = _idle(tmp_path, [_pr(5, updated_at=_now_iso())])
	assert result.returncode == 0
	assert result.stdout == ""
	assert not _lines(tmp_path, "calls.log")
	assert "candidates=1 idle=0 recent=0 checked=0" in _summary(result)


def test_idle_pass_per_tick_cap_holds(tmp_path: Path) -> None:
	prs = [_pr(n, updated_at=f"2026-01-0{n}T00:00:00Z") for n in (5, 4, 3, 2, 1)]
	result = _idle(tmp_path, prs, tip=OLD, PR_HEAD_DESYNC_IDLE_MAX_PER_TICK="2")
	assert result.returncode == 0
	refs = [line for line in _lines(tmp_path, "calls.log") if "/git/ref/heads/" in line]
	assert len(refs) == 2
	assert "ai/issue-101" in refs[0] and "ai/issue-102" in refs[1]
	assert "checked=2 capped=3" in _summary(result)
	assert sorted(_state(tmp_path)["checked"]) == ["1", "2"]


def test_idle_pass_failed_read_fails_open(tmp_path: Path) -> None:
	result = _idle(tmp_path, [_pr(5)], flags=("ref_fails",))
	assert result.returncode == 0
	assert result.stdout == ""
	assert "REVIEW_SWEEP_HEAD_DESYNC outcome=read_failed pr=#5 rc=1 trigger=idle" in result.stderr
	assert not _lines(tmp_path, "update_branch.log")
	assert not _lines(tmp_path, "comments.log") and not _lines(tmp_path, "labels.log")
	assert _state(tmp_path)["checked"]["5"]["head"] == OLD


def test_idle_pass_rotates_so_no_pr_starves(tmp_path: Path) -> None:
	# cap=1, hours=1: a PR whose cooldown expired must not sort ahead of a newer
	# PR never checked. Entries are aged past the cooldown between ticks, so
	# every PR is due on every tick; all three must be checked in three ticks.
	prs = [_pr(n, updated_at=f"2026-01-0{n}T00:00:00Z") for n in (1, 2, 3)]
	env = {"PR_HEAD_DESYNC_IDLE_MAX_PER_TICK": "1", "PR_HEAD_DESYNC_IDLE_HOURS": "1"}
	for _ in range(3):
		_idle(tmp_path, prs, tip=OLD, **env)
		state = _state(tmp_path)
		for entry in state["checked"].values():
			entry["at"] -= 3600
		(tmp_path / "idle" / "state.json").write_text(json.dumps(state), encoding="utf-8")
	refs = [line for line in _lines(tmp_path, "calls.log") if "/git/ref/heads/" in line]
	assert len(refs) == 3
	assert "ai/issue-101" in refs[0] and "ai/issue-102" in refs[1] and "ai/issue-103" in refs[2]


def test_idle_pass_skips_recently_checked_pr(tmp_path: Path) -> None:
	import time
	state = tmp_path / "idle" / "state.json"
	state.parent.mkdir()
	state.write_text(json.dumps({"v": 1, "checked": {"5": {"at": int(time.time()) - 60, "head": OLD}}}), encoding="utf-8")
	result = _idle(tmp_path, [_pr(5)], tip=OLD)
	assert not _lines(tmp_path, "calls.log")
	assert "idle=1 recent=1 checked=0" in _summary(result)
	# A different head is checked again.
	result = _idle(tmp_path, [_pr(5, head_sha=OTHER)], tip=OTHER)
	assert len(_lines(tmp_path, "calls.log")) == 1
	assert _state(tmp_path)["checked"]["5"]["head"] == OTHER


def test_idle_pass_skips_fork_labelled_and_non_pipeline_prs(tmp_path: Path) -> None:
	prs = [
		_pr(1, head_repo="fork/r"),
		_pr(2, labels=["ai:needs-human"]),
		_pr(3, head_ref="feature/x"),
		_pr(4, head_ref="ai/issue-04"),
		_pr(6, head_sha="abc"),
	]
	result = _idle(tmp_path, prs)
	assert result.stdout == ""
	assert not _lines(tmp_path, "calls.log")
	assert "candidates=5 idle=0" in _summary(result)


def test_idle_pass_checks_orchestrator_branches(tmp_path: Path) -> None:
	result = _idle(tmp_path, [_pr(7, head_ref="orchestrator/project-1")], tip=OLD)
	assert len(_lines(tmp_path, "calls.log")) == 1
	assert "checked=1" in _summary(result)


def test_idle_pass_refused_resync_parks_once(tmp_path: Path) -> None:
	result = _idle(tmp_path, [_pr(5)], flags=("update_branch_fails",))
	assert result.stdout == "5\n"
	assert len(_lines(tmp_path, "comments.log")) == 1
	assert len(_lines(tmp_path, "labels.log")) == 1
	assert len(_lines(tmp_path, "alerts.log")) == 1
	assert "resync=refused alert=sent trigger=idle" in result.stderr
	assert "desync=1 resynced=0 escalated=1" in _summary(result)


@pytest.mark.parametrize("env, reason", [
	({"PR_HEAD_DESYNC_IDLE_HOURS": "0"}, "idle_disabled"),
	({"PR_HEAD_DESYNC_IDLE_MAX_PER_TICK": "0"}, "idle_cap_zero"),
	({"PR_HEAD_DESYNC_GUARD_ENABLED": "false"}, "disabled"),
])
def test_idle_pass_disabled_reads_nothing(tmp_path: Path, env: dict, reason: str) -> None:
	result = _idle(tmp_path, [_pr(5)], **env)
	assert result.returncode == 0 and result.stdout == ""
	assert f"REVIEW_SWEEP_HEAD_DESYNC outcome=skipped reason={reason} trigger=idle" in result.stderr
	assert not _lines(tmp_path, "calls.log")
	assert not (tmp_path / "idle" / "state.json").exists()


def test_idle_pass_invalid_setting_uses_default(tmp_path: Path) -> None:
	result = _idle(tmp_path, [_pr(5)], tip=OLD, PR_HEAD_DESYNC_IDLE_HOURS="abc", PR_HEAD_DESYNC_IDLE_MAX_PER_TICK="500")
	assert "name=PR_HEAD_DESYNC_IDLE_HOURS default=6" in result.stderr
	assert "name=PR_HEAD_DESYNC_IDLE_MAX_PER_TICK default=10" in result.stderr
	assert "idle_hours=6 max_per_tick=10" in _summary(result)


def test_idle_pass_dry_run_writes_nothing_and_keeps_state(tmp_path: Path) -> None:
	state = tmp_path / "idle" / "state.json"
	state.parent.mkdir()
	original = json.dumps({"v": 1, "checked": {}})
	state.write_text(original, encoding="utf-8")
	result = _idle(tmp_path, [_pr(5)], dry_run="true")
	assert result.stdout == "5\n"
	assert "outcome=dry_run" in result.stderr and "trigger=idle" in result.stderr
	assert not _lines(tmp_path, "update_branch.log") and not _lines(tmp_path, "comments.log")
	assert state.read_text(encoding="utf-8") == original


@pytest.mark.parametrize("kind", ["malformed", "symlink"])
def test_idle_pass_invalid_state_file_fails_open(tmp_path: Path, kind: str) -> None:
	state = tmp_path / "idle" / "state.json"
	state.parent.mkdir()
	if kind == "malformed":
		state.write_text("{not json", encoding="utf-8")
	else:
		target = tmp_path / "elsewhere.json"
		target.write_text(json.dumps({"v": 1, "checked": {}}), encoding="utf-8")
		state.symlink_to(target)
	result = _idle(tmp_path, [_pr(5)], tip=OLD)
	assert result.returncode == 0
	assert "outcome=state_unreadable trigger=idle" in result.stderr
	assert len(_lines(tmp_path, "calls.log")) == 1
	if kind == "symlink":
		assert "outcome=state_write_failed" in result.stderr
		assert json.loads((tmp_path / "elsewhere.json").read_text(encoding="utf-8")) == {"v": 1, "checked": {}}
	else:
		assert _state(tmp_path)["checked"]["5"]["head"] == OLD


def test_idle_pass_prunes_closed_and_old_entries(tmp_path: Path) -> None:
	import time
	now = int(time.time())
	state = tmp_path / "idle" / "state.json"
	state.parent.mkdir()
	state.write_text(json.dumps({"v": 1, "checked": {
		"9": {"at": now - 60, "head": OLD},
		"8": {"at": now - 60, "head": OLD},
		"7": {"at": now - 13 * 3600, "head": OLD},
		"6": {"at": now - 13 * 3600, "head": OLD},
	}}), encoding="utf-8")
	_idle(tmp_path, [_pr(8, updated_at=_now_iso()), _pr(6, updated_at=_now_iso())])
	# #9 is missing from the (pre-filtered) input but recent: kept, so a PR left
	# out for one tick is not re-read within IDLE_HOURS. #7 is old and missing
	# (closed): pruned. #6 is old but still listed: kept, so its last check
	# keeps ranking it behind never-checked heads.
	assert sorted(_state(tmp_path)["checked"]) == ["6", "8", "9"]


def test_idle_pass_rotation_survives_the_prune(tmp_path: Path) -> None:
	# cap=1, hours=1, ticks 30 minutes apart, six PRs: an entry passes the
	# 2 x IDLE_HOURS prune age after four ticks. A still-listed PR must keep its
	# last check, or it ranks as never checked again and the newest PR (#6)
	# is never read. Every PR is read once before any PR is read again.
	prs = [_pr(n, updated_at=f"2026-01-0{n}T00:00:00Z") for n in (1, 2, 3, 4, 5, 6)]
	env = {"PR_HEAD_DESYNC_IDLE_MAX_PER_TICK": "1", "PR_HEAD_DESYNC_IDLE_HOURS": "1"}
	for _ in range(7):
		_idle(tmp_path, prs, tip=OLD, **env)
		state = _state(tmp_path)
		for entry in state["checked"].values():
			entry["at"] -= 1800
		(tmp_path / "idle" / "state.json").write_text(json.dumps(state), encoding="utf-8")
	refs = [line for line in _lines(tmp_path, "calls.log") if "/git/ref/heads/" in line]
	assert len(refs) == 7
	for index, number in enumerate((101, 102, 103, 104, 105, 106, 101)):
		assert f"ai/issue-{number}\"" in refs[index], refs


def test_idle_pass_failed_park_is_not_recorded(tmp_path: Path) -> None:
	# A park whose comment write failed leaves nothing behind, so the PR must
	# not count as checked: the next tick checks and skips it again.
	result = _idle(tmp_path, [_pr(5)], flags=("update_branch_fails", "comment_fails"))
	assert result.returncode == 0
	assert result.stdout == "5\n"
	assert "outcome=escalate_failed reason=comment_write" in result.stderr
	assert "desync=1 resynced=0 escalated=0" in _summary(result)
	assert "5" not in _state(tmp_path)["checked"]


def test_idle_pass_label_failure_after_comment_is_recorded(tmp_path: Path) -> None:
	# The comment landed and the label write failed: recorded, so the next tick
	# does not post a duplicate comment; the label is retried after IDLE_HOURS.
	result = _idle(tmp_path, [_pr(5)], flags=("update_branch_fails", "label_fails"))
	assert result.returncode == 0
	assert result.stdout == "5\n"
	assert "outcome=escalate_failed reason=label_write" in result.stderr
	assert len(_lines(tmp_path, "comments.log")) == 1
	assert "desync=1 resynced=0 escalated=0" in _summary(result)
	assert _state(tmp_path)["checked"]["5"]["head"] == OLD


def test_idle_pass_parked_pr_stays_skipped_on_later_ticks(tmp_path: Path) -> None:
	# Tick 1 parks the PR. On tick 2 it carries ai:needs-human and a fresh
	# updated_at, so the selection no longer reaches it, but the dispatch loop
	# has no needs-human gate: the pass must keep printing it, with no API call.
	result = _idle(tmp_path, [_pr(5)], flags=("update_branch_fails",))
	assert result.stdout == "5\n"
	assert _state(tmp_path)["checked"]["5"] == {"at": _state(tmp_path)["checked"]["5"]["at"], "head": OLD, "desync": True}
	(tmp_path / "calls.log").unlink()
	result = _idle(tmp_path, [_pr(5, labels=["ai:needs-human"], updated_at=_now_iso())], flags=("update_branch_fails",))
	assert result.returncode == 0
	assert result.stdout == "5\n"
	assert not _lines(tmp_path, "calls.log")
	assert f"REVIEW_SWEEP_HEAD_DESYNC outcome=skipped reason=desync_confirmed pr=#5 pr_head={OLD} trigger=idle" in result.stderr
	assert "checked=0" in _summary(result) and "sticky=1 comment_only=0" in _summary(result)
	assert _state(tmp_path)["checked"]["5"]["desync"] is True
	# Once the head moves, the skip ends.
	result = _idle(tmp_path, [_pr(5, head_sha=OTHER, labels=["ai:needs-human"], updated_at=_now_iso())])
	assert result.stdout == ""
	assert "sticky=0" in _summary(result)


def test_idle_pass_comment_only_pr_stays_skipped_while_recent(tmp_path: Path) -> None:
	result = _idle(tmp_path, [_pr(5)], flags=("update_branch_fails", "label_fails"))
	assert result.stdout == "5\n"
	assert "comment_only=1" in _summary(result)
	(tmp_path / "calls.log").unlink()
	result = _idle(tmp_path, [_pr(5, updated_at=_now_iso())], flags=("update_branch_fails", "label_fails"))
	assert result.stdout == "5\n"
	assert not _lines(tmp_path, "calls.log")
	assert len(_lines(tmp_path, "comments.log")) == 1
	assert "sticky=1" in _summary(result)


def test_idle_pass_due_desync_pr_with_failed_read_stays_skipped(tmp_path: Path) -> None:
	# A comment_only PR (desync:true, no label) becomes due again; its re-check
	# read fails. It must still be printed and keep its desync flag.
	import time
	now = int(time.time())
	state = tmp_path / "idle" / "state.json"
	state.parent.mkdir()
	state.write_text(json.dumps({"v": 1, "checked": {"5": {"at": now - 7 * 3600, "head": OLD, "desync": True}}}),
		encoding="utf-8")
	result = _idle(tmp_path, [_pr(5)], flags=("ref_fails",))
	assert result.returncode == 0
	assert result.stdout == "5\n"
	assert "REVIEW_SWEEP_HEAD_DESYNC outcome=read_failed pr=#5 rc=1 trigger=idle" in result.stderr
	assert "checked=1" in _summary(result)
	entry = _state(tmp_path)["checked"]["5"]
	assert entry["head"] == OLD and entry["desync"] is True and entry["at"] >= now
	assert not _lines(tmp_path, "comments.log") and not _lines(tmp_path, "labels.log")


def test_idle_pass_due_desync_pr_back_in_sync_ends_the_skip(tmp_path: Path) -> None:
	# A due desync:true entry whose re-check finds the branch tip equal to the
	# recorded head is no longer a desync: not printed, flag dropped.
	import time
	now = int(time.time())
	state = tmp_path / "idle" / "state.json"
	state.parent.mkdir()
	state.write_text(json.dumps({"v": 1, "checked": {"5": {"at": now - 7 * 3600, "head": OLD, "desync": True}}}),
		encoding="utf-8")
	result = _idle(tmp_path, [_pr(5)], tip=OLD)
	assert result.returncode == 0
	assert result.stdout == ""
	assert f"REVIEW_SWEEP_HEAD_DESYNC outcome=in_sync pr=#5 pr_head={OLD} trigger=idle" in result.stderr
	assert _ref_calls(tmp_path) == 1
	entry = _state(tmp_path)["checked"]["5"]
	assert entry["head"] == OLD and "desync" not in entry
	assert "sticky=0" in _summary(result)


def test_idle_pass_live_head_moved_to_tip_skips_the_stale_row(tmp_path: Path) -> None:
	# Snapshot head OLD, live head and branch tip NEW: a push landed after the
	# snapshot. The row is stale, so the pass prints it (skip this tick) and
	# records nothing for OLD.
	result = _idle(tmp_path, [_pr(5)], tip=NEW, heads=(NEW,))
	assert result.returncode == 0
	assert result.stdout == "5\n"
	assert f"REVIEW_SWEEP_HEAD_DESYNC outcome=in_sync reason=snapshot_stale pr=#5 pr_head={NEW} trigger=idle" in result.stderr
	assert "snapshot_stale=1" in _summary(result)
	assert "5" not in _state(tmp_path)["checked"]
	assert not _lines(tmp_path, "update_branch.log") and not _lines(tmp_path, "comments.log")


def test_capped_check_in_sync_prints_nothing_on_stdout(tmp_path: Path) -> None:
	# The in_sync token is for the idle pass only; the capped caller reads any
	# non-empty stdout as a branch tip.
	assert _check(tmp_path, tip=OLD).stdout == ""
	assert _check(tmp_path, live=NEW).stdout == ""


def test_idle_pass_old_state_entry_without_desync_is_not_sticky(tmp_path: Path) -> None:
	import time
	state = tmp_path / "idle" / "state.json"
	state.parent.mkdir()
	state.write_text(json.dumps({"v": 1, "checked": {"5": {"at": int(time.time()) - 60, "head": OLD}}}), encoding="utf-8")
	result = _idle(tmp_path, [_pr(5, labels=["ai:needs-human"])])
	assert result.stdout == ""
	assert "sticky=0" in _summary(result)


def test_capped_check_lines_carry_no_trigger_field(tmp_path: Path) -> None:
	result = _check(tmp_path)
	assert "trigger=" not in result.stderr


def test_sweep_wires_the_idle_pass() -> None:
	sweep = SWEEP_WF.read_text(encoding="utf-8")
	assert "PR_HEAD_DESYNC_IDLE_HOURS: ${{ vars.PR_HEAD_DESYNC_IDLE_HOURS || '6' }}" in sweep
	assert "PR_HEAD_DESYNC_IDLE_MAX_PER_TICK: ${{ vars.PR_HEAD_DESYNC_IDLE_MAX_PER_TICK || '10' }}" in sweep
	restore = sweep.index("- name: Restore PR head desync idle state")
	enumerate_step = sweep.index("- name: Enumerate open PRs and dispatch internal-review.yml")
	save = sweep.index("- name: Save PR head desync idle state")
	assert restore < enumerate_step < save
	assert "uses: actions/cache/restore@" in sweep[restore:enumerate_step]
	assert "restore-keys: pr-head-desync-idle-v1-" in sweep[restore:enumerate_step]
	save_block = sweep[save:save + 600]
	assert "uses: actions/cache/save@" in save_block
	assert "key: pr-head-desync-idle-v1-${{ github.run_id }}-${{ github.run_attempt }}" in save_block
	assert "${{ runner.temp }}/pr-head-desync-idle" in save_block
	call = 'review_sweep_head_desync_idle_pass "${REPOSITORY}" "${head_desync_idle_input}" "${RUNNER_TEMP}/pr-head-desync-idle/state.json" "${DRY_RUN:-false}"'
	assert call in sweep
	assert sweep.index(call) < sweep.index("mapfile -t rows < <(")
	# The pass only sees rows the dispatch loop's gates would let through.
	prefilter = sweep[sweep.index("declare -A head_desync_idle_skip=()"):sweep.index(call)]
	assert 'if [ "${active_snapshot_incomplete}" != "true" ] && type review_sweep_head_desync_idle_pass' in prefilter
	for label in ('"ai:merge-queued"', '$lease', '"ai:claude-capacity-wait"', '"e2e-smoke-test"'):
		assert label in prefilter
	assert 'awk "${SKIP_AI_BODY_AWK}"' in prefilter
	assert 'active_review_runs["${head_desync_idle_wf}:${head_desync_idle_key}"]' in prefilter
	assert 'for head_desync_idle_key in "${head_desync_idle_ref}" "pr:${head_desync_idle_number}"' in prefilter
	assert 'echo "AUTOFIX_SWEEP_SKIP pr=#${pr_number} reason=head_desync trigger=idle head_ref=${head_ref}"' in sweep
	# The helper carries its own defaults (CLAUDE.md §8).
	helper = ROUND_CAP.read_text(encoding="utf-8")
	assert '"${PR_HEAD_DESYNC_IDLE_HOURS:-6}"' in helper
	assert '"${PR_HEAD_DESYNC_IDLE_MAX_PER_TICK:-10}"' in helper


def test_readme_lists_the_idle_settings() -> None:
	text = README.read_text(encoding="utf-8")
	assert "| `PR_HEAD_DESYNC_IDLE_HOURS` |" in text
	assert "| `PR_HEAD_DESYNC_IDLE_MAX_PER_TICK` |" in text


def test_idle_agents_fragment_exists() -> None:
	# Read through the fold-safe helper: a release fold deletes the fragment.
	text = fragment_or_agents_text(REPO_ROOT / "agents.d" / "10734-pr-head-desync-idle.md")
	assert documents_section(text, "Workflow architecture")
	assert "review_sweep_head_desync_idle_pass" in text
	# Only the architecture entry carries this headline: agents.md's log
	# registry also names the helper, so the two checks above pass without it.
	assert "Idle PR head desync pass (issue #10734" in text


def test_idle_pass_trims_a_state_the_reader_would_reject(tmp_path: Path) -> None:
	# The reader discards a file over 65,536 bytes; the writer must never
	# produce one. 850 recent entries plus 10 fresh checks cross 65,000 bytes.
	import time
	now = int(time.time())
	state = tmp_path / "idle" / "state.json"
	state.parent.mkdir()
	checked = {str(10000 + i): {"at": now - 60 - i, "head": OLD} for i in range(850)}
	checked["10001"]["desync"] = True
	state.write_text(json.dumps({"v": 1, "checked": checked}, separators=(",", ":")), encoding="utf-8")
	assert state.stat().st_size <= 65536
	prs = [_pr(n) for n in range(20001, 20011)]
	result = _idle(tmp_path, prs, tip=OLD)
	assert result.returncode == 0
	assert "outcome=state_unreadable" not in result.stderr
	assert "outcome=state_oversize" in result.stderr and "trigger=idle" in result.stderr
	assert state.stat().st_size <= 65536
	kept = _state(tmp_path)["checked"]
	assert len(kept) == 700
	assert kept["10001"]["desync"] is True
	assert all(str(n) in kept for n in range(20001, 20011))
	# The next tick reads the trimmed file back without a warning.
	result = _idle(tmp_path, prs, tip=OLD)
	assert "outcome=state_unreadable" not in result.stderr


# ---------------------------------------------------------------------------
# Caller tag and the poller's idle pass (issue #10834)
# ---------------------------------------------------------------------------


def _desync_lines(result: subprocess.CompletedProcess) -> list[str]:
	return [line for line in result.stderr.splitlines() if "REVIEW_SWEEP_HEAD_DESYNC" in line]


def test_idle_pass_caller_tag_only_when_set(tmp_path: Path) -> None:
	plain_dir = tmp_path / "a"
	plain_dir.mkdir()
	plain = _idle(plain_dir, [_pr(5)], tip=OLD)
	lines = _desync_lines(plain)
	assert lines and not any("caller=" in line for line in lines)
	assert f"REVIEW_SWEEP_HEAD_DESYNC outcome=in_sync pr=#5 pr_head={OLD} trigger=idle" in lines
	tagged_dir = tmp_path / "b"
	tagged_dir.mkdir()
	tagged = _idle(tagged_dir, [_pr(5)], tip=OLD, REVIEW_SWEEP_HEAD_DESYNC_CALLER="poll")
	lines = _desync_lines(tagged)
	assert f"REVIEW_SWEEP_HEAD_DESYNC outcome=in_sync pr=#5 pr_head={OLD} trigger=idle caller=poll" in lines
	assert all(line.count("trigger=idle caller=poll") == 1 for line in lines)
	assert _summary(tagged).startswith("REVIEW_SWEEP_HEAD_DESYNC outcome=idle_pass trigger=idle caller=poll candidates=1")
	invalid_dir = tmp_path / "c"
	invalid_dir.mkdir()
	invalid = _idle(invalid_dir, [_pr(5)], tip=OLD, REVIEW_SWEEP_HEAD_DESYNC_CALLER="Poll!")
	assert not any("caller=" in line for line in _desync_lines(invalid))
	# The capped path sets no trigger, so it never carries the caller either.
	capped_dir = tmp_path / "d"
	capped_dir.mkdir()
	assert "caller=" not in _check(capped_dir, REVIEW_SWEEP_HEAD_DESYNC_CALLER="poll").stderr


def _entry(number: int, *, head_sha: str = OLD, updated_at: str = IDLE_AT, labels: list[str] | None = None,
		draft: bool = False, cross: str = "false", skip_ai: bool = False, labels_complete: bool = True) -> dict:
	return {
		"oid": head_sha,
		"ref": f"ai/issue-{number + 100}",
		"updated_at": updated_at,
		"draft": draft,
		"cross": cross,
		"owner": "o",
		"labels": labels or [],
		"labels_complete": labels_complete,
		"closing_total": 0,
		"closing_seen": 0,
		"linked_pipeline": False,
		"comments": [],
		"skip_ai": skip_ai,
	}


def _poller(tmp_path: Path, entries: dict[int, dict], *, runs: list | None = None, runs_source: str = "live",
		repo: str = "o/r", tip: str = NEW, heads: tuple[str, ...] = (OLD,), flags: tuple[str, ...] = (),
		stage_helper: bool = True, extra: dict[int, dict] | None = None, **env: str) -> subprocess.CompletedProcess:
	"""Run the poller's real _poll_head_desync_idle_pass against the fake gh."""
	(tmp_path / "branch_tip").write_text(tip + "\n", encoding="utf-8")
	_heads(tmp_path, *heads)
	_flags(tmp_path, *flags)
	(tmp_path / "runs.json").write_text(json.dumps({"workflow_runs": runs or []}), encoding="utf-8")
	(tmp_path / "entries.tsv").write_text(
		"".join(f"{number}\t{json.dumps(entry, separators=(',', ':'))}\n" for number, entry in entries.items()),
		encoding="utf-8")
	(tmp_path / "extra.tsv").write_text(
		"".join(f"{number}\t{json.dumps(entry, separators=(',', ':'))}\n" for number, entry in (extra or {}).items()),
		encoding="utf-8")
	if stage_helper:
		(tmp_path / "scripts").mkdir(exist_ok=True)
		shutil.copy(ROUND_CAP, tmp_path / "scripts" / "review_sweep_round_cap.sh")
	script = POLLER.read_text(encoding="utf-8")
	start = script.index("_poll_head_desync_idle_pass()\n{")
	function = script[start:script.index("\n}\n", start) + 3]
	harness = (
		f'source "{GH_HELPERS}"; {TG_STUBS}\n'
		'_load_actions_runs_cached() { _ACTIONS_RUNS_BLOB_SOURCE="${FAKE_RUNS_SOURCE}"; '
		'if [ "${_ACTIONS_RUNS_FORCE_LIVE:-false}" = true ]; then echo forced >> "${FAKE_GH_DIR}/forced.log"; '
		'echo "${AI_MEMORY_ENABLED:-unset}" >> "${FAKE_GH_DIR}/memory.log"; '
		'_ACTIONS_RUNS_BLOB_SOURCE="${FAKE_FORCED_SOURCE:-${FAKE_RUNS_SOURCE}}"; fi; '
		'ACTIONS_QUEUED_TOTAL="${FAKE_QUEUED_TOTAL-0}"; cat "${FAKE_GH_DIR}/runs.json"; }\n'
		f"{function}\n"
		"set -euo pipefail\n"
		"declare -A _STANDALONE_ISSUELESS_RETRY_STATE=()\n"
		"while IFS=$'\\t' read -r n e; do _STANDALONE_ISSUELESS_RETRY_STATE[\"${n}\"]=\"${e}\"; done < \"${FAKE_GH_DIR}/entries.tsv\"\n"
		"declare -A _POLL_HEAD_DESYNC_IDLE_EXTRA_STATE=()\n"
		"while IFS=$'\\t' read -r n e; do _POLL_HEAD_DESYNC_IDLE_EXTRA_STATE[\"${n}\"]=\"${e}\"; done < \"${FAKE_GH_DIR}/extra.tsv\"\n"
		"_conflict_sweep_list_failed=false\n"
		"_STANDALONE_ISSUELESS_RETRY_PREFETCH_FAILED=\"${FAKE_PREFETCH_FAILED:-false}\"\n"
		"STANDALONE_PRS=\"${FAKE_STANDALONE_PRS:-}\"\n"
		"declare -A _POLL_HEAD_DESYNC_IDLE_SKIP=()\n"
		"_poll_head_desync_idle_pass\n"
		"echo \"rc=$?\"\n"
		"for k in \"${!_POLL_HEAD_DESYNC_IDLE_SKIP[@]}\"; do echo \"SKIP ${k}\"; done\n"
		"echo \"SOURCE ${_ACTIONS_RUNS_BLOB_SOURCE:-}\"\n"
	)
	return subprocess.run(["bash", "-c", harness, "poller"],
		env=_env(tmp_path, GITHUB_REPOSITORY=repo, FAKE_RUNS_SOURCE=runs_source, **env),
		capture_output=True, text=True, cwd=tmp_path, check=False)


def _skips(result: subprocess.CompletedProcess) -> list[int]:
	return sorted(int(line.split()[1]) for line in result.stdout.splitlines() if line.startswith("SKIP "))


def _poll_state(tmp_path: Path) -> dict:
	return json.loads((tmp_path / "pr-head-desync-idle-poll" / "state.json").read_text(encoding="utf-8"))


def test_poller_idle_pass_resyncs_an_idle_desynced_consumer_pr(tmp_path: Path) -> None:
	(tmp_path / "update_branch_expected").write_text(NEW, encoding="utf-8")
	result = _poller(tmp_path, {5: _entry(5)}, heads=(OLD, OLD, OTHER))
	assert "rc=0" in result.stdout, result.stderr
	assert _skips(result) == [5]
	puts = [json.loads(line) for line in _lines(tmp_path, "update_branch.log")]
	assert len(puts) == 1 and f"expected_head_sha={NEW}" in puts[0]
	assert (f"REVIEW_SWEEP_HEAD_DESYNC outcome=resynced pr=#5 pr_head={OLD} branch_tip={NEW} pr_head_new={OTHER} "
		"trigger=idle caller=poll") in result.stderr
	assert "REVIEW_SWEEP_HEAD_DESYNC outcome=idle_pass trigger=idle caller=poll candidates=1" in result.stderr
	assert not _lines(tmp_path, "comments.log") and not _lines(tmp_path, "labels.log")
	assert _poll_state(tmp_path)["checked"]["5"]["head"] == OLD


def test_poller_idle_pass_failed_read_does_not_stop_later_prs(tmp_path: Path) -> None:
	# PR #5 is checked first (older updated_at) and its ref read fails; PR #6
	# is still checked in the same tick and resynced.
	(tmp_path / "update_branch_expected").write_text(NEW, encoding="utf-8")
	entries = {5: _entry(5), 6: _entry(6, updated_at="2026-01-02T00:00:00Z")}
	result = _poller(tmp_path, entries, heads=(OLD, OLD, OTHER), flags=("ref_fails_issue-105",))
	assert "rc=0" in result.stdout, result.stderr
	assert "REVIEW_SWEEP_HEAD_DESYNC outcome=read_failed pr=#5 rc=1 trigger=idle caller=poll" in result.stderr
	assert "REVIEW_SWEEP_HEAD_DESYNC outcome=resynced pr=#6" in result.stderr
	assert _ref_calls(tmp_path) == 2
	assert _skips(result) == [6]
	assert sorted(_poll_state(tmp_path)["checked"]) == ["5", "6"]


ACTIVE_REVIEW_RUN = {
	"status": "in_progress",
	"event": "workflow_dispatch",
	"path": ".github/workflows/internal-review.yml",
	"head_branch": "main",
	"display_title": "Internal: AI Review & Autofix [pr:5]",
}


@pytest.mark.parametrize("case, entry, kwargs, reason", [
	("held_label", _entry(5, labels=["ai:merge-queued"]), {}, None),
	("lease_label", _entry(5, labels=["ai:merge-lease-wait"]), {}, None),
	("capacity_label", _entry(5, labels=["ai:claude-capacity-wait"]), {}, None),
	("smoke_label", _entry(5, labels=["e2e-smoke-test"]), {}, None),
	("draft", _entry(5, draft=True), {}, None),
	("skip_ai", _entry(5, skip_ai=True), {}, None),
	("active_review_run", _entry(5), {"runs": [ACTIVE_REVIEW_RUN]}, None),
	("fork", _entry(5, cross="true"), {}, None),
	("source_repo", _entry(5), {"repo": "shubhodeep1/coding-workflows"}, "sweep_owned"),
	("fallback_runs", _entry(5), {"runs_source": "fallback"}, "active_runs_unknown"),
	("ttl_hit_runs", _entry(5), {"runs_source": "ttl_hit"}, "active_runs_unknown"),
	("etag_304_runs", _entry(5), {"runs_source": "etag_304"}, "active_runs_unknown"),
	("queued_read_failed", _entry(5), {"FAKE_QUEUED_TOTAL": ""}, "active_runs_unknown"),
	("queued_page_capped", _entry(5), {"FAKE_QUEUED_TOTAL": "51"}, "active_runs_unknown"),
	("self_run_missing", _entry(5), {"GITHUB_RUN_ID": "999"}, "active_runs_unknown"),
	("labels_truncated", _entry(5, labels_complete=False), {}, None),
	("guard_off", _entry(5), {"PR_HEAD_DESYNC_GUARD_ENABLED": "False"}, "disabled"),
	("idle_hours_zero", _entry(5), {"PR_HEAD_DESYNC_IDLE_HOURS": "0"}, "idle_disabled"),
	("idle_cap_zero", _entry(5), {"PR_HEAD_DESYNC_IDLE_MAX_PER_TICK": "0"}, "idle_cap_zero"),
	("helper_missing", _entry(5), {"stage_helper": False}, "helper_missing"),
])
def test_poller_idle_pass_prefilter_reads_nothing(tmp_path: Path, case: str, entry: dict, kwargs: dict,
		reason: str | None) -> None:
	result = _poller(tmp_path, {5: entry}, **kwargs)
	assert "rc=0" in result.stdout, (case, result.stderr)
	assert _ref_calls(tmp_path) == 0, case
	assert _skips(result) == [], case
	if reason:
		assert f"REVIEW_SWEEP_HEAD_DESYNC outcome=skipped reason={reason}" in result.stderr, (case, result.stderr)
		assert "trigger=idle caller=poll" in result.stderr
	else:
		# Forks and unknown-origin PRs are dropped before the runs load.
		expected = "candidates=0 idle=0 recent=0 checked=0"
		assert f"outcome=idle_pass trigger=idle caller=poll {expected}" in result.stderr, (case, result.stderr)


def test_poller_wires_the_idle_pass() -> None:
	poller = POLLER.read_text(encoding="utf-8")
	function = poller[poller.index("_poll_head_desync_idle_pass()\n{"):]
	function = function[:function.index("\n}\n")]
	assert "REVIEW_SWEEP_HEAD_DESYNC_CALLER=poll review_sweep_head_desync_idle_pass" in function
	assert '"${RUNNER_TEMP:-/tmp}/pr-head-desync-idle-poll/state.json"' in function
	assert 'source "${hdi_helper}"' in function
	assert '"shubhodeep1/coding-workflows"' in function and "reason=sweep_owned" in function
	for label in ('"ai:merge-queued"', "$lease", '"ai:claude-capacity-wait"', '"e2e-smoke-test"'):
		assert label in function
	assert "$e.draft == false" in function and "$e.skip_ai == false" in function
	assert '$e.cross == "false"' in function
	assert "(ai-review|internal-review|review_autofix)\\\\.yml" in function
	assert '"pr:" + ($n | tostring)' in function
	assert "_load_actions_runs_cached" in function and "ACTIONS_QUEUED_TOTAL" in function
	# The call runs once, after the batch and before the conflict loop.
	call = "\t_poll_head_desync_idle_pass || true\n"
	assert poller.count(call) == 1
	loop = "for (( sidx=0; sidx<STANDALONE_COUNT; sidx++ )); do"
	assert poller.index("_STANDALONE_ISSUELESS_RETRY_STATE[\"${_standalone_num}\"]=") < poller.index(call) < poller.index(loop)
	assert "number ${_standalone_text_fields}state headRefName headRefOid" in poller
	assert '_standalone_text_fields="title body "' in poller
	assert "labels(first: 30) { totalCount nodes { name } }" in poller
	assert "$e.labels_complete == true" in function
	assert '"${_ACTIONS_RUNS_BLOB_SOURCE:-}" = "live"' in function and "_CONFLICT_DISPATCH_TRACKER" in function
	# The pending-triage pass skips them as well.
	assert '_POLL_HEAD_DESYNC_IDLE_SKIP["${idg_pr}"]:-' in poller
	# All four per-PR passes skip what the pass printed.
	for key in ('"${S_PR}"', '"${N_PR}"', '"${pr}"'):
		assert f"_POLL_HEAD_DESYNC_IDLE_SKIP[{key}]:-" in poller
	assert poller.count('_POLL_HEAD_DESYNC_IDLE_SKIP["${pr}"]:-') == 2
	# The poller's [skip ai] body check equals the sweep's.
	import re
	sweep = SWEEP_WF.read_text(encoding="utf-8")
	ours = re.search(r"POLL_HEAD_DESYNC_IDLE_SKIP_AI_BODY_AWK='([^']*)'", poller)
	theirs = re.search(r"SKIP_AI_BODY_AWK='([^']*)'", sweep)
	assert ours and theirs and ours.group(1) == theirs.group(1)
	# Workflow: optional staging, cache restore/save, env forwarding.
	wf = POLL_WF.read_text(encoding="utf-8")
	stage = wf[wf.index("- name: Stage workflow support files"):]
	stage = stage[:stage.index("\n      - name: ")]
	assert "for f in orchestrate_stall_retired_conflict.sh review_sweep_round_cap.sh; do" in stage
	restore = wf.index("- name: Restore PR head desync idle poller state")
	process = wf.index("- name: Process each tracking issue")
	sweep_step = wf.index("- name: Run standalone PR sweeps without active projects")
	save = wf.index("- name: Save PR head desync idle poller state")
	assert restore < process < sweep_step < save
	assert "uses: actions/cache/restore@" in wf[restore:process]
	assert "restore-keys: pr-head-desync-idle-poll-v1-" in wf[restore:process]
	save_block = wf[save:save + 400]
	assert "uses: actions/cache/save@" in save_block
	assert "key: pr-head-desync-idle-poll-v1-${{ github.run_id }}-${{ github.run_attempt }}" in save_block
	assert "${{ runner.temp }}/pr-head-desync-idle-poll" in save_block
	steps = (wf[process:wf.index("\n      - name: ", process + 10)], wf[sweep_step:save])
	for step in steps:
		assert "PR_HEAD_DESYNC_GUARD_ENABLED: ${{ vars.PR_HEAD_DESYNC_GUARD_ENABLED || 'true' }}" in step
		assert "PR_HEAD_DESYNC_RESYNC_ENABLED: ${{ vars.PR_HEAD_DESYNC_RESYNC_ENABLED || 'true' }}" in step
		assert "PR_HEAD_DESYNC_IDLE_HOURS: ${{ vars.PR_HEAD_DESYNC_IDLE_HOURS || '6' }}" in step
		assert "PR_HEAD_DESYNC_IDLE_MAX_PER_TICK: ${{ vars.PR_HEAD_DESYNC_IDLE_MAX_PER_TICK || '10' }}" in step


def test_poller_idle_docs() -> None:
	text = README.read_text(encoding="utf-8")
	for name in ("PR_HEAD_DESYNC_IDLE_HOURS", "PR_HEAD_DESYNC_IDLE_MAX_PER_TICK"):
		row = next(line for line in text.splitlines() if line.startswith(f"| `{name}` |"))
		assert "coding-workflows only" not in row and "orchestrate_poll.yml" in row
	fragment = fragment_or_agents_text(REPO_ROOT / "agents.d" / "10834-poller-head-desync-idle.md")
	assert documents_section(fragment, "Workflow architecture")
	assert "_poll_head_desync_idle_pass" in fragment


def test_poller_idle_pass_pr_title_does_not_mark_another_pr_active(tmp_path: Path) -> None:
	# A pull_request run's display title is the author's PR title; only a
	# dispatched wrapper run's exact name marks a PR as under review.
	run = {"status": "in_progress", "event": "pull_request", "path": ".github/workflows/ai-review.yml",
		"head_branch": "feature/x", "display_title": "AI Review [pr:5]"}
	result = _poller(tmp_path, {5: _entry(5)}, runs=[run], tip=OLD)
	assert "rc=0" in result.stdout, result.stderr
	assert _ref_calls(tmp_path) == 1


def test_poller_idle_pass_skips_prs_dispatched_this_tick(tmp_path: Path) -> None:
	tracker = tmp_path / "tracker"
	tracker.write_text("5\nrb-judge:6\n", encoding="utf-8")
	result = _poller(tmp_path, {5: _entry(5), 6: _entry(6)}, tip=OLD, _CONFLICT_DISPATCH_TRACKER=str(tracker))
	assert "rc=0" in result.stdout, result.stderr
	# PR #5 had a review dispatch and PR #6 a review-blocked judge dispatch
	# this tick: both count as under review, so neither is checked.
	assert _ref_calls(tmp_path) == 0
	assert "pr=#6" not in result.stderr and "pr=#5" not in result.stderr
	# Neither is due, so no runs are read at all.
	assert not _lines(tmp_path, "forced.log")


def test_poller_idle_pass_forces_one_live_reload_of_a_cached_blob(tmp_path: Path) -> None:
	# A ttl_hit memo (often the cache an earlier step of this run wrote) gets
	# one forced live reload instead of skipping the pass.
	result = _poller(tmp_path, {5: _entry(5)}, runs_source="ttl_hit", tip=OLD, FAKE_FORCED_SOURCE="live")
	assert "rc=0" in result.stdout, result.stderr
	assert _lines(tmp_path, "forced.log") == ["forced"]
	# The forced reload runs with ai-memory off.
	assert _lines(tmp_path, "memory.log") == ["false"]
	assert _ref_calls(tmp_path) == 1
	assert "reason=active_runs_unknown" not in result.stderr


def test_poller_idle_pass_ignores_a_wedged_queued_review_run(tmp_path: Path) -> None:
	# Issue #11947 (§33.D): a review run queued past ZOMBIE_RUN_MAX_QUEUED_HOURS
	# is wedged and never holds the PR; a fresh queued run still does.
	from datetime import datetime, timedelta, timezone

	def queued(run_id: int, hours: int) -> dict:
		created = (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
		return dict(ACTIVE_REVIEW_RUN, id=run_id, status="queued", created_at=created)

	wedged_dir = tmp_path / "wedged"
	wedged_dir.mkdir()
	result = _poller(wedged_dir, {5: _entry(5)}, runs=[queued(43095142301, 25)], tip=OLD)
	assert "rc=0" in result.stdout, result.stderr
	assert "outcome=idle_pass trigger=idle caller=poll candidates=1 idle=1 recent=0 checked=1 " in result.stderr, result.stderr
	assert ("ZOMBIE_RUN_IGNORED run=43095142301 workflow=.github/workflows/internal-review.yml age_h=25 "
		"guard=head_desync_review_active") in result.stderr, result.stderr
	fresh_dir = tmp_path / "fresh"
	fresh_dir.mkdir()
	result = _poller(fresh_dir, {5: _entry(5)}, runs=[queued(7, 1)], tip=OLD)
	assert "rc=0" in result.stdout, result.stderr
	assert "outcome=idle_pass trigger=idle caller=poll candidates=0 idle=0 recent=0 checked=0 " in result.stderr, result.stderr
	assert "ZOMBIE_RUN_IGNORED" not in result.stderr
	# The kill switch restores the legacy hold.
	off_dir = tmp_path / "off"
	off_dir.mkdir()
	result = _poller(off_dir, {5: _entry(5)}, runs=[queued(43095142301, 25)], tip=OLD, ZOMBIE_RUN_MAX_QUEUED_HOURS="0")
	assert "rc=0" in result.stdout, result.stderr
	assert "outcome=idle_pass trigger=idle caller=poll candidates=0 idle=0 recent=0 checked=0 " in result.stderr, result.stderr


def test_poller_idle_pass_keeps_sticky_skips_when_runs_are_unknown(tmp_path: Path) -> None:
	state_dir = tmp_path / "pr-head-desync-idle-poll"
	state_dir.mkdir()
	(state_dir / "state.json").write_text(json.dumps({"v": 1, "checked": {
		"5": {"at": 1, "head": OLD, "desync": True},
		"6": {"at": 1, "head": NEW, "desync": True},
		"7": {"at": 1, "head": OLD}}}), encoding="utf-8")
	entries = {5: _entry(5, labels=["ai:needs-human"]), 6: _entry(6), 7: _entry(7)}
	result = _poller(tmp_path, entries, runs_source="fallback")
	assert "rc=0" in result.stdout, result.stderr
	assert "reason=active_runs_unknown" in result.stderr
	assert _ref_calls(tmp_path) == 0
	# Only the same-head desync entry is skipped; #6 moved, #7 was in sync.
	assert _skips(result) == [5]
	assert "outcome=skipped reason=desync_confirmed pr=#5 trigger=idle caller=poll" in result.stderr


def test_poller_idle_pass_counts_lost_runner_reruns_as_active(tmp_path: Path) -> None:
	result = _poller(tmp_path, {5: _entry(5), 6: _entry(6)}, tip=OLD, _REVIEW_RUNNER_LOST_RERUN_PRS=" 5")
	assert "rc=0" in result.stdout, result.stderr
	assert _ref_calls(tmp_path) == 1
	assert "pr=#6" in result.stderr and "pr=#5" not in result.stderr


def test_poller_idle_pass_prefers_the_verified_support_copy(tmp_path: Path) -> None:
	# A worktree copy (an integration branch's tracked file after a judge
	# checkout) is never sourced while a verified support checkout exists.
	(tmp_path / ".codex-workflow-src" / "scripts").mkdir(parents=True)
	result = _poller(tmp_path, {5: _entry(5)}, tip=OLD)
	assert "reason=helper_missing" in result.stderr and _ref_calls(tmp_path) == 0
	shutil.copy(ROUND_CAP, tmp_path / ".codex-workflow-src" / "scripts" / "review_sweep_round_cap.sh")
	(tmp_path / "scripts" / "review_sweep_round_cap.sh").write_text("exit 7\n", encoding="utf-8")
	# stage_helper=False keeps the worktree sentinel, so sourcing it would fail.
	result = _poller(tmp_path, {5: _entry(5)}, tip=OLD, stage_helper=False)
	assert "rc=0" in result.stdout, result.stderr
	assert _ref_calls(tmp_path) == 1


def test_poller_idle_pass_keeps_state_of_prs_from_a_failed_batch(tmp_path: Path) -> None:
	state_dir = tmp_path / "pr-head-desync-idle-poll"
	state_dir.mkdir()
	(state_dir / "state.json").write_text(json.dumps({"v": 1, "checked": {
		"8": {"at": 1, "head": OLD, "desync": True},
		"9": {"at": 1, "head": OLD, "desync": True}}}), encoding="utf-8")
	result = _poller(tmp_path, {5: _entry(5)}, tip=OLD, FAKE_PREFETCH_FAILED="true",
		FAKE_STANDALONE_PRS=json.dumps([{"number": 5}, {"number": 8}]))
	assert "rc=0" in result.stdout, result.stderr
	checked = _poll_state(tmp_path)["checked"]
	# #8 is still listed (its batch failed): kept; #9 is gone: pruned.
	assert "8" in checked and "9" not in checked
	assert _skips(result) == []


def test_poller_idle_pass_failed_batch_keeps_sticky_skip_on_listing_head(tmp_path: Path) -> None:
	listing = [{"number": 5, "headRefOid": OLD}, {"number": 8, "headRefOid": OLD}, {"number": 9, "headRefOid": NEW}]
	dirs = []
	for name in ("live", "unknown"):
		state_dir = tmp_path / name / "pr-head-desync-idle-poll"
		state_dir.mkdir(parents=True)
		(state_dir / "state.json").write_text(json.dumps({"v": 1, "checked": {
			"8": {"at": 1, "head": OLD, "desync": True},
			"9": {"at": 1, "head": OLD, "desync": True}}}), encoding="utf-8")
		dirs.append(tmp_path / name)
	result = _poller(dirs[0], {5: _entry(5)}, tip=OLD, FAKE_PREFETCH_FAILED="true",
		FAKE_STANDALONE_PRS=json.dumps(listing))
	assert "rc=0" in result.stdout, result.stderr
	# #8 (failed batch) is still parked on its listing head; #9 moved.
	assert _skips(result) == [8]
	assert _ref_calls(dirs[0]) == 1
	# The same rows hold when the active runs are unknown.
	fallback = _poller(dirs[1], {5: _entry(5)}, runs_source="fallback", FAKE_PREFETCH_FAILED="true",
		FAKE_STANDALONE_PRS=json.dumps(listing))
	assert "reason=active_runs_unknown" in fallback.stderr
	assert _skips(fallback) == [8]


def test_poller_idle_pass_reads_no_runs_when_nothing_is_due(tmp_path: Path) -> None:
	state_dir = tmp_path / "pr-head-desync-idle-poll"
	state_dir.mkdir()
	now = int(time.time())
	(state_dir / "state.json").write_text(json.dumps({"v": 1, "checked": {
		"5": {"at": now, "head": OLD},
		"6": {"at": 1, "head": OLD, "desync": True}}}), encoding="utf-8")
	# #5 was checked on this head just now; #6 is parked (ai:needs-human).
	entries = {5: _entry(5), 6: _entry(6, labels=["ai:needs-human"])}
	result = _poller(tmp_path, entries, runs_source="fallback")
	assert "rc=0" in result.stdout, result.stderr
	assert "reason=active_runs_unknown" not in result.stderr
	assert not _lines(tmp_path, "forced.log")
	assert _ref_calls(tmp_path) == 0
	assert _skips(result) == [6]


def test_poller_idle_pass_proceeds_when_its_own_run_is_listed(tmp_path: Path) -> None:
	own = {"id": 999, "status": "in_progress", "event": "schedule", "path": ".github/workflows/orchestrate_poll.yml",
		"head_branch": "main", "display_title": "poll"}
	result = _poller(tmp_path, {5: _entry(5)}, runs=[own], tip=OLD, GITHUB_RUN_ID="999")
	assert "rc=0" in result.stdout, result.stderr
	assert "reason=active_runs_unknown" not in result.stderr
	assert _ref_calls(tmp_path) == 1


def test_poller_idle_pass_covers_integration_branch_prs(tmp_path: Path) -> None:
	# A sub-issue PR into orchestrator/project-* is fed through the extra map.
	(tmp_path / "update_branch_expected").write_text(NEW, encoding="utf-8")
	result = _poller(tmp_path, {}, extra={7: _entry(7)}, heads=(OLD, OLD, OTHER))
	assert "rc=0" in result.stdout, result.stderr
	assert _skips(result) == [7]
	assert "REVIEW_SWEEP_HEAD_DESYNC outcome=resynced pr=#7" in result.stderr


def test_poller_idle_pass_refuses_an_untrusted_support_root(tmp_path: Path) -> None:
	real = tmp_path / "elsewhere" / "scripts"
	real.mkdir(parents=True)
	shutil.copy(ROUND_CAP, real / "review_sweep_round_cap.sh")
	(tmp_path / ".codex-workflow-src").symlink_to(tmp_path / "elsewhere")
	result = _poller(tmp_path, {5: _entry(5)}, tip=OLD)
	assert "reason=helper_missing" in result.stderr and _ref_calls(tmp_path) == 0


def test_poller_idle_pass_keeps_sticky_skip_of_a_parked_pr_the_filter_drops(tmp_path: Path) -> None:
	# Parked on an earlier tick; ai:needs-human pushed it past 30 labels, so the
	# filter drops it. Its same-head park must still be printed.
	state_dir = tmp_path / "pr-head-desync-idle-poll"
	state_dir.mkdir()
	(state_dir / "state.json").write_text(json.dumps({"v": 1, "checked": {
		"5": {"at": 1, "head": OLD, "desync": True}}}), encoding="utf-8")
	entries = {5: _entry(5, labels=["ai:needs-human"], labels_complete=False)}
	result = _poller(tmp_path, entries)
	assert "rc=0" in result.stdout, result.stderr
	assert _skips(result) == [5]
	assert _ref_calls(tmp_path) == 0
	assert "outcome=skipped reason=desync_confirmed pr=#5" in result.stderr


def test_poller_idle_pass_refuses_a_support_checkout_off_the_pin(tmp_path: Path) -> None:
	(tmp_path / ".codex-workflow-src" / "scripts").mkdir(parents=True)
	shutil.copy(ROUND_CAP, tmp_path / ".codex-workflow-src" / "scripts" / "review_sweep_round_cap.sh")
	# The fake git answers rev-parse with local_head.
	(tmp_path / "local_head").write_text(OTHER + "\n", encoding="utf-8")
	result = _poller(tmp_path, {5: _entry(5)}, tip=OLD, SCRIPT_REF=NEW)
	assert "reason=helper_missing" in result.stderr and _ref_calls(tmp_path) == 0
	(tmp_path / "local_head").write_text(NEW + "\n", encoding="utf-8")
	result = _poller(tmp_path, {5: _entry(5)}, tip=OLD, SCRIPT_REF=NEW)
	assert "reason=helper_missing" not in result.stderr and _ref_calls(tmp_path) == 1


def test_poller_idle_pass_skips_the_reload_when_the_memo_is_capped(tmp_path: Path) -> None:
	# This tick's memo was read live and lists more queued runs than the
	# 50-row queued page: a reload would fail the gate too.
	result = _poller(tmp_path, {5: _entry(5)}, _ACTIONS_RUNS_BLOB_READY="true",
		_ACTIONS_RUNS_BLOB_SOURCE="live", ACTIONS_QUEUED_TOTAL="60")
	assert "rc=0" in result.stdout, result.stderr
	assert not _lines(tmp_path, "forced.log")
	assert "reason=active_runs_unknown source=live queued_total=60" in result.stderr
	assert _ref_calls(tmp_path) == 0


def test_poller_idle_pass_restores_the_memo_after_a_failed_reload(tmp_path: Path) -> None:
	result = _poller(tmp_path, {5: _entry(5)}, runs_source="fallback", _ACTIONS_RUNS_BLOB_READY="true",
		_ACTIONS_RUNS_BLOB_SOURCE="live", ACTIONS_QUEUED_TOTAL="3")
	assert "rc=0" in result.stdout, result.stderr
	assert _lines(tmp_path, "forced.log") == ["forced"]
	assert "reason=active_runs_unknown source=fallback" in result.stderr
	assert "SOURCE live" in result.stdout.splitlines()


def test_poller_tracking_loop_and_batch_honour_the_idle_pass() -> None:
	poller = POLLER.read_text(encoding="utf-8")
	# The tracking loop's conflict path skips a PR parked on its current head.
	loop = poller[poller.index('is ai:merge-queued (merge train); skipping conflict dispatch until released."'):]
	loop = loop[:loop.index('pulls/${IP_PR}/update-branch"')]
	assert "pr-head-desync-idle-poll/state.json" in loop and ".desync == true and .head == $head" in loop
	# The skip honours the pass's switches, so turning the pass off releases parks.
	assert '"${PR_HEAD_DESYNC_GUARD_ENABLED:-true}"' in loop and "^(false|0|no|off)$" in loop
	assert '"${PR_HEAD_DESYNC_IDLE_HOURS:-6}" =~ ^0+$' in loop
	assert '"${PR_HEAD_DESYNC_IDLE_MAX_PER_TICK:-10}" =~ ^0+$' in loop
	assert "(.v // 0) == 1" in loop and "-le 65536" in loop
	# Final PRs are not read for the pass; the idle-only fields follow the switches.
	assert '[[ "${_standalone_ref}" != orchestrator/project-* ]]' in poller
	assert poller.count('[ "${_poll_hdi_fields_on}" = "true" ]') == 3
