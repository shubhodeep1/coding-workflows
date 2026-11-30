"""Tests for the stable hotfix lane of scripts/alert_self_fix.sh and
.github/workflows/alert-self-fix.yml (alert triage Phase 6, Refs #9394).

Each test reuses the Phase 3 harness of tests/test_alert_self_fix.py (a
trusted checkout, a local bare remote, fake gh / curl / gate) and adds a
`stable` branch on the remote plus a fix commit already merged on `main`:
a cherry-pick conflict escalates and opens no PR, the already-merged shortcut
skips the editor and opens a PR to stable with both labels, the 24-hour claim
cap refuses a second run, a main_commit that is not on main is refused, and
the no-commit case keeps the main fix and records stable_hotfix.
"""

from __future__ import annotations

import base64
import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_alert_self_fix import FP, RUN_ID, SELF, WORKFLOW, Harness, _diagnosis, _git  # noqa: E402

FAKE_GH = r"""#!/usr/bin/env bash
set -u
printf '%s\n' "$*" >> "${FAKE_LOG_DIR}/gh.log"
case "${1:-} ${2:-}" in
	"pr list") cat "${FAKE_LOG_DIR}/prs.json" 2>/dev/null || echo '[]'; exit 0 ;;
	"pr create")
		prev=""
		for arg in "$@"; do
			[ "${prev}" = "--body-file" ] && cp "${arg}" "${FAKE_LOG_DIR}/pr_body.md"
			prev="${arg}"
		done
		echo "https://github.com/${GITHUB_REPOSITORY}/pull/77"
		exit 0
		;;
	"pr merge") exit 0 ;;
esac
if [ "${1:-}" = "api" ] && [ "${2:-}" = "-X" ] && [ "${3:-}" = "PUT" ]; then
	prev=""
	n="$(ls "${FAKE_LOG_DIR}" | grep -c '^put-' || true)"
	for arg in "$@"; do
		[ "${prev}" = "--input" ] && cp "${arg}" "${FAKE_LOG_DIR}/put-${n}.json"
		prev="${arg}"
	done
	printf '%s\n' "$4" >> "${FAKE_LOG_DIR}/puts.log"
	exit 0
fi
case "${2:-}" in
	*/compare/*)
		[ -f "${FAKE_LOG_DIR}/compare.tsv" ] || exit 1
		cat "${FAKE_LOG_DIR}/compare.tsv"
		exit 0
		;;
	*/contents/stable_hotfix*)
		if [ -f "${FAKE_LOG_DIR}/claims.txt" ]; then
			cat "${FAKE_LOG_DIR}/claims.txt"
			exit 0
		fi
		echo "gh: Not Found (HTTP 404)" >&2
		exit 1
		;;
esac
exit 1
"""


class HotfixHarness(Harness):
	"""Phase 3 harness plus `stable` on the remote and a fix merged on main."""

	def __init__(self, tmp: Path, *, conflict: bool = False) -> None:
		super().__init__(tmp)
		(self.bin / "gh").write_text(FAKE_GH, encoding="utf-8")
		self.base = self.sha
		if conflict:
			# stable diverged on the same line the main fix changes.
			_git(self.root, "checkout", "-q", "-b", "stable-work")
			(self.root / "scripts" / "fixed.sh").write_text("#!/usr/bin/env bash\necho stable\n", encoding="utf-8")
			_git(self.root, "commit", "-qam", "stable only")
			_git(self.root, "push", "-q", str(self.remote), "HEAD:refs/heads/stable")
			_git(self.root, "checkout", "-q", "main")
		else:
			_git(self.root, "push", "-q", str(self.remote), f"{self.base}:refs/heads/stable")
		(self.root / "scripts" / "fixed.sh").write_text("#!/usr/bin/env bash\necho fixed on main\n", encoding="utf-8")
		_git(self.root, "commit", "-qam", "fix: the pipeline-blocking failure")
		self.fix = _git(self.root, "rev-parse", "HEAD")
		_git(self.root, "push", "-q", str(self.remote), "main")
		self.sha = self.fix

	def merged(self) -> None:
		(self.logs / "compare.tsv").write_text(f"ahead\t1\t{self.fix}\n", encoding="utf-8")

	def puts(self) -> list[str]:
		path = self.logs / "puts.log"
		return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def _hotfix_env(h: HotfixHarness, **extra: str) -> dict[str, str]:
	return {"ALERT_SELF_FIX_INPUT_STABLE_HOTFIX": "true", "GITHUB_SHA": h.fix, **extra}


def test_already_merged_fix_is_cherry_picked_onto_stable_without_the_editor(tmp_path: Path) -> None:
	h = HotfixHarness(tmp_path)
	h.merged()
	env = _hotfix_env(h, ALERT_SELF_FIX_INPUT_DIAGNOSIS=_diagnosis(proposed_fix=f"Already fixed by commit {h.fix} on main."))
	prepare = h.run("prepare", **env)
	assert prepare.returncode == 0, prepare.stdout + prepare.stderr
	outputs = h.outputs()
	branch = f"ai/alert-stable-hotfix-{FP[:8]}-{RUN_ID}"
	assert outputs["proceed"] == "true" and outputs["edit"] == "false" and outputs["branch"] == branch
	assert "mode=stable_hotfix" in prepare.stdout
	# Hotfix mode skips `edit` (the workflow gates it on edit != 'false').
	for stage in ("verify", "publish"):
		result = h.run(stage, **env)
		assert result.returncode == 0, stage + result.stdout + result.stderr
	assert not (h.logs / "engine.log").exists()
	head = _git(tmp_path, "--git-dir", str(h.remote), "rev-parse", f"refs/heads/{branch}")
	stable = _git(tmp_path, "--git-dir", str(h.remote), "rev-parse", "refs/heads/stable")
	assert _git(tmp_path, "--git-dir", str(h.remote), "rev-parse", f"{head}^") == stable
	assert _git(tmp_path, "--git-dir", str(h.remote), "diff", stable, head) == _git(tmp_path, "--git-dir", str(h.remote), "diff", f"{h.fix}^", h.fix)
	assert f"cherry picked from commit {h.fix}" in _git(tmp_path, "--git-dir", str(h.remote), "log", "-1", "--format=%B", head)
	(create,) = [call for call in h.gh_calls() if call.startswith("pr create")]
	assert "--base stable" in create and "--label ai:alert-self-fix" in create and "--label ai:stable-hotfix" in create
	assert f"pr merge 77 --repo {SELF} --auto --squash --match-head-commit {head}" in h.gh_calls()
	body = (h.logs / "pr_body.md").read_text(encoding="utf-8")
	assert f"<!-- alert-triage:fp={FP} -->" in body and f"<!-- alert-stable-hotfix:main_commit={h.fix} -->" in body
	puts = h.puts()
	assert any(path.startswith(f"repos/{SELF}/contents/stable_hotfix/claim-{FP}-") for path in puts)
	assert f"repos/{SELF}/contents/stable_hotfix/stable-pr-77.json" in puts
	# Never a self_fix/pr-<m>.json record: break-glass ownership cannot match.
	assert not any("/self_fix/" in path for path in puts)
	compares = [call for call in h.gh_calls() if "/compare/" in call]
	assert len(compares) == 1 and compares[0].split()[1] == f"repos/{SELF}/compare/{h.fix}...main"


def test_cherry_pick_conflict_escalates_and_opens_no_pr(tmp_path: Path) -> None:
	h = HotfixHarness(tmp_path, conflict=True)
	h.merged()
	env = _hotfix_env(h, ALERT_SELF_FIX_INPUT_MAIN_COMMIT=h.fix)
	prepare = h.run("prepare", **env)
	assert prepare.returncode == 1
	assert "outcome=conflict reason=cherry_pick_conflict" in prepare.stdout
	assert h.outputs().get("proceed") == "false"
	escalate = h.run("escalate", **env)
	assert "outcome=sent stage=prepare reason=cherry_pick_conflict" in escalate.stdout
	assert not any(call.startswith("pr create") for call in h.gh_calls())
	assert "ai/alert-stable-hotfix" not in h.remote_branches()
	assert not (h.logs / "engine.log").exists()


@pytest.mark.parametrize(("age", "refused"), [(100, True), (90_000, False)])
def test_one_stable_hotfix_per_fingerprint_per_24_hours(tmp_path: Path, age: int, refused: bool) -> None:
	h = HotfixHarness(tmp_path)
	h.merged()
	(h.logs / "claims.txt").write_text(f"claim-{FP}-{int(time.time()) - age}-1.json\nclaim-{'f' * 64}-{int(time.time())}-2.json\n", encoding="utf-8")
	prepare = h.run("prepare", **_hotfix_env(h, ALERT_SELF_FIX_INPUT_MAIN_COMMIT=h.fix))
	if refused:
		assert prepare.returncode == 1 and "outcome=refused reason=hotfix_cap" in prepare.stdout
		assert h.puts() == []
	else:
		assert prepare.returncode == 0, prepare.stdout + prepare.stderr
		assert h.outputs()["edit"] == "false"


def test_main_commit_not_on_main_is_refused(tmp_path: Path) -> None:
	h = HotfixHarness(tmp_path)
	prepare = h.run("prepare", **_hotfix_env(h, ALERT_SELF_FIX_INPUT_MAIN_COMMIT="d" * 40))
	assert prepare.returncode == 1 and "reason=main_commit_not_on_default" in prepare.stdout
	bad = h.run("prepare", **_hotfix_env(h, ALERT_SELF_FIX_INPUT_MAIN_COMMIT="not-a-sha"))
	assert bad.returncode == 1 and "reason=bad_main_commit" in bad.stdout


def test_no_merged_commit_fixes_main_first_and_records_the_lane(tmp_path: Path) -> None:
	h = HotfixHarness(tmp_path)
	env = _hotfix_env(h)
	results = []
	for stage in ("prepare", "edit", "verify", "publish"):
		results.append(h.run(stage, **env))
		assert results[-1].returncode == 0, stage + results[-1].stdout + results[-1].stderr
	assert h.outputs()["edit"] == "true"
	(create,) = [call for call in h.gh_calls() if call.startswith("pr create")]
	assert "--base main" in create and "ai:stable-hotfix" not in create
	assert h.puts() == [f"repos/{SELF}/contents/self_fix/pr-77.json"]
	record = json.loads(base64.b64decode(json.loads((h.logs / "put-0.json").read_text(encoding="utf-8"))["content"]))
	assert record["stable_hotfix"] is True and record["schema"] == "alert_self_fix_record.v1"


def test_plain_self_fix_record_has_no_stable_hotfix_field(tmp_path: Path) -> None:
	h = HotfixHarness(tmp_path)
	for stage in ("prepare", "edit", "verify", "publish"):
		result = h.run(stage, GITHUB_SHA=h.fix)
		assert result.returncode == 0, stage + result.stdout + result.stderr
	record = json.loads(base64.b64decode(json.loads((h.logs / "put-0.json").read_text(encoding="utf-8"))["content"]))
	assert "stable_hotfix" not in record
	assert not [call for call in h.gh_calls() if "/compare/" in call]


def test_workflow_stable_hotfix_inputs_and_edit_gate() -> None:
	text = WORKFLOW.read_text(encoding="utf-8")
	inputs = text.split("workflow_dispatch:", 1)[1].split("schedule:", 1)[0]
	assert "      stable_hotfix:\n" in inputs and "type: boolean" in inputs and "      main_commit:\n" in inputs
	prepare = text.split("- name: Prepare self-fix", 1)[1].split("- name:", 1)[0]
	assert "ALERT_SELF_FIX_INPUT_STABLE_HOTFIX: ${{ inputs.stable_hotfix }}" in prepare
	assert "ALERT_SELF_FIX_INPUT_MAIN_COMMIT: ${{ inputs.main_commit }}" in prepare
	self_fix = text.split("  self-fix:", 1)[1].split("  break-glass:", 1)[0]
	gated = "if: steps.prepare.outputs.proceed == 'true' && steps.prepare.outputs.edit != 'false'"
	for name in ("Install Codex CLI", "Create Codex config", "Install Claude Code CLI", "Resolve Claude credential", "Stage Claude engine support", "Write the fix"):
		step = self_fix.split(f"- name: {name}", 1)[1].split("- name:", 1)[0]
		assert gated in step, name
	for name in ("Verify the fix", "Publish the self-fix PR"):
		step = self_fix.split(f"- name: {name}", 1)[1].split("- name:", 1)[0]
		assert "if: steps.prepare.outputs.proceed == 'true'\n" in step, name
