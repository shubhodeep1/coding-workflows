"""Exercise the SHA-bound status and stale auto-merge gate without GitHub."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parent.parent
HELPER = ROOT / "scripts" / "review_head_gate.sh"
HEAD = "a" * 40
NEW_HEAD = "b" * 40
FAKE_GH = '''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_GH_LOG"], "a") as out:
    out.write(json.dumps(args) + "\\n")
if args[:2] == ["api", "repos/o/r/pulls/42"]:
    if os.environ.get("FAKE_FAIL") == "read": sys.exit(1)
    print(json.dumps({"state": "open", "head": {"sha": os.environ.get("FAKE_HEAD", "a" * 40)},
        "auto_merge": {"enabled_by": {"login": "bot"}} if os.environ.get("FAKE_ENABLED") == "true" else None}))
if "--disable-auto" in args and os.environ.get("FAKE_FAIL") == "disable": sys.exit(1)
if "statuses/" in " ".join(args) and os.environ.get("FAKE_FAIL") == "status": sys.exit(1)
'''


def _run(tmp_path: Path, **overrides: str) -> tuple[subprocess.CompletedProcess[str], list[list[str]]]:
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir()
	gh_path = bin_dir / "gh"
	gh_path.write_text(FAKE_GH, encoding="utf-8")
	gh_path.chmod(0o755)
	log_path = tmp_path / "gh.log"
	env = {
		**os.environ,
		"PATH": f"{bin_dir}:{os.environ['PATH']}",
		"FAKE_GH_LOG": str(log_path),
		"GH_RETRY_MAX_ATTEMPTS": "1",
		"REPOSITORY": "o/r",
		"PR_NUMBER": "42",
		"EVENT_NAME": "pull_request",
		"EVENT_ACTION": "synchronize",
		"PR_EVENT_HEAD_SHA": HEAD,
		"GATE_HEAD_SHA": HEAD,
		"GATE_AUTO_MERGE_ENABLED": "true",
		"DETERMINISTIC_SKIP": "false",
		"REVIEW_HEAD_GATE_STATUS_ENABLED": "true",
		"REVIEW_STALE_AUTO_MERGE_WITHDRAW_ENABLED": "true",
		**overrides,
	}
	result = subprocess.run(["bash", str(HELPER), "gate"], env=env, capture_output=True, text=True, check=False)
	calls = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()] if log_path.exists() else []
	return result, calls


def _statuses(calls: list[list[str]]) -> list[list[str]]:
	return [call for call in calls if any("/statuses/" in arg for arg in call)]


def test_synchronize_posts_pending_then_withdraws(tmp_path: Path) -> None:
	result, calls = _run(tmp_path)
	assert result.returncode == 0, result.stderr
	assert len(_statuses(calls)) == 1
	assert calls[0][:4] == ["api", "-X", "POST", f"repos/o/r/statuses/{HEAD}"]
	assert "context=ai-review/head-gate" in calls[0]
	assert "state=pending" in calls[0]
	assert calls[1] == ["pr", "merge", "42", "--repo", "o/r", "--disable-auto"]


@pytest.mark.parametrize("known,expected_read,expected_disable", [("false", False, False), ("", True, True)])
def test_cached_or_unknown_enrollment(tmp_path: Path, known: str, expected_read: bool, expected_disable: bool) -> None:
	if known == "" and shutil.which("jq") is None:
		pytest.skip("jq is required for live PR response validation")
	result, calls = _run(tmp_path, GATE_AUTO_MERGE_ENABLED=known, FAKE_ENABLED="true")
	assert result.returncode == 0
	assert any(call[:2] == ["api", "repos/o/r/pulls/42"] for call in calls) == expected_read
	assert any("--disable-auto" in call for call in calls) == expected_disable


def test_disable_failure_fails_gate(tmp_path: Path) -> None:
	result, calls = _run(tmp_path, FAKE_FAIL="disable", DETERMINISTIC_SKIP="true")
	assert result.returncode != 0
	assert "outcome=failed reason=disable_failed" in result.stdout
	assert not any("state=success" in call for call in _statuses(calls))


@pytest.mark.parametrize("action,expected", [("opened", 1), ("reopened", 0), ("synchronize", 1)])
def test_event_action(tmp_path: Path, action: str, expected: int) -> None:
	result, calls = _run(tmp_path, EVENT_ACTION=action, GATE_AUTO_MERGE_ENABLED="false")
	assert result.returncode == 0
	assert len(_statuses(calls)) == expected
	assert not any("--disable-auto" in call for call in calls)


def test_dispatch_skip_status_is_bound_to_gate_head(tmp_path: Path) -> None:
	result, calls = _run(tmp_path, EVENT_NAME="workflow_dispatch", EVENT_ACTION="", DETERMINISTIC_SKIP="true", GATE_HEAD_SHA=NEW_HEAD)
	assert result.returncode == 0
	assert len(_statuses(calls)) == 1
	assert f"repos/o/r/statuses/{NEW_HEAD}" in calls[0]
	assert "state=success" in calls[0]
	assert not any("--disable-auto" in call for call in calls)


def test_dispatch_skip_status_names_the_skip_reason(tmp_path: Path) -> None:
	# Issue #10151: the one success POST names the gate's skip reason.
	result, calls = _run(tmp_path, EVENT_NAME="workflow_dispatch", EVENT_ACTION="", DETERMINISTIC_SKIP="true",
		GATE_HEAD_SHA=NEW_HEAD, GATE_DET_SKIP_REASON="generated_chore")
	assert result.returncode == 0, result.stderr
	posts = _statuses(calls)
	assert len(posts) == 1
	assert f"repos/o/r/statuses/{NEW_HEAD}" in posts[0]
	assert "state=success" in posts[0]
	assert "description=deterministic skip: generated_chore" in posts[0]


def test_dispatch_skip_without_a_reason_keeps_the_legacy_text(tmp_path: Path) -> None:
	result, calls = _run(tmp_path, EVENT_NAME="workflow_dispatch", EVENT_ACTION="", DETERMINISTIC_SKIP="true",
		GATE_HEAD_SHA=NEW_HEAD, GATE_DET_SKIP_REASON="")
	assert result.returncode == 0, result.stderr
	posts = _statuses(calls)
	assert len(posts) == 1
	assert "description=deterministic skip evaluated this head" in posts[0]


def test_skip_awaiting_the_security_pass_posts_no_success(tmp_path: Path) -> None:
	# The workflow passes DETERMINISTIC_SKIP=false while the security pass is
	# still required; the reason alone must not post success.
	result, calls = _run(tmp_path, EVENT_NAME="workflow_dispatch", EVENT_ACTION="", DETERMINISTIC_SKIP="false",
		GATE_DET_SKIP_REASON="doc_only")
	assert result.returncode == 0, result.stderr
	assert not any("state=success" in call for call in _statuses(calls))


def test_review_autofix_passes_the_skip_reason_to_the_gate() -> None:
	text = (ROOT / ".github" / "workflows" / "review_autofix.yml").read_text(encoding="utf-8")
	step = text[text.index("        id: head_gate\n"):]
	step = step[:step.index("        run: |")]
	assert "GATE_DET_SKIP_REASON: ${{ steps.evaluate.outputs.det_skip_reason }}" in step
	assert "DETERMINISTIC_SKIP: ${{ steps.evaluate.outputs.det_skip_security_pass != 'true' && steps.evaluate.outputs.deterministic_skip || 'false' }}" in step


def test_changed_event_head_marks_both_heads_pending(tmp_path: Path) -> None:
	result, calls = _run(tmp_path, PR_EVENT_HEAD_SHA=NEW_HEAD, GATE_AUTO_MERGE_ENABLED="false")
	assert result.returncode == 0
	assert {call[3] for call in _statuses(calls)} == {f"repos/o/r/statuses/{HEAD}", f"repos/o/r/statuses/{NEW_HEAD}"}


@pytest.mark.parametrize("overrides,expected", [
	({"GATE_HEAD_SHA": "invalid", "PR_EVENT_HEAD_SHA": "invalid", "GATE_AUTO_MERGE_ENABLED": "false"}, 0),
	({"REVIEW_HEAD_GATE_STATUS_ENABLED": "false", "GATE_AUTO_MERGE_ENABLED": "false"}, 0),
	# Read case-insensitively, like the updater exemption (#9483).
	({"REVIEW_HEAD_GATE_STATUS_ENABLED": "FALSE", "GATE_AUTO_MERGE_ENABLED": "false"}, 0),
	({"REVIEW_HEAD_GATE_STATUS_ENABLED": "False", "GATE_AUTO_MERGE_ENABLED": "false"}, 0),
	({"FAKE_FAIL": "status", "GATE_AUTO_MERGE_ENABLED": "false"}, 1),
	({"REVIEW_STALE_AUTO_MERGE_WITHDRAW_ENABLED": "false"}, 1),
])
def test_status_and_withdraw_switches(tmp_path: Path, overrides: dict[str, str], expected: int) -> None:
	result, calls = _run(tmp_path, **overrides)
	assert result.returncode == 0
	assert len(_statuses(calls)) == expected
	if overrides.get("REVIEW_STALE_AUTO_MERGE_WITHDRAW_ENABLED") == "false":
		assert not any("--disable-auto" in call for call in calls)


# --- freshness-sync: may an update-branch head skip the reviewers? (#7084, Q60) ---

APPROVED = "c" * 40
MAIN_TIP = "d" * 40
MERGE_HEAD = "e" * 40
FRESHNESS_FAKE_GH = '''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_GH_LOG"], "a") as out:
    out.write(json.dumps(args) + "\\n")
path = args[1] if len(args) > 1 else ""
if path.startswith("repos/o/r/commits/"):
    if os.environ.get("FAKE_FAIL") == "commit": sys.exit(1)
    print(os.environ["FAKE_COMMIT"])
    sys.exit(0)
if path.startswith("repos/o/r/compare/"):
    if os.environ.get("FAKE_FAIL") == "compare": sys.exit(1)
    print(os.environ.get("FAKE_COMPARE_STATUS", "ahead"))
    sys.exit(0)
sys.exit(1)
'''


def _marker(sync: int = 1, *, pr: int = 42, frm: str = APPROVED, author: str = "workflow-bot", base: str | None = MAIN_TIP, merge: str | None = MERGE_HEAD) -> dict:
	bound = f" base={base} merge={merge}" if base is not None and merge is not None else ""
	return {"author_login": author, "body": f"**Branch updated from `main` before merging** (update {sync}; warning threshold 2).\n\n<!-- ai:merge-base-sync:v1 pr={pr} from={frm} sync={sync}{bound} -->"}


def _commit(parents: list[str] | None = None, *, verified: bool = True, committer: str = "web-flow") -> str:
	return json.dumps({"parents": parents if parents is not None else [APPROVED, MAIN_TIP], "verified": verified, "committer": committer})


def _freshness(tmp_path: Path, comments: list[dict], *, commit: str | None = None, **overrides: str) -> tuple[subprocess.CompletedProcess[str], list[list[str]]]:
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir(exist_ok=True)
	gh_path = bin_dir / "gh"
	gh_path.write_text(FRESHNESS_FAKE_GH, encoding="utf-8")
	gh_path.chmod(0o755)
	log_path = tmp_path / "gh.log"
	comments_file = tmp_path / "comments.json"
	comments_file.write_text(json.dumps(comments), encoding="utf-8")
	env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "FAKE_GH_LOG": str(log_path),
		"GH_RETRY_MAX_ATTEMPTS": "1", "FAKE_COMMIT": commit or _commit(), **overrides}
	result = subprocess.run(["bash", str(HELPER), "freshness-sync", "o/r", "42", MERGE_HEAD, "main", "workflow-bot", str(comments_file)],
		env=env, capture_output=True, text=True, check=False)
	calls = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()] if log_path.exists() else []
	return result, calls


def test_github_merge_of_the_approved_head_with_main_skips_review(tmp_path: Path) -> None:
	result, calls = _freshness(tmp_path, [_marker()])
	assert result.returncode == 0, result.stdout + result.stderr
	assert f"REVIEW_HEAD_GATE mode=freshness_sync pr=42 head={MERGE_HEAD} outcome=skip reason=freshness_sync from={APPROVED} base_parent={MAIN_TIP} sync=1 merge={MERGE_HEAD}" in result.stdout
	assert [call[1] for call in calls] == [f"repos/o/r/commits/{MERGE_HEAD}", f"repos/o/r/compare/{MAIN_TIP}...main"]


def test_the_newest_marker_by_the_workflow_login_wins(tmp_path: Path) -> None:
	comments = [_marker(1, frm="f" * 40), _marker(2, frm=APPROVED), _marker(3, frm="9" * 40, author="intruder"), _marker(4, frm="8" * 40, pr=43),
		_marker(5, frm="7" * 40, merge="6" * 40)]
	result, _calls = _freshness(tmp_path, comments)
	assert result.returncode == 0, result.stdout
	assert f"from={APPROVED}" in result.stdout and "sync=2" in result.stdout


@pytest.mark.parametrize("comments,reason", (
	([], "no_sync_marker"),
	([_marker(author="someone-else")], "no_sync_marker"),
	([_marker(pr=43)], "no_sync_marker"),
	([{"author_login": "workflow-bot", "body": f"quoted: <!-- ai:merge-base-sync:v1 pr=42 from={APPROVED} sync=1 --> and more"}], "no_sync_marker"),
	([{"author_login": "workflow-bot", "body": f"AI autofix editor summary\n\n<!-- ai:merge-base-sync:v1 pr=42 from={APPROVED} sync=1 -->"}], "no_sync_marker"),
))
def test_no_trusted_marker_means_a_normal_review_and_no_api_call(tmp_path: Path, comments: list[dict], reason: str) -> None:
	result, calls = _freshness(tmp_path, comments)
	assert result.returncode == 1
	assert f"outcome=review reason={reason}" in result.stdout
	assert calls == []


@pytest.mark.parametrize("commit,reason", (
	(_commit([APPROVED]), "head_is_not_the_update"),
	(_commit([APPROVED, MAIN_TIP, "1" * 40]), "head_is_not_the_update"),
	(_commit(["f" * 40, MAIN_TIP]), "head_is_not_the_update"),
	(_commit(verified=False), "merge_not_made_by_github"),
	(_commit(committer="shubhodeep1"), "merge_not_made_by_github"),
))
def test_a_head_that_is_not_githubs_merge_of_the_approved_head_is_reviewed(tmp_path: Path, commit: str, reason: str) -> None:
	result, calls = _freshness(tmp_path, [_marker()], commit=commit)
	assert result.returncode == 1
	assert f"outcome=review reason={reason}" in result.stdout
	assert not any("/compare/" in call[1] for call in calls)


@pytest.mark.parametrize("status", ("behind", "diverged", ""))
def test_a_second_parent_that_is_not_on_the_base_is_reviewed(tmp_path: Path, status: str) -> None:
	result, _calls = _freshness(tmp_path, [_marker()], FAKE_COMPARE_STATUS=status)
	assert result.returncode == 1
	assert "outcome=review reason=base_parent_not_on_base" in result.stdout


@pytest.mark.parametrize("fail,reason", (("commit", "commit_read_failed"), ("compare", "base_compare_failed")))
def test_api_failures_fall_back_to_a_normal_review(tmp_path: Path, fail: str, reason: str) -> None:
	result, _calls = _freshness(tmp_path, [_marker()], FAKE_FAIL=fail)
	assert result.returncode == 1
	assert f"outcome=review reason={reason}" in result.stdout


def test_invalid_inputs_are_reviewed(tmp_path: Path) -> None:
	comments_file = tmp_path / "c.json"
	comments_file.write_text("[]", encoding="utf-8")
	for args in (["o/r", "0", MERGE_HEAD, "main", "bot", str(comments_file)], ["o/r", "42", "abc", "main", "bot", str(comments_file)],
			["o/r", "42", MERGE_HEAD, "a..b", "bot", str(comments_file)], ["o/r", "42", MERGE_HEAD, "main", "", str(comments_file)],
			["o/r", "42", MERGE_HEAD, "main", "bot", str(tmp_path / "missing.json")]):
		result = subprocess.run(["bash", str(HELPER), "freshness-sync", *args], capture_output=True, text=True, check=False)
		assert result.returncode == 1, args
		assert "outcome=review reason=invalid_input" in result.stdout


def test_a_legacy_marker_without_base_and_merge_never_skips(tmp_path: Path) -> None:
	result, calls = _freshness(tmp_path, [_marker(base=None, merge=None)])
	assert result.returncode == 1
	assert "outcome=review reason=unbound_marker" in result.stdout
	assert calls == []


def test_a_bound_marker_for_another_commit_does_not_cover_this_head(tmp_path: Path) -> None:
	result, calls = _freshness(tmp_path, [_marker(merge="6" * 40)])
	assert result.returncode == 1
	assert "outcome=review reason=marker_not_for_head" in result.stdout
	assert calls == []


def test_a_signed_github_merge_with_a_different_base_parent_is_reviewed(tmp_path: Path) -> None:
	# Attack shape (finding freshness-sync-signed-merge-review-bypass): the
	# branch is reset to the approved head and a web conflict-resolver merge
	# [approved, other base tip] is made. Even if its SHA were recorded, the
	# base parent differs from the one the marker bound.
	other_tip = "1" * 40
	result, calls = _freshness(tmp_path, [_marker()], commit=_commit([APPROVED, other_tip]))
	assert result.returncode == 1
	assert "outcome=review reason=base_parent_mismatch" in result.stdout
	assert not any("/compare/" in call[1] for call in calls)


def test_a_conflict_resolver_merge_on_a_reset_branch_is_not_the_recorded_commit(tmp_path: Path) -> None:
	result, calls = _freshness(tmp_path, [_marker(merge="2" * 40)], commit=_commit([APPROVED, "3" * 40]))
	assert result.returncode == 1
	assert "outcome=review reason=marker_not_for_head" in result.stdout
	assert calls == []


# --- freshness-sync after CI failed on the head (Q103, PR #7153) ---

def _ci_failed_marker(*, head: str = MERGE_HEAD, pr: int = 42, author: str = "workflow-bot") -> dict:
	return {"author_login": author, "body": f"**CI failed on the updated head `{head[:12]}`.** ...\n\n<!-- ai:freshness-ci-failed:v1 pr={pr} head={head} -->"}


def test_a_head_whose_ci_failed_is_reviewed_without_api_calls(tmp_path: Path) -> None:
	result, calls = _freshness(tmp_path, [_marker(), _ci_failed_marker()])
	assert result.returncode == 1
	assert f"REVIEW_HEAD_GATE mode=freshness_sync pr=42 head={MERGE_HEAD} outcome=review reason=ci_failed_on_head from={APPROVED} sync=1" in result.stdout
	assert calls == []


@pytest.mark.parametrize("marker", (
	_ci_failed_marker(head="f" * 40),
	_ci_failed_marker(pr=43),
	_ci_failed_marker(author="intruder"),
))
def test_a_ci_failed_marker_for_another_head_pr_or_author_is_ignored(tmp_path: Path, marker: dict) -> None:
	result, _calls = _freshness(tmp_path, [_marker(), marker])
	assert result.returncode == 0, result.stdout + result.stderr
	assert "reason=freshness_sync" in result.stdout


# --- freshness-sync after the full final CI failed on the head (PR #10152) ---

def _final_ci_failed_marker(*, head: str = MERGE_HEAD, pr: int = 42, author: str = "github-actions[bot]", author_type: str = "Bot",
	kind: str = "final-ci-failed") -> dict:
	return {"author_login": author, "author_type": author_type,
		"body": f"**The final CI run failed on head `{head[:12]}`.** ...\n\n<!-- ai:{kind}:v1 pr={pr} head={head} -->"}


@pytest.mark.parametrize("marker", (
	_final_ci_failed_marker(),
	_final_ci_failed_marker(author="workflow-bot", author_type="User"),
	_final_ci_failed_marker(author="Workflow-Bot", author_type="User"),
	_final_ci_failed_marker(kind="final-ci-repair-request"),
))
def test_a_head_whose_final_ci_failed_is_reviewed_without_api_calls(tmp_path: Path, marker: dict) -> None:
	result, calls = _freshness(tmp_path, [_marker(), marker])
	assert result.returncode == 1
	assert f"REVIEW_HEAD_GATE mode=freshness_sync pr=42 head={MERGE_HEAD} outcome=review reason=final_ci_failed_on_head from={APPROVED} sync=1" in result.stdout
	assert calls == []


@pytest.mark.parametrize("marker", (
	_final_ci_failed_marker(head="f" * 40),
	_final_ci_failed_marker(pr=43),
	_final_ci_failed_marker(author="intruder", author_type="User"),
	_final_ci_failed_marker(author="github-actions[bot]", author_type="User"),
	_final_ci_failed_marker(kind="final-ci-stale-workflow"),
	{"author_login": "github-actions[bot]", "author_type": "Bot",
		"body": f"quoted <!-- ai:final-ci-failed:v1 pr=42 head={MERGE_HEAD} --> and more text"},
))
def test_a_final_ci_failed_marker_for_another_head_pr_or_author_is_ignored(tmp_path: Path, marker: dict) -> None:
	result, _calls = _freshness(tmp_path, [_marker(), marker])
	assert result.returncode == 0, result.stdout + result.stderr
	assert "reason=freshness_sync" in result.stdout


# ── Updater-PR exemption (#9483) ─────────────────────────────────────────


UPDATER_REF = "auto/update-workflows-0123456789ab"
UPDATER_FAKE_GH = '''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_GH_LOG"], "a") as out:
    out.write(json.dumps(args) + "\\n")
joined = " ".join(args)
if "/statuses/" in joined:
    sys.exit(1 if os.environ.get("FAKE_FAIL") == "post" else 0)
if args[:2] == ["api", "repos/o/r/pulls/42"]:
    if os.environ.get("FAKE_FAIL") == "read": sys.exit(1)
    print(os.environ["FAKE_PR_JSON"]); sys.exit(0)
if len(args) >= 2 and args[0] == "api" and args[1].startswith("repos/o/r/commits/") and "/status" in args[1]:
    if os.environ.get("FAKE_FAIL") == "status_read": sys.exit(1)
    print(os.environ["FAKE_STATUS_JSON"]); sys.exit(0)
sys.exit(1)
'''


def _updater_pr(**overrides: object) -> dict:
	pr = {
		"state": "open",
		"head": {"ref": UPDATER_REF, "sha": HEAD, "repo": {"full_name": "o/r"}},
		"base": {"ref": "main", "repo": {"full_name": "o/r"}},
		"auto_merge": None,
	}
	pr.update(overrides)
	return pr


def _status(verify: str | None = "success", integrity: str | None = "success", total: int | None = None) -> dict:
	statuses = []
	if verify is not None:
		statuses.append({"context": "ai-update-workflows/verify", "state": verify})
	if integrity is not None:
		statuses.append({"context": "coding-workflows/workflow-integrity", "state": integrity})
	statuses.append({"context": "ai-review/head-gate", "state": "pending"})
	return {"state": "pending", "total_count": len(statuses) if total is None else total, "statuses": statuses}


def _run_exempt(tmp_path: Path, hint: str = UPDATER_REF, pr: object = None, status: object = None,
	pass_json: bool = False, **env_overrides: str) -> tuple[subprocess.CompletedProcess[str], list[list[str]]]:
	if shutil.which("jq") is None:
		pytest.skip("jq is required by the updater exemption")
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir()
	gh_path = bin_dir / "gh"
	gh_path.write_text(UPDATER_FAKE_GH, encoding="utf-8")
	gh_path.chmod(0o755)
	log_path = tmp_path / "gh.log"
	pr_json = json.dumps(_updater_pr() if pr is None else pr)
	env = {
		**{k: v for k, v in os.environ.items() if not k.startswith(("REVIEW_HEAD_GATE_", "FAKE_"))},
		"PATH": f"{bin_dir}:{os.environ['PATH']}",
		"FAKE_GH_LOG": str(log_path),
		"FAKE_PR_JSON": pr_json,
		"FAKE_STATUS_JSON": json.dumps(_status() if status is None else status),
		"GH_RETRY_MAX_ATTEMPTS": "1",
		"PR_NUMBER": "42",
		**env_overrides,
	}
	script = (
		f'source "{ROOT}/scripts/gh_helpers.sh"; source "{HELPER}"; '
		f'review_head_gate_updater_exempt o/r 42 "{HEAD}" "$1" "$2"'
	)
	result = subprocess.run(
		["bash", "-c", script, "exempt", hint, pr_json if pass_json else ""],
		env=env, capture_output=True, text=True, check=False,
	)
	calls = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()] if log_path.exists() else []
	return result, calls


def test_updater_pr_with_green_verify_and_integrity_gets_success(tmp_path: Path) -> None:
	result, calls = _run_exempt(tmp_path)
	assert result.returncode == 0, result.stderr
	posts = _statuses(calls)
	assert len(posts) == 1
	assert posts[0][:4] == ["api", "-X", "POST", f"repos/o/r/statuses/{HEAD}"]
	assert "state=success" in posts[0]
	assert "context=ai-review/head-gate" in posts[0]
	assert f"REVIEW_HEAD_GATE mode=updater_exempt pr=42 head={HEAD} outcome=posted reason=verified" in result.stdout
	assert [call[1] for call in calls if call[:2] != ["api", "-X"]] == ["repos/o/r/pulls/42", f"repos/o/r/commits/{HEAD}/status?per_page=100"]


def test_updater_resend_branch_gets_success(tmp_path: Path) -> None:
	# Resend branches (-r2..-r5) are updater PRs too; the other review guards
	# accept them, so the head gate must not stay pending on them (#9483).
	resend = UPDATER_REF + "-r2"
	pr = _updater_pr(head={"ref": resend, "sha": HEAD, "repo": {"full_name": "o/r"}})
	result, calls = _run_exempt(tmp_path, hint=resend, pr=pr)
	assert result.returncode == 0, result.stderr
	assert len(_statuses(calls)) == 1
	assert "outcome=posted reason=verified" in result.stdout


def test_updater_exemption_reports_a_failed_post(tmp_path: Path) -> None:
	result, calls = _run_exempt(tmp_path, FAKE_FAIL="post")
	assert result.returncode == 1
	assert len(_statuses(calls)) == 1
	assert "outcome=skipped reason=post_failed" in result.stdout
	assert "outcome=posted reason=verified" not in result.stdout


def test_judge_updater_hold_rechecks_the_exemption() -> None:
	text = (ROOT / "scripts" / "review_rb_judge.sh").read_text(encoding="utf-8")
	branch = text.index('echo "judge_action=updater_verify_hold" >> "$GITHUB_OUTPUT"')
	section = text[branch:text.index("exit 0", branch)]
	assert 'review_head_gate_updater_exempt "${REPOSITORY}" "${PR_NUMBER}" "${RB_JUDGED_HEAD_SHA:-}" "${POST_REVIEW_HEAD_REF}" || true' in section
	assert "gh pr merge" not in section


def test_review_tail_passes_its_pr_read_and_skips_the_pr_call(tmp_path: Path) -> None:
	result, calls = _run_exempt(tmp_path, pass_json=True)
	assert result.returncode == 0, result.stderr
	assert not any(call[:2] == ["api", "repos/o/r/pulls/42"] for call in calls)
	assert len(_statuses(calls)) == 1


@pytest.mark.parametrize("kwargs,reason", [
	({"status": _status(verify=None)}, "verify_missing"),
	({"status": _status(verify="failure")}, "verify_not_success"),
	({"status": _status(verify="pending")}, "verify_not_success"),
	({"status": _status(integrity=None)}, "integrity_missing"),
	({"status": _status(integrity="failure")}, "integrity_not_success"),
	({"status": _status(integrity=None, total=150)}, "status_page_incomplete"),
	({"status": {"statuses": "nope"}}, "invalid_response"),
	({"pr": _updater_pr(head={"ref": "ai/issue-1", "sha": HEAD, "repo": {"full_name": "o/r"}})}, "not_updater_branch"),
	({"pr": _updater_pr(head={"ref": UPDATER_REF, "sha": HEAD, "repo": None})}, "fork_head"),
	({"pr": _updater_pr(head={"ref": UPDATER_REF, "sha": HEAD, "repo": {"full_name": "evil/r"}})}, "fork_head"),
	({"pr": _updater_pr(head={"ref": UPDATER_REF, "sha": NEW_HEAD, "repo": {"full_name": "o/r"}})}, "head_moved"),
	({"pr": _updater_pr(state="closed")}, "pr_not_open"),
	({"pr": ["not", "an", "object"]}, "invalid_response"),
	({"FAKE_FAIL": "read"}, "pr_read_failed"),
	({"FAKE_FAIL": "status_read"}, "status_read_failed"),
])
def test_updater_exemption_fails_closed(tmp_path: Path, kwargs: dict, reason: str) -> None:
	result, calls = _run_exempt(tmp_path, **kwargs)
	assert result.returncode == 1
	assert not _statuses(calls)
	assert f"outcome=skipped reason={reason}" in result.stdout


@pytest.mark.parametrize("hint,env,reason", [
	("", {}, "head_ref_unavailable"),
	("auto/update-workflows-0123", {}, "not_updater_branch"),
	("ai/issue-9483", {}, "not_updater_branch"),
	(UPDATER_REF + "-r6", {}, "not_updater_branch"),
	(UPDATER_REF, {"REVIEW_HEAD_GATE_UPDATER_EXEMPT_ENABLED": "false"}, "disabled"),
	(UPDATER_REF, {"REVIEW_HEAD_GATE_STATUS_ENABLED": "false"}, "status_disabled"),
	(UPDATER_REF, {"REVIEW_HEAD_GATE_UPDATER_EXEMPT_ENABLED": "FALSE"}, "disabled"),
	(UPDATER_REF, {"REVIEW_HEAD_GATE_STATUS_ENABLED": "False"}, "status_disabled"),
])
def test_updater_exemption_prefilter_makes_no_api_call(tmp_path: Path, hint: str, env: dict, reason: str) -> None:
	result, calls = _run_exempt(tmp_path, hint=hint, **env)
	assert result.returncode == 1
	assert calls == []
	assert f"outcome=skipped reason={reason}" in result.stdout


def test_gate_main_runs_the_exemption_after_pending(tmp_path: Path) -> None:
	if shutil.which("jq") is None:
		pytest.skip("jq is required by the updater exemption")
	result, calls = _run(tmp_path, GATE_HEAD_REF="ai/issue-1", GATE_AUTO_MERGE_ENABLED="false")
	assert result.returncode == 0, result.stderr
	assert "mode=updater_exempt" in result.stdout and "reason=not_updater_branch" in result.stdout
	assert len(_statuses(calls)) == 1


def test_gate_main_without_a_head_ref_skips_the_exemption_silently(tmp_path: Path) -> None:
	# The early gate call passes no GATE_HEAD_REF: no updater_exempt log line.
	result, _calls = _run(tmp_path, GATE_HEAD_REF="", GATE_AUTO_MERGE_ENABLED="false")
	assert result.returncode == 0, result.stderr
	assert "mode=updater_exempt" not in result.stdout


def test_gate_main_skips_the_exemption_on_deterministic_skip(tmp_path: Path) -> None:
	result, calls = _run(tmp_path, GATE_HEAD_REF=UPDATER_REF, DETERMINISTIC_SKIP="true", GATE_AUTO_MERGE_ENABLED="false")
	assert result.returncode == 0, result.stderr
	assert "mode=updater_exempt" not in result.stdout


def test_review_tail_calls_the_exemption_before_its_updater_exit() -> None:
	text = (ROOT / "scripts" / "review_enable_auto_merge.sh").read_text(encoding="utf-8")
	branch = text.index('if [[ "${_orch_pr_head_ref}" =~ ^auto/update-workflows-[0-9a-f]{12}(-r[2-5])?$ ]]; then')
	section = text[branch:text.index("exit 0", branch)]
	assert 'review_head_gate_updater_exempt "${GITHUB_REPOSITORY}" "${PR_NUMBER}" "${INITIAL_HEAD_SHA:-}" "${_orch_pr_head_ref}" "${_ORCH_PR_META_JSON}" || true' in section
	assert "reason=updater_pr_verify_job_owns_merge" in section
	assert "gh pr merge" not in section


def test_review_autofix_passes_head_ref_and_switch_to_the_gate() -> None:
	text = (ROOT / ".github" / "workflows" / "review_autofix.yml").read_text(encoding="utf-8")
	step = text[text.index("        id: head_gate\n"):]
	step = step[:step.index("        run: |")]
	assert "GATE_HEAD_REF: ${{ steps.evaluate.outputs.head_ref }}" in step
	assert "REVIEW_HEAD_GATE_UPDATER_EXEMPT_ENABLED: ${{ vars.REVIEW_HEAD_GATE_UPDATER_EXEMPT_ENABLED || 'true' }}" in step
	tail = text[:text.index('bash "${SUPPORT_SCRIPTS_DIR}/review_enable_auto_merge.sh"')]
	tail = tail[tail.rindex("        env:\n"):]
	assert "REVIEW_HEAD_GATE_UPDATER_EXEMPT_ENABLED: ${{ vars.REVIEW_HEAD_GATE_UPDATER_EXEMPT_ENABLED || 'true' }}" in tail
	# The review-blocked judge re-checks the exemption, so it needs the switch too.
	judge = text[text.index("        id: rb_judge\n"):]
	judge = judge[:judge.index("        run: |")]
	assert "REVIEW_HEAD_GATE_UPDATER_EXEMPT_ENABLED: ${{ vars.REVIEW_HEAD_GATE_UPDATER_EXEMPT_ENABLED || 'true' }}" in judge


# --- freshness-sync exposes from= to a sourcing caller (issue #9533) ---

def _freshness_sourced(tmp_path: Path, comments: list[dict], *, commit: str | None = None) -> subprocess.CompletedProcess[str]:
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir(exist_ok=True)
	gh_path = bin_dir / "gh"
	gh_path.write_text(FRESHNESS_FAKE_GH, encoding="utf-8")
	gh_path.chmod(0o755)
	comments_file = tmp_path / "comments.json"
	comments_file.write_text(json.dumps(comments), encoding="utf-8")
	env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "FAKE_GH_LOG": str(tmp_path / "gh.log"),
		"GH_RETRY_MAX_ATTEMPTS": "1", "FAKE_COMMIT": commit or _commit()}
	script = (
		f'source "{ROOT}/scripts/gh_helpers.sh"; source "{HELPER}"; '
		'REVIEW_HEAD_GATE_FRESHNESS_FROM=stale; REVIEW_HEAD_GATE_FRESHNESS_BASE_PARENT=stale; '
		f'review_head_gate_freshness_sync o/r 42 {MERGE_HEAD} main workflow-bot "{comments_file}"; rc=$?; '
		'echo "RC=${rc} FROM=${REVIEW_HEAD_GATE_FRESHNESS_FROM} BASE_PARENT=${REVIEW_HEAD_GATE_FRESHNESS_BASE_PARENT}"'
	)
	return subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, check=False)


def test_freshness_sync_exports_from_and_base_parent_on_skip(tmp_path: Path) -> None:
	result = _freshness_sourced(tmp_path, [_marker()])
	assert f"RC=0 FROM={APPROVED} BASE_PARENT={MAIN_TIP}" in result.stdout, result.stdout + result.stderr


@pytest.mark.parametrize("comments,commit", (
	([], None),
	([_marker()], _commit(verified=False)),
))
def test_freshness_sync_clears_exports_on_review(tmp_path: Path, comments: list[dict], commit: str | None) -> None:
	result = _freshness_sourced(tmp_path, comments, commit=commit)
	assert "RC=1 FROM= BASE_PARENT=" in result.stdout, result.stdout + result.stderr


# --- final-ci-repair: review a final-CI repair commit on its own diff -------------
# (docs/plans/final-ci-failure-ci-fix-plan.md Phase 3)

REPAIR_FROM = "c" * 40
REPAIR_HEAD = "f" * 40
REPAIR_FAKE_GH = '''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_GH_LOG"], "a") as out:
    out.write(json.dumps(args) + "\\n")
path = args[1] if len(args) > 1 else ""
if path.startswith("repos/o/r/commits/") and "/statuses" in path:
    if os.environ.get("FAKE_FAIL") == "statuses": sys.exit(1)
    print(os.environ.get("FAKE_GATE", "success workflow-bot"))
    sys.exit(0)
if path.startswith("repos/o/r/commits/"):
    if os.environ.get("FAKE_FAIL") == "commit": sys.exit(1)
    print(os.environ["FAKE_COMMIT"])
    sys.exit(0)
sys.exit(1)
'''


def _repair_marker(*, pr: int = 42, frm: str = REPAIR_FROM, repair: str = REPAIR_HEAD, author: str = "workflow-bot") -> dict:
	return {"author_login": author, "body": f"**Final CI repair.** x\n\n<!-- ai:final-ci-repair:v1 pr={pr} from={frm} repair={repair} attempt=1 -->"}


def _repair_commit(parents: list[str] | None = None, *, name: str = "codex-bot", email: str | None = None) -> str:
	return json.dumps({"parents": parents if parents is not None else [REPAIR_FROM], "name": name,
		"email": email if email is not None else f"{name}@users.noreply.invalid"})


def _final_ci_repair(tmp_path: Path, comments: list[dict], *, commit: str | None = None, **overrides: str) -> tuple[subprocess.CompletedProcess[str], list[list[str]]]:
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir(exist_ok=True)
	gh_path = bin_dir / "gh"
	gh_path.write_text(REPAIR_FAKE_GH, encoding="utf-8")
	gh_path.chmod(0o755)
	log_path = tmp_path / "gh.log"
	comments_file = tmp_path / "comments.json"
	comments_file.write_text(json.dumps(comments), encoding="utf-8")
	env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "FAKE_GH_LOG": str(log_path),
		"GH_RETRY_MAX_ATTEMPTS": "1", "FAKE_COMMIT": commit or _repair_commit(), **overrides}
	result = subprocess.run(["bash", str(HELPER), "final-ci-repair", "o/r", "42", REPAIR_HEAD, "workflow-bot", str(comments_file)],
		env=env, capture_output=True, text=True, check=False)
	calls = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()] if log_path.exists() else []
	return result, calls


@pytest.mark.parametrize("committer", ["codex-bot", "claude-bot"])
def test_a_verified_repair_commit_gets_a_delta_review(tmp_path: Path, committer: str) -> None:
	result, calls = _final_ci_repair(tmp_path, [_repair_marker()], commit=_repair_commit(name=committer))
	assert result.returncode == 0, result.stdout + result.stderr
	assert f"REVIEW_HEAD_GATE mode=final_ci_repair pr=42 head={REPAIR_HEAD} outcome=delta reason=final_ci_repair from={REPAIR_FROM}" in result.stdout
	assert result.stdout.rstrip().endswith(f"final_ci_repair_from={REPAIR_FROM}")
	assert [call[1] for call in calls] == [f"repos/o/r/commits/{REPAIR_HEAD}", f"repos/o/r/commits/{REPAIR_FROM}/statuses?per_page=100"]


@pytest.mark.parametrize("comments, reason", [
	([], "no_repair_marker"),
	([_repair_marker(author="mallory")], "no_repair_marker"),
	([_repair_marker(pr=43)], "no_repair_marker"),
	([_repair_marker(repair="9" * 40)], "no_repair_marker"),
	([_repair_marker(repair="none")], "no_repair_marker"),
	# Issue #12882: an infrastructure fallback never names a repair head.
	([_repair_marker(repair="infrastructure")], "no_repair_marker"),
])
def test_no_trusted_repair_marker_means_a_full_review_and_no_api_call(tmp_path: Path, comments: list[dict], reason: str) -> None:
	result, calls = _final_ci_repair(tmp_path, comments)
	assert result.returncode == 1 and f"outcome=review reason={reason}" in result.stdout
	assert "final_ci_repair_from=" not in result.stdout and calls == []


@pytest.mark.parametrize("commit, reason", [
	(_repair_commit([REPAIR_FROM, "d" * 40]), "head_is_not_the_repair"),
	(_repair_commit(["d" * 40]), "head_is_not_the_repair"),
	(_repair_commit([]), "head_is_not_the_repair"),
	(_repair_commit(name="mallory"), "committer_not_pipeline"),
	(_repair_commit(email="codex-bot@example.com"), "committer_not_pipeline"),
])
def test_a_head_that_is_not_the_pipeline_repair_is_reviewed_in_full(tmp_path: Path, commit: str, reason: str) -> None:
	result, _calls = _final_ci_repair(tmp_path, [_repair_marker()], commit=commit)
	assert result.returncode == 1 and f"outcome=review reason={reason}" in result.stdout
	assert "final_ci_repair_from=" not in result.stdout


@pytest.mark.parametrize("overrides, reason", [
	({"FAKE_GATE": "pending workflow-bot"}, "from_not_approved"),
	({"FAKE_GATE": "success mallory"}, "from_not_approved"),
	({"FAKE_GATE": "none -"}, "from_not_approved"),
	({"FAKE_FAIL": "commit"}, "commit_read_failed"),
	({"FAKE_FAIL": "statuses"}, "from_gate_read_failed"),
])
def test_an_unapproved_from_or_a_failed_read_fails_safe(tmp_path: Path, overrides: dict[str, str], reason: str) -> None:
	result, _calls = _final_ci_repair(tmp_path, [_repair_marker()], **overrides)
	assert result.returncode == 1 and f"outcome=review reason={reason}" in result.stdout
	assert "final_ci_repair_from=" not in result.stdout


def test_final_ci_repair_invalid_inputs_are_reviewed(tmp_path: Path) -> None:
	for args in (["bad repo", "42", REPAIR_HEAD, "workflow-bot", "/nonexistent"], ["o/r", "x", REPAIR_HEAD, "workflow-bot", "/nonexistent"],
			["o/r", "42", "short", "workflow-bot", "/nonexistent"], ["o/r", "42", REPAIR_HEAD, "", "/nonexistent"]):
		result = subprocess.run(["bash", str(HELPER), "final-ci-repair", *args], capture_output=True, text=True, check=False)
		assert result.returncode == 1 and "reason=invalid_input" in result.stdout, args


# --- activation-log fast path (issue #10489) ---

ACTIVATION_FAKE_GH = '''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_GH_LOG"], "a") as out:
    out.write(json.dumps({"args": args, "token": os.environ.get("GH_TOKEN", "")}) + "\\n")
joined = " ".join(args)
fail = os.environ.get("FAKE_FAIL", "")
if "/statuses/" in joined:
    if fail == "head_gate" and "context=ai-review/head-gate" in args: sys.exit(1)
    if fail == "ci_final" and "context=ci/final" in args: sys.exit(1)
    print("{}"); sys.exit(0)
if args[:2] == ["pr", "merge"]:
    sys.exit(1 if fail == "merge" else 0)
sys.exit(1)
'''


def _activation_input(**overrides: object) -> dict:
	data: dict = {
		"pr": 42, "state": "open", "draft": False, "base_ref": "main", "default_branch": "main",
		"base_retargeted": "false", "head_repo": "o/r", "repo": "o/r", "head_sha": HEAD,
		"changed_files": 2, "labels": [], "mergeable": "true", "mergeable_state": "clean",
		"force_review_title": False,
		"files": [
			{"filename": "docs/deploy-activation/2026-12-01-a.md", "previous_filename": None, "status": "added"},
			{"filename": "docs/deploy-activation/2026-12-01-b.md", "previous_filename": None, "status": "modified"},
		],
	}
	data.update(overrides)
	return data


def _activation(tmp_path: Path, data: object = None, *, main: bool = False, input_file: str | None = None,
	**env_overrides: str) -> tuple[subprocess.CompletedProcess[str], list[dict], str]:
	if shutil.which("jq") is None:
		pytest.skip("jq is required by the activation-log fast path")
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir()
	gh_path = bin_dir / "gh"
	gh_path.write_text(ACTIVATION_FAKE_GH, encoding="utf-8")
	gh_path.chmod(0o755)
	runner_temp = tmp_path / "runner_temp"
	runner_temp.mkdir()
	path = runner_temp / "review_gate_activation_log_1_1.json"
	path.write_text(json.dumps(_activation_input() if data is None else data), encoding="utf-8")
	output = tmp_path / "github_output"
	output.write_text("", encoding="utf-8")
	log_path = tmp_path / "gh.log"
	env = {
		**{k: v for k, v in os.environ.items() if not k.startswith(("REVIEW_", "FAKE_", "GATE_", "CI_FINAL_STATUS_", "GITHUB_"))},
		"PATH": f"{bin_dir}:{os.environ['PATH']}",
		"FAKE_GH_LOG": str(log_path),
		"GH_RETRY_MAX_ATTEMPTS": "1",
		"GH_TOKEN": "pat-token",
		"RUNNER_TEMP": str(runner_temp),
		"GITHUB_OUTPUT": str(output),
		"GITHUB_RUN_ID": "77",
		"REVIEW_FINAL_CI_WORKFLOW": "",
		"REVIEW_ACTIVATION_LOG_JOB_TOKEN": "job-token",
		"REPOSITORY": "o/r",
		"PR_NUMBER": "42",
		**env_overrides,
	}
	target = str(path) if input_file is None else input_file
	if main:
		env.update({"EVENT_NAME": "workflow_dispatch", "GATE_HEAD_SHA": HEAD, "GATE_ACTIVATION_LOG_INPUT_FILE": target})
		env.setdefault("DETERMINISTIC_SKIP", "false")
		result = subprocess.run(["bash", str(HELPER), "gate"], env=env, capture_output=True, text=True, check=False)
	else:
		script = f'source "{ROOT}/scripts/gh_helpers.sh"; source "{HELPER}"; review_head_gate_activation_log_fast_path o/r 42 "{HEAD}" "$1"'
		result = subprocess.run(["bash", "-c", script, "fast", target], env=env, capture_output=True, text=True, check=False)
	calls = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()] if log_path.exists() else []
	return result, calls, output.read_text(encoding="utf-8")


def _status_posts(calls: list[dict], context: str) -> list[dict]:
	return [call for call in calls if any("/statuses/" in arg for arg in call["args"]) and f"context={context}" in call["args"]]


def _merge_calls(calls: list[dict]) -> list[dict]:
	return [call for call in calls if call["args"][:2] == ["pr", "merge"]]


def test_activation_log_pr_gets_success_and_auto_merge(tmp_path: Path) -> None:
	result, calls, output = _activation(tmp_path)
	assert result.returncode == 0, result.stderr
	gate = _status_posts(calls, "ai-review/head-gate")
	assert len(gate) == 1
	assert "state=success" in gate[0]["args"] and "description=activation-log fast path" in gate[0]["args"]
	assert gate[0]["token"] == "pat-token"
	assert _status_posts(calls, "ci/final") == []
	merges = _merge_calls(calls)
	assert len(merges) == 1
	assert merges[0]["args"] == ["pr", "merge", "42", "--repo", "o/r", "--squash", "--auto", "--match-head-commit", HEAD]
	assert merges[0]["token"] == "pat-token"
	assert f"REVIEW_HEAD_GATE mode=activation_log_fast_path pr=42 head={HEAD} outcome=posted reason=auto_merge_enabled files=2" in result.stdout
	assert output.splitlines() == ["activation_log_fast_path=true"]


def test_activation_log_posts_ci_final_with_the_job_token(tmp_path: Path) -> None:
	result, calls, output = _activation(tmp_path, REVIEW_FINAL_CI_WORKFLOW="ci.yml")
	assert result.returncode == 0, result.stderr
	final = _status_posts(calls, "ci/final")
	assert len(final) == 1
	assert final[0]["token"] == "job-token"
	assert "state=success" in final[0]["args"]
	assert "description=docs/deploy-activation only: CI not required" in final[0]["args"]
	assert len(_status_posts(calls, "ai-review/head-gate")) == 1
	# ci/final is posted before head-gate, so a reader (the final-CI sweep)
	# never sees head-gate success without ci/final success.
	assert calls.index(final[0]) < calls.index(_status_posts(calls, "ai-review/head-gate")[0])
	assert "activation_log_fast_path=true" in output


def test_activation_log_without_a_job_token_fails_closed(tmp_path: Path) -> None:
	result, calls, output = _activation(tmp_path, REVIEW_FINAL_CI_WORKFLOW="ci.yml", REVIEW_ACTIVATION_LOG_JOB_TOKEN="")
	assert result.returncode == 1
	assert calls == [] and output == ""
	assert "outcome=skipped reason=job_token_unavailable" in result.stdout


def _rename(source: str) -> list[dict]:
	return [{"filename": "docs/deploy-activation/a.md", "previous_filename": source, "status": "renamed"}]


@pytest.mark.parametrize(("overrides", "reason"), [
	({"draft": True}, "draft"),
	({"state": "closed"}, "pr_not_open"),
	({"head_repo": "fork/r"}, "fork_head"),
	({"base_ref": "release"}, "non_default_base"),
	({"default_branch": ""}, "non_default_base"),
	({"base_retargeted": "true"}, "non_default_base"),
	({"head_sha": NEW_HEAD}, "head_moved"),
	({"labels": ["force-review"]}, "opt_out"),
	({"labels": ["e2e-smoke-test"]}, "opt_out"),
	({"labels": ["ai:security-pass-failed"]}, "opt_out"),
	({"force_review_title": True}, "opt_out"),
	({"mergeable": "false"}, "conflict"),
	({"mergeable_state": "dirty"}, "conflict"),
	({"files": None}, "files_unavailable"),
	({"files": [], "changed_files": 0}, "files_incomplete"),
	({"changed_files": 3}, "files_incomplete"),
	({"changed_files": None}, "files_incomplete"),
	({"files": [{"filename": "docs/deploy-activation/a.md"}] * 2}, "files_incomplete"),
	({"files": [{"filename": "docs/deploy-activation/a.md"}, {"filename": "scripts/x.sh"}]}, "path_outside"),
	({"files": _rename("scripts/x.sh"), "changed_files": 1}, "path_outside"),
	({"files": [{"filename": "docs/deploy-activation/../../scripts/x.sh"}], "changed_files": 1}, "path_outside"),
	({"files": [{"filename": "/docs/deploy-activation/a.md"}], "changed_files": 1}, "path_outside"),
	({"files": [{"filename": "docs/deploy-activation/"}], "changed_files": 1}, "path_outside"),
	({"files": [{"filename": "docs/deploy-activation//a.md"}], "changed_files": 1}, "path_outside"),
	({"files": [{"filename": "docs/deploy-activation-x/a.md"}], "changed_files": 1}, "path_outside"),
])
def test_activation_log_fails_closed(tmp_path: Path, overrides: dict, reason: str) -> None:
	result, calls, output = _activation(tmp_path, _activation_input(**overrides))
	assert result.returncode == 1
	assert calls == [] and output == ""
	assert f"outcome=skipped reason={reason} " in result.stdout


def test_activation_log_rename_inside_the_folder_qualifies(tmp_path: Path) -> None:
	result, calls, _output = _activation(tmp_path, _activation_input(files=_rename("docs/deploy-activation/old.md"), changed_files=1))
	assert result.returncode == 0, result.stderr
	assert len(_status_posts(calls, "ai-review/head-gate")) == 1


@pytest.mark.parametrize(("env", "reason"), [
	({"REVIEW_ACTIVATION_LOG_FAST_PATH_ENABLED": "false"}, "disabled"),
	({"REVIEW_ACTIVATION_LOG_FAST_PATH_ENABLED": "False"}, "disabled"),
	({"REVIEW_HEAD_GATE_STATUS_ENABLED": "FALSE"}, "status_disabled"),
])
def test_activation_log_switches(tmp_path: Path, env: dict, reason: str) -> None:
	result, calls, output = _activation(tmp_path, **env)
	assert result.returncode == 1
	assert calls == [] and output == ""
	assert f"outcome=skipped reason={reason} " in result.stdout


def test_activation_log_input_outside_runner_temp_fails_closed(tmp_path: Path) -> None:
	outside = tmp_path / "outside.json"
	outside.write_text(json.dumps(_activation_input()), encoding="utf-8")
	result, calls, _output = _activation(tmp_path, input_file=str(outside))
	assert result.returncode == 1 and calls == []
	assert "outcome=skipped reason=input_unavailable" in result.stdout


def test_activation_log_head_gate_post_failure_falls_back(tmp_path: Path) -> None:
	result, calls, output = _activation(tmp_path, FAKE_FAIL="head_gate")
	assert result.returncode == 1
	assert _merge_calls(calls) == [] and output == ""
	assert "outcome=skipped reason=post_failed" in result.stdout


def test_activation_log_ci_final_failure_writes_no_output(tmp_path: Path) -> None:
	result, calls, output = _activation(tmp_path, REVIEW_FINAL_CI_WORKFLOW="ci.yml", FAKE_FAIL="ci_final")
	assert result.returncode == 1
	# ci/final goes first, so its failure leaves no head-gate success behind.
	assert len(_status_posts(calls, "ci/final")) == 1
	assert _status_posts(calls, "ai-review/head-gate") == []
	assert _merge_calls(calls) == [] and output == ""
	assert "outcome=skipped reason=final_ci_post_failed" in result.stdout


def test_activation_log_head_gate_failure_after_ci_final_falls_back(tmp_path: Path) -> None:
	result, calls, output = _activation(tmp_path, REVIEW_FINAL_CI_WORKFLOW="ci.yml", FAKE_FAIL="head_gate")
	assert result.returncode == 1
	assert len(_status_posts(calls, "ci/final")) == 1
	assert _merge_calls(calls) == [] and output == ""
	assert "outcome=skipped reason=post_failed" in result.stdout


def test_gate_main_takes_todays_path_after_a_ci_final_failure(tmp_path: Path) -> None:
	# rc=1: the gate main falls through, so the deterministic skip posts its
	# own success, exactly as without the fast path.
	result, calls, output = _activation(tmp_path, main=True, REVIEW_FINAL_CI_WORKFLOW="ci.yml", FAKE_FAIL="ci_final",
		DETERMINISTIC_SKIP="true", GATE_DET_SKIP_REASON="docs_only")
	assert result.returncode == 0, result.stderr
	gate = _status_posts(calls, "ai-review/head-gate")
	assert [next(a for a in call["args"] if a.startswith("state=")) for call in gate] == ["state=success"]
	assert "description=deterministic skip: docs_only" in gate[-1]["args"]
	assert _merge_calls(calls) == [] and output == ""


def test_gate_main_leaves_the_head_pending_after_a_ci_final_failure_without_a_skip(tmp_path: Path) -> None:
	# Security-pass hold / codex-agent path: no head-gate success is posted,
	# so the head keeps the gate's earlier pending.
	result, calls, output = _activation(tmp_path, main=True, REVIEW_FINAL_CI_WORKFLOW="ci.yml", FAKE_FAIL="ci_final")
	assert result.returncode == 0, result.stderr
	assert _status_posts(calls, "ai-review/head-gate") == []
	assert output == ""


def test_activation_log_auto_merge_failure_posts_success_once(tmp_path: Path) -> None:
	# The gate main must not post the deterministic-skip success after it.
	result, calls, output = _activation(tmp_path, main=True, FAKE_FAIL="merge", DETERMINISTIC_SKIP="true")
	assert result.returncode == 0, result.stderr
	gate = _status_posts(calls, "ai-review/head-gate")
	assert len(gate) == 1 and "description=activation-log fast path" in gate[0]["args"]
	assert "outcome=posted reason=auto_merge_failed" in result.stdout
	assert "::warning::" in result.stdout
	assert output.splitlines() == ["activation_log_fast_path=true"]


def test_gate_main_falls_back_to_the_deterministic_skip(tmp_path: Path) -> None:
	result, calls, output = _activation(tmp_path, _activation_input(draft=True), main=True, DETERMINISTIC_SKIP="true",
		GATE_DET_SKIP_REASON="docs_only")
	assert result.returncode == 0, result.stderr
	gate = _status_posts(calls, "ai-review/head-gate")
	assert len(gate) == 1 and "description=deterministic skip: docs_only" in gate[0]["args"]
	assert "outcome=skipped reason=draft" in result.stdout
	assert output == ""


def test_gate_main_without_an_input_file_never_takes_the_fast_path(tmp_path: Path) -> None:
	# The early gate call in the evaluate step passes no input file.
	result, _calls = _run(tmp_path, GATE_AUTO_MERGE_ENABLED="false")
	assert result.returncode == 0, result.stderr
	assert "mode=activation_log_fast_path" not in result.stdout


def test_review_autofix_wires_the_activation_log_fast_path() -> None:
	text = (ROOT / ".github" / "workflows" / "review_autofix.yml").read_text(encoding="utf-8")
	assert "      activation_log_fast_path: ${{ steps.head_gate.outputs.activation_log_fast_path }}\n" in text
	step = text[text.index("        id: head_gate\n"):]
	step = step[:step.index("        run: |")]
	assert "GATE_ACTIVATION_LOG_INPUT_FILE: ${{ steps.evaluate.outputs.activation_log_input_file }}" in step
	assert "REVIEW_ACTIVATION_LOG_FAST_PATH_ENABLED: ${{ vars.REVIEW_ACTIVATION_LOG_FAST_PATH_ENABLED || 'true' }}" in step
	assert "REVIEW_ACTIVATION_LOG_JOB_TOKEN: ${{ github.token }}" in step
	evaluate = text[text.index("        id: evaluate\n"):]
	evaluate = evaluate[:evaluate.index("        run: |")]
	assert "REVIEW_ACTIVATION_LOG_FAST_PATH_ENABLED: ${{ vars.REVIEW_ACTIVATION_LOG_FAST_PATH_ENABLED || 'true' }}" in evaluate
	checkout = text[text.index("        id: checkout_head_gate_helper\n"):]
	checkout = checkout[:checkout.index("sparse-checkout-cone-mode")]
	assert "            scripts/ci_final_status.sh\n" in checkout
	assert "    if: ${{ needs.gate.outputs.deterministic_skip == 'true' && needs.gate.outputs.activation_log_fast_path != 'true' }}\n" in text
	assert "    if: ${{ needs.gate.outputs.should_run == 'true' && needs.gate.outputs.activation_log_fast_path != 'true' }}\n" in text


def test_evaluate_gate_writes_the_fast_path_input_without_an_api_call() -> None:
	text = (ROOT / "scripts" / "review_autofix_step_evaluate_gate.sh").read_text(encoding="utf-8")
	# The PR-read filter and the pr_draft_gate expression, run on real PR
	# payloads: a ready PR (draft false) must read as not a draft.
	read_filter = next(line.strip()[len("--jq '"):line.strip().rindex("' 2>")]
		for line in text.splitlines() if line.strip().startswith("--jq '{state: (.state // \"\"), merged:"))
	assert "draft: (.draft // null)" not in read_filter
	draft_line = next(line for line in text.splitlines() if line.strip().startswith('pr_draft_gate="$(printf'))
	draft_expr = draft_line[draft_line.index("jq -r '") + len("jq -r '"):draft_line.index("' 2>")]
	if shutil.which("jq") is None:
		pytest.skip("jq is required to evaluate the PR-read filter")
	for pr, expected in (({"draft": False}, "false"), ({"draft": True}, "true"), ({}, "true"), ({"draft": None}, "true"), ({"draft": "false"}, "true")):
		read = subprocess.run(["jq", "-c", read_filter], input=json.dumps(pr), capture_output=True, text=True, check=True).stdout
		gate = subprocess.run(["jq", "-r", draft_expr], input=read, capture_output=True, text=True, check=True).stdout.strip()
		assert gate == expected, (pr, read, gate)
	start = text.index("# ----- Activation-log fast path input (#10489) -----")
	block = text[start:text.index('echo "post_merge_dispatch=', start)]
	assert "gh " not in block and "gate_fetch_pr_files" not in block
	assert 'echo "activation_log_input_file=${activation_log_input_path}" >> "${GITHUB_OUTPUT}"' in block


# --- forward-merge-clean: a clean forward merge from stable skips review (#11599) ---

FM_REF = "auto/forward-merge-stable-1-1"
FM_RECORDING_GH = '''#!/usr/bin/env python3
import json, os, sys
with open(os.environ["FAKE_GH_LOG"], "a") as out:
    out.write(json.dumps(sys.argv[1:]) + "\\n")
sys.exit(1)
'''


def _fm_git_supported() -> bool:
	if shutil.which("git") is None or shutil.which("jq") is None or shutil.which("timeout") is None:
		return False
	out = subprocess.run(["git", "version"], capture_output=True, text=True, check=False).stdout
	parts = out.split()[2].split(".") if len(out.split()) > 2 else []
	try:
		return (int(parts[0]), int(parts[1])) >= (2, 38)
	except (IndexError, ValueError):
		return False


def _fm_env(tmp_path: Path) -> dict[str, str]:
	home = tmp_path / "home"
	home.mkdir(exist_ok=True)
	env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "GH_", "GITHUB_", "FAKE_"))}
	env.update({
		"HOME": str(home), "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
		"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
		"GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
	})
	return env


def _fm_git(env: dict[str, str], cwd: Path, *args: str) -> str:
	return subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, check=True).stdout.strip()


def _fm_write(path: Path, text: str) -> None:
	path.write_text(text, encoding="utf-8")


def _fm_origin(tmp_path: Path, scenario: str = "clean") -> dict[str, str]:
	"""Build <tmp>/srv/o/r.git with main, stable and the forward-merge branch.

	Returns the head SHA pushed as FM_REF for the scenario."""
	env = _fm_env(tmp_path)
	srv = tmp_path / "srv" / "o"
	srv.mkdir(parents=True)
	origin = srv / "r.git"
	_fm_git(env, tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
	_fm_git(env, origin, "config", "uploadpack.allowFilter", "true")
	_fm_git(env, origin, "config", "uploadpack.allowAnySHA1InWant", "true")
	work = tmp_path / "work"
	_fm_git(env, tmp_path, "init", "-q", "-b", "main", str(work))
	_fm_write(work / "a.txt", "a\n")
	_fm_write(work / "b.txt", "b\n")
	(work / "dir").mkdir()
	_fm_write(work / "dir" / "c.txt", "c\n")
	_fm_git(env, work, "add", ".")
	_fm_git(env, work, "commit", "-qm", "base")
	_fm_git(env, work, "branch", "stable")
	_fm_write(work / "a.txt", "a main\n")
	_fm_git(env, work, "commit", "-qam", "main change")
	_fm_git(env, work, "checkout", "-q", "stable")
	_fm_write(work / "dir" / "c.txt", "c stable\n")
	if scenario == "conflict":
		_fm_write(work / "a.txt", "a stable\n")
	_fm_git(env, work, "commit", "-qam", "stable change")
	_fm_git(env, work, "push", "-q", str(origin), "main", "stable")
	if scenario == "parent2_off_stable":
		_fm_write(work / "b.txt", "b side\n")
		_fm_git(env, work, "commit", "-qam", "unreleased side commit")
	side_ref = _fm_git(env, work, "rev-parse", "HEAD")
	_fm_git(env, work, "checkout", "-q", "main")
	_fm_git(env, work, "checkout", "-q", "-b", "fm")
	if scenario == "parent1_off_base":
		_fm_write(work / "b.txt", "b unmerged main\n")
		_fm_git(env, work, "commit", "-qam", "not on main")
	if scenario == "single_parent":
		_fm_write(work / "dir" / "c.txt", "c stable\n")
		_fm_git(env, work, "commit", "-qam", "squashed forward merge")
	elif scenario == "conflict":
		subprocess.run(["git", "merge", "-q", "--no-ff", side_ref, "-m", "forward merge"], cwd=work, env=env,
			capture_output=True, text=True, check=False)
		_fm_write(work / "a.txt", "a resolved by hand\n")
		_fm_git(env, work, "add", "a.txt")
		_fm_git(env, work, "commit", "-qm", "forward merge (resolved)", "--no-edit")
	else:
		_fm_git(env, work, "merge", "-q", "--no-ff", side_ref, "-m", "forward merge")
	if scenario == "extra_file":
		_fm_write(work / "extra.txt", "smuggled\n")
		_fm_git(env, work, "add", "extra.txt")
		_fm_git(env, work, "commit", "-q", "--amend", "--no-edit")
	_fm_git(env, work, "push", "-q", "-f", str(origin), f"HEAD:refs/heads/{FM_REF}")
	return {"head": _fm_git(env, work, "rev-parse", "HEAD"), "server": f"file://{tmp_path / 'srv'}"}


def _fm_run(tmp_path: Path, origin: dict[str, str] | None, *, args: dict[str, str] | None = None,
	comments: list[dict] | None = None, server: str | None = None) -> tuple[subprocess.CompletedProcess[str], list[list[str]]]:
	bin_dir = tmp_path / "fmbin"
	bin_dir.mkdir(exist_ok=True)
	gh_path = bin_dir / "gh"
	gh_path.write_text(FM_RECORDING_GH, encoding="utf-8")
	gh_path.chmod(0o755)
	log_path = tmp_path / "fm_gh.log"
	runner_temp = tmp_path / "runner_temp"
	runner_temp.mkdir(exist_ok=True)
	comments_file = tmp_path / "fm_comments.json"
	comments_file.write_text(json.dumps(comments or []), encoding="utf-8")
	values = {"repo": "o/r", "pr": "42", "head": (origin or {}).get("head", HEAD), "head_ref": FM_REF, "head_repo": "o/r",
		"base": "main", "default": "main", "author": "Workflow-Bot", "login": "workflow-bot", "comments": str(comments_file)}
	values.update(args or {})
	env = _fm_env(tmp_path)
	env.update({"PATH": f"{bin_dir}:{os.environ['PATH']}", "FAKE_GH_LOG": str(log_path), "RUNNER_TEMP": str(runner_temp),
		"GITHUB_SERVER_URL": server or (origin or {}).get("server", "file:///nonexistent-fm-server")})
	order = ("repo", "pr", "head", "head_ref", "head_repo", "base", "default", "author", "login", "comments")
	result = subprocess.run(["bash", str(HELPER), "forward-merge-clean", *(values[k] for k in order)],
		env=env, capture_output=True, text=True, check=False)
	calls = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()] if log_path.exists() else []
	assert list(runner_temp.glob("forward-merge-clean.*")) == [], "temp repository left behind"
	return result, calls


def _fm_line(result: subprocess.CompletedProcess[str]) -> str:
	lines = [line for line in result.stdout.splitlines() if line.startswith("REVIEW_FORWARD_MERGE_FAST_PATH ")]
	assert len(lines) == 1, result.stdout + result.stderr
	return lines[0]


fm_git_required = pytest.mark.skipif(not _fm_git_supported(), reason="git >= 2.38 (merge-tree --write-tree), jq and timeout are required")


@fm_git_required
def test_forward_merge_clean_merge_is_eligible(tmp_path: Path) -> None:
	origin = _fm_origin(tmp_path)
	result, calls = _fm_run(tmp_path, origin)
	assert result.returncode == 0, result.stdout + result.stderr
	assert _fm_line(result).startswith(f"REVIEW_FORWARD_MERGE_FAST_PATH outcome=eligible pr=42 head={origin['head']} parent1=")
	# No REST call: the snapshot comes from the gate's PR and comments reads.
	assert calls == []


@fm_git_required
@pytest.mark.parametrize(("scenario", "outcome"), [
	("extra_file", "tree_mismatch"),
	("conflict", "merge_conflict"),
	("single_parent", "not_two_parents"),
	("parent2_off_stable", "parent2_not_on_stable"),
	("parent1_off_base", "parent1_not_on_base"),
])
def test_forward_merge_that_is_not_the_automatic_merge_is_reviewed(tmp_path: Path, scenario: str, outcome: str) -> None:
	origin = _fm_origin(tmp_path, scenario)
	result, calls = _fm_run(tmp_path, origin)
	assert result.returncode == 1
	assert f"outcome={outcome} pr=42 head={origin['head']}" in _fm_line(result)
	assert calls == []


@fm_git_required
@pytest.mark.parametrize(("args", "outcome"), [
	({"head_ref": "ai/issue-11599"}, "wrong_head_ref"),
	({"head_ref": "feature/auto/forward-merge-stable-1"}, "wrong_head_ref"),
	({"author": "someone-else"}, "wrong_author"),
	({"author": ""}, "wrong_author"),
	({"head_repo": "fork/r"}, "head_repo_mismatch"),
	({"head_repo": ""}, "head_repo_mismatch"),
	({"base": "release"}, "base_not_default"),
	({"default": ""}, "base_not_default"),
	({"login": ""}, "pipeline_login_unavailable"),
	({"pr": "0"}, "invalid_input"),
	({"head": "abc"}, "invalid_input"),
	({"repo": "bad repo"}, "invalid_input"),
	({"base": "a..b"}, "invalid_input"),
	({"head_ref": "auto/forward-merge-stable-$(id)"}, "invalid_input"),
	({"comments": "/nonexistent/comments.json"}, "invalid_input"),
])
def test_forward_merge_snapshot_checks_fail_closed_before_any_fetch(tmp_path: Path, args: dict[str, str], outcome: str) -> None:
	# An unreachable server proves the snapshot checks run before the fetch.
	result, calls = _fm_run(tmp_path, None, args=args)
	assert result.returncode == 1
	assert f"REVIEW_FORWARD_MERGE_FAST_PATH outcome={outcome} " in _fm_line(result) + " "
	assert calls == []


@fm_git_required
def test_forward_merge_fetch_failure_is_not_eligible(tmp_path: Path) -> None:
	result, calls = _fm_run(tmp_path, None)
	assert result.returncode == 1
	assert "outcome=fetch_failed" in _fm_line(result)
	assert calls == []


def _fm_ci_marker(origin_head: str, *, author: str, author_type: str, kind: str = "final-ci-failed") -> dict:
	return {"author_login": author, "author_type": author_type,
		"body": f"**The final CI run failed.**\n\n<!-- ai:{kind}:v1 pr=42 head={origin_head} -->"}


@fm_git_required
@pytest.mark.parametrize(("author", "author_type", "kind"), [
	("github-actions[bot]", "Bot", "final-ci-failed"),
	("workflow-bot", "User", "final-ci-repair-request"),
	("WORKFLOW-BOT", "User", "freshness-ci-failed"),
])
def test_forward_merge_with_a_trusted_ci_failed_marker_is_reviewed(tmp_path: Path, author: str, author_type: str, kind: str) -> None:
	origin = _fm_origin(tmp_path)
	result, _calls = _fm_run(tmp_path, origin, comments=[_fm_ci_marker(origin["head"], author=author, author_type=author_type, kind=kind)])
	assert result.returncode == 1
	assert "outcome=final_ci_failed_on_head" in _fm_line(result)


@fm_git_required
def test_forward_merge_ignores_an_untrusted_ci_failed_marker(tmp_path: Path) -> None:
	origin = _fm_origin(tmp_path)
	comments = [_fm_ci_marker(origin["head"], author="intruder", author_type="User"),
		_fm_ci_marker(origin["head"], author="github-actions[bot]", author_type="User"),
		_fm_ci_marker("f" * 40, author="workflow-bot", author_type="User")]
	result, _calls = _fm_run(tmp_path, origin, comments=comments)
	assert result.returncode == 0, result.stdout + result.stderr
	assert "outcome=eligible" in _fm_line(result)


def test_forward_merge_clean_is_a_cli_subcommand() -> None:
	text = HELPER.read_text(encoding="utf-8")
	assert 'forward-merge-clean) shift; review_head_gate_forward_merge_clean "$@" ;;' in text
	assert "REVIEW_HEAD_GATE_FORWARD_MERGE_REF_RE='^auto/forward-merge-stable-'" in text
	# The token only travels in the env extraheader, never in argv.
	body = text[text.index("review_head_gate_forward_merge_clean()\n"):]
	body = body[:body.index("\n}\n")]
	assert 'export GIT_CONFIG_VALUE_0="AUTHORIZATION: basic ${fm_basic}"' in body
	assert "x-access-token:%s" in body
	assert "gh api" not in body and "gh_retry" not in body
