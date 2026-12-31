#!/usr/bin/env python3
"""Derive the orchestrate-poll test subsets that CI runs (issue #11155).

`.github/workflows/ci.yml` runs `tests/test_orchestrate_poll_process.py` in
three places, and every test must run exactly once:

* the fast-fail subset (`test_implementation_failed_*`), once, in
  `orchestrate-poll (0)`;
* the remaining tests, split round-robin across the `orchestrate-poll` matrix
  groups ("Orchestrate poll process unit tests");
* the offload subset, split across twelve `tests-system-python` legs
  ("Orchestrate poll process offloaded unit tests"). Budget-watch issue #11155:
  `orchestrate-poll (3)`'s slice took 22m45s of its 30 minutes in run
  48865693539, so every OFFLOAD_MODULUS-th test of the post-fast-fail list
  runs on legs with headroom instead. Budget-watch issue #11291:
  `orchestrate-poll (1)`'s slice still took 22m26s of the job's 23m08s in run
  49336800990, so the share grew from 1/6 (four legs) to 1/3 (eight legs).
  Budget-watch issue #11659: `orchestrate-poll (4)` took 23m18s of its 30
  minutes in run 50898643745 (slice 23m05s), so the share grew from 1/3
  (eight legs) to 1/2 (twelve legs).

Both jobs call this script, so they derive identical lists by construction.
It writes three files into --out-dir:

* orchestrate_poll_fast_fail_tests.txt
* orchestrate_poll_remaining_tests.txt (post-fast-fail list minus offload)
* orchestrate_poll_offload_tests.txt

Exits non-zero (SystemExit with a message) when any subset would be empty.
"""

from __future__ import annotations

import argparse
import ast
import sys
from pathlib import Path

FAST_FAIL_PREFIX = "test_implementation_failed_"
# Post-fast-fail index i goes to the offload subset when
# i % OFFLOAD_MODULUS == OFFLOAD_RESIDUE (about 1/2 of the module since
# #11659; it was 3 / 2, about 1/3, under #11291 and 6 / 5, about 1/6, under
# #11155).
OFFLOAD_MODULUS = 2
OFFLOAD_RESIDUE = 1

DEFAULT_MODULE = "tests/test_orchestrate_poll_process.py"
DEFAULT_OUT_DIR = "/tmp"
FAST_FAIL_FILE = "orchestrate_poll_fast_fail_tests.txt"
REMAINING_FILE = "orchestrate_poll_remaining_tests.txt"
OFFLOAD_FILE = "orchestrate_poll_offload_tests.txt"


def collect_test_names(module_path: Path | str) -> list[str]:
	"""Top-level `def test_*` functions of the module, sorted (no import)."""
	module = ast.parse(Path(module_path).read_text(encoding="utf-8"))
	tests = [
		node.name
		for node in module.body
		if isinstance(node, ast.FunctionDef) and node.name.startswith("test_")
	]
	tests.sort()
	duplicates = sorted({name for name in tests if tests.count(name) > 1})
	if duplicates:
		# A shadowed definition never runs and would break every-test-once.
		raise SystemExit(f"duplicate top-level orchestrate-poll test names: {', '.join(duplicates)}")
	return tests


def select_subsets(names: list[str]) -> tuple[list[str], list[str], list[str]]:
	"""Return (fast_fail, remaining, offload); together they hold every name once."""
	fast_fail = [name for name in names if name.startswith(FAST_FAIL_PREFIX)]
	if not fast_fail:
		raise SystemExit("No implementation-failed orchestrate-poll regression tests found")

	fast_fail_set = set(fast_fail)
	post_fast_fail = [name for name in names if name not in fast_fail_set]
	if not post_fast_fail:
		raise SystemExit(
			"Fast-fail selection unexpectedly captured the entire orchestrate-poll test module"
		)

	remaining: list[str] = []
	offload: list[str] = []
	for index, name in enumerate(post_fast_fail):
		if index % OFFLOAD_MODULUS == OFFLOAD_RESIDUE:
			offload.append(name)
		else:
			remaining.append(name)
	if not offload or not remaining:
		raise SystemExit(
			"orchestrate-poll offload selection left an empty subset "
			f"(remaining={len(remaining)} offload={len(offload)})"
		)
	return fast_fail, remaining, offload


def build_parser() -> argparse.ArgumentParser:
	parser = argparse.ArgumentParser(
		description="Write the orchestrate-poll fast-fail, remaining and offload test lists."
	)
	parser.add_argument(
		"--module",
		default=DEFAULT_MODULE,
		help=f"test module to read (default: {DEFAULT_MODULE})",
	)
	parser.add_argument(
		"--out-dir",
		default=DEFAULT_OUT_DIR,
		help=f"directory the three list files are written to (default: {DEFAULT_OUT_DIR})",
	)
	return parser


def _write_list(path: Path, names: list[str]) -> None:
	path.write_text("\n".join(names) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
	args = build_parser().parse_args(argv)
	fast_fail, remaining, offload = select_subsets(collect_test_names(args.module))
	out_dir = Path(args.out_dir)
	_write_list(out_dir / FAST_FAIL_FILE, fast_fail)
	_write_list(out_dir / REMAINING_FILE, remaining)
	_write_list(out_dir / OFFLOAD_FILE, offload)
	print(
		f"orchestrate-poll subsets: fast_fail={len(fast_fail)} "
		f"remaining={len(remaining)} offload={len(offload)}"
	)
	return 0


if __name__ == "__main__":
	sys.exit(main())
