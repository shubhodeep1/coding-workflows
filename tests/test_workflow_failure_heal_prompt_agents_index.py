"""The heal diagnosis prompt carries an index of agents.md, not the file.

agents.md grew past 2.6 MB and `scripts/workflow_failure_heal_intake.sh`
pasted all of it into the prompt, so Claude refused every diagnosis with
"Prompt is too long" and each heal issue was filed as inconclusive
(run 51892280758). These tests run the script's own prompt block on a 3 MB
agents.md.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "workflow_failure_heal_intake.sh"
BLOCK_START = "\tif [ -f agents.md ]; then\n"
BLOCK_END = "\tif [ -f scripts/render_prompt.sh ]; then\n"
FILLER = "filler text that must not reach the prompt\n"


def _agents_block() -> str:
	text = SCRIPT.read_text(encoding="utf-8")
	assert text.count(BLOCK_START) == 1
	start = text.index(BLOCK_START)
	return text[start:text.index(BLOCK_END, start)]


def _render(tmp_path: Path, with_index_script: bool) -> str:
	work = tmp_path / "work"
	(work / "scripts").mkdir(parents=True)
	runtime = tmp_path / "runtime"
	runtime.mkdir()
	if with_index_script:
		shutil.copy(ROOT / "scripts" / "build_static_context.sh", work / "scripts")
	body = "# Agents\n\n## First section\n\n" + FILLER * 72000 + "\n## Last section\n\nend\n"
	assert len(body) > 3_000_000
	(work / "agents.md").write_text(body, encoding="utf-8")
	result = subprocess.run(
		["bash", "-c", "set -euo pipefail\n" + _agents_block()],
		cwd=work,
		env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(tmp_path), "RUNTIME_DIR": str(runtime)},
		capture_output=True,
		text=True,
		timeout=60,
	)
	assert result.returncode == 0, result.stderr
	return result.stdout


def test_large_agents_file_becomes_an_index(tmp_path: Path) -> None:
	out = _render(tmp_path, with_index_script=True)
	assert "=== AGENTS.MD INDEX ===" in out
	assert "First section" in out
	assert "Last section" in out
	assert FILLER not in out
	assert len(out.encode("utf-8")) < 40_000


def test_missing_index_script_gives_a_bounded_excerpt(tmp_path: Path) -> None:
	out = _render(tmp_path, with_index_script=False)
	assert "agents.md cut at 100000 bytes" in out
	assert len(out.encode("utf-8")) < 101_000


def test_whole_agents_file_is_never_inlined() -> None:
	assert "cat agents.md" not in SCRIPT.read_text(encoding="utf-8")


def test_isolated_run_includes_the_indexed_agents_file() -> None:
	# The read-only snapshot skips files over 2 MiB, so the index would point
	# at a file the model cannot open unless agents.md is passed as an include
	# on both the codex and the Claude engine path.
	text = SCRIPT.read_text(encoding="utf-8")
	assert 'heal_isolated_args+=(--include "${PWD}/agents.md")' in text
	assert "${heal_include_newline}}${PWD}/agents.md\"" in text
	assert text.index('heal_isolated_args+=(--include "${PWD}/agents.md")') < text.index("heal_codex_cmd=(")
	assert 'log "agents_context=${heal_agents_context_mode}"' in text


def test_excerpt_ends_on_a_whole_line(tmp_path: Path) -> None:
	out = _render(tmp_path, with_index_script=False)
	excerpt = out.split("\n[... agents.md cut", 1)[0]
	assert excerpt.endswith(FILLER)
