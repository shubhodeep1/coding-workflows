#!/usr/bin/env bash
# shellcheck shell=bash
# review_autofix_step_prepush_test_gate.sh - body of review_autofix.yml's
# "Pre-push affected-test gate" step, and the shared gate entry point of the
# conflict resolver and the workflow-heal editor (issue P4 of
# docs/plans/prepush-affected-test-gate-plan.md; mirrors the implement step
# scripts/implement_step_prepush_test_gate.sh, plan phase P3).
#
# Sourced by the step (no arguments): runs the pre-push affected-test gate on
# the review editor's uncommitted change, in the credential-free container of
# scripts/prepush_test_gate_run.sh, with the review sandbox image and its
# dependency venv. In `repair` mode, failures this change caused (not
# `inherited`) get exactly one editor turn through
# `review_apply_fixes.sh --repair-turn` (the editor's own sandbox launch and
# validated transfer). Edits outside the repair allow-list are rolled back,
# syntax is re-validated (a syntax failure reverts the whole repair), and a
# repair that leaves no change while every PR-caused failure is a lint unit is
# reverted too (the editor's change is kept). Only after a kept repair the
# gate runs once more; one repair unless PERSIST_REPAIR_LOOP_ENABLED=true.
# Issue #10978: a repair of a failed result that puts every non-artifact path
# the review editor changed back to HEAD (artifacts: the commit step's
# "pipeline artifact" set) is undone too; the review edit is kept and the
# first run's failure stays final. Logs
# `PREPUSH_REPAIR_REVERTED_REVIEW_EDIT phase= paths= count= truncated=` and
# `outcome=repair_reverted reason=repair_reverted_review_edit` (plus
# `outcome=warning reason=review_edit_restore_empty` when nothing came back).
# Before a repair turn on a failed first run the gate logs
# `PREPUSH_TEST_GATE_INITIAL_FAIL_DETAIL phase= failures= tests= truncated= lines=`
# and at most 40 "  | "-prefixed lines of the first failure's output.
# The host writes the
# summary from the final result.json (never from the container's summary.md)
# and appends it to EDITOR_SUMMARY_FILE as "## Pre-push test gate" when that
# file is already non-empty, so "Post editor summary comment" posts it.
#
# Executed with a subcommand (resolver and heal):
#   gate --worktree DIR --base SHA --image IMG --out DIR [--venv DIR] [--phase P]
#        [--image-reason R] [--node-modules DIR] runs the wrapper once; writes DIR/result.json (synthetic when the run
#        wrote none) and prints "<status> <pr_caused> <inherited>".
#        [--tests-file F] [--expect-baseline-fail-file F] pass done-check
#        targets through to the wrapper (issue #8427, P3; no caller yet).
#   repair-prompt RESULT OUT [ALLOW_FILE]
#        trusted template + "=== CAPTURED TEST FAILURES (UNTRUSTED) ===" block.
#   allow-list WORKTREE CHANGED_FILE RESULT OUT
#        changed files + affected tests + companions + failing files.
#   summary RESULT OUT MODE REPAIR INITIAL
#   mode  prints the normalised mode.
#   persist-config  prints "<on> <max_turns>" (repair-loop switch and the
#        clamped turn cap; e.g. "false 3"). Used by the conflict resolver.
#   acceptance-files IN OUTDIR
#        acceptance_check.py gate-files: OUTDIR/tests.txt and
#        OUTDIR/baseline_fail.txt from a stored done-check; prints the count.
#   acceptance-score IN RESULT
#        acceptance_check.py gate-result into ${RUNTIME_DIR}/acceptance_result.json;
#        prints "<met|unmet|not_run|none> <extra_unmet>".
# Subcommands return non-zero only for missing inputs; callers ignore it.
#
# Trust: the gate module, the wrapper and the repair prompt come only from the
# staged support bundle, this script's own (trusted) directory or the
# verified support checkouts (.codex-workflow-src, .codex-workflow-src-main),
# copied outside every tested tree; never from the PR checkout. Tests run
# only in the container. No GitHub API call.
#
# Environment (each defaulted here, unattended section 8):
#   PREPUSH_TEST_GATE_MODE              off | report | repair (default repair;
#                                       unknown values act as repair)
#   PREPUSH_TEST_GATE_TIMEOUT_MINUTES   15 (clamped to 53)
#   PREPUSH_TEST_GATE_LARGE_FILE_TESTS  50
#   PREPUSH_TEST_GATE_SHARDS            4
#   PERSIST_REPAIR_LOOP_ENABLED         true (issue #8427, P3: repair loop; #11298)
#   PERSIST_REPAIR_MAX_TURNS            3 (integers clamped to 1..5; else 3)
#   PREPUSH_TEST_GATE_PROMPT_DONE_CHECK false; read only by repair-prompt:
#                                       with true and the repair loop on, the
#                                       unmet done-check block joins the prompt
#                                       (the conflict resolver's loop sets it)
#
# Repair loop (PERSIST_REPAIR_LOOP_ENABLED=true), review only: the done-check
# that the "Prepare done-check (repair loop)" step fetched into
# ${RUNTIME_DIR}/prepush_gate/acceptance.json adds its tests to every run and
# its unmet targets to the repair count; repairs repeat while the count is
# above zero, strictly drops, stays under the turn cap and fits the budget.
# Writes ${RUNTIME_DIR}/acceptance_result.json and one `PERSIST repair_loop`
# log line. Two more sourced modes (PREPUSH_TEST_GATE_STEP_MODE), both no-ops
# with the switch off: acceptance_fetch (scripts/acceptance_check.py
# fetch-plan; one comments read plus one cached identity read) and
# acceptance_label (adds or removes ai:acceptance-unmet after a commit, or
# after a done-check-only scoring on a round with no edit; one write, plus one
# label create and one retry POST only after a failed POST).
# Only these two modes, and the final-CI repair marker and its ci/final
# re-check below, call the GitHub API.
#
# Done-check-only scoring (issue #12098): on a round with no edit, with the
# repair loop on, a PR payload (PR_PAYLOAD_FILE, else PR_META_FILE; no API
# call) carrying ai:acceptance-unmet and a fetched acceptance.json, the step
# runs only the done-check targets (wrapper --tests-only) on the unchanged
# head against its merge-base with BASE_BRANCH, writes
# ${RUNTIME_DIR}/acceptance_result.json and, for a met or unmet result on the
# still-checked-out head, the step output acceptance_scored=true (which lets
# "Sync done-check label" run without a commit). No editor turn, no summary.
# No output when the payload's .head.sha is known and is not the scored head.
# Logs `outcome=donecheck_only state=<met|unmet|not_run|none> scored=<true|false>`
# (plus ` reason=pr_head_moved` on that mismatch)
# or `outcome=donecheck_only state=none reason=merge_base_unresolved|no_done_check_tests`.
# Every other round with no edit logs `outcome=skipped reason=no_changes`.
#
# Scoped run2 (issue #12947): without the repair loop, when run1 hit its
# timeout (a numeric not_run above 0, or run1_secs >= the timeout), the run
# after a kept repair runs only run1's PR-caused failing files and its
# unverified items (timed out, never started, or a head failure whose
# verdict never finished; wrapper --tests-only; list in
# ${RUNTIME_DIR}/prepush_gate/run2_tests.txt). Unknown counts, a non-file
# unit, an empty or oversized list, or a run1 that finished in time keep the
# full run2. The summary's "Repair turn:" line notes a scoped re-run. Logs `outcome=rerun_scope rerun_scope=full|failed_and_not_run listed=<n>`
# before the final line, whose fields are unchanged.
#
# Never blocks the push: the sourced step ends with status 0 on every path.
# Log prefix: PREPUSH_TEST_GATE phase=review|resolver|heal|integration.
#
# Integration mode (#8210, plan phase P5): sourced with
# PREPUSH_TEST_GATE_STEP_MODE=integration by review_autofix.yml's
# "Integration post-sync test repair" step. Only with POST_SYNC_TEST_REPAIR=true
# on an orchestrator/project-<N> head it writes INTEGRATION_TEST_REPAIR_ACTIVE=true
# to GITHUB_ENV (the reviewer/editor steps skip), gates the PR head against its
# merge-base with BASE_BRANCH and, on failures that head caused, runs
# `review_conflict_resolve.sh --test-repair <result.json>` once.
#
# Final-CI repair (docs/plans/final-ci-failure-ci-fix-plan.md Phase 2): with
# FINAL_CI_REPAIR=true (the gate's final_ci_repair output) on any head that
# is not orchestrator/project-*, the same step gates the head against its
# merge-base and, on failures the head caused, writes
# INTEGRATION_TEST_REPAIR_ACTIVE=true and runs
# `review_conflict_resolve.sh --test-repair <result.json> --final-ci` once.
# A repair that commits and passes the re-run posts one comment ending in
#   <!-- ai:final-ci-repair:v1 pr=<n> from=<approved head> repair=<new head> attempt=<k> -->
# (up to 3 POST attempts, before the "Push all pending commits" step pushes
# it; a push that then fails leaves a marker for a head that never landed,
# which only uses up that head's one repair). A repair whose re-run was
# skipped for step time is withheld. Every other outcome resets any repair
# commit, writes INTEGRATION_TEST_REPAIR_ACTIVE=false so the same run falls
# back to the full review round, posts the same marker with `repair=none`
# (the head's one attempt is used up, the PR's two repairs are not), and logs
# `FINAL_CI_REPAIR pr= head= outcome=fallback reason=not_reproduced|unverified|no_change|withheld|head_moved|skipped marker=posted|failed`.
# The head must still be FINAL_CI_REPAIR_FROM_SHA (the gate's head).
# Named tests (issue #10384): the gate also runs (wrapper --tests-file, scored
# through result.json's acceptance map) the tests the red final CI named: the
# failed[i].log_tail blocks of PR_CHECK_RUNS_CONTEXT_FILE whose head_sha is the
# approved head, parsed by workflow_failure_heal.py (heal-scope failing-tests,
# reproduction-tests); a bare name counts only when exactly one file under
# tests/ defines it; at most 20. A named test that fails on the head is moved
# into failures[] (PR-caused) even when the merge-base fails it too, and the
# resolver's allow-list accepts its file (PREPUSH_TEST_GATE_FINAL_CI_TESTS_FILE);
# its tail carries the final-CI log lines naming it (at most 4,000 chars). A
# run2 (after a committed repair) in which a named test fails or did not run
# withholds the repair.
# not_reproduced only when the gate was not unverified and every named test ran
# and passed; an unverified gate, or a named test that did not run, gives
# reason=unverified (it uses up the attempt exactly as not_reproduced does).
# No readable list: warning, and the gate runs its own selection as before.
# Named tests first (issue #12882): with a named list the gate first runs
# only those tests (wrapper --tests-only, --shards 1, out named1/). A named
# failure the head caused goes to the resolver with named1/result.json and
# the wider selection (run1) is skipped; otherwise run1 runs as before when
# the step budget still holds a wall (else `outcome=warning
# reason=step_budget wider=skipped` and the gate counts as unverified). After
# a committed repair named2 runs first; a named test that fails or did not
# run withholds the repair before run2 starts. When no named test ran and
# the container of named1 or run1 was killed (result reason container_oom,
# container_rc_137 or container_survived), the reason is `infrastructure`:
# the marker then says `repair=infrastructure`, which the gate and the judge
# do not count as the head's attempt. Only once per head: when
# PR_ISSUE_COMMENTS_FILE already holds an infrastructure marker for the head
# (any author), or cannot be read, the fallback is reason=unverified with
# repair=none as before.
# Logs: `PREPUSH_TEST_GATE phase=integration outcome=final_ci_tests named=<n>`,
# `outcome=warning reason=final_ci_tests_unavailable detail=no_context|head_mismatch|no_log_tail|no_tests|helper_failed`,
# `outcome=final_ci_named named= failed= not_run= promoted=`,
# `outcome=final_ci_named_first failed=<n> wider=skipped` and
# `FINAL_CI_REPAIR pr= head= outcome=fallback reason=infrastructure marker=posted|failed`
# (after marker=failed the fallback also posts repair=none with
# reason=unverified, so an unrecorded exemption still counts).
# Before either outcome (except head_moved) one GET commits/<head>/statuses
# re-checks ci/final (issue #10023): when the newest github-actions[bot]
# ci/final is success and newer than the hand-back marker (read from
# PR_ISSUE_COMMENTS_FILE; the gate's rule), any repair commit is reset,
# INTEGRATION_TEST_REPAIRED=false and INTEGRATION_TEST_REPAIR_ACTIVE=true are
# written (nothing is pushed, no full review), no marker is posted, and it logs
# `FINAL_CI_REPAIR pr= head= outcome=skipped reason=final_ci_now_green`.
set -euo pipefail

review_prepush_test_gate_log()
{
	echo "PREPUSH_TEST_GATE phase=${rpg_phase:-review} $*" >&2
}

# Embedded host-side helper (trusted, stdlib only; same contract as P3's).
# Modes: status RESULT | synthetic RESULT REASON | failures RESULT |
#   allow SELECTION RESULT | summary RESULT MODULE OUT MODE REPAIR INITIAL |
#   donecheck ACCEPTANCE_RESULT (unmet done-check lines, at most 10) |
#   initial_detail RESULT (issue #10978; failing-test IDs and tail excerpt) |
#   lint_only RESULT (exit status only) |
#   final_ci_log_tails CONTEXT HEAD OUT | final_ci_bare_names FAILING LIST WORKTREE |
#   final_ci_named RESULT LIST (issue #10384; see the header) |
#   result_reason RESULT (issue #12882; top-level reason or none)
REVIEW_PREPUSH_TEST_GATE_PY='
import json
import re
import subprocess
import sys
from pathlib import Path

STATUSES = ("pass", "fail", "unverified", "skipped")
WORD_JOINER = "\u2060"
FAILURE_CAP = 16 * 1024
SUMMARY_CAP = 8 * 1024
# Final-CI named tests (issue #10384): the strict test-ID shape of
# workflow_failure_heal.py (_HEAL_REPRO_TEST_ID_RE) and its FAILING_TEST_LIMIT.
NAMED_TEST_ID = re.compile(r"^tests/[A-Za-z0-9_./-]{1,200}\.py(?:::[A-Za-z_][A-Za-z0-9_]{0,160}){0,2}$")
NAMED_LIMIT = 20
NAMED_NOTE = "Named by the red final CI run on the merge ref; also fails on the merge-base."
# A named failure added fresh states the merge-base status the gate saw.
NAMED_NOTE_FRESH = "Named by the red final CI run on the merge ref; fails on the head (merge-base: {})."
NAMED_LOG_CAP = 4000


def load(path):
	try:
		data = json.loads(Path(path).read_text(encoding="utf-8"))
	except (OSError, ValueError):
		return {}
	return data if isinstance(data, dict) else {}


def entries(result, key):
	value = result.get(key)
	return [e for e in value if isinstance(e, dict)] if isinstance(value, list) else []


def status_of(result):
	value = result.get("status")
	return value if value in STATUSES else "unverified"


def neutralise(text):
	return "\n".join((" " + line) if line.lstrip().startswith("::") else line for line in text.splitlines())


def scrub(text):
	text = text.replace("<!--", "&lt;!--").replace("-->", "--&gt;")
	text = re.sub(r"#(\d)", "#" + WORD_JOINER + r"\1", text)
	text = re.sub(r"@(?=[A-Za-z0-9_-])", "@" + WORD_JOINER, text)
	return text


def named_list(path):
	try:
		lines = Path(path).read_text(encoding="utf-8").splitlines()
	except (OSError, ValueError):
		return []
	out = []
	for line in lines:
		if NAMED_TEST_ID.fullmatch(line) and ".." not in line and line not in out:
			out.append(line)
	return out[:NAMED_LIMIT]


def main(argv):
	mode = argv[1]
	if mode == "status":
		result = load(argv[2])
		print(status_of(result), len(entries(result, "failures")), len(entries(result, "inherited")))
	elif mode == "gate_counts":
		# "<selected> <ran> <not_run>" for the final log line (issue #11935).
		# Only ints are trusted: a missing or forged not_run prints "unknown".
		result = load(argv[2])
		selected = result.get("selected")
		ran = result.get("ran")
		not_run = result.get("not_run")
		print(selected if isinstance(selected, int) and not isinstance(selected, bool) and selected >= 0 else 0,
			len(ran) if isinstance(ran, list) else 0,
			not_run if isinstance(not_run, int) and not isinstance(not_run, bool) and not_run >= 0 else "unknown")
	elif mode == "synthetic":
		reason = re.sub(r"[^A-Za-z0-9_.-]", "_", argv[3])[:80]
		Path(argv[2]).write_text(json.dumps({
			"schema": "prepush_test_gate.v1", "status": "unverified", "reason": reason,
			"ran": [], "failures": [], "inherited": [],
			"unverified": [{"item": "gate", "reason": reason}],
			"changed_assertions": [], "selected": 0, "elapsed_secs": 0,
		}) + "\n", encoding="utf-8")
	elif mode == "failures":
		parts = []
		for entry in entries(load(argv[2]), "failures"):
			names = ", ".join(str(n) for n in (entry.get("names") or [])[:20] if isinstance(n, str))
			parts.append("----- " + str(entry.get("test")) + " (file: " + str(entry.get("file")) + ") -----")
			if names:
				parts.append("Failing tests: " + names)
			parts.append(str(entry.get("tail") or "")[-6000:])
		text = neutralise("\n".join(parts))
		data = text.encode("utf-8")
		if len(data) > FAILURE_CAP:
			text = data[:FAILURE_CAP].decode("utf-8", "ignore") + "\n(truncated at 16 KiB)"
		print(text or "(no failure output captured)")
	elif mode == "lint_only":
		# Exit 0 when every PR-caused failure is a lint unit (ruff, shellcheck).
		failures = entries(load(argv[2]), "failures")
		return 0 if failures and all(e.get("test") in ("ruff", "shellcheck") for e in failures) else 1
	elif mode == "allow":
		selection, result = load(argv[2]), load(argv[3])
		paths = [e.get("path") for e in entries(selection, "affected_tests")]
		paths += [p for p in (selection.get("companion_files") or []) if isinstance(p, str)]
		# failures[] comes from the container (tests can rewrite result.json):
		# a failing file counts only when the host selection already has it.
		selected = {p for p in paths if isinstance(p, str)}
		# Final-CI repair (issue #10384): a failing test file the host-built
		# named list (argv[4]) holds counts too, though the PR did not change it.
		if len(argv) > 4 and argv[4]:
			selected |= {t.split("::", 1)[0] for t in named_list(argv[4])}
		paths += [e.get("file") for e in entries(result, "failures") if e.get("file") in selected]
		for path in paths:
			if not isinstance(path, str) or not path or path.startswith("/") or ".." in path.split("/"):
				continue
			if any(ord(ch) < 32 or ord(ch) == 127 for ch in path) or path.lower().startswith((".claude/", ".github/ai/", ".git/")):
				continue
			print(path)
	elif mode == "summary":
		result_path, module_path, out_path, gate_mode, repair, initial = argv[2:8]
		result = load(result_path)
		clean = {
			"status": status_of(result),
			"ran": [str(r) for r in (result.get("ran") or []) if isinstance(r, (str, int))] if isinstance(result.get("ran"), list) else [],
			"selected": result.get("selected") if isinstance(result.get("selected"), int) else 0,
			"failures": [{"test": str(e.get("test")), "names": [n for n in (e.get("names") or []) if isinstance(n, str)][:10]} for e in entries(result, "failures")],
			# first_failure: the first failure line of the merge-base run (issue #10249),
			# passed through only as a string, cut to 200 characters.
			"inherited": [{"test": str(e.get("test")), "names": [n for n in (e.get("names") or []) if isinstance(n, str)][:10],
				**({"first_failure": e["first_failure"][:200]} if isinstance(e.get("first_failure"), str) else {})} for e in entries(result, "inherited")],
			"unverified": [{"item": str(e.get("item")), "reason": str(e.get("reason")), "names": [n for n in (e.get("names") or []) if isinstance(n, str)][:10],
				**({"first_failure": e["first_failure"][:200]} if isinstance(e.get("first_failure"), str) else {})} for e in entries(result, "unverified")],
			"changed_assertions": [
				{"file": str(e.get("file")), "kind": e.get("kind") if e.get("kind") in ("removed_or_modified", "skip_added") else "changed"}
				for e in entries(result, "changed_assertions")
			],
			# Units the spent budget never started and the ranks left
			# unfinished (issue #11935): ints only, ranks limited to 0-2.
			**({"not_run": result["not_run"]} if isinstance(result.get("not_run"), int) and not isinstance(result.get("not_run"), bool) else {}),
			**({"unfinished_ranks": sorted({r for r in result["unfinished_ranks"] if isinstance(r, int) and not isinstance(r, bool) and r in (0, 1, 2)})}
				if isinstance(result.get("unfinished_ranks"), list) else {}),
		}
		sys.path.insert(0, str(Path(module_path).resolve().parent))
		import prepush_affected_tests as gate
		# The summary holds test names and paths only: changed assertions are
		# listed by file and kind, never with the assertion source text.
		assertions = clean.pop("changed_assertions")
		lines = gate.write_summary(clean).splitlines()
		if clean["ran"]:
			lines += ["", "### Tests and checks run", ""]
			lines += ["- `" + gate._sanitize_name(r) + "`" for r in clean["ran"][:50]]
			if len(clean["ran"]) > 50:
				lines.append("- (" + str(len(clean["ran"]) - 50) + " more)")
		if assertions:
			lines += ["", "### Changed pre-existing assertions", ""]
			lines += ["- `" + gate._sanitize_name(a["file"]) + "` (" + a["kind"] + ")" for a in assertions]
		extra = ["- Mode: `" + gate_mode + "`", "- Repair turn: " + repair]
		if initial and initial != clean["status"]:
			extra.append("- Status before the repair turn: **" + initial + "**")
		if repair.startswith("ran (re-run skipped") or "; re-run skipped" in repair:
			extra.append("- The result above predates the repair turn: the re-run was skipped.")
		lines = lines[:3] + extra + lines[3:]
		text = scrub("\n".join(lines))
		data = text.encode("utf-8")
		if len(data) > SUMMARY_CAP:
			text = data[:SUMMARY_CAP].decode("utf-8", "ignore") + "\n\n(summary truncated)"
		Path(out_path).write_text(text.rstrip("\n") + "\n", encoding="utf-8")
	elif mode == "donecheck":
		acceptance = load(argv[2]).get("acceptance")
		items = acceptance.get("items") if isinstance(acceptance, dict) else None
		count = 0
		for item in items if isinstance(items, list) else []:
			if not isinstance(item, dict) or item.get("status") not in ("unmet", "unmet (passes on base)"):
				continue
			line = re.sub(r"[\x00-\x1f\x7f]", " ", str(item.get("target")))[:300] + ": " + str(item.get("status"))
			print(scrub(neutralise(line)).replace("===", "=" + WORD_JOINER + "=="))
			count += 1
			if count >= 10:
				break
	elif mode == "initial_detail":
		# First-run failure detail (issue #10978): one line
		# "<failures> <ids> <truncated>", then at most 40 lines of the first
		# failure tail (control characters dropped, neutralised, 300 chars).
		failures = entries(load(argv[2]), "failures")
		ids, truncated = [], 0
		for entry in failures:
			test = entry.get("test")
			if not isinstance(test, str) or not test.strip():
				continue
			raw_names = entry.get("names") if isinstance(entry.get("names"), list) else []
			for ident in [test + "::" + n for n in raw_names if isinstance(n, str)] or [test]:
				if len(ids) >= 20:
					truncated = 1
					break
				clean = re.sub(r"[^A-Za-z0-9._/+:-]", "_", ident)
				if len(clean) > 200:
					clean, truncated = clean[:200], 1
				ids.append(clean)
		print(len(failures), ",".join(ids) or "none", truncated)
		tail = next((e["tail"] for e in failures if isinstance(e.get("tail"), str) and e["tail"].strip()), "")
		lines = [re.sub(r"[\x00-\x1f\x7f-\x9f]", "", line)[:300] for line in tail.splitlines()[:40]]
		if lines:
			print(neutralise("\n".join(lines)))
	elif mode == "final_ci_log_tails":
		# Only the failed[i].log_tail blocks of a PR_CHECK_RUNS_CONTEXT file whose
		# head_sha is HEAD; check-run titles and summaries are never read.
		# Every failed check-run on HEAD is read, not only the red final-CI run:
		# the hand-back marker carries no run id to filter details_url on. A test
		# named by another failed check-run is promoted only when the gate sees it
		# fail on HEAD, and the final CI runs the full suite on the merge ref, so
		# it would fail there too.
		# Exit 2: head mismatch, 3: no log tail, 4: unreadable.
		try:
			lines = Path(argv[2]).read_text(encoding="utf-8", errors="replace").splitlines()
		except OSError:
			return 4
		head = next((line.split(":", 1)[1].strip() for line in lines if line.startswith("head_sha:")), "")
		if not re.fullmatch(r"[0-9a-f]{40}", argv[3]) or head != argv[3]:
			return 2
		body, inside = [], False
		for line in lines:
			if re.match(r"(failed|incomplete|no_result)\[[0-9]+\]\.", line):
				inside = bool(re.fullmatch(r"failed\[[0-9]+\]\.log_tail \([0-9]+ chars\):", line))
				continue
			if inside:
				body.append(line)
		text = "\n".join(body).strip()
		if not text:
			return 3
		Path(argv[4]).write_text(text + "\n", encoding="utf-8")
	elif mode == "final_ci_bare_names":
		# Bare failing names (no file) resolve to file::name only when exactly
		# one file under tests/ at HEAD defines them (the rule of
		# workflow_failure_heal.py _heal_test_files_for_names). Rewrites LIST
		# (validated, capped at NAMED_LIMIT) and prints its length.
		failing, list_path, worktree = load(argv[2]), argv[3], argv[4]
		listed = named_list(list_path)
		covered = {t.split("::")[-1] for t in listed if "::" in t}
		whole = {t for t in listed if "::" not in t}
		names = failing.get("names") if isinstance(failing.get("names"), list) else []
		for name in names:
			if len(listed) >= NAMED_LIMIT:
				break
			if not isinstance(name, str) or not re.fullmatch(r"test_[A-Za-z0-9_]{1,160}", name) or name in covered:
				continue
			try:
				proc = subprocess.run(["git", "grep", "-l", "-z", "-E", "^[[:space:]]*def " + name + "\\(", "HEAD", "--", "tests/"],
					cwd=worktree, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False, timeout=60)
			except (OSError, subprocess.SubprocessError):
				continue
			if proc.returncode != 0:
				continue
			found = []
			for raw in proc.stdout.split(b"\0"):
				entry = raw.decode("utf-8", "replace")
				path = entry.split(":", 1)[1] if ":" in entry else entry
				if path and path not in found:
					found.append(path)
			if len(found) != 1:
				continue
			target = found[0] + "::" + name
			if not NAMED_TEST_ID.fullmatch(target) or ".." in target or found[0] in whole or target in listed:
				continue
			listed.append(target)
			covered.add(name)
		Path(list_path).write_text("".join(t + "\n" for t in listed), encoding="utf-8")
		print(len(listed))
	elif mode == "final_ci_named":
		# Scores RESULT against the host-built named LIST through the gate
		# acceptance map and moves a named failure the gate did not count as
		# caused by the change into failures[]: the red final CI on the merge
		# ref shows it must pass. Prints "<state> <named> <failed> <not_run>
		# <promoted>"; state is none, all_passed, failed or incomplete.
		# Optional LOGS (argv[4], the host-parsed final-CI log tails): the
		# lines naming a promoted target go into its tail, capped.
		targets = named_list(argv[3])
		if not targets:
			print("none 0 0 0 0")
			return 0
		result_path = Path(argv[2])
		result = load(argv[2])
		acceptance = result.get("acceptance") if isinstance(result.get("acceptance"), dict) else {}
		failures, inherited = entries(result, "failures"), entries(result, "inherited")
		failed = not_run = promoted = 0
		changed = False
		log_lines = []
		if len(argv) > 4 and argv[4] and not Path(argv[4]).is_symlink():
			try:
				log_lines = Path(argv[4]).read_text(encoding="utf-8", errors="replace").splitlines()
			except OSError:
				log_lines = []
		for target in targets:
			entry = acceptance.get(target)
			head = entry.get("head") if isinstance(entry, dict) else None
			if head == "pass":
				continue
			if head != "fail":
				not_run += 1
				continue
			failed += 1
			path, _sep, name = target.partition("::")
			short = name.split("::")[-1] if name else ""
			present = [e for e in failures if e.get("file") == path]
			if present:
				# Already PR-caused: list this named test on that entry too.
				known = [n for n in (present[0].get("names") or []) if isinstance(n, str)]
				if short and short not in known and len(known) < 20:
					present[0]["names"] = known + [short]
					changed = True
				continue
			moved = [e for e in inherited if e.get("file") == path]
			inherited = [e for e in inherited if e.get("file") != path]
			base = entry.get("base") if entry.get("base") in STATUSES + ("not_run",) else "not_run"
			note = NAMED_NOTE if moved or base == "fail" else NAMED_NOTE_FRESH.format(base)
			# Whole-identifier match: test_a must not pick lines naming test_abc.
			short_re = re.compile(r"(?<![A-Za-z0-9_])" + re.escape(short) + r"(?![A-Za-z0-9_])") if short else None
			# Path boundary: tests/test_a.py must not pick tests/test_a.pyi,
			# xtests/test_a.py or tests/test_a.py.orig; a "/" prefix stays allowed
			# so runner-absolute traceback paths still match.
			path_re = re.compile(r"(?<![A-Za-z0-9_.-])" + re.escape(path) + r"(?![A-Za-z0-9_]|\.[A-Za-z0-9_])")
			excerpt = "\n".join(line for line in log_lines if path_re.search(line) or (short_re and short_re.search(line)))[-NAMED_LOG_CAP:]
			if excerpt:
				note += "\nFinal CI log lines naming this test:\n" + excerpt
			for e in moved or [{"test": path, "names": []}]:
				names = [n for n in (e.get("names") or []) if isinstance(n, str)][:20]
				if short and short not in names:
					names.append(short)
				failures.append({"test": str(e.get("test") or path), "file": path, "names": names, "tail": note})
			promoted += 1
		if (promoted or changed) and result and not result_path.is_symlink():
			result["failures"], result["inherited"] = failures, inherited
			if promoted:
				result["status"] = "fail"
			try:
				result_path.write_text(json.dumps(result) + "\n", encoding="utf-8")
			except OSError:
				promoted = 0
		elif promoted:
			# Write skipped (symlinked or unreadable result.json): nothing persisted.
			promoted = 0
		state = "failed" if failed else ("incomplete" if not_run else "all_passed")
		print(state, len(targets), failed, not_run, promoted)
	elif mode == "result_reason":
		# The top-level reason of a (synthetic) result, e.g. container_oom.
		reason = load(argv[2]).get("reason")
		print(reason if isinstance(reason, str) and re.fullmatch(r"[a-z0-9_]{1,64}", reason) else "none")
	elif mode == "rerun_list":
		# Issue #12947: the run2 list after a timed-out run1 (RESULT OUT): the
		# PR-caused failing files plus every unverified item (timed out or
		# never started, and also the head failures whose verdict never
		# finished: baseline_* and head_rerun_pass), one path per line,
		# deduplicated in order; prints the count. The scoped run2 result
		# replaces the run1 result, so nothing run1 left unresolved may drop out.
		# result.json comes from the container, so any entry that is not a
		# whole test file (lint, registry or command unit such as ruff or
		# prepush_test_command, a tool_unavailable static tool, a check such
		# as plan_units, bad path, malformed entry) fails the whole list and
		# writes nothing: the caller then runs the full selection. Only the
		# assertion_diff hard end is skipped (it runs again in run2).
		result = load(argv[2])
		rerun_path_re = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_./-]{0,1023}$")
		raw_failures = result.get("failures")
		if raw_failures is not None and not isinstance(raw_failures, list):
			return 1
		rerun_items = []
		for entry in raw_failures or []:
			if not isinstance(entry, dict) or entry.get("file") != entry.get("test"):
				return 1
			rerun_items.append(entry.get("file"))
		# Validated like failures: a malformed unverified field fails the list
		# instead of silently dropping unfinished tests from the scoped run2.
		raw_unverified = result.get("unverified")
		if raw_unverified is not None and not isinstance(raw_unverified, list):
			return 1
		# A run1 with not-started units always lists them in unverified; a
		# numeric not_run > 0 without that list contradicts itself: full run2.
		if type(result.get("not_run")) is int and result.get("not_run") > 0 and not isinstance(raw_unverified, list):
			return 1
		for entry in raw_unverified or []:
			if not isinstance(entry, dict):
				return 1
			# assertion_diff runs again in the scoped run2 (same --base, changed
			# files and baseline tree), so its hard end is no unfinished test.
			if entry.get("item") == "assertion_diff" and entry.get("reason") == "hard_end_reached":
				continue
			rerun_items.append(entry.get("item"))
		rerun_out = []
		for value in rerun_items:
			if not isinstance(value, str) or not rerun_path_re.fullmatch(value) or "::" in value:
				return 1
			rerun_parts = value.split("/")
			if any(part in ("", ".", "..") or part.startswith("-") for part in rerun_parts):
				return 1
			# The is_test_file rule of the hook: --tests-only rejects any other line.
			rerun_name = rerun_parts[-1]
			if "node_modules" in rerun_parts or not ("__tests__" in rerun_parts[:-1]
				or (rerun_name.startswith("test_") and rerun_name.endswith(".py")) or rerun_name.endswith("_test.py")
				or (rerun_parts[0] == "tests" and rerun_name.startswith("test_") and rerun_name.endswith(".sh"))
				or re.fullmatch(r".+\.(?:test|spec)\.(?:js|jsx|ts|tsx|mjs|cjs)", rerun_name)):
				return 1
			if value.startswith((".claude/", ".github/ai/", ".git/")):
				return 1
			if value not in rerun_out:
				rerun_out.append(value)
		rerun_text = "".join(value + "\n" for value in rerun_out)
		if not rerun_out or len(rerun_out) > 500 or len(rerun_text.encode("utf-8")) > 262144:
			return 1
		rerun_target = Path(argv[3])
		if rerun_target.is_symlink():
			return 1
		try:
			rerun_target.write_text(rerun_text, encoding="utf-8")
		except OSError:
			return 1
		print(len(rerun_out))
	return 0


sys.exit(main(sys.argv))
'

review_prepush_test_gate_py()
{
	PYTHONDONTWRITEBYTECODE=1 python3 -I -B -c "${REVIEW_PREPUSH_TEST_GATE_PY}" "$@"
}

review_prepush_test_gate_py_module()
{
	PYTHONDONTWRITEBYTECODE=1 python3 -I -B "${rpg_module}" "$@" 2>/dev/null
}

review_prepush_test_gate_mode()
{
	local raw
	raw="$(printf '%s' "${PREPUSH_TEST_GATE_MODE:-repair}" | tr '[:upper:]' '[:lower:]')"
	case "${raw}" in
		off|report|repair) rpg_mode="${raw}" ;;
		*)
			review_prepush_test_gate_log "outcome=mode_invalid fallback=repair"
			rpg_mode="repair"
			;;
	esac
	rpg_timeout="${PREPUSH_TEST_GATE_TIMEOUT_MINUTES:-15}"
	[[ "${rpg_timeout}" =~ ^[0-9]+$ ]] && [ "$((10#${rpg_timeout}))" -ge 1 ] && [ "$((10#${rpg_timeout}))" -le 360 ] || rpg_timeout=15
	# Force base 10: bash arithmetic reads a leading zero (08, 030) as octal.
	rpg_timeout=$((10#${rpg_timeout}))
	if [ "${rpg_timeout}" -gt 53 ]; then
		review_prepush_test_gate_log "outcome=config_invalid name=PREPUSH_TEST_GATE_TIMEOUT_MINUTES clamped=53"
		rpg_timeout=53
	fi
	rpg_large="${PREPUSH_TEST_GATE_LARGE_FILE_TESTS:-50}"
	[[ "${rpg_large}" =~ ^[0-9]+$ ]] && [ "$((10#${rpg_large}))" -ge 1 ] || rpg_large=50
	rpg_shards="${PREPUSH_TEST_GATE_SHARDS:-4}"
	[[ "${rpg_shards}" =~ ^[0-9]+$ ]] && [ "$((10#${rpg_shards}))" -ge 1 ] && [ "$((10#${rpg_shards}))" -le 64 ] || rpg_shards=4
	rpg_large=$((10#${rpg_large})) rpg_shards=$((10#${rpg_shards}))
}

# Absolute support directories only: a relative value (the `scripts`
# default) would resolve inside the tested checkout.
review_prepush_test_gate_abs()
{
	case "${1:-}" in /*) printf '%s\n' "$1" ;; esac
}

# First regular, non-symlink file among the arguments.
review_prepush_test_gate_pick()
{
	local candidate
	for candidate in "$@"; do
		if [ -n "${candidate}" ] && [ -f "${candidate}" ] && [ ! -L "${candidate}" ]; then
			printf '%s\n' "${candidate}"
			return 0
		fi
	done
	return 1
}

# Sets rpg_module, rpg_wrapper, rpg_template from trusted copies only, each
# copied into a private directory outside every tested tree.
review_prepush_test_gate_locate()
{
	local ws="${GITHUB_WORKSPACE:-$PWD}" dir="${rpg_script_dir:-}" found helper
	local copy_dir="${RUNTIME_DIR:-}" sd pd
	sd="$(review_prepush_test_gate_abs "${SUPPORT_SCRIPTS_DIR:-}")"
	pd="$(review_prepush_test_gate_abs "${SUPPORT_PROMPTS_DIR:-}")"
	rpg_module="" rpg_wrapper="" rpg_template=""
	if [ -n "${copy_dir}" ] && [ -d "${copy_dir}" ]; then
		copy_dir="${copy_dir}/prepush_gate_support"
		mkdir -p "${copy_dir}" 2>/dev/null || return 1
	else
		copy_dir="$(mktemp -d "${RUNNER_TEMP:-/tmp}/prepush-gate-support.XXXXXX")" || return 1
	fi
	if found="$(review_prepush_test_gate_pick \
		"${dir:+${dir}/prepush_affected_tests.py}" \
		"${dir:+${dir}/../workflow-templates/.claude/hooks/prepush_affected_tests.py}" \
		"${ws}/.codex-workflow-src/workflow-templates/.claude/hooks/prepush_affected_tests.py" \
		"${ws}/.codex-workflow-src-main/workflow-templates/.claude/hooks/prepush_affected_tests.py")" \
		&& install -m 0644 "${found}" "${copy_dir}/prepush_affected_tests.py"; then
		rpg_module="${copy_dir}/prepush_affected_tests.py"
	fi
	if found="$(review_prepush_test_gate_pick \
		"${sd:+${sd}/prepush_test_gate_run.sh}" \
		"${dir:+${dir}/prepush_test_gate_run.sh}" \
		"${ws}/.codex-workflow-src/scripts/prepush_test_gate_run.sh" \
		"${ws}/.codex-workflow-src-main/scripts/prepush_test_gate_run.sh")" \
		&& install -m 0755 "${found}" "${copy_dir}/prepush_test_gate_run.sh"; then
		rpg_wrapper="${copy_dir}/prepush_test_gate_run.sh"
		# The wrapper snapshots through its sibling review_untrusted_workspace.py.
		if helper="$(review_prepush_test_gate_pick "$(dirname -- "${found}")/review_untrusted_workspace.py" \
			"${sd:+${sd}/review_untrusted_workspace.py}")"; then
			install -m 0644 "${helper}" "${copy_dir}/review_untrusted_workspace.py" || true
		fi
		# Issue #12798: the wrapper prepares follow-class `.claude` live copies
		# in its throwaway PR tree through its sibling sync_claude_live_copies.py
		# (trusted copies only; best effort, a missing copy skips the preparation).
		if helper="$(review_prepush_test_gate_pick "$(dirname -- "${found}")/sync_claude_live_copies.py" \
			"${sd:+${sd}/sync_claude_live_copies.py}")"; then
			install -m 0644 "${helper}" "${copy_dir}/sync_claude_live_copies.py" || true
		fi
	fi
	if found="$(review_prepush_test_gate_pick \
		"${pd:+${pd}/mode-implement-repair-tests.txt}" \
		"${dir:+${dir}/../prompts/mode-implement-repair-tests.txt}" \
		"${ws}/.codex-workflow-src/prompts/mode-implement-repair-tests.txt" \
		"${ws}/.codex-workflow-src-main/prompts/mode-implement-repair-tests.txt")" \
		&& install -m 0644 "${found}" "${copy_dir}/mode-implement-repair-tests.txt"; then
		rpg_template="${copy_dir}/mode-implement-repair-tests.txt"
	fi
	# Attempt journal rules fragment (issue #8428), located like rpg_template.
	rpg_journal_rules=""
	if [ "${PERSIST_JOURNAL_ENABLED:-true}" = "true" ] && found="$(review_prepush_test_gate_pick \
		"${pd:+${pd}/mode-persist-journal-rules.txt}" \
		"${dir:+${dir}/../prompts/mode-persist-journal-rules.txt}" \
		"${ws}/.codex-workflow-src/prompts/mode-persist-journal-rules.txt" \
		"${ws}/.codex-workflow-src-main/prompts/mode-persist-journal-rules.txt")" \
		&& install -m 0644 "${found}" "${copy_dir}/mode-persist-journal-rules.txt"; then
		rpg_journal_rules="${copy_dir}/mode-persist-journal-rules.txt"
	fi
	[ -n "${rpg_module}" ] && [ -n "${rpg_wrapper}" ]
}

rpg_untracked_excludes=(-- . ':!node_modules' ':!.codex-workflow-src' ':!.codex-workflow-src-main')

# Uncommitted change set (tracked edits plus untracked files), one per line.
review_prepush_test_gate_changed()
{
	{
		git diff --name-only HEAD 2>/dev/null
		git ls-files --others --exclude-standard "${rpg_untracked_excludes[@]}" 2>/dev/null
	} | sed '/^$/d' | sort -u
}

# Same list as review_prepush_test_gate_changed, but returns 1 when either git
# read fails, so a git error is never mistaken for "no change" (issue #9519).
review_prepush_test_gate_changed_checked()
{
	local rpg_cc_tracked rpg_cc_untracked
	rpg_cc_tracked="$(git diff --name-only HEAD 2>/dev/null)" || return 1
	rpg_cc_untracked="$(git ls-files --others --exclude-standard "${rpg_untracked_excludes[@]}" 2>/dev/null)" || return 1
	printf '%s\n%s\n' "${rpg_cc_tracked}" "${rpg_cc_untracked}" | sed '/^$/d' | sort -u
}

# Docker image ids and registry references only; anything else is refused.
review_prepush_test_gate_image_ok()
{
	[[ "${1:-}" =~ ^sha256:[0-9a-f]{64}$ ]] || [[ "${1:-}" =~ ^[A-Za-z0-9][A-Za-z0-9._/:@-]{0,254}$ ]]
}

# One wrapper run into $1 (worktree, base, image, venv from rpg_* globals).
review_prepush_test_gate_run_once()
{
	local out="$1"
	local args
	rm -rf -- "${out}"
	mkdir -p "${out}" || return 0
	if [ -z "${rpg_image}" ] || ! review_prepush_test_gate_image_ok "${rpg_image}"; then
		review_prepush_test_gate_py synthetic "${out}/result.json" "${rpg_image_reason:-image_unavailable}"
		return 0
	fi
	args=(--worktree "${rpg_worktree}" --module "${rpg_module}" --image "${rpg_image}" --base "${rpg_base}"
		--out-dir "${out}" --timeout-minutes "${rpg_timeout}" --shards "${rpg_shards}" --large-file-tests "${rpg_large}")
	if [ -n "${rpg_venv:-}" ] && [ -d "${rpg_venv}/bin" ] && [ ! -L "${rpg_venv}" ]; then
		args+=(--venv "${rpg_venv}")
	fi
	# Node dependencies the sandbox prepare installed (the snapshot leaves node_modules out).
	if [ -n "${rpg_node_modules:-}" ] && [ -d "${rpg_node_modules}" ] && [ ! -L "${rpg_node_modules}" ]; then
		args+=(--node-modules "${rpg_node_modules}")
	fi
	# Done-check targets (issue #8427, P3); set only with the repair loop on
	# or by the gate subcommand's pass-through options. The done-check-only
	# path (issue #12098; rpg_donecheck_only=true) runs just those targets.
	if [ -n "${rpg_acceptance_tests:-}" ] && [ "${rpg_donecheck_only:-}" = true ]; then
		args+=(--tests-only "${rpg_acceptance_tests}")
	elif [ -n "${rpg_acceptance_tests:-}" ]; then
		args+=(--tests-file "${rpg_acceptance_tests}")
	fi
	[ -z "${rpg_acceptance_baseline:-}" ] || args+=(--expect-baseline-fail-file "${rpg_acceptance_baseline}")
	bash "${rpg_wrapper}" "${args[@]}" || true
	[ -f "${out}/result.json" ] || review_prepush_test_gate_py synthetic "${out}/result.json" wrapper_no_result
}

# Allow-list: changed files + module selection (affected tests, companions)
# + failing files; .github/workflows/ only with ALLOW_WORKFLOW_EDITS=true.
# PREPUSH_TEST_GATE_FINAL_CI_TESTS_FILE (default empty; set by the final-CI
# repair for its resolver call only, issue #10384) names the host-built
# final-CI test list: a failing file it holds is allowed too.
review_prepush_test_gate_allow_list()
{
	local worktree="$1" changed="$2" result="$3" out="$4" selection named="${PREPUSH_TEST_GATE_FINAL_CI_TESTS_FILE:-}"
	if [ -n "${named}" ] && { [ ! -f "${named}" ] || [ -L "${named}" ]; }; then
		named=""
	fi
	selection="$(mktemp "${RUNTIME_DIR:-${RUNNER_TEMP:-/tmp}}/prepush_gate_selection.XXXXXX")" || return 1
	{
		cat "${changed}"
		if review_prepush_test_gate_py_module select --repo-root "${worktree}" --paths-file "${changed}" --out "${selection}"; then
			review_prepush_test_gate_py allow "${selection}" "${result}" "${named}"
		else
			# No selection: the container's failing files are not trusted.
			printf '{}' > "${selection}"
			review_prepush_test_gate_py allow "${selection}" "${result}" "${named}"
		fi
	} | sed '/^$/d' | sort -u > "${out}"
	rm -f -- "${selection}"
	if [ "${ALLOW_WORKFLOW_EDITS:-false}" != "true" ]; then
		grep -v '^\.github/workflows/' "${out}" > "${out}.tmp" || true
		mv -f "${out}.tmp" "${out}"
	fi
	return 0
}

# Attempt journal blocks of the repair prompt (issue #8428, P1). Only with
# PERSIST_JOURNAL_ENABLED=true (default true, #11298); otherwise prints nothing, so
# the prompt is byte-identical with the switch off. Prints the removed lines
# of `git diff HEAD` for the allow-list files (each line UNTRUSTED_DATA-
# prefixed, at most 4 KiB), the journal rendered for this run's editor prompt
# (${RUNTIME_DIR}/attempt_journal.txt, already fenced; no API call) and the
# trusted rules fragment.
review_prepush_test_gate_journal_blocks()
{
	local allow="$1" rules="$2" path removed rules_body=""
	[ "${PERSIST_JOURNAL_ENABLED:-true}" = "true" ] || return 0
	[ -n "${allow}" ] && [ -f "${allow}" ] || return 0
	git rev-parse --git-dir >/dev/null 2>&1 || return 0
	echo
	echo "=== EDITOR DELETIONS THIS ROUND ==="
	{
		while IFS= read -r path; do
			[ -n "${path}" ] || continue
			git ls-files --error-unmatch -- "${path}" >/dev/null 2>&1 || continue
			removed="$(git diff --src-prefix=a/ --dst-prefix=b/ HEAD -- "${path}" 2>/dev/null | grep -v -e '^--- a/' -e '^--- /dev/null' | grep '^-' || true)"
			[ -n "${removed}" ] || continue
			printf 'UNTRUSTED_DATA: (file) %s\n' "${path}"
			printf '%s\n' "${removed}" | sed 's/^/UNTRUSTED_DATA: /'
		done < "${allow}"
	} | head -c 4096 || true
	echo
	echo "=== END EDITOR DELETIONS THIS ROUND ==="
	if [ -s "${RUNTIME_DIR:-}/attempt_journal.txt" ]; then
		echo
		cat "${RUNTIME_DIR}/attempt_journal.txt"
	fi
	# Body only: the fragment's tier and Role/Goal metadata lines stay out. A
	# file without the marker line counts as absent, so the drop is logged.
	if [ -n "${rules}" ] && [ -f "${rules}" ]; then
		rules_body="$(sed -n '/^=== ATTEMPT JOURNAL REPAIR RULES ===$/,$p' "${rules}" 2>/dev/null || true)"
	fi
	if [ -n "${rules_body}" ]; then
		echo
		printf '%s\n' "${rules_body}"
	else
		echo "PERSIST journal outcome=skipped reason=rules_absent" >&2
	fi
	return 0
}

# Unmet done-check targets of the repair prompt (issue #8427, P3). Only with
# the repair loop on and unmet items in ${RUNTIME_DIR}/acceptance_result.json;
# otherwise prints nothing, so the prompt is byte-identical with the switch off.
review_prepush_test_gate_done_check_block()
{
	local result="${RUNTIME_DIR:-}/acceptance_result.json" lines
	[ "${rpg_persist_on:-false}" = true ] || return 0
	[ -f "${result}" ] && [ ! -L "${result}" ] || return 0
	lines="$(review_prepush_test_gate_py donecheck "${result}" 2>/dev/null)" || lines=""
	[ -n "${lines}" ] || return 0
	echo
	echo "=== BEGIN UNTRUSTED DONE-CHECK STATUS (host-computed; targets are plan text) ==="
	printf '%s\n' "${lines}" | sed 's/^/UNTRUSTED_DATA: /'
	echo "=== END UNTRUSTED DONE-CHECK STATUS ==="
	echo "A \`red-on-base\` target must fail on the merge-base and pass on this change; fix the change, not the test, unless the plan says otherwise."
	return 0
}

review_prepush_test_gate_build_prompt()
{
	local result="$1" out="$2" allow="${3:-}" changed="${4:-}" path
	[ -n "${rpg_template}" ] || return 1
	{
		cat "${rpg_template}"
		echo
		echo "=== CAPTURED TEST FAILURES (UNTRUSTED) ==="
		# Every line is prefixed so test output cannot imitate the trusted
		# section headers below; the END marker closes the untrusted block.
		review_prepush_test_gate_py failures "${result}" | sed 's/^/UNTRUSTED_DATA: /'
		echo "=== END CAPTURED TEST FAILURES (UNTRUSTED) ==="
		if [ -n "${changed}" ] && [ -f "${changed}" ]; then
			echo
			echo "=== CHANGED FILES ==="
			cat "${changed}"
		fi
		if [ -n "${allow}" ] && [ -f "${allow}" ]; then
			echo
			echo "=== EFFECTIVE REPAIR ALLOW-LIST ==="
			cat "${allow}"
			if git rev-parse --git-dir >/dev/null 2>&1; then
				echo
				echo "=== CURRENT DIFF FOR ALLOW-LIST FILES ==="
				while IFS= read -r path; do
					[ -n "${path}" ] || continue
					echo "----- ${path} -----"
					if git ls-files --error-unmatch -- "${path}" >/dev/null 2>&1; then
						git diff HEAD -- "${path}" 2>/dev/null || true
					elif [ -f "${path}" ] && [ ! -L "${path}" ]; then
						git diff --no-index -- /dev/null "${path}" 2>/dev/null || true
					else
						echo "(file not found in working tree)"
					fi
				done < "${allow}"
			fi
		fi
		review_prepush_test_gate_journal_blocks "${allow}" "${rpg_journal_rules:-}"
		review_prepush_test_gate_done_check_block
	} > "${out}"
}

# Restore paths changed since the repair baseline. $1 = strays (paths outside
# the allow-list only) or all (every repair edit).
review_prepush_test_gate_revert()
{
	local which="$1" path baseline_blob current_blob restore_failed=false
	local tracked=() untracked=() restore=() remove=()
	while IFS= read -r -d '' path; do
		[ -n "${path}" ] || continue
		if [ "${which}" = strays ] && grep -Fqx -- "${path}" "${rpg_allow_file}"; then
			continue
		fi
		if git cat-file -e "${rpg_baseline}:${path}" 2>/dev/null; then
			baseline_blob="$(git rev-parse "${rpg_baseline}:${path}" 2>/dev/null)"
		else
			baseline_blob="__MISSING__"
		fi
		if [ -f "${path}" ] || [ -L "${path}" ]; then
			current_blob="$(git hash-object -- "${path}" 2>/dev/null || echo "__MISSING__")"
		else
			current_blob="__MISSING__"
		fi
		[ "${baseline_blob}" = "${current_blob}" ] || tracked+=("${path}")
	done < <({ git diff --name-only -z HEAD 2>/dev/null; git diff --name-only -z HEAD "${rpg_baseline}" 2>/dev/null; } | sort -zu)
	while IFS= read -r -d '' path; do
		[ -n "${path}" ] || continue
		if [ "${which}" = strays ] && grep -Fqx -- "${path}" "${rpg_allow_file}"; then
			continue
		fi
		grep -Fqx -- "${path}" "${rpg_pre_untracked}" || untracked+=("${path}")
	done < <(git ls-files --others --exclude-standard -z "${rpg_untracked_excludes[@]}" 2>/dev/null)
	[ "${#tracked[@]}" -gt 0 ] || [ "${#untracked[@]}" -gt 0 ] || [ "${which}" = all ] || return 1
	for path in "${tracked[@]}"; do
		if git cat-file -e "${rpg_baseline}:${path}" 2>/dev/null; then
			restore+=("${path}")
		else
			remove+=("${path}")
		fi
	done
	[ "${#restore[@]}" -eq 0 ] || git restore --source="${rpg_baseline}" --worktree -- "${restore[@]}" || restore_failed=true
	[ "${#remove[@]}" -eq 0 ] || git rm -r -f -q --ignore-unmatch -- "${remove[@]}" || restore_failed=true
	if [ "${restore_failed}" = true ]; then
		: > "${RUNTIME_DIR}/prepush_gate_restore_failed.flag"
		review_prepush_test_gate_log "outcome=warning reason=restore_failed mode=${which}"
	fi
	for path in "${untracked[@]}"; do
		case "${path}" in
			/*|../*|*/../*|*/..) review_prepush_test_gate_log "outcome=warning reason=unsafe_untracked_path" ;;
			*) rm -rf -- "${path}" ;;
		esac
	done
	if [ "${which}" = all ] && [ -s "${rpg_untracked_backup}" ]; then
		tar -xf "${rpg_untracked_backup}" 2>/dev/null || review_prepush_test_gate_log "outcome=warning reason=untracked_restore_failed"
	fi
	return 0
}

# A tracked symlink the repair editor replaced or retargeted goes back to HEAD.
review_prepush_test_gate_restore_symlinks()
{
	local entry meta path expected bak bak_n=0
	while IFS= read -r -d '' entry; do
		meta="${entry%%$'\t'*}"
		path="${entry#*$'\t'}"
		case "${meta}" in 120000\ *\ 0) ;; *) continue ;; esac
		expected="$(git cat-file -p "HEAD:${path}" 2>/dev/null)" || continue
		if [ -L "${path}" ] && [ "$(readlink -- "${path}")" = "${expected}" ]; then
			continue
		fi
		case "/${path}/" in */../*|*/./*|*/.git/*) continue ;; esac
		bak_n=$((bak_n + 1))
		bak="${RUNTIME_DIR}/prepush_gate_symlink_bak.${bak_n}"
		rm -rf -- "${bak}"
		if [ -e "./${path}" ] || [ -L "./${path}" ]; then
			mv -- "./${path}" "${bak}" 2>/dev/null || continue
		fi
		if GIT_LITERAL_PATHSPECS=1 git checkout HEAD -- "${path}" 2>/dev/null; then
			rm -rf -- "${bak}"
			review_prepush_test_gate_log "outcome=warning reason=symlink_restored"
		else
			mv -- "${bak}" "./${path}" 2>/dev/null || true
			review_prepush_test_gate_log "outcome=warning reason=symlink_restore_failed"
		fi
	done < <(git ls-files -s -z 2>/dev/null)
}

# Sets rpg_diag_paths_out to a bounded, sanitised comma list of $1 (one path
# per line; at most 20 paths of at most 200 characters, each reduced to
# [A-Za-z0-9._/+-]) and rpg_diag_paths_count to the number of paths; sets
# rpg_diag_truncated=1 when a list or a path was cut. Untrusted file names
# therefore cannot add fields, split the line or start a workflow command.
review_prepush_test_gate_diag_paths()
{
	local list="$1" path clean n=0 out=""
	while IFS= read -r path; do
		[ -n "${path}" ] || continue
		n=$((n + 1))
		if [ "${n}" -gt 20 ]; then
			rpg_diag_truncated=1
			continue
		fi
		clean="$(printf '%s' "${path}" | LC_ALL=C tr -c 'A-Za-z0-9._/+-' '_')"
		if [ "${#clean}" -gt 200 ]; then
			clean="${clean:0:200}"
			rpg_diag_truncated=1
		fi
		out="${out:+${out},}${clean}"
	done <<< "${list}"
	rpg_diag_paths_count="${n}"
	rpg_diag_paths_out="${out:-none}"
}

# One PREPUSH_REPAIR_CHANGES line per repair turn in which the editor ran
# (issue #9519): the editor-changed files before the repair and the changed
# files after it (after stray rollback and symlink restore), with the
# pre-repair gate status. A list that could not be read is `unknown`.
# Args: EDITOR_RC BEFORE_OK BEFORE_LIST AFTER_OK AFTER_LIST. No API call.
review_prepush_test_gate_repair_diag()
{
	local editor_rc="$1" before_ok="$2" before_list="$3" after_ok="$4" after_list="$5"
	local before=unknown after=unknown before_paths=unknown after_paths=unknown
	local rpg_diag_truncated=0 rpg_diag_paths_out="" rpg_diag_paths_count=0
	local acceptance="${rpg_persist_state:-none}" extra="${rpg_persist_extra:-0}"
	[[ "${editor_rc}" =~ ^[0-9]+$ ]] || editor_rc=unknown
	case "${acceptance}" in met|unmet|not_run|none) ;; *) acceptance=none ;; esac
	[[ "${extra}" =~ ^[0-9]+$ ]] || extra=0
	if [ "${before_ok}" = true ]; then
		review_prepush_test_gate_diag_paths "${before_list}"
		before="${rpg_diag_paths_count}" before_paths="${rpg_diag_paths_out}"
	fi
	if [ "${after_ok}" = true ]; then
		review_prepush_test_gate_diag_paths "${after_list}"
		after="${rpg_diag_paths_count}" after_paths="${rpg_diag_paths_out}"
	fi
	echo "PREPUSH_REPAIR_CHANGES phase=${rpg_phase:-review} editor_rc=${editor_rc} pre_status=${rpg_pre_repair_status:-unknown} pre_failures=${rpg_pre_repair_failures:-unknown} acceptance=${acceptance} extra_unmet=${extra} before=${before} after=${after} before_paths=${before_paths} after_paths=${after_paths} truncated=${rpg_diag_truncated}" >&2
	return 0
}

# Review-edit guard filter (issue #10978): reads one path per line and prints
# only the paths that are not pipeline artifacts. Keep the pattern aligned
# with the "pipeline artifact" arm of scripts/review_commit_changes.sh
# (tests/test_review_prepush_test_gate.py checks it). That arm covers only
# untracked files; as in that script's staging, a tracked path is source
# when the commit step would commit it: a tracked agents.md,
# unattended_system_instructions.md or ai_pipeline.md (kept by its artifact
# cleanup) and a tracked path under .ai/ or .github/ai/ (staged by its
# `git add -u`, except .ai/.workspace_source_manifest.txt). A tracked
# pre_assembled_static.txt stays an artifact: the commit step restores it to
# HEAD. The review-issue ledger (default .ai/review_issue_ledger/) and the
# round runtime tree (.ai/review_runtime/) stay artifacts even when tracked:
# the ledger is rewritten every pass, so counting it as code would keep the
# guard from ever firing. A REVIEW_LEDGER_PATH override elsewhere is not
# recognised (this helper reads no environment variable). No API call.
review_prepush_test_gate_code_paths()
{
	local cp_path
	while IFS= read -r cp_path; do
		[ -n "${cp_path}" ] || continue
		case "${cp_path}" in
			.ai|.ai/*|.github/ai|.github/ai/*|.github/prompts|.github/prompts/*|.github/scripts|.github/scripts/*|ai-memory|ai-memory/*|.codex-workflow-src|.codex-workflow-src/*|.codex-workflow-src-main|.codex-workflow-src-main/*|node_modules|node_modules/*|*/node_modules|*/node_modules/*|pre_assembled_static.txt|unattended_system_instructions.md|ai_pipeline.md|agents.md)
				case "${cp_path}" in
					unattended_system_instructions.md|ai_pipeline.md|agents.md)
						git ls-files --error-unmatch -- "${cp_path}" >/dev/null 2>&1 || continue
						;;
					.ai/.workspace_source_manifest.txt) continue ;;
					.ai/review_issue_ledger/*|.ai/review_runtime/*) continue ;;
					.ai/*|.github/ai/*)
						git ls-files --error-unmatch -- "${cp_path}" >/dev/null 2>&1 || continue
						;;
					*) continue ;;
				esac
				;;
		esac
		printf '%s\n' "${cp_path}"
	done
	return 0
}

# PREPUSH_TEST_GATE_INITIAL_FAIL_DETAIL (issue #10978): logged before a repair
# turn starts on a failed first run, from that run's result.json: the failure
# count, the failing-test IDs (at most 20, each at most 200 characters of
# [A-Za-z0-9._/+:-]) and at most 40 lines of the first failure's tail, each
# prefixed "  | " so test output cannot start a workflow command or forge a
# log line. Never changes gate state.
review_prepush_test_gate_initial_fail_detail()
{
	local idf_out idf_head idf_failures="" idf_ids="" idf_trunc="" idf_body="" idf_count=0
	if ! idf_out="$(review_prepush_test_gate_py initial_detail "$1" 2>/dev/null)" || [ -z "${idf_out}" ]; then
		review_prepush_test_gate_log "outcome=warning reason=initial_detail_unavailable"
		return 0
	fi
	idf_head="${idf_out%%$'\n'*}"
	read -r idf_failures idf_ids idf_trunc _ <<< "${idf_head}"
	if ! [[ "${idf_failures}" =~ ^[0-9]+$ ]] || ! [[ "${idf_ids}" =~ ^[A-Za-z0-9._/+:,-]+$ ]] || ! [[ "${idf_trunc}" =~ ^[01]$ ]]; then
		review_prepush_test_gate_log "outcome=warning reason=initial_detail_unavailable"
		return 0
	fi
	if [[ "${idf_out}" == *$'\n'* ]]; then
		idf_body="$(head -n 40 <<<"${idf_out#*$'\n'}")"
		idf_count="$(printf '%s\n' "${idf_body}" | awk 'END{print NR}')"
	fi
	echo "PREPUSH_TEST_GATE_INITIAL_FAIL_DETAIL phase=${rpg_phase:-review} failures=${idf_failures} tests=${idf_ids} truncated=${idf_trunc} lines=${idf_count}" >&2
	[ "${idf_count}" -eq 0 ] || printf '%s\n' "${idf_body}" | sed 's/^/  | /' >&2
	return 0
}

# One review editor turn. Sets rpg_repair to ran | skipped (...) | reverted (syntax)
# | reverted (it removed the whole change for lint findings only)
# | reverted (it removed the whole change while no failure was caused by it); the gate re-runs only for ran.
# Logs one outcome=repair_diff line per editor turn.
review_prepush_test_gate_repair()
{
	local result="$1" prompt rc editor editor_timeout validator sd
	local rpg_pre_repair_changed="" rpg_pre_repair_ok=false rpg_pre_repair_status=unknown rpg_pre_repair_failures=unknown
	local rpg_post_repair_changed="" rpg_post_repair_ok=false rpg_pre_repair_line=""
	local repair_changed_before="" repair_changed_after="" repair_diff_paths
	local rpg_review_code="" rpg_review_path rpg_review_kept=false
	local rpg_diag_truncated=0 rpg_diag_paths_out="" rpg_diag_paths_count=0
	sd="$(review_prepush_test_gate_abs "${SUPPORT_SCRIPTS_DIR:-}")"
	editor="$(review_prepush_test_gate_pick "${sd:+${sd}/review_apply_fixes.sh}")" || editor=""
	if [ -z "${editor}" ] || ! grep -qxF '# supports: --repair-turn' "${editor}"; then
		review_prepush_test_gate_log "outcome=repair_skipped reason=editor_hook_missing"
		rpg_repair="skipped (editor hook missing)"
		return 0
	fi
	rpg_allow_file="${RUNTIME_DIR}/prepush_gate_allow_list.txt"
	review_prepush_test_gate_allow_list "${rpg_worktree}" "${rpg_changed_file}" "${result}" "${rpg_allow_file}"
	if [ ! -s "${rpg_allow_file}" ]; then
		review_prepush_test_gate_log "outcome=repair_skipped reason=empty_allow_list"
		rpg_repair="skipped (empty allow-list)"
		return 0
	fi
	# The baseline is the pre-repair tree; HEAD only when nothing tracked
	# differs from it, so a failed stash can never undo the editor's work.
	if ! rpg_baseline="$(git stash create "prepush-gate-repair" 2>/dev/null)"; then
		rpg_baseline=""
	fi
	if [ -z "${rpg_baseline}" ]; then
		if git diff --quiet HEAD -- 2>/dev/null; then
			rpg_baseline="HEAD"
		else
			review_prepush_test_gate_log "outcome=repair_skipped reason=baseline_unavailable"
			rpg_repair="skipped (baseline unavailable)"
			return 0
		fi
	fi
	rpg_pre_untracked="${RUNTIME_DIR}/prepush_gate_pre_untracked.txt"
	rpg_untracked_backup="${RUNTIME_DIR}/prepush_gate_pre_untracked.tar"
	git ls-files --others --exclude-standard "${rpg_untracked_excludes[@]}" 2>/dev/null | sort -u > "${rpg_pre_untracked}"
	rm -f "${rpg_untracked_backup}"
	if [ -s "${rpg_pre_untracked}" ]; then
		git ls-files --others --exclude-standard -z "${rpg_untracked_excludes[@]}" | tar --null -T - -cf "${rpg_untracked_backup}" 2>/dev/null || rm -f "${rpg_untracked_backup}"
	fi
	prompt="${RUNTIME_DIR}/mode-implement-repair-tests.txt"
	review_prepush_test_gate_build_prompt "${result}" "${prompt}" "${rpg_allow_file}" "${rpg_changed_file}" || {
		review_prepush_test_gate_log "outcome=repair_skipped reason=repair_template_absent"
		rpg_repair="skipped (repair template absent)"
		return 0
	}
	editor_timeout=$(( ${rpg_step_budget:-3300} - (SECONDS - ${rpg_started:-${SECONDS}}) - ${rpg_run_wall:-1020} ))
	if [ "${editor_timeout}" -lt 300 ]; then
		review_prepush_test_gate_log "outcome=repair_skipped reason=step_budget"
		rpg_repair="skipped (step time budget)"
		return 0
	fi
	# Pre-repair state for the diagnostic line and the passing-change guard
	# (issue #9519). An unreadable list or status stays unknown, and the guard
	# then never fires (today's behaviour).
	if rpg_pre_repair_changed="$(review_prepush_test_gate_changed_checked)"; then
		rpg_pre_repair_ok=true
	else
		rpg_pre_repair_changed=""
	fi
	if rpg_pre_repair_line="$(review_prepush_test_gate_py status "${result}" 2>/dev/null)"; then
		read -r rpg_pre_repair_status rpg_pre_repair_failures _ <<< "${rpg_pre_repair_line}"
	fi
	case "${rpg_pre_repair_status}" in pass|fail|unverified|skipped) ;; *) rpg_pre_repair_status=unknown ;; esac
	if [ "${rpg_pre_repair_status}" = unknown ] || ! [[ "${rpg_pre_repair_failures}" =~ ^[0-9]+$ ]]; then
		rpg_pre_repair_status=unknown rpg_pre_repair_failures=unknown
	fi
	repair_changed_before="$(review_prepush_test_gate_changed || true)"
	rc=0
	timeout --kill-after=30s "${editor_timeout}" bash "${editor}" --repair-turn "${prompt}" "${RUNTIME_DIR}/prepush_gate_repair_output.txt" || rc=$?
	if review_prepush_test_gate_revert strays; then
		review_prepush_test_gate_log "outcome=warning reason=stray_edits_rolled_back"
	fi
	review_prepush_test_gate_restore_symlinks
	if rpg_post_repair_changed="$(review_prepush_test_gate_changed_checked)"; then
		rpg_post_repair_ok=true
	else
		rpg_post_repair_changed=""
	fi
	review_prepush_test_gate_repair_diag "${rc}" "${rpg_pre_repair_ok}" "${rpg_pre_repair_changed}" \
		"${rpg_post_repair_ok}" "${rpg_post_repair_changed}"
	# One line per editor turn: what the editor left behind (#9519). Paths are
	# untrusted worktree names, so keep [A-Za-z0-9._/-] only and at most 10.
	repair_changed_after="$(review_prepush_test_gate_changed || true)"
	repair_diff_paths="$(head -n 10 <<<"${repair_changed_after}" | tr -cd 'A-Za-z0-9._/\n-' | sed '/^$/d' | paste -sd, - || true)"
	review_prepush_test_gate_log "outcome=repair_diff before=$(printf '%s\n' "${repair_changed_before}" | awk 'NF{n++} END{print n+0}' || true) after=$(printf '%s\n' "${repair_changed_after}" | awk 'NF{n++} END{print n+0}' || true) paths=${repair_diff_paths}"
	if [ "${rc}" -ne 0 ]; then
		# The sandbox writes edits back even after a failed attempt;
		# unvalidated partial edits must not reach "Commit changes".
		review_prepush_test_gate_revert all || true
		review_prepush_test_gate_log "outcome=repair_skipped reason=editor_rc_${rc}"
		rpg_repair="skipped (editor exit ${rc})"
		[ "${rc}" -ne 80 ] || rpg_repair="skipped (Claude capacity wait)"
		return 0
	fi
	validator="$(review_prepush_test_gate_pick "${sd:+${sd}/validate_changed_files_syntax.sh}")" || validator=""
	if [ -z "${validator}" ]; then
		review_prepush_test_gate_log "outcome=warning reason=syntax_validator_missing"
	elif ! CAPTURE_FILE="${RUNTIME_DIR}/prepush_gate_syntax_errors.txt" bash "${validator}" >/dev/null 2>&1; then
		review_prepush_test_gate_revert all || true
		review_prepush_test_gate_log "outcome=repair_reverted reason=syntax"
		rpg_repair="reverted (syntax)"
		return 0
	fi
	# The validator rewrites files in place (strip_full_file_fence on changed
	# YAML/JSON), so re-read the tree for the passing-change guard below; the
	# PREPUSH_REPAIR_CHANGES line above keeps the pre-validator read. A failed
	# read leaves the guard off (issue #9519 fail-safe).
	if [ -n "${validator}" ]; then
		if rpg_post_repair_changed="$(review_prepush_test_gate_changed_checked)"; then
			rpg_post_repair_ok=true
		else
			rpg_post_repair_ok=false rpg_post_repair_changed=""
		fi
	fi
	# A repair that leaves no change at all undid the editor's work instead of
	# fixing it. For lint-only failures that edit usually restores code the PR
	# base already had (PR #8747: three E101 lines a reviewer asked to restore),
	# so dropping it loses the commit every run ("Editor changes lost"). Keep
	# the editor's change and report the findings.
	if [ -z "$(review_prepush_test_gate_changed)" ] && review_prepush_test_gate_py lint_only "${result}"; then
		review_prepush_test_gate_revert all || true
		review_prepush_test_gate_log "outcome=repair_reverted reason=lint_only_change_erased"
		rpg_repair="reverted (it removed the whole change for lint findings only)"
		return 0
	fi
	# Issue #9519 (run 43517436284): with the repair loop on, a repair can run
	# on a result with no PR-caused failure (only an unmet done-check), and a
	# repair that then erases the whole change leaves nothing to commit
	# ("Editor changes lost"). When the pre-repair result passed with zero
	# PR-caused failures, the editor had changes and the tree is now provably
	# clean, keep the editor's change. The pre-repair result stays final, so
	# an unmet done-check is still reported. Any unreadable input falls
	# through to "ran" (today's behaviour). In the repair loop the pre-repair
	# result is the run just before this turn (possibly a re-run after an
	# earlier repair), and "revert all" restores this turn's baseline, the
	# tree that run verified; a result with PR-caused failures never fires.
	if [ "${rpg_pre_repair_ok}" = true ] && [ -n "${rpg_pre_repair_changed}" ] \
		&& [ "${rpg_pre_repair_status}" = pass ] && [ "${rpg_pre_repair_failures}" = 0 ] \
		&& [ "${rpg_post_repair_ok}" = true ] && [ -z "${rpg_post_repair_changed}" ]; then
		review_prepush_test_gate_revert all || true
		review_prepush_test_gate_log "outcome=repair_reverted reason=passing_change_erased"
		# The untracked-file backup is best-effort; when the revert brought
		# nothing back (or the tree cannot be read), say so instead of
		# letting the line above imply the editor's change was restored.
		if ! rpg_post_repair_changed="$(review_prepush_test_gate_changed_checked)" || [ -z "${rpg_post_repair_changed}" ]; then
			review_prepush_test_gate_log "outcome=warning reason=passing_change_restore_empty"
		fi
		rpg_repair="reverted (it removed the whole change while no failure was caused by it)"
		return 0
	fi
	# Issue #10978 (PR #6182, run 48140088572): the repair turn put every code
	# path the review editor changed back to HEAD and left only pipeline
	# artifacts, which the commit step strips, so the round ended as
	# editor_changes_lost. When the result being repaired failed, the editor
	# had at least one non-artifact change and none of those paths is still
	# changed after the repair (read after the validator), restore the
	# pre-repair tree: the review edit is committed and the gate reports the
	# first run's failure. A partial revert, an unreadable list or any status
	# other than fail keeps today's behaviour ("ran").
	if [ "${rpg_pre_repair_ok}" = true ] && [ "${rpg_post_repair_ok}" = true ] && [ "${rpg_pre_repair_status}" = fail ]; then
		rpg_review_code="$(printf '%s\n' "${rpg_pre_repair_changed}" | review_prepush_test_gate_code_paths)"
		while IFS= read -r rpg_review_path; do
			[ -n "${rpg_review_path}" ] || continue
			if grep -Fqx -- "${rpg_review_path}" <<<"${rpg_post_repair_changed}"; then
				rpg_review_kept=true
				break
			fi
		done <<< "${rpg_review_code}"
		if [ -n "${rpg_review_code}" ] && [ "${rpg_review_kept}" = false ]; then
			review_prepush_test_gate_revert all || true
			review_prepush_test_gate_diag_paths "${rpg_review_code}"
			echo "PREPUSH_REPAIR_REVERTED_REVIEW_EDIT phase=${rpg_phase:-review} paths=${rpg_diag_paths_out} count=${rpg_diag_paths_count} truncated=${rpg_diag_truncated}" >&2
			review_prepush_test_gate_log "outcome=repair_reverted reason=repair_reverted_review_edit"
			if ! rpg_post_repair_changed="$(review_prepush_test_gate_changed_checked)" \
				|| [ -z "$(printf '%s\n' "${rpg_post_repair_changed}" | review_prepush_test_gate_code_paths)" ]; then
				# Nothing came back (or the restore cannot be confirmed), e.g.
				# a failed untracked tar restore: flag it as well, so the
				# summary never claims the review edit was kept.
				: > "${RUNTIME_DIR}/prepush_gate_restore_failed.flag"
				review_prepush_test_gate_log "outcome=warning reason=review_edit_restore_empty"
			elif grep -Fvxq -f <(printf '%s\n' "${rpg_post_repair_changed}") <<<"${rpg_review_code}"; then
				# A review code path did not come back: flag it so the summary
				# reads "rollback incomplete".
				: > "${RUNTIME_DIR}/prepush_gate_restore_failed.flag"
				review_prepush_test_gate_log "outcome=warning reason=review_edit_restore_partial"
			fi
			rpg_repair="reverted (it removed the review edit)"
			return 0
		fi
	fi
	rpg_repair="ran"
	return 0
}

# Append the host-written summary to the editor summary (only when non-empty,
# so the post step's no-op and fallback logic is unchanged). The "results:"
# line ends a preceding "PR comment audit:" section for its parser.
review_prepush_test_gate_append_summary()
{
	local summary="$1" target="${EDITOR_SUMMARY_FILE:-}"
	[ -n "${target}" ] && [ -s "${target}" ] && [ ! -L "${target}" ] || return 0
	{
		printf '\n## Pre-push test gate\n\nPre-push test gate results:\n'
		sed '1{/^## Pre-push test gate$/d}' "${summary}"
	} >> "${target}" 2>/dev/null || review_prepush_test_gate_log "outcome=warning reason=summary_append_failed"
}

# Repair loop switch (issue #8427, P3). Sets rpg_persist_on and
# rpg_max_turns; returns 0 only when PERSIST_REPAIR_LOOP_ENABLED=true.
review_prepush_test_gate_persist_enabled()
{
	rpg_persist_on=false
	rpg_max_turns="${PERSIST_REPAIR_MAX_TURNS:-3}"
	if [[ "${rpg_max_turns}" =~ ^[0-9]{1,6}$ ]]; then
		rpg_max_turns=$((10#${rpg_max_turns}))
		[ "${rpg_max_turns}" -ge 1 ] || rpg_max_turns=1
		[ "${rpg_max_turns}" -le 5 ] || rpg_max_turns=5
	else
		rpg_max_turns=3
	fi
	[ "${PERSIST_REPAIR_LOOP_ENABLED:-true}" = true ] || return 1
	rpg_persist_on=true
	return 0
}

# acceptance_check.py from the trusted support directories only.
review_prepush_test_gate_acceptance_helper()
{
	local sd
	sd="$(review_prepush_test_gate_abs "${SUPPORT_SCRIPTS_DIR:-}")"
	review_prepush_test_gate_pick "${sd:+${sd}/acceptance_check.py}" "${rpg_script_dir:+${rpg_script_dir}/acceptance_check.py}"
}

# Done-check targets from ${RUNTIME_DIR}/prepush_gate/acceptance.json (written
# by the "Prepare done-check (repair loop)" step). Sets rpg_acceptance_tests /
# rpg_acceptance_baseline only when the done-check has tests.
review_prepush_test_gate_acceptance_prep()
{
	local dir="${RUNTIME_DIR}/prepush_gate" count
	rpg_acceptance_tests="" rpg_acceptance_baseline=""
	rm -f -- "${dir}/tests.txt" "${dir}/baseline_fail.txt" "${RUNTIME_DIR}/acceptance_result.json"
	rpg_acceptance_helper="$(review_prepush_test_gate_acceptance_helper)" || rpg_acceptance_helper=""
	if [ -z "${rpg_acceptance_helper}" ]; then
		echo "PERSIST repair_loop outcome=skipped reason=helper_absent" >&2
		return 0
	fi
	[ -f "${dir}/acceptance.json" ] && [ ! -L "${dir}/acceptance.json" ] || return 0
	count="$(PYTHONDONTWRITEBYTECODE=1 python3 -I -B "${rpg_acceptance_helper}" gate-files --in "${dir}/acceptance.json" \
		--tests-out "${dir}/tests.txt" --baseline-out "${dir}/baseline_fail.txt" 2>/dev/null)" || count=0
	if [[ "${count}" =~ ^[0-9]+$ ]] && [ "${count}" -gt 0 ]; then
		rpg_acceptance_tests="${dir}/tests.txt"
		[ ! -s "${dir}/baseline_fail.txt" ] || rpg_acceptance_baseline="${dir}/baseline_fail.txt"
	fi
	return 0
}

# Scores RESULT into ${RUNTIME_DIR}/acceptance_result.json; sets
# rpg_persist_state and rpg_persist_extra.
review_prepush_test_gate_acceptance_eval()
{
	local line
	rpg_persist_state=none rpg_persist_extra=0
	[ -n "${rpg_acceptance_tests:-}" ] && [ -n "${rpg_acceptance_helper:-}" ] && [ -f "$1" ] || return 0
	line="$(PYTHONDONTWRITEBYTECODE=1 python3 -I -B "${rpg_acceptance_helper}" gate-result --in "${RUNTIME_DIR}/prepush_gate/acceptance.json" \
		--gate-result "$1" --out "${RUNTIME_DIR}/acceptance_result.json" 2>/dev/null)" || line="none 0"
	read -r rpg_persist_state rpg_persist_extra <<< "${line}"
	case "${rpg_persist_state}" in met|unmet|not_run|none) ;; *) rpg_persist_state=none ;; esac
	[[ "${rpg_persist_extra}" =~ ^[0-9]+$ ]] || rpg_persist_extra=0
	return 0
}

# Repair loop (issue #8427, P3); replaces the single repair only with the
# switch on. Uses review_prepush_test_gate_main's locals (final, pr_caused,
# rpg_run_wall, rpg_started, rpg_step_budget, rpg_editor_reserve) and sums
# its repair and re-run times into main's rpg_repair_secs / rpg_run2_secs
# (via rpg_timing_mark) for the final line.
review_prepush_test_gate_persist_loop()
{
	local turn=0 eff prev_eff="" stop="" last_reason="" run_dir status_line now caused rest
	review_prepush_test_gate_acceptance_eval "${final}"
	eff=$(( ${pr_caused:-0} + rpg_persist_extra ))
	rpg_run_wall=$(( rpg_timeout * 60 + 300 ))
	if [ "${rpg_mode}" != repair ]; then
		stop=report_mode
		[ "${eff}" -le 0 ] || rpg_repair="not run (report mode)"
	fi
	rm -f "${RUNTIME_DIR}/prepush_gate_restore_failed.flag"
	while [ -z "${stop}" ]; do
		if [ "${eff}" -le 0 ]; then
			stop=clean
			[ "${rpg_persist_state}" != met ] || stop=met
		elif [ -n "${prev_eff}" ] && [ "${eff}" -ge "${prev_eff}" ]; then
			stop=no_progress
		elif [ "${turn}" -ge "${rpg_max_turns}" ]; then
			stop=max_turns
		elif [ $(( SECONDS - rpg_started + rpg_editor_reserve + rpg_run_wall )) -gt "${rpg_step_budget}" ]; then
			review_prepush_test_gate_log "outcome=repair_skipped reason=step_budget"
			last_reason="skipped (step time budget)" stop=budget
		fi
		[ -z "${stop}" ] || break
		# Issue #10978: before the first turn on a failed first run (main's
		# `initial`), log what the repair is aiming at.
		if [ "${turn}" -eq 0 ] && [ "${initial:-}" = fail ]; then
			review_prepush_test_gate_initial_fail_detail "${final}"
		fi
		rpg_timing_mark="${SECONDS}"
		review_prepush_test_gate_repair "${final}"
		rpg_repair_secs=$(( ${rpg_repair_secs:-0} + SECONDS - rpg_timing_mark ))
		if [ "${rpg_repair}" != ran ]; then
			last_reason="${rpg_repair}"
			case "${rpg_repair}" in reverted*) stop=reverted ;; *) stop=skipped ;; esac
			break
		fi
		turn=$((turn + 1))
		if [ $(( SECONDS - rpg_started + rpg_run_wall )) -gt "${rpg_step_budget}" ]; then
			review_prepush_test_gate_log "outcome=warning reason=step_budget rerun=skipped"
			last_reason="re-run skipped: step time budget" stop=budget
			break
		fi
		run_dir="${RUNTIME_DIR}/prepush_gate/run$((turn + 1))"
		rpg_timing_mark="${SECONDS}"
		review_prepush_test_gate_run_once "${run_dir}"
		rpg_run2_secs=$(( ${rpg_run2_secs:-0} + SECONDS - rpg_timing_mark ))
		final="${run_dir}/result.json"
		status_line="$(review_prepush_test_gate_py status "${final}")" || status_line="unverified 0 0"
		read -r now caused rest <<< "${status_line}"
		review_prepush_test_gate_acceptance_eval "${final}"
		prev_eff="${eff}"
		eff=$(( ${caused:-0} + rpg_persist_extra ))
	done
	if [ "${turn}" -gt 0 ]; then
		rpg_repair="ran x${turn}"
		[ -z "${last_reason}" ] || rpg_repair="${rpg_repair}; ${last_reason}"
	elif [ -n "${last_reason}" ]; then
		rpg_repair="${last_reason}"
	fi
	status_line="$(review_prepush_test_gate_py status "${final}")" || status_line="unverified 0 0"
	read -r now caused rest <<< "${status_line}"
	echo "PERSIST repair_loop outcome=${now} turns=${turn} stop=${stop} acceptance=${rpg_persist_state}" >&2
	return 0
}

# PREPUSH_TEST_GATE_STEP_MODE=acceptance_fetch ("Prepare done-check (repair
# loop)" step, which has GH_TOKEN): the done-check of the PR's linked issue's
# newest pipeline-authored plan comment into ${RUNTIME_DIR}/prepush_gate/
# acceptance.json. Fail-open; with the switch off no API call, no file.
review_prepush_test_gate_acceptance_fetch_main()
{
	set +eu
	set +o pipefail
	local dir out helper
	rpg_phase=review
	if [ "${PERSIST_REPAIR_LOOP_ENABLED:-true}" != true ]; then
		echo "PERSIST repair_loop outcome=skipped reason=switch_off" >&2
		return 0
	fi
	[ -n "${RUNTIME_DIR:-}" ] && [ -d "${RUNTIME_DIR}" ] || return 0
	dir="${RUNTIME_DIR}/prepush_gate" out="${RUNTIME_DIR}/prepush_gate/acceptance.json"
	mkdir -p "${dir}" 2>/dev/null || return 0
	rm -f -- "${out}"
	helper="$(review_prepush_test_gate_acceptance_helper)" || helper=""
	if [ -z "${helper}" ]; then
		echo "PERSIST acceptance outcome=none reason=helper_absent" >&2
		return 0
	fi
	GH_TOKEN="${GH_TOKEN:-${GH_PAT:-}}" PYTHONDONTWRITEBYTECODE=1 python3 -I -B "${helper}" fetch-plan \
		--repo "${GITHUB_REPOSITORY:-}" --pr "${PR_NUMBER:-}" --head-ref "${HEAD_REF:-${PR_HEAD_REF:-${TARGET_BRANCH:-}}}" \
		--out "${out}" || true
	return 0
}

# Whether the PR carries ai:acceptance-unmet, from the already-fetched PR
# payload (no API call). Sets rpg_label_has=yes|no|unknown. PR_PAYLOAD_FILE is
# the full PR payload (it carries .labels); PR_META_FILE is a projection
# without labels. Regular, non-symlink files only; a file without a labels key
# is unknown.
review_prepush_test_gate_acceptance_label_has()
{
	local labels_src labels
	rpg_label_has=unknown
	for labels_src in "${PR_PAYLOAD_FILE:-}" "${PR_META_FILE:-}"; do
		if [ -n "${labels_src}" ] && [ -f "${labels_src}" ] && [ ! -L "${labels_src}" ] \
			&& labels="$(jq -c 'if type == "object" and has("labels") then [.labels[]?.name] else empty end' "${labels_src}" 2>/dev/null)" && [ -n "${labels}" ]; then
			if jq -e 'index("ai:acceptance-unmet") != null' <<< "${labels}" >/dev/null 2>&1; then rpg_label_has=yes; else rpg_label_has=no; fi
			break
		fi
	done
	return 0
}

# Done-check-only scoring (issue #12098), from review_prepush_test_gate_main on
# a round with no edit (rpg_donecheck_only=true, rpg_donecheck_head = HEAD).
# The baseline is the PR's merge-base with BASE_BRANCH, never the head: with
# the head as baseline every red-on-base target would score "unmet (passes on
# base)" and the label could never be removed. An unresolved merge-base scores
# nothing (the label stays). Fetch failures fail open, as in integration_main.
review_prepush_test_gate_donecheck_run()
{
	local dc_branch="${BASE_BRANCH:-}" dc_base="" dc_scored=false dc_head dc_pr_head="" dc_reason=""
	rpg_persist_state=none
	if [[ "${dc_branch}" =~ ^[A-Za-z0-9._/-]+$ ]] && git check-ref-format --branch "${dc_branch}" >/dev/null 2>&1; then
		git rev-parse --verify --quiet "refs/remotes/origin/${dc_branch}" >/dev/null 2>&1 \
			|| git fetch --no-tags --quiet origin "+refs/heads/${dc_branch}:refs/remotes/origin/${dc_branch}" 2>/dev/null || true
		dc_base="$(git merge-base HEAD "refs/remotes/origin/${dc_branch}" 2>/dev/null || true)"
		# One deepen retry on a shallow clone whose histories do not connect yet (fail-open).
		if [ -z "${dc_base}" ] && [ "$(git rev-parse --is-shallow-repository 2>/dev/null)" = true ]; then
			git fetch --no-tags --quiet --deepen=200 origin "+refs/heads/${dc_branch}:refs/remotes/origin/${dc_branch}" 2>/dev/null || true
			dc_base="$(git merge-base HEAD "refs/remotes/origin/${dc_branch}" 2>/dev/null || true)"
		fi
	fi
	if ! [[ "${dc_base}" =~ ^[0-9a-f]{40}$ ]]; then
		review_prepush_test_gate_log "outcome=donecheck_only state=none reason=merge_base_unresolved"
		return 0
	fi
	rpg_base="${dc_base}"
	review_prepush_test_gate_acceptance_prep
	if [ -z "${rpg_acceptance_tests:-}" ]; then
		review_prepush_test_gate_log "outcome=donecheck_only state=none reason=no_done_check_tests"
		return 0
	fi
	review_prepush_test_gate_run_once "${RUNTIME_DIR}/prepush_gate/donecheck"
	review_prepush_test_gate_acceptance_eval "${RUNTIME_DIR}/prepush_gate/donecheck/result.json"
	dc_head="$(git rev-parse HEAD 2>/dev/null || true)"
	# The PR head the job fetched (PR_PAYLOAD_FILE .head.sha; no API call).
	# When it is known and is not the scored head, the PR has moved on: no
	# output, so the label stays and the queued run for the new head (which
	# still sees the label) scores it. An unknown payload head keeps the local
	# binding only. A push that lands after the payload fetch is not visible
	# here (accepted residual risk, as on the commit path).
	if [ -n "${PR_PAYLOAD_FILE:-}" ] && [ -f "${PR_PAYLOAD_FILE}" ] && [ ! -L "${PR_PAYLOAD_FILE}" ]; then
		dc_pr_head="$(jq -r 'if type == "object" then (.head.sha? // "") else "" end' "${PR_PAYLOAD_FILE}" 2>/dev/null || true)"
	fi
	if [[ "${dc_pr_head}" =~ ^[0-9a-f]{40}$ ]] && [ "${dc_pr_head}" != "${dc_head}" ]; then
		dc_reason=" reason=pr_head_moved"
	fi
	# The output binds the result to the head it scored (plan D4).
	case "${rpg_persist_state}" in
		met|unmet)
			if [ -z "${dc_reason}" ] && [ -f "${RUNTIME_DIR}/acceptance_result.json" ] && [ ! -L "${RUNTIME_DIR}/acceptance_result.json" ] \
				&& [[ "${dc_head}" =~ ^[0-9a-f]{40}$ ]] && [ "${dc_head}" = "${rpg_donecheck_head:-}" ] \
				&& [ -n "${GITHUB_OUTPUT:-}" ] && printf 'acceptance_scored=true\n' >> "${GITHUB_OUTPUT}" 2>/dev/null; then
				dc_scored=true
			fi
			;;
	esac
	review_prepush_test_gate_log "outcome=donecheck_only state=${rpg_persist_state} scored=${dc_scored}${dc_reason}"
	return 0
}

# PREPUSH_TEST_GATE_STEP_MODE=acceptance_label ("Sync done-check label" step,
# after a commit, or after a done-check-only scoring on a round with no edit,
# issue #12098): ai:acceptance-unmet follows acceptance_result.json's state.
# Only met and unmet act; never deletes when the PR's labels are unknown. One
# write normally; only after a failed labels POST does it add one label create
# (ensure_label_exists) and one retry POST.
review_prepush_test_gate_acceptance_label_main()
{
	set +eu
	set +o pipefail
	local result state has=unknown outcome=unchanged reason=no_change sd
	rpg_phase=review
	[ "${PERSIST_REPAIR_LOOP_ENABLED:-true}" = true ] || return 0
	result="${RUNTIME_DIR:-}/acceptance_result.json"
	if [ -z "${RUNTIME_DIR:-}" ] || [ ! -f "${result}" ] || [ -L "${result}" ]; then
		echo "PERSIST acceptance_label outcome=skipped reason=no_result" >&2
		return 0
	fi
	state="$(jq -r '.state // empty' "${result}" 2>/dev/null)" || state=""
	case "${state}" in
		met|unmet) ;;
		*) echo "PERSIST acceptance_label outcome=skipped reason=state_not_scored" >&2; return 0 ;;
	esac
	if ! [[ "${PR_NUMBER:-}" =~ ^[0-9]+$ ]] || ! [[ "${GITHUB_REPOSITORY:-}" =~ ^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$ ]]; then
		echo "PERSIST acceptance_label outcome=skipped reason=invalid_target" >&2
		return 0
	fi
	# Labels from the PR payload (review_prepush_test_gate_acceptance_label_has).
	review_prepush_test_gate_acceptance_label_has
	has="${rpg_label_has}"
	sd="$(review_prepush_test_gate_abs "${SUPPORT_SCRIPTS_DIR:-}")"
	if [ -n "${sd}" ] && [ -f "${sd}/gh_helpers.sh" ]; then
		# shellcheck source=/dev/null
		source "${sd}/gh_helpers.sh" 2>/dev/null || true
	fi
	type gh_retry >/dev/null 2>&1 || gh_retry() { "$@"; }
	if [ "${state}" = met ] && [ "${has}" = yes ]; then
		reason=met
		if gh_retry gh api -X DELETE "repos/${GITHUB_REPOSITORY}/issues/${PR_NUMBER}/labels/ai%3Aacceptance-unmet" >/dev/null 2>&1; then outcome=removed; else outcome=error; fi
	elif [ "${state}" = unmet ] && [ "${has}" != yes ]; then
		reason="unmet_labels_${has}"
		if [ -n "${sd}" ] && [ -f "${sd}/label_helpers.sh" ]; then
			# shellcheck source=/dev/null
			source "${sd}/label_helpers.sh" 2>/dev/null || true
		fi
		# POST first (one write); create the catalog label and retry only on failure.
		if gh_retry gh api -X POST "repos/${GITHUB_REPOSITORY}/issues/${PR_NUMBER}/labels" -f 'labels[]=ai:acceptance-unmet' >/dev/null 2>&1; then
			outcome=added
		elif type ensure_label_exists >/dev/null 2>&1 && ensure_label_exists "ai:acceptance-unmet" "${GITHUB_REPOSITORY}" >/dev/null 2>&1 \
			&& gh_retry gh api -X POST "repos/${GITHUB_REPOSITORY}/issues/${PR_NUMBER}/labels" -f 'labels[]=ai:acceptance-unmet' >/dev/null 2>&1; then
			outcome=added
		else
			outcome=error
		fi
	fi
	echo "PERSIST acceptance_label outcome=${outcome} reason=${reason}" >&2
	return 0
}

review_prepush_test_gate_main()
{
	set +eu
	set +o pipefail
	local final initial pr_caused inherited status_line run1 run2 summary root rpg_final_reason=""
	local rpg_gate_counts rpg_count_selected rpg_count_ran rpg_count_not_run
	local rpg_started="${SECONDS}" rpg_step_budget=3300 rpg_editor_reserve=900 rpg_run_wall
	local rpg_run1_secs=0 rpg_repair_secs=0 rpg_run2_secs=0 rpg_timing_mark=0
	local rpg_rerun_scope=full rpg_rerun_listed=0 rpg_rerun_list="" rpg_run1_counts rpg_run1_not_run rpg_summary_repair
	rpg_phase=review
	rpg_repair="not needed"
	review_prepush_test_gate_mode
	if [ "${rpg_mode}" = off ]; then
		review_prepush_test_gate_log "outcome=skipped reason=mode_off"
		return 0
	fi
	if [ -z "${RUNTIME_DIR:-}" ] || [ ! -d "${RUNTIME_DIR}" ]; then
		review_prepush_test_gate_log "outcome=skipped reason=runtime_dir_missing"
		return 0
	fi
	if [ "${AUTOFIX_PARTIAL_FINALIZE_REQUESTED:-false}" = "true" ]; then
		review_prepush_test_gate_log "outcome=skipped reason=partial_finalize"
		return 0
	fi
	if ! review_prepush_test_gate_locate; then
		review_prepush_test_gate_log "outcome=skipped reason=module_absent"
		return 0
	fi
	if [ "${rpg_mode}" = repair ] && [ -z "${rpg_template}" ]; then
		review_prepush_test_gate_log "outcome=mode_report reason=repair_template_absent"
		rpg_mode="report"
	fi
	cd "${WORKSPACE_PATH:-${GITHUB_WORKSPACE:-$PWD}}" 2>/dev/null || return 0
	rpg_worktree="$(git rev-parse --show-toplevel 2>/dev/null)" || rpg_worktree=""
	rpg_base="$(git rev-parse HEAD 2>/dev/null)" || rpg_base=""
	if [ -z "${rpg_worktree}" ] || ! [[ "${rpg_base}" =~ ^[0-9a-f]{40}$ ]]; then
		review_prepush_test_gate_log "outcome=skipped reason=no_git_checkout"
		return 0
	fi
	cd "${rpg_worktree}" || return 0
	rpg_changed_file="${RUNTIME_DIR}/prepush_gate_changed.txt"
	review_prepush_test_gate_changed > "${rpg_changed_file}"
	rpg_donecheck_only="" rpg_donecheck_head=""
	if [ ! -s "${rpg_changed_file}" ]; then
		# Issue #12098: a round with no edit on a PR that carries
		# ai:acceptance-unmet scores only the done-check (see the header).
		if review_prepush_test_gate_persist_enabled && review_prepush_test_gate_acceptance_label_has \
			&& [ "${rpg_label_has}" = yes ] && [ -f "${RUNTIME_DIR}/prepush_gate/acceptance.json" ] \
			&& [ ! -L "${RUNTIME_DIR}/prepush_gate/acceptance.json" ]; then
			rpg_donecheck_only=true rpg_donecheck_head="${rpg_base}"
		else
			review_prepush_test_gate_log "outcome=skipped reason=no_changes"
			return 0
		fi
	fi
	rpg_image="" rpg_image_reason="review_image_unavailable" rpg_venv="" rpg_node_modules=""
	root="${REVIEW_SANDBOX_ROOT:-}"
	if [ -n "${root}" ] && [ -f "${root}/image" ] && [ ! -L "${root}/image" ]; then
		rpg_image="$(head -n 1 "${root}/image" 2>/dev/null | tr -d '[:space:]')"
		review_prepush_test_gate_image_ok "${rpg_image}" || rpg_image=""
	fi
	if [ -n "${root}" ] && [ -d "${root}/source/.review-venv/bin" ] && [ ! -L "${root}/source/.review-venv" ]; then
		rpg_venv="${root}/source/.review-venv"
	elif [ -n "${root}" ]; then
		review_prepush_test_gate_log "outcome=warning reason=venv_absent"
	fi
	if [ -n "${root}" ] && [ -d "${root}/source/node_modules" ] && [ ! -L "${root}/source/node_modules" ]; then
		rpg_node_modules="${root}/source/node_modules"
	fi
	# One run (timeout + 300 s: the wrapper's 240 s wall past the budget, which
	# covers the 90 s baseline floor and start-up, plus 60 s; issue #11785)
	# must still fit what is left of the step budget.
	local fit_minutes=$(( (rpg_step_budget - (SECONDS - rpg_started) - 300) / 60 ))
	if [ "${fit_minutes}" -lt 1 ]; then
		review_prepush_test_gate_log "outcome=skipped reason=step_budget"
		rpg_image="" rpg_image_reason="step_budget"
	elif [ "${rpg_timeout}" -gt "${fit_minutes}" ]; then
		review_prepush_test_gate_log "outcome=warning reason=step_budget timeout_clamped=${fit_minutes}"
		rpg_timeout="${fit_minutes}"
	fi
	if [ "${rpg_donecheck_only}" = true ]; then
		review_prepush_test_gate_donecheck_run
		rpg_donecheck_only=""
		return 0
	fi
	run1="${RUNTIME_DIR}/prepush_gate/run1"
	rpg_acceptance_tests="" rpg_acceptance_baseline="" rpg_acceptance_helper=""
	if review_prepush_test_gate_persist_enabled; then
		review_prepush_test_gate_acceptance_prep
	fi
	rpg_timing_mark="${SECONDS}"
	review_prepush_test_gate_run_once "${run1}"
	rpg_run1_secs=$(( SECONDS - rpg_timing_mark ))
	final="${run1}/result.json"
	status_line="$(review_prepush_test_gate_py status "${final}")" || status_line="unverified 0 0"
	read -r initial pr_caused inherited <<< "${status_line}"
	if [ "${rpg_persist_on}" = true ]; then
		review_prepush_test_gate_persist_loop
	fi
	if [ "${rpg_persist_on}" != true ] && [ "${initial}" = fail ] && [ "${pr_caused:-0}" -gt 0 ] 2>/dev/null; then
		rpg_run_wall=$(( rpg_timeout * 60 + 300 ))
		if [ "${rpg_mode}" = repair ] && [ $(( SECONDS - rpg_started + rpg_editor_reserve + rpg_run_wall )) -gt "${rpg_step_budget}" ]; then
			review_prepush_test_gate_log "outcome=repair_skipped reason=step_budget"
			rpg_repair="skipped (step time budget)"
		elif [ "${rpg_mode}" = repair ]; then
			rm -f "${RUNTIME_DIR}/prepush_gate_restore_failed.flag"
			# Issue #10978: what the repair turn is aiming at, from run 1.
			review_prepush_test_gate_initial_fail_detail "${run1}/result.json"
			rpg_timing_mark="${SECONDS}"
			review_prepush_test_gate_repair "${final}"
			rpg_repair_secs=$(( SECONDS - rpg_timing_mark ))
			if [ "${rpg_repair}" = ran ] && [ $(( SECONDS - rpg_started + rpg_run_wall )) -gt "${rpg_step_budget}" ]; then
				review_prepush_test_gate_log "outcome=warning reason=step_budget rerun=skipped"
				rpg_repair="ran (re-run skipped: step time budget)"
			elif [ "${rpg_repair}" = ran ]; then
				run2="${RUNTIME_DIR}/prepush_gate/run2"
				# Issue #12947: after a run1 that hit its timeout (numeric
				# not_run > 0, or run1_secs >= timeout), run2 runs only run1's
				# PR-caused failing files and its not-finished tests (wrapper
				# --tests-only through rpg_acceptance_tests/rpg_donecheck_only).
				# Unknown counts, an unbuildable or empty list, or a run1 that
				# finished in time keep the full run2. The list lives outside
				# run2/ (run_once empties that directory).
				rpg_rerun_scope=full rpg_rerun_listed=0 rpg_rerun_list="${RUNTIME_DIR}/prepush_gate/run2_tests.txt"
				rm -f -- "${rpg_rerun_list}"
				rpg_run1_counts="$(review_prepush_test_gate_py gate_counts "${run1}/result.json")" || rpg_run1_counts=""
				[[ "${rpg_run1_counts}" =~ ^[0-9]+\ [0-9]+\ ([0-9]+|unknown)$ ]] || rpg_run1_counts="unknown unknown unknown"
				rpg_run1_not_run="${rpg_run1_counts##* }"
				if [[ "${rpg_run1_not_run}" =~ ^[0-9]+$ ]] && { [[ "${rpg_run1_not_run}" =~ ^[1-9] ]] || [ "${rpg_run1_secs}" -ge $(( rpg_timeout * 60 )) ]; } \
					&& [ -z "${rpg_acceptance_tests:-}" ] && [ -z "${rpg_acceptance_baseline:-}" ]; then
					rpg_rerun_listed="$(review_prepush_test_gate_py rerun_list "${run1}/result.json" "${rpg_rerun_list}")" || rpg_rerun_listed=""
					if [[ "${rpg_rerun_listed}" =~ ^[1-9][0-9]{0,2}$ ]] && [ -f "${rpg_rerun_list}" ] && [ ! -L "${rpg_rerun_list}" ]; then
						rpg_rerun_scope=failed_and_not_run
					else
						rpg_rerun_listed=0
					fi
				fi
				[ "${rpg_rerun_scope}" = failed_and_not_run ] || rm -f -- "${rpg_rerun_list}"
				review_prepush_test_gate_log "outcome=rerun_scope rerun_scope=${rpg_rerun_scope} listed=${rpg_rerun_listed}"
				if [ "${rpg_rerun_scope}" = failed_and_not_run ]; then
					rpg_acceptance_tests="${rpg_rerun_list}" rpg_donecheck_only=true
				fi
				rpg_timing_mark="${SECONDS}"
				review_prepush_test_gate_run_once "${run2}"
				if [ "${rpg_rerun_scope}" = failed_and_not_run ]; then
					rpg_acceptance_tests="" rpg_donecheck_only=""
				fi
				rpg_run2_secs=$(( SECONDS - rpg_timing_mark ))
				final="${run2}/result.json"
			fi
		else
			rpg_repair="not run (report mode)"
		fi
	fi
	if [ -f "${RUNTIME_DIR}/prepush_gate_restore_failed.flag" ]; then
		rpg_repair="${rpg_repair}; rollback incomplete"
	fi
	summary="${RUNTIME_DIR}/prepush_test_gate_summary.md"
	# Issue #12947: a scoped run2 says so in the summary only ("Repair turn:"
	# line); the final line's repair= field keeps rpg_repair unchanged.
	rpg_summary_repair="${rpg_repair}"
	[ "${rpg_rerun_scope}" != failed_and_not_run ] || rpg_summary_repair="${rpg_repair}; re-run scoped to the first run's failed and unfinished tests (${rpg_rerun_listed} listed)"
	if ! review_prepush_test_gate_py summary "${final}" "${rpg_module}" "${summary}" "${rpg_mode}" "${rpg_summary_repair}" "${initial}"; then
		rm -f "${summary}"
		review_prepush_test_gate_log "outcome=warning reason=summary_failed"
	else
		review_prepush_test_gate_append_summary "${summary}"
		if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
			cat "${summary}" >> "${GITHUB_STEP_SUMMARY}" 2>/dev/null || true
		fi
	fi
	status_line="$(review_prepush_test_gate_py status "${final}")" || status_line="unverified 0 0"
	# selected / ran / not_run from the final result.json (issue #11935),
	# read before `final` is overwritten with the status below.
	rpg_gate_counts="$(review_prepush_test_gate_py gate_counts "${final}")" || rpg_gate_counts=""
	[[ "${rpg_gate_counts}" =~ ^[0-9]+\ [0-9]+\ ([0-9]+|unknown)$ ]] || rpg_gate_counts="unknown unknown unknown"
	read -r rpg_count_selected rpg_count_ran rpg_count_not_run <<< "${rpg_gate_counts}"
	read -r final pr_caused inherited <<< "${status_line}"
	# Issue #10978: when the review-edit guard fired, the final line also
	# carries reason=repair_reverted_review_edit (appended; fields unchanged).
	case "${rpg_repair}" in
		*"reverted (it removed the review edit)"*) rpg_final_reason=" reason=repair_reverted_review_edit" ;;
	esac
	review_prepush_test_gate_log "outcome=${final} initial=${initial} failures=${pr_caused} inherited=${inherited} mode=${rpg_mode} repair=$(printf '%s' "${rpg_repair}" | tr ' ()' '_  ' | tr -d ' ')${rpg_final_reason} selected=${rpg_count_selected} ran=${rpg_count_ran} not_run=${rpg_count_not_run} elapsed_secs=$(( SECONDS - rpg_started )) run1_secs=${rpg_run1_secs} repair_secs=${rpg_repair_secs} run2_secs=${rpg_run2_secs} timeout_secs=$(( rpg_timeout * 60 ))"
	return 0
}

# Final-CI named tests (issue #10384): prints the path of a non-empty
# `path[::name]` list of the tests the red final CI named for the approved
# head, or nothing (the gate then runs as before). Source: the failed[i].log_tail
# blocks of PR_CHECK_RUNS_CONTEXT_FILE ("Collect PR check-run failures"; no API
# call), bound to the head by its head_sha line, parsed with
# workflow_failure_heal.py `heal-scope failing-tests` and `reproduction-tests`
# from a trusted support directory; bare names resolve only to a unique
# definition under tests/ at HEAD. Logs counts and fixed tokens only.
# Args: GATE_DIR SUPPORT_SCRIPTS_DIR.
review_prepush_test_gate_final_ci_named_tests()
{
	local nt_dir="$1" nt_sd="$2" nt_ctx="${PR_CHECK_RUNS_CONTEXT_FILE:-}" nt_rc=0 nt_detail="" nt_count="" nt_helper=""
	local nt_logs="${nt_dir}/final_ci_logs.txt" nt_failing="${nt_dir}/final_ci_failing.json" nt_list="${nt_dir}/final_ci_tests.txt"
	rm -f -- "${nt_logs}" "${nt_failing}" "${nt_list}"
	if [ -z "${nt_ctx}" ] || [ ! -f "${nt_ctx}" ] || [ -L "${nt_ctx}" ] || [ ! -s "${nt_ctx}" ]; then
		nt_detail=no_context
	else
		review_prepush_test_gate_py final_ci_log_tails "${nt_ctx}" "${rpg_final_ci_from:-}" "${nt_logs}" 2>/dev/null || nt_rc=$?
		case "${nt_rc}" in
			0) ;;
			2) nt_detail=head_mismatch ;;
			3) nt_detail=no_log_tail ;;
			*) nt_detail=helper_failed ;;
		esac
	fi
	if [ -z "${nt_detail}" ]; then
		nt_helper="$(review_prepush_test_gate_pick "${nt_sd:+${nt_sd}/workflow_failure_heal.py}" \
			"${rpg_script_dir:+${rpg_script_dir}/workflow_failure_heal.py}")" || nt_helper=""
		if [ -z "${nt_helper}" ] \
			|| ! PYTHONDONTWRITEBYTECODE=1 python3 -I -B "${nt_helper}" heal-scope failing-tests --log-files "${nt_logs}" > "${nt_failing}" 2>/dev/null \
			|| ! PYTHONDONTWRITEBYTECODE=1 python3 -I -B "${nt_helper}" reproduction-tests --failing-tests-json "${nt_failing}" --out "${nt_list}" >/dev/null 2>&1 \
			|| [ ! -f "${nt_list}" ]; then
			nt_detail=helper_failed
		else
			nt_count="$(review_prepush_test_gate_py final_ci_bare_names "${nt_failing}" "${nt_list}" "${rpg_worktree}" 2>/dev/null)" || nt_count=""
			if ! [[ "${nt_count}" =~ ^[0-9]+$ ]]; then
				nt_detail=helper_failed
			elif [ "${nt_count}" -eq 0 ]; then
				nt_detail=no_tests
			fi
		fi
	fi
	if [ -n "${nt_detail}" ]; then
		rm -f -- "${nt_list}"
		review_prepush_test_gate_log "outcome=warning reason=final_ci_tests_unavailable detail=${nt_detail}"
		echo "::warning::PREPUSH_TEST_GATE final-CI repair could not read the tests the final CI named (${nt_detail}); the gate runs its own selection only." >&2
		return 0
	fi
	review_prepush_test_gate_log "outcome=final_ci_tests named=${nt_count}"
	printf '%s\n' "${nt_list}"
	return 0
}

# Scores one final-CI gate result against the named list and promotes named
# failures into failures[] (issue #10384). Logs one outcome=final_ci_named
# line when the list is non-empty. Prints "<state> <promoted>".
# Args: RESULT NAMED_LIST (empty: "none 0") [LOGS: parsed final-CI log tails].
review_prepush_test_gate_final_ci_score()
{
	local sc_line="" sc_state sc_named sc_failed sc_not_run sc_promoted
	if [ -z "${2:-}" ]; then
		echo "none 0"
		return 0
	fi
	sc_line="$(review_prepush_test_gate_py final_ci_named "$1" "$2" "${3:-}" 2>/dev/null)" || sc_line=""
	read -r sc_state sc_named sc_failed sc_not_run sc_promoted <<< "${sc_line:-incomplete 0 0 0 0}"
	case "${sc_state}" in none|all_passed|failed|incomplete) ;; *) sc_state=incomplete ;; esac
	[[ "${sc_named}" =~ ^[0-9]+$ ]] || sc_named=0
	[[ "${sc_failed}" =~ ^[0-9]+$ ]] || sc_failed=0
	[[ "${sc_not_run}" =~ ^[0-9]+$ ]] || sc_not_run=0
	[[ "${sc_promoted}" =~ ^[0-9]+$ ]] || sc_promoted=0
	review_prepush_test_gate_log "outcome=final_ci_named named=${sc_named} failed=${sc_failed} not_run=${sc_not_run} promoted=${sc_promoted}"
	echo "${sc_state} ${sc_promoted}"
	return 0
}

# Issue #12882: prints the reason the test container of named1 or run1 (under
# GATE_DIR) was killed (container_oom, container_rc_137 or
# container_survived) and returns 0; returns 1 when neither was killed. When
# named1 has a result and was not killed, run1 is not checked: named1 is the
# run that had to run the named tests.
review_prepush_test_gate_final_ci_infra_reason()
{
	local infra_dir="$1" infra_run infra_found
	for infra_run in named1 run1; do
		[ -f "${infra_dir}/${infra_run}/result.json" ] || continue
		infra_found="$(review_prepush_test_gate_py result_reason "${infra_dir}/${infra_run}/result.json" 2>/dev/null)" || infra_found=""
		case "${infra_found}" in
			container_oom|container_rc_137|container_survived)
				echo "${infra_found}"
				return 0
				;;
		esac
		# named1 ran the named tests without being killed: a later kill of
		# run1 is not why a named test did not run.
		[ "${infra_run}" != named1 ] || return 1
	done
	return 1
}

# Issue #12882: prints absent when PR_ISSUE_COMMENTS_FILE is readable and
# holds no ai:final-ci-repair:v1 repair=infrastructure marker for <head> (any
# author: a forged one only makes the attempt count), else present (also
# for an unreadable file or invalid input, which fails safe).
review_prepush_test_gate_final_ci_infra_marker()
{
	local infra_head="$1" infra_out=""
	if ! [[ "${PR_NUMBER:-}" =~ ^[1-9][0-9]*$ ]] || ! [[ "${infra_head}" =~ ^[0-9a-f]{40}$ ]] || ! [ -r "${PR_ISSUE_COMMENTS_FILE:-}" ]; then
		echo present
		return 0
	fi
	infra_out="$(jq -r --arg m "<!-- ai:final-ci-repair:v1 pr=${PR_NUMBER} from=${infra_head} repair=infrastructure " \
		'if type == "array" then (if any(.[]? | objects; (.body // "") | tostring | contains($m)) then "present" else "absent" end) else "present" end' \
		"${PR_ISSUE_COMMENTS_FILE}" 2>/dev/null)" || infra_out=""
	if [ "${infra_out}" = absent ]; then
		echo absent
	else
		echo present
	fi
	return 0
}

# Integration mode (#8210): see the header. Always returns 0.
review_prepush_test_gate_integration_main()
{
	set +eu
	set +o pipefail
	local branch="${TARGET_BRANCH:-}" base_branch="${BASE_BRANCH:-}" base="" sd resolver
	local gate_dir root="" image="" prep_env="" venv_args=() status_line status="" pr_caused=0 inherited=0 repair="not needed" rc=0
	# Final-CI named tests (issue #10384): list, --tests-file args, run1 values.
	local named_tests="" named_args=() named_score="" named_promoted=0 gate_status1="" named_state1=none named_state2=none
	# Named tests first (issue #12882): named1's state, the resolver input and
	# whether the wider selection runs.
	local named_first_state=none resolver_input="" wider_run=true rerun_wider=true infra_reason=""
	# named2's own named state (issue #12882): a killed run2 cannot undo it.
	local named2_settled_state=none
	# The step has timeout-minutes 120; keep 300 s for the push and summary.
	local step_started="${SECONDS}" step_budget=6900 left
	rpg_phase=integration
	if [ "${FINAL_CI_REPAIR:-false}" = "true" ] && ! [[ "${branch}" =~ ^orchestrator/project- ]] \
		&& [[ "${branch}" =~ ^[A-Za-z0-9._/-]+$ ]]; then
		# Final-CI repair (see the header): the reviewer/editor steps keep
		# running unless the gate reproduces a failure the head caused.
		rpg_final_ci=true
	elif [ "${POST_SYNC_TEST_REPAIR:-false}" != "true" ] || ! [[ "${branch}" =~ ^orchestrator/project-[1-9][0-9]*$ ]]; then
		review_prepush_test_gate_log "outcome=skipped reason=not_requested"
		return 0
	fi
	# First, so the reviewer/editor steps skip even when the gate cannot run.
	if [ -n "${GITHUB_ENV:-}" ] && [ "${rpg_final_ci}" != true ]; then
		echo "INTEGRATION_TEST_REPAIR_ACTIVE=true" >> "${GITHUB_ENV}"
	fi
	review_prepush_test_gate_mode
	if [ "${rpg_mode}" = off ]; then
		review_prepush_test_gate_log "outcome=skipped reason=mode_off"
		return 0
	fi
	if [ "${AUTOFIX_PRE_REVIEW_RESOLVE:-false}" = "true" ] || [ "${MERGE_CONFLICT:-false}" = "true" ]; then
		review_prepush_test_gate_log "outcome=skipped reason=conflict_path"
		return 0
	fi
	if [ -z "${RUNTIME_DIR:-}" ] || [ ! -d "${RUNTIME_DIR}" ]; then
		review_prepush_test_gate_log "outcome=skipped reason=runtime_dir_missing"
		return 0
	fi
	cd "${WORKSPACE_PATH:-${GITHUB_WORKSPACE:-$PWD}}" 2>/dev/null || return 0
	rpg_worktree="$(git rev-parse --show-toplevel 2>/dev/null)" || rpg_worktree=""
	[ -n "${rpg_worktree}" ] && cd "${rpg_worktree}" || { review_prepush_test_gate_log "outcome=skipped reason=no_git_checkout"; return 0; }
	if [ "${rpg_final_ci}" = true ]; then
		# Repair only the head the gate selected (the approved head).
		rpg_final_ci_from="$(git rev-parse HEAD 2>/dev/null || true)"
		if ! [[ "${rpg_final_ci_from}" =~ ^[0-9a-f]{40}$ ]] || [ "${rpg_final_ci_from}" != "${FINAL_CI_REPAIR_FROM_SHA:-}" ]; then
			rpg_final_ci_reason=head_moved
			review_prepush_test_gate_log "outcome=skipped reason=final_ci_head_moved"
			return 0
		fi
	fi
	if [[ "${base_branch}" =~ ^[A-Za-z0-9._/-]+$ ]]; then
		git rev-parse --verify --quiet "refs/remotes/origin/${base_branch}" >/dev/null 2>&1 \
			|| git fetch --no-tags --quiet origin "+refs/heads/${base_branch}:refs/remotes/origin/${base_branch}" 2>/dev/null || true
		base="$(git merge-base HEAD "refs/remotes/origin/${base_branch}" 2>/dev/null || true)"
	fi
	if ! [[ "${base}" =~ ^[0-9a-f]{40}$ ]]; then
		review_prepush_test_gate_log "outcome=skipped reason=merge_base_unresolved"
		return 0
	fi
	sd="$(review_prepush_test_gate_abs "${SUPPORT_SCRIPTS_DIR:-}")"
	gate_dir="${RUNTIME_DIR}/prepush_gate_integration"
	mkdir -p "${gate_dir}" 2>/dev/null || return 0
	if [ -n "${sd}" ] && [ -f "${sd}/review_untrusted_sandbox.sh" ]; then
		# A full prepare also builds the dependency venv with pytest, which the
		# gate needs to fail (not just mark unverified) pytest suites. prepare
		# reports its root only through GITHUB_ENV, so give it a private file.
		prep_env="${gate_dir}/prepare_github_env"
		: > "${prep_env}" 2>/dev/null || prep_env=""
		if [ -n "${prep_env}" ] && GITHUB_ENV="${prep_env}" timeout --kill-after=30s 1200 \
			bash "${sd}/review_untrusted_sandbox.sh" prepare codex >/dev/null 2>&1; then
			root="$(sed -n 's/^REVIEW_SANDBOX_ROOT=//p' "${prep_env}" | tail -n 1)"
		fi
		case "${root}" in "${RUNNER_TEMP:-/tmp}"/review-isolated-*) ;; *) root="" ;; esac
		[ -z "${root}" ] || [ -d "${root}" ] || root=""
		if [ -z "${root}" ]; then
			review_prepush_test_gate_log "outcome=warning reason=prepare_failed fallback=image_only"
			root="$(timeout --kill-after=30s 600 bash "${sd}/review_untrusted_sandbox.sh" prepare-ephemeral codex 2>/dev/null)" || root=""
		fi
		if [ -n "${root}" ] && [ -f "${root}/image" ] && [ ! -L "${root}/image" ]; then
			image="$(head -n 1 "${root}/image" 2>/dev/null | tr -d '[:space:]')"
		fi
		if [ -n "${root}" ] && [ -d "${root}/source/.review-venv/bin" ] && [ ! -L "${root}/source/.review-venv" ]; then
			venv_args=(--venv "${root}/source/.review-venv")
		elif [ -n "${root}" ]; then
			review_prepush_test_gate_log "outcome=warning reason=venv_absent"
		fi
		if [ -n "${root}" ] && [ -d "${root}/source/node_modules" ] && [ ! -L "${root}/source/node_modules" ]; then
			venv_args+=(--node-modules "${root}/source/node_modules")
		fi
	fi
	if [ "${rpg_final_ci}" = true ]; then
		named_tests="$(review_prepush_test_gate_final_ci_named_tests "${gate_dir}" "${sd}")" || named_tests=""
		[ -z "${named_tests}" ] || named_args=(--tests-file "${named_tests}")
	fi
	resolver_input="${gate_dir}/run1/result.json"
	if [ "${rpg_final_ci}" = true ] && [ -n "${named_tests}" ]; then
		# Issue #12882: the named tests alone, one shard, before the wider
		# selection, so a killed wider run cannot hide a named failure.
		status_line="$(review_prepush_test_gate_cmd_gate --phase integration --worktree "${rpg_worktree}" --base "${base}" \
			--image "${image}" --image-reason integration_image_unavailable ${venv_args[@]+"${venv_args[@]}"} \
			--tests-only "${named_tests}" --shards 1 --out "${gate_dir}/named1" | tail -n 1)" || status_line=""
		rpg_phase=integration
		read -r status pr_caused inherited <<< "${status_line:-unverified 0 0}"
		named_score="$(review_prepush_test_gate_final_ci_score "${gate_dir}/named1/result.json" "${named_tests}" "${gate_dir}/final_ci_logs.txt")"
		read -r named_first_state named_promoted <<< "${named_score:-none 0}"
		if [ "${named_promoted:-0}" != 0 ]; then
			status_line="$(review_prepush_test_gate_py status "${gate_dir}/named1/result.json")" || status_line="unverified 0 0"
			read -r status pr_caused inherited <<< "${status_line}"
		fi
		if [ "${status}" = fail ] && [ "${pr_caused:-0}" -gt 0 ] 2>/dev/null; then
			review_prepush_test_gate_log "outcome=final_ci_named_first failed=${pr_caused} wider=skipped"
			gate_status1="${status}" named_state1="${named_first_state}" resolver_input="${gate_dir}/named1/result.json" wider_run=false
		else
			left=$(( step_budget - (SECONDS - step_started) ))
			if [ "${left}" -lt $(( ${rpg_timeout:-15} * 60 + 300 )) ]; then
				review_prepush_test_gate_log "outcome=warning reason=step_budget wider=skipped"
				status=unverified pr_caused=0 inherited=0 gate_status1=unverified named_state1="${named_first_state}" wider_run=false
			fi
		fi
	fi
	if [ "${wider_run}" = true ]; then
		status_line="$(review_prepush_test_gate_cmd_gate --phase integration --worktree "${rpg_worktree}" --base "${base}" \
			--image "${image}" --image-reason integration_image_unavailable ${venv_args[@]+"${venv_args[@]}"} \
			${named_args[@]+"${named_args[@]}"} --out "${gate_dir}/run1" | tail -n 1)" || status_line=""
		rpg_phase=integration
		read -r status pr_caused inherited <<< "${status_line:-unverified 0 0}"
		if [ "${rpg_final_ci}" = true ]; then
			# Run1's own status and named state decide unverified vs not_reproduced.
			gate_status1="${status:-unverified}"
			named_score="$(review_prepush_test_gate_final_ci_score "${gate_dir}/run1/result.json" "${named_tests}" "${gate_dir}/final_ci_logs.txt")"
			read -r named_state1 named_promoted <<< "${named_score:-none 0}"
			if [ "${named_promoted:-0}" != 0 ]; then
				status_line="$(review_prepush_test_gate_py status "${gate_dir}/run1/result.json")" || status_line="unverified 0 0"
				read -r status pr_caused inherited <<< "${status_line}"
			fi
			# A named state named1 settled (all passed, or failed) wins over run1's.
			case "${named_first_state}" in all_passed|failed) named_state1="${named_first_state}" ;; esac
		fi
	fi
	if [ "${status}" = fail ] && [ "${pr_caused:-0}" -gt 0 ] 2>/dev/null; then
		resolver="$(review_prepush_test_gate_pick "${sd:+${sd}/review_conflict_resolve.sh}")" || resolver=""
		if [ "${rpg_mode}" != repair ]; then
			repair="not run (report mode)"
		elif [ -z "${resolver}" ]; then
			repair="skipped (resolver absent)"
		else
			rc=0
			left=$(( step_budget - (SECONDS - step_started) ))
			[ "${left}" -gt 0 ] || left=0
			if [ "${rpg_final_ci}" = true ]; then
				# Reproduced: the reviewer/editor steps skip from here on.
				[ -z "${GITHUB_ENV:-}" ] || echo "INTEGRATION_TEST_REPAIR_ACTIVE=true" >> "${GITHUB_ENV}"
				PREPUSH_TEST_GATE_FINAL_CI_TESTS_FILE="${named_tests}" RESOLVER_TEST_REPAIR_BUDGET_SECS="${left}" \
					bash "${resolver}" --test-repair "${resolver_input}" --final-ci || rc=$?
			else
				RESOLVER_TEST_REPAIR_BUDGET_SECS="${left}" bash "${resolver}" --test-repair "${gate_dir}/run1/result.json" || rc=$?
			fi
			repair="resolver exit ${rc}"
			if [ -n "${GITHUB_ENV:-}" ] && grep -qx 'INTEGRATION_TEST_REPAIRED=true' "${GITHUB_ENV}" 2>/dev/null; then
				repair="committed"
				# Re-run the gate on the repaired head; a repair that leaves
				# PR-caused failures is not pushed (the later env line wins).
				left=$(( step_budget - (SECONDS - step_started) ))
				if [ "${left}" -lt $(( ${rpg_timeout:-15} * 60 + 300 )) ]; then
					repair="committed (re-run skipped: step time budget)"
				else
					if [ -n "${named_tests}" ]; then
						# Issue #12882: the named tests first on the repaired head.
						status_line="$(review_prepush_test_gate_cmd_gate --phase integration --worktree "${rpg_worktree}" --base "${base}" \
							--image "${image}" --image-reason integration_image_unavailable ${venv_args[@]+"${venv_args[@]}"} \
							--tests-only "${named_tests}" --shards 1 --out "${gate_dir}/named2" | tail -n 1)" || status_line=""
						rpg_phase=integration
						read -r status pr_caused inherited <<< "${status_line:-unverified 0 0}"
						named_score="$(review_prepush_test_gate_final_ci_score "${gate_dir}/named2/result.json" "${named_tests}" "${gate_dir}/final_ci_logs.txt")"
						read -r named_state2 named_promoted <<< "${named_score:-incomplete 0}"
						named2_settled_state="${named_state2}"
						if [ "${named_promoted:-0}" != 0 ]; then
							status_line="$(review_prepush_test_gate_py status "${gate_dir}/named2/result.json")" || status_line="unverified 0 0"
							read -r status pr_caused inherited <<< "${status_line}"
						fi
						if [ "${status}" = fail ] && [ "${pr_caused:-0}" -gt 0 ] 2>/dev/null; then
							echo "INTEGRATION_TEST_REPAIRED=false" >> "${GITHUB_ENV}"
							repair="withheld (failures remain after repair)"
							rerun_wider=false
						elif [ "${named_state2}" = failed ] || [ "${named_state2}" = incomplete ]; then
							echo "INTEGRATION_TEST_REPAIRED=false" >> "${GITHUB_ENV}"
							repair="withheld (named final-CI test not verified after repair)"
							rerun_wider=false
						else
							left=$(( step_budget - (SECONDS - step_started) ))
							if [ "${left}" -lt $(( ${rpg_timeout:-15} * 60 + 300 )) ]; then
								repair="committed (re-run skipped: step time budget)"
								rerun_wider=false
							fi
						fi
					fi
				fi
				if [ "${rerun_wider}" = true ] && [ "${repair}" = committed ]; then
					status_line="$(review_prepush_test_gate_cmd_gate --phase integration --worktree "${rpg_worktree}" --base "${base}" \
						--image "${image}" --image-reason integration_image_unavailable ${venv_args[@]+"${venv_args[@]}"} \
						${named_args[@]+"${named_args[@]}"} --out "${gate_dir}/run2" | tail -n 1)" || status_line=""
					rpg_phase=integration
					read -r status pr_caused inherited <<< "${status_line:-unverified 0 0}"
					if [ -n "${named_tests}" ]; then
						# A named test still failing, or not run, withholds the repair too.
						named_score="$(review_prepush_test_gate_final_ci_score "${gate_dir}/run2/result.json" "${named_tests}" "${gate_dir}/final_ci_logs.txt")"
						read -r named_state2 named_promoted <<< "${named_score:-incomplete 0}"
						if [ "${named_promoted:-0}" != 0 ]; then
							status_line="$(review_prepush_test_gate_py status "${gate_dir}/run2/result.json")" || status_line="unverified 0 0"
							read -r status pr_caused inherited <<< "${status_line}"
						fi
						# Issue #12882: named2 already ran and passed every named test
						# on this head; a run2 that did not run them (for example a
						# killed container) keeps that verdict. A run2 failure still
						# withholds the repair.
						if [ "${named_state2}" = incomplete ] && [ "${named2_settled_state}" = all_passed ]; then
							named_state2=all_passed
						fi
					fi
					if [ "${status}" = fail ] && [ "${pr_caused:-0}" -gt 0 ] 2>/dev/null; then
						echo "INTEGRATION_TEST_REPAIRED=false" >> "${GITHUB_ENV}"
						repair="withheld (failures remain after repair)"
					elif [ "${named_state2}" = failed ] || [ "${named_state2}" = incomplete ]; then
						# Issue #10384: the repair is pushed only when every named
						# test ran and passed on the repaired head.
						echo "INTEGRATION_TEST_REPAIRED=false" >> "${GITHUB_ENV}"
						repair="withheld (named final-CI test not verified after repair)"
					fi
				fi
			fi
		fi
	fi
	if [ -n "${root}" ]; then
		REVIEW_SANDBOX_ROOT="${root}" bash "${sd}/review_untrusted_sandbox.sh" cleanup >/dev/null 2>&1 || true
	fi
	review_prepush_test_gate_log "outcome=${status:-unverified} failures=${pr_caused:-0} inherited=${inherited:-0} mode=${rpg_mode} repair=$(printf '%s' "${repair}" | tr ' ()' '_  ' | tr -d ' ')"
	if [ "${rpg_final_ci}" = true ]; then
		if [ "${repair}" = committed ]; then
			# Committed and the re-run found no PR-caused failure.
			rpg_final_ci_reason=committed
		elif [[ "${repair}" == withheld* ]] || [[ "${repair}" == "committed (re-run skipped"* ]]; then
			# A repair the re-run rejected, or never re-ran, is not pushed.
			rpg_final_ci_reason=withheld
		elif [ "${status}" = fail ] && [ "${pr_caused:-0}" -gt 0 ] 2>/dev/null; then
			rpg_final_ci_reason=no_change
		elif [ -n "${named_tests}" ] && [ "${named_state1}" = incomplete ] \
			&& infra_reason="$(review_prepush_test_gate_final_ci_infra_reason "${gate_dir}")"; then
			# Issue #12882: no named test ran because the test container was
			# killed; the finish posts repair=infrastructure once per head.
			rpg_final_ci_reason=infrastructure
			rpg_final_ci_infra="${infra_reason}"
		elif [ "${gate_status1}" = unverified ] || [ "${named_state1}" = incomplete ] || [ "${named_state1}" = failed ] \
			|| { [ -n "${named_tests}" ] && [ "${gate_status1}" = skipped ]; }; then
			# Issue #10384: a gate that could not verify the head, or a named
			# test that did not run, is not evidence that the failure is gone.
			# A named failure whose promotion into result.json did not persist
			# (write error or symlinked result) is reported here, never as
			# not_reproduced.
			rpg_final_ci_reason=unverified
		else
			# Every named test ran and passed (or no named list and a clean gate).
			rpg_final_ci_reason=not_reproduced
		fi
	fi
	return 0
}

# Post one ai:final-ci-repair:v1 marker (up to 3 POST attempts; the gate
# counts distinct `from` heads, so a duplicate from a retried POST is
# harmless). Args: <from sha> <repair sha|none|infrastructure> <attempt> <lead text>.
# Prints posted|failed.
review_prepush_test_gate_final_ci_marker()
{
	local from="$1" repair="$2" attempt="$3" lead="$4" body try=1
	if ! [[ "${PR_NUMBER:-}" =~ ^[1-9][0-9]*$ ]] || ! [[ "${GITHUB_REPOSITORY:-}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] \
		|| ! [[ "${from}" =~ ^[0-9a-f]{40}$ ]]; then
		echo failed
		return 0
	fi
	body="$(printf '%s\n\n<!-- ai:final-ci-repair:v1 pr=%s from=%s repair=%s attempt=%s -->' "${lead}" "${PR_NUMBER}" "${from}" "${repair}" "${attempt}")"
	while [ "${try}" -le 3 ]; do
		if gh api -X POST "repos/${GITHUB_REPOSITORY}/issues/${PR_NUMBER}/comments" -f body="${body}" >/dev/null 2>&1; then
			echo posted
			return 0
		fi
		[ "${try}" -lt 3 ] && sleep "${FINAL_CI_REPAIR_MARKER_RETRY_SLEEP_SECS:-5}"
		try=$((try + 1))
	done
	echo failed
	return 0
}

# Issue #10023 (G3): prints green when the approved head's final CI turned
# green after the failure that caused the hand-back, else not_green. One
# GET commits/<from>/statuses (statuses come newest first): green only when
# the newest ci/final posted by github-actions[bot] (scripts/ci_final_status.sh
# posts it with github.token) is success and newer than the newest
# ai:final-ci-failed:v1 marker for this head (the gate's rule; no older
# failure is required, since a success newer than the marker can only come
# from a run that finished after the hand-back). The marker
# time comes from the PR comments snapshot "Collect PR metadata" already
# wrote (PR_ISSUE_COMMENTS_FILE; no API call). Every comment naming the head
# counts, whoever posted it: a later forged or quoted marker only makes green
# harder, never easier. Without the time check, a stale success left in
# place by a failed ci/final=failure POST (scripts/ci_final_status.sh) would
# drop a repair the gate selected. Any invalid input, missing marker time,
# failed read, status time not in the gate's strict ISO form, or other
# output is not_green, so the repair goes on as before (fail open).
review_prepush_test_gate_final_ci_now_green()
{
	local green_from="$1" green_out="" green_marker_at=""
	if ! [[ "${GITHUB_REPOSITORY:-}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || ! [[ "${green_from}" =~ ^[0-9a-f]{40}$ ]] \
		|| ! [[ "${PR_NUMBER:-}" =~ ^[1-9][0-9]*$ ]] || ! [ -r "${PR_ISSUE_COMMENTS_FILE:-}" ]; then
		echo not_green
		return 0
	fi
	green_marker_at="$(jq -r --arg m "<!-- ai:final-ci-failed:v1 pr=${PR_NUMBER} head=${green_from} -->" \
		'[.[]? | objects | select((.body // "") | tostring | contains($m)) | (.created_at // "") | tostring] | max // ""' \
		"${PR_ISSUE_COMMENTS_FILE}" 2>/dev/null)" || green_marker_at=""
	# Strict ISO form: the value is spliced into the jq filter below.
	if ! [[ "${green_marker_at}" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]]; then
		echo not_green
		return 0
	fi
	green_out="$(gh api "repos/${GITHUB_REPOSITORY}/commits/${green_from}/statuses?per_page=100" \
		--jq '[.[] | select(.context == "ci/final" and (.creator.login // "") == "github-actions[bot]") | {state, at: ((.created_at // "") | tostring)}] | if (length > 0) and (.[0].state == "success") and (.[0].at | test("^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$")) and (.[0].at > "'"${green_marker_at}"'") then "green" else "not_green" end' 2>/dev/null)" || green_out=""
	if [ "${green_out}" = green ]; then
		echo green
	else
		echo not_green
	fi
	return 0
}

# Final-CI repair epilogue (see the header). After a committed repair it
# posts the ai:final-ci-repair:v1 marker; otherwise it resets any repair
# commit and hands the run back to the full review round. Either way it
# first re-checks the approved head's ci/final (issue #10023): when that
# turned green, it drops any repair commit, keeps the reviewer/editor steps
# skipped, pushes nothing and posts no marker. Always returns 0.
review_prepush_test_gate_final_ci_finish()
{
	set +eu
	set +o pipefail
	local repaired="" head="" attempt="${FINAL_CI_REPAIR_ATTEMPT:-}" marker reason="${rpg_final_ci_reason:-skipped}"
	local from="${rpg_final_ci_from:-}" log_head="${FINAL_CI_REPAIR_FROM_SHA:-?}"
	if [ -n "${GITHUB_ENV:-}" ]; then
		repaired="$(grep -E '^INTEGRATION_TEST_REPAIRED=' "${GITHUB_ENV}" 2>/dev/null | tail -n 1 | cut -d= -f2)"
	fi
	if [ -n "${rpg_worktree:-}" ]; then
		head="$(git -C "${rpg_worktree}" rev-parse HEAD 2>/dev/null || true)"
	fi
	[[ "${attempt}" =~ ^[1-9][0-9]*$ ]] || attempt=1
	# Re-check right before the push (the job can start long after the gate).
	if [[ "${from}" =~ ^[0-9a-f]{40}$ ]] && [ "${reason}" != head_moved ] \
		&& [ "$(review_prepush_test_gate_final_ci_now_green "${from}")" = green ]; then
		if [ -n "${head}" ] && [ "${head}" != "${from}" ]; then
			git -C "${rpg_worktree}" reset -q --hard "${from}" 2>/dev/null \
				|| echo "::warning::FINAL_CI_REPAIR could not reset the repair commit; nothing is pushed (INTEGRATION_TEST_REPAIRED=false)."
		fi
		if [ -n "${GITHUB_ENV:-}" ]; then
			echo "INTEGRATION_TEST_REPAIRED=false" >> "${GITHUB_ENV}"
			echo "INTEGRATION_TEST_REPAIR_ACTIVE=true" >> "${GITHUB_ENV}"
		fi
		# No marker: a later dispatch on this head ends at the gate's
		# final_ci_now_green skip instead of head_cap and a full review.
		echo "FINAL_CI_REPAIR pr=${PR_NUMBER:-?} head=${from} outcome=skipped reason=final_ci_now_green"
		return 0
	fi
	if [ "${repaired}" = true ] && [ "${reason}" = committed ] && [[ "${from}" =~ ^[0-9a-f]{40}$ ]] \
		&& [[ "${head}" =~ ^[0-9a-f]{40}$ ]] && [ "${head}" != "${from}" ]; then
		# The backticks are Markdown code spans, not command substitution.
		# shellcheck disable=SC2016
		marker="$(review_prepush_test_gate_final_ci_marker "${from}" "${head}" "${attempt}" "$(printf '**Final CI repair.** The final CI run failed on approved head `%s`; the test-repair path committed `%s` to fix the failures it reproduced (repair %s of at most 2 for this PR). The repair head is reviewed and gets its own final CI run.' \
			"${from:0:12}" "${head:0:12}" "${attempt}")")"
		[ "${marker}" = posted ] || echo "::warning::Could not post the final-CI repair marker on PR #${PR_NUMBER:-?}; the repair head still gets a full review."
		echo "FINAL_CI_REPAIR pr=${PR_NUMBER:-?} head=${from} outcome=committed repair=${head} attempt=${attempt} marker=${marker}"
		return 0
	fi
	[ "${reason}" != committed ] || reason=no_change
	# Drop a withheld or unverified repair commit so the full review starts
	# from the approved head, and let the reviewer/editor steps run.
	if [[ "${from}" =~ ^[0-9a-f]{40}$ ]] && [ -n "${head}" ] && [ "${head}" != "${from}" ]; then
		git -C "${rpg_worktree}" reset -q --hard "${from}" 2>/dev/null \
			|| echo "::warning::FINAL_CI_REPAIR could not reset the repair commit; the full review runs on ${head}."
	fi
	if [ -n "${GITHUB_ENV:-}" ]; then
		echo "INTEGRATION_TEST_REPAIRED=false" >> "${GITHUB_ENV}"
		echo "INTEGRATION_TEST_REPAIR_ACTIVE=false" >> "${GITHUB_ENV}"
	fi
	if [ "${reason}" = infrastructure ]; then
		# Issue #12882: a killed test container does not use up the head's
		# attempt, once per head; a second kill counts as before.
		local infra_note="The test container was killed again before the named tests ran on this head"
		if [ "$(review_prepush_test_gate_final_ci_infra_marker "${log_head}")" = absent ]; then
			# shellcheck disable=SC2016
			marker="$(review_prepush_test_gate_final_ci_marker "${log_head}" infrastructure "${attempt}" "$(printf '**Final CI repair not applied** (`infrastructure`) on head `%s`. The test container was killed (`%s`) before the named tests ran, so this does not use up the head'"'"'s repair attempt (once per head). This run continues with the full review round.' \
				"${log_head:0:12}" "${rpg_final_ci_infra:-container_killed}")")"
			if [ "${marker}" = posted ]; then
				echo "FINAL_CI_REPAIR pr=${PR_NUMBER:-?} head=${log_head} outcome=fallback reason=infrastructure marker=${marker}"
				return 0
			fi
			# Unrecorded, the exemption could repeat on this head: count it.
			echo "FINAL_CI_REPAIR pr=${PR_NUMBER:-?} head=${log_head} outcome=fallback reason=infrastructure marker=failed"
			infra_note="The test container was killed before the named tests ran, but the infrastructure marker could not be posted"
		fi
		reason=unverified
		# shellcheck disable=SC2016
		marker="$(review_prepush_test_gate_final_ci_marker "${log_head}" none "${attempt}" "$(printf '**Final CI repair not applied** (`%s`) on head `%s`. %s, so this counts as the head'"'"'s repair attempt. This run continues with the full review round.' \
			"${reason}" "${log_head:0:12}" "${infra_note}")")"
		echo "FINAL_CI_REPAIR pr=${PR_NUMBER:-?} head=${log_head} outcome=fallback reason=${reason} marker=${marker}"
		return 0
	fi
	# Record the attempt (repair=none) so this head is not tried again even
	# when the fallback review that follows posts nothing.
	# shellcheck disable=SC2016
	marker="$(review_prepush_test_gate_final_ci_marker "${log_head}" none "${attempt}" "$(printf '**Final CI repair not applied** (`%s`) on head `%s`. This run continues with the full review round.' \
		"${reason}" "${log_head:0:12}")")"
	echo "FINAL_CI_REPAIR pr=${PR_NUMBER:-?} head=${log_head} outcome=fallback reason=${reason} marker=${marker}"
	return 0
}

# Integration-mode entry: the orchestrator test repair, plus the final-CI
# repair epilogue. Always returns 0.
review_prepush_test_gate_integration_entry()
{
	rpg_final_ci=false rpg_final_ci_reason="" rpg_final_ci_from="" rpg_final_ci_infra=""
	review_prepush_test_gate_integration_main
	if [ "${rpg_final_ci}" = true ]; then
		review_prepush_test_gate_final_ci_finish
	fi
	return 0
}

# gate --worktree DIR --base SHA --image IMG --out DIR [--venv DIR] [--phase P]
#      [--image-reason R] [--node-modules DIR] [--tests-file F]
#      [--expect-baseline-fail-file F] [--tests-only F] [--shards N]
# --tests-only F (issue #12882) runs only the tests in F (wrapper
# --tests-only); --shards N (1..64) overrides PREPUSH_TEST_GATE_SHARDS.
review_prepush_test_gate_cmd_gate()
{
	set +e
	local out="" gate_shards=""
	rpg_worktree="" rpg_base="" rpg_image="" rpg_venv="" rpg_node_modules="" rpg_image_reason="image_unavailable"
	rpg_acceptance_tests="" rpg_acceptance_baseline="" rpg_donecheck_only=""
	while [ "$#" -gt 0 ]; do
		case "$1" in
			--worktree) rpg_worktree="${2:-}"; shift 2 ;;
			--base) rpg_base="${2:-}"; shift 2 ;;
			--image) rpg_image="${2:-}"; shift 2 ;;
			--image-reason) rpg_image_reason="$(printf '%s' "${2:-}" | tr -dc 'a-z0-9_')"; shift 2 ;;
			--out) out="${2:-}"; shift 2 ;;
			--venv) rpg_venv="${2:-}"; shift 2 ;;
			--node-modules) rpg_node_modules="${2:-}"; shift 2 ;;
			--tests-file) rpg_acceptance_tests="${2:-}"; shift 2 ;;
			--expect-baseline-fail-file) rpg_acceptance_baseline="${2:-}"; shift 2 ;;
			--tests-only) rpg_acceptance_tests="${2:-}"; rpg_donecheck_only=true; shift 2 ;;
			--shards) gate_shards="${2:-}"; shift 2 ;;
			--phase)
				case "${2:-}" in resolver|heal|review|integration) rpg_phase="$2" ;; esac
				shift 2
				;;
			*) review_prepush_test_gate_log "outcome=error reason=unknown_argument"; return 2 ;;
		esac
	done
	[ -n "${out}" ] && [ -n "${rpg_worktree}" ] || { review_prepush_test_gate_log "outcome=error reason=missing_argument"; return 2; }
	mkdir -p "${out}" 2>/dev/null || return 2
	review_prepush_test_gate_mode
	if [ -n "${gate_shards}" ]; then
		if [[ "${gate_shards}" =~ ^[0-9]{1,2}$ ]] && [ "$((10#${gate_shards}))" -ge 1 ] && [ "$((10#${gate_shards}))" -le 64 ]; then
			rpg_shards=$((10#${gate_shards}))
		else
			review_prepush_test_gate_log "outcome=config_invalid name=shards fallback=${rpg_shards}"
		fi
	fi
	if [ "${rpg_mode}" = off ]; then
		review_prepush_test_gate_log "outcome=skipped reason=mode_off"
		echo "skipped 0 0"
		return 0
	fi
	if ! review_prepush_test_gate_locate; then
		review_prepush_test_gate_log "outcome=skipped reason=module_absent"
		echo "skipped 0 0"
		return 0
	fi
	if ! [[ "${rpg_base}" =~ ^[0-9a-f]{40}$ ]]; then
		rpg_image="" rpg_image_reason="base_unresolved"
	fi
	review_prepush_test_gate_run_once "${out}"
	review_prepush_test_gate_py status "${out}/result.json" || echo "unverified 0 0"
	return 0
}

rpg_script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" 2>/dev/null && pwd -P)" || rpg_script_dir=""

if [ "${BASH_SOURCE[0]}" != "$0" ]; then
	if [ "${PREPUSH_TEST_GATE_STEP_MODE:-}" = "integration" ]; then
		( review_prepush_test_gate_integration_entry ) || true
	elif [ "${PREPUSH_TEST_GATE_STEP_MODE:-}" = "acceptance_fetch" ]; then
		( review_prepush_test_gate_acceptance_fetch_main ) || true
	elif [ "${PREPUSH_TEST_GATE_STEP_MODE:-}" = "acceptance_label" ]; then
		( review_prepush_test_gate_acceptance_label_main ) || true
	else
		( review_prepush_test_gate_main ) || true
	fi
	return 0
fi
rpg_phase="${rpg_phase:-review}"
rpg_cmd="${1:-}"
shift || true
case "${rpg_cmd}" in
	gate) review_prepush_test_gate_cmd_gate "$@"; exit $? ;;
	repair-prompt)
		# repair-prompt RESULT OUT [ALLOW_FILE] [TEMPLATE] [CHANGED_FILE]: a
		# regular, non-symlink TEMPLATE replaces the implement repair template
		# (the integration test repair passes its rendered prompt, #8210).
		[ -f "${1:-}" ] && [ -n "${2:-}" ] || exit 2
		review_prepush_test_gate_locate || exit 1
		if [ -n "${4:-}" ]; then
			[ -f "$4" ] && [ ! -L "$4" ] || exit 2
			rpg_template="$4"
		fi
		# Explicit opt-in (default false): other callers never pick up a stale
		# acceptance_result.json from the same RUNTIME_DIR.
		[ "${PREPUSH_TEST_GATE_PROMPT_DONE_CHECK:-false}" = true ] && review_prepush_test_gate_persist_enabled || true
		review_prepush_test_gate_build_prompt "$1" "$2" "${3:-}" "${5:-}" || exit 1
		exit 0
		;;
	allow-list)
		[ -d "${1:-}" ] && [ -f "${2:-}" ] && [ -f "${3:-}" ] && [ -n "${4:-}" ] || exit 2
		review_prepush_test_gate_locate || exit 1
		review_prepush_test_gate_allow_list "$1" "$2" "$3" "$4"
		exit $?
		;;
	summary)
		[ -f "${1:-}" ] && [ -n "${2:-}" ] || exit 2
		review_prepush_test_gate_locate || exit 1
		review_prepush_test_gate_py summary "$1" "${rpg_module}" "$2" "${3:-repair}" "${4:-not needed}" "${5:-}"
		exit $?
		;;
	mode) review_prepush_test_gate_mode; echo "${rpg_mode}"; exit 0 ;;
	persist-config)
		review_prepush_test_gate_persist_enabled || true
		echo "${rpg_persist_on} ${rpg_max_turns}"
		exit 0
		;;
	acceptance-files)
		[ -f "${1:-}" ] && [ ! -L "${1:-}" ] && [ -d "${2:-}" ] || exit 2
		rpg_acceptance_helper="$(review_prepush_test_gate_acceptance_helper)" || rpg_acceptance_helper=""
		if [ -z "${rpg_acceptance_helper}" ]; then
			echo "PERSIST repair_loop outcome=skipped reason=helper_absent" >&2
			echo 0
			exit 0
		fi
		rpg_cli_count="$(PYTHONDONTWRITEBYTECODE=1 python3 -I -B "${rpg_acceptance_helper}" gate-files --in "$1" \
			--tests-out "$2/tests.txt" --baseline-out "$2/baseline_fail.txt" 2>/dev/null)" || rpg_cli_count=0
		[[ "${rpg_cli_count}" =~ ^[0-9]+$ ]] || rpg_cli_count=0
		echo "${rpg_cli_count}"
		exit 0
		;;
	acceptance-score)
		if ! { [ -f "${1:-}" ] && [ ! -L "${1:-}" ] && [ -f "${2:-}" ] && [ -n "${RUNTIME_DIR:-}" ] && [ -d "${RUNTIME_DIR}" ]; }; then
			echo "none 0"
			exit 2
		fi
		rpg_acceptance_helper="$(review_prepush_test_gate_acceptance_helper)" || rpg_acceptance_helper=""
		rpg_cli_line="none 0"
		if [ -n "${rpg_acceptance_helper}" ]; then
			rpg_cli_line="$(PYTHONDONTWRITEBYTECODE=1 python3 -I -B "${rpg_acceptance_helper}" gate-result --in "$1" \
				--gate-result "$2" --out "${RUNTIME_DIR}/acceptance_result.json" 2>/dev/null)" || rpg_cli_line="none 0"
		fi
		read -r rpg_cli_state rpg_cli_extra _ <<< "${rpg_cli_line:-none 0}" || true
		case "${rpg_cli_state:-}" in met|unmet|not_run|none) ;; *) rpg_cli_state=none ;; esac
		[[ "${rpg_cli_extra:-}" =~ ^[0-9]+$ ]] || rpg_cli_extra=0
		echo "${rpg_cli_state} ${rpg_cli_extra}"
		exit 0
		;;
	*) review_prepush_test_gate_log "outcome=error reason=unknown_subcommand"; exit 2 ;;
esac
