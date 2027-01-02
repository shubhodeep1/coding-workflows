from __future__ import annotations

import ast
import datetime as dt
import importlib.util
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "review_security_hold_sweep.py"
SPEC = importlib.util.spec_from_file_location("review_security_hold_sweep", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
SWEEP = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SWEEP)
HEAD = "a" * 40
NOW = dt.datetime(2026, 10, 6, 12, tzinfo=dt.timezone.utc)


def _comment(status: str, hours_old: int, *, login: str = "bot", cycle: int = 2) -> dict:
	return {
		"author": {"login": login},
		"body": f"result\n\n<!-- ai:single-issue-security-pass:v1 status={status} head={HEAD} cycle={cycle} -->",
		"createdAt": (NOW - dt.timedelta(hours=hours_old)).isoformat(),
	}


def _pr(*comments: dict) -> dict:
	return {"number": 42, "isDraft": False, "headRefOid": HEAD, "comments": {"nodes": list(comments)}}


def test_stale_candidate_requires_latest_trusted_current_head_findings() -> None:
	assert SWEEP.stale_candidate(_pr(_comment("findings", 25)), "bot", 24, NOW) == (42, HEAD, 2)
	assert SWEEP.stale_candidate(_pr(_comment("findings", 23)), "bot", 24, NOW) is None
	assert SWEEP.stale_candidate(_pr(_comment("findings", 25, login="other")), "bot", 24, NOW) is None
	assert SWEEP.stale_candidate(_pr(_comment("findings", 25), _comment("clean", 1)), "bot", 24, NOW) is None
	assert SWEEP.stale_candidate({"number": 42, "headRefOid": HEAD, "comments": "bad"}, "bot", 24, NOW) is None


def test_stale_candidate_dispatch_marker_deduplicates_head_and_cycle() -> None:
	dispatched = {
		"author": {"login": "bot"},
		"body": f"sent\n\n<!-- ai:security-followup-stale-dispatch:v1 head={HEAD} cycle=2 -->",
		"createdAt": NOW.isoformat(),
	}
	assert SWEEP.stale_candidate(_pr(_comment("findings", 25), dispatched), "bot", 24, NOW) is None
	dispatched["body"] = f"sent\n\n<!-- ai:security-followup-stale-dispatch:v1 head={HEAD} cycle=1 -->"
	assert SWEEP.stale_candidate(_pr(_comment("findings", 25), dispatched), "bot", 24, NOW) == (42, HEAD, 2)


def test_main_dispatches_judge_and_records_dedup_marker(monkeypatch) -> None:
	graphql_payload = {
		"data": {"repository": {
			"defaultBranchRef": {"name": "main"},
			"pullRequests": {"nodes": [_pr(_comment("findings", 25))], "pageInfo": {"hasNextPage": False}},
		}},
	}
	calls: list[list[str]] = []

	def fake_run(arguments: list[str]) -> subprocess.CompletedProcess[str]:
		calls.append(arguments)
		stdout = "bot\n" if arguments[:2] == ["api", "user"] else "{}"
		return subprocess.CompletedProcess(arguments, 0, stdout, "")

	monkeypatch.setattr(SWEEP, "_run_gh", fake_run)
	monkeypatch.setattr(SWEEP, "_gh_json", lambda arguments: graphql_payload)
	monkeypatch.setattr(SWEEP.dt, "datetime", type("FixedDateTime", (dt.datetime,), {
		"now": classmethod(lambda cls, tz=None: NOW),
	}))
	monkeypatch.setenv("SINGLE_ISSUE_SECURITY_PASS_ENABLED", "true")
	monkeypatch.setenv("REPOSITORY", "o/r")
	monkeypatch.setenv("SECURITY_HOLD_REVIEW_WORKFLOW", "ai-review.yml")
	assert SWEEP.main() == 0
	assert any(call[:3] == ["workflow", "run", "ai-review.yml"] and "force_rb_judge=true" in call for call in calls)
	assert any(call[:2] == ["api", "repos/o/r/issues/42/comments"] and "ai:security-followup-stale-dispatch:v1" in call[-1] for call in calls)


def test_workflow_wiring_uses_existing_schedules() -> None:
	template = (ROOT / "workflow-templates" / "ai-review.yml").read_text(encoding="utf-8")
	source_sweep = (ROOT / ".github" / "workflows" / "review_autofix_sweep.yml").read_text(encoding="utf-8")
	assert 'cron: "17 * * * *"' in template
	assert "github.event_name != 'schedule'" in template
	assert "force_rb_judge: ${{ github.event_name == 'workflow_dispatch'" in template
	assert "review_security_hold_sweep.py" in template
	assert "review_security_hold_sweep.py" in source_sweep
	assert "SECURITY_HOLD_REVIEW_WORKFLOW: internal-review.yml" in source_sweep
	assert "actions: write" in template
	internal_review = (ROOT / ".github" / "workflows" / "internal-review.yml").read_text(encoding="utf-8")
	assert "force_rb_judge: ${{ github.event_name == 'workflow_dispatch' && github.event.inputs.force_rb_judge == 'true' }}" in internal_review
	yaml = pytest.importorskip("yaml")
	# A job-level permissions block replaces the workflow-level one.
	sweep_job = yaml.safe_load(source_sweep)["jobs"]["sweep"]
	assert sweep_job["permissions"]["issues"] == "write"
	# The consumer sweep job must not inherit the review job's write grants.
	# Issue #11899: the sweep is a step of provider-outage-resume now.
	consumer_job = yaml.safe_load(template)["jobs"]["provider-outage-resume"]
	assert consumer_job["permissions"] == {"actions": "write", "contents": "read", "pull-requests": "read", "issues": "write"}
	assert "force_rb_judge" in yaml.safe_load(internal_review)[True]["workflow_dispatch"]["inputs"]


def test_findings_marker_beyond_comment_window_uses_full_history(monkeypatch) -> None:
	filler = [{"author": {"login": "bot"}, "body": "noise", "createdAt": NOW.isoformat()}]
	pr_payload = {**_pr(*filler), "comments": {"nodes": filler, "pageInfo": {"hasPreviousPage": True}}}
	graphql_payload = {
		"data": {"repository": {
			"defaultBranchRef": {"name": "main"},
			"pullRequests": {"nodes": [pr_payload], "pageInfo": {"hasNextPage": False}},
		}},
	}
	old = _comment("findings", 25)
	rest_pages = [[{"user": {"login": "bot"}, "body": old["body"], "created_at": old["createdAt"]}]]
	calls: list[list[str]] = []

	def fake_run(arguments: list[str]) -> subprocess.CompletedProcess[str]:
		calls.append(arguments)
		stdout = "bot\n" if arguments[:2] == ["api", "user"] else "{}"
		return subprocess.CompletedProcess(arguments, 0, stdout, "")

	monkeypatch.setattr(SWEEP, "_run_gh", fake_run)
	monkeypatch.setattr(SWEEP, "_gh_json", lambda arguments: rest_pages if "--paginate" in arguments else graphql_payload)
	monkeypatch.setattr(SWEEP.dt, "datetime", type("FixedDateTime", (dt.datetime,), {
		"now": classmethod(lambda cls, tz=None: NOW),
	}))
	monkeypatch.setenv("SINGLE_ISSUE_SECURITY_PASS_ENABLED", "true")
	monkeypatch.setenv("REPOSITORY", "o/r")
	monkeypatch.setenv("SECURITY_HOLD_REVIEW_WORKFLOW", "ai-review.yml")
	assert SWEEP.main() == 0
	assert any(call[:3] == ["workflow", "run", "ai-review.yml"] for call in calls)


def test_recent_dispatch_marker_skips_full_history_read(monkeypatch) -> None:
	dispatched = {
		"author": {"login": "bot"},
		"body": f"sent\n\n<!-- ai:security-followup-stale-dispatch:v1 head={HEAD} cycle=2 -->",
		"createdAt": NOW.isoformat(),
	}
	pr_payload = {**_pr(dispatched), "comments": {"nodes": [dispatched], "pageInfo": {"hasPreviousPage": True}}}
	graphql_payload = {
		"data": {"repository": {
			"defaultBranchRef": {"name": "main"},
			"pullRequests": {"nodes": [pr_payload], "pageInfo": {"hasNextPage": False}},
		}},
	}
	json_calls: list[list[str]] = []
	calls: list[list[str]] = []

	def fake_json(arguments: list[str]):
		json_calls.append(arguments)
		return graphql_payload

	def fake_run(arguments: list[str]) -> subprocess.CompletedProcess[str]:
		calls.append(arguments)
		stdout = "bot\n" if arguments[:2] == ["api", "user"] else "{}"
		return subprocess.CompletedProcess(arguments, 0, stdout, "")

	monkeypatch.setattr(SWEEP, "_run_gh", fake_run)
	monkeypatch.setattr(SWEEP, "_gh_json", fake_json)
	monkeypatch.setenv("SINGLE_ISSUE_SECURITY_PASS_ENABLED", "true")
	monkeypatch.setenv("REPOSITORY", "o/r")
	assert SWEEP.main() == 0
	assert not any("--paginate" in call for call in json_calls)
	assert not any(call[:2] == ["workflow", "run"] for call in calls)


def test_marker_post_is_retried_once(monkeypatch) -> None:
	graphql_payload = {
		"data": {"repository": {
			"defaultBranchRef": {"name": "main"},
			"pullRequests": {"nodes": [_pr(_comment("findings", 25))], "pageInfo": {"hasNextPage": False}},
		}},
	}
	marker_posts: list[list[str]] = []

	def fake_run(arguments: list[str]) -> subprocess.CompletedProcess[str]:
		if arguments[:2] == ["api", "repos/o/r/issues/42/comments"]:
			marker_posts.append(arguments)
			return subprocess.CompletedProcess(arguments, 1 if len(marker_posts) == 1 else 0, "{}", "")
		stdout = "bot\n" if arguments[:2] == ["api", "user"] else "{}"
		return subprocess.CompletedProcess(arguments, 0, stdout, "")

	monkeypatch.setattr(SWEEP, "_run_gh", fake_run)
	monkeypatch.setattr(SWEEP, "_gh_json", lambda arguments: graphql_payload)
	monkeypatch.setattr(SWEEP.time, "sleep", lambda seconds: None)
	monkeypatch.setattr(SWEEP.dt, "datetime", type("FixedDateTime", (dt.datetime,), {
		"now": classmethod(lambda cls, tz=None: NOW),
	}))
	monkeypatch.setenv("SINGLE_ISSUE_SECURITY_PASS_ENABLED", "true")
	monkeypatch.setenv("REPOSITORY", "o/r")
	assert SWEEP.main() == 0
	assert len(marker_posts) == 2


def test_script_syntax() -> None:
	ast.parse(SCRIPT.read_text(encoding="utf-8"))


# --- Issue #7209: github.token for operations, PAT only names the findings author ---

def _bot_comment(body: str, *, login: str = "github-actions", typename: str = "Bot") -> dict:
	return {"author": {"login": login, "__typename": typename}, "body": body, "createdAt": NOW.isoformat()}


def _dispatch_marker(cycle: int = 2) -> str:
	return f"sent\n\n<!-- ai:security-followup-stale-dispatch:v1 head={HEAD} cycle={cycle} -->"


def _graphql(*comments: dict) -> dict:
	return {"data": {"repository": {
		"defaultBranchRef": {"name": "main"},
		"pullRequests": {"nodes": [_pr(*comments)], "pageInfo": {"hasNextPage": False}},
	}}}


def _run_main(monkeypatch, graphql_payload, *, mode: str, pat: str | None, identity: str = "bot"):
	calls: list[list[str]] = []
	json_calls: list[list[str]] = []
	identity_tokens: list[str] = []
	environ_during_ops: list[str | None] = []

	def fake_run(arguments: list[str]) -> subprocess.CompletedProcess[str]:
		calls.append(arguments)
		environ_during_ops.append(SWEEP.os.environ.get("SECURITY_HOLD_FINDING_AUTHOR_TOKEN"))
		stdout = "bot\n" if arguments[:2] == ["api", "user"] else "{}"
		return subprocess.CompletedProcess(arguments, 0, stdout, "")

	def fake_json(arguments: list[str]):
		json_calls.append(arguments)
		environ_during_ops.append(SWEEP.os.environ.get("SECURITY_HOLD_FINDING_AUTHOR_TOKEN"))
		return graphql_payload

	def fake_identity(token: str) -> str:
		identity_tokens.append(token)
		return identity

	monkeypatch.setattr(SWEEP, "_run_gh", fake_run)
	monkeypatch.setattr(SWEEP, "_gh_json", fake_json)
	monkeypatch.setattr(SWEEP, "_gh_identity", fake_identity)
	monkeypatch.setattr(SWEEP.dt, "datetime", type("FixedDateTime", (dt.datetime,), {
		"now": classmethod(lambda cls, tz=None: NOW),
	}))
	monkeypatch.setenv("SINGLE_ISSUE_SECURITY_PASS_ENABLED", "true")
	monkeypatch.setenv("REPOSITORY", "o/r")
	monkeypatch.setenv("SECURITY_HOLD_REVIEW_WORKFLOW", "ai-review.yml")
	monkeypatch.setenv("SECURITY_HOLD_SWEEP_TOKEN_MODE", mode)
	if pat is None:
		monkeypatch.delenv("SECURITY_HOLD_FINDING_AUTHOR_TOKEN", raising=False)
	else:
		monkeypatch.setenv("SECURITY_HOLD_FINDING_AUTHOR_TOKEN", pat)
	assert SWEEP.main() == 0
	return calls, json_calls, identity_tokens, environ_during_ops


def _dispatched(calls: list[list[str]]) -> bool:
	return any(call[:3] == ["workflow", "run", "ai-review.yml"] for call in calls)


def test_actions_token_mode_uses_pat_only_for_identity(monkeypatch) -> None:
	calls, json_calls, identity_tokens, environ_during_ops = _run_main(
		monkeypatch, _graphql(_comment("findings", 25)), mode="actions_token", pat="pat-secret")
	assert identity_tokens == ["pat-secret"]
	assert not any(call[:2] == ["api", "user"] for call in calls)
	assert "SECURITY_HOLD_FINDING_AUTHOR_TOKEN" not in SWEEP.os.environ
	assert environ_during_ops and all(value is None for value in environ_during_ops)
	assert _dispatched(calls)
	assert any(call[:2] == ["api", "repos/o/r/issues/42/comments"] for call in calls)


def test_actions_token_mode_fails_closed_without_finding_identity(monkeypatch, capsys) -> None:
	calls, json_calls, _, _ = _run_main(
		monkeypatch, _graphql(_comment("findings", 25)), mode="actions_token", pat="pat-secret", identity="")
	assert json_calls == [] and calls == []
	assert "reason=finding_identity_unavailable" in capsys.readouterr().out


def test_invalid_token_mode_skips_without_api_calls(monkeypatch, capsys) -> None:
	calls, json_calls, identity_tokens, _ = _run_main(
		monkeypatch, _graphql(_comment("findings", 25)), mode="bogus", pat="pat-secret")
	assert calls == [] and json_calls == [] and identity_tokens == []
	assert "reason=invalid_token_mode" in capsys.readouterr().out


def test_no_pat_trusts_bot_authored_findings_only_from_a_bot(monkeypatch) -> None:
	findings = _comment("findings", 25)
	bot_findings = {**findings, "author": {"login": "github-actions", "__typename": "Bot"}}
	calls, _, identity_tokens, _ = _run_main(monkeypatch, _graphql(bot_findings), mode="actions_token", pat="")
	assert identity_tokens == [] and _dispatched(calls)
	impostor = {**findings, "author": {"login": "github-actions", "__typename": "User"}}
	calls, _, _, _ = _run_main(monkeypatch, _graphql(impostor), mode="actions_token", pat="")
	assert not _dispatched(calls)


def test_with_pat_bot_authored_findings_are_rejected(monkeypatch) -> None:
	bot_findings = {**_comment("findings", 25), "author": {"login": "github-actions", "__typename": "Bot"}}
	calls, _, _, _ = _run_main(monkeypatch, _graphql(bot_findings), mode="actions_token", pat="pat-secret")
	assert not _dispatched(calls)


def test_sweep_marker_authors_are_verified_separately() -> None:
	markers = frozenset({"github-actions[bot]", "bot"})
	findings = _comment("findings", 25)
	# A Bot-authored dispatch marker (GraphQL or REST login) deduplicates.
	for login in ("github-actions", "github-actions[bot]"):
		assert SWEEP.stale_candidate(_pr(findings, _bot_comment(_dispatch_marker(), login=login)), "bot", 24, NOW, markers) is None
	# A user account named like the bot does not.
	assert SWEEP.stale_candidate(_pr(findings, _bot_comment(_dispatch_marker(), typename="User")), "bot", 24, NOW, markers) == (42, HEAD, 2)
	# A legacy PAT-authored marker still deduplicates.
	legacy = {"author": {"login": "bot"}, "body": _dispatch_marker(), "createdAt": NOW.isoformat()}
	assert SWEEP.stale_candidate(_pr(findings, legacy), "bot", 24, NOW, markers) is None
	# A Bot-authored marker does not deduplicate when the bot is not a marker author.
	assert SWEEP.stale_candidate(_pr(findings, _bot_comment(_dispatch_marker())), "bot", 24, NOW) == (42, HEAD, 2)
	# Dispatch markers never count as findings.
	assert SWEEP._has_current_head_result(_pr(_bot_comment(_dispatch_marker(), typename="User")), "bot", markers) is False
	assert SWEEP._has_current_head_result(_pr(_bot_comment(_dispatch_marker())), "bot", markers) is True


def test_rest_history_mapping_carries_author_type(monkeypatch) -> None:
	pages = [[{"user": {"login": "github-actions[bot]", "type": "Bot"}, "body": "x", "created_at": NOW.isoformat()}]]
	monkeypatch.setattr(SWEEP, "_gh_json", lambda arguments: pages)
	nodes = SWEEP._full_comment_nodes("o/r", 42)
	assert nodes == [{"author": {"login": "github-actions[bot]", "__typename": "Bot"}, "body": "x", "createdAt": NOW.isoformat()}]
	assert "author{login __typename}" in SWEEP.GRAPHQL_QUERY


def test_gh_identity_passes_token_only_to_its_subprocess(monkeypatch) -> None:
	seen: list[dict] = []

	def fake_subprocess_run(arguments, **kwargs):
		seen.append({"arguments": arguments, "token": kwargs["env"]["GH_TOKEN"]})
		return subprocess.CompletedProcess(arguments, 0, "pipeline-bot\n", "")

	monkeypatch.setattr(SWEEP.subprocess, "run", fake_subprocess_run)
	monkeypatch.setenv("GH_TOKEN", "actions-token")
	assert SWEEP._gh_identity("pat-secret") == "pipeline-bot"
	assert seen[0]["arguments"][:3] == ["gh", "api", "user"] and seen[0]["token"] == "pat-secret"
	assert SWEEP.os.environ["GH_TOKEN"] == "actions-token"
	monkeypatch.setattr(SWEEP.subprocess, "run", lambda arguments, **kwargs: subprocess.CompletedProcess(arguments, 0, "bad login!\n", ""))
	assert SWEEP._gh_identity("pat-secret") == ""
	assert SWEEP._gh_identity("") == ""


def test_consumer_sweep_job_uses_github_token_for_operations() -> None:
	template = (ROOT / "workflow-templates" / "ai-review.yml").read_text(encoding="utf-8")
	# Issue #11899: the sweep is the last step of provider-outage-resume.
	assert "  security-hold-sweep:\n" not in template
	job_text = template.split("  provider-outage-resume:\n", 1)[1]
	step_text = job_text.split("      - name: Re-dispatch stale security holds\n", 1)[1]
	assert "GH_TOKEN: ${{ github.token }}" in step_text
	assert step_text.count("secrets.GH_PAT") == 1
	assert "SECURITY_HOLD_FINDING_AUTHOR_TOKEN: ${{ secrets.GH_PAT }}" in step_text
	assert "SECURITY_HOLD_SWEEP_TOKEN_MODE: actions_token" in step_text
	assert "persist-credentials: false" in job_text
	assert "path: .provider-outage-support" in job_text
	yaml = pytest.importorskip("yaml")
	job = yaml.safe_load(template)["jobs"]["provider-outage-resume"]
	assert job["permissions"] == {"actions": "write", "contents": "read", "pull-requests": "read", "issues": "write"}
	assert job["steps"][0]["with"]["persist-credentials"] is False
	assert job["steps"][0]["with"]["path"] == ".provider-outage-support"
	names = [step.get("name") for step in job["steps"]]
	sweep = job["steps"][-1]
	assert sweep["name"] == "Re-dispatch stale security holds"
	assert names.index("Provider outage probe and resume") < len(names) - 1
	assert [step.get("id") for step in job["steps"]].index("provider_outage") < len(names) - 1
	env = sweep["env"]
	assert env["GH_TOKEN"] == "${{ github.token }}"
	assert env["SECURITY_HOLD_FINDING_AUTHOR_TOKEN"] == "${{ secrets.GH_PAT }}"
	assert env["SECURITY_HOLD_SWEEP_TOKEN_MODE"] == "actions_token"
	assert env["SECURITY_HOLD_REVIEW_WORKFLOW"] == "ai-review.yml"
	assert env["SECURITY_PASS_FOLLOWUP_STALE_HOURS"] == "${{ vars.SECURITY_PASS_FOLLOWUP_STALE_HOURS || '24' }}"
	assert sweep["run"] == "PYTHONDONTWRITEBYTECODE=1 python3 .provider-outage-support/scripts/review_security_hold_sweep.py"


def test_transient_retry_minutes_forwarded_from_repository_variable() -> None:
	# Issue #11495: the repository variable reaches both sweeps.
	yaml = pytest.importorskip("yaml")
	expected = "${{ vars.SECURITY_PASS_TRANSIENT_HOLD_RETRY_MINUTES || '30' }}"
	source = yaml.safe_load((ROOT / ".github" / "workflows" / "review_autofix_sweep.yml").read_text(encoding="utf-8"))
	source_steps = {step.get("name"): step for step in source["jobs"]["sweep"]["steps"]}
	assert source_steps["Re-dispatch stale security holds"]["env"]["SECURITY_PASS_TRANSIENT_HOLD_RETRY_MINUTES"] == expected
	# The consumer sweep is the last step of provider-outage-resume (issue #11899).
	template = yaml.safe_load((ROOT / "workflow-templates" / "ai-review.yml").read_text(encoding="utf-8"))
	template_steps = {step.get("name"): step for step in template["jobs"]["provider-outage-resume"]["steps"]}
	assert template_steps["Re-dispatch stale security holds"]["env"]["SECURITY_PASS_TRANSIENT_HOLD_RETRY_MINUTES"] == expected


# --- Issue #11426: retry a transient (rate-limited) security-pass hold ---

OTHER_HEAD = "b" * 40


def _transient_hold(minutes_old: int, *, head: str = HEAD, detail: str = "rate_limited", login: str = "bot") -> dict:
	return {
		"author": {"login": login},
		"body": f"could not read\n\n<!-- ai:security-pass-transient-hold:v1 head={head} detail={detail} -->",
		"createdAt": (NOW - dt.timedelta(minutes=minutes_old)).isoformat(),
	}


def _hold_key(comment: dict) -> str:
	return dt.datetime.fromisoformat(comment["createdAt"]).astimezone(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _transient_dispatch(hold: dict, *, login: str = "bot") -> dict:
	return {
		"author": {"login": login},
		"body": f"sent\n\n<!-- ai:security-followup-stale-dispatch:v1 head={HEAD} transient_hold={_hold_key(hold)} -->",
		"createdAt": NOW.isoformat(),
	}


def test_transient_hold_marker_on_current_head_dispatches_once(monkeypatch, capsys) -> None:
	hold = _transient_hold(45)
	assert SWEEP.transient_hold_candidate(_pr(hold), "bot", 30, NOW) == (42, HEAD, "rate_limited", _hold_key(hold))
	calls, _, _, _ = _run_main(monkeypatch, _graphql(hold), mode="legacy", pat=None)
	dispatches = [call for call in calls if call[:3] == ["workflow", "run", "ai-review.yml"]]
	assert len(dispatches) == 1 and "force_rb_judge=true" in dispatches[0] and "allow_workflow_edits=false" in dispatches[0]
	posts = [call for call in calls if call[:2] == ["api", "repos/o/r/issues/42/comments"]]
	assert len(posts) == 1
	assert posts[0][-1].endswith(f"<!-- ai:security-followup-stale-dispatch:v1 head={HEAD} transient_hold={_hold_key(hold)} -->")
	assert f"pr=42 head={HEAD} kind=transient_hold detail=rate_limited outcome=dispatched marker=posted" in capsys.readouterr().out
	# The dispatch marker deduplicates the next tick.
	calls, _, _, _ = _run_main(monkeypatch, _graphql(hold, _transient_dispatch(hold)), mode="legacy", pat=None)
	assert not _dispatched(calls)
	# A newer transient hold on the same head (the re-run was still limited) retries again.
	newer = _transient_hold(31, detail="fresh_read_failed")
	assert SWEEP.transient_hold_candidate(_pr(hold, _transient_dispatch(hold), newer), "bot", 30, NOW) == (42, HEAD, "fresh_read_failed", _hold_key(newer))


def test_transient_hold_marker_superseded_or_other_head_does_not_dispatch(monkeypatch, capsys) -> None:
	hold = _transient_hold(45)
	# A newer trusted result marker for the head supersedes the hold.
	newer_result = {**_comment("clean", 0), "createdAt": (NOW - dt.timedelta(minutes=5)).isoformat()}
	assert SWEEP.transient_hold_candidate(_pr(hold, newer_result), "bot", 30, NOW) is None
	# An older result marker does not.
	assert SWEEP.transient_hold_candidate(_pr(_comment("findings", 2), hold), "bot", 30, NOW) is not None
	# Another head, a marker younger than the window, an untrusted author, a draft PR.
	assert SWEEP.transient_hold_candidate(_pr(_transient_hold(45, head=OTHER_HEAD)), "bot", 30, NOW) is None
	assert SWEEP.transient_hold_candidate(_pr(_transient_hold(10)), "bot", 30, NOW) is None
	assert SWEEP.transient_hold_candidate(_pr(_transient_hold(45, login="mallory")), "bot", 30, NOW) is None
	assert SWEEP.transient_hold_candidate({**_pr(hold), "isDraft": True}, "bot", 30, NOW) is None
	# fresh_read_empty never posts the marker; a forged detail is ignored.
	assert SWEEP.transient_hold_candidate(_pr(_transient_hold(45, detail="fresh_read_empty")), "bot", 30, NOW) is None
	# An untrusted dispatch marker does not deduplicate.
	assert SWEEP.transient_hold_candidate(_pr(hold, _transient_dispatch(hold, login="mallory")), "bot", 30, NOW) is not None
	# Per-head cap: three earlier transient dispatches stop the retries.
	earlier = [_transient_hold(minutes) for minutes in (200, 150, 100)]
	capped = _pr(*earlier, *[_transient_dispatch(item) for item in earlier], hold)
	capsys.readouterr()
	assert SWEEP.transient_hold_candidate(capped, "bot", 30, NOW) is None
	assert f"pr=42 head={HEAD} kind=transient_hold outcome=skip reason=retry_cap" in capsys.readouterr().out
	calls, _, _, _ = _run_main(monkeypatch, _graphql(hold, newer_result), mode="legacy", pat=None)
	assert not _dispatched(calls)


def test_transient_dispatch_marker_does_not_dedupe_a_findings_dispatch() -> None:
	hold = _transient_hold(45)
	assert SWEEP.stale_candidate(_pr(_comment("findings", 25), _transient_dispatch(hold)), "bot", 24, NOW) == (42, HEAD, 2)
	assert SWEEP.SWEEP_MARKER_RE.fullmatch(_transient_dispatch(hold)["body"].splitlines()[-1]) is None


@pytest.mark.parametrize("value, expected", [(None, 30), ("45", 45), ("0", 30), ("-5", 30), ("soon", 30)])
def test_transient_retry_minutes_env_falls_back_to_30(monkeypatch, value: str | None, expected: int) -> None:
	if value is None:
		monkeypatch.delenv("SECURITY_PASS_TRANSIENT_HOLD_RETRY_MINUTES", raising=False)
	else:
		monkeypatch.setenv("SECURITY_PASS_TRANSIENT_HOLD_RETRY_MINUTES", value)
	assert SWEEP._transient_retry_minutes() == expected


def _rest_comment(node: dict) -> dict:
	return {"user": {"login": node["author"]["login"]}, "body": node["body"], "created_at": node["createdAt"]}


@pytest.mark.parametrize("capped", [False, True])
def test_transient_hold_beyond_comment_window_uses_full_history(monkeypatch, capsys, capped: bool) -> None:
	# Review of #11426: when the sweep already read the full history (the page
	# has a previous page and no current-head result), the transient check uses
	# it too, so an older hold marker is retried and older transient dispatch
	# markers still count toward the per-head cap.
	filler = [{"author": {"login": "bot"}, "body": "noise", "createdAt": NOW.isoformat()}]
	pr_payload = {**_pr(*filler), "comments": {"nodes": filler, "pageInfo": {"hasPreviousPage": True}}}
	graphql_payload = {"data": {"repository": {
		"defaultBranchRef": {"name": "main"},
		"pullRequests": {"nodes": [pr_payload], "pageInfo": {"hasNextPage": False}},
	}}}
	hold = _transient_hold(45)
	history = [hold]
	if capped:
		earlier = [_transient_hold(minutes) for minutes in (200, 150, 100)]
		history = [*earlier, *[_transient_dispatch(item) for item in earlier], hold]
	rest_pages = [[_rest_comment(node) for node in history + filler]]
	calls: list[list[str]] = []

	def fake_run(arguments: list[str]) -> subprocess.CompletedProcess[str]:
		calls.append(arguments)
		stdout = "bot\n" if arguments[:2] == ["api", "user"] else "{}"
		return subprocess.CompletedProcess(arguments, 0, stdout, "")

	monkeypatch.setattr(SWEEP, "_run_gh", fake_run)
	monkeypatch.setattr(SWEEP, "_gh_json", lambda arguments: rest_pages if "--paginate" in arguments else graphql_payload)
	monkeypatch.setattr(SWEEP.dt, "datetime", type("FixedDateTime", (dt.datetime,), {
		"now": classmethod(lambda cls, tz=None: NOW),
	}))
	monkeypatch.setenv("SINGLE_ISSUE_SECURITY_PASS_ENABLED", "true")
	monkeypatch.setenv("REPOSITORY", "o/r")
	monkeypatch.setenv("SECURITY_HOLD_REVIEW_WORKFLOW", "ai-review.yml")
	monkeypatch.delenv("SECURITY_HOLD_SWEEP_TOKEN_MODE", raising=False)
	monkeypatch.delenv("SECURITY_HOLD_FINDING_AUTHOR_TOKEN", raising=False)
	monkeypatch.delenv("SECURITY_PASS_TRANSIENT_HOLD_RETRY_MINUTES", raising=False)
	assert SWEEP.main() == 0
	out = capsys.readouterr().out
	if capped:
		assert not _dispatched(calls)
		assert "kind=transient_hold outcome=skip reason=retry_cap" in out
	else:
		assert _dispatched(calls)
		assert f"<!-- ai:security-followup-stale-dispatch:v1 head={HEAD} transient_hold={_hold_key(hold)} -->" in "\n".join(call[-1] for call in calls if call[:2] == ["api", "repos/o/r/issues/42/comments"])


# ---------------------------------------------------------------------------
# Issue #12533: must-fix hold resume
# ---------------------------------------------------------------------------

OLD_HEAD = "b" * 40


def _mf_hold(issue: int, minutes_old: int, *, head: str = HEAD, login: str = "bot", trailer: str = "") -> dict:
	return {
		"author": {"login": login},
		"body": f"held\n\n<!-- ai:must-fix-hold:v1 head={head} issue={issue} -->{trailer}",
		"createdAt": (NOW - dt.timedelta(minutes=minutes_old)).isoformat(),
	}


def _mf_dispatch(issue: int, attempt: int, minutes_old: int, *, head: str = HEAD) -> dict:
	return {
		"author": {"login": "bot"},
		"body": f"sent\n\n<!-- ai:must-fix-hold-dispatch:v1 head={head} issue={issue} attempt={attempt} -->",
		"createdAt": (NOW - dt.timedelta(minutes=minutes_old)).isoformat(),
	}


def test_must_fix_candidates_trust_and_dedupe() -> None:
	logins = {"bot"}
	assert SWEEP.must_fix_hold_candidates(_pr(_mf_hold(900, 5)), logins, NOW) == [(42, HEAD, 900, 1)]
	assert SWEEP.must_fix_hold_candidates(_pr(_mf_hold(900, 5, head=OLD_HEAD)), logins, NOW) == []
	assert SWEEP.must_fix_hold_candidates(_pr(_mf_hold(900, 5, login="mallory")), logins, NOW) == []
	assert SWEEP.must_fix_hold_candidates(_pr(_mf_hold(900, 5, trailer="\nquoted later")), logins, NOW) == []
	assert SWEEP.must_fix_hold_candidates(_pr(_mf_hold(900, 5), _mf_dispatch(900, 1, 1)), logins, NOW) == []


def test_must_fix_unreadable_retries_every_30_minutes_up_to_3(capsys) -> None:
	logins = {"bot"}
	assert SWEEP.must_fix_hold_candidates(_pr(_mf_hold(0, 10)), logins, NOW) == []
	assert SWEEP.must_fix_hold_candidates(_pr(_mf_hold(0, 31)), logins, NOW) == [(42, HEAD, 0, 1)]
	assert SWEEP.must_fix_hold_candidates(_pr(_mf_hold(0, 90), _mf_dispatch(0, 1, 10)), logins, NOW) == []
	assert SWEEP.must_fix_hold_candidates(_pr(_mf_hold(0, 90), _mf_dispatch(0, 1, 40)), logins, NOW) == [(42, HEAD, 0, 2)]
	capped = _pr(_mf_hold(0, 200), _mf_dispatch(0, 1, 150), _mf_dispatch(0, 2, 100), _mf_dispatch(0, 3, 50))
	capsys.readouterr()
	assert SWEEP.must_fix_hold_candidates(capped, logins, NOW) == []
	capped_out = capsys.readouterr().out
	assert "kind=must_fix_hold outcome=skip reason=retry_cap" in capped_out and "::error::PR #42" in capped_out
	# A newer hold for a real issue supersedes the unreadable one.
	assert SWEEP.must_fix_hold_candidates(_pr(_mf_hold(0, 90), _mf_hold(901, 5)), logins, NOW) == [(42, HEAD, 901, 1)]
	# The per-head cap stops further issues too.
	over_cap = _pr(_mf_hold(902, 5), _mf_dispatch(0, 1, 150), _mf_dispatch(0, 2, 100), _mf_dispatch(901, 1, 50))
	assert SWEEP.must_fix_hold_candidates(over_cap, logins, NOW) == []
	assert "kind=must_fix_hold outcome=skip reason=retry_cap" in capsys.readouterr().out


def _run_must_fix_main(monkeypatch, comments, *, issue_state_stdout: str, security: str = "false", must_fix: str | None = None):
	payload = _graphql(*comments)
	calls: list[list[str]] = []

	def fake_run(arguments: list[str]) -> subprocess.CompletedProcess[str]:
		calls.append(arguments)
		if arguments[:2] == ["api", "user"]:
			return subprocess.CompletedProcess(arguments, 0, "bot\n", "")
		if arguments[:2] == ["api", "graphql"]:
			return subprocess.CompletedProcess(arguments, 0, issue_state_stdout, "")
		return subprocess.CompletedProcess(arguments, 0, "{}", "")

	monkeypatch.setattr(SWEEP, "_run_gh", fake_run)
	monkeypatch.setattr(SWEEP, "_gh_json", lambda arguments: payload)
	monkeypatch.setattr(SWEEP.dt, "datetime", type("FixedDateTime", (dt.datetime,), {
		"now": classmethod(lambda cls, tz=None: NOW),
	}))
	monkeypatch.setenv("SINGLE_ISSUE_SECURITY_PASS_ENABLED", security)
	if must_fix is None:
		monkeypatch.delenv("REVIEW_UNREACHABLE_FOLLOWUP_ENABLED", raising=False)
	else:
		monkeypatch.setenv("REVIEW_UNREACHABLE_FOLLOWUP_ENABLED", must_fix)
	monkeypatch.setenv("REPOSITORY", "o/r")
	monkeypatch.setenv("SECURITY_HOLD_REVIEW_WORKFLOW", "ai-review.yml")
	monkeypatch.delenv("SECURITY_HOLD_SWEEP_TOKEN_MODE", raising=False)
	monkeypatch.delenv("AI_COMMENT_SIGNING_SECRET", raising=False)
	assert SWEEP.main() == 0
	return calls


def test_must_fix_closed_issue_dispatches_once_with_security_pass_off(monkeypatch, capsys) -> None:
	closed = '{"data":{"repository":{"i900":{"state":"CLOSED"}}}}'
	calls = _run_must_fix_main(monkeypatch, [_mf_hold(900, 5), _comment("findings", 25)], issue_state_stdout=closed)
	assert sum(1 for call in calls if call[:3] == ["workflow", "run", "ai-review.yml"]) == 1
	graphql_calls = [call for call in calls if call[:2] == ["api", "graphql"]]
	assert len(graphql_calls) == 1 and "i900: issue(number:900){state}" in graphql_calls[0][3]
	markers = [call for call in calls if call[:2] == ["api", "repos/o/r/issues/42/comments"]]
	assert len(markers) == 1 and markers[0][-1].endswith(f"<!-- ai:must-fix-hold-dispatch:v1 head={HEAD} issue=900 attempt=1 -->")
	# The security part (stale findings marker) did not run.
	assert not any("ai:security-followup-stale-dispatch:v1" in call[-1] for call in calls)
	assert "kind=must_fix_hold issue=900 outcome=dispatched marker=posted" in capsys.readouterr().out


def test_must_fix_open_issue_or_state_failure_does_not_dispatch(monkeypatch, capsys) -> None:
	open_state = '{"data":{"repository":{"i900":{"state":"OPEN"}}}}'
	calls = _run_must_fix_main(monkeypatch, [_mf_hold(900, 5)], issue_state_stdout=open_state)
	assert not _dispatched(calls)
	assert "reason=issue_open" in capsys.readouterr().out
	calls = _run_must_fix_main(monkeypatch, [_mf_hold(900, 5)], issue_state_stdout='{"errors":[{"type":"RATE_LIMITED"}]}')
	assert not _dispatched(calls)
	assert "reason=issue_state_unavailable" in capsys.readouterr().out


def test_must_fix_deleted_issue_dispatches(monkeypatch) -> None:
	missing = '{"data":{"repository":{"i900":null}},"errors":[{"type":"NOT_FOUND","path":["repository","i900"]}]}'
	assert _dispatched(_run_must_fix_main(monkeypatch, [_mf_hold(900, 5)], issue_state_stdout=missing))


def test_sweep_skips_when_both_switches_off(monkeypatch, capsys) -> None:
	calls = _run_must_fix_main(monkeypatch, [_mf_hold(900, 5)], issue_state_stdout="{}", must_fix="false")
	assert calls == []
	assert "outcome=skip reason=disabled" in capsys.readouterr().out


def test_must_fix_issue_states_one_call_for_many_candidates(monkeypatch) -> None:
	calls: list[list[str]] = []

	def fake_run(arguments: list[str]) -> subprocess.CompletedProcess[str]:
		calls.append(arguments)
		return subprocess.CompletedProcess(arguments, 0, '{"data":{"repository":{"i5":{"state":"OPEN"},"i7":{"state":"CLOSED"}}}}', "")

	monkeypatch.setattr(SWEEP, "_run_gh", fake_run)
	assert SWEEP._issue_states("o", "r", [7, 5, 7, 0]) == {5: "OPEN", 7: "CLOSED"}
	assert len(calls) == 1


def test_must_fix_marker_post_failure_warns(monkeypatch, capsys) -> None:
	monkeypatch.setattr(SWEEP, "_post_dispatch_marker", lambda *args, **kwargs: False)
	closed = '{"data":{"repository":{"i900":{"state":"CLOSED"}}}}'
	calls = _run_must_fix_main(monkeypatch, [_mf_hold(900, 5)], issue_state_stdout=closed)
	assert _dispatched(calls)
	out = capsys.readouterr().out
	assert "outcome=dispatched marker=failed" in out and "::warning::Dispatched ai-review.yml for the must-fix hold on PR #42" in out


# ---------------------------------------------------------------------------
# Issue #12765: resume a security hold once its follow-up closed as completed
# ---------------------------------------------------------------------------

SH_ENTRY = "iss_" + "1" * 16
SH_ENTRY_2 = "iss_" + "2" * 16
SH_PATH = "3" * 16


def _sh_record(entry: str = SH_ENTRY, *, followup: int = 900, tracker: int = 0, login: str = "bot", fenced: bool = False, pr: int = 42) -> dict:
	marker = f"<!-- ai:security-hold:v1 pr={pr} entry={entry} path={SH_PATH} followup={followup} tracker={tracker} -->"
	body = f"held\n\n```text\n{marker}\n```\n" if fenced else f"held\n\n- `x`\n\n{marker}"
	return {"author": {"login": login}, "body": body, "createdAt": (NOW - dt.timedelta(minutes=60)).isoformat()}


def _sh_release(entry: str = SH_ENTRY, *, head: str = HEAD, login: str = "bot") -> dict:
	return {
		"author": {"login": login},
		"body": f"released\n\n<!-- ai:security-hold-release:v1 pr=42 entry={entry} head={head} run=7 -->",
		"createdAt": (NOW - dt.timedelta(minutes=5)).isoformat(),
	}


def _sh_dispatch(followup: int, tracker: int, attempt: int, *, head: str = HEAD) -> dict:
	return {
		"author": {"login": "bot"},
		"body": f"sent\n\n<!-- ai:security-hold-dispatch:v1 head={head} followup={followup} tracker={tracker} attempt={attempt} -->",
		"createdAt": (NOW - dt.timedelta(minutes=10)).isoformat(),
	}


def test_security_hold_candidates_trust_release_and_dedupe(capsys) -> None:
	logins = {"bot"}
	candidates = SWEEP.security_hold_release_candidates
	assert candidates(_pr(_sh_record()), logins, NOW) == [(42, HEAD, 900, 0, 1)]
	# Untrusted author, fenced marker, other PR, pending follow-up: nothing.
	assert candidates(_pr(_sh_record(login="mallory")), logins, NOW) == []
	assert candidates(_pr(_sh_record(fenced=True)), logins, NOW) == []
	assert candidates(_pr(_sh_record(pr=43)), logins, NOW) == []
	assert candidates(_pr(_sh_record(followup=0)), logins, NOW) == []
	# Released for the current head: nothing; released for an older head: resume.
	assert candidates(_pr(_sh_record(), _sh_release()), logins, NOW) == []
	assert candidates(_pr(_sh_record(), _sh_release(head=OLD_HEAD)), logins, NOW) == [(42, HEAD, 900, 0, 1)]
	assert candidates(_pr(_sh_record(), _sh_release(login="mallory")), logins, NOW) == [(42, HEAD, 900, 0, 1)]
	# A record re-posted after a release (raised again) revokes it.
	reposted = {**_sh_record(), "createdAt": (NOW - dt.timedelta(minutes=1)).isoformat()}
	assert candidates(_pr(_sh_record(), _sh_release(), reposted), logins, NOW) == [(42, HEAD, 900, 0, 1)]
	# Read oldest first: the same comments in another order give the same answer.
	assert candidates(_pr(reposted, _sh_release(), _sh_record()), logins, NOW) == [(42, HEAD, 900, 0, 1)]
	# One dispatch per head and key; another head starts over.
	assert candidates(_pr(_sh_record(), _sh_dispatch(900, 0, 1)), logins, NOW) == []
	assert candidates(_pr(_sh_record(), _sh_dispatch(900, 0, 1, head=OLD_HEAD)), logins, NOW) == [(42, HEAD, 900, 0, 1)]
	# Tracker keys are candidates too.
	assert candidates(_pr(_sh_record(followup=0, tracker=555)), logins, NOW) == [(42, HEAD, 0, 555, 1)]
	# Cap 3 per head, with the operator signal.
	capsys.readouterr()
	capped = _pr(_sh_record(SH_ENTRY_2, followup=904), _sh_dispatch(901, 0, 1), _sh_dispatch(902, 0, 2), _sh_dispatch(903, 0, 3))
	assert candidates(capped, logins, NOW) == []
	out = capsys.readouterr().out
	assert "kind=security_hold outcome=skip reason=retry_cap" in out and "::error::PR #42 is still held by an unreachable security finding" in out


def _run_security_main(monkeypatch, comments, *, issue_state_stdout: str, tracker_pages=None):
	payload = _graphql(*comments)
	calls: list[list[str]] = []

	def fake_run(arguments: list[str]) -> subprocess.CompletedProcess[str]:
		calls.append(arguments)
		if arguments[:2] == ["api", "user"]:
			return subprocess.CompletedProcess(arguments, 0, "bot\n", "")
		if arguments[:2] == ["api", "graphql"]:
			return subprocess.CompletedProcess(arguments, 0, issue_state_stdout, "")
		return subprocess.CompletedProcess(arguments, 0, "{}", "")

	def fake_json(arguments: list[str]):
		calls.append(["json", *arguments])
		if "--paginate" in arguments:
			return tracker_pages
		return payload

	monkeypatch.setattr(SWEEP, "_run_gh", fake_run)
	monkeypatch.setattr(SWEEP, "_gh_json", fake_json)
	monkeypatch.setattr(SWEEP.dt, "datetime", type("FixedDateTime", (dt.datetime,), {
		"now": classmethod(lambda cls, tz=None: NOW),
	}))
	monkeypatch.setenv("SINGLE_ISSUE_SECURITY_PASS_ENABLED", "false")
	monkeypatch.delenv("REVIEW_UNREACHABLE_FOLLOWUP_ENABLED", raising=False)
	monkeypatch.setenv("REPOSITORY", "o/r")
	monkeypatch.setenv("SECURITY_HOLD_REVIEW_WORKFLOW", "ai-review.yml")
	monkeypatch.delenv("SECURITY_HOLD_SWEEP_TOKEN_MODE", raising=False)
	monkeypatch.delenv("AI_COMMENT_SIGNING_SECRET", raising=False)
	assert SWEEP.main() == 0
	return calls


def test_security_hold_completed_followup_dispatches_once_with_shared_state_read(monkeypatch, capsys) -> None:
	states = '{"data":{"repository":{"i900":{"state":"CLOSED","stateReason":"COMPLETED"},"i800":{"state":"OPEN","stateReason":null}}}}'
	calls = _run_security_main(monkeypatch, [_sh_record(), _mf_hold(800, 5)], issue_state_stdout=states)
	dispatches = [call for call in calls if call[:3] == ["workflow", "run", "ai-review.yml"]]
	# A normal review run (reviewers + editor), never the judge-only mode:
	# only a review that runs the editor stage can write the release.
	assert len(dispatches) == 1 and not any("force_rb_judge" in arg for arg in dispatches[0])
	# One state read for both parts, with stateReason.
	graphql_calls = [call for call in calls if call[:2] == ["api", "graphql"]]
	assert len(graphql_calls) == 1
	assert "i900: issue(number:900){state stateReason}" in graphql_calls[0][3] and "i800: issue(number:800)" in graphql_calls[0][3]
	markers = [call for call in calls if call[:2] == ["api", "repos/o/r/issues/42/comments"]]
	assert len(markers) == 1 and markers[0][-1].endswith(f"<!-- ai:security-hold-dispatch:v1 head={HEAD} followup=900 tracker=0 attempt=1 -->")
	out = capsys.readouterr().out
	assert "kind=security_hold followup=900 tracker=0 outcome=dispatched marker=posted" in out
	# The must-fix part keeps its outcome (issue 800 open).
	assert "kind=must_fix_hold issue=800 outcome=skip reason=issue_open" in out


@pytest.mark.parametrize("state,reason,expected", (
	("OPEN", "null", "reason=followup_open"),
	("CLOSED", '"NOT_PLANNED"', "reason=followup_not_completed"),
	("CLOSED", '"DUPLICATE"', "reason=followup_not_completed"),
))
def test_security_hold_not_completed_does_not_dispatch(monkeypatch, capsys, state: str, reason: str, expected: str) -> None:
	states = '{"data":{"repository":{"i900":{"state":"%s","stateReason":%s}}}}' % (state, reason)
	calls = _run_security_main(monkeypatch, [_sh_record()], issue_state_stdout=states)
	assert not _dispatched(calls)
	assert expected in capsys.readouterr().out


def test_security_hold_already_released_or_state_failure_does_not_dispatch(monkeypatch, capsys) -> None:
	completed = '{"data":{"repository":{"i900":{"state":"CLOSED","stateReason":"COMPLETED"}}}}'
	calls = _run_security_main(monkeypatch, [_sh_record(), _sh_release()], issue_state_stdout=completed)
	assert not _dispatched(calls) and not any(call[:2] == ["api", "graphql"] for call in calls)
	calls = _run_security_main(monkeypatch, [_sh_record()], issue_state_stdout='{"errors":[{"type":"RATE_LIMITED"}]}')
	assert not _dispatched(calls)
	assert "reason=issue_state_unavailable" in capsys.readouterr().out


def _tracker_comment(body: str, cid: int = 5) -> dict:
	return {"id": cid, "user": {"login": "bot"}, "body": body, "updated_at": "2026-10-06T11:00:00Z"}


def test_security_hold_tracker_entry_done_dispatches(monkeypatch, capsys) -> None:
	first = "<!-- ai:operator-step:entry key=review-live-copy-42 -->"
	open_pages = [[_tracker_comment(first + "\n- [ ] **Copy the hook**\n")]]
	calls = _run_security_main(monkeypatch, [_sh_record(followup=0, tracker=555)], issue_state_stdout="{}", tracker_pages=open_pages)
	assert not _dispatched(calls)
	assert "reason=tracker_open" in capsys.readouterr().out
	done_pages = [[_tracker_comment(first + "\n- [ ] **Copy the hook**\n", 5), _tracker_comment(first + "\n- [x] **Copy the hook**\n", 9)]]
	calls = _run_security_main(monkeypatch, [_sh_record(followup=0, tracker=555)], issue_state_stdout="{}", tracker_pages=done_pages)
	assert _dispatched(calls)
	assert "kind=security_hold followup=0 tracker=555 outcome=dispatched" in capsys.readouterr().out
	# An untrusted ticked entry does not count.
	forged = [[_tracker_comment(first + "\n- [ ] **Copy the hook**\n", 5), {**_tracker_comment(first + "\n- [x] x\n", 9), "user": {"login": "mallory"}}]]
	assert not _dispatched(_run_security_main(monkeypatch, [_sh_record(followup=0, tracker=555)], issue_state_stdout="{}", tracker_pages=forged))


def test_issue_states_with_reason(monkeypatch) -> None:
	def fake_run(arguments: list[str]) -> subprocess.CompletedProcess[str]:
		return subprocess.CompletedProcess(arguments, 0, '{"data":{"repository":{"i5":{"state":"CLOSED","stateReason":"NOT_PLANNED"},"i7":null}},"errors":[{"type":"NOT_FOUND","path":["repository","i7"]}]}', "")

	monkeypatch.setattr(SWEEP, "_run_gh", fake_run)
	assert SWEEP._issue_states("o", "r", [5, 7], with_reason=True) == {5: ("CLOSED", "NOT_PLANNED"), 7: ("NOT_FOUND", None)}


def test_security_hold_record_beyond_comment_window_uses_full_history(monkeypatch, capsys) -> None:
	# Issue #12765: the record is posted once and can fall out of the newest
	# 100 comments; a truncated window gets one full-history read.
	filler = [{"author": {"login": "bot"}, "body": "noise", "createdAt": NOW.isoformat()}]
	pr_payload = {**_pr(*filler), "comments": {"nodes": filler, "pageInfo": {"hasPreviousPage": True}}}
	graphql_payload = {"data": {"repository": {
		"defaultBranchRef": {"name": "main"},
		"pullRequests": {"nodes": [pr_payload], "pageInfo": {"hasNextPage": False}},
	}}}
	record = _sh_record()
	rest_pages = [[{"user": {"login": "bot", "type": "Bot"}, "body": record["body"], "created_at": record["createdAt"]}, _rest_comment(filler[0])]]
	calls: list[list[str]] = []
	states = '{"data":{"repository":{"i900":{"state":"CLOSED","stateReason":"COMPLETED"}}}}'

	def fake_run(arguments: list[str]) -> subprocess.CompletedProcess[str]:
		calls.append(arguments)
		if arguments[:2] == ["api", "user"]:
			return subprocess.CompletedProcess(arguments, 0, "bot\n", "")
		if arguments[:2] == ["api", "graphql"]:
			return subprocess.CompletedProcess(arguments, 0, states, "")
		return subprocess.CompletedProcess(arguments, 0, "{}", "")

	def fake_json(arguments: list[str]):
		calls.append(["json", *arguments])
		return rest_pages if "--paginate" in arguments else graphql_payload

	monkeypatch.setattr(SWEEP, "_run_gh", fake_run)
	monkeypatch.setattr(SWEEP, "_gh_json", fake_json)
	monkeypatch.setattr(SWEEP.dt, "datetime", type("FixedDateTime", (dt.datetime,), {
		"now": classmethod(lambda cls, tz=None: NOW),
	}))
	monkeypatch.setenv("SINGLE_ISSUE_SECURITY_PASS_ENABLED", "true")
	monkeypatch.delenv("REVIEW_UNREACHABLE_FOLLOWUP_ENABLED", raising=False)
	monkeypatch.setenv("REPOSITORY", "o/r")
	monkeypatch.setenv("SECURITY_HOLD_REVIEW_WORKFLOW", "ai-review.yml")
	monkeypatch.delenv("SECURITY_HOLD_SWEEP_TOKEN_MODE", raising=False)
	monkeypatch.delenv("AI_COMMENT_SIGNING_SECRET", raising=False)
	assert SWEEP.main() == 0
	assert "kind=security_hold followup=900 tracker=0 outcome=dispatched" in capsys.readouterr().out
	# One history read, shared with the stale security-pass check.
	assert sum(1 for call in calls if call[:1] == ["json"] and "--paginate" in call) == 1


@pytest.mark.parametrize("order", ("done_first", "open_first"))
def test_security_hold_tracker_result_is_per_pr_on_a_shared_tracker(monkeypatch, capsys, order: str) -> None:
	# Issue #12765: every PR's live-copy entry sits on the one operator-step
	# tracker, so one PR's entry state must never decide another PR's.
	entry_done = {42: True, 43: False}
	reads: list[tuple[int, int]] = []

	def fake_tracker(repository: str, tracker: int, pr_number: int, logins) -> bool:
		reads.append((tracker, pr_number))
		return entry_done[pr_number]

	dispatched_prs: list[str] = []

	def fake_run(arguments: list[str]) -> subprocess.CompletedProcess[str]:
		if arguments[:2] == ["workflow", "run"]:
			dispatched_prs.append(next(arg for arg in arguments if arg.startswith("pr_number=")))
		return subprocess.CompletedProcess(arguments, 0, "{}", "")

	monkeypatch.setattr(SWEEP, "_tracker_entry_done", fake_tracker)
	monkeypatch.setattr(SWEEP, "_run_gh", fake_run)
	monkeypatch.setattr(SWEEP, "_post_dispatch_marker", lambda repository, pr_number, body: True)
	candidates = [(42, HEAD, 0, 555, 1), (43, OLD_HEAD, 0, 555, 1)]
	if order == "open_first":
		candidates.reverse()
	count = SWEEP._resume_security_holds("o/r", "ai-review.yml", "main", candidates, {}, {"bot"})
	assert count == 1 and dispatched_prs == ["pr_number=42"]
	assert sorted(reads) == [(555, 42), (555, 43)]
	out = capsys.readouterr().out
	assert "pr=43 " in out and "reason=tracker_open" in out
