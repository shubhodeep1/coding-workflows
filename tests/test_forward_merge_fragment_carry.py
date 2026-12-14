"""forward-merge-stable-to-main.yml carries main's edit to a folded fragment (issue #11137).

A release folds every changelog.d/ and agents.d/ fragment on `stable` and
deletes it. When `main` edited one of those fragments after stable's tip, the
forward-merge hit a modify/delete conflict and the next promote cycle skipped
with `base_not_ancestor` until the fallback PR was resolved (v1.47.10, PR
#11136, resolved by hand in 449e7836).

The "Attempt direct merge into main" step now keeps the deletion and swaps the
folded body for main's version, using the fold scripts' own `carry`
subcommand. These tests run the real step body against a local origin whose
`stable` branch was folded by the real scripts.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

try:
	import yaml
except ImportError:  # pragma: no cover - containers without PyYAML
	yaml = None

pytestmark = pytest.mark.skipif(yaml is None, reason="PyYAML required to read the workflow")

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "forward-merge-stable-to-main.yml"
DIRECT_STEP = "Attempt direct merge into main"
CHANGELOG_SCRIPT = REPO_ROOT / "scripts" / "assemble_changelog.py"
AGENTS_SCRIPT = REPO_ROOT / "scripts" / "assemble_agents.py"

CHANGELOG = """# Changelog

## [Unreleased]

### Added

- Older entry.

## [v1.0.0] - 2026-01-01

- Released.
"""

AGENTS = """# Agents

## Workflow architecture

Intro paragraph.

## Stable log prefixes (contractual)

- `ALPHA`

LOG_PREFIX.name=ALPHA

## Other

x
"""

CHANGELOG_FRAGMENT = "<!-- changelog: fixed -->\n- **Broker retry.** The first version of this entry.\n"
CHANGELOG_FRAGMENT_EDITED = "<!-- changelog: fixed -->\n- **Broker retry.** The corrected version of this entry.\n"

AGENTS_FRAGMENT = (
	'<!-- agents: section="Workflow architecture" -->\n'
	"Pool broker retry paragraph.\n\n"
	'<!-- agents: section="Stable log prefixes (contractual)" -->\n'
	"- `BROKER_RETRY` (`scripts/b.sh`: `outcome=`)\n"
	"LOG_PREFIX.name=BROKER_RETRY\n"
)
AGENTS_FRAGMENT_EDITED = AGENTS_FRAGMENT.replace("(`scripts/b.sh`: `outcome=`)", "(`scripts/b.sh`: `outcome= attempts=`)")


def _env() -> dict[str, str]:
	env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k != "BASH_ENV"}
	env.update(
		{
			"GIT_AUTHOR_NAME": "t",
			"GIT_AUTHOR_EMAIL": "t@example.com",
			"GIT_COMMITTER_NAME": "t",
			"GIT_COMMITTER_EMAIL": "t@example.com",
			"GIT_CONFIG_NOSYSTEM": "1",
			"GIT_CONFIG_GLOBAL": "/dev/null",
			"GIT_MERGE_AUTOEDIT": "no",
			"PYTHONDONTWRITEBYTECODE": "1",
		}
	)
	return env


def _git(repo: Path, *args: str) -> str:
	return subprocess.run(["git", *args], cwd=repo, env=_env(), check=True, text=True, capture_output=True).stdout.strip()


def _write(root: Path, rel: str, text: str) -> None:
	path = root / rel
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(text, encoding="utf-8")


def _fold(work: Path) -> None:
	for script in (CHANGELOG_SCRIPT, AGENTS_SCRIPT):
		subprocess.run(
			[sys.executable, str(work / "scripts" / script.name), "assemble", "--repo-root", str(work)],
			cwd=work, env=_env(), check=True, capture_output=True, text=True,
		)


def _step() -> dict:
	workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
	for step in workflow["jobs"]["forward-merge"]["steps"]:
		if step.get("name") == DIRECT_STEP:
			return step
	raise AssertionError(f"step {DIRECT_STEP!r} not found")


def _origin(tmp: Path, fragments: dict[str, tuple[str, str]], *, stable_edit=None, main_edit=None) -> Path:
	"""Base with fragments; stable folds them; main edits them. Returns the bare origin."""
	work = tmp / "work"
	work.mkdir()
	_git(work, "init", "-q", "-b", "main")
	_write(work, "CHANGELOG.md", CHANGELOG)
	_write(work, "agents.md", AGENTS)
	_write(work, "f.txt", "base\n")
	(work / "scripts").mkdir()
	for script in (CHANGELOG_SCRIPT, AGENTS_SCRIPT):
		shutil.copy(script, work / "scripts" / script.name)
	for rel, (base, _edited) in fragments.items():
		_write(work, rel, base)
	_git(work, "add", "-A")
	_git(work, "commit", "-qm", "base")
	_git(work, "checkout", "-qb", "stable")
	_fold(work)
	if stable_edit:
		stable_edit(work)
	_git(work, "add", "-A")
	_git(work, "commit", "-qm", "release: fold fragments")
	_git(work, "checkout", "-q", "main")
	for rel, (_base, edited) in fragments.items():
		_write(work, rel, edited)
	if main_edit:
		main_edit(work)
	_git(work, "add", "-A")
	_git(work, "commit", "-qm", "main: edit fragment")
	origin = tmp / "origin.git"
	_git(tmp, "clone", "-q", "--bare", str(work), str(origin))
	return origin


def _run(tmp: Path, origin: Path, *, enabled: str = "true") -> tuple[subprocess.CompletedProcess[str], dict[str, str], Path]:
	clone = tmp / "clone"
	_git(tmp, "clone", "-q", "-b", "main", f"file://{origin}", str(clone))
	output = tmp / "github_output"
	output.write_text("", encoding="utf-8")
	runner_temp = tmp / "runner_temp"
	runner_temp.mkdir()
	env = _env()
	env.update(
		{
			"GITHUB_OUTPUT": str(output),
			"GITHUB_SHA": _git(clone, "rev-parse", "HEAD"),
			"RUNNER_TEMP": str(runner_temp),
			"FORWARD_MERGE_FRAGMENT_CARRY_ENABLED": enabled,
		}
	)
	body = _step()["run"]
	proc = subprocess.run(["bash", "-e", "-c", body], cwd=clone, env=env, text=True, capture_output=True, timeout=120, check=False)
	outputs = dict(line.split("=", 1) for line in output.read_text(encoding="utf-8").splitlines() if "=" in line)
	return proc, outputs, clone


def _show(origin: Path, spec: str) -> str:
	return subprocess.run(["git", "show", spec], cwd=origin, env=_env(), text=True, capture_output=True, check=False).stdout


def _carry_lines(proc: subprocess.CompletedProcess[str]) -> list[str]:
	return [line for line in proc.stdout.splitlines() if line.startswith("FORWARD_MERGE_FRAGMENT_CARRY ")]


def test_step_env_defaults_the_switch_on() -> None:
	step = _step()
	assert step["env"]["FORWARD_MERGE_FRAGMENT_CARRY_ENABLED"] == "${{ vars.FORWARD_MERGE_FRAGMENT_CARRY_ENABLED || 'true' }}"
	assert "${{" not in step["run"]


def test_changelog_fragment_edit_is_carried() -> None:
	rel = "changelog.d/10527-broker-retry.md"
	with tempfile.TemporaryDirectory() as raw:
		tmp = Path(raw)
		origin = _origin(tmp, {rel: (CHANGELOG_FRAGMENT, CHANGELOG_FRAGMENT_EDITED)})
		main_before = _git(origin, "rev-parse", "main")
		proc, outputs, _clone = _run(tmp, origin)
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert outputs.get("merge_status") == "pushed", proc.stdout + proc.stderr
		assert outputs.get("fragment_carry") == "carried"
		assert outputs.get("carried_fragments") == rel
		assert _carry_lines(proc) == [f"FORWARD_MERGE_FRAGMENT_CARRY fragment={rel} outcome=carried"]
		assert _git(origin, "rev-parse", "main") != main_before
		_git(origin, "merge-base", "--is-ancestor", "stable", "main")
		assert _show(origin, f"main:{rel}") == ""
		changelog = _show(origin, "main:CHANGELOG.md")
		assert "The corrected version of this entry." in changelog
		assert "The first version of this entry." not in changelog
		assert changelog.count("**Broker retry.**") == 1
		message = _git(origin, "log", "-1", "--format=%B", "main")
		assert "Carried folded fragment edits from main: " + rel in message
		assert "# Conflicts" not in message


def test_agents_fragment_edit_is_carried() -> None:
	rel = "agents.d/10527-broker-retry.md"
	with tempfile.TemporaryDirectory() as raw:
		tmp = Path(raw)
		origin = _origin(tmp, {rel: (AGENTS_FRAGMENT, AGENTS_FRAGMENT_EDITED)})
		proc, outputs, _clone = _run(tmp, origin)
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert outputs.get("merge_status") == "pushed", proc.stdout + proc.stderr
		assert _carry_lines(proc) == [f"FORWARD_MERGE_FRAGMENT_CARRY fragment={rel} outcome=carried"]
		_git(origin, "merge-base", "--is-ancestor", "stable", "main")
		assert _show(origin, f"main:{rel}") == ""
		agents = _show(origin, "main:agents.md")
		assert "- `ALPHA`\n- `BROKER_RETRY` (`scripts/b.sh`: `outcome= attempts=`)\n" in agents
		assert "`outcome=`)" not in agents
		assert agents.count("LOG_PREFIX.name=BROKER_RETRY") == 1
		assert "Intro paragraph.\n\nPool broker retry paragraph.\n" in agents


def test_body_not_found_falls_back() -> None:
	rel = "changelog.d/10527-broker-retry.md"

	def hand_edit(work: Path) -> None:
		path = work / "CHANGELOG.md"
		path.write_text(path.read_text(encoding="utf-8").replace("The first version", "A hand-edited version"), encoding="utf-8")

	with tempfile.TemporaryDirectory() as raw:
		tmp = Path(raw)
		origin = _origin(tmp, {rel: (CHANGELOG_FRAGMENT, CHANGELOG_FRAGMENT_EDITED)}, stable_edit=hand_edit)
		main_before = _git(origin, "rev-parse", "main")
		proc, outputs, clone = _run(tmp, origin)
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert outputs.get("merge_status") == "conflict"
		assert rel in outputs.get("conflict_files", "").split()
		assert "fragment_carry" not in outputs
		assert _carry_lines(proc) == [f"FORWARD_MERGE_FRAGMENT_CARRY fragment={rel} outcome=fallback reason=body_not_found"]
		assert _git(origin, "rev-parse", "main") == main_before
		assert _git(clone, "status", "--porcelain") == ""


def test_other_conflict_leaves_merge_unchanged() -> None:
	rel = "changelog.d/10527-broker-retry.md"

	def stable_f(work: Path) -> None:
		_write(work, "f.txt", "stable\n")

	def main_f(work: Path) -> None:
		_write(work, "f.txt", "main\n")

	with tempfile.TemporaryDirectory() as raw:
		tmp = Path(raw)
		origin = _origin(tmp, {rel: (CHANGELOG_FRAGMENT, CHANGELOG_FRAGMENT_EDITED)}, stable_edit=stable_f, main_edit=main_f)
		main_before = _git(origin, "rev-parse", "main")
		changelog_before = _show(origin, "main:CHANGELOG.md")
		proc, outputs, clone = _run(tmp, origin)
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert outputs.get("merge_status") == "conflict"
		assert sorted(outputs.get("conflict_files", "").split()) == sorted([rel, "f.txt"])
		assert _carry_lines(proc) == [f"FORWARD_MERGE_FRAGMENT_CARRY fragment={rel} outcome=fallback reason=other_conflicts"]
		assert _git(origin, "rev-parse", "main") == main_before
		assert _show(origin, "main:CHANGELOG.md") == changelog_before
		assert _git(clone, "status", "--porcelain") == ""


def test_second_fragment_failing_rolls_back_the_first() -> None:
	carried = "changelog.d/10527-broker-retry.md"
	failing = "changelog.d/10600-other.md"
	other_base = "- Other entry, first version.\n"

	def hand_edit(work: Path) -> None:
		path = work / "CHANGELOG.md"
		path.write_text(path.read_text(encoding="utf-8").replace("Other entry, first version.", "Other entry, hand-edited."), encoding="utf-8")

	with tempfile.TemporaryDirectory() as raw:
		tmp = Path(raw)
		origin = _origin(
			tmp,
			{carried: (CHANGELOG_FRAGMENT, CHANGELOG_FRAGMENT_EDITED), failing: (other_base, "- Other entry, second version.\n")},
			stable_edit=hand_edit,
		)
		main_before = _git(origin, "rev-parse", "main")
		proc, outputs, clone = _run(tmp, origin)
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert outputs.get("merge_status") == "conflict"
		assert _carry_lines(proc) == [
			f"FORWARD_MERGE_FRAGMENT_CARRY fragment={carried} outcome=fallback reason=sibling_fallback",
			f"FORWARD_MERGE_FRAGMENT_CARRY fragment={failing} outcome=fallback reason=body_not_found",
		]
		assert _git(origin, "rev-parse", "main") == main_before
		assert _git(clone, "status", "--porcelain") == ""


def test_switch_off_keeps_todays_conflict_path() -> None:
	rel = "changelog.d/10527-broker-retry.md"
	with tempfile.TemporaryDirectory() as raw:
		tmp = Path(raw)
		origin = _origin(tmp, {rel: (CHANGELOG_FRAGMENT, CHANGELOG_FRAGMENT_EDITED)})
		main_before = _git(origin, "rev-parse", "main")
		proc, outputs, clone = _run(tmp, origin, enabled="false")
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert outputs.get("merge_status") == "conflict"
		assert rel in outputs.get("conflict_files", "").split()
		assert _carry_lines(proc) == []
		assert _git(origin, "rev-parse", "main") == main_before
		assert _git(clone, "status", "--porcelain") == ""
