"""Needs-human digest in scripts/operator_step_issue.py (plan item 4a, D6)."""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BOT = "pipeline-bot"
REPO = "o/r"
NOW = "2026-10-08T00:00:00Z"


def _load():
	spec = importlib.util.spec_from_file_location("operator_step_issue_digest", ROOT / "scripts" / "operator_step_issue.py")
	assert spec and spec.loader
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


writer = _load()


class FakeGitHub:
	"""A tiny in-memory GitHub for the calls the digest helper makes."""

	def __init__(self, issues: list[dict] | None = None, open_needs_human: list[dict] | None = None) -> None:
		self.issues = issues or []
		self.open_needs_human = open_needs_human or []
		self.calls: list[list[str]] = []
		self.labels_added: list[tuple[str, str]] = []
		self.labels_removed: list[str] = []
		self.next_number = 900
		self.comments: dict[int, list[dict]] = {}
		self.next_comment_id = 5000
		# `<sha>...stable` compare status per commit; a missing or "error" status fails the call.
		self.compare_status: dict[str, str] = {}
		self.closed: list[int] = []
		self.closed_issues: dict[int, dict] = {}
		self.reopened: list[int] = []
		# Daily observable tick (#10118): repository settings, PRs and workflow runs.
		# "error" (or a missing PR / workflow) fails the call.
		self.repo_settings: dict | str = "error"
		self.pulls: dict[int, dict] = {}
		self.workflow_runs: dict[str, list[dict]] = {}

	def __call__(self, args: list[str], *, allow_existing_label: bool = False) -> str:
		self.calls.append(args)
		if args[:2] == ["label", "create"]:
			return ""
		if args[:2] == ["api", "user"]:
			return BOT
		if args[0] == "api" and len(args) > 1 and args[1].startswith(f"repos/{REPO}/compare/"):
			status = self.compare_status.get(args[1].split("/compare/", 1)[1].split("...", 1)[0], "error")
			if status == "error":
				raise writer.ApiError("compare failed: HTTP 404")
			return status + "\n"
		if args == ["api", f"repos/{REPO}"]:
			if self.repo_settings == "error":
				raise writer.ApiError("repo read failed: HTTP 403")
			return json.dumps(self.repo_settings)
		pull = re.fullmatch(rf"repos/{re.escape(REPO)}/pulls/([0-9]+)", args[1]) if len(args) == 2 and args[0] == "api" else None
		if pull:
			if int(pull.group(1)) not in self.pulls:
				raise writer.ApiError("pull read failed: HTTP 404")
			return json.dumps(self.pulls[int(pull.group(1))])
		runs = re.fullmatch(rf"repos/{re.escape(REPO)}/actions/workflows/([A-Za-z0-9_.-]+)/runs\?status=success&per_page=1", args[1]) if len(args) == 2 and args[0] == "api" else None
		if runs:
			if runs.group(1) not in self.workflow_runs:
				raise writer.ApiError("workflow runs read failed: HTTP 404")
			return json.dumps({"total_count": len(self.workflow_runs[runs.group(1)]), "workflow_runs": self.workflow_runs[runs.group(1)]})
		if args[:2] == ["api", "-X"] and args[2] == "POST" and args[3].endswith("/labels"):
			self.labels_added.append((args[3], args[-1]))
			return "{}"
		if args[:3] == ["api", "-X", "DELETE"]:
			self.labels_removed.append(args[3])
			return "{}"
		if args[:3] == ["api", "-X", "PATCH"] and "state=closed" in args and "/comments/" not in args[3]:
			number = int(args[3].rsplit("/", 1)[1])
			self.closed.append(number)
			self.closed_issues.update({issue["number"]: issue for issue in self.issues if issue["number"] == number})
			self.issues[:] = [issue for issue in self.issues if issue["number"] != number]
			return "{}"
		if args[:3] == ["api", "-X", "PATCH"] and "state=open" in args:
			number = int(args[3].rsplit("/", 1)[1])
			self.reopened.append(number)
			if number in self.closed_issues:
				self.issues.append(dict(self.closed_issues.pop(number), state_reason="reopened"))
			return "{}"
		if args[:2] == ["api", "-X"] and args[2] == "PATCH":
			number = int(args[3].rsplit("/", 1)[1])
			body = args[-1][len("body="):]
			for issue in self.issues:
				if issue["number"] == number:
					issue["body"] = body
			return "{}"
		if args[0] == "api" and args[1].startswith(f"repos/{REPO}/issues?labels=ai:operator-step"):
			return json.dumps([dict(issue) for issue in self.issues])
		single = re.fullmatch(rf"repos/{re.escape(REPO)}/issues/([0-9]+)", args[1]) if len(args) == 2 and args[0] == "api" else None
		if single:
			number = int(single.group(1))
			if number in self.closed_issues:
				return json.dumps(dict(self.closed_issues[number], state="closed"))
			return json.dumps(next(dict({"state": "open"}, **issue) for issue in self.issues if issue["number"] == number))
		comments_path = re.fullmatch(rf"repos/{re.escape(REPO)}/issues/([0-9]+)/comments(\?per_page=100)?", args[-1] if "--slurp" in args else (args[1] if len(args) > 1 else ""))
		if "--slurp" in args and comments_path:
			return json.dumps([self.comments.get(int(comments_path.group(1)), [])])
		if args[0] == "api" and comments_path and "-f" in args:
			comment = {"id": self.next_comment_id, "body": args[-1][len("body="):], "user": {"login": BOT}}
			self.next_comment_id += 1
			self.comments.setdefault(int(comments_path.group(1)), []).append(comment)
			return json.dumps(comment)
		if "--slurp" in args:
			return json.dumps([self.open_needs_human])
		if args[0] == "api" and args[1] == f"repos/{REPO}/issues":
			fields = dict(arg.split("=", 1) for arg in args[2:] if "=" in arg)
			issue = {"number": self.next_number, "body": fields["body"], "user": {"login": BOT},
				"labels": [{"name": fields["labels[]"]}], "html_url": f"https://github.com/{REPO}/issues/{self.next_number}"}
			self.next_number += 1
			self.issues.append(issue)
			self.created = fields
			return json.dumps(issue)
		raise AssertionError(f"unexpected gh call: {args}")

	def patches(self) -> list[list[str]]:
		return [args for args in self.calls if args[:3] == ["api", "-X", "PATCH"]]


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeGitHub:
	monkeypatch.delenv("NEEDS_HUMAN_DIGEST_ENABLED", raising=False)
	monkeypatch.delenv("OPERATOR_STEP_AUTO_RESOLVE_ENABLED", raising=False)
	# _ensure_operator_label reads the label registration next to the writer's
	# checkout; give it a hermetic one (values mirror scripts/label_helpers.sh) so
	# these tests do not depend on .github/ai/label_contract.v1.json being present.
	# tests/test_activation_verify.py covers the real registration.
	contract_path = tmp_path / ".github/ai/label_contract.v1.json"
	contract_path.parent.mkdir(parents=True)
	contract_path.write_text(json.dumps({"labels": {"ai:operator-step": {
		"color": "fbca04",
		"description": "Steps only a person can take; the pipeline continues and gated work stays off until they are done",
	}}}), encoding="utf-8")
	monkeypatch.setattr(writer, "__file__", str(tmp_path / "scripts" / "operator_step_issue.py"))
	gh = FakeGitHub()
	monkeypatch.setattr(writer, "_gh", gh)
	return gh


def _park(item: int, **extra) -> dict:
	args = {"kind": "issue", "stop": "blocked", "reason": "item_cap", "link": "", "trusted_login": BOT, "now": NOW}
	args.update(extra)
	return writer.needs_human_park(REPO, item, args.pop("kind"), args.pop("stop"), args.pop("reason"), **args)


def test_needs_human_digest_park_creates_the_digest_with_operator_step_label(fake: FakeGitHub) -> None:
	link = f"https://github.com/{REPO}/issues/7#issuecomment-55"
	result = _park(7, link=link)
	assert result["outcome"] == "parked" and result["newly_parked"] is True and result["issue"] == 900
	assert fake.created["labels[]"] == "ai:operator-step"
	body = fake.created["body"]
	assert body.split("\n", 1)[0] == writer.NEEDS_HUMAN_MARKER
	assert "ai:needs-human-latch" not in body and "staged_support" not in body
	assert f"[last verdict]({link})" in body
	assert fake.labels_added == [(f"repos/{REPO}/issues/7/labels", "labels[]=ai:needs-human")]


def test_needs_human_digest_park_updates_an_existing_entry_once(fake: FakeGitHub) -> None:
	_park(7)
	result = _park(7, reason="still_blocked_24h", item_labeled=True)
	assert result["outcome"] == "updated" and result["newly_parked"] is False
	entries, overflow, _ = writer.parse_digest(fake.issues[0]["body"])
	assert list(entries) == [7] and overflow == []
	assert "still_blocked_24h" in entries[7]["line"]
	assert len(fake.labels_added) == 1  # --item-labeled skips the label write.
	assert len([issue for issue in fake.issues]) == 1


def test_needs_human_digest_entry_cap_and_overflow(fake: FakeGitHub) -> None:
	entries = {
		n: {"kind": "issue", "parked": NOW, "line": writer.render_digest_entry(n, "issue", "blocked", "item_cap", "", NOW)}
		for n in range(1, writer.NEEDS_HUMAN_MAX_ENTRIES + 1)
	}
	fake.issues.append({"number": 5, "body": writer.render_digest(entries, []), "user": {"login": BOT}})
	result = _park(1001)
	assert result["newly_parked"] is True and result["overflow"] == 1
	parsed, overflow, dropped = writer.parse_digest(fake.issues[0]["body"])
	assert len(parsed) == writer.NEEDS_HUMAN_MAX_ENTRIES and overflow == [1001] and dropped == 0
	assert "...and 1 more parked items" in fake.issues[0]["body"]
	assert len(fake.issues[0]["body"].encode("utf-8")) <= writer.MAX_BODY
	assert _park(1001, item_labeled=True)["newly_parked"] is False


def test_needs_human_digest_prune_removes_closed_items_and_promotes_overflow(fake: FakeGitHub) -> None:
	entries = {
		n: {"kind": "issue", "parked": NOW, "line": writer.render_digest_entry(n, "issue", "blocked", "item_cap", "", NOW)}
		for n in (7, 8)
	}
	fake.issues.append({"number": 5, "body": writer.render_digest(entries, [9]), "user": {"login": BOT}})
	fake.open_needs_human = [{"number": 8, "labels": [{"name": "ai:needs-human"}]},
		{"number": 9, "labels": [{"name": "ai:needs-human"}], "pull_request": {}}]
	result = writer.needs_human_prune(REPO, BOT, now=NOW)
	assert result["removed"] == [7]
	parsed, overflow, _ = writer.parse_digest(fake.issues[0]["body"])
	assert sorted(parsed) == [8, 9] and overflow == [] and parsed[9]["kind"] == "pr"
	calls = len(fake.calls)
	assert writer.needs_human_prune(REPO, BOT, now=NOW)["removed"] == []
	assert len(fake.patches()) == 1 and len(fake.calls) == calls + 2  # Unchanged: no second PATCH.


def test_needs_human_digest_lists_unparked_items_without_parking_them(fake: FakeGitHub) -> None:
	"""2026-11-20: the digest read "Nothing is waiting." while #9283, #9261,
	#9839 and #9821 carried ai:needs-human. Items that carry the label without
	being parked are now listed in a separate, marker-free section, which
	parse_digest (and the unblock scan's parked list) never sees."""
	fake.issues.append({"number": 5, "body": writer.render_digest({}, []), "user": {"login": BOT}})
	fake.open_needs_human = [
		{"number": 9839, "labels": [{"name": "ai:needs-human"}], "pull_request": {}},
		{"number": 9261, "labels": [{"name": "ai:needs-human"}]},
	]
	result = writer.needs_human_prune(REPO, BOT, now=NOW)
	assert result["items"] == []  # The scan's parked list is unchanged.
	body = fake.issues[0]["body"]
	assert "_Nothing is parked._" in body and "_Nothing is waiting._" not in body
	assert writer.NEEDS_HUMAN_UNPARKED_MARKER in body
	assert "- #9261 (issue)\n- #9839 (pr)" in body
	assert writer.parse_digest(body) == ({}, [], 0)
	assert writer.parse_unparked(body) == [(9261, "issue"), (9839, "pr")]
	# No-change guard: an identical listing writes nothing.
	patches = len(fake.patches())
	assert writer.needs_human_prune(REPO, BOT, now=NOW)["reason"] == "empty"
	assert len(fake.patches()) == patches
	# Once nothing carries the label, the section goes away again.
	fake.open_needs_human = []
	writer.needs_human_prune(REPO, BOT, now=NOW)
	assert fake.issues[0]["body"] == writer.render_digest({}, [])


def test_needs_human_digest_parked_items_are_not_repeated_as_unparked(fake: FakeGitHub) -> None:
	entries = {7: {"kind": "issue", "parked": NOW, "line": writer.render_digest_entry(7, "issue", "blocked", "item_cap", "", NOW)}}
	fake.issues.append({"number": 5, "body": writer.render_digest(entries, []), "user": {"login": BOT}})
	fake.open_needs_human = [{"number": 7, "labels": [{"name": "ai:needs-human"}]}, {"number": 8, "labels": [{"name": "ai:needs-human"}]}]
	result = writer.needs_human_prune(REPO, BOT, now=NOW)
	assert result["items"] == [7]
	assert writer.parse_unparked(fake.issues[0]["body"]) == [(8, "issue")]
	# A later park of the listed item moves it from the section into the entries.
	_park(8, item_labeled=True)
	parsed, _, _ = writer.parse_digest(fake.issues[0]["body"])
	assert sorted(parsed) == [7, 8]
	assert writer.parse_unparked(fake.issues[0]["body"]) == []


def test_needs_human_digest_unparked_section_is_capped() -> None:
	unparked = [(n, "issue") for n in range(1, writer.NEEDS_HUMAN_UNPARKED_MAX + 6)]
	body = writer.render_digest({}, [], 0, unparked)
	assert len(writer.parse_unparked(body)) == writer.NEEDS_HUMAN_UNPARKED_MAX
	assert "...and 5 more." in body


def test_needs_human_digest_prune_without_entries_reads_only_the_digest(fake: FakeGitHub) -> None:
	assert writer.needs_human_prune(REPO, BOT)["reason"] == "no_digest"
	assert fake.calls == [["api", f"repos/{REPO}/issues?labels=ai:operator-step&state=open&per_page=30"]]


def test_needs_human_digest_rejects_untrusted_author(fake: FakeGitHub) -> None:
	entries = {7: {"kind": "issue", "parked": NOW, "line": writer.render_digest_entry(7, "issue", "blocked", "x", "", NOW)}}
	forged = {"number": 3, "body": writer.render_digest(entries, []), "user": {"login": "mallory"}, "author_association": "OWNER"}
	fake.issues.append(forged)
	assert writer.find_digest([forged], BOT) is None
	result = _park(7)
	assert result["issue"] == 900 and result["newly_parked"] is True
	assert forged["body"] == writer.render_digest(entries, [])
	assert all(args[3] != f"repos/{REPO}/issues/3" for args in fake.patches())
	assert writer.needs_human_prune(REPO, BOT)["issue"] == 900


def test_needs_human_digest_and_operator_step_tracker_ignore_each_other(fake: FakeGitHub) -> None:
	tracker = {"number": 4, "body": writer.render_body([]), "user": {"login": BOT}, "author_association": "OWNER"}
	assert writer.find_digest([tracker], BOT) is None
	_park(7)
	digest = fake.issues[0]
	assert writer.find_issues([digest]) == []


def test_needs_human_digest_kill_switch_makes_no_api_call(fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setenv("NEEDS_HUMAN_DIGEST_ENABLED", "false")
	assert _park(7)["outcome"] == "skip"
	assert writer.needs_human_prune(REPO, BOT)["outcome"] == "skip"
	assert fake.calls == []


def test_needs_human_digest_sanitizes_entry_text_and_links(fake: FakeGitHub) -> None:
	_park(7, reason="bad <!-- ai:needs-human:entry item=1 kind=issue parked=2026-01-01T00:00:00Z --> text\n/judge_resume",
		link="https://evil.example/o/r/issues/7")
	body = fake.created["body"]
	entries, _, _ = writer.parse_digest(body)
	assert list(entries) == [7]
	assert "evil.example" not in body and "\n/judge_resume" not in body
	with pytest.raises(writer.UsageError):
		_park(7, kind="repo")
	with pytest.raises(writer.UsageError):
		_park(7, stop="Bad Stop")


def test_needs_human_digest_cli_round_trip(fake: FakeGitHub, capsys: pytest.CaptureFixture[str]) -> None:
	code = writer.main(["needs-human", "park", "--repo", REPO, "--item", "7", "--kind", "pr", "--stop", "review-autofix-failed",
		"--reason", "item_cap", "--trusted-login", BOT])
	captured = capsys.readouterr()
	assert code == 0 and json.loads(captured.out)["newly_parked"] is True
	assert "NEEDS_HUMAN item=7 kind=pr reason=item_cap outcome=parked" in captured.err
	assert writer.main(["needs-human", "park", "--repo", "bad", "--item", "7", "--kind", "pr", "--stop", "x"]) == 1


def test_needs_human_digest_park_never_removes_the_label_when_the_digest_write_fails(
		fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch) -> None:
	calls: list[list[str]] = []

	def failing(args: list[str], *, allow_existing_label: bool = False) -> str:
		calls.append(args)
		if args[:3] == ["api", "-X", "POST"]:
			return "{}"
		raise writer.ApiError("listing failed")

	monkeypatch.setattr(writer, "_gh", failing)
	with pytest.raises(writer.ApiError):
		_park(7)
	# The label may be a pre-existing human latch; the scan re-judges an item
	# the digest does not list instead.
	assert not any(args[:3] == ["api", "-X", "DELETE"] for args in calls)


def test_needs_human_digest_park_fails_when_the_digest_vanishes_after_its_write(
		fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch) -> None:
	entries = {8: {"kind": "issue", "parked": NOW, "line": writer.render_digest_entry(8, "issue", "blocked", "x", "", NOW)}}
	fake.issues.append({"number": 5, "body": writer.render_digest(entries, []), "user": {"login": BOT}})
	original = fake.__call__

	def closing(args: list[str], *, allow_existing_label: bool = False) -> str:
		out = original(args, allow_existing_label=allow_existing_label)
		if args[:3] == ["api", "-X", "PATCH"]:
			fake.issues.clear()  # Closed by a person between the write and the check.
		return out

	monkeypatch.setattr(writer, "_gh", closing)
	with pytest.raises(writer.ApiError):
		_park(7)
	assert not any(args[0] == "api" and args[1] == f"repos/{REPO}/issues" for args in fake.calls)


def test_needs_human_digest_park_merges_into_an_older_concurrent_digest(
		fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch) -> None:
	original = fake.__call__
	other = {"number": 5, "body": writer.render_digest({}, []), "user": {"login": BOT}}

	def racing(args: list[str], *, allow_existing_label: bool = False) -> str:
		if args[:3] == ["api", "-X", "PATCH"] and "state=closed" in args:
			fake.issues[:] = [issue for issue in fake.issues if issue["number"] != int(args[3].rsplit("/", 1)[1])]
			return "{}"
		out = original(args, allow_existing_label=allow_existing_label)
		if args[0] == "api" and args[1] == f"repos/{REPO}/issues" and other not in fake.issues:
			fake.issues.insert(0, other)  # Another writer created #5 at the same time.
		return out

	monkeypatch.setattr(writer, "_gh", racing)
	result = _park(7)
	assert result["issue"] == 5 and result["newly_parked"] is True
	assert [issue["number"] for issue in fake.issues] == [5]
	assert list(writer.parse_digest(other["body"])[0]) == [7]


def test_needs_human_digest_prune_reports_the_items_it_lists(fake: FakeGitHub) -> None:
	assert writer.needs_human_prune(REPO, BOT)["items"] == []
	entries = {n: {"kind": "issue", "parked": NOW, "line": writer.render_digest_entry(n, "issue", "blocked", "x", "", NOW)} for n in (7, 8)}
	fake.issues.append({"number": 5, "body": writer.render_digest(entries, [9]), "user": {"login": BOT}})
	fake.open_needs_human = [{"number": n, "labels": [{"name": "ai:needs-human"}]} for n in (8, 9)]
	assert writer.needs_human_prune(REPO, BOT, now=NOW)["items"] == [8, 9]


def test_needs_human_digest_link_label_matches_its_target() -> None:
	project = writer.render_digest_entry(40, "project", "project-failed", "x", "https://github.com/o/r/issues/40", NOW)
	assert "[details](https://github.com/o/r/issues/40)" in project and "last verdict" not in project
	verdict = writer.render_digest_entry(7, "issue", "blocked", "x", "https://github.com/o/r/issues/7#issuecomment-1", NOW)
	assert "[last verdict](" in verdict


def test_needs_human_digest_prune_skips_when_the_digest_changed_since_its_read(
		fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch) -> None:
	entries = {7: {"kind": "issue", "parked": NOW, "line": writer.render_digest_entry(7, "issue", "blocked", "x", "", NOW)}}
	digest = {"number": 5, "body": writer.render_digest(entries, []), "user": {"login": BOT}}
	fake.issues.append(digest)
	fake.open_needs_human = []
	original = fake.__call__

	def racing(args: list[str], *, allow_existing_label: bool = False) -> str:
		out = original(args, allow_existing_label=allow_existing_label)
		if "--slurp" in args:
			digest["body"] += "- #8 (issue); parked by a concurrent writer\n"
		return out

	monkeypatch.setattr(writer, "_gh", racing)
	result = writer.needs_human_prune(REPO, BOT, now=NOW)
	assert result["outcome"] == "skip" and result["reason"] == "concurrent_update"
	assert fake.patches() == []


def test_needs_human_digest_park_reports_the_park_when_the_post_create_listing_fails(
		fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch) -> None:
	original = fake.__call__
	listings = {"count": 0}

	def flaky(args: list[str], *, allow_existing_label: bool = False) -> str:
		if args[0] == "api" and args[1].startswith(f"repos/{REPO}/issues?labels=ai:operator-step"):
			listings["count"] += 1
			if listings["count"] == 2:
				raise writer.ApiError("listing failed after create")
		return original(args, allow_existing_label=allow_existing_label)

	monkeypatch.setattr(writer, "_gh", flaky)
	result = _park(7)
	# The digest holds the entry, so the caller must still get newly_parked for its alert.
	assert result["issue"] == 900 and result["newly_parked"] is True
	assert list(writer.parse_digest(fake.issues[0]["body"])[0]) == [7]


def test_needs_human_digest_prune_merges_and_closes_a_duplicate_digest(fake: FakeGitHub) -> None:
	def entry(n: int) -> dict:
		return {"kind": "issue", "parked": NOW, "line": writer.render_digest_entry(n, "issue", "blocked", "x", "", NOW)}

	oldest = {"number": 5, "body": writer.render_digest({7: entry(7)}, []), "user": {"login": BOT}}
	duplicate = {"number": 6, "body": writer.render_digest({8: entry(8)}, []), "user": {"login": BOT}}
	fake.issues.extend([oldest, duplicate])
	fake.open_needs_human = [{"number": n, "labels": [{"name": "ai:needs-human"}]} for n in (7, 8)]
	result = writer.needs_human_prune(REPO, BOT, now=NOW)
	assert result["issue"] == 5 and result["items"] == [7, 8]
	assert sorted(writer.parse_digest(oldest["body"])[0]) == [7, 8]
	closes = [args for args in fake.patches() if "state=closed" in args]
	assert [args[3] for args in closes] == [f"repos/{REPO}/issues/6"]


def test_needs_human_digest_prune_skips_closing_a_duplicate_changed_since_its_read(
		fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch) -> None:
	def entry(n: int) -> dict:
		return {"kind": "issue", "parked": NOW, "line": writer.render_digest_entry(n, "issue", "blocked", "x", "", NOW)}

	oldest = {"number": 5, "body": writer.render_digest({7: entry(7)}, []), "user": {"login": BOT}}
	duplicate = {"number": 6, "body": writer.render_digest({8: entry(8)}, []), "user": {"login": BOT}}
	fake.issues.extend([oldest, duplicate])
	fake.open_needs_human = [{"number": n, "labels": [{"name": "ai:needs-human"}]} for n in (7, 8, 9)]
	original = fake.__call__

	def racing(args: list[str], *, allow_existing_label: bool = False) -> str:
		out = original(args, allow_existing_label=allow_existing_label)
		if "--slurp" in args:
			# A concurrent park wrote #9 to the duplicate after prune read it.
			duplicate["body"] = writer.render_digest({8: entry(8), 9: entry(9)}, [])
		return out

	monkeypatch.setattr(writer, "_gh", racing)
	result = writer.needs_human_prune(REPO, BOT, now=NOW)
	assert result["outcome"] == "skip" and result["reason"] == "concurrent_update"
	assert result["items"] == [7, 8, 9]
	assert fake.patches() == []


# --- operator-step tick (plan item 4d) ----------------------------------------

STEPS = [{"title": "Set NIGHTLY_REPORT_ENABLED", "instructions": "gh variable set NIGHTLY_REPORT_ENABLED --body true"}]
# `tick` ticks a sourced entry only when every unticked step waits for a release
# (the resolve rule); STEPS is a human step (a repository variable) and is never
# ticked by the merge reaching stable (pr-9725, 2026-12-07).
TICK_STEPS = [{"title": "Ship the change to consumers", "instructions": "The promote cycle tags stable.",
	"dormant_until": "@stable contains the merge"}]
# The promote cycle ticks a sourced entry only when every unticked step is a
# release step (same rule as `resolve`): STEPS is a human step, so the tick
# tests below use RELEASE_STEPS (defined with the resolve tests).


def _git_repo(tmp_path: Path) -> tuple[Path, str, str, str]:
	"""base <- stable on main, and side branching from base (not in stable)."""
	repo = tmp_path / "repo"
	repo.mkdir()

	def git(*args: str) -> str:
		return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
			"-c", "commit.gpgsign=false", *args], check=True, capture_output=True, text=True).stdout.strip()

	git("init", "-q")
	git("commit", "-q", "--allow-empty", "-m", "base")
	base = git("rev-parse", "HEAD")
	git("commit", "-q", "--allow-empty", "-m", "stable")
	stable = git("rev-parse", "HEAD")
	git("checkout", "-q", "-b", "side", base)
	git("commit", "-q", "--allow-empty", "-m", "side")
	side = git("rev-parse", "HEAD")
	return repo, base, stable, side


def _tracker(fake: FakeGitHub, number: int = 4) -> int:
	fake.issues.append({"number": number, "body": writer.render_body([]), "user": {"login": BOT}, "author_association": "OWNER",
		"html_url": f"https://github.com/{REPO}/issues/{number}"})
	return number


def _entry_comment(fake: FakeGitHub, number: int, comment_id: int, body: str, login: str = BOT) -> None:
	fake.comments.setdefault(number, []).append({"id": comment_id, "body": body, "user": {"login": login}})


def _posts(fake: FakeGitHub, number: int) -> list[list[str]]:
	return [args for args in fake.calls if args[:2] == ["api", f"repos/{REPO}/issues/{number}/comments"] and "-f" in args]


def test_operator_step_tick_appends_a_superseding_comment_and_never_patches(fake: FakeGitHub, tmp_path: Path) -> None:
	repo, base, stable, _ = _git_repo(tmp_path)
	number = _tracker(fake)
	original = writer.render_entry("pr-1", "Activation of PR #1", RELEASE_STEPS, base)
	_entry_comment(fake, number, 10, original)
	result = writer.tick(REPO, stable, str(repo), BOT)
	assert result["issue"] == number and result["ticked"] == ["pr-1"] and result["skipped"] == {}
	assert fake.patches() == []
	assert fake.comments[number][0]["body"] == original  # Never edited.
	ticked = fake.comments[number][-1]
	assert ticked["id"] > 10
	lines = ticked["body"].split("\n")
	assert lines[0] == "<!-- ai:operator-step:entry key=pr-1 -->"
	assert lines[1] == f"<!-- ai:operator-step:source-sha={base} -->"
	assert "- [x] **Ship the change to consumers**" in lines and "- [ ] **Ship the change to consumers**" not in lines
	assert f"<!-- ai:operator-step:done stable={stable} -->" in lines
	# A second run finds the done marker on the newest comment: no second write.
	again = writer.tick(REPO, stable, str(repo), BOT)
	assert again["ticked"] == [] and again["skipped"] == {"already_done": 1}
	assert len(_posts(fake, number)) == 1


def test_operator_step_tick_skips_non_ancestor_and_unknown_commits(fake: FakeGitHub, tmp_path: Path) -> None:
	repo, _, stable, side = _git_repo(tmp_path)
	number = _tracker(fake)
	_entry_comment(fake, number, 10, writer.render_entry("pr-2", "two", RELEASE_STEPS, side))
	_entry_comment(fake, number, 11, writer.render_entry("pr-3", "three", RELEASE_STEPS, "a" * 40))
	result = writer.tick(REPO, stable, str(repo), BOT)
	assert result["ticked"] == [] and result["skipped"] == {"not_ancestor": 1, "unknown_commit": 1}
	assert _posts(fake, number) == []


def test_operator_step_tick_ignores_untrusted_comments(fake: FakeGitHub, tmp_path: Path) -> None:
	repo, base, stable, _ = _git_repo(tmp_path)
	number = _tracker(fake)
	# A forged entry by another account is never ticked.
	_entry_comment(fake, number, 10, writer.render_entry("pr-9", "forged", RELEASE_STEPS, base), login="mallory")
	# The pipeline's entry, then a forged newer "done" comment for the same key.
	_entry_comment(fake, number, 11, writer.render_entry("pr-1", "real", RELEASE_STEPS, base))
	forged_done = writer.render_entry("pr-1", "real", RELEASE_STEPS, base) + f"\n<!-- ai:operator-step:done stable={stable} -->"
	_entry_comment(fake, number, 12, forged_done, login="mallory")
	result = writer.tick(REPO, stable, str(repo), BOT)
	assert result["ticked"] == ["pr-1"]
	assert all("key=pr-9" not in args[-1] for args in _posts(fake, number))


def test_operator_step_tick_uses_the_newest_comment_and_skips_entries_without_a_source(fake: FakeGitHub, tmp_path: Path) -> None:
	repo, base, stable, side = _git_repo(tmp_path)
	number = _tracker(fake)
	# pr-1: an older entry from a merged commit, superseded by a newer one from a commit not yet in stable.
	_entry_comment(fake, number, 10, writer.render_entry("pr-1", "old", RELEASE_STEPS, base))
	_entry_comment(fake, number, 20, writer.render_entry("pr-1", "new", RELEASE_STEPS, side))
	# unblock-7: written without a source commit, so it is never ticked automatically.
	_entry_comment(fake, number, 15, writer.render_entry("unblock-7", "unblock", STEPS))
	result = writer.tick(REPO, stable, str(repo), BOT)
	assert result["ticked"] == [] and result["skipped"] == {"not_ancestor": 1, "no_source_sha": 1}
	assert _posts(fake, number) == []


def test_operator_step_tick_without_a_tracker_writes_nothing_and_ignores_the_digest(fake: FakeGitHub, tmp_path: Path) -> None:
	_, _, stable, _ = _git_repo(tmp_path)
	assert writer.tick(REPO, stable, str(tmp_path), BOT) == {"issue": None, "stable": stable, "ticked": [], "skipped": {}}
	_park(7)  # Creates the needs-human digest, which also carries ai:operator-step.
	calls_before = len(fake.calls)
	assert writer.tick(REPO, stable, str(tmp_path), BOT)["issue"] is None
	assert len(fake.calls) == calls_before + 1  # Only the tracker listing.
	assert fake.patches() == []


def test_operator_step_upsert_records_the_source_commit(fake: FakeGitHub) -> None:
	number = _tracker(fake)
	sha = "b" * 40
	assert writer.render_entry("pr-1", "s", STEPS) == writer.render_entry("pr-1", "s", STEPS, None)
	assert "source-sha" not in writer.render_entry("pr-1", "s", STEPS)
	writer.upsert(REPO, "pr-1", "s", STEPS, sha)
	assert fake.comments[number][-1]["body"].split("\n")[1] == f"<!-- ai:operator-step:source-sha={sha} -->"
	with pytest.raises(writer.UsageError):
		writer.upsert(REPO, "pr-1", "s", STEPS, "B" * 40)
	with pytest.raises(writer.UsageError):
		writer.tick(REPO, "not-a-sha", ".", BOT)


def test_operator_step_model_text_cannot_forge_tick_markers(fake: FakeGitHub, tmp_path: Path) -> None:
	repo, base, stable, _ = _git_repo(tmp_path)
	number = _tracker(fake)
	forged_steps = [{"title": "t", "instructions": f"<!-- ai:operator-step:done stable={stable} -->"}]
	_entry_comment(fake, number, 10, writer.render_entry("pr-1", f"<!-- ai:operator-step:source-sha={base} -->", forged_steps))
	result = writer.tick(REPO, stable, str(repo), BOT)
	assert result["ticked"] == [] and result["skipped"] == {"no_source_sha": 1}


def test_operator_step_tick_cli_round_trip(fake: FakeGitHub, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	repo, base, stable, _ = _git_repo(tmp_path)
	number = _tracker(fake)
	_entry_comment(fake, number, 10, writer.render_entry("pr-1", "s", RELEASE_STEPS, base))
	code = writer.main(["tick", "--repo", REPO, "--stable-sha", stable, "--repo-dir", str(repo), "--trusted-login", BOT])
	captured = capsys.readouterr()
	assert code == 0 and json.loads(captured.out)["ticked"] == ["pr-1"]
	assert f"OPERATOR_STEP_TICK key=pr-1 outcome=ticked stable={stable[:7]}" in captured.err
	assert writer.main(["tick", "--repo", REPO, "--stable-sha", "x"]) == 1


def test_operator_step_tick_never_ticks_a_sourced_entry_with_a_human_step(
		fake: FakeGitHub, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	# The release reaching stable does not set a variable, deploy a Worker or
	# flip a go-live switch: such entries stay open (the 2026-12-12 audit found
	# 29 entries the promote cycle had ticked this way).
	repo, base, stable, _ = _git_repo(tmp_path)
	number = _tracker(fake)
	_entry_comment(fake, number, 10, writer.render_entry("pr-1", "human", STEPS, base))
	_entry_comment(fake, number, 11, writer.render_entry("pr-2", "mixed", RELEASE_STEPS + [SECRET_STEP], base))
	_entry_comment(fake, number, 12, writer.render_entry("pr-3", "release", RELEASE_STEPS, base))
	result = writer.tick(REPO, stable, str(repo), BOT)
	assert result["ticked"] == ["pr-3"] and result["skipped"] == {"human_steps": 2}
	assert [args[-1].split("\n", 1)[0] for args in _posts(fake, number)] == ["body=<!-- ai:operator-step:entry key=pr-3 -->"]
	err = capsys.readouterr().err
	assert f"OPERATOR_STEP_TICK key=pr-1 outcome=human_steps stable={stable[:7]}" in err
	assert f"OPERATOR_STEP_TICK key=pr-2 outcome=human_steps stable={stable[:7]}" in err
	# An entry whose steps a person already ticked by hand still gets its done marker.
	_entry_comment(fake, number, 13, writer.render_entry("pr-1", "human", STEPS, base).replace("- [ ]", "- [x]"))
	again = writer.tick(REPO, stable, str(repo), BOT)
	assert again["ticked"] == ["pr-1"] and again["skipped"] == {"human_steps": 1, "already_done": 1}


def test_operator_step_tick_keeps_a_sourced_variable_step_with_a_dormant_line_open(
		fake: FakeGitHub, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	# The shape of the activation entries the promote cycle ticked on tracker
	# #10041 (2026-12-07): a variable a person sets after the release, with a
	# dormant line naming that variable. The release reaching stable is not it.
	repo, base, stable, _ = _git_repo(tmp_path)
	number = _tracker(fake)
	person_step = {"title": "Set SANDBOX_SOLC_VERSIONS on the Solidity consumer",
		"instructions": "After this change reaches @stable, set the repository variable SANDBOX_SOLC_VERSIONS=0.8.34.",
		"dormant_until": "vars.SANDBOX_SOLC_VERSIONS (default empty)"}
	_entry_comment(fake, number, 10, writer.render_entry("project-9169", "Activation of project #9169", [person_step], base))
	result = writer.tick(REPO, stable, str(repo), BOT)
	assert result["ticked"] == [] and result["skipped"] == {"human_steps": 1} and _posts(fake, number) == []
	assert f"OPERATOR_STEP_TICK key=project-9169 outcome=human_steps stable={stable[:7]}" in capsys.readouterr().err


def test_operator_step_tick_keeps_an_entry_with_an_unparsed_unticked_row_open(
		fake: FakeGitHub, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	# _render_ticked flips every `- [ ]` row, but the release-only rule sees only
	# rows the step parser reads: a row it cannot read (a title broken over two
	# lines) is a human step, so the entry is neither ticked nor observed.
	repo, base, stable, _ = _git_repo(tmp_path)
	number = _tracker(fake)
	unparsed = "\n- [ ] **Set the\nDEPLOY_TOKEN secret**"
	_entry_comment(fake, number, 10, writer.render_entry("pr-1", "mixed", RELEASE_STEPS, base) + unparsed)
	_entry_comment(fake, number, 11, writer.render_entry("pr-2", "only", [], base) + unparsed)
	result = writer.tick(REPO, stable, str(repo), BOT)
	assert result["ticked"] == [] and result["skipped"] == {"human_steps": 2} and _posts(fake, number) == []
	assert f"OPERATOR_STEP_TICK key=pr-1 outcome=human_steps stable={stable[:7]}" in capsys.readouterr().err


def test_operator_step_daily_tick_never_observes_an_entry_with_an_unparsed_unticked_row(
		daily: FakeGitHub, tmp_path: Path) -> None:
	# The daily tick observes only parsed steps, but _render_ticked flips every
	# `- [ ]` row: an entry with an unparsed row stays open, sourced or not.
	fake = daily
	repo, base, stable, _ = _git_repo(tmp_path)
	number = _tracker(fake)
	unparsed = "\n- [ ] **Set the\nDEPLOY_TOKEN secret**"
	_entry_comment(fake, number, 10, writer.render_entry("pr-1", "sourced", [AUTO_MERGE_STEP], base) + unparsed)
	_entry_comment(fake, number, 11, writer.render_entry("unblock-1", "unsourced", [AUTO_MERGE_STEP]) + unparsed)
	_entry_comment(fake, number, 12, writer.render_entry("unblock-2", "observable", [AUTO_MERGE_STEP]))
	fake.repo_settings = {"allow_auto_merge": True}
	result = writer.tick(REPO, stable, str(repo), BOT, observable=True)
	assert result["ticked"] == ["unblock-2"] and result["skipped"] == {"human_steps": 1, "no_source_sha": 1}
	assert [args[-1].split("\n", 1)[0] for args in _posts(fake, number)] == ["body=<!-- ai:operator-step:entry key=unblock-2 -->"]
	assert result["closed"] is False and fake.closed == []


def test_operator_step_resolve_never_ticks_an_entry_with_an_unparsed_unticked_row(fake: FakeGitHub) -> None:
	# resolve shares tick's release-only rule: _render_resolved flips every
	# `- [ ]` row, so an unparsed (human) row keeps the entry open.
	number = _tracker(fake)
	mixed = writer.render_entry("pr-1", "mixed", RELEASE_STEPS, RELEASE_SHA) + "\n- [ ] **Set the\nDEPLOY_TOKEN secret**"
	assert not writer._is_release_entry(mixed)
	_entry_comment(fake, number, 10, mixed)
	_release_entry(fake, number, 11, "pr-2")
	fake.compare_status[RELEASE_SHA] = "ahead"
	result = writer.resolve(REPO, BOT)
	assert result["ticked"] == ["pr-2"] and result["skipped"] == {"not_release": 1}
	assert result["unticked"] == 2 and result["closed"] is False and fake.closed == []


# --- at most one persisted alert attempt per parking (stuck-states P6b) -------

STAMP = "2026-10-08T00:00:00Z"


def _claim_body(item: int = 7, parking: str = STAMP, state: str = "attempted", message: str | None = None) -> str:
	return writer.render_alert_claim(item, parking, state, message)


def _claim_posts(fake: FakeGitHub, item: int = 7) -> list[list[str]]:
	return [args for args in fake.calls if args[:2] == ["api", f"repos/{REPO}/issues/{item}/comments"] and "-f" in args]


def test_needs_human_park_reports_the_parking_identity(fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch) -> None:
	assert _park(7)["parking"] == NOW
	# An update keeps the entry's original stamp.
	assert _park(7, now="2026-10-09T00:00:00Z", item_labeled=True)["parking"] == NOW
	entries = {
		n: {"kind": "issue", "parked": NOW, "line": writer.render_digest_entry(n, "issue", "blocked", "item_cap", "", NOW)}
		for n in range(1, writer.NEEDS_HUMAN_MAX_ENTRIES + 1)
	}
	fake.issues[:] = [{"number": 5, "body": writer.render_digest(entries, []), "user": {"login": BOT}}]
	assert _park(1001)["parking"] == "overflow"
	monkeypatch.setenv("NEEDS_HUMAN_DIGEST_ENABLED", "false")
	assert _park(7)["parking"] is None


def test_needs_human_alert_claim_posts_one_claim_and_wins(fake: FakeGitHub) -> None:
	result = writer.needs_human_alert_claim(REPO, 7, STAMP, BOT, now=NOW)
	assert result["claimed"] is True and result["comment_id"] == 5000 and result["alert_attempted_at"] == NOW
	posts = _claim_posts(fake)
	assert len(posts) == 1
	last = posts[0][-1].split("\n")[-1]
	assert last == f"<!-- ai:unblock-park-alert:v1 item=7 parked={STAMP} state=attempted -->"
	assert writer.NEEDS_HUMAN_ALERT_MARKER_RE.match(last)
	# Two paginated reads (before and after the claim), one POST.
	assert len([args for args in fake.calls if "--slurp" in args]) == 2


@pytest.mark.parametrize("prior", [
	_claim_body(),
	_claim_body(state="confirmed", message="4242"),
	_claim_body(parking="overflow"),
])
def test_needs_human_alert_claim_skips_an_attempted_parking(fake: FakeGitHub, prior: str) -> None:
	fake.comments[7] = [{"id": 10, "body": prior, "user": {"login": BOT}}]
	result = writer.needs_human_alert_claim(REPO, 7, STAMP, BOT)
	assert result["claimed"] is False and result["reason"] == "already_attempted" and result["comment_id"] == 10
	assert _claim_posts(fake) == []


@pytest.mark.parametrize("prior", [
	_claim_body(parking="2026-01-01T00:00:00Z"),  # An earlier parking of the same item.
	_claim_body(item=8),  # Another item.
	"quoted\n" + _claim_body() + "\nand more",  # Not the last line.
])
def test_needs_human_alert_claim_ignores_claims_for_other_parkings(fake: FakeGitHub, prior: str) -> None:
	fake.comments[7] = [{"id": 10, "body": prior, "user": {"login": BOT}}]
	assert writer.needs_human_alert_claim(REPO, 7, STAMP, BOT)["claimed"] is True


def test_needs_human_alert_claim_ignores_a_forged_claim(fake: FakeGitHub) -> None:
	fake.comments[7] = [{"id": 10, "body": _claim_body(state="confirmed", message="1"), "user": {"login": "mallory"}}]
	result = writer.needs_human_alert_claim(REPO, 7, STAMP, BOT)
	assert result["claimed"] is True and len(_claim_posts(fake)) == 1


def test_needs_human_alert_claim_loses_to_a_concurrent_lower_id_claim(
		fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch) -> None:
	original = fake.__call__

	def racing(args: list[str], *, allow_existing_label: bool = False) -> str:
		out = original(args, allow_existing_label=allow_existing_label)
		if "-f" in args and args[1] == f"repos/{REPO}/issues/7/comments":
			# Another run's claim landed first (lower id).
			fake.comments[7].insert(0, {"id": 10, "body": _claim_body(), "user": {"login": BOT}})
		return out

	monkeypatch.setattr(writer, "_gh", racing)
	result = writer.needs_human_alert_claim(REPO, 7, STAMP, BOT)
	assert result["claimed"] is False and result["reason"] == "lost_race"


def test_needs_human_alert_claim_unverified_when_its_claim_is_not_listed(
		fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch) -> None:
	original = fake.__call__

	def lagging(args: list[str], *, allow_existing_label: bool = False) -> str:
		out = original(args, allow_existing_label=allow_existing_label)
		if "-f" in args and args[1] == f"repos/{REPO}/issues/7/comments":
			fake.comments[7] = []  # The listing lags behind the POST.
		return out

	monkeypatch.setattr(writer, "_gh", lagging)
	result = writer.needs_human_alert_claim(REPO, 7, STAMP, BOT)
	assert result["claimed"] is False and result["reason"] == "claim_unverified"


@pytest.mark.parametrize("fail", ["post", "reread", "no_id"])
def test_needs_human_alert_claim_failures_exit_2(fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch,
		capsys: pytest.CaptureFixture[str], fail: str) -> None:
	original = fake.__call__
	reads = {"count": 0}

	def failing(args: list[str], *, allow_existing_label: bool = False) -> str:
		if "--slurp" in args:
			reads["count"] += 1
			if fail == "reread" and reads["count"] == 2:
				raise writer.ApiError("re-read failed")
		if "-f" in args and args[1] == f"repos/{REPO}/issues/7/comments":
			if fail == "post":
				raise writer.ApiError("post failed")
			if fail == "no_id":
				return "{}"
		return original(args, allow_existing_label=allow_existing_label)

	monkeypatch.setattr(writer, "_gh", failing)
	code = writer.main(["needs-human", "alert-claim", "--repo", REPO, "--item", "7", "--parking", STAMP, "--trusted-login", BOT])
	captured = capsys.readouterr()
	assert code == 2 and "error" in json.loads(captured.out)
	assert "NEEDS_HUMAN_ALERT item=7 parking=" in captured.err and "outcome=failed" in captured.err


def test_needs_human_alert_claim_kill_switch_and_bad_arguments(fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch) -> None:
	assert writer.main(["needs-human", "alert-claim", "--repo", REPO, "--item", "7", "--parking", "yesterday"]) == 1
	assert writer.main(["needs-human", "alert-confirm", "--repo", REPO, "--item", "7", "--parking", STAMP,
		"--comment-id", "5000", "--message-id", "12a"]) == 1
	assert writer.main(["needs-human", "alert-confirm", "--repo", REPO, "--item", "7", "--parking", STAMP,
		"--comment-id", "0", "--message-id", "12"]) == 1
	assert fake.calls == []
	monkeypatch.setenv("NEEDS_HUMAN_DIGEST_ENABLED", "false")
	assert writer.needs_human_alert_claim(REPO, 7, STAMP, BOT)["reason"] == "disabled"
	assert writer.needs_human_alert_confirm(REPO, 7, STAMP, "5000", "12")["reason"] == "disabled"
	assert fake.calls == []


def test_needs_human_alert_confirm_patches_the_claim_in_place(fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch,
		capsys: pytest.CaptureFixture[str]) -> None:
	result = writer.needs_human_alert_confirm(REPO, 7, STAMP, "5000", "4242")
	assert result["confirmed"] is True
	patch = fake.patches()
	assert len(patch) == 1 and patch[0][3] == f"repos/{REPO}/issues/comments/5000"
	assert patch[0][-1].endswith(f"<!-- ai:unblock-park-alert:v1 item=7 parked={STAMP} state=confirmed message=4242 -->")
	# A confirmed claim still counts as the parking's one attempt.
	fake.comments[7] = [{"id": 5000, "body": patch[0][-1][len("body="):], "user": {"login": BOT}}]
	assert writer.needs_human_alert_claim(REPO, 7, STAMP, BOT)["reason"] == "already_attempted"

	def failing(args: list[str], *, allow_existing_label: bool = False) -> str:
		raise writer.ApiError("patch failed")

	monkeypatch.setattr(writer, "_gh", failing)
	capsys.readouterr()
	assert writer.main(["needs-human", "alert-confirm", "--repo", REPO, "--item", "7", "--parking", STAMP,
		"--comment-id", "5000", "--message-id", "4242"]) == 2
	assert "outcome=failed reason=confirm_write_failed" in capsys.readouterr().err


def test_needs_human_cli_dispatch_keeps_prune_reachable(fake: FakeGitHub, capsys: pytest.CaptureFixture[str]) -> None:
	assert writer.main(["needs-human", "prune", "--repo", REPO, "--trusted-login", BOT]) == 0
	assert json.loads(capsys.readouterr().out)["reason"] == "no_digest"


# --- resolving released entries (stuck-states P10, Refs #8291) ----------------

RELEASE_SHA = "c" * 40
RELEASE_STEPS = [{"title": "Ship the change to consumers", "instructions": "The promote cycle tags stable.",
	"dormant_until": f"@stable contains {RELEASE_SHA}"}]
SECRET_STEP = {"title": "Add the DEPLOY_TOKEN secret", "instructions": "gh secret set DEPLOY_TOKEN", "dormant_until": "DEPLOY_TOKEN"}


def _release_entry(fake: FakeGitHub, number: int, comment_id: int, key: str, sha: str | None = RELEASE_SHA,
		steps: list[dict] | None = None, login: str = BOT) -> str:
	body = writer.render_entry(key, f"Activation of {key}", steps or RELEASE_STEPS, sha)
	_entry_comment(fake, number, comment_id, body, login=login)
	return body


def _compares(fake: FakeGitHub) -> list[list[str]]:
	return [args for args in fake.calls if args[0] == "api" and len(args) > 1 and "/compare/" in args[1]]


def _issue_patches(fake: FakeGitHub, number: int) -> list[list[str]]:
	return [args for args in fake.patches() if args[3] == f"repos/{REPO}/issues/{number}"]


@pytest.mark.parametrize(("status", "outcome"), [
	("ahead", "ticked"), ("identical", "ticked"), ("behind", "not_contained"), ("diverged", "not_contained"),
])
def test_operator_step_resolve_ticks_only_contained_release_entries(fake: FakeGitHub, status: str, outcome: str) -> None:
	number = _tracker(fake)
	original = _release_entry(fake, number, 10, "pr-1")
	fake.compare_status[RELEASE_SHA] = status
	result = writer.resolve(REPO, BOT)
	assert result["compares"] == 1
	assert _compares(fake)[0][1] == f"repos/{REPO}/compare/{RELEASE_SHA}...stable"
	assert fake.comments[number][0]["body"] == original  # Never edited.
	assert not any("/comments/" in args[3] for args in fake.patches())
	if outcome == "ticked":
		assert result["ticked"] == ["pr-1"] and result["skipped"] == {} and result["unticked"] == 0
		resolved = next(comment for comment in fake.comments[number] if "ai:operator-step:resolved" in comment["body"])
		lines = resolved["body"].split("\n")
		assert lines[0] == "<!-- ai:operator-step:entry key=pr-1 -->"
		assert lines[1] == f"<!-- ai:operator-step:source-sha={RELEASE_SHA} -->"
		assert "- [x] **Ship the change to consumers**" in lines and not any(line.startswith("- [ ]") for line in lines)
		assert f"<!-- ai:operator-step:resolved release=stable status={status} -->" in lines
		assert any(writer.RESOLVED_RE.match(line) for line in lines)
	else:
		assert result["ticked"] == [] and result["skipped"] == {"not_contained": 1}
		assert _posts(fake, number) == [] and fake.patches() == [] and result["closed"] is False


def test_operator_step_resolve_compare_failure_halts_later_compares(fake: FakeGitHub) -> None:
	number = _tracker(fake)
	_release_entry(fake, number, 10, "pr-1", "d" * 40)  # No status: the compare fails.
	_release_entry(fake, number, 11, "pr-2", "e" * 40)
	fake.compare_status["e" * 40] = "ahead"
	result = writer.resolve(REPO, BOT)
	assert result["skipped"] == {"compare_failed": 1, "deferred": 1} and result["ticked"] == []
	assert len(_compares(fake)) == 1 and result["closed"] is False and fake.closed == []


def test_operator_step_resolve_caps_and_caches_compares(fake: FakeGitHub) -> None:
	number = _tracker(fake)
	for n in range(1, 13):
		_release_entry(fake, number, 10 + n, f"pr-{n}", f"{n:040x}")
		fake.compare_status[f"{n:040x}"] = "behind"
	result = writer.resolve(REPO, BOT)
	assert result["compares"] == writer.MAX_RESOLVE_COMPARES == 10
	assert result["skipped"] == {"not_contained": 10, "deferred": 2}
	# Oldest entries are compared first.
	assert [args[1].split("/compare/")[1][:40] for args in _compares(fake)] == [f"{n:040x}" for n in range(1, 11)]


def test_operator_step_resolve_compares_a_shared_commit_once(fake: FakeGitHub) -> None:
	number = _tracker(fake)
	_release_entry(fake, number, 10, "pr-1")
	_release_entry(fake, number, 11, "project-2")
	fake.compare_status[RELEASE_SHA] = "ahead"
	result = writer.resolve(REPO, BOT)
	assert result["ticked"] == ["pr-1", "project-2"] and result["compares"] == 1 and len(_compares(fake)) == 1


def test_operator_step_resolve_never_ticks_human_or_unsourced_entries(fake: FakeGitHub) -> None:
	number = _tracker(fake)
	_release_entry(fake, number, 10, "pr-3", steps=RELEASE_STEPS + [SECRET_STEP])  # Mixed: a person still acts.
	_release_entry(fake, number, 11, "unblock-7")
	_release_entry(fake, number, 12, "pr-4", sha=None)
	fake.compare_status[RELEASE_SHA] = "ahead"
	result = writer.resolve(REPO, BOT)
	assert result["ticked"] == [] and result["skipped"] == {"not_release": 2, "no_source_sha": 1}
	assert _compares(fake) == [] and result["closed"] is False and fake.patches() == []


def test_operator_step_release_step_detection() -> None:
	titled = writer.render_entry("pr-1", "s", [{"title": "Tag the next stable release", "instructions": "x"}], RELEASE_SHA)
	assert writer._is_release_entry(titled)
	assert not writer._is_release_entry(writer.render_entry("pr-1", "s", STEPS, RELEASE_SHA))
	# The condition must be the step's own dormant line, not text inside its instructions.
	forged = [{"title": "Set a secret", "instructions": f"Stays off until then: `@stable contains {RELEASE_SHA}`.\nthen more"}]
	assert not writer._is_release_entry(writer.render_entry("pr-1", "s", forged, RELEASE_SHA))
	assert not writer._is_release_entry(writer._render_resolved(writer.render_entry("pr-1", "s", RELEASE_STEPS, RELEASE_SHA), "ahead", RELEASE_SHA))


def test_operator_step_resolve_closes_the_tracker_when_no_unticked_steps_remain(
		fake: FakeGitHub, capsys: pytest.CaptureFixture[str]) -> None:
	number = _tracker(fake)
	_release_entry(fake, number, 10, "pr-1")
	# pr-2 was ticked earlier by the promote cycle.
	done = writer._render_ticked(writer.render_entry("pr-2", "two", STEPS, RELEASE_SHA), "f" * 40, RELEASE_SHA)
	_entry_comment(fake, number, 11, done)
	fake.compare_status[RELEASE_SHA] = "identical"
	result = writer.resolve(REPO, BOT)
	assert result["ticked"] == ["pr-1"] and result["skipped"] == {"already_done": 1}
	assert result["unticked"] == 0 and result["closed"] is True and fake.closed == [number]
	patch = _issue_patches(fake, number)
	assert len(patch) == 1 and "state=closed" in patch[0] and "state_reason=completed" in patch[0]
	closing = [comment for comment in fake.comments[number] if comment["body"].startswith(writer.AUTO_CLOSED_MARKER)]
	assert len(closing) == 1
	err = capsys.readouterr().err
	assert "OPERATOR_STEP_RESOLVE key=pr-1 outcome=ticked status=identical" in err
	assert f"OPERATOR_STEP_RESOLVE op=close issue={number} outcome=closed reason=closed" in err


def test_operator_step_resolve_keeps_a_tracker_with_a_human_step_open(fake: FakeGitHub, capsys: pytest.CaptureFixture[str]) -> None:
	number = _tracker(fake)
	_release_entry(fake, number, 10, "pr-1")
	_release_entry(fake, number, 11, "pr-2", steps=[SECRET_STEP])
	fake.compare_status[RELEASE_SHA] = "ahead"
	result = writer.resolve(REPO, BOT)
	assert result["ticked"] == ["pr-1"] and result["unticked"] == 1 and result["closed"] is False
	assert _issue_patches(fake, number) == []
	assert f"op=close issue={number} outcome=open reason=unticked" in capsys.readouterr().err


def test_operator_step_resolve_never_closes_an_empty_tracker(fake: FakeGitHub, capsys: pytest.CaptureFixture[str]) -> None:
	number = _tracker(fake)
	result = writer.resolve(REPO, BOT)
	assert result["closed"] is False and fake.patches() == [] and _posts(fake, number) == []
	assert "reason=no_entries" in capsys.readouterr().err


def test_operator_step_resolve_never_closes_a_reopened_tracker(fake: FakeGitHub, capsys: pytest.CaptureFixture[str]) -> None:
	number = _tracker(fake)
	fake.issues[0]["state_reason"] = "reopened"
	_entry_comment(fake, number, 10, writer._render_resolved(writer.render_entry("pr-1", "s", RELEASE_STEPS, RELEASE_SHA), "ahead", RELEASE_SHA))
	result = writer.resolve(REPO, BOT)
	assert result["skipped"] == {"already_done": 1} and result["closed"] is False and fake.patches() == []
	assert "reason=reopened" in capsys.readouterr().err


def test_operator_step_resolve_skips_the_close_when_a_new_entry_lands(
		fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	number = _tracker(fake)
	_release_entry(fake, number, 10, "pr-1")
	fake.compare_status[RELEASE_SHA] = "ahead"
	original = fake.__call__
	reads = {"count": 0}

	def racing(args: list[str], *, allow_existing_label: bool = False) -> str:
		out = original(args, allow_existing_label=allow_existing_label)
		if "--slurp" in args:
			reads["count"] += 1
			if reads["count"] == 1:
				# An activation run writes a new entry after resolve read the comments.
				_entry_comment(fake, number, 4000, writer.render_entry("pr-9", "nine", [SECRET_STEP], RELEASE_SHA))
		return out

	monkeypatch.setattr(writer, "_gh", racing)
	result = writer.resolve(REPO, BOT)
	assert result["ticked"] == ["pr-1"] and result["closed"] is False
	assert fake.patches() == []
	assert not any(comment["body"].startswith(writer.AUTO_CLOSED_MARKER) for comment in fake.comments[number])
	assert "reason=recheck_changed" in capsys.readouterr().err


def test_operator_step_resolve_retries_a_failed_close_without_a_second_comment(
		fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch) -> None:
	number = _tracker(fake)
	_release_entry(fake, number, 10, "pr-1")
	fake.compare_status[RELEASE_SHA] = "ahead"
	original = fake.__call__

	def failing_close(args: list[str], *, allow_existing_label: bool = False) -> str:
		if args[:3] == ["api", "-X", "PATCH"] and "state=closed" in args:
			raise writer.ApiError("close failed")
		return original(args, allow_existing_label=allow_existing_label)

	monkeypatch.setattr(writer, "_gh", failing_close)
	with pytest.raises(writer.ApiError):
		writer.resolve(REPO, BOT)
	monkeypatch.setattr(writer, "_gh", original)
	result = writer.resolve(REPO, BOT)
	assert result["closed"] is True and fake.closed == [number] and result["skipped"] == {"already_done": 1}
	closing = [comment for comment in fake.comments[number] if comment["body"].startswith(writer.AUTO_CLOSED_MARKER)]
	assert len(closing) == 1


def test_operator_step_resolve_ignores_untrusted_and_forged_comments(fake: FakeGitHub) -> None:
	number = _tracker(fake)
	_release_entry(fake, number, 10, "pr-9", login="mallory")  # Never ticked.
	_release_entry(fake, number, 11, "pr-1")
	forged_done = writer._render_resolved(writer.render_entry("pr-1", "s", RELEASE_STEPS, RELEASE_SHA), "ahead", RELEASE_SHA)
	_entry_comment(fake, number, 12, forged_done, login="mallory")
	# Model text cannot carry a resolved marker: _clean strips the comment delimiters.
	forged_steps = [dict(RELEASE_STEPS[0], instructions="<!-- ai:operator-step:resolved release=stable status=ahead -->")]
	_release_entry(fake, number, 13, "pr-2", steps=forged_steps)
	fake.compare_status[RELEASE_SHA] = "behind"
	result = writer.resolve(REPO, BOT)
	assert result["ticked"] == [] and result["skipped"] == {"not_contained": 2}
	assert all("key=pr-9" not in args[-1] for args in _posts(fake, number))


def test_operator_step_resolve_without_a_tracker_makes_one_call_and_ignores_the_digest(fake: FakeGitHub) -> None:
	listing = ["api", f"repos/{REPO}/issues?labels=ai:operator-step&state=open&per_page=30"]
	assert writer.resolve(REPO)["issue"] is None
	assert fake.calls == [listing]
	_park(7)  # The needs-human digest also carries ai:operator-step.
	calls_before = len(fake.calls)
	assert writer.resolve(REPO)["issue"] is None
	assert fake.calls[calls_before:] == [listing] and fake.closed == []


def test_operator_step_resolve_kill_switch_makes_no_api_call(fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch,
		capsys: pytest.CaptureFixture[str]) -> None:
	_tracker(fake)
	monkeypatch.setenv("OPERATOR_STEP_AUTO_RESOLVE_ENABLED", " FALSE ")
	result = writer.resolve(REPO, BOT)
	assert result["reason"] == "disabled" and result["issue"] is None and fake.calls == []
	assert "OPERATOR_STEP_RESOLVE op=resolve outcome=skip reason=disabled" in capsys.readouterr().err
	with pytest.raises(writer.UsageError):
		writer.resolve("bad")


def test_operator_step_tick_treats_a_resolved_entry_as_done(fake: FakeGitHub, tmp_path: Path) -> None:
	repo, base, stable, _ = _git_repo(tmp_path)
	number = _tracker(fake)
	entry = writer.render_entry("pr-1", "s", RELEASE_STEPS, base)
	_entry_comment(fake, number, 10, entry)
	_entry_comment(fake, number, 11, writer._render_resolved(entry, "ahead", base))
	result = writer.tick(REPO, stable, str(repo), BOT)
	assert result["ticked"] == [] and result["skipped"] == {"already_done": 1}
	assert _posts(fake, number) == []


def test_operator_step_resolve_cli_round_trip(fake: FakeGitHub, capsys: pytest.CaptureFixture[str]) -> None:
	number = _tracker(fake)
	_release_entry(fake, number, 10, "pr-1")
	fake.compare_status[RELEASE_SHA] = "ahead"
	assert writer.main(["resolve", "--repo", REPO, "--trusted-login", BOT]) == 0
	out = json.loads(capsys.readouterr().out)
	assert out["issue"] == number and out["ticked"] == ["pr-1"] and out["closed"] is True
	assert writer.main(["resolve", "--repo", "bad"]) == 1


def test_operator_step_release_condition_matches_activation_verify() -> None:
	script = (ROOT / "scripts" / "activation_verify.sh").read_text(encoding="utf-8")
	match = re.search(r'RELEASE_CONDITION_RE = re\.compile\(r"(.+?)", re\.I\)', script)
	assert match and match.group(1) == writer.RELEASE_CONDITION_RE.pattern
	assert writer.RELEASE_CONDITION_RE.flags & re.I


def test_operator_step_title_rules_match_activation_verify() -> None:
	# activation_verify.sh reroutes condition-less release-titled operator gaps
	# with the same rules _is_release_entry uses (issue #9393).
	script = (ROOT / "scripts" / "activation_verify.sh").read_text(encoding="utf-8")
	for name in ("RELEASE_STEP_TITLE_RE", "HUMAN_OBJECT_TITLE_RE"):
		match = re.search(rf'^{name} = re\.compile\(r"(.+?)", re\.I\)$', script, re.M)
		assert match, name
		assert match.group(1) == getattr(writer, name).pattern, name
		assert getattr(writer, name).flags & re.I, name
	# The camelCase split that feeds HUMAN_OBJECT_TITLE_RE must match too.
	camel_re = r'HUMAN_OBJECT_TITLE_RE\.search\((re\.sub\(r"[^"]+", "_", title\))\)'
	writer_source = (ROOT / "scripts" / "operator_step_issue.py").read_text(encoding="utf-8")
	script_split, writer_split = re.findall(camel_re, script), re.findall(camel_re, writer_source)
	assert len(script_split) == 1 and len(writer_split) == 1
	assert script_split == writer_split


def test_poller_wires_operator_step_resolve_step() -> None:
	# Plain-text parse of the poll job's steps: PyYAML is not installed in
	# every test container, and this test must not skip without it.
	text = (ROOT / ".github" / "workflows" / "orchestrate_poll.yml").read_text(encoding="utf-8")
	poll_job = re.search(r"\n  poll:\n(.*?)(?=\n  [A-Za-z0-9_-]+:\n|\Z)", text, re.S)
	assert poll_job
	blocks = poll_job.group(1).split("\n      - ")[1:]
	names = [block.split("\n", 1)[0][len("name: "):].strip() if block.startswith("name: ") else None for block in blocks]
	block = blocks[names.index("Resolve released operator steps")]
	assert names.index("Resume dependency waits") + 1 == names.index("Resolve released operator steps") < names.index("Find active tracking issues")
	keys = re.findall(r"^        ([A-Za-z-]+):", block, re.M)
	assert "if" not in keys and re.search(r"^        continue-on-error: true$", block, re.M)
	# A hung gh call must not hold the poll job until the 360-minute job limit (issue #9393).
	assert re.search(r"^        timeout-minutes: 5$", block, re.M)
	env_block = re.search(r"^        env:\n((?:          .*\n)+)", block, re.M)
	assert env_block
	env = dict(line.strip().split(": ", 1) for line in env_block.group(1).splitlines())
	assert env == {
		"GH_TOKEN": "${{ secrets.GH_PAT }}",
		"GITHUB_REPOSITORY": "${{ github.repository }}",
		"OPERATOR_STEP_AUTO_RESOLVE_ENABLED": "${{ vars.OPERATOR_STEP_AUTO_RESOLVE_ENABLED || 'true' }}",
		# Signed entry comments (PR #9643) must be verifiable in this step.
		"AI_COMMENT_SIGNING_SECRET": "${{ secrets.AI_COMMENT_SIGNING_SECRET }}",
		"AI_COMMENT_JOB_TOKEN": "${{ github.token }}",
	}
	run_block = re.search(r"^        run: \|\n((?:          .*\n|\n)+)", block + "\n", re.M)
	assert run_block
	run = "\n".join(line[10:] for line in run_block.group(1).splitlines())
	assert 'helper=".codex-workflow-src/scripts/operator_step_issue.py"' in run
	assert '[ -L "${helper}" ]' in run and "grep -q 'OPERATOR_STEP_RESOLVE' \"${helper}\"" in run
	assert "::notice::OPERATOR_STEP_RESOLVE op=resolve outcome=skip reason=helper_missing" in run
	assert run.index("exit 0") < run.index("python3 -I -B")
	assert 'PYTHONDONTWRITEBYTECODE=1 python3 -I -B "${helper}" resolve --repo "${GITHUB_REPOSITORY}"' in run
	assert "outcome=error reason=helper_exit" in run


# --- review follow-ups: human steps with release-verb titles, close race ------


def test_operator_step_resolve_never_ticks_a_human_step_with_a_release_title(fake: FakeGitHub) -> None:
	number = _tracker(fake)
	human = {"title": "Sync the DEPLOY_TOKEN secret to the stable environment", "instructions": "gh secret set DEPLOY_TOKEN",
		"dormant_until": "DEPLOY_TOKEN"}
	assert not writer._is_release_entry(writer.render_entry("pr-5", "s", [human], RELEASE_SHA))
	_release_entry(fake, number, 10, "pr-5", steps=[human])
	fake.compare_status[RELEASE_SHA] = "ahead"
	result = writer.resolve(REPO, BOT)
	assert result["ticked"] == [] and result["skipped"] == {"not_release": 1}
	assert _compares(fake) == [] and result["closed"] is False and fake.closed == []


def test_operator_step_resolve_reopens_when_an_entry_lands_during_the_close(
		fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	number = _tracker(fake)
	_release_entry(fake, number, 10, "pr-1")
	fake.compare_status[RELEASE_SHA] = "ahead"
	original = fake.__call__

	def racing(args: list[str], *, allow_existing_label: bool = False) -> str:
		out = original(args, allow_existing_label=allow_existing_label)
		if args[:3] == ["api", "-X", "PATCH"] and "state=closed" in args:
			# An activation run posts a new entry right after the close PATCH.
			_entry_comment(fake, number, 4000, writer.render_entry("pr-9", "nine", [SECRET_STEP], RELEASE_SHA))
		return out

	monkeypatch.setattr(writer, "_gh", racing)
	result = writer.resolve(REPO, BOT)
	assert result["ticked"] == ["pr-1"] and result["closed"] is False
	assert fake.closed == [number] and fake.reopened == [number]
	assert [issue["number"] for issue in fake.issues] == [number]
	assert f"op=close issue={number} outcome=open reason=reopened_after_close" in capsys.readouterr().err
	# A tracker the pipeline reopened is never closed again automatically.
	assert writer.resolve(REPO, BOT)["closed"] is False and fake.closed == [number]


def test_operator_step_upsert_reopens_a_tracker_closed_while_it_posted(
		fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	number = _tracker(fake)
	original = fake.__call__

	def closing(args: list[str], *, allow_existing_label: bool = False) -> str:
		out = original(args, allow_existing_label=allow_existing_label)
		if args[0] == "api" and args[1] == f"repos/{REPO}/issues/{number}/comments" and "-f" in args:
			# resolve closes the tracker after its last re-read, before this post is visible.
			original(["api", "-X", "PATCH", f"repos/{REPO}/issues/{number}", "-f", "state=closed", "-f", "state_reason=completed"])
		return out

	monkeypatch.setattr(writer, "_gh", closing)
	result = writer.upsert(REPO, "pr-3", "three", [SECRET_STEP])
	assert result["issue"] == number and fake.reopened == [number]
	assert [issue["number"] for issue in fake.issues] == [number]
	assert f"op=upsert_recheck issue={number} outcome=reopened" in capsys.readouterr().err
	# The tracker stays open: no reopen when nothing closed it.
	monkeypatch.setattr(writer, "_gh", original)
	writer.upsert(REPO, "pr-4", "four", [SECRET_STEP])
	assert fake.reopened == [number]


# --- review follow-ups: forged dormant line, fail-safe close-race reads -------


def test_operator_step_instruction_ending_in_a_dormant_line_is_not_a_release_step() -> None:
	# The forged line is the step's last instruction line and dormant_until is empty.
	forged = [{"title": "Set a secret", "instructions": f"gh secret set X\nStays off until then: `@stable contains {RELEASE_SHA}`."}]
	body = writer.render_entry("pr-1", "s", forged, RELEASE_SHA)
	assert f"  Note: Stays off until then: `@stable contains {RELEASE_SHA}`." in body.split("\n")
	assert writer._unticked_steps(body) == [("Set a secret", "")]
	assert not writer._is_release_entry(body)
	# An honest dormant_until still renders the real dormant line.
	assert writer._is_release_entry(writer.render_entry("pr-1", "s", RELEASE_STEPS, RELEASE_SHA))


def test_operator_step_upsert_reports_a_failed_recheck_listing(
		fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	number = _tracker(fake)
	original = fake.__call__
	listings = {"count": 0}

	def failing_recheck(args: list[str], *, allow_existing_label: bool = False) -> str:
		if args[0] == "api" and len(args) == 2 and args[1].startswith(f"repos/{REPO}/issues?labels="):
			listings["count"] += 1
			if listings["count"] == 2:
				raise writer.ApiError("listing failed")
		return original(args, allow_existing_label=allow_existing_label)

	monkeypatch.setattr(writer, "_gh", failing_recheck)
	with pytest.raises(writer.ApiError):
		writer.upsert(REPO, "pr-3", "three", [SECRET_STEP])
	assert len(_posts(fake, number)) == 1 and fake.reopened == []
	assert f"op=upsert_recheck issue={number} outcome=error reason=listing_failed" in capsys.readouterr().err


def test_operator_step_resolve_reopens_when_the_after_close_read_fails(
		fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	number = _tracker(fake)
	_release_entry(fake, number, 10, "pr-1")
	fake.compare_status[RELEASE_SHA] = "ahead"
	original = fake.__call__
	state = {"closed": False}

	def failing_after_close(args: list[str], *, allow_existing_label: bool = False) -> str:
		if state["closed"] and "--slurp" in args:
			raise writer.ApiError("comment read failed")
		out = original(args, allow_existing_label=allow_existing_label)
		if args[:3] == ["api", "-X", "PATCH"] and "state=closed" in args:
			state["closed"] = True
		return out

	monkeypatch.setattr(writer, "_gh", failing_after_close)
	with pytest.raises(writer.ApiError):
		writer.resolve(REPO, BOT)
	assert fake.closed == [number] and fake.reopened == [number]
	assert [issue["number"] for issue in fake.issues] == [number]
	assert f"op=close issue={number} outcome=open reason=after_close_read_failed" in capsys.readouterr().err


# --- review follow-ups: title-only human steps, exit 3, fresh close read ------


def test_operator_step_title_only_step_naming_a_secret_is_a_human_step(fake: FakeGitHub) -> None:
	# dormant_until is optional: no condition line, release verb and "stable" in the title.
	human = {"title": "Sync the DEPLOY_TOKEN secret to the stable environment", "instructions": "gh secret set DEPLOY_TOKEN"}
	assert not writer._is_release_entry(writer.render_entry("pr-5", "s", [human], RELEASE_SHA))
	assert writer._is_release_entry(writer.render_entry("pr-5", "s", [{"title": "Promote main to stable", "instructions": "x"}], RELEASE_SHA))
	number = _tracker(fake)
	_release_entry(fake, number, 10, "pr-5", steps=[human])
	fake.compare_status[RELEASE_SHA] = "ahead"
	result = writer.resolve(REPO, BOT)
	assert result["ticked"] == [] and result["skipped"] == {"not_release": 1} and fake.closed == []


@pytest.mark.parametrize("title", ["Sync NPM_TOKEN to stable", "Publish API_KEY to the stable environment",
	"Sync DEPLOY_TOKEN to stable"])
def test_operator_step_title_only_step_naming_an_underscore_secret_is_a_human_step(fake: FakeGitHub, title: str) -> None:
	# `_` is a regex word character: the guard must still see TOKEN / KEY inside a SCREAMING_SNAKE name.
	human = {"title": title, "instructions": "Set it in the repository settings."}
	assert not writer._is_release_entry(writer.render_entry("pr-6", "s", [human], RELEASE_SHA))
	number = _tracker(fake)
	_release_entry(fake, number, 10, "pr-6", steps=[human])
	fake.compare_status[RELEASE_SHA] = "ahead"
	result = writer.resolve(REPO, BOT)
	assert result["ticked"] == [] and result["skipped"] == {"not_release": 1} and fake.closed == []


@pytest.mark.parametrize("title", ["Sync npmToken to stable", "Publish apiKey to stable", "Sync the githubSecret to stable"])
def test_operator_step_title_only_step_naming_a_camelcase_secret_is_a_human_step(title: str) -> None:
	# A secret name inside a camelCase identifier must still make the step a human step.
	human = {"title": title, "instructions": "Set it in the repository settings."}
	assert not writer._is_release_entry(writer.render_entry("pr-7", "s", [human], RELEASE_SHA))
	# Release titles without a secret name still pass.
	assert writer._is_release_entry(writer.render_entry("pr-7", "s", [{"title": "Promote main to stable", "instructions": "x"}], RELEASE_SHA))


def test_operator_step_upsert_recheck_failure_exits_3_with_the_entry_posted(
		fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	number = _tracker(fake)
	original = fake.__call__
	listings = {"count": 0}

	def failing_recheck(args: list[str], *, allow_existing_label: bool = False) -> str:
		if args[0] == "api" and len(args) == 2 and args[1].startswith(f"repos/{REPO}/issues?labels="):
			listings["count"] += 1
			if listings["count"] == 2:
				raise writer.ApiError("listing failed")
		return original(args, allow_existing_label=allow_existing_label)

	monkeypatch.setattr(writer, "_gh", failing_recheck)
	steps_file = tmp_path / "steps.json"
	steps_file.write_text(json.dumps([SECRET_STEP]), encoding="utf-8")
	assert writer.main(["upsert", "--repo", REPO, "--key", "pr-3", "--source", "three", "--steps-file", str(steps_file)]) == 3
	assert json.loads(capsys.readouterr().out)["posted"] is True
	assert len(_posts(fake, number)) == 1


def test_operator_step_pipeline_reopens_set_state_reason(fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch) -> None:
	number = _tracker(fake)
	original = fake.__call__

	def closing(args: list[str], *, allow_existing_label: bool = False) -> str:
		out = original(args, allow_existing_label=allow_existing_label)
		if args[0] == "api" and args[1] == f"repos/{REPO}/issues/{number}/comments" and "-f" in args:
			original(["api", "-X", "PATCH", f"repos/{REPO}/issues/{number}", "-f", "state=closed", "-f", "state_reason=completed"])
		return out

	monkeypatch.setattr(writer, "_gh", closing)
	writer.upsert(REPO, "pr-3", "three", [SECRET_STEP])
	reopen = [args for args in _issue_patches(fake, number) if "state=open" in args]
	assert len(reopen) == 1 and "state_reason=reopened" in reopen[0]


def test_operator_step_resolve_keeps_a_tracker_reopened_during_the_tick_open(
		fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	number = _tracker(fake)
	_release_entry(fake, number, 10, "pr-1")
	fake.compare_status[RELEASE_SHA] = "ahead"
	original = fake.__call__

	def reopened_meanwhile(args: list[str], *, allow_existing_label: bool = False) -> str:
		if args == ["api", f"repos/{REPO}/issues/{number}"]:
			# A person closed and reopened the tracker after the tick's listing.
			return json.dumps({"number": number, "state": "open", "state_reason": "reopened"})
		return original(args, allow_existing_label=allow_existing_label)

	monkeypatch.setattr(writer, "_gh", reopened_meanwhile)
	result = writer.resolve(REPO, BOT)
	assert result["ticked"] == ["pr-1"] and result["closed"] is False and fake.closed == []
	assert not any(comment["body"].startswith(writer.AUTO_CLOSED_MARKER) for comment in fake.comments[number])
	assert f"op=close issue={number} outcome=open reason=reopened" in capsys.readouterr().err


def test_operator_step_resolve_logs_a_failed_fail_safe_reopen(
		fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	number = _tracker(fake)
	_release_entry(fake, number, 10, "pr-1")
	fake.compare_status[RELEASE_SHA] = "ahead"
	original = fake.__call__
	state = {"closed": False}

	def failing(args: list[str], *, allow_existing_label: bool = False) -> str:
		if state["closed"] and ("--slurp" in args or "state=open" in args):
			raise writer.ApiError("GitHub unavailable")
		out = original(args, allow_existing_label=allow_existing_label)
		if args[:3] == ["api", "-X", "PATCH"] and "state=closed" in args:
			state["closed"] = True
		return out

	monkeypatch.setattr(writer, "_gh", failing)
	with pytest.raises(writer.ApiError):
		writer.resolve(REPO, BOT)
	assert fake.closed == [number] and fake.reopened == []
	assert f"op=close issue={number} outcome=closed reason=after_close_reopen_failed" in capsys.readouterr().err


# --- resolve CLI: kill switch and fail-open (issue #9393, Refs #8291) ---------


def test_operator_step_resolve_cli_kill_switch_makes_no_api_call(
		fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	number = _tracker(fake)
	_release_entry(fake, number, 10, "pr-1")
	fake.compare_status[RELEASE_SHA] = "ahead"
	monkeypatch.setenv("OPERATOR_STEP_AUTO_RESOLVE_ENABLED", "false")
	assert writer.main(["resolve", "--repo", REPO, "--trusted-login", BOT]) == 0
	captured = capsys.readouterr()
	assert json.loads(captured.out)["reason"] == "disabled"
	assert "OPERATOR_STEP_RESOLVE op=resolve outcome=skip reason=disabled" in captured.err
	assert fake.calls == [] and fake.closed == []


@pytest.mark.parametrize("failure", ["listing", "tick_post"])
def test_operator_step_resolve_cli_fails_open_on_api_errors(
		fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], failure: str) -> None:
	number = _tracker(fake)
	_release_entry(fake, number, 10, "pr-1")
	_release_entry(fake, number, 11, "pr-2")
	fake.compare_status[RELEASE_SHA] = "ahead"
	tick_posts: list[list[str]] = []

	def failing(args: list[str], *, allow_existing_label: bool = False) -> str:
		if failure == "listing" and args[0] == "api" and len(args) > 1 and args[1].startswith(f"repos/{REPO}/issues?labels=ai:operator-step"):
			raise writer.ApiError("GitHub unavailable")
		if args[:2] == ["api", f"repos/{REPO}/issues/{number}/comments"] and "-f" in args and "ai:operator-step:resolved" in args[-1]:
			tick_posts.append(args)
			if failure == "tick_post":
				raise writer.ApiError("GitHub unavailable")
		return fake(args, allow_existing_label=allow_existing_label)

	monkeypatch.setattr(writer, "_gh", failing)
	assert writer.main(["resolve", "--repo", REPO, "--trusted-login", BOT]) == 2
	assert "error" in json.loads(capsys.readouterr().out)
	assert fake.closed == [] and fake.reopened == []
	assert not any("state=closed" in args for args in fake.patches())
	assert not any(comment["body"].startswith(writer.AUTO_CLOSED_MARKER) for comment in fake.comments[number])
	if failure == "listing":
		assert tick_posts == [] and _compares(fake) == []
	else:
		# The run stops at the first failed tick: the second entry is not ticked.
		assert len(tick_posts) == 1 and "key=pr-1" in tick_posts[0][-1].split("\n", 1)[0]
		assert not any("ai:operator-step:resolved" in comment["body"] for comment in fake.comments[number])


# --- signed job-token entry comments (PR #9643; tracker #9647 closed with 7 open entries) ---

SIGNING_SECRET = "operator-step-test-secret-0123456789abcdef"
SIGNED_BOT = "github-actions[bot]"
signature_module = writer._comment_signature_module()


def _signed_entry(fake: FakeGitHub, number: int, comment_id: int, body: str, *, tamper: bool = False) -> dict:
	"""A `github-actions[bot]` entry comment signed for the pipeline login, as the gh shim posts it."""
	assert signature_module is not None
	signed = signature_module.sign_body(SIGNING_SECRET, REPO, number, BOT, "User", body, 42)
	if tamper:
		# A person's token ticked the box in place: the HMAC no longer matches.
		signed = signed.replace("- [ ]", "- [x]", 1)
	comment = {"id": comment_id, "body": signed, "user": {"login": SIGNED_BOT, "type": "Bot", "id": 41898282},
		"issue_url": f"https://api.github.com/repos/{REPO}/issues/{number}"}
	fake.comments.setdefault(number, []).append(comment)
	return comment


def _done_entry(fake: FakeGitHub, number: int, comment_id: int, key: str) -> None:
	"""A PAT-written entry with nothing left (like #9647's pr-9643)."""
	_entry_comment(fake, number, comment_id, writer._render_resolved(writer.render_entry(key, key, RELEASE_STEPS, RELEASE_SHA), "ahead", RELEASE_SHA))


def _issue9647_shape(fake: FakeGitHub, *, tamper: bool = False) -> int:
	number = _tracker(fake, 9647)
	_done_entry(fake, number, 10, "pr-9643")
	for offset, key in enumerate(("project-9169", "project-8969", "pr-9750", "unblock-fixup-9670")):
		_signed_entry(fake, number, 20 + offset, writer.render_entry(key, key, [SECRET_STEP], RELEASE_SHA), tamper=tamper)
	return number


def test_operator_step_resolve_counts_verified_signed_bot_entries(
		fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	monkeypatch.setenv("AI_COMMENT_SIGNING_SECRET", SIGNING_SECRET)
	number = _issue9647_shape(fake)
	result = writer.resolve(REPO, BOT)
	assert result["closed"] is False and result["unticked"] == 4 and result["unverified"] == 0
	assert result["skipped"] == {"already_done": 1, "not_release": 4}
	assert fake.patches() == [] and _posts(fake, number) == []
	assert f"op=close issue={number} outcome=open reason=unticked" in capsys.readouterr().err


def test_operator_step_resolve_ticks_and_closes_over_verified_signed_release_entries(
		fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setenv("AI_COMMENT_SIGNING_SECRET", SIGNING_SECRET)
	number = _tracker(fake)
	_signed_entry(fake, number, 10, writer.render_entry("pr-1", "one", RELEASE_STEPS, RELEASE_SHA))
	fake.compare_status[RELEASE_SHA] = "ahead"
	result = writer.resolve(REPO, BOT)
	assert result["ticked"] == ["pr-1"] and result["unverified"] == 0 and result["closed"] is True
	resolved = next(comment for comment in fake.comments[number] if "ai:operator-step:resolved" in comment["body"])
	# The superseding comment carries the verified body, not the old signature line.
	assert "ai-comment-sig" not in resolved["body"]


@pytest.mark.parametrize("case", ["secret_absent", "bad_signature", "module_missing"])
def test_operator_step_resolve_fails_closed_on_unverifiable_signed_entries(
		fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], case: str) -> None:
	if case == "secret_absent":
		monkeypatch.delenv("AI_COMMENT_SIGNING_SECRET", raising=False)
	else:
		monkeypatch.setenv("AI_COMMENT_SIGNING_SECRET", SIGNING_SECRET)
	if case == "module_missing":
		monkeypatch.setitem(writer._COMMENT_SIGNATURE_STATE, "loaded", True)
		monkeypatch.setitem(writer._COMMENT_SIGNATURE_STATE, "module", None)
	# The #9647 shape: one done PAT entry, the open ones signed by the bot.
	number = _issue9647_shape(fake, tamper=case == "bad_signature")
	result = writer.resolve(REPO, BOT)
	assert result["closed"] is False and result["unverified"] == 4 and result["ticked"] == []
	assert fake.patches() == [] and _posts(fake, number) == [] and fake.closed == []
	err = capsys.readouterr().err
	assert f"op=close issue={number} outcome=open reason=unverified_signed_entries" in err
	secret = "absent" if case == "secret_absent" else "present"
	assert (f"op=verify issue={number} outcome=unverified count=4 "
		f"keys=pr-9750,project-8969,project-9169,unblock-fixup-9670 secret={secret}") in err


def test_operator_step_resolve_unverifiable_entries_block_even_without_trusted_entries(
		fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	monkeypatch.delenv("AI_COMMENT_SIGNING_SECRET", raising=False)
	number = _tracker(fake)
	_signed_entry(fake, number, 10, writer.render_entry("pr-1", "one", RELEASE_STEPS, RELEASE_SHA))
	result = writer.resolve(REPO, BOT)
	assert result["closed"] is False and result["unverified"] == 1
	assert "reason=unverified_signed_entries" in capsys.readouterr().err


def test_operator_step_resolve_never_ticks_over_a_newer_unverifiable_entry(
		fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv("AI_COMMENT_SIGNING_SECRET", raising=False)
	number = _tracker(fake)
	_release_entry(fake, number, 10, "pr-1")  # Older trusted entry.
	_signed_entry(fake, number, 11, writer.render_entry("pr-1", "one", [SECRET_STEP], RELEASE_SHA))
	fake.compare_status[RELEASE_SHA] = "ahead"
	result = writer.resolve(REPO, BOT)
	assert result["ticked"] == [] and result["skipped"] == {"unverified": 1} and _compares(fake) == []
	assert result["closed"] is False and _posts(fake, number) == []


def test_operator_step_a_newer_trusted_entry_supersedes_an_unverifiable_one(
		fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch) -> None:
	# /deploy-activate posts a new PAT comment instead of editing the bot comment.
	monkeypatch.delenv("AI_COMMENT_SIGNING_SECRET", raising=False)
	number = _tracker(fake)
	_signed_entry(fake, number, 10, writer.render_entry("pr-1", "one", [SECRET_STEP], RELEASE_SHA))
	ticked = writer.render_entry("pr-1", "one", [SECRET_STEP], RELEASE_SHA).replace("- [ ]", "- [x]")
	_entry_comment(fake, number, 11, ticked)
	result = writer.resolve(REPO, BOT)
	assert result["unverified"] == 0 and result["skipped"] == {"already_done": 1} and result["closed"] is True


def test_operator_step_resolve_recheck_sees_a_new_unverifiable_entry(
		fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	monkeypatch.delenv("AI_COMMENT_SIGNING_SECRET", raising=False)
	number = _tracker(fake)
	_done_entry(fake, number, 10, "pr-1")
	original = fake.__call__
	reads = {"count": 0}

	def racing(args: list[str], *, allow_existing_label: bool = False) -> str:
		if "--slurp" in args:
			reads["count"] += 1
			if reads["count"] == 2:
				_signed_entry(fake, number, 30, writer.render_entry("pr-2", "two", [SECRET_STEP], RELEASE_SHA))
		return original(args, allow_existing_label=allow_existing_label)

	monkeypatch.setattr(writer, "_gh", racing)
	result = writer.resolve(REPO, BOT)
	assert result["closed"] is False and fake.patches() == [] and _posts(fake, number) == []
	assert result["unverified"] == 1
	assert f"op=close issue={number} outcome=open reason=unverified_signed_entries" in capsys.readouterr().err


def test_operator_step_resolve_reopens_for_an_unverifiable_entry_after_the_close(
		fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	monkeypatch.delenv("AI_COMMENT_SIGNING_SECRET", raising=False)
	number = _tracker(fake)
	_done_entry(fake, number, 10, "pr-1")
	original = fake.__call__

	def racing(args: list[str], *, allow_existing_label: bool = False) -> str:
		out = original(args, allow_existing_label=allow_existing_label)
		if args[:3] == ["api", "-X", "PATCH"] and "state=closed" in args:
			_signed_entry(fake, number, 4000, writer.render_entry("pr-9", "nine", [SECRET_STEP], RELEASE_SHA))
		return out

	monkeypatch.setattr(writer, "_gh", racing)
	result = writer.resolve(REPO, BOT)
	assert result["closed"] is False and fake.closed == [number] and fake.reopened == [number]
	assert result["unverified"] == 1
	assert f"op=close issue={number} outcome=open reason=reopened_after_close" in capsys.readouterr().err


def test_operator_step_tick_skips_keys_with_an_unverifiable_newer_entry(
		fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	monkeypatch.delenv("AI_COMMENT_SIGNING_SECRET", raising=False)
	repo_dir, base, stable, _side = _git_repo(tmp_path)
	number = _tracker(fake)
	_entry_comment(fake, number, 10, writer.render_entry("pr-1", "one", RELEASE_STEPS, base))
	_signed_entry(fake, number, 11, writer.render_entry("pr-1", "one", RELEASE_STEPS, base))
	result = writer.tick(REPO, stable, str(repo_dir), BOT)
	assert result["ticked"] == [] and result["skipped"] == {"unverified": 1} and _posts(fake, number) == []
	assert "OPERATOR_STEP_TICK key=pr-1 outcome=unverified" in capsys.readouterr().err
	# With the secret the signed entry verifies and is ticked like a PAT entry.
	monkeypatch.setenv("AI_COMMENT_SIGNING_SECRET", SIGNING_SECRET)
	assert writer.tick(REPO, stable, str(repo_dir), BOT)["ticked"] == ["pr-1"]


def test_operator_step_upsert_dedupes_against_a_verified_signed_entry(
		fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setenv("AI_COMMENT_SIGNING_SECRET", SIGNING_SECRET)
	number = _tracker(fake)
	_signed_entry(fake, number, 10, writer.render_entry("pr-1", "one", STEPS))
	writer.upsert(REPO, "pr-1", "one", STEPS)
	assert _posts(fake, number) == []


def test_operator_step_resolve_holds_a_signed_entry_with_text_after_its_signature(
		fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	# A person appended a note after the signature line: it can never verify,
	# and it must still keep the tracker open instead of dropping out.
	monkeypatch.setenv("AI_COMMENT_SIGNING_SECRET", SIGNING_SECRET)
	number = _tracker(fake)
	_done_entry(fake, number, 10, "pr-1")
	comment = _signed_entry(fake, number, 11, writer.render_entry("pr-2", "two", [SECRET_STEP], RELEASE_SHA))
	comment["body"] += "\nticked by hand"
	result = writer.resolve(REPO, BOT)
	assert result["closed"] is False and result["unverified"] == 1 and fake.patches() == []
	assert f"op=close issue={number} outcome=open reason=unverified_signed_entries" in capsys.readouterr().err


def test_operator_step_resolve_holds_a_signed_entry_with_a_mangled_signature_prefix(
		fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	# A hand edit dropped the space after `v1`: the line no longer matches the
	# verify regex, and the entry must still keep the tracker open.
	monkeypatch.setenv("AI_COMMENT_SIGNING_SECRET", SIGNING_SECRET)
	number = _tracker(fake)
	_done_entry(fake, number, 10, "pr-1")
	comment = _signed_entry(fake, number, 11, writer.render_entry("pr-2", "two", [SECRET_STEP], RELEASE_SHA))
	assert "<!-- ai-comment-sig:v1 repo=" in comment["body"]
	comment["body"] = comment["body"].replace("<!-- ai-comment-sig:v1 repo=", "<!-- ai-comment-sig:v1repo=")
	result = writer.resolve(REPO, BOT)
	assert result["closed"] is False and result["unverified"] == 1 and fake.patches() == []
	assert f"op=close issue={number} outcome=open reason=unverified_signed_entries" in capsys.readouterr().err


# --- daily observable tick (pipeline-human-wait-elimination Phase 9, #10118) ---

AUTO_MERGE_STEP = {"title": "Enable Allow auto-merge", "instructions": "Turn it on under Settings > General > Pull Requests."}
CREDENTIAL_STEP = {"title": "Add the GH_PAT secret", "instructions": "gh secret set GH_PAT --repo o/r"}
STABLE_PR_STEP = {"title": "Wait for the release", "instructions": "Done once stable contains #77."}
CONDITIONAL_STEP = {"title": "Re-run clarification when needed",
	"instructions": "Only when you want a new question round, run `/reclarify` on the issue."}
HUMAN_STEP = {"title": "Ask the vendor for a quota bump", "instructions": "Email the vendor support desk."}


def _api_reads(fake: FakeGitHub, fragment: str) -> list[list[str]]:
	"""Condition-check reads only (repository settings, PRs, workflow runs) whose path holds `fragment`."""
	return [args for args in fake.calls if len(args) == 2 and args[0] == "api" and fragment in args[1]
		and (args[1] == f"repos/{REPO}" or "/pulls/" in args[1] or "/actions/workflows/" in args[1])]


@pytest.fixture
def daily(fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch) -> FakeGitHub:
	monkeypatch.delenv("OPERATOR_STEP_DAILY_TICK_ENABLED", raising=False)
	monkeypatch.setattr(writer, "_now_iso", lambda: NOW)
	return fake


def test_operator_step_daily_tick_ticks_observable_steps_and_closes_the_tracker(
		daily: FakeGitHub, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	fake = daily
	repo, base, stable, _ = _git_repo(tmp_path)
	number = _tracker(fake)
	_entry_comment(fake, number, 10, writer.render_entry("unblock-1", "auto-merge", [AUTO_MERGE_STEP]))
	_entry_comment(fake, number, 11, writer.render_entry("unblock-2", "credential", [CREDENTIAL_STEP]))
	_entry_comment(fake, number, 12, writer.render_entry("unblock-3", "release", [STABLE_PR_STEP, CONDITIONAL_STEP]))
	# A sourced entry keeps the promote cycle's ancestor path.
	_entry_comment(fake, number, 13, writer.render_entry("pr-5", "sourced", RELEASE_STEPS, base))
	fake.repo_settings = {"allow_auto_merge": True}
	fake.workflow_runs = {"review_autofix.yml": [], "internal-review.yml": [{"updated_at": "2026-10-05T00:00:00Z"}]}
	fake.pulls = {77: {"merged_at": "2026-10-01T00:00:00Z", "merge_commit_sha": base}}
	result = writer.tick(REPO, stable, str(repo), BOT, observable=True)
	assert sorted(result["ticked"]) == ["pr-5", "unblock-1", "unblock-2", "unblock-3"] and result["skipped"] == {}
	assert result["observed"] == [
		{"key": "unblock-1", "reasons": ["allow_auto_merge"]},
		{"key": "unblock-2", "reasons": ["credentials"]},
		{"key": "unblock-3", "reasons": ["stable_release", "conditional_not_a_gate"]},
	]
	# Each check is read once; credentials stop at the first workflow with proof.
	assert len(_api_reads(fake, "")) == 4
	assert len(_api_reads(fake, "/actions/workflows/")) == 2 and len(_api_reads(fake, "/pulls/77")) == 1
	ticked = next(c["body"] for c in fake.comments[number] if c["id"] > 13 and "key=unblock-3" in c["body"].split("\n", 1)[0])
	lines = ticked.split("\n")
	assert f"<!-- ai:operator-step:done stable={stable} -->" in lines and not any(line.startswith("- [ ]") for line in lines)
	assert lines[-1].startswith("Done: the `stable` tag includes") and lines[-1].endswith("ticked by the daily operator-step tick.")
	# The tracker is closed with the resolve close rules.
	assert result["closed"] is True and fake.closed == [number]
	patch = _issue_patches(fake, number)
	assert len(patch) == 1 and "state=closed" in patch[0] and "state_reason=completed" in patch[0]
	assert len([c for c in fake.comments[number] if c["body"].startswith(writer.AUTO_CLOSED_MARKER)]) == 1
	err = capsys.readouterr().err
	assert "OPERATOR_STEP_TICK key=unblock-1 outcome=ticked reason=allow_auto_merge" in err
	assert "OPERATOR_STEP_TICK key=unblock-3 outcome=ticked reason=stable_release,conditional_not_a_gate" in err
	assert f"OPERATOR_STEP_TICK key=pr-5 outcome=ticked stable={stable[:7]}" in err
	assert f"OPERATOR_STEP_TICK tracker={number} outcome=closed reason=closed" in err
	assert "OPERATOR_STEP_RESOLVE" not in err


def test_operator_step_daily_tick_observes_a_sourced_entry_with_human_steps(
		daily: FakeGitHub, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	# A sourced entry with a human step is not ticked by ancestry; the daily
	# tick checks its conditions like an unsourced entry (fail-closed).
	fake = daily
	repo, base, stable, _ = _git_repo(tmp_path)
	number = _tracker(fake)
	_entry_comment(fake, number, 10, writer.render_entry("pr-6", "observable", [AUTO_MERGE_STEP], base))
	_entry_comment(fake, number, 11, writer.render_entry("pr-7", "secret", RELEASE_STEPS + [SECRET_STEP], base))
	fake.repo_settings = {"allow_auto_merge": True}
	result = writer.tick(REPO, stable, str(repo), BOT, observable=True)
	assert result["ticked"] == ["pr-6"] and result["observed"] == [{"key": "pr-6", "reasons": ["allow_auto_merge"]}]
	assert "human_steps" not in result["skipped"] and sum(result["skipped"].values()) == 1
	assert result["closed"] is False and fake.closed == []
	assert not any("key=pr-7" in args[-1].split("\n", 1)[0] for args in _posts(fake, number))
	err = capsys.readouterr().err
	assert "OPERATOR_STEP_TICK key=pr-6 outcome=ticked reason=allow_auto_merge" in err
	assert "OPERATOR_STEP_TICK key=pr-7 outcome=ticked" not in err


def test_operator_step_daily_tick_keeps_a_reopened_tracker_open(daily: FakeGitHub, tmp_path: Path,
		capsys: pytest.CaptureFixture[str]) -> None:
	repo, _, stable, _ = _git_repo(tmp_path)
	number = _tracker(daily)
	daily.issues[0]["state_reason"] = "reopened"
	_entry_comment(daily, number, 10, writer.render_entry("unblock-4", "conditional", [CONDITIONAL_STEP]))
	result = writer.tick(REPO, stable, str(repo), BOT, observable=True)
	assert result["ticked"] == ["unblock-4"] and result["closed"] is False and _issue_patches(daily, number) == []
	assert f"OPERATOR_STEP_TICK tracker={number} outcome=open reason=reopened" in capsys.readouterr().err


@pytest.mark.parametrize(("steps", "setup", "outcome"), [
	([HUMAN_STEP], {}, "unrecognised"),
	([AUTO_MERGE_STEP, HUMAN_STEP], {"repo_settings": {"allow_auto_merge": True}}, "unrecognised"),
	([{"title": "Enable Allow auto-merge and add DEPLOY_KEY", "instructions": ""}], {"repo_settings": {"allow_auto_merge": True}}, "unrecognised"),
	([{"title": "Enable auto-merge", "instructions": "Also add the deploy secret."}], {"repo_settings": {"allow_auto_merge": True}}, "unrecognised"),
	([{"title": "Set GH_PAT", "instructions": "Rotate GH_PAT before it expires."}], {"runs": "recent"}, "unrecognised"),
	([{"title": "Add GH_PAT", "instructions": "A PAT with the repo scope."}], {"runs": "recent"}, "unrecognised"),
	([{"title": "Disable auto-merge", "instructions": ""}], {"repo_settings": {"allow_auto_merge": True}}, "unrecognised"),
	# The repository-wide flag cannot prove auto-merge for a consumer, another repository or one PR (pr-9725 review).
	([{"title": "Enable Allow auto-merge in each consumer repository's settings", "instructions": ""}],
		{"repo_settings": {"allow_auto_merge": True}}, "unrecognised"),
	([{"title": "Enable auto-merge", "instructions": "gh repo edit --repo acme/other --enable-auto-merge"}],
		{"repo_settings": {"allow_auto_merge": True}}, "unrecognised"),
	([{"title": "Enable auto-merge for PR #123", "instructions": ""}], {"repo_settings": {"allow_auto_merge": True}}, "unrecognised"),
	([{"title": "Enable auto-merge", "instructions": "Turn it on for pull request 123."}],
		{"repo_settings": {"allow_auto_merge": True}}, "unrecognised"),
	([{"title": "Enable auto-merge in acme/other", "instructions": ""}], {"repo_settings": {"allow_auto_merge": True}}, "unrecognised"),
	([{"title": "Enable Allow auto-merge", "instructions": "Open https://github.com/acme/other/settings and turn it on."}],
		{"repo_settings": {"allow_auto_merge": True}}, "unrecognised"),
	([{"title": "Enable auto-merge for this PR", "instructions": ""}], {"repo_settings": {"allow_auto_merge": True}}, "unrecognised"),
	([{"title": "Enable auto-merge on PR-123", "instructions": ""}], {"repo_settings": {"allow_auto_merge": True}}, "unrecognised"),
	([{"title": "Enable auto-merge", "instructions": "gh pr merge 123 --auto --squash"}], {"repo_settings": {"allow_auto_merge": True}}, "unrecognised"),
	# A repository named in a longer path, and a credential step naming another repository without --repo (pr-9725 review).
	([{"title": "Enable Allow auto-merge", "instructions": "Open acme/other/settings and turn it on."}],
		{"repo_settings": {"allow_auto_merge": True}}, "unrecognised"),
	([{"title": "Enable auto-merge", "instructions": "gh api -X PATCH repos/acme/other -F allow_auto_merge=true"}],
		{"repo_settings": {"allow_auto_merge": True}}, "unrecognised"),
	([{"title": "Add the GH_PAT secret", "instructions": "Add it to acme/other."}], {"runs": "recent"}, "unrecognised"),
	([{"title": "Add the GH_PAT secret", "instructions": "Open https://github.com/acme/other/settings/secrets."}],
		{"runs": "recent"}, "unrecognised"),
	# A file path through an API or web route, or under a domain, still names another repository.
	([{"title": "Enable auto-merge", "instructions": "Read repos/acme/other/contents/x.json first."}],
		{"repo_settings": {"allow_auto_merge": True}}, "unrecognised"),
	([{"title": "Enable auto-merge", "instructions": "See acme/other/blob/main/x.py."}],
		{"repo_settings": {"allow_auto_merge": True}}, "unrecognised"),
	([{"title": "Enable auto-merge", "instructions": "See raw.githubusercontent.com/acme/other/main/x.py."}],
		{"repo_settings": {"allow_auto_merge": True}}, "unrecognised"),
	([AUTO_MERGE_STEP], {"repo_settings": {"allow_auto_merge": False}}, "not_met"),
	([AUTO_MERGE_STEP], {"repo_settings": {}}, "not_met"),
	([AUTO_MERGE_STEP], {"repo_settings": {"allow_auto_merge": None}}, "not_met"),
	([AUTO_MERGE_STEP], {}, "check_failed"),
	([CREDENTIAL_STEP], {"runs": "old"}, "not_met"),
	([CREDENTIAL_STEP], {}, "check_failed"),
	([CREDENTIAL_STEP], {"runs": "none"}, "not_met"),
	([{"title": "Provide GH_PAT to the vendor", "instructions": ""}], {"runs": "recent"}, "unrecognised"),
	([{"title": "Add GH_PAT", "instructions": "Set it in every consumer repo."}], {"runs": "recent"}, "unrecognised"),
	([{"title": "Add GH_PAT", "instructions": "gh secret set GH_PAT --repo acme/consumer-app"}], {"runs": "recent"}, "unrecognised"),
	([{"title": "Add GH_PAT", "instructions": "gh secret set GH_PAT -R=acme/other"}], {"runs": "recent"}, "unrecognised"),
	([{"title": "Add GH_PAT", "instructions": "gh secret set GH_PAT --repo \"acme/consumer-app\""}], {"runs": "recent"}, "unrecognised"),
	([{"title": "Add GH_PAT", "instructions": "gh secret set GH_PAT -R 'acme/other'"}], {"runs": "recent"}, "unrecognised"),
	([{"title": "Add GH_PAT", "instructions": "gh secret set GH_PAT --org acme --repos app1"}], {"runs": "recent"}, "unrecognised"),
	([{"title": "Add GH_PAT", "instructions": "gh secret set GH_PAT --env production"}], {"runs": "recent"}, "unrecognised"),
	([{"title": "Add GH_PAT", "instructions": "gh secret set GH_PAT --repo <owner>/<consumer-app>"}], {"runs": "recent"}, "unrecognised"),
	([{"title": "Add GH_PAT", "instructions": "gh secret set GH_PAT --repo $TARGET"}], {"runs": "recent"}, "unrecognised"),
	([{"title": "Add GH_PAT", "instructions": "gh secret set GH_PAT --repo `acme/app`"}], {"runs": "recent"}, "unrecognised"),
	([{"title": "Add GH_PAT", "instructions": "gh secret set GH_PAT --repo \"o/r\"-other"}], {"runs": "recent"}, "unrecognised"),
	([{"title": "Add GH_PAT", "instructions": "gh secret set GH_PAT --repo o/r -R acme/other"}], {"runs": "recent"}, "unrecognised"),
	([{"title": "Add GH_PAT", "instructions": "gh secret set GH_PAT --app dependabot"}], {"runs": "recent"}, "unrecognised"),
	([{"title": "Add GH_PAT", "instructions": "gh secret set GH_PAT -a codespaces"}], {"runs": "recent"}, "unrecognised"),
	([{"title": "Add GH_PAT", "instructions": "gh secret set GH_PAT --user"}], {"runs": "recent"}, "unrecognised"),
	([{"title": "Add GH_PAT", "instructions": "gh secret set GH_PAT -Racme/other"}], {"runs": "recent"}, "unrecognised"),
	# security-audit.yml falls back to the job token: its run does not prove GH_PAT.
	([CREDENTIAL_STEP], {"runs": "audit_only"}, "not_met"),
	([{"title": "Set GH_PAT", "instructions": "Paste it on the consumer portal."}], {"runs": "recent"}, "unrecognised"),
	([{"title": "Set GH_PAT in the vendor's portal", "instructions": ""}], {"runs": "recent"}, "unrecognised"),
	([{"title": "Add OPENROUTER_API_KEY", "instructions": "Paste it at the consumer support desk."}], {"runs": "recent"}, "unrecognised"),
	([STABLE_PR_STEP], {"pull": "side"}, "not_met"),
	([STABLE_PR_STEP], {"pull": "open"}, "not_met"),
	([STABLE_PR_STEP], {}, "check_failed"),
	([{"title": "Wait for the release", "instructions": "Done once stable includes " + ", ".join(f"#{n}" for n in range(1, 12)) + "."}],
		{"pull": "many"}, "deferred"),
])
def test_operator_step_daily_tick_never_ticks_unrecognised_or_unmet_steps(
		daily: FakeGitHub, tmp_path: Path, capsys: pytest.CaptureFixture[str], steps: list[dict], setup: dict, outcome: str) -> None:
	fake = daily
	repo, base, stable, side = _git_repo(tmp_path)
	number = _tracker(fake)
	_entry_comment(fake, number, 10, writer.render_entry("unblock-1", "entry", steps))
	if "repo_settings" in setup:
		fake.repo_settings = setup["repo_settings"]
	if setup.get("runs") == "none":
		fake.workflow_runs = {name: [] for name in writer.OBSERVABLE_CREDENTIAL_WORKFLOWS}
	elif setup.get("runs") == "audit_only":
		fake.workflow_runs = {name: [] for name in writer.OBSERVABLE_CREDENTIAL_WORKFLOWS}
		fake.workflow_runs["security-audit.yml"] = [{"updated_at": "2026-10-05T00:00:00Z"}]
	elif setup.get("runs"):
		stamp = "2026-10-05T00:00:00Z" if setup["runs"] == "recent" else "2026-09-30T00:00:00Z"
		fake.workflow_runs = {name: [{"updated_at": stamp}] for name in writer.OBSERVABLE_CREDENTIAL_WORKFLOWS}
	if setup.get("pull") == "side":
		fake.pulls = {77: {"merged_at": "2026-10-01T00:00:00Z", "merge_commit_sha": side}}
	elif setup.get("pull") == "open":
		fake.pulls = {77: {"merged_at": None, "merge_commit_sha": base}}
	elif setup.get("pull") == "many":
		fake.pulls = {n: {"merged_at": "2026-10-01T00:00:00Z", "merge_commit_sha": base} for n in range(1, 12)}
	result = writer.tick(REPO, stable, str(repo), BOT, observable=True)
	assert result["ticked"] == [] and result["observed"] == [] and result["skipped"] == {outcome: 1}
	assert _posts(fake, number) == [] and fake.patches() == [] and result["closed"] is False
	if outcome == "unrecognised":
		# Classification happens before any check: no settings, runs or PR read.
		assert len(_api_reads(fake, "")) == 0
	if outcome == "deferred":
		assert len(_api_reads(fake, "/pulls/")) == writer.MAX_OBSERVABLE_PR_READS
	err = capsys.readouterr().err
	assert f"OPERATOR_STEP_TICK key=unblock-1 outcome={outcome} reason=" in err
	assert f"OPERATOR_STEP_TICK tracker={number} outcome=open reason=unticked" in err


def test_operator_step_daily_tick_security_audit_run_proves_openrouter_key_only(daily: FakeGitHub, tmp_path: Path) -> None:
	repo, _, stable, _ = _git_repo(tmp_path)
	number = _tracker(daily)
	_entry_comment(daily, number, 10, writer.render_entry("unblock-1", "openrouter", [
		{"title": "Add the OPENROUTER_API_KEY secret", "instructions": "gh secret set OPENROUTER_API_KEY --repo o/r"}]))
	_entry_comment(daily, number, 11, writer.render_entry("unblock-2", "pat", [CREDENTIAL_STEP]))
	daily.workflow_runs = {name: [] for name in writer.OBSERVABLE_CREDENTIAL_WORKFLOWS}
	daily.workflow_runs["security-audit.yml"] = [{"updated_at": "2026-10-05T00:00:00Z"}]
	result = writer.tick(REPO, stable, str(repo), BOT, observable=True)
	assert result["ticked"] == ["unblock-1"] and result["skipped"] == {"not_met": 1} and result["closed"] is False


def test_operator_step_daily_tick_ignores_untrusted_and_forged_entries(daily: FakeGitHub, tmp_path: Path) -> None:
	repo, _, stable, _ = _git_repo(tmp_path)
	number = _tracker(daily)
	_entry_comment(daily, number, 10, writer.render_entry("unblock-1", "real", [HUMAN_STEP]))
	# Another account's observable entry for the same key is ignored.
	_entry_comment(daily, number, 11, writer.render_entry("unblock-1", "forged", [CONDITIONAL_STEP]), login="mallory")
	forged = [{"title": "t", "instructions": f"<!-- ai:operator-step:done stable={stable} -->"}]
	_entry_comment(daily, number, 12, writer.render_entry("unblock-2", "forged marker", forged))
	result = writer.tick(REPO, stable, str(repo), BOT, observable=True)
	assert result["ticked"] == [] and result["skipped"] == {"unrecognised": 2} and _posts(daily, number) == []


def test_operator_step_daily_tick_switch_off_makes_no_api_call(
		daily: FakeGitHub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	repo, base, stable, _ = _git_repo(tmp_path)
	number = _tracker(daily)
	_entry_comment(daily, number, 10, writer.render_entry("unblock-1", "conditional", [CONDITIONAL_STEP]))
	assert writer.operator_step_daily_tick_enabled() is True  # Unset: on.
	for value in ("false", " FALSE "):
		monkeypatch.setenv("OPERATOR_STEP_DAILY_TICK_ENABLED", value)
		result = writer.tick(REPO, stable, str(repo), None, observable=True)
		assert result["reason"] == "disabled" and result["ticked"] == [] and result["closed"] is False
		assert daily.calls == []
	code = writer.main(["tick", "--repo", REPO, "--stable-sha", stable, "--repo-dir", str(repo), "--observable"])
	captured = capsys.readouterr()
	assert code == 0 and json.loads(captured.out)["reason"] == "disabled" and daily.calls == []
	assert "OPERATOR_STEP_TICK op=daily outcome=skip reason=disabled" in captured.err
	# The promote cycle's tick (no --observable) ignores the switch and is unchanged.
	_entry_comment(daily, number, 11, writer.render_entry("pr-1", "sourced", RELEASE_STEPS, base))
	plain = writer.tick(REPO, stable, str(repo), BOT)
	assert plain == {"issue": number, "stable": stable, "ticked": ["pr-1"], "skipped": {"no_source_sha": 1}}
	assert daily.patches() == []
	# Switch on again (any other value): the CLI round trip ticks and needs no identity read with --trusted-login.
	monkeypatch.setenv("OPERATOR_STEP_DAILY_TICK_ENABLED", "true")
	daily.calls.clear()
	code = writer.main(["tick", "--repo", REPO, "--stable-sha", stable, "--repo-dir", str(repo), "--observable",
		"--trusted-login", BOT])
	out = json.loads(capsys.readouterr().out)
	assert code == 0 and out["ticked"] == ["unblock-1"] and out["closed"] is True
	assert not any(args[:2] == ["api", "user"] for args in daily.calls)


def _workflow_step(text: str, job: str, name: str, following_job: str) -> tuple[list[str | None], str]:
	body = text.split(f"\n  {job}:\n", 1)[1].split(f"\n  {following_job}:\n", 1)[0]
	blocks = body.split("\n      - ")[1:]
	names = [block.split("\n", 1)[0][len("name: "):].strip() if block.startswith("name: ") else None for block in blocks]
	return names, blocks[names.index(name)]


def test_workflow_log_analysis_runs_the_operator_step_tick_daily_only() -> None:
	# Plain-text parse: PyYAML is not installed in every test container.
	text = (ROOT / ".github" / "workflows" / "workflow-log-analysis.yml").read_text(encoding="utf-8")
	jobs = re.findall(r"^  ([A-Za-z0-9_-]+):$", text.split("\njobs:\n", 1)[1], re.M)
	assert jobs == ["collect-logs", "weekly-retro", "analyze-commit-notify", "deep-audit", "api-redundancy", "deliver-report"]
	names, block = _workflow_step(text, "collect-logs", "Tick observable operator steps", "weekly-retro")
	assert names.index("Upload daily PAT consumer ranking") + 1 == names.index("Tick observable operator steps")
	assert names.count("Tick observable operator steps") == 1
	assert "operator_step_daily_tick.sh" not in text.split("\n  weekly-retro:\n", 1)[1]
	assert re.search(r"^        if: \$\{\{ !cancelled\(\) && github\.event_name == 'schedule' && github\.event\.schedule == '0 6 \* \* \*' \}\}$", block, re.M)
	assert re.search(r"^        continue-on-error: true$", block, re.M)
	assert re.search(r"^        timeout-minutes: 10$", block, re.M)
	env_block = re.search(r"^        env:\n((?:          .*\n)+)", block, re.M)
	assert env_block
	env = dict(line.strip().split(": ", 1) for line in env_block.group(1).splitlines())
	assert env == {
		"OPERATOR_STEP_DAILY_TICK_ENABLED": "${{ vars.OPERATOR_STEP_DAILY_TICK_ENABLED || 'true' }}",
		"GH_TOKEN": "${{ secrets.GH_PAT }}",
		"AI_COMMENT_SIGNING_SECRET": "${{ secrets.AI_COMMENT_SIGNING_SECRET }}",
		"AI_COMMENT_JOB_TOKEN": "${{ github.token }}",
	}
	assert re.search(r"^        run: bash scripts/operator_step_daily_tick\.sh$", block, re.M)
	assert "trusted-login" not in block and "github-actions[bot]" not in block
	# Job permissions stay least-privilege.
	collect = text.split("\n  collect-logs:\n", 1)[1].split("\n    steps:\n", 1)[0]
	assert "    permissions:\n      contents: read\n      actions: read\n" in collect
	# The step script defaults its switch and helper itself (CLAUDE.md section 8).
	script = (ROOT / "scripts" / "operator_step_daily_tick.sh").read_text(encoding="utf-8")
	assert '"${OPERATOR_STEP_DAILY_TICK_ENABLED:-true}"' in script
	assert '"${OPERATOR_STEP_DAILY_TICK_HELPER:-${SCRIPT_DIR}/operator_step_issue.py}"' in script


def _run_daily_script(tmp_path: Path, env_extra: dict[str, str], helper_rc: int = 0,
		stable_sha: str = "a" * 40) -> tuple[subprocess.CompletedProcess, str, str]:
	import os
	import shutil
	stubs = tmp_path / "stubs"
	stubs.mkdir(exist_ok=True)
	log = tmp_path / "calls.log"
	log.write_text("", encoding="utf-8")
	(stubs / "git").write_text(
		"#!/bin/sh\n"
		f"echo \"git $*\" >> '{log}'\n"
		"case \"$*\" in\n"
		"  *is-shallow-repository*) echo true ;;\n"
		f"  *refs/tags/stable*commit*) echo '{stable_sha}' ;;\n"
		"esac\n"
		"exit 0\n", encoding="utf-8")
	(stubs / "python3").write_text(f"#!/bin/sh\necho \"python3 $*\" >> '{log}'\nexit {helper_rc}\n", encoding="utf-8")
	for stub in ("git", "python3"):
		(stubs / stub).chmod(0o755)
	helper = tmp_path / "operator_step_issue.py"
	helper.write_text("# stub helper\n", encoding="utf-8")
	env = {key: value for key, value in os.environ.items() if not key.startswith("OPERATOR_STEP_")}
	env.update({"PATH": f"{stubs}{os.pathsep}{env.get('PATH', '')}", "GH_TOKEN": "pat", "GITHUB_REPOSITORY": REPO,
		"OPERATOR_STEP_DAILY_TICK_HELPER": str(helper)})
	env.update(env_extra)
	proc = subprocess.run([shutil.which("bash") or "bash", str(ROOT / "scripts" / "operator_step_daily_tick.sh")],
		cwd=tmp_path, env=env, capture_output=True, text=True, check=False)
	return proc, log.read_text(encoding="utf-8"), str(helper)


def test_operator_step_daily_tick_step_script_skips_and_fails_open(tmp_path: Path) -> None:
	# Switch off: no git and no helper call.
	proc, calls, _ = _run_daily_script(tmp_path, {"OPERATOR_STEP_DAILY_TICK_ENABLED": "false"})
	assert proc.returncode == 0 and calls == ""
	assert "OPERATOR_STEP_TICK op=daily outcome=skip reason=disabled" in proc.stdout
	# No PAT: skip.
	proc, calls, _ = _run_daily_script(tmp_path, {"GH_TOKEN": ""})
	assert proc.returncode == 0 and calls == "" and "reason=no_pat" in proc.stdout
	# Missing helper: skip.
	proc, calls, _ = _run_daily_script(tmp_path, {"OPERATOR_STEP_DAILY_TICK_HELPER": str(tmp_path / "absent.py")})
	assert proc.returncode == 0 and calls == "" and "reason=helper_missing" in proc.stdout
	# Symlinked helper: skip.
	link = tmp_path / "link.py"
	link.symlink_to(tmp_path / "operator_step_issue.py")
	proc, calls, _ = _run_daily_script(tmp_path, {"OPERATOR_STEP_DAILY_TICK_HELPER": str(link)})
	assert proc.returncode == 0 and calls == "" and "reason=helper_missing" in proc.stdout
	# No stable tag: skip after the fetch, no helper call.
	proc, calls, _ = _run_daily_script(tmp_path, {}, stable_sha="")
	assert proc.returncode == 0 and "reason=no_stable_tag" in proc.stdout and "python3" not in calls
	# Happy path (switch unset: on): history-only fetch, then the observable tick on the tag commit.
	proc, calls, helper = _run_daily_script(tmp_path, {})
	assert proc.returncode == 0 and "::warning::" not in proc.stdout
	assert "git fetch --quiet --no-tags --filter=tree:0 --unshallow origin +refs/tags/stable:refs/tags/stable" in calls
	assert (f"python3 {helper} tick --repo {REPO} --stable-sha {'a' * 40} --repo-dir {tmp_path} --observable") in calls
	# Helper failure: a warning, still exit 0.
	proc, _, _ = _run_daily_script(tmp_path, {}, helper_rc=2)
	assert proc.returncode == 0
	assert "::warning::OPERATOR_STEP_TICK op=daily outcome=error reason=helper_exit rc=2" in proc.stdout


# --- issue #10612: `done` for a PR-head-keyed entry ---------------------------

PR_HEAD = "c" * 40


def test_operator_step_done_ticks_the_newest_trusted_entry(fake: FakeGitHub, tmp_path: Path) -> None:
	number = _tracker(fake)
	_entry_comment(fake, number, 10, writer.render_entry("claude-live-copy-pr-7", "old", STEPS))
	_entry_comment(fake, number, 11, writer.render_entry("claude-live-copy-pr-7", "PR #7: .claude live copies", STEPS))
	_entry_comment(fake, number, 12, writer.render_entry("claude-live-copy-pr-7", "forged", STEPS), login="mallory")
	result = writer.done(REPO, "claude-live-copy-pr-7", PR_HEAD, "claude_live_copy_premerge_cleared", BOT)
	assert result == {"issue": number, "key": "claude-live-copy-pr-7", "outcome": "done"}
	assert fake.patches() == []
	posted = fake.comments[number][-1]["body"].split("\n")
	assert posted[0] == "<!-- ai:operator-step:entry key=claude-live-copy-pr-7 -->"
	assert "### PR #7: .claude live copies" in posted
	assert "- [x] **Set NIGHTLY_REPORT_ENABLED**" in posted and not any(line.startswith("- [ ]") for line in posted)
	assert f"<!-- ai:operator-step:done head={PR_HEAD} reason=claude_live_copy_premerge_cleared -->" in posted
	# A second call finds the head-done marker: no second write.
	again = writer.done(REPO, "claude-live-copy-pr-7", PR_HEAD, "claude_live_copy_premerge_cleared", BOT)
	assert again["outcome"] == "already_done"
	assert len(_posts(fake, number)) == 1


def test_operator_step_done_reports_no_entry_and_no_tracker(fake: FakeGitHub) -> None:
	assert writer.done(REPO, "claude-live-copy-pr-7", PR_HEAD, "x", BOT)["outcome"] == "no_tracker"
	number = _tracker(fake)
	_entry_comment(fake, number, 10, writer.render_entry("claude-live-copy-pr-7", "forged", STEPS), login="mallory")
	assert writer.done(REPO, "claude-live-copy-pr-7", PR_HEAD, "x", BOT)["outcome"] == "no_entry"
	assert _posts(fake, number) == []


def test_operator_step_done_validates_its_input(fake: FakeGitHub) -> None:
	for args in (("bad repo", "k", PR_HEAD, "r"), (REPO, "Bad Key", PR_HEAD, "r"), (REPO, "k", "abc", "r"), (REPO, "k", PR_HEAD, "Bad-Reason")):
		with pytest.raises(writer.UsageError):
			writer.done(*args, BOT)
	assert fake.calls == []


def test_tick_and_resolve_treat_the_head_done_marker_as_done(fake: FakeGitHub, tmp_path: Path) -> None:
	repo, base, stable, _ = _git_repo(tmp_path)
	number = _tracker(fake)
	_entry_comment(fake, number, 10, writer.render_entry("pr-1", "Release of PR #1", STEPS, base))
	writer.done(REPO, "pr-1", PR_HEAD, "claude_live_copy_premerge_cleared", BOT)
	posts = len(_posts(fake, number))
	result = writer.tick(REPO, stable, str(repo), BOT)
	assert result["ticked"] == [] and result["skipped"] == {"already_done": 1}
	writer.resolve(REPO, BOT)
	# resolve reads the entry as done: it ticks nothing and, with no unticked
	# step left, closes the tracker (its only post is the auto-close note).
	assert all(writer.AUTO_CLOSED_MARKER in args[-1] for args in _posts(fake, number)[posts:])
	assert all("<!-- ai:operator-step:resolved" not in args[-1] for args in _posts(fake, number))
	assert writer.DONE_HEAD_RE.match(f"<!-- ai:operator-step:done head={PR_HEAD} reason=claude_live_copy_premerge_cleared -->")


def test_operator_step_done_cli_prints_json(fake: FakeGitHub, capsys: pytest.CaptureFixture[str]) -> None:
	number = _tracker(fake)
	_entry_comment(fake, number, 10, writer.render_entry("claude-live-copy-pr-7", "s", STEPS))
	assert writer.main(["done", "--repo", REPO, "--key", "claude-live-copy-pr-7", "--head", PR_HEAD,
		"--reason", "claude_live_copy_premerge_cleared", "--trusted-login", BOT]) == 0
	captured = capsys.readouterr()
	assert json.loads(captured.out)["outcome"] == "done"
	assert f"OPERATOR_STEP_DONE key=claude-live-copy-pr-7 outcome=done head={PR_HEAD[:12]} reason=claude_live_copy_premerge_cleared" in captured.err


# --- item_resolved rule for gate entries (issue #10717) -----------------------

GATE_STEP = {"title": "Approve the plan on #31", "instructions": "Review the plan on #31 and reply `/approved`."}


def _gate_item(fake: FakeGitHub, number: int, labels: list[str], state: str = "open") -> None:
	item = {"number": number, "body": "an issue", "user": {"login": "someone"}, "labels": [{"name": name} for name in labels]}
	if state == "closed":
		fake.closed_issues[number] = item
	else:
		fake.issues.append(item)


def _item_reads(fake: FakeGitHub, numbers: set[int]) -> list[list[str]]:
	return [args for args in fake.calls if len(args) == 2 and args[0] == "api"
		and args[1] in {f"repos/{REPO}/issues/{n}" for n in numbers}]


def test_operator_step_daily_tick_item_resolved_ticks_closed_and_ungated_items(
		daily: FakeGitHub, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	repo, _, stable, _ = _git_repo(tmp_path)
	number = _tracker(daily)
	_entry_comment(daily, number, 10, writer.render_entry("approve-31", "Plan hold on #31", [GATE_STEP]))
	_entry_comment(daily, number, 11, writer.render_entry("merge-32", "Manual merge of PR #32", [GATE_STEP]))
	_gate_item(daily, 31, [], state="closed")
	_gate_item(daily, 32, ["ai:done", "bug"])
	result = writer.tick(REPO, stable, str(repo), BOT, observable=True)
	assert result["ticked"] == ["approve-31", "merge-32"] and result["skipped"] == {}
	assert result["observed"] == [
		{"key": "approve-31", "reasons": ["item_resolved"]},
		{"key": "merge-32", "reasons": ["item_resolved"]},
	]
	assert len(_item_reads(daily, {31, 32})) == 2
	ticked = next(c["body"] for c in daily.comments[number] if c["id"] > 11 and "key=approve-31" in c["body"].split("\n", 1)[0])
	assert ticked.split("\n")[-1] == ("Done: " + writer.OBSERVABLE_REASON_TEXT["item_resolved"]
		+ "; ticked by the daily operator-step tick.")
	err = capsys.readouterr().err
	assert "OPERATOR_STEP_TICK key=approve-31 outcome=ticked reason=item_resolved" in err
	assert "OPERATOR_STEP_TICK key=merge-32 outcome=ticked reason=item_resolved" in err
	assert result["closed"] is True


@pytest.mark.parametrize("label", ["ai:scope-blocked", "ai:destructive-blocked", "ai:awaiting-approval",
	"ai:review-blocked", "ai:blocked", "ai:needs-human"])
def test_operator_step_daily_tick_item_resolved_leaves_a_gated_item(
		daily: FakeGitHub, tmp_path: Path, capsys: pytest.CaptureFixture[str], label: str) -> None:
	repo, _, stable, _ = _git_repo(tmp_path)
	number = _tracker(daily)
	_entry_comment(daily, number, 10, writer.render_entry("merge-41", "Manual merge of PR #41", [GATE_STEP]))
	_gate_item(daily, 41, ["bug", label])
	result = writer.tick(REPO, stable, str(repo), BOT, observable=True)
	assert result["ticked"] == [] and result["skipped"] == {"not_met": 1} and result["closed"] is False
	assert _posts(daily, number) == []
	assert "OPERATOR_STEP_TICK key=merge-41 outcome=not_met reason=item_resolved" in capsys.readouterr().err


def test_operator_step_daily_tick_item_resolved_read_failure_is_check_failed(
		daily: FakeGitHub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	repo, _, stable, _ = _git_repo(tmp_path)
	number = _tracker(daily)
	_entry_comment(daily, number, 10, writer.render_entry("approve-51", "Scope guard on #51", [GATE_STEP]))

	def failing(args: list[str], *, allow_existing_label: bool = False) -> str:
		if args == ["api", f"repos/{REPO}/issues/51"]:
			daily.calls.append(args)
			raise writer.ApiError("issue read failed: HTTP 502")
		return daily(args, allow_existing_label=allow_existing_label)

	monkeypatch.setattr(writer, "_gh", failing)
	result = writer.tick(REPO, stable, str(repo), BOT, observable=True)
	assert result["ticked"] == [] and result["skipped"] == {"check_failed": 1} and result["closed"] is False
	assert "OPERATOR_STEP_TICK key=approve-51 outcome=check_failed reason=item_resolved" in capsys.readouterr().err


def test_operator_step_daily_tick_item_resolved_caps_reads(daily: FakeGitHub, tmp_path: Path,
		capsys: pytest.CaptureFixture[str]) -> None:
	repo, _, stable, _ = _git_repo(tmp_path)
	number = _tracker(daily)
	items = list(range(101, 112))
	for offset, item in enumerate(items):
		_entry_comment(daily, number, 10 + offset, writer.render_entry(f"approve-{item}", f"Plan hold on #{item}", [GATE_STEP]))
		_gate_item(daily, item, ["ai:awaiting-approval"])
	result = writer.tick(REPO, stable, str(repo), BOT, observable=True)
	assert len(_item_reads(daily, set(items))) == writer.MAX_ITEM_RESOLVED_READS == 10
	assert result["skipped"] == {"not_met": 10, "deferred": 1} and result["ticked"] == []
	assert "outcome=deferred reason=item_resolved" in capsys.readouterr().err


def test_operator_step_daily_tick_item_resolved_only_for_gate_keys(daily: FakeGitHub, tmp_path: Path) -> None:
	repo, base, stable, _ = _git_repo(tmp_path)
	number = _tracker(daily)
	# Not a gate key: the step classifier still decides (a human step stays open).
	_entry_comment(daily, number, 10, writer.render_entry("unblock-61", "human", [HUMAN_STEP]))
	# A sourced pr- entry of release steps keeps the promote cycle's ancestor path.
	_entry_comment(daily, number, 11, writer.render_entry("pr-5", "sourced", RELEASE_STEPS, base))
	result = writer.tick(REPO, stable, str(repo), BOT, observable=True)
	assert result["ticked"] == ["pr-5"] and result["skipped"] == {"unrecognised": 1}
	assert _item_reads(daily, {61, 5}) == []
	# The promote cycle (no --observable) leaves a gate entry as no_source_sha, no reads.
	_entry_comment(daily, number, 12, writer.render_entry("approve-62", "Plan hold on #62", [GATE_STEP]))
	daily.calls.clear()
	plain = writer.tick(REPO, stable, str(repo), BOT)
	assert plain["skipped"].get("no_source_sha") == 2 and _item_reads(daily, {62}) == []


def test_operator_step_upsert_reports_posted(fake: FakeGitHub) -> None:
	number = _tracker(fake)
	first = writer.upsert(REPO, "approve-71", "Plan hold on #71", [GATE_STEP])
	assert first["posted"] is True and first["issue"] == number
	assert len(_posts(fake, number)) == 1
	# Same content again: a no-op (no second post), reported as posted=false.
	second = writer.upsert(REPO, "approve-71", "Plan hold on #71", [GATE_STEP])
	assert second["posted"] is False and len(_posts(fake, number)) == 1
	assert {k: v for k, v in second.items() if k != "posted"} == {k: v for k, v in first.items() if k != "posted"}


def test_operator_step_daily_tick_item_resolved_rotates_the_read_window(daily: FakeGitHub, tmp_path: Path,
		monkeypatch: pytest.MonkeyPatch) -> None:
	# Entries whose items stay gated cannot take the whole read budget every
	# day: the window of MAX_ITEM_RESOLVED_READS rotates by UTC day (#10717).
	repo, _, stable, _ = _git_repo(tmp_path)
	number = _tracker(daily)
	items = list(range(101, 112))
	for offset, item in enumerate(items):
		_entry_comment(daily, number, 10 + offset, writer.render_entry(f"approve-{item}", f"Plan hold on #{item}", [GATE_STEP]))
		_gate_item(daily, item, ["ai:awaiting-approval"])
	monkeypatch.setattr(writer, "_item_resolved_day_index", lambda: 0)
	first = writer.tick(REPO, stable, str(repo), BOT, observable=True)
	assert first["skipped"] == {"not_met": 10, "deferred": 1}
	assert _item_reads(daily, {111}) == []
	daily.calls.clear()
	monkeypatch.setattr(writer, "_item_resolved_day_index", lambda: 1)
	second = writer.tick(REPO, stable, str(repo), BOT, observable=True)
	assert second["skipped"] == {"not_met": 10, "deferred": 1}
	assert len(_item_reads(daily, {111})) == 1 and _item_reads(daily, {110}) == []


# --- a merge on stable never ticks a human step (pr-9725, 2026-12-07) ---------

# The shape of the pr-9725 runner-scaler entry the daily tick ticked and closed
# #10041 over: the merge was on stable, none of the human steps was done.
PR9725_STEPS = [
	{"title": "Create and install the GitHub App shubhodeep1-runner-scaler",
		"instructions": "On github.com, create the GitHub App. Generate a private key. Record the App ID, the private key and the webhook secret."},
	{"title": "Create the dedicated VPC, the cloud firewall and a scoped DigitalOcean token",
		"instructions": "Create a VPC in nyc3, a firewall on the tag gh-runner and a custom-scoped API token."},
	{"title": "Create the App Platform app runner-scaler from app.yaml, with its secrets and Uptime check",
		"instructions": "Run `doctl apps create --spec tools/runner_scaler/app.yaml`. Set the six secrets. Set RUNNER_SCALER_VPC_UUID."},
	{"title": "The fleet is off by default: RUNNER_SCALER_REPOS is empty and RUNNER_SCALER_DRY_RUN is true",
		"instructions": "Set RUNNER_SCALER_DRY_RUN=false and RUNNER_SCALER_REPOS, then redeploy.",
		"dormant_until": "RUNNER_SCALER_REPOS non-empty and RUNNER_SCALER_DRY_RUN=false on the App Platform app"},
	{"title": "Each consumer must opt in with PIPELINE_RUNS_ON=do-runner",
		"instructions": "Set the repository variable PIPELINE_RUNS_ON=do-runner on each consumer.",
		"dormant_until": "PIPELINE_RUNS_ON unset on the consumer repo (jobs stay on GitHub-hosted runners)"},
]


def test_operator_step_tick_never_ticks_a_sourced_entry_with_human_steps(
		fake: FakeGitHub, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	repo, base, stable, _ = _git_repo(tmp_path)
	number = _tracker(fake)
	_entry_comment(fake, number, 10, writer.render_entry("pr-9725", "Activation of PR #9725", PR9725_STEPS, base))
	# A release step next to a human step does not make the entry a release entry.
	_entry_comment(fake, number, 11, writer.render_entry("pr-2", "mixed", TICK_STEPS + STEPS, base))
	_entry_comment(fake, number, 12, writer.render_entry("pr-3", "release", TICK_STEPS, base))
	result = writer.tick(REPO, stable, str(repo), BOT)
	assert result["ticked"] == ["pr-3"] and result["skipped"] == {"human_steps": 2}
	assert [args for args in _posts(fake, number) if "key=pr-9725" in args[-1] or "key=pr-2 " in args[-1]] == []
	err = capsys.readouterr().err
	assert f"OPERATOR_STEP_TICK key=pr-9725 outcome=human_steps stable={stable[:7]}" in err
	assert f"OPERATOR_STEP_TICK key=pr-2 outcome=human_steps stable={stable[:7]}" in err


def test_operator_step_daily_tick_keeps_a_sourced_human_entry_and_its_tracker_open(
		daily: FakeGitHub, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	fake = daily
	repo, base, stable, _ = _git_repo(tmp_path)
	number = _tracker(fake)
	# The other entries are done, as on #10041 that morning: only pr-9725 is left.
	_done_entry(fake, number, 9, "pr-1")
	_entry_comment(fake, number, 10, writer.render_entry("pr-9725", "Activation of PR #9725", PR9725_STEPS, base))
	result = writer.tick(REPO, stable, str(repo), BOT, observable=True)
	assert result["ticked"] == [] and result["skipped"] == {"already_done": 1, "unrecognised": 1}
	assert _posts(fake, number) == [] and fake.patches() == [] and fake.closed == [] and result["closed"] is False
	err = capsys.readouterr().err
	assert "OPERATOR_STEP_TICK key=pr-9725 outcome=unrecognised" in err
	assert f"OPERATOR_STEP_TICK tracker={number} outcome=open reason=unticked" in err


def test_operator_step_daily_tick_may_prove_a_sourced_entry_through_observable_conditions(
		daily: FakeGitHub, tmp_path: Path) -> None:
	fake = daily
	repo, base, stable, _ = _git_repo(tmp_path)
	number = _tracker(fake)
	_entry_comment(fake, number, 10, writer.render_entry("pr-4", "auto-merge", [AUTO_MERGE_STEP], base))
	fake.repo_settings = {"allow_auto_merge": True}
	assert writer.tick(REPO, stable, str(repo), BOT)["skipped"] == {"human_steps": 1}
	result = writer.tick(REPO, stable, str(repo), BOT, observable=True)
	assert result["ticked"] == ["pr-4"] and result["observed"] == [{"key": "pr-4", "reasons": ["allow_auto_merge"]}]


def test_operator_step_daily_tick_keeps_a_sourced_consumer_auto_merge_step_open(
		daily: FakeGitHub, tmp_path: Path) -> None:
	# This repository's own setting cannot prove a step done in the consumers (pr-9725 review).
	fake = daily
	repo, base, stable, _ = _git_repo(tmp_path)
	number = _tracker(fake)
	step = {"title": "Enable Allow auto-merge in each consumer repository's settings", "instructions": ""}
	_entry_comment(fake, number, 10, writer.render_entry("pr-6", "consumer auto-merge", [step], base))
	fake.repo_settings = {"allow_auto_merge": True}
	result = writer.tick(REPO, stable, str(repo), BOT, observable=True)
	assert result["ticked"] == [] and result["skipped"] == {"unrecognised": 1}
	assert _posts(fake, number) == [] and fake.closed == [] and result["closed"] is False


# Repository-relative file paths in a step's text (activation_verify.sh appends an
# `Evidence:` line to every step) name no repository: they keep the step observable
# (pr-9725 review). A foreign repository next to them still keeps it open.
@pytest.mark.parametrize(("step", "condition"), [
	({"title": "Enable Allow auto-merge",
		"instructions": "Turn it on.\nEvidence: `.github/workflows/review_autofix.yml` checks it."}, "allow_auto_merge"),
	({"title": "Enable Allow auto-merge",
		"instructions": "Turn it on.\nEvidence: scripts/review_merge.sh:12 reads the setting."}, "allow_auto_merge"),
	({"title": "Enable Allow auto-merge",
		"instructions": "Turn it on.\nEvidence: tools/runner_scaler/app.yaml and docs/plans/x.md."}, "allow_auto_merge"),
	({"title": "Add the GH_PAT secret", "instructions": "gh secret set GH_PAT --repo o/r\n"
		"Evidence: `.github/workflows/review_autofix.yml` requires GH_PAT; scripts/foo.py:12."}, "credentials"),
	({"title": "Add the GH_PAT secret", "instructions": "gh secret set GH_PAT\nEvidence: scripts/foo.sh reads it."},
		"credentials"),
	({"title": "Add the GH_PAT secret", "instructions": "Add it to acme/other.\nEvidence: scripts/foo.sh:12."}, None),
	({"title": "Enable Allow auto-merge", "instructions": "Open acme/other/settings.\nEvidence: scripts/foo.sh:12."}, None),
	# A path whose first segment is not in the checkout may be another repository (fail closed).
	({"title": "Enable auto-merge on vercel/next.js", "instructions": ""}, None),
	({"title": "Enable Allow auto-merge", "instructions": "See acme/other/README.md."}, None),
	({"title": "Add the GH_PAT secret", "instructions": "gh secret set GH_PAT\nEvidence: lib/foo.py:12."}, None),
	# A repository URL on another host is compared by its host and fails closed.
	({"title": "Enable Allow auto-merge", "instructions": "Open https://gitlab.com/acme/other and turn it on."}, None),
])
def test_operator_step_observable_condition_ignores_repository_file_paths(
		step: dict, condition: str | None, tmp_path: Path) -> None:
	for name in ("scripts", "docs", "tools"):
		(tmp_path / name).mkdir()
	blocks = writer._unticked_step_blocks(writer.render_entry("unblock-1", "entry", [step]))
	assert len(blocks) == 1
	classified = writer._observable_condition(blocks[0][0], blocks[0][1], REPO, str(tmp_path))
	assert (classified[0] if classified else None) == condition
	# Without a checkout to prove a path local, only a dot-directory path is left out.
	if condition is not None and ("scripts/" in step["instructions"] or "tools/" in step["instructions"]):
		assert writer._observable_condition(blocks[0][0], blocks[0][1], REPO) is None


# --- issue #11772: done-batch and .github/workflows/operator-step-done.yml ----

CONSUMER = "o/consumer"
BATCH_HEAD = "d" * 40
DONE_WORKFLOW = ROOT / ".github" / "workflows" / "operator-step-done.yml"
LEAK_MARKER = "zzleakmarker"


class RoutedGitHub:
	"""Sends `repos/<repo>/...` calls to one FakeGitHub per repository (FakeGitHub knows only REPO)."""

	def __init__(self, fakes: dict[str, FakeGitHub]) -> None:
		self.fakes = fakes
		self.calls: list[list[str]] = []
		self.fail_repos: set[str] = set()
		self.fail_identity = False

	def __call__(self, args: list[str], *, allow_existing_label: bool = False) -> str:
		self.calls.append(list(args))
		if args[:2] == ["api", "user"]:
			if self.fail_identity:
				raise writer.ApiError(f"gh api user failed: HTTP 401 {LEAK_MARKER}")
			return BOT
		for repo in sorted(set(self.fakes) | self.fail_repos):
			prefix = f"repos/{repo}/"
			if any(arg.startswith(prefix) for arg in args):
				if repo in self.fail_repos:
					raise writer.ApiError(f"gh api failed: HTTP 502 {LEAK_MARKER}")
				routed = [f"repos/{REPO}/" + arg[len(prefix):] if arg.startswith(prefix) else arg for arg in args]
				return self.fakes[repo](routed, allow_existing_label=allow_existing_label)
		raise AssertionError(f"unexpected gh call: {args}")


@pytest.fixture
def routed(fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch) -> RoutedGitHub:
	router = RoutedGitHub({REPO: fake, CONSUMER: FakeGitHub()})
	monkeypatch.setattr(writer, "_gh", router)
	monkeypatch.delenv("AI_COMMENT_SIGNING_SECRET", raising=False)
	return router


def _signed_entry_in(fake: FakeGitHub, repo: str, number: int, comment_id: int, body: str, *, tamper: bool = False) -> None:
	assert signature_module is not None
	signed = signature_module.sign_body(SIGNING_SECRET, repo, number, BOT, "User", body, 42)
	if tamper:
		signed = signed.replace("- [ ]", "- [x]", 1)
	fake.comments.setdefault(number, []).append({
		"id": comment_id, "body": signed, "user": {"login": SIGNED_BOT, "type": "Bot", "id": 41898282},
		"issue_url": f"https://api.github.com/repos/{repo}/issues/{number}",
	})


def _batch_files(tmp_path: Path, requests: object, *, raw: str | None = None) -> tuple[str, str]:
	requests_path = tmp_path / "requests.json"
	requests_path.write_text(raw if raw is not None else json.dumps(requests), encoding="utf-8")
	registry_path = tmp_path / "consumer_repos.json"
	registry_path.write_text(json.dumps(["o/other", CONSUMER]), encoding="utf-8")
	return str(requests_path), str(registry_path)


def _run_batch(tmp_path: Path, capsys: pytest.CaptureFixture[str], requests: object, *, raw: str | None = None,
		registry: str | None = None) -> tuple[int, list[dict], str, str]:
	requests_path, registry_path = _batch_files(tmp_path, requests, raw=raw)
	code = writer.main(["done-batch", "--requests-file", requests_path, "--registry", registry or registry_path,
		"--library-repo", REPO])
	captured = capsys.readouterr()
	lines = [json.loads(line) for line in captured.out.splitlines() if line.strip()]
	return code, lines, captured.out, captured.err


def _req(repo: str = REPO, key: str = "unblock-352", head: str = BATCH_HEAD, reason: str = "activation_audit_live") -> dict:
	return {"repo": repo, "key": key, "head": head, "reason": reason}


def _signed_setup(routed: RoutedGitHub, *, tamper: bool = False) -> tuple[int, int]:
	library, consumer = routed.fakes[REPO], routed.fakes[CONSUMER]
	library_number = _tracker(library, 4)
	_signed_entry_in(library, REPO, library_number, 20, writer.render_entry("unblock-352", "unblock", [SECRET_STEP]), tamper=tamper)
	consumer_number = _tracker(consumer, 7)
	_signed_entry_in(consumer, CONSUMER, consumer_number, 30, writer.render_entry("pr-663", "PR #663", [SECRET_STEP]), tamper=tamper)
	return library_number, consumer_number


def _identity_reads(routed: RoutedGitHub) -> int:
	return sum(1 for args in routed.calls if args[:2] == ["api", "user"])


def test_done_batch_ticks_verified_signed_entries_in_library_and_consumer(
		routed: RoutedGitHub, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	monkeypatch.setenv("AI_COMMENT_SIGNING_SECRET", SIGNING_SECRET)
	library_number, consumer_number = _signed_setup(routed)
	code, lines, _out, err = _run_batch(tmp_path, capsys, [_req(), _req(CONSUMER, "pr-663")])
	assert code == 0, err
	assert lines == [
		{"repo": REPO, "issue": library_number, "key": "unblock-352", "outcome": "done"},
		{"repo": CONSUMER, "issue": consumer_number, "key": "pr-663", "outcome": "done"},
	]
	for repo, number in ((REPO, library_number), (CONSUMER, consumer_number)):
		posts = _posts(routed.fakes[repo], number)
		assert len(posts) == 1
		assert f"<!-- ai:operator-step:done head={BATCH_HEAD} reason=activation_audit_live -->" in posts[0][-1]
		assert "- [ ]" not in posts[0][-1]
	assert _identity_reads(routed) == 1
	assert f"OPERATOR_STEP_DONE_BATCH repo={CONSUMER} key=pr-663 outcome=done" in err
	assert ("OPERATOR_STEP_DONE_BATCH op=summary total=2 done=2 already_done=0 unverified=0 "
		"no_entry=0 no_tracker=0 error=0") in err
	# A second dispatch with the same list writes nothing and stays green.
	code, lines, _out, err = _run_batch(tmp_path, capsys, [_req(), _req(CONSUMER, "pr-663")])
	assert code == 0, err
	assert [line["outcome"] for line in lines] == ["already_done", "already_done"]
	assert len(_posts(routed.fakes[REPO], library_number)) == 1
	assert len(_posts(routed.fakes[CONSUMER], consumer_number)) == 1


@pytest.mark.parametrize("case", ["wrong_secret", "missing_secret", "tampered"])
def test_done_batch_never_ticks_an_unverified_entry(
		routed: RoutedGitHub, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], case: str) -> None:
	if case == "wrong_secret":
		monkeypatch.setenv("AI_COMMENT_SIGNING_SECRET", "not-the-signing-secret-0123456789")
	elif case == "tampered":
		monkeypatch.setenv("AI_COMMENT_SIGNING_SECRET", SIGNING_SECRET)
	library_number, consumer_number = _signed_setup(routed, tamper=case == "tampered")
	code, lines, _out, err = _run_batch(tmp_path, capsys, [_req(), _req(CONSUMER, "pr-663")])
	assert code == 2, err
	assert [line["outcome"] for line in lines] == ["unverified", "unverified"]
	assert _posts(routed.fakes[REPO], library_number) == []
	assert _posts(routed.fakes[CONSUMER], consumer_number) == []


def test_done_batch_mixed_batch_ticks_the_good_entries_and_exits_2(
		routed: RoutedGitHub, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	monkeypatch.setenv("AI_COMMENT_SIGNING_SECRET", SIGNING_SECRET)
	library_number, _consumer_number = _signed_setup(routed)
	routed.fail_repos.add("o/other")
	code, lines, _out, err = _run_batch(tmp_path, capsys,
		[_req(key="unblock-999"), _req(), _req("o/other", "unblock-1")])
	assert code == 2, err
	assert [(line["key"], line["outcome"]) for line in lines] == [
		("unblock-999", "no_entry"), ("unblock-352", "done"), ("unblock-1", "error")]
	assert len(_posts(routed.fakes[REPO], library_number)) == 1
	assert "op=summary total=3 done=1 already_done=0 unverified=0 no_entry=1 no_tracker=0 error=1" in err


def test_done_batch_reports_no_tracker(routed: RoutedGitHub, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	code, lines, _out, _err = _run_batch(tmp_path, capsys, [_req(CONSUMER, "pr-663")])
	assert code == 2
	assert lines == [{"repo": CONSUMER, "issue": None, "key": "pr-663", "outcome": "no_tracker"}]


def test_done_batch_api_error_on_one_entry_does_not_stop_the_next(
		routed: RoutedGitHub, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	monkeypatch.setenv("AI_COMMENT_SIGNING_SECRET", SIGNING_SECRET)
	library_number, _consumer_number = _signed_setup(routed)
	routed.fail_repos.add(CONSUMER)
	code, lines, out, err = _run_batch(tmp_path, capsys, [_req(CONSUMER, "pr-663"), _req()])
	assert code == 2, err
	assert lines == [
		{"repo": CONSUMER, "issue": None, "key": "pr-663", "outcome": "error"},
		{"repo": REPO, "issue": library_number, "key": "unblock-352", "outcome": "done"},
	]
	assert _identity_reads(routed) == 1
	# gh stderr is never printed.
	assert LEAK_MARKER not in out and LEAK_MARKER not in err


def test_done_batch_identity_failure_writes_nothing(
		routed: RoutedGitHub, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	routed.fail_identity = True
	code, _lines, out, err = _run_batch(tmp_path, capsys, [_req()])
	assert code == 2
	assert routed.calls == [["api", "user", "--jq", ".login"]]
	assert LEAK_MARKER not in out and LEAK_MARKER not in err


def _bad_requests() -> list[tuple[str, str]]:
	good = _req()
	cases: list[tuple[str, object]] = [
		("empty", []),
		("too_many", [_req(key=f"unblock-{n}") for n in range(writer.DONE_BATCH_MAX_ENTRIES + 1)]),
		("not_a_list", {"repo": REPO}),
		("non_object", [LEAK_MARKER]),
		("unknown_key", [dict(good, extra=LEAK_MARKER)]),
		("missing_key", [{k: v for k, v in good.items() if k != "reason"}]),
		("non_string", [dict(good, head=123)]),
		("duplicate", [good, dict(good)]),
		("duplicate_case", [good, dict(good, repo=REPO.upper())]),
		("unregistered", [_req(f"evil/{LEAK_MARKER}")]),
		("bad_key", [_req(key=f"Bad Key {LEAK_MARKER}")]),
		("bad_head", [_req(head=f"abc{LEAK_MARKER}")]),
		("bad_reason", [_req(reason=f"x --> {LEAK_MARKER}")]),
		("bad_repo", [_req(repo=f"no slash {LEAK_MARKER}")]),
	]
	encoded = [(name, json.dumps(value)) for name, value in cases]
	return [("bad_json", f"[{{not json {LEAK_MARKER}"), *encoded]


@pytest.mark.parametrize("name,raw", _bad_requests(), ids=[name for name, _ in _bad_requests()])
def test_done_batch_rejects_bad_requests_before_any_api_call(
		routed: RoutedGitHub, tmp_path: Path, capsys: pytest.CaptureFixture[str], name: str, raw: str) -> None:
	code, _lines, out, err = _run_batch(tmp_path, capsys, None, raw=raw)
	assert code == 1, (name, out)
	assert routed.calls == [], name
	assert "error" in json.loads(out.strip().splitlines()[-1])
	assert LEAK_MARKER not in out and LEAK_MARKER not in err, name


def test_done_batch_rejects_an_oversized_file_and_a_bad_registry(
		routed: RoutedGitHub, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	code, _lines, _out, _err = _run_batch(tmp_path, capsys, None, raw=" " * (writer.DONE_BATCH_MAX_FILE_BYTES + 1) + "[]")
	assert code == 1
	for registry_text in (None, "not json", json.dumps({"repos": [CONSUMER]}), json.dumps([CONSUMER, 7])):
		registry = tmp_path / "bad_registry.json"
		if registry.exists():
			registry.unlink()
		if registry_text is not None:
			registry.write_text(registry_text, encoding="utf-8")
		code, _lines, out, _err = _run_batch(tmp_path, capsys, [_req(CONSUMER, "pr-663")], registry=str(registry))
		assert code == 1, (registry_text, out)
	requests_path, registry_path = _batch_files(tmp_path, [_req()])
	assert writer.main(["done-batch", "--requests-file", requests_path, "--registry", registry_path,
		"--library-repo", "not a repo"]) == 1
	assert routed.calls == []


def _done_workflow() -> dict:
	yaml = pytest.importorskip("yaml")
	return yaml.safe_load(DONE_WORKFLOW.read_text(encoding="utf-8"))


def test_operator_step_done_workflow_contract() -> None:
	text = DONE_WORKFLOW.read_text(encoding="utf-8")
	doc = _done_workflow()
	triggers = doc.get("on", doc.get(True))
	assert list(triggers) == ["workflow_dispatch"]
	inputs = triggers["workflow_dispatch"]["inputs"]
	assert set(inputs) == {"requests", "request_id"}
	assert inputs["requests"]["required"] is True and inputs["request_id"]["required"] is False
	assert doc["permissions"] == {"contents": "read"}
	assert doc["concurrency"] == {"group": "operator-step-done", "cancel-in-progress": False}
	assert list(doc["jobs"]) == ["done"]
	job = doc["jobs"]["done"]
	assert job["if"] == "github.ref == format('refs/heads/{0}', github.event.repository.default_branch)"
	assert job["timeout-minutes"] == 15
	assert "PIPELINE_RUNS_ON" not in text
	steps = job["steps"]
	checkout = next(step for step in steps if str(step.get("uses", "")).startswith("actions/checkout@"))
	assert checkout["with"]["persist-credentials"] is False
	assert checkout["with"]["ref"] == "${{ github.event.repository.default_branch }}"
	for step in steps:
		assert "${{" not in str(step.get("run", "")), step.get("name")
	done_step = next(step for step in steps if step.get("id") == "done")
	assert done_step["env"]["GH_TOKEN"] == "${{ secrets.GH_PAT }}"
	assert done_step["env"]["AI_COMMENT_SIGNING_SECRET"] == "${{ secrets.AI_COMMENT_SIGNING_SECRET }}"
	assert done_step["env"]["OPERATOR_STEP_DONE_REQUESTS"] == "${{ inputs.requests }}"
	assert "done-batch" in done_step["run"] and "--registry .github/ai/consumer_repos.json" in done_step["run"]
	assert '--library-repo "${GITHUB_REPOSITORY}"' in done_step["run"]
	assert "AI_COMMENT_JOB_TOKEN" not in text
	summary = next(step for step in steps if step.get("name") == "Write outcome table")
	assert summary["if"] == "always()"
	assert "GITHUB_STEP_SUMMARY" in summary["run"]
	for line in text.splitlines():
		if "echo" in line or "printf" in line:
			assert "secrets." not in line and "GH_TOKEN" not in line, line
	validate = next(step for step in steps if step.get("name") == "Validate inputs")
	assert validate["env"]["GH_PAT_PRESENT"] == "${{ secrets.GH_PAT != '' }}"
	assert validate["env"]["SIGNING_SECRET_PRESENT"] == "${{ secrets.AI_COMMENT_SIGNING_SECRET != '' }}"
	assert "::error::GH_PAT is not set" in validate["run"]
	assert "::error::AI_COMMENT_SIGNING_SECRET is not set" in validate["run"]


def test_operator_step_done_workflow_validate_step_checks_request_id(tmp_path: Path) -> None:
	validate = next(step for step in _done_workflow()["jobs"]["done"]["steps"] if step.get("name") == "Validate inputs")
	cases = [("", "true", "true", 0), ("audit-2026.12.23_1", "true", "true", 0), ("bad id;rm", "true", "true", 1),
		("x" * 65, "true", "true", 1), ("", "false", "true", 1), ("", "true", "false", 1)]
	for request_id, pat, secret, expected in cases:
		env = {"PATH": "/usr/bin:/bin", "OPERATOR_STEP_DONE_REQUEST_ID": request_id,
			"GH_PAT_PRESENT": pat, "SIGNING_SECRET_PRESENT": secret}
		proc = subprocess.run(["bash", "-c", validate["run"]], env=env, capture_output=True, text=True, timeout=30)
		assert proc.returncode == expected, (request_id, pat, secret, proc.stdout, proc.stderr)
		if expected:
			assert "::error::" in proc.stdout


def test_operator_step_done_batch_log_prefix_is_registered() -> None:
	import sys
	sys.path.insert(0, str(ROOT / "tests"))
	from agents_doc import agents_section  # noqa: PLC0415
	section = agents_section("Stable log prefixes (contractual)")
	assert "LOG_PREFIX.name=OPERATOR_STEP_DONE_BATCH" in section
	assert "- `OPERATOR_STEP_DONE_BATCH`" in section
